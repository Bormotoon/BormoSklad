use std::collections::VecDeque;

use pyo3::prelude::*;

use crate::BormoSkladCostingError;

/// Quantity scaling factor: NUMERIC(18,6) -> 10^6 scaled integer.
pub const QTY_SCALE: i128 = 1_000_000;

/// All quantities are scaled by 10^6; all money values are in 1/10,000 currency units (minor).
/// Zero floating-point arithmetic is enforced via workspace clippy lint `float_arithmetic = "deny"`.
#[pyclass(get_all)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CostLayerInput {
    pub layer_seq: i64,
    pub receipt_ts_micros: i64,
    pub remaining_qty_scaled: i64,
    pub unit_cost_minor: i64,
}

#[pymethods]
impl CostLayerInput {
    #[new]
    #[must_use]
    pub const fn new(
        layer_seq: i64,
        receipt_ts_micros: i64,
        remaining_qty_scaled: i64,
        unit_cost_minor: i64,
    ) -> Self {
        Self {
            layer_seq,
            receipt_ts_micros,
            remaining_qty_scaled,
            unit_cost_minor,
        }
    }
}

#[pyclass(get_all)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LedgerMoveInput {
    pub seq_id: i64,
    pub moment_micros: i64,
    /// +1 for inward receipt, -1 for outward issue
    pub direction: i8,
    pub qty_scaled: i64,
    pub inward_unit_cost_minor: Option<i64>,
    /// Sales return: restores previous unit cost, but enters FIFO queue with the return timestamp
    pub is_sales_return: bool,
}

#[pymethods]
impl LedgerMoveInput {
    #[new]
    #[pyo3(signature = (seq_id, moment_micros, direction, qty_scaled, inward_unit_cost_minor=None, is_sales_return=false))]
    #[must_use]
    pub const fn new(
        seq_id: i64,
        moment_micros: i64,
        direction: i8,
        qty_scaled: i64,
        inward_unit_cost_minor: Option<i64>,
        is_sales_return: bool,
    ) -> Self {
        Self {
            seq_id,
            moment_micros,
            direction,
            qty_scaled,
            inward_unit_cost_minor,
            is_sales_return,
        }
    }
}

#[pyclass(get_all)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ReplayResult {
    /// `(seq_id, computed_cost_minor, has_negative_cost)`
    pub line_costs: Vec<(i64, i64, bool)>,
    pub remaining_layers: Vec<CostLayerInput>,
    pub final_qty_scaled: i64,
    pub final_cost_minor: i64,
}

#[derive(Debug, thiserror::Error)]
pub enum CostingError {
    #[error("invalid move direction {0}: expected +1 or -1")]
    InvalidDirection(i8),
    #[error("invalid quantity {0}: must be > 0")]
    InvalidQuantity(i64),
    #[error("arithmetic overflow during costing calculation")]
    Overflow,
    #[error("weights must be non-negative and have positive sum when overhead != 0")]
    InvalidWeights,
}

/// Deterministic chronological FIFO replay in pure integer arithmetic (`i64`/`i128`).
///
/// Core `BormoSklad` costing invariants (compatible with Remap 1.2 semantics):
/// - Inward moves (`direction == 1`) push a new layer at the back of the chronological queue.
/// - Outward moves (`direction == -1`) consume oldest open layers first.
/// - Uncovered outward quantity ("selling into negative") gets 0 cost and sets `has_negative_cost = true`.
///
/// # Errors
/// Returns `CostingError` on invalid direction, non-positive quantity, or integer overflow.
pub fn run_deterministic_fifo(
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
) -> Result<ReplayResult, CostingError> {
    let mut queue: VecDeque<CostLayerInput> = initial_layers
        .into_iter()
        .filter(|l| l.remaining_qty_scaled > 0)
        .collect();

    let mut line_costs: Vec<(i64, i64, bool)> = Vec::with_capacity(moves.len());

    for mv in moves {
        if mv.qty_scaled <= 0 {
            return Err(CostingError::InvalidQuantity(mv.qty_scaled));
        }
        match mv.direction {
            1 => {
                let unit_cost = mv.inward_unit_cost_minor.unwrap_or(0);
                let total_cost_i128 = i128::from(mv.qty_scaled)
                    .checked_mul(i128::from(unit_cost))
                    .ok_or(CostingError::Overflow)?
                    / QTY_SCALE;
                let total_cost =
                    i64::try_from(total_cost_i128).map_err(|_| CostingError::Overflow)?;

                queue.push_back(CostLayerInput {
                    layer_seq: mv.seq_id,
                    receipt_ts_micros: mv.moment_micros,
                    remaining_qty_scaled: mv.qty_scaled,
                    unit_cost_minor: unit_cost,
                });
                line_costs.push((mv.seq_id, total_cost, false));
            }
            -1 => {
                let mut need = mv.qty_scaled;
                let mut total_cost_i128: i128 = 0;

                while need > 0 {
                    let Some(front) = queue.front_mut() else {
                        break;
                    };
                    let take = need.min(front.remaining_qty_scaled);
                    let layer_cost = i128::from(take)
                        .checked_mul(i128::from(front.unit_cost_minor))
                        .ok_or(CostingError::Overflow)?
                        / QTY_SCALE;
                    total_cost_i128 = total_cost_i128
                        .checked_add(layer_cost)
                        .ok_or(CostingError::Overflow)?;

                    front.remaining_qty_scaled -= take;
                    need -= take;

                    if front.remaining_qty_scaled == 0 {
                        queue.pop_front();
                    }
                }

                let has_negative_cost = need > 0;
                let total_cost =
                    i64::try_from(total_cost_i128).map_err(|_| CostingError::Overflow)?;
                line_costs.push((mv.seq_id, total_cost, has_negative_cost));
            }
            other => return Err(CostingError::InvalidDirection(other)),
        }
    }

    let mut final_qty_i128: i128 = 0;
    let mut final_cost_i128: i128 = 0;
    for layer in &queue {
        final_qty_i128 = final_qty_i128
            .checked_add(i128::from(layer.remaining_qty_scaled))
            .ok_or(CostingError::Overflow)?;
        let layer_val = i128::from(layer.remaining_qty_scaled)
            .checked_mul(i128::from(layer.unit_cost_minor))
            .ok_or(CostingError::Overflow)?
            / QTY_SCALE;
        final_cost_i128 = final_cost_i128
            .checked_add(layer_val)
            .ok_or(CostingError::Overflow)?;
    }

    let final_qty_scaled = i64::try_from(final_qty_i128).map_err(|_| CostingError::Overflow)?;
    let final_cost_minor = i64::try_from(final_cost_i128).map_err(|_| CostingError::Overflow)?;

    Ok(ReplayResult {
        line_costs,
        remaining_layers: queue.into_iter().collect(),
        final_qty_scaled,
        final_cost_minor,
    })
}

/// Distributes `total_overhead_minor` proportionally across `weights` using the
/// Largest Remainder Method so that `sum(result) == total_overhead_minor` exactly.
///
/// # Errors
/// Returns `CostingError::InvalidWeights` if any weight is negative or total weight is zero
/// when `total_overhead_minor != 0`.
pub fn allocate_overhead_exact(
    total_overhead_minor: i64,
    weights: &[i64],
) -> Result<Vec<i64>, CostingError> {
    if weights.is_empty() {
        return if total_overhead_minor == 0 {
            Ok(Vec::new())
        } else {
            Err(CostingError::InvalidWeights)
        };
    }
    if total_overhead_minor == 0 {
        return Ok(vec![0; weights.len()]);
    }

    let mut total_weight: i128 = 0;
    for &w in weights {
        if w < 0 {
            return Err(CostingError::InvalidWeights);
        }
        total_weight = total_weight
            .checked_add(i128::from(w))
            .ok_or(CostingError::Overflow)?;
    }
    if total_weight == 0 {
        return Err(CostingError::InvalidWeights);
    }

    let sign: i128 = if total_overhead_minor < 0 { -1 } else { 1 };
    let abs_total = i128::from(total_overhead_minor).abs();

    let mut shares: Vec<i128> = Vec::with_capacity(weights.len());
    let mut remainders: Vec<(usize, i128)> = Vec::with_capacity(weights.len());
    let mut distributed: i128 = 0;

    for (idx, &w) in weights.iter().enumerate() {
        let numerator = abs_total
            .checked_mul(i128::from(w))
            .ok_or(CostingError::Overflow)?;
        let q = numerator / total_weight;
        let r = numerator % total_weight;
        shares.push(q);
        remainders.push((idx, r));
        distributed += q;
    }

    let mut leftover = abs_total - distributed;
    // Deterministic tie-breaking: largest remainder first, then lowest index.
    remainders.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));

    for (idx, _rem) in remainders {
        if leftover == 0 {
            break;
        }
        shares[idx] += 1;
        leftover -= 1;
    }

    shares
        .into_iter()
        .map(|s| i64::try_from(s * sign).map_err(|_| CostingError::Overflow))
        .collect()
}

/// Batch FIFO replay exposed to Python with GIL released.
///
/// # Errors
/// Raises `BormoSkladCostingError` on invalid input or integer overflow.
#[pyfunction]
pub fn replay_fifo_batch(
    py: Python<'_>,
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
) -> PyResult<ReplayResult> {
    // Release the GIL so asyncio / Granian event loops continue serving I/O concurrently.
    py.allow_threads(|| run_deterministic_fifo(initial_layers, moves))
        .map_err(|err| BormoSkladCostingError::new_err(err.to_string()))
}

/// Allocates overhead across weights via Largest Remainder Method with GIL released.
///
/// # Errors
/// Raises `BormoSkladCostingError` on negative/zero weights or integer overflow.
#[pyfunction]
#[allow(clippy::needless_pass_by_value)]
pub fn allocate_overhead_largest_remainder(
    py: Python<'_>,
    total_overhead_minor: i64,
    weights: Vec<i64>,
) -> PyResult<Vec<i64>> {
    py.allow_threads(|| allocate_overhead_exact(total_overhead_minor, &weights))
        .map_err(|err| BormoSkladCostingError::new_err(err.to_string()))
}

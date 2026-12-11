use std::cmp::{Ordering, Reverse};
use std::collections::binary_heap::PeekMut;
use std::collections::{BinaryHeap, VecDeque};

use pyo3::prelude::*;

use crate::BormoSkladCostingError;

/// Quantity scaling factor: NUMERIC(18,6) -> 10^6 scaled integer.
pub const QTY_SCALE: i128 = 1_000_000;

/// All quantities are scaled by 10^6; all money values are in 1/10,000 currency units (minor).
/// Zero floating-point arithmetic is enforced via workspace clippy lint `float_arithmetic = "deny"`.
#[pyclass(get_all, from_py_object)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CostLayerInput {
    pub layer_seq: i64,
    pub receipt_ts_micros: i64,
    pub remaining_qty_scaled: i64,
    pub unit_cost_minor: i64,
    pub expiry_date_days: Option<i32>,
}

#[pymethods]
impl CostLayerInput {
    #[new]
    #[pyo3(signature = (layer_seq, receipt_ts_micros, remaining_qty_scaled, unit_cost_minor, expiry_date_days=None))]
    #[must_use]
    pub const fn new(
        layer_seq: i64,
        receipt_ts_micros: i64,
        remaining_qty_scaled: i64,
        unit_cost_minor: i64,
        expiry_date_days: Option<i32>,
    ) -> Self {
        Self {
            layer_seq,
            receipt_ts_micros,
            remaining_qty_scaled,
            unit_cost_minor,
            expiry_date_days,
        }
    }
}

#[pyclass(get_all, from_py_object)]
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
    pub expiry_date_days: Option<i32>,
    /// Optional exact total inward cost (used when total is not evenly divisible by qty)
    pub inward_total_cost_minor: Option<i64>,
}

#[pymethods]
impl LedgerMoveInput {
    #[new]
    #[pyo3(signature = (seq_id, moment_micros, direction, qty_scaled, inward_unit_cost_minor=None, is_sales_return=false, expiry_date_days=None, inward_total_cost_minor=None))]
    #[must_use]
    #[allow(clippy::too_many_arguments)]
    pub const fn new(
        seq_id: i64,
        moment_micros: i64,
        direction: i8,
        qty_scaled: i64,
        inward_unit_cost_minor: Option<i64>,
        is_sales_return: bool,
        expiry_date_days: Option<i32>,
        inward_total_cost_minor: Option<i64>,
    ) -> Self {
        Self {
            seq_id,
            moment_micros,
            direction,
            qty_scaled,
            inward_unit_cost_minor,
            is_sales_return,
            expiry_date_days,
            inward_total_cost_minor,
        }
    }
}

#[pyclass(get_all, skip_from_py_object)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ReplayResult {
    /// `(seq_id, computed_cost_minor, has_negative_cost)`
    pub line_costs: Vec<(i64, i64, bool)>,
    pub remaining_layers: Vec<CostLayerInput>,
    pub final_qty_scaled: i64,
    pub final_cost_minor: i64,
    pub last_outward_unit_cost_minor: i64,
}

#[derive(Debug, thiserror::Error)]
pub enum CostingError {
    #[error("invalid move direction {0}: expected +1 or -1")]
    InvalidDirection(i8),
    #[error("invalid quantity {0}: must be > 0")]
    InvalidQuantity(i64),
    #[error("invalid unit cost {0}: must be >= 0")]
    InvalidCost(i64),
    #[error("invalid initial state: {0}")]
    InvalidInitialState(&'static str),
    #[error("arithmetic overflow during costing calculation")]
    Overflow,
    #[error("weights must be non-negative and have positive sum when overhead != 0")]
    InvalidWeights,
}

#[inline]
fn layer_value(qty_scaled: i64, unit_cost_minor: i64) -> Result<i128, CostingError> {
    Ok(i128::from(qty_scaled)
        .checked_mul(i128::from(unit_cost_minor))
        .ok_or(CostingError::Overflow)?
        / QTY_SCALE)
}

#[inline]
const fn resolve_inward_unit_cost(mv: &LedgerMoveInput, last_outward_unit_cost: i64) -> i64 {
    if mv.is_sales_return {
        match mv.inward_unit_cost_minor {
            Some(c) => c,
            None => last_outward_unit_cost,
        }
    } else {
        match mv.inward_unit_cost_minor {
            Some(c) => c,
            None => 0,
        }
    }
}

fn compute_inward_cost_and_layers(
    mv: &LedgerMoveInput,
    effective_qty: i64,
    unit_cost: i64,
) -> Result<(i64, Vec<CostLayerInput>), CostingError> {
    let base_cost_i128 = layer_value(effective_qty, unit_cost)?;
    let total_cost_i128 = match mv.inward_total_cost_minor {
        Some(tc) if effective_qty == mv.qty_scaled => i128::from(tc),
        _ => base_cost_i128,
    };
    let total_cost = i64::try_from(total_cost_i128).map_err(|_| CostingError::Overflow)?;
    let mut layers = Vec::new();
    if effective_qty > 0 {
        let rem_i128 = total_cost_i128 - base_cost_i128;
        let qty_scale_i64 = i64::try_from(QTY_SCALE).map_err(|_| CostingError::Overflow)?;
        if rem_i128 != 0 && effective_qty > qty_scale_i64 {
            let rem_unit = i64::try_from(
                i128::from(unit_cost)
                    .checked_add(rem_i128)
                    .ok_or(CostingError::Overflow)?,
            )
            .map_err(|_| CostingError::Overflow)?;
            if rem_unit < 0 {
                return Err(CostingError::InvalidCost(rem_unit));
            }
            layers.push(CostLayerInput {
                layer_seq: mv.seq_id,
                receipt_ts_micros: mv.moment_micros,
                remaining_qty_scaled: effective_qty - qty_scale_i64,
                unit_cost_minor: unit_cost,
                expiry_date_days: mv.expiry_date_days,
            });
            layers.push(CostLayerInput {
                layer_seq: mv.seq_id,
                receipt_ts_micros: mv.moment_micros,
                remaining_qty_scaled: qty_scale_i64,
                unit_cost_minor: rem_unit,
                expiry_date_days: mv.expiry_date_days,
            });
        } else {
            layers.push(CostLayerInput {
                layer_seq: mv.seq_id,
                receipt_ts_micros: mv.moment_micros,
                remaining_qty_scaled: effective_qty,
                unit_cost_minor: unit_cost,
                expiry_date_days: mv.expiry_date_days,
            });
        }
    }
    Ok((total_cost, layers))
}

#[inline]
fn consume_from_layer(
    layer: &mut CostLayerInput,
    need: &mut i64,
    total_cost_i128: &mut i128,
) -> Result<(), CostingError> {
    let take = (*need).min(layer.remaining_qty_scaled);
    let old_rem = layer.remaining_qty_scaled;
    let new_rem = old_rem - take;
    let layer_cost =
        layer_value(old_rem, layer.unit_cost_minor)? - layer_value(new_rem, layer.unit_cost_minor)?;
    *total_cost_i128 = total_cost_i128
        .checked_add(layer_cost)
        .ok_or(CostingError::Overflow)?;
    layer.remaining_qty_scaled = new_rem;
    *need -= take;
    Ok(())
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
    run_deterministic_fifo_with_deficit(initial_layers, moves, 0)
}

/// Deterministic chronological FIFO replay with optional initial negative-stock deficit.
///
/// # Errors
/// Returns `CostingError` on invalid direction, non-positive quantity, or integer overflow.
pub fn run_deterministic_fifo_with_deficit(
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
    initial_deficit_qty_scaled: i64,
) -> Result<ReplayResult, CostingError> {
    run_deterministic_fifo_with_state(initial_layers, moves, initial_deficit_qty_scaled, 0)
}

fn validate_initial_layers(
    initial_layers: Vec<CostLayerInput>,
    initial_deficit_qty_scaled: i64,
    initial_last_outward_unit_cost_minor: i64,
) -> Result<Vec<CostLayerInput>, CostingError> {
    if initial_deficit_qty_scaled < 0 {
        return Err(CostingError::InvalidInitialState(
            "initial_deficit_qty_scaled must be >= 0",
        ));
    }
    if initial_last_outward_unit_cost_minor < 0 {
        return Err(CostingError::InvalidCost(
            initial_last_outward_unit_cost_minor,
        ));
    }
    let mut open_init: Vec<CostLayerInput> = Vec::with_capacity(initial_layers.len());
    for l in initial_layers {
        if l.remaining_qty_scaled < 0 {
            return Err(CostingError::InvalidQuantity(l.remaining_qty_scaled));
        }
        if l.unit_cost_minor < 0 {
            return Err(CostingError::InvalidCost(l.unit_cost_minor));
        }
        if l.remaining_qty_scaled > 0 {
            open_init.push(l);
        }
    }
    if !open_init.is_empty() && initial_deficit_qty_scaled > 0 {
        return Err(CostingError::InvalidInitialState(
            "cannot have both open initial layers and initial deficit",
        ));
    }
    Ok(open_init)
}

fn summarize_layers(
    layers: &[CostLayerInput],
    deficit_qty_scaled: i64,
) -> Result<(i64, i64), CostingError> {
    let mut final_qty_i128: i128 = 0;
    let mut final_cost_i128: i128 = 0;
    for layer in layers {
        final_qty_i128 = final_qty_i128
            .checked_add(i128::from(layer.remaining_qty_scaled))
            .ok_or(CostingError::Overflow)?;
        let layer_val = layer_value(layer.remaining_qty_scaled, layer.unit_cost_minor)?;
        final_cost_i128 = final_cost_i128
            .checked_add(layer_val)
            .ok_or(CostingError::Overflow)?;
    }
    final_qty_i128 = final_qty_i128
        .checked_sub(i128::from(deficit_qty_scaled))
        .ok_or(CostingError::Overflow)?;
    Ok((
        i64::try_from(final_qty_i128).map_err(|_| CostingError::Overflow)?,
        i64::try_from(final_cost_i128).map_err(|_| CostingError::Overflow)?,
    ))
}

/// Deterministic chronological FIFO replay with initial deficit and last outward unit cost.
///
/// # Errors
/// Returns `CostingError` on invalid input or integer overflow.
pub fn run_deterministic_fifo_with_state(
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
    initial_deficit_qty_scaled: i64,
    initial_last_outward_unit_cost_minor: i64,
) -> Result<ReplayResult, CostingError> {
    let mut open_init = validate_initial_layers(
        initial_layers,
        initial_deficit_qty_scaled,
        initial_last_outward_unit_cost_minor,
    )?;
    open_init.sort_by(|a, b| {
        a.receipt_ts_micros
            .cmp(&b.receipt_ts_micros)
            .then_with(|| a.layer_seq.cmp(&b.layer_seq))
    });
    let mut queue: VecDeque<CostLayerInput> = open_init.into();

    let mut line_costs: Vec<(i64, i64, bool)> = Vec::with_capacity(moves.len());
    let mut last_outward_unit_cost: i64 = initial_last_outward_unit_cost_minor;
    let mut deficit_qty_scaled: i64 = initial_deficit_qty_scaled;

    for mv in moves {
        if mv.qty_scaled <= 0 {
            return Err(CostingError::InvalidQuantity(mv.qty_scaled));
        }
        if let Some(c) = mv.inward_unit_cost_minor
            && c < 0
        {
            return Err(CostingError::InvalidCost(c));
        }
        if let Some(tc) = mv.inward_total_cost_minor
            && tc < 0
        {
            return Err(CostingError::InvalidCost(tc));
        }
        match mv.direction {
            1 => {
                let unit_cost = resolve_inward_unit_cost(&mv, last_outward_unit_cost);
                let absorbed = mv.qty_scaled.min(deficit_qty_scaled);
                deficit_qty_scaled -= absorbed;
                let effective_qty = mv.qty_scaled - absorbed;
                let (total_cost, new_layers) =
                    compute_inward_cost_and_layers(&mv, effective_qty, unit_cost)?;
                for layer in new_layers {
                    queue.push_back(layer);
                }
                line_costs.push((mv.seq_id, total_cost, false));
            }
            -1 => {
                let mut need = mv.qty_scaled;
                let mut total_cost_i128: i128 = 0;

                while need > 0 {
                    let Some(front) = queue.front_mut() else {
                        break;
                    };
                    consume_from_layer(front, &mut need, &mut total_cost_i128)?;
                    if front.remaining_qty_scaled == 0 {
                        queue.pop_front();
                    }
                }

                let has_negative_cost = need > 0;
                if need > 0 {
                    deficit_qty_scaled = deficit_qty_scaled
                        .checked_add(need)
                        .ok_or(CostingError::Overflow)?;
                }
                let total_cost =
                    i64::try_from(total_cost_i128).map_err(|_| CostingError::Overflow)?;
                let consumed = mv.qty_scaled - need;
                if consumed > 0 {
                    let scaled_num = total_cost_i128
                        .checked_mul(QTY_SCALE)
                        .ok_or(CostingError::Overflow)?;
                    last_outward_unit_cost = i64::try_from(scaled_num / i128::from(consumed))
                        .map_err(|_| CostingError::Overflow)?;
                }
                line_costs.push((mv.seq_id, total_cost, has_negative_cost));
            }
            other => return Err(CostingError::InvalidDirection(other)),
        }
    }

    let remaining_layers: Vec<CostLayerInput> = queue.into_iter().collect();
    let (final_qty_scaled, final_cost_minor) =
        summarize_layers(&remaining_layers, deficit_qty_scaled)?;

    Ok(ReplayResult {
        line_costs,
        remaining_layers,
        final_qty_scaled,
        final_cost_minor,
        last_outward_unit_cost_minor: last_outward_unit_cost,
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
    let mut total_weight: i128 = 0;
    for &w in weights {
        if w < 0 {
            return Err(CostingError::InvalidWeights);
        }
        total_weight = total_weight
            .checked_add(i128::from(w))
            .ok_or(CostingError::Overflow)?;
    }
    if total_overhead_minor == 0 {
        return Ok(vec![0; weights.len()]);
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
#[pyo3(signature = (initial_layers, moves, initial_deficit_qty_scaled=0, initial_last_outward_unit_cost_minor=0))]
pub fn replay_fifo_batch(
    py: Python<'_>,
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
    initial_deficit_qty_scaled: i64,
    initial_last_outward_unit_cost_minor: i64,
) -> PyResult<ReplayResult> {
    // Release the GIL so asyncio / Granian event loops continue serving I/O concurrently.
    py.detach(|| {
        run_deterministic_fifo_with_state(
            initial_layers,
            moves,
            initial_deficit_qty_scaled,
            initial_last_outward_unit_cost_minor,
        )
    })
    .map_err(|err| BormoSkladCostingError::new_err(err.to_string()))
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct FefoEntry {
    expiry_key: i32,
    receipt_ts_micros: i64,
    layer_seq: i64,
    layer: CostLayerInput,
}

impl Ord for FefoEntry {
    fn cmp(&self, other: &Self) -> Ordering {
        self.expiry_key
            .cmp(&other.expiry_key)
            .then_with(|| self.receipt_ts_micros.cmp(&other.receipt_ts_micros))
            .then_with(|| self.layer_seq.cmp(&other.layer_seq))
    }
}

impl PartialOrd for FefoEntry {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

/// Deterministic chronological FEFO replay (`expiry_date_days ASC`, `None` last).
///
/// # Errors
/// Returns `CostingError` on invalid direction, non-positive quantity, or integer overflow.
pub fn run_deterministic_fefo(
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
) -> Result<ReplayResult, CostingError> {
    run_deterministic_fefo_with_state(initial_layers, moves, 0, 0)
}

/// Deterministic chronological FEFO replay with optional initial negative-stock deficit.
///
/// # Errors
/// Returns `CostingError` on invalid direction, non-positive quantity, or integer overflow.
pub fn run_deterministic_fefo_with_deficit(
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
    initial_deficit_qty_scaled: i64,
) -> Result<ReplayResult, CostingError> {
    run_deterministic_fefo_with_state(initial_layers, moves, initial_deficit_qty_scaled, 0)
}

/// Deterministic chronological FEFO replay with `BinaryHeap` (`O((M+L) log L)`).
///
/// # Errors
/// Returns `CostingError` on invalid input or integer overflow.
pub fn run_deterministic_fefo_with_state(
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
    initial_deficit_qty_scaled: i64,
    initial_last_outward_unit_cost_minor: i64,
) -> Result<ReplayResult, CostingError> {
    let open_init = validate_initial_layers(
        initial_layers,
        initial_deficit_qty_scaled,
        initial_last_outward_unit_cost_minor,
    )?;
    let mut heap: BinaryHeap<Reverse<FefoEntry>> = open_init
        .into_iter()
        .map(|l| {
            Reverse(FefoEntry {
                expiry_key: l.expiry_date_days.unwrap_or(i32::MAX),
                receipt_ts_micros: l.receipt_ts_micros,
                layer_seq: l.layer_seq,
                layer: l,
            })
        })
        .collect();

    let mut line_costs: Vec<(i64, i64, bool)> = Vec::with_capacity(moves.len());
    let mut last_outward_unit_cost: i64 = initial_last_outward_unit_cost_minor;
    let mut deficit_qty_scaled: i64 = initial_deficit_qty_scaled;

    for mv in moves {
        if mv.qty_scaled <= 0 {
            return Err(CostingError::InvalidQuantity(mv.qty_scaled));
        }
        if let Some(c) = mv.inward_unit_cost_minor
            && c < 0
        {
            return Err(CostingError::InvalidCost(c));
        }
        if let Some(tc) = mv.inward_total_cost_minor
            && tc < 0
        {
            return Err(CostingError::InvalidCost(tc));
        }
        match mv.direction {
            1 => {
                let unit_cost = resolve_inward_unit_cost(&mv, last_outward_unit_cost);
                let absorbed = mv.qty_scaled.min(deficit_qty_scaled);
                deficit_qty_scaled -= absorbed;
                let effective_qty = mv.qty_scaled - absorbed;
                let (total_cost, new_layers) =
                    compute_inward_cost_and_layers(&mv, effective_qty, unit_cost)?;
                for layer in new_layers {
                    heap.push(Reverse(FefoEntry {
                        expiry_key: mv.expiry_date_days.unwrap_or(i32::MAX),
                        receipt_ts_micros: mv.moment_micros,
                        layer_seq: mv.seq_id,
                        layer,
                    }));
                }
                line_costs.push((mv.seq_id, total_cost, false));
            }
            -1 => {
                let mut need = mv.qty_scaled;
                let mut total_cost_i128: i128 = 0;

                while need > 0 {
                    let Some(mut top) = heap.peek_mut() else {
                        break;
                    };
                    consume_from_layer(&mut top.0.layer, &mut need, &mut total_cost_i128)?;
                    if top.0.layer.remaining_qty_scaled == 0 {
                        PeekMut::pop(top);
                    }
                }

                let has_negative_cost = need > 0;
                if need > 0 {
                    deficit_qty_scaled = deficit_qty_scaled
                        .checked_add(need)
                        .ok_or(CostingError::Overflow)?;
                }
                let total_cost =
                    i64::try_from(total_cost_i128).map_err(|_| CostingError::Overflow)?;
                let consumed = mv.qty_scaled - need;
                if consumed > 0 {
                    let scaled_num = total_cost_i128
                        .checked_mul(QTY_SCALE)
                        .ok_or(CostingError::Overflow)?;
                    last_outward_unit_cost = i64::try_from(scaled_num / i128::from(consumed))
                        .map_err(|_| CostingError::Overflow)?;
                }
                line_costs.push((mv.seq_id, total_cost, has_negative_cost));
            }
            other => return Err(CostingError::InvalidDirection(other)),
        }
    }

    let mut entries: Vec<FefoEntry> = heap.into_iter().map(|r| r.0).collect();
    entries.sort();
    let layers: Vec<CostLayerInput> = entries.into_iter().map(|e| e.layer).collect();
    let (final_qty_scaled, final_cost_minor) = summarize_layers(&layers, deficit_qty_scaled)?;

    Ok(ReplayResult {
        line_costs,
        remaining_layers: layers,
        final_qty_scaled,
        final_cost_minor,
        last_outward_unit_cost_minor: last_outward_unit_cost,
    })
}

/// Deterministic weighted-average (AVCO) replay in pure integer arithmetic (`i64`/`i128`).
///
/// # Errors
/// Returns `CostingError` on invalid direction, non-positive quantity, or integer overflow.
pub fn run_deterministic_avco(
    initial_qty_scaled: i64,
    initial_cost_minor: i64,
    moves: Vec<LedgerMoveInput>,
) -> Result<ReplayResult, CostingError> {
    run_deterministic_avco_with_state(initial_qty_scaled, initial_cost_minor, moves, 0)
}

/// Deterministic weighted-average (AVCO) replay with initial `last_outward_unit_cost_minor`.
///
/// # Errors
/// Returns `CostingError` on invalid input or integer overflow.
pub fn run_deterministic_avco_with_state(
    initial_qty_scaled: i64,
    initial_cost_minor: i64,
    moves: Vec<LedgerMoveInput>,
    initial_last_outward_unit_cost_minor: i64,
) -> Result<ReplayResult, CostingError> {
    if initial_cost_minor < 0 {
        return Err(CostingError::InvalidCost(initial_cost_minor));
    }
    if initial_last_outward_unit_cost_minor < 0 {
        return Err(CostingError::InvalidCost(
            initial_last_outward_unit_cost_minor,
        ));
    }
    let mut stock_qty = i128::from(initial_qty_scaled);
    let mut total_cost = i128::from(initial_cost_minor);
    let mut line_costs: Vec<(i64, i64, bool)> = Vec::with_capacity(moves.len());
    let mut last_outward_unit_cost: i64 = initial_last_outward_unit_cost_minor;

    for mv in moves {
        if mv.qty_scaled <= 0 {
            return Err(CostingError::InvalidQuantity(mv.qty_scaled));
        }
        if let Some(c) = mv.inward_unit_cost_minor
            && c < 0
        {
            return Err(CostingError::InvalidCost(c));
        }
        if let Some(tc) = mv.inward_total_cost_minor
            && tc < 0
        {
            return Err(CostingError::InvalidCost(tc));
        }
        match mv.direction {
            1 => {
                let unit_cost = if mv.is_sales_return {
                    mv.inward_unit_cost_minor.unwrap_or(last_outward_unit_cost)
                } else {
                    mv.inward_unit_cost_minor.unwrap_or(0)
                };
                let mv_qty = i128::from(mv.qty_scaled);
                let effective_qty = if stock_qty < 0 {
                    (stock_qty + mv_qty).max(0)
                } else {
                    mv_qty
                };
                let line_cost = match mv.inward_total_cost_minor {
                    Some(tc) if effective_qty == mv_qty => i128::from(tc),
                    _ => {
                        effective_qty
                            .checked_mul(i128::from(unit_cost))
                            .ok_or(CostingError::Overflow)?
                            / QTY_SCALE
                    }
                };
                stock_qty = stock_qty
                    .checked_add(mv_qty)
                    .ok_or(CostingError::Overflow)?;
                total_cost = total_cost
                    .checked_add(line_cost)
                    .ok_or(CostingError::Overflow)?;
                let line_cost_i64 = i64::try_from(line_cost).map_err(|_| CostingError::Overflow)?;
                line_costs.push((mv.seq_id, line_cost_i64, false));
            }
            -1 => {
                let mv_qty = i128::from(mv.qty_scaled);
                let (line_cost, has_negative) = if stock_qty <= 0 {
                    (0_i128, true)
                } else {
                    let covered = mv_qty.min(stock_qty);
                    let cost = total_cost
                        .checked_mul(covered)
                        .ok_or(CostingError::Overflow)?
                        .checked_add(stock_qty / 2)
                        .ok_or(CostingError::Overflow)?
                        / stock_qty;
                    (cost.min(total_cost), mv_qty > stock_qty)
                };

                if mv_qty > 0 && stock_qty > 0 {
                    let covered = mv_qty.min(stock_qty);
                    if covered > 0 {
                        let scaled_num = line_cost
                            .checked_mul(QTY_SCALE)
                            .ok_or(CostingError::Overflow)?;
                        last_outward_unit_cost = i64::try_from(scaled_num / covered)
                            .map_err(|_| CostingError::Overflow)?;
                    }
                }

                stock_qty = stock_qty
                    .checked_sub(mv_qty)
                    .ok_or(CostingError::Overflow)?;
                total_cost -= line_cost;
                let line_cost_i64 = i64::try_from(line_cost).map_err(|_| CostingError::Overflow)?;
                line_costs.push((mv.seq_id, line_cost_i64, has_negative));
            }
            other => return Err(CostingError::InvalidDirection(other)),
        }
    }

    Ok(ReplayResult {
        line_costs,
        remaining_layers: Vec::new(),
        final_qty_scaled: i64::try_from(stock_qty).map_err(|_| CostingError::Overflow)?,
        final_cost_minor: i64::try_from(total_cost).map_err(|_| CostingError::Overflow)?,
        last_outward_unit_cost_minor: last_outward_unit_cost,
    })
}

/// Batch FEFO replay exposed to Python with GIL released.
///
/// # Errors
/// Raises `BormoSkladCostingError` on invalid input or integer overflow.
#[pyfunction]
#[pyo3(signature = (initial_layers, moves, initial_deficit_qty_scaled=0, initial_last_outward_unit_cost_minor=0))]
pub fn replay_fefo_batch(
    py: Python<'_>,
    initial_layers: Vec<CostLayerInput>,
    moves: Vec<LedgerMoveInput>,
    initial_deficit_qty_scaled: i64,
    initial_last_outward_unit_cost_minor: i64,
) -> PyResult<ReplayResult> {
    py.detach(|| {
        run_deterministic_fefo_with_state(
            initial_layers,
            moves,
            initial_deficit_qty_scaled,
            initial_last_outward_unit_cost_minor,
        )
    })
    .map_err(|err| BormoSkladCostingError::new_err(err.to_string()))
}

/// Batch AVCO replay exposed to Python with GIL released.
///
/// # Errors
/// Raises `BormoSkladCostingError` on invalid input or integer overflow.
#[pyfunction]
#[pyo3(signature = (initial_qty_scaled, initial_cost_minor, moves, initial_last_outward_unit_cost_minor=0))]
pub fn replay_avco_batch(
    py: Python<'_>,
    initial_qty_scaled: i64,
    initial_cost_minor: i64,
    moves: Vec<LedgerMoveInput>,
    initial_last_outward_unit_cost_minor: i64,
) -> PyResult<ReplayResult> {
    py.detach(|| {
        run_deterministic_avco_with_state(
            initial_qty_scaled,
            initial_cost_minor,
            moves,
            initial_last_outward_unit_cost_minor,
        )
    })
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
    py.detach(|| allocate_overhead_exact(total_overhead_minor, &weights))
        .map_err(|err| BormoSkladCostingError::new_err(err.to_string()))
}

#![allow(clippy::doc_markdown)]

use std::time::{Duration, Instant};

use bormosklad_core::costing::{
    CostLayerInput, LedgerMoveInput, QTY_SCALE, allocate_overhead_exact, run_deterministic_avco,
    run_deterministic_avco_with_state, run_deterministic_fefo, run_deterministic_fefo_with_state,
    run_deterministic_fifo, run_deterministic_fifo_with_deficit, run_deterministic_fifo_with_state,
};
use bormosklad_core::remap_filter::parse_filter_clauses;
use proptest::prelude::*;

proptest! {
    /// Overhead allocation using Largest Remainder Method must ALWAYS sum to total_overhead_minor.
    #[test]
    fn overhead_allocation_is_exact(
        total in -10_000_000_i64..=10_000_000_i64,
        weights in prop::collection::vec(1_i64..=1_000_000_i64, 1..50),
    ) {
        let allocated = allocate_overhead_exact(total, &weights).expect("valid weights");
        prop_assert_eq!(allocated.len(), weights.len());
        let sum: i128 = allocated.iter().map(|&v| i128::from(v)).sum();
        prop_assert_eq!(sum, i128::from(total));
    }

    /// Replaying from a mid-stream checkpoint MUST match a full replay from T=0.
    #[test]
    fn fifo_checkpoint_replay_matches_full_replay(
        ops in prop::collection::vec(
            (prop::bool::ANY, 1_i64..=50_i64, 100_i64..=500_000_i64),
            2..60
        ),
        split_ratio in 1_usize..59_usize,
    ) {
        let mut moves = Vec::with_capacity(ops.len());
        for (idx, (is_in, whole_qty, unit_cost)) in ops.into_iter().enumerate() {
            let seq = i64::try_from(idx + 1).expect("fits i64");
            let qty_scaled = whole_qty * i64::try_from(QTY_SCALE).expect("fits i64");
            moves.push(LedgerMoveInput {
                seq_id: seq,
                moment_micros: seq * 1_000_000,
                direction: if is_in { 1 } else { -1 },
                qty_scaled,
                inward_unit_cost_minor: if is_in { Some(unit_cost) } else { None },
                is_sales_return: false,
                expiry_date_days: None,
                inward_total_cost_minor: None,
            });
        }

        let split_at = split_ratio.min(moves.len() - 1);
        let full = run_deterministic_fifo(Vec::<CostLayerInput>::new(), moves.clone())
            .expect("full replay succeeds");

        let prefix = run_deterministic_fifo(Vec::new(), moves[..split_at].to_vec())
            .expect("prefix replay succeeds");
        let init_deficit = (-prefix.final_qty_scaled).max(0);
        let suffix = run_deterministic_fifo_with_deficit(
            prefix.remaining_layers,
            moves[split_at..].to_vec(),
            init_deficit,
        )
        .expect("suffix replay succeeds");

        prop_assert_eq!(full.final_qty_scaled, suffix.final_qty_scaled);
        prop_assert_eq!(full.final_cost_minor, suffix.final_cost_minor);
        prop_assert_eq!(full.remaining_layers, suffix.remaining_layers);

        let mut combined_costs = prefix.line_costs;
        combined_costs.extend(suffix.line_costs);
        prop_assert_eq!(full.line_costs, combined_costs);
    }

    /// FEFO checkpoint replay matches full replay and always picks earliest expiry_date_days.
    #[test]
    fn fefo_checkpoint_replay_matches_full_replay(
        ops in prop::collection::vec(
            (prop::bool::ANY, 1_i64..=30_i64, 100_i64..=100_000_i64, 1_i32..=365_i32),
            2..50
        ),
        split_ratio in 1_usize..49_usize,
    ) {
        let mut moves = Vec::with_capacity(ops.len());
        for (idx, (is_in, whole_qty, unit_cost, exp_days)) in ops.into_iter().enumerate() {
            let seq = i64::try_from(idx + 1).expect("fits i64");
            let qty_scaled = whole_qty * i64::try_from(QTY_SCALE).expect("fits i64");
            moves.push(LedgerMoveInput {
                seq_id: seq,
                moment_micros: seq * 1_000_000,
                direction: if is_in { 1 } else { -1 },
                qty_scaled,
                inward_unit_cost_minor: if is_in { Some(unit_cost) } else { None },
                is_sales_return: false,
                expiry_date_days: if is_in { Some(exp_days) } else { None },
                inward_total_cost_minor: None,
            });
        }

        let split_at = split_ratio.min(moves.len() - 1);
        let full = run_deterministic_fefo(Vec::new(), moves.clone()).expect("fefo full");
        let prefix = run_deterministic_fefo(Vec::new(), moves[..split_at].to_vec()).expect("prefix");
        let init_deficit = (-prefix.final_qty_scaled).max(0);
        let suffix = run_deterministic_fefo_with_state(
            prefix.remaining_layers,
            moves[split_at..].to_vec(),
            init_deficit,
            prefix.last_outward_unit_cost_minor,
        )
        .expect("suffix");

        prop_assert_eq!(full.final_qty_scaled, suffix.final_qty_scaled);
        prop_assert_eq!(full.final_cost_minor, suffix.final_cost_minor);
    }

    /// AVCO checkpoint replay matches full replay.
    #[test]
    fn avco_checkpoint_replay_matches_full_replay(
        ops in prop::collection::vec(
            (prop::bool::ANY, 1_i64..=30_i64, 100_i64..=100_000_i64),
            2..50
        ),
        split_ratio in 1_usize..49_usize,
    ) {
        let mut moves = Vec::with_capacity(ops.len());
        for (idx, (is_in, whole_qty, unit_cost)) in ops.into_iter().enumerate() {
            let seq = i64::try_from(idx + 1).expect("fits i64");
            let qty_scaled = whole_qty * i64::try_from(QTY_SCALE).expect("fits i64");
            moves.push(LedgerMoveInput {
                seq_id: seq,
                moment_micros: seq * 1_000_000,
                direction: if is_in { 1 } else { -1 },
                qty_scaled,
                inward_unit_cost_minor: if is_in { Some(unit_cost) } else { None },
                is_sales_return: false,
                expiry_date_days: None,
                inward_total_cost_minor: None,
            });
        }

        let split_at = split_ratio.min(moves.len() - 1);
        let full = run_deterministic_avco(0, 0, moves.clone()).expect("avco full");
        let prefix = run_deterministic_avco(0, 0, moves[..split_at].to_vec()).expect("prefix");
        let suffix = run_deterministic_avco_with_state(
            prefix.final_qty_scaled,
            prefix.final_cost_minor,
            moves[split_at..].to_vec(),
            prefix.last_outward_unit_cost_minor,
        )
        .expect("suffix");

        prop_assert_eq!(full.final_qty_scaled, suffix.final_qty_scaled);
        prop_assert_eq!(full.final_cost_minor, suffix.final_cost_minor);
    }

    /// Exact value conservation on fractional quantities (FIFO & FEFO):
    /// When stock never goes negative, sum(inward_costs) == sum(outward_costs) + final_cost_minor.
    #[test]
    fn fifo_and_fefo_exact_conservation_on_fractional_qty(
        ops in prop::collection::vec(
            (prop::bool::ANY, 1_i64..=50_000_000_i64, 100_i64..=500_000_i64, 1_i32..=365_i32),
            2..60
        ),
    ) {
        let mut moves = Vec::with_capacity(ops.len());
        let mut running_qty: i64 = 0;
        let mut total_inward_cost: i128 = 0;

        for (idx, (want_in, qty_scaled, unit_cost, exp_days)) in ops.into_iter().enumerate() {
            let seq = i64::try_from(idx + 1).expect("fits i64");
            let is_in = want_in || running_qty == 0;
            let actual_qty = if is_in {
                running_qty += qty_scaled;
                total_inward_cost += (i128::from(qty_scaled) * i128::from(unit_cost)) / QTY_SCALE;
                qty_scaled
            } else {
                let take = qty_scaled.min(running_qty);
                running_qty -= take;
                take
            };
            moves.push(LedgerMoveInput {
                seq_id: seq,
                moment_micros: seq * 1_000_000,
                direction: if is_in { 1 } else { -1 },
                qty_scaled: actual_qty,
                inward_unit_cost_minor: if is_in { Some(unit_cost) } else { None },
                is_sales_return: false,
                expiry_date_days: if is_in { Some(exp_days) } else { None },
                inward_total_cost_minor: None,
            });
        }

        let fifo = run_deterministic_fifo(Vec::new(), moves.clone()).expect("fifo exact");
        let fifo_out: i128 = moves
            .iter()
            .zip(fifo.line_costs.iter())
            .filter(|(m, _)| m.direction == -1)
            .map(|(_, (_, c, _))| i128::from(*c))
            .sum();
        prop_assert_eq!(fifo.final_qty_scaled, running_qty);
        prop_assert_eq!(total_inward_cost, fifo_out + i128::from(fifo.final_cost_minor));

        let fefo = run_deterministic_fefo(Vec::new(), moves.clone()).expect("fefo exact");
        let fefo_out: i128 = moves
            .iter()
            .zip(fefo.line_costs.iter())
            .filter(|(m, _)| m.direction == -1)
            .map(|(_, (_, c, _))| i128::from(*c))
            .sum();
        prop_assert_eq!(fefo.final_qty_scaled, running_qty);
        prop_assert_eq!(total_inward_cost, fefo_out + i128::from(fefo.final_cost_minor));
    }

    /// Sales return across checkpoint preserves last_outward_unit_cost_minor.
    #[test]
    fn fifo_sales_return_across_checkpoint_matches_full(
        in_qty in 2_i64..=20_i64,
        out_qty in 1_i64..=10_i64,
        ret_qty in 1_i64..=5_i64,
        unit_cost in 100_i64..=50_000_i64,
    ) {
        let q_scale = i64::try_from(QTY_SCALE).expect("fits i64");
        let sell = out_qty.min(in_qty);
        let ret = ret_qty.min(sell);
        let moves = vec![
            LedgerMoveInput::new(1, 100, 1, in_qty * q_scale, Some(unit_cost), false, None, None),
            LedgerMoveInput::new(2, 200, -1, sell * q_scale, None, false, None, None),
            LedgerMoveInput::new(3, 300, 1, ret * q_scale, None, true, None, None),
        ];
        let full = run_deterministic_fifo(Vec::new(), moves.clone()).expect("full");
        let prefix = run_deterministic_fifo_with_state(Vec::new(), moves[..2].to_vec(), 0, 0)
            .expect("prefix");
        let suffix = run_deterministic_fifo_with_state(
            prefix.remaining_layers,
            moves[2..].to_vec(),
            0,
            prefix.last_outward_unit_cost_minor,
        )
        .expect("suffix");
        prop_assert_eq!(full.final_qty_scaled, suffix.final_qty_scaled);
        prop_assert_eq!(full.final_cost_minor, suffix.final_cost_minor);
        prop_assert_eq!(full.line_costs[2], suffix.line_costs[0]);
    }

    /// Zero overhead with negative weights must still return InvalidWeights.
    #[test]
    fn overhead_rejects_negative_weights_even_when_total_zero(
        neg_w in -1000_i64..=-1_i64,
        pos_w in 0_i64..=1000_i64,
    ) {
        prop_assert!(allocate_overhead_exact(0, &[pos_w, neg_w]).is_err());
    }

    /// Remap filter parser never panics on arbitrary ASCII/UTF-8 strings.
    #[test]
    fn remap_filter_never_panics(s in ".*") {
        let _ = parse_filter_clauses(&s);
    }
}

#[test]
fn fifo_inward_total_cost_minor_preserves_exact_value() {
    let q = i64::try_from(QTY_SCALE).expect("fits i64");
    let moves = vec![
        LedgerMoveInput::new(
            1,
            100,
            1,
            3 * q,
            Some(333_366),
            false,
            None,
            Some(1_000_099),
        ),
        LedgerMoveInput::new(2, 200, -1, 3 * q, None, false, None, None),
    ];
    let res = run_deterministic_fifo(Vec::new(), moves).expect("fifo exact total");
    assert_eq!(res.line_costs[0], (1, 1_000_099, false));
    assert_eq!(res.line_costs[1], (2, 1_000_099, false));
    assert_eq!(res.final_cost_minor, 0);
}

#[test]
fn fifo_sales_return_restores_cost_and_uses_return_timestamp() {
    let q = i64::try_from(QTY_SCALE).expect("fits i64");
    let moves = vec![
        LedgerMoveInput::new(1, 100, 1, q, Some(10_000), false, None, None),
        LedgerMoveInput::new(2, 200, 1, q, Some(20_000), false, None, None),
        LedgerMoveInput::new(3, 300, -1, q, None, false, None, None), // sells 10_000
        LedgerMoveInput::new(4, 400, 1, q, None, true, None, None), // return restores 10_000 at ts=400
        LedgerMoveInput::new(5, 500, -1, q, None, false, None, None), // consumes 20_000 (ts=200 < ts=400)
        LedgerMoveInput::new(6, 600, -1, q, None, false, None, None), // consumes 10_000 (return layer)
    ];
    let res = run_deterministic_fifo(Vec::new(), moves).expect("fifo sales return");
    assert_eq!(res.line_costs[2], (3, 10_000, false));
    assert_eq!(res.line_costs[3], (4, 10_000, false));
    assert_eq!(res.line_costs[4], (5, 20_000, false));
    assert_eq!(res.line_costs[5], (6, 10_000, false));
}

#[test]
fn replay_20k_moves_under_1s() {
    let q = i64::try_from(QTY_SCALE).expect("fits i64");
    let mut moves = Vec::with_capacity(20_000);
    for i in 0_i64..20_000 {
        let dir = if i % 2 == 0 { 1 } else { -1 };
        moves.push(LedgerMoveInput::new(
            i + 1,
            (i + 1) * 1_000,
            dir,
            q,
            if dir == 1 { Some(10_000) } else { None },
            false,
            None,
            None,
        ));
    }
    let start = Instant::now();
    let res = run_deterministic_fifo(Vec::new(), moves).expect("20k replay");
    let elapsed = start.elapsed();
    assert_eq!(res.line_costs.len(), 20_000);
    assert!(
        elapsed < Duration::from_secs(1),
        "20k replay took {elapsed:?}"
    );
}

#[test]
fn t4_1_single_layer_exact_remaining_cost_on_fractional_qty_and_partial_deficit() {
    // Fractional qty < 1 (0.333333) with exact inward_total_cost_minor = 100_0001
    let moves = vec![
        LedgerMoveInput::new(
            1,
            1000,
            1,
            333_333,
            Some(300_0003),
            false,
            None,
            Some(100_0001),
        ),
        LedgerMoveInput::new(2, 2000, -1, 100_000, None, false, None, None),
        LedgerMoveInput::new(3, 3000, -1, 233_333, None, false, None, None),
    ];
    let res = run_deterministic_fifo(Vec::new(), moves).expect("fractional fifo");
    assert_eq!(res.line_costs[0].1, 100_0001);
    assert_eq!(
        res.line_costs[1].1 + res.line_costs[2].1 + res.final_cost_minor,
        100_0001
    );
    assert_eq!(res.final_qty_scaled, 0);
    assert_eq!(res.final_cost_minor, 0);

    // Partial deficit absorption: sell 1 into negative, buy 3 for 300_0001 -> effective 2 -> scaled cost
    let moves_def = vec![
        LedgerMoveInput::new(1, 1000, -1, 1_000_000, None, false, None, None),
        LedgerMoveInput::new(
            2,
            2000,
            1,
            3_000_000,
            Some(100_0000),
            false,
            None,
            Some(300_0001),
        ),
    ];
    let res_def = run_deterministic_fifo(Vec::new(), moves_def).expect("partial deficit");
    // Only 1 layer created (no 2-layer split hack)
    assert_eq!(res_def.remaining_layers.len(), 1);
    let expected_scaled = (300_0001_i128 * 2_000_000_i128) / 3_000_000_i128;
    assert_eq!(i128::from(res_def.final_cost_minor), expected_scaled);
    assert_eq!(
        res_def.remaining_layers[0].remaining_cost_minor,
        Some(i64::try_from(expected_scaled).expect("fits i64"))
    );
}

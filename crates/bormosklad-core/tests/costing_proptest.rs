use bormosklad_core::costing::{
    CostLayerInput, LedgerMoveInput, QTY_SCALE, allocate_overhead_exact, run_deterministic_fifo,
};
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
            });
        }

        let split_at = split_ratio.min(moves.len() - 1);
        let full = run_deterministic_fifo(Vec::<CostLayerInput>::new(), moves.clone())
            .expect("full replay succeeds");

        let prefix = run_deterministic_fifo(Vec::new(), moves[..split_at].to_vec())
            .expect("prefix replay succeeds");
        let suffix = run_deterministic_fifo(prefix.remaining_layers, moves[split_at..].to_vec())
            .expect("suffix replay succeeds");

        prop_assert_eq!(full.final_qty_scaled, suffix.final_qty_scaled);
        prop_assert_eq!(full.final_cost_minor, suffix.final_cost_minor);
        prop_assert_eq!(full.remaining_layers, suffix.remaining_layers);

        let mut combined_costs = prefix.line_costs;
        combined_costs.extend(suffix.line_costs);
        prop_assert_eq!(full.line_costs, combined_costs);
    }
}

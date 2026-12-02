# ADR-0002: Immutable Ledger, Zero-Float Arithmetic, and Monthly FIFO Checkpoints

- **Status:** Accepted
- **Date:** 2026-12-03

## Context
Existing open-source ERPs suffer from stock drift (mixing commitments with physical stock), IEEE 754 `float64` rounding drift ($0.0043226$ over $10^6$ rows), and 1500s ORM timeouts/deadlocks during backdated cost reposting.

## Decision
1. Separate inventory into three planes: commitments (`reserve_qty`, `intransit_qty`), append-only physical ledger (`stock_ledger` + `fifo_cost_layers`), and materialized balances + marketplace sync (`stock_balances` + `stock_sync_state`).
2. Strictly forbid `float`/`f64`: store money as `BIGINT` in $1/10\,000$ currency units (`MinorMoney`), quantities as `NUMERIC(18,6)` (`Qty` / `10^6`-scaled `i64` in Rust). Enforce `clippy::float_arithmetic = "deny"`.
3. Sort `(warehouse_id, assortment_id)` lexicographically before `SELECT ... FOR UPDATE` on `stock_balances` to eliminate deadlocks.
4. Persist `monthly_cost_checkpoints` on the 1st of each month (UTC) and execute backdated replays asynchronously in Rust (`replay_fifo_batch`) from the nearest clean checkpoint.
5. Verify invariants continuously via `proptest` (Rust) and `Hypothesis` (Python).

## Consequences
- Sub-second backdated recalculation even for 250k moves/year hot SKUs.
- Full audit trail via `is_active` + `doc_revision` without destructive ledger updates.

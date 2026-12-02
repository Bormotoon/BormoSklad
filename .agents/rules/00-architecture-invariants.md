---
trigger: always_on
---
# BormoSklad Core Architectural Invariants

1. **Zero-Float Rule:** Never use `float` (Python) or `f32`/`f64` (Rust) for monetary amounts, prices, costs, discounts, or quantities.
   - Money = `MinorMoney` (`int`, 1/10,000 currency unit, PostgreSQL `BIGINT`).
   - Quantities = `Qty` (`Decimal`, PostgreSQL `NUMERIC(18, 6)`), scaled by `10^6` into `i64` at the Rust FFI boundary.
2. **Modular Monolith Isolation:** Modules in `backend/bormosklad/modules/<name>` are independent bounded contexts. Never import internals of one module from another; communicate via `bormosklad.core.protocols`, explicit service facades, or orchestration in `api/` / `workers/`. Always verify with `make arch-check` (`import-linter`).
3. **Three Accounting Planes:** Keep commitments (`reserve_qty`, `intransit_qty`), immutable physical ledger (`stock_ledger`, `fifo_cost_layers`), and materialized balances + marketplace sync (`stock_balances`, `stock_sync_state`) strictly separated.
4. **Deterministic Locking:** Sort `(warehouse_id, assortment_id)` lexicographically by UUID before `SELECT ... FOR UPDATE` on `stock_balances`. Never lock rows in arbitrary document-line order.
5. **License Hygiene:** Never introduce proprietary/closed `ee/` directories or commercial-licensed dependencies (no AG Grid Enterprise, no MUI X Pro) into the core repository.

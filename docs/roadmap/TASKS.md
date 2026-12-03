# BormoSklad Master Task Backlog (Phases 0–4)

> Source: [bormosklad_python_rust.md](../todos/bormosklad_python_rust.md) Section 6.1.
> Status legend: `[ ]` todo | `[~]` in progress | `[x]` done

---

## Phase 0: Foundation & Accounting Core *(Months 1–1.5)*

- [x] **P0-01** Monorepo scaffolding (`uv` + `Cargo` workspace), `import-linter`, `basedpyright --strict`, `ruff`, `cargo clippy`, Docker Compose PG 18, CI workflow, AI-agent rules/skills.
- [x] **P0-02** PostgreSQL 18+ bootstrap & `FORCE RLS` integration test suite (`backend/tests/integration/test_rls_isolation.py` verifying Tenant A vs Tenant B isolation and `SET LOCAL` behavior under `bormosklad_app`).
- [x] **P0-03** UUIDv7 generator (`bormosklad/core/uuid7.py`) & tenant/department/warehouse CRUD repositories (`modules/iam`, `modules/catalog`).
- [x] **P0-04** Immutable `stock_ledger` + `stock_balances` + deterministic `(warehouse_id, assortment_id)` `FOR UPDATE` locking (`modules/inventory`).
- [x] **P0-05** Fast-path FIFO/AVCO/FEFO posting + `STRICT_BLOCK` vs `PERMISSIVE` negative-stock policy (`modules/costing` + `modules/inventory`).
- [x] **P0-06** `monthly_cost_checkpoints` snapshotter + Procrastinate deduplicated `costing.repost_sku` backdated replay calling `bormosklad_core.replay_fifo_batch` + batched `UNNEST` writeback.
- [x] **P0-07** Extend `crates/bormosklad-core` costing engine: AVCO, FEFO (`expiry_date ASC`), sales returns (restored cost with new receipt timestamp), and 100,000+ `proptest` + `Hypothesis` verification (< 1s for 20k rows from checkpoint).
- [x] **P0-08** `pgroll` + `Squawk` migration pipeline integration in CI and local `Makefile`.

## Phase 1: Working MVP — Inventory, Trade & Remap 1.2 Core *(Months 2–4)*

- [x] **P1-01** Polymorphic catalog (`product`, `variant`, `service`, `bundle` up to 50 components with lock-after-first-op) + counterparties + warehouses.
- [x] **P1-02** Core document lifecycle (`docs`): `customerorder`, `purchaseorder`, `supply`, `demand`, `salesreturn`, `purchasereturn`, `move`, `enter`, `loss` with `applicable`, `revision`, `document_links`, `syncId` idempotency, and overhead allocation.
- [x] **P1-03** Three-plane reservation & intransit mechanics (`reserve_qty`, `intransit_qty`, `available_qty = stock + intransit - reserve`).
- [x] **P1-04** Native REST/OpenAPI 3.1 API (`/api/v2/`) with cursor pagination, UTC ISO-8601, `Idempotency-Key`.
- [x] **P1-05** MoySklad Remap 1.2 facade (`/api/remap/1.2/`): Basic/Bearer auth (`/security/token` + scoped keys), `meta` graph, `model_fields_set` PUT semantics, `syncId`, bulk up to 1000, rate-limit headers (`X-RateLimit-*`, `X-Lognex-*`).
- [x] **P1-06** Remap 1.2 Rust AST filter compiler (`bormosklad_core.parse_remap_filter` → SQLAlchemy Core with allowlist & `pg_trgm`) + `expand` DataLoader (depth ≤ 3, limit ≤ 100, `permitted: false`).
- [x] **P1-07** Document PDF printing via Typst in `bormosklad_core.printing` (UPD, TORG-12, Invoice, Picking List).
- [x] **P1-08** Remap 1.2 contract test suite using official MoySklad Python/TS SDKs with swapped `basePath`.
- [x] **P1-09** Base Web UI (`frontend/`: React + TS + Tailwind/shadcn + TanStack Table + `react-data-grid`).

## Phase 2: Finance, RBAC, Marketplaces, Reports & MCP *(Months 5–7)*

- [x] **P2-01** Finance & settlements (`modules/finance`): `paymentin`, `paymentout`, `cashin`, `cashout`, counterparty balances, commission trade, Cashflow & P&L.
- [x] **P2-02** Reports (`modules/reporting`): Stock (with weighted average aging), Turnover, Profitability (returns attributed to original sale owner), Settlements.
- [x] **P2-03** Lots (FEFO), serial numbers, address storage (zones & slots).
- [x] **P2-04** Dual-representation custom attributes (`attributes_json` + `entity_attribute_index` + `customentity`).
- [x] **P2-05** RBAC/ABAC: departments, warehouse scoping, `can_view_cost` masking across all APIs/print/MCP, closed periods, `/trash` (with restore), `/audit`, `/async`.
- [x] **P2-06** Marketplace State Table (`stock_sync_state`) + Reconciliation workers for Ozon, Wildberries, Yandex Market.
- [x] **P2-07** ZPL/TSPL thermal label editor & generator (`GS1-128`, `DataMatrix` with FNC1) + lightweight Print Agent.
- [x] **P2-08** Transactional webhook dispatcher (`webhook`, `webhookstock`) with `requestId`, `X-Lognex-WebHook-Disable`, and DLQ replay.
- [x] **P2-09** Built-in MCP server (Python `mcp` SDK, structurally read-only default + human-confirmed draft writes + `can_view_cost` enforcement).

## Phase 3: Offline Retail (POS), Compliance & Ecosystem *(Months 8–10)*

- [x] **P3-01** Offline POS & TSD client (`apps/pos/`: Tauri v2 + SQLite WAL + React UI, < 15 MB binary).
- [x] **P3-02** POS API 1.0 (`/api/posap/1.0/`) & Fiscal API 1.0 adapter (RSA `X-Lognex-Fiscal-Signature`).
- [x] **P3-03** Chestny ZNAK (GIS MT) permissive mode plugin (1.5s timeout → Local Module fallback).
- [x] **P3-04** 1C CommerceML 2.0 exchange adapter.
- [x] **P3-05** Vendor API 1.0 (JWT + JTI replay protection, `<widgets>`, `<buttons>`, `POST /context/{contextKey}`, JS Widget SDK).
- [x] **P3-06** Optional Gotenberg Docker profile for `.xlsx`/`.docx` `customtemplate` rendering.

## Phase 4: Light MRP, OLAP Analytics & MoySklad Migrator *(Months 11–13)*

- [x] **P4-01** Extended light manufacturing (`processingplan`, `processingstage`, `productiontask`, `processing` with MoySklad equal-cost compat + weighted cost distribution).
- [x] **P4-02** Slot-level TSD inventory count & automation scenarios engine.
- [x] **P4-03** Analytical marts via DuckDB (`pg_duckdb`) / Polars (+ optional ClickHouse for Tier 3).
- [x] **P4-04** `bormosklad-migrate` CLI to migrate catalogs, stock, and open orders from cloud MoySklad via Remap 1.2.
- [x] **P4-05** Helm charts, Tier 3 load test (100M+ ledger rows, 33+ docs/s burst), OpenAPI portal.

# Changelog

All notable changes to **BormoSklad** are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

[Русская версия](CHANGELOG.md)

## [1.1.0] — 2026-12-11

**BormoBridge ↔ BormoStats security, performance, and reliability upgrade (HTTP moved outside PostgreSQL transactions, batched SQL, batch FBS delegation, PIM catalog sync, and diagnostics).**

### Added

- **Batch FBS delegation & diagnostics:**
  - `POST /api/v2/integrations/bridge/fbs-stock-delegate-batch`, `warehouse_id` filtering, and dedicated `delegate_fbs_stocks` toggle.
  - `POST /api/v2/integrations/bridge/ping` and frontend `pingBridge()` for live peer health and latency checks.
- **PIM catalog enrichment:** `fetch_peer_catalog_cards_with_pool` fetches marketplace cards/barcodes from BormoStats during initial reconcile and `/sync-now`.
- **OPEX tombstones & incremental pull:** `include_deleted` and `updated_since` query parameters on `GET /api/v2/integrations/bridge/opex` plus `is_deleted` on `BridgeOpexExpenseItem`.
- **Configuration & handshake:** added `BORMO_BRIDGE_SELF_URL` and `tenant_id` in `BridgeConnectResponse`.

### Changed & Fixed

- **Security:** enforced shared-secret HMAC verification for peer pairing codes (`verify_and_consume_peer_pairing_code`), added `vendor_jti_nonces` HMAC replay protection on mutating endpoints, and tightened SSRF protection (IPv4-mapped IPv6 + DNS resolution).
- **Data integrity:**
  - Fixed Procrastinate outbox `queueing_lock` collisions that could drop incremental COGS/OPEX updates (`lock` per tenant + batch-hashed `queueing_lock`).
  - `sync_fbo_mirror_stocks_in_tx` now zeroes depleted SKUs on FBO mirror warehouses.
  - Fixed `import_bridge_realization_in_tx` unit pricing (`gross_sales_minor / qty_sold`) and preserved net-return lines in `attributes_json["return_lines"]`.
- **Performance & state sync:**
  - Moved outbound HTTP pushes outside PostgreSQL transactions (`push_bridge_cogs_with_pool`, `push_bridge_opex_with_pool`) with 1,000-item chunking and retry/backoff.
  - Replaced N+1 SQL loops in COGS calculation (`_batch_compute_non_bundle_costs`), `upsert_bridge_sku_links`, and `sync_fbo_mirror_stocks_in_tx` with batched `ANY` / `UNNEST` queries.
  - Added bidirectional `PUT /options` and `POST /disconnect` sync with `X-BormoBridge-Origin` loop protection.

## [1.0.0] — 2026-12-11

First public release of **BormoSklad** — an open-source, self-hosted inventory, trade, retail, and light MRP platform powered by **Python 3.13/3.14 + Rust (PyO3/Maturin) + PostgreSQL 18+**.

### Highlights

- **Accounting & Computational Core (Python + Rust)**
  - Modular monolith with 11 strictly isolated bounded contexts (`iam`, `catalog`, `docs`, `inventory`, `costing`, `finance`, `mrp`, `retail`, `reporting`, `printing`, `integrations`) verified in CI by `import-linter`.
  - Strict zero-float arithmetic (`BIGINT` in `1/10,000` currency units, `NUMERIC(18,6)` for quantities, `#![deny(clippy::float_arithmetic)]` and `#![forbid(unsafe_code)]` in Rust).
  - Append-only `stock_ledger`, three separated accounting planes (`reserve_qty`, `intransit_qty`, `available_qty`), deterministic `FOR UPDATE` lock ordering (0 deadlocks), and `monthly_cost_checkpoints`.
  - Deterministic **FIFO**, **AVCO**, and **FEFO** costing replay in Rust (`19.74 ms` for 20,000 SKU moves), verified with `proptest` and `Hypothesis`.
  - PostgreSQL 18+ multi-tenancy with mandatory `FORCE ROW LEVEL SECURITY` (`SET LOCAL app.tenant_id`), UUIDv7 keys, and transactional **Procrastinate** job queue (14 SQL migrations + `pgroll` + `Squawk`).

- **Documents, WMS, Light MRP & Finance**
  - 21 document types with post/unpost revisions, document links, `/trash` + `/restore`, closed accounting periods, and spreadsheet paste (`Ctrl+V`).
  - Address storage (zones & bin slots), lots, serial numbers, slot-level inventory counts, **Wave Picking**, **Min-Max auto-reorder**, and reporting (stock aging, turnover, profitability, **ABC/XYZ** stockout forecast, OLAP).
  - Light manufacturing (**MRP**): Bills of Materials, stages, production tasks, and completions.
  - Finance: payments, cash orders, cashflow articles, settlements, P&L, Cashflow, **`1CClientBankExchange v1.02/v1.03`** statement import/export, multicurrency with **CBR** sync, and discount/loyalty programs.
  - Embedded Rust **Typst PDF** rendering (~244 ms for UPD, TORG-12, Invoice, Act, Picking List), **ZPL II / TSPL** thermal label studio (GS1 DataMatrix, GS1-128, EAN-13), and optional **Gotenberg** office template profile.

- **APIs, MoySklad Compatibility, Retail POS & Ecosystem**
  - **5 protocol surfaces**: native `/api/v2/` (OpenAPI 3.1, SSE), **MoySklad Remap 1.2 (`/api/remap/1.2/`)** facade with Rust filter AST parser, **POS API 1.0**, **Vendor API 1.0** (JWT + JTI), and built-in **MCP server (`/mcp`)** for AI agents.
  - **1-Click BormoBridge v1 ↔ BormoStats**: bidirectional sync for FIFO/AVCO COGS, mirrored FBO warehouses, realization reports, OPEX, replenishment drafts, and PIM catalog.
  - Marketplace connectors (Wildberries, Ozon, Yandex Market — `stock_sync_state`, FBS 2.0, SGTIN/ZPL), formalized EDI **UPD 5.03 XML** (`ON_NSCHFDOPPR`), **1C CommerceML 2.0**, webhooks with DLQ replay, and **`bormosklad-migrate`** CLI.
  - Native offline POS desktop app **`apps/pos/`** (Tauri v2 + SQLite WAL + React), Chestny ZNAK permissive validation (1.5s Local Module fallback), Fiscal API 1.0, and ESC/POS.
  - **React 19 + Tailwind CSS 4 + TanStack Table** Web UI, multi-stage **Dockerfile**, **Docker Compose**, and **Kubernetes Helm Chart**.

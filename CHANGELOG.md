# Changelog

All notable changes to **BormoSklad** are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

> [Русская версия (Russian)](CHANGELOG.ru.md)

## [1.2.0] — 2026-12-27

**Enterprise hardening, modular React 19 UI rewrite, +16 MoySklad Remap 1.2 entities, PostgreSQL 18 partition automation & composite tenant FKs, fail-closed Offline POS, and multi-process observability.**

### Added

- **Database & PostgreSQL 18+ Migrations (`0014`–`0018`):**
  - Automatic monthly partition creation (`fn_ensure_future_partitions`) with safe default-partition draining (`OVERRIDING SYSTEM VALUE` for `stock_ledger`, `created_at` for `audit_events`) and strict non-owner privilege isolation.
  - Composite tenant-scoped foreign keys (`0015_composite_tenant_fks.sql`) enforcing multi-tenant referential integrity at the database level.
  - PostgreSQL-backed API rate limiting & costing schema updates (`0016`), `LISTEN/NOTIFY` event infrastructure & blob storage metadata (`0017`), and BormoBridge default option fixups (`0018`).
- **MoySklad Remap 1.2 & Migration CLI:**
  - Implemented 16 additional Remap 1.2 entities with full RBAC/ABAC and cost masking: `productfolder`, `pricetype`, `contract`, `project`, `employee`, `group`, `customentity`, `paymentin`, `paymentout`, `cashin`, `cashout`, `retailstore`, `retailshift`, `processingplan`, `processing`, and `/entity/bundle/{id}/components`.
  - Added `?search=` full-text filtering across products, assortment, counterparties, and documents, plus lightweight `MetaArray` positions in list responses (expanding full `rows` on `expand=positions` or `fields=stock`).
  - Added bundle component migration to `bormosklad-migrate` and a full live PostgreSQL 18 end-to-end migration test (`test_migrator_e2e.py`).
- **Web Frontend (`frontend/` — React 19):**
  - Migrated routing and server state to **`@tanstack/react-router`** and **`@tanstack/react-query`**.
  - Split monolithic `ErpModules.tsx` into lazy-loaded feature modules (`catalog`, `documents`, `finance`, `iam`, `integrations`, `mrp`, `refs`, `reports`, `retail`, `shared`).
  - Added dedicated `/catalog/$id` product detail, `/documents/$id` document editor (lines, VAT, bps discounts, overheads, PDF/UPD 5.03 XML, attachments), and `/reports` (stock, turnover, profitability, settlements, ABC/XYZ, ledger, inventory, wave picking, Min-Max) screens.
  - Added cursor pagination ("Load More" via `useInfiniteQuery`), live SSE background-job status indicator, and Zero-Float input parsing (`frontend/src/utils/money.ts`).
- **Offline POS (`apps/pos/` — Tauri v2 + SQLite WAL):**
  - Added cashier authentication (`/api/v2/iam/tokens`), retail shift open/close (`/api/posap/1.0/entity/retailshift`), receipt returns, and LAN ESC/POS TCP printing (`pos_print_tcp` with SSRF/LAN validation).
  - Added GIS MT CDN discovery (`/api/v4/true-api/cdn/info`), cached CDN host + reused `reqwest::Client`, FFD 1.2 Tag `1260`/`1265` support, and Local Module Basic Auth.
- **Rust Core & Printing (`crates/bormosklad-core`):**
  - Added `^CI28` UTF-8 encoding header to all ZPL II thermal label formats (`datamatrix`, `gs1_128`, `ean13`, `price_tag`).
  - Added currency-aware `amount_in_words()` supporting `RUB`, `USD`, `EUR`, and neutral currencies.
  - Updated all 5 embedded Typst PDF templates (`upd`, `torg12`, `invoice`, `act`, `picking_list`) with OKEI codes, VAT labels (including `5%`, `7%`, `22%`, and `Без НДС`), discounts, amount-in-words, and KIZ marking codes.
- **Observability & CI:**
  - Added `# HELP` / `# TYPE` annotations, label escaping, Procrastinate task counters (`bormosklad_worker_tasks_total`), and multi-process PID snapshot merging (`PROMETHEUS_MULTIPROC_DIR`) to `/metrics`.
  - Added `cargo audit`, `pytest-cov` coverage reporting, and a live SPA + FastAPI + PostgreSQL 18 E2E smoke test (`test_e2e_smoke_spa.py`) in CI.

### Changed

- **Costing & Reporting:**
  - Applied exact effective exchange rates (`multiplicity` and `is_indirect`) across P&L, Profitability, Counterparty Settlements, and OLAP marts.
  - Unified MRP production task execution into a single `processing` document (replacing separate `loss`/`enter` documents) and triggered `run_matching_scenarios` on document `CREATE`, `POST`, and `UNPOST`.
  - Eliminated N+1 queries in `build_wave_picking_list` via batched FEFO lot loading, and deducted open `production_tasks` in Min-Max `evaluate_reorder_rules`.
  - Fanned out periodic CBR rates, marketplace reconciliation, and monthly checkpoint jobs into per-tenant Procrastinate tasks.
- **Documentation & Branding:**
  - Rewrote `README.md` (English primary) and `README.ru.md` (Russian) with new BormoSklad logo, vector architecture and benchmark infographics, UI screenshots gallery, beginner Quick Start, and collapsible technical deep dives.
  - Added new DonationAlerts support banners (`docs/images/donate_banner_en.png`, `docs/images/donate_banner_ru.png`).

### Fixed

- **Costing & Inventory:**
  - Fixed `move` cascade costing to update both `inward_unit_cost_minor` and `inward_total_cost_minor`, prevent circular move loops, preserve `initial_cost_minor` on layer restore, and retry on concurrent `recalc_version` increments.
  - Fixed backdated `inventory` documents to compute `expected_qty` as of `doc.moment` from `stock_ledger`.
  - Excluded virtual FBO mirror warehouses (`is_fbo_mirror IS FALSE`) from BormoBridge COGS computation.
  - Added full cursor/offset pagination to Ozon and Yandex Market order fetch adapters (`max_pages=50`).
- **Database, PgBouncer & Helm:**
  - Fixed `DB_PREPARE_THRESHOLD` default to `None` (instead of `0`, which forces immediate prepared statements in `psycopg 3`) for PgBouncer transaction-pooling safety.
  - Resolved Helm `post-install` / `wait-for-migrations` deployment deadlock and fixed all SQL migrations to pass `squawk-cli` cleanly.
- **Finance & Posting:**
  - Added `SELECT ... FOR UPDATE` on payment updates/deletes to prevent double counterparty balance rollbacks, fixed closed-period checks to use `max(doc_type, "*")`, and emitted OPEX tombstones when toggling `include_in_mp_pnl` or `applicable`.
  - Fixed `_metadata_only` posting fast-path so `attributes_json` changes on monetary documents (`commissionreportin/out`, `pricelist`, `processing`) are never skipped, and updated `counterparty_balances` for service-only documents.

### Security

- Replaced in-memory SSE tickets with stateless HMAC-signed tickets backed by single-use PostgreSQL JTI nonces (multi-worker & Kubernetes safe) and bypassed GZip buffering on `text/event-stream`.
- Enforced PostgreSQL-backed rate limiting across all Remap 1.2 endpoints and applied an explicit allowlist on `employees_table` in `expand=owner` so `password_hash` can never leak.
- Enforced `allowed_warehouse_ids` ABAC filtering across all warehouse, turnover, and profitability reports.
- Separated catalog file downloads (`/api/v2/catalog/files/{id}/download`, `catalog:read`) from document file downloads (`/api/v2/documents/files/{id}/download`, `docs:read`) and cleaned up orphan blobs on failed DB inserts.
- Enforced revoked-token checks on `POST /api/v2/iam/tokens`.
- Hardened Offline POS Chestny ZNAK verification: added `expireDate` validation and set `allow_offline_structural_fallback=false` (fail-closed) by default.

---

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

---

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

<div align="center">

<img src="docs/images/logo.png" alt="BormoSklad logo" width="136" height="136">

# BormoSklad

**Open-source, self-hosted inventory, trade, retail, and light MRP platform with protocol compatibility for MoySklad.**<br>
Warehouse ledger, deterministic FIFO/AVCO/FEFO costing, finance, serialization & labeling, offline POS, and manufacturing — on your own infrastructure, under your own control, with zero cloud vendor lock-in.

[![CI](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Bormotoon/BormoSklad?label=release&color=0E7490)](https://github.com/Bormotoon/BormoSklad/releases/latest)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-059669.svg)](LICENSE)
[![SDK & MCP: Apache-2.0 / MIT](https://img.shields.io/badge/SDK_%26_MCP-Apache--2.0_%2F_MIT-0284C7.svg)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/Bormotoon/BormoSklad?color=6D28D9)](https://github.com/Bormotoon/BormoSklad/commits/main)
<br>
[![Python 3.13/3.14](https://img.shields.io/badge/Python-3.13%20%7C%203.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Rust 2024 + PyO3](https://img.shields.io/badge/Rust_2024-PyO3_%2B_Maturin-EA580C?logo=rust&logoColor=white)](crates/bormosklad-core/Cargo.toml)
[![FastAPI + Granian](https://img.shields.io/badge/FastAPI-Granian_ASGI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL 18+](https://img.shields.io/badge/PostgreSQL-18%2B_FORCE_RLS-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![React 19](https://img.shields.io/badge/React-19_%2B_Tailwind_4-149ECA?logo=react&logoColor=white)](https://react.dev/)
[![Tauri v2 POS](https://img.shields.io/badge/POS-Tauri_v2_%2B_SQLite_WAL-F59E0B?logo=tauri&logoColor=white)](apps/pos/README.md)
[![Docker & Helm](https://img.shields.io/badge/Deploy-Docker_%26_Helm-2496ED?logo=docker&logoColor=white)](docker-compose.yml)
<br>
[![Donate](https://img.shields.io/badge/%E2%9D%A4-Support%20the%20project-E53935)](https://www.donationalerts.com/r/bormotoon)
[![BormoStats Bridge](https://img.shields.io/badge/BormoFactory-BormoStats_Bridge_v1-0E7490)](https://github.com/Bormotoon/BormoStats)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[Русский](README.md) · **English**

[Why BormoSklad](#-why-bormosklad) ·
[Features](#-features) ·
[Screenshots](#-screenshots) ·
[Quick Start](#-quick-start) ·
[Architecture](#-architecture) ·
[Benchmarks](#-performance--benchmarks) ·
[API & Protocols](#-api--protocols) ·
[Configuration](#-configuration) ·
[Security](#-security) ·
[Docs](#-documentation) ·
[Donate](#-support-the-project)

</div>

<br>

<p align="center">
  <img src="docs/screenshots/catalog.png" alt="BormoSklad Web UI: polymorphic product catalog, purchase prices, on-hand stock, reserves, and available quantities across warehouses" width="100%">
</p>

> [!NOTE]
> All screenshots show a **fictional demo company («SeverTrade LLC»)** captured from the real production builds of the Web UI and POS client against a mocked API via [`scripts/generate_readme_screenshots.py`](scripts/generate_readme_screenshots.py). No real business data is shown. *(The current Web UI and POS interface is localized in Russian.)*

---

## 💡 Why BormoSklad

Small and mid-sized commerce and manufacturing teams usually face an uncomfortable trade-off:
- **Cloud ERP SaaS platforms** (such as MoySklad) are easy to adopt, but keep your purchase prices, margins, and supplier data on third-party servers while enforcing strict API rate limits and per-seat pricing.
- **Heavyweight enterprise ERPs** demand lengthy rollouts, complex infrastructure, and break compatibility with existing MoySklad integrations and tooling.

**BormoSklad** bridges that gap as a **fully open-source, self-hosted ERP platform** (zero closed `ee/` folders, zero paywalls on RBAC, audit logs, or FIFO costing), engineered around one foundational rule:

> **Python owns orchestration and business domain · Rust owns hot computational and system paths · PostgreSQL 18+ owns transactional truth.**

You get an immutable zero-float stock ledger, sub-second backdated FIFO recalculation in Rust (`19.7 ms` for 20,000 movements), a protocol-compatible **MoySklad JSON API 1.2 (`/api/remap/1.2/`)** facade, a native **Tauri v2** offline POS terminal, a built-in **MCP server** for AI agents, and a 1-click bidirectional bridge to **[BormoStats](https://github.com/Bormotoon/BormoStats)** marketplace analytics.

---

## ✨ Features

<table>
<tr>
<td width="50%" valign="top">

### 📦 Inventory, Catalog & Exact Costing

- **Polymorphic Assortment**: products (`product`), variants (`variant`), bundles (`bundle` up to 50 components, locked after first stock movement), services (`service`), and lots/batches (`consignment`)
- **Three Strict Accounting Planes**:
  1. Commitments (`reserve_qty`, `intransit_qty`, `available = stock + intransit - reserve`)
  2. Append-only physical ledger (`stock_ledger`, `fifo_cost_layers`) — zero destructive `UPDATE`s
  3. Materialized balances & sync state (`stock_balances`, `stock_sync_state`)
- **Deterministic Rust Costing Engine**: **FIFO**, **AVCO**, and **FEFO** (`expiry_date ASC`), sales returns restoring cost layers, landed overhead allocation, and monthly checkpoints (`monthly_cost_checkpoints`) for sub-second backdated replay
- **WMS & Warehouse Automation**: address storage zones & bin slots (`A-01-01`), serial numbers, lot tracking, slot-level TSD inventory counts, **Wave Picking**, and **Min-Max auto-reorder** rules with automated draft generation (`BUY` / `MOVE` / `MANUFACTURE`)
- **21 Document Types**: supply, demand, customer/purchase orders, sales/purchase returns, internal moves, stock entries, write-offs, inventory counts, production, retail sales/returns, invoices, tax invoices, commission reports, internal orders, and price lists — with Excel paste (`Ctrl+V`), post/unpost revisions, document links, and soft-delete `/trash` + `/restore`

</td>
<td width="50%" valign="top">

### 🏭 Light MRP, Finance & Reporting

- **Light Manufacturing (MRP)**: Bills of Materials (`processingplan`), production stages (`processingstage`), production tasks (`productiontask`), and completions (`processing`) with MoySklad-compatible equal-cost or weighted cost distribution plus processing overhead
- **Finance & Settlements**: incoming/outgoing bank payments (`paymentin`, `paymentout`), cash orders (`cashin`, `cashout`), cashflow articles, counterparty balances, commission trade, **P&L**, and **Cashflow** reports
- **Bank Exchange (`1CClientBankExchange v1.02 / v1.03`)**: statement import (`kl_to_1c.txt`) with deduplication and automatic counterparty matching + payment order export
- **Multicurrency & Loyalty**: currency directory with automated **Central Bank (CBR)** exchange-rate sync, plus personal, cumulative, and bonus discount programs
- **Analytics & Reporting**: stock valuation with weighted average aging, turnover, profitability (returns attributed to original sale owner), **ABC/XYZ** classification with `days_until_stockout` forecast, and OLAP marts (DuckDB / Polars / optional ClickHouse)
- **Instant Document & Thermal Printing**:
  - **Embedded Rust Typst PDF** (~240 ms): **UPD**, **TORG-12**, **Invoice**, **Act**, **Picking List**
  - **ZPL II (Zebra) & TSPL (TSC / Godex) Label Studio**: live millimeter preview (203/300 DPI), **GS1 DataMatrix** (FNC1), **GS1-128**, **EAN-13**, price tags + Print Agent
  - Optional **Gotenberg** Docker profile for legacy `.xlsx` / `.docx` custom templates

</td>
</tr>
<tr>
<td valign="top">

### 🛒 Offline Retail (POS), EDI & Marking

- **Offline POS & TSD App (`apps/pos/`)**: lightweight **Tauri v2 + SQLite WAL + React** desktop client (< 15 MB), offline barcode/catalog cache, crash-safe WAL receipt queue with client-generated `syncId`, loyalty cards, and Cash / Card / SBP payment methods
- **Chestny ZNAK (GIS MT) Marking**: permissive-mode DataMatrix validator with a strict `1.5s` timeout and automatic failover to the **Local Module**
- **Fiscalization**: **POS API 1.0 (`/api/posap/1.0/`)**, ESC/POS local receipt encoding, and **Fiscal API 1.0** cloud adapter with RSA signatures (`X-Lognex-Fiscal-Signature`)
- **Formalized EDI (UPD 5.03 XML)**: generation and import of `ON_NSCHFDOPPR` XML documents with serialized **KIZ** and batch **OSU** marking support

</td>
<td valign="top">

### 🔌 Integrations, Ecosystem & AI (MCP)

- **1-Click BormoBridge v1 ↔ [BormoStats](https://github.com/Bormotoon/BormoStats)**: seamless bidirectional sync of FIFO/AVCO COGS, mirrored WB/Ozon/YM FBO warehouses, realization reports, OPEX expenses into P&L, replenishment drafts, and PIM catalog enrichment
- **Marketplaces (Wildberries, Ozon, Yandex Market)**: state-table stock sync (`stock_sync_state`), reconciliation workers, and **FBS 2.0** (shipments, SGTIN binding, ZPL shipping stickers)
- **MoySklad Protocol Compatibility**: **Remap 1.2 (`/api/remap/1.2/`)** facade + **`bormosklad-migrate`** CLI tool to migrate catalogs, stock, and open orders from cloud MoySklad
- **1C CommerceML 2.0, Webhooks & Vendor API 1.0**: `import.xml`/`offers.xml` exchange, transactional webhooks (`webhook`, `webhookstock`) with **DLQ** replay, and **Vendor API 1.0** (JWT + JTI replay protection + JS Widget SDK)
- **Built-in MCP Server (`/mcp`)**: connect AI coding & operations agents (Claude, Cursor, Antigravity) — structurally **read-only by default**, human-confirmed draft creation, and strict `can_view_cost` enforcement

</td>
</tr>
</table>

### Project Principles & Boundaries

- ✅ **100% Open Source with no enterprise paywalls**: RBAC/ABAC, `FORCE RLS`, audit trails, FIFO/AVCO/FEFO, Remap 1.2, MCP, POS, and Helm charts all ship in the core repository (no closed `ee/` directories).
- ✅ **Zero external cloud dependency**: all data, credentials, PDF rendering, and costing execute locally on your own hardware.
- ✅ **Minimal operational footprint**: no Redis, RabbitMQ, or Kafka required out of the box — PostgreSQL 18+ powers both transactional storage and the background job queue (**Procrastinate**).

---

## 📸 Screenshots

<table>
<tr>
<td width="50%"><img src="docs/screenshots/docs.png" alt="Documents screen: 21 document types, Excel paste, post/unpost controls, Typst PDF printing, and UPD 5.03 XML export"><br><sub><b>Documents &amp; Printing</b> — 21 document types, spreadsheet paste (`Ctrl+V`), post/unpost revisions, instant Typst PDF (UPD, TORG-12, Invoice, Act, Picking List), and UPD 5.03 XML export</sub></td>
<td width="50%"><img src="docs/screenshots/labels.png" alt="ZPL II and TSPL thermal label editor with millimeter preview and live GS1 DataMatrix commands"><br><sub><b>Thermal Label Studio (ZPL II / TSPL)</b> — live millimeter canvas (203/300 DPI), GS1 DataMatrix, GS1-128, EAN-13, price tags, and instant Rust-generated printer commands</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/integrations.png" alt="Integrations screen: connected BormoStats Bridge v1, webhooks, DLQ replay, CommerceML, UPD 5.03 XML import, and FBS shipments"><br><sub><b>Integrations &amp; BormoStats Bridge</b> — 1-click BormoStats sync (FIFO COGS, FBO mirrors, OPEX), transactional webhooks with DLQ, CommerceML 2.0, UPD 5.03 import, and FBS 2.0 shipments</sub></td>
<td><img src="docs/screenshots/finance.png" alt="Finance screen: P&L, Cashflow, cashflow articles, payments list, and 1CClientBankExchange import/export"><br><sub><b>Finance &amp; Bank Exchange</b> — P&amp;L, Cashflow, payment articles, bank/cash orders, and `1CClientBankExchange v1.02/1.03` statement import &amp; export</sub></td>
</tr>
</table>

<details>
<summary><b>More screenshots</b> — Directories &amp; ABC/XYZ, Light MRP, Retail Shifts, IAM/RBAC &amp; Audit, Offline POS</summary>
<br>
<table>
<tr>
<td width="50%"><img src="docs/screenshots/refs.png" alt="Directories screen: organizations, warehouses with address slots, counterparties, CBR currencies, discounts, Min-Max auto-reorder, and ABC/XYZ report"><br><sub><b>Directories, Min-Max &amp; ABC/XYZ</b> — organizations, warehouses &amp; bin slots, CBR currency rates, discounts, Min-Max auto-reorder, and ABC/XYZ stockout forecast</sub></td>
<td width="50%"><img src="docs/screenshots/mrp.png" alt="Light MRP screen: Bills of Materials and production tasks"><br><sub><b>Light Manufacturing (MRP)</b> — Bills of Materials (BOM) with yield &amp; overhead, plus planned and completed production orders</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/retail.png" alt="Retail screen: retail stores and cash register shifts"><br><sub><b>Retail &amp; Cash Shifts</b> — point-of-sale outlets linked to warehouses and legal entities, open/close shift management</sub></td>
<td><img src="docs/screenshots/iam.png" alt="IAM screen: RBAC roles with cost visibility toggle, employees, closed editing periods, and audit log"><br><sub><b>IAM, RBAC &amp; Audit</b> — roles with `can_view_cost` masking, employees, closed accounting periods, and immutable audit trail</sub></td>
</tr>
<tr>
<td colspan="2" align="center"><img src="docs/screenshots/pos.png" alt="BormoSklad Offline POS app built with Tauri v2 and SQLite WAL" width="76%"><br><sub><b>Offline POS Client (`apps/pos/`)</b> — native Tauri v2 + SQLite WAL terminal: barcode &amp; DataMatrix scanning, loyalty cards, Cash / Card / SBP checkout, and background POS API 1.0 sync</sub></td>
</tr>
</table>
</details>

---

## 🚀 Quick Start

### Option 1: Docker Compose (Recommended)

**Prerequisites:** Docker and Docker Compose v2.

```bash
git clone https://github.com/Bormotoon/BormoSklad.git
cd BormoSklad
cp .env.example .env
```

Generate strong secrets in `.env` (required by `docker-compose.yml`; in `production` mode the server enforces ≥ 32-char non-default secrets at startup):

```bash
cat <<EOF >> .env
POSTGRES_PASSWORD=$(openssl rand -hex 24)
BORMOSKLAD_APP_PASSWORD=$(openssl rand -hex 24)
BORMOSKLAD_SECRET_KEY=$(openssl rand -hex 32)
BORMOSKLAD_ADMIN_API_KEY=$(openssl rand -hex 32)
VENDOR_JWT_SECRET=$(openssl rand -hex 32)
EOF
```

Start the stack (PostgreSQL 18 + automatic migrations + Granian API + Procrastinate Worker):

```bash
docker compose up -d --build
```

To enable legacy `.xlsx` / `.docx` custom print template rendering via Gotenberg:

```bash
docker compose --profile office-print up -d --build
```

| Service | Endpoint | Description |
|---|---|---|
| ⚡ API & OpenAPI Docs | <http://127.0.0.1:8000/api/v2/docs> | Interactive REST API v2 Swagger UI (OpenAPI 3.1) |
| 🔄 MoySklad Remap 1.2 | `http://127.0.0.1:8000/api/remap/1.2/` | Drop-in facade for MoySklad SDKs & integrations |
| ❤️ Health Checks | `curl http://127.0.0.1:8000/health/ready` | Liveness (`/health/live`) & DB-backed Readiness |
| 📊 Prometheus Metrics | `http://127.0.0.1:8000/metrics` | Procrastinate queue depth, sync lag, HTTP 429 counters |
| 🤖 MCP Server | `POST http://127.0.0.1:8000/mcp` | JSON-RPC endpoint for AI agents |

> [!TIP]
> **Migrating from cloud MoySklad?** Run the bundled `bormosklad-migrate` CLI to transfer catalogs, balances, and open orders over Remap 1.2.

### Option 2: Kubernetes (Helm Chart)

A CI-linted Helm chart is included under `deploy/helm/bormosklad/`:

```bash
helm upgrade --install bormosklad deploy/helm/bormosklad \
  --namespace bormosklad --create-namespace
```

<details>
<summary><b>Option 3: Local Host Development (Python + Rust + Node.js)</b></summary>

Requires **Python 3.13/3.14**, [`uv`](https://docs.astral.sh/uv/), **Rust toolchain (edition 2024)**, **Node.js 22+**, and **Docker** (for PostgreSQL 18).

```bash
cp .env.example .env

# 1. Sync Python virtualenv and compile Rust extension bormosklad-core
make setup

# 2. Start local PostgreSQL 18 with FORCE RLS role bootstrap
make db-up
make migrate-up

# 3. Start Granian API and Procrastinate worker in separate terminals
make run-api
make run-worker

# 4. (Optional) Run the React 19 frontend in dev mode
cd frontend && npm ci && npm run dev
```

</details>

<details>
<summary><b>Useful Makefile Commands</b></summary>

| Command | Description |
|---|---|
| `make setup` | `uv sync --group dev` + build `crates/bormosklad-core` via Maturin |
| `make rust-dev` | Rebuild the native Rust `bormosklad-core` extension in-place |
| `make db-up` / `make db-down` | Start / stop the local PostgreSQL 18 dev container |
| `make migrate-up` / `make migrate-lint` | Apply SQL + Procrastinate + `pgroll` migrations; lint via `Squawk` & RLS checks |
| `make check` | Full local CI gate: `lint` + `typecheck` + `arch-check` + `migrate-lint` + `test-rust` + `test-python` |
| `make test-all` | Full Rust (`proptest`) + Python (unit, Hypothesis, PG18 RLS integration, contract) suite |
| `make bench` | Run SLA & performance benchmarks (`scripts/bench_sla.py`) |
| `make run-api` / `make run-worker` | Run Granian ASGI server and Procrastinate background worker |

Run `make help` for the complete list.

</details>

---

## 🧩 Architecture

```mermaid
flowchart LR
    subgraph Clients["Clients & Integrations"]
        UI["Web UI<br/>React 19 + TanStack Table"]
        POS["Offline POS / TSD<br/>Tauri v2 + SQLite WAL"]
        SDK["MoySklad SDKs<br/>Remap 1.2 / Vendor 1.0"]
        AI["AI Agents<br/>MCP Server"]
    end

    UI & POS & SDK & AI --> API["BormoSklad API<br/>Granian ASGI + FastAPI + orjson<br/>/api/v2 · /api/remap/1.2 · /api/posap/1.0 · /mcp"]

    API --> Rust["bormosklad-core (Rust PyO3 · GIL-free)<br/>FIFO/AVCO/FEFO · Remap AST · Typst PDF · ZPL/TSPL"]
    API <--> PG[("PostgreSQL 18+<br/>FORCE RLS · UUIDv7 · stock_ledger<br/>stock_balances · Procrastinate Outbox")]

    PG <--> Worker["Procrastinate Worker<br/>FIFO reposting · webhooks · marketplace sync"]
    Worker --> Rust

    Worker <--> Bridge["BormoStats Bridge v1<br/>COGS · FBO · OPEX · PIM"]
    Worker <--> Ext["External Systems<br/>WB · Ozon · YM · GIS MT · CBR · Gotenberg"]
```

### Technology Stack

| Layer | Technologies | Responsibility |
|---|---|---|
| **Orchestration & API** | Python 3.13/3.14, FastAPI, Granian, Pydantic v2, `orjson` | Business domain, 11 isolated contexts, REST v2, Remap 1.2, POS 1.0, Vendor 1.0, MCP, SSE |
| **Computational Core** | Rust (edition 2024), `PyO3`, `Maturin`, `Typst 0.15` | Batch FIFO/AVCO/FEFO replay, Remap filter AST parser, PDF (UPD/TORG-12), ZPL/TSPL labels |
| **Storage & Queue** | PostgreSQL 18+, `psycopg 3`, SQLAlchemy Core, `Procrastinate` | `FORCE RLS`, UUIDv7 keys, append-only `stock_ledger`, transactional outbox, `pgroll`/`Squawk` |
| **Web Frontend** | React 19, TypeScript 5.7, Vite 6, Tailwind CSS 4, TanStack Table/Virtual | 9 ERP modules, virtualized grids, Excel paste, ZPL/TSPL studio, BormoBridge control panel |
| **Offline Retail** | Tauri v2, Rust, SQLite WAL, React | Local catalog cache, crash-safe receipt queue, Chestny ZNAK fallback, ESC/POS, loyalty |

### 10 Non-Negotiable Engineering Invariants

1. **Zero-Float Arithmetic:** `float` / `f64` is forbidden for money and quantities (`BIGINT` in `1/10,000` currency units; `NUMERIC(18,6)` for quantities; Rust enforces `#![deny(clippy::float_arithmetic)]` and `#![forbid(unsafe_code)]`).
2. **Append-Only Ledger:** posted `stock_ledger` rows are never mutated — unposting marks prior revisions `is_active = FALSE` and inserts a new revision (`doc_revision + 1`).
3. **Deterministic Lock Ordering:** affected `(warehouse_id, assortment_id)` pairs are sorted lexicographically by UUID and locked in a single `SELECT ... FOR UPDATE`, eliminating deadlocks by construction.
4. **Mandatory `FORCE RLS` + `SET LOCAL`:** every tenant-scoped table enforces `FORCE ROW LEVEL SECURITY` for non-superuser role `bormosklad_app` using transaction-local `set_config('app.tenant_id', ..., true)` (PgBouncer safe).
5. **No ORM on Hot Paths:** `psycopg 3` + SQLAlchemy **Core** only — no Unit-of-Work overhead or hidden lazy queries.
6. **Batch-First, GIL-Free Rust FFI:** pass full batches into `bormosklad_core`, release the GIL (`py.allow_threads`), and keep `.pyi` stubs strictly synchronized.
7. **Modular Monolith Boundaries:** all 11 bounded contexts under `backend/bormosklad/modules/` are strictly isolated and verified in CI by `import-linter`.
8. **Transactional Outbox (Procrastinate):** background jobs enqueue on the same `psycopg 3` connection inside `tenant_tx`, so rollbacks atomically cancel pending jobs.
9. **Remap 1.2 Protocol Fidelity:** `PUT` distinguishes omitted fields vs. explicit `null` via Pydantic `model_fields_set`; `buyPrice`/`cost`/margin are masked everywhere when `can_view_cost = False`; `syncId` guarantees idempotent `POST`.
10. **Strict Typing & Property-Based Testing:** `basedpyright --strict` passes with 0 errors; costing and balance invariants are verified via `proptest` (Rust) and `Hypothesis` (Python).

<details>
<summary><b>Repository Map &amp; 11 Bounded Contexts</b></summary>

```text
BormoSklad/
├── backend/bormosklad/
│   ├── core/            # psycopg 3 + tenant_tx, MinorMoney, UUIDv7, crypto, outbox, observability
│   ├── modules/         # 11 isolated domains (enforced by import-linter):
│   │   ├── iam/         # tenants, employees, RBAC/ABAC, tokens, closed periods, audit trail
│   │   ├── catalog/     # assortment, pricing, CBR currencies, discounts, barcodes, EAV attributes
│   │   ├── docs/        # 21 document types, statuses, links, automation scenarios, trash/restore
│   │   ├── inventory/   # stock_ledger, stock_balances, lots, address slots, Min-Max, Wave Picking
│   │   ├── costing/     # FIFO/AVCO/FEFO orchestration, monthly checkpoints, Rust batch calls
│   │   ├── finance/     # payments, cash orders, settlements, P&L, Cashflow, 1CClientBankExchange
│   │   ├── mrp/         # BOM plans, stages, production tasks, completions
│   │   ├── retail/      # retail stores, shifts, receipts, Fiscal API 1.0, Chestny ZNAK
│   │   ├── reporting/   # stock aging, turnover, profitability, ABC/XYZ, OLAP marts
│   │   ├── printing/    # Typst PDF, ZPL/TSPL labels, Print Agent, optional Gotenberg
│   │   └── integrations/# BormoStats Bridge, marketplaces (WB/Ozon/YM), EDI UPD 5.03,
│   │                    # CommerceML 2.0, webhooks/DLQ, Vendor API 1.0, MCP server
│   ├── services/        # cross-module orchestrators (posting.py, bridge_sync.py)
│   ├── api/             # FastAPI routers: v2/, remap12/, pos10/, vendor10.py, mcp_router.py
│   ├── workers/         # Procrastinate app and background tasks
│   └── cli/             # bormosklad-migrate (cloud MoySklad migrator)
├── crates/bormosklad-core/  # Rust PyO3/Maturin crate (costing, remap_filter, printing) + .pyi + proptest
├── frontend/            # React 19 + TypeScript + Tailwind 4 + TanStack Table/Virtual
├── apps/pos/            # Offline POS desktop app (Tauri v2 + SQLite WAL + React)
├── migrations/          # 14 SQL migrations with FORCE RLS + pgroll + Squawk config
├── deploy/helm/         # Kubernetes Helm Chart
├── scripts/             # bench_sla.py, generate_readme_screenshots.py
└── docs/                # SDD Master Spec, ADRs (0001–0004), SLA Benchmarks, Roadmap
```

</details>

---

## 🔄 Synchronization with BormoStats & Marketplaces (BormoBridge)

**BormoSklad** integrates with **BormoStats** (marketplace analytics & repricer) via the bidirectional **BormoBridge** protocol (1-Click Link in **Integrations**):

- **BormoSklad → BormoStats (event-driven + 30-min reconcile):**
  - **FIFO/AVCO COGS, replacement cost & ERP stock** — pushed asynchronously via Procrastinate on document posting (in 1,000-item chunks outside PostgreSQL transactions, with retries and lossless per-batch queueing locks).
  - **Operating expenses (OPEX)** — posted `paymentout`/`cashout` documents and bank statements sync into BormoStats P&L, including cancellation tombstones (`is_deleted`) and incremental `updated_since` polling.
- **BormoStats → BormoSklad:**
  - **FBO mirror warehouses (`is_fbo_mirror=True`)** — WB, Ozon, and Yandex Market FBO stocks mirror into ERP every 30 minutes with automatic zeroing of depleted SKUs.
  - **Realization reports** — idempotently posted as `commissionreportin` with accurate gross unit pricing (`gross / qty_sold`), preserved return lines, commissions, and logistics.
  - **PIM catalog enrichment** — marketplace product cards and barcodes auto-link SKUs and enrich missing dimensions.
  - **Replenishment drafts & unified FBS push** — BormoStats creates unposted `purchaseorder` / `move` / `productiontask` drafts and delegates batched FBS stock updates through `/api/v2/integrations/bridge/fbs-stock-delegate-batch` and versioned `stock_sync_state`.
- **Reliability & security:** `HMAC-SHA256` with `vendor_jti_nonces` replay protection, mandatory shared-secret verification for peer pairing codes, DNS-resolving SSRF guard, bidirectional `options` / `disconnect` sync, and live connectivity checks via `POST /api/v2/integrations/bridge/ping`.

---

## ⚡ Performance & Benchmarks

Reproducible locally via `make bench` ([`scripts/bench_sla.py`](scripts/bench_sla.py); full report in [`docs/architecture/BENCHMARKS.md`](docs/architecture/BENCHMARKS.md)):

| Benchmark | Observed Result | SLA Target | Status |
|---|---:|---:|:---:|
| Rust `replay_fifo_batch` (**20,000** SKU ledger moves) | **19.74 ms** | `< 50 ms` | ✅ PASS |
| PostgreSQL 18 `entity_attribute_index` (`EXPLAIN ANALYZE`, `jit=off`) | **0.806 ms** | `< 5 ms` | ✅ PASS |
| 20 concurrent document postings (deterministic lock ordering) | **0 deadlocks** (`100%` ledger convergence) | `0 deadlocks` | ✅ PASS |
| Embedded Rust Typst PDF (`render_document_pdf("upd")`) | **244.24 ms** (36 KB) | `< 500 ms` | ✅ PASS |

---

## 📡 API & Protocols

BormoSklad exposes **5 protocol surfaces** from a single Granian ASGI process (**165+ endpoints**):

| Prefix | Protocol | Purpose |
|---|---|---|
| `/api/v2/` | Native REST + OpenAPI 3.1 | Cursor pagination (`after_id`), `Idempotency-Key`, UTC ISO-8601, SSE stream (`/api/v2/events/stream`) |
| `/api/remap/1.2/` | **MoySklad JSON API 1.2** | Drop-in facade: `/security/token`, `meta` graph, `filter=` (Rust AST), `expand` (DataLoader ≤ 3 levels), bulk up to 1,000, `syncId`, `X-RateLimit-*` / `X-Lognex-*` headers |
| `/api/posap/1.0/` | **POS API 1.0** | Offline POS sync (shifts, `retaildemand` / `retailsalesreturn` receipts) |
| `/api/vendor/1.0/` | **Vendor API 1.0** | Marketplace apps & embedded widgets (JWT + JTI replay guard, `POST /context/{contextKey}`) |
| `/mcp` | **Model Context Protocol** | AI-agent tools (balances, documents, BormoBridge COGS, human-confirmed drafts) |

```bash
# 1. Issue a Bearer token (API v2)
TOKEN=$(curl -s -X POST http://localhost:8000/api/v2/iam/tokens \
  -H "Content-Type: application/json" \
  -d '{"tenant_id":"0195c7a0-1000-7000-8000-000000000001","login":"admin","password":"..."}' \
  | jq -r .access_token)

# 2. Query products via the MoySklad Remap 1.2 facade with Rust AST filtering
curl -H "Authorization: Bearer $TOKEN" -H "Accept-Encoding: gzip" \
  "http://localhost:8000/api/remap/1.2/entity/product?filter=archived=false&limit=50"
```

<details>
<summary><b>API v2 &amp; Remap 1.2 Endpoint Overview</b></summary>

| Domain | Endpoints |
|---|---|
| **IAM & Audit** | `POST /api/v2/iam/tokens`, `/iam/tenants`, `/iam/roles`, `/iam/employees`, `PUT /iam/closed-periods`, `GET /iam/audit` |
| **Catalog & Pricing** | `/api/v2/catalog/{assortment,warehouses,organizations,counterparties,currencies,discounts}`, `POST /catalog/currencies/sync-cbr` |
| **Inventory & WMS** | `GET /api/v2/inventory/balances`, `/inventory/slots`, `/inventory/reorder-rules`, `POST /inventory/reorder-rules/evaluate` |
| **Documents & Print** | `/api/v2/documents` (21 types), `/{id}/trash`, `/{id}/print?template=upd\|torg12\|invoice\|act\|picking_list`, `/{id}/edo/upd503` |
| **Finance & Reports** | `/api/v2/finance/{payments,articles,pnl,cashflow}`, `/finance/bank-exchange/{import,export}`, `GET /api/v2/reporting/abc-xyz` |
| **MRP & Retail** | `/api/v2/mrp/{plans,tasks}`, `POST /mrp/tasks/{id}/execute`, `/api/v2/retail/{stores,shifts}` |
| **BormoBridge v1** | `/api/v2/integrations/bridge/{discover,status,pairing-code,connect,options,sync-now,disconnect,cogs,opex,fbo-stocks}` |
| **Integrations** | `/api/v2/integrations/{webhooks,commerceml/export,edo/upd503/import,printing/labels,marketplaces/fbs/shipments}` |
| **Remap 1.2** | `POST /api/remap/1.2/security/token`, `/entity/{entity_type}`, `/entity/{type}/{id}/{positions,export,trash,restore}`, `/report/{stock/all,stock/bystore,turnover/all,profit/{group_by},counterparty}` |

</details>

---

## 🔧 Configuration

All settings are loaded from `.env` (template: [`.env.example`](.env.example); validator: [`backend/bormosklad/core/config.py`](backend/bormosklad/core/config.py)).

<details>
<summary><b>Core &amp; Security Environment Variables</b></summary>

| Variable | Purpose | Default |
|---|---|---|
| `BORMOSKLAD_ENV` | Runtime environment: `development` \| `staging` \| `production` | `development` |
| `DATABASE_URL` | Application PostgreSQL URL using non-superuser `bormosklad_app` (`FORCE RLS`) | `postgresql://bormosklad_app@...` |
| `DATABASE_ADMIN_URL` | Admin PostgreSQL URL used **only** by `migrations/apply_all.py` | `postgresql://postgres@...` |
| `BORMOSKLAD_SECRET_KEY` | Token signing secret (must be ≥ 32 non-default chars in `production`) | *required in prod* |
| `BORMOSKLAD_ADMIN_API_KEY` | Operator key for tenant provisioning & `/metrics` | *required in prod* |
| `VENDOR_JWT_SECRET` | JWT signing secret for Vendor API 1.0 | *required in prod* |
| `BORMOSKLAD_CREDENTIALS_KEY` | Encryption key for stored integration credentials | — |
| `STRICT_REMAP_GZIP` | Enforce `Accept-Encoding: gzip` on Remap 1.2 (returns `HTTP 415` otherwise) | `false` |
| `BORMOSKLAD_CORS_ORIGINS` | JSON array of allowed CORS origins | `[]` |
| `MALLOC_ARENA_MAX` | Limit glibc malloc arenas for long-running Python workers | `2` |

</details>

<details>
<summary><b>Marking (Chestny ZNAK), Fiscalization, Gotenberg, ClickHouse &amp; BormoStats Bridge</b></summary>

| Variable | Purpose |
|---|---|
| `GIS_MT_BASE_URL`, `GIS_MT_TOKEN`, `GIS_MT_API_KEY` | Chestny ZNAK (GIS MT True API) credentials |
| `CHESTNY_ZNAK_LOCAL_MODULE_URL`, `..._USER`, `..._PASS` | Local Module failover endpoint (1.5s timeout fallback) |
| `FISCAL_API_URL`, `FISCAL_ACCOUNT_ID`, `FISCAL_RSA_PRIVATE_KEY_PEM` | Cloud Fiscal API 1.0 with RSA request signing |
| `GOTENBERG_URL` | Optional Gotenberg service for `.xlsx` / `.docx` template printing (`--profile office-print`) |
| `CLICKHOUSE_URL`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` | Optional Tier 3 OLAP warehouse (100M+ ledger rows) |
| `BORMOSTATS_PEER_URL`, `BORMO_BRIDGE_SHARED_SECRET` | Auto-discovery and shared secret for **BormoBridge v1** |

</details>

---

## 🛡️ Security

- **Database-Enforced Multi-Tenancy (`FORCE ROW LEVEL SECURITY`)**: every query runs inside `tenant_tx(pool, tenant_id)` as non-superuser role `bormosklad_app` with transaction-scoped `SET LOCAL app.tenant_id` (PgBouncer transaction-pooling safe).
- **End-to-End Cost & Margin Masking (`can_view_cost`)**: when disabled on a role, `buyPrice`, `cost`, and margins are stripped across API v2, Remap 1.2 (including nested `expand`), reports, Typst PDF prints, and MCP responses.
- **Memory & Parser Safety**: Rust core enforces `#![forbid(unsafe_code)]`; XML imports (UPD 5.03, CommerceML, CBR rates) mitigate XXE via `defusedxml`; Vendor API enforces JTI replay protection; production startup refuses weak or default secrets.
- **Network Hygiene**: Docker Compose binds PostgreSQL, API, and Gotenberg to `127.0.0.1` by default for TLS termination behind a reverse proxy (Caddy / Nginx); `/metrics` requires Bearer/admin auth outside development.

> [!IMPORTANT]
> Found a security vulnerability? Please **do not** open a public issue — report it privately following [SECURITY.md](SECURITY.md).

---

## 🧪 Development & Testing

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs 4 independent verification pipelines on every push and PR: **Rust Core**, **Web Frontend**, **Python + PostgreSQL 18 + Squawk**, and **Docker Build + Helm Lint**.

```bash
make check                 # Ruff + rustfmt + clippy (-D warnings) + basedpyright --strict +
                           # import-linter + Squawk + cargo test (proptest) + pytest -m unit
make test-integration      # PostgreSQL 18 integration suite (FORCE RLS, concurrency, BormoBridge)
cd frontend && npm ci && npm run lint && npm test && npm run build
```

The test suite includes **120+ pytest tests** (unit, `Hypothesis` PBT, PG18 RLS integration, Remap 1.2 contract), **19 Rust tests** (including `proptest` property suites), and **Vitest** frontend tests.

**Regenerating README screenshots** — no database or API keys required (API is mocked and external network calls are aborted):

```bash
cd frontend && npm run build && cd ..
/usr/bin/python3 scripts/generate_readme_screenshots.py   # → docs/screenshots/*.png + docs/images/donate_banner_*.png
```

---

## 📖 Documentation

| Topic | Documents |
|---|---|
| Architecture | [Architecture Overview](docs/architecture/README.md) · [SLA Benchmarks](docs/architecture/BENCHMARKS.md) · [Changelog](CHANGELOG.en.md) |
| Architecture Decision Records | [ADR-0001 Python+Rust](docs/adr/0001-hybrid-python-rust-modular-monolith.md) · [ADR-0002 Zero-Float FIFO](docs/adr/0002-immutable-ledger-zero-float-fifo-checkpoints.md) · [ADR-0003 PG18 RLS & Procrastinate](docs/adr/0003-postgresql-rls-and-procrastinate-outbox.md) · [ADR-0004 Remap 1.2 & EAV](docs/adr/0004-remap12-compatibility-and-dual-attributes.md) |
| Development & Database | [Local Setup Guide](docs/development/SETUP.md) · [Migrations Guide](migrations/README.md) · [Task Roadmap](docs/roadmap/TASKS.md) · [Engineering Invariants (AGENTS.md)](AGENTS.md) |
| Apps & Deployment | [Offline POS App](apps/pos/README.md) · [Docker Compose](docker-compose.yml) · [Helm Chart](deploy/helm/bormosklad/Chart.yaml) |
| Community | [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) |

---

## 🤝 Contributing

Contributions, bug reports, and feature ideas are warmly welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and the engineering invariants in [AGENTS.md](AGENTS.md) before submitting a pull request, and open an issue first for large architectural changes. By participating, you agree to abide by our [Code of Conduct](CODE_OF_CONDUCT.md).

---

## ❤️ Support the Project

**BormoSklad** is free, open-source, and developed in the author's spare time with zero enterprise paywalls. If it helps run your warehouse, retail, or manufacturing operations, consider supporting ongoing development:

[![Support BormoSklad](docs/images/donate_banner_en.png)](https://www.donationalerts.com/r/bormotoon)

Starring ⭐ the repository on GitHub also helps other businesses and developers discover an open self-hosted ERP alternative.

---

## 📜 License

- **Core server (`backend/`, `crates/bormosklad-core/`), Web UI (`frontend/`), and POS (`apps/pos/`):** [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE) — 100% of core features are free for self-hosting without proprietary `ee/` editions.
- **SDKs, OpenAPI specifications, plugin interfaces, and MCP server:** **Apache-2.0 / MIT**.

*MoySklad, 1C, Chestny ZNAK, Wildberries, Ozon, and Yandex Market are trademarks of their respective owners. BormoSklad is an independent open-source project and is not affiliated with or endorsed by them.*

---

<div align="center">

Built with ❤️ as part of **BormoFactory** for teams who want to own their inventory and data.

[📊 BormoStats (Marketplace Analytics & Repricer)](https://github.com/Bormotoon/BormoStats) ·
[🐛 Report a Bug](https://github.com/Bormotoon/BormoSklad/issues/new/choose) ·
[💬 Request a Feature](https://github.com/Bormotoon/BormoSklad/issues/new/choose) ·
[☕ Donate](https://www.donationalerts.com/r/bormotoon)

</div>

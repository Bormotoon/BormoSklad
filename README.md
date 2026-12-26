<div align="center">

<img src="docs/images/logo.png" alt="BormoSklad Logo" width="128" height="128" />

# BormoSklad

**Self-hosted, open-source ERP, Warehouse Management (WMS), Inventory, Retail POS & Light MRP platform**  
*Drop-in **MoySklad Remap 1.2** alternative powered by **Python 3.13/3.14**, **Rust (PyO3)**, and **PostgreSQL 18+***

**English** · [Русский](README.ru.md) · [Changelog](CHANGELOG.md)

[![CI](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-10B981.svg)](LICENSE)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%20%7C%203.14-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Rust 2024](https://img.shields.io/badge/Rust-PyO3%20%2F%20Maturin-F97316?logo=rust&logoColor=white)](Cargo.toml)
[![PostgreSQL 18+](https://img.shields.io/badge/PostgreSQL-18%2B%20FORCE%20RLS-336791?logo=postgresql&logoColor=white)](migrations/)
[![React 19](https://img.shields.io/badge/Web%20UI-React%2019%20%2B%20TanStack-61DAFB?logo=react&logoColor=0F172A)](frontend/)
[![Tauri v2 POS](https://img.shields.io/badge/Offline%20POS-Tauri%20v2%20%2B%20SQLite-24C8DB?logo=tauri&logoColor=white)](apps/pos/)
[![MoySklad Remap 1.2](https://img.shields.io/badge/API-MoySklad%20Remap%201.2-6366F1)](#5-protocol-surfaces--api)
[![MCP Server](https://img.shields.io/badge/AI%20Agents-MCP%20Built--in-8B5CF6)](#5-protocol-surfaces--api)
[![Support the Project](https://img.shields.io/badge/%E2%9D%A4-Support%20the%20Project-E53935)](https://www.donationalerts.com/r/bormotoon)

[Quick Start](#-5-minute-quick-start) · [Features](#-key-features) · [Screenshots](#-interface--pos-screenshots) · [Architecture](#-architecture) · [Benchmarks](#-verified-benchmarks) · [MoySklad Migration](#-migrating-from-moysklad) · [API & MCP](#-5-protocol-surfaces--api) · [Deployment](#-production-deployment) · [FAQ](#-faq) · [Support](#-support-the-project)

</div>

---

## What Is BormoSklad?

**BormoSklad** is a complete, free, self-hosted inventory, warehouse, trade, retail, and light manufacturing platform that runs on your own server with **zero per-user fees, zero vendor lock-in, and zero external message brokers** (no Redis, no Kafka — just PostgreSQL 18+).

Whether you are a **small shop owner** looking for a fast, transparent replacement for cloud SaaS, a **marketplace seller** syncing stock across Wildberries, Ozon, and Yandex Market, or a **systems engineer** who demands exact integer accounting, row-level tenant isolation, and sub-20 ms FIFO costing — BormoSklad is built to scale cleanly from a single laptop to Kubernetes.

> **Core Engineering Principle:**  
> **Python** owns orchestration and business domain · **Rust** owns hot computational paths (FIFO/AVCO/FEFO replay, filter AST, PDF & thermal labels) · **PostgreSQL 18+** owns transactional truth.

### Why Choose BormoSklad?

| Capability | Typical Cloud ERP / SaaS | **BormoSklad (Self-Hosted)** |
| :--- | :--- | :--- |
| **Ownership & Cost** | Per-seat monthly subscription, paid add-ons | **100% open-source (AGPL-3.0)**, unlimited users & warehouses |
| **Financial Precision** | Often floats or hidden rounding drift | **Strict Zero-Float** (`BIGINT` 1/10,000 currency, `NUMERIC(18,6)` qty) |
| **Audit & History** | Mutable rows, hard to trace backdated edits | **Append-only `stock_ledger`** with revision history & monthly checkpoints |
| **Costing Speed** | Slow batch recalculations | **19.74 ms** for 20,000 SKU moves in native GIL-free Rust |
| **MoySklad Compatibility** | Proprietary lock-in | **Built-in Remap 1.2 API + `bormosklad-migrate` CLI** |
| **Retail Offline Resilience** | Stops selling when internet drops | **Native Tauri v2 + SQLite WAL POS** with 1.5s Local Module fallback |
| **AI & Automation** | Bolted-on chatbots | **Native MCP Server (`/mcp`)** with RBAC & cost-price masking |
| **Infrastructure Footprint** | Complex microservices + Redis + Kafka | **Single stack: App + Worker + PostgreSQL 18+** |

---

## 🚀 5-Minute Quick Start

You only need **Docker** and **Docker Compose** (v2+). No Python, Rust, or Node.js installation required to run!

```bash
# 1. Clone the repository
git clone https://github.com/Bormotoon/BormoSklad.git
cd BormoSklad

# 2. Create your environment file
cp .env.example .env

# 3. Start PostgreSQL 18, migrations, API + Web UI, and background worker
docker compose up -d --build
```

Once the containers are healthy (usually ~15–30 seconds on first build):

| Service | URL | Description |
| :--- | :--- | :--- |
| **Web ERP UI** | `http://localhost:8000` | Full React 19 interface (Catalog, Documents, Reports, Finance, MRP, Labels) |
| **Interactive API Docs** | `http://localhost:8000/docs` | OpenAPI 3.1 Swagger UI for `/api/v2/` |
| **Health & Readiness** | `http://localhost:8000/healthz` | Liveness & PostgreSQL connectivity probe |
| **Prometheus Metrics** | `http://localhost:8000/metrics` | Multi-process HTTP & Procrastinate worker metrics |

> [!TIP]
> **Need Office/DOCX/XLSX print templates via Gotenberg?**  
> Start with the optional Gotenberg profile: `docker compose --profile gotenberg up -d`. Standard PDF forms (UPD, TORG-12, Invoice, Act, Picking List) and ZPL/TSPL thermal labels work **out of the box** via embedded Rust Typst — no extra containers needed!

<details>
<summary><b>🛠 Local Developer Setup (Python 3.13/3.14 + Rust + Node 22)</b></summary>

Prerequisites: [`uv`](https://docs.astral.sh/uv/), Rust stable (edition 2024), Node.js 22+, Docker.

```bash
cp .env.example .env
make setup          # uv sync --group dev + compile crates/bormosklad-core via Maturin
make db-up          # start local PostgreSQL 18 container
make migrate-up     # apply all 18 SQL migrations (with FORCE RLS)

# Run backend API (terminal 1) & Procrastinate worker (terminal 2)
uv run granian --interface asgi bormosklad.api.app:app --host 0.0.0.0 --port 8000 --reload
uv run python -m bormosklad.workers.app

# Run React 19 dev server (terminal 3)
cd frontend && npm ci && npm run dev
```

Run the full local CI quality gate at any time:

```bash
make check               # ruff, clippy -D warnings, basedpyright --strict, import-linter, Squawk, cargo test, pytest -m unit
make test-integration    # PostgreSQL 18 FORCE RLS, concurrency & E2E tests
make bench               # Reproduce SLA benchmarks (scripts/bench_sla.py)
```

</details>

---

## ✨ Key Features

<table>
<tr>
<td width="50%" valign="top">

### 📦 Catalog, Pricing & Documents
- **Complete Assortment**: products, variants, bundles (kits with components), services, lots, serial numbers, and custom attributes.
- **21 Document Types**: Customer/Purchase Orders, Supplies, Demands, Moves, Enters, Losses, Inventory Counts, Returns, Processing, Invoices, Retail Sales, Commission Reports, and Price Lists.
- **Safe Editing & History**: post/unpost revisions, linked document chains, `/trash` + `/restore`, closed accounting periods, and **Excel paste (`Ctrl+V`)** directly into document tables.
- **Multicurrency & Discounts**: automatic **CBR** exchange rate sync (direct & indirect quotes with multiplicity), price types, bps discounts, and loyalty bonuses.

### 🏭 Warehouse (WMS) & Light MRP
- **Address Storage**: warehouse zones and bin slots with slot-level inventory counts (including accurate backdated inventory as of `doc.moment`).
- **3 Accounting Planes**: strict separation of `reserve_qty`, `intransit_qty`, and `available_qty`.
- **Wave Picking & Auto-Reorder**: batched FEFO lot picking (`build_wave_picking_list`) and **Min-Max** replenishment that accounts for open purchase orders, moves, and manufacturing tasks.
- **Light Manufacturing (MRP)**: Bills of Materials (tech cards), production stages, production tasks, and unified `processing` completions.

</td>
<td width="50%" valign="top">

### 💰 Finance, Costing & Analytics
- **Exact Costing Engine (Rust)**: deterministic **FIFO**, **AVCO**, and **FEFO** replay with monthly `monthly_cost_checkpoints` and cascade recalculation for warehouse moves.
- **Financial Accounting**: incoming/outgoing payments, cash orders, cashflow articles, counterparty settlements, **P&L (OPIU)**, and **Cashflow (DDS)**.
- **Bank Exchange**: native import/export for **`1CClientBankExchange v1.02 / v1.03`**.
- **Analytics & OLAP**: stock aging, turnover, profitability, **ABC/XYZ** analysis with stockout forecasting, and OLAP marts — all respecting warehouse ABAC and multicurrency rates.

### 🛒 Retail POS, Marketplaces & Printing
- **Offline Desktop POS (`apps/pos/`)**: native **Tauri v2 + SQLite WAL + React** app with cashier auth, shift open/close, returns, **Chestny ZNAK** verification (GIS MT CDN + 1.5s Local Module fallback, `expireDate` check, fail-closed), Fiscal API 1.0, and **LAN ESC/POS TCP** printing.
- **Marketplaces & BormoBridge**: 1-click bidirectional sync with **BormoStats** (COGS, FBO mirror warehouses, realization reports, OPEX, PIM), plus **Wildberries, Ozon, and Yandex Market** FBS/FBO adapters.
- **EDI & 1C**: formalized **UPD 5.03 XML** (`ON_NSCHFDOPPR` with KIZ/OSU) and **1C CommerceML 2.0**.
- **Embedded PDF & Thermal Labels**: native Rust **Typst PDF** (UPD, TORG-12, Invoice, Act, Picking List in ~244 ms) and **ZPL II (`^CI28` UTF-8) / TSPL** label designer (GS1 DataMatrix, GS1-128, EAN-13).

</td>
</tr>
</table>

---

## 📸 Interface & POS Screenshots

Modern **React 19 + Tailwind CSS 4 + TanStack Router & Query** interface with lazy-loaded feature modules, cursor pagination, live SSE background-job updates, and a native **Tauri v2** desktop POS.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/catalog.png" alt="Catalog & Inventory Screen" width="100%" />
      <br /><sub><b>Catalog & Inventory</b> — Products, variants, bundles, stock planes, and detail editor</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/docs.png" alt="Documents & Operations Screen" width="100%" />
      <br /><sub><b>Documents & Posting</b> — 21 document types, Excel paste, VAT/discounts, PDF & UPD XML</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/finance.png" alt="Finance & Settlements Screen" width="100%" />
      <br /><sub><b>Finance & Analytics</b> — Payments, P&amp;L, Cashflow, Bank 1C exchange, settlements</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/mrp.png" alt="Light Manufacturing MRP Screen" width="100%" />
      <br /><sub><b>Light MRP</b> — Bills of Materials (BOM), production stages, tasks &amp; completions</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/pos.png" alt="Offline Tauri v2 POS App" width="100%" />
      <br /><sub><b>Offline POS (Tauri v2)</b> — SQLite WAL queue, shifts, Chestny ZNAK, LAN ESC/POS</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/labels.png" alt="Thermal Labels Designer ZPL/TSPL" width="100%" />
      <br /><sub><b>Thermal Labels Studio</b> — ZPL II (^CI28) &amp; TSPL with GS1 DataMatrix / EAN-13</sub>
    </td>
  </tr>
</table>

<details>
<summary><b>🖼 View More Screenshots (Retail, Integrations & BormoBridge, IAM/RBAC, References)</b></summary>
<br />

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/retail.png" alt="Retail Stores & Shifts" width="100%" />
      <br /><sub><b>Retail & Shifts</b> — Points of sale, shifts, cash drawers, and fiscal receipts</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/integrations.png" alt="Marketplaces & BormoBridge" width="100%" />
      <br /><sub><b>Integrations & BormoBridge</b> — 1-click BormoStats sync, WB/Ozon/YM, webhooks DLQ</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/iam.png" alt="IAM, Roles & Cost Masking" width="100%" />
      <br /><sub><b>IAM & Access Control</b> — RBAC permissions, warehouse ABAC, <code>can_view_cost</code> masking</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/refs.png" alt="Reference Dictionaries" width="100%" />
      <br /><sub><b>References & Settings</b> — Organizations, warehouses, currencies (CBR), custom fields</sub>
    </td>
  </tr>
</table>

</details>

---

## 🏗 Architecture

BormoSklad is engineered as a **strictly isolated modular monolith** paired with a **native Rust computational core** and **PostgreSQL 18+** as the single source of transactional truth — eliminating the operational tax of distributed microservices, Redis, and Kafka while delivering C-class performance where it matters.

<p align="center">
  <img src="docs/images/architecture_en.svg" alt="BormoSklad System Architecture Infographic" width="100%" />
</p>

<details>
<summary><b>🔬 Technical Deep Dive: Document Posting & Transactional Outbox Flow (Mermaid)</b></summary>

```mermaid
sequenceDiagram
    autonumber
    participant Client as Web UI / POS / Remap 1.2
    participant API as FastAPI + Granian
    participant PG as PostgreSQL 18+ (FORCE RLS)
    participant Worker as Procrastinate Worker
    participant Rust as bormosklad_core (Rust PyO3)

    Client->>API: POST /api/v2/documents/{id}/post
    API->>PG: BEGIN + SET LOCAL app.tenant_id = :tenant
    API->>PG: SELECT stock_balances ORDER BY (wh_id, sku_id) FOR UPDATE
    API->>PG: INSERT append-only stock_ledger (doc_revision + 1)
    API->>PG: UPDATE stock_balances + counterparty_balances
    API->>PG: Enqueue costing.repost_sku & webhooks (same TX!)
    PG-->>API: COMMIT (atomic — rollback cancels jobs too)
    API-->>Client: 200 OK + SSE event notification

    Worker->>PG: Claim costing.repost_sku job
    Worker->>PG: Load monthly_cost_checkpoint + ledger slice
    Worker->>Rust: replay_fifo_batch(slice) [GIL released]
    Rust-->>Worker: Exact i64/i128 layers & COGS (19.74 ms / 20k)
    Worker->>PG: Persist fifo_cost_layers & COGS updates
```

</details>

<details>
<summary><b>🛡 10 Non-Negotiable Engineering Invariants (For Architects & Auditors)</b></summary>

Every commit is verified by automated CI gates (`ruff`, `basedpyright --strict`, `cargo clippy -D warnings`, `import-linter`, `squawk-cli`, `cargo audit`, `proptest`, `Hypothesis`, and live PostgreSQL 18 integration suites):

1. **Zero-Float Arithmetic:** Money is stored as `BIGINT` in `1/10,000` currency units (`MinorMoney`); quantities as `NUMERIC(18,6)` (`Decimal` in Python, `10^6`-scaled `i64` in Rust). Rust enforces `#![deny(clippy::float_arithmetic)]` and `#![forbid(unsafe_code)]`.
2. **Append-Only Ledger:** Posted `stock_ledger` rows are never destructively updated. Unposting marks the prior revision `is_active = FALSE` and inserts `doc_revision + 1`.
3. **Deterministic Lock Ordering:** Affected `(warehouse_id, assortment_id)` pairs are sorted lexicographically by UUID before a single `SELECT ... FOR UPDATE`, eliminating deadlocks by construction.
4. **Mandatory `FORCE RLS` + `SET LOCAL`:** Every tenant-scoped table enables `FORCE ROW LEVEL SECURITY` with composite tenant foreign keys. Every query executes inside `tenant_tx()` using transaction-local `set_config('app.tenant_id', ..., true)` (PgBouncer transaction-pooling safe).
5. **No ORM on Hot Paths:** `psycopg 3` + SQLAlchemy **Core** only — zero ORM lazy-loading or unit-of-work overhead.
6. **Batch-First, GIL-Free Rust FFI:** Full SKU slices and documents cross the PyO3 boundary in batches with `py.allow_threads(...)` releasing the GIL. `.pyi` type stubs stay strictly in sync.
7. **Modular Monolith Boundaries:** 11 isolated domains under `backend/bormosklad/modules/` cannot import each other's internals (enforced by `import-linter`).
8. **Transactional Outbox (Procrastinate):** Costing jobs, webhooks, and marketplace sync tasks are enqueued on the **same `psycopg 3` connection** inside `tenant_tx` so rollbacks atomically cancel jobs.
9. **Remap 1.2 Protocol Fidelity:** `PUT` distinguishes omitted fields vs explicit `null` (`model_fields_set`), `POST` with repeated `syncId` is idempotent, and `can_view_cost = False` masks `buyPrice`, `cost`, and margin at every nesting level (including `expand`, reports, print forms, and MCP).
10. **Strict Typing & Property-Based Testing:** `basedpyright --strict` with 0 errors, plus `proptest` (Rust) and `Hypothesis` (Python) verifying conservation of inventory and costing invariants.

See full Architecture Decision Records in [`docs/adr/`](docs/adr/) and [`AGENTS.md`](AGENTS.md).

</details>

---

## ⚡ Verified Benchmarks

All metrics are reproducible locally via `make bench` (`uv run python scripts/bench_sla.py`). Full raw `EXPLAIN (ANALYZE, BUFFERS)` output is published in [`docs/architecture/BENCHMARKS.md`](docs/architecture/BENCHMARKS.md).

<p align="center">
  <img src="docs/images/benchmarks_en.svg" alt="BormoSklad Verified SLA Benchmarks Infographic" width="100%" />
</p>

---

## 🔌 5 Protocol Surfaces & API

BormoSklad exposes five cleanly separated protocol surfaces from a single ASGI server:

| Surface | Base Path | Auth | Highlights |
| :--- | :--- | :--- | :--- |
| **Native REST v2** | `/api/v2/` | Bearer / Basic / API Key | OpenAPI 3.1, cursor pagination, stateless HMAC-ticket **SSE** (`/events/stream`), full ERP & BormoBridge |
| **MoySklad Remap 1.2** | `/api/remap/1.2/` | Basic / Bearer Token | 30+ entities, Rust AST `?filter=`, `?search=`, `expand=`, lightweight `MetaArray`, `syncId` idempotency, PG rate limiter |
| **POS API 1.0** | `/api/posap/1.0/` | Bearer Token | Retail stores, shifts, cash-in/out, offline receipt sync, Chestny ZNAK & Fiscal API 1.0 |
| **Vendor API 1.0** | `/api/vendor/1.0/` | JWT + JTI Nonce | MoySklad-compatible embedded iframe widget lifecycle & SDK |
| **AI MCP Server** | `/mcp` | Scoped Token | Native Model Context Protocol tools for AI agents with full RBAC & `can_view_cost` masking |

<details>
<summary><b>📋 Quick API Examples (curl)</b></summary>

```bash
# 1. Obtain a Bearer token
TOKEN=$(curl -s -X POST http://localhost:8000/api/v2/iam/tokens \
  -u "admin@example.com:your-password" | jq -r '.access_token')

# 2. Query products via MoySklad-compatible Remap 1.2 API (with search & filter)
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/remap/1.2/entity/product?search=coffee&limit=20" | jq .

# 3. Fetch real-time stock balances (reserve / intransit / available)
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v2/inventory/balances" | jq .
```

</details>

---

## 🔄 Migrating from MoySklad

Switching from MoySklad does not require rewriting your integrations or re-entering your catalog. BormoSklad includes **`bormosklad-migrate`** — a resumable, idempotent CLI migrator tested end-to-end against live PostgreSQL 18:

```bash
# Migrate currencies, organizations, warehouses, folders, counterparties,
# contracts, projects, products, bundles (with components), opening stock & open orders
uv run bormosklad-migrate \
  --source-url https://api.moysklad.ru/api/remap/1.2 \
  --source-token "$MOYSKLAD_TOKEN" \
  --target-url http://localhost:8000/api/remap/1.2 \
  --target-token "$BORMOSKLAD_TOKEN" \
  --state-file ./migration_state.json
```

- **Resumable**: interrupted runs pick up cleanly from `--state-file`.
- **Idempotent**: re-running safely skips already-migrated entities via `syncId` mapping.
- **Drop-in Integrations**: point existing MoySklad scripts/connectors to `https://your-host/api/remap/1.2/`.

---

## ☸️ Production Deployment

BormoSklad ships with production-hardened deployment manifests out of the box:

- **Docker & Docker Compose**: multi-stage `Dockerfile` (Python + Rust Maturin wheel + React 19 Vite bundle) and `docker-compose.yml`.
- **Kubernetes Helm Chart**: [`deploy/helm/bormosklad/`](deploy/helm/bormosklad/) with API Deployment, Procrastinate Worker Deployment, deadlock-free migration `Job`, HPA, PDB, Ingress, and Prometheus `ServiceMonitor`.
- **PgBouncer Ready**: `DB_PREPARE_THRESHOLD` defaults to `None` (no broken prepared-statement state across pooled connections), and every request uses `SET LOCAL app.tenant_id`.
- **Observability**: structured JSON logs (`structlog`) with automatic secret masking, `X-Request-Id` tracing, and multi-process Prometheus `/metrics` (`PROMETHEUS_MULTIPROC_DIR`).

<details>
<summary><b>☸️ Helm Install Example & Repository Map</b></summary>

```bash
helm upgrade --install bormosklad ./deploy/helm/bormosklad \
  --namespace bormosklad --create-namespace \
  --set secrets.databaseUrl="postgresql://bormosklad_app:...@pgbouncer:6432/bormosklad" \
  --set secrets.secretKey="$(openssl rand -hex 32)" \
  --wait
```

```text
BormoSklad/
├── backend/bormosklad/   # Python 3.13/3.14 modular monolith (core, 11 modules, api, workers, cli)
├── crates/bormosklad-core/ # Native Rust PyO3/Maturin engine (costing, filter AST, Typst PDF, ZPL)
├── frontend/             # React 19 + Tailwind CSS 4 + TanStack Router & Query Web ERP
├── apps/pos/             # Offline Desktop POS (Tauri v2 + SQLite WAL + React)
├── migrations/           # 18 Squawk-verified PostgreSQL 18+ SQL migrations with FORCE RLS
├── deploy/helm/          # Production Kubernetes Helm Chart
└── docs/                 # ADRs, benchmarks, setup guide, screenshots & infographics
```

</details>

---

## ❓ FAQ

<details>
<summary><b>Do I need Redis, RabbitMQ, or Kafka to run BormoSklad?</b></summary>

**No.** BormoSklad uses **PostgreSQL 18+** for everything — transactional data, multi-tenant `FORCE RLS`, API rate limiting, SSE JTI nonces, `LISTEN/NOTIFY` events, and the **Procrastinate** background job queue. One database to back up, monitor, and scale.

</details>

<details>
<summary><b>Is BormoSklad really free and open-source? Are there paid "Enterprise" features?</b></summary>

**Yes — 100% open-source with zero paywalled `ee/` features.** The core platform and Web/POS UI are licensed under **AGPL-3.0**, and SDK / MCP specifications under **Apache-2.0 / MIT**. Unlimited users, unlimited warehouses, full RBAC/ABAC, multi-tenancy, and Kubernetes Helm charts are all included.

</details>

<details>
<summary><b>Can I use BormoSklad together with BormoStats for Wildberries, Ozon, and Yandex Market?</b></summary>

**Yes!** Built-in **BormoBridge v1** connects BormoSklad and BormoStats in 1 click (signed pairing code + HMAC replay protection), syncing FIFO/AVCO COGS, mirrored FBO warehouses, realization reports, OPEX, replenishment drafts, and PIM catalog cards automatically.

</details>

<details>
<summary><b>What happens if the internet goes down at a retail cash register?</b></summary>

The native **`apps/pos/`** desktop app (Tauri v2 + SQLite WAL) continues scanning barcodes, validating Chestny ZNAK codes via the Local Module (1.5s timeout fallback), printing receipts to LAN ESC/POS printers, and safely syncing queued sales once connectivity returns.

</details>

---

## 🤝 Contributing, Security & Community

Contributions, bug reports, feature ideas, and documentation improvements are warmly welcomed!

- **Contributing Guide:** [`CONTRIBUTING.md`](CONTRIBUTING.md)
- **Code of Conduct:** [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)
- **Security Policy:** [`SECURITY.md`](SECURITY.md) *(please use GitHub Private Vulnerability Reporting — never post secrets or vulnerabilities in public issues)*
- **Changelog:** [`CHANGELOG.md`](CHANGELOG.md) · [`CHANGELOG.ru.md`](CHANGELOG.ru.md)
- **Architecture & ADRs:** [`docs/adr/`](docs/adr/) · [`AGENTS.md`](AGENTS.md)

---

## ❤️ Support the Project

BormoSklad is developed as a free, independent open-source project with **no venture lock-in and no per-seat subscriptions**. If BormoSklad saves your business money or hours of engineering work, consider supporting ongoing development — every coffee helps keep the project fast, secure, and open for everyone!

<div align="center">

[![Support BormoSklad on DonationAlerts](docs/images/donate_banner_en.png)](https://www.donationalerts.com/r/bormotoon)

⭐ **Star this repository on GitHub** · [☕ Buy the author a coffee on DonationAlerts](https://www.donationalerts.com/r/bormotoon)

</div>

---

## 📄 License

- **Core backend, Rust engine, Web UI & Offline POS:** [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)
- **SDK & MCP specifications:** Apache-2.0 / MIT

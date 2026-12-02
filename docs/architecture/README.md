# BormoSklad Architecture Overview

Full specification: [bormosklad_python_rust.md](../../bormosklad_python_rust.md).

## High-Level System Topology

```mermaid
flowchart LR
    Clients["Web UI (React) / MoySklad SDKs / Tauri POS / AI MCP"] --> Caddy["Caddy Reverse Proxy"]
    Caddy --> API["BormoSklad API (Granian + FastAPI)"]
    API --> Core["bormosklad-core (Rust PyO3: FIFO, Remap AST, Typst/ZPL)"]
    API --> PG["PostgreSQL 18+ (FORCE RLS, stock_ledger, Procrastinate)"]
    Worker["BormoSklad Worker (Procrastinate)"] --> Core
    Worker --> PG
    Worker --> MP["Marketplaces (Ozon / WB / YM) & Webhooks"]
```

## Bounded Contexts (`backend/bormosklad/modules/`)

| Module | Ownership |
| --- | --- |
| `iam` | Tenants, employees, departments, RBAC/ABAC, Bearer/Scoped tokens, Vendor JWT |
| `catalog` | Polymorphic assortment (`product`, `variant`, `bundle`, `service`, `consignment`), pricing, barcodes, `attributes` |
| `docs` | Unified document lifecycle, statuses, `document_links`, closed periods, trash |
| `inventory` | Append-only `stock_ledger`, `stock_balances`, reserves, intransit, lots, address slots |
| `costing` | FIFO/AVCO/FEFO orchestration, `monthly_cost_checkpoints`, batch calls to `bormosklad_core` |
| `finance` | Incoming/outgoing payments, cash orders, settlements, commission trade, cashflow, P&L |
| `mrp` | `processingplan`, `processingstage`, `productiontask`, `processing` |
| `retail` | `retailstore`, `retailshift`, receipts, Fiscal API 1.0, Chestny ZNAK local module |
| `reporting` | Stock with aging, turnover, profitability, settlements |
| `printing` | Typst PDF, ZPL/TSPL labels, optional Gotenberg |
| `integrations` | Marketplace State Table, webhooks/DLQ, CommerceML 2.0, Vendor API 1.0, MCP |

All inter-module isolation rules are enforced in CI by `import-linter` (see `pyproject.toml`).

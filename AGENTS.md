# AGENTS.md — BormoSklad Engineering & AI-Agent Guide

> **Authoritative specification:** [docs/todos/bormosklad_python_rust.md](docs/todos/bormosklad_python_rust.md)
> **Task backlog & roadmap:** [docs/roadmap/TASKS.md](docs/roadmap/TASKS.md)
> **Architecture Decision Records:** [docs/adr/](docs/adr/)

## 1. Mission & Architectural Principle

**BormoSklad** is a self-hosted, open-source (AGPL-3.0 core, Apache-2.0/MIT SDK & MCP) MoySklad-compatible inventory, trade, retail, and light manufacturing platform.

Core principle: **Python owns orchestration and business domain; Rust owns hot computational and system paths; PostgreSQL 18+ owns transactional truth.**

- **Python 3.13/3.14 (`backend/bormosklad/`)**: FastAPI + Pydantic v2 + `orjson` + `psycopg 3` + SQLAlchemy Core + Procrastinate (transactional task queue, no Redis/Kafka).
- **Rust (`crates/bormosklad-core/`)**: `PyO3` + `Maturin` native extension (`import bormosklad_core`) for FIFO/AVCO/FEFO replay, Remap 1.2 filter AST parsing, Typst PDF & ZPL/TSPL printing.
- **Database (`migrations/`)**: PostgreSQL 18+, UUIDv7 keys, `FORCE ROW LEVEL SECURITY`, `pgroll` + `Squawk`.

## 2. Non-Negotiable Engineering Invariants

Every agent MUST preserve these 10 invariants without exception:

1. **Zero-Float Arithmetic:** NEVER use `float` / `f64` for money or quantities.
   - Money: `BIGINT` in $1/10\,000$ currency units (`MinorMoney = NewType("MinorMoney", int)` in Python; `i64`/`i128` in Rust).
   - Quantities: `NUMERIC(18, 6)` (`Decimal` / `Qty` in Python; `10^6`-scaled `i64` in Rust).
   - Rust enforces `#![deny(clippy::float_arithmetic)]` and `#![forbid(unsafe_code)]`.
2. **Append-Only Ledger:** NEVER run destructive `UPDATE` on posted `stock_ledger` rows. Unposting/re-editing marks prior revision `is_active = FALSE` and inserts a new revision (`doc_revision + 1`).
3. **Deterministic Lock Ordering:** Before mutating stock, sort all affected `(warehouse_id, assortment_id)` pairs lexicographically by UUID and acquire them in a single `SELECT ... FROM stock_balances WHERE ... ORDER BY warehouse_id, assortment_id FOR UPDATE`.
4. **Mandatory `FORCE RLS` + `SET LOCAL`:** Every tenant-scoped table MUST have `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and a policy for non-owner role `bormosklad_app`. All queries MUST execute inside `tenant_tx(pool, tenant_id)` using `set_config('app.tenant_id', ..., true)` (`SET LOCAL`, PgBouncer transaction-pooling safe). Never use session-level `SET`.
5. **No ORM on Hot Paths:** Use `psycopg 3` + SQLAlchemy **Core** only. No SQLAlchemy ORM, no Unit-of-Work, no lazy loading.
6. **Batch-First, GIL-Free Rust FFI:** Never call `bormosklad_core` inside a Python per-line loop. Pass full batches (e.g., full SKU replay slice, full document) and ALWAYS release the GIL (`py.allow_threads(...)`) in compute-bound Rust functions. Keep `crates/bormosklad-core/python/bormosklad_core/__init__.pyi` strictly in sync with `src/`.
7. **Modular Monolith Boundaries:** Bounded contexts under `backend/bormosklad/modules/<domain>` MUST NOT import each other's internals. Enforced in CI by `import-linter`.
8. **Transactional Outbox (Procrastinate):** Enqueue `costing.repost_sku`, webhooks, and sync jobs on the SAME `psycopg 3` connection `conn` inside `tenant_tx` so rollbacks atomically cancel jobs.
9. **Remap 1.2 Protocol Fidelity:**
   - In `PUT` payloads, omitted field = "do not touch", explicit `null` = "clear" (use Pydantic v2 `payload.model_fields_set`).
   - Mask `buyPrice`, `cost`, and margin at EVERY nesting level (`expand`, `fields=stock`, print forms, MCP) when `can_view_cost = False`.
   - `POST` with repeated `syncId` MUST return the existing entity idempotently.
10. **Strict Typing & Property-Based Testing:** `basedpyright --strict` must pass with 0 errors. Costing, overhead allocation, and ledger balance invariants MUST be verified with `proptest` (Rust) and `Hypothesis` (Python).

## 3. Repository Map

```text
backend/bormosklad/
├── core/          # db (psycopg3 + tenant_tx), money, config, errors, protocols
├── modules/       # Isolated domains: iam, catalog, docs, inventory, costing,
│                  # finance, mrp, retail, reporting, printing, integrations
├── api/           # FastAPI app: v2/, remap12/, pos10/
└── workers/       # Procrastinate app and background tasks
crates/bormosklad-core/
├── src/           # lib.rs, costing.rs, remap_filter.rs, printing.rs
├── tests/         # proptest property-based suites
└── python/bormosklad_core/__init__.pyi  # Strict type stubs
migrations/        # SQL bootstrap + pgroll migrations + .squawk.toml
docs/              # architecture/, adr/, roadmap/TASKS.md, development/SETUP.md
.agents/           # rules/ (domain guardrails) and skills/ (step-by-step runbooks)
```

## 4. Standard Commands (Run Before Finishing Any Task)

```bash
make check          # Full local CI gate: lint + typecheck + arch-check + rust + python tests
make lint           # ruff check + ruff format --check + cargo clippy -D warnings
make typecheck      # basedpyright (strict)
make arch-check     # import-linter bounded context verification
make test-rust      # cargo test (including proptest)
make test-python    # uv run pytest -m unit
make test-all       # uv run pytest (requires `make db-up` for PG18 integration tests)
```

## 5. Working with Project Rules & Skills

Detailed domain rules live in `.agents/rules/` and step-by-step workflows live in `.agents/skills/`:
- `bormosklad-phase-workflow`: Picking tasks from `docs/roadmap/TASKS.md` and completing them with TDD/PBT.
- `bormosklad-new-module`: Adding code inside bounded contexts without breaking `import-linter`.
- `bormosklad-db-migration`: Writing zero-downtime `pgroll`/`Squawk` migrations with `FORCE RLS`.
- `bormosklad-rust-ffi`: Adding batch functions to `bormosklad-core` with `.pyi` stubs and `proptest`.

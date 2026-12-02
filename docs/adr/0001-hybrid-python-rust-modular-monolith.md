# ADR-0001: Hybrid Python + Rust Modular Monolith

- **Status:** Accepted
- **Date:** 2026-12-03

## Context
BormoSklad must deliver 40+ commercial trade/warehouse document types and fast-evolving integrations (Remap 1.2, Ozon/WB/YM, CommerceML, MCP) while guaranteeing sub-second FIFO backdated replays, ReDoS-free filter parsing, millisecond PDF rendering, and low operational overhead for self-hosted SMBs.

## Decision
1. Build as a **modular monolith** (`backend/bormosklad/modules/<domain>`) with strict bounded-context isolation enforced in CI via `import-linter`.
2. **Python 3.13/3.14** (FastAPI + Pydantic v2 + `psycopg 3` + SQLAlchemy Core) owns business orchestration, APIs, and integrations.
3. **Rust** (`crates/bormosklad-core` via PyO3 + Maturin + Granian ASGI) owns hot computational paths: FIFO/AVCO/FEFO replay, overhead allocation, Remap 1.2 filter AST parsing, and Typst/ZPL/TSPL printing.
4. Enforce a **Batch-First, GIL-Free** FFI boundary: maximum one batch call into Rust per business operation, always releasing the GIL via `py.allow_threads`.

## Consequences
- Single Docker image runs both `api` and `worker` roles; no microservices mesh or Kafka on day one.
- Static typing (`basedpyright --strict`) + `.pyi` stubs keep the Python↔Rust boundary safe.
- Developers/agents must never introduce chatty per-row FFI calls or cross-module internal imports.

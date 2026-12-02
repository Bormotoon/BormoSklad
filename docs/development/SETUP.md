# Local Development Setup

## Prerequisites

- **Python 3.13 or 3.14** + **`uv`** (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- **Rust toolchain** (`rustc` + `cargo`, edition 2024)
- **Docker & Docker Compose** (for PostgreSQL 18+ and full-stack testing)

## Quick Start

```bash
# 1. Copy environment variables
cp .env.example .env

# 2. Sync Python virtualenv and compile Rust extension bormosklad-core
make setup

# 3. Start PostgreSQL 18 with FORCE RLS bootstrap
make db-up

# 4. Run full verification suite (lint, strict typecheck, import-linter, Rust + Python tests)
make check
```

## Useful Commands

| Command | Purpose |
| --- | --- |
| `make setup` | `uv sync --group dev` + build `bormosklad-core` via Maturin |
| `make rust-dev` | Rebuild `bormosklad-core` native extension in-place |
| `make lint` | `ruff check`, `ruff format --check`, `cargo clippy -D warnings` |
| `make typecheck` | `basedpyright` in strict mode |
| `make arch-check` | `import-linter` bounded context isolation check |
| `make test-rust` | `cargo test --workspace` (including `proptest`) |
| `make test-python` | `uv run pytest -m unit` |
| `make test-integration` | `uv run pytest -m integration` (requires `make db-up`) |
| `make run-api` | Run FastAPI locally via Granian on `http://localhost:8000` |
| `make run-worker` | Run Procrastinate background worker |
| `make db-up` / `make db-down` | Start/stop local PostgreSQL 18 container |

# Contributing to BormoSklad

Thank you for your interest in contributing to **BormoSklad**!

## Scope & Philosophy

BormoSklad follows one core engineering principle:

> **Python owns orchestration and business domain; Rust owns hot computational and system paths; PostgreSQL 18+ owns transactional truth.**

All contributions must preserve the 10 non-negotiable invariants documented in [`AGENTS.md`](AGENTS.md) — especially **Zero-Float arithmetic**, **append-only `stock_ledger`**, **deterministic lock ordering**, **mandatory `FORCE ROW LEVEL SECURITY`**, **modular monolith domain isolation**, and **strict typing**.

## Before You Start

- Open an issue before large feature work, schema redesigns, or architectural changes.
- Keep pull requests focused and small. Avoid mixing unrelated refactors with behavioral changes.
- Never commit secrets, `.env` files, real customer/marketplace tokens, or generated caches.
- Never introduce proprietary/closed `ee/` code or commercially licensed dependencies into the core repository.

## Local Setup

Prerequisites: **Python 3.13/3.14** + [`uv`](https://docs.astral.sh/uv/), **Rust** (stable, edition 2024), **Node.js 22+**, and **Docker** (PostgreSQL 18+).

```bash
cp .env.example .env
make setup     # uv sync --group dev + compile crates/bormosklad-core via Maturin
make db-up     # start local PostgreSQL 18 container
make migrate-up
```

## Required Quality Checks

Run the full local CI gate before opening a pull request:

```bash
make check               # ruff, rustfmt, clippy -D warnings, basedpyright --strict, import-linter, Squawk, cargo test, pytest -m unit
make test-integration    # PostgreSQL 18 FORCE RLS + concurrency integration suite
cd frontend && npm ci && npm run lint && npm test && npm run build
```

If you modify `crates/bormosklad-core/src/`, keep `crates/bormosklad-core/python/bormosklad_core/__init__.pyi` strictly in sync and add `proptest` invariants.

If you add database migrations, verify zero-downtime compliance with `make migrate-lint` (`Squawk` + offline RLS checks) and ensure every tenant-scoped table enables `FORCE ROW LEVEL SECURITY`.

## Pull Request Expectations

- Clearly describe the user-visible or operator-visible change.
- Include unit, property-based (`Hypothesis` / `proptest`), or integration tests covering new behavior.
- Update documentation (`README.md`, `README.en.md`, `CHANGELOG.md`, `CHANGELOG.ru.md`, `docs/`) alongside code changes.
- Follow Conventional Commits (e.g., `feat(costing): ...`, `fix(remap12): ...`, `docs(readme): ...`).
- By submitting a contribution, you agree that it is licensed under the repository's license (AGPL-3.0 for core/UI; Apache-2.0 / MIT for SDK & MCP specifications).

## Security

Never post secrets or vulnerabilities in public issues or PRs. Follow [`SECURITY.md`](SECURITY.md) for private security disclosures.

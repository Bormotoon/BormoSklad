---
name: bormosklad-new-module
description: Runbook for implementing or extending a bounded context inside backend/bormosklad/modules/ while preserving import-linter modular monolith boundaries.
---
# Adding or Extending a BormoSklad Domain Module

## Module Layout Convention

Inside `backend/bormosklad/modules/<domain>/`:
- `__init__.py` — Public module docstring and exported service/DTO symbols.
- `schemas.py` — Pydantic v2 DTOs (strict types, `MinorMoney`, `Qty`, UTC `datetime`).
- `tables.py` — SQLAlchemy Core `Table` definitions (NO ORM models).
- `repository.py` — Pure `psycopg 3` / SQLAlchemy Core queries accepting an active `AsyncConnection` from `tenant_tx`.
- `service.py` — Domain use cases and invariants.

## Rules to Enforce
1. Never import from another sibling module in `backend/bormosklad/modules/*`. If two domains must collaborate:
   - Define a `Protocol` or shared value object in `backend/bormosklad/core/protocols.py`, OR
   - Orchestrate both modules from the application layer (`backend/bormosklad/api/` or `backend/bormosklad/workers/`).
2. Never import `fastapi`, `procrastinate`, or HTTP concepts inside `modules/<domain>/`.
3. Never use `float` in `schemas.py`, `repository.py`, or `service.py`.

## Verification
```bash
make arch-check
make typecheck
make lint
```

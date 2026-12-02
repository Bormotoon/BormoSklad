---
trigger: model_decision
description: Python backend conventions for BormoSklad (FastAPI, Pydantic v2, psycopg 3, SQLAlchemy Core, Procrastinate, basedpyright strict).
---
# Python Backend Rules (`backend/bormosklad/`)

1. **Strict Static Typing:** Every function signature must be fully typed and pass `basedpyright` in `strict` mode. Avoid `Any`; use `NewType`, `Protocol`, and Pydantic v2 models.
2. **Database Access:** Use `psycopg 3` (`AsyncConnectionPool`) and SQLAlchemy **Core** only. Never use SQLAlchemy ORM (`Session`, `declarative_base`, lazy relationships).
3. **Tenant Context:** Every database query in business logic MUST run inside `async with tenant_tx(pool, tenant_id) as conn:` (`bormosklad.core.db`).
4. **Transactional Outbox:** Enqueue background jobs via Procrastinate passing `connection=conn` inside the same `tenant_tx` transaction. Use `lock` and `queueing_lock` on `costing.repost_sku` to deduplicate backdated replays.
5. **Timezones:** Store and process all timestamps in UTC (`datetime.now(UTC)`, `TIMESTAMPTZ`). Ruff `DTZ` rules are enabled to forbid naive datetimes. Convert to tenant timezone only at the API/print serialization boundary.
6. **Memory Hygiene:** Avoid holding large ORM/dict graphs in memory; stream or batch SQL updates via `UNNEST` / `COPY`.

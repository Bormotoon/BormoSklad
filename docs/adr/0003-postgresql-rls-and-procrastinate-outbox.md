# ADR-0003: PostgreSQL 18+ FORCE RLS and Procrastinate Transactional Outbox

- **Status:** Accepted
- **Date:** 2026-12-03

## Context
Self-hosted installations need strict multi-tenant isolation without operational sprawl (no mandatory Redis/RabbitMQ/Kafka) and without dual-write desynchronization between DB commits and background jobs.

## Decision
1. Use **PostgreSQL 18+** as both primary database and transactional job queue via **Procrastinate** (`psycopg 3`), enqueueing `costing.repost_sku`, webhooks, and marketplace sync jobs on the same transaction connection (`connection=conn`).
2. Enforce `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` on every tenant-scoped table for non-owner, `NOBYPASSRLS` role `bormosklad_app`.
3. Set tenant context strictly via `set_config('app.tenant_id', ..., true)` (`SET LOCAL`) inside `tenant_tx` for PgBouncer `transaction pooling` compatibility.
4. Set `jit = off` on OLTP connections and manage zero-downtime schema changes with `pgroll` + `Squawk`.

## Consequences
- Tier 1 SMB deployments run cleanly on a single 2 vCPU / 4 GB RAM VPS with no Redis/Kafka.
- Rollbacks atomically cancel enqueued background tasks.
- Cross-tenant data leakage is blocked at the database engine level.

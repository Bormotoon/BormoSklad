---
trigger: model_decision
description: PostgreSQL 18 schema, RLS, indexing, and zero-downtime migration rules.
---
# PostgreSQL 18 & RLS Rules (`migrations/`)

1. **Keys & Timestamps:** Use UUIDv7 for primary keys (time-ordered B-tree locality) and `TIMESTAMPTZ` (UTC) for all timestamps.
2. **Mandatory FORCE RLS:** Every table containing `tenant_id` MUST have:
   - `ALTER TABLE <tbl> ENABLE ROW LEVEL SECURITY;`
   - `ALTER TABLE <tbl> FORCE ROW LEVEL SECURITY;`
   - Policy `tenant_isolation_<tbl>` for role `bormosklad_app` using `tenant_id = current_setting('app.tenant_id', true)::uuid`.
   - No correlated subqueries inside RLS policies.
3. **Tenant-Prefixed Indexes:** Lead every composite B-tree index with `tenant_id` so RLS queries always use Index Scans.
4. **Dual-Representation Custom Attributes:** Never rely solely on `JSONB @>` GIN indexes for multi-condition filtering (avoids `contsel = 0.001` Seq Scan + JIT trap). Maintain `attributes_json` for fast reads AND `entity_attribute_index` for indexed attribute queries.
5. **Zero-Downtime Migrations:** Always set `SET lock_timeout = '3s';`, use `CREATE INDEX CONCURRENTLY`, add constraints `NOT VALID` before `VALIDATE CONSTRAINT`, and follow Expand-and-Contract via `pgroll` + `Squawk`.

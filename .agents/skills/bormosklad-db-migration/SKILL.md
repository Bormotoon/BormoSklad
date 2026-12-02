---
name: bormosklad-db-migration
description: Runbook for creating zero-downtime PostgreSQL 18 migrations with FORCE ROW LEVEL SECURITY, tenant-prefixed indexes, and Squawk/pgroll compliance.
---
# Creating a Zero-Downtime PostgreSQL 18 Migration

## Checklist
1. **Lock Timeout:** Start every SQL migration with `SET lock_timeout = '3s';`.
2. **Non-Blocking DDL:**
   - Use `CREATE INDEX CONCURRENTLY` for indexes on existing tables.
   - Add `CHECK` or `FOREIGN KEY` constraints with `NOT VALID`, then validate in a separate step.
   - Never rename or drop columns in the same release (use Expand-and-Contract via `pgroll`).
3. **Mandatory FORCE RLS (for every table with `tenant_id`):**
   ```sql
   ALTER TABLE <table_name> ENABLE ROW LEVEL SECURITY;
   ALTER TABLE <table_name> FORCE ROW LEVEL SECURITY;
   CREATE POLICY tenant_isolation_<table_name> ON <table_name>
       FOR ALL TO bormosklad_app
       USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
       WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
   ```
   Grant `SELECT, INSERT, UPDATE, DELETE` to `bormosklad_app`.
4. **Indexes:** Lead all composite B-tree indexes with `tenant_id`.
5. **Custom Attributes:** If adding queryable custom attributes, ensure synchronization with `entity_attribute_index` (Dual-Representation).
6. **Verify:**
   - Apply against local PostgreSQL 18 (`make db-up` / `psql`).
   - Run an integration test as `bormosklad_app` verifying Tenant A cannot read or write Tenant B rows, and that queries without `SET LOCAL app.tenant_id` return 0 rows.

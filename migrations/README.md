# Database Migrations (`migrations/`)

BormoSklad uses **PostgreSQL 18+** with **Zero-Downtime Expand-and-Contract** migrations:

- `migrations/sql/0000_bootstrap_roles.sql` and `0001_initial_core_schema.sql` bootstrap fresh environments and test databases.
- Incremental schema changes in production follow **`pgroll`** (versioned view schemas, batched backfill, instant rollback) and are linted by **`Squawk`** in CI.
- Mandatory rules for every migration:
  1. Always set `SET lock_timeout = '3s';`.
  2. Always use `CREATE INDEX CONCURRENTLY` on existing populated tables.
  3. Always add constraints with `NOT VALID` followed by `VALIDATE CONSTRAINT`.
  4. Every new table with `tenant_id` MUST enable `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and create a `tenant_isolation_<table>` policy for `bormosklad_app`.
  5. Never drop deprecated columns in the same release (wait at least 1 full release).

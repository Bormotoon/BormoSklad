-- Phase P0/P1/P2 Security & Correctness Fixes.
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY.

SET lock_timeout = '3s';

-- ============================================================================
-- P0-02: Employee password hashes for Basic Auth & token issuance
-- ============================================================================
ALTER TABLE employees
    ADD COLUMN IF NOT EXISTS password_hash TEXT;

-- ============================================================================
-- P0-03: Persistent token revocation & active Remap session tracking
-- ============================================================================
CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti TEXT PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_revoked_tokens_expires_at
    ON revoked_tokens (expires_at);

ALTER TABLE revoked_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE revoked_tokens FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_revoked_tokens ON revoked_tokens;
CREATE POLICY tenant_isolation_revoked_tokens ON revoked_tokens
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

CREATE TABLE IF NOT EXISTS active_remap_tokens (
    subject_key TEXT PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    jti TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_active_remap_tokens_tenant
    ON active_remap_tokens (tenant_id, expires_at);

ALTER TABLE active_remap_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE active_remap_tokens FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_active_remap_tokens ON active_remap_tokens;
CREATE POLICY tenant_isolation_active_remap_tokens ON active_remap_tokens
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- ============================================================================
-- P1-02: Exact checkpoint cutoff cursor (cutoff_moment, cutoff_seq_id)
-- ============================================================================
ALTER TABLE monthly_cost_checkpoints
    ADD COLUMN IF NOT EXISTS cutoff_moment TIMESTAMPTZ NOT NULL DEFAULT '1970-01-01T00:00:00Z';

ALTER TABLE monthly_cost_checkpoints
    ADD COLUMN IF NOT EXISTS cutoff_seq_id BIGINT NOT NULL DEFAULT 0;

-- ============================================================================
-- P2-03: External warehouse IDs for marketplace channels & sync state
-- ============================================================================
ALTER TABLE marketplace_channels
    ADD COLUMN IF NOT EXISTS external_warehouse_id TEXT;

ALTER TABLE stock_sync_state
    ADD COLUMN IF NOT EXISTS external_warehouse_id TEXT;

-- ============================================================================
-- P2-04: TTL for vendor_context_keys
-- ============================================================================
ALTER TABLE vendor_context_keys
    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;

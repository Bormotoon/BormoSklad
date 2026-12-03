-- Audit Round 2 Security, RLS, Indexing, and Metrics Fixes.
-- Every tenant-scoped table policy uses NULLIF(current_setting('app.tenant_id', true), '')::uuid.

SET lock_timeout = '3s';

-- ============================================================================
-- F1-01.1: Fix RLS policies on revoked_tokens & active_remap_tokens (NULLIF)
-- ============================================================================
ALTER TABLE revoked_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE revoked_tokens FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_revoked_tokens ON revoked_tokens;
CREATE POLICY tenant_isolation_revoked_tokens ON revoked_tokens
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

ALTER TABLE active_remap_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE active_remap_tokens FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_active_remap_tokens ON active_remap_tokens;
CREATE POLICY tenant_isolation_active_remap_tokens ON active_remap_tokens
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- ============================================================================
-- F1-01.2: Tenant-isolated composite PK on active_remap_tokens
-- ============================================================================
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_active_remap_tokens_tenant_subject
    ON active_remap_tokens (tenant_id, subject_key);

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'active_remap_tokens'
          AND c.conname = 'active_remap_tokens_pkey'
          AND array_length(c.conkey, 1) = 1
    ) THEN
        ALTER TABLE active_remap_tokens DROP CONSTRAINT active_remap_tokens_pkey;
        ALTER TABLE active_remap_tokens
            ADD CONSTRAINT active_remap_tokens_pkey
            PRIMARY KEY USING INDEX uq_active_remap_tokens_tenant_subject;
    END IF;
END $$;

-- ============================================================================
-- F1-01.3: Tenant-prefixed & TTL indexes
-- ============================================================================
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_revoked_tokens_tenant_expires
    ON revoked_tokens (tenant_id, expires_at);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_vendor_jti_nonces_expires
    ON vendor_jti_nonces (expires_at);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_vendor_context_keys_tenant_expires
    ON vendor_context_keys (tenant_id, expires_at);

-- ============================================================================
-- F1-01.4: SECURITY DEFINER aggregate metrics snapshot (bypasses FORCE RLS safely)
-- ============================================================================
CREATE OR REPLACE FUNCTION public.get_system_metrics_snapshot()
RETURNS TABLE (procrastinate_depth BIGINT, sync_lag_count BIGINT)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_depth BIGINT := 0;
    v_lag BIGINT := 0;
BEGIN
    IF to_regclass('public.procrastinate_jobs') IS NOT NULL THEN
        SELECT COUNT(*)::BIGINT INTO v_depth
        FROM public.procrastinate_jobs
        WHERE status = 'todo';
    END IF;
    IF to_regclass('public.stock_sync_state') IS NOT NULL THEN
        SELECT COUNT(*)::BIGINT INTO v_lag
        FROM public.stock_sync_state
        WHERE dirty = TRUE;
    END IF;
    RETURN QUERY SELECT v_depth, v_lag;
END;
$$;

REVOKE ALL ON FUNCTION public.get_system_metrics_snapshot() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.get_system_metrics_snapshot() TO bormosklad_app;

-- ============================================================================
-- F1-01.5: Explicit GRANTs for bormosklad_app
-- ============================================================================
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bormosklad_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bormosklad_app;

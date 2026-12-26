-- Audit Round 3 Schema, Indexing, Partitioning, Commitment Symmetry & Costing Fixes.
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY with NULLIF.

SET lock_timeout = '3s';

-- ============================================================================
-- 1. Bundle & Move backdated replay lineage on stock_ledger
-- ============================================================================
ALTER TABLE stock_ledger
    ADD COLUMN IF NOT EXISTS orig_doc_line_id UUID;

ALTER TABLE stock_ledger
    ADD COLUMN IF NOT EXISTS linked_ledger_seq BIGINT;

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_stock_ledger_tenant_orig_line ON stock_ledger (tenant_id, orig_doc_line_id)
    WHERE is_active = TRUE AND orig_doc_line_id IS NOT NULL;

-- ============================================================================
-- 2. Exact reserve/intransit release tracking for symmetric unpost
-- ============================================================================
CREATE TABLE IF NOT EXISTS document_commitment_releases (
    tenant_id UUID NOT NULL,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    order_doc_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    warehouse_id UUID NOT NULL,
    assortment_id UUID NOT NULL,
    commitment_type TEXT NOT NULL CHECK (commitment_type IN ('RESERVE', 'INTRANSIT')),
    released_qty NUMERIC(18,6) NOT NULL CHECK (released_qty > 0),
    PRIMARY KEY (tenant_id, document_id, order_doc_id, warehouse_id, assortment_id, commitment_type)
);

ALTER TABLE document_commitment_releases ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_commitment_releases FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_document_commitment_releases ON document_commitment_releases;
CREATE POLICY tenant_isolation_document_commitment_releases ON document_commitment_releases
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- ============================================================================
-- 3. pg_trgm GIN indexes for fast substring/prefix ILIKE searches
-- ============================================================================
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_assortment_name_trgm
    ON assortment USING gin (name gin_trgm_ops);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_assortment_code_trgm
    ON assortment USING gin (code gin_trgm_ops)
    WHERE code IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_counterparties_name_trgm
    ON counterparties USING gin (name gin_trgm_ops);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_documents_doc_number_trgm
    ON documents USING gin (doc_number gin_trgm_ops);

-- ============================================================================
-- 4. Tenant-prefixed marketplace dirty index
-- ============================================================================
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sync_dirty_tenant
    ON stock_sync_state (tenant_id, channel_id, next_attempt_at, priority DESC)
    WHERE dirty = TRUE;

-- ============================================================================
-- 5. Expand vendor_apps.status CHECK constraint safely (NOT VALID -> VALIDATE)
-- ============================================================================
ALTER TABLE vendor_apps DROP CONSTRAINT IF EXISTS vendor_apps_status_check;
ALTER TABLE vendor_apps
    ADD CONSTRAINT vendor_apps_status_check
    CHECK (status IN (
        'INSTALLED', 'ACTIVE', 'SUSPENDED',
        'Activated', 'SettingsRequired', 'Activating', 'Suspended'
    )) NOT VALID;
ALTER TABLE vendor_apps VALIDATE CONSTRAINT vendor_apps_status_check;

-- ============================================================================
-- 6. Monthly partitions for stock_ledger and audit_events (2027-01 .. 2027-12)
-- ============================================================================
DO $$
DECLARE
    m INT;
    start_dt DATE;
    end_dt DATE;
    suffix TEXT;
BEGIN
    FOR m IN 1..12 LOOP
        start_dt := make_date(2027, m, 1);
        end_dt := (start_dt + INTERVAL '1 month')::DATE;
        suffix := to_char(start_dt, 'YYYY_MM');
        EXECUTE format(
            'CREATE TABLE IF NOT EXISTS stock_ledger_%s PARTITION OF stock_ledger FOR VALUES FROM (%L) TO (%L)',
            suffix, start_dt, end_dt
        );
        EXECUTE format(
            'CREATE TABLE IF NOT EXISTS audit_events_%s PARTITION OF audit_events FOR VALUES FROM (%L) TO (%L)',
            suffix, start_dt, end_dt
        );
    END LOOP;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bormosklad_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bormosklad_app;

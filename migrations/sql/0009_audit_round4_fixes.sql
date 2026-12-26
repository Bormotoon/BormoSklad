-- Audit Round 4: Partition RLS Hardening, Tenants Least Privilege,
-- 2026 Partitions, Tenant-Prefixed GIN/Trigram Indexes, Missing FKs & target_slot_id.

SET lock_timeout = '3s';

CREATE EXTENSION IF NOT EXISTS btree_gin;

-- ============================================================================
-- 1. Revoke direct bormosklad_app privileges on child partitions
--    (PostgreSQL child partitions do not inherit parent FORCE RLS!)
-- ============================================================================
DO $$
DECLARE
    part_name TEXT;
BEGIN
    FOR part_name IN
        SELECT c.relname
        FROM pg_inherits i
        JOIN pg_class p ON p.oid = i.inhparent
        JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND p.relname IN ('stock_ledger', 'audit_events')
    LOOP
        EXECUTE format('REVOKE ALL ON TABLE %I FROM bormosklad_app', part_name);
    END LOOP;
END $$;

-- ============================================================================
-- 2. Restrict bormosklad_app on tenants (SELECT only) + SECURITY DEFINER helpers
-- ============================================================================
REVOKE INSERT, UPDATE, DELETE ON TABLE tenants FROM bormosklad_app;
GRANT SELECT ON TABLE tenants TO bormosklad_app;

CREATE OR REPLACE FUNCTION fn_create_tenant(
    p_id UUID,
    p_slug TEXT,
    p_name TEXT,
    p_timezone TEXT,
    p_base_currency CHAR(3),
    p_costing_method TEXT,
    p_stock_policy TEXT,
    p_trash_enabled BOOLEAN,
    p_closed_periods JSONB,
    p_created_at TIMESTAMPTZ
)
RETURNS SETOF tenants
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    INSERT INTO tenants (
        id, slug, name, timezone, base_currency,
        costing_method, stock_policy, trash_enabled,
        closed_periods, created_at
    )
    VALUES (
        p_id, p_slug, p_name, p_timezone, p_base_currency,
        p_costing_method, p_stock_policy, p_trash_enabled,
        p_closed_periods, p_created_at
    )
    RETURNING *;
$$;

CREATE OR REPLACE FUNCTION fn_set_tenant_closed_period(
    p_tenant_id UUID,
    p_doc_type TEXT,
    p_closed_until TEXT
)
RETURNS VOID
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    UPDATE tenants
    SET closed_periods = jsonb_set(closed_periods, ARRAY[p_doc_type], to_jsonb(p_closed_until), true)
    WHERE id = p_tenant_id;
$$;

REVOKE ALL ON FUNCTION fn_create_tenant(UUID, TEXT, TEXT, TEXT, CHAR(3), TEXT, TEXT, BOOLEAN, JSONB, TIMESTAMPTZ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION fn_create_tenant(UUID, TEXT, TEXT, TEXT, CHAR(3), TEXT, TEXT, BOOLEAN, JSONB, TIMESTAMPTZ) TO bormosklad_app;

REVOKE ALL ON FUNCTION fn_set_tenant_closed_period(UUID, TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION fn_set_tenant_closed_period(UUID, TEXT, TEXT) TO bormosklad_app;

-- ============================================================================
-- 3. Create missing 2026 monthly partitions (draining any rows from _default)
-- ============================================================================
DO $$
DECLARE
    m INT;
    start_dt TIMESTAMPTZ;
    end_dt TIMESTAMPTZ;
    suffix TEXT;
    sl_part TEXT;
    ae_part TEXT;
    has_rows BOOLEAN;
BEGIN
    FOR m IN 1..12 LOOP
        start_dt := make_timestamptz(2026, m, 1, 0, 0, 0, 'UTC');
        end_dt := start_dt + INTERVAL '1 month';
        suffix := to_char(start_dt AT TIME ZONE 'UTC', 'YYYY_MM');
        sl_part := 'stock_ledger_' || suffix;
        ae_part := 'audit_events_' || suffix;

        IF to_regclass('public.' || sl_part) IS NULL THEN
            SELECT EXISTS (
                SELECT 1 FROM stock_ledger_default
                WHERE moment >= start_dt AND moment < end_dt
            ) INTO has_rows;
            IF has_rows THEN
                CREATE TEMP TABLE _drain_sl (LIKE stock_ledger_default) ON COMMIT DROP;
                WITH moved AS (
                    DELETE FROM stock_ledger_default
                    WHERE moment >= start_dt AND moment < end_dt
                    RETURNING *
                )
                INSERT INTO _drain_sl SELECT * FROM moved;

                EXECUTE format(
                    'CREATE TABLE %I PARTITION OF stock_ledger FOR VALUES FROM (%L) TO (%L)',
                    sl_part, start_dt, end_dt
                );
                INSERT INTO stock_ledger OVERRIDING SYSTEM VALUE SELECT * FROM _drain_sl;
                DROP TABLE _drain_sl;
            ELSE
                EXECUTE format(
                    'CREATE TABLE %I PARTITION OF stock_ledger FOR VALUES FROM (%L) TO (%L)',
                    sl_part, start_dt, end_dt
                );
            END IF;
        END IF;
        EXECUTE format('REVOKE ALL ON TABLE %I FROM bormosklad_app', sl_part);

        IF to_regclass('public.' || ae_part) IS NULL THEN
            SELECT EXISTS (
                SELECT 1 FROM audit_events_default
                WHERE created_at >= start_dt AND created_at < end_dt
            ) INTO has_rows;
            IF has_rows THEN
                CREATE TEMP TABLE _drain_ae (LIKE audit_events_default) ON COMMIT DROP;
                WITH moved AS (
                    DELETE FROM audit_events_default
                    WHERE created_at >= start_dt AND created_at < end_dt
                    RETURNING *
                )
                INSERT INTO _drain_ae SELECT * FROM moved;

                EXECUTE format(
                    'CREATE TABLE %I PARTITION OF audit_events FOR VALUES FROM (%L) TO (%L)',
                    ae_part, start_dt, end_dt
                );
                INSERT INTO audit_events SELECT * FROM _drain_ae;
                DROP TABLE _drain_ae;
            ELSE
                EXECUTE format(
                    'CREATE TABLE %I PARTITION OF audit_events FOR VALUES FROM (%L) TO (%L)',
                    ae_part, start_dt, end_dt
                );
            END IF;
        END IF;
        EXECUTE format('REVOKE ALL ON TABLE %I FROM bormosklad_app', ae_part);
    END LOOP;
END $$;

-- ============================================================================
-- 4. Recreate idx_audit_tenant_entity on parent audit_events
-- ============================================================================
DROP INDEX IF EXISTS idx_audit_tenant_entity;
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_audit_tenant_entity ON audit_events (tenant_id, entity_type, entity_id, created_at DESC);

-- Ensure revoked_tokens & active_remap_tokens also use NULLIF in RLS policy
DROP POLICY IF EXISTS tenant_isolation_revoked_tokens ON revoked_tokens;
CREATE POLICY tenant_isolation_revoked_tokens ON revoked_tokens
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

DROP POLICY IF EXISTS tenant_isolation_active_remap_tokens ON active_remap_tokens;
CREATE POLICY tenant_isolation_active_remap_tokens ON active_remap_tokens
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- ============================================================================
-- 5. document_lines.target_slot_id + missing indexes
-- ============================================================================
ALTER TABLE document_lines ADD COLUMN IF NOT EXISTS target_slot_id UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_document_lines_target_slot'
    ) THEN
        ALTER TABLE document_lines
            ADD CONSTRAINT fk_document_lines_target_slot
            FOREIGN KEY (target_slot_id) REFERENCES warehouse_slots(id) NOT VALID;
    END IF;
END $$;
ALTER TABLE document_lines VALIDATE CONSTRAINT fk_document_lines_target_slot;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_document_lines_tenant_assortment
    ON document_lines (tenant_id, assortment_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_document_lines_tracking_codes_gin
    ON document_lines USING GIN (tracking_codes)
    WHERE cardinality(tracking_codes) > 0;

-- ============================================================================
-- 6. Replace global pg_trgm indexes with tenant-prefixed (btree_gin) indexes
-- ============================================================================
DROP INDEX CONCURRENTLY IF EXISTS idx_assortment_name_trgm;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_assortment_name_trgm
    ON assortment USING gin (tenant_id, name gin_trgm_ops);

DROP INDEX CONCURRENTLY IF EXISTS idx_assortment_code_trgm;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_assortment_code_trgm
    ON assortment USING gin (tenant_id, code gin_trgm_ops)
    WHERE code IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS idx_counterparties_name_trgm;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_counterparties_name_trgm
    ON counterparties USING gin (tenant_id, name gin_trgm_ops);

DROP INDEX CONCURRENTLY IF EXISTS idx_documents_doc_number_trgm;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_documents_doc_number_trgm
    ON documents USING gin (tenant_id, doc_number gin_trgm_ops);

-- ============================================================================
-- 7. Missing FKs on documents & assortment.folder_id (NOT VALID -> VALIDATE)
-- ============================================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_documents_organization') THEN
        ALTER TABLE documents
            ADD CONSTRAINT fk_documents_organization
            FOREIGN KEY (organization_id) REFERENCES organizations(id) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_documents_counterparty') THEN
        ALTER TABLE documents
            ADD CONSTRAINT fk_documents_counterparty
            FOREIGN KEY (counterparty_id) REFERENCES counterparties(id) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_documents_contract') THEN
        ALTER TABLE documents
            ADD CONSTRAINT fk_documents_contract
            FOREIGN KEY (contract_id) REFERENCES contracts(id) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_documents_project') THEN
        ALTER TABLE documents
            ADD CONSTRAINT fk_documents_project
            FOREIGN KEY (project_id) REFERENCES projects(id) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_documents_state') THEN
        ALTER TABLE documents
            ADD CONSTRAINT fk_documents_state
            FOREIGN KEY (state_id) REFERENCES document_states(id) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_assortment_folder') THEN
        ALTER TABLE assortment
            ADD CONSTRAINT fk_assortment_folder
            FOREIGN KEY (folder_id) REFERENCES product_folders(id) NOT VALID;
    END IF;
END $$;

ALTER TABLE documents VALIDATE CONSTRAINT fk_documents_organization;
ALTER TABLE documents VALIDATE CONSTRAINT fk_documents_counterparty;
ALTER TABLE documents VALIDATE CONSTRAINT fk_documents_contract;
ALTER TABLE documents VALIDATE CONSTRAINT fk_documents_project;
ALTER TABLE documents VALIDATE CONSTRAINT fk_documents_state;
ALTER TABLE assortment VALIDATE CONSTRAINT fk_assortment_folder;

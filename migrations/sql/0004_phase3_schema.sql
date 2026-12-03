-- Phase 3: Retail POS (retail_stores, retail_shifts, fiscal_receipts) & Vendor API 1.0.
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY.

SET lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS retail_stores (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    warehouse_id UUID NOT NULL REFERENCES warehouses(id),
    organization_id UUID NOT NULL REFERENCES organizations(id),
    allow_negative_stock BOOLEAN NOT NULL DEFAULT TRUE,
    archived BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS retail_shifts (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    retail_store_id UUID NOT NULL REFERENCES retail_stores(id),
    cashier_id UUID,
    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMPTZ,
    opening_cash_minor BIGINT NOT NULL DEFAULT 0,
    closing_cash_minor BIGINT,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    sync_id UUID,
    UNIQUE (tenant_id, sync_id)
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_retail_shifts_tenant_store
    ON retail_shifts (tenant_id, retail_store_id, status);

CREATE TABLE IF NOT EXISTS fiscal_receipts (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    retail_shift_id UUID NOT NULL REFERENCES retail_shifts(id),
    document_id UUID,
    receipt_type TEXT NOT NULL CHECK (receipt_type IN ('SELL', 'RETURN', 'CASH_IN', 'CASH_OUT')),
    total_minor BIGINT NOT NULL DEFAULT 0,
    fiscal_doc_sign TEXT,
    fn_number TEXT,
    kkt_reg_number TEXT,
    fiscal_doc_number BIGINT,
    receipt_zip_b64 TEXT,
    marking_check_result JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fiscal_receipts_tenant_shift
    ON fiscal_receipts (tenant_id, retail_shift_id);

CREATE TABLE IF NOT EXISTS vendor_apps (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    app_uid TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('INSTALLED', 'ACTIVE', 'SUSPENDED')),
    access_token TEXT NOT NULL,
    widgets_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    buttons_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    installed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, app_uid)
);

CREATE TABLE IF NOT EXISTS vendor_jti_nonces (
    jti TEXT PRIMARY KEY,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS vendor_context_keys (
    context_key TEXT PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    app_uid TEXT NOT NULL,
    entity_type TEXT,
    entity_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DO $$
DECLARE
    tbl TEXT;
    phase3_tables TEXT[] := ARRAY[
        'retail_stores',
        'retail_shifts',
        'fiscal_receipts',
        'vendor_apps',
        'vendor_context_keys'
    ];
BEGIN
    FOREACH tbl IN ARRAY phase3_tables LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation_%I ON %I', tbl, tbl);
        EXECUTE format(
            'CREATE POLICY tenant_isolation_%I ON %I FOR ALL TO bormosklad_app USING (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)',
            tbl, tbl
        );
    END LOOP;
END
$$;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bormosklad_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bormosklad_app;

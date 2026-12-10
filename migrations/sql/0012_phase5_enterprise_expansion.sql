-- Phase 5: Enterprise Expansion (Currencies, Discounts/Bonuses, Reorder Rules,
-- Entity Files, FBS 2.0 Shipments, Warehouse Slot Ordering, Bank Exchange Idempotency).
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY.

SET lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS currencies (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    code CHAR(3) NOT NULL,
    name TEXT NOT NULL,
    full_name TEXT,
    rate NUMERIC(18,8) NOT NULL DEFAULT 1.0,
    multiplicity INT NOT NULL DEFAULT 1 CHECK (multiplicity > 0),
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    is_indirect BOOLEAN NOT NULL DEFAULT FALSE,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, code)
);

CREATE TABLE IF NOT EXISTS discounts (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    discount_type TEXT NOT NULL CHECK (discount_type IN ('accumulation', 'personal', 'special_price', 'bonus_program')),
    discount_bps INT NOT NULL DEFAULT 0 CHECK (discount_bps >= 0 AND discount_bps <= 10000),
    levels_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    accrual_bps INT NOT NULL DEFAULT 0,
    max_pay_bps INT NOT NULL DEFAULT 10000,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS bonus_transactions (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    counterparty_id UUID NOT NULL REFERENCES counterparties(id),
    bonus_program_id UUID REFERENCES discounts(id),
    document_id UUID REFERENCES documents(id),
    transaction_type TEXT NOT NULL CHECK (transaction_type IN ('EARNING', 'SPENDING')),
    bonus_value_minor BIGINT NOT NULL,
    moment TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS reorder_rules (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    warehouse_id UUID NOT NULL REFERENCES warehouses(id),
    assortment_id UUID NOT NULL REFERENCES assortment(id),
    min_qty NUMERIC(18,6) NOT NULL CHECK (min_qty >= 0),
    max_qty NUMERIC(18,6) NOT NULL CHECK (max_qty >= min_qty),
    multiple_qty NUMERIC(18,6) NOT NULL DEFAULT 1.0 CHECK (multiple_qty > 0),
    lead_time_days INT NOT NULL DEFAULT 1 CHECK (lead_time_days >= 0),
    route TEXT NOT NULL DEFAULT 'BUY' CHECK (route IN ('BUY', 'MOVE', 'MANUFACTURE')),
    preferred_counterparty_id UUID REFERENCES counterparties(id),
    source_warehouse_id UUID REFERENCES warehouses(id),
    plan_id UUID REFERENCES processing_plans(id),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (tenant_id, warehouse_id, assortment_id)
);

CREATE TABLE IF NOT EXISTS entity_files (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    kind TEXT NOT NULL DEFAULT 'file' CHECK (kind IN ('image', 'file')),
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes >= 0),
    sha256_hex TEXT NOT NULL,
    content_b64 TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS fbs_shipments (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    channel_id UUID NOT NULL REFERENCES marketplace_channels(id),
    external_supply_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'PACKED', 'SHIPPED', 'CANCELLED')),
    order_doc_ids UUID[] NOT NULL DEFAULT '{}',
    sgtin_map_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    sticker_zpl TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE warehouse_slots
    ADD COLUMN IF NOT EXISTS sort_order INT NOT NULL DEFAULT 0;

ALTER TABLE finance_ledger
    ADD COLUMN IF NOT EXISTS bank_doc_key TEXT;

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_finance_ledger_tenant_bank_key
    ON finance_ledger (tenant_id, bank_doc_key)
    WHERE bank_doc_key IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_currencies_tenant_code
    ON currencies (tenant_id, code);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_discounts_tenant_active
    ON discounts (tenant_id, active, discount_type);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_bonus_transactions_tenant_cp
    ON bonus_transactions (tenant_id, counterparty_id, moment DESC);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_reorder_rules_tenant_wh
    ON reorder_rules (tenant_id, warehouse_id, active);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_files_tenant_entity
    ON entity_files (tenant_id, entity_type, entity_id, created_at DESC);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fbs_shipments_tenant_channel
    ON fbs_shipments (tenant_id, channel_id, status);

DO $$
DECLARE
    tbl TEXT;
    phase5_tables TEXT[] := ARRAY[
        'currencies',
        'discounts',
        'bonus_transactions',
        'reorder_rules',
        'entity_files',
        'fbs_shipments'
    ];
BEGIN
    FOREACH tbl IN ARRAY phase5_tables LOOP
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

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    currencies,
    discounts,
    bonus_transactions,
    reorder_rules,
    entity_files,
    fbs_shipments
TO bormosklad_app;

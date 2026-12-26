-- BormoSklad Initial Core Schema (PostgreSQL 18+)
-- Aligned with bormosklad_python_rust.md Section 5.1.
-- Every tenant-scoped table has BOTH `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`.

SET lock_timeout = '3s';

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ============================================================================
-- 1. TENANTS & DEPARTMENTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS tenants (
    id UUID PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Europe/Moscow',
    base_currency CHAR(3) NOT NULL DEFAULT 'RUB',
    costing_method TEXT NOT NULL DEFAULT 'FIFO' CHECK (costing_method IN ('FIFO', 'AVCO')),
    stock_policy TEXT NOT NULL DEFAULT 'PERMISSIVE' CHECK (stock_policy IN ('STRICT_BLOCK', 'PERMISSIVE')),
    trash_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    closed_periods JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS departments (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    external_code TEXT,
    archived BOOLEAN NOT NULL DEFAULT FALSE
);

-- ============================================================================
-- 2. POLYMORPHIC ASSORTMENT (product, variant, bundle, service, consignment)
-- ============================================================================
CREATE TABLE IF NOT EXISTS assortment (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    kind TEXT NOT NULL CHECK (kind IN ('product', 'variant', 'bundle', 'service', 'consignment')),
    parent_id UUID REFERENCES assortment(id),
    folder_id UUID,
    name TEXT NOT NULL,
    code TEXT,
    article TEXT,
    external_code TEXT,
    sync_id UUID,
    uom_code TEXT NOT NULL DEFAULT '796',
    weight_grams BIGINT NOT NULL DEFAULT 0,
    volume_ml BIGINT NOT NULL DEFAULT 0,
    buy_price_minor BIGINT NOT NULL DEFAULT 0,
    sale_prices JSONB NOT NULL DEFAULT '[]'::jsonb,
    barcodes JSONB NOT NULL DEFAULT '[]'::jsonb,
    tracking_type TEXT NOT NULL DEFAULT 'NONE' CHECK (tracking_type IN ('NONE', 'LOT', 'SERIAL', 'MARKING')),
    lot_label TEXT,
    expiry_date DATE,
    bundle_overhead_minor BIGINT NOT NULL DEFAULT 0,
    attributes_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    owner_id UUID,
    department_id UUID REFERENCES departments(id),
    shared BOOLEAN NOT NULL DEFAULT TRUE,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, sync_id)
);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_assortment_tenant_kind ON assortment (tenant_id, kind) WHERE NOT archived;
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_assortment_tenant_updated ON assortment (tenant_id, updated_at DESC);
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_assortment_tenant_code ON assortment (tenant_id, code);
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_assortment_tenant_article ON assortment (tenant_id, article);

CREATE TABLE IF NOT EXISTS bundle_components (
    tenant_id UUID NOT NULL,
    bundle_id UUID NOT NULL REFERENCES assortment(id) ON DELETE CASCADE,
    component_id UUID NOT NULL REFERENCES assortment(id),
    quantity NUMERIC(18,6) NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (tenant_id, bundle_id, component_id)
);

-- ============================================================================
-- 3. WAREHOUSES & ADDRESS STORAGE SLOTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS warehouses (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    code TEXT,
    address_storage BOOLEAN NOT NULL DEFAULT FALSE,
    archived BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS warehouse_slots (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    warehouse_id UUID NOT NULL REFERENCES warehouses(id),
    zone_name TEXT NOT NULL,
    name TEXT NOT NULL,
    barcode TEXT,
    UNIQUE (tenant_id, warehouse_id, name)
);

-- ============================================================================
-- 4. DOCUMENTS, LINES & LINKS
-- ============================================================================
CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    doc_type TEXT NOT NULL,
    doc_number TEXT NOT NULL,
    moment TIMESTAMPTZ NOT NULL,
    applicable BOOLEAN NOT NULL DEFAULT FALSE,
    state_id UUID,
    organization_id UUID NOT NULL,
    counterparty_id UUID,
    contract_id UUID,
    project_id UUID,
    warehouse_id UUID REFERENCES warehouses(id),
    target_wh_id UUID REFERENCES warehouses(id),
    currency_code CHAR(3) NOT NULL DEFAULT 'RUB',
    currency_rate NUMERIC(18,8) NOT NULL DEFAULT 1.0,
    vat_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    vat_included BOOLEAN NOT NULL DEFAULT TRUE,
    sum_minor BIGINT NOT NULL DEFAULT 0,
    overhead_minor BIGINT NOT NULL DEFAULT 0,
    overhead_dist TEXT NOT NULL DEFAULT 'price' CHECK (overhead_dist IN ('price', 'weight', 'volume')),
    reserve_mode TEXT NOT NULL DEFAULT 'NONE' CHECK (reserve_mode IN ('NONE', 'ALL', 'LINE')),
    sync_id UUID,
    external_code TEXT,
    attributes_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    owner_id UUID,
    department_id UUID REFERENCES departments(id),
    shared BOOLEAN NOT NULL DEFAULT TRUE,
    revision INT NOT NULL DEFAULT 1,
    deleted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, doc_type, sync_id)
);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_docs_tenant_type_moment ON documents (tenant_id, doc_type, moment DESC) WHERE deleted_at IS NULL;
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_docs_tenant_updated ON documents (tenant_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS document_lines (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    line_no INT NOT NULL,
    assortment_id UUID NOT NULL REFERENCES assortment(id),
    lot_id UUID REFERENCES assortment(id),
    slot_id UUID REFERENCES warehouse_slots(id),
    quantity NUMERIC(18,6) NOT NULL CHECK (quantity > 0),
    reserve_qty NUMERIC(18,6) NOT NULL DEFAULT 0,
    intransit_qty NUMERIC(18,6) NOT NULL DEFAULT 0,
    price_minor BIGINT NOT NULL DEFAULT 0,
    discount_bps INT NOT NULL DEFAULT 0,
    vat_rate SMALLINT NOT NULL DEFAULT 0,
    allocated_overhead_minor BIGINT NOT NULL DEFAULT 0,
    computed_cost_minor BIGINT NOT NULL DEFAULT 0,
    has_negative_cost BOOLEAN NOT NULL DEFAULT FALSE,
    tracking_codes TEXT[] NOT NULL DEFAULT '{}'
);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_doc_lines_doc ON document_lines (tenant_id, document_id, line_no);

CREATE TABLE IF NOT EXISTS document_links (
    tenant_id UUID NOT NULL,
    parent_doc_id UUID NOT NULL REFERENCES documents(id),
    child_doc_id UUID NOT NULL REFERENCES documents(id),
    link_type TEXT NOT NULL,
    PRIMARY KEY (tenant_id, parent_doc_id, child_doc_id, link_type)
);

-- ============================================================================
-- 5. IMMUTABLE STOCK LEDGER, FIFO LAYERS, CHECKPOINTS & BALANCES
-- ============================================================================
CREATE TABLE IF NOT EXISTS stock_ledger (
    seq_id BIGINT GENERATED ALWAYS AS IDENTITY,
    tenant_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    slot_id UUID,
    assortment_id UUID NOT NULL,
    lot_id UUID,
    document_id UUID NOT NULL,
    doc_line_id UUID NOT NULL,
    doc_revision INT NOT NULL,
    doc_type TEXT NOT NULL,
    moment TIMESTAMPTZ NOT NULL,
    direction SMALLINT NOT NULL CHECK (direction IN (1, -1)),
    qty_delta NUMERIC(18,6) NOT NULL,
    inward_unit_cost_minor BIGINT,
    computed_cost_minor BIGINT NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (tenant_id, moment, seq_id)
) PARTITION BY RANGE (moment);

CREATE TABLE IF NOT EXISTS stock_ledger_default PARTITION OF stock_ledger DEFAULT;

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_ledger_replay
    ON stock_ledger (tenant_id, warehouse_id, assortment_id, moment, seq_id)
    WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS fifo_cost_layers (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    assortment_id UUID NOT NULL,
    lot_id UUID,
    expiry_date DATE,
    source_ledger_seq BIGINT NOT NULL,
    receipt_moment TIMESTAMPTZ NOT NULL,
    initial_qty NUMERIC(18,6) NOT NULL,
    remaining_qty NUMERIC(18,6) NOT NULL CHECK (remaining_qty >= 0),
    unit_cost_minor BIGINT NOT NULL
);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_fifo_open_layers
    ON fifo_cost_layers (tenant_id, warehouse_id, assortment_id, receipt_moment, source_ledger_seq)
    WHERE remaining_qty > 0;

CREATE TABLE IF NOT EXISTS monthly_cost_checkpoints (
    tenant_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    assortment_id UUID NOT NULL,
    checkpoint_month DATE NOT NULL,
    balance_qty NUMERIC(18,6) NOT NULL,
    balance_cost_minor BIGINT NOT NULL,
    open_layers_state JSONB NOT NULL,
    is_dirty BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (tenant_id, warehouse_id, assortment_id, checkpoint_month)
);

CREATE TABLE IF NOT EXISTS stock_balances (
    tenant_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    assortment_id UUID NOT NULL,
    stock_qty NUMERIC(18,6) NOT NULL DEFAULT 0,
    reserve_qty NUMERIC(18,6) NOT NULL DEFAULT 0,
    intransit_qty NUMERIC(18,6) NOT NULL DEFAULT 0,
    available_qty NUMERIC(18,6) GENERATED ALWAYS AS (stock_qty + intransit_qty - reserve_qty) STORED,
    total_cost_minor BIGINT NOT NULL DEFAULT 0,
    last_moment TIMESTAMPTZ,
    recalc_from TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, warehouse_id, assortment_id)
);

CREATE TABLE IF NOT EXISTS stock_lot_slot_balances (
    tenant_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    assortment_id UUID NOT NULL,
    lot_id UUID NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
    slot_id UUID NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
    stock_qty NUMERIC(18,6) NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, warehouse_id, assortment_id, lot_id, slot_id)
);

-- ============================================================================
-- 6. MARKETPLACE STOCK SYNC STATE (STATE TABLE PATTERN)
-- ============================================================================
CREATE TABLE IF NOT EXISTS stock_sync_state (
    tenant_id UUID NOT NULL,
    channel_id UUID NOT NULL,
    warehouse_id UUID NOT NULL,
    assortment_id UUID NOT NULL,
    external_sku TEXT NOT NULL,
    target_qty INT NOT NULL DEFAULT 0,
    version BIGINT NOT NULL DEFAULT 1,
    synced_version BIGINT NOT NULL DEFAULT 0,
    dirty BOOLEAN GENERATED ALWAYS AS (version > synced_version) STORED,
    priority SMALLINT NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, channel_id, warehouse_id, assortment_id)
);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_sync_dirty
    ON stock_sync_state (channel_id, next_attempt_at, priority DESC)
    WHERE dirty = TRUE;

-- ============================================================================
-- 7. DUAL-REPRESENTATION CUSTOM ATTRIBUTE INDEX
-- ============================================================================
CREATE TABLE IF NOT EXISTS entity_attribute_index (
    tenant_id UUID NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    attribute_id UUID NOT NULL,
    val_text TEXT,
    val_num NUMERIC(20,6),
    val_ts TIMESTAMPTZ,
    val_bool BOOLEAN,
    val_ref_id UUID,
    PRIMARY KEY (tenant_id, entity_type, attribute_id, entity_id)
);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_attr_text ON entity_attribute_index (tenant_id, entity_type, attribute_id, val_text) WHERE val_text IS NOT NULL;
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_attr_num ON entity_attribute_index (tenant_id, entity_type, attribute_id, val_num) WHERE val_num IS NOT NULL;
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_attr_ref ON entity_attribute_index (tenant_id, entity_type, attribute_id, val_ref_id) WHERE val_ref_id IS NOT NULL;

-- ============================================================================
-- 8. MANDATORY FORCE ROW LEVEL SECURITY ON ALL TENANT TABLES
-- ============================================================================
DO $$
DECLARE
    tbl TEXT;
    tenant_tables TEXT[] := ARRAY[
        'departments',
        'assortment',
        'bundle_components',
        'warehouses',
        'warehouse_slots',
        'documents',
        'document_lines',
        'document_links',
        'stock_ledger',
        'fifo_cost_layers',
        'monthly_cost_checkpoints',
        'stock_balances',
        'stock_lot_slot_balances',
        'stock_sync_state',
        'entity_attribute_index'
    ];
BEGIN
    FOREACH tbl IN ARRAY tenant_tables LOOP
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

-- Phase 1: Catalog entities (product_folders, price_types, counterparties,
-- organizations, contracts, projects) and document_states.
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY.

SET lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS product_folders (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    parent_id UUID REFERENCES product_folders(id),
    name TEXT NOT NULL,
    code TEXT,
    external_code TEXT,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_product_folders_tenant_parent
    ON product_folders (tenant_id, parent_id);

CREATE TABLE IF NOT EXISTS price_types (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    external_code TEXT
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_price_types_tenant_name
    ON price_types (tenant_id, name);

CREATE TABLE IF NOT EXISTS counterparties (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    company_type TEXT NOT NULL DEFAULT 'legal' CHECK (company_type IN ('legal', 'entrepreneur', 'individual')),
    inn TEXT,
    kpp TEXT,
    ogrn TEXT,
    email TEXT,
    phone TEXT,
    legal_address TEXT,
    actual_address TEXT,
    code TEXT,
    external_code TEXT,
    sync_id UUID,
    attributes_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    owner_id UUID,
    department_id UUID REFERENCES departments(id),
    shared BOOLEAN NOT NULL DEFAULT TRUE,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, sync_id)
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_counterparties_tenant_name
    ON counterparties (tenant_id, name) WHERE NOT archived;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_counterparties_tenant_inn
    ON counterparties (tenant_id, inn) WHERE inn IS NOT NULL;

CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    legal_title TEXT,
    inn TEXT,
    kpp TEXT,
    ogrn TEXT,
    legal_address TEXT,
    email TEXT,
    phone TEXT,
    code TEXT,
    external_code TEXT,
    sync_id UUID,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, sync_id)
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_organizations_tenant_name
    ON organizations (tenant_id, name) WHERE NOT archived;

CREATE TABLE IF NOT EXISTS contracts (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    code TEXT,
    contract_type TEXT NOT NULL DEFAULT 'Sales' CHECK (contract_type IN ('Sales', 'Commission')),
    organization_id UUID NOT NULL REFERENCES organizations(id),
    counterparty_id UUID NOT NULL REFERENCES counterparties(id),
    moment TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sum_minor BIGINT NOT NULL DEFAULT 0,
    sync_id UUID,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, sync_id)
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_contracts_tenant_cp
    ON contracts (tenant_id, counterparty_id);

CREATE TABLE IF NOT EXISTS projects (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    code TEXT,
    description TEXT,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_projects_tenant_name
    ON projects (tenant_id, name) WHERE NOT archived;

CREATE TABLE IF NOT EXISTS document_states (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    doc_type TEXT NOT NULL,
    name TEXT NOT NULL,
    color BIGINT NOT NULL DEFAULT 0,
    state_type TEXT NOT NULL DEFAULT 'Regular' CHECK (state_type IN ('Regular', 'Successful', 'Unsuccessful'))
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_document_states_tenant_type
    ON document_states (tenant_id, doc_type);

DO $$
DECLARE
    tbl TEXT;
    new_tables TEXT[] := ARRAY[
        'product_folders',
        'price_types',
        'counterparties',
        'organizations',
        'contracts',
        'projects',
        'document_states'
    ];
BEGIN
    FOREACH tbl IN ARRAY new_tables LOOP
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

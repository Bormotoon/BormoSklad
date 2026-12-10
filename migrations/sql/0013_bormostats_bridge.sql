-- BormoBridge v1: optional two-way integration with BormoStats

SET lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS bridge_connections (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    peer_product TEXT NOT NULL DEFAULT 'bormostats' CHECK (peer_product = 'bormostats'),
    peer_base_url TEXT NOT NULL,
    peer_organization_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PAUSED', 'DISCONNECTED')),
    local_token_jti TEXT NOT NULL,
    credentials_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    sync_options_json JSONB NOT NULL DEFAULT '{"sync_cogs": true, "sync_fbo_stocks": true, "sync_realization": true, "sync_opex_expenses": true, "sync_supply_planning": true, "sync_pim_catalog": true}'::jsonb,
    last_synced_at TIMESTAMPTZ,
    last_error TEXT,
    connected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    disconnected_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, peer_product)
);

CREATE TABLE IF NOT EXISTS bridge_sku_links (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    assortment_id UUID NOT NULL REFERENCES assortment(id) ON DELETE CASCADE,
    offer_id TEXT NOT NULL,
    marketplace TEXT NOT NULL CHECK (marketplace IN ('wb', 'ozon', 'ym', '*')),
    external_product_id TEXT,
    auto_linked BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, marketplace, offer_id)
);

ALTER TABLE warehouses ADD COLUMN IF NOT EXISTS is_fbo_mirror BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE payment_articles ADD COLUMN IF NOT EXISTS include_in_mp_pnl BOOLEAN NOT NULL DEFAULT TRUE;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_bridge_connections_tenant_status
    ON bridge_connections (tenant_id, status);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_bridge_sku_links_tenant_assortment
    ON bridge_sku_links (tenant_id, assortment_id);

ALTER TABLE bridge_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE bridge_connections FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_bridge_connections ON bridge_connections;
CREATE POLICY tenant_isolation_bridge_connections ON bridge_connections
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

ALTER TABLE bridge_sku_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE bridge_sku_links FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_bridge_sku_links ON bridge_sku_links;
CREATE POLICY tenant_isolation_bridge_sku_links ON bridge_sku_links
    FOR ALL TO bormosklad_app
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE bridge_connections, bridge_sku_links TO bormosklad_app;

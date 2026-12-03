-- Phase 2: Finance, Custom Attributes, RBAC/ABAC, Audit, Async Tasks,
-- Marketplace Channels, and Webhooks + DLQ.
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY.

SET lock_timeout = '3s';

-- ============================================================================
-- 1. FINANCE (P2-01)
-- ============================================================================
CREATE TABLE IF NOT EXISTS payment_articles (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('INCOME', 'EXPENSE', 'BOTH')),
    archived BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS finance_ledger (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    doc_type TEXT NOT NULL CHECK (doc_type IN ('paymentin', 'paymentout', 'cashin', 'cashout')),
    doc_number TEXT NOT NULL,
    moment TIMESTAMPTZ NOT NULL,
    applicable BOOLEAN NOT NULL DEFAULT TRUE,
    organization_id UUID NOT NULL,
    counterparty_id UUID,
    contract_id UUID,
    article_id UUID REFERENCES payment_articles(id),
    linked_doc_id UUID,
    amount_minor BIGINT NOT NULL CHECK (amount_minor >= 0),
    direction SMALLINT NOT NULL CHECK (direction IN (1, -1)),
    purpose TEXT,
    sync_id UUID,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, doc_type, sync_id)
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fin_ledger_tenant_cp
    ON finance_ledger (tenant_id, counterparty_id, moment) WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS counterparty_balances (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    counterparty_id UUID NOT NULL,
    balance_minor BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, counterparty_id)
);

-- ============================================================================
-- 2. DUAL-REPRESENTATION CUSTOM ATTRIBUTES (P2-04)
-- ============================================================================
CREATE TABLE IF NOT EXISTS attribute_definitions (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    entity_type TEXT NOT NULL,
    name TEXT NOT NULL,
    attr_type TEXT NOT NULL CHECK (attr_type IN ('string', 'long', 'double', 'time', 'boolean', 'customentity')),
    custom_entity_type_id UUID,
    is_indexed BOOLEAN NOT NULL DEFAULT FALSE,
    required BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (tenant_id, entity_type, name)
);

CREATE TABLE IF NOT EXISTS custom_entities (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    entity_type_id UUID NOT NULL,
    name TEXT NOT NULL,
    code TEXT,
    external_code TEXT,
    archived BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_custom_entities_tenant_type
    ON custom_entities (tenant_id, entity_type_id);

-- ============================================================================
-- 3. RBAC/ABAC, AUDIT & ASYNC TASKS (P2-05)
-- ============================================================================
CREATE TABLE IF NOT EXISTS roles (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    can_view_cost BOOLEAN NOT NULL DEFAULT FALSE,
    permissions JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (tenant_id, name)
);

CREATE TABLE IF NOT EXISTS employees (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    email TEXT,
    login TEXT NOT NULL,
    role_id UUID REFERENCES roles(id),
    department_id UUID REFERENCES departments(id),
    allowed_warehouse_ids UUID[] NOT NULL DEFAULT '{}',
    can_view_cost BOOLEAN NOT NULL DEFAULT FALSE,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (tenant_id, login)
);

CREATE TABLE IF NOT EXISTS employee_permissions (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    employee_id UUID NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    resource TEXT NOT NULL,
    can_read BOOLEAN NOT NULL DEFAULT TRUE,
    can_write BOOLEAN NOT NULL DEFAULT FALSE,
    can_delete BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (tenant_id, employee_id, resource)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    actor_id UUID,
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    action TEXT NOT NULL,
    diff_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, created_at, id)
) PARTITION BY RANGE (created_at);

CREATE TABLE IF NOT EXISTS audit_events_default PARTITION OF audit_events DEFAULT;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_audit_tenant_entity
    ON audit_events_default (tenant_id, entity_type, entity_id, created_at DESC);

CREATE TABLE IF NOT EXISTS async_tasks (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    task_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'RUNNING', 'DONE', 'ERROR')),
    result_url TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- 4. MARKETPLACE CHANNELS & WEBHOOKS (P2-06, P2-08)
-- ============================================================================
CREATE TABLE IF NOT EXISTS marketplace_channels (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    provider TEXT NOT NULL CHECK (provider IN ('ozon', 'wildberries', 'yandex_market')),
    name TEXT NOT NULL,
    warehouse_id UUID NOT NULL REFERENCES warehouses(id),
    safety_buffer INT NOT NULL DEFAULT 0,
    credentials_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS webhooks (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    url TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('CREATE', 'UPDATE', 'DELETE')),
    entity_type TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    secret TEXT
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    webhook_id UUID NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    request_id UUID NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    payload JSONB NOT NULL,
    attempt INT NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'DELIVERED', 'FAILED', 'DLQ')),
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS webhook_dlq (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    delivery_id UUID NOT NULL REFERENCES webhook_deliveries(id) ON DELETE CASCADE,
    webhook_id UUID NOT NULL,
    request_id UUID NOT NULL,
    payload JSONB NOT NULL,
    last_error TEXT NOT NULL,
    failed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    replayed_at TIMESTAMPTZ
);

-- ============================================================================
-- 5. MANDATORY FORCE ROW LEVEL SECURITY
-- ============================================================================
DO $$
DECLARE
    tbl TEXT;
    phase2_tables TEXT[] := ARRAY[
        'payment_articles',
        'finance_ledger',
        'counterparty_balances',
        'attribute_definitions',
        'custom_entities',
        'roles',
        'employees',
        'employee_permissions',
        'audit_events',
        'async_tasks',
        'marketplace_channels',
        'webhooks',
        'webhook_deliveries',
        'webhook_dlq'
    ];
BEGIN
    FOREACH tbl IN ARRAY phase2_tables LOOP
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

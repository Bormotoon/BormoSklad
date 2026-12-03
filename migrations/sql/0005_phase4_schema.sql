-- Phase 4: Light Manufacturing (processing_plans, processing_stages, production_tasks)
-- and Automation Scenarios Engine.
-- Every tenant-scoped table has ENABLE + FORCE ROW LEVEL SECURITY.

SET lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS processing_plans (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    code TEXT,
    materials_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    products_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    processing_overhead_minor BIGINT NOT NULL DEFAULT 0,
    archived BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS processing_stages (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    plan_id UUID NOT NULL REFERENCES processing_plans(id) ON DELETE CASCADE,
    stage_order INT NOT NULL,
    name TEXT NOT NULL,
    labor_cost_minor BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS production_tasks (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    plan_id UUID NOT NULL REFERENCES processing_plans(id),
    warehouse_id UUID NOT NULL REFERENCES warehouses(id),
    target_wh_id UUID NOT NULL REFERENCES warehouses(id),
    organization_id UUID NOT NULL REFERENCES organizations(id),
    status TEXT NOT NULL DEFAULT 'PLANNED' CHECK (status IN ('PLANNED', 'IN_PROGRESS', 'DONE', 'CANCELLED')),
    volume NUMERIC(18,6) NOT NULL CHECK (volume > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS automation_scenarios (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    trigger_doc_type TEXT NOT NULL,
    trigger_event TEXT NOT NULL CHECK (trigger_event IN ('CREATE', 'POST', 'UNPOST')),
    condition_expr TEXT NOT NULL,
    action_type TEXT NOT NULL,
    action_params JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE
);

DO $$
DECLARE
    tbl TEXT;
    phase4_tables TEXT[] := ARRAY[
        'processing_plans',
        'processing_stages',
        'production_tasks',
        'automation_scenarios'
    ];
BEGIN
    FOREACH tbl IN ARRAY phase4_tables LOOP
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

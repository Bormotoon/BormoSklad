-- T2.3: Composite cross-tenant Foreign Keys (tenant_id, id) across core & domain tables.
-- Prevents Tenant A from referencing Tenant B's UUIDs even if UUIDs are leaked.

SET lock_timeout = '3s';

-- ============================================================================
-- 1. UNIQUE (tenant_id, id) indexes on all parent tables (CONCURRENTLY)
-- ============================================================================
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_warehouses_tenant_id
    ON warehouses (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_organizations_tenant_id
    ON organizations (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_counterparties_tenant_id
    ON counterparties (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_assortment_tenant_id
    ON assortment (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_departments_tenant_id
    ON departments (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_roles_tenant_id
    ON roles (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_contracts_tenant_id
    ON contracts (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_projects_tenant_id
    ON projects (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_document_states_tenant_id
    ON document_states (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_product_folders_tenant_id
    ON product_folders (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_documents_tenant_id
    ON documents (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_marketplace_channels_tenant_id
    ON marketplace_channels (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_processing_plans_tenant_id
    ON processing_plans (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_retail_stores_tenant_id
    ON retail_stores (tenant_id, id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_retail_shifts_tenant_id
    ON retail_shifts (tenant_id, id);

DO $$
DECLARE
    tbl TEXT;
    idx_name TEXT;
    con_name TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'warehouses', 'organizations', 'counterparties', 'assortment',
        'departments', 'roles', 'contracts', 'projects',
        'document_states', 'product_folders', 'documents',
        'marketplace_channels', 'processing_plans', 'retail_stores', 'retail_shifts'
    ] LOOP
        idx_name := 'uq_' || tbl || '_tenant_id';
        con_name := 'uq_' || tbl || '_tenant_id_key';
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = con_name
        ) THEN
            EXECUTE format(
                'ALTER TABLE %I ADD CONSTRAINT %I UNIQUE USING INDEX %I',
                tbl, con_name, idx_name
            );
        END IF;
    END LOOP;
END $$;

-- ============================================================================
-- 2. Composite (tenant_id, <fk_col>) REFERENCES <parent>(tenant_id, id)
--    Added as NOT VALID then VALIDATE CONSTRAINT for minimal lock duration.
-- ============================================================================
DO $$
DECLARE
    spec RECORD;
BEGIN
    FOR spec IN
        SELECT * FROM (VALUES
            -- documents
            ('documents', 'fk_ct_documents_organization', 'organization_id', 'organizations', ''),
            ('documents', 'fk_ct_documents_counterparty', 'counterparty_id', 'counterparties', ''),
            ('documents', 'fk_ct_documents_contract', 'contract_id', 'contracts', ''),
            ('documents', 'fk_ct_documents_project', 'project_id', 'projects', ''),
            ('documents', 'fk_ct_documents_warehouse', 'warehouse_id', 'warehouses', ''),
            ('documents', 'fk_ct_documents_target_wh', 'target_wh_id', 'warehouses', ''),
            ('documents', 'fk_ct_documents_state', 'state_id', 'document_states', ''),
            ('documents', 'fk_ct_documents_department', 'department_id', 'departments', ''),
            -- document_lines
            ('document_lines', 'fk_ct_doc_lines_document', 'document_id', 'documents', 'ON DELETE CASCADE'),
            ('document_lines', 'fk_ct_doc_lines_assortment', 'assortment_id', 'assortment', ''),
            -- document_links
            ('document_links', 'fk_ct_doc_links_parent', 'parent_doc_id', 'documents', ''),
            ('document_links', 'fk_ct_doc_links_child', 'child_doc_id', 'documents', ''),
            -- bundle_components
            ('bundle_components', 'fk_ct_bundle_comp_bundle', 'bundle_id', 'assortment', 'ON DELETE CASCADE'),
            ('bundle_components', 'fk_ct_bundle_comp_component', 'component_id', 'assortment', ''),
            -- warehouse_slots
            ('warehouse_slots', 'fk_ct_wh_slots_warehouse', 'warehouse_id', 'warehouses', 'ON DELETE CASCADE'),
            -- stock_balances
            ('stock_balances', 'fk_ct_stock_bal_warehouse', 'warehouse_id', 'warehouses', ''),
            ('stock_balances', 'fk_ct_stock_bal_assortment', 'assortment_id', 'assortment', ''),
            -- stock_sync_state
            ('stock_sync_state', 'fk_ct_stock_sync_channel', 'channel_id', 'marketplace_channels', 'ON DELETE CASCADE'),
            ('stock_sync_state', 'fk_ct_stock_sync_warehouse', 'warehouse_id', 'warehouses', ''),
            ('stock_sync_state', 'fk_ct_stock_sync_assortment', 'assortment_id', 'assortment', ''),
            -- finance_ledger
            ('finance_ledger', 'fk_ct_fin_ledger_organization', 'organization_id', 'organizations', ''),
            ('finance_ledger', 'fk_ct_fin_ledger_counterparty', 'counterparty_id', 'counterparties', ''),
            ('finance_ledger', 'fk_ct_fin_ledger_contract', 'contract_id', 'contracts', ''),
            ('finance_ledger', 'fk_ct_fin_ledger_linked_doc', 'linked_doc_id', 'documents', ''),
            -- counterparty_balances
            ('counterparty_balances', 'fk_ct_cp_bal_counterparty', 'counterparty_id', 'counterparties', 'ON DELETE CASCADE'),
            -- employees
            ('employees', 'fk_ct_employees_role', 'role_id', 'roles', ''),
            ('employees', 'fk_ct_employees_department', 'department_id', 'departments', ''),
            -- production_tasks
            ('production_tasks', 'fk_ct_prod_tasks_plan', 'plan_id', 'processing_plans', ''),
            ('production_tasks', 'fk_ct_prod_tasks_warehouse', 'warehouse_id', 'warehouses', ''),
            ('production_tasks', 'fk_ct_prod_tasks_target_wh', 'target_wh_id', 'warehouses', ''),
            ('production_tasks', 'fk_ct_prod_tasks_organization', 'organization_id', 'organizations', ''),
            -- retail_stores
            ('retail_stores', 'fk_ct_retail_stores_warehouse', 'warehouse_id', 'warehouses', ''),
            ('retail_stores', 'fk_ct_retail_stores_organization', 'organization_id', 'organizations', ''),
            -- retail_shifts
            ('retail_shifts', 'fk_ct_retail_shifts_store', 'retail_store_id', 'retail_stores', ''),
            -- fiscal_receipts
            ('fiscal_receipts', 'fk_ct_fiscal_receipts_shift', 'retail_shift_id', 'retail_shifts', ''),
            ('fiscal_receipts', 'fk_ct_fiscal_receipts_document', 'document_id', 'documents', ''),
            -- fbs_shipments
            ('fbs_shipments', 'fk_ct_fbs_shipments_channel', 'channel_id', 'marketplace_channels', 'ON DELETE CASCADE'),
            -- reorder_rules
            ('reorder_rules', 'fk_ct_reorder_rules_warehouse', 'warehouse_id', 'warehouses', ''),
            ('reorder_rules', 'fk_ct_reorder_rules_assortment', 'assortment_id', 'assortment', ''),
            ('reorder_rules', 'fk_ct_reorder_rules_cp', 'preferred_counterparty_id', 'counterparties', ''),
            ('reorder_rules', 'fk_ct_reorder_rules_src_wh', 'source_warehouse_id', 'warehouses', ''),
            ('reorder_rules', 'fk_ct_reorder_rules_plan', 'plan_id', 'processing_plans', ''),
            -- bridge_sku_links
            ('bridge_sku_links', 'fk_ct_bridge_sku_assortment', 'assortment_id', 'assortment', 'ON DELETE CASCADE')
        ) AS t(tbl, con_name, fk_col, ref_tbl, on_del)
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = spec.con_name
        ) THEN
            EXECUTE format(
                'ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (tenant_id, %I) REFERENCES %I (tenant_id, id) %s NOT VALID',
                spec.tbl, spec.con_name, spec.fk_col, spec.ref_tbl, spec.on_del
            );
            EXECUTE format(
                'ALTER TABLE %I VALIDATE CONSTRAINT %I',
                spec.tbl, spec.con_name
            );
        END IF;
    END LOOP;
END $$;

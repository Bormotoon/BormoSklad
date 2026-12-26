-- T2.1: Safe SECURITY DEFINER partition automation + append-only privilege revokes.
-- T2.2 indexes will be added in the same migration file right after T2.1 verification.

SET lock_timeout = '3s';

-- ============================================================================
-- 1. SECURITY DEFINER function to create future monthly partitions safely
--    (draining any rows from *_default and immediately revoking direct access)
-- ============================================================================
CREATE OR REPLACE FUNCTION public.fn_ensure_future_partitions(
    p_months_ahead INT DEFAULT 3
)
RETURNS INT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_offset INT;
    v_base DATE;
    v_start TIMESTAMPTZ;
    v_end TIMESTAMPTZ;
    v_suffix TEXT;
    v_parent TEXT;
    v_part TEXT;
    v_default TEXT;
    v_col TEXT;
    v_has_rows BOOLEAN;
    v_created INT := 0;
BEGIN
    IF p_months_ahead < 0 OR p_months_ahead > 36 THEN
        RAISE EXCEPTION 'p_months_ahead must be between 0 and 36, got %', p_months_ahead;
    END IF;

    v_base := date_trunc('month', NOW() AT TIME ZONE 'UTC')::DATE;

    FOR v_offset IN 0..p_months_ahead LOOP
        v_start := ((v_base + (v_offset || ' months')::INTERVAL)::TIMESTAMP AT TIME ZONE 'UTC');
        v_end := v_start + INTERVAL '1 month';
        v_suffix := to_char(v_start AT TIME ZONE 'UTC', 'YYYY_MM');

        FOREACH v_parent IN ARRAY ARRAY['stock_ledger', 'audit_events'] LOOP
            v_part := v_parent || '_' || v_suffix;
            v_default := v_parent || '_default';
            v_col := CASE WHEN v_parent = 'audit_events' THEN 'created_at' ELSE 'moment' END;

            IF to_regclass('public.' || v_part) IS NULL THEN
                EXECUTE format(
                    'SELECT EXISTS (SELECT 1 FROM %I WHERE %I >= $1 AND %I < $2)',
                    v_default,
                    v_col,
                    v_col
                ) INTO v_has_rows USING v_start, v_end;

                IF v_has_rows THEN
                    EXECUTE format(
                        'CREATE TEMP TABLE _drain_%s (LIKE %I) ON COMMIT DROP',
                        v_parent,
                        v_default
                    );
                    EXECUTE format(
                        'WITH moved AS (DELETE FROM %I WHERE %I >= $1 AND %I < $2 RETURNING *) '
                        'INSERT INTO _drain_%s SELECT * FROM moved',
                        v_default,
                        v_col,
                        v_col,
                        v_parent
                    ) USING v_start, v_end;
                    EXECUTE format(
                        'CREATE TABLE IF NOT EXISTS %I PARTITION OF %I FOR VALUES FROM (%L) TO (%L)',
                        v_part,
                        v_parent,
                        v_start,
                        v_end
                    );
                    IF v_parent = 'stock_ledger' THEN
                        EXECUTE format(
                            'INSERT INTO %I OVERRIDING SYSTEM VALUE SELECT * FROM _drain_%s',
                            v_part,
                            v_parent
                        );
                    ELSE
                        EXECUTE format(
                            'INSERT INTO %I SELECT * FROM _drain_%s',
                            v_part,
                            v_parent
                        );
                    END IF;
                    EXECUTE format('DROP TABLE IF EXISTS _drain_%s', v_parent);
                ELSE
                    EXECUTE format(
                        'CREATE TABLE IF NOT EXISTS %I PARTITION OF %I FOR VALUES FROM (%L) TO (%L)',
                        v_part,
                        v_parent,
                        v_start,
                        v_end
                    );
                END IF;
                v_created := v_created + 1;
            END IF;

            -- Always ensure child partition has zero direct privileges for bormosklad_app
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bormosklad_app') THEN
                EXECUTE format('REVOKE ALL ON TABLE %I FROM bormosklad_app', v_part);
            END IF;
        END LOOP;
    END LOOP;

    RETURN v_created;
END;
$$;

REVOKE ALL ON FUNCTION public.fn_ensure_future_partitions(INT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.fn_ensure_future_partitions(INT) TO bormosklad_app;

-- ============================================================================
-- 2. Enforce append-only privileges on stock_ledger and audit_events
-- ============================================================================
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bormosklad_app') THEN
        REVOKE DELETE ON TABLE stock_ledger, audit_events FROM bormosklad_app;
        REVOKE UPDATE ON TABLE audit_events FROM bormosklad_app;
    END IF;
END $$;

-- ============================================================================
-- 3. T2.2: Missing performance & FK-support indexes
-- ============================================================================
-- PostgreSQL forbids CONCURRENTLY on partitioned parent tables:
-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_stock_ledger_tenant_document ON stock_ledger (tenant_id, document_id);

-- squawk-ignore require-concurrent-index-creation
CREATE INDEX IF NOT EXISTS idx_stock_ledger_tenant_linked_seq ON stock_ledger (tenant_id, linked_ledger_seq)
    WHERE linked_ledger_seq IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_doc_links_tenant_child
    ON document_links (tenant_id, child_doc_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_doc_commit_rel_tenant_order
    ON document_commitment_releases (tenant_id, order_doc_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_assortment_barcodes_gin
    ON assortment USING gin (barcodes jsonb_path_ops);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_documents_tenant_id_active
    ON documents (tenant_id, id DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_documents_tenant_warehouse
    ON documents (tenant_id, warehouse_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_documents_tenant_counterparty
    ON documents (tenant_id, counterparty_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_documents_tenant_department
    ON documents (tenant_id, department_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fifo_open_layers_fefo
    ON fifo_cost_layers (tenant_id, warehouse_id, assortment_id, expiry_date ASC NULLS LAST, receipt_moment, source_ledger_seq)
    WHERE remaining_qty > 0;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_finance_ledger_tenant_moment_active
    ON finance_ledger (tenant_id, moment)
    WHERE is_active = TRUE;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_webhook_deliveries_tenant_status_created
    ON webhook_deliveries (tenant_id, status, created_at);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_webhook_dlq_tenant_failed_at
    ON webhook_dlq (tenant_id, failed_at DESC);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_monthly_checkpoints_clean_lookup
    ON monthly_cost_checkpoints (tenant_id, warehouse_id, assortment_id, cutoff_moment DESC)
    WHERE is_dirty = FALSE;

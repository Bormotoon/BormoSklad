-- T3.4: Distributed rate limiter UNLOGGED table.
-- Phase 4 (T4.1, T4.2, T4.4, T4.5) columns will be added right after T3.4 verification.

SET lock_timeout = '3s';

CREATE UNLOGGED TABLE IF NOT EXISTS rate_limit_buckets (
    bucket_key TEXT PRIMARY KEY,
    window_start_ms BIGINT NOT NULL,
    req_count INT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_rate_limit_buckets_expires_at
    ON rate_limit_buckets (expires_at);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bormosklad_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE rate_limit_buckets TO bormosklad_app;
    END IF;
END $$;

-- ============================================================================
-- T4.1: Exact remaining_cost_minor and initial_cost_minor on fifo_cost_layers
-- ============================================================================
ALTER TABLE fifo_cost_layers
    ADD COLUMN IF NOT EXISTS initial_cost_minor BIGINT,
    ADD COLUMN IF NOT EXISTS remaining_cost_minor BIGINT;

UPDATE fifo_cost_layers
SET initial_cost_minor = COALESCE(initial_cost_minor, TRUNC(initial_qty * unit_cost_minor)::BIGINT),
    remaining_cost_minor = COALESCE(remaining_cost_minor, TRUNC(remaining_qty * unit_cost_minor)::BIGINT)
WHERE initial_cost_minor IS NULL OR remaining_cost_minor IS NULL;

ALTER TABLE fifo_cost_layers
    ALTER COLUMN initial_cost_minor SET DEFAULT 0,
    ALTER COLUMN initial_cost_minor SET NOT NULL,
    ALTER COLUMN remaining_cost_minor SET DEFAULT 0,
    ALTER COLUMN remaining_cost_minor SET NOT NULL;

-- ============================================================================
-- T4.2: move cascade recalc_version & checkpoint last_outward_unit_cost_minor
-- ============================================================================
ALTER TABLE stock_balances
    ADD COLUMN IF NOT EXISTS recalc_version BIGINT NOT NULL DEFAULT 0;

ALTER TABLE monthly_cost_checkpoints
    ADD COLUMN IF NOT EXISTS last_outward_unit_cost_minor BIGINT NOT NULL DEFAULT 0;

-- ============================================================================
-- T4.5: Webhook IN_PROGRESS lease reaper & marketplace sync backoff counter
-- ============================================================================
ALTER TABLE webhook_deliveries
    ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ;

ALTER TABLE stock_sync_state
    ADD COLUMN IF NOT EXISTS consecutive_failures INT NOT NULL DEFAULT 0;

-- Audit Round 4 Phase 2 Schema Additions:
-- 1. stock_ledger.has_negative_cost (BOOL_OR consistency across bundle/split lines)
-- 2. stock_ledger.inward_total_cost_minor (exact conservation without // truncation loss)
-- 3. warehouses.description (sync with pgroll/0001_warehouse_description.json)

SET lock_timeout = '3s';

ALTER TABLE stock_ledger
    ADD COLUMN IF NOT EXISTS has_negative_cost BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE stock_ledger
    ADD COLUMN IF NOT EXISTS inward_total_cost_minor BIGINT;

ALTER TABLE warehouses
    ADD COLUMN IF NOT EXISTS description TEXT;

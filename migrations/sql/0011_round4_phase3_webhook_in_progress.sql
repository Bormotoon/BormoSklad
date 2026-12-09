-- Allow IN_PROGRESS claim state in webhook_deliveries.status
SET lock_timeout = '3s';
SET statement_timeout = '10s';

ALTER TABLE webhook_deliveries
    DROP CONSTRAINT IF EXISTS webhook_deliveries_status_check;

ALTER TABLE webhook_deliveries
    ADD CONSTRAINT webhook_deliveries_status_check
    CHECK (status IN ('PENDING', 'IN_PROGRESS', 'DELIVERED', 'FAILED', 'DLQ')) NOT VALID;

ALTER TABLE webhook_deliveries
    VALIDATE CONSTRAINT webhook_deliveries_status_check;

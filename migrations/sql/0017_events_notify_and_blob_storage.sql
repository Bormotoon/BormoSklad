-- T6.2: PostgreSQL LISTEN/NOTIFY trigger on async_tasks (no secrets/PII in payload).
-- T6.3: Binary BYTEA and external storage_key columns on entity_files.

SET lock_timeout = '3s';

-- ============================================================================
-- T6.2: async_tasks -> pg_notify('bormosklad_events', json)
-- ============================================================================
CREATE OR REPLACE FUNCTION public.fn_notify_async_task_event()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM pg_notify(
        'bormosklad_events',
        json_build_object(
            'tenant_id', NEW.tenant_id::text,
            'event_type', 'async_task',
            'entity_id', NEW.id::text,
            'status', NEW.status
        )::text
    );
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_async_tasks_notify ON async_tasks;
CREATE TRIGGER trg_async_tasks_notify
    AFTER INSERT OR UPDATE OF status ON async_tasks
    FOR EACH ROW
    EXECUTE FUNCTION public.fn_notify_async_task_event();

-- ============================================================================
-- T6.3: entity_files binary storage columns (backward-compatible with content_b64)
-- ============================================================================
ALTER TABLE entity_files
    ADD COLUMN IF NOT EXISTS content_bytes BYTEA,
    ADD COLUMN IF NOT EXISTS storage_key TEXT;

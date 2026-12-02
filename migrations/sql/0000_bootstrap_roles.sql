-- Bootstrap non-superuser, non-owner application role for FORCE ROW LEVEL SECURITY.
-- Executed once on fresh PostgreSQL 18 initialization.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bormosklad_app') THEN
        CREATE ROLE bormosklad_app LOGIN PASSWORD '' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE bormosklad TO bormosklad_app;
GRANT USAGE ON SCHEMA public TO bormosklad_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bormosklad_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO bormosklad_app;

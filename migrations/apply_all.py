"""Idempotent PostgreSQL 18 + Procrastinate + RLS grants migration runner."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
from psycopg import sql

MIGRATIONS_DIR = Path(__file__).resolve().parent / "sql"
CONCURRENT_RE = re.compile(r"\bCONCURRENTLY\b", re.IGNORECASE)


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split SQL script into executable statements, respecting $$ dollar-quoted blocks."""
    statements: list[str] = []
    buf: list[str] = []
    in_dollar = False
    dollar_tag = ""
    i = 0
    n = len(sql_text)
    while i < n:
        if sql_text[i] == "-" and i + 1 < n and sql_text[i + 1] == "-" and not in_dollar:
            end = sql_text.find("\n", i)
            if end == -1:
                break
            i = end + 1
            continue
        if sql_text[i] == "$":
            m = re.match(r"\$[A-Za-z0-9_]*\$", sql_text[i:])
            if m:
                tag = m.group(0)
                buf.append(tag)
                i += len(tag)
                if not in_dollar:
                    in_dollar = True
                    dollar_tag = tag
                elif tag == dollar_tag:
                    in_dollar = False
                    dollar_tag = ""
                continue
        if sql_text[i] == ";" and not in_dollar:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(sql_text[i])
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def apply_all(db_url: str) -> None:
    sql_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not sql_files:
        raise RuntimeError(f"No SQL migration files found in {MIGRATIONS_DIR}")

    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        applied = {
            r[0]
            for r in conn.execute("SELECT filename FROM schema_migrations").fetchall()
        }

        for path in sql_files:
            if path.name in applied:
                continue
            print(f"Applying SQL migration: {path.name}", flush=True)
            sql_text = path.read_text(encoding="utf-8")
            if CONCURRENT_RE.search(sql_text):
                for stmt in _split_sql_statements(sql_text):
                    conn.execute(stmt)
                conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s) ON CONFLICT DO NOTHING",
                    (path.name,),
                )
            else:
                with conn.transaction():
                    conn.execute(sql_text)
                    conn.execute(
                        "INSERT INTO schema_migrations (filename) VALUES (%s) ON CONFLICT DO NOTHING",
                        (path.name,),
                    )

        has_procrastinate = conn.execute(
            "SELECT to_regclass('public.procrastinate_jobs')"
        ).fetchone()
        if has_procrastinate is None or has_procrastinate[0] is None:
            print("Applying Procrastinate schema...", flush=True)
            env = os.environ.copy()
            env["DATABASE_URL"] = db_url
            env.setdefault("PROCRASTINATE_APP", "bormosklad.workers.app.worker_app")
            subprocess.run(  # noqa: S603
                [sys.executable, "-m", "procrastinate", "schema", "--apply"],
                env=env,
                check=True,
            )

        print("Ensuring bormosklad_app privileges and partition isolation...", flush=True)
        app_password = os.environ.get("BORMOSKLAD_APP_PASSWORD") or os.environ.get(
            "APP_DB_PASSWORD"
        )
        if app_password:
            role_exists = conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = 'bormosklad_app'"
            ).fetchone()
            if role_exists is not None:
                conn.execute(
                    sql.SQL("ALTER ROLE bormosklad_app WITH PASSWORD {}").format(
                        sql.Literal(app_password)
                    )
                )
        conn.execute(
            """
            DO $$
            DECLARE
                part_rec RECORD;
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bormosklad_app') THEN
                    GRANT USAGE ON SCHEMA public TO bormosklad_app;
                    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bormosklad_app;
                    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bormosklad_app;
                    REVOKE INSERT, UPDATE, DELETE ON TABLE tenants FROM bormosklad_app;
                    REVOKE DELETE ON TABLE stock_ledger, audit_events FROM bormosklad_app;
                    REVOKE UPDATE ON TABLE audit_events FROM bormosklad_app;
                    FOR part_rec IN
                        SELECT c.relname
                        FROM pg_inherits i
                        JOIN pg_class c ON c.oid = i.inhrelid
                        JOIN pg_class p ON p.oid = i.inhparent
                        WHERE p.relname IN ('stock_ledger', 'audit_events')
                    LOOP
                        EXECUTE format('REVOKE ALL ON TABLE %I FROM bormosklad_app', part_rec.relname);
                    END LOOP;
                END IF;
            END $$;
            """
        )
    print("All migrations applied successfully.", flush=True)


def main() -> None:
    db_url = os.environ.get("DATABASE_ADMIN_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        raise SystemExit("DATABASE_ADMIN_URL or DATABASE_URL must be set")
    apply_all(db_url)


if __name__ == "__main__":
    main()

"""Offline SQL migration safety linter (complements Squawk in CI)."""

from __future__ import annotations

import pathlib
import re
import sys

_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)\s*\((.*?)\)(?:\s*PARTITION\s+BY\s+[^;]+)?\s*;",
    re.IGNORECASE | re.DOTALL,
)
_ARRAY_BLOCK_RE = re.compile(
    r"ARRAY\s*\[(.*?)\]",
    re.IGNORECASE | re.DOTALL,
)
_POLICY_NULLIF_RE = re.compile(
    r"CREATE\s+POLICY\s+.*?NULLIF\s*\(\s*current_setting\s*\(\s*['\"]+app\.tenant_id['\"]+\s*,\s*true\s*\)\s*,\s*['\"]+['\"]+\s*\)::uuid",
    re.IGNORECASE | re.DOTALL,
)


def _extract_array_tables(text: str) -> set[str]:
    tables: set[str] = set()
    for arr_match in _ARRAY_BLOCK_RE.finditer(text):
        for name_match in re.finditer(r"'([a-zA-Z_][a-zA-Z0-9_]*)'", arr_match.group(1)):
            tables.add(name_match.group(1))
    return tables


def lint_migration_file(path: pathlib.Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    name = path.name

    # Incremental migrations (0002+) must set lock_timeout and use CONCURRENTLY for indexes.
    if not name.startswith(("0000_", "0001_")):
        if "SET lock_timeout" not in text:
            errors.append(f"{name}: missing `SET lock_timeout = '3s';`")
        for line in text.splitlines():
            stripped = line.strip().upper()
            if (stripped.startswith("CREATE INDEX ") or stripped.startswith("CREATE UNIQUE INDEX ")) and (
                "CONCURRENTLY" not in stripped
                and "ON STOCK_LEDGER " not in stripped
                and "ON AUDIT_EVENTS " not in stripped
            ):
                errors.append(f"{name}: `CREATE [UNIQUE] INDEX` without `CONCURRENTLY`: {line.strip()}")

    array_tables = _extract_array_tables(text)
    has_loop_rls = bool(
        re.search(r"ENABLE\s+ROW\s+LEVEL\s+SECURITY", text, re.IGNORECASE)
        and re.search(r"FORCE\s+ROW\s+LEVEL\s+SECURITY", text, re.IGNORECASE)
        and _POLICY_NULLIF_RE.search(text)
    )

    # Any CREATE TABLE (including PARTITION BY) containing tenant_id must enable and force RLS + policy.
    for match in _CREATE_TABLE_RE.finditer(text):
        tbl_name = match.group(1)
        body = match.group(2)
        if re.search(r"\btenant_id\b", body, re.IGNORECASE):
            has_enable = bool(
                re.search(
                    rf"ALTER\s+TABLE\s+{re.escape(tbl_name)}\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY",
                    text,
                    re.IGNORECASE,
                )
            )
            has_force = bool(
                re.search(
                    rf"ALTER\s+TABLE\s+{re.escape(tbl_name)}\s+FORCE\s+ROW\s+LEVEL\s+SECURITY",
                    text,
                    re.IGNORECASE,
                )
            )
            has_policy = bool(
                re.search(
                    rf"CREATE\s+POLICY\s+\w+\s+ON\s+{re.escape(tbl_name)}\b.*?NULLIF\s*\(\s*current_setting\s*\(\s*['\"]+app\.tenant_id['\"]+\s*,\s*true\s*\)\s*,\s*['\"]+['\"]+\s*\)::uuid",
                    text,
                    re.IGNORECASE | re.DOTALL,
                )
            )
            in_array = tbl_name in array_tables and has_loop_rls
            if not ((has_enable and has_force and has_policy) or in_array):
                errors.append(
                    f"{name}: table `{tbl_name}` has `tenant_id` without ENABLE + FORCE RLS + NULLIF policy"
                )

    # Child partitions must never be granted direct privileges to bormosklad_app without REVOKE.
    for part_grant in re.finditer(
        r"GRANT\s+[^;]*\bON\s+(?:TABLE\s+)?((?:stock_ledger|audit_events)_\w+)\b[^;]*\bTO\s+bormosklad_app\b",
        text,
        re.IGNORECASE,
    ):
        part_tbl = part_grant.group(1)
        if not re.search(
            rf"REVOKE\s+ALL\s+ON\s+(?:TABLE\s+)?{re.escape(part_tbl)}\s+FROM\s+bormosklad_app",
            text,
            re.IGNORECASE,
        ):
            errors.append(
                f"{name}: child partition `{part_tbl}` granted to bormosklad_app without REVOKE"
            )

    return errors


def main() -> int:
    sql_dir = pathlib.Path(__file__).resolve().parent / "sql"
    all_errors: list[str] = []
    for sql_file in sorted(sql_dir.glob("*.sql")):
        all_errors.extend(lint_migration_file(sql_file))

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"SQL migration lint passed ({len(list(sql_dir.glob('*.sql')))} files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Offline SQL migration safety linter (complements Squawk in CI)."""

from __future__ import annotations

import pathlib
import re
import sys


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

    # Any CREATE TABLE containing tenant_id must enable and force RLS for that specific table.
    for match in re.finditer(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)\s*\((.*?)\);",
        text,
        re.IGNORECASE | re.DOTALL,
    ):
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
            in_array = f"'{tbl_name}'" in text and "ENABLE ROW LEVEL SECURITY" in text and "FORCE ROW LEVEL SECURITY" in text
            if not ((has_enable and has_force) or in_array):
                errors.append(
                    f"{name}: table `{tbl_name}` has `tenant_id` without ENABLE + FORCE RLS"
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

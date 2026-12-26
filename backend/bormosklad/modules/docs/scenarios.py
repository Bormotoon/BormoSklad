"""Safe automation scenarios engine triggered on document lifecycle events."""

from __future__ import annotations

import operator
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import tenant_tx
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}


class ScenarioCreate(BaseModel):
    name: str
    trigger_doc_type: str
    trigger_event: Literal["CREATE", "POST", "UNPOST"]
    condition_expr: str
    action_type: str
    action_params: dict[str, Any] = Field(default_factory=dict)


class ScenarioRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    trigger_doc_type: str
    trigger_event: str
    condition_expr: str
    action_type: str
    action_params: dict[str, Any]
    enabled: bool


def _find_leftmost_operator(expr: str) -> tuple[int, str] | None:
    best_pos: int | None = None
    best_sym: str | None = None
    in_quote: str | None = None
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            i += 1
            continue
        for sym in ("==", "!=", ">=", "<=", ">", "<"):
            if expr.startswith(sym, i):
                best_pos = i
                best_sym = sym
                break
        if best_pos is not None:
            break
        i += 1
    return (best_pos, best_sym) if best_pos is not None and best_sym is not None else None


def _eval_atomic_condition(expr: str, context: dict[str, Any]) -> bool:
    expr = expr.strip()
    if not expr or expr.lower() == "true":
        return True
    found = _find_leftmost_operator(expr)
    if found is None:
        return False
    pos, sym = found
    fn = _OPS[sym]
    key = expr[:pos].strip()
    raw_expected = expr[pos + len(sym) :].strip().strip("'\"")
    actual = context.get(key)
    if actual is None:
        return False
    if isinstance(actual, bool):
        return bool(fn(actual, raw_expected.lower() == "true"))
    if isinstance(actual, int | Decimal):
        try:
            return bool(fn(Decimal(str(actual)), Decimal(raw_expected)))
        except InvalidOperation:
            return False
    return bool(fn(str(actual), raw_expected))


def _split_logical_outside_quotes(expr: str, keyword: str) -> list[str]:
    """Split `expr` on whitespace-delimited `keyword` (AND/OR) ignoring quoted strings."""
    parts: list[str] = []
    kw = keyword.upper()
    kw_len = len(kw)
    n = len(expr)
    start = 0
    i = 0
    in_quote: str | None = None
    while i < n:
        ch = expr[i]
        if in_quote is not None:
            if ch == in_quote and (i == 0 or expr[i - 1] != "\\"):
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            i += 1
            continue
        if (
            i + kw_len < n
            and expr[i : i + kw_len].upper() == kw
            and (i > 0 and expr[i - 1].isspace())
            and expr[i + kw_len].isspace()
        ):
            chunk = expr[start:i].strip()
            if chunk:
                parts.append(chunk)
            i += kw_len
            while i < n and expr[i].isspace():
                i += 1
            start = i
            continue
        i += 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def evaluate_safe_condition(expr: str, context: dict[str, Any]) -> bool:
    """Evaluate a safe `field op value` expression with `AND`/`OR` without `eval()`."""
    expr = expr.strip()
    if not expr or expr.lower() == "true":
        return True
    or_parts = _split_logical_outside_quotes(expr, "OR")
    for or_part in or_parts:
        and_parts = _split_logical_outside_quotes(or_part, "AND")
        if and_parts and all(_eval_atomic_condition(ap, context) for ap in and_parts):
            return True
    return False


async def create_scenario(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: ScenarioCreate,
) -> ScenarioRead:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO automation_scenarios (
                id, tenant_id, name, trigger_doc_type, trigger_event,
                condition_expr, action_type, action_params, enabled
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
            RETURNING *
            """,
            (
                uuid7(),
                tenant_id,
                payload.name,
                payload.trigger_doc_type,
                payload.trigger_event,
                payload.condition_expr,
                payload.action_type,
                Jsonb(payload.action_params),
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return ScenarioRead.model_validate(row)


async def run_matching_scenarios(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    doc_type: str,
    event: str,
    context: dict[str, Any],
) -> list[str]:
    """Evaluate matching enabled scenarios and return triggered action names."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT name, condition_expr, action_type, action_params
            FROM automation_scenarios
            WHERE tenant_id = %s
              AND trigger_doc_type = %s
              AND trigger_event = %s
              AND enabled = TRUE
            """,
            (tenant_id, doc_type, event),
        )
        rows = await cur.fetchall()

    triggered: list[str] = []
    for r in rows:
        if evaluate_safe_condition(str(r["condition_expr"]), context):
            action_type = str(r["action_type"])
            name = str(r["name"])
            action_params: dict[str, Any] = dict(r.get("action_params") or {})
            if action_type == "LOG_AUDIT":
                raw_doc_id = context.get("doc_id")
                entity_id = (
                    raw_doc_id
                    if isinstance(raw_doc_id, UUID)
                    else UUID(str(raw_doc_id))
                    if raw_doc_id
                    else uuid7()
                )
                await conn.execute(
                    """
                    INSERT INTO audit_events (
                        id, tenant_id, actor_id, entity_type, entity_id, action, diff_json
                    ) VALUES (%s, %s, NULL, %s, %s, %s, %s)
                    """,
                    (
                        uuid7(),
                        tenant_id,
                        doc_type,
                        entity_id,
                        f"scenario:{name}",
                        Jsonb(action_params),
                    ),
                )
            elif action_type == "ENQUEUE_WEBHOOK":
                raw_doc_id = context.get("doc_id")
                entity_id = (
                    raw_doc_id
                    if isinstance(raw_doc_id, UUID)
                    else UUID(str(raw_doc_id))
                    if raw_doc_id
                    else uuid7()
                )
                await enqueue_task(
                    conn,
                    queue_name="webhooks",
                    task_name="integrations.dispatch_scenario_webhook",
                    args={
                        "tenant_id": str(tenant_id),
                        "entity_type": doc_type,
                        "entity_id": str(entity_id),
                        "action": "UPDATE" if event in ("POST", "UNPOST") else "CREATE",
                        "payload": {
                            "scenario": name,
                            "event": event,
                            "doc_id": str(entity_id),
                            "params": action_params,
                        },
                    },
                )
            triggered.append(f"{name}:{action_type}")
    return triggered

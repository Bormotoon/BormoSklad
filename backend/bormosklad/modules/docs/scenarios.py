"""Safe automation scenarios engine triggered on document lifecycle events."""

from __future__ import annotations

import operator
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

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
    trigger_event: str
    condition_expr: str
    action_type: str
    action_params: dict[str, Any] = {}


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


def _eval_atomic_condition(expr: str, context: dict[str, Any]) -> bool:
    expr = expr.strip()
    if not expr or expr.lower() == "true":
        return True
    for sym, fn in sorted(_OPS.items(), key=lambda x: -len(x[0])):
        if sym in expr:
            left, right = expr.split(sym, 1)
            key = left.strip()
            raw_expected = right.strip().strip("'\"")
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
    return False


def evaluate_safe_condition(expr: str, context: dict[str, Any]) -> bool:
    """Evaluate a safe `field op value` expression with `AND`/`OR` without `eval()`."""
    expr = expr.strip()
    if not expr or expr.lower() == "true":
        return True
    or_parts = [p for p in expr.replace(" or ", " OR ").split(" OR ") if p.strip()]
    for or_part in or_parts:
        and_parts = [p for p in or_part.replace(" and ", " AND ").split(" AND ") if p.strip()]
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
            SELECT name, condition_expr, action_type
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
                        id, tenant_id, actor_id, entity_type, entity_id, action
                    ) VALUES (%s, %s, NULL, %s, %s, %s)
                    """,
                    (uuid7(), tenant_id, doc_type, entity_id, f"scenario:{name}"),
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
                        "action": "UPDATE" if event == "POST" else "CREATE",
                        "payload": {"scenario": name, "event": event, "doc_id": str(entity_id)},
                    },
                )
            triggered.append(f"{name}:{action_type}")
    return triggered

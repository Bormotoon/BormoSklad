"""Safe automation scenarios engine triggered on document lifecycle events."""

from __future__ import annotations

import operator
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID  # noqa: TC003

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from bormosklad.core.db import tenant_tx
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


def evaluate_safe_condition(expr: str, context: dict[str, Any]) -> bool:
    """Evaluate a safe `field op value` expression without `eval()`."""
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
                return bool(fn(Decimal(str(actual)), Decimal(raw_expected)))
            return bool(fn(str(actual), raw_expected))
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
            triggered.append(f"{r['name']}:{r['action_type']}")
    return triggered

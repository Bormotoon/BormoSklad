"""RBAC/ABAC roles, employees, audit events, async tasks, and closed periods."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID  # noqa: TC003

import sqlalchemy as sa
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects import postgresql

from bormosklad.core.db import execute_sa, fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.errors import AuthenticationError, ClosedPeriodError, PermissionDeniedError
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

metadata = sa.MetaData()

roles_table = sa.Table(
    "roles",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("can_view_cost", sa.Boolean, nullable=False),
    sa.Column("permissions", postgresql.JSONB, nullable=False),
)

employees_table = sa.Table(
    "employees",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("email", sa.Text, nullable=True),
    sa.Column("login", sa.Text, nullable=False),
    sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("allowed_warehouse_ids", sa.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False),
    sa.Column("can_view_cost", sa.Boolean, nullable=False),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("password_hash", sa.Text, nullable=True),
)

audit_events_table = sa.Table(
    "audit_events",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("entity_type", sa.Text, nullable=False),
    sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("diff_json", postgresql.JSONB, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), primary_key=True),
)

async_tasks_table = sa.Table(
    "async_tasks",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("task_type", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("result_url", sa.Text, nullable=True),
    sa.Column("error_message", sa.Text, nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    can_view_cost: bool = False
    permissions: dict[str, Any] = Field(default_factory=dict)


class RoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    can_view_cost: bool
    permissions: dict[str, Any]


class EmployeeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    email: str | None = None
    login: str = Field(min_length=1, max_length=128)
    role_id: UUID | None = None
    department_id: UUID | None = None
    allowed_warehouse_ids: list[UUID] = Field(default_factory=list)
    can_view_cost: bool = False
    password: str | None = Field(default=None, min_length=1)


class EmployeeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    email: str | None
    login: str
    role_id: UUID | None
    department_id: UUID | None
    allowed_warehouse_ids: list[UUID]
    can_view_cost: bool
    archived: bool


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    actor_id: UUID | None
    entity_type: str
    entity_id: UUID
    action: str
    diff_json: dict[str, Any]
    created_at: datetime


class AsyncTaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    task_type: str
    status: str
    result_url: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


async def list_roles(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[RoleRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(roles_table)
            .where(roles_table.c.tenant_id == tenant_id)
            .order_by(roles_table.c.name.asc())
        )
        rows = await fetch_all_sa(conn, stmt)
        return [RoleRead.model_validate(r) for r in rows]


async def list_employees(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[EmployeeRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(employees_table)
            .where(
                employees_table.c.tenant_id == tenant_id,
                employees_table.c.archived.is_(False),
            )
            .order_by(employees_table.c.name.asc())
        )
        rows = await fetch_all_sa(conn, stmt)
        return [EmployeeRead.model_validate(r) for r in rows]


async def create_role(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: RoleCreate,
) -> RoleRead:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(roles_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                name=payload.name,
                can_view_cost=payload.can_view_cost,
                permissions=Jsonb(payload.permissions),
            )
            .returning(*roles_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return RoleRead.model_validate(row)


def hash_password(password: str) -> str:
    """Hash a plaintext password using scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_password(password: str, password_hash: str | None) -> bool:
    """Verify a plaintext password against a stored scrypt hash."""
    if not password_hash:
        return False
    parts = password_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
    except ValueError:
        return False
    actual = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=len(expected),
    )
    return hmac.compare_digest(actual, expected)


_DUMMY_PASSWORD_HASH = hash_password("bormosklad-timing-oracle-dummy-password")


def _extract_role_scopes(permissions: dict[str, Any]) -> tuple[str, ...]:
    if not permissions:
        return ()
    raw_scopes = permissions.get("scopes")
    if isinstance(raw_scopes, list):
        return tuple(str(s) for s in cast("list[Any]", raw_scopes))
    scopes: list[str] = []
    for resource, actions in permissions.items():
        if isinstance(actions, list):
            scopes.extend(f"{resource}:{act}" for act in cast("list[Any]", actions))
        elif isinstance(actions, dict):
            for act, allowed in cast("dict[str, Any]", actions).items():
                if allowed:
                    scopes.append(f"{resource}:{act}")
    return tuple(scopes)


async def create_employee(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: EmployeeCreate,
) -> EmployeeRead:
    pw_hash = (
        await asyncio.to_thread(hash_password, payload.password)
        if payload.password is not None
        else None
    )
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(employees_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                name=payload.name,
                email=payload.email,
                login=payload.login,
                role_id=payload.role_id,
                department_id=payload.department_id,
                allowed_warehouse_ids=payload.allowed_warehouse_ids,
                can_view_cost=payload.can_view_cost,
                archived=False,
                password_hash=pw_hash,
            )
            .returning(*employees_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return EmployeeRead.model_validate(row)


async def authenticate_employee_by_login(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    login: str,
    password: str,
) -> tuple[EmployeeRead, bool, tuple[str, ...]]:
    """Authenticate an active employee by login + password and resolve effective rights."""
    stmt = sa.select(employees_table).where(
        employees_table.c.tenant_id == tenant_id,
        employees_table.c.login == login,
        employees_table.c.archived.is_(False),
    )
    row = await fetch_one_sa(conn, stmt)
    if row is None:
        await asyncio.to_thread(verify_password, password, _DUMMY_PASSWORD_HASH)
        raise AuthenticationError("Invalid login or password")
    pw_ok = await asyncio.to_thread(verify_password, password, row.get("password_hash"))
    if not pw_ok:
        raise AuthenticationError("Invalid login or password")

    emp = EmployeeRead.model_validate(row)
    effective_can_view_cost = emp.can_view_cost
    scopes: tuple[str, ...] = ()

    if emp.role_id is not None:
        role_stmt = sa.select(roles_table).where(
            roles_table.c.tenant_id == tenant_id,
            roles_table.c.id == emp.role_id,
        )
        role_row = await fetch_one_sa(conn, role_stmt)
        if role_row is not None:
            effective_can_view_cost = effective_can_view_cost or bool(
                role_row.get("can_view_cost", False)
            )
            perms = role_row.get("permissions")
            if isinstance(perms, dict):
                scopes = _extract_role_scopes(cast("dict[str, Any]", perms))

    return emp, effective_can_view_cost, scopes


async def check_employee_abac(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    employee_id: UUID,
    warehouse_id: UUID | None = None,
    entity_department_id: UUID | None = None,
    shared: bool = True,
) -> EmployeeRead:
    stmt = sa.select(employees_table).where(
        employees_table.c.tenant_id == tenant_id,
        employees_table.c.id == employee_id,
        employees_table.c.archived.is_(False),
    )
    row = await fetch_one_sa(conn, stmt)
    if row is None:
        raise PermissionDeniedError("Employee not found")
    emp = EmployeeRead.model_validate(row)

    if (
        warehouse_id is not None
        and emp.allowed_warehouse_ids
        and warehouse_id not in emp.allowed_warehouse_ids
    ):
        raise PermissionDeniedError(
            f"Employee {emp.login} has no access to warehouse {warehouse_id}"
        )

    if (
        not shared
        and entity_department_id is not None
        and emp.department_id != entity_department_id
    ):
        raise PermissionDeniedError(
            f"Employee {emp.login} cannot access non-shared entity in another department"
        )
    return emp


async def set_closed_period(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    doc_type: str,
    closed_until: datetime,
) -> None:
    """Set `tenants.closed_periods[doc_type]` (or `'*'` for all doc types)."""
    eff_closed = closed_until.replace(tzinfo=UTC) if closed_until.tzinfo is None else closed_until
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "SELECT fn_set_tenant_closed_period(%s, %s, %s)",
            (tenant_id, doc_type, eff_closed.astimezone(UTC).isoformat()),
        )


async def enforce_closed_period(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc_type: str,
    moment: datetime,
) -> None:
    """Raise `ClosedPeriodError` if `moment` falls within a closed period."""
    cur = await conn.execute(
        "SELECT closed_periods FROM tenants WHERE id = %s",
        (tenant_id,),
    )
    row = await cur.fetchone()
    if row is None or not row[0]:
        return
    periods: dict[str, str] = row[0]
    candidates: list[datetime] = []
    if periods.get(doc_type):
        candidates.append(datetime.fromisoformat(periods[doc_type]).astimezone(UTC))
    if periods.get("*"):
        candidates.append(datetime.fromisoformat(periods["*"]).astimezone(UTC))
    if candidates:
        cutoff = max(candidates)
        if moment.astimezone(UTC) <= cutoff:
            raise ClosedPeriodError(
                f"Document {doc_type} at {moment.isoformat()} is in closed period "
                f"(<= {cutoff.isoformat()})"
            )


async def record_audit_event(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    actor_id: UUID | None,
    entity_type: str,
    entity_id: UUID,
    action: str,
    diff_json: dict[str, Any] | None = None,
) -> None:
    stmt = sa.insert(audit_events_table).values(
        id=uuid7(),
        tenant_id=tenant_id,
        actor_id=actor_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        diff_json=Jsonb(diff_json or {}),
        created_at=datetime.now(UTC),
    )
    await execute_sa(conn, stmt)


async def list_audit_events(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    entity_type: str | None = None,
    actor_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[AuditEventRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(audit_events_table).where(audit_events_table.c.tenant_id == tenant_id)
        if entity_type is not None:
            stmt = stmt.where(audit_events_table.c.entity_type == entity_type)
        if actor_id is not None:
            stmt = stmt.where(audit_events_table.c.actor_id == actor_id)
        stmt = stmt.order_by(audit_events_table.c.created_at.desc()).limit(limit).offset(offset)
        return [AuditEventRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def count_audit_events(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    entity_type: str | None = None,
    actor_id: UUID | None = None,
) -> int:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(sa.func.count().label("cnt"))
            .select_from(audit_events_table)
            .where(audit_events_table.c.tenant_id == tenant_id)
        )
        if entity_type is not None:
            stmt = stmt.where(audit_events_table.c.entity_type == entity_type)
        if actor_id is not None:
            stmt = stmt.where(audit_events_table.c.actor_id == actor_id)
        row = await fetch_one_sa(conn, stmt)
        return int(row["cnt"]) if row else 0


async def create_async_task(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    task_type: str,
    *,
    status: str = "DONE",
    result_url: str | None = None,
) -> AsyncTaskRead:
    now = datetime.now(UTC)
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(async_tasks_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                task_type=task_type,
                status=status,
                result_url=result_url,
                error_message=None,
                created_at=now,
                updated_at=now,
            )
            .returning(*async_tasks_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return AsyncTaskRead.model_validate(row)


async def get_async_task(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    task_id: UUID,
) -> AsyncTaskRead | None:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT * FROM async_tasks WHERE tenant_id = %s AND id = %s",
            (tenant_id, task_id),
        )
        row = await cur.fetchone()
    return AsyncTaskRead.model_validate(row) if row is not None else None

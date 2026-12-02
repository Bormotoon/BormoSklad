"""SQLAlchemy Core table definitions for the IAM bounded context."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

tenants_table = sa.Table(
    "tenants",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("slug", sa.Text, nullable=False, unique=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("timezone", sa.Text, nullable=False),
    sa.Column("base_currency", sa.CHAR(3), nullable=False),
    sa.Column("costing_method", sa.Text, nullable=False),
    sa.Column("stock_policy", sa.Text, nullable=False),
    sa.Column("trash_enabled", sa.Boolean, nullable=False),
    sa.Column("closed_periods", postgresql.JSONB, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

departments_table = sa.Table(
    "departments",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("archived", sa.Boolean, nullable=False),
)

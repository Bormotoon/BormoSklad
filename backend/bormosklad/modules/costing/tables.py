"""SQLAlchemy Core table definitions for the costing bounded context."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

fifo_cost_layers_table = sa.Table(
    "fifo_cost_layers",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("lot_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("expiry_date", sa.Date, nullable=True),
    sa.Column("source_ledger_seq", sa.BigInteger, nullable=False),
    sa.Column("receipt_moment", sa.DateTime(timezone=True), nullable=False),
    sa.Column("initial_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("remaining_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("unit_cost_minor", sa.BigInteger, nullable=False),
    sa.Column("initial_cost_minor", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("remaining_cost_minor", sa.BigInteger, nullable=False, server_default="0"),
)

monthly_cost_checkpoints_table = sa.Table(
    "monthly_cost_checkpoints",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("checkpoint_month", sa.Date, primary_key=True),
    sa.Column("balance_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("balance_cost_minor", sa.BigInteger, nullable=False),
    sa.Column("open_layers_state", postgresql.JSONB, nullable=False),
    sa.Column("is_dirty", sa.Boolean, nullable=False),
    sa.Column("cutoff_moment", sa.DateTime(timezone=True), nullable=False),
    sa.Column("cutoff_seq_id", sa.BigInteger, nullable=False),
    sa.Column("last_outward_unit_cost_minor", sa.BigInteger, nullable=False, server_default="0"),
)

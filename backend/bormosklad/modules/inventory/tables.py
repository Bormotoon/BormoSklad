"""SQLAlchemy Core table definitions for the inventory bounded context."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

warehouse_slots_table = sa.Table(
    "warehouse_slots",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("zone_name", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("barcode", sa.Text, nullable=True),
    sa.Column("sort_order", sa.Integer, nullable=False),
)

stock_ledger_table = sa.Table(
    "stock_ledger",
    metadata,
    sa.Column("seq_id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("slot_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("lot_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("doc_line_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("doc_revision", sa.Integer, nullable=False),
    sa.Column("doc_type", sa.Text, nullable=False),
    sa.Column("moment", sa.DateTime(timezone=True), primary_key=True),
    sa.Column("direction", sa.SmallInteger, nullable=False),
    sa.Column("qty_delta", sa.Numeric(18, 6), nullable=False),
    sa.Column("inward_unit_cost_minor", sa.BigInteger, nullable=True),
    sa.Column("inward_total_cost_minor", sa.BigInteger, nullable=True),
    sa.Column("computed_cost_minor", sa.BigInteger, nullable=False),
    sa.Column("has_negative_cost", sa.Boolean, nullable=False, server_default=sa.text("false")),
    sa.Column("is_active", sa.Boolean, nullable=False),
    sa.Column("orig_doc_line_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("linked_ledger_seq", sa.BigInteger, nullable=True),
)

stock_balances_table = sa.Table(
    "stock_balances",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("stock_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("reserve_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("intransit_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column(
        "available_qty",
        sa.Numeric(18, 6),
        sa.Computed("stock_qty + intransit_qty - reserve_qty", persisted=True),
    ),
    sa.Column("total_cost_minor", sa.BigInteger, nullable=False),
    sa.Column("last_moment", sa.DateTime(timezone=True), nullable=True),
    sa.Column("recalc_from", sa.DateTime(timezone=True), nullable=True),
    sa.Column("recalc_version", sa.BigInteger, nullable=False, server_default="0"),
)

stock_lot_slot_balances_table = sa.Table(
    "stock_lot_slot_balances",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("lot_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("slot_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("stock_qty", sa.Numeric(18, 6), nullable=False),
)

reorder_rules_table = sa.Table(
    "reorder_rules",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("min_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("max_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("multiple_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("lead_time_days", sa.Integer, nullable=False),
    sa.Column("route", sa.Text, nullable=False),
    sa.Column("preferred_counterparty_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("source_warehouse_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("active", sa.Boolean, nullable=False),
)

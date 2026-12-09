"""SQLAlchemy Core table definitions for the docs bounded context."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

document_states_table = sa.Table(
    "document_states",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("doc_type", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("color", sa.BigInteger, nullable=False),
    sa.Column("state_type", sa.Text, nullable=False),
)

documents_table = sa.Table(
    "documents",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("doc_type", sa.Text, nullable=False),
    sa.Column("doc_number", sa.Text, nullable=False),
    sa.Column("moment", sa.DateTime(timezone=True), nullable=False),
    sa.Column("applicable", sa.Boolean, nullable=False),
    sa.Column("state_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("counterparty_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("target_wh_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("currency_code", sa.CHAR(3), nullable=False),
    sa.Column("currency_rate", sa.Numeric(18, 8), nullable=False),
    sa.Column("vat_enabled", sa.Boolean, nullable=False),
    sa.Column("vat_included", sa.Boolean, nullable=False),
    sa.Column("sum_minor", sa.BigInteger, nullable=False),
    sa.Column("overhead_minor", sa.BigInteger, nullable=False),
    sa.Column("overhead_dist", sa.Text, nullable=False),
    sa.Column("reserve_mode", sa.Text, nullable=False),
    sa.Column("sync_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("attributes_json", postgresql.JSONB, nullable=False),
    sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("shared", sa.Boolean, nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

document_lines_table = sa.Table(
    "document_lines",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("line_no", sa.Integer, nullable=False),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("lot_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("slot_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("target_slot_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("quantity", sa.Numeric(18, 6), nullable=False),
    sa.Column("reserve_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("intransit_qty", sa.Numeric(18, 6), nullable=False),
    sa.Column("price_minor", sa.BigInteger, nullable=False),
    sa.Column("discount_bps", sa.Integer, nullable=False),
    sa.Column("vat_rate", sa.SmallInteger, nullable=False),
    sa.Column("allocated_overhead_minor", sa.BigInteger, nullable=False),
    sa.Column("computed_cost_minor", sa.BigInteger, nullable=False),
    sa.Column("has_negative_cost", sa.Boolean, nullable=False),
    sa.Column("tracking_codes", postgresql.ARRAY(sa.Text), nullable=False),
)

document_links_table = sa.Table(
    "document_links",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("parent_doc_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("child_doc_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("link_type", sa.Text, primary_key=True),
)

document_commitment_releases_table = sa.Table(
    "document_commitment_releases",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("document_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("order_doc_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("warehouse_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("commitment_type", sa.Text, primary_key=True),
    sa.Column("released_qty", sa.Numeric(18, 6), nullable=False),
)

automation_scenarios_table = sa.Table(
    "automation_scenarios",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("trigger_doc_type", sa.Text, nullable=False),
    sa.Column("trigger_event", sa.Text, nullable=False),
    sa.Column("condition_expr", sa.Text, nullable=False),
    sa.Column("action_type", sa.Text, nullable=False),
    sa.Column("action_params", postgresql.JSONB, nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False),
)

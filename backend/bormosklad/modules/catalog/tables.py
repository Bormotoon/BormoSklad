"""SQLAlchemy Core table definitions for the catalog bounded context."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

warehouses_table = sa.Table(
    "warehouses",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("address_storage", sa.Boolean, nullable=False),
    sa.Column("archived", sa.Boolean, nullable=False),
)

assortment_table = sa.Table(
    "assortment",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("folder_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("article", sa.Text, nullable=True),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("sync_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("uom_code", sa.Text, nullable=False),
    sa.Column("weight_grams", sa.BigInteger, nullable=False),
    sa.Column("volume_ml", sa.BigInteger, nullable=False),
    sa.Column("buy_price_minor", sa.BigInteger, nullable=False),
    sa.Column("sale_prices", postgresql.JSONB, nullable=False),
    sa.Column("barcodes", postgresql.JSONB, nullable=False),
    sa.Column("tracking_type", sa.Text, nullable=False),
    sa.Column("lot_label", sa.Text, nullable=True),
    sa.Column("expiry_date", sa.Date, nullable=True),
    sa.Column("bundle_overhead_minor", sa.BigInteger, nullable=False),
    sa.Column("attributes_json", postgresql.JSONB, nullable=False),
    sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("shared", sa.Boolean, nullable=False),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bundle_components_table = sa.Table(
    "bundle_components",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("bundle_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("component_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("quantity", sa.Numeric(18, 6), nullable=False),
)

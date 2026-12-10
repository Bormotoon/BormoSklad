"""SQLAlchemy Core table definitions for BormoStats Bridge (BormoBridge v1)."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

bridge_connections_table = sa.Table(
    "bridge_connections",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("peer_product", sa.Text, nullable=False, server_default=sa.text("'bormostats'")),
    sa.Column("peer_base_url", sa.Text, nullable=False),
    sa.Column("peer_organization_id", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'ACTIVE'")),
    sa.Column("local_token_jti", sa.Text, nullable=False),
    sa.Column("credentials_json", postgresql.JSONB, nullable=False),
    sa.Column("sync_options_json", postgresql.JSONB, nullable=False),
    sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("last_error", sa.Text, nullable=True),
    sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("disconnected_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bridge_sku_links_table = sa.Table(
    "bridge_sku_links",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("assortment_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("offer_id", sa.Text, nullable=False),
    sa.Column("marketplace", sa.Text, nullable=False),
    sa.Column("external_product_id", sa.Text, nullable=True),
    sa.Column("auto_linked", sa.Boolean, nullable=False, server_default=sa.text("true")),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

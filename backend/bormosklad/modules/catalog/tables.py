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
    sa.Column("description", sa.Text, nullable=True),
    sa.Column("address_storage", sa.Boolean, nullable=False),
    sa.Column("is_fbo_mirror", sa.Boolean, nullable=False, server_default=sa.text("false")),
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

product_folders_table = sa.Table(
    "product_folders",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

price_types_table = sa.Table(
    "price_types",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("external_code", sa.Text, nullable=True),
)

counterparties_table = sa.Table(
    "counterparties",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("company_type", sa.Text, nullable=False),
    sa.Column("inn", sa.Text, nullable=True),
    sa.Column("kpp", sa.Text, nullable=True),
    sa.Column("ogrn", sa.Text, nullable=True),
    sa.Column("email", sa.Text, nullable=True),
    sa.Column("phone", sa.Text, nullable=True),
    sa.Column("legal_address", sa.Text, nullable=True),
    sa.Column("actual_address", sa.Text, nullable=True),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("sync_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("attributes_json", postgresql.JSONB, nullable=False),
    sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("shared", sa.Boolean, nullable=False),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

organizations_table = sa.Table(
    "organizations",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("legal_title", sa.Text, nullable=True),
    sa.Column("inn", sa.Text, nullable=True),
    sa.Column("kpp", sa.Text, nullable=True),
    sa.Column("ogrn", sa.Text, nullable=True),
    sa.Column("legal_address", sa.Text, nullable=True),
    sa.Column("email", sa.Text, nullable=True),
    sa.Column("phone", sa.Text, nullable=True),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("sync_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

contracts_table = sa.Table(
    "contracts",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("contract_type", sa.Text, nullable=False),
    sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("counterparty_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("moment", sa.DateTime(timezone=True), nullable=False),
    sa.Column("sum_minor", sa.BigInteger, nullable=False),
    sa.Column("sync_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

projects_table = sa.Table(
    "projects",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("description", sa.Text, nullable=True),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

entity_attribute_index_table = sa.Table(
    "entity_attribute_index",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("entity_type", sa.Text, primary_key=True),
    sa.Column("attribute_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("entity_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("val_text", sa.Text, nullable=True),
    sa.Column("val_num", sa.Numeric(20, 6), nullable=True),
    sa.Column("val_ts", sa.DateTime(timezone=True), nullable=True),
    sa.Column("val_bool", sa.Boolean, nullable=True),
    sa.Column("val_ref_id", postgresql.UUID(as_uuid=True), nullable=True),
)

currencies_table = sa.Table(
    "currencies",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("code", sa.String(3), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("full_name", sa.Text, nullable=True),
    sa.Column("rate", sa.Numeric(18, 8), nullable=False),
    sa.Column("multiplicity", sa.Integer, nullable=False),
    sa.Column("is_default", sa.Boolean, nullable=False),
    sa.Column("is_indirect", sa.Boolean, nullable=False),
    sa.Column("archived", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

discounts_table = sa.Table(
    "discounts",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("discount_type", sa.Text, nullable=False),
    sa.Column("discount_bps", sa.Integer, nullable=False),
    sa.Column("levels_json", postgresql.JSONB, nullable=False),
    sa.Column("accrual_bps", sa.Integer, nullable=False),
    sa.Column("max_pay_bps", sa.Integer, nullable=False),
    sa.Column("active", sa.Boolean, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

bonus_transactions_table = sa.Table(
    "bonus_transactions",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("counterparty_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("bonus_program_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("transaction_type", sa.Text, nullable=False),
    sa.Column("bonus_value_minor", sa.BigInteger, nullable=False),
    sa.Column("moment", sa.DateTime(timezone=True), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

entity_files_table = sa.Table(
    "entity_files",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("entity_type", sa.Text, nullable=False),
    sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("filename", sa.Text, nullable=False),
    sa.Column("content_type", sa.Text, nullable=False),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    sa.Column("sha256_hex", sa.Text, nullable=False),
    sa.Column("content_b64", sa.Text, nullable=False),
    sa.Column("content_bytes", sa.LargeBinary, nullable=True),
    sa.Column("storage_key", sa.Text, nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

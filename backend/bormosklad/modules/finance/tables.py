"""SQLAlchemy Core table definitions for the finance bounded context."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

payment_articles_table = sa.Table(
    "payment_articles",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("include_in_mp_pnl", sa.Boolean, nullable=False, server_default=sa.text("true")),
    sa.Column("archived", sa.Boolean, nullable=False),
)

finance_ledger_table = sa.Table(
    "finance_ledger",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("doc_type", sa.Text, nullable=False),
    sa.Column("doc_number", sa.Text, nullable=False),
    sa.Column("moment", sa.DateTime(timezone=True), nullable=False),
    sa.Column("applicable", sa.Boolean, nullable=False),
    sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("counterparty_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("article_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("linked_doc_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("amount_minor", sa.BigInteger, nullable=False),
    sa.Column("direction", sa.SmallInteger, nullable=False),
    sa.Column("purpose", sa.Text, nullable=True),
    sa.Column("sync_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("bank_doc_key", sa.Text, nullable=True),
    sa.Column("is_active", sa.Boolean, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

counterparty_balances_table = sa.Table(
    "counterparty_balances",
    metadata,
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("counterparty_id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("balance_minor", sa.BigInteger, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

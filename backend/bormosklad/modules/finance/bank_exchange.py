"""1CClientBankExchange (v1.02 / v1.03) bank statement parser and payment order exporter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from psycopg.rows import dict_row
from pydantic import BaseModel

from bormosklad.core.money import MinorMoney
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection

SUPPORTED_DOC_SECTIONS = frozenset(
    {
        "Платежное поручение",
        "Платежный ордер",
        "Банковский ордер",
    }
)

_LINKED_DOC_RE = re.compile(
    r"(?:счет(?:а|у)?|отгрузк(?:а|е|и)?|накладн(?:ая|ой)|документ(?:а|у)?|№)\s*№?\s*([A-Za-zА-Яа-я0-9_-]{2,64})",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedBankDocument:
    section_type: str
    doc_number: str
    doc_date: date
    amount_minor: MinorMoney
    payer_name: str
    payer_inn: str | None
    payer_kpp: str | None
    payer_account: str
    payee_name: str
    payee_inn: str | None
    payee_kpp: str | None
    payee_account: str
    written_off_date: date | None
    received_date: date | None
    purpose: str


@dataclass(frozen=True)
class ParsedBankStatement:
    version: str
    encoding: str
    account_number: str | None
    documents: list[ParsedBankDocument]


class BankImportResult(BaseModel):
    parsed_count: int
    imported_count: int
    skipped_duplicates: int
    created_counterparties: int
    payment_ids: list[UUID]


def _decode_1c_bytes(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return raw
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    head = raw[:512].decode("ascii", errors="ignore").lower()
    if "кодировка=utf-8" in head or "encoding=utf-8" in head:
        return raw.decode("utf-8")
    if "кодировка=windows" in head or "windows-1251" in head:
        return raw.decode("windows-1251")
    try:
        text_utf8 = raw.decode("utf-8")
        if "Кодировка=Windows" in text_utf8[:512]:
            return raw.decode("windows-1251")
        return text_utf8
    except UnicodeDecodeError:
        return raw.decode("windows-1251", errors="replace")


def _parse_ru_date(val: str | None) -> date | None:
    if not val:
        return None
    s = val.strip()
    if not s:
        return None
    return datetime.strptime(s, "%d.%m.%Y").replace(tzinfo=UTC).date()


def _decimal_to_minor(raw: str) -> MinorMoney:
    cleaned = raw.strip().replace(" ", "").replace(",", ".")
    val = Decimal(cleaned)
    return MinorMoney(int((val * Decimal("10000")).quantize(Decimal("1"))))


def _minor_to_decimal_str(amount_minor: int) -> str:
    val = (Decimal(amount_minor) / Decimal("10000")).quantize(Decimal("0.01"))
    return f"{val:.2f}"


def parse_1c_bank_exchange(raw_content: bytes | str) -> ParsedBankStatement:
    """Parse 1CClientBankExchange v1.02 / v1.03 (`kl_to_1c.txt`) strictly without floats."""
    text = _decode_1c_bytes(raw_content)
    lines = [ln.rstrip("\r\n") for ln in text.splitlines()]

    version = "1.03"
    encoding = "Windows"
    account_number: str | None = None
    documents: list[ParsedBankDocument] = []

    in_account_section = False
    in_doc_section: str | None = None
    doc_fields: dict[str, str] = {}

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        if stripped == "СекцияРасчСчет":
            in_account_section = True
            continue
        if stripped == "КонецРасчСчет":
            in_account_section = False
            continue

        if stripped.startswith("СекцияДокумент="):
            sec_type = stripped.split("=", 1)[1].strip()
            in_doc_section = sec_type
            doc_fields = {}
            continue
        if stripped == "КонецДокумента":
            if in_doc_section in SUPPORTED_DOC_SECTIONS:
                doc_date = _parse_ru_date(doc_fields.get("Дата"))
                raw_sum = doc_fields.get("Сумма", "0")
                if doc_date is not None and raw_sum:
                    documents.append(
                        ParsedBankDocument(
                            section_type=in_doc_section,
                            doc_number=doc_fields.get("Номер", "").strip() or "0",
                            doc_date=doc_date,
                            amount_minor=_decimal_to_minor(raw_sum),
                            payer_name=(
                                doc_fields.get("Плательщик1") or doc_fields.get("Плательщик") or ""
                            ).strip(),
                            payer_inn=doc_fields.get("ПлательщикИНН", "").strip() or None,
                            payer_kpp=doc_fields.get("ПлательщикКПП", "").strip() or None,
                            payer_account=(
                                doc_fields.get("ПлательщикСчет")
                                or doc_fields.get("ПлательщикРасчСчет")
                                or ""
                            ).strip(),
                            payee_name=(
                                doc_fields.get("Получатель1") or doc_fields.get("Получатель") or ""
                            ).strip(),
                            payee_inn=doc_fields.get("ПолучательИНН", "").strip() or None,
                            payee_kpp=doc_fields.get("ПолучательКПП", "").strip() or None,
                            payee_account=(
                                doc_fields.get("ПолучательСчет")
                                or doc_fields.get("ПолучательРасчСчет")
                                or ""
                            ).strip(),
                            written_off_date=_parse_ru_date(doc_fields.get("ДатаСписано")),
                            received_date=_parse_ru_date(doc_fields.get("ДатаПоступило")),
                            purpose=doc_fields.get("НазначениеПлатежа", "").strip(),
                        )
                    )
            in_doc_section = None
            doc_fields = {}
            continue

        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()

        if in_doc_section is not None:
            doc_fields[key] = val
        elif in_account_section:
            if key == "РасчСчет" and val:
                account_number = val
        else:
            if key == "ВерсияФормата":
                version = val
            elif key == "Кодировка":
                encoding = val
            elif key == "РасчСчет" and val:
                account_number = val

    return ParsedBankStatement(
        version=version,
        encoding=encoding,
        account_number=account_number,
        documents=documents,
    )


async def import_bank_statement_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    raw_content: bytes | str,
    *,
    organization_id: UUID | None = None,
) -> BankImportResult:
    """Import a 1CClientBankExchange statement idempotently inside `tenant_tx`."""
    stmt = parse_1c_bank_exchange(raw_content)

    async with conn.cursor(row_factory=dict_row) as cur:
        if organization_id is not None:
            await cur.execute(
                "SELECT id, inn, name FROM organizations WHERE tenant_id = %s AND id = %s",
                (tenant_id, organization_id),
            )
        else:
            await cur.execute(
                "SELECT id, inn, name FROM organizations "
                "WHERE tenant_id = %s AND archived = FALSE ORDER BY updated_at ASC LIMIT 1",
                (tenant_id,),
            )
        org_row = await cur.fetchone()
    if org_row is None:
        raise ValueError("No organization found for tenant to import bank statement")

    org_id = UUID(str(org_row["id"]))
    org_inn = str(org_row["inn"]).strip() if org_row.get("inn") else None

    imported_count = 0
    skipped_duplicates = 0
    created_counterparties = 0
    payment_ids: list[UUID] = []
    out_payment_ids: list[UUID] = []

    for doc in stmt.documents:
        is_incoming = False
        if org_inn and doc.payee_inn and doc.payee_inn == org_inn:
            is_incoming = True
        elif org_inn and doc.payer_inn and doc.payer_inn == org_inn:
            is_incoming = False
        elif stmt.account_number and doc.payee_account == stmt.account_number:
            is_incoming = True
        elif stmt.account_number and doc.payer_account == stmt.account_number:
            is_incoming = False
        elif doc.received_date is not None and doc.written_off_date is None:
            is_incoming = True

        doc_type: Literal["paymentin", "paymentout"] = "paymentin" if is_incoming else "paymentout"
        direction = 1 if is_incoming else -1
        cp_inn = doc.payer_inn if is_incoming else doc.payee_inn
        cp_kpp = doc.payer_kpp if is_incoming else doc.payee_kpp
        cp_name = (doc.payer_name if is_incoming else doc.payee_name) or "Контрагент (банк)"

        cp_id: UUID | None = None
        async with conn.cursor(row_factory=dict_row) as cur:
            if cp_inn:
                await cur.execute(
                    "SELECT id FROM counterparties "
                    "WHERE tenant_id = %s AND inn = %s AND archived = FALSE LIMIT 1",
                    (tenant_id, cp_inn),
                )
                cp_row = await cur.fetchone()
                if cp_row is not None:
                    cp_id = UUID(str(cp_row["id"]))
            if cp_id is None:
                cp_id = uuid7()
                await cur.execute(
                    """
                    INSERT INTO counterparties (
                        id, tenant_id, name, company_type, inn, kpp,
                        attributes_json, shared, archived, updated_at
                    ) VALUES (%s, %s, %s, 'legal', %s, %s, '{}'::jsonb, TRUE, FALSE, NOW())
                    """,
                    (cp_id, tenant_id, cp_name, cp_inn, cp_kpp),
                )
                created_counterparties += 1

        linked_doc_id: UUID | None = None
        if doc.purpose:
            m = _LINKED_DOC_RE.search(doc.purpose)
            if m:
                candidate_num = m.group(1)
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT id FROM documents
                        WHERE tenant_id = %s
                          AND doc_number = %s
                          AND doc_type IN (
                              'invoiceout', 'demand', 'supply',
                              'customerorder', 'purchaseorder', 'invoicein'
                          )
                          AND deleted_at IS NULL
                        ORDER BY moment DESC LIMIT 1
                        """,
                        (tenant_id, candidate_num),
                    )
                    ld_row = await cur.fetchone()
                    if ld_row is not None:
                        linked_doc_id = UUID(str(ld_row["id"]))

        bank_doc_key = (
            f"{doc.doc_date.isoformat()}:{doc.doc_number}:"
            f"{doc.payer_account}:{doc.payee_account}:{int(doc.amount_minor)}"
        )
        pay_id = uuid7()
        moment_dt = datetime(doc.doc_date.year, doc.doc_date.month, doc.doc_date.day, tzinfo=UTC)

        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO finance_ledger (
                    id, tenant_id, doc_type, doc_number, moment, applicable,
                    organization_id, counterparty_id, linked_doc_id,
                    amount_minor, direction, purpose, bank_doc_key, is_active, created_at
                )
                VALUES (%s, %s, %s, %s, %s, TRUE, %s, %s, %s, %s, %s, %s, %s, TRUE, NOW())
                ON CONFLICT (tenant_id, bank_doc_key)
                WHERE bank_doc_key IS NOT NULL DO NOTHING
                RETURNING id
                """,
                (
                    pay_id,
                    tenant_id,
                    doc_type,
                    doc.doc_number,
                    moment_dt,
                    org_id,
                    cp_id,
                    linked_doc_id,
                    int(doc.amount_minor),
                    direction,
                    doc.purpose or None,
                    bank_doc_key,
                ),
            )
            inserted = await cur.fetchone()

        if inserted is None:
            skipped_duplicates += 1
            continue

        imported_count += 1
        new_pid = UUID(str(inserted["id"]))
        payment_ids.append(new_pid)
        if doc_type == "paymentout":
            out_payment_ids.append(new_pid)

        delta = -int(doc.amount_minor) * direction
        await conn.execute(
            """
            INSERT INTO counterparty_balances (
                tenant_id, counterparty_id, balance_minor, updated_at
            )
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (tenant_id, counterparty_id) DO UPDATE
            SET balance_minor = counterparty_balances.balance_minor + EXCLUDED.balance_minor,
                updated_at = NOW()
            """,
            (tenant_id, cp_id, delta),
        )

    if out_payment_ids:
        cur_bridge = await conn.execute(
            """
            SELECT 1 FROM bridge_connections
            WHERE tenant_id = %s
              AND peer_product = 'bormostats'
              AND status = 'ACTIVE'
              AND COALESCE((sync_options_json->>'sync_opex_expenses')::boolean, TRUE) IS TRUE
            LIMIT 1
            """,
            (tenant_id,),
        )
        if await cur_bridge.fetchone() is not None:
            sorted_pids = sorted({str(pid) for pid in out_payment_ids})
            batch_key = f"{sorted_pids[0]}:{len(sorted_pids)}"
            await enqueue_task(
                conn,
                queue_name="integrations",
                task_name="integrations.bridge_push_opex",
                args={
                    "tenant_id": str(tenant_id),
                    "payment_ids": sorted_pids,
                },
                lock=f"bridge_opex:{tenant_id}",
                queueing_lock=f"bridge_opex:{tenant_id}:{batch_key}",
            )

    return BankImportResult(
        parsed_count=len(stmt.documents),
        imported_count=imported_count,
        skipped_duplicates=skipped_duplicates,
        created_counterparties=created_counterparties,
        payment_ids=payment_ids,
    )


def export_bank_payment_orders(
    payments: Sequence[dict[str, Any]],
    org: dict[str, Any],
    counterparties_by_id: dict[UUID, dict[str, Any]],
    *,
    encoding: str = "utf-8",
) -> str:
    """Generate a valid `1CClientBankExchange` v1.03 file for outgoing payment orders."""
    enc_label = "UTF-8" if encoding.lower() in ("utf-8", "utf8") else "Windows"
    today_str = datetime.now(UTC).strftime("%d.%m.%Y")
    lines: list[str] = [
        "1CClientBankExchange",
        "ВерсияФормата=1.03",
        f"Кодировка={enc_label}",
        "Отправитель=BormoSklad",
        "Получатель=Клиент-Банк",
        f"ДатаСоздания={today_str}",
        "ВремяСоздания=00:00:00",
    ]
    org_name = str(org.get("name") or "")
    org_inn = str(org.get("inn") or "")
    org_kpp = str(org.get("kpp") or "")

    for p in payments:
        if str(p.get("doc_type")) != "paymentout":
            continue
        moment_val = p.get("moment")
        if isinstance(moment_val, datetime):
            doc_date_str = moment_val.strftime("%d.%m.%Y")
        elif isinstance(moment_val, str):
            doc_date_str = datetime.fromisoformat(moment_val).strftime("%d.%m.%Y")
        else:
            doc_date_str = today_str

        cp_raw = p.get("counterparty_id")
        cp_data = counterparties_by_id.get(UUID(str(cp_raw)), {}) if cp_raw else {}
        lines.extend(
            [
                "СекцияДокумент=Платежное поручение",
                f"Номер={p.get('doc_number') or ''}",
                f"Дата={doc_date_str}",
                f"Сумма={_minor_to_decimal_str(int(p.get('amount_minor') or 0))}",
                f"Плательщик1={org_name}",
                f"ПлательщикИНН={org_inn}",
                f"ПлательщикКПП={org_kpp}",
                f"Получатель1={cp_data.get('name') or ''}",
                f"ПолучательИНН={cp_data.get('inn') or ''}",
                f"ПолучательКПП={cp_data.get('kpp') or ''}",
                f"НазначениеПлатежа={p.get('purpose') or 'Оплата по договору'}",
                "КонецДокумента",
            ]
        )

    lines.append("КонецФайла")
    return "\r\n".join(lines) + "\r\n"

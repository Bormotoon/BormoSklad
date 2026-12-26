"""Fiscal API 1.0 / KKT / OFD adapter interface and implementations."""

from __future__ import annotations

import base64
import hashlib
from typing import Any, Literal, Protocol
from uuid import UUID  # noqa: TC003

import httpx
import orjson
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import BaseModel, Field

from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney  # noqa: TC001
from bormosklad.modules.retail.service import build_fiscal_signature, encode_receipt_zip_b64


class FiscalReceiptRequest(BaseModel):
    tenant_id: UUID
    retail_shift_id: UUID
    document_id: UUID
    receipt_type: Literal["SELL", "RETURN", "CASH_IN", "CASH_OUT"]
    total_minor: MinorMoney
    marking_checks: list[dict[str, Any]] = Field(default_factory=list)


class FiscalReceiptResponse(BaseModel):
    fn_number: str
    kkt_reg_number: str
    fiscal_doc_number: int
    fiscal_doc_sign: str
    receipt_zip_b64: str


class FiscalAdapter(Protocol):
    async def fiscalize(self, req: FiscalReceiptRequest) -> FiscalReceiptResponse: ...


def build_tag_1260_requisites(marking_checks: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Build PP RF 1944 Tag 1260 (1262..1265) requisites from GIS MT check results."""
    tags: list[dict[str, str]] = []
    for chk in marking_checks:
        req_id = chk.get("req_id") or chk.get("reqId")
        req_ts = chk.get("req_timestamp") or chk.get("reqTimestamp")
        if req_id is not None and req_ts is not None:
            tags.append(
                {
                    "tag_1262": "030",
                    "tag_1263": "21.11.2023",
                    "tag_1264": "1944",
                    "tag_1265": f"UUID={req_id}&Time={req_ts}",
                }
            )
    return tags


def sign_fiscal_payload(account_id: str, payload_bytes: bytes, secret_or_pem: str) -> str:
    """Sign Fiscal API 1.0 payload via in-memory RSA-SHA256 PEM (if PEM) or HMAC-SHA256."""
    if "-----BEGIN" in secret_or_pem:
        private_key = serialization.load_pem_private_key(
            secret_or_pem.encode("utf-8"),
            password=None,
        )
        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise BormoSkladError(
                "Fiscal signing PEM must be an RSA private key",
                code=3052,
            )
        signature = private_key.sign(
            account_id.encode("utf-8") + payload_bytes,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return base64.b64encode(signature).decode("ascii")
    return build_fiscal_signature(account_id, payload_bytes, secret_or_pem)


class HttpFiscalApi10Adapter:
    """HTTP adapter for Fiscal API 1.0 (OFD / KKT)."""

    def __init__(
        self,
        *,
        base_url: str,
        account_id: str,
        signing_secret: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.account_id = account_id
        self.signing_secret = signing_secret
        self._client = client

    async def fiscalize(self, req: FiscalReceiptRequest) -> FiscalReceiptResponse:
        tag_1260 = build_tag_1260_requisites(req.marking_checks)
        body: dict[str, Any] = {
            "documentId": str(req.document_id),
            "retailShiftId": str(req.retail_shift_id),
            "receiptType": req.receipt_type,
            "totalMinor": int(req.total_minor),
            "tag1260": tag_1260,
        }
        payload_bytes = orjson.dumps(body)
        sig = sign_fiscal_payload(self.account_id, payload_bytes, self.signing_secret)
        headers = {
            "Content-Type": "application/json",
            "X-Lognex-Fiscal-Account-Id": self.account_id,
            "X-Lognex-Fiscal-Signature": sig,
        }
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await http.post(
                f"{self.base_url}/fiscalize",
                content=payload_bytes,
                headers=headers,
            )
            if resp.status_code >= 400:
                raise BormoSkladError(
                    f"KKT fiscalization failed: HTTP {resp.status_code}",
                    code=3052,
                )
            data = resp.json()
            return FiscalReceiptResponse(
                fn_number=str(data["fn_number"]),
                kkt_reg_number=str(data["kkt_reg_number"]),
                fiscal_doc_number=int(data["fiscal_doc_number"]),
                fiscal_doc_sign=str(data["fiscal_doc_sign"]),
                receipt_zip_b64=str(
                    data.get("receipt_zip_b64")
                    or encode_receipt_zip_b64(f"FD:{data['fiscal_doc_number']}")
                ),
            )
        except httpx.HTTPError as exc:
            raise BormoSkladError(
                f"KKT fiscalization unavailable: {exc}",
                code=3052,
            ) from exc
        finally:
            if own:
                await http.aclose()


class StubFiscalAdapter:
    """Development/test-only Fiscal API stub (forbidden in staging/production)."""

    def __init__(self, *, env: str = "development") -> None:
        if env not in ("development", "test"):
            raise RuntimeError(f"StubFiscalAdapter is forbidden when BORMOSKLAD_ENV={env!r}")

    async def fiscalize(self, req: FiscalReceiptRequest) -> FiscalReceiptResponse:
        fn_number = "9999078900001234"
        kkt_reg_number = "0000000001000001"
        fd_num = int.from_bytes(req.document_id.bytes[-4:], "big") % 1_000_000 + 1
        sign = hashlib.sha256(f"{fn_number}:{fd_num}:{req.total_minor}".encode()).hexdigest()[:10]
        zip_b64 = encode_receipt_zip_b64(
            f"BormoSklad Fiscal Receipt\nType: {req.receipt_type}\n"
            f"Total minor: {req.total_minor}\nFD: {fd_num}\nFP: {sign}\n"
        )
        return FiscalReceiptResponse(
            fn_number=fn_number,
            kkt_reg_number=kkt_reg_number,
            fiscal_doc_number=fd_num,
            fiscal_doc_sign=sign,
            receipt_zip_b64=zip_b64,
        )

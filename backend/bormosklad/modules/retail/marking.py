"""Chestny ZNAK (GIS MT) permissive-mode DataMatrix validator with 1.5s timeout fallback."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from bormosklad.core.uuid7 import uuid7

GIS_MT_TIMEOUT_SEC = 1.5
_EPOCH_DT = datetime(1970, 1, 1, tzinfo=UTC)


def _dt_to_epoch_ms(dt: datetime) -> int:
    delta = dt.astimezone(UTC) - _EPOCH_DT
    return (delta.days * 86_400 + delta.seconds) * 1_000 + (delta.microseconds // 1_000)


def build_tag_1260(
    *,
    req_id: str,
    req_ts_ms: int,
    inst: str | None = None,
    ver: str | None = None,
) -> dict[str, str]:
    """Build FFD 1.2 Tag 1260 industry attribute per PP RF No. 1944."""
    tag_1265 = f"UUID={req_id}&Time={req_ts_ms}"
    if inst is not None and ver is not None:
        tag_1265 = f"{tag_1265}&Inst={inst}&Ver={ver}"
    return {
        "1262": "030",
        "1263": "21.11.2023",
        "1264": "1944",
        "1265": tag_1265,
    }


class MarkingCheckResult(BaseModel):
    code: str
    valid: bool
    source: str
    req_id: str
    req_timestamp: datetime
    industry_attr_1260: dict[str, str]


class GisMtClient(Protocol):
    async def check_code(self, datamatrix: str) -> bool: ...


class StubGisMtClient:
    """Deterministic stub for GIS MT True API."""

    def __init__(self, *, delay_sec: float = 0.01, valid: bool = True) -> None:
        self.delay_sec = delay_sec
        self.valid = valid

    async def check_code(self, datamatrix: str) -> bool:
        await asyncio.sleep(self.delay_sec)
        return self.valid and datamatrix.startswith("01")


class HttpGisMtClient:
    """HTTP client for GIS MT True API with CDN host caching."""

    def __init__(
        self,
        *,
        base_url: str = "https://markirovka.crpt.ru",
        token: str = "",
        cdn_ttl_sec: int = 3600,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.cdn_ttl_sec = cdn_ttl_sec
        self._client = client
        self._cdn_hosts: list[str] = []
        self._cdn_expires_at: datetime | None = None

    async def _get_cdn_host(self, client: httpx.AsyncClient) -> str:
        now = datetime.now(UTC)
        if self._cdn_hosts and self._cdn_expires_at and now < self._cdn_expires_at:
            return self._cdn_hosts[0]
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        resp = await client.get(
            f"{self.base_url}/api/v4/true-api/cdn/info",
            headers=headers,
            timeout=GIS_MT_TIMEOUT_SEC,
        )
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        hosts = [str(h.get("host", "")).rstrip("/") for h in data.get("hosts", []) if h.get("host")]
        self._cdn_hosts = hosts or [self.base_url]
        self._cdn_expires_at = now + timedelta(seconds=self.cdn_ttl_sec)
        return self._cdn_hosts[0]

    async def check_code(self, datamatrix: str) -> bool:
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=GIS_MT_TIMEOUT_SEC)
        try:
            cdn_base = await self._get_cdn_host(http)
            headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            resp = await http.post(
                f"{cdn_base}/api/v4/true-api/codes/check",
                json={"codes": [datamatrix]},
                headers=headers,
                timeout=GIS_MT_TIMEOUT_SEC,
            )
            if resp.status_code >= 500:
                raise TimeoutError(f"GIS MT 5xx: {resp.status_code}")
            resp.raise_for_status()
            payload: dict[str, Any] = resp.json()
            codes = payload.get("codes", [])
            if not codes:
                return False
            first = codes[0]
            return bool(first.get("valid", False) and first.get("found", True))
        except httpx.HTTPError as exc:
            raise TimeoutError(f"GIS MT network error: {exc}") from exc
        finally:
            if own:
                await http.aclose()


class LocalModuleClient:
    """HTTP client for Local Module 'Chestny ZNAK'."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:5995",
        inst: str = "lm-local",
        ver: str = "1.0.0",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.inst = inst
        self.ver = ver
        self._client = client

    async def check_code(self, datamatrix: str) -> tuple[bool, str, str]:
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=GIS_MT_TIMEOUT_SEC)
        try:
            resp = await http.post(
                f"{self.base_url}/api/v1/cis/check",
                json={"cis": datamatrix},
                timeout=GIS_MT_TIMEOUT_SEC,
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            return (
                bool(data.get("valid", False)),
                str(data.get("inst", self.inst)),
                str(data.get("ver", self.ver)),
            )
        finally:
            if own:
                await http.aclose()


async def validate_datamatrix_permissive(
    datamatrix: str,
    *,
    online_client: GisMtClient | None = None,
    local_client: LocalModuleClient | None = None,
) -> MarkingCheckResult:
    """Two-stage validator: online GIS MT (1.5s hard timeout) -> Local Module fallback."""
    now = datetime.now(UTC)
    req_ts_ms = _dt_to_epoch_ms(now)
    req_id = str(uuid7())

    if online_client is not None:
        try:
            is_valid = await asyncio.wait_for(
                online_client.check_code(datamatrix),
                timeout=GIS_MT_TIMEOUT_SEC,
            )
            return MarkingCheckResult(
                code=datamatrix,
                valid=is_valid,
                source="GIS_MT_ONLINE",
                req_id=req_id,
                req_timestamp=now,
                industry_attr_1260=build_tag_1260(req_id=req_id, req_ts_ms=req_ts_ms),
            )
        except TimeoutError:
            pass

    inst = "lm-local"
    ver = "1.0.0"
    if local_client is not None:
        try:
            local_valid, inst, ver = await local_client.check_code(datamatrix)
        except httpx.HTTPError:
            local_valid = datamatrix.startswith("01") and len(datamatrix) >= 18
    else:
        local_valid = datamatrix.startswith("01") and len(datamatrix) >= 18

    local_req_id = f"local-{req_id}"
    return MarkingCheckResult(
        code=datamatrix,
        valid=local_valid,
        source="LOCAL_MODULE_FALLBACK",
        req_id=local_req_id,
        req_timestamp=now,
        industry_attr_1260=build_tag_1260(
            req_id=local_req_id,
            req_ts_ms=req_ts_ms,
            inst=inst,
            ver=ver,
        ),
    )

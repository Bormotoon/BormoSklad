"""Chestny ZNAK (GIS MT) permissive-mode DataMatrix validator per PP RF No. 1944 / FFD 1.2."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

import httpx
from pydantic import BaseModel

from bormosklad.core.config import get_settings
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.uuid7 import uuid7

GIS_MT_TIMEOUT_SEC = 1.5
_EPOCH_DT = datetime(1970, 1, 1, tzinfo=UTC)


def _dt_to_epoch_ms(dt: datetime) -> int:
    delta = dt.astimezone(UTC) - _EPOCH_DT
    return (delta.days * 86_400 + delta.seconds) * 1_000 + (delta.microseconds // 1_000)


def _parse_expire_date(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, int | float):
        # Epoch ms or seconds
        ts = float(raw) / 1000.0 if raw > 10_000_000_000 else float(raw)
        return datetime.fromtimestamp(ts, tz=UTC)
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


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


class GisMtCheckDetail(BaseModel):
    valid: bool
    req_id: str | None = None
    req_timestamp_ms: int | None = None


class MarkingCheckResult(BaseModel):
    code: str
    valid: bool
    source: str
    req_id: str
    req_timestamp: datetime
    industry_attr_1260: dict[str, str]


class GisMtClient(Protocol):
    async def check_code(self, datamatrix: str) -> bool | GisMtCheckDetail: ...


class StubGisMtClient:
    """Deterministic stub for GIS MT True API."""

    def __init__(self, *, delay_sec: float = 0.01, valid: bool = True) -> None:
        self.delay_sec = delay_sec
        self.valid = valid

    async def check_code(self, datamatrix: str) -> GisMtCheckDetail:
        await asyncio.sleep(self.delay_sec)
        return GisMtCheckDetail(valid=self.valid and datamatrix.startswith("01"))


class HttpGisMtClient:
    """HTTP client for GIS MT True API with CDN host caching and PP RF 1944 checks."""

    def __init__(
        self,
        *,
        base_url: str = "https://markirovka.crpt.ru",
        token: str = "",
        api_key: str = "",
        cdn_ttl_sec: int = 3600,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.api_key = api_key
        self.cdn_ttl_sec = cdn_ttl_sec
        self._client = client
        self._cdn_hosts: list[str] = []
        self._cdn_expires_at: datetime | None = None

    def _auth_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.api_key:
            headers["X-API-KEY"] = self.api_key
        return headers

    async def _get_cdn_host(self, client: httpx.AsyncClient) -> str:
        now = datetime.now(UTC)
        if self._cdn_hosts and self._cdn_expires_at and now < self._cdn_expires_at:
            return self._cdn_hosts[0]
        resp = await client.get(
            f"{self.base_url}/api/v4/true-api/cdn/info",
            headers=self._auth_headers(),
            timeout=GIS_MT_TIMEOUT_SEC,
        )
        if resp.status_code >= 500:
            raise TimeoutError(f"GIS MT CDN 5xx: {resp.status_code}")
        if 400 <= resp.status_code < 500:
            raise BormoSkladError(
                f"GIS MT CDN client error: HTTP {resp.status_code}",
                code=3051,
            )
        data: dict[str, Any] = resp.json()
        hosts = [
            h_str
            for entry in data.get("hosts", [])
            if (h_str := str(entry.get("host", "")).rstrip("/")).startswith("https://")
        ]
        self._cdn_hosts = hosts or [self.base_url]
        self._cdn_expires_at = now + timedelta(seconds=self.cdn_ttl_sec)
        return self._cdn_hosts[0]

    async def check_code(self, datamatrix: str) -> GisMtCheckDetail:
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=GIS_MT_TIMEOUT_SEC, follow_redirects=False)
        try:
            cdn_base = await self._get_cdn_host(http)
            resp = await http.post(
                f"{cdn_base}/api/v4/true-api/codes/check",
                json={"codes": [datamatrix]},
                headers=self._auth_headers(),
                timeout=GIS_MT_TIMEOUT_SEC,
            )
            if resp.status_code >= 500:
                raise TimeoutError(f"GIS MT 5xx: {resp.status_code}")
            if 400 <= resp.status_code < 500:
                raise BormoSkladError(
                    f"GIS MT client error: HTTP {resp.status_code}",
                    code=3051,
                )
            payload: dict[str, Any] = resp.json()
            req_id = str(payload["reqId"]) if payload.get("reqId") else None
            raw_ts = payload.get("reqTimestamp")
            req_ts_ms = int(raw_ts) if raw_ts is not None else None
            codes = payload.get("codes", [])
            if not codes:
                return GisMtCheckDetail(valid=False, req_id=req_id, req_timestamp_ms=req_ts_ms)
            first: dict[str, Any] = codes[0]
            is_ok = (
                first.get("found") is True
                and first.get("valid") is True
                and first.get("verified") is True
                and first.get("realizable") is not False
                and first.get("utilised") is not False
                and first.get("sold") is not True
                and first.get("isBlocked") is not True
            )
            if is_ok and first.get("expireDate") is not None:
                exp_dt = _parse_expire_date(first.get("expireDate"))
                if exp_dt is not None and exp_dt <= datetime.now(UTC):
                    is_ok = False
            return GisMtCheckDetail(valid=is_ok, req_id=req_id, req_timestamp_ms=req_ts_ms)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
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
        username: str = "",
        password: str = "",
        inst: str = "lm-local",
        ver: str = "1.0.0",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.inst = inst
        self.ver = ver
        self._client = client

    async def check_code(self, datamatrix: str) -> tuple[bool, str, str, str | None, int | None]:
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=GIS_MT_TIMEOUT_SEC, follow_redirects=False)
        auth_kw: dict[str, Any] = {"auth": (self.username, self.password)} if self.username else {}
        try:
            resp = await http.post(
                f"{self.base_url}/api/v1/cis/check",
                json={"cis": datamatrix},
                timeout=GIS_MT_TIMEOUT_SEC,
                **auth_kw,
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            results = data.get("results")
            entry: dict[str, Any] = (
                cast("dict[str, Any]", results[0])
                if isinstance(results, list) and results
                else data
            )
            is_blocked = entry.get("isBlocked") is True
            is_sold = entry.get("isSold") is True
            valid_flag = entry.get("valid", True) is not False
            is_ok = valid_flag and not is_blocked and not is_sold
            inst = str(entry.get("inst") or data.get("inst") or self.inst)
            ver = str(entry.get("version") or entry.get("ver") or data.get("ver") or self.ver)
            req_id = (
                str(entry.get("reqId") or data.get("reqId"))
                if (entry.get("reqId") or data.get("reqId"))
                else None
            )
            raw_ts = entry.get("reqTimestamp") or data.get("reqTimestamp")
            req_ts_ms = int(raw_ts) if raw_ts is not None else None
            return is_ok, inst, ver, req_id, req_ts_ms
        finally:
            if own:
                await http.aclose()


async def validate_datamatrix_permissive(
    datamatrix: str,
    *,
    online_client: GisMtClient | None = None,
    local_client: LocalModuleClient | None = None,
    allow_offline_structural_fallback: bool | None = None,
) -> MarkingCheckResult:
    """Two-stage validator: online GIS MT (1.5s hard timeout) -> Local Module fallback."""
    now = datetime.now(UTC)
    default_req_ts_ms = _dt_to_epoch_ms(now)
    default_req_id = str(uuid7())

    if online_client is not None:
        try:
            raw_res = await asyncio.wait_for(
                online_client.check_code(datamatrix),
                timeout=GIS_MT_TIMEOUT_SEC,
            )
            if isinstance(raw_res, GisMtCheckDetail):
                is_valid = raw_res.valid
                req_id = raw_res.req_id or default_req_id
                req_ts_ms = raw_res.req_timestamp_ms or default_req_ts_ms
            else:
                is_valid = bool(raw_res)
                req_id = default_req_id
                req_ts_ms = default_req_ts_ms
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

    if local_client is not None:
        try:
            local_valid, inst, ver, lm_req_id, lm_ts_ms = await local_client.check_code(datamatrix)
            local_req_id = lm_req_id or f"local-{default_req_id}"
            local_ts_ms = lm_ts_ms or default_req_ts_ms
            return MarkingCheckResult(
                code=datamatrix,
                valid=local_valid,
                source="LOCAL_MODULE_FALLBACK",
                req_id=local_req_id,
                req_timestamp=now,
                industry_attr_1260=build_tag_1260(
                    req_id=local_req_id,
                    req_ts_ms=local_ts_ms,
                    inst=inst,
                    ver=ver,
                ),
            )
        except (httpx.HTTPError, TimeoutError):
            pass

    allow_struct = (
        get_settings().marking_allow_offline_structural_fallback
        if allow_offline_structural_fallback is None
        else allow_offline_structural_fallback
    )
    if allow_struct:
        local_valid = datamatrix.startswith("01") and len(datamatrix) >= 18
        local_req_id = f"local-{default_req_id}"
        return MarkingCheckResult(
            code=datamatrix,
            valid=local_valid,
            source="LOCAL_MODULE_FALLBACK",
            req_id=local_req_id,
            req_timestamp=now,
            industry_attr_1260=build_tag_1260(
                req_id=local_req_id,
                req_ts_ms=default_req_ts_ms,
                inst="lm-local",
                ver="1.0.0",
            ),
        )

    return MarkingCheckResult(
        code=datamatrix,
        valid=False,
        source="UNAVAILABLE",
        req_id=default_req_id,
        req_timestamp=now,
        industry_attr_1260=build_tag_1260(req_id=default_req_id, req_ts_ms=default_req_ts_ms),
    )

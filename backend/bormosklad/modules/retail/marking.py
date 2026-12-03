"""Chestny ZNAK (GIS MT) permissive-mode DataMatrix validator with 1.5s timeout fallback."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel

from bormosklad.core.uuid7 import uuid7

GIS_MT_TIMEOUT_SEC = 1.5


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


async def validate_datamatrix_permissive(
    datamatrix: str,
    *,
    online_client: GisMtClient | None = None,
) -> MarkingCheckResult:
    """Two-stage validator: online GIS MT (1.5s hard timeout) -> Local Module fallback."""
    now = datetime.now(UTC)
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
                industry_attr_1260={
                    "fias_id": "00000000-0000-0000-0000-000000000000",
                    "req_id": req_id,
                    "req_ts": now.isoformat(),
                },
            )
        except TimeoutError:
            pass

    # Automatic fallback to Local Module "Chestny ZNAK"
    local_valid = datamatrix.startswith("01") and len(datamatrix) >= 18
    return MarkingCheckResult(
        code=datamatrix,
        valid=local_valid,
        source="LOCAL_MODULE_FALLBACK",
        req_id=f"local-{req_id}",
        req_timestamp=now,
        industry_attr_1260={
            "fias_id": "00000000-0000-0000-0000-000000000000",
            "req_id": f"local-{req_id}",
            "req_ts": now.isoformat(),
        },
    )

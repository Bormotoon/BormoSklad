"""Unit tests for BormoStats Bridge (BormoBridge v1) protocol, security, and Zero-Float math."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from bormosklad.core.errors import PermissionDeniedError
from bormosklad.core.money import MinorMoney
from bormosklad.modules.integrations.bormostats_bridge.service import (
    compute_bridge_signature,
    generate_pairing_code,
    peek_pairing_code_payload,
    validate_bridge_peer_url,
    verify_and_consume_pairing_code,
    verify_and_consume_peer_pairing_code,
    verify_bridge_signature,
)
from bormosklad.services.bridge_sync import build_bridge_peer_headers, minor_to_rub_decimal

pytestmark = pytest.mark.unit


class _FakeCursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _FakeConn:
    def __init__(self) -> None:
        self.used_jtis: set[str] = set()

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
        if "INSERT INTO vendor_jti_nonces" in query:
            jti = str(params[0])
            if jti in self.used_jtis:
                return _FakeCursor(None)
            self.used_jtis.add(jti)
            return _FakeCursor((jti,))
        return _FakeCursor(None)


async def test_pairing_code_generation_verification_and_replay_protection() -> None:
    tenant_id = uuid4()
    secret = "test-bridge-secret-32-chars-minimum"
    res = generate_pairing_code(
        tenant_id, ttl_seconds=300, secret=secret, base_url="http://bormostats:8001"
    )
    assert res.pairing_code.startswith("bbp_")
    assert res.expires_at > datetime.now(UTC)
    peeked = peek_pairing_code_payload(res.pairing_code)
    assert peeked["url"] == "http://bormostats:8001"

    conn = _FakeConn()
    tid, jti = await verify_and_consume_pairing_code(
        conn,  # type: ignore[arg-type]
        res.pairing_code,
        expected_tenant_id=tenant_id,
        secret=secret,
    )
    assert tid == tenant_id
    assert len(jti) == 32

    # Replay must be rejected
    with pytest.raises(PermissionDeniedError, match="replay"):
        await verify_and_consume_pairing_code(
            conn,  # type: ignore[arg-type]
            res.pairing_code,
            expected_tenant_id=tenant_id,
            secret=secret,
        )


async def test_pairing_code_rejects_expired_forged_and_wrong_tenant() -> None:
    tenant_a = uuid4()
    tenant_b = uuid4()
    secret = "test-bridge-secret-32-chars-minimum"
    conn = _FakeConn()

    expired = generate_pairing_code(tenant_a, ttl_seconds=-10, secret=secret)
    with pytest.raises(PermissionDeniedError, match="expired"):
        await verify_and_consume_pairing_code(
            conn,  # type: ignore[arg-type]
            expired.pairing_code,
            secret=secret,
        )

    valid = generate_pairing_code(tenant_a, ttl_seconds=300, secret=secret)
    forged = valid.pairing_code[:-4] + "0000"
    with pytest.raises(PermissionDeniedError, match="signature"):
        await verify_and_consume_pairing_code(
            conn,  # type: ignore[arg-type]
            forged,
            secret=secret,
        )

    with pytest.raises(PermissionDeniedError, match="another tenant"):
        await verify_and_consume_pairing_code(
            conn,  # type: ignore[arg-type]
            valid.pairing_code,
            expected_tenant_id=tenant_b,
            secret=secret,
        )


def test_bridge_hmac_signature_and_replay_window() -> None:
    secret = "hmac-secret-key"
    body = b'{"items":[{"offer_id":"SKU-1"}]}'
    now_ts = 1_700_000_000
    sig = compute_bridge_signature(secret, now_ts, body)
    assert sig.startswith("v1=")
    assert verify_bridge_signature(secret, now_ts, body, sig, now_ts=now_ts + 120) is True
    # Older than 300s must fail
    assert verify_bridge_signature(secret, now_ts, body, sig, now_ts=now_ts + 301) is False
    # Tampered body must fail
    assert verify_bridge_signature(secret, now_ts, b"{}", sig, now_ts=now_ts) is False


async def test_validate_bridge_peer_url_ssrf_protection() -> None:
    assert (
        await validate_bridge_peer_url("http://bormostats:8001/", allow_private=True)
        == "http://bormostats:8001"
    )
    with pytest.raises(ValueError, match="cloud metadata"):
        await validate_bridge_peer_url(
            "http://169.254.169.254/latest/meta-data/", allow_private=True
        )
    with pytest.raises(ValueError, match="http or https"):
        await validate_bridge_peer_url("file:///etc/passwd", allow_private=True)
    with pytest.raises(ValueError, match="Invalid peer_base_url"):
        await validate_bridge_peer_url("http://bormostats:8001\nX-Evil: 1", allow_private=True)
    with pytest.raises(ValueError, match="cloud metadata"):
        await validate_bridge_peer_url(
            "http://[::ffff:169.254.169.254]/latest/meta-data/", allow_private=True
        )


async def test_peer_pairing_code_requires_valid_shared_secret_signature() -> None:
    import base64
    import hashlib
    import hmac
    import json

    shared = "shared-secret-between-stats-and-sklad"
    payload = {
        "org_id": "org-1",
        "url": "http://bormostats:8001",
        "jti": "peer-jti-001",
        "exp": int(datetime.now(UTC).timestamp()) + 300,
    }
    b64 = (
        base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        .decode("ascii")
        .rstrip("=")
    )
    sig = hmac.new(shared.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    code = f"bbp_{b64}.{sig}"

    conn = _FakeConn()
    with pytest.raises(PermissionDeniedError, match="BORMO_BRIDGE_SHARED_SECRET"):
        await verify_and_consume_peer_pairing_code(conn, code, secret="")  # type: ignore[arg-type]

    with pytest.raises(PermissionDeniedError, match="signature"):
        await verify_and_consume_peer_pairing_code(
            conn,  # type: ignore[arg-type]
            f"bbp_{b64}.{'0' * 64}",
            secret=shared,
        )

    verified = await verify_and_consume_peer_pairing_code(
        conn,  # type: ignore[arg-type]
        code,
        secret=shared,
    )
    assert verified["org_id"] == "org-1"

    with pytest.raises(PermissionDeniedError, match="replay"):
        await verify_and_consume_peer_pairing_code(
            conn,  # type: ignore[arg-type]
            code,
            secret=shared,
        )


async def test_post_bridge_chunks_splits_payload_and_retries_5xx() -> None:
    import httpx
    import orjson

    from bormosklad.services.bridge_sync import post_bridge_chunks_to_peer

    received_chunks: list[int] = []
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"detail": "temporary"})
        data = orjson.loads(request.content)
        received_chunks.append(len(data["items"]))
        return httpx.Response(200, json={"status": "ok"})

    items = [{"offer_id": f"SKU-{i}", "cost_price_rub": "10.00"} for i in range(5)]
    await post_bridge_chunks_to_peer(
        "http://bormostats:8001",
        "/api/v1/bridge/cogs",
        "org-1",
        items,
        hmac_secret="sec",
        peer_api_key="key",
        chunk_size=2,
        max_retries=2,
        transport=httpx.MockTransport(handler),
    )
    assert received_chunks == [2, 2, 1]
    assert attempts == 4


def test_minor_money_to_rub_decimal_zero_float() -> None:
    rub = minor_to_rub_decimal(MinorMoney(600_0000))
    assert isinstance(rub, Decimal)
    assert rub == Decimal("600.0000")
    rub_opex = minor_to_rub_decimal(MinorMoney(123_4567), quant=Decimal("0.01"))
    assert isinstance(rub_opex, Decimal)
    assert rub_opex == Decimal("123.46")


def test_bridge_peer_headers_include_both_x_api_key_and_bearer() -> None:
    headers = build_bridge_peer_headers(
        "hmac-sec", "peer-key-123", b'{"ok":true}', organization_id="org-42"
    )
    assert headers["X-Organization-Id"] == "org-42"
    assert headers["X-API-Key"] == "peer-key-123"
    assert headers["Authorization"] == "Bearer peer-key-123"
    assert headers["X-BormoBridge-Signature"].startswith("v1=")
    assert "X-Bridge-Nonce" in headers


@pytest.mark.unit
async def test_t3_3_bridge_blocks_imds_and_dns_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    from bormosklad.modules.integrations.bormostats_bridge.service import (
        resolve_bridge_peer_target,
        validate_bridge_peer_url,
    )

    for bad_url in (
        "http://169.254.170.2/v2/credentials",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://metadata.azure.com/metadata/instance",
    ):
        with pytest.raises(ValueError, match=r"metadata|link-local|reserved"):
            await validate_bridge_peer_url(bad_url, allow_private=True)

    # DNS rebinding to IMDS must be blocked even with allow_private=True
    def fake_rebind(*_args: Any, **_kwargs: Any) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_rebind)
    with pytest.raises(ValueError, match=r"metadata|link-local"):
        await resolve_bridge_peer_target("https://evil.example.com", allow_private=True)

    # Normal resolution pins IP and returns Host header
    def fake_ok(*_args: Any, **_kwargs: Any) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_ok)
    connect_url, orig_host, host_hdr = await resolve_bridge_peer_target(
        "https://peer.example.com/api", allow_private=False
    )
    assert connect_url == "https://93.184.216.34/api"
    assert orig_host == "peer.example.com"
    assert host_hdr == "peer.example.com"

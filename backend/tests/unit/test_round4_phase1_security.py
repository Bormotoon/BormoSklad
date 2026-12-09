"""Unit tests for TODO4 Phase 1 (R4-02, R4-03, R4-04, R4-05)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest

from bormosklad.api.auth import verify_scoped_token
from bormosklad.api.v2.deps import strip_v2_cost_fields
from bormosklad.core.config import Settings
from bormosklad.core.crypto import decrypt_credentials, encrypt_credentials
from bormosklad.core.errors import AuthenticationError
from bormosklad.core.observability import sanitize_log_record
from bormosklad.modules.iam.rbac import _extract_role_scopes  # pyright: ignore[reportPrivateUsage]
from bormosklad.modules.integrations.marketplaces.adapters import (
    WildberriesHttpAdapter,
    YandexMarketHttpAdapter,
)
from bormosklad.modules.integrations.webhooks import (
    resolve_webhook_target,
    validate_webhook_target_ip,
)
from bormosklad.modules.printing.print_agent import validate_printer_target


@pytest.mark.unit
def test_r4_02_fail_closed_role_scopes_and_token_defaults() -> None:
    assert _extract_role_scopes({}) == ()
    assert _extract_role_scopes({"docs": {"read": False, "write": False}}) == ()
    assert _extract_role_scopes({"scopes": ["*"]}) == ("*",)
    assert _extract_role_scopes({"docs": {"read": True}}) == ("docs:read",)

    # Token without cvc/scp must fail closed (can_view_cost=False, scopes=())
    settings = Settings()
    payload = {
        "tid": str(uuid4()),
        "aid": str(uuid4()),
        "jti": "jti-test",
        "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(
        settings.secret_key.encode("utf-8"), b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    ctx = verify_scoped_token(f"{b64}.{sig}")
    assert ctx.can_view_cost is False
    assert ctx.scopes == ()

    # Malformed tid must raise AuthenticationError, not ValueError
    bad_payload = {"tid": "not-a-uuid", "exp": payload["exp"]}
    b64_bad = base64.urlsafe_b64encode(json.dumps(bad_payload).encode()).decode().rstrip("=")
    sig_bad = hmac.new(
        settings.secret_key.encode("utf-8"), b64_bad.encode("ascii"), hashlib.sha256
    ).hexdigest()
    with pytest.raises(AuthenticationError):
        verify_scoped_token(f"{b64_bad}.{sig_bad}")


@pytest.mark.unit
def test_r4_02_production_rejects_dev_secrets_and_sanitizes_logs() -> None:
    with pytest.raises(ValueError, match="BORMOSKLAD_SECRET_KEY"):
        Settings(BORMOSKLAD_ENV="production")

    ok = Settings(
        BORMOSKLAD_ENV="production",
        BORMOSKLAD_SECRET_KEY="a" * 32,
        BORMOSKLAD_ADMIN_API_KEY="b" * 32,
        VENDOR_JWT_SECRET="c" * 32,
    )
    assert ok.env == "production"

    sanitized = sanitize_log_record(
        {
            "password_hash": "scrypt$...",
            "refresh_token": "rt-1",
            "cookie": "sid=1",
            "x-api-key": "k1",
            "x-admin-api-key": "k2",
            "credentials_json": {"secret": "s"},
            "client_secret": "cs",
        }
    )
    for k in (
        "password_hash",
        "refresh_token",
        "cookie",
        "x-api-key",
        "x-admin-api-key",
        "credentials_json",
        "client_secret",
    ):
        assert sanitized[k] == "***REDACTED***"


@pytest.mark.unit
def test_r4_03_strip_v2_cost_fields_includes_mrp_and_margin() -> None:
    masked = strip_v2_cost_fields(
        {
            "name": "Plan",
            "processing_overhead_minor": 1000,
            "labor_cost_minor": 2000,
            "cogs_minor": 3000,
            "profit_minor": 4000,
            "margin_bps": 500,
            "unit_cost_minor": 600,
        }
    )
    assert masked == {"name": "Plan"}


@pytest.mark.unit
async def test_r4_05_ssrf_ipv6_mapped_and_pinned_ip_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="loopback"):
        await validate_webhook_target_ip("https://[::ffff:127.0.0.1]/hook", resolve_dns=True)

    with pytest.raises(Exception, match="Disallowed printer IP"):
        validate_printer_target("::ffff:127.0.0.1", 9100)

    def fake_getaddrinfo(*_args: Any, **_kwargs: Any) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    connect_url, orig_host, host_hdr, port = await resolve_webhook_target(
        "https://hooks.example.com/events"
    )
    assert connect_url == "https://93.184.216.34:443/events"
    assert orig_host == "hooks.example.com"
    assert host_hdr == "hooks.example.com"
    assert port == 443


@pytest.mark.unit
def test_r4_05_credentials_encryption_roundtrip_and_tamper() -> None:
    km = "test-credentials-key-32-chars-minimum"
    enc = encrypt_credentials({"api_key": "secret-123", "client_id": "42"}, key_material=km)
    assert "_encrypted" in enc
    assert "secret-123" not in json.dumps(enc)
    dec = decrypt_credentials(enc, key_material=km)
    assert dec == {"api_key": "secret-123", "client_id": "42"}

    # Legacy plaintext dict still reads cleanly
    assert decrypt_credentials({"api_key": "legacy"}, key_material=km) == {"api_key": "legacy"}

    # Tampered ciphertext must fail
    tampered = {"_encrypted": enc["_encrypted"][:-4] + "AAAA"}
    with pytest.raises(ValueError, match="integrity"):
        decrypt_credentials(tampered, key_material=km)


@pytest.mark.unit
async def test_r4_05_marketplace_adapter_escapes_path_ids() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"stocks": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    wb = WildberriesHttpAdapter(api_token="tok", warehouse_id="../evil", client=client)
    await wb.fetch_stocks(["sku1"])
    ym = YandexMarketHttpAdapter(oauth_token="tok", campaign_id="../evil", client=client)
    await ym.fetch_stocks(["sku1"])
    await client.aclose()

    assert any("..%2Fevil" in u for u in seen_urls if "stocks" in u)
    assert any("campaigns/..%2Fevil/offers" in u for u in seen_urls)

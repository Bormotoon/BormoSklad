"""Unit tests for PHASE P0 security fixes (P0-01 .. P0-05)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from bormosklad.api.app import create_app
from bormosklad.api.auth import AuthContext, issue_scoped_token, verify_scoped_token
from bormosklad.api.v2.deps import require_scope, strip_v2_cost_fields
from bormosklad.api.v2.docs import sanitize_filename
from bormosklad.core.errors import BormoSkladError, PermissionDeniedError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.rbac import hash_password, verify_password
from bormosklad.modules.integrations.commerceml.exchange import parse_commerceml_catalog
from bormosklad.modules.integrations.webhooks import WebhookCreate
from bormosklad.modules.printing.print_agent import validate_printer_target
from bormosklad.modules.reporting.olap import ClickHouseTier3Exporter


@pytest.mark.unit
async def test_p0_01_x_tenant_id_bypass_closed_by_default() -> None:
    app = create_app()
    app.state.db_pool = None
    tid = str(uuid7())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_v2 = await client.get("/api/v2/catalog/warehouses", headers={"X-Tenant-Id": tid})
        assert r_v2.status_code == 401

        r_pos = await client.post(
            "/api/posap/1.0/entity/retailstore",
            json={"name": "Store"},
            headers={"X-Tenant-Id": tid},
        )
        assert r_pos.status_code == 401

        r_mcp = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"X-Tenant-Id": tid},
        )
        assert r_mcp.status_code == 401


@pytest.mark.unit
async def test_p0_01_invalid_dev_x_tenant_id_returns_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BORMOSKLAD_ALLOW_DEV_TENANT_HEADER", "true")
    app = create_app()
    app.state.db_pool = None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/api/v2/catalog/warehouses", headers={"X-Tenant-Id": "not-a-uuid"})
        assert r.status_code == 401


@pytest.mark.unit
def test_p0_02_password_hashing_and_verification() -> None:
    hashed = hash_password("s3cr3t-password!")
    assert hashed.startswith("scrypt$")
    assert verify_password("s3cr3t-password!", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("anything", None) is False
    assert verify_password("anything", "invalid-format") is False


@pytest.mark.unit
async def test_p0_02_iam_endpoints_require_admin_key() -> None:
    app = create_app()
    app.state.db_pool = None
    tid = str(uuid7())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_create = await client.post(
            "/api/v2/iam/tenants",
            json={"slug": "acme", "name": "Acme"},
        )
        assert r_create.status_code == 401

        r_get = await client.get(f"/api/v2/iam/tenants/{tid}")
        assert r_get.status_code == 401


@pytest.mark.unit
def test_p0_03_unique_jti_per_token() -> None:
    tid = uuid7()
    t1 = issue_scoped_token(tenant_id=tid)
    t2 = issue_scoped_token(tenant_id=tid)
    c1 = verify_scoped_token(t1)
    c2 = verify_scoped_token(t2)
    assert c1.token_id != c2.token_id


@pytest.mark.unit
def test_p0_04_cost_masking_and_scope_check() -> None:
    payload = {
        "id": "123",
        "buy_price_minor": 50000,
        "positions": [
            {"assortment_id": "a1", "computed_cost_minor": 12000},
        ],
        "nested": {"inward_unit_cost_minor": 1000, "total_cost_minor": 9999},
    }
    stripped = strip_v2_cost_fields(payload)
    assert "buy_price_minor" not in stripped
    assert "computed_cost_minor" not in stripped["positions"][0]
    assert "inward_unit_cost_minor" not in stripped["nested"]
    assert "total_cost_minor" not in stripped["nested"]

    checker = require_scope("docs:write")
    limited_auth = AuthContext(
        tenant_id=uuid7(),
        actor_id=uuid7(),
        can_view_cost=False,
        scopes=("docs:read",),
        token_id="t1",
    )
    with pytest.raises(PermissionDeniedError):
        checker(limited_auth)

    admin_auth = AuthContext(
        tenant_id=uuid7(),
        actor_id=None,
        can_view_cost=True,
        scopes=("*",),
        token_id="t2",
    )
    assert checker(admin_auth) == admin_auth


@pytest.mark.unit
async def test_p0_05_injection_and_ssrf_protections() -> None:
    # 1. ClickHouse table SQLi
    exporter = ClickHouseTier3Exporter()
    with pytest.raises(BormoSkladError):
        await exporter.export_rows("sales; DROP TABLE users", [{"a": 1}])

    # 2. Content-Disposition CRLF
    assert "\r" not in sanitize_filename('upd\r\nSet-Cookie: evil=1".pdf')
    assert "\n" not in sanitize_filename("upd\nX-Test: 1.pdf")
    assert '"' not in sanitize_filename('upd".pdf')

    # 3. Webhook SSRF
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8080/hook",
        "http://[::1]:8080/hook",
        "http://10.0.0.5/hook",
        "http://localhost:8000/hook",
        "ftp://example.com/file",
    ):
        with pytest.raises(ValidationError):
            WebhookCreate(url=bad_url, action="CREATE", entity_type="demand")

    ok = WebhookCreate(
        url="https://example.com/webhooks/sklad",
        action="CREATE",
        entity_type="demand",
    )
    assert ok.url == "https://example.com/webhooks/sklad"

    # 4. Print Agent SSRF
    with pytest.raises(BormoSkladError):
        validate_printer_target("169.254.169.254", 9100)
    with pytest.raises(BormoSkladError):
        validate_printer_target("192.168.1.50", 22)
    validate_printer_target("192.168.1.50", 9100)

    # 5. CommerceML XXE / Billion Laughs
    xxe = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><root>&xxe;</root>'
    with pytest.raises(BormoSkladError):
        parse_commerceml_catalog(xxe)


@pytest.mark.unit
async def test_f1_03_webhook_dns_rebinding_and_vendor_jwt_hardening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify DNS rebinding SSRF block and malformed Vendor JWT returning PermissionDeniedError."""
    import base64
    import hashlib
    import hmac
    import json
    import socket
    from datetime import UTC, datetime

    from bormosklad.core.config import get_settings
    from bormosklad.core.errors import PermissionDeniedError
    from bormosklad.modules.integrations.vendor_api import verify_vendor_jwt_with_jti
    from bormosklad.modules.integrations.webhooks import validate_webhook_target_ip

    def fake_getaddrinfo_loopback(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo_loopback)
    with pytest.raises(ValueError, match="disallowed IP"):
        await validate_webhook_target_ip("https://rebind.example.com/hook", resolve_dns=True)

    def fake_getaddrinfo_imds(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo_imds)
    with pytest.raises(ValueError, match="disallowed IP"):
        await validate_webhook_target_ip("http://imds.example.com/hook", resolve_dns=True)

    def fake_getaddrinfo_public(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo_public)
    assert (
        await validate_webhook_target_ip("https://ok.example.com/hook", resolve_dns=True)
        == "https://ok.example.com/hook"
    )

    # Vendor JWT: invalid base64 / missing jti,tid -> PermissionDeniedError (403)
    class _DummyPool:
        pass

    secret = get_settings().vendor_jwt_secret.encode()
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    # 1. Invalid base64 in signature
    with pytest.raises(PermissionDeniedError):
        await verify_vendor_jwt_with_jti(_DummyPool(), f"{hdr}.{hdr}.%%%bad%%%")  # type: ignore[arg-type]

    # 2. Valid signature, missing jti / tid
    bad_payload = {"sub": "app1", "exp": int(datetime.now(UTC).timestamp()) + 300}
    p_b64 = base64.urlsafe_b64encode(json.dumps(bad_payload).encode()).decode().rstrip("=")
    sig = hmac.new(secret, f"{hdr}.{p_b64}".encode("ascii"), hashlib.sha256).digest()
    s_b64 = base64.urlsafe_b64encode(sig).decode().rstrip("=")
    with pytest.raises(PermissionDeniedError):
        await verify_vendor_jwt_with_jti(_DummyPool(), f"{hdr}.{p_b64}.{s_b64}")  # type: ignore[arg-type]

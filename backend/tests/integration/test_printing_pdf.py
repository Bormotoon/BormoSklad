"""Integration tests for P1-07 PDF printing (/api/v2/print and /api/remap/1.2/export)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import create_db_pool
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import OrganizationCreate
from bormosklad.modules.catalog.service import create_organization
from bormosklad.modules.docs.schemas import DocumentCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_document_pdf_printing_v2_and_remap12(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(
            pool, TenantCreate(slug=f"pdf-{uuid7().hex[:8]}", name="PDF Tenant")
        )
        try:
            org = await create_organization(pool, tenant.id, OrganizationCreate(name="OOO Print"))
            doc = await create_document(
                pool,
                tenant.id,
                DocumentCreate(
                    doc_type="demand",
                    doc_number="UPD-42",
                    organization_id=org.id,
                ),
            )
            token = issue_scoped_token(tenant_id=tenant.id, can_view_cost=True)
            headers = {"Authorization": f"Bearer {token}"}

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                for tmpl in ("upd", "torg12", "invoice", "act", "picking_list"):
                    r = await c.get(
                        f"/api/v2/documents/{doc.id}/print",
                        params={"template": tmpl},
                        headers=headers,
                    )
                    assert r.status_code == 200
                    assert r.headers["content-type"] == "application/pdf"
                    assert r.content.startswith(b"%PDF-1.4")
                    assert b"UPD-42" in r.content

                r_remap = await c.post(
                    f"/api/remap/1.2/entity/demand/{doc.id}/export",
                    params={"embeddedtemplate": "torg12"},
                    headers=headers,
                )
                assert r_remap.status_code == 200
                assert r_remap.content.startswith(b"%PDF-1.4")
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))

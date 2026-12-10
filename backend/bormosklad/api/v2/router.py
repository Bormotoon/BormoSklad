"""Combined /api/v2/ router."""

from __future__ import annotations

from fastapi import APIRouter

from bormosklad.api.v2 import (
    bridge,
    catalog,
    docs,
    finance,
    iam,
    integrations,
    inventory,
    mrp,
    retail,
)

api_v2_router = APIRouter(prefix="/api/v2")
api_v2_router.include_router(iam.router)
api_v2_router.include_router(catalog.router)
api_v2_router.include_router(docs.router)
api_v2_router.include_router(inventory.router)
api_v2_router.include_router(finance.router)
api_v2_router.include_router(finance.reporting_router)
api_v2_router.include_router(mrp.router)
api_v2_router.include_router(retail.router)
api_v2_router.include_router(integrations.router)
api_v2_router.include_router(bridge.router)

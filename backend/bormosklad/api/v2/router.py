"""Combined /api/v2/ router."""

from __future__ import annotations

from fastapi import APIRouter

from bormosklad.api.v2 import catalog, docs, iam, inventory

api_v2_router = APIRouter(prefix="/api/v2")
api_v2_router.include_router(iam.router)
api_v2_router.include_router(catalog.router)
api_v2_router.include_router(docs.router)
api_v2_router.include_router(inventory.router)

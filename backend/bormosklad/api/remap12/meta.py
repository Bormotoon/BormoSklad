"""MoySklad Remap 1.2 hypermedia `meta` and `MetaArray` builders."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode
from uuid import UUID


def build_meta(
    base_url: str,
    entity_type: str,
    entity_id: UUID | str,
    *,
    include_uuid_href: bool = True,
    permitted: bool | None = None,
) -> dict[str, Any]:
    root = base_url.rstrip("/")
    prefix = f"{root}/api/remap/1.2/entity/{entity_type}"
    meta: dict[str, Any] = {
        "href": f"{prefix}/{entity_id}",
        "metadataHref": f"{prefix}/metadata",
        "type": entity_type,
        "mediaType": "application/json",
    }
    if include_uuid_href:
        meta["uuidHref"] = f"{root}/app/#{entity_type}/edit?id={entity_id}"
    if permitted is not None:
        meta["permitted"] = permitted
    return meta


def build_meta_array(
    base_url: str,
    entity_type: str,
    *,
    size: int,
    limit: int,
    offset: int,
    extra_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    root = base_url.rstrip("/")
    base_href = f"{root}/api/remap/1.2/entity/{entity_type}"
    params = dict(extra_params or {})

    def _page_href(new_offset: int) -> str:
        q = {**params, "limit": str(limit), "offset": str(new_offset)}
        return f"{base_href}?{urlencode(q)}"

    meta: dict[str, Any] = {
        "href": _page_href(offset),
        "type": entity_type,
        "mediaType": "application/json",
        "size": size,
        "limit": limit,
        "offset": offset,
    }
    if offset + limit < size:
        meta["nextHref"] = _page_href(offset + limit)
    if offset > 0:
        meta["previousHref"] = _page_href(max(0, offset - limit))
    return meta


def extract_uuid_from_href(href: str) -> UUID:
    """Extract trailing UUID from a Remap 1.2 `meta.href` URL or raw UUID string."""
    tail = href.rstrip("/").rsplit("/", 1)[-1]
    return UUID(tail)

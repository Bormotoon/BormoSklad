"""PDF & thermal label printing service wrapping `bormosklad_core.printing`."""

from __future__ import annotations

from typing import Any, cast

import bormosklad_core
import orjson


def _strip_cost(data: Any) -> Any:
    if isinstance(data, list):
        return [_strip_cost(x) for x in cast("list[Any]", data)]
    if isinstance(data, dict):
        return {
            k: _strip_cost(v)
            for k, v in cast("dict[str, Any]", data).items()
            if k not in ("computed_cost_minor", "buy_price_minor", "buyPrice", "cost", "margin")
        }
    return data


def render_document_pdf_bytes(
    template_name: str,
    document_data: dict[str, Any],
    *,
    can_view_cost: bool = True,
) -> bytes:
    """Render a primary document PDF, enforcing `can_view_cost` masking."""
    sanitized = document_data if can_view_cost else _strip_cost(document_data)
    data_json = orjson.dumps(sanitized, default=str).decode("utf-8")
    return bytes(bormosklad_core.render_document_pdf(template_name, data_json))

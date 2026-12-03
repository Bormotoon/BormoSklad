"""Lightweight Print Agent for sending raw ZPL II / TSPL payloads to thermal printers."""

from __future__ import annotations

import asyncio
from typing import Literal

import bormosklad_core


def generate_thermal_label(
    *,
    lang: Literal["zpl", "tspl"] = "zpl",
    title: str,
    barcode_data: str,
    price_text: str = "",
    barcode_type: Literal["datamatrix", "gs1_128", "ean13", "price_tag"] = "datamatrix",
    dpi: int = 203,
    width_mm: int = 58,
    height_mm: int = 40,
) -> str:
    if lang == "tspl":
        return bormosklad_core.build_tspl_label(
            title,
            barcode_data,
            price_text=price_text,
            barcode_type=barcode_type,
            dpi=dpi,
            width_mm=width_mm,
            height_mm=height_mm,
        )
    return bormosklad_core.build_zpl_label(
        title,
        barcode_data,
        price_text=price_text,
        barcode_type=barcode_type,
        dpi=dpi,
        width_mm=width_mm,
        height_mm=height_mm,
    )


async def send_raw_to_printer(
    host: str,
    port: int,
    payload: str,
    *,
    timeout_sec: float = 3.0,
) -> int:
    """Send raw ZPL/TSPL bytes to a network thermal printer (TCP port 9100)."""
    data = payload.encode("utf-8")
    _, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port),
        timeout=timeout_sec,
    )
    try:
        writer.write(data)
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()
    return len(data)

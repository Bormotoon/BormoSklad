"""Lightweight Print Agent for sending raw ZPL II / TSPL payloads to thermal printers."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Literal

import bormosklad_core

from bormosklad.core.errors import BormoSkladError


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


def _is_disallowed_printer_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified


def validate_printer_target(
    host: str,
    port: int,
    *,
    allowed_ports: tuple[int, ...] = (9100,),
) -> None:
    """Validate thermal printer host and port to prevent SSRF/port scanning."""
    if port not in allowed_ports:
        raise BormoSkladError(f"Disallowed printer port: {port}", code=4021)
    cleaned = host.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise BormoSkladError("Invalid printer host", code=4021)
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        if cleaned.lower() in {"localhost", "localhost.localdomain"}:
            raise BormoSkladError("Loopback printer host is disallowed", code=4021) from None
        return
    if _is_disallowed_printer_ip(ip):
        raise BormoSkladError(f"Disallowed printer IP address: {cleaned}", code=4021)


async def send_raw_to_printer(
    host: str,
    port: int,
    payload: str,
    *,
    timeout_sec: float = 3.0,
) -> int:
    """Send raw ZPL/TSPL bytes to a network thermal printer (TCP port 9100)."""
    validate_printer_target(host, port)
    cleaned = host.strip()
    connect_host: str | None = None
    try:
        ip = ipaddress.ip_address(cleaned)
        if _is_disallowed_printer_ip(ip):
            raise BormoSkladError(f"Disallowed printer IP address: {cleaned}", code=4021)
        connect_host = str(ip)
    except ValueError:
        infos = await asyncio.to_thread(socket.getaddrinfo, cleaned, port, type=socket.SOCK_STREAM)
        for info in infos:
            addr_raw = str(info[4][0]).split("%", 1)[0]
            resolved_ip = ipaddress.ip_address(addr_raw)
            if _is_disallowed_printer_ip(resolved_ip):
                raise BormoSkladError(
                    f"Printer host {cleaned!r} resolves to disallowed IP {resolved_ip}",
                    code=4021,
                ) from None
            if connect_host is None:
                connect_host = str(resolved_ip)
    if connect_host is None:
        raise BormoSkladError(f"Printer host {cleaned!r} did not resolve", code=4021)
    data = payload.encode("utf-8")
    _, writer = await asyncio.wait_for(
        asyncio.open_connection(connect_host, port),
        timeout=timeout_sec,
    )
    try:
        writer.write(data)
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()
    return len(data)

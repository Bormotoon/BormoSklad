"""Symmetric authenticated encryption (SHA-256 CTR + HMAC-SHA256) for stored secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from typing import Any, cast

from bormosklad.core.config import get_settings

_TOKEN_PREFIX = "v1:"  # noqa: S105


def _derive_keys(key_material: str) -> tuple[bytes, bytes]:
    km = key_material.encode("utf-8")
    enc_key = hmac.new(km, b"bormosklad-creds-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(km, b"bormosklad-creds-mac-v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    total = 0
    while total < length:
        blk = hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        blocks.append(blk)
        total += len(blk)
        counter += 1
    return b"".join(blocks)[:length]


def _xor_bytes(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream, strict=True))


def _resolve_key_material(key_material: str | None = None) -> str:
    if key_material is not None:
        return key_material
    settings = get_settings()
    return settings.credentials_key or settings.secret_key


def encrypt_credentials(
    data: dict[str, Any],
    *,
    key_material: str | None = None,
) -> dict[str, Any]:
    """Encrypt a credentials dict into `{"_encrypted": "v1:<base64>"}`."""
    if not data:
        return {}
    km = _resolve_key_material(key_material)
    enc_key, mac_key = _derive_keys(km)
    plaintext = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    nonce = secrets.token_bytes(16)
    ciphertext = _xor_bytes(plaintext, _keystream(enc_key, nonce, len(plaintext)))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    token = _TOKEN_PREFIX + base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return {"_encrypted": token}


def decrypt_credentials(
    raw: dict[str, Any] | None,
    *,
    key_material: str | None = None,
) -> dict[str, Any]:
    """Decrypt an encrypted credentials envelope, or return legacy plaintext dict as-is."""
    if not raw:
        return {}
    enc_val = raw.get("_encrypted")
    if not isinstance(enc_val, str):
        return dict(raw)
    if not enc_val.startswith(_TOKEN_PREFIX):
        raise ValueError("Unsupported encrypted credentials version")
    blob = base64.urlsafe_b64decode(enc_val.removeprefix(_TOKEN_PREFIX).encode("ascii"))
    if len(blob) < 48:
        raise ValueError("Truncated encrypted credentials payload")
    nonce = blob[:16]
    tag = blob[-32:]
    ciphertext = blob[16:-32]
    km = _resolve_key_material(key_material)
    enc_key, mac_key = _derive_keys(km)
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Credentials integrity check failed")
    plaintext = _xor_bytes(ciphertext, _keystream(enc_key, nonce, len(ciphertext)))
    loaded = json.loads(plaintext.decode("utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("Decrypted credentials must be a JSON object")
    return cast("dict[str, Any]", loaded)

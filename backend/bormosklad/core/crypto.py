"""Symmetric authenticated encryption (AES-256-GCM with AAD & key rotation) for secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from typing import Any, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from bormosklad.core.config import get_settings

_V1_PREFIX = "v1:"
_V2_PREFIX = "v2:"
_GCM_NONCE_LEN = 12


def _derive_v1_keys(key_material: str) -> tuple[bytes, bytes]:
    km = key_material.encode("utf-8")
    enc_key = hmac.new(km, b"bormosklad-creds-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(km, b"bormosklad-creds-mac-v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _v1_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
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


def _derive_v2_key(key_material: str) -> tuple[str, bytes]:
    key_bytes = hashlib.sha256(key_material.encode("utf-8")).digest()
    key_id = hashlib.sha256(key_bytes).hexdigest()[:8]
    return key_id, key_bytes


def _resolve_key_material(key_material: str | None = None) -> str:
    if key_material is not None:
        return key_material
    settings = get_settings()
    return settings.credentials_key or settings.secret_key


def _candidate_keys(
    key_material: str | None = None,
    fallback_keys: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    primary = _resolve_key_material(key_material)
    keys = [primary]
    if fallback_keys is not None:
        keys.extend(k.strip() for k in fallback_keys if k and k.strip())
    elif key_material is None:
        raw_fb = get_settings().credentials_fallback_keys
        if raw_fb:
            keys.extend(k.strip() for k in raw_fb.split(",") if k.strip())
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def encrypt_credentials(
    data: dict[str, Any],
    *,
    key_material: str | None = None,
    aad: bytes = b"",
) -> dict[str, Any]:
    """Encrypt a credentials dict into `{"_encrypted": "v2:<key_id>:<b64>"}` using AES-256-GCM."""
    if not data:
        return {}
    km = _resolve_key_material(key_material)
    key_id, key_bytes = _derive_v2_key(km)
    plaintext = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    nonce = secrets.token_bytes(_GCM_NONCE_LEN)
    ct_and_tag = AESGCM(key_bytes).encrypt(nonce, plaintext, aad or None)
    b64_blob = base64.urlsafe_b64encode(nonce + ct_and_tag).decode("ascii")
    return {"_encrypted": f"{_V2_PREFIX}{key_id}:{b64_blob}"}


def _decrypt_v1(enc_val: str, candidates: list[str]) -> dict[str, Any]:
    blob = base64.urlsafe_b64decode(enc_val.removeprefix(_V1_PREFIX).encode("ascii"))
    if len(blob) < 48:
        raise ValueError("Truncated encrypted credentials payload")
    nonce = blob[:16]
    tag = blob[-32:]
    ciphertext = blob[16:-32]
    for km in candidates:
        enc_key, mac_key = _derive_v1_keys(km)
        expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
        if hmac.compare_digest(tag, expected_tag):
            plaintext = _xor_bytes(ciphertext, _v1_keystream(enc_key, nonce, len(ciphertext)))
            loaded = json.loads(plaintext.decode("utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("Decrypted credentials must be a JSON object")
            return cast("dict[str, Any]", loaded)
    raise ValueError("Credentials integrity check failed")


def decrypt_credentials(
    raw: dict[str, Any] | None,
    *,
    key_material: str | None = None,
    fallback_keys: list[str] | tuple[str, ...] | None = None,
    aad: bytes = b"",
) -> dict[str, Any]:
    """Decrypt a `v2:` (AES-256-GCM) or legacy `v1:` credentials envelope."""
    if not raw:
        return {}
    enc_val = raw.get("_encrypted")
    if not isinstance(enc_val, str):
        return dict(raw)
    candidates = _candidate_keys(key_material, fallback_keys)
    if enc_val.startswith(_V1_PREFIX):
        return _decrypt_v1(enc_val, candidates)
    if not enc_val.startswith(_V2_PREFIX):
        raise ValueError("Unsupported encrypted credentials version")
    body = enc_val.removeprefix(_V2_PREFIX)
    if ":" not in body:
        raise ValueError("Malformed v2 encrypted credentials envelope")
    _key_id, b64_blob = body.split(":", 1)
    blob = base64.urlsafe_b64decode(b64_blob.encode("ascii"))
    if len(blob) < _GCM_NONCE_LEN + 16:
        raise ValueError("Truncated encrypted credentials payload")
    nonce = blob[:_GCM_NONCE_LEN]
    ct_and_tag = blob[_GCM_NONCE_LEN:]
    # Prefer matching key_id first, then try remaining candidates
    ordered = sorted(
        candidates,
        key=lambda km: 0 if _derive_v2_key(km)[0] == _key_id else 1,
    )
    for km in ordered:
        _, key_bytes = _derive_v2_key(km)
        try:
            plaintext = AESGCM(key_bytes).decrypt(nonce, ct_and_tag, aad or None)
        except InvalidTag:
            continue
        loaded = json.loads(plaintext.decode("utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("Decrypted credentials must be a JSON object")
        return cast("dict[str, Any]", loaded)
    raise ValueError("Credentials integrity check failed")

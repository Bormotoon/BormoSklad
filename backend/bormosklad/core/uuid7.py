"""Monotonic UUIDv7 (RFC 9562) generator for time-ordered PostgreSQL primary keys."""

from __future__ import annotations

import secrets
import threading
import time
from uuid import UUID

_lock = threading.Lock()
_last_ms: int = 0
_last_seq: int = 0


def uuid7() -> UUID:
    """Generate a strictly monotonic RFC 9562 UUIDv7.

    Layout (128 bits):
    - 48 bits: Unix timestamp in milliseconds
    -  4 bits: version = 0b0111 (7)
    - 12 bits: monotonic sequence / random sub-millisecond counter
    -  2 bits: variant = 0b10 (RFC 4122 / 9562)
    - 62 bits: cryptographically random bits
    """
    global _last_ms, _last_seq

    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            # Leave headroom in the 12-bit counter for bursts within the same millisecond.
            _last_seq = secrets.randbits(11)
        else:
            _last_seq += 1
            if _last_seq >= 4096:
                _last_ms += 1
                _last_seq = 0

        ts_ms = _last_ms & ((1 << 48) - 1)
        seq = _last_seq & 0x0FFF

    rand_b = secrets.randbits(62)
    value = (ts_ms << 80) | (0x7 << 76) | (seq << 64) | (0b10 << 62) | rand_b
    return UUID(int=value)

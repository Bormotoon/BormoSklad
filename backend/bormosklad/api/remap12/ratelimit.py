"""Per-token sliding-window Rate Limiter with MoySklad X-Lognex-* headers."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int
    retry_interval_ms: int
    retry_after_ms: int


class TokenRateLimiter:
    """In-memory per-token rate limiter (default 45 req / 3000 ms, MoySklad-compatible)."""

    def __init__(self, *, limit: int = 45, window_ms: int = 3_000) -> None:
        self.limit = limit
        self.window_ms = window_ms
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[int]] = defaultdict(deque)
        self._check_count = 0
        self._last_prune_ms = 0

    def check(self, token_id: str) -> RateLimitDecision:
        now_ms = int(time.monotonic() * 1000)
        cutoff = now_ms - self.window_ms

        with self._lock:
            self._check_count += 1
            if self._check_count % 256 == 0 or (
                len(self._buckets) > 1000 and now_ms - self._last_prune_ms >= self.window_ms
            ):
                stale_keys = [
                    k
                    for k, dq in self._buckets.items()
                    if k != token_id and (not dq or dq[-1] <= cutoff)
                ]
                for k in stale_keys:
                    del self._buckets[k]
                self._last_prune_ms = now_ms

            q = self._buckets[token_id]
            while q and q[0] <= cutoff:
                q.popleft()

            if len(q) >= self.limit:
                oldest = q[0]
                retry_after = max(1, (oldest + self.window_ms) - now_ms)
                return RateLimitDecision(
                    allowed=False,
                    limit=self.limit,
                    remaining=0,
                    reset_ms=retry_after,
                    retry_interval_ms=self.window_ms,
                    retry_after_ms=retry_after,
                )

            q.append(now_ms)
            remaining = max(0, self.limit - len(q))
            reset_ms = max(1, (q[0] + self.window_ms) - now_ms) if q else self.window_ms
            return RateLimitDecision(
                allowed=True,
                limit=self.limit,
                remaining=remaining,
                reset_ms=reset_ms,
                retry_interval_ms=self.window_ms,
                retry_after_ms=0,
            )

    def headers(self, decision: RateLimitDecision) -> dict[str, str]:
        h = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-Lognex-Reset": str(decision.reset_ms),
            "X-Lognex-Retry-TimeInterval": str(decision.retry_interval_ms),
        }
        if not decision.allowed:
            h["X-Lognex-Retry-After"] = str(decision.retry_after_ms)
        return h


default_rate_limiter = TokenRateLimiter()

"""Per-token sliding-window & PostgreSQL distributed Rate Limiter (MoySklad X-Lognex-*)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int
    retry_interval_ms: int
    retry_after_ms: int


class TokenRateLimiter:
    """Per-token rate limiter with bounded LRU in-memory fallback and PG18 UNLOGGED backend."""

    def __init__(
        self,
        *,
        limit: int = 45,
        window_ms: int = 3_000,
        max_buckets: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window_ms = window_ms
        self.max_buckets = max_buckets
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[int]] = OrderedDict()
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

            existing_q = self._buckets.get(token_id)
            if existing_q is None:
                while len(self._buckets) >= self.max_buckets:
                    self._buckets.popitem(last=False)
                q: deque[int] = deque()
                self._buckets[token_id] = q
            else:
                q = existing_q
                self._buckets.move_to_end(token_id)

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

    async def check_db(
        self,
        pool: AsyncConnectionPool[AsyncConnection],
        bucket_key: str,
    ) -> RateLimitDecision:
        """Atomically enforce the rate limit across all workers/pods via `rate_limit_buckets`."""
        now_ms = int(time.time() * 1000)
        window_ms = self.window_ms
        async with pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                INSERT INTO rate_limit_buckets (bucket_key, window_start_ms, req_count, expires_at)
                VALUES (%s, %s, 1, to_timestamp((%s + %s) / 1000.0))
                ON CONFLICT (bucket_key) DO UPDATE
                SET window_start_ms = CASE
                        WHEN rate_limit_buckets.window_start_ms + %s <= %s THEN %s
                        ELSE rate_limit_buckets.window_start_ms
                    END,
                    req_count = CASE
                        WHEN rate_limit_buckets.window_start_ms + %s <= %s THEN 1
                        ELSE rate_limit_buckets.req_count + 1
                    END,
                    expires_at = CASE
                        WHEN rate_limit_buckets.window_start_ms + %s <= %s
                            THEN to_timestamp((%s + %s) / 1000.0)
                        ELSE rate_limit_buckets.expires_at
                    END
                RETURNING window_start_ms, req_count
                """,
                (
                    bucket_key,
                    now_ms,
                    now_ms,
                    window_ms,
                    window_ms,
                    now_ms,
                    now_ms,
                    window_ms,
                    now_ms,
                    window_ms,
                    now_ms,
                    now_ms,
                    window_ms,
                ),
            )
            row = await cur.fetchone()
        assert row is not None
        win_start = int(row[0])
        req_count = int(row[1])
        reset_ms = max(1, (win_start + window_ms) - now_ms)
        if req_count > self.limit:
            return RateLimitDecision(
                allowed=False,
                limit=self.limit,
                remaining=0,
                reset_ms=reset_ms,
                retry_interval_ms=window_ms,
                retry_after_ms=reset_ms,
            )
        return RateLimitDecision(
            allowed=True,
            limit=self.limit,
            remaining=max(0, self.limit - req_count),
            reset_ms=reset_ms,
            retry_interval_ms=window_ms,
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

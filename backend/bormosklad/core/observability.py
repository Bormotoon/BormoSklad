"""Prometheus metrics & PII/token-sanitized structured logging for production readiness."""

from __future__ import annotations

import os
import threading
from typing import Any, cast

_REDACTED = "***REDACTED***"
_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "access_token",
        "refresh_token",
        "token",
        "password",
        "password_hash",
        "secret",
        "secret_key",
        "client_secret",
        "api_key",
        "x-api-key",
        "x-admin-api-key",
        "cookie",
        "credentials_json",
        "inn",
        "phone",
        "email",
    }
)


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, dict):
        return sanitize_log_record(cast("dict[str, Any]", val))
    if isinstance(val, list):
        return [_sanitize_value(item) for item in cast("list[Any]", val)]
    if isinstance(val, tuple):
        return tuple(_sanitize_value(item) for item in cast("tuple[Any, ...]", val))
    return val


def sanitize_log_record(record: dict[str, Any]) -> dict[str, Any]:
    """Strip tokens and PII from structured log records."""
    out: dict[str, Any] = {}
    for k, v in record.items():
        if k.lower() in _SENSITIVE_KEYS:
            out[k] = _REDACTED
        else:
            out[k] = _sanitize_value(v)
    return out


class MetricsRegistry:
    """Thread-safe lightweight Prometheus text-format metrics collector."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.http_429_total: int = 0
        self.doc_posting_count: int = 0
        self.doc_posting_sum_ms: int = 0
        self.repost_sku_count: int = 0
        self.repost_sku_sum_ms: int = 0

    def inc_429(self) -> None:
        with self._lock:
            self.http_429_total += 1

    def observe_doc_posting_ms(self, elapsed_ms: int) -> None:
        with self._lock:
            self.doc_posting_count += 1
            self.doc_posting_sum_ms += elapsed_ms

    def observe_repost_sku_ms(self, elapsed_ms: int) -> None:
        with self._lock:
            self.repost_sku_count += 1
            self.repost_sku_sum_ms += elapsed_ms

    def render_prometheus(
        self,
        *,
        procrastinate_depth: int = 0,
        sync_lag_count: int = 0,
    ) -> str:
        rss_bytes = _read_rss_bytes()
        with self._lock:
            lines = [
                "# HELP bormosklad_http_429_total Total HTTP 429 rate-limit responses.",
                "# TYPE bormosklad_http_429_total counter",
                f"bormosklad_http_429_total {self.http_429_total}",
                "# HELP bormosklad_doc_posting_count Total documents posted.",
                "# TYPE bormosklad_doc_posting_count counter",
                f"bormosklad_doc_posting_count {self.doc_posting_count}",
                "# HELP bormosklad_doc_posting_sum_ms Total document posting time (ms).",
                "# TYPE bormosklad_doc_posting_sum_ms counter",
                f"bormosklad_doc_posting_sum_ms {self.doc_posting_sum_ms}",
                "# HELP bormosklad_repost_sku_count Total repost_sku executions.",
                "# TYPE bormosklad_repost_sku_count counter",
                f"bormosklad_repost_sku_count {self.repost_sku_count}",
                "# HELP bormosklad_repost_sku_sum_ms Total repost_sku execution time (ms).",
                "# TYPE bormosklad_repost_sku_sum_ms counter",
                f"bormosklad_repost_sku_sum_ms {self.repost_sku_sum_ms}",
                "# HELP bormosklad_procrastinate_queue_depth Pending Procrastinate jobs.",
                "# TYPE bormosklad_procrastinate_queue_depth gauge",
                f"bormosklad_procrastinate_queue_depth {procrastinate_depth}",
                "# HELP bormosklad_stock_sync_lag_count Dirty marketplace sync rows.",
                "# TYPE bormosklad_stock_sync_lag_count gauge",
                f"bormosklad_stock_sync_lag_count {sync_lag_count}",
                "# HELP bormosklad_worker_rss_bytes Process resident set size in bytes.",
                "# TYPE bormosklad_worker_rss_bytes gauge",
                f"bormosklad_worker_rss_bytes {rss_bytes}",
            ]
        return "\n".join(lines) + "\n"


def _read_rss_bytes() -> int:
    try:
        with open("/proc/self/statm", encoding="utf-8") as fh:
            pages = int(fh.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        return 0


metrics_registry = MetricsRegistry()

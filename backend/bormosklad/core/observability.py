"""Prometheus metrics & PII/token-sanitized structured logging for production readiness."""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, cast

import structlog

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

_HISTOGRAM_BUCKETS_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000)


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


def _structlog_sanitize_processor(
    _logger: Any, _method_name: str, event_dict: Any
) -> dict[str, Any]:
    return sanitize_log_record(dict(event_dict))


def configure_logging(*, env: str = "development", log_level: str = "INFO") -> None:
    """Configure structlog with runtime secret/PII sanitization."""
    level_num = getattr(logging, log_level.upper(), logging.INFO)
    renderer: Any = (
        structlog.processors.JSONRenderer()
        if env not in ("development", "test")
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _structlog_sanitize_processor,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level_num),
        cache_logger_on_first_use=False,
    )


def _escape_prom_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsRegistry:
    """Thread-safe Prometheus text-format collector with histograms and multiprocess merge."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.http_429_total: int = 0
        self.doc_posting_count: int = 0
        self.doc_posting_sum_ms: int = 0
        self.doc_posting_buckets: list[int] = [0] * len(_HISTOGRAM_BUCKETS_MS)
        self.repost_sku_count: int = 0
        self.repost_sku_sum_ms: int = 0
        self.http_requests_total: dict[tuple[str, str, str], int] = {}
        self.worker_tasks_total: dict[tuple[str, str], int] = {}
        self.http_duration_count: int = 0
        self.http_duration_sum_ms: int = 0
        self.http_duration_buckets: list[int] = [0] * len(_HISTOGRAM_BUCKETS_MS)
        self._last_flush_mono: float = 0.0

    def inc_429(self) -> None:
        with self._lock:
            self.http_429_total += 1
        self._maybe_flush_multiprocess_snapshot()

    def inc_worker_task(self, task_name: str, status: str) -> None:
        key = (task_name, status)
        with self._lock:
            self.worker_tasks_total[key] = self.worker_tasks_total.get(key, 0) + 1
        self._maybe_flush_multiprocess_snapshot()

    def observe_doc_posting_ms(self, elapsed_ms: int) -> None:
        with self._lock:
            self.doc_posting_count += 1
            self.doc_posting_sum_ms += elapsed_ms
            for i, bound in enumerate(_HISTOGRAM_BUCKETS_MS):
                if elapsed_ms <= bound:
                    self.doc_posting_buckets[i] += 1
        self._maybe_flush_multiprocess_snapshot()

    def observe_repost_sku_ms(self, elapsed_ms: int) -> None:
        with self._lock:
            self.repost_sku_count += 1
            self.repost_sku_sum_ms += elapsed_ms
        self._maybe_flush_multiprocess_snapshot()

    def observe_http_request(
        self, method: str, route: str, status_code: int, elapsed_ms: int
    ) -> None:
        status_class = f"{status_code // 100}xx"
        key = (method.upper(), route, status_class)
        with self._lock:
            self.http_requests_total[key] = self.http_requests_total.get(key, 0) + 1
            self.http_duration_count += 1
            self.http_duration_sum_ms += elapsed_ms
            for i, bound in enumerate(_HISTOGRAM_BUCKETS_MS):
                if elapsed_ms <= bound:
                    self.http_duration_buckets[i] += 1
        self._maybe_flush_multiprocess_snapshot()

    def _snapshot_dict_locked(self) -> dict[str, Any]:
        return {
            "http_429_total": self.http_429_total,
            "doc_posting_count": self.doc_posting_count,
            "doc_posting_sum_ms": self.doc_posting_sum_ms,
            "doc_posting_buckets": list(self.doc_posting_buckets),
            "repost_sku_count": self.repost_sku_count,
            "repost_sku_sum_ms": self.repost_sku_sum_ms,
            "http_duration_count": self.http_duration_count,
            "http_duration_sum_ms": self.http_duration_sum_ms,
            "http_duration_buckets": list(self.http_duration_buckets),
            "http_requests_total": {
                f"{m}\t{r}\t{s}": c for (m, r, s), c in self.http_requests_total.items()
            },
            "worker_tasks_total": {
                f"{t}\t{st}": c for (t, st), c in self.worker_tasks_total.items()
            },
        }

    def _maybe_flush_multiprocess_snapshot(self, *, force: bool = False) -> None:
        mp_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR", "").strip()
        if not mp_dir:
            return
        import json
        import time
        from pathlib import Path

        now_mono = time.monotonic()
        if not force and (now_mono - self._last_flush_mono) < 1.0:
            return
        try:
            root = Path(mp_dir)
            root.mkdir(parents=True, exist_ok=True)
            with self._lock:
                data = self._snapshot_dict_locked()
                self._last_flush_mono = now_mono
            pid = os.getpid()
            tmp = root / f"metrics_{pid}.json.tmp"
            dst = root / f"metrics_{pid}.json"
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(dst)
        except Exception:
            return

    def _merged_snapshot(self) -> dict[str, Any]:
        self._maybe_flush_multiprocess_snapshot(force=True)
        mp_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR", "").strip()
        if not mp_dir:
            with self._lock:
                return self._snapshot_dict_locked()
        import json
        from pathlib import Path

        root = Path(mp_dir)
        merged: dict[str, Any] = {
            "http_429_total": 0,
            "doc_posting_count": 0,
            "doc_posting_sum_ms": 0,
            "doc_posting_buckets": [0] * len(_HISTOGRAM_BUCKETS_MS),
            "repost_sku_count": 0,
            "repost_sku_sum_ms": 0,
            "http_duration_count": 0,
            "http_duration_sum_ms": 0,
            "http_duration_buckets": [0] * len(_HISTOGRAM_BUCKETS_MS),
            "http_requests_total": {},
            "worker_tasks_total": {},
        }
        files = sorted(root.glob("metrics_*.json")) if root.is_dir() else []
        if not files:
            with self._lock:
                return self._snapshot_dict_locked()
        for fpath in files:
            try:
                snap = json.loads(fpath.read_text(encoding="utf-8"))
            except Exception:  # noqa: S112
                continue
            for k in (
                "http_429_total",
                "doc_posting_count",
                "doc_posting_sum_ms",
                "repost_sku_count",
                "repost_sku_sum_ms",
                "http_duration_count",
                "http_duration_sum_ms",
            ):
                merged[k] += int(snap.get(k, 0))
            for bk in ("doc_posting_buckets", "http_duration_buckets"):
                arr = snap.get(bk, [])
                for i in range(min(len(_HISTOGRAM_BUCKETS_MS), len(arr))):
                    merged[bk][i] += int(arr[i])
            for mk in ("http_requests_total", "worker_tasks_total"):
                raw_map = cast("dict[Any, Any]", snap.get(mk) or {})
                for lbl, cnt in raw_map.items():
                    key = str(lbl)
                    merged[mk][key] = merged[mk].get(key, 0) + int(cnt)
        return merged

    def render_prometheus(
        self,
        *,
        procrastinate_depth: int = 0,
        sync_lag_count: int = 0,
        db_pool_size: int = 0,
        db_pool_available: int = 0,
        db_pool_waiting: int = 0,
    ) -> str:
        rss_bytes = _read_rss_bytes()
        snap = self._merged_snapshot()
        lines = [
            "# HELP bormosklad_http_429_total Total HTTP 429 rate-limit responses.",
            "# TYPE bormosklad_http_429_total counter",
            f"bormosklad_http_429_total {snap['http_429_total']}",
            "# HELP bormosklad_doc_posting_duration_ms Posting latency histogram (ms).",
            "# TYPE bormosklad_doc_posting_duration_ms histogram",
        ]
        for bound, count in zip(_HISTOGRAM_BUCKETS_MS, snap["doc_posting_buckets"], strict=True):
            lines.append(f'bormosklad_doc_posting_duration_ms_bucket{{le="{bound}"}} {count}')
        lines.extend(
            [
                'bormosklad_doc_posting_duration_ms_bucket{le="+Inf"} '
                f"{snap['doc_posting_count']}",
                f"bormosklad_doc_posting_duration_ms_sum {snap['doc_posting_sum_ms']}",
                f"bormosklad_doc_posting_duration_ms_count {snap['doc_posting_count']}",
                "# HELP bormosklad_http_request_duration_ms HTTP latency histogram (ms).",
                "# TYPE bormosklad_http_request_duration_ms histogram",
            ]
        )
        for bound, count in zip(_HISTOGRAM_BUCKETS_MS, snap["http_duration_buckets"], strict=True):
            lines.append(f'bormosklad_http_request_duration_ms_bucket{{le="{bound}"}} {count}')
        lines.extend(
            [
                'bormosklad_http_request_duration_ms_bucket{le="+Inf"} '
                f"{snap['http_duration_count']}",
                f"bormosklad_http_request_duration_ms_sum {snap['http_duration_sum_ms']}",
                f"bormosklad_http_request_duration_ms_count {snap['http_duration_count']}",
                "# HELP bormosklad_doc_posting_count Total documents posted.",
                "# TYPE bormosklad_doc_posting_count counter",
                f"bormosklad_doc_posting_count {snap['doc_posting_count']}",
                "# HELP bormosklad_doc_posting_sum_ms Total document posting time (ms).",
                "# TYPE bormosklad_doc_posting_sum_ms counter",
                f"bormosklad_doc_posting_sum_ms {snap['doc_posting_sum_ms']}",
                "# HELP bormosklad_repost_sku_count Total repost_sku executions.",
                "# TYPE bormosklad_repost_sku_count counter",
                f"bormosklad_repost_sku_count {snap['repost_sku_count']}",
                "# HELP bormosklad_repost_sku_sum_ms Total repost_sku execution time (ms).",
                "# TYPE bormosklad_repost_sku_sum_ms counter",
                f"bormosklad_repost_sku_sum_ms {snap['repost_sku_sum_ms']}",
                "# HELP bormosklad_procrastinate_queue_depth Pending Procrastinate jobs.",
                "# TYPE bormosklad_procrastinate_queue_depth gauge",
                f"bormosklad_procrastinate_queue_depth {procrastinate_depth}",
                "# HELP bormosklad_stock_sync_lag_count Dirty marketplace sync rows.",
                "# TYPE bormosklad_stock_sync_lag_count gauge",
                f"bormosklad_stock_sync_lag_count {sync_lag_count}",
                "# HELP bormosklad_db_pool_size PostgreSQL pool total size.",
                "# TYPE bormosklad_db_pool_size gauge",
                f"bormosklad_db_pool_size {db_pool_size}",
                "# HELP bormosklad_db_pool_available PostgreSQL pool available connections.",
                "# TYPE bormosklad_db_pool_available gauge",
                f"bormosklad_db_pool_available {db_pool_available}",
                "# HELP bormosklad_db_pool_waiting PostgreSQL pool waiting requests.",
                "# TYPE bormosklad_db_pool_waiting gauge",
                f"bormosklad_db_pool_waiting {db_pool_waiting}",
                "# HELP bormosklad_worker_rss_bytes Process resident set size in bytes.",
                "# TYPE bormosklad_worker_rss_bytes gauge",
                f"bormosklad_worker_rss_bytes {rss_bytes}",
            ]
        )
        http_reqs: dict[str, int] = snap["http_requests_total"]
        if http_reqs:
            lines.append("# HELP bormosklad_http_requests_total Total HTTP requests by route.")
            lines.append("# TYPE bormosklad_http_requests_total counter")
            for raw_key, cnt in sorted(http_reqs.items()):
                parts = raw_key.split("\t", 2)
                if len(parts) != 3:
                    continue
                method, route, sc = (_escape_prom_label(p) for p in parts)
                lines.append(
                    "bormosklad_http_requests_total"
                    f'{{method="{method}",route="{route}",status="{sc}"}} {cnt}'
                )
        wt_reqs: dict[str, int] = snap["worker_tasks_total"]
        if wt_reqs:
            lines.append("# HELP bormosklad_worker_tasks_total Total Procrastinate tasks run.")
            lines.append("# TYPE bormosklad_worker_tasks_total counter")
            for raw_key, cnt in sorted(wt_reqs.items()):
                parts = raw_key.split("\t", 1)
                if len(parts) != 2:
                    continue
                tname, st = (_escape_prom_label(p) for p in parts)
                lines.append(f'bormosklad_worker_tasks_total{{task="{tname}",status="{st}"}} {cnt}')
        return "\n".join(lines) + "\n"


def _read_rss_bytes() -> int:
    try:
        with open("/proc/self/statm", encoding="utf-8") as fh:
            pages = int(fh.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        return 0


metrics_registry = MetricsRegistry()

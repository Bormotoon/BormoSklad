# =============================================================================
# BormoSklad Multi-Stage Dockerfile (Python 3.13 + Rust PyO3/Maturin + Granian)
# Single image runs `api` (Granian), `worker` (Procrastinate), and `migrate`.
# =============================================================================

# --- Stage 1: Build native Rust extension wheel (bormosklad-core) ---
FROM rust:1.92.0-slim-bookworm AS rust-builder
COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/
WORKDIR /build
RUN uv python install 3.13
COPY Cargo.toml Cargo.lock ./
COPY crates/bormosklad-core ./crates/bormosklad-core
COPY apps/pos/src-tauri/Cargo.toml ./apps/pos/src-tauri/Cargo.toml
RUN mkdir -p apps/pos/src-tauri/src && touch apps/pos/src-tauri/src/lib.rs \
    && uvx --from maturin==1.8.3 maturin build --release -m crates/bormosklad-core/Cargo.toml --interpreter "$(uv python find 3.13)" --out /wheels

# --- Stage 2: Build Python virtualenv strictly from uv.lock ---
FROM python:3.13.3-slim-bookworm AS py-builder
COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
COPY backend ./backend
COPY crates/bormosklad-core/pyproject.toml ./crates/bormosklad-core/pyproject.toml
COPY --from=rust-builder /wheels /wheels

RUN uv sync --frozen --no-dev --no-editable --no-install-project --no-install-package bormosklad-core \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl .

# --- Stage 3: Minimal non-root production runtime ---
FROM python:3.13.3-slim-bookworm AS runtime
WORKDIR /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 \
    BORMOSKLAD_ENV=production

RUN useradd --create-home --shell /bin/bash bormosklad
COPY --from=py-builder --chown=bormosklad:bormosklad /app/.venv /app/.venv
COPY --chown=bormosklad:bormosklad migrations /app/migrations

USER bormosklad
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2)"]

CMD ["granian", "--interface", "asgi", "bormosklad.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]

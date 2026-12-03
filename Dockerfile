# =============================================================================
# BormoSklad Multi-Stage Dockerfile (Python 3.13 + Rust PyO3/Maturin + Granian)
# Single image runs both `api` (Granian) and `worker` (Procrastinate).
# =============================================================================

# --- Stage 1: Build native Rust extension wheel (bormosklad-core) ---
FROM ghcr.io/pyo3/maturin:latest AS rust-builder
WORKDIR /build
COPY Cargo.toml Cargo.lock* ./
COPY crates/bormosklad-core ./crates/bormosklad-core
COPY apps/pos/src-tauri ./apps/pos/src-tauri
RUN maturin build --release -m crates/bormosklad-core/Cargo.toml --interpreter python3.13 --out /wheels

# --- Stage 2: Build Python virtualenv via uv ---
FROM python:3.13-slim AS py-builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock* README.md ./
COPY backend ./backend
COPY --from=rust-builder /wheels /wheels

RUN uv venv /app/.venv \
    && uv pip install --python /app/.venv/bin/python \
        fastapi granian httpx orjson procrastinate "psycopg[binary,pool]" \
        pydantic pydantic-settings sqlalchemy structlog defusedxml \
    && uv pip install --python /app/.venv/bin/python /wheels/*.whl \
    && uv pip install --python /app/.venv/bin/python --no-deps -e .

# --- Stage 3: Minimal production runtime ---
FROM python:3.13-slim AS runtime
WORKDIR /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 \
    BORMOSKLAD_ENV=production

RUN useradd --create-home --shell /bin/bash bormosklad
COPY --from=py-builder --chown=bormosklad:bormosklad /app/.venv /app/.venv
COPY --chown=bormosklad:bormosklad backend /app/backend
COPY --chown=bormosklad:bormosklad migrations /app/migrations

USER bormosklad
EXPOSE 8000

CMD ["granian", "--interface", "asgi", "bormosklad.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]

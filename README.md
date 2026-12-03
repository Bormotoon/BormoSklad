# BormoSklad

**BormoSklad** — открытая, самостоятельно разворачиваемая (self-hosted) товароучётная платформа для торговли, склада, розницы и лёгкого производства с поддержкой протокольной совместимости с «МойСклад».

Архитектурный принцип: **«Python владеет оркестрацией и бизнес-доменом, Rust владеет горячим вычислительным и системным контуром»**.

## Ключевые особенности архитектуры

- **Модульный монолит + Rust Workspace:** Python 3.13/3.14 (FastAPI + Pydantic v2 + `psycopg 3` + SQLAlchemy Core) + нативный Rust-крейт `bormosklad-core` (`PyO3` + `Maturin`) + ASGI-сервер **Granian**.
- **Строгое неизменяемое складское и стоимостное ядро:** `append-only` регистр `stock_ledger`, полный отказ от `float` (`BIGINT` в $1/10\,000$ единицы валюты, `NUMERIC(18,6)` для количеств), детерминированный FIFO / AVCO / FEFO с ежемесячными контрольными снимками (`monthly_cost_checkpoints`) и субсекундным пересчётом задним числом в Rust.
- **PostgreSQL 18+ как единый источник истины:** `FORCE ROW LEVEL SECURITY` (`SET LOCAL app.tenant_id`), транзакционная очередь задач **Procrastinate** (без Redis и Kafka на старте), zero-downtime миграции через `pgroll` + `Squawk`.
- **Протокольная совместимость:** фасад **МойСклад JSON API 1.2 (`/api/remap/1.2/`)**, нативный REST/OpenAPI 3.1 (`/api/v2/`), **POS API 1.0**, **Fiscal API 1.0**, **Vendor API 1.0** и встроенный **MCP-сервер**.
- **Печать и офлайн-розница:** печать документов через **Typst** (PDF за миллисекунды), нативные этикетки **ZPL/TSPL** (GS1-128, DataMatrix), офлайн-касса на **Tauri v2 + SQLite WAL**.

## Структура репозитория

```text
BormoSklad/
├── docs/todos/                # Мастер-план (bormosklad_python_rust.md) и TODO-листы
├── AGENTS.md                  # Инструкции и инварианты для ИИ-агентов
├── .agents/                   # Правила (rules) и навыки (skills) для ИИ-агентов
├── crates/bormosklad-core/     # Rust PyO3/Maturin крейт (FIFO, Remap AST, Typst/ZPL)
├── backend/bormosklad/         # Модульный монолит Python (core, modules, api, workers)
├── backend/tests/             # Unit, PBT (Hypothesis), Integration (PG18 RLS), Contract
├── migrations/                # SQL/pgroll миграции и конфиг Squawk
├── frontend/                  # React + TS + TanStack Table + react-data-grid (Фаза 1)
├── apps/pos/                  # Офлайн-касса Tauri v2 + SQLite WAL (Фаза 3)
└── docs/                      # Документация, ADR и дорожная карта задач (TASKS.md)
```

## Быстрый старт (разработка)

```bash
# 1. Скопировать конфигурацию окружения
cp .env.example .env

# 2. Установить Python-зависимости и собрать Rust-расширение bormosklad-core
make setup

# 3. Запустить PostgreSQL 18 для локальной разработки и тестов
make db-up

# 4. Прогнать полную проверку качества (lint, typecheck, arch-check, Rust + Python tests)
make check
```

Подробнее: [docs/development/SETUP.md](docs/development/SETUP.md), [docs/roadmap/TASKS.md](docs/roadmap/TASKS.md), [AGENTS.md](AGENTS.md).

## Лицензионная политика

- **Ядро сервера (`backend`, `crates/bormosklad-core`) и веб-интерфейс (`frontend`):** **AGPL-3.0** — 100% функций ядра (RBAC/RLS, аудит, FIFO, API, SSO) полностью свободны для self-hosting без закрытых директорий `ee/`.
- **SDK, OpenAPI-спецификации, интерфейс плагинов и MCP-сервер:** **Apache-2.0 / MIT**.

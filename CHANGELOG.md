# Журнал изменений (Changelog)

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), нумерация версий следует [Semantic Versioning](https://semver.org/lang/ru/).

[English version](CHANGELOG.en.md)

## [1.1.0] — 2026-12-11

**Усиление безопасности, производительности и надёжности BormoBridge ↔ BormoStats (вынос HTTP из транзакций PostgreSQL, батчевые SQL-запросы, пакетный FBS-пуш, PIM-каталог и диагностика).**

### Добавлено

- **Пакетное FBS-делегирование и диагностика:**
  - Эндпоинт `POST /api/v2/integrations/bridge/fbs-stock-delegate-batch`, поддержка фильтра `warehouse_id` и отдельная опция `delegate_fbs_stocks`.
  - Эндпоинт `POST /api/v2/integrations/bridge/ping` и клиентский метод `pingBridge()` для проверки связи и задержки.
- **PIM-синхронизация:** `fetch_peer_catalog_cards_with_pool` загружает карточки и штрихкоды из BormoStats при первичном согласовании и `/sync-now`.
- **OPEX tombstones и инкрементальность:** параметры `include_deleted` и `updated_since` в `GET /api/v2/integrations/bridge/opex` и поле `is_deleted` в `BridgeOpexExpenseItem`.
- **Конфигурация и handshake:** добавлены `BORMO_BRIDGE_SELF_URL` и поле `tenant_id` в `BridgeConnectResponse`.

### Изменено и исправлено

- **Безопасность:** обязательная проверка HMAC-подписи peer pairing-кодов (`verify_and_consume_peer_pairing_code`), защита от HMAC-replay на мутирующих запросах через `vendor_jti_nonces`, блокировка IPv4-mapped IPv6 и DNS-резолвинг в `validate_bridge_peer_url`.
- **Целостность данных:**
  - Устранена потеря инкрементальных COGS/OPEX-задач в Procrastinate (`lock` для сериализации по тенанту + хэш батча в `queueing_lock`).
  - `sync_fbo_mirror_stocks_in_tx` обнуляет устаревшие остатки на виртуальных FBO-складах.
  - В `import_bridge_realization_in_tx` исправлен расчёт цены единицы (`gross_sales_minor / qty_sold`) и сохраняются возвратные строки в `attributes_json["return_lines"]`.
- **Производительность и синхронизация состояния:**
  - HTTP-вызовы вынесены из транзакций PostgreSQL (`push_bridge_cogs_with_pool`, `push_bridge_opex_with_pool`), добавлен чанкинг по 1000 записей и ретраи с backoff.
  - Устранены N+1 SQL-запросы в расчёте COGS (`_batch_compute_non_bundle_costs`), `upsert_bridge_sku_links` и `sync_fbo_mirror_stocks_in_tx` (`ANY` / `UNNEST`).
  - Добавлена двусторонняя синхронизация `PUT /options` и `POST /disconnect` с защитой от петель (`X-BormoBridge-Origin`).

## [1.0.0] — 2026-12-11

Первый публичный релиз **BormoSklad** — открытой self-hosted товароучётной, складской, розничной и производственной ERP-платформы на базе **Python 3.13/3.14 + Rust (PyO3/Maturin) + PostgreSQL 18+**.

### Основные возможности

- **Учётное и вычислительное ядро (Python + Rust)**
  - Модульный монолит из 11 изолированных доменов (`iam`, `catalog`, `docs`, `inventory`, `costing`, `finance`, `mrp`, `retail`, `reporting`, `printing`, `integrations`) с проверкой границ в CI (`import-linter`).
  - Полный отказ от `float` (`BIGINT` в `1/10 000` валюты, `NUMERIC(18,6)` для количеств, `#![deny(clippy::float_arithmetic)]` и `#![forbid(unsafe_code)]` в Rust).
  - Неизменяемый `append-only` регистр `stock_ledger`, три учётных контура (`reserve_qty`, `intransit_qty`, `available_qty`), детерминированная блокировка `FOR UPDATE` (0 deadlock) и ежемесячные снимки `monthly_cost_checkpoints`.
  - Детерминированный пересчёт **FIFO**, **AVCO** и **FEFO** в Rust (`19,74 мс` на 20 000 движений SKU), проверенный `proptest` и `Hypothesis`.
  - Многоарендность PostgreSQL 18+ с обязательным `FORCE ROW LEVEL SECURITY` (`SET LOCAL app.tenant_id`), UUIDv7 и транзакционной очередью задач **Procrastinate** (14 SQL-миграций + `pgroll` + `Squawk`).

- **Документооборот, склад (WMS), производство (MRP) и финансы**
  - 21 тип документов с проведением/распроведением, связями, корзиной (`/trash` + `/restore`), датами запрета редактирования и вставкой табличной части из Excel (`Ctrl+V`).
  - Адресное хранение (зоны и ячейки), партии, серийные номера, инвентаризация, **Wave Picking**, автозаказ **Min-Max** и отчёты (остатки с aging, обороты, прибыльность, **ABC/XYZ** с прогнозом вымывания, OLAP).
  - Лёгкое производство (**MRP**): техкарты (BOM), этапы, производственные задания и акты выпуска.
  - Финансы: платежи, кассовые ордера, статьи ДДС, взаиморасчёты, ОПиУ (P&L), ДДС (Cashflow), обмен с банками **`1CClientBankExchange v1.02/v1.03`**, мультивалютность с курсами **ЦБ РФ**, скидки и бонусные программы.
  - Встроенная печать PDF в Rust (**Typst**: УПД, ТОРГ-12, Счёт, Акт, Лист сборки за ~244 мс), редактор термоэтикеток **ZPL II / TSPL** (GS1 DataMatrix, GS1-128, EAN-13) и опциональный профиль **Gotenberg**.

- **API, протокольная совместимость, розница и экосистема**
  - **5 протоколов**: нативный `/api/v2/` (OpenAPI 3.1, SSE), фасад **МойСклад Remap 1.2 (`/api/remap/1.2/`)** с Rust AST-парсером фильтров, **POS API 1.0**, **Vendor API 1.0** (JWT + JTI) и встроенный **MCP-сервер (`/mcp`)** для ИИ-агентов.
  - **BormoBridge v1 ↔ BormoStats**: двусторонняя интеграция в 1 клик (FIFO/AVCO COGS, FBO-зеркало складов, отчёты реализации, OPEX, черновики пополнения, PIM).
  - Интеграции с маркетплейсами (Wildberries, Ozon, Яндекс Маркет — `stock_sync_state` + FBS 2.0 + SGTIN/ZPL), формализованный ЭДО **УПД 5.03 XML** (`ON_NSCHFDOPPR` с КИЗ/ОСУ), **1С CommerceML 2.0**, вебхуки с DLQ и утилита переноса **`bormosklad-migrate`**.
  - Офлайн-касса и ТСД **`apps/pos/`** (Tauri v2 + SQLite WAL + React), «Честный ЗНАК» (таймаут 1,5 с → Локальный модуль), Fiscal API 1.0 и ESC/POS.
  - Веб-интерфейс **React 19 + Tailwind CSS 4 + TanStack Table**, многоступенчатый **Dockerfile**, **Docker Compose** и **Kubernetes Helm Chart**.

# Журнал изменений (Changelog)

Все значимые изменения в **BormoSklad** документируются в этом файле.
Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), нумерация версий следует [Semantic Versioning](https://semver.org/lang/ru/).

> [English version](CHANGELOG.md)

## [1.2.0] — 2026-12-27

**Масштабное усиление безопасности и надёжности, модульный рефакторинг React 19 UI, +16 сущностей МойСклад Remap 1.2, автоматическое партиционирование PostgreSQL 18 и составные FK, fail-closed офлайн-касса и мультипроцессные метрики.**

### Добавлено

- **База данных и миграции PostgreSQL 18+ (`0014`–`0018`):**
  - Автоматическое создание будущих помесячных партиций (`fn_ensure_future_partitions`) с безопасным дренированием дефолтных партиций (`OVERRIDING SYSTEM VALUE` для `stock_ledger`, колонка `created_at` для `audit_events`) и строгой изоляцией прав не-владельца.
  - Составные внешние ключи с привязкой к тенанту (`0015_composite_tenant_fks.sql`) для гарантии ссылочной целостности на уровне СУБД.
  - Хранилище лимитов запросов в PostgreSQL и обновления схемы себестоимости (`0016`), инфраструктура событий `LISTEN/NOTIFY` и метаданные blob-хранилища (`0017`), исправления дефолтов BormoBridge (`0018`).
- **МойСклад Remap 1.2 и мигратор `bormosklad-migrate`:**
  - Реализованы 16 дополнительных сущностей Remap 1.2 с полной проверкой RBAC/ABAC и маскированием себестоимости: `productfolder`, `pricetype`, `contract`, `project`, `employee`, `group`, `customentity`, `paymentin`, `paymentout`, `cashin`, `cashout`, `retailstore`, `retailshift`, `processingplan`, `processing` и `/entity/bundle/{id}/components`.
  - Добавлен полнотекстовый поиск `?search=` по товарам, ассортименту, контрагентам и документам, а также облегчённый `MetaArray` для `positions` в списковых ответах (полные `rows` отдаются при `expand=positions` или `fields=stock`).
  - Добавлена миграция компонентов комплектов в `bormosklad-migrate` и полноценный живой E2E-тест миграции против PostgreSQL 18 (`test_migrator_e2e.py`).
- **Веб-интерфейс (`frontend/` — React 19):**
  - Переход на **`@tanstack/react-router`** и **`@tanstack/react-query`** во всём приложении.
  - Монолитный `ErpModules.tsx` разбит на лениво загружаемые модули по доменам (`catalog`, `documents`, `finance`, `iam`, `integrations`, `mrp`, `refs`, `reports`, `retail`, `shared`).
  - Добавлены карточки редактирования товара (`/catalog/$id`), редактор документа (`/documents/$id`: строки, НДС, скидки в bps, накладные расходы, PDF / УПД 5.03 XML, вложения) и полноценный экран отчётов (`/reports`: остатки, оборачиваемость, прибыльность, взаиморасчёты, ABC/XYZ, регистр, инвентаризация, волновая сборка, Min-Max).
  - Добавлена курсорная пагинация («Загрузить ещё» через `useInfiniteQuery`), живой SSE-индикатор фоновых задач и Zero-Float парсер ввода денег/количеств (`frontend/src/utils/money.ts`).
- **Офлайн-касса (`apps/pos/` — Tauri v2 + SQLite WAL):**
  - Добавлен интерфейс входа кассира (`/api/v2/iam/tokens`), открытия/закрытия смены (`/api/posap/1.0/entity/retailshift`), возврата чека и прямой печати чеков на сетевой принтер по TCP (`pos_print_tcp` с валидацией LAN/SSRF).
  - Добавлено автообнаружение CDN ГИС МТ (`/api/v4/true-api/cdn/info`), кэширование CDN-хоста с переиспользованием `reqwest::Client`, формирование тегов ФФД 1.2 (`1260`/`1265`) и Basic Auth для Локального модуля.
- **Ядро Rust и печать (`crates/bormosklad-core`):**
  - Добавлен заголовок UTF-8 `^CI28` во все генераторы термоэтикеток ZPL II (`datamatrix`, `gs1_128`, `ean13`, `price_tag`).
  - Расширена функция `amount_in_words()` с поддержкой валют `RUB`, `USD`, `EUR` и нейтрального формата.
  - Обновлены все 5 встроенных шаблонов Typst PDF (`upd`, `torg12`, `invoice`, `act`, `picking_list`): коды ОКЕИ, метки НДС (включая `5%`, `7%`, `22%` и `Без НДС`), скидки, сумма прописью и коды маркировки КИЗ.
- **Наблюдаемость и CI:**
  - В `/metrics` добавлены `# HELP` / `# TYPE`, экранирование значений лейблов, счётчики задач Procrastinate (`bormosklad_worker_tasks_total`) и мультипроцессная агрегация метрик между воркерами (`PROMETHEUS_MULTIPROC_DIR`).
  - В CI добавлены `cargo audit`, расчёт покрытия `pytest-cov` и живой E2E smoke-тест собранного SPA + FastAPI + PostgreSQL 18 (`test_e2e_smoke_spa.py`).

### Изменено

- **Себестоимость и отчётность:**
  - Во всех финансовых и аналитических отчётах (ОПиУ, Прибыльность, Взаиморасчёты, OLAP) применён точный эффективный курс валюты с учётом кратности (`multiplicity`) и обратных котировок (`is_indirect`).
  - Выполнение производственных заданий MRP унифицировано в единый документ `processing` (вместо отдельных `loss`/`enter`), а сценарии автоматизации (`run_matching_scenarios`) вызываются при `CREATE`, `POST` и `UNPOST`.
  - Устранён N+1 запрос в `build_wave_picking_list` (батчевая загрузка FEFO-партий), а в автозаказе Min-Max (`evaluate_reorder_rules`) учитываются открытые производственные задания `production_tasks`.
  - Периодические задачи (курсы ЦБ РФ, сверка маркетплейсов, месячные чекпоинты) переведены на fan-out по тенантам через Procrastinate.
- **Документация и брендинг:**
  - Полностью переписаны `README.md` (английский основной) и `README.ru.md` (русский) с новым логотипом, векторной инфографикой архитектуры и бенчмарков, галереей скриншотов, быстрым стартом для новичков и раскрывающимися техническими разделами.
  - Обновлены баннеры поддержки проекта на DonationAlerts (`docs/images/donate_banner_en.png`, `docs/images/donate_banner_ru.png`).

### Исправлено

- **Себестоимость и склад:**
  - Исправлен каскадный пересчёт перемещений (`move`): обновляются оба поля `inward_unit_cost_minor` и `inward_total_cost_minor`, предотвращены циклы перемещений, сохраняется исходный `initial_cost_minor` при восстановлении слоёв, добавлен повтор при конкурентном обновлении `recalc_version`.
  - Исправлена инвентаризация задним числом: расчётный остаток `expected_qty` вычисляется строго на дату `doc.moment` по регистру `stock_ledger`.
  - Виртуальные FBO-склады (`is_fbo_mirror IS FALSE`) исключены из расчёта себестоимости COGS в BormoBridge.
  - Добавлена полная пагинация при загрузке заказов Ozon и Яндекс Маркет (`max_pages=50`).
- **СУБД, PgBouncer и Helm:**
  - Дефолт `DB_PREPARE_THRESHOLD` исправлен на `None` (вместо `0`, который в `psycopg 3` включает мгновенную подготовку каждого запроса) для безопасной работы через PgBouncer.
  - Устранён дедлок Helm-хуков (`post-install` / `wait-for-migrations`) и обеспечено чистое прохождение `squawk-cli` по всем 18 SQL-миграциям.
- **Финансы и проведение:**
  - Добавлена блокировка `SELECT ... FOR UPDATE` при изменении/удалении платежей, исправлена проверка даты запрета через `max(doc_type, "*")`, добавлена генерация OPEX tombstones при смене `include_in_mp_pnl` или `applicable`.
  - Исправлен fast-path `_metadata_only`, чтобы правки `attributes_json` в денежных документах (`commissionreportin/out`, `pricelist`, `processing`) не пропускались, а взаиморасчёты обновлялись даже для документов только с услугами.

### Безопасность

- Тикеты SSE переведены с in-memory словаря на stateless HMAC-подписанные тикеты с одноразовыми JTI-nonce в PostgreSQL (безопасно для мультиворкера и Kubernetes), отключена буферизация GZip для `text/event-stream`.
- Подключён PostgreSQL rate limiter на все эндпоинты Remap 1.2 и задан жёсткий allowlist колонок `employees_table` при `expand=owner` (гарантированное исключение `password_hash`).
- Применена фильтрация ABAC `allowed_warehouse_ids` на всех складских, оборотных и прибыльностных отчётах.
- Разделены права скачивания файлов каталога (`/api/v2/catalog/files/{id}/download`, `catalog:read`) и файлов документов (`/api/v2/documents/files/{id}/download`, `docs:read`) с удалением осиротевших blob-файлов при ошибке вставки в БД.
- Добавлена проверка отозванных токенов при Bearer-авторизации на `POST /api/v2/iam/tokens`.
- Усилена проверка «Честного ЗНАКа» в офлайн-кассе: добавлена проверка срока годности `expireDate` и fail-closed режим по умолчанию (`allow_offline_structural_fallback=false`).

---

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

---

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

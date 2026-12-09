# BormoSklad — Master Implementation TODO (for Gemini 4 Hydrogen)

> **Авторитетная спецификация:** `bormosklad_python_rust.md`
> **Инварианты и правила:** `AGENTS.md`, `.agents/rules/*.md`, `.agents/skills/*/SKILL.md`
> **Дорожная карта:** `docs/roadmap/TASKS.md`
> **Легенда статусов:** `[x]` выполнено | `[~]` в работе | `[ ]` к выполнению

---

## Базовые инварианты (проверять на КАЖДОЙ задаче)

1. **Zero-Float:** никаких `float` / `f32` / `f64` в деньгах и количествах (`MinorMoney` = `BIGINT` $1/10\,000$, `Qty` = `Decimal` `NUMERIC(18,6)` / `i64` $\times 10^6$ в Rust).
2. **Modular Monolith Isolation:** модули в `backend/bormosklad/modules/<domain>` не импортируют внутренности друг друга. Проверка: `make arch-check`.
3. **Append-Only Ledger:** никаких деструктивных `UPDATE` на `stock_ledger`; при распроведении/редактировании старая ревизия помечается `is_active = FALSE`, пишется новая ревизия `doc_revision + 1`.
4. **Deterministic Locking:** перед изменением остатков всегда сортировать пары `(warehouse_id, assortment_id)` лексикографически по UUID и брать `SELECT ... FROM stock_balances ... ORDER BY warehouse_id, assortment_id FOR UPDATE`.
5. **FORCE RLS + `SET LOCAL`:** все запросы к БД в бизнес-логике строго внутри `async with tenant_tx(pool, tenant_id) as conn:`. Никакого сессионного `SET`, никакого SQLAlchemy ORM.
6. **Batch-First, GIL-Free Rust FFI:** максимум 1 пакетный вызов в `bormosklad_core` на бизнес-сценарий, обязательно с `py.allow_threads(...)` и синхронизацией `crates/bormosklad-core/python/bormosklad_core/__init__.pyi`.
7. **Transactional Outbox:** задачи Procrastinate (`costing.repost_sku`, вебхуки, синхронизация МП) ставятся на том же `connection=conn` внутри `tenant_tx`.
8. **Quality Gate:** задача не считается завершённой, пока не пройдёт `make check` (и `make test-integration` для задач с БД) с 0 ошибок.

---

## ФАЗА 0: Фундамент и учётное ядро *(Months 1–1.5)*

### P0-01: Каркас монорепозитория (ГОТОВО)
- [x] `pyproject.toml`, `Cargo.toml`, `Makefile`, `Dockerfile`, `docker-compose.dev.yml`, CI workflow.
- [x] Базовый `crates/bormosklad-core` (`replay_fifo_batch`, `allocate_overhead_largest_remainder`, `parse_remap_filter`, `build_zpl_datamatrix_label`).
- [x] `migrations/sql/0000_bootstrap_roles.sql` и `0001_initial_core_schema.sql`.
- [x] `backend/bormosklad/core/` (`config.py`, `db.py`, `errors.py`, `money.py`, `protocols.py`).

### P0-02: PostgreSQL 18+ Bootstrap & FORCE RLS Integration Tests (ГОТОВО)
- [x] **P0-02.1** Создать `backend/tests/conftest.py` с async-фикстурами подключения к PostgreSQL 18 под ролью `bormosklad_app` (и суперпользователем только для создания тестовых тенантов и очистки).
- [x] **P0-02.2** Написать `backend/tests/integration/test_rls_isolation.py` (маркер `@pytest.mark.integration`):
  - Проверка, что запрос под `bormosklad_app` **без** `SET LOCAL app.tenant_id` возвращает 0 строк из `departments`, `warehouses`, `assortment`, `documents`, `stock_ledger`, `stock_balances`.
  - Проверка, что `Tenant A` не может читать, обновлять или удалять строки `Tenant B` ни в одной из 15 tenant-таблиц.
  - Проверка, что `INSERT` с чужим `tenant_id` внутри `tenant_tx(pool, tenant_a)` отклоняется `WITH CHECK` политикой RLS.
  - Проверка сброса контекста после завершения транзакции `tenant_tx` (эмуляция PgBouncer `transaction pooling`).

### P0-03: UUIDv7 и базовые CRUD-репозитории (`iam`, `catalog`)
- [x] **P0-03.1** Реализовать `backend/bormosklad/core/uuid7.py`: генератор монотонных `UUIDv7` (RFC 9562) на чистом Python 3.13/3.14 + unit-тесты на монотонность и валидность версии/варианта.
- [x] **P0-03.2** Реализовать `backend/bormosklad/modules/iam/`:
  - `tables.py` — SQLAlchemy Core описания таблиц `tenants`, `departments`.
  - `schemas.py` — Pydantic v2 DTO (`TenantCreate`, `TenantRead`, `DepartmentCreate`, `DepartmentRead`).
  - `repository.py` и `service.py` — создание/чтение тенантов и отделов.
- [x] **P0-03.3** Реализовать базовые склады в `backend/bormosklad/modules/catalog/` (или выделить `warehouses` в `inventory` согласно границам модулей; зафиксировать в `tables.py` / `repository.py` / `service.py`):
  - CRUD для `warehouses` (`name`, `code`, `address_storage`, `archived`).
  - Базовый CRUD для `assortment` (`product`, `variant`, `service`, `bundle`, `consignment`) с поддержкой `sync_id`.
- [x] **P0-03.4** Написать unit- и integration-тесты для `uuid7`, `iam`, `warehouses`, `assortment`.

### P0-04: Неизменяемый `stock_ledger`, `stock_balances` и детерминированные блокировки (`inventory`)
- [x] **P0-04.1** Описать SQLAlchemy Core таблицы в `backend/bormosklad/modules/inventory/tables.py`: `stock_ledger`, `stock_balances`, `stock_lot_slot_balances`, `warehouse_slots`.
- [x] **P0-04.2** Реализовать `backend/bormosklad/modules/inventory/repository.py`:
  - `lock_stock_balances(conn, tenant_id, keys: Sequence[tuple[UUID, UUID]])`: детерминированная сортировка `sorted(set(keys))`, `INSERT ... ON CONFLICT DO NOTHING` для инициализации отсутствующих строк, затем единый `SELECT ... FROM stock_balances WHERE (warehouse_id, assortment_id) IN (...) ORDER BY warehouse_id, assortment_id FOR UPDATE`.
  - `append_ledger_entries(conn, entries)` — строго `INSERT` (append-only).
  - `deactivate_document_ledger_revision(conn, tenant_id, document_id, revision)` — пометка `is_active = FALSE` при распроведении/редактировании.
  - `update_stock_balances_batch(conn, updates)` — пакетное обновление `stock_qty`, `total_cost_minor`, `last_moment`, `recalc_from`.
- [x] **P0-04.3** Написать конкурентный интеграционный тест `backend/tests/integration/test_inventory_deadlock_free.py`: 20 параллельных корутин проводят пересекающиеся документы с обратным порядком строк — 0 deadlocks, итоговый `stock_balances.stock_qty == SUM(stock_ledger.qty_delta * direction WHERE is_active)`.

### P0-05: Оперативный Fast-Path FIFO/AVCO/FEFO и политика отрицательных остатков (`costing` + `inventory`)
- [x] **P0-05.1** Описать SQLAlchemy Core таблицы в `backend/bormosklad/modules/costing/tables.py`: `fifo_cost_layers`, `monthly_cost_checkpoints`.
- [x] **P0-05.2** Реализовать Fast-Path (`doc.moment >= bal.last_moment`) в `backend/bormosklad/modules/costing/service.py`:
  - **FIFO:** выборка открытых слоёв (`remaining_qty > 0 ORDER BY receipt_moment, source_ledger_seq FOR UPDATE`), списание, обновление `remaining_qty`.
  - **FEFO (для `tracking_type = 'LOT'`):** сортировка по `expiry_date ASC NULLS LAST, receipt_moment ASC, source_ledger_seq ASC`, исключая архивные партии.
  - **AVCO:** расчёт средней ставки `total_cost_minor / stock_qty` в целочисленной арифметике без `float`.
  - **Политика остатков:** `STRICT_BLOCK` (поднимать `InsufficientStockError` сразу после `FOR UPDATE`) vs `PERMISSIVE` (нулевая себестоимость непокрытой части + `has_negative_cost = True`).
- [x] **P0-05.3** Реализовать обработку Backdated-проведения (`doc.moment < bal.last_moment`): фиксация `recalc_from = LEAST(recalc_from, doc.moment)` и постановка задачи `costing.repost_sku` в Procrastinate на том же `conn` с `lock` и `queueing_lock`.
- [x] **P0-05.4** Написать интеграционные и `Hypothesis`-тесты на Fast-Path FIFO, AVCO, FEFO, `STRICT_BLOCK` и `PERMISSIVE`.

### P0-06: Ежемесячные контрольные снимки (`monthly_cost_checkpoints`) и асинхронный Rust-реплей
- [x] **P0-06.1** Реализовать `backend/bormosklad/modules/costing/checkpoints.py`:
  - Плановый генератор снимков на 1-е число каждого месяца (UTC): сериализация открытых слоёв в `open_layers_state` (JSONB), `balance_qty`, `balance_cost_minor`.
  - Поиск ближайшего чистого (`is_dirty = FALSE`) снимка до `recalc_from`.
- [x] **P0-06.2** Реализовать задачу `costing.repost_sku` в `backend/bormosklad/workers/tasks.py` (вызывает сервис `costing`):
  - Внутри `tenant_tx` захватывает `FOR UPDATE` по `(warehouse_id, assortment_id)`.
  - Одним SQL-запросом загружает ближайший чистый checkpoint + все активные движения `stock_ledger` с даты снимка.
  - Выполняет **один пакетный вызов** `bormosklad_core.replay_fifo_batch(...)` (или AVCO/FEFO).
  - Пакетно (`UNNEST` / `COPY`) обновляет `stock_ledger.computed_cost_minor`, `document_lines.computed_cost_minor`, `document_lines.has_negative_cost`, перестраивает `fifo_cost_layers`, обновляет `stock_balances` и пересчитывает/очищает последующие `monthly_cost_checkpoints`.
- [x] **P0-06.3** Интеграционный тест: продажа «в минус» (`has_negative_cost = True`), затем ввод Приёмки задним числом → выполнение `repost_sku` → себестоимость продажи автоматически пересчитывается и `has_negative_cost` становится `False`.

### P0-07: Расширение Rust-движка `crates/bormosklad-core` (AVCO, FEFO, возвраты, бенчмарк < 1с)
- [x] **P0-07.1** Доработать `crates/bormosklad-core/src/costing.rs`:
  - Поддержка `is_sales_return = true` в `run_deterministic_fifo` (возврат покупателя: восстановление прежней себестоимости, но постановка слоя в очередь FIFO с датой возврата `moment_micros`).
  - Добавить `replay_avco_batch` (средневзвешенная оценка в целых `i64`/`i128` без `f64`).
  - Добавить `replay_fefo_batch` (учёт `expiry_date_days: Option<i32>` в `CostLayerInput` и списание по `expiry_date ASC`).
  - Убедиться, что все функции используют `py.allow_threads(...)`.
- [x] **P0-07.2** Синхронизировать `crates/bormosklad-core/src/lib.rs`, `python/bormosklad_core/__init__.py` и `__init__.pyi`.
- [x] **P0-07.3** Расширить `crates/bormosklad-core/tests/costing_proptest.rs`:
  - 100 000+ кейсов (через `ProptestConfig` в CI/nightly и стандартный прогон в `cargo test`) для FIFO, AVCO, FEFO, возвратов и накладных расходов.
  - Тест производительности: реплей 20 000 строк от checkpoint выполняется < 1 секунды (целевой ориентир: < 50 мс в release).
  - Тест на освобождение GIL: длительный реплей в Rust не блокирует параллельный `/health` в том же event loop.

### P0-08: Пайплайн Zero-Downtime миграций (`pgroll` + `Squawk`)
- [x] **P0-08.1** Добавить в `Makefile` цели `migrate-lint` (Squawk) и `migrate-status`/`migrate-up` (`pgroll` / SQL bootstrap).
- [x] **P0-08.2** Добавить шаг линтинга миграций через `Squawk` в `.github/workflows/ci.yml`.
- [x] **P0-08.3** Создать первую `pgroll`-миграцию для проверки полного цикла Expand-and-Contract.

---

## ФАЗА 1: Рабочий MVP — Склад, Торговля и Remap 1.2 Core *(Months 2–4)*

### P1-01: Полиморфный каталог, контрагенты и организации (`catalog`)
- [x] **P1-01.1** Миграция БД (`FORCE RLS` + tenant-prefixed индексы):
  - `product_folders` (иерархия групп товаров), `price_types`, `counterparties` (контрагенты), `organizations` (юрлица), `contracts` (договоры), `projects`.
- [x] **P1-01.2** Реализовать полный сервис `catalog`:
  - `product`, `variant`, `service`, `bundle` (до 50 компонентов; запрет серийных/алкогольных компонентов; блокировка редактирования состава после первой складской операции; учёт `bundle_overhead_minor`).
  - Штрихкоды (EAN-13, Code128, GS1) с поиском по штрихкоду.
  - Типы цен (`sale_prices`) и справочная закупочная (`buy_price_minor`).
  - CRUD для контрагентов, организаций, договоров, проектов.

### P1-02: Единый жизненный цикл документов (`docs`)
- [x] **P1-02.1** Описать SQLAlchemy Core таблицы `documents`, `document_lines`, `document_links`, `document_states` (статусы) в `backend/bormosklad/modules/docs/tables.py`.
- [x] **P1-02.2** Реализовать создание, редактирование, проведение (`applicable: false -> true`), распроведение (`applicable: true -> false`), удаление и связи (`document_links`) для 9 базовых типов документов:
  - Заказы: `customerorder`, `purchaseorder`.
  - Приходные: `supply`, `enter`, `salesreturn`.
  - Расходные: `demand`, `loss`, `purchasereturn`.
  - Внутренние: `move` (парное движение: списание с `warehouse_id` + приход на `target_wh_id` по фактической себестоимости списания).
- [x] **P1-02.3** Реализовать идемпотентность по `(tenant_id, doc_type, sync_id)` (повторный `POST` возвращает существующий документ).
- [x] **P1-02.4** Реализовать распределение накладных расходов (`overhead_minor`) по `price` / `weight` / `volume` через `bormosklad_core.allocate_overhead_largest_remainder` (увеличивает себестоимость позиций, не меняет `sum_minor` документа).
- [x] **P1-02.5** Реализовать списание компонентов комплектов (`bundle`) при проведении расходных документов.

### P1-03: Трёхплоскостная механика резервов и ожиданий
- [x] **P1-03.1** Реализовать `reserve_qty` в `customerorder` (режимы `NONE`, `ALL`, `LINE`) и автоматическое снятие резерва при проведении связанной `demand` / `retaildemand`.
- [x] **P1-03.2** Реализовать `intransit_qty` в `purchaseorder` и автоматическое снятие ожидания при проведении связанной `supply`.
- [x] **P1-03.3** Проверка инварианта `available_qty = stock_qty + intransit_qty - reserve_qty` и опциональный запрет отгрузки зарезервированного товара.

### P1-04: Нативный REST/OpenAPI 3.1 API (`/api/v2/`)
- [x] **P1-04.1** Подключить `AsyncConnectionPool` в FastAPI `lifespan` (`backend/bormosklad/api/app.py`), добавить `ORJSONResponse` по умолчанию и обработчики `BormoSkladError`.
- [x] **P1-04.2** Реализовать роутеры `/api/v2/` для:
  - `iam` (аутентификация, scoped API-ключи, тенанты, отделы).
  - `catalog` (ассортимент, комплекты, склады, контрагенты, организации).
  - `docs` (все 9 типов документов, проведение/распроведение, связи).
  - `inventory` (текущие остатки `stock_balances`, история `stock_ledger`).
- [x] **P1-04.3** Keyset/cursor-пагинация, строгие UTC ISO-8601 даты, заголовок `Idempotency-Key`.

### P1-05: Фасад совместимости МойСклад Remap 1.2 (`/api/remap/1.2/`)
- [x] **P1-05.1** Аутентификация: Basic Auth (`login:password`), `Bearer <token>`, `POST /api/remap/1.2/security/token` (режим строгой совместимости с отзывом предыдущих токенов + независимые scoped-ключи).
- [x] **P1-05.2** Middleware сжатия: флаг `strict_remap_gzip` (возврат `HTTP 415` без тела при отсутствии `Accept-Encoding: gzip` в строгом режиме).
- [x] **P1-05.3** Граф `meta` и `MetaArray` (`href`, `metadataHref`, `type`, `mediaType`, `uuidHref`, `size`, `limit`, `offset`, `nextHref`, `previousHref`), динамически строящиеся от `BORMOSKLAD_BASE_URL`.
- [x] **P1-05.4** Семантика `PUT` через Pydantic v2 `payload.model_fields_set` (отсутствие поля = не трогать, явный `null` = очистить; для массива `positions` непереданные строки удаляются).
- [x] **P1-05.5** Массовые операции (Bulk `POST`/`PUT`/`DELETE` массивом до 1000 объектов, лимит тела 20 МБ) с детализированным отчётом по ошибочным элементам.
- [x] **P1-05.6** Изолированный по API-токену Rate Limiter с заголовками `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-Lognex-Reset`, `X-Lognex-Retry-TimeInterval`, `X-Lognex-Retry-After` и ошибками `HTTP 429` / код `1073` в формате `{"errors": [...]}`.
- [x] **P1-05.7** Конвертация дат (`"YYYY-MM-DD HH:MM:SS"` в часовой зоне тенанта) и сумм (копейки Remap ↔ `MinorMoney`) на границе сериализации Pydantic v2.

### P1-06: Rust AST-компилятор фильтров и `expand` DataLoader
- [x] **P1-06.1** Реализовать `backend/bormosklad/api/remap12/filter_compiler.py`:
  - Вызов `bormosklad_core.parse_remap_filter(raw_filter)`.
  - Строгий белый список полей на каждую сущность (защита от SQL-инъекций).
  - Компиляция операторов `=`, `!=`, `<`, `>`, `<=`, `>=`, `~`, `~=`, `=~`, `!~` в SQLAlchemy Core с опорой на `pg_trgm` для строковых полей и извлечением UUID из ссылочных `href`.
  - Поддержка `search`, `order=field,asc|desc`, `fields=stock`, `isDeleted`, `archived`.
- [x] **P1-06.2** Реализовать `backend/bormosklad/api/remap12/dataloader.py`:
  - Проверка глубины `expand` ($\le 3$) и `limit <= 100` (при `limit > 100` тихо игнорировать `expand`, как в оригинале).
  - Пакетная загрузка связанных сущностей `WHERE id = ANY($1)` без N+1.
  - Установка `"permitted": false` при отсутствии прав на чтение.

### P1-07: Печать первичных документов в PDF через Typst (`bormosklad_core.printing`)
- [x] **P1-07.1** Подключить крейт `typst` в `crates/bormosklad-core/Cargo.toml` и реализовать `render_document_pdf(template_name, data_json) -> Vec<u8>` в `src/printing.rs` с `py.allow_threads(...)`.
- [x] **P1-07.2** Создать встроенные Typst-шаблоны: УПД, ТОРГ-12, Счёт на оплату, Акт, Сборочный лист.
- [x] **P1-07.3** Подключить эндпоинты `/api/v2/documents/{id}/print` и `/api/remap/1.2/entity/{type}/{id}/export` (`embeddedtemplate`).

### P1-08: Контрактные тесты Remap 1.2
- [x] **P1-08.1** Написать `backend/tests/contract/test_remap12_contract.py` (маркер `@pytest.mark.contract`): полный цикл создания номенклатуры, контрагента, заказа, отгрузки, `expand`, `filter`, `syncId`, `PUT` omitted-vs-null, bulk.
- [x] **P1-08.2** Добавить прогон официального Python SDK МойСклад с подменой `basePath` на локальный инстанс BormoSklad.

### P1-09: Базовый веб-интерфейс (`frontend/`)
- [x] **P1-09.1** Инициализировать Vite + React + TypeScript + Tailwind CSS + shadcn/ui в `frontend/` (100% MIT-стек, без AG Grid Enterprise / MUI X Pro).
- [x] **P1-09.2** Настроить типизированный API-клиент к `/api/v2/` (генерация типов из `/api/v2/openapi.json`).
- [x] **P1-09.3** Реализовать ключевые экраны:
  - Авторизация и выбор организации/склада.
  - Каталог товаров и остатки (`TanStack Table` + `TanStack Virtual` для 100k+ строк).
  - Реестр и редактор документов (`react-data-grid` для табличной части с поддержкой `Ctrl+C/V` из Excel, проведением и печатью PDF).

---

## ФАЗА 2: Финансы, Права, Маркетплейсы, Отчёты и MCP *(Months 5–7)*

### P2-01: Финансы и взаиморасчёты (`finance`)
- [x] **P2-01.1** Миграция БД (`FORCE RLS`): `finance_ledger`, `payment_articles`, `counterparty_balances`.
- [x] **P2-01.2** Реализовать документы: `paymentin`, `paymentout`, `cashin`, `cashout` и их привязку к товарным документам через `document_links`.
- [x] **P2-01.3** Реализовать расчёт взаиморасчётов с контрагентами, комиссионную торговлю, отчёты ДДС (Cashflow) и P&L.

### P2-02: Управленческие отчёты (`reporting`)
- [x] **P2-02.1** Отчёт **«Остатки»** (`/report/stock/all`, `/report/stock/bystore`) с расчётом средневзвешенного возраста остатков (`Aging_avg` по открытым слоям FIFO).
- [x] **P2-02.2** Отчёт **«Обороты»** (`/report/turnover/all`).
- [x] **P2-02.3** Отчёт **«Прибыльность»** (`/report/profit/byproduct`, `/bycounterparty`, `/byemployee` — возврат покупателя относится на владельца исходной продажи; учёт комиссионной торговли).
- [x] **P2-02.4** Отчёт **«Взаиморасчёты»** (`/report/counterparty`).

### P2-03: Партии (FEFO), серийные номера и адресное хранение
- [x] **P2-03.1** Полная поддержка партий (`kind = 'consignment'`, `lot_label`, `expiry_date`) с автоподбором по FEFO и детализацией в `stock_lot_slot_balances`.
- [x] **P2-03.2** Учёт серийных номеров (`tracking_type = 'SERIAL'`) и кодов маркировки (`tracking_codes TEXT[]`) с проверкой уникальности и списания.
- [x] **P2-03.3** Адресное хранение: CRUD зон и ячеек (`warehouse_slots`), привязка строк документов к `slot_id`, печать сборочных листов по ячейкам.

### P2-04: Гибридные кастомные поля (Dual-Representation Attributes)
- [x] **P2-04.1** Миграция БД (`FORCE RLS`): `attribute_definitions` (`metadata/attributes`), `custom_entities` (`customentity`).
- [x] **P2-04.2** Синхронное обновление `attributes_json` на сущности И типизированных строк в `entity_attribute_index` (`val_text`, `val_num`, `val_ts`, `val_bool`, `val_ref_id`) для индексируемых полей (`is_indexed = true`).
- [x] **P2-04.3** Интеграция с `filter_compiler.py` (запросы по кастомным атрибутам через `EXISTS` по `entity_attribute_index`) + тест плана `EXPLAIN` (Index Scan < 5 мс, без Seq Scan/JIT).

### P2-05: RBAC/ABAC, маскирование себестоимости, закрытые периоды, `/trash`, `/audit`, `/async`
- [x] **P2-05.1** Миграция БД (`FORCE RLS`): `employees`, `roles`, `employee_permissions`, партиционированный `audit_events`, `async_tasks`.
- [x] **P2-05.2** Права доступа по отделам (`department_id`, `shared`), складам и `can_view_cost`.
- [x] **P2-05.3** Контекстное маскирование `buyPrice`, `cost` и маржинальности через Pydantic v2 `model_dump(context={"can_view_cost": False})` во всех API (включая `expand` и `fields=stock`), печатных формах и MCP. Написать security-тесты на отсутствие утечек.
- [x] **P2-05.4** Закрытые периоды редактирования (`tenants.closed_periods` → `ClosedPeriodError`).
- [x] **P2-05.5** Корзина (`POST /entity/{type}/{id}/trash` + API восстановления из корзины), эндпоинты `/audit`, `/async`, `/context/employee`, `/context/companysettings`.

### P2-06: Синхронизация маркетплейсов (State Table + Reconciliation)
- [x] **P2-06.1** Обновление `stock_sync_state` (`version = version + 1`, `target_qty = GREATEST(0, available_qty - safety_buffer)`) внутри транзакции проведения документа.
- [x] **P2-06.2** Воркеры Procrastinate (`FOR UPDATE SKIP LOCKED`, персональный Token Bucket и 30s cooldown) + адаптеры **Ozon**, **Wildberries**, **Яндекс Маркет** в `backend/bormosklad/modules/integrations/marketplaces/`.
- [x] **P2-06.3** Часовая задача сверки (**Reconciliation**): чтение фактических остатков с витрины и инкремент `version` при расхождении.

### P2-07: Термоэтикетки ZPL/TSPL и Print Agent
- [x] **P2-07.1** Расширить `crates/bormosklad-core/src/printing.rs`: генераторы ZPL II и TSPL (GS1-128, DataMatrix с FNC1 `^BXN,4,200,0,0,1,_`, EAN-13, ценники, поддержка 203/300 DPI).
- [x] **P2-07.2** Визуальный редактор этикеток на миллиметровой сетке во `frontend/` и легковесный Print Agent для отправки raw ZPL/TSPL на локальные принтеры.

### P2-08: Транзакционный диспетчер вебхуков с DLQ
- [x] **P2-08.1** Миграция БД (`FORCE RLS`): `webhooks`, `webhook_deliveries`, `webhook_dlq`.
- [x] **P2-08.2** Ресурсы `entity/webhook` и `entity/webhookstock`, транзакционная постановка доставки в Procrastinate, неизменный `requestId` при экспоненциальных ретраях, учёт заголовка `X-Lognex-WebHook-Disable`, ручной реплей DLQ.

### P2-09: Встроенный MCP-сервер (`integrations/mcp`)
- [x] **P2-09.1** Реализовать MCP-сервер на официальном Python `mcp` SDK поверх доменных сервисов.
- [x] **P2-09.2** Read-only инструменты по умолчанию (остатки, прибыльность, оборачиваемость, заказы) с конвертацией `MinorMoney` и жёстким соблюдением `can_view_cost` (возврат явного маркера «нет прав», а не `0`).
- [x] **P2-09.3** Инструменты записи (черновики `applicable = false` → подтверждение человеком → запись в `audit_events`). Авторизация: Bearer-токен и OAuth2.

---

## ФАЗА 3: Офлайн-розница (POS), Комплаенс и Экосистема *(Months 8–10)*

### P3-01: Офлайн-касса и ТСД (`apps/pos/` — Tauri v2 + SQLite WAL)
- [x] **P3-01.1** Инициализировать Tauri v2 проект в `apps/pos/` (включить в `Cargo.toml` workspace), настроить локальную SQLite в режиме WAL.
- [x] **P3-01.2** Локальная реплика каталога, штрихкодов, цен и скидок; фоновая синхронизация.
- [x] **P3-01.3** Автономное пробитие чеков с клиентским `syncId`, очередь синхронизации, Rust IPC для ESC/POS и сканеров штрихкодов. Тест: 1000 чеков за 8 часов офлайна синхронизируются без дублей.

### P3-02: POS API 1.0 и Fiscal API 1.0 (`retail`)
- [x] **P3-02.1** Миграция БД (`FORCE RLS`): `retail_stores`, `retail_shifts`, `fiscal_receipts`.
- [x] **P3-02.2** Роутеры `/api/posap/1.0/` (открытие/закрытие смен, `retaildemand`, `retailsalesreturn`, внесение/выплата).
- [x] **P3-02.3** Адаптер **Fiscal API 1.0** с RSA-подписью (`X-Lognex-Fiscal-Signature`, `X-Lognex-Fiscal-Account-Id`) и сохранением `fiscalDocSign`, реквизитов ФН/ККТ и печатного чека (ZIP+base64).

### P3-03: Плагин «Честный ЗНАК» (Разрешительный режим)
- [x] **P3-03.1** Встроить в Rust-ядро кассы (`apps/pos/`) и `modules/retail/` двухступенчатый валидатор DataMatrix: онлайн-запрос в ГИС МТ с жёстким таймаутом **1,5 секунды** → автоматический фоллбэк на **Локальный модуль «Честный ЗНАК»**.
- [x] **P3-03.2** Передача реквизитов проверки в отраслевой реквизит предмета расчёта чека ККТ.

### P3-04: Обмен с 1С по CommerceML 2.0
- [x] **P3-04.1** Реализовать импорт/экспорт каталога (`import.xml`, `offers.xml`) и заказов (`orders.xml`) в `backend/bormosklad/modules/integrations/commerceml/`.

### P3-05: Vendor API 1.0 (приложения, виджеты, кнопки)
- [x] **P3-05.1** Миграция БД: `vendor_apps`, `vendor_jti_nonces`, `vendor_context_keys`.
- [x] **P3-05.2** Эндпоинты установки/активации/деактивации с JWT (`APP_SECRET_KEY`) + защитой от повтора JTI, `POST /context/{contextKey}`.
- [x] **P3-05.3** Поддержка iframe-виджетов (`<widgets>`), кастомных кнопок (`<buttons>`) и JS Widget SDK во `frontend/`.

### P3-06: Опциональный Gotenberg-профиль для Office-шаблонов
- [x] **P3-06.1** Добавить сервис `gotenberg` под Docker Compose `profiles: ["office-print"]` и адаптер рендеринга `.xlsx`/`.docx` (`customtemplate`) в `modules/printing/`.

---

## ФАЗА 4: Производство, Аналитика, Мигратор и Нагрузочное тестирование *(Months 11–13)*

### P4-01: Расширенное лёгкое производство (`mrp`)
- [x] **P4-01.1** Миграция БД (`FORCE RLS`): `processing_plans`, `processing_stages`, `production_tasks`.
- [x] **P4-01.2** Документ `processing` (техоперация): списание материалов + выпуск готовой продукции; режим совместимости Remap 1.2 (одинаковая себестоимость при многопродуктовом выпуске) + режим распределения по весовым коэффициентам техкарты.

### P4-02: Инвентаризация по ячейкам (ТСД) и движок сценариев
- [x] **P4-02.1** Документ `inventory` (инвентаризация) с автосозданием `enter`/`loss` по расхождениям и поддержкой сканирования ячеек с ТСД.
- [x] **P4-02.2** Движок автоматизации («Сценарии» на событиях документов с безопасными выражениями).

### P4-03: OLAP-витрины на DuckDB / Polars (+ опциональный ClickHouse)
- [x] **P4-03.1** Аналитические витрины в `modules/reporting/` с использованием Polars / DuckDB (`pg_duckdb`) для тяжёлых отчётов «Прибыльность» и «Обороты».
- [x] **P4-03.2** Опциональный экспортер в ClickHouse для профиля Tier 3.

### P4-04: CLI-мигратор `bormosklad-migrate` из облачного «МойСклад»
- [x] **P4-04.1** Создать CLI-пакет `bormosklad-migrate`: перенос справочников, складов, контрагентов, текущих остатков (вводными `enter` по текущей себестоимости) и открытых заказов через Remap 1.2 с соблюдением rate limits и идемпотентностью.
- [x] **P4-04.2** Тест производительности: миграция 50 тыс. SKU и 10 складов за < 30 минут.

### P4-05: Production Readiness, Helm-чарты и Tier 3 Load Test
- [x] **P4-05.1** OpenTelemetry + Prometheus метрики (P50/P99 проведения, глубина Procrastinate, лаг `stock_sync_state`, HTTP 429, длительность `repost_sku`, RSS воркеров) и структурированное логирование с очисткой токенов/ПДн.
- [x] **P4-05.2** Helm-чарты для Kubernetes (`api`, `worker`, `pgbouncer`, `postgres`).
- [x] **P4-05.3** Нагрузочный тест профиля Tier 3 (100M+ строк `stock_ledger`, 33+ док./с burst) и публикация портала документации OpenAPI 3.1.
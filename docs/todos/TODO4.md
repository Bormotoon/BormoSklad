# TODO4.md — BormoSklad Total Audit Round 3 & Production Readiness Plan

> **Baseline:** `main` (`93bc358`), сравнение с `docs/todos/bormosklad_python_rust.md`, `TODO1–TODO3`, `docs/roadmap/TASKS.md`, `docs/adr/0001..0004`, `AGENTS.md`.
> **Scope:** Полное, исчерпывающее устранение ВСЕХ найденных в тотальном аудите дефектов (12 Critical, 36 High, 32 Medium, 27 Low/Nit), замена всех заглушек на production-реализации, оптимизация производительности и доведение Web UI, Desktop POS и DevOps до 100% соответствия установочной спецификации.
>
> **Неприкосновенные инварианты (`AGENTS.md`, `.agents/rules/*`):**
> 1. **Zero-Float Arithmetic:** запрет `float`/`f32`/`f64` для денег, цен, скидок и количеств (`MinorMoney = int` в 1/10 000, `Qty = Decimal` / `10^6`-scaled `i64`); точное сохранение стоимости без потерь от `//`.
> 2. **Append-Only Ledger:** никаких деструктивных `UPDATE` на проведённых строках `stock_ledger`; удаление/редактирование всегда через распроведение (`is_active = FALSE`) и новую ревизию.
> 3. **Deterministic Lock Ordering:** перед любой мутацией остатков все пары `(warehouse_id, assortment_id)` сортируются лексикографически и лочатся одним батчем `SELECT ... FOR UPDATE`.
> 4. **Mandatory `FORCE RLS` + `SET LOCAL` + `NULLIF`:** все тенантные таблицы защищены `ENABLE` + `FORCE ROW LEVEL SECURITY` с `NULLIF(current_setting('app.tenant_id', true), '')::uuid`; у `bormosklad_app` нет прямого доступа к child-партициям и `tenants`.
> 5. **No ORM on Hot Paths:** только `psycopg 3` + SQLAlchemy Core.
> 6. **Batch-First, GIL-Free Rust FFI:** `py.allow_threads(...)`, строгая синхронизация `__init__.pyi`, никаких N+1 циклов.
> 7. **Modular Monolith Boundaries:** строгая изоляция `backend/bormosklad/modules/*` и запрет прямых импортов `*.repository` из `api/` (`make arch-check`).
> 8. **Transactional Outbox (Procrastinate):** постановка задач строго на том же `conn` внутри `tenant_tx`.
> 9. **Remap 1.2 Fidelity:** `model_fields_set`, идемпотентный `syncId`, маскировка `can_view_cost` на всех уровнях.
> 10. **Strict Typing & PBT:** `basedpyright --strict` (0 ошибок), `proptest` (100k+ кейсов) + `Hypothesis`.

---

## PHASE 1 — Критическая безопасность, RLS-партиции, RBAC/ABAC, SSRF и секреты (P0)

### [ ] R4-01. Миграция `migrations/sql/0009_audit_round4_fixes.sql` и усиление `migrations/lint_sql.py`
- **Файлы:** `migrations/sql/0009_audit_round4_fixes.sql`, `migrations/lint_sql.py`, `migrations/sql/0003_phase2_schema.sql`, `migrations/sql/0008_audit_round3_fixes.sql`
- **Проблемы (H-24, H-25, M-21, L-18):**
  - `GRANT ALL TABLES` выдал `bormosklad_app` прямой доступ к child-партициям (`stock_ledger_*`, `audit_events_*`), которые в PostgreSQL не наследуют RLS родителя (прямой обход `FORCE RLS`), а также права `INSERT/UPDATE/DELETE` на таблицу `tenants`.
  - `idx_audit_tenant_entity` в `0003:128` создан только на `audit_events_default`, а не на родителе `audit_events` — партиции 2027 года остались без индекса.
  - Нет месячных партиций `stock_ledger` и `audit_events` на 2026 год; `CREATE INDEX` в `0008:15` выполнен без `CONCURRENTLY`.
  - Отсутствуют индексы на `document_lines(tenant_id, assortment_id)` и partial GIN на `document_lines(tracking_codes)` (full scan при валидации маркировки).
  - Триграммные GIN-индексы в `0008:43-54` не имеют префикса `tenant_id`; отсутствуют FK на `documents` (`organization_id`, `counterparty_id`, `contract_id`, `project_id`, `state_id`) и `assortment.folder_id`; отсутствует колонка `document_lines.target_slot_id`.
  - `migrations/lint_sql.py` пропускает партиционированные таблицы (`PARTITION BY`) и делает поверхностный substring-чек на RLS.
- **Что сделать:**
  1. Создать `migrations/sql/0009_audit_round4_fixes.sql` с `SET lock_timeout = '3s';`:
     - Выполнить `REVOKE ALL ON TABLE stock_ledger_default, audit_events_default` и на всех существующих child-партициях `stock_ledger_20*`, `audit_events_20*` `FROM bormosklad_app;` (доступ через родительские партиционированные таблицы продолжит работать с `FORCE RLS`).
     - Ограничить права `bormosklad_app` на `tenants` (только `SELECT` или RLS-политика `id = NULLIF(current_setting('app.tenant_id', true), '')::uuid` + `SECURITY DEFINER` хелпер для онбординга/логина).
     - Создать недостающие месячные партиции на 2026 год (с безопасным дренажом строк из `_default` при наличии) и пересоздать `idx_audit_tenant_entity` на родителе `audit_events` (`ON ONLY` + `CONCURRENTLY` по партициям + `ALTER INDEX ATTACH PARTITION`).
     - Добавить `ALTER TABLE document_lines ADD COLUMN IF NOT EXISTS target_slot_id UUID REFERENCES warehouse_slots(id);`.
     - Создать `CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_document_lines_tenant_assortment ON document_lines (tenant_id, assortment_id);` и partial GIN `idx_document_lines_tracking_codes_gin ON document_lines USING GIN (tracking_codes) WHERE cardinality(tracking_codes) > 0;`.
     - Включить `btree_gin` и заменить глобальные `pg_trgm` индексы на tenant-prefixed `(tenant_id, col gin_trgm_ops)`.
     - Добавить отсутствующие FK на `documents` и `assortment.folder_id` через `NOT VALID` → `VALIDATE CONSTRAINT`.
  2. Обновить `migrations/lint_sql.py`:
     - Поддержать `CREATE TABLE ... PARTITION BY ...;` в регулярном выражении.
     - Парсить блок `ARRAY[...]` и строго проверять наличие `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY` и `CREATE POLICY ... NULLIF(current_setting('app.tenant_id', true), '')::uuid`.
     - Проверять, что для child-партиций не выданы прямые права `bormosklad_app`.
- **DoD:** `python migrations/lint_sql.py` и `Squawk` зелёные; интеграционный тест под `bormosklad_app` подтверждает `permission denied` при прямом `SELECT` из `stock_ledger_default`/`audit_events_default`, корректную работу через родителя с RLS и `Index Scan` по `document_lines.tracking_codes`.

### [ ] R4-02. Закрыть Fail-Open RBAC, имперсонацию `actor_id`, `scrypt` на event loop и dev-секреты
- **Файлы:** `backend/bormosklad/modules/iam/rbac.py`, `backend/bormosklad/api/auth.py`, `backend/bormosklad/api/v2/iam.py`, `backend/bormosklad/core/config.py`, `backend/bormosklad/core/observability.py`, `backend/bormosklad/api/remap12/router.py`
- **Проблемы (C-1, H-5, H-12, M-2, M-10, L-4, L-12):**
  - `_extract_role_scopes` возвращает `("*",)` при пустом `permissions` или когда все действия `False`; `authenticate_employee_by_login` инициализирует `scopes = ("*",)`, выдавая суперадмина сотруднику без `role_id`.
  - `POST /api/v2/iam/tokens` позволяет ограниченному сотруднику выпустить токен с произвольным `payload.actor_id` (включая `None`), полностью обходя ABAC.
  - `verify_scoped_token` ставит `can_view_cost=bool(data.get("cvc", True))` (fail-open) и парсит `exp`/`tid` вне `try/except`.
  - `hashlib.scrypt` выполняется синхронно на asyncio event loop и пропускается при `row is None` (timing oracle); Basic Auth в Remap 1.2 выдаёт `"Unknown tenant login"` (enumeration).
  - `core/config.py` содержит дефолтные `"dev-..."` секреты без startup-валидации в production.
  - `observability.py` `_SENSITIVE_KEYS` пропускает `password_hash`, `refresh_token`, `cookie`, `x-api-key`, `x-admin-api-key`, `credentials_json`, `client_secret`.
- **Что сделать:**
  1. `iam/rbac.py`:
     - В `_extract_role_scopes`: возвращать `()` при пустом словаре или отсутствии разрешённых действий; выдавать `("*",)` только при явном `{"scopes": ["*"]}`.
     - В `authenticate_employee_by_login`: инициализировать `scopes: tuple[str, ...] = ()`; перевести `hash_password`/`verify_password` на `await asyncio.to_thread(...)`; при `row is None` проверять пароль против dummy-хэша для выравнивания времени ответа.
  2. `api/v2/iam.py`: в `create_token` при вызове по Bearer-токену с `caller_auth.actor_id is not None` жёстко фиксировать `actor_id = caller_auth.actor_id` (запрещать `None` и чужой UUID → HTTP 403).
  3. `api/auth.py`: в `verify_scoped_token` по умолчанию `cvc = False` и перенести парсинг `exp`/`tid`/`sub` внутрь `try/except` → `AuthenticationError`.
  4. `api/remap12/router.py:159`: унифицировать ошибку Basic Auth (`"Invalid login or password"` без утечки существования слага тенанта).
  5. `core/config.py`: добавить `@model_validator(mode="after")` на `Settings`, запрещающий запуск при `env not in ("development", "test")`, если `secret_key`, `admin_api_key` или `vendor_jwt_secret` равны дефолтным `dev-*` или короче 32 символов.
  6. `core/observability.py`: расширить `_SENSITIVE_KEYS` недостающими ключами.
- **DoD:** Юнит- и интеграционные тесты проверяют: (a) роль `{}` и сотрудник с `role_id=None` получают `scopes=()` и `403` на защищённых роутах; (b) сотрудник не может выпустить токен с `actor_id=None` или чужим `actor_id`; (c) `verify_scoped_token` без `cvc` возвращает `can_view_cost=False`; (d) `Settings(env="production")` с дефолтными секретами падает при старте.

### [ ] R4-03. Повсеместное закрытие дыр ABAC и `can_view_cost` (v2, Remap 1.2, MCP, POS, MRP)
- **Файлы:** `backend/bormosklad/modules/iam/rbac.py`, `backend/bormosklad/api/v2/docs.py`, `backend/bormosklad/api/v2/catalog.py`, `backend/bormosklad/api/v2/deps.py`, `backend/bormosklad/api/v2/inventory.py`, `backend/bormosklad/api/v2/mrp.py`, `backend/bormosklad/api/remap12/router.py`, `backend/bormosklad/api/remap12/reports.py`, `backend/bormosklad/api/pos10/router.py`, `backend/bormosklad/api/mcp_router.py`, `backend/bormosklad/modules/integrations/mcp/server.py`
- **Проблемы (H-6, H-7, H-8):**
  - В `check_employee_abac` и list-запросах (`v2/docs.py`, `remap12/router.py`) при `emp.department_id is None` полностью пропускается проверка `shared=False` (сотрудник без отдела видит и правит приватные документы любого отдела).
  - MCP `execute_mcp_tool` игнорирует `actor_id`; `list_orders`, `get_profitability_summary`, `create_draft_document` не вызывают `check_employee_abac`; `list_orders` принимает любой `doc_type` (утечка закупок); `get_stock_balances` доверяет `_allowed_warehouse_ids` из клиентских `arguments`.
  - Отсутствует `check_employee_abac` в: Remap 1.2 `PUT` на `target_wh_id` (`targetStore`), Remap 1.2 `GET /entity/product?fields=stock` (суммирует все склады), Remap 1.2 `report/profit/{group_by}` и `report/counterparty`, v2 `inventory/slots` и `inventory/count`, v2 `mrp/tasks` и `mrp/tasks/{id}/execute`, POS `stores`, `shifts`, `cashin`, `cashout`.
  - Пользователь с `can_view_cost=False` может перезаписывать `buyPrice`/`buy_price_minor` через `POST`/`PUT`.
  - В `_COST_FIELDS` (`api/v2/deps.py`) отсутствуют `processing_overhead_minor`, `labor_cost_minor`, `cogs_minor`, `profit_minor`, `margin_bps`, `unit_cost_minor`; `api_create_processing_plan` не применяет `mask_v2_payload`.
- **Что сделать:**
  1. `iam/rbac.py:317-325`: при `not shared and entity_department_id is not None` требовать `emp.department_id == entity_department_id` (в т.ч. отказывать при `emp.department_id is None`). В `v2/docs.py` и `remap12/router.py` при `auth.actor_id is not None` всегда применять фильтр `shared=True OR department_id IS NULL [OR department_id = emp.department_id]`.
  2. `mcp/server.py` и `mcp_router.py`: передавать `actor_id` и `allowed_warehouse_ids` отдельными доверенными аргументами (никогда из `arguments` dict); вызывать `check_employee_abac` во всех инструментах; ограничить `list_orders` только `{"customerorder", "purchaseorder"}` (и маскировать суммы закупок при `can_view_cost=False`).
  3. Добавить `check_employee_abac` во все перечисленные эндпоинты Remap 1.2, v2 (`inventory`, `mrp`) и POS 1.0; в `GET /entity/product?fields=stock` фильтровать `stock_balances` по `allowed_warehouse_ids`.
  4. В `v2/catalog.py` и `remap12/router.py` запретить мутацию `buy_price_minor` / `buyPrice` при `not auth.can_view_cost` (HTTP 403).
  5. Расширить `_COST_FIELDS` в `v2/deps.py` и применить `mask_v2_payload` на всех ответах MRP (`api/v2/mrp.py`).
- **DoD:** Интеграционные тесты проверяют: сотрудник с `department_id=None` не видит `shared=False` документы отдела A; MCP не пропускает `supply` и клиентский `_allowed_warehouse_ids`; `can_view_cost=False` получает `403` при попытке изменить `buyPrice` и не видит `processing_overhead_minor`/`labor_cost_minor`.

### [ ] R4-04. Закрыть RBAC в Remap 1.2 ops/expand, Vendor API token lifecycle, Rate Limiter и `/metrics`
- **Файлы:** `backend/bormosklad/api/remap12/context_and_ops.py`, `backend/bormosklad/api/remap12/dataloader.py`, `backend/bormosklad/api/remap12/router.py`, `backend/bormosklad/api/remap12/ratelimit.py`, `backend/bormosklad/api/vendor10.py`, `backend/bormosklad/modules/integrations/vendor_api.py`, `backend/bormosklad/api/app.py`
- **Проблемы (H-3, H-4, H-9, M-8, M-9, L-1, L-2):**
  - В `context_and_ops.py` отсутствуют проверки scopes на `/audit`, `/async/{id}`, `/context/companysettings`, `/entity/webhook*`.
  - `batch_expand_entities` всегда ставит `permitted=True`, не проверяя scopes и `allowed_warehouse_ids`.
  - В `vendor10.py` при переустановке `ON CONFLICT` не обновляет `access_token`, а при `DELETE` (деактивации) токен не отзывается в `revoked_tokens`.
  - В `vendor_api.py` `vendor_jti_nonces.expires_at` захардкожен на 10 мин независимо от `exp` токена (возможность replay после 10 мин).
  - `POST /api/remap/1.2/security/token` не защищён rate-limit (брутфорс); `TokenRateLimiter` в памяти процесса и сканирует весь dict под глобальным локом на каждом запросе.
  - `/metrics` доступен без авторизации и мутирует `metrics_cache` без `asyncio.Lock`; глобальный `ValueError` handler в `app.py:117` возвращает сырые `str(exc)`.
- **Что сделать:**
  1. `context_and_ops.py`: добавить `require_scope` (`iam:read` на `/audit`, `integrations:read`/`integrations:write` на `/entity/webhook*`, чтение контекста/задач по профильным скоупам).
  2. `dataloader.py` и `remap12/router.py`: прокидывать права доступа (`auth.scopes`, `allowed_warehouse_ids`) в `batch_expand_entities` и возвращать `{"meta": {..., "permitted": False}}` для недоступных сущностей/складов.
  3. `vendor10.py` и `vendor_api.py`: обновлять `access_token = EXCLUDED.access_token` с уникальным `jti` при переустановке; при `DELETE` вызывать `revoke_token(...)`; сохранять `vendor_jti_nonces.expires_at = max(now + 10m, exp)` и ограничивать максимальный `exp - iat` (например, ≤ 1 час).
  4. `ratelimit.py` и `remap12/router.py`: добавить rate-limit на `/security/token` (по IP + login); заменить O(N) скан на периодическую очистку (или PG UNLOGGED token-bucket для multi-worker).
  5. `api/app.py`: защитить `/metrics` (optional bearer/basic/admin-key или allowlist через конфиг), обернуть обновление `metrics_cache` в `asyncio.Lock`, и убрать утечку внутренних сообщений из глобального `ValueError` handler.
- **DoD:** Интеграционные тесты подтверждают: `403` на `/audit` и `/entity/webhook` без скоупов; `permitted: false` в `expand` без `catalog:read`; отозванный токен деактивированного Vendor-приложения возвращает `401`; брутфорс `/security/token` получает `429`.

### [ ] R4-05. Закрыть TOCTOU DNS-rebinding SSRF и шифровать секреты маркетплейсов
- **Файлы:** `backend/bormosklad/modules/integrations/webhooks.py`, `backend/bormosklad/workers/tasks.py`, `backend/bormosklad/modules/printing/print_agent.py`, `backend/bormosklad/modules/integrations/marketplaces/state_table.py`, `backend/bormosklad/modules/integrations/marketplaces/adapters.py`
- **Проблемы (H-10, L-6, L-7):**
  - `deliver_webhook` и `send_raw_to_printer` резолвят DNS для проверки, но затем открывают соединение по исходному hostname (TOCTOU DNS rebinding); `_is_disallowed_ip` не разворачивает `ip.ipv4_mapped`.
  - `marketplace_channels.credentials_json` хранит API-ключи в открытом виде.
  - `wh_id`/`campaign_id` подставляются в URL-пути без `urllib.parse.quote`.
- **Что сделать:**
  1. В `webhooks.py` разворачивать `ip.ipv4_mapped` перед проверкой; возвращать проверенный `(resolved_ip, original_host, port)` и подключаться напрямую к `resolved_ip` с явным заголовком `Host` и TLS SNI (`extensions={"sni_hostname": original_host}` в `httpx`/`httpcore`).
  2. В `print_agent.py` открывать `asyncio.open_connection(resolved_ip, port)` напрямую к проверенному IP.
  3. Добавить симметричное шифрование (Fernet/AES-GCM от производного ключа `Settings.secret_key` или `BORMOSKLAD_CREDENTIALS_KEY`) для `marketplace_channels.credentials_json` при записи/чтении (с прозрачной миграцией существующих записей).
  4. Экранировать `wh_id` и `campaign_id` через `urllib.parse.quote(str(...), safe="")` в `adapters.py`.
- **DoD:** Юнит-тесты проверяют блокировку IPv6-mapped `::ffff:127.0.0.1`, подключение по зафиксированному IP с SNI, шифрование `credentials_json` в БД (не plaintext) и экранирование `../` в `wh_id`.

---

## PHASE 2 — Целостность учёта, Себестоимость (Python + Rust), Локи и Идемпотентность (P0)

### [ ] R4-06. Починить критические баги проведения, удаления, редактирования и `move` replay
- **Файлы:** `backend/bormosklad/api/v2/docs.py`, `backend/bormosklad/services/posting.py`, `backend/bormosklad/modules/costing/service.py`, `backend/bormosklad/modules/costing/replay.py`
- **Проблемы (C-2, C-4, C-5, C-6, C-7, H-13):**
  - `POST /api/v2/documents/{id}/trash` зовёт `soft_delete_document` без распроведения, ломая `stock_ledger` и остатки; `/restore` не проверяет `enforce_closed_period`.
  - `PUT` проведённого документа (и любая новая проводка при `bal.recalc_from IS NOT NULL`) попадает в Fast-Path поверх грязных слоёв и портит `fifo_cost_layers` / `total_cost_minor`.
  - `replay_sku_from_checkpoint` удваивает `document_lines.computed_cost_minor` на `move` (суммирует обе ноги `direction = -1` и `1`) и перетирает `has_negative_cost` комплекта.
  - `move` комплекта с накладными прибавляет полную сумму `overhead` к каждому компоненту (создание денег).
  - Каскад `move` в `replay.py` обновляет `target_wh_id` под локом `source_wh_id` без детерминированной сортировки (AB-BA deadlock).
- **Что сделать:**
  1. `v2/docs.py`: перевести `api_trash_document` на проверку `tenant.trash_enabled` + `delete_document_in_tx`; добавить `enforce_closed_period` в `api_restore_document`.
  2. `costing/service.py:66`: изменить условие на `is_backdated = (bal.recalc_from is not None) or (bal.last_moment is not None and moment < bal.last_moment)` (гарантия отсутствия Fast-Path на грязных слоях).
  3. `costing/replay.py:303-340`: для `doc_type == 'move'` суммировать только `sl.direction = 1`; для `has_negative_cost` использовать `BOOL_OR` по всем активным `stock_ledger` строкам данного `orig_doc_line_id` (добавить `has_negative_cost BOOLEAN` в `stock_ledger` или вычислять консистентно).
  4. `posting.py:825-830` и `replay.py:359, 381`: распределять `allocated_overhead_minor` строки комплекта по его компонентам через `allocate_overhead` (пропорционально исходящей себестоимости, fallback по qty).
  5. `replay.py:377-419`: устранить AB-BA deadlock — не обновлять `stock_balances` целевого склада под локом склада-источника; вместо этого ставить follow-up задачу `costing.repost_sku` (или каскадную задачу с передачей новых `inward_unit_cost_minor` и `recalc_from`), либо освобождать/перезахватывать локи в отсортированном порядке `(wh_id, sku_id)`.
- **DoD:** Интеграционные тесты подтверждают: (a) `/v2/documents/{id}/trash` полностью откатывает остатки/слои; (b) `PUT` проведённого `supply`/`demand` + replay дают 100% точные остатки и себестоимость; (c) replay `move` не удваивает `computed_cost_minor`; (d) `move` комплекта из 3 компонентов с overhead=300 добавляет ровно 300 суммарно; (e) параллельный replay встречных `move` `A↔B` проходит без deadlock.

### [ ] R4-07. Закон сохранения денег (Exact Conservation), FEFO, MRP и блокировка комплектов
- **Файлы:** `backend/bormosklad/services/posting.py`, `backend/bormosklad/modules/costing/repository.py`, `backend/bormosklad/modules/costing/service.py`, `backend/bormosklad/modules/costing/replay.py`, `backend/bormosklad/modules/catalog/repository.py`
- **Проблемы (C-8, H-14, H-15, H-16, M-16):**
  - Целочисленное усечение `//` при расчёте удельной себестоимости (`supply`+overhead, `move`, MRP выпуск, `salesreturn`) теряет до `qty - 1` минорных единиц на строку.
  - Fast-Path FEFO фильтрует архивные партии в `fetch_open_layers_for_update`, но затем перетирает `bal.total_cost_minor` суммой только неархивных слоёв, и расходится с `replay.py`.
  - `execute_production_task`: нет `FOR UPDATE` на `production_tasks` (двойное исполнение), два отдельных `lock_stock_balances` (`loss` и `enter` → риск deadlock), backdated `loss` даёт нулевую себестоимость выпуска.
  - `set_bundle_components` проверяет `stock_ledger.assortment_id = bundle_id`, что никогда не срабатывает после продаж/перемещений комплекта.
  - `_allocate_doc_overhead` падает с `KeyError` на отсутствующем SKU, распределяет накладные на услуги (`service` — деньги исчезают) и игнорирует `discount_bps`.
- **Что сделать:**
  1. Устранить потерю копеек от `//`: для приходов с известной точной суммой (`supply`+overhead, `move`, MRP `enter`) передавать и сохранять точный `inward_total_cost_minor` (или учитывать остаток округления на слое/балансе), а для `salesreturn` использовать half-up округление консистентно с `costing/service.py:308`.
  2. Согласовать политику архивных партий между Fast-Path FEFO (`costing/repository.py`, `costing/service.py`) и `replay.py`; не обнулять стоимость архивных слоёв в `stock_balances.total_cost_minor` (обновлять `bal.total_cost_minor -= total_consumed_cost`).
  3. В `execute_production_task`: заблокировать строку `production_tasks` через `FOR UPDATE`; заблокировать все `(warehouse_id, mat_id)` и `(target_wh_id, prod_id)` одним отсортированным вызовом `lock_stock_balances`; если `loss_doc` backdated — синхронно пересчитать (или запретить backdated MRP без реплея), чтобы выпуск не получил нулевую себестоимость.
  4. В `catalog/repository.py:308`: блокировать изменение состава комплекта при наличии `bundle_id` в `document_lines` любых проведённых/проводившихся документов (`d.applicable = TRUE` или наличие строк в `stock_ledger` по `orig_doc_line_id`).
  5. В `_allocate_doc_overhead`: исключать `service` строки (вес = 0), учитывать `discount_bps` для распределения по `"price"`, бросать `BormoSkladError(code=3012)` вместо `KeyError`.
- **DoD:** Интеграционные и PBT-тесты проверяют: 100% сохранение стоимости при `supply` (qty=3, overhead=100), `move` (qty=3), MRP (3 выхода); невозможность изменить состав комплекта после `demand`; потокобезопасность `execute_production_task`; совпадение Fast-Path и Replay для FEFO с архивной партией.

### [ ] R4-08. Резервы/ожидания, `STRICT_BLOCK`, маркировка, слоты, инвентаризация и чекпоинты
- **Файлы:** `backend/bormosklad/services/posting.py`, `backend/bormosklad/modules/inventory/lots_slots.py`, `backend/bormosklad/modules/inventory/inventory_count.py`, `backend/bormosklad/modules/costing/checkpoints.py`
- **Проблемы (H-17, H-18, H-19, H-20, H-21, H-22, L-14, L-16):**
  - `_release_linked_reserves` / `_release_linked_intransit` и unpost заказов игнорируют ранее снятые количества в `document_commitment_releases`, не сверяют `parent.warehouse_id == doc.warehouse_id`, не работают с комплектами; `unpost_document_in_tx` вызывает `lock_stock_balances` дважды.
  - `unpost_document_in_tx` обходит `STRICT_BLOCK` при распроведении прихода.
  - `block_reserved_shipment` проверяет остаток построчно, а не суммарно по SKU.
  - `validate_tracking_codes` пропускает дубли кодов маркировки между строками одного документа.
  - `_post_move_document` копирует `slot_id` исходного склада на целевой и не запрещает `warehouse_id == target_wh_id`.
  - `compute_inventory_discrepancies`: при наличии ячеек теряет бесслотовые товары, игнорирует отрицательный остаток (`expected < 0`) и дублирует `(a_id, None)`.
  - `posting.py:399` молча трактует неизвестный `doc_type` как расход (`-1`); `generate_monthly_checkpoint` игнорирует `checkpoint_month` и снапшотит текущее состояние.
- **Что сделать:**
  1. В `_release_linked_reserves`/`_release_linked_intransit` и unpost заказов: вычитать уже зафиксированные в `document_commitment_releases` объёмы, проверять совпадение складов, разворачивать комплекты, объединить все ключи в один `lock_stock_balances` в `unpost_document_in_tx`.
  2. В `unpost_document_in_tx`: при `stock_policy == 'STRICT_BLOCK'` и `direction == 1` проверять оконным запросом, что `MIN(running_qty) >= 0` на всех `moment >= doc.moment`, иначе `InsufficientStockError`.
  3. В `block_reserved_shipment`: агрегировать `requested_by_item[item_id] += qty` по всем развёрнутым строкам документа до сравнения с `stock_qty - reserve_qty`.
  4. В `validate_tracking_codes`: валидировать все коды документа одним батчем с проверкой межстрочных дублей в Python до запроса в БД.
  5. В `_post_move_document`: использовать `line.target_slot_id` (или `None`) на целевом складе и запрещать `doc.warehouse_id == doc.target_wh_id` (если слоты не различаются).
  6. В `compute_inventory_discrepancies`: обрабатывать `expected != 0` (отрицательный → `enter`, положительный → `loss`), учитывать `(a_id, None)` в `seen_slots` и вычислять неслотовый остаток как `wh_balances[a_id] - sum(slot_balances[a_id, *])`.
  7. В `posting.py:399`: проверять `doc.doc_type in OUTWARD_DOC_TYPES`, иначе `BormoSkladError`; в `generate_monthly_checkpoint` валидировать соответствие `cutoff_moment` и `checkpoint_month`.
- **DoD:** Интеграционные тесты покрывают все 7 сценариев (частичные отгрузки по заказу, unpost прихода в `STRICT_BLOCK`, 2 строки одного SKU сверх свободного остатка, дубль КИЗ в двух строках, `move` с `target_slot_id`, инвентаризация со смешанными слотами и отрицательным остатком).

### [ ] R4-09. Идемпотентность `sync_id`, `PUT null`, атрибуты, сценарии и schema drift
- **Файлы:** `backend/bormosklad/modules/docs/repository.py`, `backend/bormosklad/modules/catalog/repository.py`, `backend/bormosklad/modules/catalog/entities_repo.py`, `backend/bormosklad/modules/catalog/attributes.py`, `backend/bormosklad/modules/catalog/tables.py`, `backend/bormosklad/modules/catalog/schemas.py`, `backend/bormosklad/modules/docs/scenarios.py`, `backend/bormosklad/modules/docs/tables.py`, `backend/bormosklad/modules/inventory/tables.py`, `backend/bormosklad/modules/finance/service.py`, `backend/bormosklad/services/posting.py`
- **Проблемы (H-23, M-13, M-15, M-17, M-18, M-19, M-20, L-15, N-1..N-6):**
  - TOCTOU race на `sync_id` (`SELECT` → `INSERT` → 500) + конфликт с soft-deleted документами.
  - Явный `null` на `NOT NULL` полях в `PUT` (`name`, `doc_number`, `archived`, `overhead_minor`) → HTTP 500 `NotNullViolation`.
  - `sync_entity_attributes`: `bool("false") == True`, ранний `return` до `DELETE`, неполный `tbl_map`, не обновляется `updated_at`, N+1 `INSERT`, нет обработки `InvalidOperation`/`ValueError`.
  - `scenarios.py`: порядок операторов ломает `!=` при `"=="` в строке, регистрозависимый `OR`/`AND`, не используется `action_params`, `trigger_event` не `Literal`, `UNPOST` → `"CREATE"`.
  - Ранние `return` в `posting.py` (услуги, unpost заказов) пропускают `run_matching_scenarios` и метрики.
  - Schema drift: `warehouses.description` из `pgroll/0001_warehouse_description.json` отсутствует в `catalog/tables.py` и `schemas.py`; нет `sa.Table` для `document_commitment_releases`, `automation_scenarios`, `entity_attribute_index`; мелкие nits (`sa.Uuid`, `sa.Identity(always=True)`, mutable default `{}`).
- **Что сделать:**
  1. Перевести `sync_id`-вставки в `docs`, `catalog` и `finance` на `ON CONFLICT DO NOTHING` + fallback `SELECT` (внутри savepoint) и корректно обрабатывать soft-deleted записи.
  2. В `*Update` Pydantic-схемах добавить `@field_validator` на `NOT NULL` поля, возвращающий 422 / Remap 1005 при явном `None`.
  3. Починить все 6 багов `sync_entity_attributes` (перенести `DELETE` выше `if not defs`, строгий парсер `bool`, полный `tbl_map` для всех видов документов и ассортимента, `updated_at = NOW()`, батч-`INSERT`, `BormoSkladError` на невалидных типах).
  4. Переписать парсер условий в `scenarios.py` (левый оператор с учётом кавычек, case-insensitive `AND`/`OR`), добавить `Literal["CREATE", "POST", "UNPOST"]`, передавать `action_params`, исправить маппинг `UNPOST`, заменить `{}` на `Field(default_factory=dict)`.
  5. Гарантировать вызов `run_matching_scenarios` и `observe_doc_posting_ms` на всех ветках `posting.py`.
  6. Добавить `description` в `warehouses_table` / `Warehouse*` схемы (после применения `pgroll` / в `0009`), добавить `sa.Table` для недостающих таблиц, поправить `sa.Uuid` → `postgresql.UUID(as_uuid=True)`, `sa.Identity(always=True)`, и валидацию дубликатов `component_id` в `set_bundle_components`.
- **DoD:** Параллельные `POST` с одним `sync_id` возвращают 200/201 без 500; `PUT {"name": null}` даёт 400/422; `sync_entity_attributes` корректно сохраняет `"false"` как `False` и синхронизирует `demand`/`bundle`; сценарии с `!=` и `action_params` работают на `POST` и `UNPOST`.

### [ ] R4-10. Исправления, оптимизация и расширение `proptest` в Rust-ядре (`crates/bormosklad-core/`)
- **Файлы:** `crates/bormosklad-core/src/costing.rs`, `crates/bormosklad-core/src/remap_filter.rs`, `crates/bormosklad-core/src/printing.rs`, `crates/bormosklad-core/src/lib.rs`, `crates/bormosklad-core/python/bormosklad_core/__init__.py`, `crates/bormosklad-core/python/bormosklad_core/__init__.pyi`, `crates/bormosklad-core/tests/costing_proptest.rs`, `backend/bormosklad/modules/costing/replay.py`, `backend/bormosklad/modules/costing/checkpoints.py`, `backend/bormosklad/modules/printing/service.py`
- **Проблемы (H-26, H-27, H-28, H-29, H-30, H-31, M-23, M-24, M-25, M-26, M-27, L-19):**
  - `render_document_pdf` возвращает `Vec<u8>` (`list[int]`), нарушая `__init__.pyi` (`-> bytes`), и бросает `BormoSkladCostingError`.
  - `parse_decimal_scaled` портит отрицательные дроби (`"-0.5"` → `+500_000`, `"-1.5"` → `-500_000`).
  - `last_outward_unit_cost` не сохраняется в `ReplayResult` / чекпоинте (ломает эквивалентность при возвратах) и использует unchecked `*` + `.unwrap_or(0)`.
  - Не валидируются отрицательные `unit_cost_minor`, `initial_layers`, `initial_deficit`; AVCO делает `.max(0)`; FEFO сортирует слои за $O(M \cdot L \log L)$; `allocate_overhead_exact` пропускает проверку весов при `total == 0`.
  - `split_unescaped_semicolons` ломается на `\\;`; `remap_filter.rs` принимает невалидные UUID и делает `.trim()` значений.
  - `printing.rs`: unchecked арифметика и неверное округление отрицательных сумм; хардкод `"RUB"`; усечение субкопеек; `sanitize_zpl_code` не экранирует `_` (`_5f`) и `\x1d` (`_1d`) при `^FH_`; TSPL не чистит control-байты; неизвестный `barcode_type` не валидируется.
  - Пробелы в `proptest` (`is_sales_return`, дробные чекпоинты, AVCO conservation, нулевые веса, `remap_filter`, `printing`).
- **Что сделать:**
  1. `lib.rs` + `__init__.py` + `__init__.pyi`: добавить `BormoSkladPrintingError`; в `render_document_pdf` возвращать `PyResult<Bound<'py, PyBytes>>` и убрать костыль `bytes(...)` в `printing/service.py`.
  2. `costing.rs`:
     - Добавить `last_outward_unit_cost_minor: i64` в `ReplayResult` и `initial_last_outward_unit_cost_minor: i64 = 0` в `replay_*_batch` (протянуть через `checkpoints.py` и `replay.py`); заменить умножения на `checked_mul` с возвратом `CostingError::Overflow`.
     - Валидировать `unit_cost_minor >= 0`, `remaining_qty_scaled >= 0`, `initial_deficit_qty_scaled >= 0`, несовместимость открытых слоёв и дефицита, и веса >= 0 до раннего возврата в `allocate_overhead_exact`.
     - Перевести FEFO на `BinaryHeap` ($O((M+L)\log L)$); переиспользовать `consume_from_layer` в FIFO; детерминированно сортировать `initial_layers`.
  3. `remap_filter.rs`: корректно обрабатывать `\\` перед `\;` в `split_unescaped_semicolons`; проверять строгий формат UUID `8-4-4-4-12`; убрать `.trim()` со значений фильтра.
  4. `printing.rs`: починить знак и `checked_*` в `parse_decimal_scaled` и `compute_selling_line_sum_minor`; читать валюту из JSON; округлять копейки `(abs + 50) / 100`; экранировать `_` → `_5f` и `\x1d` → `_1d` в ZPL `^FH_`; чистить ASCII control chars в TSPL; валидировать `barcode_type` и размеры.
  5. `costing_proptest.rs`: добавить `proptest!` для `is_sales_return=true` через чекпоинт, дробных чекпоинтов, AVCO conservation, нулевых весов overhead, `remap_filter` и `printing`; заменить `as_secs_f64()` на `Duration::from_secs(1)`.
  6. Пересобрать нативное расширение (`uv run maturin develop -m crates/bormosklad-core/Cargo.toml`).
- **DoD:** `cargo clippy --workspace --all-targets -- -D warnings` и `cargo test --workspace` зелёные; `isinstance(bormosklad_core.render_document_pdf(...), bytes)` равно `True`; все новые proptest проходят.

---

## PHASE 3 — Исправления API (v2, Remap 1.2, POS 1.0), Воркеров и Производительности (P0–P1)

### [ ] R4-11. Исправить все критические и средние баги API v2, Remap 1.2, POS 1.0 и MCP
- **Файлы:** `backend/bormosklad/modules/integrations/webhooks.py`, `backend/bormosklad/api/v2/docs.py`, `backend/bormosklad/api/pos10/router.py`, `backend/bormosklad/api/remap12/router.py`, `backend/bormosklad/api/remap12/context_and_ops.py`, `backend/bormosklad/api/remap12/filter_compiler.py`, `backend/bormosklad/api/remap12/reports.py`, `backend/bormosklad/api/remap12/dataloader.py`, `backend/bormosklad/modules/reporting/service.py`, `backend/bormosklad/api/mcp_router.py`, `backend/bormosklad/modules/iam/rbac.py`
- **Проблемы (C-3, H-1, H-2, H-11, M-1, M-3, M-4, M-5, M-6, M-7, M-14, L-3, L-4, L-9, L-10, L-13):**
  - `Decimal` крашит `Jsonb(payload)` в `enqueue_webhook_deliveries`.
  - Route shadowing `GET /api/v2/documents/states` перекрыт `/{document_id}`.
  - `pos_retail_return` проверяет остаток на складе; `pos_retail_demand` проверяет остаток до проверки `sync_id`.
  - `replay_dlq_entry` и `record_delivery_failure_to_dlq` падают с `AssertionError` (500) вместо 404.
  - Remap 1.2 не проверяет `doc.doc_type == entity_type` на `PUT`/`DELETE`/bulk-delete/`export`/`trash`/`restore`; отсутствует `MAX_BODY_BYTES` на `PUT` и bulk `DELETE`.
  - 4 бага в `filter_compiler.py` (`attr.` на `organization`/`store`, `attr.<uuid>=` падает на приведении типов, `isDeleted!=true`, сырой `ValueError` на невалидном UUID) + хвостовая `;` и направление в `compile_remap_order`.
  - `report/stock/all` не агрегирует по `assortment_id`; `report/profit/{group_by}` молча подставляет `"product"`; `get_counterparty_settlements_report` игнорирует `currency_rate`.
  - `dataloader.py:_apply_at_level` падает при `expand=positions`; пагинация теряет query-параметры в `nextHref`/`previousHref`.
  - `mcp_router.py:92` `UUID(wh_arg)` вне `try/except`; `set_closed_period` на naive `datetime` использует локальную TZ вместо UTC.
- **Что сделать:**
  1. `webhooks.py`: пре-сериализовать `payload` через `orjson` с `Decimal`-конвертером перед `Jsonb(...)`; заменить `assert row is not None` на `None` / 404.
  2. `v2/docs.py`: перенести `/states` и `/scenarios` выше `/{document_id}`.
  3. `pos10/router.py`: убрать проверку `available_qty < needed` из `pos_retail_return`; в `pos_retail_demand` проверять `sync_id` до проверки остатков.
  4. `remap12/router.py` и `context_and_ops.py`: валидировать `doc_type == entity_type` (иначе 404 code 1021); добавить `MAX_BODY_BYTES` на `PUT` и bulk `DELETE`; передавать `extra_params` в `build_meta_array`.
  5. `filter_compiler.py`: брать `tbl_tid_col` из `allowlist["id"].table.c.tenant_id`, проверять `raw_value == ""` до парсинга `Decimal`/`datetime`/`UUID`, инвертировать `isDeleted` при `!=`, ловить `ValueError` → `BormoSkladError(code=1030)`, игнорировать пустой хвост `;` и валидировать `asc`/`desc` в `compile_remap_order`.
  6. `remap12/reports.py` и `reporting/service.py`: агрегировать `report/stock/all` по `assortment_id`; возвращать 404 на неизвестном `group_by`; учитывать `currency_rate` в `get_counterparty_settlements_report`.
  7. `dataloader.py:195`: добавить `if isinstance(href, str) and seg in field_table_map:`.
  8. `mcp_router.py:92`: обернуть `UUID(str(wh_arg))` в `try/except` → JSON-RPC `-32602`; в `iam/rbac.py:343` при `tzinfo is None` делать `.replace(tzinfo=UTC)`.
- **DoD:** Все перечисленные баги закрыты регрессионными тестами; `POST /api/remap/1.2/entity/demand` с активным вебхуком успешно проходит и ставит задачу доставки.

### [ ] R4-12. Оптимизация производительности (убрать N+1), надёжность воркеров, МП, ГИС МТ и очистка dead code
- **Файлы:** `backend/bormosklad/services/posting.py`, `backend/bormosklad/modules/costing/service.py`, `backend/bormosklad/workers/tasks.py`, `backend/bormosklad/modules/integrations/marketplaces/adapters.py`, `backend/bormosklad/api/pos10/router.py`, `backend/bormosklad/modules/retail/marking.py`, `backend/bormosklad/modules/integrations/mcp/server.py`, `backend/bormosklad/api/v2/integrations.py`, `backend/bormosklad/modules/finance/service.py`
- **Проблемы (M-11, M-12, M-22, L-5, L-11, N-1):**
  - N+1 запросы в `posting.py` и `costing/service.py` (комплекты, `upsert_lot_slot_balance`, `update_layer_remaining_qty`, дублирование апдейтов/задач в `unpost_document_in_tx`).
  - Воркеры: гонка `get_worker_pool()`, отсутствие атомарного захвата `webhook_deliveries` (`PENDING -> IN_PROGRESS`), монолитная транзакция чекпоинтов на весь каталог, отсутствие `try/except` по тенантам в cron fan-out.
  - `fetch_stocks` маркетплейсов молча возвращает `0` при HTTP 4xx/5xx.
  - `HttpGisMtClient` создаётся заново на каждый запрос (кэш CDN не работает) и не проверяет `https://` у возвращённых CDN-хостов.
  - Нет периодической задачи авто-создания будущих месячных партиций `stock_ledger` и `audit_events`.
  - Dead code (`_DOC_TYPE_ADAPTER`, `_ = list_assortment`, избыточный `NOT (...)` в `get_pnl_report`).
- **Что сделать:**
  1. Убрать N+1: загружать `bundle_components` одним запросом по всем `bundle_id` документа; сделать батч-`UNNEST` для `upsert_lot_slot_balance` и `update_layer_remaining_qty`; дедуплицировать `(wh_id, item_id)` в `unpost_document_in_tx`.
  2. В `workers/tasks.py`: защитить `_worker_pool` через `asyncio.Lock`; захватывать `webhook_deliveries` атомарно (`UPDATE ... SET status = 'IN_PROGRESS' WHERE id = %s AND status = 'PENDING' RETURNING ...`); коммитить чекпоинты батчами/по-SKU; обернуть каждый тенант в cron fan-out в `try/except` с логированием; добавить ежемесячную cron-задачу `ensure_future_partitions_task` (создаёт партиции на +3 месяца вперёд с `REVOKE ALL ... FROM bormosklad_app`).
  3. В `adapters.py`: при HTTP `>= 400` в `fetch_stocks` поднимать исключение (или исключать упавшие батчи из `out`), не подменяя остаток нулём.
  4. Вынести синглтон `HttpGisMtClient` в `app.state` (с закрытием в `lifespan`) и валидировать `https://` на хостах `/cdn/info`.
  5. Удалить dead code в `mcp/server.py`, `v2/integrations.py`, `finance/service.py`.
- **DoD:** Юнит- и интеграционные тесты проверяют: отсутствие двойной доставки вебхука, падение одного тенанта не прерывает cron для остальных, `fetch_stocks` на HTTP 500 не зануляет остатки, кэш CDN `HttpGisMtClient` переиспользуется между запросами.

---

## PHASE 4 — Production DevOps: Docker, Compose, Helm, Makefile и CI/CD (P1–P2)

### [ ] R4-13. Переписать `Dockerfile` и добавить `.dockerignore`
- **Файлы:** `Dockerfile`, `.dockerignore`
- **Проблемы (C-11):** игнорирует `uv.lock`, ставит unpinned пакеты, использует `:latest` образы, ставит `-e .`, нет `.dockerignore`, нет `HEALTHCHECK`.
- **Что сделать:**
  1. Создать `.dockerignore` (исключить `.git`, `.venv`, `target`, `frontend/node_modules`, `frontend/dist`, `.pytest_cache`, `.ruff_cache`, `.hypothesis`, `*.tsbuildinfo`, `docs/`).
  2. В `Dockerfile` зафиксировать версии и digest всех базовых образов (`maturin`, `uv`, `python:3.13-slim`).
  3. Собрать wheel `bormosklad-core` в Rust-stage, установить зависимости строго по `uv.lock` (`uv sync --frozen --no-dev --no-editable`) и скопировать wheel/venv в non-root `runtime` stage.
  4. Добавить `HEALTHCHECK` на `http://127.0.0.1:8000/health/live`.
- **DoD:** `docker build .` проходит воспроизводимо, образ запускается от non-root пользователя, `import bormosklad_core` и `/health/live` работают.

### [ ] R4-14. Починить `docker-compose.yml` и `docker-compose.dev.yml`
- **Файлы:** `docker-compose.yml`, `docker-compose.dev.yml`, `.env.example`, `migrations/apply_all.sh` (или Python-раннер миграций)
- **Проблемы (C-11, L-21):** `procrastinate schema --apply || true` глотает ошибки, не применяет инкрементальные SQL-миграции на существующем volume и не выдаёт `GRANT ... TO bormosklad_app` → `api`/`worker` падают; хардкод паролей и пустые секреты; открытые порты `0.0.0.0`; нет healthchecks для `worker`/`gotenberg`.
- **Что сделать:**
  1. Создать идемпотентный скрипт/команду миграции (`bormosklad-migrate-db` или `migrations/apply_all.py`), которая ведёт таблицу `schema_migrations`, применяет новые `migrations/sql/*.sql` (учитывая `CONCURRENTLY` вне транзакции), применяет `procrastinate schema --apply` (без `|| true` с проверкой существования схемы) и выполняет `GRANT ... TO bormosklad_app` + `REVOKE` на child-партициях.
  2. Обновить `docker-compose.yml`: использовать новый раннер в сервисе `migrate`, прокинуть `BORMOSKLAD_SECRET_KEY`, `BORMOSKLAD_ADMIN_API_KEY`, `VENDOR_JWT_SECRET` из `.env` с `:?`, привязать порты PG и Gotenberg к `127.0.0.1`, добавить healthchecks для `worker` и `gotenberg`.
  3. В `docker-compose.dev.yml` привязать порты к `127.0.0.1`.
- **DoD:** `docker compose up --build` на чистом и повторном запуске поднимает `postgres`, `migrate` (exit 0), `api` (healthy) и `worker` (healthy), постановка и исполнение задачи Procrastinate под `bormosklad_app` проходит без `permission denied`.

### [ ] R4-15. Довести Helm-чарт, `Makefile`, `pyproject.toml` и `.github/workflows/ci.yml` до production-стандарта
- **Файлы:** `deploy/helm/bormosklad/templates/_helpers.tpl`, `deploy/helm/bormosklad/templates/workloads.yaml`, `deploy/helm/bormosklad/templates/migration-job.yaml`, `deploy/helm/bormosklad/values.yaml`, `Makefile`, `pyproject.toml`, `.github/workflows/ci.yml`
- **Проблемы (C-12, M-32, L-20):** Helm не поднимется на чистом кластере (PgBouncer без auth, нет migration Job, нет `-c jit=off`, нет `_helpers.tpl`, `securityContext`, проб, лимитов, HPA/PDB/NetworkPolicy); `Makefile` `migrate-up` без Procrastinate/grants; `ci.yml` без `permissions`, `docker build`, `helm lint`, unpinned `squawk-cli`; `import-linter` не запрещает `api -> modules.*.repository`.
- **Что сделать:**
  1. Helm-чарт:
     - Добавить `_helpers.tpl` с `{{ .Release.Name }}`; поддержать `existingSecret` и убрать дефолтные пароли; добавить `VENDOR_JWT_SECRET` и `BORMOSKLAD_ENV=production`.
     - Исправить PgBouncer (`{{- if .Values.pgbouncer.enabled }}`, `DB_USER`/`DB_PASSWORD`/`AUTH_TYPE`, `replicas: 2`, пробы, ресурсы).
     - Добавить `pre-install,pre-upgrade` Helm hook `Job` для применения SQL + Procrastinate миграций и грантов.
     - Добавить `-c jit=off` для PostgreSQL 18 StatefulSet, `securityContext` (`runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`), `startupProbe`/`livenessProbe`/`readinessProbe`, `resources`, опциональные `HPA`, `PDB`, `NetworkPolicy`, `Ingress` и `ServiceMonitor`.
  2. `Makefile`: добавить Procrastinate + `GRANT` в `migrate-up`, сделать DB-параметры переопределяемыми (`?=`), добавить `cargo fmt --all -- --check` и `migrate-lint` в `make check`.
  3. `pyproject.toml`: добавить контракт `import-linter` запрещающий `bormosklad.api` импортировать `bormosklad.modules.*.repository`, включить `bormosklad.cli` в контракты, добавить `crates/bormosklad-core/python` в `basedpyright.include`.
  4. `.github/workflows/ci.yml`: добавить `permissions: contents: read`, зафиксировать версию `squawk-cli@<ver>`, добавить шаги `docker build`, `helm lint deploy/helm/bormosklad` и проверку `frontend`.
- **DoD:** `helm lint deploy/helm/bormosklad` и `helm template` без ошибок; `make check` и `make arch-check` проходят (после рефакторинга прямого импорта в `api/v2/integrations.py:155`).

---

## PHASE 5 — Реальная печать (Typst + Gotenberg), Фискализация, CommerceML, Мигратор и OLAP (P2–P3)

### [ ] R4-16. Интегрировать настоящий Typst в `bormosklad-core` и подключить Gotenberg
- **Файлы:** `crates/bormosklad-core/Cargo.toml`, `crates/bormosklad-core/src/printing.rs`, `crates/bormosklad-core/templates/*.typ`, `crates/bormosklad-core/fonts/*`, `backend/bormosklad/modules/printing/service.py`, `backend/bormosklad/modules/printing/gotenberg.py`, `backend/bormosklad/api/v2/integrations.py`, `backend/bormosklad/api/remap12/context_and_ops.py`
- **Проблемы (C-9, Stub #1, #6):** вместо Typst используется сырой `%PDF-1.4` с битой кириллицей и одинаковыми 8-строчными формами; `GotenbergOfficeAdapter` не подключён к API.
- **Что сделать:**
  1. Добавить `typst` + `typst-pdf` (или `typst-as-lib`) в `crates/bormosklad-core/Cargo.toml`, встроить открытый кириллический шрифт (Liberation Sans / PT Sans, OFL/Apache).
  2. Сверстать полноценные `.typ` шаблоны для всех 5 первичных документов: `upd` (УПД), `torg12` (ТОРГ-12), `invoice` (Счёт на оплату), `act` (Акт выполненных работ), `picking_list` (Лист сборки) — с реквизитами сторон (ИНН/КПП/адрес/банк), табличной сеткой, НДС, итогом прописью, подписями и пагинацией.
  3. Подключить `GotenbergOfficeAdapter` (при включённом `gotenberg_url`) к эндпоинтам печати пользовательских `.docx`/`.xlsx` шаблонов (`/api/v2/printing/custom`, Remap 1.2 `/export`).
- **DoD:** PDF-документы рендерятся за ~15–50 ms, проходят проверку извлечения кириллического текста (`pypdf`/`pdftotext`) без битых глифов, содержат полную таблицу и реквизиты; тест Gotenberg через `httpx.MockTransport` проверяет конвертацию `.xlsx` → PDF.

### [ ] R4-17. Реализовать реальный адаптер Фискализации (Fiscal API 1.0 / ОФД / ККТ)
- **Файлы:** `backend/bormosklad/modules/retail/service.py`, `backend/bormosklad/modules/retail/fiscal_adapter.py`, `backend/bormosklad/api/pos10/router.py`
- **Проблемы (Stub #2, N-1):** `retail/service.py:233-307` хардкодит `fn_number="9999078900001234"`, фабрикует `fiscal_doc_sign`, `build_fiscal_signature` не используется.
- **Что сделать:**
  1. Выделить интерфейс `FiscalAdapter` (реализации: `HttpFiscalApi10Adapter` с RSA-подписью `X-Lognex-Fiscal-Signature`, `X-Lognex-Fiscal-Account-Id`, передачей Тега 1260 из ГИС МТ и получением реальных `fn_number`/`fiscal_doc_number`/`fiscal_doc_sign`/PDF чека; плюс `StubFiscalAdapter` строго для dev/test).
  2. Подключить реальный адаптер в `pos10/router.py` через DI/конфиг (запретить `StubFiscalAdapter` при `env == "production"`).
- **DoD:** Юнит- и интеграционные тесты проверяют формирование RSA-подписи, передачу Тега 1260 (`1262..1265`), сохранение реальных фискальных реквизитов из ответа адаптера и ошибку при недоступности ККТ.

### [ ] R4-18. Завершить CommerceML 2.08 (персистентность в БД) и входящие заказы маркетплейсов
- **Файлы:** `backend/bormosklad/modules/integrations/commerceml/exchange.py`, `backend/bormosklad/api/v2/integrations.py`, `backend/bormosklad/modules/integrations/marketplaces/adapters.py`, `backend/bormosklad/workers/tasks.py`
- **Проблемы (Stub #4, #8, L-8):** `POST /api/v2/integrations/commerceml/import` только парсит XML, но не записывает товары/цены/остатки в БД; проверка размера XML идёт после декодирования; запятая `"12,50"` вызывает 500; `orders.xml` не подключён; маркетплейсы не принимают заказы (FBS/FBO).
- **Что сделать:**
  1. В `commerceml/exchange.py`: проверять `len(raw_bytes) <= MAX_XML_BYTES` **до** декодирования; нормализовать `,` → `.` при парсинге `Decimal` с обработкой `InvalidOperation`; парсить `<Штрихкод>`, `<Количество>`, `<СтавкиНалогов>`.
  2. В `api/v2/integrations.py`: реализовать реальный upsert импортированных товаров, цен и начальных остатков в БД внутри `tenant_tx` (по `external_code` / `sync_id`); подключить эндпоинты импорта/экспорта `orders.xml`.
  3. Добавить в адаптеры Ozon/Wildberries/Yandex Market метод `fetch_new_orders(...)` и Procrastinate-задачу создания `customerorder` (с резервом и `sync_id = f"{channel}:{external_order_id}"`).
- **DoD:** Интеграционный тест импортирует `import.xml` + `offers.xml` с `"12,50"` и `windows-1251` и проверяет появление товаров и цен в PostgreSQL; тест синка заказов МП идемпотентно создаёт `customerorder` с резервом.

### [ ] R4-19. Довести CLI-мигратор `bormosklad-migrate` до полного переноса из МойСклад
- **Файлы:** `backend/bormosklad/cli/migrate_moysklad.py`, `backend/tests/unit/test_phase4_migrator_metrics_and_tier3.py`
- **Проблемы (Stub #5):** переносит только `product`; не переносит организации, склады, контрагентов, варианты/комплекты/услуги, начальные остатки (`enter`) и открытые заказы; не шлёт `Accept-Encoding: gzip`; не проверяет per-item `errors` в bulk HTTP 200; принимает токены только через CLI-флаги.
- **Что сделать:**
  1. Добавить чтение токенов из env (`MOYSKLAD_TOKEN`, `BORMOSKLAD_TOKEN`) с fallback на CLI-аргументы; всегда отправлять `Accept-Encoding: gzip`.
  2. Реализовать полный порядок миграции: `organization` → `store` → `counterparty` → `productfolder` → `product` / `variant` / `service` / `bundle` → начальные остатки (`/report/stock/bystore` → документы `enter` через `transform_opening_enter_payload`) → открытые `customerorder`/`purchaseorder`.
  3. Парсить per-item `errors` в bulk-ответах Remap 1.2, вести прогресс/отчёт и поддерживать resume по `syncId`.
- **DoD:** Тесты через `httpx.MockTransport` проверяют полный цикл миграции всех сущностей + остатков + обработку частичных ошибок bulk-ответа + `--dry-run`.

### [ ] R4-20. Подключить OLAP / ClickHouse Tier 3 и воркер `async_tasks`
- **Файлы:** `backend/bormosklad/modules/reporting/olap.py`, `backend/bormosklad/api/v2/finance.py`, `backend/bormosklad/workers/tasks.py`, `backend/bormosklad/api/remap12/context_and_ops.py`
- **Проблемы (Stub #6, #7):** `olap.py` не подключён к API/воркерам и не передаёт auth-заголовки ClickHouse (`X-ClickHouse-User`/`X-ClickHouse-Key`); нет воркера исполнения `async_tasks`.
- **Что сделать:**
  1. Добавить auth-заголовки в `ClickHouseTier3Exporter`, подключить периодическую Procrastinate-задачу выгрузки витрин и v2-эндпоинт `/api/v2/reporting/olap/profit` (с проверкой `can_view_cost` и ABAC).
  2. Добавить Procrastinate-задачу `execute_async_task` для реального асинхронного выполнения тяжёлых отчётов/экспортов с обновлением `async_tasks.status` (`PENDING -> RUNNING -> DONE/ERROR`) и `result_url`.
- **DoD:** Интеграционные тесты проверяют жизненный цикл `async_tasks` и вызов OLAP-эндпоинта.

---

## PHASE 6 — Web Frontend (`frontend/`) и Desktop POS (`apps/pos/`) (P3)

### [ ] R4-21. Устранить все баги, утечки и пробелы гигиены в `frontend/`
- **Файлы:** `frontend/tsconfig.tsbuildinfo`, `.gitignore`, `frontend/package.json`, `frontend/vite.config.ts`, `frontend/src/main.tsx`, `frontend/src/App.tsx`, `frontend/src/api/client.ts`, `frontend/src/components/CatalogScreen.tsx`, `frontend/src/components/DocumentsScreen.tsx`, `frontend/src/components/LabelEditor.tsx`, `frontend/src/sdk/vendorWidgetSdk.ts`
- **Проблемы (H-32, H-34, H-35, M-28, M-29, M-30, L-21):**
  - `tsconfig.tsbuildinfo` закоммичен в git.
  - `App.tsx`: нет `try/catch`, нет обработки 401/403, потеря сессии при F5, нет `<form>`, лишний рефетч всех 5 эндпоинтов при смене склада.
  - `DocumentsScreen.tsx`: `NaN` в цене, пустой `assortment_id` при асинхронной загрузке, нет кнопок добавить/удалить строку, нет селекторов товара/организации/контрагента, нет `Idempotency-Key` и double-submit guard, хардкод `"upd"`.
  - `client.ts`: утечка `URL.createObjectURL`, игнорирование `next_cursor` (обрезание списков на 50/100/200), неэкранированные query-параметры.
  - `LabelEditor.tsx`: POST на каждый символ без debounce/`AbortController`, нет выбора `barcode_type`, нет clamping размеров и кнопок Copy/Download.
  - `vendorWidgetSdk.ts`: принимает `postMessage` с любого origin при опущенном `parentOrigin`.
  - `CatalogScreen.tsx`: `BigInt` падает на научной нотации, нет поиска/сортировки; нет a11y (`<label>`/`aria-label`) и скриптов `lint`/`test`.
- **Что сделать:**
  1. `git rm --cached frontend/tsconfig.tsbuildinfo` и добавить `*.tsbuildinfo` в `.gitignore`.
  2. Починить все перечисленные баги в `App.tsx`, `DocumentsScreen.tsx`, `client.ts` (`URLSearchParams`, пагинация, `URL.revokeObjectURL`), `LabelEditor.tsx` (debounce 250ms, `AbortController`, `barcode_type`, Copy/Download), `vendorWidgetSdk.ts` (`if (event.origin !== targetOrigin) return;`), `CatalogScreen.tsx` (безопасный парсинг чисел + поиск/сортировка) и добавить a11y (`<label htmlFor>`, `aria-label`, `<form>`).
  3. Заменить beta `react-data-grid` (или зафиксировать стабильную совместимую с React 19 версию), добавить `lint` (ESLint/Biome) и `test` (Vitest) в `frontend/package.json`, параметризовать `VITE_API_PROXY_TARGET` в `vite.config.ts`.
- **DoD:** `npm run build`, `npx tsc --noEmit`, `npm run lint` и `npm test` в `frontend/` проходят с 0 ошибок.

### [ ] R4-22. Расширить Web Frontend до полного ERP-покрытия спецификации
- **Файлы:** `frontend/src/**`
- **Проблемы (H-33):** реализованы только 3 базовых экрана; отсутствуют CRUD и ключевые модули ERP.
- **Что сделать:**
  1. Подключить клиентский роутинг (TanStack Router) и единый layout с навигацией по модулям.
  2. Реализовать экраны: Каталог (CRUD товаров/вариантов/комплектов/услуг/папок/типов цен), Контрагенты/Организации/Склады, Документы (просмотр/редактирование/проведение/распроведение/удаление/поиск/фильтры/выбор шаблона печати), Склад (реестр движений, ячейки, инвентаризация), Финансы (платежи, ДДС, ОПиУ, взаиморасчёты), MRP (техкарты, производственные задания), Розница (точки, смены, чеки), Интеграции (маркетплейсы, вебхуки + DLQ replay, CommerceML), IAM (сотрудники, роли/ABAC, закрытые периоды, журнал аудита).
- **DoD:** Все основные потоки работают end-to-end через `/api/v2/` с соблюдением прав `can_view_cost` и пагинацией 100k+ строк через TanStack Virtual.

### [ ] R4-23. Довести Desktop POS (`apps/pos/`) до рабочего Tauri v2 приложения
- **Файлы:** `apps/pos/package.json`, `apps/pos/index.html`, `apps/pos/vite.config.ts`, `apps/pos/tsconfig.json`, `apps/pos/src/**/*`, `apps/pos/src-tauri/Cargo.toml`, `apps/pos/src-tauri/build.rs`, `apps/pos/src-tauri/tauri.conf.json`, `apps/pos/src-tauri/capabilities/*`, `apps/pos/src-tauri/src/main.rs`, `apps/pos/src-tauri/src/lib.rs`, `apps/pos/src-tauri/src/sqlite_wal.sql`
- **Проблемы (C-10, H-36, M-31):** незапускаемый скелет (`rlib` без `tauri`, `main.rs`, `index.html`), зависание `SENDING` при краше, потеря `payload_json`/`receipt_type` в `claim_pending()`, `PRAGMA synchronous = NORMAL`, мок `validate_marking_permissive`, ESC/POS command injection в `encode_cp866`, отсутствие CSP/capabilities/keyring.
- **Что сделать:**
  1. Исправить `SqliteWalStore` и `sqlite_wal.sql`: перенести `sync_state` в схему + композитный индекс `(sync_state, created_at)`, включить `PRAGMA synchronous = FULL;` и `PRAGMA foreign_keys = ON;`, сбрасывать зависшие `SENDING -> PENDING` в `init()`, возвращать `receipt_type` и `payload_json` из `claim_pending()`.
  2. Исправить `encode_cp866`: фильтровать/экранировать управляющие байты `0x00..=0x1F` (кроме `\n`), округлять копейки `(abs + 50) / 100`, добавить печать позиций, НДС и фискального QR.
  3. Заменить мок `validate_marking_permissive` на реальный async HTTP-клиент (`reqwest`, таймаут 1.5s) к ГИС МТ True API + Local Module + строгий парсер GS1 DataMatrix (GTIN 14 цифр, AI 21, GS `\x1d`, криптохвост AI 91/92/93).
  4. Собрать полноценное Tauri v2 приложение (`tauri`, `tauri-build`, `main.rs`, `capabilities`, строгий `CSP`, `keyring` для токенов, `#[tauri::command]` IPC) с кассовым UI (корзина, скидки, оплата нал/карта/СБП, смены, возвраты) и фоновым синхронизатором `/api/posap/1.0/`.
- **DoD:** `cargo test --manifest-path apps/pos/src-tauri/Cargo.toml` и сборка `apps/pos` проходят; тест crash-recovery подтверждает сброс `SENDING -> PENDING` и синхронизацию 1000 офлайн-чеков без дубликатов; тест подтверждает блокировку ESC/POS инъекции.

---

## PHASE 7 — Верификация нефункциональных целей, SDK Contract & Load Tests (P3)

### [ ] R4-24. Contract-тесты с официальными SDK МойСклад и нагрузочные бенчмарки Tier 3
- **Файлы:** `backend/tests/contract/*`, `backend/tests/load/*` (или `scripts/bench_*`)
- **Проблемы (Discrepancies из `bormosklad_python_rust.md` §1.1, §5.4, §6.1):** нет прогона реальных SDK-клиентов (Python/TS) против `/api/remap/1.2/`; нет воспроизводимых бенчмарков целевых SLA (P95 < 50 ms на 100k SKU, 10M кастомных атрибутов < 5 ms `EXPLAIN ANALYZE`, 20k FIFO replay < 50 ms в release, 50k SKU миграция < 30 мин, 100M+ строк `stock_ledger` Tier 3).
- **Что сделать:**
  1. Добавить контрактный тест-набор, прогоняющий официальный Python (и TS) Remap 1.2 SDK против поднятого FastAPI-приложения (`product`, `demand`, `customerorder`, `expand`, `filter`, `webhook`, `report/stock`).
  2. Добавить воспроизводимый bench-скрипт (`make bench`), измеряющий и фиксирующий в отчёте: `replay_fifo_batch` 20k строк в `--release` (< 50 ms), `EXPLAIN (ANALYZE, BUFFERS)` по `entity_attribute_index` (Index Scan, < 5 ms), throughput проведения документов (20+ конкурентных корутин без deadlock).
- **DoD:** Все SLA из `bormosklad_python_rust.md` §5.4–§6.1 подтверждены воспроизводимыми прогонами.

---

## Финальная верификация (Mandatory Gate)

После завершения всех фаз прогнать полный гейт (0 ошибок, 0 предупреждений):
```bash
uv run maturin develop -m crates/bormosklad-core/Cargo.toml
make check
make test-all
uv run python migrations/lint_sql.py
(cd frontend && npx tsc --noEmit && npm run lint && npm test && npm run build)
docker build .
helm lint deploy/helm/bormosklad
```

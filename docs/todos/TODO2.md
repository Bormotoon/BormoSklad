# TODO.md — BormoSklad Total Audit Remediation Plan

> **Target Agent:** Gemini 4 Hydrogen
> **Scope:** Полное устранение всех уязвимостей безопасности, математических ошибок учёта, расхождений с внешними спецификациями (МойСклад Remap 1.2 / Vendor API 1.0 / POS API 1.0 / Fiscal API 1.0, Честный ЗНАК ПП РФ №1944 / ФФД 1.2, Ozon / WB / Яндекс Маркет, 1С CommerceML 2.08, MCP `2026-07-28`), проблем производительности и технического долга.
>
> **Non-Negotiable Invariants (см. `AGENTS.md` и `.agents/rules/`):**
> 1. **Zero-Float:** запрещён `float`/`f32`/`f64` для денег и количеств (`MinorMoney = int` в 1/10 000, `Qty = Decimal` / `10^6`-scaled `i64`).
> 2. **FORCE RLS + `SET LOCAL`:** все новые/изменённые таблицы с `tenant_id` обязаны иметь `ENABLE` + `FORCE ROW LEVEL SECURITY` и политики для `bormosklad_app`.
> 3. **Zero-Downtime Migrations:** `SET lock_timeout = '3s';`, `CREATE INDEX CONCURRENTLY`, `NOT VALID` -> `VALIDATE CONSTRAINT`.
> 4. **Bounded Contexts:** строгая изоляция `backend/bormosklad/modules/*`, проверка через `make arch-check` (`import-linter`).
> 5. **Strict Typing & Gate:** `make check` (`ruff`, `basedpyright --strict`, `import-linter`, `cargo clippy -D warnings`, `cargo test`, `pytest`) обязан проходить с 0 ошибок после каждого этапа.

---

## PHASE P0 — Критическая безопасность и авторизация (Блокирующие)

### [x] P0-01. Закрыть обход аутентификации `X-Tenant-Id` в `/api/v2/*`, `/api/posap/1.0/*` и `/mcp`
- **Файлы:** `backend/bormosklad/api/v2/deps.py`, `backend/bormosklad/core/config.py`
- **Проблема:** `get_auth_context()` принимает произвольный заголовок `X-Tenant-Id` без Bearer-токена и выдаёт полные права (`can_view_cost=True, scopes=("*",)`). Невалидный UUID вызывает `500`.
- **Что сделать:**
  1. Добавить в настройки `allow_dev_tenant_header: bool = False` (по умолчанию строго `False`, включается только явной env-переменной `BORMOSKLAD_ALLOW_DEV_TENANT_HEADER=true` в локальной разработке/тестах).
  2. Если флаг `False`, `X-Tenant-Id` полностью игнорируется; отсутствие валидного `Authorization: Bearer <token>` возвращает `PermissionDeniedError` (HTTP `401`).
  3. Обернуть парсинг `UUID(x_tenant_id)` в `try/except ValueError` -> `PermissionDeniedError` (HTTP `401`).
- **DoD:** Интеграционный тест проверяет, что запрос с `X-Tenant-Id` без Bearer при дефолтных настройках возвращает `401`.

### [x] P0-02. Реализовать настоящую проверку паролей в Basic Auth и закрыть публичную фабрику токенов/тенантов
- **Файлы:** `backend/bormosklad/api/remap12/router.py`, `backend/bormosklad/api/v2/iam.py`, `backend/bormosklad/modules/iam/rbac.py`, `migrations/sql/0006_security_and_fixes.sql`
- **Проблема:**
  - `_resolve_basic_auth()` игнорирует пароль (`login, _password = ...`).
  - `POST /api/v2/iam/tokens`, `POST /api/v2/iam/tenants`, `GET /api/v2/iam/tenants/{tenant_id}` не требуют никакой авторизации.
- **Что сделать:**
  1. Добавить в таблицу `employees` колонку `password_hash TEXT` (миграция `0006_security_and_fixes.sql`), реализовать хеширование и верификацию через `hashlib.scrypt` (или `argon2-cffi`) в `modules/iam/`.
  2. В `_resolve_basic_auth()` извлекать сотрудника по `(tenant_id, login)`, проверять `archived = FALSE` и `verify_password(password, emp.password_hash)`. Возвращать `AuthContext` с реальными `actor_id=emp.id`, `can_view_cost=emp.can_view_cost` и правами роли.
  3. Защитить `POST /api/v2/iam/tenants` и `GET /api/v2/iam/tenants/{tenant_id}` системным админ-ключом (`X-Admin-Key` / `settings.admin_api_key`, сравнение через `hmac.compare_digest`).
  4. В `POST /api/v2/iam/tokens` требовать либо аутентификацию по `login + password`, либо валидный существующий токен со scope `iam:tokens:issue` (запретить эскалацию прав: нельзя выдать `can_view_cost=True`, если у вызывающего `can_view_cost=False`).
- **DoD:** Тесты подтверждают отказ `401` при неверном пароле в Basic Auth, `401/403` при анонимном вызове `/api/v2/iam/tokens` и `/tenants`.

### [x] P0-03. Исправить генерацию `jti` и перевести отзыв токенов в PostgreSQL
- **Файлы:** `backend/bormosklad/api/auth.py`, `backend/bormosklad/api/remap12/router.py`, `migrations/sql/0006_security_and_fixes.sql`
- **Проблема:** `jti` вычисляется как `sha256(f"{tenant_id}:{exp}")[:16]` (коллизии при выпуске в одну секунду); `_REVOKED_BEFORE_JTI` хранится в `dict` в памяти одного процесса (утечка памяти + не работает при >1 воркере).
- **Что сделать:**
  1. Генерировать `jti` через `str(uuid7())` (или `secrets.token_hex(16)`).
  2. Создать таблицу `revoked_tokens (jti TEXT PRIMARY KEY, tenant_id UUID NOT NULL, expires_at TIMESTAMPTZ NOT NULL)` с `FORCE RLS` и индексом по `expires_at`.
  3. Заменить `_REVOKED_BEFORE_JTI` на проверку и запись в `revoked_tokens` (с периодической очисткой просроченных записей).
- **DoD:** Два токена, выпущенные в одну миллисекунду, имеют разные `jti`; отзыв токена работает при перезапуске/между экземплярами приложения.

### [x] P0-04. Включить сквозное маскирование `can_view_cost` и проверки ABAC/RBAC во всех `/api/v2/*` роутах
- **Файлы:** `backend/bormosklad/api/v2/catalog.py`, `docs.py`, `inventory.py`, `deps.py`, `backend/bormosklad/modules/iam/rbac.py`
- **Проблема:** `can_view_cost` не проверяется в `/api/v2/*` (кроме `/print`); `check_employee_abac()` и `auth.scopes` нигде не вызываются.
- **Что сделать:**
  1. В DTO `/api/v2/` (`AssortmentRead`, `DocumentLineRead`, `StockBalanceRead`, `LedgerEntryRead`) при `auth.can_view_cost == False` обнулять/скрывать (`None` или исключать из JSON) поля `buy_price_minor`, `computed_cost_minor`, `inward_unit_cost_minor`, `total_cost_minor`.
  2. Подключить проверку `check_employee_abac()` на всех эндпоинтах чтения/записи документов и остатков при наличии `auth.actor_id` (проверка `allowed_warehouse_ids`, `department_id`, `shared`).
  3. Добавить зависимость `require_scope("catalog:read")` / `require_scope("docs:write")` и т.д. (при `"*"` — разрешать всё).
- **DoD:** Интеграционный тест с токеном `can_view_cost=False` проверяет отсутствие себестоимости во всех эндпоинтах `/api/v2/catalog/assortment`, `/api/v2/documents`, `/api/v2/inventory/balances`, `/api/v2/inventory/ledger`, а также `403` при попытке доступа к запрещённому складу.

### [x] P0-05. Закрыть инъекции и SSRF (ClickHouse, Content-Disposition, Webhooks, Print Agent, XML)
- **Файлы:** `backend/bormosklad/modules/reporting/olap.py`, `backend/bormosklad/api/remap12/router.py`, `backend/bormosklad/api/v2/docs.py`, `backend/bormosklad/modules/integrations/webhooks.py`, `backend/bormosklad/modules/printing/print_agent.py`, `backend/bormosklad/modules/integrations/commerceml/exchange.py`
- **Что сделать:**
  1. `olap.py`: валидировать `table` по строгому regex `^[a-zA-Z_][a-zA-Z0-9_]{0,63}$` перед подстановкой в ClickHouse URL.
  2. `remap12/router.py` и `v2/docs.py`: санитизировать `filename` в `Content-Disposition` (оставлять только `[a-zA-Z0-9._-]`, удалять `\r`, `\n`, `"`).
  3. `webhooks.py`: валидировать `WebhookCreate.url` (только `http`/`https`, запрещать loopback `127.0.0.0/8`, `::1`, link-local `169.254.0.0/16`, приватные RFC1918 сети, если не включён явный allowlist).
  4. `print_agent.py`: валидировать `host` и `port` (по умолчанию разрешать только порт `9100` или allowlist подсетей принтеров из конфига).
  5. `commerceml/exchange.py`: заменить `_safe_parse_xml` на `defusedxml.ElementTree.fromstring` (добавить `defusedxml` в `pyproject.toml`) + ограничение максимального размера XML.
- **DoD:** Юнит-тесты проверяют блокировку SQLi в ClickHouse, CRLF-инъекции в `Content-Disposition`, SSRF на `http://169.254.169.254` и XXE/Billion Laughs в CommerceML.

---

## PHASE P1 — Математика учёта, себестоимость и чекпоинты (Критические)

### [x] P1-01. Починить Fan-Out JOIN и формулы выручки/расходов в отчётах и P&L
- **Файлы:** `backend/bormosklad/modules/reporting/service.py`, `backend/bormosklad/modules/reporting/olap.py`, `backend/bormosklad/modules/finance/service.py`, `backend/bormosklad/modules/integrations/mcp/server.py`, `backend/bormosklad/modules/docs/repository.py`
- **Проблемы:**
  - В `get_profitability_report` (`employee`, `counterparty`) и `mcp/server.py` (`get_profitability_summary`) `SUM(d.sum_minor)` выполняется после `JOIN document_lines` (выручка умножается на число строк в документе; а `LEFT JOIN document_links` ещё и дублирует COGS).
  - В `get_profitability_report` (`product`) и `olap.py` выручка строки считается как `(dl.quantity * dl.price_minor)::bigint` без скидки `discount_bps`, без `currency_rate` и без возвратов в `olap.py`.
  - В `get_pnl_report` все исходящие платежи (`direction = -1`), включая оплаты поставщикам за товар, попадают в операционные расходы (`expenses`), создавая двойной учёт с COGS.
  - В `calc_line_sum_minor()` не учитывается `vat_enabled=True` при `vat_included=False`.
- **Что сделать:**
  1. Вынести единую SQL-формулу чистой выручки строки с учётом скидки: `ROUND((dl.quantity * dl.price_minor * (10000 - dl.discount_bps)) / 10000.0)::bigint` (либо через CTE, агрегирующее `documents` и `document_lines` отдельно).
  2. В `get_profitability_report` (`employee`): для `document_links` использовать `LATERAL (SELECT parent_doc_id FROM document_links ... LIMIT 1)` или `DISTINCT ON`, чтобы гарантировать 1:1 связь возврата с исходной продажей.
  3. В `mcp/server.py` (`get_profitability_summary`): использовать ту же корректную агрегацию с вычетом `salesreturn` и `retailsalesreturn`.
  4. В `finance/service.py` (`get_pnl_report`): учитывать в `expenses` только платежи с `article_id`, у которых `payment_articles.kind IN ('EXPENSE', 'BOTH')` (и исключать оплаты поставщикам по закупкам, если `linked_doc_id` указывает на `supply`/`purchaseorder` или статья не операционный расход).
  5. В `docs/repository.py`: передавать `vat_enabled` и `vat_included` в расчёт `sum_minor` документа.
- **DoD:** Интеграционный тест с документом из 3 позиций со скидками 10% и возвратом подтверждает точное совпадение `revenue`, `cogs` и `profit` между `get_pnl_report`, `get_profitability_report` (все 3 группировки), `build_olap_profit_mart` и `mcp.get_profitability_summary`.

### [x] P1-02. Починить `monthly_cost_checkpoints` и `replay_sku_from_checkpoint`
- **Файлы:** `backend/bormosklad/modules/costing/checkpoints.py`, `backend/bormosklad/modules/costing/replay.py`, `backend/bormosklad/modules/costing/repository.py`, `backend/bormosklad/modules/costing/schemas.py`, `backend/bormosklad/modules/costing/tables.py`, `migrations/sql/0006_security_and_fixes.sql`, `crates/bormosklad-core/src/costing.rs`
- **Проблемы:**
  - Чекпоинт снимает *текущий* остаток, но сохраняет его под 1-м числом месяца, а `replay` прогоняет движения `>= 1-го числа` повторно (двойной учёт).
  - При сохранении чекпоинта и пересборке `fifo_cost_layers` теряются `lot_id` и `initial_qty`.
  - При пустом `ledger_rows` (удалён последний документ) `replay` выходит досрочно, оставляя старые слои, стоимость и `recalc_from`.
  - `last_moment` в `stock_balances` не пересчитывается в `replay.py`.
  - `_dt_to_micros` использует `float` (`dt.timestamp() * 1_000_000`).
- **Что сделать:**
  1. Добавить в `monthly_cost_checkpoints` колонки `cutoff_moment TIMESTAMPTZ NOT NULL` и `cutoff_seq_id BIGINT NOT NULL DEFAULT 0`. В `replay_sku_from_checkpoint` выбирать движения строго `(sl.moment, sl.seq_id) > (checkpoint.cutoff_moment, checkpoint.cutoff_seq_id)`.
  2. В `generate_monthly_checkpoint` фиксировать `MAX(moment), MAX(seq_id)` активных движений на момент снимка (либо строить снимок реплеем строго до границы месяца `< month_end`).
  3. Сохранять `lot_id` (строкой UUID или `None`) и `initial_qty_scaled` в `open_layers_state` и в `CostLayerInput` (или маппить `lot_id` и `initial_qty` по `source_ledger_seq` из `stock_ledger` при пересборке `fifo_cost_layers`).
  4. Если `ledger_rows` пуст: очистить `fifo_cost_layers`, обновить `stock_balances` из чекпоинта (или `0` / `last_moment = NULL`), сбросить `recalc_from = NULL`, удалить грязные чекпоинты.
  5. Всегда обновлять `last_moment = ledger_rows[-1]["moment"]` (или `checkpoint.cutoff_moment` / `NULL`) в `stock_balances`.
  6. Заменить `_dt_to_micros` на целочисленную арифметику через `timedelta` от `datetime(1970, 1, 1, tzinfo=UTC)`.
- **DoD:** Интеграционный тест: (a) чекпоинт посреди месяца + новые движения + backdated-правка -> 100% совпадение с реплеем с T=0; (b) сохранение `lot_id` после реплея; (c) удаление последнего документа обнуляет слои, `total_cost_minor`, `last_moment` и `recalc_from`.

### [x] P1-03. Устранить расхождения Fast-Path и Replay в `costing/service.py`
- **Файлы:** `backend/bormosklad/modules/costing/service.py`
- **Проблемы:**
  - `is_backdated` обходит `STRICT_BLOCK`.
  - `date(moment.year, moment.month, 1)` использует не-UTC дату.
  - `is_sales_return` игнорируется в Fast-Path.
  - Дробное списание слоя в Fast-Path накапливает дрейф округления 1–2 `MinorMoney`.
- **Что сделать:**
  1. В ветке `is_backdated` при `stock_policy == "STRICT_BLOCK"` и `direction == -1` проверять достаточность остатка (или синхронно валидировать цепочку).
  2. Использовать `month_start_utc(moment.astimezone(UTC).date())`.
  3. Для `is_sales_return=True` при отсутствии `inward_unit_cost_minor` брать последнюю стоимость списания (как в Rust).
  4. При полном исчерпании слоя (`take == layer.remaining_qty`) списывать остаточную стоимость слоя, чтобы избежать дрейфа округления.
- **DoD:** Property-based тест (`Hypothesis`): для любой случайной последовательности Fast-Path операций итоговый `total_cost_minor` и `line_costs` совпадают с `replay_sku_from_checkpoint`.

### [x] P1-04. Исправить доменные баги в `lots_slots.py`, `catalog/repository.py`, `rbac.py`, `inventory_count.py`, `cli/migrate_moysklad.py`
- **Файлы:** `backend/bormosklad/modules/inventory/lots_slots.py`, `backend/bormosklad/modules/catalog/repository.py`, `backend/bormosklad/modules/iam/rbac.py`, `backend/bormosklad/modules/inventory/inventory_count.py`, `backend/bormosklad/cli/migrate_moysklad.py`
- **Что сделать:**
  1. `lots_slots.py`: в `validate_tracking_codes` учитывать баланс серийника/КИЗ (`SUM(direction)` по активным документам): при `direction == 1` разрешать возврат, если текущий баланс кода == 0 (был продан ранее); при `direction == -1` требовать, чтобы баланс кода на этом складе был == 1.
  2. `catalog/repository.py`: в `set_bundle_components()` запрещать `comp.component_id == bundle_id` и компоненты с `kind == 'bundle'` (код ошибки `3015`).
  3. `rbac.py`: в `enforce_closed_period()` брать `max(cutoff_doc_type, cutoff_global)` (глобальный запрет `"*"` нельзя ослабить локальным). Добавить вызов `enforce_closed_period()` в `finance/service.py` (`create_payment`).
  4. `inventory_count.py`: заменить N+1 цикл одним батч-запросом `SELECT ... FROM stock_balances / stock_lot_slot_balances` и добавить параметр `full_warehouse_count: bool = False`, который включает в `discrepancies` (`action="loss"`) все ненулевые остатки склада/ячейки, не попавшие в `counted_items`.
  5. `cli/migrate_moysklad.py`: заменить `float(r.get("stock", 0)) > 0` на `Decimal(str(r.get("stock", "0"))) > 0`; добавить `max_retries` в `_post_with_ratelimit`; реализовать полноценный CLI-аргументный интерфейс в `main()`.

---

## PHASE P2 — Совместимость с внешними площадками

### [x] P2-01. Привести фасад МойСклад Remap 1.2 в соответствие со спецификацией
- **Файлы:** `backend/bormosklad/api/remap12/filter_compiler.py`, `router.py`, `serializers.py`, `dataloader.py`, `reports.py`, `context_and_ops.py`, `backend/bormosklad/api/app.py`
- **Что сделать:**
  1. **Операторы фильтрации (`filter_compiler.py`):** поменять местами `~` (`%{val}%` — содержит) и `~=` (`{val}%` — начинается с); экранировать `%`, `_`, `\` перед `ILIKE` с `escape="\\"`; группировать повторяющиеся одинаковые поля с `=` в `OR` (`IN`); поддерживать `filter=field=` (пустое значение -> `IS NULL`).
  2. **Таймзоны и `isDeleted`:** передавать `tz_name` тенанта в `compile_remap_filter` для наивных дат; в `remap_list_entities` для документов не добавлять жёсткий `deleted_at.is_(None)`, если в фильтре явно указан `isDeleted`.
  3. **Кастомные атрибуты в фильтре:** поддерживать все операторы (`=`, `!=`, `<`, `>`, `<=`, `>=`, `~`) и все типизированные колонки `entity_attribute_index` (`val_text`, `val_num`, `val_ts`, `val_bool`, `val_ref_id`) с резолвом `attr_type` из `attribute_definitions`.
  4. **SQL-пагинация вместо OOM:** переписать `remap_list_entities` на `SELECT COUNT(*)` + `.limit(limit).offset(offset)` в SQL (убрать загрузку `all_rows` в память).
  5. **Недостающие эндпоинты:** добавить `GET /entity/{entity_type}/{entity_id}`, `GET /entity/{entity_type}/metadata`, `GET /entity/{entity_type}/{entity_id}/positions`, `PUT /entity/organization/{entity_id}`; расширить `DOC_TYPES` на `retaildemand`, `retailsalesreturn`, `processing`, `inventory`.
  6. **Форматы JSON и ошибки:**
     - В `serializers.py` отдавать `quantity`, `stock`, `reserve`, `inTransit` числами (через кастомный сериализатор без потери точности или `Decimal`->JSON number), `discount` — `Decimal` (сотые доли процента из `discount_bps`).
     - В `api/app.py` для путей `/api/remap/1.2/*` возвращать ошибки строго в формате `{"errors": [{"error": ..., "code": ...}]}` (перехватывать также `RemapFilterSyntaxError`, `ValueError`, `orjson.JSONDecodeError`, возвращать `401` + `code=1056` при ошибках авторизации).
     - Пробрасывать `rl_headers` в `JSONResponse` во всех эндпоинтах `reports.py` и `context_and_ops.py`.
     - Обрабатывать `X-Lognex-WebHook-Disable: true` и пробрасывать `disable_webhooks` в диспетчер вебхуков.
     - В `dataloader.py` реализовать многоуровневый `expand` (до глубины 3, включая `positions.assortment`, `targetStore`, `contract`, `project`, `state`) и корректный `entity_type` по `assortment.kind`.
     - В `remap_create_entity` валидировать `assortment` (убрать fallback `UUID(int=0)` -> `400 Bad Request`) и не утекать `str(exc)` наружу в bulk-ответах.
- **DoD:** Расширить `backend/tests/contract/test_remap12_contract.py` тестами на `GET /{id}`, `~` vs `~=`, `OR`-фильтры, `isDeleted=true`, `expand=positions.assortment`, формат ошибок `{"errors": [...]}` и заголовки rate-limit на отчётах.

### [x] P2-02. Привести Честный ЗНАК (ПП РФ № 1944 / ФФД 1.2), POS API 1.0 и `apps/pos` к требованиям
- **Файлы:** `backend/bormosklad/modules/retail/marking.py`, `backend/bormosklad/api/pos10/router.py`, `backend/bormosklad/modules/retail/service.py`, `apps/pos/src-tauri/src/lib.rs`
- **Что сделать:**
  1. **Тег 1260 (ФФД 1.2):** заменить фейковый `fias_id` на корректную структуру: `{"1262": "030", "1263": "21.11.2023", "1264": "1944", "1265": f"UUID={req_id}&Time={req_ts_ms}"}` (при fallback на Локальный модуль добавлять `&Inst={inst}&Ver={ver}`).
  2. **Клиенты ГИС МТ и Локального модуля ЧЗ:** реализовать `HttpGisMtClient` (с кэшированием списка CDN-площадок `/api/v4/true-api/cdn/info` и обработкой 5xx/сетевых ошибок -> fallback) и `LocalModuleClient` (HTTP-запрос к локальному модулю ЧЗ по URL из конфига).
  3. **Блокировка продажи:** в `pos_retail_demand` при `res.valid == False` возвращать `409 Conflict` / `422` и **не пробивать чек**.
  4. **Атомарность и валидация смены:** проверять в `pos_retail_demand`, `pos_retail_return`, `pos_cash_in`, `pos_cash_out`, что `retail_shift_id` существует и имеет `status == 'OPEN'`. Записывать документ и `fiscal_receipt` в одной транзакции (с идемпотентностью по `sync_id`).
  5. **Офлайн-POS (`apps/pos/src-tauri/src/lib.rs`):**
     - Перевести `OfflineSyncQueue` на двухфазную синхронизацию: `claim_pending()` (переводит в `SENDING`) -> `ack_synced(sync_ids)` (переводит в `SYNCED` только после HTTP 200).
     - В `build_escpos_receipt()`: исправить форматирование отрицательных сумм (`-0.50`) и добавить выбор кодовой страницы CP866 (`[0x1B, 0x74, 0x11]`).

### [x] P2-03. Починить синхронизацию маркетплейсов (Ozon, WB, Яндекс Маркет)
- **Файлы:** `backend/bormosklad/modules/integrations/marketplaces/state_table.py`, `adapters.py`, `migrations/sql/0006_security_and_fixes.sql`
- **Что сделать:**
  1. **Исправить SQL в `bump_sync_state_in_tx()`:**
     - Использовать `FLOOR(GREATEST(0, COALESCE(sb.available_qty, 0) - COALESCE(mc.safety_buffer, 0)))::int` (запретить округление вверх).
     - Исправить `LEFT JOIN`: переписать на `FROM marketplace_channels AS mc LEFT JOIN stock_balances AS sb ON sb.tenant_id = s.tenant_id AND sb.warehouse_id = s.warehouse_id AND sb.assortment_id = s.assortment_id` (через подзапрос/CTE), чтобы обновлялись все SKU из батча, даже если у части нет строки в `stock_balances`.
  2. **Вынести HTTP-вызовы за пределы транзакции БД:** реализовать паттерн `Claim (tx1: пометить next_attempt_at = NOW() + 60s) -> HTTP push_stocks() (без открытой транзакции!) -> Ack (tx2: mark_sync_success / mark_sync_cooldown per-item)`. То же для `reconcile_channel()`.
  3. **Partial errors и склады площадок:** добавить `external_warehouse_id TEXT` в `marketplace_channels` / `stock_sync_state`; изменить контракт `MarketplaceAdapter.push_stocks()` на возврат `SyncBatchResult(succeeded: list[DirtySyncItem], failed: list[tuple[DirtySyncItem, str]])`.
  4. **Реальные HTTP-адаптеры:** реализовать `OzonHttpAdapter` (`/v2/products/stocks`, лимит 100/запрос), `WildberriesHttpAdapter` (`PUT /api/v3/stocks/{warehouseId}`, лимит 1000/запрос) и `YandexMarketHttpAdapter` (`PUT /campaigns/{campaignId}/offers/stocks`) на базе `httpx.AsyncClient` с учётом `Retry-After`.

### [x] P2-04. Обновить MCP-сервер под спецификацию `2026-07-28` и починить Vendor API 1.0
- **Файлы:** `backend/bormosklad/api/mcp_router.py`, `backend/bormosklad/modules/integrations/mcp/server.py`, `backend/bormosklad/api/vendor10.py`, `backend/bormosklad/modules/integrations/vendor_api.py`
- **Что сделать:**
  1. **MCP (`mcp_router.py`, `mcp/server.py`):**
     - Добавить обработчики методов `initialize` (с `protocolVersion`, `capabilities: {"tools": {}}`, `serverInfo`) и `ping`.
     - В `tools/list` заменить `"readOnly": True` на `"annotations": {"readOnlyHint": True}`.
     - В `tools/call` возвращать стандартный `CallToolResult`: `{"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "structuredContent": res, "isError": False, "resultType": "complete"}`.
     - Перехватывать ошибки аргументов/выполнения и возвращать JSON-RPC `-32602` / `isError: True` вместо HTTP `500`.
     - В `create_draft_document` валидировать `doc_type` через `DocType` (Pydantic) и создавать документ через сервис `docs`, а не сырым `INSERT`.
  2. **Vendor API 1.0:**
     - Удалить дублирующийся `vendor_router` и импорт `fastapi` из `modules/integrations/vendor_api.py` (оставить там только бизнес-логику JWT/JTI и DTO).
     - В `verify_vendor_jwt_with_jti`: проверять `header.get("alg") == "HS256"`.
     - Добавить маршруты `PUT/DELETE /api/vendor/1.0/apps/{app_uid}/{account_id}` и `PUT /api/vendor/1.0/apps/{app_uid}/{account_id}/status` (сохранив обратную совместимость при необходимости) и TTL (`expires_at`) для `vendor_context_keys`.

### [x] P2-05. Исправить CommerceML 2.08
- **Файлы:** `backend/bormosklad/modules/integrations/commerceml/exchange.py`
- **Что сделать:**
  1. В `export_commerceml_catalog()` выгружать цену продажи из `sale_prices` (а не `buy_price_minor`), добавить `<ТипыЦен>`, `<Валюта>`, `<Количество>` в `offers.xml` и `<Штрихкод>` в `import.xml`.
  2. Поддержать декодирование `windows-1251` при парсинге входящего XML из 1С.

---

## PHASE P3 — Производительность, наблюдаемость и чистота кода

### [x] P3-01. Починить метрики Prometheus, healthchecks и CORS
- **Файлы:** `backend/bormosklad/api/app.py`, `backend/bormosklad/core/observability.py`
- **Что сделать:**
  1. Вызывать `metrics_registry.inc_429()` внутри `rate_limit_handler`.
  2. В `/metrics` запрашивать реальные `procrastinate_depth` (из `procrastinate_jobs WHERE status = 'todo'`) и `sync_lag_count` (из `stock_sync_state WHERE dirty = TRUE`, с кэшированием на 5–10 секунд, чтобы не нагружать БД).
  3. В `sanitize_log_record()` добавить рекурсивную обработку `list` и `tuple`.
  4. Добавить `/health/live` (мгновенный) и `/health/ready` (выполняет `SELECT 1` к `db_pool`).
  5. Подключить `CORSMiddleware` с настраиваемым `settings.cors_origins`.

### [x] P3-02. Убрать мёртвый код, локальные импорты и мелкие шероховатости
- **Файлы:** `backend/bormosklad/api/remap12/router.py`, `dataloader.py`, `context_and_ops.py`, `backend/bormosklad/modules/iam/rbac.py`, `backend/bormosklad/modules/reporting/olap.py`, `backend/bormosklad/modules/printing/gotenberg.py`, `backend/bormosklad/modules/integrations/mcp/server.py`, `backend/bormosklad/modules/mrp/service.py`
- **Что сделать:**
  1. Удалить мёртвые заглушки `_ = ln_stmt`, `_ = fetch_all_sa`, `_ = Decimal("0")`, `_ = t0`.
  2. Вынести локальные `import orjson` и `from typing import cast` на верхний уровень модулей.
  3. В `modules/iam/rbac.py`: удалить `_compile()` и использовать `execute_sa()` из `core/db.py`; привести типы колонок к `postgresql.UUID(as_uuid=True)` и `postgresql.JSONB`.
  4. В `api/remap12/context_and_ops.py`: объединить `delete_document` и `record_audit_event` в одну транзакцию `tenant_tx`.
  5. В `modules/printing/gotenberg.py`: переиспользовать общий `httpx.AsyncClient` (или принимать его через DI) вместо создания нового на каждый запрос.
  6. В `modules/mrp/service.py`: добавить проверку `len(weight_coeffs) == len(output_qtys)` при `mode == "weighted"`.

---

## Финальная верификация (Mandatory Gate)

Перед завершением работы выполнить и убедиться, что все проверки зелёные:
```bash
make lint
make typecheck
make arch-check
make test-rust
make test-python
make test-integration
python migrations/lint_sql.py
```
# TODO.md — BormoSklad Comprehensive Audit Round 2 Remediation Plan

> **Target Agent:** Gemini 4 Hydrogen
> **Scope:** Полное устранение ВСЕХ оставшихся и вновь выявленных дефектов по итогам тотального аудита обеих половин кодовой базы (`bs3.xml.txt` + `bs3_part2.xml.txt`).
>
> **Неприкосновенные инварианты (`AGENTS.md`, `.agents/rules/*`):**
> 1. **Zero-Float:** запрет `float`/`f32`/`f64` для денег, цен, скидок и количеств (`MinorMoney = int` в 1/10 000, `Qty = Decimal` / `10^6`-scaled `i64`).
> 2. **FORCE RLS + `SET LOCAL` + `NULLIF`:** все политики RLS обязаны использовать `NULLIF(current_setting('app.tenant_id', true), '')::uuid` + явные `GRANT` для `bormosklad_app` + индексы с ведущим `tenant_id`.
> 3. **Zero-Downtime Migrations:** `SET lock_timeout = '3s';`, `CREATE INDEX CONCURRENTLY`, `NOT VALID` -> `VALIDATE CONSTRAINT`.
> 4. **Bounded Contexts:** строгая изоляция `backend/bormosklad/modules/*` (`make arch-check` зелёный).
> 5. **Batch-First, GIL-Free Rust FFI:** `py.allow_threads(...)`, синхронные `.pyi` стабы, `cargo clippy --workspace --all-targets -- -D warnings`.

---

## PHASE 1 — Критическая безопасность, RLS-миграция, RBAC/ABAC и защита от SSRF (P0)

### [x] F1-01. Миграция `migrations/sql/0007_audit_round2_fixes.sql` (исправление RLS-краша `0006` и системных индексов)
- **Файлы:** `migrations/sql/0007_audit_round2_fixes.sql`, `backend/bormosklad/api/auth.py`
- **Проблемы в `0006_security_and_fixes.sql`:**
  - Политики `tenant_isolation_revoked_tokens` и `tenant_isolation_active_remap_tokens` используют `current_setting('app.tenant_id', true)::uuid` БЕЗ `NULLIF(..., '')`, что вызывает краш `22P02` на пустом контексте в пуле PgBouncer.
  - Отсутствуют `GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bormosklad_app;` и `GRANT USAGE, SELECT ON ALL SEQUENCES ...`.
  - `idx_revoked_tokens_expires_at` не начинается с `tenant_id`.
  - `active_remap_tokens` имеет глобальный `PRIMARY KEY (subject_key)` вместо тенант-изолированного `(tenant_id, subject_key)`.
- **Что сделать:**
  1. Создать `migrations/sql/0007_audit_round2_fixes.sql` с `SET lock_timeout = '3s';`.
  2. Пересоздать RLS-политики на `revoked_tokens` и `active_remap_tokens` с `NULLIF(current_setting('app.tenant_id', true), '')::uuid`.
  3. Перевести `active_remap_tokens` на составной ключ `(tenant_id, subject_key)` (или добавить уникальный индекс `CONCURRENTLY` + заменить PK) и обновить `ON CONFLICT (tenant_id, subject_key)` в `api/auth.py:rotate_active_remap_token()`.
  4. Создать `CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_revoked_tokens_tenant_expires ON revoked_tokens (tenant_id, expires_at);`, `idx_vendor_jti_nonces_expires ON vendor_jti_nonces (expires_at);`, `idx_vendor_context_keys_tenant_expires ON vendor_context_keys (tenant_id, expires_at);`.
  5. Добавить `SECURITY DEFINER` функцию `public.get_system_metrics_snapshot()` (возвращает только 2 агрегатных числа: `procrastinate_depth BIGINT`, `sync_lag_count BIGINT`, с `SET search_path = public, pg_temp`) и `GRANT EXECUTE ON FUNCTION public.get_system_metrics_snapshot() TO bormosklad_app;` — чтобы `/metrics` корректно читал `stock_sync_lag_count` поверх `FORCE RLS` без утечки данных тенантов.
  6. В конце миграции выдать `GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bormosklad_app;` и `GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bormosklad_app;`.
- **DoD:** `python migrations/lint_sql.py` зелёный; интеграционный тест подтверждает, что `SELECT COUNT(*) FROM revoked_tokens` и `active_remap_tokens` без `SET LOCAL app.tenant_id` возвращают `0` без ошибки `22P02`, и кросс-тенантная изоляция работает.

### [x] F1-02. Закрыть дыры ABAC/RBAC, оракул тенантов, утечку overhead и формат ошибок Remap 1.2
- **Файлы:** `backend/bormosklad/api/v2/docs.py`, `backend/bormosklad/api/v2/iam.py`, `backend/bormosklad/api/v2/deps.py`, `backend/bormosklad/api/remap12/router.py`, `backend/bormosklad/api/pos10/router.py`, `backend/bormosklad/api/mcp_router.py`, `backend/bormosklad/api/app.py`
- **Что сделать:**
  1. `api/v2/docs.py`:
     - В `api_update_document`: проверять `check_employee_abac()` для **обоих** складов (`existing.warehouse_id` И `payload.warehouse_id`, если `payload.warehouse_id` передан), исключая угон документов чужого склада.
     - В `api_list_documents`: при наличии `auth.actor_id` и `emp.department_id` фильтровать не-shared документы: `sa.or_(documents_table.c.shared.is_(True), documents_table.c.department_id.is_(None), documents_table.c.department_id == emp.department_id)`.
  2. `api/v2/iam.py`:
     - В `create_token` (`POST /api/v2/iam/tokens`): вызывать `get_tenant()` ПОСЛЕ проверки авторизации (устранить оракул перебора валидных UUID тенантов).
     - В `TokenIssueRequest` сделать `can_view_cost: bool | None = None` и `scopes: list[str] | None = None`. При логине по `login + password` если поля не переданы — выдавать фактические `emp_can_view_cost` и `emp_scopes`; если переданы и превышают права — возвращать `403`. Для `X-Admin-Key` по умолчанию `True` / `["*"]`.
     - Защитить `POST /api/v2/iam/departments` (`require_scope("iam:write")`) и `GET /api/v2/iam/departments` (`require_scope("iam:read")`).
  3. `api/v2/deps.py`: добавить `bundle_overhead_minor`, `allocated_overhead_minor`, `overhead_minor` в `_COST_FIELDS`.
  4. Подключить проверку `scopes` (и `check_employee_abac` при наличии `auth.actor_id`) в `api/remap12/router.py`, `api/pos10/router.py` и `api/mcp_router.py`.
  5. `api/app.py`: в `insufficient_stock_handler` и `closed_period_handler` для путей `request.url.path.startswith("/api/remap/1.2/")` возвращать `remap_error_response(status.HTTP_409_CONFLICT, exc.message, code=exc.code)`.
- **DoD:** Интеграционные тесты проверяют: (a) запрет угона документа через `PUT` с чужим `warehouse_id`; (b) скрытие `shared=False` документов чужого отдела в списке; (c) успешный логин ограниченного сотрудника через `POST /api/v2/iam/tokens` с `login+password` без явных `scopes`/`can_view_cost`; (d) `401` (а не `404`) при анонимном запросе токена для несуществующего тенанта; (e) `{"errors": [...]}` на `InsufficientStockError`/`ClosedPeriodError` в Remap 1.2.

### [x] F1-03. Закрыть DNS-rebinding SSRF в вебхуках и 500-ошибки JWT в Vendor API
- **Файлы:** `backend/bormosklad/modules/integrations/webhooks.py`, `backend/bormosklad/modules/integrations/vendor_api.py`
- **Что сделать:**
  1. `webhooks.py`:
     - Вынести функцию `validate_webhook_target_ip(url: str, *, resolve_dns: bool = False) -> str`: при `resolve_dns=True` резолвить hostname через `socket.getaddrinfo` (в `asyncio.to_thread`) и блокировать URL, если **любой** из возвращённых IP относится к `loopback`, `link_local`, `private`, `multicast`, `reserved`, `unspecified`. Вызывать в `deliver_webhook` прямо перед HTTP-вызовом (и отключать редиректы `follow_redirects=False`).
     - Привести колонки `webhooks_table` к `postgresql.UUID(as_uuid=True)`.
  2. `vendor_api.py`:
     - Обернуть декодирование `s_b64`, `p_b64`, `json.loads` и чтение `jti`/`sub`/`tid` в `try/except (ValueError, KeyError, TypeError)` -> `PermissionDeniedError`.
     - В `verify_vendor_jwt_with_jti` удалять просроченные записи `DELETE FROM vendor_jti_nonces WHERE expires_at <= NOW()` (или чистить батчами) перед вставкой нового nonce.
- **DoD:** Юнит-тесты проверяют блокировку DNS-имени, резолвящегося в `127.0.0.1`/`169.254.169.254`, и `403` (не `500`) на битом Vendor JWT с отсутствующим `jti`/`tid` или невалидным base64.

---

## PHASE 2 — Математика себестоимости, Rust-ядро, чекпоинты, проведение документов и отчёты (P0–P1)

### [x] F2-01. Починить закон сохранения стоимости (Exact Conservation) в Rust `costing.rs` и Python `costing/service.py`
- **Файлы:** `crates/bormosklad-core/src/costing.rs`, `crates/bormosklad-core/tests/costing_proptest.rs`, `backend/bormosklad/modules/costing/service.py`
- **Проблемы:**
  - В Rust (`run_deterministic_fifo`, `run_deterministic_fefo`) и Python Fast-Path списание дробных долей со слоя считается как `(take * unit_cost) / QTY_SCALE` (floor), из-за чего теряются 1–2 единицы `MinorMoney` при частичном списании.
  - В Rust `run_deterministic_avco` деление с усечением вниз, а в Python `consume_avco` — с half-up округлением (расхождение Fast-Path и Replay).
  - При выходе из минуса (`PERMISSIVE`: остаток `-2`, приход `+5`) в Rust FIFO/FEFO дефицит отбрасывается (`final_qty = 5`), тогда как `stock_balances.stock_qty = 3`.
  - В `costing/service.py` backdated `STRICT_BLOCK` проверяет только текущий `bal.stock_qty`, а не минимальный остаток в хронологии с `moment`.
- **Что сделать:**
  1. **Rust `costing.rs`:**
     - В `run_deterministic_fifo` и `run_deterministic_fefo`: вычислять `old_val = (old_rem * unit_cost) / QTY_SCALE`, `new_val = (new_rem * unit_cost) / QTY_SCALE`, `layer_cost = old_val - new_val`. Это математически гарантирует `sum(outward_costs) + final_cost == sum(inward_costs)` для любых дробных количеств.
     - В `run_deterministic_fifo` и `run_deterministic_fefo`: вести `deficit_qty_scaled: i64` при продажах в минус (`PERMISSIVE`); при последующем приходе сначала погашать `deficit_qty_scaled` (уменьшая создаваемый слой, чтобы остаток в слоях и `final_qty_scaled` точно совпадали с `stock_balances.stock_qty`).
     - В `run_deterministic_avco`: согласовать округление с Python `consume_avco` (half-up: `(total_cost * covered + stock_qty / 2) / stock_qty`) и корректно обрабатывать выход из минуса (при `stock_qty < 0` в оценку попадает только часть прихода `new_qty = max(0, stock_qty + mv_qty)`).
  2. **Rust `costing_proptest.rs`:** добавить `proptest` с **дробными** `qty_scaled` (например, `1..=50_000_000`) и строгой проверкой `sum(inward_costs) == sum(outward_costs) + final_cost_minor` (для цепочек без отрицательных продаж), а также эквивалентности чекпоинта.
  3. Пересобрать нативное расширение: `uv run maturin develop -m crates/bormosklad-core/Cargo.toml`.
  4. **Python `costing/service.py`:**
     - В Fast-Path FIFO/FEFO считать `layer_cost = calc_line_cost_minor(layer.remaining_qty, layer.unit_cost_minor) - calc_line_cost_minor(new_remaining, layer.unit_cost_minor)`.
     - В Fast-Path приходе при `bal.stock_qty < 0` (`PERMISSIVE`) создавать FIFO-слой только на положительный остаток `effective_qty = max(0, bal.stock_qty + move.qty)` и добавлять в `total_cost_minor` стоимость только `effective_qty`.
     - В backdated `STRICT_BLOCK` при `direction == -1`: проверять SQL-запросом (running sum по `stock_ledger` с `moment`), что добавление списания на дату `moment` не уводит накопленный остаток `< 0` ни в одной точке времени `>= moment`.
- **DoD:** `cargo test --workspace` и `Hypothesis` PBT-тесты на дробных количествах подтверждают 100% совпадение Fast-Path и Rust Replay + точное сохранение стоимости без потери ни 1 единицы `MinorMoney`.

### [x] F2-02. Починить инвалидацию и поиск чекпоинтов по `cutoff_moment` и `retailsalesreturn` в `replay.py`
- **Файлы:** `backend/bormosklad/modules/costing/checkpoints.py`, `backend/bormosklad/modules/costing/repository.py`, `backend/bormosklad/modules/costing/service.py`, `backend/bormosklad/modules/costing/replay.py`
- **Проблемы:**
  - `mark_checkpoints_dirty_from` фильтрует по `checkpoint_month >= month_start`, а `get_latest_clean_checkpoint` — по `checkpoint_month <= before_date`. Если чекпоинт за март снят 2 апреля (`cutoff_moment = 2026-04-02`), backdated-документ за 1 апреля его не инвалидирует и при реплее будет пропущен.
  - В `replay.py:242` `is_sales_return=(r["doc_type"] == "salesreturn")` не включает `retailsalesreturn`.
- **Что сделать:**
  1. В `costing/repository.py`:
     - В `mark_checkpoints_dirty_from(..., from_moment: datetime)` помечать грязными все чекпоинты, где `cutoff_moment >= from_moment` ИЛИ `checkpoint_month >= month_start_utc(from_moment.date())`.
     - В `get_latest_clean_checkpoint(..., before_moment: datetime)` искать ближайший чистый чекпоинт строго с `cutoff_moment < before_moment` (`ORDER BY cutoff_moment DESC, cutoff_seq_id DESC LIMIT 1`).
  2. В `costing/replay.py`: поправить `is_sales_return=(r["doc_type"] in ("salesreturn", "retailsalesreturn"))`.
- **DoD:** Интеграционный тест: чекпоинт сохранён с `cutoff_moment = 2026-04-02` под `checkpoint_month = 2026-03-01` -> документ задним числом за `2026-04-01` инвалидирует чекпоинт и корректно учитывается в реплее.

### [x] F2-03. Исправить все критические дефекты в `services/posting.py`, `inventory/lots_slots.py` и `inventory/inventory_count.py`
- **Файлы:** `backend/bormosklad/services/posting.py`, `backend/bormosklad/modules/inventory/lots_slots.py`, `backend/bormosklad/modules/inventory/inventory_count.py`
- **Что сделать:**
  1. **Возвраты (`salesreturn`, `retailsalesreturn`) в `posting.py`:**
     - Не вычислять `inward_unit_cost_minor` из розничной цены `line.price_minor` для `doc.doc_type in ("salesreturn", "retailsalesreturn")`!
     - Если у документа есть родительская отгрузка в `document_links` (`demand`/`retaildemand`), найти её удельную себестоимость по `assortment_id` (`computed_cost_minor * QTY_SCALE // qty_scaled`); если нет — передавать `inward_unit_cost_minor = None`, чтобы сработало восстановление по `last_outward_unit_cost` в `costing`.
  2. **Валюта, FEFO `expiry_date` и `bundle_overhead_minor`:**
     - Для приходных документов (`supply`, `enter`) умножать `unit_price_net` на `doc.currency_rate` (в целой/Decimal арифметике без `float`, с округлением half-up).
     - В `_post_single_warehouse_moves` подгружать `expiry_date` из `assortment` для всех ненулевых `line.lot_id` и передавать `expiry_date=...` в `PostingMoveInput`.
     - В `_expand_lines_for_posting` подгружать `bundle_overhead_minor` из `assortment` для `kind == "bundle"` и прибавлять `calc_line_cost_minor(line.quantity, bundle_overhead_minor)` к `document_lines.computed_cost_minor` строки комплекта.
  3. **Перемещения (`_post_move_document`):**
     - Вызывать `validate_tracking_codes` (outward с `source_wh_id`, inward на `target_wh_id`).
     - Обновлять `stock_lot_slot_balances` (списание с `source_wh_id`, приход на `target_wh_id`).
     - Учитывать `overhead_by_line` перемещения при формировании стоимости прихода на `target_wh_id`.
     - Обновлять `stock_ledger.computed_cost_minor` и `document_lines.computed_cost_minor` для перемещения.
  4. **Закрытые периоды, распроведение и синхронизация МП:**
     - В `update_document`: вызывать `enforce_closed_period` для `current.moment` И (если передан `payload.moment`) для `payload.moment`.
     - В `delete_document_in_tx`: вызывать `enforce_closed_period(conn, tenant_id, current.doc_type, current.moment)`.
     - В `unpost_document_in_tx`:
       - Откатывать `stock_lot_slot_balances` для всех строк с `lot_id`/`slot_id` (использовать `slot_id`, `lot_id` из `stock_ledger`);
       - Вызывать `mark_checkpoints_dirty_from(conn, tenant_id, wh_id, item_id, doc.moment)` перед постановкой `costing.repost_sku`;
       - Вызывать `bump_sync_state_in_tx` по всем затронутым `(warehouse_id, assortment_id)` (включая `customerorder` и `purchaseorder`!).
     - В `_post_customerorder` и `_post_purchaseorder`: вызывать `bump_sync_state_in_tx` по затронутым товарам склада!
     - Явно запретить прямое проведение `doc_type in ("processing", "inventory")` в `post_document_in_tx` (поднимать `BormoSkladError`, пока для них не вызван профильный сервис), чтобы не допускать молчаливого списания (`direction = -1`).
     - Добавить замер длительности проведения (`time.monotonic_ns()`) и вызов `metrics_registry.observe_doc_posting_ms(...)`; убрать мёртвую строку `_ = datetime.now(UTC)`.
     - После успешного проведения вызывать `run_matching_scenarios(...)` (для `event="POST"`).
  5. **`lots_slots.py`:** в `validate_tracking_codes` учитывать `doc_type = 'move'` (`-1` при `d.warehouse_id = warehouse_id`, `+1` при `d.target_wh_id = warehouse_id`).
  6. **`inventory_count.py`:** добавить `counted_qty: Decimal = Field(ge=Decimal("0"))`, агрегировать дубликаты `(assortment_id, slot_id)` во входном списке, нормализовать `ZERO_UUID -> None` в `InventoryDiscrepancy.slot_id`.
- **DoD:** Интеграционные тесты проверяют: (a) возврат `salesreturn` возвращает себестоимость 100 ₽, а не цену продажи 500 ₽; (b) `supply` в валюте с `currency_rate=90` приходуется по курсу; (c) `supply` с партией выставляет `fifo_cost_layers.expiry_date` для FEFO; (d) `move` серийного товара позволяет затем продать его со второго склада; (e) `PUT`/`DELETE` документа в закрытом периоде с подменой даты на открытый период блокируются `ClosedPeriodError`; (f) `customerorder` и `unpost` бампают `stock_sync_state.version`.

### [x] F2-04. Починить отчёт прибыльности по сотрудникам и расходы P&L
- **Файлы:** `backend/bormosklad/modules/reporting/service.py`, `backend/bormosklad/modules/finance/service.py`
- **Что сделать:**
  1. `reporting/service.py`:
     - В `get_profitability_report(group_by="employee")`: в `LEFT JOIN LATERAL` добавлять условие `AND d.doc_type IN ('salesreturn', 'retailsalesreturn')` и джойнить только родительские продажи `orig.doc_type IN ('demand', 'retaildemand')`, чтобы продажа, созданная из `customerorder`, всегда оставалась за владельцем `demand`, а не владельцем заказа.
     - В `get_turnover_report`: добавить опциональные параметры `warehouse_id: UUID | None = None` и `allowed_warehouse_ids: Sequence[UUID] | None = None`.
  2. `finance/service.py`:
     - В `get_pnl_report`: заменить `JOIN payment_articles` на `LEFT JOIN payment_articles` и учитывать исходящие платежи (`direction = -1`), где `(pa.id IS NULL OR pa.kind IN ('EXPENSE', 'BOTH'))` и `(ld.id IS NULL OR ld.doc_type NOT IN ('supply', 'purchaseorder'))`, при этом исключать оплаты поставщикам (если `pa.id IS NULL` и `fl.counterparty_id IS NOT NULL` и `fl.linked_doc_id IS NOT NULL` на приход).
- **DoD:** Интеграционный тест проверяет, что `demand` (владелец Менеджер Б), связанный с `customerorder` (владелец Менеджер А), в `get_profitability_report(group_by="employee")` относится на Менеджера Б, а связанный с этим `demand` возврат `salesreturn` (владелец Кассир В) — на Менеджера Б.

---

## PHASE 3 — Реальные воркеры, Честный ЗНАК, Маркетплейсы, PDF с кириллицей, POS и Remap 1.2 (P1–P2)

### [x] F3-01. Починить `workers/tasks.py` (реальная HTTP-доставка вебхуков, общий пул, метрики, cron-задачи)
- **Файлы:** `backend/bormosklad/workers/tasks.py`
- **Что сделать:**
  1. Вынести переиспользуемый `AsyncConnectionPool` (ленивый синглтон воркера с закрытием при shutdown) вместо создания пула в каждом вызове задачи.
  2. Реализовать **настоящую** HTTP-доставку в `deliver_webhook`:
     - В `tx1` прочитать из `webhook_deliveries` + `webhooks` (`url`, `secret`, `request_id`, `payload`, `attempt`, `status`).
     - Вызвать `validate_webhook_target_ip(url, resolve_dns=True)` (защита от DNS rebinding SSRF).
     - Вне транзакции БД отправить `POST` через `httpx.AsyncClient(timeout=10.0, follow_redirects=False)` с query-параметром `requestId=<request_id>`, JSON-телом `payload` и (если задан `secret`) заголовком `X-BormoSklad-Signature` (HMAC-SHA256 hex).
     - В `tx2`: при `2xx` поставить `status = 'DELIVERED'`; при ошибке / не-`2xx` увеличить `attempt`, записать `last_error`, а при `attempt >= 5` перенести в `webhook_dlq` через `record_delivery_failure_to_dlq(...)`.
  3. В `repost_sku`: замерять время выполнения и вызывать `metrics_registry.observe_repost_sku_ms(...)`.
  4. Добавить зарегистрированные задачи воркера: `costing.generate_monthly_checkpoints`, `integrations.sync_marketplace_channel`, `integrations.reconcile_marketplace_channel`, `iam.cleanup_expired_tokens`.
- **DoD:** Тест с `httpx.MockTransport` подтверждает реальную отправку POST с `requestId` и HMAC-подписью, переход в `DELIVERED` при 200 и переход в `webhook_dlq` при 502/таймауте.

### [x] F3-02. Привести Честный ЗНАК (ПП РФ № 1944 / ФФД 1.2), POS API 1.0 и `apps/pos` к боевому виду
- **Файлы:** `backend/bormosklad/modules/retail/marking.py`, `backend/bormosklad/modules/retail/service.py`, `backend/bormosklad/api/pos10/router.py`, `backend/bormosklad/core/config.py`, `apps/pos/src-tauri/src/lib.rs`
- **Что сделать:**
  1. `marking.py`:
     - В `HttpGisMtClient`: различать `httpx.TimeoutException` / `httpx.TransportError` / `status_code >= 500` (инициируют fallback на Локальный модуль) и `4xx` ошибки (поднимать явную ошибку `BormoSkladError`, не маскируя `401/403` под таймаут). Поддержать заголовок `X-API-KEY`.
     - Проверять **все** поля блокировки ПП РФ № 1944 в ответе `/api/v4/true-api/codes/check`: `found is True`, `valid is True`, `verified is True`, `realizable is not False`, `utilised is not False`, `sold is not True`, `isBlocked is not True`, и (если есть `expireDate`) `expireDate > now`.
     - Извлекать и передавать в тег `1265` реальные `reqId` и `reqTimestamp` из JSON-ответа ГИС МТ (а при fallback — из ответа Локального модуля ЧЗ).
     - В `LocalModuleClient`: поддержать Basic Auth (`username`/`password`), парсинг `results[0]` (`isBlocked`, `isSold`, `inst`, `version`, `reqId`, `reqTimestamp`).
     - Добавить настройку `marking_allow_offline_structural_fallback: bool = False` в `config.py`. Если ни ГИС МТ, ни Локальный модуль не доступны и флаг `False` -> возвращать `valid=False` (fail-closed) с `source="UNAVAILABLE"`.
  2. `api/pos10/router.py` и `modules/retail/service.py`:
     - Передавать настроенные клиенты ГИС МТ / Локального модуля из `settings` (с возможностью DI для тестов) в `validate_datamatrix_permissive`.
     - Передавать `tracking_codes=[ln.datamatrix]` (если задан) в `DocumentLineCreate` при создании `retaildemand` / `retailsalesreturn`.
     - Добавить проверку `require_open_shift` в `pos_cash_in` и `pos_cash_out`.
     - Реализовать `create_document_in_tx` + `record_fiscal_receipt_in_tx` и выполнять их в **одной** транзакции `tenant_tx` в `pos_retail_demand` и `pos_retail_return` (атомарность + идемпотентность по `sync_id`).
     - Вычислять `fiscal_doc_number` инкрементально в рамках смены (`COALESCE(MAX(fiscal_doc_number), 0) + 1`), а не хардкодить `1`.
  3. `apps/pos/src-tauri/src/lib.rs`:
     - Реализовать перекодировку UTF-8 -> CP866 в `build_escpos_receipt` (полная таблица для кириллицы `А-Я`, `а-я`, `Ё`, `ё`, `№` + ASCII).
     - Добавить метод `nack_failed(&mut self, sync_ids: &[String])` в `OfflineSyncQueue` для возврата чеков из `Sending` обратно в `Pending` при сбое сети + юнит-тесты на CP866 и `claim -> nack -> retry -> ack`.
- **DoD:** Юнит- и интеграционные тесты проверяют: отказ продажи при `sold=True`/`isBlocked=True`/просроченном `expireDate`; `reqId` от ЦРПТ в теге 1265; `401` от ГИС МТ не уходит в фейковый fallback; CP866 байты в `apps/pos` и `nack_failed`; атомарность `retaildemand` + `fiscal_receipt` и проверку открытой смены на `cash_in`/`cash_out`.

### [x] F3-03. Довести адаптеры маркетплейсов (Ozon, WB, Яндекс Маркет) и батчевые апдейты
- **Файлы:** `backend/bormosklad/modules/integrations/marketplaces/adapters.py`, `backend/bormosklad/modules/integrations/marketplaces/state_table.py`
- **Что сделать:**
  1. `adapters.py`:
     - Реализовать настоящие HTTP-методы `fetch_stocks()` для всех трёх адаптеров:
       - `OzonHttpAdapter`: `POST /v4/product/info/stocks` (или `/v3/product/info/stocks`) по `filter.offer_id`.
       - `WildberriesHttpAdapter`: `POST /api/v3/stocks/{warehouseId}` с `{"skus": [...]}`.
       - `YandexMarketHttpAdapter`: `POST /campaigns/{campaignId}/offers/stocks` с `{"skus": [...]}`.
     - В `WildberriesHttpAdapter.push_stocks()`: группировать `items` по `it.external_warehouse_id or self.warehouse_id` перед отправкой чанков по 1000.
     - В `YandexMarketHttpAdapter.push_stocks()`: добавлять обязательное поле `updatedAt` (ISO-8601 UTC) в каждый элемент `items`.
     - В `_request_with_retry_after`: безопасно парсить `Retry-After` (целое число, дробное число, HTTP-дата через `email.utils.parsedate_to_datetime`, дефолт `1.0`).
     - В `reconcile_channel`: заменить цикл поштучных `UPDATE` на один пакетный `UPDATE ... FROM unnest(...)`.
  2. `state_table.py`: перевести `mark_sync_success` и `mark_sync_cooldown` с цикла поштучных `UPDATE` на пакетный `UNNEST`.
- **DoD:** Контрактные тесты с `httpx.MockTransport` покрывают `push_stocks` (включая мульти-склад WB, `updatedAt` в ЯМ, HTTP-date `Retry-After`) и `fetch_stocks` для Ozon, WB и Яндекс Маркета.

### [x] F3-04. Починить PDF с кириллицей и ZPL/TSPL в `crates/bormosklad-core/src/printing.rs`
- **Файлы:** `crates/bormosklad-core/Cargo.toml`, `crates/bormosklad-core/src/printing.rs`
- **Что сделать:**
  1. Добавить `serde_json = "1"` в `crates/bormosklad-core/Cargo.toml` и заменить хрупкий `extract_json_str` на честный разбор `serde_json::Value`.
  2. В `build_pdf_bytes`:
     - Форматировать суммы из `sum_minor` / `price_minor` в человекочитаемый вид (`123.45 RUB` — в целой арифметике без `f64`!).
     - Рендерить таблицу строк документа (`positions[]`: №, наименование/ID, кол-во, цена, сумма), а также реквизиты организации и контрагента.
     - Обеспечить корректное отображение кириллицы в PDF (не заменять русские буквы на `'?'` — использовать кодировку CP1251/WinAnsi с таблицей `/Differences` или UTF-16BE/встроенный шрифт/транслитерацию без потери данных — предпочтительно полноценная CP1251 `/Encoding` или embedded TrueType).
  3. В `build_zpl_label` и `build_tspl_label`:
     - Для `barcode_type == "price_tag"` не выводить DataMatrix (выводить крупно название и цену).
     - В ZPL санитизировать `\r` и `\n` в `title`/`barcode_data`/`price_text`.
     - В TSPL добавлять `CODEPAGE UTF-8`.
  4. Пересобрать Rust-крейт через `uv run maturin develop -m crates/bormosklad-core/Cargo.toml`.
- **DoD:** Rust- и Python-тесты проверяют: кириллица в PDF не превращается в `????`, позиции документа и форматированная сумма присутствуют в PDF, `barcode_type="price_tag"` не содержит `^BXN`/`DMATRIX`.

### [x] F3-05. Добить недоделки Remap 1.2, MCP, Vendor API 1.0 и CommerceML
- **Файлы:** `crates/bormosklad-core/src/remap_filter.rs`, `backend/bormosklad/api/remap12/*`, `backend/bormosklad/api/mcp_router.py`, `backend/bormosklad/modules/integrations/mcp/server.py`, `backend/bormosklad/api/vendor10.py`, `backend/bormosklad/modules/integrations/commerceml/exchange.py`
- **Что сделать:**
  1. `remap_filter.rs` + `filter_compiler.py`:
     - Поддержать экранирование `\;` в значениях фильтра.
     - Поддержать официальный формат фильтрации кастомных атрибутов МойСклад: URL `https://.../metadata/attributes/<uuid>` (маппить в `attr.<uuid>`).
  2. `api/remap12/`:
     - В `router.py`: использовать `remap_json_response` и ставить вебхуки в **той же** транзакции (через `_in_tx` хелперы) для всех сущностей (`product`, `counterparty`, `store`, `organization`, документы); в `GET /{type}/{id}` проверять `kind` для `product`/`variant`/`bundle`/`service`; в `GET /{type}/{id}/positions` использовать SQL `COUNT(*) + LIMIT/OFFSET`; в `remap_list_entities` экранировать `%`/`_` в `search`, поддержать `search`/`order` на `organization`/`store`, определять наличие `isDeleted` по распарсенным clauses (`bormosklad_core.parse_remap_filter`), а не по подстроке.
     - В `dataloader.py`: сделать итеративный multi-hop `expand` (по уровням глубины 1 -> 2 -> 3), чтобы работали цепочки вроде `contract.agent`, `positions.assortment.folder`.
     - В `reports.py` и `serializers.py`: в `_parse_range` учитывать `tz_name` тенанта и не перезаписывать существующий `tzinfo` (`.astimezone(UTC)` вместо `.replace(tzinfo=UTC)`); добавить `"sellCost"` и `"profit"` в `mask_cost_fields`; в `serialize_document_remap` подставлять фактический `kind` ассортимента в `positions[].assortment.meta`.
     - В `context_and_ops.py`: в `/restore` проверять закрытый период и явно гарантировать `applicable = FALSE` (черновик) + аудит.
     - В `ratelimit.py`: удалять пустые просроченные ключи `token_id` из `_buckets` для предотвращения утечки памяти.
  3. `api/mcp_router.py` и `mcp/server.py`:
     - Поддержать `notifications/initialized` (возвращать HTTP `202` / пустой ответ), перехватывать битый JSON (`-32700 Parse error`), удалить дубликат `create_draft_document` из `mcp/server.py`, объединить создание черновика и аудит в одну `tenant_tx`, валидировать `1 <= days <= 3650` в `get_profitability_summary`.
  4. `api/vendor10.py`: валидировать `VendorStatusUpdate.status` через `Literal["INSTALLED", "ACTIVE", "SUSPENDED", "Activated", "SettingsRequired", "Activating", "Suspended"]`.
  5. `commerceml/exchange.py`: заменять `windows-1251` только внутри XML-декларации `<?xml ...?>` (regex), поддержать ключи `value` и `gtin` при экспорте `barcodes`.
- **DoD:** Контрактные и юнит-тесты подтверждают: `filter=https://.../metadata/attributes/<uuid>=val`, `\;` в значениях, multi-hop `expand`, корректную работу `_parse_range` с `+03:00`, `notifications/initialized` и `-32700` в `/mcp`, валидацию статуса в Vendor API.

---

## PHASE 4 — Наблюдаемость, MRP-исполнение, Сценарии, Мигратор и утечки ресурсов (P2–P3)

### [x] F4-01. Починить Prometheus `/metrics` (RLS на `stock_sync_lag_count` + `repost_sku_sum_ms`)
- **Файлы:** `backend/bormosklad/api/app.py`, `backend/bormosklad/core/observability.py`
- **Что сделать:**
  1. `observability.py`: добавить `bormosklad_repost_sku_sum_ms` (counter) в `render_prometheus()`.
  2. `api/app.py`: в `/metrics` вызывать `SELECT procrastinate_depth, sync_lag_count FROM public.get_system_metrics_snapshot()` (созданную в `0007_audit_round2_fixes.sql`), чтобы `bormosklad_stock_sync_lag_count` показывал реальное число dirty-записей поверх `FORCE RLS`.
- **DoD:** Интеграционный тест с dirty-строкой в `stock_sync_state` проверяет, что `GET /metrics` под `bormosklad_app` возвращает `bormosklad_stock_sync_lag_count >= 1` и содержит `bormosklad_repost_sku_sum_ms`.

### [x] F4-02. Дописать исполнение MRP, Сценарии, CLI-мигратор и закрытие HTTP-клиентов
- **Файлы:** `backend/bormosklad/modules/mrp/service.py`, `backend/bormosklad/services/posting.py`, `backend/bormosklad/modules/docs/scenarios.py`, `backend/bormosklad/cli/migrate_moysklad.py`, `backend/bormosklad/modules/printing/gotenberg.py`, `backend/bormosklad/modules/reporting/olap.py`
- **Что сделать:**
  1. `mrp/service.py` (и оркестрация в `services/`): реализовать `execute_production_task(...)` — атомарное списание материалов по техкарте с `warehouse_id`, расчёт себестоимости выпуска (себестоимость списанного сырья + `processing_overhead_minor` + сумма `labor_cost_minor` этапов через `allocate_processing_output_costs`), оприходование готовой продукции на `target_wh_id` и перевод `production_tasks.status = 'DONE'`.
  2. `docs/scenarios.py`: поддержать составные условия `AND` / `OR` в `evaluate_safe_condition`, безопасную обработку `InvalidOperation` (`return False`), и реальное выполнение действий (`LOG_AUDIT` -> запись в `audit_events`, `ENQUEUE_WEBHOOK` -> постановка вебхука) в `run_matching_scenarios`.
  3. `cli/migrate_moysklad.py`: реализовать `fetch_source_entities()` (`GET /entity/{type}?limit=...&offset=...` с retry на 429) и `run_catalog_migration()` в `MoySkladMigrator`; подключить реальный запуск в `main()` (с флагом `--dry-run`).
  4. `printing/gotenberg.py` и `reporting/olap.py`: добавить `aclose()` / `__aenter__` / `__aexit__` в `GotenbergOfficeAdapter` и переиспользуемый `client: httpx.AsyncClient | None = None` + `aclose()` в `ClickHouseTier3Exporter`.
- **DoD:** Интеграционные и юнит-тесты проверяют: полный цикл `execute_production_task` (списание сырья -> оприходование продукции с точной себестоимостью -> `status == 'DONE'`); `AND`/`OR` сценарии с записью в `audit_events`; миграцию каталога через `httpx.MockTransport` в `MoySkladMigrator`.

---

## Финальная верификация (Mandatory Gate)

После завершения всех 4 фаз прогнать полный гейт и убедиться в 0 ошибок и 0 предупреждений:
```bash
uv run maturin develop -m crates/bormosklad-core/Cargo.toml
make lint
make typecheck
make arch-check
make test-rust
make test-python
make test-integration
python migrations/lint_sql.py
```
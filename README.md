<div align="center">

<img src="docs/images/logo.png" alt="Логотип BormoSklad" width="128" height="128" />

# BormoSklad

**Свободная self-hosted платформа для товароучёта, склада (WMS), торговли, розничной кассы (POS) и лёгкого производства (MRP)**  
*Открытая drop-in альтернатива **МойСклад (Remap 1.2)** на базе **Python 3.13/3.14**, **Rust (PyO3)** и **PostgreSQL 18+***

**Русский** · [English](README.en.md) · [Журнал изменений](CHANGELOG.ru.md)

[![CI](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml)
[![Лицензия: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-10B981.svg)](LICENSE)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%20%7C%203.14-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Rust 2024](https://img.shields.io/badge/Rust-PyO3%20%2F%20Maturin-F97316?logo=rust&logoColor=white)](Cargo.toml)
[![PostgreSQL 18+](https://img.shields.io/badge/PostgreSQL-18%2B%20FORCE%20RLS-336791?logo=postgresql&logoColor=white)](migrations/)
[![React 19](https://img.shields.io/badge/Web%20UI-React%2019%20%2B%20TanStack-61DAFB?logo=react&logoColor=0F172A)](frontend/)
[![Tauri v2 POS](https://img.shields.io/badge/Offline%20POS-Tauri%20v2%20%2B%20SQLite-24C8DB?logo=tauri&logoColor=white)](apps/pos/)
[![МойСклад Remap 1.2](https://img.shields.io/badge/API-%D0%9C%D0%BE%D0%B9%D0%A1%D0%BA%D0%BB%D0%B0%D0%B4%20Remap%201.2-6366F1)](#5-протоколов-и-api)
[![MCP-сервер](https://img.shields.io/badge/%D0%98%D0%98--%D0%B0%D0%B3%D0%B5%D0%BD%D1%82%D1%8B-MCP%20%D0%B2%D1%81%D1%82%D1%80%D0%BE%D0%B5%D0%BD-8B5CF6)](#5-протоколов-и-api)
[![Поддержать проект](https://img.shields.io/badge/%E2%9D%A4-%D0%9F%D0%BE%D0%B4%D0%B4%D0%B5%D1%80%D0%B6%D0%B0%D1%82%D1%8C%20%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82-E53935)](https://www.donationalerts.com/r/bormotoon)

[Быстрый старт](#-быстрый-старт-за-5-минут) · [Возможности](#-ключевые-возможности) · [Скриншоты](#-скриншоты-интерфейса-и-кассы) · [Архитектура](#-архитектура) · [Бенчмарки](#-подтверждённые-бенчмарки) · [Переезд с МойСклад](#-переезд-с-мойсклад) · [API и MCP](#-5-протоколов-и-api) · [Продакшен](#-развёртывание-в-продакшене) · [FAQ](#-частые-вопросы-faq) · [Поддержать](#-поддержать-проект)

</div>

---

## Что такое BormoSklad?

**BormoSklad** — это полноценная, бесплатная, self-hosted ERP-система для складского учёта, оптовой и розничной торговли, работы с маркетплейсами и лёгкого производства. Она работает на вашем собственном сервере **без платы за пользователей, без привязки к облачному провайдеру и без лишних брокеров** (никакого Redis или Kafka — только PostgreSQL 18+).

Система одинаково удобна для **владельца магазина или селлера на маркетплейсах** (Wildberries, Ozon, Яндекс Маркет), которому нужна простая и прозрачная замена облачному учёту, и для **архитектора или DevOps-инженера**, которому критичны точная целочисленная бухгалтерия без `float`, изоляция тенантов через `FORCE RLS` и пересчёт FIFO за миллисекунды.

> **Главный инженерный принцип:**  
> **Python** отвечает за оркестрацию и бизнес-домен · **Rust** отвечает за горячие вычисления (FIFO/AVCO/FEFO, AST фильтров, PDF и термоэтикетки) · **PostgreSQL 18+** хранит транзакционную истину.

### Почему выбирают BormoSklad?

| Критерий | Облачные ERP / SaaS | **BormoSklad (Self-Hosted)** |
| :--- | :--- | :--- |
| **Владение и стоимость** | Ежемесячная подписка за сотрудников и модули | **100% Open Source (AGPL-3.0)**, без лимитов на пользователей и склады |
| **Точность расчётов** | Нередко `float` и скрытые копеечные расхождения | **Строгий Zero-Float** (`BIGINT` 1/10 000 валюты, `NUMERIC(18,6)` для штук) |
| **Аудит и история** | Перезапись строк, сложно расследовать правки задним числом | **Неизменяемый `append-only` регистр `stock_ledger`** с ревизиями и чекпоинтами |
| **Скорость себестоимости** | Долгие ночные пересчёты | **19,74 мс** на 20 000 движений по SKU в нативном Rust без GIL |
| **Совместимость с МойСклад** | Привязка к вендору | **Встроенный фасад Remap 1.2 + утилита `bormosklad-migrate`** |
| **Офлайн-розница** | Пропал интернет — касса встала | **Нативная касса Tauri v2 + SQLite WAL** с фолбэком 1,5 с на Локальный модуль |
| **ИИ и автоматизация** | Внешние обёртки без контроля прав | **Встроенный MCP-сервер (`/mcp`)** с RBAC и скрытием закупочных цен |
| **Инфраструктура** | Сложные микросервисы + Redis + Kafka | **Простой стек: App + Worker + PostgreSQL 18+** |

---

## 🚀 Быстрый старт за 5 минут

Для запуска нужны только **Docker** и **Docker Compose** (v2+). Устанавливать Python, Rust или Node.js вручную не требуется!

```bash
# 1. Скачайте репозиторий
git clone https://github.com/Bormotoon/BormoSklad.git
cd BormoSklad

# 2. Создайте файл настроек окружения
cp .env.example .env

# 3. Запустите PostgreSQL 18, миграции, API + веб-интерфейс и воркер
docker compose up -d --build
```

Через 15–30 секунд (при первой сборке) все сервисы будут готовы к работе:

| Сервис | Адрес | Описание |
| :--- | :--- | :--- |
| **Веб-интерфейс ERP** | `http://localhost:8000` | Полноценный интерфейс на React 19 (Каталог, Документы, Отчёты, Финансы, MRP, Этикетки) |
| **Документация API** | `http://localhost:8000/docs` | Интерактивный OpenAPI 3.1 Swagger UI для `/api/v2/` |
| **Проверка здоровья** | `http://localhost:8000/healthz` | Проба доступности сервиса и подключения к PostgreSQL |
| **Метрики Prometheus** | `http://localhost:8000/metrics` | Мультипроцессные HTTP-метрики и счётчики задач Procrastinate |

> [!TIP]
> **Нужны печатные шаблоны DOCX/XLSX через Gotenberg?**  
> Запустите дополнительный профиль: `docker compose --profile gotenberg up -d`. Все базовые печатные формы PDF (УПД, ТОРГ-12, Счёт, Акт, Лист сборки) и термоэтикетки ZPL/TSPL работают **из коробки** через встроенный в Rust движок Typst — без лишних контейнеров!

<details>
<summary><b>🛠 Локальная среда для разработчиков (Python 3.13/3.14 + Rust + Node 22)</b></summary>

Требования: [`uv`](https://docs.astral.sh/uv/), Rust stable (edition 2024), Node.js 22+, Docker.

```bash
cp .env.example .env
make setup          # uv sync --group dev + сборка crates/bormosklad-core через Maturin
make db-up          # запуск локального контейнера PostgreSQL 18
make migrate-up     # применение всех 18 SQL-миграций (с FORCE RLS)

# Запуск API (терминал 1) и воркера Procrastinate (терминал 2)
uv run granian --interface asgi bormosklad.api.app:app --host 0.0.0.0 --port 8000 --reload
uv run python -m bormosklad.workers.app

# Запуск dev-сервера фронтенда React 19 (терминал 3)
cd frontend && npm ci && npm run dev
```

Полная локальная проверка перед коммитом или PR:

```bash
make check               # ruff, clippy -D warnings, basedpyright --strict, import-linter, Squawk, cargo test, pytest -m unit
make test-integration    # интеграционные тесты PostgreSQL 18 (FORCE RLS, конкурентность, E2E)
make bench               # воспроизведение SLA-бенчмарков (scripts/bench_sla.py)
```

</details>

---

## ✨ Ключевые возможности

<table>
<tr>
<td width="50%" valign="top">

### 📦 Каталог, цены и документооборот
- **Полный справочник номенклатуры**: товары, модификации, комплекты (с компонентами), услуги, партии, серийные номера и пользовательские поля.
- **21 тип документов**: заказы покупателей и поставщикам, приёмки, отгрузки, перемещения, оприходования, списания, инвентаризации, возвраты, техоперации, счета, розничные продажи, отчёты комиссионеров и прайс-листы.
- **Безопасная работа и история**: проведение/распроведение с версионированием, цепочки связанных документов, корзина (`/trash` + `/restore`), даты запрета редактирования и **вставка табличной части из Excel (`Ctrl+V`)**.
- **Мультивалютность и скидки**: автозагрузка курсов **ЦБ РФ** (прямые и обратные котировки с кратностью), типы цен, скидки в базисных пунктах (`bps`) и бонусные программы.

### 🏭 Склад (WMS) и лёгкое производство (MRP)
- **Адресное хранение**: зоны и ячейки склада, ячеечная инвентаризация (включая точный расчёт остатков задним числом на `doc.moment`).
- **Три учётных контура**: строгое разделение `reserve_qty` (резерв), `intransit_qty` (в пути) и `available_qty` (доступно).
- **Волновая сборка и автозаказ**: батчевый подбор партий FEFO (`Wave Picking`) и автопополнение **Min-Max**, учитывающее открытые закупки, перемещения и производственные задания.
- **Лёгкое производство (MRP)**: техкарты (BOM), этапы производства, производственные задания и единые документы выпуска `processing`.

</td>
<td width="50%" valign="top">

### 💰 Финансы, себестоимость и аналитика
- **Точный движок себестоимости (Rust)**: детерминированный пересчёт **FIFO**, **AVCO** и **FEFO** с помесячными чекпоинтами (`monthly_cost_checkpoints`) и каскадным пересчётом перемещений.
- **Финансовый учёт**: входящие и исходящие платежи, кассовые ордера, статьи ДДС, взаиморасчёты с контрагентами, **ОПиУ (P&L)** и **ДДС (Cashflow)**.
- **Обмен с банками**: нативный импорт и экспорт выписок **`1CClientBankExchange v1.02 / v1.03`**.
- **Аналитика и OLAP**: остатки с aging, оборачиваемость, прибыльность, **ABC/XYZ-анализ** с прогнозом вымывания и OLAP-витрины — с учётом прав ABAC по складам и точных валютных курсов.

### 🛒 Офлайн-касса (POS), маркетплейсы и печать
- **Нативная офлайн-касса (`apps/pos/`)**: десктоп-приложение на **Tauri v2 + SQLite WAL + React** с авторизацией кассира, открытием/закрытием смены, возвратами, проверкой **«Честного ЗНАКа»** (CDN ГИС МТ + фолбэк 1,5 с на Локальный модуль, проверка `expireDate`, fail-closed), Fiscal API 1.0 и печатью на сетевой принтер **ESC/POS по TCP**.
- **Маркетплейсы и BormoBridge**: подключение к **BormoStats** в 1 клик (передача FIFO/AVCO себестоимости, FBO-зеркала складов, отчёты реализации, OPEX, PIM-каталог), а также коннекторы **Wildberries, Ozon и Яндекс Маркет** (FBS/FBO).
- **ЭДО и 1С**: формализованный **УПД 5.03 XML** (`ON_NSCHFDOPPR` с КИЗ/ОСУ) и **1С CommerceML 2.0**.
- **Встроенный PDF и термоэтикетки**: нативный рендер **Typst PDF** в Rust (УПД, ТОРГ-12, Счёт, Акт, Лист сборки за ~244 мс) и студия этикеток **ZPL II (`^CI28` UTF-8) / TSPL** (GS1 DataMatrix, GS1-128, EAN-13).

</td>
</tr>
</table>

---

## 📸 Скриншоты интерфейса и кассы

Современный веб-интерфейс на **React 19 + Tailwind CSS 4 + TanStack Router & Query** с ленивой загрузкой модулей, курсорной пагинацией, живыми SSE-уведомлениями о фоновых задачах и нативной кассой **Tauri v2**.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/catalog.png" alt="Каталог и остатки" width="100%" />
      <br /><sub><b>Каталог и остатки</b> — товары, модификации, комплекты, контуры остатков и карточка товара</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/docs.png" alt="Документы и операции" width="100%" />
      <br /><sub><b>Документы и проведение</b> — 21 тип документов, вставка из Excel, НДС/скидки, PDF и УПД XML</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/finance.png" alt="Финансы и взаиморасчёты" width="100%" />
      <br /><sub><b>Финансы и аналитика</b> — платежи, ОПиУ, ДДС, обмен с банками 1С, взаиморасчёты</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/mrp.png" alt="Лёгкое производство MRP" width="100%" />
      <br /><sub><b>Лёгкое производство (MRP)</b> — техкарты (BOM), этапы, задания и акты выпуска</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/pos.png" alt="Офлайн-касса Tauri v2" width="100%" />
      <br /><sub><b>Офлайн-касса (Tauri v2)</b> — очередь SQLite WAL, смены, Честный ЗНАК, печать ESC/POS TCP</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/labels.png" alt="Редактор термоэтикеток ZPL и TSPL" width="100%" />
      <br /><sub><b>Студия термоэтикеток</b> — ZPL II (^CI28) и TSPL с GS1 DataMatrix / EAN-13</sub>
    </td>
  </tr>
</table>

<details>
<summary><b>🖼 Показать остальные скриншоты (Розница, Интеграции и BormoBridge, Права IAM/RBAC, Справочники)</b></summary>
<br />

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/retail.png" alt="Розница и смены" width="100%" />
      <br /><sub><b>Розница и смены</b> — торговые точки, смены, кассовые операции и фискальные чеки</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/integrations.png" alt="Интеграции и BormoBridge" width="100%" />
      <br /><sub><b>Интеграции и BormoBridge</b> — синхронизация с BormoStats в 1 клик, WB/Ozon/YM, вебхуки DLQ</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/iam.png" alt="Права доступа IAM и RBAC" width="100%" />
      <br /><sub><b>IAM и контроль доступа</b> — роли RBAC, ABAC по складам, скрытие закупки <code>can_view_cost</code></sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/refs.png" alt="Справочники и настройки" width="100%" />
      <br /><sub><b>Справочники и настройки</b> — юрлица, склады, валюты (ЦБ РФ), доп. поля</sub>
    </td>
  </tr>
</table>

</details>

---

## 🏗 Архитектура

BormoSklad построен как **строго изолированный модульный монолит** с **нативным вычислительным ядром на Rust** и **PostgreSQL 18+** в роли единого источника транзакционной истины. Это избавляет от накладных расходов микросервисов, Redis и Kafka, обеспечивая при этом скорость уровня C/Rust на горячих путях.

<p align="center">
  <img src="docs/images/architecture_ru.svg" alt="Инфографика архитектуры BormoSklad" width="100%" />
</p>

<details>
<summary><b>🔬 Техническая схема: проведение документа и транзакционный Outbox (Mermaid)</b></summary>

```mermaid
sequenceDiagram
    autonumber
    participant Client as Web UI / Касса / Remap 1.2
    participant API as FastAPI + Granian
    participant PG as PostgreSQL 18+ (FORCE RLS)
    participant Worker as Воркер Procrastinate
    participant Rust as bormosklad_core (Rust PyO3)

    Client->>API: POST /api/v2/documents/{id}/post
    API->>PG: BEGIN + SET LOCAL app.tenant_id = :tenant
    API->>PG: SELECT stock_balances ORDER BY (wh_id, sku_id) FOR UPDATE
    API->>PG: INSERT append-only stock_ledger (doc_revision + 1)
    API->>PG: UPDATE stock_balances + counterparty_balances
    API->>PG: Постановка costing.repost_sku и вебхуков (в той же TX!)
    PG-->>API: COMMIT (атомарно — откат отменяет и задачи)
    API-->>Client: 200 OK + SSE-уведомление в реальном времени

    Worker->>PG: Забирает задачу costing.repost_sku
    Worker->>PG: Загружает monthly_cost_checkpoint + срез регистра
    Worker->>Rust: replay_fifo_batch(slice) [GIL освобождён]
    Rust-->>Worker: Точные слои и COGS в i64/i128 (19,74 мс / 20k)
    Worker->>PG: Сохраняет fifo_cost_layers и себестоимость
```

</details>

<details>
<summary><b>🛡 10 нерушимых инженерных инвариантов (для архитекторов и аудиторов)</b></summary>

Каждый коммит проходит автоматические ворота CI (`ruff`, `basedpyright --strict`, `cargo clippy -D warnings`, `import-linter`, `squawk-cli`, `cargo audit`, `proptest`, `Hypothesis` и живые интеграционные тесты PostgreSQL 18):

1. **Zero-Float арифметика:** деньги хранятся в `BIGINT` в `1/10 000` единицы валюты (`MinorMoney`), количества — в `NUMERIC(18,6)` (`Decimal` в Python, `i64 × 10^6` в Rust). В Rust действуют `#![deny(clippy::float_arithmetic)]` и `#![forbid(unsafe_code)]`.
2. **Append-Only регистр:** проведённые строки `stock_ledger` никогда не перезаписываются `UPDATE`. Распроведение помечает прежнюю ревизию `is_active = FALSE` и вставляет `doc_revision + 1`.
3. **Детерминированный порядок блокировок:** затронутые пары `(warehouse_id, assortment_id)` сортируются лексикографически по UUID перед единым `SELECT ... FOR UPDATE` — взаимные блокировки исключены конструктивно.
4. **Обязательный `FORCE RLS` + `SET LOCAL`:** каждая тенантная таблица защищена `FORCE ROW LEVEL SECURITY` и составными внешними ключами. Все запросы выполняются внутри `tenant_tx()` через транзакционный `set_config('app.tenant_id', ..., true)` (безопасно для PgBouncer transaction pooling).
5. **Никакого ORM на горячих путях:** только `psycopg 3` + SQLAlchemy **Core** — без lazy-loading и накладных расходов Unit-of-Work.
6. **Батчевый Rust FFI без GIL:** в `bormosklad_core` передаются целые срезы SKU и документы целиком с освобождением GIL (`py.allow_threads(...)`), а `.pyi`-стабы строго синхронизированы.
7. **Границы модульного монолита:** 11 доменов в `backend/bormosklad/modules/` не имеют права импортировать внутренности друг друга (проверяется `import-linter`).
8. **Транзакционный Outbox (Procrastinate):** задачи пересчёта, вебхуки и синхронизация ставятся в очередь через **то же соединение `psycopg 3`** внутри `tenant_tx`, поэтому откат транзакции атомарно отменяет задачи.
9. **Точность протокола Remap 1.2:** в `PUT` пропущенное поле ≠ `null` (`model_fields_set`), `POST` с повторным `syncId` идемпотентен, а при `can_view_cost = False` поля `buyPrice`, `cost` и маржа маскируются на всех уровнях вложенности (включая `expand`, отчёты, печатные формы и MCP).
10. **Строгая типизация и PBT:** `basedpyright --strict` с 0 ошибок + property-based тесты `proptest` (Rust) и `Hypothesis` (Python) для проверки законов сохранения остатков и себестоимости.

Подробные архитектурные решения описаны в [`docs/adr/`](docs/adr/) и [`AGENTS.md`](AGENTS.md).

</details>

---

## ⚡ Подтверждённые бенчмарки

Все замеры воспроизводятся локально командой `make bench` (`uv run python scripts/bench_sla.py`). Полный вывод `EXPLAIN (ANALYZE, BUFFERS)` опубликован в [`docs/architecture/BENCHMARKS.md`](docs/architecture/BENCHMARKS.md).

<p align="center">
  <img src="docs/images/benchmarks_ru.svg" alt="Инфографика SLA-бенчмарков BormoSklad" width="100%" />
</p>

---

## 🔌 5 протоколов и API

Один ASGI-сервер BormoSklad обслуживает пять чётко разделённых протокольных контуров:

| Контур | Базовый путь | Авторизация | Ключевые возможности |
| :--- | :--- | :--- | :--- |
| **Нативный REST v2** | `/api/v2/` | Bearer / Basic / API Key | OpenAPI 3.1, курсорная пагинация, stateless HMAC-тикеты **SSE** (`/events/stream`), полный ERP и BormoBridge |
| **МойСклад Remap 1.2** | `/api/remap/1.2/` | Basic / Bearer Token | 30+ сущностей, Rust AST `?filter=`, `?search=`, `expand=`, облегчённый `MetaArray`, идемпотентный `syncId`, PG rate limiter |
| **POS API 1.0** | `/api/posap/1.0/` | Bearer Token | Торговые точки, смены, внесения/выплаты, офлайн-чеки, Честный ЗНАК и Fiscal API 1.0 |
| **Vendor API 1.0** | `/api/vendor/1.0/` | JWT + JTI Nonce | Совместимость со встраиваемыми iframe-виджетами МойСклад и SDK |
| **ИИ MCP-сервер** | `/mcp` | Scoped Token | Нативные инструменты Model Context Protocol для ИИ-агентов с RBAC и скрытием закупочных цен |

<details>
<summary><b>📋 Быстрые примеры запросов к API (curl)</b></summary>

```bash
# 1. Получить Bearer-токен
TOKEN=$(curl -s -X POST http://localhost:8000/api/v2/iam/tokens \
  -u "admin@example.com:your-password" | jq -r '.access_token')

# 2. Запросить товары через совместимый API МойСклад Remap 1.2 (с поиском и фильтром)
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/remap/1.2/entity/product?search=кофе&limit=20" | jq .

# 3. Получить актуальные остатки (резерв / в пути / доступно)
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v2/inventory/balances" | jq .
```

</details>

---

## 🔄 Переезд с МойСклад

Переход с МойСклад не требует переписывать существующие интеграции или вручную переносить каталог. В BormoSklad встроена CLI-утилита **`bormosklad-migrate`** — возобновляемый, идемпотентный мигратор, проверенный сквозным E2E-тестом на живом PostgreSQL 18:

```bash
# Перенос валют, юрлиц, складов, папок, контрагентов, договоров, проектов,
# товаров, комплектов (включая компоненты), начальных остатков и открытых заказов
uv run bormosklad-migrate \
  --source-url https://api.moysklad.ru/api/remap/1.2 \
  --source-token "$MOYSKLAD_TOKEN" \
  --target-url http://localhost:8000/api/remap/1.2 \
  --target-token "$BORMOSKLAD_TOKEN" \
  --state-file ./migration_state.json
```

- **Возобновляемость**: при обрыве связи запуск продолжается с места остановки через `--state-file`.
- **Идемпотентность**: повторный прогон безопасно пропускает уже перенесённые сущности по `syncId`.
- **Drop-in переключение интеграций**: достаточно поменять базовый URL в ваших скриптах на `https://your-host/api/remap/1.2/`.

---

## ☸️ Развёртывание в продакшене

BormoSklad поставляется с готовыми манифестами для промышленной эксплуатации:

- **Docker и Docker Compose**: многоступенчатый `Dockerfile` (Python + нативное колесо Rust Maturin + собранный бандл React 19) и `docker-compose.yml`.
- **Kubernetes Helm Chart**: [`deploy/helm/bormosklad/`](deploy/helm/bormosklad/) с деплоями API и воркеров Procrastinate, `Job` миграций без дедлоков, HPA, PDB, Ingress и `ServiceMonitor` для Prometheus.
- **Готовность к PgBouncer**: `DB_PREPARE_THRESHOLD` по умолчанию равен `None` (исключены конфликты prepared statements при transaction pooling), а каждый запрос изолируется через `SET LOCAL app.tenant_id`.
- **Наблюдаемость**: структурированные JSON-логи (`structlog`) с маскированием секретов, трассировка `X-Request-Id` и мультипроцессный экспорт метрик Prometheus `/metrics` (`PROMETHEUS_MULTIPROC_DIR`).

<details>
<summary><b>☸️ Пример установки через Helm и структура репозитория</b></summary>

```bash
helm upgrade --install bormosklad ./deploy/helm/bormosklad \
  --namespace bormosklad --create-namespace \
  --set secrets.databaseUrl="postgresql://bormosklad_app:...@pgbouncer:6432/bormosklad" \
  --set secrets.secretKey="$(openssl rand -hex 32)" \
  --wait
```

```text
BormoSklad/
├── backend/bormosklad/     # Модульный монолит Python 3.13/3.14 (core, 11 доменов, api, workers, cli)
├── crates/bormosklad-core/ # Нативное ядро Rust PyO3/Maturin (FIFO/AVCO, filter AST, Typst PDF, ZPL)
├── frontend/               # Веб-ERP на React 19 + Tailwind CSS 4 + TanStack Router & Query
├── apps/pos/               # Офлайн-касса для ПК (Tauri v2 + SQLite WAL + React)
├── migrations/             # 18 SQL-миграций PostgreSQL 18+ с FORCE RLS (проверены Squawk)
├── deploy/helm/            # Продакшен-чарт Kubernetes Helm
└── docs/                   # ADR, бенчмарки, гайд установки, скриншоты и инфографика
```

</details>

---

## ❓ Частые вопросы (FAQ)

<details>
<summary><b>Нужны ли Redis, RabbitMQ или Kafka для работы BormoSklad?</b></summary>

**Нет.** BormoSklad использует **PostgreSQL 18+** для всего — транзакционного учёта, мультитенантности `FORCE RLS`, лимитов API, одноразовых SSE-тикетов, событий `LISTEN/NOTIFY` и очереди фоновых задач **Procrastinate**. Одна база данных для бэкапов, мониторинга и масштабирования.

</details>

<details>
<summary><b>BormoSklad действительно бесплатен и открыт? Есть ли платная «Enterprise»-версия?</b></summary>

**Да — 100% Open Source без закрытых директорий `ee/` и платных ограничений.** Ядро, веб-интерфейс и офлайн-касса распространяются под лицензией **AGPL-3.0**, а SDK и спецификации MCP — под **Apache-2.0 / MIT**. Неограниченное число пользователей, складов, полные RBAC/ABAC и Helm-чарты доступны сразу.

</details>

<details>
<summary><b>Можно ли связать BormoSklad с BormoStats для Wildberries, Ozon и Яндекс Маркета?</b></summary>

**Да!** Встроенный протокол **BormoBridge v1** связывает BormoSklad и BormoStats в 1 клик (подписанный pairing-код + защита от HMAC-replay), автоматически обмениваясь себестоимостью FIFO/AVCO, зеркальными FBO-складами, отчётами реализации, расходами OPEX, черновиками пополнения и карточками PIM.

</details>

<details>
<summary><b>Что произойдёт, если на розничной точке пропадёт интернет?</b></summary>

Нативная касса **`apps/pos/`** (Tauri v2 + SQLite WAL) продолжит сканировать штрихкоды, проверять маркировку «Честный ЗНАК» через Локальный модуль (автоматический фолбэк за 1,5 с), печатать чеки на сетевой принтер ESC/POS и безопасно синхронизирует очередь продаж сразу после восстановления связи.

</details>

---

## 🤝 Участие, безопасность и сообщество

Мы рады любым улучшениям, отчётам об ошибках, идеям и помощи с документацией!

- **Руководство контрибьютора:** [`CONTRIBUTING.md`](CONTRIBUTING.md)
- **Кодекс поведения:** [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)
- **Политика безопасности:** [`SECURITY.md`](SECURITY.md) *(сообщайте об уязвимостях приватно через GitHub Security Advisories — никогда не публикуйте пароли и токены в открытых Issue)*
- **Журнал изменений:** [`CHANGELOG.ru.md`](CHANGELOG.ru.md) · [`CHANGELOG.md`](CHANGELOG.md)
- **Архитектура и ADR:** [`docs/adr/`](docs/adr/) · [`AGENTS.md`](AGENTS.md)

---

## ❤️ Поддержать проект

BormoSklad разрабатывается как свободный независимый open-source проект **без подписок за каждого сотрудника и без привязки к облакам**. Если BormoSklad экономит вашему бизнесу бюджет или часы инженерной работы, вы можете поддержать дальнейшее развитие — каждая чашка кофе помогает делать проект ещё быстрее, надёжнее и доступнее!

<div align="center">

[![Поддержать BormoSklad на DonationAlerts](docs/images/donate_banner_ru.png)](https://www.donationalerts.com/r/bormotoon)

⭐ **Поставьте звёздочку репозиторию на GitHub** · [☕ Угостить автора кофе на DonationAlerts](https://www.donationalerts.com/r/bormotoon)

</div>

---

## 📄 Лицензия

- **Ядро бэкенда, Rust-движок, Веб-интерфейс и Офлайн-касса:** [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)
- **SDK и спецификации MCP:** Apache-2.0 / MIT

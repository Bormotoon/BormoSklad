<div align="center">

<img src="docs/images/logo.png" alt="Логотип BormoSklad" width="136" height="136">

# BormoSklad

**Открытая self-hosted товароучётная, складская, розничная и производственная ERP-платформа нового поколения с протокольной совместимостью с «МойСклад».**<br>
Склад, торговля, себестоимость FIFO/AVCO/FEFO, финансы, маркировка «Честный ЗНАК», офлайн-касса и лёгкое производство — на вашем сервере, под вашим полным контролем и без облачного vendor lock-in.

[![CI](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoSklad/actions/workflows/ci.yml)
[![Релиз](https://img.shields.io/github/v/release/Bormotoon/BormoSklad?label=%D1%80%D0%B5%D0%BB%D0%B8%D0%B7&color=0E7490)](https://github.com/Bormotoon/BormoSklad/releases/latest)
[![Лицензия: AGPL-3.0](https://img.shields.io/badge/%D0%BB%D0%B8%D1%86%D0%B5%D0%BD%D0%B7%D0%B8%D1%8F-AGPL--3.0-059669.svg)](LICENSE)
[![SDK и MCP: Apache-2.0 / MIT](https://img.shields.io/badge/SDK_%D0%B8_MCP-Apache--2.0_%2F_MIT-0284C7.svg)](LICENSE)
[![Последний коммит](https://img.shields.io/github/last-commit/Bormotoon/BormoSklad?label=%D0%BF%D0%BE%D1%81%D0%BB%D0%B5%D0%B4%D0%BD%D0%B8%D0%B9%20%D0%BA%D0%BE%D0%BC%D0%BC%D0%B8%D1%82&color=6D28D9)](https://github.com/Bormotoon/BormoSklad/commits/main)
<br>
[![Python 3.13/3.14](https://img.shields.io/badge/Python-3.13%20%7C%203.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Rust 2024 + PyO3](https://img.shields.io/badge/Rust_2024-PyO3_%2B_Maturin-EA580C?logo=rust&logoColor=white)](crates/bormosklad-core/Cargo.toml)
[![FastAPI + Granian](https://img.shields.io/badge/FastAPI-Granian_ASGI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL 18+](https://img.shields.io/badge/PostgreSQL-18%2B_FORCE_RLS-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![React 19](https://img.shields.io/badge/React-19_%2B_Tailwind_4-149ECA?logo=react&logoColor=white)](https://react.dev/)
[![Tauri v2 POS](https://img.shields.io/badge/POS-Tauri_v2_%2B_SQLite_WAL-F59E0B?logo=tauri&logoColor=white)](apps/pos/README.md)
[![Docker & Helm](https://img.shields.io/badge/Deploy-Docker_%26_Helm-2496ED?logo=docker&logoColor=white)](docker-compose.yml)
<br>
[![Поддержать проект](https://img.shields.io/badge/%E2%9D%A4-%D0%9F%D0%BE%D0%B4%D0%B4%D0%B5%D1%80%D0%B6%D0%B0%D1%82%D1%8C%20%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82-E53935)](https://www.donationalerts.com/r/bormotoon)
[![BormoStats Bridge](https://img.shields.io/badge/BormoFactory-BormoStats_Bridge_v1-0E7490)](https://github.com/Bormotoon/BormoStats)
[![PR приветствуются](https://img.shields.io/badge/PR-%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82%D1%81%D1%82%D0%B2%D1%83%D1%8E%D1%82%D1%81%D1%8F-brightgreen.svg)](CONTRIBUTING.md)

**Русский** · [English](README.en.md)

[Зачем BormoSklad](#-зачем-bormosklad) ·
[Возможности](#-возможности) ·
[Скриншоты](#-скриншоты) ·
[Быстрый старт](#-быстрый-старт) ·
[Архитектура](#-архитектура) ·
[Производительность](#-производительность-и-бенчмарки) ·
[API и протоколы](#-api-и-протоколы) ·
[Настройка](#-настройка) ·
[Безопасность](#-безопасность) ·
[Документация](#-документация) ·
[Поддержать](#-поддержать-проект)

</div>

<br>

<p align="center">
  <img src="docs/screenshots/catalog.png" alt="Веб-интерфейс BormoSklad: полиморфный каталог номенклатуры, закупочные цены, остаток, резерв и доступное количество по складам" width="100%">
</p>

> [!NOTE]
> На всех скриншотах показана **вымышленная демо-компания «ООО «СеверТрейд»»**: экраны сняты с реальной production-сборки фронтенда и POS-клиента поверх мокированного API скриптом [`scripts/generate_readme_screenshots.py`](scripts/generate_readme_screenshots.py). Реальные коммерческие данные здесь не используются.

---

## 💡 Зачем BormoSklad

Малому и среднему торговому и производственному бизнесу приходится выбирать между двумя крайностями:
- **Облачные SaaS-системы** («МойСклад» и аналоги) удобны на старте, но хранят ваши закупочные цены, контрагентов и себестоимость на чужих серверах, ограничивают скорость API жёсткими квотами и диктуют тарифную политику.
- **Тяжёлые монолитные ERP** требуют дорогого внедрения, сложной инфраструктуры и не умеют работать с существующей экосистемой скриптов и интеграций под «МойСклад».

**BormoSklad** закрывает этот разрыв. Это **полностью открытая self-hosted ERP-платформа** (без закрытых директорий `ee/` и платных замков на RBAC, аудит или FIFO), построенная по принципу:

> **«Python владеет оркестрацией и бизнес-доменом · Rust владеет горячим вычислительным и системным контуром · PostgreSQL 18+ владеет транзакционной истиной».**

Вы получаете строгий неизменяемый складской регистр без чисел с плавающей точкой, субсекундный пересчёт FIFO задним числом в Rust (`19,7 мс` на 20 000 движений), протокольную совместимость с **МойСклад JSON API 1.2 (`/api/remap/1.2/`)**, офлайн-кассу на **Tauri v2**, встроенный **MCP-сервер** для ИИ-агентов и нативную интеграцию в 1 клик с аналитической платформой **[BormoStats](https://github.com/Bormotoon/BormoStats)**.

---

## ✨ Возможности

<table>
<tr>
<td width="50%" valign="top">

### 📦 Склад, каталог и строгая себестоимость

- **Полиморфная номенклатура**: товары (`product`), модификации (`variant`), комплекты (`bundle` до 50 компонентов с блокировкой состава после первой операции), услуги (`service`) и серии/партии (`consignment`)
- **Три независимых контура учёта**:
  1. Обязательства (`reserve_qty`, `intransit_qty`, формула `available = stock + intransit - reserve`)
  2. Неизменяемый физический регистр (`stock_ledger`, `fifo_cost_layers`) — никаких разрушающих `UPDATE`
  3. Материализованные остатки и витрина синхронизации (`stock_balances`, `stock_sync_state`)
- **Детерминированный расчёт себестоимости в Rust**: **FIFO**, **AVCO** и **FEFO** (списание по сроку годности `expiry_date ASC`), возвраты с восстановлением себестоимости, распределение накладных расходов и ежемесячные снимки (`monthly_cost_checkpoints`) для мгновенного пересчёта задним числом
- **WMS и адресное хранение**: зоны и ячейки (`A-01-01`), серийные номера, партионный учёт, инвентаризация по ячейкам (ТСД), **Wave Picking** (волновая сборка) и **автозаказ Min-Max** с автогенерацией черновиков закупок/перемещений/производства
- **21 тип документов**: приёмка, отгрузка, заказы покупателя/поставщику, возвраты, перемещение, оприходование, списание, инвентаризация, производство, розничные чеки, счета, счета-фактуры, отчёты комиссионера, внутренний заказ, прайс-лист — с проведением/распроведением, вставкой табличной части из Excel (`Ctrl+V`), связями документов и корзиной (`/trash` + `/restore`)

</td>
<td width="50%" valign="top">

### 🏭 Производство (MRP), финансы и отчёты

- **Лёгкое производство (Light MRP)**: техкарты (`processingplan`), этапы (`processingstage`), производственные задания (`productiontask`) и акты производства (`processing`) с поддержкой распределения себестоимости (совместимого с МойСклад и весового) и накладных расходов
- **Финансы и взаиморасчёты**: входящие и исходящие платежи (`paymentin`, `paymentout`), ПКО/РКО (`cashin`, `cashout`), статьи ДДС, взаиморасчёты с контрагентами, комиссионная торговля, отчёты **ОПиУ (P&L)** и **ДДС (Cashflow)**
- **Банк-клиент 1С (`1CClientBankExchange v1.02 / v1.03`)**: импорт выписок (`kl_to_1c.txt`) с дедупликацией и автосозданием контрагентов + экспорт платёжных поручений
- **Мультивалютность и скидки**: справочник валют с автоматической синхронизацией курсов **ЦБ РФ**, персональные, накопительные и бонусные программы скидок
- **Аналитика и отчёты**: остатки с средневзвешенным старением (aging), обороты, прибыльность (возвраты относятся к автору исходной продажи), **ABC/XYZ-анализ** с прогнозом дней до обнуления (`days_until_stockout`) и OLAP-витрины (DuckDB / Polars / опционально ClickHouse)
- **Печать документов и этикеток**:
  - **Typst PDF** в Rust за ~240 мс: **УПД**, **ТОРГ-12**, **Счёт**, **Акт**, **Лист сборки**
  - **Термоэтикетки ZPL II (Zebra) и TSPL (TSC / Godex)**: визуальный редактор в миллиметрах (203 / 300 DPI), **GS1 DataMatrix** (FNC1), **GS1-128**, **EAN-13**, ценники + Print Agent
  - Опциональный профиль **Gotenberg** для пользовательских шаблонов `.xlsx` / `.docx`

</td>
</tr>
<tr>
<td valign="top">

### 🛒 Офлайн-розница (POS), ЭДО и маркировка

- **Офлайн-касса и ТСД (`apps/pos/`)**: нативное десктоп-приложение на **Tauri v2 + SQLite WAL + React** (< 15 МБ), локальный кэш каталога и штрихкодов, гарантированная очередь чеков с идемпотентным `syncId`, карты лояльности (`VIP` / накопительные), оплата картой, наличными и **СБП**
- **Маркировка «Честный ЗНАК» (ГИС МТ)**: разрешительный режим проверки кодов DataMatrix с таймаутом `1,5 с` и автоматическим отказоустойчивым переходом на **Локальный модуль ЧЗ**
- **Фискализация**: **POS API 1.0 (`/api/posap/1.0/`)**, генерация команд локальных ККТ (ESC/POS) и облачная фискализация по **Fiscal API 1.0** с RSA-подписью (`X-Lognex-Fiscal-Signature`)
- **Формализованный ЭДО (УПД 5.03 XML)**: генерация и импорт `ON_NSCHFDOPPR` (УПД 5.03) с поддержкой кодов маркировки **КИЗ** и объёмно-сортового учёта (**ОСУ**)

</td>
<td valign="top">

### 🔌 Интеграции, экосистема и ИИ (MCP)

- **Мост BormoBridge v1 ↔ [BormoStats](https://github.com/Bormotoon/BormoStats)** (в 1 клик): автоматическая двусторонняя синхронизация себестоимости FIFO/AVCO, зеркальных FBO-складов WB/Ozon/ЯМ, отчётов реализации, операционных расходов (OPEX) в P&L, черновиков пополнения и PIM-каталога
- **Маркетплейсы (Wildberries, Ozon, Яндекс Маркет)**: таблица состояния синхронизации остатков (`stock_sync_state`), воркеры сверки, **FBS 2.0** (поставки, привязка SGTIN, печать ZPL-стикеров)
- **Совместимость с «МойСклад»**: фасад **Remap 1.2 (`/api/remap/1.2/`)** + утилита миграции **`bormosklad-migrate`** для переноса каталога, остатков и открытых заказов из облачного МойСклад
- **1С CommerceML 2.0, Вебхуки и Vendor API 1.0**: экспорт/импорт `import.xml`/`offers.xml`, транзакционные вебхуки (`webhook`, `webhookstock`) с **DLQ** и ручным replay, **Vendor API 1.0** (JWT + защита от JTI-повторов + JS Widget SDK)
- **Встроенный MCP-сервер (`/mcp`)**: подключение ИИ-агентов (Claude, Cursor, Antigravity и др.) — структурно **read-only по умолчанию**, создание черновиков с подтверждением человека и строгое соблюдение права `can_view_cost`

</td>
</tr>
</table>

### Принципы и границы проекта

- ✅ **100% Open Source без «enterprise paywall»**: RBAC/ABAC, `FORCE RLS`, аудит, FIFO/AVCO/FEFO, Remap 1.2, MCP, POS и Helm-чарт открыты в едином ядре (никаких закрытых `ee/` веток).
- ✅ **Нулевая зависимость от внешних облаков**: все данные, ключи, шрифты, рендер PDF и расчёты выполняются на вашей инфраструктуре.
- ✅ **Простая эксплуатация без лишних демонов**: на старте не требуются Redis, RabbitMQ или Kafka — PostgreSQL 18+ обслуживает и транзакции, и фоновую очередь задач (**Procrastinate**).

---

## 📸 Скриншоты

<table>
<tr>
<td width="50%"><img src="docs/screenshots/docs.png" alt="Экран «Документы»: конструктор документов из 21 типа, вставка из Excel, проведение/распроведение, печать PDF (Typst) и экспорт УПД 5.03 XML"><br><sub><b>Документооборот</b> — 21 тип документов, табличная часть с вставкой из Excel (`Ctrl+V`), проведение/распроведение, мгновенный PDF (Typst: УПД, ТОРГ-12, Счёт, Акт, Лист сборки) и выгрузка УПД 5.03 XML</sub></td>
<td width="50%"><img src="docs/screenshots/labels.png" alt="Редактор термоэтикеток ZPL II / TSPL с миллиметровым превью и генерацией GS1 DataMatrix"><br><sub><b>Редактор термоэтикеток (ZPL II / TSPL)</b> — визуальное превью в мм (203/300 DPI), GS1 DataMatrix (Честный ЗНАК), GS1-128, EAN-13, ценники и готовые команды принтера из Rust-ядра</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/integrations.png" alt="Раздел «Интеграции»: активный мост BormoBridge v1 с BormoStats, вебхуки, DLQ, CommerceML, импорт УПД 5.03 XML и FBS-поставки"><br><sub><b>Интеграции и BormoStats Bridge</b> — подключение аналитики BormoStats в 1 клик (FIFO COGS, FBO-зеркало, OPEX), вебхуки с DLQ, CommerceML 2.0, импорт УПД 5.03 и FBS-поставки с SGTIN/ZPL</sub></td>
<td><img src="docs/screenshots/finance.png" alt="Раздел «Финансы»: ОПиУ (P&L), ДДС (Cashflow), статьи движения денег, платежи и 1CClientBankExchange"><br><sub><b>Финансы и банк-клиент</b> — ОПиУ (P&amp;L), ДДС (Cashflow), статьи движения средств, проведение платежей и обмен банковскими выписками `1CClientBankExchange v1.02/1.03`</sub></td>
</tr>
</table>

<details>
<summary><b>Ещё скриншоты</b> — Справочники и ABC/XYZ, Производство (MRP), Розница, Доступ (RBAC/Аудит), Офлайн-касса POS</summary>
<br>
<table>
<tr>
<td width="50%"><img src="docs/screenshots/refs.png" alt="Справочники: организации, склады с адресными ячейками, контрагенты, курсы валют ЦБ РФ, скидки, Min-Max автозаказ и ABC/XYZ-анализ"><br><sub><b>Справочники, Min-Max и ABC/XYZ</b> — организации, склады и адресные ячейки, валюты ЦБ РФ, скидки, автозаказ Min-Max и ABC/XYZ с прогнозом дней до обнуления</sub></td>
<td width="50%"><img src="docs/screenshots/mrp.png" alt="Лёгкое производство (MRP): техкарты (BOM) и производственные задания"><br><sub><b>Лёгкое производство (MRP)</b> — техкарты (BOM) с выходом и накладными расходами, планирование и выполнение производственных заданий</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/retail.png" alt="Розница: точки продаж и управление кассовыми сменами"><br><sub><b>Розница и кассовые смены</b> — управление точками продаж, привязка к складам и юрлицам, открытие/закрытие смен</sub></td>
<td><img src="docs/screenshots/iam.png" alt="Управление доступом: роли RBAC с флагом себестоимости, сотрудники, дата запрета редактирования и журнал аудита"><br><sub><b>Доступ, RBAC и аудит</b> — роли с контролем видимости себестоимости (`can_view_cost`), сотрудники, даты запрета редактирования и журнал аудита</sub></td>
</tr>
<tr>
<td colspan="2" align="center"><img src="docs/screenshots/pos.png" alt="Офлайн-касса BormoSklad POS на Tauri v2 + SQLite WAL" width="76%"><br><sub><b>Офлайн-касса BormoSklad POS (`apps/pos/`)</b> — нативный Tauri v2 + SQLite WAL клиент: сканирование штрихкодов и DataMatrix «Честный ЗНАК», карты лояльности, оплата картой / наличными / СБП и фоновая синхронизация по POS API 1.0</sub></td>
</tr>
</table>
</details>

---

## 🚀 Быстрый старт

### Вариант 1: Docker Compose (рекомендуется для запуска)

**Понадобятся:** Docker и Docker Compose v2.

```bash
git clone https://github.com/Bormotoon/BormoSklad.git
cd BormoSklad
cp .env.example .env
```

Задайте надёжные секреты в `.env` (обязательны в `docker-compose.yml`, а в `production` приложение принудительно проверяет длину ≥ 32 символов и запрещает dev-значения):

```bash
# Пример генерации криптостойких секретов в Linux/macOS:
cat <<EOF >> .env
POSTGRES_PASSWORD=$(openssl rand -hex 24)
BORMOSKLAD_APP_PASSWORD=$(openssl rand -hex 24)
BORMOSKLAD_SECRET_KEY=$(openssl rand -hex 32)
BORMOSKLAD_ADMIN_API_KEY=$(openssl rand -hex 32)
VENDOR_JWT_SECRET=$(openssl rand -hex 32)
EOF
```

Запустите стек (PostgreSQL 18 + автомиграции + Granian API + Procrastinate Worker):

```bash
docker compose up -d --build
```

Если нужны печатные формы из пользовательских `.xlsx` / `.docx` шаблонов (Gotenberg):

```bash
docker compose --profile office-print up -d --build
```

| Сервис | Адрес | Описание |
|---|---|---|
| ⚡ API & OpenAPI Swagger | <http://127.0.0.1:8000/api/v2/docs> | Интерактивная документация REST API v2 (OpenAPI 3.1) |
| 🔄 МойСклад Remap 1.2 | `http://127.0.0.1:8000/api/remap/1.2/` | Совместимый фасад для SDK и интеграций МойСклад |
| ❤️ Проверка готовности | `curl http://127.0.0.1:8000/health/ready` | Liveness (`/health/live`) и Readiness с проверкой БД |
| 📊 Метрики Prometheus | `http://127.0.0.1:8000/metrics` | Глубина очереди Procrastinate, лаг синхронизации, HTTP 429 |
| 🤖 MCP-сервер | `POST http://127.0.0.1:8000/mcp` | JSON-RPC интерфейс для ИИ-агентов |

> [!TIP]
> **Миграция из облачного «МойСклад»:** используйте встроенную CLI-утилиту `bormosklad-migrate`, которая переносит справочники, номенклатуру, остатки и открытые заказы через Remap 1.2 API.

### Вариант 2: Kubernetes (Helm Chart)

В репозитории поставляется готовый Helm-чарт (`deploy/helm/bormosklad/`), проходящий `helm lint` и `helm template` в CI:

```bash
helm upgrade --install bormosklad deploy/helm/bormosklad \
  --namespace bormosklad --create-namespace
```

<details>
<summary><b>Вариант 3: Локальная разработка на хосте (Python + Rust + Node.js)</b></summary>

Понадобятся **Python 3.13/3.14**, [`uv`](https://docs.astral.sh/uv/), **Rust toolchain (edition 2024)**, **Node.js 22+** и **Docker** (для PostgreSQL 18).

```bash
cp .env.example .env

# 1. Установить Python-зависимости и скомпилировать Rust-расширение bormosklad-core
make setup

# 2. Поднять локальный PostgreSQL 18 с bootstrap-ролью bormosklad_app
make db-up
make migrate-up

# 3. Запустить API (Granian) и фоновый воркер (Procrastinate) в разных терминалах
make run-api
make run-worker

# 4. (Опционально) Запустить веб-интерфейс в dev-режиме
cd frontend && npm ci && npm run dev
```

</details>

<details>
<summary><b>Полезные команды Makefile</b></summary>

| Команда | Назначение |
|---|---|
| `make setup` | `uv sync --group dev` + сборка Rust-расширения `bormosklad-core` через Maturin |
| `make rust-dev` | Быстрая пересборка нативного модуля `bormosklad-core` в активный `.venv` |
| `make db-up` / `make db-down` | Запуск / остановка контейнера PostgreSQL 18 для разработки и тестов |
| `make migrate-up` / `make migrate-lint` | Применение миграций (SQL + Procrastinate + `pgroll`) и линтинг (`Squawk` + RLS-проверки) |
| `make check` | Полный локальный CI-гейт: `lint` + `typecheck` + `arch-check` + `migrate-lint` + `test-rust` + `test-python` |
| `make test-all` | Все тесты Rust (`proptest`) + все тесты Python (unit, Hypothesis, PG18 RLS integration, contract) |
| `make bench` | Запуск SLA-бенчмарков (`scripts/bench_sla.py`) |
| `make run-api` / `make run-worker` | Запуск Granian ASGI-сервера и Procrastinate-воркера |

Полный список команд — `make help`.

</details>

---

## 🧩 Архитектура

```mermaid
flowchart LR
    subgraph Clients["Клиенты и интеграции"]
        UI["Веб-интерфейс<br/>React 19 + TanStack Table"]
        POS["Офлайн-касса / ТСД<br/>Tauri v2 + SQLite WAL"]
        SDK["SDK «МойСклад»<br/>Remap 1.2 / Vendor 1.0"]
        AI["ИИ-агенты<br/>MCP Server"]
    end

    UI & POS & SDK & AI --> API["BormoSklad API<br/>Granian ASGI + FastAPI + orjson<br/>/api/v2 · /api/remap/1.2 · /api/posap/1.0 · /mcp"]

    API --> Rust["bormosklad-core (Rust PyO3 · GIL-free)<br/>FIFO/AVCO/FEFO · Remap AST · Typst PDF · ZPL/TSPL"]
    API <--> PG[("PostgreSQL 18+<br/>FORCE RLS · UUIDv7 · stock_ledger<br/>stock_balances · Procrastinate Outbox")]

    PG <--> Worker["Procrastinate Worker<br/>пересчёт FIFO · вебхуки · маркетплейсы"]
    Worker --> Rust

    Worker <--> Bridge["BormoStats Bridge v1<br/>COGS · FBO · OPEX · PIM"]
    Worker <--> Ext["Внешние контуры<br/>WB · Ozon · ЯМ · ГИС МТ · ЦБ РФ · Gotenberg"]
```

### Технологический стек

| Слой | Технологии | Назначение |
|---|---|---|
| **Оркестрация и API** | Python 3.13/3.14, FastAPI, Granian, Pydantic v2, `orjson` | Бизнес-логика, 11 изолированных доменов, REST v2, Remap 1.2, POS 1.0, Vendor 1.0, MCP, SSE |
| **Вычислительное ядро** | Rust (edition 2024), `PyO3`, `Maturin`, `Typst 0.15` | Батч-пересчёт FIFO/AVCO/FEFO, парсер Remap AST, PDF (УПД/ТОРГ-12), этикетки ZPL/TSPL |
| **Хранилище и очередь** | PostgreSQL 18+, `psycopg 3`, SQLAlchemy Core, `Procrastinate` | `FORCE RLS`, UUIDv7, неизменяемый `stock_ledger`, транзакционный outbox, миграции `pgroll`/`Squawk` |
| **Веб-интерфейс** | React 19, TypeScript 5.7, Vite 6, Tailwind CSS 4, TanStack Table/Virtual | 9 ERP-модулей, виртуализированные гриды, вставка из Excel, редактор ZPL/TSPL, панель BormoBridge |
| **Офлайн-розница** | Tauri v2, Rust, SQLite WAL, React | Локальная реплика каталога, очередь чеков, Честный ЗНАК, ESC/POS, лояльность |

### 10 нерушимых инженерных инвариантов

1. **Zero-Float Arithmetic:** полный запрет `float` / `f64` для денег и количеств (`BIGINT` в `1/10 000` единицы валюты, `NUMERIC(18,6)` для количеств; в Rust включены `#![deny(clippy::float_arithmetic)]` и `#![forbid(unsafe_code)]`).
2. **Append-Only регистр:** проведённые строки `stock_ledger` никогда не перезаписываются — перепроведение помечает старую ревизию `is_active = FALSE` и вставляет новую (`doc_revision + 1`).
3. **Детерминированный порядок блокировок:** перед изменением остатков все пары `(warehouse_id, assortment_id)` сортируются лексикографически и блокируются одним `SELECT ... FOR UPDATE`, что математически исключает deadlock.
4. **Обязательный `FORCE RLS` + `SET LOCAL`:** каждая тенантная таблица защищена политиками RLS для роли без прав суперпользователя (`bormosklad_app`); контекст задаётся строго через `set_config(..., true)` (безопасно для PgBouncer transaction pooling).
5. **Никакого ORM на горячих путях:** только `psycopg 3` + SQLAlchemy **Core** — без скрытых N+1 и lazy loading.
6. **Batch-First, GIL-Free Rust FFI:** в Rust передаются целые батчи (весь срез SKU или документ), вычисления всегда освобождают GIL (`py.allow_threads`), а `.pyi`-стабы строго синхронизированы.
7. **Границы модульного монолита:** 11 доменов в `backend/bormosklad/modules/` не могут импортировать внутренности друг друга — проверяется в CI через `import-linter`.
8. **Транзакционный Outbox (Procrastinate):** фоновые задачи (`costing.repost_sku`, вебхуки, синк) ставятся на том же соединении `conn` внутри `tenant_tx` — откат транзакции атомарно отменяет задачу.
9. **Точность протокола Remap 1.2:** семантика `PUT` через `model_fields_set` (пропущенное поле не трогается, явный `null` очищает), сквозное маскирование `buyPrice` / `cost` / маржи при `can_view_cost = False`, идемпотентность по `syncId`.
10. **Строгая типизация и Property-Based Testing:** `basedpyright --strict` (0 ошибок), а инварианты себестоимости, накладных расходов и баланса проверяются через `proptest` (Rust) и `Hypothesis` (Python).

<details>
<summary><b>Структура репозитория и 11 ограниченных контекстов (Bounded Contexts)</b></summary>

```text
BormoSklad/
├── backend/bormosklad/
│   ├── core/            # psycopg 3 + tenant_tx, MinorMoney, UUIDv7, криптография, outbox, метрики
│   ├── modules/         # 11 изолированных доменов (проверяется import-linter):
│   │   ├── iam/         # тенанты, сотрудники, RBAC/ABAC, токены, даты запрета, аудит
│   │   ├── catalog/     # номенклатура, цены, валюты (ЦБ РФ), скидки, штрихкоды, EAV-атрибуты
│   │   ├── docs/        # 21 тип документов, статусы, связи, сценарии, корзина
│   │   ├── inventory/   # stock_ledger, stock_balances, партии, ячейки, Min-Max, Wave Picking
│   │   ├── costing/     # оркестрация FIFO/AVCO/FEFO, ежемесячные снимки, вызов bormosklad_core
│   │   ├── finance/     # платежи, касса, взаиморасчёты, ОПиУ, ДДС, 1CClientBankExchange
│   │   ├── mrp/         # техкарты (BOM), этапы, производственные задания, выпуск
│   │   ├── retail/      # точки продаж, смены, чеки, Fiscal API 1.0, Честный ЗНАК
│   │   ├── reporting/   # остатки (aging), обороты, прибыльность, ABC/XYZ, OLAP
│   │   ├── printing/    # Typst PDF, ZPL/TSPL, Print Agent, опционально Gotenberg
│   │   └── integrations/# BormoStats Bridge, маркетплейсы (WB/Ozon/ЯМ), ЭДО УПД 5.03,
│   │                    # CommerceML 2.0, вебхуки/DLQ, Vendor API 1.0, MCP-сервер
│   ├── services/        # межмодульные оркестраторы (posting.py, bridge_sync.py)
│   ├── api/             # FastAPI: v2/, remap12/, pos10/, vendor10.py, mcp_router.py
│   ├── workers/         # Procrastinate-приложение и фоновые задачи
│   └── cli/             # bormosklad-migrate (перенос из облачного МойСклад)
├── crates/bormosklad-core/  # Rust PyO3/Maturin крейт (costing, remap_filter, printing) + .pyi + proptest
├── frontend/            # React 19 + TypeScript + Tailwind 4 + TanStack Table/Virtual
├── apps/pos/            # Офлайн-касса Tauri v2 + SQLite WAL + React UI
├── migrations/          # 14 SQL-миграций с FORCE RLS + pgroll + Squawk-конфиг
├── deploy/helm/         # Kubernetes Helm Chart
├── scripts/             # bench_sla.py, generate_readme_screenshots.py
└── docs/                # Мастер-спецификация, ADR (0001–0004), бенчмарки, дорожная карта
```

</details>

---

## 🔄 Синхронизация с BormoStats и маркетплейсами (BormoBridge)

**BormoSklad** работает в связке с **BormoStats** (аналитика и репрайсер) через защищённый двусторонний протокол **BormoBridge** (подключение в 1 клик в разделе **Интеграции**):

- **BormoSklad → BormoStats (событийно + сверка каждые 30 мин):**
  - **Себестоимость FIFO/AVCO, цена замещения и остатки ERP** — отправляются фоновыми задачами Procrastinate сразу при проведении складских документов (батчами по 1000 позиций вне транзакций PostgreSQL, с ретраями и защитой от потери батчей).
  - **Операционные расходы (OPEX)** — проведённые `paymentout`/`cashout` и банковские выписки синхронизируются в P&L BormoStats (включая tombstones при отмене проведения и инкрементальный фильтр `updated_since`).
- **BormoStats → BormoSklad:**
  - **Зеркало складов FBO (`is_fbo_mirror=True`)** — остатки на складах Wildberries, Ozon и Яндекс Маркета обновляются каждые 30 минут с автоматическим обнулением распроданных позиций.
  - **Отчёты реализации** — идемпотентно импортируются в `commissionreportin` с корректной ценой единицы (`gross / qty_sold`), учётом возвратов, комиссий и логистики.
  - **Каталог PIM** — карточки и штрихкоды маркетплейсов подтягиваются в BormoSklad для автосвязки SKU и обогащения весогабаритов.
  - **Черновики пополнения и единый FBS-пуш** — BormoStats создаёт в BormoSklad черновики `purchaseorder` / `move` / `productiontask` и делегирует пакетную отправку FBS-остатков на маркетплейсы через `/api/v2/integrations/bridge/fbs-stock-delegate-batch` и `stock_sync_state`.
- **Надёжность и безопасность:** `HMAC-SHA256` с защитой от повтора через `vendor_jti_nonces`, криптографическая проверка кросс-системных pairing-кодов, SSRF-валидация с DNS-резолвингом, двусторонняя синхронизация `options` / `disconnect` и живая диагностика через `POST /api/v2/integrations/bridge/ping`.

---

## ⚡ Производительность и бенчмарки

Все замеры воспроизводятся локально командой `make bench` ([`scripts/bench_sla.py`](scripts/bench_sla.py), отчёт — [`docs/architecture/BENCHMARKS.md`](docs/architecture/BENCHMARKS.md)):

| Тест производительности | Фактический результат | Целевой SLA | Статус |
|---|---:|---:|:---:|
| Rust `replay_fifo_batch` (пересчёт **20 000** движений SKU) | **19.74 мс** | `< 50 мс` | ✅ PASS |
| PostgreSQL 18 `entity_attribute_index` (`EXPLAIN ANALYZE`, `jit=off`) | **0.806 мс** | `< 5 мс` | ✅ PASS |
| 20 конкурентных проведений документов (детерминированные блокировки) | **0 deadlock** (`100%` сходимость баланса) | `0 deadlock` | ✅ PASS |
| Встроенный рендер PDF через Rust Typst (`render_document_pdf("upd")`) | **244.24 мс** (36 КБ) | `< 500 мс` | ✅ PASS |

---

## 📡 API и протоколы

BormoSklad предоставляет **5 специализированных интерфейсов** на одном ASGI-сервере (более **165 эндпоинтов**):

| Префикс | Протокол | Назначение |
|---|---|---|
| `/api/v2/` | Нативный REST + OpenAPI 3.1 | Курсорная пагинация (`after_id`), `Idempotency-Key`, UTC ISO-8601, SSE-поток (`/api/v2/events/stream`) |
| `/api/remap/1.2/` | **МойСклад JSON API 1.2** | Совместимый фасад: `/security/token`, `meta`-граф, `filter=` (Rust AST), `expand` (DataLoader ≤ 3 ур.), bulk до 1000, `syncId`, заголовки `X-RateLimit-*` / `X-Lognex-*` |
| `/api/posap/1.0/` | **POS API 1.0** | Синхронизация офлайн-касс (смены, чеки `retaildemand` / `retailsalesreturn`, возвраты) |
| `/api/vendor/1.0/` | **Vendor API 1.0** | Внешние приложения и виджеты (JWT с защитой от JTI-повторов, `POST /context/{contextKey}`) |
| `/mcp` | **Model Context Protocol** | Инструменты для ИИ-агентов (остатки, документы, BormoBridge COGS, черновики с подтверждением) |

```bash
# 1. Получить Bearer-токен (API v2)
TOKEN=$(curl -s -X POST http://localhost:8000/api/v2/iam/tokens \
  -H "Content-Type: application/json" \
  -d '{"tenant_id":"0195c7a0-1000-7000-8000-000000000001","login":"admin","password":"..."}' \
  | jq -r .access_token)

# 2. Запросить каталог через совместимый фасад МойСклад Remap 1.2 с фильтром и expand
curl -H "Authorization: Bearer $TOKEN" -H "Accept-Encoding: gzip" \
  "http://localhost:8000/api/remap/1.2/entity/product?filter=archived=false&limit=50"
```

<details>
<summary><b>Обзор ключевых разделов API v2 и Remap 1.2</b></summary>

| Домен | Эндпоинты |
|---|---|
| **IAM и аудит** | `POST /api/v2/iam/tokens`, `/iam/tenants`, `/iam/roles`, `/iam/employees`, `PUT /iam/closed-periods`, `GET /iam/audit` |
| **Каталог и цены** | `/api/v2/catalog/{assortment,warehouses,organizations,counterparties,currencies,discounts}`, `POST /catalog/currencies/sync-cbr` |
| **Склад и WMS** | `GET /api/v2/inventory/balances`, `/inventory/slots`, `/inventory/reorder-rules`, `POST /inventory/reorder-rules/evaluate` |
| **Документы и печать** | `/api/v2/documents` (21 тип), `/{id}/trash`, `/{id}/print?template=upd\|torg12\|invoice\|act\|picking_list`, `/{id}/edo/upd503` |
| **Финансы и отчёты** | `/api/v2/finance/{payments,articles,pnl,cashflow}`, `/finance/bank-exchange/{import,export}`, `GET /api/v2/reporting/abc-xyz` |
| **Производство и розница** | `/api/v2/mrp/{plans,tasks}`, `POST /mrp/tasks/{id}/execute`, `/api/v2/retail/{stores,shifts}` |
| **BormoBridge v1** | `/api/v2/integrations/bridge/{discover,status,pairing-code,connect,options,sync-now,disconnect,cogs,opex,fbo-stocks}` |
| **Интеграции и печать** | `/api/v2/integrations/{webhooks,commerceml/export,edo/upd503/import,printing/labels,marketplaces/fbs/shipments}` |
| **Remap 1.2** | `POST /api/remap/1.2/security/token`, `/entity/{entity_type}`, `/entity/{type}/{id}/{positions,export,trash,restore}`, `/report/{stock/all,stock/bystore,turnover/all,profit/{group_by},counterparty}` |

</details>

---

## 🔧 Настройка

Все параметры задаются через переменные окружения (шаблон — [`.env.example`](.env.example), валидатор — [`backend/bormosklad/core/config.py`](backend/bormosklad/core/config.py)).

<details>
<summary><b>Основные переменные окружения и безопасность</b></summary>

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `BORMOSKLAD_ENV` | Режим работы: `development` \| `staging` \| `production` | `development` |
| `DATABASE_URL` | Подключение приложения под не-суперпользователем `bormosklad_app` (с `FORCE RLS`) | `postgresql://bormosklad_app@...` |
| `DATABASE_ADMIN_URL` | Подключение суперпользователя **только** для `migrations/apply_all.py` | `postgresql://postgres@...` |
| `BORMOSKLAD_SECRET_KEY` | Секрет подписи токенов (в `production` обязан быть ≥ 32 символов) | *обязателен в prod* |
| `BORMOSKLAD_ADMIN_API_KEY` | Мастер-ключ оператора для создания тенантов и `/metrics` | *обязателен в prod* |
| `VENDOR_JWT_SECRET` | Секрет JWT для Vendor API 1.0 | *обязателен в prod* |
| `BORMOSKLAD_CREDENTIALS_KEY` | Ключ шифрования сохранённых учётных данных интеграций | — |
| `STRICT_REMAP_GZIP` | Требовать `Accept-Encoding: gzip` в Remap 1.2 (иначе `HTTP 415`) | `false` |
| `BORMOSKLAD_CORS_ORIGINS` | JSON-список разрешённых CORS-источников | `[]` |
| `MALLOC_ARENA_MAX` | Ограничение арен glibc для долгоживущих воркеров Python | `2` |

</details>

<details>
<summary><b>Маркировка «Честный ЗНАК», ККТ, Gotenberg, ClickHouse и BormoStats Bridge</b></summary>

| Переменная | Назначение |
|---|---|
| `GIS_MT_BASE_URL`, `GIS_MT_TOKEN`, `GIS_MT_API_KEY` | Интеграция с ГИС МТ «Честный ЗНАК» True API |
| `CHESTNY_ZNAK_LOCAL_MODULE_URL`, `..._USER`, `..._PASS` | Локальный модуль «Честный ЗНАК» (fallback при таймауте 1,5 с) |
| `FISCAL_API_URL`, `FISCAL_ACCOUNT_ID`, `FISCAL_RSA_PRIVATE_KEY_PEM` | Облачная фискализация Fiscal API 1.0 с RSA-подписью |
| `GOTENBERG_URL` | Сервис Gotenberg для печати `.xlsx` / `.docx` шаблонов (`--profile office-print`) |
| `CLICKHOUSE_URL`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` | Опциональная аналитика Tier 3 (100M+ строк) |
| `BORMOSTATS_PEER_URL`, `BORMO_BRIDGE_SHARED_SECRET` | Автообнаружение и подпись двустороннего моста **BormoBridge v1** |

</details>

---

## 🛡️ Безопасность

- **Многоарендная изоляция на уровне БД (`FORCE ROW LEVEL SECURITY`)**: все запросы выполняются строго внутри `tenant_tx(pool, tenant_id)` под ролью `bormosklad_app` без прав суперпользователя через транзакционный `SET LOCAL app.tenant_id` (безопасно для PgBouncer).
- **Сквозное скрытие коммерческой тайны (`can_view_cost`)**: при отключённом праве поля `buyPrice`, `cost`, закупочные цены и маржа вырезаются на **всех** уровнях — в API v2, Remap 1.2 (включая вложенный `expand`), отчётах, печатных формах PDF и ответах MCP.
- **Безопасность парсинга и памяти**: Rust-ядро собирается с `#![forbid(unsafe_code)]`; XML-импорт (УПД 5.03, CommerceML, курсы ЦБ РФ) защищён от XXE через `defusedxml`; Vendor API защищён от replay-атак через JTI; в production заблокирован запуск с дефолтными или короткими секретами.
- **Защита периметра в Docker**: PostgreSQL, API и Gotenberg по умолчанию привязаны к `127.0.0.1` для работы за reverse proxy с TLS (Caddy / Nginx); `/metrics` защищён Bearer-токеном в staging/production.

> [!IMPORTANT]
> Если вы обнаружили уязвимость, пожалуйста, **не** открывайте публичный issue — сообщите о ней приватно согласно [SECURITY.md](SECURITY.md).

---

## 🧪 Разработка и тестирование

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) на каждый push и pull request проверяет 4 независимых контура: **Rust Core**, **Web Frontend**, **Python + PostgreSQL 18 + Squawk**, и **Docker Build + Helm Lint**.

```bash
make check                 # Ruff + rustfmt + clippy (-D warnings) + basedpyright --strict +
                           # import-linter + Squawk + cargo test (proptest) + pytest -m unit
make test-integration      # Интеграционные тесты PostgreSQL 18 (FORCE RLS, concurrency, bridge)
cd frontend && npm ci && npm run lint && npm test && npm run build
```

В кодовой базе — **120+ тестов pytest** (unit, `Hypothesis` PBT, PG18 RLS integration, Remap 1.2 contract), **19 Rust-тестов** (включая `proptest` на 100 000+ кейсов) и модульные тесты фронтенда (**Vitest**).

**Как пересоздать скриншоты README** — без запущенной БД и ключей (API мокируется, внешняя сеть заблокирована):

```bash
cd frontend && npm run build && cd ..
/usr/bin/python3 scripts/generate_readme_screenshots.py   # → docs/screenshots/*.png + docs/images/donate_banner_*.png
```

---

## 📖 Документация

| Раздел | Документы |
|---|---|
| Архитектура | [Обзор архитектуры](docs/architecture/README.md) · [SLA-бенчмарки](docs/architecture/BENCHMARKS.md) · [Журнал изменений](CHANGELOG.md) |
| Архитектурные решения (ADR) | [ADR-0001 Python+Rust](docs/adr/0001-hybrid-python-rust-modular-monolith.md) · [ADR-0002 Zero-Float FIFO](docs/adr/0002-immutable-ledger-zero-float-fifo-checkpoints.md) · [ADR-0003 PG18 RLS & Procrastinate](docs/adr/0003-postgresql-rls-and-procrastinate-outbox.md) · [ADR-0004 Remap 1.2 & EAV](docs/adr/0004-remap12-compatibility-and-dual-attributes.md) |
| Разработка и БД | [Локальная настройка](docs/development/SETUP.md) · [Руководство по миграциям](migrations/README.md) · [Дорожная карта задач](docs/roadmap/TASKS.md) · [Инструкции и инварианты (AGENTS.md)](AGENTS.md) |
| Приложения и деплой | [Офлайн-касса POS](apps/pos/README.md) · [Docker Compose](docker-compose.yml) · [Helm Chart](deploy/helm/bormosklad/Chart.yaml) |
| Сообщество | [Участие в разработке](CONTRIBUTING.md) · [Политика безопасности](SECURITY.md) · [Кодекс поведения](CODE_OF_CONDUCT.md) |

---

## 🤝 Участие в разработке

Мы приветствуем pull request'ы, баг-репорты и предложения по развитию! Перед началом работы ознакомьтесь с [CONTRIBUTING.md](CONTRIBUTING.md) и инженерными инвариантами в [AGENTS.md](AGENTS.md). Перед крупными изменениями архитектуры или схемы БД откройте issue для обсуждения. Участвуя в проекте, вы соглашаетесь соблюдать [Кодекс поведения](CODE_OF_CONDUCT.md).

---

## ❤️ Поддержать проект

**BormoSklad** — полностью бесплатный проект с открытым исходным кодом, который создаётся и поддерживается в свободное время автора без закрытых платных версий. Если BormoSklad помогает автоматизировать ваш склад, торговлю или производство, поддержите дальнейшую разработку:

[![Поддержать BormoSklad](docs/images/donate_banner_ru.png)](https://www.donationalerts.com/r/bormotoon)

Звезда ⭐ на GitHub тоже очень помогает — благодаря ей больше предпринимателей и разработчиков узнают о свободной альтернативе облачным ERP.

---

## 📜 Лицензия

- **Ядро сервера (`backend/`, `crates/bormosklad-core/`), веб-интерфейс (`frontend/`) и POS (`apps/pos/`):** [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE) — 100% возможностей ядра свободны для self-hosting без проприетарных модулей.
- **SDK, OpenAPI-спецификации, интерфейс плагинов и MCP-сервер:** **Apache-2.0 / MIT**.

*«МойСклад», «1С», «Честный ЗНАК», Wildberries, Ozon и Яндекс Маркет являются товарными знаками соответствующих правообладателей. BormoSklad — независимый open-source проект, не аффилированный с указанными компаниями.*

---

<div align="center">

Сделано с ❤️ в рамках **BormoFactory** для компаний, которые хотят владеть своим учётом и данными.

[📊 BormoStats (аналитика и репрайсер)](https://github.com/Bormotoon/BormoStats) ·
[🐛 Сообщить об ошибке](https://github.com/Bormotoon/BormoSklad/issues/new/choose) ·
[💬 Предложить идею](https://github.com/Bormotoon/BormoSklad/issues/new/choose) ·
[☕ Поддержать](https://www.donationalerts.com/r/bormotoon)

</div>

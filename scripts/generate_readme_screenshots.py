#!/usr/bin/env python3
"""Generate deterministic README screenshots and donation banners for BormoSklad.

Runs the production builds of `frontend/dist` and `apps/pos/dist` on localhost with
every `/api/v2/*` request mocked using a 100% fictional demo company («ООО «СеверТрейд»»).
External network requests are aborted so real data can never appear in screenshots.

Usage:
    /usr/bin/python3 scripts/generate_readme_screenshots.py
"""

from __future__ import annotations

import functools
import http.server
import json
import shutil
import socketserver
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIST = ROOT / "frontend" / "dist"
POS_DIST = ROOT / "apps" / "pos" / "dist"
SCREENSHOTS_DIR = ROOT / "docs" / "screenshots"
IMAGES_DIR = ROOT / "docs" / "images"

TENANT_ID = "0195c7a0-1000-7000-8000-000000000001"
ORG_1 = "0195c7a0-2000-7000-8000-000000000001"
ORG_2 = "0195c7a0-2000-7000-8000-000000000002"
WH_MAIN = "0195c7a0-3000-7000-8000-000000000001"
WH_MSK = "0195c7a0-3000-7000-8000-000000000002"
WH_FBO_WB = "0195c7a0-3000-7000-8000-000000000003"
WH_FBO_OZON = "0195c7a0-3000-7000-8000-000000000004"

# ---------------------------------------------------------------------------
# Fictional demo dataset («ООО «СеверТрейд»»)
# MinorMoney = 1/10,000 currency unit (1 RUB = 10_000 minor)
# ---------------------------------------------------------------------------

WAREHOUSES = [
    {
        "id": WH_MAIN,
        "tenant_id": TENANT_ID,
        "name": "Основной склад (СПб, адресный)",
        "code": "WH-SPB-01",
        "address_storage": True,
        "is_fbo_mirror": False,
        "archived": False,
    },
    {
        "id": WH_MSK,
        "tenant_id": TENANT_ID,
        "name": "Фулфилмент Москва (Юг)",
        "code": "WH-MSK-02",
        "address_storage": True,
        "is_fbo_mirror": False,
        "archived": False,
    },
    {
        "id": WH_FBO_WB,
        "tenant_id": TENANT_ID,
        "name": "WB FBO Коледино [Зеркало BormoStats]",
        "code": "FBO-WB-KOL",
        "address_storage": False,
        "is_fbo_mirror": True,
        "archived": False,
    },
    {
        "id": WH_FBO_OZON,
        "tenant_id": TENANT_ID,
        "name": "Ozon FBO Хоругвино [Зеркало BormoStats]",
        "code": "FBO-OZ-KHOR",
        "address_storage": False,
        "is_fbo_mirror": True,
        "archived": False,
    },
]

ORGANIZATIONS = [
    {
        "id": ORG_1,
        "tenant_id": TENANT_ID,
        "name": "ООО «СеверТрейд» (ОСНО)",
        "inn": "7814620190",
    },
    {
        "id": ORG_2,
        "tenant_id": TENANT_ID,
        "name": "ИП Соколов А. В. (УСН 6%)",
        "inn": "780519482031",
    },
]

COUNTERPARTIES = [
    {
        "id": "0195c7a0-4000-7000-8000-000000000001",
        "tenant_id": TENANT_ID,
        "name": "ООО «Ростерс Импорт» (Поставщик сырья)",
        "inn": "7709412830",
        "phone": "+7 (495) 210-44-12",
    },
    {
        "id": "0195c7a0-4000-7000-8000-000000000002",
        "tenant_id": TENANT_ID,
        "name": "ООО «РВБ» (Wildberries Комиссионер)",
        "inn": "9714053621",
        "phone": "+7 (495) 775-55-05",
    },
    {
        "id": "0195c7a0-4000-7000-8000-000000000003",
        "tenant_id": TENANT_ID,
        "name": "ООО «Интернет Решения» (Ozon)",
        "inn": "7704217370",
        "phone": "+7 (495) 232-10-00",
    },
    {
        "id": "0195c7a0-4000-7000-8000-000000000004",
        "tenant_id": TENANT_ID,
        "name": "Сеть кофеен «Бодрое Утро» (B2B Опт)",
        "inn": "7840091284",
        "phone": "+7 (812) 640-19-88",
    },
]

ASSORTMENT = [
    {
        "id": "0195c7a0-5000-7000-8000-000000000001",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Кофе зерновой Эфиопия Иргачеффе 1 кг",
        "code": "CF-ETH-1000",
        "article": "ST-1001",
        "buy_price_minor": 1140_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000002",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Кофе зерновой Бразилия Сантос 1 кг",
        "code": "CF-BRA-1000",
        "article": "ST-1002",
        "buy_price_minor": 890_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000003",
        "tenant_id": TENANT_ID,
        "kind": "variant",
        "name": "Кофе молотый Колумбия Супремо 250 г (Эспрессо)",
        "code": "CF-COL-250E",
        "article": "ST-1003-E",
        "buy_price_minor": 345_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000004",
        "tenant_id": TENANT_ID,
        "kind": "bundle",
        "name": "Подарочный набор «Бариста Старт» (3×250 г + воронка V60)",
        "code": "BND-BARISTA-01",
        "article": "ST-2001",
        "buy_price_minor": 1680_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000005",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Термокружка стальная СеверТрейд 450 мл, графит",
        "code": "MUG-ST-450G",
        "article": "ST-3010",
        "buy_price_minor": 620_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000006",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Весы кофейные цифровые с таймером 0.1 г",
        "code": "SCL-DIG-01",
        "article": "ST-3025",
        "buy_price_minor": 980_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000007",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Кофемолка ручная с титановыми жерновами",
        "code": "GRN-TI-PRO",
        "article": "ST-3040",
        "buy_price_minor": 2450_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000008",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Фильтры бумажные V60-02 отбелённые (100 шт)",
        "code": "FLT-V60-100",
        "article": "ST-4012",
        "buy_price_minor": 210_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000009",
        "tenant_id": TENANT_ID,
        "kind": "product",
        "name": "Сироп «Солёная карамель» 1 л (стекло)",
        "code": "SYR-CAR-1000",
        "article": "ST-5004",
        "buy_price_minor": 310_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000010",
        "tenant_id": TENANT_ID,
        "kind": "consignment",
        "name": "Зелёное зерно Эфиопия Гуджи (Партия #2026-Q4, FEFO)",
        "code": "RAW-ETH-GUJI",
        "article": "ST-RAW-01",
        "buy_price_minor": 610_0000,
        "archived": False,
    },
    {
        "id": "0195c7a0-5000-7000-8000-000000000011",
        "tenant_id": TENANT_ID,
        "kind": "service",
        "name": "Доставка до РЦ маркетплейса (паллета)",
        "code": "SRV-DEL-PAL",
        "article": "ST-SRV-01",
        "buy_price_minor": None,
        "archived": False,
    },
]

BALANCES = [
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[0]["id"], "stock_qty": "420.000000", "reserve_qty": "65.000000", "intransit_qty": "150.000000", "available_qty": "505.000000", "total_cost_minor": 478800_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[1]["id"], "stock_qty": "680.000000", "reserve_qty": "120.000000", "intransit_qty": "0.000000", "available_qty": "560.000000", "total_cost_minor": 605200_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[2]["id"], "stock_qty": "315.000000", "reserve_qty": "40.000000", "intransit_qty": "0.000000", "available_qty": "275.000000", "total_cost_minor": 108675_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[3]["id"], "stock_qty": "84.000000", "reserve_qty": "14.000000", "intransit_qty": "0.000000", "available_qty": "70.000000", "total_cost_minor": 141120_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[4]["id"], "stock_qty": "240.000000", "reserve_qty": "18.000000", "intransit_qty": "200.000000", "available_qty": "422.000000", "total_cost_minor": 148800_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[5]["id"], "stock_qty": "92.000000", "reserve_qty": "8.000000", "intransit_qty": "0.000000", "available_qty": "84.000000", "total_cost_minor": 90160_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[6]["id"], "stock_qty": "36.000000", "reserve_qty": "5.000000", "intransit_qty": "40.000000", "available_qty": "71.000000", "total_cost_minor": 88200_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[7]["id"], "stock_qty": "890.000000", "reserve_qty": "50.000000", "intransit_qty": "0.000000", "available_qty": "840.000000", "total_cost_minor": 186900_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[8]["id"], "stock_qty": "155.000000", "reserve_qty": "12.000000", "intransit_qty": "0.000000", "available_qty": "143.000000", "total_cost_minor": 48050_0000},
    {"warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[9]["id"], "stock_qty": "1250.500000", "reserve_qty": "300.000000", "intransit_qty": "500.000000", "available_qty": "1450.500000", "total_cost_minor": 762805_0000},
]

DOCUMENTS = [
    {
        "id": "0195c7a0-6000-7000-8000-000000000001",
        "doc_type": "demand",
        "doc_number": "ОТГ-2026-0418",
        "moment": "2026-12-10T14:22:00Z",
        "applicable": True,
        "organization_id": ORG_1,
        "counterparty_id": COUNTERPARTIES[3]["id"],
        "warehouse_id": WH_MAIN,
        "sum_minor": 184_500_0000,
        "positions": [],
    },
    {
        "id": "0195c7a0-6000-7000-8000-000000000002",
        "doc_type": "supply",
        "doc_number": "ПРМ-2026-0192",
        "moment": "2026-12-10T10:05:00Z",
        "applicable": True,
        "organization_id": ORG_1,
        "counterparty_id": COUNTERPARTIES[0]["id"],
        "warehouse_id": WH_MAIN,
        "sum_minor": 492_000_0000,
        "positions": [],
    },
    {
        "id": "0195c7a0-6000-7000-8000-000000000003",
        "doc_type": "customerorder",
        "doc_number": "ЗКЗ-2026-1104",
        "moment": "2026-12-10T09:15:00Z",
        "applicable": True,
        "organization_id": ORG_1,
        "counterparty_id": COUNTERPARTIES[1]["id"],
        "warehouse_id": WH_MSK,
        "sum_minor": 312_400_0000,
        "positions": [],
    },
    {
        "id": "0195c7a0-6000-7000-8000-000000000004",
        "doc_type": "move",
        "doc_number": "ПРЩ-2026-0087",
        "moment": "2026-12-09T17:40:00Z",
        "applicable": True,
        "organization_id": ORG_1,
        "warehouse_id": WH_MAIN,
        "sum_minor": 146_800_0000,
        "positions": [],
    },
    {
        "id": "0195c7a0-6000-7000-8000-000000000005",
        "doc_type": "processing",
        "doc_number": "ТХП-2026-0054",
        "moment": "2026-12-09T12:10:00Z",
        "applicable": True,
        "organization_id": ORG_1,
        "warehouse_id": WH_MAIN,
        "sum_minor": 215_000_0000,
        "positions": [],
    },
    {
        "id": "0195c7a0-6000-7000-8000-000000000006",
        "doc_type": "commissionreportin",
        "doc_number": "ОТК-WB-W49",
        "moment": "2026-12-08T18:00:00Z",
        "applicable": False,
        "organization_id": ORG_2,
        "counterparty_id": COUNTERPARTIES[1]["id"],
        "warehouse_id": WH_FBO_WB,
        "sum_minor": 628_950_0000,
        "positions": [],
    },
]

ZPL_SAMPLE = """^XA
^CI28
^PW464
^LL320
^FO24,20^A0N,28,28^FH\\^FDКофе зерновой 1кг^FS
^FO24,72^BXN,6,200,0,0,6,_^FH\\^FD_101046000000000121abc^FS
^FO210,88^A0N,38,38^FD1 250.00 RUB^FS
^FO24,265^A0N,18,18^FD010460000000000121abc^FS
^PQ1
^XZ"""

PAYMENTS = [
    {"id": "pay-1", "doc_type": "paymentin", "doc_number": "ПП-00412", "direction": 1, "amount_minor": 628_950_0000, "moment": "2026-12-10T11:30:00Z", "counterparty_id": COUNTERPARTIES[1]["id"], "purpose": "Выплата по отчёту реализации WB №W49"},
    {"id": "pay-2", "doc_type": "paymentin", "doc_number": "ПП-00411", "direction": 1, "amount_minor": 412_300_0000, "moment": "2026-12-09T15:10:00Z", "counterparty_id": COUNTERPARTIES[2]["id"], "purpose": "Перечисление Ozon за декаду 1"},
    {"id": "pay-3", "doc_type": "paymentin", "doc_number": "ПП-00410", "direction": 1, "amount_minor": 184_500_0000, "moment": "2026-12-09T12:00:00Z", "counterparty_id": COUNTERPARTIES[3]["id"], "purpose": "Оплата по счёту ОТГ-2026-0418"},
    {"id": "pay-4", "doc_type": "paymentout", "doc_number": "ИСХ-00189", "direction": -1, "amount_minor": 492_000_0000, "moment": "2026-12-08T16:45:00Z", "counterparty_id": COUNTERPARTIES[0]["id"], "purpose": "Оплата поставки зелёного зерна (партия #2026-Q4)"},
    {"id": "pay-5", "doc_type": "paymentout", "doc_number": "ИСХ-00188", "direction": -1, "amount_minor": 135_000_0000, "moment": "2026-12-05T10:00:00Z", "counterparty_id": None, "purpose": "Аренда складского комплекса СПб (декабрь)"},
]

PAYMENT_ARTICLES = [
    {"id": "art-1", "name": "Выручка маркетплейсы (WB / Ozon / ЯМ)", "kind": "INCOME"},
    {"id": "art-2", "name": "Оптовые отгрузки B2B", "kind": "INCOME"},
    {"id": "art-3", "name": "Закупка сырья и товаров", "kind": "EXPENSE"},
    {"id": "art-4", "name": "Аренда склада и фулфилмент (OPEX)", "kind": "EXPENSE"},
    {"id": "art-5", "name": "Логистика и маркировка (OPEX)", "kind": "EXPENSE"},
]

BOMS = [
    {"id": "bom-1", "name": "Обжарка и фасовка «Эфиопия Иргачеффе 1 кг» (выход 84%)", "code": "TK-ROAST-ETH", "processing_overhead_minor": 95_0000},
    {"id": "bom-2", "name": "Сборка подарочного набора «Бариста Старт»", "code": "TK-KIT-BARISTA", "processing_overhead_minor": 120_0000},
    {"id": "bom-3", "name": "Обжарка и помол «Колумбия Супремо 250 г»", "code": "TK-ROAST-COL", "processing_overhead_minor": 45_0000},
]

PRODUCTION_ORDERS = [
    {"id": "po-1", "plan_id": "bom-1", "warehouse_id": WH_MAIN, "target_wh_id": WH_MAIN, "organization_id": ORG_1, "status": "COMPLETED", "volume": "250.000", "created_at": "2026-12-09T09:00:00Z"},
    {"id": "po-2", "plan_id": "bom-2", "warehouse_id": WH_MAIN, "target_wh_id": WH_MSK, "organization_id": ORG_1, "status": "PLANNED", "volume": "80.000", "created_at": "2026-12-10T08:30:00Z"},
    {"id": "po-3", "plan_id": "bom-3", "warehouse_id": WH_MAIN, "target_wh_id": WH_MAIN, "organization_id": ORG_1, "status": "PLANNED", "volume": "400.000", "created_at": "2026-12-10T11:15:00Z"},
]

RETAIL_STORES = [
    {"id": "rs-1", "name": "Шоурум СПб — Невский пр., 48 (Касса №1)", "warehouse_id": WH_MAIN, "organization_id": ORG_2},
    {"id": "rs-2", "name": "Точка самовывоза Москва — Тульская (Касса №2)", "warehouse_id": WH_MSK, "organization_id": ORG_2},
]

RETAIL_SHIFTS = [
    {"id": "sh-1", "retail_store_id": "rs-1", "status": "OPEN", "opened_at": "2026-12-10T09:00:00Z", "closed_at": None, "opening_cash_minor": 15_000_0000, "closing_cash_minor": None},
    {"id": "sh-2", "retail_store_id": "rs-2", "status": "CLOSED", "opened_at": "2026-12-09T09:05:00Z", "closed_at": "2026-12-09T21:10:00Z", "opening_cash_minor": 10_000_0000, "closing_cash_minor": 48_750_0000},
]

BRIDGE_STATUS = {
    "connected": True,
    "status": "ACTIVE",
    "peer_base_url": "https://bormostats.local:18443",
    "peer_organization_id": "org_severtreid_main",
    "auto_discovered_peer_url": "http://bormostats:8001",
    "sync_options": {
        "sync_cogs": True,
        "sync_fbo_stocks": True,
        "sync_realization": True,
        "sync_opex_expenses": True,
        "sync_supply_planning": True,
        "sync_pim_catalog": True,
    },
    "linked_skus_count": 148,
    "fbo_mirror_warehouses_count": 3,
    "last_synced_at": "2026-12-10T14:20:00Z",
    "last_error": None,
}

WEBHOOKS = [
    {"id": "wh-1", "entity_type": "demand", "action": "CREATE", "url": "https://erp-hooks.severtreid.invalid/demand", "enabled": True},
    {"id": "wh-2", "entity_type": "stock", "action": "UPDATE", "url": "https://bormostats.local:18443/api/v1/integrations/stock/update", "enabled": True},
    {"id": "wh-3", "entity_type": "customerorder", "action": "CREATE", "url": "https://crm.severtreid.invalid/orders/sync", "enabled": True},
]

FBS_SHIPMENTS = [
    {"id": "fbs-1", "channel_id": "ch-wb-01", "external_supply_id": "WB-GI-884120", "name": "WB FBS Отгрузка 10.12 (СПб)", "status": "READY_TO_SHIP"},
    {"id": "fbs-2", "channel_id": "ch-oz-01", "external_supply_id": "OZ-FBS-44109", "name": "Ozon FBS Экспресс 10.12 (Москва)", "status": "PACKING"},
]

ROLES = [
    {"id": "role-1", "name": "Владелец / Финансовый директор", "can_view_cost": True},
    {"id": "role-2", "name": "Кладовщик (без доступа к себестоимости)", "can_view_cost": False},
    {"id": "role-3", "name": "Менеджер B2B продаж", "can_view_cost": False},
    {"id": "role-4", "name": "Кассир POS", "can_view_cost": False},
]

EMPLOYEES = [
    {"id": "emp-1", "name": "Соколов Алексей Викторович", "login": "admin", "archived": False},
    {"id": "emp-2", "name": "Морозова Елена Дмитриевна (Бухгалтер)", "login": "morozova", "archived": False},
    {"id": "emp-3", "name": "Кузнецов Игорь Сергеевич (Зав. складом)", "login": "kuznetsov", "archived": False},
    {"id": "emp-4", "name": "Волкова Дарья Павловна (Менеджер МП)", "login": "volkova", "archived": False},
]

AUDIT_EVENTS = [
    {"id": "aud-1", "entity_type": "demand (ОТГ-2026-0418)", "entity_id": "doc-1", "action": "POST_FIFO", "created_at": "2026-12-10T14:22:01Z"},
    {"id": "aud-2", "entity_type": "bormostats_bridge (COGS 148 SKU)", "entity_id": "br-1", "action": "SYNC_PUSH", "created_at": "2026-12-10T14:20:00Z"},
    {"id": "aud-3", "entity_type": "supply (ПРМ-2026-0192)", "entity_id": "doc-2", "action": "CREATE", "created_at": "2026-12-10T10:05:12Z"},
    {"id": "aud-4", "entity_type": "closed_period (* <= 2026-11-30)", "entity_id": "cp-1", "action": "LOCK_PERIOD", "created_at": "2026-12-05T09:00:00Z"},
    {"id": "aud-5", "entity_type": "role (Кладовщик, can_view_cost=false)", "entity_id": "role-2", "action": "UPDATE_RBAC", "created_at": "2026-12-04T16:12:45Z"},
]

CURRENCIES = [
    {"id": "cur-1", "code": "RUB", "name": "Российский рубль", "rate": "1.0000", "multiplicity": 1},
    {"id": "cur-2", "code": "USD", "name": "Доллар США (ЦБ РФ)", "rate": "91.8450", "multiplicity": 1},
    {"id": "cur-3", "code": "EUR", "name": "Евро (ЦБ РФ)", "rate": "99.4120", "multiplicity": 1},
    {"id": "cur-4", "code": "CNY", "name": "Китайский юань (ЦБ РФ)", "rate": "12.6810", "multiplicity": 1},
]

DISCOUNTS = [
    {"id": "disc-1", "name": "Партнёрская B2B (кофейни)", "discount_type": "personal", "discount_bps": 1000, "active": True},
    {"id": "disc-2", "name": "Накопительная розничная карта", "discount_type": "accumulation", "discount_bps": 500, "active": True},
    {"id": "disc-3", "name": "Бонусная программа VIP POS", "discount_type": "bonus", "discount_bps": 1500, "active": True},
]

REORDER_RULES = [
    {"id": "rr-1", "warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[0]["id"], "min_qty": "150", "max_qty": "500", "multiple_qty": "25", "route": "MANUFACTURE", "active": True},
    {"id": "rr-2", "warehouse_id": WH_MAIN, "assortment_id": ASSORTMENT[4]["id"], "min_qty": "100", "max_qty": "350", "multiple_qty": "50", "route": "BUY", "active": True},
    {"id": "rr-3", "warehouse_id": WH_MSK, "assortment_id": ASSORTMENT[1]["id"], "min_qty": "200", "max_qty": "600", "multiple_qty": "20", "route": "MOVE", "active": True},
]

ABC_XYZ = [
    {"assortment_id": ASSORTMENT[0]["id"], "assortment_name": "Кофе зерновой Эфиопия Иргачеффе 1 кг", "revenue_minor": 1_420_000_0000, "revenue_share_pct": "34.2", "abc_class": "A", "xyz_class": "X", "avg_daily_sales": "18.4", "days_until_stockout": "22.8"},
    {"assortment_id": ASSORTMENT[1]["id"], "assortment_name": "Кофе зерновой Бразилия Сантос 1 кг", "revenue_minor": 1_180_000_0000, "revenue_share_pct": "28.4", "abc_class": "A", "xyz_class": "X", "avg_daily_sales": "24.1", "days_until_stockout": "28.2"},
    {"assortment_id": ASSORTMENT[3]["id"], "assortment_name": "Подарочный набор «Бариста Старт»", "revenue_minor": 690_000_0000, "revenue_share_pct": "16.6", "abc_class": "A", "xyz_class": "Y", "avg_daily_sales": "5.2", "days_until_stockout": "16.1"},
    {"assortment_id": ASSORTMENT[4]["id"], "assortment_name": "Термокружка стальная СеверТрейд 450 мл", "revenue_minor": 485_000_0000, "revenue_share_pct": "11.7", "abc_class": "B", "xyz_class": "Y", "avg_daily_sales": "7.8", "days_until_stockout": "30.7"},
    {"assortment_id": ASSORTMENT[6]["id"], "assortment_name": "Кофемолка ручная с титановыми жерновами", "revenue_minor": 240_000_0000, "revenue_share_pct": "5.8", "abc_class": "B", "xyz_class": "Z", "avg_daily_sales": "1.6", "days_until_stockout": "22.5"},
    {"assortment_id": ASSORTMENT[7]["id"], "assortment_name": "Фильтры бумажные V60-02 (100 шт)", "revenue_minor": 138_000_0000, "revenue_share_pct": "3.3", "abc_class": "C", "xyz_class": "X", "avg_daily_sales": "14.5", "days_until_stockout": "61.4"},
]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def start_static_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(QuietHandler, directory=str(directory))
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def fulfill_json(route: Route, data: Any, status: int = 200) -> None:
    route.fulfill(
        status=status,
        content_type="application/json; charset=utf-8",
        body=json.dumps(data, ensure_ascii=False),
    )


def handle_api_route(route: Route, allowed_origin: str) -> None:
    req = route.request
    parsed = urlparse(req.url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    if origin != allowed_origin:
        route.abort("blockedbyclient")
        return

    path = parsed.path
    if not path.startswith("/api/v2/"):
        route.continue_()
        return

    if path == "/api/v2/catalog/warehouses":
        fulfill_json(route, WAREHOUSES)
    elif path == "/api/v2/catalog/organizations":
        fulfill_json(route, ORGANIZATIONS)
    elif path == "/api/v2/catalog/counterparties":
        fulfill_json(route, {"items": COUNTERPARTIES})
    elif path == "/api/v2/catalog/assortment":
        fulfill_json(route, {"items": ASSORTMENT, "next_cursor": None})
    elif path == "/api/v2/inventory/balances":
        fulfill_json(route, BALANCES)
    elif path == "/api/v2/documents":
        fulfill_json(route, {"items": DOCUMENTS, "next_cursor": None})
    elif path == "/api/v2/integrations/printing/labels":
        route.fulfill(status=200, content_type="text/plain; charset=utf-8", body=ZPL_SAMPLE)
    elif path == "/api/v2/finance/payments":
        fulfill_json(route, PAYMENTS)
    elif path == "/api/v2/finance/articles":
        fulfill_json(route, PAYMENT_ARTICLES)
    elif path == "/api/v2/finance/pnl":
        fulfill_json(
            route,
            {
                "revenue_minor": 4_153_000_0000,
                "expenses_minor": 2_486_500_0000,
                "gross_profit_minor": 1_666_500_0000,
            },
        )
    elif path == "/api/v2/finance/cashflow":
        fulfill_json(
            route,
            {
                "inflow_minor": 1_225_750_0000,
                "outflow_minor": 627_000_0000,
            },
        )
    elif path == "/api/v2/mrp/plans":
        fulfill_json(route, BOMS)
    elif path == "/api/v2/mrp/tasks":
        fulfill_json(route, PRODUCTION_ORDERS)
    elif path == "/api/v2/retail/stores":
        fulfill_json(route, RETAIL_STORES)
    elif path == "/api/v2/retail/shifts":
        fulfill_json(route, RETAIL_SHIFTS)
    elif path == "/api/v2/integrations/webhooks":
        fulfill_json(route, WEBHOOKS)
    elif path == "/api/v2/integrations/marketplaces/fbs/shipments":
        fulfill_json(route, FBS_SHIPMENTS)
    elif path == "/api/v2/integrations/bridge/status":
        fulfill_json(route, BRIDGE_STATUS)
    elif path == "/api/v2/iam/roles":
        fulfill_json(route, ROLES)
    elif path == "/api/v2/iam/employees":
        fulfill_json(route, EMPLOYEES)
    elif path == "/api/v2/iam/audit":
        fulfill_json(route, AUDIT_EVENTS)
    elif path == "/api/v2/catalog/currencies":
        fulfill_json(route, CURRENCIES)
    elif path == "/api/v2/catalog/discounts":
        fulfill_json(route, DISCOUNTS)
    elif path == "/api/v2/inventory/reorder-rules":
        fulfill_json(route, REORDER_RULES)
    elif path == "/api/v2/reporting/abc-xyz":
        fulfill_json(route, ABC_XYZ)
    else:
        fulfill_json(route, [])


def capture_web_ui(page: Page, origin: str) -> None:
    page.add_init_script(
        "window.sessionStorage.setItem('bormosklad_access_token', 'demo-readme-token');"
    )
    page.route("**/*", lambda r: handle_api_route(r, origin))

    tabs: list[tuple[str, int]] = [
        ("catalog", 720),
        ("docs", 800),
        ("labels", 700),
        ("integrations", 1140),
        ("finance", 1020),
        ("mrp", 520),
        ("retail", 500),
        ("refs", 1140),
        ("iam", 640),
    ]

    for tab, height in tabs:
        page.set_viewport_size({"width": 1360, "height": height})
        page.goto(f"{origin}/#/{tab}", wait_until="networkidle")
        page.wait_for_timeout(450)
        if tab == "labels":
            page.wait_for_timeout(450)
        out_path = SCREENSHOTS_DIR / f"{tab}.png"
        page.screenshot(path=str(out_path), full_page=False)
        print(f"Captured {out_path.relative_to(ROOT)}")


def capture_pos_ui(page: Page, origin: str) -> None:
    def _route(route: Route) -> None:
        parsed = urlparse(route.request.url)
        if f"{parsed.scheme}://{parsed.netloc}" != origin:
            route.abort("blockedbyclient")
            return
        route.continue_()

    page.route("**/*", _route)
    page.set_viewport_size({"width": 1060, "height": 510})
    page.goto(origin, wait_until="networkidle")
    page.wait_for_timeout(200)

    # Inject clean styling & populate demo POS session with scanned items and VIP loyalty card
    page.add_style_tag(
        content="""
        body { background: #f8fafc; color: #0f172a; margin: 0; }
        input, select { border: 1px solid #cbd5e1; border-radius: 8px; background: #fff; font-size: 14px; }
        button { background: #0f172a; color: #fff; border: none; border-radius: 8px; padding: 8px 14px; font-weight: 600; cursor: pointer; }
        button:disabled { opacity: 0.45; }
        ul { list-style: none; padding: 0; margin: 12px 0; border: 1px solid #e2e8f0; border-radius: 12px; background: #fff; }
        li { padding: 10px 14px; border-bottom: 1px solid #f1f5f9; font-size: 14px; }
        li:last-child { border-bottom: none; }
        """
    )
    page.get_by_label("UUID организации").fill(ORG_2[:18])
    page.get_by_label("UUID склада").fill(WH_MAIN[:18])
    page.get_by_label("Карта лояльности покупателя").fill("VIP-77812")

    for code in ["4607012345678", "010460000000000121abc8821", "4607099887766"]:
        page.get_by_label("Штрихкод или DataMatrix").fill(code)
        page.get_by_role("button", name="Добавить").click()

    page.wait_for_timeout(250)
    out_path = SCREENSHOTS_DIR / "pos.png"
    page.screenshot(path=str(out_path), full_page=False)
    print(f"Captured {out_path.relative_to(ROOT)}")


def render_donate_banners(page: Page) -> None:
    banners = [
        (
            "donate_banner_ru.png",
            "Поддержать BormoSklad",
            "Открытый self-hosted учёт, склад и производство. Если он помогает бизнесу —",
            "угостите автора кофе → dalink.to/bormotoon",
        ),
        (
            "donate_banner_en.png",
            "Support BormoSklad",
            "Open-source self-hosted inventory, trade & MRP platform. If it helps your team —",
            "buy the author a coffee → dalink.to/bormotoon",
        ),
    ]

    for filename, title, subtitle, cta in banners:
        html = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 1120px;
    height: 156px;
    background: transparent;
    font-family: "Liberation Sans", "DejaVu Sans", system-ui, -apple-system, sans-serif;
  }}
  .card {{
    width: 1120px;
    height: 156px;
    border-radius: 18px;
    background: linear-gradient(135deg, #0b1220 0%, #0f172a 58%, #0a1f24 100%);
    border: 2.5px solid #10b981;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 44px;
    position: relative;
    overflow: hidden;
  }}
  .glow {{
    position: absolute;
    right: -60px;
    top: -60px;
    width: 280px;
    height: 280px;
    background: radial-gradient(circle, rgba(16,185,129,0.22) 0%, rgba(16,185,129,0) 70%);
  }}
  .left {{
    display: flex;
    align-items: center;
    gap: 32px;
    z-index: 1;
  }}
  .heart {{
    width: 68px;
    height: 68px;
    flex-shrink: 0;
  }}
  .title {{
    color: #f8fafc;
    font-size: 36px;
    font-weight: 800;
    letter-spacing: -0.02em;
    line-height: 1.15;
  }}
  .subtitle {{
    color: #94a3b8;
    font-size: 17px;
    margin-top: 6px;
  }}
  .cta {{
    color: #34d399;
    font-size: 21px;
    font-weight: 700;
    margin-top: 6px;
  }}
  .right {{
    z-index: 1;
    flex-shrink: 0;
  }}
</style>
</head>
<body>
  <div class="card">
    <div class="glow"></div>
    <div class="left">
      <svg class="heart" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="hg" x1="6" y1="8" x2="58" y2="58" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#f97316"/>
            <stop offset="55%" stop-color="#ef4444"/>
            <stop offset="100%" stop-color="#ec4899"/>
          </linearGradient>
        </defs>
        <path d="M32 56C32 56 8 41.2 8 22.5C8 14.5 14.3 8 22 8C26.7 8 30.2 10.4 32 13.8C33.8 10.4 37.3 8 42 8C49.7 8 56 14.5 56 22.5C56 41.2 32 56 32 56Z" fill="url(#hg)"/>
      </svg>
      <div>
        <div class="title">{title}</div>
        <div class="subtitle">{subtitle}</div>
        <div class="cta">{cta}</div>
      </div>
    </div>
    <div class="right">
      <svg width="118" height="108" viewBox="0 0 120 110" fill="none" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="topF" x1="20" y1="10" x2="100" y2="50" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#34d399"/>
            <stop offset="100%" stop-color="#06b6d4"/>
          </linearGradient>
          <linearGradient id="leftF" x1="18" y1="35" x2="60" y2="102" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#059669"/>
            <stop offset="100%" stop-color="#0f766e"/>
          </linearGradient>
          <linearGradient id="rightF" x1="60" y1="35" x2="102" y2="102" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#0284c7"/>
            <stop offset="100%" stop-color="#1d4ed8"/>
          </linearGradient>
        </defs>
        <polygon points="60,8 104,32 60,56 16,32" fill="url(#topF)"/>
        <polygon points="16,32 60,56 60,102 16,78" fill="url(#leftF)"/>
        <polygon points="104,32 60,56 60,102 104,78" fill="url(#rightF)"/>
        <path d="M36 21 L80 45" stroke="#0b1220" stroke-width="5" stroke-linecap="round" opacity="0.55"/>
        <rect x="70" y="62" width="24" height="5" rx="2.5" fill="#fb923c" transform="skewY(-28) translate(0,42)"/>
        <rect x="70" y="72" width="18" height="5" rx="2.5" fill="#fdba74" transform="skewY(-28) translate(0,42)"/>
        <rect x="70" y="82" width="24" height="5" rx="2.5" fill="#f8fafc" transform="skewY(-28) translate(0,42)"/>
      </svg>
    </div>
  </div>
</body>
</html>"""
        page.set_viewport_size({"width": 1120, "height": 156})
        page.set_content(html, wait_until="load")
        out_path = IMAGES_DIR / filename
        page.screenshot(path=str(out_path), omit_background=True)
        print(f"Rendered {out_path.relative_to(ROOT)}")


def main() -> None:
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    web_server, web_port = start_static_server(FRONTEND_DIST)
    pos_server, pos_port = start_static_server(POS_DIST)
    try:
        with sync_playwright() as p:
            chrome_bin = (
                shutil.which("google-chrome")
                or shutil.which("chromium")
                or shutil.which("chromium-browser")
            )
            launch_kwargs: dict[str, Any] = {"headless": True}
            if chrome_bin:
                launch_kwargs["executable_path"] = chrome_bin
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(device_scale_factor=2)

            web_page = context.new_page()
            capture_web_ui(web_page, f"http://127.0.0.1:{web_port}")
            web_page.close()

            pos_page = context.new_page()
            capture_pos_ui(pos_page, f"http://127.0.0.1:{pos_port}")
            pos_page.close()

            banner_page = context.new_page()
            render_donate_banners(banner_page)
            banner_page.close()

            browser.close()
    finally:
        web_server.shutdown()
        pos_server.shutdown()


if __name__ == "__main__":
    main()

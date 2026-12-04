"""Офлайн-проверка утверждённого синтетического набора, не загрузчик."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures/demo/wb_insight_demo_fixture_2026.json"
EXPECTED_SHA256 = "16e4a5464fccc13704431c511d579deef614fddee2ab6fc9c55f4bd8228a5958"
EXPECTED_SIZE = 554202
START, END = date(2026, 8, 25), date(2026, 11, 22)
IDS = set(range(990000001, 990000009))
COUNTS = {
    "products": 8, "cost_versions": 16, "price_snapshots": 16, "campaigns": 3,
    "monthly_plans": 4, "seller_expenses": 9, "daily_product_metrics": 720,
    "stock_snapshots": 720, "weekly_finance": 13,
}
MONEY = (
    "ordered_amount", "net_sales_with_spp", "net_sales_without_spp", "wb_commission", "logistics",
    "storage", "cogs", "tax", "advertising_spend", "payout", "profit_before_seller_overhead",
)
COUNTERS = ("ordered_units", "shipped_units", "returned_units", "sold_units_net", "views", "clicks",
            "cart_adds", "ad_orders", "stock_end")
WEEK_FIELDS = ("logistics", "net_sales_with_spp", "payout", "storage", "wb_commission")
NS = (
    ("JWT", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ("Bearer", r"\bbearer\s+[A-Za-z0-9_.-]{10,}"),
    ("email", r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),
    ("телефон", r"(?<!\d)(?:\+7|8)[ -]?\(?\d{3}\)?[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)"),
    ("ИНН", r"(?<![\d.])(?:\d{10}|\d{12})(?![\d.])"),
    ("секретный ключ", r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|\b(?:ghp_|github_pat_|AKIA)[A-Za-z0-9_]{12,}"),
)
SENSITIVE_KEY = re.compile(r"(?:^|_)(?:password|secret|access_token|api_key|inn|email|telephone|phone|seller_id|supplier_id|order_id)(?:$|_)", re.I)


def need(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def object_without_duplicate_fields(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, "Дублирующееся поле JSON")
        result[key] = value
    return result


def nonstandard_constant(_value):
    raise ValueError("Недопустимая числовая константа JSON")


def text_fields(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, nested in value.items():
            need(SENSITIVE_KEY.search(key) is None, "Поле с признаками персональных данных или секрета")
            yield from text_fields(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from text_fields(nested)


def scan(data: dict) -> None:
    for value in text_fields(data):
        for label, pattern in NS:
            need(re.search(pattern, value, re.I) is None, f"Найден потенциально чувствительный формат: {label}")


def keys(value, expected, scope):
    need(isinstance(value, dict) and set(value) == set(expected), f"Неверные поля: {scope}")


def decimal_money(value, scope):
    need(isinstance(value, str) and re.fullmatch(r"-?\d{1,12}\.\d{2}", value) is not None,
         f"Неверный денежный формат: {scope}")
    return Decimal(value)


def integer(value, scope):
    need(type(value) is int and value >= 0, f"Неверный счётчик: {scope}")
    return value


def day(value, scope):
    need(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is not None,
         f"Неверная дата: {scope}")
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"Неверная дата: {scope}") from None
    need(START <= result <= END, f"Дата вне демо-периода: {scope}")
    return result


def reference(value, scope):
    need(integer(value, scope) in IDS, f"Неверный демо-ID: {scope}")
    return value


def unique(seen, key, scope):
    need(key not in seen, f"Повтор ключа: {scope}")
    seen.add(key)


def require_text(value, scope):
    need(isinstance(value, str) and 0 < len(value) <= 256, f"Неверное текстовое поле: {scope}")


def validate(data: dict) -> None:
    keys(data, (*COUNTS, "manifest", "demo_seller", "summary"), "корень")
    scan(data)
    for section, count in COUNTS.items():
        need(isinstance(data[section], list) and len(data[section]) == count, f"Неверный размер: {section}")
    m = data["manifest"]
    keys(m, ("fixture_version", "language", "display_name", "data_origin", "sensitive_source_values_used",
             "contains_real_tokens", "contains_real_seller_identifiers", "is_read_only_recommended",
             "requires_separate_demo_tenant", "not_production_seeder", "status", "date_from", "date_to",
             "original_workbook_data_period"), "manifest")
    for field in ("display_name", "data_origin", "status", "original_workbook_data_period"):
        require_text(m[field], f"manifest.{field}")
    need(m["fixture_version"] == "1.0" and m["language"] == "ru-RU", "Неизвестная версия или язык")
    need(m["date_from"] == str(START) and m["date_to"] == str(END), "Неверные границы периода")
    need("ПОЛНОСТЬЮ СИНТЕТИЧЕСКИЕ ДАННЫЕ" in m["data_origin"], "Нет отметки происхождения")
    for field in ("sensitive_source_values_used", "contains_real_tokens", "contains_real_seller_identifiers"):
        need(m[field] is False, "Не подтверждена безопасность источника")
    for field in ("is_read_only_recommended", "requires_separate_demo_tenant", "not_production_seeder"):
        need(m[field] is True, "Не подтверждён режим демо")
    seller = data["demo_seller"]
    keys(seller, ("code","name","marketplace","tax_rate","timezone"), "demo_seller")
    need(isinstance(seller["code"], str) and seller["code"].startswith("DEMO-"), "Нужен синтетический продавец")
    for field in ("name","marketplace","timezone"):
        require_text(seller[field], f"demo_seller.{field}")
    need(Decimal(0) <= decimal_money(seller["tax_rate"], "tax_rate") <= Decimal(1), "Неверная ставка")

    products, skus = set(), set()
    for row in data["products"]:
        keys(row, ("demo_nm_id","demo_sku","category","name","currency","price","initial_cost_price",
                   "target_orders_per_day","initial_stock"), "products")
        unique(products, reference(row["demo_nm_id"], "products"), "products")
        sku = row["demo_sku"]
        need(isinstance(sku, str) and re.fullmatch(r"DEMO-SKU-00[1-8]", sku) is not None, "Неверный демо-артикул")
        unique(skus, sku, "артикулы")
        need(row["currency"] == "RUB", "Неверная валюта товара")
        require_text(row["category"], "products.category")
        require_text(row["name"], "products.name")
        for field in ("price","initial_cost_price"):
            need(decimal_money(row[field], field) >= 0, f"Отрицательная величина: {field}")
        for field in ("target_orders_per_day","initial_stock"):
            integer(row[field], field)
    need(products == IDS, "Неверный набор демо-артикулов")

    for section, changed, amount in (("cost_versions","effective_from","cost_price"),
                                      ("price_snapshots","changed_at","price")):
        history = set()
        for row in data[section]:
            fields = ("demo_nm_id", changed, amount)
            keys(row, (*fields,"discount_percent") if section == "price_snapshots" else fields, section)
            unique(history, (reference(row["demo_nm_id"], section), day(row[changed], section)), section)
            need(decimal_money(row[amount], section) >= 0, f"Отрицательная величина: {section}")
            if section == "price_snapshots":
                need(integer(row["discount_percent"], section) <= 100, "Неверная скидка")
        need(all(sum(code == key[0] for key in history) == 2 for code in IDS), f"Неполная история: {section}")

    ids = set()
    for row in data["campaigns"]:
        keys(row, ("campaign_id","name","status","product_ids"), "campaigns")
        code = row["campaign_id"]
        need(isinstance(code,str) and re.fullmatch(r"DEMO-ADS-0[1-3]",code) is not None, "Неверная демо-кампания")
        unique(ids, code, "campaigns")
        require_text(row["name"], "campaigns.name")
        require_text(row["status"], "campaigns.status")
        need(isinstance(row["product_ids"],list) and bool(row["product_ids"]), "Нет товаров демо-кампании")
        linked = [reference(x,"campaigns") for x in row["product_ids"]]
        need(len(linked) == len(set(linked)), "Повтор товара в кампании")
    months = set()
    for row in data["monthly_plans"]:
        keys(row, ("month","revenue_target","currency"), "monthly_plans")
        need(row["month"] in ("2026-08","2026-09","2026-10","2026-11") and row["currency"] == "RUB",
             "Неверный месяц или валюта плана")
        unique(months, row["month"], "monthly_plans")
        need(decimal_money(row["revenue_target"],"monthly_plans") >= 0, "Отрицательный план")
    expenses = Decimal(0)
    for row in data["seller_expenses"]:
        keys(row, ("date","type","amount","currency","demo_nm_id"), "seller_expenses")
        day(row["date"], "seller_expenses")
        require_text(row["type"], "seller_expenses.type")
        need(row["currency"] == "RUB", "Неверная валюта расхода")
        if row["demo_nm_id"] is not None:
            reference(row["demo_nm_id"], "seller_expenses")
        amount = decimal_money(row["amount"], "seller_expenses")
        need(amount >= 0, "Отрицательный расход")
        expenses += amount

    dates = {START + timedelta(days=n) for n in range((END - START).days + 1)}
    expected_keys = {(d, code) for d in dates for code in IDS}
    def point(row, scope):
        return day(row["date"], scope), reference(row["demo_nm_id"], scope)

    slots = set()
    ending_stock = {}
    totals = defaultdict(Decimal)
    weekly = defaultdict(lambda: defaultdict(Decimal))
    for row in data["daily_product_metrics"]:
        keys(row, ("date","demo_nm_id",*MONEY,*COUNTERS), "daily_product_metrics")
        key = point(row, "daily_product_metrics")
        unique(slots, key, "daily_product_metrics")
        values = {field:decimal_money(row[field],field) for field in MONEY}
        for field in COUNTERS:
            integer(row[field], field)
        need(row["shipped_units"] - row["returned_units"] == row["sold_units_net"], "Не сходятся продажи и возвраты")
        need(values["net_sales_without_spp"] - sum(values[f] for f in ("wb_commission","logistics","storage"))
             == values["payout"], "Не сходится выплата")
        need(values["payout"] - sum(values[f] for f in ("cogs","tax","advertising_spend"))
             == values["profit_before_seller_overhead"], "Не сходится прибыль")
        ending_stock[key] = row["stock_end"]
        for field in MONEY:
            totals[field] += values[field]
        iso = key[0].isocalendar()
        for field in WEEK_FIELDS:
            weekly[f"{iso.year}-W{iso.week:02d}"][field] += values[field]
    need(slots == expected_keys, "Неполная сетка дата × товар")
    stock = set()
    for row in data["stock_snapshots"]:
        keys(row, ("date","demo_nm_id","stock_end"), "stock_snapshots")
        key = point(row, "stock_snapshots")
        unique(stock, key, "stock_snapshots")
        need(ending_stock.get(key) == integer(row["stock_end"], "stock_snapshots"), "Не сходятся остатки")
    need(stock == expected_keys, "Неполные снимки остатков")
    weeks = set()
    for row in data["weekly_finance"]:
        keys(row, ("period",*WEEK_FIELDS), "weekly_finance")
        period = row["period"]
        need(isinstance(period,str) and period in weekly, "Неизвестная неделя")
        unique(weeks, period, "weekly_finance")
        for field in WEEK_FIELDS:
            need(decimal_money(row[field],field) == weekly[period][field], f"Не сходится неделя: {field}")
    need(weeks == set(weekly), "Неполная недельная агрегация")

    summary = data["summary"]
    keys(summary, (*MONEY,"seller_expenses","profit_after_seller_expenses","days","products","daily_product_rows"), "summary")
    for field in MONEY:
        need(decimal_money(summary[field],field) == totals[field], f"Не сходится итог: {field}")
    need(decimal_money(summary["seller_expenses"],"seller_expenses") == expenses, "Не сходятся расходы продавца")
    need(decimal_money(summary["profit_after_seller_expenses"],"profit_after_seller_expenses")
         == totals["profit_before_seller_overhead"] - expenses, "Не сходится итоговая прибыль")
    need([integer(summary[k],k) for k in ("days","products","daily_product_rows")] == [90,8,720], "Неверные счётчики итога")


def load_verified(path: Path = FIXTURE) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(EXPECTED_SIZE + 1)
    need(len(raw) == EXPECTED_SIZE and hashlib.sha256(raw).hexdigest() == EXPECTED_SHA256,
         "Размер или SHA-256 не соответствует утверждённому набору")
    data = json.loads(raw.decode("utf-8"), parse_constant=nonstandard_constant,
                      object_pairs_hook=object_without_duplicate_fields, parse_float=Decimal)
    validate(data)
    return data


def main() -> int:
    try:
        data = load_verified()
    except (ValueError, OSError) as exc:
        print(f"Демо-набор отклонён: {exc}")
        return 1
    print(f"Демо-набор подтверждён: {len(data)} разделов, 90 дней, 8 товаров, 13 недель.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

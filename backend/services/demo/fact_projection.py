"""Детерминированное разложение синтетического дня, без сессии БД и сети."""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_EVEN
from zoneinfo import ZoneInfo


CENT = Decimal("0.01")
ZERO = Decimal("0.00")
MOSCOW = ZoneInfo("Europe/Moscow")
REPORT_ID_START = 2_000_000_000
WEEKLY_REPORT_ID_START = 2_010_000_000
COMMERCIAL_FIELDS = {
    "net_sales_with_spp": "retail_amount",
    "net_sales_without_spp": "retail_price_with_disc_rub",
    "payout": "ppvz_for_pay",
}
FEE_FIELDS = {"wb_commission": "ppvz_sales_commission", "logistics": "delivery_rub", "storage": "storage_fee"}


@dataclass(frozen=True)
class DayFacts:
    orders: tuple[dict, ...]
    sales: tuple[dict, ...]
    reports: tuple[dict, ...]


def project_catalog(fixture: dict) -> tuple[dict, tuple[dict, ...]]:
    """Использовать проверенный набор: каталог и версии стоимостей без сети."""
    products = {row["demo_nm_id"]: row for row in fixture["products"]}
    catalog = {nm_id: {"nm_id": nm_id, "title": row["name"]} for nm_id, row in products.items()}
    costs = tuple(
        {
            "nm_id": row["demo_nm_id"],
            "effective_from": date.fromisoformat(row["effective_from"]),
            "cost_price": Decimal(row["cost_price"]),
            "seller_sku": products[row["demo_nm_id"]]["demo_sku"],
            "product_name": products[row["demo_nm_id"]]["name"],
            "currency": products[row["demo_nm_id"]]["currency"],
            "comment": None,
        }
        for row in fixture["cost_versions"]
    )
    return catalog, costs


def project_prices(fixture: dict) -> tuple[tuple[datetime, list[dict]], ...]:
    """Два наблюдения по московским датам, один синтетический размер на SKU."""
    products = {row["demo_nm_id"]: row for row in fixture["products"]}
    snapshots: dict[datetime, dict[int, dict]] = {}
    for row in fixture["price_snapshots"]:
        nm_id = row["demo_nm_id"]
        observed = datetime.combine(date.fromisoformat(row["changed_at"]), time(), MOSCOW)
        page = snapshots.setdefault(observed, {})
        if nm_id in page or nm_id not in products:
            raise ValueError("Повтор или неизвестный товар в истории демо-цен")
        product = products[nm_id]
        price, discount = Decimal(row["price"]), Decimal(row["discount_percent"])
        if not price.is_finite() or price <= ZERO or not ZERO <= discount <= 100:
            raise ValueError("Некорректная цена или скидка демо")
        net = (price * (100 - discount) / 100).quantize(CENT, rounding=ROUND_HALF_EVEN)
        page[nm_id] = {
            "nmID": nm_id, "vendorCode": product["demo_sku"], "currencyIsoCode4217": product["currency"],
            "discount": discount, "sizes": [{"sizeID": 1, "price": price, "discountedPrice": net}],
        }
    if len(products) != 8 or len(snapshots) != 2 or any(p.keys() != products.keys() for p in snapshots.values()):
        raise ValueError("Неполная история демо-цен")
    return tuple((at, [page[key] for key in sorted(page)]) for at, page in sorted(snapshots.items()))


def project_stock_history(fixture: dict) -> tuple[dict, ...]:
    """Сохранить только известные дату, товар и остаток на конец дня."""
    return tuple(
        {"snapshot_date": date.fromisoformat(row["date"]), "nm_id": row["demo_nm_id"], "stock_end": row["stock_end"]}
        for row in fixture["stock_snapshots"]
    )


def project_monthly_plans(fixture: dict) -> tuple[dict, ...]:
    """Денежные цели по месяцам без расчётных планов заказов или прибыли."""
    return tuple(
        {"month": date.fromisoformat(row["month"] + "-01"), "revenue_target": Decimal(row["revenue_target"])}
        for row in fixture["monthly_plans"]
    )


def project_seller_expenses(fixture: dict) -> tuple[dict, ...]:
    """Дословные категории и суммы; общие расходы не распределяются по SKU."""
    return tuple(
        {"date": date.fromisoformat(row["date"]), "category": row["type"], "amount": Decimal(row["amount"]),
         "currency": row["currency"], "nm_id": row["demo_nm_id"], "description": None}
        for row in fixture["seller_expenses"]
    )


def split_cents(amount: Decimal, count: int) -> tuple[Decimal, ...]:
    """Распределить точную сумму; остаток раздаётся первым позициям."""
    if not amount.is_finite() or amount != amount.quantize(CENT) or count < 0:
        raise ValueError("Невозможно разложить сумму на целые копейки")
    if not count:
        if amount:
            raise ValueError("Ненулевая сумма без операций")
        return ()
    cents = int(amount / CENT)
    share, remainder = divmod(abs(cents), count)
    sign = -1 if cents < 0 else 1
    return tuple(CENT * sign * (share + (i < remainder)) for i in range(count))


def _gross(net: Decimal, sold: int, returns: int) -> tuple[Decimal, Decimal]:
    if not sold:
        if net:
            raise ValueError("Торговый оборот при нулевых чистых продажах")
        return ZERO, ZERO
    if net < 0:
        raise ValueError("Отрицательный торговый оборот не поддерживается")
    refund = (net * returns / sold).quantize(CENT, rounding=ROUND_HALF_EVEN)
    return net + refund, -refund


def project_day(row: dict, sku: str, position: int) -> DayFacts:
    """Сформировать поля WbOrder, WbSale и WbRealizationReport для проверенной строки."""
    day = date.fromisoformat(row["date"])
    moment = datetime.combine(day, time(12), MOSCOW)
    nm_id = row["demo_nm_id"]
    ordered, shipped, returned = (row[k] for k in ("ordered_units", "shipped_units", "returned_units"))
    sold = row["sold_units_net"]
    if not (ordered >= shipped >= returned >= 0 and sold == shipped - returned):
        raise ValueError("Некорректное соотношение заказов, продаж и возвратов")
    prefix = f"{day:%Y%m%d}-{nm_id}"
    common = {"nm_id": nm_id, "supplier_article": sku, "last_change_date": moment}
    orders = tuple(
        {**common, "srid": f"DEMO-ORDER-{prefix}-{i}", "order_date": moment,
         "price_with_disc": money, "is_cancel": False}
        for i, money in enumerate(split_cents(Decimal(row["ordered_amount"]), ordered))
    )

    fees = {target: Decimal(row[source]) for source, target in FEE_FIELDS.items()}
    if any(v < 0 for v in fees.values()):
        raise ValueError("Отрицательное удержание не поддерживается")
    values = {target: Decimal(row[source]) for source, target in COMMERCIAL_FIELDS.items()}
    # На днях с нулевым нетто отрицательная выплата относится к удержаниям, не к продаже.
    noncommercial = not sold and bool(sum(fees.values()))
    if noncommercial and values["ppvz_for_pay"] != -sum(fees.values()):
        raise ValueError("Не сходится выплата без чистых продаж")
    gross = {
        field: _gross(ZERO if noncommercial and field == "ppvz_for_pay" else net, sold, returned)
        for field, net in values.items()
    }

    reports, sales = [], []
    base_id = REPORT_ID_START + position * 3
    if position < 0 or base_id + 2 >= 2**31:
        raise ValueError("Демо-ID вышел из выделенного диапазона")
    for kind, operation, count, rank in (("SALE", "Продажа", shipped, 0), ("RETURN", "Возврат", returned, 1)):
        amounts = {field: pair[rank] for field, pair in gross.items()}
        if not count:
            if any(amounts.values()):
                raise ValueError("Сумма при отсутствующей операции")
            continue
        reports.append({
            **amounts, "rrd_id": base_id + rank, "rr_dt": day, "nm_id": nm_id, "sa_name": sku,
            "supplier_oper_name": operation, "doc_type_name": operation, "quantity": count,
            "delivery_amount": count if rank == 0 else 0,
            **(fees if rank == 0 and not noncommercial else dict.fromkeys(fees, ZERO)),
        })
        parts = {
            field: split_cents(amounts[report_field], count)
            for field, report_field in (("finished_price", "retail_amount"),
                                         ("price_with_disc", "retail_price_with_disc_rub"),
                                         ("for_pay", "ppvz_for_pay"))
        }
        sales.extend(
            {**common, "sale_id": f"DEMO-{kind}-{prefix}-{i}", "sale_date": moment,
             **{field: amounts[i] for field, amounts in parts.items()}}
            for i in range(count)
        )
    if noncommercial:
        reports.append({
            "rrd_id": base_id + 2, "rr_dt": day, "nm_id": nm_id, "sa_name": sku,
            "supplier_oper_name": "Удержания без чистых продаж", "doc_type_name": "",
            "quantity": 0, "delivery_amount": 0, "retail_amount": ZERO,
            "retail_price_with_disc_rub": ZERO, "ppvz_for_pay": values["ppvz_for_pay"], **fees,
        })
    if any(sum((r[f] for r in reports), ZERO) != v for f, v in (values | fees).items()):
        raise ValueError("Не сходятся суточные денежные факты")
    return DayFacts(orders, tuple(sales), tuple(reports))


def weekly_report_id(day: date) -> int:
    """Отдельный синтетический namespace: ISO год и неделя, без WB-ID."""
    year, week, _ = day.isocalendar()
    return WEEKLY_REPORT_ID_START + year * 100 + week


def project_product_funnel(fixture: dict) -> tuple[dict, ...]:
    """Общая активность по карточкам, не воронка рекламной атрибуции."""
    products = {p["demo_nm_id"]: p for p in fixture["products"]}
    rows = []
    for day in fixture["daily_product_metrics"]:
        nm_id = day["demo_nm_id"]
        product = products[nm_id]
        rows.append({
            "nm_id": nm_id, "date": date.fromisoformat(day["date"]), "title": product["name"],
            "vendor_code": product["demo_sku"], "currency": product["currency"],
            "open_count": day["views"], "cart_count": day["cart_adds"],
            "order_count": day["ordered_units"], "order_sum": Decimal(day["ordered_amount"]),
            **dict.fromkeys(("buyout_count", "buyout_sum", "buyout_percent", "add_to_cart_conversion",
                            "cart_to_order_conversion", "add_to_wishlist_count")),
        })
    return tuple(rows)


def project_advertising_spend(fixture: dict) -> tuple[dict, ...]:
    """Только расходы по исходной связи «кампания → SKU»; не данные атрибуции."""
    products = {p["demo_nm_id"]: p for p in fixture["products"]}
    campaigns = {}
    campaign_ids = set()
    for campaign in fixture["campaigns"]:
        seed_id = 2_020_000_000 + int(campaign["campaign_id"].removeprefix("DEMO-ADS-"))
        campaign_ids.add(seed_id)
        for nm_id in campaign["product_ids"]:
            if nm_id in campaigns:
                raise ValueError("Товар демо-рекламы входит в несколько кампаний")
            campaigns[nm_id] = (seed_id, campaign["name"])
    if campaigns.keys() != products.keys() or len(campaign_ids) != 3:
        raise ValueError("Неполная карта демо-рекламы")
    rows = []
    for daily in fixture["daily_product_metrics"]:
        nm_id = daily["demo_nm_id"]
        seed_id, name = campaigns[nm_id]
        rows.append({
            "campaign_id": seed_id, "nm_id": nm_id, "date": date.fromisoformat(daily["date"]),
            "platform_type": 0, "currency": products[nm_id]["currency"],
            "product_name": products[nm_id]["name"], "company": name, "amount": Decimal(daily["advertising_spend"]),
            **dict.fromkeys(("views", "clicks", "ctr", "cpc", "added_to_cart", "orders", "canceled", "cr",
                            "shks", "orders_amount", "avg_position")),
        })
    return tuple(rows)


def project_weekly_summaries(fixture: dict) -> tuple[dict, ...]:
    """Утверждённые недельные суммы и реально покрытые даты, без нулей за неизвестное."""
    covered: dict[str, set[date]] = {}
    for daily in fixture["daily_product_metrics"]:
        day = date.fromisoformat(daily["date"])
        year, week, _ = day.isocalendar()
        covered.setdefault(f"{year}-W{week:02d}", set()).add(day)
    return tuple({
        "report_id": weekly_report_id(min(covered[row["period"]])),
        "date_from": min(covered[row["period"]]),
        "date_to": max(covered[row["period"]]),
        "currency": "RUB",
        "retail_amount_sum": Decimal(row["net_sales_with_spp"]),
        "for_pay_sum": Decimal(row["payout"]),
        "delivery_service_sum": Decimal(row["logistics"]),
        "paid_storage_sum": Decimal(row["storage"]),
        "demo_wb_commission_sum": Decimal(row["wb_commission"]),
        **dict.fromkeys(("avg_sale_percent", "paid_acceptance_sum", "deduction_sum", "penalty_sum",
                        "additional_payment_sum", "cashback_amount_sum", "cashback_discount_sum",
                        "cashback_commission_change_sum", "payment_schedule", "bank_payment_sum")),
    } for row in fixture["weekly_finance"])


def demo_financial_expectations(fixture: dict) -> tuple[Decimal, dict[str, Decimal]]:
    """Эталон закреплённого 90-дневного набора, не формула расчёта прибыли."""
    fields = {
        "sales_with_spp": "net_sales_with_spp", "sales_without_spp": "net_sales_without_spp",
        "ppvz_sales_commission": "wb_commission", "delivery_rub": "logistics", "storage_fee": "storage",
        "product_cost": "cogs", "advertising_cost": "advertising_spend", "ppvz_for_pay": "payout",
        "other_expenses": "seller_expenses",
    }
    expected = {key: Decimal(fixture["summary"][source]) for key, source in fields.items()}
    # Утверждённый DEMO-05 агрегат: в источнике округлены дневные строки, а в API — общая база.
    expected.update(tax=Decimal("755683.07"), profit=Decimal("3452289.08"))
    return Decimal(fixture["demo_seller"]["tax_rate"]), expected


def project_fixture(fixture: dict) -> tuple[DayFacts, ...]:
    skus = {row["demo_nm_id"]: row["demo_sku"] for row in fixture["products"]}
    daily = sorted(fixture["daily_product_metrics"], key=lambda row: (row["date"], row["demo_nm_id"]))
    return tuple(project_day(row, skus[row["demo_nm_id"]], position) for position, row in enumerate(daily))

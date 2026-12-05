"""Одноразовый импорт операционного среза демо только в тестовую PostgreSQL."""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid5

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

# The CLI does not import web routers; register the mapped User relations explicitly.
from models import tariffs_model  # noqa: F401
from models.demo_installation import DemoInstallation, DemoStockDaily
from models.manual_expense import ManualExpense
from models.monthly_revenue_plan import MonthlyRevenuePlan
from models.product_cost_price_history import ProductCostPriceHistory
from models.product_cost_price_model import ProductCostPrice
from models.tokens_model import APIToken, Marketplace
from models.users_model import User
from models.wb_advertising_stats import WbAdvertisingStats
from models.wb_finance_summary import WbFinanceReportSummary
from models.wb_operational import WbOrder, WbSale
from models.wb_price import WbPriceChange, WbPriceCurrent
from models.wb_product import WbProduct
from models.wb_report import WbRealizationReport
from models.wb_sales_funnel import WbSalesFunnelDaily
from models.wb_stock import WbStock
from services.cost_price_service import upsert_cost_prices
from services.dashboard.account_scope import DashboardAccountScope
from services.dashboard.financial_semantics import calculate_financial_metrics_scoped
from services.dashboard.monthly_plan_service import normalize_month, upsert_monthly_revenue_plan
from services.demo.fact_projection import DayFacts, weekly_report_id
from services.demo_provisioning import (
    SHOWCASE_EMAIL, SHOWCASE_FIXTURE_PERIOD, SHOWCASE_FIXTURE_SHA256, SHOWCASE_FIXTURE_VERSION,
    SHOWCASE_PHONE, provision_showcase,
)


from services.manual_expense_service import parse_expense_amount
from services.wb_price_service import PRICE_FIELDS, normalize_price_goods, save_price_snapshot
from services.wb_stock_service import save_stocks


# Stable transaction-wide lock for the one reserved showcase identity.
LOCK_KEY = 251_053_001
TABLES = (
    ("orders", WbOrder, "srid"),
    ("sales", WbSale, "sale_id"),
    ("reports", WbRealizationReport, "rrd_id"),
)


def require_test_target(url: URL, app_env: str) -> None:
    if (
        app_env != "test" or url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1"
        or not re.fullmatch(r"[a-z0-9_]+_test", url.database or "") or url.query
    ):
        raise ValueError("Разрешена только локальная PostgreSQL с тестовым именем БД и APP_ENV=test")


def _prepare(days: tuple[DayFacts, ...]) -> dict:
    projected = {}
    for kind, _, key in TABLES:
        rows = [row for day in days for row in getattr(day, kind)]
        by_key = {row[key]: row for row in rows}
        if len(by_key) != len(rows):
            raise ValueError("В проектируемых фактах есть повтор идентификатора")
        projected[kind] = by_key
    if len(days) != 720 or tuple(map(len, projected.values())) != (6089, 5743, 1214):
        raise ValueError("Неполный срез закреплённых демофактов")
    return projected


async def _write_table(session: AsyncSession, model, key, projected: dict, user_id, token_id) -> int:
    columns = sorted(set().union(*(row.keys() for row in projected.values())))
    selected = select(model.user_id, *(getattr(model, col) for col in columns)).where(model.token_id == token_id)
    defaults = dict.fromkeys(columns)

    def verify(existing):
        if len(existing) != len(projected):
            raise ValueError("Неполный импорт: существующие факты не перезаписываются")
        for actual in existing:
            expected = projected.get(actual[key])
            if actual["user_id"] != user_id or expected is None or any(
                actual[col] != expected.get(col) for col in columns
            ):
                raise ValueError("Существующие факты отличаются от проверенного набора")

    existing = (await session.execute(selected)).mappings().all()
    if existing:
        verify(existing)
        return 0
    stmt = insert(model).execution_options(render_nulls=True) if model in (WbFinanceReportSummary, WbAdvertisingStats, WbSalesFunnelDaily) else insert(model)
    await session.execute(stmt, [
        {**defaults, **row, "user_id": user_id, "token_id": token_id}
        for row in projected.values()
    ])
    verify((await session.execute(selected)).mappings().all())
    return len(projected)


async def _link_weekly_reports(session: AsyncSession, installation: DemoInstallation, reports: dict) -> None:
    """Дополнить только пустую связь у уже проверенных строк, не меняя деньги."""
    expected = {key: weekly_report_id(row["rr_dt"]) for key, row in reports.items()}
    if (len(set(expected.values())) != 13
            or any(not installation.period_from <= row["rr_dt"] <= installation.period_to for row in reports.values())):
        raise ValueError("Неполный недельный диапазон демодетализации")

    model = WbRealizationReport
    owned = (model.token_id == installation.token_id, model.user_id == installation.user_id)
    actual = dict((await session.execute(
        select(model.rrd_id, model.realization_report_id).where(*owned).with_for_update()
    )).tuples().all())
    if actual.keys() != expected.keys() or any(
        current is not None and current != expected[key] for key, current in actual.items()
    ):
        raise ValueError("Существующая недельная связь демодетализации отличается от проверенного набора")

    pending: dict[int, list[int]] = {}
    for key, current in actual.items():
        if current is None:
            pending.setdefault(expected[key], []).append(key)
    for report_id, keys in sorted(pending.items()):
        changed = await session.execute(update(model).where(
            *owned, model.rrd_id.in_(keys), model.realization_report_id.is_(None)
        ).values(realization_report_id=report_id))
        if changed.rowcount != len(keys):
            raise ValueError("Неполная запись недельной связи демодетализации")


async def _write_weekly_summaries(session: AsyncSession, installation: DemoInstallation, reports: dict, rows: tuple[dict, ...]) -> int:
    fields = {
        "retail_amount_sum": "retail_amount", "for_pay_sum": "ppvz_for_pay",
        "delivery_service_sum": "delivery_rub", "paid_storage_sum": "storage_fee",
        "demo_wb_commission_sum": "ppvz_sales_commission",
    }
    groups: dict[int, list[dict]] = {}
    for item in reports.values():
        groups.setdefault(weekly_report_id(item["rr_dt"]), []).append(item)
    expected = {row["report_id"]: row for row in rows}
    if len(rows) != len(expected) or expected.keys() != groups.keys():
        raise ValueError("Неполные недельные сводки демо")
    for report_id, row in expected.items():
        details = groups[report_id]
        if (min(item["rr_dt"] for item in details) != row["date_from"]
                or max(item["rr_dt"] for item in details) != row["date_to"]
                or any(sum(item[source] for item in details) != row[field] for field, source in fields.items())):
            raise ValueError("Недельная сводка не сходится с демодетализацией")
    return await _write_table(session, WbFinanceReportSummary, "report_id", expected, installation.user_id, installation.token_id)


async def _write_costs(session: AsyncSession, user_id, catalog: dict, costs: tuple[dict, ...]) -> dict[str, int]:
    versions = {(row["nm_id"], row["effective_from"]): row for row in costs}
    latest = {row["nm_id"]: row for row in sorted(costs, key=lambda row: row["effective_from"])}
    if (
        len(catalog) != 8 or len(costs) != 16 or len(versions) != 16
        or catalog.keys() != latest.keys()
        or any(sum(key[0] == nm_id for key in versions) != 2 for nm_id in catalog)
    ):
        raise ValueError("Неполный каталог или история себестоимости демо")

    async def read(model):
        columns = tuple(costs[0])
        return (await session.execute(
            select(*(getattr(model, col) for col in columns)).where(model.user_id == user_id)
        )).mappings().all()

    def verify(history, snapshots):
        from_history = {(row["nm_id"], row["effective_from"]): dict(row) for row in history}
        from_snapshots = {row["nm_id"]: dict(row) for row in snapshots}
        if (
            len(history) != len(versions) or len(snapshots) != len(latest)
            or from_history != versions or from_snapshots != latest
        ):
            raise ValueError("Существующая себестоимость отличается от проверенного набора")

    history, snapshots = await read(ProductCostPriceHistory), await read(ProductCostPrice)
    if history or snapshots:
        verify(history, snapshots)
        return {"cost_versions": 0, "current_costs": 0}

    await upsert_cost_prices(session, user_id, list(costs))
    verify(await read(ProductCostPriceHistory), await read(ProductCostPrice))
    return {"cost_versions": len(versions), "current_costs": len(latest)}


async def _write_prices(session: AsyncSession, user_id, token_id, catalog: dict, prices) -> dict[str, int]:
    if len(prices) != 2 or prices[0][0] >= prices[1][0]:
        raise ValueError("История демо-цен должна содержать два последовательных наблюдения")
    (old_at, old_items), (new_at, new_items) = prices
    old, new = map(normalize_price_goods, (old_items, new_items))

    def key(row):
        return row["nm_id"], row["size_id"]

    old_by_key = {key(row): row for row in old}
    keys = {(nm_id, 1) for nm_id in catalog}
    if len(old) != 8 or len(new) != 8 or old_by_key.keys() != keys or {key(row) for row in new} != keys:
        raise ValueError("Неполная история демо-цен")
    if any(all(old_by_key[key(row)][f] == row[f] for f in PRICE_FIELDS) for row in new):
        raise ValueError("В истории демо-цен ожидается фактическое изменение на каждом товаре")

    identity = {"user_id": user_id, "token_id": token_id}
    current = {key(row): row | identity | {"observed_at": new_at} for row in new}
    changes = {
        key(row): identity | {
            field: row[field] for field in ("nm_id", "size_id", "vendor_code", "tech_size_name", "currency", *PRICE_FIELDS)
        } | {f"previous_{field}": old_by_key[key(row)][field] for field in PRICE_FIELDS}
        | {"previous_observed_at": old_at, "changed_at": new_at}
        for row in new
    }

    async def read(model, expected):
        columns = tuple(next(iter(expected.values())))
        return (await session.execute(
            select(*(getattr(model, col) for col in columns)).where(model.token_id == token_id)
        )).mappings().all()

    def verify(rows, expected):
        if len(rows) != len(expected) or {key(row): dict(row) for row in rows} != expected:
            raise ValueError("Существующая история демо-цен отличается от проверенного набора")

    actual_current = await read(WbPriceCurrent, current)
    actual_changes = await read(WbPriceChange, changes)
    if actual_current or actual_changes:
        verify(actual_current, current)
        verify(actual_changes, changes)
        return {"current_prices": 0, "price_changes": 0}

    for (at, items), expected in zip(prices, ((8, 0), (8, 8)), strict=True):
        if await save_price_snapshot(session, **identity, items=items, observed_at=at) != expected:
            raise ValueError("Неполная запись истории демо-цен")
    verify(await read(WbPriceCurrent, current), current)
    verify(await read(WbPriceChange, changes), changes)
    return {"current_prices": len(current), "price_changes": len(changes)}


async def _write_stock_history(
    session: AsyncSession, installation: DemoInstallation, catalog: dict, rows: tuple[dict, ...],
) -> int:
    days = (installation.period_to - installation.period_from).days + 1
    keys = {(installation.period_from + timedelta(days=offset), nm_id)
            for offset in range(days) for nm_id in catalog}
    expected = {(row["snapshot_date"], row["nm_id"]): row["stock_end"] for row in rows}
    if (len(rows) != 720 or len(expected) != len(rows) or expected.keys() != keys
            or any(type(value) is not int or value < 0 for value in expected.values())):
        raise ValueError("Неполная или некорректная история демо-остатков")

    model = DemoStockDaily
    query = select(model.snapshot_date, model.nm_id, model.stock_end).where(model.installation_id == installation.id)

    async def read():
        return {(day, nm_id): amount for day, nm_id, amount in (await session.execute(query)).all()}

    def verify(actual):
        if actual != expected:
            raise ValueError("Существующая история демо-остатков отличается от проверенного набора")

    actual = await read()
    if actual:
        verify(actual)
        return 0
    await session.execute(insert(model), [
        {"installation_id": installation.id, "snapshot_date": day, "nm_id": nm_id, "stock_end": amount}
        for (day, nm_id), amount in expected.items()
    ])
    verify(await read())
    return len(expected)


async def _write_current_stock(session: AsyncSession, installation: DemoInstallation) -> int:
    daily = DemoStockDaily
    latest = (await session.execute(select(daily.nm_id, daily.stock_end).where(
        daily.installation_id == installation.id, daily.snapshot_date == installation.period_to,
    ).order_by(daily.nm_id))).all()
    if len(latest) != 8:
        raise ValueError("Неполный последний снимок демо-остатков")

    model = WbStock
    # Идентификаторы склада и размера нужны только как технический ключ отдельного демо-кабинета.
    demo_bucket = 1
    warehouse_label = "Демо — склад"
    expected = {(nm_id, demo_bucket, demo_bucket, warehouse_label, stock_end) for nm_id, stock_end in latest}
    query = select(
        model.nm_id, model.chrt_id, model.warehouse_id, model.warehouse_name, model.quantity,
        model.user_id, model.region_name, model.in_way_to_client, model.in_way_from_client,
        model.price, model.last_change_date,
    ).where(model.token_id == installation.token_id)

    def verify(rows):
        if (len(rows) != len(expected) or {tuple(row[:5]) for row in rows} != expected
                or any(row.user_id != installation.user_id or any(v is not None for v in row[6:]) for row in rows)):
            raise ValueError("Текущие демо-остатки отличаются от проверенного набора")

    actual = (await session.execute(query)).all()
    if actual:
        verify(actual)
        return 0
    await save_stocks(session, installation.user_id, installation.token_id, [
        {"nmId": nm_id, "chrtId": demo_bucket, "warehouseId": demo_bucket,
         "warehouseName": warehouse_label, "quantity": stock_end}
        for nm_id, stock_end in latest
    ], preserve_unknown_transit=True)
    verify((await session.execute(query)).all())
    return len(expected)


async def _write_monthly_plans(
    session: AsyncSession, installation: DemoInstallation, rows: tuple[dict, ...],
) -> int:
    days = (installation.period_to - installation.period_from).days + 1
    months = {normalize_month(installation.period_from + timedelta(days=i)) for i in range(days)}
    expected = {row["month"]: row["revenue_target"] for row in rows}
    if (len(rows) != 4 or len(expected) != len(rows) or expected.keys() != months
            or any(not isinstance(value, Decimal) or not value.is_finite() or value <= 0
                   for value in expected.values())):
        raise ValueError("Неполный или некорректный набор месячных демо-планов")

    model = MonthlyRevenuePlan
    query = select(model.user_id, model.month, model.revenue_target).where(model.token_id == installation.token_id)

    async def read():
        return (await session.execute(query)).all()

    def verify(actual):
        if (len(actual) != len(expected) or {row.month: row.revenue_target for row in actual} != expected
                or any(row.user_id != installation.user_id for row in actual)):
            raise ValueError("Существующие месячные демо-планы отличаются от проверенного набора")

    actual = await read()
    if actual:
        verify(actual)
        return 0
    for month, target in sorted(expected.items()):
        await upsert_monthly_revenue_plan(
            session, user_id=installation.user_id, token_id=installation.token_id,
            month=month, revenue_target=target, commit=False,
        )
    verify(await read())
    return len(expected)


async def _write_seller_expenses(
    session: AsyncSession, installation: DemoInstallation, catalog: dict, rows: tuple[dict, ...],
) -> int:
    if len(rows) != 9:
        raise ValueError("Неполный набор расходов демопродавца")
    expected = {}
    for position, row in enumerate(rows):
        if (row["currency"] != "RUB" or not 1 <= len(row["category"]) <= 100
                or not installation.period_from <= row["date"] <= installation.period_to
                or (row["nm_id"] is not None and row["nm_id"] not in catalog)
                or row["description"] is not None or parse_expense_amount(row["amount"]) != row["amount"]):
            raise ValueError("Некорректный расход демопродавца")
        # Порядок строк зафиксирован хэшем набора; ключ ограничен демо-кабинетом.
        key = uuid5(installation.token_id, f"showcase-expense:{installation.fixture_sha256}:{position}")
        expected[key] = row | {"id": key}
    return await _write_table(session, ManualExpense, "id", expected, installation.user_id, installation.token_id)


async def _write_advertising_spend(session: AsyncSession, installation: DemoInstallation, catalog: dict, rows: tuple[dict, ...]) -> int:
    days = (installation.period_to - installation.period_from).days + 1
    keys = {(installation.period_from + timedelta(days=offset), nm_id) for offset in range(days) for nm_id in catalog}
    if (len(rows) != len(keys) or {(r["date"], r["nm_id"]) for r in rows} != keys
            or any(r["currency"] != "RUB" or not r["amount"].is_finite()
                   or not 0 <= r["amount"] < Decimal("1e13") or r["amount"].quantize(Decimal("0.01")) != r["amount"]
                   for r in rows)):
        raise ValueError("Неполные или некорректные расходы демо-рекламы")
    expected = {}
    for row in rows:
        key = uuid5(installation.token_id, f'demo-ad-spend:{row["date"]}:{row["nm_id"]}:{row["campaign_id"]}')
        expected[key] = row | {"id": key}
    return await _write_table(session, WbAdvertisingStats, "id", expected, installation.user_id, installation.token_id)


async def _write_product_funnel(session: AsyncSession, installation: DemoInstallation, catalog: dict, rows: tuple[dict, ...]) -> int:
    days = (installation.period_to - installation.period_from).days + 1
    keys = {(installation.period_from + timedelta(days=offset), nm_id) for offset in range(days) for nm_id in catalog}
    if (len(rows) != len(keys) or {(r["date"], r["nm_id"]) for r in rows} != keys
            or any(r["currency"] != "RUB" or not r["order_sum"].is_finite()
                   or r["order_sum"] < 0 or r["order_sum"].quantize(Decimal("0.01")) != r["order_sum"]
                   or any(type(r[k]) is not int or r[k] < 0 for k in ("open_count", "cart_count", "order_count"))
                   for r in rows)):
        raise ValueError("Неполная или некорректная воронка карточек демо")
    expected = {}
    for row in rows:
        key = uuid5(installation.token_id, f'demo-product-funnel:{row["date"]}:{row["nm_id"]}')
        expected[key] = row | {"id": key}
    return await _write_table(session, WbSalesFunnelDaily, "id", expected, installation.user_id, installation.token_id)


async def _verify_financial_readback(session: AsyncSession, installation: DemoInstallation, expected: dict[str, Decimal]) -> None:
    result = await calculate_financial_metrics_scoped(
        session, installation.user_id, installation.period_from, installation.period_to,
        DashboardAccountScope((installation.token_id,), synthetic_demo=True),
    )
    if not result.profit_complete or len(result.metrics.index) != 9 or not expected.keys() <= set(result.metrics.columns):
        raise ValueError("Неполная финансовая сверка демо")
    aggregate = result.metrics.iloc[0]
    differences = [field for field, value in expected.items() if Decimal(str(aggregate[field])) != value]
    if differences:
        raise ValueError("Финансовая сверка демо не сошлась: " + ", ".join(sorted(differences)))


async def import_test_facts(
    url: URL, *, app_env: str, days: tuple[DayFacts, ...], catalog: dict, costs: tuple[dict, ...],
    prices: tuple[tuple[datetime, list[dict]], ...], stock: tuple[dict, ...],
    plans: tuple[dict, ...], expenses: tuple[dict, ...], weekly: tuple[dict, ...], advertising: tuple[dict, ...], funnel: tuple[dict, ...],
    financial: tuple[Decimal, dict[str, Decimal]],
) -> dict[str, int]:
    """Блокирует конкурирующий запуск, проверяет владельца и пишет всё либо ничего."""
    require_test_target(url, app_env)
    projected = _prepare(days)
    rate, expected = financial
    if not rate.is_finite() or not 0 <= rate <= 1 or not expected:
        raise ValueError("Некорректный эталон финансов демо")
    engine = create_async_engine(url, hide_parameters=True, connect_args={"timeout": 5, "command_timeout": 60})
    try:
        async with AsyncSession(engine) as session, session.begin():
            actual_db = await session.scalar(select(func.current_database()))
            if actual_db != url.database:
                raise ValueError("Подключена не та тестовая база")
            await session.execute(select(func.pg_advisory_xact_lock(LOCK_KEY)))
            installation = await provision_showcase(
                session, fixture_version=SHOWCASE_FIXTURE_VERSION, fixture_sha256=SHOWCASE_FIXTURE_SHA256,
                period_from=SHOWCASE_FIXTURE_PERIOD[0], period_to=SHOWCASE_FIXTURE_PERIOD[1],
            )
            account = await session.get(User, installation.user_id)
            token = await session.get(APIToken, installation.token_id)
            if (
                installation.state != "installing"
                or account is None or account.account_kind != "showcase_demo"
                or account.email != SHOWCASE_EMAIL or account.phone != SHOWCASE_PHONE
                or account.is_active or account.is_staff
                or token is None or token.user_id != account.id or token.marketplace != Marketplace.WILDBERRIES
                or token.data_origin != "synthetic_demo" or token.token_type != "demo_fixture"
                or token.is_active or not token.is_revoked or token.encrypted_token is not None
            ):
                raise ValueError("Изменения разрешены только для отключённой непубличной демоустановки")
            account.tax_rate = float(rate)
            counts = {
                kind: await _write_table(session, model, key, projected[kind], account.id, token.id)
                for kind, model, key in TABLES
            }
            await _link_weekly_reports(session, installation, projected["reports"])
            counts["products"] = await _write_table(session, WbProduct, "nm_id", catalog, account.id, token.id)
            counts.update(await _write_costs(session, account.id, catalog, costs))
            counts.update(await _write_prices(session, account.id, token.id, catalog, prices))
            counts["stock_history"] = await _write_stock_history(session, installation, catalog, stock)
            counts["current_stock"] = await _write_current_stock(session, installation)
            counts["monthly_plans"] = await _write_monthly_plans(session, installation, plans)
            counts["seller_expenses"] = await _write_seller_expenses(session, installation, catalog, expenses)
            counts["weekly_summaries"] = await _write_weekly_summaries(session, installation, projected["reports"], weekly)
            counts["advertising_spend"] = await _write_advertising_spend(session, installation, catalog, advertising)
            counts["product_funnel"] = await _write_product_funnel(session, installation, catalog, funnel)
            await _verify_financial_readback(session, installation, expected)
            return counts
    finally:
        await engine.dispose()

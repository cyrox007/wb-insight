"""Офлайн-проверка и тестовый импорт синтетических фактов WB Insight (#251)."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from ops.acceptance.demo_fixture import EXPECTED_SHA256, load_verified


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-test", action="store_true", help="Запись только в локальную тестовую БД")
    args = parser.parse_args()
    if os.environ.get("ALLOW_DEMO_SEED") != "true":
        parser.exit(2, "Команда требует ALLOW_DEMO_SEED=true.\n")
    if args.expected_sha != EXPECTED_SHA256:
        parser.exit(2, "Ожидаемый SHA-256 не совпадает с закреплённым набором.\n")
    try:
        # Import using the normal backend module path, but do not load database configuration.
        from services.demo.fact_projection import project_catalog, project_fixture, project_prices, project_stock_history, project_monthly_plans, project_seller_expenses, project_weekly_summaries, project_advertising_spend, project_product_funnel, demo_financial_expectations

        fixture = load_verified(args.fixture)
        days = project_fixture(fixture)
        catalog, costs = project_catalog(fixture)
        prices = project_prices(fixture)
        stock = project_stock_history(fixture)
        plans = project_monthly_plans(fixture)
        expenses = project_seller_expenses(fixture)
        weekly = project_weekly_summaries(fixture)
        advertising = project_advertising_spend(fixture)
        funnel = project_product_funnel(fixture)
        financial = demo_financial_expectations(fixture)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Демо-набор отклонён: {error}.\n")
    counts = {kind: sum(len(getattr(day, kind)) for day in days) for kind in ("orders", "sales", "reports")}
    counts.update(products=len(catalog), cost_versions=len(costs), current_costs=len(catalog),
                  current_prices=len(prices[-1][1]), price_changes=len(prices[-1][1]), stock_history=len(stock),
                  current_stock=len(catalog), monthly_plans=len(plans), seller_expenses=len(expenses), weekly_summaries=len(weekly), advertising_spend=len(advertising), product_funnel=len(funnel))
    if args.apply_test:
        if os.environ.get("APP_ENV") != "test":
            parser.exit(2, "Для записи требуется APP_ENV=test.\n")
        from sqlalchemy.engine import URL
        from sqlalchemy.exc import SQLAlchemyError

        from services.demo.fact_import import import_test_facts
        from settings import config

        try:
            url = URL.create("postgresql+asyncpg", username=config.DB_USER, password=config.DB_PASSWORD,
                             host=config.DB_HOST, port=int(config.DB_PORT), database=config.DB_NAME)
            inserted = asyncio.run(import_test_facts(url, app_env=config.APP_ENV, days=days, catalog=catalog, costs=costs, prices=prices, stock=stock, plans=plans, expenses=expenses, weekly=weekly, advertising=advertising, funnel=funnel, financial=financial))
        except ValueError as error:
            parser.exit(1, f"Демо-импорт отклонён: {error}.\n")
        except SQLAlchemyError:
            parser.exit(1, "Ошибка тестовой базы; изменения не зафиксированы.\n")
        print(json.dumps({"mode": "apply-test", "sha256": EXPECTED_SHA256,
                          "inserted_rows": inserted, "financial_readback": "verified", "installation_state": "installing"}, ensure_ascii=False))
        return 0
    print(json.dumps({"mode": "dry-run", "sha256": EXPECTED_SHA256, "daily_rows": len(days),
                      "projected_rows": counts, "db_writes": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

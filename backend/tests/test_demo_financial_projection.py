"""Полный синтетический период через фактический финансовый расчёт, без БД."""

from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from models.wb_operational import WbOrder, WbSale
from models.wb_report import WbRealizationReport
from services.dashboard.financial_semantics import reports_to_financial_frame
from services.dashboard.unit_economy_metrics import UnitEconomyMetricsService
from services.demo.fact_projection import project_fixture
from services.demo_provisioning import SHOWCASE_FIXTURE_SHA256


def test_projected_fixture_matches_canonical_financial_metrics():
    root = Path(__file__).resolve().parents[2]
    raw = (root / "fixtures/demo/wb_insight_demo_fixture_2026.json").read_bytes()
    assert sha256(raw).hexdigest() == SHOWCASE_FIXTURE_SHA256
    fixture = json.loads(raw)
    costs = {}
    for item in fixture["cost_versions"]:
        costs.setdefault(item["demo_nm_id"], []).append(
            (date.fromisoformat(item["effective_from"]), Decimal(item["cost_price"]))
        )
    ads = {}
    for item in fixture["daily_product_metrics"]:
        nm_id = item["demo_nm_id"]
        ads[nm_id] = ads.get(nm_id, Decimal(0)) + Decimal(item["advertising_spend"])
    days = project_fixture(fixture)
    facts = []
    for day in days:
        for record in day.orders:
            WbOrder(**record)
        for record in day.sales:
            WbSale(**record)
        for record in day.reports:
            report = WbRealizationReport(**record)
            applicable = max((k for k in costs[report.nm_id] if k[0] <= report.rr_dt), default=None)
            assert applicable is not None
            facts.append((report, SimpleNamespace(cost_price=applicable[1])))

    results = UnitEconomyMetricsService(
        Decimal(fixture["demo_seller"]["tax_rate"])
    ).calculate_all_metrics(
        reports_to_financial_frame(facts),
        advertising_costs_map=ads,
        manual_expenses_total=Decimal(fixture["summary"]["seller_expenses"]),
    )
    aggregate = results.iloc[0]
    assert len(results) == 9
    for actual, expected in {
        "sales_with_spp": "net_sales_with_spp", "sales_without_spp": "net_sales_without_spp",
        "ppvz_for_pay": "payout", "ppvz_sales_commission": "wb_commission",
        "delivery_rub": "logistics", "storage_fee": "storage", "product_cost": "cogs",
    }.items():
        assert Decimal(str(aggregate[actual])) == Decimal(fixture["summary"][expected]), actual
    assert Decimal(str(aggregate["tax"])) == Decimal("755683.07")
    assert Decimal(str(aggregate["profit"])) == Decimal("3452289.08")
    assert Decimal(str(aggregate["profit"])) - Decimal(fixture["summary"]["profit_after_seller_expenses"]) == Decimal("0.06")

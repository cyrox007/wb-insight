"""Проверка валидатора синтетического набора без сети и БД."""
from copy import deepcopy
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ops.acceptance.demo_fixture import EXPECTED_SHA256, FIXTURE, load_verified, validate
from services.demo.fact_projection import project_day, project_fixture, split_cents


class DemoFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load_verified()

    def test_exact_bytes_and_actual_sections(self):
        self.assertEqual(len(self.fixture), 12)
        self.assertEqual(len(self.fixture["weekly_finance"]), 13)
        self.assertEqual(len(self.fixture["daily_product_metrics"]), 720)

    def test_exact_day_quantities_amounts_and_stable_ids(self):
        facts = project_fixture(self.fixture)
        self.assertEqual(facts, project_fixture({
            **self.fixture, "daily_product_metrics": self.fixture["daily_product_metrics"][::-1]
        }))
        daily = sorted(self.fixture["daily_product_metrics"], key=lambda r: (r["date"], r["demo_nm_id"]))
        for row, day in zip(daily, facts, strict=True):
            with self.subTest(date=row["date"], sku=row["demo_nm_id"]):
                self.assertEqual(len(day.orders), row["ordered_units"])
                self.assertEqual(sum(r["price_with_disc"] for r in day.orders), Decimal(row["ordered_amount"]))
                self.assertEqual(len(day.sales), row["shipped_units"] + row["returned_units"])
                self.assertEqual(sum(r["sale_id"].startswith("DEMO-RETURN-") for r in day.sales),
                                 row["returned_units"])
                self.assertEqual(sum(r["for_pay"] for r in day.sales),
                    Decimal(row["payout"]) if row["sold_units_net"] else 0)
                for key, field in (("payout", "ppvz_for_pay"), ("net_sales_with_spp", "retail_amount"),
                                   ("net_sales_without_spp", "retail_price_with_disc_rub"),
                                   ("wb_commission", "ppvz_sales_commission"), ("logistics", "delivery_rub"),
                                   ("storage", "storage_fee")):
                    self.assertEqual(sum(r[field] for r in day.reports), Decimal(row[key]))
        for kind, field in (("orders", "srid"), ("sales", "sale_id"), ("reports", "rrd_id")):
            ids = [r[field] for d in facts for r in getattr(d, kind)]
            self.assertEqual(len(ids), len(set(ids)))
        fees = [r for d in facts for r in d.reports if r["supplier_oper_name"] == "Удержания без чистых продаж"]
        self.assertEqual(len(fees), 75)
        self.assertEqual(sum(r["ppvz_for_pay"] for r in fees), Decimal("-18607.24"))
        self.assertTrue(all(not r["retail_amount"] and not r["quantity"] for r in fees))

    def test_invalid_operation_and_split_rejected(self):
        self.assertEqual(split_cents(Decimal("-0.01"), 3), (Decimal("-0.01"), Decimal(0), Decimal(0)))
        self.assertEqual(split_cents(Decimal("0.01"), 3), (Decimal("0.01"), Decimal(0), Decimal(0)))
        for amount, n in (("0.01", 0), ("0.001", 2), ("NaN", 1), ("0.01", -1)):
            with self.assertRaises(ValueError):
                split_cents(Decimal(amount), n)
        day = self.fixture["daily_product_metrics"][0]
        with self.assertRaisesRegex(ValueError, "соотношение"):
            project_day({**day, "ordered_units": -1}, "DEMO-SKU", 0)

    def test_dry_run_requires_explicit_consent_and_hash(self):
        command = [sys.executable, "-m", "ops.seed_demo", "--dry-run", "--fixture", str(FIXTURE),
                   "--expected-sha", EXPECTED_SHA256]
        env = dict(os.environ, ALLOW_DEMO_SEED="false", PYTHONPATH="backend")
        self.assertEqual(subprocess.run(command, env=env, capture_output=True).returncode, 2)
        env["ALLOW_DEMO_SEED"] = "true"
        self.assertEqual(subprocess.run([*command[:-1], "0" * 64], env=env, capture_output=True).returncode, 2)
        result = subprocess.run(command, env=env, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout)["projected_rows"], {
            "orders": 6089, "sales": 5743, "reports": 1214,
            "products": 8, "cost_versions": 16, "current_costs": 8,
            "current_prices": 8, "price_changes": 8, "stock_history": 720, "current_stock": 8, "monthly_plans": 4, "seller_expenses": 9, "weekly_summaries": 13, "advertising_spend": 720, "product_funnel": 720,
        })
        self.assertEqual(json.loads(result.stdout)["db_writes"], 0)

    def test_file_tampering_is_rejected(self):
        with TemporaryDirectory() as work:
            modified = Path(work) / "changed.json"
            original = FIXTURE.read_bytes()
            # Валидный JSON того же размера, одна цифра изменена.
            modified.write_bytes(original.replace(b'18439873.30', b'18439873.31', 1))
            self.assertEqual(modified.stat().st_size, len(original))
            self.assertNotEqual(modified.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                load_verified(modified)

    def test_one_cent_and_duplicate_key_fail_semantic_validation(self):
        wrong = deepcopy(self.fixture)
        summary = wrong["summary"]
        summary["profit_after_seller_expenses"] = str(Decimal(summary["profit_after_seller_expenses"]) + Decimal("0.01"))
        with self.assertRaisesRegex(ValueError, "итоговая прибыль"):
            validate(wrong)
        wrong = deepcopy(self.fixture)
        wrong["daily_product_metrics"][1] = wrong["daily_product_metrics"][0]
        with self.assertRaisesRegex(ValueError, "Повтор ключа"):
            validate(wrong)

    def test_security_and_scope_fail_closed(self):
        for bad in ("contact@example.test", "Bearer SYNTHETIC-DEMO-NOT-A-KEY", "7701234567"):
            wrong = deepcopy(self.fixture)
            wrong["products"][0]["name"] = bad
            with self.assertRaisesRegex(ValueError, "чувствительный формат"):
                validate(wrong)
        wrong = deepcopy(self.fixture)
        wrong["products"][0]["demo_nm_id"] = 123456789
        with self.assertRaisesRegex(ValueError, "Неверный демо-ID"):
            validate(wrong)
        wrong = deepcopy(self.fixture)
        wrong["demo_seller"]["seller_id"] = "forbidden"
        with self.assertRaisesRegex(ValueError, "секрета"):
            validate(wrong)

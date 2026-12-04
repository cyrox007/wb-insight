"""Проверка валидатора синтетического набора без сети и БД."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ops.acceptance.demo_fixture import FIXTURE, load_verified, validate


class DemoFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load_verified()

    def test_exact_bytes_and_actual_sections(self):
        self.assertEqual(len(self.fixture), 12)
        self.assertEqual(len(self.fixture["weekly_finance"]), 13)
        self.assertEqual(len(self.fixture["daily_product_metrics"]), 720)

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

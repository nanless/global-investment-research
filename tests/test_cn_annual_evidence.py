import copy
import json
from pathlib import Path
import unittest
from scripts import cn_annual_evidence as cn


class MainlandAnnualTests(unittest.TestCase):
    def test_prior_year_must_not_replace_blank_or_non_currency(self):
        for text in (
            "基本每股收益（元/股）\n1.32",
            "稀释每股收益（元/股）\n—\n2.1",
            "稀释每股收益（港仙/股） 4",
        ):
            self.assertIsNone(cn.read_values(text))
        self.assertEqual(cn.read_values("稀释每股收\n益（元／股）\n-0.43\n0.71"), -0.43)

    def test_document_and_period_are_bound(self):
        d = cn.ROOT / cn.DIR
        blob = json.loads((d / "latest.json").read_bytes())["sha256"]
        saved = json.loads((d / (blob + ".json")).read_bytes())
        example = next(r for r in saved["rows"] if r["code"] == "600519")
        self.assertAlmostEqual(
            cn.evaluate({**saved, "rows": [example]})["a-share:600519"]["value"], 65.66
        )
        for field, bad in [
            ("header", "2024年 2025年"),
            ("first_numeric_cell", "1000"),
            ("value", 0),
            ("document_sha256", "invalid"),
            ("filed", "2035-01-01"),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                cn.evaluate({**saved, "rows": [{**example, field: bad}]})

    def test_extract_financial_metrics_detects_monetary_unit_and_scale(self):
        cases = [
            ("单位：元\n营业收入 174,144,060,000.00\n", "元", 1.0),
            ("单位：千元\n营业收入 174,144,060.00\n", "千元", 1e3),
            ("单位：人民币万元\n营业收入 17,414,406.00\n", "万元", 1e4),
            ("单位：百万元\n营业收入 174,144.06\n", "百万元", 1e6),
            ("营业收入(万元) 12,345.67\n", "万元", 1e4),
        ]
        for text, expected_unit, expected_scale in cases:
            with self.subTest(unit=expected_unit):
                m = cn.extract_financial_metrics(text)
                self.assertEqual(m["currency"], "CNY")
                self.assertEqual(m["monetary_unit"], expected_unit)
                self.assertEqual(m["unit_scale"], expected_scale)
                self.assertGreater(m["revenue"], 0.0)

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

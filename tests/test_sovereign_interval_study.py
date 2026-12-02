import math
from datetime import date, timedelta
from pathlib import Path
import unittest

from scripts import non_equity_page, sovereign_interval_study as study


class SovereignIntervalsTest(unittest.TestCase):
    def test_interval_score_uses_width_and_outside_distance(self):
        self.assertEqual(study.interval_score(0, -1, 2), 3)
        self.assertEqual(study.interval_score(-1, -1, 2), 3)
        self.assertEqual(study.interval_score(2.5, -1, 2), 8)
        self.assertEqual(study.interval_score(-2, -1, 2), 13)

    def test_training_is_matured_and_evaluation_windows_are_disjoint(self):
        values = {
            (date(2020, 1, 1) + timedelta(days=i)).isoformat(): 2 + 0.012 * i + 0.1 * math.sin(i / 3)
            for i in range(205)
        }
        original = study.rolling_intervals(values)
        self.assertEqual(len(original), 16)
        self.assertTrue(all(a["settled"] == b["origin"] for a, b in zip(original, original[1:])))
        ninth = original[8]
        future = {day: val + (0.40 if day > ninth["origin"] else 0) for day, val in values.items()}
        changed = study.rolling_intervals(future)
        for before, after in zip(original[:9], changed[:9]):
            self.assertEqual(before["scaled"], after["scaled"])
            self.assertEqual(before["empirical"], after["empirical"])
        self.assertAlmostEqual(changed[8]["actual_bp"] - ninth["actual_bp"], 40)
        self.assertEqual(study.rolling_intervals(dict.fromkeys(values, 1.0)), [])
        first = original[0]
        points = list(values.values())
        settled_changes = [(points[j + 5] - points[j]) * 100 for j in range(20, 120, 5)]
        for q, expected in zip((0.1, 0.9), first["empirical"]):
            self.assertAlmostEqual(study.quantile(settled_changes, q), expected)
        # A tenfold change in measurement unit scales each boundary and the loss equally.
        rescaled = study.rolling_intervals({k: v * 10 for k, v in values.items()})
        for key in ("empirical", "scaled"):
            self.assertAlmostEqual(rescaled[0][key][0], 10 * first[key][0])
            self.assertAlmostEqual(rescaled[0][key][1], 10 * first[key][1])

    def test_frozen_capture_recomputes_six_rates_and_reader_section(self):
        root = Path(__file__).resolve().parents[1]
        cutoff = "2026-12-02T18:33:00+08:00"
        result = study.read_report(root, cutoff)
        self.assertEqual(result["status"], "historical_reconstruction")
        self.assertEqual(result["input_manifest_sha256"], "df145eb2c7c20059b531bcf422f85a0dec24959094c3ca609c72c02a8c609ced")
        self.assertEqual({s["id"] for s in result["sources"]},
                         {"cn_2025_0", "cn_2025_1", "cn_2026_0", "cn_2026_1", "us_2025", "us_2026"})
        by_series = {row["series"]: row for row in result["rows"]}
        self.assertEqual(len(by_series), 6)
        self.assertEqual(by_series["cn_10Y"]["n"], 70)
        self.assertEqual(by_series["us_10Y"]["n"], 71)
        self.assertEqual(by_series["cn_10Y"]["scaled"]["mean_interval_score_bp"], 9.085)
        html = non_equity_page.market_rates({"rows": [], "sovereign_intervals": result})
        self.assertIn('id="sovereign-intervals"', html)
        self.assertIn("美国30年期国债", html)
        self.assertIn("当年的首次公布值可能不同", html)
        self.assertIn(result["sources"][0]["sha256"], html)
        self.assertNotIn('id="sovereign-intervals"', non_equity_page.market_rates({"rows": []}))


if __name__ == "__main__":
    unittest.main()

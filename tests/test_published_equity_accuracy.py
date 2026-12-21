import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import published_equity_accuracy as audit


class PublishedAccuracyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = json.loads((audit.ROOT / audit.INPUT).read_bytes())
        cls.report = audit.load_verified()

    def test_card_denominators_and_receipts(self):
        sums = self.report["scorecard_summary"]
        self.assertEqual((sums["total"], sums["due"], sums["pending"]), (24, 13, 11))
        self.assertEqual(
            sums["due"],
            sums["before_first_component"]
            + sums["partly_elapsed"]
            + sums["after_deadline"],
        )
        self.assertEqual(
            sums["editorial_scored"], sums["full"] + sums["partial"] + sums["failed"]
        )
        self.assertEqual(
            (sums["editorial_full_pct"], sums["editorial_including_partial_pct"]),
            (50, 91.67),
        )
        # A later edition explicitly withdrew this original check mark.
        untriggered = next(
            r for r in self.report["scorecard"] if r["source_label"] == "untriggered"
        )
        self.assertIn("✅", untriggered["first_evidence"]["label"])
        self.assertTrue(untriggered["due"])

    def test_focus_exposure_is_clustered_and_recomputable(self):
        sums = self.report["focus_summary"]
        self.assertEqual(
            (
                sums["rows"],
                sums["stocks"],
                sums["dates"],
                sums["matched_market_sessions"],
            ),
            (34, 23, 3, 6),
        )
        self.assertEqual(sums["base_outperformed"], 2)
        self.assertAlmostEqual(sums["equal_weight_mean_spread_pp"], -1.37625, places=4)
        self.assertEqual(
            (sums["groups"]["高危回避"]["up"], sums["groups"]["高危回避"]["n"]), (5, 8)
        )
        for session in self.report["focus_sessions"]:
            for row in session["rows"]:
                self.assertLess(
                    audit.instant(row["source"]["available_by"]),
                    audit.instant(session["opens_at"]),
                )
                self.assertAlmostEqual(
                    row["open_close_pct"],
                    audit.pct(row["bar"]["open"], row["bar"]["close"]),
                    places=4,
                )

    def test_post_open_amendment_cannot_be_scored_preopen(self):
        cases = {r["id"]: r for r in self.report["case_checks"]}
        opening = audit.instant("2026-11-27T09:30:00+08:00")
        self.assertGreater(
            audit.instant(cases["shenhua"]["source"]["available_by"]), opening
        )
        self.assertLess(
            audit.instant(cases["laopu"]["source"]["available_by"]), opening
        )
        runs = [{"completed_at": opening.isoformat(), "commit": "a"}]
        self.assertIsNone(audit.latest_before(runs, opening))

    def test_price_units_and_sources(self):
        cases = {r["id"]: r for r in self.report["case_checks"]}
        self.assertFalse(cases["xom"]["result"]["agrees_at_published_precision"])
        self.assertTrue(cases["cvx"]["result"]["agrees_at_published_precision"])
        self.assertAlmostEqual(cases["xom"]["result"]["actual_pct"], -0.0948)
        self.assertAlmostEqual(cases["cost"]["result"]["difference_usd"], -0.11)
        self.assertAlmostEqual(
            cases["laopu"]["result"]["dividend_gap_filled_pct"], 87.64846
        )
        self.assertFalse(cases["laopu"]["result"]["traded_below_reference"])
        self.assertAlmostEqual(
            cases["meituan-adjusted_profit"]["result"]["reported_cny_100m"], 18.50333
        )
        self.assertGreater(
            cases["us-energy-tech"]["result"]["first_minus_second_pp"], 1.5
        )
        self.assertLess(
            cases["hk-energy-finance"]["result"]["first_minus_second_pp"], 0
        )
        self.assertGreater(cases["cn-info-tech"]["result"]["first_minus_second_pp"], 6)

    def test_missing_suspended_and_mismatched_bars(self):
        session = next(r for r in self.inputs["focus_sessions"] if r["rows"])
        original = session["rows"][0]
        absent = copy.deepcopy(original)
        del absent["bar"]
        self.assertNotIn("open_close_pct", audit.bar_measures(absent, session["date"]))
        suspended = copy.deepcopy(original)
        suspended["bar"]["volume"] = 0
        self.assertNotIn(
            "open_close_pct", audit.bar_measures(suspended, session["date"])
        )
        with self.assertRaises(ValueError):
            audit.bar_measures(original, "2026-01-01")
        suspended["bar"]["volume"] = -1
        with self.assertRaises(ValueError):
            audit.bar_measures(suspended, session["date"])

    def test_independent_quotes_expose_additive_dividend_adjustment(self):
        q = audit.load_quote_check()
        summary = q["summary"]
        self.assertEqual(
            (summary["matched"], summary["missing"], summary["sign_changes"]),
            (34, 0, 0),
        )
        self.assertEqual(summary["all_three_within_tolerance"], 33)
        worst = summary["largest_differences"][0]
        self.assertEqual((worst["code"], worst["date"]), ("06181.HK", "2026-11-26"))
        self.assertEqual(summary["alternate_base_outperformed"], 2)
        self.assertAlmostEqual(summary["alternate_mean_spread_pp"], -1.39091)
        with self.assertRaises(ValueError):
            audit.compare_bars(self.inputs, q["observations"][:-1])

    def test_refuses_tampered_result_and_changed_frozen_input(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            audit.save(root, self.inputs)
            self.assertEqual(audit.load_verified(root), self.report)
            result = json.loads((root / audit.OUTPUT).read_bytes())
            result["case_checks"][0]["result"]["first_minus_second_pp"] = 0
            (root / audit.OUTPUT).write_bytes(audit.encode(result))
            with self.assertRaises(ValueError):
                audit.load_verified(root)
            with self.assertRaises(ValueError):
                audit.save(root, dict(self.inputs, edition="different"))

    def test_equity_accuracy_page_renders_murphy_calibration_svg_and_payoff_summary(self):
        from scripts import equity_accuracy_page, market_accuracy_audit

        saved = market_accuracy_audit.verify_saved_audit(audit.ROOT)
        html = equity_accuracy_page.murphy_calibration_section(audit.ROOT, saved)
        self.assertIn('id="murphy-calibration"', html)
        self.assertIn("<svg", html)
        self.assertIn('viewBox="0 0 540 310"', html)
        self.assertIn("可靠性误差 (Reliability)", html)
        self.assertIn("分辨率 (Resolution)", html)
        self.assertIn("基础不确定性 (Uncertainty)", html)
        self.assertIn("胜率与盈亏比矩阵", html)
        self.assertIn("盈亏比", html)
        self.assertIn("单次期望收益", html)
        self.assertNotIn("NaN", html)


if __name__ == "__main__":
    unittest.main()

from datetime import timedelta
import unittest

from scripts.providers import reit_distributable_history as history


class REITDistributableHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = history.load()
        cls.rows = {row["id"]: row for row in cls.case["records"]}

    def test_original_estimate_is_visible_before_target_but_audit_waits_for_release(self):
        before = history.replay(self.case, "2024-12-31T23:59:59+08:00")
        self.assertIn("initial-2025", {row["id"] for row in before["visible_records"]})
        self.assertEqual(before["comparison_by_period"], {})
        self.assertIsNone(before["audited_2025_reconciliation"])
        intraday = history.replay(self.case, "2026-03-31T23:59:59+08:00")
        self.assertNotIn("audited-annual", intraday["visible_source_ids"])
        first = history.replay(self.case, "2026-03-31T16:00:00+00:00")
        self.assertIn("audited-annual", first["visible_source_ids"])

    def test_real_project_receipt_prevents_prospective_credit(self):
        late = history.replay(self.case, "2026-04-01T00:00:00+08:00", clock="received")
        self.assertEqual(late["visible_records"], [])
        self.assertEqual(late["comparison_by_period"], {})
        last_receipt = max(history.instant(row["received_at"]) for row in self.case["sources"])
        results = history.replay(self.case, (last_receipt + timedelta(seconds=1)).isoformat(), clock="received")
        self.assertFalse(results["comparison_by_period"]["2025"]["project_received_estimate_before_period"])

    def test_compares_matching_consolidated_amount_and_same_units_only(self):
        projection = self.rows["initial-2025"]
        result = self.rows["actual-2025"]
        metrics = history.compare(projection, result)
        self.assertEqual(metrics["amount_gap_cny"], "2462884.97")
        self.assertEqual(metrics["estimate_cny_per_unit"], "0.15676360104")
        self.assertEqual(metrics["actual_cny_per_unit"], "0.16168937098")
        self.assertEqual(metrics["completion_pct"], "103.14")
        self.assertIsNone(history.compare(self.rows["initial-2024"], self.rows["actual-2024"]))
        self.assertIsNone(history.compare(self.rows["reprint-2025"], result))
        self.assertIsNone(history.compare(projection, self.rows["paid-calendar-2025"]))
        self.assertIsNone(history.compare(projection, {**result, "currency": "HKD"}))
        self.assertIsNone(history.compare({**projection, "currency": "HKD"}, {**result, "currency": "HKD"}))
        self.assertIsNone(history.compare(projection, {**result, "fund_units": 400_000_000}))

    def test_paid_amount_does_not_become_the_target_period_distributable_amount(self):
        result = history.replay(self.case, "2026-04-01T00:00:00+08:00")
        self.assertEqual(result["audited_2025_reconciliation"], {
            "distributable_bridge_total_cny": "80844685.49",
            "calendar_paid_bridge_total_cny": "56849997.39",
            "target_period_remaining_at_report_end_cny": "40844685.49",
        })
        self.assertEqual(result["comparison_by_period"]["2024"]["status"], "incompatible_period_or_basis")

    def test_as_of_cutoff_requires_explicit_timezone(self):
        with self.assertRaisesRegex(ValueError, "explicit timezone"):
            history.replay(self.case, "2026-03-31T12:00:00")


if __name__ == "__main__":
    unittest.main()

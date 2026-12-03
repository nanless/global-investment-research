from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import non_equity_page as page, sovereign_forward_experiment as experiment


ROOT = Path(__file__).resolve().parents[1]
FIRST = next((ROOT / experiment.DIRECTORY).glob("2026-12-03-*.json"))


class SovereignForwardExperimentTests(unittest.TestCase):
    def test_real_issued_curve_matches_archived_three_tenors(self):
        issued = json.loads(FIRST.read_bytes())
        self.assertEqual(experiment.issuance(ROOT, issued["registered_at"]), issued)
        self.assertEqual(issued["target_date"], "2026-12-03")
        self.assertEqual(issued["base_date"], "2026-12-02")
        self.assertEqual([r["id"] for r in issued["rows"]], list(experiment.TENORS))
        self.assertEqual([r["predicted_change_bp"]["five_changes"] for r in issued["rows"]], [-1, -0.8, -0.4])
        self.assertTrue(all(r["predicted_change_bp"]["curve_plus_news"] is None for r in issued["rows"]))
        self.assertTrue(all(r["training"]["last_training_outcome"] <= issued["base_date"] for r in issued["rows"]))
        with self.assertRaisesRegex(ValueError, "登记窗口已关闭"):
            experiment.issuance(ROOT, issued["window_start"])

    def test_training_archive_rejects_late_or_nonofficial_sources(self):
        clock = "2026-12-02T10:10:23+00:00"
        manifest = {"captured_at": clock, "sources": {"cn_2026": {
            "url": experiment.rates.CN_API + "?locale=cn_ZH", "received_at": clock,
        }}}
        at = datetime.fromisoformat("2026-12-03T03:46:25+08:00")
        experiment._verify_curve_sources(manifest, at)
        ref = manifest["sources"]["cn_2026"]
        ref["received_at"] = "2026-12-02T10:10:24+00:00"
        with self.assertRaisesRegex(ValueError, "来源或实收时点不符"):
            experiment._verify_curve_sources(manifest, at)
        ref["received_at"] = clock
        ref["url"] = "https://example.org/cbweb-mn/pgxh/historyQuery"
        with self.assertRaisesRegex(ValueError, "来源或实收时点不符"):
            experiment._verify_curve_sources(manifest, at)

    def test_actual_registration_cutoff_and_unavailable_result(self):
        issued = json.loads(FIRST.read_bytes())
        at = datetime.fromisoformat(issued["registered_at"])
        before = experiment.report(ROOT, (at - timedelta(microseconds=1)).isoformat())
        self.assertEqual(before["dates"], [])
        after = experiment.report(ROOT, at.isoformat())
        self.assertEqual(after["dates"], [{"target_date": issued["target_date"], "status": "等待正式终值"}])
        self.assertEqual(after["statistics"]["complete_days"], 0)
        self.assertIsNone(after["statistics"]["both_error_gates_pass"])

    def test_existing_model_outcome_collected_before_paired_registration_is_unusable(self):
        issued = json.loads(FIRST.read_bytes())
        settlements = []
        for row in issued["rows"]:
            settlements.append({
                "id": row["id"], "forecast": {"target_date": issued["target_date"]},
                "registration_sha256": issued["source_manifest_sha256"],
                "settlement": {"status": "已计分", "source_received_at": issued["source_captured_at"],
                               "actual_change": 0, "source_url": experiment.rates.CN_API,
                               "next_observed_date": issued["target_date"], "unit": "基点"},
            })
        with patch.object(experiment.rates, "forward_results", return_value={"rows": settlements}):
            observed = experiment.report(ROOT, issued["window_start"])
            self.assertEqual(observed["dates"][0]["status"], "等待正式终值")
            for item in settlements:
                item["settlement"]["source_received_at"] = "2026-12-03T17:29:59.999999+08:00"
            close = "2026-12-03T17:30:00+08:00"
            observed = experiment.report(ROOT, close)
            self.assertEqual(observed["statistics"]["complete_days"], 0)
            self.assertEqual(observed["dates"][0]["status"], "同口径条件未满足")
            for item in settlements:
                item["settlement"]["source_received_at"] = close
            for field, invalid in (("source_url", "https://example.com/curve"),
                                   ("next_observed_date", "2026-12-04"), ("unit", "%")):
                row = settlements[0]["settlement"]
                original = row[field]
                row[field] = invalid
                self.assertEqual(experiment.report(ROOT, close)["statistics"]["complete_days"], 0)
                row[field] = original
            observed = experiment.report(ROOT, close)
        self.assertEqual(observed["statistics"]["complete_days"], 1)
        self.assertEqual(observed["dates"][0]["mean_error_bp"]["unchanged"], 0)
        self.assertIsNone(observed["statistics"]["both_error_gates_pass"])

    def test_later_valid_refetch_uses_the_original_formal_issue(self):
        targets = {key: {"target_date": "2026-12-03"} for key in experiment.TENORS}
        first = {"frozen_forecasts": targets, "marker": "first"}
        later = {"frozen_forecasts": targets, "marker": "later"}
        self.assertEqual(experiment._matching_first_issue([("first", first), ("later", later)]), ("first", first))
        partial = {"frozen_forecasts": {experiment.TENORS[0]: targets[experiment.TENORS[0]]}}
        with self.assertRaisesRegex(ValueError, "原定首发回执不同"):
            experiment._matching_first_issue([("partial", partial), ("later", later)])

    def test_reader_view_reports_pending_observations_without_a_score(self):
        first = json.loads(FIRST.read_bytes())
        html = page.sovereign_experiment_section(experiment.report(ROOT, first["registered_at"]))
        self.assertIn('id="sovereign-experiment"', html)
        self.assertIn("2026-12-03", html)
        self.assertIn("等待正式终值", html)
        self.assertEqual(html.count("<td>待核</td>"), 3)

    def test_changed_prediction_fails_verification(self):
        issued = json.loads(FIRST.read_bytes())
        issued["rows"][0]["predicted_change_bp"]["curve_slope"] = 10
        with TemporaryDirectory() as folder:
            isolated = Path(folder)
            (isolated / FIRST.name).write_text(json.dumps(issued))
            with patch.object(experiment, "DIRECTORY", isolated):
                with self.assertRaisesRegex(ValueError, "无法复算"):
                    experiment.report(ROOT, issued["registered_at"])

    def test_pilot_and_holdout_use_separate_dates_and_both_comparisons(self):
        pilot = [{"unchanged": 1, "five_changes": 1, "curve_slope": 0.5}] * 20
        self.assertIsNone(experiment.score_days(pilot)["both_error_gates_pass"])
        held = [{"unchanged": 2, "five_changes": 2, "curve_slope": 1}] * 20
        self.assertTrue(experiment.score_days(pilot + held)["both_error_gates_pass"])
        below_baseline = [{"unchanged": 2, "five_changes": 0.1, "curve_slope": 1}] * 20
        self.assertFalse(experiment.score_days(pilot + below_baseline)["both_error_gates_pass"])


if __name__ == "__main__":
    unittest.main()

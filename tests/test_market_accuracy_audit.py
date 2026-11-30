import io
import json
import tempfile
import unittest
from unittest.mock import patch
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

from scripts import market_accuracy_audit as audit


class MarketAccuracyTests(unittest.TestCase):
    def setUp(self):
        self.dates = [
            (date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(260)
        ]
        self.prices = [
            100 + i * 0.08 + (i % 7) * 0.7 + (i % 17) * 0.07 for i in range(260)
        ]
        self.benchmark = [200 + i * 0.02 for i in range(260)]

    def test_training_only_counts_matured_labels_and_forecast_is_prefix_stable(self):
        for h in audit.HORIZONS:
            rows, _ = audit.origins(self.dates, self.prices, None, h)
            first = self.dates.index(rows[0]["origin"])
            self.assertEqual(first, audit.LOOKBACK + audit.WARMUP + h - 1)
            self.assertEqual(rows[0]["n_training"], audit.WARMUP)
            self.assertTrue(
                all(x["end"] <= y["origin"] for x, y in zip(rows, rows[1:]))
            )
            changed = self.prices.copy()
            for i in range(first + 1, len(changed)):
                changed[i] *= 1.7
            later, _ = audit.origins(self.dates, changed, None, h)
            for key in (
                "origin",
                "conditional_training",
                "n_training",
                "probability",
                "baseline_probability",
            ):
                self.assertEqual(later[0][key], rows[0][key])
            self.assertNotEqual(later[0]["realized_pct"], rows[0]["realized_pct"])

    def test_forecast_and_baseline_match_independent_counting_oracle(self):
        h = 5
        rows, _ = audit.origins(self.dates, self.prices, self.benchmark, h)
        for sample in rows[::5]:
            i = self.dates.index(sample["origin"])

            def rising(a, b):
                return (
                    self.prices[b] / self.prices[a]
                    - self.benchmark[b] / self.benchmark[a]
                    > 1e-12
                )

            eligible = range(audit.LOOKBACK, i - h + 1)
            condition = [
                k
                for k in eligible
                if rising(k - audit.LOOKBACK, k) == rising(i - audit.LOOKBACK, i)
            ]

            def estimate(group):
                return (1 + sum(rising(k, k + h) for k in group)) / (len(group) + 2)

            self.assertEqual(sample["n_training"], len(eligible))
            self.assertEqual(sample["baseline_probability"], estimate(eligible))
            self.assertEqual(
                sample["probability"],
                estimate(
                    condition if len(condition) >= audit.MIN_CONDITION else eligible
                ),
            )

    def test_missing_session_does_not_extend_or_reschedule_test_windows(self):
        rows, _ = audit.origins(self.dates, self.prices, self.benchmark, 5)
        prices = self.prices.copy()
        missing = self.dates.index(rows[10]["origin"]) + 1
        prices[missing] = None
        cut, skipped = audit.origins(self.dates, prices, self.benchmark, 5)
        self.assertGreater(skipped, 0)
        self.assertTrue(
            {r["origin"] for r in cut}.issubset({r["origin"] for r in rows})
        )
        self.assertNotIn(rows[10]["origin"], [r["origin"] for r in cut])
        for row in cut:
            i = self.dates.index(row["origin"])
            self.assertFalse(
                i - audit.LOOKBACK <= missing <= self.dates.index(row["end"])
            )

    def test_plateau_and_relative_ties(self):
        rows, _ = audit.origins(self.dates, self.prices, self.prices, 1)
        result = audit.score(rows)
        self.assertEqual(result["n_flat"], result["n"])
        self.assertEqual(result["n_positive"], 0)
        self.assertEqual(result["hits"], result["baseline_hits"])
        self.assertIsNone(result["balanced_accuracy_pct"])
        self.assertTrue(
            all(not r["positive_signal"] and not r["positive"] for r in rows)
        )

    def test_holm_counts_all_hypotheses_and_sparse_rows_have_no_claim(self):
        def row(p):
            return {
                "raw_p": p,
                "advantage_pp": 1.0,
                "first_half_advantage_pp": 1.0,
                "second_half_advantage_pp": 1.0,
                "brier": 0.2,
                "baseline_brier": 0.21,
            }

        rows = [row(0.02), row(None), row(0.019), row(None)]
        audit.apply_holm(rows)
        self.assertAlmostEqual(rows[2]["holm_p"], 0.076)
        self.assertAlmostEqual(rows[0]["holm_p"], 0.076)
        self.assertIsNone(rows[1]["holm_p"])
        self.assertEqual(audit.hac_comparison([1] * 8 + [-1] * 8), (None, None))

    def test_real_inputs_are_reproducible_and_corrupt_report_is_rejected(self):
        report = audit.verify_saved_audit(audit.ROOT)
        n = sum(len(entries) for entries in audit.ANCHORS.values()) * 3 + (34 + 31) * 6
        self.assertEqual(report["family_size"], n)
        self.assertEqual(
            len(
                {
                    (r["market"], r["code"], r["target"], r["horizon"])
                    for r in report["rows"]
                }
            ),
            n,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / audit.input_path(report["input_sha256"])
            dest.parent.mkdir(parents=True)
            dest.write_bytes(
                (audit.ROOT / audit.input_path(report["input_sha256"])).read_bytes()
            )
            changed = deepcopy(report)
            changed["rows"][0]["hits"] += 1
            (root / audit.REPORT).write_bytes(audit.encoded(changed))
            with self.assertRaisesRegex(ValueError, "复算不一致"):
                audit.verify_saved_audit(root)
            dest.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "摘要不同"):
                audit.verify_saved_audit(root)

    def test_source_check_requires_both_consecutive_levels(self):
        item = {"code": "x", "group": "market_index", "name": "Test"}
        expected = [["2026-11-26", 100], ["2026-11-27", 101]]
        for supplied, status in (
            (expected, "match"),
            (expected[:1], "missing"),
            ([expected[0], [expected[1][0], 99]], "revised"),
        ):
            self.assertEqual(
                audit.compare_levels(
                    "us_stock", item, expected, supplied, "https://example.com"
                )["status"],
                status,
            )

    def test_second_route_discloses_price_rounding_and_missing_sessions(self):
        expected = [[d, round(v, 2)] for d, v in zip(self.dates, self.prices)]
        item = {"code": "000001", "name": "上证指数", "series": expected}
        data = [[d, v, v] for d, v in expected]
        data[22][2] += 0.01

        def check(fresh):
            reply = io.BytesIO(
                json.dumps({"data": {"sh000001": {"day": fresh}}}).encode()
            )
            with patch.object(audit, "urlopen", return_value=reply):
                return audit.second_index_route("a_share", item, self.dates)

        result = check(data)
        self.assertEqual(result["status"], "level_difference_only")
        self.assertEqual(result["max_abs_difference_points"], 0.01)
        self.assertEqual(len(result["differences_at_two_decimals"]), 1)
        self.assertEqual(result["changed_origin_outcomes_or_predictions"], 0)
        self.assertEqual(check(data[1:])["status"], "calendar_difference")

    def test_saved_quote_receipt_rejects_changed_second_source_replay_totals(self):
        receipt = audit.verify_saved_quotes(audit.ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            loc = audit.input_path(receipt["input_sha256"])
            for relative in (audit.REPORT, loc):
                dest = root / relative
                dest.parent.mkdir(exist_ok=True, parents=True)
                dest.write_bytes((audit.ROOT / relative).read_bytes())
            altered = deepcopy(receipt)
            altered["index_second_sources"][0][
                "changed_origin_outcomes_or_predictions"
            ] += 1
            (root / audit.QUOTES).write_bytes(audit.encoded(altered))
            with self.assertRaisesRegex(ValueError, "第二行情来源"):
                audit.verify_saved_quotes(root)


if __name__ == "__main__":
    unittest.main()

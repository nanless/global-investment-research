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

    def test_us_second_route_ignores_cboe_weekend_duplicate_rows_but_catches_weekday_drift(self):
        # 2026-12-04 (Fri) and 2026-12-07 (Mon); 2026-12-06 is a spurious Sunday duplicate row.
        cal = ["2026-12-04", "2026-12-07"]
        item = {
            "code": "SPX",
            "name": "标普500",
            "series": [["2026-12-04", 7297.07], ["2026-12-07", 7222.54]],
        }
        csv_with_sunday = (
            "DATE,SPX\n"
            "12/04/2026,7297.07\n"
            "12/06/2026,7297.07\n"
            "12/07/2026,7222.54\n"
        ).encode("utf-8")
        with patch.object(audit, "urlopen", return_value=io.BytesIO(csv_with_sunday)):
            res = audit.second_index_route("us_stock", item, cal)
        self.assertEqual(res["status"], "match")
        self.assertEqual(res["extra_sessions"], [])
        self.assertEqual(res["missing_sessions"], [])

        # A real weekday extra session must still be flagged as calendar_difference.
        csv_with_weekday_extra = (
            "DATE,SPX\n"
            "12/03/2026,7280.00\n"
            "12/04/2026,7297.07\n"
            "12/07/2026,7222.54\n"
        ).encode("utf-8")
        with patch.object(audit, "urlopen", return_value=io.BytesIO(csv_with_weekday_extra)):
            res_extra = audit.second_index_route("us_stock", item, cal)
        self.assertEqual(res_extra["status"], "match")
        # Between first (12-04) and last (12-07), an interior weekday extra session IS flagged.
        cal_wide = ["2026-12-03", "2026-12-07"]
        item_wide = {
            "code": "SPX",
            "name": "标普500",
            "series": [["2026-12-03", 7280.00], ["2026-12-07", 7222.54]],
        }
        with patch.object(audit, "urlopen", return_value=io.BytesIO(csv_with_weekday_extra)):
            res_interior = audit.second_index_route("us_stock", item_wide, cal_wide)
        self.assertEqual(res_interior["status"], "calendar_difference")
        self.assertEqual(res_interior["extra_sessions"], ["2026-12-04"])

    def test_prepare_inputs_prefers_matching_current_edition_over_later_collect_vintage(self):
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            obs_src = json.loads((audit.ROOT / audit.observations.OBSERVATIONS).read_bytes())
            sw_src = (audit.ROOT / audit.sw.FILE).read_bytes()
            (root / "equity/state/market_observations_history").mkdir(parents=True)
            (root / audit.sw.FILE).write_bytes(sw_src)

            cst = timezone(timedelta(hours=8))
            base = max(
                datetime.fromisoformat(obs_src["retrieved_at"]).astimezone(timezone.utc),
                datetime.fromisoformat(obs_src["as_of_cst"]).astimezone(timezone.utc),
            )
            edition_as_of = (base + timedelta(minutes=1)).astimezone(cst).isoformat(timespec="seconds")
            later_as_of = (base + timedelta(minutes=2)).astimezone(cst).isoformat(timespec="seconds")
            later_retrieved = (base + timedelta(minutes=3)).isoformat(timespec="seconds")
            edition_retrieved = (base + timedelta(minutes=4)).isoformat(timespec="seconds")
            now = base + timedelta(minutes=10)

            edition_obs = deepcopy(obs_src)
            edition_obs["edition_id"] = "2026-12-08_1800_r2"
            edition_obs["as_of_cst"] = edition_as_of
            edition_obs["retrieved_at"] = edition_retrieved
            (root / audit.observations.OBSERVATIONS).write_bytes(audit.encoded(edition_obs))

            later_collect = deepcopy(obs_src)
            later_collect["edition_id"] = "observation-20261208T125726Z"
            later_collect["as_of_cst"] = later_as_of
            later_collect["retrieved_at"] = later_retrieved
            (
                root
                / "equity/state/market_observations_history/observation-20261208T125726Z.json"
            ).write_bytes(audit.encoded(later_collect))

            (root / "equity/state/market_state.json").write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-08_1800_r2",
                        "as_of_cst": edition_as_of,
                    }
                ),
                encoding="utf-8",
            )

            # Default PIT replay still selects the later economic_cutoff snapshot.
            pit = audit.prepare_inputs(root, now, prefer_current_edition=False)
            self.assertEqual(pit["observation_cutoff"], later_as_of)
            # Live refresh for the active revision selects the matching edition snapshot.
            cur = audit.prepare_inputs(root, now, prefer_current_edition=True)
            self.assertEqual(cur["observation_cutoff"], edition_as_of)

    def test_murphy_brier_decomposition_exact_identity_and_hit_rate_payoff_matrix(self):
        import random

        rng = random.Random(1973)
        probs = [rng.random() for _ in range(300)]
        outcomes = [1 if rng.random() < (0.15 + 0.70 * p) else 0 for p in probs]

        for n_bins in (5, 10):
            with self.subTest(n_bins=n_bins):
                res = audit.murphy_brier_decomposition(probs, outcomes, n_bins=n_bins)
                self.assertEqual(res["n"], 300)
                self.assertEqual(sum(b["count"] for b in res["bins"]), 300)
                # Exact Murphy (1973) identity to < 1e-9
                reconstructed = res["reliability"] - res["resolution"] + res["uncertainty"]
                self.assertLess(abs(res["brier_score"] - reconstructed), 1e-9)
                self.assertLess(res["identity_residual"], 1e-9)
                # Exact Stephenson within-bin identity
                self.assertLess(abs(res["raw_brier_score"] - (res["brier_score"] + res["within_bin_term"])), 1e-9)
                self.assertGreater(res["resolution"], 0.0)

        # Constant climatology forecast => reliability == 0, resolution == 0, brier == uncertainty
        clim = audit.murphy_brier_decomposition([0.4] * 100, [1] * 40 + [0] * 60, n_bins=5)
        self.assertAlmostEqual(clim["reliability"], 0.0, places=12)
        self.assertAlmostEqual(clim["resolution"], 0.0, places=12)
        self.assertAlmostEqual(clim["brier_score"], clim["uncertainty"], places=12)
        self.assertAlmostEqual(clim["brier_skill_score"], 0.0, places=12)

        # Real frozen repo audit replay samples satisfy exact Murphy identity to < 1e-9
        saved = audit.verify_saved_audit(audit.ROOT)
        inputs = audit.read_inputs(audit.ROOT, saved)
        real_samples = audit.collect_calibration_samples(inputs, horizon=1, target="absolute")
        self.assertGreater(len(real_samples), 100)
        real_m = audit.murphy_brier_decomposition(
            [s["probability"] for s in real_samples],
            [s["positive"] for s in real_samples],
            n_bins=5,
        )
        self.assertLess(
            abs(real_m["brier_score"] - (real_m["reliability"] - real_m["resolution"] + real_m["uncertainty"])),
            1e-9,
        )

        # Hit-rate x payoff matrix exact algebraic identities
        pay = audit.hit_rate_payoff_matrix(
            [1, 0, 1, 1, 0],
            [3.0, -1.5, 4.5, 1.5, -0.5],
        )
        self.assertEqual((pay["n"], pay["wins"], pay["losses"]), (5, 3, 2))
        self.assertAlmostEqual(pay["win_rate"], 0.6, places=12)
        self.assertAlmostEqual(pay["avg_win_pct"], 3.0, places=12)
        self.assertAlmostEqual(pay["avg_loss_pct"], -1.0, places=12)
        self.assertAlmostEqual(pay["payoff_ratio"], 3.0, places=12)
        self.assertAlmostEqual(pay["expectancy_pct"], 0.6 * 3.0 + 0.4 * (-1.0), places=12)
        self.assertAlmostEqual(pay["expectancy_pct"], (3.0 - 1.5 + 4.5 + 1.5 - 0.5) / 5.0, places=12)
        self.assertAlmostEqual(pay["kelly_fraction"], 0.6 - 0.4 / 3.0, places=12)

        # Strict binary outcome parsing rejects string "0"/"1" and non-binary integers
        for bad_outcomes in (["0", "1"], [2, 0], [0.5, 1.0], [None, 1]):
            with self.assertRaises(ValueError):
                audit.murphy_brier_decomposition([0.4, 0.6], bad_outcomes)
            with self.assertRaises(ValueError):
                audit.hit_rate_payoff_matrix(bad_outcomes, [1.0, -1.0])
        # Valid binary representations (0, 1, 0.0, 1.0, True, False) all work
        mixed = audit.murphy_brier_decomposition(
            [0.2, 0.8, 0.3, 0.7, 0.4, 0.6],
            [0, 1, 0.0, 1.0, False, True],
            n_bins=3,
        )
        self.assertEqual(mixed["n"], 6)
        self.assertAlmostEqual(mixed["base_rate"], 0.5, places=12)

        # Empty calendar in collect_calibration_samples returns [] safely
        empty_inputs = {
            "markets": {
                "a_share": {
                    "calendar": [],
                    "benchmark": {"series": []},
                    "series": [{"group": "market_index", "series": []}],
                }
            }
        }
        self.assertEqual(audit.collect_calibration_samples(empty_inputs), [])


if __name__ == "__main__":
    unittest.main()

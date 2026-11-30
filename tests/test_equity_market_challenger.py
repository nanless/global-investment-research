import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from scripts import equity_market_challenger as model
from scripts import market_accuracy_audit as incumbent


class EquityMarketForecastTests(unittest.TestCase):
    def setUp(self):
        start = date(2021, 1, 1)
        self.days = [
            (start + timedelta(days=i)).isoformat()
            for i in range(580)
            if (start + timedelta(days=i)).weekday() < 5
        ]
        self.levels = [
            100
            * math.exp(
                0.0002 * i + 0.021 * math.sin(0.41 * i) + 0.009 * math.cos(0.06 * i)
            )
            for i in range(len(self.days))
        ]
        self.target = {
            "id": "test",
            "name": "试验序列",
            "market": "a-share",
            "basis": "CNY 价格指数",
            "provider": "test",
            "url": "test",
            "issues": [],
            "series": [list(v) for v in zip(self.days, self.levels)],
        }
        self.calendar = {"a-share": self.days}

    def test_incumbent_is_identical_on_paired_origins_including_missing_days(self):
        target = dict(self.target)
        target["series"] = [v for i, v in enumerate(self.target["series"]) if i != 148]
        days, closes = model.dated_prices(target, self.calendar)
        previous, count = incumbent.origins(days, closes, None, 1)
        actual, risk, _ = model.forecast_path(target, self.calendar, {})
        self.assertGreater(count, 0)
        self.assertEqual([v[0] for v in actual], [v["origin"] for v in previous])
        for fresh, old in zip(actual, previous):
            self.assertAlmostEqual(fresh[3], old["probability"], places=13)
            self.assertAlmostEqual(fresh[4], old["baseline_probability"], places=13)
        self.assertNotIn(days[147], [r[0] for r in actual])
        self.assertFalse(any(143 <= days.index(r[0]) <= 148 for r in risk))

    def test_next_return_cannot_change_issued_direction_or_interval(self):
        day = 265
        one, five, _ = model.forecast_path(self.target, self.calendar, {})
        modified = {
            **self.target,
            "series": [
                [d, x if i <= day else x * 2]
                for i, (d, x) in enumerate(self.target["series"])
            ],
        }
        other_one, other_five, _ = model.forecast_path(modified, self.calendar, {})
        prev = next(r for r in one if r[0] == self.days[day])
        after = next(r for r in other_one if r[0] == self.days[day])
        self.assertEqual(prev[2:], after[2:])
        prev = next(r for r in five if r[0] == self.days[day])
        after = next(r for r in other_five if r[0] == self.days[day])
        self.assertEqual(prev[2:], after[2:])
        self.assertNotEqual(prev[1], after[1])

    def test_overseas_sessions_use_earlier_utc_close_and_stale_data_expires(self):
        keys = [
            model.available_at(day, "us-stock") for day in ("2024-03-08", "2024-03-11")
        ]
        tapes = {"idx_SPX": (keys, ["2024-03-08", "2024-03-11"], [0, 1])}
        asia = model.available_at("2024-03-11", "a-share")
        self.assertEqual(
            model.external_features(asia, "a", tapes)["idx_SPX"], (0, "2024-03-08")
        )
        # US/US same closes deliberately take the earlier session too.
        self.assertEqual(
            model.external_features(keys[1], "x", tapes)["idx_SPX"], (0, "2024-03-08")
        )
        self.assertEqual(model.external_features(keys[1] + 8 * 86400, "x", tapes), {})
        self.assertEqual(model.external_features(asia, "idx_SPX", tapes), {})

    def test_archive_is_hash_verified_and_trial_preserves_null_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = {
                **self.target,
                "series": [r for i, r in enumerate(self.target["series"]) if i != 150],
            }
            inputs = {
                "targets": {"test": target},
                "calendars": {"a-share": {"url": "market", "days": self.days}},
            }
            m, blobs = model.split_inputs(inputs)
            for k, raw in blobs.items():
                p = model.part_path(root, m[k])
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)
            report = model.describe(
                inputs, "2022-08-10T18:00:00+08:00", "2022-08-10T11:00:00Z", m
            )
            self.assertEqual(model.read_inputs(root, report), inputs)
            trial, interval = list(model.trial_rows(root, report))
            self.assertEqual(interval["target"], "interval")
            self.assertNotIn("probability", interval)
            self.assertLess(*interval["candidate_interval"])
            self.assertEqual(trial["series"][150], [self.days[150], None, None])
            self.assertTrue(0 < trial["probability"] < 1)
            model.part_path(root, m["meta"]).write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "摘要"):
                model.read_inputs(root, report)

    def test_prior_and_five_session_limits(self):
        _, r, current = model.forecast_path(self.target, self.calendar, {})
        self.assertGreater(len(r), 30)
        self.assertTrue(
            all(
                self.days.index(b[0]) - self.days.index(a[0]) >= 5
                for a, b in zip(r, r[1:])  # noqa: RUF007 - Python 3.9
            )
        )
        self.assertEqual(model.interval_score((-1.0, 2.0), 0.0), 3.0)
        self.assertEqual(model.interval_score((-1.0, 2.0), 4.0), 23.0)
        self.assertLess(
            current["adaptive_5d_range_pct"][0], current["adaptive_5d_range_pct"][1]
        )
        states = [{"s": {"b": {"p_one_sided": v}}} for v in (0.01, 0.04, None)]
        model.holm(states, "s", "b")
        self.assertEqual([v["s"]["b"]["p_holm"] for v in states], [0.03, 0.08, 1.0])

    def test_history_splice_rejects_a_different_price_basis(self):
        clean = self.target["series"][-15:]
        old = clean[:-1]
        joined, suffix = model.verify_prices(old, clean, lambda d: True)
        self.assertEqual(suffix, clean[-1:])
        self.assertEqual(joined[-1][0], clean[-1][0])
        with self.assertRaises(ValueError):
            model.verify_prices([[d, x * 1.2] for d, x in old], clean, lambda d: True)

    def test_europe_and_us_only_accept_completed_local_closes(self):
        cutoff = "2026-11-30T22:01:00+08:00"
        for market in ("us-stock", "de-stock", "fr-stock", "uk-stock", "euro-stock"):
            self.assertFalse(
                model.closing_quote_available(
                    "2026-11-30", market, cutoff, close_delay_minutes=20
                )
            )
            self.assertTrue(
                model.closing_quote_available(
                    "2026-11-27", market, cutoff, close_delay_minutes=20
                )
            )
        for market in (
            "a-share",
            "hk-stock",
            "jp-stock",
            "tw-stock",
            "kr-stock",
            "in-stock",
        ):
            self.assertTrue(
                model.closing_quote_available(
                    "2026-11-30", market, cutoff, close_delay_minutes=20
                )
            )
        rules = [
            {
                "date_cst": "2026-11-27",
                "type": "half_day",
                "markets_affected": ["us_stock"],
                "session_closes_cst": {
                    "us_equities_regular": "2026-11-28T02:00:00+08:00"
                },
            }
        ]
        clock = model.market_clock("us-stock", "2026-11-27", cutoff, rules)
        self.assertEqual(clock["cutoff_local"], "2026-11-30T09:01:00-05:00")
        self.assertEqual(
            clock["actual_regular_close_local"], "2026-11-27T13:00:00-05:00"
        )

    def test_neutral_brier_and_price_tape_survive_abstention(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = {**self.target, "series": self.target["series"][:30]}
            inputs = {
                "targets": {"test": target},
                "calendars": {"a-share": {"url": "local", "days": self.days[:31]}},
            }
            manifest, parts = model.split_inputs(inputs)
            for label, raw in parts.items():
                path = model.part_path(root, manifest[label])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            report = model.describe(
                inputs, "2022-01-01T18:00:00+08:00", "2022-01-01T10:00:00Z", manifest
            )
            self.assertEqual(list(model.trial_rows(root, report)), [])
            series = list(model.trial_series(root, report))
            self.assertEqual(len(series), 1)
            self.assertEqual(series[0]["series"][-1], [self.days[30], None, None])
        d = model.direction_metrics(
            [("test", 1, 0.7, 0.6, 0.55, 0.5), ("test2", 0, 0.4, 0.6, 0.55, 0.5)]
        )
        self.assertEqual(d["neutral_brier"], 0.25)
        self.assertAlmostEqual(d["skill_vs_neutral_pct"], 50.0)

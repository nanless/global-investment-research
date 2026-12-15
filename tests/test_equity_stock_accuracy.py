"""Prevent leakage, incorrect return horizons and false security-level precision."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

from scripts import equity_stock_accuracy as sa


def calendar(n):
    day = date(2025, 1, 1)
    return [(day + timedelta(days=i)).isoformat() for i in range(n)]


def sample_pack():
    days = calendar(130)
    history = [[d, 100 + i / 20 + (i % 7 - 3)] for i, d in enumerate(days)]
    markets = {
        m: {
            "series": history,
            "sectors": {"银行": {"series": history}},
            "benchmark": "本地宽基",
            "source_url": "https://example.org",
        }
        for m in sa.MARKETS
    }
    asset = {
        "name": "测试银行",
        "sector": "银行",
        "currency": "CNY",
        "price_field": "qfqday",
        "source_url": None,
        "sector_basis": "issuer_evidence",
        "sector_available_at": "2026-11-30T16:00:00+08:00",
        "sector_source_url": None,
        "sector_observed_on": "2025-02-01",
        "evidence_items": 0,
        "roster_market": "a-share",
        "series": history,
        "alternate": {"source_url": None, "series": [[d, p, p] for d, p in history]},
    }
    return {
        "schema_version": 1,
        "stocks": {"a-share:123": asset},
        "markets": markets,
        "captured_at": "2026-11-30T17:00:00+08:00",
        "through": days[-1],
    }


class AccuracyTests(unittest.TestCase):
    def test_quotes_track_returned_field_filter_date_and_zero_volume(self):
        rows = [
            ["2025-01-02", "0", "10", "0", "0", "12"],
            ["2025-01-03", "0", "11", "0", "0", "0"],
            ["2025-01-10", "0", "14", "0", "0", "20"],
        ]
        for name in ("day", "qfqday"):
            self.assertEqual(
                sa.read_quote(
                    {"data": {"sh123": {name: rows}}},
                    "sh123",
                    "2025-01-02",
                    "2025-01-04",
                ),
                (name, [["2025-01-02", 10.0]]),
            )
        with self.assertRaises(ValueError):
            sa.read_quote(
                {"data": {"key": {"day": rows + rows}}},
                "key",
                "2025-01-01",
                "2025-01-31",
            )

    def test_training_uses_only_strictly_matured_labels_and_nonoverlap_grid(self):
        days = calendar(150)
        flat = [[d, 100.0] for d in days]
        scores = sa.directions(flat, None, days, 5)
        first = min(scores)
        i = days.index(first)
        self.assertEqual(i % 5, 0)
        n_train = i - 5 - sa.LOOKBACK
        self.assertGreaterEqual(n_train, sa.WARMUP)
        self.assertAlmostEqual(scores[first][1], (1 / (n_train + 2)) ** 2)
        for day, row in scores.items():
            self.assertEqual(days.index(row[5]) - days.index(day), 5)
        truncated = sa.directions(flat[: i + 6], None, days, 5)
        self.assertEqual(truncated, {first: scores[first]})

    def test_missing_stock_or_reference_date_invalidates_every_spanning_window(self):
        days = calendar(140)
        stock = [[d, i + 100.0] for i, d in enumerate(days)]
        for is_stock in (True, False):
            ref = {d: 100.0 for d in days}
            a = [r for r in stock if r[0] != days[88]] if is_stock else stock
            if not is_stock:
                del ref[days[88]]
            scored = sa.directions(a, ref, days, 5)
            self.assertTrue(scored)
            self.assertFalse(
                any(
                    days.index(o) - 20 <= 88 <= days.index(v[5])
                    for o, v in scored.items()
                )
            )
        self.assertEqual(sa.directions(stock, {}, days, 5), {})

    def test_sector_data_today_cannot_become_a_historical_membership(self):
        pack = sample_pack()
        report = sa.test_inputs(pack)
        row = report["stocks"][0]
        self.assertGreater(row["tests"][2]["n_test"], 0)
        self.assertEqual(row["sector_pit_test_n"], 0)
        self.assertEqual(
            row["alternate_check"]["direction_agree"],
            row["alternate_check"]["direction_pairs"],
        )

    def test_late_short_stock_and_missing_alternate_retained_with_null_scores(self):
        pack = sample_pack()
        row = pack["stocks"]["a-share:123"]
        row["series"] = row["series"][-6:]
        row["alternate"]["series"] = []
        s = sa.test_inputs(pack)["stocks"][0]
        self.assertEqual(s["history_n"], 6)
        self.assertTrue(
            all(
                t["n_test"] == 0
                and t["skill_pct"] is None
                and t["alternate_skill_pct"] is None
                for t in s["tests"]
            )
        )

    def test_independent_market_dates_not_cartesian_security_count(self):
        pack = sample_pack()
        pack["stocks"]["a-share:456"] = deepcopy(pack["stocks"]["a-share:123"])
        r = sa.test_inputs(pack)
        group = r["groups"][0]
        self.assertEqual(group["n_forecasts"], 2 * group["n_test"])
        self.assertEqual(group["n_stocks"], 2)
        self.assertEqual(group["skill_pct"], r["stocks"][0]["tests"][0]["skill_pct"])
        self.assertIsNone(sa.delta_interval([0.1] * 24))

    def test_market_specific_closes_exclude_tonights_untraded_us_session(self):
        pack = sample_pack()
        dates = {"a-share": "2026-11-30", "hk-stock": "2026-11-30", "us-stock": "2026-11-27"}
        pack.update(schema_version=2, through="2026-11-30", market_closes=dates, calendar_overrides=[],
                    captured_at="2026-11-30T18:00:00+08:00")
        for market, panel in pack["markets"].items():
            panel["series"] = [*panel["series"], [dates[market], 120.0]]
        sa.validate_inputs(pack)
        pack["market_closes"]["us-stock"] = "2026-11-30"
        with self.assertRaisesRegex(ValueError, "尚无收盘"):
            sa.validate_inputs(pack)
        pack["market_closes"]["us-stock"] = "2026-11-27"
        pack["markets"]["us-stock"]["series"].append(["2026-11-30", 121.0])
        with self.assertRaisesRegex(ValueError, "日期超前"):
            sa.validate_inputs(pack)

    def test_snapshot_rejects_inconsistent_dates_and_prices(self):
        for bad in (-1, 0, float("nan"), True):
            p = sample_pack()
            p["stocks"]["a-share:123"]["series"][0][1] = bad
            with self.assertRaises(ValueError):
                sa.validate_inputs(p)
        p = sample_pack()
        p["stocks"]["a-share:123"]["series"].reverse()
        with self.assertRaises(ValueError):
            sa.validate_inputs(p)

    def test_compressed_inputs_also_replay_through_trials_and_reuse_legacy_bytes(self):
        from scripts import equity_breadth_trial as breadth, equity_challenger_trials as challenger
        from scripts import equity_forward_trial as trial, equity_stock_challenger as stocks
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = sample_pack()
            raw = sa.encode(pack)
            report = sa.store(root, pack)
            digest = report["inputs_sha256"]
            compressed = root / sa.ARCHIVE / (digest + ".json.gz")
            legacy = compressed.with_suffix("")
            self.assertLess(compressed.stat().st_size, len(raw))
            self.assertEqual(trial.source_bytes(root, "model", digest), raw)
            self.assertEqual(challenger._frozen_bytes(root, sa.ARCHIVE, digest), raw)
            self.assertEqual(stocks.frozen(root / sa.ARCHIVE, digest), pack)
            values = breadth.run(root)
            self.assertFalse(legacy.exists())
            legacy.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "冻结输入"):
                sa.verify_saved(root)
            compressed.unlink()
            legacy.write_bytes(raw)
            self.assertEqual(report, sa.store(root, pack))
            self.assertFalse(compressed.exists())
            self.assertEqual(sa.verify_saved(root), report)
            self.assertEqual(breadth.run(root), values)

    def test_frozen_input_and_summary_tampering_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = sa.store(root, sample_pack())
            self.assertEqual(report, sa.verify_saved(root))
            snapshot = root / sa.ARCHIVE / (report["inputs_sha256"] + ".json.gz")
            before = snapshot.read_bytes()
            snapshot.write_bytes(before + b" ")
            with self.assertRaisesRegex(ValueError, "冻结输入"):
                sa.verify_saved(root)
            snapshot.write_bytes(before)
            published = sa.read(root / sa.REPORT)
            published["groups"][0]["skill_pct"] = 999
            (root / sa.REPORT).write_bytes(sa.encode(published))
            with self.assertRaisesRegex(ValueError, "复算"):
                sa.verify_saved(root)

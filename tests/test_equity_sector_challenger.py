import io
import math
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import equity_sector_challenger as sector
from scripts import equity_sector_history as history
from scripts import market_accuracy_audit as legacy


def panel(n=260):
    first = date(2024, 1, 1)
    dates = [(first + timedelta(days=i)).isoformat() for i in range(n)]
    quotes = {
        str(k): [100 + 0.04 * i + 4 * math.sin(i / (3 + k) + k) for i in range(n)]
        for k in range(5)
    }
    benchmark = [100 + 0.08 * i + 3 * math.cos(i * 0.14) for i in range(n)]
    return dates, quotes, benchmark


class SectorTrialTest(unittest.TestCase):
    def test_exact_same_origins_labels_and_reference_probabilities_as_legacy(self):
        days, quotes, base = panel()
        for levels in quotes.values():
            levels[114] = None
        base[143] = None
        feats, _ = sector.features_for(days, quotes, [None] * len(days), {})
        for h in (1, 5, 20):
            for bench in (None, base):
                rows, now = sector.sector_trial(days, quotes["2"], bench, feats["2"], h)
                expected, _ = legacy.origins(days, quotes["2"], bench, h)
                self.assertEqual(len(rows), len(expected))
                self.assertIsNotNone(now)
                for (d, y, (p, old, b)), e in zip(rows, expected):
                    self.assertEqual(
                        (d, bool(y), old, b),
                        (
                            e["origin"],
                            e["positive"],
                            e["probability"],
                            e["baseline_probability"],
                        ),
                    )
                    self.assertTrue(0 <= p <= 1)

    def test_future_changes_never_modify_prior_predictions(self):
        days, quotes, base = panel()
        short_days = days[:186]
        truncated = {c: x[:186] for c, x in quotes.items()}
        feats, _ = sector.features_for(short_days, truncated, [None] * 186, {})
        now = sector.sector_trial(
            short_days, truncated["2"], base[:186], feats["2"], 1
        )[1]
        for levels in quotes.values():
            levels[186:] = [9.0] * len(levels[186:])
        full, _ = sector.features_for(days, quotes, [None] * len(days), {})
        rows, _ = sector.sector_trial(days, quotes["2"], base, full["2"], 1)
        self.assertEqual(now, next(ps for d, y, ps in rows if d == short_days[-1]))

    def test_missing_data_and_partial_group_do_not_become_false_signals(self):
        days, quotes, base = panel(110)
        for x in ("1", "2"):
            quotes[x][-1] = None
        feats, stats = sector.features_for(days, quotes, [None] * len(days), {})
        self.assertIsNone(stats["0"]["breadth_pct"])
        self.assertNotIn("last_day_rank", dict(feats["0"][-1]))
        self.assertIsNone(
            sector.sector_trial(days, quotes["1"], base, feats["1"], 1)[1]
        )
        self.assertNotIn("valuation", dict(feats["0"][-1]))
        self.assertNotIn("rate", dict(feats["0"][-1]))

    def test_rate_uses_only_prior_official_daily_labels_and_abstains_when_stale(self):
        days, _, _ = panel(30)
        data = dict(zip(days[:9], [2, 2, 2, 2, 2, 2, 2.1, 2, 3]))
        obs = sector.rate_calendar(days, data)
        self.assertIsNone(obs[5])
        self.assertEqual((obs[7]["as_of"], obs[7]["change_bp"]), (days[6], 10))
        self.assertEqual(obs[8]["bin"], 0)
        self.assertIsNone(obs[25])

    def test_cross_section_is_one_date_not_multiple_independent_trials(self):
        days, _, _ = panel(45)
        half = [(d, 0, (0.4, 0.45, 0.5)) for d in days]
        scores = sector.score(half * 7)
        self.assertEqual(scores["n_origins"], 45)
        self.assertEqual(scores["n_sector_outcomes"], 315)
        self.assertAlmostEqual(scores["brier"], 0.16)
        self.assertEqual(scores["uncertainty"]["status"], "同时优于两项基准")
        self.assertEqual(
            sector.score(half[:10] * 7)["uncertainty"]["status"], "日期数不足40"
        )

    def test_rank_ties_and_nonpositive_earnings_leave_data_honest(self):
        days, quotes, _ = panel(30)
        snaps = {days[-1]: {k: [0 if k == "3" else 10, 0] for k in quotes}}
        feats, stats = sector.features_for(days, quotes, [None] * len(days), snaps)
        self.assertNotIn("valuation", dict(feats["3"][-1]))
        self.assertEqual(dict(feats["1"][-1])["valuation"], 1)
        self.assertEqual(stats["1"]["turnover_pct"], 0)

    def test_forward_settlement_keeps_market_dates_without_active_forecasts(self):
        days = ["2026-11-24", "2026-11-25", "2026-11-26"]
        panel = {
            "calendar": days,
            "benchmark": {"series": list(zip(days, (100, 99, 101)))},
            "series": [
                {
                    "group": "shenwan",
                    "code": "801010",
                    "name": "农林牧渔",
                    "series": [[days[0], 10], [days[2], 12]],
                }
            ],
        }
        report = {
            "groups": [
                {
                    "market": "a_share",
                    "group": "shenwan",
                    "basis": "申万",
                    "benchmark": "中证全指",
                    "sectors": [],
                }
            ]
        }
        with patch.object(
            sector.audit, "read_inputs", return_value={"markets": {"a_share": panel}}
        ):
            self.assertEqual(list(sector.trial_rows(Path("."), report)), [])
            rows = list(sector.trial_series(Path("."), report))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["calendar"], days)
        self.assertEqual(rows[0]["series"][1], [days[1], None, 99])
        self.assertEqual(rows[0]["key"], "sector:a_share:shenwan:801010")

    def test_research_portfolios_only_consume_value_weighted_block_and_report_missing_returns(
        self,
    ):
        def archive(first):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as f:
                f.writestr(
                    "source.csv",
                    "  Average Value Weighted Returns -- Daily\n,Agric,Other\n20070103,"
                    + first
                    + ",-0.23\n\n  Average Equal Weighted Returns -- Daily\n,Agric,Other\n20070103,99,99\n",
                )
            return buffer.getvalue()

        names, data = history.french_table(archive("0.09"), ",Agric")
        self.assertEqual(names, ["Agric", "Other"])
        self.assertEqual(data, {"2007-01-03": [9, -23]})
        with self.assertRaisesRegex(ValueError, "缺数"):
            history.french_table(archive("-99.99"), ",Agric")
        self.assertAlmostEqual(history.levels([100, -100])[-1], 99.99)

    def test_unified_sector_drivers_v2_cutover_and_frozen_replay(self):
        import hashlib

        root = Path(__file__).resolve().parents[1]
        v1_path = root / sector.DRIVERS
        v2_path = root / sector.DRIVERS_V2
        self.assertTrue(v2_path.is_file())
        # Frozen v1 SHA-256 MUST remain intact for historical replay evidence.
        self.assertTrue(hashlib.sha256(v1_path.read_bytes()).hexdigest().startswith("62bd881c"))
        # Hardcoded CSI_WATCH duplication must be retired from equity_sector_challenger.py.
        self.assertFalse(hasattr(sector, "CSI_WATCH"))

        # Cutover routing: < 2026-12-17_0000 -> v1 (54), >= 2026-12-17_0000 -> v2 (65 + event_mechanism_links)
        pre_doc = sector.load_sector_drivers(root, edition_id="2026-12-16_0730")
        post_doc = sector.load_sector_drivers(root, edition_id="2026-12-17_0730")
        self.assertEqual(len(pre_doc["industries"]), 54)
        self.assertNotIn("csi_industries", pre_doc)
        self.assertEqual(post_doc["schema_version"], 2)
        self.assertEqual(len(post_doc["industries"]), 54)
        self.assertEqual(len(post_doc["csi_industries"]), 11)
        for row in post_doc["industries"] + post_doc["csi_industries"]:
            links = row.get("event_mechanism_links")
            self.assertIsInstance(links, list)
            self.assertGreaterEqual(len(links), 1)
            for link in links:
                self.assertTrue(link.get("event_type"))
                self.assertTrue(link.get("mechanism"))

        # Legacy CSI watchlist resolves cleanly from v2 without breaking frozen sector_challenger replay!
        legacy_csi = sector.legacy_csi_watchlist(root)
        self.assertEqual(len(legacy_csi), 11)
        checked = sector.check(root)
        self.assertEqual(sum(len(g["sectors"]) for g in checked["groups"]), 65)


if __name__ == "__main__":
    unittest.main()

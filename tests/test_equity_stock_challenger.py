import json
import unittest
from pathlib import Path
from datetime import date, timedelta

from scripts import equity_challenger_page as page
from scripts import equity_stock_challenger as model
from scripts import hk_panoramic_replay


class PointInTimeIssuerTests(unittest.TestCase):
    def test_own_matured_origins_accompany_each_displayed_probability(self):
        insufficient = page.stock_probability(0.277, 0)
        self.assertIn("该股尚无同期限历史检验", insufficient)
        self.assertIn("自身 0 个可比起点", insufficient)
        self.assertLess(insufficient.index("自身 0 个可比起点"), insufficient.index("27.7%"))
        self.assertIn("<details>", insufficient)
        self.assertIn("自身 352 个可比起点", page.stock_probability(0.51, 352))
        self.assertNotIn("本次试验估计", page.stock_probability(0.51, 352))
        self.assertNotIn("登记值", insufficient)
        self.assertNotIn("登记值", page.stock_probability(None, 0))

    def test_stock_reader_links_cover_query_window_and_keep_sealed_receipts(self):
        root = Path(__file__).resolve().parents[1]
        audit = json.loads((root / "research/model-audits/2026-12-03-first-hk-model-replay.json").read_bytes())
        with hk_panoramic_replay.frozen_view(root, audit["actual_capture_at"]) as (view, _):
            sealed = (view / model.REPORT).read_bytes()
            html = page.stock_panel(json.loads(sealed))
            self.assertIn("公告核查窗口为北京时间 2026-12-01 18:11 至 2026-12-02 18:11", html)
            self.assertIn("https://www.szse.cn/www/disclosure/listed/notice/index.html", html)
            self.assertIn("https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh", html)
            self.assertNotIn("www.szse.cn/api/disc/announcement/annList", html)
            self.assertNotIn("/search/titleSearchServlet.do?", html)
            self.assertEqual((view / model.REPORT).read_bytes(), sealed)

    def test_earnings_known_after_filing_then_retire_at_amendment(self):
        events = [
            {
                "filed": "2025-07-31",
                "period_end": "2025-06-30",
                "kind": "quarter",
                "signal": 1,
            },
            {"filed": "2025-08-04", "kind": "withdrawn", "signal": None},
        ]
        days = ["2025-06-30", "2025-07-31", "2025-08-01", "2025-08-04", "2025-08-05"]
        self.assertEqual(
            model.active_facts(events, days), [None, None, events[0], events[0], None]
        )
        self.assertEqual(model.active_facts(events[:1], ["2025-11-01"]), [None])

    def test_unique_same_duration_previous_year_and_no_ytd_confusion(self):
        facts = [
            {"start": "2025-07-01", "end": "2025-09-30", "val": 2},
            {"start": "2024-07-01", "end": "2024-09-30", "val": 1.3},
            {"start": "2025-01-01", "end": "2025-09-30", "val": 6},
            {"start": "2024-01-01", "end": "2024-09-30", "val": 8},
        ]
        result = model.compared_pair(facts, "2025-09-30", False)
        self.assertEqual((result["current_eps"], result["prior_eps"]), (2, 1.3))
        self.assertIsNone(
            model.compared_pair(facts + [dict(facts[0], val=8)], "2025-09-30", False)
        )
        self.assertIsNone(model.compared_pair(facts[:1], "2025-09-30", False))

    def panel(self):
        days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(165)]
        benchmark = [[d, 100 + i / 20 + i % 4] for i, d in enumerate(days)]
        prices = [[d, 50 + i / 20 + (i * 7 % 13)] for i, d in enumerate(days)]
        return days, benchmark, prices

    def test_walk_forward_comparators_equal_incumbent_on_identical_origins(self):
        days, benchmark, prices = self.panel()
        for target in ("absolute", "market"):
            prepared = model.prepared({"series": prices}, benchmark, [])
            stats, _, stocks = model.score_market(
                {"stock": prepared}, benchmark, 5, target
            )
            old = model.old.directions(
                prices, dict(benchmark) if target == "market" else None, days, 5
            )
            match = [r for d, r in old.items() if d >= stats["start"]]
            self.assertEqual(len(match), stats["n_dates"])
            self.assertAlmostEqual(
                sum(r[0] for r in match) / len(match), stats["old_brier"], places=6
            )
            self.assertAlmostEqual(
                sum(r[1] for r in match) / len(match),
                stocks["stock"]["base_brier"],
                places=6,
            )

    def test_recent_listing_can_be_registered_without_its_own_past_test(self):
        _, benchmark, prices = self.panel()
        for length, expect_validation in [(86, False), (165, True)]:
            reference = benchmark[:length]
            subject = model.prepared({"series": prices[:length]}, reference, [])
            stats, forecasts, own = model.score_market(
                {"stock": subject}, reference, 20, "absolute"
            )
            self.assertIsNotNone(forecasts["stock"]["probability"])
            self.assertEqual(stats["n_dates"] > 0, expect_validation)
            self.assertEqual("stock" in own, expect_validation)

    def test_last_quote_gap_blocks_forecast_and_does_not_compress_calendar(self):
        _, benchmark, prices = self.panel()
        p = model.prepared({"series": prices[:-1]}, benchmark, [])
        self.assertIsNone(p["prices"][-1])
        self.assertIsNone(p["cells"][-1])
        _, forecasts, _ = model.score_market({"stock": p}, benchmark, 1, "absolute")
        self.assertFalse(forecasts)

    def test_unmatured_outcome_does_not_move_current_probability(self):
        _, benchmark, prices = self.panel()
        # Change the last stock close without crossing any of today's or the incumbent's signal cutoffs.
        p = model.prepared({"series": prices}, benchmark, [])
        values = prices[:-1] + [[prices[-1][0], prices[-1][1] + 0.00001]]
        q = model.prepared({"series": values}, benchmark, [])
        first = model.score_market({"stock": p}, benchmark, 5, "market")[1]["stock"]
        second = model.score_market({"stock": q}, benchmark, 5, "market")[1]["stock"]
        self.assertEqual(first, second)

"""Sector vintage boundaries, forecast display and honest missing-chart fallbacks."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest

from scripts import a_share_industries as sw
from scripts import build_site, equity_research_page as page

ROOT = Path(__file__).resolve().parents[1]


class IndustryVintageTests(unittest.TestCase):
    def setUp(self):
        self.names = {str(i): f"行业{i}" for i in range(31)}
        self.base = {k: [100, 1, 10, 2, 1, 3, 0.5] for k in self.names}
        self.dates = [f"2026-11-{n:02d}" for n in (16, 17, 18, 19, 20, 23, 24)]
        self.store = {
            "schema_version": 1,
            "fields": list(sw.FIELDS),
            "industries": self.names,
            "vintages": [
                {
                    "retrieved_at": "2026-11-25T18:00:00+08:00",
                    "days": {
                        d: deepcopy(self.base) for d in self.dates if d != self.dates[1]
                    },
                    "exchange_sessions": self.dates,
                    "calendar_source_url": "https://www.csindex.com.cn/example",
                },
                {
                    "retrieved_at": "2026-11-26T16:00:00+08:00",
                    "days": {self.dates[1]: self.base},
                },
            ],
        }

    def test_windows_follow_exchange_calendar_and_real_receipt_times(self):
        sw.validate(self.store)
        cutoff = datetime.fromisoformat("2026-11-26T15:59:59+08:00")
        old = sw.industry_view(self.store, known_at=cutoff)
        self.assertEqual(old["missing_sessions"], [self.dates[1]])
        self.assertIsNone(old["rows"][0]["five"])
        current = sw.industry_view(self.store)
        self.assertEqual(current["rows"][0]["five"], 0.0)
        self.assertEqual(current["missing_sessions"], [])
        self.assertIsNone(
            sw.industry_view(self.store, known_at=cutoff - timedelta(days=2))
        )
        self.assertEqual(
            sw.industry_view(self.store, through=self.dates[0])["date"], self.dates[0]
        )

    def test_invalid_rows_and_early_observations_fail(self):
        for bad in (float("nan"), True, "abc"):
            store = deepcopy(self.store)
            store["vintages"][0]["days"][self.dates[0]]["0"][2] = bad
            with self.assertRaises(ValueError):
                sw.validate(store)
        store = deepcopy(self.store)
        store["vintages"][0]["retrieved_at"] = "2026-11-24T14:59:59+08:00"
        with self.assertRaises(ValueError):
            sw.validate(store)
        store = deepcopy(self.store)
        del store["vintages"][0]["days"][self.dates[0]]["0"]
        with self.assertRaises(ValueError):
            sw.validate(store)

    def test_rank_ic_handles_ties_and_independent_dictionary_order(self):
        self.assertEqual(
            sw._ranks({"c": 4, "a": 2, "b": 2}), {"a": 0.25, "b": 0.25, "c": 1}
        )
        self.assertAlmostEqual(
            sw._rank_ic({"a": 0.25, "b": 0.25, "c": 1}, {"c": -2, "b": 1, "a": 1}), -1
        )
        self.assertIsNone(sw._rank_ic({"a": 0, "b": 1}, {"b": 2, "a": 2}))

    def test_historical_five_and_twenty_session_rank_tests_do_not_extend_missing_windows(
        self,
    ):
        store = json.loads((ROOT / sw.FILE).read_bytes())
        sw.validate(store)
        stats = [sw.evaluate(store, horizon) for horizon in (5, 20)]
        for trial in stats:
            self.assertEqual(set(trial), {"20 日相对强弱", "强弱、估值和换手等权"})
            base, blend = trial.values()
            self.assertEqual(base["windows"], blend["windows"])
            self.assertGreaterEqual(base["min_sectors"], 12)
            self.assertLessEqual(abs(blend["mean_ic"]), 1)


class PortalResearchTests(unittest.TestCase):
    def test_unsigned_overlays_keep_originals_untouched(self):
        r = build_site.load_renderers()
        originals = [
            (r.eq_a.svg_chart_a6_sector_heatmap, "291.3"),
            (r.eq_hk.svg_chart_h6_ah_arbitrage_and_sectors, "223.8"),
            (r.eq_us.svg_chart_u6_sector_heatmap, "11/24"),
        ]
        h1 = r.eq_hk.svg_chart_h1_cycles({"chart_live": {"hsi": 22300, "as_of_short": "11/26早"}})
        self.assertIn("11/26早 22,300", h1)
        self.assertNotIn("23,515", h1)
        self.assertNotIn('stroke-dasharray="5,3"', h1)
        for chart, stale in originals:
            html = chart({"chart_live": {}})
            self.assertIn("本期未附可复核数据", html)
            self.assertNotIn(stale, html)

    def test_page_renders_missing_numbers_and_escapes_untrusted_sources(self):
        self.assertEqual(page.fmt(None), "待核")
        self.assertNotIn("href", page.link("javascript:alert(1)", "<img>"))
        self.assertIn("&lt;img&gt;", page.link("https://example.org", "<img>"))
        self.assertEqual(page.stamp("2026-11-30T16:00:00Z"), "2026-12-01 00:00")

    def test_local_evidence_builds_reader_sections_and_model_baselines(self):
        html = page.render_from_state(ROOT)
        for entry in (
            "market-a-share",
            "market-hk-stock",
            "market-us-stock",
            "trends",
            "forecasts",
            "events",
            "industry-drivers",
            "market-drivers",
            "company-exposures",
        ):
            self.assertIn(f'id="{entry}"', html)
        self.assertIn("申万", html)
        self.assertIn("原文摘录或核实内容", html)
        self.assertIn("误差改进", html)
        self.assertIn("内部事前登记", html)
        self.assertIn("基准 ", html)

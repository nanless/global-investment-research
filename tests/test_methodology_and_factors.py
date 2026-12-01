from __future__ import annotations

import copy
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import re
import unittest
from zoneinfo import ZoneInfo

from scripts import (
    cross_market_factors,
    equity_accuracy_page,
    equity_challenger_trials,
    equity_market_challenger,
    equity_research_page,
    equity_stock_challenger,
    equity_valuation_check,
    forecast_research_asia,
    lint_site,
    non_equity_commodities,
    non_equity_page,
    quote_sessions,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SEC_URL = "https://www.sec.gov/search-filings/edgar-application-programming-interfaces"
SGE_URL = "https://www.sge.com.cn/sjzx/mrhq"


class MethodologyAndCrossMarketTests(unittest.TestCase):
    def test_nse_closing_auction_cutover_and_korean_preopen_clock(self):
        before = date(2026, 12, 4)
        after = date(2026, 12, 7)
        self.assertEqual(quote_sessions.regular_close_for_day("in-stock", before), time(15, 30))
        self.assertEqual(quote_sessions.regular_close_for_day("in-stock", after), time(15, 40))

        # 15:35 IST equals 18:05 CST. Valid close on 2026-12-04, premature on 2026-12-07.
        self.assertTrue(
            quote_sessions.closing_quote_available("2026-12-04", "in-stock", "2026-12-04T18:05:00+08:00")
        )
        self.assertFalse(
            quote_sessions.closing_quote_available("2026-12-07", "in-stock", "2026-12-07T18:05:00+08:00")
        )
        self.assertTrue(
            quote_sessions.closing_quote_available("2026-12-07", "in-stock", "2026-12-07T18:10:00+08:00")
        )

        # Market challenger adds 20m buffer: 15:50 IST prior to 2026-12-07 vs 16:00 IST from 2026-12-07.
        ist = ZoneInfo("Asia/Kolkata")
        t_before = datetime.fromtimestamp(equity_market_challenger.available_at("2026-12-04", "in-stock"), ist)
        t_after = datetime.fromtimestamp(equity_market_challenger.available_at("2026-12-07", "in-stock"), ist)
        self.assertEqual((t_before.hour, t_before.minute), (15, 50))
        self.assertEqual((t_after.hour, t_after.minute), (16, 0))

        # Korean pre-open deadline is strictly before 08:00 KST (Nextrade + KRX pre-hours open).
        kr_limit = equity_challenger_trials.deadline("kr-stock", "2026-12-01", [])
        self.assertEqual((kr_limit.hour, kr_limit.minute, kr_limit.second), (8, 0, 0))
        self.assertIn("Nextrade", equity_market_challenger.CLOCK_SOURCES_V2["kr-stock"][1])

    def test_asc_260_split_boundary_for_us_vs_cn_hk(self):
        us_eps = {
            "period_end": "2025-12-31",
            "filed": "2026-02-20",
            "value": 5.0,
            "currency": "USD",
            "accession": "0000320193-26-000010",
            "source_url": SEC_URL,
        }
        # Split between period_end and 10-K filing date is retroactively restated under ASC 260-10-55-12.
        self.assertEqual(
            equity_valuation_check.unadjusted_splits_after_eps(
                "us-stock", us_eps, ["2026-01-15"], "2026-11-27"
            ),
            [],
        )
        # Split on or after filing date is NOT in the filed 10-K EPS and must be flagged.
        self.assertEqual(
            equity_valuation_check.unadjusted_splits_after_eps(
                "us-stock", us_eps, ["2026-02-20", "2026-06-10"], "2026-11-27"
            ),
            ["2026-02-20", "2026-06-10"],
        )
        # A-share and HK filings check all splits strictly after period_end.
        self.assertEqual(
            equity_valuation_check.unadjusted_splits_after_eps(
                "a-share", us_eps, ["2026-01-15"], "2026-11-27"
            ),
            ["2026-01-15"],
        )
        self.assertEqual(
            equity_valuation_check.unadjusted_splits_after_eps(
                "hk-stock", us_eps, ["2026-01-15"], "2026-11-27"
            ),
            ["2026-01-15"],
        )

        # Verify describe_valuation handles negative US EPS with pre-filing restated split cleanly.
        neg_row = {
            "market": "us-stock",
            "goal": "2026-11-27",
            "price_status": "双源相符",
            "fiscal_pe": None,
            "pe_status": "年度盈利非正",
            "current": 50.0,
            "split_dates": ["2026-01-15"],
            "tencent_url": SGE_URL,
            "yahoo_url": SEC_URL,
            "annual_eps": {**us_eps, "value": -2.5},
        }
        desc_clean = equity_stock_challenger.describe_valuation(neg_row, "2026-11-27")
        self.assertEqual(desc_clean["earnings_yield_pct"], -5.0)

        neg_row_post = copy.deepcopy(neg_row)
        neg_row_post["split_dates"] = ["2026-06-10"]
        desc_post = equity_stock_challenger.describe_valuation(neg_row_post, "2026-11-27")
        self.assertIsNone(desc_post["earnings_yield_pct"])

    def test_52_53_week_retail_fiscal_quarter_supported_in_v2_and_ytd_rejected(self):
        # 16-week retail quarter (112 days): 2026-05-11 -> 2026-08-31 vs prior year 2025-05-12 -> 2025-09-01
        facts_16w = [
            {"start": "2026-05-11", "end": "2026-08-31", "val": 5.29},
            {"start": "2025-05-12", "end": "2025-09-01", "val": 4.82},
            # 36-week YTD context in the same filing (~252 days) must never collide
            {"start": "2025-12-22", "end": "2026-08-31", "val": 12.40},
            {"start": "2024-12-23", "end": "2025-09-01", "val": 11.10},
        ]
        pair_v2 = equity_stock_challenger.compared_pair(
            facts_16w, "2026-08-31", annual=False, quarter_bounds=(75, 122)
        )
        self.assertIsNotNone(pair_v2)
        self.assertEqual(pair_v2["current_eps"], 5.29)
        self.assertEqual(pair_v2["prior_eps"], 4.82)

        # Legacy v1 (75, 105) drops 112-day quarters for exact historical replay parity.
        pair_v1 = equity_stock_challenger.compared_pair(
            facts_16w, "2026-08-31", annual=False, quarter_bounds=(75, 105)
        )
        self.assertIsNone(pair_v1)

        # Two-quarter YTD (180 days) without a single-quarter tag must be rejected in v2.
        ytd_only = [
            {"start": "2026-03-04", "end": "2026-08-31", "val": 9.10},
            {"start": "2025-03-05", "end": "2025-09-01", "val": 8.20},
        ]
        self.assertIsNone(
            equity_stock_challenger.compared_pair(
                ytd_only, "2026-08-31", annual=False, quarter_bounds=(75, 122)
            )
        )

    def test_market_challenger_degenerate_variance_and_probability_clamping(self):
        pos = equity_market_challenger.paired([0.02] * 90, handle_degenerate=True)
        neg = equity_market_challenger.paired([-0.02] * 90, handle_degenerate=True)
        zero = equity_market_challenger.paired([0.0] * 90, handle_degenerate=True)
        legacy = equity_market_challenger.paired([0.02] * 90, handle_degenerate=False)
        self.assertEqual(pos["p_one_sided"], 0.0)
        self.assertEqual(neg["p_one_sided"], 1.0)
        self.assertIsNone(zero["p_one_sided"])
        self.assertIsNone(legacy["p_one_sided"])

        start = date(2025, 1, 1)
        series = []
        d = start
        level = 100.0
        while len(series) < 120:
            if d.weekday() < 5:
                level *= 1.01
                series.append([d.isoformat(), round(level, 6)])
            d += timedelta(days=1)
        row = {"id": "idx_SPX", "market": "us-stock", "series": series}
        calendars = {"us-stock": [x[0] for x in series]}
        direction, _, current = equity_market_challenger.forecast_path(
            row, calendars, {}, clamp_probs=True
        )
        self.assertTrue(direction)
        for _, _, new_p, old_p, base_p, local_p in direction:
            for prob in (new_p, old_p, base_p, local_p):
                self.assertGreaterEqual(prob, 0.0)
                self.assertLessEqual(prob, 1.0)
        self.assertGreaterEqual(current["up_probability"], 0.0)
        self.assertLessEqual(current["up_probability"], 1.0)

    def test_commodity_cross_midnight_intraday_tick_validation(self):
        cst = ZoneInfo("Asia/Shanghai")
        received = datetime(2026, 12, 1, 0, 2, 15, tzinfo=cst).astimezone(timezone.utc)
        cross_midnight_tick = datetime(2026, 11, 30, 23, 58, 40, tzinfo=cst)
        future_skew_tick = datetime(2026, 12, 1, 0, 5, 0, tzinfo=cst)
        stale_holiday_tick = datetime(2026, 11, 29, 22, 0, 0, tzinfo=cst)

        self.assertTrue(
            non_equity_commodities.valid_intraday_tick_time(cross_midnight_tick, received)
        )
        self.assertFalse(
            non_equity_commodities.valid_intraday_tick_time(future_skew_tick, received)
        )
        self.assertFalse(
            non_equity_commodities.valid_intraday_tick_time(stale_holiday_tick, received)
        )

    def test_asia_research_window_covers_post_nov_27_sessions(self):
        self.assertGreaterEqual(
            forecast_research_asia.SESSION_RULES["verified_through"], "2027-06-30"
        )
        days = []
        d = date(2026, 9, 1)
        while d <= date(2026, 12, 10):
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        cn_data = {
            "series": {
                "000985": {"rows": [[day, 100.0 + i * 0.1, 100.2 + i * 0.1] for i, day in enumerate(days)]},
                "000993": {"rows": [[day, 200.0 + i * 0.3, 200.5 + i * 0.3] for i, day in enumerate(days)]},
            }
        }
        core = {
            "series": {
                sym: {"bars": [[day, 1000, 1010, 995, 1000 + (i % 5) * 4] for i, day in enumerate(days)]}
                for sym in ("idx_TOPIX", "idx_KS11")
            }
        }
        out = forecast_research_asia.run(
            core, cn_data, "2026-12-10", forecast_research_asia.SESSION_RULES
        )
        self.assertEqual(len(out), 4)
        for item in out:
            self.assertEqual(item["excluded_counts"].get("clock_outside_reviewed_period", 0), 0)
            target_dates = [s["target_date"] for s in item["samples"]]
            self.assertIn("2026-11-30", target_dates)
            self.assertIn("2026-12-10", target_dates)

    def test_cross_market_factors_and_rendered_pages_gate_compliance(self):
        market_ids = {m["id"] for m in cross_market_factors.GLOBAL_EQUITY_MARKETS}
        self.assertEqual(
            market_ids,
            {
                "a-share",
                "hk-stock",
                "us-stock",
                "jp-stock",
                "kr-stock",
                "tw-stock",
                "eu-stock",
                "uk-stock",
                "in-stock",
            },
        )
        self.assertEqual(len(cross_market_factors.CROSS_MARKET_TRANSMISSIONS), 8)
        self.assertEqual(len(cross_market_factors.ASSET_LAYER_MODELS), 5)
        self.assertEqual(len(cross_market_factors.CHANNEL_REGULATORY_UPDATES), 5)

        acc_html = cross_market_factors.render_accuracy_panorama()
        res_html = cross_market_factors.render_research_overview()
        reg_html = cross_market_factors.render_channel_regulatory_matrix()
        for snippet in (acc_html, res_html):
            self.assertIn("韩国股市稳定基金", snippet)
            self.assertIn("国民年金", snippet)
            self.assertIn("801080", snippet)
            self.assertIn("台积电", snippet)
        self.assertIn("10 万元", reg_html)
        self.assertIn("2027-03-21", reg_html)

        css_text = (REPO_ROOT / "scripts/web_assets/app.css").read_text(encoding="utf-8")
        declared_classes = set(re.findall(r"\.([A-Za-z_-][A-Za-z0-9_-]*)", css_text))
        pages = {
            "equity-research.html": equity_research_page.render_from_state(REPO_ROOT),
            "equity-accuracy.html": equity_accuracy_page.render(REPO_ROOT),
            "non-equity-research.html": non_equity_page.render(non_equity_page.read_reports(REPO_ROOT)),
        }
        for name, html in pages.items():
            self.assertEqual(
                len(re.findall(r"<table\b", html)),
                len(re.findall(r'<div class="table-wrap[^"]*">\s*<table\b', html)),
                msg=f"Unwrapped table in {name}",
            )
            used_classes = {
                cls
                for attr in re.findall(r'class="([^"]+)"', html)
                for cls in attr.split()
            }
            missing_css = {c for c in used_classes if c.startswith("xmf-") and c not in declared_classes}
            self.assertEqual(missing_css, set(), msg=f"Missing CSS classes in {name}: {missing_css}")
            visible_text = re.sub(r"<[^>]+>", " ", html)
            self.assertIsNone(
                lint_site.S3_INTERNAL_ENG_LEAK_RE.search(visible_text),
                msg=f"Internal engineering filename leak in {name}",
            )
            self.assertIsNone(
                lint_site.S3_READER_INTERNAL_TERM_RE.search(visible_text),
                msg=f"Internal reader term leak in {name}",
            )

    def test_unified_prompt_budget_and_zero_shell_metacharacters(self):
        prompt_path = REPO_ROOT / "automations/unified-edition.prompt.md"
        text = prompt_path.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 62)
        self.assertIn("韩国股市稳定基金", text)
        self.assertIn("15:40", text)
        self.assertIn("10 万新规", text)
        self.assertIn("ASC 260", text)
        for cmd in re.findall(r"`(__PYTHON_BIN__[^`]+)`", text):
            cleaned = re.sub(r"<[^<>]+>", "PLACEHOLDER", cmd)
            for bad in ("&&", "||", ";", "|", "$(", ">", "<", "2>&1"):
                self.assertNotIn(bad, cleaned)


if __name__ == "__main__":
    unittest.main()

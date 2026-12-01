from __future__ import annotations

import copy
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from scripts import (
    company_event_research,
    cross_market_factors,
    equity_accuracy_page,
    equity_challenger_trials,
    equity_market_challenger,
    equity_research_page,
    equity_sector_challenger,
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
        facts_16w = [
            {"start": "2026-05-11", "end": "2026-08-31", "val": 5.29},
            {"start": "2025-05-12", "end": "2025-09-01", "val": 4.82},
            {"start": "2025-12-22", "end": "2026-08-31", "val": 12.40},
            {"start": "2024-12-23", "end": "2025-09-01", "val": 11.10},
        ]
        pair_v2 = equity_stock_challenger.compared_pair(
            facts_16w, "2026-08-31", annual=False, quarter_bounds=(75, 122)
        )
        self.assertIsNotNone(pair_v2)
        self.assertEqual(pair_v2["current_eps"], 5.29)
        self.assertEqual(pair_v2["prior_eps"], 4.82)

        pair_v1 = equity_stock_challenger.compared_pair(
            facts_16w, "2026-08-31", annual=False, quarter_bounds=(75, 105)
        )
        self.assertIsNone(pair_v1)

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

    def test_deterministic_valuation_and_korea_spillover_calculators(self):
        # 1. After-tax dividend yield
        self.assertAlmostEqual(cross_market_factors.after_tax_dividend_yield(6.0, 20.0), 4.8)
        self.assertAlmostEqual(cross_market_factors.after_tax_dividend_yield(6.0, 28.0), 4.32)
        with self.assertRaises(ValueError):
            cross_market_factors.after_tax_dividend_yield(-1.0, 20.0)
        with self.assertRaises(ValueError):
            cross_market_factors.after_tax_dividend_yield(5.0, 100.0)

        # 2. A/H parity under 20% Southbound dividend tax: exact parity at A = 1.25 * H_CNY
        parity = cross_market_factors.ah_tax_adjusted_parity(12.5, 11.627907, 0.86, h_tax_pct=20.0)
        self.assertAlmostEqual(parity["nominal_ah_ratio"], 1.25, places=4)
        self.assertAlmostEqual(parity["dividend_parity_ah_ratio"], 1.25, places=6)
        self.assertAlmostEqual(parity["tax_adjusted_h_yield_edge_pct"], 0.0, places=3)

        deep_h = cross_market_factors.ah_tax_adjusted_parity(15.0, 10.0, 0.86, h_tax_pct=20.0)
        self.assertGreater(deep_h["tax_adjusted_h_yield_edge_pct"], 35.0)

        # 3. QDII queue break-even premium: 25 days to fill at 10% expected excess -> 0.5 * 0.1 * 10% = 0.5%
        self.assertAlmostEqual(
            cross_market_factors.qdii_queue_breakeven_premium_pct(25, 10.0, trading_days=250), 0.5
        )

        # 4. SGE gold physical parity vs London XAU/USD
        sge = cross_market_factors.sge_parity_premium(784.93, 3627.06, 6.7069)
        self.assertAlmostEqual(sge["parity_cny_per_g"], 3627.06 * 6.7069 / 31.1034768, places=3)
        self.assertAlmostEqual(
            sge["spread_cny_per_g"], 784.93 - sge["parity_cny_per_g"], places=3
        )

        # 5. Korea spillover classifier: pure rescue vs Nov 2026 DDR5 up / NAND down divergence vs broad boom
        rescue = cross_market_factors.classify_korea_spillover(
            stabilization_fund_active=True,
            chip_export_yoy_pct=1.2,
            dram_price_change_pct=-2.0,
            nand_price_change_pct=-4.0,
            krw_usd_change_pct=-2.8,
        )
        self.assertEqual(rescue["regime"], "pure_liquidity_rescue")
        self.assertEqual(rescue["hbm_dram_signal"], "neutral_do_not_chase")
        self.assertIn("韩元显著走弱", rescue["fx_note"])

        nov_2026 = cross_market_factors.classify_korea_spillover(
            stabilization_fund_active=True,
            chip_export_yoy_pct=264.9,
            dram_price_change_pct=13.33,
            nand_price_change_pct=-7.84,
            krw_usd_change_pct=-0.4,
        )
        self.assertEqual(nov_2026["regime"], "memory_divergent_ai_boom")
        self.assertEqual(nov_2026["hbm_dram_signal"], "bullish_verified")
        self.assertEqual(nov_2026["nand_consumer_signal"], "cautious_divergent")

        broad = cross_market_factors.classify_korea_spillover(
            stabilization_fund_active=False,
            chip_export_yoy_pct=45.0,
            dram_price_change_pct=8.0,
            nand_price_change_pct=5.0,
        )
        self.assertEqual(broad["regime"], "broad_semiconductor_upcycle")

    def test_65_sector_catalog_and_frozen_sector_challenger_replay_intact(self):
        drivers = json.loads((REPO_ROOT / "equity/state/sector_drivers.json").read_text(encoding="utf-8"))
        self.assertEqual(len(drivers["industries"]), 54)
        self.assertEqual(len(drivers["csi_industries"]), 11)
        self.assertEqual(len(drivers["industries"]) + len(drivers["csi_industries"]), 65)
        self.assertEqual(set(drivers["classifications"]), {"a-share", "csi", "hk-stock", "us-stock"})
        for row in drivers["industries"] + drivers["csi_industries"]:
            self.assertTrue(row.get("cross_market_and_news"))
            self.assertIsNone(lint_site.S3_INTERNAL_ENG_LEAK_RE.search(row["cross_market_and_news"]))
            self.assertIsNone(lint_site.S3_READER_INTERNAL_TERM_RE.search(row["cross_market_and_news"]))

        # Existing frozen sector_challenger check must still pass byte-for-byte!
        checked = equity_sector_challenger.check(REPO_ROOT)
        self.assertEqual(sum(len(g["sectors"]) for g in checked["groups"]), 65)

    def test_event_ledger_structured_transmission_and_etf_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / company_event_research.STATE).mkdir(parents=True)
            roster = {
                "a-share:688981": {
                    "market": "a-share",
                    "code": "688981",
                    "name": "中芯国际",
                    "moat": "晶圆代工",
                    "updated_at": "2026-11-30",
                }
            }
            (root / company_event_research.DOSSIERS).write_text(json.dumps({"dossiers": roster}))
            (root / company_event_research.MARKET).write_text(
                json.dumps({"cross_market_linkages": {"ah_premium_radar": {"benchmarks": []}}})
            )
            (root / company_event_research.CALENDAR).write_text(
                json.dumps({"policy_briefs": [], "events": []})
            )
            with patch.object(company_event_research, "now", return_value="2026-12-01T08:30:00+08:00"):
                company_event_research.sync(root)
                company_event_research.apply(
                    root,
                    {
                        "events": [
                            {
                                "event_id": "kr_motie_chip_exports_20261201",
                                "title": "韩国11月半导体出口同比增264.9%且DDR5与NAND价格分化",
                                "detail": "韩国产业通商资源部公布11月芯片出口629.8亿美元。",
                                "category": "跨市产业数据",
                                "status": "已公布",
                                "source_url": "https://www.fsc.go.kr/eng/pr010101/83967",
                                "markets": ["kr-stock", "a-share", "hk-stock"],
                                "securities": ["a-share:688981"],
                                "public_at": "2026-12-01T08:05:00+08:00",
                                "published_on": "2026-12-01",
                                "transmission_chain": "韩国服务器存储提价→验证算力服务器需求，消费级NAND回落提示区分细分赛道",
                                "sector_impacts": ["电子", "通信"],
                                "etf_codes": ["512480", "588200"],
                                "falsification": "若后续DRAM合约价转跌或云厂商削减资本开支则证伪",
                            }
                        ]
                    },
                )
            company_event_research.validate(root)
            ev = company_event_research.event_view(root)[0]
            self.assertEqual(ev["etf_codes"], ["512480", "588200"])
            rendered = equity_research_page._events(root, [ev])
            self.assertIn("传导链：", rendered)
            self.assertIn("512480", rendered)

            with patch.object(company_event_research, "now", return_value="2026-12-01T08:35:00+08:00"):
                with self.assertRaises(ValueError):
                    company_event_research.apply(
                        root,
                        {
                            "events": [
                                {
                                    "event_id": "bad_etf_list",
                                    "title": "测试错误列表",
                                    "detail": "测试",
                                    "category": "测试",
                                    "status": "已公布",
                                    "source_url": "https://www.fsc.go.kr/eng/pr010101/83967",
                                    "markets": ["a-share"],
                                    "securities": [],
                                    "etf_codes": [""],
                                }
                            ]
                        },
                    )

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
        self.assertEqual(len(cross_market_factors.NEWS_SHOCK_TAXONOMY), 8)
        self.assertEqual(len(cross_market_factors.ETF_AND_STOCK_VALUATION_MODELS), 10)
        self.assertEqual(len(cross_market_factors.ASSET_LAYER_MODELS), 5)
        self.assertEqual(len(cross_market_factors.CHANNEL_REGULATORY_UPDATES), 5)

        acc_html = cross_market_factors.render_accuracy_panorama()
        res_html = cross_market_factors.render_research_overview()
        reg_html = cross_market_factors.render_channel_regulatory_matrix()
        for snippet in (acc_html, res_html):
            self.assertIn("韩国股市稳定基金", snippet)
            self.assertIn("国民年金", snippet)
            self.assertIn("DDR5", snippet)
            self.assertIn("NAND", snippet)
            self.assertIn("801080", snippet)
            self.assertIn("台积电", snippet)
            self.assertIn("news-shock-taxonomy-table", snippet)
            self.assertIn("etf-stock-valuation-models-table", snippet)
        self.assertIn("10 万元", reg_html)
        self.assertIn("2027-03-21", reg_html)

        css_text = (REPO_ROOT / "scripts/web_assets/app.css").read_text(encoding="utf-8")
        declared_classes = set(re.findall(r"\.([A-Za-z_-][A-Za-z0-9_-]*)", css_text))
        pages = {
            "equity-research.html": equity_research_page.render_from_state(REPO_ROOT),
            "equity-accuracy.html": equity_accuracy_page.render(REPO_ROOT),
            "non-equity-research.html": non_equity_page.render(non_equity_page.read_reports(REPO_ROOT)),
        }
        self.assertIn("全市场 65 个行业篮子驱动查询", pages["equity-research.html"])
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
            missing_css = {c for c in used_classes if c not in declared_classes}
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
            self.assertIsNone(
                lint_site.PCAL_RAW_TIER_RE.search(visible_text),
                msg=f"Raw P0/P1/P2 tier leak in {name}",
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

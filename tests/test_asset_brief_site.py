from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import equity_accuracy_page, equity_forward_trial, lint_site
from scripts.models_v2 import equity_financial_evidence
from scripts.site_builder import asset_brief_view, asset_evidence


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = "2026-12-03T21:39:00+08:00"
AFTER = "2026-12-04T14:29:00+08:00"


class AssetBriefSiteTests(unittest.TestCase):
    def test_overview_displays_separate_clocks_and_only_its_market(self):
        event = {
            "id": "event-a", "title": "后续港股事实", "status": "已核", "markets": ["hk-stock"],
            "published_at": "2026-12-04", "available_at": AFTER, "url": "https://www.hkex.com.hk/notice",
            "valuation": "估值待核", "evaluation": "条件观察", "forecast": "尚无登记",
        }
        brief = {"edition_id": "2026-12-03_1800", "as_of": CUTOFF, "research_cutoff": AFTER, "events": [event]}
        updates = {
            "hk-stock": (datetime.fromisoformat(AFTER), "2026-12-04-afternoon-hk-stock.html", "港股已核材料"),
            "us-stock": (datetime.fromisoformat(AFTER), "2026-12-04-afternoon-us-stock.html", "美股已核材料"),
        }
        page = asset_brief_view.render_overview(brief, updates, market="hk-stock", base_prefix="../")
        for text in ("正式研报截点", "2026-12-03 21:39:00", "后续研究截至", "2026-12-04 14:29:00",
                     "截点后核查", "后续港股事实", "尚无登记", "../research/2026-12-04-afternoon-hk-stock.html"):
            self.assertIn(text, page)
        self.assertNotIn("美股已核材料", page)
        self.assertNotIn("后续港股事实", asset_brief_view.render_overview(brief, updates, market="us-stock"))
        self.assertIn("../asset-news.html?market=hk-stock#asset-news-index", page)
        event["available_at"] = "2026-12-03T21:39:00.000001+08:00"
        self.assertIn("截点后核查", asset_brief_view.render_overview(brief, updates, market="hk-stock"))
        event["available_at"] = "2026-12-03"
        self.assertNotIn("截点后核查", asset_brief_view.render_overview(brief, {}, market="hk-stock"))

    def test_home_distinguishes_formal_registry_research_watch_and_unverified_search(self):
        brief = {"as_of": CUTOFF, "summary": {
            "registry_count": 791, "asset_count": 792, "verified_news_pairs": 0,
            "latest_news_search": {"received_at": AFTER, "sources": 57, "complete": 4, "failed": 6, "candidates": 279},
        }}
        page = asset_brief_view.render_overview(brief, {})
        for text in ("正式登记 791", "共展示 792", "57 个入口", "4 个完整覆盖时窗", "6 个失败", "279 条候选"):
            self.assertIn(text, page)
        self.assertNotIn("279 条候选", asset_brief_view.render_overview(brief, {}, market="gold"))

    def test_reader_section_gate_rejects_hidden_or_commented_expected_html(self):
        section = '<section id="research-brief"><div>真正的分母</div></section>'
        altered = section.replace("真正的分母", "篡改数字")
        self.assertTrue(lint_site._matches_visible_section(f"<main>{section}</main>", "research-brief", section))
        for inactive in (f"<!--{section}-->", f"<template>{section}</template>", f"<div hidden>{section}</div>",
                         f'<div style="margin:0; Display: NONE !important">{section}</div>'):
            with self.subTest(inactive=inactive):
                self.assertFalse(lint_site._matches_visible_section(altered + inactive, "research-brief", section))

    def test_fund_secondary_primary_retail_and_stale_nav_are_distinct(self):
        row = {"kind": "listed_fund", "fund_receipts": {
            "same_day_comparison_ready": True, "target_observation": "2026-12-02", "latest_session_comparison": None,
        }, "fund_execution": {
            "exchange": "sse", "secondary_trading": {"status": "suspension_recorded", "open_verified": False,
                                                      "source": {"url": "https://www.sse.com.cn/notice/suspension"}},
            "primary_creation_redemption": {"source": {"url": "https://www.sse.com.cn/notice/creation"}},
            "retail_sales": {"status": "dated_terms_only", "reference": {"source": {"url": "https://www.sse.com.cn/notice/terms"}}},
        }}
        page = asset_evidence._data_summary(row)
        for text in ("存档，本期配对待核", "场内停牌时段", "一级市场申赎凭证", "当日可售待核"):
            self.assertIn(text, page)
        self.assertNotIn("场内开放已有凭证", page)

    def test_market_review_does_not_enable_other_markets_financial_records(self):
        stocks = [{"market": "a-share", "code": "600519"}, {"market": "us-stock", "code": "CRM"}]

        def revisions(_data, market, cutoff):
            if cutoff == CUTOFF:
                return {}
            return {"us-stock:CRM": ("new", None)} if market == "us-stock" else {"a-share:600519": ("new", None)}

        with (
            patch.object(equity_financial_evidence, "read_releases", return_value={"files": True}),
            patch.object(equity_financial_evidence, "select_releases", side_effect=revisions),
            patch.object(equity_financial_evidence, "fundamental_assessment", return_value={"reported": True}),
        ):
            asset_evidence.add_later_financials(stocks, ROOT, CUTOFF, {"non-equity": AFTER})
            self.assertTrue(all("later_fundamentals" not in stock for stock in stocks))
            asset_evidence.add_later_financials(stocks, ROOT, CUTOFF, {"us-stock": AFTER})
        self.assertNotIn("later_fundamentals", stocks[0])
        self.assertEqual(stocks[1]["later_fundamentals"], {"reported": True})

    def test_dated_research_links_are_independent_of_latest_pages(self):
        with TemporaryDirectory() as folder:
            site = Path(folder)
            research = site / "research"
            research.mkdir()
            historical = research / "2026-12-01-publication-review.html"
            historical.write_text('<a href="../daily/gold-latest.html">11 月 30 日黄金晚报</a>'
                                  '<a href="../asset-news.html">资产目录</a>')
            hk = research / "2026-12-03-hk-stock-1800-2026-12-04-price-review.html"
            hk.write_text('<nav><a href="../daily/hk-stock-latest.html">港股日报</a></nav>'
                          '<a href="../asset-news.html">逐标的证据</a>')
            (research / asset_evidence.LATE_EQUITY_PAGE).write_text("<h1>固定后续证据</h1>")
            asset_evidence.pin_research_links(site)
            self.assertIn("../daily/gold-2026-11-30-1800.html", historical.read_text())
            self.assertIn("../asset-news.html", historical.read_text())
            self.assertIn("../daily/hk-stock-2026-12-03-1800.html", hk.read_text())
            self.assertIn(asset_evidence.LATE_EQUITY_PAGE + "?market=hk-stock#dated-equity-evidence-index", hk.read_text())

    def test_settled_report_displays_distinct_reference_and_settlement_sources(self):
        report = equity_forward_trial.verify_saved(ROOT)
        example = next(row for row in report["rows"]
                       if row["key"] == "index:a-share:csi300_200w" and row["target_date"] == "2026-12-01")
        self.assertEqual(example["settlement"]["observed_close"], 4082.27)
        result = equity_accuracy_page.forward({**report, "rows": [example]})
        self.assertIn("endDate=20261130", result)
        self.assertIn("endDate=20261201", result)
        self.assertIn("4,082.27 点", result)
        self.assertIn("终值出处 1", result)
        self.assertIn("结算记录 · 北京时间", result)

    def test_conflicting_fund_models_stay_as_parallel_scenarios(self):
        fund = {"fund_assessment": {
            "nav_comparison": {"status": "pending"},
            "forecast": {"risk_status": "pending"},
        }}
        model = {"mispricing_pct": 7.73, "horizon_txt": "5日 -2%～+3%", "drivers_txt": "模型因子",
                 "model_cases": [{"label": "权益模型", "value": -6.49}, {"label": "商品模型", "value": 7.73}]}
        assessed = asset_evidence.fund_model_display(fund, model)
        self.assertEqual(assessed.get("valuation_label"), "模型情景分歧")
        self.assertIsNone(assessed.get("mispricing_pct"))
        self.assertEqual(assessed.get("horizon_txt"), "")
        self.assertEqual(assessed.get("reference_cases"), model["model_cases"])
        self.assertNotIn("7.73%", asset_evidence.fund_model_chips(assessed))


if __name__ == "__main__":
    unittest.main()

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

    def test_asset_page_prioritizes_current_evidence_without_carrying_forward_prior_rating(self):
        usual = {"id": "a-share:600519", "kind": "stock", "venue": "a-share", "code": "600519",
                 "name": "贵州茅台", "topics": [], "models": {}}
        current = {**usual, "id": "us-stock:CRM", "venue": "us-stock", "code": "CRM", "name": "赛富时"}
        event = {"title": "赛富时财报已收", "available_at": AFTER, "status": "财务指标已核", "markets": ["us-stock"],
                 "valuation": "同样本复算为 −9.16%", "evaluation": "营业利润率与现金率单独核算",
                 "forecast": "等待独立登记"}
        old_output = {"valuation": {"status": "旧班估值", "value": "−8.28%"}}
        later = {**current, "market": "us-stock", "events": [event], "outputs": old_output}
        unchanged = {**usual, "market": "a-share", "outputs": old_output}
        matrix = {"edition_id": "2026-12-03_1800", "as_of_cst": CUTOFF, "assets": [usual, current],
                  "news_source_routes": {}}
        brief = {"as_of": CUTOFF, "research_cutoff": AFTER, "assets": [unchanged, later]}
        updates = {venue: (datetime.fromisoformat(AFTER), f"2026-12-04-afternoon-{venue}.html", "已核研究")
                   for venue in asset_brief_view.MARKETS}
        page = asset_evidence.render_matrix(matrix, {}, brief=brief, updates=updates)
        self.assertIn("研究资料截至 <time datetime=", page)
        self.assertIn("2026-12-04 14:29:00", page)
        self.assertNotIn(matrix["edition_id"], page)
        self.assertNotIn("−8.28%", page)
        self.assertIn("−9.16%", page)
        self.assertIn('href="research/2026-12-04-afternoon-us-stock.html">美股研报', page)
        self.assertIn("本轮暂无逐标的新证据", page)
        self.assertLess(page.index('data-asset-id="us-stock:CRM"'), page.index('data-asset-id="a-share:600519"'))
        for _, filename, _ in updates.values():
            self.assertIn(f'href="research/{filename}"', page)

    def test_same_beijing_date_keeps_exact_model_clock_and_comparison_label(self):
        model_at = "2026-12-03T20:20:00Z"  # 12 月 4 日 04:20 北京时间
        compare = {"title": "公司财报对照", "available_at": AFTER, "role": "comparison",
                   "status": "仅作对照 · 不登记方向", "evaluation": "等候同日持仓权重"}
        asset = {"events": [compare], "outputs": {"valuation": {"status": "模型情景", "value": "4.5%"}}}
        section = asset_brief_view.asset_summary(asset, model_at, research_cutoff=AFTER)
        self.assertIn("仅作对照 · 不登记方向", section)
        self.assertIn("2026-12-04 04:20:00", section)
        self.assertIn("4.5%", section)
        self.assertLess(section.index("仅作对照"), section.index("模型截点"))

    def test_current_received_quote_matches_exact_asset_and_retains_historical_model_clock(self):
        market = "a-share"
        tape = {"observed_through": "2026-12-04T16:30:00+08:00", "markets": {market: {"quotes": [
            {"asset_id": "idx_sh000001", "value": 3618.689, "digits": 2, "unit": "点", "change_pct": -1.24,
             "basis": "交易所收盘", "observed_at": "2026-12-04", "source_ids": ["sse"]},
        ]}}, "sources": {"sse": {"url": "https://www.sse.com.cn/market/"}}}
        market_index = {"id": "idx_sh000001", "kind": "index", "venue": market, "code": "000001",
                        "name": "上证指数", "topics": [], "models": {}}
        old = {"evaluation": {"status": "旧班评级", "value": "80 分"}}
        matrix = {"edition_id": "2026-12-03_1800", "as_of_cst": CUTOFF, "assets": [market_index], "news_source_routes": {}}
        brief = {"as_of": CUTOFF, "assets": [{**market_index, "market": market, "outputs": old}]}
        result = asset_evidence.render_matrix(matrix, {}, brief=brief, market_tape=tape)
        for expected in ("16:30:00", "3,618.69 点", "-1.24%", "交易所收盘", "2026-12-04</time>",
                         'href="https://www.sse.com.cn/market/">行情来源 1', "待复算"):
            self.assertIn(expected, result)
        self.assertNotIn("80 分", result)
        self.assertNotIn("本轮暂无逐标的新证据", result)
        tape["markets"][market]["quotes"][0]["asset_id"] = "unregistered"
        self.assertNotIn("3,618.69 点", asset_evidence.render_matrix(matrix, {}, brief=brief, market_tape=tape))

    def test_source_table_compares_receipt_instants_across_time_zones(self):
        routes = {"news_source_routes": {"official": {"url": "https://www.sse.com.cn/press", "topics": ["policy"]}}}
        formal = {"official": [{"state": "正式查询", "batch_received_at": "2026-12-04T13:00:00+08:00"}]}
        supplemental = {"official": {"state": "取得线索", "query_url": "https://www.sse.com.cn/earliest",
                                     "batch_received_at": "2026-12-04T07:10:00+00:00", "window_complete": False}}
        page = asset_evidence._source_directory(routes, {"policy": "政策"}, formal, supplemental)
        self.assertIn("取得线索 · 查询窗口未完整覆盖", page)
        self.assertIn("2026-12-04 15:10:00", page)
        self.assertIn("https://www.sse.com.cn/earliest", page)
        self.assertNotIn("正式查询", page)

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

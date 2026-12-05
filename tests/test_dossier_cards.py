"""Regression tests for full-universe four-section dossier cards & verification."""

from pathlib import Path
import unittest

from scripts import asset_research_brief, build_site, verify_card_evidence
from scripts.site_builder import asset_brief_view, dossier_cards

REPO_ROOT = Path(__file__).resolve().parents[1]


class DossierCardsTests(unittest.TestCase):
    def test_all_793_assets_have_four_section_cards_and_explicit_gaps(self) -> None:
        report = verify_card_evidence.verify_brief_and_site(REPO_ROOT)
        s = report["summary"]
        self.assertTrue(s["passed"], report["errors"])
        self.assertEqual(s["registered_assets"], 791)
        self.assertEqual(s["watch_only_assets"], 2)
        self.assertEqual(s["total_assets"], 793)
        self.assertEqual(s["four_section_complete_rate"], 1.0)
        self.assertEqual(s["explicit_gap_rate"], 1.0)
        self.assertEqual(s["cross_day_violations"], 0)

    def test_same_day_fund_nav_and_159509_historical_boundary(self) -> None:
        brief = asset_research_brief.build_research_brief(REPO_ROOT)
        by_code = {a["code"]: a for a in brief["assets"]}
        for code, pct in (("513980", "-1.42%"), ("513970", "-0.82%"), ("03152", "+0.02%")):
            card = by_code[code]["dossier_card"]
            self.assertTrue(card["same_day_paired"], code)
            self.assertIn(pct, card["sections"]["valuation"], code)
            self.assertNotIn("未取得同估值日官净配对", card["sections"]["valuation"], code)
            self.assertTrue(card.get("valuation_links"), code)
            if code in ("513980", "513970"):
                self.assertIn("站内观察分类", card["sections"]["conditional_view"], code)
                self.assertIn("交易成本", card["sections"]["conditional_view"], code)
                self.assertNotIn("高溢价", card["sections"]["conditional_view"], code)

        c03152 = by_code["03152"]["dossier_card"]
        self.assertTrue(c03152["has_dual_source_close"])
        self.assertIn("1139.8329", c03152["sections"]["valuation"])
        self.assertIn("站内观察分类", c03152["sections"]["conditional_view"])
        self.assertNotIn("基金收盘价未完成双独立数据源交叉印证", c03152["sections"]["evidence_and_gaps"])
        html_03152 = asset_brief_view.asset_summary(
            by_code["03152"], brief["as_of"], research_cutoff=brief["research_cutoff"],
        )
        self.assertNotIn("本轮暂无逐标的新证据", html_03152)
        self.assertIn("统一模型的估值、评级与预测待复算", html_03152)

        only_close = next(
            a for a in brief["assets"]
            if a.get("kind") in {"listed_fund", "lof"} and a["dossier_card"].get("has_dual_source_close") and not a["dossier_card"].get("same_day_paired")
        )
        self.assertNotIn("基金收盘价未完成双独立数据源交叉印证", only_close["dossier_card"]["sections"]["evidence_and_gaps"])
        self.assertIn("双源收盘", only_close["dossier_card"]["sections"]["valuation"])
        self.assertNotIn("本轮暂无逐标的新证据", asset_brief_view.asset_summary(only_close, brief["as_of"], research_cutoff=brief["research_cutoff"]))

        card_159509 = by_code["159509"]["dossier_card"]
        self.assertFalse(card_159509["same_day_paired"])
        self.assertIn("2026-12-03", card_159509["sections"]["valuation"])
        self.assertIn("2.0137", card_159509["sections"]["valuation"])
        self.assertIn("严禁跨日拼算", card_159509["sections"]["valuation"])
        self.assertIn("当日真实折溢价未知", card_159509["sections"]["conditional_view"])
        self.assertLess(card_159509["verified_source_count"], 5)

        otc = next(a for a in brief["assets"] if a.get("kind") == "otc_fund")
        self.assertIn("场内折溢价：不适用", otc["dossier_card"]["sections"]["valuation"])

        dossier_ids = frozenset(str(a["id"]) for a in brief["assets"])
        self.assertNotIn("a-share:688347", dossier_ids)
        self.assertNotIn("a-share:003816", dossier_ids)
        self.assertEqual(
            build_site._dossier_link("a-share:688347", dossier_ids, fallback_html='<span class="etf-chan-tag">仅作 A/H 比较</span>'),
            '<span class="etf-chan-tag">仅作 A/H 比较</span>',
        )
        cp_link = build_site._dossier_link("channel_product:bonds:159600/511070", dossier_ids, prefix="../", label="产品资料卡")
        self.assertIn("channel_product%3Abonds%3A159600%2F511070", cp_link)

    def test_dynamic_edition_gold_unlocked_and_zero_verified_sources(self) -> None:
        card = dossier_cards.build_dossier_card(
            {"id": "cmd_XAU", "code": "XAU", "name": "伦敦金", "kind": "commodity", "market": "gold"},
            {"model_rows": [{"conditions": {"gold_locked": False}}], "remaining_checks": []},
            {"valuation": "实际利率锚", "target": "现货收益"},
            {"evaluation": {"status": "条件评估", "summary": "测试期"}, "valuation": {"status": "待核", "summary": ""}, "forecast": {"status": "目标待登记"}},
            [],
            [{"label": "路透查询", "status": "本期无可核查询记录"}],
            "2026-11-20T18:00:00+08:00",
            edition_id="2026-11-20_1800",
        )
        self.assertEqual(card["edition_id"], "2026-11-20_1800")
        self.assertEqual(card["verified_source_count"], 0)
        self.assertIn("2026-11-20_1800", card["sections"]["evaluation"])
        self.assertIn("红灯未锁定", card["sections"]["evaluation"])
        self.assertIn("当前零可用直接原件", card["sections"]["evidence_and_gaps"])
        self.assertNotIn("已核凭证覆盖完整", card["sections"]["evidence_and_gaps"])

        dual_only = dossier_cards.build_dossier_card(
            {"id": "fund:us-stock:TEST", "code": "TEST", "name": "测试ETF", "kind": "listed_fund", "market": "us-stock"},
            {"model_rows": [], "remaining_checks": ["fund_close_delivered_by_fewer_than_two_independent_sources", "fund_price_nav_does_not_have_a_verified_same_day_pair"]},
            {"valuation": "双源收盘与同日净值", "target": "净值与价差"},
            {"evaluation": {"status": "待核", "summary": ""}, "valuation": {"status": "待核", "summary": ""}, "forecast": {"status": "目标待登记"}},
            [],
            [],
            "2026-12-03T18:00:00+08:00",
            post_fund_info={"day": "2026-12-04", "has_dual_source_close": True, "close": 12.34, "same_day_nav": False, "currency": "USD", "close_url": "https://example.com/close"},
        )
        self.assertTrue(dual_only["has_dual_source_close"])
        self.assertFalse(dual_only["same_day_paired"])
        self.assertIn("双源收盘 12.34 USD", dual_only["sections"]["valuation"])
        self.assertEqual(dual_only["valuation_links"], [{"label": "收盘原件", "url": "https://example.com/close"}])
        self.assertNotIn("基金收盘价未完成双独立数据源交叉印证", dual_only["sections"]["evidence_and_gaps"])
        self.assertIn("刊后双源收盘原件", dual_only["sections"]["evidence_and_gaps"])


if __name__ == "__main__":
    unittest.main()

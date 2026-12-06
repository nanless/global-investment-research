"""Regression tests for full-universe four-section dossier cards & verification."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import asset_research_brief, build_site, verify_card_evidence
from scripts.site_builder import asset_brief_view, dossier_cards

REPO_ROOT = Path(__file__).resolve().parents[1]


class DossierCardsTests(unittest.TestCase):
    def test_live_universe_dossier_cards_satisfy_completeness_and_zero_contradiction_invariants(self) -> None:
        report = verify_card_evidence.verify_brief_and_site(REPO_ROOT)
        s = report["summary"]
        self.assertTrue(s["passed"], report["errors"])
        self.assertGreater(s["registered_assets"], 0)
        self.assertGreaterEqual(s["watch_only_assets"], 0)
        self.assertEqual(s["total_assets"], s["registered_assets"] + s["watch_only_assets"])
        self.assertEqual(s["four_section_complete_cards"], s["total_assets"])
        self.assertEqual(s["four_section_complete_rate"], 1.0)
        self.assertEqual(s["explicit_gap_rate"], 1.0)
        self.assertEqual(s["cross_day_violations"], 0)

    def test_live_fund_and_deeplink_invariants_without_hardcoded_edition_numbers(self) -> None:
        brief = asset_research_brief.build_research_brief(REPO_ROOT)
        assets = brief["assets"]
        self.assertGreater(len(assets), 0)

        paired_funds = [a for a in assets if a["dossier_card"].get("same_day_paired")]
        for asset in paired_funds:
            aid = asset["id"]
            card = asset["dossier_card"]
            self.assertIn("同日折溢价", card["sections"]["valuation"], aid)
            self.assertNotIn("未取得同估值日官净配对", card["sections"]["valuation"], aid)
            self.assertNotIn("缺同估值日官净配对", card["sections"]["valuation"], aid)
            self.assertIn("站内观察分类", card["sections"]["conditional_view"], aid)
            self.assertNotIn("基金收盘价未完成双独立数据源交叉印证", card["sections"]["evidence_and_gaps"], aid)
            summary_html = asset_brief_view.asset_summary(
                asset, brief["as_of"], research_cutoff=brief["research_cutoff"],
            )
            self.assertNotIn("本轮暂无逐标的新证据", summary_html, aid)

        dual_close_only = [
            a for a in assets
            if a.get("kind") in {"listed_fund", "lof"}
            and a["dossier_card"].get("has_dual_source_close")
            and not a["dossier_card"].get("same_day_paired")
        ]
        for asset in dual_close_only[:5]:
            aid = asset["id"]
            card = asset["dossier_card"]
            self.assertNotIn("基金收盘价未完成双独立数据源交叉印证", card["sections"]["evidence_and_gaps"], aid)
            self.assertIn("双源收盘", card["sections"]["valuation"], aid)
            self.assertNotRegex(card["sections"]["valuation"], r"同日折溢价\s*[+-]?\d", aid)
            self.assertNotIn(
                "本轮暂无逐标的新证据",
                asset_brief_view.asset_summary(asset, brief["as_of"], research_cutoff=brief["research_cutoff"]),
                aid,
            )

        unpaired_funds = [
            a for a in assets
            if a.get("kind") in {"listed_fund", "lof"} and not a["dossier_card"].get("same_day_paired")
        ]
        self.assertTrue(unpaired_funds)
        for asset in unpaired_funds[:10]:
            aid = asset["id"]
            card = asset["dossier_card"]
            self.assertNotRegex(card["sections"]["valuation"], r"同日折溢价\s*[+-]?\d", aid)
            self.assertIn("当日真实折溢价未知", card["sections"]["conditional_view"], aid)

        otc_funds = [a for a in assets if a.get("kind") == "otc_fund"]
        self.assertTrue(otc_funds)
        for otc in otc_funds:
            self.assertIn("场内折溢价：不适用", otc["dossier_card"]["sections"]["valuation"], otc["id"])

        dossier_ids = frozenset(str(a["id"]) for a in assets)
        self.assertEqual(
            build_site._dossier_link(
                "nonexistent:000000",
                dossier_ids,
                fallback_html='<span class="etf-chan-tag">仅作 A/H 比较</span>',
            ),
            '<span class="etf-chan-tag">仅作 A/H 比较</span>',
        )
        bond_cp = next(
            (aid for aid in sorted(dossier_ids) if aid.startswith("channel_product:bonds:")),
            None,
        )
        self.assertIsNotNone(bond_cp)
        cp_link = build_site._dossier_link(bond_cp, dossier_ids, prefix="../", label="产品资料卡")
        self.assertIn("asset-news.html?asset_id=channel_product%3Abonds%3A", cp_link)

    def test_synthetic_dec03_nav_precision_and_historical_boundary_regressions(self) -> None:
        cutoff = "2026-12-03T21:39:00+08:00"
        research_cutoff = "2026-12-04T18:00:00+08:00"
        method = {"valuation": "同估值日官净配对", "target": "净值与价差"}
        outputs = {
            "evaluation": {"status": "待核", "summary": ""},
            "valuation": {"status": "待核", "summary": ""},
            "forecast": {"status": "目标待登记"},
        }
        base_proof = {
            "model_rows": [],
            "remaining_checks": [
                "fund_close_delivered_by_fewer_than_two_independent_sources",
                "fund_price_nav_does_not_have_a_verified_same_day_pair",
            ],
        }

        cases = (
            ("fund:a-share:513980", "513980", "港股通科技ETF", "a-share", "CNY", 0.452, 0.4585, "-1.42%", "0.4585"),
            ("fund:a-share:513970", "513970", "恒生消费ETF", "a-share", "CNY", 0.807, 0.8137, "-0.82%", "0.8137"),
            ("fund:hk-stock:03152", "03152", "博时港元货币ETF", "hk-stock", "HKD", 1140.1, 1139.8329, "+0.02%", "1139.8329"),
        )
        for aid, code, name, market, ccy, close_px, nav_px, expected_pct, expected_nav in cases:
            with self.subTest(code=code):
                asset = {"id": aid, "code": code, "name": name, "kind": "listed_fund", "market": market}
                card = dossier_cards.build_dossier_card(
                    asset,
                    base_proof,
                    method,
                    outputs,
                    [],
                    [],
                    cutoff,
                    edition_id="2026-12-03_1800",
                    post_fund_info={
                        "day": "2026-12-04",
                        "has_dual_source_close": True,
                        "same_day_nav": True,
                        "close": close_px,
                        "nav": nav_px,
                        "currency": ccy,
                        "close_url": f"https://example.com/{code}/close",
                        "nav_url": f"https://example.com/{code}/nav",
                    },
                )
                self.assertTrue(card["same_day_paired"])
                self.assertTrue(card["has_dual_source_close"])
                self.assertIn(expected_pct, card["sections"]["valuation"])
                self.assertIn(expected_nav, card["sections"]["valuation"])
                self.assertNotIn("未取得同估值日官净配对", card["sections"]["valuation"])
                self.assertNotIn("基金收盘价未完成双独立数据源交叉印证", card["sections"]["evidence_and_gaps"])
                self.assertEqual(len(card["valuation_links"]), 2)
                self.assertIn("站内观察分类", card["sections"]["conditional_view"])
                self.assertIn("交易成本", card["sections"]["conditional_view"])
                if code in ("513980", "513970"):
                    self.assertNotIn("高溢价", card["sections"]["conditional_view"])
                rendered_dl = dossier_cards.render_dossier_card_html(card)
                self.assertIn(f'data-dossier-id="{aid}"', rendered_dl)
                self.assertIn('<a href="https://', rendered_dl)
                summary_html = asset_brief_view.asset_summary(
                    {**asset, "dossier_card": card, "outputs": outputs},
                    cutoff,
                    research_cutoff=research_cutoff,
                )
                self.assertNotIn("本轮暂无逐标的新证据", summary_html)
                if code == "03152":
                    self.assertIn("统一模型的估值、评级与预测待复算", summary_html)

        # Synthetic 159509: historical NAV must never be cross-day paired and query routes must not inflate verified count
        query_sources = [
            {"label": f"查询入口{i}", "status": "取得线索 · 查询窗口未完整覆盖", "url": f"https://example.com/q/{i}"}
            for i in range(20)
        ]
        card_159509 = dossier_cards.build_dossier_card(
            {"id": "fund:a-share:159509", "code": "159509", "name": "纳指科技ETF", "kind": "listed_fund", "market": "a-share"},
            base_proof,
            method,
            outputs,
            [],
            query_sources,
            cutoff,
            edition_id="2026-12-03_1800",
            post_fund_info={
                "day": "2026-12-04",
                "has_dual_source_close": True,
                "same_day_nav": False,
                "close": 2.687,
                "hist_nav_day": "2026-12-03",
                "hist_nav_val": 2.0137,
                "currency": "CNY",
                "close_url": "https://example.com/159509/close",
                "hist_nav_url": "https://example.com/159509/nav",
            },
        )
        self.assertFalse(card_159509["same_day_paired"])
        self.assertTrue(card_159509["has_dual_source_close"])
        self.assertIn("2026-12-03", card_159509["sections"]["valuation"])
        self.assertIn("2.0137", card_159509["sections"]["valuation"])
        self.assertIn("严禁跨日拼算", card_159509["sections"]["valuation"])
        self.assertNotRegex(card_159509["sections"]["valuation"], r"同日折溢价\s*[+-]?\d")
        self.assertIn("当日真实折溢价未知", card_159509["sections"]["conditional_view"])
        self.assertEqual(card_159509["verified_source_count"], 1)  # only the dual-source close receipt, never 20 query routes
        self.assertNotIn("已核直接凭证 20 项", card_159509["sections"]["evidence_and_gaps"])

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

    def test_verify_card_evidence_html_invariants_without_hardcoded_codes(self) -> None:
        cutoff = "2026-12-03T21:39:00+08:00"
        method = {"valuation": "同估值日官净配对", "target": "净值与价差"}
        outputs = {
            "evaluation": {"status": "待核", "summary": ""},
            "valuation": {"status": "待核", "summary": ""},
            "forecast": {"status": "目标待登记"},
        }
        proof = {"model_rows": [], "remaining_checks": ["fund_price_nav_does_not_have_a_verified_same_day_pair"]}

        paired_asset = {"id": "fund:a-share:999001", "code": "999001", "name": "测试同日ETF", "kind": "listed_fund", "market": "a-share"}
        paired_card = dossier_cards.build_dossier_card(
            paired_asset, proof, method, outputs, [], [], cutoff, edition_id="2026-12-03_1800",
            post_fund_info={
                "day": "2026-12-04", "has_dual_source_close": True, "same_day_nav": True,
                "close": 1.005, "nav": 1.000, "currency": "CNY",
                "close_url": "https://example.com/c", "nav_url": "https://example.com/n",
            },
        )
        otc_asset = {"id": "fund:a-share:000001", "code": "000001", "name": "测试场外基金", "kind": "otc_fund", "market": "a-share"}
        otc_card = dossier_cards.build_dossier_card(otc_asset, proof, method, outputs, [], [], cutoff, edition_id="2026-12-03_1800")

        fake_brief = {
            "summary": {"registry_count": 2},
            "assets": [
                {**paired_asset, "dossier_card": paired_card},
                {**otc_asset, "dossier_card": otc_card},
            ],
        }
        with TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "channels").mkdir()
            rows_html = (
                f'<tr data-asset-id="{paired_asset["id"]}"><td>{dossier_cards.render_dossier_card_html(paired_card)}</td></tr>'
                f'<tr data-asset-id="{otc_asset["id"]}"><td>{dossier_cards.render_dossier_card_html(otc_card)}</td></tr>'
            )
            (site / "asset-news.html").write_text(f"<table>{rows_html}</table>", encoding="utf-8")
            (site / "screener.html").write_text("仅作 A/H 比较", encoding="utf-8")
            (site / "etfs.html").write_text('asset-news.html?asset_id=fund%3Aa-share%3A999001', encoding="utf-8")
            (site / "channels/bonds.html").write_text("channel_product%3Abonds", encoding="utf-8")
            (site / "channels/qdii_mrf.html").write_text('asset-news.html?asset_id=fund%3Aa-share%3A000001', encoding="utf-8")
            (site / "non-equity-research.html").write_text("asset-news.html", encoding="utf-8")

            with patch.object(verify_card_evidence, "build_research_brief", return_value=fake_brief):
                ok = verify_card_evidence.verify_brief_and_site(REPO_ROOT, site_dir=site)
            self.assertTrue(ok["summary"]["passed"], ok["errors"])
            self.assertEqual(ok["summary"]["html_matched_dossier_ids"], 2)
            self.assertEqual(ok["summary"]["deep_links_checked"], 2)

            # Inject a contradicting header on the paired fund and verify it is caught
            bad_html = (site / "asset-news.html").read_text(encoding="utf-8").replace(
                f'<tr data-asset-id="{paired_asset["id"]}"><td>',
                f'<tr data-asset-id="{paired_asset["id"]}"><td><p>本轮暂无逐标的新证据</p>',
            )
            (site / "asset-news.html").write_text(bad_html, encoding="utf-8")
            with patch.object(verify_card_evidence, "build_research_brief", return_value=fake_brief):
                bad = verify_card_evidence.verify_brief_and_site(REPO_ROOT, site_dir=site)
            self.assertFalse(bad["summary"]["passed"])
            self.assertIn("same_day_card_header", {e["rule"] for e in bad["errors"]})


if __name__ == "__main__":
    unittest.main()

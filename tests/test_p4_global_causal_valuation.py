"""Phase P4 comprehensive tests: Six-Ring Global Causal Factor Graph, Open-World News/Liquidity
Engine, 4-Layer A-Share Valuation & Risk Cones (12 indices / 31 sectors / 116 ETFs / 76 stocks),
zero-key regional/fundamental providers, and portal HTML/compliance invariants.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from models_v2 import ashare_valuation, factor_graph, news_liquidity_engine
from providers import ashare_fundamentals, regional_spillover
import run_realtime_evaluation
from site_builder import ashare_causal_panel, realtime_eval_panel


class PhaseP4GlobalCausalValuationTests(unittest.TestCase):
    def test_factor_graph_schema_and_exact_additive_saturation_bridge(self) -> None:
        valid_indices = {r["code"] for r in factor_graph.A_SHARE_INDICES}
        valid_sectors = set(factor_graph.SHENWAN_L1.values())
        self.assertGreaterEqual(len(factor_graph.FACTOR_NODES), 50)
        for nid, node in factor_graph.FACTOR_NODES.items():
            for idx_code in node.index_betas:
                self.assertIn(idx_code, valid_indices, f"{nid} invalid index {idx_code}")
            for sec_zh in node.sector_betas:
                self.assertIn(sec_zh, valid_sectors, f"{nid} invalid sector {sec_zh}")
        for code, overrides in factor_graph.STOCK_EXPOSURE_OVERRIDES.items():
            for nid in overrides:
                self.assertIn(nid, factor_graph.FACTOR_NODES, f"{code} invalid override {nid}")

        # Opposite-sign large liquidity vs news impulses must NEVER explode or flip signs
        prop = factor_graph.propagate_node_impulses(
            {"US_REAL_RATE_SHOCK": 1.8, "CN_NATIONAL_TEAM_PUT": 1.75},
            {"US_REAL_RATE_SHOCK": 1.0, "CN_NATIONAL_TEAM_PUT": 1.0},
            direct_shocks=[{"node_id": "ETF_QDII_PREMIUM_HALT", "intensity": 1.0, "haircut_pct": 3.5}],
        )
        self.assertLessEqual(abs(prop["liquidity_val_adj_pct"]), 15.0)
        self.assertLessEqual(abs(prop["news_spillover_val_adj_pct"]), 15.0)
        self.assertAlmostEqual(
            prop["liquidity_val_adj_pct"] + prop["news_spillover_val_adj_pct"] - prop["haircut_adj_pct"],
            prop["total_val_adj_pct"],
            delta=0.05,
        )
        self.assertTrue(0.0 < prop["sat_ratio"] <= 1.0)

    def test_open_world_news_classifier_guards_and_counterfactuals(self) -> None:
        as_of = date(2026, 11, 30)

        # 1. US Treasury news must NEVER trigger CN_FISCAL_DEBT_SWAP
        us_tr = {
            "id": "us_tr",
            "date_cst": "2026-11-30",
            "region": "US",
            "impact_tier": "P1",
            "headline": "美国财政部公布十年美债名义利率 4.94%，实际利率 2.79%",
            "summary": "美国财政部发债结算抽走市场流动性。",
        }
        g, _, _ = news_liquidity_engine.classify_single_news_item(us_tr, as_of)
        self.assertFalse(any(x["node_id"] == "CN_FISCAL_DEBT_SWAP" for x in g))
        self.assertTrue(any(x["node_id"] == "US_REAL_RATE_SHOCK" and x["intensity"] > 0 for x in g))

        # 2. OPEC+ Saudi meeting must NEVER trigger MIDEAST_SWF_CAPITAL_ORDERS
        opec = {
            "id": "opec",
            "date_cst": "2026-11-30",
            "region": "GLOBAL",
            "impact_tier": "P1",
            "headline": "产油国联盟七个自愿减产国线上会议（沙特、俄、伊拉克等七国）",
            "summary": "维持产量安排并讨论海运安全。",
        }
        g_op, _, _ = news_liquidity_engine.classify_single_news_item(opec, as_of)
        self.assertFalse(any(x["node_id"] == "MIDEAST_SWF_CAPITAL_ORDERS" for x in g_op))

        # 3. Margin HIKE ("从80%上调至100%") must produce NEGATIVE CN_MARGIN_LEVERAGE_POLICY
        margin_hike = {
            "id": "mh",
            "date_cst": "2026-11-30",
            "region": "CN",
            "impact_tier": "P1",
            "headline": "交易所将融资买入最低保证金比例从80%上调至100%",
            "summary": "",
        }
        g_mh, _, _ = news_liquidity_engine.classify_single_news_item(margin_hike, as_of)
        self.assertTrue(any(x["node_id"] == "CN_MARGIN_LEVERAGE_POLICY" and x["intensity"] < 0 for x in g_mh))

        # 4. Yangtze drought hits CN_HYDRO_WATER_INFLOW (<0) without leaking into CN_HOG_BIOLOGICAL_CYCLE
        drought = {
            "id": "dr",
            "date_cst": "2026-11-30",
            "region": "CN",
            "impact_tier": "P1",
            "headline": "长江流域来水偏枯出现干旱，水电发电承压",
            "summary": "",
        }
        g_dr, _, _ = news_liquidity_engine.classify_single_news_item(drought, as_of)
        self.assertTrue(any(x["node_id"] == "CN_HYDRO_WATER_INFLOW" and x["intensity"] < 0 for x in g_dr))
        self.assertFalse(any(x["node_id"] == "CN_HOG_BIOLOGICAL_CYCLE" for x in g_dr))

        # 5. South Korea Stabilization Fund + LGES capex cut fires all 3 Korea causal nodes
        kr_stab = {
            "id": "kr",
            "date_cst": "2026-11-30",
            "region": "KR",
            "impact_tier": "P0",
            "headline": "韩国金融委员会宣布启动10万亿韩元股市平准基金并延长卖空禁令",
            "summary": "韩国LG新能源宣布缩减欧美电池产能资本开支。",
        }
        g_kr, _, _ = news_liquidity_engine.classify_single_news_item(kr_stab, as_of)
        nids = {x["node_id"] for x in g_kr}
        self.assertTrue(
            {"KR_STABILIZATION_EM_FLOW", "KR_POLICY_CONTAGION", "KR_INDUSTRY_COMPETITION"}.issubset(nids)
        )

    def test_live_panoramic_235_assets_korea_stress_and_gold_mutex(self) -> None:
        res = ashare_valuation.evaluate_ashare_panoramic(REPO_ROOT, include_backtest=True)
        cov = res["coverage"]
        self.assertEqual(cov["a_share_indices"], 12)
        self.assertEqual(cov["shenwan_sectors"], 31)
        self.assertEqual(cov["onshore_etfs"], 116)
        self.assertEqual(cov["a_share_stocks"], 76)

        # All 12 indices have live 5d & 20d cones locked to vol_only (zero unpromoted directional drift)
        for idx in res["indices_12"]:
            self.assertIsNotNone(idx["cone_5d"])
            self.assertIsNotNone(idx["cone_20d"])
            self.assertEqual(idx["cone_5d"]["factor_adjusted"]["direction_mode"], "vol_only")
            self.assertEqual(idx["cone_5d"]["factor_adjusted"]["eff_drift_pct"], 0.0)
            self.assertEqual(idx["cone_20d"]["factor_adjusted"]["direction_mode"], "vol_only")
            self.assertEqual(idx["cone_20d"]["factor_adjusted"]["eff_drift_pct"], 0.0)

        # Exact 3-leg additive bridge across ALL 235 objects
        for group in ("indices_12", "sectors_31", "onshore_etfs_116", "a_share_stocks_76"):
            for row in res[group]:
                err = abs(
                    (row["liquidity_val_adj_pct"] + row["news_spillover_val_adj_pct"] - row["haircut_adj_pct"])
                    - row["total_val_adj_pct"]
                )
                self.assertLessEqual(err, 0.05)

        # Electronics 29.8% crowded; Banks 2.36% NOT crowded
        sec_map = {s["sector_zh"]: s for s in res["sectors_31"]}
        self.assertEqual(sec_map["电子"]["crowded_level"], "高度拥挤")
        self.assertEqual(sec_map["银行"]["crowded_level"], "正常")

        # ETF duration differentiation (30Y > 10Y > short in magnitude & matching impulse sign) & Gold red-light hard lock
        etf_map = {e["code"]: e for e in res["onshore_etfs_116"]}
        liq_30y = etf_map["511090"]["liquidity_val_adj_pct"]
        liq_10y = etf_map["511260"]["liquidity_val_adj_pct"]
        liq_short = etf_map["511580"]["liquidity_val_adj_pct"]
        if liq_short > 0:
            self.assertGreater(liq_30y, liq_10y)
            self.assertGreater(liq_10y, liq_short)
        elif liq_short < 0:
            self.assertLess(liq_30y, liq_10y)
            self.assertLess(liq_10y, liq_short)
        else:
            self.assertGreaterEqual(abs(liq_30y), abs(liq_10y))
            self.assertGreaterEqual(abs(liq_10y), abs(liq_short))
        for gcode in ("518660", "518850", "517520", "159562", "518880", "159937"):
            self.assertTrue(etf_map[gcode]["gold_locked"])
            self.assertIn("红灯禁买", etf_map[gcode]["action_status_zh"])

        # Keep the valuation comparison on evidenced rows and leave unresolved share bases empty.
        st_map = {s["code"]: s for s in res["a_share_stocks_76"]}
        self.assertIsNotNone(st_map["600118"]["base_mispricing_pct"])
        self.assertIsNotNone(st_map["600118"]["adjusted_mispricing_pct"])
        evidenced_rows = [s for s in res["a_share_stocks_76"] if s["base_mispricing_pct"] is not None]
        expensive_control = min(evidenced_rows, key=lambda s: s["adjusted_mispricing_pct"])
        self.assertEqual(expensive_control["adjusted_status_zh"], "明显高估警戒")
        self.assertLess(expensive_control["base_mispricing_pct"], -10.0)
        for code in ("300502", "688012"):
            self.assertEqual(st_map[code]["valuation_input_issue"], "share_basis_unresolved")
            self.assertEqual(st_map[code]["adjusted_status_zh"], "本期估值待核")
            self.assertIsNone(st_map[code]["base_mispricing_pct"])
            self.assertIsNone(st_map[code]["adjusted_mispricing_pct"])
        # The bank's evidenced estimate remains near fair value and well above the expensive control.
        self.assertGreater(st_map["601398"]["adjusted_mispricing_pct"], -10.0)
        self.assertGreater(
            st_map["601398"]["adjusted_mispricing_pct"],
            expensive_control["adjusted_mispricing_pct"] + 15.0,
        )
        self.assertGreater(
            st_map["601398"]["adjusted_mispricing_pct"],
            st_map["600118"]["adjusted_mispricing_pct"],
        )
        # Unified SSOT paradigm, confidence & maturity attached on all 76 A-share Layer-D stock rows
        for st in res["a_share_stocks_76"]:
            self.assertIn("ssot_paradigm", st)
            self.assertIn("ssot_confidence", st)
            self.assertIn("ssot_paradigm_maturity", st)
        self.assertEqual(st_map["601398"]["ssot_paradigm"], "banks_pb_rotce")
        self.assertEqual(st_map["601919"]["ssot_paradigm"], "cyclical_mid_cycle")

        # South Korea Stabilization Fund counterfactual quantitatively lifts 513310, 300750, 600150, 600030
        kr_news = [
            {
                "id": "kr_cf",
                "date_cst": "2026-11-30",
                "region": "KR",
                "impact_tier": "P0",
                "headline": "韩国金融委员会宣布启动10万亿韩元股市平准基金并延长卖空禁令",
                "summary": "韩国LG新能源宣布缩减欧美电池产能资本开支。",
            }
        ]
        res_kr = ashare_valuation.evaluate_ashare_panoramic(REPO_ROOT, extra_news=kr_news, include_backtest=False)
        etf_kr = {e["code"]: e for e in res_kr["onshore_etfs_116"]}
        st_kr = {s["code"]: s for s in res_kr["a_share_stocks_76"]}
        self.assertGreater(etf_kr["513310"]["adjusted_mispricing_pct"], etf_map["513310"]["adjusted_mispricing_pct"])
        self.assertGreater(st_kr["300750"]["adjusted_mispricing_pct"], st_map["300750"]["adjusted_mispricing_pct"])
        self.assertGreater(st_kr["600150"]["adjusted_mispricing_pct"], st_map["600150"]["adjusted_mispricing_pct"])
        self.assertGreater(st_kr["600030"]["adjusted_mispricing_pct"], st_map["600030"]["adjusted_mispricing_pct"])

        # Strictly causal backtest calibrated (5d cov80 > 60%) & honors HLN effective_blocks guard
        bt5 = res["causal_backtest"]["horizon_5d"]["targets"]
        self.assertGreaterEqual(len(bt5), 5)
        for t in bt5:
            self.assertGreaterEqual(t["cov80_price_only_pct"], 60.0)
        bt20 = res["causal_backtest"]["horizon_20d"]["targets"]
        for t in bt20:
            if t["effective_blocks"] < 4.0:
                self.assertIn("独立区块不足", t["verdict_zh"])

    def test_providers_bse_prefix_q3_signs_and_yahoo_adjclose(self) -> None:
        self.assertEqual(ashare_fundamentals._ashare_tencent_prefix("920002"), "bj920002")
        self.assertEqual(ashare_fundamentals._ashare_tencent_prefix("899050"), "bj899050")
        self.assertEqual(ashare_fundamentals._ashare_tencent_prefix("601398.SH"), "sh601398")
        self.assertEqual(ashare_fundamentals._ashare_tencent_prefix("510300"), "sh510300")

        fun = ashare_fundamentals.load_ashare_fundamentals_offline(REPO_ROOT)
        self.assertEqual(fun["count"], 76)
        self.assertGreaterEqual(fun["with_q3_rev_yoy"], 70)
        for code in ("002714", "600760", "300274", "600900", "601985"):
            self.assertLess(fun["records"][code]["rev_yoy_pct"], 0.0)

        reg = regional_spillover.load_regional_spillovers_offline(REPO_ROOT)
        self.assertEqual(reg["status"], "ok")
        self.assertGreaterEqual(reg["ok_count"], 10)

    def test_portal_panel_radar_polarity_and_no_unclosed_parens(self) -> None:
        ev = run_realtime_evaluation.run_evaluation(REPO_ROOT)
        self.assertEqual(ev["schema_version"], 2)
        html_full = realtime_eval_panel.render_realtime_eval_panel(ev, compact=False)
        self.assertIn("ashare-causal-panel", html_full)
        self.assertIn("红灯禁买锁", html_full)
        self.assertIn("偏空承压", html_full)
        self.assertIn("chip-neutral", html_full)
        self.assertNotIn("var(--danger)", html_full)
        self.assertNotIn("data-pro-section=\"1\"", html_full)
        # Ensure GOLD_RED_LIGHT_LOCK radar card is chip-danger, NOT chip-ok
        self.assertNotIn('chip-ok">红灯禁买锁', html_full)
        self.assertIn('chip-danger">红灯禁买锁', html_full)
        # Ensure smart truncation leaves zero unclosed parentheses in visible pill text (title attrs keep full text)
        visible_text = __import__("re").sub(r"<[^>]+>", " ", html_full)
        self.assertNotIn("离岸融资压力(S", visible_text)
        self.assertNotIn("险资IFRS9(FVOCI ", visible_text)


if __name__ == "__main__":
    unittest.main()

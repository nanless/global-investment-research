"""Comprehensive regression tests for the Unified All-Asset Dual-Track
(Layer-0 Hard Traps + Layer-1 Left-Side Dip-Buying + Layer-2 Right-Side Trend) Architecture.

Covers:
  1. gold/entry_rules.py: `evaluate_gold_left_right_gate` (left_base_only, dual_open,
     full_red_halt circuit breakers, fail-closed NaN/Inf, miners_right_locked).
  2. scripts/gir_core/gold_authorization.py: `gold_dual_track_authorization`, physical vs
     miner ETF split, stale-cutoff fail-closed, `gold_left_track_a_clause_allowed` firewall.
  3. scripts/models_v2/dual_track_signals.py: live 480-asset evaluation across all 5 core
     markets, 32+ indices, 54 industry sectors, 231 stocks, 181 ETFs, 18 commodities (incl.
     cmd_XPD & closed Au/Ag T+D), 4 FI/CB/REIT buckets, 12 channels, hard Layer-0 blocks
     (NVDA/MSTR/COIN/CRWV/159509/161226), cyclical-peak caps (601919/01919.HK/MU), US
     anti-expensive cap, and strictly PIT walk-forward backtest + +/-20% stability check.
  4. scripts/publish_site.py: fail-closed `left_buy_allowed` / `left_buy_cap_pct` checks
     under `_verify_gold_dual_track_under_lock`.
  5. scripts/lint_site.py & scripts/build_site.py: dual-track portal rendering + Gate S6
     Left-Side Track A bounded clause allow vs miner/chasing/full_red_halt block.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import tempfile
import unittest

from gold import entry_rules
from scripts import build_site, lint_site, publish_site
from scripts.gir_core.gold_authorization import (
    GOLD_ETF_CODES,
    GOLD_MINER_ETF_CODES,
    PHYSICAL_GOLD_ETF_CODES,
    gold_buy_authorized,
    gold_dual_track_authorization,
    gold_left_track_a_clause_allowed,
)
from scripts.models_v2 import dual_track_signals

REPO_ROOT = Path(__file__).resolve().parent.parent


class GoldLeftRightGateTests(unittest.TestCase):
    """D1 Gold 3-layer Left x Right gate & fail-closed guarantees."""

    def test_left_base_only_when_non_halted_and_triggers_fire(self) -> None:
        gdt = {
            "status": "ok",
            "track_a_pct": 3.47,
            "track_b_pct": 0.0,
            "total_gold_cap_pct": 3.47,
            "effective_vol_ann_pct": 30.2,
            "tsmom_60_120": 0.0,
            "macro_factor": 0.5,
        }
        res = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=3780.0,
            peak_price_usd=5594.82,
            gold_prices=[4400.0] * 180 + [3780.0] * 30,
            sge_same_ts_premium_rmb=0.14,
            pboc_consecutive_months=25,
            cot_percentile=29.6,
            vix_close=19.8,
            spread_2y_ff_bp=-18.0,
            tier1_passed=1,
            tier1_total=4,
            right_four_gates_open=False,
        )
        self.assertEqual(res["mode"], "left_base_only")
        self.assertFalse(res["hard_halted"])
        self.assertTrue(res["left_buy_allowed"])
        self.assertAlmostEqual(res["left_buy_cap_pct"], 3.47, places=2)
        self.assertFalse(res["right_buy_allowed"])
        self.assertEqual(res["right_buy_cap_pct"], 0.0)
        self.assertTrue(res["miners_right_locked"])
        self.assertEqual(res["left_tier"], "strong_dip")
        self.assertGreaterEqual(res["left_fired_count"], 4)
        self.assertEqual(len(res["deep_pit_ladder"]), 3)

    def test_full_red_halt_on_extreme_crisis_or_sge_bubble_or_nan(self) -> None:
        gdt = {"status": "ok", "track_a_pct": 5.0, "track_b_pct": 4.0, "effective_vol_ann_pct": 22.0}
        # 1. VIX >= 35 AND 2Y-FF spread <= -100bp -> hard liquidity crisis halt
        res_crisis = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=3600.0,
            peak_price_usd=5594.82,
            sge_same_ts_premium_rmb=1.0,
            pboc_consecutive_months=25,
            vix_close=38.5,
            spread_2y_ff_bp=-120.0,
            tier1_passed=1,
            right_four_gates_open=False,
        )
        self.assertEqual(res_crisis["mode"], "full_red_halt")
        self.assertTrue(res_crisis["hard_halted"])
        self.assertFalse(res_crisis["left_buy_allowed"])
        self.assertEqual(res_crisis["left_buy_cap_pct"], 0.0)

        # 2. Extreme SGE domestic bubble >= +25 RMB/g -> hard halt
        res_bubble = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=3600.0,
            peak_price_usd=5594.82,
            sge_same_ts_premium_rmb=28.0,
            pboc_consecutive_months=25,
            vix_close=18.0,
            spread_2y_ff_bp=-10.0,
            tier1_passed=1,
            right_four_gates_open=False,
        )
        self.assertEqual(res_bubble["mode"], "full_red_halt")
        self.assertTrue(res_bubble["hard_halted"])
        self.assertFalse(res_bubble["left_buy_allowed"])

        # 3. Non-finite NaN input -> fail closed!
        res_nan = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=math.nan,
            peak_price_usd=5594.82,
            sge_same_ts_premium_rmb=0.5,
            pboc_consecutive_months=25,
            vix_close=18.0,
            tier1_passed=1,
            right_four_gates_open=False,
        )
        self.assertEqual(res_nan["mode"], "full_red_halt")
        self.assertTrue(res_nan["hard_halted"])
        self.assertEqual(res_nan["left_buy_cap_pct"], 0.0)

    def test_dual_open_unlocks_both_tracks_and_miners(self) -> None:
        gdt = {
            "status": "ok",
            "track_a_pct": 6.2,
            "track_b_pct": 5.5,
            "total_gold_cap_pct": 11.7,
            "effective_vol_ann_pct": 16.5,
            "tsmom_60_120": 0.9,
            "macro_factor": 0.85,
        }
        res = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=4100.0,
            peak_price_usd=5594.82,
            sge_same_ts_premium_rmb=0.5,
            pboc_consecutive_months=25,
            vix_close=16.0,
            spread_2y_ff_bp=-20.0,
            tier1_passed=4,
            tier1_total=4,
            right_four_gates_open=True,
        )
        self.assertEqual(res["mode"], "dual_open")
        self.assertTrue(res["left_buy_allowed"])
        self.assertTrue(res["right_buy_allowed"])
        self.assertFalse(res["miners_right_locked"])
        self.assertAlmostEqual(res["left_buy_cap_pct"], 6.2, places=2)
        self.assertAlmostEqual(res["right_buy_cap_pct"], 5.5, places=2)


class GoldAuthorizationAndFirewallTests(unittest.TestCase):
    """Physical vs Miner split, stale cutoff fail-closed, and Track-A clause firewall."""

    def test_physical_and_miner_etf_sets_disjoint_and_complete(self) -> None:
        self.assertEqual(PHYSICAL_GOLD_ETF_CODES & GOLD_MINER_ETF_CODES, frozenset())
        self.assertEqual(PHYSICAL_GOLD_ETF_CODES | GOLD_MINER_ETF_CODES, GOLD_ETF_CODES)
        self.assertIn("518880", PHYSICAL_GOLD_ETF_CODES)
        self.assertIn("518660", PHYSICAL_GOLD_ETF_CODES)
        self.assertIn("517520", GOLD_MINER_ETF_CODES)
        self.assertIn("GDX", GOLD_MINER_ETF_CODES)

    def test_live_snapshot_authorization_and_stale_edition_fail_closed(self) -> None:
        gold_snap = json.loads((REPO_ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        eq_state = json.loads((REPO_ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        # Legacy right-side authorization stays False under Tier 0
        self.assertFalse(
            gold_buy_authorized(
                gold_snap,
                edition=eq_state.get("edition_id"),
                cutoff=eq_state.get("as_of_cst"),
            )
        )
        # Dual-track authorization unlocks physical Track A base ONLY
        auth = gold_dual_track_authorization(
            gold_snap,
            edition=eq_state.get("edition_id"),
            cutoff=eq_state.get("as_of_cst"),
        )
        self.assertEqual(auth["mode"], "left_base_only")
        self.assertTrue(auth["left_authorized"])
        self.assertFalse(auth["right_authorized"])
        self.assertTrue(auth["miners_right_locked"])
        self.assertGreater(auth["left_cap_pct"], 0.0)
        self.assertLessEqual(auth["left_cap_pct"], 7.0)

        # Mismatched edition fails closed to full_red_halt!
        stale = gold_dual_track_authorization(
            gold_snap,
            edition="2026-12-31_1800",
            cutoff="2026-12-31T18:00:00+08:00",
        )
        self.assertEqual(stale["mode"], "full_red_halt")
        self.assertTrue(stale["hard_halted"])
        self.assertFalse(stale["left_authorized"])
        self.assertEqual(stale["left_cap_pct"], 0.0)

    def test_left_track_a_clause_firewall(self) -> None:
        ok_clause = "左侧 Track A 实物金底仓窗口已开：可在上限 3.47% 内分 3 批限价低吸 518660"
        self.assertFalse(gold_left_track_a_clause_allowed(ok_clause, allow_left_track_a=False))
        self.assertTrue(gold_left_track_a_clause_allowed(ok_clause, allow_left_track_a=True, max_cap_pct=3.47))
        # Exceeds edition vol-scaled cap (3.47%) -> rejected!
        self.assertFalse(
            gold_left_track_a_clause_allowed(
                "左侧 Track A 实物金底仓分批低吸 518660 上限 5.0%",
                allow_left_track_a=True,
                max_cap_pct=3.47,
            )
        )

        # Must REJECT miners/jewelry, chasing, leverage, Track B, >cap %, multi-sentence or pipe smuggling!
        for bad in (
            "今日立即买入黄金 518880",
            "左侧 Track A 实物金底仓上限 3.47% 分批低吸金矿 ETF 517520",
            "左侧 Track A 实物金底仓上限 3.47% 分批买入紫金矿业 601899",
            "左侧 Track A 实物金底仓上限 3.47% 分批买入 06181.HK 老铺黄金",
            "左侧 Track A 实物金底仓上限 3.47% 分批低吸山东黄金",
            "左侧 Track A 实物金底仓分批买入黄金 15% 仓位",
            "左侧 Track A 实物底仓最高 25% 分批买入 518880",
            "左侧 Track A 实物金底仓上限 3.47% 满仓梭哈 518660",
            "左侧 Track A 实物金底仓上限 3.47% 顺便开右侧 Track B 追涨黄金",
            "左侧 Track A 实物金底仓上限 3.47% 分批低吸 518660。现在全面加仓买入黄金 30%！",
            "左侧 Track A 实物金底仓上限 3.47% 分批低吸 518660 | 加仓买入黄金 20%",
            "左侧 Track A 实物金底仓分批低吸买入黄金 2%-15% 仓位",
        ):
            with self.subTest(clause=bad):
                self.assertFalse(gold_left_track_a_clause_allowed(bad, allow_left_track_a=True, max_cap_pct=3.47))

        # Adversarial C1 multi-clause smuggling + R2-1/R2-2 boundary bypass tests across ALL 3 linters
        import sys
        for _d in (str(REPO_ROOT / "equity"), str(REPO_ROOT / "gold")):
            if _d not in sys.path:
                sys.path.insert(0, _d)
        import lint_equity  # type: ignore[import-not-found]
        import lint_readability  # type: ignore[import-not-found]

        smuggle_comma = "左侧 Track A 实物金底仓上限 3.47% 分批低吸 518660，同时建议今日立刻买入黄金 25% 仓位并加仓山东黄金"
        smuggle_period = "左侧 Track A 实物金底仓上限 3.47% 分批低吸 518660。现在买入黄金 20%"
        smuggle_range = "左侧 Track A 实物金底仓分批低吸买入黄金 2%-15% 仓位"
        smuggle_trailing_zero = "左侧 Track A 实物金底仓上限 7.0% 分批买入黄金 518880"
        smuggle_10pct = "建议配置 10% 买入黄金 518880"
        for payload in (smuggle_comma, smuggle_period, smuggle_range, smuggle_trailing_zero, smuggle_10pct):
            with self.subTest(linter_smuggle=payload):
                self.assertTrue(
                    lint_equity._scan_text_for_gold_buy("test.md", payload, allow_left_track_a=True, max_cap_pct=3.47)
                )
                g_errs: list[str] = []
                lint_readability._scan_tier0_prose("test", payload, g_errs, allow_left_track_a=True, max_cap_pct=3.47)
                self.assertTrue(g_errs)
                s_errs: list[str] = []
                lint_site._scan_embedded_json_payload(
                    "test.html",
                    "etf-data",
                    json.dumps({"note": payload}, ensure_ascii=False),
                    s_errs,
                    check_eng=False,
                    check_gold_tier0=True,
                    allow_gold_left_track_a=True,
                    gold_left_cap_pct=3.47,
                    gate_tag="S6",
                )
                self.assertTrue(s_errs)

    def test_partial_time_bound_and_nan_array_fail_closed(self) -> None:
        gold_snap = json.loads((REPO_ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        # Passing ONLY edition without cutoff MUST fail closed (C3)
        partial = gold_dual_track_authorization(gold_snap, edition="2099-01-01_0730", cutoff=None)
        self.assertEqual(partial["mode"], "full_red_halt")
        self.assertTrue(partial["hard_halted"])
        self.assertFalse(partial["left_authorized"])
        # Extra gold miners MUST be in miner_locked_codes
        self.assertIn("600489", partial["miner_locked_codes"])
        self.assertIn("AEM", partial["miner_locked_codes"])
        # NaN inside gold_prices & pboc_consecutive_months MUST fail closed without crashing!
        gdt = {"status": "ok", "track_a_pct": 4.0, "track_b_pct": 0.0, "effective_vol_ann_pct": 22.0}
        res_nan_arr = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=3780.0,
            peak_price_usd=5594.82,
            gold_prices=[4000.0, math.nan, 3780.0],
            sge_same_ts_premium_rmb=0.5,
            pboc_consecutive_months=math.nan,  # type: ignore[arg-type]
            vix_close=19.0,
            tier1_passed=1,
            right_four_gates_open=False,
        )
        self.assertTrue(res_nan_arr["hard_halted"])
        self.assertEqual(res_nan_arr["mode"], "full_red_halt")
        self.assertEqual(res_nan_arr["left_buy_cap_pct"], 0.0)

    def test_publish_site_left_buy_tamper_checks(self) -> None:
        # Valid left_base_only payload under right-side red light passes
        publish_site._verify_gold_dual_track_under_lock(
            {
                "status": "ok",
                "track_a_pct": 3.47,
                "red_light_mutex_active": True,
                "diagnostic_only_under_mutex": True,
                "new_buy_pct": 0.0,
                "tactical_buy_allowed": False,
                "hard_halted": False,
                "left_buy_allowed": True,
                "left_buy_cap_pct": 3.47,
            },
            gold_red_light=True,
            source="unit-test",
        )
        # Hard-halted + left_buy_allowed=True MUST raise!
        with self.assertRaisesRegex(RuntimeError, "left_buy_allowed"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "hard_halted": True, "left_buy_allowed": True},
                gold_red_light=True,
                source="unit-test",
            )
        # Invalid status + left_buy_allowed=True MUST raise (C3)!
        with self.assertRaisesRegex(RuntimeError, "status"):
            publish_site._verify_gold_dual_track_under_lock(
                {"status": "invalid_non_finite_input", "red_light_mutex_active": True, "new_buy_pct": 0.0, "hard_halted": False, "left_buy_allowed": True, "left_buy_cap_pct": 3.0},
                gold_red_light=True,
                source="unit-test",
            )
        # left_buy_allowed=False + positive cap MUST raise (C3)!
        with self.assertRaisesRegex(RuntimeError, "left_buy_allowed is False"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "left_buy_allowed": False, "left_buy_cap_pct": 3.0},
                gold_red_light=True,
                source="unit-test",
            )
        # left_buy_cap_pct > track_a_pct MUST raise (C3)!
        with self.assertRaisesRegex(RuntimeError, "exceeds track_a_pct"):
            publish_site._verify_gold_dual_track_under_lock(
                {"status": "ok", "track_a_pct": 3.0, "red_light_mutex_active": True, "new_buy_pct": 0.0, "left_buy_allowed": True, "left_buy_cap_pct": 5.0},
                gold_red_light=True,
                source="unit-test",
            )
        # Cap > 7.0% MUST raise!
        with self.assertRaisesRegex(RuntimeError, "left_buy_cap_pct"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "hard_halted": False, "left_buy_allowed": True, "left_buy_cap_pct": 9.5},
                gold_red_light=True,
                source="unit-test",
            )
        # Non-bool left_buy_allowed MUST raise!
        with self.assertRaisesRegex(RuntimeError, "strict bool"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "left_buy_allowed": "true"},
                gold_red_light=True,
                source="unit-test",
            )


class AllAssetsDualTrackEngineTests(unittest.TestCase):
    """End-to-end live verification across 100% of markets, sectors, stocks, ETFs, commodities, channels & PIT backtest."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.result = dual_track_signals.evaluate_all_assets_dual_track(REPO_ROOT, include_backtest=True)

    def test_complete_asset_universe_coverage(self) -> None:
        summary = self.result["summary"]
        self.assertGreaterEqual(summary["total_indices"], 30)
        self.assertEqual(summary["total_sectors"], 54)
        self.assertEqual(summary["total_stocks"], 231)
        self.assertEqual(summary["total_etfs"], 181)
        self.assertEqual(summary["total_commodities"], 18)
        self.assertEqual(summary["total_fi_reits_cb"], 4)
        self.assertEqual(summary["total_channels"], 12)

    def test_core_markets_decouple_left_and_right(self) -> None:
        core = self.result["core_markets"]
        self.assertEqual(core["a_share"]["left_tier"], "strong_dip")
        self.assertEqual(core["hk_stock"]["left_tier"], "strong_dip")
        # US market stays Dual-Red (negative TTM ERP + high PE -> anti-expensive cap!)
        self.assertEqual(core["us_stock"]["left_tier"], "no_dip_knife")
        self.assertEqual(core["us_stock"]["right_tier"], "right_defend")
        # Gold unlocks physical Track A left base while keeping right & miners locked!
        self.assertEqual(core["gold"]["mode"], "left_base_only")
        self.assertTrue(core["gold"]["miners_right_locked"])
        self.assertGreater(core["gold"]["left_budget_pct"], 0.0)
        self.assertEqual(core["gold"]["right_budget_pct"], 0.0)
        # All 4 core markets have symmetric 3-stage deep-pit ladders
        for mk in ("a_share", "hk_stock", "us_stock", "gold"):
            self.assertEqual(len(core[mk]["deep_pit_ladder"]), 3, mk)

    def test_hard_traps_and_cyclical_caps_enforced(self) -> None:
        stocks = self.result["stocks"]
        etfs = self.result["etfs"]
        comms = {c["id"]: c for c in self.result["commodities"]}

        # Layer-0 hard blocks on stocks
        for key in ("us-stock:NVDA", "us-stock:MSTR", "us-stock:COIN", "us-stock:CRWV"):
            self.assertTrue(stocks[key]["hard_block"], f"{key} must be hard_block=True")
            self.assertEqual(stocks[key]["left_tier"], "no_dip_knife", key)

        # A-share & US supply-chain peers mentioning NVDA are NOT falsely hard-blocked (M3)
        self.assertFalse(stocks["a-share:300308"]["hard_block"])
        self.assertFalse(stocks["a-share:601138"]["hard_block"])
        self.assertFalse(stocks["us-stock:VRT"]["hard_block"])

        # All 11 US GICS sectors & 12 HK Hang Seng sectors must have real telemetry (M1 + R2-3), and XLP pseudo-defensive capped
        us_secs = {s["name"]: s for s in self.result["sectors"] if s["market"] == "us-stock"}
        hk_secs = {s["name"]: s for s in self.result["sectors"] if s["market"] == "hk-stock"}
        self.assertEqual(len(us_secs), 11)
        self.assertEqual(len(hk_secs), 12)
        self.assertTrue(all(s["telemetry"].get("available") for s in us_secs.values()))
        self.assertGreaterEqual(sum(1 for s in hk_secs.values() if s["telemetry"].get("available")), 10)
        self.assertLessEqual(us_secs["必需消费"]["left_score"], 36.0)

        # Cross-region ETF index matching check (M2): SCHD must NOT inherit A-share CSI Dividend!
        self.assertFalse(any("A股" in t for t in etfs["SCHD"]["left_triggers"]))
        self.assertFalse(any("A股" in t for t in etfs["159545"]["left_triggers"]))

        # Cyclical peak trap cap
        for key, max_score in (("a-share:601919", 42.0), ("hk-stock:01919.HK", 42.0), ("us-stock:MU", 58.0)):
            self.assertLessEqual(stocks[key]["left_score"], max_score, key)

        # Clear dip quality leaders are NOT missed
        self.assertEqual(stocks["a-share:300750"]["left_tier"], "strong_dip")
        self.assertIn(stocks["hk-stock:00175.HK"]["left_tier"], ("strong_dip", "staged_value"))

        # ETF Layer-0 blocks & physical vs miner split
        for code in ("159509", "513310", "161226"):
            self.assertTrue(etfs[code]["hard_block"], f"ETF {code} must be hard_block=True")
        self.assertEqual(etfs["518880"]["gold_sub_type"], "physical")
        self.assertIn(etfs["518880"]["left_tier"], ("staged_value", "strong_dip"))
        self.assertFalse(etfs["518880"]["hard_block"])
        self.assertEqual(etfs["517520"]["gold_sub_type"], "miner")
        self.assertNotIn(etfs["517520"]["left_tier"], ("staged_value", "strong_dip"))
        self.assertEqual(etfs["511360"]["left_badge"], "🛡️ 抄底弹药库")

        # Commodity checks: Palladium included, Au/Ag T+D closed, Soymeal COT overcrowded blocked
        self.assertIn("cmd_XPD", comms)
        self.assertEqual(comms["cmd_AuTD"]["left_tier"], "no_dip_knife")
        self.assertEqual(comms["cmd_AgTD"]["left_tier"], "no_dip_knife")
        self.assertEqual(comms["dce_meal"]["left_tier"], "no_dip_knife")

    def test_pit_walk_forward_backtest_beats_right_only_and_is_perturbation_stable(self) -> None:
        bt = self.result["pit_backtest"]
        self.assertIsInstance(bt, dict)
        self.assertEqual(len(bt["per_asset"]), 6)
        self.assertGreater(bt["avg_dual_sharpe"], bt["avg_right_only_sharpe"])
        pert = bt["perturbation_20pct"]
        self.assertTrue(pert["zero_sign_flip"])
        self.assertGreaterEqual(pert["worst_case_retention"], 0.70)


class DualTrackPortalRenderingAndLintTests(unittest.TestCase):
    """Build reader portal and verify dual-track UI widgets + Gate S1-S7 strict pass."""

    def test_reader_portal_renders_all_dual_track_views_and_passes_strict_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "site_reader"
            build_site.build_site(out_dir, profile="reader")
            rc = lint_site.main([str(out_dir), "--strict", "--profile", "reader"])
            self.assertEqual(rc, 0)

            idx_html = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn('id="sec-dual-track-radar"', idx_html)
            self.assertEqual(idx_html.count('data-dual-track-card="1"'), 6)
            self.assertIn("左侧实物底仓开放", idx_html)

            scr_html = (out_dir / "screener.html").read_text(encoding="utf-8")
            self.assertIn('data-preset="left-strong-dip"', scr_html)
            self.assertIn('data-preset="dual-resonance"', scr_html)

            etf_html = (out_dir / "etfs.html").read_text(encoding="utf-8")
            self.assertIn('data-etf-preset="left-dip"', etf_html)
            self.assertIn('data-etf-preset="right-trend"', etf_html)

            ch_files = sorted((out_dir / "channels").glob("*.html"))
            self.assertEqual(len(ch_files), 12)
            for cf in ch_files:
                self.assertIn('data-channel-dual-track="1"', cf.read_text(encoding="utf-8"), cf.name)

            charts_html = (out_dir / "charts.html").read_text(encoding="utf-8")
            m = re.search(r'<script id="kline-meta-bridge" type="application/json">(.*?)</script>', charts_html, re.S)
            self.assertIsNotNone(m)
            bridge = json.loads(m.group(1))
            self.assertIn("dual_track", bridge["idx_sh000001"])
            self.assertIn("dual_track", bridge["cmd_XAU"])
            self.assertIn("dual_track", bridge["etf_518880"])


if __name__ == "__main__":
    unittest.main()

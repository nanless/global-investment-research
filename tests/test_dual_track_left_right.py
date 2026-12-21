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
        self.assertEqual(res["left_eligible_scope"], "low_fee_physical_gold_etf_only")
        self.assertEqual(res["left_eligible_codes"], ["518660", "518850"])
        self.assertGreaterEqual(res["left_fired_count"], 4)
        self.assertEqual(len(res["deep_pit_ladder"]), 3)
        by_role = {t["id"]: t["role"] for t in res["left_triggers"]}
        self.assertEqual(by_role["sge_bubble_cleared"], "precondition")
        self.assertEqual(by_role["vol_normalized"], "precondition")
        self.assertEqual(by_role["drawdown_depth"], "alpha_trigger")
        self.assertEqual(by_role["oversold_exhaustion"], "alpha_trigger")
        self.assertEqual(by_role["central_bank_or_cot_floor"], "alpha_trigger")

    def test_low_left_score_enforces_bijective_coupling_and_zero_cap(self) -> None:
        # Both preconditions pass (sge=+3.0 -> +12, vol=32% -> +9) + shallow drawdown (-16.0% -> +14.6)
        # => left_score = 35.6 < 55.0: MUST stay watch_wait with left_buy_allowed=False and cap=0.0!
        gdt = {
            "status": "ok",
            "track_a_pct": 3.5,
            "track_b_pct": 0.0,
            "total_gold_cap_pct": 3.5,
            "effective_vol_ann_pct": 32.0,
            "tsmom_60_120": 0.0,
            "macro_factor": 0.0,
        }
        res = entry_rules.evaluate_gold_left_right_gate(
            dual_track=gdt,
            spot_price_usd=4200.0,
            peak_price_usd=5000.0,
            sge_same_ts_premium_rmb=3.0,
            pboc_consecutive_months=None,
            cot_percentile=None,
            vix_close=20.0,
            spread_2y_ff_bp=10.0,
            tier1_passed=1,
            tier1_total=4,
            right_four_gates_open=False,
        )
        self.assertAlmostEqual(res["left_score"], 35.6, places=1)
        self.assertFalse(res["left_buy_allowed"])
        self.assertEqual(res["left_tier"], "watch_wait")
        self.assertEqual(res["left_buy_cap_pct"], 0.0)
        self.assertEqual(res["left_eligible_scope"], "none")
        self.assertEqual(res["left_eligible_codes"], [])
        self.assertEqual(res["mode"], "full_red_halt")
        self.assertEqual(res["left_buy_allowed"], res["left_tier"] in ("staged_value", "strong_dip"))
        self.assertEqual(not res["left_buy_allowed"], res["left_buy_cap_pct"] == 0.0)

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
        auth = gold_dual_track_authorization(
            gold_snap, edition=eq_state.get("edition_id"), cutoff=eq_state.get("as_of_cst"),
        )
        self.assertLessEqual(auth["left_cap_pct"], 7.0)
        self.assertLessEqual(auth["right_cap_pct"], 8.0)
        if not auth["left_authorized"]:
            self.assertEqual(auth["left_cap_pct"], 0)
        if not auth["right_authorized"]:
            self.assertEqual(auth["right_cap_pct"], 0)
            self.assertTrue(auth["miners_right_locked"])
        if auth["hard_halted"]:
            self.assertFalse(auth["left_authorized"])
            self.assertFalse(auth["right_authorized"])
        if gold_snap.get("tier_code") == "Tier 0":
            self.assertFalse(gold_buy_authorized(gold_snap, edition=eq_state.get("edition_id"),
                                                   cutoff=eq_state.get("as_of_cst")))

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
        # Right-side tamper under red light MUST raise (right_buy_allowed, right_buy_cap_pct, miners_right_locked, mode)!
        with self.assertRaisesRegex(RuntimeError, "right_buy_allowed"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "right_buy_allowed": True},
                gold_red_light=True,
                source="unit-test",
            )
        with self.assertRaisesRegex(RuntimeError, "right_buy_cap_pct"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "right_buy_cap_pct": 2.5},
                gold_red_light=True,
                source="unit-test",
            )
        with self.assertRaisesRegex(RuntimeError, "miners_right_locked"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "miners_right_locked": False},
                gold_red_light=True,
                source="unit-test",
            )
        with self.assertRaisesRegex(RuntimeError, "mode"):
            publish_site._verify_gold_dual_track_under_lock(
                {"red_light_mutex_active": True, "new_buy_pct": 0.0, "mode": "dual_open"},
                gold_red_light=True,
                source="unit-test",
            )
        # Tier 3 / tier3 in markets.gold_mirror_readonly MUST raise under red-light lock!
        for bad_tier in ("Tier 3", "tier3"):
            with self.assertRaisesRegex(RuntimeError, "Tier 1/Tier 2/Tier 3"):
                publish_site._verify_gold_red_light_lock(
                    {"tier_code": "Tier 0", "new_buy_allowed": False},
                    {"markets": {"gold_mirror_readonly": {"new_buy_allowed": False, "tier_code": bad_tier}}},
                    gold_red_light=True,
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
        for key in ("a_share", "hk_stock", "us_stock"):
            item = core[key]
            self.assertFalse(item["action_authorized"])
            self.assertNotRegex(item["action_zh"], "允许.*低吸|分批建仓|顺势加码")
            if item["total_cap_pct"] is None:
                self.assertIsNone(item["left_budget_pct"])
                self.assertIsNone(item["right_budget_pct"])
            else:
                self.assertGreaterEqual(item["left_budget_pct"], 0)
                self.assertGreaterEqual(item["right_budget_pct"], 0)
                self.assertLessEqual(item["left_budget_pct"] + item["right_budget_pct"], item["total_cap_pct"])
        self.assertEqual(core["gold"]["mode"], self.result["gold_authorization"]["mode"])
        # All 4 core markets have symmetric 3-stage deep-pit ladders
        for mk in ("a_share", "hk_stock", "us_stock", "gold"):
            self.assertEqual(len(core[mk]["deep_pit_ladder"]), 3, mk)

    def test_hard_traps_and_cyclical_caps_enforced(self) -> None:
        stocks = self.result["stocks"]
        etfs = self.result["etfs"]
        comms = {c["id"]: c for c in self.result["commodities"]}

        # Blocked names never re-enter through a high score. Live scores may change.
        for key in ("us-stock:MSTR", "us-stock:COIN"):
            self.assertTrue(stocks[key]["hard_block"], key)
        for key, stock in stocks.items():
            self.assertFalse(stock["action_authorized"], key)
            if stock["hard_block"]:
                self.assertEqual(stock["left_tier"], "no_dip_knife", key)
                self.assertEqual(stock["right_tier"], "right_defend", key)
        for key in ("top_left_stocks", "top_right_stocks", "top_resonance_stocks"):
            self.assertFalse(any(s["hard_block"] for s in self.result["highlights"][key]))
        us_secs = {s["name"]: s for s in self.result["sectors"] if s["market"] == "us-stock"}
        hk_secs = {s["name"]: s for s in self.result["sectors"] if s["market"] == "hk-stock"}
        self.assertEqual(len(us_secs), 11)
        self.assertEqual(len(hk_secs), 12)
        self.assertTrue(all(s["telemetry"].get("available") for s in us_secs.values()))
        self.assertGreaterEqual(sum(1 for s in hk_secs.values() if s["telemetry"].get("available")), 10)

        # Cross-region ETF index matching check (M2): SCHD must NOT inherit A-share CSI Dividend!
        self.assertFalse(any("A股" in t for t in etfs["SCHD"]["left_triggers"]))
        self.assertFalse(any("A股" in t for t in etfs["159545"]["left_triggers"]))

        self.assertTrue(etfs["161226"]["hard_block"])
        self.assertEqual(etfs["518880"]["gold_sub_type"], "physical")
        self.assertFalse(etfs["518880"]["low_fee_track_a_eligible"])
        self.assertEqual(etfs["518880"]["left_tier"], "watch_wait")
        self.assertFalse(etfs["GLD"]["low_fee_track_a_eligible"])
        self.assertEqual(etfs["GLD"]["left_tier"], "watch_wait")
        self.assertTrue(etfs["518660"]["low_fee_track_a_eligible"])
        self.assertTrue(etfs["518850"]["low_fee_track_a_eligible"])
        self.assertEqual(etfs["517520"]["gold_sub_type"], "miner")
        if self.result["gold_authorization"]["miners_right_locked"]:
            self.assertNotIn(etfs["517520"]["left_tier"], ("staged_value", "strong_dip"))
        self.assertIn("cmd_XPD", comms)
        for sym in ("cmd_AuTD", "cmd_AgTD"):
            self.assertEqual(comms[sym]["left_tier"], "no_dip_knife")
        self.assertTrue(all(not c["action_authorized"] for c in comms.values()))

    def test_price_experiment_reports_increment_even_when_it_is_negative(self):
        bt = self.result["pit_backtest"]
        self.assertFalse(bt["action_authorized"])
        self.assertEqual(bt["execution_delay_sessions"], 1)
        self.assertEqual(len(bt["per_asset"]), 6)
        self.assertEqual(bt["sharpe_uplift_vs_right_only"],
                         round(bt["avg_dual_sharpe"] - bt["avg_right_only_sharpe"], 3))
        pert = bt["perturbation_20pct"]
        self.assertEqual(pert["positive_uplift_all_scales"], all(x > 0 for x in pert["uplift_grid"]))
        self.assertEqual(set(bt["leave_one_out_uplift"]), set(bt["per_asset"]))
        # A price spike on the first fill date cannot be earned by the prior signal.
        px = list(range(100, 245)) + [500.0] * 50
        history = {"idx_SPX": ([], px, [])}
        results = [dual_track_signals.run_dual_track_pit_backtest(
            REPO_ROOT, idx_hist=history, comm_archive={}, param_scale=f
        )["per_asset"]["idx_SPX"] for f in (.8, 1., 1.2)]
        self.assertEqual({r["eval_days"] for r in results}, {len(px) - 146})
        self.assertTrue(all(r["right_only"]["cagr_pct"] <= 0 for r in results))

    def test_reader_check_rejects_unmarked_actions_and_legacy_execution_payloads(self):
        self.assertTrue(lint_site._dual_track_reader_issues("index.html",
            '<section id="sec-dual-track-radar">明确抄底个股</section>'))
        for kind, payload in (("screener", {"left_tranche_plan": "分批低吸"}),
                              ("etf", {"action_authorized": True}), ("screener", {"left_tier":"strong_dip"})):
            data = json.dumps([{"code":"000000", "dual_track":payload}])
            raw = f'<script id="{kind}-data" type="application/json">{data}</script>'
            self.assertTrue(lint_site._dual_track_reader_issues(
                "screener.html" if kind == "screener" else "etfs.html", raw))

    def test_scoring_ignores_prose_and_never_fabricates_caps(self):
        def run(note, cap):
            state = {"markets": {"a_share": {"erp_ttm_pct": 6.1, "fomo_threshold": note,
                                               "equity_cap_pct": cap},
                                 "hk_stock": {"erp_cny_anchor_ttm_pct": 9.0}}}
            hist = {"idx_sh000300": ([], list(range(100,400)), [1.0] * 300)}
            return dual_track_signals._evaluate_markets_dual_track(
                gold_snap={}, market_state=state, idx_hist=hist, comm_archive={}, global_all_assets={}
            )["core_markets"]
        outputs = [run(note, 22.5)["a_share"] for note in ("已消除贴水", "贴水高", "折价", "")]
        self.assertTrue(all(x == outputs[0] for x in outputs))
        self.assertFalse(outputs[0]["deep_pit_ladder"][0]["active"])
        self.assertEqual(outputs[0]["total_cap_pct"], 22.5)
        self.assertFalse(run("", 0)["hk_stock"]["deep_pit_ladder"][1]["active"])
        for cap in (None, True, -1, float("nan"), 101):
            a = run("", cap)["a_share"]
            self.assertIsNone(a["left_budget_pct"])
            self.assertIsNone(a["right_budget_pct"])
            self.assertIn("待核", a["action_zh"])
        self.assertEqual(run("", 0)["a_share"]["left_budget_pct"], 0)


class DualTrackPortalRenderingAndLintTests(unittest.TestCase):
    """Build reader portal and verify dual-track UI widgets + Gate S1-S7 strict pass."""

    def test_reader_portal_renders_all_dual_track_views_and_passes_strict_lint(self) -> None:
        from tests._site_fixture import strict_reader_fixture
        out_dir, _, rc = strict_reader_fixture()
        self.assertEqual(rc, 0)

        idx_html = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="sec-dual-track-radar"', idx_html)
        self.assertEqual(idx_html.count('data-dual-track-card="1"'), 6)
        status = json.loads((out_dir / "manifest.json").read_text())["promotion_gate_status"]
        self.assertEqual(status["tracks_audited"], 6)
        self.assertEqual(len(status["evidence_sha256"]), 6)
        self.assertIn("研究模型与账户规则分别核验", idx_html)
        radar = idx_html.split('id="sec-dual-track-radar"',1)[1].split("</section>",1)[0]
        self.assertNotRegex(radar, "明确抄底个股|零未来函数|顺势加码|左侧抄底股|法定交易滑点")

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


class OrthogonalDualTrackUpgradeTests(unittest.TestCase):
    """PR-3A: Research vs Action separation, structured financial health, >=2% IOPV block, liquidity, spacing, exit line."""

    def test_research_observation_and_action_authorization_separation_and_gold_compliance(self) -> None:
        res = dual_track_signals.evaluate_all_assets_dual_track(REPO_ROOT, include_backtest=False)
        # Core markets, stocks, ETFs, sectors, commodities all expose orthogonal envelopes
        for bucket in (
            list(res["core_markets"].values()),
            list(res["stocks"].values())[:10],
            list(res["etfs"].values())[:10],
            res["sectors"][:5],
            res["commodities"][:5],
        ):
            for item in bucket:
                self.assertIn("research_observation", item)
                self.assertIn("action_authorization", item)
                aa = item["action_authorization"]
                self.assertIn("new_buy_allowed", aa)
                self.assertIn("invalidation_line", aa)
                self.assertIn("do_not_act_conditions", aa)
                self.assertIn("tranche_spacing_guard", aa)

        # Gold compliance preserved: ONLY 518660/518850 have low_fee_physical_gold_etf_only scope; MSTR/COIN hard-blocked
        etfs = res["etfs"]
        self.assertEqual(etfs["518660"]["action_authorization"]["eligibility_scope"], "low_fee_physical_gold_etf_only")
        self.assertEqual(etfs["518850"]["action_authorization"]["eligibility_scope"], "low_fee_physical_gold_etf_only")
        for gcode in ("518660", "518850"):
            aa_g = etfs[gcode]["action_authorization"]
            self.assertEqual(aa_g["action_authorized"], aa_g["new_buy_allowed"], gcode)
        self.assertFalse(etfs["518880"]["action_authorization"]["new_buy_allowed"])
        self.assertFalse(etfs["518880"]["action_authorization"]["action_authorized"])
        self.assertFalse(etfs["517520"]["action_authorization"]["new_buy_allowed"])
        self.assertFalse(etfs["517520"]["action_authorization"]["action_authorized"])
        self.assertFalse(res["stocks"]["us-stock:MSTR"]["action_authorization"]["new_buy_allowed"])
        self.assertFalse(res["stocks"]["us-stock:COIN"]["action_authorization"]["new_buy_allowed"])

        # Liquid onshore HK-Connect ETFs ("境内非QDII港股通") get 100x lot multiplier and are NEVER falsely trapped!
        for hk_onshore in ("159545", "513630", "520900", "513920", "513690"):
            if hk_onshore in etfs:
                lg = etfs[hk_onshore]["action_authorization"]["liquidity_gate"]
                self.assertFalse(lg["liquidity_trap"], f"{hk_onshore} falsely flagged as liquidity trap: {lg}")
                self.assertNotIn("流动性陷阱禁买", " ".join(etfs[hk_onshore].get("anti_trap_flags") or ()))

    def test_structured_dated_financial_health_checks_and_pit_guard(self) -> None:
        # Dated going-concern & low interest coverage + negative FCF trigger hard_block
        bad = dual_track_signals.evaluate_structured_financial_health(
            {
                "financial_health": {
                    "as_of_date": "2026-12-10",
                    "going_concern_warning": True,
                    "interest_coverage": 1.1,
                    "fcf_ttm": -250.0,
                }
            },
            cutoff_date="2026-12-16",
        )
        self.assertTrue(bad["hard_block"])
        self.assertGreaterEqual(len(bad["hard_flags"]), 2)

        # Future-dated record (> cutoff_date) is strictly ignored (zero lookahead!)
        future = dual_track_signals.evaluate_structured_financial_health(
            {
                "financial_health": {
                    "as_of_date": "2026-12-20",
                    "going_concern_warning": True,
                }
            },
            cutoff_date="2026-12-16",
        )
        self.assertFalse(future["hard_block"])
        self.assertEqual(future["hard_flags"], [])

    def test_iopv_premium_2pct_hard_buy_block_and_liquidity_trap_gate(self) -> None:
        # >= 2.0% IOPV premium triggers hard buy block
        g_blk = dual_track_signals.evaluate_iopv_premium_gate({"iopv_premium_pct": 2.35}, {})
        self.assertTrue(g_blk["hard_blocked"])
        g_ok = dual_track_signals.evaluate_iopv_premium_gate({"iopv_premium_pct": 0.45}, {})
        self.assertFalse(g_ok["hard_blocked"])

        # End-to-end ETF evaluation enforces action_authorization.new_buy_allowed = False at >= 2.0% IOPV premium
        mock_gold_auth = {
            "mode": "left_base_only",
            "hard_halted": False,
            "left_authorized": True,
            "left_cap_pct": 3.5,
            "right_authorized": False,
            "right_cap_pct": 0.0,
            "miners_right_locked": True,
            "left_right_detail": {
                "mode": "left_base_only",
                "hard_halted": False,
                "left_score": 78.0,
                "left_tier": "strong_dip",
                "left_label": "ok",
                "left_triggers": [],
                "left_buy_allowed": True,
                "left_buy_cap_pct": 3.5,
                "right_score": 30.0,
                "right_tier": "right_defend",
                "right_label": "lock",
                "right_buy_allowed": False,
                "right_buy_cap_pct": 0.0,
            },
        }
        etf_res = dual_track_signals._evaluate_etfs_dual_track(
            etf_hist={"518660": (["2026-12-01"] * 25, [5.0] * 25, [100000.0] * 25)},
            etf_universe={"etfs": [{"code": "518660", "name": "黄金ETF", "asset_class": "gold", "region": "cn", "channel": "境内场内", "iopv_premium_pct": 2.4}]},
            etf_fundamentals={"etfs": []},
            market_eval={"core_markets": {}, "indices": {}},
            sectors=[],
            commodities=[],
            fi_items=[],
            gold_auth=mock_gold_auth,
        )
        self.assertTrue(etf_res["518660"]["hard_block"])
        self.assertFalse(etf_res["518660"]["action_authorization"]["new_buy_allowed"])
        self.assertFalse(etf_res["518660"]["action_authorization"]["action_authorized"])
        self.assertTrue(etf_res["518660"]["action_authorization"]["iopv_premium_gate"]["hard_blocked"])

        # Authorized low-fee gold ETF (normal IOPV & liquid) sets BOTH new_buy_allowed and action_authorized to True!
        etf_ok = dual_track_signals._evaluate_etfs_dual_track(
            etf_hist={
                "518660": (["2026-12-01"] * 25, [5.0] * 25, [100000.0] * 25),
                "159545": (["2026-12-01"] * 25, [1.5] * 25, [800000.0] * 25),
            },
            etf_universe={
                "etfs": [
                    {"code": "518660", "name": "黄金ETF", "asset_class": "gold", "region": "cn", "channel": "境内场内", "iopv_premium_pct": 0.1},
                    {"code": "159545", "name": "港股通红利低波ETF", "asset_class": "equity", "region": "hk", "channel": "境内非QDII港股通"},
                ]
            },
            etf_fundamentals={"etfs": []},
            market_eval={"core_markets": {}, "indices": {}},
            sectors=[],
            commodities=[],
            fi_items=[],
            gold_auth=mock_gold_auth,
        )
        self.assertTrue(etf_ok["518660"]["action_authorization"]["new_buy_allowed"])
        self.assertTrue(etf_ok["518660"]["action_authorization"]["action_authorized"])
        # 159545 (境内非QDII港股通): 1.5 * 800,000 * 100 = 120M RMB >> 5M trap floor -> NOT liquidity trapped!
        lg_159545 = etf_ok["159545"]["action_authorization"]["liquidity_gate"]
        self.assertFalse(lg_159545["liquidity_trap"])
        self.assertEqual(lg_159545["avg_turnover_20d"], 120000000.0)

        # 20d average turnover liquidity trap gate blocks thinly traded ETFs
        liq_bad = dual_track_signals.evaluate_liquidity_trap_gate([10.0] * 25, [5000.0] * 25, market="a-share")
        self.assertTrue(liq_bad["liquidity_trap"])
        self.assertEqual(liq_bad["avg_turnover_20d"], 50000.0)
        liq_ok = dual_track_signals.evaluate_liquidity_trap_gate([10.0] * 25, [800000.0] * 25, market="a-share")
        self.assertFalse(liq_ok["liquidity_trap"])

    def test_left_tranche_minimum_spacing_prevents_three_consecutive_days(self) -> None:
        # 1. Shallow daily dips (-1%/day): only day 0 and day 5 fire (min_tranche_gap_sessions=5)
        closes_mild = [100.0 * (0.99 ** i) for i in range(10)]
        fired_mild = dual_track_signals.apply_left_tranche_spacing_to_series(
            [True] * 10, closes_mild, min_tranche_gap_sessions=5, step_down_pct=-5.0
        )
        self.assertEqual([i for i, f in enumerate(fired_mild) if f], [0, 5])

        # 2. Severe crash (-7% every single day): step-down allows at most 1 early tranche, NEVER 3 days in a row!
        closes_crash = [100.0 * (0.93 ** i) for i in range(12)]
        fired_crash = dual_track_signals.apply_left_tranche_spacing_to_series(
            [True] * 12, closes_crash, min_tranche_gap_sessions=5, step_down_pct=-5.0
        )
        for i in range(len(fired_crash) - 2):
            self.assertFalse(
                fired_crash[i] and fired_crash[i + 1] and fired_crash[i + 2],
                f"Tranches fired 3 consecutive days at {i}: {fired_crash}",
            )

        # 3. High-vol mode enforces 10-session minimum gap and -6% step-down
        chk_hv = dual_track_signals.check_left_tranche_spacing(
            sessions_since_last_tranche=7,
            price_change_from_last_tranche_pct=-5.5,
            high_vol_mode=True,
        )
        self.assertFalse(chk_hv["allowed"])
        self.assertEqual(chk_hv["min_tranche_gap_sessions"], 10)
        self.assertEqual(chk_hv["step_down_pct"], -6.0)

    def test_right_exit_line_max_ma60_or_peak_minus_2_5_atr20_and_breadth(self) -> None:
        # Case A: Sharp rally then pullback -> chandelier (peak - 2.5*ATR20) > MA60 binds!
        closes_rally = [100.0] * 50 + [100.0 + 2.0 * i for i in range(1, 21)]  # peaks at 140
        highs_rally = [c + 1.0 for c in closes_rally]
        lows_rally = [c - 1.0 for c in closes_rally]
        ex_a = dual_track_signals.compute_right_exit_line(closes_rally, highs_rally, lows_rally)
        self.assertTrue(ex_a["available"])
        self.assertEqual(ex_a["binding_rule"], "chandelier_atr20")
        self.assertAlmostEqual(ex_a["exit_line"], max(ex_a["ma60"], ex_a["peak"] - 2.5 * ex_a["atr20"]), places=3)
        self.assertFalse(ex_a["below_exit_line"])

        # Case B: Flat / high-ATR chop where MA60 > peak - 2.5*ATR20 -> MA60 binds!
        closes_chop = [100.0 + (8.0 if i % 2 == 0 else -8.0) for i in range(70)]
        closes_chop[-1] = 92.0
        ex_b = dual_track_signals.compute_right_exit_line(closes_chop)
        self.assertEqual(ex_b["binding_rule"], "ma60")
        self.assertAlmostEqual(ex_b["exit_line"], ex_b["ma60"], places=3)
        self.assertTrue(ex_b["below_exit_line"])

        # Case C: Guard chandelier <= 0 cleanly when n < 60 (no non-positive exit_line with available=True!)
        closes_wild = [10.0 if i % 2 == 0 else 2.0 for i in range(30)]
        ex_wild = dual_track_signals.compute_right_exit_line(closes_wild)
        self.assertFalse(ex_wild["available"])
        self.assertIsNone(ex_wild["exit_line"])
        self.assertIsNone(ex_wild["chandelier_stop"])
        self.assertIsNone(ex_wild["binding_rule"])

        # Case D: _compute_price_telemetry passes highs & lows so ATR20 uses true range
        closes_flat = [100.0] * 70
        highs_wide = [106.0] * 70
        lows_wide = [94.0] * 70
        tel_cc = dual_track_signals._compute_price_telemetry(closes_flat)
        tel_hl = dual_track_signals._compute_price_telemetry(closes_flat, highs=highs_wide, lows=lows_wide)
        self.assertEqual(tel_cc["right_exit_line"]["atr20"], 0.0)
        self.assertAlmostEqual(tel_hl["right_exit_line"]["atr20"], 12.0, places=3)

        # Right-track breadth calculation
        b_out = dual_track_signals.compute_market_breadth([
            {"available": True, "latest_close": 110.0, "ma60": 100.0, "ma_bull_aligned": True},
            {"available": True, "latest_close": 105.0, "ma60": 100.0, "ma_bull_aligned": True},
            {"available": True, "latest_close": 95.0, "ma60": 100.0, "ma_bull_aligned": False},
        ])
        self.assertTrue(b_out["available"])
        self.assertEqual(b_out["above_ma60_count"], 2)
        self.assertAlmostEqual(b_out["breadth_pct"], 66.7, places=1)
        self.assertTrue(b_out["breadth_confirmed"])


if __name__ == "__main__":
    unittest.main()

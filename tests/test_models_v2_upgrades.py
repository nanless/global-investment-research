"""Comprehensive unit & regression tests for W1-C `models_v2` upgrades.

Covers:
  1. `dual_track_signals.py`: 6 P0/P1 fixes (17/17 commodities nested valuation, 9/9 satellites
     kline_id/code matching, right_score=None safe sorting, 518660/518850 action_authorized
     consistency, dd_250d_pct=None non-penalty, profitable PE>100 cap vs loss-making hard_block).
  2. `fixed_income_factor_graph.py`: causal `time_decay` & `apply_node_time_decay`.
  3. `scoring.py`: `sequential_e_value_compare`, `e_bh_fdr`, `e_backtest_es`,
     `deflated_sharpe_ratio` AR(1) + `min_trl`, and `hansen_spa_test`.
  4. `risk_cones.py`: `_DtACIState` saturated `tanh` Conformal PID + `compute_acmcp_intraday_shock_hint`.
  5. `regime_axes.py` & `promotion_gate.py`: `fit_causal_jump_model`, `sliced_wasserstein_shift`
     (locked `vol_only`), and Gate 1 `llm_knowledge_cutoff_date` pretraining-leak guard.
  6. `quant_recipes_stdlib.py`: all 8 pure-stdlib institutional quant recipes.
  7. `hypothesis_ledger.py`: AST structural hashing, complexity limits, tamper-evident lineage & `m_trials`.
"""

from __future__ import annotations

import math
from pathlib import Path
import random
import tempfile
import unittest

from scripts.models_v2 import (
    dual_track_signals,
    fixed_income_factor_graph,
    hypothesis_ledger,
    promotion_gate,
    quant_recipes_stdlib,
    regime_axes,
    risk_cones,
    scoring,
)


def _valid_gate1_base() -> dict:
    return {
        "pit_timestamp_ok": True,
        "pit_timestamps": [
            ("2026-09-01T08:00:00+08:00", "2026-09-02T09:30:00+08:00"),
            ("2026-10-01T08:00:00+08:00", "2026-10-02T09:30:00+08:00"),
        ],
        "canary_full_series": [1.0, 2.0, 3.0, 4.0],
        "canary_truncated_series": [1.0, 2.0, 3.0],
        "truncation_canary_max_abs_diff": 0.0,
        "maturity_queue_enforced": True,
        "maturity_violations": 0,
    }


class DualTrackBugFixTests(unittest.TestCase):
    """Verify all 6 P0/P1 bug fixes in `dual_track_signals.py`."""

    def test_commodities_nested_valuation_and_satellites_kline_id_restored(self) -> None:
        # 1. Commodities: nested valuation.adjusted_mispricing_pct restored (plus top-level fallback)
        mock_gaa = {
            "commodities_panoramic": {
                "benchmarks": [
                    {
                        "id": "cmd_HG",
                        "valuation": {"adjusted_mispricing_pct": 18.5},
                    },
                    {
                        "benchmark_id": "cmd_OIL",
                        "adjusted_mispricing_pct": -14.0,
                    },
                ]
            },
            "global_satellites_panoramic": {
                "indices": [
                    {"kline_id": "idx_TOPIX", "code": "TOPIX", "adjusted_mispricing_pct": 14.0},
                    {"code": "GDAXI", "adjusted_mispricing_pct": 11.5},
                    {"id": "idx_TWII", "valuation": {"adjusted_mispricing_pct": -9.0}},
                ]
            },
        }
        comm_rows = dual_track_signals._evaluate_commodities_dual_track(
            comm_archive={"daily": {}, "cot_pctiles": {}},
            gold_auth={"mode": "full_red_halt", "hard_halted": True},
            global_all_assets=mock_gaa,
        )
        by_id = {c["id"]: c for c in comm_rows}
        self.assertEqual(by_id["cmd_HG"]["mispricing_pct"], 18.5)
        self.assertTrue(any("18.5%" in t for t in by_id["cmd_HG"]["left_triggers"]))
        self.assertEqual(by_id["cmd_OIL"]["mispricing_pct"], -14.0)

        # 2. Non-US global satellites: kline_id / code / id all match cleanly
        mkt_eval = dual_track_signals._evaluate_markets_dual_track(
            gold_snap={},
            market_state={"markets": {}},
            idx_hist={},
            comm_archive={},
            global_all_assets=mock_gaa,
        )
        sats = {s["id"]: s for s in mkt_eval["core_markets"]["non_us_global"]["satellites"]}
        self.assertEqual(sats["idx_TOPIX"]["mispricing_pct"], 14.0)
        self.assertTrue(any("14.0%" in t for t in sats["idx_TOPIX"]["left_triggers"]))
        self.assertEqual(sats["idx_GDAXI"]["mispricing_pct"], 11.5)
        self.assertEqual(sats["idx_TWII"]["mispricing_pct"], -9.0)

    def test_sector_right_score_none_sorting_does_not_crash(self) -> None:
        # Two HK sectors lacking telemetry and ret_5d/ret_20d produce right_score=None; must sort without TypeError!
        gaa = {
            "hk_panoramic": {
                "sectors": [
                    {"name": "综合企业A", "price_pctile_406d": 15.0, "dy_gross_pct": 5.0},
                    {"name": "综合企业B", "price_pctile_406d": 20.0, "dy_gross_pct": 4.5, "ret_20d_pct": 4.0},
                ]
            }
        }
        secs = dual_track_signals._evaluate_sectors_dual_track(
            repo=Path(__file__).resolve().parent.parent,
            cutoff_date="2026-12-20",
            global_all_assets=gaa,
            etf_hist={},
            stock_hist={},
        )
        self.assertEqual(len(secs), 2)
        none_rows = [s for s in secs if s["right_score"] is None]
        self.assertEqual(len(none_rows), 1)

    def test_low_fee_gold_etf_action_authorized_matches_envelope_and_gold_auth(self) -> None:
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
            etf_hist={
                "518660": (["2026-12-01"] * 25, [5.0] * 25, [100000.0] * 25),
                "518850": (["2026-12-01"] * 25, [5.0] * 25, [100000.0] * 25),
                "518880": (["2026-12-01"] * 25, [5.0] * 25, [100000.0] * 25),
            },
            etf_universe={
                "etfs": [
                    {"code": "518660", "name": "工银黄金ETF", "asset_class": "gold", "region": "cn", "channel": "境内场内", "iopv_premium_pct": 0.1},
                    {"code": "518850", "name": "华夏黄金ETF", "asset_class": "gold", "region": "cn", "channel": "境内场内", "iopv_premium_pct": 0.1},
                    {"code": "518880", "name": "华安黄金ETF", "asset_class": "gold", "region": "cn", "channel": "境内场内", "iopv_premium_pct": 0.1},
                ]
            },
            etf_fundamentals={"etfs": []},
            market_eval={"core_markets": {}, "indices": {}},
            sectors=[],
            commodities=[],
            fi_items=[],
            gold_auth=mock_gold_auth,
        )
        for code in ("518660", "518850"):
            self.assertTrue(etf_res[code]["action_authorized"], code)
            self.assertEqual(
                etf_res[code]["action_authorized"],
                etf_res[code]["action_authorization"]["action_authorized"],
            )
            self.assertEqual(
                etf_res[code]["action_authorized"],
                etf_res[code]["action_authorization"]["new_buy_allowed"],
            )
        # Non-low-fee physical gold ETF stays strictly False at both levels
        self.assertFalse(etf_res["518880"]["action_authorized"])
        self.assertFalse(etf_res["518880"]["action_authorization"]["action_authorized"])

    def test_pe_gt_100_profitable_growth_capped_not_hard_blocked_and_dd_none_no_penalty(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        # Short 12-bar series => tel["available"] is False or dd_250d_pct handling tested explicitly
        # For dd_250d_pct=None check: use flat 25-bar history vs missing-dd synthetic telemetry
        base_sf = {
            "sovereign_10y_refs_pct": {"a-share": 1.7},
            "stocks": [
                {
                    "canonical_id": "a-share:300999",
                    "market": "a-share",
                    "code": "300999",
                    "name": "高成长盈利龙头",
                    "valuation_paradigm": "semi_normalized_pe",
                    "pe_ttm": 135.0,
                    "eps_ttm": 1.25,
                    "valuation_summary": {"valuation_z": 0.2, "quality_z": 0.6, "safety_z": 0.3},
                },
                {
                    "canonical_id": "a-share:300998",
                    "market": "a-share",
                    "code": "300998",
                    "name": "亏损题材股",
                    "valuation_paradigm": "semi_normalized_pe",
                    "pe_ttm": -28.0,
                    "eps_ttm": -0.80,
                    "valuation_summary": {"valuation_z": 0.2, "quality_z": 0.1},
                },
                {
                    "canonical_id": "a-share:300997",
                    "market": "a-share",
                    "code": "300997",
                    "name": "高PE叠负FCF",
                    "valuation_paradigm": "semi_normalized_pe",
                    "pe_ttm": 140.0,
                    "eps_ttm": 0.50,
                    "valuation_summary": {
                        "valuation_z": 0.0,
                        "active_guardrails": ["negative_fcf_guard"],
                    },
                },
            ],
        }
        hist = {
            f"a-share:{c}": (
                [f"2026-11-{i + 1:02d}" for i in range(25)],
                [100.0 - 0.5 * i for i in range(25)],
                [500000.0] * 25,
            )
            for c in ("300999", "300998", "300997")
        }
        out = dual_track_signals._evaluate_stocks_dual_track(
            repo=repo,
            cutoff_date="2026-12-20",
            stock_hist=hist,
            stock_fundamentals=base_sf,
            deep_dossiers={"dossiers": {}},
            global_all_assets={},
            gold_auth={"miners_right_locked": True},
            us_10y_pct=4.5,
            us_tech_new_cap_pct=10.0,
        )
        # Profitable PE>100 growth stock: NOT hard_block, capped <= 45.0 with explicit warning
        g = out["a-share:300999"]
        self.assertFalse(g["hard_block"])
        self.assertGreater(g["left_score"], 0.0)
        self.assertLessEqual(g["left_score"], 45.0)
        self.assertTrue(any("100x" in f for f in g["anti_trap_flags"]))

        # Loss-making stock: strictly hard_block with 0 score
        loss_s = out["a-share:300998"]
        self.assertTrue(loss_s["hard_block"])
        self.assertEqual(loss_s["left_score"], 0.0)

        # High PE + negative FCF: strictly hard_block
        neg_fcf = out["a-share:300997"]
        self.assertTrue(neg_fcf["hard_block"])
        self.assertEqual(neg_fcf["left_score"], 0.0)

        # Verify dd_250d_pct=None does NOT trigger the near-52w-high (-8 pt) penalty
        orig_tel_fn = dual_track_signals._compute_price_telemetry
        try:
            dual_track_signals._compute_price_telemetry = lambda *a, **kw: {
                "available": True,
                "dd_250d_pct": None,
                "dd_window_bars": None,
                "dd_peak_pct": None,
                "dev_200d_pct": None,
                "rsi_14": 50.0,
                "z_60d": 0.0,
                "boll_pct_b": 0.5,
                "vol_ratio_1d": 1.0,
                "ret_5d_pct": 0.0,
                "right_exit_line": None,
            }
            out_none_dd = dual_track_signals._evaluate_stocks_dual_track(
                repo=repo,
                cutoff_date="2026-12-20",
                stock_hist=hist,
                stock_fundamentals={
                    "sovereign_10y_refs_pct": {"a-share": 1.7},
                    "stocks": [{
                        "canonical_id": "a-share:300999",
                        "market": "a-share",
                        "code": "300999",
                        "name": "缺回撤测试股",
                        "valuation_paradigm": "core_consumer_pharma",
                        "pe_ttm": 20.0,
                        "valuation_summary": {"valuation_z": 0.0, "quality_z": 0.0},
                    }],
                },
                deep_dossiers={"dossiers": {}},
                global_all_assets={},
                gold_auth={"miners_right_locked": True},
                us_10y_pct=4.5,
                us_tech_new_cap_pct=10.0,
            )
            dual_track_signals._compute_price_telemetry = lambda *a, **kw: {
                "available": True,
                "dd_250d_pct": 0.0,
                "dd_window_bars": 250,
                "dd_peak_pct": 0.0,
                "dev_200d_pct": None,
                "rsi_14": 50.0,
                "z_60d": 0.0,
                "boll_pct_b": 0.5,
                "vol_ratio_1d": 1.0,
                "ret_5d_pct": 0.0,
                "right_exit_line": None,
            }
            out_zero_dd = dual_track_signals._evaluate_stocks_dual_track(
                repo=repo,
                cutoff_date="2026-12-20",
                stock_hist=hist,
                stock_fundamentals={
                    "sovereign_10y_refs_pct": {"a-share": 1.7},
                    "stocks": [{
                        "canonical_id": "a-share:300999",
                        "market": "a-share",
                        "code": "300999",
                        "name": "缺回撤测试股",
                        "valuation_paradigm": "core_consumer_pharma",
                        "pe_ttm": 20.0,
                        "valuation_summary": {"valuation_z": 0.0, "quality_z": 0.0},
                    }],
                },
                deep_dossiers={"dossiers": {}},
                global_all_assets={},
                gold_auth={"miners_right_locked": True},
                us_10y_pct=4.5,
                us_tech_new_cap_pct=10.0,
            )
        finally:
            dual_track_signals._compute_price_telemetry = orig_tel_fn
        self.assertGreater(
            out_none_dd["a-share:300999"]["left_score"],
            out_zero_dd["a-share:300999"]["left_score"],
        )


class FixedIncomeTimeDecayTests(unittest.TestCase):
    """Verify causal `time_decay` restoration in `fixed_income_factor_graph.py`."""

    def test_time_decay_exact_half_life_pre_event_and_propagation(self) -> None:
        td = fixed_income_factor_graph.time_decay
        self.assertAlmostEqual(td(0.0, 14.0), 1.0, places=9)
        self.assertAlmostEqual(td(14.0, 14.0), 0.5, places=9)
        self.assertAlmostEqual(td(28.0, 14.0), 0.25, places=9)
        self.assertGreater(td(-3.0, 14.0), td(-14.0, 14.0))
        self.assertGreater(td(-14.0, 14.0), 0.0)
        self.assertEqual(td(-30.0, 14.0), 0.0)
        self.assertEqual(td(math.nan, 14.0), 0.0)

        raw = {"CN_PBOC_YCC_WINDOW_GUIDANCE": 1.0, "US_FED_SEP_POLICY_PATH": 1.0}
        decayed = fixed_income_factor_graph.apply_node_time_decay(
            raw, {"CN_PBOC_YCC_WINDOW_GUIDANCE": 14.0, "US_FED_SEP_POLICY_PATH": 21.0}
        )
        self.assertAlmostEqual(decayed["CN_PBOC_YCC_WINDOW_GUIDANCE"], 0.5, places=6)
        self.assertAlmostEqual(decayed["US_FED_SEP_POLICY_PATH"], 0.5, places=6)

        fresh = fixed_income_factor_graph.propagate_fixed_income_impulses(raw)
        aged = fixed_income_factor_graph.propagate_fixed_income_impulses(
            raw, node_ages_days={"CN_PBOC_YCC_WINDOW_GUIDANCE": 14.0, "US_FED_SEP_POLICY_PATH": 21.0}
        )
        self.assertLess(abs(aged["rate_deltas_bp"]["CN10Y"]), abs(fresh["rate_deltas_bp"]["CN10Y"]))
        self.assertAlmostEqual(
            aged["rate_deltas_bp"]["US10Y"],
            aged["rate_deltas_bp"]["DFII10"] + aged["rate_deltas_bp"]["T10YIE"],
            places=2,
        )


class ScoringStatisticalUpgradesTests(unittest.TestCase):
    """Verify e-process, e-BH FDR, ES e-backtest, DSR AR(1)+MinTRL, and Hansen SPA."""

    def test_sequential_e_value_compare_and_e_bh_fdr(self) -> None:
        rng = random.Random(101)
        # Clear skill: model loss strictly lower than benchmark loss on average
        loss_b = [1.0 + rng.gauss(0.0, 0.15) for _ in range(180)]
        loss_m = [b - 0.12 + rng.gauss(0.0, 0.05) for b in loss_b]
        res_skill = scoring.sequential_e_value_compare(loss_m, loss_b, horizon=5, alpha=0.05)
        self.assertTrue(res_skill["reject_h0"])
        self.assertGreaterEqual(res_skill["e_value"], 20.0)
        self.assertEqual(res_skill["n_phases"], 5)

        # Pure null: identical mean losses -> should NOT reject
        loss_null = [b + rng.gauss(0.0, 0.08) for b in loss_b]
        res_null = scoring.sequential_e_value_compare(loss_null, loss_b, horizon=5, alpha=0.05)
        self.assertFalse(res_null["reject_h0"])
        self.assertLess(res_null["e_value"], 20.0)

        # e-BH FDR under arbitrary dependence
        ebh = scoring.e_bh_fdr([45.0, 28.0, 0.8, 1.2, 0.5], alpha=0.10)
        self.assertEqual(ebh["n_rejected"], 2)
        self.assertEqual(ebh["rejected_indices"], [0, 1])
        self.assertLessEqual(ebh["adjusted_q_values"][0], 0.10)
        self.assertGreater(ebh["adjusted_q_values"][2], 0.10)

    def test_e_backtest_es_distinguishes_calibrated_vs_understated_tail(self) -> None:
        rng = random.Random(202)
        rets = [rng.gauss(0.0, 0.01) for _ in range(300)]
        # Well-calibrated normal 5% VaR = -1.645%, ES = -2.063%
        ok = scoring.e_backtest_es(rets, [-0.01645] * len(rets), [-0.02063] * len(rets), alpha=0.05)
        self.assertFalse(ok["reject_model"])

        # Severely understated tail risk model (predicts VaR=-0.5%, ES=-0.6% on 1.5% daily vol)
        fat_rets = [rng.gauss(0.0, 0.02) for _ in range(300)]
        bad = scoring.e_backtest_es(fat_rets, [-0.005] * len(fat_rets), [-0.006] * len(fat_rets), alpha=0.05)
        self.assertTrue(bad["reject_model"])
        self.assertGreater(bad["e_value"], 20.0)

    def test_deflated_sharpe_ar1_min_trl_and_hansen_spa(self) -> None:
        d0 = scoring.deflated_sharpe_ratio(0.25, 0.01, n_eff=120, m_trials=10, rho1_autocorr=0.0)
        d_pos = scoring.deflated_sharpe_ratio(0.25, 0.01, n_eff=120, m_trials=10, rho1_autocorr=0.4)
        self.assertEqual(d0["ar1_var_mult"], 1.0)
        self.assertGreater(d_pos["ar1_var_mult"], 2.0)
        self.assertLess(d_pos["dsr"], d0["dsr"])
        self.assertIsNotNone(d0["min_track_record_length"])
        self.assertEqual(d0["min_trl"], d0["min_track_record_length"])
        self.assertGreater(d_pos["min_trl"], d0["min_trl"])
        # Invalid autocorrelation fails closed
        d_bad = scoring.deflated_sharpe_ratio(0.25, 0.01, n_eff=120, m_trials=10, rho1_autocorr=1.0)
        self.assertEqual(d_bad["status"], "invalid_autocorrelation")
        self.assertFalse(d_bad["passes_95"])

        # Hansen SPA: ordering p_lower <= p_consistent <= p_upper and detection of true winner
        rng = random.Random(303)
        bench = [1.0 + rng.gauss(0.0, 0.12) for _ in range(160)]
        models = {
            "winner": [b - 0.09 + rng.gauss(0.0, 0.06) for b in bench],
            "noise": [b + rng.gauss(0.0, 0.08) for b in bench],
            "bad_model": [b + 0.15 + rng.gauss(0.0, 0.08) for b in bench],
        }
        spa = scoring.hansen_spa_test(bench, models, n_boot=300, seed=42)
        self.assertLessEqual(spa["p_value_lower"], spa["p_value_consistent"])
        self.assertLessEqual(spa["p_value_consistent"], spa["p_value_upper"])
        self.assertEqual(spa["best_model_name"], "winner")
        self.assertTrue(spa["significant_at_05"])


class RiskConesPidAndAcmcpTests(unittest.TestCase):
    """Verify saturated tanh Conformal PID in `_DtACIState` and causal ACMCP shock hint."""

    def test_dtaci_pid_default_zero_and_saturated_bound_when_enabled(self) -> None:
        base = risk_cones._DtACIState(horizon=5)
        pid = risk_cones._DtACIState(horizon=5, ki=0.12, integrator_decay=0.90, integrator_cap=0.22)
        self.assertEqual(base.pid_integral_shift, 0.0)
        # Simulate 30 consecutive regime-shift misses
        for _ in range(30):
            base.update(4.0, 1.2, base.snapshot_log_scales())
            pid.update(4.0, 1.2, pid.snapshot_log_scales())
        self.assertEqual(base.pid_integral_shift, 0.0)
        self.assertGreater(pid.pid_integral_shift, 0.0)
        self.assertLessEqual(abs(pid.pid_integral_shift), 0.22 + 1e-12)
        self.assertGreaterEqual(pid.aci_scale, base.aci_scale)

    def test_acmcp_intraday_shock_hint_calm_vs_surge(self) -> None:
        calm = risk_cones.compute_acmcp_intraday_shock_hint(
            [0.004, -0.005, 0.003, -0.004, 0.002], baseline_daily_vol=0.01, horizon=20
        )
        self.assertEqual(calm["vol_hint_mult"], 1.0)
        self.assertFalse(calm["shock_detected"])
        self.assertFalse(calm["contaminates_calibration_pool"])

        surge = risk_cones.compute_acmcp_intraday_shock_hint(
            [0.005, -0.006, -0.032, 0.028, -0.036], baseline_daily_vol=0.01, horizon=20
        )
        self.assertTrue(surge["shock_detected"])
        self.assertGreater(surge["vol_hint_mult"], 1.15)
        self.assertLessEqual(surge["vol_hint_mult"], 1.45)
        self.assertFalse(surge["contaminates_calibration_pool"])


class RegimeAxesAndPromotionGateUpgradesTests(unittest.TestCase):
    """Verify causal jump model, 16-dir SWD shift, and Gate 1 LLM cutoff check."""

    def test_causal_jump_model_and_sliced_wasserstein_vol_only_lock(self) -> None:
        rng = random.Random(404)
        calm_obs = [[rng.gauss(-1.0, 0.2), rng.gauss(-0.8, 0.2)] for _ in range(35)]
        mid_obs = [[rng.gauss(0.0, 0.2), rng.gauss(0.1, 0.2)] for _ in range(35)]
        stress_obs = [[rng.gauss(2.2, 0.25), rng.gauss(2.0, 0.25)] for _ in range(30)]
        full = calm_obs + mid_obs + stress_obs

        jm_stress = regime_axes.fit_causal_jump_model(full, n_states=3, jump_penalty=4.0)
        self.assertEqual(jm_stress["status"], "ok")
        self.assertEqual(jm_stress["current_state"], 2)
        self.assertEqual(jm_stress["current_state_label"], "stress")
        self.assertEqual(jm_stress["direction_mode"], "vol_only")
        self.assertFalse(jm_stress["promoted"])

        # Sliced Wasserstein shift: calm vs calm low, calm vs stress high
        swd_same = regime_axes.sliced_wasserstein_shift(calm_obs[:20], calm_obs[15:], n_projections=16)
        swd_shift = regime_axes.sliced_wasserstein_shift(calm_obs, stress_obs, n_projections=16)
        self.assertFalse(swd_same["regime_shift_detected"])
        self.assertTrue(swd_shift["regime_shift_detected"])
        self.assertGreater(swd_shift["swd_1"], swd_same["swd_1"] * 4.0)
        self.assertEqual(swd_shift["direction_mode"], "vol_only")
        self.assertFalse(swd_shift["promoted"])

    def test_promotion_gate1_llm_knowledge_cutoff_blocks_memorization(self) -> None:
        # Backward compatible without llm_used
        base = _valid_gate1_base()
        self.assertTrue(promotion_gate.gate1_pit_canary(base)["passed"])

        # llm_used=True with event_date <= cutoff -> BLOCKED
        leaked = {
            **base,
            "llm_used": True,
            "llm_knowledge_cutoff_date": "2026-09-15",
            "event_date": "2026-09-10",
        }
        g_leak = promotion_gate.gate1_pit_canary(leaked)
        self.assertFalse(g_leak["passed"])
        self.assertFalse(g_leak["llm_leakage_ok"])

        # llm_used=True with missing cutoff -> BLOCKED
        no_cut = {**base, "llm_used": True, "event_date": "2026-11-01"}
        self.assertFalse(promotion_gate.gate1_pit_canary(no_cut)["passed"])

        # llm_used=True with event_date strictly after cutoff -> PASSES
        clean = {
            **base,
            "llm_used": True,
            "llm_knowledge_cutoff_date": "2026-08-01",
            "event_date": "2026-10-15",
        }
        g_ok = promotion_gate.gate1_pit_canary(clean)
        self.assertTrue(g_ok["passed"])
        self.assertTrue(g_ok["llm_leakage_ok"])


class QuantRecipesStdlibTests(unittest.TestCase):
    """Verify all 8 pure-stdlib institutional quant recipes."""

    def test_woodbury_bl_and_idzorek(self) -> None:
        cov = [
            [0.04, 0.01, 0.005],
            [0.01, 0.03, 0.004],
            [0.005, 0.004, 0.02],
        ]
        w_mkt = [0.45, 0.35, 0.20]
        P = [[1.0, -1.0, 0.0]]
        Q = [0.04]
        res_hi = quant_recipes_stdlib.woodbury_black_litterman(cov, w_mkt, P, Q, view_confidences=[0.999])
        res_lo = quant_recipes_stdlib.woodbury_black_litterman(cov, w_mkt, P, Q, view_confidences=[0.20])
        self.assertLess(abs(res_hi["view_fit_residuals"][0]), 1e-4)
        self.assertGreater(
            res_hi["posterior_returns"][0] - res_hi["posterior_returns"][1],
            res_lo["posterior_returns"][0] - res_lo["posterior_returns"][1],
        )
        self.assertAlmostEqual(sum(res_hi["normalized_weights"]), 1.0, places=5)

    def test_meucci_entropy_pooling(self) -> None:
        scenarios = [-0.08, -0.04, -0.01, 0.01, 0.03, 0.06, 0.10]
        prior = [1.0 / len(scenarios)] * len(scenarios)
        res = quant_recipes_stdlib.meucci_entropy_pooling(
            prior,
            eq_matrix=[scenarios],
            eq_targets=[0.03],
            ineq_matrix=[[1.0 if s < 0.0 else 0.0 for s in scenarios]],
            ineq_upper=[0.30],
        )
        self.assertTrue(res["converged"])
        self.assertAlmostEqual(sum(res["posterior_probs"]), 1.0, places=8)
        self.assertLess(res["max_constraint_violation"], 1e-5)
        self.assertGreater(res["kl_divergence"], 0.0)
        mean_post = sum(p * s for p, s in zip(res["posterior_probs"], scenarios))
        self.assertAlmostEqual(mean_post, 0.03, places=4)

    def test_nco_herc_cdar_dro_optimizer(self) -> None:
        rng = random.Random(505)
        # 4 assets: 2 calm bond-like, 2 volatile equity-like
        rows = []
        for _ in range(120):
            f_eq = rng.gauss(0.0004, 0.016)
            f_bd = rng.gauss(0.0002, 0.003)
            rows.append([
                f_bd + rng.gauss(0.0, 0.001),
                f_bd + rng.gauss(0.0, 0.0015),
                f_eq + rng.gauss(0.0, 0.005),
                f_eq + rng.gauss(0.0, 0.007),
            ])
        opt = quant_recipes_stdlib.nco_herc_cdar_dro_optimize(rows, max_weight=0.45)
        for key in ("weights_herc_cdar", "weights_nco", "weights_dro"):
            ws = opt[key]
            self.assertAlmostEqual(sum(ws), 1.0, places=5, msg=key)
            self.assertTrue(all(0.0 <= w <= 0.450001 for w in ws), msg=f"{key}={ws}")
        # Low-drawdown assets 0,1 should receive higher combined weight under HERC-CDaR than volatile 2,3
        self.assertGreater(
            opt["weights_herc_cdar"][0] + opt["weights_herc_cdar"][1],
            opt["weights_herc_cdar"][2] + opt["weights_herc_cdar"][3],
        )

    def test_alphalens_factor_diagnostics(self) -> None:
        rng = random.Random(606)
        assets = [f"A{i:02d}" for i in range(20)]
        sector_map = {a: ("TECH" if i < 10 else "BANK") for i, a in enumerate(assets)}
        facs, rets = {}, {}
        for d in range(12):
            dt = f"2026-{(d % 12) + 1:02d}-01"
            f_day, r_day = {}, {}
            for i, a in enumerate(assets):
                sig = (i % 10) - 4.5
                sec_bias = 10.0 if sector_map[a] == "TECH" else 0.0
                f_day[a] = sig + sec_bias + rng.gauss(0.0, 0.2)
                r_day[a] = 0.01 * sig + rng.gauss(0.0, 0.005)
            facs[dt] = f_day
            rets[dt] = r_day
        diag = quant_recipes_stdlib.alphalens_factor_diagnostics(facs, rets, sector_map=sector_map, n_quantiles=5)
        self.assertTrue(diag["industry_neutralized"])
        self.assertGreater(diag["mean_rank_ic"], 0.70)
        self.assertGreater(diag["monotonicity_spearman"], 0.90)
        self.assertGreater(diag["long_short_mean_return"], 0.0)
        self.assertIsNotNone(diag["top_quantile_turnover"])

    def test_quantstats_reader_metrics_and_brinson_carino(self) -> None:
        bench = [0.01, -0.02, -0.03, 0.015, -0.01, 0.02, -0.025, 0.01, 0.02, -0.015] * 4
        # Defensive portfolio: 0.5x downside beta, positive upside
        port = [0.012 if b >= 0 else 0.5 * b for b in bench]
        qs = quant_recipes_stdlib.quantstats_reader_risk_metrics(port, bench)
        self.assertGreater(qs["ulcer_index_pct"], 0.0)
        self.assertGreaterEqual(len(qs["top_drawdowns"]), 1)
        self.assertGreater(qs["omega_ratio"], 1.0)
        self.assertAlmostEqual(qs["downside_beta"], 0.5, places=2)

        periods = [
            {
                "wp": {"tech": 0.6, "bank": 0.4},
                "wb": {"tech": 0.5, "bank": 0.5},
                "rp": {"tech": 0.08, "bank": 0.02},
                "rb": {"tech": 0.06, "bank": 0.01},
            },
            {
                "wp": {"tech": 0.55, "bank": 0.45},
                "wb": {"tech": 0.5, "bank": 0.5},
                "rp": {"tech": -0.02, "bank": 0.04},
                "rb": {"tech": -0.03, "bank": 0.03},
            },
        ]
        attr = quant_recipes_stdlib.brinson_fachler_carino_attribution(periods)
        self.assertLess(abs(attr["linking_residual"]), 1e-10)
        self.assertGreater(attr["cumulative_active_return"], 0.0)

    def test_fixed_income_krd_zspread_rolldown_and_cb_and_etf_te(self) -> None:
        # 1. Fixed income 5Y 3% annual coupon bond on upward-sloping curve
        cfs = [(1.0, 3.0), (2.0, 3.0), (3.0, 3.0), (4.0, 3.0), (5.0, 103.0)]
        curve = {1.0: 0.020, 2.0: 0.024, 5.0: 0.032, 10.0: 0.038, 30.0: 0.042}
        fi0 = quant_recipes_stdlib.fixed_income_curve_analytics(cfs, curve, horizon_years=0.5)
        self.assertAlmostEqual(fi0["krd_sum"], fi0["effective_duration"], places=3)
        self.assertGreater(fi0["pure_rolldown_pct"], 0.0)
        # Re-price with +85bp Z-spread and verify inversion recovers 85bp
        p_85 = sum(cf * math.exp(-(quant_recipes_stdlib._interp_spot_rate(t, sorted(curve.items())) + 0.0085) * t) for t, cf in cfs)
        fi_z = quant_recipes_stdlib.fixed_income_curve_analytics(cfs, curve, market_price=p_85)
        self.assertAlmostEqual(fi_z["z_spread_bp"], 85.0, places=1)

        # 2. Convertible bond CB-IV & OAS exact self-consistency
        cb0 = quant_recipes_stdlib.convertible_bond_iv_oas(
            market_price=110.0, stock_price=10.0, conversion_price=10.0,
            maturity_years=3.0, coupon_rate=0.015, risk_free_rate=0.02, credit_spread=0.03, volatility=0.35,
        )
        cb_round = quant_recipes_stdlib.convertible_bond_iv_oas(
            market_price=cb0["theoretical_price"], stock_price=10.0, conversion_price=10.0,
            maturity_years=3.0, coupon_rate=0.015, risk_free_rate=0.02, credit_spread=0.03, volatility=0.35,
        )
        self.assertAlmostEqual(cb_round["implied_volatility"], 0.35, places=3)
        self.assertAlmostEqual(cb_round["oas_bp"], 300.0, places=0)

        # 3. ETF 3-layer tracking error attribution
        idx_r = [0.01, -0.008, 0.005, 0.012, -0.004, 0.007, -0.009, 0.006] * 5
        nav_r = [r - 0.00002 + (0.0003 if i % 2 == 0 else -0.0003) for i, r in enumerate(idx_r)]
        etf_r = [nr + (0.0015 if i % 3 == 0 else -0.00075) for i, nr in enumerate(nav_r)]
        te = quant_recipes_stdlib.etf_tracking_error_attribution(
            etf_r, idx_r, nav_returns=nav_r, ter_ann_pct=0.50, cash_drag_ann_pct=0.10
        )
        self.assertLess(abs(te["td_identity_residual_pct"]), 1e-8)
        self.assertAlmostEqual(te["layers"]["fee_and_cash_drag"]["td_ann_pct"], -0.60, places=2)
        self.assertGreater(te["layers"]["secondary_premium_discount"]["te_ann_pct"], 0.0)

    def test_quant_recipes_fail_closed_on_invalid_params_and_non_finite_matrices(self) -> None:
        cfs = [(1.0, 3.0), (2.0, 103.0)]
        curve = {1.0: 0.02, 2.0: 0.03}
        for bad_bump in (0.0, -1.0, float("nan"), float("inf")):
            res = quant_recipes_stdlib.fixed_income_curve_analytics(cfs, curve, bump_bp=bad_bump)
            self.assertEqual(res["status"], "invalid_inputs", f"bump_bp={bad_bump}")

        for bad_ppy in (0.0, -252.0, float("nan"), float("inf")):
            qs_bad = quant_recipes_stdlib.quantstats_reader_risk_metrics([0.01, -0.01, 0.02], periods_per_year=bad_ppy)
            self.assertEqual(qs_bad["status"], "invalid_inputs", f"qs ppy={bad_ppy}")
            te_bad = quant_recipes_stdlib.etf_tracking_error_attribution(
                [0.01, -0.01], [0.01, -0.01], periods_per_year=bad_ppy
            )
            self.assertEqual(te_bad["status"], "invalid_inputs", f"te ppy={bad_ppy}")

        # Non-finite matrices must fail closed (never return status="ok" with NaN weights)
        nan_rets = [[0.01, 0.02] for _ in range(12)]
        nan_rets[5][1] = float("nan")
        opt_bad = quant_recipes_stdlib.nco_herc_cdar_dro_optimize(nan_rets)
        self.assertEqual(opt_bad["status"], "invalid_inputs")

        inf_cov = [[0.04, float("inf")], [0.01, 0.03]]
        bl_bad = quant_recipes_stdlib.woodbury_black_litterman(inf_cov, [0.5, 0.5], [[1.0, -1.0]], [0.02])
        self.assertEqual(bl_bad["status"], "invalid_inputs")

        ep_bad = quant_recipes_stdlib.meucci_entropy_pooling([0.5, float("nan")])
        self.assertEqual(ep_bad["status"], "invalid_inputs")

        cb_bad = quant_recipes_stdlib.convertible_bond_iv_oas(float("nan"), 10.0, 10.0)
        self.assertEqual(cb_bad["status"], "invalid_inputs")

    def test_tf_convertible_price_does_not_add_extra_t0_coupon(self) -> None:
        # Degenerate zero-conversion straight bond with rf=0, spread=0, coupon=5%, T=1Y, face=100
        # Exact theoretical price must be 100 + 5 = 105.0 (NOT 105 + step_coupon from extra t=0 coupon)
        px, _, _ = quant_recipes_stdlib._tf_convertible_price(
            stock_price=10.0,
            conv_ratio=0.0,
            maturity_years=1.0,
            coupon_rate=0.05,
            risk_free_rate=0.0,
            credit_spread=0.0,
            volatility=0.20,
            face_value=100.0,
            call_price=None,
            put_price=None,
            n_steps=20,
        )
        self.assertAlmostEqual(px, 105.0, places=9)


class HypothesisLedgerTests(unittest.TestCase):
    """Verify AST structural hashing, complexity limits, lineage & automatic `m_trials`."""

    def test_ast_hash_canonicalization_and_complexity_enforcement(self) -> None:
        a1 = hypothesis_ledger.analyze_factor_expression("zscore(ep + dy)")
        a2 = hypothesis_ledger.analyze_factor_expression("zscore(  dy  +  ep  )")
        self.assertEqual(a1["ast_hash"], a2["ast_hash"])
        self.assertTrue(a1["complexity_ok"])

        # Disallowed function / attribute injection rejected
        bad_attr = hypothesis_ledger.analyze_factor_expression("__import__('os').system('id')")
        self.assertFalse(bad_attr["complexity_ok"])
        self.assertTrue(any("disallowed" in v for v in bad_attr["violations"]))

        # Overly deep/constant-heavy formula fails complexity cap
        overfit = hypothesis_ledger.analyze_factor_expression(
            "0.11*x1 + 0.22*x2 + 0.33*x3 + 0.44*x4 + 0.55*x5 + 0.66*x6 + 0.77*x7",
            max_constants=5,
        )
        self.assertFalse(overfit["complexity_ok"])
        self.assertTrue(any("constants_exceeded" in v for v in overfit["violations"]))

    def test_ledger_persistence_chain_integrity_lineage_and_m_trials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ledger.jsonl"
            led = hypothesis_ledger.HypothesisLedger(p)
            r1 = led.register_trial("h_root", expression="zscore(ep)", family="a_share_val", sharpe_ratio=0.65)
            r2 = led.register_trial("h_child", expression="zscore(ep + dy)", family="a_share_val", parent_id="h_root", sharpe_ratio=1.15)
            r3 = led.register_trial("h_dup", expression="zscore(dy + ep)", family="a_share_val", parent_id="h_child", sharpe_ratio=1.12)
            self.assertFalse(r1["is_duplicate_structure"])
            self.assertFalse(r2["is_duplicate_structure"])
            self.assertTrue(r3["is_duplicate_structure"])

            # Reload from disk & verify hash chain + monotonic m_trials
            led2 = hypothesis_ledger.HypothesisLedger(p)
            self.assertTrue(led2.verify_integrity()["valid"])
            gate_exp = led2.export_for_promotion_gate(family="a_share_val")
            self.assertEqual(gate_exp["m_trials"], 3)
            self.assertEqual(gate_exp["m_family"], 3)
            self.assertIsNotNone(gate_exp["trial_sharpe_std"])
            self.assertEqual([x["hypothesis_id"] for x in led2.lineage("h_dup")], ["h_root", "h_child", "h_dup"])

            # Tampering on disk breaks SHA-256 chain integrity
            raw_txt = p.read_text(encoding="utf-8").replace("0.65", "2.65")
            p.write_text(raw_txt, encoding="utf-8")
            led_tampered = hypothesis_ledger.HypothesisLedger(p)
            self.assertFalse(led_tampered.verify_integrity()["valid"])

    def test_ledger_concurrent_writers_preserve_flock_hash_chain_integrity(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "concurrent_ledger.jsonl"
            errors: list[Exception] = []

            def worker(worker_id: int) -> None:
                try:
                    led = hypothesis_ledger.HypothesisLedger(p)
                    for step in range(6):
                        led.register_trial(
                            f"w{worker_id}_h{step}",
                            expression=f"zscore(ep + {step + 1} * dy)",
                            family="concurrent_fam",
                            sharpe_ratio=0.5 + 0.05 * step,
                        )
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(wid,)) for wid in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            reloaded = hypothesis_ledger.HypothesisLedger(p)
            self.assertEqual(len(reloaded.records), 24)
            self.assertEqual([r["seq"] for r in reloaded.records], list(range(1, 25)))
            self.assertTrue(reloaded.verify_integrity()["valid"])


class PortfolioForwardBenchOvernightDriftTests(unittest.TestCase):
    """Verify overnight gap return drifts held weights without implicit free daily rebalancing."""

    def test_overnight_gap_drifts_static_weights_to_exact_buy_and_hold(self) -> None:
        from scripts import portfolio_forward_bench as pfb

        # Pure overnight gaps (open == close each day) with 0% cash yield & 0 friction:
        # Asset A rises +20% overnight each session; Asset B stays flat at 100.
        bars = {
            "a_share": [
                ["2026-12-01", 100.0, 100.0, 100.0, 100.0],
                ["2026-12-02", 100.0, 100.0, 100.0, 100.0],  # Static enters at Day 2 open
                ["2026-12-03", 120.0, 120.0, 120.0, 120.0],
                ["2026-12-04", 144.0, 144.0, 144.0, 144.0],
                ["2026-12-05", 172.8, 172.8, 172.8, 172.8],
            ],
            "us_stock": [
                ["2026-12-01", 100.0, 100.0, 100.0, 100.0],
                ["2026-12-02", 100.0, 100.0, 100.0, 100.0],
                ["2026-12-03", 100.0, 100.0, 100.0, 100.0],
                ["2026-12-04", 100.0, 100.0, 100.0, 100.0],
                ["2026-12-05", 100.0, 100.0, 100.0, 100.0],
            ],
        }
        zero_friction_markets = {"a_share": "cash", "us_stock": "cash"}
        sim = pfb.simulate_portfolio_forward(
            bars,
            decisions=[],
            static_weights={"a_share": 0.50, "us_stock": 0.50},
            slippage_mult=0.0,
            cash_annual_yield_pct=0.0,
            asset_markets=zero_friction_markets,
        )
        # True buy-and-hold final NAV = 0.5 * (172.8 / 100.0) + 0.5 * (100.0 / 100.0) = 1.364
        # (Implicit daily rebalance bug would give 1.1^3 = 1.331 instead!)
        self.assertAlmostEqual(sim["static_metrics"]["final_nav"], 1.364, places=5)


if __name__ == "__main__":
    unittest.main()

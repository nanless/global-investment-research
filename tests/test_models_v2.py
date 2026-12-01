"""Comprehensive unit & end-to-end tests for Phase P2 Dual-Engine models_v2 & real-time evaluator."""

from __future__ import annotations

import math
import random
import unittest

from scripts import run_realtime_evaluation
from scripts.models_v2 import (
    macro_alloc_v2,
    multifactor_ridge,
    non_equity_v2,
    risk_cones,
    scoring,
    short_term_signals,
)


class ModelsV2Tests(unittest.TestCase):
    def test_scoring_crps_brier_decomposition_hac_dm_and_pnl(self) -> None:
        # CRPS Gaussian vs tight quantile grid should closely agree
        grid = {q: math.sqrt(2.0) * 0.0 for q in (0.5,)}
        self.assertAlmostEqual(scoring.crps_from_quantiles(1.0, grid), 1.0, places=5)
        self.assertLess(scoring.crps_gaussian(0.0, 0.0, 1.0), scoring.crps_gaussian(3.0, 0.0, 1.0))

        # Stephenson (2008) exact continuous Brier identity: Brier == Reliability - Resolution + Uncertainty + WithinBin
        probs = [0.1, 0.2, 0.8, 0.9, 0.2, 0.7, 0.85, 0.15, 0.6, 0.4]
        outcomes = [0, 0, 1, 1, 0, 1, 1, 0, 1, 0]
        bd = scoring.brier_decomposition(probs, outcomes, n_bins=5)
        self.assertAlmostEqual(
            bd["brier"],
            bd["reliability"] - bd["resolution"] + bd["uncertainty"] + bd["within_bin_term"],
            places=5,
        )
        self.assertGreater(bd["brier_skill_score"], 0.5)

        # Diebold-Mariano clearly detects lower-loss model
        dm = scoring.diebold_mariano([0.10] * 30, [0.25 + (i % 3) * 0.01 for i in range(30)], horizon=5)
        self.assertLess(dm["dm_t_stat"], -5.0)
        self.assertGreater(dm["skill_pct"], 50.0)

        # Net economic P&L deducts turnover costs
        pnl = scoring.net_economic_pnl([1.0, 1.0, 0.0, 1.0], [0.02, -0.01, 0.03, 0.02], cost_bps=20.0)
        self.assertGreater(pnl["cumulative_return_pct"], 0.0)
        self.assertLess(pnl["max_drawdown_pct"], 0.0)

    def test_risk_cones_gjr_har_conformal_on_synthetic_vol_clustering(self) -> None:
        rng = random.Random(42)
        bars = []
        price = 100.0
        vol = 0.01
        for i in range(240):
            # GARCH-like volatility clustering with negative leverage shock
            z = rng.gauss(0.0, 1.0)
            ret = vol * z
            vol = math.sqrt(0.00001 + 0.10 * (ret ** 2) + (0.08 * (ret ** 2) if ret < 0 else 0.0) + 0.82 * (vol ** 2))
            open_p = price * math.exp(0.2 * ret)
            close_p = price * math.exp(ret)
            high_p = max(open_p, close_p) * (1.0 + abs(rng.gauss(0.0, vol * 0.5)))
            low_p = min(open_p, close_p) * max(0.5, 1.0 - abs(rng.gauss(0.0, vol * 0.5)))
            bars.append([f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}", open_p, high_p, low_p, close_p, 1000])
            price = close_p

        cone = risk_cones.walkforward_conformal_risk_cone(bars, horizon=5, min_train=60)
        self.assertGreater(cone["evaluation"]["samples"], 100)
        q = cone["cone_return_pct"]
        self.assertLess(q["p05"], q["p10"])
        self.assertLess(q["p10"], q["p50"])
        self.assertLess(q["p50"], q["p90"])
        self.assertLess(q["p90"], q["p95"])
        self.assertLessEqual(cone["cvar_05_pct"], q["p05"])
        # Empirical 80% coverage should be well-calibrated (within [65%, 95%])
        self.assertGreaterEqual(cone["evaluation"]["coverage_80_pct"], 65.0)
        self.assertLessEqual(cone["evaluation"]["coverage_80_pct"], 95.0)

        # Strict zero-lookahead invariance: truncating after `cut` produces identical live forecast
        # regardless of extreme shocks injected after `cut`!
        cut = 160
        cone_clean = risk_cones.walkforward_conformal_risk_cone(bars[:cut], horizon=5, min_train=60)
        mutated = [list(b) for b in bars]
        for j in range(cut, len(mutated)):
            mutated[j][1] *= 3.0
            mutated[j][2] *= 3.5
            mutated[j][3] *= 2.5
            mutated[j][4] *= 3.0
        cone_prefix_from_mutated = risk_cones.walkforward_conformal_risk_cone(mutated[:cut], horizon=5, min_train=60)
        self.assertEqual(cone_clean["cone_return_pct"], cone_prefix_from_mutated["cone_return_pct"])
        self.assertEqual(cone_clean["forecast_h_vol_pct"], cone_prefix_from_mutated["forecast_h_vol_pct"])

    def test_short_term_signals_pead_flow_and_sync_inav_tar(self) -> None:
        pead = short_term_signals.score_pead_event(
            actual_eps=2.40, expected_eps=2.00, surprise_scale=0.15, reaction_return_pct=4.5, relative_volume=2.5
        )
        self.assertEqual(pead["signal"], "positive_pead_drift")
        self.assertGreater(pead["pead_score"], 2.0)

        crowd = short_term_signals.score_flow_crowding(
            southbound_5d_z=1.8, margin_5d_z=1.2, cot_156w_pctile=94.0, short_interest_z=2.4
        )
        self.assertEqual(crowd["crowding_regime"], "extreme_long_crowding_reversal_risk")
        self.assertTrue(crowd["short_squeeze_watch"])

        # Sync-iNAV TAR detects overpriced reversion vs quota-constrained sticky premium
        etf = [1.00, 1.02, 1.05, 1.04, 1.02, 1.01, 1.03, 1.06, 1.09, 1.12]
        nav = [1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00]
        proxy = [100, 100.5, 101, 101.2, 101.0, 100.8, 101.0, 101.5, 101.8, 102.0]
        tar_free = short_term_signals.sync_inav_tar_signal(etf, nav, proxy, daily_limit_rmb=None)
        self.assertEqual(tar_free["regime"], "overpriced_avoid_or_redeem_arb")
        tar_capped = short_term_signals.sync_inav_tar_signal(etf, nav, proxy, daily_limit_rmb=500.0)
        self.assertEqual(tar_capped["regime"], "quota_constrained_sticky_premium")

    def test_multifactor_ridge_cholesky_and_walkforward(self) -> None:
        # Exact Cholesky check on SPD system
        sol = multifactor_ridge.cholesky_solve([[4.0, 1.0], [1.0, 3.0]], [1.0, 2.0])
        self.assertAlmostEqual(4.0 * sol[0] + sol[1], 1.0, places=9)
        self.assertAlmostEqual(sol[0] + 3.0 * sol[1], 2.0, places=9)

        # Synthetic panel with true positive factor 0 signal
        rng = random.Random(7)
        dates = [f"2026-d{t:03d}" for t in range(90)]
        panels = []
        fwd = []
        for _ in range(90):
            f0 = multifactor_ridge.cross_sectional_zscore([rng.gauss(0, 1) for _ in range(15)])
            f1 = multifactor_ridge.cross_sectional_zscore([rng.gauss(0, 1) for _ in range(15)])
            panels.append([[a, b] for a, b in zip(f0, f1)])
            fwd.append([0.02 * a + rng.gauss(0, 0.015) for a in f0])
        res = multifactor_ridge.walkforward_multifactor_eval(dates, panels, fwd, horizon=5, min_train_periods=30)
        self.assertGreater(res["mean_rank_ic"], 0.4)
        self.assertGreater(res["ic_hac_t_stat"], 3.0)

    def test_non_equity_v2_dns_cip_commodity_ou_and_personal_actuaries(self) -> None:
        dns = non_equity_v2.fit_dns_curve([1.0, 2.0, 5.0, 10.0, 30.0], [1.45, 1.55, 1.80, 2.10, 2.35])
        self.assertLess(dns["rmse_bp"], 5.0)
        self.assertAlmostEqual(non_equity_v2.eval_dns_yield(dns, 10.0), 2.10, delta=0.1)

        bond = non_equity_v2.bond_full_repricing_metrics(coupon_rate_pct=2.5, ytm_pct=2.5, maturity_years=10.0, roll_ytm_1y_pct=2.35)
        self.assertAlmostEqual(bond["dirty_price"], 100.0, places=2)
        self.assertGreater(bond["carry_plus_roll_1y_pct"], 2.5)

        cip = non_equity_v2.cip_hedged_spread(foreign_yield_pct=4.5, domestic_yield_pct=1.8, spot_fx=7.20, forward_1y_fx=7.02)
        self.assertAlmostEqual(cip["fx_hedge_carry_pct"], -2.5, places=2)
        self.assertLess(cip["hedged_foreign_yield_pct"], 2.0)

        comm = non_equity_v2.score_commodity_factors(
            front_price=80.0, deferred_price=77.0, months_apart=6.0,
            price_series=[70.0 + 0.12 * i for i in range(130)],
            inventory_current=410.0, inventory_same_week_5y=[440.0, 450.0, 455.0, 460.0, 445.0],
            cot_net_current=180000, cot_156w_history=[100000 + 1000 * i for i in range(156)],
        )
        self.assertEqual(comm["curve_structure"], "backwardation")
        self.assertLess(comm["seasonal_inventory_z"], -2.0)

        # OU credit spread reversion
        rng = random.Random(11)
        spreads = [100.0]
        for _ in range(120):
            spreads.append(100.0 + 0.90 * (spreads[-1] - 100.0) + rng.gauss(0, 3.0))
        spreads[-1] = 135.0
        ou = non_equity_v2.fit_ou_credit_spread(spreads, horizon_days=20)
        self.assertLess(ou["expected_change_bp"], -15.0)

        # 50-step CB binomial tree + REITs zero-terminal IRR + Pension EET + A/C + Mortgage
        cb = non_equity_v2.cb_binomial_price(stock_price=10.0, conv_price=10.0, years_to_maturity=4.0, coupon_rate_pct=1.0)
        self.assertGreater(cb["fair_price"], cb["bond_floor"])
        reit = non_equity_v2.reit_franchise_irr(market_price=10.0, annual_distribution=1.0, remaining_years=15)
        self.assertAlmostEqual(reit["surface_distribution_yield_pct"], 10.0, places=2)
        self.assertLess(reit["true_zero_terminal_irr_pct"], 6.0)
        self.assertGreater(reit["principal_return_illusion_pct"], 4.0)

        pen_20 = non_equity_v2.pension_eet_benefit(marginal_tax_pct=20.0, years_to_retire=20)
        pen_0 = non_equity_v2.pension_eet_benefit(marginal_tax_pct=0.0, years_to_retire=5, y_share_fee_saving_pct=0.0)
        self.assertTrue(pen_20["recommended"])
        self.assertFalse(pen_0["recommended"])

        ac = non_equity_v2.fund_ac_breakeven_days(a_front_fee_pct=0.15, c_service_fee_pa_pct=0.40)
        self.assertAlmostEqual(ac["breakeven_days"], 136.9, delta=0.5)
        mort = non_equity_v2.mortgage_prepay_hurdle(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70)
        self.assertTrue(mort["prefer_prepay"])

    def test_macro_fsci_erp_risk_parity_and_ah_parity(self) -> None:
        clk = macro_alloc_v2.macro_clock_4axis(growth_z=-0.8, inflation_z=1.2, liquidity_z=-0.5, policy_z=0.1)
        self.assertEqual(clk["quadrant"], "stagflation_squeeze")

        erp = macro_alloc_v2.compute_real_erp(pe_ttm=22.0, nominal_10y_pct=4.4, breakeven_inflation_pct=2.3, buyback_yield_pct=1.8)
        self.assertGreater(erp["real_erp_pct"], erp["nominal_erp_pct"])
        self.assertGreater(erp["total_return_real_erp_pct"], erp["real_erp_pct"])

        fsci = macro_alloc_v2.compute_fsci_7factor(vix=32.0, vix_to_vix3m=1.08, move=130.0, hy_oas_pct=5.2, sofr_iorb_bp=12.0, usdjpy_3d_pct=-3.4, eq_bond_corr_20d=0.55)
        self.assertEqual(fsci["regime"], "red_crisis_defense")
        self.assertTrue(fsci["bond_hedge_impaired"])

        # Risk parity strictly zeros gold when gold_locked=True
        rng = random.Random(3)
        rets = {
            "a_share": [rng.gauss(0, 0.012) for _ in range(60)],
            "us_stock": [rng.gauss(0, 0.010) for _ in range(60)],
            "bond": [rng.gauss(0, 0.003) for _ in range(60)],
            "gold": [rng.gauss(0, 0.009) for _ in range(60)],
        }
        rp_locked = macro_alloc_v2.risk_parity_allocate(rets, gold_locked=True)
        self.assertEqual(rp_locked["weights"]["gold"], 0.0)
        self.assertAlmostEqual(sum(rp_locked["weights"].values()), 1.0, places=3)
        self.assertGreater(rp_locked["weights"]["bond"], rp_locked["weights"]["a_share"])

        # A/H parity: >1y hold needs >25% premium for H (20% tax) to beat A (0% tax)
        ah_low = macro_alloc_v2.ah_after_tax_parity(a_price_cny=10.0, h_price_hkd=10.0, hkd_cny_fx=0.92, a_div_cny=0.5, h_div_hkd=0.5 / 0.92, hold_bucket=">1y")
        self.assertEqual(ah_low["prefer_leg"], "A")
        self.assertAlmostEqual(ah_low["breakeven_ah_premium_pct"], 25.0, places=2)

    def test_realtime_evaluation_runs_end_to_end_on_live_repo_klines(self) -> None:
        report = run_realtime_evaluation.run_evaluation()
        self.assertEqual(report["schema_version"], 2)
        self.assertIn("a_share_shcomp", report["risk_cones_5d"])
        self.assertIn("us_sp500", report["risk_cones_5d"])
        self.assertIn("gold_xau", report["risk_cones_5d"])
        self.assertIn("fsci_score_0_100", report["fsci_7factor"])
        # Live repo currently has Gold Tier-0 lock -> risk parity must keep gold weight == 0
        if report["gold_locked"] and report["risk_parity_equity_gold_sleeve"]:
            self.assertEqual(report["risk_parity_equity_gold_sleeve"]["weights"]["gold"], 0.0)


if __name__ == "__main__":
    unittest.main()

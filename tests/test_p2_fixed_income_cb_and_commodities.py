"""Comprehensive verification tests for Phase P2-C:
  1. Fritsch-Carlson Monotone Cubic PCHIP (`pchip_yield_curve`) & Fixed-lambda=0.35 DNS (`fit_dns_curve`)
  2. Kendall-Corrected Break-Gated Dual-Regime Credit OU (`fit_ou_credit_spread`)
  3. Exact Tsiveriotis-Fernandes (TF) / Ayache-Forsyth-Vetzal (AFV) CB Pricer + 4-Part Honest Decomposition
  4. `fixed_income_valuation.py` PCHIP + Tax SSOT (`tax_rules.py`) + 1Y/2Y REIT Yield + Actual-Yield Mortgage Check + Zero 5d Drift
  5. `commodity_valuation.py` mu=0 5d Risk Cones + Zero 2025 Look-Ahead + `159985` Verified Roll + Gold/Oil Ratio Fix + Dual-Track Diagnostics
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import math
from pathlib import Path
import random
import time
import unittest

from scripts.gir_core import tax_rules
from scripts.models_v2 import (
    commodity_state_engine,
    commodity_valuation,
    fixed_income_valuation,
    non_equity_v2,
    scoring,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestP2FixedIncomeCBAndCommodities(unittest.TestCase):
    # -----------------------------------------------------------------------
    # 1. Fritsch-Carlson Monotone PCHIP & Fixed-lambda=0.35 DNS
    # -----------------------------------------------------------------------

    def test_pchip_exact_knots_zero_overshoot_on_inverted_curve_and_dns_035_stability(self) -> None:
        cn_t = [0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 30.0]
        cn_y = [1.1781, 1.1789, 1.1633, 1.1700, 1.1849, 1.3093, 1.3807, 1.5578, 2.0411]

        us_t = [0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 20.0, 30.0]
        us_y = [4.3712, 4.5025, 4.6950, 4.8600, 4.8850, 4.8950, 4.9650, 5.0700, 5.4700, 5.4200]
        inv_us_y = [5.45, 5.40, 5.15, 4.75, 4.45, 4.20, 4.18, 4.22, 4.52, 4.40]

        for label, ts, ys in (("CN", cn_t, cn_y), ("US", us_t, us_y), ("InvertedUS", us_t, inv_us_y)):
            with self.subTest(curve=label):
                curve = non_equity_v2.pchip_yield_curve(ts, ys)
                self.assertEqual(curve["model"], "PCHIP")
                self.assertEqual(curve["role"], "exact_repricing_and_rolldown")
                # Exact 0.00bp knot reproduction
                self.assertEqual(curve["rmse_bp"], 0.0)
                for t_k, y_k in zip(ts, ys):
                    self.assertAlmostEqual(non_equity_v2.eval_pchip_yield(curve, t_k), y_k, places=10)

                # Strictly zero overshoot across every subinterval (even on inverted/humped curves!)
                for k in range(len(ts) - 1):
                    y_lo = min(ys[k], ys[k + 1])
                    y_hi = max(ys[k], ys[k + 1])
                    for step in range(1, 20):
                        tau = ts[k] + (ts[k + 1] - ts[k]) * (step / 20.0)
                        val = non_equity_v2.eval_pchip_yield(curve, tau)
                        self.assertGreaterEqual(val, y_lo - 1e-12, f"{label} undershoot at tau={tau}")
                        self.assertLessEqual(val, y_hi + 1e-12, f"{label} overshoot at tau={tau}")

                # Flat boundary clamping prevents wild 50Y/100Y blowups
                self.assertEqual(non_equity_v2.eval_pchip_yield(curve, 0.05), ys[0])
                self.assertEqual(non_equity_v2.eval_pchip_yield(curve, 100.0), ys[-1])
                self.assertIsNotNone(curve["loo_interior_rmse_bp"])
                self.assertLess(curve["loo_interior_rmse_bp"], 12.0)

        # Fixed-lambda=0.35 Diebold-Li DNS (macro factor extractor ONLY)
        cn_dns_035 = non_equity_v2.fit_dns_curve(cn_t, cn_y)
        cn_dns_old = non_equity_v2.fit_dns_curve(cn_t, cn_y, lam=0.7308)
        self.assertEqual(cn_dns_035["lambda"], 0.35)
        self.assertEqual(cn_dns_035["role"], "macro_factor_extractor_only")
        self.assertAlmostEqual(cn_dns_035["curvature_peak_tenor_y"], 5.12, delta=0.05)
        self.assertLess(cn_dns_035["rmse_bp"], 3.5)
        self.assertLess(cn_dns_035["rmse_bp"], cn_dns_old["rmse_bp"] * 0.4)

        # Sparse <=3-point stability: curvature ridge floor alpha_curv >= 0.05 prevents beta2 explosion (-7.41!)
        for label, s_y in (
            ("CN_3pt", [1.1700, 1.5578, 2.0411]),
            ("US_3pt", [4.8600, 5.0700, 5.4200]),
            ("InvUS_3pt", [5.1000, 4.3000, 4.4500]),
        ):
            with self.subTest(sparse=label):
                sparse_dns = non_equity_v2.fit_dns_curve([2.0, 10.0, 30.0], s_y)
                self.assertTrue(sparse_dns["sparse_curvature_regularized"])
                self.assertGreaterEqual(sparse_dns["alpha_curv"], 0.05)
                self.assertLess(abs(sparse_dns["curvature_beta2"]), 2.0)
                # Even if caller passes tiny alpha_curv, <=3pt enforces the >=0.05 floor!
                forced_dns = non_equity_v2.fit_dns_curve([2.0, 10.0, 30.0], s_y, alpha_curv=1e-6)
                self.assertGreaterEqual(forced_dns["alpha_curv"], 0.05)
                self.assertLess(abs(forced_dns["curvature_beta2"]), 2.0)

        # P2-2: fit_dns_curve must reject duplicate or non-positive tenors via _validate_curve_pairs
        with self.assertRaises(ValueError):
            non_equity_v2.fit_dns_curve([2.0, 2.0, 10.0], [1.2, 1.3, 1.6])
        with self.assertRaises(ValueError):
            non_equity_v2.fit_dns_curve([0.0, 2.0, 10.0], [1.2, 1.3, 1.6])

    # -----------------------------------------------------------------------
    # 2. Kendall-Corrected Break-Gated Dual-Regime Credit OU
    # -----------------------------------------------------------------------

    def test_kendall_break_gated_credit_ou_under_100bp_wmp_shock_and_evidence_tags(self) -> None:
        rng = random.Random(42)
        base = [45.0]
        for _ in range(160):
            base.append(45.0 + 0.94 * (base[-1] - 45.0) + rng.gauss(0.0, 1.5))

        # Both 20-day WMP redemption crisis ramp AND sudden 1-day +100bp shock
        wmp_ramp = base + [base[-1] + 5.0 * k for k in range(1, 21)]
        wmp_jump = base + [base[-1] + 100.0]

        for label, series in (("wmp_20d_ramp_+100bp", wmp_ramp), ("wmp_1d_jump_+100bp", wmp_jump)):
            with self.subTest(shock=label):
                ou = non_equity_v2.fit_ou_credit_spread(series, horizon_days=20)
                # Unit-root clamp pins theta to rolling 120d median (< 200bp, NEVER 781.5bp / 10,264bp!)
                self.assertTrue(ou["unit_root_clamped"])
                self.assertLess(ou["equilibrium_theta_bp"], 200.0)
                self.assertGreater(ou["equilibrium_theta_bp"], 20.0)
                self.assertAlmostEqual(ou["equilibrium_theta_bp"], ou["rolling_120d_median_bp"], places=2)
                # Break gate g_t -> 0 cleanly reverts expected change to Random Walk (0bp)
                self.assertGreater(abs(ou["break_z_20d"]), 4.0)
                self.assertLess(ou["break_gate_g"], 0.01)
                self.assertLess(abs(ou["expected_change_bp"]), 0.25)
                self.assertEqual(ou["regime"], "structural_break_rw")
                self.assertLess(ou["n_eff"], 20.0)
                self.assertEqual(ou["evidence_label"], "exploratory_reference")

        # Stationary fast-reverting OU with N_eff >= 20 -> calibrated_ou & positive Kendall bias correction
        rng_fast = random.Random(7)
        fast = [60.0]
        for _ in range(200):
            fast.append(60.0 + 0.55 * (fast[-1] - 60.0) + rng_fast.gauss(0.0, 2.0))
        ou_fast = non_equity_v2.fit_ou_credit_spread(fast, horizon_days=20)
        self.assertGreater(ou_fast["ar1_phi_kendall"], ou_fast["ar1_phi_ols"])
        self.assertFalse(ou_fast["unit_root_clamped"])
        self.assertGreaterEqual(ou_fast["n_eff"], 20.0)
        self.assertEqual(ou_fast["evidence_label"], "calibrated_ou")

        # P0-7: Sticky spread +300bp jump ([50.0]*59 + [350.0] and short [50.0]*19 + [350.0])
        # must NOT be blinded by mad == 0; must trigger structural_break_rw with ~0bp expected change.
        for label, sticky in (
            ("sticky_60d_jump_300bp", [50.0] * 59 + [350.0]),
            ("sticky_20d_jump_300bp", [50.0] * 19 + [350.0]),
        ):
            with self.subTest(sticky=label):
                ou_sticky = non_equity_v2.fit_ou_credit_spread(sticky, horizon_days=20)
                self.assertGreater(abs(ou_sticky["break_z_20d"]), 10.0)
                self.assertLess(ou_sticky["break_gate_g"], 1e-6)
                self.assertEqual(ou_sticky["regime"], "structural_break_rw")
                self.assertLess(abs(ou_sticky["expected_change_bp"]), 0.01)

        # P0-7: Non-finite (NaN / Inf) observations must raise ValueError upfront
        for bad_val in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                non_equity_v2.fit_ou_credit_spread([50.0] * 25 + [bad_val])

    # -----------------------------------------------------------------------
    # 3. Exact TF / AFV CB Pricer: BVPS Continuity, Monotonicity & 4-Part 118064
    # -----------------------------------------------------------------------

    def test_tf_afv_cb_bvps_continuity_strict_monotonicity_and_118064_4part(self) -> None:
        # A. Per-node smooth BVPS check eliminates the -3.48 / -6.68 RMB 2-cent cliff at S=10.01 -> S=9.99!
        for cs, expected_engine in ((2.2, "TF_two_component"), (6.5, "AFV_hazard_jump_to_default")):
            with self.subTest(bvps_cliff_cs=cs):
                hi = non_equity_v2.cb_binomial_price_v2(
                    stock_price=10.01,
                    conv_price=14.0,
                    years_to_maturity=3.5,
                    coupon_rate_pct=1.2,
                    redemption_par=110.0,
                    rf_rate_pct=1.6,
                    credit_spread_pct=cs,
                    stock_vol_pct=35.0,
                    reset_prob=0.40,
                    bvps=10.00,
                )
                lo = non_equity_v2.cb_binomial_price_v2(
                    stock_price=9.99,
                    conv_price=14.0,
                    years_to_maturity=3.5,
                    coupon_rate_pct=1.2,
                    redemption_par=110.0,
                    rf_rate_pct=1.6,
                    credit_spread_pct=cs,
                    stock_vol_pct=35.0,
                    reset_prob=0.40,
                    bvps=10.00,
                )
                self.assertEqual(hi["pricing_engine"], expected_engine)
                self.assertGreaterEqual(hi["steps"], 100)
                diff = hi["model_fair_lower_bound"] - lo["model_fair_lower_bound"]
                self.assertGreaterEqual(diff, 0.0)
                self.assertLess(diff, 0.30, f"2-cent BVPS cliff detected: diff={diff:.4f}")

        # B. Strict monotonicity in S across [3.0, 25.0] for both TF and AFV (with and without reset)
        grid = [3.0, 4.5, 5.4, 5.6, 7.0, 8.2, 8.6, 9.5, 10.0, 11.5, 12.8, 13.0, 13.2, 16.0, 20.0, 25.0]
        for cs in (2.2, 6.5):
            for rp in (0.0, 0.40):
                with self.subTest(mono_cs=cs, reset_prob=rp):
                    prev_lo = -1.0
                    prev_hi = -1.0
                    for s in grid:
                        res = non_equity_v2.cb_binomial_price_v2(
                            stock_price=s,
                            conv_price=10.0,
                            years_to_maturity=3.5,
                            coupon_rate_pct=1.2,
                            redemption_par=110.0,
                            rf_rate_pct=1.6,
                            credit_spread_pct=cs,
                            stock_vol_pct=35.0,
                            reset_prob=rp,
                            bvps=5.5,
                        )
                        self.assertGreaterEqual(res["model_fair_lower_bound"], prev_lo - 1e-6)
                        self.assertGreaterEqual(res["model_fair_upper_bound"], prev_hi - 1e-6)
                        self.assertLessEqual(res["model_fair_lower_bound"], res["model_fair_upper_bound"] + 1e-6)
                        self.assertGreaterEqual(res["model_fair_lower_bound"], res["conversion_value"] - 1e-6)
                        prev_lo = res["model_fair_lower_bound"]
                        prev_hi = res["model_fair_upper_bound"]

        # C. Exact continuous-compounding bond-floor convergence as S -> 0 (TF and AFV)
        for cs in (2.0, 6.0):
            res0 = non_equity_v2.cb_binomial_price_v2(
                stock_price=0.01,
                conv_price=10.0,
                years_to_maturity=3.5,
                coupon_rate_pct=1.2,
                redemption_par=110.0,
                rf_rate_pct=1.6,
                credit_spread_pct=cs,
                put_price=0.0,
                reset_prob=0.0,
            )
            self.assertAlmostEqual(res0["model_fair_lower_bound"], res0["pure_bond_floor"], delta=0.05)

        # D. 4-Part Honest Decomposition on 118064 (exposing positive T+0 / non-call game residual!)
        self.assertIs(fixed_income_valuation.cb_binomial_price_v2, non_equity_v2.cb_binomial_price_v2)
        as_of = date(2026, 12, 3)
        years_to_mat = (date(2032, 1, 7) - as_of).days / 365.25
        no_call_until = (date(2027, 2, 25) - as_of).days / 365.25
        cfs = [
            ((date(yr, 1, 8) - as_of).days / 365.25, amt)
            for yr, amt in zip(range(2027, 2032), (0.10, 0.30, 0.60, 1.00, 1.50))
        ]
        cb118064 = non_equity_v2.cb_binomial_price_v2(
            stock_price=92.3,
            conv_price=48.5,
            years_to_maturity=years_to_mat,
            coupon_rate_pct=0.0,
            redemption_par=110.0,
            rf_rate_pct=1.32,
            credit_spread_pct=2.0,
            stock_vol_pct=42.0,
            call_trigger_ratio=1.30,
            no_call_until_years=no_call_until,
            coupon_cashflows=cfs,
            market_price=265.083,
        )
        self.assertEqual(cb118064["pricing_engine"], "TF_two_component")
        self.assertLess(cb118064["pure_bond_floor"], cb118064["model_fair_lower_bound"])
        self.assertLess(cb118064["model_fair_lower_bound"], cb118064["model_fair_upper_bound"])
        self.assertGreater(cb118064["unmodeled_game_t0_premium"], 40.0)
        self.assertAlmostEqual(
            cb118064["unmodeled_game_t0_premium"],
            265.083 - cb118064["model_fair_upper_bound"],
            places=2,
        )
        self.assertGreater(cb118064["market_minus_lower_bound"], 70.0)

        # E. P0-8: Bounded lattice runtime under extreme distressed drift (cs=25%, R=0.95, vol=5%)
        # must stay fast (<0.2s, steps <= 1200) and reject recovery_rate >= 1.0 when cs > 0!
        t0 = time.perf_counter()
        cb_stress = non_equity_v2.cb_binomial_price_v2(
            stock_price=10.0,
            conv_price=10.0,
            years_to_maturity=3.5,
            coupon_rate_pct=1.2,
            redemption_par=110.0,
            rf_rate_pct=1.6,
            credit_spread_pct=25.0,
            stock_vol_pct=5.0,
            recovery_rate=0.95,
            reset_prob=0.35,
        )
        elapsed_s = time.perf_counter() - t0
        self.assertLess(elapsed_s, 0.2, f"P0-8 CB lattice DoS regression: elapsed={elapsed_s:.3f}s")
        self.assertLessEqual(cb_stress["steps"], 1200)
        self.assertEqual(cb_stress["pricing_engine"], "AFV_hazard_jump_to_default")
        self.assertGreater(cb_stress["model_fair_lower_bound"], 0.0)

        for bad_r in (1.0, 1.05, -0.1, float("nan")):
            with self.assertRaises(ValueError):
                non_equity_v2.cb_binomial_price_v2(
                    stock_price=10.0,
                    conv_price=10.0,
                    years_to_maturity=3.5,
                    coupon_rate_pct=1.2,
                    credit_spread_pct=25.0,
                    recovery_rate=bad_r,
                )

        # F. P1-8: Near-bankrupt S=0.01 stock at cs=25% must NEVER hallucinate phantom reset value!
        cb_bankrupt = non_equity_v2.cb_binomial_price_v2(
            stock_price=0.01,
            conv_price=10.0,
            years_to_maturity=3.5,
            coupon_rate_pct=1.2,
            redemption_par=110.0,
            rf_rate_pct=1.6,
            credit_spread_pct=25.0,
            stock_vol_pct=35.0,
            put_price=0.0,
            reset_prob=0.35,
            bvps=None,
            recovery_rate=0.40,
        )
        self.assertEqual(cb_bankrupt["clause_value_delta"], 0.0)
        self.assertAlmostEqual(cb_bankrupt["model_fair_lower_bound"], cb_bankrupt["pure_bond_floor"], delta=0.20)

        cb_bankrupt_bvps = non_equity_v2.cb_binomial_price_v2(
            stock_price=0.01,
            conv_price=10.0,
            years_to_maturity=3.5,
            coupon_rate_pct=1.2,
            redemption_par=110.0,
            rf_rate_pct=1.6,
            credit_spread_pct=25.0,
            stock_vol_pct=35.0,
            put_price=0.0,
            reset_prob=0.35,
            bvps=0.005,
            recovery_rate=0.40,
        )
        self.assertLess(cb_bankrupt_bvps["clause_value_delta"], 1.0)

    # -----------------------------------------------------------------------
    # 4. Fixed-Income Valuation: PCHIP + Dynamic VAT + QII + REIT 1Y/2Y + Mortgage + Zero 5d Drift
    # -----------------------------------------------------------------------

    def test_fixed_income_valuation_pchip_dynamic_vat_qii_reit_mortgage_and_zero_5d_drift(self) -> None:
        fi = fixed_income_valuation.evaluate_fixed_income_panoramic(REPO_ROOT, include_backtest=False)

        # Layer 1: PCHIP repricing (0.00bp), Fixed-lambda=0.35 DNS (<3.5bp CN), NSS 100Y deprecated, zero 5d drift
        l1 = fi["layer1_sovereign_curves"]
        self.assertEqual(l1["cn_curve"]["pricing_model"], "PCHIP")
        self.assertEqual(l1["cn_curve"]["pchip_rmse_bp"], 0.0)
        self.assertEqual(l1["cn_curve"]["dns_macro_factors"]["lambda"], 0.35)
        self.assertEqual(l1["cn_curve"]["dns_macro_factors"]["role"], "macro_factor_extractor_only")
        self.assertLess(l1["cn_curve"]["dns_fixed_rmse_bp"], 3.5)
        self.assertTrue(l1["cn_curve"]["nss_params"]["deprecated_for_repricing"])
        self.assertIsNone(l1["cn_curve"]["nss_params"]["extrap_100y_pct"])
        self.assertEqual(l1["us_curve"]["pricing_model"], "PCHIP")
        self.assertEqual(l1["us_curve"]["pchip_rmse_bp"], 0.0)
        self.assertIsNone(l1["us_curve"]["nss_params"]["extrap_100y_pct"])

        for rk, node in l1["nodes"].items():
            self.assertEqual(node["forecast_5d_delta_bp"], 0.0, rk)
            if node["cone_5d_delta_bp"] is not None:
                self.assertEqual(node["cone_5d_delta_bp"]["eff_drift_bp"], 0.0, rk)

        # Direct check on _fast_etf_conformal_cone_pct: horizon == 5 forces eff_drift_pct == 0.0
        synth_bars = [
            [(date(2026, 1, 1) + timedelta(days=i)).isoformat(), 100.0, 101.0, 99.0, 100.0 + (i % 7) * 0.3, 1000]
            for i in range(90)
        ]
        c5 = fixed_income_valuation._fast_etf_conformal_cone_pct(
            synth_bars, expected_ret_pct=4.5, horizon=5, vol_multiplier=1.0
        )
        c20 = fixed_income_valuation._fast_etf_conformal_cone_pct(
            synth_bars, expected_ret_pct=4.5, horizon=20, vol_multiplier=1.0
        )
        self.assertEqual(c5["eff_drift_pct"], 0.0)
        self.assertEqual(c20["eff_drift_pct"], 4.5)

        # Layer 3: Dynamic maturing VAT share wired to tax_rules.estimate_bond_etf_vat_share + Retail 0% vs ETF 3/103
        as_of = fi["as_of_date"]
        etfs = fi["layer3_etf_universe"]["etfs"]
        tax_sum = fi["layer3_etf_universe"]["tax_ssot_summary"]
        self.assertEqual(tax_sum["retail_direct_cgb_vat_rate"], 0.0)
        self.assertAlmostEqual(tax_sum["public_bond_etf_vat_rate"], 3.0 / 103.0, places=6)
        self.assertTrue(tax_sum["us_bond_qii_registry_wired"])

        for code in ("511580", "511260", "511520", "511090", "511130"):
            spec = tax_rules.CN_BOND_ETF_TAX_SPECS[code]
            expected_share = tax_rules.estimate_bond_etf_vat_share(
                as_of,
                spec["avg_maturity_years"],
                grandfathered_sovereign=True,
                index_window_years=spec["index_window_years"],
            )
            self.assertEqual(etfs[code]["vat_share_effective"], expected_share, code)
            self.assertEqual(etfs[code]["retail_direct_cgb_vat_rate"], 0.0, code)
            self.assertGreater(etfs[code]["direct_cgb_vs_etf_tax_edge_bp"], 0.0, code)
        # Shorter maturity sovereign ETFs roll over faster -> higher VAT-taxable vintage share
        self.assertGreater(etfs["511580"]["vat_share_effective"], etfs["511260"]["vat_share_effective"])
        self.assertGreater(etfs["511260"]["vat_share_effective"], etfs["511090"]["vat_share_effective"])

        # Reconciled US Bond ETF QII registry (BND 45%, USHY 15%, VTIP/VBIL Vanguard no-monthly-QII)
        self.assertEqual(etfs["BND"]["qii_profile"]["qii_exempt_pct"], 45.0)
        self.assertTrue(etfs["BND"]["vanguard_no_monthly_qii_notice"])
        self.assertEqual(etfs["BND"]["conservative_default_wht_pct"], 10.0)
        self.assertAlmostEqual(etfs["BND"]["effective_wht_with_refund_pct"], 5.5, places=2)

        self.assertEqual(etfs["USHY"]["qii_profile"]["qii_exempt_pct"], 15.0)
        self.assertAlmostEqual(etfs["USHY"]["conservative_default_wht_pct"], 8.5, places=2)

        for vg in ("VTIP", "VBIL"):
            self.assertEqual(etfs[vg]["qii_profile"]["qii_exempt_pct"], 100.0, vg)
            self.assertTrue(etfs[vg]["vanguard_no_monthly_qii_notice"], vg)
            self.assertEqual(etfs[vg]["effective_broker_refund_default"], 0.0, vg)
            self.assertEqual(etfs[vg]["conservative_default_wht_pct"], 10.0, vg)
            self.assertEqual(etfs[vg]["effective_wht_with_refund_pct"], 0.0, vg)
            self.assertGreater(etfs[vg]["tax_drag_pct"], 0.0, vg)

        for ish in ("SGOV", "SHY", "TLT", "USFR"):
            self.assertEqual(etfs[ish]["qii_profile"]["qii_exempt_pct"], 100.0, ish)
            self.assertFalse(etfs[ish]["vanguard_no_monthly_qii_notice"], ish)
            self.assertEqual(etfs[ish]["conservative_default_wht_pct"], 0.0, ish)
            self.assertEqual(etfs[ish]["tax_drag_pct"], 0.0, ish)

        # Layer 4: Full 1Y/2Y rolling REIT yield, franchise amortization separation & ACTUAL-yield mortgage check
        # Keep structural invariants on live repo state (no live-date seasonal-bias or hardcoded-rate shackles!).
        creit = fi["layer4_cb_reit_repo"]["c_reits"]
        self.assertEqual(creit["yield_window_basis"], "full_1y_rolling_tr_minus_px")
        self.assertGreaterEqual(creit["aligned_window"]["sessions"], 220)
        self.assertGreaterEqual(creit["aligned_window"]["calendar_days"], 340)
        self.assertIsNotNone(creit["implied_ann_dist_yield_1y_pct"])
        self.assertIsNotNone(creit["implied_ann_dist_yield_2y_pct"])
        if creit["window_150d_biased_yield_pct"] is not None:
            expected_bias_bp = round(
                (creit["window_150d_biased_yield_pct"] - creit["implied_ann_dist_yield_1y_pct"]) * 100.0, 1
            )
            self.assertEqual(creit["seasonal_150d_bias_bp"], expected_bias_bp)

        amort = creit["franchise_amortization_decomposition"]
        self.assertGreater(amort["estimated_index_amortization_return_pct"], 0.0)
        self.assertLess(amort["estimated_economic_net_yield_ex_amort_pct"], creit["implied_ann_dist_yield_1y_pct"])

        mort = creit["benchmarks"]["mortgage_hurdle_check"]
        self.assertEqual(mort["mortgage_hurdle_pct"], creit["benchmarks"]["mortgage_rate_pct"])
        self.assertEqual(mort["candidate_net_yield_pct"], creit["implied_ann_dist_yield_pct"])
        self.assertEqual(creit["benchmarks"]["mortgage_comparison_basis"], "actual_reit_1y_observed_yield")

        mort_ex = creit["benchmarks"]["mortgage_hurdle_check_ex_amort"]
        self.assertEqual(mort_ex["candidate_net_yield_pct"], amort["estimated_economic_net_yield_ex_amort_pct"])

        # Synthetic fixture proof for 150d seasonal dividend peak bias (> 50bp) & mortgage rate hurdle math
        synth_dates = [
            (date(2025, 11, 1) + timedelta(days=k)).isoformat()
            for k in range(400)
            if (date(2025, 11, 1) + timedelta(days=k)).weekday() < 5
        ]
        synth_px = {d: 100.0 for d in synth_dates}
        synth_tr: dict[str, float] = {}
        # Concentrate 4% annual distribution inside the trailing 150 sessions -> 150d annualized yield spikes > 1Y!
        payout_start = len(synth_dates) - 140
        for idx, d in enumerate(synth_dates):
            if idx < payout_start:
                synth_tr[d] = 100.0
            else:
                frac = (idx - payout_start + 1) / float(len(synth_dates) - payout_start)
                synth_tr[d] = 100.0 * (1.0 + 0.04 * frac)
        synth_meta = {
            "932047": {"basis": "source_quote"},
            "932006": {"basis": "source_quote"},
        }
        orig_reit_fn = fixed_income_valuation.reit_index_inputs
        try:
            fixed_income_valuation.reit_index_inputs = lambda *a, **k: (synth_tr, synth_px, synth_meta)
            fi_synth = fixed_income_valuation.evaluate_fixed_income_panoramic(REPO_ROOT, include_backtest=False)
        finally:
            fixed_income_valuation.reit_index_inputs = orig_reit_fn
        creit_s = fi_synth["layer4_cb_reit_repo"]["c_reits"]
        self.assertLess(creit_s["implied_ann_dist_yield_1y_pct"], creit_s["window_150d_biased_yield_pct"])
        self.assertGreater(creit_s["seasonal_150d_bias_bp"], 50.0)
        self.assertEqual(
            creit_s["benchmarks"]["mortgage_hurdle_check"]["candidate_net_yield_pct"],
            creit_s["implied_ann_dist_yield_1y_pct"],
        )

        # Promotion gate & 5-axis regime summary cleanly attached
        self.assertIn("promotion_gate_status", fi)
        self.assertIn("tier", fi["promotion_gate_status"])
        self.assertIn("regime_axes_summary", fi)
        self.assertEqual(fi["regime_axes_summary"]["axis_count"], 5)

        # Layer 4 live 118064 4-part honest decomposition
        cb_live = fi["layer4_cb_reit_repo"]["cb_benchmark"]["live_118064_non_call_sample"]
        if cb_live["model_v2"] is not None and cb_live["cb_market_price"] is not None:
            self.assertGreater(cb_live["model_v2"]["unmodeled_game_t0_premium"], 0.0)

    # -----------------------------------------------------------------------
    # 5. Commodity Valuation: mu=0 5d Drift, Zero 2025 Look-Ahead, 159985 Roll,
    #    Gold/Oil Bubble Penalty Fix & Gold Dual-Track Diagnostics
    # -----------------------------------------------------------------------

    def test_commodity_mu0_5d_drift_zero_lookahead_159985_roll_gold_ratios_and_dual_track(self) -> None:
        res = commodity_valuation.evaluate_commodities_panoramic(REPO_ROOT, include_backtest=True)

        # A. mu=0 enforced across ALL 17 benchmarks & ALL 17 ETFs 5d risk cones
        for bm in res["benchmarks"]:
            c5 = bm["cones"]["5d"]
            if c5 is not None:
                self.assertEqual(c5["factor_adjusted"]["eff_drift_pct"], 0.0, bm["id"])
                self.assertTrue(c5["factor_adjusted"]["zero_5d_drift_enforced"], bm["id"])
                self.assertEqual(c5["factor_adjusted"]["median_pct"], c5["price_only"]["median_pct"], bm["id"])
        for etf in res["etfs"]:
            c5 = etf["cones"]["5d"]
            if c5 is not None:
                self.assertEqual(c5["factor_adjusted"]["eff_drift_pct"], 0.0, etf["code"])
                self.assertTrue(c5["factor_adjusted"]["zero_5d_drift_enforced"], etf["code"])
                self.assertEqual(c5["factor_adjusted"]["median_pct"], c5["price_only"]["median_pct"], etf["code"])

        # B. PIT backtest: mu=0 on 5d & ZERO static 2.72% look-ahead threshold
        bt5 = res["causal_backtest"]["horizon_5d"]
        for t in bt5["targets"]:
            self.assertTrue(t["zero_5d_drift_enforced"], t["id"])
            self.assertFalse(t["uses_static_272_threshold"], t["id"])
            if t["id"] in ("cmd_XAU", "cmd_AU0"):
                self.assertTrue(t["gold_pit_dual_track_applied"], t["id"])

        # Direct zero-2025-lookahead causality proof:
        # In a pure 2025 uptrending gold dataset with DFII10 = 2.75% (which would have been
        # erroneously zeroed out by the leaked late-2026 static `ry_lag > 2.72` rule!),
        # PIT Dual-Track stays strictly causal and non-zero, AND future 2026 shocks never leak into 2025!
        start_2025 = date(2025, 1, 2)
        bars_2025 = []
        ry_2025 = []
        px = 2600.0
        for i in range(260):
            day = (start_2025 + timedelta(days=i)).isoformat()
            px *= 1.0012 if (i % 5 != 0) else 0.9970
            bars_2025.append([day, px * 0.998, px * 1.006, px * 0.994, px, 1000])
            # DFII10 gently eases from 2.85% -> 2.74% (all > 2.72% static threshold!)
            ry_2025.append((day, 2.85 - 0.11 * (i / 259.0)))

        stitched_2025 = {
            "archive": {
                "real_yield_series": ry_2025,
                "cot": {},
                "shfe_curves": {},
                "shfe_warehouses": {},
                "gas_inventory": {},
                "gld_signals": [],
            },
            "stitched_benchmarks": {"cmd_XAU": bars_2025},
        }
        bt_2025 = commodity_valuation.run_commodity_pit_backtest(
            stitched_2025, horizon=5, targets=["cmd_XAU"]
        )
        xau_bt = bt_2025["targets"][0]
        self.assertFalse(xau_bt["uses_static_272_threshold"])
        self.assertTrue(xau_bt["gold_pit_dual_track_applied"])
        # Because late-2026 static 2.72% is removed, PIT Dual-Track holds positive exposure in 2025
        # and earns non-zero cumulative economic return (old leaked `> 2.72` would return 0.0% flat!)
        self.assertIsNotNone(xau_bt["net_economic_pnl"])
        self.assertNotEqual(xau_bt["net_economic_pnl"]["cumulative_return_pct"], 0.0)

        # C. 159985: hardcoded roll=4.20% removed; keep live invariant + verify both unverified & verified on fixtures!
        etf_map = {e["code"]: e for e in res["etfs"]}
        carry_159985 = etf_map["159985"]["annual_carry_drag"]
        if not carry_159985["roll_verified"]:
            self.assertIsNone(carry_159985["roll_yield_pct"])
            self.assertIsNone(carry_159985["futures_roll_yield_ann_pct"])
            self.assertIsNone(carry_159985["net_carry_ann_pct"])
        else:
            self.assertIsNotNone(carry_159985["roll_yield_pct"])

        # Synthetic unverified DCE curve fixture -> roll fields must stay None (never hardcoded 4.20%!)
        state_unverified = deepcopy(commodity_state_engine.build_commodity_causal_state(REPO_ROOT))
        state_unverified["_stitched"]["archive"]["dce_curves"] = {}
        g1_unv = commodity_valuation._evaluate_gold_layer1(state_unverified)
        _, bm_unv = commodity_valuation._evaluate_17_benchmarks(state_unverified, g1_unv)
        etfs_unv = commodity_valuation._evaluate_17_etfs(REPO_ROOT, state_unverified, bm_unv)
        c_unv = next(e for e in etfs_unv if e["code"] == "159985")["annual_carry_drag"]
        self.assertFalse(c_unv["roll_verified"])
        self.assertIsNone(c_unv["roll_yield_pct"])
        self.assertIsNone(c_unv["futures_roll_yield_ann_pct"])
        self.assertIsNone(c_unv["net_carry_ann_pct"])

        # With verified dual-contract DCE curve injected, roll is computed accurately from front/deferred
        state_dce = deepcopy(state_unverified)
        state_dce["_stitched"]["archive"]["dce_curves"] = {
            "latest": {"m": {"front_price": 3100.0, "deferred_price": 3000.0, "months_apart": 4.0}}
        }
        g1_dce = commodity_valuation._evaluate_gold_layer1(state_dce)
        _, bm_dce = commodity_valuation._evaluate_17_benchmarks(state_dce, g1_dce)
        etfs_dce = commodity_valuation._evaluate_17_etfs(REPO_ROOT, state_dce, bm_dce)
        c_dce = next(e for e in etfs_dce if e["code"] == "159985")["annual_carry_drag"]
        expected_roll = round(((3100.0 / 3000.0) ** (12.0 / 4.0) - 1.0) * 100.0, 2)
        self.assertTrue(c_dce["roll_verified"])
        self.assertEqual(c_dce["roll_yield_pct"], expected_roll)
        self.assertEqual(c_dce["futures_roll_yield_ann_pct"], expected_roll)

        # D. sovereign_faith_premium_pct inverted gold/oil ratio bubble penalty (-0.15x) fixed!
        g1 = res["layer1_gold_valuation_and_policy"]
        self.assertFalse(g1["ruler2_commodity_ratios"]["bubble_penalty_applied"])
        self.assertTrue(g1["ruler2_commodity_ratios"]["inverted_gold_oil_penalty_removed"])
        self.assertEqual(g1["ruler2_commodity_ratios"]["faith_penalty_weight"], 0.0)
        self.assertEqual(g1["unbiased_valuation"]["inverted_gold_oil_penalty_pct"], 0.0)

        # Oil crash doubling gold_wti_ratio (42 -> 90) must NEVER penalize gold's base mispricing!
        state_oil_crash = deepcopy(state_unverified)
        base_mis = commodity_valuation._evaluate_gold_layer1(state_oil_crash)["unbiased_valuation"]["usd_gold_base_mispricing_pct"]
        state_oil_crash["_gold_snap"]["cross_ratios"]["gold_wti_ratio"] = 90.0
        crash_mis = commodity_valuation._evaluate_gold_layer1(state_oil_crash)["unbiased_valuation"]["usd_gold_base_mispricing_pct"]
        self.assertEqual(base_mis, crash_mis)

        # E. Gold Dual-Track diagnostic & red-light mutex invariants on live state + explicit locked/unlocked fixtures
        dt = g1["gold_dual_track"]
        self.assertTrue(dt["dual_track_enabled"])
        self.assertEqual(dt["model_version"], "D1-W3-04-2param-dynamic")
        self.assertGreaterEqual(dt["track_a_pct"], 0.0)
        self.assertLessEqual(dt["track_a_pct"], 7.0)
        self.assertGreaterEqual(dt["track_b_pct"], 0.0)
        self.assertLessEqual(dt["track_b_pct"], 8.0)
        self.assertAlmostEqual(dt["total_gold_cap_pct"], dt["track_a_pct"] + dt["track_b_pct"], places=4)
        self.assertEqual(dt["red_light_mutex_active"], g1["execution_policy"]["gold_locked"])
        self.assertEqual(g1["execution_policy"]["new_buy_allowed"], not g1["execution_policy"]["gold_locked"])

        # Synthetic fixture: locked (red light) vs unlocked (green light) execution policy mutex
        for locked_flag in (True, False):
            st_mutex = deepcopy(state_unverified)
            st_mutex["gold_locked"] = locked_flag
            st_mutex["gold_policy"] = {
                **st_mutex["gold_policy"],
                "gold_locked": locked_flag,
                "new_buy_allowed": not locked_flag,
            }
            g1_m = commodity_valuation._evaluate_gold_layer1(st_mutex)
            self.assertEqual(g1_m["execution_policy"]["gold_locked"], locked_flag)
            self.assertEqual(g1_m["execution_policy"]["new_buy_allowed"], not locked_flag)
            self.assertEqual(g1_m["gold_dual_track"]["red_light_mutex_active"], locked_flag)

        # Promotion gate & 5-axis regime summary cleanly attached
        self.assertIn("promotion_gate_status", res)
        self.assertIn("tier", res["promotion_gate_status"])
        self.assertIn("regime_axes_summary", res)
        self.assertEqual(res["regime_axes_summary"]["axis_count"], 5)

    # -----------------------------------------------------------------------
    # 6. Zero Double-HLN, P1-1 Truncation Canary & Rev2 P1 #6 Zero Fake Constants
    # -----------------------------------------------------------------------

    def test_zero_double_hln_truncation_canary_and_zero_banned_fake_constants(self) -> None:
        # A. Local double-HLN wrappers & dead code removed from fixed_income_valuation and commodity_valuation
        for dead_attr in ("_hln_diebold_mariano", "_student_t_two_sided_p", "eval_nss_yield"):
            self.assertFalse(hasattr(fixed_income_valuation, dead_attr), dead_attr)
        for dead_attr in ("_compute_hln_dm", "_student_t_two_sided_p", "_betacf", "_regularized_incomplete_beta"):
            self.assertFalse(hasattr(commodity_valuation, dead_attr), dead_attr)

        # Direct delegation to scoring.diebold_mariano: exact df = N_eff - 1 & N_eff < 12 suppression
        series_map = {
            (date(2025, 1, 1) + timedelta(days=i)).isoformat(): 1.80 + 0.05 * ((i % 9) - 4) * 0.1 + 0.002 * i
            for i in range(220)
        }
        bt_fi = fixed_income_valuation._pit_backtest_rate_or_spread(
            series_map, is_yield_pct=True, horizons=(5, 20), min_train=50
        )
        for h_key, h_val in (("5d", 5), ("20d", 20)):
            dm = bt_fi[h_key]["dm_vs_rw_crps"]
            n_eff = dm["n"] // h_val
            self.assertEqual(dm["non_overlapping_eval_blocks"], n_eff)
            self.assertEqual(dm["df"], max(1, n_eff - 1))
            if n_eff < 12:
                self.assertTrue(dm["significance_suppressed"])
                self.assertEqual(dm["status"], "insufficient_effective_blocks")
                self.assertFalse(dm["significant_at_05"])
            else:
                self.assertFalse(dm["significance_suppressed"])
                self.assertEqual(dm["status"], "ok")

        # Verify commodity_valuation backtest uses scoring.diebold_mariano directly (zero double-HLN)
        # AND passes P1-1 unsorted ry_pts + truncation-canary invariance (no `t == n_bars - horizon - 1` leak!)
        start = date(2025, 1, 2)
        bars_full = []
        ry_asc = []
        px = 100.0
        for i in range(260):
            day = (start + timedelta(days=i)).isoformat()
            px *= 1.001 + 0.004 * (((i * 7) % 11) - 5) / 5.0
            bars_full.append([day, px * 0.997, px * 1.006, px * 0.994, px, 1000])
            ry_asc.append((day, 2.10 + 0.002 * (i % 30)))

        def _make_stitched(bars_slice, ry_slice):
            return {
                "archive": {
                    "real_yield_series": ry_slice,
                    "cot": {},
                    "shfe_curves": {},
                    "shfe_warehouses": {},
                    "gas_inventory": {},
                    "gld_signals": [],
                },
                "stitched_benchmarks": {"cmd_OIL": bars_slice},
            }

        # Unsorted (reversed) real_yield_series must match ascending real_yield_series identically
        bt_asc = commodity_valuation.run_commodity_pit_backtest(
            _make_stitched(bars_full, ry_asc), horizon=20, targets=["cmd_OIL"]
        )["targets"][0]
        bt_rev = commodity_valuation.run_commodity_pit_backtest(
            _make_stitched(bars_full, list(reversed(ry_asc))), horizon=20, targets=["cmd_OIL"]
        )["targets"][0]
        self.assertEqual(bt_asc, bt_rev)
        # Check exact scoring.diebold_mariano schema & N_eff < 12 suppression propagation
        dm_c = bt_asc["diebold_mariano"]
        self.assertEqual(dm_c["df"], max(1, dm_c["n"] // 20 - 1))
        self.assertEqual(dm_c["significance_suppressed"], (dm_c["n"] // 20) < 12)
        if dm_c["significance_suppressed"]:
            self.assertIsNone(bt_asc["dm_t_stat_hln"])
            self.assertIsNone(bt_asc["dm_p_value_hln"])
        else:
            self.assertEqual(bt_asc["dm_t_stat_hln"], dm_c["dm_t_stat"])
            self.assertEqual(bt_asc["dm_p_value_hln"], dm_c["p_value"])

        # Direct scoring.diebold_mariano identity check: calling scoring.diebold_mariano ONCE has exact hln_factor
        loss_m = [1.0 + 0.03 * ((i % 7) - 3) for i in range(100)]
        loss_b = [1.2 + 0.03 * ((i % 7) - 3) for i in range(100)]
        dm_ref = scoring.diebold_mariano(loss_m, loss_b, horizon=5)
        self.assertEqual(dm_ref["df"], (100 // 5) - 1)
        self.assertFalse(dm_ref["significance_suppressed"])

        # P1-1 Truncation canary: running backtest on truncated length (ending at non-multiple-of-5 t)
        # must produce identical cumulative observations up to truncation point (no `t == n_bars - h - 1` refit!).
        # Verify by capturing exact CRPS list via scoring.crps_from_quantiles spy on full vs truncated runs!
        captured_full: list[float] = []
        captured_trunc: list[float] = []
        orig_crps = scoring.crps_from_quantiles
        try:
            scoring.crps_from_quantiles = lambda y, qm: (captured_full.append(orig_crps(y, qm)), captured_full[-1])[1]
            commodity_valuation.run_commodity_pit_backtest(
                _make_stitched(bars_full, ry_asc), horizon=20, targets=["cmd_OIL"]
            )
            # Pick truncation length 203 -> last loop t = 203 - 20 - 1 = 182; (182 - 65) % 5 = 2 != 0!
            scoring.crps_from_quantiles = lambda y, qm: (captured_trunc.append(orig_crps(y, qm)), captured_trunc[-1])[1]
            commodity_valuation.run_commodity_pit_backtest(
                _make_stitched(bars_full[:203], ry_asc[:203]), horizon=20, targets=["cmd_OIL"]
            )
        finally:
            scoring.crps_from_quantiles = orig_crps
        self.assertGreater(len(captured_trunc), 20)
        self.assertEqual(captured_full[: len(captured_trunc)], captured_trunc)

        # B. Rev2 P1 #6: Zero banned hardcoded fake structural constants in commodity_state_engine
        state = commodity_state_engine.build_commodity_causal_state(REPO_ROOT)
        active_ids = {n["node_id"] for n in state["active_nodes"]}
        for banned_node in ("CU_MINE_SUPPLY_TCRC", "CU_GRID_AI_POWER_DEMAND", "CN_HOG_FEED_DEMAND_CRUSH"):
            self.assertEqual(state["node_raw_intensities"].get(banned_node, 0.0), 0.0, banned_node)
            self.assertNotIn(banned_node, active_ids, banned_node)

    # -----------------------------------------------------------------------
    # 7. PR-3B Institutional Non-Equity Pricing Upgrades
    # -----------------------------------------------------------------------

    def test_pr3b_afns_convexity_cn_3factor_acm_cross_holder_tax_and_dts_log_ou(self) -> None:
        # 1. AFNS Convexity adjustment: strictly negative, monotonically deeper with maturity
        adjs = [non_equity_v2.afns_convexity_adjustment(t) for t in (0.5, 2.0, 5.0, 10.0, 30.0)]
        for a in adjs:
            self.assertLess(a["yield_adj_bp"], 0.0)
        for prev, nxt in zip(adjs, adjs[1:]):
            self.assertGreater(prev["yield_adj_bp"], nxt["yield_adj_bp"])
        zero_vol = non_equity_v2.afns_convexity_adjustment(10.0, sigma_level=0.0, sigma_slope=0.0, sigma_curvature=0.0)
        self.assertEqual(zero_vol["yield_adj_bp"], 0.0)
        # Small-tau Taylor limit stability
        tiny = non_equity_v2.afns_convexity_adjustment(0.0005, sigma_level=0.01, sigma_slope=0.0, sigma_curvature=0.0)
        self.assertAlmostEqual(tiny["yield_adj_decimal"], -(0.01 ** 2) * (0.0005 ** 2) / 6.0, places=14)
        # eval_dns_yield integration
        dns = non_equity_v2.fit_dns_curve([1.0, 2.0, 5.0, 10.0, 30.0], [1.2, 1.3, 1.45, 1.65, 2.10])
        y_plain = non_equity_v2.eval_dns_yield(dns, 30.0)
        y_afns = non_equity_v2.eval_dns_yield(dns, 30.0, include_afns_convexity=True)
        adj30 = non_equity_v2.afns_convexity_adjustment(30.0, lam=dns["lambda"])
        self.assertAlmostEqual(y_afns - y_plain, adj30["yield_adj_decimal"] * 100.0, places=10)

        # 2. Exact 3x3 cubic spectral radius (non-normal upper-triangular & complex conjugate roots)
        upper_m = [[0.97, 0.80, 0.50], [0.0, 0.94, 0.80], [0.0, 0.0, 0.88]]
        self.assertAlmostEqual(non_equity_v2._mat3_spectral_radius_bound(upper_m), 0.97, places=10)
        # Complex conjugate pair: eigenvalues 0.5 and 0.8 * exp(+-i*pi/3) -> spectral radius == 0.8
        rot_m = [
            [0.5, 0.0, 0.0],
            [0.0, 0.4, -0.4 * math.sqrt(3.0)],
            [0.0, 0.4 * math.sqrt(3.0), 0.4],
        ]
        self.assertAlmostEqual(non_equity_v2._mat3_spectral_radius_bound(rot_m), 0.8, places=10)

        # 2b. Pure-stdlib 3-factor China ACM Term Premium decomposition
        rng = random.Random(301)
        tenors = (0.5, 1.0, 2.0, 5.0, 10.0, 30.0)
        hist = {t: [] for t in tenors}
        lvl, slp, crv = 2.0, -0.7, -0.2
        for _ in range(90):
            lvl = 2.0 + 0.92 * (lvl - 2.0) + rng.gauss(0.0, 0.03)
            slp = -0.7 + 0.88 * (slp + 0.7) + rng.gauss(0.0, 0.03)
            crv = -0.2 + 0.85 * (crv + 0.2) + rng.gauss(0.0, 0.04)
            for t in tenors:
                l1, l2, l3 = non_equity_v2._dns_loadings(t, 0.35)
                hist[t].append(lvl * l1 + slp * l2 + crv * l3 + rng.gauss(0.0, 0.005))
        for bad_persist in (0.0, -0.5, 1.0, 1.05, float("nan")):
            with self.assertRaises(ValueError):
                non_equity_v2.cn_3factor_acm_term_premium(hist, max_var_persistence=bad_persist)
        for bad_steps in (0, -10):
            with self.assertRaises(ValueError):
                non_equity_v2.cn_3factor_acm_term_premium(hist, steps_per_year=bad_steps)
        acm = non_equity_v2.cn_3factor_acm_term_premium(hist)
        self.assertEqual(acm["model"], "CN_3FACTOR_ACM_VAR1")
        self.assertLess(acm["var1_spectral_radius"], 0.996)
        self.assertAlmostEqual(
            acm["observed_10y_pct"],
            acm["expected_path_10y_pct"] + acm["term_premium_10y_pct"],
            places=5,
        )
        # Upward-sloping curve yields positive 10Y term premium
        self.assertGreater(acm["term_premium_10y_bp"], 0.0)
        for tk, row in acm["by_tenor"].items():
            self.assertAlmostEqual(
                row["observed_yield_pct"],
                row["expected_short_rate_pct"] + row["term_premium_pct"],
                places=5,
                msg=tk,
            )

        # 3. Cross-Holder After-Tax Equivalent Yield Table (tax_rules SSOT)
        tbl = non_equity_v2.cross_holder_after_tax_yield_table(
            cgb_yield_pct=1.65,
            credit_yield_pct=2.25,
            as_of_date="2026-12-15",
            avg_maturity_years=9.0,
        )
        bh = tbl["by_holder"]
        self.assertAlmostEqual(bh["individual_direct_cgb"]["after_tax_yield_pct"], 1.65, places=4)
        self.assertLess(bh["rate_bond_etf"]["after_tax_yield_pct"], bh["individual_direct_cgb"]["after_tax_yield_pct"])
        self.assertGreater(bh["bank_proprietary_cgb"]["tax_drag_bp"], bh["rate_bond_etf"]["tax_drag_bp"])
        self.assertLess(bh["bank_proprietary_credit"]["after_tax_yield_pct"], bh["credit_bond_etf"]["after_tax_yield_pct"])
        self.assertGreater(tbl["bank_prop_breakeven_credit_spread_bp"], 0.0)
        # Missing credit spread omits credit rows cleanly instead of fabricating a spread
        tbl_no_crd = non_equity_v2.cross_holder_after_tax_yield_table(
            cgb_yield_pct=1.40,
            credit_yield_pct=None,
            as_of_date="2026-12-15",
            avg_maturity_years=5.0,
        )
        self.assertIsNone(tbl_no_crd["credit_yield_pct"])
        self.assertIsNone(tbl_no_crd["gross_credit_spread_bp"])
        self.assertNotIn("credit_bond_etf", tbl_no_crd["by_holder"])
        self.assertIn("individual_direct_cgb", tbl_no_crd["by_holder"])

        # 4. Credit Spread DTS & Positive Right-Skewed Log-OU
        rng_s = random.Random(88)
        sp_hist = [48.0]
        for _ in range(120):
            x = math.log(sp_hist[-1])
            x_next = math.log(48.0) + 0.85 * (x - math.log(48.0)) + rng_s.gauss(0.0, 0.06)
            sp_hist.append(math.exp(x_next))
        dts_res = non_equity_v2.credit_spread_dts_log_ou(sp_hist[-1], 4.5, sp_hist, horizon_days=20)
        self.assertAlmostEqual(dts_res["dts"], 4.5 * sp_hist[-1], places=2)
        self.assertEqual(dts_res["log_ou_status"], "ok")
        self.assertGreater(dts_res["forecast_p10_bp"], 0.0)
        self.assertGreater(dts_res["expected_spread_median_bp"], 0.0)
        # Strict right-skewness: E[exp(X)] > median(exp(X)) and skewness > 0
        self.assertGreater(dts_res["expected_spread_mean_bp"], dts_res["expected_spread_median_bp"])
        self.assertGreater(dts_res["conditional_skewness"], 0.0)
        # Missing history degrades gracefully to DTS-only without fabrication
        dts_only = non_equity_v2.credit_spread_dts_log_ou(55.0, 3.0, None)
        self.assertEqual(dts_only["dts"], 165.0)
        self.assertEqual(dts_only["log_ou_status"], "dts_only_insufficient_history")
        self.assertIsNone(dts_only["expected_spread_mean_bp"])

    def test_pr3b_cb_das_sundaram_hazard_bgk_parisian_greeks_and_creit_upgrades(self) -> None:
        # 1. Das-Sundaram stock-dependent default hazard monotonicity: higher alpha -> lower CB price on stock+credit drawdown
        ds0 = non_equity_v2.cb_binomial_price_v2(
            stock_price=8.5, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=5.0, stock_vol_pct=38.0, reset_prob=0.0, hazard_alpha=0.0,
        )
        ds1 = non_equity_v2.cb_binomial_price_v2(
            stock_price=8.5, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=5.0, stock_vol_pct=38.0, reset_prob=0.0, hazard_alpha=0.75,
        )
        ds2 = non_equity_v2.cb_binomial_price_v2(
            stock_price=8.5, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=5.0, stock_vol_pct=38.0, reset_prob=0.0, hazard_alpha=1.50,
        )
        self.assertEqual(ds1["pricing_engine"], "Das_Sundaram_stock_hazard")
        self.assertGreater(ds0["model_fair_lower_bound"], ds1["model_fair_lower_bound"])
        self.assertGreater(ds1["model_fair_lower_bound"], ds2["model_fair_lower_bound"])

        # 2. BGK discrete-monitoring Parisian 15/30 soft-call barrier shift monotonicity
        no_bgk = non_equity_v2.cb_binomial_price_v2(
            stock_price=12.8, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=2.2, stock_vol_pct=40.0, reset_prob=0.0, bgk_soft_call_shift=False,
        )
        bgk_1 = non_equity_v2.cb_binomial_price_v2(
            stock_price=12.8, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=2.2, stock_vol_pct=40.0, reset_prob=0.0,
            bgk_soft_call_shift=True, soft_call_trigger_days=1, soft_call_window_days=30,
        )
        bgk_15 = non_equity_v2.cb_binomial_price_v2(
            stock_price=12.8, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=2.2, stock_vol_pct=40.0, reset_prob=0.0,
            bgk_soft_call_shift=True, soft_call_trigger_days=15, soft_call_window_days=30,
        )
        self.assertEqual(no_bgk["bgk_barrier_shift_mult"], 1.0)
        self.assertGreater(bgk_1["bgk_barrier_shift_mult"], 1.0)
        self.assertGreater(bgk_15["bgk_barrier_shift_mult"], bgk_1["bgk_barrier_shift_mult"])
        self.assertGreaterEqual(bgk_1["model_fair_lower_bound"], no_bgk["model_fair_lower_bound"])
        self.assertGreater(bgk_15["model_fair_lower_bound"], no_bgk["model_fair_lower_bound"])
        self.assertLessEqual(bgk_15["model_fair_lower_bound"], bgk_15["model_fair_upper_bound"])

        # 3. Numerical Greeks (delta, gamma, vega, cs01) & bond_floor_cushion_pct
        atm_cb = non_equity_v2.cb_binomial_price_v2(
            stock_price=10.0, conv_price=10.0, years_to_maturity=3.5, coupon_rate_pct=1.2,
            credit_spread_pct=2.2, stock_vol_pct=35.0, reset_prob=0.0, no_call_until_years=3.5,
        )
        self.assertGreater(atm_cb["delta"], 0.0)
        self.assertGreater(atm_cb["gamma"], 0.0)
        self.assertGreater(atm_cb["vega"], 0.0)
        self.assertLess(atm_cb["cs01"], 0.0)
        expected_cushion = round(((atm_cb["model_fair_lower_bound"] / atm_cb["pure_bond_floor"]) - 1.0) * 100.0, 2)
        self.assertAlmostEqual(atm_cb["bond_floor_cushion_pct"], expected_cushion, delta=0.05)

        # 4. C-REIT RLUT finite-land-tenure decay monotonicity
        rlut_vals = [non_equity_v2.creit_rlut_decay_pct(t, 4.5)["rlut_decay_pct"] for t in (15.0, 25.0, 40.0, 60.0)]
        for hi, lo in zip(rlut_vals, rlut_vals[1:]):
            self.assertGreater(hi, lo)
        self.assertGreater(rlut_vals[-1], 0.0)
        rlut_zero_r = non_equity_v2.creit_rlut_decay_pct(25.0, 0.0, gross_dist_yield_pct=6.5)
        self.assertAlmostEqual(rlut_zero_r["rlut_decay_pct"], 4.0, places=4)
        self.assertAlmostEqual(rlut_zero_r["net_yield_ex_rlut_pct"], 2.5, places=4)
        # P1-2: Continuity at r -> 0+ (pv_finite -> 0.0, NOT 1.0!) and overflow guard at large T*ln(1+r)
        self.assertEqual(rlut_zero_r["finite_tenure_pv_factor"], 0.0)
        rlut_tiny_r = non_equity_v2.creit_rlut_decay_pct(25.0, 2e-7)
        self.assertLess(rlut_tiny_r["finite_tenure_pv_factor"], 1e-4)
        rlut_huge = non_equity_v2.creit_rlut_decay_pct(5000.0, 50.0)
        self.assertEqual(rlut_huge["rlut_decay_pct"], 0.0)
        self.assertEqual(rlut_huge["finite_tenure_pv_factor"], 1.0)

        # 5. Concession C-REIT Macaulay-duration-matched CGB + return-of-principal + 20d turnover haircut
        cgb_curve = non_equity_v2.pchip_yield_curve([1.0, 3.0, 5.0, 7.0, 10.0, 30.0], [1.15, 1.25, 1.38, 1.50, 1.70, 2.15])
        con_liq = non_equity_v2.reit_franchise_irr(
            market_price=10.0, annual_distribution=1.15, remaining_years=14,
            cgb_curve=cgb_curve, turnover_20d_pct=0.60,
        )
        con_thin = non_equity_v2.reit_franchise_irr(
            market_price=10.0, annual_distribution=1.15, remaining_years=14,
            cgb_curve=cgb_curve, turnover_20d_pct=0.10,
        )
        self.assertAlmostEqual(
            con_liq["surface_distribution_yield_pct"],
            con_liq["income_yield_pct"] + con_liq["return_of_principal_pct"],
            places=3,
        )
        self.assertLess(con_liq["macaulay_duration_years"], 14.0)
        self.assertGreater(con_liq["macaulay_duration_years"], 4.0)
        # Duration-matched CGB yield (< 10Y CGB 1.70% since Macaulay duration ~ 6.6Y!)
        self.assertLess(con_liq["matched_cgb_yield_pct"], 1.70)
        self.assertEqual(con_liq["liquidity_haircut_bp"], 0.0)
        self.assertGreater(con_thin["liquidity_haircut_bp"], 0.0)
        self.assertLess(con_thin["liquidity_adjusted_spread_bp"], con_liq["liquidity_adjusted_spread_bp"])

    def test_pr3b_commodity_helpers_cb_floor_crack321_cot_soymeal_and_vat_wedge(self) -> None:
        # 1. 公告2025年第11号 7pp non-investment gold VAT wedge metadata
        self.assertEqual(commodity_valuation.NON_INVESTMENT_GOLD_VAT_WEDGE_PP, 7.0)
        vat_meta = commodity_valuation.non_investment_gold_vat_wedge_metadata()
        self.assertEqual(vat_meta["non_investment_vat_wedge_pp"], 7.0)
        self.assertIn("2025年第11号", vat_meta["notice"])

        # 2. PIT-lagged central-bank structural gold purchase floor (strict lag => zero look-ahead!)
        pts = [
            ["2025-11-30", 7280.0],
            ["2025-12-31", 7300.0],
            ["2026-01-31", 7330.0],
            ["2026-02-28", 7360.0],
            ["2026-03-31", 7400.0],
            ["2026-04-30", 7450.0],
            ["2026-05-31", 7520.0],
            ["2026-06-30", 9999.0],  # Future observation released 2026-07-10 -> MUST NOT leak at 2026-07-05!
        ]
        pit_res = commodity_valuation.central_bank_structural_gold_floor_pct(pts, "2026-07-05", lag_days=10)
        self.assertEqual(pit_res["data_status"], "pit_verified")
        self.assertEqual(pit_res["latest_known_obs_date"], "2026-05-31")
        self.assertEqual(pit_res["consecutive_buy_months"], 6)
        self.assertGreater(pit_res["structural_floor_pct"], 0.0)
        self.assertLessEqual(pit_res["structural_floor_pct"], 7.0)
        # Span is 6 months (< 10 months) -> yoy_reserve_growth_pct must be None, period_reserve_growth_pct populated
        self.assertIsNone(pit_res["yoy_reserve_growth_pct"])
        self.assertIsNotNone(pit_res["period_reserve_growth_pct"])
        # Deduplication keeps latest value per obs_date and >= 10m span populates yoy_reserve_growth_pct
        pts_12m = [
            ["2025-05-31", 7000.0],
            ["2025-05-31", 7100.0],  # duplicate date -> latest (7100.0) wins
            ["2025-11-30", 7280.0],
            ["2026-04-30", 7450.0],
            ["2026-05-31", 7520.0],
        ]
        pit_yoy = commodity_valuation.central_bank_structural_gold_floor_pct(pts_12m, "2026-07-05", lag_days=10)
        self.assertEqual(pit_yoy["observations_known"], 4)
        self.assertAlmostEqual(pit_yoy["yoy_reserve_growth_pct"], ((7520.0 / 7100.0) - 1.0) * 100.0, places=3)
        # Missing PIT data -> 0.0 floor, zero fabrication
        empty_res = commodity_valuation.central_bank_structural_gold_floor_pct(pts, "2025-12-01", lag_days=10)
        self.assertEqual(empty_res["data_status"], "missing_pit_data")
        self.assertEqual(empty_res["structural_floor_pct"], 0.0)

        # 3. 3-2-1 Crack spread + 5-year seasonal Z-score
        crack = commodity_valuation.crack_spread_321_seasonal_z(
            wti_bbl=70.0, rbob_gal=2.20, ho_gal=2.40, history_321_same_week=[18.0, 20.0, 22.0, 24.0, 26.0]
        )
        expected_crack = (2.0 * 42.0 * 2.20 + 42.0 * 2.40 - 3.0 * 70.0) / 3.0
        self.assertAlmostEqual(crack["crack_321_usd_bbl"], expected_crack, places=4)
        self.assertAlmostEqual(crack["seasonal_5y_mean_usd_bbl"], 22.0, places=4)
        self.assertIsNotNone(crack["seasonal_z"])
        self.assertGreater(crack["seasonal_z"], 0.5)
        crack_no_hist = commodity_valuation.crack_spread_321_seasonal_z(70.0, 2.20, 2.40)
        self.assertIsNone(crack_no_hist["seasonal_z"])

        # 4. Smooth piecewise-linear COT crowding (continuity + monotonicity, zero cliffs!)
        cot_hist = [float(i) for i in range(101)]
        scores = [
            commodity_valuation.piecewise_linear_cot_crowding(v, cot_hist)["crowding_score"]
            for v in (0.0, 14.5, 15.0, 15.5, 50.0, 84.5, 85.0, 85.5, 100.0)
        ]
        for a, b in zip(scores, scores[1:]):
            self.assertGreaterEqual(a, b)
        self.assertAlmostEqual(scores[4], 0.0, places=5)
        # Continuity across the 15% and 85% knots (no step jump!)
        self.assertLess(abs(scores[1] - scores[3]), 0.08)
        self.assertLess(abs(scores[5] - scores[7]), 0.08)

        # 5. Dual-contract soybean meal roll yield
        back = commodity_valuation.dual_contract_soymeal_roll_pct(3100.0, 3000.0, 4.0)
        self.assertTrue(back["roll_verified"])
        self.assertEqual(back["curve_structure"], "backwardation")
        self.assertAlmostEqual(back["roll_yield_ann_pct"], ((3100.0 / 3000.0) ** 3.0 - 1.0) * 100.0, places=2)
        unv = commodity_valuation.dual_contract_soymeal_roll_pct(None, 3000.0, 4.0)
        self.assertFalse(unv["roll_verified"])
        self.assertIsNone(unv["roll_yield_ann_pct"])
        # Tiny months_apart (< 0.1) guarded against exponent overflow
        tiny_ma = commodity_valuation.dual_contract_soymeal_roll_pct(3100.0, 3000.0, 0.001)
        self.assertFalse(tiny_ma["roll_verified"])
        self.assertIsNone(tiny_ma["roll_yield_ann_pct"])


if __name__ == "__main__":
    unittest.main()

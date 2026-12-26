"""Comprehensive unit & integration tests for Valuation Kernel Upgrade (W1-A).

Covers:
  1. `scripts/valuation/engine.py`:
     - PBOC 银发〔2026〕42号 crypto hard block (`COIN`, `MSTR`) & delisted block (`00011`, `00011.HK`)
     - Robust MAD winsorization (`median ± 3.5 * 1.4826 * MAD`) for `n >= 4` peer groups
     - Missing-pillar gentle shrinkage (`weighted_sum / (avail + 0.25 * (1 - avail))`)
     - Dynamic bank cost of equity (`max(rf_10y, 2.2%) + ERP_bank_prior`)
     - Optional non-breaking forensic screen mounting & severe-alert guardrails
  2. `scripts/valuation/intrinsic_stdlib.py`:
     - Reverse DCF 64-step bisection accuracy & ±100bp WACC sensitivity
     - Clean Surplus RIM & mandatory 50bp circuit breaker (`ke - terminal_g < 0.005`)
     - Greenwald EPV, Moat Ratio & PVGO bubble share
     - 3x3 & 5x5 DCF sensitivity matrices centered on own WACC
     - Fixed-seed Monte Carlo DCF with mandatory 50bp resampling guard
     - Paradigm-aware `evaluate_intrinsic_diagnostics` router & zero-fabrication fallback
  3. `scripts/valuation/forensic_stdlib.py`:
     - Altman Z''-EM (+3.25 intercept; financial firms -> `not_applicable`)
     - Piotroski F-Score (9 signals + missing-field mask; never penalizes missing as 0)
     - Beneish M-Score (8-variable -1.78 & 5-variable -2.22 fallback)
     - Unified `evaluate_forensic_screen`
  4. `scripts/valuation/semantic_diff.py`:
     - Single-factor OFAT repricing attribution (`price_driver`, `rate_driver`, `fundamental_driver`,
       `event_regime_driver`, explicit `residual`), `<3%` `materially_unchanged` rule, and batch Top Movers.
"""

from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from valuation import (  # noqa: E402
    engine as val_engine,
    forensic_stdlib,
    intrinsic_stdlib,
    semantic_diff,
)


class TestValuationEngineUpgrades(unittest.TestCase):
    """Verify all 4 engine.py upgrades + forensic mounting."""

    def test_crypto_and_delisted_hard_blocks_override_cheap_multiples(self) -> None:
        # COIN with low PE relative to high-PE US peers MUST be hard-blocked, NEVER cheap_screen!
        coin = {"market": "us-stock", "code": "COIN", "name": "Coinbase", "sector": "金融", "pe_ttm": 10.0}
        mstr = {"market": "us-stock", "code": "MSTR", "name": "Strategy", "sector": "信息技术", "pe_ttm": 12.0}
        peers = [
            coin,
            mstr,
            {"market": "us-stock", "code": "P1", "sector": "消费", "pe_ttm": 30.0},
            {"market": "us-stock", "code": "P2", "sector": "消费", "pe_ttm": 35.0},
            {"market": "us-stock", "code": "P3", "sector": "消费", "pe_ttm": 40.0},
        ]
        for rec in (coin, mstr):
            res = val_engine.evaluate_stock_valuation(rec, peers)
            self.assertTrue(res["guardrails"]["hard_block"])
            self.assertTrue(res["guardrails"]["crypto_compliance_blocked"])
            self.assertEqual(res["guardrails"]["severity"], "blocked")
            self.assertIn("pboc_2026_42_crypto_compliance_block", res["guardrails"]["triggered"])
            self.assertEqual(res["action_signal"], "compliance_blocked_crypto")
            self.assertNotIn(res["action_signal"], ("valuation_only_cheap_screen", "attractive_within_peer_group"))

        # Delisted 00011 / 00011.HK / 11.HK variants all trigger delisted hard_block
        for mkt, code in (("hk-stock", "00011.HK"), ("hk-stock", "00011"), ("hk-stock", "11.HK"), ("a-share", "00011")):
            delisted = {"market": mkt, "code": code, "pe_ttm": 8.0, "roe_pct": 15.0}
            res = val_engine.evaluate_stock_valuation(delisted, [delisted])
            self.assertTrue(res["guardrails"]["hard_block"], f"{mkt}:{code} must hard_block")
            self.assertTrue(res["guardrails"]["delisted_blocked"], f"{mkt}:{code} must set delisted_blocked")
            self.assertEqual(res["guardrails"]["severity"], "blocked")
            self.assertIn("delisted_security_block", res["guardrails"]["triggered"])
            self.assertEqual(res["action_signal"], "delisted_blocked")

    def test_mad_winsorization_protects_peer_group_from_single_outlier(self) -> None:
        # Normal peers with earnings yields ~4%..6% plus one extreme distorted outlier (PE=0.8 -> EY=125%)
        clean_peers = [4.0, 4.5, 5.0, 5.2, 5.5, 6.0]
        contaminated = clean_peers + [125.0]

        z_clean, _, _ = val_engine._empirical_bayes_z_score(
            6.0, clean_peers, signal_basis="core_earnings_yield", higher_is_better=True
        )
        z_contam, _, _ = val_engine._empirical_bayes_z_score(
            6.0, contaminated, signal_basis="core_earnings_yield", higher_is_better=True
        )
        assert z_clean is not None and z_contam is not None
        # Without MAD winsorization, contaminated mean jumps to ~22% and z_contam plunges below -0.4!
        # With MAD winsorization, z_contam stays cleanly positive and close to z_clean.
        self.assertGreater(z_contam, 0.0)
        self.assertLess(abs(z_clean - z_contam), 0.35)

        # Edge cases: n < 4 skips MAD winsorization; MAD == 0 (identical median cluster) does not divide by zero
        self.assertEqual(val_engine._mad_winsorize_peers([1.0, 2.0, 100.0]), [1.0, 2.0, 100.0])
        self.assertEqual(val_engine._mad_winsorize_peers([5.0, 5.0, 5.0, 5.0, 20.0]), [5.0, 5.0, 5.0, 5.0, 20.0])

        # NaN / Inf value protection
        z_nan, _, basis_nan = val_engine._empirical_bayes_z_score(float("nan"), clean_peers)
        self.assertIsNone(z_nan)
        self.assertEqual(basis_nan, "invalid_value")

    def test_missing_pillar_shrinkage_prevents_single_pillar_ceiling_hit(self) -> None:
        # Single valuation pillar (avail_weight = 0.40) with extreme val_z = +3.0
        # Formula: 0.40 * 3.0 / (0.40 + 0.25 * (1.0 - 0.40)) = 1.20 / 0.55 = 2.1818
        shrunk = val_engine.compute_shrunk_composite_z(0.40 * 3.0, 0.40)
        self.assertAlmostEqual(shrunk, round(1.20 / 0.55, 4), places=4)
        self.assertLess(shrunk, 2.25)

        # Full 3 pillars (avail_weight = 1.0): zero shrinkage distortion
        self.assertAlmostEqual(val_engine.compute_shrunk_composite_z(2.5, 1.0), 2.5, places=4)
        # Insufficient weight (< 0.40): None
        self.assertIsNone(val_engine.compute_shrunk_composite_z(0.20 * 2.0, 0.20))

        # Integration in evaluate_stock_valuation
        outlier_1p = {"market": "hk-stock", "code": "01024.HK", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 2.0}
        peers = [
            outlier_1p,
            {"market": "hk-stock", "code": "P1", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 18.0},
            {"market": "hk-stock", "code": "P2", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 20.0},
            {"market": "hk-stock", "code": "P3", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 22.0},
            {"market": "hk-stock", "code": "P4", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 25.0},
        ]
        res_default = val_engine.evaluate_stock_valuation(outlier_1p, peers)
        res_shrunk = val_engine.evaluate_stock_valuation(outlier_1p, peers, shrink_missing_pillars=True)

        self.assertEqual(res_default["available_weight"], 0.4)
        self.assertEqual(res_default["valuation_z"], 3.0)
        self.assertEqual(res_default["composite_z"], 3.0)
        self.assertAlmostEqual(res_default["composite_z_shrunk"], 2.1818, places=4)
        self.assertAlmostEqual(res_shrunk["composite_z"], 2.1818, places=4)
        self.assertEqual(res_shrunk["paradigm_diagnostics"]["effective_weight_denominator"], 0.55)

    def test_bank_dynamic_cost_of_equity_floor_and_fallback(self) -> None:
        # Low rf_10y (1.6%) floors at 2.2% -> 2.2 + 5.5 = 7.7%
        ke_cn, basis_cn = val_engine._resolve_bank_cost_of_equity("a-share", 1.6)
        self.assertAlmostEqual(ke_cn, 7.7, places=4)
        self.assertEqual(basis_cn, "dynamic_rf_floor_plus_erp")

        # High rf_10y (4.5%) -> 4.5 + 5.5 = 10.0%
        ke_us, basis_us = val_engine._resolve_bank_cost_of_equity("us-stock", 4.5)
        self.assertAlmostEqual(ke_us, 10.0, places=4)
        self.assertEqual(basis_us, "dynamic_rf_floor_plus_erp")

        # Missing rf_10y falls back to DEFAULT_WACC_BY_MARKET
        ke_fb, basis_fb = val_engine._resolve_bank_cost_of_equity("hk-stock", None)
        self.assertEqual(ke_fb, 8.5)
        self.assertEqual(basis_fb, "default_market_wacc")

        # Higher rf_10y raises Ke and lowers justified P/TBV -> lowers raw valuation signal
        bank = {"market": "us-stock", "code": "JPM", "valuation_paradigm": "banks_pb_rotce", "p_tbv": 2.0, "rotce_pct": 18.0}
        sig_low_rf, b1 = val_engine._stock_valuation_raw_signal(bank, "banks_pb_rotce", 2.0)
        sig_hi_rf, b2 = val_engine._stock_valuation_raw_signal(bank, "banks_pb_rotce", 5.0)
        self.assertEqual(b1, "p_tbv_vs_rotce_ke")
        self.assertEqual(b2, "p_tbv_vs_rotce_ke")
        assert sig_low_rf is not None and sig_hi_rf is not None
        self.assertGreater(sig_low_rf, sig_hi_rf)

        res_bank = val_engine.evaluate_stock_valuation(bank, [bank], sovereign_10y_pct=4.5)
        self.assertAlmostEqual(res_bank["paradigm_diagnostics"]["bank_ke_pct"], 10.0, places=4)
        self.assertEqual(res_bank["paradigm_diagnostics"]["bank_ke_basis"], "dynamic_rf_floor_plus_erp")

    def test_optional_forensic_mounting_triggers_caution_guardrail(self) -> None:
        # Stock with Beneish manipulation alert mounted via forensic_inputs
        rec = {
            "market": "us-stock",
            "code": "SUSP",
            "valuation_paradigm": "core_consumer_pharma",
            "pe_ttm": 10.0,
            "roe_pct": 18.0,
            "forensic_inputs": {
                "beneish_ratios": {
                    "dsri": 1.65,
                    "gmi": 1.25,
                    "aqi": 1.40,
                    "sgi": 1.50,
                    "depi": 1.20,
                    "sgai": 0.90,
                    "lvgi": 1.10,
                    "tata": 0.12,
                }
            },
        }
        res = val_engine.evaluate_stock_valuation(rec, [rec], include_forensic=True)
        self.assertIn("forensic_screen", res)
        self.assertTrue(res["forensic_screen"]["has_severe_alert"])
        self.assertIn("beneish_m_score_manipulation_alert", res["guardrails"]["triggered"])
        self.assertEqual(res["guardrails"]["severity"], "caution")
        self.assertEqual(res["action_signal"], "accounting_guardrail_caution")


class TestIntrinsicStdlib(unittest.TestCase):
    """Verify Reverse DCF, Clean Surplus RIM, Greenwald EPV, Sensitivity Matrix, Monte Carlo & Router."""

    def test_reverse_dcf_64_step_bisection_precision_and_wacc_sensitivity(self) -> None:
        fcf0 = 5.0
        true_g = 0.125
        wacc = 0.09
        tg = 0.025
        years = 10
        fair_price = intrinsic_stdlib._dcf_present_value(fcf0, true_g, wacc, tg, years)

        res = intrinsic_stdlib.compute_reverse_dcf(fair_price, fcf0, wacc, terminal_growth=tg, years=years)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["iterations"], 64)
        self.assertAlmostEqual(res["implied_growth"], true_g, places=6)
        self.assertAlmostEqual(res["implied_growth_pct"], 12.5, places=4)
        self.assertLess(res["pricing_error_pct"], 1e-6)

        # Higher WACC (+100bp) requires higher implied growth to justify the same stock price
        g_lo = res["wacc_minus_100bp_implied_growth_pct"]
        g_hi = res["wacc_plus_100bp_implied_growth_pct"]
        assert g_lo is not None and g_hi is not None
        self.assertLess(g_lo, res["implied_growth_pct"])
        self.assertGreater(g_hi, res["implied_growth_pct"])

        # Boundary & NaN protections
        self.assertEqual(intrinsic_stdlib.compute_reverse_dcf(float("nan"), 5.0, 0.09)["status"], "insufficient_inputs")
        self.assertEqual(intrinsic_stdlib.compute_reverse_dcf(100.0, -2.0, 0.09)["status"], "invalid_inputs")
        self.assertEqual(intrinsic_stdlib.compute_reverse_dcf(100.0, 5.0, 0.028, terminal_growth=0.025)["status"], "invalid_inputs")

    def test_clean_surplus_rim_accuracy_and_50bp_circuit_breaker(self) -> None:
        # Theoretical identity: when ROTCE == target_ROE == Ke, residual income == 0 -> V0 == TBVPS!
        res_par = intrinsic_stdlib.compute_clean_surplus_rim(
            tbvps=50.0, rotce=0.10, ke=0.10, target_roe=0.10, years=10, terminal_g=0.025
        )
        self.assertEqual(res_par["status"], "ok")
        self.assertAlmostEqual(res_par["intrinsic_value"], 50.0, places=4)
        self.assertAlmostEqual(res_par["justified_p_tbv"], 1.0, places=4)

        # High ROTCE bank (18% fading to 12% vs 9.5% Ke) commands P/TBV > 1.0
        res_hi = intrinsic_stdlib.compute_clean_surplus_rim(
            tbvps=40.0, rotce=0.18, ke=0.095, target_roe=0.12, years=10, terminal_g=0.025
        )
        self.assertEqual(res_hi["status"], "ok")
        self.assertGreater(res_hi["intrinsic_value"], 40.0)
        self.assertGreater(res_hi["justified_p_tbv"], 1.0)

        # Mandatory circuit breaker: ke - terminal_g < 0.005 (e.g. 49bp or negative spread)
        cb_49bp = intrinsic_stdlib.compute_clean_surplus_rim(tbvps=40.0, rotce=0.14, ke=0.0299, terminal_g=0.025)
        self.assertEqual(cb_49bp["status"], "circuit_breaker_triggered")
        self.assertIsNone(cb_49bp["intrinsic_value"])

        cb_neg = intrinsic_stdlib.compute_clean_surplus_rim(tbvps=40.0, rotce=0.14, ke=0.02, terminal_g=0.025)
        self.assertEqual(cb_neg["status"], "circuit_breaker_triggered")
        self.assertIsNone(cb_neg["intrinsic_value"])

    def test_greenwald_epv_moat_and_pvgo_bubble_share(self) -> None:
        # Hand-verified example:
        # EBIT=1000, tax=20% -> NOPAT=800; maint_capex=100 -> AdjEarn=700
        # WACC=10% -> EPV_firm=7000; net_debt=1000 -> EPV_equity=6000; shares=100 -> EPV/sh=60
        # Price=100 -> PVGO=40, PVGO share = 40%
        res = intrinsic_stdlib.compute_greenwald_epv(
            normalized_ebit=1000.0,
            tax_rate=0.20,
            maintenance_capex=100.0,
            wacc=0.10,
            net_debt=1000.0,
            shares=100.0,
            price=100.0,
            reproduction_asset_value=5000.0,
        )
        self.assertEqual(res["status"], "ok")
        self.assertAlmostEqual(res["nopat"], 800.0, places=4)
        self.assertAlmostEqual(res["epv_firm"], 7000.0, places=4)
        self.assertAlmostEqual(res["epv_per_share"], 60.0, places=4)
        self.assertAlmostEqual(res["pvgo_share_pct"], 40.0, places=4)
        self.assertAlmostEqual(res["moat_ratio"], 1.4, places=4)
        self.assertTrue(res["has_franchise_moat"])

        # Deep value where EPV > price -> negative PVGO share
        res_deep = intrinsic_stdlib.compute_greenwald_epv(1000.0, 0.20, 100.0, 0.10, 1000.0, 100.0, 50.0)
        self.assertLess(res_deep["pvgo_share_pct"], 0.0)

        # Invalid inputs
        self.assertEqual(
            intrinsic_stdlib.compute_greenwald_epv(1000.0, 1.2, 100.0, 0.10, 0.0, 100.0, 50.0)["status"],
            "invalid_inputs",
        )

    def test_dcf_sensitivity_matrix_3x3_and_5x5(self) -> None:
        m5 = intrinsic_stdlib.compute_dcf_sensitivity_matrix(5.0, 0.08, 0.09, 0.025, grid_size=5)
        self.assertEqual(m5["status"], "ok")
        self.assertEqual(len(m5["matrix"]), 5)
        self.assertEqual(len(m5["matrix"][0]), 5)
        self.assertAlmostEqual(m5["wacc_axis_pct"][2], 9.0, places=3)
        self.assertAlmostEqual(m5["terminal_g_axis_pct"][2], 2.5, places=3)
        expected_center = intrinsic_stdlib._dcf_present_value(5.0, 0.08, 0.09, 0.025, 10)
        self.assertAlmostEqual(m5["center_value"], expected_center, places=3)
        # Monotonicity: higher WACC lowers value; higher terminal_g raises value
        self.assertGreater(m5["matrix"][0][2], m5["matrix"][4][2])
        self.assertLess(m5["matrix"][2][0], m5["matrix"][2][4])

        m3 = intrinsic_stdlib.compute_dcf_sensitivity_matrix(5.0, 0.08, 0.09, 0.025, grid_size=3)
        self.assertEqual(len(m3["matrix"]), 3)
        self.assertAlmostEqual(m3["center_value"], expected_center, places=3)

        # Edge cells violating 50bp spread become None instead of exploding
        m_tight = intrinsic_stdlib.compute_dcf_sensitivity_matrix(5.0, 0.05, 0.04, 0.03, grid_size=5)
        self.assertIsNone(m_tight["matrix"][0][4])

    def test_monte_carlo_dcf_fixed_seed_and_50bp_resampling_guard(self) -> None:
        r1 = intrinsic_stdlib.run_monte_carlo_dcf(5.0, 0.08, 0.09, 0.025, price=110.0, n_sims=2000, seed=42)
        r2 = intrinsic_stdlib.run_monte_carlo_dcf(5.0, 0.08, 0.09, 0.025, price=110.0, n_sims=2000, seed=42)
        self.assertEqual(r1["status"], "ok")
        self.assertEqual(r1, r2)  # 100% deterministic with fixed seed
        self.assertEqual(r1["valid_sims"], 2000)
        self.assertLessEqual(r1["p10"], r1["p50"])
        self.assertLessEqual(r1["p50"], r1["p90"])
        self.assertGreaterEqual(r1["prob_below_price"], 0.0)
        self.assertLessEqual(r1["prob_below_price"], 1.0)

        # Higher market price strictly increases prob_below_price (chance intrinsic < price)
        r_cheap_px = intrinsic_stdlib.run_monte_carlo_dcf(5.0, 0.08, 0.09, 0.025, price=60.0, n_sims=500, seed=42)
        r_rich_px = intrinsic_stdlib.run_monte_carlo_dcf(5.0, 0.08, 0.09, 0.025, price=250.0, n_sims=500, seed=42)
        self.assertGreater(r_rich_px["prob_below_price"], r_cheap_px["prob_below_price"])

        # Narrow WACC-g spread forces resampling guard (`resampled_count > 0`) without producing Inf/NaN
        r_narrow = intrinsic_stdlib.run_monte_carlo_dcf(
            5.0, 0.05, 0.045, 0.035, wacc_std=0.015, terminal_g_std=0.008, n_sims=300, seed=7
        )
        self.assertEqual(r_narrow["status"], "ok")
        self.assertGreater(r_narrow["resampled_count"], 0)
        self.assertTrue(math.isfinite(r_narrow["p90"]))

    def test_evaluate_intrinsic_diagnostics_routing_and_zero_fabrication(self) -> None:
        # 1. Financial stock -> routes to Clean Surplus RIM
        bank = {"market": "us-stock", "code": "JPM", "price": 200.0, "p_tbv": 2.0, "rotce_pct": 18.0}
        res_bank = intrinsic_stdlib.evaluate_intrinsic_diagnostics(bank, rf_10y=0.045, erp=0.055)
        self.assertEqual(res_bank["status"], "ok")
        self.assertEqual(res_bank["model_route"], "clean_surplus_rim")
        self.assertAlmostEqual(res_bank["ke_pct"], 10.0, places=3)
        self.assertIsNotNone(res_bank["rim"]["intrinsic_value"])

        # 2. Financial stock missing P/TBV -> insufficient_inputs (NEVER fabricates from total P/B!)
        bank_no_tbv = {"market": "a-share", "code": "601398", "price": 8.0, "pb": 0.7, "roe_pct": 9.3}
        res_no_tbv = intrinsic_stdlib.evaluate_intrinsic_diagnostics(bank_no_tbv, rf_10y=0.016)
        self.assertEqual(res_no_tbv["status"], "insufficient_inputs")
        self.assertIn("tbvps_or_p_tbv", res_no_tbv["missing_inputs"])

        # 3. Non-financial stock -> routes to Reverse DCF + EPV
        tech = {
            "market": "us-stock",
            "code": "MSFT",
            "price": 400.0,
            "fcf_yield_pct": 3.0,
            "normalized_ebit": 110_000.0,
            "maintenance_capex": 15_000.0,
            "net_debt": -20_000.0,
            "shares_outstanding": 7_450.0,
        }
        res_tech = intrinsic_stdlib.evaluate_intrinsic_diagnostics(tech, rf_10y=4.5, erp=5.0)
        self.assertEqual(res_tech["status"], "ok")
        self.assertEqual(res_tech["model_route"], "reverse_dcf_and_epv")
        self.assertEqual(res_tech["reverse_dcf"]["status"], "ok")
        self.assertEqual(res_tech["epv"]["status"], "ok")
        self.assertEqual(res_tech["monte_carlo_dcf"]["status"], "ok")

        # 4. Non-financial missing FCF & EBIT -> insufficient_inputs
        sparse = {"market": "us-stock", "code": "SPARSE", "price": 50.0}
        res_sparse = intrinsic_stdlib.evaluate_intrinsic_diagnostics(sparse)
        self.assertEqual(res_sparse["status"], "insufficient_inputs")

    def test_intrinsic_stdlib_preserves_valid_zero_and_rejects_booleans(self) -> None:
        # Valid 0.0 terminal_growth_pct, effective_tax_rate, fcf_growth_pct, target_roe_pct must NOT be swallowed
        zero_tech = {
            "market": "us-stock",
            "code": "ZEROTAX",
            "price": 100.0,
            "fcf_per_share": 5.0,
            "fcf_growth_pct": 0.0,
            "rev_yoy_pct": 25.0,
            "terminal_growth_pct": 0.0,
            "wacc_pct": 10.0,
            "normalized_ebit": 1000.0,
            "maintenance_capex": 0.0,
            "net_debt": 0.0,
            "shares_outstanding": 100.0,
            "effective_tax_rate": 0.0,
            "tax_rate": 0.25,
            "depreciation": 0.0,
        }
        res_z = intrinsic_stdlib.evaluate_intrinsic_diagnostics(zero_tech)
        self.assertEqual(res_z["status"], "ok")
        self.assertEqual(res_z["reverse_dcf"]["terminal_growth_pct"], 0.0)
        # 0% tax rate -> NOPAT == EBIT == 1000.0 (not 750.0 from fallback tax_rate=0.25)
        self.assertAlmostEqual(res_z["epv"]["nopat"], 1000.0, places=4)
        # Center of sensitivity matrix uses growth=0.0 & terminal_g=0.0 -> PV = 5 / 0.10 = 50.0
        self.assertAlmostEqual(res_z["sensitivity_matrix"]["center_value"], 50.0, places=3)

        zero_bank = {
            "market": "us-stock",
            "code": "JPM",
            "price": 100.0,
            "tbvps": 100.0,
            "rotce_pct": 10.0,
            "target_roe_pct": 0.0,
            "terminal_growth_pct": 0.0,
        }
        res_zb = intrinsic_stdlib.evaluate_intrinsic_diagnostics(zero_bank, rf_10y=0.045, erp=0.055)
        self.assertEqual(res_zb["status"], "ok")
        self.assertEqual(res_zb["rim"]["target_roe_pct"], 0.0)
        self.assertEqual(res_zb["rim"]["terminal_g_pct"], 0.0)

        # Booleans must never slip through isinstance(..., int) or float(...)
        self.assertEqual(intrinsic_stdlib.compute_reverse_dcf(100.0, 5.0, 0.09, years=True)["status"], "invalid_inputs")  # type: ignore[arg-type]
        self.assertEqual(intrinsic_stdlib.compute_clean_surplus_rim(50.0, 0.12, 0.10, years=True)["status"], "invalid_inputs")  # type: ignore[arg-type]
        self.assertEqual(intrinsic_stdlib.compute_dcf_sensitivity_matrix(5.0, 0.05, 0.09, 0.02, grid_size=True)["status"], "invalid_inputs")  # type: ignore[arg-type]
        self.assertEqual(intrinsic_stdlib.run_monte_carlo_dcf(5.0, 0.05, 0.09, 0.02, n_sims=True)["status"], "invalid_inputs")  # type: ignore[arg-type]
        self.assertEqual(intrinsic_stdlib.compute_reverse_dcf(True, 5.0, 0.09)["status"], "insufficient_inputs")


class TestForensicStdlib(unittest.TestCase):
    """Verify Altman Z''-EM, Piotroski F-Score (masked), Beneish M-Score (8 & 5 var) and unified screen."""

    def test_altman_z_em_zones_and_financial_exclusion(self) -> None:
        # Financial stock -> not_applicable
        fin = forensic_stdlib.compute_altman_z_em(100, 1000, 200, 50, 150, 850, paradigm="banks_pb_rotce")
        self.assertEqual(fin["status"], "not_applicable")
        self.assertIsNone(fin["z_em_score"])

        # Safe company: X1=0.3, X2=0.4, X3=0.15, X4=1.5 -> 3.25 + 1.968 + 1.304 + 1.008 + 1.575 = 9.105
        safe = forensic_stdlib.compute_altman_z_em(300, 1000, 400, 150, 600, 400)
        self.assertEqual(safe["status"], "ok")
        self.assertAlmostEqual(safe["z_em_score"], 9.105, places=3)
        self.assertEqual(safe["zone"], "safe")
        self.assertFalse(safe["distress_alert"])

        # Distressed company: negative WC, negative RE, negative EBIT, tiny equity
        dist = forensic_stdlib.compute_altman_z_em(-200, 1000, -300, -100, 50, 950)
        self.assertEqual(dist["status"], "ok")
        self.assertLess(dist["z_em_score"], 4.15)
        self.assertEqual(dist["zone"], "distress")
        self.assertTrue(dist["distress_alert"])

        # Zero denominator / NaN guard
        bad = forensic_stdlib.compute_altman_z_em(100, 0, 50, 20, 100, 50)
        self.assertEqual(bad["status"], "insufficient_inputs")

    def test_piotroski_f_score_masking_never_penalizes_missing_as_zero(self) -> None:
        # Perfect 9/9 strong company
        prev_s = {
            "net_income": 80, "total_assets": 1000, "long_term_debt": 300,
            "current_assets": 400, "current_liabilities": 250, "shares_outstanding": 100,
            "revenue": 900, "gross_profit": 360,
        }
        curr_s = {
            "net_income": 120, "operating_cash_flow": 160, "total_assets": 1000, "long_term_debt": 200,
            "current_assets": 500, "current_liabilities": 250, "shares_outstanding": 100,
            "revenue": 1100, "gross_profit": 495,
        }
        res_strong = forensic_stdlib.compute_piotroski_f_score(curr_s, prev_s)
        self.assertEqual(res_strong["status"], "ok")
        self.assertEqual(res_strong["f_score"], 9)
        self.assertEqual(res_strong["available_signals"], 9)
        self.assertEqual(res_strong["classification"], "strong")
        self.assertFalse(res_strong["weak_alert"])

        # Weak 1/9 company with >= 6 available signals -> weak_alert=True
        curr_w = {
            "net_income": -50, "operating_cash_flow": -80, "total_assets": 1000, "long_term_debt": 500,
            "current_assets": 200, "current_liabilities": 300, "shares_outstanding": 130,
            "revenue": 700, "gross_profit": 210,
        }
        res_weak = forensic_stdlib.compute_piotroski_f_score(curr_w, prev_s)
        self.assertEqual(res_weak["available_signals"], 9)
        self.assertLessEqual(res_weak["f_score"], 2)
        self.assertTrue(res_weak["weak_alert"])
        self.assertEqual(res_weak["classification"], "weak_alert")

        # Partial data (only 3 signals present, all 0) -> NEVER treated as 0/9 weak_alert!
        partial = {"net_income": -10, "operating_cash_flow": -20, "total_assets": 500}
        res_part = forensic_stdlib.compute_piotroski_f_score(partial, None)
        self.assertEqual(res_part["status"], "ok")
        self.assertEqual(res_part["available_signals"], 3)
        self.assertEqual(len(res_part["missing_signals"]), 6)
        self.assertFalse(res_part["weak_alert"])
        self.assertEqual(res_part["classification"], "incomplete_coverage")

    def test_beneish_m_score_8var_and_5var_fallback(self) -> None:
        # Clean non-manipulator (all neutral ratios = 1.0, TATA = 0.0 -> M8 = -2.48 < -1.78)
        neutral = {
            "dsri": 1.0, "gmi": 1.0, "aqi": 1.0, "sgi": 1.0,
            "depi": 1.0, "sgai": 1.0, "lvgi": 1.0, "tata": 0.0,
        }
        r_clean = forensic_stdlib.compute_beneish_m_score(neutral)
        self.assertEqual(r_clean["status"], "ok")
        self.assertEqual(r_clean["model_variant"], "8_variable")
        self.assertEqual(r_clean["threshold"], -1.78)
        self.assertFalse(r_clean["manipulator_flag"])
        self.assertAlmostEqual(r_clean["m_score"], -2.48, places=4)

        # Raw two-period financial statements end-to-end derivation
        prev_fs = {
            "revenue": 1000.0, "receivables": 100.0, "gross_profit": 400.0,
            "current_assets": 400.0, "ppe": 400.0, "total_assets": 1000.0,
            "depreciation": 50.0, "sga": 150.0, "current_liabilities": 200.0,
            "long_term_debt": 200.0,
        }
        curr_fs = {
            "revenue": 1100.0, "receivables": 110.0, "gross_profit": 440.0,
            "current_assets": 440.0, "ppe": 440.0, "total_assets": 1100.0,
            "depreciation": 55.0, "sga": 165.0, "current_liabilities": 220.0,
            "long_term_debt": 220.0, "net_income": 120.0, "operating_cash_flow": 130.0,
        }
        r_raw = forensic_stdlib.compute_beneish_m_score(curr_fs, prev_fs)
        self.assertEqual(r_raw["status"], "ok")
        self.assertEqual(r_raw["model_variant"], "8_variable")
        self.assertAlmostEqual(r_raw["ratios"]["sgi"], 1.1, places=4)
        self.assertFalse(r_raw["manipulator_flag"])

        # Manipulator (aggressive receivables + high accruals TATA) -> M8 > -1.78
        aggressive = {**neutral, "dsri": 1.6, "sgi": 1.4, "tata": 0.15}
        r_manip = forensic_stdlib.compute_beneish_m_score(aggressive)
        self.assertTrue(r_manip["manipulator_flag"])
        self.assertGreater(r_manip["m_score"], -1.78)

        # 5-variable fallback (missing SGAI, LVGI, TATA -> threshold -2.22)
        five_clean = {"dsri": 1.0, "gmi": 1.0, "aqi": 1.0, "sgi": 1.0, "depi": 1.0}
        r_5c = forensic_stdlib.compute_beneish_m_score(five_clean)
        self.assertEqual(r_5c["model_variant"], "5_variable")
        self.assertEqual(r_5c["threshold"], -2.22)
        self.assertFalse(r_5c["manipulator_flag"])

        five_manip = {"dsri": 1.8, "gmi": 1.3, "aqi": 1.4, "sgi": 1.5, "depi": 1.2}
        r_5m = forensic_stdlib.compute_beneish_m_score(five_manip)
        self.assertEqual(r_5m["model_variant"], "5_variable")
        self.assertTrue(r_5m["manipulator_flag"])
        self.assertGreater(r_5m["m_score"], -2.22)

    def test_evaluate_forensic_screen_aggregates_severe_alerts(self) -> None:
        record = {
            "market": "us-stock",
            "code": "TRAP",
            "valuation_paradigm": "core_consumer_pharma",
            "forensic_inputs": {
                "working_capital": -150,
                "total_assets": 1000,
                "retained_earnings": -250,
                "ebit": -80,
                "book_value_equity": 60,
                "total_liabilities": 940,
                "beneish_ratios": {"dsri": 1.7, "gmi": 1.3, "aqi": 1.3, "sgi": 1.4, "depi": 1.1},
            },
        }
        out = forensic_stdlib.evaluate_forensic_screen(record)
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["has_severe_alert"])
        self.assertIn("beneish_m_score_manipulation_alert", out["severe_alerts"])
        self.assertIn("altman_z_em_distress_alert", out["severe_alerts"])


class TestSemanticDiff(unittest.TestCase):
    """Verify FinRobot V2-style OFAT repricing attribution, <3% materiality, and batch Top Movers."""

    def test_single_factor_price_and_fundamental_and_rate_and_regime_attribution(self) -> None:
        base = {
            "canonical_id": "us-stock:AAPL",
            "market": "us-stock",
            "code": "AAPL",
            "name": "Apple",
            "valuation_paradigm": "core_consumer_pharma",
            "price": 100.0,
            "eps_ttm": 5.0,
            "rf_10y_pct": 4.0,
            "valuation_summary": {"composite_z": 0.50, "valuation_z": 0.40, "action_signal": "fair_value_neutral"},
        }

        # 1. Pure price/multiple expansion (+10%), EPS/rate/regime unchanged
        pure_px = {**base, "price": 110.0}
        d_px = semantic_diff.compute_stock_valuation_diff(base, pure_px)
        self.assertAlmostEqual(d_px["total_change_pct"], 10.0, places=4)
        self.assertAlmostEqual(d_px["drivers"]["price_driver"], 10.0, places=4)
        self.assertAlmostEqual(d_px["drivers"]["fundamental_driver"], 0.0, places=4)
        self.assertAlmostEqual(d_px["drivers"]["rate_driver"], 0.0, places=4)
        self.assertAlmostEqual(d_px["drivers"]["event_regime_driver"], 0.0, places=4)
        self.assertAlmostEqual(d_px["drivers"]["residual"], 0.0, places=4)
        self.assertEqual(d_px["dominant_driver"], "price_driver")
        self.assertFalse(d_px["materially_unchanged"])

        # 2. Pure fundamental growth (+20% EPS, +20% price at constant PE)
        pure_fund = {**base, "price": 120.0, "eps_ttm": 6.0}
        d_f = semantic_diff.compute_stock_valuation_diff(base, pure_fund)
        self.assertAlmostEqual(d_f["drivers"]["fundamental_driver"], 20.0, places=4)
        self.assertAlmostEqual(d_f["drivers"]["price_driver"], 0.0, places=4)
        self.assertAlmostEqual(d_f["drivers"]["residual"], 0.0, places=4)
        self.assertEqual(d_f["dominant_driver"], "fundamental_driver")

        # 3. Multi-factor simultaneous move (EPS +10%, multiple +10% -> price +21%): exact closure + explicit residual +1.0%
        combo = {**base, "price": 121.0, "eps_ttm": 5.5}
        d_c = semantic_diff.compute_stock_valuation_diff(base, combo)
        self.assertAlmostEqual(d_c["drivers"]["fundamental_driver"], 10.0, places=4)
        self.assertAlmostEqual(d_c["drivers"]["price_driver"], 10.0, places=4)
        self.assertAlmostEqual(d_c["drivers"]["residual"], 1.0, places=4)
        self.assertAlmostEqual(sum(d_c["drivers"].values()), d_c["total_change_pct"], places=3)

        # 4. Rate spike repricing (rf 4.0% -> 5.0%): negative rate_driver + exact closure
        rate_up = {**base, "price": 88.0, "rf_10y_pct": 5.0}
        d_r = semantic_diff.compute_stock_valuation_diff(base, rate_up)
        self.assertLess(d_r["drivers"]["rate_driver"], -5.0)
        self.assertAlmostEqual(sum(d_r["drivers"].values()), d_r["total_change_pct"], places=3)

        # 5. Materially unchanged (<3% move and no regime change)
        tiny = {**base, "price": 102.5}
        d_tiny = semantic_diff.compute_stock_valuation_diff(base, tiny)
        self.assertTrue(d_tiny["materially_unchanged"])

        # 6. Event/regime shift overrides materially_unchanged even when price barely moved
        blocked = {
            **base,
            "price": 100.5,
            "valuation_summary": {
                "composite_z": 0.50,
                "action_signal": "compliance_blocked_crypto",
                "active_guardrails": ["pboc_2026_42_crypto_compliance_block"],
            },
        }
        d_reg = semantic_diff.compute_stock_valuation_diff(base, blocked)
        self.assertTrue(d_reg["event_regime_changed"])
        self.assertIn("pboc_2026_42_crypto_compliance_block", d_reg["added_guardrails"])
        self.assertLess(d_reg["drivers"]["event_regime_driver"], 0.0)
        self.assertFalse(d_reg["materially_unchanged"])
        self.assertAlmostEqual(sum(d_reg["drivers"].values()), d_reg["total_change_pct"], places=3)

    def test_batch_valuation_diffs_top_movers_and_accounting(self) -> None:
        prev_db = {
            "stocks": [
                {"canonical_id": "us-stock:A", "code": "A", "price": 100.0, "eps_ttm": 5.0},
                {"canonical_id": "us-stock:B", "code": "B", "price": 100.0, "eps_ttm": 5.0},
                {"canonical_id": "us-stock:C", "code": "C", "price": 100.0, "eps_ttm": 5.0},
                {"canonical_id": "us-stock:OLD", "code": "OLD", "price": 50.0, "eps_ttm": 2.5},
            ]
        }
        curr_db = {
            "stocks": [
                {"canonical_id": "us-stock:A", "code": "A", "price": 101.0, "eps_ttm": 5.0},  # <3% unchanged
                {"canonical_id": "us-stock:B", "code": "B", "price": 125.0, "eps_ttm": 6.25},  # +25% fundamental
                {"canonical_id": "us-stock:C", "code": "C", "price": 70.0, "eps_ttm": 5.0},  # -30% price
                {"canonical_id": "us-stock:NEW", "code": "NEW", "price": 80.0, "eps_ttm": 4.0},
            ]
        }
        batch = semantic_diff.compute_batch_valuation_diffs(prev_db, curr_db, top_n=5)
        self.assertEqual(batch["status"], "ok")
        self.assertEqual(batch["matched_count"], 3)
        self.assertEqual(batch["added_ids"], ["us-stock:NEW"])
        self.assertEqual(batch["removed_ids"], ["us-stock:OLD"])
        self.assertEqual(batch["materially_unchanged_count"], 1)
        self.assertEqual(batch["material_change_count"], 2)
        # Top mover by |total_change_pct| is C (-30%) then B (+25%)
        self.assertEqual([m["canonical_id"] for m in batch["top_movers"]], ["us-stock:C", "us-stock:B"])
        self.assertEqual(batch["top_positive_movers"][0]["canonical_id"], "us-stock:B")
        self.assertEqual(batch["top_negative_movers"][0]["canonical_id"], "us-stock:C")


if __name__ == "__main__":
    unittest.main(verbosity=2)

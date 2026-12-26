"""Exact JS (scripts/web_assets/app.js GIRCalculators) vs Python parity tests across 30+ edge vectors."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_site
from scripts.gir_core import tax_rules
from scripts.models_v2 import non_equity_v2
from scripts.site_builder import cross_border_tools, household_calculators

APP_JS_PATH = ROOT / "scripts" / "web_assets" / "app.js"
NODE_BIN = shutil.which("node")


def _run_node_json(script_body: str) -> object:
    if not NODE_BIN:
        raise unittest.SkipTest("node binary not available")
    proc = subprocess.run(
        [NODE_BIN],
        input=script_body,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


def _call_gir_calcs(calls: list[dict]) -> list[dict]:
    src = APP_JS_PATH.read_text(encoding="utf-8")
    iife = src[src.index("(function (globalScope) {") :]
    payload_json = json.dumps(calls, ensure_ascii=False)
    js = (
        iife
        + "\nconst calcs = globalThis.GIRCalculators;\n"
        + f"const calls = {payload_json};\n"
        + "const out = calls.map(c => calcs[c.fn](c.args));\n"
        + "console.log(JSON.stringify(out));\n"
    )
    res = _run_node_json(js)
    assert isinstance(res, list)
    return res


class TestCalculatorJsPythonParity(unittest.TestCase):
    def test_fund_ac_breakeven_symmetric_half_up_and_edge_vectors(self) -> None:
        vectors = [
            # Exact half-up rounding edge vectors
            {"fund_type": "equity", "a_front_fee_pct": 0.15, "c_service_fee_pa_pct": 0.40, "hold_days": 365, "amount_rmb": 100000, "cap_c_service_at_1yr": True},
            {"fund_type": "equity", "a_front_fee_pct": 0.30, "c_service_fee_pa_pct": 0.40, "hold_days": 365, "amount_rmb": 100000, "cap_c_service_at_1yr": True},
            {"fund_type": "equity", "a_front_fee_pct": 0.10, "c_service_fee_pa_pct": 0.40, "hold_days": 180, "amount_rmb": 100000, "cap_c_service_at_1yr": True},
            {"fund_type": "equity", "a_front_fee_pct": 0.25, "c_service_fee_pa_pct": 0.40, "hold_days": 200, "amount_rmb": 100000, "cap_c_service_at_1yr": True},
            # Statutory CSRC 2026 caps (capped vs uncapped)
            {"fund_type": "equity", "a_front_fee_pct": 0.80, "c_service_fee_pa_pct": 0.40, "hold_days": 365, "amount_rmb": 100000, "cap_c_service_at_1yr": True},
            {"fund_type": "equity", "a_front_fee_pct": 0.80, "c_service_fee_pa_pct": 0.40, "hold_days": 730, "amount_rmb": 100000, "cap_c_service_at_1yr": False},
            {"fund_type": "mixed", "a_front_fee_pct": 0.50, "c_service_fee_pa_pct": 0.40, "hold_days": 400, "amount_rmb": 50000, "cap_c_service_at_1yr": True},
            {"fund_type": "bond", "a_front_fee_pct": 0.30, "c_service_fee_pa_pct": 0.20, "hold_days": 90, "amount_rmb": 100000, "a_redemp_fee_pct": 0.10, "c_redemp_fee_pct": 0.0},
            {"fund_type": "index", "a_front_fee_pct": 0.12, "c_service_fee_pa_pct": 0.20, "hold_days": 60, "amount_rmb": 100000},
            {"fund_type": "index_bond", "a_front_fee_pct": 0.10, "c_service_fee_pa_pct": 0.20, "hold_days": 30, "amount_rmb": 25000, "a_redemp_fee_pct": 0.0, "c_redemp_fee_pct": 0.0},
            # Short-term <7d penalty, 7-29d 1.0%, 30-179d 0.5%, direct channel, zero C fee
            {"fund_type": "equity", "a_front_fee_pct": 0.15, "c_service_fee_pa_pct": 0.40, "hold_days": 5, "amount_rmb": 100000},
            {"fund_type": "equity", "a_front_fee_pct": 0.15, "c_service_fee_pa_pct": 0.40, "hold_days": 15, "amount_rmb": 100000},
            {"fund_type": "equity", "a_front_fee_pct": 0.15, "c_service_fee_pa_pct": 0.40, "hold_days": 90, "amount_rmb": 100000},
            {"fund_type": "equity", "direct": True, "hold_days": 365, "amount_rmb": 100000},
            {"fund_type": "equity", "a_front_fee_pct": 0.15, "c_service_fee_pa_pct": 0.0, "hold_days": 365, "amount_rmb": 100000},
        ]
        js_results = _call_gir_calcs([{"fn": "fundAcBreakeven", "args": v} for v in vectors])
        # Specific half-up assertions called out by spec
        self.assertEqual(js_results[0]["breakeven_years"], 0.38)
        self.assertEqual(js_results[1]["breakeven_days"], 273.8)
        self.assertEqual(js_results[2]["breakeven_days"], 91.3)
        self.assertEqual(js_results[3]["breakeven_years"], 0.63)

        fields = (
            "breakeven_days", "breakeven_years", "linear_uncapped_breakeven_days",
            "a_never_breaks_even_under_1yr_cap", "a_fee_pct", "c_fee_pct",
            "a_fee_rmb", "c_fee_rmb", "cheaper_share", "saving_rmb", "redemption_pending",
        )
        for idx, (vec, js_res) in enumerate(zip(vectors, js_results)):
            py_res = household_calculators.compute_fund_ac(**vec)
            for f in fields:
                self.assertEqual(
                    py_res[f], js_res[f],
                    msg=f"fund_ac vector[{idx}] field={f} py={py_res[f]!r} js={js_res[f]!r} vec={vec}",
                )

    def test_mortgage_prepay_hurdle_parity_and_guards(self) -> None:
        vectors = [
            {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": 1.70, "claim_first_mortgage_deduction": True, "marginal_tax_pct": 20.0, "remaining_principal_rmb": 800000.0},
            {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": 1.70, "claim_first_mortgage_deduction": False, "marginal_tax_pct": 20.0, "remaining_principal_rmb": 800000.0},
            {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": 1.70, "claim_first_mortgage_deduction": True, "marginal_tax_pct": 20.0, "remaining_principal_rmb": 100000.0, "partial_prepayment_rmb": 50000.0},
            {"mortgage_rate_pct": 4.20, "candidate_after_tax_yield_pct": 3.50, "claim_first_mortgage_deduction": True, "marginal_tax_pct": 25.0, "remaining_principal_rmb": 500000.0, "deduction_share_pct": 50, "deductible_months": 60, "remaining_months": 180, "penalty_pct": 1.0},
            {"mortgage_rate_pct": 0.0, "candidate_after_tax_yield_pct": 0.0, "claim_first_mortgage_deduction": False, "remaining_principal_rmb": 200000.0, "remaining_months": 120},
            {"mortgage_rate_pct": 3.50, "candidate_after_tax_yield_pct": 2.10, "claim_first_mortgage_deduction": True, "annual_taxable_income_rmb": 40000.0, "remaining_principal_rmb": 300000.0, "deductible_months": 24, "remaining_months": 120},
            {"mortgage_rate_pct": 3.10, "candidate_after_tax_yield_pct": 4.00, "claim_first_mortgage_deduction": True, "annual_taxable_income_rmb": 150000.0, "remaining_principal_rmb": 1200000.0, "deductible_months": 120, "remaining_months": 240, "partial_prepayment_rmb": 200000.0},
        ]
        js_results = _call_gir_calcs([{"fn": "mortgagePrepayHurdle", "args": v} for v in vectors])
        fields = (
            "mortgage_hurdle_pct", "effective_mortgage_hurdle_pct", "candidate_net_yield_pct",
            "spread_vs_mortgage_bp", "prefer_prepay", "annual_iit_tax_saving_rmb",
            "deduction_rate_offset_pct", "keep_small_tail_zero_cost_principal_rmb",
            "partial_saving_pv_rmb", "full_saving_pv_rmb", "lost_tax_pv_rmb", "deductible_months",
        )
        for idx, (vec, js_res) in enumerate(zip(vectors, js_results)):
            py_res = non_equity_v2.mortgage_prepay_hurdle(**vec)
            for f in fields:
                self.assertEqual(
                    py_res[f], js_res[f],
                    msg=f"mortgage vector[{idx}] field={f} py={py_res[f]!r} js={js_res[f]!r}",
                )

        # Edge-case JS guards: candidateYieldPct <= -100 must NEVER yield NaN/Infinity; negative penalty_pct clamped to 0
        guard_calls = [
            {"fn": "mortgagePrepayHurdle", "args": {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": -100, "remaining_principal_rmb": 500000}},
            {"fn": "mortgagePrepayHurdle", "args": {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": -150, "remaining_principal_rmb": 500000}},
            {"fn": "mortgagePrepayHurdle", "args": {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": 1.70, "remaining_principal_rmb": 500000, "penalty_pct": -5.0}},
            {"fn": "mortgagePrepayHurdle", "args": {"mortgage_rate_pct": 3.05, "candidate_after_tax_yield_pct": 1.70, "remaining_principal_rmb": 500000, "penalty_pct": 0.0}},
        ]
        g_res = _call_gir_calcs(guard_calls)
        for bad in g_res[:2]:
            for k in ("full_saving_pv_rmb", "partial_saving_pv_rmb", "lost_tax_pv_rmb", "effective_mortgage_hurdle_pct"):
                val = bad[k]
                self.assertIsNotNone(val)
                self.assertTrue(math.isfinite(val), f"Expected finite {k}, got {val!r}")
        self.assertEqual(g_res[2]["full_saving_pv_rmb"], g_res[3]["full_saving_pv_rmb"])
        self.assertEqual(g_res[2]["partial_saving_pv_rmb"], g_res[3]["partial_saving_pv_rmb"])

    def test_pension_eet_insurance_irr_and_fx_deposit_parity(self) -> None:
        peet_vectors = [
            {"marginal_tax_pct": 0, "years_to_retire": 20, "gross_return_pct": 4.0},
            {"marginal_tax_pct": 3, "years_to_retire": 20, "gross_return_pct": 4.0},
            {"marginal_tax_pct": 10, "years_to_retire": 15, "gross_return_pct": 3.5},
            {"marginal_tax_pct": 20, "years_to_retire": 20, "gross_return_pct": 4.0, "y_share_fee_saving_pct": 0.0},
            {"marginal_tax_pct": 20, "years_to_retire": 20, "gross_return_pct": 4.0, "y_share_fee_saving_pct": 0.25},
            {"marginal_tax_pct": 45, "years_to_retire": 10, "gross_return_pct": 5.0, "annual_contrib_rmb": 12000.0},
            {"marginal_tax_pct": 20, "annual_taxable_income_rmb": 40000.0, "years_to_retire": 20, "gross_return_pct": 4.0},
            {"marginal_tax_pct": 20, "annual_taxable_income_rmb": 150000.0, "years_to_retire": 1, "gross_return_pct": 3.0, "annual_contrib_rmb": 6000.0},
        ]
        peet_js = _call_gir_calcs([{"fn": "pensionEetBenefit", "args": v} for v in peet_vectors])
        for idx, (vec, js_res) in enumerate(zip(peet_vectors, peet_js)):
            py_res = non_equity_v2.pension_eet_benefit(**vec)
            for f in (
                "eff_bracket_pct", "annual_tax_saved_rmb", "net_annual_outlay_rmb",
                "taxable_fv_rmb", "pension_fv_pure_tax_rmb", "pension_fv_rmb",
                "pure_tax_arbitrage_advantage_pct", "terminal_wealth_advantage_pct", "recommended",
            ):
                self.assertEqual(py_res[f], js_res[f], f"pension[{idx}] field={f}")
            if py_res["effective_after_tax_cagr_pct"] is not None:
                self.assertAlmostEqual(
                    py_res["effective_after_tax_cagr_pct"], js_res["effective_after_tax_cagr_pct"], places=2,
                )

        ins_vectors = [
            {"annual_premium_rmb": 50000.0, "pay_years": 5, "hold_years": 20, "surrender_value_rmb": 360000.0, "realize_pct": 100.0},
            {"annual_premium_rmb": 50000.0, "pay_years": 5, "hold_years": 20, "surrender_value_rmb": 360000.0, "guaranteed_surrender_rmb": 280000.0, "realize_pct": 70.0},
            {"annual_premium_rmb": 50000.0, "pay_years": 5, "hold_years": 20, "surrender_value_rmb": 360000.0, "realize_pct": 80.0},
            {"annual_premium_rmb": 100000.0, "pay_years": 3, "hold_years": 5, "surrender_value_rmb": 260000.0, "realize_pct": 100.0},
            {"annual_premium_rmb": 30000.0, "pay_years": 10, "hold_years": 5, "surrender_value_rmb": 180000.0, "realize_pct": 100.0},
        ]
        ins_js = _call_gir_calcs([{"fn": "insuranceIrr", "args": v} for v in ins_vectors])
        for idx, (vec, js_res) in enumerate(zip(ins_vectors, ins_js)):
            py_res = household_calculators.compute_insurance_irr(**vec)
            for f in ("status", "total_paid_rmb", "effective_surrender_rmb", "principal_loss"):
                self.assertEqual(py_res[f], js_res[f], f"insurance[{idx}] field={f}")
            if py_res["true_irr_pct"] is not None:
                self.assertAlmostEqual(py_res["true_irr_pct"], js_res["true_irr_pct"], places=2)

        fx_vectors = [
            {"fx_rate_pct": 4.20, "rmb_rate_pct": 1.65, "spread_pct": 0.40, "years": 1.0, "compound": True},
            {"fx_rate_pct": 4.20, "rmb_rate_pct": 1.65, "spread_pct": 0.40, "years": 3.0, "compound": True},
            {"fx_rate_pct": 4.20, "rmb_rate_pct": 1.65, "spread_pct": 0.40, "years": 3.0, "compound": False},
            {"fx_rate_pct": 2.00, "rmb_rate_pct": 2.50, "spread_pct": 0.80, "years": 2.0, "compound": True},
            {"fx_rate_pct": 5.00, "rmb_rate_pct": 1.50, "spread_pct": 0.0, "years": 0.5, "compound": True},
        ]
        fx_js = _call_gir_calcs([{"fn": "fxDepositBreakeven", "args": v} for v in fx_vectors])
        for idx, (vec, js_res) in enumerate(zip(fx_vectors, fx_js)):
            py_res = household_calculators.compute_fx_deposit(**vec)
            for f in (
                "breakeven_cum_depreciation_pct", "breakeven_ann_depreciation_pct",
                "flat_fx_net_cagr_pct", "flat_fx_spread_vs_rmb_pct",
                "fx_terminal_per_10k_rmb", "rmb_terminal_per_10k_rmb", "fx_beats_rmb_at_flat",
            ):
                self.assertEqual(py_res[f], js_res[f], f"fx[{idx}] field={f}")

    def test_three_route_best_val_excludes_pending_and_blocked_premium_and_wallet_defaults_unified(self) -> None:
        # 1. Verify wallet defaults match household calculators (3.05% mortgage, 20% tax) in BOTH app.js & build_site.py
        app_src = APP_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("let curTax = 20;", app_src)
        self.assertIn("let curMortgage = 3.05;", app_src)
        build_src = (ROOT / "scripts" / "build_site.py").read_text(encoding="utf-8")
        self.assertIn('<option value="20" selected>20%（14.4–30万）</option>', build_src)
        self.assertIn('data-wcalc-mortgage="1" min="0" max="10" step="0.05" value="3.05"', build_src)

        # 2. Verify 3-route comparator bestVal excludes blocked >=2% qdii_exch AND pending us_etf
        m = re.search(
            r'document\.querySelectorAll\("\[data-route3-calc\]"\)\.forEach\(function \(box\) \{.*?\n  \}\);',
            app_src,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "Could not locate data-route3-calc block in app.js")
        block_js = m.group(0)

        scenarios = [
            # Scenario A: qdii_exch has 2.0% premium (blocked!) while qdii_otc has 5% sub fee so raw qdii_exch > qdii_otc,
            # and offshore has high wire fee so raw qdii_exch would have been max if not excluded!
            {
                "principal_wan": 50, "years": 1, "gross_return_pct": 8.0, "div_yield_pct": 1.4,
                "qdii_premium_pct": 2.0, "qdii_sub_fee_pct": 5.0, "us_wht_pct": 10, "ucits_mode": "acc",
                "fx_roundtrip_pct": 4.0, "wire_roundtrip_rmb": 4000, "crs_china_iit": True, "credit": "",
            },
            # Scenario B: us_etf has 30% WHT with empty credit (pending!) -> must NOT contaminate bestVal
            {
                "principal_wan": 50, "years": 10, "gross_return_pct": 8.0, "div_yield_pct": 1.4,
                "qdii_premium_pct": 2.5, "qdii_sub_fee_pct": 0.0, "us_wht_pct": 30, "ucits_mode": "acc",
                "fx_roundtrip_pct": 0.6, "wire_roundtrip_rmb": 600, "crs_china_iit": True, "credit": "",
            },
        ]
        runner = (
            f"const scenarios = {json.dumps(scenarios)};\n"
            "const out = scenarios.map(sc => {\n"
            "  const fields = {\n"
            "    '[data-r3-amt]': { value: String(sc.principal_wan), addEventListener: () => {} },\n"
            "    '[data-r3-years]': { value: String(sc.years), addEventListener: () => {} },\n"
            "    '[data-r3-ret]': { value: String(sc.gross_return_pct), addEventListener: () => {} },\n"
            "    '[data-r3-div]': { value: String(sc.div_yield_pct), addEventListener: () => {} },\n"
            "    '[data-r3-prem]': { value: String(sc.qdii_premium_pct), addEventListener: () => {} },\n"
            "    '[data-r3-qdiifee]': { value: String(sc.qdii_sub_fee_pct), addEventListener: () => {} },\n"
            "    '[data-r3-ustax]': { value: String(sc.us_wht_pct), addEventListener: () => {} },\n"
            "    '[data-r3-ucits-mode]': { value: String(sc.ucits_mode), addEventListener: () => {} },\n"
            "    '[data-r3-fxrt]': { value: String(sc.fx_roundtrip_pct), addEventListener: () => {} },\n"
            "    '[data-r3-wire]': { value: String(sc.wire_roundtrip_rmb), addEventListener: () => {} },\n"
            "    '[data-r3-crs]': { checked: !!sc.crs_china_iit, type: 'checkbox', addEventListener: () => {} },\n"
            "    '[data-r3-credit]': { value: String(sc.credit), addEventListener: () => {} },\n"
            "    '[data-r3-results]': { innerHTML: '' },\n"
            "  };\n"
            "  const fakeBox = {\n"
            "    dataset: { fxObservation: '2026-12-16 CFETS' },\n"
            "    getAttribute: k => (k === 'data-usd-cny' ? '7.20' : null),\n"
            "    querySelector: sel => fields[sel] || null,\n"
            "  };\n"
            "  const document = { querySelectorAll: () => [fakeBox] };\n"
            + block_js + "\n"
            "  return fields['[data-r3-results]'].innerHTML;\n"
            "});\n"
            "console.log(JSON.stringify(out));\n"
        )
        html_a, html_b = _run_node_json(runner)
        # Scenario A: blocked qdii_exch must NOT be marked route3-best, AND an eligible route MUST win route3-best!
        self.assertIn("达到2%回避线，仅作情景比较", html_a)
        self.assertIn("route3-best", html_a)
        self.assertIn("本情景税后净终值最高", html_a)
        py_a = cross_border_tools.compute_three_route_comparison(
            principal_wan=50, years=1, gross_return_pct=8.0, div_yield_pct=1.4,
            qdii_premium_pct=2.0, qdii_sub_fee_pct=5.0, us_wht_pct=10,
            fx_roundtrip_pct=4.0, wire_roundtrip_rmb=4000, crs_china_iit=True,
        )
        by_id_a = {r["id"]: r for r in py_a}
        self.assertTrue(by_id_a["qdii_exch"]["blocked_premium"])
        self.assertFalse(by_id_a["qdii_exch"]["is_best"])
        self.assertEqual(sum(1 for r in py_a if r["is_best"]), 1)

        # Scenario B: pending us_etf renders warning and no route claims route3-best while pending
        self.assertIn("抵免待核，暂不计算该路线的税后终值", html_b)
        self.assertNotIn("route3-best", html_b)

    def test_wallet_five_bucket_emergency_and_conservation_parity(self) -> None:
        w_cfg = {
            "gold_left_ok": True,
            "gold_codes": ["518660", "518850"],
            "gold_left_cap_pct": 3.27,
            "eq_cap_pct": 40.0,
            "a_left_budget_pct": 35.0,
            "a_right_budget_pct": 0.0,
        }
        vectors = [
            # Standard balanced
            {"total_wan": 10.0, "profile": "balanced", "held_gold_rmb": 0, "existing_risk_rmb": 0, "pending_risk_rmb": 0, "emergency_months": 0, "monthly_expense_rmb": 0, "w_cfg": w_cfg},
            # Odd total for largest-remainder rounding
            {"total_wan": 13.3333, "profile": "conservative", "held_gold_rmb": 1000, "existing_risk_rmb": 5000, "pending_risk_rmb": 2500, "emergency_months": 0, "monthly_expense_rmb": 0, "w_cfg": w_cfg},
            # Emergency shortfall strictly locks eq, multi, goldNew to 0
            {"total_wan": 10.0, "profile": "aggressive", "held_gold_rmb": 2000, "existing_risk_rmb": 10000, "pending_risk_rmb": 5000, "emergency_months": 6, "monthly_expense_rmb": 20000, "w_cfg": w_cfg},
            # Emergency met with carve-out floor
            {"total_wan": 20.0, "profile": "balanced", "held_gold_rmb": 0, "existing_risk_rmb": 15000, "pending_risk_rmb": 5000, "emergency_months": 9, "monthly_expense_rmb": 10000, "w_cfg": w_cfg},
            # Existing + pending parity (must match single combined existing=20000, pending=0!)
            {"total_wan": 20.0, "profile": "balanced", "held_gold_rmb": 0, "existing_risk_rmb": 20000, "pending_risk_rmb": 0, "emergency_months": 9, "monthly_expense_rmb": 10000, "w_cfg": w_cfg},
        ]
        js_results = _call_gir_calcs([{"fn": "walletFiveBucketPlan", "args": v} for v in vectors])
        fields = (
            "total", "totalCash", "emergencyMonths", "emergencyTarget", "emergencyLocked",
            "emergencyShortfallAmt", "goldAmt", "goldNewAmt", "riskHeldAmt",
            "eqAmt", "multiAmt", "liqAmt", "stabAmt", "conservedSum",
        )
        for idx, (vec, js_res) in enumerate(zip(vectors, js_results)):
            py_res = household_calculators.compute_wallet_five_bucket(**vec)
            self.assertEqual(py_res["conservedSum"], py_res["total"], f"conservation failed on vec[{idx}]")
            for f in fields:
                self.assertEqual(py_res[f], js_res[f], f"wallet[{idx}] field={f} py={py_res[f]!r} js={js_res[f]!r}")
        # Verify zero double-deduction: vector 3 (15k+5k) == vector 4 (20k+0)
        for f in ("eqAmt", "multiAmt", "liqAmt", "stabAmt", "goldAmt", "riskHeldAmt"):
            self.assertEqual(js_results[3][f], js_results[4][f])
        # Verify emergency lock on vector 2
        self.assertTrue(js_results[2]["emergencyLocked"])
        self.assertEqual(js_results[2]["eqAmt"], 0)
        self.assertEqual(js_results[2]["multiAmt"], 0)
        self.assertEqual(js_results[2]["goldNewAmt"], 0)
        self.assertEqual(js_results[2]["liqAmt"], js_results[2]["totalCash"])

    def test_seven_route_and_crs_loss_asymmetry_parity(self) -> None:
        r7_vectors = [
            {"principal_wan": 50.0, "years": 10, "qdii_premium_pct": 2.0, "qdii_daily_limit_rmb": 10000.0, "crs_china_iit": True, "ucits_mode": "acc"},
            {"principal_wan": 50.0, "years": 10, "qdii_premium_pct": 0.8, "hk_tax_domicile": "RED_28%", "mrf_code": "968118", "gba_eligible": False, "ucits_mode": "dist"},
            {"principal_wan": 400.0, "years": 5, "us_ticker": "USO", "crs_china_iit": True},
        ]
        js_r7 = _call_gir_calcs([{"fn": "sevenRouteComparison", "args": v} for v in r7_vectors])
        for idx, (vec, js_res) in enumerate(zip(r7_vectors, js_r7)):
            py_res = cross_border_tools.compute_seven_route_comparison(**vec)
            self.assertEqual(py_res["route_count"], 7)
            self.assertEqual(js_res["route_count"], 7)
            self.assertEqual(py_res["best_route_id"], js_res["best_route_id"], f"r7[{idx}] best_route_id")
            for r_py, r_js in zip(py_res["routes"], js_res["routes"]):
                self.assertEqual(r_py["id"], r_js["id"])
                self.assertEqual(r_py["blocked_premium"], r_js["blocked_premium"])
                self.assertEqual(r_py["blocked_compliance"], r_js["blocked_compliance"])
                self.assertEqual(r_py["is_best"], r_js["is_best"])
                if r_py["final_val"] is not None:
                    self.assertAlmostEqual(r_py["final_val"], r_js["final_val"], delta=0.05, msg=f"r7[{idx}] {r_py['id']}")
                    self.assertAlmostEqual(r_py["eff_cagr_pct"], r_js["eff_cagr_pct"], places=2)

        crs_vectors = [
            {"annual_returns_pct": [20.0, -20.0, 20.0, -20.0], "principal_rmb": 500000.0},
            {"annual_returns_pct": [-30.0, 50.0, -10.0, 25.0], "principal_rmb": 1000000.0},
        ]
        js_crs = _call_gir_calcs([{"fn": "simulateCrsAnnualLossAsymmetry", "args": v} for v in crs_vectors])
        for idx, (vec, js_res) in enumerate(zip(crs_vectors, js_crs)):
            py_res = tax_rules.simulate_crs_annual_loss_asymmetry(**vec)
            for f in (
                "pre_tax_terminal_rmb", "symmetric_carryforward_terminal_rmb",
                "crs_no_carryforward_terminal_rmb", "crs_no_carryforward_tax_rmb",
                "terminal_wealth_drag_rmb", "tax_paid_despite_net_loss",
            ):
                self.assertAlmostEqual(py_res[f], js_res[f], delta=0.05, msg=f"crs[{idx}] field={f}")

    def test_mortgage_and_channel_actuarial_upgrades_parity(self) -> None:
        mc_vecs = [
            {"mortgage_rate_pct": 3.05, "remaining_principal_rmb": 800000, "remaining_months": 240, "partial_prepayment_rmb": 200000, "candidate_after_tax_yield_pct": 1.70, "repayment_method": "equal_installment"},
            {"mortgage_rate_pct": 3.05, "remaining_principal_rmb": 800000, "remaining_months": 240, "partial_prepayment_rmb": 200000, "candidate_after_tax_yield_pct": 1.70, "repayment_method": "equal_principal"},
        ]
        js_mc = _call_gir_calcs([{"fn": "mortgageComparison", "args": v} for v in mc_vecs])
        for idx, (vec, js_res) in enumerate(zip(mc_vecs, js_mc)):
            py_res = household_calculators.compute_mortgage_comparison(**vec)
            self.assertEqual(py_res["better_nominal_interest_mode"], js_res["better_nominal_interest_mode"])
            self.assertEqual(py_res["better_pv_mode"], js_res["better_pv_mode"])
            self.assertEqual(py_res["shorten_term"]["months_saved"], js_res["shorten_term"]["months_saved"])
            self.assertAlmostEqual(py_res["shorten_term"]["interest_saved_rmb"], js_res["shorten_term"]["interest_saved_rmb"], delta=0.05)
            self.assertAlmostEqual(py_res["reduce_payment"]["interest_saved_rmb"], js_res["reduce_payment"]["interest_saved_rmb"], delta=0.05)

        opt_vecs = [
            {"mortgage_rate_pct": 3.05, "remaining_principal_rmb": 800000, "remaining_months": 240, "candidate_after_tax_yield_pct": 1.70, "claim_first_mortgage_deduction": True, "marginal_tax_pct": 20, "deductible_months": 120},
            {"mortgage_rate_pct": 3.05, "remaining_principal_rmb": 800000, "remaining_months": 360, "candidate_after_tax_yield_pct": 1.70, "claim_first_mortgage_deduction": True, "marginal_tax_pct": 20, "deductible_months": 120},
            {"mortgage_rate_pct": 3.05, "remaining_principal_rmb": 800000, "remaining_months": 240, "candidate_after_tax_yield_pct": 4.00, "claim_first_mortgage_deduction": True, "marginal_tax_pct": 20, "deductible_months": 120},
            {"mortgage_rate_pct": 3.05, "remaining_principal_rmb": 800000, "remaining_months": 240, "candidate_after_tax_yield_pct": 1.70, "claim_first_mortgage_deduction": False, "repayment_method": "equal_principal"},
        ]
        js_opt = _call_gir_calcs([{"fn": "optimalMortgageTailPrincipal", "args": v} for v in opt_vecs])
        for idx, (vec, js_res) in enumerate(zip(opt_vecs, js_opt)):
            py_res = household_calculators.optimal_mortgage_tail_principal(**vec)
            for f in ("strategy", "optimal_tail_principal_rmb", "recommended_prepayment_rmb", "preserved_tax_pv_rmb", "first_payment_per_10k_rmb"):
                self.assertEqual(py_res[f], js_res[f], f"opt_mortgage[{idx}] field={f}")
        self.assertEqual(js_opt[0]["first_payment_per_10k_rmb"], 55.71)
        self.assertEqual(js_opt[1]["first_payment_per_10k_rmb"], 42.43)

        # 5 Channel Actuarial Upgrades parity
        calls = [
            {"fn": "reverseRepoHolidayArbitrage", "args": {"principal_rmb": 100000, "holiday_days": 3, "mmf_yield_pct": 1.50}},
            {"fn": "fxDualTrackPnl", "args": {"principal_rmb": 200000, "fx_rate_pct": 4.20, "rmb_rate_pct": 1.65, "entry_spread_pct": 0.25, "exit_spread_pct": 0.25, "years": 1.0, "fx_change_pct": -1.0}},
            {"fn": "csrc2026ShareClassCompare", "args": {"fund_type": "equity", "hold_days": 365, "amount_rmb": 100000, "t_advisory_fee_pa_pct": 0.20}},
            {"fn": "insuranceDividendStress4Scenarios", "args": {"annual_premium_rmb": 50000, "pay_years": 5, "hold_years": 20, "surrender_value_rmb": 360000, "guaranteed_surrender_rmb": 280000}},
            {"fn": "annuityMultiCashflowIrr", "args": {"annual_premium_rmb": 50000, "pay_years": 5, "payout_start_year": 10, "payout_end_year": 30, "annual_payout_rmb": 20000, "terminal_value_rmb": 50000}},
            {"fn": "personalPensionLifecycleIrr", "args": {"marginal_tax_pct": 20, "years_to_retire": 15, "gross_return_pct": 4.0, "annual_contrib_rmb": 12000}},
        ]
        js_ch = _call_gir_calcs(calls)

        py_repo = household_calculators.reverse_repo_holiday_arbitrage(**calls[0]["args"])
        self.assertEqual(py_repo["best_by_yield_code"], js_ch[0]["best_by_yield_code"])
        self.assertEqual(py_repo["rows"][0]["net_interest_rmb"], js_ch[0]["rows"][0]["net_interest_rmb"])
        self.assertEqual(py_repo["rows"][3]["actual_occupied_days"], 7)
        self.assertEqual(js_ch[0]["rows"][3]["actual_occupied_days"], 7)

        py_fx = household_calculators.fx_dual_track_pnl(**calls[1]["args"])
        self.assertEqual(py_fx["existing_fx_track"]["terminal_rmb"], js_ch[1]["existing_fx_track"]["terminal_rmb"])
        self.assertEqual(py_fx["new_conversion_track"]["terminal_rmb"], js_ch[1]["new_conversion_track"]["terminal_rmb"])
        self.assertEqual(py_fx["new_conversion_entry_drag_rmb"], js_ch[1]["new_conversion_entry_drag_rmb"])

        py_csrc = household_calculators.csrc_2026_share_class_compare(**calls[2]["args"])
        self.assertEqual(py_csrc["cheapest_share"], js_ch[2]["cheapest_share"])
        self.assertEqual(py_csrc["t_share"]["total_fee_rmb"], js_ch[2]["t_share"]["total_fee_rmb"])

        py_ins4 = household_calculators.insurance_dividend_stress_4scenarios(**calls[3]["args"])
        self.assertEqual(len(py_ins4["scenarios"]), 4)
        for s_py, s_js in zip(py_ins4["scenarios"], js_ch[3]["scenarios"]):
            self.assertEqual(s_py["realize_pct"], s_js["realize_pct"])
            self.assertAlmostEqual(s_py["true_irr_pct"], s_js["true_irr_pct"], places=2)

        py_ann = household_calculators.annuity_multi_cashflow_irr(**calls[4]["args"])
        self.assertAlmostEqual(py_ann["irr_pct"], js_ch[4]["irr_pct"], places=2)
        self.assertEqual(py_ann["payback_year"], js_ch[4]["payback_year"])

        py_pen = household_calculators.personal_pension_lifecycle_irr(**calls[5]["args"])
        self.assertEqual(py_pen["early_withdrawal_trigger_count"], 6)
        self.assertEqual(js_ch[5]["early_withdrawal_trigger_count"], 6)
        self.assertAlmostEqual(py_pen["effective_after_tax_cagr_pct"], js_ch[5]["effective_after_tax_cagr_pct"], places=2)
        self.assertAlmostEqual(py_pen["tax_arbitrage_irr_boost_bp"], js_ch[5]["tax_arbitrage_irr_boost_bp"], delta=0.5)

    def test_r2_convergence_irr_300p_qdii_queue_credit_bounds_and_js_guards(self) -> None:
        # 1. R2 P0-3: 300-period & 400-period IRR cashflows must never crash in Python or JS
        cf300 = [-1000.0] + [10.0] * 300
        cf400 = [-1000.0] + [10.0] * 400
        py_irr300 = household_calculators.solve_irr_newton_bisection(cf300)
        py_irr400 = household_calculators.solve_irr_newton_bisection(cf400)
        js_irrs = _call_gir_calcs([
            {"fn": "solveIrr", "args": cf300},
            {"fn": "solveIrr", "args": cf400},
        ])
        self.assertIsNone(py_irr300)
        self.assertEqual(py_irr300, js_irrs[0])
        self.assertIsNone(py_irr400)
        self.assertEqual(py_irr400, js_irrs[1])

        # 2. R2 P1-5: QDII queue opportunity cost for daily_limit == 0 (paused) and queue_days > horizon
        queue_vecs = [
            {"principal_rmb": 500000.0, "daily_limit_rmb": 0.0, "years": 10, "gross_return_pct": 8.0, "idle_cash_yield_pct": 1.5},
            {"principal_rmb": 500000.0, "daily_limit_rmb": 100.0, "years": 5, "gross_return_pct": 8.0, "idle_cash_yield_pct": 1.5, "trading_days_per_year": 252},
            {"principal_rmb": 500000.0, "daily_limit_rmb": 1000.0, "years": 1, "gross_return_pct": 8.0, "idle_cash_yield_pct": 1.5, "trading_days_per_year": 252},
        ]
        js_q = _call_gir_calcs([{"fn": "qdiiQueueOpportunityCost", "args": v} for v in queue_vecs])
        for idx, (vec, jr) in enumerate(zip(queue_vecs, js_q)):
            pr = cross_border_tools.compute_qdii_queue_opportunity_cost(**vec)
            self.assertEqual(pr["queue_days"], jr["queue_days"], f"qdii_queue[{idx}] queue_days")
            self.assertEqual(pr["paused"], jr["paused"], f"qdii_queue[{idx}] paused")
            self.assertAlmostEqual(pr["lump_sum_final_rmb"], jr["lump_sum_final_rmb"], delta=0.05)
            self.assertAlmostEqual(pr["queued_final_rmb"], jr["queued_final_rmb"], delta=0.05)
            self.assertAlmostEqual(pr["opportunity_cost_rmb"], jr["opportunity_cost_rmb"], delta=0.05)
        # Paused case: queue_days is None, opportunity cost > 0 (entire sum stays in idle cash)
        self.assertIsNone(js_q[0]["queue_days"])
        self.assertTrue(js_q[0]["paused"])
        self.assertGreater(js_q[0]["opportunity_cost_rmb"], 0.0)
        self.assertAlmostEqual(js_q[0]["queued_final_rmb"], 500000.0 * (1.015 ** 10), delta=0.05)
        # Queue > horizon: deployed tranches still compound above pure idle cash
        idle_5y = 500000.0 * (1.015 ** 5)
        self.assertEqual(js_q[1]["queue_days"], 5000)
        self.assertGreater(js_q[1]["queued_final_rmb"], idle_5y)
        self.assertLess(js_q[1]["queued_final_rmb"], js_q[1]["lump_sum_final_rmb"])

        # 3. R2 P1-7: Reverse repo GC007 occupied days parity across 3-day, 7-day, 8-day holidays & explicit override
        repo_vecs = [
            {"principal_rmb": 100000, "holiday_days": 3, "mmf_yield_pct": 1.50},
            {"principal_rmb": 100000, "holiday_days": 7, "mmf_yield_pct": 1.50},
            {"principal_rmb": 100000, "holiday_days": 8, "mmf_yield_pct": 1.50},
            {"principal_rmb": 100000, "holiday_days": 3, "tenors": [{"code": "GC007", "tenor_days": 7, "rate_pct": 2.50, "actual_occupied_days": 10}]},
        ]
        js_repos = _call_gir_calcs([{"fn": "reverseRepoHolidayArbitrage", "args": v} for v in repo_vecs])
        for idx, (vec, jr) in enumerate(zip(repo_vecs, js_repos)):
            pr = household_calculators.reverse_repo_holiday_arbitrage(**vec)
            self.assertEqual(pr["best_by_yield_code"], jr["best_by_yield_code"])
            self.assertEqual(pr["best_by_net_interest_code"], jr["best_by_net_interest_code"])
            for r_py, r_js in zip(pr["rows"], jr["rows"]):
                self.assertEqual(r_py["actual_occupied_days"], r_js["actual_occupied_days"], f"repo[{idx}] {r_py['code']}")
                self.assertEqual(r_py["net_interest_rmb"], r_js["net_interest_rmb"])
        self.assertEqual(js_repos[0]["rows"][3]["actual_occupied_days"], 7)
        self.assertEqual(js_repos[1]["rows"][3]["actual_occupied_days"], 8)
        self.assertEqual(js_repos[2]["rows"][3]["actual_occupied_days"], 9)
        self.assertEqual(js_repos[3]["rows"][0]["actual_occupied_days"], 10)

        # 4. R2 P1-10: csrc2026ShareClassCompare returns cheapest_share=None when redemption_pending is True
        csrc_vecs = [
            {"fund_type": "bond", "hold_days": 30, "amount_rmb": 100000},
            {"fund_type": "index", "hold_days": 90, "amount_rmb": 100000},
            {"fund_type": "bond", "hold_days": 30, "amount_rmb": 100000, "redemp_fee_override_pct": 0.0},
        ]
        js_csrc = _call_gir_calcs([{"fn": "csrc2026ShareClassCompare", "args": v} for v in csrc_vecs])
        for idx, (vec, jr) in enumerate(zip(csrc_vecs, js_csrc)):
            pr = household_calculators.csrc_2026_share_class_compare(**vec)
            self.assertEqual(pr["redemption_pending"], jr["redemption_pending"], f"csrc[{idx}]")
            self.assertEqual(pr["cheapest_share"], jr["cheapest_share"], f"csrc[{idx}]")
            self.assertEqual(pr["cheapest_shares_tied"], jr["cheapest_shares_tied"], f"csrc[{idx}]")
            self.assertEqual(pr["max_saving_rmb"], jr["max_saving_rmb"], f"csrc[{idx}]")
        self.assertTrue(js_csrc[0]["redemption_pending"])
        self.assertIsNone(js_csrc[0]["cheapest_share"])
        self.assertTrue(js_csrc[1]["redemption_pending"])
        self.assertIsNone(js_csrc[1]["cheapest_share"])
        self.assertFalse(js_csrc[2]["redemption_pending"])
        self.assertIsNotNone(js_csrc[2]["cheapest_share"])

        # 5. R2 P1-4 & R2 P1-6: Invalid credit bounds & JS input guards reject matching Python ValueError
        invalid_pairs = [
            ("sevenRouteComparison", {"us_wht_pct": 30.0, "treaty_eligible": True, "cn_creditable_pct": 20.0},
             lambda a: cross_border_tools.compute_seven_route_comparison(**a)),
            ("sevenRouteComparison", {"us_wht_pct": 30.0, "treaty_eligible": False, "cn_creditable_pct": 25.0},
             lambda a: cross_border_tools.compute_seven_route_comparison(**a)),
            ("sevenRouteComparison", {"us_wht_pct": 10.0, "cn_creditable_pct": -5.0},
             lambda a: cross_border_tools.compute_seven_route_comparison(**a)),
            ("sevenRouteComparison", {"us_wht_pct": -1.0},
             lambda a: cross_border_tools.compute_seven_route_comparison(**a)),
            ("sevenRouteComparison", {"us_wht_pct": 120.0},
             lambda a: cross_border_tools.compute_seven_route_comparison(**a)),
            ("sevenRouteComparison", {"us_wht_pct": 5.0, "cn_creditable_pct": 8.0},
             lambda a: cross_border_tools.compute_seven_route_comparison(**a)),
            ("mortgageComparison", {"candidate_after_tax_yield_pct": -100.0},
             lambda a: household_calculators.compute_mortgage_comparison(**a)),
            ("mortgageComparison", {"partial_prepayment_rmb": -1000.0},
             lambda a: household_calculators.compute_mortgage_comparison(**a)),
            ("mortgageComparison", {"mortgage_rate_pct": -1.0},
             lambda a: household_calculators.compute_mortgage_comparison(**a)),
            ("optimalMortgageTailPrincipal", {"candidate_after_tax_yield_pct": -120.0},
             lambda a: household_calculators.optimal_mortgage_tail_principal(**a)),
            ("optimalMortgageTailPrincipal", {"mortgage_rate_pct": -2.0},
             lambda a: household_calculators.optimal_mortgage_tail_principal(**a)),
            ("insuranceDividendStress4Scenarios", {"surrender_value_rmb": 200000.0, "guaranteed_surrender_rmb": 250000.0},
             lambda a: household_calculators.insurance_dividend_stress_4scenarios(**a)),
            ("fxDualTrackPnl", {"fx_change_pct": -100.0},
             lambda a: household_calculators.fx_dual_track_pnl(**a)),
            ("fxDualTrackPnl", {"principal_rmb": -1000.0},
             lambda a: household_calculators.fx_dual_track_pnl(**a)),
        ]
        for _, bad_args, py_fn in invalid_pairs:
            with self.assertRaises(ValueError, msg=f"Python should reject {bad_args!r}"):
                py_fn(bad_args)

        src = APP_JS_PATH.read_text(encoding="utf-8")
        iife = src[src.index("(function (globalScope) {") :]
        js_cases = [{"fn": fn, "args": args} for fn, args, _ in invalid_pairs]
        js_guard_probe = (
            iife
            + "\nconst calcs = globalThis.GIRCalculators;\n"
            + f"const cases = {json.dumps(js_cases)};\n"
            + "cases.push({fn:'mortgageComparison', args:{mortgage_rate_pct: NaN}});\n"
            + "cases.push({fn:'optimalMortgageTailPrincipal', args:{remaining_principal_rmb: Infinity}});\n"
            + "cases.push({fn:'insuranceDividendStress4Scenarios', args:{annual_premium_rmb: NaN}});\n"
            + "cases.push({fn:'fxDualTrackPnl', args:{years: NaN}});\n"
            + "const results = cases.map(c => { try { calcs[c.fn](c.args); return { threw: false, fn: c.fn }; } catch (e) { return { threw: true, fn: c.fn, name: e.name }; } });\n"
            + "console.log(JSON.stringify(results));\n"
        )
        guard_results = _run_node_json(js_guard_probe)
        for idx, res in enumerate(guard_results):
            self.assertTrue(res["threw"], f"JS guard failed to reject case[{idx}] fn={res['fn']}")

        # Valid boundary: non-treaty 30% WHT with 20% credit -> 0% top-up (never negative)
        valid_nt = {"us_wht_pct": 30.0, "treaty_eligible": False, "cn_creditable_pct": 20.0}
        py_nt = cross_border_tools.compute_seven_route_comparison(**valid_nt)
        js_nt = _call_gir_calcs([{"fn": "sevenRouteComparison", "args": valid_nt}])[0]
        py_us = next(r for r in py_nt["routes"] if r["id"] == "us_etf")
        js_us = next(r for r in js_nt["routes"] if r["id"] == "us_etf")
        self.assertEqual(py_us["effective_div_tax_pct"], 30.0)
        self.assertEqual(js_us["effective_div_tax_pct"], 30.0)

        # 6. R2 P2: Python walletFiveBucket rejects bool for track_a_pct / track_b_pct
        bool_cfg = {
            "gold_new_buy_allowed": True,
            "track_b_pct": True,
            "track_a_pct": True,
            "gold_codes": ["518660", "518850"],
            "eq_cap_pct": 40.0,
            "a_left_budget_pct": 35.0,
            "a_right_budget_pct": 0.0,
        }
        py_bool = household_calculators.compute_wallet_five_bucket(total_wan=10.0, w_cfg=bool_cfg)
        js_bool = _call_gir_calcs([{"fn": "walletFiveBucketPlan", "args": {"total_wan": 10.0, "w_cfg": bool_cfg}}])[0]
        self.assertEqual(py_bool["goldNewAmt"], 0)
        self.assertEqual(js_bool["goldNewAmt"], 0)
        self.assertFalse(py_bool["goldAllowed"])
        self.assertFalse(js_bool["goldAllowed"])


if __name__ == "__main__":
    unittest.main()

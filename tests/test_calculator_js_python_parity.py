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
from scripts.models_v2 import non_equity_v2
from scripts.site_builder import cross_border_tools, household_calculators

APP_JS_PATH = ROOT / "scripts" / "web_assets" / "app.js"
NODE_BIN = shutil.which("node")


def _run_node_json(script_body: str) -> object:
    if not NODE_BIN:
        raise unittest.SkipTest("node binary not available")
    proc = subprocess.run(
        [NODE_BIN, "-e", script_body],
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


if __name__ == "__main__":
    unittest.main()

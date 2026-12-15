"""Numerical and rendered regressions for household and cross-border scenarios."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from scripts.gir_core import tax_rules
from scripts.models_v2 import macro_alloc_v2, non_equity_v2
from scripts.site_builder import cross_border_tools, household_calculators as hc


class ChannelCalculatorBoundaries(unittest.TestCase):
    def test_ordinary_retail_fees_and_contract_exceptions(self):
        for days, minimum in [(6, 1.5), (7, 1), (29, 1), (30, .5), (179, .5), (180, 0)]:
            result = hc.compute_fund_ac(hold_days=days, redemption_rmb=90000)
            self.assertEqual(result["redemption_floor_pct"], minimum)
            self.assertEqual(result["a_fee_rmb"], 800 + 900 * minimum)
            self.assertEqual(result["c_fee_rmb"], round(400 * days / 365 + 900 * minimum, 2))
        self.assertEqual(hc.compute_fund_ac(hold_days=10)["c_fee_rmb"], 1010.96)
        self.assertEqual(hc.compute_fund_ac(hold_days=5)["c_fee_rmb"], 1505.48)
        self.assertEqual(hc.compute_fund_ac(hold_days=366, direct=True)["a_fee_rmb"], 0)
        for kind in ("index", "bond", "index_bond"):
            self.assertIsNone(hc.compute_fund_ac(fund_type=kind, hold_days=7)["cheaper_share"])
            result = hc.compute_fund_ac(fund_type=kind, hold_days=366, a_redemp_fee_pct=0, c_redemp_fee_pct=0)
            self.assertEqual(result["c_fee_rmb"], 200)
            self.assertFalse(result["exceeds_2026_csrc_cap"])
        self.assertEqual(hc.compute_fund_ac(fund_type="mixed")["c_fee_rmb"], 400)

    def test_income_and_annual_deductions(self):
        for income, saved in [(37000, 430), (150000, 1800), (0, 0)]:
            peet = hc.compute_pension_eet(annual_taxable_income_rmb=income)
            self.assertEqual(peet["annual_tax_saved_rmb"], saved)
            self.assertEqual(peet["net_annual_outlay_rmb"], 12000 - saved)
            self.assertEqual(hc.compute_mortgage_tail(annual_taxable_income_rmb=income)["annual_iit_tax_saving_rmb"], saved)
        for months, share, saving in [(0, 100, 0), (1, 100, 200), (12, 50, 1200)]:
            mt = hc.compute_mortgage_tail(deductible_months=months, deduction_share_pct=share)
            self.assertEqual(mt["annual_iit_tax_saving_rmb"], saving)
            self.assertIsNone(mt["keep_small_tail_recommended"])

    def test_partial_mortgage_does_not_lose_fixed_deduction(self):
        partial = hc.compute_mortgage_tail(candidate_after_tax_yield_pct=2.90, deductible_months=240)
        no_claim = hc.compute_mortgage_tail(candidate_after_tax_yield_pct=2.90, claim_first_mortgage_deduction=False)
        self.assertEqual(partial["partial_saving_pv_rmb"], no_claim["partial_saving_pv_rmb"])
        self.assertGreater(partial["partial_saving_pv_rmb"], 0)
        self.assertLess(partial["full_saving_pv_rmb"], 0)
        costly = hc.compute_mortgage_tail(candidate_after_tax_yield_pct=3.50)
        self.assertLess(costly["partial_saving_pv_rmb"], 0)
        self.assertLess(costly["full_saving_pv_rmb"], 0)
        fee = hc.compute_mortgage_tail(candidate_after_tax_yield_pct=3.50, penalty_pct=1)
        self.assertAlmostEqual(costly["partial_saving_pv_rmb"] - fee["partial_saving_pv_rmb"], 1000)
        self.assertAlmostEqual(costly["full_saving_pv_rmb"] - fee["full_saving_pv_rmb"], 8000)

    def test_insurance_guarantee_and_interest_basis(self):
        scenario = {"hold_years": 5, "surrender_value_rmb": 260000, "realize_pct": 0}
        self.assertEqual(hc.compute_insurance_irr(**scenario)["status"], "missing_guarantee")
        loss = hc.compute_insurance_irr(**scenario, guaranteed_surrender_rmb=200000)
        self.assertEqual(loss["net_profit_rmb"], -50000)
        self.assertAlmostEqual(loss["true_irr_pct"], -7.348, places=3)
        with self.assertRaises(ValueError):
            hc.compute_insurance_irr(**scenario, guaranteed_surrender_rmb=270000)
        for compound, value in [(True, 11313.66), (False, 11260)]:
            self.assertEqual(hc.compute_fx_deposit(years=3, spread_pct=0, compound=compound)["fx_terminal_per_10k_rmb"], value)

    def test_credit_and_estate_are_conditional(self):
        self.assertIsNone(tax_rules.us_direct_equity_dividend_tax(has_w8ben_cn_treaty=False)["cn_dividend_iit_topup_pct"])
        pending = cross_border_tools.compute_three_route_comparison(us_wht_pct=30)[2]
        self.assertTrue(pending["tax_credit_pending"])
        self.assertIsNone(pending["final_val"])
        resolved = cross_border_tools.compute_three_route_comparison(us_wht_pct=30, cn_creditable_pct=10)[2]
        self.assertEqual(resolved["effective_div_tax_pct"], 40)
        with self.assertRaises(ValueError):
            cross_border_tools.compute_three_route_comparison(us_wht_pct=30, cn_creditable_pct=20)
        for amount, gifts, required in [(5000, None, None), (5000, 0, False), (60000, 0, False),
                                        (60000, .01, True), (60001, 0, True)]:
            estate = tax_rules.us_estate_tax_assessment(is_us_situs=True, portfolio_us_situs_usd=amount,
                adjusted_taxable_gifts_usd=gifts, noncitizen_nondomiciled=True)
            self.assertIs(estate["form_required"], required)
        self.assertIsNone(tax_rules.us_estate_tax_assessment(is_us_situs=True, portfolio_us_situs_usd=61000,
                                                             adjusted_taxable_gifts_usd=0)["form_required"])

    def test_parity_holds_with_fx_and_unequal_distributions(self):
        kw = dict(h_price_hkd=10, hkd_cny_fx=1, a_div_cny=.5, h_div_hkd=.5)
        result = macro_alloc_v2.ah_after_tax_parity(a_price_cny=12.5, **kw)
        self.assertEqual(result["breakeven_ah_premium_pct"], 27.39)
        self.assertEqual(result["prefer_leg"], "A")
        kw["h_div_hkd"] = 0
        self.assertIsNone(macro_alloc_v2.ah_after_tax_parity(a_price_cny=12.5, **kw)["breakeven_ah_premium_pct"])

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_actual_form_inputs_and_labels(self):
        js = (Path(__file__).resolve().parents[1] / "scripts/web_assets/app.js").read_text()
        js = js[js.index("(function (globalScope) {"):]
        body = """
const c = globalThis.GIRCalculators;
function render(name, prefix, values) {
  const output = {}, chip = {}, fields = {};
  Object.entries(values).forEach(([k,v]) => {
    fields['[data-'+prefix+'-'+k+']'] = { value: String(v), addEventListener() {} };
  });
  fields['[data-'+prefix+'-out]'] = output;
  fields['.wcalc-head .status-chip'] = chip;
  const box = {querySelector: sel => fields[sel] || null, getAttribute: () => null};
  globalThis.document = {querySelectorAll: sel => sel.includes(name) ? [box] : []};
  c.initHouseholdCalculators();
  return chip.textContent + output.innerHTML;
}
console.log(JSON.stringify({
  caps: c.CSRC_2026_SALES_FEE_CAPS,
  pension:render("pension-eet", "peet", {income:37000,bracket:10}),
  mortgage:render("mortgage-tail","mt",{yield:3.50}),
  missing:render("insurance-irr","ins",{realize:0}),
  insurance:render("insurance-irr","ins",{realize:0,guaranteed:200000,holdyears:5,surrender:260000}),
  fund:c.fundAcBreakeven({hold_days:10}),
  loan:c.mortgagePrepayHurdle({claim_first_mortgage_deduction:true, remaining_principal_rmb:800000,
    annual_taxable_income_rmb:37000,remaining_months:48, deductible_months:24, penalty_pct:1}),
  fx:c.fxDepositBreakeven({compound:false,years:3,spread_pct:0}),
}));
"""
        result = json.loads(subprocess.check_output(["node", "-"], input=js + body, text=True))
        self.assertEqual(result["caps"], non_equity_v2.CSRC_2026_SALES_FEE_CAPS)
        self.assertIn("¥430", result["pension"])
        self.assertNotIn("建议还大头", result["mortgage"])
        self.assertIn("全部结清节省现值", result["mortgage"])
        self.assertIn("压测须填写", result["missing"])
        self.assertIn("退保亏损", result["insurance"])
        self.assertEqual(result["fund"]["c_fee_rmb"], 1010.96)
        self.assertEqual(result["fx"]["fx_terminal_per_10k_rmb"], 11260)
        mt = hc.compute_mortgage_tail(annual_taxable_income_rmb=37000, remaining_months=48, deductible_months=24, penalty_pct=1)
        for key in ("partial_saving_pv_rmb", "full_saving_pv_rmb", "lost_tax_pv_rmb"):
            self.assertEqual(result["loan"][key], mt[key])


if __name__ == "__main__":
    unittest.main()

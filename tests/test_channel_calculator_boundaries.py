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

    def test_seven_route_decision_tree_and_crs_loss_asymmetry(self):
        # 1. All 7 routes present & daily purchase limit creates positive queue opportunity cost on qdii_otc
        r7 = cross_border_tools.compute_seven_route_comparison(
            principal_wan=50.0, years=10, qdii_daily_limit_rmb=5000.0, qdii_premium_pct=2.0,
            hk_tax_domicile="RED_28%", mrf_code="968001", usd_cny=7.20,
            annual_returns_pct=[25.0, -20.0],
        )
        by_id = {r["id"]: r for r in r7["routes"]}
        self.assertEqual(
            list(by_id.keys()),
            ["qdii_otc", "qdii_etf", "stock_connect", "mrf", "wmc_2", "us_etf", "ucits_ie"],
        )
        self.assertGreater(by_id["qdii_otc"]["queue_days"], 1)
        self.assertGreater(by_id["qdii_otc"]["queue_opportunity_cost_rmb"], 0.0)
        self.assertTrue(by_id["qdii_etf"]["blocked_premium"])
        self.assertFalse(by_id["qdii_etf"]["is_best"])
        self.assertEqual(by_id["stock_connect"]["effective_div_tax_pct"], 28.0)
        self.assertEqual(by_id["stock_connect"]["cgt_exempt_until"], "2027-12-31")
        self.assertEqual(by_id["mrf"]["mainland_sales_cap_pct"], 80.0)
        self.assertEqual(by_id["wmc_2"]["closed_loop_quota_rmb"], 3000000)
        self.assertTrue(by_id["us_etf"]["us_estate_tax_applies"])
        self.assertTrue(by_id["us_etf"]["estate_cliff_exceeded"])
        self.assertFalse(by_id["ucits_ie"]["us_estate_tax_applies"])
        self.assertEqual(r7["safe_annual_quota_usd"], 50000)

        # 2. MRF banned code 968118, WMC >3M quota, US PTP USO blocked from best
        r7_blocked = cross_border_tools.compute_seven_route_comparison(
            principal_wan=350.0, mrf_code="968118", us_ticker="USO",
        )
        b_map = {r["id"]: r for r in r7_blocked["routes"]}
        self.assertTrue(b_map["mrf"]["blocked_compliance"])
        self.assertTrue(b_map["wmc_2"]["exceeds_quota"])
        self.assertTrue(b_map["wmc_2"]["blocked_compliance"])
        self.assertTrue(b_map["us_etf"]["blocked_compliance"])
        self.assertTrue(b_map["us_etf"]["ptp_1446f_warning"]["is_ptp_1446f"])

        # 3. CRS annual loss asymmetry: +25% then -20% => 0% pre-tax return, yet CRS still levies tax on Year 1!
        asym = tax_rules.simulate_crs_annual_loss_asymmetry([25.0, -20.0], principal_rmb=500000.0)
        self.assertAlmostEqual(asym["pre_tax_terminal_rmb"], 500000.0, places=2)
        self.assertEqual(asym["symmetric_carryforward_tax_rmb"], 0.0)
        self.assertGreater(asym["crs_no_carryforward_tax_rmb"], 0.0)
        self.assertTrue(asym["tax_paid_despite_net_loss"])
        self.assertGreater(asym["terminal_wealth_drag_rmb"], 0.0)

        # 4. Server-rendered 7-route tree HTML contains all 7 routes & expanded SAFE quota notice
        tree_html = cross_border_tools.render_seven_route_decision_tree()
        self.assertIn("data-route7-tree", tree_html)
        self.assertIn("50,000 美元", tree_html)
        self.assertIn("国家外汇管理局（SAFE）便利化额度", tax_rules.SAFE_FACILITATION_QUOTA_NOTICE_ZH)
        self.assertIn("国家外汇管理局（SAFE）便利化额度", tree_html)

    def test_channel_actuarial_upgrades_boundaries(self):
        # 1. Mortgage equal-principal saves more nominal interest than equal-installment; shorten beats reduce on interest
        mc = hc.compute_mortgage_comparison(
            mortgage_rate_pct=3.05, remaining_principal_rmb=800000, remaining_months=240,
            partial_prepayment_rmb=200000, candidate_after_tax_yield_pct=1.70, repayment_method="equal_installment",
        )
        self.assertGreater(mc["equal_principal_interest_saving_vs_installment_rmb"], 0.0)
        self.assertGreater(mc["shorten_term"]["interest_saved_rmb"], mc["reduce_payment"]["interest_saved_rmb"])
        self.assertEqual(mc["better_nominal_interest_mode"], "shorten_term")
        self.assertEqual(mc["better_pv_mode"], "shorten_term")

        # 2. Optimal mortgage tail principal keeps minimum tail & exact first_payment_per_10k_rmb
        opt = hc.optimal_mortgage_tail_principal(
            mortgage_rate_pct=3.05, remaining_principal_rmb=800000, remaining_months=240,
            candidate_after_tax_yield_pct=1.70, claim_first_mortgage_deduction=True,
            marginal_tax_pct=20.0, deductible_months=120, min_tail_principal_rmb=10000.0,
        )
        self.assertEqual(opt["strategy"], "keep_min_tail_for_deduction")
        self.assertEqual(opt["optimal_tail_principal_rmb"], 10000.0)
        self.assertEqual(opt["first_payment_per_10k_rmb"], 55.71)
        self.assertGreater(opt["net_pv_vs_full_payoff_rmb"], 0.0)
        opt360 = hc.optimal_mortgage_tail_principal(
            mortgage_rate_pct=3.05, remaining_principal_rmb=800000, remaining_months=360,
        )
        self.assertEqual(opt360["first_payment_per_10k_rmb"], 42.43)

        # 3. Reverse-repo holiday arbitrage beats MMF on T-2 4-day occupancy & GC007 occupies 7 days on 3-day holiday
        repo = hc.reverse_repo_holiday_arbitrage(principal_rmb=100000, holiday_days=3, mmf_yield_pct=1.50)
        self.assertEqual(repo["best_by_yield_code"], "GC001")
        self.assertTrue(repo["rows"][0]["beats_mmf"])
        self.assertEqual(repo["rows"][3]["actual_occupied_days"], 7)
        repo7 = hc.reverse_repo_holiday_arbitrage(principal_rmb=100000, holiday_days=7, mmf_yield_pct=1.50)
        self.assertEqual(repo7["rows"][3]["actual_occupied_days"], 8)

        # 4. FX dual-track PnL: existing FX beats new conversion by entry spread drag
        fx = hc.fx_dual_track_pnl(principal_rmb=100000, entry_spread_pct=0.30, exit_spread_pct=0.30, fx_change_pct=0.0)
        self.assertGreater(fx["existing_fx_track"]["terminal_rmb"], fx["new_conversion_track"]["terminal_rmb"])
        self.assertGreater(fx["new_conversion_entry_drag_rmb"], 0.0)

        # 5. CSRC 2026 T-share (0% advisory) vs A/C share, plus pending redemption returns None
        sc = hc.csrc_2026_share_class_compare(fund_type="equity", hold_days=365, amount_rmb=100000, t_advisory_fee_pa_pct=0.0)
        self.assertEqual(sc["cheapest_share"], "T")
        self.assertEqual(sc["t_share"]["total_fee_rmb"], 0.0)
        sc_pending = hc.csrc_2026_share_class_compare(fund_type="bond", hold_days=30, amount_rmb=100000)
        self.assertTrue(sc_pending["redemption_pending"])
        self.assertIsNone(sc_pending["cheapest_share"])

        # 6. Insurance 4-scenario NFRA-374 monotonicity + multi-cashflow annuity IRR
        ins4 = hc.insurance_dividend_stress_4scenarios(
            annual_premium_rmb=50000, pay_years=5, hold_years=20,
            surrender_value_rmb=360000, guaranteed_surrender_rmb=280000,
        )
        irrs = [s["true_irr_pct"] for s in ins4["scenarios"]]
        self.assertEqual([s["realize_pct"] for s in ins4["scenarios"]], [0.0, 50.0, 70.0, 100.0])
        self.assertEqual(irrs, sorted(irrs))

        ann = hc.annuity_multi_cashflow_irr(
            annual_premium_rmb=50000, pay_years=5, payout_start_year=10, payout_end_year=30,
            annual_payout_rmb=20000, terminal_value_rmb=0.0,
        )
        self.assertIsNotNone(ann["irr_pct"])
        self.assertGreater(ann["irr_pct"], 2.0)
        self.assertEqual(ann["payback_year"], 22)

        # 7. Personal pension 6 triggers & shorter horizon gives larger tax-arbitrage IRR boost
        self.assertEqual(len(hc.PERSONAL_PENSION_EARLY_TRIGGERS), 6)
        life = hc.personal_pension_lifecycle_irr(marginal_tax_pct=20, years_to_retire=10, gross_return_pct=4.0)
        self.assertEqual(life["early_withdrawal_trigger_count"], 6)
        h_map = {row["years_to_retire"]: row["irr_boost_over_gross_bp"] for row in life["horizon_sensitivity"]}
        self.assertGreater(h_map[5], h_map[20])


if __name__ == "__main__":
    unittest.main()

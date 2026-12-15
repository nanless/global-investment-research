"""Phase P0-D unit & integration tests for portal rendering, A/H matrix, CRS 3-route tax, wallet & actuarial models."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from scripts import build_site, edition_data_bundle, market_risk_cards, screener_facts
from scripts.models_v2 import non_equity_v2
from scripts.site_builder.cross_border_tools import (
    compute_three_route_comparison,
    render_three_route_comparator,
)
from tests.test_codex_handoff_and_fx_proof import SAMPLE_ECB_XML

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS_PATH = REPO_ROOT / "scripts" / "web_assets" / "app.js"


class NonEquityActuarialP0Tests(unittest.TestCase):
    def test_pension_eet_no_fabricated_fee_alpha_for_low_brackets(self) -> None:
        for bracket in (0, 3):
            res_default = non_equity_v2.pension_eet_benefit(
                marginal_tax_pct=bracket, years_to_retire=20
            )
            self.assertEqual(res_default["y_share_fee_saving_pct_assumed"], 0.0)
            self.assertFalse(res_default["recommended"])
            self.assertLessEqual(res_default["pure_tax_arbitrage_advantage_pct"], 0.0)
            # Even with optional fee saving supplied, <=3% brackets must NOT be recommended
            res_with_fee = non_equity_v2.pension_eet_benefit(
                marginal_tax_pct=bracket, years_to_retire=20, y_share_fee_saving_pct=0.30
            )
            self.assertFalse(res_with_fee["recommended"])
            self.assertGreater(res_with_fee["optional_fee_saving_advantage_pct"], 0.0)
            self.assertLessEqual(res_with_fee["pure_tax_arbitrage_advantage_pct"], 0.0)

        res_0 = non_equity_v2.pension_eet_benefit(marginal_tax_pct=0, years_to_retire=20)
        self.assertAlmostEqual(res_0["pure_tax_arbitrage_advantage_pct"], -3.0, places=2)

        for bracket in (10, 20, 25, 30, 35, 45):
            res_hi = non_equity_v2.pension_eet_benefit(
                marginal_tax_pct=bracket, years_to_retire=20
            )
            self.assertTrue(res_hi["recommended"], f"bracket={bracket}% should be recommended")
            self.assertGreater(res_hi["pure_tax_arbitrage_advantage_pct"], 0.0)

    def test_pension_eet_annual_taxable_income_not_vetoed_by_default_3pct_bracket(self) -> None:
        # Passing annual_taxable_income_rmb=200000 with default marginal_tax_pct=3 must use 20% progressive bracket
        res_default = non_equity_v2.pension_eet_benefit(annual_taxable_income_rmb=200000)
        self.assertEqual(res_default["tax_basis"], "annual_comprehensive_income")
        self.assertAlmostEqual(res_default["eff_bracket_pct"], 20.0, places=2)
        self.assertAlmostEqual(res_default["annual_tax_saved_rmb"], 2400.0, places=2)
        self.assertTrue(res_default["recommended"])
        self.assertGreater(res_default["pure_tax_arbitrage_advantage_pct"], 0.0)

        # Explicit marginal_tax_pct=3 + annual_taxable_income_rmb=200000 also yields 20% effective bracket
        res_explicit = non_equity_v2.pension_eet_benefit(
            marginal_tax_pct=3, years_to_retire=20, annual_taxable_income_rmb=200000
        )
        self.assertAlmostEqual(res_explicit["eff_bracket_pct"], 20.0, places=2)
        self.assertTrue(res_explicit["recommended"])

        # Low income (30,000 RMB in 3% bracket) must NOT be recommended even if marginal_tax_pct=20 passed
        res_low_inc = non_equity_v2.pension_eet_benefit(
            marginal_tax_pct=20, years_to_retire=20, annual_taxable_income_rmb=30000
        )
        self.assertAlmostEqual(res_low_inc["eff_bracket_pct"], 3.0, places=2)
        self.assertFalse(res_low_inc["recommended"])

        # Straddling 36,000 threshold (40,000 RMB: 4k@10% + 8k@3% = 640 => 5.33% > 3%)
        res_straddle = non_equity_v2.pension_eet_benefit(
            annual_taxable_income_rmb=40000, years_to_retire=20
        )
        self.assertAlmostEqual(res_straddle["eff_bracket_pct"], 5.33, places=2)
        self.assertTrue(res_straddle["recommended"])

    def test_fund_ac_2026_csrc_fee_caps_and_one_year_cap(self) -> None:
        caps = non_equity_v2.CSRC_2026_SALES_FEE_CAPS
        self.assertEqual(caps["equity"]["a_front_cap_pct"], 0.80)
        self.assertEqual(caps["mixed"]["a_front_cap_pct"], 0.50)
        self.assertEqual(caps["bond"]["a_front_cap_pct"], 0.30)
        self.assertEqual(caps["equity"]["c_service_cap_pa_pct"], 0.40)
        self.assertEqual(caps["mixed"]["c_service_cap_pa_pct"], 0.40)
        self.assertEqual(caps["bond"]["c_service_cap_pa_pct"], 0.20)

        # Statutory full cap (0.8% A vs 0.4%/yr C capped at >1yr): A never breaks even without discount!
        eq_default = non_equity_v2.fund_ac_breakeven_days(fund_type="equity")
        self.assertIsNone(eq_default["breakeven_days"])
        self.assertTrue(eq_default["a_never_breaks_even_under_1yr_cap"])
        self.assertEqual(eq_default["c_max_cumulative_fee_pct"], 0.40)
        self.assertEqual(eq_default["linear_uncapped_breakeven_days"], 730.0)

        # Discounted A-share (0.15%) vs 0.40%/yr C breaks even before 1yr cap
        disc = non_equity_v2.fund_ac_breakeven_days(a_front_fee_pct=0.15, c_service_fee_pa_pct=0.40)
        self.assertFalse(disc["a_never_breaks_even_under_1yr_cap"])
        self.assertAlmostEqual(disc["breakeven_days"], 136.9, delta=0.5)

        # Uncapped linear comparison opt-out still computes 730 days
        uncapped = non_equity_v2.fund_ac_breakeven_days(fund_type="equity", cap_c_service_at_1yr=False)
        self.assertEqual(uncapped["breakeven_days"], 730.0)

    def test_mortgage_prepay_first_home_iit_deduction_and_keep_small_tail(self) -> None:
        # Without deduction: 3.20% mortgage > 1.70% yield => prefer prepay
        base = non_equity_v2.mortgage_prepay_hurdle(
            mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70
        )
        self.assertTrue(base["prefer_prepay"])
        self.assertEqual(base["annual_iit_tax_saving_rmb"], 0.0)

        # With 1,000 RMB/mo first-mortgage deduction across 10%-45% brackets
        for bracket, expected_saving in ((10, 1200.0), (20, 2400.0), (35, 4200.0), (45, 5400.0)):
            res = non_equity_v2.mortgage_prepay_hurdle(
                mortgage_rate_pct=3.20,
                candidate_after_tax_yield_pct=1.70,
                claim_first_mortgage_deduction=True,
                marginal_tax_pct=bracket,
            )
            self.assertEqual(res["first_mortgage_monthly_deduction_rmb"], 1000.0)
            self.assertEqual(res["annual_iit_tax_saving_rmb"], expected_saving)
            self.assertIsNone(res["keep_small_tail_recommended"])
            self.assertGreater(res["keep_small_tail_zero_cost_principal_rmb"], 30000.0)

        # Small tail (100k RMB at 3.20%, 20% bracket -> 2,400/yr tax saving => 0.80% net hurdle < 1.70% yield!)
        tail = non_equity_v2.mortgage_prepay_hurdle(
            mortgage_rate_pct=3.20,
            candidate_after_tax_yield_pct=1.70,
            claim_first_mortgage_deduction=True,
            marginal_tax_pct=20.0,
            remaining_principal_rmb=100000.0,
        )
        self.assertAlmostEqual(tail["effective_mortgage_hurdle_pct"], 0.80, places=2)
        self.assertTrue(tail["prefer_prepay"])  # Only 12 future months qualify, versus 240 payments.


class CrossBorderThreeRouteP0Tests(unittest.TestCase):
    def test_crs_20pct_cgt_flips_default_qdii_vs_voo_cspx(self) -> None:
        html = render_three_route_comparator(usd_cny=6.7052, fx_observation="2026-12-03 CFETS 中间价")
        self.assertIn('data-r3-crs="1" checked', html)
        self.assertIn('data-r3-ucits-mode="1"', html)
        self.assertIn('data-r3-qdiifee="1"', html)
        self.assertIn("1446(f)", html)
        for ptp in ("USO", "UNG", "DBC"):
            self.assertIn(ptp, html)

        # CRS ON (default for mainland residents): onshore 0%-CGT QDII beats offshore VOO & CSPX
        crs_on = {r["id"]: r for r in compute_three_route_comparison(crs_china_iit=True)}
        self.assertGreater(crs_on["qdii_otc"]["final_val"], crs_on["us_etf"]["final_val"])
        self.assertGreater(crs_on["qdii_otc"]["final_val"], crs_on["ucits"]["final_val"])
        self.assertGreater(crs_on["qdii_exch"]["final_val"], crs_on["us_etf"]["final_val"])
        self.assertEqual(crs_on["us_etf"]["effective_div_tax_pct"], 20.0)
        self.assertGreater(crs_on["us_etf"]["cgt_paid"], 0.0)
        self.assertEqual(crs_on["qdii_otc"]["cgt_paid"], 0.0)

        # Distributing Irish UCITS under CRS ON: 1 - 0.85 * 0.80 = 32% effective dividend tax
        dist_on = {r["id"]: r for r in compute_three_route_comparison(crs_china_iit=True, ucits_mode="dist")}
        self.assertAlmostEqual(dist_on["ucits"]["effective_div_tax_pct"], 32.0, places=2)
        self.assertLess(dist_on["ucits"]["final_val"], crs_on["ucits"]["final_val"])

        # CRS OFF (pre-China-IIT comparison): VOO & CSPX beat onshore QDII
        crs_off = {r["id"]: r for r in compute_three_route_comparison(crs_china_iit=False)}
        self.assertGreater(crs_off["us_etf"]["final_val"], crs_off["qdii_otc"]["final_val"])
        self.assertGreater(crs_off["ucits"]["final_val"], crs_off["qdii_otc"]["final_val"])
        self.assertEqual(crs_off["us_etf"]["cgt_paid"], 0.0)

    def test_app_js_syntax_and_route3_wallet_etf_drawer_parity(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        chk = subprocess.run([node, "--check", str(APP_JS_PATH)], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        src = APP_JS_PATH.read_text(encoding="utf-8")
        # 1. All 7 dossier dimensions ①–⑦ present in DOSSIER_DIMS (no skipping ③ or ⑦)
        m_dims = re.search(r"const DOSSIER_DIMS = \[(.*?)\];", src, re.S)
        self.assertIsNotNone(m_dims)
        dims_txt = m_dims.group(1)
        for num in ("①", "②", "③", "④", "⑤", "⑥", "⑦"):
            self.assertIn(num, dims_txt, f"Missing dimension {num} in DOSSIER_DIMS")
        for key in ("moat", "financials", "valuation_anchor", "shareholder_flow", "catalysts", "bear_case", "action_etf"):
            self.assertIn(f'"{key}"', dims_txt)

        # 2. Wallet calculator 5Y deposit-insurance threshold (<=500k principal+interest / <=450k principal) & USD-converted $60k check
        self.assertIn("const needsBankSplit = (depositCd5yTotal > 500000) || (depositCdAmt > 450000);", src)
        self.assertNotIn("cashPlusStable > 500000", src)
        self.assertIn("const offshoreUsdEquiv = p.multiAmt / rate;", src)
        self.assertNotRegex(src, r"multiAmt\s*[<>]=?\s*60000")
        # 3-route comparator uses gross US-situs FMV (cap / usdCny) for IRS $60,000 estate tax threshold
        self.assertIn("const endUsd = cap / usdCny;", src)
        self.assertNotIn("const endUsd = finalVal / usdCny;", src)

        # 3. Node execution check on ETF presets, allowlist risk_flags, look-through TER sort, and 159509 visible warning
        m_flags = re.search(
            r"const ETF_LOF_DELISTING_FLAGS =[\s\S]*?function renderEtfRolePillBlock\(it\)\s*\{[\s\S]*?\n  \}",
            src,
        )
        m_role_cls = re.search(r"function etfRoleClass\(it\)\s*\{[\s\S]*?\n  \}", src)
        m_mp = re.search(r"function matchesEtfPreset\(it, p\)\s*\{[\s\S]*?\n    \}", src)
        self.assertIsNotNone(m_flags)
        self.assertIsNotNone(m_role_cls)
        self.assertIsNotNone(m_mp)
        js_etf_test = (
            "const isFiniteNum = (v) => typeof v === 'number' && Number.isFinite(v);\n"
            "const escHtml = (s) => String(s == null ? '' : s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;');\n"
            "const WatchlistStore = { has: () => false };\n"
            + m_flags.group(0) + "\n" + m_role_cls.group(0) + "\n" + m_mp.group(0) + "\n"
            "const samples = [\n"
            "  {code:'159509', channel:'境内QDII', asset_class:'equity', action_role:'高危警戒 · 评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'high_risk', structural_role:'高危回避', risk_flags:['high_risk_avoid','high_premium_warning'], fee_num:1.0, fee_total_pct:'1.00%', gold_locked:false},\n"
            "  {code:'161226', channel:'境内场内', asset_class:'commodity', action_role:'高危警戒 · 评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'high_risk', structural_role:'高危回避', lof_delisting_risk:true, risk_flags:['high_premium','szse_lof_delisting_proposal_2027','high_risk_avoid'], fee_num:1.2, fee_total_pct:'1.20%', gold_locked:false},\n"
            "  {code:'164824', channel:'境内QDII', asset_class:'equity', action_role:'高危警戒 · 评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'high_risk', structural_role:'cross_border_lof_fof', risk_flags:['szse_lof_delisting_proposal_2027','double_layer_fee','high_risk_avoid','lof_delisting_proposal'], fee_num:1.4, underlying_fee_pct:0.55, lookthrough_ter_pct:1.95, fee_total_pct:'1.40%（仅境内管托，另有底层费）', gold_locked:false},\n"
            "  {code:'510300', channel:'境内场内', asset_class:'equity', action_role:'评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'watch', structural_role:'红灯稳健底座', risk_flags:[], fee_num:0.20, fee_total_pct:'0.20%', gold_locked:false},\n"
            "  {code:'511360', channel:'境内场内', asset_class:'cash_mmf', action_role:'评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'watch', structural_role:'红灯现金盾', risk_flags:[], fee_num:0.20, fee_total_pct:'0.20%', gold_locked:false},\n"
            "  {code:'513130', channel:'境内QDII', asset_class:'equity', action_role:'评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'watch', structural_role:'hk_connect_feeder_etf', risk_flags:['double_layer_fee'], fee_num:0.25, underlying_fee_pct:1.04, lookthrough_ter_pct:1.29, fee_total_pct:'0.25%（境内名义管理费与托管费）', gold_locked:false},\n"
            "  {code:'513180', channel:'境内QDII', asset_class:'equity', action_role:'评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'watch', structural_role:'', risk_flags:[], fee_num:0.65, fee_total_pct:'0.65%', gold_locked:false},\n"
            "  {code:'03033', channel:'离岸港交所', asset_class:'equity', action_role:'评级暂待核验', execution_note:'本期场内交易状态待核。', premium_status:'normal', structural_role:'', risk_flags:[], fee_num:1.04, fee_total_pct:'1.04%', gold_locked:false},\n"
            "];\n"
            "const hr = samples.filter((x) => matchesEtfPreset(x, 'high-risk')).map((x) => x.code);\n"
            "const bs = samples.filter((x) => matchesEtfPreset(x, 'base')).map((x) => x.code);\n"
            "const cs = samples.filter((x) => matchesEtfPreset(x, 'cash-shield')).map((x) => x.code);\n"
            "const lf = samples.filter((x) => matchesEtfPreset(x, 'low-fee')).map((x) => x.code);\n"
            "const hstechSorted = samples.filter((x) => ['513130','513180','03033'].includes(x.code))\n"
            "  .sort((a,b) => effectiveEtfFee(a) - effectiveEtfFee(b)).map((x) => x.code);\n"
            "const feeTd513130 = fmtEtfFeeTd(samples.find((x) => x.code === '513130'));\n"
            "const feeInline513130 = fmtEtfFeeInline(samples.find((x) => x.code === '513130'));\n"
            "const pill159509 = renderEtfRolePillBlock(samples.find((x) => x.code === '159509'));\n"
            "const pill161226 = renderEtfRolePillBlock(samples.find((x) => x.code === '161226'));\n"
            "const pill164824 = renderEtfRolePillBlock(samples.find((x) => x.code === '164824'));\n"
            "console.log(JSON.stringify({hr, bs, cs, lf, hstechSorted, feeTd513130, feeInline513130, pill159509, pill161226, pill164824}));\n"
        )
        res_etf = subprocess.run([node, "-e", js_etf_test], capture_output=True, text=True)
        self.assertEqual(res_etf.returncode, 0, res_etf.stderr)
        parsed = json.loads(res_etf.stdout)
        # 513130 with only non-high-risk flag 'double_layer_fee' must NOT enter high-risk!
        self.assertEqual(parsed["hr"], ["159509", "161226", "164824"])
        self.assertEqual(parsed["bs"], ["510300"])
        self.assertEqual(parsed["cs"], ["511360"])
        self.assertEqual(parsed["lf"], ["510300", "511360"])
        # 513130 (1.29% look-through) sorts AFTER 513180 (0.65%) and 03033 (1.04%)
        self.assertEqual(parsed["hstechSorted"], ["513180", "03033", "513130"])
        self.assertIn("<strong>1.29%</strong>", parsed["feeTd513130"])
        self.assertIn("（按满仓且无减免估算，境内0.25%+底层1.04%）", parsed["feeTd513130"])
        self.assertEqual(parsed["feeInline513130"], "1.29%（按满仓且无减免估算，境内0.25%+底层1.04%）")
        # 159509 / 161226 / 164824 visible danger pill warnings with secondary execution_note
        self.assertIn('class="role-pill role-danger"', parsed["pill159509"])
        self.assertIn("高危警戒 · 高溢价回避", parsed["pill159509"])
        self.assertIn('<div class="sec-sub">本期场内交易状态待核。</div>', parsed["pill159509"])
        self.assertIn("高危警戒 · 拟议退市/高溢价", parsed["pill161226"])
        self.assertIn("高危警戒 · 拟议退市风险", parsed["pill164824"])

    def test_node_vs_python_three_route_numerical_parity_and_gross_fmv_60k_trigger(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = APP_JS_PATH.read_text(encoding="utf-8")
        m_r3 = re.search(
            r'document\.querySelectorAll\("\[data-route3-calc\]"\)\.forEach\(function \(box\) \{[\s\S]*?\n  \}\);',
            src,
        )
        self.assertIsNotNone(m_r3)
        block_js = m_r3.group(0)

        scenarios = [
            dict(principal_wan=50, years=10, gross_return_pct=8.0, div_yield_pct=1.4, qdii_premium_pct=2.0,
                 us_wht_pct=10, crs_china_iit=True, ucits_mode="acc", qdii_sub_fee_pct=0.0,
                 fx_roundtrip_pct=0.60, wire_roundtrip_rmb=600.0, usd_cny=6.7052),
            dict(principal_wan=50, years=10, gross_return_pct=8.0, div_yield_pct=1.4, qdii_premium_pct=2.0,
                 us_wht_pct=10, crs_china_iit=True, ucits_mode="dist", qdii_sub_fee_pct=0.12,
                 fx_roundtrip_pct=0.60, wire_roundtrip_rmb=600.0, usd_cny=6.7052),
            dict(principal_wan=50, years=10, gross_return_pct=8.0, div_yield_pct=1.4, qdii_premium_pct=2.0,
                 us_wht_pct=10, crs_china_iit=False, ucits_mode="acc", qdii_sub_fee_pct=0.0,
                 fx_roundtrip_pct=0.60, wire_roundtrip_rmb=600.0, usd_cny=6.7052),
            # Critical IRS $60k gross FMV test: 22万 RMB at 7.20 USD/CNY over 10y @ 8% gross:
            # initUsd = $30,423 (< $60k); gross FMV cap/7.20 ≈ $63,914 (> $60k!);
            # post-China-CGT/exit-FX finalVal/7.20 ≈ $56,829 (< $60k — old bug missed estate trigger!).
            dict(principal_wan=22, years=10, gross_return_pct=8.0, div_yield_pct=1.4, qdii_premium_pct=2.0,
                 us_wht_pct=10, crs_china_iit=True, ucits_mode="acc", qdii_sub_fee_pct=0.0,
                 fx_roundtrip_pct=0.60, wire_roundtrip_rmb=600.0, usd_cny=7.20),
        ]

        runner_js = (
            "const scenarios = " + json.dumps(scenarios) + ";\n"
            "const results = scenarios.map((sc) => {\n"
            "  const fields = {\n"
            "    '[data-r3-amt]': { value: String(sc.principal_wan), addEventListener: () => {} },\n"
            "    '[data-r3-years]': { value: String(sc.years), addEventListener: () => {} },\n"
            "    '[data-r3-ret]': { value: String(sc.gross_return_pct), addEventListener: () => {} },\n"
            "    '[data-r3-div]': { value: String(sc.div_yield_pct), addEventListener: () => {} },\n"
            "    '[data-r3-prem]': { value: String(sc.qdii_premium_pct), addEventListener: () => {} },\n"
            "    '[data-r3-qdiifee]': { value: String(sc.qdii_sub_fee_pct), tagName: 'SELECT', addEventListener: () => {} },\n"
            "    '[data-r3-ustax]': { value: String(sc.us_wht_pct), tagName: 'SELECT', addEventListener: () => {} },\n"
            "    '[data-r3-ucits-mode]': { value: String(sc.ucits_mode), tagName: 'SELECT', addEventListener: () => {} },\n"
            "    '[data-r3-fxrt]': { value: String(sc.fx_roundtrip_pct), addEventListener: () => {} },\n"
            "    '[data-r3-wire]': { value: String(sc.wire_roundtrip_rmb), addEventListener: () => {} },\n"
            "    '[data-r3-crs]': { checked: !!sc.crs_china_iit, type: 'checkbox', addEventListener: () => {} },\n"
            "    '[data-r3-results]': { innerHTML: '' },\n"
            "  };\n"
            "  const fakeBox = {\n"
            "    dataset: { fxObservation: '2026-12-03 CFETS 中间价' },\n"
            "    getAttribute: (k) => (k === 'data-usd-cny' ? String(sc.usd_cny) : null),\n"
            "    querySelector: (sel) => fields[sel] || null,\n"
            "  };\n"
            "  const document = { querySelectorAll: () => [fakeBox] };\n"
            + block_js + "\n"
            "  return fields['[data-r3-results]'].innerHTML;\n"
            "});\n"
            "console.log(JSON.stringify(results));\n"
        )
        run = subprocess.run([node, "-e", runner_js], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        html_outputs = json.loads(run.stdout)

        for idx, (sc, html_out) in enumerate(zip(scenarios, html_outputs)):
            py_args = {k: v for k, v in sc.items() if k != "usd_cny"}
            py_rows = compute_three_route_comparison(**py_args)
            items = re.findall(r'<div class="route3-item.*?</div></div>', html_out)
            # Extract all finalVal (¥XX.XX 万) and CAGR (X.XX%) in order of the 4 routes
            vals_wan = [float(x) for x in re.findall(r'<div class="route3-val">¥([0-9]+\.[0-9]{2}) 万', html_out)]
            caption = "扣费税后年化" if sc["crs_china_iit"] else "未计中国居民个税的年化"
            if not sc["crs_china_iit"]:
                self.assertNotIn("税后净终值最高", html_out)
                self.assertIn("未计中国居民个税的终值最高", html_out)
            cagrs = [float(x) for x in re.findall(caption + r' (-?[0-9]+\.[0-9]{2})%', html_out)]
            self.assertEqual(len(vals_wan), 4, f"scenario {idx}")
            self.assertEqual(len(cagrs), 4, f"scenario {idx}")
            for r_py, js_wan, js_cagr in zip(py_rows, vals_wan, cagrs):
                self.assertAlmostEqual(
                    js_wan, round(r_py["final_val"] / 10000.0, 2), places=2,
                    msg=f"scenario {idx} route {r_py['id']} final_val mismatch",
                )
                self.assertAlmostEqual(
                    js_cagr, round(r_py["eff_cagr_pct"], 2), places=2,
                    msg=f"scenario {idx} route {r_py['id']} eff_cagr mismatch",
                )
            if idx == 3:
                # Verify $60,000 gross FMV trigger at principal=22万, usd_cny=7.20
                us_py = next(r for r in py_rows if r["id"] == "us_etf")
                # Sanity check that post-CGT finalVal/7.20 IS below $60k (the old bug!)
                self.assertLess(us_py["final_val"] / sc["usd_cny"], 60000.0)
                # Yet JS uses gross FMV cap/7.20 > $60,000 and warns "高于 $60,000 USD"
                self.assertIn("初始约 $30,423 USD（未超过 $60,000 USD 门槛）", html_out)
                self.assertIn("模拟期末美国所在地资产市值高于 $60,000 USD", html_out)

    def test_node_wallet_5y_deposit_insurance_split_and_gold_zero_rounding(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = APP_JS_PATH.read_text(encoding="utf-8")
        m_prof = re.search(r"const PROFILES = \{[\s\S]*?\n    \};", src)
        m_plan = re.search(r"function computeWalletPlan\(\) \{[\s\S]*?\n    \}", src)
        self.assertIsNotNone(m_prof)
        self.assertIsNotNone(m_plan)

        js_wallet = (
            "const isFiniteNum = (v) => typeof v === 'number' && Number.isFinite(v);\n"
            "function fmtRmb(v) { return '¥' + Math.round(v).toLocaleString('en-US'); }\n"
            + m_prof.group(0) + "\n"
            "function runCase(curWan, curProfile, wCfg) {\n"
            + m_plan.group(0) + "\n"
            "  return computeWalletPlan();\n"
            "}\n"
            # conservative with eq_cap=0 => liq=25%, stab=70%, eq=0%, multi=5%, gold=0%
            # stabAmt ≈ 0.70 * total:
            # 64.2857万 => stab=450,000 (5Y=490,500 <= 500k => NO split)
            # 65.7143万 => stab=460,000 (5Y=501,400 > 500k => SPLIT into >=2 banks!)
            # 67.1429万 => stab=470,000 (5Y=512,300 > 500k => SPLIT into >=2 banks!)
            # goldAllowed=true, gold_cap_pct=0 => goldPct=0, odd total => goldAmt === 0 & exact sum!
            "const c450 = runCase(60, 'conservative', {gold_new_buy_allowed: false, eq_cap_pct: 0});\n"
            "const c460 = runCase(61.3333, 'conservative', {gold_new_buy_allowed: false, eq_cap_pct: 0});\n"
            "const c470 = runCase(62.6667, 'conservative', {gold_new_buy_allowed: false, eq_cap_pct: 0});\n"
            "const cGoldZero = runCase(13.3333, 'balanced', {gold_new_buy_allowed: true, gold_cap_pct: 0, eq_cap_pct: 33});\n"
            "console.log(JSON.stringify({c450, c460, c470, cGoldZero}));\n"
        )
        run = subprocess.run([node, "-e", js_wallet], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)

        self.assertLessEqual(out["c450"]["depositCdAmt"], 450000)
        self.assertGreaterEqual(out["c450"]["depositCdAmt"], 449990)
        self.assertLessEqual(out["c450"]["depositCd5yTotal"], 500000)
        self.assertFalse(out["c450"]["needsBankSplit"])

        self.assertGreaterEqual(out["c460"]["depositCdAmt"], 459990)
        self.assertGreater(out["c460"]["depositCd5yTotal"], 500000)
        self.assertTrue(out["c460"]["needsBankSplit"])
        self.assertIn("至少 2 家独立法人银行", out["c460"]["stabVehicle"])

        self.assertGreaterEqual(out["c470"]["depositCdAmt"], 469990)
        self.assertGreater(out["c470"]["depositCd5yTotal"], 500000)
        self.assertTrue(out["c470"]["needsBankSplit"])
        self.assertIn("至少 2 家独立法人银行", out["c470"]["stabVehicle"])

        gz = out["cGoldZero"]
        self.assertEqual(gz["goldPct"], 0)
        self.assertEqual(gz["goldAmt"], 0)
        self.assertEqual(gz["liqAmt"] + gz["stabAmt"] + gz["eqAmt"] + gz["multiAmt"] + gz["goldAmt"], gz["total"])

    def test_build_etfs_page_159509_warning_513130_lookthrough_and_causal_cheap_omission(self) -> None:
        sample_etfs = [
            {
                "code": "159509", "name": "景顺长城纳指科技ETF（高危溢价！）",
                "market": "us-stock", "market_label": "美股", "channel": "境内QDII",
                "category": "科技成长", "asset_class": "equity", "region": "us",
                "fee_num": 1.0, "fee_total_pct": "1.00%",
                "premium_status": "high_risk", "rating_label": "评级暂待核验",
                "action_role": "高危警戒 · 评级暂待核验", "structural_role": "高危回避",
                "execution_note": "本期场内交易状态待核。",
                "risk_flags": ["high_risk_avoid", "high_premium_warning"],
                "gold_locked": False,
            },
            {
                "code": "513130", "name": "华泰柏瑞南方东英恒生科技ETF（沪港互挂）",
                "market": "hk-stock", "market_label": "港股", "channel": "境内QDII",
                "category": "恒生科技", "asset_class": "equity", "region": "hk",
                "fee_num": 0.25, "underlying_fee_pct": 1.04, "lookthrough_ter_pct": 1.29,
                "fee_total_pct": "0.25%（境内名义管理费与托管费）",
                "premium_status": "watch", "rating_label": "评级暂待核验",
                "action_role": "评级暂待核验", "structural_role": "hk_connect_feeder_etf",
                "execution_note": "本期场内交易状态待核。",
                "risk_flags": ["double_layer_fee"],
                "gold_locked": False,
            },
        ]
        # 1. Without any verified numeric mispricing_pct >= 2.0, causal-cheap dead button MUST be omitted
        html_no_cheap = build_site.build_etfs_page({"as_of_label": "2026-12-03_1800", "etfs": sample_etfs})
        self.assertNotIn('data-etf-preset="causal-cheap"', html_no_cheap)
        # 159509 row displays visible danger warning pill & secondary execution note
        self.assertIn('class="role-pill role-danger" title="本期场内交易状态待核。">高危警戒 · 高溢价回避</span>', html_no_cheap)
        # 513130 displays look-through TER breakdown AND is NOT flagged role-danger
        self.assertIn("<strong>1.29%</strong>", html_no_cheap)
        self.assertIn("（按满仓且无减免估算，境内0.25%+底层1.04%）", html_no_cheap)
        self.assertFalse(build_site._is_etf_high_risk(sample_etfs[1]))

        # 2. When a non-locked ETF has verified numeric mispricing_pct >= 2.0, causal-cheap button renders with count
        etf_with_cheap = [
            *sample_etfs,
            {
                "code": "510300", "name": "华泰柏瑞沪深300ETF",
                "market": "a-share", "market_label": "A股", "channel": "境内场内",
                "category": "宽基", "asset_class": "equity", "region": "cn",
                "fee_num": 0.20, "fee_total_pct": "0.20%",
                "premium_status": "normal", "rating_label": "收盘折价",
                "action_role": "收盘折价", "execution_note": "成交活跃",
                "gold_locked": False,
                "fund_assessment": {"nav_comparison": {"status": "discount", "day": "2026-12-03"}},
            },
        ]
        rt_eval = {
            "ashare_panoramic": {
                "onshore_etfs_116": [
                    {
                        "code": "510300",
                        "adjusted_mispricing_pct": 4.8,
                        "evidence_assessment": {
                            "price_evidence": {"valuation_status": "current", "risk_status": "current"},
                            "decision_basis": {"relative_valuation_pct": 4.8, "conclusion": "reviewed_axes"},
                        },
                    }
                ]
            }
        }
        html_with_cheap = build_site.build_etfs_page(
            {"as_of_label": "2026-12-03_1800", "etfs": etf_with_cheap},
            realtime_eval=rt_eval,
        )
        self.assertIn('data-etf-preset="causal-cheap">🟢 因果偏低估 (1)</button>', html_with_cheap)


class PortalAHGoldAndUsdJpyP0Tests(unittest.TestCase):
    def test_red_chip_01378_in_28pct_withholding_list(self) -> None:
        self.assertIn("01378.HK", build_site._SPECIAL_WITHHOLDING_CODES)
        period = {"period_start": "2025-01-01", "period_end": "2025-12-31", "published_date": "2026-04-01"}
        bm = {
            "name": "中国宏桥",
            "a": "600001",
            "h": "01378.HK",
            "cash_dividends": {
                "a": dict(period, currency="CNY", ordinary_cash_per_share=0.5, source_url="https://www.sse.com.cn/a/div"),
                "h": dict(period, currency="CNY", cash_basis="southbound_cny", ordinary_cash_per_share=0.6, source_url="https://www.hkexnews.hk/h/div"),
            },
        }
        manifest = {
            "catalog": [
                {"id": "stk_600001", "code": "600001", "market": "a-share", "currency": "CNY", "stale": False, "latest_date": "2026-12-03", "latest_close": 12.0},
                {"id": "stk_01378.HK", "code": "01378.HK", "market": "hk-stock", "currency": "HKD", "stale": False, "latest_date": "2026-12-03", "latest_close": 11.0},
            ]
        }
        row, = build_site._build_ah_matrix_payload(
            [bm], [], kline_manifest=manifest, hkd_cny_mid=0.85583, fx_date="2026-12-03", as_of_date="2026-12-03"
        )
        self.assertTrue(row["h_tax_pending"])
        self.assertIsNone(row["h_tax_rate_pct"])

    def test_ah_blue_chip_valuation_above_peers_not_stamped_red_danger(self) -> None:
        manifest = {
            "edition_id": "2026-12-03_1800",
            "catalog": [
                {"id": "stk_601398", "code": "601398", "market": "a-share", "currency": "CNY", "stale": False, "latest_date": "2026-12-03", "latest_close": 6.50, "provider": "tencent_newfqkline"},
                {"id": "stk_01398.HK", "code": "01398.HK", "market": "hk-stock", "currency": "HKD", "stale": False, "latest_date": "2026-12-03", "latest_close": 5.50, "provider": "tencent_hkfqkline"},
            ],
        }
        stocks_val_high = [
            {"market": "a-share", "code": "601398", "color": "r", "rating_status": "higher", "rating_label": "估值高于同行"},
            {"market": "hk-stock", "code": "01398.HK", "color": "y", "rating_status": "near", "rating_label": "估值接近同行"},
        ]
        row, = build_site._build_ah_matrix_payload(
            [{"name": "工商银行", "a": "601398", "h": "01398.HK"}],
            stocks_val_high,
            kline_manifest=manifest,
            hkd_cny_mid=0.85583,
            fx_date="2026-12-03",
            as_of_date="2026-12-03",
            as_of_cst="2026-12-03T21:39:00+08:00",
            edition_id="2026-12-03_1800",
        )
        self.assertNotEqual(row["verdict_label"], "高危/事件警示")
        self.assertNotEqual(row["verdict_tone"], "red")
        self.assertIsNotNone(row["ah_premium_pct"])
        self.assertEqual(row["quote_tier"], "收盘核验")

        # True event_risk_red=True still triggers danger stamp
        stocks_event = [
            {"market": "a-share", "code": "601398", "color": "r", "rating_status": "higher", "event_risk_red": True},
        ]
        row_evt, = build_site._build_ah_matrix_payload(
            [{"name": "工商银行", "a": "601398", "h": "01398.HK"}],
            stocks_event,
            kline_manifest=manifest,
            hkd_cny_mid=0.85583,
            fx_date="2026-12-03",
            as_of_date="2026-12-03",
        )
        self.assertEqual(row_evt["verdict_label"], "高危/事件警示")
        self.assertEqual(row_evt["verdict_tone"], "red")

    def test_ah_matrix_frozen_27_pair_fixture_and_guarded_live_invariant(self) -> None:
        # 1. Deterministic frozen 27-pair fixture (independent of morning/midday/evening live shift clocks)
        frozen_pairs = [
            (f"测试双地{i:02d}", f"60{1000 + i}", f"0{1000 + i}.HK", 10.0 + i * 0.5, 9.0 + i * 0.4)
            for i in range(1, 28)
        ]
        frozen_bms = [{"name": n, "a": a, "h": h} for n, a, h, _, _ in frozen_pairs]
        frozen_manifest = {
            "edition_id": "2026-12-03_1800",
            "catalog": [
                item
                for _, a, h, px_a, px_h in frozen_pairs
                for item in (
                    {"id": f"stk_{a}", "code": a, "market": "a-share", "currency": "CNY",
                     "stale": False, "latest_date": "2026-12-03", "latest_close": px_a, "provider": "tencent_newfqkline"},
                    {"id": f"stk_{h}", "code": h, "market": "hk-stock", "currency": "HKD",
                     "stale": False, "latest_date": "2026-12-03", "latest_close": px_h, "provider": "tencent_hkfqkline"},
                )
            ],
        }
        frozen_rows = build_site._build_ah_matrix_payload(
            frozen_bms,
            [],
            kline_manifest=frozen_manifest,
            hkd_cny_mid=0.85583,
            fx_date="2026-12-03",
            as_of_date="2026-12-03",
            as_of_cst="2026-12-03T18:00:00+08:00",
            edition_id="2026-12-03_1800",
        )
        self.assertEqual(len(frozen_rows), 27)
        self.assertTrue(all(r["ah_premium_pct"] is not None for r in frozen_rows))
        self.assertTrue(all(r.get("quote_tier") == "收盘核验" for r in frozen_rows))
        # Verify exact AH premium formula on pair 1 (601001 / 01001.HK): (10.5 / (9.4 * 0.85583) - 1) * 100
        pair1 = next(r for r in frozen_rows if r["a_code"] == "601001")
        expected_p1 = round((10.5 / (9.4 * 0.85583) - 1.0) * 100.0, 2)
        self.assertAlmostEqual(pair1["ah_premium_pct"], expected_p1, delta=0.1)

        # 2. Guarded live invariant check (safe across morning/midday/evening/holiday shifts)
        ms = json.loads((REPO_ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        km = json.loads((REPO_ROOT / "equity/state/klines/manifest.json").read_text(encoding="utf-8"))
        rates = ms["cross_market_linkages"]["rates_fx_chain"]
        bms = ms["cross_market_linkages"]["ah_premium_radar"]["benchmarks"]
        fx_date = rates.get("hkd_cny_mid_date") or rates.get("cfets_fixing_date")
        live_rows = build_site._build_ah_matrix_payload(
            bms,
            [],
            kline_manifest=km,
            hkd_cny_mid=rates.get("hkd_cny_mid"),
            fx_date=fx_date,
            as_of_date=ms["as_of_cst"][:10],
            as_of_cst=ms["as_of_cst"],
            edition_id=ms["edition_id"],
            calendar_overrides=ms.get("calendar_overrides"),
        )
        self.assertEqual(len(live_rows), len(bms))
        self.assertGreaterEqual(len(live_rows), 24)
        for row in live_rows:
            if row["ah_premium_pct"] is not None:
                self.assertTrue(row.get("quote_date"))
                self.assertIn(row.get("quote_tier"), ("收盘核验", "官方收件", "官方收盘", "双源核验", "盘中参考", "行情收件", None))

    def test_gold_locked_stock_never_renders_row_g_when_blocked_and_unlocks_on_green_light(self) -> None:
        # 1. Red-light locked (lower rating): never renders row-g / act-g
        for code in ("601899", "06181.HK", "02899.HK", "600547", "01929.HK", "NEM", "FCX"):
            st = {
                "market": "hk-stock" if code.endswith(".HK") else ("us-stock" if code.isalpha() else "a-share"),
                "market_label": "港股" if code.endswith(".HK") else ("美股" if code.isalpha() else "A 股"),
                "code": code,
                "name": f"黄金标的{code}",
                "sector": "黄金与贵金属",
                "price": "100.00 元",
                "valuation": "PE 12.0x",
                "color": "g",
                "rating_status": "lower",
                "rating_label": "估值低于同行",
                "summary": "测试",
                "report_url": "reports/a-share.html",
                "is_gold_exposed": True,
                "is_gold_locked": True,
                "gold_locked": True,
                "gold_new_buy_blocked": True,
                "display_color": "y",
            }
            html = build_site._render_static_screener_row(st)
            self.assertNotIn('class="row-g"', html)
            self.assertNotIn('act-g', html)
            self.assertIn('class="row-y"', html)
            self.assertIn("红灯锁", html)

        # 2. Pending gold stocks (NEM / FCX) MUST append '· 红灯锁' to pill when locked
        for code in ("NEM", "FCX"):
            st_pend = {
                "market": "us-stock", "market_label": "美股", "code": code,
                "name": f"矿业{code}", "sector": "Materials", "price": "$50.00",
                "valuation": "本交易日年度估值待核", "color": "y",
                "rating_status": "pending", "rating_label": "评级暂待核验 · 红灯锁",
                "summary": "测试", "report_url": "reports/us-stock.html",
                "is_gold_exposed": True, "is_gold_locked": True,
                "gold_locked": True, "gold_new_buy_blocked": True,
            }
            html_pend = build_site._render_static_screener_row(st_pend)
            self.assertIn("同业估值待核 · 红灯锁", html_pend)
            self.assertIn("黄金红灯停·新仓0%", html_pend)

        # 3. Green-Light Unlock: when gold_tier0_locked=False, gold stocks cleanly unlock across extract -> overlay -> screener_facts -> static HTML & JS!
        a_md = "## 附表二\n| 赛道 | 标的 | 价格 | 估值 | 诊断 |\n| --- | --- | --- | --- | --- |\n| 有色 | 紫金矿业 `601899` | 24.50 | 8.6x | 🟢 当下底座；锚 20.5–22.0 |\n"
        hk_md = "## 附表二\n| 赛道 | 标的 | 价格 | 估值 | 诊断 |\n| --- | --- | --- | --- | --- |\n| 有色 | 紫金矿业 `02899` | 22.10 | 7.8x | 🟢 当下底座；锚 20.0 |\n"
        us_md = "## 附表二\n| 赛道 | 标的 | 价格 | 估值 | 诊断 |\n| --- | --- | --- | --- | --- |\n| 矿业 | 纽蒙特 `NEM` | $99.95 | FWD PE 10.7x · 🟢 当下底座 | 存量稳拿 |\n"
        extracted = build_site.extract_all_stocks(a_md, hk_md, us_md, gold_tier0_locked=False)
        by_ext = {s["code"]: s for s in extracted}
        for gcode in ("601899", "02899.HK", "NEM"):
            self.assertTrue(by_ext[gcode]["is_gold_exposed"], gcode)
            self.assertFalse(by_ext[gcode]["is_gold_locked"], gcode)
            self.assertFalse(by_ext[gcode]["gold_locked"], gcode)
        zijin = by_ext["601899"]

        overlaid = build_site._overlay_fresher_dossier_on_stock(
            dict(zijin),
            {"action_etf": "🟢 当下底座：绿灯恢复分批观察。", "baseline_note": "12/03 官收 24.50 元", "updated_at": "2026-12-03"},
            "2026-12-01",
            gold_tier0_locked=False,
        )
        self.assertTrue(overlaid["is_gold_exposed"])
        self.assertFalse(overlaid["is_gold_locked"])
        self.assertEqual(overlaid["color"], "g")

        # screener_facts.apply with gold_new_buy_blocked=False allows unlocked gold stock to turn green ("g")
        day = "2026-12-03"
        gold_card = {
            "market": "a-share", "market_label": "A 股", "code": "601899", "name": "紫金矿业",
            "sector": "有色金属", "price": "24.50 元", "price_num": 24.50, "price_updated_at": day,
            "color": "b", "summary": "", "report_url": "reports/a-share.html",
            "is_gold_exposed": True, "is_gold_locked": False, "gold_locked": False, "gold_new_buy_blocked": False,
            "causal_eval": {"gold_locked": True},  # Even if stale causal_eval had gold_locked=True, explicit unlock wins
        }
        peers = [
            {"market": "a-share", "code": f"P{i}", "sector": "有色金属", "price_num": 10.0, "price_updated_at": day, "color": "b"}
            for i in range(1, 5)
        ]
        prices = {
            "a-share:601899": {
                "goal": day, "current": 24.50, "currency": "CNY", "price_status": "双源相符",
                "fiscal_pe": 6.0, "pe_status": "已按全年稀释收益复算",
                "annual_eps": {"source_url": "https://example.org/a.pdf", "period_end": "2025-12-31"},
            },
            **{
                f"a-share:P{i}": {
                    "goal": day, "current": 10.0, "currency": "CNY", "price_status": "双源相符",
                    "fiscal_pe": 16.0 + i, "pe_status": "已按全年稀释收益复算",
                    "annual_eps": {"source_url": "https://example.org/p.pdf", "period_end": "2025-12-31"},
                }
                for i in range(1, 5)
            },
        }
        screener_facts.apply([gold_card, *peers], prices, {}, "", gold_new_buy_blocked=False)
        self.assertEqual(gold_card["color"], "g")
        self.assertEqual(gold_card["rating_label"], "估值低于同行")
        self.assertFalse(gold_card.get("is_gold_locked"))
        html_unlocked = build_site._render_static_screener_row(gold_card)
        self.assertIn('class="row-g"', html_unlocked)
        self.assertIn('act-g', html_unlocked)
        self.assertNotIn("红灯锁", html_unlocked)
        self.assertNotIn("黄金红灯停", html_unlocked)

        # 4. Verify app.js parity for Green-Light unlock & Pending NEM/FCX lock pill via Node
        node = shutil.which("node")
        if node:
            src = APP_JS_PATH.read_text(encoding="utf-8")
            m_crypto_set = re.search(r"const CRYPTO_BANNED_CODES = [^\n]+;", src)
            m_crypto_fn = re.search(r"function isStockCryptoBanned\(st\)\s*\{[\s\S]*?\n    \}", src)
            m_gl = re.search(r"function isStockGoldLocked\(st\)[\s\S]*?function matchesPreset\(st, preset\)\s*\{[\s\S]*?\n    \}", src)
            m_badge = re.search(r"function stockRatingBadge\(st\)\s*\{[\s\S]*?\n    \}", src)
            self.assertIsNotNone(m_gl)
            self.assertIsNotNone(m_badge)
            js_stock = (
                "const isFiniteNum = (v) => typeof v === 'number' && Number.isFinite(v);\n"
                "const escHtml = (s) => String(s == null ? '' : s);\n"
                "const WatchlistStore = { has: () => false };\n"
                "const COLOR_MARK = { g: '●', y: '●', r: '●', b: '●' };\n"
                + (m_crypto_set.group(0) + "\n" if m_crypto_set else "")
                + (m_crypto_fn.group(0) + "\n" if m_crypto_fn else "")
                + m_gl.group(0) + "\n" + m_badge.group(0) + "\n"
                "const unlocked = { code:'601899', color:'g', rating_status:'lower', rating_label:'估值低于同行', is_gold_exposed:true, is_gold_locked:false, gold_locked:false, gold_new_buy_blocked:false, causal_eval:{gold_locked:true} };\n"
                "const nemPend = { code:'NEM', color:'y', rating_status:'pending', rating_label:'评级暂待核验 · 红灯锁', is_gold_exposed:true, is_gold_locked:true, gold_locked:true, gold_new_buy_blocked:true };\n"
                "console.log(JSON.stringify({\n"
                "  unlockedLocked: isStockGoldLocked(unlocked),\n"
                "  unlockedColor: effectiveStockColor(unlocked),\n"
                "  unlockedBase: matchesPreset(unlocked, 'base'),\n"
                "  unlockedBadge: stockRatingBadge(unlocked),\n"
                "  nemBadge: stockRatingBadge(nemPend),\n"
                "}));\n"
            )
            res_st = subprocess.run([node, "-e", js_stock], capture_output=True, text=True)
            self.assertEqual(res_st.returncode, 0, res_st.stderr)
            st_out = json.loads(res_st.stdout)
            self.assertFalse(st_out["unlockedLocked"])
            self.assertEqual(st_out["unlockedColor"], "g")
            self.assertTrue(st_out["unlockedBase"])
            self.assertNotIn("红灯锁", st_out["unlockedBadge"])
            self.assertIn("act-g", st_out["unlockedBadge"])
            self.assertIn("同业估值待核 · 红灯锁", st_out["nemBadge"])

    def test_usdjpy_2dp_formatting_in_bundle_and_portal(self) -> None:
        cutoff = "2026-12-02T13:18:00+08:00"
        payload = edition_data_bundle.parse_ecb_usdjpy_3d_evidence(SAMPLE_ECB_XML, cutoff, received_at=cutoff)
        self.assertEqual(payload["usdjpy_3d_change_display_pct"], round(payload["usdjpy_3d_change_pct"], 2))
        self.assertEqual(payload["usdjpy_3d_evidence"]["usdjpy_3d_change_exact_pct"], payload["usdjpy_3d_change_pct"])
        self.assertEqual(payload["usdjpy_3d_evidence"]["start"]["display_price"], round(payload["usdjpy_3d_evidence"]["start"]["price"], 2))
        self.assertEqual(payload["usdjpy_3d_evidence"]["end"]["display_price"], round(payload["usdjpy_3d_evidence"]["end"]["price"], 2))

        # Proof still passes market_risk_cards exact verification
        state = {"as_of_cst": cutoff, "cross_market_linkages": {"crisis_correlation_brake": {**payload, "usdjpy_3d_drop_brake_pct": -3.0}}}
        cond = market_risk_cards.conditions(state, {})["jpy"]
        self.assertIs(cond.reached, False)
        formatted = build_site._format_risk_card_observation("jpy", cond.observation)
        self.assertNotRegex(formatted, r"\d+\.\d{3,}")
        self.assertIn("+0.38%", formatted)


if __name__ == "__main__":
    unittest.main()

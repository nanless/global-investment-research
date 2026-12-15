#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase P3-C Frontend Tests:
- Node syntax checks for app.js & kline.js
- Mobile A11y typography (ZERO <12px / <0.75rem rules in app.css), touch targets (>=40px / 44px),
  wide-table sticky first-column ergonomics & contrast, strict descending media-query cascade,
  dead P3 selector removal & active P3 component classes
- Exact Node vs Python numerical parity (< 0.01% delta) & NaN/underflow hardening for ALL 5 household calculators:
  pension-eet, fund-ac, mortgage-tail, insurance-irr (bisection+Newton vs solve_irr), fx-deposit
- DOM wiring checks for all 5 calculators (incl. zero-input copy & cleared-input SSR default parity),
  pure-Chinese ETF nav_tier badges (zero Tier 0-3 leaks), reader/lab profile link gating,
  PWA sw.js nested registration & kline.js hygiene
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from scripts import lint_site
from scripts.models_v2 import non_equity_v2

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS_PATH = REPO_ROOT / "scripts" / "web_assets" / "app.js"
APP_CSS_PATH = REPO_ROOT / "scripts" / "web_assets" / "app.css"
KLINE_JS_PATH = REPO_ROOT / "scripts" / "web_assets" / "kline.js"

P3_REQUIRED_CSS_CLASSES: tuple[str, ...] = (
    "calc-card",
    "calc-grid",
    "calc-field",
    "calc-out",
    "calc-kpi-row",
    "calc-kpi",
    "calc-note",
    "calc-warn",
    "calc-ok",
    "nav-tier-badge",
    "nav-tier-1",
    "nav-tier-2",
    "nav-tier-3",
)

P3_REMOVED_DEAD_CSS_CLASSES: tuple[str, ...] = (
    "promotion-banner",
    "calc-hub-grid",
    "calc-hub-card",
    "etf-preset",
    "filter-btn",
)


def _extract_p3c_iife(app_js_src: str) -> str:
    marker = "/* ==========================================================================\n   Phase P3-C:"
    idx = app_js_src.find(marker)
    if idx == -1:
        raise AssertionError("Phase P3-C calculator block not found in app.js")
    return app_js_src[idx:]


def _run_node_json(js_code: str) -> object:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    proc = subprocess.run([node, "-e", js_code], capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"Node execution failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout)


class TestP3FrontendSyntaxAndHygiene(unittest.TestCase):
    def test_node_syntax_check_app_js_and_kline_js(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        for asset in (APP_JS_PATH, KLINE_JS_PATH):
            res = subprocess.run([node, "--check", str(asset)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{asset.name} syntax error:\n{res.stderr}")

    def test_kline_js_hygiene_and_mobile_ergonomics(self) -> None:
        src = KLINE_JS_PATH.read_text(encoding="utf-8")
        # Dead function panByBars removed
        self.assertNotIn("function panByBars(", src)
        # Hover volume readout uses market-aware formatting
        self.assertIn("fmtVol(b.v, hoverMkt)", src)
        # Active toolbar chips reflect aria-pressed for assistive tech
        self.assertIn('b.setAttribute("aria-pressed", String(isAct));', src)
        # Crypto read-only compliance guard intact
        self.assertIn("CRYPTO_ASSET_RE", src)
        self.assertIn("境内禁止开展虚拟货币相关业务", src)


class TestP3CssMobileA11yAndComponents(unittest.TestCase):
    def test_zero_font_size_below_12px_or_075rem_in_app_css(self) -> None:
        css = APP_CSS_PATH.read_text(encoding="utf-8")
        violations: list[tuple[int, str]] = []
        for lineno, line in enumerate(css.splitlines(), 1):
            for m in re.finditer(r"font-size\s*:\s*([^;}\n]+)", line, re.I):
                val = m.group(1).strip()
                for px in re.findall(r"(\d+(?:\.\d+)?)px", val):
                    if float(px) < 12.0:
                        violations.append((lineno, val))
                for rem in re.findall(r"(\d+(?:\.\d+)?)rem", val):
                    if float(rem) < 0.75:
                        violations.append((lineno, val))
        self.assertEqual(violations, [], f"Found font-size rules < 12px / < 0.75rem: {violations[:15]}")

    def test_p3_css_classes_touch_targets_cascade_and_wide_table_ergonomics(self) -> None:
        css = APP_CSS_PATH.read_text(encoding="utf-8")
        # Balanced braces
        self.assertEqual(css.count("{"), css.count("}"), "Unbalanced braces in app.css")

        declared = lint_site._extract_all_declared_css_classes(css)
        missing = [c for c in P3_REQUIRED_CSS_CLASSES if c not in declared]
        self.assertEqual(missing, [], f"Missing required P3 CSS classes: {missing}")

        # None of the 5 removed dead P3 CSS selectors may remain
        leaked_dead = [c for c in P3_REMOVED_DEAD_CSS_CLASSES if c in declared]
        self.assertEqual(leaked_dead, [], f"Dead P3 CSS selectors still present in app.css: {leaked_dead}")

        # Base interactive touch targets >= 40px on actually rendered .preset-pill & .filter-pill
        self.assertIn("preset-pill", declared)
        self.assertIn("filter-pill", declared)
        self.assertRegex(css, r"\.calc-field\s+input:not\(\[type=\"checkbox\"\]\)[\s\S]*?min-height:\s*40px")
        self.assertRegex(css, r"\.preset-pill\s*\{[^}]*min-height:\s*40px")
        self.assertRegex(css, r"\.filter-pill\s*\{[^}]*min-height:\s*40px")

        # Strict descending max-width media-query cascade & root #asset-news-index precedes @media (max-width: 40rem)
        cleaned = re.sub(r"/\*[\s\S]*?\*/", "", css)
        root_col_idx = cleaned.find("#asset-news-index .asset-identity-column { width: 12rem; }")
        mq_40rem_idx = cleaned.find("@media (max-width: 40rem)")
        self.assertGreater(root_col_idx, 0, "Missing root #asset-news-index .asset-identity-column rule")
        self.assertGreater(mq_40rem_idx, root_col_idx, "@media (max-width: 40rem) must appear after root 12rem rule")

        max_w_bps: list[tuple[float, str]] = []
        for m in re.finditer(r"@media\s*\(max-width:\s*(\d+(?:\.\d+)?)(px|rem)\)", cleaned):
            val, unit = float(m.group(1)), m.group(2)
            px_equiv = val * 16.0 if unit == "rem" else val
            max_w_bps.append((px_equiv, m.group(0)))
        self.assertGreater(len(max_w_bps), 10)
        for prev, curr in zip(max_w_bps, max_w_bps[1:]):
            self.assertGreaterEqual(
                prev[0], curr[0],
                f"Out-of-order max-width media query cascade: {prev[1]} ({prev[0]}px) before {curr[1]} ({curr[0]}px)",
            )

        # Mobile @media (max-width: 768px) touch targets >= 40px / 44px & sticky first-col table ergonomics + contrast
        m_768 = re.search(r"@media\s*\(max-width:\s*768px\)\s*\{([\s\S]*?)\n\}", css)
        self.assertIsNotNone(m_768, "Missing @media (max-width: 768px) block")
        mob768 = m_768.group(1)
        self.assertRegex(mob768, r"\.star-btn\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(mob768, r"\.star-btn\s*\{[^}]*min-width:\s*44px")
        self.assertRegex(mob768, r"\.ctrl-btn[\s\S]*?\.preset-pill[\s\S]*?\.filter-pill[\s\S]*?min-height:\s*44px")
        self.assertRegex(mob768, r"\.header-controls\s+\.ctrl-btn\s*\{[^}]*min-height:\s*40px")
        self.assertRegex(mob768, r"\.table-wrap\s+table[\s\S]*?position:\s*sticky;\s*left:\s*0;")
        # High-contrast override for light-header .factor-page / .market-report sticky thead th:first-child
        self.assertRegex(
            mob768,
            r":is\(\.factor-page,\s*\.market-report\)\s+\.table-wrap\s+table[\s\S]*?thead\s+th:first-child[\s\S]*?"
            r"background:\s*var\(--surface-subtle\);\s*color:\s*var\(--ink\);",
        )
        # Excessive 840px fixed min-width softened
        self.assertNotIn("min-width: 840px", css)

        # Verify zero same-context duplicate selector blocks
        self.assertEqual(len(re.findall(r"@media\s*\(max-width:\s*768px\)", cleaned)), 1)
        self.assertEqual(len(re.findall(r"@media\s*\(max-width:\s*640px\)", cleaned)), 1)
        self.assertEqual(len(re.findall(r"@media\s+print\b", cleaned)), 1)


class TestP3CalculatorsNodeVsPythonParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.p3_block = _extract_p3c_iife(APP_JS_PATH.read_text(encoding="utf-8"))

    def _eval_calc(self, body_js: str) -> object:
        script = (
            "const module = { exports: {} };\n"
            + self.p3_block
            + "\nconst calc = module.exports;\n"
            + body_js
        )
        return _run_node_json(script)

    def test_pension_eet_exact_parity_all_brackets_and_progressive_income(self) -> None:
        cases = [
            dict(marginal_tax_pct=b, years_to_retire=20, gross_return_pct=4.0, y_share_fee_saving_pct=0.0, annual_contrib_rmb=12000.0)
            for b in (0, 3, 10, 20, 25, 30, 35, 45)
        ] + [
            dict(marginal_tax_pct=b, years_to_retire=20, gross_return_pct=4.5, y_share_fee_saving_pct=0.30, annual_contrib_rmb=12000.0)
            for b in (0, 3, 10, 20, 45)
        ] + [
            dict(marginal_tax_pct=3, years_to_retire=20, gross_return_pct=4.0, y_share_fee_saving_pct=0.0, annual_contrib_rmb=12000.0, annual_taxable_income_rmb=30000.0),
            dict(marginal_tax_pct=3, years_to_retire=20, gross_return_pct=4.0, y_share_fee_saving_pct=0.0, annual_contrib_rmb=12000.0, annual_taxable_income_rmb=40000.0),
            dict(marginal_tax_pct=3, years_to_retire=20, gross_return_pct=4.0, y_share_fee_saving_pct=0.0, annual_contrib_rmb=12000.0, annual_taxable_income_rmb=200000.0),
        ]
        js_out = self._eval_calc(
            f"const cases = {json.dumps(cases)};\n"
            "console.log(JSON.stringify(cases.map(c => calc.pensionEetBenefit(c))));\n"
        )
        assert isinstance(js_out, list)
        for idx, (c, js_res) in enumerate(zip(cases, js_out)):
            py_res = non_equity_v2.pension_eet_benefit(**c)
            self.assertEqual(js_res["recommended"], py_res["recommended"], f"case {idx} {c}")
            self.assertEqual(js_res["tax_basis"], py_res["tax_basis"], f"case {idx}")
            for key in (
                "eff_bracket_pct",
                "annual_tax_saved_rmb",
                "effective_after_tax_cagr_pct",
                "pure_tax_arbitrage_advantage_pct",
                "optional_fee_saving_advantage_pct",
                "terminal_wealth_advantage_pct",
            ):
                self.assertAlmostEqual(
                    js_res[key], py_res[key], delta=0.01,
                    msg=f"pension_eet mismatch on {key} for case {idx}: js={js_res[key]} py={py_res[key]}",
                )
            # Explicitly verify 0% and 3% single-bracket scenarios are NEVER recommended
            if "annual_taxable_income_rmb" not in c and c["marginal_tax_pct"] in (0, 3):
                self.assertFalse(js_res["recommended"])
                self.assertLessEqual(js_res["pure_tax_arbitrage_advantage_pct"], 0.0)

    def test_fund_ac_exact_parity_2026_csrc_caps_and_1yr_cap(self) -> None:
        cases = [
            dict(fund_type="equity", cap_c_service_at_1yr=True),
            dict(fund_type="mixed", cap_c_service_at_1yr=True),
            dict(fund_type="bond", cap_c_service_at_1yr=True),
            dict(fund_type="equity", cap_c_service_at_1yr=False),
            dict(fund_type="equity", a_front_fee_pct=0.15, c_service_fee_pa_pct=0.40, cap_c_service_at_1yr=True),
            dict(fund_type="mixed", a_front_fee_pct=0.12, c_service_fee_pa_pct=0.20, cap_c_service_at_1yr=True),
            dict(fund_type="bond", a_front_fee_pct=0.08, c_service_fee_pa_pct=0.15, cap_c_service_at_1yr=True),
            dict(fund_type="equity", a_front_fee_pct=1.50, c_service_fee_pa_pct=0.60, cap_c_service_at_1yr=True),
            dict(fund_type="equity", a_front_fee_pct=0.0, c_service_fee_pa_pct=0.40, cap_c_service_at_1yr=True),
        ]
        js_out = self._eval_calc(
            f"const cases = {json.dumps(cases)};\n"
            "const extras = calc.fundAcBreakeven({fund_type: 'index_bond', a_redemp_fee_pct:0, c_redemp_fee_pct:0, hold_days: 730, amount_rmb: 100000, cap_c_service_at_1yr: true});\n"
            "console.log(JSON.stringify({list: cases.map(c => calc.fundAcBreakeven(c)), idxBond: extras}));\n"
        )
        assert isinstance(js_out, dict)
        for idx, (c, js_res) in enumerate(zip(cases, js_out["list"])):
            py_res = non_equity_v2.fund_ac_breakeven_days(**c)
            self.assertEqual(js_res["a_never_breaks_even_under_1yr_cap"], py_res["a_never_breaks_even_under_1yr_cap"], f"case {idx}")
            self.assertEqual(js_res["exceeds_2026_csrc_cap"], py_res["exceeds_2026_csrc_cap"], f"case {idx}")
            self.assertEqual(js_res["c_max_cumulative_fee_pct"], py_res["c_max_cumulative_fee_pct"], f"case {idx}")
            if py_res["breakeven_days"] is None:
                self.assertIsNone(js_res["breakeven_days"])
            else:
                self.assertAlmostEqual(js_res["breakeven_days"], py_res["breakeven_days"], delta=0.01)
            if py_res["linear_uncapped_breakeven_days"] is None:
                self.assertIsNone(js_res["linear_uncapped_breakeven_days"])
            else:
                self.assertAlmostEqual(js_res["linear_uncapped_breakeven_days"], py_res["linear_uncapped_breakeven_days"], delta=0.01)

        # Verify index_bond maps cleanly to 2026 bond cap (0.30% A / 0.20% C capped at 1yr => C cheaper at 730d)
        idx_bond = js_out["idxBond"]
        self.assertTrue(idx_bond["a_never_breaks_even_under_1yr_cap"])
        self.assertEqual(idx_bond["cheaper_share"], "C")
        self.assertAlmostEqual(idx_bond["a_fee_rmb"], 300.0, delta=0.01)
        self.assertAlmostEqual(idx_bond["c_fee_rmb"], 200.0, delta=0.01)

    def test_mortgage_tail_exact_parity_with_first_home_deduction(self) -> None:
        cases = [
            dict(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70, claim_first_mortgage_deduction=False, marginal_tax_pct=20.0, remaining_principal_rmb=500000.0),
            dict(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70, claim_first_mortgage_deduction=True, marginal_tax_pct=10.0, remaining_principal_rmb=500000.0),
            dict(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70, claim_first_mortgage_deduction=True, marginal_tax_pct=20.0, remaining_principal_rmb=100000.0),
            dict(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70, claim_first_mortgage_deduction=True, marginal_tax_pct=35.0, remaining_principal_rmb=120000.0),
            dict(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70, claim_first_mortgage_deduction=True, marginal_tax_pct=45.0, remaining_principal_rmb=150000.0),
            dict(mortgage_rate_pct=3.50, candidate_after_tax_yield_pct=2.00, claim_first_mortgage_deduction=True, marginal_tax_pct=0.0, remaining_principal_rmb=300000.0),
        ]
        js_out = self._eval_calc(
            f"const cases = {json.dumps(cases)};\n"
            "console.log(JSON.stringify(cases.map(c => calc.mortgagePrepayHurdle(c))));\n"
        )
        assert isinstance(js_out, list)
        for idx, (c, js_res) in enumerate(zip(cases, js_out)):
            py_res = non_equity_v2.mortgage_prepay_hurdle(**c)
            self.assertEqual(js_res["prefer_prepay"], py_res["prefer_prepay"], f"case {idx}")
            self.assertEqual(js_res["keep_small_tail_recommended"], py_res["keep_small_tail_recommended"], f"case {idx}")
            self.assertEqual(js_res["first_mortgage_monthly_deduction_rmb"], py_res["first_mortgage_monthly_deduction_rmb"])
            for key in (
                "mortgage_hurdle_pct",
                "effective_mortgage_hurdle_pct",
                "spread_vs_mortgage_bp",
                "annual_iit_tax_saving_rmb",
                "deduction_rate_offset_pct",
                "keep_small_tail_zero_cost_principal_rmb",
            ):
                self.assertAlmostEqual(
                    js_res[key], py_res[key], delta=0.01,
                    msg=f"mortgage_tail mismatch on {key} case {idx}: js={js_res[key]} py={py_res[key]}",
                )

    def test_insurance_irr_pure_js_solver_exact_parity_with_non_equity_v2_solve_irr(self) -> None:
        scenarios = [
            dict(annual_premium_rmb=50000, pay_years=5, hold_years=20, surrender_value_rmb=380000, realize_pct=100),
            dict(annual_premium_rmb=50000, pay_years=5, hold_years=20, surrender_value_rmb=380000, realize_pct=60),
            dict(annual_premium_rmb=50000, pay_years=5, hold_years=20, surrender_value_rmb=380000, realize_pct=0),
            dict(annual_premium_rmb=100000, pay_years=10, hold_years=30, surrender_value_rmb=1850000, realize_pct=80),
            dict(annual_premium_rmb=30000, pay_years=3, hold_years=10, surrender_value_rmb=125000, realize_pct=50, guaranteed_surrender_rmb=105000),
            # Early surrender loss (negative IRR!)
            dict(annual_premium_rmb=50000, pay_years=5, hold_years=3, surrender_value_rmb=105000, realize_pct=100),
        ]
        extra_cfs = [
            [-100.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0],
            [-10000.0, -10000.0, -10000.0, 0.0, 0.0, 38000.0],
        ]
        js_out = self._eval_calc(
            f"const sc = {json.dumps(scenarios)};\n"
            f"const extra = {json.dumps(extra_cfs)};\n"
            "console.log(JSON.stringify({\n"
            "  ins: sc.map(c => calc.insuranceIrr(c)),\n"
            "  rawIrr: extra.map(cf => calc.solveIrr(cf)),\n"
            "}));\n"
        )
        assert isinstance(js_out, dict)
        for idx, (sc, js_res) in enumerate(zip(scenarios, js_out["ins"])):
            if sc["realize_pct"] != 100 and "guaranteed_surrender_rmb" not in sc:
                self.assertEqual(js_res["status"], "missing_guarantee")
                self.assertIsNone(js_res["true_irr_pct"])
                continue
            py_irr = non_equity_v2.solve_irr(js_res["cashflows"])
            self.assertIsNotNone(py_irr, f"Python solve_irr returned None for scenario {idx}")
            assert py_irr is not None
            py_irr_pct = py_irr * 100.0
            self.assertAlmostEqual(
                js_res["true_irr_pct"], py_irr_pct, delta=0.01,
                msg=f"insurance_irr delta >= 0.01% for scenario {idx}: js={js_res['true_irr_pct']}% py={py_irr_pct:.5f}%",
            )
        # Early surrender scenario must flag principal loss & negative IRR
        self.assertTrue(js_out["ins"][-1]["principal_loss"])
        self.assertLess(js_out["ins"][-1]["true_irr_pct"], 0.0)
        self.assertIsNone(js_out["ins"][2]["principal_loss"])

        for idx, (cf, js_irr) in enumerate(zip(extra_cfs, js_out["rawIrr"])):
            py_irr = non_equity_v2.solve_irr(cf)
            assert py_irr is not None
            self.assertAlmostEqual(js_irr * 100.0, py_irr * 100.0, delta=0.001, msg=f"rawIrr case {idx}")

    def test_fx_deposit_breakeven_exact_closed_form_parity(self) -> None:
        scenarios = [
            dict(fx_rate_pct=4.20, rmb_rate_pct=1.50, spread_pct=0.40, years=1.0),
            dict(fx_rate_pct=4.20, rmb_rate_pct=1.50, spread_pct=0.40, years=2.0),
            dict(fx_rate_pct=4.80, rmb_rate_pct=1.35, spread_pct=0.50, years=3.0),
            dict(fx_rate_pct=1.60, rmb_rate_pct=1.50, spread_pct=0.40, years=1.0),  # spread wipes out gain!
            dict(fx_rate_pct=3.00, rmb_rate_pct=1.50, spread_pct=0.00, years=1.0),
        ]
        js_out = self._eval_calc(
            f"const sc = {json.dumps(scenarios)};\n"
            "console.log(JSON.stringify(sc.map(c => calc.fxDepositBreakeven(c))));\n"
        )
        assert isinstance(js_out, list)
        for idx, (sc, js_res) in enumerate(zip(scenarios, js_out)):
            r_fx = sc["fx_rate_pct"] / 100.0
            r_rmb = sc["rmb_rate_pct"] / 100.0
            sp = sc["spread_pct"] / 100.0
            yrs = sc["years"]
            rmb_f = (1.0 + r_rmb) ** yrs
            fx_f = (1.0 - sp) * ((1.0 + r_fx) ** yrs)
            d_cum_pct = (1.0 - rmb_f / fx_f) * 100.0
            d_ann_pct = (1.0 - (rmb_f / fx_f) ** (1.0 / yrs)) * 100.0
            flat_cagr_pct = (fx_f ** (1.0 / yrs) - 1.0) * 100.0

            self.assertAlmostEqual(js_res["breakeven_cum_depreciation_pct"], d_cum_pct, delta=0.01, msg=f"case {idx}")
            self.assertAlmostEqual(js_res["breakeven_ann_depreciation_pct"], d_ann_pct, delta=0.01, msg=f"case {idx}")
            self.assertAlmostEqual(js_res["flat_fx_net_cagr_pct"], flat_cagr_pct, delta=0.01, msg=f"case {idx}")
            # Verify exact tie identity: fx_f * (1 - d_cum) == rmb_f
            tied = fx_f * (1.0 - js_res["breakeven_cum_depreciation_pct"] / 100.0)
            self.assertAlmostEqual(tied, rmb_f, delta=1e-4, msg=f"breakeven tie failed for case {idx}")

        # Case 3 (1.60% vs 1.50% @ 0.40% spread): negative breakeven, does NOT beat RMB at flat FX
        self.assertLess(js_out[3]["breakeven_cum_depreciation_pct"], 0.0)
        self.assertFalse(js_out[3]["fx_beats_rmb_at_flat"])

    def test_calculator_math_hardening_nan_spread_100_and_solve_irr_underflow(self) -> None:
        js_out = self._eval_calc(
            "const out = {\n"
            "  insNaN: calc.insuranceIrr({ hold_years: NaN, pay_years: Infinity, annual_premium_rmb: 'bad', surrender_value_rmb: NaN, realize_pct: NaN }),\n"
            "  facNaN: calc.fundAcBreakeven({ hold_days: NaN, amount_rmb: 'oops', a_front_fee_pct: Infinity, c_service_fee_pa_pct: NaN }),\n"
            "  peetNaN: calc.pensionEetBenefit({ marginal_tax_pct: NaN, years_to_retire: Infinity, gross_return_pct: 'x', y_share_fee_saving_pct: NaN, annual_contrib_rmb: NaN }),\n"
            "  mtNaN: calc.mortgagePrepayHurdle({ mortgage_rate_pct: NaN, candidate_after_tax_yield_pct: Infinity, marginal_tax_pct: 'bad', remaining_principal_rmb: NaN, claim_first_mortgage_deduction: true }),\n"
            "  fxdNaN: calc.fxDepositBreakeven({ fx_rate_pct: NaN, rmb_rate_pct: Infinity, spread_pct: 'bad', years: NaN }),\n"
            "  fxd100: calc.fxDepositBreakeven({ fx_rate_pct: 4.2, rmb_rate_pct: 1.65, spread_pct: 100, years: 1 }),\n"
            "  irrUnderflow: calc.solveIrr([-1, ...Array(300).fill(0), 1, -1]),\n"
            "};\n"
            "console.log(JSON.stringify(out));\n"
        )
        assert isinstance(js_out, dict)
        # insuranceIrr({ hold_years: NaN }) & fundAcBreakeven({ hold_days: NaN }) return finite outputs without RangeError
        self.assertEqual(js_out["insNaN"]["hold_years"], 20)
        self.assertIsNotNone(js_out["insNaN"]["true_irr_pct"])
        self.assertEqual(js_out["facNaN"]["hold_days"], 365)
        self.assertEqual(js_out["facNaN"]["amount_rmb"], 100000)
        # Zero NaN/None leak on numeric summary fields across all 5 NaN-injected calls
        for key in ("insNaN", "facNaN", "peetNaN", "mtNaN", "fxdNaN"):
            serialized = json.dumps(js_out[key])
            self.assertNotIn("NaN", serialized, f"NaN leaked in {key}: {serialized}")
        self.assertIsNotNone(js_out["peetNaN"]["taxable_fv_rmb"])
        self.assertIsNotNone(js_out["mtNaN"]["effective_mortgage_hurdle_pct"])
        self.assertIsNotNone(js_out["fxdNaN"]["breakeven_cum_depreciation_pct"])
        # fxDepositBreakeven spread_pct=100 parity with household_calculators.py:218
        self.assertEqual(js_out["fxd100"]["breakeven_cum_depreciation_pct"], -100)
        self.assertEqual(js_out["fxd100"]["spread_pct"], 100)
        self.assertFalse(js_out["fxd100"]["fx_beats_rmb_at_flat"])
        # solveIrr extreme underflow (Infinity - Infinity = NaN) returns null rather than bogus 5.0
        self.assertIsNone(js_out["irrUnderflow"])


class TestP3DomHooksNavTierAndPwaRegistration(unittest.TestCase):
    def test_all_5_calculator_dom_hooks_nav_tier_badge_and_pwa_nested_sw_resolution(self) -> None:
        app_src = APP_JS_PATH.read_text(encoding="utf-8")
        p3_block = _extract_p3c_iife(app_src)
        m_esc = re.search(r"function escHtml\(s\)\s*\{[\s\S]*?\n  \}", app_src)
        m_nav = re.search(r"function renderNavTierBadge\(it\)\s*\{[\s\S]*?\n  \}", app_src)
        self.assertIsNotNone(m_esc, "escHtml missing from app.js")
        self.assertIsNotNone(m_nav, "renderNavTierBadge missing from app.js")

        # Zero Tier 0 / Tier 1 / Tier 2 / Tier 3 strings anywhere in app.js
        for forbidden in ("Tier 0", "Tier 1", "Tier 2", "Tier 3"):
            self.assertNotIn(forbidden, app_src, f"Forbidden internal label {forbidden!r} found in app.js")
        self.assertIsNone(
            re.search(r"\bTier\s*[0-3]\b", app_src, re.IGNORECASE),
            "app.js must not contain any Tier 0-3 runtime copy",
        )

        # Verify dynamic ETF table rows and mobile cards call renderNavTierBadge
        self.assertGreaterEqual(app_src.count("renderNavTierBadge(it)"), 3)

        js_harness = (
            "const makeField = (v, extra) => Object.assign({ value: String(v), getAttribute: () => null, addEventListener: () => {} }, extra || {});\n"
            "const makeBox = (map) => ({ getAttribute: () => null, querySelector: (sel) => map[sel] || null });\n"
            "const boxes = {\n"
            "  '[data-calc=\"pension-eet\"]': [\n"
            "    makeBox({\n"
            "      '[data-peet-bracket]': makeField('3', { tagName: 'SELECT' }),\n"
            "      '[data-peet-contrib]': makeField('12000'),\n"
            "      '[data-peet-years]': makeField('20'),\n"
            "      '[data-peet-ret]': makeField('4.0'),\n"
            "      '[data-peet-ysave]': makeField('0'),\n"
            "      '[data-peet-out]': { innerHTML: '' },\n"
            "    }),\n"
            "    makeBox({\n"
            "      '[data-peet-bracket]': makeField('20', { tagName: 'SELECT' }),\n"
            "      '[data-peet-contrib]': makeField('0'),\n"
            "      '[data-peet-years]': makeField('20'),\n"
            "      '[data-peet-ret]': makeField('4.0'),\n"
            "      '[data-peet-ysave]': makeField('0'),\n"
            "      '[data-peet-out]': { innerHTML: '' },\n"
            "    }),\n"
            "    makeBox({\n"
            "      '[data-peet-bracket]': makeField('', { tagName: 'SELECT' }),\n"
            "      '[data-peet-contrib]': makeField(''),\n"
            "      '[data-peet-years]': makeField(''),\n"
            "      '[data-peet-ret]': makeField(''),\n"
            "      '[data-peet-ysave]': makeField(''),\n"
            "      '[data-peet-out]': { innerHTML: '' },\n"
            "    }),\n"
            "  ],\n"
            "  '[data-calc=\"fund-ac\"]': [makeBox({\n"
            "    '[data-fac-type]': makeField('equity', { tagName: 'SELECT' }),\n"
            "    '[data-fac-afront]': makeField('0.80'),\n"
            "    '[data-fac-cserv]': makeField('0.40'),\n"
            "    '[data-fac-days]': makeField('730'),\n"
            "    '[data-fac-amount]': makeField('100000'),\n"
            "    '[data-fac-cap1y]': { type: 'checkbox', checked: true, addEventListener: () => {} },\n"
            "    '[data-fac-out]': { innerHTML: '' },\n"
            "  })],\n"
            "  '[data-calc=\"mortgage-tail\"]': [\n"
            "    makeBox({\n"
            "      '[data-mt-rate]': makeField('3.20'),\n"
            "      '[data-mt-principal]': makeField('100000'),\n"
            "      '[data-mt-bracket]': makeField('20', { tagName: 'SELECT' }),\n"
            "      '[data-mt-firsthome]': { type: 'checkbox', checked: true, addEventListener: () => {} },\n"
            "      '[data-mt-out]': { innerHTML: '' },\n"
            "    }),\n"
            "    makeBox({\n"
            "      '[data-mt-rate]': makeField('3.05'),\n"
            "      '[data-mt-principal]': makeField('0'),\n"
            "      '[data-mt-bracket]': makeField('20', { tagName: 'SELECT' }),\n"
            "      '[data-mt-firsthome]': { type: 'checkbox', checked: true, addEventListener: () => {} },\n"
            "      '[data-mt-out]': { innerHTML: '' },\n"
            "    }),\n"
            "    makeBox({\n"
            "      '[data-mt-rate]': makeField(''),\n"
            "      '[data-mt-principal]': makeField(''),\n"
            "      '[data-mt-bracket]': makeField(''),\n"
            "      '[data-mt-firsthome]': { type: 'checkbox', checked: true, addEventListener: () => {} },\n"
            "      '[data-mt-out]': { innerHTML: '' },\n"
            "    }),\n"
            "  ],\n"
            "  '[data-calc=\"insurance-irr\"]': [\n"
            "    makeBox({\n"
            "      '[data-ins-annual]': makeField('50000'),\n"
            "      '[data-ins-payyears]': makeField('5'),\n"
            "      '[data-ins-holdyears]': makeField('20'),\n"
            "      '[data-ins-surrender]': makeField('380000'),\n"
            "      '[data-ins-realize]': makeField('60'),\n"
            "      '[data-ins-out]': { innerHTML: '' },\n"
            "    }),\n"
            "    makeBox({\n"
            "      '[data-ins-annual]': makeField(''),\n"
            "      '[data-ins-payyears]': makeField(''),\n"
            "      '[data-ins-holdyears]': makeField(''),\n"
            "      '[data-ins-surrender]': makeField(''),\n"
            "      '[data-ins-realize]': makeField(''),\n"
            "      '[data-ins-out]': { innerHTML: '' },\n"
            "    }),\n"
            "  ],\n"
            "  '[data-calc=\"fx-deposit\"]': [\n"
            "    makeBox({\n"
            "      '[data-fxd-fxrate]': makeField('4.20'),\n"
            "      '[data-fxd-rmbrate]': makeField('1.50'),\n"
            "      '[data-fxd-spread]': makeField('0.40'),\n"
            "      '[data-fxd-years]': makeField('1'),\n"
            "      '[data-fxd-out]': { innerHTML: '' },\n"
            "    }),\n"
            "    makeBox({\n"
            "      '[data-fxd-fxrate]': makeField(''),\n"
            "      '[data-fxd-rmbrate]': makeField(''),\n"
            "      '[data-fxd-spread]': makeField(''),\n"
            "      '[data-fxd-years]': makeField(''),\n"
            "      '[data-fxd-out]': { innerHTML: '' },\n"
            "    }),\n"
            "  ],\n"
            "};\n"
            "const swCalls = [];\n"
            "Object.defineProperty(globalThis, 'navigator', { value: { serviceWorker: { register: (u, o) => { swCalls.push({ u, scope: o && o.scope }); return Promise.resolve(); } } }, configurable: true });\n"
            "global.window = { location: { protocol: 'https:', hostname: 'example.github.io', href: 'https://example.github.io/gir/channels/bonds.html' }, addEventListener: () => {} };\n"
            "global.document = {\n"
            "  readyState: 'complete',\n"
            "  body: { getAttribute: (k) => k === 'data-base-prefix' ? '../' : (k === 'data-site-profile' ? 'reader' : null) },\n"
            "  querySelectorAll: (sel) => boxes[sel] || [],\n"
            "  querySelector: (sel) => sel === 'link[rel=\"manifest\"]' ? { getAttribute: () => '../manifest.webmanifest' } : null,\n"
            "};\n"
            + m_esc.group(0) + "\n"
            + m_nav.group(0) + "\n"
            + p3_block + "\n"
            "// Also test localhost daily nested page & insecure http/file no-op\n"
            "global.window.location = { protocol: 'http:', hostname: 'localhost', href: 'http://localhost:8000/daily/gold-latest.html' };\n"
            "global.window.GIRCalculators.registerPwaServiceWorker();\n"
            "global.window.location = { protocol: 'http:', hostname: 'example.com', href: 'http://example.com/index.html' };\n"
            "global.window.GIRCalculators.registerPwaServiceWorker();\n"
            "global.window.location = { protocol: 'file:', hostname: '', href: 'file:///tmp/index.html' };\n"
            "global.window.GIRCalculators.registerPwaServiceWorker();\n"
            "const navBadges = {\n"
            "  t1: renderNavTierBadge({ nav_tier: 1 }),\n"
            "  t2: renderNavTierBadge({ nav_tier: 'tier_2', nav_tier_title: 'T-1官方净值回执' }),\n"
            "  t3: renderNavTierBadge({ nav_tier: 'pending' }),\n"
            "  t1Custom: renderNavTierBadge({ nav_tier: 'tier_1', nav_tier_label: '一级 · 交易所官净', nav_tier_title: '同日官方净值已核' }),\n"
            "  t1Sanitized: renderNavTierBadge({ nav_tier: 'tier_1', nav_tier_label: 'Tier 1 · leaked', nav_tier_title: 'Tier 1 detail' }),\n"
            "  none: renderNavTierBadge({}),\n"
            "};\n"
            "console.log(JSON.stringify({\n"
            "  peet: boxes['[data-calc=\"pension-eet\"]'][0].querySelector('[data-peet-out]').innerHTML,\n"
            "  peetZero: boxes['[data-calc=\"pension-eet\"]'][1].querySelector('[data-peet-out]').innerHTML,\n"
            "  peetCleared: boxes['[data-calc=\"pension-eet\"]'][2].querySelector('[data-peet-out]').innerHTML,\n"
            "  fac: boxes['[data-calc=\"fund-ac\"]'][0].querySelector('[data-fac-out]').innerHTML,\n"
            "  mt: boxes['[data-calc=\"mortgage-tail\"]'][0].querySelector('[data-mt-out]').innerHTML,\n"
            "  mtZero: boxes['[data-calc=\"mortgage-tail\"]'][1].querySelector('[data-mt-out]').innerHTML,\n"
            "  mtCleared: boxes['[data-calc=\"mortgage-tail\"]'][2].querySelector('[data-mt-out]').innerHTML,\n"
            "  ins: boxes['[data-calc=\"insurance-irr\"]'][0].querySelector('[data-ins-out]').innerHTML,\n"
            "  insCleared: boxes['[data-calc=\"insurance-irr\"]'][1].querySelector('[data-ins-out]').innerHTML,\n"
            "  fxd: boxes['[data-calc=\"fx-deposit\"]'][0].querySelector('[data-fxd-out]').innerHTML,\n"
            "  fxdCleared: boxes['[data-calc=\"fx-deposit\"]'][1].querySelector('[data-fxd-out]').innerHTML,\n"
            "  swCalls,\n"
            "  navBadges,\n"
            "}));\n"
        )
        out = _run_node_json(js_harness)
        assert isinstance(out, dict)

        # 1. All 5 calculator outputs populated with proper P3 CSS classes & verdicts
        self.assertIn("calc-warn", out["peet"])
        self.assertIn("0% / 3%", out["peet"])
        # Zero-input pension-eet shows explicit positive-input guidance, NOT 0%/3% tax blame
        self.assertIn("缴存金额或距退休年数为 0", out["peetZero"])
        self.assertNotIn("0% / 3%", out["peetZero"])
        # Cleared-input fallbacks align with household_calculators.py SSR defaults
        self.assertIn("20%", out["peetCleared"])
        self.assertIn("calc-ok", out["peetCleared"])
        self.assertIn("calc-ok", out["fac"])
        self.assertIn("永不反超", out["fac"])
        self.assertIn("部分偿还节省现值", out["mt"])
        self.assertIn("0.80%", out["mt"])
        # Zero-principal mortgage-tail shows explicit zero-principal message, NOT "部分提前还贷 + 留小尾款"
        self.assertIn("当前剩余本金为 0 元", out["mtZero"])
        self.assertNotIn("部分提前还贷 + 留小尾款", out["mtZero"])
        # Cleared mortgage-tail defaults to 3.05% / 800000 -> effective hurdle 2.75%
        self.assertIn("3.05%", out["mtCleared"])
        self.assertIn("2.75%", out["mtCleared"])
        self.assertIn("calc-kpi-row", out["ins"])
        # Cleared insurance-irr defaults to surrender=360000
        self.assertIn("¥360,000", out["insCleared"])
        self.assertIn("calc-ok", out["fxd"])
        self.assertIn("2.20%", out["fxd"])
        # Cleared fx-deposit defaults to rmb_rate=1.65% -> 2.06% breakeven
        self.assertIn("2.06%", out["fxdCleared"])

        # 2. Honest pure-Chinese nav_tier badges (matching build_site.py:530-538, ZERO Tier 0-3 leaks)
        self.assertEqual(
            out["navBadges"]["t1"],
            '<span class="nav-tier-badge nav-tier-1" data-nav-tier="tier_1" title="一级 · 同日官净">一级 · 同日官净</span>',
        )
        self.assertEqual(
            out["navBadges"]["t2"],
            '<span class="nav-tier-badge nav-tier-2" data-nav-tier="tier_2" title="T-1官方净值回执">二级 · 历史官净</span>',
        )
        self.assertEqual(
            out["navBadges"]["t3"],
            '<span class="nav-tier-badge nav-tier-3" data-nav-tier="tier_3" title="三级 · 净值待核">三级 · 净值待核</span>',
        )
        self.assertEqual(
            out["navBadges"]["t1Custom"],
            '<span class="nav-tier-badge nav-tier-1" data-nav-tier="tier_1" title="同日官方净值已核">一级 · 交易所官净</span>',
        )
        self.assertEqual(
            out["navBadges"]["t1Sanitized"],
            '<span class="nav-tier-badge nav-tier-1" data-nav-tier="tier_1" title="一级 · 同日官净">一级 · 同日官净</span>',
        )
        self.assertEqual(out["navBadges"]["none"], "")
        for badge_key, badge_html in out["navBadges"].items():
            visible = re.sub(r"<[^>]+>", "", badge_html)
            self.assertIsNone(
                re.search(r"\bTier\s*[0-3]\b", visible, re.IGNORECASE),
                f"nav_tier badge {badge_key} leaked Tier label: {badge_html}",
            )

        # 3. PWA Service Worker registers root sw.js cleanly from nested https & localhost pages, ignores http/file
        self.assertEqual(len(out["swCalls"]), 2)
        self.assertEqual(out["swCalls"][0]["u"], "https://example.github.io/gir/sw.js")
        self.assertEqual(out["swCalls"][0]["scope"], "https://example.github.io/gir/")
        self.assertEqual(out["swCalls"][1]["u"], "http://localhost:8000/sw.js")
        self.assertEqual(out["swCalls"][1]["scope"], "http://localhost:8000/")

    def test_reader_profile_gates_all_lab_page_links_in_app_js(self) -> None:
        app_src = APP_JS_PATH.read_text(encoding="utf-8")
        m_esc = re.search(r"function escHtml\(s\)\s*\{[\s\S]*?\n  \}", app_src)
        m_lab = re.search(r"function isLabSiteProfile\(\)\s*\{[\s\S]*?\n  \}", app_src)
        m_ev = re.search(r"function assetEvidenceLink\(identifier, basePrefix\)\s*\{[\s\S]*?\n  \}", app_src)
        self.assertIsNotNone(m_esc)
        self.assertIsNotNone(m_lab)
        self.assertIsNotNone(m_ev)

        js_out = _run_node_json(
            m_esc.group(0) + "\n"
            + m_lab.group(0) + "\n"
            + m_ev.group(0) + "\n"
            "global.document = { body: { getAttribute: (k) => k === 'data-site-profile' ? 'reader' : null } };\n"
            "const readerProfile = isLabSiteProfile();\n"
            "const readerLink = assetEvidenceLink('stock:600519', '../');\n"
            "global.document = { body: { getAttribute: () => null } };\n"
            "const unsetProfile = isLabSiteProfile();\n"
            "const unsetLink = assetEvidenceLink('stock:600519', '');\n"
            "global.document = { body: { getAttribute: (k) => k === 'data-site-profile' ? 'lab' : null } };\n"
            "const labProfile = isLabSiteProfile();\n"
            "const labLink = assetEvidenceLink('stock:600519', '../');\n"
            "console.log(JSON.stringify({ readerProfile, readerLink, unsetProfile, unsetLink, labProfile, labLink }));\n"
        )
        assert isinstance(js_out, dict)
        self.assertFalse(js_out["readerProfile"])
        self.assertEqual(js_out["readerLink"], "")
        self.assertFalse(js_out["unsetProfile"])
        self.assertEqual(js_out["unsetLink"], "")
        self.assertTrue(js_out["labProfile"])
        self.assertIn("../asset-news.html?asset_id=stock%3A600519#asset-news-index", js_out["labLink"])

        # Verify modal CTAs for equity-accuracy.html and non-equity-research.html are explicitly gated on isLabSiteProfile()
        self.assertRegex(
            app_src,
            r"isLabSiteProfile\(\)\s*\?\s*'<a class=\"btn btn-sm\" href=\"equity-accuracy\.html\?stock=",
        )
        self.assertRegex(
            app_src,
            r"isLabSiteProfile\(\)\s*&&\s*it\.asset_class\s*&&\s*it\.asset_class\s*!==\s*\"equity\"\s*\?\s*'<a class=\"btn btn-sm\" href=\"'\s*\+\s*escHtml\(basePrefix\s*\+\s*\"non-equity-research\.html\?fund=",
        )
        # Ensure zero standalone references to equity-research.html exist in app.js
        self.assertIsNone(re.search(r"(?<![A-Za-z0-9_-])equity-research\.html", app_src))

    def test_p3b_household_calculators_html_classes_and_exact_js_parity(self) -> None:
        from scripts.site_builder import household_calculators as hc

        css_classes = lint_site._extract_all_declared_css_classes(APP_CSS_PATH.read_text(encoding="utf-8"))
        hub_html = hc.render_guide_calculators_hub()
        used = {c for attr in re.findall(r'class="([^"]+)"', hub_html) for c in attr.split()}
        missing = sorted(used - css_classes)
        self.assertEqual(missing, [], f"household_calculators.py used undeclared CSS classes: {missing}")

        p3_block = _extract_p3c_iife(APP_JS_PATH.read_text(encoding="utf-8"))
        js = _run_node_json(
            "const module = { exports: {} };\n"
            + p3_block
            + "\nconst c = module.exports;\n"
            "console.log(JSON.stringify({\n"
            "  peet: c.pensionEetBenefit({marginal_tax_pct: 20, annual_contrib_rmb: 12000, years_to_retire: 20, gross_return_pct: 4.0, y_share_fee_saving_pct: 0.0}),\n"
            "  fac: c.fundAcBreakeven({fund_type: 'equity', a_front_fee_pct: 0.80, c_service_fee_pa_pct: 0.40, hold_days: 365, amount_rmb: 100000, cap_c_service_at_1yr: true}),\n"
            "  mt: c.mortgagePrepayHurdle({mortgage_rate_pct: 3.05, remaining_principal_rmb: 800000, marginal_tax_pct: 20, claim_first_mortgage_deduction: true, candidate_after_tax_yield_pct: 1.70}),\n"
            "  ins: c.insuranceIrr({annual_premium_rmb: 50000, pay_years: 5, hold_years: 20, surrender_value_rmb: 360000, realize_pct: 60}),\n"
            "  fxd: c.fxDepositBreakeven({fx_rate_pct: 4.20, rmb_rate_pct: 1.65, spread_pct: 0.40, years: 1.0}),\n"
            "}));\n"
        )
        assert isinstance(js, dict)
        py_peet = hc.compute_pension_eet()
        py_fac = hc.compute_fund_ac()
        py_mt = hc.compute_mortgage_tail()
        py_ins = hc.compute_insurance_irr(realize_pct=60.0)
        py_fxd = hc.compute_fx_deposit()
        self.assertAlmostEqual(js["peet"]["pure_tax_arbitrage_advantage_pct"], py_peet["pure_tax_arbitrage_advantage_pct"], delta=0.01)
        self.assertAlmostEqual(js["peet"]["effective_after_tax_cagr_pct"], py_peet["effective_after_tax_cagr_pct"], delta=0.01)
        self.assertAlmostEqual(js["fac"]["c_fee_rmb"], py_fac["c_fee_rmb"], delta=0.01)
        self.assertEqual(js["fac"]["cheaper_share"], py_fac["cheaper_share"])
        self.assertAlmostEqual(js["mt"]["effective_mortgage_hurdle_pct"], py_mt["effective_mortgage_hurdle_pct"], delta=0.01)
        self.assertAlmostEqual(js["mt"]["keep_small_tail_zero_cost_principal_rmb"], py_mt["keep_small_tail_zero_cost_principal_rmb"], delta=0.01)
        self.assertAlmostEqual(js["ins"]["true_irr_pct"], py_ins["true_irr_pct"], delta=0.01)
        self.assertAlmostEqual(js["fxd"]["breakeven_cum_depreciation_pct"], py_fxd["breakeven_cum_depreciation_pct"], delta=0.01)


if __name__ == "__main__":
    unittest.main()

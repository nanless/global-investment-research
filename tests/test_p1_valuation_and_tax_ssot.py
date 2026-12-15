"""Unit & integration tests for Phase P1-B: Single Tax SSOT, Valuation Engine & Fundamentals SSOT."""

from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_fundamentals_ssot as builder  # noqa: E402
from gir_core import gold_authorization, json_io, tax_rules  # noqa: E402
from models_v2 import hk_factor_graph  # noqa: E402
from valuation import engine as val_engine  # noqa: E402


class TestTaxRulesSSOT(unittest.TestCase):
    """Verify zero cross-file tax contradictions across all markets and instruments."""

    def test_china_20250808_bond_vat_matrix_and_dynamic_maturing_share(self) -> None:
        self.assertEqual(tax_rules.BOND_VAT_EFFECTIVE_DATE, "2025-08-08")
        self.assertAlmostEqual(tax_rules.AM_PRODUCT_SIMPLIFIED_VAT_RATE, 3.0 / 103.0, places=9)
        self.assertAlmostEqual(tax_rules.BANK_PROP_DESK_VAT_RATE, 0.06, places=9)

        # Dead unused constants removed
        for removed in ("BOND_VAT_EFFECTIVE_ISO", "RETAIL_DIRECT_CORP_BOND_IIT_RATE", "HK_ZERO_OFFSHORE_WHT_DOMICILES"):
            self.assertFalse(hasattr(tax_rules, removed), f"Unused constant {removed} should be removed")

        # Retail direct CGBs: 0% VAT + 0% IIT vs Public Bond ETF 3/103 vs Bank prop 6%
        direct = tax_rules.CN_BOND_HOLDER_TAX_MATRIX["retail_direct_cgb"]
        self.assertEqual(direct["effective_vat_rate"], 0.0)
        self.assertEqual(direct["iit_rate"], 0.0)
        pub_sov = tax_rules.CN_BOND_HOLDER_TAX_MATRIX["public_bond_fund_sovereign"]
        self.assertAlmostEqual(pub_sov["effective_vat_rate"], 3.0 / 103.0, places=9)
        self.assertEqual(pub_sov["iit_rate"], 0.0)
        bank_prop = tax_rules.CN_BOND_HOLDER_TAX_MATRIX["bank_prop_desk_sovereign"]
        self.assertEqual(bank_prop["effective_vat_rate"], 0.06)

        # Dynamic maturing bond VAT share (replaces hardcoded static 0.20/0.22/0.25!)
        self.assertEqual(tax_rules.estimate_bond_etf_vat_share("2025-08-07", 9.0), 0.0)
        self.assertEqual(tax_rules.estimate_bond_etf_vat_share("2025-08-08", 9.0), 0.0)

        short_s = tax_rules.estimate_bond_etf_vat_share("2026-12-03", 1.5)
        mid_s = tax_rules.estimate_bond_etf_vat_share("2026-12-03", 9.0)
        long_s = tax_rules.estimate_bond_etf_vat_share("2026-12-03", 26.5)
        self.assertGreater(short_s, mid_s)
        self.assertGreater(mid_s, long_s)
        self.assertGreater(long_s, 0.0)
        self.assertLess(short_s, 1.0)

        # Strictly increases as time elapses
        mid_2028 = tax_rules.estimate_bond_etf_vat_share("2028-12-03", 9.0)
        self.assertGreater(mid_2028, mid_s)

        # Non-grandfathered corporate / credit / CB bond ETFs are 100% taxable
        self.assertEqual(
            tax_rules.estimate_bond_etf_vat_share("2026-12-03", 4.2, grandfathered_sovereign=False),
            1.0,
        )

    def test_china_mmf_vat_rule(self) -> None:
        rule = tax_rules.CN_MMF_VAT_RULE
        self.assertIn("interbank_deposits", rule["vat_exempt_instruments"])
        self.assertIn("ncds", rule["vat_exempt_instruments"])
        self.assertIn("bond_repos", rule["vat_exempt_instruments"])
        self.assertIn("commercial_paper_cp_scp", rule["vat_taxable_instruments_3_103"])
        self.assertIn("medium_term_notes_mtn", rule["vat_taxable_instruments_3_103"])
        self.assertIn("post_20250808_policy_bonds", rule["vat_taxable_instruments_3_103"])
        self.assertEqual(tax_rules.estimate_mmf_effective_vat_rate(taxable_cp_mtn_policy_share=0.0), 0.0)
        self.assertAlmostEqual(
            tax_rules.estimate_mmf_effective_vat_rate(taxable_cp_mtn_policy_share=1.0),
            3.0 / 103.0,
            places=6,
        )

    def test_reconciled_us_bond_qii_registry_vtip_vbil_bnd_ushy_treasury(self) -> None:
        # Non-Vanguard verified Treasury QII ETFs: 100% QII, 0% WHT with automatic broker refund
        for code in ("SGOV", "SHY", "IEF", "TLT", "USFR"):
            q = tax_rules.resolve_us_bond_qii(code)
            self.assertIsNotNone(q)
            self.assertEqual(q["qii_exempt_pct"], 100.0)
            self.assertEqual(q["effective_wht_with_refund_pct"], 0.0)
            self.assertEqual(q["effective_broker_refund_default"], 1.0)
            self.assertTrue(q["ibkr_auto_refund"])

        # Vanguard VBIL & VTIP: 100% Treasury QII-eligible, but Vanguard publishes no monthly QII notice
        # -> conservatively aligned with effective_broker_refund_default=0.0 & ibkr_auto_refund=False!
        for vg_code in ("VBIL", "VTIP"):
            q = tax_rules.resolve_us_bond_qii(vg_code)
            self.assertIsNotNone(q)
            self.assertEqual(q["qii_exempt_pct"], 100.0)
            self.assertEqual(q["effective_wht_with_refund_pct"], 0.0)
            self.assertTrue(q["vanguard_no_monthly_qii_notice"])
            self.assertEqual(q["effective_broker_refund_default"], 0.0)
            self.assertEqual(q["conservative_default_wht_pct"], 10.0)
            self.assertFalse(q["ibkr_auto_refund"])
            prof = tax_rules.resolve_etf_tax_profile(
                {"code": vg_code, "channel": "离岸美股", "asset_class": "fixed_income", "region": "us"}
            )
            self.assertIn("vanguard_no_monthly_qii_notice_default_no_refund", prof["regulatory_warnings"])

        # BND = 45% QII-exempt (Vanguard conservative 0.0 default); USHY = 15% QII-exempt
        bnd = tax_rules.resolve_us_bond_qii("BND")
        self.assertIsNotNone(bnd)
        self.assertEqual(bnd["qii_exempt_pct"], 45.0)
        self.assertAlmostEqual(bnd["effective_wht_with_refund_pct"], 5.5, places=2)
        self.assertEqual(bnd["effective_broker_refund_default"], 0.0)
        self.assertFalse(bnd["ibkr_auto_refund"])

        ushy = tax_rules.resolve_us_bond_qii("USHY")
        self.assertIsNotNone(ushy)
        self.assertEqual(ushy["qii_exempt_pct"], 15.0)
        self.assertAlmostEqual(ushy["effective_wht_with_refund_pct"], 8.5, places=2)

    def test_ucits_distributing_eqqq_32pct_vs_accumulating_us_estate_and_channel_warnings(self) -> None:
        # EQQQ distributing UCITS: 1 - 0.85 * 0.80 = 32% effective dividend tax
        eqqq_prof = tax_rules.resolve_etf_tax_profile(
            {"code": "EQQQ", "channel": "爱尔兰UCITS", "asset_class": "equity", "region": "us"}
        )
        self.assertAlmostEqual(eqqq_prof["dividend_tax"]["effective_dividend_tax_pct"], 32.0, places=4)
        self.assertIn("ucits_distributing_32pct_effective_div_tax", eqqq_prof["regulatory_warnings"])
        self.assertFalse(eqqq_prof["dividend_tax"]["foreign_tax_creditable_in_cn"])
        self.assertFalse(eqqq_prof["us_estate_tax"]["applies"])
        self.assertEqual(eqqq_prof["cn_cgt_pct"], 20.0)

        # Distributing UCITS with 0% fund-level WHT (e.g. Treasury bond UCITS) must NOT fire 32% warning
        orig_spec = tax_rules.IRELAND_UCITS_REGISTRY.get("TEST_DIST_BOND")
        try:
            tax_rules.IRELAND_UCITS_REGISTRY["TEST_DIST_BOND"] = {
                "distribution_policy": "distributing",
                "asset_type": "us_treasury",
                "us_dividend_wht": 0.0,
            }
            zero_wht_prof = tax_rules.resolve_etf_tax_profile(
                {"code": "TEST_DIST_BOND", "channel": "爱尔兰UCITS", "asset_class": "fixed_income", "region": "us"}
            )
            self.assertNotIn("ucits_distributing_32pct_effective_div_tax", zero_wht_prof["regulatory_warnings"])
            self.assertEqual(zero_wht_prof["dividend_tax"]["effective_dividend_tax_pct"], 20.0)
        finally:
            if orig_spec is None:
                tax_rules.IRELAND_UCITS_REGISTRY.pop("TEST_DIST_BOND", None)

        # CSPX accumulating UCITS: 15% internal WHT, 0% annual CN div IIT, 20% exit CGT, $0 US estate tax
        cspx_prof = tax_rules.resolve_etf_tax_profile(
            {"code": "CSPX", "channel": "爱尔兰UCITS", "asset_class": "equity", "region": "us"}
        )
        self.assertEqual(cspx_prof["dividend_tax"]["effective_dividend_tax_pct"], 15.0)
        self.assertEqual(cspx_prof["dividend_tax"]["cn_dividend_iit_on_net_dist_pct"], 0.0)
        self.assertEqual(cspx_prof["cn_cgt_pct"], 20.0)
        self.assertFalse(cspx_prof["us_estate_tax"]["applies"])

        # US-domiciled VOO: $60,000 binary mortality cliff (NEVER flat 25 bp/yr expense ratio!)
        voo_prof = tax_rules.resolve_etf_tax_profile(
            {"code": "VOO", "channel": "离岸美股", "asset_class": "equity", "region": "us"}
        )
        self.assertTrue(voo_prof["us_estate_tax"]["applies"])
        self.assertEqual(voo_prof["us_estate_tax"]["threshold_usd"], 60_000)
        self.assertEqual(voo_prof["us_estate_tax"]["model_type"], "binary_mortality_cliff")
        self.assertEqual(voo_prof["us_estate_tax"]["annualized_fee_equivalent_bp"], 0.0)
        self.assertEqual(voo_prof["dividend_tax"]["us_wht_pct"], 10.0)
        self.assertEqual(voo_prof["dividend_tax"]["cn_dividend_iit_topup_pct"], 10.0)
        self.assertEqual(voo_prof["dividend_tax"]["effective_dividend_tax_pct"], 20.0)

        # Onshore QDII & Non-QDII Stock Connect gold-locked ETFs emit gold_red_light_locked warning
        qdii_prof = tax_rules.resolve_etf_tax_profile(
            {"code": "513500", "channel": "境内QDII", "asset_class": "equity", "region": "us"}
        )
        self.assertEqual(qdii_prof["cn_cgt_pct"], 0.0)
        self.assertFalse(qdii_prof["us_estate_tax"]["applies"])
        self.assertNotIn("gold_red_light_locked", qdii_prof["regulatory_warnings"])

        qdii_gold = tax_rules.resolve_etf_tax_profile(
            {"code": "159999", "channel": "境内QDII", "asset_class": "gold", "region": "global", "gold_locked": True}
        )
        self.assertIn("gold_red_light_locked", qdii_gold["regulatory_warnings"])

        hksc_gold = tax_rules.resolve_etf_tax_profile(
            {"code": "159998", "channel": "境内非QDII港股通", "asset_class": "gold", "region": "hk", "gold_locked": True}
        )
        self.assertIn("gold_red_light_locked", hksc_gold["regulatory_warnings"])

        # HKEX 02840 / 2840.HK SPDR Gold Trust caught regardless of zero-padding!
        for raw_code in ("02840", "02840.HK", "2840.HK", "2840"):
            g_prof = tax_rules.resolve_etf_tax_profile(
                {"code": raw_code, "channel": "离岸港交所", "asset_class": "gold", "region": "global", "gold_locked": True}
            )
            self.assertTrue(g_prof["us_estate_tax"]["applies"], f"{raw_code} must be flagged US-situs")
            self.assertIn("hkex_us_grantor_trust_estate_tax_trap_02840", g_prof["regulatory_warnings"])

    def test_irs_1446f_ptp_registry(self) -> None:
        self.assertEqual(tax_rules.US_PTP_COMMODITY_ETFS, frozenset({"USO", "UNG", "DBC", "DBO", "GSG"}))
        for code in ("USO", "UNG", "DBC", "DBO", "GSG"):
            self.assertTrue(tax_rules.is_us_ptp_1446f(code))
            warn = tax_rules.us_ptp_1446f_warning(code)
            self.assertIsNotNone(warn)
            self.assertEqual(warn["gross_proceeds_wht_pct"], 10.0)
        self.assertFalse(tax_rules.is_us_ptp_1446f("159985"))

        uso_prof = tax_rules.resolve_etf_tax_profile(
            {"code": "USO", "channel": "离岸美股", "asset_class": "commodity", "region": "global"}
        )
        self.assertIsNotNone(uso_prof["ptp_1446f"])
        self.assertIn("irs_1446f_ptp_10pct_gross_proceeds_wht", uso_prof["regulatory_warnings"])

    def test_ashare_and_hk_tax_rules_single_ssot_wiring(self) -> None:
        # True single source of truth: hk_factor_graph imports resolve_hk_dividend_tax directly from tax_rules
        self.assertIs(hk_factor_graph.resolve_hk_dividend_tax, tax_rules.resolve_hk_dividend_tax)

        # A-share direct stock differentiated dividend IIT + 0.05% sell stamp duty
        for acquired, settled, rate in (
            ("2025-03-03", "2025-04-03", 0.20), ("2025-03-03", "2025-04-04", 0.10),
            ("2025-02-03", "2025-03-04", 0.10), ("2023-03-01", "2024-03-01", 0.10),
            ("2023-03-01", "2024-03-02", 0.0), ("2025-01-31", "2025-02-28", 0.20),
        ):
            self.assertEqual(tax_rules.ashare_stock_dividend_iit(acquired, settled), rate)
        with self.assertRaises(ValueError):
            tax_rules.ashare_stock_dividend_iit("2025-03-03", "2025-03-02")
        self.assertEqual(tax_rules.ASHARE_STOCK_SELL_STAMP_DUTY, 0.0005)

        # A-share ETF: 财税〔2002〕128号 0% IIT on cash distributions with NO holding-period clawback
        for days in (1, 15, 30, 180, 400):
            self.assertEqual(tax_rules.ashare_etf_distribution_iit(days), 0.0)
        self.assertEqual(tax_rules.ASHARE_ETF_STAMP_DUTY, 0.0)

        a_etf = tax_rules.resolve_etf_tax_profile(
            {"code": "510300", "channel": "境内场内", "asset_class": "equity", "region": "cn"}
        )
        self.assertEqual(a_etf["dividend_tax"]["investor_cash_dist_iit_pct"], 0.0)
        self.assertFalse(a_etf["dividend_tax"]["holding_period_clawback"])
        self.assertEqual(a_etf["stamp_duty_pct"], 0.0)

        # HK dividend tax SSOT
        self.assertEqual(tax_rules.resolve_hk_dividend_tax("HK_0%"), (0.80, 1.00, False))
        self.assertEqual(tax_rules.resolve_hk_dividend_tax("H_20%"), (0.80, 0.90, False))
        self.assertEqual(tax_rules.resolve_hk_dividend_tax("RED_28%"), (0.72, 0.90, True))
        self.assertEqual(tax_rules.resolve_hk_dividend_tax("CH_35%"), (0.65, 0.65, True))
        tau_sb_link, tau_off_link, _ = tax_rules.resolve_hk_dividend_tax("REIT_0%", southbound_eligible=False)
        self.assertIsNone(tau_sb_link)
        self.assertEqual(tau_off_link, 1.00)
        self.assertEqual(tax_rules.HK_STOCK_STAMP_DUTY_PER_SIDE, 0.001)
        self.assertEqual(tax_rules.HK_ETF_STAMP_DUTY, 0.0)

    def test_gold_vat_202511_and_20260724_channel_shutdowns(self) -> None:
        self.assertEqual(tax_rules.GOLD_VAT_NOTICE, "财政部 税务总局公告2025年第11号")
        self.assertEqual(tax_rules.GOLD_NON_INVESTMENT_INPUT_VAT_OLD, 0.13)
        self.assertEqual(tax_rules.GOLD_NON_INVESTMENT_INPUT_VAT_NEW, 0.06)
        self.assertEqual(tax_rules.CHANNEL_SHUTDOWN_EFFECTIVE_DATE, "2026-07-24")

        self.assertTrue(tax_rules.is_channel_permanently_closed("纸黄金", as_of_date="2026-12-03"))
        self.assertTrue(tax_rules.is_channel_permanently_closed("bank_sge_personal_proxy", as_of_date="2026-07-24"))
        self.assertFalse(tax_rules.is_channel_permanently_closed("paper_gold", as_of_date="2026-07-23"))
        self.assertFalse(tax_rules.is_channel_permanently_closed("518660", as_of_date="2026-12-03"))


class TestValuationEngineParadigmsAndGuardrails(unittest.TestCase):
    """Verify all 8 economic paradigms, guardrails, gold unlock, same-basis Z-scores, and cross-market 10Y."""

    def test_all_8_paradigms_classification_and_anti_misclassification(self) -> None:
        self.assertEqual(len(val_engine.VALID_PARADIGMS), 8)

        # Banks (SCHW / JPM / 601398) -> banks_pb_rotce
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "SCHW", "金融", "嘉信理财"), "banks_pb_rotce")
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "JPM", "金融", "摩根大通"), "banks_pb_rotce")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "601398", "银行", "工商银行"), "banks_pb_rotce")

        # Insurers
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "601318", "非银金融", "中国平安"), "insurers_pev_nbv")
        self.assertEqual(val_engine.classify_valuation_paradigm("hk-stock", "01299.HK", "金融业", "友邦保险"), "insurers_pev_nbv")

        # REITs
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "EQIX", "房地产", "易昆尼克斯"), "reits_p_affo")
        self.assertEqual(val_engine.classify_valuation_paradigm("hk-stock", "00823.HK", "地产建筑业", "领展房产基金"), "reits_p_affo")

        # SaaS vs explicit NON-SaaS (NEVER stuff TSLA or RKLB into SaaS!)
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "CRM", "信息技术", "赛富时"), "saas_rule_of_40")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "688111", "计算机", "金山办公"), "saas_rule_of_40")
        self.assertNotEqual(val_engine.classify_valuation_paradigm("us-stock", "TSLA", "非必需消费", "特斯拉"), "saas_rule_of_40")
        self.assertNotEqual(val_engine.classify_valuation_paradigm("us-stock", "RKLB", "工业", "火箭实验室"), "saas_rule_of_40")

        # Fixed live misclassifications (explicit + tightened fallback rules on synthetic tickers!)
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "300274", "电力设备", "阳光电源"), "core_consumer_pharma")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "999001", "电力设备", "阳光电源测试"), "core_consumer_pharma")
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "GE", "工业", "GE 航空"), "core_consumer_pharma")
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "TESTGE", "工业", "GE 航空测试"), "core_consumer_pharma")
        self.assertEqual(val_engine.classify_valuation_paradigm("hk-stock", "06181.HK", "非必需性消费", "老铺黄金"), "core_consumer_pharma")
        self.assertEqual(val_engine.classify_valuation_paradigm("hk-stock", "09998.HK", "非必需性消费", "新消费黄金珠宝"), "core_consumer_pharma")
        # True airline in transport & true gold miner in materials still map to cyclical_mid_cycle
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "601111", "交通运输", "中国国航航空"), "cyclical_mid_cycle")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "600988", "有色金属", "赤峰黄金"), "cyclical_mid_cycle")

        # Semis / Cyclicals / Utilities / Consumer
        self.assertEqual(val_engine.classify_valuation_paradigm("us-stock", "NVDA", "信息技术", "英伟达"), "semi_normalized_pe")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "688981", "电子", "中芯国际"), "semi_normalized_pe")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "601919", "交通运输", "中远海控"), "cyclical_mid_cycle")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "600900", "公用事业", "长江电力"), "utility_dividend_ddm")
        self.assertEqual(val_engine.classify_valuation_paradigm("hk-stock", "00941.HK", "电讯业", "中国移动"), "utility_dividend_ddm")
        self.assertEqual(val_engine.classify_valuation_paradigm("a-share", "600519", "食品饮料", "贵州茅台"), "core_consumer_pharma")

    def test_cyclical_peak_guard_prevents_601919_and_unpadded_1919_hk_cheap_crown(self) -> None:
        cosco = {
            "market": "a-share",
            "code": "601919",
            "name": "中远海控",
            "sector": "交通运输",
            "pe_ttm": 4.2,
            "roe_pct": 28.0,
            "dividend_yield_pct": 6.0,
        }
        peers = [
            cosco,
            {"market": "a-share", "code": "601088", "name": "中国神华", "pe_ttm": 15.0, "roe_pct": 14.0, "dividend_yield_pct": 5.5},
            {"market": "a-share", "code": "600309", "name": "万华化学", "pe_ttm": 18.0, "roe_pct": 15.0, "dividend_yield_pct": 2.5},
            {"market": "a-share", "code": "600019", "name": "宝钢股份", "pe_ttm": 13.0, "roe_pct": 7.0, "dividend_yield_pct": 4.0},
        ]
        res = val_engine.evaluate_stock_valuation(cosco, peers)
        self.assertEqual(res["valuation_paradigm"], "cyclical_mid_cycle")
        self.assertTrue(res["guardrails"]["cyclical_peak_trap_triggered"])
        self.assertIn("cyclical_peak_roe_trap_guard", res["guardrails"]["triggered"])
        self.assertLessEqual(res["valuation_z"], 0.25)
        self.assertEqual(res["action_signal"], "cyclical_peak_caution")

        # Unpadded HK code "1919.HK" normalizes to "01919.HK" and hits CYCLICAL_PEAK_TRAP_WATCH_CODES
        hk_cosco = {"market": "hk-stock", "code": "1919.HK", "name": "中远海控H", "sector": "交通运输", "pe_ttm": 15.0}
        res_hk = val_engine.evaluate_stock_valuation(hk_cosco, [hk_cosco, {**hk_cosco, "code": "01088.HK", "pe_ttm": 16.0}])
        self.assertTrue(res_hk["guardrails"]["cyclical_peak_trap_triggered"])

    def test_explicit_gold_unlock_separates_static_exposure_from_active_lock(self) -> None:
        gold_st = {
            "market": "us-stock",
            "code": "NEM",
            "name": "纽蒙特",
            "sector": "原材料",
            "pe_ttm": 14.0,
            "dividend_yield_pct": 2.5,
        }
        peer_st = {
            "market": "us-stock",
            "code": "XOM",
            "name": "埃克森美孚",
            "sector": "能源",
            "pe_ttm": 16.0,
            "dividend_yield_pct": 3.0,
        }
        # Locked when gold_locked=True or omitted (fail-closed default)
        res_locked = val_engine.evaluate_stock_valuation(gold_st, [gold_st, peer_st], gold_locked=True)
        self.assertTrue(res_locked["guardrails"]["is_gold_exposed"])
        self.assertTrue(res_locked["guardrails"]["gold_locked"])
        self.assertIn("gold_red_light_mutex", res_locked["guardrails"]["triggered"])
        self.assertEqual(res_locked["action_signal"], "gold_red_light_locked_zero_new_buy")

        # Explicitly unlocked when gold_locked=False (NEVER force-locked!)
        res_unlocked = val_engine.evaluate_stock_valuation(gold_st, [gold_st, peer_st], gold_locked=False)
        self.assertTrue(res_unlocked["guardrails"]["is_gold_exposed"])
        self.assertFalse(res_unlocked["guardrails"]["gold_locked"])
        self.assertNotIn("gold_red_light_mutex", res_unlocked["guardrails"]["triggered"])
        self.assertNotEqual(res_unlocked["action_signal"], "gold_red_light_locked_zero_new_buy")

        # ETF explicit unlock when gold_locked=False
        gold_etf = {
            "code": "518660",
            "market": "a-share",
            "channel": "境内场内",
            "asset_class": "gold",
            "region": "global",
            "fee_num": 0.20,
            "gold_locked": True,
        }
        ev_unlocked = val_engine.evaluate_etf_valuation(gold_etf, tax_rules, gold_locked=False, as_of_date="2026-12-03")
        self.assertTrue(ev_unlocked["is_gold_exposed"])
        self.assertFalse(ev_unlocked["gold_locked"])
        self.assertNotIn("gold_red_light_locked", ev_unlocked["risk_flags"])
        self.assertEqual(ev_unlocked["action_status"], "eligible_limit_order")

    def test_loss_making_stock_cap_and_attractive_signal_block(self) -> None:
        # Loss-making stock with pe_ttm=None (val_z raw is None) but strong quality & safety metrics
        loss_co = {
            "market": "us-stock",
            "code": "LOSSCO",
            "name": "High-Growth Loss Co",
            "sector": "消费",
            "eps_ttm": -2.5,
            "pe_ttm": None,
            "roe_pct": 45.0,
            "dividend_yield_pct": 6.0,
        }
        peers = [
            loss_co,
            {"market": "us-stock", "code": "P1", "sector": "消费", "pe_ttm": 20.0, "roe_pct": 12.0, "dividend_yield_pct": 1.5},
            {"market": "us-stock", "code": "P2", "sector": "消费", "pe_ttm": 25.0, "roe_pct": 10.0, "dividend_yield_pct": 1.0},
        ]
        res = val_engine.evaluate_stock_valuation(loss_co, peers)
        self.assertTrue(res["guardrails"]["loss_making_triggered"])
        self.assertEqual(res["valuation_z"], -0.5)
        self.assertEqual(res["paradigm_diagnostics"]["valuation_signal_basis"], "loss_making_valuation_cap")
        self.assertNotEqual(res["action_signal"], "attractive_within_peer_group")
        self.assertEqual(res["action_signal"], "loss_making_caution")

    def test_same_basis_z_score_pooling_and_cross_market_sovereign_10y(self) -> None:
        # 1. REIT valuation: do NOT pool 100/pb (~125) with affo_yield - 10y (~1.5)!
        reit_cheap = {"market": "us-stock", "code": "R1", "valuation_paradigm": "reits_p_affo", "p_affo": 15.0}
        reit_rich = {"market": "us-stock", "code": "R2", "valuation_paradigm": "reits_p_affo", "p_affo": 25.0}
        reit_pb_only = {"market": "us-stock", "code": "R3", "valuation_paradigm": "reits_p_affo", "pb": 0.8}
        peers = [reit_cheap, reit_rich, reit_pb_only]
        res_cheap = val_engine.evaluate_stock_valuation(reit_cheap, peers, sovereign_10y_pct=4.5)
        res_rich = val_engine.evaluate_stock_valuation(reit_rich, peers, sovereign_10y_pct=4.5)
        res_pb = val_engine.evaluate_stock_valuation(reit_pb_only, peers, sovereign_10y_pct=4.5)
        self.assertGreater(res_cheap["valuation_z"], 0.9)
        self.assertLess(res_rich["valuation_z"], -0.9)
        self.assertEqual(res_pb["valuation_z"], 0.0)

        # 2. Safety: do NOT pool interest_coverage (~25) with dividend_yield (~3)!
        icov_hi = {"market": "us-stock", "code": "S1", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 20.0, "interest_coverage": 25.0}
        icov_lo = {"market": "us-stock", "code": "S2", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 20.0, "interest_coverage": 10.0}
        div_only = {"market": "us-stock", "code": "S3", "valuation_paradigm": "core_consumer_pharma", "pe_ttm": 20.0, "dividend_yield_pct": 3.0}
        s_peers = [icov_hi, icov_lo, div_only]
        self.assertGreater(val_engine.evaluate_stock_valuation(icov_hi, s_peers)["safety_z"], 0.9)
        self.assertLess(val_engine.evaluate_stock_valuation(icov_lo, s_peers)["safety_z"], -0.9)
        self.assertEqual(val_engine.evaluate_stock_valuation(div_only, s_peers)["safety_z"], 0.0)

        # 3. Cross-market sovereign_10y_by_market: each peer subtracts its OWN market's 10Y yield!
        cn_util = {"market": "a-share", "code": "600900", "valuation_paradigm": "utility_dividend_ddm", "dividend_yield_pct": 3.6}
        us_util = {"market": "us-stock", "code": "SO", "valuation_paradigm": "utility_dividend_ddm", "dividend_yield_pct": 4.5}
        # CN after-tax DY 3.6% - 1.6% CGB10Y = +2.0% spread; US after-tax DY (4.5%*0.8=3.6%) - 4.9% US10Y = -1.3% spread!
        res_cn = val_engine.evaluate_stock_valuation(
            cn_util,
            [cn_util, us_util],
            sovereign_10y_by_market={"a-share": 1.6, "us-stock": 4.9},
        )
        res_us = val_engine.evaluate_stock_valuation(
            us_util,
            [cn_util, us_util],
            sovereign_10y_by_market={"a-share": 1.6, "us-stock": 4.9},
        )
        self.assertGreater(res_cn["valuation_z"], 0.9)
        self.assertLess(res_us["valuation_z"], -0.9)
        self.assertAlmostEqual(res_cn["paradigm_diagnostics"]["after_tax_div_spread_vs_10y_bp"], 200.0, places=1)
        self.assertAlmostEqual(res_us["paradigm_diagnostics"]["after_tax_div_spread_vs_10y_bp"], -130.0, places=1)

        # 4. Semi normalized_pe == 0.0 must NOT silently fall back to pe via truthiness `or`!
        semi_zero = {"market": "us-stock", "code": "NVDA", "normalized_pe": 0.0, "pe_ttm": 30.0}
        res_semi = val_engine.evaluate_stock_valuation(semi_zero, [semi_zero])
        self.assertIsNone(res_semi["valuation_z"])
        self.assertEqual(res_semi["paradigm_diagnostics"]["valuation_signal_basis"], "missing_valuation_input")

    def test_bank_never_equates_total_pb_with_p_tbv_and_reit_no_noi_double_count(self) -> None:
        bank = {
            "market": "a-share",
            "code": "601398",
            "name": "工商银行",
            "sector": "银行",
            "pe_ttm": 9.0,
            "pb": 0.65,
            "p_tbv": None,
            "roe_pct": 9.3,
        }
        res_bank = val_engine.evaluate_stock_valuation(bank, [bank, {**bank, "code": "600036", "pe_ttm": 7.0, "roe_pct": 13.5}])
        self.assertEqual(res_bank["valuation_paradigm"], "banks_pb_rotce")
        self.assertIn("bank_total_pb_not_equated_to_p_tbv", res_bank["guardrails"]["disclosures"])
        self.assertFalse(res_bank["paradigm_diagnostics"]["uses_p_tbv_not_total_pb"])

        reit = {
            "market": "us-stock",
            "code": "EQIX",
            "name": "易昆尼克斯",
            "sector": "房地产",
            "p_affo": 24.0,
            "dividend_yield_pct": 2.1,
        }
        res_reit = val_engine.evaluate_stock_valuation(
            reit,
            [reit, {**reit, "code": "PLD", "p_affo": 20.4, "dividend_yield_pct": 3.35}],
            sovereign_10y_pct=4.85,
        )
        self.assertTrue(res_reit["paradigm_diagnostics"]["noi_double_count_prevented"])
        self.assertIn("reit_noi_growth_double_count_prevented", res_reit["guardrails"]["disclosures"])

    def test_hard_accounting_guardrails(self) -> None:
        bad_co = {
            "market": "us-stock",
            "code": "TESTCO",
            "name": "Distressed Corp",
            "sector": "工业",
            "pe_ttm": 12.0,
            "roic_pct": 3.5,
            "fcf_yield_pct": -4.0,
            "interest_coverage": 1.2,
            "goodwill_to_equity_pct": 55.0,
        }
        res = val_engine.evaluate_stock_valuation(
            bad_co,
            [bad_co, {**bad_co, "code": "PEER", "roic_pct": 15.0, "fcf_yield_pct": 5.0, "interest_coverage": 8.0, "goodwill_to_equity_pct": 10.0}],
        )
        g = res["guardrails"]
        self.assertTrue(g["negative_fcf_triggered"])
        self.assertTrue(g["roic_below_wacc_triggered"])
        self.assertTrue(g["interest_coverage_lt_2x_triggered"])
        self.assertTrue(g["high_goodwill_pledge_triggered"])
        self.assertEqual(res["weights"], {"valuation": 0.40, "quality": 0.40, "safety": 0.20})
        self.assertGreaterEqual(res["composite_z"], -3.0)
        self.assertLessEqual(res["composite_z"], 3.0)


class TestGeneratedFundamentalsSSOT(unittest.TestCase):
    """Verify split-guarded, compact stock & ETF fundamentals SSOT dynamically against live state DBs."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.stock_data = builder.build_stock_fundamentals(REPO_ROOT)
        cls.etf_data = builder.build_etf_fundamentals(REPO_ROOT)
        cls.dossiers = json_io.read_json(REPO_ROOT / "equity/state/deep_dossiers.json")["dossiers"]
        cls.etf_universe = json_io.read_json(REPO_ROOT / "equity/state/etf_universe.json")["etfs"]
        cls.market_state = json_io.read_json(REPO_ROOT / "equity/state/market_state.json")
        cls.gold_snap = json_io.read_json(REPO_ROOT / "gold/data_snapshot.json")
        cls.gold_red_light_active = not gold_authorization.gold_buy_authorized(
            cls.gold_snap,
            edition=cls.market_state.get("edition_id"),
            cutoff=cls.market_state.get("as_of_cst"),
        )

    def test_post_filing_split_guard_on_dps_over_price(self) -> None:
        sample_dossier = {"shareholder_flow": "2025财年普通现金分红每股 4.00 元。"}
        no_split = builder._extract_dossier_verified_metrics("a-share", sample_dossier, 100.0, has_post_filing_split=False)
        self.assertEqual(no_split.get("dividend_yield_pct"), 4.0)

        with_split = builder._extract_dossier_verified_metrics("a-share", sample_dossier, 50.0, has_post_filing_split=True)
        self.assertEqual(with_split.get("dps_annual"), 4.0)
        self.assertNotIn("dividend_yield_pct", with_split)

    def test_split_guard_boundary_and_fixed_peer_sample(self) -> None:
        splits = ["2026-01-03", "2026-01-01", "2026-01-03"]
        self.assertEqual(builder._post_filing_splits(splits, "2026-01-02"), ["2026-01-03"])
        self.assertEqual(builder._post_filing_splits(splits, "2026-01-04"), [])
        sample = [{"market": "us-stock", "code": str(i), "valuation_paradigm": "core_consumer_pharma",
                   "pe_basis": "annual", "pe_ttm": pe} for i, pe in enumerate((10, 12.5, 100/6, 25, 50))]
        contaminated = sample + [{**sample[0], "pe_basis": "rolling", "pe_ttm": 1.2}]
        scores = [val_engine.evaluate_stock_valuation(r, contaminated)["valuation_z"] for r in sample]
        self.assertEqual(scores, [1.4142, 0.7071, 0.0, -0.7071, -1.4142])

    def test_stock_fundamentals_dynamic_coverage_splits_paradigms_and_compact_schema(self) -> None:
        data = self.stock_data
        expected_total = len(self.dossiers)
        expected_by_mkt: dict[str, int] = {}
        for cid, d in self.dossiers.items():
            m = str(d.get("market") or cid.split(":", 1)[0]).strip().lower()
            expected_by_mkt[m] = expected_by_mkt.get(m, 0) + 1

        self.assertEqual(data["total_stocks"], expected_total)
        self.assertEqual(len(data["stocks"]), expected_total)
        self.assertEqual(data["counts_by_market"], expected_by_mkt)
        self.assertEqual(data["gold_red_light_active"], self.gold_red_light_active)

        # Hoisted model_meta & deduped tax_profiles
        self.assertIn("model_meta", data)
        self.assertEqual(data["model_meta"]["weights"], {"valuation": 0.4, "quality": 0.4, "safety": 0.2})
        self.assertEqual(data["model_meta"]["model_type"], "fixed_weight_economic_z_score")
        self.assertEqual(data["model_meta"]["winsor_bounds"], [-3.0, 3.0])
        self.assertEqual(set(data["model_meta"]["paradigm_labels"].keys()), set(val_engine.VALID_PARADIGMS))
        self.assertIn("tax_profiles", data)
        self.assertLess(len(data["tax_profiles"]), 20)

        # All 8 paradigms represented
        for p in val_engine.VALID_PARADIGMS:
            self.assertGreater(data["counts_by_paradigm"].get(p, 0), 0, f"Paradigm {p} must have stocks")

        by_id = {s["canonical_id"]: s for s in data["stocks"]}
        self.assertEqual(len(by_id), expected_total)

        required_keys = {
            "canonical_id", "market", "code", "name", "sector", "valuation_paradigm",
            "gold_locked", "as_of_date", "price", "pe_ttm", "pb", "roe_pct", "eps_ttm",
            "dividend_yield_pct", "fcf_yield_pct", "tax_profile_id",
            "data_completeness", "missing_fields", "valuation_summary",
        }
        for s in data["stocks"]:
            self.assertTrue(required_keys.issubset(s.keys()))
            self.assertNotIn("tax_profile", s, "Per-stock tax_profile must be hoisted into tax_profiles")
            self.assertIn(s["tax_profile_id"], data["tax_profiles"])
            expected_missing = sorted(f for f in builder.CORE_STOCK_FIELDS if s[f] is None)
            self.assertEqual(s["missing_fields"], expected_missing)
            comp = (len(builder.CORE_STOCK_FIELDS) - len(expected_missing)) / len(builder.CORE_STOCK_FIELDS)
            self.assertAlmostEqual(s["data_completeness"], round(comp, 4), places=4)
            self.assertIsNotNone(s["price"])
            self.assertTrue(math.isfinite(s["price"]))
            vs = s["valuation_summary"]
            self.assertNotIn("guardrails", vs, "Verbose default-false guardrails dict must be compacted")
            cz = vs["composite_z"]
            if cz is not None:
                self.assertGreaterEqual(cz, -3.0)
                self.assertLessEqual(cz, 3.0)

        # Verify the release contract, not a transient quote, market distribution
        # or a fixed list of companies whose splits may already be reconciled.
        for cid, stock in by_id.items():
            src = stock.get("field_sources", {}).get("pe_ttm")
            with self.subTest(security=cid):
                if stock.get("split_adjustment_pending"):
                    self.assertIsNone(stock["pe_ttm"])
                if src in {"px_eps", "px_xbrl", "hk_px_eps", "px_vc_sec"}:
                    self.assertGreater(stock["eps_ttm"], 0)
                    self.assertAlmostEqual(stock["pe_ttm"], stock["price"] / stock["eps_ttm"], delta=0.00051)
                summary = stock["valuation_summary"]
                weights = data["model_meta"]["weights"]
                pillars = {p: summary[p + "_z"] for p in weights if p + "_z" in summary}
                avail = sum(weights[p] for p in pillars)
                self.assertAlmostEqual(summary["available_weight"], avail)
                if avail >= data["model_meta"]["confidence_thresholds"]["low"]:
                    expected = sum(weights[p] * z for p, z in pillars.items()) / avail
                    self.assertAlmostEqual(summary["composite_z"], expected, delta=0.000051)
                else:
                    self.assertIsNone(summary["composite_z"])
                if (stock["pe_ttm"] or 0) > 100:
                    self.assertIn("loss_making_or_extreme_multiple_guard", summary["active_guardrails"])

        # Specific paradigm & guardrail spot invariants
        self.assertEqual(by_id["a-share:601919"]["valuation_paradigm"], "cyclical_mid_cycle")
        self.assertIn("cyclical_peak_roe_trap_guard", by_id["a-share:601919"]["valuation_summary"].get("active_guardrails", []))
        self.assertNotEqual(by_id["us-stock:TSLA"]["valuation_paradigm"], "saas_rule_of_40")
        self.assertNotEqual(by_id["us-stock:RKLB"]["valuation_paradigm"], "saas_rule_of_40")
        for fixed_cid in ("a-share:300274", "us-stock:GE", "hk-stock:06181.HK"):
            self.assertEqual(by_id[fixed_cid]["valuation_paradigm"], "core_consumer_pharma")
        for bk in ("us-stock:SCHW", "us-stock:JPM", "a-share:601398"):
            self.assertEqual(by_id[bk]["valuation_paradigm"], "banks_pb_rotce")

        # Dynamic gold lock count synced with gold_authorization
        expected_gold_locked = (
            sum(1 for gk in gold_authorization.GOLD_DOSSIER_KEYS if gk in by_id)
            if self.gold_red_light_active
            else 0
        )
        self.assertEqual(data["gold_locked_count"], expected_gold_locked)
        for gk in gold_authorization.GOLD_DOSSIER_KEYS:
            if gk in by_id:
                self.assertEqual(by_id[gk]["gold_locked"], self.gold_red_light_active)
                if self.gold_red_light_active:
                    self.assertEqual(by_id[gk]["valuation_summary"]["action_signal"], "gold_red_light_locked_zero_new_buy")

        # Resolved hoisted tax profiles spot checks
        tp_link = builder.resolve_record_tax_profile(data, by_id["hk-stock:00823.HK"])
        self.assertFalse(tp_link["southbound_eligible"])
        self.assertIsNone(tp_link["tau_sb"])
        self.assertEqual(builder.resolve_record_tax_profile(data, by_id["hk-stock:00941.HK"])["tau_sb"], 0.72)
        self.assertEqual(builder.resolve_record_tax_profile(data, by_id["hk-stock:06160.HK"])["tau_sb"], 0.65)

    def test_etf_fundamentals_dynamic_coverage_nav_dates_and_tax_ssot(self) -> None:
        data = self.etf_data
        expected_total = len(self.etf_universe)
        expected_gold_locked = (
            sum(1 for e in self.etf_universe if str(e.get("asset_class") or "").strip() == "gold")
            if self.gold_red_light_active
            else 0
        )

        self.assertEqual(data["total_etfs"], expected_total)
        self.assertEqual(len(data["etfs"]), expected_total)
        self.assertEqual(data["gold_locked_count"], expected_gold_locked)
        self.assertIn("model_meta", data)
        self.assertIn("tax_profiles", data)

        by_code = {e["code"]: e for e in data["etfs"]}
        self.assertEqual(len(by_code), expected_total)

        required_keys = {
            "code", "name", "market", "channel", "asset_class", "region", "gold_locked",
            "fee_total_pct", "effective_ter_pct", "tax_profile_id", "nav_tier",
            "official_nav", "official_nav_date", "premium_status", "action_status", "as_of_date",
        }
        for e in data["etfs"]:
            self.assertTrue(required_keys.issubset(e.keys()))
            self.assertNotIn("tax_profile", e, "Per-ETF tax_profile must be hoisted into tax_profiles")
            self.assertIn(e["tax_profile_id"], data["tax_profiles"])
            # Zero stale NAV dates when official_nav is None!
            if e["official_nav"] is None:
                self.assertIsNone(e["official_nav_date"], f"{e['code']} has stale official_nav_date with None NAV")
            expected_lock = self.gold_red_light_active and (e["asset_class"] == "gold")
            self.assertEqual(e["gold_locked"], expected_lock)
            if e["gold_locked"]:
                gate = gold_authorization.gold_dual_track_authorization(
                    self.gold_snap, edition=self.market_state["edition_id"], cutoff=self.market_state["as_of_cst"])
                eligible = (gate["left_authorized"] and not gate["hard_halted"]
                            and e["code"] in {"518660", "518850"} and e["premium_status"] != "high_risk"
                            and e["effective_ter_pct"] is not None and e["effective_ter_pct"] <= 0.20)
                self.assertEqual(e["action_status"], "gold_left_base_only_right_locked" if eligible
                                 else "gold_red_light_locked_zero_new_buy")

        # Key tax SSOT checks via hoisted tax_profiles
        tp = lambda code: builder.resolve_record_tax_profile(data, by_code[code])
        self.assertEqual(tp("EQQQ")["dividend_tax"]["effective_dividend_tax_pct"], 32.0)
        for vg_code in ("VTIP", "VBIL"):
            self.assertTrue(tp(vg_code)["qii_profile"]["vanguard_no_monthly_qii_notice"])
            self.assertEqual(tp(vg_code)["qii_profile"]["effective_broker_refund_default"], 0.0)
            self.assertFalse(tp(vg_code)["qii_profile"]["ibkr_auto_refund"])
        self.assertEqual(tp("BND")["qii_profile"]["qii_exempt_pct"], 45.0)
        self.assertEqual(tp("USHY")["qii_profile"]["qii_exempt_pct"], 15.0)
        self.assertEqual(tp("SGOV")["qii_profile"]["effective_wht_with_refund_pct"], 0.0)
        self.assertEqual(tp("510300")["dividend_tax"]["investor_cash_dist_iit_pct"], 0.0)
        self.assertGreater(tp("511580")["cn_bond_vat"]["dynamic_vat_share"], tp("511260")["cn_bond_vat"]["dynamic_vat_share"])
        self.assertGreater(tp("511260")["cn_bond_vat"]["dynamic_vat_share"], tp("511090")["cn_bond_vat"]["dynamic_vat_share"])
        self.assertTrue(tp("02840")["us_estate_tax"]["applies"])
        self.assertEqual(by_code["513130"]["effective_ter_pct"], 1.29)

    def test_compact_canonical_size_and_zero_boilerplate_prose(self) -> None:
        stock_bytes = json_io.canonical_bytes(self.stock_data, indent=None, newline=True)
        etf_bytes = json_io.canonical_bytes(self.etf_data, indent=None, newline=True)

        # Combined compact canonical JSON strictly < 400 KB (and <= 350 KiB target)
        combined_kb = (len(stock_bytes) + len(etf_bytes)) / 1024.0
        self.assertLess(combined_kb, 400.0, f"Combined fundamentals JSON too large: {combined_kb:.2f} KB")
        self.assertLessEqual(combined_kb, 350.0, f"Combined fundamentals JSON exceeds 350 KB target: {combined_kb:.2f} KB")

        for label, raw in (("stock", stock_bytes), ("etf", etf_bytes)):
            text = raw.decode("utf-8")
            self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))
            self.assertEqual(text.count("\n"), 1, f"{label} JSON must be compact single-line canonical JSON")
            for prose_key in ('"note_zh":', '"legal_basis":', '"warning_zh":'):
                self.assertNotIn(prose_key, text, f"Boilerplate prose key {prose_key} leaked in {label} JSON")

    def test_deterministic_rebuild_parity(self) -> None:
        """Verify idempotence by running builders twice and comparing digests (no brittle live-disk shackle)."""
        stock_run1 = builder.build_stock_fundamentals(REPO_ROOT)
        stock_run2 = builder.build_stock_fundamentals(REPO_ROOT)
        etf_run1 = builder.build_etf_fundamentals(REPO_ROOT)
        etf_run2 = builder.build_etf_fundamentals(REPO_ROOT)

        self.assertEqual(
            json_io.sha256_json(stock_run1, indent=None, newline=True),
            json_io.sha256_json(stock_run2, indent=None, newline=True),
        )
        self.assertEqual(
            json_io.sha256_json(etf_run1, indent=None, newline=True),
            json_io.sha256_json(etf_run2, indent=None, newline=True),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

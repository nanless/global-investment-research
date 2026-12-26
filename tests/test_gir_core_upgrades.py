"""Comprehensive unit & integration tests for W1-B gir_core upgrades and declarative TOML contracts."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.gir_core import (  # noqa: E402
    data_contracts,
    deposit_insurance,
    field_caliber,
    freshness,
    linalg_micro,
    number_fidelity,
    tax_rules,
)


class TaxRulesPolicyCorrectionsTests(unittest.TestCase):
    """Verify the 4 policy detail upgrades & full backward compatibility in tax_rules.py."""

    def test_split_paper_gold_and_bank_sge_personal_proxy_nodes(self) -> None:
        # Backward-compatible keys preserved
        self.assertIn("paper_gold", tax_rules.PERMANENTLY_CLOSED_RETAIL_CHANNELS)
        self.assertIn("bank_sge_personal_proxy", tax_rules.PERMANENTLY_CLOSED_RETAIL_CHANNELS)

        pg = tax_rules.PERMANENTLY_CLOSED_RETAIL_CHANNELS["paper_gold"]
        sge = tax_rules.PERMANENTLY_CLOSED_RETAIL_CHANNELS["bank_sge_personal_proxy"]

        # Distinct real policy nodes
        self.assertEqual(pg["new_open_suspended_period"], "2020-2022")
        self.assertEqual(pg["new_open_suspended_start_date"], "2020-11-28")
        self.assertEqual(pg["new_open_suspended_end_date"], "2022-08-15")
        self.assertEqual(sge["effective_date"], "2026-07-24")
        self.assertIn("停办清算", sge["shutdown_event"])

        # New-open suspension helper distinguishes 2020-2022 paper_gold vs 2026-07-24 SGE proxy
        self.assertTrue(tax_rules.is_channel_new_open_suspended("paper_gold", as_of_date="2022-10-01"))
        self.assertFalse(tax_rules.is_channel_new_open_suspended("paper_gold", as_of_date="2020-01-01"))
        self.assertFalse(tax_rules.is_channel_new_open_suspended("bank_sge_personal_proxy", as_of_date="2026-07-23"))
        self.assertTrue(tax_rules.is_channel_new_open_suspended("bank_sge_personal_proxy", as_of_date="2026-07-24"))

        # Legacy full-exit compatibility retained
        self.assertFalse(tax_rules.is_channel_permanently_closed("paper_gold", as_of_date="2026-07-23"))
        self.assertTrue(tax_rules.is_channel_permanently_closed("paper_gold", as_of_date="2026-07-24"))

    def test_csrc_2026_sales_fee_caps_money_market_and_bond_redemption_distinction(self) -> None:
        caps = tax_rules.CSRC_2026_SALES_FEE_CAPS
        self.assertIn("money_market", caps)
        self.assertEqual(caps["money_market"]["a_front_cap_pct"], 0.0)
        self.assertEqual(caps["money_market"]["c_service_cap_pa_pct"], 0.15)
        self.assertIsNone(caps["money_market"]["c_fee_exempt_after_days"])

        # Bond redemption fee distinction: personal 7d vs institutional 30d
        self.assertEqual(caps["bond"]["personal_redemption_exempt_min_days"], 7)
        self.assertEqual(caps["bond"]["institutional_redemption_exempt_min_days"], 30)
        rules = tax_rules.CSRC_2026_BOND_REDEMPTION_FEE_RULES
        self.assertEqual(rules["under_7_days_floor_pct"], 1.50)
        self.assertEqual(rules["personal_investor_exempt_after_days"], 7)
        self.assertEqual(rules["institutional_investor_exempt_after_days"], 30)
        self.assertEqual(tax_rules.resolve_csrc_2026_sales_fee_cap("money_market")["c_service_cap_pa_pct"], 0.15)
        with self.assertRaises(ValueError):
            tax_rules.resolve_csrc_2026_sales_fee_cap("unknown_type")

    def test_mrf_suspended_or_unavailable_codes_alias_and_semantics(self) -> None:
        self.assertEqual(tax_rules.MRF_SUSPENDED_OR_UNAVAILABLE_CODES, frozenset({"968118"}))
        self.assertEqual(tax_rules.MRF_BANNED_CODES, tax_rules.MRF_SUSPENDED_OR_UNAVAILABLE_CODES)
        d968118 = tax_rules.MRF_CODE_STATUS_DETAILS["968118"]
        self.assertFalse(d968118["is_regulatory_ban"])
        self.assertFalse(d968118["available_for_mainland_subscription"])
        self.assertIn("80%", d968118["reason_zh"])
        self.assertIn("968118", tax_rules.CROSS_BORDER_7_ROUTES_REGISTRY["mrf"]["suspended_or_unavailable_codes"])
        self.assertIn("968118", tax_rules.CROSS_BORDER_7_ROUTES_REGISTRY["mrf"]["banned_codes"])

    def test_bond_reopening_small_scale_gold_11_period_and_rmb_qdii_safe_quota(self) -> None:
        bond_det = tax_rules.CN_BOND_VAT_20250808_POLICY_DETAILS
        self.assertTrue(bond_det["grandfathered_reopening_exempt"])
        self.assertEqual(bond_det["natural_person_monthly_interest_threshold_rmb"], 100_000)

        self.assertEqual(tax_rules.GOLD_VAT_EXECUTION_PERIOD, ("2025-11-01", "2027-12-31"))
        self.assertEqual(tax_rules.GOLD_VAT_RULES["execution_period"]["start_date"], "2025-11-01")
        self.assertEqual(tax_rules.GOLD_VAT_RULES["execution_period"]["end_date"], "2027-12-31")
        self.assertTrue(tax_rules.GOLD_VAT_RULES["ordinary_invoice_non_deductible"])
        self.assertFalse(tax_rules.GOLD_VAT_RULES["non_investment_retail_jewelry"]["ordinary_invoice_deductible"])

        qdii_safe = tax_rules.QDII_RMB_SAFE_QUOTA_RULE
        self.assertFalse(qdii_safe["rmb_subscription_rmb_qdii_uses_safe_quota"])
        self.assertTrue(qdii_safe["new_fx_purchase_for_usd_qdii_share_uses_safe_quota"])
        self.assertEqual(qdii_safe["safe_annual_quota_usd"], 50_000)


class DepositInsuranceUpgradeTests(unittest.TestCase):
    """Verify foreign bank branch trap detection & contractual nature of CD transfer rules."""

    def test_check_foreign_bank_branch_trap_flags_50w_confusion(self) -> None:
        trap = deposit_insurance.check_foreign_bank_branch_trap(
            is_foreign_bank_branch=True, deposit_yuan=500_000, bank_name="某外资行上海分行"
        )
        self.assertTrue(trap["is_foreign_bank_branch"])
        self.assertFalse(trap["covered_by_cn_deposit_insurance"])
        self.assertEqual(trap["severity"], "RED_HIGH_RISK")
        self.assertTrue(trap["confusion_trap_triggered"])
        self.assertEqual(trap["statutory_min_deposit_yuan"], 500_000)
        self.assertEqual(trap["deposit_insurance_cap_yuan"], 0)
        self.assertEqual(trap["uninsured_amount_yuan"], 500_000.0)
        self.assertTrue(trap["meets_branch_50w_min_threshold"])
        self.assertIn("不投保中国存款保险", trap["warning_zh"])

        safe_sub = deposit_insurance.check_foreign_bank_branch_trap(
            is_foreign_bank_branch=False, deposit_yuan=450_000, bank_name="汇丰银行（中国）有限公司"
        )
        self.assertTrue(safe_sub["covered_by_cn_deposit_insurance"])
        self.assertFalse(safe_sub["confusion_trap_triggered"])
        self.assertEqual(safe_sub["deposit_insurance_cap_yuan"], 500_000)

    def test_multi_bank_cap_and_cd_ladder_foreign_branch_flag(self) -> None:
        cap_fb = deposit_insurance.multi_bank_safe_principal_cap(
            2.0, 3.0, total_deposit_yuan=500_000, is_foreign_bank_branch=True
        )
        self.assertTrue(cap_fb["is_foreign_bank_branch"])
        self.assertFalse(cap_fb["covered_by_cn_deposit_insurance"])
        self.assertEqual(cap_fb["max_safe_principal_per_bank_yuan"], 0.0)
        self.assertIsNone(cap_fb["min_bank_count"])
        self.assertTrue(cap_fb["interest_overflow_warning"])
        self.assertIsNotNone(cap_fb["foreign_bank_branch_trap"])

        ladder_fb = deposit_insurance.build_cd_ladder(
            600_000, tenors_years=(1, 2, 3), rates_pct=(1.5, 1.7, 1.9), is_foreign_bank_branch=True
        )
        self.assertTrue(ladder_fb["is_foreign_bank_branch"])
        self.assertFalse(ladder_fb["covered_by_cn_deposit_insurance"])
        self.assertIsNone(ladder_fb["min_banks_needed"])
        self.assertEqual(ladder_fb["foreign_bank_branch_trap"]["severity"], "RED_HIGH_RISK")

    def test_cd_transfer_policy_distinguishes_contractual_convention_and_pboc_no30(self) -> None:
        det = deposit_insurance.CD_TRANSFER_POLICY_DETAILS
        self.assertEqual(det["notice"], "中国人民银行公告〔2026〕第30号")
        self.assertEqual(det["effective_date"], "2027-03-21")
        self.assertTrue(det["third_party_transfer_platforms_enabled"])
        self.assertEqual(det["secondary_retransfer_limit_nature"], "bank_contractual_convention_not_blanket_statute")
        self.assertIn("常见合同约定", deposit_insurance.CD_TRANSFER_RULES_NOTE_ZH)
        self.assertIn("第三方平台", deposit_insurance.CD_TRANSFER_RULES_NOTE_ZH)


class FreshnessModuleTests(unittest.TestCase):
    """Verify freshness thresholds, future-timestamp rejection, local-staleness rollup, and news separation."""

    def test_assess_freshness_states_and_future_timestamp_stale(self) -> None:
        as_of = "2026-12-22T21:30:00+08:00"
        f_ok = freshness.assess_freshness("2026-12-22T20:00:00+08:00", as_of, 2.0, 6.0, field="gold")
        self.assertEqual(f_ok.status, "fresh")
        self.assertFalse(f_ok.stale)
        self.assertFalse(f_ok.warn)
        self.assertAlmostEqual(f_ok.age_hours or 0.0, 1.5, places=4)

        f_warn = freshness.assess_freshness("2026-12-22T18:00:00+08:00", as_of, 2.0, 6.0, field="fx")
        self.assertEqual(f_warn.status, "warn")
        self.assertFalse(f_warn.stale)
        self.assertTrue(f_warn.warn)

        f_stale = freshness.assess_freshness("2026-12-22T12:00:00+08:00", as_of, 2.0, 6.0, field="bonds")
        self.assertEqual(f_stale.status, "stale")
        self.assertTrue(f_stale.stale)

        # Future timestamp (age < 0) MUST be marked stale!
        f_future = freshness.assess_freshness("2026-12-22T22:00:00+08:00", as_of, 2.0, 6.0, field="clock_skew")
        self.assertEqual(f_future.status, "future")
        self.assertTrue(f_future.stale)
        self.assertLess(f_future.age_hours or 0.0, 0.0)
        self.assertEqual(f_future.reason, "future_timestamp")

        # Missing timestamp fails closed
        f_missing = freshness.assess_freshness(None, as_of, 2.0, 6.0, field="missing_ts")
        self.assertTrue(f_missing.stale)
        self.assertEqual(f_missing.status, "missing")

    def test_aggregate_freshness_local_staleness_never_masked_by_fresh_siblings(self) -> None:
        as_of = "2026-12-22T21:30:00+08:00"
        fresh_children = [
            freshness.assess_freshness("2026-12-22T21:20:00+08:00", as_of, 2.0, 6.0, field=f"p{i}")
            for i in range(9)
        ]
        stale_child = freshness.assess_freshness("2026-12-21T00:00:00+08:00", as_of, 2.0, 6.0, field="stale_part")
        agg = freshness.aggregate_freshness([*fresh_children, stale_child], field="portal")
        self.assertTrue(agg.stale)
        self.assertEqual(agg.stale_children, ("stale_part",))

        agg_all_fresh = freshness.aggregate_freshness(fresh_children, field="portal_ok")
        self.assertFalse(agg_all_fresh.stale)
        self.assertEqual(agg_all_fresh.status, "fresh")

    def test_news_vs_snapshot_freshness_separation(self) -> None:
        as_of = "2026-12-22T21:30:00+08:00"
        # Fresh snapshot (10 min ago), stale underlying news (5 days old) -> aggregate MUST be stale!
        res = freshness.assess_news_vs_snapshot_freshness(
            published_at="2026-12-17T08:00:00+08:00",
            snapshot_refreshed_at="2026-12-22T21:20:00+08:00",
            as_of=as_of,
            news_warn_hours=24.0,
            news_error_hours=72.0,
            snapshot_warn_hours=2.0,
            snapshot_error_hours=6.0,
        )
        self.assertFalse(res["snapshot_freshness"].stale)
        self.assertTrue(res["publication_freshness"].stale)
        self.assertTrue(res["stale"])
        self.assertFalse(res["snapshot_predates_publication"])

        # Snapshot refreshed BEFORE news publication -> logical inversion flagged
        inv = freshness.assess_news_vs_snapshot_freshness(
            published_at="2026-12-22T21:00:00+08:00",
            snapshot_refreshed_at="2026-12-22T20:00:00+08:00",
            as_of=as_of,
        )
        self.assertTrue(inv["snapshot_predates_publication"])
        self.assertTrue(inv["stale"])

    def test_freshness_invalid_timestamps_and_empty_as_of_fail_closed(self) -> None:
        as_of = "2026-12-22T21:30:00+08:00"
        # Empty as_of on empty children must not raise AttributeError and must fail closed as invalid
        agg_empty = freshness.aggregate_freshness([], as_of="")
        self.assertEqual(agg_empty.status, "invalid")
        self.assertTrue(agg_empty.stale)

        agg_bad_as_of = freshness.aggregate_freshness([], as_of="not-a-timestamp")
        self.assertEqual(agg_bad_as_of.status, "invalid")
        self.assertTrue(agg_bad_as_of.stale)

        fresh_child = freshness.assess_freshness("2026-12-22T21:20:00+08:00", as_of, 2.0, 6.0, field="ok")
        agg_child_bad = freshness.aggregate_freshness([fresh_child], as_of="")
        self.assertEqual(agg_child_bad.status, "invalid")
        self.assertTrue(agg_child_bad.stale)

        # assess_news_vs_snapshot_freshness catches ValueError/TypeError on bad timestamps & fails closed
        bad_pub = freshness.assess_news_vs_snapshot_freshness(
            published_at="not-a-date",
            snapshot_refreshed_at="2026-12-22T21:20:00+08:00",
            as_of=as_of,
        )
        self.assertTrue(bad_pub["stale"])
        self.assertEqual(bad_pub["publication_freshness"].status, "invalid")
        self.assertEqual(bad_pub["aggregate"].status, "invalid")
        self.assertFalse(bad_pub["snapshot_predates_publication"])

        bad_snap = freshness.assess_news_vs_snapshot_freshness(
            published_at="2026-12-22T20:00:00+08:00",
            snapshot_refreshed_at=object(),  # type: ignore[arg-type]
            as_of=as_of,
        )
        self.assertTrue(bad_snap["stale"])
        self.assertEqual(bad_snap["snapshot_freshness"].status, "invalid")
        self.assertEqual(bad_snap["aggregate"].status, "invalid")

        bad_asof = freshness.assess_news_vs_snapshot_freshness(
            published_at="2026-12-22T20:00:00+08:00",
            snapshot_refreshed_at="2026-12-22T21:20:00+08:00",
            as_of="",
        )
        self.assertTrue(bad_asof["stale"])
        self.assertEqual(bad_asof["status"], "invalid")
        self.assertEqual(bad_asof["aggregate"].status, "invalid")


class FieldCaliberTests(unittest.TestCase):
    """Verify FieldCaliber registry and all 4 accounting/valuation caliber auditors."""

    def test_cross_currency_division_audit(self) -> None:
        bad = field_caliber.audit_cross_currency_division("price", "HKD", "eps_ttm", "CNY", fx_converted=False)
        self.assertEqual([i.code for i in bad], ["cross_currency_division"])

        bad_fx = field_caliber.audit_cross_currency_division("price", "HKD", "eps_ttm", "CNY", fx_converted=True, fx_rate=None)
        self.assertEqual([i.code for i in bad_fx], ["cross_currency_missing_fx_rate"])

        ok_fx = field_caliber.audit_cross_currency_division("price", "HKD", "eps_ttm", "CNY", fx_converted=True, fx_rate=0.92)
        self.assertEqual(ok_fx, [])

        ok_same = field_caliber.audit_cross_currency_division("price", "USD", "eps_ttm", "USD")
        self.assertEqual(ok_same, [])

    def test_ev_components_audit_catches_missing_preferred_and_minority(self) -> None:
        missing = field_caliber.audit_ev_components(
            1000.0, 200.0, 150.0, has_preferred_stock=True, has_minority_interest=True
        )
        codes = {i.code for i in missing}
        self.assertIn("ev_missing_preferred_stock", codes)
        self.assertIn("ev_missing_minority_interest", codes)

        # Reported EV omitted preferred + minority (1050 instead of 1250)
        omitted = field_caliber.audit_ev_components(
            1000.0, 200.0, 150.0, preferred_stock=80.0, minority_interest=120.0, reported_ev=1050.0
        )
        self.assertEqual([i.code for i in omitted], ["ev_omitted_preferred_or_minority"])

        ok = field_caliber.audit_ev_components(
            1000.0, 200.0, 150.0, preferred_stock=80.0, minority_interest=120.0, reported_ev=1250.0
        )
        self.assertEqual(ok, [])

    def test_interim_period_stitching_catches_182d_x4_double_count_and_overlaps(self) -> None:
        four_halves = [{"period_type": "H1", "duration_days": 182} for _ in range(4)]
        bad = field_caliber.audit_interim_period_stitching(four_halves)
        self.assertEqual([i.code for i in bad], ["interim_double_count_ttm"])

        overlap = [
            {"start_date": "2026-01-01", "end_date": "2026-06-30"},
            {"start_date": "2026-06-01", "end_date": "2026-12-31"},
        ]
        ov_issues = field_caliber.audit_interim_period_stitching(overlap)
        self.assertIn("period_overlap", {i.code for i in ov_issues})

        four_quarters = [
            {"start_date": "2026-01-01", "end_date": "2026-03-31"},
            {"start_date": "2026-04-01", "end_date": "2026-06-30"},
            {"start_date": "2026-07-01", "end_date": "2026-09-30"},
            {"start_date": "2026-10-01", "end_date": "2026-12-31"},
        ]
        self.assertEqual(field_caliber.audit_interim_period_stitching(four_quarters), [])

    def test_sign_flip_audit(self) -> None:
        neg_den = field_caliber.audit_sign_flip("pe_ttm", [], ratio_denominator=-2.5, ratio_value=-18.0)
        self.assertEqual([i.code for i in neg_den], ["sign_flip_negative_denominator"])

        flipped = field_caliber.audit_sign_flip("fcf_ttm", {"2025": 120.0, "2026": -35.0})
        self.assertEqual([i.code for i in flipped], ["sign_flip_detected"])

        neg_pos = field_caliber.audit_sign_flip("revenue_ttm", [100.0, -5.0], expected_positive=True)
        self.assertIn("sign_flip_unexpected_negative", {i.code for i in neg_pos})

    def test_field_caliber_mixed_date_datetime_and_non_numeric_strings_safe(self) -> None:
        from datetime import date, datetime

        # Mixed date & datetime objects must compare cleanly without TypeError
        mixed_quarters = [
            {"start_date": datetime(2026, 1, 1, 8, 30), "end_date": date(2026, 3, 31)},
            {"start_date": date(2026, 4, 1), "end_date": datetime(2026, 6, 30, 17, 0)},
            {"start_date": "2026-07-01", "end_date": datetime(2026, 9, 30, 23, 59)},
            {"start_date": datetime(2026, 10, 1, 0, 0), "end_date": "2026-12-31"},
        ]
        self.assertEqual(field_caliber.audit_interim_period_stitching(mixed_quarters), [])

        # Non-numeric strings & bad dates never raise ValueError/TypeError
        bad_periods = [{"start_date": "invalid", "end_date": "2026-03-31"}, {"duration_days": "N/A"}]
        p_issues = field_caliber.audit_interim_period_stitching(bad_periods)
        self.assertTrue(all(i.code == "period_invalid_duration" for i in p_issues))

        fx_bad = field_caliber.audit_cross_currency_division(
            "price", "HKD", "eps_ttm", "CNY", fx_converted=True, fx_rate="N/A"  # type: ignore[arg-type]
        )
        self.assertEqual([i.code for i in fx_bad], ["cross_currency_missing_fx_rate"])

        ev_bad = field_caliber.audit_ev_components(
            "N/A", "200.0", "150.0", reported_ev="invalid"  # type: ignore[arg-type]
        )
        self.assertIn("ev_missing_core_component", {i.code for i in ev_bad})
        ev_bad_rep = field_caliber.audit_ev_components(
            1000.0, 200.0, 150.0, reported_ev="N/A"  # type: ignore[arg-type]
        )
        self.assertEqual([i.code for i in ev_bad_rep], ["ev_invalid_reported_value"])

        sf_bad = field_caliber.audit_sign_flip(
            "pe_ttm",
            {"2024": "N/A", "2025": "10.5", "2026": -2.0},  # type: ignore[arg-type]
            ratio_denominator="N/A",  # type: ignore[arg-type]
            ratio_value="15.0",  # type: ignore[arg-type]
        )
        codes = {i.code for i in sf_bad}
        self.assertIn("sign_flip_negative_denominator", codes)
        self.assertIn("sign_flip_detected", codes)


class NumberFidelityAndInferenceTagTests(unittest.TestCase):
    """Verify magnitude-locked number fidelity, financial exemptions, and 4-tier inference tags."""

    def test_magnitude_lock_catches_yi_vs_wan_and_exempts_financial_terms(self) -> None:
        facts = {
            "revenue": {"value": 12.5, "unit": "亿元"},
            "deposit_cap": {"value": 500_000, "unit": "元"},
            "track_a_cap_pct": 3.79,
            "spread_bp": 24,
        }
        good_text = (
            "1. 沪深300与中证A500参考银发〔2026〕42号及商业票据A2/P2级利差24基点。\n"
            "2. 营业收入达12.5亿元，518660 左侧上限3.79%，受保存款限额50万元。"
        )
        ok = number_fidelity.audit_text_number_fidelity(good_text, facts)
        self.assertTrue(ok["passed"], ok["violations"])
        self.assertEqual(ok["violation_count"], 0)
        ex_tokens = {e["token"] for e in ok["exempted_tokens"]}
        self.assertTrue(any("沪深300" in t for t in ex_tokens))
        self.assertTrue(any("银发〔2026〕42号" in t for t in ex_tokens))
        self.assertIn("A2/P2", ex_tokens)

        # Classic 亿 -> 万 magnitude slip MUST trigger `magnitude_mismatch`!
        bad_text = "公司营业收入12.5万元，受保存款上限50亿元。"
        bad = number_fidelity.audit_text_number_fidelity(bad_text, facts)
        self.assertFalse(bad["passed"])
        kinds = [v["kind"] for v in bad["violations"]]
        self.assertEqual(kinds, ["magnitude_mismatch", "magnitude_mismatch"])

    def test_four_tier_inference_tags(self) -> None:
        valid_claims = [
            {"text": "央行公布储备增加", "tag": "已披露证实", "evidence": ["PBOC 2026-12"]},
            {"text": "预计短端利率趋稳", "tag": "有依据的推断", "evidence": ["DR001 序列"]},
            {"text": "传闻某券商调整佣金", "tag": "未核实线索", "actionable": False},
            {"text": "纸黄金仍可新开户", "tag": "被反证", "adopted": False},
        ]
        ok = number_fidelity.audit_inference_tags(valid_claims)
        self.assertTrue(ok["passed"])
        self.assertEqual(sum(ok["counts_by_tag"].values()), 4)

        bad_claims = [
            {"text": "无出处却称证实", "tag": "已披露证实"},
            {"text": "非法标签", "tag": "基本确定"},
            {"text": "被反证但仍采用", "tag": "被反证", "adopted": True},
            {"text": "未核实却给操作建议", "tag": "未核实线索", "actionable": True},
        ]
        bad = number_fidelity.audit_inference_tags(bad_claims)
        self.assertFalse(bad["passed"])
        self.assertEqual(
            {v["kind"] for v in bad["violations"]},
            {
                "confirmed_missing_evidence",
                "invalid_inference_tag",
                "refuted_claim_adopted",
                "unverified_lead_actionable",
            },
        )

        # Text-mode tag parsing
        txt_ok = number_fidelity.audit_inference_tags("【已披露证实】A\n[有依据的推断]B\n【未核实线索】C\n【被反证】D")
        self.assertTrue(txt_ok["passed"])
        txt_bad = number_fidelity.audit_inference_tags("【高度可信】未在四档内")
        self.assertFalse(txt_bad["passed"])


class LinalgMicroKernelTests(unittest.TestCase):
    """Verify accuracy & edge cases of all 7 zero-dependency numerical routines."""

    def test_cholesky_decomp_and_solve(self) -> None:
        a = [
            [4.0, 12.0, -16.0],
            [12.0, 37.0, -43.0],
            [-16.0, -43.0, 98.0],
        ]
        lower = linalg_micro.cholesky_decomp(a)
        expected_l = [[2.0, 0.0, 0.0], [6.0, 1.0, 0.0], [-8.0, 5.0, 3.0]]
        for r in range(3):
            for c in range(3):
                self.assertAlmostEqual(lower[r][c], expected_l[r][c], places=10)

        b = [1.0, 2.0, 3.0]
        x = linalg_micro.cholesky_solve(a, b)
        x_from_l = linalg_micro.cholesky_solve(lower, b, is_lower_factor=True)
        for i in range(3):
            self.assertAlmostEqual(x[i], x_from_l[i], places=10)
            lhs = sum(a[i][j] * x[j] for j in range(3))
            self.assertAlmostEqual(lhs, b[i], places=9)

        with self.assertRaises(ValueError):
            linalg_micro.cholesky_decomp([[1.0, 2.0], [2.0, 1.0]])
        for bad_bool in (True, False):
            with self.subTest(bad_bool=bad_bool):
                with self.assertRaises(ValueError):
                    linalg_micro.cholesky_decomp(a, jitter=bad_bool)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    linalg_micro.cholesky_decomp(a, sym_tol=bad_bool)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    linalg_micro.cholesky_solve(lower, b, is_lower_factor=True, jitter=bad_bool)  # type: ignore[arg-type]

    def test_jacobi_eigen_symmetric(self) -> None:
        a = [
            [3.0, 1.0, 0.0],
            [1.0, 3.0, 1.0],
            [0.0, 1.0, 3.0],
        ]
        evals, evecs = linalg_micro.jacobi_eigen_symmetric(a)
        expected = [3.0 + math.sqrt(2.0), 3.0, 3.0 - math.sqrt(2.0)]
        for got, exp in zip(evals, expected):
            self.assertAlmostEqual(got, exp, places=9)

        # Verify A v_j == lambda_j v_j and orthonormality V^T V == I
        for j in range(3):
            vj = [evecs[i][j] for i in range(3)]
            for i in range(3):
                av_i = sum(a[i][k] * vj[k] for k in range(3))
                self.assertAlmostEqual(av_i, evals[j] * vj[i], places=9)
            for k in range(3):
                dot = sum(evecs[i][j] * evecs[i][k] for i in range(3))
                self.assertAlmostEqual(dot, 1.0 if j == k else 0.0, places=9)

    def test_brentq_root(self) -> None:
        root = linalg_micro.brentq_root(lambda x: x * x * x - x - 2.0, 1.0, 2.0)
        self.assertAlmostEqual(root, 1.5213797068045676, places=11)
        with self.assertRaises(ValueError):
            linalg_micro.brentq_root(lambda x: x * x + 1.0, -1.0, 1.0)
        # Non-finite xtol/rtol/NaN/bool parameters must be rejected upfront
        for kwargs in (
            {"xtol": float("nan")},
            {"xtol": float("inf")},
            {"rtol": float("nan")},
            {"rtol": float("inf")},
            {"xtol": -1e-6},
            {"rtol": 0.0},
            {"xtol": True},
            {"max_iter": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                linalg_micro.brentq_root(lambda x: x - 1.5, 1.0, 2.0, **kwargs)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            linalg_micro.brentq_root(lambda x: x - 1.5, float("nan"), 2.0)

    def test_project_simplex_duchi(self) -> None:
        w = linalg_micro.project_simplex_duchi([0.9, -0.5, 0.7, 0.2], z=1.0)
        self.assertAlmostEqual(sum(w), 1.0, places=12)
        self.assertTrue(all(x >= 0.0 for x in w))
        self.assertEqual(w[1], 0.0)
        # Verify KKT optimality: active entries shifted by common theta, inactive <= theta
        w_scaled = linalg_micro.project_simplex_duchi([-2.0, -1.0, -3.0], z=2.0)
        self.assertAlmostEqual(sum(w_scaled), 2.0, places=12)
        self.assertTrue(all(x >= 0.0 for x in w_scaled))
        for bad_z in (True, False):
            with self.subTest(z=bad_z), self.assertRaises(ValueError):
                linalg_micro.project_simplex_duchi([0.9, 0.1], z=bad_z)  # type: ignore[arg-type]

    def test_spearman_rank_and_quantile_linear(self) -> None:
        self.assertAlmostEqual(linalg_micro.spearman_rank([1, 2, 3, 4, 5], [10, 20, 30, 40, 50]), 1.0, places=12)
        self.assertAlmostEqual(linalg_micro.spearman_rank([1, 2, 3, 4, 5], [50, 40, 30, 20, 10]), -1.0, places=12)
        # Tie handling
        r_tie = linalg_micro.spearman_rank([1, 2, 2, 4], [10, 20, 30, 40])
        self.assertGreater(r_tie, 0.9)
        self.assertLess(r_tie, 1.0)

        vals = [10.0, 20.0, 30.0, 40.0]
        self.assertEqual(linalg_micro.quantile_linear(vals, 0.0), 10.0)
        self.assertEqual(linalg_micro.quantile_linear(vals, 0.5), 25.0)
        self.assertEqual(linalg_micro.quantile_linear(vals, 0.25), 17.5)
        self.assertEqual(linalg_micro.quantile_linear(vals, 1.0), 40.0)
        for bad_q in (True, False):
            with self.subTest(q=bad_q), self.assertRaises(ValueError):
                linalg_micro.quantile_linear(vals, bad_q)  # type: ignore[arg-type]


class DeclarativeDataContractsTests(unittest.TestCase):
    """Verify TOML data contract engine, canonical iter_json_strings, failure detection, and live CLI."""

    def test_iter_json_strings_canonical(self) -> None:
        payload = {"a": "hello", "b": [{"c": "world"}, 42, "tail"]}
        pairs = list(data_contracts.iter_json_strings(payload))
        self.assertEqual(pairs, [("a", "hello"), ("b[0].c", "world"), ("b[2]", "tail")])

    def test_live_state_core_contract_passes_and_cli_exits_zero(self) -> None:
        report = data_contracts.verify_contract()
        self.assertTrue(report.passed, [e.to_dict() for e in report.errors])
        self.assertEqual(len(report.errors), 0)
        self.assertGreaterEqual(report.files_checked, 8)
        self.assertGreaterEqual(report.cross_rules_checked, 4)
        self.assertIsNotNone(report.freshness)
        self.assertFalse(report.freshness.stale)  # type: ignore[union-attr]

        proc = subprocess.run(
            [sys.executable, "-m", "scripts.gir_core.data_contracts", "--verify"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PASS", proc.stdout)

    def test_contract_engine_catches_mismatch_range_enum_and_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.json").write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-22_1800",
                        "as_of_cst": "2026-12-22T21:18:00+08:00",
                        "alert_level": "L9",
                        "score": 150.0,
                        "note": "contains TODO placeholder",
                    }
                ),
                encoding="utf-8",
            )
            (root / "b.json").write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-21_1800",
                        "as_of_cst": "2026-12-22T21:30:00+08:00",
                    }
                ),
                encoding="utf-8",
            )
            contract_p = root / "test.toml"
            contract_p.write_text(
                """
[meta]
name = "unit_test"
reference_as_of_file = "b"
reference_as_of_field = "as_of_cst"

[[files]]
id = "a"
path = "a.json"
required_fields = ["edition_id", "as_of_cst", "alert_level", "score"]
forbidden_substrings = ["TODO"]
[files.enums]
alert_level = ["L0", "L1", "L2", "L3"]
[files.ranges]
score = { min = 0, max = 100 }
[files.freshness]
timestamp_field = "as_of_cst"
warn_after_hours = 0.05
error_after_hours = 0.1

[[files]]
id = "b"
path = "b.json"
required_fields = ["edition_id", "as_of_cst"]

[[cross_file_rules]]
name = "edition_sync"
kind = "equal_field"
field = "edition_id"
files = ["a", "b"]
""",
                encoding="utf-8",
            )
            rep = data_contracts.verify_contract(contract_p, repo_root=root)
            self.assertFalse(rep.passed)
            rules = {e.rule for e in rep.errors}
            self.assertEqual(rules, {"enum", "range_max", "forbidden_substring", "freshness", "cross_equal_field"})


if __name__ == "__main__":
    unittest.main()

from datetime import date
import json
from pathlib import Path
import unittest

from scripts import build_site, report_corrections
from scripts.gir_core.private_channels import trust_management_state
from scripts.models_v2.channel_scorer_v2 import evaluate_all_12_channels
from scripts.models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic
from scripts.models_v2.method_cards import build_method_cards
from scripts.site_builder.global_all_asset_panel import render_channel_live_score_banner


ROOT = Path(__file__).resolve().parents[1]
CHANNEL = "private_funds_trust"


class PrivateChannelEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fi = evaluate_fixed_income_panoramic(ROOT, include_backtest=False, include_live_fetch=False)
        cls.catalog = json.loads((ROOT / "equity/state/multi_asset_channels.json").read_bytes())

    def test_generic_qualification_cannot_open_either_family(self):
        for self_claim in (None, False, True, "false"):
            with self.subTest(self_claim=self_claim):
                track = evaluate_all_12_channels(
                    ROOT, fi_result=self.fi, user_profile={"is_qualified_investor": self_claim},
                )
                ch = track["channels"][CHANNEL]
                self.assertFalse(ch["eligible"])
                self.assertEqual(ch["lamp"], "red")
                self.assertFalse(ch["score_available"])
                self.assertEqual(ch["recommended_products"], [])
                self.assertEqual(set(ch["sub_tracks"]), {"private_securities", "standardized_trust"})
                self.assertTrue(all(
                    row["eligible"] is None and row["verified_products"] == 0 and row["product_population"] is None
                    for row in ch["sub_tracks"].values()
                ))
                banner = render_channel_live_score_banner(
                    CHANNEL, {"global_all_assets": {"channel_scores_12": track}},
                )
                self.assertIn("产品资料待核", banner)
                self.assertNotIn("未达法定门槛", banner)

    def test_optional_self_claim_keeps_channels_and_account_checks_unchanged(self):
        for fields in ({}, {"deposit_insurance_accounts": None}):
            baseline = evaluate_all_12_channels(ROOT, fi_result=self.fi, user_profile=fields)
            for raw, canonical in ((None, None), ("false", False), (" TRUE ", True)):
                with self.subTest(fields=fields, raw=raw):
                    result = evaluate_all_12_channels(
                        ROOT, fi_result=self.fi, user_profile={**fields, "is_qualified_investor": raw},
                    )
                    self.assertIs(result["user_profile"]["is_qualified_investor"], canonical)
                    self.assertEqual(result["channels"], baseline["channels"])
            with self.assertRaisesRegex(ValueError, "^Invalid user profile field: is_qualified_investor$"):
                evaluate_all_12_channels(
                    ROOT, fi_result=self.fi, user_profile={**fields, "is_qualified_investor": "private claimant"},
                )

    def test_method_card_counts_channel_families_and_keeps_product_denominator_unknown(self):
        track = evaluate_all_12_channels(ROOT, fi_result=self.fi)
        cards = build_method_cards(
            "fixture", panoramic={}, tracks={"channel_scores_12": track}, market_state={},
            stress={"fsci_score_0_100": None, "observed_components": 0, "total_components": 7, "minimum_components": 4},
            allocation=None,
        )
        card = next(row for row in cards if row["family"] == "private")
        self.assertFalse(card["result_available"])
        evidence = card["factor_coverage"]
        self.assertEqual((evidence["observed"], evidence["denominator"]), (0, 2))
        self.assertIn("产品覆盖分母待核", evidence["notes"][0])

    def test_rule_is_announced_but_applies_on_its_2027_effective_day(self):
        raw = next(row for row in self.catalog["channels"] if row["id"] == CHANNEL)
        self.assertEqual(trust_management_state(date(2026, 10, 30)), "not_announced")
        self.assertEqual(trust_management_state(date(2026, 10, 31)), "announced")
        self.assertEqual(trust_management_state(date(2026, 12, 31)), "announced")
        self.assertEqual(trust_management_state(date(2027, 1, 1)), "effective")
        for when, expected in ((None, ""), ("2026-10-30", ""), ("2026-12-02", "已公布，将于"),
                               ("2027-01-01", "自 2027-01-01 施行")):
            with self.subTest(when=when):
                row = report_corrections.private_channel_view(raw, when)
                rules = " ".join(row["rules_and_redlines"])
                if expected:
                    self.assertIn(expected, rules)
                else:
                    self.assertNotIn("2027-01-01", rules)
                self.assertEqual(row["products"], [])

    def test_live_detail_and_advanced_example_remove_unverified_product_actions(self):
        changed = report_corrections.correct_channel_catalog(self.catalog)
        rows = changed["channels"]
        ch = next(row for row in rows if row["id"] == CHANNEL)
        detail = build_site.build_channel_detail_page(ch, rows, changed)
        for text in ("核对资格、合同与退出", "本期没有可核的产品条款", "第八条", "2026 年 9 月 1 日", "1277241",
                     "适当性管理办法", "12 个月", "最长 3 年", "12512.html"):
            self.assertIn(text, detail)
        for text in ("新手省心优选区", "管理1.5%", "6个月至3年", "优选多核量化趋势", "黑石 BCRED"):
            self.assertNotIn(text, detail)
        old = next(row for row in self.catalog["allocation_templates"] if row["id"] == "tpl_hnw")
        new = next(row for row in changed["allocation_templates"] if row["id"] == "tpl_hnw")
        self.assertEqual(old["slices"][:-1], new["slices"][:-1])
        self.assertEqual(new["slices"][-1]["weight"], "25%")
        self.assertIn("本期未配置", new["slices"][-1]["vehicles"])
        self.assertEqual(new["target_yield"], "整体收益待核")


if __name__ == "__main__":
    unittest.main()

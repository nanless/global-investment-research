import copy
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import unittest

from scripts.gir_core import deposit_insurance as core_di
from scripts.models_v2.channel_scorer_v2 import evaluate_all_12_channels, evaluate_fixed_income_panoramic
from scripts.models_v2.deposit_insurance import compare_deposit_accounts
from scripts.models_v2.method_cards import _file_signatures


ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 5, 20)
SCOPE = {"institution_id": "911000001000013428", "depositor_id": "anonymous-person", "balance_date": DAY.isoformat()}


def packet():
    rows = [
        {**SCOPE, "currency": "CNY", "eligible_domestic_personal_deposit": True,
         "account_id": alias, "principal_rmb": principal, "interest_rmb": interest}
        for alias, principal, interest in (("branch-a-deposit", "300000", "2850"),
                                            ("branch-b-deposit", "197000", "1871.50"))
    ]
    return {**SCOPE, "all_insured_cny_accounts_reported": True, "no_insured_foreign_deposits": True,
            "accounts": rows}


BANKS = (
    ("911000001000013428", "中国银行股份有限公司"),
    ("91100000100003962T", "中国工商银行股份有限公司"),
    ("911100001000054748", "中国农业银行股份有限公司"),
    ("911100001000044477", "中国建设银行股份有限公司"),
    ("9131000010000595XD", "交通银行股份有限公司"),
    ("9111000071093465XC", "中国邮政储蓄银行股份有限公司"),
)


def bank_packet(key, name):
    p = packet()
    p.update(institution_id=key, institution_name=name)
    for row in p["accounts"]:
        row.update(institution_id=key, deposit_contract={
            "verified": True, "debtor_id": key, "debtor_name": name,
            "jurisdiction": "CN-mainland", "outlet_type": "bank",
        })
    return p


def compare(p):
    return compare_deposit_accounts(p, as_of_date=DAY)


class DepositLimitTests(unittest.TestCase):
    def test_method_card_binds_account_comparison_source(self):
        path = "models_v2/deposit_insurance.py"
        files, digest = _file_signatures("channel_scorer_v2", {})
        self.assertEqual(files[path], sha256((ROOT / "scripts" / path).read_bytes()).hexdigest())
        _, changed = _file_signatures("channel_scorer_v2", {path: "0" * 64})
        self.assertNotEqual(changed, digest)

    def test_exact_parent_and_verified_domestic_contract_required(self):
        for key, name in BANKS[2:]:
            p = bank_packet(key, name)
            for bad in (None, "", name + "上海分行", "中国建设银行（亚洲）股份有限公司"):
                self.assertIsNone(compare({**p, "institution_name": bad})["exceeds_limit"])
            for bad in (None, {}, {"verified": "true"}, {"jurisdiction": "HK"},
                        {"debtor_name": name + "村镇银行"}, {"debtor_id": BANKS[0][0]},
                        {"outlet_type": "overseas_branch"}, {"outlet_type": "postal_agent"}):
                modified = copy.deepcopy(p)
                row = modified["accounts"][1]
                if bad is None:
                    del row["deposit_contract"]
                elif not bad:
                    row["deposit_contract"] = {}
                else:
                    row["deposit_contract"].update(bad)
                result = compare(modified)
                self.assertIsNone(result["exceeds_limit"])
                self.assertEqual(result["complete_account_count"], 1)
                self.assertEqual(result["known_subtotal_rmb"], "302850.00")
                self.assertIn("deposit_contract_unverified", result["issues"])
            for row in p["accounts"]:
                row["institution_name"] = name + "其他法人"
            self.assertEqual(compare(p)["known_subtotal_rmb"], "0.00")

    def test_postal_agent_needs_confirmed_mandate_to_the_same_legal_person(self):
        for key, name in (BANKS[-1], BANKS[2]):
            p = bank_packet(key, name)
            contract = p["accounts"][1]["deposit_contract"]
            contract["outlet_type"] = "postal_agent"
            for mandate in (None, {"principal_id": key}, {"verified": True, "principal_name": "中国邮政集团",
                            "principal_id": key}, {"verified": True, "principal_name": name, "principal_id": "outlet"}):
                contract["postal_mandate"] = mandate
                self.assertEqual(compare(p)["known_subtotal_rmb"], "302850.00")
            contract["postal_mandate"] = {"verified": True, "principal_id": key, "principal_name": name}
            self.assertIs(compare(p)["exceeds_limit"], True if key == BANKS[-1][0] else None)
            contract["outlet_type"] = "bank"
            self.assertIsNone(compare(p)["exceeds_limit"])

    def test_misplaced_or_conflicting_outlet_claims_cannot_override_contract(self):
        key, name = BANKS[-1]
        p = bank_packet(key, name)
        self.assertEqual(compare({**p, "outlet_type": "postal_agent"})["known_subtotal_rmb"], "0.00")
        p["accounts"][0]["outlet_type"] = "postal_agent"
        self.assertEqual(compare(p)["known_subtotal_rmb"], "198871.50")
        p["accounts"][1]["deposit_contract"]["principal_name"] = "中国邮政集团"
        self.assertEqual(compare(p)["known_subtotal_rmb"], "0.00")

    def test_new_keys_remain_partial_for_foreign_balances_and_missing_interest(self):
        for key, name in BANKS[2:]:
            p = bank_packet(key, name)
            p["no_insured_foreign_deposits"] = False
            self.assertFalse(compare(p)["complete"])
            self.assertTrue(compare(p)["exceeds_limit"])
            del p["accounts"][1]["interest_rmb"]
            self.assertIsNone(compare(p)["exceeds_limit"])
            for record in [p, *p["accounts"]]:
                record["balance_date"] = "2018-01-01"
            self.assertEqual(compare(p)["known_subtotal_rmb"], "0.00")

    def test_exact_fen_and_boundary(self):
        p = packet()
        for value, excess, outcome in (("149.99", "0.00", False), (150, "0.00", False),
                                       ("150.01", "0.01", True), ("1871.50", "1721.50", True)):
            with self.subTest(value=value):
                p["accounts"][1]["interest_rmb"] = value
                r = compare(p)
                self.assertTrue(r["complete"])
                self.assertEqual((r["known_excess_rmb"], r["exceeds_limit"]), (excess, outcome))
        self.assertEqual(r["known_subtotal_rmb"], "501721.50")

    def test_foreign_and_incomplete_scope(self):
        for flag in ("all_insured_cny_accounts_reported", "no_insured_foreign_deposits"):
            for value in (False, None, 1, "true"):
                with self.subTest(flag=flag, value=value):
                    p = packet()
                    p[flag] = value
                    r = compare(p)
                    self.assertFalse(r["complete"])
                    self.assertTrue(r["exceeds_limit"])
                    p["accounts"].pop()
                    self.assertIsNone(compare(p)["exceeds_limit"])
        p = packet()
        p["accounts"][1]["currency"] = "USD"
        self.assertEqual(compare(p)["known_subtotal_rmb"], "302850.00")
        self.assertFalse(compare(p)["complete"])

    def test_duplicate_rows_quarantined_in_both_orders(self):
        p = packet()
        p["accounts"].append({**p["accounts"][0], "principal_rmb": "900000"})
        for rows in (p["accounts"], list(reversed(p["accounts"]))):
            r = compare({**p, "accounts": rows})
            self.assertEqual(r["known_subtotal_rmb"], "198871.50")
            self.assertIsNone(r["exceeds_limit"])

    def test_missing_interest_unknown_and_invalid_money(self):
        for value in (None, "-0.01", "2.001", 0.1, False, "NaN", "Infinity", "1e3", {}):
            with self.subTest(value=value):
                p = packet()
                p["accounts"][1]["interest_rmb"] = value
                r = compare(p)
                self.assertEqual(r["known_subtotal_rmb"], "499850.00")
                self.assertEqual(r["complete_account_count"], 1)
                self.assertIsNone(r["exceeds_limit"])

    def test_scope_eligibility_and_identity(self):
        for key, value in (("institution_id", "91100000100003962T"), ("depositor_id", "another"),
                           ("balance_date", "2026-05-19"), ("eligible_domestic_personal_deposit", "true"),
                           ("account_id", ""), ("currency", "USD")):
            with self.subTest(key=key):
                p = packet()
                p["accounts"][1][key] = value
                self.assertEqual(compare(p)["known_subtotal_rmb"], "302850.00")
                self.assertIsNone(compare(p)["exceeds_limit"])
        for key, value in (("institution_id", "中行北京分行"), ("institution_id", []),
                           ("balance_date", "2026-05-21"), ("balance_date", "abc"),
                           ("balance_date", "2014-01-01"), ("depositor_id", "")):
            p = packet()
            p[key] = value
            for row in p["accounts"]:
                row[key] = value
            self.assertEqual(compare(p)["known_subtotal_rmb"], "0.00")
            self.assertIsNone(compare(p)["exceeds_limit"])
        for p in (None, [], {}, {"accounts": []}):
            self.assertIsNone(compare(p)["exceeds_limit"])

    def test_second_legal_person_has_independent_scope(self):
        p = packet()
        for record in [p, *p["accounts"]]:
            record["institution_id"] = "91100000100003962T"
        self.assertEqual(compare(p)["institution"], "中国工商银行股份有限公司")
        self.assertTrue(compare(p)["complete"])


class DepositScorerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fi = evaluate_fixed_income_panoramic(ROOT, include_backtest=False)

    def score(self, profile):
        return evaluate_all_12_channels(ROOT, fi_result=self.fi, user_profile=profile)

    def test_six_legal_entities_through_the_channel_scorer(self):
        for key, name in BANKS:
            with self.subTest(name=name):
                p = bank_packet(key, name)
                result = self.score({"deposit_insurance_accounts": p})
                channel = result["channels"]["large_cds"]
                comp = channel["actuarial_metrics"]["deposit_account_comparison"]
                self.assertEqual((comp["institution"], comp["known_subtotal_rmb"], comp["known_excess_rmb"]),
                                 (name, "501721.50", "1721.50"))
                self.assertIs(comp["complete"], True)
                self.assertLessEqual(channel["score"], 51)
                encoded = json.dumps(result)
                for private in (key, "anonymous-person", "branch-a-deposit", "debtor_id", "deposit_contract"):
                    self.assertNotIn(private, encoded)
        for stray in ({"postal_mandate": {"principal_name": "private-subject"}},
                      {"deposit_contract": {"debtor_id": "private-subject"}}):
            result = self.score(stray)
            channel = result["channels"]["large_cds"]
            self.assertIsNone(channel["actuarial_metrics"]["single_bank_exceeds_50w"])
            self.assertNotIn("private-subject", json.dumps(result))

    def test_entry_point_priority_privacy_and_missing(self):
        p = packet()
        original = copy.deepcopy(p)
        for supplied in (p, None):
            result = self.score({"deposit_insurance_accounts": supplied, "single_bank_deposit_rmb": "unused"})
            channel = result["channels"]["large_cds"]
            comparison = channel["actuarial_metrics"]["deposit_account_comparison"]
            self.assertIs(comparison["exceeds_limit"], True if supplied else None)
            self.assertLessEqual(channel["score"], 51)
            self.assertNotIn("deposit_insurance_accounts", result["user_profile"])
            self.assertNotIn("single_bank_deposit_rmb", result["user_profile"])
            self.assertNotIn("branch-a-deposit", json.dumps(result))
            self.assertNotIn("anonymous-person", json.dumps(result))
        self.assertEqual(original, p)

    def test_misplaced_packet_or_row_neither_echoes_ids_nor_defaults_to_green(self):
        p = packet()
        for misplaced in (
            p, p["accounts"][0], {"accounts": p["accounts"], "single_bank_deposit_rmb": 5}, {"verified": True},
        ):
            with self.subTest(keys=list(misplaced)):
                result = self.score(misplaced)
                data = json.dumps(result)
                for sensitive in ("anonymous-person", "branch-a-deposit", "branch-b-deposit"):
                    self.assertNotIn(sensitive, data)
                channel = result["channels"]["large_cds"]
                metrics = channel["actuarial_metrics"]
                self.assertIsNone(metrics["single_bank_exceeds_50w"])
                self.assertLessEqual(channel["score"], 51)
                self.assertEqual(metrics["deposit_account_comparison"]["issues"], ["misplaced_account_fields"])
                self.assertNotIn("single_bank_deposit_rmb", result["user_profile"])

    def test_allowed_profile_only_uses_nested_packet_and_preserves_other_channels(self):
        normal = {"has_existing_usd": True, "fund_hold_days": 365, "years_to_retire": 10,
                  "is_qualified_investor": False, "has_mortgage": False, "mortgage_rate_pct": 2.8,
                  "horizon_years": 15, "marginal_tax_pct": 10}
        legacy = self.score(normal)
        p = packet()
        expected = self.score({**normal, "deposit_insurance_accounts": p})
        result = self.score({**normal, "deposit_insurance_accounts": p, "depositor_id": "extra-private-person",
                             "accounts": [{"account_id": "extra-private-account"}],
                             "custom_name": "extra-private-name"})
        self.assertEqual(expected, result)
        self.assertEqual(result["user_profile"], normal)
        self.assertNotIn("extra-private", json.dumps(result))
        for key in legacy["channels"].keys() - {"large_cds"}:
            self.assertEqual(result["channels"][key], legacy["channels"][key])

    def test_malformed_known_profile_fields_do_not_echo_private_objects(self):
        for key, private in (("has_mortgage", packet()), ("is_qualified_investor", "sensitive-person"),
                             ("horizon_years", {"note": "sensitive-person"})):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, f"^Invalid user profile field: {key}$"):
                    self.score({key: private, "deposit_insurance_accounts": packet()})

    def test_structured_profiles_reject_account_numbers_in_numeric_assumptions(self):
        for pool in ({"deposit_insurance_accounts": packet()}, packet()):
            for key, value in (("fund_hold_days", "9990000000000001"), ("fund_hold_days", "9990000000000001.25"),
                               ("years_to_retire", "9990000000000001"), ("mortgage_rate_pct", "9990000000000001"),
                               ("fund_hold_days", 12.5)):
                with self.subTest(key=key, value=value):
                    with self.assertRaisesRegex(ValueError, f"^Invalid user profile field: {key}$"):
                        self.score({**pool, key: value})
            result = self.score({**pool, "fund_hold_days": "0000000000000060"})
            self.assertEqual(result["user_profile"]["fund_hold_days"], 60)
            self.assertNotIn("0000000000000060", json.dumps(result))

    def test_legacy_amount_preserved(self):
        for amount, exceeded in ((500000, False), (500000.01, True)):
            result = self.score({"single_bank_deposit_rmb": amount})
            metrics = result["channels"]["large_cds"]["actuarial_metrics"]
            self.assertEqual(metrics["single_bank_exceeds_50w"], exceeded)
            self.assertNotIn("deposit_account_comparison", metrics)
            self.assertEqual(result["user_profile"]["single_bank_deposit_rmb"], amount)


class GirCoreDepositInsuranceAndCdLadderTests(unittest.TestCase):
    def test_multi_bank_safe_principal_cap_and_interest_overflow_warning(self):
        # 5Y @ 2.0% simple interest -> factor = 1.10 -> safe cap <= 454,545.45
        res = core_di.multi_bank_safe_principal_cap(2.0, 5.0, total_deposit_yuan=470000.0)
        self.assertAlmostEqual(res["max_safe_principal_per_bank_yuan"], 454545.45, places=2)
        self.assertLessEqual(res["max_safe_principal_per_bank_yuan"] * 1.10, 500000.0)
        self.assertEqual(res["max_safe_principal_floor_yuan"], 454545)
        self.assertTrue(res["interest_overflow_warning"])
        self.assertTrue(res["principal_within_cap_but_interest_overflows"])
        self.assertEqual(res["min_bank_count"], 2)
        self.assertAlmostEqual(res["single_bank_maturity_total_yuan"], 517000.0, places=2)
        self.assertAlmostEqual(res["interest_overflow_yuan"], 17000.0, places=2)

        # Safe principal inside cap -> 1 bank, no overflow warning
        safe = core_di.multi_bank_safe_principal_cap(2.0, 5.0, total_deposit_yuan=450000.0)
        self.assertFalse(safe["interest_overflow_warning"])
        self.assertEqual(safe["min_bank_count"], 1)
        self.assertEqual(safe["interest_overflow_yuan"], 0.0)

        # Large multi-bank deposit: 1.5M @ 2.0% 5Y -> maturity 1.65M -> needs ceil(1.65M/500k) = 4 banks
        large = core_di.multi_bank_safe_principal_cap(2.0, 5.0, total_deposit_yuan=1500000.0)
        self.assertEqual(large["min_bank_count"], 4)
        self.assertLessEqual(large["recommended_per_bank_principal_yuan"] * 1.10, 500000.0)

        # Exact half-up rounding edge: 917431.19 @ 3.0% 3Y (factor 1.09) -> 2 banks, tot/2 = 458715.595
        # Must floor to 458715.59 (<= max_safe_principal_per_bank_yuan), NEVER round up to 458715.60!
        edge = core_di.multi_bank_safe_principal_cap(3.0, 3.0, total_deposit_yuan=917431.19)
        self.assertEqual(edge["min_bank_count"], 2)
        self.assertEqual(edge["max_safe_principal_per_bank_yuan"], 458715.59)
        self.assertEqual(edge["recommended_per_bank_principal_yuan"], 458715.59)
        self.assertLessEqual(edge["recommended_per_bank_principal_yuan"], edge["max_safe_principal_per_bank_yuan"])
        self.assertLessEqual(edge["recommended_per_bank_principal_yuan"] * 1.09, 500000.0)

    def test_pboc_2027_cd_threshold_and_ladder_conservation(self):
        self.assertEqual(core_di.CD_MIN_THRESHOLD_CURRENT_YUAN, 200000)
        self.assertEqual(core_di.CD_MIN_THRESHOLD_2027_YUAN, 100000)
        self.assertEqual(core_di.CD_THRESHOLD_EFFECTIVE_DATE, "2027-03-21")
        self.assertEqual(core_di.cd_min_threshold_yuan("2027-03-20"), 200000)
        self.assertEqual(core_di.cd_min_threshold_yuan("2027-03-21"), 100000)
        self.assertEqual(core_di.cd_min_threshold_yuan("2028-01-01"), 100000)

        # ¥300,000 split into 3 rungs (¥100,000 each): fails 200k pre-2027-03-21, passes 100k on 2027-03-21
        pre = core_di.build_cd_ladder(300000, tenors_years=(1, 2, 3), as_of_date="2027-03-20")
        self.assertEqual(pre["cd_threshold_yuan"], 200000)
        self.assertFalse(pre["all_rungs_meet_cd_threshold"])
        self.assertEqual(pre["max_affordable_rungs_at_cd_threshold"], 1)

        post = core_di.build_cd_ladder(
            300001, tenors_years=(1, 2, 3), rates_pct=(1.50, 1.70, 1.90), as_of_date="2027-03-21"
        )
        self.assertEqual(post["cd_threshold_yuan"], 100000)
        self.assertTrue(post["all_rungs_meet_cd_threshold"])
        self.assertEqual(sum(r["principal_yuan"] for r in post["rungs"]), 300001)
        self.assertEqual(post["rungs"][0]["maturity_date"], "2028-03-21")
        self.assertEqual(post["rungs"][2]["maturity_date"], "2030-03-21")
        self.assertGreater(post["total_maturity_interest_yuan"], 0.0)

import unittest
from decimal import Decimal

from scripts.providers import convertible_call_history as history


class ConvertibleCallHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = history.load()

    def at(self, timestamp, clock="public"):
        return history.replay(self.data, timestamp, clock)

    def test_proposal_does_not_change_conversion_price_before_approval(self):
        proposal = self.at("2025-06-27T12:00:00+08:00")
        self.assertTrue(proposal["separate_downward_proposal_pending"])
        self.assertEqual(proposal["conversion_price_cny_per_share"], "6.12")

        pending = self.at("2025-07-07T12:00:00+08:00")
        self.assertEqual(pending["conversion_price_cny_per_share"], "6.12")
        self.assertTrue(pending["conversion_suspended_by_price_adjustment"])
        self.assertEqual(pending["scheduled_conversion_price_revision"]["new_price_cny"], "5.43")

        effective = self.at("2025-07-08T12:00:00+08:00")
        self.assertEqual(effective["conversion_price_cny_per_share"], "5.43")
        self.assertFalse(effective["conversion_suspended_by_price_adjustment"])
        self.assertIsNone(effective["scheduled_conversion_price_revision"])

    def test_index_and_project_receipt_do_not_supply_public_intraday_clock(self):
        cutoff = "2025-11-05T19:30:00+08:00"
        self.assertEqual(self.at(cutoff, "index")["call_phase"], "call_elected")
        self.assertEqual(self.at(cutoff)["call_phase"], "not_in_sample")
        self.assertEqual(self.at(cutoff, "received")["visible_sources"], [])
        self.assertEqual(self.at("2025-11-06T23:59:59+08:00")["call_phase"], "not_in_sample")
        self.assertEqual(self.at("2025-11-06T16:00:00+00:00")["call_phase"], "call_elected")

    def test_issued_schedule_and_actual_result_do_not_leak_back(self):
        decision = self.at("2025-11-10T12:00:00+08:00")
        self.assertEqual(decision["call_phase"], "call_elected")
        self.assertIsNone(decision["scheduled_call_terms"])
        planned = self.at("2025-11-29T12:00:00+08:00")
        self.assertEqual(planned["call_phase"], "terms_disclosed")
        self.assertEqual(planned["scheduled_call_terms"]["last_trade_date"], "2025-11-27")
        self.assertEqual(planned["scheduled_call_terms"]["last_conversion_date"], "2025-12-02")
        self.assertIsNone(self.at("2025-12-04T23:59:59+08:00")["outcome_as_reported"])
        actual = self.at("2025-12-05T00:00:00+08:00")
        self.assertEqual(actual["call_phase"], "outcome_reported")
        self.assertEqual(actual["outcome_as_reported"]["reported_gross_cash_total_cny"], "4452655.91")
        self.assertEqual(
            actual["disclosed_date_conflict"],
            {
                "result_notice_trade_suspend_date": "2025-12-28",
                "corroborated_trade_suspend_date": "2025-11-28",
            },
        )

    def test_announced_per_bond_cash_recomputes_without_rewriting_reported_total(self):
        complete = self.at("2026-12-03T01:02:59+08:00", "received")
        terms = complete["scheduled_call_terms"]
        gross, net = history.announced_cash(terms)
        self.assertEqual(gross, Decimal(terms["gross_cny_per_bond"]))
        self.assertEqual(net, Decimal(terms["individual_net_cny_per_bond_in_notice"]))
        result = complete["outcome_as_reported"]
        self.assertEqual(Decimal(result["redeemed_face_total_cny"]), 100 * result["redeemed_bonds"])
        calculated = gross * result["redeemed_bonds"]
        reported = Decimal(result["reported_gross_cash_total_cny"])
        self.assertEqual(calculated, Decimal("4452654.5370"))
        self.assertEqual(reported - calculated, Decimal("1.3730"))
        with self.assertRaisesRegex(ValueError, "explicit offset"):
            self.at("2025-11-29T12:00:00")


if __name__ == "__main__":
    unittest.main()

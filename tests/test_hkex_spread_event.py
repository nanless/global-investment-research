from datetime import date, timedelta
import unittest

from scripts.gir_core.events import cutoff_time, observed_surprise
from scripts.models_v2.hk_state_engine import _classify_hk_news_and_events
from scripts.providers import hkex_spread_event as history
from scripts.stock_news_trial import _by_security


class HKEXSpreadEventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = history.load()

    def test_dmr_uses_circular_versions_not_original_date_after_delay(self):
        original = history.public_case_as_of(self.archive, "2026-05-29T23:59:59+08:00")[history.DMR]
        self.assertEqual(original["status"], "scheduled")
        self.assertEqual(original["facts"]["scheduled_date"], "2026-06-08")

        delayed = history.public_case_as_of(self.archive, "2026-06-08T17:00:00+08:00")[history.DMR]
        self.assertEqual(delayed["status"], "delayed")
        self.assertEqual(delayed["facts"]["withdrawn_scheduled_date"], "2026-06-08")
        self.assertIsNone(delayed["facts"]["scheduled_date"])

        revised = history.public_case_as_of(self.archive, "2026-07-13T17:00:00+08:00")
        self.assertEqual(revised[history.DMR]["facts"]["scheduled_date"], "2026-07-13")
        self.assertFalse(revised[history.DMR]["facts"]["contract_quote_rules_change"])
        self.assertEqual(revised[history.CASH]["status"], "scheduled")
        self.assertNotIn("scheduled_date", revised[history.CASH]["facts"])

    def test_test_date_and_confirmed_implementation_stay_separate(self):
        july = history.public_case_as_of(self.archive, "2026-07-14T16:00:00+00:00")
        self.assertEqual(july[history.DMR]["status"], "effective")
        self.assertEqual(july[history.DMR]["facts"]["completion_confirmed_by"], "2026-07-14")
        self.assertEqual(july[history.CASH]["facts"]["test_date"], "2026-08-01")
        self.assertEqual(july[history.CASH]["facts"]["scheduled_date"], "2026-08-03")
        self.assertEqual(history.public_case_as_of(self.archive, "2026-08-03T10:00:00+08:00")[history.CASH]["status"], "scheduled")
        self.assertEqual(history.public_case_as_of(self.archive, "2026-11-07T00:00:00+08:00")[history.CASH]["facts"]["implemented_date"], "2026-08-03")

    def test_a_captured_historical_announcement_is_not_a_project_input_then(self):
        replayed = history.replay(self.archive, "2026-11-07T12:00:00+08:00")
        self.assertEqual(replayed["public_evidence_reconstruction"][history.CASH]["status"], "effective")
        self.assertEqual(replayed["model_visible_if_archive_loaded"], [])

        captured_after = max(cutoff_time(s["received_at"]) for s in self.archive["sources"]) + timedelta(seconds=1)
        known_now = history.replay(self.archive, captured_after.isoformat())["model_visible_if_archive_loaded"]
        self.assertEqual([event["event_id"] for event in known_now], [history.CASH])
        self.assertEqual(known_now[0]["time_precision"], "day")
        self.assertIsNone(observed_surprise(known_now[0]))
        self.assertTrue(all(exposure["direction"] == "uncertain" for exposure in known_now[0]["exposures"]))

    def test_visible_archive_adds_no_directional_market_or_security_shocks(self):
        latest_receive = max(cutoff_time(s["received_at"]) for s in self.archive["sources"])
        cutoff = (latest_receive + timedelta(seconds=1)).isoformat()
        day = date.fromisoformat(cutoff[:10])
        policy = {"event_records": self.archive["event_records"]}
        self.assertEqual(
            _classify_hk_news_and_events(policy, day, cutoff=cutoff),
            _classify_hk_news_and_events({}, day, cutoff=cutoff),
        )
        visible = history.replay(self.archive, cutoff)["model_visible_if_archive_loaded"]
        self.assertEqual(dict(_by_security(visible)), {})

    def test_mechanical_impact_applies_to_eligible_products_and_bounded_prices_only(self):
        effective = "2026-11-07T12:00:00+08:00"
        for asset, price in (("equity", "10.00"), ("reit", "0.51"), ("equity_warrant", "2.00")):
            with self.subTest(asset=asset, price=price):
                self.assertEqual(history.verified_tick_change(self.archive, effective, asset, price), {
                    "old_hkd": "0.010", "new_hkd": "0.005", "effective_date": "2026-08-03",
                })
        for asset, price in (
            ("equity", "0.50"), ("reit", "10.001"), ("etp", "3"),
            ("debt", "3"), ("exchange_traded_option", "3"), ("structured_product", "3"),
        ):
            with self.subTest(asset=asset, price=price):
                self.assertIsNone(history.verified_tick_change(self.archive, effective, asset, price))
        self.assertIsNone(history.verified_tick_change(self.archive, "2026-08-03T10:00:00+08:00", "equity", "3"))


if __name__ == "__main__":
    unittest.main()

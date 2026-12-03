"""Check the isolated weekly-watch sample against the formal news clock."""

from datetime import datetime, timedelta
from pathlib import Path
import re
from unittest import TestCase

from scripts.gir_core.events import cutoff_time, event_record_error
from scripts.gir_core.json_io import read_json
from scripts.stock_news_trial import eligible_events, forecasts


ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "research/nppa-game-approval-case/case.json"


class NppaGameApprovalCaseTests(TestCase):
    def setUp(self):
        self.case = read_json(CASE)

    def record(self, game):
        # The research file does not register event_records in any current feed.
        exposure = game["qualitative_exposure"]
        instrument = game["listed_issuer"]["instrument_id"]
        return {
            "event_id": game["isbn"],
            "revision": 1,
            "headline": game["title"],
            "summary": exposure["mechanism"],
            "source_url": self.case["sources"][self.case["approval_source"]]["url"],
            "source_kind": "authority",
            "status": "confirmed",
            "affected_markets": [instrument.split(":", 1)[0]],
            "date_cst": self.case["approval_on"],
            "published_at": self.case["conservative_publication_bound"],
            "received_at": game["issuer_exposure_known_at"],
            "exposures": [
                {**exposure, "instrument_id": instrument, "horizon_sessions": horizon}
                for horizon in (1, 5)
            ],
        }

    def test_day_precision_and_both_originals_precede_case_availability(self):
        case = self.case
        self.assertEqual(case["scope"], "weekly_watch_and_qualitative_exposure_only")
        self.assertEqual(case["page_publication_precision"], "day")
        close = datetime.fromisoformat(case["page_publication_day"]).date() + timedelta(days=1)
        self.assertEqual(case["conservative_publication_bound"], f"{close}T00:00:00+08:00")
        sources = case["sources"]
        old_cutoff = case["original_edition_cutoff"]
        self.assertEqual(case["approval_on"], case["page_publication_day"])
        self.assertLess(cutoff_time(old_cutoff), cutoff_time(sources[case["approval_source"]]["received_at"]))
        self.assertEqual(len(sources), 7)
        for row in sources.values():
            self.assertEqual(row["status"], 200)
            self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(row["bytes"], 0)
        for game in case["approved_cases"]:
            refs = case["approval_source"], game["listed_issuer"]["source"]
            known = max(cutoff_time(sources[key]["received_at"]) for key in refs)
            self.assertEqual(cutoff_time(game["issuer_exposure_known_at"]), known)
            record = self.record(game)
            self.assertIsNone(event_record_error(record))
            calendar = {"event_records": [record]}
            self.assertFalse(eligible_events(calendar, old_cutoff))
            self.assertFalse(eligible_events(calendar, (known - timedelta(microseconds=1)).isoformat()))
            self.assertEqual([event["event_id"] for event in eligible_events(calendar, known.isoformat())],
                             [game["isbn"]])

    def test_no_signed_model_change_for_verified_licenses(self):
        games = self.case["approved_cases"]
        base = 0.57
        rows = [
            {"key": game["listed_issuer"]["instrument_id"], "target": "absolute",
             "horizon": horizon, "price_probability": 0.54, "probability": base}
            for game in games for horizon in (1, 5)
        ]
        calendar = {"event_records": [self.record(game) for game in games]}
        latest = max(game["issuer_exposure_known_at"] for game in games)
        events = eligible_events(calendar, latest)
        self.assertEqual(len(events), 2)
        predictions = forecasts(rows, events)
        self.assertEqual(len(predictions), len(rows))
        for prediction in predictions.values():
            self.assertEqual(prediction["news"], base)
            self.assertEqual(prediction["news_and_surprise"], base)
            self.assertEqual(prediction["event_ids"], [])

    def test_product_identity_does_not_supply_current_fund_weight_or_a_pause(self):
        cases = self.case["approved_cases"]
        self.assertEqual([game["row"] for game in cases], [43, 152])
        self.assertEqual(self.case["approved_product_rows"], 205)
        self.assertEqual(len({game["approval_number"] for game in cases}), 2)
        for game in cases:
            self.assertTrue(re.fullmatch(r"978-[0-9]-[0-9]{3}-[0-9]{5}-[0-9]", game["isbn"]))
        self.assertEqual(self.case["withdrawal_check"]["status"], "same_product_and_operator_unverified")
        for related in self.case["related_evidence"]:
            self.assertLess(related["observation_day"], self.case["approval_on"])
            self.assertIn(related["weight_kind"], {"index_constituent_weight", "fund_holdings_weight"})

"""Cash-index observations must agree with the exchange session and edition cutoff."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "equity"))

from lint_equity import _check_market_index_quotes
from scripts.build_site import _resolve_multi_index_groups
from scripts.quote_sessions import snapshot_quote_timing


class SnapshotQuoteTimingTests(unittest.TestCase):
    def test_explicit_trade_day_uses_the_exchange_time_zone(self):
        cutoff = "2026-12-01T07:30:00+08:00"
        row = {"quote_date": "2026-11-30", "as_of": "2026-12-01T05:00:00+08:00", "quote_status": "官收"}
        self.assertEqual(snapshot_quote_timing(row, "us-stock", cutoff, []), ("2026-11-30", "官收", None))
        for field in ("quote_date", "observation_date"):
            with self.subTest(field=field):
                wrong_day = {field: "2026-11-27", "as_of": row["as_of"], "quote_status": "官收"}
                self.assertIn("与观察时间不一致", snapshot_quote_timing(wrong_day, "us-stock", cutoff, [])[2] or "")

    def test_carried_close_still_obeys_market_close_time(self):
        cutoff = "2026-11-30T11:45:00+08:00"
        scenarios = (
            ("a-share", {"quote_status": "沿用官收"}, "日终收盘晚于"),
            ("a-share", {"quote_status": "沿用报价"}, "日终收盘晚于"),
            ("a-share", {"stale": True}, "日终收盘晚于"),
            ("hk-stock", {"quote_status": "沿用午收"}, "午盘收盘晚于"),
            ("a-share", {"quote_status": "沿用盘中"}, None),
        )
        for market, fields, expected in scenarios:
            with self.subTest(market=market, fields=fields):
                row = {"quote_date": "2026-11-30", "as_of": "2026-11-30T11:30:00+08:00", **fields}
                _, status, problem = snapshot_quote_timing(row, market, cutoff, [])
                self.assertEqual(status, "沿用报价")
                if expected is None:
                    self.assertIsNone(problem)
                else:
                    self.assertIn(expected, problem or "")

        for stamp in ("2026-11-27T15:00:00+08:00", "2026-11-27"):
            row = {"quote_date": "2026-11-27", "as_of": stamp, "quote_status": "沿用官收"}
            self.assertEqual(snapshot_quote_timing(row, "a-share", cutoff, []), ("2026-11-27", "沿用报价", None))

        row = {"as_of": "2026-11-30 11:30 午收", "quote_status": "沿用报价"}
        self.assertEqual(snapshot_quote_timing(row, "a-share", cutoff, []), ("2026-11-30", "沿用报价", None))

    def test_regional_zone_uses_the_actual_seasonal_offset(self):
        for day, cutoff in (("2026-11-30", "2026-12-01T05:00:00+08:00"),
                            ("2026-07-01", "2026-07-02T04:00:00+08:00")):
            with self.subTest(day=day):
                row = {"quote_date": day, "as_of": f"{day} 16:00 America/New_York", "quote_status": "官收"}
                self.assertEqual(snapshot_quote_timing(row, "us-stock", cutoff, []), (day, "官收", None))
                row["as_of"] = row["as_of"].replace("New_York", "NewYok")
                self.assertIn("观察时间无效", snapshot_quote_timing(row, "us-stock", cutoff, [])[2])

    def test_invalid_observations_fail_lint_and_do_not_reach_the_portal(self):
        quotes = [
            {"id": "idx_sh000001", "value": 9876, "quote_date": "2026-11-27", "as_of": "2026-11-30 11:15 盘中"},
            {"id": "idx_sh000300", "value": 6789, "quote_status": "沿用官收", "as_of": "2026-11-30 11:30"},
        ]
        state = {
            "edition_id": "2026-11-30_1130", "as_of_cst": "2026-11-30T11:45:00+08:00",
            "markets": {"a_share": {"index_matrix": quotes}},
        }
        errors = _check_market_index_quotes(state)
        self.assertTrue(any("idx_sh000001" in error and "与观察时间不一致" in error for error in errors), errors)
        self.assertTrue(any("idx_sh000300" in error and "日终收盘晚于" in error for error in errors), errors)
        rows = _resolve_multi_index_groups({}, state, {})["a_share"]
        self.assertIsNone(rows[0]["value"])
        self.assertIsNone(rows[1]["value"])

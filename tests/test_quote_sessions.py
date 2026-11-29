"""Cash-index observations must agree with the exchange session and edition cutoff."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "equity"))

from lint_equity import _check_market_index_quotes
from scripts.build_site import _resolve_multi_index_groups
from scripts.quote_sessions import index_quote_market, snapshot_quote_timing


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

    def test_cash_intraday_requires_the_local_session_including_half_days(self):
        cutoff = "2026-12-01T08:00:00+08:00"
        half_days = [{
            "date_cst": "2026-11-27", "markets_affected": ["us_stock", "hk_stock"], "type": "half_day",
        }]
        scenarios = (
            ("a-share", "2026-11-30T05:00+08:00", False),
            ("a-share", "2026-11-30T11:45+08:00", False),
            ("a-share", "2026-11-30T11:30+08:00", True),
            ("a-share", "2026-11-30T13:00+08:00", True),
            ("hk-stock", "2026-11-30T11:45+08:00", True),
            ("hk-stock", "2026-11-30T12:30+08:00", False),
            ("hk-stock", "2026-11-27T12:30+08:00", False),
            ("us-stock", "2026-11-27T13:05-05:00", False),
            ("us-stock", "2026-11-27T13:00-05:00", True),
            ("us-stock", "2026-11-30T08:30-05:00", False),
            ("us-stock", "2026-11-30T09:30-05:00", True),
        )
        for market, stamp, accepted in scenarios:
            with self.subTest(market=market, stamp=stamp):
                row = {"as_of": stamp, "quote_status": "盘中"}
                reason = snapshot_quote_timing(row, market, cutoff, half_days)[2]
                self.assertEqual(reason, None if accepted else "该时点不在现金指数盘中发布窗口")

        vix = {"id": "idx_VIX", "value": 16.2, "as_of": "2026-11-30T04:30-05:00", "quote_status": "盘中"}
        gold = {"vix_live": 16.2, "vix_live_as_of": "2026-11-30 17:30"}
        self.assertIsNone(snapshot_quote_timing(vix, "us-stock", "2026-11-30 17:55", [], gold_snapshot=gold)[2])

    def test_off_session_cash_snapshot_cannot_bypass_the_portal_timing_check(self):
        cutoff = "2026-12-01T08:00:00+08:00"
        scenarios = (
            ("a-share", "2026-11-30T05:00:00+08:00"),
            ("a-share", "2026-11-30T18:00:00+08:00"),
            ("hk-stock", "2026-11-30T12:30:00+08:00"),
            ("us-stock", "2026-11-30T08:30:00-05:00"),
        )
        for market, stamp in scenarios:
            for status in ("实时快照", "报价快照", "", None):
                with self.subTest(market=market, status=status, stamp=stamp):
                    row = {"as_of": stamp, "quote_status": status}
                    self.assertIn("盘中发布窗口", snapshot_quote_timing(row, market, cutoff, [])[2] or "")

        for market, stamp, status, label in (
            ("a-share", "2026-11-30 11:30 午收", None, "午盘"),
            ("a-share", "2026-11-30T13:00:00+08:00", "", "盘口待核"),
            ("hk-stock", "2026-11-30T11:45:00+08:00", "实时快照", "盘中"),
            ("hk-stock", "2026-11-30T14:00:00+08:00", "报价快照", "盘口待核"),
            ("a-share", "2026-11-30 18:00 官收", "", "官收"),
            ("a-share", "2026-11-30", None, "盘口待核"),
        ):
            with self.subTest(market=market, stamp=stamp, status=status):
                row = {"as_of": stamp, "quote_status": status}
                self.assertEqual(snapshot_quote_timing(row, market, cutoff, []), ("2026-11-30", label, None))

        vix = {"id": "idx_VIX", "value": 16.2, "as_of": "2026-11-30T04:30:00-05:00", "quote_status": "实时快照"}
        gold = {"vix_live": 16.2, "vix_live_as_of": "2026-11-30 17:30"}
        self.assertEqual(
            snapshot_quote_timing(vix, "us-stock", "2026-11-30 17:55", [], gold_snapshot=gold),
            ("2026-11-30", "盘中", None),
        )
        legacy = {"as_of": "2026-11-27 18:00 北京时间"}
        self.assertEqual(snapshot_quote_timing(legacy, "a-share", "2026-11-29 08:02", []),
                         ("2026-11-27", "盘口待核", None))

    def test_cash_vix_matrix_and_portal_use_the_checked_gold_live_observation(self):
        gold = {"vix_close": 19.2, "vix_live": None, "vix_live_as_of": None}
        state = {
            "edition_id": "2026-11-30_1800",
            "as_of_cst": "2026-11-30T17:55:00+08:00",
            "markets": {"us_stock": {"index_matrix": []}},
        }

        def check(matrix_row, gold_snapshot):
            state["markets"]["us_stock"]["index_matrix"] = [matrix_row]
            errors = _check_market_index_quotes(state, gold_snapshot=gold_snapshot)
            portal = _resolve_multi_index_groups(gold_snapshot, state, {})["us_stock"]
            rendered = next(quote for quote in portal if quote["id"] == "idx_VIX")
            return errors, rendered

        row = {
            "id": "idx_VIX", "value": 78.63, "quote_status": "实时快照", "quote_date": "2026-11-30",
            "as_of": "2026-11-30T02:30:00-05:00",
        }
        for status in ("实时快照", ""):
            errors, rendered = check({**row, "quote_status": status}, gold)
            self.assertTrue(any("现货 VIX 盘中值与时间" in error for error in errors), errors)
            self.assertNotEqual(rendered["value"], row["value"])
            self.assertNotEqual(rendered["quote_status"], "盘中")

        checked = {**gold, "vix_live": 15.2, "vix_live_as_of": "2026-11-30 17:30"}
        live = {**row, "value": 15.2, "as_of": "2026-11-30T04:30:00-05:00"}
        errors, rendered = check(live, checked)
        self.assertEqual(errors, [])
        self.assertEqual((rendered["value"], rendered["quote_status"]), (15.2, "盘中"))

        for mismatch in ({"value": 15.3}, {"as_of": "2026-11-30T04:31:00-05:00"}):
            with self.subTest(mismatch=mismatch):
                errors, rendered = check({**live, **mismatch}, checked)
                self.assertTrue(any("现货 VIX 盘中值与时间" in error for error in errors), errors)
                self.assertNotEqual(rendered["quote_status"], "盘中")

        daily = {**row, "value": 19.2, "quote_status": "官收", "quote_date": "2026-11-27",
                 "as_of": "2026-11-27 Cboe历史日线"}
        errors, rendered = check(daily, gold)
        self.assertEqual(errors, [])
        self.assertEqual((rendered["value"], rendered["quote_status"]), (19.2, "官收"))

        state.update(edition_id="2026-12-01_0730", as_of_cst="2026-12-01T07:30:00+08:00")
        state["markets"]["us_stock"]["index_matrix"] = []
        alias = {"code": "^VIX", "value": 19.2, "quote_status": "官收", "quote_date": "2026-11-30",
                 "as_of": "2026-11-30T16:05:00-05:00"}
        state["cross_market_linkages"] = {"macro_index_matrix": [alias]}
        errors = _check_market_index_quotes(state, gold_snapshot=gold)
        self.assertTrue(any("^VIX" in error and "日终收盘晚于" in error for error in errors), errors)
        alias["as_of"] = "2026-11-30T16:15:00-05:00"
        self.assertEqual(_check_market_index_quotes(state, gold_snapshot=gold), [])

    def test_half_day_close_labels_still_obey_the_exchange_clock(self):
        day = "2026-11-27"
        calendar = [{"date_cst": day, "markets_affected": ["us_stock"], "type": "half_day"}]
        as_of = "2026-11-28T02:00:00+08:00"
        for status in ("黑五早收", "半日市收盘", "提前收盘"):
            with self.subTest(status=status):
                row = {"as_of": f"{day} {status}", "quote_status": status}
                self.assertEqual(snapshot_quote_timing(row, "us-stock", as_of, calendar), (day, "官收", None))
                before_close = "2026-11-28T01:59:00+08:00"
                self.assertIn("日终收盘晚于", snapshot_quote_timing(row, "us-stock", before_close, calendar)[2])
                self.assertIn("日终收盘晚于", snapshot_quote_timing(row, "us-stock", as_of, [])[2])

    def test_shfe_night_observation_is_separate_from_the_next_trading_day(self):
        stamp = "2026-11-28T02:30:00+08:00"
        row = {
            "id": "cmd_AU0", "as_of": stamp, "quote_status": "夜盘",
            "value": 781.36, "source_label": "上期所 · 11 月 30 日交易日",
        }
        cutoff = "2026-11-29T08:02:00+08:00"
        self.assertEqual(snapshot_quote_timing(row, None, cutoff, []), ("2026-11-28", "夜盘", None))
        self.assertIn("夜盘报价须记录", snapshot_quote_timing({**row, "as_of": "2026-11-28"}, None, cutoff, [])[2])
        self.assertIn("现金指数不得标为夜盘", snapshot_quote_timing(row, "a-share", cutoff, [])[2])
        groups = _resolve_multi_index_groups({"index_matrix": [row]}, {"as_of_cst": cutoff}, {})
        observed = next(item for item in groups["gold"] if item["id"] == "cmd_AU0")
        self.assertEqual(observed["quote_status"], "夜盘")
        self.assertEqual(observed["quote_date"], "2026-11-28")
        self.assertIn("11 月 30 日交易日", observed["quote_source"])

    def test_satellite_cash_indices_reject_night_session_quotes(self):
        day = "2026-11-27"
        cutoff = "2026-11-29T11:30:00+08:00"
        for symbol, stamp in (("idx_GDAXI", "22:00 CET"), ("idx_N225", "22:00 JST")):
            with self.subTest(symbol=symbol):
                row = {"id": symbol, "as_of": f"{day} {stamp} 夜盘", "observation_date": day}
                market = index_quote_market("non_us_global_satellite", row)
                self.assertEqual(
                    snapshot_quote_timing(row, market, cutoff, []),
                    (day, "夜盘", "现金指数不得标为夜盘"),
                )

    def test_invalid_observations_fail_lint_and_do_not_reach_the_portal(self):
        quotes = [
            {"id": "idx_sh000001", "value": 9876, "quote_date": "2026-11-27", "as_of": "2026-11-30 11:15 盘中"},
            {"id": "idx_sh000300", "value": 6789, "quote_status": "沿用官收", "as_of": "2026-11-30 11:30"},
            {"id": "idx_sz399001", "value": 4321, "quote_status": "盘中", "as_of": "2026-11-30 05:00"},
            {"id": "idx_sh000510", "value": 5890, "quote_status": "实时快照", "as_of": "2026-11-30 05:45"},
        ]
        state = {
            "edition_id": "2026-11-30_1130", "as_of_cst": "2026-11-30T11:45:00+08:00",
            "markets": {"a_share": {"index_matrix": quotes}},
        }
        errors = _check_market_index_quotes(state)
        self.assertTrue(any("idx_sh000001" in error and "与观察时间不一致" in error for error in errors), errors)
        self.assertTrue(any("idx_sh000300" in error and "日终收盘晚于" in error for error in errors), errors)
        self.assertTrue(any("idx_sz399001" in error and "盘中发布窗口" in error for error in errors), errors)
        self.assertTrue(any("idx_sh000510" in error and "盘中发布窗口" in error for error in errors), errors)
        rows = _resolve_multi_index_groups({}, state, {})["a_share"]
        self.assertIsNone(rows[0]["value"])
        self.assertIsNone(rows[1]["value"])
        self.assertIsNone(rows[2]["value"])
        self.assertIsNone(rows[3]["value"])

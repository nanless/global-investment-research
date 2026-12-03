from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import asset_news_alerts as alerts
from scripts.edition_news_review import market_move_queue


class AssetNewsAlertsTest(TestCase):
    def test_comparable_yields_are_in_basis_points_even_when_a_leg_is_zero(self):
        dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
        values = {dates[0]: -0.035, dates[1]: 0.0, dates[2]: 0.05}
        move, history = alerts._history(values, dates, basis="bp")
        self.assertEqual(move, 5.0)
        previous, = history
        self.assertAlmostEqual(previous, 3.5)
        self.assertEqual(alerts._history({dates[0]: 1, dates[2]: 2}, dates, basis="pct"), (None, []))

    def test_target_move_does_not_enter_its_own_baseline(self):
        origin = date(2026, 7, 1)
        days = [(origin + timedelta(days=i)).isoformat() for i in range(60)]
        before_last = [100 + i for i in range(59)]
        prices = dict(zip(days, [*before_last, 250], strict=True))
        status, item = alerts._as_alert("stock", "a-share:000333", "000333", "美的集团", "a-share",
                                        days, prices, "pct", {"provider": "test"})
        self.assertEqual(status, "unusual_move")
        self.assertEqual(item["baseline_moves"], 58)
        self.assertGreater(item["move"], 50)
        self.assertLess(item["empirical_threshold"], 1)
        self.assertEqual(alerts._threshold([0.0] * 60), (None, "insufficient_variation"))

    def test_small_positive_yield_moves_keep_their_sorting_threshold(self):
        origin = date(2026, 7, 1)
        days = [(origin + timedelta(days=i)).isoformat() for i in range(60)]
        prices = dict(zip(days, [*(1.0 + i * 1e-11 for i in range(59)), 1.01], strict=True))
        status, item = alerts._as_alert("rate", "rate_CN10Y", "cn_10Y", "中国十年国债", "a-share",
                                        days, prices, "bp", {})
        self.assertEqual(status, "unusual_move")
        self.assertGreater(item["empirical_threshold"], 0.0)
        self.assertLess(item["empirical_threshold"], 0.5e-8)

    def test_treasury_uses_its_own_holidays_and_never_skips_missing_scheduled_rates(self):
        cutoff = datetime.fromisoformat("2026-11-12T18:00:00-05:00")
        release = time(16, 15)
        cash = alerts._completed_sessions("us-stock", cutoff, [])
        treasury = alerts._completed_sessions("us-stock", cutoff, [], release=release)
        self.assertEqual(cash[-2:], ["2026-11-11", "2026-11-12"])
        self.assertEqual(treasury[-2:], ["2026-11-10", "2026-11-12"])

        # Use the Treasury's two dated levels around the full Veterans Day closure.
        prices = {day: 5.0 + (i % 2) * 0.04 for i, day in enumerate(treasury[:-2])}
        prices.update({"2026-11-10": 4.98, "2026-11-12": 5.10})
        receipt = {"response_sha256": "a" * 64, "received_at": cutoff.isoformat()}
        packet = {"captured_at": cutoff.isoformat(), "series": {"us_10Y": prices},
                  "curve_receipts": {"us_10Y": {day: receipt for day in treasury[-2:]}}}
        with patch.object(alerts.non_equity_rates, "settlement_observations", return_value=packet):
            counts, moves = alerts._rates_alerts(Path("."), cutoff, cutoff, [])
            self.assertEqual(counts, {"unusual_move": 1, "missing_dated_rate_receipts": 6})
            move, = moves
            self.assertEqual((move["previous_day"], move["observation_day"], move["move"]),
                             ("2026-11-10", "2026-11-12", 12.0))
            packet["curve_receipts"]["us_10Y"].pop("2026-11-12")
            counts, moves = alerts._rates_alerts(Path("."), cutoff, cutoff, [])
            self.assertEqual(counts, {"missing_dated_rate_receipts": 7})
            self.assertEqual(moves, [])

        good_friday = datetime.fromisoformat("2026-04-03T18:00:00-04:00")
        self.assertEqual(alerts._completed_sessions("us-stock", good_friday, [], release=release)[-1], "2026-04-03")

    def test_chinese_government_bond_calendar_counts_makeup_workdays_after_release(self):
        release = time(17, 30)
        cutoff = datetime.fromisoformat("2026-10-12T17:30:00+08:00")
        cash = alerts._completed_sessions("a-share", cutoff, [])
        self.assertEqual(cash[-2:], ["2026-10-09", "2026-10-12"])
        before_release = cutoff - timedelta(microseconds=1)
        treasury = alerts._completed_sessions("a-share", before_release, [], release=release)
        self.assertEqual(treasury[-2:], ["2026-10-09", "2026-10-10"])
        treasury = alerts._completed_sessions("a-share", cutoff, [], release=release)
        self.assertEqual(treasury[-2:], ["2026-10-10", "2026-10-12"])
        self.assertNotIn("2026-10-07", treasury)

    def test_unverified_rate_year_is_reported_separately(self):
        unknown = datetime.fromisoformat("2028-01-05T20:00:00+08:00")
        with patch.object(alerts.non_equity_rates, "settlement_observations", return_value={}):
            counts, moves = alerts._rates_alerts(Path("."), unknown, unknown, [])
        self.assertEqual(counts, {"unverified_rate_calendar": 7})
        self.assertEqual(moves, [])

    def test_cash_pair_rejects_late_session_zero_volume_and_unverified_fund(self):
        chart = {"id": "test", "code": "159509", "name": "基金试样", "currency": "CNY", "shard": "etfs_crossborder"}
        dummy = {"provider": "test", "code": chart["code"], "currency": chart["currency"],
                 "bars": [["2026-12-02", 1.0, 1.1, 1, 1, 4], ["2026-12-03", 1.3, 1.3, 1.2, 1.3, 7]]}
        shard = {"series": {"test": dummy}}
        days = ["2026-12-02", "2026-12-03"]
        cutoff = datetime.fromisoformat("2026-12-03T21:39:00+08:00")

        def status(shard_time, kind="fund", receipts=None):
            evidence = {"generated_at_cst": f"2026-12-03T{shard_time}:00+08:00"}
            return alerts._cash_alert(shard, evidence, chart, "fund:a-share:159509", kind,
                                      "a-share", days, cutoff, [], receipts or {})[0]

        self.assertEqual(status("14:59"), "missing_current_pair")
        self.assertEqual(status("20:55"), "missing_fund_close_receipts")
        dummy["bars"][-1][-1] = 0
        self.assertEqual(status("20:55", kind="stock"), "missing_current_pair")
        dummy["bars"][-1][-1] = 7
        dummy["currency"] = "HKD"
        self.assertEqual(status("20:55"), "identity_or_currency_mismatch")
        dummy["currency"] = "CNY"
        dummy["bars"][-1] = dummy["bars"][-1][:4]
        self.assertEqual(status("20:55", kind="stock"), "malformed_observations")

    def test_lookup_only_uses_current_edition_and_prevalidated_cik(self):
        state = {"edition_id": "2026-12-03_1800", "as_of_cst": "2026-12-03T21:39:00+08:00"}
        selected = [
            {"code": "0700.HK", "kind": "stock", "venue": "hk-stock"},
            {"code": "NVDA", "kind": "stock", "venue": "us-stock"},
            {"code": "FTSE", "kind": "global_index", "venue": "uk-stock"},
        ]
        with patch.object(alerts, "_read", return_value=state), patch.object(
            alerts, "build_alerts", return_value={**state, "retrospective": False, "alerts": selected},
        ) as execute:
            self.assertEqual(alerts.lookup_focus(Path("."), cutoff="2026-12-03T21:40:00+08:00"), ())
            execute.assert_not_called()
            self.assertEqual(alerts.lookup_focus(Path("."), cutoff=state["as_of_cst"]),
                             ("hkex_stock:00700",))
            self.assertEqual(alerts.lookup_focus(Path("."), cutoff=state["as_of_cst"], cik_by_ticker={"NVDA": 1045810}),
                             ("hkex_stock:00700", "us_stock:NVDA@0001045810"))
            execute.return_value["as_of_cst"] = "2026-12-03T21:40:00+08:00"
            self.assertEqual(alerts.lookup_focus(Path("."), cutoff=state["as_of_cst"]), ())

    def test_unavailable_market_move_queue_is_optional(self):
        with TemporaryDirectory() as folder:
            self.assertEqual(market_move_queue(Path(folder)), {"status": "unavailable", "alerts": [], "coverage": {}})

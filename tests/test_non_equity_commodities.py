from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import non_equity_commodities as c
from scripts.providers import eia_fallback as fallback


class CommodityForecastTests(unittest.TestCase):
    def test_official_reserves_two_currency_columns_describe_one_month(self):
        head = {"A": "项目 Item"}
        units = {}
        amount = {"A": "4. 黄金"}
        qty = {}
        for month in range(1, 13):
            l = chr(ord("B") + 2 * (month - 1))
            r = chr(ord(l) + 1)
            head[l] = f"2026.{month:02d}"
            units.update({l: "亿美元", r: "亿SDR"})
            if month <= 10:
                qty.update({l: f"{7000+month}万盎司", r: f"{7000+month}万盎司"})
                amount.update({l: str(3200 + month), r: str(2500 + month)})
        with patch.object(c, "workbook_rows", return_value=[head, units, amount, qty]):
            series = c.safe_reserve_points(b"", 2026)
            self.assertEqual(series[-1], ["2026-10-31", 7010, 3210])
            qty["U"] = "7000万盎司"
            with self.assertRaises(ValueError):
                c.safe_reserve_points(b"", 2026)

    def test_institutional_fund_models_ignore_the_two_most_recent_days(self):
        start = date(2024, 1, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(100)]
        prices = [[d, 100 + i % 11] for i, d in enumerate(days)]
        state = {"daily": {"cmd_XAU": {"pairs": prices}}}
        pkt = {
            "captured_at": days[-1] + "T12:00:00+00:00",
            "price_snapshot_sha256": "0" * 64,
            "rows": [],
            "gld_signals": [[d, i % 2 == 0] for i, d in enumerate(days)],
        }
        initial = c.institutional_report(pkt, state)["tests"]
        for row in pkt["gld_signals"][-3:]:
            row[1] = not row[1]
        self.assertEqual(initial, c.institutional_report(pkt, state)["tests"])

    def test_training_never_uses_a_result_ending_on_or_after_origin(self):
        days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(100)]
        signals = [i % 2 == 0 for i in range(100)]
        labels = [False] * 100
        _, p0 = c.test_sequence(days, signals, labels, 5)
        labels[94:] = [True] * 6
        _, p1 = c.test_sequence(days, signals, labels, 5)
        self.assertEqual(p0, p1)
        self.assertEqual(p1["n_train"], 94)
        self.assertEqual(p1["p_baseline"], 1 / 96)

    def test_same_contract_settlement_ignores_next_leader_and_revision(self):
        origin = "2026-11-30"
        e = {
            "id": "shfe_ag",
            "contract": "AG2702",
            "origin_date": origin,
            "origin_value": 100,
            "p_up": 0.8,
            "p_baseline": 0.5,
        }
        state = {
            "shfe": [
                {"date": origin},
                {
                    "date": "2026-12-01",
                    "received_at": "2026-12-01T08:00:00+00:00",
                    "url": "https://shfe.com.cn/settlement",
                    "products": {"ag": [["2702", 95, 10, 2], ["2703", 200, 300, 90]]},
                },
            ]
        }
        start = datetime.fromisoformat("2026-11-30T09:00:00+00:00")
        result = c.settle_one(e, state, start)
        self.assertEqual(result["outcome_value"], 95)
        self.assertFalse(result["actual_up"])
        self.assertTrue(result["score_eligible"])
        self.assertAlmostEqual(result["model_brier"], 0.64)
        late = c.settle_one(
            e, state, datetime.fromisoformat("2026-11-30T13:00:00+00:00")
        )
        self.assertFalse(late["score_eligible"])
        self.assertIsNone(
            c.settle_one(e, state, datetime.fromisoformat("2026-12-01T09:00:00+00:00"))
        )
        state["shfe"][1]["products"]["ag"].pop(0)
        self.assertTrue(c.settle_one(e, state, start)["terminal"])
        self.assertFalse(c.settle_one(e, state, start)["settled"])

    def test_delayed_source_cannot_be_promoted_by_latest_ingestion(self):
        e = {
            "id": "eia_wti",
            "origin_date": "2026-11-24",
            "origin_value": 100,
            "p_up": 0.6,
            "p_baseline": 0.5,
        }
        issued = datetime.fromisoformat("2026-11-30T13:00:00+00:00")
        state = {
            "daily": {
                "eia_wti": {
                    "pairs": [["2026-11-24", 100], ["2026-11-25", 98]],
                    "received_at": "2026-12-03T13:00:00+00:00",
                    "url": "https://eia.gov",
                }
            }
        }
        result = c.settle_one(e, state, issued)
        self.assertTrue(result["settled"])
        self.assertFalse(result["score_eligible"])
        self.assertEqual(c.issue_window(e, issued), "delayed_publication")

    def test_shanghai_night_and_monthly_averaging_are_classified_at_issue(self):
        issued = datetime.fromisoformat("2026-11-30T12:25:00+00:00")
        sge = {"id": "cmd_Au9999", "origin_date": "2026-11-30"}
        self.assertEqual(c.issue_window(sge, issued), "intraday")
        self.assertEqual(
            c.issue_window({**sge, "id": "shfe_au"}, issued), "full_period"
        )
        self.assertEqual(
            c.issue_window({"id": "wb_gold", "origin_date": "2026-10-31"}, issued),
            "partial_month",
        )

    def test_input_rejects_future_dates_duplicates_and_infinite_values(self):
        for values in (
            [["2026-12-07", 10]],
            [["2026-11-30", float("inf")]],
            [["2026-11-30", 1], ["2026-11-30", 2]],
        ):
            with self.assertRaises(ValueError):
                c.checked_pairs(values, "2026-11-30")

    def test_cash_energy_series_retains_negative_and_zero_prices(self):
        pairs = [["2020-04-20", -37.63], ["2020-04-21", 0.0]]
        dates, values = c.checked_pairs(pairs, "2020-04-21", allow_signed=True)
        self.assertEqual(values, [-37.63, 0])
        row = {"candidate": None, "unit": "美元/桶"}
        c.price_summary(row, dates, values, "2020-04-22T10:00:00+00:00", "")
        self.assertNotIn("change_pct", row)
        self.assertIn("37.63", row["assessment"])

    def test_real_yield_signal_waits_for_availability_lag(self):
        start = date(2026, 1, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(180)]
        ind = {
            "id": "test",
            "name": "利率",
            "url": "https://treasury.gov",
            "kind": "yield",
            "points": [[d, (i % 9) / 4] for i, d in enumerate(days)],
        }
        prices = [100 + (i % 7) for i in range(180)]
        first = c.driver_test(ind, days, prices)
        for row in ind["points"][-4:]:
            row[1] = -20
        second = c.driver_test(ind, days, prices)
        self.assertEqual(first, second)
        self.assertEqual(len(first["tests"][0]["chronological_quarters"]), 4)
        self.assertIsNotNone(first["tests"][0]["paired_interval_95"])

    def test_warehouse_total_excludes_region_and_bonded_subtotals_and_keeps_real_zero(
        self,
    ):
        html = """<p>2026-11-30</p><table><tr><td>铜</td><td>单位：吨</td></tr>
        <tr><td>完税商品总计</td><td>500</td><td>0</td></tr>
        <tr><td>总计</td><td>0</td><td>-4</td></tr>
        <tr><td>黄金</td><td>单位：千克</td></tr>
        <tr><td>上期所指定交割金库</td><td>120</td><td>2</td></tr></table>"""
        with patch.object(
            c,
            "download",
            return_value=(html.encode(), {"url": "https://www.shfe.com.cn/"}),
        ):
            stocks = c.warehouse_source("2026-11-30")["stocks"]
        self.assertEqual(stocks, {"cu": [0, -4], "au": [120, 2]})

    def test_gold_only_receipt_cannot_replace_market_snapshot(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / c.STORE
            folder.mkdir(parents=True)
            def put(obj):
                raw = c.encoded(obj)
                p = folder / (sha256(raw).hexdigest() + ".json")
                p.write_bytes(raw)
                return p

            market = put({"captured_at": "2026-11-30T07:00:00+00:00"})
            gold = put({"captured_at": "2026-11-30T08:00:00+00:00",
                        "purpose": "gold_d1_completed_ny_sessions", "daily": {"cmd_XAU": {}}})
            future = put({"captured_at": "2026-11-30T10:00:00+00:00"})
            pointer = {"sha256": future.stem, "captured_at": c.archive_file(future)["captured_at"]}
            (folder / "latest.json").write_bytes(c.encoded(pointer))
            cutoff = "2026-11-30T09:00:00+00:00"
            def reader(digest):
                return c.archive_file(folder / (digest + ".json"))

            picked, _ = fallback.select_commodity_archive(folder, cutoff, pointer=pointer, reader=reader)
            self.assertEqual(picked, market.stem)
            with patch.object(c, "calculate", side_effect=RuntimeError("inspected")) as calculate:
                with self.assertRaisesRegex(RuntimeError, "inspected"):
                    c.load_verified(Path(tmp), known_at=cutoff)
                calculate.assert_called_once_with(c.archive_file(market))
            with self.assertRaises(ValueError):
                fallback.select_commodity_archive(folder, cutoff, reader=reader, pointer={
                    "sha256": gold.stem, "captured_at": reader(gold.stem)["captured_at"]})
            gold.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                c.load_verified(Path(tmp), known_at=cutoff)

    def test_immutable_forward_replay_uses_first_received_and_detects_corruption(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            issued = "2026-11-30T09:00:00+00:00"

            def put(v):
                raw = c.encoded(v)
                p = folder / (sha256(raw).hexdigest() + ".json")
                p.write_bytes(raw)
                return p

            original = put({"captured_at": "2026-11-30T08:00:00+00:00"})
            pack = {
                "issued_at": issued,
                "source_sha256": original.stem,
                "source_captured_at": "2026-11-30T08:00:00+00:00",
                "predictions": [
                    {
                        "id": "cmd_Au9999",
                        "origin_date": "2026-11-30",
                        "origin_value": 100,
                        "p_up": 0.6,
                        "p_baseline": 0.5,
                    }
                ],
            }

            def add(day, p):
                stamp = day + "T09:00:00+00:00"
                return put(
                    {
                        "captured_at": stamp,
                        "daily": {
                            "cmd_Au9999": {
                                "received_at": stamp,
                                "url": "https://sge.com.cn/",
                                "pairs": [["2026-11-30", 100], ["2026-12-01", p]],
                            }
                        },
                    }
                )

            put({"captured_at": "2026-12-01T07:00:00+00:00",
                 "purpose": "gold_d1_completed_ny_sessions", "daily": {"cmd_XAU": {}}})
            first = add("2026-12-01", 102)
            add("2026-12-02", 97)
            pending = c.forward_review(folder, [pack], datetime.fromisoformat(issued))
            self.assertEqual(pending["pending"], 1)
            result = c.forward_review(
                folder, [pack], datetime(2027, 1, 1, tzinfo=timezone.utc)
            )
            self.assertEqual(result["scored"], 1)
            self.assertEqual(result["rows"][0]["outcome_snapshot_sha256"], first.stem)
            self.assertAlmostEqual(result["model_brier"], 0.16)
            first.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                c.forward_review(
                    folder, [pack], datetime(2027, 1, 1, tzinfo=timezone.utc)
                )


if __name__ == "__main__":
    unittest.main()

"""Tests for like-for-like yield differences, model units, leakage and frozen evidence."""
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
import shutil
import tempfile
import unittest

from scripts import non_equity_credit as credit


def table(d="2026-11-30", wrong=False):
    tenors = list(credit.TENORS)
    if wrong:
        tenors[3] = "2年"
    rows = [[d + "(%)", *tenors]]
    for name, key in credit.CURVES.items():
        data = ["1.1" if key == "government" else "1.45"] * 8
        if key == "notes":
            data[-1] = ""
        rows.append([name, *data])
    return ("<table>" + "".join("<tr>" + "".join("<td>" + x + "</td>" for x in row) + "</tr>" for row in rows)
            + "</table>").encode()


class CreditTests(unittest.TestCase):
    def test_match_tenor_date_and_units(self):
        values = credit.china_rows(table(), False)
        self.assertEqual(credit.spread_series(values, "bank", 3), {"2026-11-30": 35.0})
        self.assertEqual(credit.spread_series(values, "notes", 7), {})
        with self.assertRaisesRegex(ValueError, "日期、期限"):
            credit.china_rows(table(wrong=True), False)
        revised = deepcopy(values)
        revised["2026-11-30"]["bank"][3] = 9
        with self.assertRaisesRegex(ValueError, "不一致"):
            credit.curve_bundle({"cn": {"values": values}, "history": {"values": revised}})

    def test_rolling_forecast_is_pre_observation_and_compared_to_last(self):
        days = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(30)]
        series = dict(zip(days, range(30)))
        trial = credit.retrospective(series)
        self.assertEqual(trial["n"], 24)
        self.assertEqual(trial["mae"], 0)
        self.assertEqual(trial["baseline_mae"], 1)
        self.assertEqual(trial["candidate"], 30)
        series[days[-1]] += 10
        self.assertAlmostEqual(credit.retrospective(series)["mae"], 10 / 24)

    def test_forward_registration_and_first_settlement_immutable(self):
        day = date(2026, 11, 30)
        data = {}
        for i in range(8):
            d = day - timedelta(days=7 - i)
            data.update(credit.china_rows(table(d.isoformat()), False))
        stamp = datetime(2026, 11, 30, 20, tzinfo=credit.CST)
        initial = credit.registrations([], data, stamp)
        self.assertEqual(len(initial), 15)
        self.assertEqual(credit.registrations(initial, data, stamp + timedelta(minutes=1)), initial)
        data.update(credit.china_rows(table("2026-12-01"), False))
        data["2026-12-01"]["bank"][0] += .02
        again = credit.registrations(initial, data, stamp + timedelta(days=1))
        self.assertEqual(again[0]["actual"], 37)
        self.assertEqual(again[0]["error"], 2)
        self.assertIsNone(initial[0]["settled_at"])
        data["2026-12-01"]["bank"][0] += .03
        self.assertEqual(credit.registrations(again, data, stamp + timedelta(days=1))[0]["actual"], 37)

    def test_source_date_and_us_metrics(self):
        fed = credit.fed_history(b"date,gz_spread,ebp\n2026-10-01,1.23,-0.25\n")
        self.assertEqual(fed, [["2026-10-01", 1.23, -.25]])
        with self.assertRaises(ValueError):
            credit.fed_history(b"date,gz_spread,ebp\n2026-10-30,1.23,-0.25\n")
        packet = credit.read_packet(credit.ROOT / credit.DIR)
        report = credit.evaluate(packet)
        rows = {r["id"]: r for r in report["rows"]}
        for code in ("LQD", "USHY"):
            sample = packet["sources"][code]["values"]
            self.assertEqual(rows[code + "-oas"]["value"], sample["value"])
            self.assertEqual(rows[code + "-oas"]["observed_on"], sample["day"])
        self.assertAlmostEqual(rows["ebp"]["value"], packet["sources"]["fed"]["values"][-1][2] * 100)
        self.assertEqual(len(rows), 20)
        packet["captured_at"] = "2000-01-01T18:00:00+08:00"
        with self.assertRaises(ValueError):
            credit.evaluate(packet)

    def test_corrupt_packet_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            shutil.copytree(credit.ROOT / credit.DIR, folder, dirs_exist_ok=True)
            import json
            filename = json.loads((folder / "latest.json").read_bytes())["sha256"] + ".json"
            (folder / filename).write_text("{}")
            with self.assertRaisesRegex(ValueError, "摘要"):
                credit.read_packet(folder)


if __name__ == "__main__":
    unittest.main()

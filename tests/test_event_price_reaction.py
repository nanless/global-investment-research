from datetime import datetime
import json
import unittest
from unittest.mock import patch

from scripts import event_price_reaction as s


class EventResponseTests(unittest.TestCase):
    def setUp(self):
        self.quotes = json.loads(s.CASE.read_bytes())

    def test_market_event_and_project_receipt_are_independent(self):
        timeline = s.event_timeline(self.quotes["event_sources"])
        self.assertEqual(timeline["tencent_after_close_minutes"], 20)
        self.assertEqual(timeline["crm_seconds_after_regular_close"], 397)
        self.assertTrue(timeline["tencent_financial_receipt_visible_at_cutoff"])
        self.assertFalse(timeline["crm_financial_receipt_visible_at_cutoff"])
        self.assertIsNone(timeline["actual_hearing_start"])
        self.assertEqual(timeline["minutes_relative_to_scheduled_hearing"]["09:59"], -1)

    def test_supplier_clock_is_eastern_wall_time_and_prices_must_match(self):
        points = []
        for minute in s.MARKS:
            wall = datetime.fromisoformat("2026-12-03T"+minute+":00+00:00")
            label = wall.strftime("%I:%M %p ET").lstrip("0")
            points.append({"x":int(wall.timestamp()*1000),"z":{"dateTime":label,"value":"15.00"},"y":15})
        payload = {"data":{"timeAsOf":"Dec 3, 2026 12:47 PM ET","symbol":"CRM","previousClose":"$16.00","chart":points}}
        received = datetime.fromisoformat("2026-12-03T17:48:00+00:00")
        self.assertEqual(s.nasdaq_marks(json.dumps(payload).encode(),"CRM",received)["as_of"], "2026-12-03T12:47:00-05:00")
        points[0]["x"] += 5*3600_000
        with self.assertRaisesRegex(ValueError,"clock"):
            s.nasdaq_marks(json.dumps(payload).encode(),"CRM",received)
        points[0]["x"] -= 5*3600_000
        points.append(points[0])
        with self.assertRaisesRegex(ValueError,"Repeated"):
            s.nasdaq_marks(json.dumps(payload).encode(),"CRM",received)
        points.pop()
        points.pop(1)
        with self.assertRaisesRegex(ValueError,"not quoted"):
            s.nasdaq_marks(json.dumps(payload).encode(),"CRM",received)

    def test_counter_currency_control_and_after_event_windows(self):
        marks = self.quotes["hkex_daily"]
        a,b = s.HK_DAYS[2:4]
        r = s.daily_comparison(marks,a,b)
        self.assertAlmostEqual(r["stock_minus_tracker_pp"], -4.4955340617)
        self.assertAlmostEqual(r["cny_counter_minus_hkd_counter_pp"], -0.5122765171)
        marks[a]["marks"]["80700.HK"]["currency"] = "HKD"
        with self.assertRaisesRegex(ValueError,"currencies"):
            s.daily_comparison(marks,a,b)

    def test_cash_close_and_same_minute_are_distinct_from_adjacent_window(self):
        quotes = self.quotes["nasdaq_minutes"]
        cumulative = s.intraday_comparison(quotes,"NVDA",None)
        self.assertAlmostEqual(cumulative["09:30"]["return_since_previous_close_pct"], -2.6463222,places=5)
        r = s.narrow_window(quotes,"NVDA","09:59","10:30",peer="AMD")
        self.assertAlmostEqual(r["returns_pct"]["AMD"], .0335623263)
        self.assertAlmostEqual(r["returns_pct"]["NVDA"], -.1374823955)
        with self.assertRaisesRegex(ValueError,"forward"):
            s.narrow_window(quotes,"NVDA","10:30","09:59")
        quotes["SPY"]["previous_close_day"] = "2026-12-01"
        with self.assertRaisesRegex(ValueError,"same-session"):
            s.intraday_comparison(quotes,"NVDA",None)

    def test_fixed_out_of_time_control_cannot_use_post_event_or_duplicate_rows(self):
        h=self.quotes["hkex_daily"]
        original=s.historical_control(s.ROOT,h)
        self.assertEqual((original["train_sessions"],original["held_sessions"],original["held_abs_residuals_as_large"]),
                         (40,20,0))
        self.assertLess(original["train_last"], original["held_first"])
        self.assertLess(original["held_last"], original["event_day"])
        read=s.Path.read_bytes
        def replace_later(path):
            doc=json.loads(read(path))
            for series in doc["series"].values():
                for bar in series["bars"]:
                    if bar[0] > "2026-11-19":
                        bar[4] += 20
            return json.dumps(doc).encode()
        with patch.object(s.Path,"read_bytes", replace_later):
            self.assertEqual(original,s.historical_control(s.ROOT,h))
        h["2026-11-19"]["marks"]["00700.HK"]["close"] += 1
        with self.assertRaisesRegex(ValueError,"differs"):
            s.historical_control(s.ROOT,h)


if __name__ == "__main__":
    unittest.main()

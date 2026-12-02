from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import non_equity_forward as forward
from scripts import non_equity_funds as funds


def pack(day="2026-11-30", code="511360", ratio=1.01):
    cutoff = day + "T18:00:00+08:00"
    # More than 20 distinct calibration points as well as 20 earlier observations.
    dates = []
    current = "2026-08-26"
    while current <= day:
        dates.append(current)
        current = funds.following("a-share", current, [])
    price = [[d, 100 * ratio if d == day else 100.25] for d in dates]
    nav = [[d, 100.0] for d in dates]
    source = lambda name, rows: {
        "name": name,
        "url": "https://" + name + ".test/",
        "series": rows,
    }
    return {
        "version": 1,
        "captured_at": cutoff,
        "quote_cutoff": cutoff,
        "rules": [],
        "rows": [
            {
                "code": code,
                "name": "示例基金",
                "venue": "a-share",
                "channel": "境内场内",
                "currency": "CNY",
                "goal": day,
                "asset_class": "fixed_income",
                "price": source("primary", price),
                "alternate": source("alternate", deepcopy(price)),
                "nav": [source("issuer", nav)],
                "fee": "",
                "fee_sources": [],
            }
        ],
    }


class NonEquityFundChecks(unittest.TestCase):
    def test_economic_exposure(self):
        self.assertNotEqual(
            funds.exposure({"code": "GDX", "asset_class": "gold"})[0],
            funds.exposure({"code": "GLD", "asset_class": "gold"})[0],
        )
        self.assertNotEqual(
            funds.exposure({"code": "511360", "asset_class": "cash_mmf"})[0],
            funds.exposure({"code": "SGOV", "asset_class": "cash_mmf"})[0],
        )

    def test_clocks_and_independent_sources(self):
        cutoff = datetime.fromisoformat("2026-11-30T20:45:00+08:00")
        self.assertEqual(funds.target("uk-stock", cutoff, []), "2026-11-27")
        self.assertEqual(funds.target("a-share", cutoff, []), "2026-11-30")
        x = pack()
        row = x["rows"][0]
        self.assertAlmostEqual(funds.evaluate(x)["rows"][0]["premium_pct"], 1.0)
        row["nav"][0]["series"].pop()
        self.assertIsNone(funds.evaluate(x)["rows"][0]["premium_pct"])
        row["nav"][0]["series"].append(["2026-11-30", 100])
        row["alternate"]["series"][-1][1] += 0.25
        self.assertIsNone(funds.evaluate(x)["rows"][0]["premium_pct"])
        row["currency"] = "HKD"
        with self.assertRaises(ValueError):
            funds.evaluate(x)

    def test_conflicting_nav_and_cash_yield(self):
        x = pack()
        row = x["rows"][0]
        row["nav"].append({"name": "second", "series": [["2026-11-30", 89]]})
        r = funds.evaluate(x)["rows"][0]
        self.assertIsNone(r["premium_pct"])
        self.assertLess(r["nav_day"], r["goal"])
        self.assertIsNone(funds.evaluate(pack(code="511990"))["rows"][0]["premium_pct"])

    def test_cash_fund_published_income_never_becomes_nav(self):
        doc = '<span id="product_code">511990</span><tr id="f_nav_511990"><th>百份收益</th></tr><tbody id="navList"><tr><td>2026-11-30</td><td>1.0180%</td><td>0.2668</td></tr></tbody>'.encode()
        r = funds.huabao_income(doc, "2026-11-30")
        self.assertEqual(r["series"], [])
        self.assertEqual(r["metrics"][0]["value"], 0.2668)
        self.assertEqual(funds.huabao_income(doc, "2026-11-29"), {"series": []})
        with self.assertRaises(ValueError):
            funds.huabao_income(doc.replace(b"511990", b"511880"), "2026-11-30")

    def test_one_missing_us_volume_does_not_erase_other_closes(self):
        rows = [
            {"date": "11/25/2026", "close": "$25.00", "volume": "1,234"},
            {"date": "11/27/2026", "close": "$24.00", "volume": "N/A"},
        ]
        raw = json.dumps({"data": {"symbol": "GLD", "tradesTable": {"rows": rows}}})
        self.assertEqual(funds.nasdaq_days(raw, "GLD"), [["2026-11-25", 25.0]])
        with self.assertRaises(ValueError):
            funds.nasdaq_days(raw, "GLDM")

    def test_dated_pcf(self):
        xml = b"<r><FundInstrumentID>511360</FundInstrumentID><TradingDay>20261130</TradingDay><PreTradingDay>20261127</PreTradingDay><NAV>114.2073</NAV></r>"

        def fake(url, **kwargs):
            if "downloadETF" in url:
                return xml
            return b'{"Data":{"LSJZList":[]},"TotalCount":0}'

        received = []
        with patch.object(funds, "get", side_effect=fake):
            funds.fund_nav("511360", "a-share", "2026-11-30", "2026-11-01", received)
        self.assertEqual(received[-1]["series"], [["2026-11-27", 114.2073]])

    def test_gold_forward_test_uses_frozen_exposures_and_target_dates(self):
        root = Path(__file__).resolve().parents[1]
        rows = forward.load_verified(root)["rows"]
        before = forward.physical_gold_trial(rows, datetime.fromisoformat("2026-12-02T09:22:42+08:00"))
        self.assertEqual(before["complete_days"], 0)
        self.assertIsNone(before["baseline_mae_pp"])
        at = datetime.fromisoformat("2026-12-02T18:12:00+08:00")
        result = forward.physical_gold_trial(rows, at)
        self.assertEqual([(r["target_day"], r["registered"], r["settled"]) for r in result["dates"]],
                         [("2026-11-30", 2, 2), ("2026-12-01", 4, 4), ("2026-12-02", 2, 0)])
        self.assertEqual(result["complete_days"], 2)
        self.assertEqual(result["last_receipt"], "2026-12-02T18:11:53+08:00")
        from scripts.non_equity_page import gold_premium_trial
        html = gold_premium_trial(result)
        self.assertIn("/8167327984/statuses", html)
        self.assertIn("a136c5bf91f691c7a3f7a6736125d625e60a16f7", html)
        self.assertIn("2026-12-02 18:11:53", html)
        self.assertAlmostEqual(result["model_mae_pp"], 0.2161750752113098)
        self.assertAlmostEqual(result["baseline_mae_pp"], 0.6817826704853341)
        # Losing one NAV leaves the whole date out of both headline error estimates.
        missed = [{**r, "outcome": None} if r["code"] == "GLD" and r["target_day"] == "2026-11-30" else r
                  for r in rows]
        incomplete = forward.physical_gold_trial(missed, at)
        self.assertEqual(incomplete["complete_days"], 1)
        self.assertEqual(incomplete["dates"][0]["settled"], 1)
        self.assertAlmostEqual(incomplete["model_mae_pp"], result["dates"][1]["model_mae_pp"])
        with self.assertRaises(ValueError):
            forward.physical_gold_trial(rows, datetime(2026, 12, 2, 12))

    def test_gaps_restart_and_targets_unseen(self):
        x = pack()
        prices = x["rows"][0]["price"]["series"]
        days = [d for d, _ in prices]
        p = dict(prices)
        first = funds.window_test(days, p, [], "a-share")
        p[days[-1]] += 500
        changed = funds.window_test(days, p, [], "a-share")
        self.assertEqual(first["n"], changed["n"])
        self.assertGreater(changed["mae"], first["mae"])
        del p[days[-6]]
        self.assertIsNone(funds.window_test(days, p, [], "a-share")["candidate"])

    def test_replayed_earliest_receipt_and_duplicate_protection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".git").mkdir()
            x = pack()
            digest = funds.store(root, x)
            at = datetime.fromisoformat("2026-11-30T21:00:00+08:00")
            self.assertFalse(
                forward.propose(
                    funds.evaluate(x),
                    digest,
                    datetime.fromisoformat("2026-12-01T09:15:00+08:00"),
                )
            )

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return at

            with patch.object(forward, "datetime", Clock):
                self.assertEqual(forward.register(root), 1)
                self.assertEqual(forward.register(root), 0)
            self.assertEqual(forward.resolve(root), 0)
            target = pack("2026-12-01", ratio=1.02)
            first = funds.store(root, target)
            amended = deepcopy(target)
            amended["captured_at"] = "2026-12-01T19:00:00+08:00"
            amended["rows"][0]["nav"][0]["series"][-1][1] = 110
            funds.store(root, amended)
            at = datetime.fromisoformat("2026-12-01T20:00:00+08:00")
            with patch.object(forward, "datetime", Clock):
                self.assertEqual(forward.resolve(root), 1)
                self.assertEqual(forward.resolve(root), 0)
            outcome = forward.load_verified(root)["rows"][0]["outcome"]
            self.assertAlmostEqual(outcome["realized_premium_pct"], 2)
            path = next((root / forward.DIR / "outcomes").rglob("*.json"))
            self.assertEqual(json.loads(path.read_bytes())["input_sha256"], first)
            path.write_text("{}")
            with self.assertRaises(ValueError):
                forward.load_verified(root)

    def test_newly_published_nav_can_join_prior_to_the_same_open(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".git").mkdir()
            x = pack()
            funds.store(root, x)

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime.fromisoformat("2026-11-30T22:00:00+08:00")

            with patch.object(forward, "datetime", Clock):
                self.assertEqual(forward.register(root), 1)
                updated = deepcopy(x)
                updated["captured_at"] = "2026-11-30T21:30:00+08:00"
                updated["rows"].extend(pack(code="511180")["rows"])
                funds.store(root, updated)
                self.assertEqual(forward.register(root), 1)
                self.assertEqual(forward.register(root), 0)
                self.assertEqual(
                    {r["code"] for r in forward.load_verified(root)["rows"]},
                    {"511360", "511180"},
                )

    def test_transient_nav_error_keeps_original_receipt_date(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".git").mkdir()
            old = pack()
            dg = funds.store(root, old)
            updated = pack(day="2026-12-01")
            rec = updated["rows"][0]["nav"][0]
            rec.update(series=[], error="response timeout")
            funds.retain_failed_nav(root, updated["rows"])
            stored = updated["rows"][0]["nav"][-1]
            self.assertEqual(stored["received_at"], old["captured_at"])
            self.assertEqual(stored["retained_from"], dg)
            evaluated = funds.evaluate(updated)["rows"][0]
            self.assertEqual(evaluated["nav_day"], "2026-11-30")
            self.assertIsNone(evaluated["premium_pct"])

    def test_missing_all_sources_preserves_observations(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".git").mkdir()
            x = pack()
            saved = funds.store(root, x)
            x["rows"][0]["price"]["series"] = []
            x["rows"][0]["alternate"]["series"] = []
            with self.assertRaises(ValueError):
                funds.store(root, x)
            self.assertEqual(funds.load_verified(root)["sha256"], saved)


if __name__ == "__main__":
    unittest.main()

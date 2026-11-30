from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import non_equity_forward as f
from scripts import non_equity_funds as funds

BASE = "2026-11-23"
TARGET = "2026-11-24"
FOLLOW = "2026-11-25"
REG = "2026-11-23T19:00:00+08:00"
ISSUER = "https://issuer.example.org/nav"
PRIMARY = "https://query1.finance.yahoo.com/chart"
ALTERNATE = "https://qt.gtimg.cn/q"
HISTORY = "https://web.ifzq.gtimg.cn/kline"


def pack(day):
    dates = []
    d = date(2026, 8, 1)
    while d.isoformat() <= day:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    at = day + "T18:00:00+08:00"

    def source(n, url, rows):
        return {
            "name": n,
            "url": url,
            "series": rows,
            "received_at": at,
            "response_sha256": sha256(str(rows).encode()).hexdigest(),
        }

    prices = [[d, 101.0] for d in dates]
    row = {
        "code": "511360",
        "name": "测试",
        "channel": "境内场内",
        "venue": "a-share",
        "currency": "CNY",
        "asset_class": "fixed_income",
        "goal": day,
        "price": source("雅虎", PRIMARY, prices),
        "alternate": source("腾讯", ALTERNATE, [[day, 101.0]]),
        "nav": [source("管理人", ISSUER, [[d, 100.0] for d in dates])],
        "fee": "",
        "fee_sources": [],
    }
    return {
        "version": 1,
        "captured_at": at,
        "quote_cutoff": at,
        "rules": [],
        "rows": [row],
    }


def at(t):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(t).astimezone(tz)

    return patch.object(f, "datetime", Clock)


def propose(root):
    funds.store(root, pack(BASE))
    with at(REG):
        assert f.register(root) == 1


def settle(root):
    with at("2026-11-27T20:00:00+08:00"):
        return f.resolve(root)


class FundLateSettlementTests(unittest.TestCase):
    def test_closes_and_later_nav_have_separate_frozen_proofs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            propose(root)
            d1 = pack(TARGET)
            d1["rows"][0]["nav"][0]["series"].pop()
            p = funds.store(root, d1)
            self.assertEqual(settle(root), 0)
            d2 = pack(FOLLOW)
            row = d2["rows"][0]
            row["price"]["series"][-2][
                1
            ] = 160.0  # Later rebroadcast of an amended or restated history.
            n = funds.store(root, d2)
            self.assertEqual(settle(root), 1)
            result = f.load_verified(root)["rows"][0]["outcome"]
            self.assertEqual(result["close"], 101)
            self.assertEqual(
                {e["snapshot_sha256"] for e in result["evidence"]["close"]}, {p}
            )
            self.assertEqual(result["evidence"]["nav"][0]["snapshot_sha256"], n)
            self.assertAlmostEqual(result["realized_premium_pct"], 1)
            self.assertEqual(settle(root), 0)
            # Resigning an altered provenance sidecar does not bypass full replay.
            path = next((root / f.DIR / "outcomes").rglob("*.json"))
            receipt = json.loads(path.read_bytes())
            receipt["evidence"]["nav"][0]["snapshot_sha256"] = p
            with f.state_write_lock(root):
                f.save(root, path, receipt)
            with self.assertRaisesRegex(ValueError, "来源"):
                f.load_verified(root)

    def test_missed_target_day_recovers_from_independent_unadjusted_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            propose(root)
            d2 = pack(FOLLOW)
            r = d2["rows"][0]
            r["historical_alternate"] = {
                **r["alternate"],
                "url": HISTORY,
                "series": [[TARGET, 101.0]],
            }
            dg = funds.store(root, d2)
            self.assertEqual(settle(root), 1)
            result = f.load_verified(root)["rows"][0]["outcome"]
            self.assertEqual(
                {e["publisher"] for e in result["evidence"]["close"]},
                {"yahoo", "tencent"},
            )
            self.assertEqual(
                {e["snapshot_sha256"] for e in result["evidence"]["close"]}, {dg}
            )

    def test_same_provider_split_and_conflicting_nav_cannot_settle(self):
        def duplicated(r):
            r["price"]["url"] = "https://qq.com/calendar"

        def split(r):
            r["price"]["split_dates"] = [FOLLOW]

        def bad_nav(r):
            r["nav"].append(
                {
                    **r["nav"][0],
                    "url": "https://example.net/nav",
                    "series": [[TARGET, 150.0]],
                }
            )

        def premkt(r):
            r["historical_alternate"]["received_at"] = TARGET + "T09:01:00+08:00"

        for reason in (duplicated, split, bad_nav, premkt):
            with self.subTest(reason=reason.__name__), TemporaryDirectory() as tmp:
                root = Path(tmp)
                propose(root)
                d2 = pack(FOLLOW)
                r = d2["rows"][0]
                r["historical_alternate"] = {
                    **r["alternate"],
                    "url": HISTORY,
                    "series": [[TARGET, 101.0]],
                }
                reason(r)
                funds.store(root, d2)
                self.assertEqual(settle(root), 0)

    def test_legacy_complete_single_snapshot_receipt_replays(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            propose(root)
            dataset = pack(TARGET)
            dg = funds.store(root, dataset)
            reg_path = next((root / f.DIR / "registrations").rglob("*.json"))
            reg = f.checked_file(reg_path)
            entry = reg["entries"][0]
            row = f.observations(reg, funds.evaluate(dataset))[entry["code"]]
            dest = (
                root
                / f.DIR
                / "outcomes"
                / "a-share"
                / TARGET
                / (entry["code"] + ".json")
            )
            with f.state_write_lock(root):
                f.save(
                    root,
                    dest,
                    {
                        "input_sha256": dg,
                        "registration_sha256": f.file_hash(reg_path.read_bytes()),
                        "recorded_at": FOLLOW + "T18:00:00+08:00",
                        "result": f.payoff(entry, row),
                    },
                )
            self.assertEqual(f.load_verified(root)["settled"], 1)


if __name__ == "__main__":
    unittest.main()

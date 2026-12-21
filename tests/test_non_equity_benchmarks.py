from datetime import date, datetime
import gzip
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import unittest
from unittest.mock import patch

from scripts import non_equity_benchmarks as bench


class NonEquityBenchmarksTests(unittest.TestCase):
    def test_close_only_mid_session_and_padded_dates(self):
        code = "932006"

        def row(d, p, vol):
            return {
                "tradeDate": d,
                "indexCode": code,
                "indexNameCnAll": bench.NAMES[code],
                "close": p,
                "tradingVol": vol,
                "open": None,
                "high": None,
                "low": None,
                "change": 0.2,
            }

        rows = [
            row("20250101", 99, 100),
            row("20250102", 99, 100),
            row("20250103", 100, 110),
            row("20250106", 101, 90),
        ]

        def get(t):
            return bench.series(
                json.dumps({"code": "200", "data": rows}).encode(),
                code,
                datetime.fromisoformat(t),
            )

        before = get("2025-01-06T15:40:00+08:00")
        self.assertEqual(list(before), ["2025-01-02", "2025-01-03"])
        self.assertEqual(get("2025-01-06T16:10:00+08:00")["2025-01-06"]["close"], 101)
        rows[-1] = row("20250106", 100, 110)
        self.assertEqual(get("2025-01-06T16:10:00+08:00"), before)
        rows[-1]["indexCode"] = "932047"
        with self.assertRaisesRegex(ValueError, "代码"):
            get("2025-01-06T16:10:00+08:00")

    def test_common_observation_dates_and_distinct_return_measures(self):
        a = {
            "2025-01-02": {"close": 100, "constituents": 5},
            "2025-01-03": {"close": 110, "constituents": 6},
            "2025-01-06": {"close": 120, "constituents": 7},
        }
        b = {
            "2025-01-02": {"close": 80, "constituents": 7},
            "2025-01-03": {"close": 80, "constituents": 7},
        }
        result = bench.compare_reits({"932006": b, "932047": a})
        self.assertEqual(result["end"], "2025-01-03")
        self.assertAlmostEqual(result["total_return_pct"], 10)
        self.assertAlmostEqual(result["price_return_pct"], 0)
        self.assertNotIn("dividend_yield", result)

    def test_immutable_release_and_simulated_next_close_settlement(self):
        initial = bench.archive(bench.ROOT)[0]
        base, rows, books = bench.reopen(bench.ROOT, initial)
        self.assertEqual({r["observed_on"] for r in rows}, {"2026-11-30"})
        for r in rows:
            self.assertEqual(r["forecast"]["base_value"], r["value"])
            self.assertEqual([t["horizon"] for t in r["tests"]], [1, 5])
            self.assertGreater(r["tests"][0]["n"], 400)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / bench.DIR
            shutil.copytree(bench.ROOT / bench.DIR, dest)
            # Simulate a later first release using a copy of the registered raw payload.
            base, raw = bench.common.read_archive(dest, initial["sha256"])
            after = "2026-12-01T11:30:00+00:00"
            code = "000832"
            obj = json.loads(raw[code])
            rawrow = obj["data"][-1]
            obj["data"].append(
                {
                    **rawrow,
                    "tradeDate": "20261201",
                    "close": 441.25,
                    "tradingVol": 420000,
                }
            )
            raw[code] = bench.common.encoded(obj)
            h = bench.common.sha(raw[code])
            (dest / "raw" / (h + ".gz")).write_bytes(gzip.compress(raw[code], mtime=0))
            m = {
                **base,
                "captured_at": after,
                "sources": {
                    **base["sources"],
                    code: {**base["sources"][code], "received_at": after, "sha256": h},
                },
            }
            r, _ = bench.evaluate(m, raw)
            m["forecasts"] = {x["id"]: x["forecast"] for x in r if x["forecast"]}
            b = bench.common.encoded(m)
            digest = bench.common.sha(b)
            (dest / "captures" / (digest + ".json")).write_bytes(b)
            (dest / "latest.json").write_bytes(
                bench.common.encoded(
                    {
                        "captures": [initial, {"captured_at": after, "sha256": digest}],
                        "sha256": digest,
                    }
                )
            )
            pre = bench.forward_results(root, initial["captured_at"])
            self.assertEqual((pre["registered"], pre["settled"]), (3, 0))
            post = bench.forward_results(root, after)
            self.assertEqual(
                (post["scored"], post["registered"], post["pending"]), (1, 4, 3)
            )
            first = next(
                x
                for x in post["rows"]
                if x["id"] == code and x["registration_sha256"] == initial["sha256"]
            )
            self.assertAlmostEqual(
                first["settlement"]["actual_change"],
                10000 * math.log(441.25 / first["forecast"]["base_value"]),
            )
            (dest / "raw" / (h + ".gz")).write_bytes(gzip.compress(b"tampered"))
            with self.assertRaisesRegex(ValueError, "摘要"):
                bench.load_verified(root, after)

    def test_fetch_uses_http_transport_timeout_25_and_merges_60d_incremental(self):
        code = "932047"

        def row(d, p, vol):
            return {
                "tradeDate": d,
                "indexCode": code,
                "indexNameCnAll": bench.NAMES[code],
                "close": p,
                "tradingVol": vol,
                "open": p,
                "high": p,
                "low": p,
                "change": 0.1,
            }

        prior_raw = json.dumps(
            {
                "code": "200",
                "data": [
                    row("20261125", 995.0, 100),
                    row("20261126", 1002.0, 110),
                ],
            }
        ).encode("utf-8")
        delta_raw = json.dumps(
            {
                "code": "200",
                "data": [
                    row("20261202", 1010.0, 120),
                    row("20261203", 1015.0, 130),
                ],
            }
        ).encode("utf-8")

        captured_calls: list[tuple[str, dict]] = []

        def fake_fetch_bytes(url, **kwargs):
            captured_calls.append((url, kwargs))
            return delta_raw

        with patch.object(bench.http_transport, "fetch_bytes", side_effect=fake_fetch_bytes):
            ref, merged = bench.fetch(code, date(2026, 12, 4), prior_raw=prior_raw)

        self.assertEqual(len(captured_calls), 1)
        called_url, called_kwargs = captured_calls[0]
        self.assertEqual(called_kwargs.get("timeout"), 25)
        self.assertIn("startDate=20261005", called_url)
        self.assertIn("endDate=20261204", called_url)
        self.assertNotIn("issue", ref)
        self.assertIsNotNone(merged)
        parsed = json.loads(merged)
        self.assertEqual(
            [r["tradeDate"] for r in parsed["data"]],
            ["20261125", "20261126", "20261202", "20261203"],
        )

    def test_fetch_prevents_over_60d_gap_and_strips_2row_padded_delta(self):
        code = "932047"

        def row(d, p, vol):
            return {
                "tradeDate": d,
                "indexCode": code,
                "indexNameCnAll": bench.NAMES[code],
                "close": p,
                "tradingVol": vol,
                "open": p,
                "high": p,
                "low": p,
                "change": 0.1,
            }

        # 1. 90-day-old prior snapshot (>60d, <=180d): start must reach back to last_prior_date - 7d
        prior_90d = json.dumps(
            {
                "code": "200",
                "data": [
                    row("20260904", 980.0, 100),
                    row("20260905", 985.0, 110),
                ],
            }
        ).encode("utf-8")
        delta_raw = json.dumps(
            {
                "code": "200",
                "data": [
                    row("20261202", 1010.0, 120),
                    row("20261203", 1015.0, 130),
                ],
            }
        ).encode("utf-8")

        urls_90d: list[str] = []
        with patch.object(
            bench.http_transport,
            "fetch_bytes",
            side_effect=lambda u, **_: (urls_90d.append(u) or delta_raw),
        ):
            bench.fetch(code, date(2026, 12, 4), prior_raw=prior_90d)
        self.assertIn("startDate=20260829", urls_90d[0])  # 2026-09-05 - 7d

        # 2. >180-day stale prior snapshot: must fall back to full 2-year window (20250101)
        prior_stale = json.dumps(
            {"code": "200", "data": [row("20250102", 950.0, 100), row("20250103", 955.0, 110)]}
        ).encode("utf-8")
        urls_stale: list[str] = []
        with patch.object(
            bench.http_transport,
            "fetch_bytes",
            side_effect=lambda u, **_: (urls_stale.append(u) or delta_raw),
        ):
            bench.fetch(code, date(2026, 12, 4), prior_raw=prior_stale)
        self.assertIn("startDate=20250101", urls_stale[0])

        # 3. 2-row padded delta where marks[0] == marks[1]: must return 1 non-duplicate trading row
        padded_weekend_start = [row("20261205", 1020.0, 140), row("20261207", 1020.0, 140)]
        stripped_start = bench._strip_csindex_boundary_padding(padded_weekend_start)
        self.assertEqual(len(stripped_start), 1)
        self.assertEqual(stripped_start[0]["tradeDate"], "20261207")

        padded_weekend_end = [row("20261204", 1020.0, 140), row("20261205", 1020.0, 140)]
        stripped_end = bench._strip_csindex_boundary_padding(padded_weekend_end)
        self.assertEqual(len(stripped_end), 1)
        self.assertEqual(stripped_end[0]["tradeDate"], "20261204")


if __name__ == "__main__":
    unittest.main()

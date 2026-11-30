import copy
import json
import tempfile
import unittest
from pathlib import Path

from scripts import equity_valuation_check as valuation


class EquityValuationTests(unittest.TestCase):
    def test_identifier_and_exchange_close(self):
        self.assertEqual(
            valuation.symbols("a-share", "000333"), ("sz000333", "000333.SZ")
        )
        self.assertEqual(
            valuation.symbols("hk-stock", "00388.HK"), ("hk00388", "0388.HK")
        )
        self.assertEqual(valuation.symbols("us-stock", "BRK.B"), ("usBRK.B", "BRK-B"))

        def quote(clock, code="00388"):
            fields = [""] * 31
            fields[2], fields[3], fields[30] = code, "371.0", clock
            raw = 'v_hk00388="' + "~".join(fields) + '";'
            return valuation.parse_tencent(raw, "hk00388", "hk-stock", "2026-11-30")

        self.assertIsNone(quote("2026/11/30 11:50:00"))
        self.assertIsNone(quote("2026/11/30 16:07:59"))
        self.assertIsNone(quote("2026/11/27 16:10:00"))
        self.assertIsNone(quote("2026/11/30 16:08:20", "01211"))
        self.assertEqual(quote("2026/11/30 16:08:20")["close"], 371)

    def test_yahoo_uses_raw_close_and_ticker_currency(self):
        raw = {
            "chart": {
                "result": [
                    {
                        "meta": {
                            "symbol": "AAPL",
                            "currency": "USD",
                            "exchangeTimezoneName": "America/New_York",
                        },
                        "timestamp": [1795789800],
                        "indicators": {
                            "quote": [{"close": [100]}],
                            "adjclose": [{"adjclose": [98]}],
                        },
                    }
                ]
            }
        }
        body = json.dumps(raw)
        prices, _ = valuation.parse_yahoo(body, "AAPL", "USD", {"2026-11-27"})
        self.assertEqual(prices, {"2026-11-27": 100})
        for symbol, currency in [("AA", "USD"), ("AAPL", "HKD")]:
            with self.assertRaises(ValueError):
                valuation.parse_yahoo(body, symbol, currency, {"2026-11-27"})

    def test_annual_filing_period_class_and_cutoff(self):
        base = {
            "form": "10-K",
            "start": "2025-01-01",
            "end": "2025-12-31",
            "filed": "2026-02-01",
            "val": -2.0,
            "accn": "one",
        }
        report = {
            "tag": "EarningsPerShareDiluted",
            "cik": 42,
            "taxonomy": "us-gaap",
            "units": {
                "USD/shares": [
                    base,
                    {**base, "start": "2025-10-01", "val": 10},
                    {**base, "filed": "2026-11-27", "val": 12},
                    {**base, "form": "10-Q", "val": 7},
                ]
            },
        }
        read = lambda: valuation.annual_eps(json.dumps(report), 42, "2026-11-27")
        self.assertEqual(read()["value"], -2)
        report["units"]["USD/shares"].append({**base, "val": 4})
        self.assertIsNone(read())
        report["cik"] = 1
        with self.assertRaises(ValueError):
            read()

    def test_split_disagreement_currency_and_stale_eps(self):
        saved = valuation.load(
            valuation.ROOT
            / valuation.DIR
            / "13f4a85d45fb3766cf9d95bf12312352391bd9b0b0a218f26a4e310376b9d500.json"
        )
        r = copy.deepcopy(next(r for r in saved["securities"] if r["code"] == "AAPL"))
        sample = {**saved, "securities": [r]}
        check = lambda: valuation.evaluate(sample)[0]
        self.assertAlmostEqual(check()["fiscal_pe"], 358.54 / 8.98)
        r["split_dates"] = ["2026-11-15"]
        self.assertEqual(check()["pe_status"], "年度后拆股需调整")
        r["split_dates"] = []
        r["yahoo_closes"]["2026-11-27"] -= 1
        self.assertIsNone(check()["fiscal_pe"])
        self.assertEqual(check()["price_status"], "双源有分歧")
        r["annual_eps"]["period_end"] = "2026-11-27"
        with self.assertRaises(ValueError):
            check()
        r["annual_eps"]["period_end"] = "2026-09-26"
        r["annual_eps"]["currency"] = "HKD"
        with self.assertRaises(ValueError):
            check()

    def test_reviewed_quote_share_actions_currency_and_class(self):
        # The real examples are tied to the original November 30 evidence, even after a new capture.
        sample = valuation.load(
            valuation.ROOT
            / valuation.DIR
            / "13f4a85d45fb3766cf9d95bf12312352391bd9b0b0a218f26a4e310376b9d500.json"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, digest in {
                "annual_valuation_evidence": "a46e104dd5f1e1dba9988dfbf6993d61fb59eef3d057b29b4896fe57993fecbc",
                "hk_annual_evidence": "74128bd91cea6012e443b2a82a47877e7913bf9042ad2ef93126466e04922208",
                "cn_annual_evidence": "8720be5196139b4cc461227fed0754842197215d876719a236fc9c5b9cd337cd",
            }.items():
                old = valuation.ROOT / "equity/state" / name
                dest = root / "equity/state" / name
                dest.mkdir(parents=True)
                for path in old.iterdir():
                    if path.name != "latest.json":
                        (dest / path.name).symlink_to(path)
                (dest / "latest.json").write_text(json.dumps({"sha256": digest}))
            by_code = {r["code"]: r for r in valuation.reviewed_rows(root, sample)}
        self.assertAlmostEqual(by_code["BKNG"]["fiscal_pe"], 150.39 / (165.57 / 25))
        self.assertEqual(by_code["SPGI"]["pe_status"], "分拆后持续经营收益待核")
        self.assertIsNone(by_code["SPGI"]["fiscal_pe"])
        self.assertIsNone(by_code["300502"]["fiscal_pe"])
        self.assertEqual(by_code["688256"]["pe_status"], "按股本调整估算")
        self.assertAlmostEqual(by_code["688256"]["fiscal_pe"], 1144.99 / (4.88 / 1.49))
        self.assertEqual(by_code["GOOGL"]["annual_eps"]["value"], 10.82)
        tencent = by_code["00700.HK"]["annual_eps"]
        self.assertEqual(tencent["original_currency"], "CNY")
        self.assertEqual(tencent["fx_date"], sample["goals"]["hk-stock"])

    def test_frozen_snapshot_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / valuation.DIR
            d.mkdir(parents=True)
            sha = "f" * 64
            (d / "latest.json").write_text(json.dumps({"sha256": sha}))
            (d / (sha + ".json")).write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "摘要"):
                valuation.read_snapshot(root)

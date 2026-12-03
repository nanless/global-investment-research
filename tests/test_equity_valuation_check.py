import copy
from datetime import datetime, timedelta
from hashlib import sha256
import json
import tempfile
import unittest
from pathlib import Path

from scripts import equity_valuation_check as valuation


class EquityValuationTests(unittest.TestCase):
    def test_daily_capture_compares_two_closes_without_equating_share_volume(self):
        cutoff = "2026-12-04T01:00:00+08:00"
        days = ("2026-12-01", "2026-12-02")
        ticks = [datetime.fromisoformat(day + "T09:30:00-05:00").timestamp() for day in days]
        source = {
            "meta": {"symbol": "BRK-B", "currency": "USD", "exchangeTimezoneName": "America/New_York"},
            "timestamp": ticks, "indicators": {"quote": [{"close": [573.72, 575.96], "volume": [3573900, 4788100]}]},
            "events": {"dividends": {"d": {"date": ticks[1], "amount": 0.25}},
                       "splits": {"s": {"date": ticks[0], "numerator": 2, "denominator": 1}}},
        }
        raw = json.dumps({"chart": {"result": [source]}}).encode()
        receipt = valuation.FetchReceipt("https://query1.finance.yahoo.com/v8/finance/chart/BRK-B",
                                          cutoff, sha256(raw).hexdigest(), len(raw))
        yahoo = valuation._yahoo_pair(raw, receipt, "BRK-B", "us-stock", days, [])
        row = {"key": "us-stock:BRK.B", "market": "us-stock", "code": "BRK.B"}
        direct = {"provider": "nasdaq_public_history", "receipt": {
                    "received_at": cutoff, "url": "https://api.nasdaq.com/api/quote/BRK.B/historical",
                    "source_sha256": "a"*64, "byte_length": 300},
                  "observations": {days[0]: {"close": 573.72, "shares_traded": 3573947},
                                   days[1]: {"close": 575.96, "shares_traded": 4791662}}}
        pair = valuation._cash_pair(row, days, yahoo, {("us", row["code"]): direct})
        self.assertEqual(pair["matched_close_dates"], list(days))
        self.assertEqual(pair["volume_scope"], "provider_reported_separately")
        self.assertNotEqual(direct["observations"][days[1]]["shares_traded"],
                            yahoo["observations"][days[1]]["shares_traded"])
        self.assertEqual(yahoo["reported_corporate_actions"]["dividends"][0]["amount"], 0.25)
        self.assertEqual(yahoo["reported_corporate_actions"]["splits"][0]["numerator"], 2)
        snap = {"captured_at": cutoff, "securities": [{**row, "daily_market_pair": pair}]}
        early = (datetime.fromisoformat(cutoff) - timedelta(microseconds=1)).isoformat()
        self.assertEqual(valuation.visible_cash_pairs(snap, early), {})
        self.assertEqual(valuation.visible_cash_pairs(snap, cutoff), {row["key"]: pair})

    def test_pinned_daily_snapshot_ignores_newer_latest_pointer(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / valuation.DIR
            directory.mkdir(parents=True)
            original = {"captured_at": "2026-12-02T18:30:00+08:00", "securities": []}
            raw = valuation.encoded(original)
            digest = sha256(raw).hexdigest()
            (directory / f"{digest}.json").write_bytes(raw)
            (directory / "latest.json").write_text(json.dumps({"sha256":"a"*64}))
            self.assertEqual(valuation.read_snapshot(root, digest=digest), original)
            (directory / f"{digest}.json").write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "摘要"):
                valuation.read_snapshot(root, digest=digest)

    def test_hk_daily_confirmation_accepts_timed_tencent_but_exposes_source_conflicts(self):
        days = ("2026-12-02", "2026-12-03")
        clock = "2026-12-04T01:00:00+08:00"
        code = "00700.HK"
        row = {"market": "hk-stock", "code": code, "tencent": {
                    "close": 341.8, "exchange_time": "2026-12-03T16:08:26+08:00"},
               "close_receipt": {"request_url": "https://qt.gtimg.cn/q=hk00700",
                                  "received_at": clock, "byte_length": 300,
                                  "response_sha256": "a"*64, "line_sha256": "b"*64}}
        yahoo = {"provider": "yahoo_finance", "receipt": {"received_at": clock},
                 "observations": {days[0]: {"close": 345}}}
        replies = {("hk", day): ({"received_at": clock}, {code: {"close": close}}, None)
                   for day, close in zip(days, (345.0, 341.8))}
        result = valuation._cash_pair(row, days, yahoo, replies)
        self.assertEqual(result["matched_close_dates"], list(days))
        self.assertEqual(result["conflicting_close_dates"], [])
        self.assertNotIn("shares_traded", result["quote_sources"][-1]["observations"][days[1]])
        yahoo["observations"][days[1]] = {"close": 342}
        result = valuation._cash_pair(row, days, yahoo, replies)
        self.assertEqual(result["matched_close_dates"], [days[0]])
        self.assertEqual(result["conflicting_close_dates"], [days[1]])

    def test_evaluate_uses_independent_pair_at_receipt_and_rejects_price_conflicts(self):
        days = ["2026-12-01", "2026-12-02"]
        received = "2026-12-04T02:14:43.636168+08:00"
        yahoo_url = "https://query1.finance.yahoo.com/v8/finance/chart/NVDA?interval=1d"
        direct_url = valuation.market_daily_evidence.nasdaq_url("NVDA", "prices", days)
        row = {
            "key": "us-stock:NVDA", "market": "us-stock", "code": "NVDA", "currency": "USD", "tencent": None,
            "yahoo_closes": {days[1]: 151.72}, "yahoo_url": yahoo_url, "archive_date": days[0], "archive_close": 156.67,
            "split_dates": [], "annual_eps": {"value": 4.90, "filed": "2026-03-01", "period_end": "2026-01-25",
                                               "currency": "USD", "accession": "annual"},
        }

        def source(provider, url):
            return {
                "provider": provider,
                "receipt": {"url": url, "byte_length": 500, "source_sha256": "a"*64, "received_at": received},
                "observations": {day: {"date": day, "close": value, "currency": "USD",
                                       "security_code": "NVDA", "price_label": "Close/Last"}
                                 for day, value in zip(days, (156.67, 151.72))},
            }

        row["daily_market_pair"] = {"target_dates": days, "quote_sources": [
            source("yahoo_finance", yahoo_url), source("nasdaq_public_history", direct_url),
        ]}
        captured = datetime.fromisoformat(received)
        snapshot = {"version": 1, "goals": {m: days[-1] for m in valuation.MARKETS},
                    "captured_at": received, "securities": [row]}
        self.assertEqual(valuation.evaluate(snapshot, as_of=captured-timedelta(microseconds=1)), [])
        checked, = valuation.evaluate(snapshot, as_of=captured)
        self.assertEqual(checked["price_status"], "双源相符")
        self.assertAlmostEqual(checked["fiscal_pe"], 151.72/4.90)
        self.assertEqual(checked["confirmed_price_source_urls"], [yahoo_url, direct_url])

        row["split_dates"] = [days[-1]]
        checked, = valuation.evaluate(snapshot)
        self.assertEqual(checked["current"], 151.72)
        self.assertEqual(checked["pe_status"], "年度后拆股需调整")
        self.assertIsNone(checked["fiscal_pe"])
        row["split_dates"] = []
        row["annual_eps"] = None
        checked, = valuation.evaluate(snapshot)
        self.assertEqual(checked["current"], 151.72)
        self.assertIsNone(checked["fiscal_pe"])
        row["tencent"] = {"exchange_time": "2026-12-02T16:00:00-05:00", "close": 152.0}
        row["yahoo_closes"][days[-1]] = 152.0
        checked, = valuation.evaluate(snapshot)
        self.assertEqual(checked["price_status"], "双源有分歧")
        self.assertIsNone(checked["current"])

    def test_only_explicit_ordinary_cash_hk_entitlement_can_keep_eps_basis(self):
        for known_cash in (
            "CLP HOLDINGS THIRD INTERIM DIVIDEND HKD0.63 PER SHARE",
            "CCB INTERIM (SEMI-ANNUAL) DIVIDEND RMB2.010 PER 10 SHARES (WITH OPTION TO ELECT TO RECEIVE IN RMB OR HKD)",
            "CSC INTERIM (SEMI-ANNUAL) DIVIDEND RMB2.90 PER 10 SHARES (EQUIVALENT TO HKD3.39 PER 10 SHARES)",
        ):
            self.assertTrue(valuation._cash_only_hkex_entitlement(known_cash))
        for capital_action in (
            "SIGENERGY FIRST CAPITALISATION ISSUE: 20 CAPITALISATION SHARES FOR 10 SHARES",
            "YUEXIU PROPERTY SPECIAL DIVIDEND BY WAY OF DISTRIBUTION IN SPECIE",
            "SAMPLE OPEN OFFER: 1 SHARE FOR 10 SHARES",
            "SAMPLE DIVIDEND HKD0.63 PER SHARE (WITH SCRIP OPTION)",
        ):
            self.assertFalse(valuation._cash_only_hkex_entitlement(capital_action))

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

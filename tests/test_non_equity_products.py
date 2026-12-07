"""Regression cases for dated contracts, settlement mechanics and publication lags."""
from copy import deepcopy
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import shutil

from scripts import non_equity_products as products


class ProductContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = products.ROOT / products.DIR
        cls.packet = products.read_packet(cls.folder)

    def report(self, packet=None):
        return products.evaluate(self.folder, self.packet if packet is None else packet)

    def test_every_channel_has_horizon_and_evidence(self):
        report = self.report()
        rows = {r["id"]: r for r in report["rows"]}
        self.assertEqual(len(rows), 13)
        for r in rows.values():
            self.assertTrue(r["drivers"] and r["formula"] and r["sources"] and r["missing"])
        self.assertEqual(rows["private_funds_trust"]["checks"], [])
        self.assertEqual({t["code"] for t in report["trials"]}, set(products.FUNDS))
        self.assertTrue(all(t["n"] > 100 and t["mae"] >= 0 and t["baseline_mae"] >= 0 for t in report["trials"]))

    def test_premium_uses_common_valuation_date(self):
        report = self.report()
        row = next(r for r in report["rows"] if r["id"] == "qdii_mrf")
        premium = next(c for c in row["checks"] if "同一估值日" in c["name"])
        close = products.closes("sz161125", self.packet["feeds"]["sz161125bars"]["text"])
        history = products.fund_history("161125", self.packet["feeds"]["f161125"]["text"])
        nav = {r["day"]: r["level"] for r in history}
        d = premium["as_of"]
        self.assertIn(d, nav.keys() & close.keys())
        self.assertAlmostEqual(premium["value"], (close[d] / nav[d] - 1) * 100, places=6)

    def test_usd_remittance_receipt_binds_html_prices_to_the_report_cutoff(self):
        packet = deepcopy(self.packet)
        cutoff = datetime.fromisoformat(packet["captured_at"])
        displayed = (cutoff - timedelta(minutes=7)).replace(microsecond=0)
        received = cutoff - timedelta(minutes=1)
        original = ("<table><tr><th>货币名称</th><th>现汇买入价</th><th>现钞买入价</th><th>现汇卖出价</th>"
                    "<th>发布日期</th></tr><tr><td>美元</td><td>665.03</td><td>650.00</td><td>667.83</td>"
                    f"<td>{displayed:%Y/%m/%d %H:%M:%S}</td></tr></table>")
        quote = {"bid": 6.6503, "ask": 6.6783, "stamp": displayed.isoformat()}
        receipt = {"text": original, "data": quote, "url": products.FX_URL, "name": "中国银行现汇牌价",
                   "received_at": received.isoformat(), "raw_sha256": sha256(original.encode()).hexdigest()}
        self.assertEqual(products.verified_bank_quote(receipt, received), quote)
        self.assertIsNone(products.verified_bank_quote(receipt, received - timedelta(microseconds=1)))
        packet["feeds"]["fx"] = receipt
        good = next(row for row in self.report(packet)["rows"] if row["id"] == "fx_deposits_wm")
        self.assertEqual(len(good["checks"]), 2)
        for bad in ({**receipt, "text": original.replace("665.03", "665.93")},
                    {**receipt, "data": {**quote, "bid": 6.0}},
                    {key: value for key, value in receipt.items() if key != "text"}):
            self.assertIsNone(products.verified_bank_quote(bad, cutoff))
            packet["feeds"]["fx"] = bad
            report = next(row for row in self.report(packet)["rows"] if row["id"] == "fx_deposits_wm")
            self.assertEqual(report["checks"], [])

    def test_cash_value_irr_and_units(self):
        for years, cash, expected in [(5, 486500, -.91099), (10, 527400, .66856)]:
            rate = products.surrender_irr(100000, 5, years, cash)
            self.assertAlmostEqual(rate, expected, places=4)
            self.assertAlmostEqual(sum(100000 * (1 + rate / 100) ** (years - i) for i in range(5)), cash)
        with self.assertRaises(ValueError):
            products.surrender_irr(100000, 5, 2, 500000)

    def test_xlre_sec_yield_binds_dated_issuer_table_and_instrument(self):
        received = datetime.fromisoformat("2026-12-04T02:15:12+08:00")
        text = ("<html><p>XLRE 81369Y860 US81369Y8600</p><p>Yields as of Dec 02 2026</p>"
                "<p>30 Day SEC Yield <b>3.30%</b></p><p>30 Day SEC Yield (Unsubsidized) 3.27%</p>"
                "<p>Fund Distribution Yield 3.36%</p></html>")

        def receipt(body):
            return {"url": products.XLRE_INCOME_URL, "text": body, "received_at": received.isoformat(),
                    "raw_sha256": sha256(body.encode()).hexdigest()}

        good = products.verified_xlre_sec_yield(receipt(text), received)
        self.assertEqual((good["observation_date"], good["sec_yield_30d_pct"]), ("2026-12-02", 3.30))
        self.assertIsNone(products.verified_xlre_sec_yield(receipt(text), received - timedelta(microseconds=1)))
        cases = (receipt(text.replace("US81369Y8600", "US81369Y8601")),
                 receipt(text.replace("Dec 02", "Dec 04")),
                 receipt(text.replace("30 Day SEC Yield <b>3.30%</b>", "")),
                 {**receipt(text), "text": text.replace("3.30%", "4.00%")})
        for bad in cases:
            self.assertIsNone(products.verified_xlre_sec_yield(bad, received))

    def test_direct_bank_and_issuer_pages_require_the_expected_final_url(self):
        response = MagicMock()
        response.__enter__.return_value = response
        with patch.object(products, "urlopen", return_value=response):
            for url in (products.FX_URL, products.XLRE_INCOME_URL):
                response.geturl.return_value = "https://example.invalid/copied-original"
                response.read.reset_mock()
                with self.assertRaisesRegex(ValueError, "返回地址不符"):
                    products.download(url)
                response.read.assert_not_called()
                response.geturl.return_value = url
                response.read.return_value = b"original"
                self.assertEqual(products.download(url), b"original")

    def test_tampered_snapshot_and_prior_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "latest.json").write_bytes((self.folder / "latest.json").read_bytes())
            import json
            head = json.loads((folder / "latest.json").read_bytes())
            (folder / head["file"]).write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                products.read_packet(folder)
        edited = deepcopy(self.packet)
        edited["captured_at"] = "1999-01-01T00:01:00+08:00"
        edited["as_of"] = "1999-01-01"
        with self.assertRaises(ValueError):
            self.report(edited)

    def test_future_tick_and_mismatched_convertible_timestamps(self):
        def change(packet, key, day, clock):
            feed = packet["feeds"][key]
            old = products.read_quote(key, feed["text"])[2].strftime("%Y%m%d%H%M%S")
            feed["text"] = feed["text"].replace(old, day.replace("-", "") + clock)
            feed["raw_sha256"] = sha256(feed["text"].encode("gb18030")).hexdigest()
        packet = deepcopy(self.packet)
        change(packet, "sh204001", "2099-01-01", "160000")
        with self.assertRaisesRegex(ValueError, "截点"):
            self.report(packet)
        packet = deepcopy(self.packet)
        packet["captured_at"] = f"{packet['as_of']}T23:59:59+08:00"
        change(packet, "sh688300", packet["as_of"], "101500")
        change(packet, "sh118064", packet["as_of"], "113000")
        row = next(r for r in self.report(packet)["rows"] if r["id"] == "convertible_bonds")
        self.assertEqual(row["checks"], [])

    def test_forward_is_first_write_and_skips_one_publication(self):
        codes = ("000009", "000205", "006662")
        begin = date(2024, 1, 1)
        histories = {code: [{"day": (begin + timedelta(days=i)).isoformat(), "level": 1, "other": 1,
                             "cumulative": .001 * i} for i in range(30)] for code in codes}
        cutoff = datetime(2024, 1, 30, 21, tzinfo=products.CST)
        histories["000009"][-1]["other"] = 99999
        regs = products.update_forward([], histories, cutoff)
        self.assertEqual(len(regs), 3)
        self.assertEqual(regs[0]["prediction"], 1)
        self.assertEqual(regs[0]["baseline"], 1)
        self.assertEqual(products.update_forward(regs, histories, cutoff + timedelta(hours=1)), regs)
        for code in codes:
            histories[code].append({"day": "2024-01-31", "level": 1, "other": 2, "cumulative": .03})
        next_cutoff = cutoff + timedelta(days=1)
        resolved = products.update_forward(regs, histories, next_cutoff)
        self.assertEqual(len(resolved), 6)
        self.assertEqual(resolved[0]["target_day"], "2024-01-31")
        self.assertEqual(resolved[0]["error"], 1)
        self.assertEqual(resolved[0]["baseline_error"], 1)
        self.assertIsNone(regs[0]["settled_at"])
        histories["000009"][-1]["other"] = 3
        self.assertEqual(products.update_forward(resolved, histories, next_cutoff)[0]["actual"], 2)

    def test_pricing_units_and_headers(self):
        stamp = datetime(2026, 11, 30, 15, 5, tzinfo=products.CST)
        self.assertEqual(products.quote_label("sh204001", stamp), "盘中")
        self.assertEqual(products.quote_label("sh118064", stamp), "收盘")
        with self.assertRaisesRegex(ValueError, "字段不匹配"):
            products.fund_history("000009", 'mk_000009_1y="0_1_2_3_4;";')
        with self.assertRaises(ValueError):
            products.closes("sz161125", '{"data":{"sz161125":{"day":[["2026-11-27","","NaN"]]}}}')
        row = next(r for r in self.report()["rows"] if r["id"] == "fx_deposits_wm")
        fx = products.verified_bank_quote(self.packet["feeds"]["fx"], datetime.fromisoformat(self.packet["captured_at"]))
        if fx is None or fx["stamp"][:10] != self.packet["as_of"]:
            self.assertEqual(row["checks"], [])
        else:
            break_even = next(x["value"] for x in row["checks"] if "盈亏平衡" in x["name"])
            self.assertAlmostEqual(break_even * 1.008, fx["ask"], places=5)

    def test_nav_distribution_and_error_gain_units(self):
        history = [{"level": 1.05, "other": 0.15, "cumulative": .20},
                   {"level": 1.01, "other": 0.20, "cumulative": .212}]
        self.assertAlmostEqual(products.outcomes("006662", history)[1], 1.0)
        self.assertEqual(products.outcomes("000009", history), [.15, .20])
        self.assertEqual(products.gain_interval([.01] * 100), [.01, .01])

    def test_one_failed_feed_keeps_original_time_and_all_failed_preserves_head(self):
        # Freeze the execution clock at the capture date, including when this test is run months later.
        captured = datetime.fromisoformat(self.packet["captured_at"]) + timedelta(minutes=1)
        class Clock(datetime):
            @classmethod
            def now(cls, zone=None):
                return captured.astimezone(zone)
        feed_by_url = {v["url"]: (k, v) for k, v in self.packet["feeds"].items()}
        def retained_body(url):
            if url == products.FX_URL:
                raise OSError("模拟银行暂缺")
            k, source = feed_by_url[url]
            return source["text"].encode("gb18030" if k in products.CODES else "utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / products.DIR
            shutil.copytree(self.folder, folder)
            with patch.object(products, "datetime", Clock), patch.object(products, "download", retained_body):
                report = products.capture(root)
            self.assertTrue(report["sources"]["fx"]["carried"])
            old = self.packet["feeds"]["fx"]
            self.assertEqual(report["sources"]["fx"]["received_at"], old.get("received_at", self.packet["captured_at"]))
            original = products.verified_bank_quote(old, captured)
            self.assertEqual(report["sources"]["fx"]["as_of"], original["stamp"] if original else None)
            self.assertEqual(products.read_packet(folder)["feeds"]["fx"]["data"]["stamp"], old["data"]["stamp"])
            head = folder / "latest.json"
            before = head.read_bytes()
            with patch.object(products, "download", side_effect=OSError("模拟全部暂缺")):
                with self.assertRaisesRegex(ValueError, "保留上次"):
                    products.capture(root)
            self.assertEqual(head.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

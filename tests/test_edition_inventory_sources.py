"""Verify that real quote and filing times survive source normalization."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from zoneinfo import ZoneInfo

from scripts import edition_disclosures as filings
from scripts import edition_inventory as inventory
from scripts.source_links import is_yahoo_hk_quote_reference


class EditionSourceTests(TestCase):
    def setUp(self):
        self.end = datetime(2026, 11, 30, 21, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.start = self.end - timedelta(days=1)

    def test_dated_exchange_price_url_is_preserved(self):
        url = "https://query1.finance.yahoo.com/v8/finance/chart/0700.HK?interval=1d"
        self.assertTrue(is_yahoo_hk_quote_reference("evidence[0].source_url", url))
        self.assertFalse(is_yahoo_hk_quote_reference("baseline_note", url))
        self.assertFalse(
            is_yahoo_hk_quote_reference(
                "evidence[0].source_url", url.replace(".com/", ".com.invalid/")
            )
        )

    def test_edition_and_local_window(self):
        inventory.check_capture_window("2026-11-30_1800", self.end)
        inventory.check_capture_window("2026-11-30_1130", self.end)
        with self.assertRaises(ValueError):
            inventory.check_capture_window("2026-11-30_1800", self.end.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            inventory.edition_name("../../2026-11-30_1800")

    def test_index_selects_by_receipt_before_reading_future_packet(self):
        source = inventory.ROOT / inventory.DIR / "2026-12-02_1800"
        original = inventory.read_packet(source)
        known_at = datetime.fromisoformat("2026-12-02T18:33:00+08:00")
        late_at = known_at + timedelta(minutes=20)
        with TemporaryDirectory() as directory:
            folder = Path(directory) / original["edition"]
            folder.mkdir()
            early = (source / "latest.json").read_bytes()
            early_digest = json.loads(early)["sha256"]
            early_record = source / (early_digest + ".json")
            (folder / early_record.name).write_bytes(early_record.read_bytes())
            late = {**original, "captured_at": late_at.isoformat()}
            late_raw = json.dumps(late).encode()
            late_digest = sha256(late_raw).hexdigest()
            late_record = folder / (late_digest + ".json")
            late_record.write_bytes(late_raw)
            pointer = folder / "latest.json"
            index_path = folder / inventory.AVAILABILITY
            index = {"version": 1, "receipts": {
                early_digest: original["captured_at"], late_digest: late_at.isoformat(),
            }}
            pointer.write_text(json.dumps({"sha256": late_digest}))
            index_path.write_text(json.dumps(index))
            self.assertEqual(inventory.select_as_of(folder, known_at)[0], early_digest)
            self.assertEqual(inventory.select_as_of(folder, late_at)[0], late_digest)
            pointer.write_bytes(b"damaged latest pointer")
            late_record.write_bytes(b"damaged future file")
            self.assertEqual(inventory.select_as_of(folder, known_at)[0], early_digest)
            with self.assertRaisesRegex(ValueError, "回执被修改"):
                inventory.select_as_of(folder, late_at)
            late_record.write_bytes(late_raw)
            index["receipts"][late_digest] = known_at.isoformat()
            index_path.write_text(json.dumps(index))
            with self.assertRaisesRegex(ValueError, "收件时间与索引不符"):
                inventory.select_as_of(folder, known_at)

    def test_shenzhen_filters_by_publication_second_and_checks_code(self):
        inside = {
            "publishTime": "2026-11-30 19:12:00",
            "secCode": ["000001"],
            "title": "公告",
            "attachPath": "/disc/example.pdf",
        }
        data = {
            "announceCount": 3,
            "data": [
                inside,
                {**inside, "publishTime": "2026-11-29 21:15:00"},
                {**inside, "publishTime": "2026-11-30 22:00:00"},
            ],
        }
        with mock.patch.object(
            filings.funds, "get", return_value=json.dumps(data).encode()
        ):
            urls, hashes, rows = filings.shenzhen("000001", self.start, self.end)
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["url"].startswith("https://disc.static.szse.cn/"))
            self.assertEqual(len(hashes[0]), 64)
            with self.assertRaises(ValueError):
                filings.shenzhen("000002", self.start, self.end)

    def test_hong_kong_rejects_incomplete_market_index(self):
        raw = json.dumps({"hasNextRow": True, "recordCnt": 22, "result": "[]"}).encode()
        with mock.patch.object(filings.market_daily_evidence, "receive", return_value=(raw, None)):
            with self.assertRaisesRegex(ValueError, "截断"):
                filings.hk_documents(self.start, self.end)

    def test_us_uses_acceptance_instant(self):
        series = {
            "acceptanceDateTime": [
                "2026-11-30T13:16:00Z",
                "2026-11-30T13:15:00Z",
                "2026-11-29T13:15:00Z",
            ],
            "form": ["8-K"] * 3,
            "primaryDocument": ["a.htm"] * 3,
            "accessionNumber": ["0000000001-26-000001"] * 3,
        }
        data = json.dumps({"cik": "1", "tickers": ["EX"], "filings": {"recent": series}}).encode()
        _, _, rows = filings.usa("EX", 1, self.start, self.end, lambda _: data)
        self.assertEqual([r["at"] for r in rows], ["2026-11-30T13:15:00+00:00"])

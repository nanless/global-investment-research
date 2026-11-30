"""Verify that real quote and filing times survive source normalization."""

from datetime import datetime, timedelta
import json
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
        with self.assertRaises(ValueError):
            inventory.check_capture_window("2026-11-30_1130", self.end)
        with self.assertRaises(ValueError):
            inventory.edition_name("../../2026-11-30_1800")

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
        with mock.patch.object(filings.cn, "request", return_value=raw):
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
        data = json.dumps({"cik": "1", "filings": {"recent": series}}).encode()
        _, _, rows = filings.usa("EX", 1, self.start, self.end, lambda _: data)
        self.assertEqual([r["at"] for r in rows], ["2026-11-30T13:15:00+00:00"])

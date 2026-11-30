from datetime import datetime
import json
import unittest
from urllib.parse import parse_qs, urlsplit

from scripts import hk_annual_refresh as refresh


BASE = {"key": "hk-stock:00005.HK", "period_end": "2025-12-31",
        "source_query":"https://www1.hkexnews.hk/search/titleSearchServlet.do?stockId=5&market=SEHK"}


class HKAnnualRefreshTests(unittest.TestCase):
    def test_new_filing_pauses_old_numbers_and_does_not_fetch_quotes(self):
        incoming = {"STOCK_CODE":"00005","DATE_TIME":"28/11/2026 12:15","TITLE":"Revised annual report",
                    "FILE_LINK":"/listedco/test.pdf"}
        def download(url):
            args = parse_qs(urlsplit(url).query)
            self.assertEqual(args["fromDate"], ["20261127"])
            self.assertEqual(args["toDate"], ["20261129"])
            rows = [incoming] if args["t1code"] == ["40000"] else []
            return json.dumps({"result":json.dumps(rows), "recordCnt":len(rows), "hasNextRow":False}).encode()
        row = refresh.refresh_row(BASE, "2026-11-27", "2026-11-30", download)
        self.assertIn("新年度披露", row["exclusion"])
        self.assertEqual(len(row["filing_rechecks"]), 2)
        self.assertEqual(row["new_filings"][0]["title"], incoming["TITLE"])

    def test_wrong_issuer_or_incomplete_page_cannot_clear_the_annual_review(self):
        def fetch(_):
            return b'{"result":"[]","recordCnt":5,"hasNextRow":true}'
        row = refresh.refresh_row(BASE, "2026-11-27", "2026-11-30", fetch)
        self.assertIn("分页", row["exclusion"])

    def test_fixing_uses_the_official_release_date_and_currency_direction(self):
        ts = int(datetime(2026,11,30,9,15,tzinfo=refresh.HKT).timestamp()*1000)
        raw = json.dumps({"head":{"ts":ts}, "data":{"vo":{"showDateForCn":"2026年11月30日",
             "price":"1美元对人民币6.7元，100日元对人民币4.20元，1港元对人民币0.85元"}}}).encode()
        fx = refresh.fixing("2026-11-30", lambda _: raw)
        self.assertEqual(fx["cny_per_hkd"], "0.85")
        self.assertEqual(fx["cny_per_usd"], "6.7")
        with self.assertRaisesRegex(ValueError, "日期|发布日"):
            refresh.fixing("2026-12-01", lambda _: raw)

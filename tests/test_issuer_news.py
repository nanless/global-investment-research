"""Exercise normal security-index adapters with narrowly scoped responses."""

from datetime import datetime
from hashlib import sha256
import io
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from scripts.providers import issuer_news as issuer


START = datetime.fromisoformat("2026-12-03T08:00:00+08:00")
END = datetime.fromisoformat("2026-12-03T23:00:00+08:00")


def response_json(value):
    return json.dumps(value, ensure_ascii=False).encode()


def query(name, loader, start=START, end=END):
    with patch.object(issuer.Search, "load", side_effect=loader):
        return issuer.query(name, start, end, 4)


class IssuerNewsTest(TestCase):
    def test_shanghai_fund_checks_catalogue_security_date_path_and_count(self):
        row = {"SECURITY_CODE": "513300", "TITLE": "份额公告", "SSEDATE": "2026-12-03",
               "URL": "/disclosure/fund/announcement/c/new/2026-12-03/513300_20261203_06CK.pdf"}
        packet = {"sqlId": "COMMON_PL_JJXX_JJGG_NEW_L", "pageHelp": {"total": 1}, "result": [row]}

        def fetch(url, **kwargs):
            self.assertEqual(parse_qs(urlsplit(url).query)["SECURITY_CODE"], ["513300"])
            return response_json(packet)

        rows, _, complete, issue = query("sse_fund:513300", fetch)
        self.assertTrue(complete)
        self.assertIsNone(issue)
        self.assertTrue(rows[0].date_only)
        self.assertEqual(rows[0].listed_at.date().isoformat(), "2026-12-03")

        path = row["URL"].replace("06CK", "6B0X")
        packet["result"].append({**row, "SECURITY_CODE": "513800", "URL": path})
        packet["pageHelp"]["total"] = 2
        rows, _, complete, issue = query("sse_fund:513300", fetch)
        self.assertEqual(rows, [])
        self.assertFalse(complete)
        self.assertIn("其他证券", issue)

        packet["result"][1]["SECURITY_CODE"] = "513300"
        packet["result"][1]["URL"] = path.replace("513300", "513800")
        self.assertIn("原件路径", query("sse_fund:513300", fetch)[3])
        packet["result"][1]["SSEDATE"] = "2026-12-02"
        self.assertIn("超出索引范围", query("sse_fund:513300", fetch)[3])

    def test_shanghai_returns_verified_first_page_and_marks_truncation(self):
        prefix = "/disclosure/listedinfo/announcement/c/new/2026-12-03/601899_20261203_"
        rows = [{"SECURITY_CODE": "601899", "TITLE": str(i), "SSEDATE": "2026-12-03",
                 "URL": prefix + f"Q{i:03}.pdf"} for i in range(25)]
        packet = {"productId": "601899", "pageHelp": {"total": 27}, "result": rows}
        found, _, complete, issue = query("sse_stock:601899", lambda *a, **k: response_json(packet))
        self.assertEqual(len(found), 25)
        self.assertFalse(complete)
        self.assertIsNone(issue)

    def test_beijing_binds_exchange_marker_org_and_document(self):
        roster = {"stockList": [{"code": "920002", "orgId": "gfbj0873843"}]}
        row = {"secCode": "920002", "orgId": "gfbj0873843", "pageColumn": "BJS",
               "announcementTime": 1795363200000, "announcementId": "1225684282",
               "adjunctUrl": "finalpage/2026-11-23/1225684282.PDF", "announcementTitle": "分派"}
        packet = {"announcements": [row], "totalAnnouncement": 1, "hasMore": False}

        def fetch(url, data=None, **kwargs):
            if url == issuer.CNINFO_ROSTER:
                return response_json(roster)
            self.assertEqual(parse_qs(data.decode())["stock"], ["920002,gfbj0873843"])
            return response_json(packet)

        low = datetime.fromisoformat("2026-11-23T00:00:00+08:00")
        high = datetime.fromisoformat("2026-11-23T23:59:00+08:00")
        found, _, complete, issue = query("bse_stock:920002", fetch, low, high)
        self.assertEqual(found[0].identity, "1225684282")
        self.assertTrue(complete)
        self.assertIsNone(issue)
        row["pageColumn"] = "SZE"
        self.assertIn("身份", query("bse_stock:920002", fetch, low, high)[3])
        row["pageColumn"] = "BJS"
        row["announcementTime"] -= 86_400_000
        self.assertIn("超出索引范围", query("bse_stock:920002", fetch, low, high)[3])

    def test_hong_kong_binds_predictive_security_id_and_combines_dates(self):
        rows = [{"STOCK_CODE": "07200<br/>03033<br/>", "NEWS_ID": "doc-one",
                 "DATE_TIME": "03/12/2026 22:05", "TITLE": "基金披露",
                 "FILE_LINK": "/listedco/listconews/sehk/2026/1203/2026120302412_c.xlsx"}]

        def fetch(url, **kwargs):
            params = parse_qs(urlsplit(url).query)
            if url.startswith(issuer.HKEX_IDENTITIES):
                self.assertEqual(params["name"], ["03033"])
                return b'callback({"stockInfo":[{"stockId":1000054062,"code":"03033"},{"stockId":781,"code":"00388"}]});'
            self.assertEqual(params["stockId"], ["1000054062"])
            self.assertEqual(params["fromDate"], ["20261203"])
            self.assertEqual(params["toDate"], ["20261204"])
            return response_json({"recordCnt": 1, "hasNextRow": False, "result": json.dumps(rows)})

        end = datetime.fromisoformat("2026-12-04T00:30:00+08:00")
        found, _, complete, issue = query("hkex_fund:03033", fetch, START, end)
        self.assertEqual([(row.identity, row.listed_at.isoformat()) for row in found],
                         [("doc-one", "2026-12-03T22:05:00+08:00")])
        self.assertTrue(complete)
        self.assertIsNone(issue)
        rows[0]["FILE_LINK"] = "https://www1.hkexnews.hk/fee.pdf"
        self.assertEqual(query("hkex_fund:03033", fetch, START, end)[0], [])
        rows[0]["STOCK_CODE"] = "03030"
        self.assertIn("其他证券", query("hkex_fund:03033", fetch, START, end)[3])

    def test_sec_binds_cik_ticker_primary_document_and_known_acceptance_clock(self):
        doc = {"cik": "0001045810", "tickers": ["NVDA"], "name": "NVIDIA CORP",
               "filings": {"files": [{"name": "older"}], "recent": {
                   "acceptanceDateTime": ["2026-12-03T01:50:05Z", "2026-11-20T22:58:46Z"],
                   "accessionNumber": ["0001197649-26-000015", "0001197649-26-000001"],
                   "primaryDocument": ["xslF345X06/wk-form3_1796262602.xml", ""], "form": ["3", "3"],
               }}}
        loader = lambda *a, **k: response_json(doc)
        found, _, complete, issue = query("us_stock:NVDA@0001045810", loader)
        self.assertTrue(complete)
        self.assertIsNone(issue)
        self.assertEqual(found[0].listed_at.isoformat(), "2026-12-03T01:50:05+00:00")
        self.assertIn("/1045810/000119764926000015/", found[0].url)
        self.assertIn("证券代码", query("us_stock:MSFT@0001045810", loader)[3])
        doc["tickers"].append("OTHER")
        self.assertIn("多份额", query("us_fund:NVDA@0001045810", loader)[3])
        doc["filings"]["recent"]["primaryDocument"][0] = "/off-origin"
        self.assertEqual(query("us_stock:NVDA@0001045810", loader)[0], [])

    def test_tdnet_two_pages_and_preserves_completed_page_on_next_page_failure(self):
        def page(start, code, name, identity):
            return (f'2026年12月03日 <div>{start}～{start}件&nbsp;/&nbsp;全2件</div>'
                    f'<td class="evennew-L kjTime">18:15</td><td class="evennew-M kjCode">{code}</td>'
                    f'<td class="evennew-M kjName">{name}</td><td class="evennew-M kjTitle">'
                    f'<a href="{identity}.pdf">取引所開示</a></td>').encode()

        def fetch(url, **kwargs):
            if "I_list_001_20261203" in url:
                return page(1, "13054", "ETF", "140120261203591571")
            if "I_list_002_20261203" in url:
                return page(2, "72030", "株式", "140120261203591126")
            raise HTTPError(url, 404, "unavailable", None, None)

        end = datetime.fromisoformat("2026-12-03T23:00:00+09:00")
        rows, _, complete, issue = query("jp_fund:13054", fetch, START, end)
        self.assertTrue(complete)
        self.assertIsNone(issue)
        self.assertEqual(rows[0].listed_at.isoformat(), "2026-12-03T18:15:00+09:00")
        self.assertEqual(query("jp_stock:72030", fetch, START, end)[0][0].identity, "140120261203591126.pdf")
        fetch_failed = lambda url, **kw: fetch(url.replace("002", "003"), **kw)
        rows, _, complete, issue = query("jp_fund:13054", fetch_failed, START, end)
        self.assertEqual(len(rows), 1)
        self.assertFalse(complete)
        self.assertIn("404", issue)

    def test_taiwan_rolling_snapshot_never_attests_full_window(self):
        content = [{"公司代號": "2317", "發言日期": "1151203", "發言時間": "123019",
                    "主旨 ": "重大訊息", "公司名稱": "鴻海"}]
        rows, _, complete, issue = query("twse_stock:2317", lambda *a, **k: response_json(content))
        self.assertFalse(complete)
        self.assertIsNone(issue)
        self.assertEqual(rows[0].listed_at.isoformat(), "2026-12-03T12:30:19+08:00")
        self.assertEqual(rows[0].url, issuer.TWSE)

    def test_manager_exact_product_cannot_claim_full_pagination(self):
        page = ('<input type="hidden" name="fundcode" value="513300">'
                '<div class="li middle-box"><div class="item">'
                '<a href="../c/2026-12-03/1019953.shtml">风险提示及临时停牌公告</a></div>'
                '<div class="item">2026-12-03</div></div>')
        found, _, complete, issue = query("chinaamc_fund:513300", lambda *a, **k: page.encode())
        self.assertFalse(complete)
        self.assertIsNone(issue)
        self.assertTrue(found[0].date_only)
        self.assertEqual(found[0].url, "https://www.chinaamc.com/c/2026-12-03/1019953.shtml")
        self.assertIsNone(issuer.target("chinaamc_fund:164824"))
        wrong = page.replace('value="513300"', 'value="513800"')
        self.assertIn("份额不符", query("chinaamc_fund:513300", lambda *a, **k: wrong.encode())[3])

    def test_receipt_commits_raw_bytes_and_response_address(self):
        packet = {"cik": 1045810, "tickers": ["NVDA"], "filings": {"files": [], "recent": {
            "acceptanceDateTime": [], "accessionNumber": [], "primaryDocument": [], "form": [],
        }}}
        raw = response_json(packet)
        url = issuer.SEC + "CIK0001045810.json"

        class Reply(io.BytesIO):
            def __init__(self, effective):
                super().__init__(raw)
                self.effective = effective

            def geturl(self):
                return self.effective

        with patch.object(issuer, "urlopen", return_value=Reply(url)):
            _, receipts, complete, issue = issuer.query("us_stock:NVDA@0001045810", START, END, 4)
            self.assertEqual(receipts, [{"url": url, "sha256": sha256(raw).hexdigest()}])
            self.assertTrue(complete)
            self.assertIsNone(issue)
        with patch.object(issuer, "urlopen", return_value=Reply("https://unknown.invalid/fake.json")):
            _, receipts, complete, issue = issuer.query("us_stock:NVDA@0001045810", START, END, 4)
            self.assertEqual(receipts, [])
            self.assertFalse(complete)
            self.assertIn("重定向", issue)

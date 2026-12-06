"""Verify exact trading dates, corporate actions, source identities and receipts."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import edition_disclosures
from scripts.providers import market_daily_evidence as market
from scripts.providers.http import FetchReceipt


DAYS = ("2026-12-01", "2026-12-02")
RECEIVED = "2026-12-04T01:45:42.031380+08:00"


def packet(data):
    return json.dumps(data, ensure_ascii=False).encode()


def receipt(raw, url):
    return FetchReceipt(url, RECEIVED, sha256(raw).hexdigest(), len(raw))


class MarketDailyEvidenceTest(TestCase):
    def test_hk_cash_uses_close_and_share_fields_separates_entitlement_and_honors_receipt(self):
        raw = (
            'DAILY QUOTATIONS\nDATE: 03 DEC 2026 (THURSDAY)\n<a name = "quotations">QUOTATIONS</a>\n'
            '    939 CCB  HKD   5.25    5.35    5.42      150,240\n'
            '                  5.38    5.36    5.29      811,000\n'
            '<a name="sales_all">SALES</a>\n<a name = "other_info">OTHER</a>\n'
            '1. STOCKS EX-ENTITLEMENT TODAY\nCODE  NAME OF STOCK    EX-ENTITLEMENT ITEM\n'
            '  939 CCB  INTERIM DIVIDEND RMB2.01 PER 10 SHARES\n'
            '           (WITH OPTION TO RECEIVE IN HKD)\n2. INDEX AMENDMENT\n</html>'
        ).encode()
        day = "2026-12-03"
        url = "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261203e.htm"
        proof = receipt(raw, url)
        row = market.hkex_cash_day(raw, proof, day, ["00939.HK"], cutoff=RECEIVED)["00939.HK"]
        self.assertEqual((row["previous_close_printed"], row["close"], row["shares_traded"], row["turnover"]),
                         (5.25, 5.38, 150240, 811000))
        self.assertEqual(row["entitlement_status"], "listed")
        self.assertIn("RMB2.01 PER 10 SHARES", row["entitlement"])
        before = datetime.fromisoformat(RECEIVED) - timedelta(microseconds=1)
        with self.assertRaisesRegex(ValueError, "尚不可用"):
            market.hkex_cash_day(raw, proof, day, ["00939.HK"], cutoff=before.isoformat())
        no_actions = raw.replace(b"2. INDEX AMENDMENT", b"2. MISSING")
        row = market.hkex_cash_day(no_actions, receipt(no_actions, url), day, ["00939.HK"], cutoff=RECEIVED)["00939.HK"]
        self.assertEqual(row["entitlement_status"], "unavailable")
        self.assertIsNone(row["entitlement"])

    def test_hk_market_index_rejects_truncation_duplicate_and_out_of_day_but_keeps_joint_codes(self):
        row = {"NEWS_ID": "9215", "DATE_TIME": "03/12/2026 16:06", "TITLE": "联合公告",
               "FILE_LINK": "/listedco/listconews/gem/2026/1203/2026120301122_c.pdf",
               "STOCK_CODE": "00700<br/>00939"}
        raw = {"recordCnt": 1, "loadedRecord": 1, "hasNextRow": False, "result": json.dumps([row])}
        found, total = market.hkex_index_rows(packet(raw), "2026-12-03")
        self.assertEqual(total, 1)
        self.assertEqual([code for code, _ in found], ["00700", "00939"])
        for bad in ({**raw, "loadedRecord": 0},
                    {**raw, "recordCnt": 2, "loadedRecord": 2, "result": json.dumps([row, row])},
                    {**raw, "result": json.dumps([{**row, "DATE_TIME": "02/12/2026 16:06"}])}):
            with self.assertRaises(ValueError):
                market.hkex_index_rows(packet(bad), "2026-12-03")

    def test_nasdaq_binds_two_days_both_fields_and_berkshire_share_class(self):
        rows = [{"date": "12/02/2026", "close": "$504.55", "volume": "1,650,030"},
                {"date": "12/01/2026", "close": "$510.23", "volume": "1,205,700"}]
        data = {"status": {"rCode": 200}, "data": {"symbol": "BRK/B", "totalRecords": 2, "tradesTable": {
            "headers": {"close": "Close/Last", "volume": "Volume"}, "rows": rows,
        }}}
        url = market.nasdaq_url("BRK.B", "prices", DAYS)
        raw = packet(data)
        found = market.nasdaq_price_days(raw, receipt(raw, url), "BRK.B", DAYS, cutoff=RECEIVED)
        self.assertEqual(list(found), list(DAYS))
        self.assertEqual(found[DAYS[-1]]["shares_traded"], 1650030)
        self.assertEqual(found[DAYS[-1]]["price_label"], "Close/Last")
        with self.assertRaisesRegex(ValueError, "字节"):
            market.nasdaq_price_days(raw+b" ", receipt(raw, url), "BRK.B", DAYS, cutoff=RECEIVED)
        data["data"]["symbol"] = "BRK/A"
        raw = packet(data)
        with self.assertRaisesRegex(ValueError, "证券"):
            market.nasdaq_price_days(raw, receipt(raw, url), "BRK.B", DAYS, cutoff=RECEIVED)

    def test_nasdaq_segment_without_a_dividend_table_is_unknown(self):
        raw = packet({"status": {"rCode": 200}, "data": {"dividends": {"headers": None, "rows": None}}})
        url = market.nasdaq_url("NVDA", "dividends")
        with self.assertRaisesRegex(ValueError, "缺少"):
            market.nasdaq_cash_dividends(raw, receipt(raw, url), "NVDA", DAYS, cutoff=RECEIVED)
        raw = packet({"status": {"rCode": 200}, "data": {"dividends": {
            "headers": {"exOrEffDate": "Ex/EFF Date"},
            "rows": [{"exOrEffDate": "12/02/2026", "type": "Cash", "amount": "$0.25"}],
        }}})
        found = market.nasdaq_cash_dividends(raw, receipt(raw, url), "NVDA", DAYS, cutoff=RECEIVED)
        self.assertEqual(found[0]["cash_per_share"], 0.25)

    def test_blocked_primary_trips_breaker_after_five_distinct_ciks_and_vendor_index_stays_out_of_verified_documents(self):
        clock_start = datetime.fromisoformat("2026-12-02T21:39:00+08:00")
        clock_end = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        ciks = {"NVDA": 1045810, "AAPL": 320193, "MSFT": 789019, "AMZN": 1018724, "META": 1326801, "GOOGL": 1652044}
        fleet = edition_disclosures._UsIndexes(ciks)
        fleet.sec_backoff_base = 0
        calls = []

        def deny_403(url):
            calls.append(url)
            raise HTTPError(url, 403, "Forbidden", None, None)

        fleet.sec_fetch = deny_403
        url = market.nasdaq_filing_url("NVDA")
        link = "https://app.quotemedia.com/data/downloadFiling?ref=320525583&symbol=NVDA&dateFiled=2026-12-02&formType=3"
        raw = packet({"status": {"rCode": 200}, "data": {"symbol": "NVDA", "totalRecords": 200, "rows": [
            {"companyName": "NVIDIA Corporation", "filed": "12/02/2026", "formType": "3", "view": {"htmlLink": link}},
        ]}})
        with patch.object(edition_disclosures, "sleep"), \
                patch.object(market, "receive", return_value=(raw, receipt(raw, url))):
            result = fleet.check("NVDA", clock_start, clock_end)
        # Single-CIK 403 retries bounded (<= 2 retries => 3 attempts) and does NOT trip global breaker yet.
        self.assertEqual(len(calls), 1 + fleet.SEC_MAX_RETRIES)
        self.assertFalse(fleet.sec_stopped.is_set())
        self.assertEqual(result["status"], "partial")
        self.assertIn("HTTP 403", result["issue"].replace("Error ", ""))
        self.assertEqual(result["documents"], [])
        self.assertEqual(result["index_leads"][0]["precision"], "day")
        self.assertEqual(result["index_coverage"]["rows_reported"], 200)

        # 4 more distinct-CIK 403s (5 consecutive distinct CIKs total) trip the circuit breaker.
        with patch.object(edition_disclosures, "sleep"):
            for ticker in ("AAPL", "MSFT", "AMZN", "META"):
                with self.assertRaises(HTTPError):
                    fleet.sec_document(edition_disclosures.sec.urls(ciks[ticker])[0])
            self.assertTrue(fleet.sec_stopped.is_set())
            before_sixth = len(calls)
            with self.assertRaisesRegex(ValueError, "熔断停止"):
                fleet.sec_document(edition_disclosures.sec.urls(ciks["GOOGL"])[0])
            self.assertEqual(len(calls), before_sixth)

    def test_sec_rate_limit_retries_bounded_without_tripping_global_breaker(self):
        fleet = edition_disclosures._UsIndexes({"NVDA": 1045810, "AAPL": 320193})
        fleet.sec_backoff_base = 0
        first, second = (edition_disclosures.sec.urls(cik)[0] for cik in (1045810, 320193))
        ok_raw = b'{"cik": "0000320193"}'
        responses = [
            HTTPError(first, 429, "Too Many Requests", None, None),
            HTTPError(first, 429, "Too Many Requests", None, None),
            HTTPError(first, 429, "Too Many Requests", None, None),
            HTTPError(second, 429, "Too Many Requests", None, None),
            (ok_raw, receipt(ok_raw, second)),
        ]
        with patch.object(edition_disclosures, "sleep"), \
                patch.object(market, "receive", side_effect=responses) as get:
            with self.assertRaises(HTTPError):
                fleet.sec_document(first)
            self.assertEqual(get.call_count, 1 + fleet.SEC_MAX_RETRIES)
            self.assertFalse(fleet.sec_stopped.is_set())
            # Second issuer is NOT blocked by first issuer's 429 and recovers within bounded retries.
            self.assertEqual(fleet.sec_document(second), ok_raw)
        self.assertEqual(get.call_count, 1 + fleet.SEC_MAX_RETRIES + 2)

    def test_partial_hk_days_complete_together_without_losing_first_receipt(self):
        dates = ("2026-12-02", "2026-12-03")
        start, end = (datetime.fromisoformat(day + "T20:00:00+08:00") for day in dates)
        rows = []
        for i, day in enumerate(dates):
            source = {"url": market.hkex_index_url(day), "source_sha256": str(i) * 64,
                      "received_at": f"2026-12-04T02:0{i}:00+08:00", "date": day, "row_count": 1}
            rows.append({"key": "hk-stock:00700.HK", "status": "partial", "issue": "另一日暂缺",
                         "index_receipts": [source], "documents": [{"at": day + "T21:00:00+08:00", "title": day}]})
        merged = edition_disclosures._retain_partial_index(*rows, start, end)
        self.assertEqual(merged["status"], "checked")
        self.assertNotIn("issue", merged)
        self.assertEqual([row["title"] for row in merged["documents"]], list(dates))
        self.assertEqual(merged["index_receipts"][0], rows[0]["index_receipts"][0])

    def test_repeated_us_page_never_discards_an_earlier_unchanged_lead(self):
        first_time, new_time = "2026-12-04T01:01:00+08:00", "2026-12-04T02:01:00+08:00"
        start, end = (datetime.fromisoformat(day + "T20:00:00+08:00") for day in DAYS)
        link = market.nasdaq_filing_url("NVDA")
        def row(stamp, row_hash, refs):
            return {"key": "us-stock:NVDA", "status": "partial",
                    "index_receipts": [{"url": link, "source_sha256": row_hash * 64, "received_at": stamp}],
                    "index_leads": [{"url": f"https://app.quotemedia.com/data/downloadFiling?ref={ref}",
                                     "source_item_id": ref, "at": DAYS[1], "title": ref, "first_seen_at": stamp}
                                    for ref in refs]}
        first, new = row(first_time, "a", ["1", "2"]), row(new_time, "b", ["2", "3"])
        result = edition_disclosures._retain_partial_index(first, new, start, end)
        self.assertEqual(result["status"], "partial")
        self.assertEqual({lead["source_item_id"]: lead["first_seen_at"] for lead in result["index_leads"]},
                         {"1": first_time, "2": first_time, "3": new_time})
        self.assertEqual(len(result["response_hashes"]), 2)

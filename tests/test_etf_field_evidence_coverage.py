from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.edition_research_page import _current_fund_evidence, render_fund_source_coverage
from scripts.gir_core.cas import read_cas_json
from scripts.non_equity_funds import FT_UCITS_XID_MAP, ft_fund_price_request


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = datetime.fromisoformat("2026-12-02T18:33:00+08:00")


def receipt(url, hour="18:00", digest="a"):
    return {
        "url": url,
        "response_sha256": digest * 64,
        "received_at": f"2026-12-02T{hour}:00+08:00",
    }


class ETFFieldCoverageTest(unittest.TestCase):
    def test_receipt_timing_and_valuation_day(self):
        yahoo = "https://query1.finance.yahoo.com/v8/finance/chart/513800.SS?interval=1d&period1=1776211200&period2=1796256000"
        tencent = "https://qt.gtimg.cn/q=sh513800"
        sse = "https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode=513800"
        record = {
            "code": "513800", "currency": "CNY", "channel": "境内QDII",
            "quality": "双渠道收盘相符", "close": 1.0, "nav": 1.0, "fee": "0.00%",
            "day": "2026-12-02", "last_nav_date": "2026-12-02",
            "quote_received_at": CUTOFF.isoformat(),
            "price_sources": [receipt(yahoo), receipt(tencent, "18:40", "b")],
            "nav_sources": [{**receipt(sse), "observation_date": "2026-12-02"}],
        }
        self.assertEqual(_current_fund_evidence(record, CUTOFF), ("部分", "凭证齐", "部分"))
        record["last_nav_date"] = "2026-12-01"
        self.assertEqual(_current_fund_evidence(record, CUTOFF), ("部分", "只有旧值", "部分"))
        record["price_sources"][1] = receipt(tencent, digest="b")
        self.assertEqual(_current_fund_evidence(record, CUTOFF)[0], "凭证齐")
        record["last_nav_date"] = record["day"]
        invalid_prices = (
            [receipt(tencent), receipt(tencent.replace("qt.gtimg.cn", "web.ifzq.gtimg.cn"), digest="b")],
            [receipt(yahoo), {**receipt(tencent, digest="b"), "issue": "timeout"}],
            [receipt(yahoo), receipt(tencent.replace("513800", "513300"), digest="b")],
            [receipt(yahoo), receipt(tencent, "14:59", "b")],
            [receipt(yahoo), receipt(tencent)],
            [receipt(yahoo.replace("interval=1d", "interval=1m")), receipt(tencent, digest="b")],
            [receipt(yahoo), {**receipt(tencent, digest="b"), "observation_date": "2026-12-01"}],
        )
        for prices in invalid_prices:
            with self.subTest(prices=prices):
                self.assertEqual(_current_fund_evidence({**record, "price_sources": prices}, CUTOFF)[0], "部分")
        for nav in ({**receipt(sse, "14:59"), "observation_date": "2026-12-02"},
                    {**receipt(sse.replace("513800", "513300")), "observation_date": "2026-12-02"},
                    {**receipt(sse), "error": "bad payload", "observation_date": "2026-12-02"},
                    receipt(sse), {**receipt(sse), "observation_date": "2026-12-01"},
                    {**receipt("https://data.example.invalid/513800"), "observation_date": "2026-12-02"}):
            with self.subTest(nav=nav):
                self.assertEqual(_current_fund_evidence({**record, "nav_sources": [nav]}, CUTOFF)[1], "部分")
        record["fee"] = "只找到 2026 年合同说明"
        self.assertEqual(_current_fund_evidence(record, CUTOFF)[2], "缺少")
        self.assertEqual(_current_fund_evidence({}, CUTOFF), ("缺少", "缺少", "缺少"))

    def test_real_ledger_keeps_fund_class_denominators(self):
        edition = "2026-12-02_1800"
        state = {"edition_id": edition, "as_of_cst": CUTOFF.isoformat()}
        folder = ROOT / "equity/state/edition_inventory" / edition
        pointer = json.loads((folder / "latest.json").read_bytes())["sha256"]
        records = read_cas_json(folder, pointer)["rows"]
        counts = Counter(record["asset_class"] for record in records)
        received = Counter(_current_fund_evidence(record, CUTOFF)[:2] for record in records)
        self.assertEqual(received, {("凭证齐", "凭证齐"): 13, ("凭证齐", "只有旧值"): 132,
                                    ("凭证齐", "缺少"): 26, ("部分", "凭证齐"): 2, ("部分", "缺少"): 8})
        by_code = {r["code"]: r for r in records}
        ib01, igln = by_code["IB01"], by_code["IGLN"]

        def identity(code):
            return {"fund_code": code, "xid": FT_UCITS_XID_MAP[code], "response_label": code,
                    "response_xid": FT_UCITS_XID_MAP[code], "response_exchange": "LSE", "response_currency": "USD",
                    "body_sha256": sha256(ft_fund_price_request(code)).hexdigest()}

        complete = {**ib01, "price_sources": [ib01["price_sources"][0],
                    {**ib01["price_sources"][1], "ft_request": identity("IB01")}]}
        swapped = {**ib01, "price_sources": [ib01["price_sources"][0],
                   {**igln["price_sources"][1], "ft_request": identity("IGLN")}]}
        self.assertEqual(_current_fund_evidence(complete, CUTOFF)[0], "凭证齐")
        self.assertEqual(_current_fund_evidence(swapped, CUTOFF)[0], "部分")
        mismatched_response = {**identity("IB01"), "response_xid": FT_UCITS_XID_MAP["IGLN"]}
        self.assertEqual(_current_fund_evidence({**ib01, "price_sources": [ib01["price_sources"][0],
                         {**igln["price_sources"][1], "ft_request": mismatched_response}]}, CUTOFF)[0], "部分")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "equity/state/etf_universe.json"
            catalog.parent.mkdir(parents=True)
            catalog.write_text(json.dumps({"edition_id": edition, "etfs": records}), encoding="utf-8")
            published = render_fund_source_coverage(root, state, records)
            self.assertIn(f"本期登记的 {len(records)} 只基金", published)
            self.assertEqual(published.count("<tr>"), 1 + 3 * len(counts))
            missing = render_fund_source_coverage(root, state, [])
            gold_count = counts["gold"]
            self.assertIn(
                f"<td>收盘</td><td>{gold_count}</td><td>0</td><td>0</td><td>0</td><td>{gold_count}</td>",
                missing,
            )
            another = {"channel": "境内场内", "code": "test-enrolled", "asset_class": "gold"}
            catalog.write_text(json.dumps({"edition_id": edition, "etfs": [*records, another]}), encoding="utf-8")
            extended = render_fund_source_coverage(root, state, [])
            self.assertIn(
                f"<td>收盘</td><td>{gold_count + 1}</td><td>0</td><td>0</td><td>0</td><td>{gold_count + 1}</td>",
                extended,
            )

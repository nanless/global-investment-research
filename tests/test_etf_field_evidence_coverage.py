from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.edition_research_page import _current_fund_evidence, render_fund_source_coverage
from scripts.gir_core.cas import read_cas_json


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = datetime.fromisoformat("2026-12-02T18:33:00+08:00")


def receipt(host, hour="18:00"):
    return {
        "url": f"https://{host}/source",
        "response_sha256": "a" * 64,
        "received_at": f"2026-12-02T{hour}:00+08:00",
    }


class ETFFieldCoverageTest(unittest.TestCase):
    def test_receipt_timing_and_valuation_day(self):
        record = {
            "quality": "双渠道收盘相符", "close": 1.0, "nav": 1.0, "fee": "0.00%",
            "day": "2026-12-02", "last_nav_date": "2026-12-02",
            "price_sources": [receipt("example.org"), receipt("example.com", "18:40")],
            "nav_sources": [receipt("example.com")],
        }
        self.assertEqual(_current_fund_evidence(record, CUTOFF), ("部分", "凭证齐", "部分"))
        record["last_nav_date"] = "2026-12-01"
        self.assertEqual(_current_fund_evidence(record, CUTOFF), ("部分", "只有旧值", "部分"))
        record["price_sources"][1] = receipt("example.com")
        self.assertEqual(_current_fund_evidence(record, CUTOFF)[0], "凭证齐")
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

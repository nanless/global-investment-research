"""Exercise reader boundaries without writing policy calendars or model inputs."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.equity_research_page import hkex_spread_evidence
from scripts.providers import hkex_spread_event as archive


ROOT = Path(__file__).resolve().parents[1]


class HKEXSpreadReaderTests(unittest.TestCase):
    def setUp(self):
        self.doc = archive.load(ROOT)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write_archive(self):
        path = self.root / archive.MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.doc), encoding="utf-8")

    def test_full_archive_keeps_two_clocks_and_two_mechanical_effects(self):
        html = hkex_spread_evidence(ROOT)
        self.assertEqual(html.count("<tr>"), 10)
        for term in (
            "现金证券最小报价单位</summary>", "股票期权每日市场报告显示</summary>",
            "2026-05-29</td><td>2026-05-30T00:00:00+08:00</td><td>延期",
            "撤下的目标 2026-06-08", "公告目标 2026-07-13",
            "2026-07-14</td><td>2026-07-15T00:00:00+08:00</td><td>事后确认",
            "公告目标 2026-08-03 · 测试日 2026-08-01",
            "2026-11-06</td><td>2026-11-07T00:00:00+08:00</td><td>事后确认",
            "确认的实施日 2026-08-03", "2026-12-03T01:13:46.990682+08:00",
            "适用的港元报价股票、房托、股本权证", "价格大于 0.50 港元且不超过 10.00 港元",
            "最小报价单位由 0.010 改为 0.005 港元",
            "该档调整排除交易所买卖产品（ETP）、债券、交易所买卖期权、结构性产品",
            "标的证券收市价的显示精度从 2 位小数改为 3 位小数",
            "股票期货和期权合约的报单及成交价规则沿用原口径", "仍需可比盘口和成交数据",
        ):
            self.assertIn(term, html)
        self.assertNotIn("hk-equity-band:phase2", html)

    def test_public_archive_at_implementation_target_cannot_show_later_cash_confirmation(self):
        cutoff = archive.cutoff_time("2026-08-03T10:00:00+08:00")
        self.doc["event_records"] = [row for row in self.doc["event_records"]
                                     if archive.public_bound(row["date_cst"]) <= cutoff]
        self.write_archive()
        html = hkex_spread_evidence(self.root)
        self.assertIn("公告目标 2026-08-03 · 测试日 2026-08-01", html)
        self.assertIn("显示精度从 2 位小数改为 3 位小数", html)
        self.assertNotIn("确认的实施日", html)
        self.assertNotIn("最小报价单位由 0.010 改为 0.005 港元", html)
        self.assertNotIn("HKEX 2026 Q3", html)

    def test_missing_archive_or_scope_does_not_invent_coverage(self):
        self.assertEqual(hkex_spread_evidence(self.root), "")
        cash = next(row for row in self.doc["event_records"] if row["source_id"] == "q3")
        del cash["facts"]["eligible_examples"]
        display = next(row for row in self.doc["event_records"]
                       if row["event_id"] == archive.DMR and row["status"] == "effective")
        del display["facts"]["new_decimals"]
        self.write_archive()
        html = hkex_spread_evidence(self.root)
        self.assertIn("确认的实施日 2026-08-03", html)
        self.assertNotIn("确证范围为", html)
        self.assertNotIn("显示精度从", html)

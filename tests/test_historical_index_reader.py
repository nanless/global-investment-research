from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.equity_research_page import historical_index_reviews


class HistoricalIndexReaderTests(unittest.TestCase):
    def test_coverage_and_clocks_from_retained_manifest(self):
        html = historical_index_reviews(Path(__file__).resolve().parents[1])
        self.assertEqual(html.count("<tr>"), 9)
        for term in ("2025-10-31", "2026-10-30", "2026-03-27 收盘实施，2026-03-30 生效</td><td>0</td><td>0",
                     "2026-02-24T00:00:00+05:30", "2024-12-13T20:00:00-05:00", "项目收齐时刻",
                     "完整成份、权重", "JPX 公告", "NSE Indices 公告", "Nasdaq 公告"):
            self.assertIn(term, html)
        self.assertNotIn("AXON", html)
        self.assertNotIn(".cache/", html)

    def test_archive_without_receipts_has_no_section(self):
        with TemporaryDirectory() as folder:
            self.assertEqual(historical_index_reviews(Path(folder)), "")

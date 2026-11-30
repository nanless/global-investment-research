import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

from scripts import research_archive
from scripts.equity_research_page import _events


class ArchiveReviewTests(unittest.TestCase):
    def test_research_pages_and_early_originals_have_reader_entries(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            section, count = research_archive.publish(root, dest)
            sources = sorted((root / "research").glob("*.html"))
            self.assertEqual(count, len(sources))
            for path in sources:
                with self.subTest(source=path.name):
                    self.assertIn('href="research/' + path.name + '"', section)
                    self.assertEqual((dest / "research" / path.name).read_bytes(), path.read_bytes())
            for rel in research_archive.LEGACY_SOURCE:
                self.assertIn(f"/blob/{research_archive.LEGACY_REVISION}/{rel}", unquote(section))

    def test_mixed_schedule_names_the_source_for_each_confirmed_event(self):
        row = {
            "event_id": "schedule:global_dec1_pmi_euro_cpi_nvda_20261201",
            "available_at": "2026-11-28T08:38:54+08:00", "status": "已排期",
            "source_kind": "原政策日历排期", "source_url": "https://www.ismworld.org/",
            "title": "原合并标题", "detail": "原合并描述", "markets": ["rates_bonds_core"],
        }
        rendered = _events(Path("."), [row])
        self.assertIn("原始消息", rendered)
        self.assertIn("分项复核", rendered)
        for agency in ("cftc.gov", "ec.europa.eu", "ismworld.org/", "intelligence.house.gov", "banking.senate.gov"):
            self.assertIn(agency, rendered)
        self.assertIn("债券与利率", rendered)
        self.assertNotIn("rates_bonds_core", rendered)
        self.assertNotIn('href="https://www.ismworld.org/"', rendered)

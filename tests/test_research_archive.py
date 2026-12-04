import json
import tempfile
import unittest
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote

from scripts import research_archive
from scripts.equity_research_page import _events
from scripts.reader_edition_language import clean_reader_html


class ArchiveReviewTests(unittest.TestCase):
    def test_afternoon_updates_require_a_matching_reviewed_body(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reviews = root / "research/report_reviews"
            reviews.mkdir(parents=True)
            note = reviews.parent / "2026-12-04-afternoon-gold.html"
            moment = "2026-12-04T15:00:58.372038+08:00"
            content = (f'<meta name="gir-market-update" content="gold {moment}">'
                       '<meta name="description" content="黄金核查"><p>现货金 3,643.85</p>')
            note.write_text(content, encoding="utf-8")
            now = datetime.fromisoformat(moment)
            with self.assertRaisesRegex(ValueError, "缺少独立复核"):
                research_archive.latest_market_updates(root, {}, now=now)
            (reviews / "2026-12-04.json").write_text(json.dumps({
                "research_cutoff": moment, "reviewed_pages": {note.name: sha256(content.encode()).hexdigest()},
            }))
            self.assertEqual(research_archive.latest_market_updates(root, {}, now=now)["gold"][1], note.name)
            renamed = reviews.parent / "2026-12-04-gold-afternoon-alias.html"
            renamed.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "正文与复核凭证不符"):
                research_archive.latest_market_updates(root, {}, now=now)
            renamed.unlink()
            note.write_text(content.replace("3,643.85", "3,943.85"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "正文与复核凭证不符"):
                research_archive.latest_market_updates(root, {}, now=now)

    def test_market_notes_use_actual_clock_and_omit_earlier_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            research = root / "research"
            research.mkdir()
            old = research / "2026-12-03-us-stock-1800-old.html"
            update = research / "2026-12-03-us-stock-1800-new.html"
            meta = '<meta name="gir-market-update" content="us-stock {}"><meta name="description" content="财报 &amp; 价格">'
            old.write_text(meta.format("2026-12-03T21:39:00+08:00"), encoding="utf-8")
            update.write_text(meta.format("2026-12-03T17:54:00+00:00"), encoding="utf-8")
            cutoff = {"us-stock": "2026-12-03T21:39:00+08:00"}
            now = datetime.fromisoformat("2026-12-04T02:00:00+08:00")
            updates = research_archive.latest_market_updates(root, cutoff, now=now)
            rendered = research_archive.render_market_updates(updates, base_prefix="../", market="us-stock")
            self.assertIn(f"../research/{update.name}", rendered)
            self.assertIn("12 月 04 日 01:54", rendered)
            self.assertIn("财报 &amp; 价格", rendered)
            self.assertNotIn(old.name, rendered)
            self.assertEqual(research_archive.latest_market_updates(root, {"us-stock": now.isoformat()}, now=now), {})
            update.write_text(meta.format("2026-12-04T02:01:00+08:00"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "晚于当前时钟"):
                research_archive.latest_market_updates(root, cutoff, now=now)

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
                    original = path.read_bytes()
                    public = (dest / "research" / path.name).read_bytes()
                    self.assertEqual(public, clean_reader_html(original.decode("utf-8")).encode("utf-8"))
                    self.assertEqual(path.read_bytes(), original)
            for rel in research_archive.LEGACY_SOURCE:
                self.assertIn(f"/blob/{research_archive.LEGACY_REVISION}/{rel}", unquote(section))

    def test_frozen_midday_snapshot_is_copied_without_reader_rewrites(self):
        root = Path(__file__).resolve().parents[1]
        source = root / research_archive.MIDDAY_SNAPSHOT
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            note = research_archive.publish_midday_snapshot(root, dest)
            self.assertIn("data-snapshot-sha256=", note)
            target = dest / research_archive.MIDDAY_SNAPSHOT
            files = {path.relative_to(source) for path in source.rglob("*") if path.is_file()}
            self.assertTrue(files)
            self.assertEqual(files, {path.relative_to(target) for path in target.rglob("*") if path.is_file()})
            for name in sorted(files):
                with self.subTest(snapshot_file=name):
                    self.assertEqual((target / name).read_bytes(), (source / name).read_bytes())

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

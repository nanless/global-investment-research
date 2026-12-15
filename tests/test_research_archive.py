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
    def test_latest_daily_embeds_the_reviewed_body_and_rebases_its_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reviews = root / "research/report_reviews"
            reviews.mkdir(parents=True)
            note = reviews.parent / "2026-12-04-afternoon-gold.html"
            moment = "2026-12-04T15:00:58.372038+08:00"
            content = (f'<meta name="gir-market-update" content="gold {moment}">'
                       '<meta name="description" content="黄金核查"><title>黄金研究</title>'
                       '<main class="factor-page market-report"><h1>黄金研究</h1><nav>'
                       '<a href="2026-12-04-afternoon-a-share.html#more">A 股</a>'
                       '<a href="../asset-news.html?asset_id=cmd_XAU&amp;market=gold#asset-news-index">资产</a>'
                       '<a href="#valuation">估值</a></nav>'
                       '<section id="valuation"><h2>估值与预测</h2><p>3,643.85<br />待核</p>'
                       '<a href="https://example.com/official">数据出处</a></section></main>')

            def save(body):
                note.write_text(body, encoding="utf-8")
                (reviews / "2026-12-04.json").write_text(json.dumps({
                    "research_cutoff": moment, "reviewed_pages": {note.name: sha256(body.encode()).hexdigest()},
                }))

            save(content)
            now = datetime.fromisoformat(moment)
            update = research_archive.latest_market_updates(root, {}, now=now)["gold"]
            title, html = research_archive.render_latest_daily_update(root, update)
            self.assertEqual(title, "黄金研究")
            for expected in (
                'class="factor-page market-report"', f'data-research-cutoff="{moment}"',
                'href="../research/2026-12-04-afternoon-a-share.html#more"',
                'href="../asset-news.html?asset_id=cmd_XAU&amp;market=gold#asset-news-index"',
                'href="#current-valuation"', 'id="current-valuation"', '估值与预测', '3,643.85<br>待核',
                'href="https://example.com/official"', f'href="../research/{note.name}"',
            ):
                with self.subTest(expected=expected):
                    self.assertIn(expected, html)
            self.assertNotIn("<main", html)
            _, root_html = research_archive.render_latest_daily_update(root, update, target_directory="")
            self.assertIn('href="research/2026-12-04-afternoon-a-share.html#more"', root_html)
            self.assertIn('href="asset-news.html?asset_id=cmd_XAU&amp;market=gold#asset-news-index"', root_html)
            self.assertIn(f'href="research/{note.name}"', root_html)
            url_before = 'href="https://example.com/official"'
            for disallowed in ('href="javascript:alert(1)"', 'href="../%2E%2E/out.html"', url_before + ' onclick="x()"'):
                with self.subTest(disallowed=disallowed):
                    save(content.replace(url_before, disallowed))
                    with self.assertRaises(ValueError):
                        research_archive.render_latest_daily_update(root, update)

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


class IndependentNoteTests(unittest.TestCase):
    def setUp(self):
        from scripts import publish_research_note as notes
        self.notes = notes
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        at = "2026-12-15T22:08:00+08:00"
        self.draft = {
            "title": "隔夜市场", "summary": "分列观察日期", "invalidation": "完整日收后重评",
            "cutoff": at,
            "highlights": [{"label": name, "value": "1", "basis": "上一日"} for name in ("甲", "乙", "丙")],
            "desks": {k: {"title": k, "as_of": at, "lead": "盘中 < 收盘", "sources": [
                {"name": "来源", "url": "https://example.org/source", "known_at": at}],
                "sections": [{"title": "证据", "paragraphs": ["[原表](https://example.org/source)"]}]}
                for k in notes.TOPICS},
        }
        self.review = {"draft_sha256": notes.digest(self.draft), "reviewed_at": at,
                       "blocking": [], "checks": ["核实收件与截点"]}

    def test_independent_note_is_bound_to_review_and_expires_on_next_formal_issue(self):
        key = self.notes.install(self.root, self.draft, self.review)
        self.assertIn(key, self.notes.check(self.root))
        self.assertIn(key, self.notes.front(self.root, "2026-12-15T10:00:00+08:00"))
        self.assertFalse(self.notes.front(self.root, "2026-12-16T07:30:00+08:00"))
        with self.assertRaises(ValueError):
            self.notes.install(self.root, self.draft, self.review)
        html = self.root / "research" / (key + ".html")
        self.assertIn("viewport-fit=cover", html.read_text())
        self.assertIn("盘中 &lt; 收盘", html.read_text())
        html.write_text("changed")
        with self.assertRaises(ValueError):
            self.notes.check(self.root)

    def test_late_source_wrong_hash_and_unresolved_findings_block_publication(self):
        for changes in ({"blocking":["有未核问题"]}, {"draft_sha256":"0"*64},
                        {"reviewed_at":"2026-12-15T14:07:59+00:00"}):
            with self.assertRaises(ValueError):
                self.notes.install(self.root, self.draft, self.review | changes)
        self.draft["desks"]["gold"]["sources"][0]["known_at"] = "2026-12-15T14:08:01Z"
        with self.assertRaisesRegex(ValueError, "晚于"):
            self.notes.install(self.root, self.draft, self.review)

    def test_unreviewed_links_and_incomplete_sections_are_rejected(self):
        row = self.draft["desks"]["gold"]
        row["sections"][0]["paragraphs"] = ["[另一个源](https://example.org/different)"]
        with self.assertRaisesRegex(ValueError, "正文链接"):
            self.notes.install(self.root, self.draft, self.review)
        del self.draft["desks"]["gold"]
        with self.assertRaisesRegex(ValueError, "分别核对"):
            self.notes.install(self.root, self.draft, self.review)

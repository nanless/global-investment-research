import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from scripts import pages_release as pages
from scripts import published_equity_accuracy as accuracy
from scripts import report_corrections


class HistoricalPublicationTests(unittest.TestCase):
    def test_baseline_and_distinct_markets(self):
        first = report_corrections.first_publications()
        item = first["manuscripts"]["a-share-2026-11-27-1130"]
        self.assertIn(item["commit"], report_corrections.original_publication_note("a-share-2026-11-27-1130"))
        text = accuracy.render_rolling_scorecard(accuracy.ROOT)
        self.assertNotIn(chr(96), text)
        self.assertNotIn("**", text)
        rows, study = accuracy.rolling_scorecard(accuracy.ROOT)
        late = [r for r in rows if r["locked"] == "2026-12-02 13:18" and r["market"] == "A股"]
        if late:
            self.assertEqual(late[0]["timing"], "事后公开，晚 5 分 23 秒")
            self.assertFalse(late[0]["eligible"])
        self.assertEqual(study["as_of"], accuracy.FRAME)
        card = "| 2026-12-02 12:00 | 美股 | 收盘高于前收 | 2026-12-03 06:00 | ⏳ 待验真 | 等收盘 |"
        tracks = {"hk_stock": {"rules": [{"source_quote": "收盘高于前收", "window_start": "2026-12-02T13:00:00+08:00"}]}}
        with patch.object(accuracy, "raw_git", return_value=card.encode()):
            matched = accuracy.issued_scorecard_rows(accuracy.ROOT, "a" * 40, "2026-12-02", tracks)
        self.assertNotIn("window_start", next(iter(matched.values())))

    def test_nested_snapshot_rejects_missing_extra_and_tampered_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commit, edition = "a" * 40, "2026-12-02_1800"
            for path in pages.RELEASE_FILES:
                target = root / path
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(b"<head></head>")
            folder = root / "research/snapshots/2026-12-01-midday"
            folder.mkdir(parents=True)
            entries = {"index.html": b"old page", "scorecard.html": b"old score", ".nojekyll": b""}
            for name, data in entries.items():
                (folder/name).write_bytes(data)
            raw = json.dumps({"files": {name: pages.hash_bytes(data) for name, data in entries.items()}}).encode()
            (folder / "snapshot.json").write_bytes(raw)
            (root / "archive.html").write_text(f'<a data-snapshot-sha256="{pages.hash_bytes(raw)}" href="research/snapshots/2026-12-01-midday/index.html">历史</a>')
            (folder / "unexpected.html").write_text("extra")
            with self.assertRaisesRegex(ValueError, "list differs"):
                pages.write_release(root, commit, edition)
            (folder / "unexpected.html").unlink()
            pages.write_release(root, commit, edition)
            expected = {key: pages.hash_bytes((root / key).read_bytes()) for key in pages.COPIED_ASSETS}
            def fetch(url, timeout):
                name = urlsplit(url).path.removeprefix("/project/") or "index.html"
                return (root / name).read_bytes()
            with patch.object(pages, "_fetch", side_effect=fetch):
                pages.verify_release(commit, edition, "example/project", expected, timeout=10)
                (folder / "scorecard.html").write_text("tampered")
                with self.assertRaisesRegex(ValueError, "scorecard.html"):
                    pages.verify_release(commit, edition, "example/project", expected, timeout=10)

"""Exercise the normal research entry and the optional immutable editorial attachment."""

from contextlib import nullcontext
from datetime import datetime
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import edition_research as runs, publish_site


EDITION = "2026-12-03_0730"
STAMP = datetime.fromisoformat("2026-12-03T07:31:00+08:00")


class EditionNewsCollectionTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.relative = runs.DIRECTORY / EDITION / runs.NEWS_CANDIDATES_FILE
        self.collection = {
            "started_at": "2026-12-02T23:30:00+00:00",
            "finished_at": "2026-12-02T23:30:05+00:00",
            "sources": [{"name": "fed_press", "state": "取得线索"},
                        {"name": "sec_rss", "state": "取数失败", "error_kind": "http", "http_status": 403}],
            "candidates": [{"feed": "fed_press", "headline": "Fixture", "time_precision": "day",
                            "publication_date": "2026-12-02"}],
        }
        patches = [
            patch.object(runs, "datetime", wraps=datetime),
            patch.object(runs, "step_lock", return_value=nullcontext()),
            patch.object(runs, "steps_for", return_value=[]),
            patch.object(runs, "waves_for", return_value=[]),
            patch.object(runs.subprocess, "run"),
            patch.object(publish_site, "REPO_ROOT", self.root),
            patch.object(publish_site, "_clean_env", return_value={}),
        ]
        clock, _, _, _, self.collector, _, _ = [p.start() for p in patches]
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        clock.now.return_value = STAMP
        self.collector.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(self.collection).encode(), b"",
        )

    def collect(self, *args):
        return publish_site.main(["--refresh-research", "collect", "--research-edition", EDITION, *args])

    def test_normal_collect_preserves_first_attachment_and_records_partial_source_failure(self):
        self.assertEqual(self.collect(), 0)
        path = self.root / self.relative
        first = path.read_bytes()
        record = json.loads(first)
        self.assertEqual(record["edition_id"], EDITION)
        self.assertEqual(record["collection"], self.collection)
        self.assertEqual(runs._verified_news_attachment(self.root, EDITION), self.relative)
        self.assertLessEqual(self.collector.call_args.kwargs["timeout"], runs.NEWS_CANDIDATES_TIMEOUT)
        self.assertEqual(self.collect(), 0)
        self.assertEqual(path.read_bytes(), first)
        self.collector.assert_called_once()
        self.assertFalse((self.root / "equity/state/policy_calendar.json").exists())

    def test_timeout_can_retry_and_skip_leaves_no_attachment(self):
        self.assertEqual(self.collect("--skip-news-candidates"), 0)
        self.collector.assert_not_called()
        success = self.collector.return_value
        self.collector.side_effect = [subprocess.TimeoutExpired("fixture", 1), success]
        self.assertEqual(self.collect(), 0)
        self.assertFalse((self.root / self.relative).exists())
        self.assertEqual(self.collect(), 0)
        self.assertTrue((self.root / self.relative).is_file())

    def test_all_failed_sources_keep_an_immutable_attempt_then_recover_in_same_slot(self):
        failed = {**self.collection, "candidates": [], "sources": [
            {"name": "fed_press", "state": "取数失败", "error_kind": "timeout"},
        ]}
        no_headlines = {**self.collection, "candidates": [], "sources": [
            {"name": "fed_press", "state": "没有符合时窗的线索"},
        ]}
        completed = lambda result: subprocess.CompletedProcess([], 0, json.dumps(result).encode(), b"")
        self.collector.side_effect = [completed(failed), completed(failed), completed(no_headlines)]
        self.assertEqual(self.collect(), 0)
        self.assertFalse((self.root / self.relative).exists())
        digest = runs._news_candidate_digest(failed)
        failed_path = self.relative.with_name(f"{runs.NEWS_CANDIDATES_FAILED_PREFIX}{digest}.json")
        self.assertEqual(runs._verified_news_attachment(self.root, EDITION, failed_path), failed_path)
        initial = (self.root / failed_path).read_bytes()
        self.assertEqual(self.collect(), 0)
        self.assertFalse((self.root / self.relative).exists())
        self.assertEqual(self.collect(), 0)
        self.assertEqual((self.root / failed_path).read_bytes(), initial)
        self.assertEqual(json.loads((self.root / self.relative).read_bytes())["collection"], no_headlines)
        self.assertEqual(self.collect(), 0)
        self.assertEqual(self.collector.call_count, 3)

    def test_sealed_during_capture_refuses_new_attachment(self):
        finished = self.collector.return_value

        def seal(*_, **__):
            path = (self.root / self.relative).with_name("evidence.json")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"existing immutable evidence\n")
            return finished

        self.collector.side_effect = seal
        self.assertEqual(self.collect(), 0)
        self.assertFalse((self.root / self.relative).exists())
        self.assertEqual(self.collect(), 0)
        self.collector.assert_called_once()

    def test_new_attachment_is_optional_but_invalid_bytes_or_times_are_rejected(self):
        self.assertIsNone(runs._verified_news_attachment(self.root, EDITION))
        self.assertIsNone(runs._verified_news_attachment(self.root, "2026-12-02_1800"))
        self.assertEqual(self.collect(), 0)
        path = self.root / self.relative
        record = json.loads(path.read_bytes())
        record["collection"]["candidates"].clear()
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "摘要"):
            runs._verified_news_attachment(self.root, EDITION)
        record["collection"]["finished_at"] = "2026-12-03T14:00:00+08:00"
        record["collection_sha256"] = runs._news_candidate_digest(record["collection"])
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "时间"):
            runs._verified_news_attachment(self.root, EDITION)

    def test_close_cannot_rebind_edited_or_deleted_news_attachment(self):
        attachment = self.relative.as_posix()
        failed = self.relative.with_name(f"{runs.NEWS_CANDIDATES_FAILED_PREFIX}{'d' * 64}.json").as_posix()
        original = {"edition_id": EDITION, "files": {attachment: "a" * 64, failed: "e" * 64, "market.json": "b" * 64}}
        seal = (self.root / self.relative).with_name("evidence.json")
        seal.parent.mkdir(parents=True)
        seal.write_bytes(json.dumps(original).encode())
        with patch.object(runs, "check_attempts"), patch.object(runs, "fingerprints") as fingerprints:
            for news_changes in ({attachment: "c" * 64, failed: "e" * 64}, {failed: "e" * 64}, {attachment: "a" * 64}):
                fingerprints.return_value = {"market.json": "d" * 64, **news_changes}
                with self.assertRaisesRegex(ValueError, "不能重绑"):
                    runs.bind(self.root, EDITION)
                self.assertEqual(json.loads(seal.read_bytes()), original)
            fingerprints.return_value = {"market.json": "d" * 64, attachment: "a" * 64, failed: "e" * 64}
            runs.bind(self.root, EDITION)
            self.assertEqual(json.loads(seal.read_bytes())["files"], fingerprints.return_value)

    def test_single_step_mode_gives_required_step_and_news_the_same_deadline(self):
        with patch.object(runs, "steps_for", return_value=["markets"]), \
             patch.object(runs, "read_record", return_value=None), \
             patch.object(runs, "execute", return_value=0) as execute, \
             patch.object(runs, "_capture_news_candidates") as capture:
            self.assertEqual(runs.run("collect", EDITION, self.root, batch=False, time_budget_s=1), 0)
        self.assertEqual(execute.call_args.kwargs["deadline"], capture.call_args.args[2])

"""Exercise the normal research entry and the optional immutable editorial attachment."""

from contextlib import nullcontext
from datetime import datetime, timedelta
from hashlib import sha256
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
        self.clock = clock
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
        timeout = self.collector.call_args.kwargs["timeout"]
        self.assertLessEqual(timeout, runs.NEWS_CANDIDATES_TIMEOUT)
        argv = self.collector.call_args.args[0]
        self.assertLessEqual(float(argv[argv.index("--wall-time") + 1]), timeout - 2)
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

    def test_edition_research_preserves_early_collection_and_records_a_late_rescan(self):
        cutoff = STAMP + timedelta(minutes=40)
        self.root.joinpath(runs.MARKET).parent.mkdir(parents=True)
        self.root.joinpath(runs.MARKET).write_text(json.dumps({
            "edition_id": EDITION, "as_of_cst": cutoff.isoformat(),
        }))
        with patch.object(runs.edition_run.review_evidence, "NEWS_REVIEW_FROM", EDITION):
            self.assertEqual(self.collect(), 0)
            first = (self.root / self.relative).read_bytes()
            self.clock.now.return_value = cutoff + timedelta(seconds=6)
            followed = {**self.collection, "started_at": cutoff.isoformat(),
                        "finished_at": self.clock.now.return_value.isoformat()}
            self.collector.return_value = subprocess.CompletedProcess([], 0, json.dumps(followed).encode(), b"")
            self.assertEqual(publish_site.main(["--refresh-research", "edition", "--research-edition", EDITION]), 0)
            followup = self.relative.with_name(runs.NEWS_CANDIDATES_FOLLOWUP_FILE)
            self.assertEqual(json.loads((self.root / followup).read_bytes())["collection"], followed)
            self.assertEqual((self.root / self.relative).read_bytes(), first)
            self.assertEqual(self.collector.call_count, 2)
            self.assertEqual(
                datetime.fromisoformat(self.collector.call_args.args[0][-1]),
                datetime.fromisoformat(self.collection["started_at"]) - runs.NEWS_CANDIDATES_REFRESH_AGE,
            )
            self.assertEqual(publish_site.main(["--refresh-research", "edition", "--research-edition", EDITION]), 0)
            self.assertEqual(self.collector.call_count, 2)

            attachments = {str(p): sha256((self.root / p).read_bytes()).hexdigest()
                           for p in (self.relative, followup)}
            seal = (self.root / self.relative).with_name("evidence.json")
            seal.write_text(json.dumps({"edition_id": EDITION, "files": attachments}))
            self.assertEqual(runs.read_sealed_news_collections(self.root, EDITION), [self.collection, followed])

    def test_edition_skips_recent_collection_and_respects_manual_skip(self):
        cutoff = STAMP + timedelta(minutes=5)
        self.root.joinpath(runs.MARKET).parent.mkdir(parents=True)
        self.root.joinpath(runs.MARKET).write_text(json.dumps({
            "edition_id": EDITION, "as_of_cst": cutoff.isoformat(),
        }))
        with patch.object(runs.edition_run.review_evidence, "NEWS_REVIEW_FROM", EDITION):
            self.assertEqual(self.collect(), 0)
            self.clock.now.return_value = cutoff
            args = ["--refresh-research", "edition", "--research-edition", EDITION]
            self.assertEqual(publish_site.main(args), 0)
            self.root.joinpath(runs.MARKET).write_text(json.dumps({
                "edition_id": EDITION, "as_of_cst": (cutoff + timedelta(minutes=35)).isoformat(),
            }))
            self.clock.now.return_value = cutoff + timedelta(minutes=35)
            self.assertEqual(publish_site.main([*args, "--skip-news-candidates"]), 0)
            self.assertEqual(self.collector.call_count, 1)

    def test_normal_collect_reaches_the_exchange_ticker_queries(self):
        state = self.root / runs.MARKET.parent
        state.mkdir(parents=True)
        (state / "deep_dossiers.json").write_text(json.dumps({"dossiers": {
            "a-share:600036": {"updated_at": "2026-12-03"},
            "a-share:000333": {"updated_at": "2026-12-03"},
            "a-share:300308": {"updated_at": "2026-12-02"},
            "a-share:002594": {"updated_at": "2026-11-24"},
        }}))
        (state / "etf_universe.json").write_text(json.dumps({"etfs": [
            {"code": "159509", "updated_at": "2026-12-03", "premium_status": "high_risk"},
            {"code": "159941", "updated_at": "2026-12-02", "premium_status": "watch"},
            {"code": "513100", "updated_at": "2026-12-03", "premium_status": "high_risk"},
            {"code": "159915", "updated_at": "2026-12-03", "premium_status": "normal"},
        ]}))
        with patch.object(runs.edition_run.review_evidence, "NEWS_REVIEW_FROM", EDITION):
            self.assertEqual(self.collect(), 0)
        argv = self.collector.call_args.args[0]
        targets = [argv[index + 1] for index, item in enumerate(argv) if item == "--focus"]
        self.assertEqual(targets, ["szse_stock:000333", "szse_stock:300308", "szse_fund:159509", "szse_fund:159941"])

    def test_new_focus_reuses_full_initial_window_even_if_the_first_scan_was_recent(self):
        cutoff = STAMP + timedelta(minutes=5)
        self.root.joinpath(runs.MARKET).parent.mkdir(parents=True)
        self.root.joinpath(runs.MARKET).write_text(json.dumps({
            "edition_id": EDITION, "as_of_cst": cutoff.isoformat(),
        }))
        planned_targets = []
        with patch.object(runs.edition_run.review_evidence, "NEWS_REVIEW_FROM", EDITION), \
             patch.object(runs, "_news_focus_targets", return_value=planned_targets):
            self.assertEqual(self.collect(), 0)
            first_since = self.collector.call_args.args[0][-1]
            planned_targets.append("szse_stock:000333")
            self.clock.now.return_value = cutoff + timedelta(seconds=5)
            result = {**self.collection, "started_at": cutoff.isoformat(),
                      "finished_at": self.clock.now.return_value.isoformat()}
            self.collector.return_value = subprocess.CompletedProcess([], 0, json.dumps(result).encode(), b"")
            self.assertEqual(publish_site.main(["--refresh-research", "edition", "--research-edition", EDITION]), 0)
            self.assertEqual(self.collector.call_count, 2)
            argv = self.collector.call_args.args[0]
            self.assertIn("szse_stock:000333", argv)
            self.assertEqual(argv[-1], first_since)

    def test_attempted_but_incomplete_focus_needs_a_full_window_rescan(self):
        cutoff = STAMP + timedelta(minutes=5)
        self.root.joinpath(runs.MARKET).parent.mkdir(parents=True)
        self.root.joinpath(runs.MARKET).write_text(json.dumps({
            "edition_id": EDITION, "as_of_cst": cutoff.isoformat(),
        }))
        target = "szse_stock:000333"
        with patch.object(runs.edition_run.review_evidence, "NEWS_REVIEW_FROM", EDITION), \
             patch.object(runs, "_news_focus_targets", return_value=[target]):
            for state, complete in (
                ("取数失败", True), ("未知状态", True), ("取得线索", False),
                ("取得线索", True), ("没有符合时窗的线索", True),
            ):
                with self.subTest(state=state, complete=complete):
                    initial = {**self.collection, "sources": [
                        *self.collection["sources"], {"name": target, "state": state, "window_complete": complete},
                    ]}
                    archive = self.root / self.relative
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    archive.write_text(json.dumps({
                        "edition_id": EDITION, "collection_sha256": runs._news_candidate_digest(initial),
                        "collection": initial,
                    }))
                    self.collector.reset_mock()
                    self.clock.now.return_value = cutoff + timedelta(seconds=5)
                    result = {**self.collection, "started_at": cutoff.isoformat(),
                              "finished_at": self.clock.now.return_value.isoformat()}
                    self.collector.return_value = subprocess.CompletedProcess([], 0, json.dumps(result).encode(), b"")
                    self.assertEqual(publish_site.main(["--refresh-research", "edition", "--research-edition", EDITION]), 0)
                    if state in {"取数失败", "未知状态"} or not complete:
                        self.collector.assert_called_once()
                        earliest, _ = runs.window(EDITION)
                        self.assertEqual(self.collector.call_args.args[0][-1], (earliest - timedelta(days=1)).isoformat())
                        (archive.parent / runs.NEWS_CANDIDATES_FOLLOWUP_FILE).unlink()
                    else:
                        self.collector.assert_not_called()

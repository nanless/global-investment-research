"""Regular schedule and research entry points must preserve the original evidence across retries."""
from contextlib import redirect_stdout, nullcontext
from datetime import datetime, timedelta
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import edition_inventory, edition_research as research, edition_run


EDITION = "2026-12-04_1800"
FIELD = "equity/state/valuation_bases.json"


class EditionSealRecoveryTests(unittest.TestCase):
    def test_schedule_and_inventory_share_the_exact_inclusive_window(self):
        micro = timedelta(microseconds=1)
        for slot in ("0730", "1130", "1800"):
            edition = EDITION[:11] + slot
            low, high = research.window(edition)
            for moment, valid in ((low-micro, False), (low, True), (high, True), (high+micro, False)):
                with self.subTest(edition=edition, moment=moment), patch.object(edition_run, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = moment
                    if valid:
                        self.assertEqual(edition_run.scheduled_edition(slot), edition)
                        edition_inventory.check_capture_window(edition, moment)
                    else:
                        with self.assertRaisesRegex(ValueError, "Outside"):
                            edition_run.scheduled_edition(slot)
                        with self.assertRaises(ValueError):
                            edition_inventory.check_capture_window(edition, moment)
                        with patch.object(edition_run, "_idle_publish_lock") as publication_lock:
                            with self.assertRaisesRegex(ValueError, "Outside"):
                                edition_run.begin(None, edition, f"antigravity-{slot}", scheduled_slot=slot)
                            publication_lock.assert_not_called()

    def test_publication_does_not_enter_when_review_outlasts_window(self):
        at = research.window(EDITION)[1]
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE runs (token TEXT PRIMARY KEY, phase TEXT, status TEXT, edition TEXT);
            CREATE TABLE attempts (token TEXT PRIMARY KEY, base_sha TEXT, source TEXT);
            CREATE TABLE publication_inputs (token TEXT PRIMARY KEY, preexisting TEXT, admitted TEXT);
            INSERT INTO publication_inputs VALUES ('t', '[]', NULL);
        """)
        db.execute("INSERT INTO runs VALUES ('t','equity','running',?)",(EDITION,))
        db.execute("INSERT INTO attempts VALUES ('t','sha','antigravity-1800')")
        db.commit()
        with (patch.object(edition_run, "datetime", wraps=datetime) as clock,
              patch.object(edition_run, "check_scheduled_runtime"),
              patch.object(edition_run, "_check_frozen_scheduled_runtime"),
              patch.object(edition_run, "_check_edition_document"),
              patch.object(edition_run, "_check_extended_equity_documents"),
              patch.object(edition_run, "_publication_changes", return_value=set()),
              patch.object(edition_run, "check_edition_reviews"),
              patch.object(edition_run, "state_read_lock", return_value=nullcontext())):
            clock.now.side_effect = [at, at+timedelta(microseconds=1)]
            with self.assertRaisesRegex(ValueError,"entering publication"), db:
                edition_run.advance(db,"t","publish")
        self.assertEqual(db.execute("SELECT phase FROM runs").fetchone()[0],"equity")

    def _enter_cm(self, cm):
        res = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return res

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / FIELD).parent.mkdir(parents=True)
        (self.root / FIELD).write_bytes(b"original evidence")
        self.clock = self._enter_cm(patch.object(research, "datetime", wraps=datetime))
        self.clock.now.return_value = datetime.fromisoformat("2026-12-04T21:55:00+08:00")
        self._enter_cm(patch.object(research, "check_attempts", return_value=True))
        self._enter_cm(patch.object(research, "fingerprints", side_effect=self.hashes))

    def hashes(self, root, edition):
        return {FIELD: sha256((root / FIELD).read_bytes()).hexdigest()}

    def close(self, *, batch=True):
        with (patch.object(research, "steps_for", return_value=[]),
              patch.object(research, "waves_for", return_value=[]), redirect_stdout(StringIO())):
            return research.run("close", EDITION, self.root, batch=batch, include_news_candidates=False)

    def test_sealed_close_retry_is_idempotent_or_rejects_changes_in_both_modes(self):
        self.assertEqual(self.close(), 0)
        seal = research._seal_path(self.root, EDITION)
        original = seal.read_bytes()
        self.clock.now.return_value += timedelta(days=1)
        for batch in (True, False):
            (self.root / FIELD).write_bytes(b"original evidence")
            self.assertEqual(self.close(batch=batch), 0)
            self.assertEqual(seal.read_bytes(), original)
            (self.root / FIELD).write_bytes(b"changed evidence")
            with self.assertRaisesRegex(ValueError, "不能重绑"):
                self.close(batch=batch)
            self.assertEqual(seal.read_bytes(), original)
        before = sha256(original).hexdigest()
        self.assertEqual(research.verify_archived(self.root, EDITION, before), before)
        with self.assertRaisesRegex(ValueError, "摘要"):
            research.verify_archived(self.root, EDITION, "0" * 64)
        with patch.object(research, "step_lock", return_value=nullcontext(-1)):
            with self.assertRaisesRegex(ValueError, "已封存"):
                research.execute(self.root, EDITION, "valuations", retry=True)

    def test_busy_worker_and_out_of_window_cannot_install_first_seal(self):
        with research.edition_work_lock(self.root, EDITION):
            self.assertEqual(self.close(), research.RESUMABLE)
            self.assertFalse(research._seal_path(self.root, EDITION).exists())
        self.clock.now.return_value = research.window(EDITION)[1]+timedelta(microseconds=1)
        with self.assertRaisesRegex(ValueError, "窗口"):
            self.close()
        self.assertFalse(research._seal_path(self.root, EDITION).exists())
        self.clock.now.return_value = research.window(EDITION)[1]
        self.assertEqual(self.close(), 0)

    def test_child_reason_and_exact_parent_are_bound_and_old_bytes_replay(self):
        research.bind(self.root, EDITION)
        path = research._seal_path(self.root, EDITION)
        original = path.read_bytes()
        parent_hash = sha256(original).hexdigest()
        child = EDITION + "_r2"
        state = self.root / research.MARKET
        reason = {"parent_edition":EDITION, "parent_sha256":"0"*64, "reason":"Corrected issuer earnings"}
        state.write_text(json.dumps({"research_correction":reason}))
        self.clock.now.return_value += timedelta(seconds=20)
        (self.root / FIELD).write_bytes(b"corrected evidence")
        with self.assertRaisesRegex(ValueError, "父封存摘要"):
            research.bind(self.root, child)
        reason["parent_sha256"] = parent_hash
        state.write_text(json.dumps({"research_correction":reason}))
        research.bind(self.root, child)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(research.verify_archived(self.root, EDITION), parent_hash)
        self.assertEqual(json.loads(research._seal_path(self.root, child).read_bytes())["correction"],reason)
        self.assertTrue(research.verify_archived(self.root, child))
        old_sha = json.loads(original)["files"][FIELD]
        research.frozen_inputs._model_object_path(self.root,old_sha).unlink()
        with self.assertRaisesRegex(ValueError, "缺少已封存研究原件"):
            research.verify_archived(self.root, child)

    def test_actual_prior_edition_replays_against_the_git_commit_without_live_state(self):
        commit = "a5e8df432b33e6420b53620f89e71558bbbb5ac5"
        if subprocess.run(["git", "cat-file", "-e", commit],cwd=research.ROOT,capture_output=True).returncode:
            self.skipTest("the retained historical release commit is absent in a shallow checkout")
        expected = "e0dcc93c52ff"
        self.assertTrue(research.verify_archived(research.ROOT,"2026-12-03_1800",legacy_commit=commit).startswith(expected))

    def test_real_original_pointers_link_and_require_the_exact_payload(self):
        original = research._seal_path(research.ROOT, "2026-12-03_1800")
        targets = [Path(s) for s in json.loads(original.read_bytes())["files"] if s.endswith("/latest.json")]
        # Mutable pointers in the live checkout may have advanced to a newer edition.
        dependencies = set(research._pointer_targets(research.ROOT, targets))
        self.assertGreater(len(dependencies),len(targets))
        rate_pointer = Path("equity/state/non_equity_rates/latest.json")
        pointer_data = json.loads((research.ROOT / rate_pointer).read_bytes())
        rate_manifest = rate_pointer.parent / "captures" / (pointer_data["sha256"] + ".json")
        data = json.loads((research.ROOT / rate_manifest).read_bytes())
        for path in (rate_pointer, rate_manifest):
            (self.root / path).parent.mkdir(parents=True,exist_ok=True)
            (self.root / path).write_bytes((research.ROOT / path).read_bytes())
        with self.assertRaises(FileNotFoundError):
            list(research._pointer_targets(self.root,[rate_pointer]))
        originals = {rate_pointer.parent / "raw" / (source["sha256"] + ".gz")
                     for source in data["sources"].values() if "issue" not in source}
        self.assertTrue(originals.issubset(dependencies))
        for original in originals:
            (self.root / original).parent.mkdir(parents=True,exist_ok=True)
            (self.root / original).write_bytes((research.ROOT / original).read_bytes())
        self.assertEqual(set(research._pointer_targets(self.root,[rate_pointer])), {rate_manifest,*originals})
        payload=b"payload"
        digest=sha256(payload).hexdigest()
        pointer=Path("equity/state/valuation_checks/latest.json")
        (self.root/pointer).parent.mkdir(parents=True)
        (self.root/pointer).write_text(json.dumps({"sha256":digest}))
        target=self.root/pointer.parent/(digest+".json")
        with self.assertRaises(FileNotFoundError):
            list(research._pointer_targets(self.root,[pointer]))
        target.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError,"原件不符"):
            list(research._pointer_targets(self.root,[pointer]))
        target.write_bytes(payload)
        self.assertEqual(list(research._pointer_targets(self.root,[pointer])),[target.relative_to(self.root)])

    def test_close_rejects_before_seal_public_when_required_edition_step_failed(self):
        market = self.root / research.MARKET
        market.parent.mkdir(parents=True, exist_ok=True)
        market.write_text(json.dumps({"edition_id": EDITION, "data_caveats": []}), encoding="utf-8")
        rec_dir = self.root / research.DIRECTORY / EDITION
        rec_dir.mkdir(parents=True, exist_ok=True)
        (rec_dir / "sector-challenger.json").write_text(
            json.dumps(
                {
                    "edition_id": EDITION,
                    "step": "sector-challenger",
                    "attempts": [
                        {
                            "started_at": "2026-12-04T21:00:00+08:00",
                            "finished_at": "2026-12-04T21:00:05+08:00",
                            "status": "failed",
                            "returncode": 1,
                            "command": ["equity_sector_challenger.py", "refresh"],
                            "output_sha256": "0" * 64,
                            "summary": "simulated failure",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with (
            patch.object(research, "steps_for", side_effect=lambda ed, phase=None: ["sector-challenger"] if phase == "edition" else []),
            patch.object(research, "execute") as exec_mock,
        ):
            with self.assertRaisesRegex(ValueError, "封存前必须先完成前置研究凭证.*sector-challenger"):
                research.run("close", EDITION, self.root, include_news_candidates=False)
            exec_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()

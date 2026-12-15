"""Regression tests for publication state, restricted data and historical archives."""

from contextlib import closing, redirect_stdout
from hashlib import sha256
from io import StringIO
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import edition_coordination as shared, edition_run as run, edition_public_claims as claims
from scripts import equity_annual_evidence as annual, gc_state_inputs as gc, offload_to_archive_branch as offload


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=Fixture",
                                    "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                                    *args], text=True, stderr=subprocess.PIPE).strip()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


class PublicationRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "a"
        self.edition = "2026-12-15_1800"
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base / "history")}))
        self.enterContext(patch.object(run, "ROOT", self.root))
        for root in (self.root, self.base / "b"):
            root.mkdir()
            git(root, "init", "-b", "main", "-q")
            git(root, "remote", "add", "origin", "https://github.com/example/fixture.git")
            put(root / ".github/workflows/deploy-pages.yml", b"fixture")
            for relative in run.GOLD_HISTORY_LEDGERS:
                put(root / relative, b"fixture\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "fixture")

    def test_preflight_and_independent_clone_lease(self):
        folder = shared.location("example/fixture")
        self.assertTrue(run.preflight(self.edition)["shared_coordination"])
        self.assertFalse(folder.exists())
        self.assertFalse((self.root / ".git/edition-runs.sqlite3").exists())
        with closing(run.open_runs()) as first:
            token = run.begin(first, self.edition)
            self.assertNotIn(token, (folder / "active.json").read_text())
            with patch.object(run, "ROOT", self.base / "b"), closing(run.open_runs()) as second:
                with self.assertRaisesRegex(ValueError, "another clone"):
                    run.begin(second, self.edition)
                self.assertEqual(run.status(second), [])
            run.fail(first, token, "closed")
        self.assertFalse((folder / "active.json").exists())
        put(self.root / "gold/daily/RSI_PLAYBOOK.md", b"private")
        with self.assertRaisesRegex(ValueError, "Preexisting"):
            run.preflight(self.edition)

    def test_old_run_adoption_and_desensitized_completion(self):
        folder = shared.location("example/fixture")
        with closing(run.open_runs()) as runs:
            with patch.object(run, "_coordination_folder", return_value=None):
                token = run.begin(runs, self.edition)
            with runs:
                run.advance(runs, token, "gold")
                self.assertTrue((folder / "active.json").exists())
                runs.execute("UPDATE runs SET phase='publish' WHERE token=?", (token,))
                runs.execute("INSERT INTO publications(token,sha,repository) VALUES(?,?,?)",
                             (token, "a"*40, "example/fixture"))
            result = run._VerifiedURL("https://example.invalid/private")
            result.manifest_digest = "c"*64
            with patch.object(run, "verify_pages", return_value=result), runs:
                run.complete(runs, token)
            receipt = (folder / (self.edition + ".json")).read_text()
            self.assertNotIn(token, receipt)
            self.assertNotIn("private", receipt)
            self.assertNotIn(str(self.root), receipt)
            self.assertEqual(json.loads(receipt)["pages_manifest_sha256"], "c"*64)
            self.assertFalse((folder / "active.json").exists())
            with patch.object(run, "ROOT", self.base / "b"), closing(run.open_runs()) as second:
                with self.assertRaisesRegex(ValueError, "already completed"):
                    run.begin(second, self.edition)

    def test_old_schema_import_readonly_and_idempotent(self):
        source = self.base / "old.sqlite3"
        with closing(sqlite3.connect(source)) as db, db:
            db.executescript("CREATE TABLE runs(token, edition, status, updated, outcome);"
                             "CREATE TABLE publications(token, sha, repository);")
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?)",
                       ("PRIVATE", self.edition, "complete", run.utc_now(), "a"*40 + " secret"))
            db.execute("INSERT INTO publications VALUES(?,?,?)", ("PRIVATE", "a"*40, "example/fixture"))
        before = source.read_bytes()
        folder = shared.location("example/fixture")
        self.assertEqual(run.import_receipts(source)["eligible"], 1)
        self.assertFalse(folder.exists())
        for _ in range(2):
            run.import_receipts(source, apply=True)
        receipt = (folder / (self.edition + ".json")).read_text()
        self.assertNotIn("PRIVATE", receipt)
        self.assertNotIn("secret", receipt)
        self.assertEqual(source.read_bytes(), before)

    def test_deployment_of_revision_cannot_timestamp_initial_manuscript(self):
        old, revised = self.edition, self.edition + "_r2"
        for ed in (old, revised):
            rel = f"gold/daily/{ed}.md"
            if ed == revised:
                put(self.root / rel, b"revision")
            put(self.root / claims.FOLDER / ed / "manuscripts.json",
                {"edition_id": ed, "sealed_at": "2026-12-15T10:00:00Z", "tracks": {"gold":
                    {"path": rel, "sha256": sha256(b"revision").hexdigest(), "rules": []}}})
        put(self.root / claims.edition_research.MARKET, {"edition_id": revised})
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "revision")
        receipt = {"commit": git(self.root, "rev-parse", "HEAD"), "public_at": "2026-12-15T11:00:00Z",
                   "proof": "https://example.invalid/proof"}
        with patch.object(claims, "deployments", return_value=[receipt]):
            self.assertEqual([r["edition_id"] for r in claims.reconcile(self.root, "2026-12-16_0730")], [revised])
            self.assertFalse((self.root / claims.FOLDER / old / "deployment.json").exists())
            self.assertEqual(claims.reconcile(self.root, "2026-12-16_0730"), [])

    def test_quoted_chinese_path_does_not_bypass_followup_content_gate(self):
        rel = "gold/daily/早报_黄金深度研报.md"
        git(self.root, "config", "core.quotePath", "true")
        with closing(run.open_runs()) as runs:
            token = run.begin(runs, self.edition)
            put(self.root / rel, b"draft")
            git(self.root, "add", ".")
            git(self.root, "commit", "-qm", "edition")
            original = git(self.root, "rev-parse", "HEAD")
            with runs:
                runs.execute("UPDATE runs SET phase='publish' WHERE token=?", (token,))
                runs.execute("INSERT INTO publications(token,sha,repository) VALUES(?,?,?)",
                             (token, original, "example/fixture"))
            put(self.root / rel, b"changed")
            git(self.root, "commit", "-qam", "hotfix")
            newer = git(self.root, "rev-parse", "HEAD")
            with patch.object(run, "_remote_main_head_sha", return_value=newer), patch.object(
                run, "_check_edition_document"), patch.object(run, "_check_extended_equity_documents"), patch.object(
                run, "check_edition_reviews"), patch.object(run, "verify_pages") as pages:
                with self.assertRaisesRegex(ValueError, "modified content paths"):
                    run.complete_superseded(runs, self.edition, token[:12], newer, "fixture")
                pages.assert_not_called()

    def test_late_reference_prevents_transactional_archive_deletion(self):
        raw = b'{"kind":"orphan"}'
        digest = sha256(raw).hexdigest()
        rel = f"equity/state/stock_accuracy_inputs/{digest}.json"
        put(self.root / rel, raw)
        staged = offload.stage_offload_to_archive_branch(
            self.root, (offload.OffloadCandidate(rel, len(raw), "unreachable_cas_orphan"),))
        put(self.root / "equity/state/live.json", {"sha256": digest})
        with patch.object(gc, "confirmed_archive_tip", return_value=staged["commit_oid"]):
            with self.assertRaisesRegex(ValueError, "Not currently eligible"):
                offload.prune_verified_files(self.root, manifest_path=staged["manifest_path"])
        self.assertEqual((self.root / rel).read_bytes(), raw)

    def test_empty_and_legacy_archive_manifest(self):
        with self.assertRaisesRegex(ValueError, "No archive manifests"):
            offload.verify_all_archive_manifests(self.root, branch="main")
        payload = b"retained"
        put(self.root / "file", payload)
        files = {p: (self.root / p).read_bytes() for p in git(self.root, "ls-files").splitlines()}
        files["file"] = payload
        put(self.root / "manifest.json", {"status": "retrospective_source_archive", "files": {
            name: {"bytes": len(raw), "sha256": sha256(raw).hexdigest()} for name, raw in files.items()}})
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "legacy archive")
        self.assertEqual(offload.verify_all_archive_manifests(self.root, branch="main")[0]["verified_files"], len(files))
        put(self.root / "undeclared", b"x")
        git(self.root, "add", "undeclared")
        git(self.root, "commit", "-qm", "unverified file")
        with self.assertRaisesRegex(ValueError, "outside its manifests"):
            offload.verify_all_archive_manifests(self.root, branch="main")

    def test_mixed_formats_keep_seals_and_historical_inputs(self):
        state = self.root / "equity/state"
        old = "2026-11-01_1800"
        protected = [state / "edition_research" / old / "evidence.json",
                     state / "market_observations_history/observation-20261101T000000Z.json",
                     state / "frozen_research/hk_model_versions/20261101T000000Z.json"]
        for path in protected:
            put(path, {"captured_at": "2026-11-01T00:00:00Z"})
        put(state / "frozen_research/captures/20261101T000000Z.json",
            {"captured_at": "2026-11-01T00:00:00Z", "groups": {}})
        credit = b'{"captured_at":"2026-11-01T00:00:00Z"}'
        put(state / "non_equity_credit" / (sha256(credit).hexdigest() + ".json"), credit)
        inputs = [b"# evidence", b"<html>", b'{"a":1}\n{"b":2}', b"\xff", gzip.compress(b'{"rows":[]}')]
        paths = []
        for raw in inputs:
            sig = sha256(raw).hexdigest()
            dest = state / "frozen_research/objects" / sig[:2] / (sig + ".json.gz")
            put(dest, gzip.compress(raw))
            paths.append(dest)
        put(state / "pointer.json", {"id": sha256(inputs[-1]).hexdigest()})
        self.assertEqual(gc.build_gc_plan(self.root).orphans, ())
        self.assertEqual(offload.audit_repository_bloat(self.root).offload_candidates, ())
        with self.assertRaisesRegex(ValueError, "Protected"):
            offload.audit_repository_bloat(self.root, explicit_paths=(str(protected[0].relative_to(self.root)),))
        paths[-1].write_bytes(gzip.compress(b"changed"))
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            gc.build_gc_plan(self.root)

    def test_outage_preserves_verified_snapshot(self):
        date = "2026-02-13"
        row = {"key": "us-stock:ABC"}
        row["status"] = annual.assess(row, date)[1]
        annual.save(self.root, {"version": 1, "quote_goal": date, "captured_at": "2026-02-14T10:00:00Z", "rows": [row]})
        latest = self.root / annual.DIR / "latest.json"
        original = latest.read_bytes()
        with patch.object(annual, "company_view", return_value={"us-stock:ABC": {}}), redirect_stdout(StringIO()) as f:
            def forbidden(url):
                raise HTTPError(url, 403, "denied", {}, None)
            self.assertEqual(annual.refresh(self.root, "2026-02-16", forbidden), 1)
        self.assertIn("HTTP 403", f.getvalue())
        self.assertIn(date, f.getvalue())
        self.assertEqual(latest.read_bytes(), original)

    def test_partial_issuer_failure_and_recovery(self):
        universe = ["us-stock:ABC", "us-stock:DEF"]
        def receipt(url):
            if "CIK0000000002" in url:
                raise TimeoutError()
            return b"{}"
        with patch.object(annual, "company_view", return_value=universe), patch.object(
            annual, "ticker_hints", return_value=({"ABC": 1, "DEF": 2}, {})), patch.object(
            annual, "listing_directory", return_value=({}, {})), patch.object(
            annual, "excerpts", return_value={"filings": []}), redirect_stdout(StringIO()):
            self.assertEqual(annual.refresh(self.root, "2026-02-16", receipt), 1)
            self.assertIn("fetch_error", annual.read_snapshot(self.root)["rows"][1])
            self.assertEqual(annual.refresh(self.root, "2026-02-16", lambda url: b"{}"), 0)
            self.assertTrue(all("fetch_error" not in r for r in annual.read_snapshot(self.root)["rows"]))

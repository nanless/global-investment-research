"""Phase P1 tests: safe archive-branch offload, duplicate/GC verification, and missing-snapshot degradation."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import (
    event_price_reaction,
    gc_state_inputs as gc,
    offload_to_archive_branch as offload,
    panoramic_archive,
    research_archive,
    verify_research_baseline,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
        stderr=subprocess.PIPE,
        env=env,
    ).strip()


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("# Fixture\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "initial main commit")


def _write_cas(folder: Path, payload: object, *, suffix: str = ".json") -> tuple[str, Path, bytes]:
    folder.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = sha256(raw).hexdigest()
    target = folder / f"{digest}{suffix}"
    target.write_bytes(raw)
    return digest, target, raw


class OffloadToArchiveBranchTests(unittest.TestCase):
    def test_dry_run_audit_counts_snapshots_old_captures_duplicates_and_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            # 1. Dated portal snapshot
            snap_dir = repo / "research/snapshots/2026-12-01-midday"
            snap_dir.mkdir(parents=True)
            (snap_dir / "index.html").write_bytes(b"<html>index</html>" * 50)
            (snap_dir / "scorecard.html").write_bytes(b"<html>scorecard</html>" * 50)
            (snap_dir / "snapshot.json").write_bytes(b'{"edition":"2026-12-01_1130","files":{}}')

            # 2. Old (>14d) vs recent (<=14d) frozen captures
            cap_dir = repo / "equity/state/frozen_research/captures"
            cap_dir.mkdir(parents=True)
            old_cap = cap_dir / "20261101T080000000000Z.json"
            old_cap.write_text(json.dumps({"captured_at": "2026-11-01T08:00:00+00:00"}), encoding="utf-8")
            recent_cap = cap_dir / "20261205T080000000000Z.json"
            recent_cap.write_text(json.dumps({"captured_at": "2026-12-05T08:00:00+00:00"}), encoding="utf-8")

            # 3. Exact byte-identical 3x duplicate bundle (referenced by a live root so not an orphan)
            dup_payload = json.dumps({"obs": "shared-payload", "n": list(range(200))}, sort_keys=True).encode("utf-8")
            dup_sha = sha256(dup_payload).hexdigest()
            p1 = repo / "equity/state/market_observations_history" / f"observation-20261202T010000Z-{dup_sha[:16]}.json"
            p2 = repo / "equity/state/frozen_research/objects" / dup_sha[:2] / f"{dup_sha}.txt"
            p3 = repo / "equity/state/forward_trials/inputs" / f"{dup_sha}.json"
            for p in (p1, p2, p3):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(dup_payload)
            (repo / "equity/state/live_pointer.json").write_text(json.dumps({"sha256": dup_sha}), encoding="utf-8")

            # 4. Unreachable CAS orphan
            _, orphan_path, _ = _write_cas(repo / "equity/state/stock_accuracy_inputs", {"unused": "x" * 2048})

            audit = offload.audit_repository_bloat(
                repo,
                age_days=14,
                reference_time=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(len(audit.snapshots), 3)
            self.assertEqual([c.rel_path for c in audit.old_frozen_captures], [old_cap.relative_to(repo).as_posix()])
            self.assertEqual([c.rel_path for c in audit.cas_orphans], [orphan_path.relative_to(repo).as_posix()])
            self.assertEqual(audit.exact_duplicate_groups, 1)
            self.assertEqual(audit.exact_duplicate_triple_plus_groups, 1)
            self.assertEqual(audit.exact_duplicate_extra_bytes, len(dup_payload) * 2)
            # Total offload candidates = 3 snapshots + 1 old capture + 1 CAS orphan = 5
            self.assertEqual(len(audit.offload_candidates), 5)
            self.assertEqual(
                audit.offloadable_bytes,
                audit.snapshots_bytes + audit.old_frozen_bytes + audit.cas_orphans_bytes,
            )
            # Dry-run CLI does not create archive/editions or delete anything
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = offload.main(["--root", str(repo), "--dry-run", "--reference-date", "2026-12-06", "--json"])
            self.assertEqual(rc, 0)
            cli_payload = json.loads(buf.getvalue())
            self.assertEqual(cli_payload["offload_plan"]["candidate_count"], 5)
            self.assertIsNone(offload._branch_head(repo, "archive/editions"))
            self.assertTrue(orphan_path.is_file())

    def test_synthetic_orphan_branch_offload_sha256_parity_and_safe_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            snap = repo / "research/snapshots/2026-12-01-midday"
            (snap / "assets/klines").mkdir(parents=True)
            f1 = snap / "index.html"
            f2 = snap / "assets/klines/core.json"
            f1.write_bytes(b"<!doctype html><title>midday</title>\n")
            f2.write_bytes(b'{"series":{"idx_SPX":{"bars":[["2026-12-01",1,1,1,1,0]]}}}\n')
            _git(repo, "add", "research/snapshots")
            _git(repo, "commit", "-qm", "add snapshot")

            head_before = _git(repo, "rev-parse", "HEAD")
            index_before = sha256((repo / ".git/index").read_bytes()).hexdigest()
            status_before = _git(repo, "status", "--porcelain")

            audit = offload.audit_repository_bloat(repo, include_old_frozen=False, include_cas_orphans=False)
            staged = offload.stage_offload_to_archive_branch(repo, audit.offload_candidates, branch="archive/editions")

            # Working tree, HEAD, and index are completely untouched
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), head_before)
            self.assertEqual(sha256((repo / ".git/index").read_bytes()).hexdigest(), index_before)
            self.assertEqual(_git(repo, "status", "--porcelain"), status_before)
            # Orphan branch has 1 root commit with zero parents
            self.assertEqual(_git(repo, "rev-list", "--count", "archive/editions"), "1")
            self.assertEqual(_git(repo, "rev-list", "--parents", "-n", "1", "archive/editions"), staged["commit_oid"])

            # SHA-256 parity verification passes (both archive and local)
            verified = offload.verify_archive_manifest(
                repo,
                branch="archive/editions",
                manifest_path=staged["manifest_path"],
                check_local_parity=True,
            )
            self.assertTrue(verified["verified"])
            self.assertEqual(verified["verified_files"], 2)

            # Second batch with modified content at same path preserves original & stores new under offloads/<batch>/
            original_f1 = f1.read_bytes()
            f1.write_bytes(b"<!doctype html><title>tampered-local</title>\n")
            with self.assertRaisesRegex(ValueError, "local_parity_mismatch"):
                offload.prune_verified_files(repo, branch="archive/editions", manifest_path=staged["manifest_path"])
            self.assertTrue(f1.is_file())
            self.assertTrue(f2.is_file())

            staged2 = offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate("research/snapshots/2026-12-01-midday/index.html", f1.stat().st_size, "explicit"),),
                branch="archive/editions",
                batch_id="batch-collision-test",
            )
            self.assertEqual(_git(repo, "rev-list", "--count", "archive/editions"), "2")
            # Original archived bytes at original path are still untouched!
            orig_archived = subprocess.check_output(
                ["git", "-C", str(repo), "cat-file", "blob", "archive/editions:research/snapshots/2026-12-01-midday/index.html"]
            )
            self.assertEqual(orig_archived, original_f1)
            # Colliding update was preserved safely under offloads/batch-collision-test/...
            collision_archived = subprocess.check_output(
                ["git", "-C", str(repo), "cat-file", "blob",
                 "archive/editions:offloads/batch-collision-test/research/snapshots/2026-12-01-midday/index.html"]
            )
            self.assertEqual(collision_archived, b"<!doctype html><title>tampered-local</title>\n")
            all_manifests = offload.verify_all_archive_manifests(repo, branch="archive/editions")
            self.assertEqual(len(all_manifests), 2)

            # Restore original bytes and verify prune succeeds safely
            f1.write_bytes(original_f1)
            pruned = offload.prune_verified_files(repo, branch="archive/editions", manifest_path=staged["manifest_path"])
            self.assertEqual(pruned["pruned_files"], 2)
            self.assertFalse(f1.exists())
            self.assertFalse(f2.exists())
            # Offloaded bytes are still intact in archive/editions
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(repo), "cat-file", "blob", "archive/editions:research/snapshots/2026-12-01-midday/assets/klines/core.json"]
                ),
                b'{"series":{"idx_SPX":{"bars":[["2026-12-01",1,1,1,1,0]]}}}\n',
            )

    def test_chinese_and_special_filenames_roundtrip_via_git_z_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            cn_rel_1 = 'research/snapshots/2026-12-01-midday/2026-12-01_早报 黄金 [深度].md'
            cn_rel_2 = 'research/snapshots/2026-12-01-midday/中文目录/说明 "引用".txt'
            p1 = repo / cn_rel_1
            p2 = repo / cn_rel_2
            p1.parent.mkdir(parents=True, exist_ok=True)
            p2.parent.mkdir(parents=True, exist_ok=True)
            b1 = "黄金深度研报正文\n".encode("utf-8")
            b2 = "包含中文、空格与引号的归档原件\n".encode("utf-8")
            p1.write_bytes(b1)
            p2.write_bytes(b2)

            # Also add an unreachable CAS orphan to exercise gc_state_inputs ls-tree -r -z with Chinese siblings
            _, orphan_path, _ = _write_cas(repo / "equity/state/stock_accuracy_inputs", {"title": "中文测试"})
            orphan_rel = orphan_path.relative_to(repo).as_posix()

            candidates = (
                offload.OffloadCandidate(cn_rel_1, len(b1), "research_snapshots"),
                offload.OffloadCandidate(cn_rel_2, len(b2), "research_snapshots"),
                offload.OffloadCandidate(orphan_rel, orphan_path.stat().st_size, "unreachable_cas_orphan"),
            )
            staged1 = offload.stage_offload_to_archive_branch(repo, candidates, branch="archive/editions")
            # Immediate back-to-back call within same second must get a distinct batch_id and cleanly read Chinese tree
            staged2 = offload.stage_offload_to_archive_branch(repo, candidates[:1], branch="archive/editions")
            self.assertNotEqual(staged1["batch_id"], staged2["batch_id"])

            entries = offload._read_tree_entries(repo, staged2["commit_oid"])
            self.assertIn(cn_rel_1, entries)
            self.assertIn(cn_rel_2, entries)
            self.assertIn(orphan_rel, entries)

            verified = offload.verify_archive_manifest(
                repo,
                branch="archive/editions",
                manifest_path=staged1["manifest_path"],
                check_local_parity=True,
                commit_oid=staged1["commit_oid"],
            )
            self.assertTrue(verified["verified"])
            self.assertEqual(verified["verified_files"], 3)

            # gc_state_inputs ls-tree -r -z must also verify orphan cleanly when archive tree has Chinese filenames
            plan = gc.build_gc_plan(repo, verify_archive_branch="archive/editions")
            self.assertEqual(len(plan.archive_unverified_orphans), 0)
            self.assertIn(orphan_rel, plan.archive_verified)

            pruned = offload.prune_verified_files(
                repo,
                branch="archive/editions",
                manifest_path=staged1["manifest_path"],
                commit_oid=staged1["commit_oid"],
            )
            self.assertEqual(pruned["pruned_files"], 3)
            self.assertFalse(p1.exists())
            self.assertFalse(p2.exists())
            self.assertFalse(orphan_path.exists())

    def test_symlink_rejected_before_resolve_across_audit_stage_verify_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            real_dir = repo / "research/real_dir"
            real_dir.mkdir(parents=True)
            real_file = real_dir / "target.txt"
            real_file.write_bytes(b"precious-in-repo-content\n")

            # 1. Direct symlink pointing INSIDE the repository (post-.resolve() would hide .is_symlink()!)
            direct_link = repo / "research/link_to_readme.txt"
            direct_link.symlink_to(repo / "README.md")

            # 2. Intermediate symlinked directory pointing INSIDE the repository
            dir_link = repo / "research/symlink_dir"
            dir_link.symlink_to(real_dir)

            with self.assertRaisesRegex(ValueError, "symlink"):
                offload.audit_repository_bloat(repo, explicit_paths=("research/link_to_readme.txt",))
            with self.assertRaisesRegex(ValueError, "symlink"):
                offload.audit_repository_bloat(repo, explicit_paths=("research/symlink_dir/target.txt",))

            with self.assertRaisesRegex(ValueError, "symlink"):
                offload.stage_offload_to_archive_branch(
                    repo,
                    (offload.OffloadCandidate("research/link_to_readme.txt", 10, "explicit"),),
                    branch="archive/editions",
                )
            with self.assertRaisesRegex(ValueError, "symlink"):
                offload.stage_offload_to_archive_branch(
                    repo,
                    (offload.OffloadCandidate("research/symlink_dir/target.txt", 10, "explicit"),),
                    branch="archive/editions",
                )

            # 3. Stage a real file, then swap it for a symlink to an identical in-repo copy:
            # verify(check_local_parity=True) and prune_verified_files MUST reject and NOT unlink the target!
            staged_file = repo / "research/swapped.txt"
            staged_file.write_bytes(b"precious-in-repo-content\n")
            staged = offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate("research/swapped.txt", staged_file.stat().st_size, "explicit"),),
                branch="archive/editions",
            )
            staged_file.unlink()
            staged_file.symlink_to(real_file)

            with self.assertRaisesRegex(ValueError, "local_invalid_or_symlink"):
                offload.verify_archive_manifest(
                    repo,
                    branch="archive/editions",
                    manifest_path=staged["manifest_path"],
                    check_local_parity=True,
                )
            with self.assertRaises(ValueError):
                offload.prune_verified_files(
                    repo,
                    branch="archive/editions",
                    manifest_path=staged["manifest_path"],
                )
            self.assertTrue(real_file.is_file())
            self.assertTrue(staged_file.is_symlink())

    def test_active_edition_and_latest_pointers_excluded_and_state_prune_locked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            # Active edition is deliberately old (>14d) so only active-edition protection keeps it out
            active_ed = "2026-10-01_1800"
            (repo / "equity/state").mkdir(parents=True, exist_ok=True)
            state_ref_file = repo / "equity/state/market_observations_history/20261001T000000Z-referenced.json"
            state_ref_file.parent.mkdir(parents=True, exist_ok=True)
            state_ref_file.write_text(json.dumps({"captured_at": "2026-10-01T00:00:00+00:00"}), encoding="utf-8")

            (repo / "equity/state/market_state.json").write_text(
                json.dumps(
                    {
                        "edition_id": active_ed,
                        "referenced_obs": "market_observations_history/20261001T000000Z-referenced.json",
                    }
                ),
                encoding="utf-8",
            )

            # Active edition files in edition_research and frozen_research/editions
            active_research = repo / f"equity/state/edition_research/{active_ed}/benchmarks.json"
            active_research.parent.mkdir(parents=True, exist_ok=True)
            active_research.write_text(json.dumps({"captured_at": "2026-10-01T10:00:00+00:00"}), encoding="utf-8")

            active_frozen_ed = repo / f"equity/state/frozen_research/editions/{active_ed}.json"
            active_frozen_ed.parent.mkdir(parents=True, exist_ok=True)
            active_frozen_ed.write_text(json.dumps({"captured_at": "2026-10-01T10:00:00+00:00"}), encoding="utf-8")

            # Old capture referenced by latest.json via content SHA-256
            cap_dir = repo / "equity/state/frozen_research/captures"
            cap_dir.mkdir(parents=True, exist_ok=True)
            latest_ref_cap = cap_dir / "20261002T080000000000Z.json"
            latest_ref_bytes = json.dumps({"captured_at": "2026-10-02T08:00:00+00:00", "live": True}).encode("utf-8")
            latest_ref_cap.write_bytes(latest_ref_bytes)
            (cap_dir / "latest.json").write_text(
                json.dumps({"sha256": sha256(latest_ref_bytes).hexdigest()}),
                encoding="utf-8",
            )

            # Truly stale, unreferenced old capture (SHOULD be selected)
            stale_cap = cap_dir / "20261003T080000000000Z.json"
            stale_cap.write_text(json.dumps({"captured_at": "2026-10-03T08:00:00+00:00"}), encoding="utf-8")

            audit = offload.audit_repository_bloat(
                repo,
                age_days=14,
                reference_time=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
            )
            old_paths = [c.rel_path for c in audit.old_frozen_captures]
            self.assertEqual(old_paths, [stale_cap.relative_to(repo).as_posix()])

            # Verify _git_env strips inherited GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE / GIT_COMMON_DIR
            with patch.dict(
                os.environ,
                {
                    "GIT_DIR": "/nonexistent/gitdir",
                    "GIT_WORK_TREE": "/nonexistent/worktree",
                    "GIT_INDEX_FILE": "/nonexistent/index",
                    "GIT_COMMON_DIR": "/nonexistent/common",
                },
            ):
                cleaned = offload._git_env()
                for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
                    self.assertNotIn(var, cleaned)

                staged = offload.stage_offload_to_archive_branch(
                    repo,
                    audit.old_frozen_captures,
                    branch="archive/editions",
                )

            # Verify pruning an equity/state/ path acquires state_write_lock
            lock_calls: list[Path] = []
            real_lock = offload.state_write_lock

            def _tracking_lock(lock_repo: Path):
                lock_calls.append(lock_repo)
                return real_lock(lock_repo)

            with patch.object(offload, "state_write_lock", side_effect=_tracking_lock):
                pruned = offload.prune_verified_files(
                    repo,
                    branch="archive/editions",
                    manifest_path=staged["manifest_path"],
                    commit_oid=staged["commit_oid"],
                )
            self.assertEqual(len(lock_calls), 1)
            self.assertEqual(pruned["pruned_files"], 1)
            self.assertFalse(stale_cap.exists())
            self.assertTrue(active_research.is_file())
            self.assertTrue(latest_ref_cap.is_file())
            self.assertTrue(state_ref_file.is_file())

    def test_tiered_edition_protection_versions_v2_v3_and_verifiable_archive_stub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            # 1. Verify *_versions_v2, *_versions_v3, and market_challenger_versions are recognized & protected
            version_files = [
                repo / "equity/state/frozen_research/hk_model_versions_v2/20261001T000000Z.json",
                repo / "equity/state/frozen_research/us_model_versions_v3/20261001T000000Z.json",
                repo / "equity/state/market_challenger_versions/20261001T000000Z.json",
            ]
            for vf in version_files:
                vf.parent.mkdir(parents=True, exist_ok=True)
                vf.write_text(json.dumps({"captured_at": "2026-10-01T00:00:00+00:00"}), encoding="utf-8")

            # 2. Tiered edition seals: pinned (2026-12-03_1800, older than top-2!) + recent 2 protected;
            #    older (2026-11-01_1800) and superseded (2026-12-10_1800) become offloadable!
            editions = [
                ("2026-11-01_1800", "2026-11-01T18:00:00+00:00"),
                ("2026-12-03_1800", "2026-12-03T18:00:00+00:00"),  # TEST_PINNED_EDITIONS
                ("2026-12-10_1800", "2026-12-10T18:00:00+00:00"),  # Superseded by _r2
                ("2026-12-10_1800_r2", "2026-12-10T19:00:00+00:00"),
                ("2026-12-15_1800", "2026-12-15T18:00:00+00:00"),
            ]
            for ed, ts in editions:
                ev = repo / f"equity/state/edition_research/{ed}/evidence.json"
                ev.parent.mkdir(parents=True, exist_ok=True)
                ev.write_text(json.dumps({"edition_id": ed, "captured_at": ts, "files": {}}), encoding="utf-8")

            # 3. Aged research/snapshots/2026-12-01-midday/ with non-empty snapshot.json is offloadable
            snap = repo / "research/snapshots/2026-12-01-midday"
            snap.mkdir(parents=True)
            idx_bytes = b"<html>midday-snapshot</html>\n"
            (snap / "index.html").write_bytes(idx_bytes)
            (snap / "snapshot.json").write_text(
                json.dumps({"edition": "2026-12-01_1130", "files": {"index.html": sha256(idx_bytes).hexdigest()}}),
                encoding="utf-8",
            )

            audit = offload.audit_repository_bloat(
                repo,
                age_days=14,
                reference_time=datetime(2027, 1, 10, 0, 0, tzinfo=timezone.utc),
                keep_recent_editions=2,
            )
            offload_paths = {c.rel_path for c in audit.offload_candidates}

            # *_versions_v2, *_versions_v3, market_challenger_versions remain protected
            for vf in version_files:
                self.assertNotIn(vf.relative_to(repo).as_posix(), offload_paths)
            # Pinned 2026-12-03_1800 and top-2 recent heads (2026-12-15_1800, 2026-12-10_1800_r2) protected
            self.assertNotIn("equity/state/edition_research/2026-12-03_1800/evidence.json", offload_paths)
            self.assertNotIn("equity/state/edition_research/2026-12-15_1800/evidence.json", offload_paths)
            self.assertNotIn("equity/state/edition_research/2026-12-10_1800_r2/evidence.json", offload_paths)
            # Aged & superseded editions + snapshot unlocked for offload!
            self.assertIn("equity/state/edition_research/2026-11-01_1800/evidence.json", offload_paths)
            self.assertIn("equity/state/edition_research/2026-12-10_1800/evidence.json", offload_paths)
            self.assertIn("research/snapshots/2026-12-01-midday/index.html", offload_paths)
            self.assertIn("research/snapshots/2026-12-01-midday/snapshot.json", offload_paths)

            # 4. Stage + prune with emit_stubs=True emits verifiable archive_stub.json files
            staged = offload.stage_offload_to_archive_branch(repo, audit.offload_candidates, branch="archive/editions")
            pruned = offload.prune_verified_files(
                repo,
                branch="archive/editions",
                manifest_path=staged["manifest_path"],
                commit_oid=staged["commit_oid"],
                emit_stubs=True,
                keep_recent_editions=2,
                age_days=14,
                reference_time=datetime(2027, 1, 10, 0, 0, tzinfo=timezone.utc),
            )
            self.assertIn("research/snapshots/2026-12-01-midday/archive_stub.json", pruned["emitted_stubs"])
            self.assertIn("equity/state/edition_research/2026-11-01_1800/archive_stub.json", pruned["emitted_stubs"])
            stubs_verified = offload.verify_all_archive_stubs(repo)
            self.assertEqual(len(stubs_verified), len(pruned["emitted_stubs"]))
            self.assertTrue(all(item["verified"] for item in stubs_verified))

            # archive_stub.json itself is protected and never re-selected for offload
            audit_after = offload.audit_repository_bloat(
                repo,
                age_days=14,
                reference_time=datetime(2027, 1, 10, 0, 0, tzinfo=timezone.utc),
                keep_recent_editions=2,
            )
            self.assertEqual(audit_after.offload_candidates, ())

            # Tampering with an archive_stub.json fails verification
            stub_file = repo / "research/snapshots/2026-12-01-midday/archive_stub.json"
            good_stub_text = stub_file.read_text(encoding="utf-8")
            bad_stub = json.loads(good_stub_text)
            bad_stub["files"]["index.html"]["sha256"] = "0" * 64
            stub_file.write_text(json.dumps(bad_stub), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                offload.verify_archive_stub(repo, stub_file)
            stub_file.write_text(good_stub_text, encoding="utf-8")

    def test_archive_stub_hardening_merge_and_bounded_gzip_scan(self) -> None:
        import gzip

        # 1. EDITION_ID_RE forbids _r0 and _r1
        self.assertIsNone(offload.EDITION_ID_RE.fullmatch("2026-12-01_1800_r0"))
        self.assertIsNone(offload.EDITION_ID_RE.fullmatch("2026-12-01_1800_r1"))
        self.assertIsNotNone(offload.EDITION_ID_RE.fullmatch("2026-12-01_1800_r2"))
        self.assertIsNotNone(offload.EDITION_ID_RE.fullmatch("2026-12-01_1800_r12"))

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)
            snap = repo / "research/snapshots/2026-12-01-midday"
            snap.mkdir(parents=True)

            # Batch 1: offload file_a.html and emit archive_stub.json
            fa = snap / "file_a.html"
            fa_bytes = b"<html>batch-one</html>\n"
            fa.write_bytes(fa_bytes)
            staged1 = offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate("research/snapshots/2026-12-01-midday/file_a.html", len(fa_bytes), "research_snapshots"),),
                branch="archive/editions",
            )
            offload.prune_verified_files(
                repo,
                branch="archive/editions",
                manifest_path=staged1["manifest_path"],
                commit_oid=staged1["commit_oid"],
                emit_stubs=True,
            )
            stub_file = snap / "archive_stub.json"
            self.assertTrue(stub_file.is_file())
            self.assertEqual(offload.verify_archive_stub(repo, stub_file)["verified_files"], 1)

            # Batch 2: offload file_b.html in the SAME directory -> MUST MERGE into existing archive_stub.json!
            fb = snap / "file_b.html"
            fb_bytes = b"<html>batch-two-merged</html>\n"
            fb.write_bytes(fb_bytes)
            staged2 = offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate("research/snapshots/2026-12-01-midday/file_b.html", len(fb_bytes), "research_snapshots"),),
                branch="archive/editions",
            )
            offload.prune_verified_files(
                repo,
                branch="archive/editions",
                manifest_path=staged2["manifest_path"],
                commit_oid=staged2["commit_oid"],
                emit_stubs=True,
            )
            merged_stub = json.loads(stub_file.read_text(encoding="utf-8"))
            self.assertEqual(sorted(merged_stub["files"]), ["file_a.html", "file_b.html"])
            self.assertEqual(merged_stub["file_count"], 2)
            self.assertEqual(merged_stub["total_bytes"], len(fa_bytes) + len(fb_bytes))
            verified = offload.verify_archive_stub(repo, stub_file)
            self.assertTrue(verified["verified"])
            self.assertEqual(verified["verified_files"], 2)
            self.assertEqual(verified["verified_bytes"], len(fa_bytes) + len(fb_bytes))

            # 2. verify_archive_stub rejects intra-repo symlink even when passed as absolute path
            link_stub = snap / "link_stub.json"
            link_stub.symlink_to(stub_file)
            with self.assertRaisesRegex(ValueError, "symlink"):
                offload.verify_archive_stub(repo, link_stub)
            link_stub.unlink()

            good_stub = json.loads(stub_file.read_text(encoding="utf-8"))

            # 3. Rejects commit_oid not reachable from refs/heads/{archive_branch} (e.g., main HEAD)
            bad_commit = json.loads(json.dumps(good_stub))
            bad_commit["commit_oid"] = _git(repo, "rev-parse", "HEAD")
            stub_file.write_text(json.dumps(bad_commit), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not reachable"):
                offload.verify_archive_stub(repo, stub_file)

            # 4. Rejects directory mismatch
            bad_dir = json.loads(json.dumps(good_stub))
            bad_dir["directory"] = "research/snapshots/other"
            stub_file.write_text(json.dumps(bad_dir), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "directory mismatch"):
                offload.verify_archive_stub(repo, stub_file)

            # 5. Rejects file_count / total_bytes mismatch and bool values
            for field, bad_val, pattern in (
                ("file_count", 99, "file_count mismatch"),
                ("total_bytes", 99999, "total_bytes mismatch"),
                ("file_count", True, "file_count or total_bytes invalid"),
                ("total_bytes", False, "file_count or total_bytes invalid"),
            ):
                with self.subTest(field=field, bad_val=bad_val):
                    tampered = json.loads(json.dumps(good_stub))
                    tampered[field] = bad_val
                    stub_file.write_text(json.dumps(tampered), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, pattern):
                        offload.verify_archive_stub(repo, stub_file)

            bad_bool_bytes = json.loads(json.dumps(good_stub))
            bad_bool_bytes["files"]["file_b.html"]["bytes"] = True
            stub_file.write_text(json.dumps(bad_bool_bytes), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "entry invalid"):
                offload.verify_archive_stub(repo, stub_file)

            # 6. Rejects entry whose manifest_path doesn't list that file (manifest cross-check)
            bad_manifest_ref = json.loads(json.dumps(good_stub))
            bad_manifest_ref["files"]["file_a.html"].pop("manifest_path", None)
            bad_manifest_ref["files"]["file_a.html"].pop("manifest_sha256", None)
            bad_manifest_ref["files"]["file_a.html"].pop("commit_oid", None)
            stub_file.write_text(json.dumps(bad_manifest_ref), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing from manifest"):
                offload.verify_archive_stub(repo, stub_file)

            stub_file.write_text(json.dumps(good_stub), encoding="utf-8")

            # 7. Bounded streaming gzip scan tolerates a >32 MiB gzip bomb cleanly
            bomb_path = repo / "research/bomb.json.gz"
            with gzip.open(bomb_path, "wb", compresslevel=9) as gz:
                for _ in range(34):
                    gz.write(b"\x00" * (1024 * 1024))
            scan = offload._scan_footprint_and_duplicates(repo)
            bomb_rel = "research/bomb.json.gz"
            self.assertIn(bomb_rel, scan["exact_sha_by_rel"])
            # Bomb exceeds 32 MiB cap, so logical_sha falls back to exact_sha without OOM
            self.assertEqual(scan["logical_sha_by_rel"][bomb_rel], scan["exact_sha_by_rel"][bomb_rel])


class GCStateInputsArchiveGateTests(unittest.TestCase):
    def test_duplicate_detection_and_verify_archive_branch_safety_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            # Create 3x byte-identical duplicate input bundle (referenced so retained)
            payload = json.dumps({"series": [1, 2, 3] * 100}, sort_keys=True).encode("utf-8")
            dup_sha = sha256(payload).hexdigest()
            for rel in (
                f"equity/state/market_observations_history/{dup_sha}.json",
                f"equity/state/frozen_research/objects/{dup_sha[:2]}/{dup_sha}.txt",
                f"equity/state/forward_trials/inputs/{dup_sha}.json",
            ):
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(payload)
            (repo / "equity/state/root_ref.json").write_text(json.dumps({"ref": dup_sha}), encoding="utf-8")

            # Create one unreachable CAS orphan
            orphan_sha, orphan_path, _ = _write_cas(repo / "equity/state/stock_accuracy_inputs", {"kind": "old-orphan"})

            # Create an unrelated initial commit on archive/editions (does NOT contain orphan)
            seed = repo / "research/note.txt"
            seed.parent.mkdir(parents=True, exist_ok=True)
            seed.write_text("seed\n", encoding="utf-8")
            offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate("research/note.txt", seed.stat().st_size, "explicit"),),
                branch="archive/editions",
            )

            plan = gc.build_gc_plan(repo, verify_archive_branch="archive/editions")
            self.assertEqual(len(plan.duplicates), 1)
            self.assertEqual(len(plan.duplicates[0].paths), 3)
            self.assertEqual(plan.total_duplicate_extra_bytes, len(payload) * 2)
            self.assertEqual(len(plan.orphans), 1)
            self.assertEqual(len(plan.archive_unverified_orphans), 1)

            # Applying with --verify-archive-branch MUST refuse while orphan is unarchived
            with self.assertRaisesRegex(ValueError, "Refusing to prune 1 unarchived"):
                gc.apply_gc_plan(repo, verify_archive_branch="archive/editions")
            self.assertTrue(orphan_path.is_file())
            with redirect_stderr(io.StringIO()):
                self.assertEqual(gc.main(["--root", str(repo), "--apply", "--verify-archive-branch", "archive/editions"]), 1)
            self.assertTrue(orphan_path.is_file())

            # Now offload the orphan to archive/editions, then verified GC pruning succeeds
            offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate(orphan_path.relative_to(repo).as_posix(), orphan_path.stat().st_size, "unreachable_cas_orphan"),),
                branch="archive/editions",
            )
            plan_after = gc.build_gc_plan(repo, verify_archive_branch="archive/editions")
            self.assertEqual(len(plan_after.archive_unverified_orphans), 0)
            self.assertIn(orphan_path.relative_to(repo).as_posix(), plan_after.archive_verified)

            applied = gc.apply_gc_plan(repo, verify_archive_branch="archive/editions")
            self.assertEqual(len(applied.orphans), 1)
            self.assertFalse(orphan_path.exists())
            self.assertEqual(orphan_sha, sha256(
                subprocess.check_output(
                    ["git", "-C", str(repo), "cat-file", "blob",
                     f"archive/editions:{orphan_path.relative_to(repo).as_posix()}"]
                )
            ).hexdigest())


class GracefulSnapshotDegradationTests(unittest.TestCase):
    def test_event_price_reaction_missing_snapshot_override_and_archive_fallback(self) -> None:
        quotes = json.loads(event_price_reaction.CASE.read_bytes())
        official = quotes["hkex_daily"]
        with tempfile.TemporaryDirectory() as tmp:
            empty_root = Path(tmp).resolve()
            # Graceful degradation when historical snapshot is absent
            degraded = event_price_reaction.historical_control(empty_root, official)
            self.assertEqual(degraded["status"], "snapshot_unavailable")
            self.assertEqual(set(degraded["missing_files"]), {"stocks_hk.json", "etfs_offshore.json"})

            # Strict mode still raises FileNotFoundError when requested
            with self.assertRaises(FileNotFoundError):
                event_price_reaction.historical_control(empty_root, official, allow_missing=False)

            # Explicit path & env override both restore exact control calculation
            real_klines = REPO_ROOT / event_price_reaction.SNAP
            if real_klines.is_dir():
                via_arg = event_price_reaction.historical_control(empty_root, official, snapshot_dir=real_klines)
                self.assertEqual((via_arg["train_sessions"], via_arg["held_sessions"]), (40, 20))
                with patch.dict(os.environ, {event_price_reaction.ENV_SNAPSHOT_KLINES_DIR: str(real_klines)}):
                    via_env = event_price_reaction.historical_control(empty_root, official)
                self.assertEqual(via_arg, via_env)

                # Archive-branch fallback recovers seamlessly after local snapshot deletion
                _init_repo(empty_root)
                rel_dir = empty_root / event_price_reaction.SNAP
                rel_dir.mkdir(parents=True)
                candidates = []
                for fname in ("stocks_hk.json", "etfs_offshore.json"):
                    shutil.copy2(real_klines / fname, rel_dir / fname)
                    rel = (event_price_reaction.SNAP / fname).as_posix()
                    candidates.append(offload.OffloadCandidate(rel, (rel_dir / fname).stat().st_size, "research_snapshots"))
                offload.stage_offload_to_archive_branch(empty_root, tuple(candidates), branch="archive/editions")
                shutil.rmtree(empty_root / "research")
                via_archive = event_price_reaction.historical_control(
                    empty_root, official, archive_branch="archive/editions"
                )
                self.assertEqual(via_archive, via_arg)

    def test_research_archive_missing_snapshot_stub_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            site = root / "_site"
            site.mkdir()
            _init_repo(root)

            # 1. Completely missing snapshot directory degrades cleanly
            status: dict[str, object] = {}
            self.assertEqual(research_archive.publish_midday_snapshot(root, site, status_out=status), "")
            self.assertEqual(status["status"], "snapshot_unavailable")

            # 2. Stub directory lacking snapshot.json also degrades cleanly (no FileNotFoundError!)
            stub = root / research_archive.MIDDAY_SNAPSHOT
            stub.mkdir(parents=True)
            (stub / "README.md").write_text("offloaded\n", encoding="utf-8")
            status2: dict[str, object] = {}
            self.assertEqual(research_archive.publish_midday_snapshot(root, site, status_out=status2), "")
            self.assertEqual(status2["status"], "snapshot_unavailable")

            # 3. Override directory via env var works cleanly
            custom_snap = root / "custom-snap"
            custom_snap.mkdir()
            idx_bytes = b"<html>idx</html>"
            sc_bytes = b"<html>sc</html>"
            (custom_snap / "index.html").write_bytes(idx_bytes)
            (custom_snap / "scorecard.html").write_bytes(sc_bytes)
            manifest = {
                "edition": "2026-12-01_1130",
                "files": {
                    "index.html": sha256(idx_bytes).hexdigest(),
                    "scorecard.html": sha256(sc_bytes).hexdigest(),
                },
            }
            (custom_snap / "snapshot.json").write_bytes(json.dumps(manifest).encode("utf-8"))
            with patch.dict(os.environ, {research_archive.ENV_MIDDAY_SNAPSHOT_DIR: str(custom_snap)}):
                status3: dict[str, object] = {}
                html = research_archive.publish_midday_snapshot(root, site, status_out=status3)
            self.assertIn("data-snapshot-sha256=", html)
            self.assertEqual(status3["status"], "available")

            # 4. publish() degrades cleanly even when LEGACY_SOURCE files are not on disk
            section, count = research_archive.publish(root, site)
            self.assertEqual(count, 0)
            self.assertIn("early-reports", section)

            # 5. Path traversal ("..") and site destination escape are strictly rejected
            for bad_override in ("../escape", "research/../../escape", "/tmp/foo/../bar"):
                with self.subTest(bad_override=bad_override):
                    with self.assertRaises(ValueError):
                        research_archive.resolve_midday_snapshot(root, bad_override)
                    with patch.dict(os.environ, {research_archive.ENV_MIDDAY_SNAPSHOT_DIR: bad_override}):
                        with self.assertRaises(ValueError):
                            research_archive.publish_midday_snapshot(root, site)

            # Symlinked destination inside site pointing outside site is also rejected
            outside = root / "outside-target"
            outside.mkdir()
            escaped_site = root / "_site_escape"
            (escaped_site / "research").mkdir(parents=True)
            (escaped_site / "research/snapshots").symlink_to(outside)
            with patch.dict(os.environ, {research_archive.ENV_MIDDAY_SNAPSHOT_DIR: str(custom_snap)}):
                with self.assertRaisesRegex(ValueError, "输出路径越界"):
                    research_archive.publish_midday_snapshot(root, escaped_site)

    def test_panoramic_archive_override_archive_recovery_and_graceful_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)

            # Env overrides for published shard path matching
            with patch.dict(
                os.environ,
                {
                    panoramic_archive.ENV_PUBLIC_SNAPSHOTS_DIR: "custom/snaps",
                    panoramic_archive.ENV_SOURCE_ARCHIVE_DIR: "custom/src-arch",
                },
            ):
                self.assertTrue(
                    panoramic_archive._published_shard_evidence(
                        Path("custom/snaps/2026-12-01-midday/assets/klines/core.json")
                    )
                )
                self.assertTrue(
                    panoramic_archive._published_shard_evidence(
                        Path("custom/src-arch/2026-12-01_1130/manifest.json")
                    )
                )
                # Still rejects path traversal
                with self.assertRaises(ValueError):
                    panoramic_archive._published_shard_evidence(
                        Path("custom/snaps/2026-12-01-midday/snapshot.json"),
                        snapshots_dir="../outside",
                    )

            # Status probe degrades cleanly on empty repo
            st_missing = panoramic_archive.published_snapshot_status(repo)
            self.assertEqual(st_missing["status"], "snapshot_unavailable")

            # Graceful missing degradation in frozen_view(allow_missing=True)
            versions = Path("equity/state/frozen_research/fixture_versions")
            with panoramic_archive.frozen_view(
                repo, "2026-12-05T12:00:00+08:00", versions, "测试", lambda v, at: None, allow_missing=True
            ) as (view, meta):
                self.assertIsNone(view)
                self.assertEqual(meta["status"], "snapshot_unavailable")

            # Archive-branch recovery of an offloaded sealed CAS object in frozen_view
            calendar = Path("gold/market_calendar.json")
            raw = b'{"sessions":["2026-12-02"]}\n'
            (repo / calendar).parent.mkdir(parents=True, exist_ok=True)
            (repo / calendar).write_bytes(raw)

            def gather(snapshot_root, at):
                closure = panoramic_archive.Closure(snapshot_root, at, "测试")
                closure.read(snapshot_root / calendar)
                return "2026-12-02_1800", "2026-12-02T18:33:00+08:00", closure.files

            receipt_path = panoramic_archive.capture(repo, versions, "测试", gather)
            receipt = json.loads(receipt_path.read_bytes())
            obj_sha = receipt["sources"][calendar.as_posix()]
            obj_dir = repo / "equity/state/frozen_research/objects" / obj_sha[:2]
            obj_files = list(obj_dir.glob(f"{obj_sha}.*"))
            self.assertEqual(len(obj_files), 1)
            obj_rel = obj_files[0].relative_to(repo).as_posix()

            # Stage the sealed object onto archive/editions, then delete local object
            offload.stage_offload_to_archive_branch(
                repo,
                (offload.OffloadCandidate(obj_rel, obj_files[0].stat().st_size, "explicit"),),
                branch="archive/editions",
            )
            obj_files[0].unlink()

            # Without archive_branch + allow_missing=True -> clean degradation
            with panoramic_archive.frozen_view(
                repo, receipt["captured_at"], versions, "测试", gather, allow_missing=True
            ) as (view, meta):
                self.assertIsNone(view)
                self.assertEqual(meta["status"], "snapshot_unavailable")
                self.assertIn("missing_sealed_object", meta["reason"])

            # With archive_branch="archive/editions" -> full SHA-256 verified replay succeeds!
            with panoramic_archive.frozen_view(
                repo, receipt["captured_at"], versions, "测试", gather, archive_branch="archive/editions"
            ) as (view, meta):
                self.assertIsNotNone(view)
                self.assertEqual((view / calendar).read_bytes(), raw)

    def test_verify_research_baseline_override_and_graceful_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp).resolve()
            # Missing baseline directory returns clean status instead of FileNotFoundError
            res_missing = verify_research_baseline.verify(empty, artifact=None)
            self.assertEqual(res_missing["status"], "baseline_unavailable")

            # Env override to missing path also degrades cleanly
            with patch.dict(os.environ, {verify_research_baseline.ENV_BASELINE_DIR: str(empty / "none")}):
                res_env = verify_research_baseline.verify(REPO_ROOT, artifact=None)
            self.assertEqual(res_env["status"], "baseline_unavailable")

            # Strict mode raises FileNotFoundError
            with self.assertRaises(FileNotFoundError):
                verify_research_baseline.verify(empty, artifact=None, allow_missing=False)

            # Repo with baseline.json but missing baseline commit degrades cleanly
            _init_repo(empty)
            fake_base = empty / "research/baselines/4be3076"
            fake_base.mkdir(parents=True)
            (fake_base / "baseline.json").write_text(json.dumps({"commit": "0" * 40}), encoding="utf-8")
            res_nocommit = verify_research_baseline.verify(empty, artifact=None)
            self.assertEqual(res_nocommit["status"], "git_baseline_unavailable")

            # Synthetic temporary git repo fixture verifies "degraded" even on shallow CI clones
            synth = empty / "synth_baseline_repo"
            synth.mkdir()
            _init_repo(synth)
            doc_bytes = b"synthetic-evidence-body\n"
            doc_sha = sha256(doc_bytes).hexdigest()
            (synth / "doc.txt").write_bytes(doc_bytes)
            (synth / "ev.json").write_text(json.dumps({"files": {"doc.txt": doc_sha}}), encoding="utf-8")
            (synth / "receipt.json").write_text(
                json.dumps({"public_at": "2026-12-01T03:31:00Z"}), encoding="utf-8"
            )
            (synth / "hk.json").write_text(
                json.dumps({"as_of_cst": "2026-12-01T11:30:00+08:00", "data_caveats": ["c1"]}),
                encoding="utf-8",
            )
            (synth / "rows.json").write_text(json.dumps({"rows": [{"id": 1}, {"id": 2}]}), encoding="utf-8")
            (synth / "events.json").write_text(
                json.dumps({"rows": [{"key": "k1", "documents": [{"at": "2026-12-01T12:00:00+08:00"}]}]}),
                encoding="utf-8",
            )
            hist_item_bytes = b"archived-original\n"
            (synth / "hist").mkdir()
            (synth / "hist/item.txt").write_bytes(hist_item_bytes)
            (synth / "hist_manifest.json").write_text(
                json.dumps({"files": {"item.txt": {"sha256": sha256(hist_item_bytes).hexdigest()}}}),
                encoding="utf-8",
            )
            _git(synth, "add", ".")
            _git(synth, "commit", "-qm", "synthetic baseline")
            synth_commit = _git(synth, "rev-parse", "HEAD")
            synth_tree_oid = _git(synth, "rev-parse", f"{synth_commit}:hist")

            synth_base = synth / "research/baselines/4be3076"
            synth_base.mkdir(parents=True)
            (synth_base / "first-publications.json").write_text(
                json.dumps({"manuscripts": {}, "scorecard_rows": {}}), encoding="utf-8"
            )
            (synth_base / "gold-outcomes.json").write_text(json.dumps({}), encoding="utf-8")
            (synth_base / "baseline.json").write_text(
                json.dumps(
                    {
                        "commit": synth_commit,
                        "research_evidence": {"path": "ev.json", "files": 1},
                        "source_hashes": {"doc.txt": doc_sha},
                        "cases": {
                            "late_publication": {
                                "receipt": "receipt.json",
                                "deadline": "2026-12-01T11:30:00+08:00",
                                "delay_seconds": 60.0,
                            },
                            "hk_report_pending": {
                                "source": "hk.json",
                                "cutoff": "2026-12-01T11:30:00+08:00",
                                "caveats": ["c1"],
                            },
                            "previous_nav": {"source": "rows.json", "row": {"id": 1}},
                            "disclosure_forbidden": {"source": "rows.json", "row": {"id": 2}},
                            "future_event": {
                                "source": "events.json",
                                "key": "k1",
                                "replay_cutoff": "2026-12-01T10:00:00+08:00",
                                "document": {"at": "2026-12-01T12:00:00+08:00"},
                            },
                        },
                        "historical_tree": f"{synth_commit}:hist",
                        "historical_tree_oid": synth_tree_oid,
                        "historical_file_count": 1,
                        "historical_manifest_path": "hist_manifest.json",
                    }
                ),
                encoding="utf-8",
            )
            res_synth = verify_research_baseline.verify(synth, artifact=None, allow_missing=True)
            self.assertEqual(res_synth["status"], "degraded")
            self.assertEqual(res_synth["historical_status"], "verified")
            self.assertEqual(res_synth["historical_files"], 1)
            self.assertEqual(res_synth["pages_status"], "artifact_unavailable")

        # On real repo without local Pages zip artifact:
        # Full clone verifies git + 167 historical files ("degraded"); shallow CI clone (fetch-depth: 2) returns git_baseline_unavailable
        has_baseline_commit = (
            subprocess.run(
                ["git", "-C", str(REPO_ROOT), "cat-file", "-e", "4be3076^{commit}"],
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )
        res_real = verify_research_baseline.verify(REPO_ROOT, artifact=None, allow_missing=True)
        if has_baseline_commit:
            self.assertEqual(res_real["status"], "degraded")
            self.assertEqual(res_real["historical_status"], "verified")
            self.assertEqual(res_real["historical_files"], 167)
            self.assertEqual(res_real["pages_status"], "artifact_unavailable")
        else:
            self.assertEqual(res_real["status"], "git_baseline_unavailable")


if __name__ == "__main__":
    unittest.main()

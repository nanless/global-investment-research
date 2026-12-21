"""Unit tests for scripts/gir_core shared kernel package."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import (
    edition_coordination,
    edition_inventory,
    edition_run,
    equity_research_page,
    freeze_research_inputs,
    panoramic_archive,
    patch_state_dbs,
)
from scripts.gir_core import (
    CHANNEL_IDS,
    CHANNEL_ROLE_TIERS,
    canonical_bytes,
    cas_path,
    channel_role_tier,
    compress_json_gz,
    edition_window,
    events as gir_events,
    parse_edition_id,
    parse_iso_aware,
    read_cas_json,
    safe_float,
    sha256_bytes,
    write_cas_json,
)
from scripts.gir_core.git_env import (
    STRIPPED_GIT_ENV_VARS,
    clean_git_env,
    github_repository_from_remote,
    pages_base_url,
    pages_base_url_for_repository,
)
from scripts.gir_core.ledger_checks import (
    check_ledger_order,
    nonblank_lines,
    preserves_order,
    preserves_partitioned_order,
)
from scripts.gir_core.time_cst import EDITION_ID_RE, FLEXIBLE_SLOT_EDITION_ID_RE

ROOT = Path(__file__).resolve().parents[1]


class GirCoreTests(unittest.TestCase):
    def test_canonical_json_and_safe_float(self) -> None:
        raw = canonical_bytes({"b": 1, "a": "中文"})
        self.assertEqual(raw, '{"a":"中文","b":1}\n'.encode("utf-8"))
        with self.assertRaises(ValueError):
            canonical_bytes({"x": float("nan")})
        self.assertEqual(safe_float("1,234.50"), 1234.5)
        self.assertIsNone(safe_float(True))
        self.assertIsNone(safe_float(float("inf")))

    def test_transparent_cas_json_gz_determinism_and_tamper_detection(self) -> None:
        payload = {"edition_id": "2026-12-01_0730", "rows": [{"k": i, "v": i * 1.25} for i in range(50)]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            digest, gz_target, gz_bytes = write_cas_json(folder, payload, compress=True)
            # Determinism: compressing twice yields identical gzip bytes (mtime=0)
            self.assertEqual(gz_bytes, compress_json_gz(canonical_bytes(payload)))
            self.assertEqual(digest, sha256_bytes(canonical_bytes(payload)))
            self.assertLess(len(gz_bytes), len(canonical_bytes(payload)))

            gz_target.write_bytes(gz_bytes)
            self.assertEqual(cas_path(folder, digest), gz_target)
            self.assertEqual(read_cas_json(folder, digest), payload)

            # Tamper detection on compressed file
            tampered = compress_json_gz(canonical_bytes({**payload, "tampered": True}))
            gz_target.write_bytes(tampered)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                read_cas_json(folder, digest)

            # Backward compatibility with plain .json files
            gz_target.unlink()
            digest_raw, raw_target, raw_bytes = write_cas_json(folder, payload, compress=False)
            self.assertEqual(digest_raw, digest)
            raw_target.write_bytes(raw_bytes)
            self.assertEqual(read_cas_json(folder, digest), payload)

    def test_time_cst_and_taxonomy_invariants(self) -> None:
        day, slot, rev = parse_edition_id("2026-12-01_1800_r2")
        self.assertEqual((day.isoformat(), slot, rev), ("2026-12-01", 1800, 2))
        lo, hi = edition_window("2026-12-01_0730")
        self.assertEqual((hi - lo).total_seconds(), 6 * 3600 + 300)
        with self.assertRaises(ValueError):
            parse_iso_aware("2026-12-01T07:30:00")

        # 12 MECE channels strictly partitioned across the 4 role tiers
        self.assertEqual(len(CHANNEL_IDS), 12)
        self.assertEqual(set(CHANNEL_ROLE_TIERS), set(CHANNEL_IDS))
        self.assertEqual(channel_role_tier("qdii_mrf"), "global_cross_border")
        with self.assertRaises(KeyError):
            channel_role_tier("unknown_channel")

    def test_edition_id_regex_rejects_r0_and_r1_across_all_unified_modules(self) -> None:
        valid = ("2026-12-01_0730", "2026-12-01_1130_r2", "2026-12-01_1800_r10", "2026-12-17_0730_r99")
        invalid = ("2026-12-01_0730_r0", "2026-12-01_0730_r1", "2026-12-01_1800_r02", "2026-12-01_0900")
        for ed in valid:
            self.assertIsNotNone(EDITION_ID_RE.fullmatch(ed), ed)
            self.assertIsNotNone(edition_run.EDITION_RE.fullmatch(ed), ed)
            self.assertIsNotNone(patch_state_dbs.EDITION_RE.fullmatch(ed), ed)
            self.assertIsNotNone(FLEXIBLE_SLOT_EDITION_ID_RE.fullmatch(ed), ed)
            day, slot, rev = parse_edition_id(ed)
            self.assertEqual(day.isoformat(), ed[:10])
            self.assertIn(slot, (730, 1130, 1800))
            self.assertGreaterEqual(rev, 1)
            self.assertTrue(freeze_research_inputs.manifest_path(ed).as_posix().endswith(f"{ed}.json"))
        for bad in invalid:
            self.assertIsNone(EDITION_ID_RE.fullmatch(bad), bad)
            self.assertIsNone(edition_run.EDITION_RE.fullmatch(bad), bad)
            self.assertIsNone(patch_state_dbs.EDITION_RE.fullmatch(bad), bad)
            with self.assertRaises(ValueError, msg=bad):
                parse_edition_id(bad)
            with self.assertRaises(ValueError, msg=bad):
                freeze_research_inputs.manifest_path(bad)
        # Flexible-slot regex still rejects _r0 and _r1 while permitting legacy 1630 gold slot.
        self.assertIsNotNone(FLEXIBLE_SLOT_EDITION_ID_RE.fullmatch("2026-11-24_1630"))
        self.assertIsNone(FLEXIBLE_SLOT_EDITION_ID_RE.fullmatch("2026-11-24_1630_r0"))
        self.assertIsNone(FLEXIBLE_SLOT_EDITION_ID_RE.fullmatch("2026-11-24_1630_r1"))

        # Verify gold and equity linters share the strict _r0/_r1 rejection.
        import importlib
        with patch.object(sys, "path", [str(ROOT / "gold"), *sys.path]):
            gold_lint = importlib.import_module("gold.lint_readability")
        with patch.object(sys, "path", [str(ROOT / "equity"), *sys.path]):
            eq_lint = importlib.import_module("equity.lint_equity")
        self.assertIsNone(gold_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r0"))
        self.assertIsNone(gold_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r1"))
        self.assertIsNotNone(gold_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r2"))
        self.assertIsNotNone(gold_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r10"))
        self.assertIsNone(eq_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r0"))
        self.assertIsNone(eq_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r1"))
        self.assertIsNotNone(eq_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r2"))
        self.assertIsNotNone(eq_lint.EDITION_ID_RE.fullmatch("2026-12-01_0730_r10"))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "coord"
            common = Path(tmp) / "git"
            common.mkdir()
            for bad in ("2026-12-01_0730_r0", "2026-12-01_0730_r1", "../escape", "bad/id"):
                with self.assertRaises(ValueError, msg=bad):
                    edition_coordination.check(folder, common, bad)
                with self.assertRaises(ValueError, msg=bad):
                    edition_coordination.finish(folder, common, bad)
                with self.assertRaises(ValueError, msg=bad):
                    edition_coordination.check_receipt(folder, {"edition": bad})
                with self.assertRaises(ValueError, msg=bad):
                    edition_coordination.store_receipt(folder, {"edition": bad})
            with self.assertRaises(ValueError):
                edition_coordination.finish(
                    folder,
                    common,
                    "2026-12-01_0730",
                    receipt={"edition": "2026-12-01_1800"},
                )

        # Verify events, edition_inventory, and panoramic_archive reject _r0 and _r1.
        for bad in ("2026-12-01_0730_r0", "2026-12-01_0730_r1"):
            self.assertIsNone(gir_events._EDITION_ID_RE.fullmatch(bad), bad)
            self.assertIsNone(gir_events._edition_slot_start({"edition_id": bad}), bad)
            with self.assertRaises(ValueError, msg=bad):
                edition_inventory.edition_name(bad)
            self.assertFalse(
                panoramic_archive._published_shard_evidence(
                    Path(f"research/source-archive/{bad}/manifest.json")
                ),
                bad,
            )
        self.assertIsNotNone(gir_events._edition_slot_start({"edition_id": "2026-12-01_0730_r2"}))
        self.assertEqual(edition_inventory.edition_name("2026-12-01_0730_r2"), "2026-12-01_0730_r2")
        self.assertTrue(
            panoramic_archive._published_shard_evidence(
                Path("research/source-archive/2026-12-01_0730_r2/manifest.json")
            )
        )

    def test_git_env_and_pages_base_url(self) -> None:
        dirty = {
            "PATH": "/usr/bin",
            "GIT_DIR": "/tmp/fake-git",
            "GIT_WORK_TREE": "/tmp/fake-wt",
            "GIT_INDEX_FILE": "/tmp/fake-index",
            "GIT_COMMON_DIR": "/tmp/fake-common",
            "GITHUB_TOKEN": "secret-gh",
            "GH_TOKEN": "secret-cli",
            "GH_REPO": "other/repo",
        }
        cleaned = clean_git_env(dirty)
        for key in STRIPPED_GIT_ENV_VARS:
            if key == "GIT_TERMINAL_PROMPT":
                self.assertEqual(cleaned[key], "0")
            else:
                self.assertNotIn(key, cleaned)
        self.assertEqual(cleaned["PATH"], "/usr/bin")
        cleaned_gh = clean_git_env(dirty, strip_github_auth=True)
        for key in ("GITHUB_TOKEN", "GH_TOKEN", "GH_REPO"):
            self.assertNotIn(key, cleaned_gh)
        self.assertEqual(cleaned_gh["GH_PROMPT_DISABLED"], "1")

        self.assertEqual(
            github_repository_from_remote("https://github.com/Acme/Research-Portal.git"),
            "Acme/Research-Portal",
        )
        self.assertEqual(
            github_repository_from_remote("https://github.com:443/Acme/Research-Portal.git"),
            "Acme/Research-Portal",
        )
        self.assertEqual(
            github_repository_from_remote("ssh://git@github.com:22/Acme/Research-Portal.git"),
            "Acme/Research-Portal",
        )
        self.assertEqual(
            github_repository_from_remote("git@github.com:Acme/acme.github.io.git"),
            "Acme/acme.github.io",
        )
        for bad_remote in (
            "git@github.enterprise.corp:Acme/repo.git",
            "ssh://git@github.enterprise.corp:22/Acme/repo.git",
            "https://github.enterprise.corp/Acme/repo.git",
            "git@my-github.com:Acme/repo.git",
            "https://github.com:8443/Acme/repo.git",
            "ssh://git@github.com:2222/Acme/repo.git",
        ):
            with self.assertRaises(ValueError, msg=bad_remote):
                github_repository_from_remote(bad_remote)

        self.assertEqual(
            pages_base_url_for_repository("Acme/Research-Portal"),
            "https://acme.github.io/Research-Portal",
        )
        self.assertEqual(
            pages_base_url_for_repository("Acme/acme.github.io"),
            "https://acme.github.io",
        )
        with patch.dict(os.environ, {"GIR_PAGES_BASE_URL": "https://custom.example.com/portal/"}):
            self.assertEqual(pages_base_url(), "https://custom.example.com/portal")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.check_call(["git", "init", "-q"], cwd=repo, env=clean_git_env())
            subprocess.check_call(
                ["git", "remote", "add", "origin", "git@github.com:ExampleOrg/my-portal.git"],
                cwd=repo,
                env=clean_git_env(),
            )
            with patch.dict(os.environ, {"GIR_PAGES_BASE_URL": ""}):
                self.assertEqual(pages_base_url(repo), "https://exampleorg.github.io/my-portal")
            # Non-git subdirectory inside an ancestor git repo must NOT walk up to ancestor origin.
            nested = repo / "isolated_tmp"
            nested.mkdir()
            with patch.dict(os.environ, {"GIR_PAGES_BASE_URL": ""}):
                self.assertEqual(
                    pages_base_url(nested, default="https://fallback.example.io/app/"),
                    "https://fallback.example.io/app",
                )
            # Invalid GIR_PAGES_BASE_URL overrides must fall back safely.
            for bad_override in (
                "http://insecure.example.com/portal",
                "https://",
                "https:///no-host",
                "javascript:alert(1)",
                "https://user@example.com/portal",
                "https://bad host/portal",
                "https://example.com/portal?q=1",
            ):
                with patch.dict(os.environ, {"GIR_PAGES_BASE_URL": bad_override}):
                    self.assertEqual(
                        pages_base_url(nested, default="https://fallback.example.io/app/"),
                        "https://fallback.example.io/app",
                        bad_override,
                    )
        with tempfile.TemporaryDirectory() as tmp_nogit:
            with patch.dict(os.environ, {"GIR_PAGES_BASE_URL": ""}):
                self.assertEqual(
                    pages_base_url(tmp_nogit, default="https://fallback.example.io/app/"),
                    "https://fallback.example.io/app",
                )

    def test_ledger_checks_preserves_order_and_partitioned_order(self) -> None:
        self.assertTrue(preserves_order(["a", "b", "c"], ["x", "a", "y", "b", "c"]))
        self.assertFalse(preserves_order(["a", "b", "c"], ["a", "c", "b"]))
        self.assertTrue(preserves_partitioned_order(["a", "b", "c", "d"], ["a", "c"], ["b", "d"]))
        self.assertFalse(preserves_partitioned_order(["a", "b", "c"], ["c", "a"], ["b"]))
        self.assertEqual(nonblank_lines(b"a\r\n\r\n b \r"), [b"a", b" b "])
        self.assertEqual(check_ledger_order(["a", "b"], ["z", "a", "b"]), [])
        self.assertEqual(
            check_ledger_order(["a", "b", "c"], ["a"], archived_chrono=["b", "c"]),
            [],
        )
        # Iterator inputs must be materialized so retries across archive combinations do not exhaust old_keys.
        self.assertEqual(
            check_ledger_order(iter(["a", "b", "c"]), iter(["a"]), archived_chrono=iter(["b", "c"])),
            [],
        )
        self.assertTrue(
            check_ledger_order(iter(["a", "b", "c"]), iter(["c", "a"]), archived_chrono=iter(["b"]))
        )
        # archived_rev alone (with archived_chrono=None) must still be honored.
        self.assertEqual(
            check_ledger_order(["a", "b", "c"], ["a"], archived_rev=["b", "c"]),
            [],
        )
        self.assertTrue(check_ledger_order(["a", "b"], ["b", "a"], label="test-ledger"))

    def test_load_sector_driver_catalog_preserves_legacy_catalog_fallback_pre_cutover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "equity/state").mkdir(parents=True)
            v1 = {"industries": [{"market": "a-share", "industry": "v1"}]}
            legacy_cat = {
                "industries": [{"market": "a-share", "industry": "legacy-cat"}],
                "csi_industries": [{"industry": "csi-1"}],
            }
            v2 = {
                "schema_version": 2,
                "industries": [{"market": "a-share", "industry": "v2"}],
                "csi_industries": [{"industry": "csi-v2"}],
            }
            (root / "equity/state/sector_drivers.json").write_text(json.dumps(v1), encoding="utf-8")
            (root / "equity/sector_driver_catalog.json").write_text(json.dumps(legacy_cat), encoding="utf-8")
            (root / "equity/state/sector_drivers_v2.json").write_text(json.dumps(v2), encoding="utf-8")
            self.assertEqual(
                equity_research_page.load_sector_driver_catalog(root, edition_id="2026-12-16_0730"),
                legacy_cat,
            )
            self.assertEqual(
                equity_research_page.load_sector_driver_catalog(root, edition_id="2026-12-17_0730"),
                v2,
            )
            (root / "equity/sector_driver_catalog.json").unlink()
            self.assertEqual(
                equity_research_page.load_sector_driver_catalog(root, edition_id="2026-12-16_0730"),
                v1,
            )

    def test_master_report_context_is_frozen_and_renders_without_mutating_globals(self) -> None:
        import importlib
        with patch.object(sys, "path", [str(ROOT / "gold"), *sys.path]):
            gold_lint = importlib.import_module("gold.lint_readability")
            gold_report = gold_lint._load_gold_module("build_report", ROOT / "gold/build_report.py")
        snap = json.loads((ROOT / "gold/master_snapshot.json").read_text(encoding="utf-8"))
        ctx = gold_report.MasterReportContext.from_snapshot(snap)
        with self.assertRaises(FrozenInstanceError):
            ctx.report_short_date = "2099-01-01 00:00"  # type: ignore[misc]
        prev_snap = gold_report.SNAP
        try:
            gold_report.SNAP = {}
            cover = gold_report.build_cover_html(ctx)
            svg1 = gold_report.svg_chart_real_vs_nominal(1, ctx=ctx)
            self.assertIn(ctx.report_short_date, cover)
            self.assertIn("<svg ", svg1)
            self.assertEqual(gold_report.SNAP, {})
        finally:
            gold_report.SNAP = prev_snap


if __name__ == "__main__":
    unittest.main()

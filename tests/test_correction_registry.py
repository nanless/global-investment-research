"""Unit tests for the declarative correction registry and facade contracts."""

from __future__ import annotations

import gzip
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts import (
    equity_edition_corrections,
    gold_reader_review,
    policy_claim_review,
    post_edition_evidence,
    report_corrections,
)
from scripts.gir_core import correction_registry as reg

ROOT = Path(__file__).resolve().parents[1]


def _make_manifest(
    module: str,
    entries: list[dict],
    payload: dict | None = None,
    *,
    schema_version: object = 1,
    updated_at_cst: str = "2026-12-22T02:15:00+08:00",
    checksum_override: str | None = None,
) -> dict:
    doc: dict = {
        "schema_version": schema_version,
        "module": module,
        "updated_at_cst": updated_at_cst,
        "entries": entries,
        "payload": {"ok": True} if payload is None else payload,
    }
    doc["checksum_sha256"] = (
        reg.compute_manifest_checksum(doc) if checksum_override is None else checksum_override
    )
    return doc


def _write_manifest(repo_root: Path, module: str, doc: dict) -> Path:
    corr_dir = repo_root / reg.CORRECTIONS_DIR
    corr_dir.mkdir(parents=True, exist_ok=True)
    path = corr_dir / f"{module}.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


class CorrectionRegistryTests(unittest.TestCase):
    def tearDown(self) -> None:
        reg.clear_cache()

    def test_live_repo_all_five_manifests_and_targets_verify(self) -> None:
        report = reg.verify_all_corrections(ROOT)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(set(report["verified_modules"]), set(reg.REGISTERED_MODULES))
        self.assertGreaterEqual(report["verified_targets"], 25)
        for mod in reg.REGISTERED_MODULES:
            doc = reg.load_correction_manifest(mod, repo_root=ROOT, verify_targets=True)
            self.assertEqual(doc["schema_version"], 1)
            self.assertEqual(doc["module"], mod)

    def test_cli_verify_passes_on_live_repo_and_fails_on_broken_repo(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/gir_core/correction_registry.py"), "--verify"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("OK: verified 5 correction manifests", proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            bad = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/gir_core/correction_registry.py"),
                    "--verify",
                    "--repo-root",
                    tmp,
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("FAIL:", bad.stderr)
            self.assertIn("Missing correction manifest", bad.stderr)

    def test_immutability_of_cached_manifest_copies(self) -> None:
        first = reg.load_correction_manifest("policy_claim_review", repo_root=ROOT)
        first["payload"]["brief_id"] = "tampered"
        first["payload"]["claims"].append(["fake", "fake", "fake", "", ""])
        first["entries"].clear()

        second = reg.load_correction_manifest("policy_claim_review", repo_root=ROOT)
        self.assertEqual(second["payload"]["brief_id"], policy_claim_review.BRIEF_ID)
        self.assertEqual(len(second["payload"]["claims"]), len(policy_claim_review.CLAIMS))
        self.assertEqual(len(second["entries"]), 1)

    def test_fail_closed_schema_validation(self) -> None:
        valid_entry = {
            "id": "e1",
            "target_path": "data/sample.txt",
            "target_source_sha256": "a" * 64,
        }
        cases = [
            ("non-object root", []),
            ("schema_version=2", _make_manifest("demo", [valid_entry], schema_version=2)),
            ("schema_version=True bool", _make_manifest("demo", [valid_entry], schema_version=True)),
            ("naive timestamp", _make_manifest("demo", [valid_entry], updated_at_cst="2026-12-22T02:15:00")),
            ("empty entries", _make_manifest("demo", [])),
            ("duplicate entry ids", _make_manifest("demo", [valid_entry, dict(valid_entry)])),
            (
                "bad sha256 uppercase",
                _make_manifest(
                    "demo",
                    [{"id": "e1", "target_path": "a.txt", "target_source_sha256": "A" * 64}],
                ),
            ),
            (
                "bad hash_mode",
                _make_manifest(
                    "demo",
                    [{"id": "e1", "target_path": "a.txt", "target_source_sha256": "a" * 64, "hash_mode": "bz2"}],
                ),
            ),
            (
                "synthetic with target_path",
                _make_manifest(
                    "demo",
                    [{"id": "e1", "synthetic_pattern": True, "reason": "r", "target_path": "a.txt"}],
                ),
            ),
            (
                "synthetic without reason",
                _make_manifest("demo", [{"id": "e1", "synthetic_pattern": True}]),
            ),
            ("empty payload", _make_manifest("demo", [valid_entry], payload={})),
            ("checksum mismatch", _make_manifest("demo", [valid_entry], checksum_override="0" * 64)),
        ]
        for label, doc in cases:
            with self.subTest(label=label):
                with self.assertRaises(reg.CorrectionRegistryError):
                    reg.validate_manifest(doc, expected_module="demo")

        mismatch_mod = _make_manifest("other", [valid_entry])
        with self.assertRaises(reg.CorrectionRegistryError):
            reg.validate_manifest(mismatch_mod, expected_module="demo")

    def test_symlink_and_path_traversal_rejection(self) -> None:
        for bad_mod in ("../secret", "a/b", "Upper", "", ".hidden", "mod.json"):
            with self.subTest(bad_mod=bad_mod):
                with self.assertRaises(reg.CorrectionRegistryError):
                    reg.load_correction_manifest(bad_mod, repo_root=ROOT)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            outside = Path(tmp) / "outside.txt"
            outside.write_bytes(b"secret")
            out_sha = sha256(b"secret").hexdigest()

            # Path traversal in target_path
            for bad_path in ("../outside.txt", "/etc/passwd", "a/../b.txt", "a\\b.txt"):
                doc = _make_manifest(
                    "demo",
                    [{"id": "e1", "target_path": bad_path, "target_source_sha256": out_sha}],
                )
                with self.assertRaises(reg.CorrectionRegistryError):
                    reg.validate_manifest(doc, expected_module="demo")

            # Symlink target file
            data_dir = repo / "data"
            data_dir.mkdir()
            link_target = data_dir / "linked.txt"
            link_target.symlink_to(outside)
            _write_manifest(
                repo,
                "demo",
                _make_manifest(
                    "demo",
                    [{"id": "e1", "target_path": "data/linked.txt", "target_source_sha256": out_sha}],
                ),
            )
            with self.assertRaisesRegex(reg.CorrectionRegistryError, "symlink"):
                reg.load_correction_manifest("demo", repo_root=repo, verify_targets=True)

            # Symlink manifest file
            real_manifest = Path(tmp) / "real.json"
            real_manifest.write_text(
                json.dumps(
                    _make_manifest("symmod", [{"id": "s1", "synthetic_pattern": True, "reason": "test"}]),
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            sym_manifest = repo / reg.CORRECTIONS_DIR / "symmod.json"
            sym_manifest.symlink_to(real_manifest)
            with self.assertRaisesRegex(reg.CorrectionRegistryError, "symlink"):
                reg.load_correction_manifest("symmod", repo_root=repo)

    def test_target_sha256_mismatch_and_gzip_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "equity/daily/sample.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"original content\n")
            orig_sha = sha256(b"original content\n").hexdigest()

            # .json.gz fallback for a .json target path
            gz_payload = b'{"hello":"world"}\n'
            gz_sha = sha256(gz_payload).hexdigest()
            gz_path = repo / "equity/state/sample.json.gz"
            gz_path.parent.mkdir(parents=True, exist_ok=True)
            gz_path.write_bytes(gzip.compress(gz_payload, mtime=0))

            # Explicit decompressed_bytes .gz target
            raw_gz_payload = b"hkex raw bytes"
            raw_gz_sha = sha256(raw_gz_payload).hexdigest()
            raw_gz_path = repo / "research/materials/excerpt.gz"
            raw_gz_path.parent.mkdir(parents=True, exist_ok=True)
            raw_gz_path.write_bytes(gzip.compress(raw_gz_payload, mtime=0))

            _write_manifest(
                repo,
                "demo",
                _make_manifest(
                    "demo",
                    [
                        {"id": "plain", "target_path": "equity/daily/sample.md", "target_source_sha256": orig_sha},
                        {"id": "json-gz", "target_path": "equity/state/sample.json", "target_source_sha256": gz_sha},
                        {
                            "id": "explicit-gz",
                            "target_path": "research/materials/excerpt.gz",
                            "target_source_sha256": raw_gz_sha,
                            "hash_mode": "decompressed_bytes",
                        },
                        {"id": "tpl", "synthetic_pattern": True, "reason": "template"},
                    ],
                ),
            )

            report = reg.verify_all_corrections(repo, modules=["demo"])
            self.assertTrue(report["ok"], report["errors"])
            self.assertEqual(report["verified_targets"], 3)
            self.assertEqual(report["synthetic_entries"], 1)

            # Tamper plain target -> mismatch detected
            target.write_bytes(b"tampered content\n")
            with self.assertRaisesRegex(reg.CorrectionRegistryError, "target_source_sha256 mismatch"):
                reg.load_correction_manifest("demo", repo_root=repo, verify_targets=True)
            bad_report = reg.verify_all_corrections(repo, modules=["demo"])
            self.assertFalse(bad_report["ok"])
            self.assertTrue(any("target_source_sha256 mismatch" in e for e in bad_report["errors"]))

            # Restore plain, corrupt .gz -> fails closed
            target.write_bytes(b"original content\n")
            raw_gz_path.write_bytes(b"not valid gzip")
            with self.assertRaisesRegex(reg.CorrectionRegistryError, "Corrupt gzip"):
                reg.load_correction_manifest("demo", repo_root=repo, verify_targets=True)

    def test_revision_regex_rejects_r0_and_r1_across_facades(self) -> None:
        for bad_ed in ("2026-12-03_1800_r0", "2026-12-03_1800_r1"):
            self.assertEqual(gold_reader_review.render_gold_rule_summary(bad_ed), "")
            self.assertEqual(
                report_corrections.read_benchmark_quote_reviews(ROOT, {"edition_id": bad_ed}),
                {},
            )
        self.assertIn("data-gold-rule-version", gold_reader_review.render_gold_rule_summary("2026-12-03_1800_r2"))

        for bad_slug in ("gold-2026-12-03-1800-r0", "gold-2026-12-03-1800-r1"):
            self.assertEqual(gold_reader_review.render_gold_daily_review(bad_slug, "正文"), "正文")
        self.assertIn(
            "data-gold-rule-version",
            gold_reader_review.render_gold_daily_review("gold-2026-12-03-1800-r2", "正文"),
        )

    def test_equity_edition_corrections_and_post_edition_facades(self) -> None:
        sample = "直买 H 股仅扣 10% 预提税、香港本地红利股免税"
        out = equity_edition_corrections.correct_report_html("hk-stock-2026-12-02-1800", sample)
        self.assertIn("12366.chinatax.gov.cn", out)
        self.assertEqual(equity_edition_corrections.correct_report_html("hk-stock-2026-12-03-1800", sample), sample)
        self.assertEqual(post_edition_evidence.VANGUARD_FOUR, ("VT", "VXUS", "VGK", "VWO"))
        self.assertEqual(len(post_edition_evidence.MISSING_RAW_BYTES_RECEIPTS), 5)

    def test_gzip_bomb_and_bounded_read_rejected_cleanly(self) -> None:
        # 64 KiB of zeros compresses to ~100 bytes on disk, far below a 4 KiB bound on disk
        # while expanding 16x past the 4 KiB decompressed bound.
        raw_bomb = b"\x00" * (64 * 1024)
        gz_bomb = gzip.compress(raw_bomb, mtime=0)
        bomb_sha = sha256(raw_bomb).hexdigest()
        bound = 4096
        self.assertLess(len(gz_bomb), bound)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # 1) Explicit decompressed_bytes gzip target
            gz_path = repo / "research/materials/bomb.gz"
            gz_path.parent.mkdir(parents=True, exist_ok=True)
            gz_path.write_bytes(gz_bomb)

            # 2) .json -> .json.gz fallback target
            json_gz_path = repo / "equity/state/bomb.json.gz"
            json_gz_path.parent.mkdir(parents=True, exist_ok=True)
            json_gz_path.write_bytes(gz_bomb)

            # 3) Oversized plain file for _read_bounded_bytes
            plain_big = repo / "equity/state/big.txt"
            plain_big.write_bytes(b"x" * (bound + 1))
            plain_exact = repo / "equity/state/exact.txt"
            plain_exact.write_bytes(b"x" * bound)

            self.assertEqual(len(reg._read_bounded_bytes(plain_exact, max_bytes=bound, label="exact.txt")), bound)
            with self.assertRaisesRegex(reg.CorrectionRegistryError, "exceeds 4096 byte limit"):
                reg._read_bounded_bytes(plain_big, max_bytes=bound, label="big.txt")

            _write_manifest(
                repo,
                "bomb_explicit",
                _make_manifest(
                    "bomb_explicit",
                    [
                        {
                            "id": "gz-bomb",
                            "target_path": "research/materials/bomb.gz",
                            "target_source_sha256": bomb_sha,
                            "hash_mode": "decompressed_bytes",
                        }
                    ],
                ),
            )
            _write_manifest(
                repo,
                "bomb_fallback",
                _make_manifest(
                    "bomb_fallback",
                    [
                        {
                            "id": "json-gz-bomb",
                            "target_path": "equity/state/bomb.json",
                            "target_source_sha256": bomb_sha,
                        }
                    ],
                ),
            )

            with mock.patch.object(reg, "MAX_TARGET_BYTES", bound):
                with self.assertRaisesRegex(reg.CorrectionRegistryError, "exceeds 4096 byte limit"):
                    reg.load_correction_manifest("bomb_explicit", repo_root=repo, verify_targets=True)
                with self.assertRaisesRegex(reg.CorrectionRegistryError, "exceeds 4096 byte limit"):
                    reg.load_correction_manifest("bomb_fallback", repo_root=repo, verify_targets=True)
                report = reg.verify_all_corrections(repo, modules=["bomb_explicit", "bomb_fallback"])
                self.assertFalse(report["ok"])
                self.assertEqual(len(report["errors"]), 2)

            # 4) post_edition_evidence._read_verified_gz also enforces bounded decompression
            pe_mat = repo / "research/market-source-audits/materials"
            pe_mat.mkdir(parents=True, exist_ok=True)
            (pe_mat / f"{bomb_sha}.gz").write_bytes(gz_bomb)
            with mock.patch.object(post_edition_evidence, "MAX_TARGET_BYTES", bound):
                with self.assertRaisesRegex(ValueError, "exceeds 4096 byte limit"):
                    post_edition_evidence._read_verified_gz(repo, bomb_sha)

    def _build_minimal_report_corrections_workspace(self, workspace: Path) -> None:
        scripts_dir = workspace / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            ROOT / "scripts/gir_core",
            scripts_dir / "gir_core",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for name in (
            "report_corrections.py",
            "market_observations.py",
            "quote_sessions.py",
            "state_transaction.py",
            "reader_edition_language.py",
        ):
            shutil.copy2(ROOT / "scripts" / name, scripts_dir / name)

    def test_report_corrections_real_repo_fails_closed_when_corrections_missing(self) -> None:
        for marker in ("AGENTS.md", ".git"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp)
                self._build_minimal_report_corrections_workspace(ws)
                if marker == "AGENTS.md":
                    (ws / "AGENTS.md").write_text("# marker\n", encoding="utf-8")
                else:
                    (ws / ".git").mkdir()

                proc = subprocess.run(
                    [sys.executable, "-c", "import report_corrections"],
                    cwd=str(ws / "scripts"),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, "Real repo without corrections/ must fail closed on import")
                self.assertIn("CorrectionRegistryError", proc.stderr)
                self.assertIn("Missing correction manifest", proc.stderr)

    def test_report_corrections_synthetic_workspace_deferred_load_and_full_hydration(self) -> None:
        # 1) Synthetic workspace without AGENTS.md/.git/corrections imports cleanly,
        #    fails closed if a1_weekly_review is called while manifest is still missing,
        #    and hydrates ALL derived constants once manifest is placed and _require_payload() runs.
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            self._build_minimal_report_corrections_workspace(ws)
            script = (
                "import shutil, pathlib, report_corrections as rc\n"
                "from gir_core.correction_registry import CorrectionRegistryError\n"
                "assert rc._PAYLOAD is None\n"
                "assert rc._A1_CLOSES == {}\n"
                "try:\n"
                "    rc.a1_weekly_review({'edition_id': '2026-11-28_1800'})\n"
                "except CorrectionRegistryError:\n"
                "    pass\n"
                "else:\n"
                "    raise AssertionError('a1_weekly_review must fail closed when manifest is missing')\n"
                "dest = pathlib.Path(rc._ROOT) / 'equity/state/corrections'\n"
                "dest.mkdir(parents=True, exist_ok=True)\n"
                f"shutil.copy2({str(ROOT / 'equity/state/corrections/report_corrections.json')!r}, dest / 'report_corrections.json')\n"
                "rc._require_payload()\n"
                "assert rc._PAYLOAD is not None\n"
                "for attr in (\n"
                "    '_GOLD_NOTES', '_MEAN_LEVEL_NOTE', '_MEAN_LEVEL_ISSUES', '_CHANNEL_NOTES',\n"
                "    '_A1_CLOSES', '_FLAGSHIP_202611', '_DEAD_CITATIONS', '_PHRASES',\n"
                "    '_PRIVATE_FUND_SOURCES', '_TRUST_SOURCES', '_NEW_TRUST_SOURCE',\n"
                "):\n"
                "    val = getattr(rc, attr)\n"
                "    assert val, f'{attr} was not hydrated'\n"
                "assert rc._NEW_TRUST_SOURCE[0] and rc._NEW_TRUST_SOURCE[1]\n"
                "assert rc._A1_CLOSES.get('2026-11-30_1800') == '2026-11-30'\n"
                "assert rc._A1_ARCHIVE == pathlib.Path(rc._ROOT) / rc._PAYLOAD['a1_archive_rel']\n"
                "assert rc._FIRST_PUBLICATIONS_REL == rc._PAYLOAD['first_publications_rel']\n"
                "print('HYDRATED_OK')\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(ws / "scripts"),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("HYDRATED_OK", proc.stdout)

        # 2) In-process verification that clearing _PAYLOAD and derived constants and invoking
        #    _require_payload() re-hydrates _A1_CLOSES and every derived constant on the live module.
        expected_a1_closes = dict(report_corrections._A1_CLOSES)
        expected_gold_notes = dict(report_corrections._GOLD_NOTES)
        expected_phrases = dict(report_corrections._PHRASES)
        try:
            report_corrections._PAYLOAD = None
            report_corrections._GOLD_NOTES = {}
            report_corrections._MEAN_LEVEL_NOTE = []
            report_corrections._MEAN_LEVEL_ISSUES = set()
            report_corrections._CHANNEL_NOTES = {}
            report_corrections._A1_CLOSES = {}
            report_corrections._FLAGSHIP_202611 = {}
            report_corrections._DEAD_CITATIONS = {}
            report_corrections._PHRASES = {}
            report_corrections._PRIVATE_FUND_SOURCES = ()
            report_corrections._TRUST_SOURCES = ()
            report_corrections._NEW_TRUST_SOURCE = ("", "")

            # Calling a1_weekly_review() directly when _PAYLOAD is None must trigger _require_payload()
            # and hydrate _A1_CLOSES and all derived constants.
            levels = report_corrections.a1_weekly_review({"edition_id": "2026-11-30_1800"})
            self.assertIsNotNone(levels)
            self.assertEqual(len(levels), 2)

            self.assertIsNotNone(report_corrections._PAYLOAD)
            self.assertEqual(report_corrections._A1_CLOSES, expected_a1_closes)
            self.assertEqual(report_corrections._GOLD_NOTES, expected_gold_notes)
            self.assertEqual(report_corrections._PHRASES, expected_phrases)
            self.assertTrue(report_corrections._MEAN_LEVEL_NOTE)
            self.assertTrue(report_corrections._MEAN_LEVEL_ISSUES)
            self.assertTrue(report_corrections._CHANNEL_NOTES)
            self.assertTrue(report_corrections._FLAGSHIP_202611)
            self.assertTrue(report_corrections._DEAD_CITATIONS)
            self.assertTrue(report_corrections._PRIVATE_FUND_SOURCES)
            self.assertTrue(report_corrections._TRUST_SOURCES)
            self.assertTrue(all(report_corrections._NEW_TRUST_SOURCE))
        finally:
            if report_corrections._PAYLOAD is None:
                report_corrections._require_payload()


if __name__ == "__main__":
    unittest.main()

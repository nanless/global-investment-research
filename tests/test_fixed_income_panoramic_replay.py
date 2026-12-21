from datetime import timedelta, timezone
import gzip
from hashlib import sha256
from pathlib import Path
import json
import shutil
import socket
import tempfile
import unittest
from unittest.mock import patch

from scripts import fixed_income_panoramic_replay as replay
from scripts import freeze_research_inputs as freeze
from scripts.gir_core.market_inputs import select_known_shard
from scripts.models_v2.fixed_income_valuation import _load_kline_shards


class FixedIncomePanoramicReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.archive = Path(temp.name) / "archive"
        cls.manifest = replay.capture(replay.ROOT, cls.archive)
        cls.receipt = json.loads(cls.manifest.read_bytes())
        cls.captured = freeze.instant(cls.receipt["captured_at"])

    def test_real_closure_reproduces_the_ordinary_result_including_cash_and_layer_four(self):
        expected, reads = replay._audited_model(replay.ROOT)
        for when in (self.receipt["as_of_cst"], (self.captured - timedelta(microseconds=1)).isoformat()):
            with self.assertRaisesRegex(ValueError, "没有完整封存的固收与现金全景输入"):
                replay.replay(self.archive, when)

        observed = replay.replay(self.archive, self.captured.isoformat())
        evidence = observed.pop("replay_evidence")
        self.assertEqual(observed, expected)
        self.assertEqual(evidence["result_sha256"], freeze.digest(freeze.encoded(expected)))
        self.assertEqual(set(evidence["source_sha256"]), {p.as_posix() for p in reads})
        self.assertIn("gold/market_calendar.json", evidence["source_sha256"])
        self.assertTrue(any(p.parent == replay.rates.DIR / "raw" for p in reads))
        self.assertEqual(evidence["model_cutoff_cst"], self.receipt["as_of_cst"])
        self.assertTrue(observed["layer4_cb_reit_repo"]["selected_cb_reit_inputs"])
        self.assertTrue(observed["layer4_cb_reit_repo"]["repo_calendar"])
        # PR-3B institutional pricing fields replay deterministically without extra file reads
        l1 = observed["layer1_sovereign_curves"]
        self.assertLess(l1["cn_curve"]["afns_convexity_bp"]["30Y"], l1["cn_curve"]["afns_convexity_bp"]["10Y"])
        self.assertIn("nyfed_acm_threefytp10", l1["us_curve"])
        self.assertIn("cross_holder_after_tax_yield_table", l1)
        creit = observed["layer4_cb_reit_repo"]["c_reits"]
        self.assertIn("rlut_finite_tenure_decay", creit)
        self.assertIsNotNone(creit["franchise_zero_terminal_model"]["sample_14y_toll_energy"]["macaulay_duration_years"])
        self.assertIsNotNone(creit["franchise_zero_terminal_model"]["sample_14y_toll_energy"]["matched_cgb_yield_pct"])

    def test_later_damaged_receipt_is_filtered_before_read(self):
        later = self.captured + timedelta(days=1)
        expected = replay.replay(self.archive, self.captured.isoformat())
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            stamp = later.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            (archive / replay.VERSIONS / (stamp + "-" + "a" * 64 + ".json")).write_bytes(b"bad")
            self.assertEqual(replay.replay(archive, self.captured.isoformat()), expected)
            with self.assertRaises(ValueError):
                replay.replay(archive, later.isoformat())

    def test_legacy_capture_requests_its_historical_model_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            (archive / replay.VERSIONS).rename(archive / replay.LEGACY_VERSIONS)
            with self.assertRaisesRegex(ValueError, replay.LEGACY_MODEL_COMMIT):
                replay.replay(archive, self.captured.isoformat())
            self.assertTrue((archive / replay.LEGACY_VERSIONS / self.manifest.name).is_file())

    def test_csi_capture_requests_the_model_before_verified_shard_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            (archive / replay.VERSIONS).rename(archive / replay.CSI_VERSIONS)
            with self.assertRaisesRegex(ValueError, replay.CSI_MODEL_COMMIT):
                replay.replay(archive, self.captured.isoformat())

    def test_shard_capture_requests_the_model_before_treasury_release_gating(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            (archive / replay.VERSIONS).rename(archive / replay.SHARD_VERSIONS)
            with self.assertRaisesRegex(ValueError, replay.SHARD_MODEL_COMMIT):
                replay.replay(archive, self.captured.isoformat())

    def test_current_edition_shards_are_in_the_model_closure_and_tamper_checked(self):
        replayed = replay.replay(self.archive, self.captured.isoformat())
        selected = replayed["kline_input_evidence"]
        files = self.receipt["sources"]
        cutoff = freeze.instant(self.receipt["as_of_cst"])
        for name, doc in selected.items():
            relative = f"equity/state/klines/{name}"
            self.assertEqual(doc["status"], "current_file", name)
            self.assertEqual(doc["edition"], self.receipt["edition_id"], name)
            self.assertEqual(files[relative], doc["sha256"], name)
            self.assertLessEqual(freeze.instant(doc["known_at"]), cutoff, name)

        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            relative = "equity/state/klines/etfs_offshore.json"
            archive_object = freeze._model_object_path(archive, files[relative])
            archive_object.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                replay.replay(archive, self.captured.isoformat())

    def test_published_archive_fallback_when_active_shard_is_missing_or_from_later_edition(self):
        evidence_dir = Path("research/snapshots/2026-12-01-midday")
        witness_rel = Path("research/source-archive/2026-12-01_1130/manifest.json")
        shard_rel = "equity/state/klines/etfs_offshore.json"
        archived_shard_rel = evidence_dir / "assets/klines/etfs_offshore.json"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (evidence_dir / "snapshot.json", witness_rel, archived_shard_rel):
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(replay.ROOT / rel, dest)

            expected_sha = sha256((root / archived_shard_rel).read_bytes()).hexdigest()
            historical_cutoff = "2026-12-02T18:33:00+08:00"

            # Case 1: active shard absent -> falls back to verified published_archive with both witnesses
            doc, proof = select_known_shard(root, shard_rel, {}, "", historical_cutoff)
            self.assertTrue(doc.get("series"))
            self.assertEqual(proof["status"], "published_archive")
            self.assertEqual(proof["edition"], "2026-12-01_1130")
            self.assertEqual(proof["sha256"], expected_sha)
            self.assertIn(f"{evidence_dir.as_posix()}/snapshot.json", proof["paths"])
            self.assertIn(witness_rel.as_posix(), proof["paths"])

            # Case 2: active shard belongs to a later edition -> rejected, falls back to published_archive
            later_active = {
                "edition_id": "2026-12-03_1800",
                "generated_at_cst": "2026-12-03T21:50:29+08:00",
                "series": {"etf_SGOV": {"group": "离岸美股", "bars": [["2026-12-02", 100, 100, 100, 100, 10]]}},
            }
            doc_hist, proof_hist = select_known_shard(
                root, shard_rel, later_active, sha256(json.dumps(later_active).encode()).hexdigest(), historical_cutoff,
            )
            self.assertEqual(proof_hist["status"], "published_archive")
            self.assertEqual(proof_hist["sha256"], expected_sha)
            self.assertEqual(doc_hist["edition_id"], "2026-12-01_1130")

            # Case 3: tampered archived shard fails checksum verification and yields unavailable
            (root / archived_shard_rel).write_bytes(b"corrupted")
            tampered_doc, tampered_proof = select_known_shard(root, shard_rel, {}, "", historical_cutoff)
            self.assertEqual(tampered_doc, {})
            self.assertEqual(tampered_proof["status"], "unavailable")

    def test_damaged_original_rate_input_fails_at_the_receipt_boundary(self):
        raw = next(sha for path, sha in self.receipt["sources"].items() if "/non_equity_rates/raw/" in path)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            object_path = freeze._model_object_path(archive, raw)
            payload = b"altered rate source"
            object_path.write_bytes(gzip.compress(payload) if object_path.suffix == ".gz" else payload)
            with self.assertRaises(ValueError):
                replay.replay(archive, self.captured.isoformat())

    def test_a_midday_shard_cannot_supply_that_days_final_close(self):
        latest = "2026-12-03"
        previous = "2026-12-02"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shard = root / "equity/state/klines/etfs_onshore.json"
            shard.parent.mkdir(parents=True)
            fund = {"group": "境内场内", "bars": [[previous, 101, 101, 101, 101], [latest, 888, 888, 888, 888]]}
            for formed_at, valuation_at, expected in (
                ("11:30:00", "15:00:00", [[previous, 101, 101, 101, 101]]),
                ("14:59:59.999999", "21:39:00", [[previous, 101, 101, 101, 101]]),
                ("15:00:00", "21:39:00", fund["bars"]),
            ):
                with self.subTest(formed_at=formed_at, valuation_at=valuation_at):
                    generated = f"{latest}T{formed_at}+08:00"
                    shard.write_text(json.dumps({"generated_at_cst": generated, "series": {"etf_511090": fund}}))
                    bars, details, _ = _load_kline_shards(root, f"{latest}T{valuation_at}+08:00")
                    self.assertEqual(bars["etf_511090"], expected)
                    self.assertEqual(details["etf_511090"]["generated_at_cst"], generated)

    def test_detector_fails_when_model_swallows_a_disallowed_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = Path(tmp)
            view = outer / "view"
            view.mkdir()
            cash = view / "gold/market_calendar.json"
            cash.parent.mkdir()
            cash.write_bytes(b"original")
            csv_path = outer / "outside.csv"
            text_path = outer / "outside.txt"
            for path in (csv_path, text_path):
                path.write_bytes(b"external")
            for blocked in (
                socket.socket,
                (replay.ROOT / "gold/market_calendar.json").read_bytes,
                (replay.ROOT / "README.md").read_bytes,
                csv_path.read_bytes,
                text_path.read_bytes,
                lambda: cash.write_bytes(b"changed"),
                (view / "new_dir").mkdir,
            ):
                def defaulted_model(*args, **kwargs):
                    try:
                        blocked()
                    except (RuntimeError, PermissionError):
                        return {"fallback": True}
                    return {"fallback": False}

                with patch.object(replay, "evaluate_fixed_income_panoramic", defaulted_model):
                    with self.assertRaises(ValueError):
                        replay._audited_model(view)
            self.assertEqual(cash.read_bytes(), b"original")
            self.assertFalse((view / "new_dir").exists())


if __name__ == "__main__":
    unittest.main()

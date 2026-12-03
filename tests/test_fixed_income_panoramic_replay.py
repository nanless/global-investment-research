from datetime import timedelta, timezone
import gzip
from pathlib import Path
import json
import shutil
import socket
import tempfile
import unittest
from unittest.mock import patch

from scripts import fixed_income_panoramic_replay as replay
from scripts import freeze_research_inputs as freeze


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

    def test_published_shard_and_both_manifests_are_in_the_model_closure(self):
        selected = replay.replay(self.archive, self.captured.isoformat())["kline_input_evidence"]
        files = self.receipt["sources"]
        evidence = "research/snapshots/2026-12-01-midday"
        self.assertIn(f"{evidence}/snapshot.json", files)
        self.assertIn("research/source-archive/2026-12-01_1130/manifest.json", files)
        for name, doc in selected.items():
            self.assertEqual(doc["status"], "published_archive")
            self.assertEqual(files[f"{evidence}/assets/klines/{name}"], doc["sha256"])

        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            shutil.copytree(self.archive, archive)
            relative = f"{evidence}/assets/klines/etfs_offshore.json"
            archive_object = freeze._model_object_path(archive, files[relative])
            archive_object.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                replay.replay(archive, self.captured.isoformat())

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

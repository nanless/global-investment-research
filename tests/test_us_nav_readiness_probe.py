import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


class UsNavReadinessProbeTests(unittest.TestCase):
    def test_capture_rejects_existing_group_shared_archive_before_source_request(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "research/model-audits/us-nav-readiness-2026-12-02/probe.py"
        spec = importlib.util.spec_from_file_location("us_nav_readiness_probe", script)
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        with tempfile.TemporaryDirectory() as temp:
            shared = Path(temp) / "shared"
            shared.mkdir()
            shared.chmod(0o750)
            argv = [str(script), "capture", "--archive", str(shared)]
            with patch.object(sys, "argv", argv), patch.object(probe, "catch_issuer") as fetch:
                with self.assertRaisesRegex(SystemExit, "0700"):
                    probe.main()
            fetch.assert_not_called()
            self.assertEqual(list(shared.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

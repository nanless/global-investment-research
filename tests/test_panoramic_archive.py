import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import panoramic_archive


VERSIONS = Path("equity/state/frozen_research/fixture_model_versions")
EDITION = "2026-12-02_1800"
CUTOFF = "2026-12-02T18:33:00+08:00"


class PanoramicPathTests(unittest.TestCase):
    def test_calendar_is_replayable_without_allowing_other_gold_files(self):
        calendar = Path("gold/market_calendar.json")
        unrelated = Path("gold/unrelated.json")
        raw = b'{"sessions": []}\n'
        with TemporaryDirectory(prefix="gir-panoramic-calendar-") as folder:
            root = Path(folder).resolve()
            for name in (calendar, unrelated):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(raw)

            def gather(name):
                def read(snapshot_root, at):
                    closure = panoramic_archive.Closure(snapshot_root, at, "研究")
                    closure.read(snapshot_root / name)
                    return EDITION, CUTOFF, closure.files
                return read

            with self.assertRaisesRegex(ValueError, "模型封存路径无效"):
                panoramic_archive.capture(root, VERSIONS, "研究", gather(unrelated))
            self.assertFalse((root / VERSIONS).exists())
            captured = panoramic_archive.capture(root, VERSIONS, "研究", gather(calendar))
            receipt = json.loads(captured.read_bytes())
            with panoramic_archive.frozen_view(
                root, receipt["captured_at"], VERSIONS, "研究", gather(calendar),
            ) as (view, evidence):
                self.assertEqual((view / calendar).read_bytes(), raw)
                self.assertFalse((view / unrelated).exists())
                self.assertEqual(set(evidence["source_sha256"]), {calendar.as_posix()})


if __name__ == "__main__":
    unittest.main()

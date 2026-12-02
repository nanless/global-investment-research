from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.gir_core.cas import compress_json_gz
from scripts.gir_core.time_cst import parse_iso_aware
from scripts.providers import ndx_membership_history as ndx, us_gdp_vintages as vintages
from scripts.providers.release_archive import raw_path


class USGDPReleaseTests(unittest.TestCase):
    def setUp(self):
        self.doc = vintages.verify(vintages.ROOT)

    def test_publication_precision_first_and_revised_estimates(self):
        self.assertNotIn("2024Q4", vintages.view(self.doc, "2024-11-15T21:00:00-05:00"))
        prior = vintages.view(self.doc, "2025-01-30T08:29:59-05:00")["2024Q4"]
        self.assertEqual(set(prior), {"survey"})
        first = vintages.view(self.doc, "2025-01-30T08:30:00-05:00")["2024Q4"]
        self.assertEqual(first["advance_minus_survey_pp"], 0.1)
        self.assertNotIn("second", first)
        after = vintages.view(self.doc, "2025-06-26T18:00:00Z")
        self.assertEqual(after["2024Q4"]["third"]["observation"]["value_pct_saar"], 2.4)
        self.assertEqual(after["2025Q1"]["advance_minus_survey_pp"], -2.8)
        self.assertEqual(after["2025Q1"]["third"]["observation"]["value_pct_saar"], -0.5)
        self.assertEqual(vintages.view(self.doc, "2025-06-26T18:00:00Z", archive_known=True), {})

    def test_later_retrieval_does_not_backdate_a_changed_copy(self):
        rows = deepcopy(self.doc)
        base = next(r for r in rows["records"] if r["quarter"] == "2024Q4" and r["stage"] == "advance")
        updated = deepcopy(base)
        received = parse_iso_aware(base["received_at"]) + timedelta(days=1)
        updated["received_at"] = received.isoformat()
        updated["observation"]["value_pct_saar"] = 99.0
        rows["records"].append(updated)
        self.assertEqual(vintages.view(rows, "2025-04-01T00:00:00Z")["2024Q4"]["advance"]["observation"]["value_pct_saar"], 2.3)
        self.assertEqual(vintages.view(rows, received.isoformat())["2024Q4"]["advance"]["observation"]["value_pct_saar"], 99.0)

    def test_index_announcement_and_effective_session_are_distinct(self):
        doc = ndx.verify(ndx.ROOT)
        self.assertEqual(ndx.visible_changes(doc, "2024-12-13T19:59:59-05:00"), [])
        pending = ndx.visible_changes(doc, "2024-12-23T09:29:59-05:00")
        self.assertEqual(pending[0]["session_status"], "announced")
        self.assertEqual(pending[0]["observation"]["added"], ["AXON", "MSTR", "PLTR"])
        opened = ndx.visible_changes(doc, "2024-12-23T09:30:00-05:00")
        self.assertEqual(opened[0]["session_status"], "effective")
        self.assertEqual(ndx.visible_changes(doc, "2025-12-30T12:00:00-05:00", archive_known=True), [])
        self.assertEqual(sum(len(r["observation"]["added"]) + len(r["observation"]["removed"])
                             for r in ndx.visible_changes(doc, "2025-12-30T12:00:00-05:00")), 18)

    def test_bad_original_bytes_abort_verification(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / vintages.STORE
            (folder / "raw").mkdir(parents=True)
            row = self.doc["records"][0]
            (folder / "releases.json").write_text(json.dumps({"schema_version": 1, "records": [row]}))
            raw_path(folder, row["source_sha256"]).write_bytes(compress_json_gz(b"changed"))
            with self.assertRaisesRegex(ValueError, "changed"):
                vintages.verify(root)

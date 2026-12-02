from copy import deepcopy
from datetime import timedelta
import gzip
import unittest

from scripts.gir_core.time_cst import parse_iso_aware
from scripts.providers import uk_gdp_vintages as uk
from scripts.providers.release_archive import raw_path


class UKGDPVintageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = uk.verify(uk.ROOT)

    def test_all_eight_quarters_have_first_and_follow_up_release(self):
        result = uk.view(self.doc, "2026-12-02T23:59:59Z")
        self.assertEqual(len(result), 8)
        self.assertTrue(all(set(stages) == {"first", "revised", "revision_pp"} for stages in result.values()))
        self.assertEqual(result["2024Q1"]["revision_pp"], 0.1)
        self.assertEqual(result["2024Q2"]["revision_pp"], -0.1)
        self.assertEqual(result["2024Q3"]["first"]["observation"]["value_pct_qoq"], 0.1)
        self.assertEqual(result["2024Q3"]["revised"]["observation"]["value_pct_qoq"], 0.0)
        self.assertEqual(result["2024Q4"]["revision_pp"], 0.0)

    def test_public_date_precision_and_first_recovered_time(self):
        self.assertEqual(uk.view(self.doc, "2024-05-10T18:00:00+01:00"), {})
        first = uk.view(self.doc, "2024-05-11T00:00:00+01:00")
        self.assertEqual(set(first["2024Q1"]), {"first"})
        self.assertEqual(set(uk.view(self.doc, "2024-06-29T00:00:00+01:00")["2024Q1"]), {"first", "revised", "revision_pp"})
        self.assertEqual(uk.view(self.doc, "2026-06-01T00:00:00Z", archive_known=True), {})

    def test_changed_copy_cannot_be_backdated(self):
        changed = deepcopy(next(r for r in self.doc["records"] if r["quarter"] == "2024Q1" and r["stage"] == "revised"))
        changed["observation"]["value_pct_qoq"] = 99.0
        stamp = parse_iso_aware(changed["received_at"]) + timedelta(days=1)
        changed["received_at"] = stamp.isoformat()
        doc = {"records": [*self.doc["records"], changed]}
        self.assertEqual(uk.view(doc, "2025-01-01T00:00:00Z")["2024Q1"]["revision_pp"], 0.1)
        self.assertEqual(uk.view(doc, stamp.isoformat())["2024Q1"]["revised"]["observation"]["value_pct_qoq"], 99)

    def test_wrong_source_quarter_or_kind_fails(self):
        row = self.doc["records"][0]
        raw = gzip.decompress(raw_path(uk.ROOT / uk.STORE, row["source_sha256"]).read_bytes())
        with self.assertRaisesRegex(ValueError, "Unexpected ONS release"):
            uk.extract(raw, "2025Q4", row["stage"])
        with self.assertRaisesRegex(ValueError, "Unexpected ONS release"):
            uk.extract(raw, row["quarter"], "revised" if row["stage"] == "first" else "first")

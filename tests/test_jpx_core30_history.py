from copy import deepcopy
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.providers import jpx_core30_history as jpx


class Core30ReviewTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((jpx.ROOT / jpx.MANIFEST).read_bytes())
        jpx.verify_manifest(self.doc)

    def test_coverage_and_information_cutoffs(self):
        self.assertEqual([(r["added_count"], r["removed_count"]) for r in self.doc["reviews"]], [(1, 1), (4, 5)])
        self.assertFalse(jpx.visible(self.doc, "2025-10-07T18:00:00+09:00"))
        self.assertEqual(jpx.visible(self.doc, "2025-10-08T00:00:00+09:00")["2025"]["session_status"], "announced")
        self.assertEqual(jpx.visible(self.doc, "2026-10-30T08:59:59+09:00")["2026"]["session_status"], "announced")
        self.assertEqual(jpx.visible(self.doc, "2026-10-30T09:00:00+09:00")["2026"]["session_status"], "effective")
        self.assertFalse(jpx.visible(self.doc, "2026-11-01T12:00:00+09:00", archive_known=True))

    def test_uneven_columns_alphanumeric_and_rejection_of_missing_codes(self):
        text = """Constituent Changes TOPIX New Index Series (effective 30 October 2026)
Published on 7 October 2026
（1） TOPIX Core30
Addition（ 1 ）                Deletion（ 2 ）
Code     Issue                 Code     Issue
123A     Example One           2300     Example Two
 -       -                     7654     Example Three
（2） TOPIX Large70"""
        published, effective, changes = jpx.parse_changes(text, "2026")
        self.assertLess(published, effective)
        self.assertEqual(changes, {"added": ["123A"], "removed": ["2300", "7654"]})
        with self.assertRaisesRegex(ValueError, "totals"):
            jpx.parse_changes(text.replace("7654", "bad"), "2026")

    def test_source_identity_duplicate_version_and_corruption(self):
        modified = deepcopy(self.doc)
        modified["reviews"][0]["attachment"]["url"] = "https://example.org/other.pdf"
        with self.assertRaisesRegex(ValueError, "source"):
            jpx.verify_manifest(modified)
        modified = deepcopy(self.doc)
        modified["reviews"].append(modified["reviews"][0])
        with self.assertRaisesRegex(ValueError, "Repeated"):
            jpx.verify_manifest(modified)
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            rec = {"source_sha256": sha256(b"sample").hexdigest(), "byte_length": 6}
            self.assertEqual(jpx.cache_object(cache, rec, b"sample"), b"sample")
            (cache / rec["source_sha256"]).write_bytes(b"edited")
            with self.assertRaisesRegex(ValueError, "receipt"):
                jpx.cache_object(cache, rec)

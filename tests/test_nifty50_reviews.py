from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.providers import nifty50_reviews as nifty


class Nifty50ReviewTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((nifty.ROOT / nifty.FILE).read_bytes())
        nifty.verify(self.doc)

    def test_four_consecutive_reviews_include_an_observed_zero(self):
        self.assertEqual([(r["period"], r["added_count"], r["removed_count"]) for r in self.doc["reviews"]],
                         [("2025-03", 2, 2), ("2025-09", 2, 2), ("2026-03", 0, 0), ("2026-09", 1, 1)])
        q = self.doc["reviews"][2]
        self.assertEqual((q["published_date"], q["implementation_close_session"], q["effective_session"]),
                         ("2026-02-23", "2026-03-27", "2026-03-30"))
        self.assertNotIn("2025-03", nifty.visible(self.doc, "2025-02-21T21:00:00+05:30"))
        self.assertEqual(nifty.visible(self.doc, "2025-02-22T00:00:00+05:30")["2025-03"]["session_status"], "announced")
        self.assertEqual(nifty.visible(self.doc, "2026-03-30T09:14:59+05:30")["2026-03"]["session_status"], "announced")
        self.assertEqual(nifty.visible(self.doc, "2026-03-30T09:15:00+05:30")["2026-03"]["session_status"], "effective")
        self.assertFalse(nifty.visible(self.doc, "2026-12-01T12:00:00+05:30", archive_known=True))

    def test_notes_and_neighbouring_indices_do_not_contribute_symbols(self):
        page = """PRESS RELEASE
Mumbai, August 10, 2026
Replacements in indices effective from September 30, 2026 (close of September 29, 2026).
A. Replacements on account of semi-annual review of broad market indices:
1) Nifty 50
The following company is being excluded:
Sr. No.    Company Name    Symbol
1   Example Out Ltd.    OUT
The following company is being included:
Sr. No.    Company Name    Symbol
1   Example In Ltd.     IN
Note:
1. Other companies include XYZ.
2) Nifty 500
The following company is being excluded:
1   Other Ltd.   OTHER"""
        _, changes = nifty.parse_review(page, "2026-09")
        self.assertEqual(changes, {"removed": ["OUT"], "added": ["IN"]})
        with self.assertRaisesRegex(ValueError, "discontinuous"):
            nifty.parse_review(page.replace("1   Example In", "2   Example In"), "2026-09")
        with self.assertRaisesRegex(ValueError, "identity"):
            nifty.parse_review(page.replace("1) Nifty 50\n", "1) Nifty EV\n"), "2026-09")

    def test_wrong_source_duplicate_or_damaged_bytes_fail(self):
        copy = deepcopy(self.doc)
        copy["reviews"][0]["url"] = "https://example.org/wrong.pdf"
        with self.assertRaisesRegex(ValueError, "identity"):
            nifty.verify(copy)
        copy = deepcopy(self.doc)
        copy["reviews"].append(copy["reviews"][0])
        with self.assertRaisesRegex(ValueError, "repeated"):
            nifty.verify(copy)
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            digest = sha256(b"original").hexdigest()
            (folder / digest).write_bytes(b"damaged!")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                nifty.checked_raw({"source_sha256":digest, "byte_length":8}, folder)

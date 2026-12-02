from datetime import date
from decimal import Decimal
import json
import unittest

from scripts.providers import jpx_topix_composition as topix


class TopixCompositionTests(unittest.TestCase):
    def test_preliminary_file_rejects_nonsequential_or_duplicate_codes(self):
        layout = """Published on October 7, 2026
(3)Constituent Issues(As of October 30, 2026)
No.
Code
Market Division
1
1301
Prime
2
220A
Growth
"""
        published, effective, members = topix.parse_announcement(layout)
        self.assertEqual(published, date(2026, 10, 7))
        self.assertEqual(effective, date(2026, 10, 30))
        self.assertEqual(members, {"1301": "Prime", "220A": "Growth"})
        for broken in (layout.replace("\n2\n", "\n3\n"), layout.replace("220A", "1301")):
            with self.assertRaisesRegex(ValueError, "sequence"):
                topix.parse_announcement(broken)

    def test_weights_use_exact_observation_day_and_percentage_units(self):
        head = ",".join(topix.WEIGHT_COLUMNS) + "\n"
        valid = "20261030,Example,1301,Other,75.0000%,TOPIX Core30\n20261030,Test,220A,Other,25.0000%,TOPIX Mid400\n"
        self.assertEqual(topix.parse_weights((head + valid).encode(), date(2026, 10, 30)),
                         {"1301": Decimal("75.0000"), "220A": Decimal("25.0000")})
        for broken in (valid.replace("20261030", "20260930", 1), valid.replace("%", "", 1),
                       valid.replace("25.0000%", "24.0000%")):
            with self.assertRaises(ValueError):
                topix.parse_weights((head + broken).encode(), date(2026, 10, 30))

    def test_october_weights_are_unavailable_to_project_before_december_receipt(self):
        receipt = json.loads(topix.RECEIPT.read_bytes())
        self.assertIsNone(receipt["weight_first_publication_time"])
        self.assertFalse(topix.archive_available(receipt, "2026-10-30T15:30:00+09:00"))
        self.assertFalse(topix.archive_available(receipt, "2026-11-30T16:20:21+09:00"))
        self.assertFalse(topix.archive_available(receipt, "2026-12-02T17:01:52+00:00"))
        self.assertTrue(topix.archive_available(receipt, "2026-12-02T17:01:53+00:00"))

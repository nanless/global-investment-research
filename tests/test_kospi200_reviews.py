from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.providers import kospi200_reviews as krx


PAGE = """배포 즉시 배포 2026. 11. 18(수)
한국거래소(이사장)는
해당조치는’26.12.11(금)부터
반영될예정임
1. KOSPI 200 정기변경 결과
ㅇ(교체종목) 1종목편입, 1종목편출
"""
WORDS = [
    (130, 30, 178, 40, "종목코드"),
    (374, 30, 425, 40, "종목코드"),
    (65, 45, 170, 55, "예시업종999991"),
    (379, 45, 420, 55, "9999W2"),
    (450, 60, 490, 70, "999999"),
]


class Kospi200ReviewTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((krx.ROOT / krx.MANIFEST).read_bytes())

    def test_two_nonconsecutive_reviews_and_actual_source_scope(self):
        krx.verify_manifest(self.doc)
        self.assertEqual(
            [(row["period"], row["added_count"], row["removed_count"]) for row in self.doc["reviews"]],
            [("2025-06", 8, 8), ("2026-12", 11, 12)],
        )
        for row in self.doc["reviews"]:
            self.assertNotIn("added", row)
            self.assertNotIn("removed", row)
        bad = deepcopy(self.doc)
        bad["reviews"][1]["attachment"]["url"] = "https://example.org/mirror.pdf"
        with self.assertRaisesRegex(ValueError, "Unregistered"):
            krx.verify_manifest(bad)
        bad = deepcopy(self.doc)
        bad["reviews"][0]["constituents"] = ["999999"]
        with self.assertRaisesRegex(ValueError, "public KOSPI 200 review fields"):
            krx.verify_manifest(bad)
        bad = deepcopy(self.doc)
        bad["reviews"][0]["attachment"]["content"] = "raw data"
        with self.assertRaisesRegex(ValueError, "Invalid KIF receipt"):
            krx.verify_manifest(bad)

    def test_day_precision_and_archive_receipt_are_distinct_clocks(self):
        self.assertEqual(krx.visible(self.doc, "2025-05-27T23:59:59+09:00"), {})
        self.assertIn("2025-06", krx.visible(self.doc, "2025-05-28T00:00:00+09:00"))
        self.assertEqual(krx.visible(self.doc, "2026-12-03T01:20:19+09:00", archive_known=True), {})
        self.assertEqual(
            set(krx.visible(self.doc, "2026-12-03T01:20:20+09:00", archive_known=True)), {"2026-12"},
        )
        self.assertEqual(
            set(krx.visible(self.doc, "2026-12-03T01:20:22+09:00", archive_known=True)), {"2025-06", "2026-12"},
        )

    def test_future_review_is_announced_until_effective_session_open(self):
        for cutoff, status in (
            ("2026-12-03T08:30:00+09:00", "announced"),
            ("2026-12-11T08:59:59+09:00", "announced"),
            ("2026-12-11T09:00:00+09:00", "effective_by_notice"),
        ):
            row = krx.visible(self.doc, cutoff)["2026-12"]
            self.assertEqual(row["session_status"], status)

    def test_direction_parser_and_private_receipts_fail_closed(self):
        row = krx.parse_review(PAGE, WORDS)
        self.assertEqual((row["added_count"], row["removed_count"]), (1, 1))
        self.assertEqual(
            row["changes_sha256"],
            sha256(krx.canonical_bytes({"added": ["999991"], "removed": ["9999W2"]})).hexdigest(),
        )
        with self.assertRaisesRegex(ValueError, "table totals"):
            krx.parse_review(PAGE, WORDS[:-2])
        with TemporaryDirectory() as private:
            real_row = self.doc["reviews"][0]
            digest = real_row["notice"]["source_sha256"]
            (Path(private) / (digest + ".html")).write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "differs"):
                krx.verify_originals(real_row, Path(private))

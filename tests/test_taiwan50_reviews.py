from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.providers import taiwan50_reviews as tw


PAGE = f"""
<h1>{tw.TITLE}</h1><div>2026/06/05 17:00</div>
<p>富時羅素公布。相關成分股納入及刪除之變動將自2026年6月18日（星期四）交易結束後生效（亦即自2026年6月22日（星期一）起生效）。</p>
<p>富時羅素依據2026年5月25日資料審核結果如下：</p>
<b>臺灣50指數</b><span>成分股納入：</span><span>例甲(9991)</span><span>。</span>
<span>成分股刪除：</span><span>例乙(9992)。</span><span>候補名單：例丙(9993)。</span>
<b>臺灣中型100指數</b><span>成分股納入：例乙(9992)。</span><span>成分股刪除：例甲(9991)。</span>
"""


class Taiwan50ReviewTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((tw.ROOT / tw.MANIFEST).read_bytes())

    def test_two_official_periods_taipei_clocks_and_exact_directions(self):
        tw.verify_manifest(self.doc)
        self.assertEqual(
            [(row["period"], row["published_at"], row["implementation_close_session"], row["effective_session"],
              row["added_count"], row["removed_count"]) for row in self.doc["reviews"]],
            [("2026-06", "2026-06-05T17:00:00+08:00", "2026-06-18", "2026-06-22", 4, 4),
             ("2026-09", "2026-09-04T17:00:00+08:00", "2026-09-18", "2026-09-21", 1, 1)],
        )
        self.assertEqual(self.doc["market_timezone"], "Asia/Taipei")
        for key in ("constituents", "weights"):
            self.assertNotIn(key, self.doc["reviews"][0])

    def test_public_minute_and_project_receipt_are_independent(self):
        self.assertEqual(tw.visible(self.doc, "2026-06-05T08:59:59+00:00"), {})
        self.assertIn("2026-06", tw.visible(self.doc, "2026-06-05T09:00:00+00:00"))
        self.assertNotIn("2026-09", tw.visible(self.doc, "2026-09-04T16:59:59+08:00"))
        self.assertEqual(tw.visible(self.doc, "2026-12-03T02:11:06+08:00", archive_known=True), {})
        self.assertEqual(set(tw.visible(self.doc, "2026-12-03T02:11:07+08:00", archive_known=True)),
                         {"2026-06", "2026-09"})

    def test_post_close_implementation_and_next_session_are_distinct(self):
        for cutoff, period, status in (
            ("2026-06-18T15:00:00+08:00", "2026-06", "announced"),
            ("2026-06-19T15:00:00+08:00", "2026-06", "announced"),
            ("2026-06-22T08:59:59+08:00", "2026-06", "announced"),
            ("2026-06-22T09:00:00+08:00", "2026-06", "effective_by_notice"),
            ("2026-09-18T16:00:00+08:00", "2026-09", "announced"),
            ("2026-09-21T09:00:00+08:00", "2026-09", "effective_by_notice"),
        ):
            with self.subTest(cutoff=cutoff):
                self.assertEqual(tw.visible(self.doc, cutoff)[period]["session_status"], status)

    def test_parser_excludes_adjacent_index_and_candidate_list(self):
        row = tw.parse_review(PAGE.encode())
        self.assertEqual((row["added_count"], row["removed_count"]), (1, 1))
        self.assertEqual(row["changes_sha256"],
                         sha256(tw.canonical_bytes({"added": ["9991"], "removed": ["9992"]})).hexdigest())
        for invalid in (PAGE.replace("例乙(9992)。", "例乙9992。", 1),
                        PAGE.replace("例乙(9992)。", "例甲(9991)。", 1)):
            with self.assertRaises(ValueError):
                tw.parse_review(invalid.encode())

    def test_unregistered_source_extra_field_and_tampered_bytes_fail(self):
        bad = deepcopy(self.doc)
        bad["reviews"][1]["notice"]["url"] = "https://example.org/review"
        with self.assertRaisesRegex(ValueError, "Invalid source"):
            tw.verify_manifest(bad)
        bad = deepcopy(self.doc)
        bad["reviews"][1]["weights"] = []
        with self.assertRaisesRegex(ValueError, "public review fields"):
            tw.verify_manifest(bad)
        with TemporaryDirectory() as folder:
            cache = Path(folder)
            source = self.doc["reviews"][0]["notice"]
            (cache / (source["source_sha256"] + ".html")).write_bytes(b"damaged original")
            with self.assertRaisesRegex(ValueError, "private original differs"):
                tw.verify_originals(self.doc, cache)

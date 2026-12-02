import json
from pathlib import Path
import unittest

from scripts import build_site, policy_claim_review as review


ROOT = Path(__file__).resolve().parents[1]
FROZEN_CALENDAR = ROOT / "equity/state/challenger_trials/news_inputs" / (
    "0801adc6e3b254d6a76da76aefa2199065b975e8b5c828e7102f61f430fca6ef.json"
)


class PolicyClaimReviewTests(unittest.TestCase):
    def test_source_bound_correction_preserves_original_and_each_scope(self):
        calendar = json.loads(FROZEN_CALENDAR.read_bytes())
        brief = next(row for row in calendar["policy_briefs"] if row["id"] == review.BRIEF_ID)
        first_print = dict(brief)
        self.assertTrue(review.applies(brief))
        details = review.details(brief)
        self.assertEqual(len(review.CLAIMS), len({row[0] for row in review.CLAIMS}))
        for subject, status, evidence, _, url in review.CLAIMS:
            self.assertIn(subject, details)
            self.assertTrue(evidence)
            if "已核" in status:
                self.assertTrue(url.startswith("https://"))
        for name in ("迈威尔", "Credo", "MongoDB", "Okta"):
            self.assertTrue(any(name in title and "跌幅待核" in status
                                for title, status, *_ in review.CLAIMS))
        self.assertIn("归因待核", details)
        self.assertIn("概率待核", details)
        self.assertIn("首发简报", details)
        self.assertEqual(build_site._policy_brief_display(brief), review.DISPLAY)
        self.assertNotIn("重挫", review.DISPLAY["headline"])
        self.assertNotIn("水雷警报推升", review.DISPLAY["summary"])
        self.assertEqual(brief, first_print)
        revised = {**brief, "headline": "后续编辑已另行更正"}
        self.assertFalse(review.applies(revised))
        self.assertEqual(review.details(revised), "")
        self.assertEqual(build_site._policy_brief_display(revised)["headline"], revised["headline"])

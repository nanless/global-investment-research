import unittest

from scripts import edition_shadow


class EditionShadowTests(unittest.TestCase):
    def setUp(self):
        self.baseline = {market: "original" for market in edition_shadow.MARKETS}
        self.candidate = {**self.baseline, "gold": "revised"}
        self.passed = {"build_site.py": 0, "lint_site.py": 0}

    def test_candidate_that_cannot_build_has_no_market_comparison(self):
        result = edition_shadow.market_comparison(
            self.baseline, self.passed, {}, {"build_site.py": 1},
        )
        self.assertEqual(result, {"comparison_status": "not_comparable", "changed_markets": None})

    def test_a_rendered_but_invalid_candidate_has_no_market_comparison(self):
        result = edition_shadow.market_comparison(
            self.baseline, self.passed, self.candidate, {"build_site.py": 0, "lint_site.py": 1},
        )
        self.assertEqual(result, {"comparison_status": "not_comparable", "changed_markets": None})

    def test_both_site_checks_must_pass_before_comparing_valid_pages(self):
        compare = edition_shadow.market_comparison
        self.assertEqual(compare(self.baseline, self.passed, self.candidate, self.passed),
                         {"comparison_status": "compared", "changed_markets": ["gold"]})
        self.assertEqual(compare(self.baseline, self.passed, self.baseline, self.passed),
                         {"comparison_status": "compared", "changed_markets": []})

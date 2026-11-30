from pathlib import Path
import unittest

from scripts import non_equity_page as page
from scripts import non_equity_commodities as commodities

ROOT = Path(__file__).resolve().parents[1]


class NonEquityRender(unittest.TestCase):
    def test_unavailable_bank_and_institution_sources_remain_readable(self):
        data = commodities.load_verified(ROOT)
        review = data["gold_review"]
        review["institutional"] = {
            "rows": [
                {
                    "id": "gld",
                    "value": None,
                    "issue": "HTTP 429",
                    "url": "https://example.com/gld",
                }
            ],
            "tests": [],
        }
        review["retail_evidence"] = {
            "rows": [
                {
                    "name": "建行",
                    "received_at": "2026-11-30T13:00:00+00:00",
                    "issue": "HTTP 503",
                    "url": "https://example.com/bank",
                }
            ]
        }
        article = page.market_commodities(data)
        self.assertIn("HTTP 503", article)
        self.assertIn("待核", article)
        self.assertIn("https://example.com/gld", article)

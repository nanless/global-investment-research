from pathlib import Path
import unittest

from scripts import non_equity_page as page
from scripts import non_equity_commodities as commodities

ROOT = Path(__file__).resolve().parents[1]


class NonEquityRender(unittest.TestCase):
    def test_reader_opens_the_same_london_listing_and_latest_fee_document(self):
        api = "https://markets.ft.com/data/chartapi/series"
        row = {"code": "IB01", "price": {"url": "https://example.com/price"},
               "alternate": {"name": "金融时报伦敦日线", "url": api}, "nav": [],
               "fee_sources": [
                   {"as_of": "2025-12-31", "source_url": "https://example.com/expired"},
                   {"as_of": "2026-09-30", "source_url": "https://example.com/fee"},
               ]}
        html = page.fund_source_links(row)
        self.assertIn("tearsheet/historical?s=IB01:LSE:USD", html)
        self.assertIn("https://example.com/fee", html)
        self.assertNotIn("example.com/expired", html)
        self.assertNotIn("chartapi/series", html)
        self.assertEqual(row["alternate"]["url"], api)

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

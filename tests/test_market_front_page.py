from datetime import datetime
from unittest import TestCase

from scripts.site_builder import market_front_page


class MarketFrontPageTests(TestCase):
    def setUp(self):
        self.formal = "2026-12-03T21:39:00+08:00"
        self.received = "2026-12-04T16:49:58+08:00"
        self.reports = {
            "a-share": (datetime.fromisoformat(self.received),
                        "2026-12-04-afternoon-a-share.html", "收盘与次一交易日验证"),
        }
        self.tape = {
            "observed_through": self.received,
            "markets": {"a-share": {"summary": "今日正式收盘", "quotes": [{
                "label": "上证指数", "value": 3618.689, "digits": 2, "unit": "点",
                "basis": "上交所日表", "change_pct": -1.24, "observed_at": "2026-12-04",
                "asset_id": "idx_sh000001", "source_ids": ["sse"],
            }]}},
            "sources": {"sse": {"url": "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/000001?select=date,close&begin=-6"}},
        }

    def test_current_report_and_quote_present_own_dates_and_stable_routes(self):
        page = market_front_page.render({"as_of": self.formal}, self.reports, self.tape)
        self.assertNotIn("2026-12-03", page)
        self.assertEqual(page.count("<h1"), 1)
        for marker in (self.received, 'datetime="2026-12-04"', "上交所日表", "3,618.69", "-1.24%",
                       "daily/a-share-latest.html", "research/2026-12-04-afternoon-a-share.html",
                       "asset_id=idx_sh000001", "close&amp;begin"):
            self.assertIn(marker, page)

    def test_newer_official_edition_supersedes_the_quote_panel(self):
        brief = {"as_of": self.received}
        self.assertEqual(market_front_page.render(brief, {}, self.tape), "")
        formal = market_front_page.render_formal(brief)
        self.assertIn(self.received, formal)
        self.assertIn('href="#sec-latest-dailies"', formal)
        self.assertNotIn('3,618.69', formal)

    def test_older_event_is_not_promoted_to_the_current_news_panel(self):
        evidence = {"as_of": self.formal, "research_cutoff": self.received,
                    "assets": [{"id": "idx_sh000001", "market": "a-share"}]}
        record = {"markets": ["a-share"], "exposures": [{"asset_id": "idx_sh000001"}]}
        evidence["events"] = [{**record, "title": "昨日观点", "available_at": self.formal},
                              {**record, "title": "今日事件", "available_at": self.received}]
        page = market_front_page.render(evidence, self.reports, self.tape)
        self.assertIn("今日事件", page)
        self.assertNotIn("昨日观点", page)

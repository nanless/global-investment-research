from datetime import datetime
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from scripts import market_risk_cards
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

    def test_current_conditions_bind_archived_official_originals_without_mutating_ledgers(self):
        repo_root = Path(__file__).resolve().parents[1]
        equity = json.loads((repo_root / "equity/state/market_state.json").read_text(encoding="utf-8"))
        gold = json.loads((repo_root / "gold/data_snapshot.json").read_text(encoding="utf-8"))

        frozen = market_risk_cards.conditions(equity, gold)
        self.assertEqual(frozen["us10y"].reading, "5.07%")
        self.assertEqual(frozen["vix"].reading, "18.38")
        self.assertIn("2026-12-03", frozen["hkma_bal"].observation)

        live, vix_10d = market_risk_cards.current_conditions(repo_root, equity, gold)
        self.assertEqual(live["us10y"].reading, "5.01%")
        self.assertIn("2026-12-04 美国财政部官方日表", live["us10y"].observation)
        self.assertIn("par-yield-curve-rates-2026.csv", live["us10y"].source_url)
        self.assertEqual(live["vix"].reading, "21.67")
        self.assertIn("2026-12-04 Cboe 官方收盘，前一观察日 2026-12-03 收于 18.46", live["vix"].observation)
        self.assertIn("VIX_History.csv", live["vix"].source_url)
        self.assertTrue(vix_10d and vix_10d[-1]["date"] == "2026-12-04" and vix_10d[-1]["close"] == 21.67)
        self.assertEqual(live["hkma_bal"].reading, "540.36 亿港元")
        self.assertIn("2026-12-04 金管局公报收市余额", live["hkma_bal"].observation)
        self.assertIn("ms-20261204", live["hkma_bal"].source_url)

        with tempfile.TemporaryDirectory() as tmp:
            bad_root = Path(tmp)
            mat_dir = bad_root / "research" / "current-analysis" / "materials"
            mat_dir.mkdir(parents=True)
            digest = "a" * 64
            (mat_dir / f"{digest}.gz").write_bytes(b"corrupted")
            (bad_root / "research" / "current-analysis" / "2026-12-05.json").write_text(
                json.dumps({
                    "research_cutoff": "2026-12-05T17:48:00+08:00",
                    "sources": {
                        "vix": {
                            "url": "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
                            "sha256": digest,
                            "received_at": "2026-12-05T17:00:00+08:00",
                        }
                    },
                }),
                encoding="utf-8",
            )
            fallback, fallback_10d = market_risk_cards.current_conditions(bad_root, equity, gold)
            self.assertEqual(fallback["vix"].reading, frozen["vix"].reading)
            self.assertIsNone(fallback_10d)

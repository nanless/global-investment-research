"""Distinguish HKEX filing headings from a reported decision or transaction."""

from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import TestCase

from scripts.models_v2.hk_state_engine import (
    _classify_hk_news_and_events,
    extract_hk_disclosure_shocks,
    read_cas_latest,
)


ROOT = Path(__file__).resolve().parents[1] / "equity/state/edition_disclosures"
HKEX = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/"
BUYBACK = "HK_BUYBACK_CANCELLATION_WAVE"


class HongKongDisclosureTitleGatesTest(TestCase):
    def test_real_dividend_decision_date_and_explicit_buyback_tag(self):
        packet = read_cas_latest(ROOT / "2026-11-30_1800")
        shocks, log, _ = extract_hk_disclosure_shocks(packet, date(2026, 11, 30))
        dividend = next(row for row in log if row["url"] == HKEX + "1130/2026113000002_c.pdf")
        self.assertEqual(dividend["ticker"], "09888.HK")
        self.assertEqual(dividend["category"], "dividend_decision_pending")
        self.assertIsNone(dividend["node_id"])
        self.assertEqual(dividend["intensity"], 0)
        self.assertEqual(dividend["haircut_pct"], 0)
        self.assertTrue(all(shock["url"] != dividend["url"] for shock in shocks.get("09888.HK", ())))
        tagged = next(row for row in log if row["url"] == HKEX + "1130/2026113000648_c.pdf")
        self.assertEqual(tagged["category"], "next_day_disclosure_buyback")
        self.assertEqual(tagged["node_id"], BUYBACK)
        self.assertEqual(tagged["intensity"], 0)
        self.assertEqual(shocks, {})
        archived, _, _ = extract_hk_disclosure_shocks(packet, date(2026, 11, 30), legacy_title_volatility=True)
        original = next(shock for shock in archived[tagged["ticker"]] if shock["url"] == tagged["url"])
        self.assertEqual(original["intensity"], 0.40)
        self.assertTrue(original["vol_only"])

    def test_real_untagged_next_day_reports_never_imply_repurchase(self):
        packet = read_cas_latest(ROOT / "2026-12-02_1800")
        shocks, log, _ = extract_hk_disclosure_shocks(packet, date(2026, 12, 2))
        pending = [row for row in log if row["title"] == "翌日披露報表"]
        self.assertTrue({"00005.HK", "01810.HK"} <= {row["ticker"] for row in pending})
        for row in pending:
            self.assertEqual(row["category"], "share_capital_change_unverified")
            self.assertIsNone(row["node_id"])
            self.assertEqual(row["intensity"], 0)
            self.assertEqual(row["haircut_pct"], 0)
            self.assertTrue(all(shock["url"] != row["url"] for shock in shocks.get(row["ticker"], ())))

    def test_dividend_approval_has_a_different_status_from_a_notice(self):
        def filing(title):
            return {"title": title, "at": "2026-12-11T10:00:00+08:00"}

        rows = [{"key": "hk-stock:09888.HK", "documents": [
            filing("有關首次現金股息的董事會會議日期"),
            filing("有關末期股息的董事會會議召開日期"),
            filing("建議派發末期股息（須股東大會批准）"),
            filing("董事會尚未決定派發末期股息"),
            filing("董事會決議不派發末期股息"),
            filing("董事會議決不就截至二零二六年六月三十日止年度宣派任何末期股息"),
            filing("董事會批准派發首次現金股息"),
            filing("股東周年大會已批准董事會建議派發末期股息"),
            filing("翌日披露報表（並無股份購回）"),
        ]}]
        shocks, log, _ = extract_hk_disclosure_shocks({"rows": rows}, date(2026, 12, 11))
        self.assertEqual([item["category"] for item in log], [
            "dividend_decision_pending", "dividend_decision_pending", "dividend_decision_pending",
            "dividend_decision_pending", "dividend_no_distribution", "dividend_no_distribution",
            "maiden_or_special_dividend", "dividend_update", "share_capital_change_unverified",
        ])
        self.assertEqual(shocks, {})
        self.assertEqual([item["intensity"] for item in log], [0] * len(log))

    def test_hsbc_cancellation_headline_cannot_trigger_market_shock_even_after_receipt(self):
        received = datetime.fromisoformat("2026-12-02T19:00:08.501216+00:00")
        policy = {"event_records": [{
            "event_id": "test-hsbc-20261202-buyback",
            "revision": 1,
            "status": "confirmed",
            "source_kind": "exchange",
            "source_url": HKEX + "1202/2026120201102_c.pdf",
            "headline": "汇丰已执行股份购回并注销",
            "summary": "港交所报表载明上一批600,000股已在2026年12月1日注销。",
            "published_at": "2026-12-02T16:56:00+08:00",
            "received_at": received.isoformat(),
            "affected_markets": ["hk_stock"],
            "region": "HK",
        }]}
        early, _, _ = _classify_hk_news_and_events(
            policy, date(2026, 12, 3), cutoff=(received - timedelta(microseconds=1)).isoformat(),
        )
        known, _, _ = _classify_hk_news_and_events(policy, date(2026, 12, 3), cutoff=received.isoformat())

        def matched(shocks):
            return [row for row in shocks if row["source_id"] == "test-hsbc-20261202-buyback"]

        self.assertFalse(matched(early))
        self.assertFalse(matched(known))

"""Regression tests for stock card prices, earnings periods and distribution eligibility."""

import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import screener_facts


class StockCardFacts(unittest.TestCase):
    def test_adjusted_candle_is_not_the_cash_close_and_cannot_supply_change(self):
        card = dict(market="us-stock", code="CCJ", price_num=63.80, price_updated_at="2026-11-27",
                    anchor_low=52, anchor_high=56, pe_num=40, div_pct=7, dossier={}, color="b")
        row = dict(goal="2026-11-27", current=63.97, currency="USD", annual_eps=None,
                   fiscal_pe=None, pe_status="未核年报每股收益")
        screener_facts.apply([card], {"us-stock:CCJ": row}, {}, "")
        self.assertEqual(card["price"], "63.97 美元")
        self.assertIn("63.80", card["price_source"])
        self.assertEqual(card["anchor_gap_pct"], 18.5)
        self.assertIsNone(card["pe_num"])
        self.assertIsNone(card["div_pct"])
        row.update(current=66, goal="2026-11-30", fiscal_pe=11)
        screener_facts.apply([card], {"us-stock:CCJ": row}, {}, "")
        self.assertIsNone(card["pe_num"])
        self.assertEqual(card["research_benchmark"], "")

    def test_future_valuation_capture_is_withheld(self):
        with patch.object(screener_facts.equity_valuation_check, "read_snapshot",
                          return_value={"captured_at": "2026-11-30T20:30:00+08:00"}):
            inputs = screener_facts.read_inputs(Path("."), "2026-11-30_1800", "2026-11-30T19:00:00+08:00")
        self.assertEqual(inputs, ({}, {}, ""))

    def test_midea_change_compares_ex_date_reference_and_two_actual_closes(self):
        card = dict(market="a-share", code="000333", price_num=92.58, price="92.58 元 (+0.08%)",
                    price_updated_at="2026-11-30", color="y", dossier={})
        row = dict(goal="2026-11-30", current=92.58, yahoo_closes={"2026-11-27": 92.99}, annual_eps=None,
                   fiscal_pe=None, pe_status="未核年报每股收益")
        screener_facts.apply([card], {"a-share:000333": row}, {}, "")
        self.assertIn("除息参考口径", card["price"])
        self.assertIn("-0.44%", card["price_note"])
        self.assertIn("hkexnews.hk", card["issuer_quote_source"])

    def test_annual_price_and_peer_study_must_share_the_price_date(self):
        card = dict(market="us-stock", code="AAPL", price_num=358.54, price_updated_at="2026-11-27",
                    color="r", dossier={"bear_case": "估值均值回归至 25x–26x"})
        row = dict(goal="2026-11-27", current=358.54, currency="USD",
                   annual_eps=dict(period_end="2026-09-26", source_url="https://www.sec.gov/", value=8.98),
                   fiscal_pe=358.54 / 8.98, pe_status="已按全年稀释收益复算")
        study = dict(price_day="2026-11-26", assessment={"summary": "上一日比较"}, benchmark="市场")
        screener_facts.apply([card], {"us-stock:AAPL": row}, {"us-stock:AAPL": study}, "旧公告区间")
        self.assertIn("39.93 倍", card["valuation"])
        self.assertIn("2026-09-26", card["valuation"])
        self.assertIn("233.48", card["scenario_note"])
        self.assertEqual(card["disclosure_window"], "")
        self.assertNotEqual(card["summary"], study["assessment"]["summary"])

    def test_dividend_filter_uses_matching_share_class_close_date_and_period(self):
        cards = [dict(market=m, code=c, price_updated_at="2026-11-30", div_pct=9.9, ah_pct=-82)
                 for m, c in (("a-share", "600000"), ("hk-stock", "06000.HK"), ("us-stock", "600000"))]
        pair = dict(a_code="600000", h_code="06000.HK", quote_date="2026-11-30", ah_premium_pct=5,
                    a_div_pct=4.1, h_div_pct=5.4, dividend_period="2025-01-01 至 2025-12-31",
                    dividend_sources={"a": ["A股分派公告"], "h": ["H股分派公告"]}, h_not_eligible=True)
        screener_facts.apply_distributions(cards, [pair])
        self.assertEqual([c["div_pct"] for c in cards], [4.1, None, None])
        self.assertEqual([c["ah_pct"] for c in cards], [5, 5, None])
        for period in ("2025-01-01 至 2026-12-31", "2025-07-01 至 2025-12-31"):
            screener_facts.apply_distributions(cards, [dict(pair, dividend_period=period)])
            self.assertIsNone(cards[0]["div_pct"])
            self.assertIn(period, cards[0]["div_label"])
        screener_facts.apply_distributions(cards, [dict(pair, quote_date="2026-11-27")])
        self.assertFalse(any(c["div_label"] or c["ah_pct"] is not None for c in cards))

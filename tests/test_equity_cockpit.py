from copy import deepcopy
from pathlib import Path
import unittest

from scripts import equity_cockpit as cards


class EquityMarketCards(unittest.TestCase):
    def test_fund_basis_requires_same_date_currency_and_checked_close(self):
        row = {"day": "2026-11-30", "close": 1.763, "nav": 1.7748, "last_nav_date": "2026-11-30",
               "deviation_pct": -0.665, "currency": "CNY", "quality": "双渠道收盘相符"}
        self.assertIn("折价 0.66%", cards.fund_comparison(row))
        for changes in ({"nav": None}, {"deviation_pct": None}, {"last_nav_date": "2026-11-27"},
                        {"quality": "单源"}, {"currency": "USD"}):
            self.assertNotIn("0.66%", cards.fund_comparison({**row, **changes}))
        self.assertIn("折溢价待核", cards.fund_comparison({**row, "last_nav_date": "2026-11-27"}))

    def test_industry_coverage_belongs_to_the_same_edition_and_market_date(self):
        state = {"edition_id": "2026-11-30_1800", "as_of_cst": "2026-11-30T22:01:00+08:00"}
        obs = {**state, "markets": {"us_stock": {"dispersion": {"up": 8, "covered": 11},
               "expected_date": "2026-11-27", "observation_date": "2026-11-27"}}}
        self.assertIn("ETF 的净值，11 个有可比数据，8 个上涨", cards.market_breadth(obs, state, "us_stock"))
        changed = deepcopy(obs)
        changed["markets"]["us_stock"]["observation_date"] = "2026-11-25"
        for other in (changed, {**obs, "edition_id": "2026-11-30_1130"}, {}, None):
            self.assertIn("待核", cards.market_breadth(other, state, "us_stock"))
        self.assertIn("待核", cards.market_breadth(obs, state, "hk_stock"))
        for incomplete in ({"covered": 11}, {"covered": 11, "up": 12}):
            changed = deepcopy(obs)
            changed["markets"]["us_stock"]["dispersion"] = incomplete
            self.assertIn("待核", cards.market_breadth(changed, state, "us_stock"))

    def test_fund_packet_received_after_cutoff_is_unavailable(self):
        root = Path(__file__).resolve().parents[1]
        state = {"edition_id": "2026-11-30_1800", "as_of_cst": "2026-11-30T17:55:00+08:00"}
        self.assertEqual(cards.fund_observations(root, state), {})
        packet = cards.fund_observations(root, {**state, "as_of_cst": "2026-11-30T22:01:00+08:00"})
        self.assertIn("折溢价待核", cards.fund_comparison(packet["159561"]))
        self.assertIn("折价 0.66%", cards.fund_comparison(packet["513800"]))

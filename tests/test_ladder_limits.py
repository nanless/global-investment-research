"""Reader guidance must respect the edition's limits without rewriting research."""
from copy import deepcopy
import unittest

from scripts.site_builder import dual_track_panel as panel


def _market(cap, left, right=0, **extra):
    return {
        "total_cap_pct": cap,
        "left_budget_pct": left,
        "right_budget_pct": right,
        "deep_pit_ladder": [
            {"stage": "加倍区", "trigger": "估值 < 参考线", "active": i == 2,
             "action": "加至 45%–50%" if i == 2 else "解锁进攻仓"}
            for i in range(1, 4)
        ],
        **extra,
    }


class LadderLimitTests(unittest.TestCase):
    def test_ladder_preserves_triggers_and_separate_account_caps(self):
        data = {"core_markets": {
            "a_share": _market(38, 26),
            "hk_stock": _market(35, 30, onshore_connect_cap_pct=25),
            "us_stock": _market(23, 0),
        }}
        before = deepcopy(data)
        html = panel.render_home_dual_track_radar(data)
        self.assertEqual(data, before)
        self.assertEqual(html.count("估值 &lt; 参考线"), 9)
        self.assertEqual(html.count("已触发 · 二档"), 3)
        self.assertEqual(html.count("仅触发重评"), 3)
        self.assertIn("本期权益上限 38%", html)
        self.assertIn("离岸 35%、港股通 25%，两者不相加", html)
        self.assertIn("离岸左侧预算仍为 30%", html)
        self.assertIn("本期权益上限 23%", html)
        self.assertNotIn("加至 45%", html)
        self.assertNotIn("解锁进攻仓", html)
        hk = data["core_markets"]["hk_stock"]
        hk.update(total_cap_pct=18.5, left_budget_pct=15, onshore_connect_cap_pct=0)
        self.assertIn("离岸 18.5%、港股通 0%", panel.render_home_dual_track_radar(data))
        del hk["onshore_connect_cap_pct"]
        self.assertIn("港股通 待核", panel.render_home_dual_track_radar(data))

    def test_track_a_gives_exact_cap_and_only_low_fee_domestic_products(self):
        gold = _market(3.27, 3.27, mode="left_base_only", action_zh="低费 518880/159934")
        funds = {
            code: dict(code=code, asset_class="gold", gold_sub_type="physical",
                       left_tier="strong_dip", left_badge="底仓≤3.3%")
            for code in ("518660", "518850", "518880", "159934", "GLDM")
        }
        data = {"core_markets": {"gold": gold}, "etfs": funds,
                "highlights": {"top_left_etfs": list(funds.values())},
                "commodities": [{"id": "cmd_XAU", "vehicle_note": "低费 518880/159934"}]}
        before = deepcopy(data)
        html = panel.render_home_dual_track_radar(data)
        view = panel.build_compact_etf_dual_track(data)
        self.assertEqual(data, before)
        self.assertNotIn("加倍区", html)
        self.assertNotIn("低费 518880/159934", html)
        self.assertNotIn("3.3%", html)
        self.assertIn("Track A 上限仍为 3.27%", html)
        self.assertIn("518880 / 159934 仅作流动性对照", html)
        self.assertIn("左侧观察 ETF (2)", html)
        self.assertNotIn("左侧低吸ETF", html)
        for code in ("518660", "518850"):
            self.assertIn("3.27%", view[code]["left_badge"])
            self.assertIn("etfs.html#q=" + code, html)
        for code in ("518880", "159934", "GLDM"):
            self.assertEqual(view[code]["left_tier"], "watch_wait")
            self.assertNotIn("etfs.html#q=" + code, html)
        gold["hard_halted"] = True
        self.assertNotIn("分三批", panel.render_home_dual_track_radar(data))
        self.assertEqual(panel.build_compact_etf_dual_track(data)["518660"]["left_tier"], "watch_wait")

    def test_qdii_exchange_codes_are_separate_from_off_exchange_shares(self):
        old = "支付宝场外低费分批定投东证(513800)/德国(159561)"
        data = {"core_markets": {"non_us_global": {"action_zh": old}},
                "channels": {"qdii_mrf": {"dual_badge": "QDII", "left_role_zh": old}}}
        for html in (panel.render_market_card_dual_track_strip(data, "non_us_global"),
                     panel.render_home_dual_track_radar(data),
                     panel.render_channel_card_dual_track_badge(data, "qdii_mrf"),
                     panel.render_channel_dual_track_banner(data, "qdii_mrf")):
            self.assertNotIn(old, html)
            self.assertIn("东证 513800 和德国 159561 是境内场内 ETF", html)

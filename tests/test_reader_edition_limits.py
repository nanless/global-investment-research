"""Reader and lab publication boundaries for edition-specific fund and wallet data."""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build_site, gold_reader_review, screener_facts


class ReaderEditionLimitsTests(unittest.TestCase):
    def test_gold_channel_and_filter_only_include_eligible_low_fee_funds(self):
        signals = {"gold_sub_type": "physical", "left_tier": "strong_dip", "hard_block": False}
        rows = [
            {"code": code, "fee_num": fee, "gold_locked": True, "asset_class": "gold",
             "channel": "境内场内", "market": "multi-asset", "name": code, "dual_track": signals}
            for code, fee in (("518660", .2), ("518850", .2), ("518880", .6), ("159934", .6), ("GLDM", .1))
        ]
        for channel in ("commodity_etfs", {"id": "commodity_etfs", "related_etf_codes": ["518880", "159934"]}):
            selected = build_site._match_related_etfs_for_channel(channel, {"etfs": rows}, gold_left_codes=("518660", "518850"))
            self.assertEqual([row["code"] for row in selected], ["518660", "518850"])
            self.assertFalse(build_site._match_related_etfs_for_channel(channel, {"etfs": rows}))
        for row in rows:
            self.assertEqual("低费实物金" in build_site._render_etf_role_pill_block(row),
                             row["code"] in ("518660", "518850"))
        for bad in ({"fee_num": None}, {"fee_num": .6}, {"lookthrough_ter_pct": .4}, {"fee_num": True}):
            item = {**rows[0], **bad}
            build_site._attach_etf_dual_track(item, signals)
            self.assertNotIn("dual_track", item)
        self.assertFalse(build_site._is_etf_physical_gold_left_open(
            {**rows[0], "dual_track": {**signals, "hard_block": True}}))

    def test_track_b_rules_and_track_a_symbols_are_distinct_in_both_profiles(self):
        auth = {"mode": "left_base_only", "left_authorized": True, "left_cap_pct": 3.27,
                "right_authorized": False, "hard_halted": False}
        report = {"dual_track_signals": {"gold_authorization": auth}}
        auth["left_eligible_codes"] = ["518660", "518850"]
        report = build_site._reader_gold_report(report, {"left_codes": auth["left_eligible_codes"],
            "left_cap_pct": 3.27, "right_cap_pct": 0.0, "right_locked": True, "hard_halted": False})
        for profile in ("reader", "lab"):
            unavailable = build_site.build_guide_page({}, {}, {}, {}, realtime_eval=report, site_profile=profile)
            self.assertNotIn("3.27%", unavailable)
            with patch.object(build_site, "_edition_gold_authorization", return_value=auth):
                guide = build_site.build_guide_page({"edition_id": "2026-12-15_1800"}, {}, {}, {},
                                                    realtime_eval=report, site_profile=profile)
            etfs = build_site.build_etfs_page({}, realtime_eval=report, site_profile=profile)
            for page in (guide, etfs):
                self.assertIn("518660/518850", page)
                self.assertNotIn("518660/518880", page)
                self.assertIn("3.27%", page)
            self.assertIn("黄金右侧加仓的四项条件", guide)
        summary = gold_reader_review.render_gold_rule_summary("2026-12-15_1800")
        self.assertIn("左侧实物底仓", summary)
        self.assertNotIn("第一批新增仓位", summary)

    def test_zero_qdii_eligibility_does_not_establish_session_or_quote_availability(self):
        text = "本班 0 只基金通过场内交易和折溢价核对。"
        row = {"summary_zh": text, "score_available": False}
        for paired in (True, False):
            data = {"as_of_date": "2026-12-15", "qdii_channel_comparison": [{"paired_iopv_available": paired}]}
            for hour in ("07:30", "19:10"):
                state = {"as_of_cst": f"2026-12-15T{hour}:00+08:00"}
                self.assertEqual(build_site._resolve_channel_summary_text(
                    "qdii_mrf", row, eq_state=state, channels_data=data), text)

    def test_trade_volume_cannot_rule_out_intraday_halts(self):
        execution = screener_facts.fund_execution_status
        for status, expected in (("open_confirmed", "不能据此排除盘中临停"), ("suspension_recorded", "有停牌安排")):
            row = {"code": "159509", "channel": "境内QDII", "asset_class": "equity"}
            secondary = {"status": status, "session_date": "2026-12-15"}
            with patch.object(execution, "resolve", return_value={execution.SECONDARY: secondary}):
                screener_facts.apply_fund_ratings([row], {}, "2026-12-15T19:10:00+08:00",
                                                 gold_locked=False, root=Path("."))
            self.assertIn(expected, row["execution_note"])
            self.assertNotIn("未见停牌公告", row["execution_note"])
            self.assertEqual(row["fund_assessment"]["execution"]["secondary"]["detail"], row["execution_note"])

    def test_wallet_prices_one_lot_only_with_current_closed_quote(self):
        state = {"edition_id": "2026-12-15_1800", "as_of_cst": "2026-12-15T19:10:00+08:00"}
        row = {"id": "etf_518660", "code": "518660", "latest_close": 7.595, "currency": "CNY",
               "latest_date": "2026-12-15", "stale": False}
        for replacement in ({}, {"stale": True}, {"currency": "USD"}, {"code": "518880"},
                            {"latest_date": "2026-12-16"}, {"latest_close": 0}):
            manifest = {"edition_id": state["edition_id"], "catalog": [{**row, **replacement}]}
            page = build_site._render_wallet_calculator({}, state, manifest,
                realtime_eval={"reader_gold_policy": {"left_codes": ["518660"]}})
            self.assertIn('data-wcalc-gold-held="1"', page)
            self.assertIn("含已有黄金", page)
            config = json.loads(re.search(r'id="wallet-calc-data" type="application/json">(.*?)</script>', page)[1])
            self.assertEqual(config["gold_lot_rmb"], None if replacement else 759.5)
            self.assertEqual(config["gold_quote_date"], None if replacement else "2026-12-15")

    def test_one_edition_policy_controls_wallet_channels_and_fund_cards(self):
        state = {"edition_id": "2026-12-15_1800_r2", "as_of_cst": "2026-12-15T22:08:00+08:00"}
        codes = ["518660", "518850"]
        auth = dict(mode="left_base_only", left_authorized=True, right_authorized=False,
                    left_cap_pct=3.27, hard_halted=False, left_eligible_codes=codes)
        tracks = {code: dict(code=code, gold_sub_type="physical", hard_block=False,
                             left_tier="strong_dip") for code in codes}
        report = {"dual_track_signals": {"gold_authorization": dict(auth, left_cap_pct=5),
            "core_markets": {"gold": dict(mode="left_base_only", left_budget_pct=5)}, "etfs": tracks}}
        funds = {"etfs": [dict(code=code, gold_locked=True, fee_num=0.2) for code in codes]}
        quotes = {"edition_id": state["edition_id"], "catalog": [
            dict(id="etf_" + code, code=code, latest_close=price, currency="CNY",
                 latest_date="2026-12-15", stale=False) for code, price in zip(codes, [7.595, 7.65])]}
        with patch.object(build_site, "_edition_gold_authorization", return_value=auth):
            for blocked in [(), ("518660",), tuple(codes)]:
                for code, row in tracks.items():
                    row["hard_block"] = code in blocked
                policy = build_site._reader_gold_policy(report, funds, {}, state)
                display = build_site._reader_gold_report(report, policy)
                self.assertEqual(policy["expires_at"], "2026-12-16T00:00:00+08:00")
                expected = [code for code in codes if code not in blocked]
                self.assertEqual(policy["left_codes"], expected)
                config = build_site._render_wallet_calculator({}, state, quotes, realtime_eval=display)
                cfg = json.loads(re.search(r'id="wallet-calc-data" type="application/json">(.*?)</script>', config)[1])
                self.assertEqual(cfg["gold_codes"], expected)
                self.assertEqual(cfg["gold_cap_pct"], 3.27 if expected else 0)
                self.assertEqual(cfg["gold_lot_rmb"], [759.5, 765, None][len(blocked)])
                lookup = build_site.dual_track_panel.build_compact_etf_dual_track(display["dual_track_signals"])
                self.assertEqual([code for code in codes if lookup[code]["action_authorized"]], expected)
                selected = build_site._match_related_etfs_for_channel("commodity_etfs", funds,
                    gold_left_codes=build_site._gold_left_codes(display))
                self.assertEqual([row["code"] for row in selected], expected)
                self.assertEqual(report["dual_track_signals"]["gold_authorization"]["left_cap_pct"], 5)
            tracks["518660"]["hard_block"] = False
            funds["etfs"][0]["risk_flags"] = ["fee_basis_disputed"]
            self.assertEqual(build_site._reader_gold_policy(report, funds, {}, state)["left_cap_pct"], 0)
            self.assertEqual(build_site._edition_gold_caps({}, state, {}), (0, 0))

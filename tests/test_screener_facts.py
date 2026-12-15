"""Regression tests for stock card prices, earnings periods and distribution eligibility."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import screener_facts
from scripts.edition_inventory import DIR, read_packet


CUTOFF = "2026-12-02T18:33:00+08:00"
ROOT = Path(__file__).resolve().parents[1]


class StockCardFacts(unittest.TestCase):
    def test_adjusted_candle_is_not_the_cash_close_and_cannot_supply_change(self):
        card = dict(market="us-stock", code="CCJ", price_num=63.80, price_updated_at="2026-11-27",
                    anchor_low=52, anchor_high=56, pe_num=40, div_pct=7, dossier={}, color="b")
        row = dict(goal="2026-11-27", current=63.97, currency="USD", annual_eps=None,
                   fiscal_pe=None, pe_status="未核年报每股收益")
        screener_facts.apply([card], {"us-stock:CCJ": row}, {}, "")
        self.assertEqual(card["price"], "63.97 美元")
        self.assertIn("63.80", card["price_source"])
        self.assertIsNone(card["anchor_gap_pct"])
        self.assertEqual(card["rating_status"], "pending")
        self.assertEqual(card["action_label"], "评级暂待核验")
        self.assertIsNone(card["pe_num"])
        self.assertIsNone(card["div_pct"])
        row.update(current=66, goal="2026-11-30", fiscal_pe=11)
        screener_facts.apply([card], {"us-stock:CCJ": row}, {}, "")
        self.assertIsNone(card["pe_num"])
        self.assertEqual(card["research_benchmark"], "")

    def test_future_valuation_capture_is_withheld(self):
        with TemporaryDirectory() as directory, patch.object(
            screener_facts.equity_valuation_check, "read_snapshot",
            return_value={"captured_at": "2026-11-30T20:30:00+08:00"},
        ):
            inputs = screener_facts.read_inputs(Path(directory), "2026-11-30_1800", "2026-11-30T19:00:00+08:00")
        self.assertEqual(inputs, ({}, {}, ""))

    def test_latest_retained_valuation_is_selected_only_after_its_receipt(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / screener_facts.equity_valuation_check.DIR
            folder.mkdir(parents=True)
            for stamp, expected in (("18:10:00", "early"), ("18:22:00", "latest"), ("18:34:00", "late")):
                payload = json.dumps({"captured_at": f"2026-12-02T{stamp}+08:00", "id": expected}).encode()
                digest = sha256(payload).hexdigest()
                (folder / f"{digest}.json").write_bytes(payload)
                (folder / "latest.json").write_text(json.dumps({"sha256": digest}))
            self.assertEqual(screener_facts._valuation_at(root, datetime.fromisoformat(CUTOFF))["id"], "latest")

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
        self.assertEqual(card["scenario_note"], "")
        self.assertEqual(card["disclosure_window"], "")
        self.assertNotEqual(card["summary"], study["assessment"]["summary"])

    def test_rating_excludes_stale_peers_and_discards_static_labels(self):
        cards = [dict(market="a-share", code=code, sector="银行", price_num=10, price_updated_at=day,
                      color="r", action_label="不实旧评级", dossier={"action_etf": "不实旧配售"})
                 for code, day in (("1", "2026-12-02"), ("2", "2026-12-02"), ("3", "2026-12-02"),
                                   ("4", "2026-12-02"), ("5", "2026-12-01"))]
        rows = {}
        for card, pe in zip(cards, (8, 11, 11, 14, 1)):
            rows[f'a-share:{card["code"]}'] = dict(
                goal="2026-12-02", current=10, currency="CNY", price_status="双源相符", fiscal_pe=pe,
                pe_status="已按全年稀释收益复算", annual_eps={"source_url": "https://example.org/filing.pdf",
                                                       "period_end": "2025-12-31"},
            )
        disclosures = {"a-share:1": {"status": "checked", "documents": [{"title": "测试公告"}]}}
        screener_facts.apply(cards, rows, disclosures, "本班核查窗口")
        self.assertEqual([card["rating_status"] for card in cards], ["lower", "near", "near", "higher", "pending"])
        self.assertIn("同行 3 家", cards[0]["rating_detail"])
        self.assertIn("检出 1 份公告", cards[0]["disclosure_summary"])
        self.assertEqual(cards[1]["disclosure_status"], "pending")
        self.assertNotIn("不实旧", json.dumps([card["summary"] for card in cards], ensure_ascii=False))
        rows["a-share:4"]["pe_status"] = "按股本调整估算"
        screener_facts.apply(cards, rows, disclosures, "本班核查窗口")
        self.assertEqual(cards[0]["rating_status"], "pending")

    def test_disclosure_availability_is_bound_to_actual_capture(self):
        quote_cutoff = "2026-12-02T18:33:00+08:00"
        packet = {"window_start": "2026-12-01T18:00:00+08:00", "window_end": "2026-12-02T18:00:00+08:00",
                  "captured_at": "2026-12-02T18:33:00.000001+08:00",
                  "rows": [{"key": "a-share:000333", "status": "checked", "documents": []}]}
        revision = {**packet, "rows": [{"key": "a-share:000333", "status": "checked", "documents": [{"title": "补查样本"}]}]}

        def receipt(folder, *, pointer):
            return revision if pointer == "revision.json" else packet

        with TemporaryDirectory() as directory, patch.object(screener_facts.edition_disclosures, "read", side_effect=receipt):
            self.assertEqual(screener_facts.read_inputs(Path(directory), "2026-12-02_1800", quote_cutoff)[1:], ({}, ""))
            packet["captured_at"] = "2026-12-02T18:30:00+08:00"
            _, disclosures, window = screener_facts.read_inputs(Path(directory), "2026-12-02_1800", quote_cutoff)
            self.assertEqual(disclosures["a-share:000333"]["documents"], [])
            revision["captured_at"] = quote_cutoff
            _, disclosures, _ = screener_facts.read_inputs(Path(directory), "2026-12-02_1800", quote_cutoff)
        self.assertEqual(disclosures["a-share:000333"]["status"], "checked")
        self.assertEqual(disclosures["a-share:000333"]["documents"][0]["title"], "补查样本")
        self.assertIn("12-02 18:00", window)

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


class FundCardFacts(unittest.TestCase):
    def test_verified_nav_rates_only_the_latest_session(self):
        packet = read_packet(ROOT / DIR / "2026-12-02_1800")
        quote = next(row for row in packet["rows"] if row["code"] == "SGOV")
        card = {**quote, "action_role": "不实旧角色", "premium_note": "不实旧溢价", "premium_status": "high_risk"}
        inventory = {"SGOV": {**quote, "deviation_pct": 40}}
        screener_facts.apply_fund_ratings([card], inventory, CUTOFF, gold_locked=True)
        self.assertEqual((card["rating_status"], card["premium_status"], card["rating_day"]),
                         ("discount", "normal", "2026-12-01"))
        self.assertEqual(card["rating_premium_pct"], -0.01)
        self.assertTrue(any("ishares.com" in source for source in card["rating_sources"]))
        self.assertNotIn("不实旧", card["action_role"] + card["premium_note"])
        for changed in ({"quote_received_at": "2026-12-02T18:33:00.000001+08:00"}, {"nav_sources": []},
                        {"currency": "HKD"}, {"code": "TLT"}):
            with self.subTest(changed=changed):
                screener_facts.apply_fund_ratings([card], {"SGOV": {**quote, **changed}}, CUTOFF, gold_locked=True)
                self.assertEqual((card["rating_status"], card["premium_status"]), ("pending", "watch"))
                self.assertEqual(card["rating_sources"], [])
        later = "2026-12-03T18:33:00+08:00"
        screener_facts.apply_fund_ratings([card], inventory, later, gold_locked=True)
        self.assertEqual((card["rating_status"], card["rating_day"]), ("pending", ""))

    def test_gold_and_current_official_halt_are_separate_from_ratings(self):
        code = "518680"
        card = {"code": code, "asset_class": "gold", "channel": "境内场内", "premium_status": "high_risk"}
        observation = {"day": "2026-12-02", "currency": "CNY", "close": 1.03, "nav": 1, "premium_pct": 3.0,
                       "evidence": {"close_receipts": [], "comparison_receipts": []}}
        with patch.object(screener_facts, "validated_premium_observation", return_value=observation):
            screener_facts.apply_fund_ratings([card], {code: card.copy()}, CUTOFF, gold_locked=True)
        self.assertEqual((card["rating_status"], card["execution_status"], card["premium_status"]),
                         ("premium", "gold_locked", "high_risk"))
        observation["close"] = 1.02
        with patch.object(screener_facts, "validated_premium_observation", return_value=observation):
            screener_facts.apply_fund_ratings([card], {code: card.copy()}, CUTOFF, gold_locked=True)
        self.assertEqual(card["premium_status"], "high_risk")
        observation["close"] = 1.0199
        with patch.object(screener_facts, "validated_premium_observation", return_value=observation):
            screener_facts.apply_fund_ratings([card], {code: card.copy()}, CUTOFF, gold_locked=True)
        self.assertEqual(card["premium_status"], "normal")
        source = "https://www.sse.com.cn/disclosure/announcement/general/c/c_20261202_12345678.shtml"
        resolved = {screener_facts.fund_execution_status.SECONDARY: {"status": "suspension_recorded", "session_date": "2026-12-02",
                                                                   "source": {"url": source}}}
        with patch.object(screener_facts.fund_execution_status, "resolve", return_value=resolved):
            screener_facts.apply_fund_ratings([card], {}, CUTOFF, gold_locked=False, root=ROOT)
        self.assertEqual((card["rating_status"], card["execution_status"]), ("pending", "suspension_recorded"))
        self.assertEqual(card["execution_source_url"], source)

    def test_ah_paired_flag_disclosure_dedup_and_gold_etf_lock_role(self):
        from scripts import market_risk_cards

        # 1. ah_paired distinguishes A/H paired vs single-market stocks while preserving div_label == ""
        cards = [
            dict(market="a-share", code="600036", price_updated_at="2026-12-04"),
            dict(market="a-share", code="600519", price_updated_at="2026-12-04"),
        ]
        pair = dict(a_code="600036", h_code="03968.HK", quote_date="2026-12-03", ah_premium_pct=None,
                    a_div_pct=None, h_div_pct=None, dividend_period="", dividend_sources={})
        screener_facts.apply_distributions(cards, [pair])
        self.assertTrue(cards[0]["ah_paired"])
        self.assertFalse(cards[1]["ah_paired"])
        self.assertEqual((cards[0]["div_label"], cards[1]["div_label"]), ("", ""))

        # 2. Stock summary does not duplicate pending disclosure notice already in disclosure_summary
        st_card = dict(market="a-share", code="600519", price_num=1500.0, price_updated_at="2026-12-04",
                       color="y", dossier={})
        screener_facts.apply([st_card], {}, {}, "")
        self.assertEqual(st_card["disclosure_status"], "pending")
        self.assertNotIn("本期公司公告覆盖待核", st_card["summary"])

        # 3. Gold ETF action_role reflects red-light lock and pending ETF rating_detail cites latest official reference
        gold_etf = {"code": "518880", "asset_class": "gold", "channel": "境内场内", "currency": "CNY"}
        inv = {"518880": {"code": "518880", "asset_class": "gold", "channel": "境内场内", "currency": "CNY"}}
        ref_nav = {"day": "2026-12-03", "nav": 6.08, "currency": "CNY"}
        with patch.object(screener_facts.fund_observations, "latest_official_reference", return_value=ref_nav):
            screener_facts.apply_fund_ratings([gold_etf], inv, "2026-12-04T18:00:00+08:00", gold_locked=True)
        self.assertEqual(gold_etf["action_role"], "红灯锁 · 新仓0%")
        self.assertIn("2026-12-03", gold_etf["rating_detail"])

        # 4. US 10Y risk card recovers exact Treasury observation date when matching gold snapshot us10y_pct
        gold = json.loads((ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        ms = json.loads((ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        conds = market_risk_cards.conditions(ms, gold)
        self.assertFalse(any("日期待核 美国日线" in str(c) for c in conds))


if __name__ == "__main__":
    unittest.main()

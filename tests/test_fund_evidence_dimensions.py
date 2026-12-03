from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import unittest

from scripts import edition_inventory, fund_observations, non_equity_funds, screener_facts
from scripts.models_v2.etf_inventory_helper import validated_premium_observation
from scripts.providers.non_us_fundamentals import parse_japan_mof_jgb_csv, regional_metric
from scripts.providers.satellite_fund_receipts import verified_snapshot


ROOT = Path(__file__).resolve().parents[1]
SESSION = "2026-12-03"
CUTOFF = datetime.fromisoformat("2026-12-04T01:00:00+08:00")
RECEIVED = "2026-12-04T00:50:00+08:00"
CODE = "164824"
CHANNEL = "境内QDII"


def manager(value="1.3646", nav_day="2026-12-02", code=CODE):
    return {"code": "0000", "data": {"content": [
        {"fundCode": code, "navDate": nav_day, "unitNetValue": value, "accumulatedNetValue": "5.9999"},
    ]}}


def exchange(table, columns, **item):
    return [{"metadata": {"catalogid": table, "tabkey": "tab1", "cols": columns,
                           "conditions": [{"name": "txtDm", "defaultValue": CODE}]}, "data": [item]}]


def receipt(url, payload, parser):
    raw = json.dumps(payload).encode()
    return {"url": url, "received_at": RECEIVED, "response_sha256": sha256(raw).hexdigest(), **parser(raw)}


def inventory(nav_day="2026-12-02", *, distributed=False):
    parsed_nav = receipt(non_equity_funds.ICBC_INDIA_NAV, manager(nav_day=nav_day),
                         lambda raw: non_equity_funds.icbc_india_nav(raw, "2026-11-01", SESSION))
    payload = exchange("1815_fund_child", {"ss": "今收", "cjje": "成交金额<br>(万元)"},
                       jyrq=SESSION, ss="1.3350", cjje="8,910.08", zqdm=CODE)
    official_close = receipt(non_equity_funds.szse_fund_url(CODE, "1815_fund_child"), payload,
                             lambda raw: non_equity_funds.szse_fund_price(raw, CODE, "2026-11-01", SESSION))
    second_close = {"url": "https://qt.gtimg.cn/q=sz164824", "received_at": RECEIVED,
                    "response_sha256": "2" * 64, "series": [[SESSION, 1.335]]}
    row = {"code": CODE, "name": "基金样本", "asset_class": "equity", "channel": CHANNEL,
           "currency": "CNY", "venue": "a-share", "tracking_index": "印度市场基金组合", "fee": "1.40%",
           "fee_sources": [], "price": official_close, "alternate": second_close, "exchange_price": official_close,
           "nav": [parsed_nav], "goal": SESSION}
    if distributed:
        row["nav"].append({"url": "https://api.fund.eastmoney.com/f10/lsjz?fundCode=164824",
                           "received_at": RECEIVED, "response_sha256": "3" * 64, "series": [[SESSION, 1.365]]})
    checked = non_equity_funds.evaluate({"version": 1, "captured_at": RECEIVED,
                                        "quote_cutoff": RECEIVED, "rules": [], "rows": [row]})["rows"][0]
    return {**edition_inventory.compact(checked), "quote_received_at": RECEIVED}


class FundEvidenceDimensions(unittest.TestCase):
    def test_same_day_exact_product_can_confirm_premium(self):
        row = inventory(SESSION)
        observation = validated_premium_observation(row, CUTOFF, require_latest_session=True)
        self.assertAlmostEqual(observation["premium_pct"], (1.335 / 1.3646 - 1) * 100)
        reordered = {**row, "nav_sources": [{**row["nav_sources"][0], "received_at": "2026-12-04T01:00:00.000001+08:00"}]}
        different = {**row, "nav_sources": [{**row["nav_sources"][0], "nav_identity": {**row["nav_sources"][0]["nav_identity"], "currency": "USD"}}]}
        without_second_publisher = {**row, "price_sources": row["price_sources"][:1] * 2}
        for modified in (reordered, different, without_second_publisher, {**row, "nav": 1.0}):
            self.assertIsNone(validated_premium_observation(modified, CUTOFF, require_latest_session=True))
        with self.assertRaises(ValueError):
            non_equity_funds.icbc_india_nav(json.dumps(manager(code="005801")).encode(), "2026-11-01", SESSION)

    def test_prior_nav_preserves_fact_but_leaves_premium_and_direction_pending(self):
        row = inventory(distributed=True)
        self.assertIsNone(row["nav"])
        self.assertIsNone(row["deviation_pct"])
        card = {"code": CODE, "channel": CHANNEL, "asset_class": "equity"}
        screener_facts.apply_fund_ratings([card], {CODE: row}, CUTOFF.isoformat(), gold_locked=False, root=ROOT)
        facts = card["fund_assessment"]
        nav = facts["nav_comparison"]
        self.assertEqual(nav["status"], "pending")
        self.assertIsNone(nav["premium_pct"])
        self.assertEqual((nav["latest_official_reference"]["day"], nav["latest_official_reference"]["value"]), ("2026-12-02", 1.3646))
        self.assertEqual(facts["liquidity"]["value"], 89_100_800)
        self.assertEqual(facts["benchmark_exposure"]["kind"], "performance_benchmark")
        self.assertIn("90%中信证券印度ETP指数", facts["benchmark_exposure"]["label"])
        self.assertEqual(facts["benchmark_exposure"]["holdings"]["top10_nav_pct"], 89.02)
        self.assertEqual([event["status"] for event in facts["events"]["items"]], ["expired", "expired"])
        self.assertEqual(facts["execution"]["secondary"]["status"], "pending")
        self.assertEqual(facts["forecast"]["direction_status"], "pending")

        satellite = verified_snapshot(card, row, CUTOFF, lambda day, venue, stamp: True, inventory_captured_at=RECEIVED)
        self.assertEqual(satellite["nav_fallback"], 1.3646)
        self.assertEqual(satellite["nav_anchor_source"], "official_prior_nav_reference")
        self.assertIsNone(satellite["deviation_pct_live"])
        self.assertEqual(verified_snapshot({**card, "code": "159561"}, row, CUTOFF, lambda *_: True,
                                           inventory_captured_at=RECEIVED), {})

        earlier = "2026-12-03T21:39:00+08:00"
        screener_facts.apply_fund_ratings([card], {CODE: row}, earlier, gold_locked=False, root=ROOT)
        historical = card["fund_assessment"]
        self.assertEqual(historical["benchmark_exposure"]["status"], "pending")
        self.assertEqual(historical["liquidity"]["status"], "pending")
        self.assertIsNone(historical["nav_comparison"]["latest_official_reference"])

    def test_wrong_exchange_table_currency_and_liquidity_identity_are_rejected(self):
        raw = json.dumps(exchange("1785_child", {"nav_date": "净值日期", "nav_per_share": "单位基金净值<br>(美元)"},
                                  fund_code=CODE, nav_date=SESSION, nav_per_share="1.23")).encode()
        with self.assertRaises(ValueError):
            non_equity_funds.szse_fund_nav(raw, CODE, "2026-11-26", SESSION)
        row = inventory()
        row["exchange_liquidity"]["liquidity_identity"]["code"] = "159561"
        self.assertIsNone(fund_observations.official_fund_turnover(row, CUTOFF))

    def test_regional_multiples_and_rates_need_dated_observations(self):
        info = {"source": "https://www.niftyindices.com/Daily_Snapshot/ind_close_all_03122026.csv",
                "received_at": RECEIVED, "as_of": SESSION, "source_sha256": "a" * 64}
        def nse(meta):
            return {"pe": 25, "field_evidence": {"pe": meta}}

        self.assertEqual(regional_metric(nse(info), "pe", CUTOFF), 25)
        for changed in ({"source": "https://other.test/pe"}, {"as_of": "2026-11-26"},
                        {"received_at": "2026-12-04T01:00:00.000001+08:00"}, {"as_of": "2026-12-05"},
                        {"source_sha256": "0" * 64}):
            self.assertIsNone(regional_metric(nse({**info, **changed}), "pe", CUTOFF))
        self.assertIsNone(regional_metric({"pe": 24}, "pe", CUTOFF))

    def test_japanese_twenty_session_move_needs_twenty_one_distinct_observations(self):
        header = "Date,2Y,10Y,30Y\n"
        daily = parse_japan_mof_jgb_csv(header + "2026/12/01,1.80,2.724,3.90\n2026/12/02,1.851,2.783,3.996\n")
        self.assertEqual(daily["jp10y_pct"], 2.783)
        self.assertIsNone(daily["jp10y_20d_chg_bp"])
        data = header + "\n".join(f"2026/11/{day:02d},1.50,{2.0 + day / 100:.2f},3.50" for day in range(1, 22))
        self.assertEqual(parse_japan_mof_jgb_csv(data)["jp10y_20d_chg_bp"], 20.0)


if __name__ == "__main__":
    unittest.main()

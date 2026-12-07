from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fund_observations, non_equity_products
from scripts.models_v2 import fixed_income_factor_graph, fixed_income_valuation as fixed_income


ROOT = Path(__file__).resolve().parents[1]
PRODUCT_CUTOFF = "2026-12-04T15:20:00+08:00"


def sse_receipt(symbol, day, value, received_at):
    raw = json.dumps({"code": symbol, "kline": [[day, value, value, value, value, 1000]]})
    return {"url": non_equity_products.CB_SSE_FEEDS["sse_" + symbol], "text": raw,
            "raw_sha256": sha256(raw.encode()).hexdigest(), "received_at": received_at}


class FixedIncomeSourceBindingTests(unittest.TestCase):
    def test_only_verified_quote_enters_legacy_fair_value_and_reit_reference(self):
        market = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        packet = fixed_income_factor_graph.load_non_equity_products_at(ROOT, market["as_of_cst"])
        normal = fixed_income.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        layer = normal["layer4_cb_reit_repo"]
        legacy = layer["cb_benchmark"]["live_118064_non_call_sample"]
        if market["edition_id"] < "2026-12-04_1130" and legacy["stock_price"] is not None:
            self.assertIsNotNone(legacy["model_v2"])
        for symbol in ("sh688300", "sz180901"):
            fields = packet["feeds"][symbol]["text"].split("~")
            fields[3] = "500"
            packet["feeds"][symbol]["text"] = "~".join(fields)
        for sse_key in ("sse_688300", "sse_118064"):
            if sse_key in packet.get("feeds", {}):
                packet["feeds"][sse_key] = {
                    **packet["feeds"][sse_key],
                    "text": packet["feeds"][sse_key]["text"] + " ",
                }
        with patch.object(fixed_income_factor_graph, "load_non_equity_products_at", return_value=packet):
            changed = fixed_income.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)["layer4_cb_reit_repo"]
        rejected = changed["cb_benchmark"]["live_118064_non_call_sample"]
        self.assertIsNone(rejected["stock_price"])
        self.assertIsNone(rejected["model_v2"])
        self.assertEqual(rejected["terms"], legacy["terms"])
        self.assertIsNone(next(v for v in changed["selected_cb_reit_inputs"] if v["code"] == "688300")["value"])
        self.assertIsNone(changed["c_reits"]["property_rights_model"]["live_180901_price"])

    def test_new_edition_recognizes_only_same_session_official_sse_cash_prices(self):
        market_path = ROOT / "equity/state/market_state.json"
        market = json.loads(market_path.read_bytes())
        official = sse_receipt("688300", 20261204, 84.68, "2026-12-04T15:18:07.760708+08:00")
        old_bond = sse_receipt("118064", 20261203, 265.083, "2026-12-04T15:18:07.761393+08:00")
        # Use the known immutable December 3 contract and the exchange reply under test.
        packet = fixed_income_factor_graph.load_non_equity_products_at(ROOT, "2026-12-03T21:39:00+08:00")
        packet["captured_at"] = "2026-12-04T15:19:00+08:00"
        packet["feeds"].update(sse_688300=official, sse_118064=old_bond)
        market.update(edition_id="2026-12-04_1130", as_of_cst=PRODUCT_CUTOFF)
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            if path == market_path:
                return json.dumps(market)
            return read_text(path, *args, **kwargs)

        def run(product_packet):
            with (patch.object(Path, "read_text", read),
                  patch.object(fixed_income_factor_graph, "load_non_equity_products_at", return_value=product_packet)):
                report = fixed_income.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
            return report["layer4_cb_reit_repo"]

        layer = run(packet)
        model = layer["cb_benchmark"]["live_118064_non_call_sample"]
        self.assertEqual(model["stock_price"], 84.68)
        self.assertEqual(model["model_v2"]["conversion_value"], round(84.68 * 100 / 48.50, 3))
        self.assertIsNone(model["cb_market_price"])
        row = next(x for x in layer["selected_cb_reit_inputs"] if x["code"] == "688300")
        self.assertEqual((row["basis"], row["currency"], row["observed_at"]),
                         ("official_exchange_close", "CNY", "2026-12-04"))

        def malformed(**fields):
            raw = json.loads(official["text"])
            raw.update(fields)
            body = json.dumps(raw)
            return {**official, "text": body, "raw_sha256": sha256(body.encode()).hexdigest()}

        for bad in (
            {**official, "url": non_equity_products.CB_SSE_FEEDS["sse_118064"]},
            {**official, "raw_sha256": "0" * 64},
            {**official, "received_at": "2026-12-04T15:19:00.000001+08:00"},
            sse_receipt("688300", 20261204, 84.68, "2026-12-04T14:59:59.999999+08:00"),
            malformed(kline=[[20261204, 93.3, 94.65, 84.68, 500, 1000]]),
            malformed(kline=[[20261204, 93.3, 94.65, 84.68, 84.68, 0]]),
            malformed(currency="USD"),
        ):
            stopped = run({**packet, "feeds": {**packet["feeds"], "sse_688300": bad}})
            self.assertIsNone(stopped["cb_benchmark"]["live_118064_non_call_sample"]["model_v2"])

    def test_sgov_wrong_inventory_currency_or_missing_clock_keeps_sealed_history(self):
        market = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        cutoff = market["as_of_cst"]
        result = fixed_income.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        baseline = result["layer3_etf_universe"]["etfs"]["SGOV"]
        from scripts.models_v2 import etf_inventory_helper
        rows = etf_inventory_helper.load_enriched_etf_inventory(ROOT, cutoff=cutoff)
        sg = rows["SGOV"]
        for mutation in ({"close": 999, "currency": "CNY"}, {"close": 999, "quote_received_at": None}):
            compromised = {**rows, "SGOV": {**sg, **mutation}}
            with patch.object(etf_inventory_helper, "load_enriched_etf_inventory", return_value=compromised):
                tested = fixed_income.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
            selected = tested["layer3_etf_universe"]["etfs"]["SGOV"]
            self.assertNotEqual(selected["close"], 999)
            if baseline["close_observation"]["basis"] == "historical_kline_close":
                self.assertEqual(selected["close_observation"], baseline["close_observation"])
            self.assertIsNone(selected["live_ytm_gross_pct"])
            self.assertIsNotNone(selected["model_curve_yield_pct"])
            self.assertIsNone(selected["nav"])

        day = sg["day"]
        received = sg["quote_received_at"]
        quote_clock = datetime.fromisoformat(received)
        session = datetime.fromisoformat(day + "T17:00:00+00:00")
        yahoo = ("https://query1.finance.yahoo.com/v8/finance/chart/SGOV?interval=1d&"
                 f"period1={int(session.timestamp() - 86400)}&period2={int(session.timestamp() + 86400)}")
        nasdaq = f"https://api.nasdaq.com/api/quote/SGOV/historical?assetclass=etf&fromdate={day}&todate={day}"
        references = [{"url": url, "received_at": quote_clock.isoformat(), "response_sha256": digest * 64,
                       "observation_date": day} for url, digest in ((yahoo, "a"), (nasdaq, "b"))]
        forged = {**sg, "close": 999, "quality": "双渠道收盘相符", "price_sources": references}
        self.assertEqual(len(fund_observations.fund_close_receipts(forged, cutoff)), 2)
        with patch.object(etf_inventory_helper, "load_enriched_etf_inventory", return_value={**rows, "SGOV": forged}):
            checked = fixed_income.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        product = checked["layer3_etf_universe"]["etfs"]["SGOV"]
        self.assertEqual(product["close_observation"]["basis"], "historical_kline_close")
        self.assertNotEqual(product["close"], 999)
        self.assertIsNone(product["premium_pct"])

    def test_only_dated_hibor_and_empirical_history_enter_current_grade(self):
        stop = datetime.fromisoformat(PRODUCT_CUTOFF)
        on = "2026-12-04"
        source = {"source_class": "official_source", "url": "https://www.hkab.org.hk/en/rates/hibor",
                  "observation_date": on, "source_timestamp": "2026-12-04T11:15:00+08:00",
                  "response_sha256": "a" * 64, "received_at": stop.isoformat()}
        packet = {"series": {"hkab_one_month": {on: 3.53}},
                  "latest_observation_receipts": {"hkab_one_month": source}}
        self.assertEqual(fixed_income._qualified_hibor(packet, stop)["yield_pct"], 3.53)
        for change in ({"received_at": (stop + timedelta(microseconds=1)).isoformat()},
                       {"source_timestamp": "2026-12-04T11:14:59.999999+08:00"},
                       {"observation_date": "2099-12-04"}, {"url": "https://example.invalid/"}):
            bad = deepcopy(packet)
            bad["latest_observation_receipts"]["hkab_one_month"].update(change)
            self.assertIsNone(fixed_income._qualified_hibor(bad, stop))
        with TemporaryDirectory() as folder:
            report = fixed_income.evaluate_fixed_income_panoramic(Path(folder), include_backtest=False)
        for row in report["layer1_sovereign_curves"]["nodes"].values():
            self.assertIsNone(row["cone_5d_delta_bp"])
            self.assertIsNone(row["cone_20d_delta_bp"])
            self.assertEqual(row["risk_input_status"], {"5d": "insufficient_data", "20d": "insufficient_data"})
        hk_cash = report["layer3_etf_universe"]["etfs"]["03053"]
        self.assertIsNone(hk_cash["model_curve_yield_pct"])
        self.assertIsNone(hk_cash["expected_return_5d_pct"])


if __name__ == "__main__":
    unittest.main()

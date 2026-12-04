"""End-to-end regression tests for Phase P5: All-Asset Global Causal Valuation & Prediction.

Covers all 5 newly engineered asset universes plus the unified orchestrator & portal panel:
  - Track P5-1: US Equities & Cross-Border US ETFs (8 indices, 11 GICS, 61 ETFs, 80 stocks)
  - Track P5-2: Hong Kong Equities & Cross-Border HK ETFs (5 indices, 12 sectors, 35 ETFs, 75 stocks)
  - Track P5-3: Non-US Global Satellites (9+1 indices, 17 regional/global ETFs)
  - Track P5-4: Gold, Precious Metals & Global Commodities (17 benchmarks, 17 ETFs, 20 stocks)
  - Track P5-5: Sovereign Bonds, Credit, Convertibles, REITs, Cash & All 12 Personal Channels
  - Track P5-6: Unified `global_all_assets` Orchestrator + `global_all_asset_panel` Portal Renderer
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from math import sqrt
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import hk_panoramic_replay, run_realtime_evaluation
from scripts.models_v2 import (
    channel_scorer_v2,
    commodity_factor_graph,
    commodity_valuation,
    commodity_state_engine,
    fixed_income_valuation,
    global_satellite_factors,
    global_satellite_valuation,
    hk_valuation,
    us_valuation,
)
from scripts.providers import non_us_fundamentals
from scripts.site_builder import render_global_all_asset_panel

REPO_ROOT = Path(__file__).resolve().parent.parent
HK_CAPTURE_AUDIT = REPO_ROOT / "research/model-audits/2026-12-03-first-hk-model-replay.json"


def hk_capture_at() -> str:
    return json.loads(HK_CAPTURE_AUDIT.read_bytes())["actual_capture_at"]


class PhaseP5AllAssetsCausalValuationTests(unittest.TestCase):
    def test_p5_1_us_panoramic_indices_sectors_etfs_stocks_and_compliance(self) -> None:
        res = us_valuation.evaluate_us_panoramic(REPO_ROOT, include_backtest=True)
        self.assertEqual(len(res["indices"]), 8)
        self.assertEqual(len(res["sectors"]), 11)
        self.assertGreaterEqual(len(res["etfs"]), 58)
        self.assertEqual(len(res["stocks"]), 80)

        # 100% exact 3-leg additive bridge across all layers
        for grp in (res["indices"], res["sectors"], res["etfs"], res["stocks"]):
            for row in grp:
                lhs = row["liquidity_val_adj_pct"] + row["news_spillover_val_adj_pct"] - row["haircut_adj_pct"]
                self.assertLessEqual(abs(lhs - row["total_val_adj_pct"]), 0.03, row.get("code") or row.get("ticker"))

        idx_map = {x["code"]: x for x in res["indices"]}
        self.assertIsNone(idx_map["VIX"]["est_fwd_pe"])
        self.assertEqual(idx_map["VIX"]["erp_shift_bp"], 0.0)
        # Cross-sectional realism: DJI less stretched than NDX & SOX
        self.assertGreater(idx_map["DJI"]["adjusted_mispricing_pct"], idx_map["NDX"]["adjusted_mispricing_pct"])
        self.assertGreater(idx_map["DJI"]["adjusted_mispricing_pct"], idx_map["SOX"]["adjusted_mispricing_pct"])

        etf_map = {x["code"]: x for x in res["etfs"]}
        for gcode in ("GLD", "GLDM", "IAUM", "IGLN"):
            self.assertEqual(etf_map[gcode]["div_yield_pct"], 0.0, gcode)
            self.assertTrue(etf_map[gcode]["gold_locked"], gcode)
            self.assertFalse(etf_map[gcode]["new_buy_allowed"], gcode)
        self.assertFalse(etf_map["IB01"]["us_estate_tax_flag"])
        self.assertTrue(etf_map["VOO"]["us_estate_tax_flag"])

        stk_map = {x["ticker"]: x for x in res["stocks"]}
        self.assertEqual(len(stk_map["JPM"]["live_sec_filings"]), 0)  # 424B2 filtered as noise
        self.assertFalse(stk_map["MSTR"]["new_buy_allowed"])
        self.assertFalse(stk_map["COIN"]["new_buy_allowed"])
        self.assertTrue(stk_map["NEM"]["gold_locked"])
        self.assertFalse(stk_map["NEM"]["new_buy_allowed"])
        self.assertTrue(stk_map["FCX"]["gold_locked"])
        self.assertFalse(stk_map["MU"]["peak_cycle_guard"])
        self.assertIsNone(stk_map["MU"]["adjusted_mispricing_pct"])
        self.assertEqual(stk_map["MU"]["cycle_valuation_scenario"]["forward_growth_evidence"], "unverified")
        self.assertTrue(stk_map["COST"]["pseudo_defensive_guard"])
        self.assertEqual(stk_map["EQIX"]["pe_basis"], "reit_affo_only")
        self.assertGreater(stk_map["CVX"]["adjusted_mispricing_pct"], 0.0)
        self.assertLess(stk_map["PLTR"]["adjusted_mispricing_pct"], -15.0)

        # All 7 equity US indices covered in backtest (incl. IXIC)
        bt_codes = {t["code"] for t in res["causal_backtest"]["horizon_5d"]["targets"]}
        self.assertIn("IXIC", bt_codes)
        self.assertEqual(len(bt_codes), 7)

    def test_p5_2_hk_panoramic_dual_denominator_tax_ah_filings_and_delisted_guard(self) -> None:
        res = hk_valuation.evaluate_hk_panoramic(REPO_ROOT, include_backtest=True)
        self.assertEqual(len(res["indices"]), 5)
        self.assertEqual(len(res["sectors"]), 12)
        self.assertEqual(len(res["etfs"]), 35)
        self.assertEqual(len(res["stocks"]), 75)
        self.assertTrue(res["delisted_guard"]["active_pool_clean"])
        self.assertGreater(res["quant_metrics"]["turnover_hkd_yi"], 1000.0)  # 亿港元口径，防10倍单位误折

        # All 12 sectors have non-null PE & PB
        for sec in res["sectors"]:
            self.assertIsNotNone(sec["pe"], sec["code"])
            self.assertIsNotNone(sec["pb"], sec["code"])

        idx_map = {x["code"]: x for x in res["indices"]}
        self.assertIsNone(idx_map["HSAHP"]["est_pe"])

        etf_map = {x["code"]: x for x in res["etfs"]}
        gold_spot = res["quant_metrics"]["gold_spot_usd"]
        gold_fair_value = res["quant_metrics"]["gold_fair_value_usd"]
        self.assertGreater(gold_spot, 0.0)
        self.assertGreater(gold_fair_value, 0.0)
        gold_gap = round(max(-15.0, min(15.0, (gold_fair_value / gold_spot - 1.0) * 100)), 2)
        for gcode in ("02840", "03081"):
            row = etf_map[gcode]
            self.assertTrue(row["gold_locked"])
            self.assertFalse(row["new_buy_allowed"])
            # The trading lock leaves the physical gold valuation unchanged.
            fee_drag = round(max(0.0, row["fee_pct"] - 0.10) * 2.0, 2)
            self.assertEqual(row["fee_drag_val_pct"], -fee_drag)
            self.assertAlmostEqual(row["base_mispricing_pct"], gold_gap - fee_drag, places=2)
        self.assertAlmostEqual(etf_map["513130"]["look_through_ter_pct"], 1.29, places=2)
        self.assertTrue(etf_map["03416"]["roc_warning"])
        self.assertFalse(etf_map["513970"]["is_dividend_etf"])

        stk_map = {x["ticker"]: x for x in res["stocks"]}
        self.assertNotIn("00011.HK", stk_map)
        self.assertLess(stk_map["02888.HK"]["pb_est"], 3.0)  # fixed PBT +29% false regex!
        for rc in ("00836.HK", "00883.HK", "00941.HK", "01378.HK"):
            self.assertAlmostEqual(stk_map[rc]["tau_sb"], 0.72, places=2)
        self.assertAlmostEqual(stk_map["00728.HK"]["tau_sb"], 0.80, places=2)
        for inv in ("03750.HK", "02359.HK", "03968.HK"):
            self.assertLess(stk_map[inv]["ah_parity_adj_pct"], 0.0)
        self.assertIsNone(stk_map["00823.HK"]["stock_pe"])
        self.assertIsNone(stk_map["06823.HK"]["stock_pe"])
        self.assertTrue(stk_map["01929.HK"]["gold_locked"])
        self.assertFalse(stk_map["01929.HK"]["new_buy_allowed"])
        self.assertFalse(stk_map["03993.HK"]["gold_locked"])
        self.assertTrue(stk_map["03993.HK"]["gold_sensitive"])
        disclosures = res["disclosures"]
        self.assertEqual(disclosures["stocks_with_filings"], len(disclosures["by_stock"]))
        self.assertEqual(disclosures["documents_parsed"], sum(len(rows) for rows in disclosures["by_stock"].values()))

    def test_p5_2_hk_disclosures_from_the_published_capture(self) -> None:
        res = hk_valuation.evaluate_hk_panoramic(REPO_ROOT, as_of_override=hk_capture_at(), include_backtest=False)
        self.assertEqual(res["edition_id"], "2026-12-02_1800")
        self.assertGreaterEqual(res["disclosures"]["stocks_with_filings"], 16)

    def test_p5_3_non_us_satellites_lookthrough_fx_regime_switch_and_backtest(self) -> None:
        self.assertEqual(non_us_fundamentals.parse_prob_midpoint("12月加息概率约78%"), 78.0)
        self.assertEqual(non_us_fundamentals.parse_prob_midpoint("76%–80%（市场定价参考）"), 78.0)

        res = global_satellite_valuation.evaluate_global_satellites_panoramic(REPO_ROOT, include_backtest=True)
        self.assertEqual(len(res["indices"]), 9)
        self.assertIsInstance(res["saudi_benchmark"], dict)
        self.assertEqual(len(res["etfs"]), 17)
        self.assertEqual(res["central_bank_hike_probs"], dict.fromkeys(non_us_fundamentals.CENTRAL_BANK_HIKE_KEYS))
        self.assertEqual(res["central_bank_probability_basis"], "unavailable")

        etf_map = {e["code"]: e for e in res["etfs"]}
        # 520580 has ZERO TW/KR/JP weights; VWO has ZERO KR vs IEMG ~12% KR
        w520580 = etf_map["520580"]["country_weights"]
        self.assertEqual(w520580.get("TW", 0.0), 0.0)
        self.assertEqual(w520580.get("KR", 0.0), 0.0)
        self.assertEqual(w520580.get("JP", 0.0), 0.0)
        self.assertEqual(etf_map["VWO"]["country_weights"].get("KR", 0.0), 0.0)
        self.assertGreater(etf_map["IEMG"]["country_weights"].get("KR", 0.0), 0.08)

        # Universal negative unhedged FX translation on multi-country ETFs
        for code in ("159687", "VXUS", "VT", "VWRA", "SWDA"):
            self.assertLess(etf_map[code]["active_node_betas"]["JP_USDJPY_EXPORTER_TRANSLATION"], 0.0, code)
        self.assertFalse(etf_map["VWRA"]["us_estate_tax_60k_risk"])
        self.assertFalse(etf_map["SWDA"]["us_estate_tax_60k_risk"])
        self.assertTrue(etf_map["VT"]["us_estate_tax_60k_risk"])

        # Pairwise dominance & high-risk blocks
        self.assertGreater(etf_map["513800"]["adjusted_mispricing_pct"], etf_map["513520"]["adjusted_mispricing_pct"])
        self.assertGreater(etf_map["159561"]["adjusted_mispricing_pct"], etf_map["513030"]["adjusted_mispricing_pct"])
        india = etf_map["164824"]
        self.assertTrue(india["delisting_proposal"])
        self.assertIsNone(india["days_to_szse_delisting"])
        self.assertEqual(india["delisting_haircut_pct"], 0.0)
        if india["sync_inav"]["live_premium_pct"] is None:
            self.assertFalse(india["high_risk_blocked"])
            self.assertIn("待核", india["action_status_zh"])

        fund_evidence = non_us_fundamentals.load_non_us_fundamentals_offline(REPO_ROOT)["etf_nav_snapshot"]
        for code in ("513520", "513310"):
            with self.subTest(code=code):
                evidence = fund_evidence[code]
                row = etf_map[code]
                if not evidence["nav_receipts"]:
                    sync = row["sync_inav"]
                    self.assertTrue(sync["nav_pending"])
                    self.assertIsNone(sync["live_premium_pct"])
                    self.assertIsNone(sync["sync_premium_pct"])
                    self.assertIsNone(row["effective_premium_pct"])
                    self.assertEqual(row["friction_tier"], "watch")
                elif evidence["deviation_pct_live"] is not None:
                    self.assertEqual(row["effective_premium_pct"], round(evidence["deviation_pct_live"], 2))

        # Saudi Regime B (shipping war negative oil beta) vs Regime A override
        self.assertEqual(etf_map["520830"]["saudi_oil_regime"]["oil_beta"], -0.55)
        res_reg_a = global_satellite_valuation.evaluate_global_satellites_panoramic(
            REPO_ROOT, include_backtest=False, regime_overrides={
                "shipping_chokepoint": False, "boj_dec_hike_prob_pct": 97.25, "lof_delisting_scenario": True,
            },
        )
        etf_a = {e["code"]: e for e in res_reg_a["etfs"]}
        self.assertEqual(etf_a["520830"]["saudi_oil_regime"]["oil_beta"], 0.85)
        self.assertEqual(res_reg_a["central_bank_probability_basis"], "scenario")
        self.assertEqual(res_reg_a["central_bank_hike_probs"]["boj_dec_hike_prob_pct"], 97.25)
        self.assertIsNone(res_reg_a["central_bank_hike_probs"]["ecb_dec_hike_prob_pct"])
        self.assertEqual(etf_a["164824"]["delisting_haircut_pct"], 3.5)
        self.assertGreater(etf_a["164824"]["delisting_scenario_days"], 0)
        self.assertIsNone(etf_a["164824"]["days_to_szse_delisting"])
        self.assertEqual(etf_a["164824"]["high_risk_blocked"], india["high_risk_blocked"])

        bt_sm = res["causal_backtest"]["summary"]
        self.assertTrue(bt_sm["all_quantiles_sorted"])
        self.assertTrue(bt_sm["all_5d_cov80_in_72_88"])
        self.assertTrue(bt_sm["all_20d_cov80_in_65_86"])

    def test_p5_3_unverified_policy_language_does_not_supply_direction(self):
        cutoff_day = date(2026, 12, 3)
        common = {"date_cst": cutoff_day.isoformat(), "status": "confirmed"}
        for headline, node in (
            ("欧洲央行鹰派加息预期上升", "EU_ECB_BOE_RATE_PATH"),
            ("产油国消息提及霍尔木兹航运咽喉", "SA_BRENT_FISCAL_BREAKEVEN_REGIME"),
        ):
            with self.subTest(headline=headline):
                signals, shipping = global_satellite_factors._classify_satellite_news_or_event(
                    {**common, "headline": headline}, cutoff_day, is_scheduled_event=False,
                )
                self.assertFalse(shipping)
                self.assertTrue(all(signal["vol_only"] for signal in signals))
                if node == "EU_ECB_BOE_RATE_PATH":
                    self.assertIn(node, {signal["node_id"] for signal in signals})

    def test_p5_3_central_bank_surprise_and_shipping_recovery_keep_their_direction(self):
        day = date(2026, 12, 3)
        official = {
            "event_id": "synthetic-policy-release", "revision": 1, "date_cst": day.isoformat(),
            "headline": "欧洲央行决定不加息，维持三项政策利率不变", "summary": "政策利率维持不变。",
            "published_at": "2026-12-03T15:00:00+08:00", "received_at": "2026-12-03T15:01:00+08:00",
            "status": "confirmed", "source_kind": "authority", "affected_markets": ["non_us_global_satellite"],
            "source_url": "https://www.ecb.europa.eu/press/pr/date/2026/html/synthetic-policy.en.html",
            "original_sha256": "a" * 64,
        }
        negative, _ = global_satellite_factors._classify_satellite_news_or_event(official, day, is_scheduled_event=False)
        signals = [signal for signal in negative if signal["node_id"] == "EU_ECB_BOE_RATE_PATH"]
        self.assertTrue(signals)
        self.assertTrue(all(signal["vol_only"] for signal in signals))
        japan = {**official, "headline": "日本央行货币政策决议暂缓加息", "summary": "政策利率维持不变。",
                 "source_url": "https://www.boj.or.jp/en/mopo/mpmdeci/synthetic-policy.htm"}
        signals, _ = global_satellite_factors._classify_satellite_news_or_event(japan, day, is_scheduled_event=False)
        self.assertIn("JP_BOJ_POLICY_JGB_CURVE", {signal["node_id"] for signal in signals if signal["vol_only"]})

        exposure = {"instrument_id": "idx_STOXX50E", "direction": "down", "horizon_sessions": 3,
                    "mechanism": "超预期利率提高贴现率", "invalidation": "同期现金流预期被上修"}
        positive = {
            **official, "headline": "欧洲央行加息25个基点", "summary": "利率变动高于事前基准。", "exposures": [exposure],
            "actual": {"period": "fixture meeting", "unit": "bp", "value": 25},
            "expectation": {"period": "fixture meeting", "unit": "bp", "value": 0,
                            "source_url": "https://www.reuters.com/markets/fixture-consensus/",
                            "available_at": "2026-12-03T14:00:00+08:00"},
        }
        signals, _ = global_satellite_factors._classify_satellite_news_or_event(positive, day, is_scheduled_event=False)
        european, = [signal for signal in signals if signal["node_id"] == "EU_ECB_BOE_RATE_PATH"]
        # The asserted surprise and digest string still lack the verified primary and expectation packets.
        self.assertTrue(european["vol_only"])
        self.assertGreater(european["intensity"], 0)

        shipping = {
            **official, "headline": "霍尔木兹航运完全恢复、保费恢复正常", "summary": "航道开通。",
            "source_url": "https://www.eia.gov/petroleum/supply/weekly/fixture.php",
            "exposures": [{**exposure, "instrument_id": "idx_TASI"}],
        }
        signals, confirmed_stress = global_satellite_factors._classify_satellite_news_or_event(shipping, day, is_scheduled_event=False)
        self.assertFalse(confirmed_stress)
        self.assertIn("SA_BRENT_FISCAL_BREAKEVEN_REGIME", {signal["node_id"] for signal in signals if signal["vol_only"]})

    def test_p5_3_catalogue_indications_do_not_become_executable_premiums(self) -> None:
        # The public 12/02 HK capture also contains the shared fund catalogue and price receipts.
        with hk_panoramic_replay.frozen_view(REPO_ROOT, hk_capture_at()) as (view, _):
            res = global_satellite_valuation.evaluate_global_satellites_panoramic(view, include_backtest=False)

        self.assertEqual(res["edition_id"], "2026-12-02_1800")
        etf_map = {row["code"]: row for row in res["etfs"]}
        for code in ("513520", "513310"):
            with self.subTest(code=code):
                row = etf_map[code]
                indication = row["sync_inav"]["indicative_iopv"]
                self.assertIsNotNone(indication)
                self.assertEqual(indication["source_kind"], "catalogue_observation")
                self.assertGreater(indication["premium_pct"], 2.0)
                self.assertIsNone(row["effective_premium_pct"])
                self.assertEqual(row["friction_tier"], "watch")

    def test_p5_4_fund_premium_requires_a_comparable_denominator(self):
        quote = commodity_state_engine.commodity_etf_quote
        day = "2026-12-02"
        cutoff = day + "T18:00:00+08:00"
        stock = {"day": day, "close": 1.277, "currency": "CNY", "nav": None,
                 "last_nav_date": "2026-12-01", "deviation_pct": 11.03}
        catalogue = {"code": "161226", "updated_at": day, "currency": "CNY", "premium_status": "high_risk",
                     "premium_note": "12/02 官收 1.277 元，对比 12/01 官净 1.1501 元差幅 +11.03%"}
        lagged = quote(stock, catalogue, "CNY", cutoff)
        self.assertIsNone(lagged["premium_pct"])
        self.assertEqual((lagged["nav_date"], lagged["prior_nav_change_pct"]), ("2026-12-01", 11.03))
        same_day = {**stock, "nav": stock["close"], "last_nav_date": day}
        self.assertIsNone(quote(same_day, {}, "CNY", cutoff)["premium_pct"])
        indicative = {"observed_at": day + "T15:00:00+08:00", "iopv_at": day + "T15:00:00+08:00",
                      "received_at": day + "T15:01:00+08:00", "currency": "CNY", "close": 1.277,
                      "iopv": 1.25, "source": "基金参考净值观测"}
        data = {**catalogue, "premium_observation": indicative}
        self.assertIsNone(quote(stock, data, "CNY", cutoff)["premium_pct"])
        for inventory_currency in (None, "USD"):
            with self.subTest(inventory_currency=inventory_currency):
                alien = {**same_day, "close": 7.0, "nav": 1.0}
                if inventory_currency is None:
                    alien.pop("currency")
                else:
                    alien["currency"] = inventory_currency
                empty = quote(alien, {}, "CNY", cutoff)
                for key in ("close", "nav", "close_date", "nav_date", "premium_pct", "prior_nav_change_pct"):
                    self.assertIsNone(empty[key])
                backup = quote(alien, {"premium_observation": indicative}, "CNY", cutoff)
                self.assertEqual((backup["close"], backup["premium_pct"]), (None, None))
                self.assertIsNone(backup["nav"])
        for change in ({"iopv_at": day + "T15:02:00+08:00"}, {"close": 1.4}, {"currency": "USD"},
                       {"received_at": day + "T18:20:00+08:00"}):
            check = quote(stock, {**data, "premium_observation": {**indicative, **change}}, "CNY", cutoff)
            self.assertIsNone(check["premium_pct"])
            self.assertEqual(check["prior_nav_change_pct"], 11.03)

    def test_p5_4_valuation_fallback_requires_a_matching_kline_currency(self):
        state = commodity_state_engine.build_commodity_causal_state(REPO_ROOT)
        state["etf_live_quotes"]["161226"] = {}
        quote = {"bars": [[state["as_of_date"], 1.25, 1.31, 1.21, 1.277]]}
        state["_etf_onshore_kl"] = {"series": {"etf_161226": quote}}
        for unit in ("USD", None, "CNY"):
            if unit is None:
                quote.pop("currency", None)
            else:
                quote["currency"] = unit
            row = next(e for e in commodity_valuation._evaluate_17_etfs(REPO_ROOT, state, {}) if e["code"] == "161226")
            self.assertEqual(row["currency"], "CNY")
            self.assertIsNone(row["nav"])
            self.assertIsNone(row["premium_pct"])
            if unit == "CNY":
                self.assertEqual(row["close"], quote["bars"][-1][4])
            else:
                self.assertIsNone(row["close"])
                self.assertIsNone(row["close_date"])

    def test_p5_silver_lof_uses_only_verified_comparable_premium_for_shock(self):
        quote = commodity_state_engine.commodity_etf_quote

        def product_quote(premium):
            def obtain(inv, catalogue, currency, cutoff, **kwargs):
                value = quote(inv, catalogue, currency, cutoff, **kwargs)
                if catalogue.get("code") == "161226":
                    return {**value, "premium_pct": premium,
                            "premium_basis": {"kind": "same_date_official_nav"} if premium is not None else None}
                return value
            return obtain

        for premium in (None, -1.0, 0.0, 8.0):
            with self.subTest(premium=premium), patch.object(commodity_state_engine, "commodity_etf_quote", product_quote(premium)):
                result = commodity_state_engine.build_commodity_causal_state(REPO_ROOT)
                shocks = result["etf_direct_shocks"]["161226"]
                if premium == 8.0:
                    self.assertEqual(len(shocks), 1)
                    self.assertEqual((shocks[0]["intensity"], shocks[0]["haircut_pct"]), (1.0, 8.0))
                    self.assertIn("同日正式净值", shocks[0]["label_zh"])
                else:
                    self.assertEqual(shocks, [])

    def test_p5_commodity_cash_bars_require_the_shards_local_close(self):
        read_text = Path.read_text
        shard_dir = REPO_ROOT / "equity/state/klines"
        series = {
            "core.json": {"idx_sh000300": "2026-12-03", "cmd_AU0": "2026-12-03"},
            "etfs_onshore.json": {"etf_159981": "2026-12-03"},
            "etfs_offshore.json": {"etf_GLD": "2026-12-02", "etf_02840": "2026-12-02", "etf_IGLN": "2026-12-02"},
        }
        state_keys = {"core.json": "_core_klines", "etfs_onshore.json": "_etf_onshore_kl",
                      "etfs_offshore.json": "_etf_offshore_kl"}

        def fixture(cn_clock, overseas_clock):
            def contents(path, *args, **kwargs):
                if path.parent != shard_dir or path.name not in series:
                    return read_text(path, *args, **kwargs)
                generated = overseas_clock if path.name == "etfs_offshore.json" else cn_clock
                rows = {key: {"bars": [["2026-12-01", 1, 1, 1, 1], [day, 888, 888, 888, 888]]}
                        for key, day in series[path.name].items()}
                return json.dumps({"generated_at_cst": generated, "series": rows})
            return contents

        cn_closed = {"cmd_AU0", "idx_sh000300", "etf_159981"}
        hk_closed = cn_closed | {"etf_02840"}
        london_closed = hk_closed | {"etf_IGLN"}
        for cn, overseas, closed in (
            ("14:59:59.999999", "2026-12-02T16:09:59.999999+08:00", {"cmd_AU0"}),
            ("15:00:00", "2026-12-02T16:10:00+08:00", hk_closed),
            ("15:00:00", "2026-12-03T00:34:59.999999+08:00", hk_closed),
            ("15:00:00", "2026-12-03T00:35:00+08:00", london_closed),
            ("15:00:00", "2026-12-03T04:59:59.999999+08:00", london_closed),
            ("15:00:00", "2026-12-03T05:00:00+08:00", london_closed | {"etf_GLD"}),
        ):
            with self.subTest(cn=cn, overseas=overseas), patch.object(Path, "read_text", fixture(f"2026-12-03T{cn}+08:00", overseas)):
                output = commodity_state_engine.build_commodity_causal_state(REPO_ROOT)
                present = {key for name, group in series.items() for key in group
                           if output[state_keys[name]]["series"][key]["bars"][-1][4] == 888}
                self.assertEqual(present, closed)

    def test_p5_4_gold_commodities_mutex_17_benchmarks_17_etfs_and_pit_backtest(self) -> None:
        res = commodity_valuation.evaluate_commodities_panoramic(REPO_ROOT, include_backtest=True)
        self.assertEqual(len(res["benchmarks"]), 17)
        self.assertEqual(len(res["etfs"]), 17)
        self.assertEqual(len(res["commodity_stocks"]), 20)
        self.assertTrue(all(s["dossier_present"] for s in res["commodity_stocks"]))

        # All 13 gold ETFs + all 7 gold-linked stocks strictly locked with zero phantom FV hit
        gold_etfs = [e for e in res["etfs"] if e["asset_class"] == "gold"]
        self.assertEqual(len(gold_etfs), 13)
        for e in gold_etfs:
            self.assertTrue(e["gold_locked"], e["code"])
            self.assertFalse(e["new_buy_allowed"], e["code"])
            self.assertEqual(e["target_new_tranche_pct"], 0.0, e["code"])
            self.assertEqual(e["risk_parity_max_weight"], 0.0, e["code"])

        stk_map = {s["code"]: s for s in res["commodity_stocks"]}
        for gcode in ("600547", "601899", "02899.HK", "NEM", "FCX", "06181.HK", "01929.HK"):
            self.assertTrue(stk_map[gcode]["gold_locked"], gcode)
            self.assertFalse(stk_map[gcode]["new_buy_allowed"], gcode)
            self.assertEqual(stk_map[gcode]["phantom_fv_penalty_pct"], 0.0, gcode)

        etf_map = {e["code"]: e for e in res["etfs"]}
        silver = etf_map["161226"]
        self.assertTrue(silver["structural_frictions"]["product_review_required"])
        self.assertFalse(silver["structural_frictions"]["lof_delisting_risk"])
        self.assertIsNone(silver["structural_frictions"]["lof_delisting_deadline"])
        self.assertFalse(silver["new_buy_allowed"])
        if silver["premium_basis"] is None:
            self.assertIsNone(silver["premium_pct"])
            self.assertIsNone(silver["structural_frictions"]["iopv_haircut_pct"])
            self.assertIn("折溢价待核", silver["action_status_zh"])
        if res["edition_id"] == "2026-12-02_1800":
            self.assertIsNone(silver["premium_pct"])
            self.assertEqual(silver["prior_nav_change_pct"], 11.03)
            self.assertIsNone(etf_map["159985"]["premium_basis"])
            self.assertIsNone(etf_map["159985"]["premium_pct"])
        self.assertFalse(etf_map["159985"]["new_buy_allowed"])
        self.assertGreater(etf_map["159980"]["annual_carry_drag"]["futures_roll_yield_ann_pct"], 5.0)
        primary = etf_map["159981"]["valuation"]["primary_driver_node"]
        nodes = commodity_factor_graph.COMMODITY_FACTOR_NODES
        self.assertTrue(nodes[primary].etf_betas.get("159981"))
        self.assertGreater(nodes["ZCE_CHEM_COAL_GLASS_CYCLE"].etf_betas["159981"], 0.0)

        for override in ("2025-12-01", "2026-12-02T07:30:00+08:00"):
            with self.assertRaisesRegex(ValueError, "历史截点"):
                commodity_valuation.evaluate_commodities_panoramic(
                    REPO_ROOT, include_backtest=False, as_of_override=override,
                )

        # Compute the reported mean on the same scoring grid regardless of the sign of skill.
        h5_sm = res["causal_backtest"]["horizon_5d"]["summary"]
        h20_sm = res["causal_backtest"]["horizon_20d"]["summary"]
        self.assertGreaterEqual(h5_sm["avg_coverage_80_pct"], 74.0)
        self.assertGreaterEqual(h20_sm["avg_coverage_80_pct"], 70.0)
        scores = [t["crps_skill_vs_rw_pct"] for t in res["causal_backtest"]["horizon_5d"]["targets"]]
        self.assertAlmostEqual(h5_sm["avg_crps_skill_vs_rw_pct"], sum(scores) / len(scores), places=2)

    def test_p5_5_fixed_income_nss_30_etfs_and_all_12_channels_compliance(self) -> None:
        fi = fixed_income_valuation.evaluate_fixed_income_panoramic(REPO_ROOT, include_backtest=True)
        l1 = fi["layer1_sovereign_curves"]
        self.assertLess(l1["cn_curve"]["nss_rmse_bp"], 3.0)
        self.assertGreater(l1["cn_curve"]["nss_params"]["beta0"], 0.0)
        us_curve = l1["us_curve"]
        actual = us_curve["live_yields_pct"]
        fitted = us_curve["nss_params"]["fitted_yields_pct"]
        self.assertEqual(len(actual), len(fitted))
        rmse_bp = 100 * sqrt(sum((a - b) ** 2 for a, b in zip(actual, fitted)) / len(actual))
        self.assertAlmostEqual(us_curve["nss_rmse_bp"], rmse_bp, delta=0.01)
        self.assertLess(us_curve["nss_rmse_bp"], us_curve["dns_opt_rmse_bp"])
        self.assertGreater(l1["us_curve"]["nss_params"]["beta0"], 0.0)
        self.assertLess(l1["us_curve"]["tips_dns_rmse_bp"], 1.0)
        self.assertAlmostEqual(l1["fisher_identity_check"]["live_residual_bp"], 0.0, places=4)

        etfs = fi["layer3_etf_universe"]["etfs"]
        self.assertEqual(len(etfs), 30)
        self.assertGreater(etfs["511090"]["dv01_per_10k"], 2.2 * etfs["511260"]["dv01_per_10k"])
        self.assertGreater(etfs["511260"]["dv01_per_10k"], 5.0 * etfs["511580"]["dv01_per_10k"])
        self.assertGreater(
            etfs["VTIP"]["shock_plus25bp_breakeven_1y_pct"],
            etfs["SHY"]["shock_plus25bp_breakeven_1y_pct"],
        )
        self.assertLess(etfs["511180"]["ann_vol_pct"], etfs["511380"]["ann_vol_pct"])
        self.assertFalse(etfs["IB01"]["us_situs_estate_tax_flag"])
        self.assertTrue(etfs["SGOV"]["us_situs_estate_tax_flag"])

        # 12 channels dynamic compliance invariants
        ch_def = channel_scorer_v2.evaluate_all_12_channels(REPO_ROOT, fi_result=fi)
        self.assertEqual(ch_def["channel_count"], 12)
        self.assertTrue(ch_def["compliance_audit"]["zero_gold_leak_ok"])
        self.assertTrue(ch_def["compliance_audit"]["high_premium_161226_blocked_ok"])
        cb_reits = fi["layer4_cb_reit_repo"]["c_reits"]
        reits = ch_def["channels"]["c_reits"]
        self.assertNotIn("3.8%", str(reits))
        self.assertNotIn("到期归零", str(reits))
        self.assertNotIn("property_min_hurdle_pct", reits["actuarial_metrics"])
        self.assertAlmostEqual(
            fixed_income_valuation.reit_property_fair_yield(cn10y_pct=1.0)["fair_net_dist_hurdle_pct"], 3.2
        )
        changed_example = {**cb_reits, "franchise_zero_terminal_model": {
            "sample_14y_toll_energy": {"true_zero_terminal_irr_pct": 50.0},
        }}
        missing_index = {**cb_reits, "implied_ann_dist_yield_pct": None, "spread_vs_cn10y_bp": None}
        for reit_inputs in (changed_example, missing_index):
            fi_override = {**fi, "layer4_cb_reit_repo": {**fi["layer4_cb_reit_repo"], "c_reits": reit_inputs}}
            latest = channel_scorer_v2.evaluate_all_12_channels(REPO_ROOT, fi_result=fi_override)["channels"]
            self.assertEqual({k: v for k, v in latest.items() if k != "c_reits"},
                             {k: v for k, v in ch_def["channels"].items() if k != "c_reits"})
            if reit_inputs is changed_example:
                self.assertEqual(latest["c_reits"], reits)
            else:
                self.assertTrue(latest["c_reits"]["hard_locked"])
                self.assertIsNone(latest["c_reits"]["score"])
                self.assertEqual(latest["c_reits"]["recommended_products"], [])
        commodity_channel = ch_def["channels"]["commodity_etfs"]
        if fi["edition_id"] == "2026-12-02_1800":
            comps = commodity_channel["actuarial_metrics"]["fund_price_comparisons"]
            self.assertIsNone(comps["159985"]["premium_pct"])
            self.assertAlmostEqual(comps["159985"]["prior_nav_change_pct"], 8.21, places=2)
            self.assertEqual(comps["161226"]["prior_nav_change_pct"], 11.03)
            self.assertIsNone(comps["161226"]["premium_pct"])

        silver_quotes = {"day": fi["as_of_date"], "last_nav_date": fi["as_of_date"],
                         "code": "161226", "currency": "CNY", "close": 1.0}
        results = []
        for nav in (None, 1.0, 0.85):
            custom = channel_scorer_v2.evaluate_all_12_channels(
                REPO_ROOT, fi_result=fi, etf_inventory_override={"161226": {**silver_quotes, "nav": nav}}
            )["channels"]["commodity_etfs"]
            silver = next(p for p in custom["blocked_products"] if p["code"] == "161226")
            self.assertEqual((silver["status"], silver["lamp"]), ("hard_avoid", "red"))
            results.append(silver)
        self.assertEqual([p["premium_pct"] for p in results], [None, None, None])
        self.assertEqual(len({p["score"] for p in results}), 1)
        self.assertTrue(all("折溢价待核" in p["blocked_reason"] for p in results))
        funds = ch_def["channels"]["funds_wm"]
        self.assertIn("485111", funds["actuarial_metrics"]["public_fund_share_examples"])
        self.assertEqual(funds["recommended_products"], [])
        # Non-qualified investor hard-locked on private_funds_trust
        self.assertFalse(ch_def["channels"]["private_funds_trust"]["eligible"])
        self.assertEqual(ch_def["channels"]["private_funds_trust"]["score"], 0.0)
        self.assertEqual(ch_def["channels"]["private_funds_trust"]["lamp"], "red")

        # A single tax bracket is a scenario. The insurance and deposit thresholds remain separate.
        ch_low = channel_scorer_v2.evaluate_all_12_channels(
            REPO_ROOT,
            fi_result=fi,
            user_profile={
                "marginal_tax_pct": 0.0,
                "horizon_years": 5,
                "single_bank_deposit_rmb": 600000.0,
                "is_qualified_investor": False,
            },
        )
        pension = ch_low["channels"]["tax_advantaged_accounts"]
        self.assertEqual(pension["actuarial_metrics"]["eet_result"]["annual_tax_saved_rmb"], 0.0)
        self.assertFalse(pension["hard_locked"])
        self.assertNotIn("禁买", pension["summary_zh"])
        self.assertLess(ch_low["channels"]["savings_insurance"]["score"], 25.0)
        self.assertEqual(ch_low["channels"]["savings_insurance"]["lamp"], "red")
        self.assertEqual(ch_low["channels"]["large_cds"]["lamp"], "amber")

    def test_reits_scoring_requires_a_sealed_common_index_window(self) -> None:
        from scripts import non_equity_benchmarks
        from scripts.models_v2.cb_reit_input_evidence import reit_index_inputs

        current = fixed_income_valuation.evaluate_fixed_income_panoramic(REPO_ROOT, include_backtest=False)
        cutoff = current["layer1_sovereign_curves"]["curve_input_evidence"]["cutoff_cst"]
        first_receipt = non_equity_benchmarks.archive(REPO_ROOT, cutoff)[0]["captured_at"]
        before = (datetime.fromisoformat(first_receipt) - timedelta(microseconds=1)).isoformat()
        self.assertEqual(reit_index_inputs(REPO_ROOT, before), ({}, {}, {}))
        self.assertTrue(reit_index_inputs(REPO_ROOT, first_receipt)[2])
        entry = non_equity_benchmarks.archive(REPO_ROOT, cutoff)[-1]
        manifest, rows, books = non_equity_benchmarks.reopen(REPO_ROOT, entry)
        sources = manifest["sources"]
        url = sources["932006"]["url"]
        wrong_locations = (
            url.replace("www.csindex.com.cn", "example.com"),
            url.replace("932006", "932047"),
            url + "&indexCode=",
        )
        for location in wrong_locations:
            wrong = {**manifest, "sources": {**sources, "932006": {**sources["932006"], "url": location}}}
            with patch.object(non_equity_benchmarks, "reopen", return_value=(wrong, rows, books)):
                self.assertEqual(reit_index_inputs(REPO_ROOT, cutoff), ({}, {}, {}))
        l4 = current["layer4_cb_reit_repo"]
        index_rows = [r for r in l4["selected_cb_reit_inputs"] if r["code"] in {"932047", "932006"}]
        if current["edition_id"] == "2026-12-02_1800":
            self.assertEqual(l4["c_reits"]["aligned_window"]["sessions"], 150)
            self.assertEqual(l4["c_reits"]["aligned_window"]["end"], "2026-12-01")
            self.assertTrue(all(r["basis"] == "source_quote" and r["observed_at"] == "2026-12-01"
                                for r in index_rows))
        for inputs in (({}, {}, {}), (
            {"2026-09-01": 100, "2026-12-01": 102},
            {"2026-09-01": 100, "2026-12-01": 100},
            {code: {"basis": "source_quote"} for code in ("932047", "932006")},
        )):
            with patch.object(fixed_income_valuation, "reit_index_inputs", return_value=inputs):
                fixed = fixed_income_valuation.evaluate_fixed_income_panoramic(REPO_ROOT, include_backtest=False)
            evidence = fixed["layer4_cb_reit_repo"]
            self.assertIsNone(evidence["c_reits"]["implied_ann_dist_yield_pct"])
            if not inputs[0]:
                rows = [r for r in evidence["selected_cb_reit_inputs"] if r["code"] in {"932047", "932006"}]
                self.assertEqual([(r["basis"], r["value"]) for r in rows], [("missing", None)] * 2)

    def test_p5_6_unified_orchestrator_and_portal_panel_hygiene(self) -> None:
        rep = run_realtime_evaluation.run_evaluation(REPO_ROOT, include_backtest=False)
        self.assertEqual(rep["schema_version"], 2)
        gaa = rep["global_all_assets"]
        self.assertEqual(gaa["errors"], {})

        counts = gaa["universe_counts"]
        self.assertEqual(counts["equity_and_global_indices"], 35)
        self.assertEqual(counts["commodity_benchmarks"], 17)
        self.assertEqual(counts["sovereign_and_real_curve_nodes"], 8)
        self.assertEqual(counts["industry_sectors_total"], 54)
        self.assertEqual(counts["unique_etfs_evaluated"], 181)
        self.assertEqual(counts["core_stocks_total"], 231)
        self.assertEqual(counts["personal_channels_12"], 12)

        audit = gaa["global_compliance_audit"]
        self.assertTrue(audit["all_tracks_gold_lock_aligned"])
        self.assertTrue(audit["all_13_gold_etfs_locked_ok"])
        self.assertTrue(audit["crypto_pboc_42_readonly_ok"])
        self.assertTrue(audit["hk_00011_delisted_blocked_ok"])
        self.assertTrue(audit["channels_12_zero_gold_leak_ok"])
        self.assertTrue(audit["channels_12_high_prem_blocked_ok"])

        # Portal rendering hygiene (both compact homepage & full accuracy cockpit)
        for compact in (True, False):
            html_out = render_global_all_asset_panel(gaa, compact=compact)
            self.assertIn("global-all-asset-panel", html_out)
            self.assertNotIn("`", html_out)
            self.assertIsNone(
                re.search(
                    r"(?<![A-Za-z0-9_])(?:Tier\s*[0-3]|SSOT|RSI|Gate\s*[A-Z0-9]+|vol_only|ah_premium_radar)(?![A-Za-z0-9_])",
                    html_out,
                )
            )
            self.assertNotIn('class="filter-bar"', html_out)
            self.assertNotIn('class="rt-table"', html_out)
            self.assertNotIn("Annual_PE", html_out)
            self.assertNotIn("BTC_mNAV_ReadOnly", html_out)
            if not compact:
                self.assertIn("data-gaa-tabs", html_out)
                self.assertIn('role="tabpanel"', html_out)
                self.assertIn("美股与跨境 ETF", html_out)
                self.assertIn("12 大个人合规渠道本期评分", html_out)
                # Ensure live risk cone ranges & NSS RMSE & sovereign 20d bp cones rendered (not dashes!)
                self.assertRegex(html_out, r"\[-\d+\.\d+%, \+\d+\.\d+%\]")
                self.assertRegex(html_out, r"中国 9 期限 NSS 拟合误差 <strong>\d+\.\d+bp</strong>")
                self.assertRegex(html_out, r"\[[+-]\d+\.\d+, [+-]\d+\.\d+\]bp")
                # Safe cash defense MMFs must NOT be painted red chip-danger!
                self.assertNotIn('<span class="status-chip chip-danger">红灯现金防御盾', html_out)

        # Script-dir CLI mode smoke test (guards against parent-relative / scripts.* ImportError!)
        for cli in ("scripts/run_realtime_evaluation.py", "scripts/edition_data_bundle.py"):
            args = [sys.executable, str(REPO_ROOT / cli)]
            if "realtime_evaluation" in cli:
                args.append("--no-backtest")
            proc = subprocess.run(args, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"{cli} stderr: {proc.stderr[:400]}")


if __name__ == "__main__":
    unittest.main()

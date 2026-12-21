"""Offline unit tests for P2-E: Top-12 L1 official providers, L4 sunset registry & derived signals."""

from __future__ import annotations

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import unittest
from unittest import mock
from urllib.parse import quote

from scripts.gir_core import http_transport
from scripts.providers import cboe, cffex, eia_fallback, fred, l1_official_pack, l1_registry

REPO_ROOT = Path(__file__).resolve().parents[1]


def _fake_receipt(url: str, body: bytes) -> http_transport.FetchReceipt:
    return http_transport.FetchReceipt(
        url=http_transport.redact_secrets(url),
        received_at="2026-12-06T12:00:00+00:00",
        source_sha256=sha256(body).hexdigest(),
        byte_length=len(body),
    )


class L1AndL4RegistryTests(unittest.TestCase):
    def test_top12_l1_registry_completeness(self) -> None:
        summary = l1_registry.registry_summary()
        self.assertEqual(summary["l1_official_count"], 12)
        self.assertEqual(len(l1_registry.L1_OFFICIAL_SOURCES), 12)
        ranks = sorted(entry["rank"] for entry in l1_registry.L1_OFFICIAL_SOURCES.values())
        self.assertEqual(ranks, list(range(1, 13)))
        for src_id, spec in l1_registry.L1_OFFICIAL_SOURCES.items():
            with self.subTest(src_id=src_id):
                self.assertEqual(spec["id"], src_id)
                self.assertEqual(spec["tier"], "L1_official")
                self.assertTrue(spec["urls"])
                self.assertTrue(spec["latency_tag"])
                self.assertTrue(spec["pit_release_clock"])
                self.assertTrue(spec["parser_module"])
                self.assertTrue(spec["parser_fn"])
                self.assertIsInstance(spec["pit_lag_days"], int)
                self.assertEqual(l1_registry.get_l1_source(src_id)["id"], src_id)

    def test_l4_sunset_registry_has_all_10_entries_and_blocks_cor1m(self) -> None:
        expected_10 = {
            "northbound_daily_flow",
            "hkex_ccass_di_bulk",
            "comex_vault_direct",
            "krx_data_daily",
            "nse_india_fii_dii",
            "szse_etf_pcf_xml",
            "chinabond_full_credit_curves",
            "dce_direct_and_cboe_cor1m",
            "paywalled_terminals_and_reddit",
            "full_pool_same_day_offshore_nav",
        }
        self.assertEqual(set(l1_registry.L4_SUNSET_REGISTRY.keys()), expected_10)
        self.assertTrue(l1_registry.registry_summary()["all_l4_status_valid"])
        for sid, entry in l1_registry.L4_SUNSET_REGISTRY.items():
            with self.subTest(sunset_id=sid):
                self.assertEqual(entry["status"], "out_of_scope_l4_sunset")
                self.assertTrue(entry["reason"])
                self.assertTrue(entry["replacement"])
                self.assertEqual(l1_registry.get_l4_sunset_entry(sid)["status"], "out_of_scope_l4_sunset")

        cor1m_hit = l1_registry.is_sunset_endpoint(
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/COR1M_History.csv"
        )
        self.assertIsNotNone(cor1m_hit)
        self.assertEqual(cor1m_hit["id"], "dce_direct_and_cboe_cor1m")

        comex_hit = l1_registry.is_sunset_endpoint(
            "https://www.cmegroup.com/delivery_reports/Gold_Stocks.xls"
        )
        self.assertIsNotNone(comex_hit)
        self.assertEqual(comex_hit["id"], "comex_vault_direct")
        self.assertIsNone(l1_registry.is_sunset_endpoint("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"))

    def test_wave2_extended_l1_official_sources_and_top12_compat(self) -> None:
        expected_ext = {
            "treasury_dts_tga",
            "cftc_disaggregated_cot",
            "bis_sdmx_v2",
            "boj_stat_api",
            "safe_gold_reserves",
            "imf_datamapper",
            "pboc_tsf_m2",
            "amfi_india_nav",
        }
        self.assertEqual(set(l1_registry.L1_EXTENDED_OFFICIAL_SOURCES.keys()), expected_ext)
        summary = l1_registry.registry_summary()
        self.assertEqual(summary["l1_official_count"], 12)
        self.assertEqual(summary["l1_extended_count"], 8)
        self.assertEqual(summary["l1_total_official_count"], 20)
        all_l1 = l1_registry.all_l1_official_sources()
        self.assertEqual(len(all_l1), 20)
        for sid in expected_ext:
            with self.subTest(extended_id=sid):
                spec = l1_registry.get_l1_source(sid)
                self.assertEqual(spec["tier"], "L1_official")
                self.assertEqual(spec["auth"], "none")
                self.assertTrue(spec["urls"])
                self.assertTrue(spec["pit_release_clock"])
                self.assertIsInstance(spec["pit_lag_days"], int)

        # Verify ALL 8 extended sources bind to real exported parsers in l1_official_pack
        expected_bindings = {
            "treasury_dts_tga": "parse_treasury_dts_tga_json",
            "cftc_disaggregated_cot": "parse_cftc_disaggregated_cot_json",
            "bis_sdmx_v2": "parse_bis_sdmx_v2_series",
            "boj_stat_api": "parse_boj_stat_series",
            "safe_gold_reserves": "parse_safe_gold_reserves",
            "imf_datamapper": "parse_imf_datamapper_json",
            "pboc_tsf_m2": "parse_pboc_tsf_m2",
            "amfi_india_nav": "parse_amfi_india_nav_txt",
        }
        for sid, fn_name in expected_bindings.items():
            self.assertEqual(l1_registry.L1_EXTENDED_OFFICIAL_SOURCES[sid]["parser_module"], "scripts.providers.l1_official_pack")
            self.assertEqual(l1_registry.L1_EXTENDED_OFFICIAL_SOURCES[sid]["parser_fn"], fn_name)
            self.assertIn(fn_name, l1_official_pack.__all__)
            self.assertTrue(callable(getattr(l1_official_pack, fn_name)))

    def test_wave2_extended_parsers_cftc_disagg_bis_sdmx_v2_and_boj(self) -> None:
        # 1. CFTC Disaggregated COT JSON (Managed Money + Producer/Merchant + OI + WoW + lag_days=3)
        disagg_rows = [
            {
                "report_date_as_yyyy_mm_dd": "2026-11-24T00:00:00.000",
                "cftc_contract_market_code": "088691",
                "market_and_exchange_names": "GOLD - COMMODITY EXCHANGE INC.",
                "open_interest_all": "500000",
                "m_money_positions_long_all": "210000",
                "m_money_positions_short_all": "40000",
                "prod_merc_positions_long_all": "60000",
                "prod_merc_positions_short_all": "180000",
            },
            {
                "report_date_as_yyyy_mm_dd": "2026-12-01T00:00:00.000",
                "cftc_contract_market_code": "088691",
                "market_and_exchange_names": "GOLD - COMMODITY EXCHANGE INC.",
                "open_interest_all": "520000",
                "m_money_positions_long_all": "230000",
                "m_money_positions_short_all": "35000",
                "prod_merc_positions_long_all": "55000",
                "prod_merc_positions_short_all": "190000",
            },
        ]
        cot = l1_official_pack.parse_cftc_disaggregated_cot_json(disagg_rows)
        self.assertEqual(cot["lag_days"], 3)
        self.assertEqual(cot["latest_report_date"], "2026-12-01")
        gold = cot["contracts"]["088691"]
        self.assertEqual(gold["earliest_pit_available_date"], "2026-12-04")
        self.assertEqual(gold["m_money_net"], 195_000)
        self.assertEqual(gold["m_money_net_wow"], 25_000)
        self.assertEqual(gold["prod_merc_net"], -135_000)
        self.assertEqual(gold["prod_merc_net_wow"], -15_000)
        self.assertAlmostEqual(gold["m_money_net_oi_pct"], round(195_000 / 520_000 * 100.0, 2))

        # 2. BIS SDMX v2 (SDMX-JSON 2.0 `structures` plural AND SDMX-CSV `TIME_PERIOD`/`OBS_VALUE`)
        bis_json_v2 = {
            "meta": {"schema": "sdmx-json-2.0"},
            "data": {
                "structures": [
                    {
                        "dimensions": {
                            "observation": [
                                {
                                    "id": "TIME_PERIOD",
                                    "values": [{"id": "2026-10"}, {"id": "2026-11"}],
                                }
                            ]
                        }
                    }
                ],
                "dataSets": [
                    {
                        "structure": 0,
                        "series": {
                            "0:0:0": {"observations": {"0": ["4.50"], "1": ["4.25"]}},
                        },
                    }
                ],
            },
        }
        bis_parsed_json = l1_official_pack.parse_bis_sdmx_v2_series(bis_json_v2)
        self.assertEqual(bis_parsed_json["source"], "bis_sdmx_v2")
        self.assertEqual(bis_parsed_json["latest_by_series"]["0:0:0"], ("2026-11", 4.25))

        bis_csv = (
            "DATAFLOW,FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\n"
            "BIS:WS_CBPOL(1.0),M,US,2026-10,4.50\n"
            "BIS:WS_CBPOL(1.0),M,US,2026-11,4.25\n"
            "BIS:WS_CBPOL(1.0),M,JP,2026-11,0.50\n"
        )
        bis_parsed_csv = l1_official_pack.parse_bis_sdmx_v2_series(bis_csv)
        self.assertEqual(bis_parsed_csv["series_count"], 2)
        self.assertEqual(bis_parsed_csv["latest_by_series"]["BIS:WS_CBPOL(1.0).M.US"], ("2026-11", 4.25))
        self.assertEqual(bis_parsed_csv["latest_by_series"]["BIS:WS_CBPOL(1.0).M.JP"], ("2026-11", 0.50))

        # 3. Bank of Japan CSV and HTML tables (policy rate & 10Y JGB yield)
        boj_csv = (
            "Bank of Japan Time-Series Data\n"
            "Date,Policy Rate (%),JGB 10Y Yield (%)\n"
            "2026/10,0.50,1.08\n"
            "2026/11,0.75,1.22\n"
        )
        boj_parsed_csv = l1_official_pack.parse_boj_stat_series(boj_csv)
        self.assertEqual(boj_parsed_csv["format"], "csv")
        self.assertEqual(boj_parsed_csv["latest_by_series"]["Policy Rate (%)"], ("2026-11", 0.75))
        self.assertEqual(boj_parsed_csv["latest_by_series"]["JGB 10Y Yield (%)"], ("2026-11", 1.22))

        boj_html = (
            "<html><body><table>"
            "<tr><th>Period</th><th>Uncollateralized Overnight Call Rate</th><th>10-Year JGB Yield</th></tr>"
            "<tr><td>2026/11/28</td><td>0.48</td><td>1.18</td></tr>"
            "<tr><td>2026/12/04</td><td>0.73</td><td>1.24</td></tr>"
            "</table></body></html>"
        )
        boj_parsed_html = l1_official_pack.parse_boj_stat_series(boj_html)
        self.assertEqual(boj_parsed_html["format"], "html")
        self.assertEqual(
            boj_parsed_html["latest_by_series"]["Uncollateralized Overnight Call Rate"],
            ("2026-12-04", 0.73),
        )
        self.assertEqual(boj_parsed_html["latest_by_series"]["10-Year JGB Yield"], ("2026-12-04", 1.24))


class CboeExtensionAndSpdr11CorrTests(unittest.TestCase):
    def test_cboe_urls_include_new_l1_series_and_exclude_cor1m(self) -> None:
        expected_symbols = {"VIX", "VIX1D", "VIX9D", "VIX3M", "VIX6M", "VVIX", "SKEW", "VXN", "GVZ", "OVX"}
        self.assertTrue(expected_symbols.issubset(set(cboe.CBOE_URLS.keys())))
        self.assertNotIn("COR1M", cboe.CBOE_URLS)
        cboe_src = (REPO_ROOT / "scripts/providers/cboe.py").read_text(encoding="utf-8")
        self.assertNotIn("COR1M_History.csv", cboe_src)
        with self.assertRaisesRegex(ValueError, "L4 sunset"):
            cboe.fetch_cboe_series("COR1M")

        sample_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n12/03/2026,18.0,19.5,17.5,18.8\n12/04/2026,18.5,20.2,18.1,19.6\n"
        parsed_map = {sym: cboe.parse_cboe_csv(sample_csv, sym) for sym in ("VIX", "VIX1D", "VIX3M", "VXN", "GVZ", "OVX")}
        regime = cboe.compute_vol_surface_regime(parsed_map)
        self.assertEqual(regime["vix1d"], 19.6)
        self.assertEqual(regime["vxn"], 19.6)
        self.assertEqual(regime["gvz"], 19.6)
        self.assertEqual(regime["ovx"], 19.6)
        self.assertAlmostEqual(regime["vix1d_to_vix"], 1.0, places=4)

    def test_spdr11_realized_correlation_crisis_and_dispersion(self) -> None:
        base_ret = [math.sin(i * 0.6) * 0.015 for i in range(25)]
        crisis_inputs = {code: list(base_ret) for code in cboe.SPDR_11_SECTORS}
        res_crisis = cboe.compute_spdr11_realized_correlation(crisis_inputs, window=20)
        self.assertEqual(res_crisis["status"], "ok")
        self.assertEqual(res_crisis["sector_count"], 11)
        self.assertEqual(res_crisis["pair_count"], 55)
        self.assertAlmostEqual(res_crisis["avg_correlation"], 1.0, places=4)
        self.assertAlmostEqual(res_crisis["implied_cor1m_equiv_pct"], 100.0, places=2)
        self.assertEqual(res_crisis["regime"], "crisis_correlation_spike")
        self.assertEqual(res_crisis["missing_sectors"], [])

        # Orthogonal / phase-shifted dated returns -> low correlation
        dates = [f"2026-11-{d:02d}" for d in range(1, 26)]
        dispersed_inputs = {}
        for idx, code in enumerate(cboe.SPDR_11_SECTORS):
            freq = (idx + 1) * 0.85
            dispersed_inputs[code] = [(dates[t], math.cos(freq * (t + 1)) * 0.01) for t in range(25)]
        res_disp = cboe.compute_spdr11_realized_correlation(dispersed_inputs, window=20)
        self.assertEqual(res_disp["status"], "ok")
        self.assertEqual(res_disp["as_of_date"], "2026-11-25")
        self.assertLess(res_disp["avg_correlation"], 0.25)
        self.assertEqual(res_disp["regime"], "dispersed_stock_pickers")

        # Insufficient history
        short_res = cboe.compute_spdr11_realized_correlation({"XLK": [0.01, -0.01], "XLF": [0.02, -0.02]}, window=20)
        self.assertEqual(short_res["status"], "insufficient_history")
        self.assertIsNone(short_res["avg_correlation"])

        with self.assertRaises(ValueError):
            cboe.compute_spdr11_realized_correlation(crisis_inputs, window=1)


class FredMacro32AndAnalyticsTests(unittest.TestCase):
    def test_fred_32_series_catalog_and_dfii10_10y_helper(self) -> None:
        self.assertEqual(len(fred.ACTIVE_MACRO_32_SERIES), 32)
        required = {
            "WALCL", "WRESBAL", "WTREGEN", "RRPONTSYD", "THREEFYTP10", "T5YIFR",
            "MORTGAGE30US", "A091RC1Q027SBEA", "W006RC1Q027SBEA", "SAUPZPIOILBEGUSD", "DFII10",
        }
        self.assertTrue(required.issubset(set(fred.ACTIVE_MACRO_32_SERIES)))
        for sid in fred.ACTIVE_MACRO_32_SERIES:
            self.assertIn(sid, fred.CATALOG)

        self.assertEqual(fred.dfii10_10y_start_date("2026-12-06", years=10), "2016-12-05")
        fake_csv = b"observation_date,DFII10\n2016-12-06,0.45\n2026-12-04,2.05\n"
        with mock.patch.object(fred, "fetch_bytes", return_value=(fake_csv, _fake_receipt("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFII10", fake_csv))) as m_fetch:
            pts, rec = fred.fetch_dfii10_10y_history(as_of_date="2026-12-06")
            self.assertEqual(pts[-1], ("2026-12-04", 2.05))
            self.assertIn("cosd=2016-12-05", m_fetch.call_args.args[0])
            self.assertEqual(rec.byte_length, len(fake_csv))

    def test_fed_net_liquidity_scalar_and_causal_series(self) -> None:
        # Scalar: WALCL=6,800,000 USD_M (6800B) - TGA=800,000 USD_M (800B) - RRP=200 USD_B = 5800B
        res = fred.compute_fed_net_liquidity(6_800_000.0, 800_000.0, 200.0)
        self.assertEqual(res["status"], "ok")
        self.assertAlmostEqual(res["net_liquidity_usd_b"], 5800.0, places=3)
        self.assertAlmostEqual(res["net_liquidity_usd_m"], 5_800_000.0, places=2)
        self.assertAlmostEqual(res["net_liquidity_usd_t"], 5.8, places=4)

        # Time-series PIT causal alignment (future TGA spike on Dec 10 must not affect Dec 03)
        walcl_s = [
            ("2026-11-05", 6_900_000.0),
            ("2026-11-12", 6_880_000.0),
            ("2026-11-19", 6_850_000.0),
            ("2026-11-26", 6_830_000.0),
            ("2026-12-03", 6_800_000.0),
        ]
        tga_s = [("2026-11-01", 700_000.0), ("2026-12-03", 800_000.0), ("2026-12-10", 999_000.0)]
        rrp_s = [("2026-11-01", 250.0), ("2026-12-03", 200.0), ("2026-12-10", 50.0)]
        ts = fred.compute_fed_net_liquidity(walcl_s, tga_s, rrp_s)
        self.assertEqual(ts["as_of_date"], "2026-12-03")
        self.assertAlmostEqual(ts["net_liquidity_usd_b"], 5800.0, places=3)
        # 2026-11-05 net = 6900 - 700 - 250 = 5950 -> 4w delta = 5800 - 5950 = -150
        self.assertAlmostEqual(ts["delta_4w_usd_b"], -150.0, places=3)

    def test_us_fiscal_dominance_ratio_and_macro_pack(self) -> None:
        res_high = fred.compute_us_fiscal_dominance_ratio(1150.0, 3200.0)
        self.assertAlmostEqual(res_high["ratio_pct"], 35.94, places=2)
        self.assertEqual(res_high["regime"], "acute_fiscal_dominance")

        res_low = fred.compute_us_fiscal_dominance_ratio(500.0, 3500.0)
        self.assertEqual(res_low["regime"], "contained_debt_service")

        # Time-series YoY check
        intr_s = [
            ("2025-07-01", 950.0),
            ("2025-10-01", 1000.0),
            ("2026-01-01", 1050.0),
            ("2026-04-01", 1100.0),
            ("2026-07-01", 1140.0),
        ]
        tax_s = [("2025-07-01", 3200.0), ("2026-07-01", 3200.0)]
        ts_fd = fred.compute_us_fiscal_dominance_ratio(intr_s, tax_s)
        self.assertEqual(ts_fd["as_of_date"], "2026-07-01")
        self.assertAlmostEqual(ts_fd["yoy_change_pp"], round((1140 - 950) / 3200 * 100, 2), places=1)

        # Mocked macro pack with derived calculations
        mock_data = {
            "WALCL": [("2026-12-03", 6_800_000.0)],
            "WTREGEN": [("2026-12-03", 800_000.0)],
            "RRPONTSYD": [("2026-12-03", 200.0)],
            "A091RC1Q027SBEA": [("2026-07-01", 1150.0)],
            "W006RC1Q027SBEA": [("2026-07-01", 3200.0)],
        }
        with mock.patch.object(
            fred,
            "fetch_series",
            side_effect=lambda sid, **_: (mock_data[sid], _fake_receipt(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", b"x")),
        ):
            pack = fred.fetch_macro_pack(list(mock_data.keys()))
        self.assertEqual(pack["succeeded_count"], 5)
        self.assertAlmostEqual(pack["derived"]["fed_net_liquidity"]["net_liquidity_usd_b"], 5800.0, places=2)
        self.assertEqual(pack["derived"]["us_fiscal_dominance"]["regime"], "acute_fiscal_dominance")

    def test_fred_macro_pack_redacts_raw_and_encoded_api_key(self) -> None:
        secret = "FRED+Secret/Key=987654"
        encoded = quote(secret, safe="")
        self.assertNotEqual(secret, encoded)
        err_map = {
            "DGS10": RuntimeError(
                f"HTTP 400 on https://api.stlouisfed.org/fred/series/observations?series_id=DGS10&api_key={encoded}"
            ),
            "DFII10": RuntimeError(f"Rejected raw credential {secret} and encoded {encoded}"),
        }
        with mock.patch.dict(os.environ, {"FRED_API_KEY": secret}):
            with mock.patch.object(
                fred,
                "fetch_series",
                side_effect=lambda sid, **_: (_ for _ in ()).throw(err_map[sid]),
            ):
                pack = fred.fetch_macro_pack(["DGS10", "DFII10"], max_workers=1)
        self.assertEqual(pack["succeeded_count"], 0)
        self.assertEqual(set(pack["errors"].keys()), {"DGS10", "DFII10"})
        dumped = json.dumps(pack)
        self.assertNotIn(secret, dumped)
        self.assertNotIn(encoded, dumped)
        self.assertIn("REDACTED", pack["errors"]["DGS10"])
        self.assertIn("REDACTED", pack["errors"]["DFII10"])


class L1OfficialPackParsersTests(unittest.TestCase):
    def test_1_hkex_daily_short_selling(self) -> None:
        html = """<html><body><pre>
        DATE : 04 DEC 2026
        MAIN BOARD QUOTATIONS
        </pre>
        <a name = "short_selling"></a><pre>
        SHORT SELLING TURNOVER - MAIN BOARD
          CODE   NAME OF STOCK               SHARES         TURNOVER ($)
        -----------------------------------------------------------------
           700   TENCENT                    2,500,000      1,025,000,000
          9988   BABA-W                     8,000,000        720,000,000
        %80700   TENCENT-R                    100,000         38,000,000
        TOTAL SHORT SELLING TURNOVER (HKD) :              1,745,000,000
        </pre><a name = "other_info"></a></body></html>"""
        parsed = l1_official_pack.parse_hkex_daily_short_selling(html)
        self.assertTrue(parsed["found"])
        self.assertEqual(parsed["extra_http_requests"], 0)
        self.assertEqual(parsed["trade_date"], "2026-12-04")
        self.assertEqual(parsed["stock_count"], 3)
        self.assertEqual(parsed["by_ticker"]["00700.HK"]["shares"], 2_500_000)
        self.assertEqual(parsed["by_ticker"]["80700.HK"]["currency"], "CNY")
        self.assertAlmostEqual(parsed["total_short_turnover_hkd"], 1_745_000_000.0)
        self.assertAlmostEqual(parsed["total_short_turnover_cny"], 38_000_000.0)
        self.assertAlmostEqual(parsed["reported_total_hkd"], 1_745_000_000.0)

    def test_2_hkex_southbound_daily(self) -> None:
        js = """tabData = [
          {"id": 0, "market": "SSE Northbound", "date": "2026-12-04", "content": []},
          {
            "id": 1, "market": "SSE Southbound", "date": "2026-12-04",
            "content": [
              {"style": 1, "table": {"tr": [
                {"td": [["Total Trade Value", "30,000.00"]]},
                {"td": [["Buy Trade Value", "18,000.00"]]},
                {"td": [["Sell Trade Value", "12,000.00"]]}
              ]}},
              {"style": 2, "table": {"tr": [
                {"td": [["1", "700", "TENCENT", "1,500,000,000", "900,000,000", "2,400,000,000"]]}
              ]}}
            ]
          },
          {
            "id": 3, "market": "SZSE Southbound", "date": "2026-12-04",
            "content": [
              {"style": 1, "table": {"schema": [["Total Trade Value", "Buy Trade Value", "Sell Trade Value"]], "tr": [
                {"td": [["20,000.00"]]},
                {"td": [["11,500.00"]]},
                {"td": [["8,500.00"]]}
              ]}},
              {"style": 2, "table": {"tr": [
                {"td": [["1", "700", "TENCENT", "800,000,000", "400,000,000", "1,200,000,000"]]},
                {"td": [["2", "9988", "BABA-W", "900,000,000", "700,000,000", "1,600,000,000"]]}
              ]}}
            ]
          }
        ];"""
        parsed = l1_official_pack.parse_hkex_southbound_daily(js)
        self.assertEqual(parsed["trade_date"], "2026-12-04")
        self.assertEqual(parsed["northbound_daily_status"], "out_of_scope_l4_sunset")
        self.assertAlmostEqual(parsed["combined_buy_hkd_m"], 29500.0)
        self.assertAlmostEqual(parsed["combined_sell_hkd_m"], 20500.0)
        self.assertAlmostEqual(parsed["combined_net_flow_hkd_m"], 9000.0)
        self.assertEqual(parsed["combined_top10_actives"][0]["ticker"], "00700.HK")
        self.assertAlmostEqual(parsed["combined_top10_actives"][0]["net_hkd"], 1_000_000_000.0)

    def test_3_sfc_weekly_short_csv_mandatory_7d_lag(self) -> None:
        csv_text = (
            "Date,Stock Code,Stock Name,Aggregated Reportable Short Positions (Shares),Aggregated Reportable Short Positions (HK$)\n"
            "27/11/2026,700,TENCENT,50000000,20500000000\n"
            "27/11/2026,9988,BABA-W,120000000,10800000000\n"
        )
        parsed = l1_official_pack.parse_sfc_weekly_short_csv(csv_text)
        self.assertEqual(parsed["lag_days"], 7)
        self.assertEqual(parsed["pit_lag_days"], 7)
        self.assertEqual(parsed["snapshot_date"], "2026-11-27")
        self.assertEqual(parsed["earliest_pit_available_date"], "2026-12-04")
        self.assertEqual(parsed["by_ticker"]["00700.HK"]["lag_days"], 7)
        self.assertAlmostEqual(parsed["total_short_value_hkd"], 31_300_000_000.0)

    def test_4_hkma_liquidity_pack_offline_and_fetch(self) -> None:
        ib_payload = {
            "result": {
                "records": [{
                    "end_of_date": "2026-12-04",
                    "discount_window_activities": 1250.5,
                    "disc_win_base_rate": 4.75,
                    "hibor_overnight": 4.10,
                    "hibor_fixing_1m": 4.25,
                    "hibor_fixing_3m": 4.35,
                    "closing_balance": 44800.0,
                    "closing_balance_f1": 44900.0,
                }]
            }
        }
        mb_payload = {
            "result": {
                "records": [{
                    "end_of_date": "2026-12-04",
                    "interest_payment": 320.25,
                    "efbn_outstanding": 1320000.0,
                }]
            }
        }
        with mock.patch.object(
            http_transport,
            "fetch_json",
            side_effect=[
                (ib_payload, _fake_receipt(l1_official_pack.HKMA_INTERBANK_URL, b"{}")),
                (mb_payload, _fake_receipt(l1_official_pack.HKMA_MONETARY_BASE_URL, b"{}")),
            ],
        ):
            pack = l1_official_pack.fetch_hkma_liquidity_pack()
        self.assertTrue(pack["ok"])
        self.assertEqual(pack["as_of_date"], "2026-12-04")
        self.assertAlmostEqual(pack["discount_window_activities_hkd_m"], 1250.5)
        self.assertTrue(pack["discount_window_stress"])
        self.assertAlmostEqual(pack["efbn_interest_payment_hkd_m"], 320.25)
        self.assertEqual(set(pack["receipts"].keys()), {"interbank_liquidity", "monetary_base"})

    def test_5_cffex_rtj_div_adjusted_basis_and_ccpm_shortname(self) -> None:
        rtj_csv = (
            "合约代码,今开盘,最高价,最低价,成交量,成交额,持仓量,今收盘,今结算\n"
            "IF2612,3950,3980,3940,85000,100000000,120000,3960.0,3960.0\n"
            "IH2612,2650,2670,2640,42000,50000000,65000,2660.0,2660.0\n"
            "IC2612,5700,5750,5680,70000,80000000,98000,5710.0,5710.0\n"
            "IM2612,6050,6100,6020,90000,95000000,115000,6060.0,6060.0\n"
        )
        ccpm_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <settlement>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261204</tradingday><datatypeid>1</datatypeid><shortname>中信期货</shortname><volume>18000</volume><varvolume>1200</varvolume></data>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261204</tradingday><datatypeid>2</datatypeid><shortname>中信期货</shortname><volume>22000</volume><varvolume>-400</varvolume></data>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261204</tradingday><datatypeid>2</datatypeid><shortname>国泰君安</shortname><volume>15000</volume><varvolume>900</varvolume></data>
        </settlement>"""
        parsed = l1_official_pack.parse_cffex_rtj_and_ccpm(
            rtj_csv,
            ccpm_xml,
            spot_prices={"IF": 4000.0, "IH": 2670.0, "IC": 5750.0, "IM": 6120.0},
            expected_div_points={"IF": 25.0, "IH": 10.0, "IC": 15.0, "IM": 10.0},
        )
        self.assertEqual(parsed["trade_date"], "2026-12-04")
        if_basis = parsed["basis_by_product"]["IF"]
        # Raw basis = 3960 - 4000 = -40; div-adjusted = -40 + 25 = -15
        self.assertAlmostEqual(if_basis["raw_basis"], -40.0)
        self.assertAlmostEqual(if_basis["div_adjusted_basis"], -15.0)
        self.assertEqual(if_basis["expiry_date"], "2026-12-18")  # 3rd Friday of Dec 2026
        self.assertEqual(if_basis["days_to_expiry"], 14)

        citic = parsed["positioning_by_product"]["IF"]["by_member"]["中信期货"]
        self.assertEqual(citic["net_oi"], -4000)
        self.assertEqual(citic["net_delta"], 1600)  # +1200 long_delta - (-400 short_delta)
        self.assertEqual(parsed["positioning_by_product"]["IF"]["top_net_delta_buyers"][0]["shortname"], "中信期货")

    def test_6_national_team_big12_flow_and_margin_turnover_regime(self) -> None:
        self.assertEqual(len(l1_official_pack.NATIONAL_TEAM_BIG12_ETFS), 12)
        etf_doc = json.loads((REPO_ROOT / "equity/state/etf_universe.json").read_text(encoding="utf-8"))
        universe_codes = {str(e.get("code") or "").strip() for e in etf_doc.get("etfs") or [] if isinstance(e, dict)}
        self.assertTrue(
            set(l1_official_pack.NATIONAL_TEAM_BIG12_ETFS.keys()).issubset(universe_codes),
            f"Big-12 codes missing from etf_universe.json: {set(l1_official_pack.NATIONAL_TEAM_BIG12_ETFS) - universe_codes}",
        )
        shares_map = {
            code: {"prev_shares": 10_000_000_000, "curr_shares": 10_200_000_000, "nav": 3.5}
            for code in l1_official_pack.NATIONAL_TEAM_BIG12_ETFS
        }
        flow = l1_official_pack.compute_national_team_big12_flow(shares_map)
        self.assertEqual(flow["covered_count"], 12)
        self.assertEqual(flow["missing_codes"], [])
        # Each ETF: +200M shares * 3.5 = +7.0 亿元; x12 = +84.0 亿元
        self.assertAlmostEqual(flow["total_net_flow_cny_100m"], 84.0, places=2)
        self.assertEqual(flow["intervention_signal"], "heavy_support_inflow")
        self.assertAlmostEqual(flow["by_index_bucket_100m"]["csi300"], 14.0, places=2)
        self.assertAlmostEqual(flow["by_index_bucket_100m"]["csia500"], 28.0, places=2)
        self.assertAlmostEqual(flow["by_index_bucket_100m"]["chinext"], 14.0, places=2)

        self.assertEqual(l1_official_pack.MARGIN_TURNOVER_THRESHOLDS, (8.0, 10.0, 11.0))
        self.assertEqual(l1_official_pack.classify_margin_turnover_regime(7.2)["regime"], "cold")
        self.assertEqual(l1_official_pack.classify_margin_turnover_regime(9.1)["regime"], "normal")
        self.assertEqual(l1_official_pack.classify_margin_turnover_regime(10.5)["regime"], "hot")
        self.assertEqual(l1_official_pack.classify_margin_turnover_regime(11.8)["regime"], "overheat")

    def test_7_nyfed_and_treasury_qra_pack(self) -> None:
        repo_p = {"repo": {"operations": [
            {"operationDate": "2026-12-04", "operationType": "Reverse Repo", "totalAmtAccepted": 185_000_000_000, "participatingCpty": 48},
            {"operationDate": "2026-12-04", "operationType": "Repo", "totalAmtAccepted": 2_000_000_000, "participatingCpty": 3},
        ]}}
        soma_p = {"soma": {"summary": [
            {"asOfDate": "2026-11-25", "total": "6480000000000", "bills": "200000000000", "notesbonds": "4000000000000", "tips": "300000000000", "mbs": "1980000000000"},
            {"asOfDate": "2026-12-02", "total": "6450000000000", "bills": "195000000000", "notesbonds": "3990000000000", "tips": "300000000000", "mbs": "1965000000000"},
        ]}}
        pd_p = {"pd": {"timeseries": [{"asofdate": "2026-11-26", "keyid": "PDPOSGST-TOT", "value": "295000"}]}}
        mspd_p = {"data": [
            {"record_date": "2026-11-30", "security_type_desc": "Bills", "total_mil_amt": "6200000.0"},
            {"record_date": "2026-11-30", "security_type_desc": "Total Marketable", "total_mil_amt": "28000000.0"},
        ]}
        with mock.patch.object(
            http_transport,
            "fetch_json",
            side_effect=[
                (repo_p, _fake_receipt(l1_official_pack.NYFED_REPO_URL, b"{}")),
                (soma_p, _fake_receipt(l1_official_pack.NYFED_SOMA_URL, b"{}")),
                (pd_p, _fake_receipt(l1_official_pack.NYFED_PRIMARY_DEALERS_URL, b"{}")),
                (mspd_p, _fake_receipt(l1_official_pack.TREASURY_MSPD_TABLE1_URL, b"{}")),
            ],
        ):
            pack = l1_official_pack.fetch_nyfed_and_qra_pack()
        self.assertTrue(pack["ok"])
        self.assertAlmostEqual(pack["data"]["nyfed_repo"]["latest_on_rrp"]["accepted_usd_b"], 185.0)
        self.assertAlmostEqual(pack["data"]["nyfed_soma"]["weekly_change_usd_b"], -30.0)
        self.assertEqual(pack["data"]["nyfed_primary_dealers"]["pit_lag_days"], 8)
        self.assertAlmostEqual(pack["data"]["treasury_mspd_qra"]["bills_share_pct"], 22.14, places=2)
        self.assertTrue(pack["data"]["treasury_mspd_qra"]["above_tbac_20pct_guideline"])

    def test_8_cftc_tff_json(self) -> None:
        payload = [
            {
                "report_date_as_yyyy_mm_dd": "2026-11-24T00:00:00.000",
                "cftc_contract_market_code": "13874A",
                "market_and_exchange_names": "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE",
                "open_interest_all": "2100000",
                "lev_money_positions_long": "300000",
                "lev_money_positions_short": "450000",
                "asset_mgr_positions_long": "1200000",
                "asset_mgr_positions_short": "500000",
            },
            {
                "report_date_as_yyyy_mm_dd": "2026-12-01T00:00:00.000",
                "cftc_contract_market_code": "13874A",
                "market_and_exchange_names": "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE",
                "open_interest_all": "2000000",
                "lev_money_positions_long": "320000",
                "lev_money_positions_short": "420000",
                "asset_mgr_positions_long": "1250000",
                "asset_mgr_positions_short": "450000",
            },
        ]
        parsed = l1_official_pack.parse_cftc_tff_json(payload)
        self.assertEqual(parsed["lag_days"], 3)
        spx = parsed["contracts"]["13874A"]
        self.assertEqual(spx["earliest_pit_available_date"], "2026-12-04")
        self.assertEqual(spx["lev_money_net"], -100_000)
        self.assertEqual(spx["asset_mgr_net"], 800_000)
        self.assertEqual(spx["lev_money_net_wow"], 50_000)
        self.assertAlmostEqual(spx["lev_money_net_oi_pct"], -5.0)

    def test_9_prediction_market_odds_strict_l2_tag(self) -> None:
        poly = [{
            "slug": "fed-cut-dec-2026",
            "question": "Will the Fed cut rates by 25 bps in Dec 2026?",
            "outcomes": '["Yes", "No"]',
            "outcomePrices": '["0.64", "0.36"]',
            "volumeNum": 12_500_000,
        }]
        kalshi = {"markets": [{
            "ticker": "KXFEDDECISION-26DEC-C25",
            "title": "Fed 25bp cut Dec 2026",
            "yes_bid": 61,
            "yes_ask": 65,
            "volume": 250000,
        }]}
        parsed = l1_official_pack.parse_prediction_market_odds(poly, kalshi)
        self.assertEqual(parsed["data_tier"], "L2_probability_reference")
        self.assertFalse(parsed["is_l1_official"])
        self.assertTrue(parsed["advisory_only"])
        self.assertAlmostEqual(parsed["polymarket"][0]["yes_prob"], 0.64)
        self.assertAlmostEqual(parsed["kalshi"][0]["yes_prob"], 0.63)

    def test_10_non_us_and_energy_l1_pack(self) -> None:
        mof_csv = (
            "Week,Foreign Equity Net (100M JPY),Foreign Bond Net (100M JPY)\n"
            "2026/11/08-2026/11/14,2500,-1200\n"
            "2026/11/15-2026/11/21,3100,800\n"
            "2026/11/22-2026/11/28,-900,1500\n"
            "2026/11/29-2026/12/05,4200,600\n"
        )
        ecb_json = {
            "dataSets": [{"series": {"0:0:0": {"observations": {"0": [2.35], "1": [2.42]}}}}],
            "structure": {"dimensions": {"observation": [{"values": [{"id": "2026-10"}, {"id": "2026-11"}]}]}},
        }
        twse_json = [
            {"資料年月": "11510", "公司代號": "2330", "公司名稱": "台積電", "營業收入-當月營收": "314240000", "營業收入-上月比較增減(%)": "24.8", "營業收入-去年同月增減(%)": "29.2", "累計營業收入-前期比較增減(%)": "31.5"},
            {"資料年月": "11510", "公司代號": "2317", "公司名稱": "鴻海", "營業收入-當月營收": "804800000", "營業收入-上月比較增減(%)": "10.1", "營業收入-去年同月增減(%)": "12.8", "累計營業收入-前期比較增減(%)": "11.0"},
        ]
        eia_v2_json = {"response": {"data": [{"period": "2026-11-27", "value": 422194}, {"period": "2026-12-04", "value": 419500}]}}
        pack = l1_official_pack.parse_non_us_and_energy_l1(
            mof_csv=mof_csv,
            ecb_sdmx_payload=ecb_json,
            twse_json=twse_json,
            eia_v2_payload=eia_v2_json,
            crack_inputs={"wti_bbl": 70.0, "rbob_gal": 2.10, "ulsd_gal": 2.30},
        )
        self.assertAlmostEqual(pack["japan_mof"]["rolling_4w_equity_net_100m_jpy"], 8900.0)
        self.assertEqual(pack["ecb_sdmx"]["latest_by_series"]["0:0:0"], ("2026-11", 2.42))
        self.assertEqual(pack["twse_revenue"]["report_year_month"], "2026-10")
        self.assertAlmostEqual(pack["twse_revenue"]["ai_bellwether_avg_yoy_pct"], 21.0)
        self.assertEqual(pack["eia_v2"]["latest"], ("2026-12-04", 419500.0))
        self.assertAlmostEqual(pack["crack_321"]["crack_321_usd_bbl"], 21.0, places=4)

        # Also test ECB SDMX-CSV BLS format
        ecb_csv = "KEY,TIME_PERIOD,OBS_VALUE\nBLS.Q.U2.ALL.O.E.Z.B3.ST.S.FNET,2026-Q3,8.5\n"
        bls = l1_official_pack.parse_ecb_sdmx_series(ecb_csv)
        self.assertEqual(bls["latest_by_series"]["BLS.Q.U2.ALL.O.E.Z.B3.ST.S.FNET"], ("2026-Q3", 8.5))

    def test_nyfed_small_dollar_amounts_no_500t_bug_and_explicit_input_unit(self) -> None:
        # $500,000 ON RRP MUST scale to 0.0005 USD_B (NEVER 500,000.0 USD_B = $500T!)
        small_repo = {
            "repo": {
                "operations": [
                    {
                        "operationDate": "2026-12-04",
                        "operationType": "Reverse Repo",
                        "totalAmtAccepted": 500_000,
                        "participatingCpty": 2,
                    },
                    {
                        "operationDate": "2026-12-04",
                        "operationType": "Repo",
                        "totalAmtAccepted": 0,
                        "participatingCpty": 0,
                    },
                ]
            }
        }
        parsed_usd = l1_official_pack.parse_nyfed_repo_json(small_repo)
        self.assertAlmostEqual(parsed_usd["latest_on_rrp"]["accepted_usd_b"], 0.0005, places=6)
        self.assertAlmostEqual(parsed_usd["latest_srf_repo"]["accepted_usd_b"], 0.0, places=6)

        prescaled_repo = {
            "repo": {
                "operations": [
                    {"operationDate": "2026-12-04", "operationType": "Reverse Repo", "totalAmtAccepted": 12.5}
                ]
            }
        }
        parsed_b = l1_official_pack.parse_nyfed_repo_json(prescaled_repo, input_unit="usd_b")
        self.assertAlmostEqual(parsed_b["latest_on_rrp"]["accepted_usd_b"], 12.5, places=6)

        small_soma = {
            "soma": {
                "summary": [
                    {"asOfDate": "2026-12-02", "total": "500000", "bills": "200000", "notesbonds": "300000", "tips": "0", "mbs": "0"}
                ]
            }
        }
        soma_usd = l1_official_pack.parse_nyfed_soma_json(small_soma)
        self.assertAlmostEqual(soma_usd["total_usd_b"], 0.0005, places=6)
        self.assertAlmostEqual(soma_usd["treasuries_usd_b"], 0.0005, places=6)

        soma_b = l1_official_pack.parse_nyfed_soma_json(
            {"soma": {"summary": [{"asOfDate": "2026-12-02", "total": "6450.0", "mbs": "1965.0"}]}},
            input_unit="usd_b",
        )
        self.assertAlmostEqual(soma_b["total_usd_b"], 6450.0, places=6)
        self.assertAlmostEqual(soma_b["mbs_usd_b"], 1965.0, places=6)

        with self.assertRaises(ValueError):
            l1_official_pack.parse_nyfed_repo_json(small_repo, input_unit="eur_m")
        with self.assertRaises(ValueError):
            l1_official_pack.parse_nyfed_soma_json(small_soma, input_unit="usd_m")

    def test_malformed_non_dict_json_payloads_degrade_cleanly(self) -> None:
        hkma = l1_official_pack.parse_hkma_liquidity_pack({"result": "error"}, {"result": ["bad"]})
        self.assertEqual(hkma["interbank_records_count"], 0)
        self.assertEqual(hkma["monetary_base_records_count"], 0)
        self.assertIsNone(hkma["discount_window_activities_hkd_m"])

        repo_bad = l1_official_pack.parse_nyfed_repo_json({"repo": "bad"})
        self.assertEqual(repo_bad["operations_parsed"], 0)
        self.assertIsNone(repo_bad["latest_on_rrp"])
        self.assertEqual(l1_official_pack.parse_nyfed_repo_json({"repo": {"operations": "bad"}})["operations_parsed"], 0)

        soma_bad = l1_official_pack.parse_nyfed_soma_json({"soma": "bad"})
        self.assertEqual(soma_bad["count"], 0)
        self.assertIsNone(soma_bad["total_usd_b"])
        self.assertEqual(l1_official_pack.parse_nyfed_soma_json({"soma": {"summary": 123}})["count"], 0)

        pd_bad = l1_official_pack.parse_nyfed_primary_dealers_json({"pd": "bad"})
        self.assertEqual(pd_bad["series_count"], 0)
        self.assertEqual(l1_official_pack.parse_nyfed_primary_dealers_json({"pd": {"timeseries": "bad"}})["series_count"], 0)

        for bad_ecb in (
            {"structure": "error", "dataSets": "bad"},
            {"structure": {"dimensions": "bad"}, "dataSets": [{"series": "bad"}]},
            {"structure": {"dimensions": {"observation": [{"values": "bad"}]}}, "dataSets": [{"series": {"0:0": "bad"}}]},
        ):
            self.assertEqual(l1_official_pack.parse_ecb_sdmx_series(bad_ecb)["series_count"], 0)

        self.assertEqual(eia_fallback.parse_eia_v2_json({"response": "error"}), [])

    def test_cffex_member_xml_delegation_and_backward_compat(self) -> None:
        self.assertFalse(hasattr(l1_official_pack, "_parse_cffex_ccpm_member_xml"))
        ccpm_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <settlement>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261204</tradingday><datatypeid>1</datatypeid><shortname>中信期货</shortname><volume>18000</volume><varvolume>1200</varvolume></data>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261204</tradingday><datatypeid>2</datatypeid><shortname>中信期货</shortname><volume>22000</volume><varvolume>-400</varvolume></data>
          <data><instrumentid>TF2612</instrumentid><tradingday>20261204</tradingday><datatypeid>1</datatypeid><shortname>国泰君安</shortname><volume>5000</volume><varvolume>300</varvolume></data>
        </settlement>"""
        # Default cffex.parse_cffex_member_xml stays backward-compatible (no by_member key)
        compat = cffex.parse_cffex_member_xml(ccpm_xml, "IF")
        self.assertNotIn("by_member", compat)
        self.assertEqual(compat["top20_net"], -4000)

        # Product prefix check: "T" must NOT falsely match "TF2612"
        with self.assertRaises(ValueError):
            cffex.parse_cffex_member_xml(ccpm_xml, "T")

        # include_members=True provides full <shortname> breakdown
        detailed = cffex.parse_cffex_member_xml(ccpm_xml, "IF", include_members=True)
        self.assertEqual(detailed["by_member"]["中信期货"]["net_delta"], 1600)

        rtj_csv = "合约代码,今收盘,今结算,持仓量\nIF2612,3960.0,3960.0,120000\n"
        with mock.patch.object(
            l1_official_pack.cffex,
            "parse_cffex_member_xml",
            wraps=cffex.parse_cffex_member_xml,
        ) as spy:
            parsed = l1_official_pack.parse_cffex_rtj_and_ccpm(rtj_csv, {"IF": ccpm_xml})
        self.assertEqual(spy.call_count, 1)
        self.assertTrue(spy.call_args.kwargs.get("include_members"))
        self.assertEqual(parsed["positioning_by_product"]["IF"]["by_member"]["中信期货"]["net_oi"], -4000)


class ZeroNewSourceInstitutionalSignalsTests(unittest.TestCase):
    def test_11a_vol_control_flow_signal(self) -> None:
        # 5 large shocks rolling off the 20d window, followed by 15 calm sessions -> buying tailwind
        calm_prior = [0.002 if i % 2 == 0 else -0.002 for i in range(43)]
        shocks_leaving_20d = [0.032, -0.035, 0.030, -0.031, 0.028]
        recent_calm_15 = [0.003 if i % 2 == 0 else -0.003 for i in range(15)]
        sig = l1_official_pack.compute_vol_control_flow_signal(
            calm_prior + shocks_leaving_20d + recent_calm_15, target_vol=0.10,
        )
        self.assertEqual(sig["status"], "ok")
        self.assertGreater(sig["projected_delta_exposure"], 0.02)
        self.assertGreater(sig["estimated_flow_usd_b"], 0.0)
        self.assertEqual(sig["flow_direction"], "systematic_buying_tailwind")

    def test_11b_cta_trigger_map(self) -> None:
        up_closes = [100.0 + i * 0.5 for i in range(210)]
        cta_up = l1_official_pack.compute_cta_trigger_map(up_closes)
        self.assertEqual(cta_up["regime"], "all_long_trend")
        self.assertAlmostEqual(cta_up["composite_trend_score"], 1.0)
        # Verify exact 1-day flip level for 21d window = mean of last 20 closes
        expected_21_flip = sum(up_closes[-20:]) / 20.0
        self.assertAlmostEqual(cta_up["horizons"]["21d"]["flip_level"], expected_21_flip, places=4)
        self.assertEqual(cta_up["nearest_flip_horizon"], "21d")

        down_closes = [300.0 - i * 0.5 for i in range(210)]
        cta_dn = l1_official_pack.compute_cta_trigger_map(down_closes)
        self.assertEqual(cta_dn["regime"], "all_short_breakdown")
        self.assertAlmostEqual(cta_dn["composite_trend_score"], -1.0)

    def test_11c_month_end_rebalance_60_40(self) -> None:
        sell_eq = l1_official_pack.compute_month_end_rebalance_60_40(0.08, -0.02)
        self.assertEqual(sell_eq["direction"], "sell_equities_buy_bonds")
        self.assertLess(sell_eq["estimated_equity_flow_usd_b"], 0.0)
        self.assertGreater(sell_eq["estimated_bond_flow_usd_b"], 0.0)

        buy_eq = l1_official_pack.compute_month_end_rebalance_60_40(-0.06, 0.02)
        self.assertEqual(buy_eq["direction"], "buy_equities_sell_bonds")
        self.assertGreater(buy_eq["estimated_equity_flow_usd_b"], 0.0)

    def test_11d_vrp(self) -> None:
        normal = l1_official_pack.compute_vrp(18.0, 13.0)
        self.assertAlmostEqual(normal["vrp_vol_pts"], 5.0)
        self.assertEqual(normal["regime"], "normal_positive_vrp")

        stressed = l1_official_pack.compute_vrp(22.0, 28.0)
        self.assertAlmostEqual(stressed["vrp_vol_pts"], -6.0)
        self.assertEqual(stressed["regime"], "negative_vrp_realized_exceeds_implied")

    def test_11e_all_a_broken_net_ratio(self) -> None:
        pbs = [0.65, 0.82, 0.95, 1.2, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 14.0, -0.5]
        res = l1_official_pack.compute_all_a_broken_net_ratio(pbs)
        self.assertEqual(res["valid_count"], 20)
        self.assertEqual(res["broken_net_count"], 3)
        self.assertEqual(res["negative_pb_count"], 1)
        self.assertAlmostEqual(res["broken_net_pct"], 15.0)
        self.assertEqual(res["regime"], "historical_deep_value_bottom")

    def test_11f_pboc_counter_cyclical_factor(self) -> None:
        res = l1_official_pack.estimate_pboc_counter_cyclical_factor(7.1900, 7.2600, 0.0200)
        self.assertAlmostEqual(res["model_neutral_fixing"], 7.2800, places=4)
        self.assertAlmostEqual(res["ccf_pips"], -900.0, places=1)
        self.assertEqual(res["regime"], "strong_rmb_defense")
        self.assertAlmostEqual(res["daily_band_lower"], round(7.19 * 0.98, 4), places=4)
        self.assertAlmostEqual(res["daily_band_upper"], round(7.19 * 1.02, 4), places=4)

    def test_12_direct_fetchers_and_unified_zero_new_source_signals_entrypoint(self) -> None:
        # 1. fetch_hkex_southbound_daily direct fetcher test
        sb_js = (
            b'tabData = [{"id": 1, "market": "SSE Southbound", "date": "2026-12-04", "content": ['
            b'{"style": 1, "table": {"tr": [{"td": [["Total Trade Value", "10,000"]]}, '
            b'{"td": [["Buy Trade Value", "6,500"]]}, {"td": [["Sell Trade Value", "3,500"]]}]}}]}];'
        )
        sb_url = l1_official_pack.HKEX_SOUTHBOUND_URL.format(yyyymmdd="20261204")
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(sb_js, _fake_receipt(sb_url, sb_js)),
        ) as m_sb:
            sb_parsed, sb_rec = l1_official_pack.fetch_hkex_southbound_daily("2026-12-04")
        self.assertEqual(m_sb.call_args.args[0], sb_url)
        self.assertAlmostEqual(sb_parsed["combined_net_flow_hkd_m"], 3000.0)
        self.assertEqual(sb_rec.byte_length, len(sb_js))

        # 2. Direct parse & fetch for CFTC TFF, Japan MOF CSV, and TWSE OpenAPI
        cftc_raw = json.dumps([{
            "report_date_as_yyyy_mm_dd": "2026-12-01T00:00:00.000",
            "cftc_contract_market_code": "13874A",
            "market_and_exchange_names": "E-MINI S&P 500",
            "open_interest_all": "1000000",
            "lev_money_positions_long": "200000",
            "lev_money_positions_short": "250000",
            "asset_mgr_positions_long": "600000",
            "asset_mgr_positions_short": "300000",
        }]).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(cftc_raw, _fake_receipt(l1_official_pack.CFTC_TFF_API_URL, cftc_raw)),
        ):
            cftc_res, _ = l1_official_pack.fetch_cftc_tff_positioning(limit=10)
        self.assertEqual(cftc_res["contracts"]["13874A"]["lev_money_net"], -50000)

        mof_raw = b"Week,Foreign Equity Net,Foreign Bond Net\n2026/11/29-2026/12/05,3500,-400\n"
        mof_direct = l1_official_pack.parse_japan_mof_weekly_csv(mof_raw)
        self.assertEqual(mof_direct["latest"]["week_end"], "2026-12-05")
        self.assertAlmostEqual(mof_direct["latest"]["foreign_equity_net_100m_jpy"], 3500.0)
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(mof_raw, _fake_receipt(l1_official_pack.JAPAN_MOF_WEEKLY_URL, mof_raw)),
        ):
            mof_fetched, _ = l1_official_pack.fetch_japan_mof_weekly_flow()
        self.assertEqual(mof_fetched["weeks"], 1)

        twse_raw = json.dumps([{
            "資料年月": "11511",
            "公司代號": "2330",
            "公司名稱": "台積電",
            "營業收入-當月營收": "320000000",
            "營業收入-上月比較增減(%)": "5.2",
            "營業收入-去年同月增減(%)": "34.0",
            "累計營業收入-前期比較增減(%)": "31.8",
        }]).encode()
        twse_direct = l1_official_pack.parse_twse_monthly_revenue_json(twse_raw)
        self.assertEqual(twse_direct["report_year_month"], "2026-11")
        self.assertAlmostEqual(twse_direct["ai_bellwether_avg_yoy_pct"], 34.0)
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(twse_raw, _fake_receipt(l1_official_pack.TWSE_MONTHLY_REVENUE_URL, twse_raw)),
        ):
            twse_fetched, _ = l1_official_pack.fetch_twse_monthly_revenue()
        self.assertEqual(twse_fetched["company_count"], 1)

        # 3. Unified 6 zero-new-source institutional signals orchestrator
        bundle = l1_official_pack.compute_zero_new_source_signals(
            returns=[0.005 if i % 2 == 0 else -0.005 for i in range(25)],
            closes=[100.0 + i * 0.2 for i in range(205)],
            eq_mtd_ret=0.05,
            bond_mtd_ret=-0.01,
            vix_pct=19.0,
            rv20_ann_pct=14.0,
            a_share_pb_values=[0.8, 1.2, 2.5, 3.0],
            pboc_fixing=7.2000,
            pboc_prev_close_1630=7.2500,
            pboc_basket_move=0.0100,
        )
        self.assertEqual(bundle["extra_http_requests"], 0)
        self.assertEqual(bundle["computed_count"], 6)
        self.assertEqual(
            set(bundle["signals"].keys()),
            {
                "vol_control_flow",
                "cta_trigger_map",
                "month_end_rebalance_60_40",
                "vrp",
                "all_a_broken_net_ratio",
                "pboc_ccf",
            },
        )


class EiaFallbackCleanupAndCrackTests(unittest.TestCase):
    def test_dead_ole2_biff8_xls_parser_is_retired(self) -> None:
        for removed_name in (
            "_extract_ole2_workbook_stream",
            "_parse_biff8_stream",
            "_decode_rk",
            "_parse_xlsx_bytes",
            "_HTMLTableParser",
            "parse_eia_xls_bytes",
            "CME_COMEX_VAULT_URLS",
            "fetch_fred_oil_gas_fallback",
        ):
            self.assertFalse(hasattr(eia_fallback, removed_name), f"Dead symbol still present: {removed_name}")

    def test_eia_v2_json_csv_negative_price_and_321_crack(self) -> None:
        v2_payload = {
            "response": {
                "data": [
                    {"period": "2020-04-20", "value": -37.63},
                    {"period": "2026-12-04", "value": 69.50},
                ]
            }
        }
        pts = eia_fallback.parse_eia_v2_json(v2_payload)
        self.assertEqual(pts, [("2020-04-20", -37.63), ("2026-12-04", 69.5)])

        csv_pts = eia_fallback.parse_eia_csv("period,value\n2020-04-20,-37.63\n2026-12-04,69.50\n")
        self.assertEqual(csv_pts, [("2020-04-20", -37.63), ("2026-12-04", 69.5)])

        crack = eia_fallback.compute_321_crack_spread(70.0, 2.10, 2.30)
        self.assertAlmostEqual(crack["crack_321_usd_bbl"], 21.0, places=4)
        self.assertAlmostEqual(crack["rbob_usd_bbl"], 88.2, places=4)
        self.assertAlmostEqual(crack["ulsd_usd_bbl"], 96.6, places=4)
        self.assertEqual(crack["regime"], "healthy_margin")

    def test_eia_api_key_redaction_and_fred_fallback(self) -> None:
        secret = "SUPER_SECRET_EIA_KEY_987654"
        raw_json = json.dumps({"response": {"data": [{"period": "2026-11-27", "value": 422194}]}}).encode()
        with mock.patch.dict(os.environ, {"EIA_API_KEY": secret}):
            req_url, safe_url = eia_fallback.build_eia_v2_url("PET.WCESTUS1.W")
            self.assertIn(secret, req_url)
            self.assertNotIn(secret, safe_url)
            self.assertIn("api_key=REDACTED", safe_url)

            with mock.patch.object(
                eia_fallback,
                "fetch_bytes",
                return_value=(raw_json, _fake_receipt(req_url, raw_json)),
            ):
                ok_res = eia_fallback.fetch_eia_v2_series("PET.WCESTUS1.W")
                self.assertEqual(ok_res["status"], "live_ok")
                self.assertNotIn(secret, json.dumps(ok_res))

            with mock.patch.object(
                eia_fallback,
                "fetch_bytes",
                side_effect=RuntimeError(f"HTTP 429 on https://api.eia.gov/v2/seriesid/PET.WCESTUS1.W?api_key={secret}"),
            ):
                err_res = eia_fallback.fetch_eia_v2_series(
                    "PET.WCESTUS1.W", stale_fallback=[("2026-11-20", 418906.0)],
                )
                self.assertEqual(err_res["status"], "stale_preserved")
                self.assertNotIn(secret, json.dumps(err_res))

        # When EIA_API_KEY absent, PET.RWTC.D cleanly falls back to FRED DCOILWTICO
        with mock.patch.dict(os.environ, {"EIA_API_KEY": ""}):
            with mock.patch.object(
                eia_fallback,
                "fetch_fred_commodity_series",
                return_value={
                    "series_id": "DCOILWTICO", "status": "ok", "stale": False,
                    "points": [("2026-12-04", 69.5)], "latest": ("2026-12-04", 69.5),
                    "receipt": None, "issue": None,
                },
            ):
                fb = eia_fallback.fetch_eia_v2_series("PET.RWTC.D")
                self.assertEqual(fb["status"], "fred_fallback_ok")
                self.assertEqual(fb["fred_series_id"], "DCOILWTICO")

    def test_eia_percent_encoded_api_key_redaction(self) -> None:
        secret = "+foo/bar="
        encoded = quote(secret, safe="")
        self.assertEqual(encoded, "%2Bfoo%2Fbar%3D")
        with mock.patch.dict(os.environ, {"EIA_API_KEY": secret}):
            with mock.patch.object(
                eia_fallback,
                "fetch_bytes",
                side_effect=RuntimeError(f"Upstream rejected encoded token '{encoded}' and raw '{secret}'"),
            ):
                err_res = eia_fallback.fetch_eia_v2_series(
                    "PET.WCESTUS1.W", stale_fallback=[("2026-11-20", 418906.0)],
                )
            dumped = json.dumps(err_res)
            self.assertNotIn(secret, dumped)
            self.assertNotIn(encoded, dumped)
            self.assertIn("REDACTED", err_res["issue"])

            # Also verify FRED-fallback error string never leaks raw or encoded key
            with mock.patch.object(
                eia_fallback,
                "fetch_bytes",
                side_effect=RuntimeError(f"EIA failure carrying {encoded} / {secret}"),
            ), mock.patch.object(
                eia_fallback,
                "fetch_fred_commodity_series",
                return_value={
                    "series_id": "DCOILWTICO", "status": "ok", "stale": False,
                    "points": [("2026-12-04", 69.5)], "latest": ("2026-12-04", 69.5),
                    "receipt": None, "issue": None,
                },
            ):
                fb_res = eia_fallback.fetch_eia_v2_series("PET.RWTC.D")
            fb_dumped = json.dumps(fb_res)
            self.assertEqual(fb_res["status"], "fred_fallback_ok")
            self.assertNotIn(secret, fb_dumped)
            self.assertNotIn(encoded, fb_dumped)
            self.assertIn("REDACTED", fb_res["issue"])


class Wave5OfficialProvidersTests(unittest.TestCase):
    def test_treasury_dts_tga_parser_liquidity_deltas_and_fetcher(self) -> None:
        # 21 consecutive trading days so 1d, 5d, and 20d deltas are all populated
        rows = []
        base_day = 1
        for i in range(21):
            day = f"2026-11-{base_day + i:02d}"
            # Opening balance row must be ignored; Closing balance row carries balance in open_today_bal
            rows.append({
                "record_date": day,
                "account_type": "Treasury General Account (TGA) Opening Balance",
                "open_today_bal": str(700_000 + i * 5000),
                "close_today_bal": "null",
            })
            rows.append({
                "record_date": day,
                "account_type": "Treasury General Account (TGA) Closing Balance",
                "open_today_bal": str(750_000 + i * 2_000),
                "close_today_bal": "null",
            })
        payload = {"data": rows}
        parsed = l1_official_pack.parse_treasury_dts_tga_json(payload)
        self.assertEqual(parsed["source"], "treasury_dts_tga")
        self.assertEqual(parsed["pit_lag_days"], 1)
        self.assertEqual(parsed["record_date"], "2026-11-21")
        # 2026-11-21 is Saturday -> advances to next US federal business day Monday 2026-11-23
        self.assertEqual(parsed["earliest_pit_available_date"], "2026-11-23")
        self.assertEqual(parsed["observations"], 21)
        self.assertAlmostEqual(parsed["tga_closing_balance_usd_m"], 790_000.0)
        self.assertAlmostEqual(parsed["tga_closing_balance_usd_b"], 790.0)
        # TGA rose +2B over 1d, +10B over 5d, +40B over 20d -> liquidity impact = -delta_TGA
        self.assertAlmostEqual(parsed["delta_1d_usd_m"], 2_000.0)
        self.assertAlmostEqual(parsed["liquidity_impact_1d_usd_m"], -2_000.0)
        self.assertAlmostEqual(parsed["liquidity_impact_5d_usd_b"], -10.0)
        self.assertAlmostEqual(parsed["liquidity_impact_20d_usd_b"], -40.0)

        raw = json.dumps(payload).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(raw, _fake_receipt(l1_official_pack.TREASURY_DTS_TGA_URL, raw)),
        ) as m_fetch:
            fetched, rec = l1_official_pack.fetch_treasury_dts_tga(since="2026-11-01", page_size=60)
        self.assertIn("record_date%3Agte%3A2026-11-01", m_fetch.call_args.args[0])
        self.assertEqual(fetched["observations"], 21)
        self.assertEqual(rec.byte_length, len(raw))

        for bad in (b"not-json", {"data": "not-a-list"}, []):
            with self.assertRaises(ValueError):
                l1_official_pack.parse_treasury_dts_tga_json(bad)

    def test_cftc_disaggregated_cot_bis_sdmx_v2_and_boj_live_fetchers(self) -> None:
        # 1. CFTC Disaggregated COT fetcher with Friday 15:30 ET PIT metadata
        cot_raw = json.dumps([
            {
                "report_date_as_yyyy_mm_dd": "2026-12-01T00:00:00.000",
                "cftc_contract_market_code": "088691",
                "market_and_exchange_names": "GOLD - COMMODITY EXCHANGE INC.",
                "open_interest_all": "510000",
                "m_money_positions_long_all": "220000",
                "m_money_positions_short_all": "30000",
            }
        ]).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(cot_raw, _fake_receipt(l1_official_pack.CFTC_DISAGGREGATED_COT_API_URL, cot_raw)),
        ) as m_cot:
            cot_res, _ = l1_official_pack.fetch_cftc_disaggregated_cot(limit=50, contract_codes=["088691"])
        self.assertIn("088691", m_cot.call_args.args[0])
        self.assertEqual(cot_res["lag_days"], 3)
        self.assertIn("Friday 15:30 ET", cot_res["pit_release_clock"])
        self.assertEqual(cot_res["contracts"]["088691"]["m_money_net"], 190_000)
        with self.assertRaises(ValueError):
            l1_official_pack.fetch_cftc_disaggregated_cot(contract_codes=["BAD;DROP TABLE"])

        # 2. BIS SDMX v2 fetcher
        bis_raw = (
            "DATAFLOW,FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\n"
            "BIS:WS_CREDIT_GAP(1.0),Q,US,2026-Q2,-2.1\n"
            "BIS:WS_CREDIT_GAP(1.0),Q,CN,2026-Q2,6.4\n"
        ).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(bis_raw, _fake_receipt("https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CREDIT_GAP/1.0/Q.US+CN", bis_raw)),
        ) as m_bis:
            bis_res, _ = l1_official_pack.fetch_bis_sdmx_v2("WS_CREDIT_GAP", "Q.US+CN", fmt="csv")
        self.assertIn("WS_CREDIT_GAP/1.0/Q.US+CN", m_bis.call_args.args[0])
        self.assertEqual(bis_res["dataflow"], "WS_CREDIT_GAP")
        self.assertEqual(bis_res["series_count"], 2)
        with self.assertRaises(ValueError):
            l1_official_pack.fetch_bis_sdmx_v2("../evil", "Q.US")

        # 3. BOJ Stat API fetcher
        boj_raw = b"Date,Policy Rate (%)\n2026/11,0.50\n2026/12,0.75\n"
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(boj_raw, _fake_receipt(l1_official_pack.BOJ_STAT_URLS["policy_rate"], boj_raw)),
        ):
            boj_res, _ = l1_official_pack.fetch_boj_stat_series("policy_rate")
        self.assertEqual(boj_res["series_id"], "policy_rate")
        self.assertEqual(boj_res["latest_by_series"]["Policy Rate (%)"], ("2026-12", 0.75))
        with self.assertRaises(ValueError):
            l1_official_pack.fetch_boj_stat_series(url="https://evil.example/boj.csv")

    def test_imf_datamapper_v1_parser_and_fetcher(self) -> None:
        imf_payload = {
            "values": {
                "NGDP_RPCH": {
                    "USA": {"2024": 2.8, "2025": 2.1, "2026": 2.0},
                    "CHN": {"2024": 4.8, "2025": 4.5, "2026": 4.2},
                    "IND": {"2025": 6.5, "2026": 6.4},
                }
            },
            "api": {"version": "1", "output-method": "json"},
        }
        parsed = l1_official_pack.parse_imf_datamapper_json(imf_payload, indicator="NGDP_RPCH")
        self.assertEqual(parsed["source"], "imf_datamapper")
        self.assertEqual(parsed["series_count"], 3)
        self.assertEqual(parsed["latest_by_iso3"]["USA"], ("2026", 2.0))
        self.assertEqual(parsed["latest_by_iso3"]["CHN"], ("2026", 4.2))
        self.assertEqual(parsed["values"]["NGDP_RPCH"]["IND"], [("2025", 6.5), ("2026", 6.4)])

        raw = json.dumps(imf_payload).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(raw, _fake_receipt("https://www.imf.org/external/datamapper/api/v1/NGDP_RPCH/USA/CHN/IND", raw)),
        ) as m_imf:
            fetched, _ = l1_official_pack.fetch_imf_datamapper("NGDP_RPCH", ("USA", "CHN", "IND"))
        self.assertTrue(m_imf.call_args.args[0].endswith("/NGDP_RPCH/USA/CHN/IND"))
        self.assertEqual(fetched["series_count"], 3)

        for bad in (b"{}", {"values": {}}, {"values": {"NGDP_RPCH": "bad"}}):
            with self.assertRaises(ValueError):
                l1_official_pack.parse_imf_datamapper_json(bad)

    def test_safe_gold_reserves_parser_tonnes_and_fetcher(self) -> None:
        # 1. HTML horizontal table (official SAFE reserve assets layout)
        html_tbl = """
        <table>
          <tr><th>项目</th><th>2026年9月</th><th>2026年10月</th><th>2026年11月</th></tr>
          <tr><td>黄金(万盎司)</td><td>7400</td><td>7410</td><td>7426</td></tr>
        </table>
        """
        parsed_html = l1_official_pack.parse_safe_gold_reserves(html_tbl)
        self.assertEqual(parsed_html["source"], "safe_gold_reserves")
        self.assertEqual(parsed_html["latest_period"], "2026-11")
        self.assertAlmostEqual(parsed_html["latest_gold_10k_troy_oz"], 7426.0)
        self.assertAlmostEqual(parsed_html["mom_delta_10k_troy_oz"], 16.0)
        self.assertAlmostEqual(
            parsed_html["mom_delta_tonnes"],
            round(16.0 * l1_official_pack.TEN_K_TROY_OZ_TO_TONNES, 3),
            places=3,
        )
        self.assertEqual(parsed_html["buying_streak_months"], 2)

        # 2. JSON payload + live fetcher
        json_rows = [
            {"period": "2026-10", "黄金储备": 7410.0, "亿美元": 2010.5},
            {"period": "2026-11", "黄金储备": 7426.0, "亿美元": 2055.2},
        ]
        raw = json.dumps({"data": json_rows}).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(raw, _fake_receipt(l1_official_pack.SAFE_GOLD_RESERVES_URL, raw)),
        ):
            fetched, _ = l1_official_pack.fetch_safe_gold_reserves()
        self.assertEqual(fetched["observations"], 2)
        self.assertAlmostEqual(fetched["latest_gold_tonnes"], round(7426.0 * l1_official_pack.TEN_K_TROY_OZ_TO_TONNES, 3))

        with self.assertRaises(ValueError):
            l1_official_pack.parse_safe_gold_reserves("<html><body>No reserves table</body></html>")

    def test_pboc_tsf_m2_parser_scissor_and_fetcher(self) -> None:
        # 1. Official PBOC Chinese narrative press release
        narrative = (
            "2026年11月末，广义货币(M2)余额312.5万亿元，同比增长7.4%。"
            "狭义货币(M1)余额65.1万亿元，同比下降1.2%。"
            "2026年11月末，社会融资规模存量为408.2万亿元，同比增长8.2%。"
            "11月新增社会融资规模为2.45万亿元。"
        )
        parsed_txt = l1_official_pack.parse_pboc_tsf_m2(narrative)
        self.assertEqual(parsed_txt["source"], "pboc_tsf_m2")
        self.assertEqual(parsed_txt["latest_period"], "2026-11")
        self.assertAlmostEqual(parsed_txt["tsf_stock_yoy_pct"], 8.2)
        self.assertAlmostEqual(parsed_txt["tsf_new_100m_cny"], 24_500.0)
        self.assertAlmostEqual(parsed_txt["m2_yoy_pct"], 7.4)
        self.assertAlmostEqual(parsed_txt["m1_yoy_pct"], -1.2)
        self.assertAlmostEqual(parsed_txt["m1_minus_m2_scissor_pp"], -8.6)
        self.assertEqual(parsed_txt["scissor_regime"], "deep_negative_deposit_regularization")

        # 2. Structured JSON & fetcher
        raw = json.dumps([
            {"period": "2026-10", "社融存量同比": 8.0, "新增社融": 14000, "M2同比": 7.5, "M1同比": -3.1},
            {"period": "2026-11", "社融存量同比": 8.3, "新增社融": 24500, "M2同比": 7.4, "M1同比": 8.0},
        ]).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(raw, _fake_receipt(l1_official_pack.PBOC_TSF_M2_URL, raw)),
        ):
            fetched, _ = l1_official_pack.fetch_pboc_tsf_m2()
        self.assertEqual(fetched["observations"], 2)
        self.assertAlmostEqual(fetched["m1_minus_m2_scissor_pp"], 0.6)
        self.assertEqual(fetched["scissor_regime"], "positive_active_money")

        with self.assertRaises(ValueError):
            l1_official_pack.parse_pboc_tsf_m2("No PBOC financial stats here")

    def test_amfi_india_nav_txt_parser_and_fetcher(self) -> None:
        nav_txt = (
            "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n"
            "\n"
            "Open Ended Schemes(Equity Scheme - Large Cap Fund)\n"
            "Nippon India Mutual Fund\n"
            "118632;INF204K01XI3;-;Nippon India Large Cap Fund - Direct Plan Growth Plan;92.4510;04-Dec-2026\n"
            "118633;INF204K01XJ1;INF204K01XK9;Nippon India Large Cap Fund - Direct IDCW;31.8800;04-Dec-2026\n"
            "118634;INF204K01XL7;-;Suspended Scheme;N.A.;04-Dec-2026\n"
        )
        parsed = l1_official_pack.parse_amfi_india_nav_txt(nav_txt)
        self.assertEqual(parsed["source"], "amfi_india_nav")
        self.assertEqual(parsed["latest_date"], "2026-12-04")
        self.assertEqual(parsed["scheme_count"], 2)
        rec = parsed["by_scheme_code"]["118632"]
        self.assertEqual(rec["isin_growth"], "INF204K01XI3")
        self.assertAlmostEqual(rec["nav_inr"], 92.4510)
        self.assertEqual(rec["amc"], "Nippon India Mutual Fund")
        self.assertIn("INF204K01XK9", parsed["by_isin"])

        # Filtered fetch test
        raw = nav_txt.encode("utf-8")
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(raw, _fake_receipt(l1_official_pack.AMFI_INDIA_NAV_URL, raw)),
        ):
            filtered, _ = l1_official_pack.fetch_amfi_india_nav(isins=["INF204K01XI3"])
        self.assertEqual(filtered["scheme_count"], 1)
        self.assertIn("118632", filtered["by_scheme_code"])

        for bad in ("", "Not an AMFI file\nfoo;bar;baz", "Scheme Code;ISIN;ISIN2;Scheme Name;Net Asset Value;Date\n123;-;-;Bad;N.A.;04-Dec-2026"):
            with self.assertRaises(ValueError):
                l1_official_pack.parse_amfi_india_nav_txt(bad)

    def test_wave5_r2_ssrf_url_validation_and_pin_public_ip(self) -> None:
        # 1. Direct _validate_official_https_url checks
        valid_url = l1_official_pack._validate_official_https_url(
            "https://www.stat-search.boj.or.jp:443/ssi/mtshtml/ir01_m_1_en.html",
            ("boj.or.jp",),
        )
        self.assertTrue(valid_url.startswith("https://"))

        spoofed_urls = (
            "http://www.boj.or.jp/en/statistics/index.htm",           # non-HTTPS
            "https://evil.example/boj.or.jp/data.csv",                # path spoof
            "https://evilboj.or.jp/data.csv",                         # suffix spoof without dot
            "https://boj.or.jp@evil.example/data.csv",                # userinfo SSRF
            "https://user:pass@www.boj.or.jp/data.csv",               # credentials in URL
            "https://www.boj.or.jp:8443/data.csv",                    # non-default port
            "https://127.0.0.1/boj.or.jp/data.csv",                   # loopback IP
            "https://www.boj.or.jp/data.csv\nX-Injected: 1",          # control char
        )
        for bad_url in spoofed_urls:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    l1_official_pack._validate_official_https_url(bad_url, ("boj.or.jp",))

        # 2. Live fetchers reject spoofed URLs before calling http_transport
        with mock.patch.object(http_transport, "fetch_with_receipt") as m_never:
            for bad_url in (
                "https://evil.example/boj.or.jp/ir01.html",
                "https://boj.or.jp@evil.example/ir01.html",
                "https://www.boj.or.jp:8443/ir01.html",
            ):
                with self.assertRaises(ValueError):
                    l1_official_pack.fetch_boj_stat_series(url=bad_url)
            for bad_url in (
                "https://evil.example/safe.gov.cn/gold.html",
                "https://safe.gov.cn@evil.example/gold.html",
                "https://www.safe.gov.cn:8443/gold.html",
                "http://www.safe.gov.cn/safe/2020/1204/17772.html",
            ):
                with self.assertRaises(ValueError):
                    l1_official_pack.fetch_safe_gold_reserves(url=bad_url)
            for bad_url in (
                "https://evil.example/pbc.gov.cn/tsf.html",
                "https://pbc.gov.cn@evil.example/tsf.html",
                "https://www.pbc.gov.cn:8443/tsf.html",
                "http://www.pbc.gov.cn/index.html",
            ):
                with self.assertRaises(ValueError):
                    l1_official_pack.fetch_pboc_tsf_m2(url=bad_url)
            m_never.assert_not_called()

        # 3. Verify pin_public_ip=True on all 8 Wave 5 live fetchers
        tga_raw = json.dumps({
            "data": [{
                "record_date": "2026-12-04",
                "account_type": "Treasury General Account (TGA) Closing Balance",
                "open_today_bal": "750000",
            }]
        }).encode()
        cot_raw = json.dumps([{
            "report_date_as_yyyy_mm_dd": "2026-12-01",
            "cftc_contract_market_code": "088691",
            "open_interest_all": "500000",
            "m_money_positions_long_all": "200000",
            "m_money_positions_short_all": "50000",
        }]).encode()
        bis_raw = b"DATAFLOW,FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\nBIS:WS_CREDIT_GAP(1.0),Q,US,2026-Q2,-2.0\n"
        boj_raw = b"Date,Policy Rate (%)\n2026/12,0.75\n"
        imf_raw = json.dumps({"values": {"NGDP_RPCH": {"USA": {"2026": 2.0}}}}).encode()
        safe_raw = json.dumps({"data": [{"period": "2026-11", "黄金储备": 7426.0}]}).encode()
        pboc_raw = json.dumps([{"period": "2026-11", "M2同比": 7.4, "M1同比": -1.2}]).encode()
        amfi_raw = (
            b"Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n"
            b"118632;INF204K01XI3;-;Test Fund;92.45;04-Dec-2026\n"
        )
        fetch_calls = (
            ("treasury_dts_tga", lambda: l1_official_pack.fetch_treasury_dts_tga(), tga_raw),
            ("cftc_disagg", lambda: l1_official_pack.fetch_cftc_disaggregated_cot(), cot_raw),
            ("bis_sdmx_v2", lambda: l1_official_pack.fetch_bis_sdmx_v2("WS_CREDIT_GAP", "Q.US", fmt="csv"), bis_raw),
            ("boj_stat", lambda: l1_official_pack.fetch_boj_stat_series("policy_rate"), boj_raw),
            ("imf_datamapper", lambda: l1_official_pack.fetch_imf_datamapper("NGDP_RPCH", ("USA",)), imf_raw),
            ("safe_gold", lambda: l1_official_pack.fetch_safe_gold_reserves(), safe_raw),
            ("pboc_tsf_m2", lambda: l1_official_pack.fetch_pboc_tsf_m2(), pboc_raw),
            ("amfi_nav", lambda: l1_official_pack.fetch_amfi_india_nav(), amfi_raw),
        )
        for label, fn, payload_bytes in fetch_calls:
            with self.subTest(fetcher=label):
                with mock.patch.object(
                    http_transport,
                    "fetch_with_receipt",
                    return_value=(payload_bytes, _fake_receipt("https://example.gov/ok", payload_bytes)),
                ) as m_fetch:
                    fn()
                self.assertTrue(
                    m_fetch.call_args.kwargs.get("pin_public_ip"),
                    f"{label} must pass pin_public_ip=True to http_transport.fetch_with_receipt",
                )

    def test_wave5_r2_parsers_pit_and_edge_case_fixes(self) -> None:
        # 1. SAFE gold reserves skips USD / SDR valuation rows before numeric >1000 fallback
        safe_html_with_usd_sdr = """
        <table>
          <tr><th>项目</th><th>2026年10月</th><th>2026年11月</th></tr>
          <tr><td>黄金(万盎司)</td><td>7410</td><td>7426</td></tr>
          <tr><td>黄金(亿美元)</td><td>2010</td><td>2055</td></tr>
          <tr><td>黄金(亿SDR)</td><td>1510</td><td>1540</td></tr>
          <tr><td>黄金(特别提款权)</td><td>1510</td><td>1540</td></tr>
          <tr><td>Gold (USD 100m)</td><td>2010</td><td>2055</td></tr>
        </table>
        """
        parsed_safe = l1_official_pack.parse_safe_gold_reserves(safe_html_with_usd_sdr)
        self.assertAlmostEqual(parsed_safe["latest_gold_10k_troy_oz"], 7426.0)
        self.assertAlmostEqual(parsed_safe["mom_delta_10k_troy_oz"], 16.0)
        with self.assertRaises(ValueError):
            l1_official_pack.parse_safe_gold_reserves(
                "<table><tr><th>项目</th><th>2026年10月</th><th>2026年11月</th></tr>"
                "<tr><td>黄金(亿美元)</td><td>2010</td><td>2055</td></tr></table>"
            )

        # 2. AMFI India NAV symmetric OR filter (scheme_codes OR isins) + locale-independent month parsing
        nav_txt = (
            "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n"
            "118632;INF204K01XI3;-;Fund A;92.4510;04-Dec-2026\n"
            "118633;INF204K01XJ1;INF204K01XK9;Fund B;31.8800;04-Dec-2026\n"
            "118635;INF204K01XM5;-;Fund C;55.1000;04-Dec-2026\n"
        )
        both_filtered = l1_official_pack.parse_amfi_india_nav_txt(
            nav_txt, scheme_codes=["118632"], isins=["INF204K01XJ1"],
        )
        self.assertEqual(set(both_filtered["by_scheme_code"].keys()), {"118632", "118633"})
        # Verify explicit English month map does NOT depend on locale-sensitive strptime("%d-%b-%Y")
        with mock.patch.object(l1_official_pack, "datetime") as m_dt:
            m_dt.strptime.side_effect = AssertionError("strptime must not be called for DD-Mon-YYYY")
            self.assertEqual(l1_official_pack._parse_iso_date("04-Dec-2026"), "2026-12-04")
            self.assertEqual(l1_official_pack._parse_iso_date("04 Dec 2026"), "2026-12-04")
            self.assertEqual(l1_official_pack._parse_iso_date("Dec 04, 2026"), "2026-12-04")
            self.assertEqual(l1_official_pack._parse_boj_period("Dec. 2026"), "2026-12")

        # 3. IMF DataMapper & BIS SDMX v2 reject ".." and leading/trailing dots
        for bad_ind in ("..secret", "NGDP..RPCH", ".NGDP", "NGDP."):
            with self.assertRaises(ValueError):
                l1_official_pack.fetch_imf_datamapper(bad_ind, ("USA",))
        for bad_key in ("Q..US", ".Q.US", "Q.US.", ".."):
            with self.assertRaises(ValueError):
                l1_official_pack.fetch_bis_sdmx_v2("WS_CREDIT_GAP", bad_key)

        # 4. Treasury DTS TGA advances Friday -> Monday (and skips federal holidays) & fails closed on empty
        fri_payload = {
            "data": [{
                "record_date": "2026-12-04",  # Friday
                "account_type": "Treasury General Account (TGA) Closing Balance",
                "open_today_bal": "780000",
            }]
        }
        parsed_fri = l1_official_pack.parse_treasury_dts_tga_json(fri_payload)
        self.assertEqual(parsed_fri["earliest_pit_available_date"], "2026-12-07")  # Monday
        memorial_fri_payload = {
            "data": [{
                "record_date": "2026-05-22",  # Friday before Memorial Day (2026-05-25)
                "account_type": "Treasury General Account (TGA) Closing Balance",
                "open_today_bal": "780000",
            }]
        }
        parsed_mem = l1_official_pack.parse_treasury_dts_tga_json(memorial_fri_payload)
        self.assertEqual(parsed_mem["earliest_pit_available_date"], "2026-05-26")  # Tuesday
        with self.assertRaises(ValueError):
            l1_official_pack.parse_treasury_dts_tga_json({"data": []})

        # 5. CFTC Disaggregated COT deduplicates (cftc_code, report_date) keeping latest & fails closed on empty
        dup_cot = [
            {
                "report_date_as_yyyy_mm_dd": "2026-11-24",
                "cftc_contract_market_code": "088691",
                "open_interest_all": "500000",
                "m_money_positions_long_all": "200000",
                "m_money_positions_short_all": "40000",
            },
            {
                "report_date_as_yyyy_mm_dd": "2026-12-01",
                "cftc_contract_market_code": "088691",
                "open_interest_all": "510000",
                "m_money_positions_long_all": "210000",
                "m_money_positions_short_all": "30000",
            },
            {
                "report_date_as_yyyy_mm_dd": "2026-12-01",  # duplicate revised row -> must overwrite previous
                "cftc_contract_market_code": "088691",
                "open_interest_all": "510000",
                "m_money_positions_long_all": "220000",
                "m_money_positions_short_all": "30000",
            },
        ]
        parsed_cot = l1_official_pack.parse_cftc_disaggregated_cot_json(dup_cot)
        gold_cot = parsed_cot["contracts"]["088691"]
        self.assertEqual(gold_cot["history_weeks"], 2)
        self.assertEqual(gold_cot["m_money_net"], 190_000)
        self.assertEqual(gold_cot["m_money_net_wow"], 30_000)
        for empty_cot in ([], {"data": []}):
            with self.assertRaises(ValueError):
                l1_official_pack.parse_cftc_disaggregated_cot_json(empty_cot)

        # 6. PBOC TSF/M2 excludes YTD "累计为" phrasing and matches YoY % columns specifically in CSV
        ytd_only = (
            "2026年11月末，广义货币(M2)余额312.5万亿元，同比增长7.4%。"
            "狭义货币(M1)余额65.1万亿元，同比下降1.2%。"
            "2026年前11个月社会融资规模增量累计为31.5万亿元。"
        )
        parsed_ytd = l1_official_pack.parse_pboc_tsf_m2(ytd_only)
        self.assertIsNone(parsed_ytd["tsf_new_100m_cny"])
        self.assertAlmostEqual(parsed_ytd["m2_yoy_pct"], 7.4)

        ytd_plus_monthly = ytd_only + "11月新增社会融资规模为2.45万亿元。"
        parsed_both = l1_official_pack.parse_pboc_tsf_m2(ytd_plus_monthly)
        self.assertAlmostEqual(parsed_both["tsf_new_100m_cny"], 24_500.0)

        pboc_csv = (
            "period,m2_balance_tril,m2_yoy_pct,m1_balance_tril,m1_yoy_pct,tsf_stock_tril,tsf_stock_yoy_pct\n"
            "2026-11,312.5,7.4,65.1,-1.2,408.2,8.2\n"
        )
        parsed_csv = l1_official_pack.parse_pboc_tsf_m2(pboc_csv)
        self.assertAlmostEqual(parsed_csv["m2_yoy_pct"], 7.4)
        self.assertAlmostEqual(parsed_csv["m1_yoy_pct"], -1.2)
        self.assertAlmostEqual(parsed_csv["tsf_stock_yoy_pct"], 8.2)
        self.assertAlmostEqual(parsed_csv["m1_minus_m2_scissor_pp"], -8.6)


if __name__ == "__main__":
    unittest.main()

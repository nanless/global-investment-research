"""Comprehensive offline unit tests for Wave-3 provider upgrades, Damodaran priors,
CN/HK & Global L1 packs, resilient manager, and edgartools-hardened US XBRL extractor.
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
import zipfile

from scripts.gir_core import http_transport
from scripts.providers import (
    cn_hk_l1_pack,
    damodaran_benchmarks,
    global_l1_pack,
    l1_official_pack,
    l1_registry,
    resilient_manager as rmgr,
    us_fundamentals,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _fake_receipt(url: str, body: bytes) -> http_transport.FetchReceipt:
    return http_transport.FetchReceipt(
        url=http_transport.redact_secrets(url),
        received_at="2026-12-25T12:00:00+00:00",
        source_sha256=sha256(body).hexdigest(),
        byte_length=len(body),
    )


def _build_minimal_xlsx(sheet_name: str, rows: list[list[str | float | int]]) -> bytes:
    """Build a valid pure-stdlib `.xlsx` archive in memory for offline fixture testing."""
    shared_strings: list[str] = []
    ss_idx: dict[str, int] = {}

    def _intern(val: str) -> int:
        if val not in ss_idx:
            ss_idx[val] = len(shared_strings)
            shared_strings.append(val)
        return ss_idx[val]

    def _col_name(idx: int) -> str:
        out = ""
        n = idx + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            out = chr(ord("A") + rem) + out
        return out

    row_xml_parts: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells: list[str] = []
        for c_idx, val in enumerate(row):
            if val is None or val == "":
                continue
            ref = f"{_col_name(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                si = _intern(str(val))
                cells.append(f'<c r="{ref}" t="s"><v>{si}</v></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
        + "</sst>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Registry & L1 Official Pack Live-Defect Fixes
# ---------------------------------------------------------------------------

class TestL1RegistryAndOfficialPackFixes(unittest.TestCase):
    def test_safe_url_migrated_and_registry_counts_preserved(self) -> None:
        summary = l1_registry.registry_summary()
        self.assertEqual(summary["l1_official_count"], 12)
        self.assertEqual(summary["l1_extended_count"], 8)
        self.assertEqual(summary["l1_total_official_count"], 20)
        self.assertEqual(summary["l4_sunset_count"], 10)
        self.assertEqual(summary["l2_reference_count"], 1)

        safe_spec = l1_registry.get_l1_source("safe_gold_reserves")
        self.assertIn("https://www.safe.gov.cn/safe/whcb/index.html", safe_spec["urls"])
        self.assertIn("https://www.safe.gov.cn/safe/yhjsh/index.html", safe_spec["urls"])
        self.assertNotIn("17772.html", " ".join(safe_spec["urls"]))
        self.assertEqual(l1_official_pack.SAFE_GOLD_RESERVES_URL, "https://www.safe.gov.cn/safe/whcb/index.html")
        self.assertEqual(l1_official_pack.SAFE_FX_SETTLEMENT_URL, "https://www.safe.gov.cn/safe/yhjsh/index.html")

        # Supplemental Wave-3 registry exists without breaking legacy cardinality assertions
        self.assertIn("damodaran_valuation_priors", l1_registry.L1_WAVE3_EXPANSION_SOURCES)
        self.assertIn("cn_hk_l1_official_suite", l1_registry.L1_WAVE3_EXPANSION_SOURCES)
        self.assertIn("global_l1_official_suite", l1_registry.L1_WAVE3_EXPANSION_SOURCES)

        # Degradation notes attached to unstable external endpoints
        self.assertIn("503", l1_registry.get_l1_source("bis_sdmx_v2")["degradation_strategy"])
        self.assertIn("403", l1_registry.get_l1_source("eia_energy_and_crack_pack")["degradation_strategy"])

    def test_polymarket_4stage_liquidity_gate_and_v2_prices_history(self) -> None:
        now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
        events = [
            {
                "id": "ev1",
                "markets": [
                    {
                        "slug": "healthy-fed-cut",
                        "question": "Will Fed cut 25bps in Jan 2027?",
                        "outcomes": '["Yes","No"]',
                        "outcomePrices": '["0.55","0.45"]',
                        "volume24hr": 80_000,
                        "liquidityNum": 120_000,
                        "bestBid": 0.54,
                        "bestAsk": 0.56,
                        "endDate": "2027-01-29T19:00:00Z",
                        "clobTokenIds": '["tok_yes_1","tok_no_1"]',
                    },
                    {
                        "slug": "illiquid-low-vol",
                        "question": "Low 24h volume market",
                        "outcomes": '["Yes","No"]',
                        "outcomePrices": '["0.40","0.60"]',
                        "volume24hr": 5_000,
                        "liquidityNum": 90_000,
                        "spread": 0.02,
                        "endDate": "2027-02-01T00:00:00Z",
                    },
                    {
                        "slug": "wide-spread-market",
                        "question": "Wide spread market",
                        "outcomes": '["Yes","No"]',
                        "outcomePrices": '["0.50","0.50"]',
                        "volume24hr": 50_000,
                        "liquidityNum": 80_000,
                        "bestBid": 0.45,
                        "bestAsk": 0.55,
                        "endDate": "2027-02-01T00:00:00Z",
                    },
                    {
                        "slug": "near-expiry-tail",
                        "question": "Expiring in 6 hours",
                        "outcomes": '["Yes","No"]',
                        "outcomePrices": '["0.45","0.55"]',
                        "volume24hr": 60_000,
                        "liquidityNum": 70_000,
                        "spread": 0.01,
                        "endDate": "2026-12-25T18:00:00Z",
                    },
                    {
                        "slug": "extreme-prob-market",
                        "question": "Already 99% certain",
                        "outcomes": '["Yes","No"]',
                        "outcomePrices": '["0.99","0.01"]',
                        "volume24hr": 90_000,
                        "liquidityNum": 150_000,
                        "spread": 0.01,
                        "endDate": "2027-03-01T00:00:00Z",
                    },
                ],
            }
        ]
        parsed = l1_official_pack.parse_prediction_market_odds(
            events, apply_liquidity_gate=True, now_utc=now,
        )
        self.assertEqual(parsed["polymarket_count"], 1)
        self.assertEqual(parsed["polymarket_rejected_count"], 4)
        self.assertEqual(parsed["polymarket"][0]["id"], "healthy-fed-cut")
        self.assertEqual(parsed["polymarket"][0]["clob_token_ids"], ["tok_yes_1", "tok_no_1"])

        # Direct gate diagnostics
        raw_mkts = l1_official_pack._parse_polymarket_list(events)
        passed, rejected = l1_official_pack.filter_polymarket_liquidity_gate(raw_mkts, now_utc=now)
        self.assertEqual(len(passed), 1)
        rej_map = {r["id"]: r["gate_rejection_reasons"] for r in rejected}
        self.assertIn("vol24h_below_25000", rej_map["illiquid-low-vol"])
        self.assertIn("spread_above_0.04", rej_map["wide-spread-market"])
        self.assertIn("near_expiry_tail", rej_map["near-expiry-tail"])
        self.assertIn("extreme_probability", rej_map["extreme-prob-market"])

        # v2 prices-history endpoint parser & fetcher
        hist_raw = json.dumps({
            "history": [
                {"t": 1766500000, "p": 0.51},
                {"t": 1766586400, "p": 0.56},
            ]
        }).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(hist_raw, _fake_receipt("https://data-api.polymarket.com/v2/prices-history?tokenId=tok_yes_1", hist_raw)),
        ) as m_hist:
            hist, _ = l1_official_pack.fetch_polymarket_prices_history_v2("tok_yes_1")
        self.assertIn("data-api.polymarket.com/v2/prices-history", m_hist.call_args.args[0])
        self.assertEqual(hist["observations"], 2)
        self.assertAlmostEqual(hist["latest"]["prob"], 0.56)

    def test_kalshi_macro_series_and_v2_fp_fields_and_bis_503_degradation(self) -> None:
        kalshi_v2 = {
            "markets": [
                {
                    "ticker": "KXFEDDECISION-27JAN-H0",
                    "series_ticker": "KXFEDDECISION",
                    "title": "Fed holds rates in Jan 2027",
                    "yes_bid_dollars": "0.6100",
                    "yes_ask_dollars": "0.6300",
                    "volume_fp": "182450.50",
                    "volume_24h_fp": "24100.25",
                    "open_interest_fp": "95200.00",
                }
            ]
        }
        seen_urls: list[str] = []

        def fake_fetch_json(url: str, **kwargs):
            seen_urls.append(url)
            return kalshi_v2, _fake_receipt(url, b"{}")

        with mock.patch.object(http_transport, "fetch_json", side_effect=fake_fetch_json):
            res = l1_official_pack.fetch_kalshi_macro_series()
        self.assertTrue(res["ok"])
        self.assertEqual(len(seen_urls), 4)
        for st in ("KXFEDDECISION", "KXCPI", "KXGDP", "KXRECSSNBER"):
            self.assertTrue(any(f"series_ticker={st}" in u for u in seen_urls))
        m0 = res["markets"][0]
        self.assertAlmostEqual(m0["yes_prob"], 0.62)
        self.assertAlmostEqual(m0["volume_fp"], 182450.5)
        self.assertAlmostEqual(m0["volume_24h_fp"], 24100.25)
        self.assertAlmostEqual(m0["open_interest_fp"], 95200.0)
        self.assertEqual(m0["volume_contracts"], 182450)

        # BIS SDMX 503 graceful cache degradation
        cached = {"series_count": 1, "latest_by_series": {"Q.US": ("2026-Q2", -1.5)}}
        err_503 = HTTPError("https://stats.bis.org/api/v2/data", 503, "Service Unavailable", {}, None)
        with mock.patch.object(http_transport, "fetch_with_receipt", side_effect=err_503):
            deg = l1_official_pack.fetch_bis_sdmx_v2_resilient("WS_CREDIT_GAP", "Q.US", cached_fallback=cached)
            deg_empty = l1_official_pack.fetch_bis_sdmx_v2_resilient("WS_CREDIT_GAP", "Q.US")
        self.assertEqual(deg["status"], "stale_cache_degraded")
        self.assertTrue(deg["stale"])
        self.assertEqual(deg["latest_by_series"]["Q.US"], ("2026-Q2", -1.5))
        self.assertIn("503", deg["degradation_note"])
        self.assertEqual(deg_empty["status"], "degraded_unavailable")


# ---------------------------------------------------------------------------
# 2. Damodaran Benchmarks Parser & Live Snapshot Verification
# ---------------------------------------------------------------------------

class TestDamodaranBenchmarksAndSnapshot(unittest.TestCase):
    def test_offline_xlsx_html_parsers_and_overflow_cleaning(self) -> None:
        xlsx_bytes = _build_minimal_xlsx(
            "ERPs by country",
            [
                ["Country and Equity Risk Premiums"],
                ["Date of update:", "Default spreads corrected on July 9, 2026"],
                ["Enter the current risk premium for a mature equity market", 0.042],
                ["Enter the current risk premium for the US =", 0.0442],
                ["Do you want to adjust...", "Yes"],
                ["If yes, enter the multiplier to use on the default spread", 1.5545],
                ["Country", "Region", "Moody's rating", "Default Spread", "Total Equity Risk Premium", "Country Risk Premium", "CDS", "ERP2", "CRP2"],
                ["United States", "North America", "Aa1", 0.0022, 0.0442, 0.0022, 0.0043, 0.0487, 0.0067],
                ["China", "Asia", "A1", 0.0056, 0.0507, 0.0087, 0.0039, 0.0481, 0.0061],
                ["Hong Kong", "Asia", "Aa3", 0.0048, 0.0494, 0.0074, "############", "#N/A", "NA"],
                ["Japan", "Asia", "A1", 0.0056, 0.0507, 0.0087, 0.0036, 0.0476, 0.0056],
                ["Taiwan", "Asia", "Aa3", 0.0048, 0.0494, 0.0074, "#N/A", "#N/A", "#N/A"],
            ],
        )
        parsed_c = damodaran_benchmarks.parse_ctryprem_xlsx(xlsx_bytes)
        self.assertAlmostEqual(parsed_c["mature_market_erp_pct"], 4.2, places=3)
        self.assertAlmostEqual(parsed_c["us_erp_pct"], 4.42, places=3)
        self.assertEqual(set(parsed_c["focus_markets"].keys()), {"US", "CN", "HK", "JP", "TW"})
        self.assertIsNone(parsed_c["focus_markets"]["HK"]["cds_net_spread_pct"])
        self.assertGreaterEqual(parsed_c["cleaned_overflow_cells"], 5)

        margin_html = """<table>
          <tr><td></td><td></td><td>Gross</td></tr>
          <tr><th>Industry Name</th><th>Number of firms</th><th>Gross Margin</th><th>Net Margin</th>
              <th>Pre-tax Pre-SBC</th><th>Pre-tax Unadj</th><th>After-tax Unadj</th>
              <th>Pre-tax Lease</th><th>After-tax Lease</th><th>Pre-tax L&RD</th><th>After-tax L&RD</th>
              <th>EBITDA/Sales</th><th>EBITDASGA</th><th>EBITDARD</th><th>COGS</th><th>RD</th><th>SGA</th>
              <th>Stock-Based Compensation/Sales</th><th>Lease/Sales</th></tr>
          <tr><td>Software (System &amp; Application)</td><td>340</td><td>71.50%</td><td>22.10%</td>
              <td>30.20%</td><td>23.00%</td><td>19.50%</td><td>23.10%</td><td>19.60%</td><td>25.00%</td><td>21.20%</td>
              <td>28.40%</td><td>50.00%</td><td>42.00%</td><td>28.50%</td><td>14.20%</td><td>22.00%</td>
              <td>7.20%</td><td>############</td></tr>
        </table>"""
        m_parsed = damodaran_benchmarks.parse_margin_html(margin_html)
        sw = m_parsed["industries"]["Software (System & Application)"]
        self.assertAlmostEqual(sw["sbc_sales_pct"], 7.2)
        self.assertIsNone(sw["lease_expense_sales_pct"])
        self.assertEqual(m_parsed["cleaned_overflow_cells"], 1)

        ratings_html = """<table>
          <tr><td>></td><td>&le; to</td><td>Rating is</td><td>Spread is</td><td></td><td>gt</td><td>lte</td><td>Rating</td><td>Spread</td></tr>
          <tr><td>-100000</td><td>0.199999</td><td>D2/D</td><td>19.00%</td><td></td><td>-100000</td><td>0.049999</td><td>D2/D</td><td>19.00%</td></tr>
          <tr><td>8.50</td><td>100000</td><td>Aaa/AAA</td><td>0.40%</td><td></td><td>3</td><td>100000</td><td>Aaa/AAA</td><td>0.40%</td></tr>
        </table>"""
        r_parsed = damodaran_benchmarks.parse_ratings_html(ratings_html)
        self.assertEqual(damodaran_benchmarks.lookup_synthetic_rating(12.0, r_parsed)["rating"], "Aaa/AAA")
        self.assertEqual(damodaran_benchmarks.lookup_synthetic_rating(0.02, r_parsed, is_financial=True)["rating"], "D2/D")

    def test_persisted_live_damodaran_priors_json_integrity(self) -> None:
        snap_path = REPO_ROOT / "equity/state/damodaran_priors.json"
        self.assertTrue(snap_path.is_file(), "equity/state/damodaran_priors.json must exist")
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
        self.assertEqual(snap["schema_version"], "damodaran_priors_v1")
        self.assertIsNotNone(snap["country_erp"]["mature_market_erp_pct"])
        self.assertIsNotNone(snap["country_erp"]["us_erp_pct"])
        self.assertIsNotNone(snap["country_erp"]["equity_to_bond_vol_multiplier"])
        self.assertEqual(set(snap["country_erp"]["focus_markets"].keys()), {"US", "CN", "HK", "JP", "TW"})
        self.assertGreaterEqual(snap["industry_count"], 90)
        self.assertEqual(len(snap["sources"]), 9)
        for src_name, rec in snap["sources"].items():
            with self.subTest(source=src_name):
                self.assertTrue(rec["url"].startswith("https://pages.stern.nyu.edu/"))
                self.assertEqual(len(rec["source_sha256"]), 64)

        # Verify SBC/Sales exists on real industries and snapshot_sha256 verifies cleanly
        has_sbc = sum(1 for ind in snap["industries"].values() if (ind.get("summary") or {}).get("sbc_sales_pct") is not None)
        self.assertGreater(has_sbc, 80)

        saved_hash = snap.pop("snapshot_sha256")
        recomputed = sha256(
            json.dumps(snap, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(saved_hash, recomputed)


# ---------------------------------------------------------------------------
# 3. CN/HK L1 Official Pack Tests
# ---------------------------------------------------------------------------

class TestCnHkL1Pack(unittest.TestCase):
    def test_chinabond_9_curves_and_hkex_derivatives_iv(self) -> None:
        cb_payload = {
            "trade_date": "2026-12-25",
            "curves": {
                "CGB": {"1Y": 1.35, "2Y": 1.42, "3Y": 1.50, "10Y": 1.88},
                "CDB": {"10Y": 1.98},
                "AAA_MTN": {"3Y": 1.82},
                "AA_PLUS_MTN": {"3Y": 2.02},
            },
        }
        cb = cn_hk_l1_pack.parse_chinabond_yield_curves(cb_payload)
        self.assertEqual(len(cn_hk_l1_pack.CHINABOND_9_CURVES), 9)
        self.assertAlmostEqual(cb["spreads_bps"]["cgb_10y_minus_2y_bps"], 46.0)
        self.assertAlmostEqual(cb["spreads_bps"]["aa_plus_mtn_minus_cgb_3y_bps"], 52.0)

        hsio_txt = """<html><pre>
        DATE: 2026-12-25
        DEC-26  20000  C  420  450  400  435  22.5  3200  12000
        DEC-26  20000  P  380  410  360  390  24.5  4800  15000
        </pre></html>"""
        hkex = cn_hk_l1_pack.parse_hkex_derivatives_daily_report(hsio_txt, product="hsio")
        self.assertAlmostEqual(hkex["volume_pcr"], 1.5)
        self.assertAlmostEqual(hkex["oi_pcr"], 1.25)
        self.assertGreater(hkex["weighted_iv_pct"], 23.0)

        cusf_txt = "DATE: 2026-12-25\nMAR-27 7.2100 7.2250 7.1980 7.2180 +0.0040 12500 34000\n"
        cusf = cn_hk_l1_pack.parse_hkex_derivatives_daily_report(cusf_txt, product="cusf")
        self.assertEqual(cusf["total_volume"], 12500)

    def test_cfets_shfe_sge_14gold_sse_pcr_hkma_csd(self) -> None:
        cfets_raw = {"records": [{"showDateEN": "2026-12-25", "FR001": "1.45", "FR007": "1.78"}]}
        cf = cn_hk_l1_pack.parse_cfets_series(cfets_raw, endpoint_name="FrrHis")
        self.assertEqual(cf["latest"]["FR007"], 1.78)

        shfe_mkt = {
            "report_date": "20261225",
            "o_curinstrument": [
                {"PRODUCTID": "au_f", "DELIVERYMONTH": "2702", "SETTLEMENTPRICE": "645.20", "VOLUME": "180000", "OPENINTEREST": "210000"},
                {"PRODUCTID": "au_f", "DELIVERYMONTH": "小计", "SETTLEMENTPRICE": "0", "VOLUME": "180000", "OPENINTEREST": "210000"},
            ],
        }
        shfe = cn_hk_l1_pack.parse_shfe_ine_market_json(shfe_mkt)
        self.assertEqual(shfe["main_contracts"]["au"]["contract"], "au2702")

        wh_html = "<table><tr><td>黄金</td><td>12540</td><td>+360</td></tr><tr><td>白银</td><td>1120000</td><td>-5000</td></tr></table>"
        wh = cn_hk_l1_pack.parse_shfe_ine_warehouse_html(wh_html)
        self.assertAlmostEqual(wh["by_commodity"]["黄金"]["registered_warrant"], 12540.0)

        sge_html = "<table><tr><td>Au99.99</td><td>640.0</td><td>648.0</td><td>639.0</td><td>646.50</td><td>644.1</td><td>18200</td></tr></table>"
        sge = cn_hk_l1_pack.parse_sge_spot_table(sge_html)
        self.assertAlmostEqual(sge["by_contract"]["Au99.99"]["close"], 646.5)

        self.assertEqual(len(cn_hk_l1_pack.CHINA_14_GOLD_ETFS), 14)
        etf_rows = [
            {"code": "518880", "nav": 6.15, "price": 6.18, "shares": 5_000_000_000, "nav_date": "2026-12-25"},
            {"code": "518660", "nav": 6.20, "price": 6.20, "shares": 1_000_000_000, "nav_date": "2026-12-25"},
        ]
        etfs = cn_hk_l1_pack.parse_china_14_gold_etfs_nav(etf_rows, au9999_cny_g=646.5)
        self.assertEqual(etfs["covered_count"], 2)
        self.assertAlmostEqual(etfs["total_aum_cny_100m"], 369.5, places=1)
        self.assertGreater(etfs["implied_gold_tonnes"], 50.0)

        sse_raw = json.dumps({
            "result": [{
                "SECURITY_ID": "510050",
                "SECURITY_ABBR": "50ETF",
                "TRADE_DATE": "2026-12-25",
                "CALL_VOLUME": "1000000",
                "PUT_VOLUME": "1200000",
                "CALL_POSITION": "1500000",
                "PUT_POSITION": "1400000",
            }]
        }).encode()
        with mock.patch.object(
            http_transport,
            "fetch_with_receipt",
            return_value=(sse_raw, _fake_receipt(cn_hk_l1_pack.SSE_OPTION_DAILY_URL, sse_raw)),
        ) as m_sse:
            sse_pcr, _ = cn_hk_l1_pack.fetch_sse_etf_option_pcr("2026-12-25")
        self.assertEqual(m_sse.call_args.kwargs["headers"]["Referer"], "https://www.sse.com.cn/")
        self.assertAlmostEqual(sse_pcr["by_underlying"]["510050"]["volume_pcr"], 1.2)
        self.assertEqual(sse_pcr["by_underlying"]["510050"]["sentiment_regime"], "elevated_hedging_fear")

        hkma_ext = cn_hk_l1_pack.parse_hkma_extended_records(
            {"result": {"records": [{"end_of_date": "2026-12-24", "efbn_10y_yield": 3.82}]}},
            dataset="efbn_yields",
        )
        self.assertAlmostEqual(hkma_ext["latest_metrics"]["efbn_10y_yield"], 3.82)

        csd = cn_hk_l1_pack.parse_hk_csd_json(
            {"tableId": "510-60001", "dataSet": [{"period": "202611", "figure": "108.4", "freq": "M"}]}
        )
        self.assertAlmostEqual(csd["latest"]["value"], 108.4)


# ---------------------------------------------------------------------------
# 4. Global L1 Official Pack Tests
# ---------------------------------------------------------------------------

class TestGlobalL1Pack(unittest.TestCase):
    def test_ofr_nyfed_sofr_tail_jgb_jpx_twse_nsdl_lbma(self) -> None:
        fsi_csv = "Date,OFR FSI,Credit,Equity valuation,Safe assets,Funding,Volatility\n2026-12-23,1.45,0.4,0.2,0.1,0.35,0.4\n"
        fsi = global_l1_pack.parse_ofr_fsi_csv(fsi_csv)
        self.assertEqual(fsi["stress_regime"], "elevated_stress")
        self.assertAlmostEqual(fsi["components"]["funding"], 0.35)

        stfm = global_l1_pack.parse_ofr_stfm_json([["2026-12-23", 4.32], ["2026-12-24", 4.38]])
        self.assertEqual(stfm["latest"], ("2026-12-24", 4.38))

        nyfed = global_l1_pack.parse_nyfed_reference_rates_json({
            "refRates": [{
                "effectiveDate": "2026-12-24",
                "type": "SOFR",
                "percentRate": 4.35,
                "volumeInBillions": 2150.0,
                "percentPercentile1": 4.28,
                "percentPercentile25": 4.33,
                "percentPercentile75": 4.40,
                "percentPercentile99": 4.65,
            }]
        })
        self.assertAlmostEqual(nyfed["sofr_p99_minus_p50_bps"], 30.0)
        self.assertEqual(nyfed["funding_plumbing_regime"], "acute_repo_tail_stress")

        jgb_csv = "Interest Rate\nDate,1Y,2Y,10Y,30Y\n2026/12/24,0.65,0.85,1.45,2.35\n"
        jgb = global_l1_pack.parse_japan_mof_jgb_csv(jgb_csv)
        self.assertAlmostEqual(jgb["slope_10y_2y_bps"], 60.0)
        self.assertAlmostEqual(jgb["slope_30y_10y_bps"], 90.0)

        jpx_xlsx = _build_minimal_xlsx(
            "InvestorType",
            [
                ["Investor Category", "Sales", "Purchases", "Balance"],
                ["Foreigners", 120000, 145000, 25000],
                ["Individuals", 90000, 82000, -8000],
            ],
        )
        jpx = global_l1_pack.parse_jpx_weekly_investor_xlsx(jpx_xlsx)
        self.assertAlmostEqual(jpx["by_category"]["foreigners"]["net_balance"], 25000.0)

        bw = global_l1_pack.parse_twse_bwibbu_all([{"Code": "2330", "Name": "台積電", "PEratio": "22.5", "DividendYield": "1.6", "PBratio": "6.8"}])
        self.assertAlmostEqual(bw["by_code"]["2330"]["pe_ratio"], 22.5)
        bfi = global_l1_pack.parse_twse_bfi82u({"date": "20261224", "data": [["外資及陸資(不含外資自營商)", "120000000000", "105000000000", "15000000000"]]})
        self.assertAlmostEqual(bfi["by_institution"]["外資及陸資(不含外資自營商)"]["net_twd_100m"], 150.0)
        t86 = global_l1_pack.parse_twse_t86({"date": "20261224", "data": [["2330", "台積電", "20000", "10000", "10000", "0", "12000"]]})
        self.assertEqual(t86["by_code"]["2330"]["foreign_net_shares"], 10000)

        nsdl = global_l1_pack.parse_nsdl_fpi_daily(
            "<table><tr><td>2026-12-24</td><td>Equity</td><td>1500.5</td><td>178.2</td></tr>"
            "<tr><td>2026-12-24</td><td>Debt</td><td>-300.0</td><td>-35.6</td></tr></table>"
        )
        self.assertAlmostEqual(nsdl["equity_net_inr_crore"], 1500.5)
        self.assertAlmostEqual(nsdl["total_net_inr_crore"], 1200.5)

        lbma_xlsx = _build_minimal_xlsx(
            "Vault",
            [
                ["Date", "Gold (tonnes)", "Silver (tonnes)"],
                ["2026-10", 8720.5, 25800.0],
                ["2026-11", 8765.0, 25650.0],
            ],
        )
        lbma = global_l1_pack.parse_lbma_vault_xlsx(lbma_xlsx)
        self.assertAlmostEqual(lbma["gold_mom_delta_tonnes"], 44.5)
        self.assertAlmostEqual(lbma["silver_mom_delta_tonnes"], -150.0)

    def test_treasury_cleveland_oecd_finra_portwatch_gdelt(self) -> None:
        td = global_l1_pack.parse_treasurydirect_auctions_json([{
            "cusip": "912828XX1",
            "issueDate": "2026-12-15T00:00:00",
            "securityType": "Note",
            "securityTerm": "10-Year",
            "highYield": "4.285",
            "bidToCoverRatio": "2.52",
            "totalAccepted": "42000000000",
            "indirectBidderAccepted": "29400000000",
        }])
        self.assertAlmostEqual(td["latest"]["indirect_pct"], 70.0)

        tic_txt = (
            "Country               Oct 2026    Sep 2026\n"
            "Japan                 1125.4      1118.2\n"
            "China, Mainland        762.1       768.5\n"
        )
        tic = global_l1_pack.parse_treasury_tic_table5_txt(tic_txt)
        self.assertAlmostEqual(tic["by_country"]["Japan"]["mom_delta_usd_b"], 7.2)
        self.assertAlmostEqual(tic["by_country"]["China, Mainland"]["mom_delta_usd_b"], -6.4)

        clev = global_l1_pack.parse_cleveland_fed_nowcast_json({"updated": "2026-12-24", "CPI": 2.65, "Core CPI": 3.05, "PCE": 2.42})
        self.assertAlmostEqual(clev["metrics"]["core_cpi"], 3.05)

        oecd_csv = "REF_AREA,TIME_PERIOD,OBS_VALUE\nUSA,2026-10,100.2\nUSA,2026-11,100.5\nCHN,2026-11,99.4\n"
        cli = global_l1_pack.parse_oecd_sdmx_cli(oecd_csv)
        self.assertEqual(cli["latest_by_area"]["USA"]["cycle_phase"], "expansion")

        regsho = global_l1_pack.parse_finra_regsho_daily_txt(
            "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n"
            "20261224|NVDA|18000000|300000|40000000|B,Q,N\n"
            "20261224|AAPL|10000000|100000|30000000|B,Q,N\n",
            symbols=["NVDA"],
        )
        self.assertEqual(regsho["symbol_count"], 1)
        self.assertAlmostEqual(regsho["by_symbol"]["NVDA"]["short_volume_ratio_pct"], 45.0)

        # IMF PortWatch 24 chokepoints AIS disruption check
        feats = []
        for d in range(1, 31):
            n_tot = 30 if d >= 24 else 80
            feats.append({"attributes": {"portname": "Strait of Hormuz", "date": f"2026-11-{d:02d}", "n_total": n_tot, "n_tanker": 15, "n_container": 5, "capacity": 200000}})
        pw = global_l1_pack.parse_imf_portwatch_ais_json({"features": feats})
        self.assertEqual(pw["tracked_global_chokepoints"], 24)
        self.assertTrue(pw["by_chokepoint"]["Strait of Hormuz"]["disruption_alert"])

        # GDELT 2.0 lastupdate + 15m ZIP
        lu = global_l1_pack.parse_gdelt_lastupdate_txt(
            "12345 abcdef0123456789 http://data.gdeltproject.org/gdeltv2/20261225120000.export.CSV.zip\n"
        )
        self.assertTrue(lu["entries"]["export"]["url"].endswith(".export.CSV.zip"))
        cols1 = [""] * 36
        cols1[7], cols1[29], cols1[30], cols1[34] = "USA", "4", "-7.5", "-4.2"
        cols2 = [""] * 36
        cols2[7], cols2[29], cols2[30], cols2[34] = "CHN", "1", "3.5", "1.2"
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("20261225120000.export.CSV", "\t".join(cols1) + "\n" + "\t".join(cols2) + "\n")
        gd = global_l1_pack.parse_gdelt_v2_export_zip(zbuf.getvalue())
        self.assertEqual(gd["event_count"], 2)
        self.assertAlmostEqual(gd["material_conflict_ratio_pct"], 50.0)
        self.assertAlmostEqual(gd["avg_goldstein_scale"], -2.0)


# ---------------------------------------------------------------------------
# 5. ResilientProviderManager Tests (probe_token, quarantine, semaphore, empty distinction)
# ---------------------------------------------------------------------------

class TestResilientProviderManager(unittest.TestCase):
    def test_circuit_breaker_probe_token_prevents_half_open_stampede(self) -> None:
        now = {"t": 100.0}
        brk = rmgr.CircuitBreaker(name="bis:gap", failure_threshold=2, recovery_timeout_s=30.0, clock=lambda: now["t"])

        brk.record_failure()
        self.assertEqual(brk.state, rmgr.CircuitState.CLOSED)
        brk.record_failure()
        self.assertEqual(brk.state, rmgr.CircuitState.OPEN)
        self.assertEqual(brk.allow_request(), (False, None))

        # Advance past recovery_timeout_s -> exactly ONE caller wins probe_token
        now["t"] = 135.0
        allowed1, tok1 = brk.allow_request()
        allowed2, tok2 = brk.allow_request()
        self.assertTrue(allowed1)
        self.assertIsNotNone(tok1)
        self.assertFalse(allowed2)
        self.assertIsNone(tok2)
        self.assertEqual(brk.state, rmgr.CircuitState.HALF_OPEN)

        # Forged/stale token CANNOT mutate HALF_OPEN state!
        self.assertFalse(brk.record_success(probe_token="forged-token"))
        self.assertFalse(brk.record_failure(probe_token="forged-token"))
        self.assertEqual(brk.state, rmgr.CircuitState.HALF_OPEN)

        # Valid probe_token closes the circuit cleanly
        self.assertTrue(brk.record_success(probe_token=tok1))
        self.assertEqual(brk.state, rmgr.CircuitState.CLOSED)

    def test_empty_legitimate_vs_rate_limited_quarantine_and_negative_cache(self) -> None:
        now = {"t": 1000.0}
        mgr = rmgr.ResilientProviderManager(
            rmgr.ResilientProviderConfig(
                global_max_concurrency=4,
                per_provider_max_concurrency=2,
                failure_threshold=2,
                recovery_timeout_s=60.0,
                negative_cache_ttl_s=20.0,
                rate_limit_negative_ttl_s=30.0,
            ),
            clock=lambda: now["t"],
        )

        # 1. EMPTY_LEGITIMATE NEVER trips circuit breaker or populates negative cache
        for _ in range(5):
            r = mgr.execute("sec", "sec:holiday", lambda: [])
            self.assertEqual(r.outcome, rmgr.FetchOutcome.EMPTY_LEGITIMATE)
            self.assertTrue(r.ok)
            self.assertFalse(r.from_negative_cache)
        self.assertEqual(mgr.get_breaker("sec:holiday").state, rmgr.CircuitState.CLOSED)

        # 2. EMPTY_RATE_LIMITED populates short-TTL negative cache and isolates only its quarantine_key
        calls = {"n": 0}

        def throttled():
            calls["n"] += 1
            raise HTTPError("https://api.example/x", 429, "Too Many Requests", {}, None)

        r1 = mgr.execute("poly", "poly:key_a", throttled)
        self.assertEqual(r1.outcome, rmgr.FetchOutcome.EMPTY_RATE_LIMITED)
        self.assertEqual(calls["n"], 1)

        # Second call within negative TTL returns from negative cache without hitting upstream
        r2 = mgr.execute("poly", "poly:key_a", throttled)
        self.assertEqual(r2.outcome, rmgr.FetchOutcome.EMPTY_RATE_LIMITED)
        self.assertTrue(r2.from_negative_cache)
        self.assertEqual(calls["n"], 1)

        # Sibling key on SAME provider remains completely unaffected!
        r_sib = mgr.execute("poly", "poly:key_b", lambda: {"ok": 1})
        self.assertEqual(r_sib.outcome, rmgr.FetchOutcome.SUCCESS)
        self.assertEqual(r_sib.value, {"ok": 1})

        # After neg-cache expires, second failure trips breaker to OPEN
        now["t"] += 35.0
        r3 = mgr.execute("poly", "poly:key_a", throttled)
        self.assertEqual(r3.outcome, rmgr.FetchOutcome.EMPTY_RATE_LIMITED)
        self.assertEqual(mgr.get_breaker("poly:key_a").state, rmgr.CircuitState.OPEN)

        # Explicit quarantine isolation
        mgr.quarantine("poly:key_b", ttl_s=15.0, reason="bad_symbol")
        rq = mgr.execute("poly", "poly:key_b", lambda: {"ok": 2})
        self.assertEqual(rq.outcome, rmgr.FetchOutcome.QUARANTINED)
        now["t"] += 20.0
        rq_after = mgr.execute("poly", "poly:key_b", lambda: {"ok": 2})
        self.assertEqual(rq_after.outcome, rmgr.FetchOutcome.SUCCESS)

    def test_bounded_semaphore_enforces_concurrency_ceiling(self) -> None:
        mgr = rmgr.ResilientProviderManager(
            rmgr.ResilientProviderConfig(global_max_concurrency=2, per_provider_max_concurrency=2)
        )
        active = {"n": 0, "peak": 0}
        lock = threading.Lock()

        def work():
            with lock:
                active["n"] += 1
                active["peak"] = max(active["peak"], active["n"])
            time.sleep(0.03)
            with lock:
                active["n"] -= 1
            return "done"

        threads = [
            threading.Thread(target=mgr.execute, args=("p1", f"p1:k{i}", work))
            for i in range(6)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertLessEqual(active["peak"], 2)

    def test_half_open_probe_unsettled_on_classifier_or_base_exception_rolls_back_cleanly(self) -> None:
        now = {"t": 100.0}
        mgr = rmgr.ResilientProviderManager(
            rmgr.ResilientProviderConfig(
                failure_threshold=1,
                recovery_timeout_s=30.0,
                negative_cache_ttl_s=5.0,
            ),
            clock=lambda: now["t"],
        )

        # Trip breaker to OPEN
        r_fail = mgr.execute("p", "p:k1", lambda: (_ for _ in ()).throw(TimeoutError("down")))
        self.assertEqual(r_fail.outcome, rmgr.FetchOutcome.ERROR_TRANSIENT)
        brk = mgr.get_breaker("p:k1")
        self.assertEqual(brk.state, rmgr.CircuitState.OPEN)

        # 1. Advance to HALF_OPEN; classify_result raises RuntimeError -> probe_token must be rolled back to OPEN
        now["t"] += 35.0

        def broken_classifier(_val):
            raise RuntimeError("classifier bug")

        with self.assertRaises(RuntimeError):
            mgr.execute("p", "p:k1", lambda: {"ok": 1}, classify_result=broken_classifier)
        self.assertEqual(brk.state, rmgr.CircuitState.OPEN)
        self.assertIsNone(brk.active_probe_token)

        # 2. Advance again to HALF_OPEN; fn raises a BaseException -> probe_token must also roll back to OPEN
        class _ProbeAbort(BaseException):
            pass

        now["t"] += 35.0
        with self.assertRaises(_ProbeAbort):
            mgr.execute("p", "p:k1", lambda: (_ for _ in ()).throw(_ProbeAbort("aborted")))
        self.assertEqual(brk.state, rmgr.CircuitState.OPEN)
        self.assertIsNone(brk.active_probe_token)

        # 3. After another recovery timeout, a healthy probe recovers to CLOSED (no permanent deadlock!)
        now["t"] += 35.0
        r_ok = mgr.execute("p", "p:k1", lambda: {"recovered": True})
        self.assertEqual(r_ok.outcome, rmgr.FetchOutcome.SUCCESS)
        self.assertEqual(brk.state, rmgr.CircuitState.CLOSED)


# ---------------------------------------------------------------------------
# 6. US XBRL Edgartools 10 Iron-Law Hardening Tests
# ---------------------------------------------------------------------------

class TestUsXbrlEdgartoolsHardening(unittest.TestCase):
    def test_synonym_full_candidate_evaluation_defeats_asc606_stale_tag(self) -> None:
        # First-listed tag `RevenueFromContractWithCustomerExcludingAssessedTax` stopped in 2021,
        # while second-listed `Revenues` continues to 2026 -> MUST pick fresher 2026 value!
        cf = {
            "entityName": "ASC606 Switch Corp",
            "facts": {
                "us-gaap": {
                    "RevenueFromContractWithCustomerExcludingAssessedTax": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2021-01-01", "end": "2021-12-31", "filed": "2022-02-20", "val": 50_000_000_000}
                            ]
                        }
                    },
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 125_000_000_000}
                            ]
                        }
                    },
                }
            },
        }
        m = us_fundamentals.extract_xbrl_companyfacts_metrics(cf)
        self.assertAlmostEqual(m["revenue"], 125_000_000_000.0)

    def test_ifrs_full_isolation_forbids_us_gaap_fallback(self) -> None:
        # FPI filing in ifrs-full with Revenue, plus stale/stray us-gaap NetIncomeLoss ->
        # primary taxonomy is ifrs-full, so NetIncomeLoss in us-gaap MUST NOT leak into net_income!
        cf = {
            "entityName": "European FPI Corp",
            "facts": {
                "ifrs-full": {
                    "Revenue": {
                        "units": {
                            "EUR": [
                                {"form": "20-F", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-03-15", "val": 30_000_000_000}
                            ]
                        }
                    },
                },
                "us-gaap": {
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2020-01-01", "end": "2020-12-31", "filed": "2021-02-15", "val": 9_999_999_999}
                            ]
                        }
                    }
                },
            },
        }
        m = us_fundamentals.extract_xbrl_companyfacts_metrics(cf)
        self.assertEqual(m["primary_taxonomy"], "ifrs-full")
        self.assertAlmostEqual(m["revenue"], 30_000_000_000.0)
        self.assertIsNone(m["net_income"])

    def test_disjoint_duration_buckets_and_q4_fy_minus_ytd9m_validation(self) -> None:
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(90), "Q")
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(120), "Q")
        self.assertIsNone(us_fundamentals.classify_xbrl_duration_bucket(130))  # Gap between Q & YTD6M
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(180), "YTD6M")
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(229), "YTD6M")
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(230), "YTD9M")
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(272), "YTD9M")
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(364), "FY")
        self.assertEqual(us_fundamentals.classify_xbrl_duration_bucket(410), "FY")
        self.assertIsNone(us_fundamentals.classify_xbrl_duration_bucket(430))

        # Q4 = FY - YTD9M (91 days, strictly within 70..120d) enables contiguous 4Q TTM
        facts_q4_derived = [
            {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 400.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-01", "val": 280.0},
            # Derived Q4 2025 = 400 - 280 = 120 (Oct 1 .. Dec 31 = 91d)
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-03-31", "filed": "2026-05-01", "val": 110.0},
            {"form": "10-Q", "start": "2026-04-01", "end": "2026-06-30", "filed": "2026-08-01", "val": 115.0},
            {"form": "10-Q", "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-01", "val": 125.0},
        ]
        ttm_rev, src_rev = us_fundamentals._compute_true_ttm_from_xbrl_facts(
            facts_q4_derived, allow_annual_fallback=False, per_share=False
        )
        self.assertAlmostEqual(ttm_rev, 470.0, places=2)  # 120 + 110 + 115 + 125
        self.assertEqual(src_rev, "sec_xbrl_4q_ttm:2026-09-30")

    def test_eps_recomputed_from_ttm_ni_over_was_and_forbids_4q_eps_sum(self) -> None:
        # Four standalone quarterly EPS facts MUST NOT be summed when per_share=True!
        facts_4q_eps = [
            {"form": "10-Q", "start": "2025-10-01", "end": "2025-12-31", "filed": "2026-02-01", "val": 2.0},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-03-31", "filed": "2026-05-01", "val": 2.2},
            {"form": "10-Q", "start": "2026-04-01", "end": "2026-06-30", "filed": "2026-08-01", "val": 2.5},
            {"form": "10-Q", "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-01", "val": 2.8},
        ]
        eps_sum, eps_src = us_fundamentals._compute_true_ttm_from_xbrl_facts(
            facts_4q_eps, allow_annual_fallback=False, per_share=True
        )
        self.assertIsNone(eps_sum)
        self.assertIsNone(eps_src)

        # CompanyFacts with NetIncomeLoss + WeightedAverageNumberOfDilutedSharesOutstanding ->
        # MUST recompute TTM EPS = TTM_NI / Avg_WAS!
        cf = {
            "entityName": "Buyback Recompute Corp",
            "facts": {
                "us-gaap": {
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 10_000_000_000}
                            ]
                        }
                    },
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {
                        "units": {
                            "shares": [
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 800_000_000}
                            ]
                        }
                    },
                    "EarningsPerShareDiluted": {
                        "units": {
                            "USD/shares": [
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 12.00}
                            ]
                        }
                    },
                }
            },
        }
        m = us_fundamentals.extract_xbrl_companyfacts_metrics(cf)
        self.assertAlmostEqual(m["xbrl_ttm_eps"], 12.5, places=4)  # 10B / 800M = 12.50
        self.assertEqual(m["xbrl_ttm_eps_source"], "sec_xbrl_recomputed_ni_over_was:2025-12-31")
        self.assertAlmostEqual(m["xbrl_ttm_eps_reported"], 12.0, places=4)

    def test_strict_filed_by_pit_prefilter_and_latest_split_effective_date(self) -> None:
        # 1. filed_by strictly blocks a 2025 FY 10-K filed in Feb 2026 when filed_by="2026-01-31"
        cf = {
            "entityName": "PIT Strict Corp",
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-15", "val": 100e9},
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-18", "val": 140e9},
                            ]
                        }
                    }
                }
            },
        }
        m_jan = us_fundamentals.extract_xbrl_companyfacts_metrics(cf, filed_by="2026-01-31")
        m_mar = us_fundamentals.extract_xbrl_companyfacts_metrics(cf, filed_by="2026-03-01")
        self.assertAlmostEqual(m_jan["revenue"], 100e9)
        self.assertAlmostEqual(m_mar["revenue"], 140e9)

        # 2. Split detection picks LATEST effective date across multiple comparative restatements
        split_facts = [
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-03-31", "filed": "2025-05-01", "val": 10.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-03-31", "filed": "2026-05-02", "val": 1.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-06-30", "filed": "2025-08-01", "val": 20.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-06-30", "filed": "2026-08-03", "val": 2.0},
        ]
        sp = us_fundamentals.detect_latest_xbrl_split_event(split_facts)
        self.assertIsNotNone(sp)
        self.assertEqual(sp["latest_effective_date"], "2026-08-03")
        self.assertAlmostEqual(sp["split_factor"], 10.0, places=2)


if __name__ == "__main__":
    unittest.main()

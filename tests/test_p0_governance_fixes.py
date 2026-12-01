"""Regression tests for Phase P0-B critical data-source, math, monitor & compliance fixes."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gold"))
sys.path.insert(0, str(REPO_ROOT / "equity"))

import lint_readability as gold_lint  # noqa: E402
import lint_equity as equity_lint  # noqa: E402
from scripts import (  # noqa: E402
    build_site,
    edition_inventory,
    edition_public_claims,
    equity_annual_evidence,
    equity_funding_study,
    non_equity_commodities,
    non_equity_funds,
    realtime_monitor,
)


class TestP0GovernanceFixes(unittest.TestCase):
    def test_shfe_warehouse_float_integer_parsing_and_eia_key_redaction(self) -> None:
        self.assertEqual(non_equity_commodities._parse_warehouse_int("2,961,000.0000"), 2961000)
        self.assertEqual(non_equity_commodities._parse_warehouse_int("-500.00"), -500)
        with self.assertRaises(ValueError):
            non_equity_commodities._parse_warehouse_int("12.34")

        with mock.patch.dict(os.environ, {"EIA_API_KEY": "secret_user_key_123"}):
            url = non_equity_commodities._eia_series_url("PET.RWTC.D")
            self.assertIn("api_key=secret_user_key_123", url)
            redacted = non_equity_commodities._redact_api_key(url)
            self.assertNotIn("secret_user_key_123", redacted)
            self.assertIn("api_key=REDACTED", redacted)

        demo_url = "https://api.eia.gov/v2/seriesid/PET.RWTC.D?api_key=DEMO_KEY"
        self.assertEqual(non_equity_commodities._redact_api_key(demo_url), demo_url)

    def test_global_commodity_issue_window_recognizes_cme_maintenance_and_weekend(self) -> None:
        ny = ZoneInfo("America/New_York")
        # Weekday CME daily close 17:15 NY with origin == same NY day -> full_period
        wed_maint = datetime(2026, 12, 2, 17, 15, tzinfo=ny)
        self.assertEqual(
            non_equity_commodities.issue_window(
                {"id": "cmd_GC", "origin_date": "2026-12-02"}, wed_maint
            ),
            "full_period",
        )
        # Saturday NY with Friday origin -> full_period
        sat = datetime(2026, 12, 5, 10, 0, tzinfo=ny)
        self.assertEqual(
            non_equity_commodities.issue_window(
                {"id": "cmd_GC", "origin_date": "2026-12-04"}, sat
            ),
            "full_period",
        )
        # Weekday trading hours with prior day origin -> intraday
        thu_open = datetime(2026, 12, 3, 10, 0, tzinfo=ny)
        self.assertEqual(
            non_equity_commodities.issue_window(
                {"id": "cmd_GC", "origin_date": "2026-12-02"}, thu_open
            ),
            "intraday",
        )

    def test_ucits_london_usd_ticker_mapping(self) -> None:
        self.assertEqual(non_equity_funds.symbol_for("SWDA", "uk-stock"), "IWDA.L")
        self.assertEqual(non_equity_funds.symbol_for("EQQQ", "uk-stock"), "EQQU.L")
        self.assertEqual(non_equity_funds.symbol_for("CSPX", "uk-stock"), "CSPX.L")

    def test_edition_inventory_share_count_fallback_and_non_exchange_guard(self) -> None:
        def fake_get(url: str, referer: str | None = None) -> bytes:
            if "STAT_DATE=2026-11-30" in url:
                return json.dumps({"result": []}).encode("utf-8")
            if "STAT_DATE=2026-11-29" in url:
                return json.dumps({"result": []}).encode("utf-8")
            if "STAT_DATE=2026-11-28" in url:
                return json.dumps(
                    {"result": [{"SEC_CODE": "510300", "STAT_DATE": "2026-11-28", "TOT_VOL": "1,234.5"}]}
                ).encode("utf-8")
            return json.dumps(
                [{"data": [{"fund_code": "159915", "size_date": "2026-11-27", "current_size": "500.25"}]}]
            ).encode("utf-8")

        with mock.patch.object(edition_inventory.funds, "get", side_effect=fake_get):
            sse = edition_inventory.share_count("510300", "2026-11-30")
            self.assertEqual(sse["units_10k"], 1234.5)
            self.assertEqual(sse["day"], "2026-11-30")
            self.assertEqual(sse["share_day"], "2026-11-28")

            szse = edition_inventory.share_count("159915", "2026-11-30")
            self.assertEqual(szse["units_10k"], 500.25)
            self.assertEqual(szse["share_day"], "2026-11-27")

    def test_sec_user_agent_and_predecessor_cik_resolution(self) -> None:
        captured_headers: list[dict[str, str]] = []

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return b"{}"

        def fake_urlopen(req, timeout=20):
            captured_headers.append(dict(req.header_items()))
            return _FakeResp()

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIR_SEC_USER_AGENT", None)
            with mock.patch.object(equity_annual_evidence, "urlopen", side_effect=fake_urlopen):
                equity_annual_evidence.Downloader()("https://data.sec.gov/test.json")
        ua = captured_headers[0]["User-agent"]
        self.assertIn("@", ua)
        self.assertNotIn("Mozilla/5.0", ua)

        # Synthetic XOM row with predecessor CIK 34088 carrying FY2025 10-K
        row = {
            "key": "us-stock:XOM",
            "cik_hint": 2115436,
            "listing": {"symbol": "XOM", "title": "Exxon Mobil Corporation Common Stock", "exchange": "N", "etf": "N", "test": "N"},
            "sec": {
                "cik": 2115436,
                "issuer": "EXXON MOBIL CORP",
                "tickers": ["XOM"],
                "exchanges": ["NYSE"],
                "filings": [],
                "predecessor": {
                    "cik": 34088,
                    "issuer": "EXXON MOBIL CORP",
                    "tickers": ["XOM"],
                    "exchanges": ["NYSE"],
                    "filings": [
                        {
                            "accessionNumber": "0000034088-26-000012",
                            "filingDate": "2026-02-19",
                            "reportDate": "2025-12-31",
                            "acceptanceDateTime": "2026-02-19T12:00:00Z",
                            "form": "10-K",
                            "primaryDocument": "xom-20251231.htm",
                            "items": [],
                            "isXBRL": 1,
                        }
                    ],
                    "concept": {
                        "cik": 34088,
                        "tag": equity_annual_evidence.TAG,
                        "taxonomy": "us-gaap",
                        "unit": "USD/shares",
                        "facts": [
                            {
                                "accn": "0000034088-26-000012",
                                "form": "10-K",
                                "filed": "2026-02-19",
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 7.84,
                                "fy": 2025,
                                "fp": "FY",
                                "frame": "CY2025",
                            }
                        ],
                    },
                },
            },
        }
        basis, _ = equity_annual_evidence.assess(row, "2026-11-30")
        self.assertIsNotNone(basis)
        self.assertEqual(basis["value"], 7.84)
        self.assertEqual(basis["cik"], 34088)
        self.assertEqual(basis["successor_cik"], 2115436)

    def test_github_helper_attaches_bearer_token_when_present(self) -> None:
        seen = []

        def fake_read(req, timeout=15):
            seen.append(dict(req.header_items()))
            return b"[]"

        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_test_token"}):
            with mock.patch.object(edition_public_claims.research_http, "read", side_effect=fake_read):
                edition_public_claims.github("/deployments")
        self.assertEqual(seen[0].get("Authorization"), "Bearer ghp_test_token")

    def test_funding_study_v2_deadband_and_uniform_trading_day_lag(self) -> None:
        # 2026-11-30 is Monday; funding sessions run Mon-Fri.
        dates = [
            "2026-11-18",
            "2026-11-19",
            "2026-11-20",
            "2026-11-23",
            "2026-11-24",
            "2026-11-25",
            "2026-11-26",
            "2026-11-27",
            "2026-11-30",
        ]
        # Construct IEEE-754 float noise: (4.10 - 3.80) - (4.20 - 3.90) != 0 in binary64!
        series = {d: 30.0 for d in dates}
        series["2026-11-26"] = 100 * (4.10 - 3.80)
        series["2026-11-19"] = 100 * (4.20 - 3.90)

        # v2 on Monday 2026-11-30 steps back 2 trading sessions to 2026-11-26 (NOT Friday 2026-11-27!)
        # and deadbands IEEE-754 ~1e-14 noise to sign == 0.
        v2 = equity_funding_study.cash_state(
            "2026-11-30", series, dates, method_version=equity_funding_study.METHOD
        )
        self.assertIsNotNone(v2)
        self.assertEqual(v2[1], "2026-11-26")
        self.assertEqual(v2[0], 0)
        self.assertEqual(v2[2], 0.0)

        # v1 replay stays untouched for persisted artifacts.
        v1 = equity_funding_study.cash_state(
            "2026-11-30", series, dates, method_version=equity_funding_study.LEGACY_METHOD
        )
        self.assertEqual(v1[1], "2026-11-27")

    def test_negative_erp_bar_width_is_zero_and_guide_drops_tax_evasion_phrase(self) -> None:
        state = {
            "edition_id": "2026-11-30_1800",
            "markets": {},
            "cross_market_linkages": {
                "erp_ruler": {
                    "hsi_erp_cny_fwd_pct": 6.5,
                    "csi300_erp_fwd_pct": 4.2,
                    "hsi_erp_usd_fwd_pct": 3.1,
                    "sp500_erp_fwd_pct": -0.88,
                },
                "household_composite_weights": {
                    "equity_total_pct": 30,
                    "convertible_bond_pct": 10,
                    "bonds_and_cash_pct": 60,
                    "gold_existing_hold_pct": 0,
                },
            },
        }
        html = build_site.build_cockpit_page({}, state, {}, {"a-share": 0, "hk-stock": 0, "us-stock": 0})
        self.assertIn('data-erp-sign="neg"', html)
        self.assertIn("-0.88%", html)
        self.assertIn('erp-fill-us" style="width:0.0%;"', html)

        guide = build_site.build_guide_page({}, state, {}, {})
        self.assertNotIn("合法避税", guide)
        self.assertIn("锁汇成本", guide)

        app_js = (REPO_ROOT / "scripts/web_assets/app.js").read_text(encoding="utf-8")
        self.assertNotIn("511010", app_js)
        self.assertIn("511260/511580", app_js)

    def test_realtime_monitor_foreign_fiscal_guard_robust_vol_and_pbc_omo(self) -> None:
        # Foreign fiscal headline must NOT trigger cn_fiscal
        matched = realtime_monitor.match_policy_domain(
            "巴西财政部宣布削减赤字率与增量财政刺激计划",
            "巴西政府公布新财年赤字率目标。",
        )
        self.assertTrue(matched is None or matched.domain_id != "cn_fiscal")

        # Single extreme outlier day must not inflate robust vol anywhere near raw 20d SD
        calm = [0.6, -0.5, 0.4, -0.7, 0.5, -0.4, 0.6, -0.6, 0.5, -0.5] * 5 + [0.4, -0.5, 0.5, -0.4, 0.6, -0.5, 0.4, -0.5, 0.5, 10.0]
        raw_sd20 = (sum((x - sum(calm[-20:]) / 20) ** 2 for x in calm[-20:]) / 19) ** 0.5
        robust = realtime_monitor._robust_vol(calm)
        self.assertLess(robust, raw_sd20 * 0.75)

        # pbc_omo is wired into FEED_SOURCES
        self.assertIn("pbc_omo", {spec[0] for spec in realtime_monitor.FEED_SOURCES})

    def test_prospective_vix_strict_cap_and_as_of_label_parity(self) -> None:
        obs = [{"date": f"2026-11-{d:02d}", "close": 40.0} for d in range(11, 21)]
        obs[4]["close"] = 60.0
        obs[-1]["close"] = 52.0  # -13.3% off peak 60, but still extreme panic >= 35!
        snap = {
            "vix_10d_session_closes": obs,
            "vix_10d_window_end": obs[-1]["date"],
            "vix_close": 52.0,
            "vix_10d_peak_close": 60.0,
            "vix_10d_peak_date": obs[4]["date"],
            "vix_live": None,
        }
        errs: list[str] = []
        # Legacy pre-cutover behavior remains True
        self.assertTrue(gold_lint._check_vix_snapshot(snap, None, errs, strict_vix_cap=False))
        # Prospective strict cap blocks VIX=52 from clearing Gate 3
        self.assertFalse(gold_lint._check_vix_snapshot(snap, None, errs, strict_vix_cap=True))

        # Prospective as_of_label parity check catches 16-min skew on >= 2026-12-01_0730
        gold = {
            "edition_id": "2026-12-01_0730",
            "as_of_short": "2026-12-01 07:35",
            "tier_code": "T1",
            "new_buy_allowed": False,
            "tier1_passed": 2,
            "tier1_total": 4,
            "spot_gold_ny_close_usd": 4200.0,
            "us10y_pct": 4.2,
            "dfii10_live_pct": 2.0,
            "dxy": 100.0,
            "vix_close": 22.0,
            "brent_usd": 70.0,
            "comex_copper_usd_lb": 4.5,
            "wti_usd": 66.0,
        }
        state = {
            "edition_id": "2026-12-01_0730",
            "as_of_cst": "2026-12-01T07:50:00+08:00",
            "as_of_label": "2026-12-01 07:34 CST",
            "markets": {
                "gold_mirror_readonly": {
                    "edition_id": "2026-12-01_0730",
                    "as_of_short": "2026-12-01 07:35",
                    "tier_code": "T1",
                    "new_buy_allowed": False,
                    "gates_passed": "2/4",
                    "spot_ny_close_usd": 4200.0,
                }
            },
            "cross_market_linkages": {
                "rates_fx_chain": {"us10y_pct": 4.2, "dfii10_pct": 2.0, "dxy": 100.0},
                "commodity_mirror": {"brent_usd": 70.0, "copper_usd_lb": 4.5, "wti_usd": 66.0},
                "crisis_correlation_brake": {"vix": 22.0},
            },
        }
        c1_errs = equity_lint._check_release_snapshot(gold, state, [])
        self.assertTrue(any("as_of_label" in e for e in c1_errs), c1_errs)


if __name__ == "__main__":
    unittest.main()

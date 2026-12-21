"""Regression tests for Wave 1 Track A (PR-1A):
- Early-morning (09:44 CST) valuation_checks carry-forward (A/HK/US + ah_a_supplement + daily_market_pair)
- Yahoo +2 UTC day period2 padding (equity_valuation_check & non_equity_funds)
- Anti-wipeout monotonicity guard & --allow-partial bypass
- CFETS single-digit morning hour ('2026-12-16 9:30') parsing in non_equity_rates & market_observation_tape
- HKMA 10Y benchmark (hk_govbond -> hk_efbn fallback) & ECB SDMX Accept header
- World Bank CMO http_transport routing & narrow www.ccb.com-only legacy TLS context
- A-share close_receipt PB & fallback PE_TTM extraction in build_fundamentals_ssot
- fetch_kline_data isolated-gap splicing, last-10 fail-closed guard, EQQU.L fallback & freshness_rate telemetry
"""

from __future__ import annotations

from base64 import b64encode
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from scripts import build_fundamentals_ssot as fundamentals
from scripts import equity_valuation_check as valuation
from scripts import fetch_kline_data as fk
from scripts import market_observation_tape as tape
from scripts import non_equity_commodities as commodities
from scripts import non_equity_funds as funds
from scripts import non_equity_rates as rates

CST = ZoneInfo("Asia/Shanghai")


def _make_a_tencent_line(
    code: str,
    close: float,
    stamp: str,
    *,
    pb: str = "0.78",
    pe_ttm: str = "8.22",
    pe_dyn: str = "8.14",
    pe_static: str = "8.49",
) -> str:
    prefix = "sh" if code.startswith("6") else "sz"
    fields = [""] * 60
    fields[0] = "1"
    fields[1] = "测试A股"
    fields[2] = code
    fields[3] = f"{close:.2f}"
    fields[30] = stamp
    fields[39] = pe_dyn
    fields[46] = pb
    fields[52] = pe_ttm
    fields[53] = pe_static
    return f'v_{prefix}{code}="' + "~".join(fields) + '";'


def _make_hk_tencent_line(code: str, close: float, stamp: str) -> str:
    num = code.removesuffix(".HK").zfill(5)
    fields = [""] * 60
    fields[2] = num
    fields[3] = f"{close:.2f}"
    fields[30] = stamp
    fields[57] = "18.5"
    fields[58] = "3.4"
    return f'v_hk{num}="' + "~".join(fields) + '";'


def _make_us_tencent_line(code: str, close: float, stamp: str) -> str:
    fields = [""] * 35
    fields[2] = f"{code}.OQ"
    fields[3] = f"{close:.2f}"
    fields[30] = stamp
    return f'v_us{code}="' + "~".join(fields) + '";'


def _make_yahoo_payload(symbol: str, currency: str, tz_name: str, day_closes: list[tuple[str, float]]) -> bytes:
    tz = ZoneInfo(tz_name)
    ticks = [int(datetime.fromisoformat(f"{d}T10:00:00").replace(tzinfo=tz).timestamp()) for d, _ in day_closes]
    closes = [c for _, c in day_closes]
    return json.dumps({
        "chart": {
            "result": [
                {
                    "meta": {
                        "symbol": symbol,
                        "currency": currency,
                        "exchangeTimezoneName": tz_name,
                    },
                    "timestamp": ticks,
                    "indicators": {
                        "quote": [
                            {
                                "open": closes,
                                "high": closes,
                                "low": closes,
                                "close": closes,
                                "volume": [1_000_000] * len(closes),
                            }
                        ]
                    },
                }
            ]
        }
    }).encode("utf-8")


class TestYahooPeriod2Padding(unittest.TestCase):
    def test_equity_valuation_check_yahoo_url_pads_plus_2_days_for_us_and_a_share(self) -> None:
        goal = "2026-12-15"
        start = date(2025, 9, 1)
        expected_p2_plus2 = int(datetime.combine(date(2026, 12, 17), time(), timezone.utc).timestamp())
        expected_p2_plus1 = int(datetime.combine(date(2026, 12, 16), time(), timezone.utc).timestamp())

        for sym in ("NVDA", "BRK-B", "601398.SS", "000333.SZ"):
            url = valuation.yahoo_url(sym, goal, start)
            qs = parse_qs(urlsplit(url).query)
            self.assertEqual(int(qs["period2"][0]), expected_p2_plus2, sym)

        # .HK keeps +1 UTC day (08:00 HKT next day, clearing HKEX close & preserving frozen hk_annual_evidence parity)
        hk_url = valuation.yahoo_url("0700.HK", goal, start)
        self.assertEqual(int(parse_qs(urlsplit(hk_url).query)["period2"][0]), expected_p2_plus1)

    def test_non_equity_funds_yahoo_url_pads_plus_2_days(self) -> None:
        url = funds.yahoo_url("GLD", "2026-12-15", "2026-05-01")
        qs = parse_qs(urlsplit(url).query)
        expected_p2 = int(datetime.combine(date(2026, 12, 17), time(), timezone.utc).timestamp())
        self.assertEqual(int(qs["period2"][0]), expected_p2)


class TestMorningValuationCheckCarryForwardAndMonotonicity(unittest.TestCase):
    def _build_workspace(self, root: Path, goal: str = "2026-12-15") -> None:
        state = root / "equity/state"
        (state / "klines").mkdir(parents=True)
        (root / valuation.DIR).mkdir(parents=True)

        (state / "valuation_bases.json").write_text(
            json.dumps({"issuer_reports": {}, "sec_common_shares": {}}), encoding="utf-8"
        )
        (state / "market_state.json").write_text(
            json.dumps({
                "edition_id": "2026-12-16_0730",
                "calendar_overrides": [],
                "cross_market_linkages": {
                    "ah_premium_radar": {
                        "benchmarks": [{"a": "601988", "h": "03988.HK"}],
                    }
                },
            }),
            encoding="utf-8",
        )
        (state / "deep_dossiers.json").write_text(
            json.dumps({
                "edition_id": "2026-12-16_0730",
                "dossiers": {
                    "a-share:601398": {"market": "a-share", "code": "601398", "name": "工商银行", "updated_at": goal},
                    "hk-stock:00700.HK": {"market": "hk-stock", "code": "00700.HK", "name": "腾讯控股", "updated_at": goal},
                    "us-stock:NVDA": {"market": "us-stock", "code": "NVDA", "name": "英伟达", "updated_at": goal},
                },
            }),
            encoding="utf-8",
        )
        klines_by_market = {
            "stocks_a": {
                "stk_601398": {
                    "dossier_key": "a-share:601398", "market": "a-share", "code": "601398",
                    "name": "工商银行", "currency": "CNY", "latest_date": "2026-12-14", "latest_close": 8.70,
                }
            },
            "stocks_hk": {
                "stk_00700.HK": {
                    "dossier_key": "hk-stock:00700.HK", "market": "hk-stock", "code": "00700.HK",
                    "name": "腾讯控股", "currency": "HKD", "latest_date": "2026-12-14", "latest_close": 410.0,
                }
            },
            "stocks_us": {
                "stk_NVDA": {
                    "dossier_key": "us-stock:NVDA", "market": "us-stock", "code": "NVDA",
                    "name": "英伟达", "currency": "USD", "latest_date": "2026-12-14", "latest_close": 140.0,
                }
            },
        }
        for shard, series in klines_by_market.items():
            (state / "klines" / f"{shard}.json").write_text(
                json.dumps({"series": series}), encoding="utf-8"
            )

    def _seed_prior_snapshot(self, root: Path, goal: str = "2026-12-15") -> str:
        prev_day = "2026-12-14"
        captured_at = "2026-12-16T06:30:00+08:00"
        a_line = _make_a_tencent_line("601398", 8.80, "20261215153000")
        ah_a_line = _make_a_tencent_line("601988", 5.20, "20261215153000")
        hk_line = _make_hk_tencent_line("00700.HK", 412.0, "2026/12/15 16:08:20")
        raw_batch = (a_line + "\n" + ah_a_line + "\n" + hk_line + "\n").encode("gb18030")
        batch_sha = sha256(raw_batch).hexdigest()
        batch_url = "https://qt.gtimg.cn/q=sh601398,hk00700,usNVDA,sh601988"

        us_y_url = valuation.yahoo_url("NVDA", goal, date.fromisoformat(goal) - timedelta(days=470))
        us_nasdaq_url = valuation.market_daily_evidence.nasdaq_url("NVDA", "prices", [prev_day, goal])
        hk_y_url = valuation.yahoo_url("0700.HK", goal, date.fromisoformat(goal) - timedelta(days=470))

        prior = {
            "version": 1,
            "captured_at": captured_at,
            "goals": {"a-share": goal, "hk-stock": goal, "us-stock": goal},
            "edition": "2026-12-16_0730",
            "calendar_overrides": [],
            "tencent_cash_responses_b64": {batch_sha: b64encode(raw_batch).decode("ascii")},
            "ah_a_supplement": [
                {
                    "market": "a-share",
                    "code": "601988",
                    "tencent_url": "https://qt.gtimg.cn/q=sh601988",
                    "tencent": {"close": 5.20, "exchange_time": "2026-12-15T15:30:00+08:00"},
                    "close_receipt": {
                        "quote_line": ah_a_line,
                        "received_at": captured_at,
                        "request_url": batch_url,
                        "response_sha256": batch_sha,
                        "byte_length": len(raw_batch),
                        "line_sha256": sha256(ah_a_line.encode("utf-8")).hexdigest(),
                    },
                }
            ],
            "securities": [
                {
                    "key": "a-share:601398", "market": "a-share", "code": "601398", "name": "工商银行",
                    "currency": "CNY", "archive_date": prev_day, "archive_close": 8.70,
                    "dossier_date": goal, "valuation_evidence_dates": [],
                    "tencent_url": "https://qt.gtimg.cn/q=sh601398",
                    "tencent": {"close": 8.80, "exchange_time": "2026-12-15T15:30:00+08:00"},
                    "close_receipt": {
                        "quote_line": a_line,
                        "received_at": captured_at,
                        "request_url": batch_url,
                        "response_sha256": batch_sha,
                        "byte_length": len(raw_batch),
                        "line_sha256": sha256(a_line.encode("utf-8")).hexdigest(),
                    },
                    "yahoo_url": valuation.yahoo_url("601398.SS", goal, date.fromisoformat(goal) - timedelta(days=470)),
                    "yahoo_closes": {prev_day: 8.70, goal: 8.80},
                    "split_dates": [],
                    "annual_eps": None,
                },
                {
                    "key": "hk-stock:00700.HK", "market": "hk-stock", "code": "00700.HK", "name": "腾讯控股",
                    "currency": "HKD", "archive_date": prev_day, "archive_close": 410.0,
                    "dossier_date": goal, "valuation_evidence_dates": [],
                    "tencent_url": "https://qt.gtimg.cn/q=hk00700",
                    "tencent": {"close": 412.0, "exchange_time": "2026-12-15T16:08:20+08:00"},
                    "close_receipt": {
                        "quote_line": hk_line,
                        "received_at": captured_at,
                        "request_url": batch_url,
                        "response_sha256": batch_sha,
                        "byte_length": len(raw_batch),
                        "line_sha256": sha256(hk_line.encode("utf-8")).hexdigest(),
                    },
                    "yahoo_url": hk_y_url,
                    "yahoo_closes": {prev_day: 410.0, goal: 412.0},
                    "split_dates": [],
                    "annual_eps": None,
                },
                {
                    "key": "us-stock:NVDA", "market": "us-stock", "code": "NVDA", "name": "英伟达",
                    "currency": "USD", "archive_date": prev_day, "archive_close": 140.0,
                    "dossier_date": goal, "valuation_evidence_dates": [],
                    "tencent_url": "https://qt.gtimg.cn/q=usNVDA",
                    "tencent": {"close": 142.5, "exchange_time": "2026-12-15T16:00:00-05:00"},
                    "yahoo_url": us_y_url,
                    "yahoo_closes": {prev_day: 140.0, goal: 142.5},
                    "split_dates": [],
                    "annual_eps": None,
                    "daily_market_pair": {
                        "target_dates": [prev_day, goal],
                        "quote_sources": [
                            {
                                "provider": "yahoo_finance",
                                "receipt": {"url": us_y_url, "received_at": captured_at, "source_sha256": "a" * 64, "byte_length": 400},
                                "observations": {
                                    prev_day: {"date": prev_day, "close": 140.0, "shares_traded": 1000, "currency": "USD"},
                                    goal: {"date": goal, "close": 142.5, "shares_traded": 1000, "currency": "USD"},
                                },
                            },
                            {
                                "provider": "nasdaq_public_history",
                                "receipt": {"url": us_nasdaq_url, "received_at": captured_at, "source_sha256": "b" * 64, "byte_length": 400},
                                "observations": {
                                    prev_day: {"date": prev_day, "close": 140.0, "currency": "USD", "security_code": "NVDA", "price_label": "Close/Last"},
                                    goal: {"date": goal, "close": 142.5, "currency": "USD", "security_code": "NVDA", "price_label": "Close/Last"},
                                },
                            },
                        ],
                        "matched_close_dates": [prev_day, goal],
                        "conflicting_close_dates": [],
                        "volume_scope": "provider_reported_separately",
                        "corporate_action_scope": "reported_yahoo_events_only",
                    },
                },
            ],
        }
        payload = valuation.encoded(prior)
        digest = sha256(payload).hexdigest()
        (root / valuation.DIR / f"{digest}.json").write_bytes(payload)
        (root / valuation.DIR / "latest.json").write_bytes(valuation.encoded({"sha256": digest}))
        return digest

    def test_morning_0944_cst_carries_forward_a_hk_us_receipts_and_pairs(self) -> None:
        goal = "2026-12-15"
        prev_day = "2026-12-14"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_workspace(root, goal)
            prev_sha = self._seed_prior_snapshot(root, goal)

            # At 09:44 CST on 2026-12-16, A/HK Tencent returns live intraday next-day 2026-12-16 quotes
            # (so parse_tencent returns None for goal=2026-12-15), and US Tencent transiently drops.
            morning_now = datetime.fromisoformat("2026-12-16T09:44:00+08:00")
            intraday_tencent = "\n".join([
                _make_a_tencent_line("601398", 8.85, "20261216094359"),
                _make_a_tencent_line("601988", 5.25, "20261216094359"),
                _make_hk_tencent_line("00700.HK", 415.0, "2026/12/16 09:43:59"),
            ]).encode("gb18030")

            def fake_download(url: str) -> bytes:
                if "qt.gtimg.cn" in url:
                    return intraday_tencent
                if "601398.SS" in url:
                    return _make_yahoo_payload("601398.SS", "CNY", "Asia/Shanghai", [(prev_day, 8.70), (goal, 8.80)])
                if "0700.HK" in url:
                    return _make_yahoo_payload("0700.HK", "HKD", "Asia/Hong_Kong", [(prev_day, 410.0), (goal, 412.0)])
                if "NVDA" in url:
                    return _make_yahoo_payload("NVDA", "USD", "America/New_York", [(prev_day, 140.0), (goal, 142.5)])
                raise AssertionError(f"Unexpected URL: {url}")

            class FixedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return morning_now if tz else morning_now.replace(tzinfo=None)

            with (
                patch.object(valuation, "datetime", FixedDatetime),
                patch.object(valuation, "download", side_effect=fake_download),
                patch.object(valuation, "_direct_cash_pairs", return_value={}),
            ):
                snap = valuation.capture(root, {"a-share": goal, "hk-stock": goal, "us-stock": goal})

            by_key = {row["key"]: row for row in snap["securities"]}
            for key in ("a-share:601398", "hk-stock:00700.HK", "us-stock:NVDA"):
                self.assertEqual(by_key[key]["tencent_carried_from_snapshot"], prev_sha[:12])
                self.assertIsNotNone(by_key[key]["tencent"])

            # A-share and HK close_receipts & tencent_cash_responses_b64 are preserved
            for key in ("a-share:601398", "hk-stock:00700.HK"):
                rcpt = by_key[key]["close_receipt"]
                self.assertIn(rcpt["response_sha256"], snap["tencent_cash_responses_b64"])

            # ah_a_supplement also carried forward
            ah_sup = snap["ah_a_supplement"][0]
            self.assertEqual(ah_sup["code"], "601988")
            self.assertEqual(ah_sup["tencent_carried_from_snapshot"], prev_sha[:12])
            self.assertIn("close_receipt", ah_sup)

            # US daily_market_pair carried forward when live direct_cash_pairs returned empty
            us_pair = by_key["us-stock:NVDA"]["daily_market_pair"]
            self.assertEqual(us_pair["matched_close_dates"], [prev_day, goal])
            self.assertEqual(by_key["us-stock:NVDA"]["daily_market_pair_carried_from_snapshot"], prev_sha[:12])

            # All 3 markets remain 双源相符
            evaluated = valuation.evaluate(snap)
            self.assertEqual([r["price_status"] for r in evaluated], ["双源相符", "双源相符", "双源相符"])

    def test_monotonicity_anti_wipeout_guard_blocks_regression_unless_allow_partial(self) -> None:
        goal = "2026-12-15"
        prev_day = "2026-12-14"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_workspace(root, goal)
            prev_sha = self._seed_prior_snapshot(root, goal)
            morning_now = datetime.fromisoformat("2026-12-16T09:44:00+08:00")

            # Simulate Yahoo failing for HK so HK drops from 双源相符 to 单源待核 on the same goal
            def fake_download(url: str) -> bytes:
                if "qt.gtimg.cn" in url:
                    return b""
                if "601398.SS" in url:
                    return _make_yahoo_payload("601398.SS", "CNY", "Asia/Shanghai", [(prev_day, 8.70), (goal, 8.80)])
                if "0700.HK" in url:
                    raise OSError("simulated yahoo outage")
                if "NVDA" in url:
                    return _make_yahoo_payload("NVDA", "USD", "America/New_York", [(prev_day, 140.0), (goal, 142.5)])
                raise AssertionError(f"Unexpected URL: {url}")

            class FixedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return morning_now if tz else morning_now.replace(tzinfo=None)

            with (
                patch.object(valuation, "datetime", FixedDatetime),
                patch.object(valuation, "download", side_effect=fake_download),
                patch.object(valuation, "_direct_cash_pairs", return_value={}),
            ):
                with self.assertRaisesRegex(ValueError, "反回退保护"):
                    valuation.capture(root, {"a-share": goal, "hk-stock": goal, "us-stock": goal})
                # latest.json pointer remained untouched
                self.assertEqual(valuation.load(root / valuation.DIR / "latest.json")["sha256"], prev_sha)

                # --allow-partial bypasses the monotonicity guard cleanly
                snap = valuation.capture(
                    root, {"a-share": goal, "hk-stock": goal, "us-stock": goal}, allow_partial=True
                )
                self.assertNotEqual(valuation.load(root / valuation.DIR / "latest.json")["sha256"], prev_sha)
                hk_row = next(r for r in valuation.evaluate(snap) if r["key"] == "hk-stock:00700.HK")
                self.assertEqual(hk_row["price_status"], "单源待核")


class TestCFETSMorningHourAndHKMAAndECB(unittest.TestCase):
    def test_cfets_single_digit_morning_hour_in_rates_and_tape(self) -> None:
        # Both helpers normalize '2026-12-16 9:30' -> 2026-12-16T09:30:00+08:00
        self.assertEqual(rates._parse_cfets_dt("2026-12-16 9:30").isoformat(), "2026-12-16T09:30:00+08:00")
        self.assertEqual(rates._parse_cfets_dt("2026-12-16 9:05:12").isoformat(), "2026-12-16T09:05:12+08:00")
        self.assertEqual(tape._parse_cfets_dt("2026-12-16 9:30").isoformat(), "2026-12-16T09:30:00+08:00")

        dr_payload = {
            "head": {"rep_code": "200", "ts": int(datetime(2026, 12, 16, 9, 30, tzinfo=CST).timestamp() * 1000)},
            "data": {"showDateCN": "2026-12-16 9:30"},
            "records": [{"productCode": "DR001", "date": "26-12-16", "weightedRate": "1.3100", "latestRate": "1.3200"}],
        }
        raw = json.dumps(dr_payload).encode("utf-8")
        manifest = {"sources": {"dr": {"url": "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/currency/prr-md.json",
                                       "received_at": "2026-12-16T09:31:00+08:00", "sha256": "a" * 64}}}
        book, details, _ = rates.read_sources(manifest, {"dr": raw})
        self.assertAlmostEqual(book["DR001"]["2026-12-16"], 1.31)
        self.assertEqual(details["DR001"]["quote_time"], "2026-12-16T09:30:00+08:00")

        # Market observation tape decoder also handles '2026-12-16 9:30'
        obs, val, chg = tape._cfets_repo(raw, "DR001", urlsplit(manifest["sources"]["dr"]["url"]))
        self.assertEqual(obs.isoformat(), "2026-12-16T09:30:00+08:00")
        self.assertAlmostEqual(val, 1.31)
        self.assertIsNone(chg)

    def test_hkma_10y_benchmark_and_efbn_fallback_are_order_independent(self) -> None:
        received = "2026-12-16T12:00:00+00:00"
        govbond = json.dumps({
            "header": {"success": True},
            "result": {
                "records": [
                    {"end_of_date": "2026-12-15", "closing_ref_rate_10y": "3.42", "ind_pricing_10y": "3.40"},
                    {"end_of_date": "2026-12-14", "closing_ref_rate_10y": None, "ind_pricing_10y": "3.38"},
                ]
            },
        }).encode("utf-8")
        efbn = json.dumps({
            "header": {"success": True},
            "result": {
                "records": [
                    {"end_of_date": "2026-12-15", "efn_10y": "3.50"},
                    {"end_of_date": "2026-12-11", "efn_10y": "3.35"},
                ]
            },
        }).encode("utf-8")
        # Deliberately place hk_efbn BEFORE hk_govbond (as sort_keys=True does!)
        manifest = {
            "sources": {
                "hk_efbn": {"url": rates.HK_EFBN_API, "received_at": received, "sha256": "1" * 64},
                "hk_govbond": {"url": rates.HK_GOVBOND_API, "received_at": received, "sha256": "2" * 64},
            }
        }
        book, _, _ = rates.read_sources(manifest, {"hk_efbn": efbn, "hk_govbond": govbond})
        self.assertEqual(book["hk_10Y"], {
            "2026-12-15": 3.42,  # closing_ref_rate_10y wins over efbn
            "2026-12-14": 3.38,  # ind_pricing_10y fallback inside govbond
            "2026-12-11": 3.35,  # efbn fallback for missing govbond date
        })
        self.assertIn("hk_10Y", rates.definitions())

    def test_ecb_sdmx_accept_header_and_official_requests(self) -> None:
        reqs = rates.official_requests(date(2026, 12, 16))
        self.assertIn("hk_govbond", reqs)
        self.assertIn("hk_efbn", reqs)
        captured_headers = {}

        def fake_transport(url, *, headers=None, **kwargs):
            captured_headers.update(headers or {})
            return b"ok"

        with patch.object(rates, "transport_fetch_bytes", side_effect=fake_transport):
            key, meta, body = rates.download(("ecb", reqs["ecb"]))
        self.assertEqual(key, "ecb")
        self.assertEqual(body, b"ok")
        self.assertEqual(captured_headers.get("Accept"), "application/vnd.sdmx.data+csv;version=1.0.0")


class TestCommoditiesTransportAndCCBLegacyTLS(unittest.TestCase):
    def test_ccb_legacy_ssl_context_strictly_allowlists_www_ccb_com(self) -> None:
        ctx = commodities._ccb_legacy_ssl_context("https://www.ccb.com/cn/home/news/gjsycj01.xml")
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        legacy_flag = getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0)
        if legacy_flag:
            self.assertTrue(bool(ctx.options & legacy_flag))

        for bad_url in (
            "http://www.ccb.com/cn/home/news/gjsycj01.xml",
            "https://ccb.com/cn/home/news/gjsycj01.xml",
            "https://evil.ccb.com/cn/home/news/gjsycj01.xml",
            "https://www.ccb.com.evil.example/x.xml",
            "https://thedocs.worldbank.org/x.xlsx",
        ):
            with self.assertRaises(ValueError, msg=bad_url):
                commodities._ccb_legacy_ssl_context(bad_url)

    def test_worldbank_source_routes_through_fetch_with_receipt(self) -> None:
        calls = []

        def fake_fwr(url, **kwargs):
            calls.append(url)
            if url == commodities.WEB["worldbank"]:
                body = b'<a href="https://thedocs.worldbank.org/en/doc/abc/CMO-Historical-Data-Monthly.xlsx">dl</a>'
            else:
                body = b"fake-xlsx"
            return body, valuation.FetchReceipt(url, "2026-12-16T01:00:00+00:00", sha256(body).hexdigest(), len(body))

        with (
            patch.object(commodities, "fetch_with_receipt", side_effect=fake_fwr),
            patch.object(commodities, "worldbank", return_value={"Gold": [["2026-11-30", 3800.0]]}),
        ):
            res = commodities.worldbank_source()
        self.assertEqual(calls, [commodities.WEB["worldbank"], "https://thedocs.worldbank.org/en/doc/abc/CMO-Historical-Data-Monthly.xlsx"])
        self.assertEqual(res["series"], {"Gold": [["2026-11-30", 3800.0]]})


class TestAshareCloseReceiptPBExtraction(unittest.TestCase):
    def test_parse_ashare_tencent_receipt_extracts_pb_and_pe_ttm(self) -> None:
        line = _make_a_tencent_line("601398", 8.78, "20261214161452", pb="0.78", pe_ttm="8.22", pe_dyn="8.14", pe_static="8.49")
        receipt = {
            "quote_line": line,
            "received_at": "2026-12-14T17:29:31+08:00",
            "request_url": "https://qt.gtimg.cn/q=sh601398",
            "line_sha256": sha256(line.encode("utf-8")).hexdigest(),
        }
        parsed = fundamentals._parse_ashare_tencent_receipt(receipt)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["close"], 8.78)
        self.assertEqual(parsed["pb"], 0.78)
        self.assertEqual(parsed["pe_ttm"], 8.22)
        self.assertEqual(parsed["exchange_date"], "2026-12-14")

        # Loss-making A-share keeps pb while setting pe_ttm=None and retaining pe_ttm_raw < 0
        loss_line = _make_a_tencent_line("002714", 44.37, "20261214161452", pb="3.35", pe_ttm="-20.62")
        loss_parsed = fundamentals._parse_ashare_tencent_receipt({**receipt, "quote_line": loss_line})
        self.assertIsNotNone(loss_parsed)
        assert loss_parsed is not None
        self.assertEqual(loss_parsed["pb"], 3.35)
        self.assertIsNone(loss_parsed["pe_ttm"])
        self.assertEqual(loss_parsed["pe_ttm_raw"], -20.62)


class TestKlineIsolatedGapSpliceAndEQQUFallback(unittest.TestCase):
    def _weekdays(self, start_day: date, count: int) -> list[str]:
        out = []
        cur = start_day
        while len(out) < count:
            if cur.weekday() < 5:
                out.append(cur.isoformat())
            cur += timedelta(days=1)
        return out

    def test_isolated_historical_gap_splices_cleanly_while_last_10_fails_closed(self) -> None:
        spec = fk.InstrumentSpec(
            "etf_EQQQ", "EQQQ", "Invesco Nasdaq-100 UCITS（伦交所美元代码 EQQU）",
            "爱尔兰UCITS", "us-stock", "USD", "美元", "etfs_offshore", "ucits_ft", "EQQQ",
            force_no_volume=True,
        )
        days = self._weekdays(date(2026, 7, 1), 25)
        cached_bars = [[d, 600.0 + i, 602.0 + i, 598.0 + i, 600.0 + i, 0] for i, d in enumerate(days[:24])]
        cached = {"provider": "ft_chartapi", "bars": cached_bars}

        # 1. Drop 1 isolated historical bar (index 5, well before last 10 sessions) + add new day 25 -> splices!
        live_with_old_gap = [
            *cached_bars[:5],
            *cached_bars[6:],
            [days[24], 624.0, 626.0, 622.0, 624.0, 0],
        ]
        rec, fail = fk.merge_with_stale_cache(
            spec, live_with_old_gap, "ft_chartapi", None, cached, bars_limit=150,
            cash_day_allowed=lambda m, d: True,
        )
        self.assertIsNone(fail)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertFalse(rec["stale"])
        self.assertEqual(rec["latest_date"], days[24])
        self.assertEqual(rec["repaired_gaps"], [days[5]])
        self.assertEqual(rec["bars_count"], 25)
        self.assertEqual(fk.catalog_entry_from_series(rec, "etfs_offshore")["repaired_gaps"], [days[5]])

        # 2. Drop a bar inside the last 10 sessions (index 18) -> STRICT FAIL-CLOSED (stale=True)
        live_recent_gap = [
            *cached_bars[:18],
            *cached_bars[19:],
            [days[24], 624.0, 626.0, 622.0, 624.0, 0],
        ]
        rec2, fail2 = fk.merge_with_stale_cache(
            spec, live_recent_gap, "ft_chartapi", None, cached, bars_limit=150,
            cash_day_allowed=lambda m, d: True,
        )
        self.assertIsNotNone(fail2)
        self.assertTrue(rec2["stale"])
        self.assertIn(days[18], fail2["reason"])

        # 3. Drop 4 historical bars (>3 max) -> STRICT FAIL-CLOSED
        live_4_gaps = [
            *cached_bars[:2],
            *cached_bars[6:],
            [days[24], 624.0, 626.0, 622.0, 624.0, 0],
        ]
        rec3, fail3 = fk.merge_with_stale_cache(
            spec, live_4_gaps, "ft_chartapi", None, cached, bars_limit=150,
            cash_day_allowed=lambda m, d: True,
        )
        self.assertIsNotNone(fail3)
        self.assertTrue(rec3["stale"])

        # 4. Continuity jump >= 15% on the missing cached bar -> STRICT FAIL-CLOSED
        bad_cached_bars = [
            [d, 900.0, 902.0, 898.0, 900.0, 0] if i == 5 else row
            for i, (d, row) in enumerate(zip(days[:24], cached_bars))
        ]
        rec4, fail4 = fk.merge_with_stale_cache(
            spec, live_with_old_gap, "ft_chartapi", None, {"provider": "ft_chartapi", "bars": bad_cached_bars},
            bars_limit=150, cash_day_allowed=lambda m, d: True,
        )
        self.assertIsNotNone(fail4)
        self.assertTrue(rec4["stale"])

    def test_eqqu_l_yahoo_lse_usd_fallback_and_freshness_rate_telemetry(self) -> None:
        spec = fk.InstrumentSpec(
            "etf_EQQQ", "EQQQ", "Invesco Nasdaq-100 UCITS（伦交所美元代码 EQQU）",
            "爱尔兰UCITS", "us-stock", "USD", "美元", "etfs_offshore", "ucits_ft", "EQQQ",
            force_no_volume=True,
        )
        yahoo_ok = _make_yahoo_payload(
            "EQQU.L", "USD", "Europe/London",
            [("2026-12-14", 650.0), ("2026-12-15", 655.5)],
        ).decode("utf-8")
        http = Mock()
        http.request_text.return_value = yahoo_ok
        fetcher = fk.KlineFetcher(http, Mock(), cash_day_allowed=lambda m, d: True)
        fetcher._ft_cache = {}  # FT ChartAPI empty -> triggers EQQU.L fallback
        bars, prov, err = fetcher.fetch_instrument(spec)
        self.assertIsNone(err)
        self.assertEqual(prov, "yahoo_lse_usd")
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[-1][4], 655.5)

        rec, fail = fk.merge_with_stale_cache(
            spec, bars, prov, err, None, bars_limit=150, cash_day_allowed=lambda m, d: True
        )
        self.assertIsNone(fail)
        self.assertEqual(rec["provider"], "yahoo_lse_usd")

        # Reject non-USD currency (e.g. GBX) from Yahoo LSE parser
        yahoo_gbx = _make_yahoo_payload("EQQU.L", "GBX", "Europe/London", [("2026-12-15", 65550.0)]).decode("utf-8")
        self.assertEqual(
            fk.parse_yahoo_chart_bars(yahoo_gbx, expected_symbol="EQQU.L", expected_currency="USD", expected_timezone="Europe/London"),
            [],
        )

        # Verify freshness_rate & coverage_rate telemetry in run_fetch() manifest + summary
        core_spec = fk.build_core_specs()[0]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with (
                patch.object(fk, "load_instrument_specs", return_value=[core_spec]),
                patch.object(fk.KlineFetcher, "fetch_instrument", return_value=([["2026-12-15", 10, 12, 9, 11, 100]], "fixture", None)),
            ):
                summary = fk.run_fetch(
                    scope="core", edition_id="2026-12-16_0730", out_dir=out_dir,
                    http_client=fk.RateLimitedHttpClient(retries=0),
                )
            self.assertEqual(summary["coverage_rate"], 1.0)
            self.assertEqual(summary["freshness_rate"], 1.0)
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["coverage_rate"], 1.0)
            self.assertEqual(manifest["freshness_rate"], 1.0)


class TestRound2ConvergenceTrackA(unittest.TestCase):
    def test_cn_qt_registered_in_pe_basis_ssot(self) -> None:
        from scripts.gir_core.stock_assessment import PE_BASIS

        self.assertEqual(PE_BASIS.get("cn_qt"), "rolling")
        self.assertEqual(PE_BASIS.get("hk_qt"), "rolling")

    def test_commodities_download_and_ccb_bounded_retry_and_weekly_fallback(self) -> None:
        import io
        from urllib.error import URLError

        class _StubResp(io.BytesIO):
            def __init__(self, body: bytes, url: str) -> None:
                super().__init__(body)
                self._url = url

            def geturl(self) -> str:
                return self._url

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # 1. download() routes through fetch_with_receipt preserving urlopen mock
        url = "https://example.org/commodity.json"
        with patch.object(commodities, "urlopen", return_value=_StubResp(b'{"ok":1}', url)) as m_open:
            body, rec = commodities.download(url)
        self.assertEqual(body, b'{"ok":1}')
        self.assertEqual(rec["source_sha256"], sha256(b'{"ok":1}').hexdigest())
        m_open.assert_called_once()

        # 2. _download_ccb() retries transient error and enforces MAX_RESPONSE_BYTES bound
        ccb_url = "https://www.ccb.com/cn/home/news/gjsycj01.xml"
        with patch.object(
            commodities,
            "urlopen",
            side_effect=[URLError("transient"), _StubResp(b"<xml/>", ccb_url)],
        ) as m_ccb, patch.object(commodities._time, "sleep"):
            c_body, _ = commodities._download_ccb(ccb_url, retries=1, backoff_base=0.01)
        self.assertEqual(c_body, b"<xml/>")
        self.assertEqual(m_ccb.call_count, 2)

        with patch.object(
            commodities,
            "urlopen",
            return_value=_StubResp(b"x" * (commodities.MAX_RESPONSE_BYTES + 1), ccb_url),
        ):
            with self.assertRaisesRegex(ValueError, "exceeded"):
                commodities._download_ccb(ccb_url, retries=0)

        # 3. weekly_inventory_fallback() routes through fetch_with_receipt and rejects off-source redirect
        gas_url = commodities.eia_weekly_inventory.GAS_URL
        with patch.object(
            commodities,
            "urlopen",
            return_value=_StubResp(b"bad", "https://evil.example/redirect"),
        ):
            self.assertIsNone(commodities.weekly_inventory_fallback("gas_inventory", "gas"))

    def test_valuation_check_carried_guards_and_ah_monotonicity_message(self) -> None:
        goal = "2026-12-15"
        now = datetime(2026, 12, 16, 9, 44, tzinfo=CST)
        a_line = _make_a_tencent_line("601398", 8.80, "20261215153000")
        raw_batch = (a_line + "\n").encode("gb18030")
        batch_sha = sha256(raw_batch).hexdigest()
        prev_row = {
            "tencent": {"close": 8.80, "exchange_time": "2026-12-15T15:30:00+08:00"},
            "close_receipt": {
                "quote_line": a_line,
                "received_at": "2026-12-16T06:30:00+08:00",
                "request_url": "https://qt.gtimg.cn/q=sh601398",
                "response_sha256": batch_sha,
                "byte_length": len(raw_batch),
                "line_sha256": sha256(a_line.encode("utf-8")).hexdigest(),
            },
        }
        # 1. Naive prev_captured_at is safely rejected (no TypeError)
        naive_dt = datetime(2026, 12, 16, 6, 30)
        self.assertEqual(
            valuation._verified_carried_tencent(
                prev_row, "a-share", "601398", goal, now, [], naive_dt,
                prev_tencent_b64={batch_sha: b64encode(raw_batch).decode("ascii")},
            ),
            (None, None),
        )
        # 2. A-share carry-forward requires resp_sha present in prev_tencent_b64
        aware_dt = datetime(2026, 12, 16, 6, 30, tzinfo=CST)
        self.assertEqual(
            valuation._verified_carried_tencent(
                prev_row, "a-share", "601398", goal, now, [], aware_dt, prev_tencent_b64={},
            ),
            (None, None),
        )
        carried_t, carried_r = valuation._verified_carried_tencent(
            prev_row, "a-share", "601398", goal, now, [], aware_dt,
            prev_tencent_b64={batch_sha: b64encode(raw_batch).decode("ascii")},
        )
        self.assertIsNotNone(carried_t)
        self.assertIsNotNone(carried_r)

    def test_fetch_kline_ucits_prior_days_includes_yahoo_lse_usd(self) -> None:
        spec = fk.InstrumentSpec(
            "etf_EQQQ", "EQQQ", "Invesco Nasdaq-100 UCITS",
            "爱尔兰UCITS", "us-stock", "USD", "美元", "etfs_offshore", "ucits_ft", "EQQQ",
            force_no_volume=True,
        )
        captured_prior: dict[str, set[str]] = {}

        def spy_prefetch(self, bases, prior_days):
            captured_prior.update(prior_days)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            # Pre-seed etfs_offshore.json with yahoo_lse_usd provider bars
            (out_dir / "etfs_offshore.json").write_text(
                json.dumps({
                    "series": {
                        "etf_EQQQ": {
                            "code": "EQQQ",
                            "provider": "yahoo_lse_usd",
                            "bars": [["2026-12-12", 640, 645, 638, 642, 0], ["2026-12-15", 650, 656, 649, 655, 0]],
                        }
                    }
                }),
                encoding="utf-8",
            )
            with (
                patch.object(fk, "load_instrument_specs", return_value=[spec]),
                patch.object(fk.KlineFetcher, "prefetch_ft_ucits", spy_prefetch),
                patch.object(fk.KlineFetcher, "fetch_instrument", return_value=([["2026-12-15", 650, 656, 649, 655, 0]], "yahoo_lse_usd", None)),
            ):
                fk.run_fetch(
                    scope="etfs", edition_id="2026-12-16_0730", out_dir=out_dir,
                    http_client=fk.RateLimitedHttpClient(retries=0),
                )
        self.assertEqual(captured_prior.get("EQQQ"), {"2026-12-12", "2026-12-15"})


if __name__ == "__main__":
    unittest.main()

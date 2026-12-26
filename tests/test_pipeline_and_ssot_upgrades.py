"""Comprehensive tests for W1-E pipeline fixes, AccessionCAS activation, SSOT upgrades,
long-history splicing, realtime/news upgrades, forward bench, and batch evaluation engine.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from scripts import (
    batch_eval_engine as bee,
    build_fundamentals_ssot as ssot_builder,
    edition_research as er,
    equity_annual_evidence as annual,
    news_candidates as news,
    offload_to_archive_branch as offload,
    portfolio_forward_bench as pfb,
    realtime_monitor as rm,
    run_realtime_evaluation as rre,
)
from scripts.gir_core import json_io
from scripts.gir_core.http_transport import AccessionCAS
from scripts.models_v2 import ashare_valuation


def _make_sec_payloads(cik: int, ticker: str, eps_val: float = 3.25) -> tuple[bytes, bytes]:
    sub = {
        "cik": str(cik),
        "name": f"{ticker} Corp",
        "tickers": [ticker],
        "exchanges": ["Nasdaq"],
        "filings": {
            "recent": {
                "accessionNumber": [f"{cik:010d}-26-000011"],
                "filingDate": ["2026-02-10"],
                "reportDate": ["2025-12-31"],
                "acceptanceDateTime": ["2026-02-10T20:05:00Z"],
                "form": ["10-K"],
                "primaryDocument": [f"{ticker.lower()}-20251231.htm"],
                "items": [""],
                "isXBRL": [1],
            }
        },
    }
    concept = {
        "cik": cik,
        "tag": annual.TAG,
        "taxonomy": "us-gaap",
        "units": {
            "USD/shares": [
                {
                    "form": "10-K",
                    "start": "2025-01-01",
                    "end": "2025-12-31",
                    "filed": "2026-02-10",
                    "accn": f"{cik:010d}-26-000011",
                    "val": eps_val,
                    "fp": "FY",
                }
            ]
        },
    }
    return json.dumps(sub).encode("utf-8"), json.dumps(concept).encode("utf-8")


class TestUsAnnualAccessionCASActivation(unittest.TestCase):
    def test_default_concurrency_and_sec_rate_limit(self) -> None:
        self.assertEqual(annual.DEFAULT_SEC_MAX_WORKERS, 2)
        dl = annual.Downloader()
        self.assertGreaterEqual(dl.rate_limiter.interval_for("https://data.sec.gov/submissions/CIK0000320193.json"), 0.35)

    def test_capture_auto_populates_reuses_and_falls_back_to_cas_on_403(self) -> None:
        sub_raw, concept_raw = _make_sec_payloads(320193, "ABC", 4.5)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sec_calls: list[str] = []

            def fake_fetch_ok(url: str) -> bytes:
                if url == annual.TICKERS:
                    return json.dumps({"0": {"ticker": "ABC", "cik_str": 320193}}).encode()
                if "nasdaqlisted" in url:
                    return (
                        b"Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
                        b"ABC|Example Common Stock|Q|N|N|100|N|N\n"
                        b"File Creation Time: 1204202618:00|||||||\n"
                    )
                if "otherlisted" in url:
                    return (
                        b"ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
                        b"File Creation Time: 1204202618:00|||||||\n"
                    )
                sec_calls.append(url)
                return sub_raw if "submissions" in url else concept_raw

            # 1. First capture writes to default equity/state/accession_cas/
            with patch.object(annual, "company_view", return_value={"us-stock:ABC": {}}):
                snap1 = annual.capture(root, "2026-02-15", fetch=fake_fetch_ok)
            self.assertEqual(len(sec_calls), 2)
            self.assertTrue((root / annual.ACCESSION_CAS_DIR / "sec" / "0000320193").is_dir())
            self.assertEqual(annual.verified(snap1)["us-stock:ABC"]["value"], 4.5)

            # 2. Second capture WITHOUT explicit cas_accessions hits persistent CAS with ZERO SEC HTTP calls
            sec_calls.clear()
            with patch.object(annual, "company_view", return_value={"us-stock:ABC": {}}):
                snap2 = annual.capture(root, "2026-02-15", fetch=fake_fetch_ok)
            self.assertEqual(sec_calls, [])
            self.assertEqual(annual.verified(snap2)["us-stock:ABC"]["value"], 4.5)

            # 3. Third capture with expired reuse window + SEC 403 falls back cleanly to archived CAS
            def fake_fetch_403(url: str) -> bytes:
                if "data.sec.gov" in url:
                    raise HTTPError(url, 403, "Forbidden", None, None)
                return fake_fetch_ok(url)

            with patch.object(annual, "company_view", return_value={"us-stock:ABC": {}}):
                snap3 = annual.capture(root, "2026-02-15", fetch=fake_fetch_403, cas_reuse_days=-1)
            self.assertEqual(annual.verified(snap3)["us-stock:ABC"]["value"], 4.5)

            # 4. Custom AccessionCAS override is respected
            custom_cas = AccessionCAS(root / "custom_cas_override")
            sec_calls.clear()
            with patch.object(annual, "company_view", return_value={"us-stock:ABC": {}}):
                annual.capture(root, "2026-02-15", fetch=fake_fetch_ok, cas=custom_cas)
            self.assertEqual(len(sec_calls), 2)
            self.assertTrue((root / "custom_cas_override" / "sec" / "0000320193").is_dir())


class TestFundamentalsSSOTUpgrades(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stock_data = ssot_builder.build_stock_fundamentals(REPO_ROOT)
        cls.etf_data = ssot_builder.build_etf_fundamentals(REPO_ROOT)

    def test_bidirectional_ah_pe_physics_locks_fix_inversion(self) -> None:
        sd = self.stock_data
        by_id = {s["canonical_id"]: s for s in sd["stocks"]}

        # Zijin Mining: A-share PE (9.27) >= H-share PE (7.89), no inversion!
        zj_a = by_id["a-share:601899"]
        zj_h = by_id["hk-stock:02899.HK"]
        self.assertEqual(zj_a["field_sources"]["pe_ttm"], "ah_pe")
        self.assertEqual(zj_h["field_sources"]["pe_ttm"], "ah_pe")
        self.assertEqual(zj_a["extra_verified_metrics"].get("ah_pe_lock"), "bi")
        self.assertEqual(zj_h["extra_verified_metrics"].get("ah_pe_lock"), "bi")
        self.assertGreater(zj_a["pe_ttm"], zj_h["pe_ttm"])

        # SMIC: consistent bidirectional A/H PE physics lock matching authoritative market_state
        ms = json_io.read_json(REPO_ROOT / "equity/state/market_state.json")
        smic_bench = next(
            b for b in (ms.get("cross_market_linkages") or {}).get("ah_premium_radar", {}).get("benchmarks", [])
            if str(b.get("a") or "").strip() == "688981"
        )
        smic_a = by_id["a-share:688981"]
        smic_h = by_id["hk-stock:00981.HK"]
        self.assertEqual(smic_a["field_sources"]["pe_ttm"], "ah_pe")
        self.assertEqual(smic_h["field_sources"]["pe_ttm"], "ah_pe")
        self.assertGreater(smic_a["pe_ttm"], smic_h["pe_ttm"])
        if smic_bench.get("a_pe_ttm") is not None:
            self.assertAlmostEqual(smic_a["pe_ttm"], float(smic_bench["a_pe_ttm"]), places=2)
        if smic_bench.get("h_pe_ttm") is not None:
            self.assertAlmostEqual(smic_h["pe_ttm"], float(smic_bench["h_pe_ttm"]), places=2)

    def test_hk_tencent_receipt_t1_rollover_alignment_and_stale_rejection(self) -> None:
        raw_qt = {
            "close": 100.0,
            "pe_ttm": 10.0,
            "pe_ttm_raw": 10.0,
            "pb": 2.0,
            "dividend_yield_pct": 4.0,
            "exchange_time": "2026/12/18 16:08:10",  # Friday
        }
        # Exact match
        aligned, status = ssot_builder._align_hk_tencent_receipt("2026-12-18", 100.0, raw_qt)
        self.assertEqual(status, "exact")
        self.assertEqual(aligned["pb"], 2.0)

        # Cross-weekend 1-trading-day rollover (Fri -> Mon) with +5% price move: scales PB & DY accurately
        aligned_t1, status_t1 = ssot_builder._align_hk_tencent_receipt("2026-12-21", 105.0, raw_qt)
        self.assertEqual(status_t1, "t1_rollover_adjusted")
        self.assertAlmostEqual(aligned_t1["pb"], 2.1, places=3)
        self.assertAlmostEqual(aligned_t1["dividend_yield_pct"], round(4.0 / 1.05, 3), places=3)
        self.assertAlmostEqual(aligned_t1["pe_ttm"], 10.5, places=3)

        # More than 1 trading day apart -> rejected cleanly
        stale, status_stale = ssot_builder._align_hk_tencent_receipt("2026-12-24", 105.0, raw_qt)
        self.assertIsNone(stale)
        self.assertEqual(status_stale, "stale_mismatch")

    def test_optional_priors_freshness_non_equity_etf_and_zero_drift_check(self) -> None:
        sd = self.stock_data
        ed = self.etf_data

        # Every stock has compact freshness metadata
        for st in sd["stocks"]:
            self.assertIn("freshness", st)
            self.assertIn(st["freshness"]["t"], ("fresh", "aging", "stale", "expired", "unknown"))

        # All 47 non-equity ETFs carry underlying_valuation
        non_eq = [e for e in ed["etfs"] if e["asset_class"] != "equity"]
        self.assertEqual(len(non_eq), 47)
        for e in non_eq:
            self.assertIn("underlying_valuation", e)
            self.assertIn("risk", e["underlying_valuation"])

        # Optional Damodaran priors file loader
        with tempfile.TemporaryDirectory() as tmp:
            st_dir = Path(tmp)
            (st_dir / "damodaran_priors.json").write_text(
                json.dumps({"sectors": {"银行": {"wacc_pct": 8.2, "erp_pct": 4.9}}}),
                encoding="utf-8",
            )
            priors = ssot_builder._load_damodaran_priors(st_dir)
            self.assertEqual(priors["银行"]["wacc_pct"], 8.2)
            self.assertEqual(priors["银行"]["erp_pct"], 4.9)

        # Optional intrinsic & forensic hooks invoke cleanly when present
        class FakeIntrinsic:
            @staticmethod
            def compute_intrinsic_diagnostics(rec, **kwargs):
                return {"reverse_dcf_g_pct": 6.5, "note_zh": "should_strip"}

        class FakeForensic:
            @staticmethod
            def run_forensic_screen(rec):
                return {"f_score": 7, "m_score": -2.4, "z_score": 3.1}

        with patch.object(ssot_builder, "_intrinsic_stdlib", FakeIntrinsic), \
                patch.object(ssot_builder, "_forensic_stdlib", FakeForensic):
            intr = ssot_builder._optional_intrinsic_diagnostics({"code": "TEST"})
            forn = ssot_builder._optional_forensic_screen({"code": "TEST"})
        self.assertEqual(intr, {"reverse_dcf_g_pct": 6.5})
        self.assertEqual(forn, {"f_score": 7, "m_score": -2.4, "z_score": 3.1})

        # Deterministic rebuild + --check parity inside isolated temp copy (zero repo mutation)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            (tmp_root / "equity/state").mkdir(parents=True)
            with patch.object(ssot_builder, "build_stock_fundamentals", return_value=sd), \
                    patch.object(ssot_builder, "build_etf_fundamentals", return_value=ed):
                ssot_builder.write_ssot_outputs(tmp_root, check_only=False)
                ssot_builder.write_ssot_outputs(tmp_root, check_only=True)

    def test_bond_etf_ytm_zero_false_positive_and_long_duration_extraction(self) -> None:
        ed = self.etf_data
        by_code = {e["code"]: e for e in ed["etfs"]}

        # No bond/mmf ETF mis-captures discount/premium or daily price move as ytm_pct
        for e in ed["etfs"]:
            if e["asset_class"] in ("fixed_income", "cash_mmf", "convertible_bond"):
                uv = e.get("underlying_valuation") or {}
                self.assertNotIn("ytm_pct", uv, f"{e['code']} must not fabricate ytm_pct from discount/change text")

        # TLT (20+年) and 511260 (十年国债) extract duration and classify as long_duration_rate_risk
        tlt_uv = by_code["TLT"]["underlying_valuation"]
        self.assertGreaterEqual(tlt_uv.get("dur_y", 0.0), 20.0)
        self.assertEqual(tlt_uv["risk"], "long_duration_rate_risk")

        cgb10_uv = by_code["511260"]["underlying_valuation"]
        self.assertGreaterEqual(cgb10_uv.get("dur_y", 0.0), 7.0)
        self.assertEqual(cgb10_uv["risk"], "long_duration_rate_risk")

        # Unit checks: Chinese numeral duration without cn_bond_vat, explicit YTM keywords vs discount text
        cn_no_vat = ssot_builder._extract_non_equity_underlying_valuation(
            {
                "asset_class": "fixed_income",
                "name": "国泰十年国债ETF",
                "category": "利率债对冲",
                "yield_or_pe": "对比当日收盘137.008元，价格较净值-0.03%。",
            },
            tax_profile={},
            validated_premium_pct=None,
            gold_locked=False,
            action_status="eligible_limit_order",
        )
        self.assertEqual(cn_no_vat["dur_y"], 10.0)
        self.assertEqual(cn_no_vat["risk"], "long_duration_rate_risk")
        self.assertNotIn("ytm_pct", cn_no_vat)

        for yp_text, expected_ytm in (
            ("组合到期收益率 2.18%，久期 8.9 年", 2.18),
            ("30日SEC收益率：4.75%", 4.75),
            ("YTM 4.32%", 4.32),
            ("七日年化 1.68%", 1.68),
            ("静态收益率 2.45%", 2.45),
            ("票息率 3.10%", 3.10),
        ):
            uv_ok = ssot_builder._extract_non_equity_underlying_valuation(
                {"asset_class": "fixed_income", "name": "iShares 20+年美债ETF", "category": "美元债券", "yield_or_pe": yp_text},
                tax_profile={},
                validated_premium_pct=None,
                gold_locked=False,
                action_status="eligible_limit_order",
            )
            self.assertEqual(uv_ok["ytm_pct"], expected_ytm, yp_text)
            self.assertEqual(uv_ok["dur_y"], 20.0)
            self.assertEqual(uv_ok["risk"], "long_duration_rate_risk")

    def test_all_dual_listed_ah_benchmarks_zero_pe_physical_inversion(self) -> None:
        sd = self.stock_data
        by_id = {s["canonical_id"]: s for s in sd["stocks"]}
        ms = json_io.read_json(REPO_ROOT / "equity/state/market_state.json")
        ah_radar = (ms.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}
        hkd_cny = float(ah_radar["hkd_cny_mid"])

        dual_checked = 0
        for bench in ah_radar.get("benchmarks") or []:
            a_code = str(bench.get("a") or "").strip().upper()
            h_raw = str(bench.get("h") or "").strip().upper()
            h_code = h_raw if h_raw.endswith(".HK") else h_raw.zfill(5) + ".HK"
            sa = by_id.get(f"a-share:{a_code}")
            sh = by_id.get(f"hk-stock:{h_code}")
            if not (sa and sh) or sa.get("pe_ttm") is None or sh.get("pe_ttm") is None:
                continue
            dual_checked += 1
            if bench.get("ah_premium_pct") is not None:
                # Compare against same-day paired A/H ratio to avoid cross-holiday distortion
                # (e.g. A-share open on Dec 25 while HK is closed for Christmas).
                r_px = 1.0 + float(bench["ah_premium_pct"]) / 100.0
            else:
                r_px = sa["price"] / (sh["price"] * hkd_cny)
            r_pe = sa["pe_ttm"] / sh["pe_ttm"]
            dev_pp = abs(r_pe - r_px) * 100.0
            rel_pct = abs(r_pe / r_px - 1.0) * 100.0
            self.assertLessEqual(dev_pp, 15.0, f"{bench['name']} A/H PE ratio deviates {dev_pp:.2f}pp from price ratio")
            self.assertLessEqual(rel_pct, 15.0, f"{bench['name']} A/H PE relative deviation {rel_pct:.2f}%")
            if r_px > 1.005:
                self.assertGreaterEqual(r_pe, 0.995, f"{bench['name']} direction inverted (A premium but A_PE < H_PE)")
            elif r_px < 0.995:
                self.assertLessEqual(r_pe, 1.005, f"{bench['name']} direction inverted (A discount but A_PE > H_PE)")
        self.assertGreaterEqual(dual_checked, 24)

        # Spot-check previously inverted twins: China Life, Ping An, BeiGene
        for a_id, h_id in (
            ("a-share:601628", "hk-stock:02628.HK"),
            ("a-share:601318", "hk-stock:02318.HK"),
            ("a-share:688235", "hk-stock:06160.HK"),
        ):
            self.assertIn(by_id[a_id]["field_sources"]["pe_ttm"], ("ah_pe", "px_eps"))
            self.assertGreater(by_id[a_id]["pe_ttm"], by_id[h_id]["pe_ttm"])

    def test_forensic_denominator_gate_intrinsic_rim_epv_keys_and_future_filing_stale(self) -> None:
        # P1-B1: forensic_stdlib omits Piotroski F when available_signals < 5, emits {"f", "fn"} when >= 5
        low_cov = ssot_builder._compact_forensic_payload({
            "status": "ok",
            "piotroski_f_score": {"status": "ok", "f_score": 1, "available_signals": 1},
            "severe_alerts": [],
        })
        self.assertIsNone(low_cov)
        mid_cov = ssot_builder._compact_forensic_payload({
            "status": "ok",
            "piotroski_f_score": {"status": "ok", "f_score": 4, "available_signals": 4},
            "severe_alerts": [],
        })
        self.assertIsNone(mid_cov)
        good_cov = ssot_builder._compact_forensic_payload({
            "status": "ok",
            "piotroski_f_score": {"status": "ok", "f_score": 7, "available_signals": 8},
            "severe_alerts": [],
        })
        self.assertEqual(good_cov, {"f": 7, "fn": 8})

        # No stock in live SSOT has low-coverage fake {"f": 1} without denominator
        for st in self.stock_data["stocks"]:
            fs = st.get("forensic_screen")
            if isinstance(fs, dict) and "f" in fs:
                self.assertGreaterEqual(fs.get("fn", 0), 5)

        # P1-B2: intrinsic_stdlib compact payload reads canonical "rim" and "epv" keys
        rim_compact = ssot_builder._compact_intrinsic_payload({
            "status": "ok",
            "rim": {"status": "ok", "intrinsic_value": 12.3456, "justified_p_tbv": 1.184},
        })
        self.assertEqual(rim_compact, {"rim_iv": 12.35, "rim_pb": 1.18})

        epv_compact = ssot_builder._compact_intrinsic_payload({
            "status": "ok",
            "reverse_dcf": {"status": "ok", "implied_growth_pct": 8.234},
            "epv": {"status": "ok", "epv_per_share": 85.678, "pvgo_share_pct": 24.44},
        })
        self.assertEqual(epv_compact, {"rdcf_g": 8.23, "epv": 85.68, "pvgo": 24.4})

        # Combined SSOT canonical size strictly <= 385.0 KiB
        stock_bytes = json_io.canonical_bytes(self.stock_data, indent=None, newline=True)
        etf_bytes = json_io.canonical_bytes(self.etf_data, indent=None, newline=True)
        combined_kib = (len(stock_bytes) + len(etf_bytes)) / 1024.0
        self.assertLessEqual(combined_kib, 385.0)

        # P2-B2: future filing date (lag_days < 0) MUST be marked stale & invalid_future
        fut = ssot_builder._compute_filing_freshness({"filed": "2027-01-15"}, "2026-12-22")
        self.assertLess(fut["d"], 0)
        self.assertTrue(fut["stale"])
        self.assertEqual(fut["status"], "invalid_future")
        self.assertEqual(fut["t"], "invalid_future")


class TestAshareAndRealtimeLongHistoryUpgrades(unittest.TestCase):
    def test_ashare_stock_valuation_passes_pb_roe_dy_and_triggers_601919_cyclical_cap(self) -> None:
        challenger = {
            "stocks": [
                {
                    "market": "a-share",
                    "key": "a-share:601919",
                    "name": "中远海控",
                    "sector": "交通运输",
                    "assessment": {
                        "valuation_price": 15.0,
                        "valuation_price_day": "2026-12-22",
                        "earnings_yield_pct": 18.0,  # PE = 5.56x (peak cyclical earnings!)
                        "pb": 1.15,
                        "roe_pct": 24.5,
                        "dividend_yield_pct": 8.2,
                    },
                }
            ]
        }
        klines = {"series": {"stk_601919": {"bars": [["2026-12-22", 15.0, 15.2, 14.8, 15.0]]}}}
        rows = ashare_valuation._evaluate_76_ashare_stocks(
            {"quant_metrics": {"cgb10y_pct": 1.7}},
            challenger,
            {"dossiers": {}},
            klines,
            {"交通运输": {"base_mispricing_pct": 4.0}},
            risk_calculator=lambda bars, horizon=5: None,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["pb"], 1.15)
        self.assertEqual(row["roe_pct"], 24.5)
        self.assertEqual(row["dividend_yield_pct"], 8.2)
        self.assertTrue(row["cyclical_peak_trap_triggered"])
        self.assertIn("cyclical_peak_roe_trap_guard", row["ssot_guardrails"])
        self.assertLessEqual(row["base_mispricing_pct"], 5.0)
        self.assertLessEqual(row["ssot_valuation_z"], 0.25)

    def test_long_history_splicing_unlocks_tier1_log_har_ewma_dtaci_and_respects_pit(self) -> None:
        core = json_io.read_json(REPO_ROOT / "equity/state/klines/core.json")
        orig_len = len(core["series"]["idx_sh000300"]["bars"])
        self.assertLess(orig_len, 500)

        spliced = ashare_valuation.splice_long_history_klines(
            REPO_ROOT,
            core,
            cutoff_iso="2026-12-22T21:56:00+08:00",
            max_bars=800,
        )
        spliced_bars = spliced["series"]["idx_sh000300"]["bars"]
        self.assertEqual(len(spliced_bars), 800)
        # Strictly chronological, no duplicates, no look-ahead beyond cutoff
        dates = [b[0] for b in spliced_bars]
        self.assertEqual(dates, sorted(set(dates)))
        self.assertLessEqual(dates[-1], "2026-12-22")

        # Verify PIT cutoff enforcement: older cutoff never leaks later dates
        pit_spliced = ashare_valuation.splice_long_history_klines(
            REPO_ROOT,
            {"series": {"idx_sh000300": {"bars": [["2024-06-03", 3580.0, 3600.0, 3570.0, 3590.0]]}}},
            cutoff_iso="2024-06-03T18:00:00+08:00",
            max_bars=600,
        )
        pit_dates = [b[0] for b in pit_spliced["series"]["idx_sh000300"]["bars"]]
        self.assertEqual(len(pit_dates), 600)
        self.assertEqual(pit_dates[-1], "2024-06-03")

        # Live realtime evaluation unlocks Tier 1 `log_har_ewma_dtaci` on spliced series!
        ev = rre.run_evaluation(
            REPO_ROOT,
            include_ashare_panoramic=False,
            include_global_all_assets=False,
            include_backtest=False,
        )
        cones_5d = ev.get("risk_cones_5d") or {}
        self.assertEqual(cones_5d["a_share_csi300"]["cone_tier"], "log_har_ewma_dtaci")
        self.assertEqual(cones_5d["us_sp500"]["cone_tier"], "log_har_ewma_dtaci")


class TestEditionResearchAndArchiveOffloadUpgrades(unittest.TestCase):
    def test_transitive_step_dependencies_and_graceful_sigterm(self) -> None:
        # Preserves direct STEP_DEPENDENCIES contract while providing transitive closure
        self.assertEqual(er.STEP_DEPENDENCIES["preopen-register"], ("valuations",))
        eff = er.effective_step_dependencies("preopen-register")
        self.assertIn("markets", eff)
        self.assertIn("companies", eff)
        self.assertIn("valuations", eff)
        self.assertIn("commodities", er.effective_step_dependencies("retail-gold"))
        self.assertIn("equity-register", er.effective_step_dependencies("equity-settle"))

        # equity-register and equity-settle are in distinct close waves (no concurrent write clash)
        close_waves = er.PHASE_DAG_WAVES["close"]
        reg_wave = next(i for i, w in enumerate(close_waves) if "equity-register" in w)
        set_wave = next(i for i, w in enumerate(close_waves) if "equity-settle" in w)
        self.assertLess(reg_wave, set_wave)

        # Graceful SIGTERM allows child to handle signal cleanly before SIGKILL escalation
        code = (
            "import signal, sys, time\n"
            "signal.signal(signal.SIGTERM, lambda s, f: sys.exit(0))\n"
            "print('READY', flush=True)\n"
            "time.sleep(30)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            self.assertEqual(proc.stdout.readline().strip(), "READY")
            graceful = er._terminate_process_group_gracefully(proc, grace_sec=2.0)
            self.assertTrue(graceful)
            self.assertEqual(proc.returncode, 0)
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_offload_expanded_globs_and_long_chinese_prose_safe_audit(self) -> None:
        for pat in (
            "equity/state/non_equity_commodities/*.json",
            "equity/state/valuation_checks/*.json",
            "equity/state/editorial_forecasts/*/*",
            "research/current-analysis/*",
        ):
            self.assertIn(pat, offload.HISTORICAL_CAPTURE_GLOBS)

        # Synthetic repo with long Chinese prose (>255 UTF-8 bytes) in market_state.json,
        # aged expanded-glob captures, and a TEST_PINNED_EDITIONS seal
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            subprocess.check_call(["git", "-C", str(repo), "init", "-q", "-b", "main"])
            (repo / "equity/state/non_equity_commodities").mkdir(parents=True)
            (repo / "equity/state/edition_research/2026-12-03_1800").mkdir(parents=True)
            (repo / "research/current-analysis").mkdir(parents=True)

            long_cn_prose = "美东常规收盘标普指数重返关键均线并伴随跨市场流动性冲击与出口管制法案落地影响半导体与能源板块波动。" * 4
            (repo / "equity/state/market_state.json").write_text(
                json.dumps({"edition_id": "2026-12-22_1800", "summary": long_cn_prose}, ensure_ascii=False),
                encoding="utf-8",
            )
            old_comm = repo / "equity/state/non_equity_commodities/20261101T080000Z.json"
            old_comm.write_text(json.dumps({"captured_at": "2026-11-01T08:00:00+00:00"}), encoding="utf-8")
            old_cur = repo / "research/current-analysis/2026-11-01-note.md"
            old_cur.write_text("# Old analysis\n", encoding="utf-8")
            pinned_seal = repo / "equity/state/edition_research/2026-12-03_1800/evidence.json"
            pinned_seal.write_text(
                json.dumps({"edition_id": "2026-12-03_1800", "files": {}}),
                encoding="utf-8",
            )

            audit = offload.audit_repository_bloat(
                repo,
                age_days=14,
                reference_time=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
            )
            candidate_paths = {c.rel_path for c in audit.offload_candidates}
            self.assertIn("equity/state/non_equity_commodities/20261101T080000Z.json", candidate_paths)
            self.assertIn("research/current-analysis/2026-11-01-note.md", candidate_paths)
            for pinned in offload.TEST_PINNED_EDITIONS:
                self.assertFalse(any(pinned in p for p in candidate_paths), f"Pinned edition {pinned} must stay protected")


class TestRealtimeMonitorAndNewsCandidatesUpgrades(unittest.TestCase):
    def test_six_new_official_sources_and_parsers(self) -> None:
        required_sources = (
            "bis_speeches_rss",
            "us_presdocu_register",
            "us_bis_register",
            "us_ofac_register",
            "us_ustr_register",
            "eu_presscorner",
            "us_congress_presented_rss",
            "mofcom_notices",
            "chinatax_notices",
        )
        for src in required_sources:
            self.assertIn(src, news.PUBLIC_SEARCHES)
            self.assertIn(src, news.SOURCE_NAMES)

        # PRESDOCU Federal Register query URL uses conditions[type][]=PRESDOCU
        q_url = news._register_query(news.PUBLIC_SEARCHES["us_presdocu_register"], date(2026, 12, 1), date(2026, 12, 20))
        self.assertIn("conditions%5Btype%5D%5B%5D=PRESDOCU", q_url)

        pres_payload = json.dumps({
            "count": 1,
            "results": [
                {
                    "title": "Executive Order on Semiconductor Export Controls",
                    "document_number": "2026-28001",
                    "publication_date": "2026-12-18",
                    "html_url": "https://www.federalregister.gov/documents/2026/12/18/2026-28001/eo-semi",
                    "agencies": [],
                    "type": "PRESDOCU",
                }
            ],
        }).encode("utf-8")
        items, limited = news._read_register(
            pres_payload,
            "us_presdocu_register",
            news.PUBLIC_SEARCHES["us_presdocu_register"],
            date(2026, 12, 1),
            date(2026, 12, 20),
        )
        self.assertFalse(limited)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].is_official)

        # EU PressCorner JSON parser
        eu_raw = json.dumps({
            "docuLanguageResource": [
                {
                    "refCode": "IP/26/4501",
                    "title": "European Commission adopts new trade defense measures",
                    "publishDate": "2026-12-20T10:00:00Z",
                    "leadText": "Official EU Commission release",
                }
            ]
        }).encode("utf-8")
        eu_items = rm.parse_eu_presscorner_json(eu_raw)
        self.assertEqual(len(eu_items), 1)
        self.assertEqual(eu_items[0].url, "https://ec.europa.eu/commission/presscorner/detail/en/ip_26_4501")

    def test_bilingual_mixed_tokenization_dedup_and_cluster_lifecycle_retraction(self) -> None:
        # Bilingual canonical entity overlap clusters CN and EN Fed & BIS headlines together
        sh_cn = rm._title_shingles("美联储宣布降息25个基点，鲍威尔释放鸽派信号")
        sh_en = rm._title_shingles("Federal Reserve cuts interest rates by 25 bps, Powell signals dovish path")
        self.assertGreaterEqual(rm._jaccard(sh_cn, sh_en), 0.50)

        sh_bis_cn = rm._title_shingles("美国商务部工业与安全局扩大半导体出口管制清单")
        sh_bis_en = rm._title_shingles("US BIS expands semiconductor export controls and entity list")
        self.assertGreaterEqual(rm._jaccard(sh_bis_cn, sh_bis_en), 0.50)

        # SQLite cluster_lifecycle table & official debunking/retraction retroactive tagging
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "monitor.sqlite3"
            store = rm.MonitorStateStore(db_path)
            try:
                now_ts = datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc).timestamp()
                ckey, _, _ = store.resolve_recent_cluster(
                    domain_id="cn_tariff",
                    shingles=sh_bis_cn,
                    sources=["wscn_global"],
                    is_official=False,
                    default_cluster_key="cn_tariff:test001",
                    now_ts=now_ts,
                )
                store.upsert_cluster_lifecycle(ckey, status="active", severity="P1", title="网传BIS扩大芯片管制", now_ts=now_ts)
                self.assertEqual(store.get_cluster_lifecycle(ckey)["status"], "active")

                retract_item = rm.NewsItem(
                    source="mofcom_notices",
                    title="官方辟谣：关于美国商务部工业与安全局半导体出口管制的不实消息澄清",
                    body="相关市场传闻不实，特此澄清。",
                    published_ts=now_ts + 60,
                    url="https://www.mofcom.gov.cn/zwgk/zcfb/202612/t20261222.html",
                    is_official=True,
                )
                marked = store.detect_and_mark_retractions([retract_item], now_ts=now_ts + 60)
                self.assertEqual(len(marked), 1)
                self.assertEqual(marked[0]["cluster_key"], ckey)
                self.assertEqual(marked[0]["status"], "debunked")
                persisted = store.get_cluster_lifecycle(ckey)
                self.assertEqual(persisted["status"], "debunked")
                self.assertEqual(persisted["retraction_source"], "mofcom_notices")
            finally:
                store.close()


class TestPortfolioForwardBenchAndBatchEvalEngine(unittest.TestCase):
    def test_portfolio_forward_bench_t_plus_1_2x_slippage_and_drawdown_protection(self) -> None:
        # Synthetic 6-day crash scenario: gold and equities plunge on days 2-4
        bars = {
            "a_share": [
                ["2026-12-01", 100.0, 101.0, 99.0, 100.0],
                ["2026-12-02", 100.0, 100.0, 90.0, 90.0],
                ["2026-12-03", 89.0, 90.0, 80.0, 80.0],
                ["2026-12-04", 80.0, 82.0, 75.0, 76.0],
                ["2026-12-05", 76.0, 80.0, 75.0, 79.0],
            ],
            "gold": [
                ["2026-12-01", 100.0, 101.0, 99.0, 100.0],
                ["2026-12-02", 99.0, 99.0, 88.0, 88.0],
                ["2026-12-03", 87.0, 88.0, 78.0, 78.0],
                ["2026-12-04", 78.0, 79.0, 72.0, 73.0],
                ["2026-12-05", 73.0, 76.0, 72.0, 75.0],
            ],
        }
        # Day 0 decision locks gold=0% (red-light) and keeps 70% cash under crisis brake
        decisions = [
            pfb.AllocationDecision(
                decision_date="2026-12-01",
                target_weights={"a_share": 0.30, "gold": 0.40},
                gold_locked=True,  # Forces gold from 0.40 -> 0.00!
            ),
            pfb.AllocationDecision(
                decision_date="2026-12-02",
                target_weights={"a_share": 0.15, "gold": 0.0},
                gold_locked=True,
                crisis_brake_active=True,
            ),
        ]
        res_2x = pfb.simulate_portfolio_forward(
            bars,
            decisions,
            static_weights={"a_share": 0.50, "gold": 0.50},
            slippage_mult=2.0,
        )
        res_1x = pfb.simulate_portfolio_forward(
            bars,
            decisions,
            static_weights={"a_share": 0.50, "gold": 0.50},
            slippage_mult=1.0,
        )
        # 2x slippage strictly increases friction cost over 1x
        self.assertGreater(
            res_2x["guarded_metrics"]["slippage_cost_pct"],
            res_1x["guarded_metrics"]["slippage_cost_pct"],
        )
        # Guardrail delivers positive drawdown protection vs static buy-and-hold
        self.assertGreater(res_2x["comparison"]["drawdown_protection_diff_pct"], 10.0)
        self.assertEqual(res_2x["execution_basis"], "next_regular_open_t_plus_1")

        # Live read-only repository run succeeds cleanly
        repo_res = pfb.run_repository_forward_bench(REPO_ROOT, slippage_mult=2.0)
        self.assertGreater(repo_res["trading_days"], 50)
        self.assertIn("drawdown_protection_diff_pct", repo_res["comparison"])

    def test_batch_eval_anti_anchor_cards_timeout_isolation_and_divergence_routing(self) -> None:
        raw_rec = {
            "canonical_id": "a-share:601919",
            "market": "a-share",
            "code": "601919",
            "name": "中远海控",
            "sector": "交通运输",
            "valuation_paradigm": "cyclical_mid_cycle",
            "price": 15.2,
            "pe_ttm": 5.5,
            "pb": 1.1,
            "roe_pct": 24.0,
            "gold_locked": False,
            "thesis_deep": "上一轮长散文观点，绝对不能注入",
            "previous_prose": "继续看多",
            "summary": "历史摘要",
            "valuation_summary": {
                "composite_z": 0.12,
                "valuation_z": 0.95,
                "quality_z": -0.75,
                "safety_z": -0.60,
                "active_guardrails": ["cyclical_peak_roe_trap_guard"],
                "note_zh": "不应泄露的注释",
            },
        }
        card = bee.build_anti_anchor_state_card(raw_rec, as_of_date="2026-12-22")
        self.assertTrue(card["anti_anchor_verified"])
        card_json = json.dumps(card, ensure_ascii=False)
        for forbidden in ("thesis_deep", "previous_prose", "上一轮长散文", "继续看多", "note_zh"):
            self.assertNotIn(forbidden, card_json)

        # Build 4 cards: 1 normal bullish, 1 borderline conflict, 1 gold-locked, 1 slow timeout
        cards = [
            card,
            bee.build_anti_anchor_state_card({
                "canonical_id": "a-share:600547",
                "market": "a-share",
                "code": "600547",
                "name": "山东黄金",
                "gold_locked": True,
                "valuation_summary": {"composite_z": 1.2, "valuation_z": 1.2, "active_guardrails": ["gold_red_light_mutex"]},
            }),
            bee.build_anti_anchor_state_card({
                "canonical_id": "a-share:600941",
                "market": "a-share",
                "code": "600941",
                "name": "中国移动",
                "gold_locked": False,
                "valuation_summary": {"composite_z": 1.1, "valuation_z": 1.0, "quality_z": 1.1, "safety_z": 1.2},
            }),
            bee.build_anti_anchor_state_card({
                "canonical_id": "us-stock:SLOW",
                "market": "us-stock",
                "code": "SLOW",
                "name": "Slow Co",
                "gold_locked": False,
                "valuation_summary": {"composite_z": 0.0},
            }),
        ]

        def eval_fn(c: dict) -> dict:
            if c["canonical_id"] == "us-stock:SLOW":
                time.sleep(0.5)
            return bee.default_deterministic_evaluator(c)

        ev = bee.IsolatedBatchEvaluator(per_item_timeout_s=0.12, max_workers=4)
        batch_out = ev.run_batch(cards, eval_fn)
        self.assertEqual(batch_out["total"], 4)
        self.assertEqual(batch_out["succeeded"], 3)
        self.assertEqual(batch_out["timed_out"], 1)
        self.assertEqual(batch_out["failed"], 0)

        routed = bee.route_borderline_divergence(batch_out["results"])
        self.assertEqual(routed["counts"]["borderline_debate"], 1)
        self.assertEqual(routed["borderline_debate"][0]["canonical_id"], "a-share:601919")
        self.assertEqual(routed["counts"]["compliance_blocked"], 1)
        self.assertEqual(routed["compliance_blocked"][0]["canonical_id"], "a-share:600547")
        self.assertEqual(routed["counts"]["auto_pass"], 1)
        self.assertEqual(routed["auto_pass"][0]["canonical_id"], "a-share:600941")
        self.assertEqual(routed["counts"]["failed_isolated"], 1)
        self.assertEqual(routed["failed_isolated"][0]["canonical_id"], "us-stock:SLOW")

    def test_batch_eval_hard_blocks_crypto_delisted_and_blocked_severity(self) -> None:
        # Live SSOT verification: COIN & MSTR MUST route strictly to compliance_blocked (NEVER bullish/auto_pass)
        live_cards = bee.build_batch_state_cards(REPO_ROOT, markets=["us-stock"])
        crypto_cards = [c for c in live_cards if c["canonical_id"] in ("us-stock:COIN", "us-stock:MSTR")]
        self.assertEqual(len(crypto_cards), 2)

        ev = bee.IsolatedBatchEvaluator(per_item_timeout_s=5.0, max_workers=4)
        live_run = ev.run_batch(crypto_cards, bee.default_deterministic_evaluator)
        for item in live_run["results"]:
            self.assertEqual(item["output"]["stance"], "compliance_blocked")
            self.assertEqual(item["output"]["route"], "compliance_blocked")
            self.assertNotEqual(item["output"]["stance"], "bullish")
        live_routed = bee.route_borderline_divergence(live_run["results"])
        self.assertEqual(live_routed["counts"]["compliance_blocked"], 2)
        self.assertEqual(live_routed["counts"]["auto_pass"], 0)
        self.assertEqual(
            {r["canonical_id"] for r in live_routed["compliance_blocked"]},
            {"us-stock:COIN", "us-stock:MSTR"},
        )

        # Synthetic coverage for every hard-block trigger (even with high positive composite_z!)
        blocked_cases = [
            {
                "canonical_id": "us-stock:DELIST",
                "valuation_summary": {
                    "composite_z": 1.8,
                    "valuation_z": 1.8,
                    "active_guardrails": ["delisted_security_block"],
                },
            },
            {
                "canonical_id": "us-stock:SEVBLK",
                "valuation_summary": {
                    "composite_z": 1.5,
                    "valuation_z": 1.5,
                    "guardrail_severity": "blocked",
                },
            },
            {
                "canonical_id": "us-stock:ACTCRY",
                "valuation_summary": {
                    "composite_z": 1.6,
                    "action_signal": "compliance_blocked_crypto",
                },
            },
            {
                "canonical_id": "us-stock:HBLK",
                "hard_block": True,
                "valuation_summary": {"composite_z": 2.0},
            },
            {
                "canonical_id": "us-stock:CBLK",
                "compliance_blocked": True,
                "valuation_summary": {"composite_z": 2.0},
            },
        ]
        synth_cards = [bee.build_anti_anchor_state_card(rec) for rec in blocked_cases]
        synth_run = ev.run_batch(synth_cards, bee.default_deterministic_evaluator)
        for item in synth_run["results"]:
            self.assertEqual(item["output"]["stance"], "compliance_blocked", item["canonical_id"])
            self.assertEqual(item["output"]["route"], "compliance_blocked", item["canonical_id"])
        synth_routed = bee.route_borderline_divergence(synth_run["results"])
        self.assertEqual(synth_routed["counts"]["compliance_blocked"], len(blocked_cases))
        self.assertEqual(synth_routed["counts"]["auto_pass"], 0)
        self.assertEqual(synth_routed["counts"]["borderline_debate"], 0)
        for row in synth_routed["compliance_blocked"]:
            self.assertEqual(row["route"], "compliance_blocked")
            self.assertEqual(row["stance"], "compliance_blocked")


if __name__ == "__main__":
    unittest.main(verbosity=2)

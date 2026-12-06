"""Regression tests for Phase P0-F fixes:
1. Inverted news regex signs (A-share PBOC 净回笼 vs 净投放, routine OMO maturity, margin overheat cap,
   inactive 转融通 trigger removal; US initial jobless claims inverse labor sign).
2. HKEX Next-Day Disclosure buyback matcher (Traditional/Simplified title & excerpt, excluding
   option exercise / share award / placement / negations).
3. US EDGAR 424B5 ATM dilution retention & duration-/currency-guarded XBRL TTM extraction.
4. HK fundamentals circular import elimination & close/return bar_date alignment.
5. BOC FX HTML receipt `text` key preservation & `verified_bank_quote` extraction.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import non_equity_products as nep, realtime_monitor as rm
from scripts.models_v2 import hk_state_engine, news_liquidity_engine, us_news_liquidity_engine
from scripts.providers import hk_fundamentals, us_fundamentals


REPO_ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 12, 3)


def _make_news(headline: str, summary: str = "", *, region: str = "CN", impact_tier: str = "P1") -> dict:
    return {
        "id": f"test:{headline[:20]}",
        "date_cst": DAY.isoformat(),
        "region": region,
        "impact_tier": impact_tier,
        "headline": headline,
        "summary": summary,
        "status": "confirmed",
    }


class TestP0FNewsRegexSigns(unittest.TestCase):
    def test_pboc_net_withdrawal_is_negative_and_net_injection_is_positive(self) -> None:
        active_drain = _make_news(
            "央行开展 4,510 亿元隔夜逆回购，当日实现净回笼 2,550 亿元",
            "操作利率维持不变，银行间资金面边际收敛。",
        )
        routine_drain = _make_news(
            "税期后央行逆回购到期自然回笼，单日净回笼 1,800 亿元",
            "属税期后例行回笼。",
        )
        injection = _make_news(
            "中国人民银行公开市场开展 7 天期逆回购净投放 3,000 亿元",
            "呵护跨月流动性。",
        )
        neutral_omo = _make_news(
            "中国人民银行今日开展 200 亿元 7 天期逆回购操作",
            "操作利率维持 1.40% 不变。",
        )

        g_active, _, _ = news_liquidity_engine.classify_single_news_item(active_drain, DAY)
        s_active = next(x for x in g_active if x["node_id"] == "CN_INTERBANK_LIQUIDITY")
        self.assertLess(s_active["intensity"], 0.0)
        self.assertAlmostEqual(s_active["intensity"], -0.60, places=2)
        self.assertFalse(s_active["vol_only"])

        g_routine, _, _ = news_liquidity_engine.classify_single_news_item(routine_drain, DAY)
        s_routine = next(x for x in g_routine if x["node_id"] == "CN_INTERBANK_LIQUIDITY")
        self.assertLess(s_routine["intensity"], 0.0)
        # Routine post-tax-period maturity is milder than active net withdrawal
        self.assertGreater(s_routine["intensity"], s_active["intensity"])
        self.assertAlmostEqual(s_routine["intensity"], -0.25, places=2)

        g_inj, _, _ = news_liquidity_engine.classify_single_news_item(injection, DAY)
        s_inj = next(x for x in g_inj if x["node_id"] == "CN_INTERBANK_LIQUIDITY")
        self.assertGreater(s_inj["intensity"], 0.0)
        self.assertAlmostEqual(s_inj["intensity"], 0.75, places=2)

        g_neu, _, _ = news_liquidity_engine.classify_single_news_item(neutral_omo, DAY)
        s_neu = next(x for x in g_neu if x["node_id"] == "CN_INTERBANK_LIQUIDITY")
        self.assertTrue(s_neu["vol_only"])

    def test_quant_pboc_label_and_margin_balance_overheat_caution(self) -> None:
        market_overheat = {
            "markets": {
                "a_share": {
                    "pboc_total_net_100m": -2550.0,
                    "pboc_op_date": "2026-12-03",
                    "margin_balance_100m": 22253.78,
                    "margin_balance_date": "2026-12-02",
                }
            }
        }
        shocks, _ = news_liquidity_engine.extract_liquidity_and_spillover_signals(market_overheat, {}, {}, {})
        pboc_s = next(x for x in shocks if x["source_id"] == "quant:pboc_omo")
        self.assertLess(pboc_s["intensity"], 0.0)
        self.assertIn("净回笼", pboc_s["title_zh"])
        self.assertNotIn("净投放", pboc_s["title_zh"])

        margin_s = next(x for x in shocks if x["source_id"] == "quant:margin_balance")
        # 2.225T historic leverage overheat must NOT be linearly bullish!
        self.assertLess(margin_s["intensity"], 0.0)
        self.assertIn("过热", margin_s["detail_zh"])

        # Healthy expansion at 1.90T remains modestly positive and capped <= +0.40
        market_healthy = {
            "markets": {"a_share": {"margin_balance_100m": 19000.0, "margin_balance_date": "2026-12-02"}}
        }
        shocks_h, _ = news_liquidity_engine.extract_liquidity_and_spillover_signals(market_healthy, {}, {}, {})
        margin_h = next(x for x in shocks_h if x["source_id"] == "quant:margin_balance")
        self.assertGreater(margin_h["intensity"], 0.0)
        self.assertLessEqual(margin_h["intensity"], 0.40)

    def test_stale_zhuanrongtong_trigger_inactive_while_real_snowball_stress_works(self) -> None:
        stale_zrt = _make_news("回顾 2024 年转融通收缩与市场恐慌讨论", "转融券已于2024年7月11日暂停。")
        g_zrt, _, _ = news_liquidity_engine.classify_single_news_item(stale_zrt, DAY)
        self.assertFalse(any(x["node_id"] == "CN_QUANT_SNOWBALL_STRESS" for x in g_zrt))

        real_stress = _make_news("中证1000雪球集中敲入引发期指深贴水与量化平仓踩踏")
        g_real, _, _ = news_liquidity_engine.classify_single_news_item(real_stress, DAY)
        self.assertTrue(any(x["node_id"] == "CN_QUANT_SNOWBALL_STRESS" and x["intensity"] > 0 for x in g_real))

    def test_us_initial_jobless_claims_inverse_labor_sign(self) -> None:
        falling_claims = _make_news(
            "美国上周初请失业金人数下降至 18.1 万人，低于预期",
            "劳动力市场保持偏紧。",
            region="US",
        )
        rising_claims = _make_news(
            "美国上周初请失业金人数攀升至 26.5 万人，高于预期",
            "就业市场出现走弱迹象。",
            region="US",
        )
        weak_nfp = _make_news(
            "美国 11 月非农就业人数大幅下降且不及预期",
            region="US",
        )

        g_fall, _, _ = us_news_liquidity_engine.classify_us_news_item(falling_claims, DAY)
        s_fall = next(x for x in g_fall if x["node_id"] == "US_MACRO_GROWTH_LABOR")
        self.assertGreater(s_fall["intensity"], 0.0)
        self.assertAlmostEqual(s_fall["intensity"], 0.70, places=2)

        g_rise, _, _ = us_news_liquidity_engine.classify_us_news_item(rising_claims, DAY)
        s_rise = next(x for x in g_rise if x["node_id"] == "US_MACRO_GROWTH_LABOR")
        self.assertLess(s_rise["intensity"], 0.0)
        self.assertAlmostEqual(s_rise["intensity"], -0.75, places=2)

        g_nfp, _, _ = us_news_liquidity_engine.classify_us_news_item(weak_nfp, DAY)
        s_nfp = next(x for x in g_nfp if x["node_id"] == "US_MACRO_GROWTH_LABOR")
        self.assertLess(s_nfp["intensity"], 0.0)


class TestP0FHkexBuybackMatcher(unittest.TestCase):
    def test_hkex_next_day_disclosure_traditional_simplified_and_exclusions(self) -> None:
        def doc(title: str, excerpt: str = "") -> dict:
            d = {"title": title, "at": "2026-12-03T18:00:00+08:00", "url": f"https://hkex.test/{abs(hash((title, excerpt)))}.pdf"}
            if excerpt:
                d["excerpt"] = excerpt
            return d

        payload = {
            "rows": [
                {
                    "key": "hk-stock:00700.HK",
                    "documents": [
                        doc("翌日披露報表 - [股份購回]"),
                        doc("翌日披露報表 - [股份購回]（2026年12月3日）"),
                        doc("翌日披露报表 - [股份购回]"),
                        doc("翌日披露報表", excerpt="本公司於2026年12月3日購回股份 1,200,000 股以供註銷"),
                        doc("翌日披露报表", excerpt="公司当日回购股份 50 万股"),
                        doc("翌日披露報表 - [行使購股權]"),
                        doc("翌日披露報表 - [股份獎勵]"),
                        doc("翌日披露報表 - 行使購股權（按一般性回購授權無變動）"),
                        doc("翌日披露報表 - 配售新股"),
                        doc("翌日披露報表（並無股份購回）"),
                        doc("翌日披露報表"),
                    ],
                }
            ]
        }
        _, log, _ = hk_state_engine.extract_hk_disclosure_shocks(payload, DAY)
        cats = [row["category"] for row in log]
        nodes = [row["node_id"] for row in log]

        # First 5: genuine buybacks (Trad + Simp, title + excerpt, non-endswith suffix)
        self.assertEqual(cats[:5], ["next_day_disclosure_buyback"] * 5)
        self.assertEqual(nodes[:5], ["HK_BUYBACK_CANCELLATION_WAVE"] * 5)

        # Next 3: option exercise / share award excluded from buyback
        self.assertEqual(cats[5:8], ["share_capital_change_unverified"] * 3)
        self.assertEqual(nodes[5:8], [None, None, None])

        # Placement is dilutive_placement, NEVER buyback
        self.assertEqual(cats[8], "dilutive_placement")

        # Negated buyback & bare untagged Next-Day Disclosure remain unverified
        self.assertEqual(cats[9:11], ["share_capital_change_unverified", "share_capital_change_unverified"])
        self.assertEqual(nodes[9:11], [None, None])


class TestP0FUs424B5AndXbrlTtm(unittest.TestCase):
    def test_424b5_retained_as_dilution_watch_while_424b2_stays_noise(self) -> None:
        mstr_424b5 = us_fundamentals.classify_sec_form("424B5 mstr-atm-20261202.htm")
        self.assertEqual(mstr_424b5["form"], "424B5")
        self.assertFalse(mstr_424b5["is_noise"])
        self.assertTrue(mstr_424b5["dilution_watch"])
        self.assertEqual(mstr_424b5["tier"], "tier1_dilution_watch")
        self.assertEqual(mstr_424b5["priority"], 1)

        form_prefixed = us_fundamentals.classify_sec_form("Form 424B5/A rklb-supplement.htm")
        self.assertEqual(form_prefixed["form"], "424B5/A")
        self.assertFalse(form_prefixed["is_noise"])
        self.assertTrue(form_prefixed["dilution_watch"])

        jpm_424b2 = us_fundamentals.classify_sec_form("424B2 form424b2.htm")
        self.assertTrue(jpm_424b2["is_noise"])
        self.assertFalse(jpm_424b2["dilution_watch"])

        # End-to-end SEC filing audit keeps 424B5 in pending, filters JPM 424B2 as noise
        disclosures = {
            "rows": [
                {
                    "key": "us-stock:MSTR",
                    "documents": [{"title": "424B5 mstr-atm.htm", "at": "2026-12-02T14:00:00Z", "url": "https://sec.test/mstr"}],
                },
                {
                    "key": "us-stock:JPM",
                    "documents": [{"title": "424B2 jpm-note.htm", "at": "2026-12-02T14:00:00Z", "url": "https://sec.test/jpm"}],
                },
            ]
        }
        pending, noise = us_news_liquidity_engine.audit_us_sec_filing_index(disclosures, DAY)
        self.assertEqual([(r["ticker"], r["form"]) for r in pending], [("MSTR", "424B5")])
        self.assertEqual([(r["ticker"], r["form"]) for r in noise], [("JPM", "424B2")])

    def test_true_ttm_ytd_start_alignment_and_non_overlapping_4q(self) -> None:
        # 1. FY + 9M_curr - 9M_prior with overlapping 3M Q3 facts present (must pick start-aligned 9M!)
        facts_fy_9m = [
            {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 10.0},
            # Standalone Q3 2025 (3M) & 9M 2025 YTD
            {"form": "10-Q", "start": "2025-07-01", "end": "2025-09-30", "filed": "2025-11-01", "val": 2.6},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-01", "val": 7.2},
            # Standalone Q3 2026 (3M) & 9M 2026 YTD
            {"form": "10-Q", "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-02", "val": 3.1},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-02", "val": 8.4},
        ]
        ttm, src = us_fundamentals._compute_true_ttm_from_xbrl_facts(facts_fy_9m)
        self.assertAlmostEqual(ttm, 11.2, places=4)  # 10.0 + 8.4 - 7.2
        self.assertEqual(src, "sec_xbrl_fy_ytd_ttm:2026-09-30")

        # 2. Standalone Q2 without 6M YTD must NEVER pretend to be YTD and drop Q1!
        facts_q2_trap = [
            {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 10.0},
            {"form": "10-Q", "start": "2025-04-01", "end": "2025-06-30", "filed": "2025-08-01", "val": 2.5},
            {"form": "10-Q", "start": "2026-04-01", "end": "2026-06-30", "filed": "2026-08-01", "val": 3.5},
        ]
        ttm_trap, src_trap = us_fundamentals._compute_true_ttm_from_xbrl_facts(facts_q2_trap, allow_annual_fallback=False)
        self.assertIsNone(ttm_trap)
        self.assertIsNone(src_trap)

        # 3. Four strictly non-overlapping quarters Q1+Q2+Q3+Q4 (ignoring overlapping 6M/9M YTD rows!)
        facts_4q = [
            {"form": "10-Q", "start": "2025-10-01", "end": "2025-12-31", "filed": "2026-02-01", "val": 2.0},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-03-31", "filed": "2026-05-01", "val": 2.2},
            {"form": "10-Q", "start": "2026-04-01", "end": "2026-06-30", "filed": "2026-08-01", "val": 2.5},
            # Overlapping 6M YTD must NOT be summed with standalone Q1/Q2
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-06-30", "filed": "2026-08-01", "val": 4.7},
            {"form": "10-Q", "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-01", "val": 2.8},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-01", "val": 7.5},
        ]
        ttm_4q, src_4q = us_fundamentals._compute_true_ttm_from_xbrl_facts(facts_4q, allow_annual_fallback=False)
        self.assertAlmostEqual(ttm_4q, 9.5, places=4)  # 2.0 + 2.2 + 2.5 + 2.8
        self.assertEqual(src_4q, "sec_xbrl_4q_ttm:2026-09-30")

    def test_companyfacts_full_metrics_and_fpi_currency_tagging(self) -> None:
        def flow_series(fy: float, ytd_prev: float, ytd_curr: float) -> list[dict]:
            return [
                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-15", "val": fy},
                {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-01", "val": ytd_prev},
                {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-01", "val": ytd_curr},
            ]

        usd_companyfacts = {
            "entityName": "Synthetic US Corp",
            "facts": {
                "us-gaap": {
                    "EarningsPerShareDiluted": {"units": {"USD/shares": flow_series(7.0, 5.0, 6.2)}},
                    "Revenues": {"units": {"USD": flow_series(400e9, 290e9, 320e9)}},
                    "OperatingIncomeLoss": {"units": {"USD": flow_series(120e9, 85e9, 95e9)}},
                    "NetIncomeLoss": {"units": {"USD": flow_series(100e9, 72e9, 82e9)}},
                    "ShareBasedCompensation": {"units": {"USD": flow_series(12e9, 9e9, 10e9)}},
                    "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": flow_series(115e9, 80e9, 90e9)}},
                    "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": flow_series(15e9, 10e9, 12e9)}},
                    "AccountsReceivableNetCurrent": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 28e9}]}},
                    "InventoryNet": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 7e9}]}},
                    "LongTermDebtNoncurrent": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 80e9}]}},
                    "ShortTermBorrowings": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 10e9}]}},
                    "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 30e9}]}},
                    "MarketableSecuritiesCurrent": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 35e9}]}},
                }
            },
        }
        m_usd = us_fundamentals.extract_xbrl_companyfacts_metrics(usd_companyfacts)
        self.assertEqual(m_usd["reporting_currency"], "USD")
        self.assertFalse(m_usd["is_non_usd_reporter"])
        self.assertAlmostEqual(m_usd["xbrl_ttm_eps"], 8.2, places=4)
        self.assertEqual(m_usd["xbrl_ttm_eps_currency"], "USD")
        self.assertAlmostEqual(m_usd["net_income"], 110e9, places=1)
        self.assertAlmostEqual(m_usd["share_based_compensation"], 13e9, places=1)
        self.assertAlmostEqual(m_usd["fcf"], 108e9, places=1)  # (115+90-80) - (15+12-10) = 125 - 17 = 108
        self.assertAlmostEqual(m_usd["sbc_adjusted_fcf"], 95e9, places=1)
        self.assertAlmostEqual(m_usd["accounts_receivable"], 28e9, places=1)
        self.assertAlmostEqual(m_usd["inventory"], 7e9, places=1)
        self.assertAlmostEqual(m_usd["short_term_debt"], 10e9, places=1)
        self.assertAlmostEqual(m_usd["total_debt"], 90e9, places=1)
        self.assertAlmostEqual(m_usd["marketable_securities"], 35e9, places=1)
        self.assertAlmostEqual(m_usd["total_cash_and_marketable_securities"], 65e9, places=1)
        self.assertAlmostEqual(m_usd["net_debt"], 25e9, places=1)

        # 20-F FPI (TSM in TWD): MUST tag exact reporting currency "TWD", never assume USD!
        tsm_fpi_facts = {
            "entityName": "Taiwan Semiconductor Manufacturing Co Ltd",
            "facts": {
                "ifrs-full": {
                    "DilutedEarningsLossPerShare": {
                        "units": {
                            "TWD/shares": [
                                {"form": "20-F", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-04-16", "val": 45.25}
                            ]
                        }
                    },
                    "Revenue": {
                        "units": {
                            "TWD": [
                                {"form": "20-F", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-04-16", "val": 2894e9}
                            ]
                        }
                    },
                    "ProfitLoss": {
                        "units": {
                            "TWD": [
                                {"form": "20-F", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-04-16", "val": 1173e9}
                            ]
                        }
                    },
                }
            },
        }
        m_tsm = us_fundamentals.extract_xbrl_companyfacts_metrics(tsm_fpi_facts)
        self.assertEqual(m_tsm["reporting_currency"], "TWD")
        self.assertTrue(m_tsm["is_non_usd_reporter"])
        self.assertEqual(m_tsm["xbrl_ttm_eps_currency"], "TWD")
        self.assertAlmostEqual(m_tsm["xbrl_ttm_eps"], 45.25, places=2)

        # Wired offline loader uses CompanyFacts for AAPL (USD -> PE computed) and TSM (TWD -> PE withheld!)
        offline = us_fundamentals.load_us_fundamentals_offline(
            REPO_ROOT,
            companyfacts_by_ticker={"AAPL": usd_companyfacts, "TSM": tsm_fpi_facts},
        )
        aapl = offline["records"]["AAPL"]
        self.assertAlmostEqual(aapl["xbrl_ttm_eps"], 8.2, places=4)
        self.assertIsNotNone(aapl["xbrl_ttm_pe"])
        self.assertEqual(aapl["xbrl_ttm_currency"], "USD")
        self.assertEqual(aapl["xbrl_ttm_source"], "sec_xbrl_fy_ytd_ttm:2026-09-30")

        tsm = offline["records"]["TSM"]
        self.assertAlmostEqual(tsm["xbrl_ttm_eps"], 45.25, places=2)
        self.assertEqual(tsm["xbrl_ttm_currency"], "TWD")
        self.assertEqual(tsm["reporting_currency"], "TWD")
        self.assertTrue(tsm["is_non_usd_reporter"])
        self.assertIsNone(tsm["xbrl_ttm_pe"])  # Never divide USD ADR close by TWD EPS!


class TestP0FHkCircularImportAndDateAlignment(unittest.TestCase):
    def test_direct_import_hk_fundamentals_in_fresh_interpreter_succeeds(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-c", "import scripts.providers.hk_fundamentals as m; assert hasattr(m, 'load_hk_fundamentals_offline')"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Circular import regression:\n{proc.stderr}")

    def test_close_and_returns_never_mix_dates(self) -> None:
        # Stale K-line bars ending 2026-12-01 vs official close on 2026-12-03
        bars = [
            ["2026-11-24", 350.0, 355.0, 348.0, 352.0, 1000],
            ["2026-11-25", 352.0, 356.0, 350.0, 354.0, 1000],
            ["2026-11-26", 354.0, 358.0, 351.0, 355.0, 1000],
            ["2026-11-27", 355.0, 359.0, 351.0, 352.0, 1000],
            ["2026-11-30", 356.0, 360.0, 351.0, 359.2, 1000],
            ["2026-12-01", 353.0, 354.0, 346.0, 350.0, 1000],
        ]

        # Without a verified bridge for 2026-12-02: MUST NOT attach 2026-12-01's -2.56% return to 12-03 close!
        unbridged = hk_fundamentals._align_hk_close_and_returns(
            bars, valuation_price=341.8, valuation_price_day="2026-12-03", checked={}
        )
        self.assertEqual(unbridged["close"], 341.8)
        self.assertEqual(unbridged["bar_date"], "2026-12-03")
        self.assertIsNone(unbridged["return_bar_date"])
        self.assertIsNone(unbridged["chg_1d_pct"])
        self.assertIsNone(unbridged["ret_5d_pct"])

        # With verified 2026-12-02 archive close: returns align strictly to 2026-12-03!
        bridged = hk_fundamentals._align_hk_close_and_returns(
            bars,
            valuation_price=341.8,
            valuation_price_day="2026-12-03",
            checked={"archive_date": "2026-12-02", "archive_close": 345.0, "archive_status": "同日相符"},
        )
        self.assertEqual(bridged["close"], 341.8)
        self.assertEqual(bridged["bar_date"], "2026-12-03")
        self.assertEqual(bridged["return_bar_date"], "2026-12-03")
        self.assertAlmostEqual(bridged["chg_1d_pct"], round((341.8 / 345.0 - 1.0) * 100.0, 2), places=2)
        self.assertAlmostEqual(bridged["ret_5d_pct"], round((341.8 / 355.0 - 1.0) * 100.0, 2), places=2)

        # Live offline bundle: every single stock with a return has return_bar_date == bar_date!
        live_hk = hk_fundamentals.load_hk_fundamentals_offline(REPO_ROOT)
        for tk, rec in live_hk["stocks"].items():
            if rec["chg_1d_pct"] is not None:
                self.assertEqual(rec["return_bar_date"], rec["bar_date"], tk)
        tencent = live_hk["stocks"]["00700.HK"]
        if tencent["valuation_price_day"] is not None:
            self.assertEqual(tencent["bar_date"], tencent["valuation_price_day"])
        if tencent["bar_date"] == "2026-12-03":
            self.assertAlmostEqual(tencent["chg_1d_pct"], -0.93, places=2)

        # HK holiday-aware gap check: Fri 2026-11-27 -> Tue 2026-12-01 MUST reject (Mon 11-30 was OPEN!)
        bars_fri_open_mon = [
            ["2026-11-25", 100.0, 100.0, 100.0, 100.0, 1000],
            ["2026-11-26", 101.0, 101.0, 101.0, 101.0, 1000],
            ["2026-11-27", 102.0, 102.0, 102.0, 102.0, 1000],
        ]
        open_mon_res = hk_fundamentals._align_hk_close_and_returns(
            bars_fri_open_mon,
            valuation_price=105.0,
            valuation_price_day="2026-12-01",
            checked={"archive_date": "2026-11-27", "archive_close": 102.0, "archive_status": "同日相符"},
        )
        self.assertIsNone(open_mon_res["chg_1d_pct"])
        self.assertIsNone(open_mon_res["return_bar_date"])

        # Fri 2026-10-16 -> Tue 2026-10-20 MUST allow (Mon 2026-10-19 Chung Yeung Festival was HK closed!)
        bars_fri_holiday_mon = [
            ["2026-10-15", 100.0, 100.0, 100.0, 100.0, 1000],
            ["2026-10-16", 102.0, 102.0, 102.0, 102.0, 1000],
        ]
        holiday_mon_res = hk_fundamentals._align_hk_close_and_returns(
            bars_fri_holiday_mon,
            valuation_price=104.04,
            valuation_price_day="2026-10-20",
            checked={"archive_date": "2026-10-16", "archive_close": 102.0, "archive_status": "同日相符"},
        )
        self.assertEqual(holiday_mon_res["return_bar_date"], "2026-10-20")
        self.assertAlmostEqual(holiday_mon_res["chg_1d_pct"], 2.0, places=2)


class TestP0FBocFxTextPreservation(unittest.TestCase):
    def test_boc_fx_receipt_preserves_text_and_verifies_bid_ask(self) -> None:
        observed = datetime(2026, 12, 3, 20, 49, 33, tzinfo=nep.CST)
        received = datetime(2026, 12, 3, 20, 55, 25, tzinfo=nep.CST)
        cutoff = datetime(2026, 12, 3, 21, 0, 0, tzinfo=nep.CST)

        html_slash = (
            "<table><tr><th>货币名称</th><th>现汇买入价</th><th>现钞买入价</th>"
            "<th>现汇卖出价</th><th>发布日期</th></tr>"
            "<tr><td>美元</td><td>664.80</td><td>659.10</td><td>667.60</td>"
            "<td>2026/12/03 20:49:33</td></tr></table>"
        )
        receipt = nep.build_bank_fx_receipt(html_slash.encode("utf-8"), received_at=received)
        self.assertIn("text", receipt)
        self.assertEqual(receipt["text"], html_slash)
        self.assertEqual(receipt["raw_sha256"], sha256(html_slash.encode("utf-8")).hexdigest())

        verified = nep.verified_bank_quote(receipt, cutoff)
        self.assertEqual(verified, {"bid": 6.648, "ask": 6.676, "stamp": observed.isoformat()})

        # Minimal receipt with `text` (without redundant `data`) also populates cleanly
        minimal = {k: v for k, v in receipt.items() if k != "data"}
        self.assertEqual(nep.verified_bank_quote(minimal, cutoff), verified)

        # Dropping `text` still fails strict verification
        missing_text = {k: v for k, v in receipt.items() if k != "text"}
        self.assertIsNone(nep.verified_bank_quote(missing_text, cutoff))

        # Alternate BOC header (`发布时间` + dashed timestamp) also parses cleanly
        html_alt = (
            "<table><tr><th>货币名称</th><th>现汇买入价</th><th>现汇卖出价</th><th>发布时间</th></tr>"
            "<tr><td> 美元 </td><td>665.10</td><td>667.90</td><td>2026-12-03 20:49:33</td></tr></table>"
        )
        alt_receipt = nep.build_bank_fx_receipt(html_alt, received_at=received)
        alt_verified = nep.verified_bank_quote(alt_receipt, cutoff)
        self.assertIsNotNone(alt_verified)
        self.assertAlmostEqual(alt_verified["bid"], 6.651, places=6)
        self.assertAlmostEqual(alt_verified["ask"], 6.679, places=6)
        self.assertEqual(alt_verified["stamp"], observed.isoformat())

    def test_capture_preserves_fx_text_key_and_populates_fx_checks(self) -> None:
        folder = nep.ROOT / nep.DIR
        packet = nep.read_packet(folder)
        captured = datetime.fromisoformat(packet["captured_at"]) + timedelta(minutes=2)
        displayed = captured - timedelta(minutes=1)

        boc_html = (
            "<table><tr><th>货币名称</th><th>现汇买入价</th><th>现钞买入价</th>"
            "<th>现汇卖出价</th><th>发布日期</th></tr>"
            f"<tr><td>美元</td><td>664.80</td><td>659.10</td><td>667.60</td>"
            f"<td>{displayed:%Y/%m/%d %H:%M:%S}</td></tr></table>"
        ).encode("utf-8")

        class _FixedClock(datetime):
            @classmethod
            def now(cls, zone=None):
                return captured.astimezone(zone)

        feed_by_url = {v["url"]: (k, v) for k, v in packet["feeds"].items()}

        def _fake_download(url: str) -> bytes:
            if url == nep.FX_URL:
                return boc_html
            if url in feed_by_url:
                k, src = feed_by_url[url]
                return src["text"].encode("gb18030" if k in nep.CODES else "utf-8")
            raise OSError("optional feed omitted in test")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(folder, root / nep.DIR)
            with patch.object(nep, "datetime", _FixedClock), patch.object(nep, "download", _fake_download):
                report = nep.capture(root)
            saved = nep.read_packet(root / nep.DIR)
            self.assertIn("text", saved["feeds"]["fx"])
            self.assertIsNotNone(nep.verified_bank_quote(saved["feeds"]["fx"], captured))
            fx_row = next(r for r in report["rows"] if r["id"] == "fx_deposits_wm")
            self.assertEqual(len(fx_row["checks"]), 2)


class TestP0Conv4Regressions(unittest.TestCase):
    def test_xbrl_stock_split_ttm_rescaling_and_method_b_fail_closed(self) -> None:
        # 1. Method A: 10:1 stock split (NVDA/AVGO style) between FY25 10-K and Q3 FY26 10-Q
        #    FY25 = 12.00 (pre-split), orig 9M25 = 8.00 (pre-split), restated 9M25 = 0.80 (post-split),
        #    curr 9M26 = 1.05 (post-split) -> rescaled TTM = 12.00 * 0.10 + 1.05 - 0.80 = 1.45!
        facts_split_ytd = [
            {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 12.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-01", "val": 8.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2026-11-02", "val": 0.80},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-02", "val": 1.05},
        ]
        ttm_ps, src_ps = us_fundamentals._compute_true_ttm_from_xbrl_facts(facts_split_ytd, per_share=True)
        self.assertAlmostEqual(ttm_ps, 1.45, places=4)
        self.assertEqual(src_ps, "sec_xbrl_fy_ytd_ttm:2026-09-30")

        # 2. Method B: 4Q sum with unresolvable mixed pre-/post-split quarters MUST fail closed (None, None)
        facts_mixed_4q = [
            {"form": "10-Q", "start": "2025-07-01", "end": "2025-09-30", "filed": "2025-11-01", "val": 3.8},
            {"form": "10-Q", "start": "2025-07-01", "end": "2025-09-30", "filed": "2026-11-01", "val": 0.38},
            {"form": "10-Q", "start": "2025-10-01", "end": "2025-12-31", "filed": "2026-02-01", "val": 4.0},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-03-31", "filed": "2026-05-01", "val": 4.2},
            {"form": "10-Q", "start": "2026-04-01", "end": "2026-06-30", "filed": "2026-08-01", "val": 0.45},
            {"form": "10-Q", "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-01", "val": 0.48},
        ]
        ttm_b, src_b = us_fundamentals._compute_true_ttm_from_xbrl_facts(
            facts_mixed_4q, allow_annual_fallback=False, per_share=True
        )
        self.assertIsNone(ttm_b)
        self.assertIsNone(src_b)

        # 3. 10-K footnote row overwriting dedup_all on prior YTD period must NOT break interim_map match
        facts_10k_footnote = [
            {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 10.0},
            {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-01", "val": 7.0},
            # Later 10-K quarterly footnote with identical (start, end)
            {"form": "10-K", "start": "2025-01-01", "end": "2025-09-30", "filed": "2026-02-20", "val": 7.0},
            {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-02", "val": 8.5},
        ]
        ttm_fn, _ = us_fundamentals._compute_true_ttm_from_xbrl_facts(facts_10k_footnote)
        self.assertAlmostEqual(ttm_fn, 11.5, places=4)

        # 4. PIT enforcement on end_d (even if filed is blank or missing, end_d > as_of_date is excluded)
        facts_future_end = [
            {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "", "val": 9.0},
            {"form": "10-K", "start": "2026-01-01", "end": "2026-12-31", "filed": "", "val": 99.0},
        ]
        ttm_pit, src_pit = us_fundamentals._compute_true_ttm_from_xbrl_facts(
            facts_future_end, as_of_date="2026-06-30"
        )
        self.assertAlmostEqual(ttm_pit, 9.0, places=4)
        self.assertEqual(src_pit, "sec_xbrl_annual:2025-12-31")

    def test_xbrl_non_usd_and_unknown_currency_fail_closed_and_total_debt_no_double_count(self) -> None:
        # 1. Unknown/unrecognized EPS currency must NEVER default to "USD" or compute USD PE!
        unknown_ccy_cf = {
            "entityName": "Unknown Currency Corp",
            "facts": {
                "us-gaap": {
                    "EarningsPerShareDiluted": {
                        "units": {
                            "PURE/shares": [
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-15", "val": 5.0},
                            ]
                        }
                    }
                }
            },
        }
        offline_unk = us_fundamentals.load_us_fundamentals_offline(
            REPO_ROOT, companyfacts_by_ticker={"AAPL": unknown_ccy_cf}
        )
        aapl_unk = offline_unk["records"]["AAPL"]
        self.assertAlmostEqual(aapl_unk["xbrl_ttm_eps"], 5.0, places=2)
        self.assertIsNone(aapl_unk["xbrl_ttm_currency"])
        self.assertIsNone(aapl_unk["xbrl_ttm_pe"])

        # 2. LongTermDebt already includes current maturities -> MUST NOT double-count DebtCurrent/ShortTermBorrowings
        cf_ltd_combined = {
            "entityName": "Combined Debt Corp",
            "facts": {
                "us-gaap": {
                    "LongTermDebt": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 50e9}]}},
                    "DebtCurrent": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 8e9}]}},
                    "ShortTermBorrowings": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 3e9}]}},
                }
            },
        }
        m_comb = us_fundamentals.extract_xbrl_companyfacts_metrics(cf_ltd_combined)
        self.assertEqual(m_comb["long_term_debt_tag"], "LongTermDebt")
        self.assertEqual(m_comb["short_term_debt_tag"], "DebtCurrent")
        self.assertAlmostEqual(m_comb["short_term_debt"], 8e9, places=1)
        self.assertAlmostEqual(m_comb["total_debt"], 50e9, places=1)  # NOT 58e9!

        # 3. LongTermDebtNoncurrent + DebtCurrent DOES sum cleanly (and DebtCurrent precedes ShortTermBorrowings)
        cf_ltd_noncurr = {
            "entityName": "Split Debt Corp",
            "facts": {
                "us-gaap": {
                    "LongTermDebtNoncurrent": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 42e9}]}},
                    "DebtCurrent": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 8e9}]}},
                    "ShortTermBorrowings": {"units": {"USD": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 3e9}]}},
                }
            },
        }
        m_split = us_fundamentals.extract_xbrl_companyfacts_metrics(cf_ltd_noncurr)
        self.assertEqual(m_split["long_term_debt_tag"], "LongTermDebtNoncurrent")
        self.assertEqual(m_split["short_term_debt_tag"], "DebtCurrent")
        self.assertAlmostEqual(m_split["total_debt"], 50e9, places=1)

    def test_jobless_claims_cooling_and_lower_higher_than_expected(self) -> None:
        # "降温" describes a cooling labor market, NEVER falling claims (+0.70)!
        cooling = _make_news(
            "美国初请失业金数据显示劳动力市场降温",
            region="US",
        )
        g_cool, _, _ = us_news_liquidity_engine.classify_us_news_item(cooling, DAY)
        s_cool = next(x for x in g_cool if x["node_id"] == "US_MACRO_GROWTH_LABOR")
        self.assertTrue(s_cool["vol_only"])
        self.assertNotAlmostEqual(s_cool["intensity"], 0.70, places=2)

        # "lower than expected" beats incidental "rose slightly" -> +0.70 (tighter labor)
        lower_exp = _make_news(
            "US initial jobless claims rose slightly to 210k, lower than expected 225k",
            region="US",
        )
        g_low, _, _ = us_news_liquidity_engine.classify_us_news_item(lower_exp, DAY)
        s_low = next(x for x in g_low if x["node_id"] == "US_MACRO_GROWTH_LABOR")
        self.assertFalse(s_low["vol_only"])
        self.assertAlmostEqual(s_low["intensity"], 0.70, places=2)

        # "higher than expected" -> -0.75 (weaker labor)
        higher_exp = _make_news(
            "US initial jobless claims came in higher than expected at 245k",
            region="US",
        )
        g_high, _, _ = us_news_liquidity_engine.classify_us_news_item(higher_exp, DAY)
        s_high = next(x for x in g_high if x["node_id"] == "US_MACRO_GROWTH_LABOR")
        self.assertFalse(s_high["vol_only"])
        self.assertAlmostEqual(s_high["intensity"], -0.75, places=2)

    def test_pboc_negated_rate_cut_does_not_override_net_withdrawal(self) -> None:
        for headline in (
            "央行公开市场今日净回笼 2,550 亿元，短期不急于降息",
            "央行缩量续作净回笼 1,800 亿元，打破短期降准降息预期",
            "中国人民银行逆回购净回笼 1,200 亿元，未降息且暂无降准计划",
            "央行公开市场净回笼 900 亿元，年底降息预期降温",
        ):
            with self.subTest(headline=headline):
                item = _make_news(headline, region="CN")
                g, _, _ = news_liquidity_engine.classify_single_news_item(item, DAY)
                sig = next(x for x in g if x["node_id"] == "CN_INTERBANK_LIQUIDITY")
                self.assertFalse(sig["vol_only"])
                self.assertLess(sig["intensity"], 0.0)
                self.assertAlmostEqual(sig["intensity"], -0.60, places=2)

    def test_hkex_dual_purpose_buyback_and_esop_title(self) -> None:
        # Dual-purpose Next-Day Disclosure with explicit buyback tag in title -> True
        self.assertTrue(hk_state_engine._is_hkex_next_day_buyback("翌日披露報表 - [股份購回 / 行使購股權]"))
        self.assertTrue(hk_state_engine._is_hkex_next_day_buyback("翌日披露报表 - [行使购股权 / 股份购回]"))
        self.assertTrue(
            hk_state_engine._is_hkex_next_day_buyback(
                "翌日披露報表 - [股份購回]",
                excerpt="本公司當日亦因員工行使購股權發行 5,000 股",
            )
        )
        # Negated dual-purpose disclosure -> False
        self.assertFalse(
            hk_state_engine._is_hkex_next_day_buyback(
                "翌日披露報表 - [股份購回 / 行使購股權]",
                excerpt="本日並無任何股份購回",
            )
        )
        # Pure option exercise mentioning unchanged buyback mandate -> False
        self.assertFalse(
            hk_state_engine._is_hkex_next_day_buyback("翌日披露報表 - 行使購股權（按一般性回購授權無變動）")
        )

    def test_realtime_monitor_pure_date_only_skips_reaction_tick(self) -> None:
        after_midnight = datetime(2026, 11, 25, 0, 5, tzinfo=rm.CST)
        today_midnight = datetime(2026, 11, 25, 0, 0, tzinfo=rm.CST).timestamp()
        notice = rm.NewsItem(
            source="pbc_news",
            title="中国人民银行宣布全面降准0.5个百分点",
            body="央行决定下调金融机构存款准备金率0.5个百分点。",
            published_ts=today_midnight,
            url="https://www.pbc.gov.cn/today",
            importance_flag=1,
            is_official=True,
            date_only=True,
        )
        fx_before_dt = datetime(2026, 11, 24, 23, 55, tzinfo=rm.CST)
        fx_prior = rm.QuoteTick("fx_susdcnh", "USDCNH", 7.25, 7.25, 0.0, fx_before_dt.isoformat(), "sina")
        fx_after = rm.QuoteTick("fx_susdcnh", "USDCNH", 7.18, 7.25, -0.97, after_midnight.isoformat(), "sina")
        with patch.object(rm, "_reaction_tick", side_effect=AssertionError("must skip _reaction_tick for date_only")):
            sigs = rm.classify_and_score(
                [notice],
                {"fx_susdcnh": fx_after},
                dict(rm._DEFAULT_SIGMA_15M),
                now_cst=after_midnight,
                quote_history={"fx_susdcnh": [(fx_prior, fx_before_dt.timestamp())]},
            )
        self.assertEqual(len(sigs), 1)
        self.assertEqual(sigs[0].max_z, 0.0)
        self.assertTrue(all(snap["z"] is None for snap in sigs[0].anchor_snapshots))


if __name__ == "__main__":
    unittest.main()

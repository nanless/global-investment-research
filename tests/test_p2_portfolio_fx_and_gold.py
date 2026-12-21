"""Comprehensive Phase P2-B tests: FX Accounting, Hybrid LW-5dSync Covariance,
Two-Stage Core-Reserve RMB All-Weather, Fixed ERP/FSCI/NDX-VIX, and Gold Dual-Track Gate.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
from pathlib import Path
import random
import re
import unittest
from unittest.mock import patch

from gold import entry_rules
from scripts import run_realtime_evaluation
from scripts.models_v2 import fx_accounting, macro_alloc_v2
from scripts.providers import cboe as cboe_provider
from scripts.site_builder.realtime_eval_panel import render_realtime_eval_panel


REPO_ROOT = Path(__file__).resolve().parents[1]
HISTORICAL_REPLAY_END_DATE = "2026-12-03"


def _load_real_repo_gold_and_tips(
    *,
    max_date: str = HISTORICAL_REPLAY_END_DATE,
) -> tuple[list[tuple[str, float]], dict[str, float]]:
    """Load bounded 2024-11..<=max_date daily XAU prices and 10Y TIPS real yields from repo."""
    c_latest = json.loads((REPO_ROOT / "equity/state/non_equity_commodities/latest.json").read_text(encoding="utf-8"))
    c_data = json.loads(
        (REPO_ROOT / "equity/state/non_equity_commodities" / f"{c_latest['sha256']}.json").read_text(encoding="utf-8")
    )
    xau_pairs = [(str(d), float(px)) for d, px in c_data["daily"]["cmd_XAU"]["pairs"] if str(d) <= max_date]

    r_latest = json.loads((REPO_ROOT / "equity/state/non_equity_rates/latest.json").read_text(encoding="utf-8"))
    r_data = json.loads(
        (REPO_ROOT / "equity/state/non_equity_rates/captures" / f"{r_latest['sha256']}.json").read_text(encoding="utf-8")
    )
    tips: dict[str, float] = {}
    for key, src in (r_data.get("sources") or {}).items():
        if not str(key).startswith("tips_"):
            continue
        raw_gz = REPO_ROOT / "equity/state/non_equity_rates/raw" / f"{src['sha256']}.gz"
        if not raw_gz.is_file():
            continue
        text = gzip.decompress(raw_gz.read_bytes()).decode("utf-8", errors="replace")
        for row in csv.DictReader(io.StringIO(text)):
            raw_d, val = row.get("Date", ""), row.get("10 YR", "")
            if raw_d and val:
                mm, dd, yy = raw_d.split("/")
                iso_d = f"{yy}-{int(mm):02d}-{int(dd):02d}"
                if iso_d <= max_date:
                    tips[iso_d] = float(val)
    core = json.loads((REPO_ROOT / "equity/state/klines/core.json").read_text(encoding="utf-8"))["series"]
    for bar in core["rate_DFII10"]["bars"]:
        iso_d = str(bar[0])
        if iso_d <= max_date:
            tips.setdefault(iso_d, float(bar[4]))
    return xau_pairs, tips


class TestP2FxAccounting(unittest.TestCase):
    def test_pure_usd_shock_invariance_eliminates_jpy_double_counting(self) -> None:
        # Exact W2-05 invariance: USD/CNY -5% AND USD/JPY -5% => 0.0000% JPY/CNY return
        jpy_fx = fx_accounting.cross_fx_return_to_cny(-0.05, -0.05)
        self.assertAlmostEqual(jpy_fx, 0.0, places=12)

        for local_ret in (0.0, 0.035, -0.042):
            res = fx_accounting.asset_return_in_cny(local_ret, currency="JPY", usd_cny_ret=-0.05, usd_ccy_ret=-0.05)
            self.assertAlmostEqual(res["fx_return_to_cny"], 0.0, places=12)
            self.assertAlmostEqual(res["cny_return"], local_ret, places=12)
            self.assertAlmostEqual(res["cny_log_return"], math.log(1.0 + local_ret), places=12)

        # Full cross-currency self-check across JPY, HKD, EUR (EUR/USD rises 1/0.95 - 1)
        check = fx_accounting.verify_pure_usd_shock_invariance(shock_pct=-5.0, local_return_pct=2.5)
        self.assertTrue(check["pure_usd_shock_invariant"])
        self.assertAlmostEqual(check["jpy_cny_fx_return_pct"], 0.0, places=10)
        self.assertAlmostEqual(check["hkd_cny_fx_return_pct"], 0.0, places=10)
        self.assertAlmostEqual(check["eur_cny_fx_return_pct"], 0.0, places=10)
        self.assertAlmostEqual(check["jpy_asset_cny_return_pct"], 2.5, places=10)
        self.assertAlmostEqual(check["eur_asset_cny_return_pct"], 2.5, places=10)
        # USD asset DOES drop by the exact multiplicative -5% FX shock
        self.assertAlmostEqual(check["usd_asset_cny_return_pct"], ((1.025 * 0.95) - 1.0) * 100.0, places=10)

    def test_cny_optimal_hedge_guidance_matrix_and_variance_decomposition(self) -> None:
        sgov = fx_accounting.get_cny_hedge_guidance("SGOV")
        spx = fx_accounting.get_cny_hedge_guidance("SPX")
        topix = fx_accounting.get_cny_hedge_guidance("TOPIX")
        dax = fx_accounting.get_cny_hedge_guidance("DAX")
        self.assertIsNotNone(sgov)
        self.assertAlmostEqual(sgov["empirical_fx_variance_share_pct"], 99.3, places=1)
        self.assertEqual(sgov["optimal_hedge_stance"], "avoid_unhedged_prefer_cny_cash")
        self.assertEqual(spx["optimal_hedge_stance"], "unhedged_preferred")
        self.assertEqual(topix["optimal_hedge_stance"], "unhedged_preferred")
        self.assertEqual(dax["optimal_hedge_stance"], "hedge_awareness")
        self.assertTrue(dax["hedge_recommended"])

        # Synthetic variance decomposition confirms FX dominance on SGOV-like asset vs vol-reduction on SPX-like asset
        rng = random.Random(2026)
        fx_rets = [rng.gauss(0.0, 0.003) for _ in range(120)]
        sgov_loc = [rng.gauss(0.00015, 0.0001) for _ in range(120)]
        spx_loc = [-1.8 * f + rng.gauss(0.0, 0.008) for f in fx_rets]
        dax_loc = [+1.5 * f + rng.gauss(0.0, 0.008) for f in fx_rets]

        dec_sgov = fx_accounting.decompose_cny_variance(sgov_loc, fx_rets)
        dec_spx = fx_accounting.decompose_cny_variance(spx_loc, fx_rets)
        dec_dax = fx_accounting.decompose_cny_variance(dax_loc, fx_rets)
        self.assertGreater(dec_sgov["fx_variance_share_pct"], 95.0)
        self.assertEqual(dec_sgov["empirical_hedge_stance"], "avoid_unhedged_prefer_cny_cash")
        self.assertLess(dec_spx["local_fx_corr"], -0.25)
        self.assertLess(dec_spx["cny_ann_vol_pct"], dec_spx["local_ann_vol_pct"])
        self.assertEqual(dec_spx["empirical_hedge_stance"], "unhedged_preferred")
        self.assertGreater(dec_dax["local_fx_corr"], 0.25)
        self.assertGreater(dec_dax["cny_ann_vol_pct"], dec_dax["local_ann_vol_pct"])
        self.assertEqual(dec_dax["empirical_hedge_stance"], "hedge_awareness")

    def test_fx_accounting_rejects_non_finite_nan_and_inf(self) -> None:
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    fx_accounting.cross_fx_return_to_cny(bad, 0.0)
                with self.assertRaises(ValueError):
                    fx_accounting.cross_fx_return_to_cny(0.01, bad)
                with self.assertRaises(ValueError):
                    fx_accounting.cross_fx_return_to_cny(0.01, ccy_usd_ret=bad)
                with self.assertRaises(ValueError):
                    fx_accounting.cross_fx_log_return_to_cny(bad, 0.0)
                with self.assertRaises(ValueError):
                    fx_accounting.asset_return_in_cny(bad, currency="USD", usd_cny_ret=0.01)
                with self.assertRaises(ValueError):
                    fx_accounting.asset_return_in_cny(0.01, currency="USD", usd_cny_ret=bad)
                with self.assertRaises(ValueError):
                    fx_accounting.price_series_to_cny_returns([100.0, bad], [7.2, 7.2], currency="USD")
                with self.assertRaises(ValueError):
                    fx_accounting.decompose_cny_variance([0.01, 0.02, bad, 0.01, 0.0], [0.0] * 5)


class TestP2HybridCovAndTwoStageAllocator(unittest.TestCase):
    def test_hybrid_lw_5dsync_preserves_511360_exact_1d_vol_and_is_strictly_psd(self) -> None:
        # 1. Synthetic test with exact 0.12% ann vol asset ("511360") mixed with 20% ann vol equities
        rng = random.Random(101)
        n = 150
        sigma_511360_daily = 0.0012 / math.sqrt(252.0)
        sigma_eq_daily = 0.20 / math.sqrt(252.0)
        rets = {
            "511360": [0.00006 + rng.gauss(0.0, sigma_511360_daily) for _ in range(n)],
            "511260": [0.00010 + rng.gauss(0.0, 0.0135 / math.sqrt(252.0)) for _ in range(n)],
            "511090": [0.00012 + rng.gauss(0.0, 0.045 / math.sqrt(252.0)) for _ in range(n)],
            "CN_A": [rng.gauss(0.0, sigma_eq_daily) for _ in range(n)],
            "US_SPX": [rng.gauss(0.0, 0.16 / math.sqrt(252.0)) for _ in range(n)],
        }
        info = macro_alloc_v2.hybrid_lw_5dsync_cov(rets)
        self.assertAlmostEqual(info["vif_cov"], 3.40, places=4)
        self.assertAlmostEqual(info["t_eff_cov"], (n - 5 + 1) / 3.40, places=2)
        self.assertTrue(info["is_psd"])
        self.assertGreaterEqual(info["min_corr_eigenvalue"], 1e-4)
        self.assertGreater(info["min_cov_eigenvalue"], 0.0)

        # Diagonal of cov MUST match 1d-EWMA vol exactly (0.12% range, NEVER 8-9%!)
        idx_mmf = info["names"].index("511360")
        diag_ann_vol_pct = math.sqrt(info["cov"][idx_mmf][idx_mmf] * 252.0) * 100.0
        self.assertAlmostEqual(diag_ann_vol_pct, info["vol_1d_ewma_ann_pct"]["511360"], places=4)
        self.assertLess(diag_ann_vol_pct, 0.30)  # Never inflated to 8%-9%!
        self.assertGreater(diag_ann_vol_pct, 0.05)

        # 2. Live repo etf_511360 check (must stay ~0.12%-0.20%, NEVER 8-9%)
        onsh = json.loads((REPO_ROOT / "equity/state/klines/etfs_onshore.json").read_text(encoding="utf-8"))["series"]
        core = json.loads((REPO_ROOT / "equity/state/klines/core.json").read_text(encoding="utf-8"))["series"]
        def _lr(bars: list) -> list[float]:
            cs = [float(b[4]) for b in bars]
            return [math.log(cs[i] / cs[i - 1]) for i in range(1, len(cs))]

        live_rets = {
            "511360": _lr(onsh["etf_511360"]["bars"]),
            "511260": _lr(onsh["etf_511260"]["bars"]),
            "511090": _lr(onsh["etf_511090"]["bars"]),
            "CN_A": _lr(core["idx_sh000300"]["bars"]),
            "US_SPX": _lr(core["idx_SPX"]["bars"]),
            "GOLD": _lr(core["cmd_XAU"]["bars"]),
        }
        live_info = macro_alloc_v2.hybrid_lw_5dsync_cov(live_rets)
        self.assertTrue(live_info["is_psd"])
        self.assertGreaterEqual(live_info["min_corr_eigenvalue"], 1e-4)
        idx_live = live_info["names"].index("511360")
        live_mmf_vol = math.sqrt(live_info["cov"][idx_live][idx_live] * 252.0) * 100.0
        self.assertAlmostEqual(live_mmf_vol, live_info["vol_1d_ewma_ann_pct"]["511360"], places=4)
        self.assertLess(live_mmf_vol, 0.30)

        # 3. Rank-deficient / collinear correlation matrix still projects to PSD with lambda_min >= 1e-4
        base = [rng.gauss(0.0, 0.01) for _ in range(80)]
        collinear = {
            "A": base,
            "B": [x * 1.0 for x in base],
            "C": [x * -1.0 for x in base],
            "511360": [rng.gauss(0.0, sigma_511360_daily) for _ in range(80)],
        }
        c_info = macro_alloc_v2.hybrid_lw_5dsync_cov(collinear, shrinkage=0.0)
        self.assertTrue(c_info["is_psd"])
        self.assertGreaterEqual(c_info["min_corr_eigenvalue"], 1e-4)
        self.assertLess(c_info["vol_1d_ewma_ann_pct"]["511360"], 0.30)

    def test_two_stage_core_reserve_solves_erc_traps_and_never_allocates_100pct_equities(self) -> None:
        rng = random.Random(77)
        n = 140
        market = [rng.gauss(0.0, 0.008) for _ in range(n)]
        rets = {
            "CN_A": [0.4 * m + rng.gauss(0.0, 0.010) for m in market],
            "HK_HSI": [0.5 * m + rng.gauss(0.0, 0.009) for m in market],
            "US_SPX": [0.8 * m + rng.gauss(0.0, 0.006) for m in market],
            "JP_TPX": [0.6 * m + rng.gauss(0.0, 0.009) for m in market],
            "EU_DAX": [0.7 * m + rng.gauss(0.0, 0.007) for m in market],
            "GOLD": [0.1 * m + rng.gauss(0.0, 0.011) for m in market],
            "511090": [-0.15 * m + rng.gauss(0.0, 0.045 / math.sqrt(252.0)) for m in market],
            # Ultra-low-vol safe reserves intentionally passed in -> Stage 1 MUST exclude them!
            "511260": [0.0001 + rng.gauss(0.0, 0.0135 / math.sqrt(252.0)) for _ in range(n)],
            "511360": [0.00006 + rng.gauss(0.0, 0.0012 / math.sqrt(252.0)) for _ in range(n)],
        }

        green = macro_alloc_v2.two_stage_rmb_all_weather(rets, fsci_regime="green_normal_diversification", gold_locked=False)
        amber = macro_alloc_v2.two_stage_rmb_all_weather(rets, fsci_regime="amber_elevated_stress", gold_locked=False)
        red = macro_alloc_v2.two_stage_rmb_all_weather(rets, fsci_regime="red_crisis_defense", gold_locked=True)

        # Stage 1 strictly excludes 511360 & 511260 (ZERO >80% ERC monopoly trap!)
        s1_w = green["stage1_risky_sleeve"]["weights"]
        self.assertNotIn("511360", s1_w)
        self.assertNotIn("511260", s1_w)
        self.assertEqual(set(green["stage1_risky_sleeve"]["excluded_safe_reserve_keys"]), {"511260", "511360"})
        # 30Y CGB 511090 capped <= 35%, Gold capped <= 15%
        self.assertLessEqual(s1_w["511090"], 0.3501)
        self.assertLessEqual(s1_w["GOLD"], 0.1501)
        # Stage 1 vol in balanced ~6%-10% range
        s1_vol = green["stage1_risky_sleeve"]["sleeve_ann_vol_pct"]
        self.assertGreater(s1_vol, 5.0)
        self.assertLess(s1_vol, 11.0)

        # Stage 2 FSCI volatility targeting with P0-6 regime bounds:
        # alpha_risky = clip((sigma_tgt / sigma_s1) * m_FSCI, alpha_min, min(0.85, m_FSCI))
        self.assertAlmostEqual(green["alpha_risky"], max(0.15, min(0.85, (6.0 / s1_vol) * 1.00)), places=2)
        self.assertAlmostEqual(amber["alpha_risky"], max(0.15, min(0.75, (6.0 / s1_vol) * 0.75)), places=2)
        self.assertGreater(green["alpha_risky"], amber["alpha_risky"])
        self.assertGreater(amber["alpha_risky"], red["alpha_risky"])
        self.assertLess(green["safe_reserve_weight"], amber["safe_reserve_weight"])
        self.assertLess(amber["safe_reserve_weight"], red["safe_reserve_weight"])

        # Red-light + Gold locked: GOLD strictly 0.0, NEVER 100% equities, healthy bonds+cash!
        self.assertEqual(red["weights"]["GOLD"], 0.0)
        self.assertAlmostEqual(sum(red["weights"].values()), 1.0, places=3)
        self.assertLess(red["total_equity_weight"], 0.50)
        self.assertGreater(red["total_bond_cash_weight"], 0.50)

        # Even if ONLY equities + gold are passed (no 511090), Stage 2 STILL allocates Safe Reserve (NEVER 100% equities!)
        eq_only = {k: rets[k] for k in ("CN_A", "HK_HSI", "US_SPX", "GOLD")}
        res_eq_only = macro_alloc_v2.two_stage_rmb_all_weather(eq_only, fsci_regime="green_normal_diversification", gold_locked=True)
        self.assertEqual(res_eq_only["weights"]["GOLD"], 0.0)
        self.assertLess(res_eq_only["total_equity_weight"], 0.75)
        self.assertGreater(res_eq_only["safe_reserve_weight"], 0.25)
        self.assertAlmostEqual(sum(res_eq_only["weights"].values()), 1.0, places=3)

    def test_p0_6_regime_caps_no_crisis_100pct_no_cash_trap_and_cap_preservation(self) -> None:
        rng = random.Random(303)
        n = 120

        # 1. Ultra-low Stage 1 volatility (~2% ann): RED crisis MUST STILL cap risky sleeve <= 0.50!
        #    Amber <= 0.75, Green <= 0.85 (NEVER 100% risky in crisis!)
        low_vol_rets = {
            "CN_A": [rng.gauss(0.0, 0.02 / math.sqrt(252.0)) for _ in range(n)],
            "US_SPX": [rng.gauss(0.0, 0.02 / math.sqrt(252.0)) for _ in range(n)],
            "GOLD": [rng.gauss(0.0, 0.02 / math.sqrt(252.0)) for _ in range(n)],
        }
        lv_green = macro_alloc_v2.two_stage_rmb_all_weather(low_vol_rets, fsci_regime="green_normal_diversification")
        lv_amber = macro_alloc_v2.two_stage_rmb_all_weather(low_vol_rets, fsci_regime="amber_elevated_stress")
        lv_red = macro_alloc_v2.two_stage_rmb_all_weather(low_vol_rets, fsci_regime="red_crisis_defense")
        self.assertLessEqual(lv_green["alpha_risky"], 0.8501)
        self.assertGreaterEqual(lv_green["safe_reserve_weight"], 0.1499)
        self.assertLessEqual(lv_amber["alpha_risky"], 0.7501)
        self.assertGreaterEqual(lv_amber["safe_reserve_weight"], 0.2499)
        self.assertLessEqual(lv_red["alpha_risky"], 0.5001)
        self.assertGreaterEqual(lv_red["safe_reserve_weight"], 0.4999)

        # 2. Extreme high Stage 1 volatility (~95% ann): alpha_min prevents >90% cash-trap!
        extreme_vol_rets = {
            "CN_A": [rng.gauss(0.0, 0.95 / math.sqrt(252.0)) for _ in range(n)],
            "US_SPX": [rng.gauss(0.0, 0.95 / math.sqrt(252.0)) for _ in range(n)],
        }
        hv_green = macro_alloc_v2.two_stage_rmb_all_weather(extreme_vol_rets, fsci_regime="green_normal_diversification")
        hv_amber = macro_alloc_v2.two_stage_rmb_all_weather(extreme_vol_rets, fsci_regime="amber_elevated_stress")
        hv_red = macro_alloc_v2.two_stage_rmb_all_weather(extreme_vol_rets, fsci_regime="red_crisis_defense")
        self.assertGreaterEqual(hv_green["alpha_risky"], 0.1499)
        self.assertLessEqual(hv_green["safe_reserve_weight"], 0.8501)
        self.assertGreaterEqual(hv_amber["alpha_risky"], 0.1499)
        self.assertLessEqual(hv_amber["safe_reserve_weight"], 0.8501)
        self.assertGreaterEqual(hv_red["alpha_risky"], 0.0999)
        self.assertLessEqual(hv_red["safe_reserve_weight"], 0.9001)

        # 3. Over-constrained Stage 1 caps (cn_30y_cgb <= 0.35 + gold <= 0.15 => s1_sum == 0.50):
        #    Unallocated weight MUST route to Stage 2 safe reserves, NEVER dumped onto capped cn_30y_cgb!
        capped_only = {
            "cn_30y_cgb": [rng.gauss(0.0, 0.04 / math.sqrt(252.0)) for _ in range(n)],
            "gold": [rng.gauss(0.0, 0.12 / math.sqrt(252.0)) for _ in range(n)],
        }
        res_capped = macro_alloc_v2.two_stage_rmb_all_weather(
            capped_only, fsci_regime="green_normal_diversification", gold_locked=False
        )
        self.assertLessEqual(res_capped["weights"]["cn_30y_cgb"], 0.3501)
        self.assertLessEqual(res_capped["weights"]["gold"], 0.1501)
        self.assertGreaterEqual(res_capped["safe_reserve_weight"], 0.57)
        self.assertAlmostEqual(sum(res_capped["weights"].values()), 1.0, places=4)

    def test_p1_7_spinu_quadratic_erc_converges_with_negative_correlation_hedges(self) -> None:
        # 1. Strongly negatively correlated 2-asset hedge (corr = -0.85): exact 50%/50% risk contributions
        cov2 = [[0.04, -0.017], [-0.017, 0.01]]
        w2 = macro_alloc_v2._solve_capped_erc(["equity", "hedge"], cov2, [0, 1], {})
        self.assertAlmostEqual(sum(w2), 1.0, places=6)
        sw2 = [sum(cov2[i][j] * w2[j] for j in range(2)) for i in range(2)]
        pv2 = sum(w2[i] * sw2[i] for i in range(2))
        rc2 = [w2[i] * sw2[i] / pv2 for i in range(2)]
        self.assertAlmostEqual(rc2[0], 0.5, places=4)
        self.assertAlmostEqual(rc2[1], 0.5, places=4)

        # 2. 3-asset negative correlation hedge: exact 1/3 each
        cov3 = [
            [0.04, 0.02, -0.015],
            [0.02, 0.0324, -0.014],
            [-0.015, -0.014, 0.01],
        ]
        w3 = macro_alloc_v2._solve_capped_erc(["eq1", "eq2", "hedge"], cov3, [0, 1, 2], {})
        sw3 = [sum(cov3[i][j] * w3[j] for j in range(3)) for i in range(3)]
        pv3 = sum(w3[i] * sw3[i] for i in range(3))
        rc3 = [w3[i] * sw3[i] / pv3 for i in range(3)]
        for rci in rc3:
            self.assertAlmostEqual(rci, 1.0 / 3.0, places=4)

        # 3. Capped negative-correlation hedge (bond <= 0.35, gold <= 0.15): caps respected, uncapped equal RC
        cov4 = [
            [0.04, 0.0252, 0.003, -0.0054],
            [0.0252, 0.0324, 0.0027, -0.00486],
            [0.003, 0.0027, 0.0225, 0.0],
            [-0.0054, -0.00486, 0.0, 0.002025],
        ]
        w4 = macro_alloc_v2._solve_capped_erc(
            ["eq1", "eq2", "gold", "bond"], cov4, [0, 1, 2, 3], {"gold": 0.15, "bond": 0.35}
        )
        self.assertAlmostEqual(sum(w4), 1.0, places=6)
        self.assertLessEqual(w4[2], 0.150001)
        self.assertLessEqual(w4[3], 0.350001)
        sw4 = [sum(cov4[i][j] * w4[j] for j in range(4)) for i in range(4)]
        pv4 = sum(w4[i] * sw4[i] for i in range(4))
        rc4 = [w4[i] * sw4[i] / pv4 for i in range(4)]
        self.assertAlmostEqual(rc4[0], rc4[1], places=4)

    def test_p2_4_hybrid_cov_excludes_zero_vol_constant_series_from_rho_bar(self) -> None:
        rng = random.Random(404)
        n = 100
        common = [rng.gauss(0.0, 0.01) for _ in range(n)]
        a = [0.8 * x + rng.gauss(0.0, 0.004) for x in common]
        b = [0.8 * x + rng.gauss(0.0, 0.004) for x in common]
        base_only = macro_alloc_v2.hybrid_lw_5dsync_cov({"A": a, "B": b})
        with_const = macro_alloc_v2.hybrid_lw_5dsync_cov({"A": a, "B": b, "CONST": [0.0001] * n})
        # Zero-vol constant series MUST NOT dilute rho_bar!
        self.assertAlmostEqual(with_const["rho_bar"], base_only["rho_bar"], places=4)
        self.assertTrue(with_const["is_psd"])
        idx_c = with_const["names"].index("CONST")
        for j in range(len(with_const["names"])):
            expected = 1.0 if j == idx_c else 0.0
            self.assertAlmostEqual(with_const["corr_shrunk"][idx_c][j], expected, places=10)
            self.assertAlmostEqual(with_const["corr_shrunk"][j][idx_c], expected, places=10)


class TestP2ErpFsciAndLiveEval(unittest.TestCase):
    def test_erp_eliminates_buyback_double_counting(self) -> None:
        erp_zero = macro_alloc_v2.compute_real_erp(
            pe_ttm=22.0, nominal_10y_pct=4.4, breakeven_inflation_pct=2.3, buyback_yield_pct=0.0
        )
        erp_with_bb = macro_alloc_v2.compute_real_erp(
            pe_ttm=22.0, nominal_10y_pct=4.4, breakeven_inflation_pct=2.3, buyback_yield_pct=1.8
        )
        expected_real_erp = round(100.0 / 22.0 - (4.4 - 2.3), 3)
        self.assertEqual(erp_zero["real_erp_pct"], expected_real_erp)
        # Adding buyback_yield_pct MUST NOT change real_erp_pct, erp_pct, or total_return_real_erp_pct!
        self.assertEqual(erp_with_bb["erp_pct"], expected_real_erp)
        self.assertEqual(erp_with_bb["real_erp_pct"], expected_real_erp)
        self.assertEqual(erp_with_bb["total_return_real_erp_pct"], expected_real_erp)
        self.assertTrue(erp_with_bb["buyback_double_count_eliminated"])
        self.assertEqual(erp_with_bb["buyback_yield_pct"], 1.8)
        self.assertIn("1.80%", erp_with_bb["buyback_yield_note"])
        self.assertIn("不再叠加", erp_with_bb["buyback_yield_note"])

    def test_fsci_detects_stock_bond_fire_regime_and_11_spdr_corr(self) -> None:
        # Positive 120d SPX<->TLT correlation triggers Stock-Bond Fire regime!
        fire = macro_alloc_v2.compute_fsci_7factor(
            vix=18.5, move=95.0, hy_oas_pct=3.6, sofr_iorb_bp=9.0,
            usdjpy_3d_pct=-0.2, eq_bond_corr_120d=0.18, spdr_11_corr_20d=0.55,
        )
        self.assertTrue(fire["stock_bond_fire_regime"])
        self.assertTrue(fire["bond_hedge_impaired"])
        self.assertEqual(fire["stock_bond_corr_basis"], "120d_spx_tlt")
        self.assertGreater(fire["components"]["stock_bond_corr_breakdown"], 0.0)
        self.assertAlmostEqual(fire["spdr_11_corr_20d"], 0.55, places=4)
        self.assertEqual(fire["equity_dispersion_regime"], "elevated_sector_comovement")

        # Negative 120d SPX<->TLT correlation => normal hedge regime (not Fire)
        calm = macro_alloc_v2.compute_fsci_7factor(
            vix=16.0, move=85.0, hy_oas_pct=3.1, sofr_iorb_bp=2.0,
            usdjpy_3d_pct=0.5, eq_bond_corr_120d=-0.30, spdr_11_corr_20d=0.30,
        )
        self.assertFalse(calm["stock_bond_fire_regime"])
        self.assertFalse(calm["bond_hedge_impaired"])
        self.assertEqual(calm["components"]["stock_bond_corr_breakdown"], 0.0)
        self.assertEqual(calm["equity_dispersion_regime"], "normal_sector_dispersion")

    def test_spdr_11_realized_corr_delegates_to_cboe_provider(self) -> None:
        rng = random.Random(505)
        mkt = [rng.gauss(0.0, 0.01) for _ in range(30)]
        sec_prefixed = {
            f"etf_{code}": [0.7 * m + rng.gauss(0.0, 0.006) for m in mkt]
            for code in cboe_provider.SPDR_11_SECTORS
        }
        sec_plain = {code: sec_prefixed[f"etf_{code}"] for code in cboe_provider.SPDR_11_SECTORS}
        with patch.object(
            cboe_provider,
            "compute_spdr11_realized_correlation",
            wraps=cboe_provider.compute_spdr11_realized_correlation,
        ) as spy:
            res_pref = macro_alloc_v2.compute_spdr_11_realized_corr(sec_prefixed, window=20)
            res_plain = macro_alloc_v2.compute_spdr_11_realized_corr(sec_plain, window=20)
        self.assertEqual(spy.call_count, 2)
        self.assertEqual(res_pref["num_sectors"], 11)
        self.assertEqual(res_pref["num_pairs"], 55)
        self.assertEqual(res_pref["correlation"], res_plain["correlation"])

    def test_ndx_never_receives_spx_vix_overlay_deterministic(self) -> None:
        from datetime import date, timedelta
        start = date(2026, 3, 2)
        bars = []
        d = start
        px = 100.0
        while len(bars) < 130:
            if d.weekday() < 5:
                px *= 1.0 + (0.008 if len(bars) % 3 == 0 else -0.005)
                bars.append([d.isoformat(), round(px * 0.998, 3), round(px * 1.007, 3), round(px * 0.992, 3), round(px, 3), 1000])
            d += timedelta(days=1)
        synthetic = {
            "idx_SPX": {"bars": bars},
            "idx_NDX": {"bars": bars},
        }
        cones_no_vxn, _, _ = run_realtime_evaluation._estimate_risk_cones(synthetic, vix_close=22.5, vxn_close=None)
        self.assertIsNotNone(cones_no_vxn["5d"]["us_sp500"]["live_overlay"])
        self.assertEqual(cones_no_vxn["5d"]["us_sp500"]["live_overlay"]["implied_vol_ann_pct"], 22.5)
        self.assertIsNone(cones_no_vxn["5d"]["us_ndx"]["live_overlay"])
        self.assertIsNone(cones_no_vxn["20d"]["us_ndx"]["live_overlay"])

        cones_with_vxn, _, _ = run_realtime_evaluation._estimate_risk_cones(synthetic, vix_close=22.5, vxn_close=29.4)
        self.assertEqual(cones_with_vxn["5d"]["us_ndx"]["live_overlay"]["implied_vol_ann_pct"], 29.4)

    def test_live_realtime_evaluation_structural_invariants_and_vix_cone(self) -> None:
        report = run_realtime_evaluation.run_evaluation(
            REPO_ROOT,
            include_ashare_panoramic=False,
            include_global_all_assets=False,
            include_backtest=False,
        )
        gold_snap = json.loads((REPO_ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))

        # 1. NDX must NEVER receive SPX VIX overlay (only explicit VXN when observed in snapshot)
        has_vxn = (gold_snap.get("vxn_close") is not None) or (gold_snap.get("vxn") is not None)
        if not has_vxn:
            self.assertIsNone(report["risk_cones_5d"]["us_ndx"].get("live_overlay"))
            self.assertIsNone(report["risk_cones_20d"]["us_ndx"].get("live_overlay"))
        if gold_snap.get("vix_close") is not None:
            self.assertIsNotNone(report["risk_cones_5d"]["us_sp500"].get("live_overlay"))

        # 2. Genuine 120d SPX<->TLT wiring & consistency (no hardcoded live sign shackle)
        sb = report["pair_windows"]["stock_bond"]
        self.assertEqual(sb["series"], ["idx_SPX", "etf_TLT"])
        self.assertFalse(sb["negative_yield_change_proxy"])
        self.assertEqual(sb["samples"], 120)
        self.assertIsInstance(sb["correlation"], float)
        self.assertEqual(report["fsci_7factor"]["stock_bond_corr_basis"], "120d_spx_tlt")
        self.assertEqual(report["fsci_7factor"]["stock_bond_fire_regime"], sb["correlation"] > 0.0)

        spdr = report["pair_windows"]["spdr_11_sector_corr"]
        self.assertEqual(spdr["num_sectors"], 11)
        self.assertEqual(spdr["num_pairs"], 55)
        self.assertIsNotNone(spdr["correlation"])
        self.assertAlmostEqual(report["fsci_7factor"]["spdr_11_corr_20d"], spdr["correlation"], places=4)

        # 3. Two-Stage Core-Reserve RMB All-Weather structural invariants (no live weight shackles)
        alloc = report["risk_parity_equity_gold_sleeve"]
        self.assertEqual(alloc["allocator_mode"], "two_stage_rmb_all_weather")
        if report["gold_locked"]:
            self.assertEqual(alloc["weights"]["gold"], 0.0)
        else:
            self.assertLessEqual(alloc["weights"]["gold"], 0.1501)
        self.assertLessEqual(alloc["alpha_risky"], min(0.85, alloc["fsci_multiplier"]) + 1e-4)
        self.assertGreaterEqual(alloc["safe_reserve_weight"], max(0.15, 1.0 - alloc["fsci_multiplier"]) - 1e-4)
        self.assertAlmostEqual(sum(alloc["weights"].values()), 1.0, places=3)
        self.assertNotIn("cn_mmf_511360", alloc["stage1_risky_sleeve"]["weights"])
        self.assertNotIn("cn_10y_cgb_511260", alloc["stage1_risky_sleeve"]["weights"])

        # 4. VIX Log-OU diagnostic cone wired cleanly
        vix_cone = report.get("vix_risk_cone")
        self.assertIsNotNone(vix_cone)
        self.assertEqual(vix_cone["model"], "vix_log_ou_pos_vov")
        self.assertEqual(vix_cone["status"], "ok")
        self.assertEqual(vix_cone["leverage_sign"], "positive_vov_leverage")
        self.assertIn("p50", vix_cone["cone_vix_level"])

    def test_realtime_eval_panel_renders_all_9_sleeves_and_consistent_fsci_crps_copy(self) -> None:
        report = run_realtime_evaluation.run_evaluation(
            REPO_ROOT,
            include_ashare_panoramic=False,
            include_global_all_assets=False,
            include_backtest=False,
        )
        html_full = render_realtime_eval_panel(report, compact=False)

        # 1. All 9 RMB All-Weather sleeves rendered across Stage 1 + Stage 2 summing cleanly to 100.0%
        for expected_label in (
            "A股", "港股", "美股", "日本", "欧洲", "黄金",
            "30年国债(511090)", "10年国债(511260)", "短融/货基安全垫(511360)",
        ):
            self.assertIn(expected_label, html_full)
        self.assertIn('data-rp-stage="stage1"', html_full)
        self.assertIn('data-rp-stage="stage2"', html_full)
        pills = re.findall(
            r'data-rp-sleeve="([^"]+)"><span class="rt-rp-name">[^<]+</span><strong class="rt-rp-val">([0-9.]+)%',
            html_full,
        )
        self.assertEqual(len(pills), 9)
        displayed_sum = sum(float(pct) for _, pct in pills)
        self.assertAlmostEqual(displayed_sum, 100.0, places=1)
        self.assertIn("权重合计 <strong>100.0%</strong>", html_full)

        # 2. Accurate 120d TLT title, footnote, and _input_proof source label (NO contradictory yield-proxy text!)
        self.assertIn("美股与长期美债 ETF (TLT) 120 日相关性", html_full)
        self.assertIn("基于 120 个交易日 SPX 与 TLT 真实收盘价收益计算", html_full)
        self.assertIn("离岸 ETF K 线（TLT）", html_full)
        self.assertNotIn("用收益率对数变化的相反数近似债价变化", html_full)

        # 3. Dynamic continuous CRPS scoring version (NEVER hardcoded equal-pinball-7-v2!)
        self.assertIn("continuous-pwl-exp-tail-v3", html_full)
        self.assertNotIn("equal-pinball-7-v2", html_full)

        # 4. Yield-proxy wording appears ONLY when negative_yield_change_proxy is True
        proxy_html = render_realtime_eval_panel({
            "fsci_7factor": {"eq_bond_corr_20d": 0.22, "bond_hedge_impaired": True},
            "pair_windows": {
                "stock_bond": {
                    "start_date": "2026-06-01",
                    "end_date": "2026-12-01",
                    "samples": 120,
                    "negative_yield_change_proxy": True,
                }
            },
        })
        self.assertIn("美股与十年美债收益率反向变动", proxy_html)
        self.assertIn("用收益率对数变化的相反数近似债价变化", proxy_html)
        # Weak positive correlation (0 < 0.22 < 0.35) MUST render AMBER chip-warn, NOT RED chip-danger!
        self.assertIn('<span class="status-chip chip-warn">股债弱正相关</span>', proxy_html)
        self.assertNotIn('<span class="status-chip chip-danger">股债弱正相关</span>', proxy_html)

        # Strong positive correlation (>= 0.35) reserves RED chip-danger
        fire_html = render_realtime_eval_panel({
            "fsci_7factor": {"eq_bond_corr_20d": 0.45, "bond_hedge_impaired": True},
            "pair_windows": {"stock_bond": {"negative_yield_change_proxy": False}},
        })
        self.assertIn('<span class="status-chip chip-danger">股债正相关，对冲可能减弱</span>', fire_html)


class TestP2GoldDualTrackDynamicGate(unittest.TestCase):
    def test_exact_formula_and_turning_point_rescue(self) -> None:
        # Low vol (10%), positive trend (1.0), low DFII10 PIT (0.50) => full 7% + 8% = 15%
        full = entry_rules.evaluate_gold_dual_track(
            realized_vol_20d_ann_pct=10.0, gvz_ann_pct=12.0, tsmom_60_120=1.0,
            dfii10_pit_percentile=0.50, dfii10_delta_60d_bp=0.0,
        )
        self.assertTrue(full["dual_track_enabled"])
        self.assertAlmostEqual(full["vol_scale"], 1.0, places=6)
        self.assertAlmostEqual(full["track_a_pct"], 7.0, places=4)
        self.assertAlmostEqual(full["track_b_pct"], 8.0, places=4)
        self.assertAlmostEqual(full["total_gold_cap_pct"], 15.0, places=4)
        self.assertTrue(full["tactical_buy_allowed"])

        # High GVZ dominates lower realized vol: max(15%, 30%) = 30% => s_v = 0.5
        gvz_dom = entry_rules.evaluate_gold_dual_track(
            realized_vol_20d_ann_pct=15.0, gvz_ann_pct=30.0, tsmom_60_120=1.0,
            dfii10_pit_percentile=0.98, dfii10_delta_60d_bp=-30.0,
        )
        self.assertAlmostEqual(gvz_dom["vol_scale"], 0.5, places=6)
        self.assertAlmostEqual(gvz_dom["track_a_pct"], 3.5, places=4)
        # Even at 98th PIT percentile, Delta_60 <= -25bp turning-point rescue unlocks 0.5 macro factor!
        self.assertTrue(gvz_dom["delta60_rescue_triggered"])
        self.assertAlmostEqual(gvz_dom["macro_factor"], 0.5, places=6)
        self.assertAlmostEqual(gvz_dom["track_b_pct"], 8.0 * 0.5 * 1.0 * 0.5, places=4)

        # Legacy 4-gate API remains 100% backward compatible
        self.assertIs(entry_rules.rules_for_edition("2026-12-03_1800"), entry_rules.CURRENT_RULES)
        self.assertIs(entry_rules.rules_for_edition("2026-11-30_1800"), entry_rules.LEGACY_RULES)

    def test_p1_5_constant_dfii10_mid_rank_and_non_finite_fail_closed(self) -> None:
        # 1. Constant DFII10 MUST evaluate to mid-rank 0.50 (NOT 1.0 shutting off Track B!)
        const_stats = entry_rules.compute_dfii10_pit_stats([2.15] * 120)
        self.assertAlmostEqual(const_stats["dfii10_pit_percentile"], 0.50, places=6)
        const_gate = entry_rules.evaluate_gold_dual_track(
            realized_vol_20d_ann_pct=10.0,
            tsmom_60_120=1.0,
            dfii10_history_lag1=[2.15] * 120,
        )
        self.assertEqual(const_gate["status"], "ok")
        self.assertAlmostEqual(const_gate["dfii10_pit_percentile"], 0.50, places=6)
        self.assertAlmostEqual(const_gate["track_b_pct"], 8.0, places=4)
        self.assertTrue(const_gate["tactical_buy_allowed"])

        # 2. ANY NaN / +/-Inf input MUST fail CLOSED (0.0% cap, status="invalid_non_finite_input"), NEVER fail-open 15%!
        base_kwargs = dict(
            realized_vol_20d_ann_pct=10.0,
            gvz_ann_pct=12.0,
            tsmom_60_120=1.0,
            dfii10_pit_percentile=0.50,
            dfii10_delta_60d_bp=0.0,
        )
        for field in (
            "realized_vol_20d_ann_pct",
            "gvz_ann_pct",
            "tsmom_60_120",
            "dfii10_pit_percentile",
            "dfii10_delta_60d_bp",
        ):
            for bad in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(field=field, bad=bad):
                    kw = dict(base_kwargs)
                    kw[field] = bad
                    res = entry_rules.evaluate_gold_dual_track(**kw)
                    self.assertEqual(res["status"], "invalid_non_finite_input")
                    self.assertEqual(res["total_gold_cap_pct"], 0.0)
                    self.assertEqual(res["track_a_pct"], 0.0)
                    self.assertEqual(res["track_b_pct"], 0.0)
                    self.assertFalse(res["strategic_base_active"])
                    self.assertFalse(res["tactical_buy_allowed"])

        # Non-finite gold_prices or dfii10_history_lag1 also fail closed
        bad_prices = [2500.0 + i for i in range(25)]
        bad_prices[-1] = float("nan")
        res_px = entry_rules.evaluate_gold_dual_track(gold_prices=bad_prices, dfii10_pit_percentile=0.5)
        self.assertEqual(res_px["status"], "invalid_non_finite_input")
        self.assertEqual(res_px["total_gold_cap_pct"], 0.0)

    def test_p1_6_live_gold_dual_track_strict_lag1_dfii10_and_fallback(self) -> None:
        xau_bars = [[f"2026-01-{i + 1:02d}", 2500 + i, 2510 + i, 2495 + i, 2500.0 + 3.0 * i, 100] for i in range(30)]

        # 1. Single DFII10 bar (len < 2): dfii_lag1 MUST be empty (NEVER unlagged!)
        one_bar_core = {"cmd_XAU": {"bars": xau_bars}, "rate_DFII10": {"bars": [["2026-01-30", 2.0, 2.0, 2.0, 2.0, 0]]}}
        res_one = run_realtime_evaluation._evaluate_gold_dual_track_live(one_bar_core, {})
        self.assertIsNotNone(res_one)
        self.assertIsNone(res_one["dfii10_lag1_pct"])
        self.assertIsNone(res_one["dfii10_pit_percentile"])

        # 2. Short DFII10 history (< 60 lagged obs): snapshot pit_override IS used as fallback
        short_dfii = [[f"2026-01-{i + 1:02d}", 2.0, 2.0, 2.0, 1.5 + 0.02 * i, 0] for i in range(20)]
        res_short = run_realtime_evaluation._evaluate_gold_dual_track_live(
            {"cmd_XAU": {"bars": xau_bars}, "rate_DFII10": {"bars": short_dfii}},
            {"dfii10_percentile_20y": 40.0},
        )
        self.assertAlmostEqual(res_short["dfii10_pit_percentile"], 0.40, places=4)
        self.assertAlmostEqual(res_short["dfii10_lag1_pct"], short_dfii[-2][4], places=4)

        # 3. Full lagged DFII10 history (>= 60 lagged obs): strictly uses lag-1 PIT percentile, IGNORES static override!
        long_dfii = [[f"2025-{(i // 20) + 1:02d}-{(i % 20) + 1:02d}", 2.0, 2.0, 2.0, 2.0, 0] for i in range(70)]
        long_dfii[-1][4] = 9.99  # Unlagged today spike MUST NOT enter lag-1 history!
        res_long = run_realtime_evaluation._evaluate_gold_dual_track_live(
            {"cmd_XAU": {"bars": xau_bars}, "rate_DFII10": {"bars": long_dfii}},
            {"dfii10_percentile_20y": 99.0},
        )
        self.assertAlmostEqual(res_long["dfii10_lag1_pct"], 2.0, places=4)
        self.assertAlmostEqual(res_long["dfii10_pit_percentile"], 0.50, places=4)

    def test_real_repo_2025_2026_blowoff_bottom_and_20pct_perturbation_invariance(self) -> None:
        xau_pairs, tips_map = _load_real_repo_gold_and_tips()
        tips_dates = sorted(tips_map)
        prices_all = [px for _, px in xau_pairs]
        dates_all = [d for d, _ in xau_pairs]

        def run_path(**param_overrides: float | int) -> tuple[dict[str, dict], float, float]:
            fast = int(param_overrides.get("tsmom_fast_days", entry_rules.DUAL_TRACK_TSMOM_FAST_DAYS))
            slow = int(param_overrides.get("tsmom_slow_days", entry_rules.DUAL_TRACK_TSMOM_SLOW_DAYS))
            start_idx = max(slow, 120)
            by_date: dict[str, dict] = {}
            daily_rows: list[tuple[float, float]] = []
            for i in range(start_idx, len(xau_pairs)):
                d = dates_all[i]
                if d < "2025-09-01" or d > HISTORICAL_REPLAY_END_DATE:
                    continue
                hist_tips = [tips_map[td] for td in tips_dates if td < d]
                verdict = entry_rules.evaluate_gold_dual_track(
                    gold_prices=prices_all[: i + 1],
                    dfii10_history_lag1=hist_tips,
                    **param_overrides,
                )
                by_date[d] = verdict
                daily_rows.append((prices_all[i], verdict["total_gold_cap_pct"] / 100.0))

            # Strictly causal 1-day-lagged walk-forward returns
            port_rets = [
                daily_rows[k - 1][1] * math.log(daily_rows[k][0] / daily_rows[k - 1][0])
                for k in range(1, len(daily_rows))
            ]
            mean_r = sum(port_rets) / len(port_rets)
            std_r = math.sqrt(sum((r - mean_r) ** 2 for r in port_rets) / max(1, len(port_rets) - 1))
            sharpe = (mean_r / std_r) * math.sqrt(252.0) if std_r > 0 else 0.0
            cum = peak = mdd = 0.0
            for r in port_rets:
                cum += r
                peak = max(peak, cum)
                mdd = min(mdd, cum - peak)
            return by_date, sharpe, (math.exp(mdd) - 1.0) * 100.0

        base_map, base_sharpe, base_mdd = run_path()
        self.assertGreaterEqual(len(base_map), 300)

        # 1. Sep 2025 calm rally: full strategic + tactical
        sep = base_map["2025-09-15"]
        self.assertAlmostEqual(sep["track_a_pct"], 7.0, places=2)
        self.assertGreater(sep["track_b_pct"], 7.0)
        self.assertTrue(sep["tactical_buy_allowed"])

        # 2. Feb 2026 ~57% vol blow-off: shrinks automatically by >70% vs 15% cap!
        feb = base_map["2026-02-23"]
        self.assertGreater(feb["realized_vol_20d_ann_pct"], 50.0)
        self.assertLess(feb["vol_scale"], 0.30)
        self.assertLess(feb["total_gold_cap_pct"], 4.5)

        # 3. Nov 2026 bottom: unlocks strategic base Track A > 0 while Track B == 0!
        nov = base_map["2026-11-20"]
        self.assertGreater(nov["track_a_pct"], 2.5)
        self.assertEqual(nov["track_b_pct"], 0.0)
        self.assertFalse(nov["tactical_buy_allowed"])
        self.assertAlmostEqual(nov["total_gold_cap_pct"], nov["track_a_pct"], places=4)

        # 4. +/-20% parameter perturbation invariance across ALL parameters: zero cliff collapse!
        self.assertGreater(base_sharpe, 0.70)
        self.assertGreater(base_mdd, -4.5)
        perturbations = (
            ("sigma_tgt -20%", {"sigma_target_ann_pct": 12.0}),
            ("sigma_tgt +20%", {"sigma_target_ann_pct": 18.0}),
            ("tsmom -20%", {"tsmom_fast_days": 48, "tsmom_slow_days": 96}),
            ("tsmom +20%", {"tsmom_fast_days": 72, "tsmom_slow_days": 144}),
            ("pit_band -20%", {"dfii10_pit_band": 0.20}),
            ("pit_band +20%", {"dfii10_pit_band": 0.30}),
            ("delta60 -20%", {"delta60_bp_threshold": -20.0}),
            ("delta60 +20%", {"delta60_bp_threshold": -30.0}),
            ("pit_upper -20%", {"dfii10_pit_upper": 0.72}),
            ("pit_upper +11% (cap 1.0)", {"dfii10_pit_upper": 1.00}),
        )
        for label, kw in perturbations:
            with self.subTest(perturbation=label):
                _, p_sharpe, p_mdd = run_path(**kw)
                self.assertGreater(p_sharpe, 0.55, f"Perturbation {label} collapsed Sharpe to {p_sharpe:.3f}")
                self.assertGreater(p_mdd, -5.0, f"Perturbation {label} exceeded MDD guardrail: {p_mdd:.2f}%")


class TestPR3BPortfolioErcHrpShreveSonerAndCsvCip(unittest.TestCase):
    def test_erc_hrp_blend_weights_sum_to_one_and_stabilizes_correlated_clusters(self) -> None:
        # 4 assets: EQ_A and EQ_B are nearly identical (corr=0.95), GOLD & BOND are distinct diversifiers
        names = ["EQ_A", "EQ_B", "GOLD", "BOND"]
        stds = [0.20, 0.20, 0.15, 0.06]
        corr = [
            [1.00, 0.95, 0.10, -0.20],
            [0.95, 1.00, 0.10, -0.20],
            [0.10, 0.10, 1.00, 0.05],
            [-0.20, -0.20, 0.05, 1.00],
        ]
        cov = [[stds[i] * stds[j] * corr[i][j] for j in range(4)] for i in range(4)]

        for linkage in ("average", "single"):
            with self.subTest(linkage=linkage):
                res = macro_alloc_v2.erc_hrp_blend_weights(cov, names, erc_weight=0.5, linkage=linkage)
                self.assertAlmostEqual(sum(res["weights"].values()), 1.0, places=12)
                self.assertAlmostEqual(sum(res["erc_weights"].values()), 1.0, places=12)
                self.assertAlmostEqual(sum(res["hrp_weights"].values()), 1.0, places=12)
                self.assertEqual(set(res["hrp_order"]), set(names))
                # Exact 50/50 blend identity
                for nm in names:
                    expected = 0.5 * res["erc_weights"][nm] + 0.5 * res["hrp_weights"][nm]
                    self.assertAlmostEqual(res["weights"][nm], expected, places=12)
                # Correlated twins EQ_A & EQ_B stay adjacent in HRP seriation and receive lower individual weight than BOND
                idx_a = res["hrp_order"].index("EQ_A")
                idx_b = res["hrp_order"].index("EQ_B")
                self.assertEqual(abs(idx_a - idx_b), 1)
                self.assertGreater(res["weights"]["BOND"], res["weights"]["EQ_A"])

        # Two-stage integration with stage1_method="erc_hrp" preserves gold lock & unit sum
        rng = random.Random(909)
        n = 120
        mkt = [rng.gauss(0.0, 0.008) for _ in range(n)]
        rets = {
            "CN_A": [0.5 * m + rng.gauss(0.0, 0.010) for m in mkt],
            "US_SPX": [0.8 * m + rng.gauss(0.0, 0.007) for m in mkt],
            "GOLD": [0.1 * m + rng.gauss(0.0, 0.011) for m in mkt],
            "511090": [-0.15 * m + rng.gauss(0.0, 0.003) for m in mkt],
        }
        ts_hrp = macro_alloc_v2.two_stage_rmb_all_weather(
            rets, fsci_regime="green_normal_diversification", gold_locked=True, stage1_method="erc_hrp"
        )
        self.assertEqual(ts_hrp["weights"]["GOLD"], 0.0)
        self.assertAlmostEqual(sum(ts_hrp["weights"].values()), 1.0, places=4)

        # P0-3: Strict cap enforcement when cap_sum == 1.0 and cap_sum < 1.0
        cov2 = [[0.04, 0.005], [0.005, 0.01]]
        eq_caps = macro_alloc_v2.erc_hrp_blend_weights(cov2, ["A", "B"], erc_weight=0.5, caps={"A": 0.4, "B": 0.6})
        self.assertAlmostEqual(eq_caps["weights"]["A"], 0.4, places=12)
        self.assertAlmostEqual(eq_caps["weights"]["B"], 0.6, places=12)
        self.assertAlmostEqual(eq_caps["hrp_weights"]["A"], 0.4, places=12)
        self.assertAlmostEqual(eq_caps["hrp_weights"]["B"], 0.6, places=12)
        self.assertAlmostEqual(sum(eq_caps["weights"].values()), 1.0, places=12)

        sub_caps = macro_alloc_v2.erc_hrp_blend_weights(cov2, ["A", "B"], erc_weight=0.5, caps={"A": 0.3, "B": 0.3})
        self.assertAlmostEqual(sub_caps["weights"]["A"], 0.3, places=12)
        self.assertAlmostEqual(sub_caps["weights"]["B"], 0.3, places=12)
        self.assertAlmostEqual(sub_caps["hrp_weights"]["A"], 0.3, places=12)
        self.assertAlmostEqual(sub_caps["hrp_weights"]["B"], 0.3, places=12)
        self.assertAlmostEqual(sum(sub_caps["weights"].values()), 0.6, places=12)

        # P1-5: Symmetry and PSD validation in erc_hrp_blend_weights
        with self.assertRaises(ValueError):
            macro_alloc_v2.erc_hrp_blend_weights([[0.04, 0.01], [0.02, 0.04]], ["A", "B"])
        with self.assertRaises(ValueError):
            macro_alloc_v2.erc_hrp_blend_weights([[0.04, 0.08], [0.08, 0.04]], ["A", "B"])
        # Non-PSD 3x3 correlation matrix (all |off-diag| <= 1 yet min eigenvalue < 0)
        with self.assertRaises(ValueError):
            macro_alloc_v2.erc_hrp_blend_weights(
                [[1.0, 0.9, 0.9], [0.9, 1.0, -0.9], [0.9, -0.9, 1.0]], ["A", "B", "C"]
            )

        # P1-5: risk_budgets support in erc_hrp_blend_weights and two_stage_rmb_all_weather(stage1_method="erc_hrp")
        diag_cov = [[0.04, 0.0], [0.0, 0.04]]
        rb_blend = macro_alloc_v2.erc_hrp_blend_weights(
            diag_cov, ["A", "B"], erc_weight=0.5, risk_budgets={"A": 0.8, "B": 0.2}
        )
        self.assertGreater(rb_blend["weights"]["A"], rb_blend["weights"]["B"])
        self.assertGreater(rb_blend["erc_weights"]["A"], rb_blend["erc_weights"]["B"])
        self.assertGreater(rb_blend["hrp_weights"]["A"], rb_blend["hrp_weights"]["B"])
        self.assertAlmostEqual(sum(rb_blend["weights"].values()), 1.0, places=12)

        ts_hrp_rb_a = macro_alloc_v2.two_stage_rmb_all_weather(
            rets,
            fsci_regime="green_normal_diversification",
            gold_locked=True,
            stage1_method="erc_hrp",
            risk_budgets={"CN_A": 3.0, "US_SPX": 1.0, "511090": 1.0},
        )
        ts_hrp_rb_b = macro_alloc_v2.two_stage_rmb_all_weather(
            rets,
            fsci_regime="green_normal_diversification",
            gold_locked=True,
            stage1_method="erc_hrp",
            risk_budgets={"CN_A": 1.0, "US_SPX": 3.0, "511090": 1.0},
        )
        self.assertGreater(ts_hrp_rb_a["weights"]["CN_A"], ts_hrp_rb_b["weights"]["CN_A"])

        # P0-4: risk_parity_allocate wires stage1_method & erc_weight and validates stage1_method
        rp_erc = macro_alloc_v2.risk_parity_allocate(rets, gold_locked=True, stage1_method="erc")
        rp_hrp = macro_alloc_v2.risk_parity_allocate(rets, gold_locked=True, stage1_method="erc_hrp", erc_weight=0.0)
        self.assertEqual(rp_hrp["weights"]["GOLD"], 0.0)
        self.assertAlmostEqual(sum(rp_hrp["weights"].values()), 1.0, places=3)
        self.assertNotEqual(rp_erc["weights"], rp_hrp["weights"])
        with self.assertRaises(ValueError):
            macro_alloc_v2.risk_parity_allocate(rets, stage1_method="invalid_method")

    def test_shreve_soner_cube_root_band_scaling_and_cashflow_first_turnover_reduction(self) -> None:
        targets = {"A": 0.40, "B": 0.35, "C": 0.25, "GOLD": 0.0}
        vols = {"A": 0.18, "B": 0.15, "C": 0.12, "GOLD": 0.16}

        b_base = macro_alloc_v2.shreve_soner_no_trade_bands(targets, vols, cost_bps=25.0, risk_aversion=3.0)
        b_8x_cost = macro_alloc_v2.shreve_soner_no_trade_bands(targets, vols, cost_bps=200.0, risk_aversion=3.0)
        b_8x_gamma = macro_alloc_v2.shreve_soner_no_trade_bands(targets, vols, cost_bps=25.0, risk_aversion=24.0)

        # Zero target weight => exact 0.0 band (immediate exit when locked!)
        self.assertEqual(b_base["GOLD"]["half_width"], 0.0)
        # Exact cube-root scaling: (8x cost)^(1/3) == 2.0, (8x gamma)^(-1/3) == 0.5
        for k in ("A", "B", "C"):
            self.assertAlmostEqual(b_8x_cost[k]["half_width"] / b_base[k]["half_width"], 2.0, places=6)
            self.assertAlmostEqual(b_8x_gamma[k]["half_width"] / b_base[k]["half_width"], 0.5, places=6)

        # Higher volatility narrows band (~ sigma^(-2/3))
        b_hi_vol = macro_alloc_v2.shreve_soner_no_trade_bands(
            {"A": 0.50, "B": 0.50}, {"A": 0.10, "B": 0.40}, cost_bps=25.0, risk_aversion=3.0
        )
        self.assertGreater(b_hi_vol["A"]["half_width"], b_hi_vol["B"]["half_width"])
        self.assertAlmostEqual(
            b_hi_vol["A"]["half_width"] / b_hi_vol["B"]["half_width"],
            (0.40 / 0.10) ** (2.0 / 3.0),
            places=6,
        )

        # Cash-flow-first rebalancing:
        # 1. Inside bands -> zero active rebalancing turnover!
        cur_inside = {"A": 0.43, "B": 0.34, "C": 0.23, "GOLD": 0.0}
        reb_inside = macro_alloc_v2.rebalance_with_cashflow_first(cur_inside, targets, b_base, net_cashflow_pct=0.0)
        self.assertEqual(reb_inside["breached_assets"], [])
        self.assertAlmostEqual(reb_inside["rebalance_turnover"], 0.0, places=12)
        self.assertAlmostEqual(sum(reb_inside["new_weights"].values()), 1.0, places=12)

        # 2. Breached band + positive cash inflow routes cash to most underweight asset first and slashes turnover!
        cur_drifted = {"A": 0.58, "B": 0.22, "C": 0.20, "GOLD": 0.0}
        reb_no_cf = macro_alloc_v2.rebalance_with_cashflow_first(cur_drifted, targets, b_base, net_cashflow_pct=0.0)
        reb_with_cf = macro_alloc_v2.rebalance_with_cashflow_first(cur_drifted, targets, b_base, net_cashflow_pct=20.0)
        self.assertAlmostEqual(sum(reb_no_cf["new_weights"].values()), 1.0, places=12)
        self.assertAlmostEqual(sum(reb_with_cf["new_weights"].values()), 1.0, places=12)
        # Boundary trading strictly saves turnover vs full rebalance
        self.assertLess(reb_no_cf["rebalance_turnover"], reb_no_cf["full_rebalance_turnover"])
        # New cash inflow goes primarily to underweight B/C (0 to overweight A) and slashes active rebalance turnover!
        self.assertAlmostEqual(reb_with_cf["cashflow_allocated"]["A"], 0.0, places=12)
        self.assertGreater(reb_with_cf["cashflow_allocated"]["B"], reb_with_cf["cashflow_allocated"]["C"])
        self.assertLess(reb_with_cf["rebalance_turnover"], reb_no_cf["rebalance_turnover"])

    def test_csv_min_variance_hedge_ratio_signs_and_cip_net_utility(self) -> None:
        rng = random.Random(2027)
        fx = [rng.gauss(0.0, 0.004) for _ in range(180)]
        # Positively correlated (DAX/EUR-like) => beta > 0 => h*_MV > 1.0 (clamped <= 1.25)
        loc_pos = [0.20 * f + rng.gauss(0.0, 0.006) for f in fx]
        # Negatively correlated (SPX/USD or TOPIX/JPY-like) => beta < 0 => h*_MV < 1.0
        loc_neg = [-0.65 * f + rng.gauss(0.0, 0.006) for f in fx]
        # Uncorrelated (T-bill/SGOV-like) => beta ~ 0 => h*_MV ~ 1.0
        loc_zero = [rng.gauss(0.00015, 0.0001) for _ in fx]
        # Extreme correlations test clamping [0.0, 1.25]
        loc_hi = [2.5 * f + rng.gauss(0.0, 0.001) for f in fx]
        loc_lo = [-2.5 * f + rng.gauss(0.0, 0.001) for f in fx]

        r_pos = fx_accounting.csv_min_variance_hedge_ratio(loc_pos, fx)
        r_neg = fx_accounting.csv_min_variance_hedge_ratio(loc_neg, fx)
        r_zero = fx_accounting.csv_min_variance_hedge_ratio(loc_zero, fx)
        r_hi = fx_accounting.csv_min_variance_hedge_ratio(loc_hi, fx)
        r_lo = fx_accounting.csv_min_variance_hedge_ratio(loc_lo, fx)

        self.assertGreater(r_pos["beta_local_fx"], 0.0)
        self.assertGreater(r_pos["h_star_mv"], 1.0)
        self.assertLessEqual(r_pos["h_star_mv"], 1.25)

        self.assertLess(r_neg["beta_local_fx"], 0.0)
        self.assertLess(r_neg["h_star_mv"], 1.0)
        self.assertGreaterEqual(r_neg["h_star_mv"], 0.0)

        self.assertAlmostEqual(r_zero["h_star_mv"], 1.0, delta=0.05)
        self.assertGreater(r_zero["variance_reduction_pct"], 95.0)
        self.assertEqual(r_hi["h_star_mv"], 1.25)
        self.assertEqual(r_lo["h_star_mv"], 0.0)

        # CIP net utility: negative CNY-USD carry hurts hedging vs positive carry
        neg_carry = fx_accounting.cip_hedge_net_utility(
            r_domestic_pct=1.60, r_foreign_pct=4.50, h_star=1.0, fx_vol_pct=4.5, risk_aversion=3.0
        )
        pos_carry = fx_accounting.cip_hedge_net_utility(
            r_domestic_pct=4.50, r_foreign_pct=1.60, h_star=1.0, fx_vol_pct=4.5, risk_aversion=3.0
        )
        self.assertLess(neg_carry["cip_carry_pct"], -2.5)
        self.assertFalse(neg_carry["hedge_beneficial"])
        self.assertLess(neg_carry["h_star_utility_optimal"], 1.0)
        self.assertGreater(pos_carry["cip_carry_pct"], 2.5)
        self.assertTrue(pos_carry["hedge_beneficial"])
        self.assertGreater(pos_carry["net_utility_gain_pct"], neg_carry["net_utility_gain_pct"])


if __name__ == "__main__":
    unittest.main()

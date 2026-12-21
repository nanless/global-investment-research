"""Comprehensive verification tests for Phase P2-A: scoring.py & risk_cones.py."""

from __future__ import annotations

from datetime import date, timedelta
import math
import random
from statistics import NormalDist
import unittest
from unittest.mock import patch

from scripts.models_v2 import promotion_gate, risk_cones, scoring


def _make_ohlc_series(
    n_bars: int,
    *,
    seed: int = 42,
    drift: float = 0.0,
    base_vol: float = 0.012,
    garch: bool = True,
    flat_prefix: int = 0,
    start_day: date = date(2023, 1, 2),
) -> tuple[list[list[float | str]], list[float]]:
    """Generate synthetic OHLC bars and aligned PIT annualized IV% series."""
    rng = random.Random(seed)
    bars: list[list[float | str]] = []
    pit_iv: list[float] = []
    price = 100.0
    vol = base_vol
    for i in range(n_bars):
        day = (start_day + timedelta(days=i)).isoformat()
        z = rng.gauss(0.0, 1.0)
        ret = drift + vol * z
        if garch:
            vol = math.sqrt(
                0.000006
                + 0.08 * (ret * ret)
                + (0.08 * (ret * ret) if ret < 0.0 else 0.0)
                + 0.84 * (vol * vol)
            )
        close_p = price * math.exp(ret)
        if i < flat_prefix:
            open_p = high_p = low_p = close_p
        else:
            open_p = price * math.exp(0.2 * ret)
            high_p = max(open_p, close_p) * (1.0 + abs(rng.gauss(0.0, vol * 0.45)))
            low_p = min(open_p, close_p) * max(0.5, 1.0 - abs(rng.gauss(0.0, vol * 0.45)))
        bars.append([day, open_p, high_p, low_p, close_p, 1000])
        pit_iv.append(max(5.0, vol * math.sqrt(252.0) * 100.0 * (1.03 + rng.gauss(0.0, 0.03))))
        price = close_p
    return bars, pit_iv


class ContinuousCRPSAndInferenceTests(unittest.TestCase):
    def test_continuous_crps_normal_bias_under_half_percent_and_strictly_proper(self) -> None:
        nd = NormalDist()
        q_true = {tau: nd.inv_cdf(tau) for tau in scoring.QUANTILE_LEVELS}

        # Fine numerical integration of E_Y[CRPS(F, Y)] for Y ~ N(0, 1)
        n_grid = 20000
        lo, hi = -8.0, 8.0
        dx = (hi - lo) / n_grid
        ys = [lo + (i + 0.5) * dx for i in range(n_grid)]
        pdfs = [math.exp(-0.5 * y * y) / math.sqrt(2.0 * math.pi) for y in ys]

        expected_crps = sum(scoring.crps_continuous_from_quantiles(y, q_true) * pdf * dx for y, pdf in zip(ys, pdfs))
        exact_normal_crps = 1.0 / math.sqrt(math.pi)  # 0.5641895835477563
        rel_bias = abs(expected_crps / exact_normal_crps - 1.0)
        self.assertLess(rel_bias, 0.005, f"Expected <0.5% bias on N(0,1), got {rel_bias * 100:.4f}%")

        # Verify crps_from_quantiles matches crps_continuous_from_quantiles identically
        for y in (-4.5, -1.2, 0.0, 0.85, 3.7):
            self.assertEqual(
                scoring.crps_from_quantiles(y, q_true),
                scoring.crps_continuous_from_quantiles(y, q_true),
            )

        # Strict propriety: shifting mean or distorting scale MUST strictly increase expected CRPS
        for mu, sigma in ((0.0, 0.65), (0.0, 0.85), (0.0, 1.25), (0.0, 1.60), (0.35, 1.0), (-0.4, 1.1)):
            q_wrong = {tau: mu + sigma * nd.inv_cdf(tau) for tau in scoring.QUANTILE_LEVELS}
            e_wrong = sum(scoring.crps_continuous_from_quantiles(y, q_wrong) * pdf * dx for y, pdf in zip(ys, pdfs))
            self.assertGreater(
                e_wrong,
                expected_crps,
                f"Strict propriety violated for (mu={mu}, sigma={sigma}): {e_wrong:.6f} <= {expected_crps:.6f}",
            )

    def test_continuous_crps_t6_bias_and_exact_derivative_identity(self) -> None:
        # Unit-variance t_6 distribution: Z = T / sqrt(1.5), density f_Z(z) = sqrt(1.5) * f_t6(z * sqrt(1.5))
        scale = math.sqrt(1.5)
        coeff = math.exp(math.lgamma(3.5) - math.lgamma(3.0)) / math.sqrt(6.0 * math.pi)
        q_t6 = dict(risk_cones._T6_UNIT_QUANTILES)

        n_grid = 16000
        lo, hi = -12.0, 12.0
        dx = (hi - lo) / n_grid
        ys = [lo + (i + 0.5) * dx for i in range(n_grid)]
        pdfs = [scale * coeff * (1.0 + (y * scale) ** 2 / 6.0) ** (-3.5) for y in ys]

        # Exact CRPS of t_6 via cumulative CDF integral: E[CRPS(G, Y)] = integral G(x)(1 - G(x)) dx
        cdf = 0.0
        exact_t6_crps = 0.0
        for pdf in pdfs:
            cdf_mid = cdf + 0.5 * pdf * dx
            exact_t6_crps += cdf_mid * (1.0 - cdf_mid) * dx
            cdf += pdf * dx

        expected_t6 = sum(scoring.crps_continuous_from_quantiles(y, q_t6) * pdf * dx for y, pdf in zip(ys, pdfs))
        rel_bias_t6 = abs(expected_t6 / exact_t6_crps - 1.0)
        self.assertLess(rel_bias_t6, 0.015, f"Expected <1.5% bias on unit-var t_6, got {rel_bias_t6 * 100:.4f}%")

        # Fundamental theorem check: d/dy CRPS(F, y) == 2 * F(y) - 1 across left tail, interior & right tail
        eps = 1e-6
        q1, q2 = q_t6[0.05], q_t6[0.10]
        s_l = 0.05 * (q2 - q1) / 0.05
        q_last, q_prev = q_t6[0.95], q_t6[0.90]
        s_r = 0.05 * (q_last - q_prev) / 0.05

        test_points = [
            (-2.5, 0.05 * math.exp((-2.5 - q1) / s_l)),
            (0.0, 0.50),
            (0.88, 0.75 + 0.15 * (0.88 - q_t6[0.75]) / (q_t6[0.90] - q_t6[0.75])),
            (2.4, 1.0 - 0.05 * math.exp(-(2.4 - q_last) / s_r)),
        ]
        for y, expected_cdf in test_points:
            deriv = (
                scoring.crps_continuous_from_quantiles(y + eps, q_t6)
                - scoring.crps_continuous_from_quantiles(y - eps, q_t6)
            ) / (2.0 * eps)
            self.assertAlmostEqual(deriv, 2.0 * expected_cdf - 1.0, places=5)

        # Edge cases: Dirac mass and extreme values never overflow/NaN
        self.assertAlmostEqual(scoring.crps_continuous_from_quantiles(3.5, {0.5: 1.0}), 2.5, places=10)
        self.assertAlmostEqual(
            scoring.crps_continuous_from_quantiles(-2.0, {q: 1.0 for q in scoring.QUANTILE_LEVELS}),
            3.0,
            places=10,
        )
        self.assertTrue(math.isfinite(scoring.crps_continuous_from_quantiles(1e4, q_t6)))
        self.assertTrue(math.isfinite(scoring.crps_continuous_from_quantiles(-1e4, q_t6)))

    def test_student_t_exact_cdf_and_hh_hln_dm_type1_error_control(self) -> None:
        # Exact closed-form analytical checks for pure-stdlib Student-t via incomplete beta
        self.assertAlmostEqual(scoring.student_t_two_sided_p(1.0, 1), 0.5, places=12)
        self.assertAlmostEqual(scoring.student_t_two_sided_p(math.sqrt(3.0), 1), 1.0 / 3.0, places=12)
        for t in (0.5, 1.75, 4.302652729911275):
            self.assertAlmostEqual(
                scoring.student_t_two_sided_p(t, 2),
                1.0 - t / math.sqrt(2.0 + t * t),
                places=12,
            )
        # Published critical values at two-sided alpha = 0.05
        for df, crit in ((5, 2.570581835636314), (10, 2.2281388519649385), (20, 2.0859634472658364)):
            self.assertAlmostEqual(scoring.student_t_two_sided_p(crit, df), 0.05, places=9)
        self.assertAlmostEqual(scoring.student_t_cdf(0.0, 7), 0.5, places=12)
        self.assertAlmostEqual(scoring.student_t_cdf(2.2281388519649385, 10), 0.975, places=9)
        self.assertAlmostEqual(scoring.student_t_cdf(-2.2281388519649385, 10), 0.025, places=9)

        # Synthetic MC: overlapping MA(h-1) null must control Type-I error <= 8% at nominal 5%
        rng = random.Random(31415)
        trials = 1500
        for h, n in ((5, 100), (10, 150)):
            rejections_new = 0
            rejections_old = 0
            for _ in range(trials):
                eps = [rng.gauss(0.0, 1.0) for _ in range(n + h)]
                d = [sum(eps[t : t + h]) for t in range(n)]
                bench = [abs(x) + 10.0 for x in d]
                model = [b + x for b, x in zip(bench, d)]
                dm = scoring.diebold_mariano(model, bench, horizon=h)
                if dm["p_value"] < 0.05:
                    rejections_new += 1
                _, _, t_old = scoring.newey_west_se(d, lags=h - 1)
                if math.erfc(abs(t_old) / math.sqrt(2.0)) < 0.05:
                    rejections_old += 1
            rate_new = rejections_new / trials
            rate_old = rejections_old / trials
            self.assertLessEqual(
                rate_new,
                0.08,
                f"HH+HLN+t Type-I error too high for h={h}, n={n}: {rate_new * 100:.2f}% (old={rate_old * 100:.2f}%)",
            )
            self.assertLess(rate_new, rate_old)

        # Negative V_HH fallback must switch cleanly to non-overlapping block t-test (NEVER Bartlett)
        # Alternating sign sequence causes negative lag-1 autocovariance -> V_HH <= 0 for h=2
        n_alt = 40
        alt_diff = [(-1.0 if i % 2 else 1.0) * 0.5 + 0.02 for i in range(n_alt)]
        bench_alt = [2.0] * n_alt
        model_alt = [2.0 + x for x in alt_diff]
        dm_fb = scoring.diebold_mariano(model_alt, bench_alt, horizon=2)
        self.assertEqual(dm_fb["variance_method"], "non_overlapping_block_fallback")
        self.assertTrue(math.isfinite(dm_fb["dm_t_stat"]))
        self.assertTrue(0.0 <= dm_fb["p_value"] <= 1.0)

        # N_eff < 12 suppresses significance claims while keeping effective_blocks = n / h
        dm_small = scoring.diebold_mariano([0.10] * 30, [0.25 + (i % 3) * 0.01 for i in range(30)], horizon=5)
        self.assertEqual(dm_small["effective_blocks"], 6.0)
        self.assertEqual(dm_small["status"], "insufficient_effective_blocks")
        self.assertTrue(dm_small["significance_suppressed"])
        self.assertFalse(dm_small["significant_at_05"])

    def test_clark_west_benjamini_hochberg_fdr_and_deflated_sharpe(self) -> None:
        # 1. Clark-West (2007) detects genuine nested-model predictive power and suppresses small N_eff
        rng = random.Random(77)
        n = 200
        xs = [rng.gauss(0.0, 1.0) for _ in range(n)]
        ys = [0.35 * x + rng.gauss(0.0, 0.8) for x in xs]
        pred_restricted = [0.0] * n
        pred_unrestricted = [0.35 * x for x in xs]
        cw_power = scoring.clark_west_test(ys, pred_restricted, pred_unrestricted, horizon=5)
        self.assertEqual(cw_power["status"], "ok")
        self.assertEqual(cw_power["df"], (n // 5) - 1)
        self.assertGreater(cw_power["cw_t_stat"], 3.0)
        self.assertLess(cw_power["p_value_one_sided"], 0.01)
        self.assertTrue(cw_power["significant_at_05"])

        # Nested null (overlapping MA(h-1)): unrestricted model is pure noise -> Type-I <= 8%
        null_rejects = 0
        mc_runs = 600
        h_cw = 5
        n_cw = 200
        for _ in range(mc_runs):
            eps = [rng.gauss(0.0, 1.0) for _ in range(n_cw + h_cw)]
            y_null = [sum(eps[t : t + h_cw]) for t in range(n_cw)]
            y1 = [0.0] * n_cw
            y2 = [rng.gauss(0.0, 0.25) for _ in range(n_cw)]
            res = scoring.clark_west_test(y_null, y1, y2, horizon=h_cw)
            if res["p_value_one_sided"] < 0.05:
                null_rejects += 1
        self.assertLessEqual(null_rejects / mc_runs, 0.08)

        # Small N_eff < 12 suppresses Clark-West significance
        cw_small = scoring.clark_west_test(ys[:40], pred_restricted[:40], pred_unrestricted[:40], horizon=5)
        self.assertEqual(cw_small["status"], "insufficient_effective_blocks")
        self.assertFalse(cw_small["significant_at_05"])

        # 2. Benjamini-Hochberg FDR step-up exact check
        pvals = [0.42, 0.004, 0.039, 0.018, 0.78]
        bh = scoring.benjamini_hochberg_fdr(pvals, q=0.10)
        # Sorted: (idx=1: 0.004, rank 1 -> 0.02), (idx=3: 0.018, rank 2 -> 0.045),
        # (idx=2: 0.039, rank 3 -> 0.065), (idx=0: 0.42, rank 4 -> 0.525), (idx=4: 0.78, rank 5 -> 0.78)
        self.assertEqual(bh["n_rejected"], 3)
        self.assertEqual(bh["rejected"], [False, True, True, True, False])
        self.assertAlmostEqual(bh["adjusted_p_values"][1], 0.02, places=6)
        self.assertAlmostEqual(bh["adjusted_p_values"][3], 0.045, places=6)
        self.assertAlmostEqual(bh["adjusted_p_values"][2], 0.065, places=6)

        # 3. Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio comparative statics
        dsr_1 = scoring.deflated_sharpe_ratio(0.22, 0.01, n_eff=100, m_trials=1)
        dsr_20 = scoring.deflated_sharpe_ratio(0.22, 0.01, n_eff=100, m_trials=20)
        dsr_200 = scoring.deflated_sharpe_ratio(0.22, 0.01, n_eff=100, m_trials=200)
        self.assertEqual(dsr_1["sr_benchmark_max"], 0.0)
        self.assertGreater(dsr_1["dsr"], dsr_20["dsr"])
        self.assertGreater(dsr_20["dsr"], dsr_200["dsr"])
        # Fat tails & negative skew deflate Sharpe confidence
        dsr_fat = scoring.deflated_sharpe_ratio(0.22, 0.01, n_eff=100, m_trials=20, skewness=-1.2, kurtosis=8.0)
        self.assertLess(dsr_fat["dsr"], dsr_20["dsr"])


class FourTierRiskConesAndVixLogOUTests(unittest.TestCase):
    def test_uniform_variance_operator_zero_step_jump_and_yang_zhang_ohlc(self) -> None:
        # 1. Pure true OHLC -> Yang-Zhang mode (drift-independent on true intraday GBM!)
        def _sim_gbm_prices(seed: int, mu_day: float, sigma_day: float = 0.012, n_days: int = 260) -> list[tuple[float, float, float, float]]:
            rng = random.Random(seed)
            out: list[tuple[float, float, float, float]] = []
            p = 100.0
            dt_o = 0.25
            steps = 30
            dt_i = 0.75 / steps
            for _ in range(n_days):
                p_open = p * math.exp(mu_day * dt_o + sigma_day * math.sqrt(dt_o) * rng.gauss(0.0, 1.0))
                hi = lo = cur = p_open
                for _ in range(steps):
                    cur *= math.exp(mu_day * dt_i + sigma_day * math.sqrt(dt_i) * rng.gauss(0.0, 1.0))
                    if cur > hi:
                        hi = cur
                    if cur < lo:
                        lo = cur
                out.append((p_open, hi, lo, cur))
                p = cur
            return out

        p_ohlc = _sim_gbm_prices(seed=19, mu_day=0.0)
        p_drift = _sim_gbm_prices(seed=19, mu_day=0.010)  # +252%/yr drift
        vb_ohlc = risk_cones.uniform_variance_operator(p_ohlc)
        vb_drift = risk_cones.uniform_variance_operator(p_drift)
        self.assertEqual(vb_ohlc["variance_mode"], "yang_zhang_ohlc")
        self.assertEqual(vb_ohlc["flat_bar_count"], 0)
        yz0 = sum(vb_ohlc["var_22d"][22:]) / len(vb_ohlc["var_22d"][22:])
        yzd = sum(vb_drift["var_22d"][22:]) / len(vb_drift["var_22d"][22:])
        cc0 = sum(r * r for r in vb_ohlc["log_rets"][22:]) / len(vb_ohlc["log_rets"][22:])
        ccd = sum(r * r for r in vb_drift["log_rets"][22:]) / len(vb_drift["log_rets"][22:])
        # Rolling Yang-Zhang is drift-independent (<5% diff) while uncentered r_cc^2 inflates >40%!
        self.assertLess(abs(yzd / yz0 - 1.0), 0.05)
        self.assertGreater(ccd / cc0, 1.40)

        # 2. Mixed flat-bar prefix (first 60 bars flat, last 100 bars OHLC) vs 100%-flat same closes:
        # Uniform Variance Operator MUST switch the ENTIRE span to uniform close-to-close EWMA -> ZERO jump!
        bars_mixed, _ = _make_ohlc_series(160, seed=23, flat_prefix=60)
        bars_all_flat = [[b[0], b[4], b[4], b[4], b[4], b[5]] for b in bars_mixed]
        _, p_mixed = risk_cones._validated_ohlc(bars_mixed)
        _, p_flat = risk_cones._validated_ohlc(bars_all_flat)
        vb_mixed = risk_cones.uniform_variance_operator(p_mixed)
        vb_flat = risk_cones.uniform_variance_operator(p_flat)
        self.assertEqual(vb_mixed["variance_mode"], "uniform_close_ewma")
        self.assertEqual(vb_mixed["flat_bar_count"], 60)
        # Bit-for-bit identical variance across the boundary bar 60 and all subsequent bars!
        self.assertEqual(vb_mixed["daily_var"], vb_flat["daily_var"])
        self.assertEqual(vb_mixed["var_5d"], vb_flat["var_5d"])
        self.assertEqual(vb_mixed["var_22d"], vb_flat["var_22d"])
        self.assertEqual(vb_mixed["ewma_94"], vb_flat["ewma_94"])

        # 3. Single-day zero returns on flat bars never cause log(0) or NaN explosions
        bars_zero = [list(b) for b in bars_all_flat]
        bars_zero[80][1:5] = [bars_zero[79][4]] * 4
        cone_zero = risk_cones.build_risk_cone(bars_zero, horizon=5)
        self.assertEqual(cone_zero["variance_mode"], "uniform_close_ewma")
        self.assertTrue(math.isfinite(cone_zero["forecast_ann_vol_pct"]))
        self.assertEqual(cone_zero["cone_return_pct"]["p50"], 0.0)

    def test_forecast_prefix_is_independent_of_future_tier_and_iv_availability(self):
        bars, iv = _make_ohlc_series(540, seed=302)
        def trace(n, implied):
            origins = []
            result = risk_cones._build_risk_cone_core(bars[:n], horizon=5,
                implied_vol_series=implied[:n], origin_trace=origins)
            return result, origins
        _, full = trace(540, iv)
        for n, tier in ((119,3),(120,2),(499,2),(500,1)):
            result, prefix = trace(n, iv)
            self.assertEqual(result["tier_level"], tier)
            self.assertEqual(prefix, full[:len(prefix)])
            at_origin = next(r for r in full if r[0] == bars[n-1][0])
            self.assertEqual(at_origin[1], tier)
            self.assertEqual(round(at_origin[2]*100, 3), result["forecast_h_vol_pct"])
        mutated, with_gap = trace(540, iv[:-1] + [0])
        self.assertFalse(mutated["uses_pit_iv"])
        self.assertEqual(full[:-1], with_gap[:-1])
        self.assertEqual(full[-1][0], with_gap[-1][0])

    def test_four_tier_graceful_ladder_zero_median_and_dtaci_recovery(self) -> None:
        bars_600, pit_iv_600 = _make_ohlc_series(600, seed=101, drift=0.0025, garch=True)

        # Tier 1: N = 600, h = 5 (N_eff = 119 >= 20) -> Standardized Log-HAR-EWMA(+PIT IV) + DtACI
        # Verify deterministic O(T) IncrementalGramRidge op count (zero O(T^2) full-refit calls).
        from scripts.models_v2 import multifactor_ridge as _mr

        gram_ops = {"add": 0, "solve": 0, "resync": 0}
        orig_add = _mr.IncrementalGramRidge.add
        orig_solve = _mr.IncrementalGramRidge.solve
        orig_resync = _mr.IncrementalGramRidge.resync

        def _counted_add(gram_self, x, y):
            gram_ops["add"] += 1
            return orig_add(gram_self, x, y)

        def _counted_solve(gram_self, *args, **kwargs):
            gram_ops["solve"] += 1
            return orig_solve(gram_self, *args, **kwargs)

        def _counted_resync(gram_self):
            gram_ops["resync"] += 1
            return orig_resync(gram_self)

        with (
            patch.object(_mr.IncrementalGramRidge, "add", new=_counted_add),
            patch.object(_mr.IncrementalGramRidge, "solve", new=_counted_solve),
            patch.object(_mr.IncrementalGramRidge, "resync", new=_counted_resync),
            patch.object(_mr, "fit_ridge", side_effect=AssertionError("Tier 1 must not call O(T^2) fit_ridge")),
        ):
            tier1 = risk_cones.build_risk_cone(bars_600, horizon=5, implied_vol_series=pit_iv_600)

        self.assertEqual(tier1["cone_tier"], "log_har_ewma_dtaci")
        self.assertEqual(tier1["tier_level"], 1)
        self.assertTrue(tier1["uses_pit_iv"])
        self.assertEqual(len(tier1["har_ridge_weights"]), 6)
        self.assertIsNone(tier1["live_overlay"])
        self.assertEqual(tier1["cone_return_pct"]["p50"], 0.0)
        self.assertAlmostEqual(tier1["evaluation"]["dtaci_sigma_mix"], 0.05 / 5.0, places=6)
        self.assertGreaterEqual(tier1["evaluation"]["coverage_80_pct"], 70.0)
        self.assertLessEqual(tier1["evaluation"]["coverage_80_pct"], 90.0)
        # Expanding incremental Gram updates at most once per bar (strictly O(T), zero resyncs).
        self.assertGreater(gram_ops["add"], 0)
        self.assertLessEqual(gram_ops["add"], len(bars_600))
        self.assertGreater(gram_ops["solve"], 0)
        self.assertLessEqual(gram_ops["solve"], len(bars_600))
        self.assertEqual(gram_ops["resync"], 0)

        # Tier 1 NEVER blends an unvalidated last-bar 0.30 * IV overlay even via walkforward_conformal_risk_cone!
        tier1_no_ov = risk_cones.walkforward_conformal_risk_cone(bars_600, horizon=5)
        tier1_with_iv = risk_cones.walkforward_conformal_risk_cone(bars_600, horizon=5, implied_vol_ann_pct=55.0)
        self.assertIsNone(tier1_with_iv["live_overlay"])
        self.assertEqual(tier1_with_iv["forecast_ann_vol_pct"], tier1_no_ov["forecast_ann_vol_pct"])

        # N >= 500 with N_eff < 20 (horizon=30 -> 599//30 = 19 < 20) gracefully demotes to Tier 2!
        tier1_demoted = risk_cones.build_risk_cone(bars_600, horizon=30)
        self.assertEqual(tier1_demoted["cone_tier"], "ewma_conformal")
        self.assertEqual(tier1_demoted["tier_level"], 2)

        # Tier 2: N = 150 -> Zero-Parameter RiskMetrics EWMA(0.94) + Zero-Median Symmetric Conformal
        bars_150 = bars_600[-150:]
        tier2_5d = risk_cones.build_risk_cone(bars_150, horizon=5)
        self.assertEqual(tier2_5d["cone_tier"], "ewma_conformal")
        self.assertEqual(tier2_5d["tier_level"], 2)
        self.assertEqual(tier2_5d["evaluation"]["forecast"], "riskmetrics_ewma_94")
        self.assertNotIn("har_ridge_weights", tier2_5d)
        self.assertEqual(tier2_5d["cone_return_pct"]["p50"], 0.0)
        # On h=20 with N=150, N_eff < 15 -> adaptive conformal MUST be disabled!
        tier2_20d = risk_cones.build_risk_cone(bars_150, horizon=20)
        self.assertEqual(tier2_20d["cone_tier"], "ewma_conformal")
        self.assertFalse(tier2_20d["evaluation"]["adaptive_conformal_enabled"])
        self.assertEqual(tier2_20d["evaluation"]["aci_scale"], 1.0)
        self.assertEqual(tier2_20d["evaluation"]["dtaci_updates"], 0)
        self.assertEqual(tier2_20d["evaluation"]["diebold_mariano"]["status"], "insufficient_effective_blocks")

        # Tier 3: N = 80 -> Shrinkage vol N/(N+60)*EWMA + 60/(N+60)*prior + pure t_6 quantiles, DM suppressed
        bars_80 = bars_600[-80:]
        tier3 = risk_cones.build_risk_cone(bars_80, horizon=5, prior_ann_vol_pct=20.0)
        self.assertEqual(tier3["cone_tier"], "prior_shrunk_short_history")
        self.assertEqual(tier3["tier_level"], 3)
        self.assertEqual(tier3["cone_return_pct"]["p50"], 0.0)
        self.assertEqual(tier3["evaluation"]["samples"], 0)
        self.assertIsNone(tier3["evaluation"]["diebold_mariano"])
        self.assertIsNone(tier3["evaluation"]["mean_crps_model"])
        # Verify exact shrinkage formula
        _, p80 = risk_cones._validated_ohlc(bars_80)
        ewma80 = risk_cones.uniform_variance_operator(p80)["ewma_94"][-1]
        prior_v = (0.20 ** 2) / 252.0
        n_ret = 79
        expected_v = (n_ret / (n_ret + 60.0)) * ewma80 + (60.0 / (n_ret + 60.0)) * prior_v
        expected_ann_vol = round(math.sqrt(expected_v * 252.0) * 100.0, 2)
        self.assertAlmostEqual(tier3["forecast_ann_vol_pct"], expected_ann_vol, places=2)

        # Tier 4: N = 9 -> Graceful refusal (`cone = None`, no crash!)
        bars_9 = bars_600[-9:]
        tier4 = risk_cones.build_risk_cone(bars_9, horizon=5)
        self.assertEqual(tier4["cone_tier"], "insufficient_history")
        self.assertEqual(tier4["tier_level"], 4)
        self.assertIsNone(tier4["cone"])
        self.assertIsNone(tier4["cone_return_pct"])
        self.assertIsNone(tier4["evaluation"])
        with self.assertRaises(risk_cones.InsufficientSessionHistory):
            risk_cones.walkforward_conformal_risk_cone(bars_9, horizon=5)

        # Batch evaluate_risk_cones handles all 4 tiers together without crashing
        batch = risk_cones.evaluate_risk_cones(
            {"t1": bars_600, "t2": bars_150, "t3": bars_80, "t4": bars_9},
            horizons=(5,),
        )
        self.assertEqual(batch["status"]["t1"]["5d"], "log_har_ewma_dtaci")
        self.assertEqual(batch["status"]["t2"]["5d"], "ewma_conformal")
        self.assertEqual(batch["status"]["t3"]["5d"], "prior_shrunk_short_history")
        self.assertEqual(batch["status"]["t4"]["5d"], "insufficient_history")

        # DtACI post-crash recovery: less post-crash over-widening than fixed-step ACI
        dtaci = risk_cones._DtACIState(horizon=5)
        fixed_aci = 1.0
        for _ in range(25):
            dtaci.update(abs_z=2.8, base_r80=1.2, issued_log_scales=dtaci.snapshot_log_scales())
            fixed_aci = max(0.65, min(1.85, fixed_aci * math.exp(0.06 * (1.0 - 0.20))))
        for _ in range(40):
            dtaci.update(abs_z=0.5, base_r80=1.2, issued_log_scales=dtaci.snapshot_log_scales())
            fixed_aci = max(0.65, min(1.85, fixed_aci * math.exp(0.06 * (0.0 - 0.20))))
        self.assertLess(dtaci.aci_scale, fixed_aci)

    def test_vix_log_ou_positive_vov_leverage_and_vix3m_term_carry(self) -> None:
        # Generate realistic mean-reverting Log-OU VIX history
        rng = random.Random(2025)
        base_day = date(2025, 1, 2)
        vix_vals = [18.0]
        for _ in range(159):
            x_prev = math.log(vix_vals[-1])
            x_next = x_prev + 0.05 * (math.log(19.0) - x_prev) + rng.gauss(0.0, 0.065)
            vix_vals.append(max(9.0, min(80.0, math.exp(x_next))))

        def _to_bars(vals: list[float]) -> list[list[float | str]]:
            out = []
            for i, v in enumerate(vals):
                day = (base_day + timedelta(days=i)).isoformat()
                out.append([day, v, v * 1.03, v * 0.97, v, 0])
            return out

        # 1. Positive vol-of-vol leverage: identical history except final bar spikes UP vs drops DOWN
        vix_spike = list(vix_vals[:-1]) + [vix_vals[-2] * 1.22]
        vix_drop = list(vix_vals[:-1]) + [vix_vals[-2] * 0.82]
        cone_spike = risk_cones.build_vix_risk_cone(_to_bars(vix_spike), horizon=5, vix3m_close=20.0)
        cone_drop = risk_cones.build_vix_risk_cone(_to_bars(vix_drop), horizon=5, vix3m_close=20.0)

        self.assertEqual(cone_spike["leverage_sign"], "positive_vov_leverage")
        self.assertAlmostEqual(cone_spike["positive_vov_leverage_coeff"], 0.356, places=3)
        self.assertGreater(cone_spike["leverage_multiplier"], 1.0)
        self.assertLess(cone_drop["leverage_multiplier"], 1.0)
        self.assertGreater(cone_spike["vol_of_vol_daily"], cone_drop["vol_of_vol_daily"])
        self.assertGreater(cone_spike["forecast_h_vol_of_log_vix"], cone_drop["forecast_h_vol_of_log_vix"])

        # 2. VIX3M term carry: contango pulls median UP, backwardation pulls median DOWN
        vix_low_end = list(vix_vals[:-1]) + [14.0]
        cone_contango = risk_cones.build_vix_risk_cone(_to_bars(vix_low_end), horizon=5, vix3m_close=22.0)
        self.assertEqual(cone_contango["anchor_source"], "vix3m_term_structure")
        self.assertGreater(cone_contango["term_carry_log"], 0.0)
        self.assertGreater(cone_contango["cone_vix_level"]["p50"], 14.0)

        vix_high_end = list(vix_vals[:-1]) + [34.0]
        cone_backwardation = risk_cones.build_vix_risk_cone(_to_bars(vix_high_end), horizon=5, vix3m_close=22.0)
        self.assertLess(cone_backwardation["term_carry_log"], 0.0)
        self.assertLess(cone_backwardation["cone_vix_level"]["p50"], 34.0)

        # 3. Absent VIX3M falls back cleanly to rolling 60d mean
        cone_no_3m = risk_cones.build_vix_risk_cone(_to_bars(vix_vals), horizon=5)
        self.assertEqual(cone_no_3m["anchor_source"], "rolling_60d_mean")
        self.assertLess(cone_no_3m["cone_vix_level"]["p10"], cone_no_3m["cone_vix_level"]["p50"])
        self.assertLess(cone_no_3m["cone_vix_level"]["p50"], cone_no_3m["cone_vix_level"]["p90"])
        self.assertGreaterEqual(cone_no_3m["cvar_95_vix_level"], cone_no_3m["cone_vix_level"]["p95"])

        # 4. OU variance grows strictly slower than sqrt(h) random walk
        cone_20d = risk_cones.build_vix_risk_cone(_to_bars(vix_vals), horizon=20, vix3m_close=20.0)
        rw_20d_sigma = cone_20d["vol_of_vol_daily"] * math.sqrt(20.0)
        self.assertLess(cone_20d["forecast_h_vol_of_log_vix"], rw_20d_sigma)

        # 5. Short VIX history (< 30 bars) returns graceful refusal, no crash
        cone_short = risk_cones.build_vix_risk_cone(_to_bars(vix_vals[-9:]), horizon=5)
        self.assertEqual(cone_short["cone_tier"], "insufficient_history")
        self.assertIsNone(cone_short["cone"])


def _genuine_passing_gate_candidate() -> dict:
    """Fully compliant non-overlapping candidate (`n_eval=2520, horizon=5 => n_eff=504, dsr_n_obs=504`)."""
    n_eval = 2520
    loss_bench = [1.00 + 0.05 * math.sin(i * 0.7) for i in range(n_eval)]
    loss_model = [0.72 + 0.04 * math.sin(i * 0.7) for i in range(n_eval)]
    pit_u: list[float] = []
    n_blocks = n_eval // 5
    for block in range(n_blocks):
        u_val = (block + 0.5) / float(n_blocks)
        pit_u.extend([u_val] * 5)
    return {
        "pit_timestamp_ok": True,
        "pit_violations": 0,
        "pit_timestamps": [("2026-01-01T08:00:00+08:00", "2026-01-01T15:00:00+08:00")],
        "canary_full_series": [0.12, -0.34, 0.56, 0.78, -0.22],
        "canary_truncated_series": [0.12, -0.34, 0.56],
        "maturity_queue_enforced": True,
        "maturity_violations": 0,
        "horizon": 5,
        "n_eval": n_eval,
        "realized_vol_60d": [11.0, 14.5, 22.8, 16.0],
        "max_drawdown_pct": 14.2,
        "rate_shock_bp": 85.0,
        "vol_regimes_covered": 2,
        "alpha": 0.20,
        "coverage": 0.805,
        "pit_u_values": pit_u,
        "crps_skill": 0.14,
        "loss_model": loss_model,
        "loss_bench": loss_bench,
        "family_p_values": [0.002, 0.015, 0.040, 0.350, 0.620],
        "family_target_index": 0,
        "is_economic_signal": True,
        "sharpe_ratio": 2.30,
        "dsr_n_obs": 504,
        "m_trials": 5,
        "return_skewness": 0.0,
        "return_kurtosis": 3.0,
        "market_type": "a_etf",
        "gross_ann_return_pct": 14.5,
        "ann_vol_pct": 12.0,
        "ann_turnover": 2.0,
        "benchmark_sharpe": 0.60,
        "benchmark_ann_return_pct": 7.2,
        "perturbation_scores": {"0.8x": 0.85, "1.0x": 1.00, "1.2x": 0.90},
        "stress_mdd_pct": -14.0,
        "benchmark_stress_mdd_pct": -18.5,
    }


class P2ConvergenceAdversarialTests(unittest.TestCase):
    def test_scoring_crps_nan_out_of_range_and_near_duplicate_dt(self) -> None:
        valid_q = {0.05: -2.0, 0.50: 0.0, 0.95: 2.0}
        # NaN / Inf in y or quantiles MUST raise ValueError (NEVER silently return 0.0!)
        for bad_y in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                scoring.crps_continuous_from_quantiles(bad_y, valid_q)
        for bad_q in (
            {0.05: float("nan"), 0.50: 0.0, 0.95: 2.0},
            {0.05: -2.0, 0.50: float("inf"), 0.95: 2.0},
            {float("nan"): -1.0, 0.50: 0.0},
            {-0.05: -2.0, 0.50: 0.0, 0.95: 2.0},
            {0.05: -2.0, 0.50: 0.0, 1.05: 2.0},
        ):
            with self.assertRaises(ValueError):
                scoring.crps_continuous_from_quantiles(0.25, bad_q)

        # Near-duplicate tail alpha (dt <= 1e-9) treated as step jump (s = 0.0), preventing 5e10 blow-up!
        q_near_dup_left = {0.05: -2.0, 0.05 + 1e-12: -1.0, 0.50: 0.0, 0.95: 2.0}
        q_near_dup_right = {0.05: -2.0, 0.50: 0.0, 0.95 - 1e-12: 1.0, 0.95: 2.0}
        for q_nd in (q_near_dup_left, q_near_dup_right):
            for y in (-3.0, 0.0, 3.0):
                val = scoring.crps_continuous_from_quantiles(y, q_nd)
                self.assertTrue(math.isfinite(val))
                self.assertLess(val, 10.0, f"Near-duplicate dt blew up CRPS to {val}")

    def test_scoring_hh_hln_n_le_h_and_alternating_sign_block_means(self) -> None:
        # P0-3 reproduction: n=10, h=20 MUST NOT explode to t=-7.8e9!
        dm_short = scoring.diebold_mariano([0.5 + 0.01 * i for i in range(10)], [1.0] * 10, horizon=20)
        self.assertEqual(dm_short["hac_se"], 0.0)
        self.assertEqual(dm_short["dm_t_stat"], 0.0)
        self.assertEqual(dm_short["p_value"], 1.0)
        self.assertEqual(dm_short["hln_factor"], 1.0)
        self.assertEqual(dm_short["status"], "insufficient_effective_blocks")

        cw_short = scoring.clark_west_test(
            [0.1 * i for i in range(10)],
            [0.0] * 10,
            [0.05 * i for i in range(10)],
            horizon=20,
        )
        self.assertEqual(cw_short["hac_se"], 0.0)
        self.assertEqual(cw_short["cw_t_stat"], 0.0)
        self.assertEqual(cw_short["p_value"], 1.0)
        self.assertEqual(cw_short["p_value_one_sided"], 1.0)
        self.assertEqual(cw_short["hln_factor"], 1.0)
        self.assertEqual(cw_short["status"], "insufficient_effective_blocks")

        # n=15, h=10 -> n_eff_int = 1 < 2 -> same fail-closed insufficient_effective_blocks
        dm_one_block = scoring.diebold_mariano([0.5 + 0.01 * i for i in range(15)], [1.0] * 15, horizon=10)
        self.assertEqual(dm_one_block["dm_t_stat"], 0.0)
        self.assertEqual(dm_one_block["p_value"], 1.0)
        self.assertEqual(dm_one_block["status"], "insufficient_effective_blocks")

        # Alternating series with NEGATIVE full-sample mean (-0.02) starting positive (+0.48, -0.52, ...):
        # Consecutive disjoint block means MUST preserve mean=-0.02 and negative t-stat (NEVER sign flip!)
        n_alt = 40
        alt_neg_a = [(0.5 if i % 2 == 0 else -0.5) - 0.02 for i in range(n_alt)]
        alt_neg_b = [(-0.5 if i % 2 == 0 else 0.5) - 0.02 for i in range(n_alt)]
        bench = [2.0] * n_alt
        dm_a = scoring.diebold_mariano([2.0 + x for x in alt_neg_a], bench, horizon=2)
        dm_b = scoring.diebold_mariano([2.0 + x for x in alt_neg_b], bench, horizon=2)
        self.assertEqual(dm_a["variance_method"], "non_overlapping_block_fallback")
        self.assertEqual(dm_b["variance_method"], "non_overlapping_block_fallback")
        self.assertAlmostEqual(dm_a["mean_loss_diff"], -0.02, places=6)
        self.assertAlmostEqual(dm_b["mean_loss_diff"], -0.02, places=6)
        self.assertLess(dm_a["dm_t_stat"], 0.0)
        self.assertLess(dm_b["dm_t_stat"], 0.0)
        self.assertAlmostEqual(dm_a["dm_t_stat"], dm_b["dm_t_stat"], places=4)

    def test_scoring_dsr_nonnormal_moments_nan_and_zero_trial_variance_fallback(self) -> None:
        # Pearson-impossible moments (skew=5, kurt=3, SR=0.5) MUST NOT yield dsr=1.0!
        r1 = scoring.deflated_sharpe_ratio(0.5, 0.01, n_eff=100, m_trials=10, skewness=5.0, kurtosis=3.0)
        self.assertEqual(r1["dsr"], 0.0)
        self.assertFalse(r1["passes_95"])
        self.assertEqual(r1["status"], "invalid_nonnormal_moments")

        # Degenerate Mertens boundary (skew=2, kurt=5, SR=1.0 -> raw_vf = 0.0) MUST NOT yield dsr=1.0!
        r2 = scoring.deflated_sharpe_ratio(1.0, 0.01, n_eff=100, m_trials=10, skewness=2.0, kurtosis=5.0)
        self.assertEqual(r2["dsr"], 0.0)
        self.assertFalse(r2["passes_95"])
        self.assertEqual(r2["status"], "invalid_nonnormal_moments")

        # NaN / Inf inputs fail closed without crashing
        for kw in (
            {"sr_observed": float("nan"), "sr_trials_variance": 0.01, "n_eff": 100, "m_trials": 5},
            {"sr_observed": 0.2, "sr_trials_variance": float("nan"), "n_eff": 100, "m_trials": 5},
            {"sr_observed": 0.2, "sr_trials_variance": 0.01, "n_eff": 100, "m_trials": 5, "skewness": float("inf")},
            {"sr_observed": 0.2, "sr_trials_variance": 0.01, "n_eff": 100, "m_trials": 5, "kurtosis": float("nan")},
            {"sr_observed": 0.2, "sr_trials_variance": 0.01, "n_eff": float("nan"), "m_trials": 5},
        ):
            res = scoring.deflated_sharpe_ratio(**kw)
            self.assertEqual(res["dsr"], 0.0)
            self.assertFalse(res["passes_95"])
            self.assertEqual(res["status"], "invalid_non_finite_input")

        # m_trials > 1 with sr_trials_variance <= 0.0 falls back to null variance 1/(n_eff - 1) (NEVER sr0=0!)
        r_zero_var = scoring.deflated_sharpe_ratio(0.22, 0.0, n_eff=100, m_trials=20)
        r_null_var = scoring.deflated_sharpe_ratio(0.22, 1.0 / 99.0, n_eff=100, m_trials=20)
        self.assertGreater(r_zero_var["sr_benchmark_max"], 0.0)
        self.assertEqual(r_zero_var["sr_benchmark_max"], r_null_var["sr_benchmark_max"])
        self.assertEqual(r_zero_var["dsr"], r_null_var["dsr"])

    def test_risk_cones_truncation_canary_suspension_overflow_tier2_dtaci_vix3m_and_shared_helper(self) -> None:
        # 1. Bit-exact truncation canary even when a flat bar is appended at t0 + 10!
        bars_ohlc, _ = _make_ohlc_series(160, seed=91, flat_prefix=0)
        _, prices_full = risk_cones._validated_ohlc(bars_ohlc)
        t0 = 100
        prices_trunc = prices_full[: t0 + 1]
        prices_with_late_flat = list(prices_full)
        c_flat = prices_with_late_flat[t0 + 10][3]
        prices_with_late_flat[t0 + 10] = (c_flat, c_flat, c_flat, c_flat)

        vb_trunc = risk_cones.uniform_variance_operator(prices_trunc, burn_in=60)
        vb_full_flat = risk_cones.uniform_variance_operator(prices_with_late_flat, burn_in=60)
        self.assertEqual(vb_trunc["variance_mode"], "yang_zhang_ohlc")
        self.assertEqual(vb_full_flat["variance_mode"], "yang_zhang_to_close_ewma")
        for i in range(len(vb_trunc["var_5d"])):
            self.assertEqual(vb_trunc["var_5d"][i], vb_full_flat["var_5d"][i], f"Look-ahead leak at var_5d[{i}]")
            self.assertEqual(vb_trunc["var_22d"][i], vb_full_flat["var_22d"][i], f"Look-ahead leak at var_22d[{i}]")
            self.assertEqual(vb_trunc["ewma_94"][i], vb_full_flat["ewma_94"][i], f"Look-ahead leak at ewma_94[{i}]")

        # 2. 100d zero-return suspension streak + 50% jump MUST NOT overflow expm1!
        start_day = date(2024, 1, 2)
        susp_bars: list[list[float | str]] = []
        for i in range(100):
            d = (start_day + timedelta(days=i)).isoformat()
            susp_bars.append([d, 100.0, 100.0, 100.0, 100.0, 0])
        for i in range(100, 145):
            d = (start_day + timedelta(days=i)).isoformat()
            p = 150.0 * (1.0 + 0.005 * math.sin(i))
            susp_bars.append([d, p, p * 1.01, p * 0.99, p, 1000])
        cone_susp = risk_cones.build_risk_cone(susp_bars, horizon=5)
        self.assertEqual(cone_susp["status"], "ok")
        self.assertEqual(cone_susp["cone_return_pct"]["p50"], 0.0)
        for q_lbl, val in cone_susp["cone_return_pct"].items():
            self.assertTrue(math.isfinite(val), q_lbl)
            self.assertGreaterEqual(val, -100.0, q_lbl)
            self.assertLessEqual(val, 15000.0, f"Overflow on {q_lbl}: {val}")
        self.assertTrue(math.isfinite(cone_susp["cvar_05_pct"]))

        # 3. Tier 2 DtACI consistency: when calib_window/h < 15 even if total realized_residuals/h >= 15,
        #    adaptive_conformal_enabled == False AND dtaci_updates == 0 (zero wasted updates!).
        bars_380, _ = _make_ohlc_series(380, seed=55)
        t2_cons = risk_cones.build_risk_cone(bars_380, horizon=10, calib_window=120)
        self.assertEqual(t2_cons["tier_level"], 2)
        self.assertFalse(t2_cons["evaluation"]["adaptive_conformal_enabled"])
        self.assertEqual(t2_cons["evaluation"]["aci_scale"], 1.0)
        self.assertEqual(t2_cons["evaluation"]["dtaci_updates"], 0)

        # 4. Short optional vix3m_bars (< 3 bars) cleanly falls back to rolling_60d_mean without crashing!
        vix_bars, _ = _make_ohlc_series(90, seed=71, base_vol=0.05)
        for short_len in (1, 2):
            vix_res = risk_cones.build_vix_risk_cone(vix_bars, horizon=5, vix3m_bars=vix_bars[-short_len:])
            self.assertEqual(vix_res["status"], "ok")
            self.assertEqual(vix_res["anchor_source"], "rolling_60d_mean")

        # 5. Canonical shared apply_factor_to_cone locks eff_drift = 0.0 at ALL horizons under default vol_only,
        #    and only unlocks horizon > 5 when direction_mode == "promoted_directional" (never horizon <= 5!).
        base_cone = {
            "cone_return_pct": {"p05": -4.0, "p10": -3.0, "p25": -1.5, "p50": 0.0, "p75": 1.5, "p90": 3.0, "p95": 4.0},
            "cvar_05_pct": -5.2,
            "evaluation": {},
        }
        c5_vo = risk_cones.apply_factor_to_cone(base_cone, horizon=5, drift_pct=8.0, vol_mult=1.2, tail_skew=-0.1)
        c20_vo = risk_cones.apply_factor_to_cone(base_cone, horizon=20, drift_pct=8.0, vol_mult=1.2, tail_skew=-0.1)
        self.assertEqual(c5_vo["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertEqual(c5_vo["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(c20_vo["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertEqual(c20_vo["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(c20_vo["factor_adjusted"]["direction_mode"], "vol_only")
        c5_pro = risk_cones.apply_factor_to_cone(
            base_cone, horizon=5, drift_pct=8.0, vol_mult=1.2, tail_skew=-0.1, direction_mode="promoted_directional"
        )
        c20_pro = risk_cones.apply_factor_to_cone(
            base_cone, horizon=20, drift_pct=8.0, vol_mult=1.2, tail_skew=-0.1, direction_mode="promoted_directional"
        )
        self.assertEqual(c5_pro["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertAlmostEqual(c20_pro["factor_adjusted"]["eff_drift_pct"], 2.8, places=2)
        self.assertEqual(c20_pro["factor_adjusted"]["direction_mode"], "promoted_directional")

    def test_promotion_gate_deduplicated_and_all_13_goodhart_bypasses_and_nan_crashes_closed(self) -> None:
        # 0. Verify duplicated incomplete beta / private helpers are deleted from promotion_gate
        self.assertFalse(hasattr(promotion_gate, "_betacf"))
        self.assertFalse(hasattr(promotion_gate, "_regularized_incomplete_beta"))

        # Baseline genuinely passing candidate promotes cleanly
        base_ok = promotion_gate.evaluate_promotion_gate(_genuine_passing_gate_candidate())
        self.assertTrue(base_ok["promoted"], base_ok["failed_gates"])
        self.assertEqual(base_ok["tier"], "reader_promoted")

        def _assert_blocked(mutator, expected_gate: str, *, expect_shadow: bool = False) -> dict:
            cand = _genuine_passing_gate_candidate()
            mutator(cand)
            res = promotion_gate.evaluate_promotion_gate(cand)
            self.assertFalse(res["promoted"], f"Exploit unexpectedly passed! gate={expected_gate}")
            self.assertIn(expected_gate, res["failed_gates"], f"Expected {expected_gate} in {res['failed_gates']}")
            if expect_shadow:
                self.assertEqual(res["tier"], "shadow_suppressed")
            return res

        # Bypass 1 (G1): Omit pit_timestamp_ok -> default False, shadow_suppressed!
        _assert_blocked(lambda c: c.pop("pit_timestamp_ok"), "G1_pit_canary", expect_shadow=True)

        # Bypass 2 (G2): horizon <= 0 or n_eval <= 0 -> shadow_suppressed (no clamping to 1!)
        _assert_blocked(lambda c: c.update(horizon=0), "G2_effective_sample_and_regimes", expect_shadow=True)
        _assert_blocked(lambda c: c.update(horizon=-5), "G2_effective_sample_and_regimes", expect_shadow=True)
        _assert_blocked(lambda c: c.update(n_eval=0), "G2_effective_sample_and_regimes", expect_shadow=True)

        # Bypass 3 (G2): vol_regimes_covered = 0 MUST NOT fall back to 2 via Python `or`!
        _assert_blocked(lambda c: c.update(vol_regimes_covered=0), "G2_effective_sample_and_regimes")

        # Bypass 4 (G3): Spoofed n_eff=1 cannot widen coverage tolerance for bad coverage=0.35!
        _assert_blocked(lambda c: c.update(n_eff=1, coverage=0.35), "G3_calibration_and_scoring")

        # Bypass 5 & NaN Crash 2 (G3): NaN in pit_u_values fails closed to shadow_suppressed!
        def _inject_pit_nan(c: dict) -> None:
            c["pit_u_values"] = list(c["pit_u_values"])
            c["pit_u_values"][0] = float("nan")

        _assert_blocked(_inject_pit_nan, "G3_calibration_and_scoring", expect_shadow=True)
        ks_nan = promotion_gate.kolmogorov_smirnov_uniform([0.1, float("nan"), 0.5, 0.7, 0.9], stride=1)
        self.assertFalse(ks_nan["passed"])

        # Bypass 6 (G4): Invalid / zero / negative / missing m_trials or m_family rejected!
        _assert_blocked(lambda c: c.update(m_trials=0), "G4_skill_and_multiple_testing")
        _assert_blocked(lambda c: c.update(m_trials=-5), "G4_skill_and_multiple_testing")
        _assert_blocked(lambda c: c.pop("m_trials"), "G4_skill_and_multiple_testing")
        _assert_blocked(lambda c: c.update(m_family=0), "G4_skill_and_multiple_testing")
        _assert_blocked(
            lambda c: (c.pop("family_p_values"), c.pop("m_family", None)),
            "G4_skill_and_multiple_testing",
        )

        # Bypass 7 (G4): Omitted skill_positive with raw dm_p_value defaults to False!
        def _omit_skill_pos(c: dict) -> None:
            c.pop("loss_model")
            c.pop("loss_bench")
            c["dm_p_value"] = 0.001

        _assert_blocked(_omit_skill_pos, "G4_skill_and_multiple_testing")

        # Bypass 8 (G4): Spoofed bh_q_value < min(1, p_skill * m_family) without family_p_values rejected!
        def _spoof_bh_q(c: dict) -> None:
            c.pop("loss_model")
            c.pop("loss_bench")
            c.pop("family_p_values")
            c["dm_p_value"] = 0.02
            c["skill_positive"] = True
            c["m_family"] = 10
            c["bh_q_value"] = 0.001

        g4_bh = _assert_blocked(_spoof_bh_q, "G4_skill_and_multiple_testing")
        self.assertGreaterEqual(g4_bh["gates"]["G4_skill_and_multiple_testing"]["bh_q_value"], 0.20)

        # Bypass 9 (G4): Spoofed dsr_n_obs = 100000 or overlapping n_eval = 2520 > n_eff = 504 rejected!
        res_100k = _assert_blocked(lambda c: c.update(dsr_n_obs=100000), "G4_skill_and_multiple_testing")
        self.assertFalse(res_100k["gates"]["G4_skill_and_multiple_testing"]["dsr_detail"]["passed"])
        res_overlap = _assert_blocked(lambda c: c.update(dsr_n_obs=2520), "G4_skill_and_multiple_testing")
        self.assertFalse(res_overlap["gates"]["G4_skill_and_multiple_testing"]["dsr_detail"]["passed"])

        # Bypass 10 (G4): Impossible non-normal moments in DSR fail closed (never dsr=1.0!)
        _assert_blocked(
            lambda c: c.update(return_skewness=5.0, return_kurtosis=3.0),
            "G4_skill_and_multiple_testing",
        )

        # Bypass 11 (G5): Undercutting statutory friction floors or negative turnover rejected!
        _assert_blocked(
            lambda c: c.update(market_type="hk_southbound", trade_cost_bps=0.0),
            "G5_net_economic_feasibility",
        )
        _assert_blocked(
            lambda c: c.update(market_type="hk_southbound", div_wht_rate=0.0),
            "G5_net_economic_feasibility",
        )
        _assert_blocked(
            lambda c: c.update(market_type="us_offshore", cgt_rate=0.0),
            "G5_net_economic_feasibility",
        )
        _assert_blocked(lambda c: c.update(ann_turnover=-10.0), "G5_net_economic_feasibility")

        # Bypass 12 (G5): Signed cvar_beat rejects spoofed bench_cvar=+5.0 vs net_cvar=-1.0,
        #                 and positions CGT applies to net positive gain without daily-clipping distortion!
        _assert_blocked(
            lambda c: c.update(
                gross_ann_return_pct=5.0,
                benchmark_sharpe=0.80,
                benchmark_ann_return_pct=4.5,
                net_cvar_05_pct=-1.0,
                benchmark_cvar_05_pct=5.0,
            ),
            "G5_net_economic_feasibility",
        )
        # Consistent CGT on oscillating positive-net series: 20% CGT reduces +gain by ~20%, never turns into -24% loss!
        osc_rets = [0.0102 if i % 2 == 0 else -0.0098 for i in range(252)]
        osc_pos = [1.0] * 252
        g5_cgt = promotion_gate.gate5_net_economic_feasibility(
            {
                "market_type": "us_offshore",
                "positions": osc_pos,
                "period_returns": osc_rets,
                "benchmark_sharpe": 0.0,
                "benchmark_ann_return_pct": 0.0,
            }
        )
        self.assertGreater(g5_cgt["net_ann_return_1x_pct"], 0.0)
        self.assertGreater(g5_cgt["net_sharpe_1x"], 0.0)

        # Bypass 13 (G6): All-negative perturbation scores rejected (`base_score > 0.0` required!)
        _assert_blocked(
            lambda c: c.update(perturbation_scores={"0.8x": -0.90, "1.0x": -1.00, "1.2x": -0.95}),
            "G6_stress_and_perturbation_stability",
        )

        # NaN Crash 1: NaN / Inf in integer-parsed G2/G4 fields MUST fail closed to shadow_suppressed, NEVER raise!
        for bad_field in (
            {"horizon": float("nan")},
            {"n_eval": float("nan")},
            {"vol_regimes_covered": float("nan")},
            {"m_trials": float("nan")},
            {"m_family": float("nan")},
            {"dsr_n_obs": float("inf")},
        ):
            cand = _genuine_passing_gate_candidate()
            cand.update(bad_field)
            res = promotion_gate.evaluate_promotion_gate(cand)
            self.assertFalse(res["promoted"], f"NaN field {bad_field} promoted!")
            self.assertEqual(res["tier"], "shadow_suppressed", f"NaN field {bad_field} not shadow_suppressed!")


class Wave2TrackCRiskConesAndScoringTests(unittest.TestCase):
    def test_pit_cdf_from_quantiles_matches_crps_derivative_and_bounds(self) -> None:
        q_t6 = dict(risk_cones._T6_UNIT_QUANTILES)
        eps = 1e-6
        for y in (-3.2, -1.5865, -0.9, 0.0, 0.72, 1.5865, 2.8):
            u = scoring.pit_cdf_from_quantiles(y, q_t6)
            self.assertGreater(u, 0.0)
            self.assertLess(u, 1.0)
            if y not in (-1.5865, 1.5865):
                deriv = (
                    scoring.crps_continuous_from_quantiles(y + eps, q_t6)
                    - scoring.crps_continuous_from_quantiles(y - eps, q_t6)
                ) / (2.0 * eps)
                self.assertAlmostEqual(deriv, 2.0 * u - 1.0, places=5, msg=f"Mismatch at y={y}")

        # Monotone increasing across grid & strict (0, 1) bounds on extreme values
        us = [scoring.pit_cdf_from_quantiles(v, q_t6) for v in (-1e4, -5.0, -1.0, 0.0, 1.0, 5.0, 1e4)]
        self.assertEqual(us, sorted(us))
        self.assertTrue(all(0.0 < u < 1.0 for u in us))
        self.assertAlmostEqual(scoring.pit_cdf_from_quantiles(1.0, {0.5: 1.0}), 0.5, places=6)
        with self.assertRaises(ValueError):
            scoring.pit_cdf_from_quantiles(float("nan"), q_t6)

    def test_stationary_block_bootstrap_ci_auto_block_and_serial_correlation(self) -> None:
        rng = random.Random(1234)
        # 1. Strong negative loss differential (model clearly beats benchmark) -> CI strictly < 0
        diffs_beat = [-0.25 + rng.gauss(0.0, 0.15) for _ in range(180)]
        ci_beat = scoring.stationary_block_bootstrap_ci(diffs_beat, alpha=0.05, n_boot=600, seed=42)
        self.assertTrue(ci_beat["auto_block_len"])
        self.assertGreaterEqual(ci_beat["expected_block_len"], 1.0)
        self.assertLess(ci_beat["ci_high"], 0.0)
        self.assertTrue(ci_beat["ci_excludes_zero"])
        self.assertLess(ci_beat["p_value"], 0.05)

        # Deterministic seed reproducibility
        ci_beat_2 = scoring.stationary_block_bootstrap_ci(diffs_beat, alpha=0.05, n_boot=600, seed=42)
        self.assertEqual(ci_beat, ci_beat_2)

        # 2. Persistent AR(1) series selects larger block length & wider bootstrap SE than i.i.d. same-var series
        ar_series: list[float] = [0.0]
        for _ in range(299):
            ar_series.append(0.85 * ar_series[-1] + rng.gauss(0.0, 0.5))
        ar_mean = sum(ar_series) / len(ar_series)
        ar_std = math.sqrt(sum((x - ar_mean) ** 2 for x in ar_series) / (len(ar_series) - 1))
        iid_series = [rng.gauss(0.0, ar_std) for _ in range(len(ar_series))]
        ci_ar = scoring.stationary_block_bootstrap_ci(ar_series, n_boot=500, seed=7)
        ci_iid = scoring.stationary_block_bootstrap_ci(iid_series, n_boot=500, seed=7)
        self.assertGreater(ci_ar["expected_block_len"], ci_iid["expected_block_len"])
        self.assertGreater(ci_ar["boot_se"], ci_iid["boot_se"])

    def test_daily_1d_var_vs_var_5d_harq_rwc_asset_class_and_pit_u_emission(self) -> None:
        bars_600, _ = _make_ohlc_series(600, seed=88, garch=True)
        _, prices = risk_cones._validated_ohlc(bars_600)
        vb = risk_cones.uniform_variance_operator(prices, burn_in=60)
        self.assertIn("daily_1d_var", vb)
        self.assertIn("var_5d", vb)
        # True single-day variance is distinct from 5-day smoothed variance (eliminates double smoothing!)
        self.assertNotEqual(vb["daily_1d_var"], vb["var_5d"])
        rv_rs, rets_rs = risk_cones.rogers_satchell_daily_var(bars_600)
        self.assertEqual(rv_rs, vb["daily_1d_var"])
        self.assertEqual(rets_rs, vb["log_rets"])

        # HARQ quarticity attenuation shrinks noisy jump spikes cleanly
        calm_sq = [0.0001] * 22
        spike_sq = [0.0001] * 21 + [0.025]
        self.assertAlmostEqual(risk_cones.harq_quarticity_attenuation(calm_sq), 1.0, places=4)
        self.assertLess(risk_cones.harq_quarticity_attenuation(spike_sq), 0.70)

        # Asset-class signed SHAR leverage (gold/commodity/rates) + RWC + pit_u_values emission
        cone_gold = risk_cones.walkforward_conformal_risk_cone(
            bars_600, horizon=5, asset_class="gold", use_rwc=True
        )
        cone_rates = risk_cones.walkforward_conformal_risk_cone(
            bars_600, horizon=5, asset_class="rates", use_rwc=False
        )
        self.assertEqual(len(cone_gold["har_ridge_weights"]), 6)
        self.assertEqual(len(cone_rates["har_ridge_weights"]), 6)
        self.assertTrue(cone_gold["evaluation"]["rwc_enabled"])
        self.assertEqual(cone_gold["evaluation"]["asset_class"], "gold")
        self.assertEqual(cone_rates["evaluation"]["asset_class"], "rates")
        pit_u = cone_gold["evaluation"]["pit_u_values"]
        self.assertEqual(len(pit_u), cone_gold["evaluation"]["samples"])
        self.assertTrue(all(0.0 < u < 1.0 for u in pit_u))
        ks = promotion_gate.kolmogorov_smirnov_uniform(pit_u, stride=5)
        self.assertGreaterEqual(ks["n_non_overlapping"], 50)
        self.assertFalse(ks["has_nan_inf"])

    def test_improved_live_cn10y_and_commodity_xau_oil_hg_crps_skill(self) -> None:
        from pathlib import Path
        from scripts.models_v2 import commodity_valuation, fixed_income_valuation

        repo = Path(__file__).resolve().parent.parent
        fi = fixed_income_valuation.evaluate_fixed_income_panoramic(repo, include_backtest=True)
        cn10_20d = fi["layer5_pit_backtest"]["rates_pit_backtest"]["CN10Y"]["20d"]
        cn10_5d = fi["layer5_pit_backtest"]["rates_pit_backtest"]["CN10Y"]["5d"]
        # Dramatic recovery from -16.6% (20d) & -0.69% (5d) after fixing unscaled ACI + 4-stacked over-inflation
        self.assertGreater(cn10_20d["dm_vs_rw_crps"]["skill_pct"], -3.0)
        self.assertGreater(cn10_5d["dm_vs_rw_crps"]["skill_pct"], -0.5)
        self.assertEqual(len(cn10_20d["pit_u_values"]), cn10_20d["samples"])

        cm = commodity_valuation.evaluate_commodities_panoramic(repo, include_backtest=True)
        t5 = {t["id"]: t for t in cm["causal_backtest"]["horizon_5d"]["targets"]}
        t20 = {t["id"]: t for t in cm["causal_backtest"]["horizon_20d"]["targets"]}
        # Dramatic recovery from -5.63%/-8.22% (XAU), -1.92%/-4.36% (OIL), -1.43%/-14.45% (HG)
        self.assertGreater(t5["cmd_XAU"]["crps_skill_vs_rw_pct"], -2.5)
        self.assertGreater(t20["cmd_XAU"]["crps_skill_vs_rw_pct"], -3.0)
        self.assertGreater(t5["cmd_OIL"]["crps_skill_vs_rw_pct"], -1.0)
        self.assertGreater(t20["cmd_OIL"]["crps_skill_vs_rw_pct"], -3.5)
        self.assertGreater(t5["cmd_HG"]["crps_skill_vs_rw_pct"], 0.0)
        self.assertGreater(t20["cmd_HG"]["crps_skill_vs_rw_pct"], -2.0)
        self.assertEqual(len(t20["cmd_XAU"]["pit_u_values"]), t20["cmd_XAU"]["n_obs"])


class HighOrderRiskConeConditioningTests(unittest.TestCase):
    """PR-3A: PIT VRP, Scheduled Event Variance, 5-Axis Ridge Vol Conditioning & Long-History Stitching."""

    def test_pit_vrp_vol_adjustment_causality_benchmarks_and_no_fabrication(self) -> None:
        base = date(2026, 1, 2)
        iv_hist = [[(base + timedelta(days=i)).isoformat(), 18.0 + 0.1 * (i % 5)] for i in range(40)]
        rv_hist = [[(base + timedelta(days=i)).isoformat(), 15.0 + 0.1 * (i % 4)] for i in range(40)]
        cutoff = (base + timedelta(days=39)).isoformat()

        # Missing IV or RV returns exact neutral 1.0 (NEVER fabricates IV!)
        self.assertEqual(risk_cones.compute_pit_vrp_vol_adjustment(None, rv_hist, as_of_date=cutoff), 1.0)
        self.assertEqual(risk_cones.compute_pit_vrp_vol_adjustment([], rv_hist, as_of_date=cutoff), 1.0)
        self.assertEqual(risk_cones.compute_pit_vrp_vol_adjustment(iv_hist, None, as_of_date=cutoff), 1.0)
        # All observations strictly in the future -> neutral 1.0
        self.assertEqual(
            risk_cones.compute_pit_vrp_vol_adjustment(iv_hist, rv_hist, as_of_date="2025-12-31"),
            1.0,
        )

        # Bit-exact truncation invariance: adding wild future spike after as_of_date changes NOTHING
        m_clean = risk_cones.compute_pit_vrp_vol_adjustment(iv_hist, rv_hist, as_of_date=cutoff, instrument="VIX")
        iv_future = iv_hist + [[(base + timedelta(days=40)).isoformat(), 95.0]]
        rv_future = rv_hist + [[(base + timedelta(days=40)).isoformat(), 5.0]]
        m_future = risk_cones.compute_pit_vrp_vol_adjustment(iv_future, rv_future, as_of_date=cutoff, instrument="VIX")
        self.assertEqual(m_clean, m_future)

        # Elevated IV vs RV (stress) > 1.0; depressed IV vs RV < 1.0; supports GVZ, OVX, VHSI
        for sym in ("VIX", "GVZ", "OVX", "VHSI"):
            iv_hi = iv_hist[:-1] + [[cutoff, 38.0]]
            iv_lo = iv_hist[:-1] + [[cutoff, 10.0]]
            rv_mid = rv_hist[:-1] + [[cutoff, 16.0]]
            m_hi = risk_cones.compute_pit_vrp_vol_adjustment(iv_hi, rv_mid, as_of_date=cutoff, instrument=sym)
            m_lo = risk_cones.compute_pit_vrp_vol_adjustment(iv_lo, rv_mid, as_of_date=cutoff, instrument=sym)
            self.assertGreater(m_hi, 1.15, sym)
            self.assertLess(m_lo, 0.95, sym)
            self.assertLessEqual(m_hi, 1.55)
            self.assertGreaterEqual(m_lo, 0.75)

        # VIX/VIX3M backwardation increases multiplier vs contango
        vix_now = [[cutoff, 24.0]]
        rv_now = [[cutoff, 18.0]]
        m_back = risk_cones.compute_pit_vrp_vol_adjustment(
            vix_now, rv_now, as_of_date=cutoff, term_iv_series=[[cutoff, 20.0]], instrument="VIX"
        )
        m_cont = risk_cones.compute_pit_vrp_vol_adjustment(
            vix_now, rv_now, as_of_date=cutoff, term_iv_series=[[cutoff, 29.0]], instrument="VIX"
        )
        self.assertGreater(m_back, m_cont)

        # Stale IV vs RV date mismatch (>10 days) returns neutral 1.0
        stale_iv = [[(base + timedelta(days=10)).isoformat(), 42.0]]
        fresh_rv = [[cutoff, 15.0]]
        self.assertEqual(
            risk_cones.compute_pit_vrp_vol_adjustment(stale_iv, fresh_rv, as_of_date=cutoff, instrument="VIX"),
            1.0,
        )
        # Decimal RV (e.g. 0.16) produces identical result to percentage-point RV (16.0)
        rv_dec_hist = [[d, v / 100.0] for d, v in rv_hist[:-1]] + [[cutoff, 0.16]]
        rv_pct_hist = rv_hist[:-1] + [[cutoff, 16.0]]
        iv_stress = iv_hist[:-1] + [[cutoff, 38.0]]
        self.assertEqual(
            risk_cones.compute_pit_vrp_vol_adjustment(iv_stress, rv_dec_hist, as_of_date=cutoff, instrument="VIX"),
            risk_cones.compute_pit_vrp_vol_adjustment(iv_stress, rv_pct_hist, as_of_date=cutoff, instrument="VIX"),
        )

    def test_scheduled_event_variance_multiplier_pit_window_and_cap(self) -> None:
        as_of = "2026-12-10"
        events = [
            # Inside (2026-12-10, 2026-12-15] with valid known_at <= as_of -> counted
            {"event_id": "fomc_dec", "date_cst": "2026-12-12", "title": "FOMC Rate Decision", "known_at": "2026-11-01"},
            # Same-day event (== as_of) -> excluded from (as_of, as_of + h]
            {"event_id": "same_day", "date_cst": "2026-12-10", "title": "CPI Release", "known_at": "2026-11-01"},
            # Future known_at > as_of -> strict PIT exclusion!
            {"event_id": "future_leak", "date_cst": "2026-12-13", "title": "PBOC LPR", "known_at": "2026-12-11"},
            # Missing known_at -> fail-closed exclusion!
            {"event_id": "no_known", "date_cst": "2026-12-14", "title": "NFP Payrolls"},
            # Beyond 5 trading-session window from Thu 2026-12-10 (ends Thu 2026-12-17) -> excluded for h=5, included for h=20
            {"event_id": "later_cpi", "date_cst": "2026-12-18", "title": "US CPI", "known_at": "2026-11-01"},
        ]
        m5 = risk_cones.scheduled_event_variance_multiplier(as_of, 5, events)
        self.assertAlmostEqual(m5, 1.0 + 0.65 / 5.0, places=4)
        # Longer horizon dilutes single-event jump variance smoothly
        m20 = risk_cones.scheduled_event_variance_multiplier(as_of, 20, {"events": events})
        self.assertAlmostEqual(m20, 1.0 + (0.65 + 0.65) / 20.0, places=4)
        self.assertLess(m20, m5)
        # Empty calendar -> exact 1.0
        self.assertEqual(risk_cones.scheduled_event_variance_multiplier(as_of, 5, []), 1.0)
        # Stacked events are capped defensively at 1.45
        stacked = [
            {"event_id": f"e{i}", "date_cst": f"2026-12-{11 + (i % 4):02d}", "title": kw, "known_at": "2026-10-01"}
            for i, kw in enumerate(("FOMC", "CPI", "NFP", "PBOC LPR", "NVDA Earnings"))
        ]
        m_cap = risk_cones.scheduled_event_variance_multiplier(as_of, 5, stacked)
        self.assertEqual(m_cap, 1.45)

        # Friday -> next Thursday FOMC (5 trading sessions) & Friday -> Monday (1 trading session)
        fri = "2026-12-11"
        fri_events = [
            {"event_id": "mon_cpi", "date_cst": "2026-12-14", "title": "US CPI", "known_at": "2026-11-01"},
            {"event_id": "thu_fomc", "date_cst": "2026-12-17", "title": "FOMC Rate Decision", "known_at": "2026-11-01"},
        ]
        self.assertAlmostEqual(
            risk_cones.scheduled_event_variance_multiplier(fri, 5, fri_events),
            1.0 + (0.65 + 0.65) / 5.0,
            places=4,
        )
        self.assertEqual(
            risk_cones.scheduled_event_variance_multiplier(fri, 1, [fri_events[0]]),
            1.45,
        )
        self.assertEqual(
            risk_cones.scheduled_event_variance_multiplier(fri, 1, [fri_events[1]]),
            1.0,
        )

        # Fail closed when as_of_date is tz-aware and known_at is a naive ISO datetime
        aware_as_of = "2026-12-11T18:00:00+08:00"
        naive_known = [{"event_id": "naive_ev", "date_cst": "2026-12-17", "title": "FOMC", "known_at": "2026-12-10T09:00:00"}]
        aware_known = [{"event_id": "aware_ev", "date_cst": "2026-12-17", "title": "FOMC", "known_at": "2026-12-10T09:00:00+08:00"}]
        self.assertEqual(risk_cones.scheduled_event_variance_multiplier(aware_as_of, 5, naive_known), 1.0)
        self.assertAlmostEqual(
            risk_cones.scheduled_event_variance_multiplier(aware_as_of, 5, aware_known),
            1.0 + 0.65 / 5.0,
            places=4,
        )

    def test_ridge_vol_conditioning_causal_clamping_and_min_samples(self) -> None:
        rng = random.Random(2026)
        hist_dicts: list[dict[str, float]] = []
        rv_targets: list[float] = []
        for _ in range(80):
            ax = {
                "global_usd_liquidity": rng.gauss(0.0, 1.0),
                "china_credit_policy": rng.gauss(0.0, 1.0),
                "inflation_real_rates": rng.gauss(0.0, 1.0),
                "cross_asset_vol_stress": rng.gauss(0.0, 1.0),
                "global_growth_capex_supply": rng.gauss(0.0, 1.0),
            }
            # True vol rises strongly with cross_asset_vol_stress
            rv = 16.0 * math.exp(0.28 * ax["cross_asset_vol_stress"] + rng.gauss(0.0, 0.04))
            hist_dicts.append(ax)
            rv_targets.append(rv)

        # Insufficient samples (< 30) -> exact neutral 1.0
        self.assertEqual(
            risk_cones.ridge_vol_conditioning(hist_dicts[:29], rv_targets[:29], hist_dicts[-1]),
            1.0,
        )
        # High vol stress -> multiplier > 1.0; low vol stress -> multiplier < 1.0; bounded in [0.75, 1.50]
        high_ax = {k: 0.0 for k in hist_dicts[0]}
        high_ax["cross_asset_vol_stress"] = 2.5
        low_ax = {k: 0.0 for k in hist_dicts[0]}
        low_ax["cross_asset_vol_stress"] = -2.5
        m_high = risk_cones.ridge_vol_conditioning(hist_dicts, rv_targets, high_ax, ridge_lambda=5.0)
        m_low = risk_cones.ridge_vol_conditioning(hist_dicts, rv_targets, low_ax, ridge_lambda=5.0)
        self.assertGreater(m_high, 1.15)
        self.assertLess(m_low, 0.88)
        self.assertLessEqual(m_high, 1.50)
        self.assertGreaterEqual(m_low, 0.75)

        # Sequence (5-tuple) input form works identically
        seq_hist = [[d[k] for k in sorted(d)] for d in hist_dicts]
        seq_hi = [high_ax[k] for k in sorted(high_ax)]
        self.assertEqual(
            risk_cones.ridge_vol_conditioning(seq_hist, rv_targets, seq_hi, ridge_lambda=5.0),
            m_high,
        )

    def test_stitch_long_history_bars_split_adjustment_and_tier1_20d_upgrade(self) -> None:
        full_bars, _ = _make_ohlc_series(650, seed=404)
        primary = full_bars[-150:]  # Short 150d shard alone -> Tier 2 (N_eff < 20 on 20d)
        # Supplemental 550 bars with 50d overlap, scaled 0.5x (simulating a 2:1 split basis difference)
        # plus a strictly future bar that MUST NEVER be appended!
        supp_split = [
            [b[0], b[1] * 0.5, b[2] * 0.5, b[3] * 0.5, b[4] * 0.5, b[5]]
            for b in full_bars[:550]
        ] + [["2099-01-01", 999.0, 999.0, 999.0, 999.0, 0]]

        stitched = risk_cones.stitch_long_history_bars(primary, supp_split, min_target_bars=600)
        self.assertEqual(len(stitched), 650)
        self.assertEqual(stitched[-1][0], primary[-1][0])  # Future bar excluded
        # Zero price cliff across stitch boundary (index 499 -> 500 matches original full_bars!)
        self.assertAlmostEqual(stitched[499][4], full_bars[499][4], places=4)
        self.assertEqual(stitched[500][4], full_bars[500][4])

        # Stitched 650-bar series unlocks Tier 1 on 20d cone (`N_eff >= 20`)!
        cone_20d = risk_cones.build_risk_cone(stitched, horizon=20)
        self.assertEqual(cone_20d["tier_level"], 1)
        self.assertEqual(cone_20d["cone_tier"], "log_har_ewma_dtaci")

        # Mismatched instrument on overlap (inconsistent ratios) fails closed -> returns primary only
        supp_bad = [[b[0], b[4] * (1.0 + 0.15 * (i % 3))] for i, b in enumerate(full_bars[:550])]
        failed_stitch = risk_cones.stitch_long_history_bars(primary, supp_bad, min_target_bars=600)
        self.assertEqual(len(failed_stitch), len(primary))

        # Subtle 3% back-adjustment ratio (inside [0.95, 1.05]) scales cleanly with zero boundary jump!
        supp_3pct = [
            [b[0], b[1] / 1.03, b[2] / 1.03, b[3] / 1.03, b[4] / 1.03, b[5]]
            for b in full_bars[:550]
        ]
        stitched_3pct = risk_cones.stitch_long_history_bars(primary, supp_3pct, min_target_bars=600)
        self.assertEqual(len(stitched_3pct), 650)
        self.assertAlmostEqual(stitched_3pct[499][4], full_bars[499][4], places=4)
        self.assertEqual(stitched_3pct[500][4], full_bars[500][4])

        # Extreme scale mismatch outside [0.05, 20.0] fails closed -> returns primary only
        supp_extreme = [[b[0], b[1] * 0.01, b[2] * 0.01, b[3] * 0.01, b[4] * 0.01, b[5]] for b in full_bars[:550]]
        self.assertEqual(
            len(risk_cones.stitch_long_history_bars(primary, supp_extreme, min_target_bars=600)),
            len(primary),
        )

    def test_build_risk_cone_conditioning_multipliers_default_exact_and_scaling(self) -> None:
        bars_200, _ = _make_ohlc_series(200, seed=505)
        base = risk_cones.build_risk_cone(bars_200, horizon=5)
        explicit_default = risk_cones.build_risk_cone(
            bars_200, horizon=5, vrp_mult=1.0, event_var_mult=1.0, axis_vol_mult=1.0
        )
        self.assertEqual(base, explicit_default)
        self.assertEqual(base["conditioning_multipliers"]["combined_vol_mult"], 1.0)

        widened = risk_cones.build_risk_cone(
            bars_200, horizon=5, vrp_mult=1.10, event_var_mult=1.21, axis_vol_mult=1.05
        )
        # combined = 1.10 * sqrt(1.21) * 1.05 = 1.10 * 1.10 * 1.05 = 1.2705
        self.assertAlmostEqual(widened["conditioning_multipliers"]["combined_vol_mult"], 1.2705, places=4)
        self.assertGreater(widened["forecast_ann_vol_pct"], base["forecast_ann_vol_pct"])
        self.assertGreater(widened["cone_return_pct"]["p90"], base["cone_return_pct"]["p90"])
        self.assertLess(widened["cone_return_pct"]["p10"], base["cone_return_pct"]["p10"])
        self.assertEqual(widened["cone_return_pct"]["p50"], 0.0)


if __name__ == "__main__":
    unittest.main()

"""Phase P1-D tests: Incremental O(p^2) Gram Ridge, true MTM holdings turnover,
shared read-only `_site` fixture, and CI `<4 min` workflow invariants.
"""

from __future__ import annotations

import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_site, lint_site  # noqa: E402
from scripts.models_v2 import multifactor_ridge as mr  # noqa: E402
from tests import _site_fixture  # noqa: E402


class TestIncrementalGramRidge(unittest.TestCase):
    def test_expanding_window_matches_bruteforce_bit_accurately(self) -> None:
        rng = random.Random(101)
        n_obs, p = 180, 8
        X = [[1.0] + [rng.gauss(0.0, 1.0) for _ in range(p - 1)] for _ in range(n_obs)]
        beta_true = [0.02] + [rng.uniform(-0.4, 0.4) for _ in range(p - 1)]
        y = [sum(a * b for a, b in zip(row, beta_true)) + rng.gauss(0.0, 0.15) for row in X]

        for penalize_intercept in (False, True):
            with self.subTest(penalize_intercept=penalize_intercept):
                gram = mr.IncrementalGramRidge(
                    p,
                    alpha=12.5,
                    penalize_intercept=penalize_intercept,
                )
                max_diff = 0.0
                for idx in range(n_obs):
                    gram.add(X[idx], y[idx])
                    if idx >= p + 5:
                        w_inc = gram.solve()
                        w_bf = mr.fit_ridge(
                            X[: idx + 1],
                            y[: idx + 1],
                            alpha=12.5,
                            penalize_intercept=penalize_intercept,
                        )
                        step_diff = max(abs(a - b) for a, b in zip(w_inc, w_bf))
                        max_diff = max(max_diff, step_diff)
                self.assertEqual(gram.n_obs, n_obs)
                self.assertLess(max_diff, 1e-10, f"Expanding max_abs_diff={max_diff}")

                # Per-call alpha override matches fit_ridge exactly
                w_override = gram.solve(alpha=50.0)
                w_bf_override = mr.fit_ridge(X, y, alpha=50.0, penalize_intercept=penalize_intercept)
                self.assertLess(max(abs(a - b) for a, b in zip(w_override, w_bf_override)), 1e-10)

                # Exposed xtx is strictly symmetric
                xtx = gram.xtx
                for i in range(p):
                    for j in range(p):
                        self.assertEqual(xtx[i][j], xtx[j][i])

    def test_rolling_window_and_manual_remove_with_periodic_resync(self) -> None:
        rng = random.Random(2026)
        n_obs, window, p = 650, 80, 6
        X = [[1.0] + [rng.gauss(0.0, 1.0) for _ in range(p - 1)] for _ in range(n_obs)]
        # Inject extreme-scale observations early so cancellation drift would occur without periodic resync
        X[5] = [1.0, 5000.0, -4000.0, 3000.0, -2000.0, 1000.0]
        X[10] = [1.0, -5000.0, 4000.0, -3000.0, 2000.0, -1000.0]
        beta_true = [0.01, 0.35, -0.25, 0.15, -0.10, 0.20]
        y = [sum(a * b for a, b in zip(row, beta_true)) + rng.gauss(0.0, 0.2) for row in X]

        # 1. Built-in rolling window mode
        gram_auto = mr.IncrementalGramRidge(p, alpha=15.0, window=window, resync_interval=250)
        max_diff_auto = 0.0
        for idx in range(n_obs):
            gram_auto.add(X[idx], y[idx])
            if idx >= window - 1:
                w_inc = gram_auto.solve()
                w_bf = mr.fit_ridge(X[idx - window + 1 : idx + 1], y[idx - window + 1 : idx + 1], alpha=15.0)
                max_diff_auto = max(max_diff_auto, max(abs(a - b) for a, b in zip(w_inc, w_bf)))
        self.assertGreaterEqual(gram_auto.resync_count, 2)
        self.assertEqual(gram_auto.n_obs, window)
        self.assertLess(max_diff_auto, 1e-10, f"Auto-rolling max_abs_diff={max_diff_auto}")

        # 2. Manual add() + remove() rolling mode
        gram_manual = mr.IncrementalGramRidge(p, alpha=15.0, resync_interval=250)
        max_diff_manual = 0.0
        for idx in range(n_obs):
            gram_manual.add(X[idx], y[idx])
            if idx >= window:
                gram_manual.remove(X[idx - window], y[idx - window])
            if idx >= window - 1:
                w_inc = gram_manual.solve()
                w_bf = mr.fit_ridge(X[idx - window + 1 : idx + 1], y[idx - window + 1 : idx + 1], alpha=15.0)
                max_diff_manual = max(max_diff_manual, max(abs(a - b) for a, b in zip(w_inc, w_bf)))
        self.assertGreaterEqual(gram_manual.resync_count, 2)
        self.assertEqual(gram_manual.n_obs, window)
        self.assertLess(max_diff_manual, 1e-10, f"Manual-rolling max_abs_diff={max_diff_manual}")

    def test_rolling_speedup_at_least_5x_on_n600_w200_p8(self) -> None:
        rng = random.Random(42)
        n_obs, window, p = 600, 200, 8
        X = [[1.0] + [rng.gauss(0.0, 1.0) for _ in range(p - 1)] for _ in range(n_obs)]
        beta_true = [0.05] + [rng.uniform(-0.5, 0.5) for _ in range(p - 1)]
        y = [sum(a * b for a, b in zip(row, beta_true)) + rng.gauss(0.0, 0.2) for row in X]

        brute_steps = n_obs - window + 1
        brute_cholesky_calls = 0
        orig_cholesky = mr.cholesky_solve

        def counted_cholesky(matrix, rhs):
            nonlocal brute_cholesky_calls
            brute_cholesky_calls += 1
            return orig_cholesky(matrix, rhs)

        with patch.object(mr, "cholesky_solve", side_effect=counted_cholesky):
            brute_weights = [
                mr.fit_ridge(X[i - window + 1 : i + 1], y[i - window + 1 : i + 1], alpha=15.0)
                for i in range(window - 1, n_obs)
            ]
        # Full O(T * W * p^2) refit touches `window` rows on every rolling origin.
        brute_row_gram_ops = brute_steps * window

        gram = mr.IncrementalGramRidge(p, alpha=15.0, window=window, resync_interval=250)
        rank1_ops = 0
        resync_row_ops = 0
        inc_cholesky_calls = 0
        orig_rank1 = gram._rank1_update
        orig_resync = gram.resync

        def counted_rank1(x_vals, y_val, sign):
            nonlocal rank1_ops
            rank1_ops += 1
            return orig_rank1(x_vals, y_val, sign)

        def counted_resync():
            nonlocal resync_row_ops
            resync_row_ops += len(gram._history)
            return orig_resync()

        def counted_inc_cholesky(matrix, rhs):
            nonlocal inc_cholesky_calls
            inc_cholesky_calls += 1
            return orig_cholesky(matrix, rhs)

        inc_weights: list[list[float]] = []
        with (
            patch.object(gram, "_rank1_update", side_effect=counted_rank1),
            patch.object(gram, "resync", side_effect=counted_resync),
            patch.object(mr, "cholesky_solve", side_effect=counted_inc_cholesky),
        ):
            for i in range(n_obs):
                gram.add(X[i], y[i])
                if i >= window - 1:
                    inc_weights.append(gram.solve())

        max_diff = max(
            abs(a - b)
            for w1, w2 in zip(brute_weights, inc_weights)
            for a, b in zip(w1, w2)
        )
        inc_row_gram_ops = rank1_ops + resync_row_ops
        op_reduction = brute_row_gram_ops / inc_row_gram_ops

        self.assertLess(max_diff, 1e-10, f"max_abs_diff={max_diff}")
        self.assertEqual(brute_cholesky_calls, brute_steps)
        self.assertEqual(inc_cholesky_calls, brute_steps)
        # Exactly N additions + (N - W) evictions = 1000 O(p^2) rank-1 updates + 1 periodic resync (200 rows)
        self.assertEqual(rank1_ops, n_obs + (n_obs - window))
        self.assertEqual(gram.resync_count, (n_obs - window) // 250)
        self.assertEqual(resync_row_ops, gram.resync_count * window)
        self.assertGreaterEqual(
            op_reduction,
            50.0,
            f"Expected >=50x deterministic Gram row-op reduction on N={n_obs}, W={window}, p={p}; "
            f"got {op_reduction:.2f}x (brute={brute_row_gram_ops}, inc={inc_row_gram_ops})",
        )

    def test_small_window_outlier_eviction_triggers_resync_and_stays_exact(self) -> None:
        # window=2 with [1.0, 1e8] outlier eviction: IEEE-754 float64 swallows 1.0^2 in 1e16 + 1.0,
        # so without small-window cancellation resync the Gram diagonal drops to 0.0 and err ~ 2.0.
        X = [
            [1.0, 1e8],
            [1.0, 1.0],
            [1.0, 2.0],
        ]
        y = [1e8, 3.0, 5.0]
        gram = mr.IncrementalGramRidge(2, alpha=1.0, window=2, resync_interval=250)
        for row, target in zip(X, y):
            gram.add(row, target)

        self.assertGreaterEqual(gram.resync_count, 1)
        xtx = gram.xtx
        # Exact X^T X for [[1, 1], [1, 2]] is [[2, 3], [3, 5]] (strictly PSD, det=1)
        self.assertAlmostEqual(xtx[0][0], 2.0, places=12)
        self.assertAlmostEqual(xtx[0][1], 3.0, places=12)
        self.assertAlmostEqual(xtx[1][1], 5.0, places=12)
        self.assertGreater(xtx[0][0] * xtx[1][1] - xtx[0][1] * xtx[1][0], 0.0)

        w_inc = gram.solve()
        w_bf = mr.fit_ridge(X[1:], y[1:], alpha=1.0)
        max_err = max(abs(a - b) for a, b in zip(w_inc, w_bf))
        self.assertLess(max_err, 1e-10, f"window=2 outlier eviction max_err={max_err}")

        # Same exactness under manual add() + remove() on n_obs < 8
        gram_manual = mr.IncrementalGramRidge(2, alpha=1.0, resync_interval=250)
        gram_manual.add(X[0], y[0])
        gram_manual.add(X[1], y[1])
        gram_manual.add(X[2], y[2])
        gram_manual.remove(X[0], y[0])
        self.assertGreaterEqual(gram_manual.resync_count, 1)
        w_manual = gram_manual.solve()
        self.assertLess(max(abs(a - b) for a, b in zip(w_manual, w_bf)), 1e-10)

    def test_non_finite_features_and_targets_rejected_without_poisoning(self) -> None:
        gram = mr.IncrementalGramRidge(3, alpha=5.0, window=4)
        gram.add([1.0, 2.0, -1.0], 0.5)
        gram.add([1.0, -0.5, 3.0], -1.2)
        xtx_before = gram.xtx
        xty_before = gram.xty
        w_before = gram.solve()

        bad_inputs = [
            ([1.0, float("nan"), 0.0], 1.0),
            ([1.0, float("inf"), 0.0], 1.0),
            ([1.0, float("-inf"), 0.0], 1.0),
            ([1.0, 0.5, 0.5], float("nan")),
            ([1.0, 0.5, 0.5], float("inf")),
            ([1.0, 0.5, 0.5], float("-inf")),
        ]
        for bad_x, bad_y in bad_inputs:
            with self.subTest(op="add", x=bad_x, y=bad_y):
                with self.assertRaises(ValueError):
                    gram.add(bad_x, bad_y)
            with self.subTest(op="remove", x=bad_x, y=bad_y):
                with self.assertRaises(ValueError):
                    gram.remove(bad_x, bad_y)

        # Solver state remains completely unpoisoned
        self.assertEqual(gram.n_obs, 2)
        self.assertEqual(gram.xtx, xtx_before)
        self.assertEqual(gram.xty, xty_before)
        self.assertEqual(gram.solve(), w_before)


class TestTrueHoldingsTurnoverAndWalkforward(unittest.TestCase):
    def test_disjoint_top_k_switch_yields_exact_two_way_turnover_2_0(self) -> None:
        # Period 0 holds assets {0, 1}; Period 1 switches completely disjoint to {2, 3}
        # Period 2 holds {2, 3} unchanged with unequal returns -> MTM drift turnover > 0
        # Period 3 holds {2, 3} unchanged with identical returns -> turnover == 0.0
        weights = [
            [0.5, 0.5, 0.0, 0.0],
            [0.0, 0.0, 0.5, 0.5],
            [0.0, 0.0, 0.5, 0.5],
            [0.0, 0.0, 0.5, 0.5],
        ]
        returns = [
            [0.20, -0.10, 0.05, -0.02],  # uneven returns on {0,1} before full rotation to {2,3}
            [0.00, 0.00, 0.20, -0.20],   # {2,3} drift to 0.60 / 0.40 -> MTM rebalance TO = |0.5-0.6|+|0.5-0.4| = 0.2
            [0.01, -0.02, 0.10, 0.10],   # identical returns on {2,3} -> zero drift -> TO = 0.0
            [0.00, 0.00, 0.00, 0.00],
        ]
        turnovers = mr.compute_portfolio_turnovers(weights, returns)
        self.assertEqual(len(turnovers), 4)
        self.assertAlmostEqual(turnovers[0], 1.0, places=12)
        self.assertAlmostEqual(turnovers[1], 2.0, places=12)
        self.assertAlmostEqual(turnovers[2], 0.2, places=12)
        self.assertAlmostEqual(turnovers[3], 0.0, places=12)

    def test_short_position_clamps_bogus_return_below_minus_one(self) -> None:
        # Bogus r = -1.5 on a short position w = -0.5 must clamp (1 + r) at 0.0 so the
        # position extinguishes to 0.0 rather than flipping into a positive (+0.25) long!
        weights = [[-0.5], [-0.5], [-0.5]]
        returns = [[-1.5], [0.20], [0.0]]
        turnovers = mr.compute_portfolio_turnovers(weights, returns)
        self.assertEqual(len(turnovers), 3)
        # Period 0: enter -0.5 from cash -> 0.5
        self.assertAlmostEqual(turnovers[0], 0.5, places=12)
        # Period 1: clamped grown=0.0, wealth=1.5 -> prev_mtm=0.0 -> rebalance to -0.5 is 0.5 (not 0.642857)
        self.assertAlmostEqual(turnovers[1], 0.5, places=12)
        # Period 2: normal short r=+0.20 -> grown=-0.6, cash=1.5, wealth=0.9 -> prev_mtm=-2/3 -> TO=1/6
        self.assertAlmostEqual(turnovers[2], 1.0 / 6.0, places=12)

    def test_walkforward_disjoint_rebalance_reports_true_turnover_and_friction_drag(self) -> None:
        # Construct deterministic universe of M=10 assets (top-quintile k=2):
        # During training (t < 35), factor 0 has strong positive slope so learned w_1 > 0.
        # During evaluation (t >= 35), every horizon=5 rebalance flips which 2 assets have high factor 0,
        # forcing a 100% disjoint top-K rotation on every single rebalance!
        horizon = 5
        min_train = 30
        n_dates = 65  # origins evaluated: t = 35..64 (30 origins -> 6 non-overlapping rebalances)
        m = 10
        dates = [f"2026-d{t:03d}" for t in range(n_dates)]
        panels: list[list[list[float]]] = []
        fwd: list[list[float]] = []

        for t in range(n_dates):
            if t < min_train + horizon:
                # Training origins: alternating clean positive signal on factor 0
                f0 = [1.5 if i in (0, 1) else -0.375 for i in range(m)]
                rets = [0.04 if i in (0, 1) else 0.005 for i in range(m)]
            else:
                rebal_bucket = ((t - (min_train + horizon)) // horizon) % 2
                winners = (0, 1) if rebal_bucket == 0 else (8, 9)
                f0 = [2.0 if i in winners else -0.5 for i in range(m)]
                # Give slightly uneven returns across winners to verify MTM normalization too
                rets = [
                    0.05 if i == winners[0] else (0.02 if i == winners[1] else 0.005)
                    for i in range(m)
                ]
            panels.append([[v] for v in f0])
            fwd.append(rets)

        res_zero = mr.walkforward_multifactor_eval(
            dates, panels, fwd, horizon=horizon, min_train_periods=min_train, alpha=5.0, cost_bps=0.0
        )
        res_cost = mr.walkforward_multifactor_eval(
            dates, panels, fwd, horizon=horizon, min_train_periods=min_train, alpha=5.0, cost_bps=50.0
        )

        econ_zero = res_zero["net_rebalanced_excess_pnl"]
        econ_cost = res_cost["net_rebalanced_excess_pnl"]
        self.assertEqual(econ_cost["turnover_method"], "holdings_two_way_mtm")
        self.assertEqual(econ_cost["n_periods"], 6)
        # Period 0 enters from cash (1.0); periods 1..5 are completely disjoint switches (2.0 each!)
        self.assertAlmostEqual(econ_cost["period_turnovers"][0], 1.0, places=6)
        for to_val in econ_cost["period_turnovers"][1:]:
            self.assertAlmostEqual(to_val, 2.0, places=6)
        self.assertAlmostEqual(econ_cost["avg_rebalance_turnover"], 2.0, places=4)
        self.assertAlmostEqual(econ_cost["total_turnover"], 11.0, places=4)
        self.assertAlmostEqual(econ_cost["avg_turnover_per_period"], round(11.0 / 6.0, 4), places=4)
        # Exact friction cost drag: 11.0 * 50 bps = 5.50% gross cost drag, reducing net cumulative return
        self.assertAlmostEqual(econ_cost["total_cost_drag_pct"], 5.5, places=3)
        self.assertLess(econ_cost["cumulative_return_pct"], econ_zero["cumulative_return_pct"] - 5.0)

        # Also verify rolling train_window equivalence against brute-force fit_ridge
        res_roll = mr.walkforward_multifactor_eval(
            dates, panels, fwd, horizon=horizon, min_train_periods=min_train, alpha=5.0, train_window=20
        )
        last_t = n_dates - 1
        x_bf = []
        y_bf = []
        for u in range(last_t - horizon - 20 + 1, last_t - horizon + 1):
            for row, r in zip(panels[u], fwd[u]):
                x_bf.append([1.0, *row])
                y_bf.append(r)
        w_bf = [round(v, 6) for v in mr.fit_ridge(x_bf, y_bf, alpha=5.0, penalize_intercept=False)]
        self.assertEqual(res_roll["latest_weights"], w_bf)


class TestSharedSiteFixture(unittest.TestCase):
    def _make_marker_site(self, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for marker in _site_fixture._REQUIRED_MARKERS:
            (target / marker).write_text("ok", encoding="utf-8")

    def test_env_var_reuses_prebuilt_site_without_rebuilding_and_caches_fallback(self) -> None:
        sentinel_cached = _site_fixture._CACHED_SITE_DIR
        sentinel_owned = _site_fixture._OWNED_TEMP_DIR
        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(_site_fixture, "_CACHED_SITE_DIR", None),
            patch.object(_site_fixture, "_OWNED_TEMP_DIR", None),
            patch.object(_site_fixture, "_CACHED_LINT_RC", {}),
            patch.object(_site_fixture, "_ATEXIT_REGISTERED", True),
        ):
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    prebuilt = Path(tmp) / "prebuilt_site"
                    self._make_marker_site(prebuilt)

                    # 1. Valid GIR_TEST_SITE_DIR -> 0.0s reuse, build_site never called
                    os.environ[_site_fixture.ENV_SITE_DIR] = str(prebuilt)
                    os.environ[_site_fixture.ENV_SITE_LINTED] = "1"
                    with (
                        patch.object(build_site, "build_site") as mock_build,
                        patch.object(lint_site, "main") as mock_lint,
                    ):
                        got = _site_fixture.get_shared_readonly_site()
                        self.assertEqual(got, prebuilt.resolve())
                        self.assertEqual(_site_fixture.get_prebuilt_site_if_available(), prebuilt.resolve())
                        self.assertEqual(_site_fixture.verify_shared_site_strict_lint(got), 0)
                        mock_build.assert_not_called()
                        mock_lint.assert_not_called()

                    # Without GIR_TEST_SITE_LINTED=1, lint runs once and caches
                    os.environ.pop(_site_fixture.ENV_SITE_LINTED, None)
                    with patch.object(lint_site, "main", return_value=0) as mock_lint:
                        self.assertEqual(_site_fixture.verify_shared_site_strict_lint(prebuilt), 0)
                        self.assertEqual(_site_fixture.verify_shared_site_strict_lint(prebuilt), 0)
                        mock_lint.assert_called_once()

                    # 2. Unset GIR_TEST_SITE_DIR -> builds ONCE per process into owned temp dir & caches
                    os.environ.pop(_site_fixture.ENV_SITE_DIR, None)
                    self.assertIsNone(_site_fixture.get_prebuilt_site_if_available())

                    def _fake_build(out_dir: Path, *, profile: str = "lab") -> dict[str, int]:
                        self._make_marker_site(out_dir)
                        return {"html_files": 10}

                    with patch.object(build_site, "build_site", side_effect=_fake_build) as mock_build:
                        first = _site_fixture.get_shared_readonly_site()
                        second = _site_fixture.get_shared_readonly_site()
                        self.assertEqual(first, second)
                        self.assertEqual(_site_fixture.get_prebuilt_site_if_available(), first)
                        mock_build.assert_called_once()
            finally:
                # Clean only the temp dir created inside the patched context
                _site_fixture._cleanup_owned_temp_dir()

        # Process-wide shared cache globals are untouched after test completes
        self.assertEqual(_site_fixture._CACHED_SITE_DIR, sentinel_cached)
        self.assertEqual(_site_fixture._OWNED_TEMP_DIR, sentinel_owned)


class TestDeployPagesWorkflowSpeedupInvariants(unittest.TestCase):
    def test_workflow_eliminates_duplicate_gates_uses_shared_site_shards_and_keeps_trap5_guard(self) -> None:
        wf_path = ROOT / ".github" / "workflows" / "deploy-pages.yml"
        text = wf_path.read_text(encoding="utf-8")

        # 1. Valid YAML (if PyYAML is installed) and no tabs
        self.assertNotIn("\t", text, "YAML workflow must not contain tab characters")
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError:
            yaml = None
        if yaml is not None:
            parsed = yaml.safe_load(text)
            self.assertIsInstance(parsed, dict)
            self.assertIn("jobs", parsed)
            self.assertEqual(list(parsed["jobs"].keys()), ["build", "test", "deploy"])
            self.assertEqual(parsed["jobs"]["build"]["name"], "Build & Strict Lint Static Portal")
            self.assertEqual(parsed["jobs"]["deploy"]["name"], "Deploy to GitHub Pages")
            self.assertEqual(parsed["jobs"]["test"]["needs"], "build")
            self.assertEqual(parsed["jobs"]["deploy"]["needs"], ["build", "test"])
            self.assertEqual(parsed["jobs"]["test"]["strategy"]["matrix"]["shard"], [0, 1, 2, 3])
            self.assertEqual(parsed["jobs"]["test"]["strategy"]["matrix"]["total"], [4])

        # 2. Zero duplicate standalone edition_research / challenger steps (publish_site --check-manuscripts runs both)
        self.assertNotIn("edition_research.py --check-current", text)
        self.assertNotIn("equity_challenger_trials.py check-all", text)
        self.assertEqual(text.count("scripts/publish_site.py --check-manuscripts"), 1)

        # 3. Single _site build + strict lint before sharded unittest with GIR_TEST_SITE_DIR outside workspace
        self.assertEqual(text.count("scripts/build_site.py --out _site"), 1)
        self.assertEqual(text.count("scripts/lint_site.py _site --strict"), 1)
        self.assertIn("path: ${{ runner.temp }}/prebuilt-site", text)
        self.assertIn("GIR_TEST_SITE_DIR: ${{ runner.temp }}/prebuilt-site", text)
        self.assertNotIn("${{ github.workspace }}/_site", text)
        self.assertIn("GIR_TEST_SITE_LINTED:", text)
        self.assertIn("shard: [0, 1, 2, 3]", text)
        self.assertLess(text.index("scripts/build_site.py --out _site"), text.index("GIR_TEST_SITE_DIR:"))
        self.assertLess(text.index("scripts/lint_site.py _site --strict"), text.index("GIR_TEST_SITE_DIR:"))

        # 4. Critical Trap 5 Guard strictly preserved & summary guarded against missing log
        self.assertIn("tests/test_market_observations.py", text)
        self.assertIn('if [ -f "$RUNNER_TEMP/gir-unittest.log" ]; then', text)
        self.assertIn(
            "grep -Eq '^test_replay_holiday_and_last_day_industry_difference .* [.][.][.] ok$'",
            text,
        )

        # 5. edition_run.py release-anchor contract preserved verbatim
        self.assertIn("name: Build & Strict Lint Static Portal", text)
        self.assertIn("name: Stamp verifiable Pages release", text)
        self.assertIn("python3 scripts/pages_release.py --site _site --commit \"$GITHUB_SHA\"", text)
        self.assertIn("name: Deploy to GitHub Pages", text)
        self.assertRegex(text, r"(?m)^\s+needs:\s*\[build,\s*test\]\s*$")


if __name__ == "__main__":
    unittest.main()

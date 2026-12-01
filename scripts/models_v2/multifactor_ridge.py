"""Pure-Python Cholesky Linear Solver & Cross-Sectional Multi-Factor Ridge Evaluator (20-60d+)."""

from __future__ import annotations

import math
from typing import Any, Sequence

from .scoring import net_economic_pnl, newey_west_se


def cholesky_solve(matrix: Sequence[Sequence[float]], rhs: Sequence[float]) -> list[float]:
    """Solve symmetric positive-definite `A x = b` via exact Cholesky decomposition."""
    n = len(rhs)
    if n == 0 or len(matrix) != n:
        raise ValueError("Matrix and RHS dimensions must match and be non-empty")
    L = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            total = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                diag = matrix[i][i] - total
                if diag <= 1e-12:
                    diag = 1e-12
                L[i][j] = math.sqrt(diag)
            else:
                L[i][j] = (matrix[i][j] - total) / L[j][j]

    # Forward substitution: L y = b
    y = [0.0] * n
    for i in range(n):
        y[i] = (rhs[i] - sum(L[i][k] * y[k] for k in range(i))) / L[i][i]

    # Backward substitution: L^T x = y
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (y[i] - sum(L[k][i] * x[k] for k in range(i + 1, n))) / L[i][i]
    return x


def fit_ridge(
    X: Sequence[Sequence[float]],
    y: Sequence[float],
    *,
    alpha: float = 10.0,
    penalize_intercept: bool = False,
) -> list[float]:
    """Fit L2-regularized Ridge regression `(X^T X + alpha I) w = X^T y` via Cholesky."""
    n = len(X)
    if n == 0 or n != len(y):
        raise ValueError("X and y must have matching non-zero length")
    p = len(X[0])
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    for row, target in zip(X, y):
        for j in range(p):
            rj = float(row[j])
            xty[j] += rj * float(target)
            for k in range(j, p):
                xtx[j][k] += rj * float(row[k])
    for j in range(p):
        for k in range(j):
            xtx[j][k] = xtx[k][j]
        if penalize_intercept or j > 0:
            xtx[j][j] += alpha
        else:
            xtx[j][j] += 1e-9
    return cholesky_solve(xtx, xty)


def cross_sectional_zscore(values: Sequence[float], *, winsor: float = 3.0) -> list[float]:
    """Standardize a cross-section to mean 0 / sd 1 with symmetric Winsorization."""
    n = len(values)
    if n < 2:
        return [0.0] * n
    mu = sum(values) / n
    sd = math.sqrt(sum((v - mu) ** 2 for v in values) / max(1, n - 1))
    if sd <= 1e-12:
        return [0.0] * n
    return [max(-winsor, min(winsor, (v - mu) / sd)) for v in values]


def spearman_rank_ic(preds: Sequence[float], actuals: Sequence[float]) -> float:
    """Compute Spearman rank correlation (Information Coefficient) across a cross-section."""
    n = len(preds)
    if n < 3 or n != len(actuals):
        return 0.0

    def _ranks(vals: Sequence[float]) -> list[float]:
        order = sorted(range(n), key=lambda idx: vals[idx])
        ranks = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
                j += 1
            avg_rank = 0.5 * (i + j) + 1.0
            for k in range(i, j + 1):
                ranks[order[k]] = avg_rank
            i = j + 1
        return ranks

    rx = _ranks(preds)
    ry = _ranks(actuals)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return num / (dx * dy) if dx > 1e-12 and dy > 1e-12 else 0.0


def walkforward_multifactor_eval(
    dates: Sequence[str],
    feature_panels: Sequence[list[list[float]]],
    forward_returns: Sequence[list[float]],
    *,
    horizon: int = 20,
    min_train_periods: int = 40,
    alpha: float = 25.0,
    cost_bps: float = 15.0,
) -> dict[str, Any]:
    """Full-origin walk-forward cross-sectional Ridge evaluation with Hansen-Hodrick HAC.

    Each element `t` in `feature_panels` is an `M × K` matrix of standardized factors across
    `M` assets (e.g. indices, sectors, or ETFs), and `forward_returns[t]` is the `M`-vector of
    realized `horizon`-session returns from `t` to `t + horizon`.
    """
    n_t = len(dates)
    if n_t <= min_train_periods + horizon:
        raise ValueError("Insufficient dates for walk-forward multi-factor evaluation")

    ic_series: list[float] = []
    ls_spreads: list[float] = []
    long_excess: list[float] = []
    weights_history: list[list[float]] = []

    for t in range(min_train_periods + horizon, n_t):
        # Strictly PIT: only use origins u where u + horizon <= t
        x_train: list[list[float]] = []
        y_train: list[float] = []
        for u in range(0, t - horizon + 1):
            for feat_row, ret_val in zip(feature_panels[u], forward_returns[u]):
                x_train.append([1.0, *feat_row])
                y_train.append(ret_val)
        w = fit_ridge(x_train, y_train, alpha=alpha, penalize_intercept=False)
        weights_history.append(w)

        preds = [sum(wj * xj for wj, xj in zip(w, [1.0, *row])) for row in feature_panels[t]]
        actuals = forward_returns[t]
        ic_series.append(spearman_rank_ic(preds, actuals))

        # Top-quintile vs bottom-quintile & long-top-quintile vs equal-weight universe
        m = len(preds)
        k = max(1, m // 5)
        ranked = sorted(range(m), key=lambda idx: preds[idx])
        bot_ret = sum(actuals[idx] for idx in ranked[:k]) / k
        top_ret = sum(actuals[idx] for idx in ranked[-k:]) / k
        ew_ret = sum(actuals) / m
        ls_spreads.append(top_ret - bot_ret)
        long_excess.append(top_ret - ew_ret)

    mean_ic, ic_se, ic_t = newey_west_se(ic_series, lags=max(1, horizon))
    mean_ls, ls_se, ls_t = newey_west_se(ls_spreads, lags=max(1, horizon))
    mean_ex, _, ex_t = newey_west_se(long_excess, lags=max(1, horizon))

    # Non-overlapping rebalance subset for realistic net-of-cost P&L
    rebal_rets = long_excess[::horizon]
    rebal_pos = [1.0] * len(rebal_rets)
    econ = net_economic_pnl(
        rebal_pos,
        rebal_rets,
        cost_bps=cost_bps,
        periods_per_year=252.0 / horizon,
    )

    return {
        "horizon_sessions": horizon,
        "origins_evaluated": len(ic_series),
        "latest_weights": [round(v, 6) for v in weights_history[-1]] if weights_history else [],
        "mean_rank_ic": round(mean_ic, 5),
        "ic_hac_se": round(ic_se, 5),
        "ic_hac_t_stat": round(ic_t, 3),
        "mean_long_short_pct": round(mean_ls * 100.0, 3),
        "long_short_hac_t_stat": round(ls_t, 3),
        "mean_long_excess_pct": round(mean_ex * 100.0, 3),
        "long_excess_hac_t_stat": round(ex_t, 3),
        "net_rebalanced_excess_pnl": econ,
    }

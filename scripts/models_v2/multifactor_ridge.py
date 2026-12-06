"""Pure-Python Cholesky Linear Solver & Cross-Sectional Multi-Factor Ridge Evaluator (20-60d+)."""

from __future__ import annotations

from collections import deque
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


class IncrementalGramRidge:
    """Pure-stdlib incremental O(p^2) Gram matrix solver for expanding & rolling Ridge.

    Maintains `X^T X` (p x p symmetric) and `X^T y` (p-vector) under rank-1 additions
    (`add`) and removals (`remove`), solving `(X^T X + alpha * I_reg) beta = X^T y`
    via Cholesky in O(p^3) per step instead of rebuilding the Gram matrix in O(W p^2).
    Periodic numerical re-sync (default every 250 removals) prevents floating-point
    cancellation drift on rolling windows.
    """

    def __init__(
        self,
        n_features: int,
        *,
        alpha: float = 10.0,
        penalize_intercept: bool = False,
        window: int | None = None,
        resync_interval: int = 250,
        track_history: bool = True,
    ) -> None:
        if n_features < 1:
            raise ValueError("n_features must be >= 1")
        if not math.isfinite(alpha) or alpha < 0.0:
            raise ValueError("alpha must be finite and non-negative")
        if window is not None and window < 1:
            raise ValueError("window must be >= 1 when specified")
        if resync_interval < 0:
            raise ValueError("resync_interval must be >= 0")

        self.p = int(n_features)
        self.alpha = float(alpha)
        self.penalize_intercept = bool(penalize_intercept)
        self.window = int(window) if window is not None else None
        self.resync_interval = int(resync_interval)
        self._track_history = bool(track_history or self.window is not None)
        self._history_valid = self._track_history
        self._history: deque[tuple[tuple[float, ...], float]] = deque()
        self._xtx: list[list[float]] = [[0.0] * self.p for _ in range(self.p)]
        self._xty: list[float] = [0.0] * self.p
        self._n_obs: int = 0
        self._removals_since_resync: int = 0
        self.resync_count: int = 0

    @property
    def n_obs(self) -> int:
        return self._n_obs

    @property
    def xtx(self) -> list[list[float]]:
        """Return a symmetric copy of the current `X^T X` Gram matrix."""
        p = self.p
        mat = [[0.0] * p for _ in range(p)]
        for j in range(p):
            row_src = self._xtx[j]
            for k in range(j, p):
                val = row_src[k]
                mat[j][k] = val
                mat[k][j] = val
        return mat

    @property
    def xty(self) -> list[float]:
        """Return a copy of the current `X^T y` vector."""
        return list(self._xty)

    def _rank1_update(self, x_vals: Sequence[float], y_val: float, sign: float) -> None:
        p = self.p
        xtx = self._xtx
        xty = self._xty
        if sign > 0.0:
            for j in range(p):
                rj = x_vals[j]
                xty[j] += rj * y_val
                row_j = xtx[j]
                for k in range(j, p):
                    row_j[k] += rj * x_vals[k]
        else:
            for j in range(p):
                rj = x_vals[j]
                xty[j] -= rj * y_val
                row_j = xtx[j]
                for k in range(j, p):
                    row_j[k] -= rj * x_vals[k]

    def _needs_cancellation_resync(self, removed_x: Sequence[float]) -> bool:
        if not self._history_valid:
            return False
        removed_sq = sum(v * v for v in removed_x)
        diag_trace = 0.0
        for j in range(self.p):
            dj = self._xtx[j][j]
            if dj < -1e-12:
                return True
            diag_trace += dj
        return self._n_obs >= 1 and removed_sq > max(1e-12, diag_trace) * 0.25

    def add(self, x: Sequence[float], y: float) -> None:
        """Rank-1 addition `(x, y)` in O(p^2); auto-evicts oldest if `window` is full."""
        if len(x) != self.p:
            raise ValueError(f"Expected feature vector of length {self.p}, got {len(x)}")
        x_tup = tuple(float(v) for v in x)
        y_val = float(y)
        if not math.isfinite(y_val) or not all(math.isfinite(v) for v in x_tup):
            raise ValueError("Features and target must be finite numbers")
        evicted_x: tuple[float, ...] | None = None
        if self.window is not None and self._n_obs >= self.window:
            old_x, old_y = self._history.popleft()
            self._rank1_update(old_x, old_y, -1.0)
            self._n_obs -= 1
            self._removals_since_resync += 1
            evicted_x = old_x
        self._rank1_update(x_tup, y_val, 1.0)
        self._n_obs += 1
        if self._history_valid:
            self._history.append((x_tup, y_val))
        if evicted_x is not None and (
            (self.resync_interval > 0 and self._removals_since_resync >= self.resync_interval)
            or self._needs_cancellation_resync(evicted_x)
        ):
            self.resync()

    def remove(self, x_old: Sequence[float], y_old: float) -> None:
        """Rank-1 removal `(x_old, y_old)` in O(p^2) with periodic & cancellation re-sync."""
        if self._n_obs <= 0:
            raise ValueError("Cannot remove observation from an empty IncrementalGramRidge")
        if len(x_old) != self.p:
            raise ValueError(f"Expected feature vector of length {self.p}, got {len(x_old)}")
        x_tup = tuple(float(v) for v in x_old)
        y_val = float(y_old)
        if not math.isfinite(y_val) or not all(math.isfinite(v) for v in x_tup):
            raise ValueError("Features and target must be finite numbers")
        if self._history_valid:
            target = (x_tup, y_val)
            if self._history and self._history[0] == target:
                self._history.popleft()
            else:
                try:
                    self._history.remove(target)
                except ValueError:
                    self._history_valid = False
                    self._history.clear()
        self._n_obs -= 1
        self._removals_since_resync += 1
        if self._n_obs == 0:
            self._xtx = [[0.0] * self.p for _ in range(self.p)]
            self._xty = [0.0] * self.p
            self._removals_since_resync = 0
            return
        if self._history_valid and self.resync_interval > 0 and self._removals_since_resync >= self.resync_interval:
            self.resync()
        else:
            self._rank1_update(x_tup, y_val, -1.0)
            if self._needs_cancellation_resync(x_tup):
                self.resync()

    def add_batch(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> None:
        """Add a sequence of `(X, y)` observations."""
        if len(X) != len(y):
            raise ValueError("X and y must have matching length")
        for row, target in zip(X, y):
            self.add(row, target)

    def resync(self) -> None:
        """Rebuild `X^T X` and `X^T y` directly from the active observation buffer."""
        if not self._history_valid:
            self._removals_since_resync = 0
            return
        p = self.p
        xtx = [[0.0] * p for _ in range(p)]
        xty = [0.0] * p
        for x_tup, y_val in self._history:
            for j in range(p):
                rj = x_tup[j]
                xty[j] += rj * y_val
                row_j = xtx[j]
                for k in range(j, p):
                    row_j[k] += rj * x_tup[k]
        self._xtx = xtx
        self._xty = xty
        self._n_obs = len(self._history)
        self._removals_since_resync = 0
        self.resync_count += 1

    def solve(
        self,
        *,
        alpha: float | None = None,
        penalize_intercept: bool | None = None,
    ) -> list[float]:
        """Solve `(X^T X + alpha * I_reg) beta = X^T y` via Cholesky in O(p^3)."""
        if self._n_obs <= 0:
            raise ValueError("Cannot solve IncrementalGramRidge with zero observations")
        reg_alpha = self.alpha if alpha is None else float(alpha)
        if not math.isfinite(reg_alpha) or reg_alpha < 0.0:
            raise ValueError("alpha must be finite and non-negative")
        pen_int = self.penalize_intercept if penalize_intercept is None else bool(penalize_intercept)
        p = self.p
        xtx = self._xtx
        mat = [[0.0] * p for _ in range(p)]
        for j in range(p):
            row_src = xtx[j]
            row_dst = mat[j]
            for k in range(j, p):
                val = row_src[k]
                row_dst[k] = val
                mat[k][j] = val
            if pen_int or j > 0:
                row_dst[j] += reg_alpha
            else:
                row_dst[j] += 1e-9
        return cholesky_solve(mat, self._xty)

    def predict(self, x: Sequence[float], weights: Sequence[float] | None = None) -> float:
        """Compute linear prediction for feature vector `x`."""
        w = self.solve() if weights is None else weights
        if len(x) != len(w):
            raise ValueError(f"Expected feature vector of length {len(w)}, got {len(x)}")
        return sum(wj * float(xj) for wj, xj in zip(w, x))


def compute_portfolio_turnovers(
    weight_schedule: Sequence[Sequence[float]],
    asset_returns: Sequence[Sequence[float]],
    *,
    initial_weights: Sequence[float] | None = None,
) -> list[float]:
    """Compute true holdings-level two-way turnover accounting for mark-to-market drift.

    For each rebalance period `t`:
        TO_t = sum_i |w_{i,t} - w_{i,t^-}^{MTM}|
    where `w_{i,t^-}^{MTM}` is the drifted pre-rebalance weight of asset `i` after
    holding `w_{i,t-1}` through `asset_returns[t-1]` (starting from `initial_weights`
    or all-cash `[0.0, ...]` at `t = 0`).
    """
    if len(weight_schedule) != len(asset_returns):
        raise ValueError("weight_schedule and asset_returns must have matching length")
    if not weight_schedule:
        return []

    turnovers: list[float] = []
    prev_mtm: list[float] = (
        [float(v) for v in initial_weights]
        if initial_weights is not None
        else [0.0] * len(weight_schedule[0])
    )
    for w_curr_raw, ret_curr_raw in zip(weight_schedule, asset_returns):
        if len(w_curr_raw) != len(ret_curr_raw):
            raise ValueError("Each period's weights and asset returns must have matching length")
        w_curr = [float(v) for v in w_curr_raw]
        m = max(len(w_curr), len(prev_mtm))
        to_t = 0.0
        for idx in range(m):
            w_new = w_curr[idx] if idx < len(w_curr) else 0.0
            w_old = prev_mtm[idx] if idx < len(prev_mtm) else 0.0
            to_t += abs(w_new - w_old)
        turnovers.append(to_t)

        cash = 1.0 - sum(w_curr)
        grown = [
            w * max(0.0, 1.0 + float(r))
            for w, r in zip(w_curr, ret_curr_raw)
        ]
        total_wealth = (0.0 if abs(cash) < 1e-12 else cash) + sum(grown)
        if total_wealth > 1e-12:
            prev_mtm = [g / total_wealth for g in grown]
        else:
            prev_mtm = [0.0] * len(w_curr)
    return turnovers


def net_portfolio_economic_pnl(
    period_returns: Sequence[float],
    period_turnovers: Sequence[float],
    *,
    cost_bps: float = 15.0,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """Apply exact holdings-level two-way turnover friction to `net_economic_pnl`."""
    if len(period_returns) != len(period_turnovers) or not period_returns:
        raise ValueError("period_returns and period_turnovers must be equal non-empty sequences")
    cost_rate = cost_bps / 10000.0
    n = len(period_returns)
    net_period_returns = [
        float(ret) - float(to) * cost_rate
        for ret, to in zip(period_returns, period_turnovers)
    ]
    econ: dict[str, Any] = net_economic_pnl(
        [1.0] * n,
        net_period_returns,
        cost_bps=0.0,
        periods_per_year=periods_per_year,
    )
    total_to = sum(float(to) for to in period_turnovers)
    rebal_only_to = (
        sum(float(to) for to in period_turnovers[1:]) / (n - 1)
        if n > 1
        else float(period_turnovers[0])
    )
    econ["avg_turnover_per_period"] = round(total_to / n, 4)
    econ["avg_rebalance_turnover"] = round(rebal_only_to, 4)
    econ["total_turnover"] = round(total_to, 4)
    econ["total_cost_drag_pct"] = round(total_to * cost_rate * 100.0, 4)
    econ["period_turnovers"] = [round(float(to), 6) for to in period_turnovers]
    econ["turnover_method"] = "holdings_two_way_mtm"
    return econ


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
    train_window: int | None = None,
) -> dict[str, Any]:
    """Full-origin walk-forward cross-sectional Ridge evaluation with Hansen-Hodrick HAC.

    Each element `t` in `feature_panels` is an `M × K` matrix of standardized factors across
    `M` assets (e.g. indices, sectors, or ETFs), and `forward_returns[t]` is the `M`-vector of
    realized `horizon`-session returns from `t` to `t + horizon`.
    """
    n_t = len(dates)
    if n_t <= min_train_periods + horizon:
        raise ValueError("Insufficient dates for walk-forward multi-factor evaluation")
    if train_window is not None and train_window < 1:
        raise ValueError("train_window must be >= 1 when specified")

    first_row = next((row for panel in feature_panels for row in panel), None)
    if first_row is None:
        raise ValueError("feature_panels must contain at least one asset observation")
    p = 1 + len(first_row)

    gram = IncrementalGramRidge(
        p,
        alpha=alpha,
        penalize_intercept=False,
        track_history=train_window is not None,
    )
    rolling_origins: deque[list[tuple[list[float], float]]] = deque()
    next_train_u = 0

    ic_series: list[float] = []
    ls_spreads: list[float] = []
    long_excess: list[float] = []
    weights_history: list[list[float]] = []
    portfolio_weights_history: list[list[float]] = []
    panel_returns_history: list[list[float]] = []

    for t in range(min_train_periods + horizon, n_t):
        # Strictly PIT: only admit origins u where u + horizon <= t
        while next_train_u <= t - horizon:
            origin_obs = [
                ([1.0, *feat_row], float(ret_val))
                for feat_row, ret_val in zip(feature_panels[next_train_u], forward_returns[next_train_u])
            ]
            if train_window is not None:
                if len(rolling_origins) >= train_window:
                    evicted_obs = rolling_origins.popleft()
                    for old_x, old_y in evicted_obs:
                        gram.remove(old_x, old_y)
                rolling_origins.append(origin_obs)
            for x_row, y_val in origin_obs:
                gram.add(x_row, y_val)
            next_train_u += 1

        w = gram.solve()
        weights_history.append(w)

        preds = [sum(wj * xj for wj, xj in zip(w, [1.0, *row])) for row in feature_panels[t]]
        actuals = [float(r) for r in forward_returns[t]]
        ic_series.append(spearman_rank_ic(preds, actuals))

        # Top-quintile vs bottom-quintile & long-top-quintile vs equal-weight universe
        m = len(preds)
        k = max(1, m // 5)
        ranked = sorted(range(m), key=lambda idx: preds[idx])
        top_indices = set(ranked[-k:])
        bot_ret = sum(actuals[idx] for idx in ranked[:k]) / k
        top_ret = sum(actuals[idx] for idx in top_indices) / k
        ew_ret = sum(actuals) / m
        ls_spreads.append(top_ret - bot_ret)
        long_excess.append(top_ret - ew_ret)

        port_w = [1.0 / k if idx in top_indices else 0.0 for idx in range(m)]
        portfolio_weights_history.append(port_w)
        panel_returns_history.append(actuals)

    mean_ic, ic_se, ic_t = newey_west_se(ic_series, lags=max(1, horizon))
    mean_ls, ls_se, ls_t = newey_west_se(ls_spreads, lags=max(1, horizon))
    mean_ex, _, ex_t = newey_west_se(long_excess, lags=max(1, horizon))

    # Non-overlapping rebalance subset with TRUE holdings-level MTM two-way turnover
    rebal_rets = long_excess[::horizon]
    rebal_weights = portfolio_weights_history[::horizon]
    rebal_asset_rets = panel_returns_history[::horizon]
    rebal_turnovers = compute_portfolio_turnovers(rebal_weights, rebal_asset_rets)
    econ = net_portfolio_economic_pnl(
        rebal_rets,
        rebal_turnovers,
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

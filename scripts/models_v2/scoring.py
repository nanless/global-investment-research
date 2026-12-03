"""Real-time probabilistic accuracy metrics, HAC inference & net-of-cost economic evaluation."""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Sequence


def pinball_loss(y: float, q_hat: float, alpha: float) -> float:
    """Quantile (pinball) loss for quantile level alpha in (0, 1)."""
    diff = y - q_hat
    return alpha * diff if diff >= 0.0 else (alpha - 1.0) * diff


def crps_from_quantiles(y: float, quantiles: dict[float, float]) -> float:
    """Approximate CRPS = 2 * mean_alpha(PinballLoss(y, q_alpha, alpha)) across a quantile grid."""
    if not quantiles:
        raise ValueError("Quantile map must not be empty")
    losses = [pinball_loss(y, q_hat, alpha) for alpha, q_hat in sorted(quantiles.items())]
    return 2.0 * sum(losses) / len(losses)


QUANTILE_LEVELS = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
QUANTILE_SCORE_VERSION = "equal-pinball-7-v2"
_STANDARD_NORMAL_QUANTILES = {q: NormalDist().inv_cdf(q) for q in QUANTILE_LEVELS}


def gaussian_quantile_score(y: float, mu: float, sigma: float) -> float:
    """Score the Gaussian baseline on the same seven quantiles as the forecast."""
    if sigma < 0:
        raise ValueError("Gaussian scale must be nonnegative")
    quantiles = {q: mu + sigma * z for q, z in _STANDARD_NORMAL_QUANTILES.items()}
    return crps_from_quantiles(y, quantiles)


def crps_gaussian(y: float, mu: float, sigma: float) -> float:
    """Exact closed-form CRPS for Normal(mu, sigma^2)."""
    if sigma <= 0.0:
        return abs(y - mu)
    z = (y - mu) / sigma
    phi = math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)
    cdf = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
    return sigma * (z * (2.0 * cdf - 1.0) + 2.0 * phi - 1.0 / math.sqrt(math.pi))


def brier_decomposition(
    probs: Sequence[float],
    outcomes: Sequence[int],
    *,
    n_bins: int = 10,
) -> dict[str, float | int]:
    """Murphy (1973) 3-way Brier decomposition: Brier = Reliability - Resolution + Uncertainty."""
    n = len(probs)
    if n == 0 or n != len(outcomes):
        raise ValueError("probs and outcomes must be equal non-empty sequences")
    y_bar = sum(outcomes) / n
    uncertainty = y_bar * (1.0 - y_bar)
    brier = sum((p - y) ** 2 for p, y in zip(probs, outcomes)) / n

    bins: list[list[tuple[float, int]]] = [[] for _ in range(n_bins)]
    for p, y in zip(probs, outcomes):
        clamped = max(0.0, min(1.0, float(p)))
        idx = min(n_bins - 1, int(clamped * n_bins))
        bins[idx].append((clamped, int(y)))

    reliability = 0.0
    resolution = 0.0
    within_bin = 0.0
    for bucket in bins:
        nk = len(bucket)
        if nk == 0:
            continue
        fk = sum(p for p, _ in bucket) / nk
        ok = sum(y for _, y in bucket) / nk
        reliability += (nk / n) * ((fk - ok) ** 2)
        resolution += (nk / n) * ((ok - y_bar) ** 2)
        # Stephenson et al. (2008) exact within-bin term for continuous probabilities:
        # E_k[(p - fk)^2 - 2*(p - fk)*(y - ok)]
        within_bin += sum((p - fk) ** 2 - 2.0 * (p - fk) * (y - ok) for p, y in bucket) / n

    skill = 1.0 - (brier / uncertainty) if uncertainty > 0.0 else 0.0
    return {
        "n": n,
        "brier": round(brier, 6),
        "reliability": round(reliability, 6),
        "resolution": round(resolution, 6),
        "uncertainty": round(uncertainty, 6),
        "within_bin_term": round(within_bin, 6),
        "brier_skill_score": round(skill, 6),
        "base_rate": round(y_bar, 6),
    }


def newey_west_se(series: Sequence[float], *, lags: int | None = None) -> tuple[float, float, float]:
    """Return (mean, hac_se, hac_t_stat) using Bartlett-weighted Newey-West / Hansen-Hodrick variance."""
    n = len(series)
    if n < 3:
        mu = sum(series) / n if n else 0.0
        return mu, 0.0, 0.0
    mu = sum(series) / n
    demeaned = [x - mu for x in series]
    max_lag = int(max(0, min(n - 2, lags if lags is not None else int(4 * (n / 100.0) ** (2.0 / 9.0)))))

    gamma0 = sum(e * e for e in demeaned) / n
    long_run_var = gamma0
    for j in range(1, max_lag + 1):
        weight = 1.0 - (j / (max_lag + 1.0))
        cov_j = sum(demeaned[t] * demeaned[t - j] for t in range(j, n)) / n
        long_run_var += 2.0 * weight * cov_j

    # Guard against tiny numerical non-positivity
    long_run_var = max(long_run_var, gamma0 * 1e-6, 0.0)
    se = math.sqrt(long_run_var / n) if long_run_var > 0.0 else 0.0
    t_stat = mu / se if se > 0.0 else 0.0
    return mu, se, t_stat


def diebold_mariano(
    loss_model: Sequence[float],
    loss_bench: Sequence[float],
    *,
    horizon: int = 1,
) -> dict[str, float]:
    """Diebold-Mariano equal-predictive-accuracy test (negative mean_diff => model beats benchmark)."""
    if len(loss_model) != len(loss_bench) or len(loss_model) < 5:
        raise ValueError("loss_model and loss_bench must have equal length >= 5")
    diff = [m - b for m, b in zip(loss_model, loss_bench)]
    mu, se, t_stat = newey_west_se(diff, lags=max(0, horizon - 1))
    # Two-sided normal p-value approximation via erfc
    p_val = math.erfc(abs(t_stat) / math.sqrt(2.0)) if math.isfinite(t_stat) else 1.0
    bench_mean = sum(loss_bench) / len(loss_bench)
    skill_pct = (1.0 - (sum(loss_model) / len(loss_model)) / bench_mean) * 100.0 if bench_mean > 0 else 0.0
    return {
        "n": len(diff),
        "mean_loss_diff": round(mu, 6),
        "hac_se": round(se, 6),
        "dm_t_stat": round(t_stat, 4),
        "p_value": round(p_val, 6),
        "skill_pct": round(skill_pct, 3),
    }


def net_economic_pnl(
    positions: Sequence[float],
    period_returns: Sequence[float],
    *,
    cost_bps: float = 15.0,
    periods_per_year: float = 252.0,
    mark_to_market_turnover: bool = False,
    liquidate_at_end: bool = False,
) -> dict[str, float]:
    """Compute realistic net-of-cost cumulative return, annualized Sharpe, turnover & max drawdown."""
    if len(positions) != len(period_returns) or not positions:
        raise ValueError("positions and period_returns must be equal non-empty sequences")
    cost_rate = cost_bps / 10000.0
    net_rets: list[float] = []
    prev_pos = 0.0
    total_turnover = 0.0
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for i, (pos, ret) in enumerate(zip(positions, period_returns)):
        turnover = abs(pos - prev_pos)
        total_turnover += turnover
        net_r = pos * ret - turnover * cost_rate
        if mark_to_market_turnover:
            gross_equity = 1.0 + net_r
            prev_pos = pos * (1.0 + ret) / gross_equity if gross_equity > 0.0 else 0.0
        else:
            prev_pos = pos
        if liquidate_at_end and i == len(positions) - 1:
            exit_turnover = abs(prev_pos)
            total_turnover += exit_turnover
            net_r -= exit_turnover * cost_rate * max(0.0, 1.0 + net_r)
        net_rets.append(net_r)
        equity *= max(0.0, 1.0 + net_r)
        peak = max(peak, equity)
        dd = (equity / peak) - 1.0 if peak > 0 else 0.0
        max_dd = min(max_dd, dd)

    n = len(net_rets)
    mean_r = sum(net_rets) / n
    var_r = sum((r - mean_r) ** 2 for r in net_rets) / max(1, n - 1)
    sd_r = math.sqrt(var_r)
    sharpe = (mean_r / sd_r) * math.sqrt(periods_per_year) if sd_r > 1e-12 else 0.0
    return {
        "n_periods": n,
        "cumulative_return_pct": round((equity - 1.0) * 100.0, 3),
        "annualized_sharpe": round(sharpe, 3),
        "max_drawdown_pct": round(max_dd * 100.0, 3),
        "avg_turnover_per_period": round(total_turnover / n, 4),
    }

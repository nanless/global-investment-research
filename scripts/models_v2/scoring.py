"""Real-time probabilistic accuracy metrics, HAC inference & net-of-cost economic evaluation."""

from __future__ import annotations

import math
import random
from statistics import NormalDist
from typing import Any, Sequence

_EULER_MASCHERONI: float = 0.5772156649015329
_STANDARD_NORMAL = NormalDist()


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def pinball_loss(y: float, q_hat: float, alpha: float) -> float:
    """Quantile (pinball) loss for quantile level alpha in (0, 1)."""
    diff = y - q_hat
    return alpha * diff if diff >= 0.0 else (alpha - 1.0) * diff


def crps_continuous_from_quantiles(y: float, quantiles: dict[float, float]) -> float:
    """Exact closed-form continuous CRPS for piecewise-linear CDF + density-matched exponential tails.

    Computes the exact integral:
        CRPS(F, y) = integral_{-inf}^{inf} (F(x) - 1{x >= y})^2 dx

    where:
      - On [q_1, q_K], F(x) linearly interpolates sorted (tau_k, q_k) (with monotone
        rearrangement of quantile values to enforce a valid non-decreasing CDF).
      - On (-inf, q_1], F(x) = tau_1 * exp((x - q_1) / s_L),
        s_L = max(eps, tau_1 * (q_2 - q_1) / (tau_2 - tau_1)) when q_2 > q_1, tau_1 > 0, and dt > 1e-9.
      - On [q_K, +inf), 1 - F(x) = (1 - tau_K) * exp(-(x - q_K) / s_R),
        s_R = max(eps, (1 - tau_K) * (q_K - q_{K-1}) / (tau_K - tau_{K-1})) when q_K > q_{K-1}, tau_K < 1, and dt > 1e-9.
      - Near-duplicate tail levels (`dt <= 1e-9`) are treated as exact step jumps (`s = 0.0`).
      - For a single quantile or zero-spread Dirac point mass at q_1, returns exact |y - q_1|.
    """
    if not quantiles:
        raise ValueError("Quantile map must not be empty")
    if not _is_finite_number(y):
        raise ValueError(f"Observation y must be a finite real number, got {y!r}")
    y_val = float(y)

    parsed: list[tuple[float, float]] = []
    for alpha, q_hat in quantiles.items():
        if not (_is_finite_number(alpha) and _is_finite_number(q_hat)):
            raise ValueError(f"Quantile pair ({alpha!r}, {q_hat!r}) must be finite real numbers")
        a_f = float(alpha)
        if a_f < 0.0 or a_f > 1.0:
            raise ValueError(f"Quantile level alpha must be in [0.0, 1.0], got {alpha!r}")
        parsed.append((a_f, float(q_hat)))

    items = sorted(parsed)
    if len(items) == 1:
        return abs(y_val - items[0][1])

    taus = [t for t, _ in items]
    # Monotone rearrangement guarantees a valid non-decreasing CDF F(x).
    qs = sorted(q for _, q in items)

    q1 = qs[0]
    q_last = qs[-1]
    if q_last <= q1:
        return abs(y_val - q1)

    eps = 1e-12
    dt_step_tol = 1e-9
    t1 = taus[0]
    t_last = taus[-1]

    # 1. Left exponential tail (-inf, q_1]
    dt_left = taus[1] - t1
    if t1 <= 0.0 or qs[1] <= q1 or dt_left <= dt_step_tol:
        s_left = 0.0
    else:
        s_left = max(eps, t1 * (qs[1] - q1) / dt_left)

    if y_val >= q1:
        i_left = 0.5 * s_left * t1 * t1
    elif s_left <= 0.0:
        i_left = q1 - y_val
    else:
        arg_l = max(-700.0, (y_val - q1) / s_left)
        # 1/2 * s_L * t1^2 + (q_1 - y) - 2 * s_L * t1 * (1 - exp((y - q_1)/s_L))
        i_left = 0.5 * s_left * t1 * t1 + (q1 - y_val) + 2.0 * s_left * t1 * math.expm1(arg_l)

    # 2. Right exponential tail [q_K, +inf)
    p_right = 1.0 - t_last
    dt_right = t_last - taus[-2]
    if p_right <= 0.0 or q_last <= qs[-2] or dt_right <= dt_step_tol:
        s_right = 0.0
    else:
        s_right = max(eps, p_right * (q_last - qs[-2]) / dt_right)

    if y_val <= q_last:
        i_right = 0.5 * s_right * p_right * p_right
    elif s_right <= 0.0:
        i_right = y_val - q_last
    else:
        arg_r = max(-700.0, -(y_val - q_last) / s_right)
        # 1/2 * s_R * p_R^2 + (y - q_K) - 2 * s_R * p_R * (1 - exp(-(y - q_K)/s_R))
        i_right = 0.5 * s_right * p_right * p_right + (y_val - q_last) + 2.0 * s_right * p_right * math.expm1(arg_r)

    # 3. Exact piecewise-linear interior segments [q_k, q_{k+1}]
    i_mid = 0.0
    for k in range(len(qs) - 1):
        a = qs[k]
        b = qs[k + 1]
        if b <= a:
            continue
        u = taus[k]
        v = taus[k + 1]
        if y_val >= b:
            i_mid += ((b - a) / 3.0) * (u * u + u * v + v * v)
        elif y_val <= a:
            u1 = u - 1.0
            v1 = v - 1.0
            i_mid += ((b - a) / 3.0) * (u1 * u1 + u1 * v1 + v1 * v1)
        else:
            w = u + (v - u) * ((y_val - a) / (b - a))
            w1 = w - 1.0
            v1 = v - 1.0
            i_mid += ((y_val - a) / 3.0) * (u * u + u * w + w * w)
            i_mid += ((b - y_val) / 3.0) * (w1 * w1 + w1 * v1 + v1 * v1)

    total = i_left + i_mid + i_right
    if not math.isfinite(total):
        raise ValueError("Non-finite continuous CRPS integral")
    return max(0.0, total)


def crps_from_quantiles(y: float, quantiles: dict[float, float]) -> float:
    """Exact continuous CRPS from a quantile map via piecewise-linear + exponential-tail interpolation."""
    return crps_continuous_from_quantiles(y, quantiles)


def pit_cdf_from_quantiles(y: float, quantiles: dict[float, float]) -> float:
    """Exact analytic PIT CDF F(y) in (0, 1) matching `crps_continuous_from_quantiles`.

    Uses the identical monotone-rearranged piecewise-linear interior on [q_1, q_K]
    and density-matched exponential left/right tails on (-inf, q_1] and [q_K, +inf),
    satisfying d/dy CRPS(F, y) == 2 * F(y) - 1 everywhere on the real line.
    Clamped strictly to (1e-12, 1.0 - 1e-12) for Gate 3 KS uniformity testing.
    """
    if not quantiles:
        raise ValueError("Quantile map must not be empty")
    if not _is_finite_number(y):
        raise ValueError(f"Observation y must be a finite real number, got {y!r}")
    y_val = float(y)

    parsed: list[tuple[float, float]] = []
    for alpha, q_hat in quantiles.items():
        if not (_is_finite_number(alpha) and _is_finite_number(q_hat)):
            raise ValueError(f"Quantile pair ({alpha!r}, {q_hat!r}) must be finite real numbers")
        a_f = float(alpha)
        if a_f < 0.0 or a_f > 1.0:
            raise ValueError(f"Quantile level alpha must be in [0.0, 1.0], got {alpha!r}")
        parsed.append((a_f, float(q_hat)))

    eps = 1e-12
    items = sorted(parsed)
    if len(items) == 1:
        q0 = items[0][1]
        if y_val < q0:
            return eps
        if y_val > q0:
            return 1.0 - eps
        return 0.5

    taus = [t for t, _ in items]
    qs = sorted(q for _, q in items)

    q1 = qs[0]
    q_last = qs[-1]
    if q_last <= q1:
        if y_val < q1:
            return eps
        if y_val > q1:
            return 1.0 - eps
        return 0.5

    dt_step_tol = 1e-9
    t1 = taus[0]
    t_last = taus[-1]

    # 1. Left exponential tail (-inf, q_1)
    if y_val < q1:
        dt_left = taus[1] - t1
        if t1 <= 0.0 or qs[1] <= q1 or dt_left <= dt_step_tol:
            u = 0.0
        else:
            s_left = max(eps, t1 * (qs[1] - q1) / dt_left)
            arg_l = max(-700.0, (y_val - q1) / s_left)
            u = t1 * math.exp(arg_l)
        return max(eps, min(1.0 - eps, u))

    # 2. Right exponential tail (q_K, +inf)
    if y_val > q_last:
        p_right = 1.0 - t_last
        dt_right = t_last - taus[-2]
        if p_right <= 0.0 or q_last <= qs[-2] or dt_right <= dt_step_tol:
            u = 1.0
        else:
            s_right = max(eps, p_right * (q_last - qs[-2]) / dt_right)
            arg_r = max(-700.0, -(y_val - q_last) / s_right)
            u = 1.0 - p_right * math.exp(arg_r)
        return max(eps, min(1.0 - eps, u))

    # 3. Piecewise-linear interior [q_1, q_K] with midpoint tie handling on flat plateaus
    eq_indices = [idx for idx, qv in enumerate(qs) if qv == y_val]
    if eq_indices:
        u = 0.5 * (taus[eq_indices[0]] + taus[eq_indices[-1]])
        return max(eps, min(1.0 - eps, u))

    for k in range(len(qs) - 1):
        a = qs[k]
        b = qs[k + 1]
        if a <= y_val <= b and b > a:
            u = taus[k] + (taus[k + 1] - taus[k]) * ((y_val - a) / (b - a))
            return max(eps, min(1.0 - eps, u))

    return max(eps, min(1.0 - eps, t_last))


QUANTILE_LEVELS = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
QUANTILE_SCORE_VERSION = "continuous-pwl-exp-tail-v3"
_STANDARD_NORMAL_QUANTILES = {q: _STANDARD_NORMAL.inv_cdf(q) for q in QUANTILE_LEVELS}


def gaussian_quantile_score(y: float, mu: float, sigma: float) -> float:
    """Score the Gaussian baseline on the same seven quantiles as the forecast."""
    if not (_is_finite_number(y) and _is_finite_number(mu) and _is_finite_number(sigma)):
        raise ValueError("Gaussian baseline inputs y, mu, and sigma must be finite")
    if float(sigma) < 0.0:
        raise ValueError("Gaussian scale must be nonnegative")
    quantiles = {q: float(mu) + float(sigma) * z for q, z in _STANDARD_NORMAL_QUANTILES.items()}
    return crps_from_quantiles(float(y), quantiles)


def crps_gaussian(y: float, mu: float, sigma: float) -> float:
    """Exact closed-form CRPS for Normal(mu, sigma^2)."""
    if sigma <= 0.0:
        return abs(y - mu)
    z = (y - mu) / sigma
    phi = math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)
    cdf = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
    return sigma * (z * (2.0 * cdf - 1.0) + 2.0 * phi - 1.0 / math.sqrt(math.pi))


def _betacf(a: float, b: float, x: float) -> float:
    """Modified Lentz continued fraction for the regularized incomplete beta function I_x(a, b)."""
    fpmin = 1e-300
    eps = 1e-14
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, 250):
        m2 = 2 * m
        # Even step
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        # Odd step
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def regularized_incomplete_beta(x: float, a: float, b: float) -> float:
    """Pure-stdlib regularized incomplete beta function I_x(a, b) for x in [0, 1], a > 0, b > 0."""
    if a <= 0.0 or b <= 0.0:
        raise ValueError("Incomplete beta parameters a and b must be positive")
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    bt = math.exp(max(-745.0, min(700.0, log_bt)))
    if x < (a + 1.0) / (a + b + 2.0):
        val = bt * _betacf(a, b, x) / a
    else:
        val = 1.0 - bt * _betacf(b, a, 1.0 - x) / b
    return max(0.0, min(1.0, val))


def student_t_two_sided_p(t_stat: float, df: float) -> float:
    """Exact two-sided Student-t p-value P(|T_df| >= |t_stat|) via regularized incomplete beta."""
    if not math.isfinite(t_stat):
        return 0.0 if math.isinf(t_stat) else 1.0
    if df <= 0.0:
        raise ValueError("Student-t degrees of freedom must be positive")
    abs_t = abs(float(t_stat))
    if abs_t == 0.0:
        return 1.0
    if df >= 1e6:
        return math.erfc(abs_t / math.sqrt(2.0))
    x = df / (df + abs_t * abs_t)
    return regularized_incomplete_beta(x, 0.5 * df, 0.5)


def student_t_cdf(t_stat: float, df: float) -> float:
    """Exact Student-t CDF P(T_df <= t_stat) via regularized incomplete beta."""
    if not math.isfinite(t_stat):
        if math.isnan(t_stat):
            return math.nan
        return 1.0 if t_stat > 0.0 else 0.0
    two_sided = student_t_two_sided_p(t_stat, df)
    if t_stat >= 0.0:
        return 1.0 - 0.5 * two_sided
    return 0.5 * two_sided


def student_t_one_sided_p(t_stat: float, df: float, *, upper: bool = True) -> float:
    """Exact one-sided Student-t p-value P(T_df >= t_stat) (upper=True) or P(T_df <= t_stat)."""
    cdf = student_t_cdf(t_stat, df)
    return max(0.0, min(1.0, 1.0 - cdf if upper else cdf))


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


def _hansen_hodrick_hln_stats(series: Sequence[float], *, horizon: int = 1) -> dict[str, Any]:
    """Exact rectangular Hansen-Hodrick variance + HLN finite-sample multiplier.

    For MA(h-1) overlapping forecast-loss differentials:
        V_HH = gamma_0 + 2 * sum_{k=1}^{h-1} gamma_k
    Requires `h < n`, `hln_num > 0`, and `V_HH > 1e-6 * gamma_0` for HH-HLN.
    When `n <= h` or `n_eff_int = n // h < 2`, fails closed with
    `se = 0.0, t_stat = 0.0, p_value = 1.0, hln_factor = 1.0, status = "insufficient_effective_blocks"`.
    When `n_eff_int >= 2` and `V_HH <= 1e-6 * gamma_0` or `hln_num <= 0`, falls back
    cleanly to consecutive disjoint block means (100% of observations, preserving full-sample
    `mean = mu`, NEVER single-phase `vals[0::h]` or Bartlett lag h-1).
    """
    n = len(series)
    if n == 0:
        raise ValueError("series must be non-empty")
    if not _is_finite_number(horizon) or int(horizon) < 1:
        raise ValueError("horizon must be an integer >= 1")
    h = int(horizon)
    vals: list[float] = []
    for x in series:
        if not _is_finite_number(x):
            raise ValueError("series must contain only finite real numbers")
        vals.append(float(x))

    mu = sum(vals) / n
    n_eff_int = n // h
    df = max(1, n_eff_int - 1)

    if n <= h or n_eff_int < 2:
        return {
            "n": n,
            "horizon": h,
            "mean": mu,
            "se": 0.0,
            "t_stat": 0.0,
            "p_value": 1.0,
            "hln_factor": 1.0,
            "effective_blocks": n / float(h),
            "n_eff_int": n_eff_int,
            "df": df,
            "variance_method": "insufficient_effective_blocks",
            "status": "insufficient_effective_blocks",
        }

    demeaned = [x - mu for x in vals]
    gamma0 = sum(e * e for e in demeaned) / n
    max_lag = min(h - 1, n - 1)
    v_hh = gamma0
    for k in range(1, max_lag + 1):
        gamma_k = sum(demeaned[t] * demeaned[t - k] for t in range(k, n)) / n
        v_hh += 2.0 * gamma_k

    hln_num = n + 1.0 - 2.0 * h + (h * (h - 1.0)) / float(n)

    if h < n and hln_num > 0.0 and gamma0 > 0.0 and v_hh > 1e-6 * gamma0:
        hln_factor = math.sqrt(hln_num / float(n))
        se_hh = math.sqrt(v_hh / float(n))
        se_eff = se_hh / hln_factor
        t_stat = (mu / se_hh) * hln_factor if se_hh > 0.0 else 0.0
        return {
            "n": n,
            "horizon": h,
            "mean": mu,
            "se": se_eff,
            "t_stat": t_stat,
            "hln_factor": hln_factor,
            "effective_blocks": n / float(h),
            "n_eff_int": n_eff_int,
            "df": df,
            "variance_method": "hansen_hodrick_rectangular",
            "status": "ok" if n_eff_int >= 12 else "insufficient_effective_blocks",
        }

    # Non-overlapping consecutive disjoint block means fallback (100% of observations, preserves mean = mu)
    m_b = n_eff_int  # guaranteed >= 2
    block_means = [sum(vals[k * h : (k + 1) * h]) / float(h) for k in range(m_b)]
    mu_b = sum(block_means) / float(m_b)
    var_b = sum((bm - mu_b) ** 2 for bm in block_means) / float(m_b - 1)
    if gamma0 > 0.0 and var_b <= 1e-6 * (gamma0 / float(h)):
        # Exact/near-exact periodic cancellation across period h -> conservative iid block variance
        var_b = gamma0 / float(h)
    if var_b > 0.0:
        se_b = math.sqrt(var_b / float(m_b))
        t_b = mu / se_b
    else:
        se_b = 0.0
        t_b = 0.0
    return {
        "n": n,
        "horizon": h,
        "mean": mu,
        "se": se_b,
        "t_stat": t_b,
        "hln_factor": 1.0,
        "effective_blocks": n / float(h),
        "n_eff_int": n_eff_int,
        "df": df,
        "variance_method": "non_overlapping_block_fallback",
        "status": "ok" if n_eff_int >= 12 else "insufficient_effective_blocks",
    }


def diebold_mariano(
    loss_model: Sequence[float],
    loss_bench: Sequence[float],
    *,
    horizon: int = 1,
) -> dict[str, Any]:
    """Rectangular Hansen-Hodrick + HLN + Student-t_{N_eff - 1} Diebold-Mariano test.

    Negative `mean_loss_diff` / `dm_t_stat` indicates `loss_model < loss_bench`.
    Suppresses significance claims when `N_eff = floor(n / h) < 12`
    (`status = "insufficient_effective_blocks"`).
    """
    if len(loss_model) != len(loss_bench) or len(loss_model) < 5:
        raise ValueError("loss_model and loss_bench must have equal length >= 5")
    if not _is_finite_number(horizon) or int(horizon) < 1:
        raise ValueError("horizon must be an integer >= 1")
    clean_model: list[float] = []
    clean_bench: list[float] = []
    for m, b in zip(loss_model, loss_bench):
        if not (_is_finite_number(m) and _is_finite_number(b)):
            raise ValueError("loss_model and loss_bench must contain only finite real numbers")
        clean_model.append(float(m))
        clean_bench.append(float(b))

    diff = [m - b for m, b in zip(clean_model, clean_bench)]
    stats = _hansen_hodrick_hln_stats(diff, horizon=int(horizon))
    t_stat = float(stats["t_stat"])
    df = int(stats["df"])
    n_eff_int = int(stats["n_eff_int"])
    if stats["variance_method"] == "insufficient_effective_blocks":
        p_val = 1.0
    else:
        p_val = student_t_two_sided_p(t_stat, df) if math.isfinite(t_stat) else 1.0

    bench_mean = sum(clean_bench) / len(clean_bench)
    model_mean = sum(clean_model) / len(clean_model)
    skill_pct = (1.0 - model_mean / bench_mean) * 100.0 if bench_mean > 0.0 else 0.0

    sufficient = n_eff_int >= 12 and stats["variance_method"] != "insufficient_effective_blocks"
    return {
        "n": stats["n"],
        "horizon": stats["horizon"],
        "effective_blocks": round(float(stats["effective_blocks"]), 4),
        "non_overlapping_eval_blocks": n_eff_int,
        "df": df,
        "hln_factor": round(float(stats["hln_factor"]), 6),
        "variance_method": stats["variance_method"],
        "mean_loss_diff": round(float(stats["mean"]), 6),
        "hac_se": round(float(stats["se"]), 6),
        "dm_t_stat": round(t_stat, 4),
        "p_value": round(p_val, 6),
        "skill_pct": round(skill_pct, 3),
        "status": "ok" if sufficient else "insufficient_effective_blocks",
        "significance_suppressed": not sufficient,
        "significant_at_05": bool(sufficient and p_val < 0.05),
        "significant_at_01": bool(sufficient and p_val < 0.01),
        "suppression_reason": None if sufficient else "insufficient_effective_blocks (N_eff < 12)",
    }


def _clark_west_from_f_series(
    f_series: Sequence[float],
    *,
    sq1_mean: float,
    sq2_mean: float,
    horizon: int = 1,
) -> dict[str, Any]:
    stats = _hansen_hodrick_hln_stats(f_series, horizon=horizon)
    t_stat = float(stats["t_stat"])
    df = int(stats["df"])
    n_eff_int = int(stats["n_eff_int"])
    if stats["variance_method"] == "insufficient_effective_blocks":
        p_one_sided = 1.0
        p_two_sided = 1.0
    else:
        p_one_sided = student_t_one_sided_p(t_stat, df, upper=True) if math.isfinite(t_stat) else 1.0
        p_two_sided = student_t_two_sided_p(t_stat, df) if math.isfinite(t_stat) else 1.0
    sufficient = n_eff_int >= 12 and stats["variance_method"] != "insufficient_effective_blocks"
    return {
        "n": stats["n"],
        "horizon": stats["horizon"],
        "effective_blocks": round(float(stats["effective_blocks"]), 4),
        "non_overlapping_eval_blocks": n_eff_int,
        "df": df,
        "hln_factor": round(float(stats["hln_factor"]), 6),
        "variance_method": stats["variance_method"],
        "mean_f": round(float(stats["mean"]), 6),
        "hac_se": round(float(stats["se"]), 6),
        "cw_t_stat": round(t_stat, 4),
        "p_value_one_sided": round(p_one_sided, 6),
        "p_value_two_sided": round(p_two_sided, 6),
        "p_value": round(p_one_sided, 6),
        "mspe_restricted": round(sq1_mean, 6),
        "mspe_unrestricted": round(sq2_mean, 6),
        "mspe_adjusted_gain": round(float(stats["mean"]), 6),
        "status": "ok" if sufficient else "insufficient_effective_blocks",
        "significance_suppressed": not sufficient,
        "significant_at_05": bool(sufficient and p_one_sided < 0.05),
        "significant_at_01": bool(sufficient and p_one_sided < 0.01),
        "suppression_reason": None if sufficient else "insufficient_effective_blocks (N_eff < 12)",
    }


def clark_west_from_errors(
    e_bench: Sequence[float],
    e_model: Sequence[float],
    yhat_bench: Sequence[float],
    yhat_model: Sequence[float],
    *,
    horizon: int = 1,
) -> dict[str, Any]:
    """Nested-model Clark-West (2007) test from explicit forecast errors and point forecasts."""
    n = len(e_bench)
    if n < 5 or not (len(e_model) == len(yhat_bench) == len(yhat_model) == n):
        raise ValueError("All Clark-West input sequences must have equal length >= 5")
    if not _is_finite_number(horizon) or int(horizon) < 1:
        raise ValueError("horizon must be an integer >= 1")
    f_series: list[float] = []
    sq1_sum = 0.0
    sq2_sum = 0.0
    for eb, em, yb, ym in zip(e_bench, e_model, yhat_bench, yhat_model):
        if not all(_is_finite_number(v) for v in (eb, em, yb, ym)):
            raise ValueError("Clark-West inputs must contain only finite real numbers")
        eb_f, em_f, yb_f, ym_f = float(eb), float(em), float(yb), float(ym)
        sq1 = eb_f * eb_f
        sq2 = em_f * em_f
        sq1_sum += sq1
        sq2_sum += sq2
        f_series.append(sq1 - (sq2 - (yb_f - ym_f) ** 2))
    return _clark_west_from_f_series(
        f_series,
        sq1_mean=sq1_sum / n,
        sq2_mean=sq2_sum / n,
        horizon=int(horizon),
    )


def clark_west_test(
    actuals: Sequence[float],
    pred_restricted: Sequence[float],
    pred_unrestricted: Sequence[float],
    *,
    horizon: int = 1,
) -> dict[str, Any]:
    """Nested-model Clark-West (2007) MSPE-adjusted one-sided test with HH-HLN Student-t_{N_eff-1}.

    Model 1 (`pred_restricted`) is the parsimonious benchmark nested inside Model 2
    (`pred_unrestricted`):
        f_t = e_{1,t}^2 - [e_{2,t}^2 - (y_hat_{1,t} - y_hat_{2,t})^2]
    Positive `mean_f` / `cw_t_stat` favors the larger unrestricted model (upper one-sided test).
    """
    n = len(actuals)
    if n < 5 or len(pred_restricted) != n or len(pred_unrestricted) != n:
        raise ValueError("actuals, pred_restricted, and pred_unrestricted must have equal length >= 5")
    if not _is_finite_number(horizon) or int(horizon) < 1:
        raise ValueError("horizon must be an integer >= 1")
    f_series: list[float] = []
    sq1_sum = 0.0
    sq2_sum = 0.0
    for y, y1, y2 in zip(actuals, pred_restricted, pred_unrestricted):
        if not all(_is_finite_number(v) for v in (y, y1, y2)):
            raise ValueError("Clark-West inputs must contain only finite real numbers")
        yf, y1f, y2f = float(y), float(y1), float(y2)
        e1 = yf - y1f
        e2 = yf - y2f
        sq1 = e1 * e1
        sq2 = e2 * e2
        sq1_sum += sq1
        sq2_sum += sq2
        f_series.append(sq1 - (sq2 - (y1f - y2f) ** 2))

    return _clark_west_from_f_series(
        f_series,
        sq1_mean=sq1_sum / n,
        sq2_mean=sq2_sum / n,
        horizon=int(horizon),
    )


def benjamini_hochberg_fdr(
    p_values: Sequence[float],
    q: float = 0.10,
) -> dict[str, Any]:
    """Benjamini-Hochberg (1995) step-up FDR control returning adjusted q-values & rejections."""
    if not (0.0 < float(q) <= 1.0):
        raise ValueError("FDR level q must be in (0, 1]")
    m = len(p_values)
    if m == 0:
        return {
            "n_tests": 0,
            "q_level": float(q),
            "n_rejected": 0,
            "rejected_indices": [],
            "rejected": [],
            "adjusted_p_values": [],
            "bh_threshold_p": 0.0,
        }
    clean_p: list[float] = []
    for idx, p in enumerate(p_values):
        pf = float(p)
        if not math.isfinite(pf) or pf < 0.0 or pf > 1.0:
            raise ValueError(f"p_values[{idx}] must be finite and in [0, 1], got {p!r}")
        clean_p.append(pf)

    order = sorted(range(m), key=lambda idx: clean_p[idx])
    adj_sorted = [0.0] * m
    running_min = 1.0
    for rank_desc in range(m, 0, -1):
        p_val = clean_p[order[rank_desc - 1]]
        bh_val = min(1.0, (m / float(rank_desc)) * p_val)
        running_min = min(running_min, bh_val)
        adj_sorted[rank_desc - 1] = running_min

    # Largest k such that p_(k) <= (k / m) * q
    max_k = 0
    for k in range(1, m + 1):
        if clean_p[order[k - 1]] <= (k / float(m)) * float(q) + 1e-15:
            max_k = k

    adjusted = [0.0] * m
    rejected = [False] * m
    for pos, orig_idx in enumerate(order):
        adjusted[orig_idx] = round(adj_sorted[pos], 10)
        if pos < max_k:
            rejected[orig_idx] = True

    return {
        "n_tests": m,
        "q_level": float(q),
        "n_rejected": max_k,
        "rejected_indices": [i for i, flag in enumerate(rejected) if flag],
        "rejected": rejected,
        "adjusted_p_values": adjusted,
        "bh_threshold_p": round((max_k / float(m)) * float(q), 8) if max_k > 0 else 0.0,
    }


def deflated_sharpe_ratio(
    sr_observed: float,
    sr_trials_variance: float,
    n_eff: float,
    m_trials: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    rho1_autocorr: float = 0.0,
) -> dict[str, Any]:
    """Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio correcting for selection bias, non-normality & AR(1).

    Fails closed (`dsr = 0.0, passes_95 = False`) on non-finite inputs, invalid `m_trials < 1`,
    insufficient effective observations (`n_eff < 2`), invalid `rho1_autocorr` outside `(-1, 1)`,
    Pearson-impossible moments (`kurtosis < skewness^2 + 1`), or collapsed Mertens variance
    (`raw_vf <= 0` or `eff_vf < 0.25 * (1 + 0.5 * sr^2)`). When `m_trials > 1` and
    `sr_trials_variance <= 0.0`, falls back to null sampling variance `1.0 / max(1.0, n_eff - 1.0)`
    (never `sr0 = 0.0`). Also computes Bailey & Lopez de Prado Minimum Track Record Length (`min_trl`).
    """
    def _fail(
        status: str,
        *,
        sr0_val: float = 0.0,
        e_max_z_val: float = 0.0,
    ) -> dict[str, Any]:
        return {
            "dsr": 0.0,
            "z_stat": 0.0,
            "p_value": 1.0,
            "e_max_z": round(float(e_max_z_val), 4) if _is_finite_number(e_max_z_val) else 0.0,
            "sr_observed": round(float(sr_observed), 6) if _is_finite_number(sr_observed) else None,
            "sr_benchmark_max": round(float(sr0_val), 6) if _is_finite_number(sr0_val) else 0.0,
            "sr_se": None,
            "n_eff": float(n_eff) if _is_finite_number(n_eff) else None,
            "m_trials": int(m_trials) if (_is_finite_number(m_trials) and int(m_trials) >= 1) else 0,
            "skewness": float(skewness) if _is_finite_number(skewness) else None,
            "kurtosis": float(kurtosis) if _is_finite_number(kurtosis) else None,
            "rho1_autocorr": float(rho1_autocorr) if _is_finite_number(rho1_autocorr) else None,
            "ar1_var_mult": None,
            "min_track_record_length": None,
            "min_trl": None,
            "passes_95": False,
            "status": status,
        }

    if not all(
        _is_finite_number(v)
        for v in (sr_observed, sr_trials_variance, n_eff, m_trials, skewness, kurtosis, rho1_autocorr)
    ):
        return _fail("invalid_non_finite_input")

    m_f = float(m_trials)
    m_int = int(m_f)
    if m_int < 1 or m_f != float(m_int):
        return _fail("invalid_m_trials")

    sr_f = float(sr_observed)
    stv_f = float(sr_trials_variance)
    n_eff_f = float(n_eff)
    skew_f = float(skewness)
    kurt_f = float(kurtosis)
    rho1_f = float(rho1_autocorr)

    if not (-1.0 < rho1_f < 1.0):
        return _fail("invalid_autocorrelation")

    if n_eff_f < 2.0:
        return _fail("insufficient_effective_observations")

    dof = max(1.0, n_eff_f - 1.0)
    # False Strategy Theorem benchmark SR_0 (Bailey & Lopez de Prado 2014 Eq. 8)
    if m_int > 1:
        eff_trials_var = stv_f if stv_f > 0.0 else (1.0 / dof)
        p1 = max(1e-12, min(1.0 - 1e-12, 1.0 - 1.0 / float(m_int)))
        p2 = max(1e-12, min(1.0 - 1e-12, 1.0 - 1.0 / (float(m_int) * math.e)))
        z1 = _STANDARD_NORMAL.inv_cdf(p1)
        z2 = _STANDARD_NORMAL.inv_cdf(p2)
        e_max_z = (1.0 - _EULER_MASCHERONI) * z1 + _EULER_MASCHERONI * z2
        sr0 = math.sqrt(eff_trials_var) * e_max_z
    else:
        if stv_f < 0.0:
            return _fail("invalid_trials_variance")
        e_max_z = 0.0
        sr0 = 0.0

    # Enforce Pearson's inequality (kurtosis >= skewness^2 + 1) and reject collapsed Mertens variance
    gaussian_vf = 1.0 + 0.5 * (sr_f ** 2)
    pearson_lb = skew_f * skew_f + 1.0
    kurt_eff = max(kurt_f, pearson_lb)
    raw_vf = 1.0 - skew_f * sr_f + ((kurt_f - 1.0) / 4.0) * (sr_f ** 2)
    eff_vf = 1.0 - skew_f * sr_f + ((kurt_eff - 1.0) / 4.0) * (sr_f ** 2)
    if kurt_f < pearson_lb - 1e-9 or raw_vf <= 0.0 or eff_vf < 0.25 * gaussian_vf:
        return _fail("invalid_nonnormal_moments", sr0_val=sr0, e_max_z_val=e_max_z)

    # Lo (2002) AR(1) long-run variance scaling (strictly 1.0 when rho1_autocorr == 0.0)
    ar1_var_mult = (1.0 + rho1_f) / (1.0 - rho1_f)
    eff_var_scaled = eff_vf * ar1_var_mult
    sr_se = math.sqrt(eff_var_scaled / dof)
    z_dsr = (sr_f - sr0) / sr_se
    dsr = _STANDARD_NORMAL.cdf(z_dsr)

    z_95 = _STANDARD_NORMAL.inv_cdf(0.95)
    if sr_f > sr0 + 1e-12:
        min_trl_val: float | None = round(1.0 + eff_var_scaled * ((z_95 / (sr_f - sr0)) ** 2), 2)
    else:
        min_trl_val = None

    return {
        "dsr": round(dsr, 6),
        "z_stat": round(z_dsr, 4),
        "p_value": round(1.0 - dsr, 6),
        "e_max_z": round(e_max_z, 4),
        "sr_observed": round(sr_f, 6),
        "sr_benchmark_max": round(sr0, 6),
        "sr_se": round(sr_se, 6),
        "n_eff": n_eff_f,
        "m_trials": m_int,
        "skewness": skew_f,
        "kurtosis": kurt_f,
        "rho1_autocorr": round(rho1_f, 6),
        "ar1_var_mult": round(ar1_var_mult, 6),
        "min_track_record_length": min_trl_val,
        "min_trl": min_trl_val,
        "passes_95": bool(dsr >= 0.95),
        "status": "ok",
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


def _auto_stationary_block_len(vals: Sequence[float]) -> float:
    """Pure-stdlib Politis & White (2004) / Patton-Politis-White (2009) automatic block length."""
    n = len(vals)
    if n < 8:
        return 1.0
    mu = sum(vals) / n
    centered = [x - mu for x in vals]
    r0 = sum(e * e for e in centered) / n
    if r0 <= 1e-18:
        return 1.0

    k_max = min(max(1, n // 4), max(5, int(math.ceil(math.sqrt(n))) + 5))
    k_n = max(5, int(math.ceil(math.sqrt(math.log10(max(10, n))))))
    thresh = 2.0 * math.sqrt(math.log10(max(10, n)) / float(n))

    covs: list[float] = [r0]
    rhos: list[float] = [1.0]
    for k in range(1, k_max + 1):
        ck = sum(centered[t] * centered[t - k] for t in range(k, n)) / n
        covs.append(ck)
        rhos.append(ck / r0)

    # First lag m where K_N consecutive autocorrelations fall below 2*sqrt(log10(n)/n)
    m_hat = k_max
    for m in range(1, max(2, k_max - k_n + 2)):
        end_j = min(k_max, m + k_n - 1)
        if all(abs(rhos[j]) < thresh for j in range(m, end_j + 1)):
            m_hat = m - 1
            break
    big_m = min(k_max, max(1, 2 * m_hat))

    def _trapezoid(u: float) -> float:
        au = abs(u)
        if au <= 0.5:
            return 1.0
        if au <= 1.0:
            return 2.0 * (1.0 - au)
        return 0.0

    g0 = covs[0]
    g_hat = 0.0
    for k in range(1, big_m + 1):
        w = _trapezoid(k / float(big_m))
        g0 += 2.0 * w * covs[k]
        g_hat += 2.0 * w * float(k) * covs[k]

    cap = max(1.0, min(n / 3.0, math.ceil(3.0 * (n ** (1.0 / 3.0)))))
    if g0 <= 1e-15 or abs(g_hat) <= 1e-18:
        return 1.0
    d_sb = 2.0 * g0 * g0
    b_opt = ((2.0 * g_hat * g_hat / d_sb) ** (1.0 / 3.0)) * (n ** (1.0 / 3.0))
    if not math.isfinite(b_opt):
        return 1.0
    return max(1.0, min(cap, b_opt))


def stationary_block_bootstrap_ci(
    diffs: Sequence[float],
    *,
    alpha: float = 0.05,
    n_boot: int = 1000,
    expected_block_len: float | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Pure-stdlib Politis & Romano (1994) Stationary Block Bootstrap CI for paired differentials.

    Resamples contiguous circular blocks with geometric lengths (`p_restart = 1 / b`) so
    dependence in overlapping or autocorrelated trial loss differentials is preserved.
    When `expected_block_len` is None, automatically selects optimal block length via
    Patton-Politis-White (2009) flat-top lag-window estimation.
    """
    n = len(diffs)
    if n < 2:
        raise ValueError("diffs must contain at least 2 finite observations")
    vals: list[float] = []
    for x in diffs:
        if not _is_finite_number(x):
            raise ValueError("diffs must contain only finite real numbers")
        vals.append(float(x))

    if not _is_finite_number(alpha) or not (0.0 < float(alpha) < 1.0):
        raise ValueError(f"alpha must be in (0, 1), got {alpha!r}")
    alpha_f = float(alpha)

    if isinstance(n_boot, bool) or not isinstance(n_boot, int) or n_boot < 1:
        raise ValueError(f"n_boot must be an integer >= 1, got {n_boot!r}")

    if expected_block_len is None:
        b_len = _auto_stationary_block_len(vals)
        auto_selected = True
    else:
        if not _is_finite_number(expected_block_len) or float(expected_block_len) < 1.0:
            raise ValueError(f"expected_block_len must be >= 1.0, got {expected_block_len!r}")
        b_len = min(float(n), float(expected_block_len))
        auto_selected = False

    p_restart = min(1.0, max(1.0 / float(n), 1.0 / b_len))
    obs_mean = sum(vals) / float(n)

    rng = random.Random(int(seed))
    boot_means: list[float] = []
    for _ in range(n_boot):
        idx = rng.randrange(n)
        acc = vals[idx]
        for _ in range(n - 1):
            if rng.random() < p_restart:
                idx = rng.randrange(n)
            else:
                idx += 1
                if idx >= n:
                    idx = 0
            acc += vals[idx]
        boot_means.append(acc / float(n))

    boot_means.sort()
    b_mean = sum(boot_means) / float(n_boot)
    b_var = sum((m - b_mean) ** 2 for m in boot_means) / max(1, n_boot - 1)
    boot_se = math.sqrt(max(0.0, b_var))

    def _pctile(sorted_arr: list[float], q: float) -> float:
        if len(sorted_arr) == 1:
            return sorted_arr[0]
        pos = max(0.0, min(float(len(sorted_arr) - 1), q * (len(sorted_arr) - 1)))
        lo = int(math.floor(pos))
        hi = min(len(sorted_arr) - 1, lo + 1)
        frac = pos - lo
        return sorted_arr[lo] * (1.0 - frac) + sorted_arr[hi] * frac

    ci_low = _pctile(boot_means, 0.5 * alpha_f)
    ci_high = _pctile(boot_means, 1.0 - 0.5 * alpha_f)
    # Centered two-sided bootstrap p-value under H0: E[d_t] = 0
    abs_obs = abs(obs_mean)
    if abs_obs <= 1e-15:
        p_val = 1.0
    else:
        exceed = sum(1 for bm in boot_means if abs(bm - obs_mean) >= abs_obs)
        p_val = (exceed + 1.0) / float(n_boot + 1)
    ci_excludes_zero = (ci_low > 0.0) or (ci_high < 0.0)

    return {
        "n": n,
        "mean": round(obs_mean, 6),
        "boot_mean": round(b_mean, 6),
        "boot_se": round(boot_se, 6),
        "alpha": alpha_f,
        "ci_low": round(ci_low, 6),
        "ci_high": round(ci_high, 6),
        "p_value": round(min(1.0, max(0.0, p_val)), 6),
        "ci_excludes_zero": ci_excludes_zero,
        "significant": ci_excludes_zero,
        "expected_block_len": round(b_len, 4),
        "auto_block_len": auto_selected,
        "p_restart": round(p_restart, 6),
        "n_boot": n_boot,
        "seed": int(seed),
    }


def sequential_e_value_compare(
    loss_model: Sequence[float],
    loss_bench: Sequence[float],
    *,
    horizon: int = 1,
    alpha: float = 0.05,
    bet_grid: Sequence[float] = (0.05, 0.15, 0.30, 0.45),
) -> dict[str, Any]:
    """Anytime-valid sequential e-process comparing `loss_model` vs `loss_bench` across `h` phases.

    Guards against repeated weekly peeking (optional stopping) via Ville's inequality:
        P_{H0}(sup_t E_t >= 1 / alpha) <= alpha.

    For overlapping `horizon`-step forecasts, splits the loss improvement series
    `d_t = loss_bench[t] - loss_model[t]` into `h` strictly non-overlapping phase sub-chains
    `r = 0..h-1`. Each sub-chain constructs a strictly predictable bounded-betting nonnegative
    supermartingale mixture over `bet_grid` using causal past-only scale normalization; the
    combined e-value is the arithmetic average across all `h` phases (valid under arbitrary
    inter-phase dependence by Vovk & Wang 2021).
    """
    n = len(loss_model)
    if n != len(loss_bench) or n < 2:
        raise ValueError("loss_model and loss_bench must have equal length >= 2")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon < 1:
        raise ValueError("horizon must be an integer >= 1")
    if not _is_finite_number(alpha) or not (0.0 < float(alpha) < 1.0):
        raise ValueError("alpha must be finite and in (0, 1)")
    alpha_f = float(alpha)

    clean_m: list[float] = []
    clean_b: list[float] = []
    for m_v, b_v in zip(loss_model, loss_bench):
        if not (_is_finite_number(m_v) and _is_finite_number(b_v)):
            raise ValueError("loss_model and loss_bench must contain only finite real numbers")
        clean_m.append(float(m_v))
        clean_b.append(float(b_v))

    grid = [float(lam) for lam in bet_grid if _is_finite_number(lam) and 0.0 < float(lam) <= 0.75]
    if not grid:
        grid = [0.05, 0.15, 0.30, 0.45]

    # Positive gain_t means model strictly beats benchmark (loss_model < loss_bench).
    gains = [b - m for m, b in zip(clean_m, clean_b)]
    h = int(horizon)
    n_phases = min(h, n)
    phase_e_values: list[float] = []
    phase_max_e_values: list[float] = []

    for phase in range(n_phases):
        sub = gains[phase::h]
        if len(sub) < 2:
            phase_e_values.append(1.0)
            phase_max_e_values.append(1.0)
            continue

        # Strictly causal predictable scale (RMS of strictly past sub-chain observations)
        log_wealth = [0.0 for _ in grid]
        max_phase_e = 1.0
        sum_sq_past = 0.0
        for idx, g_val in enumerate(sub):
            if idx == 0:
                # Burn-in first step establishes strictly causal scale without peeking.
                sum_sq_past += g_val * g_val
                continue
            scale_past = math.sqrt(sum_sq_past / float(idx))
            sum_sq_past += g_val * g_val
            if scale_past <= 1e-12:
                x_t = 0.0 if abs(g_val) <= 1e-12 else (1.0 if g_val > 0.0 else -1.0)
            else:
                x_t = max(-1.0, min(1.0, g_val / (2.5 * scale_past)))
            for j, lam in enumerate(grid):
                factor = max(1e-12, 1.0 + lam * x_t)
                log_wealth[j] = max(-700.0, min(700.0, log_wealth[j] + math.log(factor)))
            # Mixture e-value at step idx (log-sum-exp for numerical stability)
            m_log = max(log_wealth)
            cur_e = math.exp(m_log) * (sum(math.exp(lw - m_log) for lw in log_wealth) / float(len(grid)))
            if cur_e > max_phase_e:
                max_phase_e = cur_e

        m_log = max(log_wealth)
        end_e = math.exp(m_log) * (sum(math.exp(lw - m_log) for lw in log_wealth) / float(len(grid)))
        phase_e_values.append(end_e)
        phase_max_e_values.append(max_phase_e)

    e_total = sum(phase_e_values) / float(len(phase_e_values))
    max_e_total = sum(phase_max_e_values) / float(len(phase_max_e_values))
    threshold = 1.0 / alpha_f
    anytime_p = min(1.0, 1.0 / max(1e-12, e_total))
    mean_loss_diff = sum(m - b for m, b in zip(clean_m, clean_b)) / float(n)
    return {
        "n": n,
        "horizon": h,
        "n_phases": n_phases,
        "effective_blocks": round(n / float(h), 4),
        "alpha": alpha_f,
        "threshold": round(threshold, 4),
        "e_value": round(e_total, 6) if e_total < 1e9 else float(e_total),
        "max_e_value": round(max_e_total, 6) if max_e_total < 1e9 else float(max_e_total),
        "log_e_value": round(math.log(max(1e-300, e_total)), 6),
        "anytime_p_value": round(anytime_p, 6),
        "reject_h0": bool(e_total >= threshold),
        "mean_loss_diff": round(mean_loss_diff, 6),
        "model_beats_benchmark": bool(mean_loss_diff < 0.0),
        "phase_e_values": [round(ev, 4) if ev < 1e9 else float(ev) for ev in phase_e_values],
        "status": "ok",
    }


def e_bh_fdr(
    e_values: Sequence[float],
    *,
    alpha: float = 0.10,
) -> dict[str, Any]:
    """Wang & Ramdas (2022) e-BH procedure controlling FDR <= alpha under ARBITRARY dependence."""
    if not _is_finite_number(alpha) or not (0.0 < float(alpha) <= 1.0):
        raise ValueError("FDR level alpha must be finite and in (0, 1]")
    alpha_f = float(alpha)
    m = len(e_values)
    if m == 0:
        return {
            "n_tests": 0,
            "alpha": alpha_f,
            "n_rejected": 0,
            "rejected_indices": [],
            "rejected": [],
            "adjusted_q_values": [],
            "threshold_e_value": None,
            "status": "ok",
        }

    clean_e: list[float] = []
    for idx, ev in enumerate(e_values):
        if not _is_finite_number(ev) or float(ev) < 0.0:
            raise ValueError(f"e_values[{idx}] must be finite and >= 0, got {ev!r}")
        clean_e.append(float(ev))

    order = sorted(range(m), key=lambda i: clean_e[i], reverse=True)
    max_k = 0
    for k in range(1, m + 1):
        req = float(m) / (alpha_f * float(k))
        if clean_e[order[k - 1]] + 1e-15 >= req:
            max_k = k

    # Monotone adjusted e-BH q-values: q_(k) = min_{j >= k} min(1, m / (j * e_(j)))
    q_sorted = [1.0] * m
    running_min = 1.0
    for rank_desc in range(m, 0, -1):
        ev = clean_e[order[rank_desc - 1]]
        raw_q = 1.0 if ev <= 0.0 else min(1.0, float(m) / (float(rank_desc) * ev))
        running_min = min(running_min, raw_q)
        q_sorted[rank_desc - 1] = running_min

    rejected = [False] * m
    adjusted_q = [1.0] * m
    for pos, orig_idx in enumerate(order):
        adjusted_q[orig_idx] = round(q_sorted[pos], 10)
        if pos < max_k:
            rejected[orig_idx] = True

    thresh_e = round(float(m) / (alpha_f * float(max_k)), 6) if max_k > 0 else round(float(m) / alpha_f, 6)
    return {
        "n_tests": m,
        "alpha": alpha_f,
        "n_rejected": max_k,
        "rejected_indices": [i for i, flag in enumerate(rejected) if flag],
        "rejected": rejected,
        "adjusted_q_values": adjusted_q,
        "threshold_e_value": thresh_e,
        "status": "ok",
    }


def e_backtest_es(
    returns: Sequence[float],
    var_forecasts: Sequence[float],
    es_forecasts: Sequence[float],
    *,
    alpha: float = 0.05,
    reject_alpha: float = 0.05,
    bet_grid: Sequence[float] = (0.05, 0.15, 0.30, 0.50),
) -> dict[str, Any]:
    """Sequential left-tail Expected Shortfall (ES) e-backtest (Wang, Wei & Wang, Management Science 2026).

    Convention:
      - Standard return convention (default): `returns` are signed returns (losses negative) and
        `es_forecasts <= var_forecasts <= 0`. Internally converts to nonnegative tail losses
        `L_t = -r_t`, `v_t = -VaR_t`, `s_t = -ES_t` (so `s_t >= v_t >= 0`).
      - Also supports explicit loss convention where `es_forecasts >= var_forecasts > 0`
        (detected automatically when all `es_forecasts > 0` and `es_forecasts >= var_forecasts`).

    Under H0 (`ES_alpha(L_t | F_{t-1}) <= s_t` at `v_t = VaR_alpha`), the step e-variable
        e_t = (L_t - v_t)_+ / (alpha * max(s_t - v_t, eps))
    satisfies E[e_t | F_{t-1}] <= 1. Blending across `bet_grid` yields a nonnegative
    supermartingale `M_t = mean_lam prod_{i<=t} (1 - lam + lam * e_i)` that grows exponentially
    whenever left-tail ES is systematically underestimated.
    """
    n = len(returns)
    if n == 0 or len(var_forecasts) != n or len(es_forecasts) != n:
        raise ValueError("returns, var_forecasts, and es_forecasts must be equal non-empty sequences")
    if not _is_finite_number(alpha) or not (0.0 < float(alpha) < 0.5):
        raise ValueError("alpha must be finite and in (0, 0.5)")
    if not _is_finite_number(reject_alpha) or not (0.0 < float(reject_alpha) < 1.0):
        raise ValueError("reject_alpha must be finite and in (0, 1)")
    alpha_f = float(alpha)
    rej_alpha_f = float(reject_alpha)

    rets_f: list[float] = []
    vars_f: list[float] = []
    ess_f: list[float] = []
    for r, v, s in zip(returns, var_forecasts, es_forecasts):
        if not (_is_finite_number(r) and _is_finite_number(v) and _is_finite_number(s)):
            raise ValueError("returns, var_forecasts, and es_forecasts must be finite real numbers")
        rets_f.append(float(r))
        vars_f.append(float(v))
        ess_f.append(float(s))

    # Auto-detect positive-loss convention vs signed-return left-tail convention
    is_loss_convention = all(s > 0.0 and s >= v - 1e-12 for v, s in zip(vars_f, ess_f))
    if is_loss_convention:
        losses = rets_f
        v_loss = vars_f
        s_loss = ess_f
    else:
        losses = [-r for r in rets_f]
        v_loss = [-v for v in vars_f]
        s_loss = [-s for s in ess_f]

    grid = [float(lam) for lam in bet_grid if _is_finite_number(lam) and 0.0 < float(lam) <= 0.5]
    if not grid:
        grid = [0.05, 0.15, 0.30, 0.50]

    log_wealth = [0.0 for _ in grid]
    max_e = 1.0
    step_es: list[float] = []
    exceed_count = 0

    for l_t, v_t, s_t in zip(losses, v_loss, s_loss):
        gap = s_t - v_t
        if gap <= 1e-9:
            # Degenerate ES == VaR forecast: fail-conservative finite floor so genuine breaches register
            gap = max(1e-6, 0.10 * abs(v_t) if abs(v_t) > 1e-6 else 1e-4)
        excess = max(0.0, l_t - v_t)
        if excess > 0.0:
            exceed_count += 1
        e_step = excess / (alpha_f * gap)
        step_es.append(e_step)
        for j, lam in enumerate(grid):
            fac = max(1e-12, (1.0 - lam) + lam * e_step)
            log_wealth[j] = max(-700.0, min(700.0, log_wealth[j] + math.log(fac)))
        m_log = max(log_wealth)
        cur_e = math.exp(m_log) * (sum(math.exp(lw - m_log) for lw in log_wealth) / float(len(grid)))
        if cur_e > max_e:
            max_e = cur_e

    m_log = max(log_wealth)
    final_e = math.exp(m_log) * (sum(math.exp(lw - m_log) for lw in log_wealth) / float(len(grid)))
    threshold = 1.0 / rej_alpha_f
    anytime_p = min(1.0, 1.0 / max(1e-12, final_e))
    return {
        "n": n,
        "alpha": alpha_f,
        "reject_alpha": rej_alpha_f,
        "threshold": round(threshold, 4),
        "convention": "positive_loss" if is_loss_convention else "signed_return_left_tail",
        "e_value": round(final_e, 6) if final_e < 1e9 else float(final_e),
        "max_e_value": round(max_e, 6) if max_e < 1e9 else float(max_e),
        "log_e_value": round(math.log(max(1e-300, final_e)), 6),
        "anytime_p_value": round(anytime_p, 6),
        "reject_model": bool(final_e >= threshold),
        "exceedance_count": exceed_count,
        "exceedance_rate": round(exceed_count / float(n), 6),
        "mean_step_e": round(sum(step_es) / float(n), 6),
        "status": "ok",
    }


def hansen_spa_test(
    benchmark_loss: Sequence[float],
    model_losses: Sequence[Sequence[float]] | dict[str, Sequence[float]],
    *,
    n_boot: int = 1000,
    expected_block_len: float | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Hansen (2005) Test for Superior Predictive Ability (SPA) using Stationary Block Bootstrap.

    Tests H0: max_{k=1..M} E[L_{0,t} - L_{k,t}] <= 0 (no model beats the benchmark) using
    common-index Politis & Romano (1994) stationary block resampling to preserve cross-model
    contemporaneous correlation and serial dependence.

    Returns lower (`p_value_lower`), consistent (`p_value_consistent`, primary `p_value`),
    and upper (`p_value_upper`, White Reality Check bound) p-values with
        p_value_lower <= p_value_consistent <= p_value_upper.
    """
    n = len(benchmark_loss)
    if n < 5:
        raise ValueError("benchmark_loss must contain at least 5 finite observations")
    if isinstance(n_boot, bool) or not isinstance(n_boot, int) or n_boot < 1:
        raise ValueError("n_boot must be an integer >= 1")

    bench: list[float] = []
    for x in benchmark_loss:
        if not _is_finite_number(x):
            raise ValueError("benchmark_loss must contain only finite real numbers")
        bench.append(float(x))

    model_names: list[str] = []
    diff_matrix: list[list[float]] = []
    if isinstance(model_losses, dict):
        items = list(model_losses.items())
    else:
        items = [(f"model_{i}", seq) for i, seq in enumerate(model_losses)]

    if not items:
        raise ValueError("model_losses must contain at least 1 candidate model")

    for name, seq in items:
        if len(seq) != n:
            raise ValueError(f"model {name!r} length {len(seq)} != benchmark length {n}")
        d_k: list[float] = []
        for b_v, m_v in zip(bench, seq):
            if not _is_finite_number(m_v):
                raise ValueError(f"model {name!r} contains non-finite loss value")
            d_k.append(b_v - float(m_v))
        model_names.append(str(name))
        diff_matrix.append(d_k)

    m_models = len(diff_matrix)
    means: list[float] = []
    omegas: list[float] = []
    t_stats: list[float] = []
    root_n = math.sqrt(float(n))

    for d_k in diff_matrix:
        mu_k, se_k, _ = newey_west_se(d_k)
        omega_k = se_k * root_n
        means.append(mu_k)
        omegas.append(omega_k)
        t_stats.append((root_n * mu_k / omega_k) if omega_k > 1e-12 else 0.0)

    best_idx = max(range(m_models), key=lambda k: t_stats[k])
    t_spa = max(0.0, t_stats[best_idx])

    if expected_block_len is None:
        auto_bs = [_auto_stationary_block_len(d_k) for d_k in diff_matrix]
        b_len = max(1.0, sum(auto_bs) / float(len(auto_bs)))
        auto_selected = True
    else:
        if not _is_finite_number(expected_block_len) or float(expected_block_len) < 1.0:
            raise ValueError("expected_block_len must be >= 1.0")
        b_len = min(float(n), float(expected_block_len))
        auto_selected = False

    p_restart = min(1.0, max(1.0 / float(n), 1.0 / b_len))
    # Hansen (2005) consistent recentering threshold: -sqrt(2 * log(log(n)))
    ll_n = math.log(max(math.e, math.log(max(3, n))))
    c_thresh = -math.sqrt(2.0 * ll_n)

    # Recentering targets g_l, g_c, g_u for each model k
    g_lower = [max(0.0, means[k]) for k in range(m_models)]
    g_consistent = [
        means[k] if (omegas[k] > 1e-12 and (root_n * means[k] / omegas[k]) >= c_thresh) else 0.0
        for k in range(m_models)
    ]
    g_upper = list(means)

    rng = random.Random(int(seed))
    cnt_l = 0
    cnt_c = 0
    cnt_u = 0

    for _ in range(n_boot):
        # Generate shared stationary block index path across all M models
        indices: list[int] = [0] * n
        idx = rng.randrange(n)
        indices[0] = idx
        for pos in range(1, n):
            if rng.random() < p_restart:
                idx = rng.randrange(n)
            else:
                idx += 1
                if idx >= n:
                    idx = 0
            indices[pos] = idx

        max_l = 0.0
        max_c = 0.0
        max_u = 0.0
        for k in range(m_models):
            om_k = omegas[k]
            if om_k <= 1e-12:
                continue
            dk = diff_matrix[k]
            b_mean = sum(dk[i] for i in indices) / float(n)
            zl = root_n * (b_mean - g_lower[k]) / om_k
            zc = root_n * (b_mean - g_consistent[k]) / om_k
            zu = root_n * (b_mean - g_upper[k]) / om_k
            if zl > max_l:
                max_l = zl
            if zc > max_c:
                max_c = zc
            if zu > max_u:
                max_u = zu

        if max_l >= t_spa - 1e-12:
            cnt_l += 1
        if max_c >= t_spa - 1e-12:
            cnt_c += 1
        if max_u >= t_spa - 1e-12:
            cnt_u += 1

    p_l = (cnt_l + 1.0) / float(n_boot + 1)
    p_c = (cnt_c + 1.0) / float(n_boot + 1)
    p_u = (cnt_u + 1.0) / float(n_boot + 1)
    # Enforce theoretical ordering p_l <= p_c <= p_u against finite-precision boundary ties
    p_c = max(p_l, min(p_u, p_c))

    return {
        "n_obs": n,
        "n_models": m_models,
        "n_boot": n_boot,
        "expected_block_len": round(b_len, 4),
        "auto_block_len": auto_selected,
        "t_spa": round(t_spa, 4),
        "best_model_index": best_idx,
        "best_model_name": model_names[best_idx],
        "best_model_mean_gain": round(means[best_idx], 6),
        "p_value": round(p_c, 6),
        "p_value_lower": round(p_l, 6),
        "p_value_consistent": round(p_c, 6),
        "p_value_upper": round(p_u, 6),
        "significant_at_05": bool(t_spa > 0.0 and p_c < 0.05),
        "significant_at_01": bool(t_spa > 0.0 and p_c < 0.01),
        "model_t_stats": {model_names[k]: round(t_stats[k], 4) for k in range(m_models)},
        "status": "ok",
    }

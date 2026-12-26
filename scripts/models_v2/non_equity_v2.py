"""Institutional Non-Equity Pricing v2 & 8 Personal Product Actuaries (pure Python stdlib)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import math
import statistics
from typing import Any, Mapping, Sequence

if __package__ and "." in __package__:
    from ..gir_core import tax_rules as _tax_rules
else:  # pragma: no cover
    from gir_core import tax_rules as _tax_rules

from .multifactor_ridge import cholesky_solve


def _round_half_up(val: float, digits: int) -> float:
    """Symmetric half-up decimal rounding (matches JS GIRCalculators.roundTo identically)."""
    if not math.isfinite(val):
        return val
    q = Decimal("1") if digits <= 0 else Decimal(f"1e-{digits}")
    cleaned = Decimal(f"{val:.15g}")
    out = float(cleaned.quantize(q, rounding=ROUND_HALF_UP))
    return 0.0 if out == 0.0 else out


# ---------------------------------------------------------------------------
# 1. Fritsch-Carlson Monotone PCHIP (Exact Pricing), Fixed-lambda=0.35 DNS
#    (Macro Factors Only), Carry+Roll & CIP Hedged Spread
# ---------------------------------------------------------------------------

_DNS_CURVATURE_PEAK_X: float = 1.7932821329  # argmax_x ((1 - e^-x)/x - e^-x)
DEFAULT_DNS_LAMBDA: float = 0.35  # peaks curvature near 5.12Y for 0.25Y-30Y CGB/US curves
SPARSE_DNS_ALPHA_CURV_FLOOR: float = 0.05  # prevents beta2 explosion on <=3-point curves


def _validate_curve_pairs(
    tenors_years: Sequence[float],
    yields_pct: Sequence[float],
    *,
    min_points: int,
) -> tuple[list[float], list[float]]:
    if len(tenors_years) < min_points or len(tenors_years) != len(yields_pct):
        raise ValueError(f"Need at least {min_points} matched tenor/yield pairs")
    pairs = sorted((float(t), float(y)) for t, y in zip(tenors_years, yields_pct))
    ts = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    if not all(math.isfinite(t) and t > 0.0 for t in ts):
        raise ValueError("All curve tenors must be finite and strictly positive (> 0)")
    if not all(math.isfinite(y) for y in ys):
        raise ValueError("All curve yields must be finite")
    for i in range(1, len(ts)):
        if ts[i] <= ts[i - 1]:
            raise ValueError("Curve tenors must be strictly distinct")
    return ts, ys


def _pchip_slopes(xs: Sequence[float], ys: Sequence[float]) -> list[float]:
    """Compute Fritsch-Carlson / Fritsch-Butland monotone cubic Hermite slopes (zero overshoot)."""
    n = len(xs)
    hs = [xs[i + 1] - xs[i] for i in range(n - 1)]
    ds = [(ys[i + 1] - ys[i]) / hs[i] for i in range(n - 1)]
    if n == 2:
        return [ds[0], ds[0]]

    slopes = [0.0] * n
    # Interior knots: Fritsch-Butland weighted harmonic mean (strictly monotone, zero overshoot)
    for k in range(1, n - 1):
        if ds[k - 1] * ds[k] > 0.0:
            w1 = 2.0 * hs[k] + hs[k - 1]
            w2 = hs[k] + 2.0 * hs[k - 1]
            slopes[k] = (w1 + w2) / (w1 / ds[k - 1] + w2 / ds[k])
        else:
            slopes[k] = 0.0

    # Left endpoint: Moler / SciPy shape-preserving non-centered 3-point slope
    d0 = ((2.0 * hs[0] + hs[1]) * ds[0] - hs[0] * ds[1]) / (hs[0] + hs[1])
    if ds[0] == 0.0 or d0 * ds[0] <= 0.0:
        d0 = 0.0
    elif abs(d0) > 3.0 * abs(ds[0]):
        d0 = 3.0 * ds[0]
    slopes[0] = d0

    # Right endpoint: symmetric shape-preserving non-centered 3-point slope
    dn = ((2.0 * hs[-1] + hs[-2]) * ds[-1] - hs[-1] * ds[-2]) / (hs[-1] + hs[-2])
    if ds[-1] == 0.0 or dn * ds[-1] <= 0.0:
        dn = 0.0
    elif abs(dn) > 3.0 * abs(ds[-1]):
        dn = 3.0 * ds[-1]
    slopes[-1] = dn
    return slopes


def _eval_pchip_raw(
    xs: Sequence[float],
    ys: Sequence[float],
    slopes: Sequence[float],
    tenor_y: float,
    *,
    extrapolate: str = "flat",
) -> float:
    x = float(tenor_y)
    if x <= xs[0]:
        if extrapolate == "linear":
            return ys[0] + slopes[0] * (x - xs[0])
        return ys[0]
    if x >= xs[-1]:
        if extrapolate == "linear":
            return ys[-1] + slopes[-1] * (x - xs[-1])
        return ys[-1]

    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if xs[mid] <= x:
            lo = mid
        else:
            hi = mid

    if x == xs[lo]:
        return ys[lo]
    if x == xs[lo + 1]:
        return ys[lo + 1]

    h = xs[lo + 1] - xs[lo]
    t = (x - xs[lo]) / h
    t2 = t * t
    t3 = t2 * t
    h00 = 2.0 * t3 - 3.0 * t2 + 1.0
    h10 = t3 - 2.0 * t2 + t
    h01 = -2.0 * t3 + 3.0 * t2
    h11 = t3 - t2
    return (
        h00 * ys[lo]
        + h10 * h * slopes[lo]
        + h01 * ys[lo + 1]
        + h11 * h * slopes[lo + 1]
    )


def pchip_yield_curve(
    tenors_years: Sequence[float],
    yields_pct: Sequence[float],
    *,
    query_tenors: Sequence[float] | None = None,
    extrapolate: str = "flat",
) -> dict[str, Any]:
    """Fit Fritsch-Carlson Monotone Cubic PCHIP yield curve for exact repricing & roll-down.

    Guarantees:
      - Exact knot reproduction (0.00bp RMSE at all observed tenors).
      - Strictly zero overshoot on normal, inverted, humped, or sparse yield curves.
      - Flat clamping outside observed maturity bounds by default (zero wild 50Y/100Y blowup).
    """
    if extrapolate not in ("flat", "linear"):
        raise ValueError(f"Unsupported extrapolate mode {extrapolate!r}; expected 'flat' or 'linear'")
    ts, ys = _validate_curve_pairs(tenors_years, yields_pct, min_points=2)
    slopes = _pchip_slopes(ts, ys)

    # Leave-one-out interior RMSE diagnostic (bp) when >=4 knots exist
    loo_rmse_bp: float | None = None
    if len(ts) >= 4:
        errs_bp: list[float] = []
        for idx in range(1, len(ts) - 1):
            sub_t = ts[:idx] + ts[idx + 1 :]
            sub_y = ys[:idx] + ys[idx + 1 :]
            sub_s = _pchip_slopes(sub_t, sub_y)
            pred = _eval_pchip_raw(sub_t, sub_y, sub_s, ts[idx], extrapolate=extrapolate)
            errs_bp.append((pred - ys[idx]) * 100.0)
        loo_rmse_bp = round(math.sqrt(sum(e * e for e in errs_bp) / len(errs_bp)), 3)

    fitted = [_eval_pchip_raw(ts, ys, slopes, t, extrapolate=extrapolate) for t in ts]
    rmse_bp = math.sqrt(sum(((f - y) * 100.0) ** 2 for f, y in zip(fitted, ys)) / len(ys))

    out: dict[str, Any] = {
        "model": "PCHIP",
        "role": "exact_repricing_and_rolldown",
        "extrapolation": extrapolate,
        "tenors_years": [round(t, 6) for t in ts],
        "yields_pct": [round(y, 6) for y in ys],
        "slopes": [round(s, 8) for s in slopes],
        "rmse_bp": round(rmse_bp, 6),
        "loo_interior_rmse_bp": loo_rmse_bp,
        "fitted_yields_pct": [round(v, 4) for v in fitted],
    }
    if query_tenors is not None:
        q_ts = [float(q) for q in query_tenors]
        out["query_tenors_years"] = q_ts
        out["interpolated_yields_pct"] = [
            round(_eval_pchip_raw(ts, ys, slopes, q, extrapolate=extrapolate), 6)
            for q in q_ts
        ]
    return out


def eval_pchip_yield(
    curve: dict[str, Any],
    tenor_y: float,
    *,
    extrapolate: str | None = None,
) -> float:
    """Evaluate a Fritsch-Carlson PCHIP curve dict at any target maturity `tenor_y`."""
    ts = [float(t) for t in curve["tenors_years"]]
    ys = [float(y) for y in curve["yields_pct"]]
    slopes = [float(s) for s in curve["slopes"]]
    mode = extrapolate if extrapolate is not None else str(curve.get("extrapolation") or "flat")
    return _eval_pchip_raw(ts, ys, slopes, tenor_y, extrapolate=mode)


def _dns_loadings(tenor_y: float, lam: float) -> tuple[float, float, float]:
    x = max(1e-6, lam * tenor_y)
    l2 = (1.0 - math.exp(-x)) / x
    l3 = l2 - math.exp(-x)
    return 1.0, l2, l3


def fit_dns_curve(
    tenors_years: Sequence[float],
    yields_pct: Sequence[float],
    *,
    lam: float = DEFAULT_DNS_LAMBDA,  # 0.35 peaks curvature near 5.1Y for 0.25Y-30Y curves
    alpha_curv: float | None = None,
) -> dict[str, Any]:
    """Fit fixed-lambda 3-factor Diebold-Li DNS curve as a MACRO Level/Slope/Curvature extractor ONLY.

    Use `pchip_yield_curve` / `eval_pchip_yield` for exact bond repricing & roll-down interpolation.
    Enforces curvature ridge floor (`alpha_curv >= 0.05`) on sparse `<=3`-point curves so `beta2`
    never explodes under collinearity.
    """
    if not math.isfinite(lam) or lam <= 0.0:
        raise ValueError(f"DNS lambda must be positive finite, got {lam!r}")
    if alpha_curv is not None and (not math.isfinite(float(alpha_curv)) or float(alpha_curv) < 0.0):
        raise ValueError(f"DNS alpha_curv must be non-negative finite, got {alpha_curv!r}")

    ts, ys = _validate_curve_pairs(tenors_years, yields_pct, min_points=3)

    is_sparse = len(ts) <= 3
    if alpha_curv is not None:
        eff_alpha_curv = max(SPARSE_DNS_ALPHA_CURV_FLOOR, float(alpha_curv)) if is_sparse else max(1e-8, float(alpha_curv))
    else:
        eff_alpha_curv = SPARSE_DNS_ALPHA_CURV_FLOOR if is_sparse else 1e-6

    X = [list(_dns_loadings(t, lam)) for t in ts]
    xtx = [[sum(r[a] * r[b] for r in X) for b in range(3)] for a in range(3)]
    xty = [sum(r[a] * y for r, y in zip(X, ys)) for a in range(3)]
    xtx[0][0] += 1e-8
    xtx[1][1] += 1e-8
    xtx[2][2] += eff_alpha_curv
    betas = cholesky_solve(xtx, xty)

    fitted = [sum(b * x for b, x in zip(betas, row)) for row in X]
    rmse_bp = math.sqrt(sum(((f - y) * 100.0) ** 2 for f, y in zip(fitted, ys)) / len(ys))
    return {
        "model": "DNS",
        "role": "macro_factor_extractor_only",
        "pricing_note": "Use pchip_yield_curve for exact bond repricing & roll-down interpolation",
        "lambda": lam,
        "curvature_peak_tenor_y": round(_DNS_CURVATURE_PEAK_X / lam, 2),
        "alpha_curv": round(eff_alpha_curv, 6),
        "sparse_curvature_regularized": is_sparse,
        "level_beta0": round(betas[0], 5),
        "slope_beta1": round(betas[1], 5),
        "curvature_beta2": round(betas[2], 5),
        "rmse_bp": round(rmse_bp, 3),
        "fitted_yields_pct": [round(v, 4) for v in fitted],
    }


def afns_convexity_adjustment(
    tenor_y: float,
    *,
    lam: float = DEFAULT_DNS_LAMBDA,
    sigma_level: float = 0.008,
    sigma_slope: float = 0.010,
    sigma_curvature: float = 0.015,
) -> dict[str, float]:
    """Analytic Christensen-Diebold-Rudebusch (2011) AFNS convexity yield adjustment `-C(tau)/tau`.

    Computes the exact arbitrage-free Jensen's-inequality yield adjustment for independent
    Level/Slope/Curvature factor volatilities `(sigma_level, sigma_slope, sigma_curvature)`
    in decimal annualized yield units (e.g. `0.008` = 80bp/yr):

        y_AFNS(tau) = y_DNS(tau) - C(tau) / tau

    Because `C(tau) / tau > 0` for all `tau > 0`, the yield adjustment `-C(tau) / tau` is
    strictly negative and grows in magnitude with maturity `tau` (larger convexity value on
    30Y vs 10Y vs 2Y sovereign bonds).
    """
    tau = float(tenor_y)
    lam_f = float(lam)
    s1, s2, s3 = float(sigma_level), float(sigma_slope), float(sigma_curvature)
    if not (math.isfinite(tau) and tau > 0.0):
        raise ValueError(f"tenor_y must be finite and strictly positive, got {tenor_y!r}")
    if not (math.isfinite(lam_f) and lam_f > 0.0):
        raise ValueError(f"lam must be finite and strictly positive, got {lam!r}")
    if not all(math.isfinite(s) and s >= 0.0 for s in (s1, s2, s3)):
        raise ValueError("AFNS factor volatilities must be finite and non-negative")

    x = lam_f * tau
    a1 = (tau * tau) / 6.0
    if x < 1e-3:
        # Exact Taylor limit avoiding catastrophic cancellation as lam * tau -> 0
        a2 = (tau * tau) / 6.0
        a3 = (lam_f * lam_f * (tau ** 4)) / 40.0
    else:
        e1 = math.exp(-x)
        e2 = e1 * e1
        lam2 = lam_f * lam_f
        lam3_tau = lam2 * x
        a2 = (
            1.0 / (2.0 * lam2)
            - (1.0 - e1) / lam3_tau
            + (1.0 - e2) / (4.0 * lam3_tau)
        )
        a3 = (
            1.0 / (2.0 * lam2)
            + e1 / lam2
            - (tau * e2) / (4.0 * lam_f)
            - (3.0 * e2) / (4.0 * lam2)
            - (2.0 * (1.0 - e1)) / lam3_tau
            + (5.0 * (1.0 - e2)) / (8.0 * lam3_tau)
        )
    a2 = max(0.0, a2)
    a3 = max(0.0, a3)

    c_level = (s1 * s1) * a1
    c_slope = (s2 * s2) * a2
    c_curv = (s3 * s3) * a3
    c_over_tau = c_level + c_slope + c_curv
    adj_decimal = -c_over_tau
    return {
        "tenor_y": round(tau, 6),
        "lambda": lam_f,
        "yield_adj_decimal": adj_decimal,
        "yield_adj_pct": round(adj_decimal * 100.0, 6),
        "yield_adj_bp": round(adj_decimal * 10000.0, 4),
        "level_component_bp": round(-c_level * 10000.0, 4),
        "slope_component_bp": round(-c_slope * 10000.0, 4),
        "curvature_component_bp": round(-c_curv * 10000.0, 4),
    }


def eval_dns_yield(
    dns: dict[str, Any],
    tenor_y: float,
    *,
    include_afns_convexity: bool = False,
    sigma_level: float = 0.008,
    sigma_slope: float = 0.010,
    sigma_curvature: float = 0.015,
) -> float:
    lam = float(dns["lambda"])
    l1, l2, l3 = _dns_loadings(tenor_y, lam)
    base = float(dns["level_beta0"]) * l1 + float(dns["slope_beta1"]) * l2 + float(dns["curvature_beta2"]) * l3
    if not include_afns_convexity:
        return base
    adj = afns_convexity_adjustment(
        tenor_y,
        lam=lam,
        sigma_level=sigma_level,
        sigma_slope=sigma_slope,
        sigma_curvature=sigma_curvature,
    )
    return base + adj["yield_adj_decimal"] * 100.0


def _solve_linear_3x3(mat: Sequence[Sequence[float]], rhs: Sequence[float]) -> list[float]:
    """Exact 3x3 Gaussian elimination with partial pivoting (pure stdlib)."""
    a = [[float(mat[r][c]) for c in range(3)] + [float(rhs[r])] for r in range(3)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-14:
            raise ValueError("Singular 3x3 system")
        if piv != col:
            a[col], a[piv] = a[piv], a[col]
        div = a[col][col]
        for j in range(col, 4):
            a[col][j] /= div
        for r in range(3):
            if r != col:
                fac = a[r][col]
                for j in range(col, 4):
                    a[r][j] -= fac * a[col][j]
    return [a[r][3] for r in range(3)]


def _mat3_mul(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> list[list[float]]:
    return [
        [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def _mat3_pow(mat: Sequence[Sequence[float]], n: int) -> list[list[float]]:
    res = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    base = [[float(mat[i][j]) for j in range(3)] for i in range(3)]
    k = max(0, int(n))
    while k > 0:
        if k & 1:
            res = _mat3_mul(res, base)
        base = _mat3_mul(base, base)
        k >>= 1
    return res


def _mat3_spectral_radius_bound(mat: Sequence[Sequence[float]]) -> float:
    """Compute exact 3x3 spectral radius max(|lambda_1|, |lambda_2|, |lambda_3|) via cubic eigenvalues.

    Solves the characteristic equation det(lambda*I - M) = lambda^3 - tr*lambda^2 + c1*lambda - det = 0
    using Cardano / trigonometric Viète formulas in pure stdlib, handling both 3 real roots and
    1 real + 2 complex conjugate roots without non-normal transient inflation.
    """
    raw = [[float(mat[i][j]) for j in range(3)] for i in range(3)]
    scale = max(abs(raw[i][j]) for i in range(3) for j in range(3))
    if scale == 0.0:
        return 0.0
    a = [[raw[i][j] / scale for j in range(3)] for i in range(3)]
    tr = a[0][0] + a[1][1] + a[2][2]
    c1 = (
        (a[0][0] * a[1][1] - a[0][1] * a[1][0])
        + (a[0][0] * a[2][2] - a[0][2] * a[2][0])
        + (a[1][1] * a[2][2] - a[1][2] * a[2][1])
    )
    det = (
        a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
        - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
        + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0])
    )
    shift = tr / 3.0
    p = c1 - (tr * tr) / 3.0
    q = (-2.0 * (tr ** 3)) / 27.0 + (tr * c1) / 3.0 - det
    disc = (0.5 * q) ** 2 + (p / 3.0) ** 3

    if disc > 0.0:
        s = math.sqrt(disc)
        u = math.cbrt(-0.5 * q + s)
        v = math.cbrt(-0.5 * q - s)
        real_root = u + v + shift
        c_real = -0.5 * (u + v) + shift
        c_imag = (math.sqrt(3.0) / 2.0) * (u - v)
        rho = max(abs(real_root), math.hypot(c_real, c_imag))
    elif p >= -1e-18:
        rho = abs(shift)
    else:
        r_mag = 2.0 * math.sqrt(-p / 3.0)
        denom = math.sqrt((-p / 3.0) ** 3)
        cos_arg = max(-1.0, min(1.0, (-0.5 * q) / denom)) if denom > 0.0 else 0.0
        theta = math.acos(cos_arg)
        roots = [shift + r_mag * math.cos((theta + 2.0 * math.pi * k) / 3.0) for k in range(3)]
        rho = max(abs(x) for x in roots)
    return rho * scale


def cn_3factor_acm_term_premium(
    yield_history_by_tenor: Mapping[float, Sequence[float]],
    *,
    short_rate_series: Sequence[float] | None = None,
    lam: float = DEFAULT_DNS_LAMBDA,
    steps_per_year: int = 252,
    ridge_alpha: float = 1e-4,
    max_var_persistence: float = 0.995,
) -> dict[str, Any]:
    """Pure-stdlib 3-factor China ACM-style affine term premium decomposition.

    Decomposes observed China Government Bond (CGB) yields into:
        y_t(tau) = E_t^P[average short rate over (t, t + tau)] + TP_t(tau)

    Steps (strictly zero external dependencies):
      1. Extract 3 fixed-lambda DNS pricing factors X_t = (Level, Slope, Curvature) at each date t.
      2. Fit stationary Ridge-stabilized physical VAR(1): X_{t+1} = mu + Phi * X_t + v_{t+1},
         contracting Phi gently only if spectral radius >= `max_var_persistence`.
      3. Fit short-rate equation r_t = delta_0 + delta_1^T X_t on `short_rate_series` (or shortest tenor).
      4. Compute exact closed-form multi-step physical expectation via matrix power:
             E_t[bar_r(tau)] = delta_0 + delta_1^T * (X_bar + (1/N) (I - Phi)^{-1} (I - Phi^N) (X_t - X_bar))
      5. Term premium TP_t(tau) = y_obs(tau) - E_t[bar_r(tau)], preserving exact additive identity.
    """
    if not (math.isfinite(max_var_persistence) and 0.0 < max_var_persistence < 1.0):
        raise ValueError(f"max_var_persistence must be finite and strictly in (0, 1), got {max_var_persistence!r}")
    if (
        isinstance(steps_per_year, bool)
        or not isinstance(steps_per_year, (int, float))
        or not math.isfinite(steps_per_year)
        or steps_per_year <= 0
    ):
        raise ValueError(f"steps_per_year must be strictly positive, got {steps_per_year!r}")
    if not yield_history_by_tenor or len(yield_history_by_tenor) < 3:
        raise ValueError("Need at least 3 distinct tenors for 3-factor ACM term premium decomposition")
    tenors = sorted(float(t) for t in yield_history_by_tenor)
    if any(not math.isfinite(t) or t <= 0.0 for t in tenors):
        raise ValueError("All tenors must be finite and strictly positive")
    series_map = {float(k): [float(v) for v in seq] for k, seq in yield_history_by_tenor.items()}
    n_obs = min(len(series_map[t]) for t in tenors)
    if n_obs < 25:
        raise ValueError("Need at least 25 time-series observations for 3-factor ACM decomposition")
    for t in tenors:
        series_map[t] = series_map[t][-n_obs:]
        if not all(math.isfinite(v) for v in series_map[t]):
            raise ValueError(f"Non-finite yield observation in tenor {t}")

    if short_rate_series is not None:
        r_short = [float(v) for v in short_rate_series[-n_obs:]]
        if len(r_short) != n_obs or not all(math.isfinite(v) for v in r_short):
            raise ValueError("short_rate_series must have at least n_obs finite observations")
    else:
        r_short = list(series_map[tenors[0]])

    # 1. Precompute fixed-lambda DNS projection matrix (X^T X + R)^-1 X^T once -> O(T) factor extraction
    L = [list(_dns_loadings(t, lam)) for t in tenors]
    ltl = [[sum(row[a] * row[b] for row in L) for b in range(3)] for a in range(3)]
    ltl[0][0] += 1e-8
    ltl[1][1] += 1e-8
    ltl[2][2] += SPARSE_DNS_ALPHA_CURV_FLOOR if len(tenors) <= 3 else 1e-6

    factors: list[list[float]] = []
    for idx in range(n_obs):
        y_row = [series_map[t][idx] for t in tenors]
        lty = [sum(L[m][a] * y_row[m] for m in range(len(tenors))) for a in range(3)]
        factors.append(cholesky_solve(ltl, lty))

    # 2. Fit physical VAR(1): X_{t+1} = mu + Phi * X_t + v_{t+1}
    n_pairs = n_obs - 1
    z_rows = [[1.0, factors[t][0], factors[t][1], factors[t][2]] for t in range(n_pairs)]
    ztz = [[sum(r[a] * r[b] for r in z_rows) for b in range(4)] for a in range(4)]
    for j in range(1, 4):
        ztz[j][j] += ridge_alpha
    ztz[0][0] += 1e-10

    mu = [0.0] * 3
    phi = [[0.0] * 3 for _ in range(3)]
    for k in range(3):
        zty = [sum(z_rows[t][a] * factors[t + 1][k] for t in range(n_pairs)) for a in range(4)]
        coeff = cholesky_solve(ztz, zty)
        mu[k] = coeff[0]
        phi[k] = [coeff[1], coeff[2], coeff[3]]

    # Enforce strict stationarity so multi-year expectations converge cleanly
    rho_raw = _mat3_spectral_radius_bound(phi)
    mean_x = [sum(f[k] for f in factors) / n_obs for k in range(3)]
    if rho_raw >= max_var_persistence and rho_raw > 1e-12:
        shrink = max_var_persistence / rho_raw
        phi = [[phi[i][j] * shrink for j in range(3)] for i in range(3)]
        # Re-anchor unconditional mean to sample factor mean
        mu = [mean_x[i] - sum(phi[i][j] * mean_x[j] for j in range(3)) for i in range(3)]
    rho_eff = _mat3_spectral_radius_bound(phi)

    i_minus_phi = [[(1.0 if i == j else 0.0) - phi[i][j] for j in range(3)] for i in range(3)]
    x_bar = _solve_linear_3x3(i_minus_phi, mu)

    # 3. Fit short-rate equation r_t = delta_0 + delta_1^T X_t
    rx_rows = [[1.0, f[0], f[1], f[2]] for f in factors]
    rtr = [[sum(r[a] * r[b] for r in rx_rows) for b in range(4)] for a in range(4)]
    for j in range(1, 4):
        rtr[j][j] += 1e-6
    rtr[0][0] += 1e-10
    rty = [sum(rx_rows[t][a] * r_short[t] for t in range(n_obs)) for a in range(4)]
    delta_vec = cholesky_solve(rtr, rty)
    delta0 = delta_vec[0]
    delta1 = delta_vec[1:]

    # 4. Compute latest-date expected average short rate & term premium for every tenor
    x_cur = factors[-1]
    dx = [x_cur[i] - x_bar[i] for i in range(3)]
    by_tenor: dict[str, dict[str, float]] = {}
    for tau in tenors:
        n_steps = max(1, int(round(tau * steps_per_year)))
        phi_n = _mat3_pow(phi, n_steps)
        diff_vec = [dx[i] - sum(phi_n[i][j] * dx[j] for j in range(3)) for i in range(3)]
        sum_dev = _solve_linear_3x3(i_minus_phi, diff_vec)
        avg_x = [x_bar[i] + sum_dev[i] / float(n_steps) for i in range(3)]
        exp_short = delta0 + sum(delta1[i] * avg_x[i] for i in range(3))
        obs_y = series_map[tau][-1]
        tp_y = obs_y - exp_short
        afns_adj = afns_convexity_adjustment(tau, lam=lam)
        key = f"{tau:g}Y"
        by_tenor[key] = {
            "tenor_years": tau,
            "observed_yield_pct": round(obs_y, 6),
            "expected_short_rate_pct": round(exp_short, 6),
            "term_premium_pct": round(tp_y, 6),
            "term_premium_bp": round(tp_y * 100.0, 2),
            "afns_convexity_bp": afns_adj["yield_adj_bp"],
        }

    # Resolve 10Y benchmark entry (exact 10Y if present, else closest tenor)
    ref_tau = min(tenors, key=lambda t: abs(t - 10.0))
    ref_entry = by_tenor[f"{ref_tau:g}Y"]
    return {
        "model": "CN_3FACTOR_ACM_VAR1",
        "lambda": lam,
        "n_obs": n_obs,
        "steps_per_year": steps_per_year,
        "reference_tenor_years": ref_tau,
        "observed_10y_pct": ref_entry["observed_yield_pct"],
        "expected_path_10y_pct": ref_entry["expected_short_rate_pct"],
        "term_premium_10y_pct": ref_entry["term_premium_pct"],
        "term_premium_10y_bp": ref_entry["term_premium_bp"],
        "var1_spectral_radius": round(rho_eff, 5),
        "latest_factors": {
            "level_beta0": round(x_cur[0], 5),
            "slope_beta1": round(x_cur[1], 5),
            "curvature_beta2": round(x_cur[2], 5),
        },
        "short_rate_delta0": round(delta0, 5),
        "short_rate_delta1": [round(v, 5) for v in delta1],
        "by_tenor": by_tenor,
    }


def cross_holder_after_tax_yield_table(
    cgb_yield_pct: float,
    credit_yield_pct: float | None = None,
    *,
    as_of_date: str | date | None = None,
    avg_maturity_years: float = 9.0,
    index_window_years: float = 3.0,
    rate_etf_fee_pct: float = 0.20,
    credit_etf_fee_pct: float = 0.20,
    credit_corp_iit_share: float = 0.55,
    bank_cit_rate: float = 0.25,
) -> dict[str, Any]:
    """Compare China cross-holder after-tax equivalent yields under 财政部 税务总局公告2025年第4号.

    Uses `gir_core.tax_rules` as canonical SSOT across holder classes:
      1. Individual direct CGB purchase (0% VAT + 0% IIT + 0% fee).
      2. Public Rate Bond ETF (`3/103` rolling post-2025-08-08 VAT + 0% IIT + ETF fee).
      3. Public Credit Bond ETF (100% `3/103` VAT + 20% issuer-withheld IIT on corporate slice + ETF fee).
      4. Bank proprietary desk (6% marginal VAT pricer on post-2025-08-08 issues; 0% CIT on CGB vs 25% CIT on credit).
    When `credit_yield_pct` is `None` (unobserved credit spread), omits credit rows cleanly rather
    than fabricating a placeholder spread.
    """
    cgb_y = float(cgb_yield_pct)
    if not math.isfinite(cgb_y):
        raise ValueError("cgb_yield_pct must be finite")
    crd_y: float | None = None
    if credit_yield_pct is not None:
        crd_y = float(credit_yield_pct)
        if not math.isfinite(crd_y):
            raise ValueError("credit_yield_pct must be finite when provided")

    am_vat = _tax_rules.AM_PRODUCT_SIMPLIFIED_VAT_RATE  # 3/103
    bank_vat_stat = _tax_rules.BANK_PROP_DESK_VAT_RATE  # 6% statutory general taxpayer VAT
    bank_vat_eff = bank_vat_stat / (1.0 + bank_vat_stat)  # 6/106 tax-inclusive VAT burden on coupon
    retail_cgb_vat = _tax_rules.RETAIL_DIRECT_CGB_VAT_RATE
    retail_cgb_iit = _tax_rules.RETAIL_DIRECT_CGB_IIT_RATE

    if as_of_date is not None:
        rolling_vat_share = _tax_rules.estimate_bond_etf_vat_share(
            as_of_date,
            avg_maturity_years,
            grandfathered_sovereign=True,
            index_window_years=index_window_years,
        )
    else:
        rolling_vat_share = 1.0  # Steady-state post-2025-08-08 newly issued bond basis

    # 1. Individual direct CGB
    ind_cgb_net = cgb_y * (1.0 - retail_cgb_vat) * (1.0 - retail_cgb_iit)

    # 2. Public Rate Bond ETF (rolling post-Aug-8 VAT share + fee; steady-state full-vintage also reported)
    rate_etf_vat_drag = am_vat * rolling_vat_share * cgb_y
    rate_etf_net = cgb_y - rate_etf_vat_drag - float(rate_etf_fee_pct)
    rate_etf_steady_net = cgb_y * (1.0 - am_vat) - float(rate_etf_fee_pct)

    # 4. Bank proprietary desk (6% marginal VAT pricer; 0% CIT on CGB, 25% CIT on credit)
    cit = max(0.0, min(0.50, float(bank_cit_rate)))
    bank_cgb_vat_drag = bank_vat_eff * cgb_y
    bank_cgb_net = cgb_y - bank_cgb_vat_drag
    bank_cgb_tax_equiv_credit_yield = bank_cgb_net / max(1e-9, (1.0 - bank_vat_eff) * (1.0 - cit))

    rows: list[dict[str, Any]] = [
        {
            "holder_id": "individual_direct_cgb",
            "holder_zh": "个人直接持有国债",
            "instrument": "CGB",
            "gross_yield_pct": round(cgb_y, 4),
            "effective_vat_rate": round(retail_cgb_vat, 6),
            "effective_income_tax_rate": round(retail_cgb_iit, 4),
            "fee_pct": 0.0,
            "tax_drag_bp": 0.0,
            "after_tax_yield_pct": round(ind_cgb_net, 4),
            "legal_basis": _tax_rules.CN_BOND_HOLDER_TAX_MATRIX["retail_direct_cgb"]["legal_basis"],
        },
        {
            "holder_id": "rate_bond_etf",
            "holder_zh": "公募利率债ETF（3/103滚存增值税）",
            "instrument": "CGB_ETF",
            "gross_yield_pct": round(cgb_y, 4),
            "effective_vat_rate": round(am_vat * rolling_vat_share, 6),
            "vat_taxable_vintage_share": rolling_vat_share,
            "effective_income_tax_rate": 0.0,
            "fee_pct": round(float(rate_etf_fee_pct), 4),
            "tax_drag_bp": round(rate_etf_vat_drag * 100.0, 2),
            "after_tax_yield_pct": round(rate_etf_net, 4),
            "steady_state_full_vat_after_tax_pct": round(rate_etf_steady_net, 4),
            "legal_basis": _tax_rules.CN_BOND_HOLDER_TAX_MATRIX["public_bond_fund_sovereign"]["legal_basis"],
        },
    ]

    credit_etf_net: float | None = None
    if crd_y is not None:
        ind_corp_net = crd_y * (1.0 - 0.20)
        corp_slice = max(0.0, min(1.0, float(credit_corp_iit_share)))
        credit_etf_vat_drag = am_vat * crd_y
        credit_etf_iit_drag = 0.20 * corp_slice * crd_y
        credit_etf_net = crd_y - credit_etf_vat_drag - credit_etf_iit_drag - float(credit_etf_fee_pct)
        bank_crd_after_vat = crd_y * (1.0 - bank_vat_eff)
        bank_crd_net = bank_crd_after_vat * (1.0 - cit)
        rows.extend(
            [
                {
                    "holder_id": "credit_bond_etf",
                    "holder_zh": "公募信用债ETF（3/103增值税+企业债代扣个税）",
                    "instrument": "CREDIT_ETF",
                    "gross_yield_pct": round(crd_y, 4),
                    "effective_vat_rate": round(am_vat, 6),
                    "effective_income_tax_rate": round(0.20 * corp_slice, 4),
                    "fee_pct": round(float(credit_etf_fee_pct), 4),
                    "tax_drag_bp": round((credit_etf_vat_drag + credit_etf_iit_drag) * 100.0, 2),
                    "after_tax_yield_pct": round(credit_etf_net, 4),
                    "legal_basis": _tax_rules.CN_BOND_HOLDER_TAX_MATRIX["public_bond_fund_credit"]["legal_basis"],
                },
                {
                    "holder_id": "individual_direct_corporate",
                    "holder_zh": "个人直接持有单只公司/企业债（20%个税）",
                    "instrument": "CORP_DIRECT",
                    "gross_yield_pct": round(crd_y, 4),
                    "effective_vat_rate": 0.0,
                    "effective_income_tax_rate": 0.20,
                    "fee_pct": 0.0,
                    "tax_drag_bp": round((crd_y - ind_corp_net) * 100.0, 2),
                    "after_tax_yield_pct": round(ind_corp_net, 4),
                    "legal_basis": _tax_rules.CN_BOND_HOLDER_TAX_MATRIX["retail_direct_corporate"]["legal_basis"],
                },
            ]
        )

    rows.append(
        {
            "holder_id": "bank_proprietary_cgb",
            "holder_zh": "商业银行自营国债（6%增值税边际定价者·免所得税）",
            "instrument": "CGB_BANK_PROP",
            "gross_yield_pct": round(cgb_y, 4),
            "statutory_vat_rate": bank_vat_stat,
            "effective_vat_rate": round(bank_vat_eff, 6),
            "effective_income_tax_rate": 0.0,
            "fee_pct": 0.0,
            "tax_drag_bp": round(bank_cgb_vat_drag * 100.0, 2),
            "after_tax_yield_pct": round(bank_cgb_net, 4),
            "legal_basis": _tax_rules.CN_BOND_HOLDER_TAX_MATRIX["bank_prop_desk_sovereign"]["legal_basis"],
        }
    )

    if crd_y is not None:
        rows.append(
            {
                "holder_id": "bank_proprietary_credit",
                "holder_zh": "商业银行自营信用债（6%增值税+25%企业所得税）",
                "instrument": "CREDIT_BANK_PROP",
                "gross_yield_pct": round(crd_y, 4),
                "statutory_vat_rate": bank_vat_stat,
                "effective_vat_rate": round(bank_vat_eff, 6),
                "effective_income_tax_rate": round(cit, 4),
                "fee_pct": 0.0,
                "tax_drag_bp": round((crd_y - bank_crd_net) * 100.0, 2),
                "after_tax_yield_pct": round(bank_crd_net, 4),
                "legal_basis": f"{_tax_rules.BOND_VAT_NOTICE}；企业所得税法25%",
            }
        )

    by_holder = {r["holder_id"]: r for r in rows}
    return {
        "notice": _tax_rules.BOND_VAT_NOTICE,
        "cgb_yield_pct": round(cgb_y, 4),
        "credit_yield_pct": round(crd_y, 4) if crd_y is not None else None,
        "gross_credit_spread_bp": round((crd_y - cgb_y) * 100.0, 2) if crd_y is not None else None,
        "rolling_sovereign_vat_share": rolling_vat_share,
        "rows": rows,
        "by_holder": by_holder,
        "direct_cgb_vs_rate_etf_edge_bp": round((ind_cgb_net - rate_etf_net) * 100.0, 2),
        "credit_etf_vs_rate_etf_after_tax_spread_bp": (
            round((credit_etf_net - rate_etf_net) * 100.0, 2) if credit_etf_net is not None else None
        ),
        "bank_prop_cgb_tax_equiv_credit_yield_pct": round(bank_cgb_tax_equiv_credit_yield, 4),
        "bank_prop_breakeven_credit_spread_bp": round((bank_cgb_tax_equiv_credit_yield - cgb_y) * 100.0, 2),
    }


def bond_full_repricing_metrics(
    *,
    coupon_rate_pct: float,
    ytm_pct: float,
    maturity_years: float,
    freq: int = 2,
    roll_ytm_1y_pct: float | None = None,
) -> dict[str, float]:
    """Exact semi-annual bond price, Modified Duration, Convexity, and 1Y Carry + Roll-Down."""
    n = max(1, int(round(maturity_years * freq)))
    c = (coupon_rate_pct / 100.0) * 100.0 / freq
    y = ytm_pct / 100.0

    def _price(rate: float, periods: int) -> float:
        r = rate / freq
        if periods <= 0:
            return 100.0
        pv = sum(c / ((1.0 + r) ** k) for k in range(1, periods + 1))
        pv += 100.0 / ((1.0 + r) ** periods)
        return pv

    p0 = _price(y, n)
    dy = 0.0001  # 1bp central difference
    p_up = _price(y + dy, n)
    p_dn = _price(max(-0.05, y - dy), n)
    mod_dur = (p_dn - p_up) / (2.0 * p0 * dy)
    convexity = (p_up + p_dn - 2.0 * p0) / (p0 * dy * dy)

    # 1Y Carry + Roll-down using exact full repricing at (maturity - 1Y)
    n_1y = max(0, n - freq)
    y_1y = (roll_ytm_1y_pct / 100.0) if roll_ytm_1y_pct is not None else y
    p_1y = _price(y_1y, n_1y)
    coupon_1y = coupon_rate_pct  # 1 year of coupons on par=100
    carry_roll_pct = ((p_1y + coupon_1y) / p0 - 1.0) * 100.0

    return {
        "dirty_price": round(p0, 4),
        "modified_duration": round(mod_dur, 4),
        "convexity": round(convexity, 2),
        "carry_plus_roll_1y_pct": round(carry_roll_pct, 3),
    }


def cip_hedged_spread(
    *,
    foreign_yield_pct: float,
    domestic_yield_pct: float,
    spot_fx: float,
    forward_1y_fx: float,
) -> dict[str, float]:
    """Compute exact 1Y Covered Interest Parity CNY-hedged yield & net spread vs domestic yield."""
    if spot_fx <= 0 or forward_1y_fx <= 0:
        raise ValueError("FX rates must be positive")
    hedge_carry_pct = ((forward_1y_fx / spot_fx) - 1.0) * 100.0
    hedged_foreign_pct = ((1.0 + foreign_yield_pct / 100.0) * (forward_1y_fx / spot_fx) - 1.0) * 100.0
    net_spread_bp = (hedged_foreign_pct - domestic_yield_pct) * 100.0
    return {
        "fx_hedge_carry_pct": round(hedge_carry_pct, 3),
        "hedged_foreign_yield_pct": round(hedged_foreign_pct, 3),
        "net_spread_vs_domestic_bp": round(net_spread_bp, 1),
    }


# ---------------------------------------------------------------------------
# 2. Commodity Carry + TSMOM + 5Y Seasonal Inventory + 156W COT Crowding
# ---------------------------------------------------------------------------

def score_commodity_factors(
    *,
    front_price: float,
    deferred_price: float,
    months_apart: float,
    price_series: Sequence[float],
    inventory_current: float | None = None,
    inventory_same_week_5y: Sequence[float] | None = None,
    cot_net_current: float | None = None,
    cot_156w_history: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Institutional commodity 4-factor scorecard replacing binary zero-variance rules."""
    if front_price <= 0 or deferred_price <= 0 or months_apart <= 0:
        raise ValueError("Futures prices and month spacing must be positive")
    # Annualized Roll Yield: positive in backwardation (tight spot), negative in contango
    roll_yield_ann_pct = ((front_price / deferred_price) ** (12.0 / months_apart) - 1.0) * 100.0

    # Vol-scaled Time-Series Momentum (TSMOM: 60d + 120d blend)
    tsmom_z = 0.0
    if len(price_series) >= 65:
        rets = [
            math.log(price_series[i] / price_series[i - 1])
            for i in range(1, len(price_series))
            if price_series[i] > 0 and price_series[i - 1] > 0
        ]
        if len(rets) >= 60:
            sd_ann = math.sqrt(sum(r * r for r in rets[-60:]) / 60.0) * math.sqrt(252.0)
            r60 = math.log(price_series[-1] / price_series[-61]) * (252.0 / 60.0)
            r120 = (
                math.log(price_series[-1] / price_series[-121]) * (252.0 / 120.0)
                if len(price_series) >= 121
                else r60
            )
            tsmom_z = max(-3.0, min(3.0, (0.5 * r60 + 0.5 * r120) / max(0.05, sd_ann)))

    # 5-Year Same-Week Deseasonalized Inventory Z-Score (negative Z = scarce = bullish)
    inv_z: float | None = None
    if inventory_current is not None and inventory_same_week_5y and len(inventory_same_week_5y) >= 3:
        mu = sum(inventory_same_week_5y) / len(inventory_same_week_5y)
        sd = math.sqrt(
            sum((x - mu) ** 2 for x in inventory_same_week_5y) / max(1, len(inventory_same_week_5y) - 1)
        )
        inv_z = round((inventory_current - mu) / sd, 3) if sd > 1e-9 else 0.0

    # 156-Week COT Managed-Money Crowding Percentile
    cot_pctile: float | None = None
    if cot_net_current is not None and cot_156w_history:
        below = sum(1 for x in cot_156w_history if x <= cot_net_current)
        cot_pctile = round(100.0 * below / len(cot_156w_history), 2)

    roll_score = max(-2.0, min(2.0, roll_yield_ann_pct / 8.0))
    inv_score = max(-2.0, min(2.0, -inv_z)) if inv_z is not None else 0.0
    crowd_penalty = -0.8 if (cot_pctile is not None and cot_pctile >= 90.0) else (
        0.5 if (cot_pctile is not None and cot_pctile <= 10.0) else 0.0
    )
    composite = 0.40 * roll_score + 0.35 * tsmom_z + 0.25 * inv_score + crowd_penalty

    return {
        "roll_yield_ann_pct": round(roll_yield_ann_pct, 3),
        "curve_structure": "backwardation" if roll_yield_ann_pct > 0 else "contango",
        "tsmom_vol_scaled": round(tsmom_z, 3),
        "seasonal_inventory_z": inv_z,
        "cot_156w_pctile": cot_pctile,
        "composite_score": round(composite, 3),
    }


# ---------------------------------------------------------------------------
# 3. Kendall-Corrected Break-Gated Dual-Regime Credit OU Model
# ---------------------------------------------------------------------------

CREDIT_SPREAD_TICK_FLOOR_BP: float = 0.25


def _robust_60d_diff_sigma(spreads_bp: Sequence[float]) -> float:
    """Compute robust pre-break daily-change volatility (bp) with a 0.25bp minimum tick floor.

    Uses strictly pre-break lagged diffs (`diffs[-60:-20]` when `len(diffs) >= 35`) so a
    1d–20d crisis jump can never inflate its own denominator and mask `z_20`. When
    `MAD <= 1e-6` (sticky/stale spreads where >=50% of daily diffs are 0bp), drops the top
    10% (at least 1) largest `|d - median|` outliers instead of falling back to unclipped
    sample std, and applies a 0.25bp minimum tick floor.
    """
    diffs = [float(spreads_bp[i]) - float(spreads_bp[i - 1]) for i in range(1, len(spreads_bp))]
    base = diffs[-60:-20] if len(diffs) >= 35 else diffs[-60:]
    if len(base) < 2:
        return CREDIT_SPREAD_TICK_FLOOR_BP
    med = float(statistics.median(base))
    abs_dev = [abs(d - med) for d in base]
    mad = float(statistics.median(abs_dev)) * 1.4826
    if mad > 1e-6:
        cap = 4.0 * mad
        d_clean = [max(med - cap, min(med + cap, d)) for d in base]
    else:
        k_drop = max(1, int(math.ceil(0.10 * len(base))))
        order = sorted(range(len(base)), key=lambda idx: abs_dev[idx])
        keep_n = max(2, len(base) - k_drop)
        d_clean = [base[idx] for idx in order[:keep_n]]
    mu_c = sum(d_clean) / len(d_clean)
    sd_c = math.sqrt(sum((d - mu_c) ** 2 for d in d_clean) / max(1, len(d_clean) - 1))
    return max(CREDIT_SPREAD_TICK_FLOOR_BP, sd_c)


def fit_ou_credit_spread(spreads_bp: Sequence[float], *, horizon_days: int = 20) -> dict[str, Any]:
    """Fit Kendall-corrected, break-gated dual-regime AR(1)/OU model for credit spreads.

    Upgrades (W3-04):
      1. Kendall / Marriott-Pope finite-sample bias correction:
             phi_corr = min(0.995, (N * phi_ols + 1) / (N - 3))
      2. Near-unit-root regime clamp: whenever `phi_ols >= 0.975` (or `phi_corr >= 0.99`),
         anchor equilibrium `theta` to the rolling 120d median spread (preventing
         781.5bp / 10,264bp equilibrium explosions).
      3. Smooth structural-break gate:
             z_{20,t} = (s_t - s_{t-20}) / (sigma_{ds,60} * sqrt(20))
             g_t = exp(-max(0, |z_{20,t}| - 1.5)^2)
         During crisis widening (|z_20| >> 1.5), g_t -> 0 and expected spread change
         reverts cleanly to Random Walk (0bp).
      4. Tags `evidence_label = "exploratory_reference"` whenever effective sample size
         `N_eff = N_obs * (1 - phi_corr) / (1 + phi_corr) < 20`.
    """
    if len(spreads_bp) < 20:
        raise ValueError("Need at least 20 daily credit spread observations")
    vals = [float(v) for v in spreads_bp]
    if not all(math.isfinite(v) for v in vals):
        raise ValueError("All credit spread observations must be finite")
    n_obs = len(vals)
    n_pairs = n_obs - 1
    x = vals[:-1]
    y = vals[1:]
    mx = sum(x) / n_pairs
    my = sum(y) / n_pairs
    sxx = sum((v - mx) ** 2 for v in x)
    sxy = sum((u - mx) * (v - my) for u, v in zip(x, y))
    phi_ols = max(0.01, min(0.999, sxy / sxx)) if sxx > 1e-12 else 0.95

    # 1. Kendall / Marriott-Pope finite-sample bias correction
    phi_corr = max(0.01, min(0.995, (n_pairs * phi_ols + 1.0) / max(1.0, float(n_pairs - 3))))

    # 2. Near-unit-root regime clamp to rolling 120d median spread
    median_120 = float(statistics.median(vals[-120:]))
    unit_root_clamped = bool(phi_ols >= 0.975 or phi_corr >= 0.99)
    if unit_root_clamped:
        theta = median_120
        a_eff = theta * (1.0 - phi_corr)
    else:
        a_eff = my - phi_corr * mx
        theta = a_eff / (1.0 - phi_corr)

    kappa = -math.log(phi_corr)
    half_life = math.log(2.0) / kappa if kappa > 1e-9 else 9999.0

    residuals = [v - (a_eff + phi_corr * u) for u, v in zip(x, y)]
    eps_sd = math.sqrt(sum(r * r for r in residuals) / max(1, len(residuals) - 2))
    eq_sd = eps_sd / math.sqrt(max(1e-9, 1.0 - phi_corr * phi_corr))

    # 3. Smooth structural-break gate g_t = exp(-max(0, |z_20| - 1.5)^2)
    cur = vals[-1]
    win20 = min(20, n_obs - 1)
    sd_d60 = _robust_60d_diff_sigma(vals)
    z_20 = (cur - vals[-1 - win20]) / (sd_d60 * math.sqrt(float(win20))) if sd_d60 > 1e-9 else 0.0
    g_t = math.exp(-(max(0.0, abs(z_20) - 1.5) ** 2))

    raw_delta = (theta - cur) * (1.0 - (phi_corr ** horizon_days))
    gated_delta = g_t * raw_delta
    expected_h = cur + gated_delta
    z_vs_eq = (cur - theta) / eq_sd if eq_sd > 1e-9 else 0.0

    # 4. Effective sample size (Bartlett AR(1)) & evidence disclosure tag
    n_eff = n_obs * (1.0 - phi_corr) / (1.0 + phi_corr)
    evidence_label = "exploratory_reference" if n_eff < 20.0 else "calibrated_ou"
    if g_t < 0.25:
        regime = "structural_break_rw"
    elif unit_root_clamped:
        regime = "near_unit_root_median_anchor"
    else:
        regime = "stationary_ou"

    return {
        "current_bp": round(cur, 2),
        "equilibrium_theta_bp": round(theta, 2),
        "rolling_120d_median_bp": round(median_120, 2),
        "ar1_phi": round(phi_corr, 5),
        "ar1_phi_ols": round(phi_ols, 5),
        "ar1_phi_kendall": round(phi_corr, 5),
        "unit_root_clamped": unit_root_clamped,
        "half_life_days": round(half_life, 1),
        "z_vs_equilibrium": round(z_vs_eq, 3),
        "break_z_20d": round(z_20, 3),
        "break_gate_g": round(g_t, 4),
        "regime": regime,
        "ungated_ou_change_bp": round(raw_delta, 2),
        "expected_spread_after_h_bp": round(expected_h, 2),
        "expected_change_bp": round(gated_delta, 2),
        "n_obs": n_obs,
        "n_eff": round(n_eff, 2),
        "evidence_label": evidence_label,
    }


def credit_spread_dts_log_ou(
    spread_bps: float,
    duration_years: float,
    spread_history_bps: Sequence[float] | None = None,
    *,
    horizon_days: int = 20,
) -> dict[str, Any]:
    """Compute Duration-Times-Spread (`DTS = D * s`) and positive right-skewed Log-OU metrics.

    Log-OU fits Kendall-corrected AR(1) in log-spread space `x_t = ln(s_t)`, guaranteeing:
      - Strictly positive forecast spreads (`exp(x) > 0`), eliminating negative-spread artifacts
        of linear Gaussian OU near tight IG spreads.
      - Exact positive right-skewed log-normal conditional moments:
            median_h = exp(mu_h),  mean_h = exp(mu_h + 0.5 * var_h) > median_h
            skewness = (exp(var_h) + 2) * sqrt(exp(var_h) - 1) > 0.
    """
    s_cur = float(spread_bps)
    dur = float(duration_years)
    if not (math.isfinite(s_cur) and s_cur > 0.0):
        raise ValueError(f"spread_bps must be finite and strictly positive, got {spread_bps!r}")
    if not (math.isfinite(dur) and dur >= 0.0):
        raise ValueError(f"duration_years must be finite and non-negative, got {duration_years!r}")
    h = max(1, int(horizon_days))

    dts = dur * s_cur
    # Approximate price impact (%) for a +10% proportional spread widening: -DTS * 0.10 / 100
    price_impact_10pct_rel_widening_pct = -(dts * 0.10) / 100.0

    out: dict[str, Any] = {
        "spread_bps": round(s_cur, 3),
        "duration_years": round(dur, 4),
        "dts": round(dts, 3),
        "dts_pct_per_10pct_rel_widening": round(price_impact_10pct_rel_widening_pct, 4),
        "horizon_days": h,
        "log_ou_status": "dts_only_insufficient_history",
        "log_ar1_phi": None,
        "log_half_life_days": None,
        "equilibrium_median_bp": None,
        "expected_spread_median_bp": None,
        "expected_spread_mean_bp": None,
        "conditional_skewness": None,
        "forecast_p10_bp": None,
        "forecast_p90_bp": None,
        "log_z_vs_equilibrium": None,
    }
    if spread_history_bps is None:
        return out
    hist = [float(v) for v in spread_history_bps]
    if len(hist) < 20:
        return out
    if any(not math.isfinite(v) or v <= 0.0 for v in hist):
        raise ValueError("All spread_history_bps observations must be finite and strictly positive")

    logs = [math.log(v) for v in hist]
    n_obs = len(logs)
    n_pairs = n_obs - 1
    xs, ys = logs[:-1], logs[1:]
    mx = sum(xs) / n_pairs
    my = sum(ys) / n_pairs
    sxx = sum((u - mx) ** 2 for u in xs)
    sxy = sum((u - mx) * (v - my) for u, v in zip(xs, ys))
    phi_ols = max(0.01, min(0.999, sxy / sxx)) if sxx > 1e-12 else 0.95
    phi_corr = max(0.01, min(0.995, (n_pairs * phi_ols + 1.0) / max(1.0, float(n_pairs - 3))))

    unit_root_clamped = bool(phi_ols >= 0.975 or phi_corr >= 0.99)
    if unit_root_clamped:
        theta_log = float(statistics.median(logs[-120:]))
        a_eff = theta_log * (1.0 - phi_corr)
    else:
        a_eff = my - phi_corr * mx
        theta_log = a_eff / (1.0 - phi_corr)

    kappa = -math.log(phi_corr)
    half_life = math.log(2.0) / kappa if kappa > 1e-9 else 9999.0
    residuals = [v - (a_eff + phi_corr * u) for u, v in zip(xs, ys)]
    eps_var = max(1e-10, sum(r * r for r in residuals) / max(1, len(residuals) - 2))
    eq_sd = math.sqrt(eps_var / max(1e-9, 1.0 - phi_corr * phi_corr))

    x_cur = math.log(s_cur)
    phi_h = phi_corr ** h
    mu_h = theta_log + phi_h * (x_cur - theta_log)
    var_h = eps_var * (1.0 - phi_h * phi_h) / max(1e-9, 1.0 - phi_corr * phi_corr)
    sd_h = math.sqrt(max(1e-12, var_h))

    med_h = math.exp(mu_h)
    mean_h = math.exp(mu_h + 0.5 * var_h)
    ev = math.exp(var_h)
    skew_h = (ev + 2.0) * math.sqrt(max(0.0, ev - 1.0))
    z_10 = 1.2815515655446004
    p10_h = math.exp(mu_h - z_10 * sd_h)
    p90_h = math.exp(mu_h + z_10 * sd_h)
    log_z = (x_cur - theta_log) / eq_sd if eq_sd > 1e-9 else 0.0

    out.update({
        "log_ou_status": "ok",
        "log_ar1_phi": round(phi_corr, 5),
        "log_ar1_phi_ols": round(phi_ols, 5),
        "unit_root_clamped": unit_root_clamped,
        "log_half_life_days": round(half_life, 1),
        "equilibrium_median_bp": round(math.exp(theta_log), 3),
        "expected_spread_median_bp": round(med_h, 3),
        "expected_spread_mean_bp": round(mean_h, 3),
        "conditional_log_sd": round(sd_h, 5),
        "conditional_skewness": round(skew_h, 4),
        "forecast_p10_bp": round(p10_h, 3),
        "forecast_p90_bp": round(p90_h, 3),
        "log_z_vs_equilibrium": round(log_z, 3),
        "n_obs": n_obs,
    })
    return out


# ---------------------------------------------------------------------------
# 4. Personal Product Actuaries (Exact TF/AFV CB Tree, REITs IRR, Insurance IRR, Pension EET, A/C, Mortgage)
# ---------------------------------------------------------------------------

AFV_CREDIT_SPREAD_THRESHOLD: float = 0.04  # switch TF -> AFV hazard jump-to-default above 400bp
DEFAULT_CB_RECOVERY_RATE: float = 0.40
BGK_BARRIER_BETA: float = 0.5825971579390107  # -zeta(1/2) / sqrt(2*pi), Broadie-Glasserman-Kou (1997)


def _bgk_parisian_call_multiplier(
    stock_vol_decimal: float,
    *,
    bgk_soft_call_shift: bool,
    soft_call_window_days: int = 30,
    soft_call_trigger_days: int = 15,
) -> float:
    """Compute Broadie-Glasserman-Kou (1997) discrete-monitoring + Parisian m/w soft-call shift.

    Shifts the continuous-time call trigger H upward to H_eff = H * mult (> H) so discrete
    daily monitoring and China's 15-of-30 trading-day Parisian soft-call requirement delay
    forced redemption accurately.
    """
    if not bgk_soft_call_shift:
        return 1.0
    sigma = max(0.0, float(stock_vol_decimal))
    m = max(0, int(soft_call_trigger_days))
    w = max(max(1, m), int(soft_call_window_days))
    dt_daily = 1.0 / 252.0
    bgk_discrete = BGK_BARRIER_BETA * sigma * math.sqrt(dt_daily)
    # Parisian excursion buffer: requires m qualifying sessions inside w trading days
    parisian_extra = (
        0.25 * sigma * math.sqrt(float(m) / 252.0) * (float(m) / float(w))
        if m > 1
        else 0.0
    )
    return math.exp(bgk_discrete + parisian_extra)


def _cb_anchored_lattice_solve(
    *,
    stock_price: float,
    conv_price: float,
    years_to_maturity: float,
    coupon_rate_pct: float,
    redemption_par: float,
    rf_rate_pct: float,
    credit_spread_pct: float,
    stock_vol_pct: float,
    call_trigger_ratio: float,
    call_price: float,
    put_trigger_ratio: float,
    put_price: float,
    reset_trigger_ratio: float,
    reset_prob: float,
    bvps: float | None,
    is_soe: bool,
    no_call_until_years: float,
    enable_call: bool,
    recovery_rate: float,
    steps: int,
    coupon_cashflows: Sequence[tuple[float, float]] | None,
    hazard_alpha: float = 0.0,
    hazard_ref_price: float | None = None,
    bgk_soft_call_shift: bool = False,
    soft_call_window_days: int = 30,
    soft_call_trigger_days: int = 15,
) -> tuple[float, float, str, int]:
    """Exact Call-Barrier-Anchored TF / AFV / Das-Sundaram Convertible Bond Lattice Solver.

    - Exact Tsiveriotis-Fernandes (TF) when `credit_spread <= 0.04` and `hazard_alpha == 0`:
        separates equity component `U` (discounted at `rf`) and cash-only component `B`
        (discounted at `rf + s`) with exact continuous compounding matched to `pure_bond_floor`.
    - Exact Ayache-Forsyth-Vetzal (AFV) when `credit_spread > 0.04` and `hazard_alpha == 0`:
        hazard rate `h = s / (1 - R)`, survival stock drift `rf + h`, total equity wipeout
        on default (`S -> 0`) with bond-floor recovery `R * B_floor(t)`.
    - Das-Sundaram stock-dependent default hazard when `hazard_alpha > 0` (and `credit_spread > 0`):
        node-level hazard `h(S_ij) = h_0 * (S_0 / S_ij)^alpha` capturing simultaneous stock + credit
        drawdowns on the jump-to-default lattice.
    - Optional Broadie-Glasserman-Kou (BGK) discrete-monitoring Parisian 15/30 soft-call barrier shift.
    - Anchors the fixed log-price grid at `call_lvl` (`m = 0`) so discrete barrier
      Boyle-Lau sawtooth vanishes and valuation is strictly monotone increasing in `stock_price`.
    - Per-node smooth BVPS-floored martingale downward reset (`s_ij > bvps` at EVERY node,
      never gated at `t = 0`), eliminating the 2-cent BVPS cliff completely.
    """
    if not all(
        math.isfinite(float(v))
        for v in (stock_price, conv_price, years_to_maturity, coupon_rate_pct, redemption_par,
                  rf_rate_pct, credit_spread_pct, stock_vol_pct, recovery_rate, hazard_alpha)
    ):
        raise ValueError("CB lattice inputs must be finite")
    rec_raw = float(recovery_rate)
    if rec_raw < 0.0 or rec_raw > 1.0:
        raise ValueError(f"recovery_rate must be in [0.0, 1.0], got {recovery_rate!r}")
    if credit_spread_pct > 0.0 and rec_raw >= 1.0:
        raise ValueError("recovery_rate must be strictly < 1.0 when credit_spread_pct > 0")
    h_alpha = float(hazard_alpha)
    if h_alpha < 0.0:
        raise ValueError(f"hazard_alpha must be non-negative, got {hazard_alpha!r}")

    rf = rf_rate_pct / 100.0
    cs = max(0.0, credit_spread_pct / 100.0)
    kd = rf + cs
    sigma = max(0.05, stock_vol_pct / 100.0)
    use_das_sundaram = (h_alpha > 0.0) and (cs > 0.0)
    use_afv = (cs > AFV_CREDIT_SPREAD_THRESHOLD) or use_das_sundaram
    if use_das_sundaram:
        engine_name = "Das_Sundaram_stock_hazard"
    elif use_afv:
        engine_name = "AFV_hazard_jump_to_default"
    else:
        engine_name = "TF_two_component"
    rec = rec_raw
    h0 = min(50.0, cs / max(1e-6, 1.0 - rec)) if use_afv else 0.0
    s_ref = float(hazard_ref_price) if (hazard_ref_price is not None and hazard_ref_price > 0.0) else float(stock_price)
    drift_rate = (rf + h0) if use_afv else rf

    n_steps = min(1200, max(100, int(steps)))
    dt = years_to_maturity / n_steps
    # Drift-centered Jarrow-Rudd log-space step when drift dominates sigma*sqrt(dt):
    # keeps risk-neutral p strictly inside (0.05, 0.95) in fast O(100^2) without n_steps DoS.
    if abs(drift_rate) * math.sqrt(dt) > 0.85 * sigma:
        ln_u = max(
            math.sqrt(sigma * sigma * dt + (drift_rate * dt) ** 2),
            abs(drift_rate * dt) / 0.80,
        )
    else:
        ln_u = sigma * math.sqrt(dt)
    u = math.exp(ln_u)
    d = 1.0 / u
    p = max(1e-6, min(1.0 - 1e-6, (math.exp(drift_rate * dt) - d) / (u - d)))

    disc_rf = math.exp(-rf * dt)
    disc_kd = math.exp(-kd * dt)
    surv_prob = math.exp(-h0 * dt) if use_afv else 1.0
    def_prob = 1.0 - surv_prob

    bgk_mult = _bgk_parisian_call_multiplier(
        sigma,
        bgk_soft_call_shift=bgk_soft_call_shift,
        soft_call_window_days=soft_call_window_days,
        soft_call_trigger_days=soft_call_trigger_days,
    )
    conv_ratio = 100.0 / conv_price
    call_lvl = conv_price * call_trigger_ratio * bgk_mult
    put_lvl = conv_price * put_trigger_ratio
    reset_lvl = conv_price * reset_trigger_ratio

    # Scheduled coupons & exact matched continuous pure bond floor
    coupon_at: dict[int, float] = {}
    if coupon_cashflows is not None:
        pure_bond_floor = redemption_par * math.exp(-kd * years_to_maturity)
        for due_in, amount in coupon_cashflows:
            due = float(due_in)
            amt = float(amount)
            if 0.0 < due <= years_to_maturity + 1e-9:
                step = min(n_steps, max(1, int(round(due / dt))))
                coupon_at[step] = coupon_at.get(step, 0.0) + amt
                pure_bond_floor += amt * math.exp(-kd * due)
    else:
        c_step = coupon_rate_pct * dt
        pure_bond_floor = redemption_par * math.exp(-kd * years_to_maturity)
        for step in range(1, n_steps + 1):
            coupon_at[step] = c_step
            pure_bond_floor += c_step * math.exp(-kd * step * dt)

    bf_path = [0.0] * (n_steps + 1)
    bf_path[n_steps] = redemption_par
    for i in range(n_steps - 1, -1, -1):
        bf_path[i] = (bf_path[i + 1] + coupon_at.get(i + 1, 0.0)) * disc_kd

    # Fixed log-price grid anchored at call_lvl (m = 0 => S = call_lvl exactly)
    m_real = math.log(stock_price / call_lvl) / ln_u
    m0 = int(math.floor(m_real))
    s_lo = call_lvl * math.exp(m0 * ln_u)
    s_hi = call_lvl * math.exp((m0 + 1) * ln_u)
    w_interp = (stock_price - s_lo) / max(1e-12, s_hi - s_lo)

    eff_reset_p = (0.12 if is_soe else max(0.0, min(0.95, float(reset_prob)))) if reset_prob > 0.0 else 0.0
    if use_afv and eff_reset_p > 0.0:
        if bvps is None and cs > 0.10:
            eff_reset_p = 0.0
        else:
            eff_reset_p *= math.exp(-max(0.0, cs - AFV_CREDIT_SPREAD_THRESHOLD) * 20.0)
    eff_bvps = float(bvps) if (bvps is not None and bvps > 0.0) else 0.0
    reset_lambda = -math.log(max(1e-6, 1.0 - eff_reset_p)) if eff_reset_p > 0.0 else 0.0
    q_reset_step = (1.0 - math.exp(-reset_lambda * dt)) if reset_lambda > 0.0 else 0.0

    def _run_grid(
        root_m0: int,
        root_w: float,
        *,
        record_root_path: bool = False,
        atm_u_path: list[float] | None = None,
        atm_b_path: list[float] | None = None,
    ) -> tuple[float, list[float] | None, list[float] | None]:
        m_min_t = root_m0 - n_steps
        size_t = 2 + 2 * n_steps
        path_u = [0.0] * (n_steps + 1) if record_root_path else None
        path_b = [0.0] * (n_steps + 1) if record_root_path else None

        if not use_afv:
            U = [0.0] * size_t
            B = [0.0] * size_t
            for idx in range(size_t):
                m = m_min_t + idx
                s_t = call_lvl * math.exp(m * ln_u)
                cv = s_t * conv_ratio
                if cv >= redemption_par:
                    U[idx], B[idx] = cv, 0.0
                else:
                    U[idx], B[idx] = 0.0, redemption_par
            if path_u is not None and path_b is not None:
                i_r = n_steps
                path_u[n_steps] = (1.0 - root_w) * U[i_r] + root_w * U[i_r + 1]
                path_b[n_steps] = (1.0 - root_w) * B[i_r] + root_w * B[i_r + 1]

            for i in range(n_steps - 1, -1, -1):
                elapsed_y = i * dt
                remaining_y = (n_steps - i) * dt
                c_next = coupon_at.get(i + 1, 0.0)
                m_min_i = root_m0 - i
                size_i = 2 + 2 * i
                nU = [0.0] * size_i
                nB = [0.0] * size_i
                call_live = enable_call and elapsed_y >= no_call_until_years
                reset_live = atm_u_path is not None and atm_b_path is not None and remaining_y > 0.5
                put_time_ok = remaining_y <= 2.0
                for idx in range(size_i):
                    m = m_min_i + idx
                    s_ij = call_lvl * math.exp(m * ln_u)
                    cv = s_ij * conv_ratio
                    u_h = (p * U[idx + 2] + (1.0 - p) * U[idx]) * disc_rf
                    b_h = (p * B[idx + 2] + (1.0 - p) * B[idx] + c_next) * disc_kd
                    v_h = u_h + b_h

                    # Per-node smooth BVPS floor check & exact scale-invariant ATM martingale reset
                    if reset_live and s_ij < reset_lvl and s_ij > eff_bvps:
                        w_bvps = (
                            min(1.0, (s_ij - eff_bvps) / max(0.05 * eff_bvps, 1e-6))
                            if eff_bvps > 0.0
                            else 1.0
                        )
                        w_trig = min(1.0, (reset_lvl - s_ij) / max(0.10 * reset_lvl, 1e-6))
                        v_atm = atm_u_path[i] + atm_b_path[i]
                        if v_atm > v_h:
                            q_eff = q_reset_step * w_bvps * w_trig
                            u_h = (1.0 - q_eff) * u_h + q_eff * atm_u_path[i]
                            b_h = (1.0 - q_eff) * b_h + q_eff * atm_b_path[i]
                            v_h = u_h + b_h

                    if call_live and m >= 0:
                        cap = max(cv, call_price)
                        if v_h > cap:
                            u_h, b_h = (cv, 0.0) if cv >= call_price else (0.0, call_price)
                            v_h = cap

                    put_act = put_time_ok and s_ij <= put_lvl
                    if cv >= v_h and (not put_act or cv >= put_price):
                        nU[idx], nB[idx] = cv, 0.0
                    elif put_act and put_price > v_h:
                        nU[idx], nB[idx] = 0.0, put_price
                    else:
                        nU[idx], nB[idx] = u_h, b_h
                U, B = nU, nB
                if path_u is not None and path_b is not None:
                    path_u[i] = (1.0 - root_w) * U[i] + root_w * U[i + 1]
                    path_b[i] = (1.0 - root_w) * B[i] + root_w * B[i + 1]
            v0 = (1.0 - root_w) * (U[0] + B[0]) + root_w * (U[1] + B[1])
            return v0, path_u, path_b

        # AFV hazard-rate jump-to-default tree (credit_spread > 0.04)
        V = [
            max(redemption_par, call_lvl * math.exp((m_min_t + idx) * ln_u) * conv_ratio)
            for idx in range(size_t)
        ]
        if path_u is not None:
            path_u[n_steps] = (1.0 - root_w) * V[n_steps] + root_w * V[n_steps + 1]

        for i in range(n_steps - 1, -1, -1):
            elapsed_y = i * dt
            remaining_y = (n_steps - i) * dt
            c_next = coupon_at.get(i + 1, 0.0)
            rec_val = rec * (bf_path[i + 1] + c_next)
            m_min_i = root_m0 - i
            size_i = 2 + 2 * i
            nV = [0.0] * size_i
            call_live = enable_call and elapsed_y >= no_call_until_years
            reset_live = atm_u_path is not None and remaining_y > 0.5
            put_time_ok = remaining_y <= 2.0
            for idx in range(size_i):
                m = m_min_i + idx
                s_ij = call_lvl * math.exp(m * ln_u)
                cv = s_ij * conv_ratio
                if use_das_sundaram:
                    h_ij = min(50.0, h0 * ((s_ref / max(s_ij, 1e-6)) ** h_alpha))
                    surv_ij = math.exp(-h_ij * dt)
                    def_ij = 1.0 - surv_ij
                    p_ij = max(1e-6, min(1.0 - 1e-6, (math.exp((rf + h_ij) * dt) - d) / (u - d)))
                    surv_c = p_ij * V[idx + 2] + (1.0 - p_ij) * V[idx] + c_next
                    v_h = disc_rf * (surv_ij * surv_c + def_ij * rec_val)
                else:
                    surv_c = p * V[idx + 2] + (1.0 - p) * V[idx] + c_next
                    v_h = disc_rf * (surv_prob * surv_c + def_prob * rec_val)

                if reset_live and s_ij < reset_lvl and s_ij > eff_bvps:
                    w_bvps = (
                        min(1.0, (s_ij - eff_bvps) / max(0.05 * eff_bvps, 1e-6))
                        if eff_bvps > 0.0
                        else 1.0
                    )
                    w_trig = min(1.0, (reset_lvl - s_ij) / max(0.10 * reset_lvl, 1e-6))
                    v_atm = atm_u_path[i]
                    if v_atm > v_h:
                        q_eff = q_reset_step * w_bvps * w_trig
                        v_h = (1.0 - q_eff) * v_h + q_eff * v_atm

                if call_live and m >= 0:
                    v_h = min(v_h, max(cv, call_price))

                val = max(v_h, cv)
                if put_time_ok and s_ij <= put_lvl:
                    val = max(val, put_price)
                nV[idx] = val
            V = nV
            if path_u is not None:
                path_u[i] = (1.0 - root_w) * V[i] + root_w * V[i + 1]
        v0 = (1.0 - root_w) * V[0] + root_w * V[1]
        return v0, path_u, path_b

    atm_u: list[float] | None = None
    atm_b: list[float] | None = None
    if q_reset_step > 0.0:
        m_atm_real = math.log(conv_price / call_lvl) / ln_u
        m_atm0 = int(math.floor(m_atm_real))
        s_atm_lo = call_lvl * math.exp(m_atm0 * ln_u)
        s_atm_hi = call_lvl * math.exp((m_atm0 + 1) * ln_u)
        w_atm = (conv_price - s_atm_lo) / max(1e-12, s_atm_hi - s_atm_lo)
        _, atm_u, atm_b = _run_grid(m_atm0, w_atm, record_root_path=True)

    fair_val, _, _ = _run_grid(m0, w_interp, atm_u_path=atm_u, atm_b_path=atm_b)
    return fair_val, pure_bond_floor, engine_name, n_steps


def cb_binomial_price_v2(
    *,
    stock_price: float,
    conv_price: float,
    years_to_maturity: float,
    coupon_rate_pct: float,
    redemption_par: float = 108.0,
    rf_rate_pct: float = 1.6,
    credit_spread_pct: float = 2.2,
    stock_vol_pct: float = 35.0,
    call_trigger_ratio: float = 1.30,
    call_price: float = 100.5,
    put_trigger_ratio: float = 0.70,
    put_price: float = 100.0,
    reset_trigger_ratio: float = 0.85,
    reset_prob: float = 0.35,
    bvps: float | None = None,
    is_soe: bool = False,
    no_call_until_years: float = 0.0,
    steps: int = 100,
    coupon_cashflows: Sequence[tuple[float, float]] | None = None,
    market_price: float | None = None,
    recovery_rate: float = DEFAULT_CB_RECOVERY_RATE,
    hazard_alpha: float = 0.0,
    bgk_soft_call_shift: bool = False,
    soft_call_window_days: int = 30,
    soft_call_trigger_days: int = 15,
    compute_greeks: bool = True,
) -> dict[str, Any]:
    """Exact TF / AFV / Das-Sundaram Convertible Bond Pricer (>=100 steps) + Greeks + 4-Part Decomposition.

    Replaces ad-hoc `(conv_val - 70)/60` discount blend and non-martingale additive `lift`:
      - Uses exact Tsiveriotis-Fernandes (TF) when `credit_spread <= 4.0%` and `hazard_alpha == 0`,
        switching cleanly to Ayache-Forsyth-Vetzal (AFV) hazard-rate jump-to-default (`h = s / (1 - R)`)
        when `> 4.0%`, or Das-Sundaram stock-dependent default hazard `h(S_ij) = h_0 * (S_0 / S_ij)^alpha`
        when `hazard_alpha > 0.0`.
      - Supports Broadie-Glasserman-Kou (BGK) discrete-monitoring Parisian 15/30 soft-call barrier shift.
      - Computes numerical Greeks (`delta`, `gamma`, `vega`, `cs01`) and `bond_floor_cushion_pct`.
      - Checks `s_ij > bvps` smoothly at EVERY node (never gated at `t = 0`), eliminating the
        2-cent BVPS cliff and preserving strict monotonicity in `stock_price`.
      - Outputs the 4-Part Honest Decomposition:
          1. `pure_bond_floor` (exact continuous compounding matched to tree),
          2. `model_fair_lower_bound` (TF/AFV/Das-Sundaram with soft-call active after `no_call_until_years`),
          3. `model_fair_upper_bound` (No-Call upper bound),
          4. `unmodeled_game_t0_premium` (`max(0, market_price - model_fair_upper_bound)` when
             `market_price` is supplied, honestly exposing T+0 / non-call speculation residuals).
    """
    if stock_price <= 0 or conv_price <= 0 or years_to_maturity <= 0:
        raise ValueError("CB inputs must be positive")
    if not math.isfinite(float(recovery_rate)) or float(recovery_rate) < 0.0 or float(recovery_rate) > 1.0:
        raise ValueError("recovery_rate must be finite and in [0.0, 1.0]")
    if credit_spread_pct > 0.0 and float(recovery_rate) >= 1.0:
        raise ValueError("recovery_rate must be strictly < 1.0 when credit_spread_pct > 0")
    if not math.isfinite(float(hazard_alpha)) or float(hazard_alpha) < 0.0:
        raise ValueError("hazard_alpha must be finite and non-negative")

    common = dict(
        stock_price=stock_price,
        conv_price=conv_price,
        years_to_maturity=years_to_maturity,
        coupon_rate_pct=coupon_rate_pct,
        redemption_par=redemption_par,
        rf_rate_pct=rf_rate_pct,
        credit_spread_pct=credit_spread_pct,
        stock_vol_pct=stock_vol_pct,
        call_trigger_ratio=call_trigger_ratio,
        call_price=call_price,
        put_trigger_ratio=put_trigger_ratio,
        put_price=put_price,
        reset_trigger_ratio=reset_trigger_ratio,
        bvps=bvps,
        is_soe=is_soe,
        recovery_rate=recovery_rate,
        steps=steps,
        coupon_cashflows=coupon_cashflows,
        hazard_alpha=hazard_alpha,
        hazard_ref_price=stock_price,
        bgk_soft_call_shift=bgk_soft_call_shift,
        soft_call_window_days=soft_call_window_days,
        soft_call_trigger_days=soft_call_trigger_days,
    )

    # 1 & 2. Lower bound: TF/AFV/Das-Sundaram with soft-call after no_call_until_years
    fair_lower, pure_bond_floor, engine_name, n_steps = _cb_anchored_lattice_solve(
        **common,
        reset_prob=reset_prob,
        no_call_until_years=no_call_until_years,
        enable_call=True,
    )

    # 3. Upper bound: No-Call bound (same clauses, issuer never exercises soft-call)
    fair_upper, _, _, _ = _cb_anchored_lattice_solve(
        **common,
        reset_prob=reset_prob,
        no_call_until_years=years_to_maturity + 1.0,
        enable_call=False,
    )
    fair_upper = max(fair_upper, fair_lower)

    # Base no-reset callable reference (backward-compatible `fair_price_base` / `clause_value_delta`)
    fair_base: float | None = None
    if coupon_cashflows is None:
        fair_base, _, _, _ = _cb_anchored_lattice_solve(
            **common,
            reset_prob=0.0,
            no_call_until_years=0.0,
            enable_call=True,
        )

    # Numerical Greeks (delta, gamma, vega per +1% vol, cs01 per +1bp spread)
    delta_val: float | None = None
    parity_delta_val: float | None = None
    gamma_val: float | None = None
    vega_val: float | None = None
    cs01_val: float | None = None
    if compute_greeks:
        # Use lattice-scale spot bump (>= 1.5 grid spacings) to avoid intra-segment linear-interpolation kinks
        sigma_g = max(0.05, stock_vol_pct / 100.0)
        ln_u_g = sigma_g * math.sqrt(years_to_maturity / max(100, n_steps))
        ds = min(0.25 * stock_price, max(0.05 * stock_price, 1.5 * stock_price * math.expm1(ln_u_g)))
        s_dn = max(1e-6, stock_price - ds)
        s_up = stock_price + ds
        v_up, _, _, _ = _cb_anchored_lattice_solve(
            **{**common, "stock_price": s_up},
            reset_prob=reset_prob,
            no_call_until_years=no_call_until_years,
            enable_call=True,
        )
        v_dn, _, _, _ = _cb_anchored_lattice_solve(
            **{**common, "stock_price": s_dn},
            reset_prob=reset_prob,
            no_call_until_years=no_call_until_years,
            enable_call=True,
        )
        span = s_up - s_dn
        delta_val = (v_up - v_dn) / span
        parity_delta_val = delta_val / (100.0 / conv_price)
        if abs((s_up - stock_price) - (stock_price - s_dn)) < 1e-12:
            gamma_val = (v_up - 2.0 * fair_lower + v_dn) / (ds * ds)
        else:
            gamma_val = 0.0

        dvol = 1.0
        v_vol_up, _, _, _ = _cb_anchored_lattice_solve(
            **{**common, "stock_vol_pct": stock_vol_pct + dvol},
            reset_prob=reset_prob,
            no_call_until_years=no_call_until_years,
            enable_call=True,
        )
        vega_val = v_vol_up - fair_lower

        # Stay on the same side of the 4.0% TF/AFV threshold when computing CS01 (+1bp = +0.01%)
        dcs = 0.01
        if hazard_alpha == 0.0 and credit_spread_pct <= 4.0 and credit_spread_pct + dcs > 4.0:
            v_cs_dn, _, _, _ = _cb_anchored_lattice_solve(
                **{**common, "credit_spread_pct": max(0.0, credit_spread_pct - dcs)},
                reset_prob=reset_prob,
                no_call_until_years=no_call_until_years,
                enable_call=True,
            )
            cs01_val = fair_lower - v_cs_dn
        else:
            v_cs_up, _, _, _ = _cb_anchored_lattice_solve(
                **{**common, "credit_spread_pct": credit_spread_pct + dcs},
                reset_prob=reset_prob,
                no_call_until_years=no_call_until_years,
                enable_call=True,
            )
            cs01_val = v_cs_up - fair_lower

    sigma_dec = max(0.05, stock_vol_pct / 100.0)
    bgk_mult = _bgk_parisian_call_multiplier(
        sigma_dec,
        bgk_soft_call_shift=bgk_soft_call_shift,
        soft_call_window_days=soft_call_window_days,
        soft_call_trigger_days=soft_call_trigger_days,
    )
    eff_call_ratio = call_trigger_ratio * bgk_mult

    parity = stock_price * (100.0 / conv_price)
    prem_v2 = (fair_lower / parity - 1.0) * 100.0
    bond_floor_cushion_pct = (
        ((fair_lower / pure_bond_floor) - 1.0) * 100.0 if pure_bond_floor > 1e-9 else None
    )

    # 4. Unmodeled game / T+0 speculation premium (only when market_price is supplied)
    mkt_val = float(market_price) if market_price is not None else None
    unmodeled_prem = round(max(0.0, mkt_val - fair_upper), 3) if mkt_val is not None else None
    mkt_minus_upper = round(mkt_val - fair_upper, 3) if mkt_val is not None else None
    mkt_minus_lower = round(mkt_val - fair_lower, 3) if mkt_val is not None else None
    mkt_floor_cushion_pct = (
        round(((mkt_val / pure_bond_floor) - 1.0) * 100.0, 2)
        if (mkt_val is not None and pure_bond_floor > 1e-9)
        else None
    )

    greeks_dict = {
        "delta": round(delta_val, 5) if delta_val is not None else None,
        "parity_delta": round(parity_delta_val, 5) if parity_delta_val is not None else None,
        "gamma": round(gamma_val, 5) if gamma_val is not None else None,
        "vega": round(vega_val, 5) if vega_val is not None else None,
        "cs01": round(cs01_val, 5) if cs01_val is not None else None,
    }

    return {
        "pricing_engine": engine_name,
        "steps": n_steps,
        "hazard_alpha": round(float(hazard_alpha), 4),
        "bgk_soft_call_shift": bool(bgk_soft_call_shift),
        "bgk_barrier_shift_mult": round(bgk_mult, 6),
        "effective_call_trigger_ratio": round(eff_call_ratio, 5),
        "pure_bond_floor": round(pure_bond_floor, 3),
        "bond_floor_cushion_pct": round(bond_floor_cushion_pct, 2) if bond_floor_cushion_pct is not None else None,
        "market_bond_floor_cushion_pct": mkt_floor_cushion_pct,
        "model_fair_lower_bound": round(fair_lower, 3),
        "model_fair_upper_bound": round(fair_upper, 3),
        "unmodeled_game_t0_premium": unmodeled_prem,
        "market_price": round(mkt_val, 3) if mkt_val is not None else None,
        "market_minus_upper_bound": mkt_minus_upper,
        "market_minus_lower_bound": mkt_minus_lower,
        "greeks": greeks_dict,
        "delta": greeks_dict["delta"],
        "gamma": greeks_dict["gamma"],
        "vega": greeks_dict["vega"],
        "cs01": greeks_dict["cs01"],
        "decomposition_4part": {
            "pure_bond_floor": round(pure_bond_floor, 3),
            "model_fair_lower_bound": round(fair_lower, 3),
            "model_fair_upper_bound": round(fair_upper, 3),
            "unmodeled_game_t0_premium": unmodeled_prem,
        },
        # Backward-compatible keys
        "fair_price_v2": round(fair_lower, 3),
        "fair_price_base": round(fair_base, 3) if fair_base is not None else None,
        "clause_value_delta": round(fair_lower - fair_base, 3) if fair_base is not None else None,
        "bond_floor": round(pure_bond_floor, 3),
        "conversion_value": round(parity, 3),
        "fair_conversion_premium_pct": round(prem_v2, 2),
        "double_low_at_fair": round(fair_lower + prem_v2, 2),
        "no_call_pledge_active": no_call_until_years > 0.0,
    }


def cb_binomial_price(
    *,
    stock_price: float,
    conv_price: float,
    years_to_maturity: float,
    coupon_rate_pct: float,
    redemption_par: float = 108.0,
    rf_rate_pct: float = 2.0,
    credit_spread_pct: float = 2.5,
    stock_vol_pct: float = 35.0,
    call_trigger_ratio: float = 1.30,
    put_trigger_ratio: float = 0.70,
    put_price: float = 100.0,
    steps: int = 100,
    market_price: float | None = None,
) -> dict[str, Any]:
    """Backward-compatible wrapper around exact TF/AFV `cb_binomial_price_v2` (reset disabled)."""
    res = cb_binomial_price_v2(
        stock_price=stock_price,
        conv_price=conv_price,
        years_to_maturity=years_to_maturity,
        coupon_rate_pct=coupon_rate_pct,
        redemption_par=redemption_par,
        rf_rate_pct=rf_rate_pct,
        credit_spread_pct=credit_spread_pct,
        stock_vol_pct=stock_vol_pct,
        call_trigger_ratio=call_trigger_ratio,
        put_trigger_ratio=put_trigger_ratio,
        put_price=put_price,
        reset_prob=0.0,
        steps=steps,
        market_price=market_price,
    )
    return {
        "fair_price": res["model_fair_lower_bound"],
        "bond_floor": res["pure_bond_floor"],
        "pure_bond_floor": res["pure_bond_floor"],
        "model_fair_lower_bound": res["model_fair_lower_bound"],
        "model_fair_upper_bound": res["model_fair_upper_bound"],
        "unmodeled_game_t0_premium": res["unmodeled_game_t0_premium"],
        "pricing_engine": res["pricing_engine"],
        "conversion_value": res["conversion_value"],
        "fair_conversion_premium_pct": res["fair_conversion_premium_pct"],
        "double_low_at_fair": res["double_low_at_fair"],
    }


def solve_irr(cashflows: Sequence[float], *, tol: float = 1e-7) -> float | None:
    """Solve annualized IRR for periodic cashflows `CF_0, CF_1, ..., CF_T` via robust bisection."""
    if len(cashflows) < 2 or not (any(c < 0 for c in cashflows) and any(c > 0 for c in cashflows)):
        return None

    def npv(r: float) -> float:
        return sum(cf / ((1.0 + r) ** t) for t, cf in enumerate(cashflows))

    lo, hi = -0.95, 5.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        f_mid = npv(mid)
        if abs(f_mid) < tol or (hi - lo) < tol:
            return mid
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return 0.5 * (lo + hi)


def creit_rlut_decay_pct(
    remaining_land_years: float,
    discount_rate_pct: float = 4.5,
    *,
    gross_dist_yield_pct: float | None = None,
) -> dict[str, float | None]:
    """Finite-land-tenure sinking-fund decay `delta_RLUT(T_land)` for property-rights C-REITs.

    Formula:
        delta_RLUT(T_land, r) = r / ((1 + r)^T_land - 1)   (with limit 1 / T_land as r -> 0)

    Strictly decreasing in remaining land tenure `T_land` (shorter tenure => larger annual
    sinking-fund capital-replacement drag).
    """
    t_land = float(remaining_land_years)
    r_pct = float(discount_rate_pct)
    if not (math.isfinite(t_land) and t_land > 0.0):
        raise ValueError(f"remaining_land_years must be finite and strictly positive, got {remaining_land_years!r}")
    if not (math.isfinite(r_pct) and r_pct >= 0.0):
        raise ValueError(f"discount_rate_pct must be finite and non-negative, got {discount_rate_pct!r}")

    r = r_pct / 100.0
    if r <= 1e-9:
        decay_dec = 1.0 / t_land
        pv_finite = 0.0
    else:
        x = t_land * math.log1p(r)
        if x > 700.0:
            decay_dec = 0.0
            pv_finite = 1.0
        else:
            denom = math.expm1(x)
            decay_dec = (r / denom) if denom > 0.0 else (1.0 / t_land)
            pv_finite = -math.expm1(-x)
    decay_pct = decay_dec * 100.0

    net_yield = (
        round(float(gross_dist_yield_pct) - decay_pct, 4)
        if gross_dist_yield_pct is not None
        else None
    )
    return {
        "remaining_land_years": round(t_land, 3),
        "discount_rate_pct": round(r_pct, 4),
        "rlut_decay_pct": round(decay_pct, 4),
        "rlut_decay_bp": round(decay_pct * 100.0, 2),
        "finite_tenure_pv_factor": round(pv_finite, 5),
        "gross_dist_yield_pct": round(float(gross_dist_yield_pct), 4) if gross_dist_yield_pct is not None else None,
        "net_yield_ex_rlut_pct": net_yield,
    }


def _creit_turnover_liquidity_haircut_bp(turnover_20d_pct: float | None) -> float | None:
    """Monotonic liquidity haircut (bp) for thin-volume C-REITs based on 20d daily turnover %."""
    if turnover_20d_pct is None:
        return None
    t20 = float(turnover_20d_pct)
    if not math.isfinite(t20) or t20 < 0.0:
        raise ValueError(f"turnover_20d_pct must be finite and non-negative, got {turnover_20d_pct!r}")
    # Full liquidity threshold >= 0.50% daily turnover -> 0bp haircut; ramps smoothly up to 120bp at 0%
    if t20 >= 0.50:
        return 0.0
    return round(((0.50 - t20) / 0.50) * 120.0, 2)


def reit_franchise_irr(
    *,
    market_price: float,
    annual_distribution: float,
    remaining_years: int,
    distribution_growth_pct: float = 0.0,
    cgb_curve: dict[str, Any] | None = None,
    matched_cgb_yield_pct: float | None = None,
    turnover_20d_pct: float | None = None,
) -> dict[str, float | None]:
    """Compute true zero-terminal-value IRR for concession C-REITs vs Macaulay-duration-matched CGB.

    Decomposes surface distribution yield into true economic income yield (`true_zero_terminal_irr_pct`)
    plus return-of-principal amortization (`return_of_principal_pct`), computes Macaulay duration of the
    finite cashflow stream, benchmarks IRR against the Macaulay-duration-matched CGB yield (rather than
    flat 10Y), and applies a 20-day turnover liquidity haircut when `turnover_20d_pct` is supplied.
    """
    if market_price <= 0 or remaining_years <= 0:
        raise ValueError("price and remaining_years must be positive")
    g = distribution_growth_pct / 100.0
    future_cfs = [annual_distribution * ((1.0 + g) ** t) for t in range(remaining_years)]
    cfs = [-market_price] + future_cfs
    irr = solve_irr(cfs)
    surface_yield_pct = (annual_distribution / market_price) * 100.0

    irr_pct = (irr * 100.0) if irr is not None else None
    principal_return_pct = (surface_yield_pct - irr_pct) if irr_pct is not None else None

    # Macaulay duration of finite concession cashflows discounted at solved zero-terminal IRR
    mac_dur: float | None = None
    if irr is not None and irr > -0.95:
        pv_sum = 0.0
        t_pv_sum = 0.0
        for t_idx, cf in enumerate(future_cfs, start=1):
            pv_t = cf / ((1.0 + irr) ** t_idx)
            pv_sum += pv_t
            t_pv_sum += t_idx * pv_t
        if pv_sum > 1e-12:
            mac_dur = t_pv_sum / pv_sum

    # Macaulay-duration-matched CGB yield (using PCHIP curve if provided, else explicit matched_cgb_yield_pct)
    eff_cgb_y: float | None = None
    if cgb_curve is not None and mac_dur is not None:
        eff_cgb_y = eval_pchip_yield(cgb_curve, mac_dur)
    elif matched_cgb_yield_pct is not None:
        eff_cgb_y = float(matched_cgb_yield_pct)

    spread_vs_matched_cgb_bp = (
        round((irr_pct - eff_cgb_y) * 100.0, 2)
        if (irr_pct is not None and eff_cgb_y is not None)
        else None
    )
    liq_haircut_bp = _creit_turnover_liquidity_haircut_bp(turnover_20d_pct)
    liq_adj_spread_bp = (
        round(spread_vs_matched_cgb_bp - liq_haircut_bp, 2)
        if (spread_vs_matched_cgb_bp is not None and liq_haircut_bp is not None)
        else spread_vs_matched_cgb_bp
    )

    return {
        "surface_distribution_yield_pct": round(surface_yield_pct, 3),
        "true_zero_terminal_irr_pct": round(irr_pct, 3) if irr_pct is not None else None,
        "income_yield_pct": round(irr_pct, 3) if irr_pct is not None else None,
        "return_of_principal_pct": round(principal_return_pct, 3) if principal_return_pct is not None else None,
        "principal_return_illusion_pct": round(principal_return_pct, 3) if principal_return_pct is not None else None,
        "macaulay_duration_years": round(mac_dur, 3) if mac_dur is not None else None,
        "matched_cgb_yield_pct": round(eff_cgb_y, 4) if eff_cgb_y is not None else None,
        "spread_vs_duration_matched_cgb_bp": spread_vs_matched_cgb_bp,
        "turnover_20d_pct": round(float(turnover_20d_pct), 4) if turnover_20d_pct is not None else None,
        "liquidity_haircut_bp": liq_haircut_bp,
        "liquidity_adjusted_spread_bp": liq_adj_spread_bp,
    }


# 证监会公告〔2025〕22号第7–11、29条。以下为完成调整后的普通场外代销上限。
CSRC_2026_SALES_FEE_CAPS = {
    **{
        key: {"a_front_cap_pct": front, "c_service_cap_pa_pct": service, "c_fee_exempt_after_days": 365.0}
        for key, front, service in (("equity", .80, .40), ("mixed", .50, .40),
                                    ("index", .30, .20), ("bond", .30, .20), ("index_bond", .30, .20))
    },
    "mmf": {"a_front_cap_pct": 0.0, "c_service_cap_pa_pct": 0.15, "c_fee_exempt_after_days": None},
    "money_market": {"a_front_cap_pct": 0.0, "c_service_cap_pa_pct": 0.15, "c_fee_exempt_after_days": None},
}


def redemption_floor_pct(fund_type: str, days: int) -> float | None:
    """Personal, ordinary off-exchange units. None means obtain contractual rates."""
    if days < 1 or fund_type not in CSRC_2026_SALES_FEE_CAPS:
        raise ValueError("Invalid redemption scenario")
    if fund_type in {"mmf", "money_market"}:
        return 0.0
    if days < 7:
        return 1.5
    if fund_type in {"index", "index_bond", "bond"}:
        return None
    return 1.0 if days < 30 else .5 if days < 180 else 0.0


FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB: float = 1000.0
FIRST_MORTGAGE_IIT_DEDUCTION_ANNUAL_RMB: float = 12000.0


def comprehensive_tax(income):
    boundaries = (0, 36000, 144000, 300000, 420000, 660000, 960000, math.inf)
    rates = (0.03, 0.10, 0.20, 0.25, 0.30, 0.35, 0.45)
    return sum(max(0, min(income, upper) - lower) * rate
               for lower, upper, rate in zip(boundaries, boundaries[1:], rates))


def pension_eet_benefit(
    *,
    marginal_tax_pct: float = 3,
    years_to_retire: int = 20,
    gross_return_pct: float = 4.0,
    y_share_fee_saving_pct: float = 0.0,
    annual_contrib_rmb: float = 12000.0,
    annual_taxable_income_rmb: float | None = None,
) -> dict[str, Any]:
    """Compare equally funded annual contributions with a taxable account over the same horizon.

    Separates pure EET tax arbitrage (negative/non-positive for 0% and 3% brackets since the
    3% withdrawal tax applies to principal + gains) from optional Y-share fee savings so low
    tax brackets are never falsely recommended via fabricated fee alpha.
    """
    if marginal_tax_pct not in (0, 3, 10, 20, 25, 30, 35, 45):
        raise ValueError("marginal_tax_pct is not a valid annual comprehensive-income bracket")
    if type(years_to_retire) is not int or not 0 <= years_to_retire <= 130:
        raise ValueError("years_to_retire must be a whole number between zero and 130")
    if not 0 <= annual_contrib_rmb <= 12000:
        raise ValueError("annual_contrib_rmb exceeds the personal pension contribution limit")
    if not -100 < gross_return_pct < 100 or not 0 <= y_share_fee_saving_pct < 100:
        raise ValueError("invalid pension return scenario")

    if annual_taxable_income_rmb is None:
        tax_saved = annual_contrib_rmb * marginal_tax_pct / 100.0
        tax_basis = "single_bracket_scenario"
    else:
        if not math.isfinite(annual_taxable_income_rmb) or annual_taxable_income_rmb < 0:
            raise ValueError("annual_taxable_income_rmb must be finite and nonnegative")
        tax_saved = comprehensive_tax(annual_taxable_income_rmb) - comprehensive_tax(
            max(0.0, annual_taxable_income_rmb - annual_contrib_rmb))
        tax_basis = "annual_comprehensive_income"

    r_base = gross_return_pct / 100.0
    r_y = (gross_return_pct + y_share_fee_saving_pct) / 100.0
    net_contrib = annual_contrib_rmb - tax_saved
    base_acc_factor = sum((1 + r_base) ** year for year in range(1, years_to_retire + 1))
    y_acc_factor = sum((1 + r_y) ** year for year in range(1, years_to_retire + 1))

    taxable_fv = net_contrib * base_acc_factor
    # Pure tax arbitrage: compare equal-return accounts (no fabricated Y-share fee alpha).
    # For 3% bracket on equal-gross contributions, 3% exit tax hits principal + gains while
    # upfront 3% deduction saves only on principal; on equal net outlay, (1-0.03)/(1-0.03)-1 = 0%
    # (negative vs liquidity lock & any withdrawal-tax drag on gains vs gross-funded benchmark).
    pension_fv_pure_tax = annual_contrib_rmb * 0.97 * base_acc_factor
    pension_fv = annual_contrib_rmb * 0.97 * y_acc_factor

    pure_tax_advantage_pct = (pension_fv_pure_tax / taxable_fv - 1.0) * 100.0 if taxable_fv > 0 else None
    fee_saving_advantage_pct = (
        ((pension_fv - pension_fv_pure_tax) / taxable_fv) * 100.0 if taxable_fv > 0 else None
    )
    advantage_pct = (pension_fv / taxable_fv - 1.0) * 100.0 if taxable_fv > 0 else None
    # Effective tax rate actually realized on the contribution
    eff_bracket_pct = (tax_saved / annual_contrib_rmb * 100.0) if annual_contrib_rmb > 0 else float(marginal_tax_pct)
    # Match app.js:5748 strictly: never recommend personal pension lock-in at <=3% bracket.
    # Gate marginal_tax_pct > 3 ONLY when annual_taxable_income_rmb is None (single-bracket mode);
    # when annual_taxable_income_rmb is supplied, eff_bracket_pct reflects the true progressive bracket.
    bracket_ok = (marginal_tax_pct > 3) if annual_taxable_income_rmb is None else True
    recommended = bool(
        bracket_ok
        and eff_bracket_pct > 3.0 + 1e-9
        and pure_tax_advantage_pct is not None
        and pure_tax_advantage_pct > 0.0
        and advantage_pct is not None
        and advantage_pct > 0.0
    )
    annualized = solve_irr([-net_contrib] * years_to_retire + [pension_fv]) if taxable_fv > 0 else None
    return {
        "marginal_tax_pct": marginal_tax_pct,
        "eff_bracket_pct": _round_half_up(eff_bracket_pct, 2),
        "tax_basis": tax_basis,
        "net_annual_outlay_rmb": _round_half_up(net_contrib, 2),
        "taxable_fv_rmb": _round_half_up(taxable_fv, 2),
        "pension_fv_pure_tax_rmb": _round_half_up(pension_fv_pure_tax, 2),
        "pension_fv_rmb": _round_half_up(pension_fv, 2),
        "annual_tax_saved_rmb": _round_half_up(tax_saved, 2) if years_to_retire else None,
        "effective_after_tax_cagr_pct": _round_half_up(annualized * 100.0, 3) if annualized is not None else None,
        "pure_tax_arbitrage_advantage_pct": _round_half_up(pure_tax_advantage_pct, 2) if pure_tax_advantage_pct is not None else None,
        "optional_fee_saving_advantage_pct": _round_half_up(fee_saving_advantage_pct, 2) if fee_saving_advantage_pct is not None else None,
        "y_share_fee_saving_pct_assumed": _round_half_up(y_share_fee_saving_pct, 3),
        "terminal_wealth_advantage_pct": _round_half_up(advantage_pct, 2) if advantage_pct is not None else None,
        "recommended": recommended,
    }


def fund_ac_breakeven_days(
    *,
    a_front_fee_pct: float | None = None,
    c_service_fee_pa_pct: float | None = None,
    a_redemp_fee_pct: float = 0.0,
    c_redemp_fee_pct: float = 0.0,
    fund_type: str = "equity",
    cap_c_service_at_1yr: bool = True,
) -> dict[str, Any]:
    """Compute A vs C share break-even using 2026 CSRC sales fee reform defaults & >1yr C-share cap."""
    ftype = str(fund_type or "equity").strip().lower()
    if ftype not in CSRC_2026_SALES_FEE_CAPS:
        raise ValueError(f"Unsupported fund_type {fund_type!r}; expected one of {sorted(CSRC_2026_SALES_FEE_CAPS)}")
    caps = CSRC_2026_SALES_FEE_CAPS[ftype]
    a_front = caps["a_front_cap_pct"] if a_front_fee_pct is None else float(a_front_fee_pct)
    c_service = caps["c_service_cap_pa_pct"] if c_service_fee_pa_pct is None else float(c_service_fee_pa_pct)

    net_a_upfront = a_front + a_redemp_fee_pct - c_redemp_fee_pct
    exceeds_cap = bool(a_front > caps["a_front_cap_pct"] + 1e-9 or c_service > caps["c_service_cap_pa_pct"] + 1e-9)
    c_max_1yr = _round_half_up(max(0.0, c_service), 4)

    if net_a_upfront <= 0:
        return {
            "fund_type": ftype,
            "a_front_fee_pct": _round_half_up(a_front, 4),
            "c_service_fee_pa_pct": _round_half_up(c_service, 4),
            "breakeven_days": 0.0,
            "breakeven_years": 0.0,
            "linear_uncapped_breakeven_days": 0.0,
            "c_max_cumulative_fee_pct": c_max_1yr if cap_c_service_at_1yr else None,
            "cap_c_service_at_1yr": cap_c_service_at_1yr,
            "a_never_breaks_even_under_1yr_cap": False,
            "exceeds_2026_csrc_cap": exceeds_cap,
            "csrc_2026_caps": dict(caps),
        }
    if c_service <= 0:
        return {
            "fund_type": ftype,
            "a_front_fee_pct": _round_half_up(a_front, 4),
            "c_service_fee_pa_pct": _round_half_up(c_service, 4),
            "breakeven_days": None,
            "breakeven_years": None,
            "linear_uncapped_breakeven_days": None,
            "c_max_cumulative_fee_pct": 0.0 if cap_c_service_at_1yr else None,
            "cap_c_service_at_1yr": cap_c_service_at_1yr,
            "a_never_breaks_even_under_1yr_cap": cap_c_service_at_1yr,
            "exceeds_2026_csrc_cap": exceeds_cap,
            "csrc_2026_caps": dict(caps),
        }

    linear_years = net_a_upfront / c_service
    linear_days = _round_half_up(linear_years * 365.0, 1)
    # Under the 2026 CSRC fee reform, C-share sales service fee stops accruing after 1 year
    # continuous holding (>365 days), capping cumulative C-share fee at 1 year of service fee.
    if cap_c_service_at_1yr and net_a_upfront > c_service + 1e-12:
        return {
            "fund_type": ftype,
            "a_front_fee_pct": _round_half_up(a_front, 4),
            "c_service_fee_pa_pct": _round_half_up(c_service, 4),
            "breakeven_days": None,
            "breakeven_years": None,
            "linear_uncapped_breakeven_days": linear_days,
            "c_max_cumulative_fee_pct": _round_half_up(max(0.0, c_service), 4),
            "cap_c_service_at_1yr": True,
            "a_never_breaks_even_under_1yr_cap": True,
            "exceeds_2026_csrc_cap": exceeds_cap,
            "csrc_2026_caps": dict(caps),
        }

    return {
        "fund_type": ftype,
        "a_front_fee_pct": _round_half_up(a_front, 4),
        "c_service_fee_pa_pct": _round_half_up(c_service, 4),
        "breakeven_days": linear_days,
        "breakeven_years": _round_half_up(linear_years, 2),
        "linear_uncapped_breakeven_days": linear_days,
        "c_max_cumulative_fee_pct": _round_half_up(max(0.0, c_service), 4) if cap_c_service_at_1yr else None,
        "cap_c_service_at_1yr": cap_c_service_at_1yr,
        "a_never_breaks_even_under_1yr_cap": False,
        "exceeds_2026_csrc_cap": exceeds_cap,
        "csrc_2026_caps": dict(caps),
    }


def mortgage_prepay_hurdle(
    *,
    mortgage_rate_pct: float,
    candidate_after_tax_yield_pct: float,
    claim_first_mortgage_deduction: bool = False,
    marginal_tax_pct: float = 0.0,
    remaining_principal_rmb: float | None = None,
    deductible_months: int = 12,
    deduction_share_pct: int = 100,
    annual_taxable_income_rmb: float | None = None,
    remaining_months: int = 240,
    partial_prepayment_rmb: float = 100000,
    penalty_pct: float = 0,
) -> dict[str, Any]:
    """Compare maintaining, reducing or closing a fixed-rate level-payment loan.

    The horizon starts next month. Eligible future deduction months exclude the
    settlement month. Income is after other deductions, before this deduction.
    """
    if (type(remaining_months) is not int or not 1 <= remaining_months <= 600
            or type(deductible_months) is not int or not 0 <= deductible_months <= 240
            or deduction_share_pct not in (50, 100)
            or not 0 <= marginal_tax_pct <= 45 or not 0 <= penalty_pct <= 100
            or not 0 <= mortgage_rate_pct <= 100 or not 0 <= candidate_after_tax_yield_pct <= 100
            or not math.isfinite(partial_prepayment_rmb) or partial_prepayment_rmb < 0
            or (annual_taxable_income_rmb is not None and
                (not math.isfinite(annual_taxable_income_rmb) or annual_taxable_income_rmb < 0))):
        raise ValueError("Invalid mortgage scenario")
    monthly = FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB * deduction_share_pct / 100 if claim_first_mortgage_deduction else 0
    months = min(deductible_months, remaining_months) if monthly else 0

    def tax_saving(n):
        deduction = monthly * n
        if annual_taxable_income_rmb is None:
            return deduction * marginal_tax_pct / 100
        return comprehensive_tax(annual_taxable_income_rmb) - comprehensive_tax(annual_taxable_income_rmb - deduction)

    annual_iit_saving = tax_saving(min(12, months))
    rate = mortgage_rate_pct / 1200
    discount = (1 + candidate_after_tax_yield_pct / 100) ** (1 / 12)
    # Each 12-month block assumes the same taxable income. Tax saving booked at block end.
    tax_pv = sum(tax_saving(min(12, months - i)) / discount ** min(i + 12, remaining_months)
                 for i in range(0, months, 12))
    payment_per_yuan = rate / (1 - (1 + rate) ** -remaining_months) if rate else 1 / remaining_months
    debt_pv = payment_per_yuan * sum(discount ** -m for m in range(1, remaining_months + 1))
    benefit_per_yuan = debt_pv - 1 - penalty_pct / 100
    full = partial = None
    offset = 0.0
    if remaining_principal_rmb is not None:
        if not math.isfinite(remaining_principal_rmb) or remaining_principal_rmb <= 0:
            raise ValueError("Invalid principal")
        full = _round_half_up(remaining_principal_rmb * benefit_per_yuan - tax_pv, 2)
        if 0 < partial_prepayment_rmb < remaining_principal_rmb:
            partial = _round_half_up(partial_prepayment_rmb * benefit_per_yuan, 2)
        offset = annual_iit_saving / remaining_principal_rmb * 100
    hurdle = mortgage_rate_pct - offset
    return {
        "mortgage_hurdle_pct": _round_half_up(mortgage_rate_pct, 3),
        "effective_mortgage_hurdle_pct": _round_half_up(hurdle, 3),
        "candidate_net_yield_pct": _round_half_up(candidate_after_tax_yield_pct, 3),
        "spread_vs_mortgage_bp": _round_half_up((candidate_after_tax_yield_pct - hurdle) * 100, 1),
        "prefer_prepay": full > 0 if full is not None else (benefit_per_yuan > 0 if not months else None),
        "claim_first_mortgage_deduction": claim_first_mortgage_deduction,
        "first_mortgage_monthly_deduction_rmb": monthly,
        "annual_iit_tax_saving_rmb": _round_half_up(annual_iit_saving, 2),
        "deduction_rate_offset_pct": _round_half_up(offset, 3),
        "keep_small_tail_zero_cost_principal_rmb": _round_half_up(annual_iit_saving * 100 / mortgage_rate_pct, 2) if rate else 0,
        "keep_small_tail_recommended": None,
        "partial_saving_pv_rmb": partial,
        "full_saving_pv_rmb": full,
        "lost_tax_pv_rmb": _round_half_up(tax_pv, 2),
        "deductible_months": months,
    }

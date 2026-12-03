"""Short-term Risk Distribution Cones: Rogers-Satchell + GJR-HAR + Adaptive Conformal Quantiles."""

from __future__ import annotations

from datetime import date
import math
from typing import Any, Sequence

from .multifactor_ridge import fit_ridge
from .scoring import QUANTILE_LEVELS, QUANTILE_SCORE_VERSION, crps_from_quantiles, gaussian_quantile_score, diebold_mariano

# Unit-variance Student-t (df=6, scale=sqrt(4/6)) quantiles for small-effective-block prior shrinkage.
_T6_UNIT_QUANTILES: dict[float, float] = {
    0.05: -1.5865,
    0.10: -1.1755,
    0.25: -0.5862,
    0.50: 0.0,
    0.75: 0.5862,
    0.90: 1.1755,
    0.95: 1.5865,
}
_T6_UNIT_CVAR05: float = -2.145


def _blended_conformal_quantiles(
    window_z: Sequence[float],
    *,
    horizon: int,
    aci_scale: float,
) -> tuple[dict[float, float], float]:
    """Shrink empirical conformal quantiles toward a unit-variance Student-t(df=6) prior
    according to `effective_blocks = len(window_z) / horizon`, preventing small-sample collapse
    when overlapping multi-day windows cover only 1-2 independent market stretches.
    """
    if not window_z:
        return (
            {q: _T6_UNIT_QUANTILES[q] * aci_scale for q in QUANTILE_LEVELS},
            _T6_UNIT_CVAR05 * aci_scale,
        )
    eff_blocks = len(window_z) / max(1.0, float(horizon))
    w_emp = eff_blocks / (eff_blocks + 4.0)
    med_z = _empirical_quantile(window_z, 0.50)
    center = w_emp * 0.5 * med_z
    q_z: dict[float, float] = {}
    for q in QUANTILE_LEVELS:
        emp_spread = _empirical_quantile(window_z, q) - med_z
        prior_spread = _T6_UNIT_QUANTILES[q]
        blended_spread = w_emp * emp_spread + (1.0 - w_emp) * prior_spread
        q_z[q] = center + blended_spread * aci_scale
    tail_cutoff = _empirical_quantile(window_z, 0.05)
    tail_vals = [z for z in window_z if z <= tail_cutoff]
    emp_cvar_spread = (sum(tail_vals) / len(tail_vals) if tail_vals else tail_cutoff) - med_z
    cvar05_z = center + (w_emp * emp_cvar_spread + (1.0 - w_emp) * _T6_UNIT_CVAR05) * aci_scale
    return q_z, cvar05_z


def rogers_satchell_daily_var(bars: Sequence[Sequence[Any]]) -> tuple[list[float], list[float]]:
    """Compute daily variance (Rogers-Satchell intraday + overnight gap) and log returns from OHLC bars.

    Each bar is `[date, open, high, low, close, ...]`. Falls back cleanly to squared log-return
    when OHLC is flat or degenerate.
    """
    if len(bars) < 3:
        raise ValueError("Need at least 3 OHLC bars")
    days = [date.fromisoformat(str(bar[0])[:10]) for bar in bars]
    if any(previous >= current for previous, current in zip(days, days[1:])):
        raise ValueError("Risk cone requires distinct, increasing local trading dates")
    daily_var: list[float] = []
    log_rets: list[float] = []
    for i in range(1, len(bars)):
        prev_c = float(bars[i - 1][4])
        o, h, l, c = float(bars[i][1]), float(bars[i][2]), float(bars[i][3]), float(bars[i][4])
        if prev_c <= 0 or o <= 0 or h <= 0 or l <= 0 or c <= 0:
            daily_var.append(1e-6)
            log_rets.append(0.0)
            continue
        r_cc = math.log(c / prev_c)
        r_overnight = math.log(o / prev_c)
        # Ensure high >= max(o, c) and low <= min(o, c) for numerical hygiene
        h_eff = max(h, o, c)
        l_eff = min(l, o, c)
        rs = (
            math.log(h_eff / c) * math.log(h_eff / o)
            + math.log(l_eff / c) * math.log(l_eff / o)
        )
        total_v = max(1e-8, r_overnight * r_overnight + max(0.0, rs))
        # Blend with squared return when intraday range is missing (e.g. close-only series)
        if h_eff == l_eff:
            total_v = max(1e-8, r_cc * r_cc)
        daily_var.append(total_v)
        log_rets.append(r_cc)
    return daily_var, log_rets


def _empirical_quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(float(n - 1), q * (n - 1)))
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _har_features(rv: Sequence[float], rets: Sequence[float], idx: int) -> list[float]:
    rv_d = rv[idx]
    rv_w = sum(rv[idx - 4 : idx + 1]) / 5.0
    rv_m = sum(rv[idx - 21 : idx + 1]) / 22.0
    rv_neg = rv_d if rets[idx] < 0.0 else 0.0
    return [1.0, math.sqrt(rv_d), math.sqrt(rv_w), math.sqrt(rv_m), math.sqrt(rv_neg)]


def walkforward_conformal_risk_cone(
    bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    min_train: int = 60,
    calib_window: int = 120,
    implied_vol_ann_pct: float | None = None,
) -> dict[str, Any]:
    """Fit PIT GJR-HAR volatility + adaptive conformal quantiles and score live accuracy via CRPS.

    Strictly point-in-time: at index `t`, the model uses ONLY observations `<= t` and evaluates
    against realized cumulative log-return from `t` to `t + horizon`.
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    rv, rets = rogers_satchell_daily_var(bars)
    n = len(rv)
    start_idx = max(22, min_train)
    if n <= start_idx + horizon + 10:
        raise ValueError(f"Insufficient history ({n} returns) for horizon={horizon} risk cone")

    # Precompute realized h-day log returns and realized h-day volatility (sqrt sum of daily RV)
    h_rets: list[float | None] = [None] * n
    h_vols: list[float | None] = [None] * n
    for t in range(n - horizon):
        h_rets[t] = sum(rets[t + 1 : t + 1 + horizon])
        h_vols[t] = math.sqrt(max(1e-8, sum(rv[t + 1 : t + 1 + horizon])))

    realized_residuals: list[float] = []
    # Strictly causal maturity queue: (settle_idx, std_residual, in_80_band_or_none)
    # A forecast issued at `u` for horizon `h` matures ONLY at `settle_idx = u + h <= t`.
    pending_maturity: list[tuple[int, float, bool | None]] = []
    aci_scale = 1.0
    crps_model_list: list[float] = []
    crps_bench_list: list[float] = []
    cov80_hits = 0
    cov90_hits = 0
    eval_count = 0
    latest_base_sigma = 0.0
    latest_sigma_hat = 0.0
    latest_weights: list[float] | None = None

    for t in range(start_idx, n):
        # 1. Flush ONLY observations whose full `horizon`-session outcome finished on or before `t`.
        if pending_maturity:
            still_pending: list[tuple[int, float, bool | None]] = []
            for settle_idx, z_val, hit80 in pending_maturity:
                if settle_idx <= t:
                    realized_residuals.append(z_val)
                    if hit80 is not None:
                        # Gibbs-Candes (2021) Adaptive Conformal Inference update (target 80% -> alpha=0.20)
                        miss = 0.0 if hit80 else 1.0
                        aci_scale = max(0.65, min(1.85, aci_scale * math.exp(0.06 * (miss - 0.20))))
                else:
                    still_pending.append((settle_idx, z_val, hit80))
            pending_maturity = still_pending

        # 2. Strictly PIT training pairs: target window must finish on or before `t` (u + horizon <= t).
        train_end = t - horizon
        if train_end - 22 < 25:
            continue
        if latest_weights is None or (t - start_idx) % 5 == 0 or t == n - 1:
            x_train = [_har_features(rv, rets, u) for u in range(22, train_end + 1)]
            y_train = [float(h_vols[u]) for u in range(22, train_end + 1)]
            latest_weights = fit_ridge(x_train, y_train, alpha=0.5, penalize_intercept=False)

        feats = _har_features(rv, rets, t)
        pred_vol = sum(w * x for w, x in zip(latest_weights, feats))
        trailing_h_vol = math.sqrt(max(1e-8, horizon * (sum(rv[t - 21 : t + 1]) / 22.0)))
        sigma_hat = max(0.25 * trailing_h_vol, min(3.0 * trailing_h_vol, pred_vol))

        latest_base_sigma = sigma_hat
        # Optional live implied-vol anchor blend on final bar (e.g. VIX / VHSI)
        if t == n - 1 and implied_vol_ann_pct is not None and implied_vol_ann_pct > 0:
            iv_h = (implied_vol_ann_pct / 100.0) * math.sqrt(horizon / 252.0)
            sigma_hat = 0.70 * sigma_hat + 0.30 * iv_h
        latest_sigma_hat = sigma_hat

        # 3. Evaluate strictly out-of-sample when >= 15 fully-matured residuals exist
        if t < n - horizon:
            realized_r = float(h_rets[t])
            hit80_flag: bool | None = None
            if len(realized_residuals) >= 15:
                window_z = sorted(realized_residuals[-calib_window:])
                q_z, _ = _blended_conformal_quantiles(window_z, horizon=horizon, aci_scale=aci_scale)
                q_map = {q: q_z[q] * sigma_hat for q in QUANTILE_LEVELS}
                crps_m = crps_from_quantiles(realized_r, q_map)
                past_20 = rets[max(0, t - 19) : t + 1]
                mu_20 = sum(past_20) / len(past_20)
                sd_20 = math.sqrt(
                    max(1e-8, sum((r - mu_20) ** 2 for r in past_20) / max(1, len(past_20) - 1))
                )
                crps_b = gaussian_quantile_score(realized_r, 0.0, sd_20 * math.sqrt(horizon))
                crps_model_list.append(crps_m)
                crps_bench_list.append(crps_b)
                hit80_flag = q_map[0.10] <= realized_r <= q_map[0.90]
                if hit80_flag:
                    cov80_hits += 1
                if q_map[0.05] <= realized_r <= q_map[0.95]:
                    cov90_hits += 1
                eval_count += 1
            # Queue residual for release ONLY at `t + horizon` (zero multi-step overlap leak!)
            if sigma_hat > 1e-8:
                pending_maturity.append((t + horizon, realized_r / sigma_hat, hit80_flag))

    # Final live conformal risk cone using ONLY fully-matured residuals as of final bar
    calib_z = sorted(realized_residuals[-calib_window:])
    live_qz, cvar05_z = _blended_conformal_quantiles(calib_z, horizon=horizon, aci_scale=aci_scale)
    live_quantiles_pct = {
        f"p{int(q * 100):02d}": round((math.exp(live_qz[q] * latest_sigma_hat) - 1.0) * 100.0, 3)
        for q in QUANTILE_LEVELS
    }
    cvar05_pct = round((math.exp(cvar05_z * latest_sigma_hat) - 1.0) * 100.0, 3)

    overlay = None
    if implied_vol_ann_pct is not None and implied_vol_ann_pct > 0:
        overlay = {
            "method": "live-vol-blend-30-v1",
            "implied_vol_ann_pct": implied_vol_ann_pct,
            "weight": 0.30,
            "base_cone_return_pct": {
                f"p{int(q * 100):02d}": round(math.expm1(z * latest_base_sigma) * 100.0, 3)
                for q, z in live_qz.items()
            },
            "horizon_sessions": horizon,
            "samples": 0,
            "score": None,
            "status": "unvalidated",
        }
    non_overlap_blocks = eval_count // horizon
    dm = None
    if eval_count:
        model_loss = sum(crps_model_list) / eval_count
        benchmark_loss = sum(crps_bench_list) / eval_count
        if eval_count >= 5 and non_overlap_blocks >= 4:
            dm = diebold_mariano(crps_model_list, crps_bench_list, horizon=horizon)
        else:
            dm = {
                "n": eval_count,
                "skill_pct": round(100 * (1 - model_loss / benchmark_loss), 3) if benchmark_loss else None,
                "dm_t_stat": None,
                "p_value": None,
                "non_overlapping_eval_blocks": non_overlap_blocks,
                "suppression_reason": "少于四个完整的不重叠评估窗口，或少于五个已评分起点",
            }

    return {
        "as_of_date": str(bars[-1][0]),
        "base_forecast_ann_vol_pct": round(latest_base_sigma * math.sqrt(252.0 / horizon) * 100.0, 2),
        "live_overlay": overlay,
        "horizon_sessions": horizon,
        "forecast_h_vol_pct": round(latest_sigma_hat * 100.0, 3),
        "forecast_ann_vol_pct": round(latest_sigma_hat * math.sqrt(252.0 / horizon) * 100.0, 2),
        "cone_return_pct": live_quantiles_pct,
        "cvar_05_pct": cvar05_pct,
        "evaluation": {
            "method": QUANTILE_SCORE_VERSION,
            "forecast": "price_only",
            "benchmark": "zero_drift_trailing_20_return_vol",
            "samples": eval_count,
            "mean_crps_model": round(sum(crps_model_list) / eval_count, 6) if eval_count else None,
            "mean_crps_bench": round(sum(crps_bench_list) / eval_count, 6) if eval_count else None,
            "coverage_80_pct": round(100.0 * cov80_hits / eval_count, 2) if eval_count else None,
            "coverage_90_pct": round(100.0 * cov90_hits / eval_count, 2) if eval_count else None,
            "diebold_mariano": dm,
        },
    }

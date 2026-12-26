"""Short-term Risk Distribution Cones: 4-Tier Ladder, Uniform Variance, DtACI & VIX Log-OU.

Phase P2 upgrades:
  1. Uniform Variance Operator: upfront contiguous flat-bar inspection eliminates the
     2.3x-3.1x flat-bar/OHLC Jensen step-jump. Spans with ANY flat bar (`H == L == C`)
     use 100% uniform close-to-close EWMA variance (`EWMA_5`, `EWMA_22`, `EWMA_94`)
     before taking `log(...)`; verified 100%-true-OHLC spans (`flats == 0`) use
     rolling Yang-Zhang (2000) variance.
  2. 4-Tier Graceful Sample Fallback Ladder:
       - Tier 1 (`N >= 500` and `N_eff >= 20`): Standardized Log-HAR-EWMA(+PIT IV)
         via `IncrementalGramRidge` (O(T p^2)) + Zero-Median Symmetric DtACI
         (Gibbs & Candes 2024 fixed-share exponential weights, sigma_mix = 0.05 / h).
         NEVER blends an unvalidated last-bar 0.30 * IV overlay.
       - Tier 2 (`120 <= N < 500`, or `N >= 500` with `N_eff < 20`): Zero-parameter
         RiskMetrics EWMA(lambda=0.94) + Zero-Median Symmetric Conformal shrunk to
         unit-variance t_6 prior (`w_emp = N_eff / (N_eff + 4)`), with adaptive
         conformal disabled whenever `N_eff < 15`.
       - Tier 3 (`30 <= N < 120`): Prior-shrunk variance
         `sigma^2 = N/(N+60) * sigma^2_EWMA + 60/(N+60) * sigma^2_prior` + pure t_6
         quantiles (`cone_tier = "prior_shrunk_short_history"`, DM/CRPS suppressed).
       - Tier 4 (`N < 30`): Graceful refusal (`cone_tier = "insufficient_history"`,
         `cone = None`, no crash) via `build_risk_cone`.
  3. Zero-Median Symmetry (`p50 = 0.0`): pins `center = 0.0` and calibrates symmetric
     conformal scores `|r_h| / sigma_hat_h`.
  4. Independent VIX Log-OU + Positive Vol-of-Vol Leverage (+35.6%) + VIX3M Term Carry
     (`build_vix_risk_cone`).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math
from typing import Any, Mapping, Sequence

if "." in __package__:
    from ..gir_core.calendars import MAINLAND_CASH_CLOSURES
    from ..providers import hk_cash_calendar, us_cash_calendar
    from ..quote_sessions import CLOSED_SESSION_TYPES, _session_types, closing_quote_available
else:  # pragma: no cover - the command-line import from scripts/
    from gir_core.calendars import MAINLAND_CASH_CLOSURES
    from providers import hk_cash_calendar, us_cash_calendar
    from quote_sessions import CLOSED_SESSION_TYPES, _session_types, closing_quote_available

from .multifactor_ridge import IncrementalGramRidge
from .scoring import (
    QUANTILE_LEVELS,
    QUANTILE_SCORE_VERSION,
    crps_from_quantiles,
    diebold_mariano,
    gaussian_quantile_score,
    pit_cdf_from_quantiles,
)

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

# Gibbs & Candes (2024) DtACI base step-size experts (scaled by 1/h for horizon h).
_DTACI_BASE_GAMMAS: tuple[float, ...] = (0.005, 0.015, 0.04, 0.08, 0.16)
_DTACI_LOG_MIN: float = math.log(0.65)
_DTACI_LOG_MAX: float = math.log(1.85)
_DTACI_ALPHA_TARGET: float = 0.20  # 80% central coverage target
_DTACI_ETA: float = 1.50

# Empirical VIX Log-OU positive vol-of-vol leverage coefficient (+35.6% asymmetry).
_VIX_POS_VOV_LEVERAGE: float = 0.356
_VIX_NEG_VOV_DAMPING: float = 0.12
_VIX_KAPPA_PRIOR: float = 0.035  # ~20 trading-day half-life prior

# Residual winsorization and log-return expm1 safety bounds (prevent overflow after suspension streaks).
_Z_WINSOR_LIMIT: float = 10.0
_EXPM1_ARG_MIN: float = -20.0
_EXPM1_ARG_MAX: float = 5.0

# Canonical live factor-to-cone shrinkage constants (shared across all valuation engines).
CANONICAL_DRIFT_SHRINK_20D: float = 0.35
CANONICAL_VOL_SHRINK: float = 0.60

# Supported PIT Implied Volatility benchmarks for VRP conditioning.
SUPPORTED_VRP_IV_SYMBOLS: tuple[str, ...] = ("VIX", "VIX3M", "GVZ", "OVX", "VHSI")
_VRP_PRIOR_RATIO: dict[str, float] = {
    "VIX": 1.15,
    "VHSI": 1.15,
    "GVZ": 1.10,
    "OVX": 1.12,
}
_EVENT_TIER1_KEYWORDS: tuple[str, ...] = (
    "FOMC",
    "FED RATE",
    "FEDERAL RESERVE",
    "CPI",
    "NFP",
    "NONFARM",
    "NON-FARM",
    "美联储",
    "议息",
    "利率决议",
    "非农",
)
_EVENT_TIER1B_KEYWORDS: tuple[str, ...] = (
    "PBOC",
    "LPR",
    "MLF",
    "EARNINGS",
    "央行",
    "降准",
    "降息",
    "政治局",
    "财报",
    "季报",
    "年报",
    "业绩",
)
_EVENT_TIER2_KEYWORDS: tuple[str, ...] = ("ECB", "BOJ", "PCE", "GDP", "PMI")
_EVENT_IGNORED_STATUSES: frozenset[str] = frozenset({"unverified", "rumor", "cancelled", "rejected", "invalid"})


def _parse_iso_day(val: Any) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 10:
            try:
                return date.fromisoformat(s[:10])
            except ValueError:
                return None
    return None


def _parse_iso_dt_opt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val
    if isinstance(val, str):
        s = val.strip()
        if len(s) > 10:
            try:
                return datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                return None
    return None


def _extract_dated_positive_series(
    series: Any,
    cutoff_day: date,
    *,
    allow_ohlc_rv: bool = False,
) -> list[tuple[date, float]]:
    """Extract strictly causal `(date, value)` pairs with `date <= cutoff_day` and finite `value > 0`."""
    if series is None:
        return []
    raw_by_day: dict[date, float] = {}
    ohlc_closes: dict[date, float] = {}
    is_ohlc = False

    if isinstance(series, Mapping):
        for k, v in series.items():
            d = _parse_iso_day(k)
            if d is None or d > cutoff_day or isinstance(v, bool):
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv) and fv > 0.0:
                raw_by_day[d] = fv
    elif isinstance(series, Sequence) and not isinstance(series, (str, bytes)):
        for row in series:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            d = _parse_iso_day(row[0])
            if d is None or d > cutoff_day:
                continue
            val_idx = 4 if len(row) >= 5 else 1
            raw_v = row[val_idx]
            if isinstance(raw_v, bool):
                continue
            try:
                fv = float(raw_v)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(fv) or fv <= 0.0:
                continue
            if len(row) >= 5 and allow_ohlc_rv:
                is_ohlc = True
                ohlc_closes[d] = fv
            else:
                raw_by_day[d] = fv
    else:
        return []

    if is_ohlc and ohlc_closes:
        ordered = sorted(ohlc_closes.items())
        if len(ordered) < 21:
            return []
        rv_out: list[tuple[date, float]] = []
        log_rets: list[float] = []
        for i in range(1, len(ordered)):
            log_rets.append(math.log(ordered[i][1] / ordered[i - 1][1]))
            if len(log_rets) >= 20:
                win = log_rets[-20:]
                mu = sum(win) / 20.0
                var = sum((r - mu) ** 2 for r in win) / 19.0
                rv_ann = math.sqrt(max(var, 1e-10) * 252.0) * 100.0
                if math.isfinite(rv_ann) and rv_ann > 0.0:
                    rv_out.append((ordered[i][0], rv_ann))
        return rv_out

    return sorted(raw_by_day.items())


def _advance_weekdays(start: date, sessions: int) -> date:
    """Advance `start` forward by `sessions` Mon-Fri trading weekdays."""
    cur = start
    remaining = sessions
    while remaining > 0:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            remaining -= 1
    return cur


def compute_pit_vrp_vol_adjustment(
    iv_series: Any,
    rv_series: Any,
    *,
    as_of_date: date | datetime | str,
    term_iv_series: Any = None,
    instrument: str | None = None,
) -> float:
    """Strictly causal PIT Implied Volatility / Variance Risk Premium (VRP) vol multiplier.

    Supports `VIX`/`VIX3M`, `GVZ`, `OVX`, and `VHSI`. Strictly filters all inputs to
    `date <= as_of_date`, returns neutral `1.0` whenever genuine IV or RV is absent or
    stale (`abs((iv_last_day - rv_last_day).days) > 10`), harmonizes decimal-vs-pct
    RV/IV scale cleanly, and clamps defensively to `[0.75, 1.55]`.
    """
    cutoff = _parse_iso_day(as_of_date)
    if cutoff is None:
        return 1.0
    iv_pts = _extract_dated_positive_series(iv_series, cutoff, allow_ohlc_rv=False)
    rv_pts = _extract_dated_positive_series(rv_series, cutoff, allow_ohlc_rv=True)
    if not iv_pts or not rv_pts:
        return 1.0

    iv_last_day, iv_now = iv_pts[-1]
    rv_last_day, rv_now = rv_pts[-1]
    if abs((iv_last_day - rv_last_day).days) > 10:
        return 1.0
    if rv_now <= 1e-8 or not (math.isfinite(iv_now) and math.isfinite(rv_now)):
        return 1.0

    # Harmonize decimal annualized vol (e.g. 0.16) vs percentage-point vol (e.g. 16.0).
    iv_med = _empirical_quantile(sorted(v for _, v in iv_pts), 0.50)
    rv_med = _empirical_quantile(sorted(v for _, v in rv_pts), 0.50)
    if iv_med >= 3.0 and rv_med <= 2.0 and (iv_med / max(rv_med, 1e-8)) >= 10.0:
        rv_pts = [(d, v * 100.0) for d, v in rv_pts]
        rv_now = rv_pts[-1][1]
    elif rv_med >= 3.0 and iv_med <= 2.0 and (rv_med / max(iv_med, 1e-8)) >= 10.0:
        iv_pts = [(d, v * 100.0) for d, v in iv_pts]
        iv_now = iv_pts[-1][1]

    iv_map = dict(iv_pts)
    rv_map = dict(rv_pts)
    common_days = sorted(set(iv_map.keys()) & set(rv_map.keys()))
    if len(common_days) >= 10:
        hist_ratios = sorted(iv_map[d] / rv_map[d] for d in common_days if rv_map[d] > 1e-8)
        expected_vrp = max(0.85, min(1.60, _empirical_quantile(hist_ratios, 0.50)))
    else:
        sym = str(instrument or "").strip().upper()
        expected_vrp = _VRP_PRIOR_RATIO.get(sym, 1.15)

    debiased_ratio = (iv_now / rv_now) / expected_vrp
    base_mult = 1.0 + 0.40 * (debiased_ratio - 1.0)

    term_mult = 1.0
    if term_iv_series is not None:
        term_pts = _extract_dated_positive_series(term_iv_series, cutoff, allow_ohlc_rv=False)
        if term_pts and abs((iv_last_day - term_pts[-1][0]).days) <= 10 and term_pts[-1][1] > 1e-8:
            term_now = term_pts[-1][1]
            if iv_now >= 3.0 and term_now <= 2.0 and (iv_now / term_now) >= 10.0:
                term_now *= 100.0
            term_ratio = iv_now / term_now
            term_mult = max(0.88, min(1.25, 1.0 + 0.45 * (term_ratio - 0.94)))

    return round(max(0.75, min(1.55, base_mult * term_mult)), 4)


def scheduled_event_variance_multiplier(
    as_of_date: date | datetime | str,
    horizon: int,
    policy_calendar_events: Any,
) -> float:
    """Scale horizon variance smoothly for verified upcoming scheduled macro/earnings events.

    Counts ONLY events strictly inside `(as_of_date, advance_weekdays(as_of_date, horizon)]`
    whose `known_at` (or `known_at_cst`/`published_at`/`announced_at`) timestamp is verified
    `<= as_of_date` (failing closed if `as_of_date` is timezone-aware and `known_at` is a
    naive ISO datetime). Capped defensively in `[1.0, 1.45]`.
    """
    cutoff_day = _parse_iso_day(as_of_date)
    if cutoff_day is None or not isinstance(horizon, int) or isinstance(horizon, bool) or horizon < 1:
        return 1.0
    cutoff_dt = _parse_iso_dt_opt(as_of_date)

    if isinstance(policy_calendar_events, Mapping):
        raw_events = policy_calendar_events.get("events") or policy_calendar_events.get("event_records") or ()
    elif isinstance(policy_calendar_events, Sequence) and not isinstance(policy_calendar_events, (str, bytes)):
        raw_events = policy_calendar_events
    else:
        return 1.0

    end_day = _advance_weekdays(cutoff_day, horizon)
    seen_keys: set[tuple[date, str]] = set()
    total_jump_days = 0.0

    for ev in raw_events:
        if not isinstance(ev, Mapping):
            continue
        status = str(ev.get("status") or "").strip().lower()
        if status in _EVENT_IGNORED_STATUSES:
            continue
        ev_day = _parse_iso_day(ev.get("date_cst") or ev.get("event_date") or ev.get("date"))
        if ev_day is None or not (cutoff_day < ev_day <= end_day):
            continue

        # Strict PIT causality check: event schedule must be known on or before as_of_date.
        raw_known = (
            ev.get("known_at")
            or ev.get("known_at_cst")
            or ev.get("published_at")
            or ev.get("announced_at")
        )
        known_day = _parse_iso_day(raw_known)
        if known_day is None:
            continue
        raw_known_str = raw_known.strip() if isinstance(raw_known, str) else ""
        has_time_component = isinstance(raw_known, datetime) or (
            len(raw_known_str) > 10 and ("T" in raw_known_str or "t" in raw_known_str or " " in raw_known_str)
        )
        known_dt = _parse_iso_dt_opt(raw_known)
        if has_time_component and known_dt is None:
            continue
        if cutoff_dt is not None and cutoff_dt.tzinfo is not None:
            if known_dt is not None:
                if known_dt.tzinfo is None:
                    continue
                if known_dt > cutoff_dt:
                    continue
            elif known_day > cutoff_day:
                continue
        elif cutoff_dt is not None and known_dt is not None and known_dt.tzinfo is None:
            if known_dt > cutoff_dt:
                continue
        elif known_day > cutoff_day:
            continue

        hay = " ".join(
            str(ev.get(k) or "")
            for k in ("event_type", "category", "title", "name", "event_id")
        ).upper()
        tier = str(ev.get("impact_tier") or "").strip().upper()
        if any(kw in hay for kw in _EVENT_TIER1_KEYWORDS):
            share, tag = 0.65, "tier1_macro"
        elif any(kw in hay for kw in _EVENT_TIER1B_KEYWORDS):
            share, tag = 0.50, "tier1b_policy_earnings"
        elif tier in ("P0", "P1") or any(kw in hay for kw in _EVENT_TIER2_KEYWORDS):
            share, tag = 0.35, "tier2_macro"
        else:
            continue

        dedup_key = (ev_day, str(ev.get("event_id") or f"{tag}:{hay[:32]}"))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        total_jump_days += share

    raw_mult = 1.0 + total_jump_days / float(horizon)
    return round(max(1.0, min(1.45, raw_mult)), 4)


def ridge_vol_conditioning(
    axis_history: Sequence[Any],
    rv_targets: Sequence[Any],
    current_axes: Any,
    *,
    ridge_lambda: float = 5.0,
) -> float:
    """Strictly causal 5-axis Ridge volatility multiplier conditioning (`t < now` only).

    Fits an intercept + L2-regularized log-volatility regression on `(axis_history, rv_targets)`,
    returning neutral `1.0` when fewer than 30 valid samples exist. Clamped to `[0.75, 1.50]`.
    """
    if not axis_history or not rv_targets or len(axis_history) != len(rv_targets) or current_axes is None:
        return 1.0
    lam = float(ridge_lambda) if (isinstance(ridge_lambda, (int, float)) and not isinstance(ridge_lambda, bool) and math.isfinite(float(ridge_lambda)) and float(ridge_lambda) > 0.0) else 5.0

    # Determine consistent feature extraction mode (dict keys vs fixed-length sequence).
    if isinstance(current_axes, Mapping):
        key_set: set[str] = set()
        for row in axis_history:
            if isinstance(row, Mapping):
                key_set.update(str(k) for k in row.keys())
        keys = sorted(k for k in key_set if k in current_axes)
        if not keys:
            return 1.0

        def _extract_vec(obj: Any) -> list[float | None] | None:
            if not isinstance(obj, Mapping):
                return None
            vec: list[float | None] = []
            for k in keys:
                v = obj.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                    vec.append(float(v))
                else:
                    vec.append(None)
            return vec
    elif isinstance(current_axes, Sequence) and not isinstance(current_axes, (str, bytes)):
        p_dim = len(current_axes)
        if p_dim == 0:
            return 1.0

        def _extract_vec(obj: Any) -> list[float | None] | None:
            if not isinstance(obj, Sequence) or isinstance(obj, (str, bytes)) or len(obj) != p_dim:
                return None
            vec: list[float | None] = []
            for v in obj:
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                    vec.append(float(v))
                else:
                    vec.append(None)
            return vec
    else:
        return 1.0

    cur_raw = _extract_vec(current_axes)
    if cur_raw is None or not any(v is not None for v in cur_raw):
        return 1.0
    p = len(cur_raw)

    rows_x: list[list[float | None]] = []
    rows_y: list[float] = []
    for x_obj, y_raw in zip(axis_history, rv_targets):
        if isinstance(y_raw, bool) or not isinstance(y_raw, (int, float)):
            continue
        yf = float(y_raw)
        if not math.isfinite(yf) or yf <= 0.0:
            continue
        vec = _extract_vec(x_obj)
        if vec is None or not any(v is not None for v in vec):
            continue
        rows_x.append(vec)
        rows_y.append(math.log(yf))

    n_valid = len(rows_y)
    if n_valid < 30:
        return 1.0

    mean_y = sum(rows_y) / float(n_valid)
    means: list[float] = []
    stds: list[float] = []
    for j in range(p):
        col = [r[j] for r in rows_x if r[j] is not None]
        if len(col) < 5:
            means.append(0.0)
            stds.append(1.0)
            continue
        mj = sum(col) / float(len(col))
        vj = sum((v - mj) ** 2 for v in col) / max(1, len(col) - 1)
        means.append(mj)
        stds.append(math.sqrt(vj) if vj > 1e-12 else 1.0)

    gram = IncrementalGramRidge(1 + p, alpha=lam, penalize_intercept=False, track_history=False)
    for vec, log_rv in zip(rows_x, rows_y):
        feats = [1.0]
        for j in range(p):
            v = vec[j]
            feats.append(max(-4.0, min(4.0, (v - means[j]) / stds[j])) if v is not None else 0.0)
        gram.add(feats, log_rv - mean_y)

    weights = gram.solve()
    cur_feats = [1.0]
    for j in range(p):
        v = cur_raw[j]
        cur_feats.append(max(-4.0, min(4.0, (v - means[j]) / stds[j])) if v is not None else 0.0)
    delta_log = sum(w * x for w, x in zip(weights, cur_feats))
    if not math.isfinite(delta_log):
        return 1.0
    mult = math.exp(max(-2.0, min(2.0, delta_log)))
    return round(max(0.75, min(1.50, mult)), 4)


def _normalize_bar_row(row: Any) -> tuple[date, list[Any]] | None:
    if not isinstance(row, (list, tuple)) or len(row) < 2:
        return None
    d = _parse_iso_day(row[0])
    if d is None:
        return None
    if len(row) >= 5:
        if any(isinstance(v, bool) for v in row[1:5]):
            return None
        try:
            o, h, low, c = (float(v) for v in row[1:5])
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(p) and p > 0.0 for p in (o, h, low, c)):
            return None
        if h < max(o, c) or low > min(o, c):
            return None
        vol = row[5] if len(row) >= 6 else 0
        return d, [d.isoformat(), o, h, low, c, vol]
    if isinstance(row[1], bool):
        return None
    try:
        c = float(row[1])
    except (TypeError, ValueError):
        return None
    if not math.isfinite(c) or c <= 0.0:
        return None
    return d, [d.isoformat(), c, c, c, c, 0]


def stitch_long_history_bars(
    primary_bars: Sequence[Sequence[Any]] | None,
    supplemental_bars: Sequence[Sequence[Any]] | None,
    *,
    min_target_bars: int = 600,
) -> list[list[Any]]:
    """Deterministic causal bar stitcher prepending earlier history without cliffs or lookahead.

    Aligns overlapping dates at the stitch boundary:
      - Applies exact median overlap ratio `med_ratio` backward-scaling to supplemental OHLC
        prices so no artificial return jump occurs at the stitch boundary, while rejecting
        overlap scale ratios outside `[0.05, 20.0]` or high dispersion (`max/min > 1.05`).
      - Never alters `primary_bars` and never appends supplemental dates on or after `primary_bars[0]`.
    """
    p_map: dict[date, list[Any]] = {}
    for row in primary_bars or ():
        norm = _normalize_bar_row(row)
        if norm is not None:
            p_map[norm[0]] = norm[1]
    p_dates = sorted(p_map.keys())
    primary_out = [p_map[d] for d in p_dates]

    if not p_dates:
        s_only: dict[date, list[Any]] = {}
        for row in supplemental_bars or ():
            norm = _normalize_bar_row(row)
            if norm is not None:
                s_only[norm[0]] = norm[1]
        return [s_only[d] for d in sorted(s_only.keys())]

    if len(primary_out) >= max(0, int(min_target_bars)) or not supplemental_bars:
        return primary_out

    s_map: dict[date, list[Any]] = {}
    for row in supplemental_bars:
        norm = _normalize_bar_row(row)
        if norm is not None:
            s_map[norm[0]] = norm[1]
    if not s_map:
        return primary_out

    first_p = p_dates[0]
    earlier_s_dates = sorted(d for d in s_map.keys() if d < first_p)
    if not earlier_s_dates:
        return primary_out

    common = sorted(set(p_map.keys()) & set(s_map.keys()))
    adj_ratio = 1.0
    if common:
        # Use earliest overlap window right at the stitch boundary (strictly causal).
        probe = common[: min(5, len(common))]
        ratios = [float(p_map[d][4]) / float(s_map[d][4]) for d in probe]
        if min(ratios) <= 0.0 or (max(ratios) / min(ratios)) > 1.05:
            # Inconsistent scale across overlap dates -> mismatched instruments; fail closed.
            return primary_out
        med_ratio = _empirical_quantile(sorted(ratios), 0.50)
        if not (0.05 <= med_ratio <= 20.0):
            return primary_out
        adj_ratio = med_ratio
    else:
        last_s = earlier_s_dates[-1]
        if (first_p - last_s).days > 10:
            return primary_out
        raw_ratio = float(p_map[first_p][1]) / float(s_map[last_s][4])
        if not (0.95 <= raw_ratio <= 1.05):
            return primary_out
        adj_ratio = 1.0

    prepended: list[list[Any]] = []
    for d in earlier_s_dates:
        row = s_map[d]
        if abs(adj_ratio - 1.0) <= 1e-12:
            prepended.append(list(row))
        else:
            o = float(row[1]) * adj_ratio
            h = float(row[2]) * adj_ratio
            low = float(row[3]) * adj_ratio
            c = float(row[4]) * adj_ratio
            h = max(h, o, c)
            low = min(low, o, c)
            prepended.append([row[0], o, h, low, c, row[5]])

    return prepended + primary_out


def _winsorize_z(z: float) -> float:
    """Winsorize standardized residual to [-10, 10], returning 0.0 on non-finite values."""
    if not math.isfinite(z):
        return 0.0
    return max(-_Z_WINSOR_LIMIT, min(_Z_WINSOR_LIMIT, float(z)))


def _clamped_expm1_pct(log_ret: float) -> float:
    """Safely convert log return to percentage return with expm1 argument clamped to [-20.0, 5.0]."""
    if not math.isfinite(log_ret):
        return 0.0
    arg = max(_EXPM1_ARG_MIN, min(_EXPM1_ARG_MAX, float(log_ret)))
    return round(math.expm1(arg) * 100.0, 3)


def apply_factor_to_cone(
    base_cone: dict[str, Any] | None,
    *,
    horizon: int,
    drift_pct: float,
    vol_mult: float,
    tail_skew: float,
    direction_mode: str = "vol_only",
    drift_shrink: float = CANONICAL_DRIFT_SHRINK_20D,
    vol_shrink: float = CANONICAL_VOL_SHRINK,
    scale_mult: float = 1.0,
    upside_cap_scale: float = 1.0,
    downside_scale_override: float = 1.0,
    cap_upside_drift_zero: bool = False,
    lo_scale_bounds: tuple[float, float] = (0.75, 1.85),
    hi_scale_bounds: tuple[float, float] = (0.75, 1.75),
    min_half_width: float = 0.2,
    min_one_sided_sigma: float = 0.35,
    source_note: str | None = None,
) -> dict[str, Any] | None:
    """Canonical shared helper applying causal factor adjustments to a conformal risk cone.

    Fail-closed directional lock: enforces `eff_drift = 0.0` at ALL horizons unless
    `direction_mode == "promoted_directional"` (default `"vol_only"`), and universally
    enforces zero 5-day directional alpha (`horizon <= 5 -> eff_drift = 0.0`) while
    preserving monotone quantile ordering (`cvar05 <= p05 <= p10 <= p25 <= p50 <= p75 <= p90 <= p95`).
    """
    if not isinstance(base_cone, dict):
        return None
    cr = base_cone.get("cone_return_pct")
    if not isinstance(cr, dict):
        return None

    def _safe_float(val: Any, default: float) -> float:
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return float(val)
        return default

    h_int = int(horizon)
    sm = _safe_float(scale_mult, 1.0)
    med = _safe_float(cr.get("p50"), 0.0) * sm
    lo80 = _safe_float(cr.get("p10"), 0.0) * sm
    hi80 = _safe_float(cr.get("p90"), 0.0) * sm
    lo90 = _safe_float(cr.get("p05"), lo80) * sm
    hi90 = _safe_float(cr.get("p95"), hi80) * sm
    p25 = _safe_float(cr.get("p25"), 0.5 * (lo80 + med)) * sm
    p75 = _safe_float(cr.get("p75"), 0.5 * (med + hi80)) * sm
    cvar05 = _safe_float(base_cone.get("cvar_05_pct"), lo90) * sm

    ev = base_cone.get("evaluation") or {}
    dm = ev.get("diebold_mariano") or {}

    d_in = _safe_float(drift_pct, 0.0)
    v_in = _safe_float(vol_mult, 1.0)
    s_in = _safe_float(tail_skew, 0.0)
    d_sh = _safe_float(drift_shrink, CANONICAL_DRIFT_SHRINK_20D)
    v_sh = _safe_float(vol_shrink, CANONICAL_VOL_SHRINK)

    # Fail-closed directional lock: ZERO drift at all horizons unless explicitly promoted_directional
    # (and ALWAYS zero at horizon <= 5).
    eff_mode = str(direction_mode or "vol_only").strip().lower()
    eff_drift = (d_in * d_sh) if (eff_mode == "promoted_directional" and h_int > 5) else 0.0
    if cap_upside_drift_zero and eff_drift > 0.0:
        eff_drift = 0.0

    eff_vol_mult = 1.0 + (v_in - 1.0) * v_sh
    eff_skew = s_in * v_sh

    lo_min, lo_max = lo_scale_bounds
    hi_min, hi_max = hi_scale_bounds
    lo_scale = max(lo_min, min(lo_max, eff_vol_mult * (1.0 - 0.55 * eff_skew) * _safe_float(downside_scale_override, 1.0)))
    hi_scale = max(hi_min, min(hi_max, eff_vol_mult * (1.0 + 0.40 * eff_skew) * _safe_float(upside_cap_scale, 1.0)))

    hw_floor = max(1e-4, _safe_float(min_half_width, 0.2))
    w_lo25 = max(0.5 * hw_floor, med - p25)
    w_hi75 = max(0.5 * hw_floor, p75 - med)
    w_lo80 = max(hw_floor, w_lo25, med - lo80)
    w_hi80 = max(hw_floor, w_hi75, hi80 - med)
    w_lo90 = max(w_lo80, med - lo90)
    w_hi90 = max(w_hi80, hi90 - med)
    w_cvar = max(w_lo90, med - cvar05)

    adj_med = med + eff_drift
    adj_p25 = adj_med - w_lo25 * lo_scale
    adj_p75 = adj_med + w_hi75 * hi_scale
    adj_lo80 = min(adj_p25, adj_med - w_lo80 * lo_scale)
    adj_hi80 = max(adj_p75, adj_med + w_hi80 * hi_scale)
    adj_lo90 = min(adj_lo80, adj_med - w_lo90 * lo_scale)
    adj_hi90 = max(adj_hi80, adj_med + w_hi90 * hi_scale)
    adj_cvar05 = min(adj_lo90, adj_med - w_cvar * lo_scale)

    one_sided_sig = (w_lo80 * lo_scale / 1.2816) if adj_med >= 0.0 else (w_hi80 * hi_scale / 1.2816)
    one_sided_sig = max(_safe_float(min_one_sided_sigma, 0.35), one_sided_sig)
    p_up = 0.5 * (1.0 + math.erf(adj_med / (one_sided_sig * math.sqrt(2.0))))
    p_up = max(0.05, min(0.95, p_up))

    out: dict[str, Any] = {
        "horizon": h_int,
        "price_only": {
            "p05_pct": round(lo90, 2),
            "p10_pct": round(lo80, 2),
            "p25_pct": round(p25, 2),
            "median_pct": round(med, 2),
            "p75_pct": round(p75, 2),
            "p90_pct": round(hi80, 2),
            "p95_pct": round(hi90, 2),
            "lo80_pct": round(lo80, 2),
            "hi80_pct": round(hi80, 2),
            "lo90_pct": round(lo90, 2),
            "hi90_pct": round(hi90, 2),
            "cvar_05_pct": round(cvar05, 2),
            "effective_blocks": ev.get("effective_blocks"),
            "crps_skill_pct": dm.get("skill_pct"),
            "cov80_pct": ev.get("coverage_80_pct"),
            "cov90_pct": ev.get("coverage_90_pct"),
            "dm_t_stat": dm.get("dm_t_stat"),
        },
        "factor_adjusted": {
            "p05_pct": round(adj_lo90, 2),
            "p10_pct": round(adj_lo80, 2),
            "p25_pct": round(adj_p25, 2),
            "median_pct": round(adj_med, 2),
            "p75_pct": round(adj_p75, 2),
            "p90_pct": round(adj_hi80, 2),
            "p95_pct": round(adj_hi90, 2),
            "lo80_pct": round(adj_lo80, 2),
            "hi80_pct": round(adj_hi80, 2),
            "lo90_pct": round(adj_lo90, 2),
            "hi90_pct": round(adj_hi90, 2),
            "cvar_05_pct": round(adj_cvar05, 2),
            "p_up_pct": round(p_up * 100.0, 1),
            "direction_mode": eff_mode,
            "eff_drift_pct": round(eff_drift, 2),
            "eff_vol_multiplier": round(eff_vol_mult, 3),
            "tail_skew": round(eff_skew, 3),
        },
    }
    if "bars_used" in base_cone:
        out["bars_used"] = base_cone.get("bars_used")
    if "uses_exog_rv" in base_cone:
        out["uses_exog_rv"] = base_cone.get("uses_exog_rv")
    if source_note is not None:
        out["source"] = source_note
    return out


class InsufficientSessionHistory(ValueError):
    """The latest uninterrupted run cannot support the requested model window."""


def cash_session_days(market, first, last, cutoff, overrides=None) -> list[str]:
    """Return proven completed cash sessions, reduced by any declared closures."""
    if market == "us-stock":
        days = us_cash_calendar.completed_sessions(first, last, cutoff)[0]
    elif market == "hk-stock":
        days = hk_cash_calendar.completed_sessions(first, last, cutoff)[0]
    elif market == "a-share":
        start, end = date.fromisoformat(first), date.fromisoformat(last)
        years = range(start.year, end.year + 1)
        if any(year not in MAINLAND_CASH_CLOSURES for year in years):
            raise ValueError("缺少覆盖该年份的沪深现金交易日历")
        closures = frozenset().union(*(MAINLAND_CASH_CLOSURES[year] for year in years))
        days = [
            day
            for offset in range((end - start).days + 1)
            if (day := (start + timedelta(days=offset)).isoformat()) not in closures
            and closing_quote_available(day, market, cutoff)
        ]
    else:
        raise ValueError("缺少风险锥挂牌交易市场")
    if overrides:
        days = [
            day
            for day in days
            if not (_session_types(day, market, overrides, published_calendars=False) & CLOSED_SESSION_TYPES)
        ]
    return days


def cash_risk_calculator(calculate, market, cutoff, overrides, max_bars):
    """Bind a market's risk wrapper to the same completed-session validation."""
    if cutoff is None:
        return calculate

    def validated(bars, **options):
        if not bars:
            return None
        window = bars[-max_bars:]
        try:
            sessions = cash_session_days(market, window[0][0], window[-1][0], cutoff, overrides)
        except (ValueError, TypeError, IndexError):
            return None
        return calculate(window, session_days=sessions, **options)

    return validated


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


def symmetric_conformal_quantiles(
    window_z: Sequence[float],
    *,
    horizon: int,
    aci_scale: float = 1.0,
) -> tuple[dict[float, float], float]:
    """Zero-median symmetric conformal quantiles calibrated on |z| = |r_h| / sigma_hat_h.

    Pins `center = 0.0` (`q_z[0.50] = 0.0`) to eliminate trailing-drift bias and shrinks
    empirical symmetric radii toward a unit-variance Student-t(df=6) prior using
    `w_emp = eff_blocks / (eff_blocks + 4.0)` where `eff_blocks = len(window_z) / horizon`.
    """
    scale = float(aci_scale)
    if not window_z:
        return (
            {q: _T6_UNIT_QUANTILES[q] * scale for q in QUANTILE_LEVELS},
            _T6_UNIT_CVAR05 * scale,
        )

    m = len(window_z)
    abs_sorted = sorted(abs(float(z)) for z in window_z)
    eff_blocks = m / max(1.0, float(horizon))
    w_emp = eff_blocks / (eff_blocks + 4.0)

    # Calibrate positive radii for upper quantiles (0.75, 0.90, 0.95) and mirror symmetrically.
    q_z: dict[float, float] = {0.50: 0.0}
    prev_radius = 0.0
    r_emp_90 = 0.0
    for q_hi in (0.75, 0.90, 0.95):
        central_cov = 2.0 * q_hi - 1.0  # 0.50, 0.80, 0.90
        finite_level = min(1.0, central_cov * (m + 1.0) / float(m))
        emp_rad = _empirical_quantile(abs_sorted, finite_level)
        if q_hi == 0.95:
            r_emp_90 = emp_rad
        prior_rad = _T6_UNIT_QUANTILES[q_hi]
        blended_rad = max(prev_radius, (w_emp * emp_rad + (1.0 - w_emp) * prior_rad) * scale)
        prev_radius = blended_rad
        q_z[q_hi] = blended_rad
        q_z[round(1.0 - q_hi, 2)] = -blended_rad

    # Symmetric 5% left-tail CVaR equals negative conditional mean of upper 10% of |z|.
    tail_abs = [s for s in abs_sorted if s >= r_emp_90]
    emp_cvar_rad = max(r_emp_90, sum(tail_abs) / len(tail_abs) if tail_abs else r_emp_90)
    cvar_rad = max(q_z[0.95], (w_emp * emp_cvar_rad + (1.0 - w_emp) * abs(_T6_UNIT_CVAR05)) * scale)
    cvar05_z = -cvar_rad
    return q_z, cvar05_z


def _weighted_empirical_quantile(values: Sequence[float], weights: Sequence[float], q: float) -> float:
    """Exact weighted empirical quantile on paired non-negative (values, weights)."""
    pairs = sorted(
        (float(v), max(0.0, float(w)))
        for v, w in zip(values, weights)
        if math.isfinite(float(v)) and math.isfinite(float(w)) and float(w) > 0.0
    )
    if not pairs:
        return 0.0
    if len(pairs) == 1:
        return pairs[0][0]
    total_w = sum(w for _, w in pairs)
    if total_w <= 0.0:
        return pairs[-1][0]
    target = max(0.0, min(1.0, float(q))) * total_w
    cum = 0.0
    prev_val = pairs[0][0]
    prev_cum = 0.0
    for val, w in pairs:
        cum += w
        if cum >= target:
            if cum <= prev_cum + 1e-15:
                return val
            frac = (target - prev_cum) / (cum - prev_cum)
            return prev_val + frac * (val - prev_val)
        prev_val = val
        prev_cum = cum
    return pairs[-1][0]


def regime_weighted_conformal_quantiles(
    window_z: Sequence[float],
    *,
    horizon: int,
    aci_scale: float = 1.0,
    vol_history: Sequence[float] | None = None,
    current_vol: float | None = None,
    decay: float = 0.985,
    vol_bandwidth: float = 0.50,
) -> tuple[dict[float, float], float]:
    """Regime-Weighted Zero-Median Symmetric Conformal Quantiles (RWC).

    Weights matured calibration residuals by exponential recency (`decay`) and causal
    log-volatility proximity (`exp(-0.5 * ((log(vol_i) - log(current_vol)) / bw)^2)`),
    using Kish effective sample size for finite-sample conformal and t_6 shrinkage.
    """
    scale = float(aci_scale)
    if not window_z:
        return (
            {q: _T6_UNIT_QUANTILES[q] * scale for q in QUANTILE_LEVELS},
            _T6_UNIT_CVAR05 * scale,
        )

    m = len(window_z)
    abs_vals = [abs(float(z)) for z in window_z]
    has_vol_kernel = (
        vol_history is not None
        and len(vol_history) == m
        and current_vol is not None
        and math.isfinite(float(current_vol))
        and float(current_vol) > 0.0
    )
    log_curr = math.log(max(1e-10, float(current_vol))) if has_vol_kernel else 0.0
    bw = max(0.10, float(vol_bandwidth))
    dec = max(0.85, min(1.0, float(decay)))

    weights: list[float] = []
    for i in range(m):
        w_rec = dec ** (m - 1 - i)
        if has_vol_kernel and vol_history is not None:
            vi = max(1e-10, float(vol_history[i]))
            diff_lv = (math.log(vi) - log_curr) / bw
            w_vol = math.exp(-0.5 * min(16.0, diff_lv * diff_lv))
            weights.append(max(1e-6, w_rec * w_vol))
        else:
            weights.append(max(1e-6, w_rec))

    sum_w = sum(weights)
    sum_w2 = sum(w * w for w in weights)
    m_eff = (sum_w * sum_w / sum_w2) if sum_w2 > 1e-18 else float(m)
    eff_blocks = m_eff / max(1.0, float(horizon))
    w_emp = eff_blocks / (eff_blocks + 4.0)

    q_z: dict[float, float] = {0.50: 0.0}
    prev_radius = 0.0
    r_emp_90 = 0.0
    for q_hi in (0.75, 0.90, 0.95):
        central_cov = 2.0 * q_hi - 1.0
        finite_level = min(1.0, central_cov * (m_eff + 1.0) / max(1.0, m_eff))
        emp_rad = _weighted_empirical_quantile(abs_vals, weights, finite_level)
        if q_hi == 0.95:
            r_emp_90 = emp_rad
        prior_rad = _T6_UNIT_QUANTILES[q_hi]
        blended_rad = max(prev_radius, (w_emp * emp_rad + (1.0 - w_emp) * prior_rad) * scale)
        prev_radius = blended_rad
        q_z[q_hi] = blended_rad
        q_z[round(1.0 - q_hi, 2)] = -blended_rad

    tail_pairs = [(v, w) for v, w in zip(abs_vals, weights) if v >= r_emp_90]
    tail_w = sum(w for _, w in tail_pairs)
    emp_cvar_rad = max(
        r_emp_90,
        (sum(v * w for v, w in tail_pairs) / tail_w) if tail_w > 1e-12 else r_emp_90,
    )
    cvar_rad = max(q_z[0.95], (w_emp * emp_cvar_rad + (1.0 - w_emp) * abs(_T6_UNIT_CVAR05)) * scale)
    return q_z, -cvar_rad


def harq_quarticity_attenuation(r_sq_window: Sequence[float]) -> float:
    """Bollerslev, Patton & Quaedvlieg (2016) causal HARQ realized-quarticity attenuation in (0.35, 1.0].

    When single-day squared returns exhibit severe excess kurtosis (measurement-error spikes),
    attenuates the short-term volatility surprise term to prevent post-spike over-reaction.
    """
    clean = [max(0.0, float(v)) for v in r_sq_window if math.isfinite(float(v))]
    n = len(clean)
    if n < 5:
        return 1.0
    m2 = sum(clean) / float(n)
    if m2 <= 1e-18:
        return 1.0
    m4 = sum(v * v for v in clean) / float(n)
    kurt_ratio = (m4 / (m2 * m2)) / 3.0
    rq_ratio = min(3.0, math.sqrt(max(1.0, kurt_ratio)))
    return max(0.35, min(1.0, 1.0 / (1.0 + 0.35 * max(0.0, rq_ratio - 1.0))))


def _blended_conformal_quantiles(
    window_z: Sequence[float],
    *,
    horizon: int,
    aci_scale: float,
) -> tuple[dict[float, float], float]:
    """Backward-compatible entry point delegating to Zero-Median Symmetric Conformal Quantiles."""
    return symmetric_conformal_quantiles(window_z, horizon=horizon, aci_scale=aci_scale)


def _validated_ohlc(bars: Sequence[Sequence[Any]]) -> tuple[list[date], list[tuple[float, float, float, float]]]:
    if len(bars) < 3:
        raise InsufficientSessionHistory("Need at least 3 OHLC bars")
    dates: list[date] = []
    prices: list[tuple[float, float, float, float]] = []
    for bar in bars:
        if not isinstance(bar, (list, tuple)) or len(bar) < 5:
            raise ValueError("Malformed risk-cone OHLC bar")
        label = str(bar[0])
        day = date.fromisoformat(label)
        if day.isoformat() != label:
            raise ValueError("Risk-cone bars require an ISO local session date")
        if dates and dates[-1] >= day:
            raise ValueError("Risk cone requires distinct, increasing local trading dates")
        if any(isinstance(value, bool) for value in bar[1:5]):
            raise ValueError("Malformed risk-cone OHLC prices")
        try:
            o, h, low, close = (float(value) for value in bar[1:5])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Malformed risk-cone OHLC prices") from exc
        if not all(math.isfinite(price) and price > 0 for price in (o, h, low, close)):
            raise ValueError("Risk-cone OHLC prices must be finite and positive")
        if h < max(o, close) or low > min(o, close):
            raise ValueError("Risk-cone high and low must enclose the open and close")
        dates.append(day)
        prices.append((o, h, low, close))
    return dates, prices


def _causal_ewma(values: Sequence[float], lam: float, *, floor: float = 1e-10) -> list[float]:
    """Strictly causal bias-corrected EWMA (`adjust=True`), unbiased from t = 0."""
    out: list[float] = []
    num = 0.0
    den = 0.0
    for val in values:
        num = lam * num + float(val)
        den = lam * den + 1.0
        out.append(max(floor, num / den))
    return out


def _rolling_yang_zhang(
    overnight: Sequence[float],
    open_close: Sequence[float],
    rs_vals: Sequence[float],
    window: int,
    *,
    floor: float = 1e-10,
) -> list[float]:
    """Strictly causal O(n) rolling Yang-Zhang (2000) drift-independent variance estimator."""
    n = len(overnight)
    if n == 0:
        return []
    win = max(2, int(window))

    # Prefix sums for O(1) per-bar rolling variance without numerical wrap-around.
    po = [0.0] * (n + 1)
    po2 = [0.0] * (n + 1)
    pc = [0.0] * (n + 1)
    pc2 = [0.0] * (n + 1)
    prs = [0.0] * (n + 1)
    for i in range(n):
        oi = overnight[i]
        ci = open_close[i]
        po[i + 1] = po[i] + oi
        po2[i + 1] = po2[i] + oi * oi
        pc[i + 1] = pc[i] + ci
        pc2[i + 1] = pc2[i] + ci * ci
        prs[i + 1] = prs[i] + rs_vals[i]

    out: list[float] = []
    for t in range(n):
        lo = max(0, t - win + 1)
        w = t - lo + 1
        if w < 2:
            v = overnight[t] * overnight[t] + rs_vals[t]
            out.append(max(floor, v))
            continue
        sum_o = po[t + 1] - po[lo]
        sum_o2 = po2[t + 1] - po2[lo]
        sum_c = pc[t + 1] - pc[lo]
        sum_c2 = pc2[t + 1] - pc2[lo]
        sum_rs = prs[t + 1] - prs[lo]
        var_o = max(0.0, (sum_o2 - (sum_o * sum_o) / w) / (w - 1))
        var_c = max(0.0, (sum_c2 - (sum_c * sum_c) / w) / (w - 1))
        var_rs = sum_rs / w
        k = 0.34 / (1.34 + (w + 1.0) / (w - 1.0))
        yz = var_o + k * var_c + (1.0 - k) * var_rs
        out.append(max(floor, yz))
    return out


def uniform_variance_operator(
    prices: Sequence[tuple[float, float, float, float]],
    *,
    burn_in: int = 60,
) -> dict[str, Any]:
    """Strictly causal Uniform Variance Operator eliminating flat-bar look-ahead & Jensen jumps.

    Inspects ONLY the burn-in prefix `prices[:min(len(prices), max(22, burn_in))]` upfront
    (NEVER peeking at future bars beyond `burn_in`):
      - If ANY flat bar (`H == L`) exists inside the burn-in prefix, uses 100% uniform
        close-to-close EWMA variance (`EWMA_5`, `EWMA_22`, `EWMA_94`) across the entire span.
      - Otherwise starts in strictly causal rolling Yang-Zhang (2000) OHLC mode; if a late
        flat bar (`H == L`) appears at any index `t` after burn-in, switches strictly
        monotonically to `uniform_close_ewma` from `t` onward WITHOUT mutating any earlier
        `0..t-1` variance values (guaranteeing bit-exact truncation canary invariance!).
    """
    n = len(prices) - 1
    if n < 1:
        raise InsufficientSessionHistory("Need at least 2 prices for variance computation")

    log_rets: list[float] = []
    for prev, (_, _, _, c) in zip(prices, prices[1:]):
        r_cc = math.log(c / prev[3])
        if not math.isfinite(r_cc):
            raise ValueError("Risk-cone price ratios must be finite")
        log_rets.append(r_cc)

    r_sq = [r * r for r in log_rets]
    # Span-5 (lambda=4/6), Span-22 (lambda=21/23), RiskMetrics (lambda=0.94)
    ewma_5_cc = _causal_ewma(r_sq, 4.0 / 6.0, floor=1e-10)
    ewma_22_cc = _causal_ewma(r_sq, 21.0 / 23.0, floor=1e-10)
    ewma_94 = _causal_ewma(r_sq, 0.94, floor=1e-10)

    burn_in_end = min(len(prices), max(22, int(burn_in)))
    burn_in_flats = sum(1 for _, h, low, _ in prices[:burn_in_end] if h == low)
    flat_bar_count = sum(1 for _, h, low, _ in prices if h == low)

    if burn_in_flats > 0:
        daily_1d_var = [max(1e-10, v) for v in r_sq]
        return {
            "variance_mode": "uniform_close_ewma",
            "flat_bar_count": flat_bar_count,
            "log_rets": log_rets,
            "daily_1d_var": daily_1d_var,
            "daily_var": list(daily_1d_var),
            "var_5d": ewma_5_cc,
            "var_22d": ewma_22_cc,
            "ewma_94": ewma_94,
            "realized_daily_var": r_sq,
        }

    # Burn-in prefix is verified 100%-true-OHLC: run strictly causal rolling Yang-Zhang (2000),
    # monotonically transitioning to close-to-close EWMA if any post-burn-in bar is flat (H == L).
    overnight: list[float] = []
    open_close: list[float] = []
    rs_vals: list[float] = []
    yz_daily: list[float] = []
    k_daily = 0.34 / (1.34 + 23.0 / 21.0)
    for prev, (o, h, low, c) in zip(prices, prices[1:]):
        prev_c = prev[3]
        r_o = math.log(o / prev_c)
        r_c = math.log(c / o)
        rs = max(0.0, math.log(h / c) * math.log(h / o) + math.log(low / c) * math.log(low / o))
        v_day = max(1e-10, r_o * r_o + k_daily * (r_c * r_c) + (1.0 - k_daily) * rs)
        if not (math.isfinite(r_o) and math.isfinite(r_c) and math.isfinite(v_day)):
            raise ValueError("Risk-cone price ratios must be finite")
        overnight.append(r_o)
        open_close.append(r_c)
        rs_vals.append(rs)
        yz_daily.append(v_day)

    yz_5d = _rolling_yang_zhang(overnight, open_close, rs_vals, window=5, floor=1e-10)
    yz_22d = _rolling_yang_zhang(overnight, open_close, rs_vals, window=22, floor=1e-10)

    var_5d: list[float] = []
    var_22d: list[float] = []
    realized_daily_var: list[float] = []
    daily_1d_var: list[float] = []
    switched_to_ewma = False
    for i in range(n):
        _, h_curr, low_curr, _ = prices[i + 1]
        if h_curr == low_curr:
            switched_to_ewma = True
        if switched_to_ewma:
            var_5d.append(ewma_5_cc[i])
            var_22d.append(ewma_22_cc[i])
            realized_daily_var.append(r_sq[i])
            daily_1d_var.append(max(1e-10, r_sq[i]))
        else:
            var_5d.append(yz_5d[i])
            var_22d.append(yz_22d[i])
            realized_daily_var.append(yz_daily[i])
            daily_1d_var.append(yz_daily[i])

    return {
        "variance_mode": "yang_zhang_to_close_ewma" if switched_to_ewma else "yang_zhang_ohlc",
        "flat_bar_count": flat_bar_count,
        "log_rets": log_rets,
        "daily_1d_var": daily_1d_var,
        "daily_var": list(daily_1d_var),
        "var_5d": var_5d,
        "var_22d": var_22d,
        "ewma_94": ewma_94,
        "realized_daily_var": realized_daily_var,
    }


def _variance_and_returns(prices: Sequence[tuple[float, float, float, float]]) -> tuple[list[float], list[float]]:
    bundle = uniform_variance_operator(prices)
    return bundle["daily_1d_var"], bundle["log_rets"]


def rogers_satchell_daily_var(bars: Sequence[Sequence[Any]]) -> tuple[list[float], list[float]]:
    """Compute true single-day variance (`daily_1d_var`, never double-smoothed `var_5d`) and log returns."""
    _, prices = _validated_ohlc(bars)
    return _variance_and_returns(prices)


def _latest_contiguous_start(days: Sequence[date], session_days: Sequence[str] | None) -> int:
    if session_days is None:
        # Legacy callers may lack a declared market or source calendar. Reject
        # evidently sparse observations without assuming which holidays were open.
        if (days[-1] - days[0]).days > 3 * (len(days) - 1):
            raise InsufficientSessionHistory("Observations are too sparse for daily risk windows")
        return 0
    calendar = [date.fromisoformat(day) for day in session_days]
    if not calendar or any(first >= second for first, second in zip(calendar, calendar[1:])):
        raise ValueError("Risk-cone session calendar must contain distinct, increasing dates")
    positions = {day: index for index, day in enumerate(calendar)}
    if not all(day in positions for day in days):
        raise ValueError("Risk-cone bar is outside its declared session calendar")
    if days[-1] != calendar[-1]:
        raise InsufficientSessionHistory("Latest declared completed session is missing a close")
    start = 0
    for i, (previous, current) in enumerate(zip(days, days[1:]), 1):
        if positions[current] != positions[previous] + 1:
            start = i
    return start


class _DtACIState:
    """Gibbs & Candes (2024) Dynamically-Tuned Adaptive Conformal Inference (Fixed-Share)
    with optional saturated `tanh` decaying Conformal PID integrator (Angelopoulos et al. 2023).

    Maintains an ensemble of K step-size experts gamma_k / h in log-scale space
    with fixed-share exponential weights (`sigma_mix = 0.05 / h`), reducing post-crash
    over-widening while maintaining long-run 80% coverage calibration.
    When `ki > 0.0`, adds a bounded saturated `tanh` decaying integral correction
    (`integrator_cap * tanh(ki * integral_err / c_sat)`) for rapid regime-shift recovery;
    default `ki = 0.0` preserves exact legacy DtACI behavior bit-for-bit.
    """

    def __init__(
        self,
        *,
        horizon: int,
        target_alpha: float = _DTACI_ALPHA_TARGET,
        ki: float = 0.0,
        integrator_decay: float = 0.90,
        integrator_cap: float = 0.25,
        c_sat: float = 1.5,
    ) -> None:
        h = max(1.0, float(horizon))
        self.target_alpha = float(target_alpha)
        self.gammas: tuple[float, ...] = tuple(g / h for g in _DTACI_BASE_GAMMAS)
        self.sigma_mix: float = min(0.5, 0.05 / h)
        self.k: int = len(self.gammas)
        self.weights: list[float] = [1.0 / self.k] * self.k
        self.log_scales: list[float] = [0.0] * self.k
        self.ki: float = max(0.0, float(ki)) if math.isfinite(float(ki)) else 0.0
        self.integrator_decay: float = max(0.0, min(0.99, float(integrator_decay)))
        self.integrator_cap: float = max(0.0, min(0.50, float(integrator_cap)))
        self.c_sat: float = max(0.1, float(c_sat))
        self.integral_err: float = 0.0

    @property
    def pid_integral_shift(self) -> float:
        if self.ki <= 0.0 or self.integrator_cap <= 0.0:
            return 0.0
        return self.integrator_cap * math.tanh((self.ki * self.integral_err) / self.c_sat)

    @property
    def aci_scale(self) -> float:
        log_s = sum(w * u for w, u in zip(self.weights, self.log_scales)) + self.pid_integral_shift
        return math.exp(max(_DTACI_LOG_MIN, min(_DTACI_LOG_MAX, log_s)))

    def snapshot_log_scales(self) -> tuple[float, ...]:
        return tuple(self.log_scales)

    def update(self, abs_z: float, base_r80: float, issued_log_scales: Sequence[float]) -> None:
        """Strictly causal fixed-share expert update once a forecast's horizon matures."""
        if base_r80 <= 1e-9 or not math.isfinite(abs_z):
            return
        # Realized log-scale required to cover |z| with the 80% central band
        beta = math.log(max(1e-4, abs_z) / base_r80)
        q_level = 1.0 - self.target_alpha  # 0.80

        # 0. Optional saturated decaying Conformal PID integrator (evaluated on issued ensemble scale)
        if self.ki > 0.0:
            u_ens_issued = sum(w * float(u) for w, u in zip(self.weights, issued_log_scales)) + self.pid_integral_shift
            miss_ens = 1.0 if beta > u_ens_issued else 0.0
            self.integral_err = self.integrator_decay * self.integral_err + (miss_ens - self.target_alpha)

        # 1. Pinball loss of each expert's issued log-scale & exponential weight update
        raw_weights: list[float] = []
        for idx in range(self.k):
            u_issued = float(issued_log_scales[idx])
            diff = beta - u_issued
            loss = q_level * diff if diff >= 0.0 else (q_level - 1.0) * diff
            clipped_loss = max(0.0, min(1.0, loss))
            raw_weights.append(self.weights[idx] * math.exp(-_DTACI_ETA * clipped_loss))
        total_w = sum(raw_weights)
        if total_w > 0.0 and math.isfinite(total_w):
            norm_w = [w / total_w for w in raw_weights]
        else:
            norm_w = [1.0 / self.k] * self.k

        # 2. Fixed-share mixing prevents permanent lock-in to a crash-widened expert
        mix = self.sigma_mix
        self.weights = [(1.0 - mix) * w + mix / self.k for w in norm_w]

        # 3. Per-expert ACI gradient update
        for idx in range(self.k):
            u_issued = float(issued_log_scales[idx])
            miss = 1.0 if beta > u_issued else 0.0
            updated = self.log_scales[idx] + self.gammas[idx] * (miss - self.target_alpha)
            self.log_scales[idx] = max(_DTACI_LOG_MIN, min(_DTACI_LOG_MAX, updated))


# Public alias for horizon-scaled DtACI/AgACI expert aggregation
DtACIState = _DtACIState


def compute_acmcp_intraday_shock_hint(
    recent_log_returns: Sequence[float],
    baseline_daily_vol: float,
    *,
    horizon: int = 20,
    recent_window: int = 5,
    max_mult: float = 1.45,
) -> dict[str, Any]:
    """Strictly causal ACMCP-inspired in-flight volatility shock sensor for multi-step risk cones.

    Detects abrupt short-window volatility surges among already-observed returns inside an
    unmatured `h`-step window (e.g. `h=20`) WITHOUT mutating or contaminating the matured
    `realized_residuals` conformal calibration pool. Calm markets yield exact `1.0`.
    """
    h = max(1, int(horizon)) if not isinstance(horizon, bool) else 20
    cap_mult = max(1.0, min(2.0, float(max_mult))) if math.isfinite(float(max_mult)) else 1.45

    if (
        isinstance(baseline_daily_vol, bool)
        or not isinstance(baseline_daily_vol, (int, float))
        or not math.isfinite(float(baseline_daily_vol))
        or float(baseline_daily_vol) <= 1e-8
    ):
        return {
            "vol_hint_mult": 1.0,
            "shock_detected": False,
            "shock_ratio": None,
            "max_abs_z": None,
            "recent_window_used": 0,
            "horizon": h,
            "contaminates_calibration_pool": False,
            "status": "invalid_baseline_vol",
        }

    base_vol = float(baseline_daily_vol)
    clean_rets = [
        float(r)
        for r in recent_log_returns
        if isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(float(r))
    ]
    if not clean_rets:
        return {
            "vol_hint_mult": 1.0,
            "shock_detected": False,
            "shock_ratio": 1.0,
            "max_abs_z": 0.0,
            "recent_window_used": 0,
            "horizon": h,
            "contaminates_calibration_pool": False,
            "status": "empty_returns",
        }

    win = max(1, min(len(clean_rets), int(recent_window), max(2, h // 2)))
    tail = clean_rets[-win:]
    rv_recent = math.sqrt(sum(r * r for r in tail) / float(len(tail)))
    shock_ratio = rv_recent / base_vol
    max_abs_z = max(abs(r) for r in tail) / base_vol

    # Trigger only when realized short-window volatility or single-day shock genuinely elevates
    excess_ratio = max(0.0, shock_ratio - 1.25)
    excess_z = max(0.0, max_abs_z - 2.50) * 0.25
    raw_drive = excess_ratio + excess_z
    if raw_drive <= 1e-9:
        mult = 1.0
        detected = False
    else:
        # Smoothly saturated boost bounded in (1.0, cap_mult]
        mult = 1.0 + (cap_mult - 1.0) * math.tanh(0.65 * raw_drive)
        detected = True

    return {
        "vol_hint_mult": round(mult, 4),
        "shock_detected": detected,
        "shock_ratio": round(shock_ratio, 4),
        "max_abs_z": round(max_abs_z, 4),
        "recent_window_used": win,
        "horizon": h,
        "contaminates_calibration_pool": False,
        "status": "ok",
    }


def _tier1_log_har_features(
    l5: Sequence[float],
    l22: Sequence[float],
    lrm: Sequence[float],
    rets: Sequence[float],
    var_22d: Sequence[float],
    idx: int,
    *,
    lrm_anchor: float,
    l_iv: Sequence[float] | None = None,
    asset_class: str = "equity",
    daily_1d_var: Sequence[float] | None = None,
    closes: Sequence[float] | None = None,
    log_level_anchor: float = 0.0,
) -> list[float]:
    """Standardized O(1) log-ratio HARQ-SHAR-EWMA(+PIT IV) feature vector (strictly causal at `idx`).

    Supports asset-class signed SHAR leverage (`equity`, `gold`, `commodity`, `rates`)
    and HARQ quarticity attenuation on the short-term volatility component.
    """
    lo5 = max(0, idx - 4)
    r5 = sum(rets[lo5 : idx + 1])
    sd5 = math.sqrt(max(1e-10, (idx - lo5 + 1) * var_22d[idx]))
    neg_lev = min(3.0, max(0.0, -r5 / sd5))
    pos_lev = min(3.0, max(0.0, r5 / sd5))

    # HARQ quarticity attenuation on short-term (l5 - lrm) jump
    att = (
        harq_quarticity_attenuation(daily_1d_var[max(0, idx - 21) : idx + 1])
        if daily_1d_var is not None
        else 1.0
    )
    ac = str(asset_class or "equity").strip().lower()
    if ac in ("gold", "commodity"):
        # Signed SHAR dual-sided leverage: upside safe-haven/squeeze & downside liquidation both move vol
        feats = [
            1.0,
            att * (l5[idx] - lrm[idx]),
            l22[idx] - lrm[idx],
            lrm[idx] - lrm_anchor,
            neg_lev,
            pos_lev,
        ]
    elif ac == "rates":
        # CEV level-scaling + bidirectional rate shock
        c_val = float(closes[idx]) if (closes is not None and idx < len(closes)) else 1.0
        cev_lvl = max(-2.5, min(2.5, math.log(max(0.25, c_val)) - log_level_anchor))
        feats = [
            1.0,
            att * (l5[idx] - lrm[idx]),
            l22[idx] - lrm[idx],
            lrm[idx] - lrm_anchor,
            min(3.0, abs(r5) / sd5),
            cev_lvl,
        ]
    else:
        feats = [
            1.0,
            att * (l5[idx] - lrm[idx]),
            l22[idx] - lrm[idx],
            lrm[idx] - lrm_anchor,
            neg_lev,
        ]
    if l_iv is not None:
        feats.append(l_iv[idx] - lrm[idx])
    return feats


def _align_pit_iv_series(
    implied_vol_series: Sequence[float] | None,
    total_bars: int,
    start: int,
) -> list[float] | None:
    """Validate and align a genuine point-in-time annualized IV% series to return indices."""
    if implied_vol_series is None:
        return None
    if len(implied_vol_series) != total_bars:
        raise ValueError("implied_vol_series must match len(bars) for strict PIT alignment")
    sliced = implied_vol_series[start + 1 :]
    out: list[float] = []
    for val in sliced:
        # Preserve the usable prefix. A future gap cannot remove an earlier IV feature.
        try:
            vf = float(val)
        except (TypeError, ValueError):
            break
        if isinstance(val, bool) or not math.isfinite(vf) or vf <= 0.0:
            break
        daily_iv = (vf / 100.0) / math.sqrt(252.0)
        out.append(math.log(max(1e-5, daily_iv)))
    return out


def _select_cone_tier(n_bars: int, n_returns: int, horizon: int) -> tuple[int, str]:
    """Select graceful fallback tier from uninterrupted sample size and effective blocks."""
    if n_bars < 30:
        return 4, "insufficient_history"
    if n_bars < 120:
        return 3, "prior_shrunk_short_history"
    n_eff_total = n_returns // max(1, int(horizon))
    if n_bars >= 500 and n_eff_total >= 20:
        return 1, "log_har_ewma_dtaci"
    return 2, "ewma_conformal"


def _build_tier4_refusal(
    *,
    as_of_date: str | None,
    horizon: int,
    n_bars: int,
    n_returns: int,
    session_validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    res: dict[str, Any] = {
        "as_of_date": as_of_date,
        "cone_tier": "insufficient_history",
        "tier_level": 4,
        "status": "insufficient_history",
        "variance_mode": None,
        "n_bars": n_bars,
        "n_returns": n_returns,
        "horizon_sessions": horizon,
        "base_forecast_ann_vol_pct": None,
        "live_overlay": None,
        "forecast_h_vol_pct": None,
        "forecast_ann_vol_pct": None,
        "cone": None,
        "cone_return_pct": None,
        "cvar_05_pct": None,
        "evaluation": None,
    }
    if session_validation is not None:
        res["session_validation"] = session_validation
    return res


def _sanitize_conditioning_multipliers(
    vrp_mult: float = 1.0,
    event_var_mult: float = 1.0,
    axis_vol_mult: float = 1.0,
) -> tuple[float, float, float, float]:
    """Validate and defensively bound live cone conditioning multipliers."""
    def _clean(val: Any, lo: float, hi: float, default: float = 1.0) -> float:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return default
        fv = float(val)
        if not math.isfinite(fv) or fv <= 0.0:
            return default
        return max(lo, min(hi, fv))

    vm = _clean(vrp_mult, 0.75, 1.55, 1.0)
    evm = _clean(event_var_mult, 1.0, 1.45, 1.0)
    am = _clean(axis_vol_mult, 0.75, 1.50, 1.0)
    combined = 1.0 if (vm == 1.0 and evm == 1.0 and am == 1.0) else (vm * math.sqrt(evm) * am)
    return vm, evm, am, combined


def _build_tier3_prior_shrunk(
    *,
    as_of_date: str,
    horizon: int,
    n_bars: int,
    n_returns: int,
    var_bundle: dict[str, Any],
    prior_ann_vol_pct: float,
    session_validation: dict[str, Any] | None = None,
    vrp_mult: float = 1.0,
    event_var_mult: float = 1.0,
    axis_vol_mult: float = 1.0,
) -> dict[str, Any]:
    ewma_daily_var = float(var_bundle["ewma_94"][-1])
    prior_daily_var = ((float(prior_ann_vol_pct) / 100.0) ** 2) / 252.0
    w_sample = n_returns / (n_returns + 60.0)
    shrunk_daily_var = max(1e-10, w_sample * ewma_daily_var + (1.0 - w_sample) * prior_daily_var)
    base_sigma_h = math.sqrt(horizon * shrunk_daily_var)
    vm, evm, am, combined_mult = _sanitize_conditioning_multipliers(vrp_mult, event_var_mult, axis_vol_mult)
    sigma_h = base_sigma_h * combined_mult

    live_quantiles_pct = {
        f"p{int(q * 100):02d}": _clamped_expm1_pct(_T6_UNIT_QUANTILES[q] * sigma_h)
        for q in QUANTILE_LEVELS
    }
    live_quantiles_pct["p50"] = 0.0
    cvar05_pct = _clamped_expm1_pct(_T6_UNIT_CVAR05 * sigma_h)
    base_ann_vol_pct = round(base_sigma_h * math.sqrt(252.0 / horizon) * 100.0, 2)
    ann_vol_pct = round(sigma_h * math.sqrt(252.0 / horizon) * 100.0, 2)

    result: dict[str, Any] = {
        "as_of_date": as_of_date,
        "cone_tier": "prior_shrunk_short_history",
        "tier_level": 3,
        "status": "ok",
        "variance_mode": var_bundle["variance_mode"],
        "flat_bar_count": var_bundle["flat_bar_count"],
        "n_bars": n_bars,
        "n_returns": n_returns,
        "prior_shrinkage_weight_sample": round(w_sample, 4),
        "prior_ann_vol_pct": round(float(prior_ann_vol_pct), 2),
        "base_forecast_ann_vol_pct": base_ann_vol_pct,
        "live_overlay": None,
        "conditioning_multipliers": {
            "vrp_mult": round(vm, 4),
            "event_var_mult": round(evm, 4),
            "axis_vol_mult": round(am, 4),
            "combined_vol_mult": round(combined_mult, 4),
        },
        "horizon_sessions": horizon,
        "forecast_h_vol_pct": round(sigma_h * 100.0, 3),
        "forecast_ann_vol_pct": ann_vol_pct,
        "cone": live_quantiles_pct,
        "cone_return_pct": live_quantiles_pct,
        "cvar_05_pct": cvar05_pct,
        "evaluation": {
            "method": QUANTILE_SCORE_VERSION,
            "cone_tier": "prior_shrunk_short_history",
            "forecast": "prior_shrunk_ewma_t6",
            "benchmark": None,
            "samples": 0,
            "calib_samples": 0,
            "effective_blocks": 0.0,
            "empirical_weight": 0.0,
            "aci_scale": 1.0,
            "adaptive_conformal_enabled": False,
            "mean_crps_model": None,
            "mean_crps_bench": None,
            "coverage_80_pct": None,
            "coverage_90_pct": None,
            "diebold_mariano": None,
            "suppression_reason": "prior_shrunk_short_history (30 <= N < 120; DM/CRPS suppressed)",
        },
    }
    if session_validation is not None:
        result["session_validation"] = session_validation
    return result


def _build_risk_cone_core(
    bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    min_train: int = 60,
    calib_window: int = 120,
    implied_vol_ann_pct: float | None = None,
    implied_vol_series: Sequence[float] | None = None,
    session_days: Sequence[str] | None = None,
    minimum_bars: int = 0,
    prior_ann_vol_pct: float = 20.0,
    asset_class: str = "equity",
    use_rwc: bool = False,
    vrp_mult: float = 1.0,
    event_var_mult: float = 1.0,
    axis_vol_mult: float = 1.0,
    pid_ki: float = 0.0,
    raise_on_insufficient: bool = False,
    allow_unvalidated_live_overlay: bool = False,
    origin_trace: list[tuple[str, int, float, float]] | None = None,
) -> dict[str, Any]:
    if horizon < 1:
        raise ValueError("horizon must be >= 1")

    if len(bars) < 3:
        if raise_on_insufficient or minimum_bars > len(bars):
            raise InsufficientSessionHistory("Need at least 3 OHLC bars")
        as_of = str(bars[-1][0]) if bars and isinstance(bars[-1], (list, tuple)) and bars[-1] else None
        return _build_tier4_refusal(
            as_of_date=as_of,
            horizon=horizon,
            n_bars=len(bars),
            n_returns=max(0, len(bars) - 1),
        )

    days, prices = _validated_ohlc(bars)
    start = _latest_contiguous_start(days, session_days)
    used_prices = prices[start:]
    n_bars = len(used_prices)
    n = n_bars - 1

    session_validation = (
        {
            "first_used_day": days[start].isoformat(),
            "history_bars": n_bars,
            "omitted_bars_before_gap": start,
        }
        if session_days is not None
        else None
    )

    if minimum_bars > 0 and n_bars < minimum_bars:
        if raise_on_insufficient:
            raise InsufficientSessionHistory(
                f"Insufficient uninterrupted history ({n_bars} bars < minimum_bars={minimum_bars}) for horizon={horizon}"
            )
        return _build_tier4_refusal(
            as_of_date=days[-1].isoformat(),
            horizon=horizon,
            n_bars=n_bars,
            n_returns=n,
            session_validation=session_validation,
        )

    tier_level, cone_tier = _select_cone_tier(n_bars, n, horizon)

    if tier_level == 4:
        if raise_on_insufficient:
            raise InsufficientSessionHistory(f"Insufficient uninterrupted history ({n} returns) for horizon={horizon}")
        return _build_tier4_refusal(
            as_of_date=days[-1].isoformat(),
            horizon=horizon,
            n_bars=n_bars,
            n_returns=n,
            session_validation=session_validation,
        )

    var_bundle = uniform_variance_operator(used_prices, burn_in=max(22, int(min_train)))
    if tier_level == 3:
        return _build_tier3_prior_shrunk(
            as_of_date=days[-1].isoformat(),
            horizon=horizon,
            n_bars=n_bars,
            n_returns=n,
            var_bundle=var_bundle,
            prior_ann_vol_pct=prior_ann_vol_pct,
            session_validation=session_validation,
            vrp_mult=vrp_mult,
            event_var_mult=event_var_mult,
            axis_vol_mult=axis_vol_mult,
        )

    # Tiers 1 & 2: strictly point-in-time walk-forward + Zero-Median Symmetric Conformal
    rets: list[float] = var_bundle["log_rets"]
    daily_1d_var: list[float] = var_bundle["daily_1d_var"]
    var_5d: list[float] = var_bundle["var_5d"]
    var_22d: list[float] = var_bundle["var_22d"]
    ewma_94: list[float] = var_bundle["ewma_94"]
    realized_daily_var: list[float] = var_bundle["realized_daily_var"]
    ret_closes: list[float] = [c for _, _, _, c in used_prices[1:]]
    ac_norm = str(asset_class or "equity").strip().lower()

    h_rets: list[float | None] = [None] * n
    h_log_daily_vol: list[float | None] = [None] * n
    for t in range(n - horizon):
        h_rets[t] = sum(rets[t + 1 : t + 1 + horizon])
        fwd_daily_var = sum(realized_daily_var[t + 1 : t + 1 + horizon]) / float(horizon)
        h_log_daily_vol[t] = 0.5 * math.log(max(1e-10, fwd_daily_var))

    start_idx = max(22, int(min_train))
    # Preserve exact burn-in maturity parity for overlapping multi-day windows.
    queue_start_idx = max(start_idx, 47 + horizon)
    if n <= queue_start_idx + horizon + 2:
        # Ultra-long horizon on Tier 2 short shard -> gracefully fall back to Tier 3 prior shrinkage.
        return _build_tier3_prior_shrunk(
            as_of_date=days[-1].isoformat(),
            horizon=horizon,
            n_bars=n_bars,
            n_returns=n,
            var_bundle=var_bundle,
            prior_ann_vol_pct=prior_ann_vol_pct,
            session_validation=session_validation,
            vrp_mult=vrp_mult,
            event_var_mult=event_var_mult,
            axis_vol_mult=axis_vol_mult,
        )

    # Tier 1 setup: Standardized Log-HAR-EWMA(+PIT IV) via IncrementalGramRidge
    gram: IncrementalGramRidge | None = None
    l5: list[float] = []
    l22: list[float] = []
    lrm: list[float] = []
    l_iv: list[float] | None = None
    lrm_anchor = 0.0
    log_level_anchor = 0.0
    next_train_u = 22
    uses_pit_iv = False
    base_n_feats = 6 if ac_norm in ("gold", "commodity", "rates") else 5

    if tier_level == 1:
        l5 = [0.5 * math.log(max(1e-10, v)) for v in var_5d]
        l22 = [0.5 * math.log(max(1e-10, v)) for v in var_22d]
        lrm = [0.5 * math.log(max(1e-10, v)) for v in ewma_94]
        l_iv = _align_pit_iv_series(implied_vol_series, len(bars), start)
        uses_pit_iv = bool(l_iv)
        # Fixed strictly-causal anchor computed solely on initial burn-in [0, start_idx).
        lrm_anchor = sum(lrm[:start_idx]) / float(start_idx)
        log_level_anchor = sum(math.log(max(0.25, c)) for c in ret_closes[:start_idx]) / float(start_idx)
        n_feats = base_n_feats + (1 if uses_pit_iv else 0)
        gram = IncrementalGramRidge(
            n_feats,
            alpha=15.0,
            penalize_intercept=False,
            track_history=False,
        )

    dtaci = _DtACIState(horizon=horizon, target_alpha=_DTACI_ALPHA_TARGET, ki=pid_ki)
    realized_residuals: list[float] = []
    realized_vol_history: list[float] = []
    # Strictly causal maturity queue: (settle_idx, z_val, sigma_origin, r80_base_or_none, expert_scales_or_none)
    pending_maturity: list[tuple[int, float, float, float | None, tuple[float, ...] | None]] = []
    crps_model_list: list[float] = []
    crps_bench_list: list[float] = []
    pit_u_values: list[float] = []
    cov80_hits = 0
    cov90_hits = 0
    eval_count = 0
    evaluated_by_tier = {}
    dtaci_updates = 0
    latest_base_sigma = 0.0
    latest_sigma_hat = 0.0
    latest_weights: list[float] | None = None

    for t in range(queue_start_idx, n):
        # Return t is observed at bar t+1. Select on its own history, never the
        # length of the evaluation shard. Early short-history estimates use
        # their original Student-t quantiles, never a later conformal fit.
        origin_tier, _ = _select_cone_tier(t + 2, t + 1, horizon)
        if t + 1 <= queue_start_idx + horizon + 2 or t + 2 < minimum_bars:
            origin_tier = 3
        # 1. Flush ONLY observations whose full `horizon`-session outcome finished on or before `t`.
        if pending_maturity:
            still_pending: list[tuple[int, float, float, float | None, tuple[float, ...] | None]] = []
            for settle_idx, z_val, sig_orig, r80_base, issued_scales in pending_maturity:
                if settle_idx <= t:
                    realized_residuals.append(z_val)
                    realized_vol_history.append(sig_orig)
                    # Consistent calibration-window effective blocks across L777, L833, and L866!
                    eff_blocks_now = min(len(realized_residuals), calib_window) / max(1.0, float(horizon))
                    allow_dtaci = (origin_tier == 1) or (eff_blocks_now >= 15.0)
                    if allow_dtaci and r80_base is not None and issued_scales is not None:
                        dtaci.update(abs(z_val), r80_base, issued_scales)
                        dtaci_updates += 1
                else:
                    still_pending.append((settle_idx, z_val, sig_orig, r80_base, issued_scales))
            pending_maturity = still_pending

        rm_sigma_h = math.sqrt(horizon * max(1e-10, ewma_94[t]))

        # 2. Forecast horizon volatility strictly PIT
        if origin_tier == 1 and gram is not None:
            if l_iv is not None and t >= len(l_iv):
                # Refit the base-feature model on mature observations only.
                l_iv = None
                uses_pit_iv = False
                gram = IncrementalGramRidge(base_n_feats, alpha=15.0, penalize_intercept=False, track_history=False)
                next_train_u = 22
            train_end = t - horizon
            while next_train_u <= train_end:
                x_u = _tier1_log_har_features(
                    l5, l22, lrm, rets, var_22d, next_train_u,
                    lrm_anchor=lrm_anchor, l_iv=l_iv,
                    asset_class=ac_norm, daily_1d_var=daily_1d_var,
                    closes=ret_closes, log_level_anchor=log_level_anchor,
                )
                delta_y_u = float(h_log_daily_vol[next_train_u]) - lrm[next_train_u]
                gram.add(x_u, delta_y_u)
                next_train_u += 1
            if gram.n_obs >= 25:
                latest_weights = gram.solve()
                feats_t = _tier1_log_har_features(
                    l5, l22, lrm, rets, var_22d, t,
                    lrm_anchor=lrm_anchor, l_iv=l_iv,
                    asset_class=ac_norm, daily_1d_var=daily_1d_var,
                    closes=ret_closes, log_level_anchor=log_level_anchor,
                )
                delta_pred = sum(w * x for w, x in zip(latest_weights, feats_t))
                pred_daily_vol = math.exp(max(-12.0, min(2.0, lrm[t] + delta_pred)))
                sigma_hat = max(0.35 * rm_sigma_h, min(2.5 * rm_sigma_h, math.sqrt(horizon) * pred_daily_vol))
            else:
                sigma_hat = rm_sigma_h
        elif origin_tier == 3:
            prior_var = ((float(prior_ann_vol_pct) / 100.0) ** 2) / 252.0
            w_sample = (t + 1) / (t + 1 + 60.0)
            sigma_hat = math.sqrt(horizon * max(1e-10, w_sample * ewma_94[t] + (1 - w_sample) * prior_var))
        else:
            # Tier 2: Zero-parameter RiskMetrics EWMA(lambda=0.94)
            sigma_hat = rm_sigma_h

        latest_base_sigma = sigma_hat
        # Legacy Tier-2 explicit unvalidated overlay ONLY when expressly enabled by legacy caller;
        # NEVER blended in Tier 1 or `build_risk_cone`!
        if (
            allow_unvalidated_live_overlay
            and tier_level != 1
            and t == n - 1
            and implied_vol_ann_pct is not None
            and implied_vol_ann_pct > 0.0
        ):
            iv_h = (float(implied_vol_ann_pct) / 100.0) * math.sqrt(horizon / 252.0)
            sigma_hat = 0.70 * sigma_hat + 0.30 * iv_h
        latest_sigma_hat = sigma_hat
        if origin_trace is not None:
            origin_trace.append((days[start + t + 1].isoformat(), origin_tier, sigma_hat, dtaci.aci_scale))

        # 3. Strictly out-of-sample evaluation when >= 15 fully-matured residuals exist
        if t < n - horizon:
            realized_r = float(h_rets[t])
            r80_base_for_queue: float | None = None
            scales_for_queue: tuple[float, ...] | None = None
            if len(realized_residuals) >= 15 and t + 2 >= minimum_bars:
                if origin_tier == 3:
                    q_z = _T6_UNIT_QUANTILES
                else:
                    window_z = realized_residuals[-calib_window:]
                    eff_blocks_now = len(window_z) / float(horizon)
                    use_aci = (origin_tier == 1) or (eff_blocks_now >= 15.0)
                    active_scale = dtaci.aci_scale if use_aci else 1.0
                    # Base (aci_scale=1.0) 80% radius needed for exact DtACI pinball update
                    if use_rwc:
                        base_qz, _ = regime_weighted_conformal_quantiles(
                            window_z,
                            horizon=horizon,
                            aci_scale=1.0,
                            vol_history=realized_vol_history[-calib_window:],
                            current_vol=sigma_hat,
                        )
                    else:
                        base_qz, _ = symmetric_conformal_quantiles(window_z, horizon=horizon, aci_scale=1.0)
                    r80_base_for_queue = base_qz[0.90]
                    scales_for_queue = dtaci.snapshot_log_scales()

                    q_z = {q: base_qz[q] * active_scale for q in QUANTILE_LEVELS}
                q_map = {q: q_z[q] * sigma_hat for q in QUANTILE_LEVELS}
                crps_m = crps_from_quantiles(realized_r, q_map)
                pit_u_values.append(round(pit_cdf_from_quantiles(realized_r, q_map), 6))

                past_20 = rets[max(0, t - 19) : t + 1]
                mu_20 = sum(past_20) / len(past_20)
                sd_20 = math.sqrt(
                    max(1e-8, sum((r - mu_20) ** 2 for r in past_20) / max(1, len(past_20) - 1))
                )
                crps_b = gaussian_quantile_score(realized_r, 0.0, sd_20 * math.sqrt(horizon))
                crps_model_list.append(crps_m)
                crps_bench_list.append(crps_b)
                if q_map[0.10] <= realized_r <= q_map[0.90]:
                    cov80_hits += 1
                if q_map[0.05] <= realized_r <= q_map[0.95]:
                    cov90_hits += 1
                eval_count += 1
                key = str(origin_tier)
                evaluated_by_tier[key] = evaluated_by_tier.get(key, 0) + 1

            # Queue winsorized residual for release ONLY at `t + horizon` (zero overlap leak & no post-halt overflow!)
            if sigma_hat > 1e-8:
                z_pushed = _winsorize_z(realized_r / sigma_hat)
                pending_maturity.append((t + horizon, z_pushed, sigma_hat, r80_base_for_queue, scales_for_queue))

    # Final live Zero-Median Symmetric Conformal Risk Cone using ONLY fully-matured residuals
    calib_z = realized_residuals[-calib_window:]
    calib_n = len(calib_z)
    eff_blocks = calib_n / max(1.0, float(horizon)) if calib_n else 0.0
    w_emp = eff_blocks / (eff_blocks + 4.0) if calib_n else 0.0
    adaptive_enabled = (tier_level == 1) or (eff_blocks >= 15.0)
    final_aci_scale = dtaci.aci_scale if adaptive_enabled else 1.0

    if use_rwc:
        live_qz, cvar05_z = regime_weighted_conformal_quantiles(
            calib_z,
            horizon=horizon,
            aci_scale=final_aci_scale,
            vol_history=realized_vol_history[-calib_window:],
            current_vol=latest_sigma_hat,
        )
    else:
        live_qz, cvar05_z = symmetric_conformal_quantiles(calib_z, horizon=horizon, aci_scale=final_aci_scale)
    vm, evm, am, combined_mult = _sanitize_conditioning_multipliers(vrp_mult, event_var_mult, axis_vol_mult)
    conditioned_sigma_hat = latest_sigma_hat * combined_mult
    live_quantiles_pct = {
        f"p{int(q * 100):02d}": _clamped_expm1_pct(live_qz[q] * conditioned_sigma_hat)
        for q in QUANTILE_LEVELS
    }
    live_quantiles_pct["p50"] = 0.0
    cvar05_pct = _clamped_expm1_pct(cvar05_z * conditioned_sigma_hat)

    overlay = None
    if (
        allow_unvalidated_live_overlay
        and tier_level != 1
        and implied_vol_ann_pct is not None
        and implied_vol_ann_pct > 0.0
    ):
        base_cone_pct = {
            f"p{int(q * 100):02d}": _clamped_expm1_pct(live_qz[q] * latest_base_sigma)
            for q in QUANTILE_LEVELS
        }
        base_cone_pct["p50"] = 0.0
        overlay = {
            "method": "live-vol-blend-30-v1",
            "implied_vol_ann_pct": implied_vol_ann_pct,
            "weight": 0.30,
            "base_cone_return_pct": base_cone_pct,
            "horizon_sessions": horizon,
            "samples": 0,
            "score": None,
            "status": "unvalidated",
        }

    non_overlap_blocks = eval_count // horizon
    dm: dict[str, Any] | None = None
    if eval_count:
        model_loss = sum(crps_model_list) / eval_count
        benchmark_loss = sum(crps_bench_list) / eval_count
        if eval_count >= 5 and non_overlap_blocks >= 12:
            dm = diebold_mariano(crps_model_list, crps_bench_list, horizon=horizon)
        else:
            dm = {
                "n": eval_count,
                "horizon": horizon,
                "effective_blocks": round(eval_count / max(1.0, float(horizon)), 4),
                "non_overlapping_eval_blocks": non_overlap_blocks,
                "skill_pct": round(100.0 * (1.0 - model_loss / benchmark_loss), 3) if benchmark_loss else None,
                "dm_t_stat": None,
                "p_value": None,
                "status": "insufficient_effective_blocks",
                "significance_suppressed": True,
                "significant_at_05": False,
                "significant_at_01": False,
                "suppression_reason": "少于十二个完整的不重叠评估窗口（N_eff < 12），或少于五个已评分起点",
            }

    forecast_label = (
        ("log_har_ewma_pit_iv" if uses_pit_iv else "log_har_ewma")
        if tier_level == 1
        else "riskmetrics_ewma_94"
    )

    result: dict[str, Any] = {
        "as_of_date": days[-1].isoformat(),
        "cone_tier": cone_tier,
        "tier_level": tier_level,
        "status": "ok",
        "variance_mode": var_bundle["variance_mode"],
        "flat_bar_count": var_bundle["flat_bar_count"],
        "n_bars": n_bars,
        "n_returns": n,
        "uses_pit_iv": uses_pit_iv,
        "base_forecast_ann_vol_pct": round(latest_base_sigma * math.sqrt(252.0 / horizon) * 100.0, 2),
        "live_overlay": overlay,
        "conditioning_multipliers": {
            "vrp_mult": round(vm, 4),
            "event_var_mult": round(evm, 4),
            "axis_vol_mult": round(am, 4),
            "combined_vol_mult": round(combined_mult, 4),
        },
        "horizon_sessions": horizon,
        "forecast_h_vol_pct": round(conditioned_sigma_hat * 100.0, 3),
        "forecast_ann_vol_pct": round(conditioned_sigma_hat * math.sqrt(252.0 / horizon) * 100.0, 2),
        "cone": live_quantiles_pct,
        "cone_return_pct": live_quantiles_pct,
        "cvar_05_pct": cvar05_pct,
        "evaluation": {
            "method": QUANTILE_SCORE_VERSION,
            "cone_tier": cone_tier,
            "asset_class": ac_norm,
            "rwc_enabled": bool(use_rwc),
            "forecast": forecast_label,
            "benchmark": "zero_drift_trailing_20_return_vol",
            "samples": eval_count,
            "samples_by_origin_tier": evaluated_by_tier,
            "calib_samples": calib_n,
            "effective_blocks": round(eff_blocks, 2),
            "empirical_weight": round(w_emp, 4),
            "aci_scale": round(final_aci_scale, 4),
            "adaptive_conformal_enabled": adaptive_enabled,
            "dtaci_updates": dtaci_updates,
            "dtaci_sigma_mix": round(dtaci.sigma_mix, 6),
            "dtaci_expert_weights": [round(w, 4) for w in dtaci.weights],
            "mean_crps_model": round(sum(crps_model_list) / eval_count, 6) if eval_count else None,
            "mean_crps_bench": round(sum(crps_bench_list) / eval_count, 6) if eval_count else None,
            "coverage_80_pct": round(100.0 * cov80_hits / eval_count, 2) if eval_count else None,
            "coverage_90_pct": round(100.0 * cov90_hits / eval_count, 2) if eval_count else None,
            "pit_u_values": pit_u_values,
            "diebold_mariano": dm,
        },
    }
    if latest_weights is not None:
        result["har_ridge_weights"] = [round(w, 6) for w in latest_weights]
    if session_validation is not None:
        result["session_validation"] = session_validation
    return result


def build_risk_cone(
    bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    min_train: int = 60,
    calib_window: int = 120,
    implied_vol_series: Sequence[float] | None = None,
    session_days: Sequence[str] | None = None,
    minimum_bars: int = 0,
    prior_ann_vol_pct: float = 20.0,
    asset_class: str = "equity",
    use_rwc: bool = False,
    vrp_mult: float = 1.0,
    event_var_mult: float = 1.0,
    axis_vol_mult: float = 1.0,
    pid_ki: float = 0.0,
) -> dict[str, Any]:
    """Build a 4-tier graceful risk cone (never crashes on short N < 30; never blends unvalidated last-bar IV)."""
    return _build_risk_cone_core(
        bars,
        horizon=horizon,
        min_train=min_train,
        calib_window=calib_window,
        implied_vol_ann_pct=None,
        implied_vol_series=implied_vol_series,
        session_days=session_days,
        minimum_bars=minimum_bars,
        prior_ann_vol_pct=prior_ann_vol_pct,
        asset_class=asset_class,
        use_rwc=use_rwc,
        vrp_mult=vrp_mult,
        event_var_mult=event_var_mult,
        axis_vol_mult=axis_vol_mult,
        pid_ki=pid_ki,
        raise_on_insufficient=False,
        allow_unvalidated_live_overlay=False,
    )


def walkforward_conformal_risk_cone(
    bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    min_train: int = 60,
    calib_window: int = 120,
    implied_vol_ann_pct: float | None = None,
    implied_vol_series: Sequence[float] | None = None,
    session_days: Sequence[str] | None = None,
    minimum_bars: int = 0,
    prior_ann_vol_pct: float = 20.0,
    asset_class: str = "equity",
    use_rwc: bool = False,
) -> dict[str, Any]:
    """Fit 4-tier uniform-variance PIT risk cone and score live accuracy via continuous CRPS.

    Strictly point-in-time: at index `t`, the model uses ONLY observations `<= t` and evaluates
    against realized cumulative log-return from `t` to `t + horizon`. Raises
    `InsufficientSessionHistory` when uninterrupted history falls below `minimum_bars` or 30 bars
    (preserving legacy caller contracts).
    """
    return _build_risk_cone_core(
        bars,
        horizon=horizon,
        min_train=min_train,
        calib_window=calib_window,
        implied_vol_ann_pct=implied_vol_ann_pct,
        implied_vol_series=implied_vol_series,
        session_days=session_days,
        minimum_bars=minimum_bars,
        prior_ann_vol_pct=prior_ann_vol_pct,
        asset_class=asset_class,
        use_rwc=use_rwc,
        raise_on_insufficient=True,
        allow_unvalidated_live_overlay=True,
    )


def evaluate_risk_cones(
    series_map: dict[str, Sequence[Sequence[Any]]],
    *,
    horizons: Sequence[int] = (5, 20),
    implied_vol_map: dict[str, Sequence[float]] | None = None,
    session_days_map: dict[str, Sequence[str]] | None = None,
    prior_ann_vol_pct: float = 20.0,
) -> dict[str, Any]:
    """Batch-evaluate 4-tier risk cones across multiple instruments and horizons gracefully."""
    out: dict[str, Any] = {f"{int(h)}d": {} for h in horizons}
    status: dict[str, dict[str, str]] = {}
    iv_map = implied_vol_map or {}
    sd_map = session_days_map or {}
    for label, bars in series_map.items():
        status[label] = {}
        for h in horizons:
            period = f"{int(h)}d"
            try:
                cone = build_risk_cone(
                    bars,
                    horizon=int(h),
                    implied_vol_series=iv_map.get(label),
                    session_days=sd_map.get(label),
                    prior_ann_vol_pct=prior_ann_vol_pct,
                )
            except Exception as exc:  # Isolate malformed inputs per asset/horizon
                status[label][period] = f"error:{type(exc).__name__}"
                continue
            out[period][label] = cone
            status[label][period] = str(cone.get("cone_tier") or "unknown")
    out["status"] = status
    return out


def _extract_vix_closes(bars: Sequence[Sequence[Any]]) -> tuple[list[date], list[float]]:
    dates, prices = _validated_ohlc(bars)
    return dates, [c for _, _, _, c in prices]


def build_vix_risk_cone(
    vix_bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    vix3m_bars: Sequence[Sequence[Any]] | None = None,
    vix3m_close: float | None = None,
    calib_window: int = 120,
    session_days: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Independent VIX Log-OU + Positive Vol-of-Vol Leverage (+35.6%) + VIX3M Term Carry cone.

    Models x_t = log(VIX_t):
      - Mean-reversion toward theta_t = log(VIX3M_t) (or causal rolling 60-day mean of
        log(VIX) when VIX3M is unavailable):
            E_t[x_{t+h}] = theta_t + phi^h * (x_t - theta_t),   phi = 1 - kappa
      - Positive vol-of-vol leverage (+35.6% asymmetry): sigma_vov INCREASES when
        delta log(VIX) > 0 (VIX spiking up) and compresses when delta log(VIX) < 0
        (NEVER negative equity leverage!).
      - Exact h-step OU variance:
            Var_t(x_{t+h}) = sigma_vov_t^2 * (1 - phi^{2h}) / (1 - phi^2)
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    if len(vix_bars) < 3:
        as_of = str(vix_bars[-1][0]) if vix_bars and isinstance(vix_bars[-1], (list, tuple)) and vix_bars[-1] else None
        return {
            "as_of_date": as_of,
            "model": "vix_log_ou_pos_vov",
            "cone_tier": "insufficient_history",
            "status": "insufficient_history",
            "horizon_sessions": horizon,
            "cone": None,
            "cone_vix_level": None,
            "cone_return_pct": None,
            "evaluation": None,
        }

    days, closes = _extract_vix_closes(vix_bars)
    start = _latest_contiguous_start(days, session_days)
    used_days = days[start:]
    used_closes = closes[start:]
    n_bars = len(used_closes)

    if n_bars < 30:
        return {
            "as_of_date": used_days[-1].isoformat(),
            "model": "vix_log_ou_pos_vov",
            "cone_tier": "insufficient_history",
            "status": "insufficient_history",
            "n_bars": n_bars,
            "horizon_sessions": horizon,
            "cone": None,
            "cone_vix_level": None,
            "cone_return_pct": None,
            "evaluation": None,
        }

    log_vix = [math.log(c) for c in used_closes]

    # Build causal term-structure anchor series theta_t (guard optional short vix3m_bars < 3!)
    vix3m_map: dict[date, float] = {}
    if vix3m_bars and len(vix3m_bars) >= 3:
        v3_days, v3_closes = _extract_vix_closes(vix3m_bars)
        vix3m_map = {d: math.log(c) for d, c in zip(v3_days, v3_closes)}

    thetas: list[float] = []
    anchor_sources: list[str] = []
    for idx, day in enumerate(used_days):
        if day in vix3m_map:
            thetas.append(vix3m_map[day])
            anchor_sources.append("vix3m_term_structure")
        else:
            lo = max(0, idx - 59)
            thetas.append(sum(log_vix[lo : idx + 1]) / float(idx - lo + 1))
            anchor_sources.append("rolling_60d_mean")

    # Optional scalar live VIX3M close overrides ONLY the final forecast anchor theta_T
    live_theta = thetas[-1]
    live_anchor_source = anchor_sources[-1]
    if vix3m_close is not None and math.isfinite(float(vix3m_close)) and float(vix3m_close) > 0.0:
        live_theta = math.log(float(vix3m_close))
        live_anchor_source = "vix3m_term_structure"

    # Daily log-VIX innovations delta_x[t] = x[t] - x[t-1] (length n_bars - 1, aligned to index t >= 1)
    dx = [log_vix[i] - log_vix[i - 1] for i in range(1, n_bars)]

    def _fit_causal_ou_params(end_idx: int) -> tuple[float, float, float, float, float]:
        """Strictly causal OU kappa, base vol-of-vol, and positive leverage multiplier at bar `end_idx`."""
        # 1. Causal OLS for kappa: (x_{u+1} - x_u) = kappa * (theta_u - x_u) + eps
        num = 0.0
        den = 0.0
        n_reg = 0
        for u in range(0, end_idx):
            gap = thetas[u] - log_vix[u]
            step = log_vix[u + 1] - log_vix[u]
            num += gap * step
            den += gap * gap
            n_reg += 1
        kappa_ols = (num / den) if den > 1e-10 else _VIX_KAPPA_PRIOR
        w_reg = n_reg / (n_reg + 60.0)
        kappa = max(0.005, min(0.25, w_reg * kappa_ols + (1.0 - w_reg) * _VIX_KAPPA_PRIOR))

        # 2. Causal EWMA(0.92) base innovation variance
        ewma_num = 0.0
        ewma_den = 0.0
        prev_base_sd = 0.06
        for u in range(0, end_idx):
            innov = (log_vix[u + 1] - log_vix[u]) - kappa * (thetas[u] - log_vix[u])
            if ewma_den > 0.0:
                prev_base_sd = math.sqrt(max(1e-8, ewma_num / ewma_den))
            ewma_num = 0.92 * ewma_num + innov * innov
            ewma_den = 0.92 * ewma_den + 1.0
        base_sd = math.sqrt(max(1e-8, ewma_num / max(1e-12, ewma_den)))

        # 3. Positive vol-of-vol leverage (+35.6%): expands when delta log(VIX) > 0, compresses when < 0
        last_dx = log_vix[end_idx] - log_vix[end_idx - 1]
        lo5 = max(0, end_idx - 5)
        span5 = max(1, end_idx - lo5)
        dx5 = log_vix[end_idx] - log_vix[lo5]
        scale_1d = max(1e-4, prev_base_sd)
        scale_5d = max(1e-4, base_sd * math.sqrt(float(span5)))

        z_pos_1d = max(0.0, last_dx / scale_1d)
        z_pos_5d = max(0.0, dx5 / scale_5d)
        z_neg_1d = max(0.0, -last_dx / scale_1d)
        z_neg_5d = max(0.0, -dx5 / scale_5d)

        pos_drive = 0.65 * z_pos_1d + 0.35 * z_pos_5d
        neg_drive = 0.65 * z_neg_1d + 0.35 * z_neg_5d
        lev_mult = 1.0 + _VIX_POS_VOV_LEVERAGE * math.tanh(0.55 * pos_drive) - _VIX_NEG_VOV_DAMPING * math.tanh(0.55 * neg_drive)
        lev_mult = max(0.75, min(1.65, lev_mult))

        sigma_vov = base_sd * lev_mult
        phi = 1.0 - kappa
        ou_var_mult = (1.0 - phi ** (2 * horizon)) / max(1e-9, 1.0 - phi * phi)
        sigma_h = sigma_vov * math.sqrt(max(1e-10, ou_var_mult))
        return kappa, base_sd, lev_mult, sigma_vov, sigma_h

    # Strictly PIT walk-forward evaluation & conformal calibration on standardized OU residuals
    realized_z: list[float] = []
    pending: list[tuple[int, float]] = []
    crps_model_list: list[float] = []
    crps_rw_list: list[float] = []
    cov80_hits = 0
    cov90_hits = 0
    eval_count = 0

    wf_start = max(25, min(40, n_bars // 3))
    for t in range(wf_start, n_bars - horizon):
        if pending:
            still: list[tuple[int, float]] = []
            for settle_idx, z_val in pending:
                if settle_idx <= t:
                    realized_z.append(z_val)
                else:
                    still.append((settle_idx, z_val))
            pending = still

        kappa_t, _, _, _, sigma_h_t = _fit_causal_ou_params(t)
        phi_t = 1.0 - kappa_t
        mu_delta_t = (1.0 - (phi_t ** horizon)) * (thetas[t] - log_vix[t])
        realized_delta = log_vix[t + horizon] - log_vix[t]

        if len(realized_z) >= 15:
            q_z, _ = symmetric_conformal_quantiles(realized_z[-calib_window:], horizon=horizon, aci_scale=1.0)
            q_map = {q: mu_delta_t + q_z[q] * sigma_h_t for q in QUANTILE_LEVELS}
            crps_m = crps_from_quantiles(realized_delta, q_map)
            # Zero-drift random-walk log-VIX baseline (trailing 20d sd)
            past_dx = dx[max(0, t - 20) : t]
            mu_dx = sum(past_dx) / len(past_dx)
            sd_dx = math.sqrt(max(1e-8, sum((v - mu_dx) ** 2 for v in past_dx) / max(1, len(past_dx) - 1)))
            crps_b = gaussian_quantile_score(realized_delta, 0.0, sd_dx * math.sqrt(horizon))
            crps_model_list.append(crps_m)
            crps_rw_list.append(crps_b)
            if q_map[0.10] <= realized_delta <= q_map[0.90]:
                cov80_hits += 1
            if q_map[0.05] <= realized_delta <= q_map[0.95]:
                cov90_hits += 1
            eval_count += 1

        if sigma_h_t > 1e-8:
            pending.append((t + horizon, _winsorize_z((realized_delta - mu_delta_t) / sigma_h_t)))

    # Flush any residuals maturing on or before the final bar `n_bars - 1`
    last_idx = n_bars - 1
    for settle_idx, z_val in pending:
        if settle_idx <= last_idx:
            realized_z.append(z_val)

    kappa_live, base_sd_live, lev_mult_live, sigma_vov_live, sigma_h_live = _fit_causal_ou_params(last_idx)
    phi_live = 1.0 - kappa_live
    half_life = -math.log(2.0) / math.log(phi_live) if phi_live < 1.0 else float("inf")
    term_carry_log = (1.0 - (phi_live ** horizon)) * (live_theta - log_vix[last_idx])
    expected_log_vix_h = log_vix[last_idx] + term_carry_log

    calib_z = realized_z[-calib_window:]
    calib_n = len(calib_z)
    eff_blocks = calib_n / max(1.0, float(horizon)) if calib_n else 0.0
    w_emp = eff_blocks / (eff_blocks + 4.0) if calib_n else 0.0
    live_qz, cvar05_z = symmetric_conformal_quantiles(calib_z, horizon=horizon, aci_scale=1.0)
    cvar95_z = -cvar05_z  # Symmetric upper-tail spike CVaR

    cone_vix_level = {
        f"p{int(q * 100):02d}": round(
            math.exp(log_vix[last_idx] + max(_EXPM1_ARG_MIN, min(_EXPM1_ARG_MAX, term_carry_log + live_qz[q] * sigma_h_live))),
            3,
        )
        for q in QUANTILE_LEVELS
    }
    cone_return_pct = {
        f"p{int(q * 100):02d}": _clamped_expm1_pct(term_carry_log + live_qz[q] * sigma_h_live)
        for q in QUANTILE_LEVELS
    }
    cvar_05_pct = _clamped_expm1_pct(term_carry_log + cvar05_z * sigma_h_live)
    cvar_95_vix_level = round(
        math.exp(log_vix[last_idx] + max(_EXPM1_ARG_MIN, min(_EXPM1_ARG_MAX, term_carry_log + cvar95_z * sigma_h_live))),
        3,
    )

    non_overlap_blocks = eval_count // horizon
    dm: dict[str, Any] | None = None
    if eval_count >= 5:
        model_loss = sum(crps_model_list) / eval_count
        bench_loss = sum(crps_rw_list) / eval_count
        if non_overlap_blocks >= 12:
            dm = diebold_mariano(crps_model_list, crps_rw_list, horizon=horizon)
        else:
            dm = {
                "n": eval_count,
                "horizon": horizon,
                "effective_blocks": round(eval_count / max(1.0, float(horizon)), 4),
                "non_overlapping_eval_blocks": non_overlap_blocks,
                "skill_pct": round(100.0 * (1.0 - model_loss / bench_loss), 3) if bench_loss else None,
                "dm_t_stat": None,
                "p_value": None,
                "status": "insufficient_effective_blocks",
                "significance_suppressed": True,
                "significant_at_05": False,
                "significant_at_01": False,
                "suppression_reason": "insufficient_effective_blocks (N_eff < 12)",
            }

    return {
        "as_of_date": used_days[-1].isoformat(),
        "model": "vix_log_ou_pos_vov",
        "cone_tier": "vix_log_ou",
        "status": "ok",
        "n_bars": n_bars,
        "horizon_sessions": horizon,
        "current_vix_level": round(used_closes[-1], 3),
        "anchor_source": live_anchor_source,
        "anchor_vix_level": round(math.exp(live_theta), 3),
        "kappa_daily": round(kappa_live, 5),
        "half_life_sessions": round(half_life, 2),
        "term_carry_log": round(term_carry_log, 5),
        "term_carry_pct": _clamped_expm1_pct(term_carry_log),
        "leverage_sign": "positive_vov_leverage",
        "positive_vov_leverage_coeff": _VIX_POS_VOV_LEVERAGE,
        "base_vol_of_vol_daily": round(base_sd_live, 5),
        "leverage_multiplier": round(lev_mult_live, 4),
        "vol_of_vol_daily": round(sigma_vov_live, 5),
        "forecast_h_vol_of_log_vix": round(sigma_h_live, 5),
        "cone": cone_return_pct,
        "cone_return_pct": cone_return_pct,
        "cone_vix_level": cone_vix_level,
        "cvar_05_pct": cvar_05_pct,
        "cvar_95_vix_level": cvar_95_vix_level,
        "evaluation": {
            "method": QUANTILE_SCORE_VERSION,
            "forecast": "vix_log_ou_pos_vov",
            "benchmark": "zero_drift_trailing_20_log_vix_rw",
            "samples": eval_count,
            "calib_samples": calib_n,
            "effective_blocks": round(eff_blocks, 2),
            "empirical_weight": round(w_emp, 4),
            "mean_crps_model": round(sum(crps_model_list) / eval_count, 6) if eval_count else None,
            "mean_crps_bench": round(sum(crps_rw_list) / eval_count, 6) if eval_count else None,
            "coverage_80_pct": round(100.0 * cov80_hits / eval_count, 2) if eval_count else None,
            "coverage_90_pct": round(100.0 * cov90_hits / eval_count, 2) if eval_count else None,
            "diebold_mariano": dm,
        },
    }

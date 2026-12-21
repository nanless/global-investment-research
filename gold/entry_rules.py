"""Versioned gold entry criteria used by edition validation and reader explanations.

Includes both:
  1. Legacy 4-gate edition validation rules (`GoldEntryRules`, `LEGACY_RULES`, `CURRENT_RULES`,
     `rules_for_edition`) retained 100% backward-compatible for historical audits and `lint_readability.py`.
  2. User-Approved D1 Gold Dual-Track 2-Parameter Dynamic Gate (`evaluate_gold_dual_track`, W3-04):
     zero static 2.72% or 1.30x magic cliffs, +/-20% parameter-perturbation invariant.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
from typing import Any, Sequence


LOW_FEE_GOLD_CODES = ("518660", "518850")
DUAL_TRACK_SIGMA_TARGET_ANN_PCT: float = 15.0
DUAL_TRACK_A_MAX_PCT: float = 7.0
DUAL_TRACK_B_MAX_PCT: float = 8.0
DUAL_TRACK_DFII10_PIT_UPPER: float = 0.90
DUAL_TRACK_DFII10_PIT_BAND: float = 0.25
DUAL_TRACK_DFII10_DELTA60_BP: float = -25.0
DUAL_TRACK_TSMOM_FAST_DAYS: int = 60
DUAL_TRACK_TSMOM_SLOW_DAYS: int = 120


def _is_finite_num(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _clip(value: float, lo: float, hi: float) -> float:
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"Cannot clip non-finite value: {value!r}")
    return max(lo, min(hi, val))


def compute_gold_realized_vol_20d(
    gold_prices: Sequence[float],
    *,
    window: int = 20,
    annualization: float = 252.0,
) -> float:
    """Compute strictly causal 20-day annualized realized volatility (%) from gold close prices."""
    if len(gold_prices) < window + 1:
        raise ValueError(f"Need at least {window + 1} gold prices for {window}d realized vol, got {len(gold_prices)}")
    tail = [float(p) for p in gold_prices[-(window + 1) :]]
    if any(not math.isfinite(p) or p <= 0.0 for p in tail):
        raise ValueError("Gold prices must be finite and strictly positive")
    rets = [math.log(tail[i] / tail[i - 1]) for i in range(1, len(tail))]
    mean_r = sum(rets) / len(rets)
    var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    return math.sqrt(max(var, 0.0) * annualization) * 100.0


def compute_gold_tsmom_60_120(
    gold_prices: Sequence[float],
    *,
    fast_days: int = DUAL_TRACK_TSMOM_FAST_DAYS,
    slow_days: int = DUAL_TRACK_TSMOM_SLOW_DAYS,
    vol_window: int = 20,
    daily_vol_floor: float = 0.005,
) -> float:
    """Compute smooth, volatility-normalized causal TSMOM_{60/120}(t) clipped to [0, 1].

    Uses blended 60d and 120d log-return Sharpe-style z-scores:
        z_L(t) = ln(P_t / P_{t-L}) / (sigma_daily(t) * sqrt(L))
        TSMOM_{60/120}(t) = clip(0.5 * z_60 + 0.5 * z_120, 0, 1)
    Continuous and smooth across 0 (zero binary breakout cliff).
    """
    if fast_days <= 0 or slow_days <= 0:
        raise ValueError("fast_days and slow_days must be positive")
    need = max(fast_days, slow_days, vol_window) + 1
    if len(gold_prices) < need:
        raise ValueError(f"Need at least {need} gold prices for TSMOM_{fast_days}/{slow_days}, got {len(gold_prices)}")
    p_now = float(gold_prices[-1])
    p_fast = float(gold_prices[-1 - fast_days])
    p_slow = float(gold_prices[-1 - slow_days])
    if not all(math.isfinite(p) and p > 0.0 for p in (p_now, p_fast, p_slow)):
        raise ValueError("Gold prices must be finite and strictly positive")
    vol_ann_pct = compute_gold_realized_vol_20d(gold_prices, window=vol_window)
    daily_sig = max((vol_ann_pct / 100.0) / math.sqrt(252.0), daily_vol_floor)
    z_fast = math.log(p_now / p_fast) / (daily_sig * math.sqrt(fast_days))
    z_slow = math.log(p_now / p_slow) / (daily_sig * math.sqrt(slow_days))
    return _clip(0.5 * z_fast + 0.5 * z_slow, 0.0, 1.0)


def compute_dfii10_pit_stats(
    dfii10_history_lag1: Sequence[float],
    *,
    pit_window: int = 2520,
    delta_days: int = 60,
) -> dict[str, float | None]:
    """Compute strictly point-in-time (PIT) mid-rank percentile and 60d change (bp) of lagged DFII10_{t-1}.

    Parameters
    ----------
    dfii10_history_lag1:
        Chronological sequence of US 10Y TIPS real yields (%) strictly up to t-1 (lagged 1 day).
    pit_window:
        Maximum rolling lookback observations (default 2520 trading days ~= 10 years).
    delta_days:
        Lookback sessions for turning-point drop Delta_60(DFII10_{t-1}) in basis points.
    """
    vals = [float(x) for x in dfii10_history_lag1 if x is not None and not isinstance(x, bool) and math.isfinite(float(x))]
    if not vals:
        raise ValueError("dfii10_history_lag1 must contain at least one finite observation")
    window_vals = vals[-pit_window:]
    current = window_vals[-1]
    less_count = sum(1 for x in window_vals if x < current)
    eq_count = sum(1 for x in window_vals if x == current)
    q_pit = (less_count + 0.5 * eq_count) / len(window_vals)
    delta_bp = (current - vals[-1 - delta_days]) * 100.0 if len(vals) > delta_days else None
    return {
        "dfii10_lag1_pct": round(current, 4),
        "dfii10_pit_percentile": round(q_pit, 6),
        "dfii10_delta_60d_bp": round(delta_bp, 2) if delta_bp is not None else None,
        "pit_window_obs": len(window_vals),
    }


def _fail_closed_dual_track(
    *,
    invalid_fields: list[str],
    sigma_target_ann_pct: float,
    track_a_max_pct: float,
    track_b_max_pct: float,
    dfii10_pit_upper: float,
    dfii10_pit_band: float,
    delta60_bp_threshold: float,
    tsmom_fast_days: int,
    tsmom_slow_days: int,
) -> dict[str, Any]:
    return {
        "dual_track_enabled": True,
        "model_version": "D1-W3-04-2param-dynamic",
        "status": "invalid_non_finite_input",
        "invalid_fields": invalid_fields,
        "track_a_pct": 0.0,
        "track_b_pct": 0.0,
        "total_gold_cap_pct": 0.0,
        "strategic_base_active": False,
        "tactical_buy_allowed": False,
        "vol_scale": 0.0,
        "realized_vol_20d_ann_pct": None,
        "gvz_ann_pct": None,
        "effective_vol_ann_pct": None,
        "sigma_target_ann_pct": round(float(sigma_target_ann_pct), 4) if _is_finite_num(sigma_target_ann_pct) else None,
        "tsmom_60_120": None,
        "tsmom_clipped": 0.0,
        "dfii10_lag1_pct": None,
        "dfii10_pit_percentile": None,
        "dfii10_delta_60d_bp": None,
        "dfii10_macro_ramp": 0.0,
        "delta60_rescue_triggered": False,
        "macro_factor": 0.0,
        "parameters": {
            "sigma_target_ann_pct": float(sigma_target_ann_pct) if _is_finite_num(sigma_target_ann_pct) else None,
            "track_a_max_pct": float(track_a_max_pct) if _is_finite_num(track_a_max_pct) else None,
            "track_b_max_pct": float(track_b_max_pct) if _is_finite_num(track_b_max_pct) else None,
            "dfii10_pit_upper": float(dfii10_pit_upper) if _is_finite_num(dfii10_pit_upper) else None,
            "dfii10_pit_band": float(dfii10_pit_band) if _is_finite_num(dfii10_pit_band) else None,
            "delta60_bp_threshold": float(delta60_bp_threshold) if _is_finite_num(delta60_bp_threshold) else None,
            "tsmom_fast_days": int(tsmom_fast_days),
            "tsmom_slow_days": int(tsmom_slow_days),
        },
    }


def evaluate_gold_dual_track(
    *,
    realized_vol_20d_ann_pct: float | None = None,
    gvz_ann_pct: float | None = None,
    tsmom_60_120: float | None = None,
    dfii10_pit_percentile: float | None = None,
    dfii10_delta_60d_bp: float | None = None,
    gold_prices: Sequence[float] | None = None,
    dfii10_history_lag1: Sequence[float] | None = None,
    sigma_target_ann_pct: float = DUAL_TRACK_SIGMA_TARGET_ANN_PCT,
    track_a_max_pct: float = DUAL_TRACK_A_MAX_PCT,
    track_b_max_pct: float = DUAL_TRACK_B_MAX_PCT,
    dfii10_pit_upper: float = DUAL_TRACK_DFII10_PIT_UPPER,
    dfii10_pit_band: float = DUAL_TRACK_DFII10_PIT_BAND,
    delta60_bp_threshold: float = DUAL_TRACK_DFII10_DELTA60_BP,
    tsmom_fast_days: int = DUAL_TRACK_TSMOM_FAST_DAYS,
    tsmom_slow_days: int = DUAL_TRACK_TSMOM_SLOW_DAYS,
    pit_window: int = 2520,
) -> dict[str, Any]:
    """Evaluate User-Approved D1 Gold Dual-Track 2-Parameter Dynamic Gate (W3-04).

    Exact formula (zero static 2.72% or 1.30x cliffs; +/-20% parameter-perturbation invariant):
      - Vol scale:
            s_v(t) = min(1, sigma_tgt / max(sigma_hat_20(t), GVZ(t))),  sigma_tgt = 15% ann
      - Track A (Strategic Insurance Base 0-7%):
            w_A(t) = 0.07 * s_v(t)
      - Track B (Tactical Macro+Trend 0-8%):
            w_B(t) = 0.08 * s_v(t) * clip(TSMOM_{60/120}(t), 0, 1)
                     * max(clip((0.90 - q_10Y^PIT(DFII10_{t-1})) / 0.25, 0, 1),
                           0.5 * 1{Delta_60(DFII10_{t-1}) <= -25bp})

    Fail-closed guarantee: ANY non-finite (`NaN`/`Inf`) numeric input fails closed to `0.0%`
    with `status="invalid_non_finite_input"` instead of failing open to `15.0%`.
    """
    # Validate finiteness of all supplied scalars BEFORE any comparison/clip (NaN fails closed!)
    invalid_fields: list[str] = []
    for fname, fval in (
        ("realized_vol_20d_ann_pct", realized_vol_20d_ann_pct),
        ("gvz_ann_pct", gvz_ann_pct),
        ("tsmom_60_120", tsmom_60_120),
        ("dfii10_pit_percentile", dfii10_pit_percentile),
        ("dfii10_delta_60d_bp", dfii10_delta_60d_bp),
        ("sigma_target_ann_pct", sigma_target_ann_pct),
        ("track_a_max_pct", track_a_max_pct),
        ("track_b_max_pct", track_b_max_pct),
        ("dfii10_pit_upper", dfii10_pit_upper),
        ("dfii10_pit_band", dfii10_pit_band),
        ("delta60_bp_threshold", delta60_bp_threshold),
    ):
        if fval is not None and not _is_finite_num(fval):
            invalid_fields.append(fname)

    if gold_prices is not None:
        need_prices = max(int(tsmom_fast_days), int(tsmom_slow_days), 20) + 1
        tail_prices = gold_prices[-need_prices:] if len(gold_prices) >= need_prices else gold_prices
        if any(not _is_finite_num(p) for p in tail_prices):
            invalid_fields.append("gold_prices")

    if dfii10_history_lag1 is not None:
        tail_dfii = dfii10_history_lag1[-pit_window:] if pit_window > 0 else dfii10_history_lag1
        if any(x is not None and not _is_finite_num(x) for x in tail_dfii):
            invalid_fields.append("dfii10_history_lag1")

    if invalid_fields:
        return _fail_closed_dual_track(
            invalid_fields=invalid_fields,
            sigma_target_ann_pct=sigma_target_ann_pct,
            track_a_max_pct=track_a_max_pct,
            track_b_max_pct=track_b_max_pct,
            dfii10_pit_upper=dfii10_pit_upper,
            dfii10_pit_band=dfii10_pit_band,
            delta60_bp_threshold=delta60_bp_threshold,
            tsmom_fast_days=tsmom_fast_days,
            tsmom_slow_days=tsmom_slow_days,
        )

    if sigma_target_ann_pct <= 0.0:
        raise ValueError(f"sigma_target_ann_pct must be positive, got {sigma_target_ann_pct}")
    if dfii10_pit_band <= 0.0:
        raise ValueError(f"dfii10_pit_band must be positive, got {dfii10_pit_band}")

    # 1. Resolve 20-day realized vol (either directly supplied or computed causally from prices)
    vol20 = realized_vol_20d_ann_pct
    if vol20 is None and gold_prices is not None and len(gold_prices) >= 21:
        vol20 = compute_gold_realized_vol_20d(gold_prices, window=20)
    if vol20 is None:
        raise ValueError("Provide either realized_vol_20d_ann_pct or >=21 gold_prices")
    if not _is_finite_num(vol20):
        return _fail_closed_dual_track(
            invalid_fields=["vol20"],
            sigma_target_ann_pct=sigma_target_ann_pct,
            track_a_max_pct=track_a_max_pct,
            track_b_max_pct=track_b_max_pct,
            dfii10_pit_upper=dfii10_pit_upper,
            dfii10_pit_band=dfii10_pit_band,
            delta60_bp_threshold=delta60_bp_threshold,
            tsmom_fast_days=tsmom_fast_days,
            tsmom_slow_days=tsmom_slow_days,
        )
    vol20 = max(0.0, float(vol20))
    gvz = max(0.0, float(gvz_ann_pct)) if gvz_ann_pct is not None else None
    eff_vol = max(vol20, gvz if gvz is not None else 0.0)
    vol_scale = 1.0 if eff_vol <= 1e-9 else min(1.0, float(sigma_target_ann_pct) / eff_vol)

    # 2. Resolve TSMOM_{60/120}(t)
    tsmom_raw = tsmom_60_120
    if tsmom_raw is None and gold_prices is not None:
        need = max(tsmom_fast_days, tsmom_slow_days, 20) + 1
        if len(gold_prices) >= need:
            tsmom_raw = compute_gold_tsmom_60_120(
                gold_prices, fast_days=tsmom_fast_days, slow_days=tsmom_slow_days
            )
    if tsmom_raw is not None and not _is_finite_num(tsmom_raw):
        return _fail_closed_dual_track(
            invalid_fields=["tsmom_raw"],
            sigma_target_ann_pct=sigma_target_ann_pct,
            track_a_max_pct=track_a_max_pct,
            track_b_max_pct=track_b_max_pct,
            dfii10_pit_upper=dfii10_pit_upper,
            dfii10_pit_band=dfii10_pit_band,
            delta60_bp_threshold=delta60_bp_threshold,
            tsmom_fast_days=tsmom_fast_days,
            tsmom_slow_days=tsmom_slow_days,
        )
    tsmom_clipped = _clip(tsmom_raw, 0.0, 1.0) if tsmom_raw is not None else 0.0

    # 3. Resolve strictly lagged PIT percentile q_10Y^PIT(DFII10_{t-1}) and Delta_60(DFII10_{t-1})
    dfii10_lag1_pct: float | None = None
    pit_q = dfii10_pit_percentile
    d60_bp = dfii10_delta_60d_bp
    if dfii10_history_lag1 is not None and len(dfii10_history_lag1) > 0:
        stats = compute_dfii10_pit_stats(dfii10_history_lag1, pit_window=pit_window, delta_days=60)
        dfii10_lag1_pct = stats["dfii10_lag1_pct"]
        if pit_q is None:
            pit_q = stats["dfii10_pit_percentile"]
        if d60_bp is None:
            d60_bp = stats["dfii10_delta_60d_bp"]

    if (pit_q is not None and not _is_finite_num(pit_q)) or (d60_bp is not None and not _is_finite_num(d60_bp)):
        bad = [n for n, v in (("pit_q", pit_q), ("d60_bp", d60_bp)) if v is not None and not _is_finite_num(v)]
        return _fail_closed_dual_track(
            invalid_fields=bad,
            sigma_target_ann_pct=sigma_target_ann_pct,
            track_a_max_pct=track_a_max_pct,
            track_b_max_pct=track_b_max_pct,
            dfii10_pit_upper=dfii10_pit_upper,
            dfii10_pit_band=dfii10_pit_band,
            delta60_bp_threshold=delta60_bp_threshold,
            tsmom_fast_days=tsmom_fast_days,
            tsmom_slow_days=tsmom_slow_days,
        )

    # Normalize percentile gracefully if supplied on 0-100 scale instead of 0-1
    if pit_q is not None:
        pit_q = float(pit_q)
        if pit_q > 1.0 and pit_q <= 100.0:
            pit_q /= 100.0
        pit_q = _clip(pit_q, 0.0, 1.0)

    if pit_q is not None:
        macro_ramp = _clip((float(dfii10_pit_upper) - pit_q) / float(dfii10_pit_band), 0.0, 1.0)
    else:
        macro_ramp = 0.0

    delta60_rescue = (d60_bp is not None) and (float(d60_bp) <= float(delta60_bp_threshold))
    macro_factor = max(macro_ramp, 0.5 if delta60_rescue else 0.0)

    # 4. Compute Track A (Strategic Insurance Base 0-7%) and Track B (Tactical Macro+Trend 0-8%)
    track_a_pct = max(0.0, float(track_a_max_pct)) * vol_scale
    track_b_pct = max(0.0, float(track_b_max_pct)) * vol_scale * tsmom_clipped * macro_factor
    total_cap_pct = track_a_pct + track_b_pct

    return {
        "dual_track_enabled": True,
        "model_version": "D1-W3-04-2param-dynamic",
        "status": "ok",
        "track_a_pct": round(track_a_pct, 4),
        "track_b_pct": round(track_b_pct, 4),
        "total_gold_cap_pct": round(total_cap_pct, 4),
        "strategic_base_active": track_a_pct > 0.0,
        "tactical_buy_allowed": track_b_pct > 1e-6,
        "vol_scale": round(vol_scale, 6),
        "realized_vol_20d_ann_pct": round(vol20, 4),
        "gvz_ann_pct": round(gvz, 4) if gvz is not None else None,
        "effective_vol_ann_pct": round(eff_vol, 4),
        "sigma_target_ann_pct": round(float(sigma_target_ann_pct), 4),
        "tsmom_60_120": round(float(tsmom_raw), 6) if tsmom_raw is not None else None,
        "tsmom_clipped": round(tsmom_clipped, 6),
        "dfii10_lag1_pct": dfii10_lag1_pct,
        "dfii10_pit_percentile": round(pit_q, 6) if pit_q is not None else None,
        "dfii10_delta_60d_bp": round(float(d60_bp), 2) if d60_bp is not None else None,
        "dfii10_macro_ramp": round(macro_ramp, 6),
        "delta60_rescue_triggered": delta60_rescue,
        "macro_factor": round(macro_factor, 6),
        "parameters": {
            "sigma_target_ann_pct": float(sigma_target_ann_pct),
            "track_a_max_pct": float(track_a_max_pct),
            "track_b_max_pct": float(track_b_max_pct),
            "dfii10_pit_upper": float(dfii10_pit_upper),
            "dfii10_pit_band": float(dfii10_pit_band),
            "delta60_bp_threshold": float(delta60_bp_threshold),
            "tsmom_fast_days": int(tsmom_fast_days),
            "tsmom_slow_days": int(tsmom_slow_days),
        },
    }


def compute_wilder_rsi(prices: Sequence[float], *, period: int = 14) -> float | None:
    """Compute strictly causal Wilder RSI(period) from chronological positive close prices."""
    clean = [float(p) for p in prices if _is_finite_num(p) and float(p) > 0.0]
    if len(clean) < period + 1:
        return None
    deltas = [clean[i] - clean[i - 1] for i in range(1, len(clean))]
    avg_gain = sum(max(d, 0.0) for d in deltas[:period]) / period
    avg_loss = sum(max(-d, 0.0) for d in deltas[:period]) / period
    for d in deltas[period:]:
        avg_gain = (avg_gain * (period - 1) + max(d, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-d, 0.0)) / period
    if avg_loss <= 1e-12:
        return 100.0 if avg_gain > 1e-12 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def evaluate_gold_left_right_gate(
    *,
    dual_track: dict[str, Any] | None = None,
    spot_price_usd: float | None = None,
    peak_price_usd: float | None = None,
    gold_prices: Sequence[float] | None = None,
    sge_same_ts_premium_rmb: float | None = None,
    pboc_consecutive_months: int | None = None,
    cot_percentile: float | None = None,
    vix_close: float | None = None,
    spread_2y_ff_bp: float | None = None,
    tier1_passed: int = 0,
    tier1_total: int = 4,
    right_four_gates_open: bool = False,
) -> dict[str, Any]:
    """Evaluate unified Gold Dual-Track Left-Side (dip-buy / strategic base) x Right-Side (trend / tactical).

    Strict fail-closed separation:
      - Layer 0 (`hard_halted`): Systemic ATM liquidation (`VIX >= 35` & `|2Y-EFFR| >= 100bp`),
        onshore bubble (`SGE prem >= +25 RMB/g`), extreme volatility (`effective_vol >= 55%`),
        or non-finite/invalid D1 dual-track inputs ->
        locks BOTH Left & Right to 0.0% (`mode = "full_red_halt"`).
      - Layer 1 (Left-Side `Track A`, 0-7% vol-scaled, LOW-FEE PHYSICAL GOLD ETF ONLY — `518660`/`518850`,
        never high-fee physical controls or gold miners!):
        Unlocks staged 3-tranche dip-buying / strategic base when NOT hard-halted, `round(track_a, 2) > 0`,
        BOTH mandatory preconditions (`sge_bubble_cleared` and `vol_normalized`) hold, at least one price-dip
        alpha trigger (`drawdown_depth` or `oversold_exhaustion`) fires, AND continuous `left_score >= 55.0`.
        Bijective invariants guaranteed:
          - `left_buy_allowed == (left_tier in ("staged_value", "strong_dip"))`
          - `(not left_buy_allowed) == (left_buy_cap_pct == 0.0)`
      - Layer 2 (Right-Side `Track B`, 0-8% + legacy 4-gate audit):
        Governs right-side tactical chasing, lump-sum buying, and high-beta gold miners.
        When `right_four_gates_open` is False, `right_buy_allowed = False`, `right_buy_cap_pct = 0.0`,
        and `miners_right_locked = True` (never overridden by Left-Side Track A!).
    """
    dt = dual_track if isinstance(dual_track, dict) else {}
    # Never silently coerce a malformed receipt into a valid zero factor.
    bounds = {
        "track_a_pct": (0.0, DUAL_TRACK_A_MAX_PCT),
        "track_b_pct": (0.0, DUAL_TRACK_B_MAX_PCT),
        "effective_vol_ann_pct": (0.0, math.inf),
        "macro_factor": (0.0, 1.0),
        "tsmom_clipped": (0.0, 1.0),
    }
    dt = dict(dt)
    if "tsmom_clipped" not in dt:
        dt["tsmom_clipped"] = dt.get("tsmom_60_120")
    invalid = [
        key for key, (lo, hi) in bounds.items()
        if type(dt.get(key)) not in (float, int) or not _is_finite_num(dt[key])
        or not lo <= dt[key] <= hi
    ]
    for key in ("tsmom_60_120", "total_gold_cap_pct", "vol_scale", "realized_vol_20d_ann_pct",
                "gvz_ann_pct", "dfii10_pit_percentile", "dfii10_delta_60d_bp"):
        if dt.get(key) is not None and not _is_finite_num(dt[key]):
            invalid.append(key)
    if not invalid and dt.get("total_gold_cap_pct") is not None:
        total = float(dt["total_gold_cap_pct"])
        if not 0 <= total <= 15 or abs(total - dt["track_a_pct"] - dt["track_b_pct"]) > 0.011:
            invalid.append("total_gold_cap_pct")
    dt_ok = dt.get("status") == "ok" and not invalid and dt.get("dual_track_enabled", True) is True
    track_a = float(dt["track_a_pct"]) if dt_ok and _is_finite_num(dt.get("track_a_pct")) else 0.0
    track_b = float(dt["track_b_pct"]) if dt_ok and _is_finite_num(dt.get("track_b_pct")) else 0.0
    eff_vol = float(dt["effective_vol_ann_pct"]) if dt_ok and _is_finite_num(dt.get("effective_vol_ann_pct")) else None
    tsmom_val = float(dt["tsmom_clipped"]) if dt_ok and _is_finite_num(dt.get("tsmom_clipped")) else 0.0
    macro_fac = float(dt["macro_factor"]) if dt_ok and _is_finite_num(dt.get("macro_factor")) else 0.0

    # Derive strictly causal price metrics from history if available (fail-closed on any non-finite element!)
    bad_gold_prices = False
    clean_px: list[float] = []
    for p in (gold_prices or ()):
        if not _is_finite_num(p) or float(p) <= 0.0:
            bad_gold_prices = True
        else:
            clean_px.append(float(p))
    cur_px = float(spot_price_usd) if _is_finite_num(spot_price_usd) and float(spot_price_usd) > 0.0 else (clean_px[-1] if clean_px else None)
    hist_peak = max(clean_px[-252:]) if clean_px else None
    ref_peak = max(
        [v for v in (float(peak_price_usd) if _is_finite_num(peak_price_usd) and float(peak_price_usd) > 0.0 else None, hist_peak) if v is not None],
        default=None,
    )
    dd_peak_pct = round(((cur_px / ref_peak) - 1.0) * 100.0, 2) if (cur_px is not None and ref_peak and ref_peak > 0.0) else None
    rsi_14 = compute_wilder_rsi(clean_px, period=14) if len(clean_px) >= 15 else None
    dev_200d_pct = None
    if len(clean_px) >= 200 and cur_px is not None:
        ma200 = sum(clean_px[-200:]) / 200.0
        if ma200 > 0.0:
            dev_200d_pct = round(((cur_px / ma200) - 1.0) * 100.0, 2)
    z_60d = None
    if len(clean_px) >= 60 and cur_px is not None:
        win60 = [math.log(p) for p in clean_px[-60:]]
        mean60 = sum(win60) / len(win60)
        sd60 = math.sqrt(sum((x - mean60) ** 2 for x in win60) / max(1, len(win60) - 1))
        if sd60 > 1e-9:
            z_60d = round((math.log(cur_px) - mean60) / sd60, 2)

    # Layer 0: Hard Circuit-Breaker (halts BOTH Left & Right)
    halt_reasons: list[str] = []
    if bad_gold_prices:
        halt_reasons.append("黄金历史价格序列含非有限或非正数值，失效保护全锁 0%")
    for _fname, _fval in (
        ("spot_price_usd", spot_price_usd),
        ("peak_price_usd", peak_price_usd),
        ("sge_same_ts_premium_rmb", sge_same_ts_premium_rmb),
        ("vix_close", vix_close),
        ("spread_2y_ff_bp", spread_2y_ff_bp),
        ("cot_percentile", cot_percentile),
        ("pboc_consecutive_months", pboc_consecutive_months),
    ):
        if _fval is not None and not _is_finite_num(_fval):
            halt_reasons.append(f"黄金输入参数 {_fname} 非有限数（NaN/Inf），失效保护全锁 0%")
    if any(value is None for value in (sge_same_ts_premium_rmb, vix_close, spread_2y_ff_bp)):
        halt_reasons.append("同刻溢价、恐慌指数或两年利差缺少凭证，暂停新增黄金仓位")
    if dt.get("hard_halted", False) is not False:
        halt_reasons.append("黄金双轨已标记熔断，暂停两侧新增仓位")
    for value in (vix_close, spot_price_usd, peak_price_usd):
        if _is_finite_num(value) and float(value) <= 0:
            halt_reasons.append("恐慌指数或黄金价格非正，暂停新增黄金仓位")
            break
    if not dt_ok or eff_vol is None or eff_vol <= 0:
        halt_reasons.append("双轨波动率或实际利率输入未核验/异常，失效保护全锁 0%")
    vix_num = float(vix_close) if _is_finite_num(vix_close) else None
    sp_num = float(spread_2y_ff_bp) if _is_finite_num(spread_2y_ff_bp) else None
    if vix_num is not None and sp_num is not None and vix_num >= 35.0 and abs(sp_num) >= 100.0:
        halt_reasons.append(f"系统性美元流动性踩踏熔断（VIX {vix_num:.1f} ≥ 35 且 |2Y-EFFR| {sp_num:+.0f}bp ≥ 100bp）")
    sge_prem = float(sge_same_ts_premium_rmb) if _is_finite_num(sge_same_ts_premium_rmb) else None
    if sge_prem is not None and sge_prem >= 25.0:
        halt_reasons.append(f"境内金价过热泡沫熔断（上金所同刻溢价 +{sge_prem:.2f} 元/克 ≥ +25 元/克）")
    if eff_vol is not None and eff_vol >= 55.0:
        halt_reasons.append(f"黄金极端波动熔断（年化波动 {eff_vol:.1f}% ≥ 55%）")
    hard_halted = bool(halt_reasons)

    # Layer 1: 2 Mandatory Preconditions + 3 Alpha Triggers
    triggers: list[dict[str, Any]] = []
    drawdown_fired = dd_peak_pct is not None and dd_peak_pct <= -15.0
    drawdown_strong = dd_peak_pct is not None and dd_peak_pct <= -25.0
    triggers.append({
        "id": "drawdown_depth",
        "role": "alpha_trigger",
        "label": "高点深幅回撤出清",
        "fired": drawdown_fired,
        "strong": drawdown_strong,
        "reading": f"距周期高点 {dd_peak_pct:+.1f}%" if dd_peak_pct is not None else "待核",
        "threshold": "回撤 ≤ -15%（≤ -25% 为强信号）",
    })

    oversold_fired = (
        (rsi_14 is not None and rsi_14 <= 38.0)
        or (z_60d is not None and z_60d <= -1.2)
        or (dev_200d_pct is not None and dev_200d_pct <= -5.0)
    )
    oversold_strong = (rsi_14 is not None and rsi_14 <= 30.0) or (z_60d is not None and z_60d <= -1.8)
    os_parts = []
    if rsi_14 is not None:
        os_parts.append(f"RSI14={rsi_14:.1f}")
    if z_60d is not None:
        os_parts.append(f"60日Z={z_60d:+.2f}")
    if dev_200d_pct is not None:
        os_parts.append(f"偏离200日线{dev_200d_pct:+.1f}%")
    if (rsi_14 is not None and rsi_14 <= 38.0) or (z_60d is not None and z_60d <= -1.2):
        os_label = "技术超卖与情绪衰竭"
    elif dev_200d_pct is not None and dev_200d_pct <= -5.0:
        os_label = "深破200日年线折价"
    else:
        os_label = "技术超卖与均线折价"
    triggers.append({
        "id": "oversold_exhaustion",
        "role": "alpha_trigger",
        "label": os_label,
        "fired": oversold_fired,
        "strong": oversold_strong,
        "reading": " · ".join(os_parts) if os_parts else "待核",
        "threshold": "RSI14 ≤ 38 或 60日Z ≤ -1.2 或低于200日线 5%",
    })

    sge_cleared = sge_prem is not None and sge_prem <= 5.0
    triggers.append({
        "id": "sge_bubble_cleared",
        "role": "precondition",
        "label": "境内溢价泡沫出清",
        "fired": sge_cleared,
        "strong": sge_prem is not None and sge_prem <= 2.0,
        "reading": f"上金所同刻溢价 {sge_prem:+.2f} 元/克" if sge_prem is not None else "待核",
        "threshold": "同刻溢价 ≤ +5.0 元/克（≤ +2.0 近平水为强信号）",
    })

    pboc_m = int(pboc_consecutive_months) if _is_finite_num(pboc_consecutive_months) else None
    cot_p = float(cot_percentile) if _is_finite_num(cot_percentile) else None
    floor_fired = (pboc_m is not None and pboc_m >= 3) or (cot_p is not None and cot_p <= 25.0)
    floor_parts = []
    if pboc_m is not None:
        floor_parts.append(f"中国央行连增 {pboc_m} 个月")
    if cot_p is not None:
        floor_parts.append(f"CFTC持仓分位 {cot_p:.1f}%")
    triggers.append({
        "id": "central_bank_or_cot_floor",
        "role": "alpha_trigger",
        "label": "央行购金/筹码托底",
        "fired": floor_fired,
        "strong": (pboc_m is not None and pboc_m >= 12) or (cot_p is not None and cot_p <= 15.0),
        "reading": " · ".join(floor_parts) if floor_parts else "待核",
        "threshold": "央行连续增持 ≥ 3 月或 COT 分位 ≤ 25%",
    })

    vol_ok = (eff_vol is not None and eff_vol < 45.0) and vix_num is not None and 0.0 < vix_num < 30.0
    vol_parts = []
    if eff_vol is not None:
        vol_parts.append(f"有效年化波动 {eff_vol:.1f}%")
    if vix_num is not None:
        vol_parts.append(f"VIX {vix_num:.2f}")
    triggers.append({
        "id": "vol_normalized",
        "role": "precondition",
        "label": "波动率受控可分批",
        "fired": vol_ok,
        "strong": eff_vol is not None and eff_vol <= 25.0,
        "reading": " · ".join(vol_parts) if vol_parts else "待核",
        "threshold": "年化波动 < 45% 且 VIX < 30",
    })

    fired_count = sum(1 for t in triggers if t["fired"])
    preconditions_ok = sge_cleared and vol_ok
    alpha_dip_fired = drawdown_fired or oversold_fired
    # Continuous Left-Side Score (0-100)
    left_score = 0.0
    if dd_peak_pct is not None:
        left_score += _clip((-dd_peak_pct) / 35.0, 0.0, 1.0) * 32.0
    if oversold_strong:
        left_score += 22.0
    elif oversold_fired:
        left_score += 14.0
    elif rsi_14 is not None:
        left_score += _clip((52.0 - rsi_14) / 22.0, 0.0, 1.0) * 14.0
    if sge_cleared:
        left_score += 18.0 if (sge_prem is not None and sge_prem <= 2.0) else 12.0
    elif sge_prem is not None:
        left_score += _clip((15.0 - sge_prem) / 15.0, 0.0, 1.0) * 10.0
    if floor_fired:
        left_score += 16.0 if triggers[3]["strong"] else 11.0
    if vol_ok:
        left_score += 12.0 if (eff_vol is not None and eff_vol <= 25.0) else 9.0
    left_score = round(_clip(left_score, 0.0, 100.0), 1)
    if hard_halted:
        left_score = min(left_score, 20.0)

    # Bijective coupling: left_buy_allowed <=> (left_tier in ("staged_value", "strong_dip"))
    # and (not left_buy_allowed) <=> (left_buy_cap_pct == 0.0).
    left_buy_allowed = bool(
        (not hard_halted)
        and round(track_a, 2) > 0.0
        and preconditions_ok
        and alpha_dip_fired
        and left_score >= 55.0
    )
    left_buy_cap_pct = round(min(DUAL_TRACK_A_MAX_PCT, track_a), 2) if left_buy_allowed else 0.0

    if hard_halted:
        left_tier = "no_dip_knife"
        left_label = "⛔ 极端熔断禁左侧抄底"
    elif left_buy_allowed and left_score >= 72.0 and (drawdown_strong or oversold_strong or fired_count >= 4):
        left_tier = "strong_dip"
        left_label = f"🎯 明确左侧抄底区（Track A 实物金上限 {left_buy_cap_pct:.2f}%）"
    elif left_buy_allowed:
        left_tier = "staged_value"
        left_label = f"🧭 左侧价值分批区（Track A 实物金上限 {left_buy_cap_pct:.2f}%）"
    else:
        left_tier = "watch_wait"
        left_label = "⏳ 左侧未到位 · 耐心等待"

    # Layer 2: Right-Side Score (0-100)
    gate_ratio = _clip(float(tier1_passed) / max(1.0, float(tier1_total)), 0.0, 1.0)
    right_score = round(_clip(gate_ratio * 55.0 + tsmom_val * 25.0 + macro_fac * 20.0, 0.0, 100.0), 1)
    if hard_halted:
        right_score = min(right_score, 15.0)
    right_buy_allowed = bool(
        not hard_halted and right_four_gates_open is True and tier1_passed == tier1_total == 4
        and round(track_b, 2) > 0 and tsmom_val > 0 and macro_fac > 0
        and dt.get("tactical_buy_allowed", True) is True
    )
    right_buy_cap_pct = round(min(DUAL_TRACK_B_MAX_PCT, track_b), 2) if right_buy_allowed else 0.0
    if right_buy_allowed and right_score >= 72.0:
        right_tier = "right_go"
        right_label = f"🚀 右侧趋势主攻（Track B 上限 {right_buy_cap_pct:.2f}%）"
    elif right_buy_allowed:
        right_tier = "right_probe"
        right_label = f"🟡 右侧突破试探（Track B 上限 {right_buy_cap_pct:.2f}%）"
    else:
        right_tier = "right_defend"
        right_label = f"🛡️ 右侧红灯防守（{tier1_passed}/{tier1_total} 关 · 追涨与金矿锁 0%）"

    # Unified Dual-Track Mode & Staged Plan
    if hard_halted:
        mode = "full_red_halt"
        combined_label = "⛔ 双轨硬熔断 · 左右均锁 0%"
        combined_action = "；".join(halt_reasons) + "。老底仓核查风控，新资金左右双轨均严格锁定 0%。"
    elif right_buy_allowed and left_buy_allowed:
        mode = "dual_open"
        tot = round(min(DUAL_TRACK_A_MAX_PCT + DUAL_TRACK_B_MAX_PCT, left_buy_cap_pct + right_buy_cap_pct), 2)
        combined_label = f"🔥 左右共振开放（总上限 {tot:.2f}%）"
        combined_action = f"左侧实物底仓上限 {left_buy_cap_pct:.2f}%，按 30%+40%+30% 分批。右侧趋势仓上限 {right_buy_cap_pct:.2f}%，按 30%+45%+25% 分批，禁杠杆。"
    elif left_buy_allowed and not right_buy_allowed:
        mode = "left_base_only"
        t1 = round(left_buy_cap_pct * 0.30, 2)
        t2 = round(left_buy_cap_pct * 0.40, 2)
        t3 = round(left_buy_cap_pct - t1 - t2, 2)
        combined_label = f"🎯 左侧实物底仓开放（{left_buy_cap_pct:.2f}%）· 右侧追涨与金矿锁 0%"
        combined_action = (
            f"满足 {fired_count}/5 项左侧抄底条件且无境内溢价泡沫：允许空仓/轻仓者在 Track A 上限 {left_buy_cap_pct:.2f}% 内"
            f"分 3 批（{t1:.2f}% + {t2:.2f}% + {t3:.2f}%）限价低吸低费实物黄金 ETF（{"/".join(LOW_FEE_GOLD_CODES)}）；"
            f"右侧通过 {tier1_passed}/{tier1_total} 关，动量预算尚未获准，战术追涨（Track B=0%）、期货杠杆及高弹性金矿股/金矿基仍严锁 0%。"
        )
    elif right_buy_allowed:
        mode = "right_probe_only"
        combined_label = f"🟡 右侧试探开放（{right_buy_cap_pct:.2f}%）· 左侧不追贵"
        combined_action = f"右侧突破确认但左侧折价未充分，仅按右侧轨上限 {right_buy_cap_pct:.2f}% 轻仓顺势并设实际利率 60 日新高减半止损。"
    else:
        mode = "full_red_halt"
        combined_label = "🛡️ 双轨防守 · 持币等待"
        combined_action = "左侧抄底触发不足且右侧预算未获准，暂不新买黄金，等待深回撤左侧锚或右侧 4/4 关突破。"

    deep_pit_px = round(ref_peak * 0.65, 0) if (ref_peak is not None and ref_peak > 0.0) else None
    deep_pit_trig = (
        f"距周期高点回撤 ≤ -35%（约 ${deep_pit_px:,.0f}/盎司）或 RSI14 ≤ 30 / 60日Z ≤ -1.8"
        if deep_pit_px is not None
        else "距周期高点回撤 ≤ -35% 或 RSI14 ≤ 30 / 60日Z ≤ -1.8"
    )
    deep_pit_active = bool(
        left_buy_allowed
        and ((dd_peak_pct is not None and dd_peak_pct <= -35.0) or oversold_strong)
    )
    deep_pit_ladder = [
        {
            "stage": "第一档 · 左侧战略底仓区",
            "trigger": "距高点回撤至少 15% 或满足技术超卖，同时上金所同刻溢价 ≤ +5 元/克且波动率受控",
            "action": f"实物黄金 ETF 分 3 批建仓至 Track A 波动率上限（当前 {left_buy_cap_pct:.2f}%），严禁追涨与金矿",
            "active": left_buy_allowed,
        },
        {
            "stage": "第二档 · 左侧深跌复核区",
            "trigger": deep_pit_trig,
            "action": "仅复核已有左侧实物底仓额度，不增加上限，仍不碰杠杆期货",
            "active": deep_pit_active,
        },
        {
            "stage": "第三档 · 右侧顺风主攻区",
            "trigger": "右侧 4/4 关全过（实际利率回落 + 利差收敛 + 纽约收站前高）且动量预算大于零",
            "action": "解锁 Track B（0–8%）与金矿弹性仓，家庭黄金总上限 10%–15% 封顶",
            "active": right_buy_allowed,
        },
    ]

    return {
        "mode": mode,
        "hard_halted": hard_halted,
        "halt_reasons": halt_reasons,
        "left_score": left_score,
        "left_tier": left_tier,
        "left_label": left_label,
        "left_buy_allowed": left_buy_allowed,
        "left_buy_cap_pct": left_buy_cap_pct,
        "left_eligible_scope": "low_fee_physical_gold_etf_only" if left_buy_allowed else "none",
        "left_eligible_codes": list(LOW_FEE_GOLD_CODES) if left_buy_allowed else [],
        "left_triggers": triggers,
        "left_fired_count": fired_count,
        "right_score": right_score,
        "right_tier": right_tier,
        "right_label": right_label,
        "right_buy_allowed": right_buy_allowed,
        "right_buy_cap_pct": right_buy_cap_pct,
        "miners_right_locked": not right_buy_allowed,
        "combined_label": combined_label,
        "combined_action": combined_action,
        "deep_pit_ladder": deep_pit_ladder,
        "telemetry": {
            "spot_price_usd": round(cur_px, 2) if cur_px is not None else None,
            "peak_price_usd": round(ref_peak, 2) if ref_peak is not None else None,
            "drawdown_from_peak_pct": dd_peak_pct,
            "rsi_14": rsi_14,
            "z_60d": z_60d,
            "dev_200d_pct": dev_200d_pct,
            "sge_same_ts_premium_rmb": round(sge_prem, 2) if sge_prem is not None else None,
            "effective_vol_ann_pct": round(eff_vol, 2) if eff_vol is not None else None,
            "pboc_consecutive_months": pboc_m,
            "cot_percentile": round(cot_p, 1) if cot_p is not None else None,
        },
    }


@dataclass(frozen=True)
class GoldEntryRules:
    version: str
    vix_recovery_ceiling: int | None
    real_yield_limit: Decimal = Decimal("2.72")
    spread_limit_bp: int = 55
    vix_limit: int = 30
    vix_drawdown_pct: int = 10

    def vix_passes(self, value, ten_close_peak) -> bool:
        value = Decimal(str(value))
        peak = Decimal(str(ten_close_peak)) if ten_close_peak is not None else None
        below_ceiling = self.vix_recovery_ceiling is None or value < self.vix_recovery_ceiling
        return value < self.vix_limit or (
            below_ceiling and peak is not None and peak > 0 and value * 100 <= peak * (100 - self.vix_drawdown_pct)
        )

    def gate_results(self, real_yield, spread_bp, effr_current, vix_passed, breakout):
        return (
            Decimal(str(real_yield)) <= self.real_yield_limit,
            effr_current and spread_bp <= self.spread_limit_bp,
            vix_passed,
            breakout,
        )

    def descriptions(self) -> tuple[str, ...]:
        recovery = f"较最近十个已核实的日收盘峰值回落至少 {self.vix_drawdown_pct}%"
        if self.vix_recovery_ceiling is not None:
            recovery = f"读数低于 {self.vix_recovery_ceiling} 且" + recovery
        return (
            f"美国十年期实际利率官方读数不高于 {self.real_yield_limit}%。",
            f"两年期美债收益率减去已核实的有效联邦基金利率，不超过 {self.spread_limit_bp} 个基点。利率发布延迟时此关暂不通过。",
            f"恐慌指数低于 {self.vix_limit}，或{recovery}。",
            "同一数据源中，目标交易日已完成的纽约日收盘价高于前一个有效交易日的最高价。",
        )


LEGACY_RULES = GoldEntryRules("历史规则", None)
VIX_CAP_EDITION = "2026-12-01_0730"
CURRENT_RULES = GoldEntryRules(VIX_CAP_EDITION, 35)


def rules_for_edition(edition_id: str) -> GoldEntryRules:
    return CURRENT_RULES if edition_id >= VIX_CAP_EDITION else LEGACY_RULES

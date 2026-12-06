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
    except (TypeError, ValueError):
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

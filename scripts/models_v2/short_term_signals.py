"""Serious Short-Term / Swing Signal Evaluators: PEAD, Flow Crowding & Sync-iNAV TAR Arbitrage."""

from __future__ import annotations

import math
from typing import Any, Sequence


def score_pead_event(
    *,
    actual_eps: float,
    expected_eps: float,
    surprise_scale: float,
    reaction_return_pct: float,
    relative_volume: float,
) -> dict[str, Any]:
    """Score Post-Earnings Announcement Drift (PEAD) via continuous SUE + volume confirmation."""
    denom = max(abs(surprise_scale), abs(expected_eps) * 0.05, 0.01)
    sue = max(-5.0, min(5.0, (actual_eps - expected_eps) / denom))
    vol_conf = max(0.0, min(2.0, math.log1p(max(0.0, relative_volume)) / math.log(3.0)))
    aligned = (sue > 0 and reaction_return_pct > 0) or (sue < 0 and reaction_return_pct < 0)
    composite = sue * (0.65 + 0.35 * vol_conf) * (1.0 if aligned else 0.35)

    if composite >= 1.5 and aligned:
        signal = "positive_pead_drift"
    elif composite <= -1.5 and aligned:
        signal = "negative_pead_drift"
    elif not aligned and abs(sue) >= 1.5:
        signal = "fade_or_guidance_divergence"
    else:
        signal = "neutral_noise"

    return {
        "sue": round(sue, 3),
        "volume_confirmation": round(vol_conf, 3),
        "price_aligned": aligned,
        "pead_score": round(composite, 3),
        "signal": signal,
    }


def score_flow_crowding(
    *,
    southbound_5d_z: float | None = None,
    margin_5d_z: float | None = None,
    etf_flow_5d_z: float | None = None,
    cot_156w_pctile: float | None = None,
    short_interest_z: float | None = None,
) -> dict[str, Any]:
    """Combine institutional flow momentum with 3-year crowding reversal guardrails."""
    flow_inputs = [v for v in (southbound_5d_z, margin_5d_z, etf_flow_5d_z) if v is not None]
    flow_z = sum(flow_inputs) / len(flow_inputs) if flow_inputs else 0.0

    crowding_flag = "balanced"
    if cot_156w_pctile is not None:
        if cot_156w_pctile >= 90.0:
            crowding_flag = "extreme_long_crowding_reversal_risk"
        elif cot_156w_pctile <= 10.0:
            crowding_flag = "extreme_short_washout_bounce_watch"

    squeeze_watch = bool(short_interest_z is not None and short_interest_z >= 2.0 and flow_z > 0.5)
    return {
        "flow_composite_z": round(flow_z, 3),
        "cot_156w_pctile": round(cot_156w_pctile, 2) if cot_156w_pctile is not None else None,
        "crowding_regime": crowding_flag,
        "short_squeeze_watch": squeeze_watch,
    }


def sync_inav_tar_signal(
    etf_closes: Sequence[float],
    nav_series: Sequence[float],
    proxy_closes: Sequence[float],
    *,
    daily_limit_rmb: float | None = None,
    tx_cost_bps: float = 18.0,
) -> dict[str, Any]:
    """Compute synchronous proxy Fair-iNAV and Threshold AR(1) (TAR) ETF arbitrage regime.

    Eliminates time-zone lag between onshore ETF close (15:00 CST) and offshore NAV (T-1):
      fair_inav_t = nav_{t-1} * (proxy_t / proxy_{t-1})
      sync_premium_t = (etf_close_t / fair_inav_t - 1) * 100
    """
    n = min(len(etf_closes), len(nav_series), len(proxy_closes))
    if n < 8:
        raise ValueError("Need at least 8 aligned observations for sync-iNAV TAR model")

    sync_prem: list[float] = []
    for t in range(1, n):
        if nav_series[t - 1] <= 0 or proxy_closes[t - 1] <= 0 or proxy_closes[t] <= 0:
            continue
        fair_inav = nav_series[t - 1] * (proxy_closes[t] / proxy_closes[t - 1])
        sync_prem.append((etf_closes[t] / fair_inav - 1.0) * 100.0)
    if len(sync_prem) < 6:
        raise ValueError("Too few valid synchronous premium points")

    band_pct = max(0.25, (tx_cost_bps / 100.0) * 1.5)
    # Estimate outer-band AR(1) persistence phi_out: d_{t} = phi * d_{t-1} when |d_{t-1}| > band
    num = 0.0
    den = 0.0
    outer_n = 0
    for t in range(1, len(sync_prem)):
        prev = sync_prem[t - 1]
        if abs(prev) > band_pct:
            num += prev * sync_prem[t]
            den += prev * prev
            outer_n += 1
    phi_out = max(-0.5, min(1.05, num / den)) if den > 1e-12 else 0.70
    half_life_days = (
        round(-math.log(2.0) / math.log(phi_out), 2)
        if 0.0 < phi_out < 1.0
        else None
    )

    latest = sync_prem[-1]
    quota_constrained = bool(daily_limit_rmb is not None and daily_limit_rmb <= 10000.0)
    if quota_constrained and latest > band_pct:
        regime = "quota_constrained_sticky_premium"
        expected_1d_reversion_pct = 0.0
    elif latest > band_pct:
        regime = "overpriced_avoid_or_redeem_arb"
        expected_1d_reversion_pct = round(latest * (phi_out - 1.0), 3)
    elif latest < -band_pct:
        regime = "discounted_mean_reversion_watch"
        expected_1d_reversion_pct = round(latest * (phi_out - 1.0), 3)
    else:
        regime = "inside_no_arbitrage_band"
        expected_1d_reversion_pct = 0.0

    return {
        "latest_sync_premium_pct": round(latest, 3),
        "no_arb_band_pct": round(band_pct, 3),
        "outer_ar1_phi": round(phi_out, 4),
        "outer_samples": outer_n,
        "half_life_days": half_life_days,
        "quota_constrained": quota_constrained,
        "expected_1d_reversion_pct": expected_1d_reversion_pct,
        "regime": regime,
    }

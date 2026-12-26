#!/usr/bin/env python3
"""Read-only Portfolio Forward NAV & Drawdown-Protection Benchmark Engine (100% Python Stdlib).

Simulates continuous portfolio Net Asset Value (NAV) from sealed public allocation decisions
strictly at the NEXT regular session open (or next-day NAV) with realistic market frictions
(stamp duties, commissions, and configurable 2x slippage penalty).

Quantifies the exact drawdown protection difference (`static_mdd - guarded_mdd`) delivered by
the Gold Tier-0 red-light lock and Do-Not-Act / crisis-brake guardrails versus a static
buy-and-hold portfolio on identical assets and calendar window.

Strictly READ-ONLY on all repository files (zero state mutation).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.gir_core import gold_authorization, json_io
from scripts.gir_core.time_cst import now_cst_iso


# Per-market one-way friction schedule in basis points (1 bp = 0.0001).
# `base_slippage_bps` is multiplied by `slippage_mult` (default 2.0x stress slippage).
MARKET_FRICTION_BPS: dict[str, dict[str, float]] = {
    "a_share": {
        "buy_stamp_bps": 0.0,
        "sell_stamp_bps": 5.0,   # Mainland China A-share sell stamp duty 0.05%
        "commission_bps": 2.5,
        "base_slippage_bps": 8.0,
    },
    "hk_stock": {
        "buy_stamp_bps": 10.0,   # HK stock ad valorem stamp duty 0.10% per side
        "sell_stamp_bps": 10.0,
        "commission_bps": 3.5,
        "base_slippage_bps": 10.0,
    },
    "us_stock": {
        "buy_stamp_bps": 0.0,
        "sell_stamp_bps": 0.0,
        "commission_bps": 1.5,
        "base_slippage_bps": 5.0,
    },
    "gold": {
        "buy_stamp_bps": 0.0,    # Onshore physical gold ETF 0% stamp duty
        "sell_stamp_bps": 0.0,
        "commission_bps": 2.0,
        "base_slippage_bps": 6.0,
    },
    "cash": {
        "buy_stamp_bps": 0.0,
        "sell_stamp_bps": 0.0,
        "commission_bps": 0.0,
        "base_slippage_bps": 0.0,
    },
}

DEFAULT_ASSET_MARKETS: dict[str, str] = {
    "a_share": "a_share",
    "hk_stock": "hk_stock",
    "us_stock": "us_stock",
    "gold": "gold",
    "cash": "cash",
}

DEFAULT_KLINE_MAP: dict[str, str] = {
    "a_share": "idx_sh000300",
    "hk_stock": "idx_hkHSI",
    "us_stock": "idx_SPX",
    "gold": "cmd_XAU",
}

DEFAULT_STATIC_BASELINE_WEIGHTS: dict[str, float] = {
    "a_share": 0.25,
    "hk_stock": 0.15,
    "us_stock": 0.25,
    "gold": 0.15,
    "cash": 0.20,
}


@dataclass(frozen=True)
class AllocationDecision:
    """One sealed public allocation decision observed at close of `decision_date`."""

    decision_date: str
    target_weights: dict[str, float]
    gold_locked: bool = False
    do_not_act: bool = False
    crisis_brake_active: bool = False
    edition_id: str = ""


def _safe_float(val: Any) -> float | None:
    return json_io.safe_float(val)


def normalize_weights(raw: Mapping[str, float], assets: Sequence[str]) -> dict[str, float]:
    """Clamp negative weights to 0, normalize risk sleeves <= 1.0, and put remainder in `cash`."""
    cleaned: dict[str, float] = {}
    risk_sum = 0.0
    for asset in assets:
        if asset == "cash":
            continue
        w = _safe_float(raw.get(asset, 0.0)) or 0.0
        w = max(0.0, w)
        cleaned[asset] = w
        risk_sum += w
    if risk_sum > 1.0:
        for asset in list(cleaned):
            cleaned[asset] = cleaned[asset] / risk_sum
        risk_sum = 1.0
    cleaned["cash"] = max(0.0, round(1.0 - risk_sum, 10))
    return cleaned


def apply_guardrail_constraints(
    prev_weights: Mapping[str, float],
    proposed_weights: Mapping[str, float],
    *,
    gold_locked: bool = False,
    do_not_act: bool = False,
    crisis_brake_active: bool = False,
    assets: Sequence[str] = ("a_share", "hk_stock", "us_stock", "gold"),
) -> tuple[dict[str, float], str]:
    """Enforce Gold red-light mutex, Do-Not-Act guardrail, and crisis-brake cap on target weights."""
    prev_norm = normalize_weights(prev_weights, assets)
    prop_norm = normalize_weights(proposed_weights, assets)

    if do_not_act:
        # Hard do-not-act guardrail: never increase any risk sleeve; hold or de-risk only.
        out = {
            a: min(prev_norm.get(a, 0.0), prop_norm.get(a, 0.0))
            for a in assets
            if a != "cash"
        }
        return normalize_weights(out, assets), "do_not_act_hold_or_derisk"

    out = {a: prop_norm.get(a, 0.0) for a in assets if a != "cash"}
    tags: list[str] = []

    if gold_locked and "gold" in out:
        # Tier-0 red-light mutex: zero NEW gold buys (cannot exceed prior gold weight; locks to 0 if unheld).
        if out["gold"] > prev_norm.get("gold", 0.0):
            out["gold"] = prev_norm.get("gold", 0.0)
        tags.append("gold_red_light_locked")

    if crisis_brake_active:
        # Crisis brake: halve risk equity exposure and prohibit new risk additions.
        for eq in ("a_share", "hk_stock", "us_stock"):
            if eq in out:
                out[eq] = min(out[eq], prev_norm.get(eq, 0.0) * 0.50)
        tags.append("crisis_brake_derisk")

    return normalize_weights(out, assets), ("+".join(tags) if tags else "normal")


def compute_turnover_cost_rate(
    prev_weights: Mapping[str, float],
    next_weights: Mapping[str, float],
    *,
    slippage_mult: float = 2.0,
    asset_markets: Mapping[str, str] | None = None,
) -> tuple[float, dict[str, float]]:
    """Compute realistic total portfolio friction rate (fraction of NAV) including 2x slippage.

    Returns `(total_cost_rate, breakdown_dict)` where `breakdown_dict` separates
    `stamp_duty_rate`, `commission_rate`, `slippage_rate`, and `one_way_turnover`.
    """
    markets = asset_markets or DEFAULT_ASSET_MARKETS
    keys = sorted(set(prev_weights) | set(next_weights))
    stamp_total = 0.0
    comm_total = 0.0
    slip_total = 0.0
    abs_delta_sum = 0.0
    mult = max(0.0, float(slippage_mult))

    for asset in keys:
        if asset == "cash":
            continue
        delta = float(next_weights.get(asset, 0.0)) - float(prev_weights.get(asset, 0.0))
        trade_size = abs(delta)
        if trade_size <= 1e-12:
            continue
        abs_delta_sum += trade_size
        mkt = markets.get(asset, "us_stock")
        sched = MARKET_FRICTION_BPS.get(mkt, MARKET_FRICTION_BPS["us_stock"])
        stamp_bps = sched["buy_stamp_bps"] if delta > 0 else sched["sell_stamp_bps"]
        comm_bps = sched["commission_bps"]
        slip_bps = sched["base_slippage_bps"] * mult
        stamp_total += trade_size * (stamp_bps / 10_000.0)
        comm_total += trade_size * (comm_bps / 10_000.0)
        slip_total += trade_size * (slip_bps / 10_000.0)

    total_cost = stamp_total + comm_total + slip_total
    return total_cost, {
        "one_way_turnover": round(0.5 * abs_delta_sum, 6),
        "gross_trade_fraction": round(abs_delta_sum, 6),
        "stamp_duty_rate": round(stamp_total, 8),
        "commission_rate": round(comm_total, 8),
        "slippage_rate": round(slip_total, 8),
        "total_cost_rate": round(total_cost, 8),
    }


def _compute_nav_metrics(
    nav_series: Sequence[float],
    *,
    total_turnover: float,
    total_friction_rate: float,
    total_slippage_rate: float,
    trading_days_per_year: int = 252,
) -> dict[str, Any]:
    if not nav_series:
        return {
            "final_nav": 1.0,
            "total_return_pct": 0.0,
            "annualized_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "annualized_vol_pct": 0.0,
            "sharpe_ratio": 0.0,
            "calmar_ratio": 0.0,
            "total_turnover": round(total_turnover, 4),
            "total_friction_cost_pct": round(total_friction_rate * 100.0, 4),
            "slippage_cost_pct": round(total_slippage_rate * 100.0, 4),
        }
    start_nav = float(nav_series[0])
    end_nav = float(nav_series[-1])
    total_ret = (end_nav / start_nav - 1.0) if start_nav > 0 else 0.0
    n_steps = max(1, len(nav_series) - 1)
    ann_ret = ((end_nav / start_nav) ** (trading_days_per_year / n_steps) - 1.0) if (start_nav > 0 and end_nav > 0) else 0.0

    peak = start_nav
    max_dd = 0.0
    daily_rets: list[float] = []
    for idx, val in enumerate(nav_series):
        if val > peak:
            peak = val
        if peak > 0:
            dd = (peak - val) / peak
            if dd > max_dd:
                max_dd = dd
        if idx > 0 and nav_series[idx - 1] > 0:
            daily_rets.append(val / nav_series[idx - 1] - 1.0)

    if len(daily_rets) >= 2:
        mean_r = sum(daily_rets) / len(daily_rets)
        var_r = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
        ann_vol = math.sqrt(max(0.0, var_r) * trading_days_per_year)
    else:
        ann_vol = 0.0

    sharpe = (ann_ret / ann_vol) if ann_vol > 1e-9 else 0.0
    calmar = (ann_ret / max_dd) if max_dd > 1e-9 else 0.0
    return {
        "final_nav": round(end_nav, 6),
        "total_return_pct": round(total_ret * 100.0, 3),
        "annualized_return_pct": round(ann_ret * 100.0, 3),
        "max_drawdown_pct": round(max_dd * 100.0, 3),
        "annualized_vol_pct": round(ann_vol * 100.0, 3),
        "sharpe_ratio": round(sharpe, 3),
        "calmar_ratio": round(calmar, 3),
        "total_turnover": round(total_turnover, 4),
        "total_friction_cost_pct": round(total_friction_rate * 100.0, 4),
        "slippage_cost_pct": round(total_slippage_rate * 100.0, 4),
    }


def _extract_ohlc_map(bars: Sequence[Sequence[Any]]) -> dict[str, tuple[float, float]]:
    """Return `{iso_date: (open_px, close_px)}` from OHLC or flat bars."""
    out: dict[str, tuple[float, float]] = {}
    for row in bars:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        day = str(row[0])[:10]
        o_px = _safe_float(row[1])
        c_px = _safe_float(row[4])
        if c_px is None or c_px <= 0.0:
            continue
        open_eff = o_px if (o_px is not None and o_px > 0.0) else c_px
        out[day] = (open_eff, c_px)
    return out


def simulate_portfolio_forward(
    bars_by_asset: Mapping[str, Sequence[Sequence[Any]]],
    decisions: Sequence[AllocationDecision],
    *,
    static_weights: Mapping[str, float] | None = None,
    initial_nav: float = 1.0,
    slippage_mult: float = 2.0,
    cash_annual_yield_pct: float = 1.5,
    asset_markets: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run strictly causal T+1 next-open / next-NAV forward portfolio simulation.

    A decision recorded on `decision_date = d_t` takes effect strictly at the NEXT
    available trading session `d_{t+1}` open (never same-day close look-ahead).
    """
    assets = tuple(sorted(k for k in bars_by_asset if k != "cash"))
    if not assets:
        raise ValueError("bars_by_asset must include at least one investable asset")

    px_maps = {asset: _extract_ohlc_map(bars_by_asset[asset]) for asset in assets}
    common_dates = sorted(set.intersection(*(set(m) for m in px_maps.values()))) if px_maps else []
    if len(common_dates) < 2:
        raise ValueError("Insufficient aligned trading dates (need >= 2) for forward simulation")

    sorted_decisions = sorted(decisions, key=lambda d: d.decision_date)
    dec_by_date: dict[str, AllocationDecision] = {d.decision_date: d for d in sorted_decisions}

    base_static = normalize_weights(
        static_weights if static_weights is not None else (
            sorted_decisions[0].target_weights if sorted_decisions else DEFAULT_STATIC_BASELINE_WEIGHTS
        ),
        assets,
    )

    daily_cash_ret = (1.0 + float(cash_annual_yield_pct) / 100.0) ** (1.0 / 252.0) - 1.0

    # Guarded portfolio starts in cash and executes first sealed decision at next open (T+1)
    guarded_nav = float(initial_nav)
    guarded_weights = normalize_weights({}, assets)
    guarded_peak = guarded_nav
    guarded_turnover_sum = 0.0
    guarded_friction_sum = 0.0
    guarded_slippage_sum = 0.0
    guardrail_active_days = 0

    # Static buy-and-hold enters at first open after day 0 (with realistic entry friction)
    static_nav = float(initial_nav)
    static_cur_weights = normalize_weights({}, assets)
    static_peak = static_nav
    static_turnover_sum = 0.0
    static_friction_sum = 0.0
    static_slippage_sum = 0.0

    pending_decision: AllocationDecision | None = dec_by_date.get(common_dates[0])
    static_entered = False

    guarded_nav_series = [guarded_nav]
    static_nav_series = [static_nav]
    daily_records: list[dict[str, Any]] = [
        {
            "date": common_dates[0],
            "guarded_nav": round(guarded_nav, 6),
            "static_nav": round(static_nav, 6),
            "guarded_dd_pct": 0.0,
            "static_dd_pct": 0.0,
            "turnover": 0.0,
            "friction_bps": 0.0,
            "guardrail_state": "init_cash",
        }
    ]

    for idx in range(1, len(common_dates)):
        prev_day = common_dates[idx - 1]
        cur_day = common_dates[idx]

        # 1. Overnight gap from prev close -> cur open on HELD weights, drifting weights naturally
        half_cash_ret = daily_cash_ret * 0.5
        g_overnight = guarded_weights["cash"] * half_cash_ret
        s_overnight = static_cur_weights["cash"] * half_cash_ret
        open_g_vals: dict[str, float] = {"cash": max(0.0, guarded_weights["cash"] * (1.0 + half_cash_ret))}
        open_s_vals: dict[str, float] = {"cash": max(0.0, static_cur_weights["cash"] * (1.0 + half_cash_ret))}
        for asset in assets:
            prev_c = px_maps[asset][prev_day][1]
            cur_o = px_maps[asset][cur_day][0]
            gap_r = (cur_o / prev_c - 1.0) if prev_c > 0 else 0.0
            g_overnight += guarded_weights[asset] * gap_r
            s_overnight += static_cur_weights[asset] * gap_r
            open_g_vals[asset] = max(0.0, guarded_weights[asset] * (1.0 + gap_r))
            open_s_vals[asset] = max(0.0, static_cur_weights[asset] * (1.0 + gap_r))

        guarded_nav *= 1.0 + g_overnight
        static_nav *= 1.0 + s_overnight

        g_open_sum = sum(open_g_vals.values())
        s_open_sum = sum(open_s_vals.values())
        if g_open_sum > 0:
            guarded_weights = {k: v / g_open_sum for k, v in open_g_vals.items()}
        if s_open_sum > 0:
            static_cur_weights = {k: v / s_open_sum for k, v in open_s_vals.items()}

        # 2. Execute pending T-1 decision strictly at T regular open with realistic friction + 2x slippage
        step_turnover = 0.0
        step_friction = 0.0
        guardrail_state = "hold"
        if pending_decision is not None:
            next_w, guardrail_state = apply_guardrail_constraints(
                guarded_weights,
                pending_decision.target_weights,
                gold_locked=pending_decision.gold_locked,
                do_not_act=pending_decision.do_not_act,
                crisis_brake_active=pending_decision.crisis_brake_active,
                assets=assets,
            )
            cost_rate, brk = compute_turnover_cost_rate(
                guarded_weights,
                next_w,
                slippage_mult=slippage_mult,
                asset_markets=asset_markets,
            )
            guarded_nav *= max(0.0, 1.0 - cost_rate)
            guarded_weights = next_w
            step_turnover = brk["one_way_turnover"]
            step_friction = cost_rate
            guarded_turnover_sum += step_turnover
            guarded_friction_sum += cost_rate
            guarded_slippage_sum += brk["slippage_rate"]
            if guardrail_state != "normal":
                guardrail_active_days += 1
            pending_decision = None

        if not static_entered:
            s_cost, s_brk = compute_turnover_cost_rate(
                static_cur_weights,
                base_static,
                slippage_mult=slippage_mult,
                asset_markets=asset_markets,
            )
            static_nav *= max(0.0, 1.0 - s_cost)
            static_cur_weights = dict(base_static)
            static_turnover_sum += s_brk["one_way_turnover"]
            static_friction_sum += s_cost
            static_slippage_sum += s_brk["slippage_rate"]
            static_entered = True

        # 3. Intraday move from cur open -> cur close on post-execution weights
        g_intraday = guarded_weights["cash"] * (daily_cash_ret * 0.5)
        s_intraday = static_cur_weights["cash"] * (daily_cash_ret * 0.5)
        new_g_vals: dict[str, float] = {"cash": guarded_weights["cash"] * (1.0 + daily_cash_ret * 0.5)}
        new_s_vals: dict[str, float] = {"cash": static_cur_weights["cash"] * (1.0 + daily_cash_ret * 0.5)}
        for asset in assets:
            cur_o, cur_c = px_maps[asset][cur_day]
            intra_r = (cur_c / cur_o - 1.0) if cur_o > 0 else 0.0
            g_intraday += guarded_weights[asset] * intra_r
            s_intraday += static_cur_weights[asset] * intra_r
            new_g_vals[asset] = guarded_weights[asset] * (1.0 + intra_r)
            new_s_vals[asset] = static_cur_weights[asset] * (1.0 + intra_r)

        guarded_nav *= 1.0 + g_intraday
        static_nav *= 1.0 + s_intraday

        # Drift weights naturally to end-of-day mark-to-market
        g_sum = sum(new_g_vals.values())
        s_sum = sum(new_s_vals.values())
        if g_sum > 0:
            guarded_weights = {k: v / g_sum for k, v in new_g_vals.items()}
        if s_sum > 0:
            static_cur_weights = {k: v / s_sum for k, v in new_s_vals.items()}

        guarded_peak = max(guarded_peak, guarded_nav)
        static_peak = max(static_peak, static_nav)
        g_dd = (guarded_peak - guarded_nav) / guarded_peak * 100.0 if guarded_peak > 0 else 0.0
        s_dd = (static_peak - static_nav) / static_peak * 100.0 if static_peak > 0 else 0.0

        guarded_nav_series.append(guarded_nav)
        static_nav_series.append(static_nav)
        daily_records.append(
            {
                "date": cur_day,
                "guarded_nav": round(guarded_nav, 6),
                "static_nav": round(static_nav, 6),
                "guarded_dd_pct": round(g_dd, 3),
                "static_dd_pct": round(s_dd, 3),
                "turnover": round(step_turnover, 4),
                "friction_bps": round(step_friction * 10_000.0, 2),
                "guardrail_state": guardrail_state,
            }
        )

        # Queue decision closed at `cur_day` to execute strictly at NEXT open (`idx + 1`)
        if cur_day in dec_by_date:
            pending_decision = dec_by_date[cur_day]

    guarded_metrics = _compute_nav_metrics(
        guarded_nav_series,
        total_turnover=guarded_turnover_sum,
        total_friction_rate=guarded_friction_sum,
        total_slippage_rate=guarded_slippage_sum,
    )
    static_metrics = _compute_nav_metrics(
        static_nav_series,
        total_turnover=static_turnover_sum,
        total_friction_rate=static_friction_sum,
        total_slippage_rate=static_slippage_sum,
    )

    dd_protection_diff = round(
        static_metrics["max_drawdown_pct"] - guarded_metrics["max_drawdown_pct"],
        3,
    )
    excess_ret = round(
        guarded_metrics["total_return_pct"] - static_metrics["total_return_pct"],
        3,
    )

    return {
        "schema_version": "1.0.0",
        "execution_basis": "next_regular_open_t_plus_1",
        "slippage_multiplier": round(float(slippage_mult), 2),
        "cash_annual_yield_pct": round(float(cash_annual_yield_pct), 2),
        "start_date": common_dates[0],
        "end_date": common_dates[-1],
        "trading_days": len(common_dates),
        "assets": list(assets),
        "guarded_metrics": guarded_metrics,
        "static_metrics": static_metrics,
        "comparison": {
            "drawdown_protection_diff_pct": dd_protection_diff,
            "excess_return_pct": excess_ret,
            "turnover_drag_diff_pct": round(
                guarded_metrics["total_friction_cost_pct"] - static_metrics["total_friction_cost_pct"],
                4,
            ),
            "guardrail_active_days": guardrail_active_days,
        },
        "daily_nav": daily_records,
    }


def _build_public_decisions_from_repo(
    root: Path,
    bars_by_asset: Mapping[str, Sequence[Sequence[Any]]],
    *,
    vix_bars: Sequence[Sequence[Any]] = (),
    usdjpy_bars: Sequence[Sequence[Any]] = (),
    gold_red_light_active: bool = True,
) -> list[AllocationDecision]:
    """Build strictly causal public allocation decisions from sealed repository disclosures & brake rules."""
    vix_by_day = {str(b[0])[:10]: float(b[4]) for b in vix_bars if isinstance(b, list) and len(b) >= 5 and _safe_float(b[4])}
    jpy_by_day = {str(b[0])[:10]: float(b[4]) for b in usdjpy_bars if isinstance(b, list) and len(b) >= 5 and _safe_float(b[4])}
    jpy_days = sorted(jpy_by_day)

    sealed_dates: dict[str, str] = {}
    ef_dir = root / "equity/state/editorial_forecasts"
    if ef_dir.is_dir():
        for mf in sorted(ef_dir.glob("*/manuscripts.json")):
            ed = mf.parent.name
            d_str = ed[:10]
            if len(d_str) == 10:
                sealed_dates[d_str] = ed

    px_maps = {k: _extract_ohlc_map(v) for k, v in bars_by_asset.items()}
    common_dates = sorted(set.intersection(*(set(m) for m in px_maps.values()))) if px_maps else []

    decisions: list[AllocationDecision] = []
    consec_vix_gt30 = 0
    for idx, day in enumerate(common_dates):
        vix_val = vix_by_day.get(day)
        if vix_val is not None and vix_val > 30.0:
            consec_vix_gt30 += 1
        else:
            consec_vix_gt30 = 0

        jpy_3d_drop = False
        if day in jpy_by_day:
            pos = jpy_days.index(day)
            if pos >= 3 and jpy_by_day[jpy_days[pos - 3]] > 0:
                chg3 = (jpy_by_day[day] / jpy_by_day[jpy_days[pos - 3]] - 1.0) * 100.0
                jpy_3d_drop = chg3 <= -3.0

        crisis_active = (consec_vix_gt30 >= 2) or jpy_3d_drop
        # Rebalance on first session, every 20 sessions, on sealed edition dates, or whenever crisis triggers
        if idx == 0 or (idx % 20 == 0) or (day in sealed_dates) or crisis_active:
            target = dict(DEFAULT_STATIC_BASELINE_WEIGHTS)
            if gold_red_light_active:
                # Track A physical base or 0% under strict red-light mutex
                target["gold"] = 0.0
                target["cash"] = 0.35
            decisions.append(
                AllocationDecision(
                    decision_date=day,
                    target_weights=target,
                    gold_locked=gold_red_light_active,
                    do_not_act=crisis_active,
                    crisis_brake_active=crisis_active,
                    edition_id=sealed_dates.get(day, ""),
                )
            )
    return decisions


def run_repository_forward_bench(
    root: Path = REPO_ROOT,
    *,
    slippage_mult: float = 2.0,
    cash_annual_yield_pct: float = 1.5,
) -> dict[str, Any]:
    """Read-only benchmark against live repository SSOT snapshots and `equity/state/klines/core.json`."""
    repo = root.resolve()
    gold_snap = json_io.read_json(repo / "gold/data_snapshot.json")
    market_state = json_io.read_json(repo / "equity/state/market_state.json")
    core = json_io.read_json(repo / "equity/state/klines/core.json")
    series = core.get("series") if isinstance(core, dict) else {}

    gold_red_light = not gold_authorization.gold_buy_authorized(
        gold_snap,
        root=repo,
        edition=market_state.get("edition_id"),
        cutoff=market_state.get("as_of_cst"),
    )

    bars_by_asset: dict[str, list[Any]] = {}
    for asset, kid in DEFAULT_KLINE_MAP.items():
        bars = ((series or {}).get(kid) or {}).get("bars") or []
        if bars:
            bars_by_asset[asset] = bars

    vix_bars = ((series or {}).get("idx_VIX") or {}).get("bars") or []
    usdjpy_bars = ((series or {}).get("fx_USDJPY") or {}).get("bars") or []
    decisions = _build_public_decisions_from_repo(
        repo,
        bars_by_asset,
        vix_bars=vix_bars,
        usdjpy_bars=usdjpy_bars,
        gold_red_light_active=gold_red_light,
    )
    sim = simulate_portfolio_forward(
        bars_by_asset,
        decisions,
        static_weights=DEFAULT_STATIC_BASELINE_WEIGHTS,
        slippage_mult=slippage_mult,
        cash_annual_yield_pct=cash_annual_yield_pct,
    )
    return {
        "generated_at_cst": now_cst_iso(),
        "edition_id": market_state.get("edition_id"),
        "gold_red_light_active": gold_red_light,
        "decisions_evaluated": len(decisions),
        **sim,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only portfolio forward NAV & guardrail drawdown benchmark.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root directory")
    parser.add_argument("--slippage-mult", type=float, default=2.0, help="Slippage stress multiplier (default 2.0)")
    parser.add_argument("--cash-yield", type=float, default=1.5, help="Annual cash sleeve yield in pct (default 1.5)")
    parser.add_argument("--compact", action="store_true", help="Omit daily_nav array from stdout summary")
    args = parser.parse_args(argv)

    result = run_repository_forward_bench(
        args.root,
        slippage_mult=args.slippage_mult,
        cash_annual_yield_pct=args.cash_yield,
    )
    if args.compact:
        result = {k: v for k, v in result.items() if k != "daily_nav"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""4-Layer Gold, Precious Metals & Global Commodity Valuation & Probabilistic Prediction Engine.

Main entry point:
    evaluate_commodities_panoramic(
        repo_root: Path,
        include_backtest: bool = True,
        include_live_fetch: bool = False,
    ) -> dict[str, Any]

Architecture (Zero Third-Party Dependencies, Strictly Read-Only on SSOT):
  Layer 1: Gold Two-Rulers Structural Valuation (CPI-1980 anchor, Gold MCap/M2, strictly PIT
           lagged & weighted-standardized Ridge fair value without trend extrapolation,
           200w structural floor, Real Commodity Ratios sovereign faith premium, deep-bear
           tail trigger) + Hard Fail-Closed Layer-B `GoldExecutionPolicy` Mutex (zero phantom
           FV distortion, zero double-counting of CNY FX).
  Layer 2: All 17 Commodity Benchmarks (`XAU`, `GC`, `AU0`, `Au99.99`, `AuTD`, `XAG`, `SI`,
           `AG0`, `AgTD`, `XPT`, `HG`, `CU0`, `OIL`, `CL`, `SC0`, `NG`, `dce_meal`) with
           non-double-counted structural level anchors, 34-node factor bridge (with Stage-2
           credit-crisis cyclical decoupling), and stitched 520-day GJR-HAR+ACI `5d`/`20d`/`60d`
           Conformal Risk Cones with HLN finite-sample DM suppression (`effective_blocks < 4`).
  Layer 3: All 17 Gold & Commodity ETFs (13 Gold ETFs strictly inheriting `gold_locked`, plus
           4 Commodity Futures ETFs/LOFs with generalized high-premium buy-block) + 5 Related
           Resource Equity ETFs + 15 Commodity Issuers / 20 Dossier Stock Listings (incl.
           `01929.HK` Zhou Da Fu, 20/20 `dossier_present=True`).
  Layer 4: Strictly Point-in-Time Causal Walk-Forward Backtest on the 520-day archive using
           continuous L2 Ridge (`alpha=8.0`, strict lags COT +5d, EIA +5d, Real Yield +1d,
           SHFE +1d, GLD +2d; clean non-regime-switched `f_roll` and live `gld_signals` on
           `cmd_XAU`) + sorted-quantile ACI conformal cones scored via CRPS, 80%/90% coverage,
           Murphy 3-way Brier decomposition, Student-t HLN Diebold-Mariano test, and net-of-cost
           economic P&L.
"""

from __future__ import annotations

import bisect
from datetime import date, timedelta
import math
from pathlib import Path
import sys
from typing import Any, Sequence

if not __package__ or "." not in __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
# Load executable dependencies before the replay read scope. Only the
# declared commodity archive and yield CSV may be opened during evaluation.
from gold.dual_track_inputs import replay_gold_inputs, verify_gold_budget
from gold.entry_rules import (
    DUAL_TRACK_A_MAX_PCT,
    DUAL_TRACK_B_MAX_PCT,
    evaluate_gold_dual_track,
)

from . import multifactor_ridge, promotion_gate, regime_axes, risk_cones, scoring
from .commodity_factor_graph import (
    ALL_17_ETF_SPECS,
    COMMODITY_BENCHMARKS,
    COMMODITY_ETF_SPECS,
    COMMODITY_FACTOR_NODES,
    COMMODITY_STOCK_SPECS,
    GOLD_RED_LIGHT_LOCK_NODE,
    RELATED_RESOURCE_EQUITY_ETFS,
    get_target_betas,
    propagate_commodity_impulses,
)
from .commodity_state_engine import (
    GOLD_FORBIDDEN_BUY_VERBS,
    GOLD_LOCKED_ACTION_ZH,
    _first_float,
    _float_or,
    _safe_float,
    build_commodity_causal_state,
)
from .etf_inventory_helper import fund_execution_evidence, fund_execution_status

# Unified calibrated shrinkage shared identically between live cones & causal backtest
DRIFT_SHRINK: float = 0.35
VOL_SHRINK: float = 0.60

# 财政部 税务总局公告2025年第11号: non-investment (jewelry/retail) gold input-VAT deduction cut 13% -> 6%
NON_INVESTMENT_GOLD_VAT_WEDGE_PP: float = 7.0
NON_INVESTMENT_GOLD_VAT_NOTICE: str = "财政部 税务总局公告2025年第11号"
NON_INVESTMENT_GOLD_VAT_EFFECTIVE_DATE: str = "2025-11-01"


def non_investment_gold_vat_wedge_metadata() -> dict[str, Any]:
    """Structured metadata for 公告2025年第11号 7pp non-investment gold input-VAT wedge."""
    return {
        "notice": NON_INVESTMENT_GOLD_VAT_NOTICE,
        "effective_date": NON_INVESTMENT_GOLD_VAT_EFFECTIVE_DATE,
        "old_input_vat_deduction_pct": 13.0,
        "new_input_vat_deduction_pct": 6.0,
        "non_investment_vat_wedge_pp": NON_INVESTMENT_GOLD_VAT_WEDGE_PP,
        "investment_exchange_gold_exempt": True,
        "preferred_investment_channels": ("518660", "518850"),
        "note_zh": (
            "依据财政部、税务总局公告2025年第11号（2025-11-01生效），非投资用途黄金（金饰/零售加工）"
            "进项税抵扣率由13%下调至6%（税负楔子扩大7个百分点）；交易所标准投资黄金及低费黄金ETF延续免税/即征即退。"
        ),
    }


def central_bank_structural_gold_floor_pct(
    safe_reserves_points: Sequence[Sequence[Any]] | None,
    as_of_date: str | date,
    *,
    lag_days: int = 10,
    max_floor_pct: float = DUAL_TRACK_A_MAX_PCT,
) -> dict[str, Any]:
    """PIT-lagged central-bank structural gold purchase floor helper (zero look-ahead).

    Filters monthly SAFE/central-bank gold reserve observations strictly by
    `release_date = obs_date + lag_days <= as_of_date` and converts sustained net reserve
    accumulation (trailing 12m growth + consecutive monthly buying streak) into a bounded
    structural strategic floor weight in `[0.0, max_floor_pct]`.
    """
    as_of_iso = as_of_date.isoformat() if isinstance(as_of_date, date) else str(as_of_date).strip()[:10]
    lag = max(0, int(lag_days))
    cap = max(0.0, float(max_floor_pct))

    pit_by_date: dict[str, tuple[str, str, float]] = {}
    for row in safe_reserves_points or ():
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        obs_str = str(row[0]).strip()[:10]
        val = _safe_float(row[1])
        if val is None or val <= 0.0:
            continue
        try:
            obs_dt = date.fromisoformat(obs_str)
        except ValueError:
            continue
        rel_iso = (obs_dt + timedelta(days=lag)).isoformat()
        if rel_iso <= as_of_iso:
            pit_by_date[obs_str] = (obs_str, rel_iso, float(val))

    pit_rows = [pit_by_date[d] for d in sorted(pit_by_date)]
    if len(pit_rows) < 2:
        return {
            "as_of_date": as_of_iso,
            "pit_lag_days": lag,
            "observations_known": len(pit_rows),
            "latest_known_obs_date": pit_rows[-1][0] if pit_rows else None,
            "latest_release_date": pit_rows[-1][1] if pit_rows else None,
            "latest_reserves": pit_rows[-1][2] if pit_rows else None,
            "yoy_reserve_growth_pct": None,
            "period_reserve_growth_pct": None,
            "consecutive_buy_months": 0,
            "structural_floor_pct": 0.0,
            "data_status": "missing_pit_data",
        }

    # Count trailing consecutive positive monthly additions
    streak = 0
    for i in range(len(pit_rows) - 1, 0, -1):
        if pit_rows[i][2] > pit_rows[i - 1][2] + 1e-9:
            streak += 1
        else:
            break

    lookback_idx = max(0, len(pit_rows) - 13)
    base_obs_dt = date.fromisoformat(pit_rows[lookback_idx][0])
    cur_obs_dt = date.fromisoformat(pit_rows[-1][0])
    span_days = (cur_obs_dt - base_obs_dt).days
    is_yoy_span = span_days >= 300  # >= 10 calendar months (min 303d across Feb vs <= 276d for 9m)
    base_val = pit_rows[lookback_idx][2]
    cur_val = pit_rows[-1][2]
    period_growth_pct = ((cur_val / base_val) - 1.0) * 100.0 if base_val > 0.0 else 0.0

    # Smooth monotonic mapping: active buying streak (0..6m -> 0..0.55) + growth pace (0..10% -> 0..0.45)
    streak_score = min(1.0, streak / 6.0)
    growth_score = max(0.0, min(1.0, period_growth_pct / 10.0))
    intensity = 0.55 * streak_score + 0.45 * growth_score
    # Zero floor if central bank is actively net selling over trailing window
    if period_growth_pct < -0.5 and streak == 0:
        intensity = 0.0
    floor_pct = round(max(0.0, min(cap, cap * intensity)), 3)

    return {
        "as_of_date": as_of_iso,
        "pit_lag_days": lag,
        "observations_known": len(pit_rows),
        "latest_known_obs_date": pit_rows[-1][0],
        "latest_release_date": pit_rows[-1][1],
        "latest_reserves": round(cur_val, 3),
        "yoy_reserve_growth_pct": round(period_growth_pct, 3) if is_yoy_span else None,
        "period_reserve_growth_pct": round(period_growth_pct, 3),
        "consecutive_buy_months": streak,
        "structural_floor_pct": floor_pct,
        "data_status": "pit_verified",
    }


def crack_spread_321_seasonal_z(
    wti_bbl: float,
    rbob_gal: float,
    ho_gal: float,
    *,
    history_321_same_week: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Compute exact 3-2-1 refining crack spread ($/bbl) and 5-year same-week seasonal Z-score.

    Formula:
        Crack_321 ($/bbl) = (2 * 42 * RBOB_gal + 1 * 42 * HO_gal - 3 * WTI_bbl) / 3
    """
    wti = _safe_float(wti_bbl)
    rbob = _safe_float(rbob_gal)
    ho = _safe_float(ho_gal)
    if wti is None or rbob is None or ho is None or wti <= 0.0 or rbob < 0.0 or ho < 0.0:
        raise ValueError("WTI must be positive finite and RBOB/HO must be non-negative finite")

    crack_321 = (2.0 * 42.0 * rbob + 1.0 * 42.0 * ho - 3.0 * wti) / 3.0
    seasonal_mean: float | None = None
    seasonal_sd: float | None = None
    seasonal_z: float | None = None
    hist_n = 0
    if history_321_same_week is not None:
        clean_hist = [float(v) for v in history_321_same_week if _safe_float(v) is not None]
        hist_n = len(clean_hist)
        if hist_n >= 3:
            mu = sum(clean_hist) / hist_n
            sd = math.sqrt(sum((x - mu) ** 2 for x in clean_hist) / max(1, hist_n - 1))
            seasonal_mean = round(mu, 4)
            seasonal_sd = round(sd, 4)
            seasonal_z = round((crack_321 - mu) / sd, 4) if sd > 1e-9 else 0.0

    return {
        "wti_usd_bbl": round(wti, 4),
        "rbob_usd_gal": round(rbob, 4),
        "ho_usd_gal": round(ho, 4),
        "crack_321_usd_bbl": round(crack_321, 4),
        "seasonal_history_n": hist_n,
        "seasonal_5y_mean_usd_bbl": seasonal_mean,
        "seasonal_5y_sd_usd_bbl": seasonal_sd,
        "seasonal_z": seasonal_z,
        "status": "seasonal_z_available" if seasonal_z is not None else "spot_crack_only",
    }


def piecewise_linear_cot_crowding(
    cot_net_current: float,
    cot_history: Sequence[float],
    *,
    lower_knot: float = 15.0,
    upper_knot: float = 85.0,
    max_magnitude: float = 1.0,
) -> dict[str, Any]:
    """Smooth continuous piecewise-linear COT crowding score (zero binary step cliffs).

    Maps empirical COT net-position percentile `pct in [0, 100]` continuously and monotonically
    to `[-max_magnitude, +max_magnitude]`:
      - `pct == 50` -> `0.0` (neutral)
      - `[lower_knot, upper_knot]` -> gentle linear slope (`+0.25*M` at `lower_knot` to `-0.25*M` at `upper_knot`)
      - `[0, lower_knot)` -> steeper contrarian bullish ramp up to `+M` at `pct == 0`
      - `(upper_knot, 100]` -> steeper contrarian bearish ramp down to `-M` at `pct == 100`
    """
    cur = _safe_float(cot_net_current)
    if cur is None:
        raise ValueError("cot_net_current must be finite")
    clean = [float(x) for x in cot_history if _safe_float(x) is not None]
    if not clean:
        raise ValueError("cot_history must contain at least one finite observation")
    lo_k = float(lower_knot)
    hi_k = float(upper_knot)
    mag = float(max_magnitude)
    if not (0.0 < lo_k < 50.0 < hi_k < 100.0) or mag <= 0.0:
        raise ValueError("Require 0 < lower_knot < 50 < upper_knot < 100 and max_magnitude > 0")

    # Mid-rank empirical percentile avoids tie bias on flat/repeated COT observations
    below = sum(1 for x in clean if x < cur)
    equal = sum(1 for x in clean if x == cur)
    pct = 100.0 * (below + 0.5 * equal) / len(clean)
    pct = max(0.0, min(100.0, pct))

    mid_mag = 0.25 * mag
    if pct <= lo_k:
        frac = (lo_k - pct) / lo_k
        score = mid_mag + (mag - mid_mag) * frac
        zone = "oversold_contrarian_bullish"
    elif pct < 50.0:
        score = mid_mag * ((50.0 - pct) / (50.0 - lo_k))
        zone = "neutral_mild_bullish"
    elif pct <= hi_k:
        score = -mid_mag * ((pct - 50.0) / (hi_k - 50.0))
        zone = "neutral_mild_bearish"
    else:
        frac = (pct - hi_k) / (100.0 - hi_k)
        score = -(mid_mag + (mag - mid_mag) * frac)
        zone = "crowded_contrarian_bearish"

    return {
        "cot_net_current": round(cur, 2),
        "history_len": len(clean),
        "cot_percentile": round(pct, 3),
        "crowding_score": round(score, 6),
        "zone": zone,
        "lower_knot": lo_k,
        "upper_knot": hi_k,
    }


def dual_contract_soymeal_roll_pct(
    front_price: float | None,
    deferred_price: float | None,
    months_apart: float | None,
) -> dict[str, Any]:
    """Verified dual-contract DCE soybean meal (`159985`/`dce_meal`) annualized roll yield.

    Strictly returns `roll_yield_ann_pct=None` and `roll_verified=False` whenever either
    contract leg or spacing is unavailable (never fabricates static 4.20% assumptions).
    """
    fp = _safe_float(front_price)
    dp = _safe_float(deferred_price)
    ma = _safe_float(months_apart)
    if fp is None or dp is None or ma is None or fp <= 0.0 or dp <= 0.0 or ma < 0.1:
        return {
            "front_price": fp,
            "deferred_price": dp,
            "months_apart": ma,
            "roll_yield_ann_pct": None,
            "roll_verified": False,
            "curve_structure": "unverified",
            "note_zh": "大商所豆粕缺少有效双合约(近月/远月间隔须≥0.1月)验证展期曲线，展期收益率留空待核（已禁用静态4.20%假设）",
        }
    log_ann = (12.0 / ma) * math.log(fp / dp)
    if not math.isfinite(log_ann) or log_ann > 700.0:
        return {
            "front_price": round(fp, 4),
            "deferred_price": round(dp, 4),
            "months_apart": round(ma, 4),
            "roll_yield_ann_pct": None,
            "roll_verified": False,
            "curve_structure": "unverified",
            "note_zh": "大商所豆粕近远月合约年化展期指数溢出，展期收益率留空待核",
        }
    roll = math.expm1(log_ann) * 100.0
    structure = "backwardation" if roll > 1e-9 else ("contango" if roll < -1e-9 else "flat")
    return {
        "front_price": round(fp, 4),
        "deferred_price": round(dp, 4),
        "months_apart": round(ma, 4),
        "roll_yield_ann_pct": round(roll, 2),
        "roll_verified": True,
        "curve_structure": structure,
        "note_zh": None,
    }

# Strict causal publication lags (calendar days)
LAG_COT_DAYS: int = 5
LAG_EIA_INV_DAYS: int = 5
LAG_REAL_YIELD_DAYS: int = 1
LAG_SHFE_DAYS: int = 1
LAG_GLD_DAYS: int = 2

# Benchmark -> (COT id, SHFE product or None, auxiliary scarcity/flow key or None)
# H4: cmd_XAU routes cleanly to live gld_signals (+2d lag), while cmd_AU0 uses SHFE au curve/warehouse!
BACKTEST_FEATURE_MAP: dict[str, tuple[str | None, str | None, str | None]] = {
    "cmd_XAU": ("cot_088691", None, "gld_signals"),
    "cmd_AU0": ("cot_088691", "au", None),
    "cmd_XAG": ("cot_084691", "ag", None),
    "cmd_CU0": ("cot_085692", "cu", None),
    "cmd_HG": ("cot_085692", "cu", None),
    "cmd_OIL": ("cot_067651", "sc", None),
    "cmd_SC0": ("cot_067651", "sc", None),
    "cmd_NG": ("cot_023651", None, "gas_inventory"),
    "dce_meal": ("cot_026603", None, None),
}


# ---------------------------------------------------------------------------
# 1. Shared Stats, Realized Betas & Exact O(N) Incremental Conformal Cone Engine
# ---------------------------------------------------------------------------

def _mispricing_label(score_pct: float | None) -> str:
    if score_pct is None:
        return "估值待核"
    if score_pct >= 12.0:
        return "明显低估"
    if score_pct >= 4.0:
        return "偏低具安全边际"
    if score_pct > -5.0:
        return "合理中性"
    if score_pct > -14.0:
        return "偏贵需控仓"
    return "明显高估警戒"


def _bars_stats(bars: Sequence[Sequence[Any]]) -> dict[str, Any]:
    closes = [float(b[4]) for b in bars if len(b) >= 5 and _safe_float(b[4]) is not None and float(b[4]) > 0]
    if not closes:
        return {"n": 0, "last": None, "as_of": None, "chg_1d_pct": None, "ret_20d_pct": None, "ann_vol_pct": None, "ma200": None}
    last = closes[-1]
    chg_1d = ((last / closes[-2]) - 1.0) * 100.0 if len(closes) >= 2 else None
    ret_20d = ((last / closes[-21]) - 1.0) * 100.0 if len(closes) >= 21 else None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(max(1, len(closes) - 150), len(closes))]
    if len(rets) >= 10:
        mu = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1)) * math.sqrt(252.0) * 100.0
    else:
        sd = None
    ma200 = (sum(closes[-200:]) / 200.0) if len(closes) >= 200 else (sum(closes) / len(closes))
    return {
        "n": len(closes),
        "last": round(last, 4),
        "as_of": str(bars[-1][0]),
        "chg_1d_pct": round(chg_1d, 2) if chg_1d is not None else None,
        "ret_20d_pct": round(ret_20d, 2) if ret_20d is not None else None,
        "ann_vol_pct": round(sd, 2) if sd is not None else None,
        "ma200": round(ma200, 4),
        "min_150d": round(min(closes[-150:]), 4),
        "max_150d": round(max(closes[-150:]), 4),
    }


def _realized_beta_corr(
    target_bars: Sequence[Sequence[Any]],
    ref_bars: Sequence[Sequence[Any]],
) -> tuple[float | None, float | None]:
    """Compute realized OLS beta & Pearson correlation on aligned overlapping log returns."""
    t_map = {str(b[0])[:10]: float(b[4]) for b in target_bars if len(b) >= 5 and float(b[4]) > 0}
    r_map = {str(b[0])[:10]: float(b[4]) for b in ref_bars if len(b) >= 5 and float(b[4]) > 0}
    common = sorted(set(t_map) & set(r_map))
    if len(common) < 30:
        return None, None
    ty = [math.log(t_map[common[i]] / t_map[common[i - 1]]) for i in range(1, len(common))]
    rx = [math.log(r_map[common[i]] / r_map[common[i - 1]]) for i in range(1, len(common))]
    n = len(ty)
    mx, my = sum(rx) / n, sum(ty) / n
    sxx = sum((x - mx) ** 2 for x in rx)
    syy = sum((y - my) ** 2 for y in ty)
    sxy = sum((x - mx) * (y - my) for x, y in zip(rx, ty))
    if sxx <= 1e-12 or syy <= 1e-12:
        return None, None
    return round(sxy / sxx, 3), round(sxy / math.sqrt(sxx * syy), 3)


def _fast_walkforward_conformal_cone(
    bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    min_train: int = 55,
    calib_window: int = 120,
    alpha: float = 0.5,
) -> dict[str, Any] | None:
    """Exact O(N) incremental Cholesky-Ridge GJR-HAR + ACI conformal risk cone with HLN DM suppression."""
    if len(bars) < max(25, min_train) + horizon + 12:
        return None
    rv, rets = risk_cones.rogers_satchell_daily_var(bars)
    n = len(rv)
    start_idx = max(22, min_train)
    if n <= start_idx + horizon + 10:
        return None

    ps_rv = [0.0] * (n + 1)
    ps_ret = [0.0] * (n + 1)
    for i in range(n):
        ps_rv[i + 1] = ps_rv[i] + rv[i]
        ps_ret[i + 1] = ps_ret[i] + rets[i]

    feats_all: list[list[float] | None] = [None] * n
    for idx in range(22, n):
        rv_d = rv[idx]
        rv_w = (ps_rv[idx + 1] - ps_rv[idx - 4]) / 5.0
        rv_m = (ps_rv[idx + 1] - ps_rv[idx - 21]) / 22.0
        rv_neg = rv_d if rets[idx] < 0.0 else 0.0
        feats_all[idx] = [1.0, math.sqrt(rv_d), math.sqrt(rv_w), math.sqrt(rv_m), math.sqrt(rv_neg)]

    h_rets: list[float | None] = [None] * n
    h_vols: list[float | None] = [None] * n
    for t in range(n - horizon):
        h_rets[t] = ps_ret[t + 1 + horizon] - ps_ret[t + 1]
        h_vols[t] = math.sqrt(max(1e-8, ps_rv[t + 1 + horizon] - ps_rv[t + 1]))

    p = 5
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    next_train_u = 22
    train_count = 0

    realized_residuals: list[float] = []
    pending_maturity: list[tuple[int, float, float | None, tuple[float, ...] | None]] = []
    dtaci = risk_cones.DtACIState(horizon=horizon)
    crps_model_list: list[float] = []
    crps_bench_list: list[float] = []
    pit_u_values: list[float] = []
    cov80_hits = 0
    cov90_hits = 0
    eval_count = 0
    latest_sigma_hat = 0.0
    latest_weights: list[float] | None = None

    for t in range(start_idx, n):
        if pending_maturity:
            still_pending: list[tuple[int, float, float | None, tuple[float, ...] | None]] = []
            for settle_idx, z_val, r80_base, issued_scales in pending_maturity:
                if settle_idx <= t:
                    realized_residuals.append(z_val)
                    eff_blocks_now = min(len(realized_residuals), calib_window) / max(1.0, float(horizon))
                    if eff_blocks_now >= 15.0 and r80_base is not None and issued_scales is not None:
                        dtaci.update(abs(z_val), r80_base, issued_scales)
                else:
                    still_pending.append((settle_idx, z_val, r80_base, issued_scales))
            pending_maturity = still_pending

        train_end = t - horizon
        while next_train_u <= train_end:
            row = feats_all[next_train_u]
            y_u = h_vols[next_train_u]
            if row is not None and y_u is not None:
                for j in range(p):
                    rj = row[j]
                    xty[j] += rj * y_u
                    for k in range(j, p):
                        xtx[j][k] += rj * row[k]
                train_count += 1
            next_train_u += 1

        if train_count < 25:
            continue

        if latest_weights is None or (t - start_idx) % 5 == 0 or t == n - 1:
            mat = [[0.0] * p for _ in range(p)]
            for j in range(p):
                for k in range(j, p):
                    mat[j][k] = xtx[j][k]
                    mat[k][j] = xtx[j][k]
                mat[j][j] += 1e-9 if j == 0 else alpha
            latest_weights = multifactor_ridge.cholesky_solve(mat, xty)

        feats = feats_all[t]
        assert feats is not None
        pred_vol = sum(w * x for w, x in zip(latest_weights, feats))
        trailing_h_vol = math.sqrt(max(1e-8, horizon * ((ps_rv[t + 1] - ps_rv[t - 21]) / 22.0)))
        sigma_hat = max(0.25 * trailing_h_vol, min(3.0 * trailing_h_vol, pred_vol))
        latest_sigma_hat = sigma_hat

        if t < n - horizon:
            realized_r = float(h_rets[t])  # type: ignore[arg-type]
            r80_base_q: float | None = None
            scales_q: tuple[float, ...] | None = None
            if len(realized_residuals) >= 15:
                window_z = realized_residuals[-calib_window:]
                base_qz, _ = risk_cones.symmetric_conformal_quantiles(window_z, horizon=horizon, aci_scale=1.0)
                r80_base_q = base_qz[0.90]
                scales_q = dtaci.snapshot_log_scales()
                active_scale = dtaci.aci_scale
                q_z = {q: base_qz[q] * active_scale for q in risk_cones.QUANTILE_LEVELS}
                q_map = {q: q_z[q] * sigma_hat for q in risk_cones.QUANTILE_LEVELS}
                crps_m = scoring.crps_from_quantiles(realized_r, q_map)
                pit_u_values.append(round(scoring.pit_cdf_from_quantiles(realized_r, q_map), 6))
                past_20 = rets[max(0, t - 19) : t + 1]
                mu_20 = sum(past_20) / len(past_20)
                sd_20 = math.sqrt(max(1e-8, sum((r - mu_20) ** 2 for r in past_20) / max(1, len(past_20) - 1)))
                crps_b = scoring.gaussian_quantile_score(realized_r, 0.0, sd_20 * math.sqrt(horizon))
                crps_model_list.append(crps_m)
                crps_bench_list.append(crps_b)
                if q_map[0.10] <= realized_r <= q_map[0.90]:
                    cov80_hits += 1
                if q_map[0.05] <= realized_r <= q_map[0.95]:
                    cov90_hits += 1
                eval_count += 1
            if sigma_hat > 1e-8:
                raw_z = realized_r / sigma_hat
                z_w = max(-8.0, min(8.0, raw_z)) if math.isfinite(raw_z) else 0.0
                pending_maturity.append((t + horizon, z_w, r80_base_q, scales_q))

    if latest_sigma_hat <= 0:
        return None

    calib_z = realized_residuals[-calib_window:]
    live_qz, cvar05_z = risk_cones.symmetric_conformal_quantiles(calib_z, horizon=horizon, aci_scale=dtaci.aci_scale)
    def _safe_exp_pct(log_ret: float) -> float:
        if not math.isfinite(log_ret):
            return 0.0
        return round((math.exp(max(-5.0, min(5.0, log_ret))) - 1.0) * 100.0, 3)

    live_quantiles_pct = {
        f"p{int(q * 100):02d}": _safe_exp_pct(live_qz[q] * latest_sigma_hat)
        for q in risk_cones.QUANTILE_LEVELS
    }
    cvar05_pct = _safe_exp_pct(cvar05_z * latest_sigma_hat)
    if len(crps_model_list) >= 5:
        dm = scoring.diebold_mariano(crps_model_list, crps_bench_list, horizon=horizon)
    else:
        n_obs = len(crps_model_list)
        dm = {
            "n": n_obs,
            "horizon": horizon,
            "effective_blocks": round(n_obs / max(1.0, float(horizon)), 4),
            "non_overlapping_eval_blocks": n_obs // max(1, int(horizon)),
            "df": 0,
            "hln_factor": None,
            "variance_method": None,
            "mean_loss_diff": None,
            "hac_se": None,
            "dm_t_stat": None,
            "p_value": None,
            "skill_pct": 0.0,
            "status": "insufficient_effective_blocks",
            "significance_suppressed": True,
            "significant_at_05": False,
            "significant_at_01": False,
            "suppression_reason": "insufficient_samples (n < 5)",
        }

    return {
        "as_of_date": str(bars[-1][0]),
        "horizon_sessions": horizon,
        "bars_used": len(bars),
        "forecast_h_vol_pct": round(latest_sigma_hat * 100.0, 3),
        "forecast_ann_vol_pct": round(latest_sigma_hat * math.sqrt(252.0 / horizon) * 100.0, 2),
        "cone_return_pct": live_quantiles_pct,
        "cvar_05_pct": cvar05_pct,
        "evaluation": {
            "samples": eval_count,
            "effective_blocks": dm["effective_blocks"],
            "mean_crps_model": round(sum(crps_model_list) / eval_count, 6) if eval_count else None,
            "mean_crps_bench": round(sum(crps_bench_list) / eval_count, 6) if eval_count else None,
            "coverage_80_pct": round(100.0 * cov80_hits / eval_count, 2) if eval_count else None,
            "coverage_90_pct": round(100.0 * cov90_hits / eval_count, 2) if eval_count else None,
            "pit_u_values": pit_u_values,
            "diebold_mariano": dm,
        },
    }


def _apply_factor_to_cone(
    base_cone: dict[str, Any] | None,
    *,
    horizon: int,
    drift_pct: float,
    vol_mult: float,
    tail_skew: float,
    scale_mult: float = 1.0,
    source_note: str = "native",
    direction_mode: str = "vol_only",
) -> dict[str, Any] | None:
    """Delegate to canonical `risk_cones.apply_factor_to_cone` with fail-closed `vol_only` lock."""
    res = risk_cones.apply_factor_to_cone(
        base_cone,
        horizon=horizon,
        drift_pct=drift_pct,
        vol_mult=vol_mult,
        tail_skew=tail_skew,
        direction_mode=direction_mode,
        drift_shrink=DRIFT_SHRINK,
        vol_shrink=VOL_SHRINK,
        scale_mult=scale_mult,
        source_note=source_note,
    )
    if res is None:
        return None
    ev = (base_cone or {}).get("evaluation") or {}
    dm = ev.get("diebold_mariano") or {}
    po = res["price_only"]
    po["dm_t_stat"] = None if dm.get("significance_suppressed") else dm.get("dm_t_stat")
    po["dm_p_value"] = None if dm.get("significance_suppressed") else dm.get("p_value")
    po["dm_df"] = dm.get("df")
    po["dm_status"] = dm.get("status")
    po["dm_significance_suppressed"] = dm.get("significance_suppressed")
    po["dm_suppressed_reason"] = dm.get("suppression_reason")
    res["factor_adjusted"]["zero_5d_drift_enforced"] = horizon <= 5
    return res


# ---------------------------------------------------------------------------
# 3. Layer 1: Gold Two-Rulers Valuation & Standardized Lagged PIT Ridge (H2 + H5)
# ---------------------------------------------------------------------------

def _lagged_lookup(
    dates: Sequence[str],
    values: Sequence[float],
    as_of_iso: str,
    lag_days: int,
) -> tuple[int, float | None]:
    """Strictly causal lagged lookup: returns latest index with `date <= as_of - lag_days`."""
    if not dates:
        return -1, None
    cutoff = (date.fromisoformat(as_of_iso) - timedelta(days=lag_days)).isoformat()
    idx = bisect.bisect_right(dates, cutoff) - 1
    if idx < 0:
        return -1, None
    return idx, values[idx]


def _fit_gold_pit_ridge_fair_value(
    xau_bars: Sequence[Sequence[Any]],
    real_yield_pts: Sequence[tuple[str, float]],
    safe_reserves: dict[str, Any] | None,
    *,
    as_of_date: str | None = None,
    decay_lambda: float = 0.992,
    alpha: float = 2.5,
) -> dict[str, Any]:
    """Strictly PIT exponentially-weighted, predictor-standardized Ridge model without trend extrapolation.

    Fixes H2 completely:
      1. Truncates ALL inputs `<= as_of_date`.
      2. Applies strict `+1d` publication lag (`LAG_REAL_YIELD_DAYS = 1`) to `DFII10`.
      3. Drops deterministic `time_trend` (zero collinear bull extrapolation!).
      4. Uses SAFE-covered overlap (with +10d release lag) so zero-padding never distorts `beta_safe_cb`.
      5. Weighted-standardizes `[DFII10, SAFE_pct]` to unit weighted variance BEFORE L2 Ridge so both
         predictors are penalized symmetrically, then reports both standardized & economic-unit betas.
    """
    xau_clean = [
        (str(b[0])[:10], float(b[4]))
        for b in xau_bars
        if len(b) >= 5 and _safe_float(b[4]) is not None and float(b[4]) > 0
        and (as_of_date is None or str(b[0])[:10] <= as_of_date)
    ]
    xau_clean.sort(key=lambda x: x[0])

    ry_clean = [
        (str(d)[:10], float(v))
        for d, v in real_yield_pts
        if as_of_date is None or str(d)[:10] <= as_of_date
    ]
    ry_clean.sort(key=lambda x: x[0])
    ry_dates = [r[0] for r in ry_clean]
    ry_vals = [r[1] for r in ry_clean]

    safe_pts: list[tuple[str, float]] = []
    for row in (safe_reserves or {}).get("points") or []:
        if isinstance(row, list) and len(row) >= 2:
            d_obs = date.fromisoformat(str(row[0])[:10])
            d_rel = (d_obs + timedelta(days=10)).isoformat()
            if as_of_date is None or d_rel <= as_of_date:
                safe_pts.append((d_rel, float(row[1])))
    safe_pts.sort(key=lambda x: x[0])
    safe_dates = [p[0] for p in safe_pts]
    safe_vals = [p[1] for p in safe_pts]
    safe_start = safe_dates[0] if safe_dates else None

    # Build strictly lagged sample aligned on SAFE-covered overlap (no 0.0 backfill jump!)
    raw_obs: list[tuple[str, float, float, float]] = []
    for d, px in xau_clean:
        if safe_start is not None and d < safe_start:
            continue
        _, ry_v = _lagged_lookup(ry_dates, ry_vals, d, LAG_REAL_YIELD_DAYS)
        if ry_v is None:
            continue
        if safe_dates:
            idx_s = bisect.bisect_right(safe_dates, d) - 1
            if idx_s < 0:
                continue
            s_v = safe_vals[idx_s]
        else:
            s_v = 7500.0
        raw_obs.append((d, ry_v, s_v, math.log(px)))

    # Fallback if SAFE window is too short under an early historical as_of_override
    if len(raw_obs) < 40:
        raw_obs = []
        earliest_safe = safe_vals[0] if safe_vals else 7500.0
        for d, px in xau_clean:
            _, ry_v = _lagged_lookup(ry_dates, ry_vals, d, LAG_REAL_YIELD_DAYS)
            if ry_v is None:
                continue
            idx_s = bisect.bisect_right(safe_dates, d) - 1 if safe_dates else -1
            s_v = safe_vals[idx_s] if idx_s >= 0 else earliest_safe
            raw_obs.append((d, ry_v, s_v, math.log(px)))

    n = len(raw_obs)
    if n < 30:
        return {
            "ridge_fair_value_usd": None,
            "sample_days": n,
            "sample_start": raw_obs[0][0] if raw_obs else None,
            "sample_end": raw_obs[-1][0] if raw_obs else None,
            "r2_weighted": None,
        }

    # Exponential recency weights
    wts = [decay_lambda ** (n - 1 - i) for i in range(n)]
    sum_w = sum(wts)

    # Weighted standardization of predictors [DFII10, log(SAFE)] before L2 Ridge
    ry_vec = [r[1] for r in raw_obs]
    sf_vec = [math.log(max(1.0, r[2])) * 100.0 for r in raw_obs]  # 1 unit = +1% SAFE reserves
    y_vec = [r[3] for r in raw_obs]

    mu_ry = sum(w * x for w, x in zip(wts, ry_vec)) / sum_w
    mu_sf = sum(w * x for w, x in zip(wts, sf_vec)) / sum_w
    sd_ry = math.sqrt(max(1e-12, sum(w * (x - mu_ry) ** 2 for w, x in zip(wts, ry_vec)) / sum_w))
    sd_sf = math.sqrt(max(1e-12, sum(w * (x - mu_sf) ** 2 for w, x in zip(wts, sf_vec)) / sum_w))

    has_sf_var = sd_sf > 1e-4
    X_w: list[list[float]] = []
    y_w: list[float] = []
    z_rows: list[list[float]] = []
    for i in range(n):
        sw = math.sqrt(wts[i])
        z_ry = (ry_vec[i] - mu_ry) / sd_ry
        z_sf = ((sf_vec[i] - mu_sf) / sd_sf) if has_sf_var else 0.0
        row = [1.0, z_ry, z_sf]
        z_rows.append(row)
        X_w.append([sw * v for v in row])
        y_w.append(sw * y_vec[i])

    # Scale alpha proportionally to effective weighted sample size sum_w for invariance
    eff_alpha = alpha * (sum_w / 100.0)
    w_std = multifactor_ridge.fit_ridge(X_w, y_w, alpha=eff_alpha, penalize_intercept=False)
    pred_log = sum(wj * fj for wj, fj in zip(w_std, z_rows[-1]))
    fair_usd = math.exp(pred_log)

    y_bar = sum(w * y for w, y in zip(wts, y_vec)) / sum_w
    sse = sum(
        wts[i] * ((y_vec[i] - sum(wj * fj for wj, fj in zip(w_std, z_rows[i]))) ** 2)
        for i in range(n)
    )
    sst = sum(wts[i] * ((y_vec[i] - y_bar) ** 2) for i in range(n))
    r2 = 1.0 - (sse / sst) if sst > 1e-12 else 0.0

    beta_ry_unit = w_std[1] / sd_ry
    beta_sf_unit = (w_std[2] / sd_sf) if has_sf_var else 0.0

    return {
        "ridge_fair_value_usd": round(fair_usd, 2),
        "sample_days": n,
        "sample_start": raw_obs[0][0],
        "sample_end": raw_obs[-1][0],
        "decay_lambda": decay_lambda,
        "real_yield_lag_days": LAG_REAL_YIELD_DAYS,
        "uses_time_trend": False,
        "beta_dfii10_std": round(w_std[1], 4),
        "beta_safe_cb_std": round(w_std[2], 4),
        "beta_dfii10_per_1pct": round(beta_ry_unit, 4),
        "beta_safe_cb_per_1pct_reserves": round(beta_sf_unit, 4),
        "r2_weighted": round(r2, 4),
    }


def _evaluate_gold_layer1(state: dict[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Layer 1: Gold Two-Rulers Structural Valuation + Decoupled Layer-B Execution Mutex."""
    snap = state["_gold_snap"]
    quote_clocks = state["_gold_price_clocks"]
    stitched_bm = state["_stitched"]["stitched_benchmarks"]
    archive = state["_stitched"]["archive"]
    policy = state["gold_policy"]

    xau_bars = stitched_bm.get("cmd_XAU") or []
    xau_stats = _bars_stats(xau_bars)
    price_input = {"basis": "missing", "value": None, "currency": "USD"}
    for key, basis, raw, observed in (
        ("spot_gold_live_usd", "edition_spot_snapshot",
         snap.get("spot_gold_live_usd"), quote_clocks["spot_gold_live"]),
        ("spot_gold_ny_close_usd", "edition_spot_ny_close",
         snap.get("spot_gold_ny_close_usd"), quote_clocks["spot_gold_ny_close"]),
        ("cmd_XAU", "selected_spot_daily_history", xau_stats.get("last"), xau_stats.get("as_of")),
    ):
        value = _safe_float(raw)
        if observed is not None and value is not None and value > 0:
            price_input = {"basis": basis, "value": value, "currency": "USD", "field": key,
                           "observation_or_snapshot_clock": observed}
            break
    spot_usd = price_input["value"]
    au9999_bars = stitched_bm.get("cmd_Au9999") or []
    au9999_stats = _bars_stats(au9999_bars)
    au9999_rmb = _safe_float(snap.get("sge_au9999_day_rmb"))
    if quote_clocks["sge_au9999_day"] is not None and au9999_rmb is not None and au9999_rmb > 0:
        cn_price = {"basis": "edition_sge_cash_reference", "value": au9999_rmb, "currency": "CNY",
                    "observation_or_snapshot_clock": quote_clocks["sge_au9999_day"]}
    else:
        cn_price = {"basis": "selected_sge_cash_daily_history", "value": au9999_stats.get("last"),
                    "currency": "CNY", "observed_on": au9999_stats.get("as_of")}

    cpi_u = _safe_float(snap.get("cpi_u_index"))
    cpi_1980_usd = round(850.0 * (cpi_u / 77.8), 2) if cpi_u is not None and cpi_u > 0 else None
    mcap_m2_pct = _safe_float(snap.get("gold_mcap_to_us_m2_pct"))
    snap_fv_usd = _safe_float(snap.get("fair_value_usd"))
    snap_fv_rmb = _safe_float(snap.get("fair_value_rmb"))

    ridge_fit = _fit_gold_pit_ridge_fair_value(
        xau_bars,
        archive.get("real_yield_series") or [],
        archive.get("safe_reserves"),
        as_of_date=state["as_of_date"],
    )
    ridge_fv = _safe_float(ridge_fit.get("ridge_fair_value_usd"))
    regime_fv_usd = (
        round(0.60 * snap_fv_usd + 0.40 * ridge_fv, 2)
        if ridge_fv is not None and snap_fv_usd is not None
        else _first_float(ridge_fv, snap_fv_usd, default=None)
    )

    sma_200w_lo = _safe_float(snap.get("sma_200w_low_usd"))
    sma_200w_hi = _safe_float(snap.get("sma_200w_high_usd"))
    sma_200w_q1 = _safe_float(snap.get("sma_200w_q1_2027_usd"))

    bank_pt = _safe_float(snap.get("bank_2027_yearend_median_usd"))
    bank_avg = _safe_float(snap.get("bank_2027_avg_median_usd"))
    bank_disc_usd = round((0.5 * bank_pt + 0.5 * bank_avg) / 1.045, 2) if bank_pt is not None and bank_avg is not None else None

    cr = snap.get("cross_ratios") or {}
    g_wti = _safe_float(cr.get("gold_wti_ratio"))
    g_brent = _safe_float(cr.get("gold_brent_ratio"))
    g_silver = _safe_float(cr.get("gold_silver_ratio"))
    g_pt = _safe_float(cr.get("gold_platinum_ratio"))

    wti_excess = max(0.0, math.log(g_wti / 17.0)) * 22.0 if g_wti is not None and g_wti > 0 else 0.0
    pt_excess = max(0.0, math.log(g_pt)) * 18.0 if g_pt is not None and g_pt > 0 else 0.0
    silver_excess = max(0.0, (g_silver - 74.0) / 74.0) * 15.0 if g_silver is not None else 0.0
    ratio_count = sum(value is not None and value > 0 for value in (g_wti, g_pt, g_silver))
    sovereign_faith_premium_pct = (
        round(min(45.0, 0.45 * wti_excess + 0.40 * pt_excess + 0.15 * silver_excess), 2) if ratio_count else None
    )

    # W3-04: Remove inverted gold/oil ratio bubble penalty (-0.15x). High gold/oil during oil crashes
    # or sovereign fiscal stress reflects safe-haven/monetary premium, NOT a bearish gold bubble!
    usd_base_mispricing = None
    if spot_usd is not None and spot_usd > 0 and regime_fv_usd is not None:
        fv_gap = ((regime_fv_usd / spot_usd) - 1.0) * 100.0
        weighted_parts: list[tuple[float, float]] = [(0.50, fv_gap)]
        if cpi_1980_usd is not None:
            weighted_parts.append((0.30, ((cpi_1980_usd / spot_usd) - 1.0) * 100.0))
        if bank_disc_usd is not None:
            bank_gap = max(-15.0, min(25.0, ((bank_disc_usd / spot_usd) - 1.0) * 100.0))
            weighted_parts.append((0.20, bank_gap))
        w_sum = sum(w for w, _ in weighted_parts)
        blended_gap = sum(w * g for w, g in weighted_parts) / w_sum
        usd_base_mispricing = round(max(-25.0, min(25.0, blended_gap)), 2)

    # Strictly causal D1 W3-04 Gold Dual-Track diagnostic (exposed cleanly alongside red-light mutex!)
    xau_closes = [
        float(b[4])
        for b in xau_bars
        if len(b) >= 5 and _safe_float(b[4]) is not None and float(b[4]) > 0
        and (state.get("as_of_date") is None or str(b[0])[:10] <= state["as_of_date"])
    ]
    ry_lag_cutoff = (
        (date.fromisoformat(state["as_of_date"]) - timedelta(days=LAG_REAL_YIELD_DAYS)).isoformat()
        if state.get("as_of_date")
        else None
    )
    ry_lag1_vals = [
        float(v)
        for d, v in sorted((archive.get("real_yield_series") or []), key=lambda r: str(r[0])[:10])
        if ry_lag_cutoff is None or str(d)[:10] <= ry_lag_cutoff
    ]
    gvz_val = _first_float(snap.get("gvz_live"), snap.get("gvz_close"), default=None)
    from scripts.gir_core.gold_authorization import requires_gold_receipts
    if requires_gold_receipts(snap) and (
        quote_clocks["spot_gold_ny_close"] is None or _safe_float(snap.get("spot_gold_ny_close_usd")) is None
    ):
        # The independent valuation may retain verified historical prices. Never
        # derive a trading budget from a rejected or unfinished NY close.
        gold_dual_track = {
            "dual_track_enabled": False, "status": "unverified_ny_close",
            "track_a_pct": 0.0, "track_b_pct": 0.0, "total_gold_cap_pct": 0.0,
            "red_light_mutex_active": True, "diagnostic_only_under_mutex": True,
            "tactical_buy_allowed": False, "miners_right_locked": True,
        }
    elif requires_gold_receipts(snap):
        gold_dual_track, _, _ = replay_gold_inputs(root or Path(__file__).resolve().parents[2], snap)
        verify_gold_budget(snap["gold_dual_track"], gold_dual_track)
        gold_dual_track["red_light_mutex_active"] = bool(policy["gold_locked"])
        gold_dual_track["diagnostic_only_under_mutex"] = bool(policy["gold_locked"])
    elif len(xau_closes) >= 21:
        gold_dual_track = evaluate_gold_dual_track(
            gold_prices=xau_closes,
            dfii10_history_lag1=ry_lag1_vals if ry_lag1_vals else None,
            gvz_ann_pct=gvz_val,
        )
        gold_dual_track["red_light_mutex_active"] = bool(policy["gold_locked"])
        gold_dual_track["diagnostic_only_under_mutex"] = bool(policy["gold_locked"])
    else:
        gold_dual_track = {
            "dual_track_enabled": False,
            "status": "insufficient_history",
            "track_a_pct": None,
            "track_b_pct": None,
            "total_gold_cap_pct": None,
            "red_light_mutex_active": bool(policy["gold_locked"]),
            "diagnostic_only_under_mutex": True,
        }
    db_trig = policy["deep_bear_tail_trigger"]
    if db_trig["triggered"]:
        scenario_probs = {
            "base_orderly_repricing_pct": 42.5,
            "bull_pivot_fiscal_break_pct": 20.0,
            "range_chop_higher_for_longer_pct": 10.0,
            "deep_bear_cb_fade_real_rate_shock_pct": 27.5,
        }
    else:
        scenario_probs = {
            "base_orderly_repricing_pct": 48.0,
            "bull_pivot_fiscal_break_pct": 22.0,
            "range_chop_higher_for_longer_pct": 12.0,
            "deep_bear_cb_fade_real_rate_shock_pct": 18.0,
        }
    assert abs(sum(scenario_probs.values()) - 100.0) < 1e-9

    return {
        "spot_usd": spot_usd,
        "valuation_price_input": price_input,
        "sge_au9999_rmb": cn_price["value"],
        "sge_au9999_price_input": cn_price,
        "sge_same_ts_premium_rmb": state["sge_same_ts_premium_rmb"],
        "valuation_input_coverage": {"spot_usd": spot_usd is not None, "sge_au9999": cn_price["value"] is not None,
                                     "cpi_anchor": cpi_1980_usd is not None, "ridge_anchor": ridge_fv is not None,
                                     "edition_anchor": snap_fv_usd is not None, "relative_anchor_count": ratio_count,
                                     "bank_scenario": bank_disc_usd is not None},
        "ruler1_fiat_monetary": {
            "cpi_u_index": cpi_u,
            "cpi_1980_anchor_usd": cpi_1980_usd,
            "gold_mcap_to_us_m2_pct": mcap_m2_pct,
            "snapshot_fair_value_usd": snap_fv_usd,
            "snapshot_fair_value_rmb": snap_fv_rmb,
            "pit_ridge_fit": ridge_fit,
            "regime_adjusted_fv_usd": regime_fv_usd,
            "bank_2027_discounted_usd": bank_disc_usd,
            "structural_floor": {
                "sma_200w_range_usd": [sma_200w_lo, sma_200w_hi],
                "sma_200w_q1_2027_usd": sma_200w_q1,
                "ma_200d_usd": xau_stats.get("ma200"),
            },
        },
        "ruler2_commodity_ratios": {
            "gold_wti_ratio": g_wti,
            "gold_brent_ratio": g_brent,
            "gold_silver_ratio": g_silver,
            "gold_platinum_ratio": g_pt,
            "sovereign_faith_premium_pct": sovereign_faith_premium_pct,
            "bubble_penalty_applied": False,
            "inverted_gold_oil_penalty_removed": True,
            "faith_penalty_weight": 0.0,
            "interpretation_zh": "金油比/金铂比/金银比单列为宏观主权避险诊断，不作反向泡沫罚分",
        },
        "fx_headwind": state["fx_outlook"],
        "unbiased_valuation": {
            "usd_gold_base_mispricing_pct": usd_base_mispricing,
            "cny_gold_base_mispricing_pct": None,
            "usd_status_zh": _mispricing_label(usd_base_mispricing),
            "cny_status_zh": _mispricing_label(None),
            "fx_wedge_applied_in_factor_graph_only": True,
            "phantom_compliance_penalty_pct": 0.0,
            "inverted_gold_oil_penalty_pct": 0.0,
        },
        "scenario_probabilities_pct": scenario_probs,
        "scenario_weight_basis": "illustrative",
        "gold_dual_track": gold_dual_track,
        "execution_policy": policy,
    }


# ---------------------------------------------------------------------------
# 4. Layer 2: All 17 Commodity Benchmarks Valuation & 520d Conformal Cones (H5 + M1)
# ---------------------------------------------------------------------------

def _available_news_assessments(state, target, adjusted_value, cones, node_use):
    assessments = (state.get("news_assessments_by_target") or {}).get(target, ())
    result = []
    for row in assessments:
        used = [node_use[node] for node in row["candidate_nodes"] if node in node_use]
        forecast_horizons = {days for node in used for days in node["forecast_horizons"]}
        result.append({
            **row,
            "valuation_input_used": adjusted_value is not None and any(node["valuation"] for node in used),
            "forecast_horizons_applied": [days for days in row["forecast_horizons_applied"]
                                          if days in forecast_horizons and cones.get(f"{days}d")],
            "net_direction_zero": bool(row["candidate_nodes"]) and not used,
        })
    return result


def _evaluate_17_benchmarks(
    state: dict[str, Any],
    gold_layer1: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Evaluate all 17 commodity benchmarks with non-double-counted anchors + 520d conformal cones."""
    snap = state["_gold_snap"]
    stitched_bm = state["_stitched"]["stitched_benchmarks"]
    selected_last = state["_stitched"].get("selected_last") or {}
    archive = state["_stitched"]["archive"]
    shfe_curves = (archive.get("shfe_curves") or {}).get("latest") or {}
    shfe_wh = (archive.get("shfe_warehouses") or {}).get("latest") or {}
    wb = archive.get("worldbank") or {}
    gas_inv = archive.get("gas_inventory") or {}
    node_raw = state["node_raw_intensities"]
    vol_only = state["vol_only_intensities"]
    policy = state["gold_policy"]

    usdcny = state["fx_outlook"]["usd_cny_spot"]
    regime_fv_usd = gold_layer1["ruler1_fiat_monetary"]["regime_adjusted_fv_usd"]
    usd_gold_base = gold_layer1["unbiased_valuation"]["usd_gold_base_mispricing_pct"]

    hg_quote = _bars_stats(stitched_bm.get("cmd_HG") or [])
    cu0_quote = _bars_stats(stitched_bm.get("cmd_CU0") or [])
    hg_px, cu0_px = hg_quote.get("last"), cu0_quote.get("last")
    cu_import_parity_rmb = hg_px * 2204.62 * usdcny * 1.13 if hg_px and usdcny else None
    cu_arb_ratio = (round(cu0_px / cu_import_parity_rmb, 4)
                    if cu0_px and cu_import_parity_rmb and hg_quote.get("as_of") == cu0_quote.get("as_of") else None)

    def gap_pct(anchor, spot):
        return ((anchor / spot) - 1.0) * 100.0 if anchor is not None and spot is not None and spot > 0 else None

    rows: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    for bm in COMMODITY_BENCHMARKS:
        bid = bm["id"]
        bars = stitched_bm.get(bid) or []
        stats = _bars_stats(bars)
        last_px = stats.get("last")
        shfe_prod = bm.get("shfe_prod")
        shfe_c = shfe_curves.get(shfe_prod) if shfe_prod else None
        shfe_w = shfe_wh.get(shfe_prod) if shfe_prod else None
        roll_ann = _safe_float((shfe_c or {}).get("roll_yield_ann_pct"))
        wh_pctile = _safe_float((shfe_w or {}).get("percentile"))

        # H5: Pure structural level anchors in base_m (zero duplicate carry/scarcity/storage/FX!)
        extra_metrics: dict[str, Any] = {}
        valuation_input = {"basis": "benchmark_daily_observation", "value": last_px, "currency": bm["currency"],
                           "observed_on": stats.get("as_of")}
        if bid == "cmd_XAU":
            base_m = usd_gold_base
            fair_anchor = regime_fv_usd
            valuation_input = gold_layer1["valuation_price_input"]
            val_method = "黄金双标尺(CPI-1980+PIT实际利率回归+央行结构底；跨品种比值单列诊断不作反向罚分)"
        elif bid in ("cmd_GC", "cmd_AU0", "cmd_AuTD", "cmd_SI", "cmd_AG0", "cmd_AgTD"):
            base_m = None
            fair_anchor = None
            valuation_input = {"basis": "missing_contract_basis", "value": None, "currency": bm["currency"]}
            val_method = "合约价格风险观察。现货结构锚仅供参考，合约价格、融资和展期条件待核。"
        elif bid == "cmd_Au9999":
            base_m = fair_anchor = None
            valuation_input = gold_layer1["sge_au9999_price_input"]
            val_method = "人民币现金黄金报价与美元结构参照单列。同刻外盘金价、人民币汇率和上金所三腿待核。"
            extra_metrics["usd_structural_reference"] = regime_fv_usd
            extra_metrics["sge_same_ts_premium_rmb"] = state["sge_same_ts_premium_rmb"]
        elif bid == "cmd_XAG":
            fair_anchor = round(regime_fv_usd / 74.0, 2) if regime_fv_usd else None
            raw_gap = gap_pct(fair_anchor, last_px)
            base_m = round(max(-22.0, min(22.0, 0.65 * raw_gap)), 2) if raw_gap is not None else None
            val_method = "现货金价结构参照按金银比74换算的白银情景，另列可核工业和供需因子。"
            extra_metrics["silver_fv_usd"] = fair_anchor
            extra_metrics["structural_anchor_basis"] = "fixed_gold_silver_ratio_scenario"
        elif bid == "cmd_XPT":
            wb_pt = [float(x[1]) for x in (wb.get("Platinum") or [])]
            wb_pct = (100.0 * sum(1 for v in wb_pt if v <= last_px) / len(wb_pt)) if wb_pt and last_px else None
            aisc_floor = 1100.0
            fv_pt = round(max(aisc_floor * 1.15, regime_fv_usd / 2.25), 1) if regime_fv_usd else None
            raw_gap = gap_pct(fv_pt, last_px)
            percentile_adj = (50.0 - wb_pct) * 0.12 if wb_pct is not None else 0.0
            base_m = round(max(-20.0, min(20.0, 0.55 * raw_gap + percentile_adj)), 2) if raw_gap is not None else None
            fair_anchor = fv_pt
            val_method = "南非矿山AISC底($1,100)+金铂比结构锚+世行15年分位"
            extra_metrics["wb_15y_pctile"] = round(wb_pct, 1) if wb_pct is not None else None
        elif bid in ("cmd_HG", "cmd_CU0"):
            # H5: Pure $10,000/t greenfield incentive anchor (scarcity premium owned once by METALS_VISIBLE_INV_ARB!)
            fv_lme_t = 10000.0
            if bid == "cmd_HG":
                fair_anchor = round(fv_lme_t / 2204.62, 4)
            else:
                fair_anchor = round(fv_lme_t * usdcny * 1.13, 0) if usdcny else None
            raw_gap = gap_pct(fair_anchor, last_px)
            base_m = round(max(-20.0, min(20.0, 0.70 * raw_gap)), 2) if raw_gap is not None else None
            val_method = "全球90分位绿地激励价($10k/t)纯结构锚(仓单挤仓与展期统一由因子图单次计入)"
            extra_metrics["copper_import_arb_ratio"] = None
            extra_metrics["copper_import_cross_session_reference_ratio"] = cu_arb_ratio
            extra_metrics["copper_import_parity_rmb_t"] = round(cu_import_parity_rmb, 1) if cu_import_parity_rmb else None
        elif bid in ("cmd_OIL", "cmd_CL", "cmd_SC0"):
            # H5: Pure Permian+OPEC equilibrium anchor (term-structure carry owned once by OIL_CURVE_ROLL_YIELD!)
            if bid == "cmd_OIL":
                fair_anchor = 80.0
            elif bid == "cmd_CL":
                fair_anchor = 75.0
            else:
                fair_anchor = round(80.0 * usdcny, 1) if usdcny else None
            raw_gap = gap_pct(fair_anchor, last_px)
            base_m = round(max(-20.0, min(20.0, 0.80 * raw_gap)), 2) if raw_gap is not None else None
            val_method = "页岩盈亏平衡与OPEC财政均衡纯结构锚(曲线贴水展期统一由因子图单次计入)"
            if bid == "cmd_OIL":
                extra_metrics["brent_m1_m2_spread_usd"] = None
        elif bid == "cmd_NG":
            # H5: Pure Haynesville dry-gas cost anchor ($3.45/MMBtu); storage z-score owned once by NG_STORAGE_WEATHER_HDD!
            fair_anchor = 3.45
            raw_gap = gap_pct(fair_anchor, last_px)
            base_m = round(max(-20.0, min(20.0, 0.80 * raw_gap)), 2) if raw_gap is not None else None
            val_method = "Haynesville干气边际成本($3.45)纯结构锚(EIA储气偏离统一由因子图单次计入)"
            extra_metrics["eia_gas_diff_bcf"] = gas_inv.get("diff_vs_seasonal")
            extra_metrics["eia_gas_seasonal_z"] = gas_inv.get("seasonal_z")
        else:  # dce_meal
            wb_sm = [float(x[1]) for x in (wb.get("Soybean meal") or [])]
            wb_last = wb_sm[-1] if wb_sm else None
            fair_anchor = round(wb_last * usdcny * 1.09, 1) if wb_last and usdcny else None
            raw_gap = gap_pct(fair_anchor, last_px)
            base_m = round(max(-18.0, min(18.0, 0.65 * raw_gap)), 2) if raw_gap is not None else None
            val_method = "美巴进口压榨平价+世行豆粕基准纯结构锚(展期与猪周期由因子图单次计入)"
            extra_metrics["wb_soymeal_usd_t"] = wb_last

        betas = get_target_betas("benchmark", bid)
        direct_shocks = []
        if bm["gold_exposed"] and policy["gold_locked"]:
            direct_shocks.append(
                {
                    "node_id": GOLD_RED_LIGHT_LOCK_NODE.node_id,
                    "intensity": 1.0,
                    "haircut_pct": 0.0,
                    "label_zh": GOLD_LOCKED_ACTION_ZH,
                    "reason_zh": "黄金底层红灯互斥锁（不扭曲估值）",
                }
            )
        prop = propagate_commodity_impulses(
            node_raw,
            betas,
            target_id=bid,
            target_price_impulses=(state.get("news_intensities_by_target") or {}).get(bid),
            target_price_impulses_by_horizon={h: targets.get(bid, {})
                                               for h, targets in state["news_intensities_by_horizon"].items()},
            vol_only_intensities=vol_only,
            direct_shocks=direct_shocks,
        )
        adj_m = round(max(-35.0, min(35.0, base_m + prop["total_val_adj_pct"])), 2) if base_m is not None and last_px else None

        raw_c5 = _fast_walkforward_conformal_cone(bars, horizon=5)
        raw_c20 = _fast_walkforward_conformal_cone(bars, horizon=20)
        raw_c60 = _fast_walkforward_conformal_cone(bars, horizon=60)

        cones = {
            "5d": _apply_factor_to_cone(
                raw_c5, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"]
            ),
            "20d": _apply_factor_to_cone(
                raw_c20, horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"]
            ),
            "60d": _apply_factor_to_cone(
                raw_c60, horizon=60, drift_pct=prop["drift_60d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"]
            ),
        }

        is_locked = bool(bm["gold_exposed"] and policy["gold_locked"])
        rec = {
            "id": bid,
            "symbol": bm["symbol"],
            "name_zh": bm["name_zh"],
            "news_assessments": _available_news_assessments(state, bid, adj_m, cones, prop["news_node_use"]),
            "unit": bm["unit"],
            "currency": bm["currency"],
            "complex": bm["complex"],
            "gold_locked": is_locked,
            "action_status_zh": GOLD_LOCKED_ACTION_ZH if is_locked else _mispricing_label(adj_m),
            "last_close": stats.get("last"),
            "valuation_price": valuation_input["value"],
            "valuation_input_basis": valuation_input,
            "as_of": stats.get("as_of"),
            "selected_price_input": {
                **(selected_last.get(bid) or {"basis": "missing", "value": None}),
                "instrument_basis": (
                    "exchange" if bid in ("cmd_Au9999", "cmd_AuTD", "cmd_AgTD")
                    else "vendor_spot" if bid in ("cmd_XAU", "cmd_XAG", "cmd_XPT")
                    else "continuous_proxy"
                ),
            },
            "bars_stitched": stats.get("n"),
            "chg_1d_pct": stats.get("chg_1d_pct"),
            "ret_20d_pct": stats.get("ret_20d_pct"),
            "ann_vol_150d_pct": stats.get("ann_vol_pct"),
            "fair_value_anchor": fair_anchor,
            "val_method_zh": val_method,
            "shfe_roll_yield_ann_pct": roll_ann,
            "shfe_warehouse_pctile": wh_pctile,
            "extra_metrics": extra_metrics,
            "valuation": {
                "base_mispricing_pct": base_m,
                "macro_factor_adj_pct": prop["macro_adj_pct"],
                "carry_micro_adj_pct": prop["micro_carry_adj_pct"],
                "friction_haircut_pct": prop["friction_haircut_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_m,
                "adjusted_status_zh": _mispricing_label(adj_m),
                "by_ring": prop["by_ring"],
                "top_drivers": prop["top_drivers"][:5],
            },
            "cones": cones,
            "_raw_cones": {"5d": raw_c5, "20d": raw_c20, "60d": raw_c60},
        }
        rows.append(rec)
        by_id[bid] = rec

    return rows, by_id


# ---------------------------------------------------------------------------
# 5. Layer 3: All 17 Gold & Commodity ETFs + 5 Resource ETFs + 20 Commodity Stocks
# ---------------------------------------------------------------------------

def _evaluate_17_etfs(
    repo: Path,
    state: dict[str, Any],
    benchmarks_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Evaluate ALL 13 Gold ETFs + 4 Commodity ETFs with exact carry, tax situs, friction & gold mutex."""
    policy = state["gold_policy"]
    gold_locked = bool(policy["gold_locked"])
    node_raw = state["node_raw_intensities"]
    vol_only = state["vol_only_intensities"]
    etf_direct = state["etf_direct_shocks"]
    live_quotes = state["etf_live_quotes"]
    shfe_nf_rolls = state["shfe_nonferrous_rolls"]
    archive_data = state["_stitched"]["archive"]
    shfe_curves_latest = (archive_data.get("shfe_curves") or {}).get("latest") or {}
    dce_curves_latest = (archive_data.get("dce_curves") or {}).get("latest") or {}
    shfe_ag_roll = _safe_float((shfe_curves_latest.get("ag") or {}).get("roll_yield_ann_pct"))
    shfe_en_rolls = state["shfe_energy_rolls"]
    fx_drag_1y = state["fx_outlook"]["expected_fx_drag_1y_pct"]

    onshore_ser = (state["_etf_onshore_kl"].get("series") or {})
    offshore_ser = (state["_etf_offshore_kl"].get("series") or {})
    core_ser = (state["_core_klines"].get("series") or {})

    nf_weights = COMMODITY_ETF_SPECS["159980"]["shfe_basket_weights"]
    nf_weighted_roll = round(
        sum(float(w) * float(shfe_nf_rolls.get(metal, 0.0)) for metal, w in nf_weights.items()), 2
    )

    out: list[dict[str, Any]] = []
    for code, spec in ALL_17_ETF_SPECS.items():
        asset_class = spec["asset_class"]
        is_gold = asset_class == "gold"
        etf_locked = gold_locked if is_gold else False
        q = live_quotes.get(code) or {}

        kl_ser = onshore_ser if spec["kline_shard"] == "onshore" else offshore_ser
        kl_quote = kl_ser.get(f"etf_{code}") or {}
        etf_bars = (kl_quote.get("bars") or []) if kl_quote.get("currency") == spec["currency"] else []
        etf_stats = _bars_stats(etf_bars)

        if spec["is_miner"]:
            gold_ref_bars = (
                (onshore_ser.get(spec["gold_ref"]) or offshore_ser.get(spec["gold_ref"]) or {}).get("bars") or []
            )
            eq_ref_bars = (core_ser.get(spec["equity_ref"]) or {}).get("bars") or []
            emp_g_lev, emp_g_corr = _realized_beta_corr(etf_bars, gold_ref_bars)
            emp_e_beta, emp_e_corr = _realized_beta_corr(etf_bars, eq_ref_bars)
            miner_gold_lev = emp_g_lev if (emp_g_lev is not None and 0.8 <= emp_g_lev <= 3.0) else spec["default_gold_leverage"]
            miner_eq_beta = emp_e_beta if (emp_e_beta is not None and 0.4 <= emp_e_beta <= 3.0) else spec["default_equity_beta"]
        else:
            miner_gold_lev = 1.0 if is_gold else 0.0
            miner_eq_beta = 0.0
            emp_g_corr, emp_e_corr = None, None

        fee_pct = _float_or(q.get("fee_pct"), float(spec["fee_pct"]))
        roll_note: str | None = None
        roll_verified = False
        roll_y: float | None = None
        if code == "159980":
            roll_y = nf_weighted_roll
            roll_verified = True
            tbill_c = float(spec["margin_tbill_carry_pct"])
            fx_c = 0.0
        elif code == "159985":
            # Require verified dual-contract DCE soymeal roll curve; NEVER fabricate hardcoded 4.20%!
            dce_m = dce_curves_latest.get("m") or dce_curves_latest.get("soymeal") or {}
            soy_roll = dual_contract_soymeal_roll_pct(
                dce_m.get("front_price"),
                dce_m.get("deferred_price"),
                dce_m.get("months_apart"),
            )
            if soy_roll["roll_verified"]:
                roll_y = soy_roll["roll_yield_ann_pct"]
                roll_verified = True
            elif _safe_float(dce_m.get("roll_yield_ann_pct")) is not None and dce_m.get("dual_contract_verified"):
                roll_y = round(float(dce_m["roll_yield_ann_pct"]), 2)
                roll_verified = True
            else:
                roll_y = None
                roll_verified = False
                roll_note = soy_roll["note_zh"]
            tbill_c = float(spec["margin_tbill_carry_pct"])
            fx_c = 0.0
        elif code == "159981":
            # L4: Clean single-scaled ZCE energy-chem proxy roll (avoids 0.25*0.25 double scaling)
            roll_y = round(0.15 * (0.5 * shfe_en_rolls["fu"] + 0.5 * shfe_en_rolls["bu"]), 2)
            roll_verified = False
            roll_note = "郑商所PTA/甲醇/玻璃/动力煤无直接仓内曲线时以国内石化展期15%代理估算"
            tbill_c = float(spec["margin_tbill_carry_pct"])
            fx_c = 0.0
        elif code == "161226":
            if shfe_ag_roll is not None:
                roll_y = round(shfe_ag_roll, 2)
                roll_verified = True
            else:
                roll_y = None
                roll_verified = False
                roll_note = "上期所白银双合约展期曲线缺失，展期收益率留空待核"
            tbill_c = float(spec["margin_tbill_carry_pct"])
            fx_c = 0.0
        else:
            roll_y = 0.0
            roll_verified = True
            tbill_c = 0.0
            fx_c = fx_drag_1y if (is_gold and spec["currency"] == "CNY") else 0.0
        carry_before_fx = round(-fee_pct + roll_y + tbill_c, 2) if roll_y is not None else None
        net_carry = (
            round(carry_before_fx + fx_c, 2)
            if (carry_before_fx is not None and fx_c is not None)
            else None
        )

        prem_pct = q.get("premium_pct")
        if prem_pct is None:
            iopv_haircut = None
        elif code == "161226":
            iopv_haircut = round(max(0.0, prem_pct), 2)
        elif prem_pct > 0.30:
            iopv_haircut = round(max(0.0, float(prem_pct) - 0.30), 2)
        else:
            iopv_haircut = 0.0
        product_review_required = bool(spec.get("product_review_required", False))
        high_prem_warn = prem_pct is not None and prem_pct >= 2.0
        catalogue_alert = q.get("premium_status") == "high_risk"
        execution = None
        if not is_gold and prem_pct is not None:
            raw_exec = fund_execution_evidence(repo, code, spec["channel"], state["_market_state"]["as_of_cst"])
            execution = fund_execution_status.enrich_execution_evidence(
                repo, code, raw_exec, state["_market_state"]["as_of_cst"]
            )

        # H5: Non-double-counted structural base_m (159980 no longer duplicates nf_weighted_roll in base_m!)
        bm_rec = benchmarks_by_id.get(spec["underlying"]) or {}
        bm_base = _safe_float((bm_rec.get("valuation") or {}).get("base_mispricing_pct"))
        window_bars_used: int | None = None
        if spec["is_miner"]:
            base_m = round(max(-24.0, min(24.0, bm_base * min(1.6, miner_gold_lev * 0.85))), 2) if bm_base is not None else None
        elif code == "159981":
            closes_81 = [float(b[4]) for b in etf_bars if len(b) >= 5 and float(b[4]) > 0][-81:]
            window_bars_used = len(closes_81)
            pct_81 = 100.0 * sum(1 for x in closes_81 if x <= closes_81[-1]) / len(closes_81) if closes_81 else None
            base_m = round(max(-16.0, min(16.0, (50.0 - pct_81) * 0.16)), 2) if pct_81 is not None else None
        else:
            base_m = round(bm_base, 2) if bm_base is not None else None

        betas = get_target_betas("etf", code)
        prop = propagate_commodity_impulses(
            node_raw,
            betas,
            target_id=code,
            target_price_impulses=(state.get("news_intensities_by_target") or {}).get(code),
            target_price_impulses_by_horizon={h: targets.get(code, {})
                                               for h, targets in state["news_intensities_by_horizon"].items()},
            vol_only_intensities=vol_only,
            direct_shocks=etf_direct.get(code),
        )
        adj_m = round(max(-35.0, min(35.0, base_m + prop["total_val_adj_pct"])), 2) if base_m is not None else None

        assert abs((prop["macro_adj_pct"] + prop["micro_carry_adj_pct"] - prop["friction_haircut_pct"]) - prop["total_val_adj_pct"]) < 1e-6

        # Action status (hard gold mutex + generalized high-premium buy-block across ALL commodity ETFs — M4!)
        if is_gold and etf_locked:
            action_status_zh = GOLD_LOCKED_ACTION_ZH
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif product_review_required:
            action_status_zh = ("复核基金申赎和交易状态，当期折溢价待核" if prem_pct is None
                                else f"复核基金申赎和交易状态，当前折溢价 {prem_pct:+.2f}%")
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif high_prem_warn or catalogue_alert:
            action_status_zh = "高溢价警戒" if high_prem_warn else "目录风险提示，复核当期申赎与价差"
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif prem_pct is None:
            action_status_zh = "折溢价待核"
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif adj_m is None:
            action_status_zh = "估值待核"
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif execution is not None and fund_execution_status.classify_secondary_trading(
            execution.get("secondary_trading")
        ) == fund_execution_status.SECONDARY_SUSPENDED:
            action_status_zh = "交易所停牌暂停"
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif execution is not None and prem_pct < -2.0:
            action_status_zh = "大幅贴水原因待核"
            new_buy_allowed = False
            target_tranche = 0.0
            rp_max_wt = 0.0
        elif is_gold:
            action_status_zh = policy["action_status_zh"]
            new_buy_allowed = True
            target_tranche = float(policy["target_new_tranche_pct"])
            rp_max_wt = float(policy["risk_parity_max_weight"])
        else:
            sec_state = (
                fund_execution_status.classify_secondary_trading(execution.get("secondary_trading"))
                if execution is not None
                else None
            )
            base_label = _mispricing_label(adj_m)
            action_status_zh = (
                f"{base_label}（未见停牌·成交待核）"
                if sec_state == fund_execution_status.SECONDARY_UNVERIFIED
                else base_label
            )
            new_buy_allowed = True
            target_tranche = None
            rp_max_wt = None

        if is_gold and etf_locked:
            assert not any(v in action_status_zh for v in GOLD_FORBIDDEN_BUY_VERBS)

        raw_c5 = _fast_walkforward_conformal_cone(etf_bars, horizon=5, min_train=45)
        raw_c20 = _fast_walkforward_conformal_cone(etf_bars, horizon=20, min_train=45)
        bm_raw = bm_rec.get("_raw_cones") or {}
        etf_vol = etf_stats.get("ann_vol_pct")
        bm_vol = bm_rec.get("ann_vol_150d_pct")
        vol_ratio = (
            max(0.5, min(2.4, etf_vol / bm_vol))
            if (etf_vol is not None and bm_vol is not None and bm_vol > 1.0)
            else (miner_gold_lev if spec["is_miner"] else 1.0)
        )
        cones = {
            "5d": _apply_factor_to_cone(
                raw_c5 or bm_raw.get("5d"),
                horizon=5,
                drift_pct=prop["drift_5d_pct"],
                vol_mult=prop["vol_multiplier"],
                tail_skew=prop["tail_skew"],
                scale_mult=1.0 if raw_c5 else vol_ratio,
                source_note="native_etf_150d" if raw_c5 else "benchmark_scaled_520d",
            ),
            "20d": _apply_factor_to_cone(
                raw_c20 or bm_raw.get("20d"),
                horizon=20,
                drift_pct=prop["drift_20d_pct"],
                vol_mult=prop["vol_multiplier"],
                tail_skew=prop["tail_skew"],
                scale_mult=1.0 if raw_c20 else vol_ratio,
                source_note="native_etf_150d" if raw_c20 else "benchmark_scaled_520d",
            ),
            "60d": _apply_factor_to_cone(
                bm_raw.get("60d"),
                horizon=60,
                drift_pct=prop["drift_60d_pct"],
                vol_mult=prop["vol_multiplier"],
                tail_skew=prop["tail_skew"],
                scale_mult=vol_ratio,
                source_note="benchmark_scaled_520d",
            ),
        }

        primary_driver_node = prop["top_drivers"][0]["node_id"] if prop["top_drivers"] else None

        carry_dict: dict[str, Any] = {
            "expense_ratio_pct": round(-fee_pct, 2),
            "roll_yield_pct": round(roll_y, 2) if roll_y is not None else None,
            "futures_roll_yield_ann_pct": round(roll_y, 2) if roll_y is not None else None,
            "roll_verified": roll_verified,
            "margin_tbill_carry_pct": round(tbill_c, 2),
            "expected_fx_drag_1y_pct": round(fx_c, 2) if fx_c is not None else None,
            "carry_before_fx_ann_pct": carry_before_fx,
            "net_carry_ann_pct": net_carry,
        }
        if roll_y is None:
            carry_dict["carry_ex_unverified_roll_pct"] = round(-fee_pct + tbill_c, 2)
        if roll_note:
            carry_dict["roll_proxy_note_zh"] = roll_note

        out.append(
            {
                "code": code,
                "name_zh": spec["name_zh"],
                "news_assessments": _available_news_assessments(state, code, adj_m, cones, prop["news_node_use"]),
                "asset_class": asset_class,
                "sub_type": spec["sub_type"],
                "region": spec["region"],
                "channel": spec["channel"],
                "currency": spec["currency"],
                "underlying_benchmark": spec["underlying"],
                "gold_locked": etf_locked,
                "new_buy_allowed": new_buy_allowed,
                **({"execution_evidence": execution} if execution is not None else {}),
                "target_new_tranche_pct": target_tranche,
                "risk_parity_max_weight": rp_max_wt,
                "action_status_zh": action_status_zh,
                "close": q.get("close") if q.get("close") is not None else etf_stats.get("last"),
                "nav": q.get("nav"),
                "nav_date": q.get("nav_date"),
                "premium_pct": prem_pct,
                "premium_basis": q.get("premium_basis"),
                "close_date": q.get("close_date") or etf_stats.get("as_of"),
                "prior_nav_change_pct": q.get("prior_nav_change_pct"),
                "aum": q.get("aum"),
                "ann_vol_150d_pct": etf_vol,
                "annual_carry_drag": carry_dict,
                "structural_frictions": {
                    "iopv_haircut_pct": iopv_haircut,
                    "high_premium_warning": high_prem_warn,
                    "product_review_required": product_review_required,
                    "lof_delisting_risk": bool(spec.get("lof_delisting_risk", False)),
                    "lof_delisting_deadline": spec.get("lof_delisting_deadline"),
                    "subscription_halted_since": spec.get("subscription_halted_since"),
                    "broker_surveillance_until": spec.get("broker_surveillance_until"),
                    "us_estate_tax_situs_risk": bool(spec["us_estate_tax_situs_risk"]),
                    "miner_equity_beta": round(miner_eq_beta, 3),
                    "miner_gold_leverage": round(miner_gold_lev, 3),
                    "miner_gold_corr_150d": emp_g_corr,
                    "miner_equity_corr_150d": emp_e_corr,
                    "constituents_zh": spec.get("constituents_zh"),
                },
                "valuation": {
                    "base_mispricing_pct": base_m,
                    "macro_factor_adj_pct": prop["macro_adj_pct"],
                    "carry_micro_adj_pct": prop["micro_carry_adj_pct"],
                    "friction_haircut_pct": prop["friction_haircut_pct"],
                    "total_val_adj_pct": prop["total_val_adj_pct"],
                    "adjusted_mispricing_pct": adj_m,
                    "adjusted_status_zh": _mispricing_label(adj_m),
                    "primary_driver_node": primary_driver_node,
                    "by_ring": prop["by_ring"],
                    "top_drivers": prop["top_drivers"][:5],
                },
                **({"extra_metrics": {"window_bars_used": window_bars_used}} if window_bars_used is not None else {}),
                "cones": cones,
            }
        )

    assert all(e["gold_locked"] is gold_locked for e in out if e["asset_class"] == "gold")
    return out


def _evaluate_related_etfs_and_stocks(
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Cross-reference 5 related resource equity ETFs + 15 commodity issuers (20 stock listings)."""
    policy = state["gold_policy"]
    gold_locked = bool(policy["gold_locked"])
    node_raw = state["node_raw_intensities"]
    vol_only = state["vol_only_intensities"]
    dd = state["_deep_dossiers"]
    dd_stocks = dd.get("dossiers") or dd.get("stocks") or {}
    if isinstance(dd_stocks, list):
        dd_by_code = {str(s.get("code") or s.get("ticker")): s for s in dd_stocks if isinstance(s, dict)}
    elif isinstance(dd_stocks, dict):
        dd_by_code = {str(k): v for k, v in dd_stocks.items() if isinstance(v, dict)}
    else:
        dd_by_code = {}

    related_etfs: list[dict[str, Any]] = []
    for code, spec in RELATED_RESOURCE_EQUITY_ETFS.items():
        betas = get_target_betas("etf", code)
        prop = propagate_commodity_impulses(
            node_raw, betas, target_id=code, vol_only_intensities=vol_only
        )
        related_etfs.append(
            {
                "code": code,
                "name_zh": spec["name_zh"],
                "fee_pct": spec["fee_pct"],
                "complex": spec["complex"],
                "gold_locked": False,
                "macro_factor_adj_pct": prop["macro_adj_pct"],
                "carry_micro_adj_pct": prop["micro_carry_adj_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    stocks_out: list[dict[str, Any]] = []
    for sp in COMMODITY_STOCK_SPECS:
        code = sp["code"]
        mkt = sp["market"]
        is_gold_exp = bool(sp["gold_exposed"])
        stk_locked = gold_locked if is_gold_exp else False
        betas = get_target_betas("stock", code)
        direct_shocks = []
        if stk_locked:
            direct_shocks.append(
                {
                    "node_id": GOLD_RED_LIGHT_LOCK_NODE.node_id,
                    "intensity": 1.0,
                    "haircut_pct": 0.0,
                    "label_zh": GOLD_LOCKED_ACTION_ZH,
                    "reason_zh": "涉金矿企/金饰标的继承黄金互斥红灯锁（不扭曲公允估值）",
                }
            )
        prop = propagate_commodity_impulses(
            node_raw, betas, target_id=code, vol_only_intensities=vol_only, direct_shocks=direct_shocks
        )
        # C2.2: Exact market-prefixed dossier key lookup (`{market}:{code}`)!
        dossier_key = f"{mkt}:{code}"
        dossier_entry = dd_by_code.get(dossier_key) or dd_by_code.get(code) or dd_by_code.get(code.split(".")[0]) or {}
        if stk_locked:
            action_status_zh = GOLD_LOCKED_ACTION_ZH
            new_buy_allowed = False
            target_tranche = 0.0
            assert not any(v in action_status_zh for v in GOLD_FORBIDDEN_BUY_VERBS)
        else:
            action_status_zh = _mispricing_label(prop["total_val_adj_pct"])
            new_buy_allowed = True
            target_tranche = None

        stocks_out.append(
            {
                "code": code,
                "dossier_key": dossier_key,
                "issuer_id": sp["issuer_id"],
                "name_zh": sp["name_zh"],
                "market": mkt,
                "complex": sp["complex"],
                "gold_exposed": is_gold_exp,
                "copper_cobalt_primary_carveout": bool(sp.get("copper_cobalt_primary_carveout", False)),
                "gold_locked": stk_locked,
                "new_buy_allowed": new_buy_allowed,
                "target_new_tranche_pct": target_tranche,
                "action_status_zh": action_status_zh,
                "phantom_fv_penalty_pct": 0.0,
                "dossier_present": bool(dossier_entry),
                "note_zh": sp["note_zh"],
                "macro_factor_adj_pct": prop["macro_adj_pct"],
                "carry_micro_adj_pct": prop["micro_carry_adj_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    return related_etfs, stocks_out


# ---------------------------------------------------------------------------
# 6. Layer 4: Strictly PIT Causal Walk-Forward Ridge + Conformal Backtest (520d)
# ---------------------------------------------------------------------------

def run_commodity_pit_backtest(
    stitched_universe: dict[str, Any],
    *,
    horizon: int = 5,
    targets: Sequence[str] | None = None,
    ridge_alpha: float = 8.0,
    cost_bps: float = 15.0,
) -> dict[str, Any]:
    """Strictly Point-in-Time Causal Walk-Forward Backtest on the 520-day commodity archive.

    Zero-Leakage & Clean-Feature Guarantees:
      1. Strict publication lags: CFTC COT (+5d), EIA inventory (+5d), US Real Yield (+1d),
         SHFE curve/warehouse (+1d), GLD tonnage signals (+2d).
      2. H4: `f_roll` NEVER falls back to 20d price momentum before SHFE curves start (clean 0.0);
         `cmd_XAU` routes directly to `gld_signals` (+2d lag) so the branch is live and non-dead.
      3. Expanding-window feature standardization using strictly `<= t` observations only.
      4. Continuous Ridge (`alpha=8.0`) fitted ONLY on matured horizons `u + horizon <= t`.
      5. Sorted-quantile ACI conformal cones + HLN Student-t DM test with `effective_blocks < 4` suppression.
      6. W2-06: Strictly enforces `mu = 0.0` (zero 5-day directional drift) when `horizon <= 5`.
      7. W3-04: Zero look-ahead in historical gold backtest positioning — replaces the leaked
         late-2026 static `DFII10 > 2.72%` threshold with strictly point-in-time causal
         `evaluate_gold_dual_track(gold_prices=closes[:t+1], dfii10_history_lag1=ry_vals[:ir+1])`.
    """
    archive = stitched_universe["archive"]
    stitched_bm = stitched_universe["stitched_benchmarks"]
    target_list = list(targets) if targets is not None else list(BACKTEST_FEATURE_MAP.keys())

    ry_pts = sorted(
        ((str(d)[:10], float(v)) for d, v in (archive.get("real_yield_series") or [])),
        key=lambda row: row[0],
    )
    ry_dates = [d for d, _ in ry_pts]
    ry_vals = [v for _, v in ry_pts]

    cot_series: dict[str, tuple[list[str], list[float]]] = {}
    for cid, cinfo in (archive.get("cot") or {}).items():
        hist = cinfo.get("history") or []
        cot_series[cid] = ([str(r[0])[:10] for r in hist], [float(r[2]) for r in hist])

    shfe_roll_series: dict[str, tuple[list[str], list[float]]] = {}
    for prod, pts in ((archive.get("shfe_curves") or {}).get("history") or {}).items():
        shfe_roll_series[prod] = ([str(r[0])[:10] for r in pts], [float(r[1]) for r in pts])

    shfe_wh_series: dict[str, tuple[list[str], list[float]]] = {}
    for prod, pts in ((archive.get("shfe_warehouses") or {}).get("history") or {}).items():
        shfe_wh_series[prod] = ([str(r[0])[:10] for r in pts], [float(r[1]) for r in pts])

    gas_hist = (archive.get("gas_inventory") or {}).get("history") or []
    gas_dates = [str(r[0])[:10] for r in gas_hist]
    gas_vals = [float(r[1]) for r in gas_hist]

    gld_sig = archive.get("gld_signals") or []
    gld_dates = [str(r[0])[:10] for r in gld_sig]
    gld_vals = [1.0 if r[1] else -1.0 for r in gld_sig]

    out_targets: list[dict[str, Any]] = []

    for bid in target_list:
        bars = stitched_bm.get(bid) or []
        if len(bars) < 160 + horizon:
            continue
        cot_id, shfe_prod, aux_key = BACKTEST_FEATURE_MAP.get(bid, (None, None, None))
        is_gold_bm = bid in ("cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999", "cmd_AuTD")

        _, prices = risk_cones._validated_ohlc(bars)
        var_bundle = risk_cones.uniform_variance_operator(prices, burn_in=60)
        rv_1d = var_bundle["daily_1d_var"]
        ewma_94 = var_bundle["ewma_94"]
        var_5d = var_bundle["var_5d"]
        rets = var_bundle["log_rets"]
        n_bars = len(bars)
        closes = [float(b[4]) for b in bars]
        dates = [str(b[0])[:10] for b in bars]

        raw_feats: list[list[float]] = []
        lagged_ry_level: list[float | None] = []
        lagged_ry_idx: list[int] = []
        cot_d, cot_v = cot_series.get(cot_id or "", ([], []))
        roll_d, roll_v = shfe_roll_series.get(shfe_prod or "", ([], []))
        wh_d, wh_v = shfe_wh_series.get(shfe_prod or "", ([], []))
        gld_signal_obs = 0

        for t in range(n_bars):
            d_t = dates[t]
            # H4: Pure lagged SHFE roll yield (+1d); clean 0.0 when unavailable (NO price-return substitution!)
            _, rv_roll = _lagged_lookup(roll_d, roll_v, d_t, LAG_SHFE_DAYS)
            f_roll = rv_roll if rv_roll is not None else 0.0

            # Feature 2: Vol-scaled TSMOM (60d/120d blend strictly <= t)
            if t >= 65:
                r60 = math.log(closes[t] / closes[t - 60]) * (252.0 / 60.0)
                r120 = math.log(closes[t] / closes[t - 120]) * (252.0 / 120.0) if t >= 120 else r60
                window_r = rets[max(0, t - 60) : t]
                sd_ann = math.sqrt(sum(r * r for r in window_r) / max(1, len(window_r))) * math.sqrt(252.0)
                f_tsmom = max(-3.0, min(3.0, (0.5 * r60 + 0.5 * r120) / max(0.08, sd_ann)))
            else:
                f_tsmom = 0.0

            # Feature 3: Strictly lagged scarcity/flow z-score (GLD +2d / EIA gas +5d / SHFE WH +1d)
            f_inv = 0.0
            if aux_key == "gld_signals" and gld_dates:
                _, gsig = _lagged_lookup(gld_dates, gld_vals, d_t, LAG_GLD_DAYS)
                if gsig is not None:
                    f_inv = gsig
                    gld_signal_obs += 1
            elif aux_key == "gas_inventory":
                ig, gv = _lagged_lookup(gas_dates, gas_vals, d_t, LAG_EIA_INV_DAYS)
                if ig >= 10 and gv is not None:
                    hist_g = gas_vals[: ig + 1]
                    mu_g = sum(hist_g) / len(hist_g)
                    sd_g = math.sqrt(sum((x - mu_g) ** 2 for x in hist_g) / max(1, len(hist_g) - 1))
                    f_inv = max(-3.0, min(3.0, -(gv - mu_g) / sd_g)) if sd_g > 1e-9 else 0.0
            elif shfe_prod and wh_d:
                iw, wv = _lagged_lookup(wh_d, wh_v, d_t, LAG_SHFE_DAYS)
                if iw >= 10 and wv is not None:
                    hist_w = wh_v[: iw + 1]
                    mu_w = sum(hist_w) / len(hist_w)
                    sd_w = math.sqrt(sum((x - mu_w) ** 2 for x in hist_w) / max(1, len(hist_w) - 1))
                    f_inv = max(-3.0, min(3.0, -(wv - mu_w) / sd_w)) if sd_w > 1e-9 else 0.0

            # Feature 4: Strictly lagged (+5d) COT contrarian nonlinearity on expanding percentile
            ic, cv = _lagged_lookup(cot_d, cot_v, d_t, LAG_COT_DAYS)
            if ic >= 10 and cv is not None:
                hist_c = cot_v[: ic + 1]
                pct = 100.0 * sum(1 for x in hist_c if x <= cv) / len(hist_c)
                f_cot = math.tanh((50.0 - pct) / 28.0)
                if pct >= 85.0:
                    f_cot -= 0.45 * ((pct - 85.0) / 15.0)
                elif pct <= 15.0:
                    f_cot += 0.45 * ((15.0 - pct) / 15.0)
            else:
                f_cot = 0.0

            # Feature 5: Strictly lagged (+1d) 20d drop in US 10Y Real Yield
            ir, r_now = _lagged_lookup(ry_dates, ry_vals, d_t, LAG_REAL_YIELD_DAYS)
            lagged_ry_level.append(r_now)
            lagged_ry_idx.append(ir)
            if ir >= 20 and r_now is not None:
                f_ry = max(-2.5, min(2.5, -(r_now - ry_vals[ir - 20]) / 0.25))
            else:
                f_ry = 0.0

            raw_feats.append([f_roll, f_tsmom, f_inv, f_cot, f_ry])

        p = 6
        xtx = [[0.0] * p for _ in range(p)]
        xty = [0.0] * p
        feat_sum = [0.0] * 5
        feat_sq = [0.0] * 5
        feat_n = 0
        std_feats: list[list[float] | None] = [None] * n_bars
        next_train_u = 65
        train_n = 0

        pending_m: list[tuple[int, float, float | None, tuple[float, ...] | None]] = []
        settled_z_m: list[float] = []
        dtaci_m = risk_cones.DtACIState(horizon=horizon)

        crps_model: list[float] = []
        crps_rw: list[float] = []
        pit_u_vals: list[float] = []
        brier_probs: list[float] = []
        brier_outcomes: list[int] = []
        cov80_hits = 0
        cov90_hits = 0
        econ_positions: list[float] = []
        econ_returns: list[float] = []
        weights: list[float] = [0.0] * p

        for t in range(65, n_bars - horizon):
            rf = raw_feats[t]
            feat_n += 1
            for j in range(5):
                feat_sum[j] += rf[j]
                feat_sq[j] += rf[j] * rf[j]
            x_t = [1.0]
            for j in range(5):
                mu = feat_sum[j] / feat_n
                var = max(0.0, feat_sq[j] / feat_n - mu * mu)
                sd = math.sqrt(var)
                z_j = max(-3.0, min(3.0, (rf[j] - mu) / sd)) if sd > 1e-6 else 0.0
                x_t.append(z_j)
            std_feats[t] = x_t

            still_m: list[tuple[int, float, float | None, tuple[float, ...] | None]] = []
            for s_idx, z_val, r80_base, issued_scales in pending_m:
                if s_idx <= t:
                    settled_z_m.append(z_val)
                    eff_blk_now = min(len(settled_z_m), 180) / max(1.0, float(horizon))
                    if eff_blk_now >= 15.0 and r80_base is not None and issued_scales is not None:
                        dtaci_m.update(abs(z_val), r80_base, issued_scales)
                else:
                    still_m.append((s_idx, z_val, r80_base, issued_scales))
            pending_m = still_m

            train_end = t - horizon
            while next_train_u <= train_end:
                xu = std_feats[next_train_u]
                if xu is not None:
                    yu = math.log(closes[next_train_u + horizon] / closes[next_train_u])
                    for j in range(p):
                        xj = xu[j]
                        xty[j] += xj * yu
                        for k in range(j, p):
                            xtx[j][k] += xj * xu[k]
                    train_n += 1
                next_train_u += 1

            if train_n >= 30 and (t - 65) % 5 == 0:
                mat = [[0.0] * p for _ in range(p)]
                for j in range(p):
                    for k in range(j, p):
                        mat[j][k] = xtx[j][k]
                        mat[k][j] = xtx[j][k]
                    mat[j][j] += 1e-6 if j == 0 else ridge_alpha
                weights = multifactor_ridge.cholesky_solve(mat, xty)

            # Causal single-smoothed EWMA(0.94) + HARQ-attenuated 5d shock (eliminates var_5d double-smoothing!)
            v_ewma = ewma_94[t - 1]
            v_short = var_5d[t - 1]
            harq_att = risk_cones.harq_quarticity_attenuation(rv_1d[max(0, t - 22) : t])
            log_ratio = math.log(max(1e-10, v_short)) - math.log(max(1e-10, v_ewma))
            short_w = 0.25 if horizon <= 5 else 0.12
            v_daily_hat = v_ewma * math.exp(max(-0.55, min(0.55, harq_att * short_w * log_ratio)))
            sig_h = max(0.004, math.sqrt(max(1e-8, v_daily_hat * horizon)))

            # Keep directional Ridge prediction strictly for Brier / economic diagnostics;
            # unpromoted risk cones remain zero-median vol-only (no noisy unpromoted drift degrading CRPS!).
            if horizon <= 5:
                eff_mu = 0.0
            else:
                raw_pred = sum(wj * xj for wj, xj in zip(weights, x_t)) if train_n >= 30 else 0.0
                drift_cap = 1.2 * sig_h
                eff_mu = max(-drift_cap, min(drift_cap, raw_pred)) * DRIFT_SHRINK

            window_z = settled_z_m[-180:]
            eff_blk_w = len(window_z) / max(1.0, float(horizon))
            base_qz, _ = risk_cones.symmetric_conformal_quantiles(window_z, horizon=horizon, aci_scale=1.0)
            use_aci = eff_blk_w >= 15.0
            active_scale = dtaci_m.aci_scale if use_aci else 1.0
            q_z = {q: base_qz[q] * active_scale for q in risk_cones.QUANTILE_LEVELS}
            q_map = {q: q_z[q] * sig_h for q in risk_cones.QUANTILE_LEVELS}

            y_real = math.log(closes[t + horizon] / closes[t])
            r80_for_q: float | None = None
            scales_for_q: tuple[float, ...] | None = None

            if t >= 120 and len(settled_z_m) >= 15:
                if use_aci:
                    r80_for_q = base_qz[0.90]
                    scales_for_q = dtaci_m.snapshot_log_scales()
                crps_model.append(scoring.crps_from_quantiles(y_real, q_map))
                pit_u_vals.append(round(scoring.pit_cdf_from_quantiles(y_real, q_map), 6))
                past_20_r = rets[max(0, t - 20) : t]
                mu20 = sum(past_20_r) / len(past_20_r)
                sd20 = math.sqrt(max(1e-8, sum((r - mu20) ** 2 for r in past_20_r) / max(1, len(past_20_r) - 1)))
                crps_rw.append(scoring.gaussian_quantile_score(y_real, 0.0, sd20 * math.sqrt(horizon)))

                if q_map[0.10] <= y_real <= q_map[0.90]:
                    cov80_hits += 1
                if q_map[0.05] <= y_real <= q_map[0.95]:
                    cov90_hits += 1

                p_pos = 0.5 * (1.0 + math.erf(eff_mu / (max(1e-6, sig_h) * math.sqrt(2.0))))
                brier_probs.append(max(0.05, min(0.95, p_pos)))
                brier_outcomes.append(1 if y_real > 0.0 else 0)

                if (t - 120) % horizon == 0 and t + horizon + 1 < n_bars:
                    # Strictly causal PIT Gold Dual-Track gate (eliminates late-2026 static 2.72% look-ahead!)
                    if is_gold_bm:
                        ir_t = lagged_ry_idx[t]
                        if ir_t >= 0 and t >= 20:
                            dt_pit = evaluate_gold_dual_track(
                                gold_prices=closes[: t + 1],
                                dfii10_history_lag1=ry_vals[: ir_t + 1],
                            )
                            max_cap = DUAL_TRACK_A_MAX_PCT + DUAL_TRACK_B_MAX_PCT
                            pos = max(0.0, min(1.0, float(dt_pit["total_gold_cap_pct"]) / max_cap))
                        else:
                            pos = 0.0
                    else:
                        pos = max(0.0, min(1.0, (p_pos - 0.45) / 0.20))
                    econ_positions.append(pos)
                    # The final bar is an input. Enter at the next observed close.
                    econ_returns.append(closes[t + horizon + 1] / closes[t + 1] - 1.0)

            z_res = risk_cones._winsorize_z(y_real / sig_h)
            pending_m.append((t + horizon, z_res, r80_for_q, scales_for_q))

        n_obs = len(crps_model)
        if n_obs < 25:
            continue
        mean_m = sum(crps_model) / n_obs
        mean_b = sum(crps_rw) / n_obs
        dm_hln = scoring.diebold_mariano(crps_model, crps_rw, horizon=horizon)
        brier = scoring.brier_decomposition(brier_probs, brier_outcomes, n_bins=8)
        spot_reference = bid in ("cmd_XAU", "cmd_XAG", "cmd_Au9999", "cmd_XPT")
        econ = (
            scoring.net_economic_pnl(
                econ_positions, econ_returns, cost_bps=cost_bps, periods_per_year=252.0 / horizon,
                mark_to_market_turnover=True, liquidate_at_end=True,
            )
            if spot_reference and econ_positions
            else None
        )

        out_targets.append(
            {
                "id": bid,
                "horizon_sessions": horizon,
                "n_obs": n_obs,
                "effective_blocks": dm_hln["effective_blocks"],
                "non_overlapping_eval_blocks": dm_hln["non_overlapping_eval_blocks"],
                "mean_crps_model": round(mean_m, 6),
                "mean_crps_rw_bench": round(mean_b, 6),
                "crps_skill_vs_rw_pct": round(dm_hln["skill_pct"], 2),
                "coverage_80_pct": round(100.0 * cov80_hits / n_obs, 2),
                "coverage_90_pct": round(100.0 * cov90_hits / n_obs, 2),
                "pit_u_values": pit_u_vals,
                "dm_t_stat_hln": None if dm_hln["significance_suppressed"] else dm_hln["dm_t_stat"],
                "dm_p_value_hln": None if dm_hln["significance_suppressed"] else dm_hln["p_value"],
                "dm_df": dm_hln["df"],
                "dm_status": dm_hln["status"],
                "dm_significance_suppressed": dm_hln["significance_suppressed"],
                "dm_suppressed_reason": dm_hln["suppression_reason"],
                "diebold_mariano": dm_hln,
                "gld_signal_obs_used": gld_signal_obs,
                "brier_decomposition": brier,
                "net_economic_pnl": econ,
                "economic_basis": ("next_observation_close_scenario" if econ is not None
                                   else "no_contract_roll_ledger" if not spot_reference else "insufficient_prices"),
                "economic_cost_bps_per_turn": cost_bps if econ is not None else None,
                "zero_5d_drift_enforced": horizon <= 5,
                "uses_static_272_threshold": False,
                "gold_pit_dual_track_applied": is_gold_bm,
                "gold_red_light_rule_applied": is_gold_bm,
            }
        )

    avg_cov80 = (
        round(sum(t["coverage_80_pct"] for t in out_targets) / len(out_targets), 2)
        if out_targets
        else None
    )
    avg_cov90 = (
        round(sum(t["coverage_90_pct"] for t in out_targets) / len(out_targets), 2)
        if out_targets
        else None
    )
    avg_skill = (
        round(sum(t["crps_skill_vs_rw_pct"] for t in out_targets) / len(out_targets), 2)
        if out_targets
        else None
    )
    return {
        "horizon_sessions": horizon,
        "publication_lags_days": {
            "cftc_cot": LAG_COT_DAYS,
            "eia_inventory": LAG_EIA_INV_DAYS,
            "treasury_real_yield": LAG_REAL_YIELD_DAYS,
            "shfe_curve_warehouse": LAG_SHFE_DAYS,
            "gld_tonnes": LAG_GLD_DAYS,
        },
        "summary": {
            "targets_evaluated": len(out_targets),
            "avg_coverage_80_pct": avg_cov80,
            "avg_coverage_90_pct": avg_cov90,
            "avg_crps_skill_vs_rw_pct": avg_skill,
        },
        "targets": out_targets,
    }


# ---------------------------------------------------------------------------
# 7. Public Entry Point
# ---------------------------------------------------------------------------

def evaluate_commodities_panoramic(
    repo_root: Path | str,
    include_backtest: bool = True,
    include_live_fetch: bool = False,
    *,
    as_of_override: str | None = None,
) -> dict[str, Any]:
    """Run the complete 4-layer Gold, Precious Metals & Global Commodities evaluation engine."""
    repo = Path(repo_root).resolve()
    state = build_commodity_causal_state(
        repo,
        include_live_fetch=include_live_fetch,
        as_of_override=as_of_override,
    )

    gold_layer1 = _evaluate_gold_layer1(state, root=repo)
    benchmarks_list, benchmarks_by_id = _evaluate_17_benchmarks(state, gold_layer1)
    etfs_list = _evaluate_17_etfs(repo, state, benchmarks_by_id)
    related_etfs, commodity_stocks = _evaluate_related_etfs_and_stocks(state)

    for b in benchmarks_list:
        b.pop("_raw_cones", None)

    backtest_out: dict[str, Any] | None = None
    if include_backtest:
        backtest_out = {
            "horizon_5d": run_commodity_pit_backtest(state["_stitched"], horizon=5),
            "horizon_20d": run_commodity_pit_backtest(state["_stitched"], horizon=20),
        }

    bt20_targets = ((backtest_out or {}).get("horizon_20d") or {}).get("targets") or []
    bt20_ref = next((t for t in bt20_targets if t.get("id") == "cmd_XAU"), bt20_targets[0] if bt20_targets else None)
    governance = regime_axes.build_track_governance_block(
        bt20_ref,
        market_type="a_etf",
        horizon=20,
        m_family=max(1, len(bt20_targets)),
        is_economic_signal=False,
        track_id="commodities",
        edition_id=state["edition_id"],
        target_id=(bt20_ref.get("id") if bt20_ref else None),
        model_version="commodities_pit_conformal_v2",
        repo_root=repo,
        market_state=state.get("_market_state") or {},
        gold_snapshot=state.get("_gold_snap") or {},
        core_klines=state.get("_core_klines") or {},
        etfs_offshore_klines=state.get("_etf_offshore_kl") or {},
        allow_disk_reads=False,
    )
    promotion_gate_status = governance["promotion_gate_status"]
    regime_axes_summary = governance["regime_axes_summary"]

    unique_issuers = len({s["issuer_id"] for s in commodity_stocks})
    gold_etf_count = sum(1 for e in etfs_list if e["asset_class"] == "gold")
    cmd_etf_count = sum(1 for e in etfs_list if e["asset_class"] == "commodity")

    return {
        "schema_version": 2,
        "module": "commodities_panoramic",
        "edition_id": state["edition_id"],
        "as_of_date": state["as_of_date"],
        "as_of_short": state["as_of_short"],
        "input_mode": state.get("input_mode", "edition"),
        "gold_locked": state["gold_locked"],
        "promotion_gate_status": promotion_gate_status,
        "regime_axes_summary": regime_axes_summary,
        "coverage": {
            "benchmarks": len(benchmarks_list),
            "etfs_total": len(etfs_list),
            "etfs_gold": gold_etf_count,
            "etfs_commodity": cmd_etf_count,
            "related_resource_equity_etfs": len(related_etfs),
            "commodity_issuers": unique_issuers,
            "commodity_stock_listings": len(commodity_stocks),
            "dossiers_matched": sum(1 for s in commodity_stocks if s["dossier_present"]),
            "factor_graph_nodes": len(COMMODITY_FACTOR_NODES),
            "active_factor_nodes": len(state["active_nodes"]),
            "upcoming_vol_only_events": len(state["upcoming_calendar_events"]),
        },
        "data_provenance": {
            "archive_sha256": state["_stitched"]["archive"]["archive_sha256"],
            "sge_same_ts_premium_rmb": state["sge_same_ts_premium_rmb"],
            "eia_fallback_mode": state["_stitched"]["eia_fallback"]["mode"],
            "eia_weekly_inventory_observations": state["weekly_inventory_releases"],
            "manufacturing_pmi": state["manufacturing_pmi_input"],
            "eia_archive_429_issues": state["_stitched"]["eia_fallback"]["archive_api_429_issues"],
            "btc_liquidity_canary": state["btc_liquidity_canary"],
            "g4_hike_probs": state["g4_hike_probs"],
            "same_date_us2y_effr_spread_bp": state["same_date_us2y_effr_spread_bp"],
            "macro_input_evidence": state["macro_input_evidence"],
            "directional_news": state["directional_news_evidence"],
            "tips_coupling": state["tips_coupling"],
            "caveats": state["caveats"],
        },
        "layer1_gold_valuation_and_policy": gold_layer1,
        "active_factor_radar": state["active_nodes"],
        "upcoming_calendar_vol_events": state["upcoming_calendar_events"],
        "benchmarks": benchmarks_list,
        "etfs": etfs_list,
        "related_resource_equity_etfs": related_etfs,
        "commodity_stocks": commodity_stocks,
        "causal_backtest": backtest_out,
        "backtest_model_basis": "five_factor_ridge_price_proxy",
        "live_interval_model_basis": "factor_graph_adjusted_price_interval",
    }

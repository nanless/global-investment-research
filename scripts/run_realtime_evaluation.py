#!/usr/bin/env python3
"""Run real-time Dual-Engine evaluation v2 directly on repository K-lines and SSOT state.

Strictly read-only by default (prints compact JSON summary or writes to explicit `--out` path).
Computes on live repository history:
  1. Walk-forward 5d & 20d Rogers-Satchell + GJR-HAR + Adaptive Conformal Risk Cones
     with out-of-sample CRPS, 80%/90% empirical coverage, and Diebold-Mariano HAC t-stats.
  2. Real 7-Factor Financial Stress & Correlation Index (FSCI) using actual 20d rolling
     Equity-Bond and Equity-Gold return correlations from `equity/state/klines/core.json`.
  3. Ledoit-Wolf Shrinkage Risk-Parity allocation strictly respecting the live Gold red-light mutex.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from hashlib import sha256
import math
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if not __package__:  # pragma: no cover
    sys.path.insert(0, str(REPO_ROOT))

from scripts.gir_core import canonical_dumps, now_cst_iso, safe_float
from scripts.gir_core import market_inputs as _market_inputs
from scripts.gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time, requires_gold_receipts
from scripts.gir_core.market_inputs import select_known_shard
from scripts.gir_core.time_cst import CST, parse_iso_aware
from scripts.market_risk_cards import _fx_three_day_change
from scripts.models_v2 import ashare_valuation, dual_track_signals, fx_accounting, global_all_assets, macro_alloc_v2, method_cards, risk_cones
from scripts.providers import cboe, us_cash_calendar
from scripts.quote_sessions import valid_iso_date
from scripts.state_transaction import state_read_lock

try:
    from gold import entry_rules as gold_entry_rules
except Exception:  # pragma: no cover
    gold_entry_rules = None  # type: ignore[assignment]

CONE_TARGETS: tuple[tuple[str, str], ...] = (
    ("a_share_shcomp", "idx_sh000001"),
    ("a_share_csi300", "idx_sh000300"),
    ("hk_hsi", "idx_hkHSI"),
    ("us_sp500", "idx_SPX"),
    ("us_ndx", "idx_NDX"),
    ("gold_xau", "cmd_XAU"),
)

CASH_RISK_SERIES = {
    "idx_sh000001": "a-share", "idx_sh000300": "a-share", "idx_hkHSI": "hk-stock",
    "idx_SPX": "us-stock", "idx_NDX": "us-stock", "idx_VIX": "us-stock",
}
NON_CASH_RISK_SERIES = (
    "cmd_XAU", "rate_US10Y", "rate_DFII10", "fx_USDCNY", "fx_USDHKD", "fx_USDJPY",
    "fx_EURUSD", "idx_TOPIX", "idx_GDAXI",
)
CORE_KLINES_PATH = "equity/state/klines/core.json"
OFFSHORE_ETF_KLINES_PATH = "equity/state/klines/etfs_offshore.json"
ONSHORE_ETF_KLINES_PATH = "equity/state/klines/etfs_onshore.json"

SPDR_SECTOR_IDS: tuple[str, ...] = (
    "etf_XLK", "etf_XLF", "etf_XLE", "etf_XLV", "etf_XLI", "etf_XLY",
    "etf_XLP", "etf_XLU", "etf_XLB", "etf_XLRE", "etf_XLC",
)
ONSHORE_BOND_IDS: tuple[str, ...] = ("etf_511090", "etf_511260", "etf_511360")


def _risk_sessions(market: str | None, first: str, last: str, cutoff: str, overrides=None) -> list[str]:
    if market:
        return risk_cones.cash_session_days(market, first, last, cutoff, overrides)
    first_day, last_day = date.fromisoformat(first), date.fromisoformat(last)
    # XAU uses the weekday observation schedule for this vendor series.
    # The observed-day convention does not establish an exchange close for spot gold.
    return [
        day.isoformat() for offset in range((last_day - first_day).days + 1)
        if (day := first_day + timedelta(days=offset)).weekday() < 5
    ]


def _risk_series_at_cutoff(core: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    try:
        stop = parse_iso_aware(state["as_of_cst"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}
    stop_iso = stop.isoformat()
    overrides = state.get("calendar_overrides")
    raw = core.get("series", {})
    selected = {}
    for key in (*CASH_RISK_SERIES, *NON_CASH_RISK_SERIES):
        market = CASH_RISK_SERIES.get(key)
        entry = raw.get(key, {}) if isinstance(raw, dict) else None
        if not isinstance(entry, dict) or not isinstance(entry.get("bars", []), list):
            selected[key] = {"invalid_series": True}
            continue
        clock_zone = us_cash_calendar.NEW_YORK if market == "us-stock" else CST
        last_local_day = stop.astimezone(clock_zone).date()
        if not market:
            # Date-only non-cash bars have no first-receipt or final-session timestamp.
            last_local_day -= timedelta(days=1)
        day_limit = last_local_day.isoformat()
        available = []
        for bar in entry.get("bars") or ():
            day = valid_iso_date(bar[0]) if isinstance(bar, list) and len(bar) >= 5 else None
            if day and day <= day_limit:
                available.append(bar)
        series = {"bars": available}
        if available and (market or key == "cmd_XAU"):
            first, last = min(bar[0] for bar in available), max(bar[0] for bar in available)
            declared_last = min(valid_iso_date(entry.get("latest_date")), day_limit)
            core_first = valid_iso_date(entry.get("core_first_date"))
            calendar_start = core_first if (core_first and core_first > first and core_first <= day_limit) else first
            try:
                recent_sessions = _risk_sessions(market, calendar_start, day_limit, stop_iso, overrides)
            except ValueError:
                series["calendar_unavailable"] = True
                if market:
                    series["bars"] = []
            else:
                if calendar_start > first:
                    prefix_days = sorted({bar[0] for bar in available if bar[0] < calendar_start})
                    sessions = prefix_days + [day for day in recent_sessions if day >= calendar_start]
                else:
                    sessions = recent_sessions
                open_days = set(sessions)
                series["session_days"] = [day for day in sessions if day <= max(last, declared_last)]
                series["latest_completed_session"] = recent_sessions[-1] if recent_sessions else (sessions[-1] if sessions else None)
                series["bars"] = [bar for bar in available if bar[0] in open_days]
        selected[key] = series
    return selected


def _estimate_risk_cones(
    series: dict[str, Any],
    vix_close: float | None,
    vxn_close: float | None = None,
) -> tuple[dict, dict, dict]:
    estimates: dict[str, dict] = {"5d": {}, "20d": {}}
    status = {}
    errors = {}
    for label, kid in CONE_TARGETS:
        entry = series.get(kid) or {}
        bars = entry.get("bars") or []
        latest = entry.get("latest_completed_session")
        historical = bool(bars and latest and bars[-1][0] < latest)
        # Never pass SPX VIX into Nasdaq-100 (`us_ndx`): pass VXN only when explicitly observed, else None.
        if historical:
            iv_hint = None
        elif label == "us_sp500":
            iv_hint = vix_close
        elif label == "us_ndx":
            iv_hint = vxn_close
        else:
            iv_hint = None
        status[label] = {}
        for horizon, minimum in ((5, 95), (20, 115)):
            period = f"{horizon}d"
            if entry.get("invalid_series"):
                status[label][period] = "unavailable"
                errors[f"{label}/{period}"] = "invalid_series"
                continue
            if entry.get("calendar_unavailable"):
                status[label][period] = "unavailable"
                errors[f"{label}/{period}"] = "unverified_session_calendar"
                continue
            if len(bars) < minimum:
                status[label][period] = "insufficient_data"
                continue
            try:
                result = risk_cones.walkforward_conformal_risk_cone(
                    bars, horizon=horizon, implied_vol_ann_pct=iv_hint,
                    session_days=entry.get("session_days"), minimum_bars=minimum,
                )
            except risk_cones.InsufficientSessionHistory:
                status[label][period] = "insufficient_data"
                errors[f"{label}/{period}"] = "insufficient_uninterrupted_sessions"
                continue
            except Exception as exc:  # Keep independent markets and horizons available.
                status[label][period] = "unavailable"
                errors[f"{label}/{period}"] = type(exc).__name__
                continue
            if not isinstance(result, dict) or not result:
                status[label][period] = "unavailable"
                errors[f"{label}/{period}"] = "empty_result"
                continue
            if (
                result.get("cone_tier") == "log_har_ewma_dtaci"
                and iv_hint is not None
                and result.get("live_overlay") is None
            ):
                # Tier 1 never blends unvalidated 30% last-bar IV; attach read-only reference metadata only.
                result["live_overlay"] = {
                    "implied_vol_ann_pct": round(float(iv_hint), 2),
                    "blend_weight": 0.0,
                    "mode": "tier1_pit_reference_only",
                }
            estimates[period][label] = result
            if historical:
                result["latest_completed_session"] = latest
                status[label][period] = "historical_reference"
            else:
                status[label][period] = "ready"
    return estimates, status, errors


def _load_optional_shard_series(
    repo: Path,
    relative_path: str,
    state: dict[str, Any],
    *,
    keys: tuple[str, ...],
    market: str | None = None,
    frozen_input: dict[str, Any] | None = None,
    frozen_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load and cutoff-filter an auxiliary K-line shard without mutating shared_input_sha256."""
    shard_path = repo / relative_path
    if not shard_path.is_file():
        return {}, {"status": "unavailable"}
    try:
        raw = shard_path.read_bytes()
        doc = json.loads(raw)
        cutoff = state.get("as_of_cst")
        edition = state.get("edition_id")
        stop = parse_iso_aware(cutoff)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}, {"status": "unavailable"}

    bounded_doc, evidence = _market_inputs.select_known_shard(
        repo,
        relative_path,
        doc,
        sha256(raw).hexdigest(),
        cutoff,
        frozen_input=frozen_input,
        frozen_key=frozen_key,
        expected_edition_id=edition,
    )
    raw_series = bounded_doc.get("series") if isinstance(bounded_doc, dict) else None
    if not isinstance(raw_series, dict):
        return {}, evidence

    stop_iso = stop.isoformat()
    overrides = state.get("calendar_overrides")
    clock_zone = us_cash_calendar.NEW_YORK if market == "us-stock" else CST
    last_local_day = stop.astimezone(clock_zone).date()
    if not market:
        last_local_day -= timedelta(days=1)
    day_limit = last_local_day.isoformat()

    selected: dict[str, Any] = {}
    for key in keys:
        entry = raw_series.get(key)
        if not isinstance(entry, dict) or not isinstance(entry.get("bars"), list):
            continue
        available = [
            bar
            for bar in entry["bars"]
            if isinstance(bar, list) and len(bar) >= 5 and (day := valid_iso_date(bar[0])) and day <= day_limit
        ]
        if available and market:
            first = min(bar[0] for bar in available)
            try:
                open_days = set(_risk_sessions(market, first, day_limit, stop_iso, overrides))
                available = [bar for bar in available if bar[0] in open_days]
            except ValueError:
                available = []
        selected[key] = {"bars": available}
    return selected, evidence


def _aligned_log_returns(
    series: dict[str, Any],
    key_map: dict[str, str],
    *,
    max_days: int = 120,
) -> tuple[list[str], dict[str, list[float]]]:
    close_maps: dict[str, dict[str, float]] = {}
    for label, kid in key_map.items():
        bars = (series.get(kid) or {}).get("bars") or []
        close_maps[label] = {
            str(b[0]): float(b[4])
            for b in bars
            if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
        }
    common_dates = sorted(set.intersection(*(set(m) for m in close_maps.values()))) if close_maps else []
    common_dates = common_dates[-(max_days + 1) :]
    if len(common_dates) < 2:
        return common_dates, {}
    out: dict[str, list[float]] = {label: [] for label in key_map}
    for i in range(1, len(common_dates)):
        d0, d1 = common_dates[i - 1], common_dates[i]
        for label in key_map:
            out[label].append(math.log(close_maps[label][d1] / close_maps[label][d0]))
    return common_dates, out


ALLOCATION_SERIES = {
    "a_share": "idx_sh000300",
    "hk_stock": "idx_hkHSI",
    "us_stock": "idx_SPX",
    "gold": "cmd_XAU",
    "usd_cny": "fx_USDCNY",
    "usd_hkd": "fx_USDHKD",
}


def _cny_allocation_returns(series: dict[str, Any]) -> tuple[list[str], dict[str, list[float]]]:
    dates, returns = _aligned_log_returns(series, ALLOCATION_SERIES, max_days=90)
    if not returns:
        return dates, {}
    usd_cny, usd_hkd = returns["usd_cny"], returns["usd_hkd"]
    return dates, {
        "a_share": returns["a_share"],
        "hk_stock": [
            hk + fx_accounting.cross_fx_log_return_to_cny(usd, cross)
            for hk, usd, cross in zip(returns["hk_stock"], usd_cny, usd_hkd)
        ],
        "us_stock": [us + fx_accounting.cross_fx_log_return_to_cny(fx) for us, fx in zip(returns["us_stock"], usd_cny)],
        "gold": [gold + fx_accounting.cross_fx_log_return_to_cny(fx) for gold, fx in zip(returns["gold"], usd_cny)],
    }


def _rmb_all_weather_cny_returns(
    core_series: dict[str, Any],
    onshore_series: dict[str, Any],
    *,
    max_days: int = 120,
) -> tuple[list[str], dict[str, list[float]], list[str]]:
    """Build exact multiplicative CNY return panel for the Two-Stage Core-Reserve RMB All-Weather allocator."""
    pool: dict[str, Any] = {**core_series, **onshore_series}
    specs: dict[str, dict[str, Any]] = {
        "a_share": {"series_id": "idx_sh000300", "currency": "CNY"},
        "hk_stock": {"series_id": "idx_hkHSI", "currency": "HKD", "usd_cny_id": "fx_USDCNY", "usd_ccy_id": "fx_USDHKD"},
        "us_stock": {"series_id": "idx_SPX", "currency": "USD", "usd_cny_id": "fx_USDCNY"},
        "gold": {"series_id": "cmd_XAU", "currency": "USD", "usd_cny_id": "fx_USDCNY"},
    }
    selectors: list[str] = [f"core_klines#{series_id}" for series_id in ALLOCATION_SERIES.values()]

    # Add non-US global satellites when aligned bars + FX legs exist at cutoff
    if (core_series.get("idx_TOPIX") or {}).get("bars") and (core_series.get("fx_USDJPY") or {}).get("bars"):
        specs["jp_stock"] = {"series_id": "idx_TOPIX", "currency": "JPY", "usd_cny_id": "fx_USDCNY", "usd_ccy_id": "fx_USDJPY"}
        selectors.extend(["core_klines#idx_TOPIX", "core_klines#fx_USDJPY"])
    if (core_series.get("idx_GDAXI") or {}).get("bars") and (core_series.get("fx_EURUSD") or {}).get("bars"):
        specs["eu_stock"] = {"series_id": "idx_GDAXI", "currency": "EUR", "usd_cny_id": "fx_USDCNY", "ccy_usd_id": "fx_EURUSD"}
        selectors.extend(["core_klines#idx_GDAXI", "core_klines#fx_EURUSD"])

    # Add onshore CGB & MMF sleeves when etfs_onshore.json is available at cutoff
    if (onshore_series.get("etf_511090") or {}).get("bars"):
        specs["cn_30y_cgb"] = {"series_id": "etf_511090", "currency": "CNY"}
        selectors.append("etfs_onshore_klines#etf_511090")
    if (onshore_series.get("etf_511260") or {}).get("bars"):
        specs["cn_10y_cgb_511260"] = {"series_id": "etf_511260", "currency": "CNY"}
        selectors.append("etfs_onshore_klines#etf_511260")
    if (onshore_series.get("etf_511360") or {}).get("bars"):
        specs["cn_mmf_511360"] = {"series_id": "etf_511360", "currency": "CNY"}
        selectors.append("etfs_onshore_klines#etf_511360")

    dates, rets = fx_accounting.aligned_cny_returns_from_bars(specs, pool, max_days=max_days, log_returns=True)
    if len(dates) >= 10 and rets:
        return dates, rets, selectors

    # Fallback to base 4-asset CNY allocation series when expanded intersection is too short
    base_dates, base_rets = _cny_allocation_returns(core_series)
    base_selectors = [f"core_klines#{series_id}" for series_id in ALLOCATION_SERIES.values()]
    return base_dates, base_rets, base_selectors


def _equity_pair_window(
    series: dict[str, Any],
    other_id: str,
    *,
    yield_proxy: bool = False,
    window_days: int = 20,
    min_samples: int | None = None,
) -> dict[str, Any]:
    required = window_days if min_samples is None else min_samples
    dates, returns = _aligned_log_returns(series, {"equity": "idx_SPX", "other": other_id}, max_days=window_days)
    count = max(0, len(dates) - 1)
    correlation = None
    if count >= required and count >= 5:
        other = returns["other"]
        if yield_proxy:
            other = [-change for change in other]
        correlation = macro_alloc_v2.pearson_corr(returns["equity"], other)
    return {
        "start_date": dates[0] if dates else None,
        "end_date": dates[-1] if dates else None,
        "samples": count,
        "correlation": correlation,
        "series": ["idx_SPX", other_id],
        "negative_yield_change_proxy": yield_proxy,
    }


def _bond_correlation_window(core_series: dict[str, Any], offshore_series: dict[str, Any]) -> dict[str, Any]:
    """Compute genuine 120-day rolling SPX <-> TLT correlation; fall back to 120d US10Y proxy only if TLT absent."""
    if (offshore_series.get("etf_TLT") or {}).get("bars"):
        merged = {"idx_SPX": core_series.get("idx_SPX") or {}, "etf_TLT": offshore_series["etf_TLT"]}
        tlt_win = _equity_pair_window(merged, "etf_TLT", yield_proxy=False, window_days=120, min_samples=60)
        if tlt_win["correlation"] is not None:
            tlt_win["source_selectors"] = ["core_klines#idx_SPX", "etfs_offshore_klines#etf_TLT"]
            tlt_win["window_days"] = 120
            tlt_win["method"] = "120d_spx_tlt"
            return tlt_win

    fallback = _equity_pair_window(core_series, "rate_US10Y", yield_proxy=True, window_days=120, min_samples=20)
    fallback["source_selectors"] = ["core_klines#idx_SPX", "core_klines#rate_US10Y"]
    fallback["window_days"] = 120
    fallback["method"] = "120d_us10y_neg_yield_proxy"
    return fallback


def _spdr_11_correlation_window(offshore_series: dict[str, Any], *, window_days: int = 20) -> dict[str, Any]:
    """Compute 20-day realized average pairwise correlation across the 11 US SPDR sector ETFs."""
    available = {sid: sid for sid in SPDR_SECTOR_IDS if (offshore_series.get(sid) or {}).get("bars")}
    if len(available) < 6:
        return {
            "start_date": None,
            "end_date": None,
            "samples": 0,
            "correlation": None,
            "num_sectors": len(available),
            "num_pairs": 0,
            "series": sorted(available),
            "cor1m_replacement_method": "11_spdr_20d_realized_pairwise_corr",
        }
    dates, rets = _aligned_log_returns(offshore_series, available, max_days=window_days)
    count = max(0, len(dates) - 1)
    if count < window_days:
        return {
            "start_date": dates[0] if dates else None,
            "end_date": dates[-1] if dates else None,
            "samples": count,
            "correlation": None,
            "num_sectors": len(available),
            "num_pairs": 0,
            "series": sorted(available),
            "cor1m_replacement_method": "11_spdr_20d_realized_pairwise_corr",
        }
    stats = macro_alloc_v2.compute_spdr_11_realized_corr(rets, window=window_days)
    return {
        "start_date": dates[0],
        "end_date": dates[-1],
        "samples": count,
        "series": sorted(available),
        **stats,
    }


def _estimate_vix_risk_cone(
    series: dict[str, Any],
    *,
    vix3m_close: float | None = None,
    horizon: int = 5,
) -> dict[str, Any] | None:
    """Compute independent VIX Log-OU + Positive Vol-of-Vol Leverage (+35.6%) diagnostic cone."""
    entry = series.get("idx_VIX") or {}
    if entry.get("invalid_series") or entry.get("calendar_unavailable"):
        return None
    bars = entry.get("bars") or []
    if not bars:
        return None
    latest = entry.get("latest_completed_session")
    historical = bool(latest and bars[-1][0] < latest)
    try:
        res = risk_cones.build_vix_risk_cone(
            bars,
            horizon=horizon,
            vix3m_close=None if historical else vix3m_close,
            session_days=entry.get("session_days"),
        )
    except (risk_cones.InsufficientSessionHistory, ValueError, TypeError):
        return None
    if historical and isinstance(res, dict):
        res["latest_completed_session"] = latest
    return res


def _evaluate_gold_dual_track_live(core_series: dict[str, Any], gold_inputs: dict[str, Any], *, root: Path | None = None) -> dict[str, Any] | None:
    """Compute D1 Gold Dual-Track 2-parameter dynamic gate on cutoff-bounded gold & strictly lagged DFII10."""
    if gold_entry_rules is None:
        return None
    dt = gold_inputs.get("gold_dual_track")
    if requires_gold_receipts(gold_inputs):
        from gold.dual_track_inputs import replay_gold_inputs, verify_gold_budget
        try:
            model, _, _ = replay_gold_inputs(root or Path(__file__).resolve().parents[1], gold_inputs)
            verify_gold_budget(dt, model)
            return model
        except (KeyError, OSError, ValueError, TypeError, OverflowError, AttributeError):
            return None
    # Historical editions without source receipts retain their original calculation.
    xau_bars = (core_series.get("cmd_XAU") or {}).get("bars") or []
    xau_prices = [
        float(b[4])
        for b in xau_bars
        if isinstance(b, list)
        and len(b) >= 5
        and isinstance(b[4], (int, float))
        and not isinstance(b[4], bool)
        and math.isfinite(float(b[4]))
        and b[4] > 0
    ]
    if len(xau_prices) < 21:
        return None
    dfii_bars = (core_series.get("rate_DFII10") or {}).get("bars") or []
    dfii_vals = [
        float(b[4])
        for b in dfii_bars
        if isinstance(b, list)
        and len(b) >= 5
        and isinstance(b[4], (int, float))
        and not isinstance(b[4], bool)
        and math.isfinite(float(b[4]))
    ]
    # Strictly lag DFII10 by 1 session (t-1): empty when len < 2, NEVER unlagged!
    dfii_lag1 = dfii_vals[:-1]
    pit_override = safe_float(gold_inputs.get("dfii10_percentile_20y"))
    # Only use snapshot pit_override as fallback when lagged daily history has < 60 observations
    use_pit_override = (pit_override / 100.0) if (len(dfii_lag1) < 60 and pit_override is not None) else None
    gvz = safe_float(gold_inputs.get("gvz_close"))
    try:
        return gold_entry_rules.evaluate_gold_dual_track(
            gold_prices=xau_prices,
            gvz_ann_pct=gvz,
            dfii10_pit_percentile=use_pit_override,
            dfii10_history_lag1=dfii_lag1 if dfii_lag1 else None,
        )
    except ValueError:
        return None


def run_evaluation(
    root: Path = REPO_ROOT,
    *,
    include_ashare_panoramic: bool = True,
    include_global_all_assets: bool = True,
    include_backtest: bool = True,
) -> dict[str, Any]:
    repo = root.resolve()
    with state_read_lock(repo):
        return _evaluate_locked(repo, include_ashare_panoramic, include_global_all_assets, include_backtest)


def _model_inputs_at_cutoff(repo, cutoff):
    from scripts.freeze_research_inputs import replay_inputs

    try:
        parse_iso_aware(cutoff)
        return replay_inputs(repo, cutoff), False
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        return None, True


def _frozen_input_comparison(repo, edition, cutoff, observed_hashes, *, resolved=None):
    """Compare the actual shared inputs against the same cutoff's existing frozen contract."""
    from scripts.freeze_research_inputs import MODEL_FILES

    source_keys = {key: str(path) for key, path in MODEL_FILES.items() if str(path) in observed_hashes}
    info = {"status": "unavailable", "shared_source_keys": list(source_keys)}
    if len(source_keys) != 3 or not cutoff:
        return info
    snapshot, failure = _model_inputs_at_cutoff(repo, cutoff) if resolved is None else resolved
    if failure:
        return {**info, "status": "verification_failed"}
    if snapshot is None:
        return {**info, "status": "no_version_by_cutoff"}
    hashes = snapshot["source_sha256"]
    match = {key: hashes.get(key) == observed_hashes[path] for key, path in source_keys.items()}
    return {
        **info,
        "status": "same_edition_and_bytes" if snapshot["edition_id"] == edition and all(match.values()) else "version_differs",
        "frozen_edition_id": snapshot["edition_id"],
        "frozen_captured_at": snapshot["captured_at"],
        "shared_hash_matches": match,
    }


def _stress_factor_evidence(values, fsci, *, vix_day, term_evidence, move_key, jpy_days, bond):
    bond_selectors = tuple(bond.get("source_selectors") or ("core_klines#" + key for key in bond["series"]))
    bond_val_key = "eq_bond_corr_120d" if values.get("eq_bond_corr_120d") is not None else "eq_bond_corr_20d"
    lookups = (
        ("vix_stress", "vix", "指数点", ("gold_snapshot#vix_close",), vix_day, None),
        ("vol_term_stress", "vix_to_vix3m", "倍",
         ("gold_snapshot#vix_term_evidence.vix", "gold_snapshot#vix_term_evidence.vix3m"), vix_day, None),
        ("rate_vol_move", "move", "指数点", ("gold_snapshot#" + move_key,), None, None),
        ("credit_hy_oas", "hy_oas_pct", "百分点", ("gold_snapshot#hy_oas_bp",), None, None),
        ("funding_sofr_iorb", "sofr_iorb_bp", "基点", ("gold_snapshot#sofr_iorb_bp",), None, None),
        ("carry_usdjpy_3d", "usdjpy_3d_pct", "%", ("market_state#cross_market_linkages.crisis_correlation_brake.usdjpy_3d_evidence",), jpy_days[1], jpy_days[0]),
        ("stock_bond_corr_breakdown", bond_val_key, "相关系数",
         bond_selectors, bond["end_date"], bond["start_date"]),
    )
    return {
        factor: {
            "model_input": values.get(key), "unit": unit,
            "source_selectors": list(selectors), "observed_date": end if values.get(key) is not None else None,
            "reference_start_date": start if values.get(key) is not None else None,
            "component_score": fsci["components"].get(factor),
            **({"source_receipts": {symbol: term_evidence[symbol.lower()] for symbol in cboe.VOL_TERM_SYMBOLS}}
               if factor == "vol_term_stress" and term_evidence else {}),
            **({"aligned_returns": bond["samples"], "negative_yield_change_proxy": bond["negative_yield_change_proxy"],
                "window_days": bond.get("window_days", 20), "method": bond.get("method")}
               if factor == "stock_bond_corr_breakdown" else {}),
        }
        for factor, key, unit, selectors, end, start in lookups
    }


def _evaluate_locked(
    repo: Path, include_ashare_panoramic: bool, include_global_all_assets: bool, include_backtest: bool,
) -> dict[str, Any]:
    # Panoramic engines reopen state files. Keep the same shared lock until all finish.
    fingerprints = {}

    def load_shared(path: str) -> dict[str, Any]:
        raw = (repo / path).read_bytes()
        fingerprints[path] = sha256(raw).hexdigest()
        return json.loads(raw)

    gold = load_shared("gold/data_snapshot.json")
    state = load_shared("equity/state/market_state.json")
    core = load_shared(CORE_KLINES_PATH)
    edition, cutoff = state.get("edition_id"), state.get("as_of_cst")
    resolved = _model_inputs_at_cutoff(repo, cutoff)
    risk_core, risk_source = select_known_shard(
        repo, CORE_KLINES_PATH, core, fingerprints[CORE_KLINES_PATH], cutoff,
        frozen_input=resolved[0], frozen_key="core_klines",
    )
    gold_time = gold_snapshot_time(gold, edition=edition, cutoff=cutoff)
    gold_inputs = gold if gold_time is not None else {}

    # Load cutoff-bounded optional ETF shards (TLT + 11 SPDRs for FSCI; 511090/511260/511360 for RMB All-Weather)
    offshore_series, _ = _load_optional_shard_series(
        repo,
        OFFSHORE_ETF_KLINES_PATH,
        state,
        keys=("etf_TLT", *SPDR_SECTOR_IDS),
        market="us-stock",
        frozen_input=resolved[0],
        frozen_key=None,
    )
    onshore_series, _ = _load_optional_shard_series(
        repo,
        ONSHORE_ETF_KLINES_PATH,
        state,
        keys=ONSHORE_BOND_IDS,
        market="a-share",
        frozen_input=resolved[0],
        frozen_key="etf_onshore_klines",
    )

    # A missing optional module does not suppress independent price and pressure results.
    panoramic: dict[str, Any] | None = None
    if include_ashare_panoramic:
        try:
            panoramic = ashare_valuation.evaluate_ashare_panoramic(
                repo, include_backtest=include_backtest
            )
        except Exception:  # noqa: BLE001
            panoramic = None

    all_assets_res: dict[str, Any] | None = None
    if include_global_all_assets:
        try:
            all_assets_res = global_all_assets.evaluate_global_all_assets(
                repo,
                ashare_panoramic=panoramic,
                include_backtest=include_backtest,
                include_live_fetch=False,
                parallel=True,
            )
        except Exception:  # noqa: BLE001
            all_assets_res = None

    spliced_risk_core = ashare_valuation.splice_long_history_klines(
        repo,
        risk_core,
        cutoff_iso=cutoff,
        max_bars=ashare_valuation.MAX_CONE_BARS,
    )
    series = _risk_series_at_cutoff(spliced_risk_core, state)
    vix_close = safe_float(gold_inputs.get("vix_close"))
    vxn_close = safe_float(gold_inputs.get("vxn_close"))
    if vxn_close is None:
        vxn_close = safe_float(gold_inputs.get("vxn"))

    cones, risk_status, risk_errors = _estimate_risk_cones(series, vix_close, vxn_close=vxn_close)

    gold_window = _equity_pair_window(series, "cmd_XAU")
    bond_window = _bond_correlation_window(series, offshore_series)
    spdr_window = _spdr_11_correlation_window(offshore_series, window_days=20)

    # Use the same verified same-time fixing as the public risk card and regime axes.
    brake = (state.get("cross_market_linkages") or {}).get("crisis_correlation_brake") or {}
    usdjpy_3d, _ = _fx_three_day_change(brake, cutoff)
    fx_record = brake.get("usdjpy_3d_evidence") if usdjpy_3d is not None else {}
    jpy_days = tuple((fx_record.get(k) or {}).get("date") for k in ("start", "end"))

    # Extract full 7 live FSCI inputs from US/FI panoramic & SSOT snapshots
    # UX2 is a futures settlement, not the Cboe three-month constant-maturity index.
    vix_day = gold_inputs.get("vix_10d_window_end")
    term_evidence = cboe.snapshot_vol_term_evidence(
        gold_inputs, cutoff_cst=cutoff, calendar_overrides=state.get("calendar_overrides"),
    )
    vix_to_vix3m = term_evidence["vix"]["close"] / term_evidence["vix3m"]["close"] if term_evidence else None
    vix3m_verified_close = term_evidence["vix3m"]["close"] if term_evidence else None
    vix_risk_cone = _estimate_vix_risk_cone(series, vix3m_close=vix3m_verified_close, horizon=5)
    move_key = "move_index_close"
    move_val = safe_float(gold_inputs.get(move_key))
    if move_val is None:
        move_key = "move_index"
        move_val = safe_float(gold_inputs.get(move_key))
    hy_oas_bp = safe_float(gold_inputs.get("hy_oas_bp"))
    hy_oas_pct = round(hy_oas_bp / 100.0, 3) if hy_oas_bp is not None else None
    sofr_iorb_bp = safe_float(gold_inputs.get("sofr_iorb_bp"))
    fsci_inputs = dict(
        vix=vix_close,
        vix_to_vix3m=vix_to_vix3m,
        move=move_val,
        hy_oas_pct=hy_oas_pct,
        sofr_iorb_bp=sofr_iorb_bp,
        usdjpy_3d_pct=usdjpy_3d,
        eq_bond_corr_120d=bond_window["correlation"],
        eq_gold_corr_20d=gold_window["correlation"],
        spdr_11_corr_20d=spdr_window["correlation"],
    )
    fsci = macro_alloc_v2.compute_fsci_7factor(**fsci_inputs)
    fsci_evidence = _stress_factor_evidence(
        fsci_inputs, fsci, vix_day=vix_day, term_evidence=term_evidence, move_key=move_key,
        jpy_days=jpy_days,
        bond=bond_window,
    )

    sofr, effr = safe_float(gold_inputs.get("sofr_pct")), safe_float(gold_inputs.get("effr_pct"))
    fsci["usdjpy_3d_reference_date"] = jpy_days[0]
    fsci["sofr_minus_effr_bp_separate_reference"] = (
        round((sofr - effr) * 100.0, 2) if sofr is not None and effr is not None else None
    )

    gold_locked = not gold_buy_authorized(gold, root=repo, edition=edition, cutoff=cutoff)
    gold_dual_track = _evaluate_gold_dual_track_live(series, gold_inputs, root=repo)
    gold_locked = gold_locked or gold_dual_track is None

    alloc_dates, alloc_rets, alloc_selectors = _rmb_all_weather_cny_returns(series, onshore_series)
    rp_alloc = (
        macro_alloc_v2.two_stage_rmb_all_weather(
            alloc_rets,
            fsci_regime=fsci["regime"],
            target_ann_vol_pct=6.0,
            gold_locked=gold_locked,
            gold_dual_track_cap_pct=gold_dual_track["total_gold_cap_pct"] if gold_dual_track else None,
            stock_bond_fire_regime=bool(fsci.get("stock_bond_fire_regime")),
        )
        if len(alloc_dates) >= 10 and alloc_rets
        else None
    )

    dual_track_res = None
    try:
        dual_track_res = dual_track_signals.evaluate_all_assets_dual_track(
            repo,
            global_all_assets=all_assets_res,
            include_backtest=include_backtest,
        )
    except Exception:
        dual_track_res = None

    tracks = dict(all_assets_res or {})
    aggregated_ashare = tracks.get("ashare_panoramic")
    panoramic = panoramic or aggregated_ashare
    if panoramic is not None:
        tracks["ashare_panoramic"] = panoramic
    model_status = {
        "ashare": "ready" if panoramic else (
            "unavailable" if include_ashare_panoramic or include_global_all_assets else "disabled"
        ),
    }
    for station, key in {
        "us": "us_panoramic",
        "hk": "hk_panoramic",
        "global_satellites": "global_satellites_panoramic",
        "commodities": "commodities_panoramic",
        "fixed_income": "fixed_income_panoramic",
        "channels_12": "channel_scores_12",
    }.items():
        result = tracks.get(key)
        model_status[station] = (
            "ready" if isinstance(result, dict) and result else
            "unavailable" if include_global_all_assets else "disabled"
        )
    measured_methods = method_cards.build_method_cards(
        edition, panoramic=panoramic or {}, tracks=tracks,
        market_state=state, stress=fsci, allocation=rp_alloc,
    )
    return {
        "schema_version": 2,
        "generated_at_cst": now_cst_iso(),
        "snapshot_cutoff_cst": cutoff,
        "shared_input_sha256": fingerprints,
        "frozen_input_comparison": _frozen_input_comparison(repo, edition, cutoff, fingerprints, resolved=resolved),
        "risk_series_input": risk_source,
        "stress_gold_snapshot_at": gold_time.isoformat() if gold_time is not None else None,
        "edition_id": edition,
        "model_status": model_status,
        "gold_locked": gold_locked,
        "gold_dual_track": gold_dual_track,
        "fsci_7factor": fsci,
        "method_cards": measured_methods,
        "stress_factor_inputs": fsci_evidence,
        "allocation_input_window": {
            "currency": "CNY",
            "time_basis": "completed_cash_sessions_and_prior_dated_non_cash_bars",
            "start_date": alloc_dates[0] if alloc_dates else None,
            "end_date": alloc_dates[-1] if alloc_dates else None,
            "aligned_returns": max(0, len(alloc_dates) - 1),
            "source_selectors": alloc_selectors
            + ["gold_snapshot#new_buy_allowed", "gold_snapshot#tier_code", "gold_snapshot#tier1_gates"],
        },
        "pair_windows": {
            "stock_gold": gold_window,
            "stock_bond": bond_window,
            "spdr_11_sector_corr": spdr_window,
        },
        "risk_cones_5d": cones["5d"],
        "risk_cones_20d": cones["20d"],
        "vix_risk_cone": vix_risk_cone,
        "risk_status": risk_status,
        "risk_errors": risk_errors,
        "risk_parity_equity_gold_sleeve": rp_alloc,
        "rmb_all_weather_allocation": rp_alloc,
        "fx_hedge_guidance": fx_accounting.CNY_HEDGE_GUIDANCE_MATRIX,
        "ashare_panoramic": panoramic,
        "global_all_assets": tracks if all_assets_res is not None else None,
        "dual_track_signals": dual_track_res,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--no-ashare-panoramic", action="store_true")
    parser.add_argument("--no-global-all-assets", action="store_true")
    parser.add_argument("--no-backtest", action="store_true")
    args = parser.parse_args(argv)
    report = run_evaluation(
        args.root,
        include_ashare_panoramic=not args.no_ashare_panoramic,
        include_global_all_assets=not args.no_global_all_assets,
        include_backtest=not args.no_backtest,
    )
    text = canonical_dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

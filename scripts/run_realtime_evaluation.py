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
from datetime import datetime
from hashlib import sha256
import math
import json
from pathlib import Path
import sys
from typing import Any

if __package__:
    from .gir_core import canonical_dumps, now_cst_iso, safe_float
    from .models_v2 import ashare_valuation, global_all_assets, macro_alloc_v2, method_cards, risk_cones
    from .gir_core.observations import prior_session_close
    from .providers import cboe
    from .state_transaction import state_read_lock
else:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gir_core import canonical_dumps, now_cst_iso, safe_float
    from models_v2 import ashare_valuation, global_all_assets, macro_alloc_v2, method_cards, risk_cones
    from gir_core.observations import prior_session_close
    from providers import cboe
    from state_transaction import state_read_lock

REPO_ROOT = Path(__file__).resolve().parent.parent

CONE_TARGETS: tuple[tuple[str, str], ...] = (
    ("a_share_shcomp", "idx_sh000001"),
    ("a_share_csi300", "idx_sh000300"),
    ("hk_hsi", "idx_hkHSI"),
    ("us_sp500", "idx_SPX"),
    ("us_ndx", "idx_NDX"),
    ("gold_xau", "cmd_XAU"),
)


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


def _equity_pair_window(series: dict[str, Any], other_id: str, *, yield_proxy: bool = False) -> dict[str, Any]:
    dates, returns = _aligned_log_returns(series, {"equity": "idx_SPX", "other": other_id}, max_days=20)
    count = max(0, len(dates) - 1)
    correlation = None
    if count == 20:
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


def _frozen_input_comparison(repo, edition, cutoff, observed_hashes):
    """Compare the actual shared inputs against the same cutoff's existing frozen contract."""
    if __package__:
        from .freeze_research_inputs import MODEL_FILES, replay_inputs
    else:
        from freeze_research_inputs import MODEL_FILES, replay_inputs

    source_keys = {key: str(path) for key, path in MODEL_FILES.items() if str(path) in observed_hashes}
    info = {"status": "unavailable", "shared_source_keys": list(source_keys)}
    try:
        if len(source_keys) != 3 or not cutoff or datetime.fromisoformat(cutoff).tzinfo is None:
            return info
        snapshot = replay_inputs(repo, cutoff)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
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
    lookups = (
        ("vix_stress", "vix", "指数点", ("gold_snapshot#vix_close",), vix_day, None),
        ("vol_term_stress", "vix_to_vix3m", "倍",
         ("gold_snapshot#vix_term_evidence.vix", "gold_snapshot#vix_term_evidence.vix3m"), vix_day, None),
        ("rate_vol_move", "move", "指数点", ("gold_snapshot#" + move_key,), None, None),
        ("credit_hy_oas", "hy_oas_pct", "百分点", ("gold_snapshot#hy_oas_bp",), None, None),
        ("funding_sofr_iorb", "sofr_iorb_bp", "基点", ("gold_snapshot#sofr_iorb_bp",), None, None),
        ("carry_usdjpy_3d", "usdjpy_3d_pct", "%", ("core_klines#fx_USDJPY",), jpy_days[1], jpy_days[0]),
        ("stock_bond_corr_breakdown", "eq_bond_corr_20d", "相关系数",
         tuple("core_klines#" + key for key in bond["series"]), bond["end_date"], bond["start_date"]),
    )
    return {
        factor: {
            "model_input": values[key], "unit": unit,
            "source_selectors": list(selectors), "observed_date": end if values[key] is not None else None,
            "reference_start_date": start if values[key] is not None else None,
            "component_score": fsci["components"].get(factor),
            **({"source_receipts": {symbol: term_evidence[symbol.lower()] for symbol in cboe.VOL_TERM_SYMBOLS}}
               if factor == "vol_term_stress" and term_evidence else {}),
            **({"aligned_returns": bond["samples"], "negative_yield_change_proxy": bond["negative_yield_change_proxy"]}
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
    core = load_shared("equity/state/klines/core.json")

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

    series = core.get("series") or {}
    vix_close = safe_float(gold.get("vix_close"))

    cones_5d: dict[str, Any] = {}
    cones_20d: dict[str, Any] = {}
    for label, kid in CONE_TARGETS:
        bars = (series.get(kid) or {}).get("bars") or []
        if len(bars) < 95:
            continue
        iv_hint = vix_close if label in ("us_sp500", "us_ndx") else None
        cones_5d[label] = risk_cones.walkforward_conformal_risk_cone(
            bars, horizon=5, implied_vol_ann_pct=iv_hint
        )
        if len(bars) >= 115:
            cones_20d[label] = risk_cones.walkforward_conformal_risk_cone(
                bars, horizon=20, implied_vol_ann_pct=iv_hint
            )

    gold_window = _equity_pair_window(series, "cmd_XAU")
    bond_window = _equity_pair_window(series, "rate_US10Y", yield_proxy=True)

    # USD/JPY 3-session cumulative move
    usdjpy_bars = (series.get("fx_USDJPY") or {}).get("bars") or []
    usdjpy_3d = None
    prior_usdjpy = None
    if usdjpy_bars:
        quote = usdjpy_bars[-1]
        prior_usdjpy = prior_session_close(usdjpy_bars, quote[0])
        close = safe_float(quote[4])
        if prior_usdjpy is not None and close is not None and close > 0:
            usdjpy_3d = round((close / prior_usdjpy[1] - 1.0) * 100.0, 2)

    # Extract full 7 live FSCI inputs from US/FI panoramic & SSOT snapshots
    # UX2 is a futures settlement, not the Cboe three-month constant-maturity index.
    vix_day = gold.get("vix_10d_window_end")
    term_evidence = cboe.snapshot_vol_term_evidence(
        gold, cutoff_cst=state.get("as_of_cst"), calendar_overrides=state.get("calendar_overrides"),
    )
    vix_to_vix3m = term_evidence["vix"]["close"] / term_evidence["vix3m"]["close"] if term_evidence else None
    move_key = "move_index_close"
    move_val = safe_float(gold.get(move_key))
    if move_val is None:
        move_key = "move_index"
        move_val = safe_float(gold.get(move_key))
    hy_oas_bp = safe_float(gold.get("hy_oas_bp"))
    hy_oas_pct = round(hy_oas_bp / 100.0, 3) if hy_oas_bp is not None else None
    sofr_iorb_bp = safe_float(gold.get("sofr_iorb_bp"))
    fsci_inputs = dict(
        vix=vix_close, vix_to_vix3m=vix_to_vix3m, move=move_val, hy_oas_pct=hy_oas_pct,
        sofr_iorb_bp=sofr_iorb_bp, usdjpy_3d_pct=usdjpy_3d,
        eq_bond_corr_20d=bond_window["correlation"], eq_gold_corr_20d=gold_window["correlation"],
    )
    fsci = macro_alloc_v2.compute_fsci_7factor(**fsci_inputs)
    fsci_evidence = _stress_factor_evidence(
        fsci_inputs, fsci, vix_day=vix_day, term_evidence=term_evidence, move_key=move_key,
        jpy_days=(prior_usdjpy[0] if prior_usdjpy else None, usdjpy_bars[-1][0] if usdjpy_bars else None),
        bond=bond_window,
    )

    sofr, effr = safe_float(gold.get("sofr_pct")), safe_float(gold.get("effr_pct"))
    fsci["usdjpy_3d_reference_date"] = prior_usdjpy[0] if prior_usdjpy else None
    fsci["sofr_minus_effr_bp_separate_reference"] = (
        round((sofr - effr) * 100.0, 2) if sofr is not None and effr is not None else None
    )
    # Risk-Parity baseline over core multi-asset sleeves respecting live Gold Tier-0 red-light mutex
    alloc_dates, alloc_rets = _aligned_log_returns(
        series,
        {
            "a_share": "idx_sh000300",
            "hk_stock": "idx_hkHSI",
            "us_stock": "idx_SPX",
            "gold": "cmd_XAU",
        },
        max_days=90,
    )
    gold_locked = (gold.get("new_buy_allowed") is False) or (str(gold.get("tier_code") or "").strip() == "Tier 0")
    rp_alloc = (
        macro_alloc_v2.risk_parity_allocate(
            alloc_rets,
            gold_locked=gold_locked,
            max_weights={"gold": 0.15},
        )
        if len(alloc_dates) >= 10
        else None
    )

    tracks = all_assets_res or {}
    edition, cutoff = state.get("edition_id"), state.get("as_of_cst")
    measured_methods = method_cards.build_method_cards(
        edition, panoramic=panoramic or tracks.get("ashare_panoramic") or {}, tracks=tracks,
        market_state=state, stress=fsci, allocation=rp_alloc,
    )
    return {
        "schema_version": 2,
        "generated_at_cst": now_cst_iso(),
        "snapshot_cutoff_cst": cutoff,
        "shared_input_sha256": fingerprints,
        "frozen_input_comparison": _frozen_input_comparison(repo, edition, cutoff, fingerprints),
        "edition_id": edition,
        "gold_locked": gold_locked,
        "fsci_7factor": fsci,
        "method_cards": measured_methods,
        "stress_factor_inputs": fsci_evidence,
        "allocation_input_window": {
            "start_date": alloc_dates[0] if alloc_dates else None,
            "end_date": alloc_dates[-1] if alloc_dates else None,
            "aligned_returns": max(0, len(alloc_dates) - 1),
            "source_selectors": ["core_klines#idx_sh000300", "core_klines#idx_hkHSI",
                                 "core_klines#idx_SPX", "core_klines#cmd_XAU", "gold_snapshot#new_buy_allowed",
                                 "gold_snapshot#tier_code"],
        },
        "pair_windows": {"stock_gold": gold_window, "stock_bond": bond_window},
        "risk_cones_5d": cones_5d,
        "risk_cones_20d": cones_20d,
        "risk_parity_equity_gold_sleeve": rp_alloc,
        "ashare_panoramic": panoramic,
        "global_all_assets": all_assets_res,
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

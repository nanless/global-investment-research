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
import math
from pathlib import Path
import sys
from typing import Any

if __package__:
    from .gir_core import canonical_dumps, now_cst_iso, read_json, safe_float
    from .models_v2 import ashare_valuation, global_all_assets, macro_alloc_v2, risk_cones
    from .state_transaction import state_read_lock
else:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gir_core import canonical_dumps, now_cst_iso, read_json, safe_float
    from models_v2 import ashare_valuation, global_all_assets, macro_alloc_v2, risk_cones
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
) -> dict[str, list[float]]:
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
    if len(common_dates) < 10:
        return {}
    out: dict[str, list[float]] = {label: [] for label in key_map}
    for i in range(1, len(common_dates)):
        d0, d1 = common_dates[i - 1], common_dates[i]
        for label in key_map:
            out[label].append(math.log(close_maps[label][d1] / close_maps[label][d0]))
    return out


def run_evaluation(
    root: Path = REPO_ROOT,
    *,
    include_ashare_panoramic: bool = True,
    include_global_all_assets: bool = True,
    include_backtest: bool = True,
) -> dict[str, Any]:
    repo = root.resolve()
    with state_read_lock(repo):
        gold = read_json(repo / "gold/data_snapshot.json")
        state = read_json(repo / "equity/state/market_state.json")
        core = read_json(repo / "equity/state/klines/core.json")

    # Run panoramic engines outside the state_read_lock and isolated in try/except so a missing
    # optional input never wipes out core FSCI / Risk Cones / Risk Parity (fixes R3 #7 & R-P5-6 M3!)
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

    # Real 20d cross-asset correlations (US equity vs US10Y yield-proxy & Gold; CN equity vs CN bond ETF)
    us_ret_map = _aligned_log_returns(
        series, {"sp500": "idx_SPX", "gold": "cmd_XAU", "us10y": "rate_US10Y"}, max_days=60
    )
    eq_gold_corr = (
        macro_alloc_v2.pearson_corr(us_ret_map["sp500"][-20:], us_ret_map["gold"][-20:])
        if us_ret_map
        else None
    )
    # Note: bond price return moves opposite to yield change, so invert US10Y log-change sign
    eq_bond_corr = (
        macro_alloc_v2.pearson_corr(
            us_ret_map["sp500"][-20:], [-x for x in us_ret_map["us10y"][-20:]]
        )
        if us_ret_map
        else None
    )

    # USD/JPY 3-session cumulative move
    usdjpy_bars = (series.get("fx_USDJPY") or {}).get("bars") or []
    usdjpy_3d = None
    if len(usdjpy_bars) >= 4 and usdjpy_bars[-4][4] > 0:
        usdjpy_3d = round((usdjpy_bars[-1][4] / usdjpy_bars[-4][4] - 1.0) * 100.0, 2)

    # Extract full 7 live FSCI inputs from US/FI panoramic & SSOT snapshots
    us_pan = (all_assets_res or {}).get("us_panoramic") or {}
    fi_pan = (all_assets_res or {}).get("fixed_income_panoramic") or {}
    fi_macro = ((fi_pan.get("factor_graph") or {}).get("macro_snapshot")) or {}
    vol_surf = us_pan.get("vol_surface_regime") or {}
    vix_to_vix3m = safe_float(vol_surf.get("vix_to_vix3m"))
    move_val = safe_float(fi_macro.get("move_index")) or safe_float(gold.get("move_index"))
    hy_oas_bp = safe_float(fi_macro.get("hy_oas_bp")) or safe_float(gold.get("hy_oas_bp"))
    hy_oas_pct = round(hy_oas_bp / 100.0, 3) if hy_oas_bp is not None else None
    sofr_iorb_bp = safe_float(gold.get("sofr_iorb_bp"))
    if sofr_iorb_bp is None:
        sofr_p = safe_float(fi_macro.get("sofr_pct"))
        effr_p = safe_float(fi_macro.get("effr_pct"))
        if sofr_p is not None and effr_p is not None:
            sofr_iorb_bp = round((sofr_p - effr_p) * 100.0, 1)

    fsci = macro_alloc_v2.compute_fsci_7factor(
        vix=vix_close,
        vix_to_vix3m=vix_to_vix3m,
        move=move_val,
        hy_oas_pct=hy_oas_pct,
        sofr_iorb_bp=sofr_iorb_bp,
        usdjpy_3d_pct=usdjpy_3d,
        eq_bond_corr_20d=eq_bond_corr,
        eq_gold_corr_20d=eq_gold_corr,
    )

    # Risk-Parity baseline over core multi-asset sleeves respecting live Gold Tier-0 red-light mutex
    alloc_rets = _aligned_log_returns(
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
        if alloc_rets
        else None
    )

    return {
        "schema_version": 2,
        "generated_at_cst": now_cst_iso(),
        "edition_id": state.get("edition_id"),
        "gold_locked": gold_locked,
        "fsci_7factor": fsci,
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

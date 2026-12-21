"""Unified Global All-Asset Causal Valuation & Prediction Orchestrator (Phase P5).

Runs ALL 6 bespoke global asset valuation, causal factor propagation, risk-cone,
and PIT backtest engines read-only over the monorepo SSOT (zero third-party runtime
dependencies) and synthesizes a unified cross-asset executive summary + global
compliance audit:

  1. A-Share Panoramic (`ashare_valuation`): 12 indices, 31 Shenwan L1 sectors, 116 onshore ETFs, 76 core stocks.
  2. US Equities & Cross-Border ETFs (`us_valuation`): 8 indices (incl. VIX vol surface), 11 GICS sectors, 61 ETFs, 80 core stocks.
  3. Hong Kong Equities & Cross-Border ETFs (`hk_valuation`): 5 indices (incl. HSAHP), 12 Hang Seng sectors, 35 ETFs, 75 core stocks.
  4. Non-US Global Satellites (`global_satellite_valuation`): 9+1 indices (JP/EU/KR/TW/IN/SA), 17 regional/global ETFs.
  5. Gold, Precious Metals & Global Commodities (`commodity_valuation`): 17 benchmarks (520d), 13 Gold ETFs + 4 Commodity ETFs, 20 stocks.
  6. Sovereign Bonds, Credit, Convertibles, REITs, Cash & 12 Channels (`fixed_income_valuation` + `channel_scorer_v2`):
     CN/US NSS curves, 248d Causal-OU credit, 30 FI/Cash/CB/REIT ETFs, C-REITs/XLRE/CB, and all 12 personal channels.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import (
    ashare_valuation,
    channel_scorer_v2,
    commodity_valuation,
    fixed_income_valuation,
    global_satellite_valuation,
    hk_valuation,
    regime_axes,
    promotion_gate,
    us_valuation,
)


def _safe_run(fn: Any, *args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, str | None]:
    try:
        res = fn(*args, **kwargs)
        if not isinstance(res, dict) or not res:
            return None, "empty_result"
        return res, None
    except Exception as exc:  # pragma: no cover - defensive isolation
        return None, type(exc).__name__


def _avg_nums(vals: list[Any], digits: int = 1) -> float | None:
    nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(nums) / len(nums), digits) if nums else None


def _extract_backtest_headline(track: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"status": "unavailable"}
    if track in ("ashare", "us"):
        bt = payload.get("causal_backtest") or {}
        t5 = (bt.get("horizon_5d") or {}).get("targets") or []
        t20 = (bt.get("horizon_20d") or {}).get("targets") or []
        return {
            "cov80_5d_pct": _avg_nums([r.get("cov80_factor_adjusted_pct") for r in t5 if isinstance(r, dict)], 1),
            "cov80_20d_pct": _avg_nums([r.get("cov80_factor_adjusted_pct") for r in t20 if isinstance(r, dict)], 1),
            "crps_skill_20d_pct": _avg_nums([r.get("crps_skill_vs_price_pct") for r in t20 if isinstance(r, dict)], 2),
        }
    if track == "hk":
        bt = payload.get("backtest") or {}
        t20 = (bt.get("horizon_20d") or {}).get("targets") or []
        return {
            "cov80_5d_pct": bt.get("5d_cov80"),
            "cov80_20d_pct": bt.get("20d_cov80"),
            "crps_skill_20d_pct": _avg_nums([r.get("crps_skill_vs_price_pct") for r in t20 if isinstance(r, dict)], 2),
        }
    if track == "global_satellites":
        bt = payload.get("causal_backtest") or {}
        sm = bt.get("summary") or {}
        return {
            "cov80_5d_pct": sm.get("mean_5d_cov80_pct"),
            "cov80_20d_pct": sm.get("mean_20d_cov80_pct"),
            "crps_skill_20d_pct": sm.get("mean_20d_crps_skill_pct"),
        }
    if track == "commodities":
        bt = payload.get("causal_backtest") or {}
        h5 = (bt.get("horizon_5d") or {}).get("summary") or {}
        h20 = (bt.get("horizon_20d") or {}).get("summary") or {}
        return {
            "cov80_5d_pct": h5.get("avg_coverage_80_pct"),
            "cov80_20d_pct": h20.get("avg_coverage_80_pct"),
            "crps_skill_20d_pct": h20.get("avg_crps_skill_vs_rw_pct"),
        }
    if track == "fixed_income":
        bt = payload.get("layer5_pit_backtest") or {}
        rates = bt.get("rates_pit_backtest") or {}
        c5_vals: list[float] = []
        c20_vals: list[float] = []
        sk_vals: list[float] = []
        for item in rates.values():
            if not isinstance(item, dict):
                continue
            r5 = item.get("5d") or {}
            r20 = item.get("20d") or {}
            if isinstance(r5.get("coverage_80_pct"), (int, float)):
                c5_vals.append(float(r5["coverage_80_pct"]))
            if isinstance(r20.get("coverage_80_pct"), (int, float)):
                c20_vals.append(float(r20["coverage_80_pct"]))
            dm_crps = r20.get("dm_vs_rw_crps") or {}
            if isinstance(dm_crps.get("skill_pct"), (int, float)):
                sk_vals.append(float(dm_crps["skill_pct"]))
        return {
            "cov80_5d_pct": _avg_nums(c5_vals, 1),
            "cov80_20d_pct": _avg_nums(c20_vals, 1),
            "crps_skill_20d_pct": _avg_nums(sk_vals, 2),
        }
    return {}


def _build_global_compliance_audit(
    ashare: dict[str, Any] | None,
    us: dict[str, Any] | None,
    hk: dict[str, Any] | None,
    gs: dict[str, Any] | None,
    comm: dict[str, Any] | None,
    fi: dict[str, Any] | None,
    ch12: dict[str, Any] | None,
) -> dict[str, Any]:
    gold_locks: dict[str, bool | None] = {
        "ashare": (ashare.get("quant_metrics") or {}).get("gold_locked") if isinstance(ashare, dict) else None,
        "us": us.get("gold_locked") if isinstance(us, dict) else None,
        "hk": hk.get("gold_locked") if isinstance(hk, dict) else None,
        "global_satellites": gs.get("gold_locked") if isinstance(gs, dict) else None,
        "commodities": comm.get("gold_locked") if isinstance(comm, dict) else None,
        "fixed_income": fi.get("gold_locked") if isinstance(fi, dict) else None,
        "channels_12": ch12.get("gold_locked") if isinstance(ch12, dict) else None,
    }
    present_locks = [v for v in gold_locks.values() if isinstance(v, bool)]
    gold_locked_global = any(present_locks) if present_locks else True
    all_aligned = len(present_locks) == len(gold_locks) and len(set(present_locks)) == 1

    # Audit ALL Gold ETFs & gold-locked stocks across commodities, US, HK, and A-share tracks
    gold_etf_locked_ok = True
    gold_etf_count = 0
    if isinstance(comm, dict):
        for etf in comm.get("etfs") or []:
            if etf.get("asset_class") == "gold":
                gold_etf_count += 1
                if gold_locked_global and (not etf.get("gold_locked") or etf.get("new_buy_allowed") is not False):
                    gold_etf_locked_ok = False
        for stk in comm.get("commodity_stocks") or []:
            if stk.get("gold_exposed") and gold_locked_global:
                if not stk.get("gold_locked") or stk.get("new_buy_allowed") is not False:
                    gold_etf_locked_ok = False
    else:
        gold_etf_locked_ok = False

    if isinstance(us, dict):
        for etf in us.get("etfs") or []:
            if etf.get("asset_class") == "gold" and gold_locked_global:
                if not etf.get("gold_locked") or etf.get("new_buy_allowed") is not False:
                    gold_etf_locked_ok = False
        for stk in us.get("stocks") or []:
            if stk.get("ticker") in ("NEM", "FCX") and gold_locked_global:
                if not stk.get("gold_locked") or stk.get("new_buy_allowed") is not False:
                    gold_etf_locked_ok = False

    if isinstance(hk, dict):
        for etf in hk.get("etfs") or []:
            if etf.get("asset_class") == "gold" and gold_locked_global:
                if not etf.get("gold_locked") or etf.get("new_buy_allowed") is not False:
                    gold_etf_locked_ok = False
        for stk in hk.get("stocks") or []:
            if stk.get("ticker") in ("02899.HK", "06181.HK", "01929.HK") and gold_locked_global:
                if not stk.get("gold_locked") or stk.get("new_buy_allowed") is not False:
                    gold_etf_locked_ok = False

    if isinstance(ashare, dict):
        for etf in ashare.get("onshore_etfs_116") or []:
            if etf.get("asset_class") == "gold" and gold_locked_global:
                if not etf.get("gold_locked"):
                    gold_etf_locked_ok = False

    audited_crypto: set[str] = set()
    crypto_0pct_ok = isinstance(us, dict)
    if isinstance(us, dict):
        for stk in us.get("stocks") or []:
            tk = str(stk.get("ticker") or "")
            if tk in ("MSTR", "COIN"):
                audited_crypto.add(tk)
                if stk.get("new_buy_allowed") is not False:
                    crypto_0pct_ok = False
    crypto_0pct_ok = crypto_0pct_ok and ({"MSTR", "COIN"} <= audited_crypto)

    hk_delisted_ok = (
        bool(((hk.get("delisted_guard") or {}).get("active_pool_clean", False)))
        if isinstance(hk, dict)
        else False
    )
    ch_audit = (ch12 or {}).get("compliance_audit") or {}

    return {
        "gold_locked_global": gold_locked_global,
        "per_track_gold_locked": gold_locks,
        "all_tracks_gold_lock_aligned": all_aligned,
        "gold_etfs_audited": gold_etf_count,
        "all_13_gold_etfs_locked_ok": gold_etf_locked_ok and gold_etf_count == 13,
        "crypto_pboc_42_readonly_ok": crypto_0pct_ok,
        "hk_00011_delisted_blocked_ok": hk_delisted_ok,
        "channels_12_zero_gold_leak_ok": bool(ch_audit.get("zero_gold_leak_ok")),
        "channels_12_high_prem_blocked_ok": bool(
            ch_audit.get("high_premium_161226_blocked_ok") and ch_audit.get("high_premium_qdii_blocked_ok")
        ),
    }


def _extract_track_governance(
    payload: dict[str, Any] | None,
    fallback_axes: dict[str, Any],
    *,
    market_type: str,
    track_id: str,
    edition_id: str,
) -> dict[str, Any]:
    """Read per-track `promotion_gate_status` & `regime_axes_summary`, binding only genuinely missing metadata."""
    if isinstance(payload, dict):
        pgs = payload.get("promotion_gate_status")
        ras = payload.get("regime_axes_summary")
        if isinstance(pgs, dict) and isinstance(ras, dict):
            cand = pgs.get("candidate_report")
            if isinstance(cand, dict):
                raw_tid = cand.get("track_id")
                raw_eid = cand.get("edition_id")
                raw_target = cand.get("target_id")
                missing_track = not (isinstance(raw_tid, str) and raw_tid.strip())
                missing_edition = bool(edition_id) and not (isinstance(raw_eid, str) and raw_eid.strip())
                missing_target = not (isinstance(raw_target, str) and raw_target.strip())
                inferred_target = cand.get("code") or cand.get("id")
                # Only re-evaluate to bind genuinely missing/unbound metadata; keep explicit non-empty
                # mismatched track_id/edition_id untouched so audit_track_reports fails closed cleanly.
                if missing_track or missing_edition or (missing_target and inferred_target):
                    bound_cand = dict(cand)
                    if missing_track:
                        bound_cand["track_id"] = track_id
                    if missing_edition:
                        bound_cand["edition_id"] = edition_id
                    if missing_target and inferred_target:
                        bound_cand["target_id"] = inferred_target
                    pgs = promotion_gate.evaluate_promotion_gate(bound_cand)
            return {
                "promotion_gate_status": pgs,
                "regime_axes_summary": ras,
            }
    return regime_axes.build_track_governance_block(
        None,
        fallback_axes,
        market_type=market_type,
        track_id=track_id,
        edition_id=edition_id,
    )


def evaluate_global_all_assets(
    repo_root: Path,
    *,
    ashare_panoramic: dict[str, Any] | None = None,
    include_backtest: bool = True,
    include_live_fetch: bool = False,
    parallel: bool = True,
) -> dict[str, Any]:
    """Run all 6 bespoke global asset causal valuation & prediction engines read-only."""
    errors: dict[str, str] = {}

    def _run_fi_and_ch12() -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, str]]:
        fi_res, err = _safe_run(
            fixed_income_valuation.evaluate_fixed_income_panoramic,
            repo_root,
            include_backtest=include_backtest,
            include_live_fetch=include_live_fetch,
        )
        if err:
            return None, None, {"fixed_income": err, "channels_12": "fixed_income_unavailable"}
        ch_res, ch_err = _safe_run(channel_scorer_v2.evaluate_all_12_channels, repo_root, fi_result=fi_res)
        return fi_res, ch_res, {"channels_12": ch_err} if ch_err else {}

    if parallel:
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_a = (
                None
                if ashare_panoramic is not None
                else pool.submit(
                    _safe_run,
                    ashare_valuation.evaluate_ashare_panoramic,
                    repo_root,
                    include_backtest=include_backtest,
                )
            )
            f_us = pool.submit(
                _safe_run,
                us_valuation.evaluate_us_panoramic,
                repo_root,
                include_backtest=include_backtest,
                include_live_fetch=include_live_fetch,
            )
            f_hk = pool.submit(
                _safe_run,
                hk_valuation.evaluate_hk_panoramic,
                repo_root,
                include_backtest=include_backtest,
                include_live_fetch=include_live_fetch,
            )
            f_gs = pool.submit(
                _safe_run,
                global_satellite_valuation.evaluate_global_satellites_panoramic,
                repo_root,
                include_backtest=include_backtest,
                include_live_fetch=include_live_fetch,
            )
            f_cm = pool.submit(
                _safe_run,
                commodity_valuation.evaluate_commodities_panoramic,
                repo_root,
                include_backtest=include_backtest,
                include_live_fetch=include_live_fetch,
            )
            f_fi = pool.submit(_run_fi_and_ch12)

            if f_a is not None:
                ashare_res, err = f_a.result()
                if err:
                    errors["ashare"] = err
            else:
                ashare_res = ashare_panoramic
            us_res, err = f_us.result()
            if err:
                errors["us"] = err
            hk_res, err = f_hk.result()
            if err:
                errors["hk"] = err
            gs_res, err = f_gs.result()
            if err:
                errors["global_satellites"] = err
            cm_res, err = f_cm.result()
            if err:
                errors["commodities"] = err
            fi_res, ch_res, fi_errors = f_fi.result()
            errors.update(fi_errors)
    else:
        ashare_res = ashare_panoramic
        if ashare_res is None:
            ashare_res, err = _safe_run(
                ashare_valuation.evaluate_ashare_panoramic, repo_root, include_backtest=include_backtest
            )
            if err:
                errors["ashare"] = err
        us_res, err = _safe_run(
            us_valuation.evaluate_us_panoramic,
            repo_root,
            include_backtest=include_backtest,
            include_live_fetch=include_live_fetch,
        )
        if err:
            errors["us"] = err
        hk_res, err = _safe_run(
            hk_valuation.evaluate_hk_panoramic,
            repo_root,
            include_backtest=include_backtest,
            include_live_fetch=include_live_fetch,
        )
        if err:
            errors["hk"] = err
        gs_res, err = _safe_run(
            global_satellite_valuation.evaluate_global_satellites_panoramic,
            repo_root,
            include_backtest=include_backtest,
            include_live_fetch=include_live_fetch,
        )
        if err:
            errors["global_satellites"] = err
        cm_res, err = _safe_run(
            commodity_valuation.evaluate_commodities_panoramic,
            repo_root,
            include_backtest=include_backtest,
            include_live_fetch=include_live_fetch,
        )
        if err:
            errors["commodities"] = err
        fi_res, ch_res, fi_errors = _run_fi_and_ch12()
        errors.update(fi_errors)

    # Deduplicated unique ETF code count across all 6 tracks (reconciling to full 181-ETF universe)
    unique_etfs: set[str] = set()
    for grp in (
        (ashare_res or {}).get("onshore_etfs_116") or [],
        (us_res or {}).get("etfs") or [],
        (hk_res or {}).get("etfs") or [],
        (gs_res or {}).get("etfs") or [],
        (cm_res or {}).get("etfs") or [],
    ):
        for row in grp:
            if isinstance(row, dict) and row.get("code"):
                unique_etfs.add(str(row["code"]))
    for code in ((fi_res or {}).get("layer3_etf_universe") or {}).get("etfs") or {}:
        unique_etfs.add(str(code))

    # Deduplicated unique stocks across A/HK/US (231 total)
    n_a_stk = len((ashare_res or {}).get("a_share_stocks_76") or [])
    n_hk_stk = len((hk_res or {}).get("stocks") or [])
    n_us_stk = len((us_res or {}).get("stocks") or [])

    edition_id = (
        (us_res or {}).get("edition_id")
        or (hk_res or {}).get("edition_id")
        or (cm_res or {}).get("edition_id")
        or (ashare_res or {}).get("edition_id")
        or ""
    )
    as_of_date = (
        (us_res or {}).get("as_of_date")
        or (hk_res or {}).get("as_of_date")
        or (cm_res or {}).get("as_of_date")
        or (ashare_res or {}).get("as_of_date")
        or ""
    )

    compliance_audit = _build_global_compliance_audit(
        ashare_res, us_res, hk_res, gs_res, cm_res, fi_res, ch_res
    )

    repo_axes_full = regime_axes.build_regime_axes_from_repo(repo_root)
    track_gov: dict[str, dict[str, Any]] = {
        "a_share": _extract_track_governance(ashare_res, repo_axes_full, market_type="a_etf", track_id="a_share", edition_id=edition_id),
        "us_stock": _extract_track_governance(us_res, repo_axes_full, market_type="us_offshore", track_id="us_stock", edition_id=edition_id),
        "hk_stock": _extract_track_governance(hk_res, repo_axes_full, market_type="hk_southbound", track_id="hk_stock", edition_id=edition_id),
        "non_us_satellites": _extract_track_governance(gs_res, repo_axes_full, market_type="qdii", track_id="non_us_satellites", edition_id=edition_id),
        "commodities": _extract_track_governance(cm_res, repo_axes_full, market_type="a_etf", track_id="commodities", edition_id=edition_id),
        "fixed_income": _extract_track_governance(fi_res, repo_axes_full, market_type="a_etf", track_id="fixed_income", edition_id=edition_id),
    }
    per_track_promotion_gate = {k: v["promotion_gate_status"] for k, v in track_gov.items()}
    if edition_id:
        promotion_gate.audit_track_reports(per_track_promotion_gate, edition_id)
    per_track_regime_axes = {k: v["regime_axes_summary"] for k, v in track_gov.items()}
    any_promoted = any(bool(g.get("promoted")) for g in per_track_promotion_gate.values())
    unified_regime_axes_summary: dict[str, Any] = {
        **regime_axes.summarize_regime_axes(repo_axes_full),
        "direction_mode": "promoted_directional" if any_promoted else "vol_only",
        "by_track": per_track_regime_axes,
    }
    gold_dual_track: dict[str, Any] | None = (
        ((cm_res or {}).get("layer1_gold_valuation_and_policy") or {}).get("gold_dual_track")
        if isinstance(cm_res, dict)
        else None
    )

    universe_counts = {
        "equity_and_global_indices": (
            len((ashare_res or {}).get("indices_12") or [])
            + len((us_res or {}).get("indices") or [])
            + len((hk_res or {}).get("indices") or [])
            + len((gs_res or {}).get("indices") or [])
            + (1 if isinstance((gs_res or {}).get("saudi_benchmark"), dict) else 0)
        ),
        "commodity_benchmarks": len((cm_res or {}).get("benchmarks") or []),
        "sovereign_and_real_curve_nodes": len(((fi_res or {}).get("layer1_sovereign_curves") or {}).get("nodes") or {}),
        "industry_sectors_total": (
            len((ashare_res or {}).get("sectors_31") or [])
            + len((us_res or {}).get("sectors") or [])
            + len((hk_res or {}).get("sectors") or [])
        ),
        "unique_etfs_evaluated": len(unique_etfs),
        "core_stocks_total": n_a_stk + n_hk_stk + n_us_stk,
        "core_stocks_by_market": {"a_share": n_a_stk, "hk_stock": n_hk_stk, "us_stock": n_us_stk},
        "personal_channels_12": int((ch_res or {}).get("channel_count") or 0),
        "bespoke_causal_nodes_by_track": {
            "ashare_global_6ring": int(((ashare_res or {}).get("coverage") or {}).get("factor_graph_nodes") or 0),
            "us_5ring": int(((us_res or {}).get("coverage") or {}).get("factor_graph_nodes") or 0),
            "hk_bespoke": int(((hk_res or {}).get("coverage") or {}).get("hk_bespoke_factor_nodes") or 0),
            "non_us_satellites_6reg": int(((gs_res or {}).get("coverage") or {}).get("regional_causal_nodes_defined") or 0),
            "commodities_6ring": int(((cm_res or {}).get("coverage") or {}).get("factor_graph_nodes") or 0),
            "fixed_income_channels": int(((fi_res or {}).get("factor_graph") or {}).get("node_count") or 0),
        },
    }

    # Build 6-track executive scoreboard cards
    def _first_idx(items: list[dict[str, Any]], code: str) -> dict[str, Any]:
        for x in items:
            if str(x.get("code") or "") == code:
                return x
        return items[0] if items else {}

    a_sse = _first_idx((ashare_res or {}).get("indices_12") or [], "000001")
    us_spx = _first_idx((us_res or {}).get("indices") or [], "SPX")
    hk_hsi = _first_idx((hk_res or {}).get("indices") or [], "HSI")
    gs_topix = _first_idx((gs_res or {}).get("indices") or [], "TOPIX")
    cm_xau = next(
        (b for b in ((cm_res or {}).get("benchmarks") or []) if b.get("symbol") == "XAU"),
        {},
    )
    fi_cn10 = (((fi_res or {}).get("layer1_sovereign_curves") or {}).get("nodes") or {}).get("CN10Y") or {}
    fi_us10 = (((fi_res or {}).get("layer1_sovereign_curves") or {}).get("nodes") or {}).get("US10Y") or {}
    ch_map = (ch_res or {}).get("channels") or {}
    ch_green = sum(1 for v in ch_map.values() if isinstance(v, dict) and v.get("lamp") == "green")
    ch_amber_red = sum(1 for v in ch_map.values() if isinstance(v, dict) and v.get("lamp") in ("amber", "red"))

    n_a_idx = len((ashare_res or {}).get("indices_12") or [])
    n_a_sec = len((ashare_res or {}).get("sectors_31") or [])
    n_a_etf = len((ashare_res or {}).get("onshore_etfs_116") or [])
    n_us_idx = len((us_res or {}).get("indices") or [])
    n_us_sec = len((us_res or {}).get("sectors") or [])
    n_us_etf = len((us_res or {}).get("etfs") or [])
    n_hk_idx = len((hk_res or {}).get("indices") or [])
    n_hk_sec = len((hk_res or {}).get("sectors") or [])
    n_hk_etf = len((hk_res or {}).get("etfs") or [])
    n_gs_idx = len((gs_res or {}).get("indices") or []) + (1 if isinstance((gs_res or {}).get("saudi_benchmark"), dict) else 0)
    n_gs_etf = len((gs_res or {}).get("etfs") or [])
    n_cm_bm = len((cm_res or {}).get("benchmarks") or [])
    n_cm_gold = sum(1 for e in ((cm_res or {}).get("etfs") or []) if e.get("asset_class") == "gold")
    n_cm_cmd = sum(1 for e in ((cm_res or {}).get("etfs") or []) if e.get("asset_class") != "gold")
    n_fi_etf = len(((fi_res or {}).get("layer3_etf_universe") or {}).get("etfs") or {})
    n_ch = len(ch_map)

    cn10_live = fi_cn10.get("live_yield_pct")
    us10_live = fi_us10.get("live_yield_pct")
    rates_anchor = (
        f"中10Y {cn10_live}% / 美10Y {us10_live}%"
        if isinstance(cn10_live, (int, float)) and isinstance(us10_live, (int, float))
        else "主权利率曲线待复核"
    )
    xau_close = cm_xau.get("last_close")
    xau_anchor = f"伦敦金 ${xau_close}" if isinstance(xau_close, (int, float)) else "黄金与大宗待复核"

    scoreboard = [
        {
            "track_id": "a_share",
            "title_zh": "中国 A 股",
            "scope_zh": (
                f"{n_a_idx} 指数 · {n_a_sec} 申万行业 · {n_a_etf} 境内 ETF · {n_a_stk} 核心股"
                if ashare_res is not None
                else "A 股全景模块暂缺（待复核）"
            ),
            "anchor_label_zh": f"上证指数 {a_sse['close']}" if a_sse.get("close") is not None else "上证指数待复核",
            "adjusted_mispricing_pct": a_sse.get("adjusted_mispricing_pct"),
            "status_zh": (a_sse.get("adjusted_status_zh") or "中性观测") if ashare_res is not None else "数据暂缺（待复核）",
            "backtest": _extract_backtest_headline("ashare", ashare_res),
            "promotion_gate_status": per_track_promotion_gate["a_share"],
            "regime_axes_summary": per_track_regime_axes["a_share"],
            "tab_target": "ashare",
        },
        {
            "track_id": "us_stock",
            "title_zh": "美国股市与跨境 ETF",
            "scope_zh": (
                f"{n_us_idx} 指数(含 VIX) · {n_us_sec} GICS 板块 · {n_us_etf} ETF · {n_us_stk} 核心股"
                if us_res is not None
                else "美股全景模块暂缺（待复核）"
            ),
            "anchor_label_zh": f"标普500 {us_spx['close']}" if us_spx.get("close") is not None else "标普500待复核",
            "adjusted_mispricing_pct": us_spx.get("adjusted_mispricing_pct"),
            "status_zh": (us_spx.get("adjusted_status_zh") or "中性观测") if us_res is not None else "数据暂缺（待复核）",
            "backtest": _extract_backtest_headline("us", us_res),
            "promotion_gate_status": per_track_promotion_gate["us_stock"],
            "regime_axes_summary": per_track_regime_axes["us_stock"],
            "tab_target": "us",
        },
        {
            "track_id": "hk_stock",
            "title_zh": "香港股市与港股通",
            "scope_zh": (
                f"{n_hk_idx} 指数(含 AH) · {n_hk_sec} 恒生行业 · {n_hk_etf} ETF · {n_hk_stk} 核心股"
                if hk_res is not None
                else "港股全景模块暂缺（待复核）"
            ),
            "anchor_label_zh": f"恒生指数 {hk_hsi['close']}" if hk_hsi.get("close") is not None else "恒生指数待复核",
            "adjusted_mispricing_pct": hk_hsi.get("adjusted_mispricing_pct"),
            "status_zh": (hk_hsi.get("adjusted_status_zh") or "中性观测") if hk_res is not None else "数据暂缺（待复核）",
            "backtest": _extract_backtest_headline("hk", hk_res),
            "promotion_gate_status": per_track_promotion_gate["hk_stock"],
            "regime_axes_summary": per_track_regime_axes["hk_stock"],
            "tab_target": "hk",
        },
        {
            "track_id": "non_us_satellites",
            "title_zh": "非美全球卫星",
            "scope_zh": (
                f"日/欧/韩/台/印/沙特 {n_gs_idx} 指数 · {n_gs_etf} 跨境/UCITS ETF"
                if gs_res is not None
                else "非美卫星模块暂缺（待复核）"
            ),
            "anchor_label_zh": f"东证TOPIX {gs_topix['close']}" if gs_topix.get("close") is not None else "东证TOPIX待复核",
            "adjusted_mispricing_pct": gs_topix.get("adjusted_mispricing_pct"),
            "status_zh": (gs_topix.get("adjusted_status_zh") or "分化观测") if gs_res is not None else "数据暂缺（待复核）",
            "backtest": _extract_backtest_headline("global_satellites", gs_res),
            "promotion_gate_status": per_track_promotion_gate["non_us_satellites"],
            "regime_axes_summary": per_track_regime_axes["non_us_satellites"],
            "tab_target": "satellites",
        },
        {
            "track_id": "commodities",
            "title_zh": "黄金与全球大宗商品",
            "scope_zh": (
                f"{n_cm_bm} 大宗基准(520日) · {n_cm_gold} 黄金 ETF(红灯锁) · {n_cm_cmd} 商品 ETF"
                if cm_res is not None
                else "黄金大宗模块暂缺（待复核）"
            ),
            "anchor_label_zh": xau_anchor,
            "adjusted_mispricing_pct": (cm_xau.get("valuation") or {}).get("adjusted_mispricing_pct"),
            "status_zh": (
                "红灯禁开新仓（黄金互斥锁）"
                if compliance_audit["gold_locked_global"]
                else ("四关齐备放行" if cm_res is not None else "数据暂缺（待复核）")
            ),
            "backtest": _extract_backtest_headline("commodities", cm_res),
            "promotion_gate_status": per_track_promotion_gate["commodities"],
            "regime_axes_summary": per_track_regime_axes["commodities"],
            "gold_dual_track": gold_dual_track,
            "tab_target": "commodities",
        },
        {
            "track_id": "rates_channels",
            "title_zh": "全球国债与 12 大渠道",
            "scope_zh": (
                f"中美国债 NSS 曲线 · {n_fi_etf} 固收/现金/转债/REITs ETF · {n_ch} 渠道({ch_green}绿/{ch_amber_red}警戒)"
                if (fi_res is not None and ch_res is not None)
                else "主权债与渠道模块暂缺（待复核）"
            ),
            "anchor_label_zh": rates_anchor,
            "adjusted_mispricing_pct": None,
            "status_zh": (
                f"{n_ch} 渠道动态评分（{ch_green} 绿灯首选）"
                if ch_res is not None and ch_green > 0
                else (f"{n_ch} 渠道动态评分（偏防御观察）" if ch_res is not None else "数据暂缺（待复核）")
            ),
            "backtest": _extract_backtest_headline("fixed_income", fi_res),
            "promotion_gate_status": per_track_promotion_gate["fixed_income"],
            "regime_axes_summary": per_track_regime_axes["fixed_income"],
            "tab_target": "rates",
        },
    ]

    return {
        "schema_version": 1,
        "edition_id": edition_id,
        "as_of_date": as_of_date,
        "errors": errors,
        "universe_counts": universe_counts,
        "global_compliance_audit": compliance_audit,
        "promotion_gate_status": per_track_promotion_gate,
        "regime_axes_summary": unified_regime_axes_summary,
        "gold_dual_track": gold_dual_track,
        "cross_asset_scoreboard": scoreboard,
        "ashare_panoramic": ashare_res,
        "us_panoramic": us_res,
        "hk_panoramic": hk_res,
        "global_satellites_panoramic": gs_res,
        "commodities_panoramic": cm_res,
        "fixed_income_panoramic": fi_res,
        "channel_scores_12": ch_res,
    }

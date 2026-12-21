"""5-Layer Panoramic Hong Kong Equities & Cross-Border HK ETFs Valuation & Prediction Engine.

Quantitatively connects the 20 bespoke HK causal factor nodes + 22 shared global/US/CN nodes
(zero double-counting) to:
  - Layer A: All 5 HK Benchmark Indices (`HSI`, `HSTECH`, `HSCEI`, `HSCI`, `HSAHP`)
    with Dual-Denominator ERP (`USD offshore + LERS surcharge` vs `CNY Southbound after-tax`),
    stitched multi-year GJR-HAR+ACI 5d/20d conformal cones, and strict 503d parity z-score
    valuation for `HSAHP` (NEVER equity PE!).
  - Layer B: All 12 Hang Seng Composite Industries (`00011.01`..`00011.14`, including `00011.11`
    综合企业 with 0 pool stocks via 406d history + SOTP spec) with bottom-up PE/PB/DY and 5d/20d cones.
  - Layer C: All 35 HK ETFs (16 offshore HKEX + 10 onshore non-QDII HK-Connect + 9 onshore HK QDII)
    with channel FX/WHT/discount-mean-reversion/TER rules, `513130` 1.29% dual-layer look-through TER,
    `03416` short-gamma covered-call non-linear overlay, `513970` consumer-not-dividend guard,
    `03053`/`03152`/`03096` HIBOR/SOFR carry, and `02840`/`03081` Gold Tier-0 red-light hard mutex.
  - Layer D: All 75 HK Core Stocks with Dual-Denominator `w_sb` blending, exact 28%/20%/0% dividend
    tax (`00836`/`00883`/`00941`/`01378` tau_sb=0.72), 30 A/H pairs (with inverted-pair drag on
    `03750`/`02359`/`03968`), REIT/SS DPU-vs-HIBOR (`00823`/`06823`), loss-making/IPO/distorted-PE
    guards, Gold Red-Light Lock compliance (`02899`/`06181`/`03993`/`01929`), `00011.HK` delisted
    hard-block guard, and all 16 live HKEX disclosures.
  - Layer E: Strictly causal walk-forward conformal backtest over stitched multi-year HK histories
    (`market_challenger_inputs/` + `core.json` + 600d 1M HIBOR + 1,000d HKMA Agg Balance + 503d HSAHP),
    scored by sorted-quantile CRPS, 80%/90% empirical coverage, and HLN-adjusted Diebold-Mariano test.

Zero third-party runtime dependencies; strictly read-only on `gold/*` and `equity/state/*`.
"""

from __future__ import annotations

import bisect
import json
import math
from pathlib import Path
from typing import Any

from . import regime_axes, risk_cones, scoring
from .equity_financial_evidence import add_equity_assessments, add_equity_price_freshness, add_price_windows, read_releases
from .hk_factor_graph import (
    GOLD_HARD_LOCK_ETFS,
    GOLD_HARD_LOCK_STOCKS,
    GOLD_SENSITIVE_STOCKS,
    HANG_SENG_L1,
    HK_ALL_NODES,
    HK_ETF_PROFILES,
    HK_FACTOR_NODES,
    HK_INDICES,
    HK_SECTOR_VALUATION_SPEC,
    HK_STOCK_OVERRIDES,
    get_hk_etf_betas,
    get_hk_index_betas,
    get_hk_sector_betas,
    get_hk_stock_betas,
    is_delisted_blocked,
    propagate_hk_impulses,
    resolve_hk_dividend_tax,
)
from .hk_state_engine import _build_hk_causal_state
from .news_liquidity_engine import equity_driver_history, load_equity_model_shard
if __package__ and "." in __package__:
    from ..gir_core.events import cutoff_time
    from ..providers.non_us_fundamentals import load_challenger_history_cache
    from ..providers.hk_fundamentals import (
        fetch_hk_live_bundle,
        load_hk_fundamentals_offline,
    )
    from ..valuation import engine as val_engine
else:  # pragma: no cover - script-dir top-level import
    from gir_core.events import cutoff_time
    from providers.non_us_fundamentals import load_challenger_history_cache
    from providers.hk_fundamentals import (
        fetch_hk_live_bundle,
        load_hk_fundamentals_offline,
    )
    from valuation import engine as val_engine

# Unified calibrated shrinkage shared identically between LIVE cones and CAUSAL backtest.
# Zero-5d-Fake-Alpha invariant: 5-day cones strictly clamp directional factor drift to 0.0.
LIVE_DRIFT_SHRINK_5D: float = 0.0
LIVE_DRIFT_SHRINK_20D: float = 0.35
LIVE_DRIFT_SHRINK: float = LIVE_DRIFT_SHRINK_20D
LIVE_VOL_SHRINK: float = 0.60
MAX_CONE_BARS: int = 260

# Hang Seng sector weights for the 4 HK equity indices (used for bottom-up constituent valuation)
HK_INDEX_SECTOR_WEIGHTS: dict[str, dict[str, float]] = {
    "HSI": {"金融业": 0.34, "资讯科技业": 0.22, "非必需性消费": 0.21, "能源业": 0.05, "电讯业": 0.05, "地产建筑业": 0.04, "公用事业": 0.03, "医疗保健业": 0.03, "工业": 0.02, "必需性消费": 0.01},
    "HSTECH": {"非必需性消费": 0.44, "资讯科技业": 0.42, "工业": 0.08, "医疗保健业": 0.06},
    "HSCEI": {"金融业": 0.30, "非必需性消费": 0.27, "资讯科技业": 0.21, "能源业": 0.08, "电讯业": 0.06, "医疗保健业": 0.03, "工业": 0.03, "原材料业": 0.02},
    "HSCI": {"金融业": 0.27, "非必需性消费": 0.23, "资讯科技业": 0.19, "能源业": 0.06, "医疗保健业": 0.06, "工业": 0.05, "电讯业": 0.04, "公用事业": 0.03, "原材料业": 0.03, "地产建筑业": 0.02, "必需性消费": 0.01, "综合企业": 0.01},
}

# Exhibit 4 gives exact pre-review values for two sectors only. Published
# post-review figures in that exhibit were a simulation, not executed weights.
HSTECH_REVIEW_SOURCE = "https://www.hsi.com.hk/content/dam/wpb/hsil/en_hk/index_flash/content/20261123T000000.pdf"
HSTECH_PRE_REVIEW_WEIGHTS = {"非必需性消费": 0.497, "资讯科技业": 0.483}
HSTECH_PRE_REVIEW_KNOWN_BY = "2026-11-24T00:00:00+08:00"
HSTECH_REBALANCE_EFFECTIVE = "2026-12-07"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
HSTECH_WEIGHTS_REL = Path("equity/state/hstech_weights.json")


def _load_hstech_weights(repo_root: Path | None = None) -> dict[str, Any] | None:
    """Load structured pre/post HSTECH 30->50 rebalance weights from `equity/state/hstech_weights.json`."""
    base = DEFAULT_REPO_ROOT if repo_root is None else Path(repo_root)
    path = base / HSTECH_WEIGHTS_REL
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            return None
    return None


def _index_weight_snapshot(code, cutoff, *, repo_root: Path | None = None):
    if code != "HSTECH" or not cutoff:
        return HK_INDEX_SECTOR_WEIGHTS[code], {"basis": "structural_assumption"}
    known = cutoff_time(cutoff)
    doc = _load_hstech_weights(repo_root)
    effective_date = str((doc or {}).get("effective_date") or HSTECH_REBALANCE_EFFECTIVE)
    if known.date().isoformat() >= effective_date:
        post = (doc or {}).get("post_rebalance") or {}
        raw_weights = post.get("sector_weights") if isinstance(post, dict) else None
        weights = {
            str(k): float(v)
            for k, v in (raw_weights or {}).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0.0
        }
        if weights:
            pending_list = post.get("pending_dossier_enrichment") or []
            basis_val = str(post.get("basis") or "post_rebalance_provisional")
            return weights, {
                "basis": basis_val,
                "provisional": basis_val != "post_rebalance_official",
                "status": str(post.get("status") or "provisional_until_official_closing_weights_settle"),
                "effective_date": effective_date,
                "pro_forma_as_of_date": str((doc or {}).get("pro_forma_as_of_date") or "2026-11-18"),
                "constituent_count": int(post.get("constituent_count") or 50),
                "new_additions_count": int(post.get("new_additions_count") or 20),
                "pending_dossier_count": int(post.get("pending_dossier_enrichment_count") or len(pending_list)),
                "single_constituent_cap_pct": float((doc or {}).get("single_constituent_cap_pct") or 8.0),
                "source_url": HSTECH_REVIEW_SOURCE,
                "source_file": HSTECH_WEIGHTS_REL.as_posix(),
            }
        return {}, {
            "basis": "post_review_weights_pending",
            "source_url": HSTECH_REVIEW_SOURCE,
            "effective_date": effective_date,
        }
    if known >= cutoff_time(HSTECH_PRE_REVIEW_KNOWN_BY):
        return HSTECH_PRE_REVIEW_WEIGHTS, {
            "basis": "published_pre_review_partial", "source_url": HSTECH_REVIEW_SOURCE,
            "observed_date": "2026-11-18", "public_by": HSTECH_PRE_REVIEW_KNOWN_BY,
            "effective_until": effective_date, "uncovered_weight": 0.02,
        }
    return HK_INDEX_SECTOR_WEIGHTS[code], {"basis": "structural_assumption"}

# Dual-Denominator Fair ERP Anchors (USD offshore ERP %, CNY Southbound ERP %)
HK_INDEX_FAIR_ERP: dict[str, tuple[float, float]] = {
    "HSI": (4.20, 6.80),
    "HSTECH": (2.00, 4.50),
    "HSCEI": (5.00, 7.60),
    "HSCI": (3.80, 6.40),
}


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(raw) else None
    s = str(raw).strip().rstrip("%").replace(",", "")
    if not s:
        return None
    # L2: Support accounting negative parentheses e.g. "(3.92)" -> -3.92
    neg_paren = s.startswith("(") and s.endswith(")")
    if neg_paren:
        s = s[1:-1].strip().rstrip("%")
    try:
        v = float(s)
        if not math.isfinite(v):
            return None
        return -abs(v) if neg_paren else v
    except ValueError:
        return None


def _mispricing_label(score_pct: float) -> str:
    if score_pct >= 12.0:
        return "明显低估"
    if score_pct >= 4.0:
        return "偏低具安全边际"
    if score_pct > -5.0:
        return "合理中性"
    if score_pct > -14.0:
        return "偏贵需控仓"
    return "明显高估警戒"


def _safe_walkforward_cone(bars: list[Any], *, horizon: int, min_train: int = 60, session_days=None) -> dict[str, Any] | None:
    min_bars = max(min_train + horizon + 10, 55) if min_train < 60 else (95 if horizon <= 5 else 115)
    if not bars or len(bars) < min_bars:
        return None
    window = bars[-MAX_CONE_BARS:]
    try:
        return risk_cones.walkforward_conformal_risk_cone(
            window, horizon=horizon, min_train=min_train, session_days=session_days, minimum_bars=min_bars,
        )
    except (ValueError, ZeroDivisionError):
        return None


def _apply_factor_to_cone(
    base_cone: dict[str, Any] | None,
    *,
    horizon: int,
    drift_pct: float,
    vol_mult: float,
    tail_skew: float,
    upside_cap_scale: float = 1.0,
    downside_scale_override: float = 1.0,
    direction_mode: str = "vol_only",
) -> dict[str, Any] | None:
    """Delegate causal factor adjustment to canonical `risk_cones.apply_factor_to_cone`.

    Preserves HK 1e-3 half-width floor (MMF `03152`) and `upside_cap_scale` metadata.
    Fail-closed default `direction_mode="vol_only"` locks eff_drift=0.0 at all horizons.
    """
    out = risk_cones.apply_factor_to_cone(
        base_cone,
        horizon=horizon,
        drift_pct=drift_pct,
        vol_mult=vol_mult,
        tail_skew=tail_skew,
        direction_mode=direction_mode,
        drift_shrink=LIVE_DRIFT_SHRINK_20D,
        vol_shrink=LIVE_VOL_SHRINK,
        upside_cap_scale=upside_cap_scale,
        downside_scale_override=downside_scale_override,
        lo_scale_bounds=(0.70, 1.85),
        hi_scale_bounds=(0.35, 1.75),
        min_half_width=1e-3,
        min_one_sided_sigma=0.02,
    )
    if isinstance(out, dict) and isinstance(out.get("factor_adjusted"), dict):
        out["factor_adjusted"]["upside_cap_scale"] = round(upside_cap_scale, 3)
    return out


def _load_stitched_hk_histories(
    state_dir: Path,
    core_klines: dict[str, Any],
    cutoff: str,
    calendar_overrides=None,
) -> tuple[dict[str, list[list[Any]]], dict[str, tuple[list[str], list[float]]]]:
    """Stitch multi-year `market_challenger_inputs/` (`2016..2026`) with real OHLC `klines/core.json`.

    Returns:
      - `stitched_bars`: dict[kline_id, list[[date, o, h, l, c]]] for the 5 HK indices
      - `driver_closes`: dict[kline_id, (sorted_dates, closes)] for long causal backtest drivers
    """
    hk_kids = ("idx_hkHSI", "idx_hkHSTECH", "idx_hkHSCEI", "idx_HSCI", "idx_HSAHP")
    driver_kids = (
        "idx_hkHSI", "idx_hkHSTECH", "idx_hkHSCEI", "idx_HSCI", "idx_HSAHP",
        "idx_VIX", "idx_SOX", "idx_KS11", "idx_TWII", "idx_NSEI", "idx_N225", "idx_sh000300",
    )
    merged: dict[str, dict[str, list[Any]]] = {k: {} for k in driver_kids}

    for kid, rows in load_challenger_history_cache(
        state_dir.parent.parent, driver_kids, min_year=2016, known_at=cutoff, calendar_overrides=calendar_overrides,
    ).items():
        merged[kid].update({day: [day, close, close, close, close] for day, close in rows})

    # Overlay genuine OHLC bars from `core.json` (preserves Rogers-Satchell intraday range on latest 150d!)
    core_series = core_klines.get("series") or {}
    for kid in driver_kids:
        for b in (core_series.get(kid) or {}).get("bars") or []:
            if isinstance(b, list) and len(b) >= 5 and all(isinstance(b[j], (int, float)) and b[j] > 0 for j in range(1, 5)):
                merged[kid][str(b[0])] = [str(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])]

    stitched_bars: dict[str, list[list[Any]]] = {}
    driver_closes: dict[str, tuple[list[str], list[float]]] = {}
    for kid in driver_kids:
        ordered_dates = sorted(merged[kid].keys())
        bars = [merged[kid][dt] for dt in ordered_dates]
        if kid in hk_kids:
            stitched_bars[kid] = bars
        driver_closes[kid] = (ordered_dates, [b[4] for b in bars])
    return stitched_bars, driver_closes


# ---------------------------------------------------------------------------
# Layer B: All 12 Hang Seng Composite Industries
# ---------------------------------------------------------------------------

def _stock_liquidity_weight(bars: list[Any], lookback: int = 20) -> float | None:
    """Compute 20-day average HKD turnover (`close * volume`) as a size/liquidity proxy."""
    if not bars:
        return None
    turnovers = [
        float(b[4]) * float(b[5])
        for b in bars[-lookback:]
        if isinstance(b, list)
        and len(b) >= 6
        and isinstance(b[4], (int, float))
        and isinstance(b[5], (int, float))
        and b[4] > 0.0
        and b[5] > 0.0
    ]
    if not turnovers:
        return None
    return sum(turnovers) / len(turnovers)


def _evaluate_12_hk_sectors(
    causal_state: dict[str, Any],
    hk_fundamentals: dict[str, Any],
    *,
    stocks_hk_klines: dict[str, Any] | None = None,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer B: Liquidity-weighted PE/PB/DY + small-sample guards + Dual-Denominator anchor for ALL 12 Hang Seng sectors."""
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    qm = causal_state.get("quant_metrics") or {}
    r_usd_eff = float(qm.get("r_usd_eff_pct") or 5.12)
    cgb10y = float(qm.get("cgb10y_pct") or 1.584)
    div_tax_cut = bool(qm.get("dividend_tax_cut_enacted"))

    sec_vals = hk_fundamentals.get("sectors") or {}
    sec_series = hk_fundamentals.get("sector_series") or {}
    stock_records = hk_fundamentals.get("stocks") or {}
    kl_series = (stocks_hk_klines or {}).get("series") or {}
    extra_blocked = (causal_state.get("delisted_guard") or {}).get("blocked_tickers") or []

    members_by_sec: dict[str, list[dict[str, Any]]] = {sec_zh: [] for sec_zh in HANG_SENG_L1.values()}
    for tk, rec in stock_records.items():
        if is_delisted_blocked(tk, extra_blocked):
            continue
        sz = str(rec.get("sector_zh") or "")
        if sz in members_by_sec:
            members_by_sec[sz].append(rec)

    rows: list[dict[str, Any]] = []
    for code, sec_zh in HANG_SENG_L1.items():
        sv = sec_vals.get(code) or {}
        method_key, val_method_zh, fair_pe, fair_pb, fair_dy_sp, default_w_sb = HK_SECTOR_VALUATION_SPEC[sec_zh]
        members = members_by_sec.get(sec_zh) or []
        pool_count = len(members) if members else int(sv.get("pool_count") or 0)
        px_pct = _safe_float(sv.get("price_pctile_406d")) or 50.0

        # Liquidity-weighted (20d HKD turnover) constituent aggregation with explicit len==0 and len==1 guards
        member_liq: dict[str, float | None] = {}
        real_turnovers: list[float] = []
        for m in members:
            tk = str(m.get("ticker") or "")
            bars_m = (kl_series.get(f"stk_{tk}") or {}).get("bars") or []
            lw = _stock_liquidity_weight(bars_m)
            if lw is not None and lw > 0.0:
                member_liq[tk] = lw
                real_turnovers.append(lw)
            else:
                member_liq[tk] = None

        if real_turnovers:
            s_turn = sorted(real_turnovers)
            mid = len(s_turn) // 2
            median_turnover = (
                0.5 * (s_turn[mid - 1] + s_turn[mid]) if len(s_turn) % 2 == 0 else s_turn[mid]
            )
        else:
            median_turnover = 1.0

        pe_entries: list[tuple[str, float, float, bool]] = []
        pb_entries: list[tuple[float, float]] = []
        dy_entries: list[tuple[float, float]] = []
        net_dy_entries: list[tuple[float, float]] = []
        wsb_entries: list[tuple[float, float]] = []

        for m in members:
            tk = str(m.get("ticker") or "")
            ov = HK_STOCK_OVERRIDES.get(tk) or {}
            ov_sp = ov.get("special") or {}
            liq_w = member_liq.get(tk)
            has_real_liq = liq_w is not None and liq_w > 0.0
            w_m = liq_w if has_real_liq else median_turnover

            is_distorted = bool(ov_sp.get("distorted_pe_guard")) and m.get("eps_source") != "recurring_eps_guard"
            is_transitional = bool(ov_sp.get("transitional_pe_guard"))
            pe_cand = _safe_float(
                m.get("pe_effective") if m.get("eps_source") == "recurring_eps_guard" else m.get("pe_statutory")
            )
            if pe_cand is not None and not is_distorted and not is_transitional and 2.5 <= pe_cand <= 120.0:
                pe_entries.append((tk, pe_cand, w_m, has_real_liq))

            pb_cand = _safe_float(m.get("pb_est"))
            if pb_cand is not None and 0.15 <= pb_cand <= 20.0:
                pb_entries.append((pb_cand, w_m))

            dy_cand = _safe_float(m.get("dy_gross_pct"))
            sb_elig = bool(ov.get("southbound_eligible", True))
            if dy_cand is not None and 0.0 <= dy_cand <= 20.0:
                dy_entries.append((dy_cand, w_m))
                tax_d = str(ov.get("tax_domicile") or m.get("tax_domicile") or "H_20%")
                t_sb, _, _ = resolve_hk_dividend_tax(
                    tax_d, southbound_eligible=sb_elig, div_tax_cut=div_tax_cut
                )
                if t_sb is not None:
                    net_dy_entries.append((dy_cand * t_sb, w_m))

            w_sb_m = 0.0 if not sb_elig else (
                float(ov["w_sb"]) if ov.get("w_sb") is not None else float(m.get("w_sb") or default_w_sb)
            )
            wsb_entries.append((w_sb_m, w_m))

        used_turnover_weights = any(has_real for _, _, _, has_real in pe_entries)
        sample_guard: str | None = None
        pe_weighting_method = "fallback"
        constituent_pe_weights_pct: dict[str, float] = {}

        if len(pe_entries) == 0:
            # Explicit len == 0 guard (e.g., 00011.11 综合企业 with 0 pool constituents)
            pe = _safe_float(sv.get("pe")) or fair_pe
            pe_source = sv.get("pe_source") or ("sotp_benchmark_0_pool" if pool_count == 0 else "sector_fair_fallback")
            sample_guard = "zero_constituent_benchmark_fallback"
            pe_weighting_method = "zero_constituent_benchmark_fallback"
        elif len(pe_entries) == 1:
            # Explicit len == 1 guard (e.g., 00011.09 地产建筑业 where 00823 REIT is DPU-only leaving only 00016 SHKP):
            # Shrink 50/50 toward sector fair_pe in earnings-yield space so a single stock cannot hijack the sector anchor.
            tk_only, single_pe, _, _ = pe_entries[0]
            blended_ey = 0.50 * (100.0 / single_pe) + 0.50 * (100.0 / fair_pe)
            pe = round(100.0 / blended_ey, 2) if blended_ey > 0 else fair_pe
            pe_source = f"liquidity_weighted_single_stock_shrunk(1/{pool_count})"
            sample_guard = "single_stock_shrunk_to_fair_anchor"
            pe_weighting_method = "single_stock_shrunk_to_fair_anchor"
            constituent_pe_weights_pct = {tk_only: 100.0}
        elif used_turnover_weights:
            w_tot = sum(w for _, _, w, _ in pe_entries)
            w_ey = sum((w / w_tot) * (100.0 / p) for _, p, w, _ in pe_entries) if w_tot > 0 else 0.0
            pe = round(100.0 / w_ey, 2) if w_ey > 0 else (_safe_float(sv.get("pe")) or fair_pe)
            pe_source = f"liquidity_weighted_harmonic({len(pe_entries)}/{pool_count})"
            pe_weighting_method = "turnover_20d_liquidity_weighted"
            constituent_pe_weights_pct = {
                tk: round(100.0 * w / w_tot, 2) for tk, _, w, _ in sorted(pe_entries, key=lambda x: -x[2])
            }
        else:
            pe = _safe_float(sv.get("pe")) or fair_pe
            pe_source = sv.get("pe_source") or f"bottom_up_harmonic({len(pe_entries)}/{pool_count})"
            pe_weighting_method = "equal_weight_fallback_no_klines"

        if pb_entries and used_turnover_weights:
            w_pb_tot = sum(w for _, w in pb_entries)
            inv_pb = sum((w / w_pb_tot) / p for p, w in pb_entries) if w_pb_tot > 0 else 0.0
            pb = round(1.0 / inv_pb, 2) if inv_pb > 0 else (_safe_float(sv.get("pb")) or fair_pb)
        else:
            pb = _safe_float(sv.get("pb")) or fair_pb

        if dy_entries and used_turnover_weights:
            w_dy_tot = sum(w for _, w in dy_entries)
            dy_gross = round(sum(d * w for d, w in dy_entries) / w_dy_tot, 2) if w_dy_tot > 0 else 0.0
            if net_dy_entries:
                w_ndy_tot = sum(w for _, w in net_dy_entries)
                dy_sb_net = round(sum(d * w for d, w in net_dy_entries) / w_ndy_tot, 2) if w_ndy_tot > 0 else 0.0
            else:
                dy_sb_net = round(dy_gross * 0.80, 2)
        else:
            dy_gross = _safe_float(sv.get("dy_gross_pct")) or 0.0
            dy_sb_net = _safe_float(sv.get("dy_sb_aftertax_pct")) or round(dy_gross * 0.80, 2)

        div_net_sp = round(dy_sb_net - cgb10y, 2)
        if wsb_entries:
            w_wsb_tot = sum(w for _, w in wsb_entries)
            w_sb = round(sum(ws * w for ws, w in wsb_entries) / w_wsb_tot, 3) if w_wsb_tot > 0 else default_w_sb
        else:
            w_sb = float(sv["avg_w_sb"]) if sv.get("avg_w_sb") is not None else default_w_sb

        # Dual-Denominator Sector Mispricing
        pe_anchor = math.log(fair_pe / pe) * 24.0 if pe > 0 else 0.0
        pb_anchor = math.log(fair_pb / pb) * 24.0 if pb > 0 else 0.0
        div_anchor = (div_net_sp - fair_dy_sp) * 4.2
        erp_usd = round(100.0 / pe - r_usd_eff, 2) if pe > 0 else 0.0
        erp_cny = round(100.0 / pe - cgb10y, 2) if pe > 0 else 0.0
        usd_anchor = (erp_usd - (100.0 / fair_pe - 4.20)) * 3.2

        if method_key in ("soe_div_oil", "telco_aftertax_dy"):
            m_cny = 0.55 * div_anchor + 0.45 * pb_anchor
            m_usd = 0.55 * pb_anchor + 0.45 * usd_anchor
        elif method_key in ("pb_metal_gold", "prop_nav_dpu", "conglo_sotp_nav"):
            m_cny = 0.65 * pb_anchor + 0.35 * div_anchor
            m_usd = 0.65 * pb_anchor + 0.35 * usd_anchor
        elif method_key in ("util_rab_yield", "fin_quad_split"):
            m_cny = 0.50 * div_anchor + 0.50 * pb_anchor
            m_usd = 0.50 * pe_anchor + 0.50 * usd_anchor
        else:
            m_cny = 0.65 * pe_anchor + 0.35 * pb_anchor
            m_usd = 0.60 * pe_anchor + 0.40 * usd_anchor

        rel_406 = (50.0 - px_pct) * 0.10
        base_m = round(max(-26.0, min(26.0, (1.0 - w_sb) * m_usd + w_sb * m_cny + rel_406)), 2)

        betas = get_hk_sector_betas(code)
        prop = propagate_hk_impulses(node_raw, betas, vol_only_intensities=vol_only, erp_duration_mult=1.10)
        raw_adj = base_m + prop["total_val_adj_pct"]
        adj_m = round(max(-35.0, min(35.0, raw_adj)), 2)

        # Build close-only OHLC bars from 406d Hang Seng sector series for conformal cones
        pts = sec_series.get(code) or []
        sec_bars = [[dt, c, c, c, c] for dt, c in pts]
        cone5 = _apply_factor_to_cone(
            risk_calculator(sec_bars, horizon=5),
            horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
        )
        cone20 = _apply_factor_to_cone(
            risk_calculator(sec_bars, horizon=20),
            horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
        )

        rows.append(
            {
                "code": code,
                "sector_zh": sec_zh,
                "method_key": method_key,
                "val_method_zh": val_method_zh,
                "pool_count": pool_count,
                "valid_pe_count": len(pe_entries),
                "sample_guard": sample_guard,
                "pe_weighting_method": pe_weighting_method,
                "constituent_pe_weights_pct": constituent_pe_weights_pct,
                "close": sv.get("close"),
                "chg_1d_pct": sv.get("chg_1d_pct"),
                "ret_5d_pct": sv.get("ret_5d_pct"),
                "ret_20d_pct": sv.get("ret_20d_pct"),
                "price_pctile_406d": sv.get("price_pctile_406d"),
                "history_days": int(sv.get("history_days") or 0),
                "pe": round(pe, 2),
                "pe_source": pe_source,
                "pb": round(pb, 2),
                "dy_gross_pct": round(dy_gross, 2),
                "dy_sb_aftertax_pct": round(dy_sb_net, 2),
                "div_cny_net_spread_pct": div_net_sp,
                "erp_usd_pct": erp_usd,
                "erp_cny_pct": erp_cny,
                "fair_pe_anchor": fair_pe,
                "fair_pb_anchor": fair_pb,
                "w_sb": round(w_sb, 2),
                "base_mispricing_pct": base_m,
                "base_status_zh": _mispricing_label(base_m),
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_m,
                "is_clamped": abs(raw_adj) > 35.0,
                "adjusted_status_zh": _mispricing_label(adj_m),
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "cone_5d": cone5,
                "cone_20d": cone20,
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    rows.sort(key=lambda r: r["adjusted_mispricing_pct"], reverse=True)
    return rows


# ---------------------------------------------------------------------------
# Layer A: All 5 HK Benchmark Indices (HSI, HSTECH, HSCEI, HSCI, HSAHP)
# ---------------------------------------------------------------------------

def _evaluate_5_hk_indices(
    causal_state: dict[str, Any],
    market_state: dict[str, Any],
    stitched_bars: dict[str, list[list[Any]]],
    sectors_by_name: dict[str, dict[str, Any]],
    *,
    repo_root: Path | None = None,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer A: Dual-Denominator ERP + stitched GJR-HAR+ACI 5d/20d cones for all 5 HK indices.

    CRITICAL INVARIANT: `HSAHP` is NEVER valued via equity PE! Strictly 503d parity z-score!
    """
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    qm = causal_state.get("quant_metrics") or {}
    hk_mkt = (market_state.get("markets") or {}).get("hk_stock") or {}

    us10y = float(qm.get("us10y_pct") or 4.94)
    delta_lers = float(qm.get("delta_lers_pct") or 0.18)
    r_usd_eff = float(qm.get("r_usd_eff_pct") or (us10y + delta_lers))
    cgb10y = float(qm.get("cgb10y_pct") or 1.584)
    div_tax_cut = bool(qm.get("dividend_tax_cut_enacted"))
    idx_tau_sb = 0.90 if div_tax_cut else 0.80
    hsahp_stats = qm.get("hsahp_503d") or {}

    results: list[dict[str, Any]] = []
    for idx_info in HK_INDICES:
        code = idx_info["code"]
        kid = idx_info["kline_id"]
        name = idx_info["name"]
        w_sb = float(idx_info["w_sb"])
        bars = stitched_bars.get(kid) or []
        close_px = round(float(bars[-1][4]), 2) if bars else None
        chg_1d = round((bars[-1][4] / bars[-2][4] - 1.0) * 100.0, 2) if (len(bars) >= 2 and bars[-2][4] > 0) else None
        ret_5d = round((bars[-1][4] / bars[-6][4] - 1.0) * 100.0, 2) if (len(bars) >= 6 and bars[-6][4] > 0) else None
        ret_20d = round((bars[-1][4] / bars[-21][4] - 1.0) * 100.0, 2) if (len(bars) >= 21 and bars[-21][4] > 0) else None

        betas = get_hk_index_betas(code)

        if code == "HSAHP":
            # STRICT INVARIANT: HSAHP is an A/H parity ratio — NEVER valued via equity PE!
            z_val = _safe_float(hsahp_stats.get("z_score")) or 0.0
            mean_v = _safe_float(hsahp_stats.get("mean")) or 129.0
            std_v = _safe_float(hsahp_stats.get("std")) or 5.0
            pct_503 = _safe_float(hsahp_stats.get("pctile")) or 50.0
            # Positive z_score (e.g. 136.50 = +1.5σ above mean) => A expensive / H deeply discounted!
            # For HSAHP ratio itself, elevated ratio implies negative mean-reversion pull on the premium index.
            base_m = round(max(-20.0, min(20.0, -z_val * 6.5)), 2)
            parity_regime = (
                "H股深度折价/南向比价占优"
                if z_val >= 0.8
                else ("A/H比价合理中性" if z_val > -0.8 else "H股相对偏贵/溢价处于低位")
            )
            prop = propagate_hk_impulses(node_raw, betas, vol_only_intensities=vol_only, erp_duration_mult=0.60)
            raw_adj = base_m + prop["total_val_adj_pct"]
            adj_m = round(max(-35.0, min(35.0, raw_adj)), 2)

            cone5 = _apply_factor_to_cone(
                _safe_walkforward_cone(bars, horizon=5),
                horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
            )
            cone20 = _apply_factor_to_cone(
                _safe_walkforward_cone(bars, horizon=20),
                horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
            )
            results.append(
                {
                    "rank": idx_info["rank"],
                    "code": code,
                    "kline_id": kid,
                    "name": name,
                    "style": idx_info["style"],
                    "valuation_model": "ah_parity_zscore_503d",
                    "val_method_zh": f"503日A/H溢价均值回归Z值锚（均{mean_v:.1f}±{std_v:.1f}，正常带122-138；严禁套用股票PE）",
                    "close": close_px,
                    "chg_1d_pct": chg_1d,
                    "ret_5d_pct": ret_5d,
                    "ret_20d_pct": ret_20d,
                    "history_days": len(bars),
                    "est_pe": None,
                    "pe_fwd": None,
                    "est_pb": None,
                    "est_dy_gross_pct": None,
                    "erp_usd_pct": None,
                    "erp_cny_pct": None,
                    "parity_stats_503d": {
                        "mean": mean_v,
                        "std": std_v,
                        "z_score": round(z_val, 3),
                        "pctile_503d": pct_503,
                        "fair_band": [122.0, 138.0],
                        "parity_regime_zh": parity_regime,
                    },
                    "base_mispricing_pct": base_m,
                    "base_status_zh": parity_regime,
                    "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                    "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                    "haircut_adj_pct": prop["haircut_adj_pct"],
                    "total_val_adj_pct": prop["total_val_adj_pct"],
                    "erp_shift_bp": prop["erp_shift_bp"],
                    "adjusted_mispricing_pct": adj_m,
                    "is_clamped": abs(raw_adj) > 35.0,
                    "adjusted_status_zh": parity_regime,
                    "drift_5d_pct": prop["drift_5d_pct"],
                    "drift_20d_pct": prop["drift_20d_pct"],
                    "vol_multiplier": prop["vol_multiplier"],
                    "tail_skew": prop["tail_skew"],
                    "cone_5d": cone5,
                    "cone_20d": cone20,
                    "top_drivers": prop["top_drivers"][:5],
                }
            )
            continue

        # 4 Equity Indices (HSI, HSTECH, HSCEI, HSCI)
        weights, weight_snapshot = _index_weight_snapshot(code, causal_state.get("as_of_cst"), repo_root=repo_root)
        is_provisional_rebal = weight_snapshot.get("basis") == "post_rebalance_provisional"
        ey_sum, w_ey, book_yield_sum, w_pb, dy_sum, w_dy, sec_base_sum = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        for sec_zh, w in weights.items():
            so = sectors_by_name.get(sec_zh)
            if not so:
                continue
            pe_s, pb_s, dy_s = so.get("pe"), so.get("pb"), so.get("dy_gross_pct")
            if pe_s and pe_s > 0:
                ey_sum += w * (100.0 / pe_s)
                w_ey += w
            if pb_s and pb_s > 0:
                book_yield_sum += w / pb_s
                w_pb += w
            if dy_s is not None:
                dy_sum += w * dy_s
                w_dy += w
            sec_base_sum += w * float(so.get("base_mispricing_pct") or 0.0)

        raw_pe = (100.0 / (ey_sum / w_ey)) if w_ey > 0 else 11.5
        if code == "HSI" and _safe_float(hk_mkt.get("pe_ttm")):
            est_pe = round(float(hk_mkt["pe_ttm"]), 2)
            pe_fwd = _safe_float(hk_mkt.get("pe_fwd"))
        elif code == "HSTECH":
            est_pe = round(raw_pe * 1.18, 2)
            pe_fwd = round(est_pe * 0.88, 2)
        elif code == "HSCEI":
            est_pe = round(raw_pe * 0.88, 2)
            pe_fwd = round(est_pe * 0.94, 2)
        else:
            est_pe = round(raw_pe, 2)
            pe_fwd = round(est_pe * 0.93, 2)

        est_pb = round(w_pb / book_yield_sum, 2) if book_yield_sum > 0 else None
        est_dy = round(dy_sum / w_dy, 2) if w_dy > 0 else 3.2
        ey_ttm = 100.0 / est_pe if est_pe > 0 else 8.0

        # Dual-Denominator ERP (§6A, H4: honors dividend_tax_cut_enacted -> 0.90!)
        erp_usd_raw = round(ey_ttm - us10y, 2)
        erp_usd_eff = round(ey_ttm - r_usd_eff, 2)
        erp_cny = round(ey_ttm - cgb10y, 2)
        div_cny_net_sp = round(idx_tau_sb * est_dy - cgb10y, 2)
        fair_usd, fair_cny = HK_INDEX_FAIR_ERP[code]

        m_usd = (erp_usd_eff - fair_usd) * 4.8
        m_cny = (erp_cny - fair_cny) * 3.8 + max(-4.0, min(6.0, (div_cny_net_sp - 1.2) * 1.8))
        base_m = round(max(-26.0, min(26.0, 0.70 * ((1.0 - w_sb) * m_usd + w_sb * m_cny) + 0.30 * sec_base_sum)), 2)
        if not weights:
            est_pe = pe_fwd = est_dy = erp_usd_raw = erp_usd_eff = erp_cny = div_cny_net_sp = None
            base_m = None

        prop = propagate_hk_impulses(node_raw, betas, vol_only_intensities=vol_only, erp_duration_mult=1.10)
        raw_adj = base_m + prop["total_val_adj_pct"] if base_m is not None else None
        adj_m = round(max(-35.0, min(35.0, raw_adj)), 2) if raw_adj is not None else None

        cone5 = _apply_factor_to_cone(
            risk_calculator(bars, horizon=5),
            horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
        )
        cone20 = _apply_factor_to_cone(
            risk_calculator(bars, horizon=20),
            horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
        )

        results.append(
            {
                "rank": idx_info["rank"],
                "code": code,
                "kline_id": kid,
                "name": name,
                "style": idx_info["style"],
                "valuation_model": "dual_denominator_erp",
                "val_method_zh": (
                    "港股双分母ERP（离岸美债+联汇附加费 × 南向人民币税后锚；恒科50调样后暂行模拟权重，待官方收盘权重落定更新）"
                    if is_provisional_rebal
                    else (
                        "港股双分母ERP（离岸美债+联汇附加费 × 南向人民币税后锚）"
                        if weights
                        else "调样后官方权重待核，仅保留宏观和新闻风险"
                    )
                ),
                "index_sector_weight_evidence": weight_snapshot,
                "close": close_px,
                "chg_1d_pct": chg_1d,
                "ret_5d_pct": ret_5d,
                "ret_20d_pct": ret_20d,
                "history_days": len(bars),
                "est_pe": est_pe,
                "pe_fwd": pe_fwd,
                "est_pb": est_pb,
                "est_dy_gross_pct": est_dy,
                "r_usd_eff_pct": round(r_usd_eff, 3),
                "delta_lers_pct": round(delta_lers, 3),
                "erp_usd_raw_pct": erp_usd_raw,
                "erp_usd_pct": erp_usd_eff,
                "erp_cny_pct": erp_cny,
                "div_cny_net_spread_pct": div_cny_net_sp,
                "fair_erp_usd_pct": fair_usd,
                "fair_erp_cny_pct": fair_cny,
                "w_sb": w_sb,
                "base_mispricing_pct": base_m,
                "base_status_zh": (
                    f"{_mispricing_label(base_m)}（50股暂行权重）"
                    if (is_provisional_rebal and base_m is not None)
                    else (_mispricing_label(base_m) if weights else "权重待核，暂不判断结构估值")
                ),
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "erp_shift_bp": prop["erp_shift_bp"],
                "adjusted_mispricing_pct": adj_m,
                "is_clamped": raw_adj is not None and abs(raw_adj) > 35.0,
                "adjusted_status_zh": (
                    f"{_mispricing_label(adj_m)}（50股暂行权重）"
                    if (is_provisional_rebal and adj_m is not None)
                    else (_mispricing_label(adj_m) if adj_m is not None else "权重待核，暂不判断估值")
                ),
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "cone_5d": cone5,
                "cone_20d": cone20,
                "top_drivers": prop["top_drivers"][:5],
            }
        )

    return results


# ---------------------------------------------------------------------------
# Layer C: All 35 HK ETFs (16 Offshore + 10 Connect + 9 QDII)
# ---------------------------------------------------------------------------

def _evaluate_35_hk_etfs(
    causal_state: dict[str, Any],
    indices_by_code: dict[str, dict[str, Any]],
    sectors_by_name: dict[str, dict[str, Any]],
    etf_klines_series: dict[str, Any],
) -> list[dict[str, Any]]:
    """Layer C: Channel-specific FX/WHT/TER/discount/covered-call/gold-lock model for all 35 HK ETFs."""
    etf_meta = causal_state.get("etf_meta") or {}
    etf_direct = causal_state.get("etf_direct_shocks") or {}
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    qm = causal_state.get("quant_metrics") or {}
    global_gold_locked = bool(causal_state.get("gold_locked"))
    div_tax_cut = bool(qm.get("dividend_tax_cut_enacted"))
    hibor_1m = _safe_float(qm.get("hibor_1m_pct"))
    sofr = _safe_float(qm.get("sofr_pct"))
    hk_lamp = str(qm.get("hk_lamp") or "red")
    gold_fv_usd = _safe_float(qm.get("gold_fair_value_usd"))
    gold_spot_usd = _safe_float(qm.get("gold_spot_usd"))

    rows: list[dict[str, Any]] = []
    for code, prof in sorted(HK_ETF_PROFILES.items()):
        meta = etf_meta.get(code) or {}
        name = str(meta.get("name") or code)
        ch = str(prof["channel"])
        ac = str(prof["asset_class"])
        reg = str(prof["region"])
        style = str(prof["style"])
        ter_pct = float(prof["ter_pct"])
        look_through_ter_pct = float(prof.get("look_through_ter_pct") or ter_pct)
        underlying_dy = float(prof.get("underlying_dy_pct") or 0.0)
        dev_pct = _safe_float(meta.get("deviation_pct"))
        gold_locked = bool(global_gold_locked and (ac == "gold" or code in GOLD_HARD_LOCK_ETFS))

        betas = get_hk_etf_betas(code)
        dshocks = list(etf_direct.get(code) or [])

        # 1. Determine underlying base mispricing
        fee_drag_val_pct = 0.0
        connect_tax_drag_pct = 0.0
        dev_reversion_adj_pct = 0.0
        carry_yield_pct: float | None = None
        erp_dur = 1.05

        if ac == "cash_mmf":
            erp_dur = 0.10
            if style == "usd_mmf":
                if sofr is not None:
                    carry_yield_pct = round(sofr - ter_pct, 2)
                    base_underlying = round(1.0 + max(0.0, (carry_yield_pct - 2.95) * 1.4), 2)
                else:
                    carry_yield_pct = None
                    base_underlying = None
            else:
                if hibor_1m is not None:
                    carry_yield_pct = round(hibor_1m - ter_pct, 2)
                    # 03152 (0.22%) beats 03053 (0.31%) by 9bp TER
                    base_underlying = round((1.0 if hk_lamp == "red" else 0.3) + (0.31 - ter_pct) * 3.0, 2)
                else:
                    carry_yield_pct = None
                    base_underlying = None
        elif ac == "gold":
            # C1: Unbiased physical gold FV completely independent of `gold_locked` (ZERO phantom -6.5% FV distortion!)
            erp_dur = 0.50
            if gold_fv_usd and gold_spot_usd and gold_spot_usd > 0:
                base_underlying = round(max(-15.0, min(15.0, (gold_fv_usd / gold_spot_usd - 1.0) * 100.0)), 2)
            else:
                base_underlying = 0.0
            fee_drag_val_pct = -round(max(0.0, ter_pct - 0.10) * 2.0, 2)
        else:
            # Equity HK ETFs
            idx_anchor = prof.get("index_anchor")
            sec_anchor = prof.get("sector_anchor")
            if idx_anchor == "HSI_HSTECH_BLEND":
                b_hsi = _safe_float((indices_by_code.get("HSI") or {}).get("base_mispricing_pct"))
                b_ht = _safe_float((indices_by_code.get("HSTECH") or {}).get("base_mispricing_pct"))
                base_underlying = round(0.65 * b_hsi + 0.35 * b_ht, 2) if b_hsi is not None and b_ht is not None else None
            elif idx_anchor and idx_anchor in indices_by_code:
                base_underlying = _safe_float(indices_by_code[idx_anchor].get("base_mispricing_pct"))
            elif sec_anchor and sec_anchor in sectors_by_name:
                base_underlying = float(sectors_by_name[sec_anchor].get("base_mispricing_pct") or 0.0)
            else:
                base_underlying = float((indices_by_code.get("HSI") or {}).get("base_mispricing_pct") or 0.0)

            # Style premium/discount adjustments
            if base_underlying is not None and style in ("hk_soe_div", "hk_high_div_bal"):
                base_underlying = round(base_underlying + 2.2, 2)
            elif base_underlying is not None and style == "hscei_covered_call":
                base_underlying = round(base_underlying - 1.5, 2)  # short-call cap + ROC drag

            # Channel fee drag (penalizes 513130 1.29% dual-layer TER, 03033 1.04%, 159920 0.75%!)
            fee_drag_val_pct = -round(max(0.0, look_through_ter_pct - 0.10) * 3.5, 2)

            # H4: Onshore dividend WHT drag (Connect: 20% -> 10% if tax cut; QDII: real 10% issuer WHT!)
            if ch == "境内非QDII港股通":
                connect_wht = 0.10 if div_tax_cut else 0.20
                connect_tax_drag_pct = -round(connect_wht * underlying_dy * 3.0, 2)
            elif ch == "境内QDII":
                connect_tax_drag_pct = -round(0.10 * underlying_dy * 3.0, 2)

            # Live discount/premium mean-reversion (discounts < 0% are mild positive cushions!)
            if ch in ("境内非QDII港股通", "境内QDII") and dev_pct is not None and dev_pct < 2.0:
                dev_reversion_adj_pct = round(max(-2.0, min(2.5, -0.65 * dev_pct)), 2)

        base_m = None if base_underlying is None else round(
            max(-26.0, min(26.0, base_underlying + fee_drag_val_pct + connect_tax_drag_pct + dev_reversion_adj_pct)),
            2,
        )

        prop = propagate_hk_impulses(
            node_raw, betas, vol_only_intensities=vol_only, direct_shocks=dshocks, erp_duration_mult=erp_dur
        )

        # Non-linear Covered-Call Short-Gamma Overlay (`03416`)
        is_cc = bool(prof.get("covered_call_overlay"))
        drift_5d = prop["drift_5d_pct"]
        drift_20d = prop["drift_20d_pct"]
        vol_mult = prop["vol_multiplier"]
        tail_skew = prop["tail_skew"]
        upside_cap_scale = 1.0
        downside_scale_override = 1.0
        if is_cc:
            up_sc = float(prof.get("upside_drift_scale") or 0.45)
            dn_sc = float(prof.get("downside_drift_scale") or 0.85)
            drift_5d = round(drift_5d * (up_sc if drift_5d > 0 else dn_sc), 2)
            drift_20d = round(drift_20d * (up_sc if drift_20d > 0 else dn_sc), 2)
            vol_mult = round(max(0.72, vol_mult * float(prof.get("vol_scale") or 0.78)), 3)
            tail_skew = round(max(-0.45, tail_skew + float(prof.get("skew_penalty") or -0.18)), 3)
            upside_cap_scale = 0.52
            downside_scale_override = 0.90

        raw_adj = base_m + prop["total_val_adj_pct"] if base_m is not None else None
        adj_m = round(max(-35.0, min(35.0, raw_adj)), 2) if raw_adj is not None else None

        action_blocked = False
        if gold_locked:
            action_blocked = True
            action_status = "红灯禁开新仓（零新仓）"
        elif prop["haircut_pct"] >= 4.0:
            action_blocked = True
            action_status = "高溢价警戒（严禁追高）"
        elif ac == "cash_mmf":
            # Safe-haven HKD/USD cash MMFs (03053/03152/03096) anchor on money-market carry yield
            # (HIBOR/SOFR - TER) & NAV tracking rather than equity-index deviation_pct, so missing
            # paired deviation_pct never locks out safe-haven cash sleeves during red-light regimes.
            if carry_yield_pct is None or carry_yield_pct <= 0.0:
                action_blocked = True
                action_status = "货币市场净息待核（暂不启用）"
            elif dev_pct is not None:
                action_blocked = False
                action_status = f"现金避风港可用（预估净息约{carry_yield_pct:.2f}%，同日折溢价{dev_pct:+.2f}%）"
            else:
                action_blocked = False
                action_status = f"现金避风港可用（按货币市场净息约{carry_yield_pct:.2f}%与净值跟踪锚定，下单前核盘口价差）"
        elif adj_m is None:
            action_blocked = True
            action_status = "底层指数权重待核，暂不判断估值"
        elif is_cc:
            action_status = f"{_mispricing_label(adj_m)}（备兑封顶+ROC警示）"
        else:
            action_status = _mispricing_label(adj_m)

        bars = (etf_klines_series.get(f"etf_{code}") or {}).get("bars") or []
        close_px = meta.get("close")
        if close_px is None and bars and len(bars[-1]) >= 5:
            close_px = round(float(bars[-1][4]), 4)
        cone5 = _apply_factor_to_cone(
            _safe_walkforward_cone(bars, horizon=5),
            horizon=5,
            drift_pct=drift_5d,
            vol_mult=vol_mult,
            tail_skew=tail_skew,
            upside_cap_scale=upside_cap_scale,
            downside_scale_override=downside_scale_override,
            direction_mode="vol_only",
        )

        rows.append(
            {
                "code": code,
                "name": name,
                "channel": ch,
                "asset_class": ac,
                "region": reg,
                "style": style,
                "close": close_px,
                "nav": meta.get("nav"),
                "nav_source": meta.get("nav_source"),
                "deviation_pct": dev_pct,
                "premium_input_evidence": meta.get("premium_input_evidence"),
                "fee_pct": ter_pct,
                "look_through_ter_pct": look_through_ter_pct,
                "feeder_target": prof.get("feeder_target"),
                "fee_drag_val_pct": fee_drag_val_pct,
                "connect_tax_drag_pct": connect_tax_drag_pct,
                "dev_reversion_adj_pct": dev_reversion_adj_pct,
                "carry_yield_pct": carry_yield_pct,
                "covered_call_overlay": is_cc,
                "roc_warning": bool(prof.get("roc_warning")),
                "upside_cap_scale": upside_cap_scale,
                "is_dividend_etf": style in ("hk_soe_div", "hk_high_div_bal"),
                "soe_dividend_beta": round(float(betas.get("HK_CN_SOE_DIVIDEND_ANCHOR", 0.0)), 3),
                "gold_locked": gold_locked,
                "action_blocked": action_blocked,
                "new_buy_allowed": not action_blocked,
                "valuation_basis": (
                    "mmf_carry_and_nav_tracking"
                    if ac == "cash_mmf"
                    else ("physical_gold_fv" if ac == "gold" else "equity_index_or_sector_anchor")
                ),
                "val_method_zh": prof["val_method_zh"],
                "base_mispricing_pct": base_m,
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "premium_haircut_pct": prop["haircut_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_m,
                "is_clamped": raw_adj is not None and abs(raw_adj) > 35.0,
                "action_status_zh": action_status,
                "drift_5d_pct": drift_5d,
                "drift_20d_pct": drift_20d,
                "vol_multiplier": vol_mult,
                "tail_skew": tail_skew,
                "cone_5d": cone5,
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    rows.sort(key=lambda r: r["adjusted_mispricing_pct"]
              if r["adjusted_mispricing_pct"] is not None else -math.inf, reverse=True)
    return rows


# ---------------------------------------------------------------------------
# Layer D: All 75 HK Core Stocks
# ---------------------------------------------------------------------------

def _evaluate_75_hk_stocks(
    causal_state: dict[str, Any],
    hk_fundamentals: dict[str, Any],
    stocks_hk_klines: dict[str, Any],
    sectors_by_name: dict[str, dict[str, Any]],
    *,
    legacy_static_impulses: bool = True,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer D: Dual-Denominator w_sb blending + exact 28%/20%/0% tax + 30 A/H + DPU + 16 filings."""
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    stock_direct = causal_state.get("stock_direct_shocks") or {}
    disc_by_stock = (causal_state.get("disclosures") or {}).get("by_stock") or {}
    qm = causal_state.get("quant_metrics") or {}
    global_gold_locked = bool(causal_state.get("gold_locked"))
    div_tax_cut = bool(qm.get("dividend_tax_cut_enacted"))

    r_usd_eff = float(qm.get("r_usd_eff_pct") or 5.12)
    cgb10y = float(qm.get("cgb10y_pct") or 1.584)
    hibor_1m = _safe_float(qm.get("hibor_1m_pct"))
    obs_hk10y = _safe_float(qm.get("hk10y_pct"))
    obs_us10y = _safe_float(qm.get("us10y_pct"))
    obs_usd_hkd = _safe_float(qm.get("usd_hkd"))
    obs_agg_bal = _safe_float(qm.get("hkma_agg_bal_hkd_100m"))
    obs_delta_lers = _safe_float(qm.get("delta_lers_pct"))
    obs_r_usd_eff = _safe_float(qm.get("r_usd_eff_pct"))
    ssot_hk_lers_proxy: float | None = None
    if obs_hk10y is None and obs_us10y is not None and (
        obs_usd_hkd is not None or obs_agg_bal is not None or obs_delta_lers is not None
    ):
        if obs_r_usd_eff is not None:
            ssot_hk_lers_proxy = obs_r_usd_eff
        elif obs_delta_lers is not None:
            ssot_hk_lers_proxy = round(obs_us10y + max(0.0, obs_delta_lers), 4)
        else:
            dl = (
                max(0.0, (obs_usd_hkd if obs_usd_hkd is not None else 7.81) - 7.81) * 8.0
                + max(0.0, (600.0 - (obs_agg_bal if obs_agg_bal is not None else 600.0)) / 600.0) * 0.40
            )
            ssot_hk_lers_proxy = round(obs_us10y + dl, 4)
    extra_blocked = (causal_state.get("delisted_guard") or {}).get("blocked_tickers") or []

    kl_series = stocks_hk_klines.get("series") or {}
    stock_records = hk_fundamentals.get("stocks") or {}

    # Build unified SSOT paradigm & peer pool from in-memory HK fundamentals (100% replay-safe)
    ssot_recs_by_ticker: dict[str, dict[str, Any]] = {}
    ssot_peers_by_paradigm: dict[str, list[dict[str, Any]]] = {}
    for tk, r_f in sorted(stock_records.items()):
        if is_delisted_blocked(tk, extra_blocked):
            continue
        p_ssot = val_engine.classify_valuation_paradigm("hk-stock", tk, r_f.get("sector_zh"), r_f.get("name"))
        ov_p = HK_STOCK_OVERRIDES.get(tk) or {}
        sb_ok = bool(ov_p.get("southbound_eligible", True))
        td_p = str(ov_p.get("tax_domicile") or r_f.get("tax_domicile") or "H_20%")
        t_sb_p, t_off_p, _ = resolve_hk_dividend_tax(td_p, southbound_eligible=sb_ok, div_tax_cut=div_tax_cut)
        pe_p = _safe_float(r_f.get("pe_effective"))
        if pe_p is None:
            pe_p = _safe_float(r_f.get("pe_statutory"))
        s_rec: dict[str, Any] = {
            "market": "hk-stock",
            "code": tk,
            "name": r_f.get("name"),
            "sector": r_f.get("sector_zh"),
            "valuation_paradigm": p_ssot,
            "pe_ttm": None if (r_f.get("eps_source") == "loss_making" or (ov_p.get("special") or {}).get("dpu_valuation")) else pe_p,
            "pb": _safe_float(r_f.get("pb_est")),
            "dividend_yield_pct": _safe_float(r_f.get("dy_gross_pct")),
            "eps_ttm": -1.0 if r_f.get("eps_source") == "loss_making" else None,
            "tax_profile": {"tau_sb": t_sb_p, "tau_offshore": t_off_p},
        }
        ssot_recs_by_ticker[tk] = s_rec
        ssot_peers_by_paradigm.setdefault(p_ssot, []).append(s_rec)

    rows: list[dict[str, Any]] = []
    for ticker, rec in sorted(stock_records.items()):
        if is_delisted_blocked(ticker, extra_blocked):
            continue

        name = str(rec["name"])
        sector_zh = str(rec["sector_zh"])
        ov = HK_STOCK_OVERRIDES.get(ticker) or {}
        special = ov.get("special") or {}
        method = str(ov.get("method") or "pe_quality")
        sec_obj = sectors_by_name.get(sector_zh) or {}
        sec_struct_base = float(sec_obj.get("base_mispricing_pct") or 0.0)
        sec_spec = HK_SECTOR_VALUATION_SPEC.get(sector_zh, ("pe_quality", "港股双锚", 15.0, 1.8, 1.5, 0.45))

        close_px = _safe_float(rec.get("close"))
        pe_stat = _safe_float(rec.get("pe_statutory"))
        pe_eff = _safe_float(rec.get("pe_effective"))
        pb_est = _safe_float(rec.get("pb_est"))
        dy_gross = float(rec.get("dy_gross_pct") or 0.0)
        southbound_eligible = bool(ov.get("southbound_eligible", True))
        tax_domicile = str(ov.get("tax_domicile") or rec.get("tax_domicile") or "H_20%")
        tau_sb, tau_off_default, req_check_default = resolve_hk_dividend_tax(
            tax_domicile, southbound_eligible=southbound_eligible, div_tax_cut=div_tax_cut
        )
        tau_off = float(ov["tau_offshore"]) if ov.get("tau_offshore") is not None else tau_off_default
        if not southbound_eligible:
            w_sb = 0.0
            dy_sb_net: float | None = None
        else:
            w_sb = float(ov["w_sb"]) if ov.get("w_sb") is not None else (
                float(rec["w_sb"]) if rec.get("w_sb") is not None else float(sec_spec[5])
            )
            dy_sb_net = round(dy_gross * tau_sb, 2) if tau_sb is not None else None
        requires_withholding_check = bool(
            ov["requires_withholding_check"]
            if "requires_withholding_check" in ov
            else req_check_default
        )
        eps_source = str(rec.get("eps_source") or "missing")
        ah_twin = rec.get("ah_twin")
        ah_prem = _safe_float(rec.get("ah_premium_pct"))
        buyback_yield = float(special.get("buyback_yield_pct") or 0.0)

        fair_pe = _safe_float(ov.get("fair_pe")) or float(sec_spec[2])
        fair_pb = _safe_float(ov.get("fair_pb")) or float(sec_spec[3])
        fair_dy_sp = float(sec_spec[4])

        dshocks = list(stock_direct.get(ticker) or [])
        caveat_parts: list[str] = []
        if special.get("note_zh"):
            caveat_parts.append(str(special["note_zh"]))

        # Structural stock-specific governance / value-trap / dilution haircuts + H1 direct PEAD/Gov shocks
        for hc_key, hc_label in (
            ("governance_haircut_pct", "配售/治理折价"),
            ("value_trap_haircut_pct", "盈利断崖价值陷阱折价"),
            ("earnings_cliff_haircut_pct", "季报盈利失真折价"),
            ("cb_dilution_haircut_pct", "可转债潜在摊薄折价"),
            ("placement_overhang_haircut_pct", "折价配售筹码供给折价"),
        ):
            hc_val = _safe_float(special.get(hc_key))
            if hc_val and hc_val > 0:
                dshocks.append(
                    {
                        "node_id": "COMPANY_GOVERNANCE_HAIRCUT",
                        "intensity": 0.0,
                        "label_zh": hc_label,
                        "reason_zh": str(special.get("note_zh") or hc_label),
                        "haircut_pct": hc_val,
                    }
                )
        pead_i = _safe_float(special.get("direct_pead_intensity"))
        if legacy_static_impulses and pead_i and abs(pead_i) > 1e-6:
            dshocks.append(
                {
                    "node_id": "COMPANY_EARNINGS_PEAD",
                    "intensity": pead_i,
                    "label_zh": "近期财报盈利拐点/下修漂移",
                    "reason_zh": str(special.get("note_zh") or "财报盈利超预期或下修传导"),
                    "haircut_pct": 0.0,
                }
            )
        gov_i = _safe_float(special.get("direct_gov_intensity"))
        if legacy_static_impulses and gov_i and abs(gov_i) > 1e-6:
            dshocks.append(
                {
                    "node_id": "COMPANY_GOVERNANCE_HAIRCUT",
                    "intensity": gov_i,
                    "label_zh": "公司治理常规关注",
                    "reason_zh": str(special.get("note_zh") or "公司治理核查关注"),
                    "haircut_pct": 0.0,
                }
            )

        # 1. A/H Parity Cross-Check for ALL 30 A/H pairs (H4: 11.1% hurdle when dividend tax cut enacted!)
        ah_parity_adj_pct = 0.0
        ah_hurdle_pct: float | None = None
        if ah_twin and ah_prem is not None:
            if dy_gross <= 0.05:
                ah_hurdle_pct = 10.0
            elif div_tax_cut:
                ah_hurdle_pct = 11.1
            elif tax_domicile == "RED_28%":
                ah_hurdle_pct = 39.0
            else:
                ah_hurdle_pct = 25.0

            if ah_prem < 0.0:
                # INVERTED A/H PAIR (H trades ABOVE A: 03750 -20.4%, 02359 -9.3%, 03968 -5.6%)
                ah_parity_adj_pct = round(max(-12.0, ah_prem * 0.45), 2)
                caveat_parts.append(f"A/H倒挂(H较A贵{abs(ah_prem):.1f}%)，施加比价拖累 {ah_parity_adj_pct:+.2f}%")
            elif ah_prem > ah_hurdle_pct:
                ah_parity_adj_pct = round(min(7.5, (ah_prem - ah_hurdle_pct) * 0.08), 2)
            else:
                ah_parity_adj_pct = round((ah_prem - ah_hurdle_pct) * 0.04, 2)

        # 2. Valuation Model Dispatch (REIT/SS DPU vs Loss-Making vs PB-Cycle/Metal vs Dual-Denominator)
        valuation_model = "dual_denominator_stock"
        dpu_hkd = _safe_float(rec.get("dpu_hkd"))
        dpu_hibor_spread: float | None = None
        stock_pe_out: float | None = pe_eff

        if special.get("dpu_valuation"):
            # STRICT INVARIANT: 00823.HK & 06823.HK valued via DPU-vs-HIBOR spread (NEVER PE!)
            valuation_model = "dpu_vs_hibor_spread"
            stock_pe_out = None
            pb_score = math.log(fair_pb / pb_est) * 14.0 if (pb_est and pb_est > 0 and fair_pb > 0) else 0.0
            if hibor_1m is not None:
                dpu_hibor_spread = round(dy_gross - hibor_1m, 2)
                fair_dpu_sp = float(special.get("fair_dpu_hibor_spread_pct") or 2.8)
                dpu_score = (dpu_hibor_spread - fair_dpu_sp) * 4.5
                base_m = round(max(-26.0, min(26.0, 0.70 * dpu_score + 0.30 * pb_score)), 2)
            else:
                dpu_hibor_spread = None
                base_m = round(max(-26.0, min(26.0, pb_score)), 2)
        elif eps_source == "loss_making":
            valuation_model = "loss_making_non_pe"
            stock_pe_out = None
            ue_bonus = float(special.get("ue_inflection_bonus_pct") or 0.0)
            base_m = round(max(-22.0, min(8.0, -5.5 + ue_bonus + 0.35 * sec_struct_base)), 2)
        elif method in ("pb_cycle", "pb_metal_gold", "prop_nav_dpu", "fin_cn_bank", "fin_hk_bank", "fin_pc_insurer", "fin_broker_pb"):
            # H3: Added `pb_metal_gold` (01378/02600/02899/03993) to PB-anchored valuation dispatch!
            valuation_model = "dual_pb_aftertax_dy"
            pb_score = math.log(fair_pb / pb_est) * 24.0 if (pb_est and pb_est > 0 and fair_pb > 0) else 0.0
            div_sp_cny = (dy_sb_net if dy_sb_net is not None else dy_gross * tau_off) - cgb10y
            m_cny = 0.55 * pb_score + 0.45 * ((div_sp_cny + buyback_yield * 0.7 - fair_dy_sp) * 3.8)
            pe_part = math.log(fair_pe / min(pe_eff, 80.0)) * 14.0 if (pe_eff and pe_eff > 0 and not special.get("distorted_pe_guard")) else pb_score
            m_usd = 0.60 * pb_score + 0.40 * pe_part + buyback_yield * 1.1
            base_m = round(max(-26.0, min(26.0, (1.0 - w_sb) * m_usd + w_sb * m_cny + ah_parity_adj_pct)), 2)
        else:
            # Dual-Denominator PE/FCF/After-Tax DY Anchor
            # H3: Generalized distorted_pe_guard covering 01024.HK, 01929.HK & 09992.HK (excludes 00006 recurring_eps_guard!)
            if special.get("distorted_pe_guard") and eps_source != "recurring_eps_guard":
                m_usd, m_cny = -1.5, -1.5
            elif special.get("transitional_pe_guard"):
                # 01801 (164x), 06160 (176x), 02015 (78x) -> dampened transitional multiple + sector anchor
                m_usd = max(-10.0, min(8.0, 0.55 * sec_struct_base - 2.0))
                m_cny = max(-10.0, min(8.0, 0.55 * sec_struct_base - 1.5))
            elif pe_eff and pe_eff > 0:
                eff_pe_cap = min(pe_eff, 120.0)
                pe_score = max(-22.0, min(20.0, math.log(fair_pe / eff_pe_cap) * 19.0))
                ey_stock = 100.0 / eff_pe_cap
                erp_usd_s = ey_stock - r_usd_eff
                erp_fair_usd = 100.0 / fair_pe - 4.20
                m_usd = 0.65 * pe_score + 0.35 * ((erp_usd_s - erp_fair_usd) * 3.2) + buyback_yield * 1.2
                div_cny_sp = (dy_sb_net if dy_sb_net is not None else dy_gross * tau_off) - cgb10y
                if method in ("soe_div_oil", "telco_aftertax_dy", "util_rab_yield"):
                    m_cny = 0.45 * pe_score + 0.55 * ((div_cny_sp - fair_dy_sp) * 4.2)
                else:
                    m_cny = 0.70 * pe_score + 0.30 * ((div_cny_sp + buyback_yield * 0.7 - fair_dy_sp) * 2.5)
            else:
                m_usd = 0.50 * sec_struct_base
                m_cny = 0.50 * sec_struct_base

            net_cash_opt = float(special.get("net_cash_option_pct") or 0.0)
            base_m = round(
                max(-26.0, min(26.0, (1.0 - w_sb) * m_usd + w_sb * m_cny + ah_parity_adj_pct + net_cash_opt)),
                2,
            )

        betas = get_hk_stock_betas(ticker, sector_zh)
        ah_parity_applied_in_base = bool(ah_twin and ah_prem is not None)
        if ah_parity_applied_in_base:
            # Eliminate A/H parity double-counting: stock-specific A/H parity vs tax-adjusted
            # hurdle is already priced into base_m via `ah_parity_adj_pct`, so omit redundant
            # market-wide `HK_AH_PARITY_MEAN_REVERSION` impulse propagation on the same stock.
            betas = {k: v for k, v in betas.items() if k != "HK_AH_PARITY_MEAN_REVERSION"}
        prop = propagate_hk_impulses(
            node_raw, betas, vol_only_intensities=vol_only, direct_shocks=dshocks, erp_duration_mult=1.10
        )
        raw_adj = base_m + prop["total_val_adj_pct"]
        adj_m = round(max(-35.0, min(35.0, raw_adj)), 2)

        # C1: Separate `gold_locked` (02899/06181/01929 hard-blocked) vs `gold_sensitive` (03993 guarded, new_buy_allowed=True)!
        is_gold_hard = bool(global_gold_locked and ticker in GOLD_HARD_LOCK_STOCKS)
        is_gold_sens = bool(global_gold_locked and ticker in GOLD_SENSITIVE_STOCKS)
        action_blocked = is_gold_hard
        if is_gold_hard:
            action_status = "红灯互斥锁定（零新仓）"
        elif is_gold_sens:
            action_status = f"{_mispricing_label(adj_m)}（含金矿敞口·黄金红灯警戒）"
        else:
            action_status = _mispricing_label(adj_m)

        bars = (kl_series.get(f"stk_{ticker}") or {}).get("bars") or []
        cone5 = _apply_factor_to_cone(
            risk_calculator(bars, horizon=5, min_train=45),
            horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only",
        )

        filings = disc_by_stock.get(ticker) or []
        ssot_rec = ssot_recs_by_ticker[ticker]
        ssot_paradigm = str(ssot_rec["valuation_paradigm"])
        ssot_eval = val_engine.evaluate_stock_valuation(
            ssot_rec,
            ssot_peers_by_paradigm.get(ssot_paradigm, [ssot_rec]),
            gold_locked=is_gold_hard,
            sovereign_10y_pct=obs_hk10y,
            hk_lers_proxy_10y_pct=ssot_hk_lers_proxy,
        )
        rows.append(
            {
                "ticker": ticker,
                "code": rec["code"],
                "name": name,
                "sector_zh": sector_zh,
                "method": method,
                "valuation_model": valuation_model,
                "ssot_paradigm": ssot_paradigm,
                "ssot_confidence": ssot_eval["confidence"],
                "ssot_paradigm_maturity": ssot_eval["paradigm_maturity"],
                "close": close_px,
                "valuation_price_day": rec.get("valuation_price_day"),
                "valuation_price_kind": rec.get("valuation_price_kind"),
                "risk_close": rec.get("risk_close"),
                "risk_close_day": rec.get("risk_close_day"),
                "chg_1d_pct": rec.get("chg_1d_pct"),
                "ret_5d_pct": rec.get("ret_5d_pct"),
                "ret_20d_pct": rec.get("ret_20d_pct"),
                "stock_pe": stock_pe_out,
                "pe_statutory": pe_stat,
                "eps_source": eps_source,
                "pb_est": pb_est,
                "dpu_hkd": dpu_hkd,
                "dpu_hibor_spread_pct": dpu_hibor_spread,
                "dy_gross_pct": dy_gross,
                "tax_domicile": tax_domicile,
                "southbound_eligible": southbound_eligible,
                "tau_sb": tau_sb,
                "tau_offshore": tau_off,
                "dy_sb_aftertax_pct": dy_sb_net,
                "requires_withholding_check": requires_withholding_check,
                "w_sb": w_sb,
                "ah_twin": ah_twin,
                "ah_premium_pct": ah_prem,
                "ah_hurdle_pct": ah_hurdle_pct,
                "ah_parity_adj_pct": ah_parity_adj_pct,
                "ah_parity_deduplicated": ah_parity_applied_in_base,
                "is_ah_inverted": bool(rec.get("is_ah_inverted")),
                "gold_locked": is_gold_hard,
                "gold_sensitive": is_gold_sens,
                "gold_hard_lock": is_gold_hard,
                "action_blocked": action_blocked,
                "new_buy_allowed": not action_blocked,
                "valuation_caveat_zh": "；".join(caveat_parts),
                "base_mispricing_pct": base_m,
                "base_status_zh": _mispricing_label(base_m),
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "governance_haircut_pct": prop["haircut_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_m,
                "is_clamped": abs(raw_adj) > 35.0,
                "action_status_zh": action_status,
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "disclosure_count": len(filings),
                "live_disclosures": [
                    {"title": f["title"], "category": f["category"], "date": f["date"], "node_id": f["node_id"]}
                    for f in filings
                ],
                "cone_5d": cone5,
                "top_drivers": prop["top_drivers"][:5],
            }
        )

    rows.sort(key=lambda r: r["adjusted_mispricing_pct"], reverse=True)
    return rows


# ---------------------------------------------------------------------------
# Layer E: Strictly Causal Walk-Forward Conformal Backtest (Stitched History)
# ---------------------------------------------------------------------------

def run_hk_causal_backtest(
    stitched_bars: dict[str, list[list[Any]]],
    driver_closes: dict[str, tuple[list[str], list[float]]],
    hk_fundamentals: dict[str, Any],
    *,
    horizon: int = 5,
    max_eval_bars: int = 520,
    targets: tuple[tuple[str, str, str], ...] = (
        ("HSI", "idx_hkHSI", "恒生指数"),
        ("HSTECH", "idx_hkHSTECH", "恒生科技"),
        ("HSCEI", "idx_hkHSCEI", "恒生国企"),
        ("HSCI", "idx_HSCI", "恒生综合"),
    ),
) -> dict[str, Any]:
    """Strictly causal walk-forward conformal backtest on stitched multi-year HK histories.

    Uses strictly `< as_of` causal lookups on 600d 1M HIBOR, 1,000d HKMA Aggregate Balance,
    503d HSAHP, VIX, SOX, US10Y, CN10Y, KS11, TWII, NSEI, and N225.
    Enforces strictly sorted quantiles (`p05 <= p10 <= ... <= p95`), identical live shrinkage
    (`LIVE_DRIFT_SHRINK_5D=0.0`, `LIVE_DRIFT_SHRINK_20D=0.35`, `LIVE_VOL_SHRINK=0.60`),
    maturity-queued ACI residuals, CRPS, 80%/90% coverage, and HH+HLN+Student-t(N_eff-1) DM test.
    """
    # Build causal date/value tables for rates & HKMA Aggregate Balance
    rs = hk_fundamentals.get("rate_series") or {}
    extra_drivers: dict[str, tuple[list[str], list[float]]] = {}
    for key_name, raw_pts in (
        ("hibor_1m", rs.get("hibor_fixing_1m") or []),
        ("us_10y", rs.get("us_10Y") or []),
        ("cn_10y", rs.get("cn_10Y") or []),
        ("hkma_bal", hk_fundamentals.get("hkma_agg_balance_history") or []),
    ):
        if raw_pts:
            extra_drivers[key_name] = equity_driver_history(raw_pts, 1)

    all_drivers = {
        key: equity_driver_history(zip(days, values), 1)
        for key, (days, values) in driver_closes.items()
        if len(days) == len(values)
    }
    all_drivers.update(extra_drivers)

    def _c_last(k: str, as_of: str) -> float | None:
        pair = all_drivers.get(k)
        if not pair:
            return None
        ds, vs = pair
        idx = bisect.bisect_left(ds, as_of) - 1
        return vs[idx] if 0 <= idx < len(vs) else None

    def _c_diff(k: str, as_of: str, lb: int) -> float | None:
        pair = all_drivers.get(k)
        if not pair:
            return None
        ds, vs = pair
        idx = bisect.bisect_left(ds, as_of) - 1
        return (vs[idx] - vs[idx - lb]) if (idx >= lb and idx < len(vs)) else None

    def _c_ret(k: str, as_of: str, lb: int) -> float | None:
        pair = all_drivers.get(k)
        if not pair:
            return None
        ds, vs = pair
        idx = bisect.bisect_left(ds, as_of) - 1
        if idx < lb or idx >= len(vs) or vs[idx - lb] <= 0 or vs[idx] <= 0:
            return None
        return (vs[idx] / vs[idx - lb] - 1.0) * 100.0

    def _causal_hk_nodes(as_of: str) -> dict[str, float]:
        nodes: dict[str, float] = {}
        # 1. HKMA Agg Balance valve (1,000d causal history!)
        bal = _c_last("hkma_bal", as_of)
        if bal is not None and bal < 600.0:
            nodes["HK_LERS_AGG_BAL_VALVE"] = min(1.2, (600.0 - bal) / 300.0 * 0.65)
        # 2. 1M HIBOR 5d spike (600d causal history!)
        hib_5d = _c_diff("hibor_1m", as_of, 5)
        if hib_5d is not None and abs(hib_5d) >= 0.15:
            nodes["HK_HIBOR_SOFR_CARRY"] = max(-0.8, min(0.9, hib_5d / 0.60))
        # 3. HSAHP parity stretch (503d causal history!)
        ah = _c_last("idx_HSAHP", as_of)
        if ah is not None:
            nodes["HK_AH_PARITY_MEAN_REVERSION"] = max(-0.9, min(0.9, (ah - 130.0) / 10.0))
        # 4. US10Y & CN10Y
        us10_d, us10_l = _c_diff("us_10y", as_of, 20), _c_last("us_10y", as_of)
        if us10_d is not None and us10_l is not None:
            nodes["US_REAL_RATE_SHOCK"] = max(-1.1, min(1.1, 0.35 * (us10_l - 4.1) / 0.9 + 0.65 * us10_d / 0.35))
        cn10_l = _c_last("cn_10y", as_of)
        if cn10_l is not None and cn10_l <= 1.85:
            nodes["HK_CN_SOE_DIVIDEND_ANCHOR"] = min(0.9, (2.05 - cn10_l) / 0.50)
        # 5. Global risk / EM rotation / SOX
        vix_l = _c_last("idx_VIX", as_of)
        if vix_l is not None and vix_l >= 20.0:
            nodes["US_PRIVATE_CREDIT_HY_STRESS"] = min(1.0, (vix_l - 18.0) / 14.0)
        sox_20 = _c_ret("idx_SOX", as_of, 20)
        if sox_20 is not None:
            nodes["TW_TECH_SUPPLY_CHAIN"] = max(-0.8, min(0.8, sox_20 / 11.0))
        # L3: Average all 4 EM peers (KS11, NSEI, N225, TWII) matching live engine!
        hsi_20 = _c_ret("idx_hkHSI", as_of, 20)
        em_peers = [
            _c_ret(pk, as_of, 20)
            for pk in ("idx_KS11", "idx_NSEI", "idx_N225", "idx_TWII")
        ]
        valid_em = [p for p in em_peers if p is not None]
        if hsi_20 is not None and valid_em:
            em_rel = hsi_20 - (sum(valid_em) / len(valid_em))
            if abs(em_rel) >= 2.0:
                nodes["HK_FOREIGN_LO_HF_EM_ROTATION"] = max(-0.8, min(0.8, em_rel / 9.0))
        return nodes

    out_targets: list[dict[str, Any]] = []
    all_sorted_ok = True

    for code, kid, name in targets:
        raw_bars = stitched_bars.get(kid) or []
        clean = [
            (str(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]))
            for b in raw_bars[-max_eval_bars:]
            if isinstance(b, list) and len(b) >= 5 and all(isinstance(b[j], (int, float)) and b[j] > 0 for j in range(1, 5))
        ]
        if len(clean) < 120:
            continue

        betas = get_hk_index_betas(code)
        rv, _ = risk_cones.rogers_satchell_daily_var(clean)

        crps_p: list[float] = []
        crps_f: list[float] = []
        cov80_p, cov80_f, cov90_p, cov90_f = 0, 0, 0, 0

        pending_p: list[tuple[int, float, bool]] = []
        pending_f: list[tuple[int, float, bool]] = []
        settled_p: list[float] = []
        settled_f: list[float] = []
        aci_p, aci_f = 1.0, 1.0
        eta = 0.045

        for t in range(60, len(clean) - horizon):
            # M4: Update ACI using actual realized hit80 on the final skewed forecast cone!
            still_p = []
            for s_idx, zv, hit80 in pending_p:
                if s_idx <= t:
                    settled_p.append(zv)
                    miss = 0.0 if hit80 else 1.0
                    aci_p = max(0.65, min(1.85, aci_p * math.exp(eta * (miss - 0.20))))
                else:
                    still_p.append((s_idx, zv, hit80))
            pending_p = still_p

            still_f = []
            for s_idx, zv, hit80 in pending_f:
                if s_idx <= t:
                    settled_f.append(zv)
                    miss = 0.0 if hit80 else 1.0
                    aci_f = max(0.65, min(1.85, aci_f * math.exp(eta * (miss - 0.20))))
                else:
                    still_f.append((s_idx, zv, hit80))
            pending_f = still_f

            # Strictly causal HAR variance ending at bar t (`rv[t-20:t]`)
            v5 = sum(rv[t - 5 : t]) / 5.0
            v20 = sum(rv[t - 20 : t]) / 20.0
            v_har = 0.45 * v5 + 0.55 * v20
            sig_base = max(0.6, math.sqrt(max(1e-8, v_har) * horizon) * 100.0)

            qz_p, _ = risk_cones._blended_conformal_quantiles(sorted(settled_p[-100:]), horizon=horizon, aci_scale=aci_p)
            q_ret_p = {q: qz_p[q] * sig_base for q in risk_cones.QUANTILE_LEVELS}

            as_of = clean[t][0]
            prop = propagate_hk_impulses(_causal_hk_nodes(as_of), betas)
            eff_drift = 0.0 if horizon <= 5 else prop["drift_20d_pct"] * LIVE_DRIFT_SHRINK_20D
            eff_vol = 1.0 + (prop["vol_multiplier"] - 1.0) * LIVE_VOL_SHRINK
            eff_skew = prop["tail_skew"] * LIVE_VOL_SHRINK
            lo_sc = max(0.75, min(1.85, eff_vol * (1.0 - 0.55 * eff_skew)))
            hi_sc = max(0.75, min(1.75, eff_vol * (1.0 + 0.40 * eff_skew)))

            qz_f, _ = risk_cones._blended_conformal_quantiles(sorted(settled_f[-100:]), horizon=horizon, aci_scale=aci_f)
            q_ret_f: dict[float, float] = {}
            prev_val = -1e18
            for q in risk_cones.QUANTILE_LEVELS:
                raw_z = qz_f[q]
                val = eff_drift + raw_z * sig_base * (lo_sc if raw_z < 0 else hi_sc)
                if val < prev_val:
                    val = prev_val
                q_ret_f[q] = val
                prev_val = val

            # Verify quantile monotonicity invariant
            p_vals = [q_ret_p[q] for q in risk_cones.QUANTILE_LEVELS]
            f_vals = [q_ret_f[q] for q in risk_cones.QUANTILE_LEVELS]
            if any(p_vals[i] > p_vals[i + 1] + 1e-12 for i in range(len(p_vals) - 1)) or any(
                f_vals[i] > f_vals[i + 1] + 1e-12 for i in range(len(f_vals) - 1)
            ):
                all_sorted_ok = False

            y_real = (clean[t + horizon][4] / clean[t][4] - 1.0) * 100.0
            hit80_p_now = bool(q_ret_p[0.10] <= y_real <= q_ret_p[0.90])
            hit80_f_now = bool(q_ret_f[0.10] <= y_real <= q_ret_f[0.90])
            if t >= 95:
                crps_p.append(scoring.crps_from_quantiles(y_real, q_ret_p))
                crps_f.append(scoring.crps_from_quantiles(y_real, q_ret_f))
                if hit80_p_now:
                    cov80_p += 1
                if hit80_f_now:
                    cov80_f += 1
                if q_ret_p[0.05] <= y_real <= q_ret_p[0.95]:
                    cov90_p += 1
                if q_ret_f[0.05] <= y_real <= q_ret_f[0.95]:
                    cov90_f += 1

            pending_p.append((t + horizon, y_real / sig_base, hit80_p_now))
            eff_sig_f = max(0.4, sig_base * eff_vol)
            pending_f.append((t + horizon, (y_real - eff_drift) / eff_sig_f, hit80_f_now))

        n_obs = len(crps_p)
        if n_obs < 25:
            continue
        eff_blocks = round(n_obs / max(1.0, float(horizon)), 1)
        mean_p = sum(crps_p) / n_obs
        mean_f = sum(crps_f) / n_obs
        skill_pct = ((mean_p - mean_f) / mean_p * 100.0) if mean_p > 0 else 0.0

        dm = scoring.diebold_mariano(crps_f, crps_p, horizon=horizon)
        suppressed = bool(dm["significance_suppressed"])
        n_eff = int(dm["non_overlapping_eval_blocks"])
        dm_t_out: float | None = None if suppressed else round(float(dm["dm_t_stat"]), 2)
        dm_p_out: float | None = None if suppressed else round(float(dm["p_value"]), 4)

        if suppressed:
            verdict = "样本独立区块不足（N_eff < 12，暂抑显著性仅作参考）"
        elif skill_pct > 0:
            verdict = "本历史区间量化因子分位误差较低，前瞻优势待验证"
        else:
            verdict = "纯价格自适应基线占优（维持保守低权重融合）"

        out_targets.append(
            {
                "code": code,
                "name": name,
                "horizon": horizon,
                "n_obs": n_obs,
                "effective_blocks": eff_blocks,
                "n_eff": n_eff,
                "crps_price_only": round(mean_p, 4),
                "crps_factor_adjusted": round(mean_f, 4),
                "crps_skill_vs_price_pct": round(skill_pct, 2),
                "cov80_price_only_pct": round(100.0 * cov80_p / n_obs, 1),
                "cov80_factor_adjusted_pct": round(100.0 * cov80_f / n_obs, 1),
                "cov90_price_only_pct": round(100.0 * cov90_p / n_obs, 1),
                "cov90_factor_adjusted_pct": round(100.0 * cov90_f / n_obs, 1),
                "dm_t_stat_hln": dm_t_out,
                "dm_p_value_hln": dm_p_out,
                "dm_df": int(dm["df"]),
                "dm_method": "HH+HLN+Student-t",
                "dm_variance_estimator": str(dm["variance_method"]),
                "dm_significance_suppressed": suppressed,
                "dm_suppression_reason": dm["suppression_reason"],
                "verdict_zh": verdict,
            }
        )

    mean_cov80 = round(sum(t["cov80_factor_adjusted_pct"] for t in out_targets) / len(out_targets), 1) if out_targets else None
    mean_cov90 = round(sum(t["cov90_factor_adjusted_pct"] for t in out_targets) / len(out_targets), 1) if out_targets else None
    return {
        "horizon": horizon,
        "news_history_used": False,
        "methodology_zh": (
            "港股价格和跨市场量化因子回测，未含逐日封存新闻，无法证明实盘新闻层有预测增量。"
            "历史数据按观察日截断，逐日首发版本及可用时刻未完全核证。"
        ),
        "quantiles_strictly_sorted": all_sorted_ok,
        "mean_cov80_pct": mean_cov80,
        "mean_cov90_pct": mean_cov90,
        "targets": out_targets,
    }


# ---------------------------------------------------------------------------
# Main Entry Point: evaluate_hk_panoramic
# ---------------------------------------------------------------------------

def evaluate_hk_panoramic(
    repo_root: Path,
    include_backtest: bool = True,
    include_live_fetch: bool = False,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    dividend_tax_cut_override: bool | None = None,
) -> dict[str, Any]:
    """Run the complete 5-layer Hong Kong Equities & Cross-Border HK ETFs valuation & prediction engine."""
    if as_of_override is None:
        return _evaluate_hk_panoramic(repo_root, include_backtest, include_live_fetch, extra_news=extra_news,
                                      dividend_tax_cut_override=dividend_tax_cut_override)
    if include_live_fetch or extra_news is not None or dividend_tax_cut_override is not None:
        raise ValueError("港股历史回放仅接受已封存的模型输入")
    if "." in (__package__ or ""):
        from ..hk_panoramic_replay import frozen_view
    else:  # pragma: no cover - script-dir top-level import
        from hk_panoramic_replay import frozen_view
    with frozen_view(Path(repo_root), as_of_override) as (view, receipt):
        result = _evaluate_hk_panoramic(view, include_backtest, False, as_of_override=receipt["model_cutoff_cst"],
                                        legacy_direction_replay=True, legacy_fundamentals=receipt["legacy_fundamentals"])
        return {**result, "replay_evidence": receipt}


def _evaluate_hk_panoramic(
    repo_root: Path, include_backtest: bool, include_live_fetch: bool, *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    dividend_tax_cut_override: bool | None = None,
    legacy_direction_replay: bool = False,
    legacy_fundamentals: bool = False,
) -> dict[str, Any]:
    repo = Path(repo_root).resolve()
    state_dir = repo / "equity/state"

    hk_fundamentals = load_hk_fundamentals_offline(repo, dividend_tax_cut_override=dividend_tax_cut_override,
                                                 legacy_fundamentals=legacy_fundamentals)
    causal_state = _build_hk_causal_state(
        repo,
        extra_news=extra_news,
        as_of_override=as_of_override,
        hk_fundamentals=hk_fundamentals,
        legacy_direction_replay=legacy_direction_replay,
    )

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    core_klines, stocks_hk_kl, etf_off, etf_cb = (
        load_equity_model_shard(repo, filename, market_state.get("as_of_cst"), market_state.get("calendar_overrides"))
        for filename in ("core.json", "stocks_hk.json", "etfs_offshore.json", "etfs_crossborder.json")
    )

    etf_klines_series: dict[str, Any] = {}
    etf_klines_series.update(etf_off.get("series") or {})
    etf_klines_series.update(etf_cb.get("series") or {})

    # Optional zero-key live refresh (NEVER called when include_live_fetch=False!)
    live_bundle: dict[str, Any] | None = None
    if include_live_fetch:
        tickers = sorted((hk_fundamentals.get("stocks") or {}).keys())
        yymmdd = str(causal_state.get("as_of_date") or "").replace("-", "")[2:]
        live_bundle = fetch_hk_live_bundle(tickers, yymmdd=yymmdd if len(yymmdd) == 6 else None)

    stitched_bars, driver_closes = _load_stitched_hk_histories(
        state_dir, core_klines, market_state["as_of_cst"], market_state.get("calendar_overrides"),
    )

    # Layer B first so bottom-up 12 Hang Seng sector anchors feed Layers A, C, and D
    cash_risk = risk_cones.cash_risk_calculator(
        _safe_walkforward_cone, "hk-stock", None if legacy_fundamentals else market_state["as_of_cst"],
        market_state.get("calendar_overrides"), MAX_CONE_BARS,
    )
    sectors_eval = _evaluate_12_hk_sectors(
        causal_state, hk_fundamentals, stocks_hk_klines=stocks_hk_kl, risk_calculator=cash_risk
    )
    sectors_by_name = {r["sector_zh"]: r for r in sectors_eval}

    # Layer A: All 5 HK Indices
    indices_eval = _evaluate_5_hk_indices(
        causal_state, market_state, stitched_bars, sectors_by_name, repo_root=repo, risk_calculator=cash_risk
    )
    indices_by_code = {r["code"]: r for r in indices_eval}

    # Layer C: All 35 HK ETFs
    etfs_eval = _evaluate_35_hk_etfs(causal_state, indices_by_code, sectors_by_name, etf_klines_series)

    # Layer D: All 75 HK Core Stocks
    financial_releases = read_releases(repo)
    stocks_eval = _evaluate_75_hk_stocks(
        causal_state, hk_fundamentals, stocks_hk_kl, sectors_by_name,
        legacy_static_impulses=legacy_direction_replay and financial_releases is None,
        risk_calculator=cash_risk,
    )
    financial_coverage = None
    price_coverage = None
    if financial_releases is not None:
        stock_series = stocks_hk_kl["series"]
        def stock_bars(row):
            return stock_series.get(f"stk_{row['ticker']}", {}).get("bars", [])

        def _apply_live_cone(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
            return _apply_factor_to_cone(*args, direction_mode="vol_only", **kwargs)

        add_price_windows(stocks_eval, stock_bars, cash_risk, _apply_live_cone, horizons=(20,))
        weights = {row["code"]: _index_weight_snapshot(row["code"], causal_state["as_of_cst"], repo_root=repo)[0]
                   for row in indices_eval if row["code"] in HK_INDEX_SECTOR_WEIGHTS}
        financial_coverage = add_equity_assessments(
            financial_releases, "hk-stock", causal_state["as_of_cst"], market_state.get("calendar_overrides"),
            json.loads((state_dir / "policy_calendar.json").read_bytes()),
            stocks_eval, sectors_eval, indices_eval, weights, evidence_root=repo,
        )
        sector_series = hk_fundamentals.get("sector_series") or {}
        price_coverage = add_equity_price_freshness(
            financial_releases, "hk-stock", causal_state["as_of_cst"], market_state.get("calendar_overrides"),
            (("indices", indices_eval, lambda row: stitched_bars.get(row["kline_id"], [])),
             ("sectors", sectors_eval, lambda row: sector_series.get(row["code"], [])),
             ("stocks", stocks_eval, stock_bars)),
        )

    # Layer E: Strictly Causal Walk-Forward Conformal Backtest
    backtest_out: dict[str, Any] | None = None
    if include_backtest:
        bt_5d = run_hk_causal_backtest(stitched_bars, driver_closes, hk_fundamentals, horizon=5)
        bt_20d = run_hk_causal_backtest(stitched_bars, driver_closes, hk_fundamentals, horizon=20)
        backtest_out = {
            "horizon_5d": bt_5d,
            "horizon_20d": bt_20d,
            "5d_cov80": bt_5d["mean_cov80_pct"],
            "5d_cov90": bt_5d["mean_cov90_pct"],
            "20d_cov80": bt_20d["mean_cov80_pct"],
            "20d_cov90": bt_20d["mean_cov90_pct"],
            "quantiles_strictly_sorted": bool(bt_5d["quantiles_strictly_sorted"] and bt_20d["quantiles_strictly_sorted"]),
        }

    gold_path = repo / "gold/data_snapshot.json"
    gold_for_axes: dict[str, Any] = {}
    if gold_path.is_file():
        try:
            gold_doc = json.loads(gold_path.read_text(encoding="utf-8"))
            if isinstance(gold_doc, dict):
                gold_for_axes = gold_doc
        except (OSError, ValueError):
            gold_for_axes = {}

    bt20_targets = ((backtest_out or {}).get("horizon_20d") or {}).get("targets") or []
    bt20_ref = next((t for t in bt20_targets if t.get("code") == "HSI"), bt20_targets[0] if bt20_targets else None)
    governance = regime_axes.build_track_governance_block(
        bt20_ref,
        market_type="hk_southbound",
        m_family=max(1, len(bt20_targets)),
        repo_root=repo,
        market_state=market_state,
        gold_snapshot=gold_for_axes,
        core_klines=core_klines,
        etfs_offshore_klines=etf_off,
        allow_disk_reads=(as_of_override is None),
    )

    return {
        "schema_version": 2,
        "market": "hk_stock",
        "edition_id": causal_state["edition_id"],
        "as_of_date": causal_state["as_of_date"],
        "as_of_cst": causal_state["as_of_cst"],
        "quote_shards": {name: doc["input_evidence"] for name, doc in (
            ("core", core_klines), ("stocks_hk", stocks_hk_kl), ("etfs_offshore", etf_off), ("etfs_crossborder", etf_cb),
        )},
        "gold_locked": causal_state["gold_locked"],
        **governance,
        "delisted_guard": causal_state["delisted_guard"],
        "coverage": {
            "hk_indices": len(indices_eval),
            "hang_seng_sectors": len(sectors_eval),
            "hk_etfs": len(etfs_eval),
            "hk_etfs_by_channel": {
                "离岸港交所": sum(1 for e in etfs_eval if e["channel"] == "离岸港交所"),
                "境内非QDII港股通": sum(1 for e in etfs_eval if e["channel"] == "境内非QDII港股通"),
                "境内QDII": sum(1 for e in etfs_eval if e["channel"] == "境内QDII"),
            },
            "hk_stocks": len(stocks_eval),
            "hk_bespoke_factor_nodes": len(HK_FACTOR_NODES),
            "hk_total_factor_nodes": len(HK_ALL_NODES),
            "active_nodes": len(causal_state["active_nodes"]),
            "disclosures_stocks_parsed": causal_state["disclosures"]["stocks_with_filings"],
            "disclosures_docs_parsed": causal_state["disclosures"]["documents_parsed"],
            "ah_pairs_covered": sum(1 for s in stocks_eval if s["ah_twin"]),
        },
        "quant_metrics": causal_state["quant_metrics"],
        **({"financial_evidence_coverage": financial_coverage} if financial_coverage is not None else {}),
        **({"price_evidence_coverage": price_coverage} if price_coverage is not None else {}),
        "active_factor_radar": causal_state["active_nodes"],
        "disclosures": causal_state["disclosures"],
        "indices": indices_eval,
        "sectors": sectors_eval,
        "etfs": etfs_eval,
        "stocks": stocks_eval,
        "backtest": backtest_out,
        "live_fetch": live_bundle,
    }


__all__ = [
    "LIVE_DRIFT_SHRINK",
    "LIVE_DRIFT_SHRINK_5D",
    "LIVE_DRIFT_SHRINK_20D",
    "LIVE_VOL_SHRINK",
    "evaluate_hk_panoramic",
    "run_hk_causal_backtest",
]

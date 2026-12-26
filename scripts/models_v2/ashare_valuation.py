"""4-Layer A-Share Real-Time Valuation & Factor-Adjusted Prediction Engine.

Quantitatively connects ALL 6 concentric rings of global/regional spillovers, macro/micro
liquidity, news/calendar events, sector crowding, and company exchange disclosures to:
  Layer A: ALL 12 A-Share Priority Indices (constituent-weighted real valuation with style
           selection factors + exact 3-leg base/liquidity/news bridge + live conformal 5d/20d cones)
  Layer B: ALL 31 Shenwan Level-1 Industries (multi-cycle structural valuation anchors + 278d
           relative position + live crowding + cross-market spillover impacts)
  Layer C: ALL 116 Onshore ETFs (all 6 asset classes: A-share equity, duration-differentiated
           fixed income, cash MMF, IG vs all-market convertible bonds, differentiated commodities
           [soymeal/metals/energy/silver], gold [strict red-light lock + miner leverage],
           style-differentiated HK/US/JP/EU/Saudi/India/China-Korea QDII ETFs)
  Layer D: ALL 76 A-Share Core Stocks (honoring industry-adaptive valuation methods anchored to
           official Shenwan L1 benchmarks + sub-sector Insurer vs Broker splits + CNINFO/dossier
           PE & safety-anchor fallbacks + extreme-PE bubble/loss-making guards + exchange filings)
  Layer E: Strictly Causal Walk-Forward Conformal Backtest (exact same GJR-HAR+ACI conformal
           engine & calibrated shrinkage `DRIFT_SHRINK=0.35, VOL_SHRINK=0.60` for BOTH live and
           historical evaluation, scored by quantile CRPS, 80% coverage & HLN-adjusted DM test)

Zero third-party runtime dependencies; strictly read-only on repository SSOT files.
"""

from __future__ import annotations

import bisect
import json
import math
from pathlib import Path
import re
from typing import Any

from . import regime_axes, risk_cones, scoring
from .equity_financial_evidence import add_equity_assessments, add_equity_price_freshness, add_price_windows, read_releases
from .factor_graph import (
    A_SHARE_INDICES,
    FACTOR_NODES,
    SHENWAN_L1,
    get_stock_node_beta,
    propagate_node_impulses,
)
from .news_liquidity_engine import (
    build_active_causal_state, equity_driver_history, get_latest_shenwan_vintage, load_equity_model_shard,
)
if "." in __package__:
    from ..equity_stock_challenger import reviewed_valuation_assessments
    from ..gir_core.events import cutoff_time
    from ..gir_core.gold_authorization import ASHARE_GOLD_LOCKED_STOCKS
    from ..valuation import engine as val_engine
else:
    from equity_stock_challenger import reviewed_valuation_assessments
    from gir_core.events import cutoff_time
    from gir_core.gold_authorization import ASHARE_GOLD_LOCKED_STOCKS
    from valuation import engine as val_engine

# Unified calibrated shrinkage shared identically between LIVE cones and CAUSAL backtest (fixes H1!)
# Zero-5d-Fake-Alpha invariant: 5-day cones clamp directional factor drift strictly to 0.0 (pure risk/tail cone).
LIVE_DRIFT_SHRINK_5D: float = 0.0
LIVE_DRIFT_SHRINK_20D: float = 0.35
LIVE_DRIFT_SHRINK: float = LIVE_DRIFT_SHRINK_20D
LIVE_VOL_SHRINK: float = 0.60
MAX_CONE_BARS: int = 1000  # Supports Tier 1 Log-HAR-EWMA + DtACI (N >= 500, O(T p^2) fast path)


def splice_long_history_klines(
    repo: Path,
    core_klines: dict[str, Any],
    *,
    cutoff_iso: str | None = None,
    max_bars: int = MAX_CONE_BARS,
) -> dict[str, Any]:
    """Safely splice older PIT-compliant daily close bars ahead of short `core.json` series.

    Reads repository `equity/state/market_challenger.json` + `market_challenger_inputs/*.json`
    (if present) strictly read-only, prepending ONLY dates strictly earlier than the first bar
    in `core.json` AND strictly `<= cutoff_date` (zero look-ahead, never overwrites live OHLC).
    """
    if not isinstance(core_klines, dict):
        return core_klines
    raw_series = core_klines.get("series")
    if not isinstance(raw_series, dict) or not raw_series:
        return core_klines

    mc_path = Path(repo) / "equity/state/market_challenger.json"
    inputs_dir = Path(repo) / "equity/state/market_challenger_inputs"
    if not mc_path.is_file() or not inputs_dir.is_dir():
        return core_klines
    try:
        mc_doc = json.loads(mc_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return core_klines
    input_parts = mc_doc.get("input_parts") if isinstance(mc_doc, dict) else None
    if not isinstance(input_parts, dict):
        return core_klines

    cutoff_day: str | None = None
    if isinstance(cutoff_iso, str) and len(cutoff_iso.strip()) >= 10:
        cutoff_day = cutoff_iso.strip()[:10]
    cutoff_year = int(cutoff_day[:4]) if (cutoff_day and cutoff_day[:4].isdigit()) else None

    target_keys = [k for k in raw_series if isinstance(raw_series.get(k), dict)]
    if not target_keys:
        return core_klines

    # Check if any core series actually needs deeper history
    needs_splice = {
        k for k in target_keys
        if isinstance((raw_series[k] or {}).get("bars"), list)
        and 0 < len((raw_series[k] or {}).get("bars")) < max_bars
    }
    if not needs_splice:
        return core_klines

    hist_by_key: dict[str, dict[str, float]] = {k: {} for k in needs_splice}
    year_keys = sorted(
        (int(y), str(sha))
        for y, sha in input_parts.items()
        if str(y).isdigit() and isinstance(sha, str) and len(sha) == 64
    )
    for yr, sha in year_keys:
        if cutoff_year is not None and yr > cutoff_year:
            continue
        shard = inputs_dir / f"{sha}.json"
        if not shard.is_file():
            continue
        try:
            part = json.loads(shard.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        targets = part.get("targets") if isinstance(part, dict) else None
        if not isinstance(targets, dict):
            continue
        for k in needs_splice:
            rows = targets.get(k)
            if not isinstance(rows, list):
                continue
            bucket = hist_by_key[k]
            for row in rows:
                if not (isinstance(row, list) and len(row) >= 2):
                    continue
                d_str = str(row[0])[:10]
                if len(d_str) != 10 or (cutoff_day is not None and d_str > cutoff_day):
                    continue
                try:
                    c_val = float(row[1])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(c_val) and c_val > 0.0:
                    bucket[d_str] = c_val

    new_series: dict[str, Any] = {}
    any_spliced = False
    for k, entry in raw_series.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("bars"), list):
            new_series[k] = entry
            continue
        raw_bars = list(entry["bars"])
        if cutoff_day is not None:
            core_bars = [b for b in raw_bars if isinstance(b, list) and b and str(b[0])[:10] <= cutoff_day]
        else:
            core_bars = raw_bars
        truncated = len(core_bars) != len(raw_bars)
        if k not in needs_splice or not hist_by_key.get(k):
            if truncated:
                new_series[k] = {**entry, "bars": core_bars}
                any_spliced = True
            else:
                new_series[k] = entry
            continue
        first_core_day = str(core_bars[0][0])[:10] if core_bars else "9999-12-31"
        prefix_days = sorted(d for d in hist_by_key[k] if d < first_core_day)
        if not prefix_days:
            if truncated:
                new_series[k] = {**entry, "bars": core_bars}
                any_spliced = True
            else:
                new_series[k] = entry
            continue
        need = max(0, max_bars - len(core_bars))
        if need <= 0:
            if truncated:
                new_series[k] = {**entry, "bars": core_bars}
                any_spliced = True
            else:
                new_series[k] = entry
            continue
        chosen_days = prefix_days[-need:]
        prefix_bars = [[d, hist_by_key[k][d], hist_by_key[k][d], hist_by_key[k][d], hist_by_key[k][d]] for d in chosen_days]
        new_series[k] = {
            **entry,
            "bars": prefix_bars + core_bars,
            "spliced_history_prefix_count": len(prefix_bars),
            "core_first_date": first_core_day,
        }
        any_spliced = True

    if not any_spliced:
        return core_klines
    return {**core_klines, "series": new_series}

# Shenwan Level-1 sector weights for the 12 A-share indices (each sums to 1.00)
INDEX_SECTOR_WEIGHTS: dict[str, dict[str, float]] = {
    "000001": {"银行": 0.20, "非银金融": 0.09, "电子": 0.09, "石油石化": 0.08, "食品饮料": 0.08, "公用事业": 0.07, "煤炭": 0.05, "医药生物": 0.06, "电力设备": 0.06, "通信": 0.05, "建筑装饰": 0.05, "有色金属": 0.06, "机械设备": 0.06},
    "000300": {"银行": 0.14, "非银金融": 0.11, "电子": 0.12, "食品饮料": 0.10, "电力设备": 0.09, "医药生物": 0.07, "家用电器": 0.05, "汽车": 0.05, "公用事业": 0.05, "通信": 0.05, "有色金属": 0.05, "石油石化": 0.04, "机械设备": 0.04, "计算机": 0.04},
    "399001": {"电子": 0.21, "电力设备": 0.15, "医药生物": 0.09, "计算机": 0.08, "家用电器": 0.07, "汽车": 0.07, "通信": 0.07, "机械设备": 0.08, "食品饮料": 0.06, "有色金属": 0.06, "基础化工": 0.06},
    "000510": {"电子": 0.12, "电力设备": 0.10, "银行": 0.09, "医药生物": 0.08, "非银金融": 0.08, "食品饮料": 0.07, "有色金属": 0.06, "机械设备": 0.07, "计算机": 0.06, "汽车": 0.06, "通信": 0.06, "公用事业": 0.05, "基础化工": 0.05, "国防军工": 0.05},
    "000016": {"银行": 0.22, "非银金融": 0.16, "食品饮料": 0.16, "石油石化": 0.08, "电子": 0.09, "公用事业": 0.08, "通信": 0.06, "煤炭": 0.05, "有色金属": 0.05, "医药生物": 0.05},
    "399006": {"电力设备": 0.30, "电子": 0.16, "医药生物": 0.14, "通信": 0.14, "非银金融": 0.08, "计算机": 0.08, "机械设备": 0.05, "农林牧渔": 0.05},
    "000688": {"电子": 0.56, "医药生物": 0.13, "计算机": 0.11, "电力设备": 0.10, "机械设备": 0.06, "国防军工": 0.04},
    "000905": {"电子": 0.14, "医药生物": 0.10, "非银金融": 0.08, "计算机": 0.09, "有色金属": 0.09, "机械设备": 0.09, "基础化工": 0.08, "电力设备": 0.08, "国防军工": 0.07, "通信": 0.06, "汽车": 0.06, "公用事业": 0.06},
    "000852": {"电子": 0.15, "机械设备": 0.13, "医药生物": 0.11, "计算机": 0.12, "基础化工": 0.09, "电力设备": 0.08, "有色金属": 0.07, "国防军工": 0.07, "汽车": 0.06, "通信": 0.06, "传媒": 0.06},
    "000922": {"银行": 0.24, "煤炭": 0.18, "交通运输": 0.14, "石油石化": 0.12, "公用事业": 0.10, "钢铁": 0.07, "家用电器": 0.06, "基础化工": 0.05, "通信": 0.04},
    "899050": {"机械设备": 0.24, "电子": 0.18, "电力设备": 0.14, "计算机": 0.14, "医药生物": 0.12, "基础化工": 0.10, "汽车": 0.08},
    "000832": {"银行": 0.22, "电力设备": 0.14, "基础化工": 0.12, "电子": 0.12, "交通运输": 0.10, "公用事业": 0.10, "医药生物": 0.10, "机械设备": 0.10},
}

# Constituent style-selection multipliers relative to broad Shenwan L1 sector averages (fixes H4!)
# (e.g., CSI Dividend screens for top-yield constituents -> ~0.62x sector PE & ~1.55x sector DP;
# STAR50 / BSE50 screen for earlier-stage hard-tech growth -> ~1.55x / ~1.35x broad sector PE)
INDEX_STYLE_PE_MULT: dict[str, float] = {
    "000922": 0.62,
    "000016": 0.88,
    "000688": 1.55,
    "899050": 1.35,
    "399006": 1.15,
}
INDEX_STYLE_DP_MULT: dict[str, float] = {
    "000922": 1.55,
    "000016": 1.15,
    "000688": 0.55,
    "899050": 0.65,
}

INDEX_FAIR_ERP_PCT: dict[str, float] = {
    "000001": 5.5,
    "000300": 5.2,
    "399001": 3.4,
    "000510": 4.6,
    "000016": 6.2,
    "399006": 2.2,
    "000688": 1.2,
    "000905": 3.2,
    "000852": 2.4,
    "000922": 8.0,
    "899050": 1.8,
    "000832": 3.5,
}

# Industry-adaptive valuation method & multi-cycle structural fair anchors (fair_pe, fair_pb, fair_div_spread_pct)
# Anchors prevent short 278-day bubble windows from calling PE=40.5/PB=4.63 Electronics "+16.6% cheap"!
SECTOR_VALUATION_SPEC: dict[str, tuple[str, str, float, float, float]] = {
    "银行": ("pb_div", "PB-ROE与股息率-10Y国债利差", 6.5, 0.72, 2.2),
    "非银金融": ("pb_pe", "PB历史分位与股息率弹性", 15.0, 1.45, 1.0),
    "公用事业": ("div_pb", "类债股息率-10Y国债利差与PB分位", 19.0, 1.65, 1.4),
    "煤炭": ("div_pb", "高股息利差与周期PB分位", 11.0, 1.35, 2.5),
    "石油石化": ("div_pb", "现金分红利差与周期PB分位", 13.0, 1.25, 1.8),
    "交通运输": ("div_pb", "现金流股息与PB历史分位", 16.0, 1.45, 1.4),
    "通信": ("pe_div", "PE与运营/算力双锚", 24.0, 2.40, 1.0),
    "有色金属": ("pb_cycle", "周期调整PB与资源供给锚", 18.0, 2.15, 0.8),
    "钢铁": ("pb_cycle", "周期PB与反内卷出清锚", 18.0, 0.95, 1.0),
    "基础化工": ("pb_cycle", "周期PB与化工价差锚", 20.0, 1.95, 0.8),
    "建筑材料": ("pb_cycle", "周期PB与地产基建锚", 18.0, 1.45, 0.8),
    "建筑装饰": ("pb_cycle", "低PB破净修复与化债清欠锚", 11.0, 0.85, 1.2),
    "房地产": ("pb_cycle", "周期PB与资产重估锚", 14.0, 0.90, 0.5),
    "农林牧渔": ("pb_cycle", "周期PB与能繁母猪生物周期", 25.0, 2.50, 0.4),
    "环保": ("pb_pe", "PB/PE双锚与地方清欠现金流", 20.0, 1.55, 0.8),
    "食品饮料": ("pe_div", "PE历史与现金分红回报锚", 25.0, 4.50, 1.6),
    "家用电器": ("pe_div", "PE与高股息出海锚", 16.0, 2.40, 1.8),
    "医药生物": ("pe_pb", "PE/PB双锚与创新药管线/集采", 30.0, 3.00, 0.4),
    "商贸零售": ("pe_pb", "PE/PB双锚与免税/消费修复", 24.0, 1.90, 0.6),
    "社会服务": ("pe_pb", "PE/PB双锚与服务消费弹性", 30.0, 2.60, 0.4),
    "美容护理": ("pe_pb", "PE/PB双锚与品牌份额", 28.0, 3.20, 0.6),
    "轻工制造": ("pe_pb", "PE/PB双锚与出海/地产后周期", 22.0, 1.95, 0.8),
    "纺织服饰": ("pe_div", "PE/股息与出口汇率锚", 20.0, 1.75, 1.2),
    "电子": ("pe_pb_crowd", "PE/PB长期锚与成交拥挤度风控", 32.0, 3.20, 0.2),
    "计算机": ("pe_pb_crowd", "PB/PS弹性锚与AI兑现度", 42.0, 3.10, 0.2),
    "传媒": ("pe_pb_crowd", "PE/PB锚与内容AI弹性", 28.0, 2.30, 0.4),
    "电力设备": ("pe_pb_crowd", "PE/PB锚与反内卷/全球电网", 24.0, 2.50, 0.5),
    "机械设备": ("pe_pb_crowd", "PE/PB锚与PMI/出海机器人", 26.0, 2.35, 0.5),
    "汽车": ("pe_pb_crowd", "PE/PB锚与智能化/关税", 22.0, 2.10, 0.6),
    "国防军工": ("pe_pb_crowd", "PB/PE锚与国防订单/地缘", 45.0, 3.00, 0.2),
    "综合": ("pb_cycle", "PB锚与小微盘流动性风控", 30.0, 1.80, 0.2),
}

# Sub-sector fair PE benchmarks inside Non-Bank Financials (Insurers vs Brokers — fixes H5!)
INSURER_CODES: frozenset[str] = frozenset({"601318", "601601", "601628"})
BROKER_CODES: frozenset[str] = frozenset({"600030", "601211", "300059"})


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").replace(",", "")
        if not s:
            return None
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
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


def _safe_walkforward_cone(bars: list[Any], *, horizon: int, session_days=None) -> dict[str, Any] | None:
    """Safely compute conformal risk cone with O(N^2) bar cap (`MAX_CONE_BARS`) and exception guard."""
    min_bars = 95 if horizon <= 5 else 115
    if not bars or len(bars) < min_bars:
        return None
    window = bars[-MAX_CONE_BARS:]
    try:
        return risk_cones.walkforward_conformal_risk_cone(
            window, horizon=horizon, session_days=session_days, minimum_bars=min_bars,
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
    direction_mode: str = "vol_only",
) -> dict[str, Any] | None:
    """Delegate causal factor adjustment to canonical `risk_cones.apply_factor_to_cone`.

    Fail-closed default `direction_mode="vol_only"` locks eff_drift=0.0 at all horizons.
    """
    return risk_cones.apply_factor_to_cone(
        base_cone,
        horizon=horizon,
        drift_pct=drift_pct,
        vol_mult=vol_mult,
        tail_skew=tail_skew,
        direction_mode=direction_mode,
        drift_shrink=LIVE_DRIFT_SHRINK_20D,
        vol_shrink=LIVE_VOL_SHRINK,
    )


def _evaluate_31_sectors(
    causal_state: dict[str, Any],
    market_state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Layer B: Multi-cycle structural anchors + 278d relative position + spillover/crowding for ALL 31 Shenwan sectors."""
    sector_metrics = causal_state.get("sector_metrics") or {}
    sector_direct = causal_state.get("sector_direct_shocks") or {}
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    a_sh = (market_state.get("markets") or {}).get("a_share") or {}
    cgb10y = _safe_float(a_sh.get("cgb10y_pct")) or 1.60

    rows: list[dict[str, Any]] = []
    for code, name_zh in SHENWAN_L1.items():
        sm = sector_metrics.get(name_zh) or {}
        method_key, method_zh, fair_pe, fair_pb, fair_div_sp = SECTOR_VALUATION_SPEC.get(
            name_zh, ("pe_pb", "PE/PB长期锚", 22.0, 2.0, 0.8)
        )
        pe = sm.get("pe")
        pb = sm.get("pb")
        raw_dp = sm.get("dp")
        has_val_evidence = not (pe is None and pb is None and raw_dp is None)
        dp = raw_dp if raw_dp is not None else (0.0 if has_val_evidence else None)
        pe_p = sm.get("pe_pctile") if sm.get("pe_pctile") is not None else 50.0
        pb_p = sm.get("pb_pctile") if sm.get("pb_pctile") is not None else 50.0
        div_spread = round(dp - cgb10y, 2) if dp is not None else None

        betas = {nid: float(node.sector_betas.get(name_zh, 0.0)) for nid, node in FACTOR_NODES.items()}
        prop = propagate_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            direct_shocks=sector_direct.get(name_zh),
            erp_duration_mult=1.10,
        )

        if has_val_evidence:
            # Structural multi-cycle Earnings-Yield (vs CGB10Y ERP) & PB-ROE anchors.
            # Eliminates raw 278d quantile `rel_278` inversion that distorted undervalued
            # staples/appliances (Food & Bev, Appliances) negative and overvalued Computers positive.
            pb_anchor = math.log(fair_pb / pb) * 26.0 if (pb and pb > 0) else 0.0
            pe_anchor = math.log(fair_pe / pe) * 24.0 if (pe and pe > 0) else 0.0
            div_anchor = (float(div_spread) - fair_div_sp) * 4.2

            ey_pct = (100.0 / pe) if (pe and pe > 0) else None
            fair_ey_pct = 100.0 / fair_pe
            ey_anchor = (
                max(-18.0, min(18.0, ((ey_pct - cgb10y) - (fair_ey_pct - 1.80)) * 3.2))
                if ey_pct is not None
                else 0.0
            )
            implied_roe_pct = (100.0 * pb / pe) if (pe and pe > 0 and pb and pb > 0) else None
            fair_roe_pct = 100.0 * fair_pb / fair_pe
            if implied_roe_pct is not None and pb and pb > 0:
                roe_adj_fair_pb = fair_pb * max(0.65, min(1.35, implied_roe_pct / max(1.0, fair_roe_pct)))
                pb_roe_anchor = math.log(roe_adj_fair_pb / pb) * 24.0
            else:
                pb_roe_anchor = pb_anchor

            if method_key == "pb_div":
                struct_m = 0.45 * pb_roe_anchor + 0.35 * div_anchor + 0.20 * ey_anchor
            elif method_key == "div_pb":
                struct_m = 0.45 * div_anchor + 0.35 * pb_roe_anchor + 0.20 * ey_anchor
            elif method_key == "pb_cycle":
                struct_m = 0.65 * pb_anchor + 0.20 * pb_roe_anchor + 0.15 * max(-12.0, min(12.0, pe_anchor))
            elif method_key == "pe_div":
                struct_m = 0.40 * pe_anchor + 0.30 * div_anchor + 0.15 * ey_anchor + 0.15 * pb_roe_anchor
            else:
                struct_m = 0.45 * pe_anchor + 0.35 * pb_roe_anchor + 0.20 * ey_anchor

            base_mispricing: float | None = round(max(-26.0, min(26.0, struct_m)), 2)
            raw_adj = base_mispricing + prop["total_val_adj_pct"]
            adj_mispricing: float | None = round(max(-35.0, min(35.0, raw_adj)), 2)
            is_clamped = abs(raw_adj) > 35.0
            base_status_zh = _mispricing_label(base_mispricing)
            adjusted_status_zh = _mispricing_label(adj_mispricing)
        else:
            base_mispricing = None
            adj_mispricing = None
            is_clamped = False
            base_status_zh = "估值证据待核"
            adjusted_status_zh = "估值证据待核"

        rows.append(
            {
                "code": code,
                "sector_zh": name_zh,
                "method_key": method_key,
                "val_method_zh": method_zh,
                "close": sm.get("close"),
                "chg_1d_pct": sm.get("chg_pct"),
                "pe": pe,
                "pb": pb,
                "dp_pct": dp,
                "fair_pe_anchor": fair_pe,
                "fair_pb_anchor": fair_pb,
                "div_cgb_spread_pct": div_spread,
                "pe_pctile_278d": pe_p if has_val_evidence else None,
                "pb_pctile_278d": pb_p if has_val_evidence else None,
                "vol_share_pct": sm.get("vol_share_pct"),
                "turnover_pct": sm.get("turnover_pct"),
                "crowded_level": sm.get("crowded_level") or "正常",
                "base_mispricing_pct": base_mispricing,
                "base_status_zh": base_status_zh,
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_mispricing,
                "is_clamped": is_clamped,
                "adjusted_status_zh": adjusted_status_zh,
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    rows.sort(
        key=lambda r: (
            r["adjusted_mispricing_pct"] is not None,
            r["adjusted_mispricing_pct"] if r["adjusted_mispricing_pct"] is not None else -1e9,
        ),
        reverse=True,
    )
    return rows


def _evaluate_12_indices(
    causal_state: dict[str, Any],
    market_state: dict[str, Any],
    core_klines: dict[str, Any],
    sectors_by_name: dict[str, dict[str, Any]],
    *,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer A: Style-adjusted valuation + exact 3-leg bridge + live 5d/20d cones for ALL 12 indices."""
    series = core_klines.get("series") or {}
    sector_metrics = causal_state.get("sector_metrics") or {}
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    a_sh = (market_state.get("markets") or {}).get("a_share") or {}
    cgb10y = _safe_float(a_sh.get("cgb10y_pct")) or 1.60
    official_csi300_pe = _safe_float(a_sh.get("pe_ttm"))
    sec_direct = causal_state.get("sector_direct_shocks") or {}

    results: list[dict[str, Any]] = []
    for idx_info in A_SHARE_INDICES:
        code = idx_info["code"]
        kid = idx_info["kline_id"]
        name = idx_info["name"]
        weights = INDEX_SECTOR_WEIGHTS.get(code) or {}

        ey_sum, w_ey = 0.0, 0.0
        pb_sum, w_pb = 0.0, 0.0
        dp_sum, w_dp = 0.0, 0.0
        pe_pct_sum, w_pct = 0.0, 0.0
        crowd_index_shocks: list[dict[str, Any]] = []

        for sec_zh, w in weights.items():
            sm = sector_metrics.get(sec_zh)
            if not sm:
                continue
            pe, pb, dp, pe_p = sm.get("pe"), sm.get("pb"), sm.get("dp"), sm.get("pe_pctile")
            if pe and pe > 0:
                ey_sum += w * (100.0 / pe)
                w_ey += w
            if pb and pb > 0:
                pb_sum += w * pb
                w_pb += w
            if dp is not None and dp >= 0:
                dp_sum += w * dp
                w_dp += w
            if pe_p is not None:
                pe_pct_sum += w * pe_p
                w_pct += w
            # Lowered cliff from 0.15 -> 0.08 (fixes M2!) so CSI300 (12%) & CSI500 (14%) feel Electronics crowding
            if sec_zh in sec_direct and w >= 0.08:
                for cs in sec_direct[sec_zh]:
                    crowd_index_shocks.append(
                        {
                            "node_id": cs["node_id"],
                            "intensity": round(float(cs["intensity"]) * min(1.0, w * 1.4), 3),
                            "label_zh": f"权重板块{sec_zh}拥挤({w * 100:.0f}%)",
                            "reason_zh": cs.get("reason_zh", ""),
                        }
                    )

        pe_pctile = round(pe_pct_sum / w_pct, 1) if w_pct > 0 else 50.0

        if code == "000832":
            # Convertible bond index: no nonsensical equity PE/ERP! (fixes H4!)
            bars_cb = (series.get(kid) or {}).get("bars") or []
            closes_cb = [float(b[4]) for b in bars_cb if isinstance(b, list) and len(b) >= 5 and b[4] > 0]
            px_pct = (
                100.0 * sum(1 for x in closes_cb if x <= closes_cb[-1]) / len(closes_cb)
                if closes_cb
                else 50.0
            )
            est_pe = None
            est_pb = None
            est_dp = None
            erp_pct = None
            fair_erp = None
            base_mispricing = round(max(-15.0, min(15.0, (55.0 - px_pct) * 0.12)), 2)
            val_method = f"转债债底与{len(closes_cb)}日价格分位锚（{px_pct:.0f}%分位）"
        else:
            raw_pe = (100.0 / (ey_sum / w_ey)) if w_ey > 0 else 15.0
            pe_mult = INDEX_STYLE_PE_MULT.get(code, 1.0)
            dp_mult = INDEX_STYLE_DP_MULT.get(code, 1.0)
            est_pe = round(raw_pe * pe_mult, 2)
            if code == "000300" and official_csi300_pe:
                est_pe = round(official_csi300_pe, 2)
            est_ey = 100.0 / est_pe if est_pe > 0 else 5.0
            est_pb = round((pb_sum / w_pb) * (0.82 if code == "000922" else (1.20 if code == "000688" else 1.0)), 2) if w_pb > 0 else None
            est_dp = round((dp_sum / w_dp) * dp_mult, 2) if w_dp > 0 else None
            erp_pct = round(est_ey - cgb10y, 2)
            fair_erp = INDEX_FAIR_ERP_PCT.get(code, 4.5)

            # Combine ERP spread vs style fair anchor + weighted structural sector base mispricing (dampens 278d distortion!)
            erp_gap = erp_pct - fair_erp
            sec_struct_base = sum(
                w * float((sectors_by_name.get(s) or {}).get("base_mispricing_pct") or 0.0)
                for s, w in weights.items()
            )
            base_mispricing = round(max(-26.0, min(26.0, erp_gap * 5.2 + 0.45 * sec_struct_base)), 2)
            val_method = "成分风格ERP(相对10Y国债)+多周期行业估值锚"

        betas = {nid: float(node.index_betas.get(code, 0.0)) for nid, node in FACTOR_NODES.items()}
        erp_dur = 0.55 if code == "000832" else 1.10
        prop = propagate_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            direct_shocks=crowd_index_shocks,
            erp_duration_mult=erp_dur,
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"]
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        bars = (series.get(kid) or {}).get("bars") or []
        close_px = float(bars[-1][4]) if (bars and len(bars[-1]) >= 5) else None
        chg_1d = (
            round((bars[-1][4] / bars[-2][4] - 1.0) * 100.0, 2)
            if (len(bars) >= 2 and bars[-2][4] > 0)
            else None
        )
        cone5_raw = risk_calculator(bars, horizon=5)
        cone20_raw = risk_calculator(bars, horizon=20)
        cone5 = _apply_factor_to_cone(
            cone5_raw, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )
        cone20 = _apply_factor_to_cone(
            cone20_raw, horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )

        results.append(
            {
                "rank": idx_info["rank"],
                "code": code,
                "kline_id": kid,
                "name": name,
                "style": idx_info["style"],
                "close": round(close_px, 2) if close_px is not None else None,
                "chg_1d_pct": chg_1d,
                "val_method_zh": val_method,
                "est_pe": est_pe,
                "est_pb": est_pb,
                "est_dp_pct": est_dp,
                "erp_pct": erp_pct,
                "fair_erp_pct": fair_erp,
                "pe_pctile_278d": pe_pctile,
                "base_mispricing_pct": base_mispricing,
                "base_status_zh": _mispricing_label(base_mispricing),
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "erp_shift_bp": prop["erp_shift_bp"],
                "adjusted_mispricing_pct": adj_mispricing,
                "is_clamped": abs(raw_adj) > 35.0,
                "adjusted_status_zh": _mispricing_label(adj_mispricing),
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "cone_5d": cone5,
                "cone_20d": cone20,
                "top_drivers": prop["top_drivers"][:5],
                "_crowding_shocks": crowd_index_shocks,  # Forwarded to index-tracking ETFs (stripped before return)
            }
        )

    return results


def _route_onshore_etf_exposure(
    code: str,
    name: str,
    asset_class: str,
    channel: str,
    region: str,
    indices_by_code: dict[str, dict[str, Any]],
    sectors_by_name: dict[str, dict[str, Any]],
    market_state: dict[str, Any],
    gold_locked: bool,
) -> tuple[dict[str, float], float, str, float, list[dict[str, Any]]]:
    """Deterministic, asset-class & style-accurate routing for ALL 116 onshore ETFs (fixes H2 & H3!)."""
    markets = market_state.get("markets") or {}
    us_erp = _safe_float((markets.get("us_stock") or {}).get("erp_ttm_pct"))
    hk_erp = _safe_float((markets.get("hk_stock") or {}).get("erp_cny_anchor_ttm_pct"))
    extra_dshocks: list[dict[str, Any]] = []

    # 1. Cash / Short-Term MMF
    if asset_class == "cash_mmf":
        betas = {
            nid: round(float(node.etf_tag_betas.get("asset:fixed_income", 0.0)) * 0.12, 3)
            for nid, node in FACTOR_NODES.items()
            if "asset:fixed_income" in node.etf_tag_betas
        }
        return betas, 0.0, "货币/短融净值锚（低波动现金管理）", 0.0, []

    # 2. Fixed Income (FIX H2: deterministic code precedence + real dur_scale + exclude 0-3Y from long!)
    if asset_class == "fixed_income":
        is_short = bool(re.search(r"0-3年|1-3年|短债|短融", name))
        is_30y = "30年" in name
        is_10y = bool(re.search(r"十年|10年|政金债", name)) and not is_short
        if is_30y:
            dur_scale, base_m, label = 1.25, -1.5, "30年超长久期国债收益率曲线锚"
        elif is_10y:
            dur_scale, base_m, label = 0.75, 0.0, "10年中长久期利率债曲线锚"
        elif is_short:
            dur_scale, base_m, label = 0.25, 1.5, "0-3年短久期利率债防御锚"
        else:
            dur_scale, base_m, label = 0.45, 1.2, "AAA信用/科创/城投债久期与信用利差锚"

        betas: dict[str, float] = {}
        for nid, node in FACTOR_NODES.items():
            if f"code:{code}" in node.etf_tag_betas:
                betas[nid] = float(node.etf_tag_betas[f"code:{code}"])
            elif "asset:fixed_income" in node.etf_tag_betas:
                betas[nid] = round(float(node.etf_tag_betas["asset:fixed_income"]) * dur_scale, 3)
        return betas, base_m, label, 0.0, []

    # 3. Convertible Bonds (differentiate 511180 IG AA+ vs 511380 all-market!)
    if asset_class == "convertible_bond":
        cb = indices_by_code.get("000832") or {}
        is_ig = code == "511180" or "投资级" in name
        betas = {nid: float(node.index_betas.get("000832", 0.0)) for nid, node in FACTOR_NODES.items()}
        betas["ETF_CONVERTIBLE_CREDIT_CALL"] = 0.55 if is_ig else 1.00
        if is_ig:
            betas["CN_RATE_CUT_NIM_DIVERGENCE"] = 0.80
        lbl = "AA+投资级可转债（低违约+偏债久期锚）" if is_ig else "全市场中证转债双低与信用分层锚"
        return betas, float(cb.get("base_mispricing_pct") or 0.0), lbl, 0.50, []

    # 4. Gold & Gold Miners (unbiased parity anchor + separate gold_locked action mutex!)
    if asset_class == "gold":
        is_miner = code in ("517520", "159562") or "黄金股" in name
        # Keep intrinsic valuation unbiased (separate from red-light new_buy_allowed=False mutex)
        base_m = 0.0
        if is_miner:
            betas = {
                "US_REAL_RATE_SHOCK": 1.25,
                "TW_STRAIT_GEOPOLITICS": -0.95,
                "CN_FX_STABILITY_CFETS": -0.40,
                "RESOURCE_SUPPLY_SHOCK": 0.65,
                "CN_INTERBANK_LIQUIDITY": 0.45,
                "GOLD_RED_LIGHT_LOCK": 1.00,
            }
            return betas, base_m, "黄金矿业股（1.3x金价杠杆+A股权益+红灯互斥）", 0.85, []
        betas = {
            "US_REAL_RATE_SHOCK": 1.00,
            "TW_STRAIT_GEOPOLITICS": -0.80,
            "CN_FX_STABILITY_CFETS": -0.50,
            "GOLD_RED_LIGHT_LOCK": 1.00,
        }
        return betas, base_m, "实物黄金实际利率(DFII10)+汇率+红灯互斥", 0.50, []

    # 5. Commodities (FIX H3: differentiate Soymeal 159985, Silver 161226, Metals 159980, Energy 159981!)
    if asset_class == "commodity":
        if code == "159985" or "豆粕" in name:
            betas = {
                "US_TARIFF_TRADE_BARRIER": -0.95,  # US tariffs raise imported soybean/meal cost in China!
                "CN_HOG_BIOLOGICAL_CYCLE": 0.45,
                "CN_FX_STABILITY_CFETS": -0.45,
            }
            return betas, 0.0, "农产品豆粕期货（中美贸易关税+养殖需求+展期锚）", 0.30, []
        if code == "161226" or "白银" in name:
            betas = {
                "US_REAL_RATE_SHOCK": 0.90,
                "RESOURCE_SUPPLY_SHOCK": 0.55,
                "TW_STRAIT_GEOPOLITICS": -0.45,
                "CN_FX_STABILITY_CFETS": -0.45,
            }
            return betas, -2.0, "白银期货LOF（贵金属实际利率+工业属性+溢价退市风险）", 0.45, []
        betas = {
            "RESOURCE_SUPPLY_SHOCK": 1.25,
            "GLOBAL_SHIPPING_CHOKEPOINT": 0.40 if ("能源" in name or code == "159981") else 0.15,
            "CN_MACRO_PMI_PROFIT": 0.65,
            "US_DOLLAR_LIQUIDITY_STRESS": 0.45,
        }
        return betas, 0.0, "有色/能化商品期货（资源供给+中国PMI+展期锚）", 0.30, []

    # 6. Cross-Border Onshore QDII & Non-QDII HK-Connect ETFs (40 ETFs — style & region differentiated!)
    if channel in ("境内QDII", "境内非QDII港股通"):
        is_qdii = channel == "境内QDII"
        betas = {}
        # Special individual cross-border ETFs
        if code == "513310":  # China-Korea Semi 50/50
            sec_el = sectors_by_name.get("电子") or {}
            betas = {nid: round(float(node.sector_betas.get("电子", 0.0)) * 0.50, 3) for nid, node in FACTOR_NODES.items() if "电子" in node.sector_betas}
            betas["KR_STABILIZATION_EM_FLOW"] = -0.95  # Bullish when Korea stabilizes!
            betas["KR_TRADE_BELLWETHER"] = 1.15
            betas["TW_TECH_SUPPLY_CHAIN"] = 1.15
            betas["US_TECH_AI_CAPEX"] = 0.95
            betas["US_REAL_RATE_SHOCK"] = 0.90
            betas["CN_FX_STABILITY_CFETS"] = -0.45
            return betas, round(float(sec_el.get("base_mispricing_pct") or 0.0) * 0.5, 2), "中韩半导体50/50双市场+韩元汇兑+IOPV溢价锚", 1.0, []

        if code == "520830":  # Saudi ETF
            betas = {
                "RESOURCE_SUPPLY_SHOCK": 0.95,
                "MIDEAST_SWF_CAPITAL_ORDERS": 1.15,
                "US_REAL_RATE_SHOCK": 0.65,
                "US_DOLLAR_LIQUIDITY_STRESS": 0.55,
                "CN_FX_STABILITY_CFETS": -0.45,
            }
            return betas, 0.5, "沙特股市（油价周期+PIF经济转型+美元挂钩汇兑锚）", 0.90, []

        if code == "164824":  # India LOF
            betas = {
                "EM_INDIA_FLOW_SUBSTITUTION": -1.10,
                "US_REAL_RATE_SHOCK": 0.75,
                "US_DOLLAR_LIQUIDITY_STRESS": 0.70,
                "RESOURCE_SUPPLY_SHOCK": -0.45,  # India is a major net oil importer!
                "CN_FX_STABILITY_CFETS": -0.45,
            }
            return betas, -4.5, "印度市场LOF（高成长高估值+油价敏感+退市与溢价警戒）", 1.0, []

        if code == "520580":  # Emerging Asia (India + Indonesia + Malaysia + Thailand; ZERO TW/KR/JP!)
            betas = {
                "EM_INDIA_FLOW_SUBSTITUTION": -0.85,  # Positive when India/EM Asia rallies
                "US_REAL_RATE_SHOCK": 0.75,
                "US_DOLLAR_LIQUIDITY_STRESS": 0.80,
                "GLOBAL_TRANSSHIPMENT_TARIFF": 0.55,
                "RESOURCE_SUPPLY_SHOCK": -0.35,  # India/ASEAN net energy importers
                "CN_FX_STABILITY_CFETS": -0.45,
            }
            return betas, -1.5, "新兴亚洲（印/印尼/马/泰四市场+油价与美元流动性+汇兑锚）", 0.95, []

        if code == "159687" or region == "apac_em":
            betas = {
                "TW_TECH_SUPPLY_CHAIN": 0.65,
                "KR_TRADE_BELLWETHER": 0.50,
                "US_REAL_RATE_SHOCK": 0.80,
                "US_DOLLAR_LIQUIDITY_STRESS": 0.75,
                "JP_CARRY_BOJ_SHOCK": 0.65,
                "CN_FX_STABILITY_CFETS": -0.45,
            }
            return betas, 0.5, "富时亚太精选（日/台/澳/中港/韩多市场+汇兑锚）", 1.0, []

        if region == "hk":
            # Dynamic HK base valuation from live market_state.json HK CNY-anchor ERP!
            hk_base = round(max(-12.0, min(14.0, ((hk_erp or 6.5) - 6.0) * 3.2)), 2)
            betas = {
                "US_DOLLAR_LIQUIDITY_STRESS": 1.15,
                "US_REAL_RATE_SHOCK": 0.95,
                "JP_CARRY_BOJ_SHOCK": 0.85,
                "CN_SOUTHBOUND_AH_ARBITRAGE": 1.25,
                "CN_FX_STABILITY_CFETS": 0.65,
                "CN_MACRO_PMI_PROFIT": 0.75,
                "CN_CREDIT_M1_PULSE": 0.85,
            }
            if re.search(r"红利|高股息|央企", name):
                betas["CN_INSURER_IFRS9_DIVIDEND"] = 1.15
                betas["CN_RATE_CUT_NIM_DIVERGENCE"] = 0.70
                betas["US_REAL_RATE_SHOCK"] = 0.45
                return betas, round(hk_base + 3.5, 2), "港股通高股息/央企红利（南向险资吃息+离岸折价锚）", 1.0, []
            if re.search(r"创新药|医疗", name):
                betas["CN_HEALTHCARE_VBP_REFORM"] = 1.15
                betas["US_BIOSECURE_PHARMA_SANCTION"] = 0.65
                betas["US_REAL_RATE_SHOCK"] = 1.20
                return betas, round(hk_base + 1.0, 2), "港股创新药/医疗（美债久期+国内商保集采+离岸融资锚）", 1.1, []
            if re.search(r"科技|互联网", name):
                betas["US_TECH_AI_CAPEX"] = 0.80
                betas["US_REAL_RATE_SHOCK"] = 1.20
                betas["US_PRIVATE_CREDIT_HY_STRESS"] = 0.80
                return betas, hk_base, "港股科技/互联网（离岸美元流动性+AI资本开支+南向锚）", 1.1, []
            if "非银" in name:
                betas["CN_MARGIN_LEVERAGE_POLICY"] = 0.95
                betas["CN_NATIONAL_TEAM_PUT"] = 0.95
                return betas, round(hk_base + 2.0, 2), "港股通非银（A/H券商险资弹性+南向资金锚）", 1.1, []
            if "消费" in name:
                betas["CN_CONSUMER_TRADEIN_SUBSIDY"] = 1.05
                return betas, hk_base, "港股消费（内需补贴+人民币汇率+离岸估值锚）", 1.1, []
            return betas, hk_base, "港股宽基离岸折价ERP+南向资金+美元流动性锚", 1.1, []

        if region == "us":
            # Dynamic US base valuation from live market_state.json US ERP!
            us_base = round(max(-14.0, min(12.0, ((us_erp or 0.0) - 1.5) * 2.8)), 2)
            is_dow = code == "513400" or "道琼斯" in name
            is_tech = bool(re.search(r"纳指|纳斯达克|科技", name))
            betas = {
                "US_REAL_RATE_SHOCK": 0.75 if is_dow else 1.20,
                "US_DOLLAR_LIQUIDITY_STRESS": 0.80 if is_dow else 1.00,
                "US_PRIVATE_CREDIT_HY_STRESS": 0.65 if is_dow else 1.15,
                "US_TECH_AI_CAPEX": 0.35 if is_dow else (1.35 if is_tech else 0.95),
                "JP_CARRY_BOJ_SHOCK": 0.60 if is_dow else 0.90,
                "CN_FX_STABILITY_CFETS": -0.55 if is_qdii else 0.0,
            }
            lbl = "美股道琼斯价值蓝筹+汇兑+QDII溢价锚" if is_dow else ("纳指科技长久期+AI资本开支+QDII高溢价警戒" if is_tech else "标普/美股核心宽基ERP+汇兑+QDII溢价锚")
            return betas, round(us_base + (2.5 if is_dow else (-1.5 if is_tech else 0.0)), 2), lbl, 1.1, []

        if region == "jp":
            betas = {
                "JP_CARRY_BOJ_SHOCK": 1.35,
                "US_REAL_RATE_SHOCK": 0.65,
                "KR_TRADE_BELLWETHER": 0.55,
                "CN_FX_STABILITY_CFETS": -0.45 if is_qdii else 0.0,
            }
            return betas, 1.0, "日本东证/日经（BOJ利率+日元汇率+互通折溢价锚）", 1.0, []

        if region == "eu":
            betas = {
                "EU_UK_GLOBAL_CB_RATES": 1.15,
                "EU_TARIFF_CBAM": 0.45,
                "US_REAL_RATE_SHOCK": 0.65,
                "CN_FX_STABILITY_CFETS": -0.45 if is_qdii else 0.0,
            }
            return betas, 1.5, "欧洲DAX/CAC40（欧央行利率+工业出海+汇兑锚）", 1.0, []

    # 7. Onshore A-Share Equity ETFs (49 ETFs)
    idx_map = [
        (r"沪深300", "000300", True),
        (r"中证A500", "000510", True),
        (r"上证50", "000016", True),
        (r"中证500", "000905", False),
        (r"中证1000", "000852", False),
        (r"中证2000", "000852", False),  # FIX H3: route CSI 2000 to CSI 1000 + micro-cap beta, NOT BSE50!
        (r"创业板", "399006", False),
        (r"科创50|科创综指", "000688", False),
        (r"红利|自由现金流|现金流", "000922", False),
    ]
    for pat, idx_code, is_large_bench in idx_map:
        if re.search(pat, name) and not re.search(r"芯片|半导体", name):
            idx_obj = indices_by_code.get(idx_code) or {}
            betas = {nid: float(node.index_betas.get(idx_code, 0.0)) for nid, node in FACTOR_NODES.items()}
            if "中证2000" in name or code == "159531":
                betas["CN_QUANT_SNOWBALL_STRESS"] = 1.40
                betas["CN_PUBLIC_FUND_BENCHMARK"] = -0.55
                lbl = "中证2000小微盘（量化/微盘流动性+成长估值锚）"
            elif re.search(r"红利|现金流", name):
                betas["CN_INSURER_IFRS9_DIVIDEND"] = 1.35
                lbl = f"穿透 {idx_obj.get('name', '中证红利')} 高股息/现金流估值锚"
            else:
                if is_large_bench:
                    betas["CN_PUBLIC_FUND_BENCHMARK"] = max(betas.get("CN_PUBLIC_FUND_BENCHMARK", 0.0), 1.05)
                lbl = f"穿透指数 {idx_obj.get('name', idx_code)} 估值"
            # Forward exact index crowding shocks so 588000 matches 000688 cleanly!
            extra_dshocks = list(idx_obj.get("_crowding_shocks") or [])
            return betas, float(idx_obj.get("base_mispricing_pct") or 0.0), lbl, 1.1, extra_dshocks

    # Blended broker+insurer ETF 512070 (FIX H3!)
    if code == "512070" or ("证券" in name and "保险" in name):
        sec_obj = sectors_by_name.get("非银金融") or {}
        betas = {nid: float(node.sector_betas.get("非银金融", 0.0)) for nid, node in FACTOR_NODES.items()}
        betas["CN_MARGIN_LEVERAGE_POLICY"] = 1.05
        betas["CN_RATE_CUT_NIM_DIVERGENCE"] = -0.45  # ~50% insurers hurt by low CGB, ~50% brokers gain
        return betas, float(sec_obj.get("base_mispricing_pct") or 0.0), "穿透申万 非银金融（券商+保险混合弹性锚）", 1.1, []

    sec_map = [
        (r"银行", "银行", "sector:银行"),
        (r"证券", "非银金融", "sector:券商"),
        (r"芯片|半导体", "电子", "sector:半导体"),
        (r"通信", "通信", "sector:通信"),
        (r"电池", "电力设备", "sector:电池"),
        (r"光伏", "电力设备", "sector:光伏"),
        (r"电网", "电力设备", "sector:电网"),
        (r"机器人", "机械设备", "sector:机器人"),
        (r"创新药|医药", "医药生物", "sector:医药"),
        (r"消费|酒", "食品饮料", "sector:消费"),
        (r"军工|航空航天", "国防军工", "sector:军工"),
        (r"煤炭", "煤炭", "sector:煤炭"),
        (r"有色|稀土", "有色金属", "sector:稀土" if "稀土" in name else "sector:有色"),
        (r"人工智能|云计算", "计算机", "sector:AI"),
        (r"电力", "公用事业", "sector:电力"),
        (r"化工", "基础化工", "sector:化工"),
    ]
    for pat, sec_zh, sec_tag in sec_map:
        if re.search(pat, name):
            sec_obj = sectors_by_name.get(sec_zh) or {}
            betas = {nid: float(node.sector_betas.get(sec_zh, 0.0)) for nid, node in FACTOR_NODES.items()}
            for nid, node in FACTOR_NODES.items():
                if sec_tag in node.etf_tag_betas:
                    betas[nid] = float(node.etf_tag_betas[sec_tag])
            if sec_tag == "sector:券商":
                betas["CN_RATE_CUT_NIM_DIVERGENCE"] = 0.35
            base_m = float(sec_obj.get("base_mispricing_pct") or 0.0)
            if "光伏" in name:
                # PV trough profitability adjustment vs CATL/Grid dominated Power Equipment L1
                base_m = round(base_m - 4.0, 2)
                lbl = "穿透申万 电力设备（光伏产能周期+反内卷修正锚）"
            else:
                lbl = f"穿透申万 {sec_zh} 行业估值"
            return betas, base_m, lbl, 1.1, []

    idx_obj = indices_by_code.get("000300") or {}
    betas = {nid: float(node.index_betas.get("000300", 0.0)) for nid, node in FACTOR_NODES.items()}
    return betas, float(idx_obj.get("base_mispricing_pct") or 0.0), "穿透宽基估值", 1.1, []


def _evaluate_116_onshore_etfs(
    causal_state: dict[str, Any],
    indices_by_code: dict[str, dict[str, Any]],
    sectors_by_name: dict[str, dict[str, Any]],
    etf_klines_series: dict[str, Any],
    market_state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Layer C: Full look-through valuation + IOPV premium/fee friction + live cones for ALL 116 onshore ETFs."""
    etf_meta = causal_state.get("etf_meta") or {}
    etf_direct = causal_state.get("etf_direct_shocks") or {}
    sector_direct = causal_state.get("sector_direct_shocks") or {}
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    global_gold_locked = bool(causal_state.get("gold_locked"))

    rows: list[dict[str, Any]] = []
    for code, meta in sorted(etf_meta.items()):
        ch = str(meta.get("channel") or "")
        if "境内" not in ch:
            continue
        name = str(meta.get("name") or code)
        ac = str(meta.get("asset_class") or "")
        region = str(meta.get("region") or "")
        gold_locked = bool(meta.get("gold_locked"))

        betas, base_mispricing, val_method, erp_dur, routed_dshocks = _route_onshore_etf_exposure(
            code, name, ac, ch, region, indices_by_code, sectors_by_name, market_state, global_gold_locked
        )

        dshocks = list(etf_direct.get(code) or []) + list(routed_dshocks)
        if ac == "equity" and ch == "境内场内":
            for sec_zh, c_arr in sector_direct.items():
                if f"申万 {sec_zh}" in val_method:
                    dshocks.extend(c_arr)
        elif code == "513310" and "电子" in sector_direct:
            for cs in sector_direct["电子"]:
                dshocks.append({**cs, "intensity": round(float(cs["intensity"]) * 0.5, 3)})

        prop = propagate_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            direct_shocks=dshocks,
            erp_duration_mult=erp_dur,
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"]
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        premium = meta.get("deviation_pct")
        qdii_premium_pending = ch == "境内QDII" and (
            premium is None or not meta.get("premium_input_evidence")
        )
        qdii_high_premium = ch == "境内QDII" and premium is not None and premium >= 3.0
        catalogue_warning = meta.get("premium_status") == "high_risk"
        if gold_locked:
            action_status = "红灯禁买（黄金互斥锁）"
        elif qdii_premium_pending:
            action_status = "同刻折溢价待核"
        elif qdii_high_premium:
            action_status = "QDII高溢价警戒"
        elif catalogue_warning:
            action_status = "目录提示高溢价风险，交易前核对同刻价格和净值"
        elif prop["haircut_pct"] >= 4.0:
            action_status = "高溢价/LOF警戒（严禁追高）"
        elif prop["haircut_pct"] >= 2.0:
            action_status = "偏高溢价（先核IOPV）"
        else:
            action_status = _mispricing_label(adj_mispricing)

        bars = (etf_klines_series.get(f"etf_{code}") or {}).get("bars") or []
        cone5_raw = _safe_walkforward_cone(bars, horizon=5)
        cone5 = _apply_factor_to_cone(
            cone5_raw, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )

        rows.append(
            {
                "code": code,
                "name": name,
                "channel": ch,
                "asset_class": ac,
                "region": region,
                "close": meta.get("close"),
                "nav": meta.get("nav"),
                "deviation_pct": meta.get("deviation_pct"),
                "premium_status": meta.get("premium_status"),
                "fee_pct": meta.get("fee_pct"),
                "gold_locked": gold_locked,
                "new_buy_allowed": not (gold_locked or qdii_premium_pending or qdii_high_premium or catalogue_warning),
                "val_method_zh": val_method,
                "base_mispricing_pct": round(base_mispricing, 2),
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "premium_haircut_pct": prop["haircut_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_mispricing,
                "is_clamped": abs(raw_adj) > 35.0,
                "action_status_zh": action_status,
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "cone_5d": cone5,
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    return rows


def _extract_fallback_from_dossier(
    dossier: dict[str, Any],
    close_px: float | None,
    *,
    allow_pe: bool = True,
) -> tuple[float | None, float | None, str]:
    """Parse fallback PE (incl. ranges up to 2000x) OR safety-anchor mispricing from `deep_dossiers.json`."""
    va = str(dossier.get("valuation_anchor") or "")
    # 1. Range PE (e.g., "PE-TTM 畸高至 510–646x")
    m_rng = re.search(r"(?:PE(?:-TTM|\s*TTM)?|市盈率)[^\d]{0,14}(\d+(?:\.\d+)?)\s*[–\-~至]\s*(\d+(?:\.\d+)?)\s*[xX倍]", va)
    if m_rng and allow_pe:
        try:
            lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
            mid = 0.5 * (lo + hi)
            if 2.0 <= mid <= 2500.0:
                return round(mid, 2), None, "dossier_pe_range"
        except ValueError:
            pass
    # 2. Single PE
    pe_patterns = (
        r"PE(?:-TTM|\s*TTM)?[^\d]{0,12}(\d+(?:\.\d+)?)\s*[xX倍]",
        r"约为该财年每股收益的\s*(\d+(?:\.\d+)?)\s*倍",
        r"得到\s*(\d+(?:\.\d+)?)\s*倍",
        r"市盈率[^\d]{0,10}(\d+(?:\.\d+)?)\s*[xX倍]?",
    )
    for pat in pe_patterns if allow_pe else ():
        m = re.search(pat, va)
        if m:
            try:
                val = float(m.group(1))
                if 2.0 <= val <= 2500.0:
                    return round(val, 2), None, "dossier_pe"
            except ValueError:
                pass
    # 3. Safety-anchor price range fallback (fixes 300502 & 688012!)
    if close_px is not None and close_px > 0:
        for pat in (
            r"(\d+(?:\.\d+)?)\s*[–\-~至]\s*(\d+(?:\.\d+)?)\s*元.{0,8}安全锚",
            r"安全锚[^\d]{0,14}(\d+(?:\.\d+)?)\s*[–\-~至]\s*(\d+(?:\.\d+)?)\s*元?",
        ):
            m_sa = re.search(pat, va)
            if m_sa:
                try:
                    lo, hi = float(m_sa.group(1)), float(m_sa.group(2))
                    mid = 0.5 * (lo + hi)
                    if mid > 0:
                        # Positive = close cheaper than safety anchor; Negative = close above anchor
                        anchor_m = max(-26.0, min(26.0, (mid / close_px - 1.0) * 100.0))
                        return None, round(anchor_m, 2), "dossier_safety_anchor"
                except ValueError:
                    pass
    return None, None, "sector_proxy"


def _extract_ashare_fundamental_ratios(
    dossier: dict[str, Any],
    assess: dict[str, Any],
    close_px: float | None,
    *,
    corporate_action_pending: bool = False,
) -> tuple[float | None, float | None, float | None]:
    """Extract verified `pb`, `roe_pct`, and `dividend_yield_pct` for `evaluate_stock_valuation()`."""
    pb = _safe_float(assess.get("pb"))
    roe_pct = _safe_float(assess.get("roe_pct"))
    dy_pct = _safe_float(assess.get("dividend_yield_pct"))

    fin = str(dossier.get("financials") or "")
    va = str(dossier.get("valuation_anchor") or "")
    sf = str(dossier.get("shareholder_flow") or "")
    moat = str(dossier.get("moat") or "")

    if pb is None:
        m_pb = re.search(r"(?:市净率|当前\s*PB|当前\s*P/B|\bPB\b)[^\d]{0,8}(\d+(?:\.\d+)?)\s*[x倍]", fin + " " + va)
        if m_pb:
            v = _safe_float(m_pb.group(1))
            if v is not None and 0.1 <= v <= 60.0:
                pb = round(v, 3)

    if roe_pct is None:
        m_roe = re.search(
            r"(?:年化净资产收益率|净资产收益率|加权平均净资产收益率|ROE)[^\d+\-＋－]{0,14}([+\-＋－]?\d+(?:\.\d+)?)%",
            fin + " " + moat,
            re.IGNORECASE,
        )
        if m_roe:
            v = _safe_float(m_roe.group(1).replace("＋", "+").replace("－", "-"))
            if v is not None and -80.0 <= v <= 120.0:
                roe_pct = round(v, 2)

    if dy_pct is None and not corporate_action_pending and close_px is not None and close_px > 0.0:
        m_dps = re.search(r"2025\s*财年[^。；\n]{0,20}普通现金分(?:派|红)[^0-9]{0,20}每股\s*(\d+(?:\.\d+)?)\s*(?:人民币|元)", sf)
        if m_dps:
            dps = _safe_float(m_dps.group(1))
            if dps is not None and dps >= 0.0:
                cand_dy = (dps / close_px) * 100.0
                if 0.0 <= cand_dy <= 25.0:
                    dy_pct = round(cand_dy, 3)
    return pb, roe_pct, dy_pct


def _evaluate_76_ashare_stocks(
    causal_state: dict[str, Any],
    stock_challenger: dict[str, Any],
    deep_dossiers: dict[str, Any],
    stocks_a_klines: dict[str, Any],
    sectors_by_name: dict[str, dict[str, Any]],
    *,
    legacy_valuation_inputs: bool = False,
    risk_calculator=_safe_walkforward_cone,
    stock_fundamentals_by_code: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Layer D: Industry-adaptive valuation + disclosure/spillover + live cones for ALL 76 A-share stocks.

    Fixes R2 Review C4 & H5:
      - Preserves tiny earnings yields down to 0.005% (`600118 中国卫星` 1,748x PE stays strongly negative!).
      - Explicitly flags loss-making (`ey <= 0`) and extreme-PE (`PE > 100`) stocks with `valuation_caveat_zh`.
      - Honors `SECTOR_VALUATION_SPEC` method weights & anchors `sec_score` to Layer B structural sector
        base mispricing + splits `非银金融` peer PE into Insurers (8.0x) vs Brokers (16.0x).
    """
    sector_metrics = causal_state.get("sector_metrics") or {}
    sector_direct = causal_state.get("sector_direct_shocks") or {}
    stock_direct = causal_state.get("stock_direct_shocks") or {}
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    dossiers = deep_dossiers.get("dossiers") or {}
    kl_series = stocks_a_klines.get("series") or {}

    rows: list[dict[str, Any]] = []
    for st in stock_challenger.get("stocks") or []:
        if st.get("market") != "a-share":
            continue
        key = str(st.get("key") or "")
        code = key.split(":", 1)[1] if ":" in key else key
        name = str(st.get("name") or code)
        sector_zh = str(st.get("sector") or "")
        assess = st.get("assessment") or {}
        dossier = dossiers.get(key) or {}

        bars = (kl_series.get(f"stk_{code}") or {}).get("bars") or []
        close_px = float(bars[-1][4]) if (bars and len(bars[-1]) >= 5) else None
        chg_1d = (
            round((bars[-1][4] / bars[-2][4] - 1.0) * 100.0, 2)
            if (len(bars) >= 2 and bars[-2][4] > 0)
            else None
        )

        ey_pct = _safe_float(assess.get("earnings_yield_pct"))
        valuation_day = assess.get("valuation_price_day")
        valuation_price = _safe_float(assess.get("valuation_price"))
        risk_price_day = str(bars[-1][0])[:10] if bars else None
        valuation_stale = bool(valuation_day and risk_price_day and valuation_day < risk_price_day)
        price_conflict = (
            valuation_day is not None and valuation_day == risk_price_day and valuation_price is not None
            and close_px is not None and not math.isclose(valuation_price, close_px, rel_tol=0, abs_tol=0.005)
        )
        if valuation_stale or not valuation_day or (valuation_price is None and valuation_day != risk_price_day):
            ey_pct = None
        elif price_conflict:
            ey_pct = None
        elif valuation_price is not None and (risk_price_day is None or valuation_day > risk_price_day):
            close_px = valuation_price
            chg_1d = None
        stock_pe: float | None = None
        anchor_fallback_m: float | None = None
        eps_source = "missing"
        annual_status = assess.get("annual_eps_status")
        corporate_action_pending = annual_status in ("年度后拆股需调整", "分拆后持续经营收益待核")
        caveat_zh = str(annual_status) if corporate_action_pending else ""
        if valuation_stale and not caveat_zh:
            caveat_zh = "估值挂牌价早于最新风险行情，当前盈利估值待核"
        valuation_input_issue = None
        if not legacy_valuation_inputs:
            if corporate_action_pending:
                valuation_input_issue = "share_basis_unresolved"
            elif price_conflict:
                valuation_input_issue = "conflicting_same_day_price"
                caveat_zh = "同日估值挂牌价与风险序列价格不一致，当前盈利估值待核"
            if valuation_input_issue:
                ey_pct = None

        if ey_pct is not None:
            if ey_pct <= 0.0:
                eps_source = "loss_making"
                caveat_zh = "盈利为负，传统PE失效，须按现金流/PB/管线重估"
            elif ey_pct > 0.005:
                stock_pe = round(100.0 / ey_pct, 2)
                eps_source = "cninfo_pdf"
        if valuation_input_issue:
            eps_source = "missing"
        elif stock_pe is None and eps_source != "loss_making":
            fb_pe, anchor_fallback_m, eps_source = _extract_fallback_from_dossier(
                dossier, close_px, allow_pe=not (corporate_action_pending or valuation_stale),
            )
            if fb_pe is not None:
                stock_pe = fb_pe
                ey_pct = round(100.0 / stock_pe, 2)

        sm = sector_metrics.get(sector_zh) or {}
        sec_obj = sectors_by_name.get(sector_zh) or {}
        sw_pe = sm.get("pe")
        sw_pe_med = sm.get("pe_median_hist")
        sw_pb = sm.get("pb")
        sw_dp = sm.get("dp")
        method_key, val_method_zh, fair_pe_sec, _, _ = SECTOR_VALUATION_SPEC.get(
            sector_zh, ("pe_pb", "申万行业PE/PB锚", 22.0, 2.0, 0.8)
        )

        # Sub-sector peer PE benchmark (fixes Insurer vs Broker distortion inside 非银金融 & Cyclical trough PE!)
        if code in INSURER_CODES:
            peer_pe = 8.0
            val_method_zh = "寿险PEV/利率敏感PB与同行对比锚"
        elif code in BROKER_CODES:
            peer_pe = 16.0
            val_method_zh = "券商PB周期与两融成交弹性锚"
        elif method_key == "pb_cycle":
            # For trough-earnings cyclicals (e.g. Agriculture sw_pe=84.7, Steel sw_pe=33.5), blend with long-term fair PE!
            peer_pe = min(float(sw_pe or fair_pe_sec), fair_pe_sec * 1.15)
        else:
            peer_pe = float(sw_pe) if (sw_pe and sw_pe > 0) else fair_pe_sec

        sec_struct_base = float(sec_obj.get("base_mispricing_pct") or 0.0)
        rel_pe_discount_pct: float | None = None

        if eps_source == "loss_making":
            base_mispricing = round(max(-20.0, min(5.0, -8.0 + 0.35 * sec_struct_base)), 2)
        elif stock_pe is not None and peer_pe > 0:
            rel_pe_discount_pct = round((peer_pe / stock_pe - 1.0) * 100.0, 1)
            eff_pe = min(stock_pe, 1000.0)
            # Industry-adaptive relative weight (dampen PE noise for banks & cyclicals!)
            rel_weight = 11.0 if method_key in ("pb_div", "pb_cycle") else 17.5
            rel_score = max(-22.0, min(20.0, math.log(peer_pe / eff_pe) * rel_weight))
            if stock_pe > 100.0:
                caveat_zh = f"市盈率高达 {stock_pe:.0f} 倍（盈利拐点/高估警戒，慎用静态市盈率外推）"
            base_mispricing = round(max(-26.0, min(26.0, rel_score + 0.55 * sec_struct_base)), 2)
        elif anchor_fallback_m is not None:
            base_mispricing = round(max(-26.0, min(26.0, 0.70 * anchor_fallback_m + 0.30 * sec_struct_base)), 2)
        elif valuation_input_issue:
            base_mispricing = None
        else:
            base_mispricing = round(max(-20.0, min(20.0, 0.60 * sec_struct_base)), 2)

        betas = {nid: get_stock_node_beta(code, sector_zh, nid) for nid in FACTOR_NODES}
        dshocks = list(stock_direct.get(code) or []) + list(sector_direct.get(sector_zh) or [])
        prop = propagate_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            direct_shocks=dshocks,
            erp_duration_mult=1.10,
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"] if base_mispricing is not None else None
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2) if raw_adj is not None else None

        cone5_raw = risk_calculator(bars, horizon=5)
        cone5 = _apply_factor_to_cone(
            cone5_raw, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )

        disc_notes = [str(d.get("label_zh") or "") for d in (stock_direct.get(code) or []) if d.get("label_zh")]
        stock_gold_locked = bool(causal_state.get("gold_locked") and code in ASHARE_GOLD_LOCKED_STOCKS)
        sf_row = (stock_fundamentals_by_code or {}).get(code) or {}
        stock_pb, stock_roe_pct, stock_dy_pct = _extract_ashare_fundamental_ratios(
            dossier, assess, close_px, corporate_action_pending=corporate_action_pending
        )
        if stock_pb is None:
            stock_pb = _safe_float(sf_row.get("pb"))
        if stock_roe_pct is None:
            stock_roe_pct = _safe_float(sf_row.get("roe_pct"))
        if stock_dy_pct is None and not corporate_action_pending:
            stock_dy_pct = _safe_float(sf_row.get("dividend_yield_pct"))

        rows.append(
            {
                "code": code,
                "name": name,
                "sector_zh": sector_zh,
                "gold_locked": stock_gold_locked,
                "new_buy_allowed": False if stock_gold_locked else None,
                "close": round(close_px, 2) if close_px is not None else None,
                "chg_1d_pct": chg_1d,
                "val_method_zh": val_method_zh,
                "stock_pe": stock_pe,
                "pb": stock_pb,
                "roe_pct": stock_roe_pct,
                "dividend_yield_pct": stock_dy_pct,
                "earnings_yield_pct": round(ey_pct, 2) if ey_pct is not None else None,
                "valuation_price_day": valuation_day,
                "valuation_price": valuation_price,
                "risk_price_day": risk_price_day,
                **({"valuation_input_issue": valuation_input_issue} if valuation_input_issue else {}),
                "eps_source": eps_source,
                "valuation_caveat_zh": caveat_zh,
                "peer_pe_benchmark": round(peer_pe, 2),
                "sw_l1_pe": sw_pe,
                "sw_l1_pe_median_278d": sw_pe_med,
                "sw_l1_pb": sw_pb,
                "sw_l1_dp_pct": sw_dp,
                "rel_pe_vs_sw_pct": rel_pe_discount_pct,
                "base_mispricing_pct": base_mispricing,
                "base_status_zh": _mispricing_label(base_mispricing) if base_mispricing is not None else "本期估值待核",
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "governance_haircut_pct": prop["haircut_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_mispricing,
                "is_clamped": raw_adj is not None and abs(raw_adj) > 35.0,
                "adjusted_status_zh": _mispricing_label(adj_mispricing) if adj_mispricing is not None else "本期估值待核",
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "live_disclosures": disc_notes,
                "cone_5d": cone5,
                "top_drivers": prop["top_drivers"][:5],
            }
        )

    # Attach unified read-only SSOT paradigm, confidence, paradigm_maturity, and engine.py guardrails
    cgb10y_ref = _safe_float((causal_state.get("quant_metrics") or {}).get("cgb10y_pct"))
    ssot_recs: dict[str, dict[str, Any]] = {}
    ssot_peers_by_paradigm: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        p_ssot = val_engine.classify_valuation_paradigm("a-share", r["code"], r["sector_zh"], r["name"])
        s_rec: dict[str, Any] = {
            "market": "a-share",
            "code": r["code"],
            "name": r["name"],
            "sector": r["sector_zh"],
            "valuation_paradigm": p_ssot,
            "pe_ttm": r["stock_pe"],
            "pb": r["pb"],
            "roe_pct": r["roe_pct"],
            "dividend_yield_pct": r["dividend_yield_pct"],
            "eps_ttm": -1.0 if r["eps_source"] == "loss_making" else None,
            "pe_basis": r["eps_source"],
        }
        ssot_recs[r["code"]] = s_rec
        ssot_peers_by_paradigm.setdefault(p_ssot, []).append(s_rec)
    for r in rows:
        s_rec = ssot_recs[r["code"]]
        p_ssot = str(s_rec["valuation_paradigm"])
        vs = val_engine.evaluate_stock_valuation(
            s_rec,
            ssot_peers_by_paradigm.get(p_ssot, [s_rec]),
            gold_locked=bool(r["gold_locked"]),
            sovereign_10y_pct=cgb10y_ref,
        )
        gr = vs.get("guardrails") or {}
        r["ssot_paradigm"] = p_ssot
        r["ssot_confidence"] = vs["confidence"]
        r["ssot_paradigm_maturity"] = vs["paradigm_maturity"]
        r["ssot_valuation_z"] = vs.get("valuation_z")
        r["ssot_guardrails"] = list(gr.get("triggered") or [])
        r["cyclical_peak_trap_triggered"] = bool(gr.get("cyclical_peak_trap_triggered"))
        if gr.get("valuation_z_cap") is not None:
            r["ssot_valuation_z_cap"] = gr["valuation_z_cap"]
        if r["cyclical_peak_trap_triggered"]:
            peak_cap_pct = 5.0
            if r["base_mispricing_pct"] is not None and r["base_mispricing_pct"] > peak_cap_pct:
                r["base_mispricing_pct"] = peak_cap_pct
                r["base_status_zh"] = _mispricing_label(peak_cap_pct)
                raw_capped = peak_cap_pct + float(r["total_val_adj_pct"])
                r["adjusted_mispricing_pct"] = round(max(-35.0, min(35.0, raw_capped)), 2)
                r["adjusted_status_zh"] = _mispricing_label(r["adjusted_mispricing_pct"])
            peak_note = "触发周期顶高ROE/低PE护栏，封顶静态市盈率低估外推"
            if peak_note not in r["valuation_caveat_zh"]:
                r["valuation_caveat_zh"] = f"{r['valuation_caveat_zh']}；{peak_note}" if r["valuation_caveat_zh"] else peak_note

    rows.sort(key=lambda r: (r["adjusted_mispricing_pct"] is not None, r["adjusted_mispricing_pct"] or 0.0), reverse=True)
    return rows


def run_causal_factor_backtest(
    core_klines: dict[str, Any],
    *,
    horizon: int = 5,
    targets: tuple[tuple[str, str, str], ...] = (
        ("000001", "idx_sh000001", "上证指数"),
        ("000300", "idx_sh000300", "沪深300"),
        ("399006", "idx_sz399006", "创业板指"),
        ("000688", "idx_sh000688", "科创50"),
        ("000922", "idx_sh000922", "中证红利"),
    ),
) -> dict[str, Any]:
    """Strictly causal walk-forward horse race on the REAL Student-t/Conformal risk cone engine.

    Fixes R2 Review C2 & H1 completely:
      - Zero off-by-one leak: `rv[t-20:t]` uses strictly bars `<= t` (remember `rv[i]` is bar `i+1`!).
      - Both `price_only` and `factor_adjusted` use the EXACT same Student-t(df=6) shrunk adaptive
        conformal quantile engine (`risk_cones._blended_conformal_quantiles`) + `scoring.crps_from_quantiles`
        + the EXACT same live shrinkage (`LIVE_DRIFT_SHRINK=0.35, LIVE_VOL_SHRINK=0.60`).
      - Strictly causal `< as_of` cross-market lookup (zero US/global timezone look-ahead).
      - Applies Harvey-Leybourne-Newbold (HLN) finite-sample t-stat adjustment & suppresses
        "显著" verdicts whenever `effective_blocks = n_obs / horizon < 4.0`.
    """
    series = core_klines.get("series") or {}
    driver_keys = {
        "ks11": "idx_KS11", "twii": "idx_TWII", "sox": "idx_SOX", "nsei": "idx_NSEI",
        "usdjpy": "fx_USDJPY", "usdcnh": "fx_USDCNH", "us10y": "rate_US10Y",
        "cn10y": "rate_CN10Y", "oil": "cmd_OIL", "copper": "cmd_HG", "vix": "idx_VIX",
        "csi300": "idx_sh000300",
    }
    driver_dates: dict[str, list[str]] = {}
    driver_vals: dict[str, list[float]] = {}
    for k, kid in driver_keys.items():
        bars = (series.get(kid) or {}).get("bars") or []
        driver_dates[k], driver_vals[k] = equity_driver_history(bars, 4)

    def _causal_ret(k: str, as_of: str, lb: int) -> float | None:
        ds, vs = driver_dates.get(k) or [], driver_vals.get(k) or []
        idx = bisect.bisect_left(ds, as_of) - 1
        if idx < lb or idx >= len(vs) or vs[idx - lb] <= 0 or vs[idx] <= 0:
            return None
        return (vs[idx] / vs[idx - lb] - 1.0) * 100.0

    def _causal_diff(k: str, as_of: str, lb: int) -> float | None:
        ds, vs = driver_dates.get(k) or [], driver_vals.get(k) or []
        idx = bisect.bisect_left(ds, as_of) - 1
        if idx < lb or idx >= len(vs):
            return None
        return vs[idx] - vs[idx - lb]

    def _causal_last(k: str, as_of: str) -> float | None:
        ds, vs = driver_dates.get(k) or [], driver_vals.get(k) or []
        idx = bisect.bisect_left(ds, as_of) - 1
        return vs[idx] if 0 <= idx < len(vs) else None

    def _causal_nodes_at(as_of: str) -> dict[str, float]:
        nodes: dict[str, float] = {}
        csi_20 = _causal_ret("csi300", as_of, 20) or 0.0
        us10_d, us10_l = _causal_diff("us10y", as_of, 20), _causal_last("us10y", as_of)
        if us10_d is not None and us10_l is not None:
            nodes["US_REAL_RATE_SHOCK"] = max(-1.2, min(1.2, 0.4 * (us10_l - 4.1) / 0.9 + 0.6 * us10_d / 0.35))
        vix_l = _causal_last("vix", as_of)
        if vix_l is not None:
            nodes["US_DOLLAR_LIQUIDITY_STRESS"] = max(-0.5, min(1.2, (vix_l - 18.0) / 12.0))
        cn10_d, cn10_l = _causal_diff("cn10y", as_of, 20), _causal_last("cn10y", as_of)
        if cn10_d is not None:
            nodes["CN_RATE_CUT_NIM_DIVERGENCE"] = max(-0.8, min(0.8, -cn10_d / 0.14))
        if cn10_l is not None and cn10_l <= 1.85:
            nodes["CN_INSURER_IFRS9_DIVIDEND"] = min(1.0, (2.05 - cn10_l) / 0.50)
        cnh_20 = _causal_ret("usdcnh", as_of, 20)
        if cnh_20 is not None:
            nodes["CN_FX_STABILITY_CFETS"] = max(-0.8, min(0.8, -cnh_20 / 2.0))
        ks_20 = _causal_ret("ks11", as_of, 20)
        if ks_20 is not None:
            if abs(ks_20 - csi_20) >= 3.5:
                nodes["KR_STABILIZATION_EM_FLOW"] = max(-0.7, min(0.7, (ks_20 - csi_20) / 10.0))
            if abs(ks_20) >= 3.0:
                nodes["KR_TRADE_BELLWETHER"] = max(-0.6, min(0.6, ks_20 / 9.0))
        tw_20, sox_20 = _causal_ret("twii", as_of, 20), _causal_ret("sox", as_of, 20)
        if tw_20 is not None or sox_20 is not None:
            nodes["TW_TECH_SUPPLY_CHAIN"] = 0.5 * max(-0.9, min(0.9, (tw_20 or 0.0) / 8.0)) + 0.5 * max(-0.9, min(0.9, (sox_20 or 0.0) / 10.0))
        jpy_3 = _causal_ret("usdjpy", as_of, 3)
        if jpy_3 is not None and jpy_3 <= -1.8:
            nodes["JP_CARRY_BOJ_SHOCK"] = min(1.2, abs(jpy_3) / 2.2)
        oil_20, cu_20 = _causal_ret("oil", as_of, 20), _causal_ret("copper", as_of, 20)
        if oil_20 is not None or cu_20 is not None:
            nodes["RESOURCE_SUPPLY_SHOCK"] = 0.5 * max(-0.8, min(0.8, (oil_20 or 0.0) / 12.0)) + 0.5 * max(-0.8, min(0.8, (cu_20 or 0.0) / 9.0))
        return nodes

    out_targets: list[dict[str, Any]] = []
    for code, kid, name in targets:
        bars = (series.get(kid) or {}).get("bars") or []
        clean = [
            (str(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]))
            for b in bars[-MAX_CONE_BARS:]
            if isinstance(b, list) and len(b) >= 5 and all(isinstance(b[j], (int, float)) and b[j] > 0 for j in range(1, 5))
        ]
        if len(clean) < 115:
            continue
        betas = {nid: float(node.index_betas.get(code, 0.0)) for nid, node in FACTOR_NODES.items()}
        # rv[i] corresponds to bar clean[i+1] -> trailing 20d ending at bar t is rv[t-20:t] (ZERO off-by-one leak!)
        rv, _ = risk_cones.rogers_satchell_daily_var(clean)

        crps_price: list[float] = []
        crps_factor: list[float] = []
        cov80_p, cov80_f = 0, 0

        # Strictly causal maturity-queued ACI conformal residuals for BOTH baselines identically
        pending_p: list[tuple[int, float, float, float]] = []
        pending_f: list[tuple[int, float, float, float]] = []
        settled_z_p: list[float] = []
        settled_z_f: list[float] = []
        aci_p, aci_f = 1.0, 1.0
        eta = 0.04

        for t in range(60, len(clean) - horizon):
            # Release ONLY strictly matured forecasts (settle_idx <= t)
            still_p = []
            for s_idx, z_val, lo_v, hi_v in pending_p:
                if s_idx <= t:
                    settled_z_p.append(z_val)
                    miss = 1.0 if (z_val < lo_v or z_val > hi_v) else 0.0
                    aci_p = max(0.65, min(1.85, aci_p * math.exp(eta * (miss - 0.20))))
                else:
                    still_p.append((s_idx, z_val, lo_v, hi_v))
            pending_p = still_p

            still_f = []
            for s_idx, z_val, lo_v, hi_v in pending_f:
                if s_idx <= t:
                    settled_z_f.append(z_val)
                    miss = 1.0 if (z_val < lo_v or z_val > hi_v) else 0.0
                    aci_f = max(0.65, min(1.85, aci_f * math.exp(eta * (miss - 0.20))))
                else:
                    still_f.append((s_idx, z_val, lo_v, hi_v))
            pending_f = still_f

            # Trailing HAR multi-scale variance strictly <= bar t (`rv[t-20:t]`)
            v5 = sum(rv[t - 5 : t]) / 5.0
            v20 = sum(rv[t - 20 : t]) / 20.0
            v_har = 0.45 * v5 + 0.55 * v20
            sig_base = max(0.6, math.sqrt(max(1e-8, v_har) * horizon) * 100.0)

            q_z_p, _ = risk_cones._blended_conformal_quantiles(sorted(settled_z_p[-80:]), horizon=horizon, aci_scale=aci_p)
            q_ret_p = {q: q_z_p[q] * sig_base for q in risk_cones.QUANTILE_LEVELS}

            # Strictly causal global/liquidity factor state BEFORE date `as_of`
            as_of = clean[t][0]
            prop = propagate_node_impulses(_causal_nodes_at(as_of), betas)
            eff_drift = 0.0 if horizon <= 5 else prop["drift_20d_pct"] * LIVE_DRIFT_SHRINK_20D
            eff_vol = 1.0 + (prop["vol_multiplier"] - 1.0) * LIVE_VOL_SHRINK
            eff_skew = prop["tail_skew"] * LIVE_VOL_SHRINK
            lo_sc = max(0.75, min(1.85, eff_vol * (1.0 - 0.55 * eff_skew)))
            hi_sc = max(0.75, min(1.75, eff_vol * (1.0 + 0.40 * eff_skew)))

            q_z_f, _ = risk_cones._blended_conformal_quantiles(sorted(settled_z_f[-80:]), horizon=horizon, aci_scale=aci_f)
            q_ret_f = {}
            for q in risk_cones.QUANTILE_LEVELS:
                raw_z = q_z_f[q]
                sc = lo_sc if raw_z < 0 else hi_sc
                q_ret_f[q] = eff_drift + raw_z * sig_base * sc

            y_real_pct = (clean[t + horizon][4] / clean[t][4] - 1.0) * 100.0
            if t >= 90:
                crps_price.append(scoring.crps_from_quantiles(y_real_pct, q_ret_p))
                crps_factor.append(scoring.crps_from_quantiles(y_real_pct, q_ret_f))
                if q_ret_p[0.10] <= y_real_pct <= q_ret_p[0.90]:
                    cov80_p += 1
                if q_ret_f[0.10] <= y_real_pct <= q_ret_f[0.90]:
                    cov80_f += 1

            # Enqueue residuals to mature strictly at t + horizon
            z_p = y_real_pct / sig_base
            pending_p.append((t + horizon, z_p, q_z_p[0.10], q_z_p[0.90]))
            eff_sig_f = max(0.4, sig_base * eff_vol)
            z_f = (y_real_pct - eff_drift) / eff_sig_f
            pending_f.append((t + horizon, z_f, q_z_f[0.10], q_z_f[0.90]))

        n_obs = len(crps_price)
        if n_obs < 25:
            continue
        eff_blocks = round(n_obs / max(1.0, float(horizon)), 1)
        mean_p = sum(crps_price) / n_obs
        mean_f = sum(crps_factor) / n_obs
        skill_vs_price = ((mean_p - mean_f) / mean_p * 100.0) if mean_p > 0 else 0.0

        dm_ref = scoring.diebold_mariano(crps_factor, crps_price, horizon=horizon)
        suppressed = bool(dm_ref["significance_suppressed"])
        n_eff = int(dm_ref["non_overlapping_eval_blocks"])
        dm_t_hln = float(dm_ref["dm_t_stat"])
        dm_p_hln = float(dm_ref["p_value"])
        dm_df = int(dm_ref["df"])
        dm_var_est = str(dm_ref.get("variance_method") or "hansen_hodrick_rectangular")

        # Align DM significance suppression strictly with scoring.diebold_mariano (`N_eff < 12`)
        if suppressed:
            verdict = "样本独立区块不足（N_eff < 12，仅作参考，继续积累实时样本）"
        elif skill_vs_price > 0:
            verdict = "本历史区间量化因子分位误差较低，前瞻优势待验证"
        else:
            verdict = "纯价格自适应基线占优（保持保守低权重融合）"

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
                "crps_skill_vs_price_pct": round(skill_vs_price, 2),
                "cov80_price_only_pct": round(100.0 * cov80_p / n_obs, 1),
                "cov80_factor_adjusted_pct": round(100.0 * cov80_f / n_obs, 1),
                "dm_t_stat_hln": None if suppressed else round(dm_t_hln, 2),
                "dm_p_value_hln": None if suppressed else round(dm_p_hln, 4),
                "dm_df": dm_df,
                "dm_method": "HH+HLN+Student-t",
                "dm_variance_estimator": dm_var_est,
                "dm_significance_suppressed": suppressed,
                "dm_suppression_reason": dm_ref["suppression_reason"],
                "dm_sign_note": "dm_t_stat_hln < 0 表示因子融合 CRPS 低于纯价格基线（HH+HLN+Student-t(N_eff-1)校正；N_eff<12抑制显著性）",
                "verdict_zh": verdict,
            }
        )

    return {
        "horizon": horizon,
        "news_history_used": False,
        "methodology_zh": (
            f"价格和跨市场量化因子回测，未含逐日封存新闻，无法证明实盘新闻层有预测增量。"
            f"历史数据按观察日截断，逐日首发版本及可用时刻未完全核证。"
            f"自适应共形回测（t日预测仅用严格早于t日的跨市场与利率数据，"
            f"统一使用实盘收缩参数 5日漂移×{LIVE_DRIFT_SHRINK_5D}（纯波动风险锥）/ 20日漂移×{LIVE_DRIFT_SHRINK_20D} / 波动×{LIVE_VOL_SHRINK}，"
            f"按分位CRPS、80%覆盖率与HH+HLN+Student-t(N_eff-1)校正DM检验对比；独立区块N_eff<12不宣称显著）"
        ),
        "targets": out_targets,
    }


def evaluate_ashare_panoramic(
    root: Path,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    include_backtest: bool = True,
) -> dict[str, Any]:
    """Run the complete 4-layer global/news/liquidity-to-A-share valuation & prediction engine."""
    repo = root.resolve()
    state_dir = repo / "equity/state"

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    history = None
    if as_of_override and cutoff_time(as_of_override) < cutoff_time(market_state["as_of_cst"]):
        if "." in __package__:
            from ..freeze_research_inputs import replay_inputs, replay_material_reader
        else:
            from freeze_research_inputs import replay_inputs, replay_material_reader
        history = replay_inputs(repo, cutoff_time(as_of_override))
        if history is None:
            raise ValueError("指定历史截点没有完整封存的 A 股评估输入")
        market_state = history["inputs"]["market_state"]

    def model_input(key: str, filename: str) -> dict[str, Any]:
        if history is None:
            return json.loads((state_dir / filename).read_text(encoding="utf-8"))
        doc = history["inputs"].get(key)
        if not isinstance(doc, dict):
            raise ValueError(f"指定历史截点缺少封存输入 {key}")
        return doc

    def quote_input(key, filename):
        return load_equity_model_shard(
            repo, filename, market_state.get("as_of_cst"), market_state.get("calendar_overrides"),
            frozen_input=history, frozen_key=key,
        )

    core_klines = quote_input("core_klines", "core.json")
    core_klines_spliced = splice_long_history_klines(
        repo,
        core_klines,
        cutoff_iso=market_state.get("as_of_cst"),
        max_bars=MAX_CONE_BARS,
    )
    etf_on = quote_input("etf_onshore_klines", "etfs_onshore.json")
    etf_cb = quote_input("etf_crossborder_klines", "etfs_crossborder.json")
    stocks_a_kl = quote_input("stocks_a_klines", "stocks_a.json")
    stock_ch = model_input("stock_challenger", "stock_challenger.json")
    deep_dossiers = model_input("deep_dossiers", "deep_dossiers.json")
    stock_fundamentals_by_code: dict[str, dict[str, Any]] = {}
    if history is None and (state_dir / "stock_fundamentals.json").is_file():
        try:
            sf_doc = json.loads((state_dir / "stock_fundamentals.json").read_text(encoding="utf-8"))
            for item in sf_doc.get("stocks") or []:
                if isinstance(item, dict) and item.get("market") == "a-share" and item.get("code"):
                    stock_fundamentals_by_code[str(item["code"]).strip().upper()] = item
        except (OSError, ValueError):
            stock_fundamentals_by_code = {}
    causal_state = build_active_causal_state(
        repo, extra_news=extra_news, as_of_override=as_of_override, historical_inputs=history
    )
    assessments = None
    if history is None and (state_dir / "valuation_checks/latest.json").is_file():
        assessments = reviewed_valuation_assessments(
            repo, cutoff_time(market_state["as_of_cst"]), market="a-share", include_split_guard=True
        )
    elif history and (review := history["inputs"].get("reviewed_ashare_valuation")):
        if review["as_of_cst"] != market_state["as_of_cst"]:
            raise ValueError("A 股历史估值的复核时点与本次截点不符")
        assessments = review["assessments"]
    if assessments is not None:
        stock_ch = {
            **stock_ch, "stocks": [
                {**row, "assessment": {**(row.get("assessment") or {}), **assessments[row["key"]]}}
                if row["key"] in assessments else row
                for row in stock_ch.get("stocks") or []
            ],
        }

    etf_klines_series = {}
    etf_klines_series.update(etf_on.get("series") or {})
    etf_klines_series.update(etf_cb.get("series") or {})

    # Layer B first so structural sector anchors feed Layer A (12 indices), Layer C (116 ETFs) & Layer D (76 stocks)
    sectors_eval = _evaluate_31_sectors(causal_state, market_state)
    sectors_by_name = {r["sector_zh"]: r for r in sectors_eval}

    legacy_valuation = history is not None and "equity_valuation_method" not in history["source_sha256"]
    cash_risk = risk_cones.cash_risk_calculator(
        _safe_walkforward_cone, "a-share", None if legacy_valuation else market_state["as_of_cst"],
        market_state.get("calendar_overrides"), MAX_CONE_BARS,
    )
    indices_eval = _evaluate_12_indices(causal_state, market_state, core_klines, sectors_by_name, risk_calculator=cash_risk)
    indices_by_code = {r["code"]: r for r in indices_eval}

    etfs_eval = _evaluate_116_onshore_etfs(
        causal_state, indices_by_code, sectors_by_name, etf_klines_series, market_state
    )
    stocks_eval = _evaluate_76_ashare_stocks(
        causal_state, stock_ch, deep_dossiers, stocks_a_kl, sectors_by_name,
        legacy_valuation_inputs=legacy_valuation, risk_calculator=cash_risk,
        stock_fundamentals_by_code=stock_fundamentals_by_code,
    )
    index_rebalance = causal_state.get("index_rebalance_review")
    if index_rebalance:
        changes = index_rebalance["verified_a_share_changes"]
        for stock in stocks_eval:
            if stock["code"] in changes:
                stock["index_rebalance_observations"] = [{
                    "event_id": index_rebalance["event_id"],
                    "benchmark_id": "ftse_china_a50",
                    "benchmark_name_zh": "富时中国 A50",
                    "listing_market": "a-share",
                    "change": changes[stock["code"]],
                    "stage": index_rebalance["stage"],
                    "published_on": index_rebalance["published_on"],
                    "received_at": index_rebalance["captured_at"],
                    "implementation_after_session": index_rebalance["implementation_after_session"],
                    "effective_session": index_rebalance["effective_session"],
                    "source_url": index_rebalance["source_url"],
                    "source_sha256": index_rebalance["source_sha256"],
                    "return_effect": None,
                }]

    financial_releases = history["inputs"].get("equity_financial_releases") if history else read_releases(repo)
    financial_coverage = None
    price_coverage = None
    if financial_releases is not None:
        cutoff = market_state["as_of_cst"]
        calendar = market_state.get("calendar_overrides")
        stock_series = stocks_a_kl["series"]
        def stock_bars(row):
            return stock_series.get(f"stk_{row['code']}", {}).get("bars", [])

        def _apply_live_cone(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
            return _apply_factor_to_cone(*args, direction_mode="vol_only", **kwargs)

        add_price_windows(stocks_eval, stock_bars, cash_risk, _apply_live_cone, horizons=(20,))
        _, daily = get_latest_shenwan_vintage(model_input("a_share_industries", "a_share_industries.json"), cutoff, calendar)

        def sector_closes(sector):
            rows = ((day, _safe_float((values.get(sector["code"]) or [None])[0]))
                    for day, values in sorted(daily.items()))
            return [[day, close, close, close, close] for day, close in rows if close is not None and close > 0]

        sector_bars = {sector["code"]: sector_closes(sector) for sector in sectors_eval}
        add_price_windows(sectors_eval, lambda row: sector_bars[row["code"]], cash_risk, _apply_live_cone)
        financial_coverage = add_equity_assessments(
            financial_releases, "a-share", cutoff, calendar, model_input("policy_calendar", "policy_calendar.json"),
            stocks_eval, sectors_eval, indices_eval, {k: v for k, v in INDEX_SECTOR_WEIGHTS.items() if k != "000832"},
            **({"material_reader": replay_material_reader(repo, history)} if history else {"evidence_root": repo}),
        )
        price_coverage = add_equity_price_freshness(financial_releases, "a-share", cutoff, calendar, (
            ("indices", indices_eval, lambda row: core_klines["series"].get(row["kline_id"], {}).get("bars", [])),
            ("sectors", sectors_eval, lambda row: sector_bars[row["code"]]),
            ("stocks", stocks_eval, stock_bars),
        ))
        for row in stocks_eval:
            if row.get("valuation_input_issue"):
                row["evidence_assessment"]["decision_basis"]["conclusion"] = "price_session_unresolved"

    # Strip internal forwarding field from indices_eval cleanly
    for idx_row in indices_eval:
        idx_row.pop("_crowding_shocks", None)

    backtest_5d = run_causal_factor_backtest(core_klines_spliced, horizon=5) if include_backtest else None
    backtest_20d = run_causal_factor_backtest(core_klines_spliced, horizon=20) if include_backtest else None

    # Evaluate 6-Gate Promotion Gate & 5-Axis Regime summary via shared governance helper
    # with strict replay isolation (`allow_disk_reads=(as_of_override is None)`).
    bt20_targets = (backtest_20d or {}).get("targets") or []
    bt20_ref = next((t for t in bt20_targets if t.get("code") == "000300"), bt20_targets[0] if bt20_targets else None)
    gold_for_axes = history["inputs"].get("gold_snapshot") if history else None
    governance = regime_axes.build_track_governance_block(
        bt20_ref,
        market_type="a_etf",
        m_family=max(1, len(bt20_targets)),
        repo_root=repo,
        market_state=market_state,
        gold_snapshot=gold_for_axes,
        core_klines=core_klines_spliced,
        allow_disk_reads=(as_of_override is None),
    )

    buyback_audit = causal_state.get("buyback_disclosure_audit")
    return {
        "schema_version": 2,
        "edition_id": causal_state["edition_id"],
        "as_of_date": causal_state["as_of_date"],
        "input_sha256": history["source_sha256"] if history else None,
        "as_of_cst": causal_state["as_of_cst"],
        "quote_shards": {name: doc["input_evidence"] for name, doc in (
            ("core", core_klines), ("stocks_a", stocks_a_kl), ("etfs_onshore", etf_on), ("etfs_crossborder", etf_cb),
        )},
        "gold_locked": causal_state["gold_locked"],
        **governance,
        "coverage": {
            "a_share_indices": len(indices_eval),
            "shenwan_sectors": len(sectors_eval),
            "onshore_etfs": len(etfs_eval),
            "a_share_stocks": len(stocks_eval),
            "factor_graph_nodes": len(FACTOR_NODES),
            "active_nodes": len(causal_state["active_nodes"]),
            "global_events_ingested": causal_state["global_event_count"],
            "disclosures_parsed": causal_state["disclosure_parsed_count"],
        },
        "quant_metrics": causal_state["quant_metrics"],
        **({"financial_evidence_coverage": financial_coverage} if financial_coverage is not None else {}),
        **({"price_evidence_coverage": price_coverage} if price_coverage is not None else {}),
        "active_factor_radar": causal_state["active_nodes"],
        **({"index_rebalance_review": index_rebalance} if index_rebalance else {}),
        **({"buyback_disclosure_audit": buyback_audit} if buyback_audit else {}),
        "indices_12": indices_eval,
        "sectors_31": sectors_eval,
        "onshore_etfs_116": etfs_eval,
        "a_share_stocks_76": stocks_eval,
        "causal_backtest": {
            "horizon_5d": backtest_5d,
            "horizon_20d": backtest_20d,
        } if include_backtest else None,
    }

"""5-Layer Panoramic US Equities & Cross-Border US ETFs Valuation & Prediction Engine.

Quantitatively connects ALL 5 concentric rings of Fed real rates, USD liquidity plumbing,
HY/CCC/private-credit stress, Cboe vol surface, US macro/earnings, AI capex/power, tariffs/export
controls, BoJ carry, energy, Gold Red-Light Mutex, and live SEC filings / QDII IOPV friction to:
  Layer A: ALL 8 US Benchmark Indices (`SPX`, `IXIC`, `NDX`, `DJI`, `IWM`, `RSP`, `SOX`, `VIX`):
           7 equity indices via constituent-weighted ERP vs live `US10Y` / `DFII10` + exact 3-leg
           causal bridge + stitched long-history GJR-HAR+ACI 5d/20d conformal cones;
           `VIX` strictly via Cboe Vol-Surface Regime & OU anchor (NEVER equity PE/ERP!).
  Layer B: ALL 11 US GICS Level-1 Sectors (anchored to SPDR `XL*`/`XLRE` klines + live constituent
           medians + multi-cycle structural anchors + 5d/20d conformal cones).
  Layer C: ALL 61 US / Ireland UCITS / Onshore US QDII / HKEX USD ETFs (covers all 58 core US/cross-
           border ETFs + 3 global/gold UCITS incl. `IB01` & `IGLN`; exact CN W-8BEN vs Ireland treaty
           WHT, `$60k` US-situs estate-tax flag, Gold Red-Light Lock with ZERO phantom FV hit, DNS
           duration mapping on bonds, QDII T-0 synthetic IOPV premium & halt haircuts, 1Y after-tax
           effective expected return).
  Layer D: ALL 80 US Core Stocks using the 7-method industry-adaptive valuation waterfall (§4 of US.md):
           (1) FCF + FwdPE ERP (with GAAP distortion guard for ABBV/JNJ/BKNG/AVGO & pseudo-defensive
               cap <=26x for COST/WMT),
           (2) Bank/Broker PB-ROTCE (`JPM`, `GS`, `SCHW`),
           (3) Insurer/Conglomerate P/BV + Combined Ratio (`CB`, `BRK.B`),
           (4) Alternative Asset Manager FRE+DE minus private-credit stress (`BX`),
           (5) US REIT P/AFFO & Implied Cap-Rate Spread (`EQIX`, `PLD` — NEVER GAAP PE!),
           (6) Rule-of-40 / EV-ARR + Hyper-Duration Guard (`PLTR`, `CRWD`, `NOW`, `CRM`, `FTNT`,
               `ANT` — strictly aligned with `valuation/engine.py`; NEVER `TSLA`/`RKLB`!),
           (7) Cyclical Peak-Inversion (`MU`), Distressed Credit CDS (`CRWV`, `ORCL` overlay),
               Crypto mNAV (`MSTR`, `COIN`, `银发〔2026〕42号` 0% compliance), & Gold Red-Light Lock
               (`NEM`, `FCX` — `gold_locked=True`, `new_buy_allowed=False`, ZERO phantom FV hit!).
  Layer E: Strictly Causal Walk-Forward Conformal Backtest on stitched `market_challenger_inputs/`
           + `core.json` (sorted quantiles passed to `_blended_conformal_quantiles`, CRPS, 80%/90%
           coverage, HLN-adjusted DM test suppressing significance when `effective_blocks < 4.0`).

Zero third-party runtime dependencies; strictly read-only on `gold/*` and `equity/state/*`;
deterministic and `< 1.5s` offline when `include_live_fetch=False`.
"""

from __future__ import annotations

import bisect
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

if __package__ and "." in __package__:
    from ..gir_core import tax_rules
    from ..gir_core.events import cutoff_time
    from ..gir_core.json_io import sha256_json
    from ..providers import us_fundamentals
    from ..providers.non_us_fundamentals import load_challenger_history_cache
    from ..valuation import engine as val_engine
else:  # pragma: no cover - script-dir top-level import
    from gir_core import tax_rules
    from gir_core.events import cutoff_time
    from gir_core.json_io import sha256_json
    from providers import us_fundamentals
    from providers.non_us_fundamentals import load_challenger_history_cache
    from valuation import engine as val_engine
from . import non_equity_v2, regime_axes, risk_cones, scoring
from .equity_financial_evidence import (
    add_equity_assessments, add_equity_price_freshness, add_price_windows,
    fundamental_assessment, read_releases, select_releases,
)
from .us_factor_graph import (
    US_CRYPTO_THERMO_STOCKS,
    US_ETF_PROFILES,
    US_FACTOR_NODES,
    US_GICS_L1,
    US_GOLD_LOCKED_STOCKS,
    US_INDICES,
    US_PEAK_CYCLE_STOCKS,
    US_PRIVATE_CREDIT_STRESS_STOCKS,
    US_PSEUDO_DEFENSIVE_STOCKS,
    US_REIT_STOCKS,
    US_STOCK_ARCHETYPES,
    get_us_etf_betas,
    get_us_stock_betas,
    propagate_us_node_impulses,
)
from .us_news_liquidity_engine import build_us_active_causal_state
from .news_liquidity_engine import equity_driver_history, load_equity_model_shard

# Unified calibrated shrinkage shared identically between LIVE cones and CAUSAL backtest.
# Zero-5d-Fake-Alpha invariant: 5-day cones strictly clamp factor drift to 0.0 (pure volatility/tail cone).
LIVE_DRIFT_SHRINK_5D: float = 0.0
LIVE_DRIFT_SHRINK_20D: float = 0.35
LIVE_DRIFT_SHRINK: float = LIVE_DRIFT_SHRINK_20D
LIVE_VOL_SHRINK: float = 0.60
MAX_CONE_BARS: int = 260

# Constituent GICS sector weights for the 7 US equity indices (§3.1 of US.md; each sums to 1.00)
US_INDEX_SECTOR_WEIGHTS: dict[str, dict[str, float]] = {
    "SPX": {
        "信息技术": 0.32, "金融": 0.13, "医疗保健": 0.11, "非必需消费": 0.11,
        "通信服务": 0.09, "工业": 0.08, "必需消费": 0.06, "能源": 0.035,
        "公用事业": 0.025, "原材料": 0.02, "房地产": 0.02,
    },
    "IXIC": {
        "信息技术": 0.50, "通信服务": 0.15, "非必需消费": 0.14, "医疗保健": 0.07,
        "金融": 0.04, "工业": 0.04, "必需消费": 0.03, "公用事业": 0.01,
        "能源": 0.01, "房地产": 0.005, "原材料": 0.005,
    },
    "NDX": {
        "信息技术": 0.52, "通信服务": 0.16, "非必需消费": 0.15, "医疗保健": 0.06,
        "必需消费": 0.05, "工业": 0.04, "公用事业": 0.015, "能源": 0.005,
    },
    "DJI": {
        "金融": 0.24, "信息技术": 0.20, "医疗保健": 0.15, "工业": 0.14,
        "非必需消费": 0.13, "必需消费": 0.06, "通信服务": 0.04, "能源": 0.02, "原材料": 0.02,
    },
    "IWM": {
        "金融": 0.18, "工业": 0.17, "医疗保健": 0.16, "信息技术": 0.14,
        "非必需消费": 0.10, "能源": 0.06, "房地产": 0.06, "原材料": 0.05,
        "必需消费": 0.03, "公用事业": 0.03, "通信服务": 0.02,
    },
    "RSP": {
        "工业": 0.15, "金融": 0.14, "信息技术": 0.14, "医疗保健": 0.13,
        "非必需消费": 0.10, "必需消费": 0.07, "房地产": 0.06, "公用事业": 0.06,
        "原材料": 0.06, "能源": 0.05, "通信服务": 0.04,
    },
    "SOX": {
        "信息技术": 1.00,
    },
}

US_INDEX_STYLE_PE_MULT: dict[str, float] = {
    "SPX": 1.00,
    "IXIC": 1.24,
    "NDX": 1.32,
    "DJI": 0.91,
    "IWM": 0.94,
    "RSP": 0.89,
    "SOX": 1.38,
}

# Net required forward ERP over live US10Y (Gordon-growth-adjusted: E/P = US10Y + net_ERP)
US_INDEX_FAIR_FWD_ERP_PCT: dict[str, float] = {
    "SPX": 1.45,
    "IXIC": 1.15,
    "NDX": 1.05,
    "DJI": 1.65,
    "IWM": 2.00,
    "RSP": 1.75,
    "SOX": 0.90,
}

# Multi-cycle structural fair anchors for ALL 11 US GICS Sectors:
# (method_key, val_method_zh, fair_fwd_pe_at_4pct_ust, fair_erp_pct, rate_dur_slope)
US_GICS_VALUATION_SPEC: dict[str, tuple[str, str, float, float, float]] = {
    "信息技术": ("fcf_fwd_pe_erp", "FCF+前瞻PE风险溢价与AI周期锚", 23.5, 0.70, 1.30),
    "金融": ("bank_pb_rotce", "PB-ROTCE与顺周期前瞻PE锚", 15.0, 2.20, 0.55),
    "工业": ("fcf_fwd_pe_erp", "资本品积压订单与前瞻PE风险溢价锚", 20.5, 1.30, 0.85),
    "医疗保健": ("fcf_fwd_pe_erp", "医药管线/器械前瞻PE与医保风险锚", 19.5, 1.30, 0.80),
    "能源": ("cyclical_peak_credit", "周期中枢现金流与油气实物对冲锚", 14.0, 2.50, 0.35),
    "非必需消费": ("fcf_fwd_pe_erp", "可选消费盈利增速与关税毛利锚", 21.0, 1.25, 1.05),
    "通信服务": ("fcf_fwd_pe_erp", "数字广告/流媒体/电信FCF与前瞻PE锚", 19.5, 1.30, 0.95),
    "公用事业": ("fcf_fwd_pe_erp", "类债股息利差+AI核电电力增长锚", 18.0, 1.65, 1.20),
    "必需消费": ("fcf_fwd_pe_erp", "必选消费前瞻PE锚（伪防御上限<=22x）", 21.0, 1.65, 1.10),
    "原材料": ("cyclical_peak_credit", "工业气体/铜金周期中枢EV/EBITDA锚", 18.0, 1.65, 0.60),
    "房地产": ("reit_p_affo", "REITs P/AFFO与隐含Cap-Rate相对10Y美债利差锚", 20.0, 1.60, 1.45),
}

# Explicit 7-Method Stock Regime Assignments (§4 of US.md)
_METHOD_BANK_PB_ROTCE: dict[str, dict[str, float]] = {
    "JPM": {"rotce_pct": 19.5, "g_pct": 4.5, "est_pb": 2.25, "fair_pe": 13.5},
    "GS": {"rotce_pct": 15.0, "g_pct": 4.0, "est_pb": 1.75, "fair_pe": 13.0},
    "SCHW": {"rotce_pct": 18.5, "g_pct": 5.0, "est_pb": 3.10, "fair_pe": 15.5},
}
_METHOD_INSURER_PBV_CR: dict[str, dict[str, float]] = {
    "CB": {"core_roe_pct": 14.5, "combined_ratio_pct": 84.1, "est_pb": 2.10, "fair_pe": 13.0},
    "BRK.B": {"core_roe_pct": 12.0, "combined_ratio_pct": 90.0, "est_pb": 1.62, "fair_pb": 1.60, "fair_op_pe": 16.5},
}
_METHOD_ALT_AM_FRE: frozenset[str] = frozenset({"BX"})
_METHOD_REIT_AFFO: dict[str, dict[str, float]] = {
    "EQIX": {"metric": "P/AFFO", "target_cap_spread_pct": 2.60, "ss_noi_growth_pct": 3.10, "default_mult": 24.0},
    "PLD": {"metric": "P/Core_FFO", "target_cap_spread_pct": 2.85, "ss_noi_growth_pct": 2.60, "default_mult": 20.4},
}
_METHOD_RULE40_SAAS: dict[str, dict[str, float]] = {
    "PLTR": {"rule40": 72.0, "est_ev_sales": 55.0, "fair_pe": 38.0},
    "CRWD": {"rule40": 52.0, "est_ev_sales": 22.0, "fair_pe": 36.0},
    "NOW": {"rule40": 54.0, "est_ev_sales": 11.5, "fair_pe": 27.0},
    "CRM": {"rule40": 42.0, "est_ev_sales": 4.5, "fair_pe": 19.0},
    "FTNT": {"rule40": 46.0, "est_ev_sales": 12.5, "fair_pe": 26.0},
    "ANT": {"rule40": 62.0, "est_ev_sales": 13.5, "fair_pe": 32.0},
}
_METHOD_CYCLICAL_CREDIT: frozenset[str] = frozenset(
    {"MU", "FCX", "NEM", "XOM", "CVX", "SLB", "LNG", "CCJ", "CRWV", "MSTR", "COIN"}
)
# Stocks with explicit growth-adjusted net forward ERP over US10Y under Method 1
# (Gordon equilibrium: E/P_fair = US10Y + net_ERP_after_secular_growth)
_STOCK_FAIR_ERP_OVERRIDE: dict[str, float] = {
    "NVDA": 0.25, "AVGO": 0.45, "MSFT": 0.50, "GOOGL": 0.70, "META": 0.80, "AMZN": 0.55,
    "AAPL": 0.95, "TSM": 1.10, "ASML": 0.70, "KLAC": 0.75, "LRCX": 0.80, "SNPS": 0.75,
    "ANET": 0.50, "COHR": 0.65, "AMD": 0.50, "ADI": 1.05, "DELL": 1.45, "ORCL": 1.60,
    "LLY": 0.30, "ISRG": 0.45, "VRTX": 0.70, "TMO": 1.00, "ABBV": 1.20, "ABT": 1.20,
    "JNJ": 1.50, "NVO": 1.10, "UNH": 1.40,
    "NFLX": 0.75, "TMUS": 1.05, "BKNG": 1.00, "V": 0.75, "SPGI": 0.85, "BLK": 1.25,
    "CME": 1.20, "CEG": 0.85, "VST": 1.05, "SO": 1.60, "GEV": 0.65, "ETN": 0.85,
    "VRT": 0.60, "CAT": 1.25, "GE": 0.95, "LMT": 1.40, "RTX": 1.20, "UNP": 1.30,
    "WM": 1.40, "LIN": 1.15, "WMB": 1.35, "HD": 1.35, "MCD": 1.45, "PM": 1.55,
    "COST": 1.95, "WMT": 1.95,
}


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


def _num(mapping: dict[str, Any], key: str, default: float) -> float:
    """Falsy-zero-safe numeric accessor (`0.0` is preserved, never replaced by `default`)."""
    val = _safe_float(mapping.get(key))
    return default if val is None else val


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


STITCHED_HISTORY_YEARS = ("2024", "2025", "2026")
US_CASH_INDEX_IDS = tuple(row["kline_id"] for row in US_INDICES)
STITCHED_INDEX_IDS = (*US_CASH_INDEX_IDS, "idx_TWII", "idx_N225")


def _load_stitched_index_bars(
    state_dir: Path,
    core_klines: dict[str, Any],
    target_kids: tuple[str, ...],
    cutoff: str,
    calendar_overrides=None,
) -> dict[str, list[list[Any]]]:
    """Stitch multi-year `market_challenger_inputs/` close history with recent OHLC bars from `core.json`.

    On overlapping dates, prefers real OHLC bars from `core.json` so Rogers-Satchell uses true
    intraday variance on the latest 150 sessions while extending history to ~730 sessions!
    """
    core_series = core_klines.get("series") or {}
    hist_by_kid: dict[str, dict[str, list[Any]]] = {kid: {} for kid in target_kids}
    for kid, rows in load_challenger_history_cache(
        state_dir.parent.parent, target_kids, min_year=int(min(STITCHED_HISTORY_YEARS)),
        known_at=cutoff, calendar_overrides=calendar_overrides,
    ).items():
        hist_by_kid[kid].update({day: [day, close, close, close, close, 0] for day, close in rows})

    # Overlay full OHLC bars from core.json (overwrites close-only bars on overlapping dates!)
    for kid in target_kids:
        for b in (core_series.get(kid) or {}).get("bars") or []:
            if (
                isinstance(b, list)
                and len(b) >= 5
                and all(isinstance(b[j], (int, float)) and b[j] > 0 for j in range(1, 5))
            ):
                d = str(b[0])[:10]
                hist_by_kid[kid][d] = [d, float(b[1]), float(b[2]), float(b[3]), float(b[4]), b[5] if len(b) > 5 else 0]

    return {kid: [bar for _, bar in sorted(dmap.items())] for kid, dmap in hist_by_kid.items()}


def _safe_walkforward_cone(
    bars: list[Any],
    *,
    horizon: int,
    implied_vol_ann_pct: float | None = None,
    session_days=None,
) -> dict[str, Any] | None:
    """Compute PIT GJR-HAR+ACI conformal risk cone with runtime bar cap (`MAX_CONE_BARS`)."""
    min_bars = 95 if horizon <= 5 else 115
    if not bars or len(bars) < min_bars:
        return None
    window = bars[-MAX_CONE_BARS:]
    try:
        return risk_cones.walkforward_conformal_risk_cone(
            window,
            horizon=horizon,
            implied_vol_ann_pct=implied_vol_ann_pct,
            session_days=session_days,
            minimum_bars=min_bars,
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


def _median(vals: list[float]) -> float | None:
    clean = sorted(v for v in vals if math.isfinite(v))
    if not clean:
        return None
    n = len(clean)
    return clean[n // 2] if n % 2 == 1 else 0.5 * (clean[n // 2 - 1] + clean[n // 2])


def _evaluate_11_gics_sectors(
    causal_state: dict[str, Any],
    fundamentals: dict[str, dict[str, Any]],
    etfs_offshore_series: dict[str, Any],
    *,
    legacy_valuation_inputs: bool = False,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer B: All 11 US GICS sectors anchored to SPDR `XL*`/`XLRE` klines & constituent medians."""
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    qm = causal_state.get("quant_metrics") or {}
    us10y = _num(qm, "us10y_pct", 4.94)
    dfii10 = _num(qm, "dfii10_pct", 2.79)

    # Group constituent clean multiples by GICS sector (exclude extreme loss/bubble outliers >120x from median)
    by_sec_pes: dict[str, list[float]] = {s: [] for s in US_GICS_L1}
    by_sec_counts: dict[str, int] = {s: 0 for s in US_GICS_L1}
    reit_affos: list[float] = []

    for ticker, rec in fundamentals.items():
        sec = str(rec.get("sector_zh") or "")
        if sec not in US_GICS_L1:
            continue
        by_sec_counts[sec] += 1
        if ticker in US_PEAK_CYCLE_STOCKS and not legacy_valuation_inputs:
            continue  # The dossier forward multiple is an unverified cycle scenario, not a comparable observation.
        if ticker in US_REIT_STOCKS:
            m = rec.get("affo_multiple") or rec.get("core_ffo_multiple")
            if m and m > 0:
                reit_affos.append(float(m))
            continue
        pe = rec.get("preferred_pe")
        if pe and 3.0 <= pe <= 120.0:
            # Guard MU peak-cycle low PE from distorting IT median downward
            if ticker == "MU" and pe < 6.0:
                pe = 13.5
            by_sec_pes[sec].append(float(pe))

    rows: list[dict[str, Any]] = []
    for sec_zh, meta in US_GICS_L1.items():
        spdr_code = meta["spdr"]
        bars = (etfs_offshore_series.get(f"etf_{spdr_code}") or {}).get("bars") or []
        closes = [float(b[4]) for b in bars if isinstance(b, list) and len(b) >= 5 and b[4] > 0]
        close_px = closes[-1] if closes else None
        chg_1d = round((closes[-1] / closes[-2] - 1.0) * 100.0, 2) if len(closes) >= 2 else None
        chg_20d = round((closes[-1] / closes[-21] - 1.0) * 100.0, 2) if len(closes) >= 21 else None
        px_pctile = round(100.0 * sum(1 for x in closes if x <= closes[-1]) / len(closes), 1) if closes else 50.0

        method_key, val_method_zh, fair_pe_base, fair_erp_pct, rate_dur = US_GICS_VALUATION_SPEC[sec_zh]
        # Dynamic rate-adjusted fair multiple anchored to live US10Y & DFII10
        fair_ey_pct = us10y + fair_erp_pct
        rate_fair_mult = max(9.0, min(26.0, 100.0 / max(3.5, fair_ey_pct)))

        raw_pe_list = by_sec_pes[sec_zh]
        n_pe_obs = len(raw_pe_list)
        small_sample_shrunk = False
        raw_med_mult: float | None = None

        if sec_zh == "房地产":
            raw_med_mult = round(_median(reit_affos) or 22.2, 2)
            shrunk_mult = raw_med_mult
            # Fair REIT AFFO multiple = 100 / (US10Y + 2.7% spread - 2.8% SS-NOI growth)
            fair_mult = round(100.0 / max(3.8, us10y + 2.70 - 2.80), 2)
            ey_pct = round(100.0 / shrunk_mult, 2)
            erp_pct = round(ey_pct - us10y, 2)
            struct_m = math.log(fair_mult / shrunk_mult) * 28.0
            metric_label = "P/AFFO"
        elif sec_zh == "必需消费":
            raw_med_mult = round(_median(raw_pe_list) or fair_pe_base, 2)
            if 0 < n_pe_obs < 5:
                # Empirical-Bayes small-sample shrinkage toward broad sector fair PE:
                # preserves observed raw median while preventing 3-stock pool (COST 45.85x)
                # from crowning XLP as a -30%+ sector bubble.
                small_sample_shrunk = True
                w_samp = n_pe_obs / (n_pe_obs + 8.0)
                capped_raw = min(raw_med_mult, fair_pe_base * 1.50)
                shrunk_mult = round(
                    math.exp(w_samp * math.log(max(5.0, capped_raw)) + (1.0 - w_samp) * math.log(fair_pe_base)),
                    2,
                )
            else:
                shrunk_mult = raw_med_mult
            # Pseudo-defensive hard cap <= 22x regardless of historical bubble!
            fair_mult = min(22.0, round(0.5 * fair_pe_base + 0.5 * rate_fair_mult, 2))
            ey_pct = round(100.0 / shrunk_mult, 2)
            erp_pct = round(ey_pct - us10y, 2)
            struct_m = math.log(fair_mult / shrunk_mult) * 26.0 + (erp_pct - fair_erp_pct) * 2.5
            metric_label = "Fwd_PE(小样本收缩·伪防御上限)" if small_sample_shrunk else "Fwd_PE(伪防御上限)"
        else:
            raw_med_mult = round(_median(raw_pe_list) or fair_pe_base, 2)
            if 0 < n_pe_obs < 5:
                small_sample_shrunk = True
                w_samp = n_pe_obs / (n_pe_obs + 8.0)
                capped_raw = min(raw_med_mult, fair_pe_base * 1.50)
                shrunk_mult = round(
                    math.exp(w_samp * math.log(max(5.0, capped_raw)) + (1.0 - w_samp) * math.log(fair_pe_base)),
                    2,
                )
            else:
                shrunk_mult = raw_med_mult
            fair_mult = round(0.45 * fair_pe_base + 0.55 * rate_fair_mult, 2)
            ey_pct = round(100.0 / shrunk_mult, 2)
            erp_pct = round(ey_pct - us10y, 2)
            struct_m = math.log(fair_mult / shrunk_mult) * 24.0 + (erp_pct - fair_erp_pct) * 3.0
            metric_label = "Fwd_PE(小样本收缩)" if small_sample_shrunk else "Fwd_PE"

        rel_150d = (50.0 - px_pctile) * 0.08
        base_mispricing = round(max(-26.0, min(26.0, 0.80 * struct_m + rel_150d)), 2)

        betas = {nid: float(node.sector_betas.get(sec_zh, 0.0)) for nid, node in US_FACTOR_NODES.items()}
        prop = propagate_us_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            erp_duration_mult=round(rate_dur * 0.50, 3),
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"]
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        cone5_raw = risk_calculator(bars, horizon=5)
        cone20_raw = risk_calculator(bars, horizon=20)
        cone5 = _apply_factor_to_cone(
            cone5_raw, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )
        cone20 = _apply_factor_to_cone(
            cone20_raw, horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )

        rows.append(
            {
                "code": meta["code"],
                "sector_zh": sec_zh,
                "sector_en": meta["en"],
                "spdr_etf": spdr_code,
                "constituent_count": by_sec_counts[sec_zh],
                "pe_sample_count": n_pe_obs,
                "small_sample_shrunk": small_sample_shrunk,
                "raw_constituent_median_multiple": raw_med_mult,
                "method_key": method_key,
                "val_method_zh": val_method_zh,
                "valuation_metric": metric_label,
                "spdr_close": round(close_px, 2) if close_px is not None else None,
                "chg_1d_pct": chg_1d,
                "chg_20d_pct": chg_20d,
                "px_pctile_150d": px_pctile,
                "constituent_median_multiple": raw_med_mult,
                "shrunk_sector_multiple": shrunk_mult,
                "fair_multiple_anchor": fair_mult,
                "implied_ey_pct": ey_pct,
                "erp_vs_us10y_pct": erp_pct,
                "fair_erp_pct": fair_erp_pct,
                "us10y_pct": us10y,
                "dfii10_pct": dfii10,
                "pseudo_defensive_warning": (sec_zh == "必需消费"),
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
                "top_drivers": prop["top_drivers"][:4],
            }
        )

    rows.sort(key=lambda r: r["adjusted_mispricing_pct"], reverse=True)
    return rows


def _evaluate_8_us_indices(
    causal_state: dict[str, Any],
    market_state: dict[str, Any],
    stitched_bars: dict[str, list[list[Any]]],
    sectors_by_name: dict[str, dict[str, Any]],
    *,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer A: All 8 US indices (7 equity indices via constituent ERP; VIX via Vol-Surface & OU anchor)."""
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    qm = causal_state.get("quant_metrics") or {}
    vol_surface = causal_state.get("vol_surface_regime") or {}
    us_mkt = (market_state.get("markets") or {}).get("us_stock") or {}

    us10y = _num(qm, "us10y_pct", 4.94)
    dfii10 = _num(qm, "dfii10_pct", 2.79)
    live_vix = _safe_float(vol_surface.get("vix"))
    spx_official_pe_fwd = _safe_float(us_mkt.get("pe_fwd"))
    spx_official_pe_ttm = _safe_float(us_mkt.get("pe_ttm"))

    results: list[dict[str, Any]] = []
    for idx_info in US_INDICES:
        code = idx_info["code"]
        kid = idx_info["kline_id"]
        name = idx_info["name"]
        bars = stitched_bars.get(kid) or []
        close_px = float(bars[-1][4]) if (bars and len(bars[-1]) >= 5) else None
        chg_1d = round((bars[-1][4] / bars[-2][4] - 1.0) * 100.0, 2) if (len(bars) >= 2 and bars[-2][4] > 0) else None
        chg_20d = round((bars[-1][4] / bars[-21][4] - 1.0) * 100.0, 2) if (len(bars) >= 21 and bars[-21][4] > 0) else None

        betas = {nid: float(node.index_betas.get(code, 0.0)) for nid, node in US_FACTOR_NODES.items()}

        if code == "VIX":
            # STRICTLY Vol-Surface Regime & Long-Run OU Mean Anchor (18.5) — NEVER equity PE or ERP!
            # Live vol/credit/rate stress is propagated strictly ONCE by the causal factor graph.
            vix_val = close_px if close_px is not None else (live_vix if live_vix is not None else 23.81)
            ou_fair_vix = 18.5
            # Base relative distance vs long-run OU mean (+ => VIX below long-run mean, upside vol risk)
            base_mispricing = round(max(-25.0, min(25.0, (ou_fair_vix / max(10.0, vix_val) - 1.0) * 35.0)), 2)

            prop = propagate_us_node_impulses(
                node_raw,
                betas,
                vol_only_intensities=vol_only,
                erp_duration_mult=0.0,
            )
            raw_adj = base_mispricing + prop["total_val_adj_pct"]
            adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

            cone5_raw = _safe_walkforward_cone(bars, horizon=5)
            cone20_raw = _safe_walkforward_cone(bars, horizon=20)
            cone5 = _apply_factor_to_cone(
                cone5_raw, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
            )
            cone20 = _apply_factor_to_cone(
                cone20_raw, horizon=20, drift_pct=prop["drift_20d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
            )

            vix_status = (
                "恐慌熔断警戒（>=30）"
                if vix_val >= 30.0
                else ("曲面倒挂警戒（偏高波动）" if vol_surface.get("backwardation") else "温和波动常态")
            )
            results.append(
                {
                    "rank": idx_info["rank"],
                    "code": code,
                    "kline_id": kid,
                    "name": name,
                    "style": idx_info["style"],
                    "close": round(vix_val, 2),
                    "chg_1d_pct": chg_1d,
                    "chg_20d_pct": chg_20d,
                    "val_method_key": "vol_surface_ou_regime",
                    "val_method_zh": "Cboe波动率曲面(UX1/UX2/SKEW/MOVE)与OU均值回归锚（非权益PE）",
                    "est_pe_ttm": None,
                    "est_fwd_pe": None,
                    "erp_fwd_pct": None,
                    "fair_erp_pct": None,
                    "ou_fair_vix_anchor": ou_fair_vix,
                    "vol_surface_regime": {**vol_surface, "ou_fair_vix_anchor": ou_fair_vix},
                    "base_mispricing_pct": base_mispricing,
                    "base_status_zh": vix_status,
                    "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                    "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                    "haircut_adj_pct": prop["haircut_adj_pct"],
                    "total_val_adj_pct": prop["total_val_adj_pct"],
                    "erp_shift_bp": 0.0,
                    "adjusted_mispricing_pct": adj_mispricing,
                    "is_clamped": abs(raw_adj) > 35.0,
                    "adjusted_status_zh": vix_status,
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

        # 7 US Equity Indices
        weights = US_INDEX_SECTOR_WEIGHTS[code]
        ey_w_sum = 0.0
        w_sum = 0.0
        sec_base_sum = 0.0
        for sec_zh, w in weights.items():
            sobj = sectors_by_name.get(sec_zh)
            if not sobj:
                continue
            mult = sobj.get("shrunk_sector_multiple") or sobj.get("constituent_median_multiple")
            if mult and mult > 0:
                ey_w_sum += w * (100.0 / float(mult))
                w_sum += w
            sec_base_sum += w * _num(sobj, "base_mispricing_pct", 0.0)

        raw_fwd_pe = (100.0 / (ey_w_sum / w_sum)) if w_sum > 0 else 20.0
        style_mult = US_INDEX_STYLE_PE_MULT.get(code, 1.0)
        # Anchor cross-index forward PE consistently to official SPX Fwd PE when available
        # (prevents DJI/RSP from appearing artificially more expensive than SPX due to equal-sample sector medians)
        if spx_official_pe_fwd and spx_official_pe_fwd > 0:
            est_fwd_pe = round(0.75 * (spx_official_pe_fwd * style_mult) + 0.25 * (raw_fwd_pe * (0.92 if code in ("DJI", "RSP") else 1.0)), 2)
        else:
            est_fwd_pe = round(raw_fwd_pe * style_mult, 2)
        est_pe_ttm: float | None = None
        extra_guard_note = ""

        if code == "SPX" and spx_official_pe_fwd:
            est_fwd_pe = round(spx_official_pe_fwd, 2)
            est_pe_ttm = round(spx_official_pe_ttm, 2) if spx_official_pe_ttm else None
        elif code == "IWM":
            # ~40% unprofitable Russell 2000 constituents -> apply 15% loss-company earnings quality haircut!
            est_fwd_pe = round(est_fwd_pe * 1.15, 2)
            extra_guard_note = "（已扣减约40%亏损小盘股15%盈利质量折价）"
        elif code == "SOX":
            # Cyclical memory/WFE trough-peak guard: prevent cycle-peak low PE from overstating cheapness
            est_fwd_pe = round(max(est_fwd_pe, 22.5), 2)
            extra_guard_note = "（已叠加存储/设备周期景气平滑保护）"

        ey_fwd_pct = round(100.0 / est_fwd_pe, 2) if est_fwd_pe > 0 else 4.0
        erp_fwd_pct = round(ey_fwd_pct - us10y, 2)
        fair_erp = US_INDEX_FAIR_FWD_ERP_PCT[code]
        erp_gap = erp_fwd_pct - fair_erp

        base_mispricing = round(max(-26.0, min(26.0, erp_gap * 5.2 + 0.22 * sec_base_sum)), 2)
        erp_dur = 0.68 if code in ("NDX", "IXIC", "SOX") else 0.52
        prop = propagate_us_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            erp_duration_mult=erp_dur,
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"]
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        iv_blend = live_vix if code == "SPX" else None
        cone5_raw = risk_calculator(bars, horizon=5, implied_vol_ann_pct=iv_blend)
        cone20_raw = risk_calculator(bars, horizon=20, implied_vol_ann_pct=iv_blend)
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
                "chg_20d_pct": chg_20d,
                "val_method_key": "constituent_fwd_erp",
                "val_method_zh": f"GICS成分加权前瞻ERP(对标10Y美债{us10y:.2f}%/DFII10 {dfii10:.2f}%){extra_guard_note}",
                "est_pe_ttm": est_pe_ttm,
                "est_fwd_pe": est_fwd_pe,
                "ey_fwd_pct": ey_fwd_pct,
                "erp_fwd_pct": erp_fwd_pct,
                "fair_erp_pct": fair_erp,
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
            }
        )

    return results


def _evaluate_us_etfs(
    causal_state: dict[str, Any],
    indices_by_code: dict[str, dict[str, Any]],
    sectors_by_name: dict[str, dict[str, Any]],
    etfs_offshore_series: dict[str, Any],
    etfs_cb_series: dict[str, Any],
) -> list[dict[str, Any]]:
    """Layer C: All 61 US / UCITS / Onshore US QDII / HKEX USD ETFs with exact tax, estate & IOPV friction."""
    etf_meta = causal_state.get("etf_meta") or {}
    etf_direct = causal_state.get("etf_direct_shocks") or {}
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    qm = causal_state.get("quant_metrics") or {}

    effr = _num(qm, "effr_pct", 3.88)
    us2y = _num(qm, "us2y_pct", 4.69)
    us10y = _num(qm, "us10y_pct", 4.94)
    us30y = _num(qm, "us30y_pct", 5.33)
    dfii10 = _num(qm, "dfii10_pct", 2.79)
    hy_oas = _num(qm, "hy_oas_bp", 377.0)
    usdcny_20d = _num(qm, "usd_cny_20d_pct", 0.0)
    # Annualized conservative FX drift cap for CNY unhedged QDII (live 20d direction bounded by [-5.5%, +3.0%])
    fx_drift_cny_1y_pct = round(max(-5.5, min(3.0, usdcny_20d * 2.5 - 1.5)), 2)

    # Fit Diebold-Li DNS curve on live US Treasury tenors for exact bond ETF pricing
    dns_curve = non_equity_v2.fit_dns_curve([0.25, 2.0, 10.0, 30.0], [effr, us2y, us10y, us30y])
    raw_tech_cap = _safe_float(qm.get("us_tech_new_cap_pct"))
    us_tech_new_cap_is_zero = raw_tech_cap is not None and raw_tech_cap <= 0.0

    rows: list[dict[str, Any]] = []
    for code, meta in sorted(etf_meta.items()):
        prof = US_ETF_PROFILES.get(code) or {}
        arch = str(prof.get("archetype") or "broad_us")
        ch = str(meta.get("channel") or "")
        ac = str(meta.get("asset_class") or "")
        reg = str(meta.get("region") or "")
        name = str(meta.get("name") or code)
        ter_pct = _num(meta, "fee_pct", 0.10)
        div_yield = _num(prof, "div_yield_pct", 1.20)
        foreign_l1_wht_pct = _num(prof, "foreign_l1_wht_pct", 0.0)
        gold_locked = bool(meta.get("gold_locked"))
        halt_active = bool(meta.get("halt_active"))
        is_qdii = (ch == "境内QDII")
        tech_locked = bool(prof.get("tech_cap_locked") and us_tech_new_cap_is_zero)

        # Consume canonical tax_rules SSOT for dividend tax (incl. EQQQ 32% distributing UCITS!)
        # and binary $60,000 USD US estate-tax mortality cliff (ZERO flat 25bp/yr expense drag!).
        tax_prof = tax_rules.resolve_etf_tax_profile(
            {"code": code, "channel": ch, "asset_class": ac, "region": reg, "gold_locked": gold_locked},
            as_of_date=str(causal_state.get("as_of_date") or "2026-12-03"),
        )
        estate_assessment = tax_prof["us_estate_tax"]
        us_estate_tax = bool(estate_assessment["is_us_situs"])
        distribution_policy: str | None = None
        if tax_prof["domicile"] == "ireland_ucits" or ch == "爱尔兰UCITS":
            div_tax_ssot = tax_prof["dividend_tax"]
            dist_pol = (
                "distributing"
                if (prof.get("accumulating") is False or div_tax_ssot.get("distribution_policy") == "distributing")
                else "accumulating"
            )
            distribution_policy = dist_pol
            fund_wht_rate = float(div_tax_ssot.get("fund_level_wht_pct") or 0.0) / 100.0
            ucits_div = tax_rules.ucits_effective_dividend_tax(dist_pol, fund_level_wht=fund_wht_rate)
            wht_cn_pct = float(ucits_div["effective_dividend_tax_pct"])
        else:
            wht_cn_pct = _num(prof, "wht_cn_pct", 10.0)

        betas = get_us_etf_betas(code)

        # Base valuation & underlying 1Y nominal expected return by archetype
        erp_dur = 1.05
        if arch == "cash_mmf":
            dur_y = _num(prof, "duration_y", 0.1)
            ytm = non_equity_v2.eval_dns_yield(dns_curve, max(0.08, dur_y))
            base_mispricing = round(max(-4.0, min(6.0, (ytm - 3.20) * 2.0)), 2)
            underlying_1y_ret = round(ytm, 2)
            val_method_zh = f"美元短债/现金票息锚（DNS估算收益率 {ytm:.2f}%，久期 {dur_y:.2f}y）"
            erp_dur = 0.25
        elif arch in ("fi_short", "fi_tips", "fi_agg", "fi_hy", "fi_long"):
            dur_y = _num(prof, "duration_y", 5.0)
            ytm = non_equity_v2.eval_dns_yield(dns_curve, min(30.0, max(1.5, dur_y * 1.15)))
            if arch == "fi_hy":
                ytm += hy_oas / 100.0
                # HY fair OAS ~420bp -> current 377bp slightly tight; CCC stress weighs via factor graph
                base_mispricing = round(max(-12.0, min(12.0, (hy_oas - 430.0) / 35.0)), 2)
                val_method_zh = f"DNS信用久期锚（久期 {dur_y:.1f}y，HY OAS {hy_oas:.0f}bp）"
            elif arch == "fi_tips":
                base_mispricing = round(max(-10.0, min(12.0, (dfii10 - 1.85) * 4.2)), 2)
                val_method_zh = f"0-5Y TIPS实际利率锚（久期 {dur_y:.1f}y，DFII10 {dfii10:.2f}%）"
            elif arch == "fi_long":
                # 20Y+ UST: carry attractive at 5.33%, but extreme term-premium & fiscal auction duration risk
                base_mispricing = round(max(-14.0, min(14.0, (us30y - 4.85) * 5.0)), 2)
                val_method_zh = f"20Y+超长美债DNS久期曲线锚（久期 {dur_y:.1f}y，30Y {us30y:.2f}%）"
            else:
                base_mispricing = round(max(-10.0, min(10.0, (ytm - 4.10) * 3.5)), 2)
                val_method_zh = f"DNS美债收益率曲线久期锚（久期 {dur_y:.1f}y，估息 {ytm:.2f}%）"
            underlying_1y_ret = round(ytm, 2)
            erp_dur = min(1.6, 0.35 + dur_y * 0.07)
        elif arch in ("gold_physical", "gold_miner"):
            # Spot parity base (0.0%) — live real-rate DFII10 impulse is propagated strictly ONCE
            # via `US_FED_REAL_RATE_PATH`, and Gold Red-Light Lock incurs ZERO phantom FV hit!
            base_mispricing = 0.0
            underlying_1y_ret = 4.5
            val_method_zh = (
                "金矿股经营杠杆现货锚（实际利率冲击由因子图单一传导；黄金红灯仅作交易禁令，零虚扣公允估值）"
                if arch == "gold_miner"
                else "实物黄金现货平价锚（实际利率冲击由因子图单一传导；黄金红灯仅作交易禁令，零虚扣公允估值）"
            )
            erp_dur = 0.85 if arch == "gold_miner" else 0.50
        elif arch in ("sector_spdr", "reit_spdr"):
            sec_zh = str(prof.get("sector_zh") or "")
            sobj = sectors_by_name.get(sec_zh) or {}
            base_mispricing = _num(sobj, "base_mispricing_pct", 0.0)
            ey_est = _num(sobj, "implied_ey_pct", 5.0)
            underlying_1y_ret = round(ey_est + 2.5, 2)
            val_method_zh = f"穿透GICS {sec_zh}行业估值锚（{sobj.get('val_method_zh') or 'SPDR'}）"
        else:
            u_code = str(prof.get("underlying") or "SPX")
            uobj = indices_by_code.get(u_code) or indices_by_code.get("SPX") or {}
            base_mispricing = _num(uobj, "base_mispricing_pct", 0.0)
            if prof.get("iwm_blend") is not None:
                w = float(prof["iwm_blend"])
                base_mispricing = (1.0 - w) * base_mispricing + w * _num(indices_by_code.get("IWM") or {}, "base_mispricing_pct", 0.0)
            if prof.get("spx_blend") is not None:
                w = float(prof["spx_blend"])
                base_mispricing = (1.0 - w) * base_mispricing + w * _num(indices_by_code.get("SPX") or {}, "base_mispricing_pct", 0.0)
            if prof.get("rsp_blend") is not None:
                w = float(prof["rsp_blend"])
                base_mispricing = (1.0 - w) * base_mispricing + w * _num(indices_by_code.get("RSP") or {}, "base_mispricing_pct", 0.0)
            if prof.get("ndx_blend") is not None:
                w = float(prof["ndx_blend"])
                base_mispricing = (1.0 - w) * base_mispricing + w * _num(indices_by_code.get("NDX") or {}, "base_mispricing_pct", 0.0)
            if prof.get("sox_blend") is not None:
                w = float(prof["sox_blend"])
                base_mispricing = (1.0 - w) * base_mispricing + w * _num(indices_by_code.get("SOX") or {}, "base_mispricing_pct", 0.0)
            if arch in ("non_us_eu", "non_us_em"):
                # Non-US EU/EM markets trade at structural PE discount vs US
                base_mispricing = round(base_mispricing + 4.5, 2)
            elif arch == "non_us_global":
                nw = _num(prof, "non_us_weight", 0.35)
                base_mispricing = round(base_mispricing + nw * 4.0, 2)
            base_mispricing = round(max(-26.0, min(26.0, base_mispricing)), 2)
            ey_est = _num(uobj, "ey_fwd_pct", 5.5)
            underlying_1y_ret = round(ey_est + 3.0, 2)
            if is_qdii:
                val_method_zh = f"穿透{uobj.get('name', u_code)}+USD/CNY汇兑+合成T-0 IOPV溢价折价锚"
            elif ch == "爱尔兰UCITS":
                if distribution_policy == "distributing":
                    val_method_zh = f"爱尔兰UCITS分红型穿透{uobj.get('name', u_code)}（15%爱美基金层预扣不可抵扣+20%境内个税=32%实际股息税·免美国遗产税）"
                else:
                    val_method_zh = f"爱尔兰UCITS穿透{uobj.get('name', u_code)}（15%爱美协定预扣·免美国遗产税）"
            else:
                val_method_zh = f"穿透{uobj.get('name', u_code)}指数前瞻ERP锚"

        dshocks = list(etf_direct.get(code) or [])
        prop = propagate_us_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            direct_shocks=dshocks,
            erp_duration_mult=round(erp_dur * 0.50, 3),
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"]
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        # Exact After-Tax & Friction 1Y Expected Return via canonical tax_rules SSOT:
        # - Distributing Ireland UCITS (e.g. EQQQ) reflects exact 32% effective dividend tax (1 - 0.85 * 0.80).
        # - US NRA estate tax is modeled strictly as a binary $60,000 USD mortality-cliff flag
        #   (`annualized_fee_equivalent_bp == 0.0`, NEVER an arbitrary flat 25 bp/yr expense drag!).
        div_wht_drag_pct = round(div_yield * (wht_cn_pct / 100.0), 3)
        foreign_l1_wht_drag_pct = round(div_yield * (foreign_l1_wht_pct / 100.0), 3)
        estate_tax_penalty_pct = round(float(estate_assessment.get("annualized_fee_equivalent_bp") or 0.0) / 100.0, 4)
        eff_prem = meta.get("effective_premium_pct")
        premium_available = isinstance(eff_prem, (float, int))
        iopv_excess_drag_pct = round(max(0.0, eff_prem - 1.5), 2) if premium_available and (is_qdii or eff_prem >= 2.0) else 0.0
        halt_penalty_pct = 1.5 if halt_active else 0.0
        fx_drag_1y = fx_drift_cny_1y_pct if is_qdii else 0.0

        eff_return_1y_pct = round(
            underlying_1y_ret
            - ter_pct
            - div_wht_drag_pct
            - foreign_l1_wht_drag_pct
            - estate_tax_penalty_pct
            - iopv_excess_drag_pct
            - halt_penalty_pct
            + fx_drag_1y,
            2,
        )

        # Action Status Compliance Priority: Gold Lock > QDII Halt/High Premium > Tech Red Cap > Mispricing
        if is_qdii and not premium_available:
            eff_return_1y_pct = None
        qdii_high_premium = is_qdii and premium_available and eff_prem >= 3.0
        new_buy_allowed = not (
            gold_locked or tech_locked or halt_active or (is_qdii and not premium_available) or qdii_high_premium
        )
        if gold_locked:
            action_status = "红灯禁开新仓（黄金互斥锁）"
        elif halt_active:
            action_status = "临停高溢价警戒（严禁场内追高）"
        elif is_qdii and not premium_available:
            action_status = "同刻折溢价待核，跨境买入成本和一年净回报暂不可比"
        elif qdii_high_premium:
            action_status = "QDII高溢价警戒（优先场外/离岸替代）"
        elif prof.get("pseudo_defensive"):
            action_status = "伪防御高估值警戒（慎作避险替代）"
        elif tech_locked:
            action_status = "红灯科技新仓0%封顶（暂不开新仓）"
        else:
            action_status = _mispricing_label(adj_mispricing)

        bars = (
            (etfs_cb_series.get(f"etf_{code}") or {}).get("bars")
            if is_qdii
            else (etfs_offshore_series.get(f"etf_{code}") or {}).get("bars")
        ) or []
        close_px = meta.get("close") if meta.get("close") is not None else (
            float(bars[-1][4]) if (bars and len(bars[-1]) >= 5) else None
        )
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
                "region": reg,
                "archetype": arch,
                "close": round(float(close_px), 3) if close_px is not None else None,
                "nav": meta.get("nav"),
                "nav_verified": bool(meta.get("nav_verified")),
                "deviation_pct": meta.get("deviation_pct"),
                "synthetic_iopv_premium_pct": meta.get("synthetic_iopv_premium_pct"),
                "effective_premium_pct": meta.get("effective_premium_pct"),
                "iopv_source": meta.get("iopv_source"),
                "iopv_observation": meta.get("iopv_observation"),
                **({"premium_input_evidence": {
                    **meta["premium_input_evidence"],
                    "selected_premium_pct": eff_prem,
                    "return_1y_deduction_pct": round(iopv_excess_drag_pct, 2) if premium_available else None,
                }} if is_qdii and meta.get("premium_input_evidence") else {}),
                "halt_active": meta.get("halt_active"),
                "fee_pct": round(ter_pct, 3),
                "div_yield_pct": round(div_yield, 2),
                "distribution_policy": distribution_policy,
                "wht_rate_cn_pct": wht_cn_pct,
                "div_wht_drag_pct": div_wht_drag_pct,
                "foreign_l1_wht_pct": foreign_l1_wht_pct,
                "foreign_l1_wht_drag_pct": foreign_l1_wht_drag_pct,
                "us_estate_tax_flag": us_estate_tax,
                "us_estate_tax_model": estate_assessment["model_type"],
                "estate_tax_threshold_usd": estate_assessment["threshold_usd"] if us_estate_tax else None,
                "us_estate_tax_mortality_cliff_flag": us_estate_tax,
                "gold_locked": gold_locked,
                "new_buy_allowed": new_buy_allowed,
                "tech_new_cap_locked": tech_locked,
                "pseudo_defensive_flag": bool(prof.get("pseudo_defensive")),
                "effective_expected_return_1y_pct": eff_return_1y_pct,
                "return_1y_breakdown": {
                    "underlying_1y_ret_pct": underlying_1y_ret,
                    "ter_drag_pct": round(-ter_pct, 3),
                    "wht_drag_pct": round(-div_wht_drag_pct, 3),
                    "foreign_l1_wht_drag_pct": round(-foreign_l1_wht_drag_pct, 3),
                    "estate_tax_risk_penalty_pct": 0.0 if estate_tax_penalty_pct == 0.0 else round(-estate_tax_penalty_pct, 2),
                    "iopv_excess_drag_pct": round(-iopv_excess_drag_pct, 2) if premium_available or not is_qdii else None,
                    "halt_penalty_pct": round(-halt_penalty_pct, 2),
                    "fx_drift_cny_pct": fx_drag_1y,
                },
                "val_method_zh": val_method_zh,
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


# Reviewed SEC 8-K exhibit 0001108524-26-000258, three-month accounting columns.
# This digest binds the transcribed metrics to the filing identity and receipt.
_CRM_REVIEWED_VALUATION_DIGESTS = frozenset({"71c205ab70370b6d9091397f96662f91047526a037f04c96b4762278822f7b11"})


def _crm_reported_valuation_inputs(doc: dict[str, Any] | None, cutoff: str) -> dict[str, Any] | None:
    """Prepare comparable quarterly observations for the CRM SaaS valuation only."""
    if doc is None:
        return None
    selected = select_releases(doc, "us-stock", cutoff).get("us-stock:CRM")
    if selected is None:
        return None
    row, _ = selected
    period, source, metrics = row["period"], row["source"], row["metrics"]
    if (
        row.get("issuer_cik") != 1108524
        or (period["kind"], period["currency"], period["accounting"]) != ("quarter", "USD", "US_GAAP")
        or not 0 <= (cutoff_time(cutoff).date() - date.fromisoformat(period["end"])).days <= 180
        or row.get("cash_flow_exception")
    ):
        return None
    reviewed = {
        "security": row["security"],
        "issuer_cik": row["issuer_cik"],
        "period": period,
        "source": {key: source.get(key) for key in ("url", "sha256", "bytes", "received_at", "published_on", "published_at")},
        "metrics": {key: metrics.get(key) for key in ("revenue", "operating_profit", "operating_cash_flow")},
    }
    review_digest = sha256_json(reviewed, newline=False)
    if review_digest not in _CRM_REVIEWED_VALUATION_DIGESTS:
        return None
    assessment = fundamental_assessment(row)
    sales_growth = assessment["revenue_yoy_pct"]
    if sales_growth is None or assessment["profit_margin_change_pp"] is None or assessment["cash_flow_margin_change_pp"] is None:
        return None
    revenue = metrics["revenue"][0]
    operating_margin = 100.0 * metrics["operating_profit"][0] / revenue
    operating_cash_flow_margin = 100.0 * metrics["operating_cash_flow"][0] / revenue
    return {
        "period": period,
        "source": source,
        "review_sha256": review_digest,
        "revenue_yoy_pct": sales_growth,
        "operating_margin_pct": round(operating_margin, 4),
        "operating_cash_flow_margin_pct": round(operating_cash_flow_margin, 4),
        "operating_cash_flow_yoy_pct": assessment["cash_flow_yoy_pct"],
        "operating_profit_margin_change_pp": assessment["profit_margin_change_pp"],
    }


def _rule40_fair_ev_sales(rule40: float, real_yield_pct: float) -> float:
    log_multiple = 1.15 + 0.025 * rule40 - 0.18 * real_yield_pct
    return round(math.exp(max(math.log(2.5), min(math.log(18.0), log_multiple))), 2)


def _evaluate_80_us_stocks(
    causal_state: dict[str, Any],
    fundamentals: dict[str, dict[str, Any]],
    stocks_us_klines: dict[str, Any],
    sectors_by_name: dict[str, dict[str, Any]],
    *,
    crm_reported_inputs: dict[str, Any] | None = None,
    legacy_valuation_inputs: bool = False,
    risk_calculator=_safe_walkforward_cone,
) -> list[dict[str, Any]]:
    """Layer D: All 80 US core stocks via the 7-Method Industry-Adaptive Valuation Waterfall (§4 of US.md)."""
    node_raw = causal_state.get("node_raw_intensities") or {}
    vol_only = causal_state.get("vol_only_intensities") or {}
    stock_direct = causal_state.get("stock_direct_shocks") or {}
    qm = causal_state.get("quant_metrics") or {}
    global_gold_locked = bool(causal_state.get("gold_locked"))

    us10y = _num(qm, "us10y_pct", 4.94)
    dfii10 = _num(qm, "dfii10_pct", 2.79)
    ccc_oas = _num(qm, "ccc_oas_bp", 1417.0)
    cw_cds_snap = _num(qm, "coreweave_cds_bp", 1314.0)
    btc_usd = _num(qm, "btc_usd_readonly", 59333.0)
    kl_series = stocks_us_klines.get("series") or {}
    tech_cap = _safe_float(qm.get("us_tech_new_cap_pct"))

    # Build unified SSOT paradigm & peer pool from in-memory fundamentals (100% replay-safe)
    ssot_recs_by_ticker: dict[str, dict[str, Any]] = {}
    ssot_peers_by_paradigm: dict[str, list[dict[str, Any]]] = {}
    for tk, r_f in sorted(fundamentals.items()):
        p_ssot = val_engine.classify_valuation_paradigm("us-stock", tk, r_f.get("sector_zh"), r_f.get("name"))
        xbrl_cf = r_f.get("xbrl_companyfacts") if isinstance(r_f.get("xbrl_companyfacts"), dict) else {}

        def _rf_pick(*keys: str) -> float | None:
            for k in keys:
                val = _safe_float(r_f.get(k))
                if val is not None:
                    return val
                val = _safe_float(xbrl_cf.get(k))
                if val is not None:
                    return val
            return None

        raw_pe_basis = str(r_f.get("pe_basis") or "").strip()
        is_reit_affo = p_ssot == "reits_p_affo" or raw_pe_basis == "reit_affo_only"
        filed_pe = _safe_float(r_f.get("filed_annual_pe"))
        pref_pe_ssot = _safe_float(r_f.get("preferred_pe"))
        if is_reit_affo:
            ssot_pe = None
            ssot_pe_basis = "reit_affo_only"
        elif filed_pe is not None:
            ssot_pe = filed_pe
            ssot_pe_basis = "sec_filed_annual_pe"
        elif pref_pe_ssot is not None:
            ssot_pe = pref_pe_ssot
            ssot_pe_basis = raw_pe_basis or "preferred_pe"
        else:
            ssot_pe = None
            ssot_pe_basis = raw_pe_basis or "missing"

        s_rec: dict[str, Any] = {
            "market": "us-stock",
            "code": tk,
            "name": r_f.get("name"),
            "sector": r_f.get("sector_zh"),
            "valuation_paradigm": p_ssot,
            "pe_ttm": ssot_pe,
            "pb": _rf_pick("pb_ratio", "p_b"),
            "p_affo": _rf_pick("affo_multiple", "core_ffo_multiple", "p_ffo"),
            "dividend_yield_pct": _rf_pick("div_yield_pct", "dividend_yield_pct"),
            "operating_margin_pct": _rf_pick("opm_pct"),
            "eps_ttm": r_f.get("filed_annual_eps") if r_f.get("filed_annual_eps") is not None else r_f.get("annual_eps"),
            "pe_basis": ssot_pe_basis,
            "p_tbv": _rf_pick("p_tbv"),
            "rotce_pct": _rf_pick("rotce_pct"),
            "fcf_yield_pct": _rf_pick("fcf_yield_pct"),
            "sbc_adj_fcf_yield_pct": _rf_pick("sbc_adj_fcf_yield_pct", "sbc_adjusted_fcf_yield_pct"),
            "ev_to_ebitda": _rf_pick("ev_to_ebitda", "ev_ebitda"),
            "rule_of_40_pct": _rf_pick("rule_of_40_pct"),
        }
        ssot_recs_by_ticker[tk] = s_rec
        ssot_peers_by_paradigm.setdefault(p_ssot, []).append(s_rec)

    rows: list[dict[str, Any]] = []
    for ticker, rec in sorted(fundamentals.items()):
        accounting_valuation = None
        cycle_valuation_scenario = None
        sector_zh = str(rec.get("sector_zh") or "")
        ssot_rec = ssot_recs_by_ticker[ticker]
        ssot_paradigm = str(ssot_rec["valuation_paradigm"])
        sec_obj = sectors_by_name.get(sector_zh) or {}
        sec_base = _num(sec_obj, "base_mispricing_pct", 0.0)
        close_px = rec.get("close")
        gaap_pe = rec.get("gaap_pe_annual")
        fwd_pe = rec.get("fwd_pe_mid")
        pref_pe = rec.get("preferred_pe")
        eps_yoy = rec.get("eps_yoy_pct")
        gaap_distortion = bool(rec.get("gaap_distortion"))
        is_loss_gaap = bool(rec.get("is_loss_making_gaap"))

        gold_locked = bool(global_gold_locked and ticker in US_GOLD_LOCKED_STOCKS)
        tech_locked = tech_cap is not None and tech_cap <= 0.0 and (
            sector_zh == "信息技术" or US_STOCK_ARCHETYPES.get(ticker, "").startswith(("A_", "B_", "C_", "D_"))
        )
        new_buy_allowed = not (gold_locked or tech_locked or ticker in US_CRYPTO_THERMO_STOCKS)
        pseudo_def_guard = ticker in US_PSEUDO_DEFENSIVE_STOCKS
        peak_cycle_guard = False
        hyper_duration_guard = False
        private_credit_guard = ticker in US_PRIVATE_CREDIT_STRESS_STOCKS
        crypto_compliance_note = (
            "银发〔2026〕42号：境内虚拟货币业务禁令，本项目加密配置严格为0%"
            if ticker in US_CRYPTO_THERMO_STOCKS
            else ""
        )

        val_regime = "fcf_fwd_pe_erp"
        val_method_zh = "前瞻或年度市盈率与盈利风险溢价（对标10年期美债）"
        valuation_metric_used = "Fwd_PE" if fwd_pe is not None else "Operating_PE"
        gaap_pe_ignored = False
        active_multiple: float | None = pref_pe
        fair_multiple: float | None = None
        erp_dur = 1.10
        caveats: list[str] = []

        # === WATERFALL METHOD 2: US BANK / BROKER PB-ROTCE ===
        if ticker in _METHOD_BANK_PB_ROTCE:
            val_regime = "bank_pb_rotce"
            val_method_zh = "美国银行/券商PB-ROTCE(Ke=US10Y+4.5%)与前瞻PE双锚"
            valuation_metric_used = "PB_ROTCE+Fwd_PE"
            spec = _METHOD_BANK_PB_ROTCE[ticker]
            ke = us10y + 4.50
            fair_pb = max(0.80, (spec["rotce_pct"] - spec["g_pct"]) / max(2.5, ke - spec["g_pct"]))
            pb_m = math.log(fair_pb / spec["est_pb"]) * 26.0
            pe_use = fwd_pe if fwd_pe is not None else (pref_pe if pref_pe is not None else spec["fair_pe"])
            pe_m = math.log(spec["fair_pe"] / pe_use) * 24.0
            base_mispricing = round(max(-26.0, min(26.0, 0.50 * pb_m + 0.50 * pe_m)), 2)
            active_multiple = pe_use
            fair_multiple = round(spec["fair_pe"], 2)
            erp_dur = 0.75

        # === WATERFALL METHOD 3: INSURER / CONGLOMERATE P/BV + COMBINED RATIO ===
        elif ticker in _METHOD_INSURER_PBV_CR:
            val_regime = "insurer_pbv_cr"
            spec = _METHOD_INSURER_PBV_CR[ticker]
            ke = us10y + 4.00
            if ticker == "BRK.B":
                val_method_zh = "伯克希尔SOTP分部与市净率PB(1.62x)/剔现金实业经营PE(禁用GAAP)"
                valuation_metric_used = "SOTP_PB+ExCash_OpPE"
                gaap_pe_ignored = True
                pb_cur = _num(rec, "pb_ratio", spec["est_pb"])
                op_pe = _num(rec, "ex_cash_op_pe", 17.3)
                pb_m = math.log(spec["fair_pb"] / pb_cur) * 28.0
                pe_m = math.log(spec["fair_op_pe"] / op_pe) * 22.0
                base_mispricing = round(max(-24.0, min(24.0, 0.55 * pb_m + 0.45 * pe_m)), 2)
                active_multiple = pb_cur
                fair_multiple = spec["fair_pb"]
                caveats.append("禁用FASB股票未实现公允损益GAAP EPS，采用SOTP市净率与剔现金实业经营PE")
            else:
                val_method_zh = "财险P/BV+承保综合成本率(CR<92%奖惩)+前瞻PE双锚"
                valuation_metric_used = "PB_CR+Fwd_PE"
                cr_pct = _num(rec, "combined_ratio_pct", spec["combined_ratio_pct"])
                cr_bonus = max(-0.20, min(0.45, (92.0 - cr_pct) / 20.0))
                fair_pb = max(0.95, 1.0 + (spec["core_roe_pct"] - ke) / max(2.5, ke - 4.0) + cr_bonus)
                pb_m = math.log(fair_pb / spec["est_pb"]) * 25.0
                pe_use = fwd_pe if fwd_pe is not None else (pref_pe if pref_pe is not None else spec["fair_pe"])
                pe_m = math.log(spec["fair_pe"] / pe_use) * 24.0
                base_mispricing = round(max(-24.0, min(24.0, 0.50 * pb_m + 0.50 * pe_m)), 2)
                active_multiple = pe_use
                fair_multiple = spec["fair_pe"]
            erp_dur = 0.70

        # === WATERFALL METHOD 4: ALTERNATIVE ASSET MANAGER FRE + DE MINUS PRIVATE CREDIT ===
        elif ticker in _METHOD_ALT_AM_FRE:
            val_regime = "alt_am_fre_de"
            val_method_zh = "另类资管FRE/DE与结构性非流动性折价锚（实时私募信贷压力由信用因子单一传导）"
            valuation_metric_used = "FRE_DE_Structural"
            pe_use = fwd_pe if fwd_pe is not None else (pref_pe if pref_pe is not None else 15.8)
            fair_fre_pe = 18.5
            # Structural asset-class illiquidity discount (-4.5%) ONLY; live CCC/BCRED stress is
            # carried strictly ONCE by `US_HY_CCC_PRIVATE_CREDIT` (beta 2.20) to eliminate double-counting!
            struct_illiquidity_disc = 4.5
            raw_fre_m = math.log(fair_fre_pe / pe_use) * 22.0
            base_mispricing = round(max(-26.0, min(20.0, raw_fre_m - struct_illiquidity_disc)), 2)
            active_multiple = pe_use
            fair_multiple = fair_fre_pe
            erp_dur = 1.25
            caveats.append(
                f"私募另类资管结构性非流动性折价 -{struct_illiquidity_disc:.1f}%（参考CCC利差 {ccc_oas:.0f}bp 与BCRED 5%赎回闸门，实时信用冲击由因子图单一传导避免重复扣减）"
            )

        # === WATERFALL METHOD 5: US REIT P/AFFO & IMPLIED CAP-RATE SPREAD (NEVER GAAP PE!) ===
        elif ticker in _METHOD_REIT_AFFO:
            val_regime = "reit_p_affo"
            spec = _METHOD_REIT_AFFO[ticker]
            metric_name = spec["metric"]
            val_method_zh = f"美国REITs {metric_name}与隐含Cap-Rate相对10Y美债利差锚（严格禁用GAAP PE）"
            valuation_metric_used = metric_name
            gaap_pe_ignored = True
            reit_key = "affo_multiple" if ticker == "EQIX" else "core_ffo_multiple"
            cur_mult = _num(rec, reit_key, spec["default_mult"])
            # Fair_AFFO_Multiple = 100 / (US10Y + Target_Cap_Spread - SS_NOI_Growth)
            fair_mult = round(100.0 / max(3.5, us10y + spec["target_cap_spread_pct"] - spec["ss_noi_growth_pct"]), 2)
            base_mispricing = round(max(-26.0, min(26.0, math.log(fair_mult / cur_mult) * 28.0)), 2)
            active_multiple = cur_mult
            fair_multiple = fair_mult
            erp_dur = 1.45
            gaap_note = f"（已屏蔽折旧失真的GAAP PE {gaap_pe:.1f}x）" if gaap_pe is not None else "（已屏蔽折旧失真的GAAP口径）"
            caveats.append(f"严格采用 {metric_name}={cur_mult:.1f}x 对标公允 {fair_mult:.1f}x{gaap_note}")

        # === WATERFALL METHOD 6: RULE-OF-40 / EV-ARR SAAS & HYPER-DURATION GUARD ===
        elif ssot_paradigm == "saas_rule_of_40" and ticker in _METHOD_RULE40_SAAS:
            val_regime = "rule_of_40_saas"
            spec = _METHOD_RULE40_SAAS[ticker]
            val_method_zh = "Rule-of-40/EV-NTM-Sales(DFII10惩罚)与超长久期风控双锚"
            valuation_metric_used = "EV_ARR_Rule40" if ticker == "ANT" else "Rule40+Fwd_PE"
            # Rule-of-40 fair EV/Sales penalized by live DFII10: exp(1.15 + 0.025*R40 - 0.18*DFII10)
            reported = crm_reported_inputs if ticker == "CRM" else None
            operating_score = reported["revenue_yoy_pct"] + reported["operating_margin_pct"] if reported else spec["rule40"]
            fair_ev_sales = _rule40_fair_ev_sales(operating_score, dfii10)
            cur_ev_sales = _num(rec, "arr_multiple", spec["est_ev_sales"])
            r40_m = math.log(fair_ev_sales / cur_ev_sales) * 20.0
            pe_use = fwd_pe if fwd_pe is not None else pref_pe
            w_pe, pe_m = 0.0, 0.0
            if pe_use is not None and pe_use > 0 and ticker != "ANT":
                pe_m = math.log(spec["fair_pe"] / min(pe_use, 500.0)) * 24.0
                w_pe = 0.70 if pe_use < 25.0 else 0.55
                comp_m = (1.0 - w_pe) * r40_m + w_pe * pe_m
                active_multiple = pe_use
                fair_multiple = spec["fair_pe"]
            else:
                comp_m = r40_m
                active_multiple = cur_ev_sales
                fair_multiple = fair_ev_sales
            if reported:
                cash_score = reported["revenue_yoy_pct"] + reported["operating_cash_flow_margin_pct"]
                cash_fair = _rule40_fair_ev_sales(cash_score, dfii10)
                cash_sensitivity = (1.0 - w_pe) * math.log(cash_fair / cur_ev_sales) * 20.0 + w_pe * pe_m
                accounting_valuation = {
                    "observed": reported,
                    "estimate": {
                        "basis": "reported_quarter_saas_valuation_scenario",
                        "operating_score": round(operating_score, 4),
                        "cash_conversion_score": round(cash_score, 4),
                        "fair_ev_to_sales_operating": fair_ev_sales,
                        "fair_ev_to_sales_cash_conversion": cash_fair,
                        "prior_rule40_assumption": spec["rule40"],
                        "current_ev_to_sales_anchor": cur_ev_sales,
                        "current_ev_to_sales_basis": "dossier" if rec.get("arr_multiple") is not None else "model_assumption",
                        "real_yield_pct_used": dfii10,
                        "cash_conversion_base_sensitivity_pct": round(max(-26.0, min(26.0, cash_sensitivity)), 2),
                    },
                }
                caveats.append("用已核季度营收和营业利润率更新估值情景，另列经营现金流率敏感度")
            # Hyper-Duration Guard: Fwd PE > 60x or pre-profit -> duration 1.8x & hard base ceiling <= -10% when US10Y >= 4.75%
            if (pe_use is not None and pe_use > 60.0) or is_loss_gaap or ticker == "ANT":
                hyper_duration_guard = True
                erp_dur = 1.80
                if us10y >= 4.75:
                    comp_m = min(-10.0, comp_m)
                caveats.append(
                    f"超长久期风控触发（高倍数/未盈利，US10Y {us10y:.2f}%>=4.75%下久期敏感度1.8x且基础估值封顶<=-10%）"
                )
            else:
                erp_dur = 1.25
            base_mispricing = round(max(-26.0, min(26.0, comp_m)), 2)

        # === WATERFALL METHOD 7: CYCLICAL PEAK-INVERSION, DISTRESSED CREDIT, CRYPTO & GOLD MUTEX ===
        elif ticker in _METHOD_CYCLICAL_CREDIT:
            val_regime = "cyclical_peak_credit"
            if ticker in US_PEAK_CYCLE_STOCKS and not legacy_valuation_inputs:
                val_method_zh = "存储周期估值待核，另列已核年报参考和中周期情景"
                valuation_metric_used = "Annual_PE"
                active_multiple = _safe_float(rec.get("filed_annual_pe"))
                fair_multiple = None
                base_mispricing = None
                erp_dur = 1.30
                if new_buy_allowed:
                    new_buy_allowed = None
                norm_pe, fair_norm_pe = 13.5, 12.0
                cycle_valuation_scenario = {
                    "basis": "illustrative_mid_cycle_assumptions",
                    "assumed_multiple": norm_pe,
                    "assumed_fair_multiple": fair_norm_pe,
                    "base_sensitivity_pct": round(math.log(fair_norm_pe / norm_pe) * 26.0 - 4.0, 2),
                    "reported_annual_eps": rec.get("filed_annual_eps"),
                    "reported_annual_period_end": rec.get("filed_annual_period_end"),
                    "reported_annual_received_at": rec.get("filed_annual_received_at"),
                    "reported_annual_source": rec.get("filed_annual_source"),
                    "forward_growth_evidence": "unverified",
                }
                caveats.append("前瞻盈利倍数与可比盈利增速未核，周期顶点待判断")
            elif ticker in US_PEAK_CYCLE_STOCKS:
                # MU Peak-Cycle Inversion Guard: Fwd PE < 6x AND explosive EPS YoY -> replace with normalized mid-cycle EPS!
                peak_cycle_guard = True
                val_method_zh = "存储周期顶点低PE反转护栏（按正常化中周期盈利与PB 2.2-2.8x重估，防3.3x幻觉）"
                valuation_metric_used = "Normalized_MidCycle_PE"
                norm_pe = 13.5  # Cycle-normalized mid-cycle multiple (~4x peak earnings compression)
                fair_norm_pe = 12.0
                base_mispricing = round(max(-22.0, min(10.0, math.log(fair_norm_pe / norm_pe) * 26.0 - 4.0)), 2)
                active_multiple = norm_pe
                fair_multiple = fair_norm_pe
                erp_dur = 1.30
                fwd_str = f"{fwd_pe:.1f}x" if fwd_pe is not None else "低位数"
                yoy_str = f"{eps_yoy:.0f}%" if eps_yoy is not None else "高增"
                caveats.append(
                    f"存储周期顶点反转保护触发（表面前瞻PE {fwd_str} / EPS同比 {yoy_str} 属高景气顶点假便宜，强制按中周期正常化 {norm_pe:.1f}x 重估）"
                )
            elif ticker == "CRWV":
                # Structural pre-profit distressed call-option anchor (-16.0%); live CDS carried strictly ONCE via factor graph!
                val_method_zh = "未盈利高杠杆AI算力债股权期权结构锚（实时CDS由信用因子单一传导）"
                valuation_metric_used = "Distressed_CDS_Equity_Option"
                cds_bp = _num(rec, "cds_bp_dossier", cw_cds_snap)
                pd_3y = 1.0 - math.exp(-((cds_bp / 10000.0) / 0.60) * 3.0)
                base_mispricing = -16.0
                hyper_duration_guard = True
                active_multiple = None
                fair_multiple = None
                erp_dur = 1.80
                caveats.append(
                    f"困境私募/AI算力债高危结构警戒（参考CDS {cds_bp:.0f}bp 隐含3年违约率 {pd_3y * 100:.1f}%，实时信用冲击由因子图单一传导避免重复扣减）"
                )
            elif ticker == "MSTR":
                # Structural non-operating levered-dilution discount (-12.0%); live BTC/MSCI/8-K carried strictly ONCE via factor graph!
                val_method_zh = "企业价值/BTC净持仓结构稀释折价锚（银发〔2026〕42号·0%只读观测）"
                valuation_metric_used = "BTC_mNAV_ReadOnly"
                base_mispricing = -12.0
                hyper_duration_guard = True
                active_multiple = None
                fair_multiple = 1.0
                erp_dur = 1.80
                caveats.append(
                    f"非经营性杠杆持币结构折价与增发稀释风险（参考BTC ${btc_usd:,.0f}，MSCI指数剔除与实时8-K冲击由因子图单一传导）；{crypto_compliance_note}"
                )
            elif ticker == "COIN":
                val_method_zh = "加密周期前瞻PE超长久期风控锚（银发〔2026〕42号·0%只读观测）"
                valuation_metric_used = "Fwd_PE_HyperDuration"
                pe_use = fwd_pe if fwd_pe is not None else 67.5
                fair_pe = 22.0
                hyper_duration_guard = True
                base_mispricing = round(max(-26.0, min(-10.0, math.log(fair_pe / pe_use) * 24.0)), 2)
                active_multiple = pe_use
                fair_multiple = fair_pe
                erp_dur = 1.80
                caveats.append(f"加密交易量周期高弹性与前瞻 {pe_use:.1f}x 超长久期警戒；{crypto_compliance_note}")
            elif ticker in US_GOLD_LOCKED_STOCKS:
                # NEM & FCX: Mid-cycle resource PE + HARD GOLD COMPLIANCE LOCK with ZERO phantom FV hit!
                val_method_zh = "周期中枢矿企PE+金铜现货锚（黄金红灯仅作合规禁开新仓门控，零虚扣公允估值）"
                valuation_metric_used = "MidCycle_Resource_PE"
                pe_use = fwd_pe if fwd_pe is not None else (pref_pe if pref_pe is not None else 11.4)
                fair_pe = 13.0 if ticker == "NEM" else 13.5
                base_mispricing = round(max(-20.0, min(18.0, math.log(fair_pe / pe_use) * 22.0)), 2)
                active_multiple = pe_use
                fair_multiple = fair_pe
                erp_dur = 0.90
                caveats.append("黄金子系统红灯互斥锁生效（严禁开新仓；底层公允估值不虚扣）")
            else:
                # Traditional Energy & Uranium Cyclicals: XOM, CVX, SLB, LNG, CCJ
                val_method_zh = "中周期正常化PE与实物通胀对冲现金流锚"
                valuation_metric_used = "MidCycle_Fwd_PE"
                pe_use = fwd_pe if fwd_pe is not None else (pref_pe if pref_pe is not None else 14.0)
                fair_pe = 24.0 if ticker == "CCJ" else (15.5 if ticker in ("SLB", "LNG") else 14.5)
                base_mispricing = round(max(-24.0, min(22.0, math.log(fair_pe / pe_use) * 24.0)), 2)
                if ticker == "CCJ" and rec.get("safety_anchor_mispricing_pct") is not None:
                    base_mispricing = round(0.60 * base_mispricing + 0.40 * float(rec["safety_anchor_mispricing_pct"]), 2)
                active_multiple = pe_use
                fair_multiple = fair_pe
                erp_dur = 0.70 if ticker != "CCJ" else 1.25

        # === WATERFALL METHOD 1: FWD PE ERP (WITH GAAP DISTORTION & PSEUDO-DEFENSIVE GUARDS) ===
        else:
            val_regime = "fcf_fwd_pe_erp"
            fair_erp = _STOCK_FAIR_ERP_OVERRIDE.get(ticker, 2.00)
            pe_use = fwd_pe if (fwd_pe is not None) else pref_pe

            if gaap_distortion and fwd_pe is not None:
                gaap_pe_ignored = True
                valuation_metric_used = "NonGAAP_Fwd_PE"
                gaap_note = f"，屏蔽失真GAAP PE {gaap_pe:.1f}x" if gaap_pe is not None else "，屏蔽失真GAAP口径"
                caveats.append(f"GAAP失真保护生效：已锚定前瞻/调整PE {fwd_pe:.1f}x{gaap_note}")
            elif fwd_pe is not None:
                valuation_metric_used = "Fwd_PE"
            else:
                valuation_metric_used = "Annual_PE"

            # Dynamic fair PE from live US10Y + stock fair ERP
            fair_ey = us10y + fair_erp
            fair_pe = round(100.0 / max(4.2, fair_ey), 2)

            if pseudo_def_guard:
                # Hard Pseudo-Defensive Cap <= 26x regardless of 5Y bubble history!
                fair_pe = min(26.0, fair_pe)
                val_method_zh = "伪防御必选消费风控锚（硬性上限<=26x，禁按5年泡沫史外推）"
                pe_disp = f"{pe_use:.1f}x" if pe_use is not None else "高估值"
                caveats.append(f"伪防御估值陷阱警戒：{pe_disp} PE显著高于<=26x上限且深度倒挂{us10y:.2f}%美债")

            if pe_use is not None and pe_use > 0:
                ey_pct = 100.0 / pe_use
                erp_gap = (ey_pct - us10y) - fair_erp
                log_m = math.log(fair_pe / min(pe_use, 500.0)) * 22.0
                erp_m = erp_gap * 3.8
                comp_m = 0.55 * log_m + 0.45 * erp_m
                if rec.get("safety_anchor_mispricing_pct") is not None:
                    comp_m = 0.70 * comp_m + 0.30 * float(rec["safety_anchor_mispricing_pct"])
                if pe_use > 60.0:
                    hyper_duration_guard = True
                    erp_dur = 1.80
                    if us10y >= 4.75:
                        comp_m = min(-10.0, comp_m)
                    caveats.append(f"高估值长久期警戒（PE {pe_use:.1f}x > 60x）")
                base_mispricing = round(max(-26.0, min(26.0, comp_m)), 2)
            else:
                if is_loss_gaap and pe_use is None:
                    hyper_duration_guard = True
                base_mispricing = round(max(-20.0, min(20.0, 0.65 * sec_base)), 2)

            # ORCL structural negative-FCF leverage discount (-6.5%); live CDS carried strictly ONCE via factor graph!
            if ticker == "ORCL":
                orcl_cds_bp = _num(rec, "cds_bp_dossier", 356.0)
                orcl_struct_disc = 6.5
                base_mispricing = round(max(-26.0, base_mispricing - orcl_struct_disc), 2)
                val_method_zh = "云基建前瞻PE+负自由现金流结构杠杆折价锚（实时CDS由信用因子单一传导）"
                erp_dur = 1.45
                caveats.append(
                    f"结构性负自由现金流与高债务融资折价 -{orcl_struct_disc:.1f}%（档案参考CDS {orcl_cds_bp:.0f}bp，实时信用利差由因子图单一传导避免重复扣减）"
                )

            if ticker == "NVO":
                caveats.append("丹麦ADR源头股息预扣税27%（不适用中美10%协定），且存在2027年1月美医保药价重设")

            active_multiple = pe_use
            fair_multiple = fair_pe

        # Propagate 5-Ring US causal graph + live SEC disclosures / direct events
        betas = get_us_stock_betas(ticker, sector_zh)
        dshocks = list(stock_direct.get(ticker) or [])
        prop = propagate_us_node_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            direct_shocks=dshocks,
            erp_duration_mult=round(erp_dur * 0.50, 3),
        )
        raw_adj = base_mispricing + prop["total_val_adj_pct"] if base_mispricing is not None else None
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2) if raw_adj is not None else None

        if gold_locked:
            action_status = "红灯禁开新仓（黄金互斥锁）"
        elif ticker in US_CRYPTO_THERMO_STOCKS:
            action_status = "加密只读观测（银发〔2026〕42号·配置0%·禁开新仓）"
        elif ticker == "CRWV":
            action_status = "高危困境信用警戒（避开）"
        elif tech_locked:
            action_status = "红灯科技新仓0%封顶（暂不开新仓）"
        elif pseudo_def_guard:
            action_status = "伪防御高估警戒（严控仓位）"
        elif peak_cycle_guard:
            action_status = "周期顶点低PE警惕（防景气回落）"
        elif cycle_valuation_scenario:
            action_status = "本期周期估值待核"
        else:
            action_status = _mispricing_label(adj_mispricing)

        bars = (kl_series.get(f"stk_{ticker}") or {}).get("bars") or []
        cone5_raw = risk_calculator(bars, horizon=5)
        cone5 = _apply_factor_to_cone(
            cone5_raw, horizon=5, drift_pct=prop["drift_5d_pct"], vol_mult=prop["vol_multiplier"], tail_skew=prop["tail_skew"], direction_mode="vol_only"
        )

        live_sec_filings = [
            {
                "form": d.get("form"),
                "label_zh": d.get("label_zh"),
                "haircut_pct": d.get("haircut_pct"),
                "at": d.get("at"),
            }
            for d in dshocks
            if d.get("form")
        ]

        ssot_eval = val_engine.evaluate_stock_valuation(
            ssot_rec,
            ssot_peers_by_paradigm.get(ssot_paradigm, [ssot_rec]),
            gold_locked=gold_locked,
            sovereign_10y_pct=us10y,
        )

        rows.append(
            {
                "ticker": ticker,
                "code": ticker,
                "name": rec["name"],
                "sector_zh": sector_zh,
                "archetype": US_STOCK_ARCHETYPES.get(ticker, "other"),
                "cik": rec.get("cik"),
                "close": close_px,
                "chg_1d_pct": rec.get("chg_1d_pct"),
                "valuation_regime": val_regime,
                "ssot_paradigm": ssot_paradigm,
                "ssot_confidence": ssot_eval["confidence"],
                "ssot_paradigm_maturity": ssot_eval["paradigm_maturity"],
                "val_method_zh": val_method_zh,
                "valuation_metric_used": valuation_metric_used,
                **({"accounting_valuation": accounting_valuation} if accounting_valuation else {}),
                **({"cycle_valuation_scenario": cycle_valuation_scenario} if cycle_valuation_scenario else {}),
                "active_multiple": round(active_multiple, 2) if active_multiple is not None else None,
                "fair_multiple": round(fair_multiple, 2) if fair_multiple is not None else None,
                "gaap_pe_annual": gaap_pe,
                "fwd_pe_dossier": fwd_pe,
                "affo_or_ffo_multiple": rec.get("affo_multiple") or rec.get("core_ffo_multiple"),
                "pb_ratio": rec.get("pb_ratio"),
                "arr_multiple": rec.get("arr_multiple"),
                "div_yield_pct": rec.get("div_yield_pct"),
                "eps_yoy_pct": eps_yoy,
                "pe_basis": rec.get("pe_basis"),
                "gaap_distortion": gaap_distortion,
                "gaap_pe_ignored": gaap_pe_ignored,
                "pseudo_defensive_guard": pseudo_def_guard,
                "peak_cycle_guard": peak_cycle_guard,
                "hyper_duration_guard": hyper_duration_guard,
                "private_credit_stress_guard": private_credit_guard,
                "gold_locked": gold_locked,
                "new_buy_allowed": new_buy_allowed,
                "crypto_compliance_note": crypto_compliance_note or None,
                "valuation_caveat_zh": "；".join(caveats),
                "base_mispricing_pct": base_mispricing,
                "base_status_zh": _mispricing_label(base_mispricing) if base_mispricing is not None else "本期估值待核",
                "liquidity_val_adj_pct": prop["liquidity_val_adj_pct"],
                "news_spillover_val_adj_pct": prop["news_spillover_val_adj_pct"],
                "haircut_adj_pct": prop["haircut_adj_pct"],
                "filing_haircut_pct": prop["haircut_pct"],
                "total_val_adj_pct": prop["total_val_adj_pct"],
                "adjusted_mispricing_pct": adj_mispricing,
                "is_clamped": raw_adj is not None and abs(raw_adj) > 35.0,
                "adjusted_status_zh": action_status,
                "drift_5d_pct": prop["drift_5d_pct"],
                "drift_20d_pct": prop["drift_20d_pct"],
                "vol_multiplier": prop["vol_multiplier"],
                "tail_skew": prop["tail_skew"],
                "live_sec_filings": live_sec_filings,
                "cone_5d": cone5,
                "top_drivers": prop["top_drivers"][:5],
            }
        )

    rows.sort(key=lambda r: (r["adjusted_mispricing_pct"] is not None, r["adjusted_mispricing_pct"] or 0.0), reverse=True)
    return rows


def run_us_causal_factor_backtest(
    stitched_bars: dict[str, list[list[Any]]],
    core_klines: dict[str, Any],
    *,
    horizon: int = 5,
    targets: tuple[tuple[str, str, str], ...] = (
        ("SPX", "idx_SPX", "标普500"),
        ("IXIC", "idx_IXIC", "纳斯达克综合"),
        ("NDX", "idx_NDX", "纳斯达克100"),
        ("DJI", "idx_DJI", "道琼斯工业"),
        ("IWM", "idx_RUT", "罗素2000·IWM"),
        ("RSP", "idx_SPXEW", "标普500等权·RSP"),
        ("SOX", "idx_SOX", "费城半导体"),
    ),
) -> dict[str, Any]:
    """Strictly causal walk-forward conformal backtest on stitched multi-year + recent OHLC bars.

    Mathematical invariants:
      - Zero look-ahead: trailing HAR variance at bar `t` uses strictly `rv[t-20:t]`; cross-market
        drivers use strictly `< as_of` lookup; conformal residuals mature strictly at `t + horizon`.
      - Sorted quantiles passed to `risk_cones._blended_conformal_quantiles(sorted(settled_z[-80:]), ...)`
        (zero unsorted quantile bug!).
      - Exact same horizon-specific calibrated shrinkage (`5d: 0.08`, `20d: 0.35`, `vol: 0.60`).
      - ACI checks exact asymmetric skewed return band `[q_ret[0.10], q_ret[0.90]]` upon maturity.
      - Scores CRPS, 80% & 90% coverage, and exact Student-t(n-1) HLN-adjusted Diebold-Mariano test
        suppressing significance claims whenever `effective_blocks < 4.0`.
    """
    core_series = core_klines.get("series") or {}

    driver_dates: dict[str, list[str]] = {}
    driver_vals: dict[str, list[float]] = {}

    def _register_driver(name: str, bars: list[Any]) -> None:
        driver_dates[name], driver_vals[name] = equity_driver_history(bars, 4, positive_only=True)

    # Long-history stitched index drivers (~730 sessions)
    for k, kid in (
        ("vix", "idx_VIX"),
        ("spx", "idx_SPX"),
        ("rsp", "idx_SPXEW"),
        ("sox", "idx_SOX"),
        ("twii", "idx_TWII"),
        ("n225", "idx_N225"),
    ):
        _register_driver(k, stitched_bars.get(kid) or (core_series.get(kid) or {}).get("bars") or [])

    # Recent macro/rate/FX/commodity drivers from core.json (used strictly causally where available < as_of)
    for k, kid in (
        ("us10y", "rate_US10Y"),
        ("dfii10", "rate_DFII10"),
        ("dxy", "fx_DXY"),
        ("usdjpy", "fx_USDJPY"),
        ("oil", "cmd_OIL"),
    ):
        _register_driver(k, (core_series.get(kid) or {}).get("bars") or [])

    macro_driver_coverage = {
        k: {
            "first_date": driver_dates[k][0] if driver_dates.get(k) else None,
            "last_date": driver_dates[k][-1] if driver_dates.get(k) else None,
            "n_obs": len(driver_dates.get(k) or []),
        }
        for k in sorted(driver_dates)
    }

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

    def _causal_us_nodes_at(as_of: str) -> dict[str, float]:
        nodes: dict[str, float] = {}
        vix_l = _causal_last("vix", as_of)
        if vix_l is not None:
            if vix_l >= 20.0:
                nodes["US_VOL_GAMMA_STRUCTURE"] = min(1.4, (vix_l - 18.0) / 12.0)
            elif vix_l <= 14.0:
                nodes["US_VOL_GAMMA_STRUCTURE"] = -0.25
        spx_20 = _causal_ret("spx", as_of, 20)
        rsp_20 = _causal_ret("rsp", as_of, 20)
        if spx_20 is not None and rsp_20 is not None and abs(rsp_20 - spx_20) >= 1.2:
            nodes["US_BREADTH_CONCENTRATION"] = max(-0.8, min(0.9, -(rsp_20 - spx_20) / 4.0))
        sox_20 = _causal_ret("sox", as_of, 20)
        tw_20 = _causal_ret("twii", as_of, 20)
        if sox_20 is not None or tw_20 is not None:
            nodes["US_AI_CAPEX_COWOS_CYCLE"] = (
                0.55 * max(-0.9, min(0.9, (sox_20 or 0.0) / 11.0))
                + 0.45 * max(-0.9, min(0.9, (tw_20 or 0.0) / 8.5))
            )
        us10_d, us10_l = _causal_diff("us10y", as_of, 20), _causal_last("us10y", as_of)
        if us10_d is not None and us10_l is not None:
            nodes["US_FED_REAL_RATE_PATH"] = max(-1.1, min(1.2, 0.35 * (us10_l - 4.2) / 0.8 + 0.65 * us10_d / 0.35))
        dxy_20 = _causal_ret("dxy", as_of, 20)
        if dxy_20 is not None and abs(dxy_20) >= 1.0:
            nodes["GLOBAL_USD_DXY_FX_DRAG"] = max(-0.8, min(0.9, dxy_20 / 2.8))
        jpy_3 = _causal_ret("usdjpy", as_of, 3)
        if jpy_3 is not None and jpy_3 <= -1.6:
            nodes["GLOBAL_BOJ_CARRY_TIC_SELL"] = min(1.2, abs(jpy_3) / 2.4)
        oil_20 = _causal_ret("oil", as_of, 20)
        if oil_20 is not None and abs(oil_20) >= 4.0:
            nodes["GLOBAL_ENERGY_OPEC_WTI"] = max(-0.8, min(0.8, oil_20 / 13.0))
        return nodes

    out_targets: list[dict[str, Any]] = []
    # Use ~460 most recent stitched sessions (2025..2026) -> fast (<0.15s) and >15 independent 20d blocks!
    max_bt_bars = 460
    drift_shrink = LIVE_DRIFT_SHRINK_5D if horizon <= 5 else LIVE_DRIFT_SHRINK_20D

    for code, kid, name in targets:
        bars = (stitched_bars.get(kid) or (core_series.get(kid) or {}).get("bars") or [])[-max_bt_bars:]
        clean = [
            (str(b[0])[:10], float(b[1]), float(b[2]), float(b[3]), float(b[4]))
            for b in bars
            if isinstance(b, list) and len(b) >= 5 and all(isinstance(b[j], (int, float)) and b[j] > 0 for j in range(1, 5))
        ]
        if len(clean) < 120:
            continue

        betas = {nid: float(node.index_betas.get(code, 0.0)) for nid, node in US_FACTOR_NODES.items()}
        rv, _ = risk_cones.rogers_satchell_daily_var(clean)

        crps_price: list[float] = []
        crps_factor: list[float] = []
        cov80_p = cov80_f = cov90_p = cov90_f = 0

        # Tuple: (settle_idx, standardized_z, hit80_actual_on_asymmetric_return_band)
        pending_p: list[tuple[int, float, bool]] = []
        pending_f: list[tuple[int, float, bool]] = []
        settled_z_p: list[float] = []
        settled_z_f: list[float] = []
        aci_p, aci_f = 1.0, 1.0
        eta = 0.04

        for t in range(60, len(clean) - horizon):
            # 1. Flush strictly matured residuals ONLY (`settle_idx <= t`)
            still_p = []
            for s_idx, z_val, hit80_ok in pending_p:
                if s_idx <= t:
                    settled_z_p.append(z_val)
                    miss = 0.0 if hit80_ok else 1.0
                    aci_p = max(0.65, min(1.85, aci_p * math.exp(eta * (miss - 0.20))))
                else:
                    still_p.append((s_idx, z_val, hit80_ok))
            pending_p = still_p

            still_f = []
            for s_idx, z_val, hit80_ok in pending_f:
                if s_idx <= t:
                    settled_z_f.append(z_val)
                    miss = 0.0 if hit80_ok else 1.0
                    aci_f = max(0.65, min(1.85, aci_f * math.exp(eta * (miss - 0.20))))
                else:
                    still_f.append((s_idx, z_val, hit80_ok))
            pending_f = still_f

            # 2. Strictly PIT trailing HAR variance (`rv[t-20:t]`, zero off-by-one leak!)
            v5 = sum(rv[t - 5 : t]) / 5.0
            v20 = sum(rv[t - 20 : t]) / 20.0
            v_har = 0.45 * v5 + 0.55 * v20
            sig_base = max(0.55, math.sqrt(max(1e-8, v_har) * horizon) * 100.0)

            # Strictly SORTED empirical residuals passed to _blended_conformal_quantiles!
            q_z_p, _ = risk_cones._blended_conformal_quantiles(sorted(settled_z_p[-80:]), horizon=horizon, aci_scale=aci_p)
            q_ret_p = {q: q_z_p[q] * sig_base for q in risk_cones.QUANTILE_LEVELS}

            as_of = clean[t][0]
            prop = propagate_us_node_impulses(_causal_us_nodes_at(as_of), betas)
            eff_drift = 0.0 if horizon <= 5 else prop["drift_20d_pct"] * LIVE_DRIFT_SHRINK_20D
            eff_vol = 1.0 + (prop["vol_multiplier"] - 1.0) * LIVE_VOL_SHRINK
            eff_skew = prop["tail_skew"] * LIVE_VOL_SHRINK
            lo_sc = max(0.75, eff_vol * (1.0 - 0.55 * eff_skew))
            hi_sc = max(0.75, eff_vol * (1.0 + 0.40 * eff_skew))

            q_z_f, _ = risk_cones._blended_conformal_quantiles(sorted(settled_z_f[-80:]), horizon=horizon, aci_scale=aci_f)
            q_ret_f = {}
            for q in risk_cones.QUANTILE_LEVELS:
                raw_z = q_z_f[q]
                sc = lo_sc if raw_z < 0 else hi_sc
                q_ret_f[q] = eff_drift + raw_z * sig_base * sc

            y_real_pct = (clean[t + horizon][4] / clean[t][4] - 1.0) * 100.0
            hit80_p_actual = q_ret_p[0.10] <= y_real_pct <= q_ret_p[0.90]
            hit80_f_actual = q_ret_f[0.10] <= y_real_pct <= q_ret_f[0.90]
            if t >= 95:
                crps_price.append(scoring.crps_from_quantiles(y_real_pct, q_ret_p))
                crps_factor.append(scoring.crps_from_quantiles(y_real_pct, q_ret_f))
                if hit80_p_actual:
                    cov80_p += 1
                if hit80_f_actual:
                    cov80_f += 1
                if q_ret_p[0.05] <= y_real_pct <= q_ret_p[0.95]:
                    cov90_p += 1
                if q_ret_f[0.05] <= y_real_pct <= q_ret_f[0.95]:
                    cov90_f += 1

            pending_p.append((t + horizon, y_real_pct / sig_base, hit80_p_actual))
            eff_sig_f = max(0.40, sig_base * eff_vol)
            pending_f.append((t + horizon, (y_real_pct - eff_drift) / eff_sig_f, hit80_f_actual))

        n_obs = len(crps_price)
        if n_obs < 25:
            continue
        eff_blocks = round(n_obs / max(1.0, float(horizon)), 1)
        mean_p = sum(crps_price) / n_obs
        mean_f = sum(crps_factor) / n_obs
        skill_vs_price = ((mean_p - mean_f) / mean_p * 100.0) if mean_p > 0 else 0.0

        dm = scoring.diebold_mariano(crps_factor, crps_price, horizon=horizon)
        suppressed = bool(dm["significance_suppressed"])
        n_eff = int(dm["non_overlapping_eval_blocks"])
        dm_t_hln: float | None = None if suppressed else round(float(dm["dm_t_stat"]), 2)
        dm_p_hln: float | None = None if suppressed else round(float(dm["p_value"]), 4)

        if suppressed:
            verdict = "样本独立区块不足（N_eff < 12，暂抑p值仅作参考）"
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
                "cov90_price_only_pct": round(100.0 * cov90_p / n_obs, 1),
                "cov90_factor_adjusted_pct": round(100.0 * cov90_f / n_obs, 1),
                "dm_t_stat_hln": dm_t_hln,
                "dm_p_value_hln": dm_p_hln,
                "dm_df": int(dm["df"]),
                "dm_method": "HH+HLN+Student-t",
                "dm_variance_estimator": str(dm["variance_method"]),
                "dm_significance_suppressed": suppressed,
                "dm_suppression_reason": dm["suppression_reason"],
                "dm_sign_note": "检验统计量小于0表示因子融合概率误差低于纯价格基线（HH+HLN+Student-t(N_eff-1)校正；有效独立区块不足12个时抑制显著性p值）",
                "verdict_zh": verdict,
            }
        )

    return {
        "horizon": horizon,
        "news_history_used": False,
        "drift_shrink_applied": drift_shrink,
        "vol_shrink_applied": LIVE_VOL_SHRINK,
        "macro_driver_coverage": macro_driver_coverage,
        "methodology_zh": (
            f"美股价格和跨市场量化因子回测，未含逐日封存新闻，无法证明实盘新闻层有预测增量。"
            f"历史数据按观察日截断，逐日首发版本及可用时刻未完全核证。"
            f"多年历史序列与近期日线拼接的共形回测（t日预测仅用严格早于t日数据，"
            f"统一使用实盘收缩参数 5日漂移×{LIVE_DRIFT_SHRINK_5D} / 20日漂移×{LIVE_DRIFT_SHRINK_20D} / 波动×{LIVE_VOL_SHRINK}，"
            f"分位CRPS + 非对称区间ACI 80%/90%覆盖率 + HH+HLN学生t(N_eff-1)校正DM检验；有效独立区块不足12个时抑制显著性p值）"
        ),
        "targets": out_targets,
    }


def evaluate_us_panoramic(
    repo_root: Path,
    include_backtest: bool = True,
    include_live_fetch: bool = False,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    _legacy_direction_replay: bool = False,
    _legacy_valuation_inputs: bool = False,
) -> dict[str, Any]:
    """Run the complete 5-layer panoramic US Equities & Cross-Border US ETFs engine."""
    repo = Path(repo_root).resolve()
    state_dir = repo / "equity/state"

    causal_state = build_us_active_causal_state(
        repo, extra_news=extra_news, as_of_override=as_of_override, _legacy_direction_replay=_legacy_direction_replay,
        _legacy_valuation_inputs=_legacy_valuation_inputs,
    )
    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    core_klines, etfs_off, etfs_cb, stocks_us_kl = (
        load_equity_model_shard(repo, filename, market_state.get("as_of_cst"), market_state.get("calendar_overrides"))
        for filename in ("core.json", "etfs_offshore.json", "etfs_crossborder.json", "stocks_us.json")
    )

    fund_bundle = us_fundamentals.load_us_fundamentals_offline(repo, known_at=causal_state["as_of_cst"])
    fundamentals = fund_bundle["records"]

    live_fetch_receipts: list[dict[str, Any]] = []
    if include_live_fetch:
        # Optional live SEC EDGAR XBRL refresh for top bellwethers (rate-limited, fail-soft)
        for bellwether in ("AAPL", "MSFT", "NVDA", "JPM", "XOM"):
            cik = (fundamentals.get(bellwether) or {}).get("cik")
            if cik:
                try:
                    live_x = us_fundamentals.fetch_sec_companyfacts_live(cik, timeout=15)
                    fundamentals[bellwether]["live_xbrl_fcf"] = live_x.get("fcf")
                    fundamentals[bellwether]["live_xbrl_fcf_margin_pct"] = live_x.get("fcf_margin_pct")
                    live_fetch_receipts.append(live_x["receipt"])
                except Exception:
                    pass

    etfs_off_series = etfs_off.get("series") or {}
    etfs_cb_series = etfs_cb.get("series") or {}

    stitched_bars = _load_stitched_index_bars(
        state_dir, core_klines, STITCHED_INDEX_IDS, market_state["as_of_cst"], market_state.get("calendar_overrides"),
    )

    # Layer B first so GICS sector anchors feed Layer A (8 indices), Layer C (61 ETFs) & Layer D (80 stocks)
    cash_risk = risk_cones.cash_risk_calculator(
        _safe_walkforward_cone, "us-stock", None if _legacy_valuation_inputs else market_state["as_of_cst"],
        market_state.get("calendar_overrides"), MAX_CONE_BARS,
    )
    sectors_eval = _evaluate_11_gics_sectors(
        causal_state, fundamentals, etfs_off_series, legacy_valuation_inputs=_legacy_valuation_inputs,
        risk_calculator=cash_risk,
    )
    sectors_by_name = {r["sector_zh"]: r for r in sectors_eval}

    indices_eval = _evaluate_8_us_indices(causal_state, market_state, stitched_bars, sectors_by_name, risk_calculator=cash_risk)
    indices_by_code = {r["code"]: r for r in indices_eval}

    etfs_eval = _evaluate_us_etfs(causal_state, indices_by_code, sectors_by_name, etfs_off_series, etfs_cb_series)
    financial_releases = read_releases(repo)
    stocks_eval = _evaluate_80_us_stocks(
        causal_state, fundamentals, stocks_us_kl, sectors_by_name,
        crm_reported_inputs=_crm_reported_valuation_inputs(financial_releases, causal_state["as_of_cst"]),
        legacy_valuation_inputs=_legacy_valuation_inputs,
        risk_calculator=cash_risk,
    )
    financial_coverage = None
    price_coverage = None
    if financial_releases is not None:
        stock_series = stocks_us_kl["series"]
        def stock_bars(row):
            return stock_series.get(f"stk_{row['ticker']}", {}).get("bars", [])

        def _apply_live_cone(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
            return _apply_factor_to_cone(*args, direction_mode="vol_only", **kwargs)

        add_price_windows(stocks_eval, stock_bars, cash_risk, _apply_live_cone, horizons=(20,))
        financial_coverage = add_equity_assessments(
            financial_releases, "us-stock", causal_state["as_of_cst"], market_state.get("calendar_overrides"),
            json.loads((state_dir / "policy_calendar.json").read_bytes()),
            stocks_eval, sectors_eval, indices_eval, US_INDEX_SECTOR_WEIGHTS, evidence_root=repo,
        )
        price_coverage = add_equity_price_freshness(
            financial_releases, "us-stock", causal_state["as_of_cst"], market_state.get("calendar_overrides"),
            (("indices", indices_eval, lambda row: stitched_bars.get(row["kline_id"], [])),
             ("sectors", sectors_eval, lambda row: etfs_off_series.get(f"etf_{row['spdr_etf']}", {}).get("bars", [])),
             ("stocks", stocks_eval, stock_bars)),
        )

    backtest_5d = run_us_causal_factor_backtest(stitched_bars, core_klines, horizon=5) if include_backtest else None
    backtest_20d = run_us_causal_factor_backtest(stitched_bars, core_klines, horizon=20) if include_backtest else None

    bt20_targets = (backtest_20d or {}).get("targets") or []
    bt20_ref = next((t for t in bt20_targets if t.get("code") == "SPX"), bt20_targets[0] if bt20_targets else None)
    gold_for_axes: dict[str, Any] = {}
    if as_of_override is None:
        gold_path = repo / "gold/data_snapshot.json"
        if gold_path.is_file():
            try:
                gold_doc = json.loads(gold_path.read_text(encoding="utf-8"))
                if isinstance(gold_doc, dict):
                    gold_for_axes = gold_doc
            except (OSError, ValueError):
                gold_for_axes = {}
    governance = regime_axes.build_track_governance_block(
        bt20_ref,
        market_type="us_offshore",
        m_family=max(1, len(bt20_targets)),
        repo_root=repo,
        market_state=market_state,
        gold_snapshot=gold_for_axes,
        core_klines=core_klines,
        etfs_offshore_klines=etfs_off,
        allow_disk_reads=(as_of_override is None),
    )

    pending_filings = causal_state.get("disclosure_pending_review")
    return {
        "schema_version": 2,
        "market": "us_stock",
        "edition_id": causal_state["edition_id"],
        "as_of_date": causal_state["as_of_date"],
        "as_of_cst": causal_state["as_of_cst"],
        "quote_shards": {name: doc["input_evidence"] for name, doc in (
            ("core", core_klines), ("stocks_us", stocks_us_kl), ("etfs_offshore", etfs_off), ("etfs_crossborder", etfs_cb),
        )},
        "gold_locked": causal_state["gold_locked"],
        **governance,
        "include_live_fetch": bool(include_live_fetch),
        "live_fetch_receipts": live_fetch_receipts,
        "coverage": {
            "us_indices": len(indices_eval),
            "gics_sectors": len(sectors_eval),
            "us_crossborder_etfs": len(etfs_eval),
            "us_core_stocks": len(stocks_eval),
            "filed_annual_eps_stocks": sum(row["filed_annual_eps"] is not None for row in fundamentals.values()),
            "verified_ttm_eps_stocks": sum(row["xbrl_ttm_eps"] is not None for row in fundamentals.values()),
            "factor_graph_nodes": len(US_FACTOR_NODES),
            "active_nodes": len(causal_state["active_nodes"]),
            "global_events_ingested": causal_state["global_event_count"],
            "sec_disclosures_parsed": causal_state["disclosure_parsed_count"],
            "sec_disclosures_noise_filtered": causal_state["disclosure_filtered_noise_count"],
            **({"sec_disclosures_pending_review": len(pending_filings)} if pending_filings else {}),
        },
        "quant_metrics": causal_state["quant_metrics"],
        **({"financial_evidence_coverage": financial_coverage} if financial_coverage is not None else {}),
        **({"price_evidence_coverage": price_coverage} if price_coverage is not None else {}),
        "vol_surface_regime": causal_state["vol_surface_regime"],
        "active_factor_radar": causal_state["active_nodes"],
        "sec_disclosure_audit": {
            "parsed": causal_state["disclosure_parsed_log"],
            "filtered_noise_count": causal_state["disclosure_filtered_noise_count"],
            "filtered_noise_sample": causal_state["disclosure_filtered_noise_log"][:10],
            **({"pending_review": pending_filings} if pending_filings else {}),
        },
        "indices": indices_eval,
        "sectors": sectors_eval,
        "etfs": etfs_eval,
        "stocks": stocks_eval,
        "causal_backtest": {
            "horizon_5d": backtest_5d,
            "horizon_20d": backtest_20d,
        }
        if include_backtest
        else None,
    }

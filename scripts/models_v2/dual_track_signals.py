"""Unified All-Asset Dual-Track (Left-Side Value & Dip-Buying x Right-Side Trend) Engine.

Pure Python 3.12+ standard library. Zero lookahead, zero fake constants, fail-closed on
hard compliance/structural traps (Layer 0) while decoupling Left-Side Value & Clear
Dip-Buying Signals (Layer 1) from Right-Side Trend & Momentum Filters (Layer 2).

Covers 100% of the repository's investment universe:
  1. 4 Core Markets + 9 Non-US Global Satellites (all 34 global indices)
  2. All 54 Industry Sectors (Shenwan 31 + Hang Seng 12 + US GICS 11)
  3. All 231 Individual Stocks (A 76 + HK 75 + US 80)
  4. All 181 ETFs (broad, sector, dividend, bond, cash, CB, gold physical vs miners, commodity, QDII, REIT)
  5. All 18 Commodities (17 benchmarks + cmd_XPD Palladium)
  6. Fixed Income (CN/US sovereign & credit), Convertible Bonds (000832/511380/511180), C-REITs (932047/932006/XLRE)
  7. All 12 Personal Mainland Channels (with explicit Left-Side vs Right-Side roles)
  8. Six-benchmark price-only experiment with next-close execution and sensitivity analysis
"""
from __future__ import annotations

import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gold.entry_rules import LOW_FEE_GOLD_CODES, compute_wilder_rsi, evaluate_gold_left_right_gate
if __package__ and __package__.startswith("scripts."):
    from scripts.gir_core.compliance_firewall import classify_gold_etf_badge
    from scripts.gir_core.gold_authorization import (
        GOLD_DOSSIER_KEYS,
        GOLD_EXTRA_DOSSIER_KEYS,
        GOLD_EXTRA_STOCK_CODES,
        GOLD_LOCKED_STOCK_CODES,
        GOLD_MINER_ETF_CODES,
        PHYSICAL_GOLD_ETF_CODES,
        gold_dual_track_authorization,
    )
    from scripts.gir_core.market_inputs import select_known_shard
    from scripts.gir_core import tax_rules
    from scripts.gir_core.stock_assessment import guardrail_names, stock_observation
else:
    from gir_core.compliance_firewall import classify_gold_etf_badge
    from gir_core.gold_authorization import (
        GOLD_DOSSIER_KEYS,
        GOLD_EXTRA_DOSSIER_KEYS,
        GOLD_EXTRA_STOCK_CODES,
        GOLD_LOCKED_STOCK_CODES,
        GOLD_MINER_ETF_CODES,
        PHYSICAL_GOLD_ETF_CODES,
        gold_dual_track_authorization,
    )
    from gir_core.market_inputs import select_known_shard
    from gir_core import tax_rules
    from gir_core.stock_assessment import guardrail_names, stock_observation

ENGINE_VERSION = "dual-track-v1.0-pit"

CRYPTO_BANNED_STOCKS: frozenset[str] = frozenset({"MSTR", "COIN"})
DELISTED_BLOCKED_CODES: frozenset[str] = frozenset({"00011", "00011.HK"})
HARD_AVOID_LOF_CODES: frozenset[str] = frozenset({"161226"})
LOF_DELISTING_WARN_CODES: frozenset[str] = frozenset({"164824", "161125", "161130"})
DISTRESSED_EQUITY_CODES: frozenset[str] = frozenset({"CRWV"})

# Binary unresolved filing / accounting bomb markers in live dossier/disclosure text
_BINARY_EVENT_US_FILING_RE = re.compile(
    r"(?:NT\s*10-Q|延迟季报|未递交三季报|补报死线|规则\s*12b-25)",
    re.IGNORECASE,
)
_BINARY_EVENT_ISSUER_BOMB_RE = re.compile(
    r"(?:非标审计|退市风险警示|财务造假|立案调查|停牌核查|负面信用观察)",
    re.IGNORECASE,
)

# 18 commodities (17 benchmarks + cmd_XPD Palladium) with cost-curve & COT bindings
_COMMODITY_SPECS: tuple[dict[str, Any], ...] = (
    {"id": "cmd_XAU", "name": "伦敦现货黄金", "group": "贵金属", "cot": "cot_088691", "anchor": None, "vehicle": "518880 / 159934 / 518660 / GLDM / IAUM", "vehicle_risk": None},
    {"id": "cmd_GC", "name": "COMEX黄金期货", "group": "贵金属", "cot": "cot_088691", "anchor": None, "vehicle": "518880 / 518660（禁个人高杠杆期金）", "vehicle_risk": None},
    {"id": "cmd_AU0", "name": "沪金主力期货", "group": "贵金属", "cot": "cot_088691", "anchor": None, "vehicle": "518880 / 159934（实物ETF替代期货）", "vehicle_risk": None},
    {"id": "cmd_Au9999", "name": "上金所 Au99.99", "group": "贵金属", "cot": "cot_088691", "anchor": None, "vehicle": "518880 / 159934 / 银行实物金条", "vehicle_risk": None},
    {"id": "cmd_AuTD", "name": "上金所 Au(T+D)", "group": "贵金属", "cot": "cot_088691", "anchor": None, "vehicle": "个人代理已关闭，转低费实物金ETF", "vehicle_risk": "2026-07-24 个人代理渠道已永久关闭"},
    {"id": "cmd_XAG", "name": "伦敦现货白银", "group": "贵金属", "cot": "cot_084691", "anchor": None, "vehicle": "境内缺低溢价纯净白银ETF（严避161226）", "vehicle_risk": "境内国投白银LOF(161226)高溢价且有拟议退市警示，严禁替代抄底"},
    {"id": "cmd_SI", "name": "COMEX白银期货", "group": "贵金属", "cot": "cot_084691", "anchor": None, "vehicle": "仅作现货参照，禁个人杠杆期银", "vehicle_risk": "严避高溢价161226"},
    {"id": "cmd_AG0", "name": "沪银主力期货", "group": "贵金属", "cot": "cot_084691", "anchor": None, "vehicle": "严避161226高溢价LOF", "vehicle_risk": "严避161226"},
    {"id": "cmd_AgTD", "name": "上金所 Ag(T+D)", "group": "贵金属", "cot": "cot_084691", "anchor": None, "vehicle": "个人渠道已收紧，仅作现货参照", "vehicle_risk": "个人代理受限"},
    {"id": "cmd_XPT", "name": "伦敦现货铂金", "group": "铂族金属", "cot": "cot_076651", "anchor": 1265.0, "vehicle": "境内暂无纯净铂金ETF，仅银行/合规实物参照", "vehicle_risk": "境内无低费场内ETF"},
    {"id": "cmd_XPD", "name": "伦敦现货钯金", "group": "铂族金属", "cot": "cot_075651", "anchor": 1150.0, "vehicle": "境内无纯净钯金ETF，严防高点差与汽车周期拖累", "vehicle_risk": "高波动且境内无低费场内ETF"},
    {"id": "cmd_HG", "name": "COMEX精铜", "group": "工业金属", "cot": "cot_085692", "anchor": 4.54, "vehicle": "有色ETF 159980（期货篮子）/ 512400（股票）", "vehicle_risk": None},
    {"id": "cmd_CU0", "name": "沪铜主力期货", "group": "工业金属", "cot": "cot_085692", "anchor": 76000.0, "vehicle": "有色期货ETF 159980（六金属篮子）", "vehicle_risk": None},
    {"id": "cmd_OIL", "name": "布伦特原油", "group": "能源", "cot": "cot_067651", "anchor": 80.0, "vehicle": "美股能源股ETF XLE（严避USO等1446(f) PTP及高溢价油气LOF）", "vehicle_risk": "美股USO/DBO触发1446(f) 10%预扣税，境内油气LOF须防高溢价与展期磨损"},
    {"id": "cmd_CL", "name": "WTI原油", "group": "能源", "cot": "cot_067651", "anchor": 75.0, "vehicle": "能源股ETF XLE（严避USO/DBO）", "vehicle_risk": "严避1446(f) PTP"},
    {"id": "cmd_SC0", "name": "上海原油期货", "group": "能源", "cot": "cot_067651", "anchor": 560.0, "vehicle": "能源化工159981为郑商所篮子非纯原油，请勿混淆", "vehicle_risk": "159981非纯原油标的"},
    {"id": "cmd_NG", "name": "美国天然气", "group": "能源", "cot": "cot_023651", "anchor": 3.45, "vehicle": "高波动寡妇制造机，严避UNG(1446(f) PTP)", "vehicle_risk": "极高展期磨损 + UNG触发1446(f) 10%预扣税"},
    {"id": "dce_meal", "name": "大商所豆粕主力", "group": "农产品", "cot": "cot_026603", "anchor": 3000.0, "vehicle": "豆粕ETF 159985（下单必查IOPV，溢价≥2%禁买）", "vehicle_risk": None},
)

# Map ETFs to underlying index IDs WITH strict region gating (prevents cross-region mismatch!)
_ETF_INDEX_HINTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("沪深300", "idx_sh000300", ("cn",)),
    ("300", "idx_sh000300", ("cn",)),
    ("上证50", "idx_sh000016", ("cn",)),
    ("A500", "idx_sh000510", ("cn",)),
    ("中证500", "idx_sh000905", ("cn",)),
    ("中证1000", "idx_sh000852", ("cn",)),
    ("创业板", "idx_sz399006", ("cn",)),
    ("科创50", "idx_sh000688", ("cn",)),
    ("科创", "idx_sh000688", ("cn",)),
    ("红利", "idx_sh000922", ("cn",)),
    ("北证50", "idx_bj899050", ("cn",)),
    ("转债", "idx_sh000832", ("cn",)),
    ("恒生科技", "idx_hkHSTECH", ("hk",)),
    ("恒科", "idx_hkHSTECH", ("hk",)),
    ("恒生国企", "idx_hkHSCEI", ("hk",)),
    ("国企", "idx_hkHSCEI", ("hk",)),
    ("恒生", "idx_hkHSI", ("hk",)),
    ("盈富", "idx_hkHSI", ("hk",)),
    ("标普500", "idx_SPX", ("us",)),
    ("标普等权", "idx_SPXEW", ("us",)),
    ("纳斯达克100", "idx_NDX", ("us",)),
    ("纳指", "idx_NDX", ("us",)),
    ("道琼斯", "idx_DJI", ("us",)),
    ("罗素", "idx_RUT", ("us",)),
    ("半导体", "idx_SOX", ("us",)),
    ("东证", "idx_TOPIX", ("jp", "non_us", "global")),
    ("日经", "idx_N225", ("jp", "non_us", "global")),
    ("德国", "idx_GDAXI", ("eu", "non_us", "global")),
    ("法国", "idx_FCHI", ("eu", "non_us", "global")),
    ("欧洲", "idx_STOXX50E", ("eu", "non_us", "global")),
    ("印度", "idx_NSEI", ("apac_em", "non_us", "global")),
    ("韩国", "idx_KS11", ("apac_em", "non_us", "global")),
    ("台湾", "idx_TWII", ("apac_em", "non_us", "global")),
)


def _sf(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _num_or(val: Any, default: float) -> float:
    """Explicit None-safe numeric fallback (preserves valid 0.0!)."""
    v = _sf(val)
    return default if v is None else v


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _read_json_maybe_gz(path: Path) -> Any:
    if path.is_file():
        raw = path.read_bytes()
        if path.suffix == ".gz":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))
    gz = path.with_suffix(path.suffix + ".gz")
    if gz.is_file():
        return json.loads(gzip.decompress(gz.read_bytes()).decode("utf-8"))
    return None


def _compute_price_telemetry(
    closes: Sequence[float],
    volumes: Sequence[float] | None = None,
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Compute strictly causal price/volume dip & trend telemetry from chronological series."""
    use_hl = (
        highs is not None
        and lows is not None
        and len(highs) == len(closes)
        and len(lows) == len(closes)
    )
    px: list[float] = []
    hi_aligned: list[float] | None = [] if use_hl else None
    lo_aligned: list[float] | None = [] if use_hl else None
    for idx, c in enumerate(closes):
        cv = _sf(c)
        if cv is not None and cv > 0.0:
            px.append(cv)
            if hi_aligned is not None and lo_aligned is not None and highs is not None and lows is not None:
                hv, lv = _sf(highs[idx]), _sf(lows[idx])
                if hv is not None and lv is not None and hv >= lv > 0.0:
                    hi_aligned.append(hv)
                    lo_aligned.append(lv)
                else:
                    hi_aligned.append(cv)
                    lo_aligned.append(cv)
    n = len(px)
    if n < 5:
        return {"bars": n, "available": False}
    cur = px[-1]
    win_peak = px[-252:] if n >= 252 else px
    peak = max(win_peak)
    trough = min(win_peak)
    dd_250d = round(((cur / peak) - 1.0) * 100.0, 2) if peak > 0 else None
    pos_in_range = round(((cur - trough) / (peak - trough)) * 100.0, 1) if peak > trough else 50.0

    def _ma(w: int) -> float | None:
        if n < w:
            return None
        return sum(px[-w:]) / float(w)

    ma20 = _ma(20)
    ma60 = _ma(60)
    ma120 = _ma(120)
    ma200 = _ma(200)
    ma1000 = _ma(1000)

    dev_20d = round(((cur / ma20) - 1.0) * 100.0, 2) if ma20 else None
    dev_60d = round(((cur / ma60) - 1.0) * 100.0, 2) if ma60 else None
    dev_200d = round(((cur / ma200) - 1.0) * 100.0, 2) if ma200 else (
        round(((cur / ma120) - 1.0) * 100.0, 2) if ma120 else None
    )
    dev_200d_basis = "200d" if ma200 else ("120d" if ma120 else None)
    dev_200w = round(((cur / ma1000) - 1.0) * 100.0, 2) if ma1000 else None

    rsi_14 = compute_wilder_rsi(px, period=14) if n >= 15 else None

    # 60d log-price z-score
    z_60d = None
    if n >= 60:
        lw = [math.log(c) for c in px[-60:]]
        m60 = sum(lw) / 60.0
        sd60 = math.sqrt(sum((x - m60) ** 2 for x in lw) / 59.0)
        if sd60 > 1e-9:
            z_60d = round((math.log(cur) - m60) / sd60, 2)

    # 20d Bollinger %B
    boll_b = None
    if n >= 20 and ma20 is not None:
        sd20 = math.sqrt(sum((c - ma20) ** 2 for c in px[-20:]) / 19.0)
        if sd20 > 1e-9:
            lower = ma20 - 2.0 * sd20
            upper = ma20 + 2.0 * sd20
            boll_b = round((cur - lower) / (upper - lower), 3)

    # 20d realized annualized volatility & TSMOM
    vol_20d_ann = None
    if n >= 21:
        rets = [math.log(px[i] / px[i - 1]) for i in range(n - 20, n)]
        mr = sum(rets) / len(rets)
        vr = sum((r - mr) ** 2 for r in rets) / max(1, len(rets) - 1)
        vol_20d_ann = round(math.sqrt(max(vr, 0.0) * 252.0) * 100.0, 2)

    ret_5d = round(((cur / px[-6]) - 1.0) * 100.0, 2) if n >= 6 else None
    ret_20d = round(((cur / px[-21]) - 1.0) * 100.0, 2) if n >= 21 else None
    ret_60d = round(((cur / px[-61]) - 1.0) * 100.0, 2) if n >= 61 else None
    ret_120d = round(((cur / px[-121]) - 1.0) * 100.0, 2) if n >= 121 else None

    daily_sig = max((vol_20d_ann / 100.0) / math.sqrt(252.0), 0.005) if vol_20d_ann is not None else 0.012
    tsmom_score = None
    z_parts = []
    if n >= 21:
        z_parts.append(math.log(cur / px[-21]) / (daily_sig * math.sqrt(20.0)))
    if n >= 61:
        z_parts.append(math.log(cur / px[-61]) / (daily_sig * math.sqrt(60.0)))
    if n >= 121:
        z_parts.append(math.log(cur / px[-121]) / (daily_sig * math.sqrt(120.0)))
    if z_parts:
        tsmom_score = round(sum(z_parts) / len(z_parts), 3)

    # Volume capitulation / expansion ratio (last bar & 3d avg vs 20d avg)
    vol_ratio_1d = None
    vol_ratio_5d = None
    if volumes:
        vs = [float(v) for v in volumes if _sf(v) is not None and float(v) > 0.0]
        if len(vs) >= 21:
            ma_v20 = sum(vs[-21:-1]) / 20.0
            if ma_v20 > 0.0:
                vol_ratio_1d = round(vs[-1] / ma_v20, 2)
                vol_ratio_5d = round((sum(vs[-5:]) / 5.0) / ma_v20, 2)

    ma_bull_aligned = bool(ma20 and ma60 and cur > ma20 and ma20 >= ma60)
    above_200d = bool(ma200 and cur > ma200) if ma200 else (bool(ma120 and cur > ma120) if ma120 else None)
    right_exit = compute_right_exit_line(px, hi_aligned, lo_aligned)

    return {
        "bars": n,
        "available": True,
        "latest_close": round(cur, 4),
        "ma20": round(ma20, 4) if ma20 is not None else None,
        "ma60": round(ma60, 4) if ma60 is not None else None,
        "ma200": round(ma200, 2) if ma200 is not None else None,
        "dd_250d_pct": dd_250d,  # compatibility alias for older exports
        "dd_window_bars": len(win_peak),
        "dd_peak_pct": dd_250d,
        "pos_in_range_pct": pos_in_range,
        "dev_20d_pct": dev_20d,
        "dev_60d_pct": dev_60d,
        "dev_200d_pct": dev_200d,
        "dev_200d_basis": dev_200d_basis,
        "dev_200w_pct": dev_200w,
        "rsi_14": rsi_14,
        "z_60d": z_60d,
        "boll_pct_b": boll_b,
        "vol_20d_ann_pct": vol_20d_ann,
        "ret_5d_pct": ret_5d,
        "ret_20d_pct": ret_20d,
        "ret_60d_pct": ret_60d,
        "ret_120d_pct": ret_120d,
        "tsmom_z": tsmom_score,
        "vol_ratio_1d": vol_ratio_1d,
        "vol_ratio_5d": vol_ratio_5d,
        "ma_bull_aligned": ma_bull_aligned,
        "above_200d": above_200d,
        "right_exit_line": right_exit,
    }


def compute_right_exit_line(
    closes: Sequence[float],
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
    *,
    ma_window: int = 60,
    atr_window: int = 20,
    atr_mult: float = 2.5,
    peak_window: int = 60,
) -> dict[str, Any]:
    """Strictly causal right-track trailing exit line: `max(MA60, peak - 2.5 * ATR20)`.

    Uses true OHLC True Range when aligned `highs` and `lows` are provided; otherwise
    falls back cleanly to close-to-close absolute daily range `|c_t - c_{t-1}|`.
    """
    px = [float(c) for c in closes if _sf(c) is not None and float(c) > 0.0]
    n = len(px)
    if n < 2:
        return {
            "available": False,
            "exit_line": None,
            "ma60": None,
            "peak": None,
            "atr20": None,
            "chandelier_stop": None,
            "binding_rule": None,
            "below_exit_line": False,
            "distance_to_exit_pct": None,
        }
    cur = px[-1]
    ma60 = (sum(px[-ma_window:]) / float(ma_window)) if n >= ma_window else None
    peak = max(px[-peak_window:]) if n >= peak_window else max(px)

    use_hl = (
        highs is not None
        and lows is not None
        and len(highs) == len(closes)
        and len(lows) == len(closes)
        and len(px) == len(closes)
    )
    trs: list[float] = []
    for i in range(1, n):
        prev_c = px[i - 1]
        if use_hl and highs is not None and lows is not None:
            hi_v, lo_v = _sf(highs[i]), _sf(lows[i])
            if hi_v is not None and lo_v is not None and hi_v >= lo_v > 0.0:
                trs.append(max(hi_v - lo_v, abs(hi_v - prev_c), abs(lo_v - prev_c)))
                continue
        trs.append(abs(px[i] - prev_c))

    atr20 = (sum(trs[-atr_window:]) / float(atr_window)) if len(trs) >= atr_window else None
    raw_chandelier = (peak - float(atr_mult) * atr20) if atr20 is not None else None
    chandelier = raw_chandelier if (raw_chandelier is not None and raw_chandelier > 0.0) else None
    candidates = [v for v in (ma60, chandelier) if v is not None and v > 0.0]
    exit_line = max(candidates) if candidates else None
    if exit_line is None:
        binding = None
    elif ma60 is not None and (chandelier is None or ma60 >= chandelier):
        binding = "ma60"
    else:
        binding = "chandelier_atr20"

    return {
        "available": exit_line is not None,
        "exit_line": round(exit_line, 4) if exit_line is not None else None,
        "ma60": round(ma60, 4) if ma60 is not None else None,
        "peak": round(peak, 4),
        "atr20": round(atr20, 4) if atr20 is not None else None,
        "chandelier_stop": round(chandelier, 4) if chandelier is not None else None,
        "binding_rule": binding,
        "below_exit_line": bool(exit_line is not None and cur < exit_line),
        "distance_to_exit_pct": (
            round(((cur / exit_line) - 1.0) * 100.0, 2)
            if (exit_line is not None and exit_line > 0.0)
            else None
        ),
    }


def compute_market_breadth(telemetry_items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute strictly causal right-track breadth (% of constituents above MA60)."""
    total = 0
    above_ma60 = 0
    bull_aligned = 0
    for item in telemetry_items:
        tel = item.get("telemetry") if isinstance(item.get("telemetry"), Mapping) else item
        if not isinstance(tel, Mapping) or not tel.get("available"):
            continue
        c = _sf(tel.get("latest_close"))
        m60 = _sf(tel.get("ma60"))
        if c is None or m60 is None or m60 <= 0.0:
            continue
        total += 1
        if c > m60:
            above_ma60 += 1
        if tel.get("ma_bull_aligned"):
            bull_aligned += 1
    if total == 0:
        return {
            "available": False,
            "total": 0,
            "above_ma60_count": 0,
            "breadth_pct": None,
            "bull_aligned_pct": None,
            "breadth_confirmed": False,
        }
    breadth_pct = round(100.0 * above_ma60 / float(total), 1)
    bull_pct = round(100.0 * bull_aligned / float(total), 1)
    return {
        "available": True,
        "total": total,
        "above_ma60_count": above_ma60,
        "breadth_pct": breadth_pct,
        "bull_aligned_pct": bull_pct,
        "breadth_confirmed": breadth_pct >= 50.0,
    }


def check_left_tranche_spacing(
    *,
    sessions_since_last_tranche: int | None,
    price_change_from_last_tranche_pct: float | None,
    min_tranche_gap_sessions: int = 5,
    step_down_pct: float = -5.0,
    high_vol_mode: bool = False,
    consecutive_early_step_downs: int = 0,
) -> dict[str, Any]:
    """Enforce left-tranche minimum session spacing (5/10d) or -5%/-6% step-down guard.

    Prevents consecutive-day knife-catching (cannot fire 3 days in a row even in a crash).
    """
    eff_gap = max(int(min_tranche_gap_sessions), 10) if high_vol_mode else max(1, int(min_tranche_gap_sessions))
    eff_step = min(float(step_down_pct), -6.0) if high_vol_mode else float(step_down_pct)
    if sessions_since_last_tranche is None:
        return {
            "allowed": True,
            "reason": "first_tranche",
            "min_tranche_gap_sessions": eff_gap,
            "step_down_pct": eff_step,
        }
    gap = int(sessions_since_last_tranche)
    if gap >= eff_gap:
        return {
            "allowed": True,
            "reason": "min_gap_satisfied",
            "min_tranche_gap_sessions": eff_gap,
            "step_down_pct": eff_step,
        }
    chg = _sf(price_change_from_last_tranche_pct)
    if (
        gap >= 1
        and chg is not None
        and chg <= eff_step
        and int(consecutive_early_step_downs) < 1
    ):
        return {
            "allowed": True,
            "reason": "step_down_threshold_met",
            "min_tranche_gap_sessions": eff_gap,
            "step_down_pct": eff_step,
        }
    return {
        "allowed": False,
        "reason": (
            f"左侧分批间距护栏拦截：距上次仅{gap}个交易日(<{eff_gap}日)"
            + ("且已用尽单次急跌步进配额" if int(consecutive_early_step_downs) >= 1 else f"且回撤未达{eff_step:.1f}%")
        ),
        "min_tranche_gap_sessions": eff_gap,
        "step_down_pct": eff_step,
    }


def apply_left_tranche_spacing_to_series(
    raw_signals: Sequence[bool],
    closes: Sequence[float],
    *,
    min_tranche_gap_sessions: int = 5,
    step_down_pct: float = -5.0,
    high_vol_mode: bool = False,
) -> list[bool]:
    """Filter chronological left-tranche trigger flags with spacing & step-down guards (zero lookahead)."""
    n = min(len(raw_signals), len(closes))
    out: list[bool] = []
    last_idx: int | None = None
    last_px: float | None = None
    early_step_downs = 0
    for i in range(n):
        if not raw_signals[i]:
            out.append(False)
            continue
        cur_px = _sf(closes[i])
        if cur_px is None or cur_px <= 0.0:
            out.append(False)
            continue
        gap = (i - last_idx) if last_idx is not None else None
        chg_pct = (((cur_px / last_px) - 1.0) * 100.0) if (last_px is not None and last_px > 0.0) else None
        chk = check_left_tranche_spacing(
            sessions_since_last_tranche=gap,
            price_change_from_last_tranche_pct=chg_pct,
            min_tranche_gap_sessions=min_tranche_gap_sessions,
            step_down_pct=step_down_pct,
            high_vol_mode=high_vol_mode,
            consecutive_early_step_downs=early_step_downs,
        )
        if chk["allowed"]:
            out.append(True)
            if chk["reason"] == "step_down_threshold_met":
                early_step_downs += 1
            else:
                early_step_downs = 0
            last_idx = i
            last_px = cur_px
        else:
            out.append(False)
    return out


def evaluate_iopv_premium_gate(
    etf_row: Mapping[str, Any] | None = None,
    ef_row: Mapping[str, Any] | None = None,
    *,
    hard_block_threshold_pct: float = 2.0,
) -> dict[str, Any]:
    """Evaluate ETF IOPV/NAV premium hard buy-block (`>= 2.0%` -> `new_buy_allowed = False`)."""
    e = etf_row or {}
    ef = ef_row or {}
    prem = _sf(ef.get("validated_premium_pct"))
    source = "validated_premium_pct" if prem is not None else None
    if prem is None:
        prem = _sf(ef.get("iopv_premium_pct"))
        if prem is not None:
            source = "ef_iopv_premium_pct"
    if prem is None:
        prem = _sf(e.get("iopv_premium_pct"))
        if prem is not None:
            source = "etf_iopv_premium_pct"
    if prem is None:
        lc = _sf(ef.get("latest_close"))
        onav = _sf(ef.get("official_nav"))
        if (
            lc is not None
            and onav is not None
            and onav > 0.0
            and ef.get("latest_close_date")
            and ef.get("latest_close_date") == ef.get("official_nav_date")
            and ef.get("nav_tier") == "verified_same_day_nav"
        ):
            prem = ((lc / onav) - 1.0) * 100.0
            source = "same_day_close_vs_official_nav"
    blocked = bool(prem is not None and prem >= float(hard_block_threshold_pct))
    return {
        "available": prem is not None,
        "premium_pct": round(prem, 3) if prem is not None else None,
        "threshold_pct": float(hard_block_threshold_pct),
        "source": source,
        "hard_blocked": blocked,
        "reason": (
            f"场内IOPV溢价(+{prem:.2f}%) >= {hard_block_threshold_pct:.1f}% 硬拦截禁买"
            if blocked and prem is not None
            else None
        ),
    }


def evaluate_liquidity_trap_gate(
    closes: Sequence[float],
    volumes: Sequence[float] | None,
    *,
    market: str = "a-share",
    volume_multiplier: float = 1.0,
    min_avg_turnover_20d: float | None = None,
    explicit_avg_turnover_20d: float | None = None,
) -> dict[str, Any]:
    """Evaluate 20d average daily turnover liquidity trap gate (strictly causal)."""
    default_thresholds = {
        "a-share": 5_000_000.0,
        "cn": 5_000_000.0,
        "hk-stock": 2_000_000.0,
        "hk": 2_000_000.0,
        "us-stock": 1_000_000.0,
        "us": 1_000_000.0,
    }
    threshold = (
        float(min_avg_turnover_20d)
        if (min_avg_turnover_20d is not None and math.isfinite(float(min_avg_turnover_20d)) and float(min_avg_turnover_20d) > 0.0)
        else default_thresholds.get(str(market or "").strip().lower(), 2_000_000.0)
    )
    avg_turnover = _sf(explicit_avg_turnover_20d)
    if avg_turnover is None and volumes:
        turnovers: list[float] = []
        n = min(len(closes), len(volumes))
        for i in range(max(0, n - 20), n):
            c = _sf(closes[i])
            v = _sf(volumes[i])
            if c is not None and c > 0.0 and v is not None and v > 0.0:
                turnovers.append(c * v * float(volume_multiplier))
        if len(turnovers) >= 20:
            avg_turnover = sum(turnovers[-20:]) / 20.0
    is_trap = bool(avg_turnover is not None and avg_turnover < threshold)
    return {
        "available": avg_turnover is not None,
        "avg_turnover_20d": round(avg_turnover, 2) if avg_turnover is not None else None,
        "min_threshold": threshold,
        "liquidity_trap": is_trap,
        "reason": (
            f"近20日日均成交额 {avg_turnover:,.0f} 低于流动性门槛 {threshold:,.0f}（流动性陷阱禁买）"
            if is_trap and avg_turnover is not None
            else None
        ),
    }


def evaluate_structured_financial_health(
    sf: Mapping[str, Any] | None,
    efe_release: Mapping[str, Any] | None = None,
    *,
    cutoff_date: str | None = None,
    paradigm: str = "",
) -> dict[str, Any]:
    """Structured dated financial-health checks (zero lookahead; runs alongside text checks)."""
    hard_flags: list[str] = []
    warn_flags: list[str] = []
    cdate = str(cutoff_date or "")[:10]

    def _is_known(rec: Mapping[str, Any]) -> bool:
        if not cdate:
            return True
        pub = str(
            rec.get("published_on")
            or rec.get("as_of_date")
            or rec.get("filing_date")
            or (rec.get("source") or {}).get("published_on")
            or ""
        )[:10]
        return (not pub) or (pub <= cdate)

    # 1. Dated PIT financial evidence release
    if isinstance(efe_release, Mapping) and _is_known(efe_release):
        st = str(efe_release.get("status") or "").strip().lower()
        if st in ("distressed", "going_concern", "audit_qualified", "delisting_warning", "late_filing", "negative_equity"):
            hard_flags.append(f"结构化财报风险({st})")
        elif st == "weakening":
            warn_flags.append("结构化季报盈利或现金流走弱")

    # 2. Structured dated health block on stock fundamentals
    sf_map = sf if isinstance(sf, Mapping) else {}
    health = sf_map.get("financial_health") if isinstance(sf_map.get("financial_health"), Mapping) else {}
    extra = sf_map.get("extra_verified_metrics") if isinstance(sf_map.get("extra_verified_metrics"), Mapping) else {}
    is_financial_sector = any(k in str(paradigm or "").lower() for k in ("bank", "insurance", "broker", "financial", "reit"))

    for blk in (health, extra):
        if not blk or not _is_known(blk):
            continue
        for flag_key, label in (
            ("going_concern_warning", "结构化持续经营警示"),
            ("qualified_audit_opinion", "结构化非标审计意见"),
            ("delisting_risk", "结构化退市风险警示"),
            ("late_filing_nt_10q", "结构化财报逾期未披露(NT 10-Q)"),
            ("negative_shareholders_equity", "结构化净资产为负"),
        ):
            if blk.get(flag_key) is True:
                hard_flags.append(label)
        ic = _sf(blk.get("interest_coverage"))
        fcf = _sf(blk.get("fcf_ttm"))
        ocf = _sf(blk.get("ocf_ttm"))
        if ic is not None and ic < 2.0 and ((fcf is not None and fcf < 0.0) or (ocf is not None and ocf < 0.0)):
            hard_flags.append(f"结构化偿债告警(利息覆盖{ic:.2f}x叠负现金流)")
        elif ic is not None and ic < 1.5 and not is_financial_sector:
            warn_flags.append(f"结构化利息覆盖偏低({ic:.2f}x)")
        nd_ebitda = _sf(blk.get("net_debt_to_ebitda"))
        if not is_financial_sector and nd_ebitda is not None and nd_ebitda > 6.0:
            warn_flags.append(f"结构化高杠杆(净负债/EBITDA={nd_ebitda:.1f}x)")
        curr_ratio = _sf(blk.get("current_ratio"))
        if not is_financial_sector and curr_ratio is not None and curr_ratio < 0.6:
            warn_flags.append(f"结构化短期流动性紧张(流动比率{curr_ratio:.2f})")

    hard_flags = list(dict.fromkeys(hard_flags))
    warn_flags = list(dict.fromkeys(warn_flags))
    return {
        "hard_block": bool(hard_flags),
        "hard_flags": hard_flags,
        "warn_flags": warn_flags,
    }


def _attach_research_and_action_envelopes(
    item: dict[str, Any],
    *,
    new_buy_allowed: bool,
    eligibility_scope: str,
    do_not_act_conditions: Sequence[str] = (),
    right_exit_line: dict[str, Any] | None = None,
    tranche_spacing_guard: dict[str, Any] | None = None,
    liquidity_gate: dict[str, Any] | None = None,
    iopv_premium_gate: dict[str, Any] | None = None,
    structured_health: dict[str, Any] | None = None,
    breadth: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach orthogonal `research_observation` and `action_authorization` blocks (backwards-compatible)."""
    tel = item.get("telemetry") if isinstance(item.get("telemetry"), Mapping) else {}
    rexit = right_exit_line if isinstance(right_exit_line, dict) else (
        tel.get("right_exit_line") if isinstance(tel.get("right_exit_line"), dict) else None
    )
    invalidation_line = rexit.get("exit_line") if isinstance(rexit, dict) else None
    vol_ann = _sf(tel.get("vol_20d_ann_pct"))
    high_vol = bool(vol_ann is not None and vol_ann >= 30.0)
    spacing = tranche_spacing_guard or {
        "min_tranche_gap_sessions": 10 if high_vol else 5,
        "step_down_pct": -6.0 if high_vol else -5.0,
        "max_consecutive_days": 1,
    }

    dna: list[str] = list(do_not_act_conditions)
    if item.get("hard_block") and item.get("hard_block_reason"):
        dna.append(str(item["hard_block_reason"]))
    for fl in item.get("anti_trap_flags") or ():
        if fl:
            dna.append(str(fl))
    if isinstance(iopv_premium_gate, dict) and iopv_premium_gate.get("hard_blocked") and iopv_premium_gate.get("reason"):
        dna.append(str(iopv_premium_gate["reason"]))
    if isinstance(liquidity_gate, dict) and liquidity_gate.get("liquidity_trap") and liquidity_gate.get("reason"):
        dna.append(str(liquidity_gate["reason"]))
    if isinstance(rexit, dict) and rexit.get("below_exit_line"):
        dna.append(f"收盘跌破右侧跟踪止损线 max(MA60, peak-2.5*ATR20)={invalidation_line}")
    dedup_dna = list(dict.fromkeys(c for c in dna if c))

    eff_new_buy = bool(new_buy_allowed)
    if item.get("hard_block"):
        eff_new_buy = False
    if isinstance(iopv_premium_gate, dict) and iopv_premium_gate.get("hard_blocked"):
        eff_new_buy = False
    if isinstance(liquidity_gate, dict) and liquidity_gate.get("liquidity_trap"):
        eff_new_buy = False

    item["research_observation"] = {
        "left_score": item.get("left_score"),
        "left_tier": item.get("left_tier"),
        "right_score": item.get("right_score"),
        "right_tier": item.get("right_tier"),
        "combined_tier": item.get("combined_tier"),
        "left_triggers": list(item.get("left_triggers") or ()),
        "right_triggers": list(item.get("right_triggers") or ()),
        "valuation_regime": item.get("paradigm") or item.get("asset_class") or item.get("market") or item.get("group"),
        "breadth": breadth,
    }
    item["action_authorization"] = {
        "new_buy_allowed": eff_new_buy,
        "action_authorized": eff_new_buy,
        "eligibility_scope": eligibility_scope,
        "invalidation_line": invalidation_line,
        "right_exit_line": rexit,
        "do_not_act_conditions": dedup_dna,
        "tranche_spacing_guard": spacing,
        "liquidity_gate": liquidity_gate,
        "iopv_premium_gate": iopv_premium_gate,
        "structured_health": structured_health,
    }
    return item


def _classify_left_tier(
    left_score: float,
    *,
    hard_block: bool,
    fired_triggers: Sequence[str],
    anti_trap_cap: float | None = None,
) -> tuple[str, str, str]:
    """Return (left_tier, left_badge_short, left_label_zh)."""
    if hard_block:
        return ("no_dip_knife", "⛔ 禁抄底", "⛔ 硬排雷/禁左侧抄底（0%）")
    eff_score = min(left_score, anti_trap_cap) if anti_trap_cap is not None else left_score
    if eff_score >= 72.0 and len(fired_triggers) >= 2:
        return ("strong_dip", "估值观察偏强", "估值与回撤同现")
    if eff_score >= 55.0 and len(fired_triggers) >= 1:
        return ("staged_value", "🧭 左侧价值", "估值观察区")
    if eff_score >= 35.0:
        return ("watch_wait", "⏳ 左侧等待", "⏳ 左侧未到位 · 耐心等待")
    return ("no_dip_knife", "⛔ 暂禁低吸", "⛔ 估值贵/赔率不足 · 禁左侧抄底")


def _classify_right_tier(
    right_score: float,
    *,
    hard_block: bool = False,
    right_locked: bool = False,
) -> tuple[str, str, str]:
    """Return (right_tier, right_badge_short, right_label_zh)."""
    if hard_block or right_locked:
        return ("right_defend", "🛡️ 右侧防守", "🛡️ 右侧红灯锁 · 追涨 0%")
    if right_score >= 72.0:
        return ("right_go", "趋势较强", "趋势较强，仅用于比较")
    if right_score >= 55.0:
        return ("right_probe", "趋势回升", "动量回升，仅用于观察")
    return ("right_defend", "🛡️ 右侧防守", "🛡️ 右侧趋势压制 · 不追高")


def _synthesize_combined(
    left_tier: str,
    right_tier: str,
    *,
    hard_block: bool,
    hard_block_reason: str = "",
) -> tuple[str, str, str]:
    """Return (combined_tier, combined_badge_zh, combined_tone)."""
    if hard_block:
        lbl = f"⛔ 硬排雷禁买（{hard_block_reason}）" if hard_block_reason else "⛔ 硬排雷禁买（0%）"
        return ("hard_block", lbl, "danger")
    if left_tier == "strong_dip":
        if right_tier in ("right_go", "right_probe"):
            return ("dual_resonance", "估值与趋势同向", "ok")
        return ("left_dip_window", "左侧观察较强，动量偏弱", "left")
    if left_tier == "staged_value":
        if right_tier in ("right_go", "right_probe"):
            return ("value_tailwind", "估值与趋势同向", "ok")
        return ("left_base_build", "估值偏低，趋势待确认", "left")
    if left_tier == "watch_wait":
        if right_tier == "right_go":
            return ("right_momentum", "趋势偏强，估值待核", "right")
        if right_tier == "right_probe":
            return ("right_probe", "趋势回升", "warn")
        return ("dual_defend", "双轨观察偏弱", "neutral")
    # left_tier == "no_dip_knife"
    if right_tier in ("right_go", "right_probe"):
        return ("rich_trend_caution", "⚠️ 高位趋势警戒 · 禁新钱追高", "warn")
    return ("dual_red_lock", "⛔ 双轨红灯 · 严禁抄底与追高", "danger")


def _compute_right_trend_score(tel: dict[str, Any], *, macro_bonus: float = 0.0) -> tuple[float, list[str]]:
    """Compute pure right-side trend/momentum/volume score (0-100) from telemetry."""
    if not tel.get("available"):
        return 40.0, []
    score = 35.0
    reasons: list[str] = []
    dev20 = tel.get("dev_20d_pct")
    dev60 = tel.get("dev_60d_pct")
    dev200 = tel.get("dev_200d_pct")
    tsmom = tel.get("tsmom_z")
    vr5 = tel.get("vol_ratio_5d")

    if dev200 is not None:
        if dev200 >= 2.0:
            score += 22.0
            window = "120" if tel.get("dev_200d_basis") == "120d" else "200"
            reasons.append(f"高于{window}日均线 {dev200:.1f}%")
        elif dev200 >= 0.0:
            score += 12.0
        elif dev200 <= -8.0:
            score -= 14.0
        else:
            score -= 6.0

    if tel.get("ma_bull_aligned"):
        score += 18.0
        reasons.append("20日/60日均线多头排列")
    elif dev20 is not None and dev20 > 0.0:
        score += 7.0
    elif dev20 is not None and dev20 < -3.0:
        score -= 8.0

    if tsmom is not None:
        score += _clip(tsmom * 14.0, -18.0, 20.0)
        if tsmom >= 0.75:
            reasons.append(f"中短期动量走强(Z={tsmom:+.2f})")

    if vr5 is not None:
        if vr5 >= 1.15 and (tel.get("ret_5d_pct") or 0.0) > 0.0:
            score += 8.0
            reasons.append(f"放量上涨({vr5:.2f}x均量)")
        elif vr5 <= 0.80 and (tel.get("ret_5d_pct") or 0.0) > 0.0:
            score -= 5.0

    score += _clip(macro_bonus, -15.0, 15.0)
    return round(_clip(score, 0.0, 100.0), 1), reasons


def _bounded_prices(repo, path, cutoff, edition):
    raw = path.read_bytes()
    current = json.loads(raw)
    if cutoff is None:
        # Date-only benchmark experiments are historical close comparisons.
        return current
    return select_known_shard(repo, path.relative_to(repo).as_posix(), current,
                              sha256(raw).hexdigest(), cutoff, expected_edition_id=edition)[0]


def _unpack_hist_tuple(
    rec: tuple[Any, ...] | None,
) -> tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]:
    if not rec:
        return ([], [], [], None, None)
    if len(rec) >= 5:
        return (rec[0], rec[1], rec[2], rec[3], rec[4])
    return (rec[0], rec[1], rec[2] if len(rec) >= 3 else [], None, None)


def _load_index_histories(
    repo: Path, cutoff_date: str, *, cutoff=None, edition=None
) -> dict[str, tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]]:
    """Load stitched 10-year index closes (market_challenger_inputs) + 150d OHLCV (klines/core.json)."""
    series_map: dict[str, dict[str, float]] = {}
    vol_map: dict[str, dict[str, float]] = {}
    high_map: dict[str, dict[str, float]] = {}
    low_map: dict[str, dict[str, float]] = {}

    # 1. Multi-year market_challenger_inputs (2016..2026)
    mc_path = repo / "equity/state/market_challenger.json"
    if mc_path.is_file():
        mc = json.loads(mc_path.read_text(encoding="utf-8"))
        parts = mc.get("input_parts") or {}
        in_dir = repo / "equity/state/market_challenger_inputs"
        for k, sha in parts.items():
            if k == "meta" or not sha:
                continue
            obj = _read_json_maybe_gz(in_dir / f"{sha}.json")
            if not isinstance(obj, dict):
                continue
            for sym_id, rows in (obj.get("targets") or {}).items():
                bucket = series_map.setdefault(sym_id, {})
                for row in rows or ():
                    if isinstance(row, list) and len(row) >= 2:
                        d = str(row[0])[:10]
                        c = _sf(row[1])
                        if d <= cutoff_date and c is not None and c > 0.0:
                            bucket[d] = c

    # 2. Overlay 150d OHLCV from klines/core.json (captures latest midday/today bar + H/L + volume)
    core_path = repo / "equity/state/klines/core.json"
    if core_path.is_file():
        core = _bounded_prices(repo, core_path, cutoff, edition)
        for sym_id, rec in (core.get("series") or {}).items():
            bucket = series_map.setdefault(sym_id, {})
            vbucket = vol_map.setdefault(sym_id, {})
            hbucket = high_map.setdefault(sym_id, {})
            lbucket = low_map.setdefault(sym_id, {})
            for bar in (rec.get("bars") or ()):
                if isinstance(bar, list) and len(bar) >= 5:
                    d = str(bar[0])[:10]
                    h = _sf(bar[2])
                    low = _sf(bar[3])
                    c = _sf(bar[4])
                    v = _sf(bar[5]) if len(bar) >= 6 else None
                    if d <= cutoff_date and c is not None and c > 0.0:
                        bucket[d] = c
                        if h is not None and low is not None and h >= low > 0.0:
                            hbucket[d] = h
                            lbucket[d] = low
                        if v is not None and v > 0.0:
                            vbucket[d] = v

    out: dict[str, tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]] = {}
    for sym_id, dmap in series_map.items():
        dates = sorted(dmap.keys())
        closes = [dmap[d] for d in dates]
        vdict = vol_map.get(sym_id) or {}
        vols = [vdict.get(d, 0.0) for d in dates]
        hdict = high_map.get(sym_id) or {}
        ldict = low_map.get(sym_id) or {}
        if hdict and ldict:
            highs: list[float] | None = [hdict.get(d, dmap[d]) for d in dates]
            lows: list[float] | None = [ldict.get(d, dmap[d]) for d in dates]
        else:
            highs, lows = None, None
        out[sym_id] = (dates, closes, vols, highs, lows)
    return out


def _load_stock_histories(
    repo: Path, cutoff_date: str, *, cutoff=None, edition=None
) -> dict[str, tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]]:
    """Load stitched ~400d stock closes (stock_accuracy_inputs) + 150d OHLCV (klines/stocks_*.json)."""
    series_map: dict[str, dict[str, float]] = {}
    vol_map: dict[str, dict[str, float]] = {}
    high_map: dict[str, dict[str, float]] = {}
    low_map: dict[str, dict[str, float]] = {}

    # 1. ~400d stock_accuracy_inputs
    sa_path = repo / "equity/state/stock_accuracy.json"
    if sa_path.is_file():
        sa = json.loads(sa_path.read_text(encoding="utf-8"))
        sha = sa.get("inputs_sha256")
        if sha:
            sa_obj = _read_json_maybe_gz(repo / "equity/state/stock_accuracy_inputs" / f"{sha}.json")
            if isinstance(sa_obj, dict):
                for key, rec in (sa_obj.get("stocks") or {}).items():
                    if not isinstance(rec, dict):
                        continue
                    bucket = series_map.setdefault(str(key), {})
                    for row in (rec.get("series") or ()):
                        if isinstance(row, list) and len(row) >= 2:
                            d = str(row[0])[:10]
                            c = _sf(row[1])
                            if d <= cutoff_date and c is not None and c > 0.0:
                                bucket[d] = c

    # 2. Overlay 150d OHLCV from klines/stocks_{a,hk,us}.json
    shard_to_mkt = (
        ("stocks_a.json", "a-share"),
        ("stocks_hk.json", "hk-stock"),
        ("stocks_us.json", "us-stock"),
    )
    for fname, mkt in shard_to_mkt:
        p = repo / "equity/state/klines" / fname
        if not p.is_file():
            continue
        shard = _bounded_prices(repo, p, cutoff, edition)
        for sym_id, rec in (shard.get("series") or {}).items():
            code = str(rec.get("code") or "").strip()
            if not code:
                # Extract from sym_id e.g. stk_a_600519 -> 600519
                parts = sym_id.split("_", 2)
                code = parts[2] if len(parts) == 3 else sym_id
            if mkt == "hk-stock":
                code = tax_rules.normalize_hk_code(code)
            else:
                code = code.upper()
            ckey = f"{mkt}:{code}"
            bucket = series_map.setdefault(ckey, {})
            vbucket = vol_map.setdefault(ckey, {})
            hbucket = high_map.setdefault(ckey, {})
            lbucket = low_map.setdefault(ckey, {})
            for bar in (rec.get("bars") or ()):
                if isinstance(bar, list) and len(bar) >= 5:
                    d = str(bar[0])[:10]
                    h = _sf(bar[2])
                    low = _sf(bar[3])
                    c = _sf(bar[4])
                    v = _sf(bar[5]) if len(bar) >= 6 else None
                    if d <= cutoff_date and c is not None and c > 0.0:
                        bucket[d] = c
                        if h is not None and low is not None and h >= low > 0.0:
                            hbucket[d] = h
                            lbucket[d] = low
                        if v is not None and v > 0.0:
                            vbucket[d] = v

    out: dict[str, tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]] = {}
    for ckey, dmap in series_map.items():
        dates = sorted(dmap.keys())
        closes = [dmap[d] for d in dates]
        vdict = vol_map.get(ckey) or {}
        vols = [vdict.get(d, 0.0) for d in dates]
        hdict = high_map.get(ckey) or {}
        ldict = low_map.get(ckey) or {}
        if hdict and ldict:
            highs: list[float] | None = [hdict.get(d, dmap[d]) for d in dates]
            lows: list[float] | None = [ldict.get(d, dmap[d]) for d in dates]
        else:
            highs, lows = None, None
        out[ckey] = (dates, closes, vols, highs, lows)
    return out


def _load_etf_histories(
    repo: Path, cutoff_date: str, *, cutoff=None, edition=None
) -> dict[str, tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]]:
    """Load 150d OHLCV for all 181 ETFs across the 3 ETF kline shards."""
    out: dict[str, tuple[list[str], list[float], list[float], list[float] | None, list[float] | None]] = {}
    for fname in ("etfs_onshore.json", "etfs_crossborder.json", "etfs_offshore.json"):
        p = repo / "equity/state/klines" / fname
        if not p.is_file():
            continue
        shard = _bounded_prices(repo, p, cutoff, edition)
        for sym_id, rec in (shard.get("series") or {}).items():
            code = str(rec.get("code") or "").strip().upper()
            if not code:
                continue
            by_day: dict[str, tuple[float, float, float, float]] = {}
            for bar in (rec.get("bars") or ()):
                if isinstance(bar, list) and len(bar) >= 5:
                    d = str(bar[0])[:10]
                    h = _sf(bar[2])
                    low = _sf(bar[3])
                    c = _sf(bar[4])
                    v = _sf(bar[5]) if len(bar) >= 6 else 0.0
                    if d <= cutoff_date and c is not None and c > 0.0:
                        hv = h if (h is not None and low is not None and h >= low > 0.0) else c
                        lv = low if (h is not None and low is not None and h >= low > 0.0) else c
                        by_day[d] = (c, v if v is not None and v > 0.0 else 0.0, hv, lv)
            if by_day:
                dates = sorted(by_day.keys())
                closes = [by_day[d][0] for d in dates]
                vols = [by_day[d][1] for d in dates]
                highs = [by_day[d][2] for d in dates]
                lows = [by_day[d][3] for d in dates]
                out[code] = (dates, closes, vols, highs, lows)
                if code.endswith(".HK"):
                    out[code[:-3]] = (dates, closes, vols, highs, lows)
    return out


def _load_shenwan_sector_history(repo: Path, cutoff_date: str) -> dict[str, dict[str, Any]]:
    """Merge Shenwan 31-sector vintages: returns {sector_name: {dates, closes, pes, pbs, shares, dps}}."""
    p = repo / "equity/state/a_share_industries.json"
    if not p.is_file():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    ind_names: dict[str, str] = raw.get("industries") or {}
    merged_days: dict[str, dict[str, list[Any]]] = {}
    for v in (raw.get("vintages") or ()):
        for d, rows in (v.get("days") or {}).items():
            if str(d)[:10] <= cutoff_date and isinstance(rows, dict):
                merged_days[str(d)[:10]] = rows
    sorted_dates = sorted(merged_days.keys())
    out: dict[str, dict[str, Any]] = {}
    for code, name in ind_names.items():
        closes: list[float] = []
        pes: list[float] = []
        pbs: list[float] = []
        shares: list[float] = []
        dps: list[float] = []
        for d in sorted_dates:
            row = merged_days[d].get(code)
            if not isinstance(row, list) or len(row) < 7:
                continue
            c = _sf(row[0])
            if c is not None and c > 0.0:
                closes.append(c)
                if (pe := _sf(row[2])) is not None and pe > 0.0:
                    pes.append(pe)
                if (pb := _sf(row[3])) is not None and pb > 0.0:
                    pbs.append(pb)
                if (sh := _sf(row[5])) is not None and sh >= 0.0:
                    shares.append(sh)
                if (dp := _sf(row[6])) is not None and dp >= 0.0:
                    dps.append(dp)
        if closes:
            out[name] = {
                "code": code,
                "name": name,
                "closes": closes,
                "pes": pes,
                "pbs": pbs,
                "shares": shares,
                "dps": dps,
            }
    return out


def _load_commodity_archive(repo: Path, cutoff_date: str) -> dict[str, Any]:
    """Load 520d commodity daily prices, 138w CFTC COT percentiles, and SHFE curves."""
    ptr_p = repo / "equity/state/non_equity_commodities/latest.json"
    if not ptr_p.is_file():
        return {"daily": {}, "cot_pctiles": {}}
    ptr = json.loads(ptr_p.read_text(encoding="utf-8"))
    sha = ptr.get("sha256")
    if not sha:
        return {"daily": {}, "cot_pctiles": {}}
    raw = _read_json_maybe_gz(repo / "equity/state/non_equity_commodities" / f"{sha}.json")
    if not isinstance(raw, dict):
        return {"daily": {}, "cot_pctiles": {}}

    daily_out: dict[str, tuple[list[str], list[float]]] = {}
    for sym, rec in (raw.get("daily") or {}).items():
        pairs = rec.get("pairs") if isinstance(rec, dict) else rec
        by_day_c: dict[str, float] = {}
        for row in pairs or ():
            if isinstance(row, list) and len(row) >= 2:
                d = str(row[0])[:10]
                c = _sf(row[1])
                if d <= cutoff_date and c is not None and c > 0.0:
                    by_day_c[d] = c
        if by_day_c:
            dates = sorted(by_day_c.keys())
            closes = [by_day_c[d] for d in dates]
            daily_out[sym] = (dates, closes)

    cot_pctiles: dict[str, dict[str, Any]] = {}
    for ind in (raw.get("indicators") or ()):
        if not isinstance(ind, dict) or ind.get("kind") != "cot":
            continue
        cid = str(ind.get("id") or "")
        pts = ind.get("points") or []
        ratios: list[tuple[str, float]] = []
        for row in pts:
            if isinstance(row, list) and len(row) >= 4:
                d = str(row[0])[:10]
                lg, sh, oi = _sf(row[1]), _sf(row[2]), _sf(row[3])
                if d <= cutoff_date and lg is not None and sh is not None and oi is not None and oi > 0.0:
                    ratios.append((d, (lg - sh) / oi))
        if len(ratios) >= 12:
            cur_d, cur_r = ratios[-1]
            vals = [r for _, r in ratios[-156:]]
            less = sum(1 for x in vals if x < cur_r)
            eq = sum(1 for x in vals if x == cur_r)
            pct = round(((less + 0.5 * eq) / len(vals)) * 100.0, 1)
            cot_pctiles[cid] = {
                "date": cur_d,
                "net_oi_pct": round(cur_r * 100.0, 2),
                "percentile": pct,
                "weeks": len(vals),
            }
    return {"daily": daily_out, "cot_pctiles": cot_pctiles}


def _pit_pctile(values: Sequence[float], current: float | None = None) -> float | None:
    clean = [float(x) for x in values if _sf(x) is not None]
    if len(clean) < 5:
        return None
    cur = clean[-1] if current is None else float(current)
    less = sum(1 for x in clean if x < cur)
    eq = sum(1 for x in clean if x == cur)
    return round(((less + 0.5 * eq) / len(clean)) * 100.0, 1)


def _evaluate_markets_dual_track(
    *,
    gold_snap: dict[str, Any],
    market_state: dict[str, Any],
    idx_hist: dict[str, tuple[list[str], list[float], list[float]]],
    comm_archive: dict[str, Any],
    global_all_assets: dict[str, Any] | None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Evaluate redesigned Dual-Track (Left-Side Dip-Buy x Right-Side Trend) for 4 Core Markets + Non-US + 34 Indices."""
    mkts = market_state.get("markets") or {}
    a_m = mkts.get("a_share") or {}
    hk_m = mkts.get("hk_stock") or {}
    us_m = mkts.get("us_stock") or {}
    non_us = market_state.get("non_us_global_satellite") or {}

    # 1. Gold Dual-Track (reuses gold_dual_track_authorization SSOT)
    xau_dates, xau_closes = comm_archive.get("daily", {}).get("cmd_XAU", ([], []))
    if not xau_closes and "cmd_XAU" in idx_hist:
        _, xau_closes, _, _, _ = _unpack_hist_tuple(idx_hist["cmd_XAU"])
    gold_cot = (comm_archive.get("cot_pctiles") or {}).get("cot_088691", {}).get("percentile")
    gold_auth = gold_dual_track_authorization(
        gold_snap,
        edition=market_state.get("edition_id"),
        cutoff=market_state.get("as_of_cst"),
        gold_prices=xau_closes if xau_closes else None,
        cot_percentile=gold_cot, root=root,
    )
    gold_lr = gold_auth["left_right_detail"]

    # Helper to extract telemetry for an index
    def _idx_tel(sym_id: str) -> dict[str, Any]:
        if sym_id not in idx_hist:
            return {"bars": 0, "available": False}
        _, cs, vs, hs, ls = _unpack_hist_tuple(idx_hist[sym_id])
        return _compute_price_telemetry(cs, vs, highs=hs, lows=ls)

    def _cap(value):
        return float(value) if type(value) in (int, float) and 0 <= value <= 100 else None

    def _limit_text(value):
        return f"{value:g}%" if value is not None else "待核，暂停新增"

    def _above_with_volume(sym, sessions):
        _, prices, volumes, _, _ = _unpack_hist_tuple(idx_hist.get(sym))
        if len(prices) < 199 + sessions or len(prices) != len(volumes):
            return False
        for i in range(len(prices) - sessions, len(prices)):
            previous = volumes[i - 20:i]
            if any(_sf(v) is None or v <= 0 for v in previous + [volumes[i]]):
                return False
            if prices[i] <= sum(prices[i-199:i+1])/200 or volumes[i] <= sum(previous)/20:
                return False
        return True

    # 2. A-Share Market Dual-Track (anchored on CSI300 + SSE + CSI Dividend)
    t_300 = _idx_tel("idx_sh000300")
    t_sse = _idx_tel("idx_sh000001")
    a_erp = _sf(a_m.get("erp_ttm_pct"))
    if a_erp is None:
        a_erp = _sf(a_m.get("erp_fwd_pct"))
    a_pe = _sf(a_m.get("pe_ttm"))
    a_cap = _cap(a_m.get("equity_cap_pct"))
    a_score_6 = _num_or(a_m.get("score_num"), 2.0)
    a_triggers: list[str] = []
    a_left = 20.0
    if a_erp is not None:
        if a_erp >= 6.0:
            a_left += 32.0
            a_triggers.append(f"沪深300股债性价比(ERP) {a_erp:.2f}% ≥ 6.0% 高安全边际区")
        elif a_erp >= 4.8:
            a_left += 22.0
            a_triggers.append(f"沪深300 ERP {a_erp:.2f}% 处于偏低估值带")
        elif a_erp < 3.0:
            a_left -= 10.0
    if t_300.get("available"):
        dd = _num_or(t_300.get("dd_250d_pct"), 0.0)
        dev200 = _num_or(t_300.get("dev_200d_pct"), 0.0)
        rsi = t_300.get("rsi_14")
        if dd <= -15.0:
            a_left += 20.0
            a_triggers.append(f"沪深300距阶段高点回撤 {dd:.1f}% 达左侧深折价区")
        elif dd <= -8.0:
            a_left += 12.0
            a_triggers.append(f"沪深300自高点回撤 {dd:.1f}% 进入回撤观察区")
        if t_300.get("ma200") is not None and dev200 <= -5.0:
            a_left += 10.0
            a_triggers.append(f"沪深300低于200日线 {dev200:.1f}%")
        elif t_300.get("ma200") is not None and dev200 <= 0.0:
            a_left += 5.0
        if rsi is not None and rsi <= 38.0:
            a_left += 12.0
            a_triggers.append(f"沪深300 RSI14={rsi:.1f} 进入超卖区")
        elif rsi is not None and rsi <= 48.0:
            a_left += 5.0
    # Condition prose is not a market observation. Only a dated numeric quote counts.
    basis = _sf(a_m.get("cffex_futures_basis_ann_pct"))
    if a_m.get("cffex_futures_basis_observation_date") != str(market_state.get("as_of_cst") or "")[:10]:
        basis = None
    a_left = round(_clip(a_left, 0.0, 100.0), 1)
    a_ltier, a_lbadge, a_llabel = _classify_left_tier(a_left, hard_block=False, fired_triggers=a_triggers)
    a_right_base, a_rreasons = _compute_right_trend_score(t_300)
    a_right = round(_clip(0.55 * (a_score_6 / 6.0 * 100.0) + 0.45 * a_right_base, 0.0, 100.0), 1)
    a_rtier, a_rbadge, a_rlabel = _classify_right_tier(a_right)
    a_ctier, a_clabel, a_ctone = _synthesize_combined(a_ltier, a_rtier, hard_block=False)
    a_left_budget = None if a_cap is None else 0 if a_ltier == "no_dip_knife" else min(a_cap, 35 if a_ltier in ("strong_dip", "staged_value") else 25)
    a_right_budget = None if a_cap is None else 0 if a_rtier == "right_defend" else max(0, a_cap - a_left_budget)

    # 3. HK-Stock Market Dual-Track (anchored on HSI + HSTECH + Dual ERP + AH Premium)
    t_hsi = _idx_tel("idx_hkHSI")
    hk_erp_cny = _sf(hk_m.get("erp_cny_anchor_ttm_pct"))
    hk_erp_usd = _sf(hk_m.get("erp_usd_anchor_ttm_pct"))
    hk_ah = _sf(hk_m.get("hsahp_index"))
    hk_gap200 = _sf(hk_m.get("hsi_ma200_gap_pct"))
    if hk_gap200 is None and t_hsi.get("dev_200d_basis") == "200d":
        hk_gap200 = _sf(t_hsi.get("dev_200d_pct"))
    hk_score_6 = _num_or(hk_m.get("score_num"), 2.0)
    hk_off_cap = _cap(hk_m.get("offshore_equity_cap_pct"))
    hk_sb_cap = _cap(hk_m.get("onshore_connect_cap_pct"))
    hk_triggers: list[str] = []
    hk_left = 18.0
    if hk_erp_cny is not None and hk_erp_cny >= 7.0:
        hk_left += 24.0
        hk_triggers.append(f"恒指人民币口径 ERP {hk_erp_cny:.2f}%" + (f"（美元口径 {hk_erp_usd:.2f}%）" if hk_erp_usd is not None else ""))
    if hk_gap200 is not None and hk_gap200 <= -8.0:
        hk_left += 20.0
        hk_triggers.append(f"恒指低于200日年线 {hk_gap200:.2f}%，处左侧均值回归带")
    elif hk_gap200 is not None and hk_gap200 <= -3.0:
        hk_left += 10.0
    if hk_ah is not None and hk_ah >= 133.0:
        hk_left += 14.0
        hk_triggers.append(f"AH 溢价指数 {hk_ah:.2f} 提供离岸深度折价缓冲")
    if t_hsi.get("available"):
        dd = _num_or(t_hsi.get("dd_250d_pct"), 0.0)
        rsi = t_hsi.get("rsi_14")
        if dd <= -15.0:
            hk_left += 14.0
            hk_triggers.append(f"恒指距阶段高点回撤 {dd:.1f}%")
        elif dd <= -10.0:
            hk_left += 8.0
        if rsi is not None and rsi <= 38.0:
            hk_left += 10.0
            hk_triggers.append(f"恒指 RSI14={rsi:.1f} 超卖衰竭")
    sb_day_b = _sf(hk_m.get("midday_southbound_hkd_b"))
    if sb_day_b is None:
        sb_day_b = _sf(hk_m.get("southbound_daily_hkd_b"))
    if sb_day_b is not None and sb_day_b > 0.0:
        hk_left += 6.0
        hk_triggers.append(f"南向资金转正托底（+{sb_day_b * 10.0:.2f} 亿港元）")
    hk_left = round(_clip(hk_left, 0.0, 100.0), 1)
    hk_ltier, hk_lbadge, hk_llabel = _classify_left_tier(hk_left, hard_block=False, fired_triggers=hk_triggers)
    hk_right_base, hk_rreasons = _compute_right_trend_score(t_hsi)
    hk_right = round(_clip(0.55 * (hk_score_6 / 6.0 * 100.0) + 0.45 * hk_right_base, 0.0, 100.0), 1)
    hk_rtier, hk_rbadge, hk_rlabel = _classify_right_tier(hk_right)
    hk_ctier, hk_clabel, hk_ctone = _synthesize_combined(hk_ltier, hk_rtier, hard_block=False)
    hk_left_budget = None if hk_off_cap is None else 0 if hk_ltier == "no_dip_knife" else min(hk_off_cap, 30 if hk_ltier in ("strong_dip", "staged_value") else 20)
    hk_right_budget = None if hk_off_cap is None else 0 if hk_rtier == "right_defend" else max(0, hk_off_cap - hk_left_budget)

    # 4. US-Stock Market Dual-Track (anchored on SPX + NDX + SOX + ERP + VIX + Anti-Expensive Cap!)
    t_spx = _idx_tel("idx_SPX")
    us_erp_ttm = _sf(us_m.get("erp_ttm_pct"))
    us_erp_fwd = _sf(us_m.get("erp_fwd_pct"))
    us_pe = _sf(us_m.get("pe_ttm"))
    us_10y = _sf(us_m.get("us10y_pct"))
    us_vix = _sf(gold_snap.get("vix_close"))
    us_score_6 = _num_or(us_m.get("score_num"), 1.0)
    us_cap = _cap(us_m.get("equity_cap_pct"))
    us_triggers: list[str] = []
    us_anti_traps: list[str] = []
    us_left = 20.0
    if us_erp_ttm is not None:
        if us_erp_ttm >= 2.5:
            us_left += 32.0
            us_triggers.append(f"标普500 ERP {us_erp_ttm:+.2f}% 进入高性价比区")
        elif us_erp_ttm >= 1.2:
            us_left += 18.0
            us_triggers.append(f"标普500 ERP {us_erp_ttm:+.2f}% 恢复正溢价")
        elif us_erp_ttm < 0.0:
            us_left -= 12.0
            us_anti_traps.append(f"标普500 滚动 ERP {us_erp_ttm:+.2f}%" + (f"，市盈率 {us_pe:.1f} 倍" if us_pe is not None else ""))
    if us_10y is not None and us_10y >= 4.85:
        us_left -= 8.0
        us_anti_traps.append(f"十年期美债 {us_10y:.2f}% 锁死高估值扩张空间")
    if t_spx.get("available"):
        dd = _num_or(t_spx.get("dd_250d_pct"), 0.0)
        rsi = t_spx.get("rsi_14")
        if dd <= -18.0:
            us_left += 26.0
            us_triggers.append(f"标普500回撤 {dd:.1f}% 触及左侧深坑区")
        elif dd <= -10.0:
            us_left += 14.0
            us_triggers.append(f"标普500回调 {dd:.1f}%")
        if rsi is not None and rsi <= 32.0:
            us_left += 14.0
            us_triggers.append(f"标普500 RSI14={rsi:.1f} 极度超卖")
    if us_vix is not None and us_vix >= 35.0:
        us_left += 18.0
        us_triggers.append(f"VIX 飙至 {us_vix:.1f} 出现恐慌出清")
    # Hard Anti-Expensive Cap: negative/thin TTM ERP AND shallow drawdown (<15%) AND VIX < 35 -> NO left-side broad US dip-buy!
    us_expensive_cap = None
    spx_dd = _sf(t_spx.get("dd_250d_pct")) if t_spx.get("available") else None
    if (us_erp_ttm is not None and us_erp_ttm < 0.5) and (spx_dd is None or spx_dd > -15.0) and (us_vix is None or us_vix < 35.0):
        us_expensive_cap = 32.0
        us_anti_traps.append("估值未出清且未达深坑线（标普 ERP 低于 0.5%，且未见回撤达 15% 或 VIX 达 35），禁左侧抄底高估美股")
    us_left = round(_clip(min(us_left, us_expensive_cap) if us_expensive_cap is not None else us_left, 0.0, 100.0), 1)
    us_ltier, us_lbadge, us_llabel = _classify_left_tier(us_left, hard_block=False, fired_triggers=us_triggers, anti_trap_cap=us_expensive_cap)
    us_right_base, us_rreasons = _compute_right_trend_score(t_spx, macro_bonus=-8.0 if (us_10y is not None and us_10y >= 4.9) else 0.0)
    us_right = round(_clip(0.55 * (us_score_6 / 6.0 * 100.0) + 0.45 * us_right_base, 0.0, 100.0), 1)
    us_rtier, us_rbadge, us_rlabel = _classify_right_tier(us_right)
    us_ctier, us_clabel, us_ctone = _synthesize_combined(us_ltier, us_rtier, hard_block=False)
    us_left_budget = None if us_cap is None else 0 if us_ltier == "no_dip_knife" else min(us_cap, 18 if us_ltier in ("strong_dip", "staged_value") else 10)
    us_right_budget = None if us_cap is None else 0 if us_rtier == "right_defend" else max(0, min(us_cap - us_left_budget, 15))

    # 5. Non-US Global Satellites (9 markets from global_satellites_panoramic or non_us_global_satellite)
    sat_items: list[dict[str, Any]] = []
    sat_scores_l: list[float] = []
    sat_scores_r: list[float] = []
    sat_val_map: dict[str, dict[str, Any]] = {}
    if isinstance(global_all_assets, dict):
        sat_track = global_all_assets.get("global_satellites_panoramic") or {}
        for row in (sat_track.get("indices") or ()):
            if isinstance(row, dict):
                sid = str(row.get("kline_id") or row.get("index_id") or row.get("id") or "").strip()
                scode = str(row.get("code") or "").strip()
                if sid:
                    sat_val_map[sid] = row
                if scode:
                    sat_val_map[scode] = row
    sat_catalog: list[tuple[str, str, str]] = [
        ("idx_TOPIX", "TOPIX", "日本东证指数"),
        ("idx_N225", "N225", "日经225"),
        ("idx_GDAXI", "GDAXI", "德国DAX"),
        ("idx_FCHI", "FCHI", "法国CAC40"),
        ("idx_STOXX50E", "STOXX50E", "欧洲斯托克50"),
        ("idx_FTSE", "FTSE", "英国富时100"),
        ("idx_TWII", "TWII", "台湾加权"),
        ("idx_KS11", "KS11", "韩国KOSPI"),
        ("idx_NSEI", "NSEI", "印度Nifty50"),
    ]
    for sym_id, code, name in sat_catalog:
        tel = _idx_tel(sym_id)
        sv = sat_val_map.get(sym_id) or sat_val_map.get(code) or {}
        sv_val = sv.get("valuation") if isinstance(sv.get("valuation"), dict) else {}
        mp = _sf(sv.get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf(sv_val.get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf(sv.get("base_mispricing_pct"))
        if mp is None:
            mp = _sf(sv_val.get("base_mispricing_pct"))
        trigs: list[str] = []
        ls = 38.0
        if mp is not None:
            ls += _clip(mp * 1.8, -22.0, 26.0)
            if mp >= 6.0:
                trigs.append(f"结构估值偏低({mp:+.1f}%)")
        if tel.get("available"):
            dd = _sf(tel.get("dd_250d_pct"))
            dev200 = _sf(tel.get("dev_200d_pct"))
            rsi = tel.get("rsi_14")
            if dd is not None:
                if dd <= -15.0:
                    ls += 20.0
                    trigs.append(f"距高点回撤 {dd:.1f}%")
                elif dd <= -8.0:
                    ls += 11.0
                    trigs.append(f"回调 {dd:.1f}%")
            if dev200 is not None and dev200 <= -6.0:
                ls += 10.0
                trigs.append(f"低于年线 {dev200:.1f}%")
            if rsi is not None and rsi <= 38.0:
                ls += 12.0
                trigs.append(f"RSI14={rsi:.1f}超卖")
        # India PE>24x / 164824 LOF cap
        cap_v = 44.0 if ("印度" in name or sym_id == "idx_NSEI") else None
        ls = round(_clip(min(ls, cap_v) if cap_v is not None else ls, 0.0, 100.0), 1)
        lt, lb, ll = _classify_left_tier(ls, hard_block=False, fired_triggers=trigs, anti_trap_cap=cap_v)
        rs, rrs = _compute_right_trend_score(tel)
        rt, rb, rl = _classify_right_tier(rs)
        ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
        sat_scores_l.append(ls)
        sat_scores_r.append(rs)
        sat_items.append({
            "id": sym_id,
            "market": "non_us_global",
            "code": code,
            "name": name,
            "left_score": ls,
            "left_tier": lt,
            "left_badge": lb,
            "left_triggers": trigs,
            "right_score": rs,
            "right_tier": rt,
            "right_badge": rb,
            "combined_tier": ct,
            "combined_label": cl,
            "combined_tone": ctone,
            "mispricing_pct": round(mp, 2) if mp is not None else None,
            "telemetry": tel,
        })

    nonus_left = round(max(sat_scores_l) if sat_scores_l else 45.0, 1)
    nonus_right = round(sum(sat_scores_r) / len(sat_scores_r), 1) if sat_scores_r else 48.0
    nonus_top_trigs = [f"{x['name']}({x['left_badge']})" for x in sat_items if x["left_tier"] in ("strong_dip", "staged_value")][:3]
    nonus_lt, nonus_lb, nonus_ll = _classify_left_tier(nonus_left, hard_block=False, fired_triggers=nonus_top_trigs)
    nonus_rt, nonus_rb, nonus_rl = _classify_right_tier(nonus_right)
    nonus_ct, nonus_cl, nonus_ctone = _synthesize_combined(nonus_lt, nonus_rt, hard_block=False)

    # 6. All 34 individual global indices snapshot
    all_indices: dict[str, dict[str, Any]] = {}
    for mkey, mobj in (("a_share", a_m), ("hk_stock", hk_m), ("us_stock", us_m)):
        for entry in (mobj.get("index_matrix") or ()):
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            sid = str(entry["id"])
            tel = _idx_tel(sid)
            if sid in ("idx_VIX", "idx_HSAHP"):
                continue
            ls = 38.0
            trigs = []
            if mkey == "a_share" and a_erp is not None and a_erp >= 5.5:
                ls += 20.0
                trigs.append(f"A股ERP {a_erp:.2f}%低估托底")
            elif mkey == "hk_stock" and hk_erp_cny is not None and hk_erp_cny >= 7.0:
                ls += 22.0
                trigs.append(f"港股CNY ERP {hk_erp_cny:.2f}%折价")
            elif mkey == "us_stock" and us_erp_ttm is not None and us_erp_ttm < 0.0:
                ls -= 15.0
            if tel.get("available"):
                dd = _sf(tel.get("dd_250d_pct"))
                dev200 = _sf(tel.get("dev_200d_pct"))
                rsi = tel.get("rsi_14")
                if dd is not None:
                    if dd <= -15.0:
                        ls += 22.0
                        trigs.append(f"回撤{dd:.1f}%")
                    elif dd <= -8.0:
                        ls += 11.0
                        trigs.append(f"回调{dd:.1f}%")
                if dev200 is not None and dev200 <= -6.0:
                    ls += 10.0
                    trigs.append(f"低于年线{dev200:.1f}%")
                if rsi is not None and rsi <= 36.0:
                    ls += 14.0
                    trigs.append(f"RSI14={rsi:.1f}")
            cap_i = us_expensive_cap if mkey == "us_stock" else None
            ls = round(_clip(min(ls, cap_i) if cap_i is not None else ls, 0.0, 100.0), 1)
            lt, lb, ll = _classify_left_tier(ls, hard_block=False, fired_triggers=trigs, anti_trap_cap=cap_i)
            rs, rrs = _compute_right_trend_score(tel)
            rt, rb, rl = _classify_right_tier(rs)
            ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
            all_indices[sid] = {
                "id": sid,
                "market": mkey,
                "code": entry.get("code"),
                "name": entry.get("name"),
                "left_score": ls,
                "left_tier": lt,
                "left_badge": lb,
                "left_triggers": trigs,
                "right_score": rs,
                "right_tier": rt,
                "right_badge": rb,
                "combined_tier": ct,
                "combined_label": cl,
                "combined_tone": ctone,
                "telemetry": tel,
            }
    for s in sat_items:
        all_indices[s["id"]] = s

    # Symmetric 3-tier Deep-Pit Ladders across ALL core markets (100% SSOT-derived, zero hardcoded levels!)
    a_dd = _sf(t_300.get("dd_250d_pct"))
    a_ma200 = _sf(t_300.get("ma200"))
    a_ma200_txt = f"200日线（{a_ma200:,.0f}）" if a_ma200 is not None else "200日均线"
    a_st1_active = bool(a_erp is not None and a_erp >= 5.5 and a_ma200 is not None
                        and t_300.get("latest_close") is not None and t_300["latest_close"] < a_ma200)
    a_st2_active = bool((a_dd is not None and a_dd <= -22.0) or (a_erp is not None and a_erp >= 6.8))
    a_ladder = [
        {"stage": "估值复评", "trigger": f"沪深300 ERP ≥ 5.5% 且低于 {a_ma200_txt}", "active": a_st1_active},
        {"stage": "深度回撤复评", "trigger": "距阶段高点回撤 ≤ -22% 或 ERP ≥ 6.8%", "active": a_st2_active},
        {"stage": "趋势复评", "trigger": f"沪深300 连续 3 日收在 {a_ma200_txt} 上方且每日成交量超过此前 20 日均量，期指年化贴水不超过 10%",
         "active": basis is not None and abs(basis) <= 10 and _above_with_volume("idx_sh000300", 3)},
    ]
    hsi_dd = _sf(t_hsi.get("dd_250d_pct"))
    hsi_ma200 = _sf(t_hsi.get("ma200"))
    hsi_ma200_txt = f"200日线（{hsi_ma200:,.0f}）" if hsi_ma200 is not None else "200日年线"
    hk_st1_active = bool(hk_erp_cny is not None and hk_erp_cny >= 7.5 and hk_gap200 is not None and hk_gap200 <= -5.0)
    brake = (market_state.get("cross_market_linkages") or {}).get("crisis_correlation_brake") or {}
    balance = _sf(brake.get("hkma_agg_bal_hkd_100m"))
    short_sell = _sf(hk_m.get("short_sell_ratio_pct"))
    hk_st2_active = (balance is not None and balance >= 400 and (
        (hsi_dd is not None and hsi_dd <= -20.0) or (hk_erp_cny is not None and hk_erp_cny >= 8.5)
    ))
    hk_ladder = [
        {"stage": "估值复评", "trigger": "恒指人民币 ERP ≥ 7.5% 且低于 200 日线至少 5%", "active": hk_st1_active},
        {"stage": "深度回撤复评", "trigger": "金管局总结余 ≥ 400 亿港元，且恒指阶段回撤 ≤ -20% 或人民币 ERP ≥ 8.5% 两者至少满足一项", "active": hk_st2_active},
        {"stage": "趋势复评", "trigger": f"恒指收在 {hsi_ma200_txt} 上方，成交量超过此前 20 日均量且沽空占比低于 18%",
         "active": short_sell is not None and short_sell < 18 and _above_with_volume("idx_hkHSI", 1)},
    ]
    spx_ma200 = _sf(t_spx.get("ma200"))
    spx_ma200_txt = f"200日线（{spx_ma200:,.0f}）" if spx_ma200 is not None else "200日年线"
    us_st1_active = bool((us_erp_ttm is not None and us_erp_ttm >= 1.5) or (spx_dd is not None and spx_dd <= -12.0))
    us_st2_active = bool((spx_dd is not None and spx_dd <= -18.0) and (us_vix is not None and us_vix >= 35.0))
    us_ladder = [
        {"stage": "估值复评", "trigger": "标普500 回撤 ≤ -12% 或滚动 ERP ≥ +1.5%", "active": us_st1_active},
        {"stage": "深度回撤复评", "trigger": "标普500 距阶段高点回撤 ≤ -18% 且 VIX ≥ 35", "active": us_st2_active},
        {"stage": "趋势复评", "trigger": f"标普500 连续 3 日收在 {spx_ma200_txt} 上方且每日成交量超过此前 20 日均量，十年期美债收益率低于 4.70%",
         "active": us_10y is not None and us_10y < 4.70 and _above_with_volume("idx_SPX", 3)},
    ]
    us_action_zh = f"美股权益上限 {_limit_text(us_cap)}。估值与趋势分数仅供复评，科技新仓限制单独核验。"
    gold_mode = str(gold_lr.get("mode") or "full_red_halt")
    gold_l_badge = (
        "⛔ 禁抄底" if gold_lr["left_tier"] == "no_dip_knife"
        else ("🎯 左侧底仓开放" if gold_lr["left_tier"] == "strong_dip"
              else ("🧭 左侧分批" if gold_lr["left_buy_allowed"] else "⏳ 左侧等待"))
    )
    gold_comb_tier = (
        "dual_resonance" if gold_mode == "dual_open"
        else ("left_dip_window" if gold_mode == "left_base_only"
              else ("right_trend_only" if gold_mode == "right_probe_only" else "dual_red_lock"))
    )
    gold_comb_tone = (
        "ok" if gold_mode == "dual_open"
        else ("left" if gold_mode == "left_base_only"
              else ("right" if gold_mode == "right_probe_only" else "danger"))
    )

    core_markets = {
        "a_share": {
            "market": "a_share",
            "name": "A 股",
            "left_score": a_left,
            "left_tier": a_ltier,
            "left_badge": a_lbadge,
            "left_label": a_llabel,
            "left_triggers": a_triggers,
            "left_budget_pct": a_left_budget,
            "right_score": a_right,
            "right_tier": a_rtier,
            "right_badge": a_rbadge,
            "right_label": a_rlabel,
            "right_triggers": a_rreasons,
            "right_budget_pct": a_right_budget,
            "total_cap_pct": a_cap,
            "combined_tier": a_ctier,
            "combined_label": a_clabel,
            "combined_tone": a_ctone,
            "action_zh": f"股票与转债合计上限 {_limit_text(a_cap)}。已有持仓占用额度，双轨分数不增加上限。",
            "deep_pit_ladder": a_ladder,
            "telemetry": t_300,
        },
        "hk_stock": {
            "market": "hk_stock",
            "name": "港股",
            "left_score": hk_left,
            "left_tier": hk_ltier,
            "left_badge": hk_lbadge,
            "left_label": hk_llabel,
            "left_triggers": hk_triggers,
            "left_budget_pct": hk_left_budget,
            "onshore_connect_cap_pct": hk_sb_cap,
            "right_score": hk_right,
            "right_tier": hk_rtier,
            "right_badge": hk_rbadge,
            "right_label": hk_rlabel,
            "right_triggers": hk_rreasons,
            "right_budget_pct": hk_right_budget,
            "total_cap_pct": hk_off_cap,
            "combined_tier": hk_ctier,
            "combined_label": hk_clabel,
            "combined_tone": hk_ctone,
            "action_zh": f"离岸账户上限 {_limit_text(hk_off_cap)}，港股通上限 {_limit_text(hk_sb_cap)}。两者不能相加。",
            "deep_pit_ladder": hk_ladder,
            "telemetry": t_hsi,
        },
        "us_stock": {
            "market": "us_stock",
            "name": "美股",
            "left_score": us_left,
            "left_tier": us_ltier,
            "left_badge": us_lbadge,
            "left_label": us_llabel,
            "left_triggers": us_triggers,
            "anti_trap_flags": us_anti_traps,
            "left_budget_pct": us_left_budget,
            "right_score": us_right,
            "right_tier": us_rtier,
            "right_badge": us_rbadge,
            "right_label": us_rlabel,
            "right_triggers": us_rreasons,
            "right_budget_pct": us_right_budget,
            "total_cap_pct": us_cap,
            "combined_tier": us_ctier,
            "combined_label": us_clabel,
            "combined_tone": us_ctone,
            "action_zh": us_action_zh,
            "deep_pit_ladder": us_ladder,
            "telemetry": t_spx,
        },
        "gold": {
            "market": "gold",
            "name": "黄金",
            "left_score": gold_lr["left_score"],
            "left_tier": gold_lr["left_tier"],
            "left_badge": gold_l_badge,
            "left_label": gold_lr["left_label"],
            "left_triggers": [f"{t['label']}：{t['reading']}" for t in gold_lr["left_triggers"] if t["fired"]],
            "left_trigger_details": gold_lr["left_triggers"],
            "left_budget_pct": gold_lr["left_buy_cap_pct"],
            "right_score": gold_lr["right_score"],
            "right_tier": gold_lr["right_tier"],
            "right_badge": "🚀 右侧主攻" if gold_lr["right_tier"] == "right_go" else ("🟡 右侧试探" if gold_lr["right_tier"] == "right_probe" else "🛡️ 右侧锁0%"),
            "right_label": gold_lr["right_label"],
            "right_triggers": [f"4关进度 {gold_snap.get('tier1_passed', 0)}/{gold_snap.get('tier1_total', 4)}"],
            "right_budget_pct": gold_lr["right_buy_cap_pct"],
            "total_cap_pct": round(gold_lr["left_buy_cap_pct"] + gold_lr["right_buy_cap_pct"], 2),
            "mode": gold_mode,
            "hard_halted": gold_lr["hard_halted"],
            "miners_right_locked": gold_lr["miners_right_locked"],
            "combined_tier": gold_comb_tier,
            "combined_label": gold_lr["combined_label"],
            "combined_tone": gold_comb_tone,
            "action_zh": gold_lr["combined_action"],
            "deep_pit_ladder": gold_lr["deep_pit_ladder"],
            "telemetry": gold_lr["telemetry"],
            "authorization": gold_auth,
        },
        "non_us_global": {
            "market": "non_us_global",
            "name": "非美全球卫星（9市）",
            "left_score": nonus_left,
            "left_tier": nonus_lt,
            "left_badge": nonus_lb,
            "left_label": nonus_ll,
            "left_triggers": nonus_top_trigs,
            "left_budget_pct": None,
            "right_score": nonus_right,
            "right_tier": nonus_rt,
            "right_badge": nonus_rb,
            "right_label": nonus_rl,
            "right_triggers": [],
            "right_budget_pct": None,
            "total_cap_pct": _cap(non_us.get("equity_cap_pct")),
            "combined_tier": nonus_ct,
            "combined_label": nonus_cl,
            "combined_tone": nonus_ctone,
            "action_zh": "比较各地市场估值与动量，场内溢价和停牌状态另核。",
            "satellites": sat_items,
        },
    }
    for market, row in core_markets.items():
        if market != "gold":
            row.update(action_authorized=False, rule_source="valuation_trend_observation")
            for step in row.get("deep_pit_ladder", ()):
                step["action"] = "仅复评，不自动增加额度。"
        mkt_idx_items = [x for x in all_indices.values() if x.get("market") == market]
        mkt_breadth = compute_market_breadth(mkt_idx_items) if mkt_idx_items else None
        if market == "gold":
            gold_new_buy = bool(
                not gold_lr.get("hard_halted")
                and (gold_lr.get("left_buy_allowed") or gold_lr.get("right_buy_allowed"))
            )
            gold_scope = str(gold_lr.get("left_eligible_scope") or "none")
            gold_dna = (
                ["黄金双轨硬熔断锁 0%"] if gold_lr.get("hard_halted")
                else (["右侧红灯锁：金矿股与杠杆禁追高，仅限低费实物金 ETF 518660/518850"] if gold_lr.get("miners_right_locked") else [])
            )
            _attach_research_and_action_envelopes(
                row,
                new_buy_allowed=gold_new_buy,
                eligibility_scope=gold_scope,
                do_not_act_conditions=gold_dna,
                breadth=mkt_breadth,
            )
        else:
            _attach_research_and_action_envelopes(
                row,
                new_buy_allowed=False,
                eligibility_scope="observation_only",
                do_not_act_conditions=["研究观察打分不构成自动加仓授权，仓位上限须单独核验"],
                breadth=mkt_breadth,
            )
    for idx_row in all_indices.values():
        idx_row["action_authorized"] = False
        _attach_research_and_action_envelopes(
            idx_row,
            new_buy_allowed=False,
            eligibility_scope="observation_only",
        )
    return {
        "core_markets": core_markets,
        "indices": all_indices,
        "gold_authorization": gold_auth,
    }


def _evaluate_sectors_dual_track(
    *,
    repo: Path,
    cutoff_date: str,
    global_all_assets: dict[str, Any] | None,
    etf_hist: dict[str, tuple[list[str], list[float], list[float]]] | None = None,
    stock_hist: dict[str, tuple[list[str], list[float], list[float]]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate all 54 industry sectors (Shenwan 31 + Hang Seng 12 + US GICS 11) with real telemetry."""
    sw_hist = _load_shenwan_sector_history(repo, cutoff_date)
    ga = global_all_assets or {}
    eh = etf_hist or {}
    sh_map = stock_hist or {}

    # Build equal-weighted constituent daily close composites for HK sectors from hk_panoramic + stock_hist
    hk_sec_codes: dict[str, list[str]] = {}
    for st in ((ga.get("hk_panoramic") or {}).get("stocks") or ()):
        if isinstance(st, dict):
            sn = str(st.get("sector_zh") or st.get("sector") or "").strip()
            cd_raw = str(st.get("code") or st.get("ticker") or "").strip()
            if sn and cd_raw:
                cd_norm = tax_rules.normalize_hk_code(cd_raw) or cd_raw
                for cand in (f"hk-stock:{cd_norm}", f"hk-stock:{cd_raw}"):
                    if cand in sh_map and cand not in hk_sec_codes.get(sn, ()):
                        hk_sec_codes.setdefault(sn, []).append(cand)
                        break

    def _build_hk_sector_series(sec_name: str, row_obj: dict[str, Any]) -> list[float]:
        keys = list(hk_sec_codes.get(sec_name) or ())
        extra_codes: list[str] = list(row_obj.get("constituents") or ())
        pe_weights = row_obj.get("constituent_pe_weights_pct")
        if isinstance(pe_weights, dict):
            extra_codes.extend(str(k) for k in pe_weights.keys())
        for c in extra_codes:
            c_str = str(c).strip()
            if not c_str:
                continue
            bare = c_str.split(":", 1)[1] if c_str.startswith("hk-stock:") else c_str
            c_norm = tax_rules.normalize_hk_code(bare) or bare
            for ck in (f"hk-stock:{c_norm}", f"hk-stock:{bare}"):
                if ck in sh_map:
                    if ck not in keys:
                        keys.append(ck)
                    break
        date_rets: dict[str, list[float]] = {}
        for ck in keys:
            ds, cs, _, _, _ = _unpack_hist_tuple(sh_map.get(ck))
            if len(cs) < 20:
                continue
            for i in range(1, len(cs)):
                if cs[i - 1] > 0.0:
                    date_rets.setdefault(ds[i], []).append(cs[i] / cs[i - 1] - 1.0)
        if not date_rets:
            return []
        lvl = 100.0
        series_out = [lvl]
        for d in sorted(date_rets.keys()):
            rs = date_rets[d]
            lvl *= (1.0 + sum(rs) / len(rs))
            series_out.append(lvl)
        return series_out

    results: list[dict[str, Any]] = []

    def _iter_sector_rows(pan_key: str, list_key: str, market_code: str, market_label: str) -> list[dict[str, Any]]:
        tr = ga.get(pan_key) or {}
        raw = tr.get(list_key) or []
        rows = []
        if isinstance(raw, list):
            for v in raw:
                if isinstance(v, dict):
                    rows.append({**v, "_mkt": market_code, "_mkt_lbl": market_label})
        elif isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict):
                    rows.append({"name": v.get("name") or k, **v, "_mkt": market_code, "_mkt_lbl": market_label})
        return rows

    all_sec_rows = (
        _iter_sector_rows("ashare_panoramic", "sectors_31", "a-share", "A股·申万")
        + _iter_sector_rows("hk_panoramic", "sectors", "hk-stock", "港股·恒生")
        + _iter_sector_rows("us_panoramic", "sectors", "us-stock", "美股·GICS")
    )
    if not all_sec_rows and sw_hist:
        for sname in sorted(sw_hist.keys()):
            all_sec_rows.append({"name": sname, "_mkt": "a-share", "_mkt_lbl": "A股·申万"})

    for row in all_sec_rows:
        mkt = row["_mkt"]
        name = str(row.get("sector_zh") or row.get("sector") or row.get("name") or "")
        mp = _sf(row.get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf(row.get("base_mispricing_pct"))
        pe = (
            _sf(row.get("pe_ttm"))
            or _sf(row.get("shrunk_sector_multiple"))
            or _sf(row.get("constituent_median_multiple"))
            or _sf(row.get("pe"))
            or _sf(row.get("median_pe"))
        )
        pb = _sf(row.get("pb"))
        dp = _sf(row.get("dy_sb_aftertax_pct"))
        if dp is None:
            dp = _sf(row.get("dy_gross_pct"))
        if dp is None:
            dp = _sf(row.get("dividend_yield_pct"))
        if dp is None:
            dp = _sf(row.get("dp"))
        erp_sec = _sf(row.get("erp_cny_pct"))
        if erp_sec is None:
            erp_sec = _sf(row.get("erp_vs_us10y_pct"))
        if erp_sec is None:
            erp_sec = _sf(row.get("erp_usd_pct"))
        if erp_sec is None:
            erp_sec = _sf(row.get("erp_pct"))
        px_pctile = _sf(row.get("price_pctile_406d"))
        if px_pctile is None:
            px_pctile = _sf(row.get("px_pctile_150d"))
        if px_pctile is None:
            px_pctile = _sf(row.get("price_pctile_150d"))

        trigs: list[str] = []
        anti_traps: list[str] = []
        ls = 32.0
        tel: dict[str, Any] = {"bars": 0, "available": False}
        crowd_pct = None

        if mkt == "a-share" and name in sw_hist:
            sh = sw_hist[name]
            tel = _compute_price_telemetry(sh["closes"])
            pe_pct = _pit_pctile(sh["pes"])
            pb_pct = _pit_pctile(sh["pbs"])
            crowd_pct = _pit_pctile(sh["shares"])
            dp_cur = sh["dps"][-1] if sh["dps"] else dp
            if pe_pct is not None and pe_pct <= 28.0:
                ls += 18.0
                trigs.append(f"PE分位低({pe_pct:.0f}%)")
            elif pb_pct is not None and pb_pct <= 28.0:
                ls += 16.0
                trigs.append(f"PB分位低({pb_pct:.0f}%)")
            if dp_cur is not None and dp_cur >= 3.0:
                ls += 14.0
                trigs.append(f"行业股息率{dp_cur:.2f}%托底")
            if crowd_pct is not None:
                if crowd_pct <= 25.0:
                    ls += 12.0
                    trigs.append(f"成交占比出清({crowd_pct:.0f}%低分位)")
                elif crowd_pct >= 88.0:
                    ls -= 14.0
                    anti_traps.append(f"成交拥挤度过高({crowd_pct:.0f}%分位)")
        else:
            if mkt == "us-stock":
                spdr = str(row.get("spdr_etf") or "").strip().upper()
                if spdr and spdr in eh:
                    _, sp_cs, sp_vs, sp_hs, sp_ls = _unpack_hist_tuple(eh[spdr])
                    tel = _compute_price_telemetry(sp_cs, sp_vs, highs=sp_hs, lows=sp_ls)
            elif mkt == "hk-stock":
                hk_cs = _build_hk_sector_series(name, row)
                if len(hk_cs) >= 20:
                    tel = _compute_price_telemetry(hk_cs)
            if px_pctile is not None and px_pctile <= 22.0:
                ls += 18.0
                trigs.append(f"阶段价格分位极低({px_pctile:.1f}%)")
            elif px_pctile is not None and px_pctile <= 35.0:
                ls += 10.0
                trigs.append(f"阶段价格偏低({px_pctile:.1f}%)")
            if dp is not None and dp >= 4.0:
                ls += 14.0
                trigs.append(f"股息率{dp:.2f}%托底")
            if erp_sec is not None and erp_sec >= 6.5:
                ls += 12.0
                trigs.append(f"行业ERP {erp_sec:.2f}%安全边际高")

        if mp is not None:
            # For high-ERP HK sectors (e.g., HK financials ERP >= 8%), clamp macro liquidity drag
            # so deep intrinsic value is not erased by offshore rate headwinds.
            mp_lo = -10.0 if (mkt == "hk-stock" and erp_sec is not None and erp_sec >= 8.0) else -22.0
            ls += _clip(mp * 1.4, mp_lo, 26.0)
            if mp >= 8.0:
                trigs.append(f"行业结构低估({mp:+.1f}%)")
            elif mp <= -8.0:
                anti_traps.append(f"行业结构偏贵({mp:+.1f}%)")

        if tel.get("available"):
            dd = _num_or(tel.get("dd_250d_pct"), 0.0)
            rsi = tel.get("rsi_14")
            z60 = tel.get("z_60d")
            if dd <= -15.0:
                ls += 16.0
                trigs.append(f"回撤{dd:.1f}%")
            elif dd <= -9.0:
                ls += 8.0
                trigs.append(f"回调{dd:.1f}%")
            if rsi is not None and rsi <= 36.0:
                ls += 12.0
                trigs.append(f"RSI14={rsi:.1f}超卖")
            if z60 is not None and z60 <= -1.4:
                ls += 8.0
                trigs.append(f"60日Z={z60:+.2f}")

        # Anti-trap caps on sectors (incl. US pseudo-defensive XLP & non-essential consumer XLY!)
        cap_s = None
        if mkt == "us-stock" and ("科技" in name or "信息技术" in name or "半导体" in name or "可选消费" in name or "非必需消费" in name):
            if mp is not None and mp < 0.0:
                cap_s = 38.0
                anti_traps.append("高利率窗口美股高估值成长板块暂禁左侧抄底")
        if mkt == "us-stock" and (
            row.get("pseudo_defensive_warning") is True
            or ("必需消费" in name and pe is not None and pe > 22.0)
        ):
            cap_s = min(cap_s, 36.0) if cap_s is not None else 36.0
            anti_traps.append(f"伪防御估值偏贵(PE {pe:.1f}x > 22x，防高利率杀估值)" if pe is not None else "伪防御高估警示")
        if ("航运" in name or "煤炭" in name or "钢铁" in name) and (mp is None or mp < 0.0):
            cap_s = min(cap_s, 66.0) if cap_s is not None else 66.0
            anti_traps.append("强周期行业估值锚未转正，防低PB周期陷阱")

        ls = round(_clip(min(ls, cap_s) if cap_s is not None else ls, 0.0, 100.0), 1)
        lt, lb, ll = _classify_left_tier(ls, hard_block=False, fired_triggers=trigs, anti_trap_cap=cap_s)
        if tel.get("available"):
            rs, rrs = _compute_right_trend_score(tel)
            rt, rb, rl = _classify_right_tier(rs)
        else:
            # Fallback to sector row's own verified 5d/20d returns & 406d percentile (e.g. HK 综合企业)
            r5 = _sf(row.get("ret_5d_pct"))
            r20 = _sf(row.get("ret_20d_pct"))
            if r5 is not None or r20 is not None:
                rs = 48.0
                rrs = []
                if r20 is not None:
                    rs += _clip(r20 * 1.5, -18.0, 20.0)
                    rrs.append(f"20日涨跌 {r20:+.1f}%")
                if r5 is not None:
                    rs += _clip(r5 * 1.8, -10.0, 12.0)
                if px_pctile is not None and px_pctile >= 65.0:
                    rs += 6.0
                rs = round(_clip(rs, 0.0, 100.0), 1)
                rt, rb, rl = _classify_right_tier(rs)
            else:
                rs, rrs = None, []
                rt, rb, rl = "right_defend", "⏳ 右侧待核", "⏳ 缺行业成分行情 · 右侧待核"
        if lt == "no_dip_knife" and rt == "right_go" and (crowd_pct is not None and crowd_pct >= 85.0):
            rb = "⚠️ 拥挤趋势"
            rl = "⚠️ 高拥挤趋势 · 禁追高"
        ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
        if lt == "no_dip_knife" and rt == "right_go" and (crowd_pct is not None and crowd_pct >= 85.0):
            cl = "⚠️ 高拥挤趋势 · 禁左侧抄底与追高"
            ctone = "warn"
        results.append({
            "market": mkt,
            "market_label": row["_mkt_lbl"],
            "name": name,
            "left_score": ls,
            "left_tier": lt,
            "left_badge": lb,
            "left_label": ll,
            "left_triggers": trigs,
            "anti_trap_flags": anti_traps,
            "right_score": rs,
            "right_tier": rt,
            "right_badge": rb,
            "right_label": rl,
            "right_triggers": rrs,
            "combined_tier": ct,
            "combined_label": cl,
            "combined_tone": ctone,
            "mispricing_pct": round(mp, 2) if mp is not None else None,
            "crowding_pctile": crowd_pct,
            "telemetry": tel,
        })

    results.sort(
        key=lambda x: (
            x.get("left_score") is None,
            -(float(x["left_score"]) if x.get("left_score") is not None else 0.0),
            x.get("right_score") is None,
            -(float(x["right_score"]) if x.get("right_score") is not None else 0.0),
            str(x.get("name") or ""),
        )
    )
    return results


def _evaluate_stocks_dual_track(
    *,
    repo: Path,
    cutoff_date: str,
    stock_hist: dict[str, tuple[list[str], list[float], list[float]]],
    stock_fundamentals: dict[str, Any],
    deep_dossiers: dict[str, Any],
    global_all_assets: dict[str, Any] | None,
    gold_auth: dict[str, Any],
    us_10y_pct: float | None,
    us_tech_new_cap_pct: float | None,
) -> dict[str, dict[str, Any]]:
    """Evaluate all 231 individual stocks with strict anti-knife / anti-trap Layer-0 + Left x Right."""
    raw_sf = stock_fundamentals.get("stocks") or []
    sf_stocks: dict[str, dict[str, Any]] = {}
    if isinstance(raw_sf, dict):
        sf_stocks = {str(k): v for k, v in raw_sf.items() if isinstance(v, dict)}
    elif isinstance(raw_sf, list):
        for item in raw_sf:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("canonical_id") or "").strip()
            if not cid and item.get("market") and item.get("code"):
                cid = f"{item['market']}:{item['code']}"
            if cid:
                sf_stocks[cid] = item
    dossiers = deep_dossiers.get("dossiers") or {}
    gold_miners_locked = bool(gold_auth.get("miners_right_locked", True))

    # Load PIT quarterly financial evidence (38 verified filings)
    efe_status_by_key: dict[str, str] = {}
    efe_release_by_key: dict[str, dict[str, Any]] = {}
    efe_p = repo / "equity/state/equity_financial_evidence.json"
    if efe_p.is_file():
        efe = json.loads(efe_p.read_text(encoding="utf-8"))
        for rel in (efe.get("releases") or ()):
            if not isinstance(rel, dict) or not rel.get("security"):
                continue
            published = str((rel.get("source") or {}).get("published_on") or rel.get("published_on") or "")[:10]
            if published and published <= cutoff_date:
                sec_key = str(rel["security"])
                efe_status_by_key[sec_key] = str(rel.get("status") or "")
                efe_release_by_key[sec_key] = rel

    # Gather panoramic causal stock evaluations across A/HK/US
    causal_by_key: dict[str, dict[str, Any]] = {}
    ga = global_all_assets or {}
    for pan_key, list_key, mkt in (
        ("ashare_panoramic", "a_share_stocks_76", "a-share"),
        ("hk_panoramic", "stocks", "hk-stock"),
        ("us_panoramic", "stocks", "us-stock"),
    ):
        tr = ga.get(pan_key) or {}
        raw = tr.get(list_key) or []
        seq = raw if isinstance(raw, list) else (list(raw.values()) if isinstance(raw, dict) else [])
        for v in seq:
            if not isinstance(v, dict):
                continue
            code = str(v.get("code") or "").strip()
            if not code:
                continue
            code = tax_rules.normalize_hk_code(code) if mkt == "hk-stock" else code.upper()
            causal_by_key[f"{mkt}:{code}"] = v

    # Merge HK verified PB & DY from offline provider where stock_fundamentals lacks them
    hk_prov_map: dict[str, dict[str, Any]] = {}
    try:
        if __package__ and __package__.startswith("scripts."):
            from scripts.providers import hk_fundamentals as hk_fp
        else:
            from providers import hk_fundamentals as hk_fp
        hk_loaded = hk_fp.load_hk_fundamentals_offline(repo)
        hk_prov_map = (hk_loaded.get("stocks") or {}) if isinstance(hk_loaded, dict) else {}
    except Exception:
        hk_prov_map = {}

    out: dict[str, dict[str, Any]] = {}
    all_keys = sorted(set(sf_stocks.keys()) | set(dossiers.keys()))

    for ckey in all_keys:
        if ":" not in ckey:
            continue
        mkt, code = ckey.split(":", 1)
        sf = sf_stocks.get(ckey) or {}
        dos = dossiers.get(ckey) or {}
        cs_eval = causal_by_key.get(ckey) or {}
        hk_extra = hk_prov_map.get(code) or hk_prov_map.get(ckey) or {}

        name = str(sf.get("name") or dos.get("name") or code)
        paradigm = str(sf.get("valuation_paradigm") or sf.get("paradigm") or "")
        val_block = sf.get("valuation_summary") if isinstance(sf.get("valuation_summary"), dict) else (
            sf.get("valuation") if isinstance(sf.get("valuation"), dict) else {}
        )
        comp_z = _sf(val_block.get("composite_z"))
        val_z = _sf(val_block.get("valuation_z"))
        qual_z = _sf(val_block.get("quality_z"))
        safe_z = _sf(val_block.get("safety_z"))
        action_sig = str(val_block.get("action_signal") or "")
        triggered_guards = guardrail_names(val_block)
        if action_sig == "cyclical_peak_caution" and "cyclical_peak_roe_trap_guard" not in triggered_guards:
            triggered_guards.append("cyclical_peak_roe_trap_guard")
        if action_sig == "loss_making_caution" and "loss_making_or_extreme_multiple_guard" not in triggered_guards:
            triggered_guards.append("loss_making_or_extreme_multiple_guard")
        if action_sig == "accounting_guardrail_caution" and "accounting_guardrail_caution" not in triggered_guards:
            triggered_guards.append("accounting_guardrail_caution")
        if (sf.get("extra_verified_metrics") or {}).get("is_loss_making_annual") or (sf.get("extra_verified_metrics") or {}).get("is_loss_making_ttm"):
            if "loss_making_or_extreme_multiple_guard" not in triggered_guards:
                triggered_guards.append("loss_making_or_extreme_multiple_guard")

        pe = _sf(sf.get("pe_ttm"))
        if pe is None and not sf:
            pe = _sf(hk_extra.get("pe_effective"))
        pb = _sf(sf.get("pb")) or _sf(hk_extra.get("pb_est"))
        dy_gross = _sf(hk_extra.get("dy_gross_pct"))
        # Keep zero as an observation. Old free-text yields have no usable price date.
        dy = _sf(sf.get("dividend_yield_pct"))
        if (sf.get("field_sources") or {}).get("dividend_yield_pct") == "dossier":
            dy = None
        if dy is None and not sf:
            dy = dy_gross
        rf = _sf((stock_fundamentals.get("sovereign_10y_refs_pct") or {}).get(mkt))
        if mkt == "hk-stock" and (stock_fundamentals.get("sovereign_10y_basis") or {}).get(mkt) != "observed":
            rf = None
        mp = _sf(cs_eval.get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf(cs_eval.get("base_mispricing_pct"))

        dates, closes, vols, highs, lows = _unpack_hist_tuple(stock_hist.get(ckey))
        tel = _compute_price_telemetry(closes, vols, highs=highs, lows=lows)

        # ---- Layer 0: Hard Compliance & Anti-Knife / Anti-Trap Kill-Switch ----
        hard_block = False
        hard_reason = ""
        anti_traps: list[str] = []

        if code in CRYPTO_BANNED_STOCKS:
            hard_block = True
            hard_reason = "银发〔2026〕42号涉币禁配0%"
            anti_traps.append(hard_reason)
        elif code in DELISTED_BLOCKED_CODES:
            hard_block = True
            hard_reason = "已退市标的严禁交易"
            anti_traps.append(hard_reason)
        elif code in DISTRESSED_EQUITY_CODES:
            hard_block = True
            hard_reason = "高信用违约压力/债务风险"
            anti_traps.append(hard_reason)

        # Editorial history alone does not establish an upcoming filing deadline.
        dos_risk_txt = " ".join(
            str(dos.get(f) or "") for f in ("catalysts", "bear_case", "action_etf", "financials")
        )
        if not hard_block:
            m_bomb = _BINARY_EVENT_ISSUER_BOMB_RE.search(dos_risk_txt)
            m_us_f = _BINARY_EVENT_US_FILING_RE.search(dos_risk_txt)
            if m_bomb and not (
                code != "NVDA"
                and m_bomb.group(0) == "负面信用观察"
                and "英伟达" in dos_risk_txt[max(0, m_bomb.start() - 18) : m_bomb.start()]
            ):
                hard_block = True
                hard_reason = "财报、信用或监管风险尚待核实"
                anti_traps.append(hard_reason)
            elif m_us_f:
                is_third_party_nvda = (
                    code != "NVDA"
                    and "英伟达" in dos_risk_txt[max(0, m_us_f.start() - 24) : m_us_f.end() + 12]
                )
                if mkt == "us-stock" and not is_third_party_nvda:
                    hard_block = True
                    hard_reason = "历史档案含申报风险，当前状态待核"
                    anti_traps.append(hard_reason)
                else:
                    anti_traps.append("历史档案提及关联企业申报风险，当前进展待核")

        # Structured dated financial health checks (strictly PIT <= cutoff_date, alongside text checks)
        struct_health = evaluate_structured_financial_health(
            sf,
            efe_release_by_key.get(ckey),
            cutoff_date=cutoff_date,
            paradigm=paradigm,
        )
        if struct_health["hard_block"] and not hard_block:
            hard_block = True
            hard_reason = struct_health["hard_flags"][0]
        for hf in struct_health["hard_flags"]:
            if hf not in anti_traps:
                anti_traps.append(hf)
        for wf in struct_health["warn_flags"]:
            if wf not in anti_traps:
                anti_traps.append(wf)

        # 20d average turnover liquidity trap gate (A-share kline volume is in 100-share lots)
        liq_gate = evaluate_liquidity_trap_gate(
            closes,
            vols,
            market=mkt,
            volume_multiplier=100.0 if mkt == "a-share" else 1.0,
            explicit_avg_turnover_20d=_sf(sf.get("avg_turnover_20d")),
        )
        if liq_gate["liquidity_trap"] and liq_gate["reason"]:
            anti_traps.append(liq_gate["reason"])

        # Hard accounting traps from valuation/engine.py
        # Distinguish genuine loss-making (pe <= 0 or eps <= 0) from profitable high-multiple growth (pe > 100):
        # profitable high-PE names receive an anti-trap cap + explicit risk warning instead of blind 0-score hard_block
        # unless accompanied by loss-making / negative-FCF / compliance red flags.
        extra_m = sf.get("extra_verified_metrics") if isinstance(sf.get("extra_verified_metrics"), dict) else {}
        eps_val = _sf(sf.get("eps_ttm"))
        if eps_val is None:
            eps_val = _sf(sf.get("eps"))
        is_loss_making = bool(
            extra_m.get("is_loss_making_annual")
            or extra_m.get("is_loss_making_ttm")
            or (pe is not None and pe <= 0.0)
            or (eps_val is not None and eps_val <= 0.0)
            or ("loss_making_or_extreme_multiple_guard" in triggered_guards and (pe is None or pe <= 0.0))
        )
        high_pe_growth_cap: float | None = None
        if is_loss_making:
            anti_traps.append("亏损或负盈利，禁盲目抄底")
            hard_block = True
            hard_reason = hard_reason or "亏损/负盈利禁抄底"
        elif pe is not None and pe > 100.0:
            if "loss_making_or_extreme_multiple_guard" in triggered_guards or "negative_fcf_guard" in triggered_guards:
                anti_traps.append(f"极端高估值(PE {pe:.1f}x > 100x)触发硬护栏，禁盲目抄底")
                hard_block = True
                hard_reason = hard_reason or "极端高估值硬护栏禁抄底"
            else:
                high_pe_growth_cap = 45.0
                anti_traps.append(f"高估值成长股(PE {pe:.1f}x > 100x)：左侧封顶防追贵")
        if "negative_fcf_guard" in triggered_guards and "interest_coverage_lt_2x_guard" in triggered_guards:
            hard_block = True
            hard_reason = hard_reason or "负自由现金流叠低利息覆盖"
            anti_traps.append("负FCF+低偿债覆盖，价值陷阱高危")

        is_gold_miner = (
            (code in GOLD_LOCKED_STOCK_CODES)
            or (code in GOLD_EXTRA_STOCK_CODES)
            or (ckey in GOLD_DOSSIER_KEYS)
            or (ckey in GOLD_EXTRA_DOSSIER_KEYS)
        )
        if is_gold_miner and gold_miners_locked:
            anti_traps.append("黄金右侧红灯锁：高弹性金矿股禁追高，仅限观察")

        anti_trap_cap: float | None = high_pe_growth_cap
        if "cyclical_peak_roe_trap_guard" in triggered_guards or code in ("MU", "601919", "01919.HK", "601872", "01138.HK"):
            dd_cyc = _sf(tel.get("dd_250d_pct"))
            dy_cyc_gross = dy
            # Deeply discounted high-dividend cyclical leaders (e.g., 00883.HK at 6% gross yield & -25%+ dd)
            # may stage into left value zone (cap 62) while keeping cyclical trap warning & blocking strong_dip.
            if code == "MU":
                anti_trap_cap = 58.0
            elif dd_cyc is not None and dd_cyc <= -20.0 and dy_cyc_gross is not None and dy_cyc_gross >= 5.0:
                anti_trap_cap = 62.0
            else:
                anti_trap_cap = 42.0
            anti_traps.append("周期顶低PE陷阱护栏：严防高景气/存储周期峰伪低估")
        if is_gold_miner and gold_miners_locked:
            anti_trap_cap = min(anti_trap_cap, 48.0) if anti_trap_cap is not None else 48.0
        if mkt == "us-stock" and us_tech_new_cap_pct is not None and us_tech_new_cap_pct <= 0.0 and paradigm in ("semi_normalized_pe", "saas_rule_of_40"):
            anti_trap_cap = min(anti_trap_cap, 62.0) if anti_trap_cap is not None else 62.0
            anti_traps.append("美股科技追高新仓上限为0%")
        if mkt == "us-stock" and us_10y_pct is not None and us_10y_pct >= 4.75:
            if pe is not None and pe > 38.0 and (mp is None or mp < 6.0):
                anti_trap_cap = min(anti_trap_cap, 34.0) if anti_trap_cap is not None else 34.0
                anti_traps.append(f"美债{us_10y_pct:.2f}%高利率下高估值(PE {pe:.1f}x)禁左侧接刀")
            elif paradigm == "core_consumer_pharma" and pe is not None and pe > 28.0:
                anti_trap_cap = min(anti_trap_cap, 36.0) if anti_trap_cap is not None else 36.0
                anti_traps.append(f"伪防御估值偏贵(PE {pe:.1f}x)")

        # ---- Layer 1: Left-Side Score (0-100) & Verifiable Triggers ----
        trigs: list[str] = []
        ls = 22.0

        # Pillar 1: Fundamental Safety Margin (35 pts)
        val_pts = 0.0
        if val_z is not None:
            val_pts += _clip((val_z + 0.3) * 14.0, -10.0, 22.0)
            if val_z >= 0.75:
                trigs.append(f"同类估值模型标准分 {val_z:+.2f}，同行年报比较另列")
        if mp is not None:
            # Clamp macro-liquidity negative drag when intrinsic valuation is already cheap/fair
            # (fixes HK blue chips like 00700.HK / 01024.HK / 02318.HK from losing left-side dip status).
            mp_floor = -5.0 if ((val_z is not None and val_z >= 0.0) or (pe is not None and 0.0 < pe <= 15.0)) else -12.0
            val_pts += _clip(mp * 0.9, mp_floor, 16.0)
            if mp >= 10.0:
                trigs.append(f"基本面安全边际充足({mp:+.1f}%)")
        if dy is not None and rf is not None:
            if dy >= rf + 2.5:
                val_pts += 10.0
                trigs.append(f"税前股息率 {dy:.2f}%，同币种十年期国债 {rf:.3f}%")
            elif dy >= rf + 1.0:
                val_pts += 5.0
        ls += _clip(val_pts, -14.0, 35.0)

        # Pillar 2: Drawdown & Long-Term Position (25 pts)
        if tel.get("available"):
            dd = _sf(tel.get("dd_250d_pct"))
            dev200 = _sf(tel.get("dev_200d_pct"))
            if dd is not None:
                if dd <= -22.0:
                    ls += 18.0
                    trigs.append(f"较近{tel['dd_window_bars']}个交易日收盘高点深跌 {dd:.1f}%")
                elif dd <= -14.0:
                    ls += 12.0
                    trigs.append(f"较近{tel['dd_window_bars']}个交易日收盘高点回撤 {dd:.1f}%")
                elif dd <= -8.0:
                    ls += 5.0
                elif dd > -3.0:
                    ls -= 8.0  # Near 52w high is NOT a left-side dip!

            if dev200 is not None:
                if dev200 <= -10.0:
                    ls += 9.0
                    window = 120 if tel.get("dev_200d_basis") == "120d" else 200
                    trigs.append(f"相对{window}日均线 {dev200:.1f}%")
                elif dev200 <= -4.0:
                    ls += 4.0

            # Pillar 3: Oversold Exhaustion & Volume Capitulation (20 pts)
            rsi = tel.get("rsi_14")
            z60 = tel.get("z_60d")
            boll = tel.get("boll_pct_b")
            vr1 = tel.get("vol_ratio_1d")
            if rsi is not None and rsi <= 30.0:
                ls += 13.0
                trigs.append(f"RSI14={rsi:.1f} 深度超卖")
            elif rsi is not None and rsi <= 38.0:
                ls += 8.0
                trigs.append(f"RSI14={rsi:.1f} 进入超卖带")
            if z60 is not None and z60 <= -1.6:
                ls += 7.0
                trigs.append(f"60日偏离极值(Z={z60:+.2f})")
            elif boll is not None and boll <= 0.12:
                ls += 5.0
                trigs.append(f"贴近布林下轨(%B={boll:.2f})")
            if vr1 is not None and vr1 >= 1.5 and (tel.get("ret_5d_pct") or 0.0) <= -3.0:
                ls += 5.0
                trigs.append(f"放量抛压出清({vr1:.2f}x均量)")

        # Pillar 4: Quality / Financial Evidence / Buyback Floor (20 pts)
        if qual_z is not None and qual_z >= 0.4:
            ls += 7.0
        elif qual_z is not None and qual_z <= -0.8:
            ls -= 8.0
            anti_traps.append(f"同业盈利质量偏弱(质量Z={qual_z:+.2f})")
        if safe_z is not None and safe_z <= -0.8:
            ls -= 6.0
        efe_st = efe_status_by_key.get(ckey)
        if efe_st == "improving":
            ls += 8.0
            trigs.append("最新季报现金流与营收改善")
        elif efe_st == "weakening":
            ls -= 10.0
            anti_traps.append("最新季报盈利/现金流走弱")
        # Mentions of buybacks can also describe a suspension, a proposed
        # authorization or a prior fiscal year. They are not execution evidence.

        # Anti-knife guard: deep price drop WITHOUT valuation or quality support cannot fire strong_dip
        if (val_z is not None and val_z < -0.3) and (mp is None or mp < 2.0):
            anti_trap_cap = min(anti_trap_cap, 44.0) if anti_trap_cap is not None else 44.0
            anti_traps.append("缺乏估值安全边际，防无底洞接刀")

        # Fairly-valued high-dividend quality leaders waiting for pullback should be watch_wait, NOT no_dip_knife
        if not hard_block and dy is not None and rf is not None and dy >= rf + 1.0 and (val_z is None or val_z >= -0.3) and (anti_trap_cap is None or anti_trap_cap >= 40.0):
            ls = max(ls, 40.0)

        # Extended rally guard: a stock trading well above its 200d MA with elevated RSI (e.g. +8% / RSI 63)
        # can still be staged_value (for trend+value combos), but MUST NOT claim "明确左侧抄底" (strong_dip).
        if not hard_block and tel.get("available"):
            dev200_chk = _sf(tel.get("dev_200d_pct"))
            rsi_chk = _sf(tel.get("rsi_14"))
            if (dev200_chk is not None and dev200_chk > 2.0 and rsi_chk is not None and rsi_chk > 52.0):
                anti_trap_cap = min(anti_trap_cap, 68.0) if anti_trap_cap is not None else 68.0

        if hard_block:
            ls = 0.0
            trigs = []
        else:
            ls = round(_clip(min(ls, anti_trap_cap) if anti_trap_cap is not None else ls, 0.0, 100.0), 1)
        lt, lb, ll = _classify_left_tier(ls, hard_block=hard_block, fired_triggers=trigs, anti_trap_cap=anti_trap_cap)

        # ---- Layer 2: Right-Side Trend Score (0-100) ----
        is_us_tech_locked = (
            mkt == "us-stock"
            and us_tech_new_cap_pct is not None
            and us_tech_new_cap_pct <= 0.0
            and paradigm in ("semi_normalized_pe", "saas_rule_of_40")
        )
        if hard_block:
            rs, rrs = 0.0, []
        else:
            rs, rrs = _compute_right_trend_score(tel)
            if is_gold_miner and gold_miners_locked:
                rs = min(rs, 45.0)
            if is_us_tech_locked:
                rs = min(rs, 42.0)
        rt, rb, rl = _classify_right_tier(
            rs,
            hard_block=hard_block,
            right_locked=(is_gold_miner and gold_miners_locked) or is_us_tech_locked,
        )
        ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=hard_block, hard_block_reason=hard_reason)

        out[ckey] = {
            "key": ckey,
            "market": mkt,
            "code": code,
            "name": name,
            "paradigm": paradigm,
            "hard_block": hard_block,
            "hard_block_reason": hard_reason,
            "left_score": ls,
            "left_tier": lt,
            **stock_observation(lt, rt, hard_block),
            "left_triggers": trigs[:4],
            "anti_trap_flags": anti_traps[:3],
            "right_score": rs,
            "right_tier": rt,
            "right_triggers": rrs[:3],
            "combined_tier": ct,
            "combined_tone": ctone,
            "dd_250d_pct": tel.get("dd_250d_pct"),
            "dd_window_bars": tel.get("dd_window_bars"),
            "dd_peak_pct": tel.get("dd_peak_pct"),
            "dev_200d_pct": tel.get("dev_200d_pct"),
            "dev_200d_basis": tel.get("dev_200d_basis"),
            "rsi_14": tel.get("rsi_14"),
            "z_60d": tel.get("z_60d"),
            "vol_ratio_1d": tel.get("vol_ratio_1d"),
            "pe_ttm": pe,
            "dy_pct": dy,
            "composite_z": comp_z,
            "action_authorized": False,
        }
        _attach_research_and_action_envelopes(
            out[ckey],
            new_buy_allowed=False,
            eligibility_scope="observation_only",
            right_exit_line=tel.get("right_exit_line"),
            liquidity_gate=liq_gate,
            structured_health=struct_health,
        )
    return out


def _evaluate_commodities_dual_track(
    *,
    comm_archive: dict[str, Any],
    gold_auth: dict[str, Any],
    global_all_assets: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Evaluate all 18 commodities (17 benchmarks + cmd_XPD Palladium) with real 138w COT & 520d history."""
    daily = comm_archive.get("daily") or {}
    cots = comm_archive.get("cot_pctiles") or {}
    comm_track = (global_all_assets or {}).get("commodities_panoramic") or {}
    bm_raw = comm_track.get("benchmarks") or []
    bm_map: dict[str, dict[str, Any]] = {}
    if isinstance(bm_raw, list):
        for row in bm_raw:
            if isinstance(row, dict):
                bid = str(row.get("id") or row.get("benchmark_id") or row.get("kline_id") or "").strip()
                if bid:
                    bm_map[bid] = row
    elif isinstance(bm_raw, dict):
        bm_map = bm_raw

    out: list[dict[str, Any]] = []

    for spec in _COMMODITY_SPECS:
        cid = spec["id"]
        name = spec["name"]
        dates, closes = daily.get(cid, ([], []))
        tel = _compute_price_telemetry(closes)
        cot_info = cots.get(spec["cot"]) or {}
        cot_pct = _sf(cot_info.get("percentile"))
        bm_val = bm_map.get(cid) if isinstance(bm_map, dict) else None
        bm_val_nested = (bm_val or {}).get("valuation") if isinstance((bm_val or {}).get("valuation"), dict) else {}
        mp = _sf(bm_val_nested.get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf((bm_val or {}).get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf(bm_val_nested.get("base_mispricing_pct"))
        if mp is None:
            mp = _sf((bm_val or {}).get("base_mispricing_pct"))

        # The ETF sleeve cannot confer trading rights on a spot or futures benchmark.
        if cid in ("cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999", "cmd_AuTD"):
            closed = cid == "cmd_AuTD"
            out.append({
                "id": cid, "name": name, "group": spec["group"],
                "observation_only": True,
                "hard_block": closed,
                "hard_block_reason": "个人代理渠道受限" if closed else "",
                "left_score": 0.0, "right_score": 0.0,
                "left_tier": "no_dip_knife" if closed else "watch_wait",
                "right_tier": "right_defend",
                "left_badge": "渠道受限" if closed else "观察",
                "right_badge": "观察", "left_triggers": [],
                "combined_tier": "hard_block" if closed else "watch_wait",
                "combined_label": "个人代理渠道受限" if closed else "金价基准，仅观察",
                "combined_tone": "danger" if closed else "neutral",
            "mispricing_pct": round(mp, 2) if mp is not None else None,
                "cot_percentile": cot_pct, "telemetry": tel,
                "vehicle_note": "本项不分配仓位。实物金基金另核本期授权。",
                "vehicle_risk": spec["vehicle_risk"],
            })
            continue

        if cid == "cmd_AgTD":
            rs_ag, _ = _compute_right_trend_score(tel)
            rt_ag, rb_ag, _ = _classify_right_tier(rs_ag, hard_block=True)
            out.append({
                "id": cid,
                "name": name,
                "group": spec["group"],
                "left_score": 0.0,
                "left_tier": "no_dip_knife",
                "left_badge": "⛔ 渠道受限",
                "left_triggers": [],
                "anti_trap_flags": ["个人代理白银延期通道已关停/受限，严禁杠杆接刀"],
                "right_score": rs_ag,
                "right_tier": rt_ag,
                "right_badge": rb_ag,
                "combined_tier": "hard_block",
                "combined_label": "⛔ 硬排雷禁买（个人延期渠道受限）",
                "combined_tone": "danger",
                "cot_percentile": cot_pct,
                "vehicle_note": spec["vehicle"],
                "vehicle_risk": spec["vehicle_risk"],
                "telemetry": tel,
            })
            continue

        trigs: list[str] = []
        anti_traps: list[str] = []
        ls = 25.0

        # Pillar 1: Cost-curve / Structural Mispricing Anchor (30 pts)
        cur_px = tel.get("latest_close")
        anchor = _sf(spec.get("anchor"))
        if mp is not None:
            ls += _clip(mp * 1.1, -18.0, 26.0)
            if mp >= 8.0:
                trigs.append(f"低于成本/结构锚({mp:+.1f}%)")
            elif mp <= -10.0:
                anti_traps.append(f"高于结构锚({mp:+.1f}%)")
        elif cur_px is not None and anchor is not None and anchor > 0.0:
            disc = ((anchor - cur_px) / anchor) * 100.0
            ls += _clip(disc * 0.9, -15.0, 25.0)
            if disc >= 8.0:
                trigs.append(f"低于成本锚({cur_px:.2f} vs {anchor:.2f})")

        # Pillar 2: Real 138-week CFTC COT Speculator Washout vs Crowding (28 pts)
        if cot_pct is not None:
            if cot_pct <= 15.0:
                ls += 26.0
                trigs.append(f"CFTC持仓极度出清(COT {cot_pct:.1f}%分位)")
            elif cot_pct <= 28.0:
                ls += 15.0
                trigs.append(f"CFTC持仓偏轻(COT {cot_pct:.1f}%分位)")
            elif cot_pct >= 88.0:
                ls -= 20.0
                anti_traps.append(f"投机多头极度拥挤(COT {cot_pct:.1f}%分位，防踩踏)")

        # Pillar 3: Deep Drawdown & Oversold (25 pts)
        if tel.get("available"):
            dd = _sf(tel.get("dd_250d_pct"))
            rsi = tel.get("rsi_14")
            z60 = tel.get("z_60d")
            if dd is not None:
                if dd <= -20.0:
                    ls += 18.0
                    trigs.append(f"较阶段高点深跌{dd:.1f}%")
                elif dd <= -12.0:
                    ls += 10.0
                    trigs.append(f"回调{dd:.1f}%")
            if rsi is not None and rsi <= 34.0:
                ls += 12.0
                trigs.append(f"RSI14={rsi:.1f}超卖")
            elif z60 is not None and z60 <= -1.4:
                ls += 8.0
                trigs.append(f"60日Z={z60:+.2f}")

        # Anti-trap cap on overcrowded COT (e.g., Soymeal 94.9%)
        cap_c = 38.0 if (cot_pct is not None and cot_pct >= 88.0) else None
        ls = round(_clip(min(ls, cap_c) if cap_c is not None else ls, 0.0, 100.0), 1)
        lt, lb, ll = _classify_left_tier(ls, hard_block=False, fired_triggers=trigs, anti_trap_cap=cap_c)
        rs, rrs = _compute_right_trend_score(tel)
        if cot_pct is not None and cot_pct >= 90.0:
            rs = min(rs, 62.0)
        rt, rb, rl = _classify_right_tier(rs)
        ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
        if cid in ("cmd_NG", "cmd_XPD", "cmd_XPT", "cmd_XAG", "cmd_SI", "cmd_AG0") and lt in ("strong_dip", "staged_value"):
            cl = f"{cl}（缺低费合规ETF·仅宏观观察）"

        out.append({
            "id": cid,
            "name": name,
            "group": spec["group"],
            "left_score": ls,
            "left_tier": lt,
            "left_badge": lb,
            "left_triggers": trigs[:4],
            "anti_trap_flags": anti_traps,
            "right_score": rs,
            "right_tier": rt,
            "right_badge": rb,
            "combined_tier": ct,
            "combined_label": cl,
            "combined_tone": ctone,
            "cot_percentile": cot_pct,
            "mispricing_pct": round(mp, 2) if mp is not None else None,
            "vehicle_note": spec["vehicle"],
            "vehicle_risk": spec["vehicle_risk"],
            "telemetry": tel,
        })
    return out


def _evaluate_fi_reits_cb_dual_track(
    *,
    idx_hist: dict[str, tuple[list[str], list[float], list[float]]],
    market_state: dict[str, Any],
    global_all_assets: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Evaluate Sovereign/Credit Bonds, Convertible Bonds, and C-REITs Dual-Track signals."""
    rbc = market_state.get("rates_bonds_core") or {}
    fi_track = (global_all_assets or {}).get("fixed_income_panoramic") or {}
    l2_credit = fi_track.get("layer2_credit_spreads") or {}
    l4_assets = fi_track.get("layer4_cb_reit_repo") or {}

    items: list[dict[str, Any]] = []

    # 1. CN Sovereign & Credit Bonds
    cn_rates = rbc.get("cn_rates") if isinstance(rbc.get("cn_rates"), dict) else {}
    us_rates = rbc.get("us_rates") if isinstance(rbc.get("us_rates"), dict) else {}
    cn10 = _sf(rbc.get("cn10y_pct")) or _sf(cn_rates.get("cgb10y_pct"))
    cn30 = _sf(rbc.get("cn30y_pct")) or _sf(cn_rates.get("cgb30y_pct"))
    aaa_5y_blk = (l2_credit.get("cn_credit_spreads") or {}).get("cn_aaa_mtn_5y") or {}
    aaa_5y_z = _sf(aaa_5y_blk.get("z_vs_equilibrium"))
    if aaa_5y_z is None:
        aaa_5y_z = _sf(aaa_5y_blk.get("z_score"))
    cn_bond_trigs: list[str] = []
    cn_bond_l = 48.0
    if aaa_5y_z is not None and aaa_5y_z >= 1.5:
        cn_bond_l += 24.0
        cn_bond_trigs.append(f"AAA信用利差走阔至左侧观察区(Z={aaa_5y_z:+.2f})")
    if cn30 is not None and cn30 >= 2.10:
        cn_bond_l += 14.0
        cn_bond_trigs.append(f"30年国债收益率上行至 {cn30:.2f}% 提升票息垫")
    elif cn10 is not None and cn10 >= 1.50:
        cn_bond_l += 10.0
        cn_bond_trigs.append(f"中债利率稳中有息({cn10:.2f}%)，短中债+信用债折价可分批")
    cn_bond_l = round(_clip(cn_bond_l, 0.0, 100.0), 1)
    lt, lb, ll = _classify_left_tier(cn_bond_l, hard_block=False, fired_triggers=cn_bond_trigs)
    cn_bond_r = 62.0 if (cn10 is not None and cn10 <= 1.75) else 46.0
    rt, rb, rl = _classify_right_tier(cn_bond_r)
    ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
    items.append({
        "id": "fi_cn_bonds",
        "name": "中国国债与高等级信用债",
        "left_score": cn_bond_l,
        "left_tier": lt,
        "left_badge": lb,
        "left_triggers": cn_bond_trigs,
        "right_score": cn_bond_r,
        "right_tier": rt,
        "right_badge": rb,
        "combined_tier": ct,
        "combined_label": cl,
        "combined_tone": ctone,
        "action_authorized": False,
        "action_zh": "短债与长期国债对利率变动的敏感度不同，信用债另有信用和流动性风险。",
    })

    # 2. US Treasury & Short T-Bills
    us10 = _sf(rbc.get("us10y_pct")) or _sf(us_rates.get("ust10y_pct")) or _sf((market_state.get("markets") or {}).get("us_stock", {}).get("us10y_pct"))
    us_bond_trigs: list[str] = []
    us_bond_l = 42.0
    if us10 is not None and us10 >= 4.90:
        us_bond_l += 26.0
        us_bond_trigs.append(f"10年美债冲高至 {us10:.2f}%，收益率进入观察区")
    us_bond_l = round(_clip(us_bond_l, 0.0, 100.0), 1)
    lt, lb, ll = _classify_left_tier(us_bond_l, hard_block=False, fired_triggers=us_bond_trigs)
    us_bond_r = 34.0 if (us10 is not None and us10 >= 4.90) else 58.0
    rt, rb, rl = _classify_right_tier(us_bond_r)
    ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
    items.append({
        "id": "fi_us_treasury",
        "name": "美债与离岸美元短债",
        "left_score": us_bond_l,
        "left_tier": lt,
        "left_badge": lb,
        "left_triggers": us_bond_trigs,
        "right_score": us_bond_r,
        "right_tier": rt,
        "right_badge": rb,
        "combined_tier": ct,
        "combined_label": cl,
        "combined_tone": ctone,
        "action_authorized": False,
        "action_zh": "美元债的人民币回报还受汇率变动影响，长期债券对利率更敏感。",
    })

    # 3. Convertible Bonds (000832 / 511380 / 511180)
    if "idx_sh000832" in idx_hist:
        _, _cb_c, _cb_v, _cb_h, _cb_l = _unpack_hist_tuple(idx_hist["idx_sh000832"])
        cb_tel = _compute_price_telemetry(_cb_c, _cb_v, highs=_cb_h, lows=_cb_l)
    else:
        cb_tel = {"available": False}
    cb_trigs: list[str] = []
    cb_l = 45.0
    if cb_tel.get("available"):
        dd = cb_tel.get("dd_250d_pct") or 0.0
        rsi = cb_tel.get("rsi_14")
        if dd <= -8.0:
            cb_l += 20.0
            cb_trigs.append(f"中证转债指数回撤 {dd:.1f}% 贴近债底支撑")
        elif dd <= -4.0:
            cb_l += 10.0
            cb_trigs.append(f"中证转债回踩 {dd:.1f}%，债底保护增强")
        if rsi is not None and rsi <= 40.0:
            cb_l += 12.0
            cb_trigs.append(f"转债 RSI14={rsi:.1f} 偏超卖")
    cb_trigs.append("投资级转债511180(AA+非负面0.30%)与全市场511380(0.20%)双工具分散个券雷")
    cb_l = round(_clip(cb_l, 0.0, 100.0), 1)
    lt, lb, ll = _classify_left_tier(cb_l, hard_block=False, fired_triggers=cb_trigs)
    cb_r, _ = _compute_right_trend_score(cb_tel)
    rt, rb, rl = _classify_right_tier(cb_r)
    ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
    items.append({
        "id": "fi_convertible_bonds",
        "name": "可转债（511180 / 511380）",
        "left_score": cb_l,
        "left_tier": lt,
        "left_badge": lb,
        "left_triggers": cb_trigs[:3],
        "right_score": cb_r,
        "right_tier": rt,
        "right_badge": rb,
        "combined_tier": ct,
        "combined_label": cl,
        "combined_tone": ctone,
        "action_authorized": False,
        "action_zh": "转债同时承受股价和信用风险，需核对强赎、回售、转股及兑付日期。",
        "telemetry": cb_tel,
    })

    # 4. C-REITs (932047 / 932006)
    if "idx_932047" in idx_hist:
        _, _rt_c, _rt_v, _rt_h, _rt_l = _unpack_hist_tuple(idx_hist["idx_932047"])
        reit_tel = _compute_price_telemetry(_rt_c, _rt_v, highs=_rt_h, lows=_rt_l)
    else:
        reit_tel = {"available": False}
    reit_block = l4_assets.get("c_reits") if isinstance(l4_assets, dict) else {}
    reit_decomp = (reit_block or {}).get("franchise_amortization_decomposition") if isinstance(reit_block, dict) else None
    reit_r1y = (reit_block or {}).get("rolling_1y_window") if isinstance(reit_block, dict) else None
    reit_net_yield = _sf((reit_decomp or {}).get("estimated_economic_net_yield_ex_amort_pct"))
    reit_gross_yield = (
        _sf((reit_block or {}).get("rolling_1y_dist_yield_pct"))
        or _sf((reit_block or {}).get("implied_ann_dist_yield_1y_pct"))
        or _sf((reit_r1y or {}).get("implied_ann_dist_yield_pct"))
    )
    reit_yield = reit_net_yield if reit_net_yield is not None else reit_gross_yield
    reit_trigs: list[str] = []
    reit_l = 40.0
    if reit_yield is not None and cn10 is not None and (reit_yield - cn10) >= 3.2:
        reit_l += 22.0
        yl_lbl = (
            f"剔除摊销净分派率 {reit_yield:.2f}% 相对国债利差 +{reit_yield - cn10:.2f}%"
            if reit_net_yield is not None
            else f"1年滚动分派率 {reit_yield:.2f}% 相对国债利差 +{reit_yield - cn10:.2f}%（需剔除特许权本金摊销）"
        )
        reit_trigs.append(yl_lbl)
    if reit_tel.get("available"):
        dd = reit_tel.get("dd_250d_pct") or 0.0
        rsi = reit_tel.get("rsi_14")
        if dd <= -10.0:
            reit_l += 18.0
            reit_trigs.append(f"REITs全收益指数回撤 {dd:.1f}%")
        elif dd <= -5.0:
            reit_l += 10.0
            reit_trigs.append(f"REITs回撤 {dd:.1f}% 出现左侧安全垫")
        if rsi is not None and rsi <= 38.0:
            reit_l += 12.0
            reit_trigs.append(f"RSI14={rsi:.1f}超卖")
    reit_l = round(_clip(reit_l, 0.0, 100.0), 1)
    lt, lb, ll = _classify_left_tier(reit_l, hard_block=False, fired_triggers=reit_trigs)
    reit_r, _ = _compute_right_trend_score(reit_tel)
    rt, rb, rl = _classify_right_tier(reit_r)
    ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
    items.append({
        "id": "fi_c_reits",
        "name": "公募 REITs（932047）",
        "left_score": reit_l,
        "left_tier": lt,
        "left_badge": lb,
        "left_triggers": reit_trigs[:3],
        "right_score": reit_r,
        "right_tier": rt,
        "right_badge": rb,
        "combined_tier": ct,
        "combined_label": cl,
        "combined_tone": ctone,
        "action_authorized": False,
        "action_zh": "关注出租率、分派来源、项目剩余期限与成交深度。",
        "telemetry": reit_tel,
    })

    return items


def _evaluate_etfs_dual_track(
    *,
    etf_hist: dict[str, tuple[list[str], list[float], list[float]]],
    etf_universe: dict[str, Any],
    etf_fundamentals: dict[str, Any],
    market_eval: dict[str, Any],
    sectors: list[dict[str, Any]],
    commodities: list[dict[str, Any]],
    fi_items: list[dict[str, Any]],
    gold_auth: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Evaluate all 181 ETFs with strict Layer-0 execution/premium/tax/LOF kill-switch + Left x Right."""
    ef_by_code = {str(e.get("code") or "").upper(): e for e in (etf_fundamentals.get("etfs") or ()) if isinstance(e, dict)}
    core_mkts = market_eval.get("core_markets") or {}
    indices = market_eval.get("indices") or {}
    comm_by_id = {c["id"]: c for c in commodities}
    fi_by_id = {x["id"]: x for x in fi_items}

    # Build region-gated sector lookup for thematic/sector ETFs (prevents blind market-wide inflation!)
    _sec_by_mkt: dict[str, list[dict[str, Any]]] = {}
    for _s in sectors:
        if isinstance(_s, dict) and _s.get("market") and _s.get("name"):
            _sec_by_mkt.setdefault(str(_s["market"]), []).append(_s)
    _etf_sec_kw: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        ("食品饮料", "食品饮料", ("cn",)),
        ("酒", "食品饮料", ("cn",)),
        ("消费", "食品饮料", ("cn",)),
        ("医药", "医药生物", ("cn",)),
        ("医疗", "医药生物", ("cn",)),
        ("创新药", "医药生物", ("cn",)),
        ("银行", "银行", ("cn",)),
        ("证券", "非银金融", ("cn",)),
        ("券商", "非银金融", ("cn",)),
        ("非银", "非银金融", ("cn",)),
        ("军工", "国防军工", ("cn",)),
        ("国防", "国防军工", ("cn",)),
        ("半导体", "电子", ("cn",)),
        ("芯片", "电子", ("cn",)),
        ("电子", "电子", ("cn",)),
        ("新能源", "电力设备", ("cn",)),
        ("电池", "电力设备", ("cn",)),
        ("光伏", "电力设备", ("cn",)),
        ("电力", "公用事业", ("cn",)),
        ("煤炭", "煤炭", ("cn",)),
        ("有色", "有色金属", ("cn",)),
        ("传媒", "传媒", ("cn",)),
        ("游戏", "传媒", ("cn",)),
        ("计算机", "计算机", ("cn",)),
        ("人工智能", "计算机", ("cn",)),
        ("通信", "通信", ("cn",)),
        ("地产", "房地产", ("cn",)),
        ("家电", "家用电器", ("cn",)),
        ("汽车", "汽车", ("cn",)),
        ("化工", "基础化工", ("cn",)),
        ("机械", "机械设备", ("cn",)),
        ("机器人", "机械设备", ("cn",)),
        ("医疗", "医疗保健", ("us",)),
        ("能源", "能源", ("us",)),
        ("公用", "公用事业", ("us",)),
        ("必需消费", "必需消费", ("us",)),
        ("金融", "金融", ("us",)),
        ("工业", "工业", ("us",)),
    )
    def _match_sector_for_etf(etf_name: str, track_idx: str, region: str) -> dict[str, Any] | None:
        mkt_map = {"cn": "a-share", "hk": "hk-stock", "us": "us-stock"}
        smkt = mkt_map.get(region)
        if not smkt:
            return None
        pool = _sec_by_mkt.get(smkt) or []
        hay = f"{etf_name} {track_idx}"
        for kw, target_sec, regs in _etf_sec_kw:
            if region in regs and kw in hay:
                for srow in pool:
                    if target_sec in str(srow.get("name") or ""):
                        return srow
        return None

    gold_lr = gold_auth["left_right_detail"]
    out: dict[str, dict[str, Any]] = {}

    for e in (etf_universe.get("etfs") or ()):
        if not isinstance(e, dict) or not e.get("code"):
            continue
        code = str(e["code"]).strip().upper()
        code_bare = code[:-3] if code.endswith(".HK") else code
        name = str(e.get("name") or code)
        ac = str(e.get("asset_class") or "equity")
        reg = str(e.get("region") or "cn")
        ch = str(e.get("channel") or "")
        prem_st = str(e.get("premium_status") or "normal")
        ef = ef_by_code.get(code) or ef_by_code.get(code_bare) or {}
        iopv_gate = evaluate_iopv_premium_gate(e, ef, hard_block_threshold_pct=2.0)
        val_prem = iopv_gate["premium_pct"]
        nav_tier = str(ef.get("nav_tier") or "")
        eff_ter = _sf(ef.get("effective_ter_pct")) or _sf(e.get("lookthrough_ter_pct")) or _sf(e.get("fee_num"))
        risk_flags = set(str(x) for x in list(e.get("risk_flags") or ()) + list(ef.get("risk_flags") or ()))
        action_role_str = str(e.get("action_role") or "")

        dates, closes, vols, highs, lows = _unpack_hist_tuple(etf_hist.get(code) or etf_hist.get(code_bare))
        tel = _compute_price_telemetry(closes, vols, highs=highs, lows=lows)
        is_onshore_etf = (
            ch.startswith("境内")
            or (not code.endswith(".HK") and len(code_bare) == 6 and code_bare.isdigit())
            or (reg == "cn" and not code.endswith(".HK"))
        )
        etf_liq_gate = evaluate_liquidity_trap_gate(
            closes,
            vols,
            market="a-share" if is_onshore_etf else ("hk-stock" if (reg == "hk" or code.endswith(".HK")) else "us-stock"),
            volume_multiplier=100.0 if is_onshore_etf else 1.0,
            explicit_avg_turnover_20d=_sf(ef.get("avg_turnover_20d") or e.get("avg_turnover_20d")),
        )

        # ---- Layer 0: Strict ETF Execution / Premium / Structural / Tax Kill-Switch ----
        hard_block = False
        hard_reason = ""
        anti_traps: list[str] = []

        if code_bare in HARD_AVOID_LOF_CODES:
            hard_block = True
            hard_reason = "上市开放式基金拟议退市风险，暂停新增"
            anti_traps.append(hard_reason)
        elif code_bare in tax_rules.US_PTP_COMMODITY_ETFS or "irs_1446f_ptp_10pct_gross_proceeds" in risk_flags:
            hard_block = True
            hard_reason = "IRS §1446(f) 卖出总款 10% 预扣税硬回避"
            anti_traps.append(hard_reason)
        elif prem_st == "high_risk" or ef.get("premium_status") == "high_risk" or "high_risk_avoid" in risk_flags or "高危回避" in action_role_str or iopv_gate["hard_blocked"]:
            hard_block = True
            hard_reason = (
                f"场内高溢价(+{val_prem:.2f}%)严禁抄底或追高"
                if iopv_gate["hard_blocked"] and val_prem is not None
                else "产品风险限制，暂停新增"
            )
            anti_traps.append(hard_reason)
        elif "suspended_subscription" in risk_flags and prem_st != "normal":
            hard_block = True
            hard_reason = "停申高溢价陷阱禁场内接盘"
            anti_traps.append(hard_reason)
        if etf_liq_gate["liquidity_trap"] and etf_liq_gate["reason"]:
            anti_traps.append(etf_liq_gate["reason"])

        is_lof_warn = code_bare in LOF_DELISTING_WARN_CODES or "szse_lof_delisting_proposal_2027" in risk_flags
        if is_lof_warn:
            anti_traps.append("深交所2026-08-07 LOF拟议退市警示")

        # Special Asset Class: Cash / MMF -> Always Dry Powder Ammunition!
        if ac == "cash_mmf":
            rs, _ = _compute_right_trend_score(tel)
            out[code] = {
                "code": code,
                "name": name,
                "asset_class": ac,
                "hard_block": hard_block,
                "hard_block_reason": hard_reason,
                "left_score": 78.0 if not hard_block else 0.0,
                "left_tier": "staged_value" if not hard_block else "no_dip_knife",
                "left_badge": "🛡️ 抄底弹药库" if not hard_block else "⛔ 避高溢价",
                "left_label": "🛡️ 左侧抄底弹药库 / 防守现金盾" if not hard_block else f"⛔ {hard_reason}",
                "left_triggers": ["活钱泊车生息，随时供左侧分批低吸调用（周五留意>0.6bp溢价）"],
                "anti_trap_flags": anti_traps,
                "right_score": 70.0,
                "right_tier": "right_probe",
                "right_badge": "🛡️ 稳健泊车",
                "right_label": "🛡️ 稳健现金盾",
                "combined_tier": "left_base_build" if not hard_block else "hard_block",
                "combined_label": "🛡️ 抄底弹药库 · 随时调仓" if not hard_block else f"⛔ {hard_reason}",
                "combined_tone": "ok" if not hard_block else "danger",
                "dd_250d_pct": tel.get("dd_250d_pct"),
                "dd_window_bars": tel.get("dd_window_bars"),
                "dd_peak_pct": tel.get("dd_peak_pct"),
                "rsi_14": tel.get("rsi_14"),
                "action_authorized": False,
            }
            _attach_research_and_action_envelopes(
                out[code],
                new_buy_allowed=False,
                eligibility_scope="cash_parking_only",
                right_exit_line=tel.get("right_exit_line"),
                liquidity_gate=etf_liq_gate,
                iopv_premium_gate=iopv_gate,
            )
            continue

        # Special Asset Class: Gold ETFs — Physical Gold ETF vs Gold Miner ETF Split (Layer-0 hard_block FIRST!)
        if ac == "gold":
            is_miner_etf = (code in GOLD_MINER_ETF_CODES) or (code_bare in GOLD_MINER_ETF_CODES) or ("金矿" in name or "黄金股" in name)
            is_phys = (code in PHYSICAL_GOLD_ETF_CODES or code_bare in PHYSICAL_GOLD_ETF_CODES) and not is_miner_etf
            g_trigs = [f"{t['label']}({t['reading']})" for t in gold_lr["left_triggers"] if t["fired"]][:3]
            if is_miner_etf:
                miner_locked = bool(gold_auth.get("miners_right_locked", True))
                if hard_block:
                    ls, lt, lb, ll = 0.0, "no_dip_knife", "⛔ 禁买", f"⛔ {hard_reason}"
                    rt, rb, rl = _classify_right_tier(0.0, hard_block=True)
                    ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=True, hard_block_reason=hard_reason)
                elif miner_locked:
                    ls = min(gold_lr["left_score"], 46.0)
                    lt, lb, ll = "watch_wait", "⏳ 矿股等右侧", "⏳ 高弹性金矿股暂不随实物底仓解锁"
                    rt, rb, rl = _classify_right_tier(gold_lr["right_score"], hard_block=False, right_locked=True)
                    ct, cl, ctone = "dual_red_lock", "🛡️ 金矿右侧红灯锁 · 暂不追涨", "warn"
                else:
                    ls = gold_lr["left_score"]
                    lt, lb, ll = _classify_left_tier(ls, hard_block=False, fired_triggers=g_trigs)
                    rt, rb, rl = _classify_right_tier(gold_lr["right_score"], hard_block=False, right_locked=False)
                    ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=False)
                out[code] = {
                    "code": code,
                    "name": name,
                    "asset_class": ac,
                    "gold_sub_type": "miner",
                    "hard_block": hard_block,
                    "hard_block_reason": hard_reason,
                    "left_score": round(ls, 1),
                    "left_tier": lt,
                    "left_badge": lb,
                    "left_label": ll,
                    "left_triggers": [] if (miner_locked or hard_block) else g_trigs,
                    "anti_trap_flags": anti_traps + (["黄金右侧红灯锁：高弹性金矿基须待4/4关右侧解锁"] if miner_locked else []),
                    "right_score": 0.0 if hard_block else gold_lr["right_score"],
                    "right_tier": rt,
                    "right_badge": rb,
                    "right_label": rl,
                    "combined_tier": ct,
                    "combined_label": cl,
                    "combined_tone": ctone,
                    "dd_250d_pct": tel.get("dd_250d_pct"),
                    "dd_window_bars": tel.get("dd_window_bars"),
                    "dd_peak_pct": tel.get("dd_peak_pct"),
                    "rsi_14": tel.get("rsi_14"),
                    "action_authorized": False,
                }
                _attach_research_and_action_envelopes(
                    out[code],
                    new_buy_allowed=False,
                    eligibility_scope="gold_miner_right_locked" if miner_locked else "observation_only",
                    right_exit_line=tel.get("right_exit_line"),
                    liquidity_gate=etf_liq_gate,
                    iopv_premium_gate=iopv_gate,
                )
            else:
                # Physical Gold ETF: Track A left-base authorization is STRICTLY restricted
                # to LOW_FEE_GOLD_CODES = ("518660", "518850") via compliance_firewall SSOT.
                estate_warn = code_bare == "02840"
                if estate_warn:
                    anti_traps.append("02840.HK 须核对资产归属。对适用的非美国公民、非美国住所者，6万美元为美国所在地遗产等合计的申报门槛，税额另算。另可比较03081.HK与IGLN。")
                g_hard_halted = bool(gold_lr.get("hard_halted"))
                etf_badge = classify_gold_etf_badge(code, auth=gold_auth, name=name)
                is_low_fee_gold = bool(etf_badge["low_fee_eligible"])
                if hard_block:
                    ls, lt, lb, ll = 0.0, "no_dip_knife", "⛔ 禁买", f"⛔ {hard_reason}"
                elif g_hard_halted or gold_lr["left_tier"] == "no_dip_knife":
                    ls, lt, lb, ll = gold_lr["left_score"], "no_dip_knife", "⛔ 禁抄底", gold_lr["left_label"]
                elif estate_warn:
                    ls = max(0.0, gold_lr["left_score"] - 10.0)
                    lt, lb, ll = etf_badge["left_tier"], etf_badge["badge"], etf_badge["label"]
                elif is_low_fee_gold:
                    ls = gold_lr["left_score"]
                    lt = etf_badge["left_tier"]
                    lb = etf_badge["badge"]
                    ll = etf_badge["label"]
                else:
                    ls = min(gold_lr["left_score"], 50.0)
                    lt = etf_badge["left_tier"]
                    lb = etf_badge["badge"]
                    ll = etf_badge["label"]
                    if gold_lr["left_buy_allowed"]:
                        anti_traps.append(
                            f"非低费黄金对照标的：左侧实物底仓仅授权低费 {'/'.join(LOW_FEE_GOLD_CODES)}"
                        )
                if estate_warn or not etf_badge["right_authorized"]:
                    rt = "right_defend"
                    rb = "⚠️ 换03081/IGLN" if estate_warn else "🛡️ 右侧锁0%"
                    r_score = 0.0 if (hard_block or estate_warn) else gold_lr["right_score"]
                    r_label = etf_badge["label"] if estate_warn else gold_lr["right_label"]
                else:
                    rt = gold_lr["right_tier"]
                    rb = "🚀 右侧主攻" if rt == "right_go" else ("🟡 右侧试探" if rt == "right_probe" else "🛡️ 右侧锁0%")
                    r_score = 0.0 if hard_block else gold_lr["right_score"]
                    r_label = gold_lr["right_label"]
                ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=hard_block, hard_block_reason=hard_reason)
                if (
                    not hard_block
                    and not g_hard_halted
                    and not estate_warn
                    and is_low_fee_gold
                    and etf_badge["left_authorized"]
                    and gold_lr["mode"] == "left_base_only"
                ):
                    cl = f"🎯 左侧实物底仓（上限{gold_lr['left_buy_cap_pct']:.2f}%）· 右侧锁0%"
                    ctone = "left"
                phys_gold_buy_allowed = bool(
                    is_low_fee_gold
                    and not hard_block
                    and not g_hard_halted
                    and not estate_warn
                    and etf_badge.get("left_authorized")
                    and not etf_liq_gate.get("liquidity_trap")
                    and not iopv_gate.get("hard_blocked")
                )
                out[code] = {
                    "code": code,
                    "name": name,
                    "asset_class": ac,
                    "gold_sub_type": "physical" if is_phys else "other",
                    "low_fee_track_a_eligible": is_low_fee_gold,
                    "hard_block": hard_block,
                    "hard_block_reason": hard_reason,
                    "left_score": round(_clip(ls, 0.0, 100.0), 1),
                    "left_tier": lt,
                    "left_badge": lb,
                    "left_label": ll,
                    "left_triggers": [] if (hard_block or g_hard_halted or not is_low_fee_gold) else g_trigs,
                    "anti_trap_flags": anti_traps,
                    "right_score": r_score,
                    "right_tier": rt,
                    "right_badge": rb,
                    "right_label": r_label,
                    "combined_tier": ct,
                    "combined_label": cl,
                    "combined_tone": ctone,
                    "dd_250d_pct": tel.get("dd_250d_pct"),
                    "dd_window_bars": tel.get("dd_window_bars"),
                    "dd_peak_pct": tel.get("dd_peak_pct"),
                    "rsi_14": tel.get("rsi_14"),
                    "action_authorized": phys_gold_buy_allowed,
                }
                _attach_research_and_action_envelopes(
                    out[code],
                    new_buy_allowed=phys_gold_buy_allowed,
                    eligibility_scope="low_fee_physical_gold_etf_only" if is_low_fee_gold else "observation_only",
                    right_exit_line=tel.get("right_exit_line"),
                    liquidity_gate=etf_liq_gate,
                    iopv_premium_gate=iopv_gate,
                )
                out[code]["action_authorized"] = bool(out[code]["action_authorization"]["action_authorized"])
            continue

        # General ETFs: Inherit underlying index / market / bond / commodity Left & Right score (region-gated!)
        trigs: list[str] = []
        base_l = 40.0
        base_r = 45.0
        matched_idx = None
        for kw, sym_id, allowed_regs in _ETF_INDEX_HINTS:
            if reg in allowed_regs and (kw in name or kw in str(e.get("tracking_index") or "")):
                if sym_id in indices:
                    matched_idx = indices[sym_id]
                    break

        if ac == "convertible_bond":
            cb_ref = fi_by_id.get("fi_convertible_bonds") or {}
            base_l = _num_or(cb_ref.get("left_score"), 56.0)
            base_r = _num_or(cb_ref.get("right_score"), 52.0)
            trigs.extend(cb_ref.get("left_triggers") or ())
        elif ac == "fixed_income":
            fi_ref = fi_by_id.get("fi_us_treasury" if reg == "us" else "fi_cn_bonds") or {}
            base_l = _num_or(fi_ref.get("left_score"), 55.0)
            base_r = _num_or(fi_ref.get("right_score"), 55.0)
            trigs.extend(fi_ref.get("left_triggers") or ())
        elif ac == "reits":
            r_ref = fi_by_id.get("fi_c_reits") or {}
            base_l = _num_or(r_ref.get("left_score"), 52.0)
            base_r = _num_or(r_ref.get("right_score"), 48.0)
            trigs.extend(r_ref.get("left_triggers") or ())
        elif ac == "commodity":
            cm_id = "dce_meal" if code_bare == "159985" else ("cmd_CU0" if code_bare == "159980" else ("cmd_SC0" if code_bare == "159981" else "cmd_XAG"))
            cm_ref = comm_by_id.get(cm_id) or {}
            base_l = _num_or(cm_ref.get("left_score"), 45.0)
            base_r = _num_or(cm_ref.get("right_score"), 48.0)
            trigs.extend(cm_ref.get("left_triggers") or ())
        elif matched_idx is not None:
            base_l = _num_or(matched_idx.get("left_score"), 45.0)
            base_r = _num_or(matched_idx.get("right_score"), 45.0)
            trigs.extend(matched_idx.get("left_triggers") or ())
        else:
            mk_map = {"cn": "a_share", "hk": "hk_stock", "us": "us_stock"}
            mk_ref = core_mkts.get(mk_map.get(reg, "non_us_global")) or {}
            base_l = _num_or(mk_ref.get("left_score"), 45.0)
            base_r = _num_or(mk_ref.get("right_score"), 45.0)
            matched_sec = _match_sector_for_etf(name, str(e.get("tracking_index") or ""), reg) if ac == "equity" else None
            if matched_sec is not None:
                base_l = 0.40 * base_l + 0.60 * _num_or(matched_sec.get("left_score"), base_l)
                base_r = 0.40 * base_r + 0.60 * _num_or(matched_sec.get("right_score"), base_r)
                trigs.extend((matched_sec.get("left_triggers") or ())[:2])
                if matched_sec.get("anti_trap_flags"):
                    anti_traps.extend((matched_sec.get("anti_trap_flags") or ())[:1])
            else:
                trigs.extend((mk_ref.get("left_triggers") or ())[:2])

        # Blend ETF's own 150d OHLCV dip/trend + verified secondary discount + fee/tax efficiency
        # Symmetric own-drawdown & overbought discipline: ETFs at 52w highs / RSI>=62 CANNOT score strong_dip!
        ls = base_l
        cap_e: float | None = None
        if tel.get("available"):
            dd = _sf(tel.get("dd_250d_pct"))
            rsi = tel.get("rsi_14")
            dev200_e = _sf(tel.get("dev_200d_pct"))
            if dd is not None:
                if dd <= -14.0:
                    ls += 8.0
                    trigs.append(f"ETF较阶段高点回撤{dd:.1f}%")
                elif dd <= -8.0:
                    ls += 3.0
                elif dd > -3.0:
                    ls -= 18.0
                    anti_traps.append(f"贴近阶段高点(回撤{dd:.1f}%)，非左侧深坑买点")
                elif dd > -7.0:
                    ls -= 8.0
            if rsi is not None and rsi <= 35.0:
                ls += 7.0
                trigs.append(f"ETF RSI14={rsi:.1f}超卖")
            elif rsi is not None and rsi >= 68.0:
                ls -= 18.0
                cap_e = min(cap_e, 48.0) if cap_e is not None else 48.0
                anti_traps.append(f"短期超买(RSI14={rsi:.1f})，禁左侧追抄")
            elif rsi is not None and rsi >= 62.0:
                ls -= 10.0
                cap_e = min(cap_e, 64.0) if cap_e is not None else 64.0
            if dev200_e is not None and dev200_e >= 8.0:
                ls -= 10.0
                cap_e = min(cap_e, 64.0) if cap_e is not None else 64.0
        if val_prem is not None and -1.5 <= val_prem <= -0.15:
            ls += 6.0
            trigs.append(f"场内核实折价({val_prem:+.2f}%)")
        if "fee_basis_disputed" in risk_flags:
            anti_traps.append("计费基数待核，暂不比较总费率")
        elif eff_ter is not None:
            if eff_ter <= 0.20:
                ls += 4.0
            elif eff_ter >= 0.70:
                ls -= 6.0
                anti_traps.append(f"费率偏高({eff_ter:.2f}%/年)")
        if code_bare == "EQQQ":
            ls -= 10.0
            anti_traps.append("派息型爱尔兰UCITS综合股息税32%，优选CNDX/VUAA等累积型")

        # Anti-trap cap: unverified NAV on QDII/commodity cannot fire strong_dip; LOF delisting warn capped
        if (ch == "境内QDII" or ac == "commodity") and nav_tier == "quote_only_no_nav_receipt":
            cap_e = min(cap_e, 64.0) if cap_e is not None else 64.0
            anti_traps.append("缺同日官方净值收据，下单须先核实时IOPV限价")
        if is_lof_warn:
            cap_e = min(cap_e, 45.0) if cap_e is not None else 45.0
        if reg == "us" and ac == "equity":
            us_mkt = core_mkts.get("us_stock") or {}
            if us_mkt.get("left_tier") == "no_dip_knife" and "红利" not in name and "医疗" not in name and "等权" not in name and "公用" not in name:
                cap_e = min(cap_e, 34.0) if cap_e is not None else 34.0
                anti_traps.append("美股宽基/科技高估值未到左侧深坑线")
        # Precision discipline: equity ETFs only earn strong_dip when own price shows genuine dip/oversold/discount;
        # otherwise they stay staged_value (cap 69.0) so "明确抄底" stays sharp and selective.
        if not hard_block and ac == "equity" and tel.get("available"):
            dd_e = _sf(tel.get("dd_250d_pct"))
            rsi_e = _sf(tel.get("rsi_14"))
            has_own_dip = (
                (dd_e is not None and dd_e <= -12.0)
                or (rsi_e is not None and rsi_e <= 38.0)
                or (val_prem is not None and val_prem <= -0.25)
            )
            if not has_own_dip:
                cap_e = min(cap_e, 69.0) if cap_e is not None else 69.0

        if hard_block:
            ls = 0.0
            rs = 0.0
            trigs = []
        else:
            ls = round(_clip(min(ls, cap_e) if cap_e is not None else ls, 0.0, 100.0), 1)
            etf_r, _ = _compute_right_trend_score(tel)
            rs = round(_clip(0.55 * base_r + 0.45 * etf_r, 0.0, 100.0), 1)
        lt, lb, ll = _classify_left_tier(ls, hard_block=hard_block, fired_triggers=trigs, anti_trap_cap=cap_e)
        rt, rb, rl = _classify_right_tier(rs, hard_block=hard_block)
        ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=hard_block, hard_block_reason=hard_reason)

        out[code] = {
            "code": code,
            "name": name,
            "asset_class": ac,
            "region": reg,
            "channel": ch,
            "hard_block": hard_block,
            "hard_block_reason": hard_reason,
            "left_score": ls,
            "left_tier": lt,
            "left_badge": lb,
            "left_label": ll,
            "left_triggers": list(dict.fromkeys(trigs))[:3],
            "anti_trap_flags": anti_traps[:3],
            "right_score": rs,
            "right_tier": rt,
            "right_badge": rb,
            "right_label": rl,
            "combined_tier": ct,
            "combined_label": cl,
            "combined_tone": ctone,
            "dd_250d_pct": tel.get("dd_250d_pct"),
            "dd_window_bars": tel.get("dd_window_bars"),
            "dd_peak_pct": tel.get("dd_peak_pct"),
            "rsi_14": tel.get("rsi_14"),
            "action_authorized": False,
        }
        _attach_research_and_action_envelopes(
            out[code],
            new_buy_allowed=False,
            eligibility_scope="observation_only",
            right_exit_line=tel.get("right_exit_line"),
            liquidity_gate=etf_liq_gate,
            iopv_premium_gate=iopv_gate,
        )
    return out


def _evaluate_channels_dual_track(
    *,
    multi_channels: dict[str, Any],
    market_eval: dict[str, Any],
    fi_items: list[dict[str, Any]],
    commodities: list[dict[str, Any]],
    gold_auth: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Attach explicit Left-Side vs Right-Side roles to all 12 personal channels."""
    # The channel layer explains mechanisms only. Gold permissions stay in the
    # independently evaluated gold panel and never flow into non-gold instruments.
    channel_roles = {
        "reverse_repo": ("先核到账日", "按实际占款天数和佣金比较逆回购净息。短融基金另有价格与信用风险。",
                         "资金可用日和可取日可能不同，节假日以交易日历为准。"),
        "large_cds": ("按法人合并本息", "同一人同一家投保机构的被保险本外币存款本息合并核算。",
                      "核对银行起存及提前退出条款，受让存单勿依赖再次转让或提前支取。"),
        "fx_deposits_wm": ("核算来回汇差", "按同期限合同比较税费后利息，计入银行买入价和卖出价。",
                           "汇率变动可能超过利差。便利化购汇额度不可用于境外证券投资。"),
        "bonds": ("区分久期与信用风险", "收益率上升时，长久期债券的价格通常更敏感。",
                  "信用利差走阔可能源于偿债风险，需另查现金流、持仓和流动性。"),
        "funds_wm": ("对照份额费用", "按渠道和持有期比较申购、销售服务、赎回及投顾费用。",
                     "净值可能回撤，按具体产品调整公告核对费率与赎回到账日期。"),
        "savings_insurance": ("区分保证与演示", "按合同保证现金价值和缴费时间计算内部收益率（IRR）。",
                              "红利可能为零，提前退保时现金价值可能低于累计保费。"),
        "tax_advantaged_accounts": ("核算跨档税额", "按缴费前后应纳税额的差额估算节税，跨档分别核算。",
                                    "再核对领取条件、领取税负、产品费用与资金锁定期。"),
        "qdii_mrf": ("场内与场外分开核对", "场内核对交易状态和同口径净值，溢价达到2%即回避。",
                     "场外另查份额、限购和定投合并规则，注意968001风险和上市开放式基金拟议退市风险。"),
        "convertible_bonds": ("交易与转股分别核期", "分开比较债底、转股溢价、信用风险和跟踪费用。",
                              "停止交易、最后转股和强赎日期可能不同，以发行人公告为准。"),
        "c_reits": ("核分派来源", "产权项目关注租金与空置率，特许经营项目需扣除本金回收并核剩余年限。",
                    "关注盘口深度和实际可分派现金流，历史分派率不能代表未来回报。"),
        "commodity_etfs": ("非金商品展期风险", "按实际期货持仓核对换月成本，场内溢价达到2%即回避。",
                           "留意白银及原油上市开放式基金的交易安排和拟议退市风险。黄金授权另列，不适用于本渠道。"),
        "private_funds_trust": ("资格与合同待核", "分别核对对应产品的合格投资者资格、单笔门槛及底层资产。",
                                "核对管理资质、费用、冷静期和退出安排，警惕资金池与口头保本。"),
    }

    out: dict[str, dict[str, Any]] = {}
    for ch in (multi_channels.get("channels") or ()):
        if not isinstance(ch, dict) or not ch.get("id"):
            continue
        cid = str(ch["id"])
        badge, left, right = channel_roles.get(cid, ("条件待核", "适用范围待核。", "风险与退出安排待核。"))
        out[cid] = {
            "id": cid,
            "name": ch.get("name"),
            "status_tone": ch.get("status_tone"),
            "left_role_zh": left,
            "right_role_zh": right,
            "dual_badge": badge,
        }
    return out


def run_dual_track_pit_backtest(
    repo: Path,
    *,
    cutoff_date: str | None = None,
    idx_hist: dict[str, tuple[list[str], list[float], list[float]]] | None = None,
    comm_archive: dict[str, Any] | None = None,
    param_scale: float = 1.0,
) -> dict[str, Any]:
    """Price-only comparison. Signal at close t, rebalance at close t+1.

    A diagnostic for the six benchmark series, never evidence for live decisions,
    ETF eligibility, or any portfolio. Keep the same origins for all three variants.
    """
    if not math.isfinite(param_scale) or not 0.8 <= param_scale <= 1.2:
        raise ValueError("param_scale outside the declared perturbation range")
    cdate = cutoff_date or "2099-12-31"
    ih = idx_hist if idx_hist is not None else _load_index_histories(repo, cdate)
    ca = comm_archive if comm_archive is not None else _load_commodity_archive(repo, cdate)

    benchmarks = [
        ("idx_sh000300", "沪深300", ih.get("idx_sh000300", ([], [], []))[1], 0.0005),
        ("idx_hkHSI", "恒生指数", ih.get("idx_hkHSI", ([], [], []))[1], 0.00215),
        ("idx_SPX", "标普500", ih.get("idx_SPX", ([], [], []))[1], 0.0005),
        ("cmd_XAU", "伦敦黄金", ca.get("daily", {}).get("cmd_XAU", ([], []))[1], 0.0005),
        ("cmd_HG", "COMEX铜", ca.get("daily", {}).get("cmd_HG", ([], []))[1], 0.00075),
        ("cmd_OIL", "布伦特原油", ca.get("daily", {}).get("cmd_OIL", ([], []))[1], 0.00075),
    ]

    dd_thresh = -12.0 * param_scale       # Left-side drawdown trigger
    rsi_thresh = 35.0 * (2.0 - param_scale) if param_scale != 1.0 else 35.0
    rsi_thresh = _clip(rsi_thresh, 25.0, 44.0)
    ma_window = max(60, min(250, int(round(120 * param_scale))))

    def _sim_series(prices: Sequence[float], tc_one_way: float) -> dict[str, Any] | None:
        px = [float(p) for p in prices if _sf(p) is not None and float(p) > 0.0]
        if len(px) < 174:
            return None
        # Precompute strictly causal daily log-returns, RSI-14, rolling peak, and MA
        n = len(px)
        rets = [0.0] + [(px[i] / px[i - 1] - 1.0) for i in range(1, n)]

        # Wilder RSI-14 incrementally (O(N))
        rsi_arr: list[float | None] = [None] * n
        deltas = [0.0] + [px[i] - px[i - 1] for i in range(1, n)]
        ag = sum(max(d, 0.0) for d in deltas[1:15]) / 14.0
        al = sum(max(-d, 0.0) for d in deltas[1:15]) / 14.0
        rsi_arr[14] = 100.0 if al <= 1e-12 else 100.0 - 100.0 / (1.0 + ag / al)
        for i in range(15, n):
            ag = (ag * 13.0 + max(deltas[i], 0.0)) / 14.0
            al = (al * 13.0 + max(-deltas[i], 0.0)) / 14.0
            rsi_arr[i] = 100.0 if al <= 1e-12 else 100.0 - 100.0 / (1.0 + ag / al)

        # Rolling MA and 20d realized vol
        start = 144  # Maximum moving-average window in the perturbation grid.
        w_right_prev = 0.0
        w_dual_prev = 0.0
        eq_bh, eq_right, eq_dual = 1.0, 1.0, 1.0
        r_bh: list[float] = []
        r_right: list[float] = []
        r_dual: list[float] = []
        left_entries = 0
        left_20d_wins = 0
        left_20d_total = 0
        left_hold_rem = 0
        left_hold_weight = 0.0

        for i in range(start + 2, n):
            # Signal t, fill t+1, accrue the return from t+1 to t+2.
            t = i - 2
            cur_t = px[t]
            prev_t = px[t - 1]
            ma_t = sum(px[t - ma_window + 1 : t + 1]) / float(ma_window)
            peak_t = max(px[max(0, t - 251) : t + 1])
            dd_t = ((cur_t / peak_t) - 1.0) * 100.0
            rsi_t = _num_or(rsi_arr[t], 50.0)
            rsi_prev = _num_or(rsi_arr[t - 1], 50.0)
            # Vol scaling (target 16% ann, causal 20d)
            rv_slice = rets[t - 19 : t + 1]
            mr = sum(rv_slice) / 20.0
            vol_ann = math.sqrt(max(sum((x - mr) ** 2 for x in rv_slice) / 19.0, 1e-8) * 252.0) * 100.0
            vscale = min(1.0, 16.0 / max(vol_ann, 8.0))

            # Right-side only: invest only when price > MA (pure trend)
            w_right = (0.85 * vscale) if cur_t > ma_t else 0.0

            # Anti-falling-knife confirmation: enter left-side tranche when deep oversold shows
            # stabilization (green day or RSI turning up), and hold staged tranche cleanly (reduces churn!)
            stabilizing = (cur_t >= prev_t) or (rsi_t > rsi_prev)
            left_dip_fire = (dd_t <= dd_thresh and rsi_t <= rsi_thresh and stabilizing)
            was_holding_left = left_hold_rem > 0
            if left_dip_fire:
                left_hold_rem = 20
                left_hold_weight = 0.45 * vscale
                if not was_holding_left:
                    left_entries += 1
                    if t + 21 < n:
                        left_20d_total += 1
                        if px[t + 21] > px[t + 1]:
                            left_20d_wins += 1
            elif left_hold_rem > 0:
                left_hold_rem -= 1
                if cur_t > ma_t:
                    left_hold_rem = 0
                    left_hold_weight = 0.0
            else:
                left_hold_weight = 0.0
            w_left = left_hold_weight if left_hold_rem > 0 else 0.0

            # Dual-Track combines Right-Side trend sleeve + Left-Side dip sleeve (capped 1.0)
            w_dual = min(1.0, max(w_right, w_left))

            # Assumed one-way costs charged on drift-adjusted changes in exposure.
            ret_i = rets[i]
            tc_r = abs(w_right - w_right_prev) * tc_one_way
            tc_d = abs(w_dual - w_dual_prev) * tc_one_way
            net_r = w_right * ret_i - tc_r
            net_d = w_dual * ret_i - tc_d

            w_right_prev = w_right * (1 + ret_i) / (1 + net_r) if net_r > -1 else 0.0
            w_dual_prev = w_dual * (1 + ret_i) / (1 + net_d) if net_d > -1 else 0.0
            eq_bh *= (1.0 + ret_i)
            eq_right *= (1.0 + net_r)
            eq_dual *= (1.0 + net_d)
            r_bh.append(ret_i)
            r_right.append(net_r)
            r_dual.append(net_d)

        def _metrics(rs: list[float], eq_end: float) -> dict[str, float]:
            m = len(rs)
            mean_r = sum(rs) / m
            sd_r = math.sqrt(sum((x - mean_r) ** 2 for x in rs) / max(1, m - 1))
            sharpe = (mean_r / sd_r) * math.sqrt(252.0) if sd_r > 1e-12 else 0.0
            cagr = (eq_end ** (252.0 / m) - 1.0) * 100.0 if eq_end > 0 else -100.0
            peak_e = 1.0
            cur_e = 1.0
            mdd = 0.0
            for x in rs:
                cur_e *= (1.0 + x)
                if cur_e > peak_e:
                    peak_e = cur_e
                dd_e = (cur_e / peak_e - 1.0) * 100.0
                if dd_e < mdd:
                    mdd = dd_e
            return {
                "sharpe": round(sharpe, 3),
                "cagr_pct": round(cagr, 2),
                "mdd_pct": round(mdd, 2),
            }

        return {
            "eval_days": len(r_dual),
            "buy_and_hold": _metrics(r_bh, eq_bh),
            "right_only": _metrics(r_right, eq_right),
            "dual_track": _metrics(r_dual, eq_dual),
            "left_dip_days": left_entries,
            "left_20d_matured": left_20d_total,
            "one_way_cost_bps": round(tc_one_way * 10000, 2),
            "left_20d_win_rate_pct": round((left_20d_wins / left_20d_total) * 100.0, 1) if left_20d_total > 0 else None,
        }

    per_asset: dict[str, Any] = {}
    dual_sharpes: list[float] = []
    right_sharpes: list[float] = []
    for sym, label, px, tc in benchmarks:
        res = _sim_series(px, tc)
        if res is not None:
            res["name"] = label
            per_asset[sym] = res
            dual_sharpes.append(res["dual_track"]["sharpe"])
            right_sharpes.append(res["right_only"]["sharpe"])

    avg_dual = round(sum(dual_sharpes) / len(dual_sharpes), 3) if dual_sharpes else 0.0
    avg_right = round(sum(right_sharpes) / len(right_sharpes), 3) if right_sharpes else 0.0

    # Run +/-20% perturbation check only on nominal call (param_scale == 1.0)
    perturbation: dict[str, Any] = {}
    if abs(param_scale - 1.0) < 1e-9:
        p08 = run_dual_track_pit_backtest(repo, cutoff_date=cdate, idx_hist=ih, comm_archive=ca, param_scale=0.8)
        p12 = run_dual_track_pit_backtest(repo, cutoff_date=cdate, idx_hist=ih, comm_archive=ca, param_scale=1.2)
        s_grid = [p08["avg_dual_sharpe"], avg_dual, p12["avg_dual_sharpe"]]
        worst_ret = round(min(s_grid) / avg_dual, 3) if avg_dual > 1e-6 else 0.0
        uplift_grid = [p08["sharpe_uplift_vs_right_only"], round(avg_dual - avg_right, 3),
                       p12["sharpe_uplift_vs_right_only"]]
        perturbation = {
            "uplift_grid": uplift_grid,
            "positive_uplift_all_scales": all(delta > 0 for delta in uplift_grid),
            "scale_0_8_sharpe": p08["avg_dual_sharpe"],
            "scale_1_0_sharpe": avg_dual,
            "scale_1_2_sharpe": p12["avg_dual_sharpe"],
            "dual_sharpe_retention": worst_ret,
            "uplift_retention": round(min(uplift_grid) / uplift_grid[1], 3) if uplift_grid[1] > 0 else None,
            "zero_sign_flip": all(delta * uplift_grid[1] > 0 for delta in uplift_grid),
        }

    leave_one_out = {
        key: round(sum(v["dual_track"]["sharpe"] - v["right_only"]["sharpe"]
                       for other, v in per_asset.items() if other != key) / (len(per_asset) - 1), 3)
        for key in per_asset if len(per_asset) > 1
    }
    return {
        "validation_scope": "benchmark_prices_only",
        "action_authorized": False,
        "execution_delay_sessions": 1,
        "leave_one_out_uplift": leave_one_out,
        "param_scale": param_scale,
        "assets_tested": len(per_asset),
        "avg_dual_sharpe": avg_dual,
        "avg_right_only_sharpe": avg_right,
        "sharpe_uplift_vs_right_only": round(avg_dual - avg_right, 3),
        "per_asset": per_asset,
        "perturbation_20pct": perturbation,
    }


def evaluate_all_assets_dual_track(
    repo_root: Path | str | None = None,
    *,
    global_all_assets: dict[str, Any] | None = None,
    include_backtest: bool = True,
) -> dict[str, Any]:
    """Master entry point: evaluate Left-Side Dip-Buy x Right-Side Trend across 100% of assets."""
    repo = Path(repo_root) if repo_root else REPO_ROOT
    if global_all_assets is None:
        try:
            if __package__ and __package__.startswith("scripts."):
                from scripts.models_v2 import global_all_assets as _ga_mod
            else:
                from models_v2 import global_all_assets as _ga_mod
            global_all_assets = _ga_mod.evaluate_global_all_assets(repo)
        except Exception:
            global_all_assets = None
    gold_snap = json.loads((repo / "gold/data_snapshot.json").read_text(encoding="utf-8"))
    market_state = json.loads((repo / "equity/state/market_state.json").read_text(encoding="utf-8"))
    etf_universe = json.loads((repo / "equity/state/etf_universe.json").read_text(encoding="utf-8"))
    etf_fundamentals = json.loads((repo / "equity/state/etf_fundamentals.json").read_text(encoding="utf-8"))
    stock_fundamentals = json.loads((repo / "equity/state/stock_fundamentals.json").read_text(encoding="utf-8"))
    deep_dossiers = json.loads((repo / "equity/state/deep_dossiers.json").read_text(encoding="utf-8"))
    multi_channels = json.loads((repo / "equity/state/multi_asset_channels.json").read_text(encoding="utf-8"))

    cutoff_cst = str(market_state.get("as_of_cst") or "")
    cutoff_date = cutoff_cst[:10] if len(cutoff_cst) >= 10 else str(market_state.get("edition_id") or "")[:10]

    idx_hist = _load_index_histories(repo, cutoff_date, cutoff=cutoff_cst, edition=market_state.get("edition_id"))
    stock_hist = _load_stock_histories(repo, cutoff_date, cutoff=cutoff_cst, edition=market_state.get("edition_id"))
    etf_hist = _load_etf_histories(repo, cutoff_date, cutoff=cutoff_cst, edition=market_state.get("edition_id"))
    comm_archive = _load_commodity_archive(repo, cutoff_date)

    market_eval = _evaluate_markets_dual_track(
        root=repo,
        gold_snap=gold_snap,
        market_state=market_state,
        idx_hist=idx_hist,
        comm_archive=comm_archive,
        global_all_assets=global_all_assets,
    )
    gold_auth = market_eval["gold_authorization"]

    sectors = _evaluate_sectors_dual_track(
        repo=repo,
        cutoff_date=cutoff_date,
        global_all_assets=global_all_assets,
        etf_hist=etf_hist,
        stock_hist=stock_hist,
    )

    us_m = (market_state.get("markets") or {}).get("us_stock") or {}
    stocks = _evaluate_stocks_dual_track(
        repo=repo,
        cutoff_date=cutoff_date,
        stock_hist=stock_hist,
        stock_fundamentals=stock_fundamentals,
        deep_dossiers=deep_dossiers,
        global_all_assets=global_all_assets,
        gold_auth=gold_auth,
        us_10y_pct=_sf(us_m.get("us10y_pct")),
        us_tech_new_cap_pct=_sf(us_m.get("tech_new_cap_pct")),
    )

    commodities = _evaluate_commodities_dual_track(
        comm_archive=comm_archive,
        gold_auth=gold_auth,
        global_all_assets=global_all_assets,
    )

    fi_items = _evaluate_fi_reits_cb_dual_track(
        idx_hist=idx_hist,
        market_state=market_state,
        global_all_assets=global_all_assets,
    )

    etfs = _evaluate_etfs_dual_track(
        etf_hist=etf_hist,
        etf_universe=etf_universe,
        etf_fundamentals=etf_fundamentals,
        market_eval=market_eval,
        sectors=sectors,
        commodities=commodities,
        fi_items=fi_items,
        gold_auth=gold_auth,
    )

    channels = _evaluate_channels_dual_track(
        multi_channels=multi_channels,
        market_eval=market_eval,
        fi_items=fi_items,
        commodities=commodities,
        gold_auth=gold_auth,
    )

    # These rankings have no security-specific out-of-sample authorization.
    # Low-fee physical gold ETFs (518660/518850) keep top-level `action_authorized`
    # strictly aligned with `action_authorization` and `gold_authorization`.
    for item in [*sectors, *stocks.values(), *etfs.values(), *commodities, *fi_items]:
        aa = item.get("action_authorization") if isinstance(item.get("action_authorization"), dict) else None
        is_low_fee_phys_gold = (
            item.get("asset_class") == "gold"
            and item.get("gold_sub_type") == "physical"
            and bool(item.get("low_fee_track_a_eligible"))
            and aa is not None
            and aa.get("eligibility_scope") == "low_fee_physical_gold_etf_only"
        )
        if is_low_fee_phys_gold:
            eff_gold_auth = bool(
                aa.get("new_buy_allowed")
                and aa.get("action_authorized")
                and not item.get("hard_block")
                and gold_auth.get("left_authorized")
                and not gold_auth.get("hard_halted")
            )
            item["action_authorized"] = eff_gold_auth
            aa["action_authorized"] = eff_gold_auth
            aa["new_buy_allowed"] = eff_gold_auth
            item["rule_source"] = "gold_dual_track_authorization"
        else:
            item["action_authorized"] = False
            item["rule_source"] = "valuation_trend_observation"
            if "research_observation" not in item or "action_authorization" not in item:
                _attach_research_and_action_envelopes(
                    item,
                    new_buy_allowed=False,
                    eligibility_scope="observation_only",
                )
    # Enrich core markets with sector-level right-track breadth when available
    for mk_key, sec_mkt in (("a_share", "a-share"), ("hk_stock", "hk-stock"), ("us_stock", "us-stock")):
        mk_row = (market_eval.get("core_markets") or {}).get(mk_key)
        if isinstance(mk_row, dict):
            sec_breadth = compute_market_breadth([s for s in sectors if s.get("market") == sec_mkt])
            if sec_breadth.get("available"):
                mk_row["right_breadth"] = sec_breadth
                if isinstance(mk_row.get("research_observation"), dict):
                    mk_row["research_observation"]["breadth"] = sec_breadth

    # Curate top clear left-side dip signals & top blocked traps across all asset classes
    top_left_stocks = sorted(
        [s for s in stocks.values() if not s["hard_block"] and s["left_tier"] in ("strong_dip", "staged_value")],
        key=lambda x: (-x["left_score"], -(len(x["left_triggers"])), x["code"]),
    )[:12]
    top_left_sectors = [s for s in sectors if s["left_tier"] in ("strong_dip", "staged_value")][:8]
    # Diversify top left-side ETF highlights across core broad/dividend/HK/physical-gold/CB/non-US themes
    _core_etf_priority = {
        "510300": 0, "515180": 0, "563360": 0, "159338": 0, "02800": 0, "03067": 0,
        "518660": 0, "518880": 0, "511180": 0, "511380": 0, "513800": 0, "159561": 0,
        "159201": 1, "512890": 1, "02801": 1, "510500": 1, "588000": 1, "159915": 1,
    }
    def _etf_theme_bucket(e: dict[str, Any]) -> str:
        nm = str(e.get("name") or "")
        ac = str(e.get("asset_class") or "")
        if ac == "gold":
            return "gold_physical"
        if ac in ("convertible_bond", "fixed_income", "reits"):
            return ac
        if "A500" in nm:
            return "cn_a500"
        if "300" in nm:
            return "cn_300"
        if "红利" in nm or "现金流" in nm:
            return "cn_div_cf"
        if "恒生科技" in nm or "恒科" in nm:
            return "hk_tech"
        if e.get("region") == "hk" or "恒生" in nm or "盈富" in nm or "MSCI中国" in nm:
            return "hk_broad"
        if e.get("region") in ("jp", "eu", "non_us", "apac_em", "global"):
            return f"nonus_{e.get('region')}"
        return f"other_{e.get('code')}"

    _etf_candidates = sorted(
        [e for e in etfs.values() if not e["hard_block"] and e["asset_class"] != "cash_mmf" and e["left_tier"] in ("strong_dip", "staged_value")],
        key=lambda x: (_core_etf_priority.get(x["code"].split(".")[0], 2), -x["left_score"], x["code"]),
    )
    top_left_etfs: list[dict[str, Any]] = []
    _seen_buckets: set[str] = set()
    for _ec in _etf_candidates:
        _bk = _etf_theme_bucket(_ec)
        if _bk in _seen_buckets:
            continue
        _seen_buckets.add(_bk)
        top_left_etfs.append(_ec)
        if len(top_left_etfs) >= 10:
            break
    top_left_commodities = sorted(
        [c for c in commodities if c["left_tier"] in ("strong_dip", "staged_value")],
        key=lambda x: (-x["left_score"], x["id"]),
    )[:6]
    # Symmetric Right-Side & Dual-Resonance highlights ("左右都要写")
    top_resonance_stocks = sorted(
        [
            s for s in stocks.values()
            if not s["hard_block"]
            and s["left_tier"] in ("strong_dip", "staged_value")
            and s["right_tier"] in ("right_go", "right_probe")
        ],
        key=lambda x: (
            x.get("left_score") is None or x.get("right_score") is None,
            -((x.get("left_score") or 0.0) + (x.get("right_score") or 0.0)),
            x.get("right_score") is None,
            -(x.get("right_score") or 0.0),
            str(x.get("code") or ""),
        ),
    )[:6]
    top_right_stocks = sorted(
        [
            s for s in stocks.values()
            if not s["hard_block"] and s["right_tier"] in ("right_go", "right_probe")
        ],
        key=lambda x: (
            x.get("right_score") is None,
            -(x.get("right_score") or 0.0),
            x.get("left_score") is None,
            -(x.get("left_score") or 0.0),
            str(x.get("code") or ""),
        ),
    )[:6]
    _right_etf_cands = sorted(
        [
            e for e in etfs.values()
            if not e["hard_block"]
            and e["asset_class"] != "cash_mmf"
            and e["right_tier"] in ("right_go", "right_probe")
        ],
        key=lambda x: (
            x.get("right_score") is None,
            -(x.get("right_score") or 0.0),
            x.get("left_score") is None,
            -(x.get("left_score") or 0.0),
            str(x.get("code") or ""),
        ),
    )
    top_right_etfs: list[dict[str, Any]] = []
    _seen_r_bk: set[str] = set()
    for _ec in _right_etf_cands:
        _bk = _etf_theme_bucket(_ec)
        if _bk in _seen_r_bk:
            continue
        _seen_r_bk.add(_bk)
        top_right_etfs.append(_ec)
        if len(top_right_etfs) >= 6:
            break
    blocked_traps = (
        [{"kind": "个股", "code": s["code"], "name": s["name"], "reason": s["hard_block_reason"]} for s in stocks.values() if s["hard_block"]][:6]
        + [{"kind": "ETF", "code": e["code"], "name": e["name"], "reason": e["hard_block_reason"]} for e in etfs.values() if e["hard_block"]][:6]
    )

    # Tier counts summary for quick auditing
    def _counts(objs: Sequence[dict[str, Any]], key: str) -> dict[str, int]:
        c: dict[str, int] = {}
        for o in objs:
            v = str(o.get(key) or "unknown")
            c[v] = c.get(v, 0) + 1
        return c

    backtest = (
        run_dual_track_pit_backtest(repo, cutoff_date=cutoff_date, idx_hist=idx_hist, comm_archive=comm_archive)
        if include_backtest
        else None
    )

    return {
        "engine_version": ENGINE_VERSION,
        "edition_id": market_state.get("edition_id"),
        "as_of_cst": cutoff_cst,
        "gold_authorization": gold_auth,
        "core_markets": market_eval["core_markets"],
        "indices": market_eval["indices"],
        "sectors": sectors,
        "stocks": stocks,
        "etfs": etfs,
        "commodities": commodities,
        "fixed_income_reits_cb": fi_items,
        "channels": channels,
        "highlights": {
            "top_left_stocks": top_left_stocks,
            "top_left_sectors": top_left_sectors,
            "top_left_etfs": top_left_etfs,
            "top_left_commodities": top_left_commodities,
            "top_resonance_stocks": top_resonance_stocks,
            "top_right_stocks": top_right_stocks,
            "top_right_etfs": top_right_etfs,
            "blocked_traps": blocked_traps,
        },
        "summary": {
            "total_indices": len(market_eval["indices"]),
            "total_sectors": len(sectors),
            "total_stocks": len(stocks),
            "total_etfs": len(etfs),
            "total_commodities": len(commodities),
            "total_fi_reits_cb": len(fi_items),
            "total_channels": len(channels),
            "stock_left_tiers": _counts(list(stocks.values()), "left_tier"),
            "stock_right_tiers": _counts(list(stocks.values()), "right_tier"),
            "etf_left_tiers": _counts(list(etfs.values()), "left_tier"),
            "sector_left_tiers": _counts(sectors, "left_tier"),
            "commodity_left_tiers": _counts(commodities, "left_tier"),
        },
        "pit_backtest": backtest,
    }


if __name__ == "__main__":
    import time
    t0 = time.perf_counter()
    res = evaluate_all_assets_dual_track(REPO_ROOT, include_backtest=True)
    dt = time.perf_counter() - t0
    print(f"Evaluated in {dt:.3f}s")
    print("SUMMARY:", json.dumps(res["summary"], ensure_ascii=False, indent=2))
    print("GOLD:", res["core_markets"]["gold"]["mode"], res["core_markets"]["gold"]["combined_label"])
    for k, m in res["core_markets"].items():
        print(f"  MARKET {k}: L={m['left_score']} ({m['left_badge']}) | R={m['right_score']} ({m['right_badge']}) -> {m['combined_label']}")
    print("TOP LEFT STOCKS:", [(s["market"], s["code"], s["name"], s["left_score"], s["left_badge"], s["left_triggers"][:2]) for s in res["highlights"]["top_left_stocks"][:8]])
    print("TOP LEFT SECTORS:", [(s["market_label"], s["name"], s["left_score"], s["left_badge"]) for s in res["highlights"]["top_left_sectors"][:6]])
    print("TOP LEFT COMMODITIES:", [(c["id"], c["name"], c["left_score"], c["left_badge"], c["cot_percentile"]) for c in res["highlights"]["top_left_commodities"][:6]])
    print("BLOCKED TRAPS:", res["highlights"]["blocked_traps"][:8])
    print("PIT BACKTEST:", json.dumps(res["pit_backtest"], ensure_ascii=False, indent=2))

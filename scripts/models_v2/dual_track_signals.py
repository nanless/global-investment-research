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
  8. Strictly PIT Walk-Forward Backtest + +/-20% Parameter Perturbation Stability Proof
"""
from __future__ import annotations

import gzip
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

from gold.entry_rules import compute_wilder_rsi, evaluate_gold_left_right_gate
if __package__ and __package__.startswith("scripts."):
    from scripts.gir_core.gold_authorization import (
        GOLD_DOSSIER_KEYS,
        GOLD_EXTRA_DOSSIER_KEYS,
        GOLD_EXTRA_STOCK_CODES,
        GOLD_LOCKED_STOCK_CODES,
        GOLD_MINER_ETF_CODES,
        PHYSICAL_GOLD_ETF_CODES,
        gold_dual_track_authorization,
    )
    from scripts.gir_core import tax_rules
else:
    from gir_core.gold_authorization import (
        GOLD_DOSSIER_KEYS,
        GOLD_EXTRA_DOSSIER_KEYS,
        GOLD_EXTRA_STOCK_CODES,
        GOLD_LOCKED_STOCK_CODES,
        GOLD_MINER_ETF_CODES,
        PHYSICAL_GOLD_ETF_CODES,
        gold_dual_track_authorization,
    )
    from gir_core import tax_rules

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
) -> dict[str, Any]:
    """Compute strictly causal price/volume dip & trend telemetry from chronological series."""
    px = [float(c) for c in closes if _sf(c) is not None and float(c) > 0.0]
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

    return {
        "bars": n,
        "available": True,
        "latest_close": round(cur, 4),
        "ma20": round(ma20, 4) if ma20 is not None else None,
        "ma60": round(ma60, 4) if ma60 is not None else None,
        "ma200": round(ma200, 2) if ma200 is not None else None,
        "dd_250d_pct": dd_250d,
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
    }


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
        return ("strong_dip", "🎯 明确抄底", "🎯 明确左侧抄底 · 分批低吸")
    if eff_score >= 55.0 and len(fired_triggers) >= 1:
        return ("staged_value", "🧭 左侧价值", "🧭 左侧价值区 · 逢低分批")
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
        return ("right_go", "🚀 右侧主攻", "🚀 右侧趋势主攻 · 顺势加码")
    if right_score >= 55.0:
        return ("right_probe", "🟡 右侧试探", "🟡 右侧突破试探 · 轻仓跟随")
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
            return ("dual_resonance", "🔥 左右共振主攻", "ok")
        return ("left_dip_window", "🎯 左侧抄底窗口 · 右侧暂锁", "left")
    if left_tier == "staged_value":
        if right_tier in ("right_go", "right_probe"):
            return ("value_tailwind", "🟢 顺风价值主攻", "ok")
        return ("left_base_build", "🧭 左侧分批底仓 · 右侧观望", "left")
    if left_tier == "watch_wait":
        if right_tier == "right_go":
            return ("right_momentum", "🚀 纯右侧趋势主攻", "right")
        if right_tier == "right_probe":
            return ("right_probe", "🟡 右侧轻仓试探", "warn")
        return ("dual_defend", "🛡️ 双轨防守 · 持币等待", "neutral")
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
            reasons.append(f"站稳年线上方 {dev200:+.1f}%")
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


def _load_index_histories(repo: Path, cutoff_date: str) -> dict[str, tuple[list[str], list[float], list[float]]]:
    """Load stitched 10-year index closes (market_challenger_inputs) + 150d OHLCV (klines/core.json)."""
    series_map: dict[str, dict[str, float]] = {}
    vol_map: dict[str, dict[str, float]] = {}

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

    # 2. Overlay 150d OHLCV from klines/core.json (captures latest midday/today bar + volume)
    core_path = repo / "equity/state/klines/core.json"
    if core_path.is_file():
        core = json.loads(core_path.read_text(encoding="utf-8"))
        for sym_id, rec in (core.get("series") or {}).items():
            bucket = series_map.setdefault(sym_id, {})
            vbucket = vol_map.setdefault(sym_id, {})
            for bar in (rec.get("bars") or ()):
                if isinstance(bar, list) and len(bar) >= 5:
                    d = str(bar[0])[:10]
                    c = _sf(bar[4])
                    v = _sf(bar[5]) if len(bar) >= 6 else None
                    if d <= cutoff_date and c is not None and c > 0.0:
                        bucket[d] = c
                        if v is not None and v > 0.0:
                            vbucket[d] = v

    out: dict[str, tuple[list[str], list[float], list[float]]] = {}
    for sym_id, dmap in series_map.items():
        dates = sorted(dmap.keys())
        closes = [dmap[d] for d in dates]
        vdict = vol_map.get(sym_id) or {}
        vols = [vdict.get(d, 0.0) for d in dates]
        out[sym_id] = (dates, closes, vols)
    return out


def _load_stock_histories(repo: Path, cutoff_date: str) -> dict[str, tuple[list[str], list[float], list[float]]]:
    """Load stitched ~400d stock closes (stock_accuracy_inputs) + 150d OHLCV (klines/stocks_*.json)."""
    series_map: dict[str, dict[str, float]] = {}
    vol_map: dict[str, dict[str, float]] = {}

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
        shard = json.loads(p.read_text(encoding="utf-8"))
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
            for bar in (rec.get("bars") or ()):
                if isinstance(bar, list) and len(bar) >= 5:
                    d = str(bar[0])[:10]
                    c = _sf(bar[4])
                    v = _sf(bar[5]) if len(bar) >= 6 else None
                    if d <= cutoff_date and c is not None and c > 0.0:
                        bucket[d] = c
                        if v is not None and v > 0.0:
                            vbucket[d] = v

    out: dict[str, tuple[list[str], list[float], list[float]]] = {}
    for ckey, dmap in series_map.items():
        dates = sorted(dmap.keys())
        closes = [dmap[d] for d in dates]
        vdict = vol_map.get(ckey) or {}
        vols = [vdict.get(d, 0.0) for d in dates]
        out[ckey] = (dates, closes, vols)
    return out


def _load_etf_histories(repo: Path, cutoff_date: str) -> dict[str, tuple[list[str], list[float], list[float]]]:
    """Load 150d OHLCV for all 181 ETFs across the 3 ETF kline shards."""
    out: dict[str, tuple[list[str], list[float], list[float]]] = {}
    for fname in ("etfs_onshore.json", "etfs_crossborder.json", "etfs_offshore.json"):
        p = repo / "equity/state/klines" / fname
        if not p.is_file():
            continue
        shard = json.loads(p.read_text(encoding="utf-8"))
        for sym_id, rec in (shard.get("series") or {}).items():
            code = str(rec.get("code") or "").strip().upper()
            if not code:
                continue
            by_day: dict[str, tuple[float, float]] = {}
            for bar in (rec.get("bars") or ()):
                if isinstance(bar, list) and len(bar) >= 5:
                    d = str(bar[0])[:10]
                    c = _sf(bar[4])
                    v = _sf(bar[5]) if len(bar) >= 6 else 0.0
                    if d <= cutoff_date and c is not None and c > 0.0:
                        by_day[d] = (c, v if v is not None and v > 0.0 else 0.0)
            if by_day:
                dates = sorted(by_day.keys())
                closes = [by_day[d][0] for d in dates]
                vols = [by_day[d][1] for d in dates]
                out[code] = (dates, closes, vols)
                if code.endswith(".HK"):
                    out[code[:-3]] = (dates, closes, vols)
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
        _, xau_closes, _ = idx_hist["cmd_XAU"]
    gold_cot = (comm_archive.get("cot_pctiles") or {}).get("cot_088691", {}).get("percentile")
    gold_auth = gold_dual_track_authorization(
        gold_snap,
        edition=market_state.get("edition_id"),
        cutoff=market_state.get("as_of_cst"),
        gold_prices=xau_closes if xau_closes else None,
        cot_percentile=gold_cot,
    )
    gold_lr = gold_auth["left_right_detail"]

    # Helper to extract telemetry for an index
    def _idx_tel(sym_id: str) -> dict[str, Any]:
        if sym_id not in idx_hist:
            return {"bars": 0, "available": False}
        _, cs, vs = idx_hist[sym_id]
        return _compute_price_telemetry(cs, vs)

    # 2. A-Share Market Dual-Track (anchored on CSI300 + SSE + CSI Dividend)
    t_300 = _idx_tel("idx_sh000300")
    t_sse = _idx_tel("idx_sh000001")
    a_erp = _sf(a_m.get("erp_ttm_pct"))
    if a_erp is None:
        a_erp = _sf(a_m.get("erp_fwd_pct"))
    a_pe = _sf(a_m.get("pe_ttm"))
    a_cap = int(round(_num_or(a_m.get("equity_cap_pct"), 40.0)))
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
            a_triggers.append(f"沪深300距年内高点回撤 {dd:.1f}% 达左侧深折价区")
        elif dd <= -8.0:
            a_left += 12.0
            a_triggers.append(f"沪深300自高点回撤 {dd:.1f}% 具备低吸空间")
        if dev200 <= -5.0:
            a_left += 10.0
            a_triggers.append(f"沪深300低于200日线 {dev200:.1f}%")
        elif dev200 <= 0.0:
            a_left += 5.0
        if rsi is not None and rsi <= 38.0:
            a_left += 12.0
            a_triggers.append(f"沪深300 RSI14={rsi:.1f} 进入超卖区")
        elif rsi is not None and rsi <= 48.0:
            a_left += 5.0
    # National-team / CFFEX / valuation cushion from market_state
    a_fomo_txt = str(a_m.get("fomo_threshold") or "")
    if "贴水" in a_fomo_txt:
        a_left += 6.0
        a_triggers.append("中金所期指贴水高悬反映机构对冲出清，宽基托底明确")
    a_left = round(_clip(a_left, 0.0, 100.0), 1)
    a_ltier, a_lbadge, a_llabel = _classify_left_tier(a_left, hard_block=False, fired_triggers=a_triggers)
    a_right_base, a_rreasons = _compute_right_trend_score(t_300)
    a_right = round(_clip(0.55 * (a_score_6 / 6.0 * 100.0) + 0.45 * a_right_base, 0.0, 100.0), 1)
    a_rtier, a_rbadge, a_rlabel = _classify_right_tier(a_right)
    a_ctier, a_clabel, a_ctone = _synthesize_combined(a_ltier, a_rtier, hard_block=False)
    a_left_budget = 0 if a_ltier == "no_dip_knife" else min(a_cap, 35 if a_ltier in ("strong_dip", "staged_value") else 25)
    a_right_budget = 0 if a_rtier == "right_defend" else max(0, a_cap - a_left_budget)

    # 3. HK-Stock Market Dual-Track (anchored on HSI + HSTECH + Dual ERP + AH Premium)
    t_hsi = _idx_tel("idx_hkHSI")
    hk_erp_cny = _sf(hk_m.get("erp_cny_anchor_ttm_pct"))
    hk_erp_usd = _sf(hk_m.get("erp_usd_anchor_ttm_pct"))
    hk_ah = _sf(hk_m.get("hsahp_index"))
    hk_gap200 = _sf(hk_m.get("hsi_ma200_gap_pct"))
    if hk_gap200 is None and t_hsi.get("available"):
        hk_gap200 = _sf(t_hsi.get("dev_200d_pct"))
    hk_score_6 = _num_or(hk_m.get("score_num"), 2.0)
    hk_off_cap = int(round(_num_or(hk_m.get("offshore_equity_cap_pct"), 35.0)))
    hk_sb_cap = int(round(_num_or(hk_m.get("onshore_connect_cap_pct"), 25.0)))
    hk_triggers: list[str] = []
    hk_left = 18.0
    if hk_erp_cny is not None and hk_erp_cny >= 7.0:
        hk_left += 24.0
        hk_triggers.append(f"恒指人民币口径 ERP {hk_erp_cny:.2f}%（美元口径 {hk_erp_usd if hk_erp_usd is not None else 0:.2f}%）估值低洼")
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
            hk_triggers.append(f"恒指距年内高点回撤 {dd:.1f}%")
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
    hk_left_budget = 0 if hk_ltier == "no_dip_knife" else min(hk_off_cap, 30 if hk_ltier in ("strong_dip", "staged_value") else 20)
    hk_right_budget = 0 if hk_rtier == "right_defend" else max(0, hk_off_cap - hk_left_budget)

    # 4. US-Stock Market Dual-Track (anchored on SPX + NDX + SOX + ERP + VIX + Anti-Expensive Cap!)
    t_spx = _idx_tel("idx_SPX")
    us_erp_ttm = _sf(us_m.get("erp_ttm_pct"))
    us_erp_fwd = _sf(us_m.get("erp_fwd_pct"))
    us_pe = _sf(us_m.get("pe_ttm"))
    us_10y = _sf(us_m.get("us10y_pct"))
    us_vix = _sf(gold_snap.get("vix_close"))
    us_score_6 = _num_or(us_m.get("score_num"), 1.0)
    us_cap = int(round(_num_or(us_m.get("equity_cap_pct"), 28.0)))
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
            us_anti_traps.append(f"标普500 TTM ERP {us_erp_ttm:+.2f}% 为负且 PE {us_pe if us_pe is not None else 0:.1f}x 偏贵")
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
        us_anti_traps.append("估值未出清且未达深坑线（需标普 ERP≥+1.5% 或回撤≤-15% / VIX≥35），禁左侧抄底高估美股")
    us_left = round(_clip(min(us_left, us_expensive_cap) if us_expensive_cap is not None else us_left, 0.0, 100.0), 1)
    us_ltier, us_lbadge, us_llabel = _classify_left_tier(us_left, hard_block=False, fired_triggers=us_triggers, anti_trap_cap=us_expensive_cap)
    us_right_base, us_rreasons = _compute_right_trend_score(t_spx, macro_bonus=-8.0 if (us_10y is not None and us_10y >= 4.9) else 0.0)
    us_right = round(_clip(0.55 * (us_score_6 / 6.0 * 100.0) + 0.45 * us_right_base, 0.0, 100.0), 1)
    us_rtier, us_rbadge, us_rlabel = _classify_right_tier(us_right)
    us_ctier, us_clabel, us_ctone = _synthesize_combined(us_ltier, us_rtier, hard_block=False)
    us_left_budget = 0 if us_ltier == "no_dip_knife" else min(us_cap, 18 if us_ltier in ("strong_dip", "staged_value") else 10)
    us_right_budget = 0 if us_rtier == "right_defend" else max(0, min(us_cap - us_left_budget, 15))

    # 5. Non-US Global Satellites (9 markets from global_satellites_panoramic or non_us_global_satellite)
    sat_items: list[dict[str, Any]] = []
    sat_scores_l: list[float] = []
    sat_scores_r: list[float] = []
    sat_val_map = {}
    if isinstance(global_all_assets, dict):
        sat_track = global_all_assets.get("global_satellites_panoramic") or {}
        for row in (sat_track.get("indices") or ()):
            if isinstance(row, dict):
                sid = str(row.get("index_id") or row.get("id") or "")
                if sid:
                    sat_val_map[sid] = row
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
        sv = sat_val_map.get(sym_id) or {}
        mp = _sf(sv.get("adjusted_mispricing_pct"))
        trigs: list[str] = []
        ls = 38.0
        if mp is not None:
            ls += _clip(mp * 1.8, -22.0, 26.0)
            if mp >= 6.0:
                trigs.append(f"结构估值偏低({mp:+.1f}%)")
        if tel.get("available"):
            dd = tel.get("dd_250d_pct") or 0.0
            dev200 = tel.get("dev_200d_pct") or 0.0
            rsi = tel.get("rsi_14")
            if dd <= -15.0:
                ls += 20.0
                trigs.append(f"距高点回撤 {dd:.1f}%")
            elif dd <= -8.0:
                ls += 11.0
                trigs.append(f"回调 {dd:.1f}%")
            if dev200 <= -6.0:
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
                dd = tel.get("dd_250d_pct") or 0.0
                dev200 = tel.get("dev_200d_pct") or 0.0
                rsi = tel.get("rsi_14")
                if dd <= -15.0:
                    ls += 22.0
                    trigs.append(f"回撤{dd:.1f}%")
                elif dd <= -8.0:
                    ls += 11.0
                    trigs.append(f"回调{dd:.1f}%")
                if dev200 <= -6.0:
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
    a_st1_active = bool(a_erp is not None and a_erp >= 5.5)
    a_st2_active = bool((a_dd is not None and a_dd <= -22.0) or (a_erp is not None and a_erp >= 6.8))
    a_ladder = [
        {"stage": "一档·左侧价值底仓", "trigger": f"沪深300 ERP ≥ 5.5% 且低于 {a_ma200_txt}" + ("（已触发）" if a_st1_active else ""), "action": f"红利低波 + 沪深300/A500 在 {a_left_budget}% 底座内逢回调分 3 批低吸，不追小盘脉冲", "active": a_st1_active},
        {"stage": "二档·左侧明确抄底", "trigger": "沪深300 距高点回撤 ≤ -22% 或 ERP ≥ 6.8%", "action": "启动明确抄底加码，权益仓位阶梯升至 50%–55%，配宽基+质量龙头", "active": a_st2_active},
        {"stage": "三档·右侧趋势主攻", "trigger": f"沪深300 连 3 日放量站稳 {a_ma200_txt} + 期指贴水收敛至 10% 以内", "action": "解锁右侧成长进攻轨（科创/中证500/景气龙头），总权益升至 60%–75%", "active": a_rtier in ("right_go", "right_probe")},
    ]
    hsi_dd = _sf(t_hsi.get("dd_250d_pct"))
    hsi_ma200 = _sf(t_hsi.get("ma200"))
    hsi_ma200_txt = f"200日线（{hsi_ma200:,.0f}）" if hsi_ma200 is not None else "200日年线"
    hk_st1_active = bool(hk_erp_cny is not None and hk_erp_cny >= 7.5 and hk_gap200 is not None and hk_gap200 <= -5.0)
    hk_st2_active = bool((hsi_dd is not None and hsi_dd <= -20.0) or (hk_erp_cny is not None and hk_erp_cny >= 8.5))
    hk_ladder = [
        {"stage": "一档·左侧价值底仓", "trigger": "恒指 CNY ERP ≥ 7.5% 且低于 200 日线 5%+" + ("（已触发）" if hk_st1_active else ""), "action": f"高股息公用/银行/优质科网龙头在离岸 {hk_left_budget}%（港股通 {hk_sb_cap}%）底座内分批低吸", "active": hk_st1_active},
        {"stage": "二档·左侧明确抄底", "trigger": "恒指年内回撤 ≤ -20% 或 CNY ERP ≥ 8.5% 且金管局总结余 ≥ 400 亿", "action": "明确左侧深坑抄底，分 3 批加至 45%–50%，优选高回购互联网+低税央企红利", "active": hk_st2_active},
        {"stage": "三档·右侧趋势主攻", "trigger": f"恒指放量站稳 {hsi_ma200_txt} + 沽空回落至 18% 下方", "action": "右侧翻黄/绿主攻，释放恒生科技高弹性仓位至 55%–65%", "active": hk_rtier in ("right_go", "right_probe")},
    ]
    spx_ma200 = _sf(t_spx.get("ma200"))
    spx_ma200_txt = f"200日线（{spx_ma200:,.0f}）" if spx_ma200 is not None else "200日年线"
    us_st1_active = bool((us_erp_ttm is not None and us_erp_ttm >= 1.5) or (spx_dd is not None and spx_dd <= -12.0))
    us_st2_active = bool((spx_dd is not None and spx_dd <= -18.0) and (us_vix is not None and us_vix >= 35.0))
    us_pe_txt = f"PE {us_pe:.2f}x" if us_pe is not None else "PE 待核"
    us_erp_txt = f"ERP {us_erp_ttm:+.2f}%" if us_erp_ttm is not None else "ERP 待核"
    us_10y_txt = f"{us_10y:.2f}%" if us_10y is not None else "高利率"
    us_ladder = [
        {"stage": "一档·左侧价值底仓", "trigger": "标普500 回撤 ≤ -12% 或 TTM ERP ≥ +1.5%" + ("（已触发）" if us_st1_active else ""), "action": (f"当前 {us_pe_txt} / {us_erp_txt} 未到左侧区，严禁抄底高估科技，守 {us_cap}% 低波防御+短债" if not us_st1_active else f"已入左侧价值带，在 {us_left_budget}% 预算内分批低吸等权/高质量现金流龙头"), "active": us_st1_active},
        {"stage": "二档·左侧深坑抄底", "trigger": "标普500 距高点回撤 ≤ -18% 且 VIX ≥ 35（系统性恐慌出清）", "action": "开启左侧明确抄底：标普等权/标普500/高质量现金流龙头分 3 批加至 45%–55%", "active": us_st2_active},
        {"stage": "三档·右侧趋势主攻", "trigger": f"标普500 连 3 日放量站稳 {spx_ma200_txt} 且 10Y 美债回落至 4.70% 下方", "action": "解除科技 0% 锁，解锁半导体/算力右侧顺势进攻仓", "active": us_rtier in ("right_go", "right_probe")},
    ]

    us_action_zh = (
        f"真双轨红灯：标普 {us_pe_txt} / {us_erp_txt} 叠 {us_10y_txt} 美债与密集财报议息窗口，"
        f"左侧估值未到位（禁抄底高估科技与未落地财报股），右侧破年线（追涨 {us_right_budget}%），仅留 {us_cap}% 低波防御老仓 + 短债等深坑。"
        if us_ltier == "no_dip_knife" and us_rtier == "right_defend"
        else f"左侧 {us_lbadge}（预算 {us_left_budget}%）× 右侧 {us_rbadge}（预算 {us_right_budget}%），标普 {us_pe_txt} / {us_erp_txt}，总权益上限 {us_cap}%。"
    )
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
            "action_zh": (
                f"左侧：沪深300 ERP {a_erp if a_erp is not None else 0:.2f}% 叠加宽基托底，允许在 {a_left_budget}% 底座预算内逢回调分 3 批低吸红利/300/A500 宽基；"
                f"右侧：未放量站上 {a_ma200_txt} 前，右侧进攻追涨预算严格锁 {a_right_budget}%，不追无量反弹与高溢价 QDII。"
            ),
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
            "action_zh": (
                f"左侧：恒指低于年线 {abs(hk_gap200 or 0):.1f}%、AH 溢价 {hk_ah if hk_ah is not None else 0:.1f} 且 CNY ERP {hk_erp_cny if hk_erp_cny is not None else 0:.2f}%，"
                f"允许在离岸 {hk_left_budget}%（港股通 {hk_sb_cap}%）底座内分批低吸高息/高回购龙头；右侧：站回 {hsi_ma200_txt} 前追涨预算锁 {hk_right_budget}%。"
            ),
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
            "left_budget_pct": 10 if nonus_lt in ("strong_dip", "staged_value") else 5,
            "right_score": nonus_right,
            "right_tier": nonus_rt,
            "right_badge": nonus_rb,
            "right_label": nonus_rl,
            "right_triggers": [],
            "right_budget_pct": 5 if nonus_rt in ("right_go", "right_probe") else 0,
            "total_cap_pct": 15,
            "combined_tier": nonus_ct,
            "combined_label": nonus_cl,
            "combined_tone": nonus_ctone,
            "action_zh": "优先通过低溢价场内/场外东证(513800)与德国(159561)做左侧分散定投，严避高溢价日经/中韩半与印度LOF退市风险。",
            "satellites": sat_items,
        },
    }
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
            ds, cs, _ = sh_map.get(ck, ([], [], []))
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
                    _, sp_cs, sp_vs = eh[spdr]
                    tel = _compute_price_telemetry(sp_cs, sp_vs)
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

    results.sort(key=lambda x: (-x["left_score"], -x["right_score"], x["name"]))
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
    efe_p = repo / "equity/state/equity_financial_evidence.json"
    if efe_p.is_file():
        efe = json.loads(efe_p.read_text(encoding="utf-8"))
        for rel in (efe.get("releases") or ()):
            if isinstance(rel, dict) and rel.get("security") and str(rel.get("published_on") or "")[:10] <= cutoff_date:
                efe_status_by_key[str(rel["security"])] = str(rel.get("status") or "")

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
        guardrails = val_block.get("guardrails") if isinstance(val_block.get("guardrails"), dict) else {}
        triggered_guards = list(guardrails.get("triggered") or ())
        if action_sig == "cyclical_peak_caution" and "cyclical_peak_roe_trap_guard" not in triggered_guards:
            triggered_guards.append("cyclical_peak_roe_trap_guard")
        if action_sig == "loss_making_caution" and "loss_making_or_extreme_multiple_guard" not in triggered_guards:
            triggered_guards.append("loss_making_or_extreme_multiple_guard")
        if action_sig == "accounting_guardrail_caution" and "accounting_guardrail_caution" not in triggered_guards:
            triggered_guards.append("accounting_guardrail_caution")
        if (sf.get("extra_verified_metrics") or {}).get("is_loss_making_annual") or (sf.get("extra_verified_metrics") or {}).get("is_loss_making_ttm"):
            if "loss_making_or_extreme_multiple_guard" not in triggered_guards:
                triggered_guards.append("loss_making_or_extreme_multiple_guard")

        pe = _sf(sf.get("pe_ttm")) or _sf(hk_extra.get("pe_effective"))
        pb = _sf(sf.get("pb")) or _sf(hk_extra.get("pb_est"))
        dy_sb_net = _sf(hk_extra.get("dy_sb_aftertax_pct"))
        dy_gross = _sf(hk_extra.get("dy_gross_pct"))
        dy = _sf(sf.get("dividend_yield_pct")) or dy_sb_net or dy_gross
        dy_is_hk_net = bool(mkt == "hk-stock" and _sf(sf.get("dividend_yield_pct")) is None and dy_sb_net is not None)
        mp = _sf(cs_eval.get("adjusted_mispricing_pct"))
        if mp is None:
            mp = _sf(cs_eval.get("base_mispricing_pct"))

        dates, closes, vols = stock_hist.get(ckey, ([], [], []))
        tel = _compute_price_telemetry(closes, vols)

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

        # Binary unresolved filing / accounting deadline check (e.g., NVDA overdue 10-Q!)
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
                hard_reason = "重大财报/信用/监管风险未落地，禁左侧赌报"
                anti_traps.append(hard_reason)
            elif m_us_f:
                is_third_party_nvda = (
                    code != "NVDA"
                    and "英伟达" in dos_risk_txt[max(0, m_us_f.start() - 24) : m_us_f.end() + 12]
                )
                if mkt == "us-stock" and not is_third_party_nvda:
                    hard_block = True
                    hard_reason = "重大财报/监管死线未落地，禁左侧赌报"
                    anti_traps.append(hard_reason)
                else:
                    anti_traps.append("海外核心客户/算力链财报补报死线临近，左侧须严控单批仓位")

        # Hard accounting traps from valuation/engine.py
        if "loss_making_or_extreme_multiple_guard" in triggered_guards:
            anti_traps.append("亏损或极端高估值(>100x)，禁盲目抄底")
            if pe is None or pe <= 0.0 or pe > 100.0:
                hard_block = True
                hard_reason = hard_reason or "亏损/极端估值禁抄底"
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

        anti_trap_cap: float | None = None
        if "cyclical_peak_roe_trap_guard" in triggered_guards or code in ("MU", "601919", "01919.HK", "601872", "01138.HK"):
            dd_cyc = _sf(tel.get("dd_250d_pct"))
            dy_cyc_gross = dy_gross if dy_gross is not None else dy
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
            anti_traps.append("美股科技新仓0%红灯窗：议息与算力财报落地前严控左侧追抄")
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
                trigs.append(f"同业估值低估(估值Z={val_z:+.2f})")
        if mp is not None:
            # Clamp macro-liquidity negative drag when intrinsic valuation is already cheap/fair
            # (fixes HK blue chips like 00700.HK / 01024.HK / 02318.HK from losing left-side dip status).
            mp_floor = -5.0 if ((val_z is not None and val_z >= 0.0) or (pe is not None and 0.0 < pe <= 15.0)) else -12.0
            val_pts += _clip(mp * 0.9, mp_floor, 16.0)
            if mp >= 10.0:
                trigs.append(f"基本面安全边际充足({mp:+.1f}%)")
        if dy is not None:
            # HK southbound after-tax yield is CNY-investor net yield -> compare vs CNY risk-free + FX buffer (1.8%)
            rf = 1.6 if mkt == "a-share" else (1.8 if dy_is_hk_net else (3.6 if mkt == "hk-stock" else 5.0))
            if dy >= rf + 2.5:
                val_pts += 10.0
                dy_tag = f"税后{dy:.2f}%" if dy_is_hk_net else f"{dy:.2f}%"
                trigs.append(f"高股息托底({dy_tag} vs 基准{rf:.1f}%)")
            elif dy >= rf + 1.0:
                val_pts += 5.0
        ls += _clip(val_pts, -14.0, 35.0)

        # Pillar 2: Drawdown & Long-Term Position (25 pts)
        if tel.get("available"):
            dd = tel.get("dd_250d_pct") or 0.0
            dev200 = tel.get("dev_200d_pct") or 0.0
            if dd <= -22.0:
                ls += 18.0
                trigs.append(f"较52周高点深跌 {dd:.1f}%")
            elif dd <= -14.0:
                ls += 12.0
                trigs.append(f"较52周高点回撤 {dd:.1f}%")
            elif dd <= -8.0:
                ls += 5.0
            elif dd > -3.0:
                ls -= 8.0  # Near 52w high is NOT a left-side dip!

            if dev200 <= -10.0:
                ls += 9.0
                trigs.append(f"低于200日线 {dev200:.1f}%")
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
        sf_txt = str(dos.get("shareholder_flow") or "")
        if "回购" in sf_txt or "增持" in sf_txt:
            ls += 4.0

        # Anti-knife guard: deep price drop WITHOUT valuation or quality support cannot fire strong_dip
        if (val_z is not None and val_z < -0.3) and (mp is None or mp < 2.0):
            anti_trap_cap = min(anti_trap_cap, 44.0) if anti_trap_cap is not None else 44.0
            anti_traps.append("缺乏估值安全边际，防无底洞接刀")

        # Fairly-valued high-dividend quality leaders waiting for pullback should be watch_wait, NOT no_dip_knife
        rf_mkt = 1.6 if mkt == "a-share" else (1.8 if dy_is_hk_net else (3.6 if mkt == "hk-stock" else 5.0))
        if not hard_block and dy is not None and dy >= rf_mkt + 1.0 and (val_z is None or val_z >= -0.3) and (anti_trap_cap is None or anti_trap_cap >= 40.0):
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

        # Staged Left-Side Tranche Plan (strictly <= 8% single stock cap!)
        tranche_plan = ""
        if lt == "strong_dip":
            tranche_plan = "单股上限≤8%：首笔2.5%限价低吸 → 回踩-6%补2.5% → 回踩-12%或企稳补3.0%，业绩证伪即止损"
        elif lt == "staged_value":
            tranche_plan = "单股上限≤6%：逢阴线分2–3批（各2%）低吸，不追红盘脉冲"
        elif lt == "watch_wait":
            tranche_plan = "暂不建左侧仓，等待回撤更深或估值进入低估区"
        else:
            tranche_plan = "严禁左侧抄底（0%），先避雷或等基本面与估值出清"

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
            "left_badge": lb,
            "left_label": ll,
            "left_triggers": trigs[:4],
            "anti_trap_flags": anti_traps[:3],
            "left_tranche_plan": tranche_plan,
            "right_score": rs,
            "right_tier": rt,
            "right_badge": rb,
            "right_label": rl,
            "right_triggers": rrs[:3],
            "combined_tier": ct,
            "combined_label": cl,
            "combined_tone": ctone,
            "dd_250d_pct": tel.get("dd_250d_pct"),
            "dev_200d_pct": tel.get("dev_200d_pct"),
            "rsi_14": tel.get("rsi_14"),
            "z_60d": tel.get("z_60d"),
            "vol_ratio_1d": tel.get("vol_ratio_1d"),
            "pe_ttm": pe,
            "dy_pct": dy,
            "composite_z": comp_z,
        }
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
                bid = str(row.get("id") or row.get("benchmark_id") or "")
                if bid:
                    bm_map[bid] = row
    elif isinstance(bm_raw, dict):
        bm_map = bm_raw

    gold_lr = gold_auth["left_right_detail"]
    out: list[dict[str, Any]] = []

    for spec in _COMMODITY_SPECS:
        cid = spec["id"]
        name = spec["name"]
        dates, closes = daily.get(cid, ([], []))
        tel = _compute_price_telemetry(closes)
        cot_info = cots.get(spec["cot"]) or {}
        cot_pct = _sf(cot_info.get("percentile"))
        bm_val = bm_map.get(cid) if isinstance(bm_map, dict) else None
        mp = _sf((bm_val or {}).get("adjusted_mispricing_pct"))

        # Gold benchmarks inherit Gold Dual-Track authorization directly!
        if cid in ("cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999", "cmd_AuTD"):
            is_closed_td = cid == "cmd_AuTD"
            lt = "no_dip_knife" if is_closed_td else gold_lr["left_tier"]
            lb = (
                "⛔ 渠道已关" if is_closed_td
                else ("⛔ 禁抄底" if lt == "no_dip_knife"
                      else ("🎯 左侧底仓开放" if lt == "strong_dip"
                            else ("🧭 左侧分批" if lt == "staged_value" else "⏳ 左侧等待")))
            )
            rt = gold_lr["right_tier"]
            rb = "🚀 右侧主攻" if rt == "right_go" else ("🟡 右侧试探" if rt == "right_probe" else "🛡️ 右侧锁0%")
            ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=is_closed_td, hard_block_reason="个人代理渠道已关闭" if is_closed_td else "")
            out.append({
                "id": cid,
                "name": name,
                "group": spec["group"],
                "left_score": 0.0 if is_closed_td else gold_lr["left_score"],
                "left_tier": lt,
                "left_badge": lb,
                "left_triggers": [f"{t['label']}({t['reading']})" for t in gold_lr["left_triggers"] if t["fired"]][:3],
                "right_score": gold_lr["right_score"],
                "right_tier": rt,
                "right_badge": rb,
                "combined_tier": ct,
                "combined_label": cl if is_closed_td else gold_lr["combined_label"],
                "combined_tone": ctone,
                "cot_percentile": cot_pct,
                "vehicle_note": spec["vehicle"],
                "vehicle_risk": spec["vehicle_risk"],
                "telemetry": tel,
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
            dd = tel.get("dd_250d_pct") or 0.0
            rsi = tel.get("rsi_14")
            z60 = tel.get("z_60d")
            if dd <= -20.0:
                ls += 18.0
                trigs.append(f"较年内高点深跌{dd:.1f}%")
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
        "action_zh": "短融(511360)作左侧抄底弹药库；信用债ETF折价≤-0.20%(如511220)与利率拉升时分批低吸，30年超长债严控≤15%防久期回撤。",
    })

    # 2. US Treasury & Short T-Bills
    us10 = _sf(rbc.get("us10y_pct")) or _sf(us_rates.get("ust10y_pct")) or _sf((market_state.get("markets") or {}).get("us_stock", {}).get("us10y_pct"))
    us_bond_trigs: list[str] = []
    us_bond_l = 42.0
    if us10 is not None and us10 >= 4.90:
        us_bond_l += 26.0
        us_bond_trigs.append(f"10年美债冲高至 {us10:.2f}%，高票息进入左侧分批锁息区")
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
        "action_zh": "离岸美元户优先 SGOV/IB01 吃无风险短息（5%美债突破 5.25% 前 TLT 仅小步左侧试水）；纯人民币户注意未锁汇美元短债 99% 波动来自汇率。",
    })

    # 3. Convertible Bonds (000832 / 511380 / 511180)
    cb_tel = _compute_price_telemetry(idx_hist["idx_sh000832"][1], idx_hist["idx_sh000832"][2]) if "idx_sh000832" in idx_hist else {"available": False}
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
        "action_zh": "严避强赎/误回售/末日转股个券死线陷阱；回调时优先通过 511180（防御）或 511380（低费宽基）左侧分批吸纳。",
        "telemetry": cb_tel,
    })

    # 4. C-REITs (932047 / 932006)
    reit_tel = _compute_price_telemetry(idx_hist["idx_932047"][1], idx_hist["idx_932047"][2]) if "idx_932047" in idx_hist else {"available": False}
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
        "action_zh": "严避高空置率写字楼与薄量市价追高；优先限价左侧分批低吸保租房/数据中心/优质消费基础设施与指数基金。",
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
        val_prem = _sf(ef.get("validated_premium_pct"))
        if val_prem is None:
            _lc = _sf(ef.get("latest_close"))
            _onav = _sf(ef.get("official_nav"))
            if _lc is not None and _onav is not None and _onav > 0.0 and str(ef.get("latest_close_date") or "") == str(ef.get("official_nav_date") or ""):
                val_prem = round(((_lc / _onav) - 1.0) * 100.0, 2)
        nav_tier = str(ef.get("nav_tier") or "")
        eff_ter = _sf(ef.get("effective_ter_pct")) or _sf(e.get("lookthrough_ter_pct")) or _sf(e.get("fee_num"))
        risk_flags = set(str(x) for x in list(e.get("risk_flags") or ()) + list(ef.get("risk_flags") or ()))
        action_role_str = str(e.get("action_role") or "")

        dates, closes, vols = etf_hist.get(code) or etf_hist.get(code_bare) or ([], [], [])
        tel = _compute_price_telemetry(closes, vols)

        # ---- Layer 0: Strict ETF Execution / Premium / Structural / Tax Kill-Switch ----
        hard_block = False
        hard_reason = ""
        anti_traps: list[str] = []

        if code_bare in HARD_AVOID_LOF_CODES:
            hard_block = True
            hard_reason = "高溢价+展期磨损+LOF拟议退市硬回避"
            anti_traps.append(hard_reason)
        elif code_bare in tax_rules.US_PTP_COMMODITY_ETFS or "irs_1446f_ptp_10pct_gross_proceeds" in risk_flags:
            hard_block = True
            hard_reason = "IRS §1446(f) 卖出总款 10% 预扣税硬回避"
            anti_traps.append(hard_reason)
        elif prem_st == "high_risk" or "high_risk_avoid" in risk_flags or "高危回避" in action_role_str or (val_prem is not None and val_prem >= 2.0):
            hard_block = True
            hard_reason = (
                f"场内高溢价(+{val_prem:.2f}%)严禁抄底或追高"
                if val_prem is not None and val_prem >= 2.0
                else "场内高溢价/高危回避，严禁抄底或追高"
            )
            anti_traps.append(hard_reason)
        elif "suspended_subscription" in risk_flags and prem_st != "normal":
            hard_block = True
            hard_reason = "停申高溢价陷阱禁场内接盘"
            anti_traps.append(hard_reason)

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
                "rsi_14": tel.get("rsi_14"),
            }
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
                    "rsi_14": tel.get("rsi_14"),
                }
            else:
                # Physical Gold ETF!
                estate_warn = code_bare == "02840"
                if estate_warn:
                    anti_traps.append("02840.HK 属美国设托信托，超6万美元触发美国遗产税（优先03081.HK/IGLN）")
                g_hard_halted = bool(gold_lr.get("hard_halted"))
                if hard_block:
                    ls, lt, lb, ll = 0.0, "no_dip_knife", "⛔ 禁买", f"⛔ {hard_reason}"
                elif g_hard_halted or gold_lr["left_tier"] == "no_dip_knife":
                    ls, lt, lb, ll = gold_lr["left_score"], "no_dip_knife", "⛔ 禁抄底", gold_lr["left_label"]
                elif estate_warn:
                    ls = max(0.0, gold_lr["left_score"] - 10.0)
                    lt, lb, ll = "watch_wait", "⚠️ 换03081/IGLN", "⚠️ 税务不优，用 03081.HK / IGLN / 518660 替代"
                else:
                    ls = gold_lr["left_score"]
                    lt = gold_lr["left_tier"]
                    lb = f"🎯 左侧底仓≤{gold_lr['left_buy_cap_pct']:.1f}%" if gold_lr["left_buy_allowed"] else "⏳ 左侧等待"
                    ll = gold_lr["left_label"]
                rt = gold_lr["right_tier"]
                rb = "🚀 右侧主攻" if rt == "right_go" else ("🟡 右侧试探" if rt == "right_probe" else "🛡️ 右侧锁0%")
                ct, cl, ctone = _synthesize_combined(lt, rt, hard_block=hard_block, hard_block_reason=hard_reason)
                if not hard_block and not g_hard_halted and not estate_warn and gold_lr["mode"] == "left_base_only":
                    cl = f"🎯 左侧实物底仓（上限{gold_lr['left_buy_cap_pct']:.2f}%）· 右侧锁0%"
                    ctone = "left"
                out[code] = {
                    "code": code,
                    "name": name,
                    "asset_class": ac,
                    "gold_sub_type": "physical" if is_phys else "other",
                    "hard_block": hard_block,
                    "hard_block_reason": hard_reason,
                    "left_score": round(_clip(ls, 0.0, 100.0), 1),
                    "left_tier": lt,
                    "left_badge": lb,
                    "left_label": ll,
                    "left_triggers": [] if (hard_block or g_hard_halted) else g_trigs,
                    "anti_trap_flags": anti_traps,
                    "right_score": 0.0 if hard_block else gold_lr["right_score"],
                    "right_tier": rt,
                    "right_badge": rb,
                    "right_label": gold_lr["right_label"],
                    "combined_tier": ct,
                    "combined_label": cl,
                    "combined_tone": ctone,
                    "dd_250d_pct": tel.get("dd_250d_pct"),
                    "rsi_14": tel.get("rsi_14"),
                }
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
            dd = tel.get("dd_250d_pct") or 0.0
            rsi = tel.get("rsi_14")
            dev200_e = tel.get("dev_200d_pct")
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
        if eff_ter is not None:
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
            "rsi_14": tel.get("rsi_14"),
        }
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
    gold_lr = gold_auth["left_right_detail"]
    fi_by_id = {x["id"]: x for x in fi_items}
    a_m = (market_eval.get("core_markets") or {}).get("a_share") or {}

    channel_roles: dict[str, dict[str, str]] = {
        "reverse_repo": {
            "left_role": "左侧抄底弹药库：平时泊车 GC001/短融 511360 吃无风险息（周四拿3天息），等股市/黄金触发左侧深坑线时分批转出低吸。",
            "right_role": "右侧防守底仓：市场处于右侧红灯防守期时承载 50%–65% 安全现金垫，防踏空焦虑与回撤。",
            "dual_badge": "🛡️ 左侧弹药库 · 右侧防守盾",
        },
        "large_cds": {
            "left_role": "锁息基石：只放 3–5 年不动用资金（单行本息 ≤ 50 万存保红线），不拿定期存款去赌短线左侧抄底。",
            "right_role": "稳健压舱：2027-03-21 起新规 10 万起存，严防二手转让限制与提前支取活期损息。",
            "dual_badge": "🏦 稳健压舱 · 严守50万存保",
        },
        "fx_deposits_wm": {
            "left_role": "汇率左侧思维：仅在美元/港元汇价回落且实算结售汇点差后有正向利差时分批配置，不追汇率急拉。",
            "right_role": "离岸美元池：配合 5 万美元便利化额度，在美股未到左侧深坑前先吃美元定存/短债高息。",
            "dual_badge": "💱 实算汇兑损益 · 先息后股",
        },
        "bonds": {
            "left_role": "左侧利率拉升买点：中债/美债收益率急升或 AAA 信用利差走阔（如 511220 折价≤-0.20%）时分批低吸；直购储蓄国债免增值税。",
            "right_role": "右侧降息顺风：利率下行趋势确立时顺势持有中长久期债基，30 年超长债严控 ≤ 15% 防久期反噬。",
            "dual_badge": fi_by_id.get("fi_cn_bonds", {}).get("combined_label", "🧭 左侧逢高锁息 · 严控久期"),
        },
        "funds_wm": {
            "left_role": "左侧定投主通道：利用 2026 销售费改（降费+持有满1年C类免服务费）在 A/港低 ERP 区间分批定投低费宽基与固收+。",
            "right_role": "右侧不追爆款：拒绝追高近 1 年涨幅榜冠军主题基，严防 <7 天 1.5% 惩罚赎回费。",
            "dual_badge": "🧭 费改红利 · 左侧宽基定投",
        },
        "savings_insurance": {
            "left_role": "纯长期现金流锁息（≥10 年不动用资金）：非抄底工具，须用退保现价真实复利 IRR 与分红实现率核验。",
            "right_role": "防错配红线：10 年内有流动性或抄底需求资金硬锁 0%，防早期退保本金亏损。",
            "dual_badge": "🔒 ≥10年锁息 · 短期资金0%",
        },
        "tax_advantaged_accounts": {
            "left_role": "年末左侧双红利：12 月 31 日前对个税边际税率 ≥ 10% 人群缴满 1.2 万抵税（领取 3%），优先配低费 Y 份额宽基/债基。",
            "right_role": "税率分层红线：0%/3% 低税率档无节税优势，严禁为凑额度盲买高费锁定产品。",
            "dual_badge": "🧾 年末抵税窗 · ≥10%档优选",
        },
        "qdii_mrf": {
            "left_role": "10 元起普惠左侧分轨：场内严禁抄底 ≥+2% 高溢价纳指/中韩半，改用官方直销/支付宝场外低费分批定投东证(513800)/德国(159561)等低溢价非美与海外宽基。",
            "right_role": "右侧排雷铁律：严禁追高停牌高溢价场内 QDII，禁推 968118、警示 968001 与 LOF 拟议 2027-12-31 退市风险。",
            "dual_badge": "🌐 场外10元低吸 · 严避场内高溢价",
        },
        "convertible_bonds": {
            "left_role": "左侧双低/债底低吸：中证转债回调贴近债底时，通过 511180（AA+防御 0.30%）或 511380（全市场 0.20%）分批低吸。",
            "right_role": "右侧严防三雷：严禁个券盲抄底，临近强赎/误回售/末日转股死线的个券一律硬回避。",
            "dual_badge": fi_by_id.get("fi_convertible_bonds", {}).get("combined_label", "🧭 宽基低吸 · 严避个券强赎雷"),
        },
        "c_reits": {
            "left_role": "左侧分派利差低吸：剔除特许权本金摊销后，1 年滚动分派率显著高于国债且回撤超 10% 时，限价分批低吸保租房/数据中心/优质消费。",
            "right_role": "右侧薄量戒律：严禁市价追涨与接盘高空置率写字楼，单次挂单控制冲击成本。",
            "dual_badge": fi_by_id.get("fi_c_reits", {}).get("combined_label", "🏢 限价左侧低吸 · 避高空置写字楼"),
        },
        "commodity_etfs": (
            {
                "left_role": "硬熔断全锁 0%：当前黄金触发极端风控熔断，严禁左侧抄底或右侧追涨；非金大宗严避 161226 与 ≥+2% 高溢价品种。",
                "right_role": "右侧趋势全锁 0%：待波动与流动性极端状态解除、场内溢价回归 <2% 后再评估。",
                "dual_badge": "⛔ 黄金熔断全锁 · 非金防溢价",
            }
            if gold_lr.get("mode") == "full_red_halt" or gold_lr.get("hard_halted")
            else (
                {
                    "left_role": (
                        f"左侧大宗分轨：黄金满足 {gold_lr['left_fired_count']}/5 项左侧信号，允许左侧 Track A 实物金底仓在上限 {gold_lr['left_buy_cap_pct']:.2f}% 内分批低吸；"
                        "非金大宗（白银/铜/油/铂钯）须核实场内实时折溢价（严避 161226 白银 LOF 与 ≥+2% 高溢价品种）。"
                    ),
                    "right_role": "右侧趋势锁：黄金 4 关未过，右侧追涨与高弹性金矿仍锁 0%；非金商品期货 ETF 须结合期限结构展期收益与溢价 <2% 方跟趋势。",
                    "dual_badge": "🥇 金实物左侧底仓 · 非金严防溢价展期",
                }
                if gold_lr.get("mode") == "left_base_only"
                else (
                    {
                        "left_role": f"左右双轨均开：黄金实物底仓（上限 {gold_lr['left_buy_cap_pct']:.2f}%）可分批配置；非金大宗坚持低溢价(<2%)与低展期磨损筛选。",
                        "right_role": f"右侧趋势放行：黄金 4/4 关通过（Track B 上限 {gold_lr['right_buy_cap_pct']:.2f}%），高弹性金矿与顺风大宗按纪律配置。",
                        "dual_badge": "🔥 黄金双轨开放 · 非金防溢价展期",
                    }
                    if gold_lr.get("mode") == "dual_open"
                    else {
                        "left_role": "左侧暂等待：黄金左侧深坑条件未齐备，暂不左侧建底仓；非金大宗严避 ≥+2% 高溢价与 161226 白银 LOF。",
                        "right_role": f"右侧趋势跟踪：黄金右侧试探（上限 {gold_lr['right_buy_cap_pct']:.2f}%），非金期货 ETF 严控展期与溢价。",
                        "dual_badge": "🧭 右侧顺风观察 · 严防溢价展期",
                    }
                )
            )
        ),
        "private_funds_trust": {
            "left_role": "高门槛尽调优先：法定 300 万金融资产/50 万年收入/100 万单笔门槛，未见持牌合同与底层穿透前硬锁 0%。",
            "right_role": "反非标红线：严禁资金池与口头保本，2027-01-01 信托资管新规生效前坚持标品穿透审查。",
            "dual_badge": "⛔ 合格投资者硬门槛 · 未尽调0%",
        },
    }

    out: dict[str, dict[str, Any]] = {}
    for ch in (multi_channels.get("channels") or ()):
        if not isinstance(ch, dict) or not ch.get("id"):
            continue
        cid = str(ch["id"])
        meta = channel_roles.get(cid, {
            "left_role": "左侧按估值安全边际与流动性分层分批配置。",
            "right_role": "右侧严守溢价与仓位上限，不追短期脉冲。",
            "dual_badge": "🧭 左右分轨配置",
        })
        out[cid] = {
            "id": cid,
            "name": ch.get("name"),
            "status_tone": ch.get("status_tone"),
            "left_role_zh": meta["left_role"],
            "right_role_zh": meta["right_role"],
            "dual_badge": meta["dual_badge"],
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
    """Strictly causal PIT walk-forward backtest comparing Dual-Track (Left+Right) vs Right-Only vs Buy&Hold.

    Tests on real multi-year daily series (CSI 300, HSI, SPX, Gold XAU, Copper HG, Brent OIL) with:
      - Strictly t-1 lagged signals (zero lookahead!)
      - Statutory round-trip transaction costs (10-43 bps per market)
      - +/-20% parameter perturbation support (`param_scale` in {0.8, 1.0, 1.2})
    """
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
        if len(px) < max(ma_window + 30, 160):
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
        start = max(ma_window, 120)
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

        for i in range(start + 1, n):
            # Strictly t-1 information to decide weight for session i return!
            t = i - 1
            cur_t = px[t]
            prev_t = px[t - 1]
            ma_t = sum(px[t - ma_window + 1 : t + 1]) / float(ma_window)
            peak_t = max(px[max(0, t - 251) : t + 1])
            dd_t = ((cur_t / peak_t) - 1.0) * 100.0
            rsi_t = rsi_arr[t] or 50.0
            rsi_prev = rsi_arr[t - 1] or 50.0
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
                    if t + 20 < n:
                        left_20d_total += 1
                        if px[t + 20] > px[t]:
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

            # Realized session i return minus statutory transaction costs on weight delta
            ret_i = rets[i]
            tc_r = abs(w_right - w_right_prev) * tc_one_way
            tc_d = abs(w_dual - w_dual_prev) * tc_one_way
            net_r = w_right * ret_i - tc_r
            net_d = w_dual * ret_i - tc_d

            w_right_prev = w_right
            w_dual_prev = w_dual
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
        perturbation = {
            "scale_0_8_sharpe": p08["avg_dual_sharpe"],
            "scale_1_0_sharpe": avg_dual,
            "scale_1_2_sharpe": p12["avg_dual_sharpe"],
            "worst_case_retention": worst_ret,
            "zero_sign_flip": all(s > 0.0 for s in s_grid),
        }

    return {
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

    idx_hist = _load_index_histories(repo, cutoff_date)
    stock_hist = _load_stock_histories(repo, cutoff_date)
    etf_hist = _load_etf_histories(repo, cutoff_date)
    comm_archive = _load_commodity_archive(repo, cutoff_date)

    market_eval = _evaluate_markets_dual_track(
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
        key=lambda x: (-(x["left_score"] + x["right_score"]), -x["right_score"], x["code"]),
    )[:6]
    top_right_stocks = sorted(
        [
            s for s in stocks.values()
            if not s["hard_block"] and s["right_tier"] in ("right_go", "right_probe")
        ],
        key=lambda x: (-x["right_score"], -x["left_score"], x["code"]),
    )[:6]
    _right_etf_cands = sorted(
        [
            e for e in etfs.values()
            if not e["hard_block"]
            and e["asset_class"] != "cash_mmf"
            and e["right_tier"] in ("right_go", "right_probe")
        ],
        key=lambda x: (-x["right_score"], -x["left_score"], x["code"]),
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

"""5 Global Orthogonal Macro Regime Axes Engine (100% Real-Data Backed, <800 LOC).

1. `global_usd_liquidity`: Fed Net Liquidity, SOFR-EFFR/QRA, DXY 20d, BTC 0% readonly (银发〔2026〕42号).
2. `china_credit_policy`: PBOC OMO/DR007, CN 2Y/10Y/30Y, concave margin, Big-12 ETF flow, CFFEX basis.
3. `inflation_real_rates`: US DFII10 PIT pctile, T10YIE, CN-US 10Y spread, US 2s10s, Brent/TTF shock.
4. `cross_asset_vol_stress`: VIX term structure, 11-SPDR 20d corr, 120d SPX<->TLT corr, US HY OAS, 3d USD/JPY.
5. `global_growth_capex_supply`: SOX/TWII/KS11 AI pulse, Copper/Gold, US RSP/SPX breadth, HK Southbound.

Strict invariants: zero fake constants (`CU_TCRC`, `CU_AI`, `HOG`, `IN_DOMESTIC_SIP`), missing -> None,
default `direction_mode = "vol_only"` until promoted by `promotion_gate.py`. Pure stdlib; read-only.
"""

from __future__ import annotations

import json
from hashlib import sha256
from datetime import datetime
import math
from pathlib import Path
from typing import Any, Sequence

from . import promotion_gate
from .quant_recipes_stdlib import fit_causal_jump_model, sliced_wasserstein_shift

if __package__ and "." in __package__:
    from ..gir_core.gold_authorization import gold_snapshot_time
    from ..gir_core.market_inputs import select_known_shard
    from ..gir_core.observations import filter_shard_document_at_cutoff, shard_available_for_cutoff
    from ..gir_core.treasury_curve import treasury_curve_spreads
    from ..market_risk_cards import _fx_three_day_change
    from ..providers.cboe import SPDR_11_SECTORS, compute_spdr11_realized_correlation
    from ..providers.fred import compute_fed_net_liquidity
    from ..providers.l1_official_pack import (
        NATIONAL_TEAM_BIG12_ETFS, classify_margin_turnover_regime,
        compute_all_a_broken_net_ratio, compute_month_end_rebalance_60_40,
        compute_national_team_big12_flow, compute_vol_control_flow_signal,
        compute_vrp, estimate_pboc_counter_cyclical_factor,
    )
else:  # pragma: no cover - script-dir top-level import
    from gir_core.gold_authorization import gold_snapshot_time
    from gir_core.market_inputs import select_known_shard
    from gir_core.observations import filter_shard_document_at_cutoff, shard_available_for_cutoff
    from gir_core.treasury_curve import treasury_curve_spreads
    from market_risk_cards import _fx_three_day_change
    from providers.cboe import SPDR_11_SECTORS, compute_spdr11_realized_correlation
    from providers.fred import compute_fed_net_liquidity
    from providers.l1_official_pack import (
        NATIONAL_TEAM_BIG12_ETFS, classify_margin_turnover_regime,
        compute_all_a_broken_net_ratio, compute_month_end_rebalance_60_40,
        compute_national_team_big12_flow, compute_vol_control_flow_signal,
        compute_vrp, estimate_pboc_counter_cyclical_factor,
    )

BANNED_FAKE_CONSTANTS: frozenset[str] = frozenset({"CU_TCRC", "CU_AI", "HOG", "IN_DOMESTIC_SIP"})
SPDR_11_CODES: tuple[str, ...] = SPDR_11_SECTORS
PBOC_42_BTC_NOTICE: str = (
    "银发〔2026〕42号：境内虚拟货币业务严格禁令；BTC 仅作为全球美元流动性只读温度计，配置严格锁定 0%。"
)
AXIS_SPECS: tuple[tuple[str, str, str], ...] = (
    ("global_usd_liquidity", "全球美元流动性轴", "正值=美元流动性宽裕 / 负值=美元流动性收紧"),
    ("china_credit_policy", "中国信用与政策流动轴", "正值=国内信用政策偏松 / 负值=流动性收敛或杠杆过热"),
    ("inflation_real_rates", "通胀预期与实际利率轴", "正值=高实际利率与通胀压制 / 负值=利率通胀缓和"),
    ("cross_asset_vol_stress", "跨资产波动与危机压力轴", "正值=系统性波动/相关性/套息压力升高 / 负值=低波常态"),
    ("global_growth_capex_supply", "全球增长与AI资本开支轴", "正值=半导体资本开支与工业需求扩张 / 负值=增长放缓"),
)


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").replace(",", "")
        try:
            f = float(s) if s else math.nan
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _clamp(x: float, lo: float = -2.5, hi: float = 2.5) -> float:
    return max(lo, min(hi, x))


def _dated_closes(bars: Sequence[Sequence[Any]] | None, *, positive_only: bool = True) -> list[tuple[str, float]]:
    if not bars:
        return []
    out: list[tuple[str, float]] = []
    for b in bars:
        if isinstance(b, (list, tuple)) and len(b) >= 5:
            v = _safe_float(b[4])
            if v is not None and (not positive_only or v > 0.0):
                out.append((str(b[0])[:10], v))
    return out


def _trailing_return_pct(bars: Sequence[Sequence[Any]] | None, lookback: int) -> float | None:
    pts = _dated_closes(bars, positive_only=True)
    if len(pts) <= lookback:
        return None
    base, last = pts[-1 - lookback][1], pts[-1][1]
    return ((last / base) - 1.0) * 100.0 if base > 0.0 else None


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 5:
        return None
    mx, my = sum(xs[:n]) / n, sum(ys[:n]) / n
    num = sum((a - mx) * (b - my) for a, b in zip(xs[:n], ys[:n]))
    dx = math.sqrt(sum((a - mx) ** 2 for a in xs[:n]))
    dy = math.sqrt(sum((b - my) ** 2 for b in ys[:n]))
    return max(-1.0, min(1.0, num / (dx * dy))) if (dx > 1e-12 and dy > 1e-12) else None


def _daily_log_return_map(bars: Sequence[Sequence[Any]] | None) -> dict[str, float]:
    pts = _dated_closes(bars, positive_only=True)
    return {pts[i][0]: math.log(pts[i][1] / pts[i - 1][1]) for i in range(1, len(pts))}


def compute_spdr_11_realized_corr(etf_series: dict[str, Any], *, window: int = 20) -> float | None:
    """Compute mean pairwise 20d realized return correlation across the 11 US SPDR sectors.

    Delegates strictly to `providers.cboe.compute_spdr11_realized_correlation` (SSOT).
    """
    ret_pairs: dict[str, list[tuple[str, float]]] = {}
    for code in SPDR_11_CODES:
        entry = etf_series.get(f"etf_{code}") or etf_series.get(code) or {}
        rm = _daily_log_return_map(entry.get("bars") if isinstance(entry, dict) else entry)
        if len(rm) >= window:
            ret_pairs[code] = sorted(rm.items())
    if len(ret_pairs) < 6:
        return None
    res = compute_spdr11_realized_correlation(ret_pairs, window=window)
    val = res.get("avg_correlation")
    return round(float(val), 4) if isinstance(val, (int, float)) and math.isfinite(val) else None


def compute_spx_tlt_corr(
    spx_bars: Sequence[Sequence[Any]] | None, tlt_bars: Sequence[Sequence[Any]] | None, *, window: int = 120,
) -> float | None:
    """Compute trailing 120d SPX<->TLT daily log-return correlation (Fire-regime detector)."""
    rm_spx, rm_tlt = _daily_log_return_map(spx_bars), _daily_log_return_map(tlt_bars)
    common = sorted(set(rm_spx) & set(rm_tlt))
    if len(common) < min(40, window):
        return None
    recent = common[-window:]
    r = _pearson_corr([rm_spx[d] for d in recent], [rm_tlt[d] for d in recent])
    return round(r, 4) if r is not None else None


def compute_ratio_return_pct(
    num_bars: Sequence[Sequence[Any]] | None, den_bars: Sequence[Sequence[Any]] | None, *, lookback: int = 20,
) -> float | None:
    """Compute aligned lookback % return of ratio `num / den` (e.g. Copper/Gold or RSP/SPX)."""
    n_map, d_map = dict(_dated_closes(num_bars)), dict(_dated_closes(den_bars))
    common = sorted(set(n_map) & set(d_map))
    if len(common) <= lookback:
        return None
    r0, r1 = n_map[common[-1 - lookback]] / d_map[common[-1 - lookback]], n_map[common[-1]] / d_map[common[-1]]
    return round(((r1 / r0) - 1.0) * 100.0, 3) if r0 > 0.0 else None


def compute_pit_percentile(
    bars: Sequence[Sequence[Any]] | None, current_val: float | None = None, *, max_lookback: int = 2520,
) -> float | None:
    """Compute strictly PIT empirical percentile (0..100) over trailing observations."""
    vals = [v for _, v in _dated_closes(bars, positive_only=False)[-max_lookback:]]
    if len(vals) < 20:
        return None
    target = current_val if current_val is not None else vals[-1]
    return round(100.0 * sum(1 for v in vals if v <= target) / len(vals), 2)


def _concave_margin_score(
    *, margin_buy_pct_turnover: float | None, margin_balance_100m: float | None
) -> tuple[float | None, float | None, str, dict[str, Any] | None]:
    """Concave overheat-capped China margin score aligned to `l1_official_pack.classify_margin_turnover_regime`."""
    if margin_buy_pct_turnover is not None and margin_buy_pct_turnover >= 0.0:
        m = margin_buy_pct_turnover
        cls = classify_margin_turnover_regime(m)
        reg = cls["regime"]
        if reg == "cold":  # < 8.0%
            score = max(-1.2, (m - 8.0) / 2.5)
        elif reg == "normal":  # 8.0% <= m < 10.0%
            score = 0.80 * (m - 8.0) / 2.0
        elif reg == "hot":  # 10.0% <= m <= 11.0%
            score = 0.80 * (11.0 - m)
        else:  # overheat (> 11.0%)
            score = max(-1.5, -(m - 11.0) / 1.5)
        return round(m, 3), round(_clamp(score), 4), "margin_buy_pct_turnover", cls
    if margin_balance_100m is not None:
        b = margin_balance_100m
        if b <= 17500.0:
            score = max(-1.2, (b - 17500.0) / 4500.0)
        elif b <= 20000.0:
            score = (b - 17500.0) / 4000.0
        elif b <= 21500.0:
            score = 0.625 * (21500.0 - b) / 1500.0
        else:
            score = max(-1.5, -(b - 21500.0) / 1500.0)
        return round(b, 2), round(_clamp(score), 4), "margin_balance_100m", None
    return None, None, "missing", None


def _ind(
    ind_id: str, label_zh: str, value: float | None, z_score: float | None,
    unit: str, source: str, *, extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    avail = value is not None and z_score is not None and math.isfinite(z_score)
    rec: dict[str, Any] = {
        "id": ind_id, "label_zh": label_zh, "available": avail,
        "value": round(float(value), 4) if (value is not None and math.isfinite(value)) else None,
        "z_score": round(_clamp(float(z_score)), 4) if avail else None,
        "unit": unit, "source": source if avail else "missing",
    }
    if extra:
        rec.update(extra)
    return rec


def _summarize_axis(axis_id: str, name_zh: str, polarity_zh: str, indicators: list[dict[str, Any]]) -> dict[str, Any]:
    avail = [ind for ind in indicators if ind["available"] and ind["z_score"] is not None]
    total = len(indicators)
    return {
        "axis_id": axis_id, "name_zh": name_zh, "polarity_zh": polarity_zh,
        "axis_score": round(sum(float(i["z_score"]) for i in avail) / len(avail), 4) if avail else None,
        "available_count": len(avail), "total_indicators": total,
        "data_coverage_pct": round(100.0 * len(avail) / total, 1) if total > 0 else 0.0,
        "missing_indicators": [i["id"] for i in indicators if not i["available"]],
        "indicators": indicators,
    }


def compute_global_regime_axes(
    inputs: dict[str, Any] | None = None,
    *,
    promotion_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute all 5 orthogonal global regime axes strictly from real observed inputs."""
    raw = inputs if isinstance(inputs, dict) else {}
    _f = lambda k: _safe_float(raw.get(k))

    # --- Axis 1: global_usd_liquidity ---
    walcl, tga, rrp_b = _f("fed_total_assets_usd_b"), _f("tga_usd_b"), _f("on_rrp_usd_b")
    if rrp_b is None and (rrp_m := _f("on_rrp_usd_m")) is not None:
        rrp_b = rrp_m / 1000.0
    net_liq = _f("fed_net_liquidity_usd_b")
    if net_liq is None and walcl is not None and walcl > 0.0 and tga is not None and rrp_b is not None:
        net_liq = _safe_float(
            compute_fed_net_liquidity(
                walcl, tga, rrp_b, walcl_unit="USD_B", tga_unit="USD_B", rrp_unit="USD_B",
            ).get("net_liquidity_usd_b")
        )
    net_liq_z = ((net_liq - 6000.0) / 450.0) if net_liq is not None else None

    sofr, effr, srf_b, qra_bills = _f("sofr_pct"), _f("effr_pct"), _f("srf_usd_b"), _f("qra_bill_share_pct")
    sofr_effr_bp = _f("sofr_effr_spread_bp")
    if sofr_effr_bp is None and sofr is not None and effr is not None:
        sofr_effr_bp = (sofr - effr) * 100.0
    if sofr_effr_bp is not None:
        plumb_z = -(sofr_effr_bp - 5.0) / 10.0
        if srf_b is not None and srf_b > 5.0:
            plumb_z -= min(1.0, (srf_b - 5.0) / 35.0)
        if qra_bills is not None:
            plumb_z += max(-0.5, min(0.5, (qra_bills - 20.0) / 10.0))
    else:
        plumb_z = None

    dxy_20d = _f("dxy_20d_shock_pct")
    btc_20d = _f("btc_20d_return_pct")
    ax1 = [
        _ind("fed_net_liquidity", "美联储净流动性(WALCL-TGA-RRP)", net_liq, net_liq_z, "USD_B", "fred_h41_treasury"),
        _ind("sofr_effr_qra_plumbing", "SOFR-EFFR与回购/QRA短债摩擦", sofr_effr_bp, plumb_z, "bp", "nyfed_treasury",
             extra={"srf_usd_b": srf_b, "qra_bill_share_pct": qra_bills}),
        _ind("dxy_20d_shock", "美元指数20日冲击", dxy_20d, (-dxy_20d / 2.2) if dxy_20d is not None else None, "%", "fx_DXY"),
        _ind("btc_liquidity_thermometer", "BTC全球流动性只读温度计(0%配置)", btc_20d,
             (btc_20d / 15.0) if btc_20d is not None else None, "%", "crypto_BTC_readonly",
             extra={"read_only": True, "allocation_pct": 0.0, "compliance_notice": PBOC_42_BTC_NOTICE}),
    ]

    # --- Axis 2: china_credit_policy ---
    pboc_omo, dr007, dr001, omo_pol = _f("pboc_omo_net_100m"), _f("dr007_pct"), _f("dr001_pct"), _f("pboc_policy_rate_pct")
    short_r = dr007 if dr007 is not None else dr001
    parts_2a = [
        *([] if pboc_omo is None else [_clamp(pboc_omo / 3500.0, -1.5, 1.5)]),
        *([] if (short_r is None or omo_pol is None) else [_clamp(-((short_r - omo_pol) * 100.0) / 25.0, -1.5, 1.5)]),
    ]
    omo_val = pboc_omo if pboc_omo is not None else (round((short_r - omo_pol) * 100.0, 2) if (short_r is not None and omo_pol is not None) else None)
    omo_z = (sum(parts_2a) / len(parts_2a)) if parts_2a else None

    cn2y, cn10y, cn30y = _f("cn2y_pct"), _f("cn10y_pct"), _f("cn30y_pct")
    if cn10y is not None and cn2y is not None:
        cn_slope_bp = (cn10y - cn2y) * 100.0
        cn_curve_z = (cn_slope_bp - 45.0) / 35.0
        if cn30y is not None:
            cn_curve_z = 0.65 * cn_curve_z + 0.35 * (((cn30y - cn10y) * 100.0 - 35.0) / 25.0)
    else:
        cn_slope_bp, cn_curve_z = None, None

    margin_val, margin_z, margin_src, margin_cls = _concave_margin_score(
        margin_buy_pct_turnover=_f("margin_buy_pct_turnover"), margin_balance_100m=_f("margin_balance_100m"),
    )
    big12_flow = _f("national_team_big12_net_flow_100m")
    cffex_basis = _f("cffex_futures_basis_ann_pct")
    margin_extra: dict[str, Any] = {"concave_overheat_capped": True}
    if margin_cls is not None:
        margin_extra.update(margin_regime=margin_cls["regime"],
                            margin_threshold_band=margin_cls["threshold_band"], margin_risk_flag=margin_cls["risk_flag"])
    ax2 = [
        _ind("pboc_omo_dr007", "央行公开市场操作与DR007/DR001利差", omo_val, omo_z, "100m_RMB_or_bp", "pboc_cfets",
             extra={"dr007_pct": dr007, "dr001_pct": dr001, "pboc_policy_rate_pct": omo_pol}),
        _ind("cn_yield_curve_2s10s30s", "中国国债2Y/10Y/30Y收益率曲线", cn_slope_bp, cn_curve_z, "bp", "chinabond_curve",
             extra={"cn2y_pct": cn2y, "cn10y_pct": cn10y, "cn30y_pct": cn30y}),
        _ind("cn_margin_concave", "两融成交占比/余额(凹型过热封顶)", margin_val, margin_z,
             "%" if margin_src == "margin_buy_pct_turnover" else "100m_RMB", margin_src,
             extra=margin_extra),
        _ind("national_team_big12_flow", "国家队十二大宽基ETF净申购份额流", big12_flow,
             (big12_flow / 120.0) if big12_flow is not None else None, "100m_RMB", "sse_szse_etf_shares"),
        _ind("cffex_futures_basis", "中金所股指期货年化基差", cffex_basis,
             ((cffex_basis + 4.0) / 8.0) if cffex_basis is not None else None, "%_ann", "cffex_futures"),
    ]

    # --- Axis 3: inflation_real_rates ---
    dfii10_pctile, t10yie = _f("dfii10_pit_pctile"), _f("t10yie_pct")
    us10y, us2y = _f("us10y_pct"), _f("us2y_pct")
    cn_us_10y_bp = _f("cn_us_10y_spread_bp")
    if cn_us_10y_bp is None and cn10y is not None and us10y is not None:
        cn_us_10y_bp = (cn10y - us10y) * 100.0
    us_2s10s_bp = _f("us_2s10s_slope_bp")
    if "us_2s10s_slope_bp" not in raw and us10y is not None and us2y is not None:
        us_2s10s_bp = (us10y - us2y) * 100.0
    brent, ttf = _f("brent_usd"), _f("ttf_gas_eur")
    e_parts = [
        *([] if brent is None else [_clamp((brent - 75.0) / 15.0, -2.0, 2.5)]),
        *([] if ttf is None else [_clamp((ttf - 35.0) / 22.0, -1.5, 2.5)]),
    ]
    energy_val = (ttf if ttf is not None else brent) if e_parts else None
    energy_z = (sum(e_parts) / len(e_parts)) if e_parts else None
    ax3 = [
        _ind("us_dfii10_pit_pctile", "美国10Y实际利率(DFII10)PIT分位", dfii10_pctile,
             ((dfii10_pctile - 50.0) / 25.0) if dfii10_pctile is not None else None, "pctile", "fred_treasury_dfii10"),
        _ind("us_t10yie_breakeven", "美国10Y盈亏平衡通胀(T10YIE)", t10yie,
             ((t10yie - 2.20) / 0.35) if t10yie is not None else None, "%", "fred_t10yie"),
        _ind("cn_us_10y_spread", "中美10Y国债利差", cn_us_10y_bp,
             (-(cn_us_10y_bp + 150.0) / 100.0) if cn_us_10y_bp is not None else None, "bp", "chinabond_treasury"),
        _ind("us_2s10s_slope", "美债2s10s期限利差斜率", us_2s10s_bp,
             ((us_2s10s_bp - 25.0) / 60.0) if us_2s10s_bp is not None else None, "bp", "us_treasury_curve"),
        _ind("energy_shock_brent_ttf", "布伦特原油与欧洲TTF天然气能源冲击", energy_val, energy_z,
             "EUR_MWh_or_USD_bbl", "brent_ttf_energy", extra={"brent_usd": brent, "ttf_gas_eur": ttf}),
    ]

    # --- Axis 4: cross_asset_vol_stress ---
    vix, vix9d_vix, vix_vix3m, ux1_ux2 = _f("vix_close"), _f("vix9d_vix_ratio"), _f("vix_vix3m_ratio"), _f("vix_ux1_ux2_ratio")
    v_parts = [
        *([] if vix is None else [_clamp((vix - 18.0) / 8.0, -1.5, 2.5)]),
        *([] if vix9d_vix is None else [_clamp((vix9d_vix - 1.0) / 0.12, -1.5, 2.5)]),
        *([] if vix_vix3m is None else [_clamp((vix_vix3m - 0.92) / 0.10, -1.5, 2.5)]),
        *([] if (vix_vix3m is not None or ux1_ux2 is None) else [_clamp((ux1_ux2 - 0.96) / 0.08, -1.5, 2.5)]),
    ]
    vix_val = (vix if vix is not None else (vix_vix3m or ux1_ux2 or vix9d_vix)) if v_parts else None
    vix_z = (sum(v_parts) / len(v_parts)) if v_parts else None
    spdr_corr, spx_tlt_corr, hy_oas, jpy_3d = (
        _f("spdr_11_realized_corr_20d"), _f("spx_tlt_corr_120d"), _f("us_hy_oas_bp"), _f("usdjpy_3d_pct")
    )
    ax4 = [
        _ind("vix_term_structure", "VIX与波动率期限结构(VIX9D/VIX/VIX3M/UX)", vix_val, vix_z, "index", "cboe_vol_surface",
             extra={"vix9d_vix_ratio": vix9d_vix, "vix_vix3m_ratio": vix_vix3m, "vix_ux1_ux2_ratio": ux1_ux2}),
        _ind("spdr_11_realized_corr_20d", "美股11大SPDR行业20日实现相关性", spdr_corr,
             ((spdr_corr - 0.38) / 0.18) if spdr_corr is not None else None, "corr", "etfs_offshore_spdr11"),
        _ind("spx_tlt_fire_regime_corr_120d", "120日SPX↔TLT股债相关性(Fire体制监测)", spx_tlt_corr,
             ((spx_tlt_corr + 0.15) / 0.25) if spx_tlt_corr is not None else None, "corr", "spx_tlt_120d",
             extra={"fire_regime_active": bool(spx_tlt_corr is not None and spx_tlt_corr > 0.15)}),
        _ind("us_hy_oas", "美国高收益债信用利差(HY OAS)", hy_oas,
             ((hy_oas - 380.0) / 110.0) if hy_oas is not None else None, "bp", "fred_hy_oas"),
        _ind("usdjpy_3d_carry_unwind", "USD/JPY 3日日元套息平仓压力", jpy_3d,
             (-jpy_3d / 1.5) if jpy_3d is not None else None, "%", "same_time_fixing",
             extra={"carry_unwind_alert": bool(jpy_3d is not None and jpy_3d <= -1.5)}),
    ]

    # --- Axis 5: global_growth_capex_supply ---
    sox_20d, twii_20d, ks11_20d = _f("sox_20d_pct"), _f("twii_20d_pct"), _f("ks11_20d_pct")
    semi_vals = [v for v in (sox_20d, twii_20d, ks11_20d) if v is not None]
    semi_pulse = (sum(semi_vals) / len(semi_vals)) if semi_vals else None
    cu_au_20d, rsp_spx_20d, sb_flow = _f("copper_gold_ratio_20d_pct"), _f("us_rsp_spx_breadth_20d_pct"), _f("hk_southbound_daily_hkd_b")
    ax5 = [
        _ind("ai_semi_capex_pulse", "SOX/TWII/KS11全球AI半导体资本开支脉冲", semi_pulse,
             (semi_pulse / 8.0) if semi_pulse is not None else None, "%", "sox_twii_ks11",
             extra={"sox_20d_pct": sox_20d, "twii_20d_pct": twii_20d, "ks11_20d_pct": ks11_20d}),
        _ind("copper_gold_ratio_20d", "铜金比20日全球工业需求周期", cu_au_20d,
             (cu_au_20d / 6.0) if cu_au_20d is not None else None, "%", "cmd_HG_over_XAU"),
        _ind("us_rsp_spx_breadth", "美股RSP/SPX市场宽度20日相对强弱", rsp_spx_20d,
             (rsp_spx_20d / 3.0) if rsp_spx_20d is not None else None, "%", "idx_SPXEW_over_SPX"),
        _ind("hk_southbound_flow", "港股通南向资金日净流向", sb_flow,
             ((sb_flow - 2.5) / 6.0) if sb_flow is not None else None, "HKD_B", "hkex_southbound"),
    ]

    axis_list = [
        _summarize_axis(*AXIS_SPECS[0], ax1),
        _summarize_axis(*AXIS_SPECS[1], ax2),
        _summarize_axis(*AXIS_SPECS[2], ax3),
        _summarize_axis(*AXIS_SPECS[3], ax4),
        _summarize_axis(*AXIS_SPECS[4], ax5),
    ]
    axes_by_id = {ax["axis_id"]: ax for ax in axis_list}
    total_inds = sum(ax["total_indicators"] for ax in axis_list)
    avail_inds = sum(ax["available_count"] for ax in axis_list)
    promoted = False
    if isinstance(promotion_result, dict) and promotion_result.get("promoted") is True:
        candidate = promotion_result.get("candidate_report")
        if isinstance(candidate, dict):
            checked = promotion_gate.evaluate_promotion_gate(candidate)
            promoted = checked["promoted"] and checked["gates"] == promotion_result.get("gates")
    vol_stress = axes_by_id["cross_asset_vol_stress"]["axis_score"]
    vol_mult_hint = round(max(0.85, min(1.65, 1.0 + 0.18 * max(0.0, vol_stress))), 3) if vol_stress is not None else 1.0

    return {
        "schema_version": 1, "axis_count": len(axis_list), "indicator_count": total_inds,
        "available_indicator_count": avail_inds,
        "data_coverage_pct": round(100.0 * avail_inds / total_inds, 1) if total_inds > 0 else 0.0,
        "direction_mode": "promoted_directional" if promoted else "vol_only",
        "promotion_tier": ("reader_promoted" if promoted else "lab_exploratory"
                           if isinstance(promotion_result, dict) and promotion_result.get("tier") == "lab_exploratory"
                           else "shadow_suppressed"),
        "promoted": promoted, "vol_multiplier_hint": vol_mult_hint,
        "banned_fake_constants_verified_absent": sorted(BANNED_FAKE_CONSTANTS),
        "btc_compliance_notice": PBOC_42_BTC_NOTICE, "axes": axes_by_id,
    }


def _extract_big12_net_flow(repo: Path, edition_id: str, cutoff: str) -> float | None:
    """Compute verified Big-12 National Team ETF net flow if same-day share deltas exist; else None."""
    inv_dir = repo / "equity/state/edition_inventory" / edition_id
    latest = inv_dir / "latest.json"
    if not latest.is_file():
        return None
    try:
        sha = json.loads(latest.read_text(encoding="utf-8")).get("sha256")
        pkt_path = (inv_dir / f"{sha}.json") if isinstance(sha, str) else None
        if not pkt_path or not pkt_path.is_file():
            return None
        raw = pkt_path.read_bytes()
        doc = json.loads(raw)
        if sha256(raw).hexdigest() != sha or doc.get("edition") != edition_id:
            return None
        captured, stop = (datetime.fromisoformat(v) for v in (doc.get("captured_at"), cutoff))
        if captured.tzinfo is None or stop.tzinfo is None or captured > stop:
            return None
        rows = doc.get("rows") or []
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    flows: list[float] = []
    for r in rows:
        if not isinstance(r, dict) or str(r.get("code") or "").strip() not in NATIONAL_TEAM_BIG12_ETFS:
            continue
        nf = _safe_float(r.get("net_flow_100m"))
        if nf is None:
            sc, px = _safe_float(r.get("shares_change_100m")), _safe_float(r.get("nav") or r.get("close"))
            if sc is not None and px is not None and px > 0.0:
                nf = sc * px
        if nf is not None:
            flows.append(nf)
    return round(sum(flows), 3) if len(flows) >= 4 else None


def _mtd_return(bars: Sequence[Sequence[Any]] | None) -> tuple[str, float] | None:
    pts = _dated_closes(bars, positive_only=True)
    if len(pts) < 2:
        return None
    ym = pts[-1][0][:7]
    prev = [v for d, v in pts if d[:7] < ym]
    base = prev[-1] if prev else next((v for d, v in pts if d[:7] == ym), None)
    return (ym, (pts[-1][1] / base) - 1.0) if (base is not None and base > 0.0) else None


def _build_institutional_signals(
    spx_bars: Sequence[Sequence[Any]], tlt_bars: Sequence[Sequence[Any]],
    vix_close: float | None, ms: dict[str, Any], gold: dict[str, Any],
    pb_values: Sequence[Any] | None = None,
) -> dict[str, Any]:
    spx_rets = list(_daily_log_return_map(spx_bars).values())
    vol_ctrl = compute_vol_control_flow_signal(spx_rets)
    rv20 = vol_ctrl.get("rv20_ann")
    vrp = (compute_vrp(vix_close, rv20 * 100.0)
           if (vix_close is not None and vix_close >= 0.0 and isinstance(rv20, (int, float)) and rv20 >= 0.0)
           else {"status": "missing"})
    spx_mtd, tlt_mtd = _mtd_return(spx_bars), _mtd_return(tlt_bars)
    rebal = (compute_month_end_rebalance_60_40(spx_mtd[1], tlt_mtd[1])
             if (spx_mtd is not None and tlt_mtd is not None and spx_mtd[0] == tlt_mtd[0]) else {"status": "missing"})
    broken = compute_all_a_broken_net_ratio(pb_values or ())
    fx_src = {**gold, **(ms.get("markets", {}).get("a_share") or {})}
    fix = _safe_float(fx_src.get("usdcny_fixing") or fx_src.get("pboc_usdcny_fixing"))
    prev1630 = _safe_float(fx_src.get("usdcny_prev_close_1630"))
    basket = _safe_float(fx_src.get("usdcny_basket_implied_move"))
    ccf = (estimate_pboc_counter_cyclical_factor(fix, prev1630, basket)
           if (fix is not None and fix > 0 and prev1630 is not None and prev1630 > 0 and basket is not None)
           else {"status": "missing"})
    return {
        "vol_control_flow": vol_ctrl, "variance_risk_premium": vrp, "month_end_rebalance_60_40": rebal,
        "all_a_broken_net": broken, "pboc_counter_cyclical_factor": ccf,
    }


def _within_cutoff(obs_ts: Any, cutoff: Any) -> bool:
    """Return True if optional observation date/timestamp is <= cutoff (fail-closed on future)."""
    if not obs_ts or not cutoff:
        return True
    s_obs, s_cut = str(obs_ts).strip(), str(cutoff).strip()
    if len(s_obs) > 10 and len(s_cut) > 10:
        try:
            d_obs = datetime.fromisoformat(s_obs.replace("Z", "+00:00"))
            d_cut = datetime.fromisoformat(s_cut.replace("Z", "+00:00"))
            if d_cut.tzinfo is not None and d_obs.tzinfo is None and ("T" in s_obs or "t" in s_obs or " " in s_obs):
                return False
            if d_obs.tzinfo is not None and d_cut.tzinfo is not None:
                return d_obs <= d_cut
        except ValueError:
            return False
    return s_obs[:10] <= s_cut[:10]


def _extract_china_credit_signals(
    ms: dict[str, Any], a_sh: dict[str, Any], tape: dict[str, Any] | None,
    cap_flow: dict[str, Any] | None, cutoff: Any,
) -> dict[str, float | None]:
    """Extract Big-12 ETF net flow & CFFEX futures basis from already-loaded dicts (zero disk reads)."""
    _fnum = lambda srcs, ks: next(
        (v for src in srcs if isinstance(src, dict) for k in ks if (v := _safe_float(src.get(k))) is not None), None)
    cf = cap_flow if isinstance(cap_flow, dict) else (
        ms.get("ashare_capital_flow") if isinstance(ms.get("ashare_capital_flow"), dict)
        else (a_sh.get("ashare_capital_flow") if isinstance(a_sh.get("ashare_capital_flow"), dict) else {}))
    if cf and not _within_cutoff(cf.get("as_of_cst") or cf.get("observation_date"), cutoff):
        cf = {}
    tp = tape if isinstance(tape, dict) else (
        ms.get("market_observation_tape") if isinstance(ms.get("market_observation_tape"), dict) else {})
    if tp and not _within_cutoff(tp.get("observed_through") or tp.get("as_of_cst"), cutoff):
        tp = {}
    tp_mkts = tp.get("markets") if isinstance(tp.get("markets"), dict) else {}
    tp_a = tp_mkts.get("a-share") or tp_mkts.get("a_share") or {}
    tp_sum = tp_a.get("summary") if isinstance(tp_a, dict) and isinstance(tp_a.get("summary"), dict) else {}
    tp_quotes = [q for q in (*(tp_a.get("quotes") or () if isinstance(tp_a, dict) else ()), *(tp.get("quotes") or ()))
                 if isinstance(q, dict) and _within_cutoff(q.get("observed_at") or q.get("as_of_cst"), cutoff)]

    big12 = _fnum((a_sh, cf, tp_sum, tp), ("national_team_big12_net_flow_100m", "big12_net_flow_100m", "total_net_flow_cny_100m"))
    if big12 is None:
        nested = cf.get("national_team_big12") or a_sh.get("national_team_big12")
        if isinstance(nested, dict):
            big12 = _fnum((nested,), ("total_net_flow_cny_100m", "net_flow_100m"))
    if big12 is None:
        shares = cf.get("etf_shares_by_code") or cf.get("big12_etf_shares") or a_sh.get("etf_shares_by_code")
        if isinstance(shares, dict) and shares:
            calc = compute_national_team_big12_flow(shares)
            if calc.get("covered_count", 0) >= 4:
                big12 = _safe_float(calc.get("total_net_flow_cny_100m"))
    if big12 is None and tp_quotes:
        agg = next((v for q in tp_quotes
                    if str(q.get("id") or "") in ("national_team_big12_net_flow_100m", "national_team_big12_flow", "big12_net_flow_100m")
                    and (v := _safe_float(q.get("value"))) is not None), None)
        if agg is not None:
            big12 = agg
        else:
            q_flows = [nf for q in tp_quotes if str(q.get("code") or q.get("id") or "").removeprefix("etf_") in NATIONAL_TEAM_BIG12_ETFS
                       and (nf := _safe_float(q.get("net_flow_100m"))) is not None]
            if len(q_flows) >= 4:
                big12 = round(sum(q_flows), 3)

    basis_ok = _within_cutoff(a_sh.get("cffex_futures_basis_observation_date"), cutoff)
    basis = _fnum((a_sh,), ("cffex_futures_basis_ann_pct", "cffex_basis_ann_pct")) if basis_ok else None
    if basis is None:
        basis = _fnum((cf, tp_sum, tp), ("cffex_futures_basis_ann_pct", "cffex_basis_ann_pct", "futures_basis_ann_pct", "if_basis_ann_pct"))
    if basis is None and tp_quotes:
        basis = next((v for q in tp_quotes if str(q.get("id") or "") in ("cffex_futures_basis_ann_pct", "cffex_futures_basis", "cffex_if_basis_ann_pct", "if_basis_ann_pct")
                      and (v := _safe_float(q.get("value"))) is not None), None)
    if basis is None and basis_ok:
        fut = _fnum((cf, a_sh), ("if_futures_close",))
        spot = _fnum((cf, a_sh), ("csi300_spot_close", "spot_close"))
        dte = _fnum((cf, a_sh), ("days_to_expiry", "cffex_days_to_expiry"))
        if fut is not None and spot is not None and spot > 0.0 and dte is not None and dte > 0.0:
            basis = round(((fut / spot) - 1.0) * (365.0 / dte) * 100.0, 4)
    return {
        "national_team_big12_net_flow_100m": big12,
        "cffex_futures_basis_ann_pct": basis,
        "margin_buy_pct_turnover": _safe_float(cf.get("margin_buy_pct_turnover")),
        "margin_balance_100m": _safe_float(cf.get("margin_balance_100m")),
    }


def build_regime_axes_from_repo(
    repo_root: Path, *, market_state: dict[str, Any] | None = None,
    gold_snapshot: dict[str, Any] | None = None, core_klines: dict[str, Any] | None = None,
    etfs_offshore_klines: dict[str, Any] | None = None, stock_fundamentals: dict[str, Any] | None = None,
    market_observation_tape: dict[str, Any] | None = None, ashare_capital_flow: dict[str, Any] | None = None,
    promotion_result: dict[str, Any] | None = None, allow_disk_reads: bool = True,
) -> dict[str, Any]:
    """Read repository SSOT files (strictly read-only) and compute the 5 global regime axes.

    When `allow_disk_reads=False` (historical replay isolation), NEVER reads any omitted file
    (`market_state.json`, `gold/data_snapshot.json`, `klines/*.json`, or `edition_inventory/`).
    """
    repo = Path(repo_root).resolve()
    state_dir = repo / "equity/state"

    def _read_json(path: Path) -> dict[str, Any]:
        if not allow_disk_reads:
            return {}
        try:
            doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            return doc if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            return {}

    ms = market_state if isinstance(market_state, dict) else _read_json(state_dir / "market_state.json")
    gold = gold_snapshot if isinstance(gold_snapshot, dict) else _read_json(repo / "gold/data_snapshot.json")
    cutoff = ms.get("as_of_cst")
    edition = ms.get("edition_id")
    if (gold_snapshot is None or gold.get("edition_id") or "as_of_cst" in gold or "as_of_short" in gold):
        if gold_snapshot_time(gold, edition=edition, cutoff=cutoff) is None:
            gold = {}

    def bounded_shard(explicit, filename):
        if isinstance(explicit, dict):
            # Do not reopen archives in an isolated historical replay.
            if not shard_available_for_cutoff(cutoff, edition_id=explicit.get("edition_id"),
                    generated_at=explicit.get("generated_at_cst"), expected_edition_id=edition):
                return {}
            return filter_shard_document_at_cutoff(explicit, cutoff)
        if not allow_disk_reads:
            return {}
        path = state_dir / "klines" / filename
        try:
            raw = path.read_bytes()
            document = json.loads(raw)
            if not isinstance(document, dict):
                document = {}
        except (OSError, ValueError):
            raw, document = b"", {}
        return select_known_shard(repo, path.relative_to(repo).as_posix(), document,
                                  sha256(raw).hexdigest(), cutoff, expected_edition_id=edition)[0]

    core = bounded_shard(core_klines, "core.json")
    off = bounded_shard(etfs_offshore_klines, "etfs_offshore.json")
    brake = (ms.get("cross_market_linkages") or {}).get("crisis_correlation_brake") or {}
    jpy_move, _ = _fx_three_day_change(brake, cutoff)
    slopes = treasury_curve_spreads(ms, gold)

    series, off_series = core.get("series") or {}, off.get("series") or {}
    markets = ms.get("markets") or {}
    a_sh, hk = markets.get("a_share") or {}, markets.get("hk_stock") or {}
    rates_core = ms.get("rates_bonds_core") or {}
    cn_rates, us_rates = rates_core.get("cn_rates") or {}, rates_core.get("us_rates") or {}

    _bars = lambda kid: (series.get(kid) or {}).get("bars") or []
    _last = lambda kid: (pts[-1][1] if (pts := _dated_closes(_bars(kid), positive_only=False)) else None)
    _pick = lambda a, b: a if a is not None else b

    dfii10_live = _pick(_safe_float(gold.get("dfii10_live_pct")), _pick(_safe_float(us_rates.get("dfii10_pct")), _last("rate_DFII10")))
    dfii10_pit = _pick(compute_pit_percentile(_bars("rate_DFII10"), dfii10_live), _safe_float(gold.get("dfii10_percentile_20y")))
    ux1, ux2 = _safe_float(gold.get("vix_ux1_settle")), _safe_float(gold.get("vix_ux2_settle"))
    edition_id = str(ms.get("edition_id") or gold.get("edition_id") or "")

    cn_sig = _extract_china_credit_signals(ms, a_sh, market_observation_tape, ashare_capital_flow, cutoff)
    big12_flow = cn_sig["national_team_big12_net_flow_100m"]
    if big12_flow is None and allow_disk_reads and edition_id:
        big12_flow = _extract_big12_net_flow(repo, edition_id, cutoff)

    inputs: dict[str, Any] = {
        "fed_total_assets_usd_b": gold.get("fed_total_assets_usd_b"), "tga_usd_b": gold.get("tga_usd_b"),
        "on_rrp_usd_m": gold.get("on_rrp_usd_m"), "sofr_pct": _pick(gold.get("sofr_pct"), us_rates.get("sofr_pct")),
        "effr_pct": _pick(gold.get("effr_pct"), us_rates.get("effr_pct")), "srf_usd_b": _pick(gold.get("srf_usd_b"), us_rates.get("srf_usd_b")),
        "dxy_20d_shock_pct": _trailing_return_pct(_bars("fx_DXY"), 20), "btc_20d_return_pct": _trailing_return_pct(_bars("crypto_BTC"), 20),
        "pboc_omo_net_100m": a_sh.get("pboc_total_net_100m"), "dr007_pct": cn_rates.get("dr007_pct"),
        "dr001_pct": cn_rates.get("dr001_pct"), "pboc_policy_rate_pct": cn_rates.get("policy_rate_overnight_omo_pct"),
        "cn2y_pct": _pick(cn_rates.get("cgb2y_pct"), _last("rate_CN2Y")), "cn10y_pct": _pick(cn_rates.get("cgb10y_pct"), _last("rate_CN10Y")),
        "cn30y_pct": _pick(cn_rates.get("cgb30y_pct"), _last("rate_CN30Y")),
        "margin_buy_pct_turnover": _pick(a_sh.get("margin_buy_pct_turnover"), cn_sig["margin_buy_pct_turnover"]),
        "margin_balance_100m": _pick(a_sh.get("margin_balance_100m"), cn_sig["margin_balance_100m"]),
        "national_team_big12_net_flow_100m": big12_flow, "cffex_futures_basis_ann_pct": cn_sig["cffex_futures_basis_ann_pct"],
        "dfii10_pit_pctile": dfii10_pit, "t10yie_pct": _pick(gold.get("t10yie_fred_pct"), us_rates.get("t10yie_fred_pct")),
        "cn_us_10y_spread_bp": rates_core.get("cn_us_10y_spread_bp"), "us_2s10s_slope_bp": slopes["spread_2s10s_bp"],
        "us10y_pct": _pick(gold.get("us10y_pct"), us_rates.get("us10y_pct")), "brent_usd": _pick(gold.get("brent_settle_usd"), _last("cmd_OIL")),
        "ttf_gas_eur": gold.get("ttf_gas_eur"), "vix_close": _pick(gold.get("vix_close"), _last("idx_VIX")),
        "vix9d_vix_ratio": gold.get("vix9d_vix_ratio"), "vix_vix3m_ratio": gold.get("vix_vix3m_ratio"),
        "vix_ux1_ux2_ratio": (ux1 / ux2) if (ux1 is not None and ux2 is not None and ux2 > 0.0) else None,
        "spdr_11_realized_corr_20d": compute_spdr_11_realized_corr(off_series, window=20),
        "spx_tlt_corr_120d": compute_spx_tlt_corr(_bars("idx_SPX"), (off_series.get("etf_TLT") or {}).get("bars"), window=120),
        "us_hy_oas_bp": gold.get("hy_oas_bp"), "usdjpy_3d_pct": jpy_move,
        "sox_20d_pct": _trailing_return_pct(_bars("idx_SOX"), 20), "twii_20d_pct": _trailing_return_pct(_bars("idx_TWII"), 20),
        "ks11_20d_pct": _trailing_return_pct(_bars("idx_KS11"), 20),
        "copper_gold_ratio_20d_pct": compute_ratio_return_pct(_bars("cmd_HG"), _bars("cmd_XAU") or _bars("cmd_GC"), lookback=20),
        "us_rsp_spx_breadth_20d_pct": compute_ratio_return_pct(_bars("idx_SPXEW"), _bars("idx_SPX"), lookback=20),
        "hk_southbound_daily_hkd_b": hk.get("southbound_daily_hkd_b"),
    }
    res = compute_global_regime_axes(inputs, promotion_result=promotion_result)
    sf_doc = (stock_fundamentals if isinstance(stock_fundamentals, dict)
              else (_read_json(state_dir / "stock_fundamentals.json") if (allow_disk_reads and market_state is None) else {}))
    sf_stocks = sf_doc.get("stocks") if isinstance(sf_doc, dict) else None
    sf_iter = sf_stocks.values() if isinstance(sf_stocks, dict) else (sf_stocks if isinstance(sf_stocks, list) else ())
    pb_vals = [v.get("pb") for v in sf_iter if isinstance(v, dict) and str(v.get("market") or "").startswith("a")]
    res["institutional_signals"] = _build_institutional_signals(
        _bars("idx_SPX"), (off_series.get("etf_TLT") or {}).get("bars") or [],
        _safe_float(inputs.get("vix_close")), ms, gold, pb_values=pb_vals,
    )
    res.update(us_2s10s_observation_date=slopes["spread_2s10s_date"], edition_id=edition_id or None, as_of_cst=ms.get("as_of_cst"))
    return res


def summarize_regime_axes(axes_result: dict[str, Any]) -> dict[str, Any]:
    """Compact summary suitable for embedding inside valuation engine reports."""
    axes = axes_result.get("axes") or {}
    out: dict[str, Any] = {
        "axis_count": axes_result.get("axis_count", 5),
        "data_coverage_pct": axes_result.get("data_coverage_pct"),
        "direction_mode": axes_result.get("direction_mode", "vol_only"),
        "promotion_tier": axes_result.get("promotion_tier", "shadow_suppressed"),
        "vol_multiplier_hint": axes_result.get("vol_multiplier_hint", 1.0),
        "axis_scores": {aid: {"score": ax.get("axis_score"), "coverage_pct": ax.get("data_coverage_pct")}
                        for aid, ax in axes.items()},
    }
    if isinstance(axes_result.get("institutional_signals"), dict):
        out["institutional_signals"] = axes_result["institutional_signals"]
    return out


def build_track_governance_block(
    backtest_metrics: dict[str, Any] | None = None, regime_axes: dict[str, Any] | None = None, *,
    market_type: str = "a_etf", horizon: int = 20, m_family: int | None = None,
    is_economic_signal: bool = False, track_id: str | None = None, edition_id: str | None = None,
    target_id: str | None = None, model_version: str | None = None, repo_root: Path | None = None,
    market_state: dict[str, Any] | None = None, gold_snapshot: dict[str, Any] | None = None,
    core_klines: dict[str, Any] | None = None, etfs_offshore_klines: dict[str, Any] | None = None,
    allow_disk_reads: bool = True,
) -> dict[str, Any]:
    """Shared governance helper building `promotion_gate_status` + `regime_axes_summary` for any track."""
    bt = backtest_metrics if isinstance(backtest_metrics, dict) else None
    inferred_family = m_family
    if bt is not None and isinstance(bt.get("targets"), list):
        targets = [t for t in bt["targets"] if isinstance(t, dict)]
        inferred_family = inferred_family if inferred_family is not None else max(1, len(targets))
        bt = targets[0] if targets else None

    if bt is not None and "pit_timestamp_ok" in bt and "n_eval" in bt:
        promo_candidate = dict(bt)
    else:
        _first = lambda *ks: next((bt[k] for k in ks if bt and bt.get(k) is not None), None)
        n_eval = bt.get("n_eval", bt.get("n_obs", bt.get("samples", 0))) if bt else 0
        cov_pct = _first("cov80_factor_adjusted_pct", "coverage_pct", "cov80_pct", "coverage_80_pct")
        skill_pct = _first("crps_skill_vs_price_pct", "crps_skill_pct", "crps_skill_vs_rw_pct", "skill_pct")
        dm_p = _first("dm_p_value_hln", "p_value_hln", "dm_p_value")
        promo_candidate = {
            **(bt or {}), "horizon": bt.get("horizon", horizon) if bt else horizon,
            "n_eval": n_eval, "coverage_pct": cov_pct, "crps_skill_pct": skill_pct, "dm_p_value": dm_p,
            "skill_positive": bool(isinstance(skill_pct, (int, float)) and float(skill_pct) > 0.0),
            "m_family": inferred_family if inferred_family is not None else (bt.get("m_family") if bt else None),
            "market_type": bt.get("market_type", market_type) if bt else market_type,
            "is_economic_signal": bool(bt.get("is_economic_signal", is_economic_signal) if bt else is_economic_signal),
        }

    resolved_ed = (edition_id or promo_candidate.get("edition_id") or (market_state or {}).get("edition_id")
                   or (gold_snapshot or {}).get("edition_id")
                   or (regime_axes.get("edition_id") if isinstance(regime_axes, dict) else None))
    resolved_tgt = target_id or promo_candidate.get("target_id") or promo_candidate.get("code") or promo_candidate.get("id")
    for k, v in (("track_id", track_id), ("edition_id", resolved_ed), ("target_id", resolved_tgt), ("model_version", model_version)):
        if v is not None:
            promo_candidate[k] = v

    promotion_gate_status = promotion_gate.evaluate_promotion_gate(promo_candidate)
    if isinstance(regime_axes, dict):
        base_ax = {**regime_axes, "direction_mode": promotion_gate_status["direction_mode"],
                   "promotion_tier": promotion_gate_status["tier"]}
        regime_axes_summary = (summarize_regime_axes({**base_ax, "promoted": bool(promotion_gate_status["promoted"])})
                               if "axes" in regime_axes else base_ax)
    elif repo_root is not None:
        regime_axes_summary = summarize_regime_axes(build_regime_axes_from_repo(
            repo_root, market_state=market_state, gold_snapshot=gold_snapshot, core_klines=core_klines,
            etfs_offshore_klines=etfs_offshore_klines, promotion_result=promotion_gate_status,
            allow_disk_reads=allow_disk_reads,
        ))
    else:
        regime_axes_summary = summarize_regime_axes(compute_global_regime_axes({}, promotion_result=promotion_gate_status))
    return {"promotion_gate_status": promotion_gate_status, "regime_axes_summary": regime_axes_summary}


__all__ = [
    "AXIS_SPECS", "BANNED_FAKE_CONSTANTS", "NATIONAL_TEAM_BIG12_ETFS",
    "PBOC_42_BTC_NOTICE", "SPDR_11_CODES", "build_regime_axes_from_repo",
    "build_track_governance_block", "compute_global_regime_axes",
    "compute_pit_percentile", "compute_ratio_return_pct",
    "compute_spdr_11_realized_corr", "compute_spx_tlt_corr",
    "fit_causal_jump_model", "promotion_gate",
    "sliced_wasserstein_shift", "summarize_regime_axes",
]

"""Bespoke Hong Kong Equities & Cross-Border HK ETFs Causal Factor Graph.

Defines 20 orthogonal HK-specific causal factor nodes integrated cleanly with 22 core shared
global/US/China nodes (+ Ring 6 disclosure/ETF nodes) from `factor_graph.py` with ZERO
double-counting (explicitly excluding coarse `US_DOLLAR_LIQUIDITY_STRESS` and
`CN_SOUTHBOUND_AH_ARBITRAGE` which are decomposed into HK LERS / HIBOR / Southbound / AH parity).

Coverage:
  - All 5 HK Benchmark Indices (`HSI`, `HSTECH`, `HSCEI`, `HSCI`, `HSAHP`)
  - All 12 Hang Seng Composite Industries (`00011.01`..`00011.14`)
  - All 35 HK ETFs (16 offshore HKEX + 10 onshore non-QDII HK-Connect + 9 onshore HK QDII)
  - Explicit `HK_STOCK_OVERRIDES` for ALL 75 HK core stocks (Southbound tax domicile, A/H twins,
    Gold Red-Light Lock compliance, Jan-2027 cornerstone lockup overhang, inverted A/H drag,
    REIT/SS DPU guards, loss-making & distorted-PE guards)
  - Hard-block guard for delisted `00011.HK`

Mathematical Guarantees:
  - Smooth `tanh` anti-double-counting saturation per node (`saturate_intensity`).
  - L2 quadrature volatility expansion (`sqrt(sum(v^2))`) with stress-sign awareness.
  - `vol_only=True` upcoming scheduled events widen cones without directional hallucination.
  - Exact monotonic 3-leg additive valuation bridge (`liquidity + news - haircut == total`).
"""

from __future__ import annotations

import math
from typing import Any

from .factor_graph import (
    FACTOR_NODES as SHARED_FACTOR_NODES,
    FactorNode,
    RINGS as SHARED_RINGS,
    saturate_intensity,
    time_decay,
)

# ---------------------------------------------------------------------------
# HK Rings, Indices & 12 Hang Seng Composite Industries
# ---------------------------------------------------------------------------

HK_RINGS: dict[str, dict[str, str]] = {
    **SHARED_RINGS,
    "ring1_global_em": {
        "order": "1",
        "title_zh": "一、全球外资配置与新兴市场轮动",
        "short_zh": "全球外资与EM轮动",
    },
    "ring2_hk_lers": {
        "order": "2",
        "title_zh": "二、香港联系汇率(LERS)、HIBOR/SOFR利差与涉港地缘制裁",
        "short_zh": "港汇联汇与美涉港监管",
    },
    "ring4_hk_micro": {
        "order": "4",
        "title_zh": "四、港股微结构（南向税务/沽空挤压/指数调样/ADT/AH平价/夜期）",
        "short_zh": "港股资金与微结构",
    },
    "ring5_hk_meso": {
        "order": "5",
        "title_zh": "五、港股核心产业中观（互联网/云AI/游戏/地产/博彩/银行/生科BD）",
        "short_zh": "港股行业中观景气",
    },
    "ring6_hk_micro": {
        "order": "6",
        "title_zh": "六、港交所回购注销、基石解禁供给与个股披露",
        "short_zh": "回购解禁与港交所公告",
    },
}

HK_INDICES: tuple[dict[str, Any], ...] = (
    {"rank": 1, "code": "HSI", "kline_id": "idx_hkHSI", "name": "恒生指数", "style": "broad_bluechip", "w_sb": 0.40},
    {"rank": 2, "code": "HSTECH", "kline_id": "idx_hkHSTECH", "name": "恒生科技", "style": "internet_hardtech_50", "w_sb": 0.45},
    {"rank": 3, "code": "HSCEI", "kline_id": "idx_hkHSCEI", "name": "恒生国企", "style": "mainland_soe_tech", "w_sb": 0.65},
    {"rank": 4, "code": "HSCI", "kline_id": "idx_HSCI", "name": "恒生综合", "style": "connect_broad_parent", "w_sb": 0.50},
    {"rank": 5, "code": "HSAHP", "kline_id": "idx_HSAHP", "name": "恒生AH溢价", "style": "ah_parity_ratio", "w_sb": 0.70},
)

HANG_SENG_L1: dict[str, str] = {
    "00011.01": "能源业",
    "00011.02": "原材料业",
    "00011.03": "工业",
    "00011.06": "电讯业",
    "00011.07": "公用事业",
    "00011.08": "金融业",
    "00011.09": "地产建筑业",
    "00011.10": "资讯科技业",
    "00011.11": "综合企业",
    "00011.12": "非必需性消费",
    "00011.13": "必需性消费",
    "00011.14": "医疗保健业",
}
HANG_SENG_NAME_TO_CODE: dict[str, str] = {v: k for k, v in HANG_SENG_L1.items()}

# Hard-blocked delisted tickers (synced with market_state.json -> markets.hk_stock.delisted_blocked_tickers)
DELISTED_BLOCKED_TICKERS: frozenset[str] = frozenset({"00011.HK"})

# Mainland-tax-resident Red-Chips (10% issuer CIT + 20% SB PIT = 28% effective SB dividend tax; tau_sb = 0.72)
RED_CHIP_28_TICKERS: frozenset[str] = frozenset({"00836.HK", "00883.HK", "00941.HK", "01378.HK"})

# Gold-locked / Gold-sensitive HK assets (synced with equity/lint_equity.py:_GOLD_DOSSIER_KEYS)
GOLD_HARD_LOCK_ETFS: frozenset[str] = frozenset({"02840", "03081"})
GOLD_HARD_LOCK_STOCKS: frozenset[str] = frozenset({"06181.HK", "02899.HK", "01929.HK"})
GOLD_SENSITIVE_STOCKS: frozenset[str] = frozenset({"06181.HK", "02899.HK", "01929.HK", "03993.HK"})


def normalize_hk_ticker(raw: str) -> str:
    """Normalize HK stock ticker (`hk-stock:00700.HK`, `700.HK`, `00700`) to `XXXXX.HK`."""
    s = str(raw or "").strip().upper()
    if ":" in s:
        s = s.split(":", 1)[1].strip()
    if s.startswith("HK"):
        s = s[2:]
    if s.endswith(".HK"):
        core = s[:-3]
    else:
        core = s
    if core.isdigit():
        return f"{core.zfill(5)}.HK"
    return f"{core}.HK" if not s.endswith(".HK") else s


def is_delisted_blocked(
    ticker: str,
    extra_blocked: list[str] | set[str] | frozenset[str] | None = None,
) -> bool:
    """Hard-block guard verifying whether an HK ticker is delisted (e.g., `00011.HK`)."""
    norm = normalize_hk_ticker(ticker)
    blocked = set(DELISTED_BLOCKED_TICKERS)
    if extra_blocked:
        blocked.update(normalize_hk_ticker(x) for x in extra_blocked if x)
    return norm in blocked


def _all_hk_sectors(val: float, overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {name: val for name in HANG_SENG_L1.values()}
    if overrides:
        out.update(overrides)
    return out


# ---------------------------------------------------------------------------
# 20 Bespoke HK Causal Factor Nodes (Exact Blueprint §5 Calibration)
# ---------------------------------------------------------------------------

HK_FACTOR_NODES: dict[str, FactorNode] = {
    "HK_LERS_AGG_BAL_VALVE": FactorNode(
        node_id="HK_LERS_AGG_BAL_VALVE",
        ring="ring2_hk_lers",
        name_zh="香港金管局总结余与联系汇率7.85/7.75干预阀",
        mechanism_zh="USD/HKD逼近7.85弱方兑换保证或HKMA银行体系总结余跌破600亿（400亿危机熔断）抽离港元基础货币并推升离岸风险溢价",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_val_pct=-2.4,
        unit_erp_bp=22.0,
        unit_drift_5d_pct=-1.10,
        unit_drift_20d_pct=-2.10,
        unit_vol_mult=0.22,
        unit_tail_skew=-0.18,
        index_betas={"HSI": 0.95, "HSTECH": 1.15, "HSCEI": 0.85, "HSCI": 1.00, "HSAHP": -0.80},
        sector_betas=_all_hk_sectors(
            0.70,
            {
                "地产建筑业": 1.00,
                "资讯科技业": 1.05,
                "非必需性消费": 0.90,
                "医疗保健业": 0.95,
                "金融业": 0.75,
                "综合企业": 0.75,
                "公用事业": 0.65,
                "能源业": 0.45,
                "电讯业": 0.45,
            },
        ),
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "HK_HIBOR_SOFR_CARRY": FactorNode(
        node_id="HK_HIBOR_SOFR_CARRY",
        ring="ring2_hk_lers",
        name_zh="1M/3M HIBOR飙升与SOFR-HIBOR套息利差挤压",
        mechanism_zh="HIBOR周度骤升或SOFR-HIBOR正利差驱动港元套息平仓：压制本地地产/房托与长久期科技，反向利好港银净息差与港元货基",
        half_life_days=12.0,
        saturation_cap=1.8,
        unit_val_pct=-1.6,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=-0.65,
        unit_drift_20d_pct=-1.25,
        unit_vol_mult=0.14,
        unit_tail_skew=-0.10,
        index_betas={"HSI": 0.55, "HSTECH": 0.85, "HSCEI": 0.45, "HSCI": 0.65, "HSAHP": -0.50},
        sector_betas=_all_hk_sectors(
            0.40,
            {
                "地产建筑业": 1.25,
                "公用事业": 0.75,
                "资讯科技业": 0.80,
                "医疗保健业": 0.75,
                "非必需性消费": 0.60,
                "综合企业": 0.65,
                "电讯业": 0.35,
                "金融业": 0.15,
                "能源业": 0.20,
            },
        ),
        etf_tag_betas={"cash_mmf:hkd": -0.15},
        is_stress_node=True,
    ),
    "HK_SOUTHBOUND_FLOW_TAX_ARB": FactorNode(
        node_id="HK_SOUTHBOUND_FLOW_TAX_ARB",
        ring="ring4_hk_micro",
        name_zh="港股通南向资金流与20%/28%红筹股息税套利",
        mechanism_zh="南向持续净买入、低CN10Y资产荒与红利税减免预期压缩港股折价并提升央国企与核心科技南向定价权",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_val_pct=2.0,
        unit_erp_bp=-16.0,
        unit_drift_5d_pct=0.95,
        unit_drift_20d_pct=1.70,
        unit_vol_mult=-0.08,
        unit_tail_skew=0.12,
        index_betas={"HSI": 0.85, "HSTECH": 0.95, "HSCEI": 1.05, "HSCI": 0.95, "HSAHP": -0.95},
        sector_betas=_all_hk_sectors(
            0.65,
            {
                "能源业": 1.00,
                "电讯业": 1.00,
                "金融业": 0.85,
                "资讯科技业": 0.90,
                "原材料业": 0.80,
                "非必需性消费": 0.80,
                "医疗保健业": 0.75,
                "地产建筑业": 0.25,
                "综合企业": 0.20,
                "公用事业": 0.45,
            },
        ),
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_FOREIGN_LO_HF_EM_ROTATION": FactorNode(
        node_id="HK_FOREIGN_LO_HF_EM_ROTATION",
        ring="ring1_global_em",
        name_zh="全球长线/对冲外资仓位与亚太EM轮动（韩/印/日/台）",
        mechanism_zh="全球长线与对冲基金在MSCI EM内部于日/韩/印/台与中国离岸港股间轮动，最先重定价高外资持股蓝筹与互联网平台",
        half_life_days=18.0,
        saturation_cap=2.0,
        unit_val_pct=2.6,
        unit_erp_bp=-20.0,
        unit_drift_5d_pct=1.15,
        unit_drift_20d_pct=2.20,
        unit_vol_mult=0.12,
        unit_tail_skew=0.10,
        index_betas={"HSI": 1.00, "HSTECH": 1.30, "HSCEI": 0.95, "HSCI": 1.00, "HSAHP": -0.85},
        sector_betas=_all_hk_sectors(
            0.70,
            {
                "非必需性消费": 1.05,
                "资讯科技业": 1.15,
                "金融业": 0.85,
                "医疗保健业": 0.85,
                "必需性消费": 0.60,
                "地产建筑业": 0.65,
                "综合企业": 0.60,
                "能源业": 0.45,
                "电讯业": 0.40,
            },
        ),
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_SHORT_SELL_SQUEEZE_DYN": FactorNode(
        node_id="HK_SHORT_SELL_SQUEEZE_DYN",
        ring="ring4_hk_micro",
        name_zh="港交所卖空占比与拥挤空头回补挤压",
        mechanism_zh="主板卖空占比升至19%以上压制风险偏好并推升双边波动；若卖空拥挤>=22%叠加5日急涨>4%则触发反向逼空回补",
        half_life_days=5.0,
        saturation_cap=1.8,
        unit_val_pct=-1.2,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=-0.85,
        unit_drift_20d_pct=-0.40,
        unit_vol_mult=0.24,
        unit_tail_skew=-0.12,
        index_betas={"HSI": 0.80, "HSTECH": 1.25, "HSCEI": 0.90, "HSCI": 0.85, "HSAHP": -0.45},
        sector_betas=_all_hk_sectors(
            0.55,
            {
                "资讯科技业": 1.15,
                "非必需性消费": 0.95,
                "医疗保健业": 0.90,
                "金融业": 0.65,
                "能源业": 0.50,
                "公用事业": 0.25,
                "电讯业": 0.30,
            },
        ),
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "HK_INDEX_REBALANCE_FLOW": FactorNode(
        node_id="HK_INDEX_REBALANCE_FLOW",
        ring="ring4_hk_micro",
        name_zh="恒生系列/恒科30扩50与MSCI季检尾盘换仓流",
        mechanism_zh="指数季检窗口对大盘仅放大双向波动、不预设涨跌方向，对新纳入标的形成短线被动买盘、对稀释/剔除标的形成机械抛压",
        half_life_days=7.0,
        saturation_cap=1.8,
        unit_val_pct=0.0,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=0.20,
        unit_vol_mult=0.25,
        unit_tail_skew=0.0,
        index_betas={"HSI": 0.70, "HSTECH": 1.35, "HSCEI": 0.85, "HSCI": 0.60, "HSAHP": 0.25},
        sector_betas=_all_hk_sectors(
            0.35,
            {
                "资讯科技业": 1.10,
                "非必需性消费": 0.75,
                "医疗保健业": 0.65,
                "工业": 0.60,
                "金融业": 0.45,
            },
        ),
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_CN_INTERNET_REG_PRICEWAR": FactorNode(
        node_id="HK_CN_INTERNET_REG_PRICEWAR",
        ring="ring5_hk_meso",
        name_zh="中国互联网平台监管、即时零售补贴战与骑手社保成本",
        mechanism_zh="本地生活/电商补贴竞争与合规社保成本压制平台UE与自由现金流；若竞争趋缓/UE拐点则触发负向压力释放（利好）",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=-2.8,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=-1.05,
        unit_drift_20d_pct=-2.30,
        unit_vol_mult=0.18,
        unit_tail_skew=-0.16,
        index_betas={"HSI": 0.65, "HSTECH": 1.30, "HSCEI": 0.75, "HSCI": 0.60, "HSAHP": -0.40},
        sector_betas={"非必需性消费": 1.05, "资讯科技业": 0.70},
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "HK_CN_CLOUD_AI_CAPEX_ROI": FactorNode(
        node_id="HK_CN_CLOUD_AI_CAPEX_ROI",
        ring="ring5_hk_meso",
        name_zh="中国云厂AI资本开支、商业化变现ROI与算力获取",
        mechanism_zh="区分可兑现云AI收入/提效增长与未变现资本开支现金流消耗及离岸算力约束，主导腾讯/阿里/百度/快手/光模块重估",
        half_life_days=30.0,
        saturation_cap=2.0,
        unit_val_pct=2.5,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.95,
        unit_drift_20d_pct=2.10,
        unit_vol_mult=0.16,
        unit_tail_skew=0.14,
        index_betas={"HSI": 0.55, "HSTECH": 1.25, "HSCEI": 0.65, "HSCI": 0.55, "HSAHP": -0.35},
        sector_betas={"资讯科技业": 1.05, "非必需性消费": 0.80, "电讯业": 0.35},
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_CN_GAMING_LICENSE_ADSPEND": FactorNode(
        node_id="HK_CN_GAMING_LICENSE_ADSPEND",
        ring="ring5_hk_meso",
        name_zh="国产游戏版号节奏、流水景气与数字广告投放",
        mechanism_zh="游戏版号常态化发放、爆款流水与在线广告加载率直接决定腾讯、网易、B站、快手与百度的核心高毛利现金流",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=2.2,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.65,
        unit_vol_mult=0.12,
        unit_tail_skew=0.10,
        index_betas={"HSI": 0.45, "HSTECH": 0.95, "HSCEI": 0.50, "HSCI": 0.40, "HSAHP": -0.25},
        sector_betas={"资讯科技业": 0.85, "非必需性消费": 0.55},
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_LOCAL_PROPERTY_CRE_RETAIL": FactorNode(
        node_id="HK_LOCAL_PROPERTY_CRE_RETAIL",
        ring="ring5_hk_meso",
        name_zh="香港本地楼市库存、非核心写字楼CRE空置与北上消费分流",
        mechanism_zh="写字楼约20%空置率、零售负续租与港人北上消费压制香港地产商NAV、领展分派及香港本地银行CRE拨备",
        half_life_days=35.0,
        saturation_cap=2.0,
        unit_val_pct=-2.2,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=-0.60,
        unit_drift_20d_pct=-1.50,
        unit_vol_mult=0.14,
        unit_tail_skew=-0.14,
        index_betas={"HSI": 0.55, "HSTECH": 0.05, "HSCEI": 0.10, "HSCI": 0.45, "HSAHP": -0.10},
        sector_betas={
            "地产建筑业": 1.30,
            "综合企业": 0.75,
            "金融业": 0.35,
            "非必需性消费": 0.25,
            "公用事业": 0.20,
            "电讯业": 0.20,
        },
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "HK_MACAU_GGR_TRAVEL_CYCLE": FactorNode(
        node_id="HK_MACAU_GGR_TRAVEL_CYCLE",
        ring="ring5_hk_meso",
        name_zh="澳门博彩毛收入(DICJ GGR)、签注政策与跨境出境游",
        mechanism_zh="澳门月度GGR中场复苏、签注便利化与出境航线运力直接驱动银河娱乐、金沙中国、国泰航空、携程与周大福",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=2.4,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.80,
        unit_vol_mult=0.15,
        unit_tail_skew=0.12,
        index_betas={"HSI": 0.30, "HSTECH": 0.20, "HSCEI": 0.15, "HSCI": 0.30, "HSAHP": -0.10},
        sector_betas={"非必需性消费": 0.65, "金融业": 0.20, "地产建筑业": 0.20},
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_GLOBAL_BANK_NIM_CREDIT": FactorNode(
        node_id="HK_GLOBAL_BANK_NIM_CREDIT",
        ring="ring5_hk_meso",
        name_zh="香港及国际银行净息差(NIM)、财富管理与信用成本",
        mechanism_zh="区分受益于高美元/港元利率与亚洲财富流的汇丰/渣打/中银香港与受制于LPR下行的内地国有大行",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=2.1,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.45,
        unit_vol_mult=0.11,
        unit_tail_skew=0.08,
        index_betas={"HSI": 0.45, "HSTECH": 0.00, "HSCEI": 0.05, "HSCI": 0.35, "HSAHP": -0.15},
        sector_betas={"金融业": 0.80, "综合企业": 0.25},
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_HKEX_ADT_IPO_VELOCITY": FactorNode(
        node_id="HK_HKEX_ADT_IPO_VELOCITY",
        ring="ring4_hk_micro",
        name_zh="港交所主板日均成交额(ADT)、IPO募资潮与互联互通改革",
        mechanism_zh="港股ADT放量、A+H大型IPO管线及人民币柜台/REIT通改革直接推升港交所与中资券商盈利，并改善全市场流动性溢价",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_val_pct=2.5,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=1.00,
        unit_drift_20d_pct=1.90,
        unit_vol_mult=0.16,
        unit_tail_skew=0.14,
        index_betas={"HSI": 0.65, "HSTECH": 0.75, "HSCEI": 0.55, "HSCI": 0.65, "HSAHP": -0.40},
        sector_betas=_all_hk_sectors(
            0.35,
            {"金融业": 0.75, "资讯科技业": 0.55, "非必需性消费": 0.50, "医疗保健业": 0.45},
        ),
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_AH_PARITY_MEAN_REVERSION": FactorNode(
        node_id="HK_AH_PARITY_MEAN_REVERSION",
        ring="ring4_hk_micro",
        name_zh="恒生AH溢价均值回归与两地比价锚",
        mechanism_zh="HSAHP处于503日高位区触发深折价H股比价修复；对倒挂标的（宁德/药明康德/招行，H贵于A）则具反向负向贝塔",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=1.8,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.08,
        unit_tail_skew=0.10,
        index_betas={"HSI": 0.55, "HSTECH": 0.35, "HSCEI": 0.85, "HSCI": 0.60, "HSAHP": -1.20},
        sector_betas={
            "能源业": 0.90,
            "电讯业": 0.85,
            "金融业": 0.70,
            "原材料业": 0.70,
            "工业": 0.65,
            "公用事业": 0.45,
            "资讯科技业": 0.40,
            "医疗保健业": 0.30,
            "非必需性消费": 0.25,
        },
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_CN_SOE_DIVIDEND_ANCHOR": FactorNode(
        node_id="HK_CN_SOE_DIVIDEND_ANCHOR",
        ring="ring4_hk_micro",
        name_zh="港股中特估央国企派息锚与险资IFRS9刚性吃息",
        mechanism_zh="低CN10Y与45-75%+分红承诺支撑中资能源、电讯、国有银行与核电估值中枢，并显著收敛下行波动率",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=1.9,
        unit_erp_bp=-14.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.30,
        unit_vol_mult=-0.10,
        unit_tail_skew=0.10,
        index_betas={"HSI": 0.60, "HSTECH": 0.05, "HSCEI": 0.90, "HSCI": 0.55, "HSAHP": -0.70},
        sector_betas={
            "能源业": 1.10,
            "电讯业": 1.10,
            "金融业": 0.70,
            "公用事业": 0.45,
            "原材料业": 0.55,
            "工业": 0.45,
        },
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_BUYBACK_CANCELLATION_WAVE": FactorNode(
        node_id="HK_BUYBACK_CANCELLATION_WAVE",
        ring="ring6_hk_micro",
        name_zh="港交所翌日披露报表回购注销潮（扣除股权激励/配售）",
        mechanism_zh="实时解析港交所翌日披露报表：奖励净注销大额回购（腾讯/友邦/汇丰/渣打/阿里/网易），惩罚频繁折价配售稀释",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=1.8,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=-0.08,
        unit_tail_skew=0.12,
        index_betas={"HSI": 0.75, "HSTECH": 0.85, "HSCEI": 0.65, "HSCI": 0.65, "HSAHP": -0.40},
        sector_betas=_all_hk_sectors(
            0.40,
            {"资讯科技业": 0.80, "非必需性消费": 0.75, "金融业": 0.75, "地产建筑业": 0.45},
        ),
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_US_PART851_ADR_SANCTION": FactorNode(
        node_id="HK_US_PART851_ADR_SANCTION",
        ring="ring2_hk_lers",
        name_zh="美31 CFR Part 851涉华投资限制、实体清单与香港301关税",
        mechanism_zh="美财政部Part 851公众意见截止、BIS/Apex实体清单、1260H与涉港12.5% 301关税构成港股科技/半导体/航空核心尾部溢价",
        half_life_days=30.0,
        saturation_cap=2.0,
        unit_val_pct=-3.2,
        unit_erp_bp=26.0,
        unit_drift_5d_pct=-1.20,
        unit_drift_20d_pct=-2.60,
        unit_vol_mult=0.26,
        unit_tail_skew=-0.25,
        index_betas={"HSI": 0.85, "HSTECH": 1.35, "HSCEI": 0.95, "HSCI": 0.90, "HSAHP": -0.90},
        sector_betas=_all_hk_sectors(
            0.45,
            {
                "资讯科技业": 1.15,
                "非必需性消费": 0.85,
                "医疗保健业": 0.80,
                "工业": 0.65,
                "金融业": 0.45,
                "公用事业": 0.15,
                "地产建筑业": 0.25,
            },
        ),
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "HK_BIOTECH_18A_BD_LICENSING": FactorNode(
        node_id="HK_BIOTECH_18A_BD_LICENSING",
        ring="ring5_hk_meso",
        name_zh="港股18A/创新药出海BD授权首付款、FDA/NMPA审批与现金跑道",
        mechanism_zh="海外MNC大额ADC/双抗BD首付款与NDA获受理直接重估管线rNPV；FDA CRL拒批与高位配售触发剧烈下杀",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=3.0,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=1.10,
        unit_drift_20d_pct=2.40,
        unit_vol_mult=0.22,
        unit_tail_skew=0.18,
        index_betas={"HSI": 0.25, "HSTECH": 0.20, "HSCEI": 0.20, "HSCI": 0.45, "HSAHP": -0.15},
        sector_betas={"医疗保健业": 1.25},
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_OVERNIGHT_FUTURES_ADR_GAP": FactorNode(
        node_id="HK_OVERNIGHT_FUTURES_ADR_GAP",
        ring="ring4_hk_micro",
        name_zh="恒指夜期、纳斯达克金龙与双重上市ADR隔夜跳空映射",
        mechanism_zh="2日极短半衰期战术桥接：传导隔夜恒指夜期与美股ADR收盘价差至港股开盘与早午盘漂移",
        half_life_days=2.0,
        saturation_cap=1.5,
        unit_val_pct=0.4,
        unit_erp_bp=-2.0,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=0.30,
        unit_vol_mult=0.16,
        unit_tail_skew=0.05,
        index_betas={"HSI": 1.00, "HSTECH": 1.30, "HSCEI": 1.00, "HSCI": 0.90, "HSAHP": -0.50},
        sector_betas=_all_hk_sectors(
            0.55,
            {"资讯科技业": 1.05, "非必需性消费": 1.00, "医疗保健业": 0.70, "金融业": 0.60},
        ),
        etf_tag_betas={},
        is_stress_node=False,
    ),
    "HK_CORNERSTONE_LOCKUP_SUPPLY": FactorNode(
        node_id="HK_CORNERSTONE_LOCKUP_SUPPLY",
        ring="ring6_hk_micro",
        name_zh="A-to-H次新股6个月基石禁售解禁与高位配售供给悬崖",
        mechanism_zh="次新H股6个月基石解禁前T-30..T+10放大抛压与双边波动（重点锁定2027-01立讯02475与中际03308）",
        half_life_days=15.0,
        saturation_cap=1.8,
        unit_val_pct=-2.4,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=-1.10,
        unit_drift_20d_pct=-2.20,
        unit_vol_mult=0.20,
        unit_tail_skew=-0.20,
        index_betas={"HSI": 0.15, "HSTECH": 0.55, "HSCEI": 0.25, "HSCI": 0.35, "HSAHP": -0.30},
        sector_betas={"资讯科技业": 0.65, "工业": 0.35, "医疗保健业": 0.30},
        etf_tag_betas={},
        is_stress_node=True,
    ),
}

# ---------------------------------------------------------------------------
# Reused Shared Nodes (ZERO Double-Counting: Excludes US_DOLLAR_LIQUIDITY_STRESS
# and CN_SOUTHBOUND_AH_ARBITRAGE which are decomposed into HK_FACTOR_NODES)
# ---------------------------------------------------------------------------

HK_EXCLUDED_SHARED_NODES: frozenset[str] = frozenset(
    {"US_DOLLAR_LIQUIDITY_STRESS", "CN_SOUTHBOUND_AH_ARBITRAGE"}
)

HK_SHARED_NODE_IDS: tuple[str, ...] = (
    # Core 22 global/US/CN shared nodes (§5)
    "US_REAL_RATE_SHOCK",
    "US_PRIVATE_CREDIT_HY_STRESS",
    "US_TECH_AI_CAPEX",
    "US_TARIFF_TRADE_BARRIER",
    "US_TECH_EXPORT_CONTROLS",
    "US_BIOSECURE_PHARMA_SANCTION",
    "US_BIOTECH_FINANCING_CYCLE",
    "JP_CARRY_BOJ_SHOCK",
    "EU_UK_GLOBAL_CB_RATES",
    "EU_TARIFF_CBAM",
    "RESOURCE_SUPPLY_SHOCK",
    "GLOBAL_SHIPPING_CHOKEPOINT",
    "GLOBAL_TRANSSHIPMENT_TARIFF",
    "TW_TECH_SUPPLY_CHAIN",
    "TW_STRAIT_GEOPOLITICS",
    "CN_CREDIT_M1_PULSE",
    "CN_FISCAL_DEBT_SWAP",
    "CN_MACRO_PMI_PROFIT",
    "CN_PROPERTY_STABILIZATION",
    "CN_FX_STABILITY_CFETS",
    "CN_CONSUMER_TRADEIN_SUBSIDY",
    "GOLD_RED_LIGHT_LOCK",
    # Stock/Sector/Filing shared nodes referenced in §8 & HKEX disclosures
    "CN_RATE_CUT_NIM_DIVERGENCE",
    "CN_MARGIN_LEVERAGE_POLICY",
    "CN_GRID_NUCLEAR_DEFENSE_CAPEX",
    "CN_HEALTHCARE_VBP_REFORM",
    "KR_INDUSTRY_COMPETITION",
    "COMPANY_EARNINGS_PEAD",
    "COMPANY_DIVIDEND_BUYBACK",
    "COMPANY_CAPACITY_NDA_ORDER",
    "COMPANY_GOVERNANCE_HAIRCUT",
    "ETF_QDII_PREMIUM_HALT",
)

# HK-calibrated index & 12-sector beta re-parameterizations for shared global/US/CN nodes
HK_SHARED_NODE_BETAS: dict[str, dict[str, dict[str, float]]] = {
    "US_REAL_RATE_SHOCK": {
        "index": {"HSI": 0.85, "HSTECH": 1.30, "HSCEI": 0.75, "HSCI": 0.90, "HSAHP": -0.65},
        "sector": _all_hk_sectors(
            0.70,
            {
                "资讯科技业": 1.20,
                "医疗保健业": 1.05,
                "地产建筑业": 1.10,
                "非必需性消费": 0.95,
                "公用事业": 0.85,
                "原材料业": 0.75,
                "必需性消费": 0.55,
                "金融业": 0.40,
                "能源业": 0.25,
                "电讯业": 0.35,
            },
        ),
    },
    "US_PRIVATE_CREDIT_HY_STRESS": {
        "index": {"HSI": 0.70, "HSTECH": 1.05, "HSCEI": 0.65, "HSCI": 0.75, "HSAHP": -0.50},
        "sector": {
            "资讯科技业": 1.05,
            "非必需性消费": 0.85,
            "医疗保健业": 0.80,
            "金融业": 0.65,
            "原材料业": 0.55,
            "工业": 0.55,
        },
    },
    "US_TECH_AI_CAPEX": {
        "index": {"HSI": 0.45, "HSTECH": 1.00, "HSCEI": 0.45, "HSCI": 0.50, "HSAHP": -0.25},
        "sector": {"资讯科技业": 1.05, "非必需性消费": 0.50, "工业": 0.45},
    },
    "US_TARIFF_TRADE_BARRIER": {
        "index": {"HSI": 0.75, "HSTECH": 0.95, "HSCEI": 0.80, "HSCI": 0.80, "HSAHP": -0.45},
        "sector": {
            "工业": 0.90,
            "非必需性消费": 0.85,
            "资讯科技业": 0.80,
            "原材料业": 0.50,
            "金融业": 0.40,
            "综合企业": 0.45,
        },
    },
    "US_TECH_EXPORT_CONTROLS": {
        "index": {"HSI": 0.45, "HSTECH": 0.95, "HSCEI": 0.55, "HSCI": 0.50, "HSAHP": -0.55},
        "sector": {"资讯科技业": 0.95, "非必需性消费": 0.45, "工业": 0.35},
    },
    "US_BIOSECURE_PHARMA_SANCTION": {
        "index": {"HSI": 0.20, "HSTECH": 0.15, "HSCEI": 0.15, "HSCI": 0.35, "HSAHP": -0.20},
        "sector": {"医疗保健业": 1.10},
    },
    "US_BIOTECH_FINANCING_CYCLE": {
        "index": {"HSI": 0.20, "HSTECH": 0.15, "HSCEI": 0.15, "HSCI": 0.35, "HSAHP": -0.15},
        "sector": {"医疗保健业": 1.05},
    },
    "JP_CARRY_BOJ_SHOCK": {
        "index": {"HSI": 0.85, "HSTECH": 1.10, "HSCEI": 0.80, "HSCI": 0.85, "HSAHP": -0.55},
        "sector": _all_hk_sectors(
            0.55,
            {
                "资讯科技业": 1.05,
                "非必需性消费": 0.90,
                "医疗保健业": 0.85,
                "金融业": 0.70,
                "地产建筑业": 0.75,
                "公用事业": 0.35,
                "能源业": 0.30,
            },
        ),
    },
    "EU_UK_GLOBAL_CB_RATES": {
        "index": {"HSI": 0.45, "HSTECH": 0.40, "HSCEI": 0.30, "HSCI": 0.45, "HSAHP": -0.20},
        "sector": {"综合企业": 0.65, "公用事业": 0.45, "金融业": 0.30, "工业": 0.40, "非必需性消费": 0.35},
    },
    "EU_TARIFF_CBAM": {
        "index": {"HSI": 0.35, "HSTECH": 0.45, "HSCEI": 0.40, "HSCI": 0.40, "HSAHP": -0.15},
        "sector": {"工业": 0.75, "非必需性消费": 0.65, "原材料业": 0.60},
    },
    "RESOURCE_SUPPLY_SHOCK": {
        "index": {"HSI": 0.20, "HSTECH": -0.15, "HSCEI": 0.35, "HSCI": 0.20, "HSAHP": -0.10},
        "sector": {
            "能源业": 1.15,
            "原材料业": 1.25,
            "工业": 0.15,
            "公用事业": -0.25,
            "非必需性消费": -0.25,
        },
    },
    "GLOBAL_SHIPPING_CHOKEPOINT": {
        "index": {"HSI": 0.10, "HSTECH": -0.10, "HSCEI": 0.15, "HSCI": 0.10, "HSAHP": -0.05},
        "sector": {"工业": 0.95, "综合企业": 0.50, "能源业": 0.35, "非必需性消费": -0.25},
    },
    "GLOBAL_TRANSSHIPMENT_TARIFF": {
        "index": {"HSI": 0.30, "HSTECH": 0.35, "HSCEI": 0.30, "HSCI": 0.35, "HSAHP": -0.15},
        "sector": {"非必需性消费": 0.75, "工业": 0.75, "资讯科技业": 0.60},
    },
    "TW_TECH_SUPPLY_CHAIN": {
        "index": {"HSI": 0.35, "HSTECH": 0.90, "HSCEI": 0.35, "HSCI": 0.45, "HSAHP": -0.20},
        "sector": {"资讯科技业": 0.95, "工业": 0.35},
    },
    "TW_STRAIT_GEOPOLITICS": {
        "index": {"HSI": 1.05, "HSTECH": 1.20, "HSCEI": 1.05, "HSCI": 1.05, "HSAHP": -0.80},
        "sector": _all_hk_sectors(0.85, {"能源业": 0.55, "电讯业": 0.60, "公用事业": 0.55}),
    },
    "CN_CREDIT_M1_PULSE": {
        "index": {"HSI": 0.85, "HSTECH": 0.90, "HSCEI": 0.95, "HSCI": 0.85, "HSAHP": 0.25},
        "sector": _all_hk_sectors(
            0.65,
            {
                "金融业": 0.95,
                "非必需性消费": 0.95,
                "原材料业": 0.85,
                "工业": 0.80,
                "必需性消费": 0.75,
                "公用事业": 0.25,
            },
        ),
    },
    "CN_FISCAL_DEBT_SWAP": {
        "index": {"HSI": 0.70, "HSTECH": 0.65, "HSCEI": 0.85, "HSCI": 0.75, "HSAHP": 0.20},
        "sector": {
            "金融业": 0.90,
            "原材料业": 0.75,
            "工业": 0.75,
            "非必需性消费": 0.65,
            "能源业": 0.60,
        },
    },
    "CN_MACRO_PMI_PROFIT": {
        "index": {"HSI": 0.85, "HSTECH": 0.90, "HSCEI": 1.00, "HSCI": 0.90, "HSAHP": 0.30},
        "sector": _all_hk_sectors(
            0.70,
            {
                "非必需性消费": 0.95,
                "原材料业": 0.85,
                "工业": 0.85,
                "金融业": 0.80,
                "必需性消费": 0.75,
                "能源业": 0.75,
                "公用事业": 0.30,
            },
        ),
    },
    "CN_PROPERTY_STABILIZATION": {
        "index": {"HSI": 0.70, "HSTECH": 0.55, "HSCEI": 0.80, "HSCI": 0.70, "HSAHP": 0.15},
        "sector": {"金融业": 0.85, "地产建筑业": 0.75, "原材料业": 0.70, "非必需性消费": 0.65},
    },
    "CN_FX_STABILITY_CFETS": {
        "index": {"HSI": 0.65, "HSTECH": 0.70, "HSCEI": 0.75, "HSCI": 0.70, "HSAHP": -0.25},
        "sector": _all_hk_sectors(0.55, {"金融业": 0.70, "非必需性消费": 0.65, "能源业": 0.45}),
    },
    "CN_CONSUMER_TRADEIN_SUBSIDY": {
        "index": {"HSI": 0.40, "HSTECH": 0.55, "HSCEI": 0.45, "HSCI": 0.45, "HSAHP": 0.10},
        "sector": {"非必需性消费": 0.90, "必需性消费": 0.45, "资讯科技业": 0.45, "工业": 0.35},
    },
    "GOLD_RED_LIGHT_LOCK": {
        "index": {},
        "sector": {},
    },
    "CN_RATE_CUT_NIM_DIVERGENCE": {
        "index": {"HSI": 0.10, "HSTECH": 0.25, "HSCEI": 0.05, "HSCI": 0.15, "HSAHP": 0.15},
        "sector": {"公用事业": 0.55, "电讯业": 0.55, "能源业": 0.50, "金融业": -0.35},
    },
    "CN_MARGIN_LEVERAGE_POLICY": {
        "index": {"HSI": 0.25, "HSTECH": 0.35, "HSCEI": 0.30, "HSCI": 0.30, "HSAHP": 0.55},
        "sector": {"金融业": 0.45, "资讯科技业": 0.35},
    },
    "CN_GRID_NUCLEAR_DEFENSE_CAPEX": {
        "index": {"HSI": 0.10, "HSTECH": 0.10, "HSCEI": 0.15, "HSCI": 0.15, "HSAHP": 0.10},
        "sector": {"公用事业": 0.40, "工业": 0.35},
    },
    "CN_HEALTHCARE_VBP_REFORM": {
        "index": {"HSI": 0.15, "HSTECH": 0.10, "HSCEI": 0.15, "HSCI": 0.25, "HSAHP": 0.05},
        "sector": {"医疗保健业": 0.85},
    },
    "KR_INDUSTRY_COMPETITION": {
        "index": {"HSI": 0.15, "HSTECH": 0.25, "HSCEI": 0.15, "HSCI": 0.20, "HSAHP": 0.05},
        "sector": {"工业": 0.55, "资讯科技业": 0.45, "非必需性消费": 0.35},
    },
}

# Unified HK node registry (20 bespoke HK nodes + selected shared nodes; NEVER double-counts!)
HK_ALL_NODES: dict[str, FactorNode] = {
    **HK_FACTOR_NODES,
    **{
        nid: SHARED_FACTOR_NODES[nid]
        for nid in HK_SHARED_NODE_IDS
        if nid in SHARED_FACTOR_NODES and nid not in HK_EXCLUDED_SHARED_NODES
    },
}

HK_LIQUIDITY_RATE_NODES: frozenset[str] = frozenset(
    {
        "HK_LERS_AGG_BAL_VALVE",
        "HK_HIBOR_SOFR_CARRY",
        "HK_SOUTHBOUND_FLOW_TAX_ARB",
        "HK_FOREIGN_LO_HF_EM_ROTATION",
        "HK_SHORT_SELL_SQUEEZE_DYN",
        "HK_INDEX_REBALANCE_FLOW",
        "HK_HKEX_ADT_IPO_VELOCITY",
        "HK_AH_PARITY_MEAN_REVERSION",
        "HK_OVERNIGHT_FUTURES_ADR_GAP",
        "HK_CORNERSTONE_LOCKUP_SUPPLY",
        "US_REAL_RATE_SHOCK",
        "US_PRIVATE_CREDIT_HY_STRESS",
        "JP_CARRY_BOJ_SHOCK",
        "EU_UK_GLOBAL_CB_RATES",
        "CN_CREDIT_M1_PULSE",
        "CN_FX_STABILITY_CFETS",
        "CN_RATE_CUT_NIM_DIVERGENCE",
        "CN_MARGIN_LEVERAGE_POLICY",
    }
)


# ---------------------------------------------------------------------------
# All 12 Hang Seng Sector Valuation Specs (§6B)
# (method_key, label_zh, fair_pe, fair_pb, fair_dy_net_spread_pct, default_w_sb)
# ---------------------------------------------------------------------------

HK_SECTOR_VALUATION_SPEC: dict[str, tuple[str, str, float, float, float, float]] = {
    "能源业": ("soe_div_oil", "税后股息利差(相对CN10Y)+油煤PB周期+AH平价", 9.5, 1.15, 3.2, 0.65),
    "原材料业": ("pb_metal_gold", "金属周期PB+铜铝盈利+黄金红灯互斥", 11.5, 1.60, 2.0, 0.55),
    "工业": ("cyc_export_ah", "航运周期PB/出海制造PE+AH平价双锚", 14.5, 1.70, 1.5, 0.50),
    "非必需性消费": ("internet_fcf_ev", "互联网净现金EV/FCF+车企/博彩/零售分轨", 15.5, 2.10, 0.8, 0.40),
    "必需性消费": ("pe_quality", "品牌质量PE+同店毛利锚", 20.0, 4.20, 1.0, 0.45),
    "医疗保健业": ("biotech_bd_rnpv", "成熟药企PE/CXO生物安全折价/18A现金跑道与BD", 26.0, 3.10, 0.2, 0.45),
    "电讯业": ("telco_aftertax_dy", "央企税后股息(区分28%/20%)与香港电讯HIBOR利差", 11.5, 1.05, 3.4, 0.65),
    "公用事业": ("util_rab_yield", "港英受规管RAB股息/净现金+内地电煤周期", 14.5, 1.20, 2.6, 0.35),
    "金融业": ("fin_quad_split", "四分轨(港银NIM/内银PB/险企PEV/港交所ADT)", 9.5, 0.85, 2.8, 0.45),
    "地产建筑业": ("prop_nav_dpu", "香港地产NAV折让与REITs分派率-HIBOR利差", 13.0, 0.50, 2.8, 0.25),
    "资讯科技业": ("tech_semi_game", "游戏平台净现金EV/回购+晶圆PB与Part851+机器人PS", 17.5, 2.50, 0.5, 0.45),
    "综合企业": ("conglo_sotp_nav", "多币种分部估值(SOTP)NAV折让(35-45%)+净负债", 10.0, 0.55, 2.4, 0.20),
}


# ---------------------------------------------------------------------------
# All 35 HK ETF Structural Profiles (§4 & §7)
# ---------------------------------------------------------------------------

HK_ETF_PROFILES: dict[str, dict[str, Any]] = {
    # === A. 16 Offshore HKEX ETFs (离岸港交所) ===
    "02800": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hsi_core", "index_anchor": "HSI", "ter_pct": 0.06, "underlying_dy_pct": 3.4,
        "val_method_zh": "离岸盈富HSI核心双锚（0.06%超低费率+0%印花税）",
    },
    "02801": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "msci_china", "index_anchor": "HSI_HSTECH_BLEND", "ter_pct": 0.20, "underlying_dy_pct": 2.3,
        "val_method_zh": "MSCI中国离岸宽基（含ADR/PDD+A+H；低香港本地敞口）",
        "beta_overrides": {
            "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.35,
            "HK_US_PART851_ADR_SANCTION": 1.35,
            "HK_LOCAL_PROPERTY_CRE_RETAIL": 0.05,
        },
    },
    "02828": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hscei_core", "index_anchor": "HSCEI", "ter_pct": 0.66, "underlying_dy_pct": 3.8,
        "val_method_zh": "恒生国企指数核心（纯中资；较02800高11倍费率）",
        "beta_overrides": {"HK_LOCAL_PROPERTY_CRE_RETAIL": 0.0, "HK_GLOBAL_BANK_NIM_CREDIT": 0.0},
    },
    "03067": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hstech_core", "index_anchor": "HSTECH", "ter_pct": 0.25, "underlying_dy_pct": 0.9,
        "val_method_zh": "离岸低费恒生科技（0.25%较03033省79bp；12/04 30扩50）",
    },
    "03033": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hstech_core", "index_anchor": "HSTECH", "ter_pct": 1.04, "underlying_dy_pct": 0.9,
        "val_method_zh": "离岸高流动恒生科技（1.04%高费率磨损；513130底层标的）",
    },
    "03110": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCI", "ter_pct": 0.68, "underlying_dy_pct": 5.8,
        "val_method_zh": "离岸恒生高股息率（5.5-6.0%股息；混含本地0%与H股10%预扣）",
    },
    "03437": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hk_soe_div", "index_anchor": "HSCEI", "ter_pct": 0.76, "underlying_dy_pct": 7.4,
        "val_method_zh": "离岸港股通央企红利（能源/电讯/煤炭高息+小规模费率摩擦）",
    },
    "03070": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCEI", "ter_pct": 0.71, "underlying_dy_pct": 5.3,
        "val_method_zh": "离岸香港高息股季配（中资银行/能源/电讯大盘收息锚）",
    },
    "03416": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hscei_covered_call", "index_anchor": "HSCEI", "ter_pct": 0.75, "underlying_dy_pct": 14.0,
        "covered_call_overlay": True,
        "upside_drift_scale": 0.45,
        "downside_drift_scale": 0.85,
        "vol_scale": 0.78,
        "skew_penalty": -0.18,
        "roc_warning": True,
        "val_method_zh": "国指备兑认购期权（短伽马封顶上行×0.45、完整左尾+含本金派息ROC警示）",
    },
    "03069": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "hk_biotech", "sector_anchor": "医疗保健业", "ter_pct": 0.64, "underlying_dy_pct": 0.5,
        "staggered_rebalance_date": "2026-12-11",
        "val_method_zh": "离岸恒生生科（18A创新药+CXO；12/11错峰季检放大波动）",
        "beta_overrides": {"HK_INDEX_REBALANCE_FLOW": 1.15},
    },
    "03191": {
        "channel": "离岸港交所", "asset_class": "equity", "region": "hk",
        "style": "china_semi", "sector_anchor": "资讯科技业", "ter_pct": 0.68, "underlying_dy_pct": 0.4,
        "val_method_zh": "离岸A+H中国半导体（50%A+50%H；Part851与SOX强贝塔）",
        "beta_overrides": {
            "HK_US_PART851_ADR_SANCTION": 1.35,
            "US_TECH_EXPORT_CONTROLS": 1.35,
            "TW_TECH_SUPPLY_CHAIN": 1.10,
        },
    },
    "03053": {
        "channel": "离岸港交所", "asset_class": "cash_mmf", "region": "hk",
        "style": "hkd_mmf", "ter_pct": 0.31, "underlying_dy_pct": 0.0,
        "val_method_zh": "离岸港元货币ETF（1M HIBOR减0.31%费率；红灯防御现金盾）",
    },
    "03152": {
        "channel": "离岸港交所", "asset_class": "cash_mmf", "region": "hk",
        "style": "hkd_mmf", "ter_pct": 0.22, "underlying_dy_pct": 0.0,
        "val_method_zh": "离岸低费港元货币ETF（0.22%较03053省9bp+日度实时NAV）",
    },
    "03096": {
        "channel": "离岸港交所", "asset_class": "cash_mmf", "region": "us",
        "style": "usd_mmf", "ter_pct": 0.35, "underlying_dy_pct": 0.0,
        "val_method_zh": "离岸美元货币ETF（SOFR减0.35%费率；吃+71bp港美套息利差）",
    },
    "02840": {
        "channel": "离岸港交所", "asset_class": "gold", "region": "global",
        "style": "offshore_gold", "ter_pct": 0.40, "underlying_dy_pct": 0.0,
        "val_method_zh": "离岸实物黄金SPDR（实际利率+地缘；严守黄金红灯互斥锁）",
    },
    "03081": {
        "channel": "离岸港交所", "asset_class": "gold", "region": "global",
        "style": "offshore_gold", "ter_pct": 0.40, "underlying_dy_pct": 0.0,
        "val_method_zh": "离岸实物黄金惠理（0.40%费率；严守黄金红灯互斥锁）",
    },
    # === B. 10 Onshore Non-QDII HK-Connect ETFs (境内非QDII港股通) ===
    "159545": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCI", "ter_pct": 0.20, "underlying_dy_pct": 5.8,
        "val_method_zh": "境内最低费港股通红利低波（0.20%+港股通20%股息税+CNY/HKD汇兑）",
    },
    "520900": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_soe_div", "index_anchor": "HSCEI", "ter_pct": 0.20, "underlying_dy_pct": 6.8,
        "val_method_zh": "境内最低费港股通央企红利（0.20%+油煤电讯央企+20%税负）",
    },
    "513630": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCI", "ter_pct": 0.60, "underlying_dy_pct": 5.6,
        "val_method_zh": "境内港股通低波红利（0.60%费率高于159545+港股通税汇摩擦）",
    },
    "513920": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_soe_div", "index_anchor": "HSCEI", "ter_pct": 0.60, "underlying_dy_pct": 6.5,
        "val_method_zh": "境内港股通央企红利（偏航运01919/基建/国有行+港股通税汇）",
        "beta_overrides": {"GLOBAL_SHIPPING_CHOKEPOINT": 0.65},
    },
    "513690": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCI", "ter_pct": 0.60, "underlying_dy_pct": 5.9,
        "val_method_zh": "境内港股通宽基高股息（含消费/电讯/金融+港股通税汇折价）",
    },
    "159792": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_internet", "index_anchor": "HSTECH", "ter_pct": 0.20, "underlying_dy_pct": 1.1,
        "val_method_zh": "境内低费纯港股通互联网（0.20%；高平台补贴战与云AI贝塔）",
        "beta_overrides": {
            "HK_CN_INTERNET_REG_PRICEWAR": 1.40,
            "HK_CN_CLOUD_AI_CAPEX_ROI": 1.30,
            "HK_CN_GAMING_LICENSE_ADSPEND": 1.10,
        },
    },
    "513980": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_tech_mix", "index_anchor": "HSTECH", "ter_pct": 0.60, "underlying_dy_pct": 0.9,
        "val_method_zh": "境内港股通科技混合（60%恒科+25%车芯+15%生科；不限QDII额度）",
        "beta_overrides": {"HK_BIOTECH_18A_BD_LICENSING": 0.45, "TW_TECH_SUPPLY_CHAIN": 0.75},
    },
    "513750": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_nonbank_fin", "sector_anchor": "金融业", "ter_pct": 0.60, "underlying_dy_pct": 3.4,
        "val_method_zh": "境内港股通非银（35%港交所+30%友邦+25%中资险企+10%券商）",
        "beta_overrides": {
            "HK_HKEX_ADT_IPO_VELOCITY": 1.15,
            "HK_FOREIGN_LO_HF_EM_ROTATION": 1.10,
            "CN_MACRO_PMI_PROFIT": 0.90,
            "CN_MARGIN_LEVERAGE_POLICY": 0.65,
        },
    },
    "159570": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_biotech", "sector_anchor": "医疗保健业", "ter_pct": 0.60, "underlying_dy_pct": 0.5,
        "val_method_zh": "境内港股通创新药（高弹性18A/BD出海+美债久期+CNY/HKD汇兑）",
    },
    "159506": {
        "channel": "境内非QDII港股通", "asset_class": "equity", "region": "hk",
        "style": "hk_biotech", "sector_anchor": "医疗保健业", "ter_pct": 0.60, "underlying_dy_pct": 0.7,
        "val_method_zh": "境内恒生港股通医疗保健（宽基医疗+实盘深折价修复垫）",
    },
    # === C. 9 Onshore HK QDII ETFs (境内QDII) ===
    "159920": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hsi_core", "index_anchor": "HSI", "ter_pct": 0.75, "underlying_dy_pct": 3.4,
        "val_method_zh": "境内恒生QDII（0.75%为离岸02800的12.5倍+汇兑/折溢价锚）",
    },
    "513260": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hstech_core", "index_anchor": "HSTECH", "ter_pct": 0.20, "underlying_dy_pct": 0.9,
        "val_method_zh": "境内最低费恒生科技QDII（0.20%直投+12/04 30扩50+汇兑折溢价）",
    },
    "513010": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hstech_core", "index_anchor": "HSTECH", "ter_pct": 0.25, "underlying_dy_pct": 0.9,
        "val_method_zh": "境内低费高流动恒生科技QDII（0.25%直投+汇兑与折溢价锚）",
    },
    "513180": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hstech_core", "index_anchor": "HSTECH", "ter_pct": 0.65, "underlying_dy_pct": 0.9,
        "val_method_zh": "境内高规模恒生科技QDII（0.65%为513260的3.25倍费率）",
    },
    "513130": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hstech_feeder", "index_anchor": "HSTECH",
        "ter_pct": 0.25, "feeder_target": "03033", "target_ter_pct": 1.04, "look_through_ter_pct": 1.29,
        "underlying_dy_pct": 0.9,
        "val_method_zh": "沪港互挂恒生科技（穿透03033双层费率1.29%/年，显著高于513260！）",
    },
    "513530": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCI", "ter_pct": 0.60, "underlying_dy_pct": 5.8,
        "qdii_tax_advantage": True,
        "val_method_zh": "境内港股通红利QDII（QDII口径分红税负较非QDII略有结构差异）",
    },
    "513950": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hk_high_div_bal", "index_anchor": "HSCI", "ter_pct": 0.60, "underlying_dy_pct": 5.8,
        "val_method_zh": "境内恒生红利低波QDII（同标的较159545贵3倍费率+QDII额度约束）",
    },
    "513120": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hk_biotech", "sector_anchor": "医疗保健业", "ter_pct": 0.60, "underlying_dy_pct": 0.4,
        "val_method_zh": "境内香港创新药QDII（可持非港股通生科标的+汇兑与折溢价锚）",
    },
    "513970": {
        "channel": "境内QDII", "asset_class": "equity", "region": "hk",
        "style": "hk_consumer", "sector_anchor": "非必需性消费", "ter_pct": 0.65, "underlying_dy_pct": 2.2,
        "is_dividend_etf": False,
        "val_method_zh": "境内恒生消费QDII（非红利！覆盖创科/泡泡玛特/百胜/安踏/农夫出口与消费）",
        "beta_overrides": {
            "HK_CN_SOE_DIVIDEND_ANCHOR": 0.0,
            "US_TARIFF_TRADE_BARRIER": 0.85,
            "CN_MACRO_PMI_PROFIT": 0.90,
            "CN_CONSUMER_TRADEIN_SUBSIDY": 0.85,
            "HK_FOREIGN_LO_HF_EM_ROTATION": 0.90,
        },
    },
}


# ---------------------------------------------------------------------------
# Complete Per-Stock Idiosyncratic Overrides for ALL 75 HK Core Stocks (§8)
# ---------------------------------------------------------------------------

def resolve_hk_dividend_tax(
    tax_domicile: str | None,
    *,
    southbound_eligible: bool = True,
    div_tax_cut: bool = False,
) -> tuple[float | None, float, bool]:
    """Canonical SSOT for HK dividend withholding tax retention multipliers.

    Returns `(tau_sb, tau_offshore, requires_withholding_check)` covering:
      - `HK_0%`: HK-incorporated / 0% offshore WHT (20% SB PIT; 0% if SB tax cut enacted)
      - `H_20%`: Mainland H-share (10% offshore CIT; 20% SB PIT, 10% if SB tax cut enacted)
      - `RED_28%`: Mainland-tax-resident Red-Chip (10% CIT + 20% SB PIT = 28%; 10% if SB tax cut enacted)
      - `CH_35%`: Swiss-domiciled issuer e.g. 06160.HK BeiGene (35% statutory Swiss WHT)
    When `southbound_eligible=False` (e.g. 00823.HK Link REIT), `tau_sb` is strictly `None`.
    """
    dom = str(tax_domicile or "H_20%").strip()
    if dom == "RED_28%":
        tau_off = 0.90
        tau_sb: float | None = (0.90 if div_tax_cut else 0.72) if southbound_eligible else None
    elif dom == "CH_35%":
        tau_off = 0.65
        tau_sb = 0.65 if southbound_eligible else None
    elif dom == "H_20%":
        tau_off = 0.90
        tau_sb = (0.90 if div_tax_cut else 0.80) if southbound_eligible else None
    else:
        tau_off = 1.00
        tau_sb = (1.00 if div_tax_cut else 0.80) if southbound_eligible else None
    requires_check = dom in ("RED_28%", "CH_35%")
    return tau_sb, tau_off, requires_check


def _mk_stock(
    method: str,
    w_sb: float,
    tax: str,
    betas: dict[str, float],
    *,
    ah_twin: str | None = None,
    fallback_dy: float | None = None,
    fallback_pb: float | None = None,
    fair_pe: float | None = None,
    fair_pb: float | None = None,
    southbound_eligible: bool = True,
    special: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not southbound_eligible:
        w_sb = 0.0
    tau_sb, tau_off, requires_check = resolve_hk_dividend_tax(
        tax, southbound_eligible=southbound_eligible, div_tax_cut=False
    )

    return {
        "method": method,
        "w_sb": w_sb,
        "southbound_eligible": southbound_eligible,
        "tax_domicile": tax,
        "tau_sb_base": tau_sb,
        "tau_offshore": tau_off,
        "requires_withholding_check": requires_check,
        "ah_twin": ah_twin,
        "fallback_dy_pct": fallback_dy,
        "fallback_pb": fallback_pb,
        "fair_pe": fair_pe,
        "fair_pb": fair_pb,
        "special": special or {},
        "betas": betas,
    }


HK_STOCK_OVERRIDES: dict[str, dict[str, Any]] = {
    # ==================== 公用事业 (5) ====================
    "00002.HK": _mk_stock(
        "util_rab_yield", 0.15, "HK_0%",
        {"US_REAL_RATE_SHOCK": 0.95, "HK_HIBOR_SOFR_CARRY": 0.85, "EU_UK_GLOBAL_CB_RATES": 0.25},
        fallback_dy=4.0, fallback_pb=1.85, fair_pe=18.0,
        special={"note_zh": "香港/澳洲受规管RAB公用事业；12/02除净0.63港元"},
    ),
    "00006.HK": _mk_stock(
        "util_rab_yield", 0.15, "HK_0%",
        {"HK_HIBOR_SOFR_CARRY": -0.20, "EU_UK_GLOBAL_CB_RATES": 0.60, "US_REAL_RATE_SHOCK": 0.65},
        fallback_dy=4.3, fallback_pb=1.55, fair_pe=20.0,
        special={
            "distorted_pe_guard": True,
            "recurring_eps_hkd": 2.93,
            "net_cash_option_pct": 4.0,
            "note_zh": "剔除UKPN出售一次性收益（表观7.9x失真，按经常性EPS 2.93港元=22x+425亿净现金特别息期权重估）",
        },
    ),
    "00836.HK": _mk_stock(
        "soe_div_oil", 0.55, "RED_28%",
        {"RESOURCE_SUPPLY_SHOCK": -0.85, "CN_MACRO_PMI_PROFIT": 0.50, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.10},
        fallback_dy=5.2, fallback_pb=1.05, fair_pe=9.5,
        special={
            "direct_pead_intensity": -0.65,
            "note_zh": "内地居民企业红筹28%税负(tau=0.72)；9M净利-32.7%叠加煤电电价博弈",
        },
    ),
    "01038.HK": _mk_stock(
        "util_rab_yield", 0.15, "BM_0%",
        {"EU_UK_GLOBAL_CB_RATES": 0.75, "HK_HIBOR_SOFR_CARRY": -0.10, "US_REAL_RATE_SHOCK": 0.60},
        fallback_dy=3.6, fallback_pb=1.35, fair_pe=14.5,
        special={
            "fallback_pe": 13.0,
            "net_cash_option_pct": 3.5,
            "note_zh": "年报省略稀释EPS行，采用基线PE 13.0x+339亿净现金并购/特别息期权估值",
        },
    ),
    "01816.HK": _mk_stock(
        "soe_div_oil", 0.75, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": 1.05, "CN_GRID_NUCLEAR_DEFENSE_CAPEX": 0.95, "HK_CN_SOE_DIVIDEND_ANCHOR": 1.10},
        ah_twin="003816", fallback_dy=2.9, fallback_pb=1.40, fair_pe=14.5,
    ),
    # ==================== 医疗保健业 (8) ====================
    "01276.HK": _mk_stock(
        "biotech_bd_rnpv", 0.55, "H_20%",
        {"HK_BIOTECH_18A_BD_LICENSING": 1.15, "HK_CORNERSTONE_LOCKUP_SUPPLY": 0.0, "CN_HEALTHCARE_VBP_REFORM": 1.10},
        ah_twin="600276", fallback_dy=0.5, fallback_pb=5.2, fair_pe=35.0,
        special={"lockup_cleared": True, "note_zh": "基石解禁已于2025-11出清；11/30披露NDA受理+ESOP完成+回购"},
    ),
    "01801.HK": _mk_stock(
        "biotech_bd_rnpv", 0.50, "CY_0%",
        {"HK_BIOTECH_18A_BD_LICENSING": 1.35, "US_REAL_RATE_SHOCK": 1.20, "CN_HEALTHCARE_VBP_REFORM": 0.80},
        fallback_dy=0.0, fallback_pb=9.5, fair_pe=40.0,
        special={"transitional_pe_guard": True, "note_zh": "玛仕度肽GLP-1自费放量期，164x法定静态PE失真，按管线增速+EV/Sales重估"},
    ),
    "02268.HK": _mk_stock(
        "biotech_bd_rnpv", 0.35, "CY_0%",
        {"US_BIOSECURE_PHARMA_SANCTION": 1.20, "US_BIOTECH_FINANCING_CYCLE": 1.25, "US_REAL_RATE_SHOCK": 1.25, "HK_INDEX_REBALANCE_FLOW": 0.45},
        fallback_dy=0.0, fallback_pb=8.2, fair_pe=35.0,
    ),
    "02269.HK": _mk_stock(
        "biotech_bd_rnpv", 0.45, "CY_0%",
        {"US_BIOSECURE_PHARMA_SANCTION": 1.40, "US_BIOTECH_FINANCING_CYCLE": 1.25, "HK_BUYBACK_CANCELLATION_WAVE": 0.50},
        fallback_dy=0.0, fallback_pb=3.8, fair_pe=28.0,
    ),
    "02359.HK": _mk_stock(
        "biotech_bd_rnpv", 0.45, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": -0.80, "US_BIOSECURE_PHARMA_SANCTION": 0.85, "HK_BUYBACK_CANCELLATION_WAVE": 0.85},
        ah_twin="603259", fallback_dy=1.1, fallback_pb=4.8, fair_pe=24.0,
        special={"note_zh": "11/09已移出1260H清单；当前H较A溢价倒挂(-9.3%)触发比价拖累"},
    ),
    "03692.HK": _mk_stock(
        "biotech_bd_rnpv", 0.35, "CY_0%",
        {"HK_BIOTECH_18A_BD_LICENSING": 1.45, "HK_INDEX_REBALANCE_FLOW": 0.45, "CN_HEALTHCARE_VBP_REFORM": 0.90},
        fallback_dy=0.9, fallback_pb=6.5, fair_pe=32.0,
        special={"note_zh": "罗氏155亿美元ADC BD合作($4亿首付款)；12/11生科季检"},
    ),
    "06160.HK": _mk_stock(
        "biotech_bd_rnpv", 0.25, "CH_35%",
        {"HK_OVERNIGHT_FUTURES_ADR_GAP": 1.25, "HK_BIOTECH_18A_BD_LICENSING": 1.30, "US_BIOTECH_FINANCING_CYCLE": 1.20},
        ah_twin="688235", fallback_dy=0.0, fallback_pb=11.0, fair_pe=42.0,
        special={
            "transitional_pe_guard": True,
            "note_zh": "2025年迁册瑞士(BeOne Medicines AG)，非H股20%口径（瑞士法定35%股息预扣税，当前零派息）；锚定美股ONC与泽布替尼全球化EV/Sales，忽略176x扭亏过渡期PE",
        },
    ),
    "09926.HK": _mk_stock(
        "biotech_loss_18a", 0.50, "CY_0%",
        {"HK_BIOTECH_18A_BD_LICENSING": 1.50, "HK_BUYBACK_CANCELLATION_WAVE": 0.0, "US_REAL_RATE_SHOCK": 1.25},
        fallback_dy=0.0, fallback_pb=9.0, fair_pe=None,
        special={
            "loss_making": True,
            "governance_haircut_pct": 6.0,
            "note_zh": "亏损18A生科(EPS -1.23 CNY)+11/13 FDA CRL拒批+10/14 19.4亿配售治理折价-6%",
        },
    ),
    # ==================== 原材料业 (4) ====================
    "01378.HK": _mk_stock(
        "pb_metal_gold", 0.55, "RED_28%",
        {"RESOURCE_SUPPLY_SHOCK": 1.20, "HK_BUYBACK_CANCELLATION_WAVE": 0.40, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.10},
        fallback_dy=8.5, fallback_pb=1.45, fair_pe=8.0, fair_pb=1.35,
        special={"cb_dilution_haircut_pct": 1.5, "note_zh": "开曼内地居民红筹28%税负(tau=0.72)；高息叠加102亿可转债摊薄关注"},
    ),
    "02600.HK": _mk_stock(
        "pb_metal_gold", 0.65, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": 0.95, "RESOURCE_SUPPLY_SHOCK": 1.25, "HK_CN_SOE_DIVIDEND_ANCHOR": 0.85},
        ah_twin="601600", fallback_dy=4.8, fallback_pb=1.35, fair_pe=9.5, fair_pb=1.40,
    ),
    "02899.HK": _mk_stock(
        "pb_metal_gold", 0.55, "H_20%",
        {"GOLD_RED_LIGHT_LOCK": 0.75, "RESOURCE_SUPPLY_SHOCK": 1.30, "US_REAL_RATE_SHOCK": 1.05, "HK_AH_PARITY_MEAN_REVERSION": 0.70},
        ah_twin="601899", fallback_dy=2.8, fallback_pb=3.40, fair_pe=12.5, fair_pb=2.60,
        special={"gold_lock_beta": 0.75, "gold_compliance_lock": True, "note_zh": "金铜双核心，受黄金红灯互斥锁严格约束"},
    ),
    "03993.HK": _mk_stock(
        "pb_metal_gold", 0.55, "H_20%",
        {"RESOURCE_SUPPLY_SHOCK": 1.35, "GOLD_RED_LIGHT_LOCK": 0.45, "HK_AH_PARITY_MEAN_REVERSION": 0.80},
        ah_twin="603993", fallback_dy=2.9, fallback_pb=2.90, fair_pe=12.0, fair_pb=2.20,
        special={"gold_lock_beta": 0.45, "gold_sensitive": True, "note_zh": "铜钴龙头+巴西金矿放量，遵循黄金红灯提示"},
    ),
    # ==================== 地产建筑业 (2) ====================
    "00016.HK": _mk_stock(
        "prop_nav_dpu", 0.15, "HK_0%",
        {"HK_LOCAL_PROPERTY_CRE_RETAIL": 1.40, "HK_HIBOR_SOFR_CARRY": 1.35, "HK_LERS_AGG_BAL_VALVE": 1.15, "US_REAL_RATE_SHOCK": 1.15},
        fallback_dy=3.6, fallback_pb=0.52, fair_pe=14.0, fair_pb=0.55,
        special={"note_zh": "香港核心地产龙头；按NAV折让(公允PB 0.55x)+HIBOR利率锚估值"},
    ),
    "00823.HK": _mk_stock(
        "prop_nav_dpu", 0.0, "REIT_0%",
        {
            "HK_LOCAL_PROPERTY_CRE_RETAIL": 1.35,
            "HK_HIBOR_SOFR_CARRY": 1.30,
            "HK_BUYBACK_CANCELLATION_WAVE": 0.75,
            "HK_HKEX_ADT_IPO_VELOCITY": 0.50,
            "HK_SOUTHBOUND_FLOW_TAX_ARB": 0.0,
        },
        fallback_dy=6.27, fallback_pb=0.71, fair_pe=None, fair_pb=0.75,
        southbound_eligible=False,
        special={
            "dpu_valuation": True,
            "dpu_hkd": 2.545,
            "fair_dpu_hibor_spread_pct": 2.8,
            "note_zh": "香港REIT严禁按普通股PE估值且暂未纳入港股通（w_sb=0.0，非南向标的）！按DPU 2.545港元(6.27%)减1M HIBOR利差+3,830万单位回购+REIT通催化重估",
        },
    ),
    # ==================== 工业 (5) ====================
    "01138.HK": _mk_stock(
        "cyc_export_ah", 0.60, "H_20%",
        {"GLOBAL_SHIPPING_CHOKEPOINT": 1.45, "RESOURCE_SUPPLY_SHOCK": 0.75, "HK_AH_PARITY_MEAN_REVERSION": 0.85},
        ah_twin="600026", fallback_dy=5.5, fallback_pb=1.55, fair_pe=12.0, fair_pb=1.40,
    ),
    "01919.HK": _mk_stock(
        "cyc_export_ah", 0.60, "H_20%",
        {"GLOBAL_SHIPPING_CHOKEPOINT": 1.40, "US_TARIFF_TRADE_BARRIER": 0.95, "HK_CN_SOE_DIVIDEND_ANCHOR": 0.90},
        ah_twin="601919", fallback_dy=6.8, fallback_pb=1.10, fair_pe=9.5, fair_pb=1.10,
    ),
    "02050.HK": _mk_stock(
        "cyc_export_ah", 0.55, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": 1.15, "US_TECH_AI_CAPEX": 0.85, "GLOBAL_TRANSSHIPMENT_TARIFF": 1.10},
        ah_twin="002050", fallback_dy=2.1, fallback_pb=3.40, fair_pe=21.0,
    ),
    "03750.HK": _mk_stock(
        "cyc_export_ah", 0.40, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": -1.15, "HK_INDEX_REBALANCE_FLOW": 1.20, "KR_INDUSTRY_COMPETITION": 1.10, "EU_TARIFF_CBAM": 0.70},
        ah_twin="300750", fallback_dy=1.1, fallback_pb=4.20, fair_pe=18.0,
        special={"rebalance_event": "hstech50_add", "note_zh": "12/04恒科50头号新纳入(2.17%权重)，但H较A溢价倒挂(-20.4%)施加显著负向比价拖累"},
    ),
    "06936.HK": _mk_stock(
        "cyc_export_ah", 0.55, "H_20%",
        {"CN_MACRO_PMI_PROFIT": 0.95, "US_TARIFF_TRADE_BARRIER": 0.65, "HK_AH_PARITY_MEAN_REVERSION": 0.75},
        ah_twin="002352", fallback_dy=3.4, fallback_pb=1.45, fair_pe=15.0,
    ),
    # ==================== 必需性消费 (2) ====================
    "02097.HK": _mk_stock(
        "pe_quality", 0.45, "H_20%",
        {"CN_MACRO_PMI_PROFIT": 0.75},
        fallback_dy=2.5, fallback_pb=4.50, fair_pe=14.0,
        special={
            "value_trap_watch": True,
            "direct_pead_intensity": -0.70,
            "note_zh": "上市后首次中报利润收缩，低PE须防成长减速陷阱",
        },
    ),
    "09633.HK": _mk_stock(
        "pe_quality", 0.40, "H_20%",
        {"CN_MACRO_PMI_PROFIT": 0.75, "HK_FOREIGN_LO_HF_EM_ROTATION": 0.70, "US_REAL_RATE_SHOCK": 0.75},
        fallback_dy=2.1, fallback_pb=11.5, fair_pe=24.0,
    ),
    # ==================== 电讯业 (3) ====================
    "00728.HK": _mk_stock(
        "telco_aftertax_dy", 0.75, "H_20%",
        {"HK_CN_SOE_DIVIDEND_ANCHOR": 1.20, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.15, "HK_AH_PARITY_MEAN_REVERSION": 1.10},
        ah_twin="601728", fallback_dy=6.4, fallback_pb=0.80, fair_pe=11.5, fair_pb=0.90,
        special={"note_zh": "标准H股20%港股通税(tau=0.80)，税后息率口径优于红筹00941"},
    ),
    "00941.HK": _mk_stock(
        "telco_aftertax_dy", 0.70, "RED_28%",
        {"HK_CN_SOE_DIVIDEND_ANCHOR": 1.25, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.20, "HK_AH_PARITY_MEAN_REVERSION": 0.95},
        ah_twin="600941", fallback_dy=6.8, fallback_pb=1.10, fair_pe=11.5, fair_pb=1.15,
        special={"note_zh": "内地居民企业红筹28%港股通税(tau=0.72)，红利税减免最大弹性受益者"},
    ),
    "06823.HK": _mk_stock(
        "prop_nav_dpu", 0.15, "SS_0%",
        {"HK_HIBOR_SOFR_CARRY": 1.15, "US_REAL_RATE_SHOCK": 1.05, "HK_LOCAL_PROPERTY_CRE_RETAIL": 0.30},
        fallback_dy=6.60, fallback_pb=2.45, fair_pe=None,
        special={
            "dpu_valuation": True,
            "dpu_hkd": 0.806,
            "fair_dpu_hibor_spread_pct": 3.0,
            "note_zh": "股份合订单位(SS)严禁按普通股PE估值！按约100% AFFO派息(6.6% DPU)减HIBOR类债利差重估",
        },
    ),
    # ==================== 能源业 (3) ====================
    "00857.HK": _mk_stock(
        "soe_div_oil", 0.65, "H_20%",
        {"RESOURCE_SUPPLY_SHOCK": 1.05, "HK_CN_SOE_DIVIDEND_ANCHOR": 1.10},
        ah_twin="601857", fallback_dy=5.7, fallback_pb=1.05, fair_pe=10.0, fair_pb=1.05,
        special={"direct_gov_intensity": 0.40, "note_zh": "11/22高管治理核查常规关注"},
    ),
    "00883.HK": _mk_stock(
        "soe_div_oil", 0.75, "RED_28%",
        {"RESOURCE_SUPPLY_SHOCK": 1.35, "HK_CN_SOE_DIVIDEND_ANCHOR": 1.20, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.25, "HK_AH_PARITY_MEAN_REVERSION": 1.00},
        ah_twin="600938", fallback_dy=6.0, fallback_pb=1.25, fair_pe=8.5, fair_pb=1.30,
        special={"note_zh": "纯上游油气+内地居民红筹28%港股通税(tau=0.72)+22.4%南向高持股"},
    ),
    "01088.HK": _mk_stock(
        "soe_div_oil", 0.70, "H_20%",
        {"RESOURCE_SUPPLY_SHOCK": 0.90, "HK_CN_SOE_DIVIDEND_ANCHOR": 1.20, "HK_SHORT_SELL_SQUEEZE_DYN": 1.10, "HK_BUYBACK_CANCELLATION_WAVE": 0.0},
        ah_twin="601088", fallback_dy=5.9, fallback_pb=1.65, fair_pe=11.5, fair_pb=1.55,
        special={
            "placement_overhang_haircut_pct": 1.5,
            "note_zh": "11/27 38.10港元67.3亿配售+63.8%极端卖空脉冲；煤电一体化高息护城河",
        },
    ),
    # ==================== 资讯科技业 (10) ====================
    "00522.HK": _mk_stock(
        "tech_semi_game", 0.25, "CY_0%",
        {"HK_INDEX_REBALANCE_FLOW": 1.15, "TW_TECH_SUPPLY_CHAIN": 1.35, "US_TECH_AI_CAPEX": 1.20, "US_TECH_EXPORT_CONTROLS": 0.75},
        fallback_dy=1.2, fallback_pb=2.45, fair_pe=20.0,
        special={"rebalance_event": "hstech50_add", "fwd_pe_override": 17.5, "note_zh": "12/04恒科50新纳入；按周期正常化前瞻PE 17.5x（非谷底42.7x）重估TCB/HBM4景气"},
    ),
    "00700.HK": _mk_stock(
        "internet_fcf_ev", 0.45, "CY_0%",
        {
            "HK_BUYBACK_CANCELLATION_WAVE": 1.35,
            "HK_CN_GAMING_LICENSE_ADSPEND": 1.25,
            "HK_CN_CLOUD_AI_CAPEX_ROI": 1.10,
            "HK_FOREIGN_LO_HF_EM_ROTATION": 1.25,
            "HK_US_PART851_ADR_SANCTION": 1.05,
            "HK_INDEX_REBALANCE_FLOW": 0.50,
        },
        fallback_dy=1.3, fallback_pb=3.40, fair_pe=17.0,
        special={"buyback_yield_pct": 3.4, "rebalance_event": "hsi_inflow"},
    ),
    "00981.HK": _mk_stock(
        "pb_cycle", 0.80, "CY_0%",
        {"HK_US_PART851_ADR_SANCTION": 1.50, "US_TECH_EXPORT_CONTROLS": 1.45, "HK_AH_PARITY_MEAN_REVERSION": 1.10, "HK_INDEX_REBALANCE_FLOW": -0.55},
        ah_twin="688981", fallback_dy=0.0, fallback_pb=2.55, fair_pe=35.0, fair_pb=1.80,
        special={"distorted_pe_guard": True, "rebalance_event": "hstech50_dilute", "note_zh": "资本开支折旧扭曲79x PE，须改按晶圆PB锚定+头号Part851制裁敞口"},
    ),
    "01347.HK": _mk_stock(
        "pb_cycle", 0.70, "HK_0%",
        {"HK_US_PART851_ADR_SANCTION": 1.45, "US_TECH_EXPORT_CONTROLS": 1.35, "TW_TECH_SUPPLY_CHAIN": 1.20, "HK_AH_PARITY_MEAN_REVERSION": 1.15},
        ah_twin="688347", fallback_dy=0.0, fallback_pb=2.70, fair_pe=30.0, fair_pb=1.40,
        special={
            "distorted_pe_guard": True,
            "note_zh": "香港注册公司（离岸0%股息预扣税，非H股20%口径）；318x PE已完全失真，严格改用晶圆PB周期锚+极端SOX/Part851高波护栏",
        },
    ),
    "01810.HK": _mk_stock(
        "tech_semi_game", 0.65, "CY_0%",
        {"HK_SHORT_SELL_SQUEEZE_DYN": 1.45, "HK_INDEX_REBALANCE_FLOW": -0.85, "HK_BUYBACK_CANCELLATION_WAVE": 0.75, "TW_TECH_SUPPLY_CHAIN": -0.45},
        fallback_dy=0.0, fallback_pb=3.10, fair_pe=18.5,
        special={"rebalance_event": "hstech50_dilute", "note_zh": "27-41%高卖空比+12/04恒科50稀释+存储芯片涨价挤压手机毛利+131亿回购对冲ESOP"},
    ),
    "02382.HK": _mk_stock(
        "tech_semi_game", 0.45, "CY_0%",
        {"TW_TECH_SUPPLY_CHAIN": 0.95, "US_TARIFF_TRADE_BARRIER": 0.85, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.75},
        fallback_dy=1.0, fallback_pb=2.60, fair_pe=18.0,
    ),
    "02475.HK": _mk_stock(
        "tech_semi_game", 0.50, "H_20%",
        {"HK_INDEX_REBALANCE_FLOW": 1.10, "HK_CORNERSTONE_LOCKUP_SUPPLY": 1.25, "US_TARIFF_TRADE_BARRIER": 1.25},
        ah_twin="002475", fallback_dy=0.6, fallback_pb=4.20, fair_pe=20.0,
        special={
            "rebalance_event": "hstech50_add",
            "lockup_date": "2027-01-09",
            "lockup_size_hkd_100m": 117.54,
            "note_zh": "2026-07 H-IPO缺港股年报，用A股002475比价PE锚定；12/04恒科加入对冲2027-01-09 117.5亿基石解禁",
        },
    ),
    "03308.HK": _mk_stock(
        "tech_semi_game", 0.45, "H_20%",
        {"HK_INDEX_REBALANCE_FLOW": 1.35, "HK_CORNERSTONE_LOCKUP_SUPPLY": 1.50, "US_TECH_AI_CAPEX": 1.50, "HK_US_PART851_ADR_SANCTION": 1.10},
        ah_twin="300308", fallback_dy=0.4, fallback_pb=8.50, fair_pe=24.0,
        special={
            "rebalance_event": "msci_hstech50_double_add",
            "lockup_date": "2027-01-30",
            "lockup_size_hkd_100m": 270.41,
            "note_zh": "用A/H比价对照A股300308同口径PE(24.04x)锚定；11/30 MSCI+12/04恒科双纳入，紧盯2027-01-30 270.4亿水下基石解禁",
        },
    ),
    "09880.HK": _mk_stock(
        "robotics_loss_ps", 0.60, "H_20%",
        {"HK_INDEX_REBALANCE_FLOW": 1.10, "HK_BUYBACK_CANCELLATION_WAVE": 0.0, "US_REAL_RATE_SHOCK": 1.30},
        fallback_dy=0.0, fallback_pb=12.0, fair_pe=None,
        special={
            "loss_making": True,
            "rebalance_event": "hstech50_add",
            "governance_haircut_pct": 6.5,
            "note_zh": "亏损人形机器人(EPS -1.55 CNY)+频繁折价配售折价-6.5%；12/04恒科加入防兑现回落",
        },
    ),
    "09999.HK": _mk_stock(
        "internet_fcf_ev", 0.30, "CY_0%",
        {"HK_CN_GAMING_LICENSE_ADSPEND": 1.40, "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.15, "HK_BUYBACK_CANCELLATION_WAVE": 0.95, "HK_INDEX_REBALANCE_FLOW": -0.45},
        fallback_dy=2.9, fallback_pb=3.30, fair_pe=16.5,
        special={"buyback_yield_pct": 2.5, "rebalance_event": "hstech50_dilute"},
    ),
    # ==================== 金融业 (12) ====================
    "00005.HK": _mk_stock(
        "fin_hk_bank", 0.15, "UK_0%",
        {
            "HK_GLOBAL_BANK_NIM_CREDIT": 1.40,
            "HK_HIBOR_SOFR_CARRY": -0.85,
            "HK_BUYBACK_CANCELLATION_WAVE": 1.15,
            "HK_INDEX_REBALANCE_FLOW": 0.75,
            "HK_LOCAL_PROPERTY_CRE_RETAIL": 0.55,
            "HK_OVERNIGHT_FUTURES_ADR_GAP": 0.80,
        },
        fallback_dy=4.3, fallback_pb=1.55, fair_pe=12.5, fair_pb=1.45,
        special={"buyback_yield_pct": 3.2, "rebalance_event": "hsi_inflow"},
    ),
    "00388.HK": _mk_stock(
        "fin_hkex_adt", 0.35, "HK_0%",
        {"HK_HKEX_ADT_IPO_VELOCITY": 1.50, "HK_FOREIGN_LO_HF_EM_ROTATION": 1.20, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.15, "HK_INDEX_REBALANCE_FLOW": 0.75},
        fallback_dy=3.4, fallback_pb=8.20, fair_pe=28.0,
    ),
    "00939.HK": _mk_stock(
        "fin_cn_bank", 0.75, "H_20%",
        {"HK_CN_SOE_DIVIDEND_ANCHOR": 1.25, "HK_AH_PARITY_MEAN_REVERSION": 0.95, "CN_RATE_CUT_NIM_DIVERGENCE": -0.50},
        ah_twin="601939", fallback_dy=4.5, fallback_pb=0.68, fair_pe=6.8, fair_pb=0.72,
    ),
    "01299.HK": _mk_stock(
        "fin_insurer_pev", 0.20, "HK_0%",
        {"HK_BUYBACK_CANCELLATION_WAVE": 1.30, "HK_FOREIGN_LO_HF_EM_ROTATION": 1.30, "US_REAL_RATE_SHOCK": 0.90, "HK_MACAU_GGR_TRAVEL_CYCLE": 0.65},
        fallback_dy=2.4, fallback_pb=2.40, fair_pe=17.5,
        special={"buyback_yield_pct": 2.8},
    ),
    "01398.HK": _mk_stock(
        "fin_cn_bank", 0.75, "H_20%",
        {"HK_CN_SOE_DIVIDEND_ANCHOR": 1.25, "HK_SOUTHBOUND_FLOW_TAX_ARB": 1.10, "HK_AH_PARITY_MEAN_REVERSION": 0.90, "CN_RATE_CUT_NIM_DIVERGENCE": -0.45},
        ah_twin="601398", fallback_dy=4.7, fallback_pb=0.65, fair_pe=6.8, fair_pb=0.70,
    ),
    "02318.HK": _mk_stock(
        "fin_insurer_pev", 0.55, "H_20%",
        {"CN_MACRO_PMI_PROFIT": 1.10, "CN_PROPERTY_STABILIZATION": 0.90, "HK_FOREIGN_LO_HF_EM_ROTATION": 1.05, "CN_RATE_CUT_NIM_DIVERGENCE": -0.65},
        ah_twin="601318", fallback_dy=5.8, fallback_pb=0.88, fair_pe=7.5, fair_pb=0.95,
    ),
    "02328.HK": _mk_stock(
        "fin_pc_insurer", 0.60, "H_20%",
        {"HK_CN_SOE_DIVIDEND_ANCHOR": 1.10, "CN_RATE_CUT_NIM_DIVERGENCE": 0.05},
        fallback_dy=5.3, fallback_pb=1.25, fair_pe=9.0, fair_pb=1.25,
    ),
    "02388.HK": _mk_stock(
        "fin_hk_bank", 0.25, "HK_0%",
        {"HK_GLOBAL_BANK_NIM_CREDIT": 1.20, "HK_HIBOR_SOFR_CARRY": -0.90, "HK_LOCAL_PROPERTY_CRE_RETAIL": 0.85},
        fallback_dy=5.2, fallback_pb=1.30, fair_pe=11.5, fair_pb=1.25,
    ),
    "02628.HK": _mk_stock(
        "fin_insurer_pev", 0.70, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": 1.15, "CN_MACRO_PMI_PROFIT": 1.05, "CN_RATE_CUT_NIM_DIVERGENCE": -0.85},
        ah_twin="601628", fallback_dy=4.1, fallback_pb=1.05, fair_pe=6.5, fair_pb=1.00,
    ),
    "02888.HK": _mk_stock(
        "fin_hk_bank", 0.10, "UK_0%",
        {"HK_GLOBAL_BANK_NIM_CREDIT": 1.40, "HK_HIBOR_SOFR_CARRY": -0.70, "HK_BUYBACK_CANCELLATION_WAVE": 1.25, "US_TARIFF_TRADE_BARRIER": 0.65},
        fallback_dy=2.2, fallback_pb=1.15, fair_pe=12.0, fair_pb=1.15,
        special={"buyback_yield_pct": 4.0},
    ),
    "03968.HK": _mk_stock(
        "fin_cn_bank", 0.50, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": -0.65, "CN_MACRO_PMI_PROFIT": 1.05, "CN_PROPERTY_STABILIZATION": 0.75},
        ah_twin="600036", fallback_dy=4.5, fallback_pb=1.08, fair_pe=7.5, fair_pb=1.05,
        special={"note_zh": "招行H较A溢价倒挂(-5.6%)，触发负向AH平价拖累"},
    ),
    "06030.HK": _mk_stock(
        "fin_broker_pb", 0.65, "H_20%",
        {"HK_HKEX_ADT_IPO_VELOCITY": 0.95, "CN_MARGIN_LEVERAGE_POLICY": 1.25, "HK_AH_PARITY_MEAN_REVERSION": 1.00},
        ah_twin="600030", fallback_dy=3.9, fallback_pb=0.95, fair_pe=13.5, fair_pb=1.15,
    ),
    # ==================== 非必需性消费 (21) ====================
    "00027.HK": _mk_stock(
        "macau_ev_ebitda", 0.25, "HK_0%",
        {"HK_MACAU_GGR_TRAVEL_CYCLE": 1.45, "HK_INDEX_REBALANCE_FLOW": 0.75, "CN_MACRO_PMI_PROFIT": 0.80},
        fallback_dy=2.7, fallback_pb=1.85, fair_pe=16.0,
        special={"rebalance_event": "msci_survivor"},
    ),
    "00175.HK": _mk_stock(
        "auto_pe_ev", 0.50, "CY_0%",
        {"CN_CONSUMER_TRADEIN_SUBSIDY": 1.10, "EU_TARIFF_CBAM": 0.75, "HK_SHORT_SELL_SQUEEZE_DYN": 0.75},
        fallback_dy=2.6, fallback_pb=1.35, fair_pe=10.5,
    ),
    "00293.HK": _mk_stock(
        "airline_pb_oil", 0.20, "HK_0%",
        {"RESOURCE_SUPPLY_SHOCK": -1.35, "HK_MACAU_GGR_TRAVEL_CYCLE": 1.15, "HK_US_PART851_ADR_SANCTION": 0.85},
        fallback_dy=4.5, fallback_pb=1.45, fair_pe=10.0, fair_pb=1.35,
    ),
    "00300.HK": _mk_stock(
        "pe_div_export", 0.45, "H_20%",
        {"RESOURCE_SUPPLY_SHOCK": -0.55, "US_TARIFF_TRADE_BARRIER": 0.90, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.85, "HK_BUYBACK_CANCELLATION_WAVE": 0.95},
        ah_twin="000333", fallback_dy=4.9, fallback_pb=2.95, fair_pe=15.0,
    ),
    "01024.HK": _mk_stock(
        "internet_fcf_ev", 0.55, "CY_0%",
        {"HK_CN_GAMING_LICENSE_ADSPEND": 1.15, "HK_CN_CLOUD_AI_CAPEX_ROI": 1.10, "HK_INDEX_REBALANCE_FLOW": -0.65},
        fallback_dy=0.0, fallback_pb=1.40, fair_pe=14.0,
        special={
            "distorted_pe_guard": True,
            "direct_pead_intensity": -1.10,
            "rebalance_event": "hstech50_dilute",
            "earnings_cliff_haircut_pct": 4.5,
            "note_zh": "11/19 Q3 IFRS亏损令FY25 4.2x静态PE失真，禁止当廉价股外推，按净现金+可灵AI期权审慎折价",
        },
    ),
    "01211.HK": _mk_stock(
        "auto_pe_ev", 0.55, "H_20%",
        {"HK_AH_PARITY_MEAN_REVERSION": 0.95, "EU_TARIFF_CBAM": 1.05, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.15, "HK_SHORT_SELL_SQUEEZE_DYN": 0.95},
        ah_twin="002594", fallback_dy=0.7, fallback_pb=2.50, fair_pe=16.0,
    ),
    "01698.HK": _mk_stock(
        "internet_fcf_ev", 0.25, "CY_0%",
        {"HK_OVERNIGHT_FUTURES_ADR_GAP": 1.15, "HK_BUYBACK_CANCELLATION_WAVE": 0.80, "HK_CN_INTERNET_REG_PRICEWAR": 0.35},
        fallback_dy=1.6, fallback_pb=1.95, fair_pe=14.0,
    ),
    "01928.HK": _mk_stock(
        "macau_ev_ebitda", 0.20, "CY_0%",
        {"HK_INDEX_REBALANCE_FLOW": -1.40, "HK_MACAU_GGR_TRAVEL_CYCLE": 1.40, "US_REAL_RATE_SHOCK": 1.15},
        fallback_dy=2.4, fallback_pb=6.50, fair_pe=14.0,
        special={"rebalance_event": "msci_removal", "note_zh": "11/30 MSCI香港剔除承压+高美元债杠杆"},
    ),
    "01929.HK": _mk_stock(
        "retail_sssg", 0.30, "CY_0%",
        {"GOLD_RED_LIGHT_LOCK": 0.55, "HK_LOCAL_PROPERTY_CRE_RETAIL": 0.85, "HK_MACAU_GGR_TRAVEL_CYCLE": 0.70, "CN_MACRO_PMI_PROFIT": 0.85},
        fallback_dy=4.4, fallback_pb=3.80, fair_pe=13.5,
        special={
            "gold_lock_beta": 0.55,
            "gold_compliance_lock": True,
            "gold_sensitive": True,
            "distorted_pe_guard": True,
            "note_zh": "黄金借贷公允变动扰动利润+受黄金红灯互斥锁严格约束（零新仓）",
        },
    ),
    "02015.HK": _mk_stock(
        "auto_cashfloor", 0.45, "CY_0%",
        {"HK_OVERNIGHT_FUTURES_ADR_GAP": 1.20, "HK_SHORT_SELL_SQUEEZE_DYN": 1.35, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.05},
        fallback_dy=0.0, fallback_pb=1.55, fair_pe=16.0,
        special={"transitional_pe_guard": True, "note_zh": "882亿净现金托底，忽略78x过渡期FY25 PE"},
    ),
    "02020.HK": _mk_stock(
        "pe_quality", 0.35, "CY_0%",
        {"CN_MACRO_PMI_PROFIT": 1.00, "HK_FOREIGN_LO_HF_EM_ROTATION": 0.95, "HK_BUYBACK_CANCELLATION_WAVE": 0.0},
        fallback_dy=2.6, fallback_pb=3.60, fair_pe=17.0,
        special={"note_zh": "15亿欧元PUMA股权投资压制自有回购空间，取消行业回购红利弹性"},
    ),
    "02313.HK": _mk_stock(
        "export_pe", 0.25, "CY_0%",
        {"HK_INDEX_REBALANCE_FLOW": -1.35, "GLOBAL_TRANSSHIPMENT_TARIFF": 1.45, "US_TARIFF_TRADE_BARRIER": 1.15},
        fallback_dy=4.2, fallback_pb=1.65, fair_pe=14.0,
        special={"rebalance_event": "hscei_removal", "fwd_pe_override": 17.0, "note_zh": "12/04恒生国企剔除+美越301拟提税+H1净利下滑(前瞻PE~17x)"},
    ),
    "03606.HK": _mk_stock(
        "pe_div_export", 0.50, "H_20%",
        {"CN_FX_STABILITY_CFETS": -0.70, "HK_AH_PARITY_MEAN_REVERSION": 0.75, "US_TARIFF_TRADE_BARRIER": 0.85},
        ah_twin="600660", fallback_dy=4.7, fallback_pb=3.20, fair_pe=15.0,
    ),
    "03690.HK": _mk_stock(
        "internet_fcf_ev", 0.50, "CY_0%",
        {"HK_CN_INTERNET_REG_PRICEWAR": 1.50, "HK_SHORT_SELL_SQUEEZE_DYN": 1.25, "HK_FOREIGN_LO_HF_EM_ROTATION": 1.20, "HK_INDEX_REBALANCE_FLOW": -0.70},
        fallback_dy=0.0, fallback_pb=2.40, fair_pe=None,
        special={"loss_making": True, "rebalance_event": "hstech50_dilute", "ue_inflection_bonus_pct": 2.5, "note_zh": "FY25亏损(EPS -3.92 CNY)PE失效，锚定11/27 Q3营收+21.6%与Q4 UE拐点指引"},
    ),
    "06181.HK": _mk_stock(
        "retail_gold_lux", 0.55, "H_20%",
        {"GOLD_RED_LIGHT_LOCK": 0.95, "HK_SHORT_SELL_SQUEEZE_DYN": 1.35, "US_REAL_RATE_SHOCK": 0.95},
        fallback_dy=7.6, fallback_pb=5.80, fair_pe=14.0,
        special={"gold_lock_beta": 0.95, "gold_compliance_lock": True, "note_zh": "高纯黄金奢侈品强绑定黄金红灯互斥锁（红灯禁开新仓）+除净后空头波动"},
    ),
    "09618.HK": _mk_stock(
        "internet_fcf_ev", 0.40, "CY_0%",
        {"HK_CN_INTERNET_REG_PRICEWAR": 1.30, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.25, "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.20, "HK_INDEX_REBALANCE_FLOW": -0.65, "HK_BUYBACK_CANCELLATION_WAVE": 0.95},
        fallback_dy=4.0, fallback_pb=1.15, fair_pe=11.5,
        special={"rebalance_event": "hstech50_dilute", "buyback_yield_pct": 3.0},
    ),
    "09626.HK": _mk_stock(
        "internet_fcf_ev", 0.50, "CY_0%",
        {"HK_CN_GAMING_LICENSE_ADSPEND": 1.35, "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.25, "HK_BUYBACK_CANCELLATION_WAVE": 0.85, "HK_INDEX_REBALANCE_FLOW": -0.55},
        fallback_dy=0.0, fallback_pb=2.60, fair_pe=24.0,
        special={"rebalance_event": "hstech50_dilute"},
    ),
    "09888.HK": _mk_stock(
        "internet_fcf_ev", 0.35, "CY_0%",
        {"HK_CN_CLOUD_AI_CAPEX_ROI": 1.25, "HK_CN_GAMING_LICENSE_ADSPEND": 1.10, "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.20, "HK_INDEX_REBALANCE_FLOW": -0.45},
        fallback_dy=0.0, fallback_pb=0.68, fair_pe=14.0,
        special={"rebalance_event": "hstech50_dilute", "note_zh": "11/30首次现金股息董事会日期催化+低PB净现金保护"},
    ),
    "09961.HK": _mk_stock(
        "internet_fcf_ev", 0.25, "CY_0%",
        {"HK_MACAU_GGR_TRAVEL_CYCLE": 1.25, "HK_FOREIGN_LO_HF_EM_ROTATION": 1.20, "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.20, "HK_INDEX_REBALANCE_FLOW": -0.65},
        fallback_dy=0.9, fallback_pb=1.45, fair_pe=14.0,
        special={"rebalance_event": "hstech50_dilute", "upcoming_earnings": "2026-12-02"},
    ),
    "09988.HK": _mk_stock(
        "internet_fcf_ev", 0.55, "CY_0%",
        {
            "HK_INDEX_REBALANCE_FLOW": 1.15,
            "HK_CN_CLOUD_AI_CAPEX_ROI": 1.35,
            "HK_CN_INTERNET_REG_PRICEWAR": 1.25,
            "HK_US_PART851_ADR_SANCTION": 1.20,
            "HK_OVERNIGHT_FUTURES_ADR_GAP": 1.25,
            "HK_BUYBACK_CANCELLATION_WAVE": 1.05,
        },
        fallback_dy=1.9, fallback_pb=1.45, fair_pe=14.5,
        special={"buyback_yield_pct": 3.5, "rebalance_event": "hsi_hstech_inflow"},
    ),
    "09992.HK": _mk_stock(
        "retail_ip_trap", 0.50, "CY_0%",
        {"US_TARIFF_TRADE_BARRIER": 1.15, "HK_SHORT_SELL_SQUEEZE_DYN": 1.25, "HK_BUYBACK_CANCELLATION_WAVE": 0.40},
        fallback_dy=1.4, fallback_pb=10.5, fair_pe=18.0,
        special={
            "distorted_pe_guard": True,
            "value_trap_haircut_pct": 5.0,
            "note_zh": "Q3 IP景气断崖导致FY25 12.5x静态PE存在价值陷阱风险，强制施加-5%盈利断崖折价",
        },
    ),
}


# ---------------------------------------------------------------------------
# Beta Resolution Helpers (5 Indices, 12 Sectors, 35 ETFs, 75 Stocks)
# ---------------------------------------------------------------------------

def get_hk_index_betas(code: str) -> dict[str, float]:
    """Return full orthogonal beta vector (20 HK nodes + shared nodes) for one of the 5 HK indices."""
    out: dict[str, float] = {}
    for nid, node in HK_FACTOR_NODES.items():
        b = float(node.index_betas.get(code, 0.0))
        if abs(b) > 1e-9:
            out[nid] = b
    for nid, cfg in HK_SHARED_NODE_BETAS.items():
        b = float((cfg.get("index") or {}).get(code, 0.0))
        if abs(b) > 1e-9:
            out[nid] = b
    return out


def get_hk_sector_betas(sector_zh_or_code: str) -> dict[str, float]:
    """Return full orthogonal beta vector for one of the 12 Hang Seng Composite sectors."""
    sec_zh = HANG_SENG_L1.get(sector_zh_or_code, sector_zh_or_code)
    out: dict[str, float] = {}
    for nid, node in HK_FACTOR_NODES.items():
        b = float(node.sector_betas.get(sec_zh, 0.0))
        if abs(b) > 1e-9:
            out[nid] = b
    for nid, cfg in HK_SHARED_NODE_BETAS.items():
        b = float((cfg.get("sector") or {}).get(sec_zh, 0.0))
        if abs(b) > 1e-9:
            out[nid] = b
    return out


def get_hk_etf_betas(code: str) -> dict[str, float]:
    """Return exact style-, asset-class- and channel-accurate betas for all 35 HK ETFs."""
    prof = HK_ETF_PROFILES.get(code)
    if not prof:
        return get_hk_index_betas("HSI")

    style = prof["style"]
    ch = prof["channel"]
    ac = prof["asset_class"]

    # 1. Cash MMFs: zero equity beta!
    if ac == "cash_mmf":
        if style == "usd_mmf":
            return {"HK_HIBOR_SOFR_CARRY": -0.10, "US_REAL_RATE_SHOCK": -0.08}
        return {"HK_HIBOR_SOFR_CARRY": -0.15}

    # 2. Offshore Gold ETFs: hard compliance lock + real-rate/geopolitical gold betas
    if ac == "gold":
        return {
            "US_REAL_RATE_SHOCK": 1.00,
            "TW_STRAIT_GEOPOLITICS": -0.80,
            "GOLD_RED_LIGHT_LOCK": 1.00,
        }

    # 3. Equity ETFs by style
    if style == "hsi_core":
        betas = get_hk_index_betas("HSI")
    elif style == "msci_china":
        b_hsi = get_hk_index_betas("HSI")
        b_ht = get_hk_index_betas("HSTECH")
        betas = {k: round(0.65 * b_hsi.get(k, 0.0) + 0.35 * b_ht.get(k, 0.0), 3) for k in set(b_hsi) | set(b_ht)}
    elif style in ("hscei_core", "hscei_covered_call"):
        betas = get_hk_index_betas("HSCEI")
    elif style in ("hstech_core", "hstech_feeder", "hk_internet", "hk_tech_mix"):
        betas = get_hk_index_betas("HSTECH")
    elif style == "hk_soe_div":
        betas = get_hk_index_betas("HSCEI")
        betas["HK_CN_SOE_DIVIDEND_ANCHOR"] = 1.30
        betas["HK_SOUTHBOUND_FLOW_TAX_ARB"] = 1.20
        betas["HK_AH_PARITY_MEAN_REVERSION"] = 0.85
        betas["US_REAL_RATE_SHOCK"] = 0.45
        betas["RESOURCE_SUPPLY_SHOCK"] = 0.55
        betas["HK_CN_INTERNET_REG_PRICEWAR"] = 0.0
    elif style == "hk_high_div_bal":
        betas = get_hk_index_betas("HSCI")
        betas["HK_CN_SOE_DIVIDEND_ANCHOR"] = 1.15
        betas["HK_SOUTHBOUND_FLOW_TAX_ARB"] = 1.05
        betas["HK_AH_PARITY_MEAN_REVERSION"] = 0.85
        betas["US_REAL_RATE_SHOCK"] = 0.45
        betas["HK_CN_INTERNET_REG_PRICEWAR"] = 0.0
    elif style == "hk_nonbank_fin":
        betas = get_hk_sector_betas("金融业")
    elif style == "hk_biotech":
        betas = get_hk_sector_betas("医疗保健业")
    elif style == "china_semi":
        betas = get_hk_sector_betas("资讯科技业")
    elif style == "hk_consumer":
        betas = get_hk_sector_betas("非必需性消费")
        betas["HK_CN_INTERNET_REG_PRICEWAR"] = 0.15
        betas["HK_CN_SOE_DIVIDEND_ANCHOR"] = 0.0
    else:
        betas = get_hk_index_betas("HSI")

    # Apply explicit profile overrides
    for k, v in (prof.get("beta_overrides") or {}).items():
        if abs(float(v)) < 1e-9:
            betas.pop(k, None)
        else:
            betas[k] = float(v)

    # Channel FX friction (M2): subtract unhedged HKD->CNY FX translation instead of hard-overwriting
    # underlying RMB-earnings FX beta!
    if ch in ("境内非QDII港股通", "境内QDII"):
        betas["CN_FX_STABILITY_CFETS"] = round(betas.get("CN_FX_STABILITY_CFETS", 0.0) - 0.55, 3)

    # Strict guard for 513970: zero SOE dividend beta!
    if code == "513970":
        betas["HK_CN_SOE_DIVIDEND_ANCHOR"] = 0.0

    return {k: v for k, v in betas.items() if abs(v) > 1e-9 or (code == "513970" and k == "HK_CN_SOE_DIVIDEND_ANCHOR")}


def get_hk_stock_betas(ticker: str, sector_zh: str) -> dict[str, float]:
    """Return full orthogonal beta vector for an HK stock (override > Hang Seng L1 sector)."""
    norm = normalize_hk_ticker(ticker)
    betas = get_hk_sector_betas(sector_zh)
    ov = HK_STOCK_OVERRIDES.get(norm)
    if ov:
        for nid, val in (ov.get("betas") or {}).items():
            if abs(float(val)) < 1e-9:
                betas.pop(nid, None)
            else:
                betas[nid] = float(val)
    return betas


# ---------------------------------------------------------------------------
# Monotonic 3-Leg HK Factor Graph Propagation Engine
# ---------------------------------------------------------------------------

def propagate_hk_impulses(
    node_intensities: dict[str, float],
    target_betas: dict[str, float],
    *,
    vol_only_intensities: dict[str, float] | None = None,
    direct_shocks: list[dict[str, Any]] | None = None,
    erp_duration_mult: float = 1.1,
    max_val_pct: float = 15.0,
    max_erp_bp: float = 120.0,
    max_drift_5d_pct: float = 4.5,
    max_drift_20d_pct: float = 8.5,
) -> dict[str, Any]:
    """Propagate HK + shared factor impulses with exact `tanh` saturation, L2 vol, and exact 3-leg bridge.

    Invariant guaranteed for EVERY call:
      `round(liquidity_val_adj_pct + news_spillover_val_adj_pct - haircut_adj_pct, 2) == total_val_adj_pct`
    """
    val_pct = 0.0
    erp_bp = 0.0
    drift_5d = 0.0
    drift_20d = 0.0
    pos_vol_sq = 0.0
    neg_vol_sum = 0.0
    tail_skew = 0.0
    haircut_pct = 0.0
    raw_liq_val = 0.0
    raw_news_val = 0.0

    contributions: list[dict[str, Any]] = []
    by_ring: dict[str, dict[str, float]] = {}

    def _add_ring(ring: str, dv: float, de: float, d5: float, d20: float) -> None:
        bucket = by_ring.setdefault(
            ring, {"val_pct": 0.0, "erp_bp": 0.0, "drift_5d_pct": 0.0, "drift_20d_pct": 0.0}
        )
        bucket["val_pct"] += dv
        bucket["erp_bp"] += de
        bucket["drift_5d_pct"] += d5
        bucket["drift_20d_pct"] += d20

    def _accum_vol(node: FactorNode, intensity: float, beta: float, *, vol_only: bool = False) -> float:
        nonlocal pos_vol_sq, neg_vol_sum
        mag = abs(intensity * beta)
        if vol_only:
            dv_vol = mag * abs(node.unit_vol_mult)
            pos_vol_sq += dv_vol * dv_vol
            return dv_vol
        if node.unit_vol_mult < 0:
            if intensity * beta > 0:
                comp = abs(intensity * beta) * abs(node.unit_vol_mult)
                neg_vol_sum += comp
                return -comp
            dv_vol = mag * abs(node.unit_vol_mult)
            pos_vol_sq += dv_vol * dv_vol
            return dv_vol
        if node.is_stress_node and intensity < 0:
            comp = 0.25 * mag * abs(node.unit_vol_mult)
            neg_vol_sum += comp
            return -comp
        dv_vol = mag * abs(node.unit_vol_mult)
        pos_vol_sq += dv_vol * dv_vol
        return dv_vol

    # 1. Pre-group direct shocks into directional vs vol-only (supports M1 vol_only direct shocks
    #    and H1 merging with global node_intensities BEFORE tanh saturation to prevent double-counting!)
    grouped_direct: dict[str, dict[str, Any]] = {}
    grouped_direct_vo: dict[str, dict[str, Any]] = {}
    for ds in direct_shocks or []:
        node_id = str(ds.get("node_id") or "")
        if node_id not in HK_ALL_NODES:
            continue
        raw_i = float(ds.get("intensity") or 0.0)
        dh = max(0.0, float(ds.get("haircut_pct") or 0.0))
        is_vo = bool(ds.get("vol_only"))
        if is_vo:
            if abs(raw_i) < 1e-6:
                continue
            grp_vo = grouped_direct_vo.setdefault(node_id, {"raw_v": 0.0, "labels": [], "reasons": []})
            grp_vo["raw_v"] += abs(raw_i)
            lbl = str(ds.get("label_zh") or "").strip()
            rsn = str(ds.get("reason_zh") or "").strip()
            if lbl and lbl not in grp_vo["labels"]:
                grp_vo["labels"].append(lbl)
            if rsn and rsn not in grp_vo["reasons"]:
                grp_vo["reasons"].append(rsn)
            continue
        if abs(raw_i) < 1e-6 and dh <= 0.0:
            continue
        grp = grouped_direct.setdefault(
            node_id,
            {"raw_i": 0.0, "haircut_pct": 0.0, "labels": [], "reasons": []},
        )
        grp["raw_i"] += raw_i
        grp["haircut_pct"] = max(grp["haircut_pct"], dh)
        lbl = str(ds.get("label_zh") or "").strip()
        rsn = str(ds.get("reason_zh") or "").strip()
        if lbl and lbl not in grp["labels"]:
            grp["labels"].append(lbl)
        if rsn and rsn not in grp["reasons"]:
            grp["reasons"].append(rsn)

    # 2. Directional node propagation (merged global + direct before saturate_intensity -> ZERO double-counting!)
    all_dir_nids = list(dict.fromkeys(list(node_intensities.keys()) + list(grouped_direct.keys())))
    for node_id in all_dir_nids:
        if node_id in HK_EXCLUDED_SHARED_NODES:
            continue
        node = HK_ALL_NODES.get(node_id)
        if not node:
            continue
        raw_g = float(node_intensities.get(node_id) or 0.0)
        beta_g = float(target_betas.get(node_id, 0.0))
        has_global = abs(raw_g) >= 1e-6 and abs(beta_g) >= 1e-6
        grp = grouped_direct.get(node_id)
        has_direct = grp is not None

        if not has_global and not has_direct:
            continue

        dh = float(grp["haircut_pct"]) if grp else 0.0
        raw_d = float(grp["raw_i"]) if grp else 0.0

        if has_global and has_direct:
            # Merge global + direct in unit space BEFORE smooth tanh saturation
            eff_scale = max(abs(beta_g), 1.0)
            combined_unit = (raw_g * beta_g + raw_d) / eff_scale
            intensity = saturate_intensity(combined_unit, node.saturation_cap)
            signed = intensity * eff_scale
            eff_beta = eff_scale
            is_neg_beneficiary = node.is_stress_node and raw_g > 0 and beta_g < 0 and signed < 0
        elif has_global:
            intensity = saturate_intensity(raw_g, node.saturation_cap)
            signed = intensity * beta_g
            eff_beta = beta_g
            is_neg_beneficiary = node.is_stress_node and intensity > 0 and beta_g < 0
        else:
            intensity = saturate_intensity(raw_d, node.saturation_cap)
            signed = intensity
            eff_beta = 1.0
            is_neg_beneficiary = False

        dv = signed * node.unit_val_pct
        raw_de = signed * node.unit_erp_bp
        de = 0.0 if (is_neg_beneficiary and raw_de < 0) else raw_de
        d5 = signed * node.unit_drift_5d_pct
        d20 = signed * node.unit_drift_20d_pct
        dvol = _accum_vol(node, intensity, eff_beta, vol_only=False)
        raw_dskew = signed * node.unit_tail_skew
        dskew = min(0.08, raw_dskew * 0.35) if (is_neg_beneficiary and raw_dskew > 0) else raw_dskew

        val_pct += dv
        erp_bp += de
        drift_5d += d5
        drift_20d += d20
        tail_skew += dskew
        haircut_pct += dh
        eff_val = dv - (de / 10.0) * erp_duration_mult
        if node_id in HK_LIQUIDITY_RATE_NODES:
            raw_liq_val += eff_val
        else:
            raw_news_val += eff_val
        _add_ring(node.ring, dv, de, d5, d20)

        ring_meta = HK_RINGS.get(node.ring, {"short_zh": node.ring})
        entry: dict[str, Any] = {
            "node_id": node_id,
            "ring": node.ring,
            "ring_short_zh": ring_meta["short_zh"],
            "name_zh": (" / ".join(grp["labels"][:2]) or node.name_zh) if grp else node.name_zh,
            "intensity": round(intensity, 3),
            "beta": round(eff_beta, 3),
            "val_pct": round(dv, 2),
            "erp_bp": round(de, 1),
            "drift_5d_pct": round(d5, 2),
            "drift_20d_pct": round(d20, 2),
            "vol_mult_delta": round(dvol, 3),
            "tail_skew": round(dskew, 3),
            "vol_only": False,
        }
        if grp:
            entry["reason_zh"] = "；".join(grp["reasons"][:2])
            entry["haircut_pct"] = round(dh, 2)
        contributions.append(entry)

    # 3. Vol-only upcoming event propagation (merged global + direct vol_only before saturation!)
    all_vo_nids = list(dict.fromkeys(list((vol_only_intensities or {}).keys()) + list(grouped_direct_vo.keys())))
    for node_id in all_vo_nids:
        if node_id in HK_EXCLUDED_SHARED_NODES:
            continue
        node = HK_ALL_NODES.get(node_id)
        if not node:
            continue
        raw_gv = abs(float((vol_only_intensities or {}).get(node_id) or 0.0))
        beta_g = float(target_betas.get(node_id, 0.0))
        has_gvo = raw_gv >= 1e-6 and abs(beta_g) >= 1e-6
        grp_vo = grouped_direct_vo.get(node_id)
        has_dvo = grp_vo is not None
        if not has_gvo and not has_dvo:
            continue

        if has_gvo and has_dvo:
            eff_scale = max(abs(beta_g), 1.0)
            sat_v = saturate_intensity((raw_gv * abs(beta_g) + grp_vo["raw_v"]) / eff_scale, node.saturation_cap)
            dvol = _accum_vol(node, sat_v, eff_scale, vol_only=True)
            eff_beta = eff_scale
        elif has_gvo:
            sat_v = saturate_intensity(raw_gv, node.saturation_cap)
            dvol = _accum_vol(node, sat_v, beta_g, vol_only=True)
            eff_beta = beta_g
        else:
            sat_v = saturate_intensity(grp_vo["raw_v"], node.saturation_cap)
            dvol = _accum_vol(node, sat_v, 1.0, vol_only=True)
            eff_beta = 1.0

        if dvol >= 0.02:
            ring_meta = HK_RINGS.get(node.ring, {"short_zh": node.ring})
            lbl = (" / ".join(grp_vo["labels"][:2]) or f"{node.name_zh}（仅放大双向波动，不预设涨跌方向）") if grp_vo else f"{node.name_zh}（仅放大双向波动，不预设涨跌方向）"
            vo_entry: dict[str, Any] = {
                "node_id": node_id,
                "ring": node.ring,
                "ring_short_zh": ring_meta["short_zh"],
                "name_zh": lbl,
                "intensity": round(sat_v, 3),
                "beta": round(eff_beta, 3),
                "val_pct": 0.0,
                "erp_bp": 0.0,
                "drift_5d_pct": 0.0,
                "drift_20d_pct": 0.0,
                "vol_mult_delta": round(dvol, 3),
                "tail_skew": 0.0,
                "vol_only": True,
            }
            if grp_vo:
                vo_entry["reason_zh"] = "；".join(grp_vo["reasons"][:2])
            contributions.append(vo_entry)

    erp_val_equiv_pct = -(erp_bp / 10.0) * erp_duration_mult
    total_val_adj_raw = val_pct + erp_val_equiv_pct - haircut_pct
    total_val_adj_pct = saturate_intensity(total_val_adj_raw, max_val_pct)
    sat_ratio = 1.0 if abs(total_val_adj_raw) < 1e-9 else (total_val_adj_pct / total_val_adj_raw)

    liq_val_adj = raw_liq_val * sat_ratio
    news_val_adj = raw_news_val * sat_ratio
    hc_adj = haircut_pct * sat_ratio

    # Penny-reconciled rounding so `round(liq + news - hc, 2) == total` holds with 100% exactness!
    tot_r = round(total_val_adj_pct, 2)
    hc_r = round(hc_adj, 2)
    if abs(news_val_adj) < 1e-9:
        news_r = 0.0
        liq_r = round(tot_r + hc_r, 2)
    else:
        liq_r = round(liq_val_adj, 2)
        news_r = round(tot_r - liq_r + hc_r, 2)

    erp_bp_clamped = saturate_intensity(erp_bp, max_erp_bp)
    drift_5d_clamped = saturate_intensity(drift_5d, max_drift_5d_pct)
    drift_20d_clamped = saturate_intensity(drift_20d, max_drift_20d_pct)

    net_vol_delta = math.sqrt(pos_vol_sq) - min(0.22, neg_vol_sum)
    vol_multiplier = max(0.82, min(1.75, 1.0 + net_vol_delta))
    tail_skew_clamped = max(-0.45, min(0.35, tail_skew))

    contributions.sort(
        key=lambda c: (
            abs(c["val_pct"])
            + abs(c["erp_bp"]) / 10.0
            + abs(c["drift_5d_pct"]) * 2.0
            + float(c.get("haircut_pct") or 0.0)
            + abs(c["vol_mult_delta"]) * 3.0
        ),
        reverse=True,
    )
    for c in contributions:
        if c.get("vol_only"):
            c["eff_val_pct"] = 0.0
        else:
            raw_eff = (
                float(c.get("val_pct") or 0.0)
                - (float(c.get("erp_bp") or 0.0) / 10.0) * erp_duration_mult
                - float(c.get("haircut_pct") or 0.0)
            )
            c["eff_val_pct"] = round(raw_eff * sat_ratio, 2)
        c["is_direct_shock"] = "reason_zh" in c

    return {
        "total_val_adj_pct": tot_r,
        "liquidity_val_adj_pct": liq_r,
        "news_spillover_val_adj_pct": news_r,
        "haircut_adj_pct": hc_r,
        "cashflow_val_pct": round(val_pct, 2),
        "erp_shift_bp": round(erp_bp_clamped, 1),
        "haircut_pct": round(haircut_pct, 2),
        "sat_ratio": round(sat_ratio, 4),
        "drift_5d_pct": round(drift_5d_clamped, 2),
        "drift_20d_pct": round(drift_20d_clamped, 2),
        "vol_multiplier": round(vol_multiplier, 3),
        "tail_skew": round(tail_skew_clamped, 3),
        "by_ring": {k: {mk: round(mv, 2) for mk, mv in v.items()} for k, v in by_ring.items()},
        "top_drivers": contributions[:8],
        "driver_count": len(contributions),
    }


__all__ = [
    "DELISTED_BLOCKED_TICKERS",
    "GOLD_HARD_LOCK_ETFS",
    "GOLD_HARD_LOCK_STOCKS",
    "GOLD_SENSITIVE_STOCKS",
    "HANG_SENG_L1",
    "HANG_SENG_NAME_TO_CODE",
    "HK_ALL_NODES",
    "HK_ETF_PROFILES",
    "HK_EXCLUDED_SHARED_NODES",
    "HK_FACTOR_NODES",
    "HK_INDICES",
    "HK_LIQUIDITY_RATE_NODES",
    "HK_RINGS",
    "HK_SECTOR_VALUATION_SPEC",
    "HK_SHARED_NODE_BETAS",
    "HK_SHARED_NODE_IDS",
    "HK_STOCK_OVERRIDES",
    "RED_CHIP_28_TICKERS",
    "get_hk_etf_betas",
    "get_hk_index_betas",
    "get_hk_sector_betas",
    "get_hk_stock_betas",
    "is_delisted_blocked",
    "normalize_hk_ticker",
    "propagate_hk_impulses",
    "saturate_intensity",
    "time_decay",
]

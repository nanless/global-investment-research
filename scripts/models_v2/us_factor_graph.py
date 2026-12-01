"""Five-Ring US Equities & Cross-Border US ETFs Causal Factor Graph (zero third-party dependencies).

24 orthogonal, auditable, bounded causal factor nodes spanning 5 concentric rings:
  Ring 1: Fed Policy, Real Rates & Fiscal/Treasury Plumbing
          (US_FED_REAL_RATE_PATH, US_CURVE_TERM_PREMIUM, US_NET_LIQUIDITY_PLUMBING,
           US_FISCAL_AUCTION_SHUTDOWN)
  Ring 2: US Credit, Private Credit & Market Microstructure
          (US_HY_CCC_PRIVATE_CREDIT, US_VOL_GAMMA_STRUCTURE, US_BUYBACK_FLOW_WINDOW,
           US_BREADTH_CONCENTRATION)
  Ring 3: US Real Economy, Earnings & Inflation Cycle
          (US_MACRO_GROWTH_LABOR, US_INFLATION_STICKINESS, US_HOUSING_CRE_CREDIT,
           US_EARNINGS_SUE_GUIDANCE)
  Ring 4: US Sector Engines: AI Capex, Power/Grid, Tariffs, Export/Antitrust, Healthcare & Defense
          (US_AI_CAPEX_COWOS_CYCLE, US_AI_POWER_NUCLEAR_GRID, US_TARIFF_301_232_MARGINS,
           US_TECH_EXPORT_ANTITRUST, US_HEALTHCARE_CMS_FDA, US_DEFENSE_GEOPOL_BUDGET)
  Ring 5: Global-to-US Macro, FX, Energy, Gold Mutex, Crypto Thermometer & Micro Filings/QDII Friction
          (GLOBAL_USD_DXY_FX_DRAG, GLOBAL_BOJ_CARRY_TIC_SELL, GLOBAL_ENERGY_OPEC_WTI,
           GLOBAL_GOLD_COPPER_MUTEX, GLOBAL_CRYPTO_LIQ_THERMO, US_MICRO_FILING_QDII_FRIC)

Mathematical Guarantees:
  - Anti-double-counting smooth `tanh` saturation per node (`cap * tanh(raw / cap)`).
  - Non-saturating L2 quadrature volatility expansion (`vol_mult = sqrt(1 + sum(dv^2)) - damp`).
  - Strictly decoupled systemic ERP/tail vs negative-beta beneficiaries during crises.
  - `vol_only` upcoming scheduled events widen risk cones with zero directional hallucination.
  - Exact monotonic 3-leg additive valuation bridge:
      `liquidity_val_adj_pct + news_spillover_val_adj_pct - haircut_adj_pct == total_val_adj_pct`
    with saturated `eff_val_pct` attached to every driver.
  - Hard Gold Red-Light Compliance Lock (`GLOBAL_GOLD_COPPER_MUTEX`) carries ZERO phantom FV hit
    on `NEM`, `FCX`, `GLD`, `GLDM`, `IAUM`, `GDX`, `IGLN` (trade gate only).
  - Crypto thermometer (`GLOBAL_CRYPTO_LIQ_THERMO`) is strictly read-only per `银发〔2026〕42号` (0% alloc).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

US_RINGS: dict[str, dict[str, str]] = {
    "ring1_fed_rates_fiscal": {
        "order": "1",
        "title_zh": "一、美联储政策、实际利率与美债流动性管道",
        "short_zh": "联储利率与财政",
    },
    "ring2_credit_microstructure": {
        "order": "2",
        "title_zh": "二、高收益/私募信贷、波动率曲面与市场微结构",
        "short_zh": "信贷与微结构",
    },
    "ring3_economy_earnings": {
        "order": "3",
        "title_zh": "三、美国实体景气、通胀粘性、地产信贷与财报指引",
        "short_zh": "实体与盈利",
    },
    "ring4_sector_policy_ai": {
        "order": "4",
        "title_zh": "四、AI算力与电力、301/232关税、出口管制、医保与防务",
        "short_zh": "AI与产业政策",
    },
    "ring5_global_cross_asset": {
        "order": "5",
        "title_zh": "五、美元汇兑、日债套息、能源金铜互斥、加密温度计与微观摩擦",
        "short_zh": "全球外溢与微摩擦",
    },
}

# Exact Chinese GICS Level-1 sector keys matching equity/state/stock_challenger.json & deep_dossiers.json
US_GICS_L1: dict[str, dict[str, str]] = {
    "信息技术": {"code": "GICS_45", "en": "Information Technology", "spdr": "XLK"},
    "金融": {"code": "GICS_40", "en": "Financials", "spdr": "XLF"},
    "工业": {"code": "GICS_20", "en": "Industrials", "spdr": "XLI"},
    "医疗保健": {"code": "GICS_35", "en": "Health Care", "spdr": "XLV"},
    "能源": {"code": "GICS_10", "en": "Energy", "spdr": "XLE"},
    "非必需消费": {"code": "GICS_25", "en": "Consumer Discretionary", "spdr": "XLY"},
    "通信服务": {"code": "GICS_50", "en": "Communication Services", "spdr": "XLC"},
    "公用事业": {"code": "GICS_55", "en": "Utilities", "spdr": "XLU"},
    "必需消费": {"code": "GICS_30", "en": "Consumer Staples", "spdr": "XLP"},
    "原材料": {"code": "GICS_15", "en": "Materials", "spdr": "XLB"},
    "房地产": {"code": "GICS_60", "en": "Real Estate", "spdr": "XLRE"},
}

US_INDICES: tuple[dict[str, Any], ...] = (
    {"rank": 1, "code": "SPX", "kline_id": "idx_SPX", "name": "标普500", "style": "large_cap_core"},
    {"rank": 2, "code": "IXIC", "kline_id": "idx_IXIC", "name": "纳斯达克综合", "style": "broad_tech_growth"},
    {"rank": 3, "code": "NDX", "kline_id": "idx_NDX", "name": "纳斯达克100", "style": "mega_tech_100"},
    {"rank": 4, "code": "DJI", "kline_id": "idx_DJI", "name": "道琼斯工业", "style": "blue_chip_value"},
    {"rank": 5, "code": "IWM", "kline_id": "idx_RUT", "name": "罗素2000·IWM", "style": "small_cap_credit"},
    {"rank": 6, "code": "RSP", "kline_id": "idx_SPXEW", "name": "标普500等权·RSP", "style": "equal_weight_breadth"},
    {"rank": 7, "code": "SOX", "kline_id": "idx_SOX", "name": "费城半导体", "style": "semiconductor_cycle"},
    {"rank": 8, "code": "VIX", "kline_id": "idx_VIX", "name": "VIX恐慌指数", "style": "vol_surface_target"},
)

US_EQUITY_INDEX_CODES: tuple[str, ...] = ("SPX", "IXIC", "NDX", "DJI", "IWM", "RSP", "SOX")


@dataclass(frozen=True)
class USFactorNode:
    """Single canonical orthogonal US causal factor node."""

    node_id: str
    ring: str
    name_zh: str
    mechanism_zh: str
    half_life_days: float
    saturation_cap: float
    unit_val_pct: float
    unit_erp_bp: float
    unit_drift_5d_pct: float
    unit_drift_20d_pct: float
    unit_vol_mult: float
    unit_tail_skew: float
    index_betas: dict[str, float]
    sector_betas: dict[str, float]
    etf_tag_betas: dict[str, float]
    is_stress_node: bool = False


def _all_us_indices(val: float, overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {row["code"]: val for row in US_INDICES}
    if overrides:
        out.update(overrides)
    return out


def _all_gics_sectors(val: float, overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {name: val for name in US_GICS_L1}
    if overrides:
        out.update(overrides)
    return out


# 24 Canonical Orthogonal US Causal Factor Nodes across 5 Concentric Rings (§2 of US.md)
US_FACTOR_NODES: dict[str, USFactorNode] = {
    # ==================== RING 1: FED POLICY, REAL RATES & FISCAL/TREASURY PLUMBING (4) ====================
    "US_FED_REAL_RATE_PATH": USFactorNode(
        node_id="US_FED_REAL_RATE_PATH",
        ring="ring1_fed_rates_fiscal",
        name_zh="美联储利率路径与10Y实际利率(DFII10)",
        mechanism_zh="DFII10实际利率走高、2Y-EFFR利差押注加息或FOMC点阵图偏鹰，直接抬高美股估值贴现分母并压缩长久期成长倍数；现金/短债ETF正受益",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=-1.6,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=-1.4,
        unit_drift_20d_pct=-2.8,
        unit_vol_mult=0.16,
        unit_tail_skew=-0.10,
        index_betas={
            "SPX": 1.00, "IXIC": 1.35, "NDX": 1.40, "DJI": 0.75,
            "IWM": 1.25, "RSP": 0.85, "SOX": 1.30, "VIX": -0.80,
        },
        sector_betas={
            "信息技术": 1.35, "通信服务": 1.15, "非必需消费": 1.15, "必需消费": 0.85,
            "能源": 0.25, "金融": 0.45, "医疗保健": 0.70, "工业": 0.75,
            "原材料": 0.60, "房地产": 1.55, "公用事业": 1.30,
        },
        etf_tag_betas={
            "archetype:cash_mmf": -0.25,
            "archetype:fi_short": 0.25,
            "archetype:fi_tips": 0.45,
            "archetype:fi_agg": 0.85,
            "archetype:fi_hy": 0.55,
            "archetype:fi_long": 1.75,
            "archetype:gold_physical": 0.95,
            "archetype:gold_miner": 1.25,
        },
        is_stress_node=True,
    ),
    "US_CURVE_TERM_PREMIUM": USFactorNode(
        node_id="US_CURVE_TERM_PREMIUM",
        ring="ring1_fed_rates_fiscal",
        name_zh="美债期限溢价与熊陡曲线(30Y-2Y/MOVE)",
        mechanism_zh="长端美债供应与期限溢价驱动收益率曲线熊陡（MOVE抬升），系统性压制长久期国债TLT、REITs与公用事业，但改善商业银行与券商净息差斜率",
        half_life_days=21.0,
        saturation_cap=1.8,
        unit_val_pct=-0.9,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=-0.6,
        unit_drift_20d_pct=-1.4,
        unit_vol_mult=0.12,
        unit_tail_skew=-0.06,
        index_betas={
            "SPX": 0.65, "IXIC": 0.85, "NDX": 0.85, "DJI": 0.35,
            "IWM": 0.75, "RSP": 0.55, "SOX": 0.70, "VIX": -0.55,
        },
        sector_betas={
            "信息技术": 0.90, "通信服务": 0.75, "非必需消费": 0.80, "必需消费": 0.65,
            "能源": 0.15, "金融": -0.65, "医疗保健": 0.50, "工业": 0.50,
            "原材料": 0.45, "房地产": 1.45, "公用事业": 1.20,
        },
        etf_tag_betas={
            "archetype:fi_long": 1.95,
            "archetype:fi_agg": 0.90,
            "archetype:fi_short": 0.10,
            "archetype:cash_mmf": -0.05,
        },
        is_stress_node=True,
    ),
    "US_NET_LIQUIDITY_PLUMBING": USFactorNode(
        node_id="US_NET_LIQUIDITY_PLUMBING",
        ring="ring1_fed_rates_fiscal",
        name_zh="美元净流动性管道(准备金/TGA/RRP/SRF/SOFR)",
        mechanism_zh="银行准备金跌破3万亿美元红线、ON RRP耗尽、常备回购工具SRF放量、SOFR-IORB溢价及财政部月末净抽水，直接抽紧做市商与杠杆资金风险预算",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_val_pct=-1.4,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=-1.5,
        unit_drift_20d_pct=-2.5,
        unit_vol_mult=0.18,
        unit_tail_skew=-0.12,
        index_betas={
            "SPX": 1.00, "IXIC": 1.30, "NDX": 1.25, "DJI": 0.85,
            "IWM": 1.35, "RSP": 0.95, "SOX": 1.35, "VIX": -0.90,
        },
        sector_betas=_all_gics_sectors(0.85, {
            "信息技术": 1.25, "非必需消费": 1.05, "通信服务": 1.05,
            "金融": 1.10, "房地产": 1.15, "必需消费": 0.50, "公用事业": 0.55, "能源": 0.60,
        }),
        etf_tag_betas={
            "archetype:cash_mmf": -0.10,
            "archetype:fi_hy": 1.05,
            "archetype:fi_long": 0.55,
            "archetype:gold_physical": 0.35,
            "archetype:gold_miner": 0.75,
        },
        is_stress_node=True,
    ),
    "US_FISCAL_AUCTION_SHUTDOWN": USFactorNode(
        node_id="US_FISCAL_AUCTION_SHUTDOWN",
        ring="ring1_fed_rates_fiscal",
        name_zh="美债拍卖尾部与联邦预算停摆风险",
        mechanism_zh="长端美债拍卖出现尾部且海外间接买盘偏弱，叠加联邦CR拨款停摆临近，推升利率波动并短线扰动联邦IT与国防军工回款节奏",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_val_pct=-0.95,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=-0.9,
        unit_drift_20d_pct=-1.6,
        unit_vol_mult=0.15,
        unit_tail_skew=-0.09,
        index_betas={
            "SPX": 0.70, "IXIC": 0.80, "NDX": 0.75, "DJI": 0.65,
            "IWM": 0.90, "RSP": 0.70, "SOX": 0.70, "VIX": -0.75,
        },
        sector_betas=_all_gics_sectors(0.55, {
            "房地产": 1.05, "公用事业": 0.85, "工业": 0.80, "信息技术": 0.75, "金融": 0.70, "能源": 0.35,
        }),
        etf_tag_betas={"archetype:fi_long": 1.45, "archetype:fi_agg": 0.75, "archetype:cash_mmf": 0.05},
        is_stress_node=True,
    ),

    # ==================== RING 2: US CREDIT, PRIVATE CREDIT & MARKET MICROSTRUCTURE (4) ====================
    "US_HY_CCC_PRIVATE_CREDIT": USFactorNode(
        node_id="US_HY_CCC_PRIVATE_CREDIT",
        ring="ring2_credit_microstructure",
        name_zh="美高收益债/CCC利差与私募信贷AI算力债压力",
        mechanism_zh="CCC级垃圾债利差破千基点、AI算力债CDS飙升(CoreWeave/ORCL)与私募信贷赎回门检验(BCRED)，冲击另类资管、小盘浮息债及高杠杆AI基建融资链",
        half_life_days=14.0,
        saturation_cap=2.2,
        unit_val_pct=-2.2,
        unit_erp_bp=16.0,
        unit_drift_5d_pct=-1.8,
        unit_drift_20d_pct=-3.4,
        unit_vol_mult=0.24,
        unit_tail_skew=-0.18,
        index_betas={
            "SPX": 1.00, "IXIC": 1.15, "NDX": 0.95, "DJI": 0.90,
            "IWM": 1.65, "RSP": 1.10, "SOX": 1.15, "VIX": -1.10,
        },
        sector_betas={
            "信息技术": 0.85, "通信服务": 0.70, "非必需消费": 1.00, "必需消费": 0.35,
            "能源": 0.55, "金融": 1.35, "医疗保健": 0.45, "工业": 0.85,
            "原材料": 0.75, "房地产": 1.15, "公用事业": 0.55,
        },
        etf_tag_betas={
            "archetype:fi_hy": 1.65,
            "archetype:fi_agg": 0.25,
            "archetype:fi_short": -0.10,
            "archetype:cash_mmf": -0.05,
        },
        is_stress_node=True,
    ),
    "US_VOL_GAMMA_STRUCTURE": USFactorNode(
        node_id="US_VOL_GAMMA_STRUCTURE",
        ring="ring2_credit_microstructure",
        name_zh="Cboe波动率曲面倒挂与做市商负Gamma结构",
        mechanism_zh="VIX现货高企、期限结构倒挂(UX1>UX2或VIX/VIX3M>1)、偏度SKEW>145与0DTE负Gamma共振，显著放大美股双向日内振幅与左尾踩踏风险",
        half_life_days=5.0,
        saturation_cap=2.0,
        unit_val_pct=-0.75,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=-1.2,
        unit_drift_20d_pct=-1.5,
        unit_vol_mult=0.30,
        unit_tail_skew=-0.20,
        index_betas={
            "SPX": 1.00, "IXIC": 1.25, "NDX": 1.20, "DJI": 0.80,
            "IWM": 1.20, "RSP": 0.85, "SOX": 1.35, "VIX": -1.60,
        },
        sector_betas=_all_gics_sectors(0.80, {
            "信息技术": 1.15, "非必需消费": 1.05, "通信服务": 1.00,
            "金融": 0.90, "必需消费": 0.45, "公用事业": 0.45, "医疗保健": 0.55,
        }),
        etf_tag_betas={"archetype:cash_mmf": 0.0, "archetype:fi_short": -0.10},
        is_stress_node=True,
    ),
    "US_BUYBACK_FLOW_WINDOW": USFactorNode(
        node_id="US_BUYBACK_FLOW_WINDOW",
        ring="ring2_credit_microstructure",
        name_zh="美股企业回购开放窗与自由现金流分流",
        mechanism_zh="财报静默期外的美股企业回购提供最稳定被动买盘并压低波动；静默期临近或云厂资本开支挤占回购则削弱大盘买力支撑",
        half_life_days=12.0,
        saturation_cap=1.5,
        unit_val_pct=0.9,
        unit_erp_bp=-5.0,
        unit_drift_5d_pct=0.7,
        unit_drift_20d_pct=1.2,
        unit_vol_mult=-0.08,
        unit_tail_skew=0.05,
        index_betas={
            "SPX": 1.00, "IXIC": 0.95, "NDX": 1.15, "DJI": 0.90,
            "IWM": 0.35, "RSP": 0.70, "SOX": 0.80, "VIX": -0.35,
        },
        sector_betas=_all_gics_sectors(0.65, {
            "信息技术": 1.15, "通信服务": 1.10, "金融": 0.95, "能源": 0.90,
            "公用事业": 0.15, "房地产": 0.10,
        }),
        etf_tag_betas={},
    ),
    "US_BREADTH_CONCENTRATION": USFactorNode(
        node_id="US_BREADTH_CONCENTRATION",
        ring="ring2_credit_microstructure",
        name_zh="标普头部集中度拥挤与等权广度背离(RSP/SPX)",
        mechanism_zh="标普前十大权重极端拥挤且RSP/SPX广度走弱时，科技权重筹码脆弱性上升，轮动回摆利好等权/价值/小盘(RSP/VTV/SCHD/IWM)而压制纳指权重",
        half_life_days=15.0,
        saturation_cap=1.6,
        unit_val_pct=-0.85,
        unit_erp_bp=6.0,
        unit_drift_5d_pct=-0.7,
        unit_drift_20d_pct=-1.3,
        unit_vol_mult=0.12,
        unit_tail_skew=-0.08,
        index_betas={
            "SPX": 0.85, "IXIC": 1.20, "NDX": 1.40, "DJI": 0.20,
            "IWM": -0.55, "RSP": -0.70, "SOX": 1.15, "VIX": -0.60,
        },
        sector_betas={
            "信息技术": 1.25, "通信服务": 0.90, "非必需消费": 0.65, "必需消费": -0.25,
            "能源": -0.45, "金融": -0.40, "医疗保健": -0.35, "工业": -0.35,
            "原材料": -0.40, "房地产": -0.35, "公用事业": -0.30,
        },
        etf_tag_betas={"archetype:equal_weight_value": -0.65, "archetype:tech_growth": 1.30},
        is_stress_node=True,
    ),

    # ==================== RING 3: US REAL ECONOMY, EARNINGS & INFLATION CYCLE (4) ====================
    "US_MACRO_GROWTH_LABOR": USFactorNode(
        node_id="US_MACRO_GROWTH_LABOR",
        ring="ring3_economy_earnings",
        name_zh="美国实体增长、就业韧性与ISM周期",
        mechanism_zh="GDP增长、初请失业金、非农就业与ISM制造业/服务业超预期直接支撑顺周期与内需盈利分子（同时可能联动推高Ring 1利率压力）",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=1.6,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=1.1,
        unit_drift_20d_pct=2.2,
        unit_vol_mult=-0.06,
        unit_tail_skew=0.08,
        index_betas={
            "SPX": 1.00, "IXIC": 0.85, "NDX": 0.75, "DJI": 1.15,
            "IWM": 1.45, "RSP": 1.20, "SOX": 0.95, "VIX": -0.35,
        },
        sector_betas={
            "信息技术": 0.80, "通信服务": 0.95, "非必需消费": 1.30, "必需消费": 0.30,
            "能源": 1.05, "金融": 1.15, "医疗保健": 0.35, "工业": 1.25,
            "原材料": 1.20, "房地产": 0.65, "公用事业": 0.25,
        },
        etf_tag_betas={"archetype:fi_long": -0.75, "archetype:fi_hy": 0.65},
    ),
    "US_INFLATION_STICKINESS": USFactorNode(
        node_id="US_INFLATION_STICKINESS",
        ring="ring3_economy_earnings",
        name_zh="美国核心PCE/CPI通胀粘性与盈亏平衡通胀",
        mechanism_zh="核心PCE/CPI反弹与服务业通胀粘性封死联储降息空间并挤压消费毛利，利空高倍数长久期资产，反向利好上游能源与通胀挂钩定价权龙头",
        half_life_days=21.0,
        saturation_cap=1.8,
        unit_val_pct=-1.15,
        unit_erp_bp=9.0,
        unit_drift_5d_pct=-1.0,
        unit_drift_20d_pct=-1.9,
        unit_vol_mult=0.14,
        unit_tail_skew=-0.08,
        index_betas={
            "SPX": 0.90, "IXIC": 1.15, "NDX": 1.10, "DJI": 0.65,
            "IWM": 1.05, "RSP": 0.75, "SOX": 0.95, "VIX": -0.75,
        },
        sector_betas={
            "信息技术": 1.10, "通信服务": 0.85, "非必需消费": 1.20, "必需消费": 0.75,
            "能源": -0.85, "金融": 0.55, "医疗保健": 0.50, "工业": 0.75,
            "原材料": -0.45, "房地产": 1.00, "公用事业": 0.85,
        },
        etf_tag_betas={
            "archetype:fi_tips": -0.55,
            "archetype:fi_long": 1.45,
            "archetype:fi_agg": 0.80,
            "archetype:gold_physical": -0.35,
        },
        is_stress_node=True,
    ),
    "US_HOUSING_CRE_CREDIT": USFactorNode(
        node_id="US_HOUSING_CRE_CREDIT",
        ring="ring3_economy_earnings",
        name_zh="美国30Y按揭锁死与商业地产(CRE)信用压力",
        mechanism_zh="30年期房贷利率突破7%锁死成屋置换需求并拖累家装消费，同时办公楼CRE违约与CMBS利差拖累区域银行、小盘IWM与地产REITs",
        half_life_days=30.0,
        saturation_cap=1.6,
        unit_val_pct=-1.1,
        unit_erp_bp=7.0,
        unit_drift_5d_pct=-0.7,
        unit_drift_20d_pct=-1.6,
        unit_vol_mult=0.10,
        unit_tail_skew=-0.08,
        index_betas={
            "SPX": 0.45, "IXIC": 0.30, "NDX": 0.25, "DJI": 0.60,
            "IWM": 1.35, "RSP": 0.75, "SOX": 0.20, "VIX": -0.45,
        },
        sector_betas={
            "信息技术": 0.15, "通信服务": 0.15, "非必需消费": 0.85, "必需消费": 0.15,
            "能源": 0.15, "金融": 1.05, "医疗保健": 0.10, "工业": 0.65,
            "原材料": 0.55, "房地产": 1.60, "公用事业": 0.25,
        },
        etf_tag_betas={"archetype:fi_hy": 0.75},
        is_stress_node=True,
    ),
    "US_EARNINGS_SUE_GUIDANCE": USFactorNode(
        node_id="US_EARNINGS_SUE_GUIDANCE",
        ring="ring3_economy_earnings",
        name_zh="美股季报盈利超预期(SUE)与FY27指引修正",
        mechanism_zh="头部权重股与行业风向标(NVDA/AVGO/CRM/COST/MU)财报EPS超预期及前瞻指引上修，触发1-20日盈余漂移(PEAD)并强化盈利分子",
        half_life_days=18.0,
        saturation_cap=2.0,
        unit_val_pct=2.2,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=1.6,
        unit_drift_20d_pct=2.8,
        unit_vol_mult=0.06,
        unit_tail_skew=0.08,
        index_betas={
            "SPX": 1.00, "IXIC": 1.15, "NDX": 1.20, "DJI": 0.85,
            "IWM": 0.90, "RSP": 0.90, "SOX": 1.30, "VIX": -0.35,
        },
        sector_betas=_all_gics_sectors(0.85, {
            "信息技术": 1.25, "通信服务": 1.05, "非必需消费": 1.00, "工业": 0.95,
        }),
        etf_tag_betas={},
    ),

    # ==================== RING 4: US SECTOR ENGINES: AI, POWER, TARIFFS & POLICY (6) ====================
    "US_AI_CAPEX_COWOS_CYCLE": USFactorNode(
        node_id="US_AI_CAPEX_COWOS_CYCLE",
        ring="ring4_sector_policy_ai",
        name_zh="北美云厂AI资本开支、CoWoS产能与HBM存储周期",
        mechanism_zh="超大规模云厂FY27 AI资本开支、台积电CoWoS月度出货与HBM供需直接主导算力芯片/网络/设备/存储盈利弹性，同时检验云厂现金流回报",
        half_life_days=25.0,
        saturation_cap=2.2,
        unit_val_pct=2.1,
        unit_erp_bp=-7.0,
        unit_drift_5d_pct=2.0,
        unit_drift_20d_pct=3.8,
        unit_vol_mult=0.14,
        unit_tail_skew=0.06,
        index_betas={
            "SPX": 0.85, "IXIC": 1.25, "NDX": 1.45, "DJI": 0.40,
            "IWM": 0.25, "RSP": 0.35, "SOX": 1.85, "VIX": -0.45,
        },
        sector_betas={
            "信息技术": 1.60, "通信服务": 0.95, "非必需消费": 0.35, "必需消费": 0.00,
            "能源": 0.20, "金融": 0.25, "医疗保健": 0.10, "工业": 0.65,
            "原材料": 0.30, "房地产": 0.60, "公用事业": 0.70,
        },
        etf_tag_betas={"archetype:semis": 1.85, "archetype:tech_growth": 1.35},
    ),
    "US_AI_POWER_NUCLEAR_GRID": USFactorNode(
        node_id="US_AI_POWER_NUCLEAR_GRID",
        ring="ring4_sector_policy_ai",
        name_zh="AI数据中心供电、核电政策(EO14318/45U)与电网扩建",
        mechanism_zh="总统令快速审批、核电税收抵免45U延至2032与PJM/ERCOT容量拍卖紧缺，重估核电IPP、燃气轮机、电网配电、液冷与天然气管网龙头",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.0,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=1.4,
        unit_drift_20d_pct=2.8,
        unit_vol_mult=0.10,
        unit_tail_skew=0.06,
        index_betas={
            "SPX": 0.30, "IXIC": 0.20, "NDX": 0.25, "DJI": 0.25,
            "IWM": 0.25, "RSP": 0.35, "SOX": 0.35, "VIX": -0.15,
        },
        sector_betas={
            "信息技术": 0.40, "通信服务": 0.00, "非必需消费": 0.00, "必需消费": 0.00,
            "能源": 0.45, "金融": 0.00, "医疗保健": 0.00, "工业": 0.75,
            "原材料": 0.45, "房地产": 0.45, "公用事业": 1.55,
        },
        etf_tag_betas={},
    ),
    "US_TARIFF_301_232_MARGINS": USFactorNode(
        node_id="US_TARIFF_301_232_MARGINS",
        ring="ring4_sector_policy_ai",
        name_zh="美国301对等关税与232芯片/钢铝铜关税毛利挤压",
        mechanism_zh="最高法院IEEPA裁决后转向14国301关税与232 25%芯片/50%金属关税，直接挤压进口零售与跨境硬件毛利，对纯本土服务股零冲击",
        half_life_days=30.0,
        saturation_cap=2.0,
        unit_val_pct=-1.5,
        unit_erp_bp=9.0,
        unit_drift_5d_pct=-1.1,
        unit_drift_20d_pct=-2.2,
        unit_vol_mult=0.16,
        unit_tail_skew=-0.10,
        index_betas={
            "SPX": 1.00, "IXIC": 0.95, "NDX": 1.00, "DJI": 1.05,
            "IWM": 0.70, "RSP": 0.90, "SOX": 1.25, "VIX": -0.65,
        },
        sector_betas={
            "信息技术": 1.15, "通信服务": 0.25, "非必需消费": 1.35, "必需消费": 0.95,
            "能源": 0.20, "金融": 0.20, "医疗保健": 0.20, "工业": 0.90,
            "原材料": 0.85, "房地产": 0.45, "公用事业": 0.05,
        },
        etf_tag_betas={"archetype:semis": 1.25, "archetype:non_us_em": 1.10, "archetype:non_us_eu": 0.85},
        is_stress_node=True,
    ),
    "US_TECH_EXPORT_ANTITRUST": USFactorNode(
        node_id="US_TECH_EXPORT_ANTITRUST",
        ring="ring4_sector_policy_ai",
        name_zh="BIS芯片出口管制、31 CFR 851听证与反垄断审查",
        mechanism_zh="国会芯片听证(NVDA 12/02-03)、财政部Part 850/851对外投资限制及DOJ/FTC反垄断并购诉讼，直接压制高端算力/设备/EDA及涉诉龙头估值倍数",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=-1.8,
        unit_erp_bp=9.0,
        unit_drift_5d_pct=-1.4,
        unit_drift_20d_pct=-2.6,
        unit_vol_mult=0.18,
        unit_tail_skew=-0.12,
        index_betas={
            "SPX": 0.75, "IXIC": 1.15, "NDX": 1.25, "DJI": 0.40,
            "IWM": 0.20, "RSP": 0.30, "SOX": 1.65, "VIX": -0.50,
        },
        sector_betas={
            "信息技术": 1.40, "通信服务": 1.10, "非必需消费": 0.45, "必需消费": 0.10,
            "能源": 0.00, "金融": 0.45, "医疗保健": 0.25, "工业": 0.30,
            "原材料": 0.10, "房地产": 0.00, "公用事业": 0.00,
        },
        etf_tag_betas={"archetype:semis": 1.65, "archetype:tech_growth": 1.20},
        is_stress_node=True,
    ),
    "US_HEALTHCARE_CMS_FDA": USFactorNode(
        node_id="US_HEALTHCARE_CMS_FDA",
        ring="ring4_sector_policy_ai",
        name_zh="美国医保CMS药价谈判、MA审计与FDA审批周期",
        mechanism_zh="Medicare IRA药价谈判(如NVO 2027降价、LLY/ABBV豁免)、医保商保MCR审计(UNH)及FDA重磅管线审批直接分化药企、管理医疗与器械估值",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=-1.5,
        unit_erp_bp=7.0,
        unit_drift_5d_pct=-1.0,
        unit_drift_20d_pct=-2.0,
        unit_vol_mult=0.12,
        unit_tail_skew=-0.06,
        index_betas={
            "SPX": 0.20, "IXIC": 0.15, "NDX": 0.12, "DJI": 0.30,
            "IWM": 0.35, "RSP": 0.25, "SOX": 0.00, "VIX": -0.15,
        },
        sector_betas={
            "信息技术": 0.00, "通信服务": 0.00, "非必需消费": 0.00, "必需消费": 0.00,
            "能源": 0.00, "金融": 0.00, "医疗保健": 1.35, "工业": 0.00,
            "原材料": 0.00, "房地产": 0.00, "公用事业": 0.00,
        },
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "US_DEFENSE_GEOPOL_BUDGET": USFactorNode(
        node_id="US_DEFENSE_GEOPOL_BUDGET",
        ring="ring4_sector_policy_ai",
        name_zh="美国NDAA国防预算与地缘防空补库需求",
        mechanism_zh="国防授权法案拨款、中东/欧洲防空补库与航运安全升级提振军工与国防AI软件积压订单，而台海风险则对晶圆代工形成反向尾险",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=1.6,
        unit_erp_bp=-5.0,
        unit_drift_5d_pct=1.1,
        unit_drift_20d_pct=2.0,
        unit_vol_mult=0.10,
        unit_tail_skew=0.04,
        index_betas={
            "SPX": 0.15, "IXIC": 0.05, "NDX": 0.05, "DJI": 0.25,
            "IWM": 0.15, "RSP": 0.20, "SOX": -0.25, "VIX": 0.35,
        },
        sector_betas={
            "信息技术": 0.15, "通信服务": 0.00, "非必需消费": 0.00, "必需消费": 0.00,
            "能源": 0.55, "金融": 0.00, "医疗保健": 0.00, "工业": 0.85,
            "原材料": 0.15, "房地产": 0.00, "公用事业": 0.00,
        },
        etf_tag_betas={"archetype:gold_physical": 0.35},
    ),

    # ==================== RING 5: GLOBAL-TO-US MACRO, FX, ENERGY & CROSS-ASSET SPILLOVERS (6) ====================
    "GLOBAL_USD_DXY_FX_DRAG": USFactorNode(
        node_id="GLOBAL_USD_DXY_FX_DRAG",
        ring="ring5_global_cross_asset",
        name_zh="强美元(DXY)跨国营收汇兑拖累与离岸紧缩",
        mechanism_zh="美元指数DXY走强压低标普约40%海外营收(科技约57%、材料约50%)的美元折算盈利，对纯美国本土公用事业/小盘股影响极小或反向受益",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=-1.0,
        unit_erp_bp=5.0,
        unit_drift_5d_pct=-0.8,
        unit_drift_20d_pct=-1.8,
        unit_vol_mult=0.08,
        unit_tail_skew=-0.05,
        index_betas={
            "SPX": 1.00, "IXIC": 1.20, "NDX": 1.30, "DJI": 0.95,
            "IWM": -0.15, "RSP": 0.65, "SOX": 1.15, "VIX": -0.35,
        },
        sector_betas={
            "信息技术": 1.35, "通信服务": 0.95, "非必需消费": 0.80, "必需消费": 1.05,
            "能源": 0.75, "金融": 0.40, "医疗保健": 0.70, "工业": 0.85,
            "原材料": 1.15, "房地产": 0.35, "公用事业": 0.05,
        },
        etf_tag_betas={
            "archetype:non_us_em": 1.35,
            "archetype:non_us_eu": 1.25,
            "archetype:non_us_global": 0.95,
            "archetype:gold_physical": 0.70,
        },
        is_stress_node=True,
    ),
    "GLOBAL_BOJ_CARRY_TIC_SELL": USFactorNode(
        node_id="GLOBAL_BOJ_CARRY_TIC_SELL",
        ring="ring5_global_cross_asset",
        name_zh="日本央行加息、日元套息平仓与海外美债抛压",
        mechanism_zh="日本央行鹰派表态、日债收益率上行或USD/JPY 3日急跌触发日元套息去杠杆与外资抛售美债，同时冲击美债长端与纳指高贝塔筹码",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_val_pct=-1.5,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=-1.7,
        unit_drift_20d_pct=-2.6,
        unit_vol_mult=0.24,
        unit_tail_skew=-0.16,
        index_betas={
            "SPX": 1.00, "IXIC": 1.30, "NDX": 1.35, "DJI": 0.75,
            "IWM": 1.05, "RSP": 0.80, "SOX": 1.45, "VIX": -1.15,
        },
        sector_betas=_all_gics_sectors(0.75, {
            "信息技术": 1.30, "通信服务": 1.05, "非必需消费": 1.00, "金融": 0.85,
            "必需消费": 0.40, "公用事业": 0.45, "医疗保健": 0.50,
        }),
        etf_tag_betas={"archetype:fi_long": 0.90, "archetype:non_us_global": 0.85},
        is_stress_node=True,
    ),
    "GLOBAL_ENERGY_OPEC_WTI": USFactorNode(
        node_id="GLOBAL_ENERGY_OPEC_WTI",
        ring="ring5_global_cross_asset",
        name_zh="OPEC+供给、原油(WTI/Brent)与欧洲气价通胀冲击",
        mechanism_zh="油气价格上行与美国战略石油储备低位推升通胀预期并压缩下游消费/制造毛利，但强力增厚美股能源油气与LNG出口龙头盈利",
        half_life_days=18.0,
        saturation_cap=2.0,
        unit_val_pct=-0.85,
        unit_erp_bp=6.0,
        unit_drift_5d_pct=-0.7,
        unit_drift_20d_pct=-1.4,
        unit_vol_mult=0.14,
        unit_tail_skew=-0.06,
        index_betas={
            "SPX": 0.70, "IXIC": 0.85, "NDX": 0.80, "DJI": 0.55,
            "IWM": 0.65, "RSP": 0.45, "SOX": 0.70, "VIX": -0.55,
        },
        sector_betas={
            "信息技术": 0.65, "通信服务": 0.40, "非必需消费": 1.05, "必需消费": 0.65,
            "能源": -1.75, "金融": 0.35, "医疗保健": 0.20, "工业": 0.65,
            "原材料": -0.30, "房地产": 0.35, "公用事业": 0.30,
        },
        etf_tag_betas={"archetype:fi_long": 0.65, "archetype:fi_tips": -0.35},
        is_stress_node=True,
    ),
    "GLOBAL_GOLD_COPPER_MUTEX": USFactorNode(
        node_id="GLOBAL_GOLD_COPPER_MUTEX",
        ring="ring5_global_cross_asset",
        name_zh="跨项目黄金红灯合规互斥锁（零虚幻估值扣减）",
        mechanism_zh="黄金子系统处于红灯禁开新仓状态时，对GLD/GLDM/IAUM/GDX/IGLN及含金矿企NEM/FCX执行硬性开新仓禁令，严格不虚扣底层公允估值",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,   # Pure compliance trade gate — ZERO phantom FV hit!
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.0,
        unit_drift_20d_pct=0.0,
        unit_vol_mult=0.0,
        unit_tail_skew=0.0,
        index_betas={},
        sector_betas={},
        etf_tag_betas={"archetype:gold_physical": 1.00, "archetype:gold_miner": 1.00},
        is_stress_node=False,
    ),
    "GLOBAL_CRYPTO_LIQ_THERMO": USFactorNode(
        node_id="GLOBAL_CRYPTO_LIQ_THERMO",
        ring="ring5_global_cross_asset",
        name_zh="比特币只读流动性温度计（银发〔2026〕42号·0%配置）",
        mechanism_zh="BTC回撤与美国现货ETF资金净流出作为美元投机流动性温度计（依银发〔2026〕42号境内禁令，本项目配置严格为0%），直接冲击MSTR/COIN并微幅映射高贝塔成长情绪",
        half_life_days=7.0,
        saturation_cap=1.8,
        unit_val_pct=-1.4,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=-0.9,
        unit_drift_20d_pct=-1.4,
        unit_vol_mult=0.18,
        unit_tail_skew=-0.10,
        index_betas={
            "SPX": 0.15, "IXIC": 0.35, "NDX": 0.30, "DJI": 0.05,
            "IWM": 0.30, "RSP": 0.10, "SOX": 0.25, "VIX": -0.35,
        },
        sector_betas={
            "信息技术": 0.25, "通信服务": 0.15, "非必需消费": 0.20, "必需消费": 0.00,
            "能源": 0.00, "金融": 0.20, "医疗保健": 0.00, "工业": 0.05,
            "原材料": 0.00, "房地产": 0.00, "公用事业": 0.00,
        },
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "US_MICRO_FILING_QDII_FRIC": USFactorNode(
        node_id="US_MICRO_FILING_QDII_FRIC",
        ring="ring5_global_cross_asset",
        name_zh="SEC重大公告、QDII高溢价临停与跨境税费微摩擦",
        mechanism_zh="美股SEC 8-K/6-K/10-Q/10-K/Form 144公告（已过滤常规424B2/FWP债票噪音）及在岸QDII高溢价/临停磨损；估值扣减由haircut_pct一次性精确计提，零重复计算",
        half_life_days=7.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,   # Exact valuation penalty carried once via haircut_pct (zero double-counting!)
        unit_erp_bp=0.0,
        unit_drift_5d_pct=-1.2,
        unit_drift_20d_pct=-2.0,
        unit_vol_mult=0.25,
        unit_tail_skew=-0.24,
        index_betas={},
        sector_betas={},
        etf_tag_betas={},
        is_stress_node=True,
    ),
}

# Exact liquidity/rate node subset for the 3-leg additive bridge
US_LIQUIDITY_RATE_NODES: frozenset[str] = frozenset(
    {
        "US_FED_REAL_RATE_PATH",
        "US_CURVE_TERM_PREMIUM",
        "US_NET_LIQUIDITY_PLUMBING",
        "US_FISCAL_AUCTION_SHUTDOWN",
        "US_HY_CCC_PRIVATE_CREDIT",
        "US_VOL_GAMMA_STRUCTURE",
        "US_BUYBACK_FLOW_WINDOW",
        "GLOBAL_USD_DXY_FX_DRAG",
        "GLOBAL_BOJ_CARRY_TIC_SELL",
        "GLOBAL_CRYPTO_LIQ_THERMO",
    }
)


# ==================== ALL 61 US / UCITS / QDII / HKEX ETF PROFILES (§3.3 of US.md) ====================
# Covers all 58 core US/cross-border ETFs (39 offshore US + 7 US Ireland UCITS + 11 onshore US QDII + 03096 HKEX)
# PLUS the 3 USD global/gold Ireland UCITS (SWDA, VWRA, IGLN) = 61 total.
US_ETF_PROFILES: dict[str, dict[str, Any]] = {
    # --- Offshore US: Broad Cap-Wtd (3) ---
    "SPYM": {"archetype": "broad_us", "underlying": "SPX", "div_yield_pct": 1.25, "wht_cn_pct": 10.0, "us_estate_tax": True, "duration_y": None},
    "VOO": {"archetype": "broad_us", "underlying": "SPX", "div_yield_pct": 1.25, "wht_cn_pct": 10.0, "us_estate_tax": True, "duration_y": None},
    "VTI": {"archetype": "broad_us", "underlying": "SPX", "iwm_blend": 0.12, "div_yield_pct": 1.25, "wht_cn_pct": 10.0, "us_estate_tax": True, "duration_y": None},
    # --- Offshore US: Tech / Growth Broad (2) ---
    "QQQM": {"archetype": "tech_growth", "underlying": "NDX", "div_yield_pct": 0.55, "wht_cn_pct": 10.0, "us_estate_tax": True, "tech_cap_locked": True},
    "VUG": {"archetype": "tech_growth", "underlying": "NDX", "spx_blend": 0.30, "div_yield_pct": 0.50, "wht_cn_pct": 10.0, "us_estate_tax": True, "tech_cap_locked": True},
    # --- Offshore US: Equal-Wtd / Value / Dividend (4) ---
    "RSP": {"archetype": "equal_weight_value", "underlying": "RSP", "div_yield_pct": 1.65, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "VTV": {"archetype": "equal_weight_value", "underlying": "DJI", "rsp_blend": 0.45, "div_yield_pct": 2.25, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "SCHD": {"archetype": "equal_weight_value", "underlying": "DJI", "rsp_blend": 0.50, "div_yield_pct": 3.55, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "VIG": {"archetype": "equal_weight_value", "underlying": "SPX", "rsp_blend": 0.40, "div_yield_pct": 1.75, "wht_cn_pct": 10.0, "us_estate_tax": True},
    # --- Offshore US: Semiconductors (2) ---
    "SMH": {"archetype": "semis", "underlying": "SOX", "top_conc_mult": 1.10, "div_yield_pct": 0.45, "wht_cn_pct": 10.0, "us_estate_tax": True, "tech_cap_locked": True},
    "SOXX": {"archetype": "semis", "underlying": "SOX", "top_conc_mult": 1.00, "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": True, "tech_cap_locked": True},
    # --- Offshore US: 10 GICS Sector SPDRs + XLRE REIT (11) ---
    "XLK": {"archetype": "sector_spdr", "sector_zh": "信息技术", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": True, "tech_cap_locked": True},
    "XLC": {"archetype": "sector_spdr", "sector_zh": "通信服务", "div_yield_pct": 0.90, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLY": {"archetype": "sector_spdr", "sector_zh": "非必需消费", "div_yield_pct": 0.80, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLP": {"archetype": "sector_spdr", "sector_zh": "必需消费", "div_yield_pct": 2.45, "wht_cn_pct": 10.0, "us_estate_tax": True, "pseudo_defensive": True},
    "XLE": {"archetype": "sector_spdr", "sector_zh": "能源", "div_yield_pct": 3.20, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLF": {"archetype": "sector_spdr", "sector_zh": "金融", "div_yield_pct": 1.45, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLV": {"archetype": "sector_spdr", "sector_zh": "医疗保健", "div_yield_pct": 1.55, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLI": {"archetype": "sector_spdr", "sector_zh": "工业", "div_yield_pct": 1.35, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLB": {"archetype": "sector_spdr", "sector_zh": "原材料", "div_yield_pct": 1.85, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLU": {"archetype": "sector_spdr", "sector_zh": "公用事业", "div_yield_pct": 2.85, "wht_cn_pct": 10.0, "us_estate_tax": True},
    "XLRE": {"archetype": "reit_spdr", "sector_zh": "房地产", "div_yield_pct": 3.25, "wht_cn_pct": 10.0, "us_estate_tax": True},
    # --- Offshore US: Cash / T-Bill / FRN (3) ---
    "SGOV": {"archetype": "cash_mmf", "duration_y": 0.08, "div_yield_pct": 3.85, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    "VBIL": {"archetype": "cash_mmf", "duration_y": 0.08, "div_yield_pct": 3.88, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    "USFR": {"archetype": "cash_mmf", "duration_y": 0.02, "div_yield_pct": 3.92, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    # --- Offshore US: Fixed Income (5) ---
    "SHY": {"archetype": "fi_short", "duration_y": 1.9, "div_yield_pct": 4.45, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    "VTIP": {"archetype": "fi_tips", "duration_y": 2.5, "div_yield_pct": 4.35, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    "BND": {"archetype": "fi_agg", "duration_y": 6.0, "div_yield_pct": 4.85, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    "USHY": {"archetype": "fi_hy", "duration_y": 3.2, "div_yield_pct": 7.60, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    "TLT": {"archetype": "fi_long", "duration_y": 16.5, "div_yield_pct": 4.95, "wht_cn_pct": 0.0, "us_estate_tax": True, "qii_exempt": True},
    # --- Offshore US: Non-US Global / EU / EM Listed on US Exchanges (5) ---
    "VT": {"archetype": "non_us_global", "underlying": "SPX", "non_us_weight": 0.37, "div_yield_pct": 1.85, "wht_cn_pct": 10.0, "foreign_l1_wht_pct": 3.0, "us_estate_tax": True},
    "VXUS": {"archetype": "non_us_global", "underlying": "RSP", "non_us_weight": 1.00, "div_yield_pct": 2.95, "wht_cn_pct": 10.0, "foreign_l1_wht_pct": 8.0, "us_estate_tax": True},
    "VGK": {"archetype": "non_us_eu", "underlying": "RSP", "non_us_weight": 1.00, "div_yield_pct": 3.15, "wht_cn_pct": 10.0, "foreign_l1_wht_pct": 8.0, "us_estate_tax": True},
    "VWO": {"archetype": "non_us_em", "underlying": "RSP", "non_us_weight": 1.00, "div_yield_pct": 2.90, "wht_cn_pct": 10.0, "foreign_l1_wht_pct": 8.0, "us_estate_tax": True},
    "IEMG": {"archetype": "non_us_em", "underlying": "RSP", "non_us_weight": 1.00, "div_yield_pct": 2.65, "wht_cn_pct": 10.0, "foreign_l1_wht_pct": 8.0, "us_estate_tax": True},
    # --- Offshore US: Gold-Locked (4) ---
    "GLD": {"archetype": "gold_physical", "div_yield_pct": 0.0, "wht_cn_pct": 0.0, "us_estate_tax": True, "gold_locked_asset": True},
    "GLDM": {"archetype": "gold_physical", "div_yield_pct": 0.0, "wht_cn_pct": 0.0, "us_estate_tax": True, "gold_locked_asset": True},
    "IAUM": {"archetype": "gold_physical", "div_yield_pct": 0.0, "wht_cn_pct": 0.0, "us_estate_tax": True, "gold_locked_asset": True},
    "GDX": {"archetype": "gold_miner", "div_yield_pct": 0.90, "wht_cn_pct": 10.0, "us_estate_tax": True, "gold_locked_asset": True},
    # --- Ireland UCITS US (7) + Global/Gold UCITS (3) = 10 ---
    "CSPX": {"archetype": "ucits_us", "underlying": "SPX", "div_yield_pct": 1.25, "wht_cn_pct": 15.0, "us_estate_tax": False, "accumulating": True},
    "VUAA": {"archetype": "ucits_us", "underlying": "SPX", "div_yield_pct": 1.25, "wht_cn_pct": 15.0, "us_estate_tax": False, "accumulating": True},
    "CNDX": {"archetype": "ucits_us_tech", "underlying": "NDX", "div_yield_pct": 0.55, "wht_cn_pct": 15.0, "us_estate_tax": False, "accumulating": True, "tech_cap_locked": True},
    "EQQQ": {"archetype": "ucits_us_tech", "underlying": "NDX", "div_yield_pct": 0.55, "wht_cn_pct": 15.0, "us_estate_tax": False, "accumulating": False, "tech_cap_locked": True},
    "IUIT": {"archetype": "ucits_us_tech", "underlying": "NDX", "sector_zh": "信息技术", "div_yield_pct": 0.65, "wht_cn_pct": 15.0, "us_estate_tax": False, "accumulating": True, "tech_cap_locked": True},
    "XDEW": {"archetype": "ucits_us_ew", "underlying": "RSP", "div_yield_pct": 1.65, "wht_cn_pct": 15.0, "us_estate_tax": False, "accumulating": True},
    "IB01": {"archetype": "cash_mmf", "duration_y": 0.35, "div_yield_pct": 3.90, "wht_cn_pct": 0.0, "us_estate_tax": False, "accumulating": True},
    "SWDA": {"archetype": "non_us_global", "underlying": "SPX", "non_us_weight": 0.28, "div_yield_pct": 1.55, "wht_cn_pct": 15.0, "foreign_l1_wht_pct": 2.2, "us_estate_tax": False, "accumulating": True},
    "VWRA": {"archetype": "non_us_global", "underlying": "SPX", "non_us_weight": 0.37, "div_yield_pct": 1.85, "wht_cn_pct": 15.0, "foreign_l1_wht_pct": 3.0, "us_estate_tax": False, "accumulating": True},
    "IGLN": {"archetype": "gold_physical", "div_yield_pct": 0.0, "wht_cn_pct": 0.0, "us_estate_tax": False, "accumulating": True, "gold_locked_asset": True},
    # --- Onshore US QDII (11) ---
    "513500": {"archetype": "qdii_us_spx", "underlying": "SPX", "div_yield_pct": 1.25, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True},
    "513650": {"archetype": "qdii_us_spx", "underlying": "SPX", "div_yield_pct": 1.25, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "no_otc_feeder": True},
    "513850": {"archetype": "qdii_us_mega", "underlying": "SPX", "ndx_blend": 0.35, "div_yield_pct": 1.00, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True},
    "513400": {"archetype": "qdii_us_dji", "underlying": "DJI", "div_yield_pct": 1.80, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True},
    "159501": {"archetype": "qdii_us_ndx", "underlying": "NDX", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    "159696": {"archetype": "qdii_us_ndx", "underlying": "NDX", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    "513100": {"archetype": "qdii_us_ndx", "underlying": "NDX", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    "513300": {"archetype": "qdii_us_ndx", "underlying": "NDX", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    "159632": {"archetype": "qdii_us_ndx", "underlying": "NDX", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    "159941": {"archetype": "qdii_us_ndx", "underlying": "NDX", "div_yield_pct": 0.65, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    "159509": {"archetype": "qdii_us_ndxt", "underlying": "NDX", "sox_blend": 0.35, "div_yield_pct": 0.40, "wht_cn_pct": 10.0, "us_estate_tax": False, "unhedged_cny": True, "tech_cap_locked": True},
    # --- Offshore HKEX USD MMF (1) ---
    "03096": {"archetype": "cash_mmf", "duration_y": 0.08, "div_yield_pct": 3.85, "wht_cn_pct": 0.0, "us_estate_tax": False, "accumulating": True},
}


# ==================== ALL 80 US CORE STOCKS EXPOSURE OVERRIDES (§3.4 of US.md) ====================
US_STOCK_ARCHETYPES: dict[str, str] = {
    # Archetype A — Hyperscaler Cloud & AI Capex Spenders (5)
    "MSFT": "A_hyperscaler_ai", "GOOGL": "A_hyperscaler_ai", "AMZN": "A_hyperscaler_ai",
    "META": "A_hyperscaler_ai", "ORCL": "A_hyperscaler_ai",
    # Archetype B — AI Compute Silicon, Networking, Semicap & Foundry (11)
    "NVDA": "B_ai_semi_foundry", "AVGO": "B_ai_semi_foundry", "AMD": "B_ai_semi_foundry",
    "TSM": "B_ai_semi_foundry", "ASML": "B_ai_semi_foundry", "KLAC": "B_ai_semi_foundry",
    "LRCX": "B_ai_semi_foundry", "SNPS": "B_ai_semi_foundry", "ANET": "B_ai_semi_foundry",
    "COHR": "B_ai_semi_foundry", "ADI": "B_ai_semi_foundry",
    # Archetype C — Memory Supercycle, Hardware OEM & Distressed AI/Crypto Vehicles (6)
    "MU": "C_memory_oem_distressed", "DELL": "C_memory_oem_distressed", "AAPL": "C_memory_oem_distressed",
    "CRWV": "C_memory_oem_distressed", "ANT": "C_memory_oem_distressed", "MSTR": "C_memory_oem_distressed",
    # Archetype D — Enterprise SaaS & Cybersecurity (5)
    "CRM": "D_enterprise_saas", "NOW": "D_enterprise_saas", "PLTR": "D_enterprise_saas",
    "CRWD": "D_enterprise_saas", "FTNT": "D_enterprise_saas",
    # Archetype E — AI Power, Nuclear, Grid & Gas Infrastructure (9)
    "CEG": "E_ai_power_grid", "VST": "E_ai_power_grid", "SO": "E_ai_power_grid",
    "GEV": "E_ai_power_grid", "ETN": "E_ai_power_grid", "VRT": "E_ai_power_grid",
    "CAT": "E_ai_power_grid", "WMB": "E_ai_power_grid", "CCJ": "E_ai_power_grid",
    # Archetype F — Financials Sub-Sector Split (11)
    "JPM": "F_fin_bank_broker", "GS": "F_fin_bank_broker", "SCHW": "F_fin_bank_broker",
    "BX": "F_fin_alt_am", "BLK": "F_fin_alt_am",
    "CB": "F_fin_insurer_cong", "BRK.B": "F_fin_insurer_cong",
    "CME": "F_fin_exchange_rating", "SPGI": "F_fin_exchange_rating",
    "V": "F_fin_payments", "COIN": "F_fin_crypto_exchange",
    # Archetype G — Traditional Energy, Defense, Rail, Waste & Industrial Gas (11)
    "XOM": "G_energy_defense_ind", "CVX": "G_energy_defense_ind", "SLB": "G_energy_defense_ind",
    "LNG": "G_energy_defense_ind", "LMT": "G_energy_defense_ind", "RTX": "G_energy_defense_ind",
    "GE": "G_energy_defense_ind", "RKLB": "G_energy_defense_ind", "UNP": "G_energy_defense_ind",
    "WM": "G_energy_defense_ind", "LIN": "G_energy_defense_ind",
    # Archetype H — Gold & Copper Miners (2 — HARD CROSS-PROJECT MUTEX!)
    "NEM": "H_gold_copper_mutex", "FCX": "H_gold_copper_mutex",
    # Archetype I — Health Care Sub-Sector Split (9)
    "LLY": "I_hc_glp1", "NVO": "I_hc_glp1",
    "ABBV": "I_hc_pharma_biotech", "JNJ": "I_hc_pharma_biotech", "VRTX": "I_hc_pharma_biotech",
    "ABT": "I_hc_medtech_tools", "ISRG": "I_hc_medtech_tools", "TMO": "I_hc_medtech_tools",
    "UNH": "I_hc_managed_care",
    # Archetype J — Consumer, Travel, Telecom, Media & REITs (11)
    "COST": "J_consumer_reit", "WMT": "J_consumer_reit", "PM": "J_consumer_reit",
    "HD": "J_consumer_reit", "MCD": "J_consumer_reit", "BKNG": "J_consumer_reit",
    "TSLA": "J_consumer_reit", "NFLX": "J_consumer_reit", "TMUS": "J_consumer_reit",
    "EQIX": "J_consumer_reit", "PLD": "J_consumer_reit",
}

US_GOLD_LOCKED_STOCKS: frozenset[str] = frozenset({"NEM", "FCX"})
US_CRYPTO_THERMO_STOCKS: frozenset[str] = frozenset({"MSTR", "COIN"})
US_PRIVATE_CREDIT_STRESS_STOCKS: frozenset[str] = frozenset({"CRWV", "ORCL", "BX"})
US_PSEUDO_DEFENSIVE_STOCKS: frozenset[str] = frozenset({"COST", "WMT"})
US_PEAK_CYCLE_STOCKS: frozenset[str] = frozenset({"MU"})
US_REIT_STOCKS: frozenset[str] = frozenset({"EQIX", "PLD"})

# Complete stock-specific causal beta overrides for ALL 80 US core stocks (§3.4 of US.md)
US_STOCK_EXPOSURE_OVERRIDES: dict[str, dict[str, float]] = {
    # ==================== ARCHETYPE A: HYPERSCALERS (5) ====================
    "MSFT": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.35,
        "US_TECH_EXPORT_ANTITRUST": 1.05,
        "US_TARIFF_301_232_MARGINS": 0.25,
        "US_BUYBACK_FLOW_WINDOW": 1.15,
        "GLOBAL_USD_DXY_FX_DRAG": 1.25,
        "US_HY_CCC_PRIVATE_CREDIT": 0.45,
    },
    "GOOGL": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.15,
        "US_TECH_EXPORT_ANTITRUST": 0.40,  # Post-breakup dismissal relief
        "US_TARIFF_301_232_MARGINS": 0.20,
        "US_BUYBACK_FLOW_WINDOW": 1.25,
        "GLOBAL_USD_DXY_FX_DRAG": 1.20,
        "US_HY_CCC_PRIVATE_CREDIT": 0.40,
    },
    "AMZN": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.25,
        "US_TARIFF_301_232_MARGINS": 1.45,  # 3P cross-border seller exposure
        "US_MACRO_GROWTH_LABOR": 1.25,
        "US_TECH_EXPORT_ANTITRUST": 0.85,
        "US_BUYBACK_FLOW_WINDOW": 0.45,
        "GLOBAL_USD_DXY_FX_DRAG": 0.95,
    },
    "META": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.25,
        "US_MACRO_GROWTH_LABOR": 1.15,
        "US_TECH_EXPORT_ANTITRUST": 1.25,  # FTC appeal + EU fines
        "US_TARIFF_301_232_MARGINS": 0.35,
        "US_BUYBACK_FLOW_WINDOW": 1.15,
        "GLOBAL_USD_DXY_FX_DRAG": 1.10,
    },
    "ORCL": {
        "US_HY_CCC_PRIVATE_CREDIT": 1.70,  # CDS 356bp, debt-funded OCI capex, negative FCF!
        "US_FED_REAL_RATE_PATH": 1.55,
        "US_AI_CAPEX_COWOS_CYCLE": 1.45,
        "US_NET_LIQUIDITY_PLUMBING": 1.35,
        "US_TARIFF_301_232_MARGINS": 0.30,
        "US_BUYBACK_FLOW_WINDOW": 0.25,
    },

    # ==================== ARCHETYPE B: AI SILICON, NETWORKING, SEMICAP & FOUNDRY (11) ====================
    "NVDA": {
        "US_AI_CAPEX_COWOS_CYCLE": 2.00,
        "US_TECH_EXPORT_ANTITRUST": 2.00,  # Dec 2-3 House/Senate hearings, BIS
        "US_HY_CCC_PRIVATE_CREDIT": 1.10,  # Downstream neocloud CRWV financing
        "US_TARIFF_301_232_MARGINS": 1.30,
        "GLOBAL_BOJ_CARRY_TIC_SELL": 1.50,
    },
    "AVGO": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.75,
        "US_EARNINGS_SUE_GUIDANCE": 1.30,  # 12/09 Q4 catalyst
        "US_TECH_EXPORT_ANTITRUST": 0.90,  # VMware software cushion
        "US_TARIFF_301_232_MARGINS": 1.00,
    },
    "AMD": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.70,
        "US_TECH_EXPORT_ANTITRUST": 1.45,
        "US_FED_REAL_RATE_PATH": 1.55,     # High fwd PE 35-45x
        "US_TARIFF_301_232_MARGINS": 1.15,
    },
    "TSM": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.85,
        "US_DEFENSE_GEOPOL_BUDGET": -1.60,  # Taiwan Strait negative tail!
        "US_TARIFF_301_232_MARGINS": 1.65,  # Section 232 25% chip tariff
        "US_TECH_EXPORT_ANTITRUST": 1.50,
        "GLOBAL_USD_DXY_FX_DRAG": 0.95,
    },
    "ASML": {
        "US_TECH_EXPORT_ANTITRUST": 1.85,  # US/Dutch DUV/EUV export bans
        "US_AI_CAPEX_COWOS_CYCLE": 1.55,
        "US_TARIFF_301_232_MARGINS": 1.25,
        "GLOBAL_USD_DXY_FX_DRAG": 1.25,
    },
    "KLAC": {
        "US_TECH_EXPORT_ANTITRUST": 1.65,
        "US_AI_CAPEX_COWOS_CYCLE": 1.55,
        "US_TARIFF_301_232_MARGINS": 1.10,
    },
    "LRCX": {
        "US_TECH_EXPORT_ANTITRUST": 1.65,
        "US_AI_CAPEX_COWOS_CYCLE": 1.55,
        "US_TARIFF_301_232_MARGINS": 1.15,
    },
    "SNPS": {
        "US_TECH_EXPORT_ANTITRUST": 1.50,
        "US_AI_CAPEX_COWOS_CYCLE": 1.35,
        "US_HY_CCC_PRIVATE_CREDIT": 0.75,  # Ansys integration leverage
        "US_TARIFF_301_232_MARGINS": 0.25,
    },
    "ANET": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.90,  # MSFT/META >40% concentration
        "US_TECH_EXPORT_ANTITRUST": 0.55,
        "US_FED_REAL_RATE_PATH": 1.45,
        "US_TARIFF_301_232_MARGINS": 0.85,
    },
    "COHR": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.95,  # 800G/1.6T optical/OCS
        "US_HY_CCC_PRIVATE_CREDIT": 1.00,  # De-leveraging / capex FCF drag
        "US_TARIFF_301_232_MARGINS": 1.05,
    },
    "ADI": {
        "US_MACRO_GROWTH_LABOR": 1.45,     # Industrial/auto analog cycle
        "US_AI_CAPEX_COWOS_CYCLE": 0.75,
        "US_TECH_EXPORT_ANTITRUST": 0.60,
        "US_TARIFF_301_232_MARGINS": 0.95,
    },

    # ==================== ARCHETYPE C: MEMORY, OEM & DISTRESSED AI/CRYPTO (6) ====================
    "MU": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.90,   # HBM4/DRAM cycle
        "US_TARIFF_301_232_MARGINS": 0.70,  # CHIPS Act US fab partial hedge
        "US_TECH_EXPORT_ANTITRUST": 1.15,
        "US_BREADTH_CONCENTRATION": 1.25,
    },
    "DELL": {
        "US_AI_CAPEX_COWOS_CYCLE": 1.10,   # $132B AI server backlog damped by HBM margin squeeze
        "US_TARIFF_301_232_MARGINS": 1.35,
        "US_HY_CCC_PRIVATE_CREDIT": 1.10,  # CRWV customer credit
        "US_INFLATION_STICKINESS": 1.25,   # Memory inflation OEM margin drag
    },
    "AAPL": {
        "US_AI_CAPEX_COWOS_CYCLE": 0.35,   # Avoids capex burn
        "US_TARIFF_301_232_MARGINS": 1.75,  # 16-country 301 + 232 chip supply chain
        "GLOBAL_USD_DXY_FX_DRAG": 1.45,
        "US_BUYBACK_FLOW_WINDOW": 1.50,
        "US_TECH_EXPORT_ANTITRUST": 0.85,
    },
    "CRWV": {
        "US_HY_CCC_PRIVATE_CREDIT": 2.50,  # CDS 1,314-1,534bp! Distressed call option
        "US_FED_REAL_RATE_PATH": 2.00,
        "US_NET_LIQUIDITY_PLUMBING": 1.85,
        "US_AI_CAPEX_COWOS_CYCLE": 1.45,
        "US_VOL_GAMMA_STRUCTURE": 1.80,
    },
    "ANT": {
        "US_FED_REAL_RATE_PATH": 1.90,     # Nov-19 IPO, high operating leverage
        "US_AI_CAPEX_COWOS_CYCLE": 1.80,
        "US_HY_CCC_PRIVATE_CREDIT": 1.25,
        "US_TECH_EXPORT_ANTITRUST": 1.15,
        "US_TARIFF_301_232_MARGINS": 0.15,
    },
    "MSTR": {
        # Override IT sector betas completely -> pure BTC liquidity & financing vehicle!
        "GLOBAL_CRYPTO_LIQ_THERMO": 2.60,
        "US_HY_CCC_PRIVATE_CREDIT": 1.60,  # Pref/convertible refinancing when mNAV < 1
        "US_NET_LIQUIDITY_PLUMBING": 1.75,
        "US_FED_REAL_RATE_PATH": 1.55,
        "US_VOL_GAMMA_STRUCTURE": 1.90,
        "US_AI_CAPEX_COWOS_CYCLE": 0.00,
        "US_TARIFF_301_232_MARGINS": 0.00,
        "US_TECH_EXPORT_ANTITRUST": 0.00,
        "GLOBAL_USD_DXY_FX_DRAG": 0.35,
    },

    # ==================== ARCHETYPE D: ENTERPRISE SAAS & CYBERSECURITY (5) ====================
    "CRM": {
        "US_TARIFF_301_232_MARGINS": 0.05,
        "US_EARNINGS_SUE_GUIDANCE": 1.50,  # Agentforce ARR & FCF catalyst
        "US_AI_CAPEX_COWOS_CYCLE": 0.20,   # AI software user, not CoWoS hardware capex
        "US_FED_REAL_RATE_PATH": 0.65,     # Value SaaS at 12.3x Fwd PE / 35% OPM (low duration)
        "US_NET_LIQUIDITY_PLUMBING": 0.65,
        "US_HY_CCC_PRIVATE_CREDIT": 0.40,  # Investment-grade balance sheet & strong FCF
        "US_BREADTH_CONCENTRATION": 0.25,  # Non-crowded value software
        "US_INFLATION_STICKINESS": 0.55,
        "GLOBAL_USD_DXY_FX_DRAG": 0.70,    # ~67% US domestic revenue
        "GLOBAL_BOJ_CARRY_TIC_SELL": 0.65,
        "US_TECH_EXPORT_ANTITRUST": 0.20,
    },
    "NOW": {
        "US_TARIFF_301_232_MARGINS": 0.05,
        "US_FISCAL_AUCTION_SHUTDOWN": 1.10,  # Federal IT contract timing around Dec 12 CR
        "US_AI_CAPEX_COWOS_CYCLE": 0.85,
        "US_FED_REAL_RATE_PATH": 1.20,
        "US_TECH_EXPORT_ANTITRUST": 0.25,
    },
    "PLTR": {
        "US_DEFENSE_GEOPOL_BUDGET": 1.45,
        "US_FISCAL_AUCTION_SHUTDOWN": 0.90,
        "US_FED_REAL_RATE_PATH": 1.95,     # Fwd 64-85x extreme duration
        "US_BREADTH_CONCENTRATION": 1.50,
        "US_TARIFF_301_232_MARGINS": 0.05,
        "GLOBAL_CRYPTO_LIQ_THERMO": 0.45,
    },
    "CRWD": {
        "US_FED_REAL_RATE_PATH": 2.00,     # Fwd 131-143x
        "US_TECH_EXPORT_ANTITRUST": 1.60,  # $43.9B ZS all-stock M&A review
        "US_TARIFF_301_232_MARGINS": 0.05,
        "US_BREADTH_CONCENTRATION": 1.35,
    },
    "FTNT": {
        "US_TARIFF_301_232_MARGINS": 0.65,  # Hardware firewall ASIC refresh
        "US_TECH_EXPORT_ANTITRUST": -0.30,  # Beneficiary of CRWD/ZS distraction
        "US_FED_REAL_RATE_PATH": 1.25,
        "US_AI_CAPEX_COWOS_CYCLE": 0.55,
    },

    # ==================== ARCHETYPE E: AI POWER, NUCLEAR, GRID & GAS INFRASTRUCTURE (9) ====================
    "CEG": {
        "US_AI_POWER_NUCLEAR_GRID": 2.00,
        "US_AI_CAPEX_COWOS_CYCLE": 1.15,
        "US_FED_REAL_RATE_PATH": 0.85,     # Less bond-proxy than regulated utilities
        "US_CURVE_TERM_PREMIUM": 0.65,
        "US_TARIFF_301_232_MARGINS": 0.05,
    },
    "VST": {
        "US_AI_POWER_NUCLEAR_GRID": 2.00,
        "US_AI_CAPEX_COWOS_CYCLE": 1.15,
        "US_FED_REAL_RATE_PATH": 0.85,
        "US_CURVE_TERM_PREMIUM": 0.65,
        "US_TARIFF_301_232_MARGINS": 0.05,
    },
    "SO": {
        "US_FED_REAL_RATE_PATH": 1.55,     # Regulated bond-proxy utility
        "US_CURVE_TERM_PREMIUM": 1.45,
        "US_AI_POWER_NUCLEAR_GRID": 1.10,
        "US_TARIFF_301_232_MARGINS": 0.00,
        "GLOBAL_USD_DXY_FX_DRAG": 0.00,
    },
    "GEV": {
        "US_AI_POWER_NUCLEAR_GRID": 1.90,
        "US_AI_CAPEX_COWOS_CYCLE": 1.55,
        "US_TARIFF_301_232_MARGINS": 0.70,
        "US_FED_REAL_RATE_PATH": 1.15,
    },
    "ETN": {
        "US_AI_POWER_NUCLEAR_GRID": 1.75,
        "US_AI_CAPEX_COWOS_CYCLE": 1.45,
        "US_TARIFF_301_232_MARGINS": 0.70,
        "US_FED_REAL_RATE_PATH": 1.00,
    },
    "VRT": {
        "US_AI_POWER_NUCLEAR_GRID": 1.85,
        "US_AI_CAPEX_COWOS_CYCLE": 1.65,
        "US_TARIFF_301_232_MARGINS": 0.75,
        "US_HY_CCC_PRIVATE_CREDIT": 0.95,
    },
    "CAT": {
        "US_AI_POWER_NUCLEAR_GRID": 1.35,  # Data-center gensets
        "US_MACRO_GROWTH_LABOR": 1.40,
        "US_TARIFF_301_232_MARGINS": 1.15,  # 232 50% steel/aluminum
        "GLOBAL_ENERGY_OPEC_WTI": -0.35,   # Mining/oilfield equipment hedge
    },
    "WMB": {
        "US_AI_POWER_NUCLEAR_GRID": 1.50,  # Transco data-center gas corridor
        "GLOBAL_ENERGY_OPEC_WTI": -0.50,   # Fee-based take-or-pay, NOT crude beta
        "US_FED_REAL_RATE_PATH": 1.10,     # 25.5x PE AI premium
        "US_TARIFF_301_232_MARGINS": 0.05,
    },
    "CCJ": {
        "US_AI_POWER_NUCLEAR_GRID": 1.70,  # Western uranium + Westinghouse
        "US_FED_REAL_RATE_PATH": 1.45,     # Fwd 39x PE
        "GLOBAL_ENERGY_OPEC_WTI": -0.25,   # Uranium, not crude oil
        "US_TARIFF_301_232_MARGINS": 0.35,
    },

    # ==================== ARCHETYPE F: FINANCIALS SUB-SECTOR SPLIT (11) ====================
    "JPM": {
        "US_CURVE_TERM_PREMIUM": -0.95,    # Steepening + eSLR deregulation tailwind
        "US_FED_REAL_RATE_PATH": 0.20,
        "US_HY_CCC_PRIVATE_CREDIT": 1.25,
        "US_MACRO_GROWTH_LABOR": 1.20,
        "US_HOUSING_CRE_CREDIT": 0.85,
    },
    "GS": {
        "US_CURVE_TERM_PREMIUM": -0.85,
        "US_FED_REAL_RATE_PATH": 0.25,
        "US_HY_CCC_PRIVATE_CREDIT": 1.40,  # IB / private-credit contagion
        "US_VOL_GAMMA_STRUCTURE": -0.35,   # Trading desk benefits from vol spikes
        "US_MACRO_GROWTH_LABOR": 1.15,
    },
    "SCHW": {
        "US_CURVE_TERM_PREMIUM": -0.95,
        "US_FED_REAL_RATE_PATH": -0.35,    # Benefits from >4% short rates on cash sweep NIM!
        "US_HY_CCC_PRIVATE_CREDIT": 0.85,
        "US_NET_LIQUIDITY_PLUMBING": 0.90,
    },
    "BX": {
        "US_HY_CCC_PRIVATE_CREDIT": 2.20,  # 12/02 BCRED 5% redemption gate — epicenter!
        "US_HOUSING_CRE_CREDIT": 1.40,
        "US_FED_REAL_RATE_PATH": 1.25,
        "US_CURVE_TERM_PREMIUM": 0.70,
        "US_NET_LIQUIDITY_PLUMBING": 1.35,
    },
    "BLK": {
        "US_HY_CCC_PRIVATE_CREDIT": 1.05,  # GIP/HPS + IBIT outflows
        "US_FED_REAL_RATE_PATH": 0.90,
        "US_CURVE_TERM_PREMIUM": 0.35,
        "US_MACRO_GROWTH_LABOR": 1.05,
        "GLOBAL_CRYPTO_LIQ_THERMO": 0.35,
    },
    "CB": {
        "US_TARIFF_301_232_MARGINS": 0.05,
        "US_INFLATION_STICKINESS": -0.35,  # P&C pricing power + short-bill float yield
        "US_FED_REAL_RATE_PATH": -0.25,
        "US_CURVE_TERM_PREMIUM": -0.45,
        "US_HY_CCC_PRIVATE_CREDIT": 0.35,
        "US_NET_LIQUIDITY_PLUMBING": 0.35,
        "US_HOUSING_CRE_CREDIT": 0.25,
        "US_VOL_GAMMA_STRUCTURE": 0.35,
        "GLOBAL_BOJ_CARRY_TIC_SELL": 0.30,
    },
    "BRK.B": {
        "US_TARIFF_301_232_MARGINS": 0.05,
        "US_INFLATION_STICKINESS": -0.35,
        "US_FED_REAL_RATE_PATH": -0.35,    # Massive T-bill cash pile gains on hike!
        "US_CURVE_TERM_PREMIUM": -0.35,
        "US_HY_CCC_PRIVATE_CREDIT": 0.25,
        "US_NET_LIQUIDITY_PLUMBING": 0.20,
        "US_HOUSING_CRE_CREDIT": 0.20,
        "US_FISCAL_AUCTION_SHUTDOWN": 0.20,
        "US_VOL_GAMMA_STRUCTURE": 0.20,
        "GLOBAL_BOJ_CARRY_TIC_SELL": 0.25,
    },
    "CME": {
        "US_VOL_GAMMA_STRUCTURE": -1.25,   # Counter-cyclical vol & rate-futures hedge!
        "US_CURVE_TERM_PREMIUM": -0.85,
        "US_FED_REAL_RATE_PATH": -0.45,    # Thrives on FOMC/UST rate vol
        "US_HY_CCC_PRIVATE_CREDIT": 0.15,
        "US_NET_LIQUIDITY_PLUMBING": 0.20,
        "US_HOUSING_CRE_CREDIT": 0.10,
        "GLOBAL_BOJ_CARRY_TIC_SELL": -0.25,
        "GLOBAL_ENERGY_OPEC_WTI": -0.35,
    },
    "SPGI": {
        "US_HY_CCC_PRIVATE_CREDIT": 1.35,  # Bond issuance freezes at 5% US10Y
        "US_FED_REAL_RATE_PATH": 1.15,
        "US_CURVE_TERM_PREMIUM": 0.65,
        "US_TARIFF_301_232_MARGINS": 0.10,
    },
    "V": {
        "US_MACRO_GROWTH_LABOR": 1.15,
        "GLOBAL_USD_DXY_FX_DRAG": 1.00,
        "US_TECH_EXPORT_ANTITRUST": 1.35,  # NY Judge Cogan merchant swipe-fee antitrust
        "US_CURVE_TERM_PREMIUM": 0.25,
        "US_HY_CCC_PRIVATE_CREDIT": 0.45,
    },
    "COIN": {
        # Override Financial curve betas -> pure crypto exchange & hyper-duration beta!
        "GLOBAL_CRYPTO_LIQ_THERMO": 2.40,
        "US_FED_REAL_RATE_PATH": 1.60,     # Fwd 64-71x
        "US_NET_LIQUIDITY_PLUMBING": 1.50,
        "US_VOL_GAMMA_STRUCTURE": 1.40,
        "US_CURVE_TERM_PREMIUM": 0.30,
        "US_HY_CCC_PRIVATE_CREDIT": 1.15,
    },

    # ==================== ARCHETYPE G: ENERGY, DEFENSE, RAIL, WASTE & GAS (11) ====================
    "XOM": {
        "GLOBAL_ENERGY_OPEC_WTI": -1.90,
        "US_INFLATION_STICKINESS": -1.00,
        "US_FED_REAL_RATE_PATH": 0.15,
        "US_NET_LIQUIDITY_PLUMBING": 0.30,
        "US_VOL_GAMMA_STRUCTURE": 0.35,
        "GLOBAL_BOJ_CARRY_TIC_SELL": 0.30,
        "US_DEFENSE_GEOPOL_BUDGET": 0.55,
    },
    "CVX": {
        "GLOBAL_ENERGY_OPEC_WTI": -1.85,
        "US_INFLATION_STICKINESS": -1.00,
        "US_FED_REAL_RATE_PATH": 0.15,
        "US_NET_LIQUIDITY_PLUMBING": 0.30,
        "US_VOL_GAMMA_STRUCTURE": 0.35,
        "GLOBAL_BOJ_CARRY_TIC_SELL": 0.30,
        "US_DEFENSE_GEOPOL_BUDGET": 0.50,
    },
    "SLB": {
        "GLOBAL_ENERGY_OPEC_WTI": -1.65,
        "US_INFLATION_STICKINESS": -0.80,
        "GLOBAL_USD_DXY_FX_DRAG": 1.10,    # 80% ex-NA offshore/Middle East NOC capex
    },
    "LNG": {
        "GLOBAL_ENERGY_OPEC_WTI": -0.90,   # 20y take-or-pay + EU TTF arb
        "US_TARIFF_301_232_MARGINS": -0.40,  # US LNG export deal beneficiary
        "US_INFLATION_STICKINESS": -0.55,
        "US_FED_REAL_RATE_PATH": 0.50,
    },
    "LMT": {
        "US_DEFENSE_GEOPOL_BUDGET": 1.85,
        "US_FISCAL_AUCTION_SHUTDOWN": 0.85,
        "GLOBAL_ENERGY_OPEC_WTI": -0.35,   # Middle East hedge
        "US_TARIFF_301_232_MARGINS": 0.20,
    },
    "RTX": {
        "US_DEFENSE_GEOPOL_BUDGET": 1.65,
        "US_FISCAL_AUCTION_SHUTDOWN": 0.85,
        "GLOBAL_ENERGY_OPEC_WTI": -0.35,
        "US_TARIFF_301_232_MARGINS": 0.45,
    },
    "GE": {
        "US_DEFENSE_GEOPOL_BUDGET": 0.90,
        "US_MACRO_GROWTH_LABOR": 1.15,     # Commercial jet aftermarket
        "US_TARIFF_301_232_MARGINS": 0.85,  # 232 specialty alloy
        "US_FED_REAL_RATE_PATH": 1.15,     # Fwd 30x
    },
    "RKLB": {
        "US_FED_REAL_RATE_PATH": 2.10,     # Fwd >750x hyper-duration loss-maker
        "US_DEFENSE_GEOPOL_BUDGET": 1.10,
        "US_HY_CCC_PRIVATE_CREDIT": 1.35,
        "GLOBAL_CRYPTO_LIQ_THERMO": 0.45,
        "US_VOL_GAMMA_STRUCTURE": 1.50,
    },
    "UNP": {
        "US_MACRO_GROWTH_LABOR": 1.25,
        "US_TECH_EXPORT_ANTITRUST": 1.55,  # $85B NSC merger STB opposition
        "US_TARIFF_301_232_MARGINS": 0.95,  # West Coast port freight
    },
    "WM": {
        "US_TARIFF_301_232_MARGINS": 0.00,
        "GLOBAL_USD_DXY_FX_DRAG": 0.00,
        "US_INFLATION_STICKINESS": -0.45,  # CPI-linked landfill monopoly
        "US_FED_REAL_RATE_PATH": 1.10,     # 27x pricey
    },
    "LIN": {
        "US_TARIFF_301_232_MARGINS": 0.10,  # Local on-site gas
        "US_INFLATION_STICKINESS": -0.40,  # Pass-through clauses
        "GLOBAL_USD_DXY_FX_DRAG": 1.25,    # EU industrial drag + strong USD
        "US_FED_REAL_RATE_PATH": 0.95,
    },

    # ==================== ARCHETYPE H: GOLD & COPPER MINERS (2 — HARD GOLD MUTEX!) ====================
    "NEM": {
        "GLOBAL_GOLD_COPPER_MUTEX": 1.00,  # Compliance trade lock only (zero FV hit!)
        "US_FED_REAL_RATE_PATH": 1.25,     # Real rate DFII10 gold beta
        "GLOBAL_USD_DXY_FX_DRAG": 0.85,
        "US_INFLATION_STICKINESS": -0.60,
        "US_TARIFF_301_232_MARGINS": 0.15,
    },
    "FCX": {
        "GLOBAL_GOLD_COPPER_MUTEX": 1.00,  # Grasberg byproduct gold -> compliance lock (zero FV hit!)
        "US_TARIFF_301_232_MARGINS": 1.25,  # 232 50% copper tariff distortion
        "US_MACRO_GROWTH_LABOR": 1.35,
        "US_FED_REAL_RATE_PATH": 0.95,
        "GLOBAL_USD_DXY_FX_DRAG": 1.15,
    },

    # ==================== ARCHETYPE I: HEALTH CARE SUB-SECTOR SPLIT (9) ====================
    "LLY": {
        "US_HEALTHCARE_CMS_FDA": 0.35,     # Spared in CMS Round 3
        "US_FED_REAL_RATE_PATH": 1.25,
        "US_TARIFF_301_232_MARGINS": 0.05,  # US mfg zero-tariff
    },
    "NVO": {
        "US_HEALTHCARE_CMS_FDA": 1.55,     # Jan 1 2027 US price reset + Round 2
        "GLOBAL_USD_DXY_FX_DRAG": 1.10,
        "US_TARIFF_301_232_MARGINS": 0.45,
    },
    "ABBV": {
        "US_HEALTHCARE_CMS_FDA": 0.25,     # Oct-29 court Botox exemption victory
        "US_FED_REAL_RATE_PATH": 0.65,
    },
    "JNJ": {
        "US_HEALTHCARE_CMS_FDA": 0.55,     # Mild Round 3 + talc overhang
        "US_FED_REAL_RATE_PATH": 0.70,
        "GLOBAL_USD_DXY_FX_DRAG": 0.85,
    },
    "VRTX": {
        "US_HEALTHCARE_CMS_FDA": 0.45,     # Orphan CF monopoly + FDA binary catalysts
        "US_FED_REAL_RATE_PATH": 0.95,
    },
    "ABT": {
        "US_HEALTHCARE_CMS_FDA": 0.15,     # MedTech exempt from CMS drug pricing
        "US_FED_REAL_RATE_PATH": 0.65,
        "US_TARIFF_301_232_MARGINS": 0.55,
    },
    "ISRG": {
        "US_HEALTHCARE_CMS_FDA": 0.15,
        "US_FED_REAL_RATE_PATH": 1.50,     # 48-54x PE + hospital CapEx rate sensitivity
        "US_CURVE_TERM_PREMIUM": 1.05,
    },
    "TMO": {
        "US_HEALTHCARE_CMS_FDA": 0.15,
        "US_FED_REAL_RATE_PATH": 1.05,     # Biotech funding / NIH budget
        "US_TARIFF_301_232_MARGINS": 0.80,
    },
    "UNH": {
        "US_HEALTHCARE_CMS_FDA": 1.85,     # MA rate audits, MCR, DOJ/Optum probe
        "US_TECH_EXPORT_ANTITRUST": 1.15,  # DOJ antitrust probe
        "US_FED_REAL_RATE_PATH": 0.45,
        "GLOBAL_USD_DXY_FX_DRAG": 0.05,
    },

    # ==================== ARCHETYPE J: CONSUMER, TRAVEL, TELECOM, MEDIA & REITS (11) ====================
    "COST": {
        "US_FED_REAL_RATE_PATH": 1.55,     # Pseudo-defensive 43-48x PE trap!
        "US_CURVE_TERM_PREMIUM": 1.15,
        "US_TARIFF_301_232_MARGINS": 1.45,  # Import retail margins
        "US_INFLATION_STICKINESS": 0.90,
    },
    "WMT": {
        "US_FED_REAL_RATE_PATH": 1.55,     # Pseudo-defensive 48.8x PE trap!
        "US_CURVE_TERM_PREMIUM": 1.15,
        "US_TARIFF_301_232_MARGINS": 1.45,
        "US_INFLATION_STICKINESS": 0.90,
    },
    "PM": {
        "US_TARIFF_301_232_MARGINS": 0.25,
        "GLOBAL_USD_DXY_FX_DRAG": 1.45,    # Heavy ex-US IQOS FX drag
        "US_FED_REAL_RATE_PATH": 0.65,
        "US_INFLATION_STICKINESS": -0.20,
    },
    "HD": {
        "US_HOUSING_CRE_CREDIT": 1.90,     # 30Y mortgage lock-in
        "US_TARIFF_301_232_MARGINS": 0.90,  # 232 lumber/building materials
        "US_FED_REAL_RATE_PATH": 1.10,
    },
    "MCD": {
        "US_TARIFF_301_232_MARGINS": 0.15,  # Domestic franchise royalty/rent
        "US_INFLATION_STICKINESS": 0.85,   # Low-income traffic + beef/wage costs
        "GLOBAL_USD_DXY_FX_DRAG": 1.05,
        "US_FED_REAL_RATE_PATH": 0.70,
    },
    "BKNG": {
        "US_TECH_EXPORT_ANTITRUST": 1.55,  # $1B Q3 FTC charge
        "US_MACRO_GROWTH_LABOR": 1.15,
        "GLOBAL_USD_DXY_FX_DRAG": 1.15,    # EU hotel skew
        "US_TARIFF_301_232_MARGINS": 0.10,
    },
    "TSLA": {
        "US_FED_REAL_RATE_PATH": 2.00,     # ~190x Fwd PE Robotaxi/Optimus option
        "US_TARIFF_301_232_MARGINS": 1.35,  # Battery supply chain + EV credit repeal
        "US_AI_CAPEX_COWOS_CYCLE": 1.10,
        "US_BREADTH_CONCENTRATION": 1.45,
    },
    "NFLX": {
        "US_TARIFF_301_232_MARGINS": 0.00,
        "US_MACRO_GROWTH_LABOR": 0.55,
        "US_FED_REAL_RATE_PATH": 0.75,
        "US_TECH_EXPORT_ANTITRUST": 0.20,
    },
    "TMUS": {
        "US_TARIFF_301_232_MARGINS": 0.00,
        "GLOBAL_USD_DXY_FX_DRAG": 0.00,
        "US_FED_REAL_RATE_PATH": 0.60,     # 11.8x Fwd +360bp ERP shield
        "US_TECH_EXPORT_ANTITRUST": 0.20,
    },
    "EQIX": {
        "US_FED_REAL_RATE_PATH": 1.65,     # ~24x AFFO vs 4.94% UST
        "US_CURVE_TERM_PREMIUM": 1.50,
        "US_AI_CAPEX_COWOS_CYCLE": 1.15,
        "US_AI_POWER_NUCLEAR_GRID": 1.00,
        "US_TARIFF_301_232_MARGINS": 0.20,
    },
    "PLD": {
        "US_FED_REAL_RATE_PATH": 1.55,
        "US_CURVE_TERM_PREMIUM": 1.40,
        "US_TARIFF_301_232_MARGINS": 1.30,  # Port container throughput
        "US_AI_POWER_NUCLEAR_GRID": 0.85,  # Multi-GW data center land conversion
    },
}


def time_decay(age_days: float, half_life_days: float) -> float:
    """Strictly causal exponential decay weight in (0, 1]. Pre-event ramp covers 28d upcoming window."""
    if half_life_days <= 0:
        return 1.0
    if age_days >= 0:
        return math.pow(0.5, age_days / half_life_days)
    days_until = -age_days
    if days_until > 28.0:
        return 0.0
    return 0.65 * math.exp(-days_until / 10.0)


def saturate_intensity(raw_sum: float, cap: float) -> float:
    """Smooth anti-double-counting saturation: cap * tanh(raw_sum / cap)."""
    if cap <= 0:
        return 0.0
    return cap * math.tanh(raw_sum / cap)


def get_us_stock_node_beta(ticker: str, sector_zh: str, node_id: str) -> float:
    """Resolve effective beta of a US stock to a factor node (override > GICS L1 sector)."""
    overrides = US_STOCK_EXPOSURE_OVERRIDES.get(ticker)
    if overrides and node_id in overrides:
        return float(overrides[node_id])
    node = US_FACTOR_NODES.get(node_id)
    if not node:
        return 0.0
    return float(node.sector_betas.get(sector_zh, 0.0))


def get_us_stock_betas(ticker: str, sector_zh: str) -> dict[str, float]:
    """Return full 24-node beta dictionary for a US stock."""
    return {nid: get_us_stock_node_beta(ticker, sector_zh, nid) for nid in US_FACTOR_NODES}


def get_us_etf_betas(code: str) -> dict[str, float]:
    """Return exact 24-node beta dictionary for any of the 61 US / UCITS / QDII / HKEX ETFs."""
    prof = US_ETF_PROFILES.get(code)
    if not prof:
        return {nid: float(node.index_betas.get("SPX", 0.0)) for nid, node in US_FACTOR_NODES.items()}

    arch = str(prof.get("archetype") or "")
    betas: dict[str, float] = {}

    if arch in ("cash_mmf", "fi_short", "fi_tips", "fi_agg", "fi_hy", "fi_long", "gold_physical", "gold_miner"):
        tag = f"archetype:{arch}"
        for nid, node in US_FACTOR_NODES.items():
            if tag in node.etf_tag_betas:
                betas[nid] = float(node.etf_tag_betas[tag])
        if arch == "gold_miner":
            betas["GLOBAL_USD_DXY_FX_DRAG"] = 0.90
            betas["US_INFLATION_STICKINESS"] = -0.55
            betas["US_VOL_GAMMA_STRUCTURE"] = 0.85
        return betas

    if arch in ("sector_spdr", "reit_spdr"):
        sec_zh = str(prof.get("sector_zh") or "")
        for nid, node in US_FACTOR_NODES.items():
            b = float(node.sector_betas.get(sec_zh, 0.0))
            if abs(b) > 1e-9:
                betas[nid] = b
        if prof.get("pseudo_defensive"):
            # XLP carries WMT/COST pseudo-defensive rate duration uplift
            betas["US_FED_REAL_RATE_PATH"] = max(betas.get("US_FED_REAL_RATE_PATH", 0.0), 1.25)
        return betas

    _US_DOMESTIC_ONLY_NODES = frozenset(
        {
            "US_HOUSING_CRE_CREDIT",
            "US_FISCAL_AUCTION_SHUTDOWN",
            "US_BUYBACK_FLOW_WINDOW",
            "US_BREADTH_CONCENTRATION",
            "US_HEALTHCARE_CMS_FDA",
        }
    )
    non_us_w = float(prof.get("non_us_weight") or 0.0)
    underlying = str(prof.get("underlying") or "SPX")
    for nid, node in US_FACTOR_NODES.items():
        b = float(node.index_betas.get(underlying, 0.0))
        if prof.get("iwm_blend"):
            w = float(prof["iwm_blend"])
            b = (1.0 - w) * b + w * float(node.index_betas.get("IWM", 0.0))
        if prof.get("spx_blend"):
            w = float(prof["spx_blend"])
            b = (1.0 - w) * b + w * float(node.index_betas.get("SPX", 0.0))
        if prof.get("rsp_blend"):
            w = float(prof["rsp_blend"])
            b = (1.0 - w) * b + w * float(node.index_betas.get("RSP", 0.0))
        if prof.get("ndx_blend"):
            w = float(prof["ndx_blend"])
            b = (1.0 - w) * b + w * float(node.index_betas.get("NDX", 0.0))
        if prof.get("sox_blend"):
            w = float(prof["sox_blend"])
            b = (1.0 - w) * b + w * float(node.index_betas.get("SOX", 0.0))
        if prof.get("sector_zh"):
            sec_b = float(node.sector_betas.get(str(prof["sector_zh"]), b))
            b = 0.65 * sec_b + 0.35 * b
        if prof.get("top_conc_mult"):
            if nid in ("US_AI_CAPEX_COWOS_CYCLE", "US_TECH_EXPORT_ANTITRUST", "US_BREADTH_CONCENTRATION"):
                b *= float(prof["top_conc_mult"])
        tag = f"archetype:{arch}"
        if tag in node.etf_tag_betas:
            b = float(node.etf_tag_betas[tag])
        # M2: Dampen purely US-domestic nodes by (1 - non_us_weight) for non-US / global ETFs!
        if non_us_w > 0.0 and nid in _US_DOMESTIC_ONLY_NODES:
            b *= max(0.0, 1.0 - non_us_w)
        if abs(b) > 1e-9:
            betas[nid] = round(b, 4)

    # Align RSP and XDEW identically to idx_SPXEW (RSP) breadth beta (-0.70); SCHD/VTV/VIG keep -0.65
    if arch == "equal_weight_value":
        if code == "RSP":
            betas["US_BREADTH_CONCENTRATION"] = float(US_FACTOR_NODES["US_BREADTH_CONCENTRATION"].index_betas["RSP"])
        else:
            betas["US_BREADTH_CONCENTRATION"] = -0.65
        if code == "SCHD":
            betas["US_FED_REAL_RATE_PATH"] = 0.70
            betas["US_AI_CAPEX_COWOS_CYCLE"] = 0.15

    return betas


def propagate_us_node_impulses(
    node_intensities: dict[str, float],
    target_betas: dict[str, float],
    *,
    vol_only_intensities: dict[str, float] | None = None,
    direct_shocks: list[dict[str, Any]] | None = None,
    erp_duration_mult: float = 0.55,
    max_val_pct: float = 20.0,
    max_haircut_pct: float = 15.0,
    max_erp_bp: float = 130.0,
    max_drift_5d_pct: float = 5.0,
    max_drift_20d_pct: float = 9.5,
) -> dict[str, Any]:
    """Propagate saturated US causal node intensities + vol-only upcoming events + direct shocks.

    Non-negotiable invariants guaranteed by construction:
      1. `tanh` saturation per node (`cap * tanh(raw / cap)`).
      2. L2 quadrature vol expansion (`vol_mult = max(0.75, sqrt(1 + sum(dv^2)) - damp)`),
         strictly monotonic and NEVER flatly saturating at a hard upper ceiling!
      3. `vol_only=True` upcoming scheduled events widen risk cones with ZERO directional/valuation shift.
      4. Crisis ERP guard: stress nodes with intensity > 0 and negative beta never grant phantom ERP drops.
      5. Exact monotonic 3-leg additive valuation bridge:
           `liquidity_val_adj_pct + news_spillover_val_adj_pct - haircut_adj_pct == total_val_adj_pct`
         within `<= 0.02pp`, with saturated `eff_val_pct` attached to every driver!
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

    def _accum_vol(node: USFactorNode, intensity: float, beta: float, *, vol_only: bool = False) -> float:
        mag = abs(intensity * beta)
        if vol_only:
            dv_vol = mag * abs(node.unit_vol_mult)
            nonlocal pos_vol_sq
            pos_vol_sq += dv_vol * dv_vol
            return dv_vol
        nonlocal neg_vol_sum
        if node.unit_vol_mult < 0:
            if intensity * beta > 0:
                comp = mag * abs(node.unit_vol_mult)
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

    for node_id, raw_intensity in node_intensities.items():
        node = US_FACTOR_NODES.get(node_id)
        if not node or abs(raw_intensity) < 1e-6:
            continue
        beta = float(target_betas.get(node_id, 0.0))
        if abs(beta) < 1e-6:
            continue

        intensity = saturate_intensity(raw_intensity, node.saturation_cap)
        signed = intensity * beta
        dv = signed * node.unit_val_pct
        raw_de = signed * node.unit_erp_bp
        # Crisis ERP guard: stress nodes with negative beta (hedge/beneficiary) do NOT get phantom ERP drops
        if node.is_stress_node and intensity > 0 and beta < 0 and raw_de < 0:
            de = 0.0
        else:
            de = raw_de
        d5 = signed * node.unit_drift_5d_pct
        d20 = signed * node.unit_drift_20d_pct
        dvol = _accum_vol(node, intensity, beta, vol_only=False)
        raw_dskew = signed * node.unit_tail_skew
        if node.is_stress_node and intensity > 0 and beta < 0 and raw_dskew > 0:
            dskew = min(0.08, raw_dskew * 0.35)
        else:
            dskew = raw_dskew

        val_pct += dv
        erp_bp += de
        drift_5d += d5
        drift_20d += d20
        tail_skew += dskew
        eff_val = dv - (de / 10.0) * erp_duration_mult
        if node_id in US_LIQUIDITY_RATE_NODES:
            raw_liq_val += eff_val
        else:
            raw_news_val += eff_val
        _add_ring(node.ring, dv, de, d5, d20)

        contributions.append(
            {
                "node_id": node_id,
                "ring": node.ring,
                "ring_short_zh": US_RINGS[node.ring]["short_zh"],
                "name_zh": node.name_zh,
                "intensity": round(intensity, 3),
                "beta": round(beta, 3),
                "val_pct": round(dv, 2),
                "erp_bp": round(de, 1),
                "drift_5d_pct": round(d5, 2),
                "drift_20d_pct": round(d20, 2),
                "vol_mult_delta": round(dvol, 3),
                "tail_skew": round(dskew, 3),
                "vol_only": False,
            }
        )

    for node_id, raw_v in (vol_only_intensities or {}).items():
        node = US_FACTOR_NODES.get(node_id)
        if not node or abs(raw_v) < 1e-6:
            continue
        beta = float(target_betas.get(node_id, 0.0))
        if abs(beta) < 1e-6:
            continue
        sat_v = saturate_intensity(abs(raw_v), node.saturation_cap)
        dvol = _accum_vol(node, sat_v, beta, vol_only=True)
        if dvol >= 0.015:
            contributions.append(
                {
                    "node_id": node_id,
                    "ring": node.ring,
                    "ring_short_zh": US_RINGS[node.ring]["short_zh"],
                    "name_zh": f"{node.name_zh}（前瞻事件波动）",
                    "intensity": round(sat_v, 3),
                    "beta": round(beta, 3),
                    "val_pct": 0.0,
                    "erp_bp": 0.0,
                    "drift_5d_pct": 0.0,
                    "drift_20d_pct": 0.0,
                    "vol_mult_delta": round(dvol, 3),
                    "tail_skew": 0.0,
                    "vol_only": True,
                }
            )

    grouped_direct: dict[str, dict[str, Any]] = {}
    for ds in direct_shocks or []:
        node_id = str(ds.get("node_id") or "")
        if node_id not in US_FACTOR_NODES:
            continue
        raw_i = float(ds.get("intensity") or 0.0)
        dh = max(0.0, float(ds.get("haircut_pct") or 0.0))
        d_val_extra = float(ds.get("direct_val_pct") or 0.0)
        is_vo = bool(ds.get("vol_only"))
        if abs(raw_i) < 1e-6 and dh <= 0 and abs(d_val_extra) < 1e-6:
            continue
        grp_key = f"{node_id}:vo" if is_vo else node_id
        grp = grouped_direct.setdefault(
            grp_key,
            {
                "node_id": node_id,
                "vol_only": is_vo,
                "raw_i": 0.0,
                "haircut_pct": 0.0,
                "direct_val_pct": 0.0,
                "labels": [],
                "reasons": [],
            },
        )
        if node_id == "US_MICRO_FILING_QDII_FRIC":
            # H2: Deduplicate overlapping same-node QDII halt/IOPV shocks via max magnitude (never double-sum!)
            if abs(raw_i) > abs(grp["raw_i"]):
                grp["raw_i"] = raw_i
        else:
            grp["raw_i"] += raw_i
        grp["haircut_pct"] = max(grp["haircut_pct"], dh)
        grp["direct_val_pct"] += d_val_extra
        lbl = str(ds.get("label_zh") or "").strip()
        rsn = str(ds.get("reason_zh") or "").strip()
        if lbl and lbl not in grp["labels"]:
            grp["labels"].append(lbl)
        if rsn and rsn not in grp["reasons"]:
            grp["reasons"].append(rsn)

    for grp in grouped_direct.values():
        node_id = grp["node_id"]
        node = US_FACTOR_NODES[node_id]
        intensity = saturate_intensity(grp["raw_i"], node.saturation_cap)
        if grp["vol_only"]:
            dvol = _accum_vol(node, abs(intensity), 1.0, vol_only=True)
            contributions.append(
                {
                    "node_id": node_id,
                    "ring": node.ring,
                    "ring_short_zh": US_RINGS[node.ring]["short_zh"],
                    "name_zh": " / ".join(grp["labels"][:2]) or f"{node.name_zh}（个股前瞻事件）",
                    "reason_zh": "；".join(grp["reasons"][:2]),
                    "intensity": round(abs(intensity), 3),
                    "beta": 1.0,
                    "val_pct": 0.0,
                    "erp_bp": 0.0,
                    "drift_5d_pct": 0.0,
                    "drift_20d_pct": 0.0,
                    "vol_mult_delta": round(dvol, 3),
                    "tail_skew": 0.0,
                    "haircut_pct": 0.0,
                    "vol_only": True,
                }
            )
            continue

        dv = intensity * node.unit_val_pct + float(grp["direct_val_pct"])
        de = intensity * node.unit_erp_bp
        d5 = intensity * node.unit_drift_5d_pct
        d20 = intensity * node.unit_drift_20d_pct
        dvol = _accum_vol(node, intensity, 1.0, vol_only=False)
        dskew = intensity * node.unit_tail_skew
        dh = float(grp["haircut_pct"])

        val_pct += dv
        erp_bp += de
        drift_5d += d5
        drift_20d += d20
        tail_skew += dskew
        haircut_pct += dh
        eff_val = dv - (de / 10.0) * erp_duration_mult
        if node_id in US_LIQUIDITY_RATE_NODES:
            raw_liq_val += eff_val
        else:
            raw_news_val += eff_val
        _add_ring(node.ring, dv, de, d5, d20)

        contributions.append(
            {
                "node_id": node_id,
                "ring": node.ring,
                "ring_short_zh": US_RINGS[node.ring]["short_zh"],
                "name_zh": " / ".join(grp["labels"][:2]) or node.name_zh,
                "reason_zh": "；".join(grp["reasons"][:2]),
                "intensity": round(intensity, 3),
                "beta": 1.0,
                "val_pct": round(dv, 2),
                "erp_bp": round(de, 1),
                "drift_5d_pct": round(d5, 2),
                "drift_20d_pct": round(d20, 2),
                "vol_mult_delta": round(dvol, 3),
                "tail_skew": round(dskew, 3),
                "haircut_pct": round(dh, 2),
                "vol_only": False,
            }
        )

    erp_val_equiv_pct = -(erp_bp / 10.0) * erp_duration_mult
    macro_val_raw = val_pct + erp_val_equiv_pct
    macro_val_sat = saturate_intensity(macro_val_raw, max_val_pct)
    # Exact monotonic saturation scale sat_ratio = tanh(u)/u in (0, 1] on macro legs;
    # micro haircuts (QDII excess IOPV premium / exchange halts / SEC filing haircuts) stay un-drowned!
    sat_ratio = 1.0 if abs(macro_val_raw) < 1e-9 else (macro_val_sat / macro_val_raw)
    liq_val_adj_pct = raw_liq_val * sat_ratio
    news_val_adj_pct = raw_news_val * sat_ratio
    haircut_adj_pct = min(max_haircut_pct, haircut_pct)
    hc_ratio = 1.0 if haircut_pct <= 1e-9 else (haircut_adj_pct / haircut_pct)
    total_val_adj_pct = macro_val_sat - haircut_adj_pct

    erp_bp_clamped = saturate_intensity(erp_bp, max_erp_bp)
    drift_5d_clamped = saturate_intensity(drift_5d, max_drift_5d_pct)
    drift_20d_clamped = saturate_intensity(drift_20d, max_drift_20d_pct)

    # Non-saturating L2 quadrature vol expansion: sqrt(1 + sum(dv^2)) minus bounded vol damping
    vol_multiplier = max(0.75, math.sqrt(1.0 + pos_vol_sq) - min(0.20, neg_vol_sum))
    tail_skew_clamped = max(-0.48, min(0.35, tail_skew))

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
            raw_macro_eff = (
                float(c.get("val_pct") or 0.0)
                - (float(c.get("erp_bp") or 0.0) / 10.0) * erp_duration_mult
            )
            hc_eff = float(c.get("haircut_pct") or 0.0) * hc_ratio
            c["eff_val_pct"] = round(raw_macro_eff * sat_ratio - hc_eff, 2)
        c["is_direct_shock"] = "reason_zh" in c

    # L1: Pin active direct haircut drivers (QDII premium/halt, SEC 8-K/6-K/144) inside top_drivers[:4]!
    pinned_hc = [c for c in contributions if c.get("is_direct_shock") and float(c.get("haircut_pct") or 0.0) > 0.0]
    others = [c for c in contributions if c not in pinned_hc]
    top_drivers = (pinned_hc[:2] + others)[:8]

    return {
        "total_val_adj_pct": round(total_val_adj_pct, 2),
        "liquidity_val_adj_pct": round(liq_val_adj_pct, 2),
        "news_spillover_val_adj_pct": round(news_val_adj_pct, 2),
        "haircut_adj_pct": round(haircut_adj_pct, 2),
        "cashflow_val_pct": round(val_pct, 2),
        "erp_shift_bp": round(erp_bp_clamped, 1),
        "haircut_pct": round(haircut_pct, 2),
        "sat_ratio": round(sat_ratio, 4),
        "drift_5d_pct": round(drift_5d_clamped, 2),
        "drift_20d_pct": round(drift_20d_clamped, 2),
        "vol_multiplier": round(vol_multiplier, 3),
        "tail_skew": round(tail_skew_clamped, 3),
        "by_ring": {
            k: {mk: round(mv, 2) for mk, mv in v.items()}
            for k, v in by_ring.items()
        },
        "top_drivers": top_drivers,
        "driver_count": len(contributions),
    }

"""Six-Ring Open-World Global-to-A-Share Causal Factor Graph (zero third-party dependencies).

52 orthogonal, auditable, bounded causal factor nodes spanning 6 concentric rings:
  Ring 1: Non-US Regional & Global Spillovers (Korea stabilization/EM substitution, Korea
          policy contagion, Korea industry competition, Korea trade bellwether, Taiwan
          monthly tech/CoWoS, Strait geopolitics, Japan BOJ/JGB/carry, Japan export controls,
          Weak JPY tourism/competition, EU/UK central banks, EU tariffs/CBAM, EU energy/grid,
          Resource-country supply shocks, Global shipping chokepoints, India EM flow rotation,
          Mexico/Vietnam transshipment rules, Middle East SWF/orders)
  Ring 2: US Macro Rates (nominal & DFII10), Dollar/HKD Offshore Liquidity (SOFR-EFFR, SRF,
          TGA, MOVE, HKMA, USDHKD peg), US Private Credit & HY/AI-Debt Stress (HY/CCC OAS,
          CoreWeave CDS, BCRED), US Tech AI Capex, US Trade Tariffs, US Tech Export Controls
          (BIS/Part 851/ASML/Nvidia), US Biosecure/Pharma Sanctions
  Ring 3: China Domestic Interbank Liquidity (OMO/DR001/GC001/AAA credit spread), China Long
          Rate Curve & NIM/Broker/Insurer Divergence, Broad Credit M1-M2/TSF, Fiscal & LGFV
          Debt Swap, Macro PMI/Industrial Profit/PPI, Property Stabilization, RMB & CFETS
          Counter-Cyclical Fixing
  Ring 4: China Capital-Market Microstructure (National Team Put, Insurer IFRS9 FVOCI
          Dividend Bid, Public-Fund Benchmark Anchoring, Margin/Leverage Policy, Quant &
          Snowball Micro-Cap Stress, A-Share Index Rebalance/Supply, Southbound & AH Parity)
  Ring 5: Sector Meso-Fundamentals (Anti-Involution Supply Pacts, Healthcare VBP/Commercial
          Insurance, Consumer Trade-In Subsidy, Grid/Nuclear/Rare-Earth/Defense Capex,
          Hydro Water Inflow, Extreme Weather Power Load, Hog Biological Cycle, Sector
          Trading Crowding)
  Ring 6: Company Disclosures/PEAD/Dividends/Capacity-NDA-Orders/Governance Haircut,
          ETF IOPV Premium/Halt, Convertible Bond Credit/Call, Gold Red-Light Compliance Mutex

Mathematical Guarantees:
  - Anti-double-counting smooth `tanh` saturation per node (aggregated before saturation).
  - Quadrature (L2) volatility expansion (`vol_up = sqrt(sum(v^2))`) with stress-sign awareness.
  - Strictly decoupled systemic ERP/tail vs negative-beta beneficiaries during crises.
  - `vol_only` flag for upcoming un-released scheduled events (widens cone without hallucinating direction).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

RINGS: dict[str, dict[str, str]] = {
    "ring1_global_regional": {
        "order": "1",
        "title_zh": "一、周边与全球非美外溢（韩/台/日/欧/资源国/航运/中东）",
        "short_zh": "全球非美外溢",
    },
    "ring2_us_macro_tech": {
        "order": "2",
        "title_zh": "二、美国利率、美元流动性、私募信用、科技资本开支与监管",
        "short_zh": "美国利率与科技",
    },
    "ring3_cn_macro_liquidity": {
        "order": "3",
        "title_zh": "三、中国国内货币、利率曲线、信用、财政与实体景气",
        "short_zh": "国内宏观与流动性",
    },
    "ring4_cn_microstructure": {
        "order": "4",
        "title_zh": "四、中国资本市场制度、机构约束与微结构",
        "short_zh": "制度与微结构",
    },
    "ring5_sector_meso": {
        "order": "5",
        "title_zh": "五、行业反内卷、中观景气、政策配额、水文天气与拥挤度",
        "short_zh": "中观景气与拥挤度",
    },
    "ring6_micro_company_etf": {
        "order": "6",
        "title_zh": "六、个股财报公告、治理折价与ETF折溢价/红灯锁",
        "short_zh": "个股公告与工具摩擦",
    },
}

SHENWAN_L1: dict[str, str] = {
    "801010": "农林牧渔",
    "801030": "基础化工",
    "801040": "钢铁",
    "801050": "有色金属",
    "801080": "电子",
    "801110": "家用电器",
    "801120": "食品饮料",
    "801130": "纺织服饰",
    "801140": "轻工制造",
    "801150": "医药生物",
    "801160": "公用事业",
    "801170": "交通运输",
    "801180": "房地产",
    "801200": "商贸零售",
    "801210": "社会服务",
    "801230": "综合",
    "801710": "建筑材料",
    "801720": "建筑装饰",
    "801730": "电力设备",
    "801740": "国防军工",
    "801750": "计算机",
    "801760": "传媒",
    "801770": "通信",
    "801780": "银行",
    "801790": "非银金融",
    "801880": "汽车",
    "801890": "机械设备",
    "801950": "煤炭",
    "801960": "石油石化",
    "801970": "环保",
    "801980": "美容护理",
}
SHENWAN_NAME_TO_CODE: dict[str, str] = {v: k for k, v in SHENWAN_L1.items()}

A_SHARE_INDICES: tuple[dict[str, Any], ...] = (
    {"rank": 1, "code": "000001", "kline_id": "idx_sh000001", "name": "上证指数", "style": "broad_soe"},
    {"rank": 2, "code": "000300", "kline_id": "idx_sh000300", "name": "沪深300", "style": "large_core"},
    {"rank": 3, "code": "399001", "kline_id": "idx_sz399001", "name": "深证成指", "style": "mfg_growth"},
    {"rank": 4, "code": "000510", "kline_id": "idx_sh000510", "name": "中证A500", "style": "balanced_core"},
    {"rank": 5, "code": "000016", "kline_id": "idx_sh000016", "name": "上证50", "style": "mega_value"},
    {"rank": 6, "code": "399006", "kline_id": "idx_sz399006", "name": "创业板指", "style": "growth_battery_ai"},
    {"rank": 7, "code": "000688", "kline_id": "idx_sh000688", "name": "科创50", "style": "hard_tech_semi"},
    {"rank": 8, "code": "000905", "kline_id": "idx_sh000905", "name": "中证500", "style": "mid_cap"},
    {"rank": 9, "code": "000852", "kline_id": "idx_sh000852", "name": "中证1000", "style": "small_cap"},
    {"rank": 10, "code": "000922", "kline_id": "idx_sh000922", "name": "中证红利", "style": "dividend_value"},
    {"rank": 11, "code": "899050", "kline_id": "idx_bj899050", "name": "北证50", "style": "micro_innovation"},
    {"rank": 12, "code": "000832", "kline_id": "idx_sh000832", "name": "中证转债", "style": "convertible_bond"},
)


@dataclass(frozen=True)
class FactorNode:
    """Single canonical orthogonal causal factor node."""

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
    is_stress_node: bool = False  # True when intensity > 0 represents risk-off / stress


def _all_indices(val: float, overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {row["code"]: val for row in A_SHARE_INDICES}
    if overrides:
        out.update(overrides)
    return out


def _all_sectors(val: float, overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {name: val for name in SHENWAN_L1.values()}
    if overrides:
        out.update(overrides)
    return out


# 52 Canonical Orthogonal Causal Nodes across 6 Concentric Rings
FACTOR_NODES: dict[str, FactorNode] = {
    # ==================== RING 1: NON-US GLOBAL & REGIONAL SPILLOVERS ====================
    "KR_STABILIZATION_EM_FLOW": FactorNode(
        node_id="KR_STABILIZATION_EM_FLOW",
        ring="ring1_global_regional",
        name_zh="韩国平准基金与EM权重跷跷板",
        mechanism_zh="韩国启动平准基金/卖空管制/国民年金托市或Value-Up，短线分流MSCI EM外资与韩资跨境热钱，同时直接提振513310中韩半导体ETF底仓",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_val_pct=-1.2,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=-0.65,
        unit_drift_20d_pct=-1.10,
        unit_vol_mult=0.10,
        unit_tail_skew=-0.06,
        index_betas={
            "000300": 0.90, "000016": 0.85, "000510": 0.75, "000001": 0.55,
            "399006": 0.65, "000688": 0.50, "399001": 0.55, "000905": 0.30,
            "000852": 0.15, "000922": 0.25, "899050": 0.10, "000832": 0.10,
        },
        sector_betas={
            "食品饮料": 0.70, "家用电器": 0.60, "银行": 0.45, "电子": 0.55,
            "电力设备": 0.65, "医药生物": 0.50, "汽车": 0.55, "非银金融": 0.40,
        },
        etf_tag_betas={"code:513310": -0.95},  # 50% Korea semi -> negative * negative = bullish 513310
        is_stress_node=False,
    ),
    "KR_POLICY_CONTAGION": FactorNode(
        node_id="KR_POLICY_CONTAGION",
        ring="ring1_global_regional",
        name_zh="周边稳市政策博弈传染",
        mechanism_zh="邻国动用平准基金或禁空救市，抬升市场对国内跟进稳市工具的博弈预期，压缩大盘风险溢价并催化券商",
        half_life_days=10.0,
        saturation_cap=1.5,
        unit_val_pct=1.1,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=0.80,
        unit_vol_mult=0.08,
        unit_tail_skew=0.12,
        index_betas={
            "000001": 0.75, "000300": 0.85, "000016": 0.75, "000510": 0.70,
            "399001": 0.65, "399006": 0.65, "000688": 0.55, "000905": 0.50,
            "000852": 0.40, "000922": 0.40, "899050": 0.35, "000832": 0.25,
        },
        sector_betas={"非银金融": 1.15, "银行": 0.45, "电子": 0.40, "计算机": 0.45},
        etf_tag_betas={"sector:券商": 1.15},
    ),
    "KR_INDUSTRY_COMPETITION": FactorNode(
        node_id="KR_INDUSTRY_COMPETITION",
        ring="ring1_global_regional",
        name_zh="中韩跨国产业竞争与供给格局",
        mechanism_zh="中韩在造船、动力电池、存储芯片、石化与面板正面竞争；正向代表韩企减产/重组/失份额利好中资龙头，负向代表韩企补贴扩产抢单",
        half_life_days=30.0,
        saturation_cap=2.0,
        unit_val_pct=2.8,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.75,
        unit_vol_mult=0.09,
        unit_tail_skew=0.06,
        index_betas={
            "399006": 0.65, "000688": 0.60, "399001": 0.50, "000510": 0.40,
            "000300": 0.35, "000905": 0.45, "000001": 0.25, "000852": 0.30,
        },
        sector_betas={
            "电力设备": 1.05, "电子": 0.90, "基础化工": 0.85, "国防军工": 0.65,
            "汽车": 0.65, "机械设备": 0.55, "美容护理": 0.45, "钢铁": 0.40,
        },
        etf_tag_betas={"sector:电池": 1.05, "sector:半导体": 0.90, "sector:化工": 0.85},
    ),
    "KR_TRADE_BELLWETHER": FactorNode(
        node_id="KR_TRADE_BELLWETHER",
        ring="ring1_global_regional",
        name_zh="韩国高频出口与亚太外贸晴雨表",
        mechanism_zh="韩国旬度/月度出口（尤其半导体与机电）与KOSPI外贸动量领先映射中国出口链盈利周期",
        half_life_days=18.0,
        saturation_cap=1.8,
        unit_val_pct=1.8,
        unit_erp_bp=-5.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.20,
        unit_vol_mult=0.08,
        unit_tail_skew=0.05,
        index_betas={
            "000688": 0.85, "399006": 0.75, "399001": 0.70, "000510": 0.60,
            "000300": 0.55, "000905": 0.55, "000001": 0.45, "000852": 0.45,
        },
        sector_betas={
            "电子": 1.15, "通信": 0.85, "机械设备": 0.75, "家用电器": 0.70,
            "汽车": 0.65, "电力设备": 0.65, "基础化工": 0.60, "交通运输": 0.55,
            "纺织服饰": 0.50, "轻工制造": 0.50,
        },
        etf_tag_betas={"code:513310": 1.15},
    ),
    "TW_TECH_SUPPLY_CHAIN": FactorNode(
        node_id="TW_TECH_SUPPLY_CHAIN",
        ring="ring1_global_regional",
        name_zh="台湾科技月报与半导体/AI产业链",
        mechanism_zh="台积电/鸿海/广达/CoWoS月度营收与费城半导体周期领先锚定A股光模块、AI服务器、PCB与果链盈利预期",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=3.0,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=0.90,
        unit_drift_20d_pct=1.95,
        unit_vol_mult=0.12,
        unit_tail_skew=0.06,
        index_betas={
            "000688": 1.15, "399006": 0.90, "399001": 0.75, "000510": 0.55,
            "000300": 0.45, "000905": 0.55, "000852": 0.55, "000001": 0.30,
        },
        sector_betas={
            "电子": 1.25, "通信": 1.20, "计算机": 0.85, "机械设备": 0.45, "电力设备": 0.35,
        },
        etf_tag_betas={"sector:半导体": 1.25, "sector:通信": 1.20, "sector:AI": 1.00, "code:513310": 1.05},
    ),
    "TW_STRAIT_GEOPOLITICS": FactorNode(
        node_id="TW_STRAIT_GEOPOLITICS",
        ring="ring1_global_regional",
        name_zh="台海与周边地缘安全溢价",
        mechanism_zh="周边安全紧张升温推高全市场外资风险溢价与波动率，同时反向催化国防军工与避险板块",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=-2.2,
        unit_erp_bp=25.0,
        unit_drift_5d_pct=-1.10,
        unit_drift_20d_pct=-1.80,
        unit_vol_mult=0.30,
        unit_tail_skew=-0.25,
        index_betas=_all_indices(0.75, {"000300": 0.95, "000016": 0.90, "000922": 0.45, "000832": 0.35}),
        sector_betas=_all_sectors(0.55, {"国防军工": -1.30, "有色金属": -0.35, "石油石化": -0.30, "食品饮料": 0.80, "电子": 0.85}),
        etf_tag_betas={"sector:军工": -1.30, "asset:fixed_income": -0.35},
        is_stress_node=True,
    ),
    "JP_CARRY_BOJ_SHOCK": FactorNode(
        node_id="JP_CARRY_BOJ_SHOCK",
        ring="ring1_global_regional",
        name_zh="日本央行加息、日债与日元套息平仓",
        mechanism_zh="BOJ鹰派收紧、日债飙升或USD/JPY急跌触发全球日元套息资金去杠杆，压制长久期成长股估值与亚太风险预算",
        half_life_days=12.0,
        saturation_cap=2.0,
        unit_val_pct=-1.8,
        unit_erp_bp=18.0,
        unit_drift_5d_pct=-0.95,
        unit_drift_20d_pct=-1.45,
        unit_vol_mult=0.25,
        unit_tail_skew=-0.22,
        index_betas={
            "000688": 0.90, "399006": 0.85, "000300": 0.75, "000510": 0.70,
            "399001": 0.75, "000016": 0.65, "000001": 0.55, "000905": 0.65,
            "000852": 0.65, "000922": 0.30, "899050": 0.55, "000832": 0.25,
        },
        sector_betas={
            "电子": 0.95, "通信": 0.90, "计算机": 0.85, "医药生物": 0.75,
            "电力设备": 0.75, "非银金融": 0.70, "有色金属": 0.65, "食品饮料": 0.60,
            "银行": 0.25, "公用事业": 0.15, "煤炭": 0.20,
        },
        etf_tag_betas={"region:jp": 1.35, "region:us": 0.85, "region:hk": 0.95},
        is_stress_node=True,
    ),
    "JP_EXPORT_CONTROL_SUBSTITUTION": FactorNode(
        node_id="JP_EXPORT_CONTROL_SUBSTITUTION",
        ring="ring1_global_regional",
        name_zh="日本半导体材料与精密机械出口管制",
        mechanism_zh="日方对光刻胶、硅片或工业母机实施出口限制，倒逼国内半导体设备、电子特气与工业机器人加速国产替代",
        half_life_days=25.0,
        saturation_cap=1.6,
        unit_val_pct=2.2,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.30,
        unit_vol_mult=0.10,
        unit_tail_skew=0.04,
        index_betas={"000688": 0.65, "399006": 0.30, "000905": 0.30, "000852": 0.35},
        sector_betas={"电子": 0.85, "机械设备": 0.80, "基础化工": 0.40},
        etf_tag_betas={"sector:半导体": 0.95, "sector:机器人": 0.80},
    ),
    "JPY_WEAKNESS_TOURISM_COMPETITION": FactorNode(
        node_id="JPY_WEAKNESS_TOURISM_COMPETITION",
        ring="ring1_global_regional",
        name_zh="日元贬值消费分流与日系制造价格竞争",
        mechanism_zh="日元处于深度低位吸引中国高端消费赴日购买免税品（压制国内免税零售），同时提升日系工控/机器人/汽车报价竞争力",
        half_life_days=21.0,
        saturation_cap=1.5,
        unit_val_pct=-1.8,
        unit_erp_bp=4.0,
        unit_drift_5d_pct=-0.40,
        unit_drift_20d_pct=-1.00,
        unit_vol_mult=0.06,
        unit_tail_skew=-0.04,
        index_betas={"000300": 0.15, "399001": 0.15},
        sector_betas={
            "商贸零售": 1.15, "社会服务": 0.80, "美容护理": 0.60,
            "机械设备": 0.35, "汽车": 0.25,
        },
        etf_tag_betas={"onshore_unhedged_qdii:jp": 0.55},
    ),
    "EU_UK_GLOBAL_CB_RATES": FactorNode(
        node_id="EU_UK_GLOBAL_CB_RATES",
        ring="ring1_global_regional",
        name_zh="欧央行/英央行/新兴市场央行利率路径",
        mechanism_zh="ECB/BOE鹰派加息或推迟降息抬升全球无风险利率底与外需衰退担忧，影响中国出口与跨市场利率平价",
        half_life_days=16.0,
        saturation_cap=1.8,
        unit_val_pct=-1.2,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=-0.45,
        unit_drift_20d_pct=-0.95,
        unit_vol_mult=0.12,
        unit_tail_skew=-0.08,
        index_betas={"000300": 0.50, "399001": 0.50, "399006": 0.55, "000688": 0.50, "000510": 0.45},
        sector_betas={"家用电器": 0.60, "汽车": 0.55, "电子": 0.55, "电力设备": 0.55, "有色金属": 0.50},
        etf_tag_betas={"region:eu": 1.15},
        is_stress_node=True,
    ),
    "EU_TARIFF_CBAM": FactorNode(
        node_id="EU_TARIFF_CBAM",
        ring="ring1_global_regional",
        name_zh="欧盟反补贴关税与CBAM碳边境税",
        mechanism_zh="欧盟加征电动车反补贴税或推进CBAM碳边境调节税，直接压缩出海整车、电池、钢铁、电解铝与化工的欧洲净利率",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=-2.2,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=-0.65,
        unit_drift_20d_pct=-1.45,
        unit_vol_mult=0.12,
        unit_tail_skew=-0.10,
        index_betas={
            "399006": 0.65, "399001": 0.55, "000300": 0.45, "000510": 0.45,
            "000001": 0.35, "000905": 0.40,
        },
        sector_betas={
            "汽车": 1.20, "电力设备": 0.90, "钢铁": 0.95, "有色金属": 0.65,
            "基础化工": 0.70, "家用电器": 0.55, "机械设备": 0.55,
        },
        etf_tag_betas={"region:eu": 0.45},
        is_stress_node=True,
    ),
    "EU_ENERGY_GRID_STIMULUS": FactorNode(
        node_id="EU_ENERGY_GRID_STIMULUS",
        ring="ring1_global_regional",
        name_zh="欧洲能源电价挤压与电网/防务扩建",
        mechanism_zh="欧洲高能源成本迫使本土化工/冶炼减产让出份额，欧洲电网换代与储能扩张拉动中国电力设备与逆变器出口",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.2,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.07,
        unit_tail_skew=0.05,
        index_betas={"399006": 0.50, "399001": 0.40, "000510": 0.35, "000905": 0.40},
        sector_betas={"电力设备": 1.15, "基础化工": 0.85, "有色金属": 0.60, "机械设备": 0.65},
        etf_tag_betas={"sector:电网": 1.15, "sector:化工": 0.85},
    ),
    "RESOURCE_SUPPLY_SHOCK": FactorNode(
        node_id="RESOURCE_SUPPLY_SHOCK",
        ring="ring1_global_regional",
        name_zh="资源国供给冲击与国际油铜周期",
        mechanism_zh="智利/秘鲁铜罢工、刚果金钴铜配额、印尼镍铝土矿禁令、澳洲锂矿或OPEC+油价波动，向上游资源与中下游制造做双向利润再分配",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=3.0,
        unit_erp_bp=0.0,  # Pure relative profit redistribution (prevents inverted ERP on downstream losers)
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.75,
        unit_vol_mult=0.14,
        unit_tail_skew=0.0,
        index_betas={
            "000001": 0.35, "000922": 0.45, "000905": 0.30, "000300": 0.15,
            "399006": -0.25, "000688": -0.20,
        },
        sector_betas={
            "有色金属": 1.30, "石油石化": 1.25, "煤炭": 0.85, "基础化工": 0.45,
            "交通运输": -0.35, "家用电器": -0.45, "汽车": -0.40, "电力设备": -0.30,
            "建筑材料": -0.25, "公用事业": -0.30, "食品饮料": -0.20, "农林牧渔": -0.25,
        },
        etf_tag_betas={"asset:commodity": 1.25, "sector:有色": 1.30, "sector:煤炭": 0.85},
    ),
    "GLOBAL_SHIPPING_CHOKEPOINT": FactorNode(
        node_id="GLOBAL_SHIPPING_CHOKEPOINT",
        ring="ring1_global_regional",
        name_zh="全球航运咽喉受阻与运价飙升",
        mechanism_zh="红海/苏伊士/霍尔木兹/巴拿马航线受扰推升运费与保费，直接重估航运龙头并挤压高物流占比出海制造毛利",
        half_life_days=18.0,
        saturation_cap=1.8,
        unit_val_pct=2.8,
        unit_erp_bp=0.0,  # Pure profit redistribution
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.70,
        unit_vol_mult=0.12,
        unit_tail_skew=0.0,
        index_betas={"000001": 0.10, "000922": 0.25, "399001": -0.15, "399006": -0.15},
        sector_betas={
            "交通运输": 1.30, "石油石化": 0.55, "国防军工": 0.35,
            "家用电器": -0.40, "轻工制造": -0.40, "纺织服饰": -0.35, "汽车": -0.30,
        },
        etf_tag_betas={"asset:commodity": 0.40},
    ),
    "EM_INDIA_FLOW_SUBSTITUTION": FactorNode(
        node_id="EM_INDIA_FLOW_SUBSTITUTION",
        ring="ring1_global_regional",
        name_zh="印度等新兴市场外资权重跷跷板",
        mechanism_zh="印度股市持续跑赢或回调，在MSCI新兴市场资金池内与中国A/H股蓝筹权重形成直接的边际资金分流或回流",
        half_life_days=20.0,
        saturation_cap=1.6,
        unit_val_pct=-1.3,
        unit_erp_bp=7.0,
        unit_drift_5d_pct=-0.45,
        unit_drift_20d_pct=-0.95,
        unit_vol_mult=0.08,
        unit_tail_skew=-0.05,
        index_betas={"000300": 0.70, "000016": 0.65, "000510": 0.55, "000001": 0.40, "399006": 0.45},
        sector_betas={"食品饮料": 0.65, "银行": 0.45, "家用电器": 0.55, "医药生物": 0.45, "电子": 0.45},
        etf_tag_betas={"code:164824": -1.10},
    ),
    "GLOBAL_TRANSSHIPMENT_TARIFF": FactorNode(
        node_id="GLOBAL_TRANSSHIPMENT_TARIFF",
        ring="ring1_global_regional",
        name_zh="墨西哥/越南转口贸易原产地核查",
        mechanism_zh="美欧收紧墨西哥、越南、泰国等转口原产地认定规则，直接冲击在海外建厂规避关税的中国出海制造龙头",
        half_life_days=25.0,
        saturation_cap=1.6,
        unit_val_pct=-2.2,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=-0.65,
        unit_drift_20d_pct=-1.35,
        unit_vol_mult=0.11,
        unit_tail_skew=-0.10,
        index_betas={"399001": 0.60, "399006": 0.55, "000510": 0.45, "000300": 0.40},
        sector_betas={
            "家用电器": 1.15, "轻工制造": 1.05, "纺织服饰": 1.05, "汽车": 0.90,
            "电子": 0.85, "机械设备": 0.75, "电力设备": 0.70,
        },
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "MIDEAST_SWF_CAPITAL_ORDERS": FactorNode(
        node_id="MIDEAST_SWF_CAPITAL_ORDERS",
        ring="ring1_global_regional",
        name_zh="中东主权基金长钱与大储/基建订单",
        mechanism_zh="沙特PIF/阿布扎比ADIA/卡塔尔QIA战略投资中国资产或释放中东大储/光伏/基建订单，提供非欧美增量长钱",
        half_life_days=30.0,
        saturation_cap=1.6,
        unit_val_pct=2.0,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.30,
        unit_vol_mult=0.07,
        unit_tail_skew=0.08,
        index_betas={"000300": 0.45, "000510": 0.45, "399006": 0.55, "000688": 0.45},
        sector_betas={
            "电力设备": 1.15, "建筑装饰": 0.85, "机械设备": 0.80,
            "石油石化": 0.60, "通信": 0.55, "计算机": 0.55, "汽车": 0.55,
        },
        etf_tag_betas={"code:520830": 1.15},
    ),

    # ==================== RING 2: US MACRO, LIQUIDITY, CREDIT, TECH CAPEX & REGULATORY ====================
    "US_REAL_RATE_SHOCK": FactorNode(
        node_id="US_REAL_RATE_SHOCK",
        ring="ring2_us_macro_tech",
        name_zh="美债名义与TIPS实际利率(DFII10)上行压力",
        mechanism_zh="美债10Y与实际利率走高压缩全球长久期成长估值分母、扩大中美利差倒挂并制约中国央行降息空间",
        half_life_days=16.0,
        saturation_cap=2.2,
        unit_val_pct=-2.0,
        unit_erp_bp=16.0,
        unit_drift_5d_pct=-0.70,
        unit_drift_20d_pct=-1.55,
        unit_vol_mult=0.16,
        unit_tail_skew=-0.12,
        index_betas={
            "000688": 1.05, "399006": 1.00, "399001": 0.80, "000510": 0.70,
            "000300": 0.65, "000905": 0.70, "000852": 0.75, "000016": 0.50,
            "000001": 0.50, "899050": 0.65, "000922": 0.20, "000832": 0.30,
        },
        sector_betas={
            "电子": 1.05, "计算机": 1.05, "医药生物": 1.00, "通信": 0.90,
            "电力设备": 0.85, "传媒": 0.85, "食品饮料": 0.70, "有色金属": 0.55,
            "银行": 0.15, "煤炭": 0.15, "石油石化": 0.10, "公用事业": 0.25,
        },
        etf_tag_betas={"region:us": 1.15, "region:hk": 1.10, "asset:gold": 1.00},
        is_stress_node=True,
    ),
    "US_DOLLAR_LIQUIDITY_STRESS": FactorNode(
        node_id="US_DOLLAR_LIQUIDITY_STRESS",
        ring="ring2_us_macro_tech",
        name_zh="美元/港元离岸融资压力(SOFR/SRF/TGA/MOVE/HKMA/USDHKD)",
        mechanism_zh="SOFR溢价、美联储SRF使用放量、TGA抽水、MOVE高企、HKMA总结余收缩及USDHKD逼近7.85弱方阀，抽紧离岸风险预算",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_val_pct=-1.5,
        unit_erp_bp=15.0,
        unit_drift_5d_pct=-0.75,
        unit_drift_20d_pct=-1.25,
        unit_vol_mult=0.22,
        unit_tail_skew=-0.18,
        index_betas={
            "000300": 0.85, "000016": 0.80, "000510": 0.75, "399006": 0.80,
            "000688": 0.75, "399001": 0.70, "000001": 0.60, "000905": 0.60,
            "000852": 0.55, "000922": 0.30, "899050": 0.45, "000832": 0.25,
        },
        sector_betas=_all_sectors(0.55, {
            "食品饮料": 0.85, "非银金融": 0.80, "电子": 0.80, "医药生物": 0.80,
            "有色金属": 0.80, "银行": 0.30, "公用事业": 0.20, "煤炭": 0.25,
        }),
        etf_tag_betas={"region:hk": 1.30, "region:us": 0.95},
        is_stress_node=True,
    ),
    "US_PRIVATE_CREDIT_HY_STRESS": FactorNode(
        node_id="US_PRIVATE_CREDIT_HY_STRESS",
        ring="ring2_us_macro_tech",
        name_zh="美国高收益债/私募信贷与AI算力债信用利差",
        mechanism_zh="美国HY/CCC信用利差走阔、AI算力基建CDS飙升（如CoreWeave）或私募信贷基金（BCRED）赎回门触发，直接压制全球AI硬件融资与高贝塔风险偏好",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=-1.9,
        unit_erp_bp=18.0,
        unit_drift_5d_pct=-0.85,
        unit_drift_20d_pct=-1.50,
        unit_vol_mult=0.24,
        unit_tail_skew=-0.22,
        index_betas={
            "000688": 0.90, "399006": 0.85, "399001": 0.70, "000300": 0.65,
            "000510": 0.65, "000905": 0.60, "000852": 0.60, "000001": 0.45,
            "000922": 0.20,
        },
        sector_betas={
            "通信": 1.15, "电子": 1.05, "计算机": 1.00, "非银金融": 0.80,
            "医药生物": 0.75, "电力设备": 0.65, "有色金属": 0.60,
        },
        etf_tag_betas={"region:us": 1.15, "sector:AI": 1.15, "sector:通信": 1.15},
        is_stress_node=True,
    ),
    "US_TECH_AI_CAPEX": FactorNode(
        node_id="US_TECH_AI_CAPEX",
        ring="ring2_us_macro_tech",
        name_zh="美国云厂/NVDA/Tesla科技资本开支周期",
        mechanism_zh="北美超大规模云厂AI资本开支、英伟达算力需求与特斯拉人形机器人进展，直接锚定A股光模块、AI服务器、PCB与机器人盈利预期",
        half_life_days=24.0,
        saturation_cap=2.0,
        unit_val_pct=3.0,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=0.90,
        unit_drift_20d_pct=2.00,
        unit_vol_mult=0.12,
        unit_tail_skew=0.08,
        index_betas={
            "000688": 1.10, "399006": 1.00, "399001": 0.80, "000510": 0.60,
            "000300": 0.50, "000905": 0.60, "000852": 0.65, "899050": 0.55,
            "000001": 0.35, "000016": 0.25, "000922": 0.05,
        },
        sector_betas={
            "通信": 1.30, "电子": 1.20, "计算机": 1.15, "传媒": 0.75,
            "机械设备": 0.75, "电力设备": 0.60, "汽车": 0.55,
        },
        etf_tag_betas={"sector:AI": 1.30, "sector:通信": 1.30, "sector:半导体": 1.10, "sector:机器人": 0.95, "region:us": 1.15},
    ),
    "US_TARIFF_TRADE_BARRIER": FactorNode(
        node_id="US_TARIFF_TRADE_BARRIER",
        ring="ring2_us_macro_tech",
        name_zh="美国对华关税与贸易壁垒",
        mechanism_zh="301关税加征或贸易战升级直接压缩中国对美出口制造毛利、拖累集运外需并推高大盘风险溢价",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=-2.5,
        unit_erp_bp=18.0,
        unit_drift_5d_pct=-0.95,
        unit_drift_20d_pct=-1.80,
        unit_vol_mult=0.22,
        unit_tail_skew=-0.18,
        index_betas={
            "399001": 0.85, "399006": 0.85, "000300": 0.75, "000510": 0.75,
            "000001": 0.60, "000016": 0.55, "000905": 0.65, "000852": 0.60,
            "000688": 0.45, "000922": 0.30, "899050": 0.45, "000832": 0.30,
        },
        sector_betas={
            "家用电器": 1.20, "纺织服饰": 1.15, "轻工制造": 1.10, "汽车": 0.90,
            "电力设备": 0.90, "机械设备": 0.85, "电子": 0.80, "交通运输": 0.80,
            "基础化工": 0.65, "国防军工": -0.35,
        },
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "US_TECH_EXPORT_CONTROLS": FactorNode(
        node_id="US_TECH_EXPORT_CONTROLS",
        ring="ring2_us_macro_tech",
        name_zh="美荷BIS芯片/Part 851/ASML科技出口管制",
        mechanism_zh="美方收紧先进AI芯片出口管制、Part 851对外投资限制或ASML光刻机维保禁令：压制海外算力配套，同时强化国产算力与半导体设备替代逻辑",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=-2.0,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=-0.75,
        unit_drift_20d_pct=-1.45,
        unit_vol_mult=0.20,
        unit_tail_skew=-0.14,
        index_betas={
            "399006": 0.65, "399001": 0.50, "000300": 0.45, "000510": 0.45,
            "000688": -0.25, "000001": 0.30,  # STAR50 tilts slightly domestic-substitution beneficiary on cashflow
        },
        sector_betas={
            "通信": 0.85, "电子": 0.25, "计算机": -0.45, "国防军工": -0.40,
        },
        etf_tag_betas={"sector:半导体": -0.55, "sector:通信": 0.85},
        is_stress_node=True,
    ),
    "US_BIOSECURE_PHARMA_SANCTION": FactorNode(
        node_id="US_BIOSECURE_PHARMA_SANCTION",
        ring="ring2_us_macro_tech",
        name_zh="美国生物安全法案与跨境医药审查",
        mechanism_zh="美国《生物安全法案》或FDA跨境临床审查推进，直接重创离岸CXO订单预期并放大医药板块地缘折价",
        half_life_days=30.0,
        saturation_cap=2.0,
        unit_val_pct=-3.5,
        unit_erp_bp=20.0,
        unit_drift_5d_pct=-1.10,
        unit_drift_20d_pct=-2.10,
        unit_vol_mult=0.22,
        unit_tail_skew=-0.22,
        index_betas={"399006": 0.45, "000688": 0.35, "000300": 0.25, "000510": 0.30},
        sector_betas={"医药生物": 1.25},
        etf_tag_betas={"sector:医药": 1.25},
        is_stress_node=True,
    ),
    "US_BIOTECH_FINANCING_CYCLE": FactorNode(
        node_id="US_BIOTECH_FINANCING_CYCLE",
        ring="ring2_us_macro_tech",
        name_zh="全球生物科技投融资周期(XBI/BD出海授权)",
        mechanism_zh="美国XBI生物科技景气与全球医药一级投融资回暖，直接拉动中国CXO外包订单与中国创新药海外BD授权估值",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=2.8,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.65,
        unit_vol_mult=0.10,
        unit_tail_skew=0.08,
        index_betas={"399006": 0.40, "000688": 0.40, "000510": 0.25},
        sector_betas={"医药生物": 1.25},
        etf_tag_betas={"sector:医药": 1.25},
    ),

    # ==================== RING 3: CHINA DOMESTIC MACRO, RATES & LIQUIDITY ====================
    "CN_INTERBANK_LIQUIDITY": FactorNode(
        node_id="CN_INTERBANK_LIQUIDITY",
        ring="ring3_cn_macro_liquidity",
        name_zh="中国狭义银行间流动性(OMO/降准/DR001/信用利差)",
        mechanism_zh="央行公开市场净投放、降准降息、低资金利率与信用利差收窄，降低无风险贴现率与非银融资成本，系统性提振风险偏好",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_val_pct=1.8,
        unit_erp_bp=-14.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=0.07,
        unit_tail_skew=0.12,
        index_betas=_all_indices(0.75, {
            "000688": 0.95, "399006": 0.95, "000852": 0.90, "899050": 0.90,
            "000905": 0.85, "000832": 0.65, "000922": 0.55,
        }),
        sector_betas=_all_sectors(0.65, {
            "非银金融": 1.20, "计算机": 0.95, "电子": 0.90, "传媒": 0.90,
            "房地产": 0.85, "医药生物": 0.80, "银行": 0.50,
        }),
        etf_tag_betas={"asset:fixed_income": 0.95, "asset:convertible_bond": 0.75, "sector:券商": 1.20},
    ),
    "CN_RATE_CUT_NIM_DIVERGENCE": FactorNode(
        node_id="CN_RATE_CUT_NIM_DIVERGENCE",
        ring="ring3_cn_macro_liquidity",
        name_zh="中国长债收益率边际下行与金融/红利分化",
        mechanism_zh="中国10Y/30Y国债收益率20日趋势下行推升长债ETF、券商自营固收与公用事业久期价值，但压制寿险利差与银行净息差",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=2.0,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.10,
        unit_vol_mult=0.07,
        unit_tail_skew=0.04,
        index_betas={
            "000922": 0.80, "000832": 0.65, "000688": 0.40, "399006": 0.35,
            "000001": 0.20, "000300": 0.15, "000016": 0.10,
        },
        sector_betas={
            "公用事业": 1.15, "煤炭": 0.70, "交通运输": 0.65, "通信": 0.50,
            "电力设备": 0.30, "电子": 0.30, "银行": -0.25, "非银金融": -0.25,
        },
        etf_tag_betas={"asset:fixed_income": 1.35, "sector:红利": 0.85, "sector:电力": 1.15},
    ),
    "CN_CREDIT_M1_PULSE": FactorNode(
        node_id="CN_CREDIT_M1_PULSE",
        ring="ring3_cn_macro_liquidity",
        name_zh="中国广义信用脉冲(M1-M2/社融/AAA信用利差)",
        mechanism_zh="M1-M2剪刀差收窄、社融脉冲回升与AAA信用利差收窄代表实体活钱与信用扩张，是顺周期、消费与A股估值扩张核心引擎",
        half_life_days=40.0,
        saturation_cap=2.0,
        unit_val_pct=3.0,
        unit_erp_bp=-15.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.95,
        unit_vol_mult=0.08,
        unit_tail_skew=0.14,
        index_betas=_all_indices(0.80, {
            "000300": 1.00, "000510": 0.95, "000016": 0.95, "000001": 0.90,
            "399001": 0.90, "000905": 0.85, "000922": 0.65, "000832": 0.50,
        }),
        sector_betas=_all_sectors(0.70, {
            "食品饮料": 1.15, "非银金融": 1.15, "银行": 1.00, "房地产": 1.05,
            "建筑材料": 1.05, "基础化工": 0.95, "家用电器": 0.95, "机械设备": 0.95,
            "有色金属": 0.90, "商贸零售": 0.90, "公用事业": 0.25,
        }),
        etf_tag_betas={"asset:fixed_income": -0.45},
    ),
    "CN_FISCAL_DEBT_SWAP": FactorNode(
        node_id="CN_FISCAL_DEBT_SWAP",
        ring="ring3_cn_macro_liquidity",
        name_zh="中国财政扩张、特别国债与地方化债清欠",
        mechanism_zh="增发特别国债与隐债置换/清欠企业账款，直接改善G端回款、冲回坏账拨备并降低城商行/基建/环保信用折价",
        half_life_days=35.0,
        saturation_cap=2.0,
        unit_val_pct=2.8,
        unit_erp_bp=-15.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.80,
        unit_vol_mult=0.08,
        unit_tail_skew=0.16,
        index_betas=_all_indices(0.65, {
            "000001": 0.90, "000300": 0.85, "000016": 0.85, "000510": 0.80,
            "000905": 0.80, "000922": 0.75,
        }),
        sector_betas={
            "建筑装饰": 1.30, "环保": 1.25, "建筑材料": 1.10, "银行": 1.00,
            "计算机": 0.85, "医药生物": 0.65, "钢铁": 0.85, "机械设备": 0.85,
            "非银金融": 0.75, "房地产": 0.75,
        },
        etf_tag_betas={"asset:fixed_income": -0.35, "code:511220": 0.70},
    ),
    "CN_MACRO_PMI_PROFIT": FactorNode(
        node_id="CN_MACRO_PMI_PROFIT",
        ring="ring3_cn_macro_liquidity",
        name_zh="中国实体景气与盈利(PMI/工业利润/PPI/社零)",
        mechanism_zh="制造业PMI新订单、规上工业企业利润与PPI/社零直接检验国内盈利分子强弱",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=2.4,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.45,
        unit_vol_mult=0.09,
        unit_tail_skew=0.06,
        index_betas=_all_indices(0.75, {
            "000300": 0.95, "000510": 0.95, "399001": 0.90, "000001": 0.85,
            "000905": 0.85, "000016": 0.80, "000922": 0.60, "000832": 0.45,
        }),
        sector_betas=_all_sectors(0.75, {
            "机械设备": 1.10, "基础化工": 1.05, "有色金属": 1.00, "钢铁": 1.00,
            "汽车": 0.95, "家用电器": 0.95, "食品饮料": 0.90, "电力设备": 0.90,
            "电子": 0.85, "交通运输": 0.85, "公用事业": 0.25, "医药生物": 0.45,
        }),
        etf_tag_betas={"asset:fixed_income": -0.35},
    ),
    "CN_PROPERTY_STABILIZATION": FactorNode(
        node_id="CN_PROPERTY_STABILIZATION",
        ring="ring3_cn_macro_liquidity",
        name_zh="中国房地产成交、房价与收储托底",
        mechanism_zh="核心城市二手房挂牌价企稳与收储推进修复居民财富效应、降低银行涉房不良并激活地产后周期产业链",
        half_life_days=30.0,
        saturation_cap=2.0,
        unit_val_pct=2.6,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.65,
        unit_vol_mult=0.10,
        unit_tail_skew=0.10,
        index_betas={
            "000001": 0.80, "000300": 0.85, "000016": 0.85, "000510": 0.75,
            "399001": 0.70, "000905": 0.65, "000922": 0.60,
        },
        sector_betas={
            "房地产": 1.40, "建筑材料": 1.25, "家用电器": 1.05, "轻工制造": 1.00,
            "银行": 0.95, "钢铁": 0.90, "建筑装饰": 0.85, "非银金融": 0.80,
            "食品饮料": 0.75, "基础化工": 0.65,
        },
        etf_tag_betas={"sector:银行": 0.95},
    ),
    "CN_FX_STABILITY_CFETS": FactorNode(
        node_id="CN_FX_STABILITY_CFETS",
        ring="ring3_cn_macro_liquidity",
        name_zh="人民币汇率与CFETS中间价逆周期维稳",
        mechanism_zh="人民币走强与央行中间价稳汇率信号吸引外资回流并提振人民币核心资产，对在岸未对冲外币QDII产生汇兑折算影响",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_val_pct=1.5,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.05,
        unit_vol_mult=0.09,
        unit_tail_skew=0.08,
        index_betas={
            "000300": 0.90, "000016": 0.90, "000510": 0.80, "000001": 0.70,
            "399001": 0.65, "399006": 0.65, "000688": 0.50, "000905": 0.50,
            "000852": 0.40, "000922": 0.50,
        },
        sector_betas={
            "食品饮料": 0.90, "非银金融": 0.80, "银行": 0.65, "交通运输": 0.65,
            "轻工制造": 0.50, "房地产": 0.60, "纺织服饰": -0.35, "家用电器": -0.15,
        },
        etf_tag_betas={
            "region:hk": 0.65,
            "onshore_unhedged_qdii:us": -0.55,
            "onshore_unhedged_qdii:jp": -0.45,
            "onshore_unhedged_qdii:eu": -0.45,
        },
    ),

    # ==================== RING 4: CHINA CAPITAL-MARKET MICROSTRUCTURE ====================
    "CN_NATIONAL_TEAM_PUT": FactorNode(
        node_id="CN_NATIONAL_TEAM_PUT",
        ring="ring4_cn_microstructure",
        name_zh="国家队宽基托底与顶层资本市场改革",
        mechanism_zh="中央汇金/国新长钱托底与国务院/证监会资本市场投融资改革，压缩系统性左侧尾部风险并提振非银与大盘蓝筹",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=2.2,
        unit_erp_bp=-18.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.55,
        unit_vol_mult=-0.08,
        unit_tail_skew=0.28,
        index_betas={
            "000300": 1.20, "000016": 1.15, "000001": 1.05, "000510": 1.00,
            "000905": 0.95, "000852": 0.85, "399001": 0.85, "399006": 0.80,
            "000688": 0.75, "000922": 0.85, "899050": 0.55, "000832": 0.45,
        },
        sector_betas=_all_sectors(0.55, {
            "非银金融": 1.30, "银行": 0.95, "食品饮料": 0.85, "电力设备": 0.75, "电子": 0.75,
        }),
        etf_tag_betas={"sector:券商": 1.30, "sector:宽基": 1.15},
    ),
    "CN_INSURER_IFRS9_DIVIDEND": FactorNode(
        node_id="CN_INSURER_IFRS9_DIVIDEND",
        ring="ring4_cn_microstructure",
        name_zh="险资IFRS9(FVOCI)与低利率高股息刚性买盘",
        mechanism_zh="长债收益率处于低位（<1.85%）叠加新会计准则，驱动保险资金结构性增配高股息红利蓝筹，抬高银行/水电/煤炭/电信估值中枢",
        half_life_days=45.0,
        saturation_cap=1.8,
        unit_val_pct=2.4,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=0.40,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=-0.06,
        unit_tail_skew=0.18,
        index_betas={
            "000922": 1.35, "000016": 0.95, "000001": 0.80, "000300": 0.75,
            "000510": 0.60, "399006": -0.15, "000688": -0.15, "899050": -0.15,
        },
        sector_betas={
            "银行": 1.30, "公用事业": 1.25, "煤炭": 1.15, "交通运输": 1.00,
            "石油石化": 0.95, "通信": 0.80, "家用电器": 0.65, "钢铁": 0.55,
        },
        etf_tag_betas={"sector:红利": 1.35, "sector:银行": 1.30, "sector:电力": 1.25, "sector:煤炭": 1.15},
    ),
    "CN_PUBLIC_FUND_BENCHMARK": FactorNode(
        node_id="CN_PUBLIC_FUND_BENCHMARK",
        ring="ring4_cn_microstructure",
        name_zh="公募费改与业绩比较基准锚定回补",
        mechanism_zh="公募考核挂钩沪深300/中证A500基准并约束风格漂移，促使主动资金回补低配大盘权重并挤压高估值微盘筹码",
        half_life_days=40.0,
        saturation_cap=1.6,
        unit_val_pct=1.6,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=0.35,
        unit_drift_20d_pct=0.95,
        unit_vol_mult=0.05,
        unit_tail_skew=0.06,
        index_betas={
            "000300": 1.10, "000510": 1.10, "000016": 1.05, "000001": 0.80,
            "000922": 0.75, "000852": -0.40, "899050": -0.55,
        },
        sector_betas={
            "银行": 1.15, "非银金融": 0.95, "公用事业": 0.70, "石油石化": 0.65,
            "食品饮料": 0.60, "计算机": -0.35, "传媒": -0.40, "综合": -0.45,
        },
        etf_tag_betas={"sector:宽基": 1.00},
    ),
    "CN_MARGIN_LEVERAGE_POLICY": FactorNode(
        node_id="CN_MARGIN_LEVERAGE_POLICY",
        ring="ring4_cn_microstructure",
        name_zh="两融余额与融资保证金比例调整",
        mechanism_zh="交易所下调融资保证金比例或两融余额活跃，直接扩张场内杠杆买力，优先催化券商与高弹性双创中小盘",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=1.5,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.55,
        unit_vol_mult=0.14,
        unit_tail_skew=0.06,
        index_betas={
            "000688": 1.15, "399006": 1.15, "000852": 1.10, "899050": 1.10,
            "000905": 1.00, "399001": 0.95, "000510": 0.85, "000300": 0.80,
            "000001": 0.75, "000016": 0.65, "000922": 0.35, "000832": 0.55,
        },
        sector_betas=_all_sectors(0.65, {
            "非银金融": 1.40, "计算机": 1.15, "电子": 1.10, "通信": 1.05,
            "传媒": 1.05, "机械设备": 0.95, "国防军工": 0.95, "银行": 0.35, "公用事业": 0.25,
        }),
        etf_tag_betas={"sector:券商": 1.40, "sector:AI": 1.10},
    ),
    "CN_QUANT_SNOWBALL_STRESS": FactorNode(
        node_id="CN_QUANT_SNOWBALL_STRESS",
        ring="ring4_cn_microstructure",
        name_zh="量化拥挤、期指深贴水与雪球敲入踩踏",
        mechanism_zh="中证500/1000逼近雪球敲入带或股指期货贴水加深触发量化中性降仓，造成中小微盘流动性踩踏与波动激增",
        half_life_days=8.0,
        saturation_cap=2.0,
        unit_val_pct=-1.2,
        unit_erp_bp=18.0,
        unit_drift_5d_pct=-1.35,
        unit_drift_20d_pct=-1.60,
        unit_vol_mult=0.35,
        unit_tail_skew=-0.35,
        index_betas={
            "899050": 1.35, "000852": 1.30, "000905": 1.10, "399006": 0.85,
            "000688": 0.85, "399001": 0.75, "000510": 0.55, "000300": 0.40,
            "000001": 0.35, "000016": 0.20, "000922": 0.15, "000832": 0.50,
        },
        sector_betas=_all_sectors(0.65, {
            "综合": 1.25, "计算机": 1.15, "传媒": 1.15, "机械设备": 1.00,
            "环保": 1.05, "银行": 0.10, "公用事业": 0.15, "石油石化": 0.15,
        }),
        etf_tag_betas={"sector:微盘小盘": 1.35},
        is_stress_node=True,
    ),
    "CN_INDEX_REBALANCE_SUPPLY": FactorNode(
        node_id="CN_INDEX_REBALANCE_SUPPLY",
        ring="ring4_cn_microstructure",
        name_zh="A股指数换样、IPO/解禁与回购再贷款筹码供求",
        mechanism_zh="上证50/科创50/中证半年换样放大被动换仓波动（零和方向中性）；回购增持再贷款改善筹码，IPO/大额解禁稀释筹码",
        half_life_days=8.0,
        saturation_cap=1.6,
        unit_val_pct=0.8,
        unit_erp_bp=-4.0,
        unit_drift_5d_pct=0.40,
        unit_drift_20d_pct=0.65,
        unit_vol_mult=0.14,
        unit_tail_skew=0.04,
        index_betas={
            "000016": 0.85, "000688": 0.90, "000300": 0.80, "000510": 0.75,
            "000905": 0.65, "000852": 0.65, "000001": 0.50,
        },
        sector_betas=_all_sectors(0.35, {"电子": 0.75, "非银金融": 0.65, "计算机": 0.60}),
        etf_tag_betas={"sector:宽基": 0.75},
    ),
    "CN_SOUTHBOUND_AH_ARBITRAGE": FactorNode(
        node_id="CN_SOUTHBOUND_AH_ARBITRAGE",
        ring="ring4_cn_microstructure",
        name_zh="南向资金与A/H溢价跨市联动",
        mechanism_zh="南向资金持续净流入与AH溢价均值回归提振港股通估值锚，同步改善A股两地上市金融、能源与电信龙头的比价约束",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_val_pct=1.4,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.00,
        unit_vol_mult=0.07,
        unit_tail_skew=0.06,
        index_betas={"000016": 0.65, "000922": 0.75, "000300": 0.55, "000001": 0.55},
        sector_betas={
            "银行": 0.80, "石油石化": 0.75, "煤炭": 0.75, "通信": 0.70,
            "非银金融": 0.70, "医药生物": 0.65, "交通运输": 0.60,
        },
        etf_tag_betas={"region:hk": 1.35},
    ),

    # ==================== RING 5: SECTOR MESO, POLICY, PHYSICAL CYCLES & CROWDING ====================
    "CN_ANTI_INVOLUTION": FactorNode(
        node_id="CN_ANTI_INVOLUTION",
        ring="ring5_sector_meso",
        name_zh="行业反内卷自律限产与供给出清",
        mechanism_zh="光伏/电池/化工/钢铁/建材/快递/汽车行业自律限产与产能出清，扭转恶性价格战并触发盈利底部重估",
        half_life_days=35.0,
        saturation_cap=2.0,
        unit_val_pct=3.8,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.95,
        unit_drift_20d_pct=2.20,
        unit_vol_mult=0.10,
        unit_tail_skew=0.14,
        index_betas={"399006": 0.75, "399001": 0.65, "000510": 0.55, "000300": 0.45, "000905": 0.65},
        sector_betas={
            "电力设备": 1.35, "基础化工": 1.05, "钢铁": 1.05, "建筑材料": 1.00,
            "汽车": 0.90, "交通运输": 0.75, "农林牧渔": 0.70, "有色金属": 0.65,
        },
        etf_tag_betas={"sector:光伏": 1.40, "sector:电池": 1.25, "sector:化工": 1.05},
    ),
    "CN_HEALTHCARE_VBP_REFORM": FactorNode(
        node_id="CN_HEALTHCARE_VBP_REFORM",
        ring="ring5_sector_meso",
        name_zh="医药集采温和化、商保扩容与设备更新",
        mechanism_zh="集采规则纠偏、商保创新药目录落地及医疗设备贴息直接修复医药盈利增速与估值压制",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=3.5,
        unit_erp_bp=-12.0,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.95,
        unit_vol_mult=0.10,
        unit_tail_skew=0.10,
        index_betas={"399006": 0.55, "000688": 0.50, "000300": 0.35, "000510": 0.40},
        sector_betas={"医药生物": 1.40},
        etf_tag_betas={"sector:医药": 1.40},
    ),
    "CN_CONSUMER_TRADEIN_SUBSIDY": FactorNode(
        node_id="CN_CONSUMER_TRADEIN_SUBSIDY",
        ring="ring5_sector_meso",
        name_zh="消费品以旧换新国补与促消费政策",
        mechanism_zh="国补扩围续期直接拉动家电、汽车、消费电子换新销量，并改善商贸服务与食品饮料需求预期",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.8,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.60,
        unit_vol_mult=0.08,
        unit_tail_skew=0.08,
        index_betas={"000300": 0.55, "000510": 0.55, "399001": 0.65, "000016": 0.50},
        sector_betas={
            "家用电器": 1.35, "汽车": 1.15, "商贸零售": 1.00, "轻工制造": 0.90,
            "食品饮料": 0.80, "社会服务": 0.85, "纺织服饰": 0.70, "电子": 0.55,
        },
        etf_tag_betas={"sector:消费": 1.20},
    ),
    "CN_GRID_NUCLEAR_DEFENSE_CAPEX": FactorNode(
        node_id="CN_GRID_NUCLEAR_DEFENSE_CAPEX",
        ring="ring5_sector_meso",
        name_zh="特高压招标、核电核准、稀土指标与国防星网",
        mechanism_zh="国家电网投资加码、核电新机组核准、稀土总量控制或国防预算/卫星星座招标落地，提供高确定性订单能见度",
        half_life_days=35.0,
        saturation_cap=1.8,
        unit_val_pct=3.0,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.75,
        unit_vol_mult=0.08,
        unit_tail_skew=0.10,
        index_betas={"000510": 0.40, "000905": 0.45, "000688": 0.35, "000001": 0.30},
        sector_betas={"电力设备": 1.25, "国防军工": 1.20, "公用事业": 0.85, "有色金属": 0.80, "通信": 0.60},
        etf_tag_betas={"sector:电网": 1.30, "sector:军工": 1.25, "sector:稀土": 1.20, "sector:电力": 0.90},
    ),
    "CN_HYDRO_WATER_INFLOW": FactorNode(
        node_id="CN_HYDRO_WATER_INFLOW",
        ring="ring5_sector_meso",
        name_zh="长江来水水文周期（水电vs煤炭跷跷板）",
        mechanism_zh="长江上游丰水直接增厚水电纯利并挤压火电出力与动力煤价；枯水期则完全反向利好煤炭与火电",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.8,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.50,
        unit_vol_mult=0.07,
        unit_tail_skew=0.04,
        index_betas={"000922": 0.15, "000001": 0.05},
        sector_betas={"公用事业": 1.20, "煤炭": -0.85},
        etf_tag_betas={"sector:电力": 1.20, "sector:煤炭": -0.85},
    ),
    "CN_EXTREME_WEATHER_LOAD": FactorNode(
        node_id="CN_EXTREME_WEATHER_LOAD",
        ring="ring5_sector_meso",
        name_zh="极端高温/寒潮用电负荷与制冷采暖需求",
        mechanism_zh="极端高温或寒潮显著推高社会用电峰值负荷，同步拉动电煤日耗与空调/制冷家电旺季销量",
        half_life_days=20.0,
        saturation_cap=1.6,
        unit_val_pct=2.2,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.20,
        unit_vol_mult=0.07,
        unit_tail_skew=0.04,
        index_betas={"000922": 0.15},
        sector_betas={"煤炭": 0.95, "家用电器": 0.85, "公用事业": 0.55},
        etf_tag_betas={"sector:煤炭": 0.95, "sector:电力": 0.55},
    ),
    "CN_HOG_BIOLOGICAL_CYCLE": FactorNode(
        node_id="CN_HOG_BIOLOGICAL_CYCLE",
        ring="ring5_sector_meso",
        name_zh="能繁母猪去化与生猪价格生物周期",
        mechanism_zh="能繁母猪存栏变化滞后约10个月刚性决定生猪供给与猪价周期，正向代表产能去化/猪价回升",
        half_life_days=40.0,
        saturation_cap=1.8,
        unit_val_pct=3.2,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.80,
        unit_vol_mult=0.09,
        unit_tail_skew=0.05,
        index_betas={},
        sector_betas={"农林牧渔": 1.35},
        etf_tag_betas={},
    ),
    "SECTOR_TRADING_CROWDING": FactorNode(
        node_id="SECTOR_TRADING_CROWDING",
        ring="ring5_sector_meso",
        name_zh="板块成交占比与换手过热拥挤警示",
        mechanism_zh="单一申万行业占全市场成交额突破极端拥挤线（如≥20%）或换手过热时，筹码透支、短期回撤尾险与双边波动显著放大",
        half_life_days=7.0,
        saturation_cap=1.8,
        unit_val_pct=-1.8,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=-0.95,
        unit_drift_20d_pct=-1.40,
        unit_vol_mult=0.28,
        unit_tail_skew=-0.24,
        index_betas={},
        sector_betas={},
        etf_tag_betas={},
        is_stress_node=True,
    ),

    # ==================== RING 6: COMPANY DISCLOSURES, GOVERNANCE & ETF MECHANICS ====================
    "COMPANY_EARNINGS_PEAD": FactorNode(
        node_id="COMPANY_EARNINGS_PEAD",
        ring="ring6_micro_company_etf",
        name_zh="公司财报业绩超预期与盈余漂移(PEAD)",
        mechanism_zh="业绩预增/预亏与盈利超预期直接修正个股分子现金流预期并触发1-20日盈余漂移",
        half_life_days=20.0,
        saturation_cap=2.0,
        unit_val_pct=4.5,
        unit_erp_bp=-8.0,
        unit_drift_5d_pct=1.20,
        unit_drift_20d_pct=2.40,
        unit_vol_mult=0.16,
        unit_tail_skew=0.10,
        index_betas={},
        sector_betas={},
        etf_tag_betas={},
    ),
    "COMPANY_DIVIDEND_BUYBACK": FactorNode(
        node_id="COMPANY_DIVIDEND_BUYBACK",
        ring="ring6_micro_company_etf",
        name_zh="大额分红、特别分红、回购注销与员工持股",
        mechanism_zh="真金白银现金分红、集中竞价回购或员工持股完成，直接提升股东回报估值锚并压缩左尾回撤",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=3.0,
        unit_erp_bp=-10.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.45,
        unit_vol_mult=-0.06,
        unit_tail_skew=0.18,
        index_betas={"000922": 0.25, "000016": 0.20, "000300": 0.15},
        sector_betas={},
        etf_tag_betas={},
    ),
    "COMPANY_CAPACITY_NDA_ORDER": FactorNode(
        node_id="COMPANY_CAPACITY_NDA_ORDER",
        ring="ring6_micro_company_etf",
        name_zh="新机组商运、新药上市受理与重大订单落地",
        mechanism_zh="核电/火电机组具备商运条件、创新药NDA获受理、大型LNG船或特高压中标，直接提升未来12个月盈利确定性",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=2.8,
        unit_erp_bp=-6.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.07,
        unit_tail_skew=0.10,
        index_betas={},
        sector_betas={},
        etf_tag_betas={},
    ),
    "COMPANY_GOVERNANCE_HAIRCUT": FactorNode(
        node_id="COMPANY_GOVERNANCE_HAIRCUT",
        ring="ring6_micro_company_etf",
        name_zh="异常波动、监管立案、减持解禁与治理折价",
        mechanism_zh="立案调查、监管问询、大股东减持或股价异动警示直接施加估值诚信折价并放大波动尾险",
        half_life_days=20.0,
        saturation_cap=2.0,
        unit_val_pct=-3.0,
        unit_erp_bp=22.0,
        unit_drift_5d_pct=-1.20,
        unit_drift_20d_pct=-1.95,
        unit_vol_mult=0.28,
        unit_tail_skew=-0.28,
        index_betas={},
        sector_betas={},
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "ETF_QDII_PREMIUM_HALT": FactorNode(
        node_id="ETF_QDII_PREMIUM_HALT",
        ring="ring6_micro_company_etf",
        name_zh="QDII/LOF场内高溢价、限购收紧与临停警示",
        mechanism_zh="高溢价临停、限购或LOF拟议退市风险，安全边际损失由exact haircut_pct量化扣除，同时触发溢价回落负向漂移与左尾风险",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,   # Exact premium penalty carried once via haircut_pct (zero double-counting!)
        unit_erp_bp=0.0,
        unit_drift_5d_pct=-1.35,
        unit_drift_20d_pct=-2.20,
        unit_vol_mult=0.26,
        unit_tail_skew=-0.30,
        index_betas={},
        sector_betas={},
        etf_tag_betas={},
        is_stress_node=True,
    ),
    "ETF_CONVERTIBLE_CREDIT_CALL": FactorNode(
        node_id="ETF_CONVERTIBLE_CREDIT_CALL",
        ring="ring6_micro_company_etf",
        name_zh="可转债到期兑付、强赎下修与信用分层",
        mechanism_zh="转债到期摘牌、强赎倒计时或信用评级下调影响中证转债指数与转债ETF溢价率与债底安全边际",
        half_life_days=12.0,
        saturation_cap=1.6,
        unit_val_pct=-1.0,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=-0.40,
        unit_drift_20d_pct=-0.75,
        unit_vol_mult=0.10,
        unit_tail_skew=-0.10,
        index_betas={"000832": 1.00},
        sector_betas={},
        etf_tag_betas={"asset:convertible_bond": 1.00},
        is_stress_node=True,
    ),
    "GOLD_RED_LIGHT_LOCK": FactorNode(
        node_id="GOLD_RED_LIGHT_LOCK",
        ring="ring6_micro_company_etf",
        name_zh="黄金红灯跨项目合规互斥锁",
        mechanism_zh="黄金子系统处于红灯禁买状态时，全部黄金与黄金股ETF在操作层面严格锁定禁止新买（不重复扣减底层公允估值）",
        half_life_days=30.0,
        saturation_cap=1.0,
        unit_val_pct=0.0,   # Pure compliance trade gate (no phantom -19% FV distortion!)
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.0,
        unit_drift_20d_pct=0.0,
        unit_vol_mult=0.0,
        unit_tail_skew=0.0,
        index_betas={},
        sector_betas={},
        etf_tag_betas={"asset:gold": 1.00},
    ),
}

# Stock-specific causal exposure overrides across the 76 A-share core stocks
STOCK_EXPOSURE_OVERRIDES: dict[str, dict[str, float]] = {
    # Shipbuilders (Korea duopoly)
    "600150": {"KR_INDUSTRY_COMPETITION": 1.25, "GLOBAL_SHIPPING_CHOKEPOINT": 0.65, "KR_TRADE_BELLWETHER": 0.65},
    # EV Batteries & Autos
    "300750": {"KR_INDUSTRY_COMPETITION": 1.25, "EU_TARIFF_CBAM": 0.95, "CN_ANTI_INVOLUTION": 1.15, "KR_STABILIZATION_EM_FLOW": 0.90},
    "300014": {"KR_INDUSTRY_COMPETITION": 1.10, "EU_TARIFF_CBAM": 0.85, "CN_ANTI_INVOLUTION": 1.10},
    "002594": {"KR_INDUSTRY_COMPETITION": 0.95, "EU_TARIFF_CBAM": 1.25, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.20, "CN_ANTI_INVOLUTION": 1.05},
    # Semiconductors / Memory / Domestic Compute & Equipment
    "688008": {"KR_INDUSTRY_COMPETITION": 1.05, "KR_TRADE_BELLWETHER": 1.20, "TW_TECH_SUPPLY_CHAIN": 1.10, "US_TECH_AI_CAPEX": 1.10},
    "603986": {"KR_INDUSTRY_COMPETITION": 1.15, "KR_TRADE_BELLWETHER": 1.15, "TW_TECH_SUPPLY_CHAIN": 0.95},
    "600584": {"KR_INDUSTRY_COMPETITION": 0.85, "TW_TECH_SUPPLY_CHAIN": 1.15, "KR_TRADE_BELLWETHER": 1.00},
    "603501": {"KR_INDUSTRY_COMPETITION": 0.85, "TW_TECH_SUPPLY_CHAIN": 0.95, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.65},
    "002371": {"US_TECH_EXPORT_CONTROLS": -0.95, "JP_EXPORT_CONTROL_SUBSTITUTION": 1.15, "TW_TECH_SUPPLY_CHAIN": 0.85},
    "688012": {"US_TECH_EXPORT_CONTROLS": -0.95, "JP_EXPORT_CONTROL_SUBSTITUTION": 1.15, "TW_TECH_SUPPLY_CHAIN": 0.85},
    "688981": {"US_TECH_EXPORT_CONTROLS": -0.70, "TW_TECH_SUPPLY_CHAIN": 1.05, "KR_TRADE_BELLWETHER": 0.95},
    "688041": {"US_TECH_EXPORT_CONTROLS": -1.05, "US_TECH_AI_CAPEX": 1.05, "TW_TECH_SUPPLY_CHAIN": 0.85},
    "688256": {"US_TECH_EXPORT_CONTROLS": -1.10, "US_TECH_AI_CAPEX": 1.15, "TW_TECH_SUPPLY_CHAIN": 0.85},
    "603019": {"US_TECH_EXPORT_CONTROLS": -0.90, "US_TECH_AI_CAPEX": 1.00, "CN_FISCAL_DEBT_SWAP": 0.70},
    "002415": {"US_TECH_EXPORT_CONTROLS": 0.85, "US_TARIFF_TRADE_BARRIER": 0.85, "CN_FISCAL_DEBT_SWAP": 0.85},
    "688111": {"US_TECH_AI_CAPEX": 0.90, "US_TECH_EXPORT_CONTROLS": -0.50, "CN_FISCAL_DEBT_SWAP": 0.65},
    # AI Optical / PCB / AI Servers / Apple Chain
    "300308": {"US_TECH_AI_CAPEX": 1.45, "TW_TECH_SUPPLY_CHAIN": 1.35, "US_TECH_EXPORT_CONTROLS": 0.80, "US_PRIVATE_CREDIT_HY_STRESS": 1.15},
    "300502": {"US_TECH_AI_CAPEX": 1.45, "TW_TECH_SUPPLY_CHAIN": 1.35, "US_TECH_EXPORT_CONTROLS": 0.80, "US_PRIVATE_CREDIT_HY_STRESS": 1.15},
    "002463": {"US_TECH_AI_CAPEX": 1.35, "TW_TECH_SUPPLY_CHAIN": 1.30, "GLOBAL_TRANSSHIPMENT_TARIFF": 0.75},
    "601138": {"US_TECH_AI_CAPEX": 1.35, "TW_TECH_SUPPLY_CHAIN": 1.40, "GLOBAL_TRANSSHIPMENT_TARIFF": 0.95, "US_TARIFF_TRADE_BARRIER": 0.90},
    "002475": {"TW_TECH_SUPPLY_CHAIN": 1.30, "GLOBAL_TRANSSHIPMENT_TARIFF": 1.00, "US_TARIFF_TRADE_BARRIER": 0.95},
    # Chemicals & Steel
    "600309": {"KR_INDUSTRY_COMPETITION": 1.15, "EU_ENERGY_GRID_STIMULUS": 1.05, "CN_ANTI_INVOLUTION": 0.95, "CN_PROPERTY_STABILIZATION": 0.75},
    "000792": {"RESOURCE_SUPPLY_SHOCK": 1.15, "CN_ANTI_INVOLUTION": 1.05},
    "600019": {"EU_TARIFF_CBAM": 1.05, "CN_ANTI_INVOLUTION": 1.15, "CN_PROPERTY_STABILIZATION": 0.90, "CN_FISCAL_DEBT_SWAP": 0.85},
    # Shipping & Logistics
    "601919": {"GLOBAL_SHIPPING_CHOKEPOINT": 1.45, "KR_TRADE_BELLWETHER": 0.85, "US_TARIFF_TRADE_BARRIER": 0.90},
    "601872": {"GLOBAL_SHIPPING_CHOKEPOINT": 1.40, "RESOURCE_SUPPLY_SHOCK": 0.85},
    "002352": {"CN_ANTI_INVOLUTION": 1.05, "CN_MACRO_PMI_PROFIT": 0.90, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.65},
    "601816": {"CN_INSURER_IFRS9_DIVIDEND": 1.10, "CN_RATE_CUT_NIM_DIVERGENCE": 0.85, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.45},
    # Resources: Copper/Cobalt/Aluminum/RareEarth/Tungsten/Gold/Oil/Coal
    "601899": {"RESOURCE_SUPPLY_SHOCK": 1.35, "US_REAL_RATE_SHOCK": 0.60},
    "603993": {"RESOURCE_SUPPLY_SHOCK": 1.40, "KR_INDUSTRY_COMPETITION": 0.45},
    "601600": {"RESOURCE_SUPPLY_SHOCK": 1.25, "EU_TARIFF_CBAM": 0.85, "EU_ENERGY_GRID_STIMULUS": 0.75},
    "600111": {"CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.25, "US_TARIFF_TRADE_BARRIER": -0.70, "RESOURCE_SUPPLY_SHOCK": 1.05},
    "600549": {"CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.10, "RESOURCE_SUPPLY_SHOCK": 1.10, "US_TARIFF_TRADE_BARRIER": -0.50},
    "600547": {"US_REAL_RATE_SHOCK": 0.95, "TW_STRAIT_GEOPOLITICS": -0.80, "RESOURCE_SUPPLY_SHOCK": 0.85},
    "600938": {"RESOURCE_SUPPLY_SHOCK": 1.35, "CN_INSURER_IFRS9_DIVIDEND": 1.05, "GLOBAL_SHIPPING_CHOKEPOINT": 0.65},
    "601857": {"RESOURCE_SUPPLY_SHOCK": 1.20, "CN_INSURER_IFRS9_DIVIDEND": 1.05},
    "601088": {"CN_INSURER_IFRS9_DIVIDEND": 1.30, "CN_RATE_CUT_NIM_DIVERGENCE": 0.85, "CN_HYDRO_WATER_INFLOW": -0.95, "CN_EXTREME_WEATHER_LOAD": 1.00},
    "601225": {"CN_INSURER_IFRS9_DIVIDEND": 1.20, "CN_RATE_CUT_NIM_DIVERGENCE": 0.80, "CN_HYDRO_WATER_INFLOW": -0.95, "CN_EXTREME_WEATHER_LOAD": 1.00},
    # Hydro / Nuclear / Grid / Storage / Robotics / Auto-parts
    "600900": {"CN_HYDRO_WATER_INFLOW": 1.40, "CN_RATE_CUT_NIM_DIVERGENCE": 1.20, "CN_INSURER_IFRS9_DIVIDEND": 1.35},
    "601985": {"CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.30, "CN_RATE_CUT_NIM_DIVERGENCE": 1.00, "CN_INSURER_IFRS9_DIVIDEND": 1.05},
    "600406": {"CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.35, "CN_FISCAL_DEBT_SWAP": 0.75},
    "002028": {"EU_ENERGY_GRID_STIMULUS": 1.30, "MIDEAST_SWF_CAPITAL_ORDERS": 1.15, "CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.25},
    "300274": {"EU_ENERGY_GRID_STIMULUS": 1.25, "MIDEAST_SWF_CAPITAL_ORDERS": 1.30, "CN_ANTI_INVOLUTION": 1.10, "US_TARIFF_TRADE_BARRIER": 0.85},
    "002050": {"US_TECH_AI_CAPEX": 1.10, "GLOBAL_TRANSSHIPMENT_TARIFF": 0.95, "US_TARIFF_TRADE_BARRIER": 0.85},
    "300124": {"JP_EXPORT_CONTROL_SUBSTITUTION": 1.05, "JPY_WEAKNESS_TOURISM_COMPETITION": 0.40, "CN_MACRO_PMI_PROFIT": 1.20, "US_TECH_AI_CAPEX": 0.85},
    "600031": {"MIDEAST_SWF_CAPITAL_ORDERS": 0.95, "CN_FISCAL_DEBT_SWAP": 0.95, "CN_PROPERTY_STABILIZATION": 0.80},
    "600660": {"GLOBAL_TRANSSHIPMENT_TARIFF": 0.80, "EU_TARIFF_CBAM": 0.65, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.80},
    "002920": {"US_TECH_AI_CAPEX": 0.80, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.00, "CN_ANTI_INVOLUTION": 0.65},
    # Healthcare / Biosecure / FDA / Equipment
    "603259": {"US_BIOSECURE_PHARMA_SANCTION": 1.50, "US_BIOTECH_FINANCING_CYCLE": 1.45, "US_REAL_RATE_SHOCK": 1.10, "CN_HEALTHCARE_VBP_REFORM": 0.45},
    "688235": {"US_REAL_RATE_SHOCK": 1.15, "US_BIOTECH_FINANCING_CYCLE": 1.35, "CN_HEALTHCARE_VBP_REFORM": 1.15, "US_BIOSECURE_PHARMA_SANCTION": 0.55},
    "600276": {"CN_HEALTHCARE_VBP_REFORM": 1.35, "US_BIOTECH_FINANCING_CYCLE": 1.10, "US_REAL_RATE_SHOCK": 0.85},
    "300760": {"CN_FISCAL_DEBT_SWAP": 0.90, "CN_HEALTHCARE_VBP_REFORM": 1.10, "KR_STABILIZATION_EM_FLOW": 0.75},
    "688271": {"CN_FISCAL_DEBT_SWAP": 1.00, "CN_HEALTHCARE_VBP_REFORM": 1.15, "JP_EXPORT_CONTROL_SUBSTITUTION": 0.60},
    "000999": {"CN_HEALTHCARE_VBP_REFORM": 0.75, "CN_INSURER_IFRS9_DIVIDEND": 0.65},
    # Financials: Banks vs Insurers vs Brokers (explicit divergence on CGB yield!)
    "601398": {"CN_INSURER_IFRS9_DIVIDEND": 1.35, "CN_PUBLIC_FUND_BENCHMARK": 1.20, "CN_FISCAL_DEBT_SWAP": 1.00, "CN_RATE_CUT_NIM_DIVERGENCE": -0.25},
    "600036": {"CN_CREDIT_M1_PULSE": 1.15, "CN_PROPERTY_STABILIZATION": 1.10, "KR_STABILIZATION_EM_FLOW": 0.85, "CN_INSURER_IFRS9_DIVIDEND": 1.10},
    "600919": {"CN_FISCAL_DEBT_SWAP": 1.25, "CN_INSURER_IFRS9_DIVIDEND": 1.15, "CN_PUBLIC_FUND_BENCHMARK": 0.90},
    "601318": {"CN_RATE_CUT_NIM_DIVERGENCE": -1.10, "CN_PROPERTY_STABILIZATION": 1.05, "CN_NATIONAL_TEAM_PUT": 1.10, "CN_CREDIT_M1_PULSE": 1.10},
    "601601": {"CN_RATE_CUT_NIM_DIVERGENCE": -1.15, "CN_NATIONAL_TEAM_PUT": 1.05, "CN_CREDIT_M1_PULSE": 1.05},
    "601628": {"CN_RATE_CUT_NIM_DIVERGENCE": -1.25, "CN_NATIONAL_TEAM_PUT": 1.05, "CN_CREDIT_M1_PULSE": 1.05},
    "600030": {"CN_MARGIN_LEVERAGE_POLICY": 1.45, "CN_NATIONAL_TEAM_PUT": 1.35, "KR_POLICY_CONTAGION": 1.20, "CN_INTERBANK_LIQUIDITY": 1.25, "CN_RATE_CUT_NIM_DIVERGENCE": 0.35},
    "601211": {"CN_MARGIN_LEVERAGE_POLICY": 1.40, "CN_NATIONAL_TEAM_PUT": 1.30, "KR_POLICY_CONTAGION": 1.15, "CN_RATE_CUT_NIM_DIVERGENCE": 0.35},
    "300059": {"CN_MARGIN_LEVERAGE_POLICY": 1.50, "CN_NATIONAL_TEAM_PUT": 1.30, "KR_POLICY_CONTAGION": 1.20, "CN_INTERBANK_LIQUIDITY": 1.30, "CN_RATE_CUT_NIM_DIVERGENCE": 0.35},
    # Consumer / Duty-free / Hog / Appliances / Media
    "601888": {"JPY_WEAKNESS_TOURISM_COMPETITION": 1.35, "CN_FX_STABILITY_CFETS": 0.95, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.15},
    "002714": {"CN_HOG_BIOLOGICAL_CYCLE": 1.40, "CN_ANTI_INVOLUTION": 1.00, "RESOURCE_SUPPLY_SHOCK": -0.55},
    "600519": {"CN_CREDIT_M1_PULSE": 1.25, "CN_FX_STABILITY_CFETS": 1.00, "KR_STABILIZATION_EM_FLOW": 0.95, "CN_PROPERTY_STABILIZATION": 0.95},
    "000858": {"CN_CREDIT_M1_PULSE": 1.25, "CN_PROPERTY_STABILIZATION": 0.95, "CN_CONSUMER_TRADEIN_SUBSIDY": 0.85},
    "600887": {"CN_CONSUMER_TRADEIN_SUBSIDY": 0.80, "CN_INSURER_IFRS9_DIVIDEND": 0.80, "CN_CREDIT_M1_PULSE": 0.85},
    "605499": {"CN_CONSUMER_TRADEIN_SUBSIDY": 0.85, "CN_MACRO_PMI_PROFIT": 0.80},
    "002027": {"CN_CREDIT_M1_PULSE": 1.15, "CN_CONSUMER_TRADEIN_SUBSIDY": 1.00, "CN_INSURER_IFRS9_DIVIDEND": 0.75},
    "000333": {"CN_CONSUMER_TRADEIN_SUBSIDY": 1.35, "GLOBAL_TRANSSHIPMENT_TARIFF": 0.90, "US_TARIFF_TRADE_BARRIER": 0.90, "CN_EXTREME_WEATHER_LOAD": 0.95, "KR_STABILIZATION_EM_FLOW": 0.80},
    "600690": {"CN_CONSUMER_TRADEIN_SUBSIDY": 1.30, "US_TARIFF_TRADE_BARRIER": 0.95, "EU_TARIFF_CBAM": 0.75, "CN_EXTREME_WEATHER_LOAD": 0.90},
    # Defense & Satellites
    "600760": {"TW_STRAIT_GEOPOLITICS": -1.40, "CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.35},
    "002179": {"TW_STRAIT_GEOPOLITICS": -1.15, "CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.25},
    "600118": {"TW_STRAIT_GEOPOLITICS": -1.25, "CN_GRID_NUCLEAR_DEFENSE_CAPEX": 1.35},
    # Telecom
    "600941": {"CN_INSURER_IFRS9_DIVIDEND": 1.30, "CN_RATE_CUT_NIM_DIVERGENCE": 1.00, "US_TECH_AI_CAPEX": 0.45},
}


def time_decay(age_days: float, half_life_days: float) -> float:
    """Strictly causal exponential decay weight in (0, 1]. Pre-event ramp for upcoming events."""
    if half_life_days <= 0:
        return 1.0
    if age_days >= 0:
        return math.pow(0.5, age_days / half_life_days)
    days_until = -age_days
    if days_until > 14.0:
        return 0.0
    return 0.65 * math.exp(-days_until / 4.5)


def saturate_intensity(raw_sum: float, cap: float) -> float:
    """Smooth anti-double-counting saturation: cap * tanh(raw_sum / cap)."""
    if cap <= 0:
        return 0.0
    return cap * math.tanh(raw_sum / cap)


def get_stock_node_beta(code: str, sector_zh: str, node_id: str) -> float:
    """Resolve effective beta of a stock to a factor node (override > Shenwan L1 sector)."""
    overrides = STOCK_EXPOSURE_OVERRIDES.get(code)
    if overrides and node_id in overrides:
        return float(overrides[node_id])
    node = FACTOR_NODES.get(node_id)
    if not node:
        return 0.0
    return float(node.sector_betas.get(sector_zh, 0.0))


LIQUIDITY_RATE_NODES: frozenset[str] = frozenset(
    {
        "US_REAL_RATE_SHOCK",
        "US_DOLLAR_LIQUIDITY_STRESS",
        "US_PRIVATE_CREDIT_HY_STRESS",
        "EU_UK_GLOBAL_CB_RATES",
        "JP_CARRY_BOJ_SHOCK",
        "CN_INTERBANK_LIQUIDITY",
        "CN_RATE_CUT_NIM_DIVERGENCE",
        "CN_CREDIT_M1_PULSE",
        "CN_FX_STABILITY_CFETS",
        "CN_MARGIN_LEVERAGE_POLICY",
        "CN_INSURER_IFRS9_DIVIDEND",
        "CN_QUANT_SNOWBALL_STRESS",
        "CN_SOUTHBOUND_AH_ARBITRAGE",
    }
)


def propagate_node_impulses(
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
    """Propagate saturated node intensities + vol-only upcoming events + direct shocks.

    Guarantees:
      - Quadrature (L2) aggregation of independent positive volatility shocks.
      - Stress-sign aware volatility & crisis ERP guard.
      - Exact un-truncated 3-leg additive valuation decomposition (`liq + news - haircut == total`)
        scaled strictly by `sat_ratio = tanh(u)/u in (0, 1]` -> zero sign flips, zero explosions!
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
        mag = abs(intensity * beta)
        if vol_only:
            dv_vol = mag * abs(node.unit_vol_mult)
            nonlocal pos_vol_sq
            pos_vol_sq += dv_vol * dv_vol
            return dv_vol
        nonlocal neg_vol_sum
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

    for node_id, raw_intensity in node_intensities.items():
        node = FACTOR_NODES.get(node_id)
        if not node or abs(raw_intensity) < 1e-6:
            continue
        beta = float(target_betas.get(node_id, 0.0))
        if abs(beta) < 1e-6:
            continue

        intensity = saturate_intensity(raw_intensity, node.saturation_cap)
        signed = intensity * beta
        dv = signed * node.unit_val_pct
        raw_de = signed * node.unit_erp_bp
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
        if node_id in LIQUIDITY_RATE_NODES:
            raw_liq_val += eff_val
        else:
            raw_news_val += eff_val
        _add_ring(node.ring, dv, de, d5, d20)

        contributions.append(
            {
                "node_id": node_id,
                "ring": node.ring,
                "ring_short_zh": RINGS[node.ring]["short_zh"],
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
        node = FACTOR_NODES.get(node_id)
        if not node or abs(raw_v) < 1e-6:
            continue
        beta = float(target_betas.get(node_id, 0.0))
        if abs(beta) < 1e-6:
            continue
        sat_v = saturate_intensity(abs(raw_v), node.saturation_cap)
        dvol = _accum_vol(node, sat_v, beta, vol_only=True)
        if dvol >= 0.02:
            contributions.append(
                {
                    "node_id": node_id,
                    "ring": node.ring,
                    "ring_short_zh": RINGS[node.ring]["short_zh"],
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

    grouped_direct: dict[tuple[str, bool], dict[str, Any]] = {}
    for ds in direct_shocks or []:
        node_id = str(ds.get("node_id") or "")
        if node_id not in FACTOR_NODES:
            continue
        raw_i = float(ds.get("intensity") or 0.0)
        risk_only = bool(ds.get("vol_only"))
        dh = 0.0 if risk_only else max(0.0, float(ds.get("haircut_pct") or 0.0))
        if abs(raw_i) < 1e-6 and dh <= 0:
            continue
        grp = grouped_direct.setdefault(
            (node_id, risk_only),
            {"raw_i": 0.0, "haircut_pct": 0.0, "labels": [], "reasons": []},
        )
        grp["raw_i"] += abs(raw_i) if risk_only else raw_i
        grp["haircut_pct"] = max(grp["haircut_pct"], dh)
        lbl = str(ds.get("label_zh") or "").strip()
        rsn = str(ds.get("reason_zh") or "").strip()
        if lbl and lbl not in grp["labels"]:
            grp["labels"].append(lbl)
        if rsn and rsn not in grp["reasons"]:
            grp["reasons"].append(rsn)

    for (node_id, risk_only), grp in grouped_direct.items():
        node = FACTOR_NODES[node_id]
        intensity = saturate_intensity(grp["raw_i"], node.saturation_cap)
        direction = 0.0 if risk_only else intensity
        dv = direction * node.unit_val_pct
        de = direction * node.unit_erp_bp
        d5 = direction * node.unit_drift_5d_pct
        d20 = direction * node.unit_drift_20d_pct
        dvol = _accum_vol(node, intensity, 1.0, vol_only=risk_only)
        dskew = direction * node.unit_tail_skew
        dh = float(grp["haircut_pct"])

        val_pct += dv
        erp_bp += de
        drift_5d += d5
        drift_20d += d20
        tail_skew += dskew
        haircut_pct += dh
        eff_val = dv - (de / 10.0) * erp_duration_mult
        if node_id in LIQUIDITY_RATE_NODES:
            raw_liq_val += eff_val
        else:
            raw_news_val += eff_val
        if not risk_only:
            _add_ring(node.ring, dv, de, d5, d20)

        contributions.append(
            {
                "node_id": node_id,
                "ring": node.ring,
                "ring_short_zh": RINGS[node.ring]["short_zh"],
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
                "vol_only": risk_only,
            }
        )

    erp_val_equiv_pct = -(erp_bp / 10.0) * erp_duration_mult
    total_val_adj_raw = val_pct + erp_val_equiv_pct - haircut_pct
    total_val_adj_pct = saturate_intensity(total_val_adj_raw, max_val_pct)
    # Exact monotonic saturation scale sat_ratio = tanh(u)/u in (0, 1] — NEVER flips sign or explodes!
    sat_ratio = 1.0 if abs(total_val_adj_raw) < 1e-9 else (total_val_adj_pct / total_val_adj_raw)
    liq_val_adj_pct = raw_liq_val * sat_ratio
    news_val_adj_pct = raw_news_val * sat_ratio
    haircut_adj_pct = haircut_pct * sat_ratio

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
    # Attach exact saturated effective valuation contribution to every driver (fixes R4 Review C2!)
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
        "top_drivers": contributions[:8],
        "driver_count": len(contributions),
    }

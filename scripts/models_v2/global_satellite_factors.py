"""Non-US Global Satellite Causal Factor Graph (35 Orthogonal Bespoke Regional Nodes, 6 Regions).

Covers all 6 Non-US Global Satellite regions (zero third-party dependencies):
  1. Japan (7 nodes): BOJ/JGB curve (disorderly >2.0% switch), USDJPY exporter EPS vs CNY
     translation & >=160 MOF intervention risk, Shunto wage reflation, TSE PBR<1 governance
     buybacks, GPIF/lifer rotation, Semi/AI SPE capex cycle, China-Japan Connect IOPV/FX drag.
  2. Europe (7 nodes): ECB/BOE rate path, OAT-Bund sovereign fiscal
     spread (>70bp hitting FCHI/513080 far harder than DAX/FTSE), dated TTF gas scenarios,
     German debt-brake/defense/grid stimulus, China luxury &
     auto demand, EUR/GBP exporter boost vs CNY/USD translation drag, US tariff auto/pharma risk.
  3. South Korea (6 nodes): Market Stabilization / Value-Up / NPS, HBM/DRAM/NAND memory cycle,
     10d/20d preliminary exports & USD/KRW, China industry rivalry, BOK/household debt, MSCI DM.
  4. Taiwan (4 nodes): TSMC/ODM 10th-of-month revenue & CoWoS cycle, US hyperscaler/SOX capex,
     TWD lifer FX hedge squeeze, Taiwan Strait geopolitical ERP wedge (sharp left-tail skew).
  5. India (7 nodes): RBI/INR liquidity, Brent >$85/bbl oil-import CAD drag, domestic SIP vs FII
     flows, Nifty PE >22.5x nonlinear valuation mean-reversion brake, monsoon/rural/infra capex,
     China-vs-India EM flow rotation, 164824 LOF delisting/double-fee structural friction.
  6. Saudi Arabia (4 nodes): Two-regime nonlinear Brent oil beta (Regime A +0.85 demand-pull vs
     Regime B -0.55 Gulf war / shipping chokepoint!), SAR-USD peg Fed 1:1 pass-through, Vision
     2030 PIF capex, Sun-Thu 2-hop calendar & 1.77% dual-layer fee friction.

Sign & Mathematical Guarantees:
  - Every `RegionalFactorNode` uses a clean signed-beta convention: positive `intensity` represents
    the natural direction of the signal (e.g., higher BOJ hawkishness, higher TTF gas, higher
    Brent, weaker JPY), and each asset's `beta` carries the exact economic sign from the blueprint
    (e.g., `N225: -1.25`, `TOPIX: -0.55`, `SA Regime A: +0.85`, `SA Regime B: -0.55`).
  - Smooth anti-double-counting per-node `tanh` saturation (`cap * tanh(raw / cap)`).
  - Strictly causal exponential event half-life decay (`time_decay`).
  - L2 quadrature volatility expansion (`vol_mult = 1 + sqrt(sum(dv^2)) - min(0.22, neg_vol)`).
  - `vol_only=True` for un-released calendar catalysts (BOJ 12/18, ECB/BOE 12/17, RBI 12/02,
    TSMC 10th monthly sales, Korea trade window): widens cones without directional hallucination.
  - Monotonic 3-leg additive valuation bridge (`macro_rate_fx_adj + causal_news_adj - haircut_adj
    == total_val_adj`) scaled strictly by `sat_ratio = tanh(u) / u in (0, 1]`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if __package__ and "." in __package__:
    from ..market_risk_cards import _fx_three_day_change
    from ..providers.non_us_fundamentals import (
        CENTRAL_BANK_HIKE_KEYS,
        load_non_us_fundamentals_offline,
        parse_prob_midpoint,
        regional_metric,
        safe_float,
        satellite_cash_filter,
        satellite_cash_shard,
    )
else:  # pragma: no cover - script-dir top-level import
    from market_risk_cards import _fx_three_day_change
    from providers.non_us_fundamentals import (
        CENTRAL_BANK_HIKE_KEYS,
        load_non_us_fundamentals_offline,
        parse_prob_midpoint,
        regional_metric,
        safe_float,
        satellite_cash_filter,
        satellite_cash_shard,
    )
if "." in __package__:
    from ..gir_core.events import (
        INACTIVE_STATES, cutoff_time, evidence_time, news_status, policy_news, require_nonhistorical_override,
    )
    from ..gir_core import news_materials
    from ..quote_sessions import CASH_QUOTE_SESSIONS
else:
    from gir_core.events import (
        INACTIVE_STATES, cutoff_time, evidence_time, news_status, policy_news, require_nonhistorical_override,
    )
    from gir_core import news_materials
    from quote_sessions import CASH_QUOTE_SESSIONS
from .factor_graph import saturate_intensity
from .non_equity_calendar import upcoming_events


def satellite_time_decay(
    age_days: float,
    half_life_days: float,
    *,
    pre_event_window_days: float = 21.0,
) -> float:
    """Strictly causal exponential decay with a 21-day pre-event catalyst ramp.

    Supports central-bank meeting windows up to 21 days ahead (e.g., BOJ 12/18, ECB 12/17,
    BOE 12/17 on 11/30) without being hard-zeroed at 14 days.
    """
    if half_life_days <= 0:
        return 1.0
    if age_days >= 0.0:
        return math.pow(0.5, age_days / half_life_days)
    days_until = -age_days
    if days_until > pre_event_window_days:
        return 0.0
    return 0.70 * math.exp(-days_until / 9.0)


_JP_MOF_ZONE_ZH: dict[str, str] = {
    "active_intervention_zone": "160+实盘干预高危区",
    "imminent_watch_159_160": "159–160临近警戒带",
    "normal": "常规区间",
}

SATELLITE_REGIONS: dict[str, dict[str, str]] = {
    "jp": {"order": "1", "title_zh": "日本股市（东证TOPIX / 日经225）", "short_zh": "日本"},
    "eu": {"order": "2", "title_zh": "欧洲股市（德国DAX / 法国CAC40 / 斯托克50 / 富时100）", "short_zh": "欧洲"},
    "kr": {"order": "3", "title_zh": "韩国股市（KOSPI / 中韩半导体）", "short_zh": "韩国"},
    "tw": {"order": "4", "title_zh": "中国台湾股市（台湾加权 / 台积电AI链）", "short_zh": "台湾"},
    "in": {"order": "5", "title_zh": "印度股市（Nifty 50 / 印度LOF与场外替代）", "short_zh": "印度"},
    "sa": {"order": "6", "title_zh": "沙特股市（富时沙特 / 520830油价双机制）", "short_zh": "沙特"},
}

# Nodes whose valuation effect belongs to the Macro / Sovereign-Rate / FX leg of the 3-leg bridge
MACRO_RATE_FX_NODES: frozenset[str] = frozenset(
    {
        "JP_BOJ_POLICY_JGB_CURVE",
        "JP_USDJPY_EXPORTER_TRANSLATION",
        "EU_ECB_BOE_RATE_PATH",
        "EU_SOVEREIGN_OAT_BUND_SPREAD",
        "EU_EUR_GBP_FX_TRANSLATION",
        "KR_BOK_HOUSEHOLD_DEBT",
        "TW_TWD_LIFER_FX_HEDGE",
        "IN_RBI_INR_LIQUIDITY",
        "IN_VALUATION_MEAN_REVERSION",
        "SA_SAR_USD_PEG_FED_PASSTHROUGH",
    }
)


@dataclass(frozen=True)
class RegionalFactorNode:
    """Single canonical bespoke Non-US regional causal factor node."""

    node_id: str
    region: str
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
    etf_betas: dict[str, float]
    is_stress_node: bool = False
    factor_graph_link: str | None = None  # Orthogonal cross-link to Ring 1/2 `factor_graph.py`


# All 35 Bespoke Regional Causal Factor Nodes (7 JP + 7 EU + 6 KR + 4 TW + 7 IN + 4 SA = 35)
REGIONAL_FACTOR_NODES: dict[str, RegionalFactorNode] = {
    # ==================== REGION 1: JAPAN (7 NODES) ====================
    "JP_BOJ_POLICY_JGB_CURVE": RegionalFactorNode(
        node_id="JP_BOJ_POLICY_JGB_CURVE",
        region="jp",
        name_zh="日本央行加息与日债收益率曲线(JGB>2.0%无序阈值)",
        mechanism_zh="BOJ鹰派加息与JGB长端熊陡压制日经225长久期科技估值并触发套息平仓；常规区间下东证大行享净息差对冲(-0.55)，但若JGB10Y>2.0%或20日飙升>25bp则无序跃升至-1.15",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=1.8,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.45,
        unit_vol_mult=0.22,
        unit_tail_skew=0.18,
        index_betas={"N225": -1.25, "TOPIX": -0.55},
        etf_betas={"513520": -1.25, "513800": -0.55},
        is_stress_node=True,
        factor_graph_link="JP_CARRY_BOJ_SHOCK",
    ),
    "JP_USDJPY_EXPORTER_TRANSLATION": RegionalFactorNode(
        node_id="JP_USDJPY_EXPORTER_TRANSLATION",
        region="jp",
        name_zh="日元汇率(出口盈利弹性 vs 未锁汇折损与≥160干预红线)",
        mechanism_zh="日元贬值通过出口盈利与风险偏好提振本币日股(日经+0.85/东证+0.60)，但未锁汇人民币/美元ETF同步承受-1.0倍外币折损(净贝塔-0.15/-0.40)；USD/JPY逼近或突破160时财务省实盘干预风险陡升",
        half_life_days=18.0,
        saturation_cap=2.0,
        unit_val_pct=1.6,
        unit_erp_bp=6.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.20,
        unit_vol_mult=0.14,
        unit_tail_skew=0.06,
        index_betas={"N225": 0.85, "TOPIX": 0.60},
        etf_betas={"513520": -0.15, "513800": -0.40},
        is_stress_node=False,
        factor_graph_link="JPY_WEAKNESS_TOURISM_COMPETITION",
    ),
    "JP_SHUNTO_WAGE_CONSUMPTION": RegionalFactorNode(
        node_id="JP_SHUNTO_WAGE_CONSUMPTION",
        region="jp",
        name_zh="日本春斗薪资增长与内需温和再通胀",
        mechanism_zh="春斗名义加薪与实际工资转正支撑日本内需服务定价权与银行信贷需求，显著利好内需权重更高的东证TOPIX",
        half_life_days=45.0,
        saturation_cap=1.8,
        unit_val_pct=2.0,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=0.06,
        unit_tail_skew=0.08,
        index_betas={"N225": 0.45, "TOPIX": 0.95},
        etf_betas={"513520": 0.45, "513800": 0.95},
    ),
    "JP_TSE_PBR1_GOVERNANCE_BUYBACK": RegionalFactorNode(
        node_id="JP_TSE_PBR1_GOVERNANCE_BUYBACK",
        region="jp",
        name_zh="东证PBR<1公司治理改革、交叉持股解绑与创纪录回购",
        mechanism_zh="东证资本成本披露、险企/大行交叉持股清退与高回购率结构性抬升东证TOPIX公平市净率中枢(1.15x→1.40x)",
        half_life_days=60.0,
        saturation_cap=1.8,
        unit_val_pct=2.4,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.05,
        unit_tail_skew=0.10,
        index_betas={"N225": 0.35, "TOPIX": 1.20},
        etf_betas={"513520": 0.35, "513800": 1.20},
    ),
    "JP_GPIF_LIFER_ROTATION": RegionalFactorNode(
        node_id="JP_GPIF_LIFER_ROTATION",
        region="jp",
        name_zh="GPIF四等分再平衡与日本寿险股债切换资金流",
        mechanism_zh="GPIF 25%权益目标偏离触发机械调仓，叠加日债30Y逼近寿险负债匹配门槛引发国内机构买盘/卖盘轮动",
        half_life_days=21.0,
        saturation_cap=1.6,
        unit_val_pct=1.4,
        unit_erp_bp=6.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=0.95,
        unit_vol_mult=0.08,
        unit_tail_skew=0.05,
        index_betas={"N225": 0.65, "TOPIX": 0.85},
        etf_betas={"513520": 0.65, "513800": 0.85},
    ),
    "JP_SEMI_AI_CAPEX_CYCLE": RegionalFactorNode(
        node_id="JP_SEMI_AI_CAPEX_CYCLE",
        region="jp",
        name_zh="全球AI与半导体设备(SPE)资本开支周期",
        mechanism_zh="爱德万测试、东京电子、迪思科与软银在价格加权日经225占比超22%，对隔夜费城半导体SOX与台韩科技高度敏感",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_val_pct=2.2,
        unit_erp_bp=6.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.60,
        unit_vol_mult=0.15,
        unit_tail_skew=0.08,
        index_betas={"N225": 1.35, "TOPIX": 0.55},
        etf_betas={"513520": 1.35, "513800": 0.55},
        factor_graph_link="US_TECH_AI_CAPEX",
    ),
    "JP_CN_CONNECT_IOPV_FX_DRAG": RegionalFactorNode(
        node_id="JP_CN_CONNECT_IOPV_FX_DRAG",
        region="jp",
        name_zh="中日互通QDII二级折溢价、额度稀缺与双层费率摩擦",
        mechanism_zh="价格层面折溢价由direct_shock haircut_pct单次计入；本节点仅驱动短线溢价均值回归漂移、波动放大与左尾偏度（杜绝重复扣减估值）",
        half_life_days=5.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=0.90,
        unit_vol_mult=0.14,
        unit_tail_skew=0.10,
        index_betas={},
        etf_betas={"513520": -1.0, "513800": -1.0},
        is_stress_node=True,
        factor_graph_link="ETF_QDII_PREMIUM_HALT",
    ),
    # ==================== REGION 2: EUROPE (7 NODES) ====================
    "EU_ECB_BOE_RATE_PATH": RegionalFactorNode(
        node_id="EU_ECB_BOE_RATE_PATH",
        region="eu",
        name_zh="欧央行(ECB)与英央行(BOE)鹰派加息定价与利率路径",
        mechanism_zh="实收的政策利率意外只影响已核适用资产和期限；显式议息情景单独计算",
        half_life_days=16.0,
        saturation_cap=2.0,
        unit_val_pct=1.7,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=0.16,
        unit_tail_skew=0.10,
        index_betas={"GDAXI": -0.95, "FCHI": -0.90, "STOXX50E": -1.00, "FTSE": -0.75},
        etf_betas={"159561": -0.95, "513030": -0.95, "513080": -0.90, "VGK": -0.90},
        is_stress_node=True,
        factor_graph_link="EU_UK_GLOBAL_CB_RATES",
    ),
    "EU_SOVEREIGN_OAT_BUND_SPREAD": RegionalFactorNode(
        node_id="EU_SOVEREIGN_OAT_BUND_SPREAD",
        region="eu",
        name_zh="法德主权国债利差(OAT-Bund>70bp财政压力开关)",
        mechanism_zh="法国财政赤字与标普负面展望推阔OAT-Bund 10Y利差(>70bp警报/>95bp危机)，直接冲击法国银行(BNP/SG/AXA)与CAC40/513080，德国Bund具避险缓冲",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=2.0,
        unit_erp_bp=18.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.16,
        unit_tail_skew=0.14,
        index_betas={"GDAXI": -0.30, "FCHI": -1.30, "STOXX50E": -0.75, "FTSE": -0.15},
        etf_betas={"159561": -0.30, "513030": -0.30, "513080": -1.30, "VGK": -0.55},
        is_stress_node=True,
    ),
    "EU_TTF_GAS_ENERGY_SHOCK": RegionalFactorNode(
        node_id="EU_TTF_GAS_ENERGY_SHOCK",
        region="eu",
        name_zh="欧洲TTF天然气与原油能源危机冲击(>€40/MWh毛利折价)",
        mechanism_zh="欧洲TTF气价飙升(高于€40/MWh)与高油价重创德国化工/汽车/制造利润(DAX -1.25)，而富时100因壳牌/BP能源权重具显著天然对冲(FTSE -0.25)",
        half_life_days=20.0,
        saturation_cap=2.0,
        unit_val_pct=2.2,
        unit_erp_bp=16.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.60,
        unit_vol_mult=0.20,
        unit_tail_skew=0.16,
        index_betas={"GDAXI": -1.25, "FCHI": -0.85, "STOXX50E": -1.10, "FTSE": -0.25},
        etf_betas={"159561": -1.25, "513030": -1.25, "513080": -0.85, "VGK": -0.80},
        is_stress_node=True,
        factor_graph_link="EU_ENERGY_GRID_STIMULUS",
    ),
    "EU_DE_FISCAL_BRAKE_DEFENSE_GRID": RegionalFactorNode(
        node_id="EU_DE_FISCAL_BRAKE_DEFENSE_GRID",
        region="eu",
        name_zh="德国债务刹车改革、欧盟防务扩军与电网电气化资本开支",
        mechanism_zh="德国财政松绑与欧盟防务/电网更新直接提振SAP、西门子、西门子能源、莱茵金属、施耐德与空客盈利周期",
        half_life_days=45.0,
        saturation_cap=1.8,
        unit_val_pct=2.2,
        unit_erp_bp=9.0,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.08,
        unit_tail_skew=0.08,
        index_betas={"GDAXI": 1.30, "FCHI": 0.85, "STOXX50E": 1.05, "FTSE": 0.45},
        etf_betas={"159561": 1.30, "513030": 1.30, "513080": 0.85, "VGK": 0.90},
    ),
    "EU_CHINA_LUXURY_AUTO_DEMAND": RegionalFactorNode(
        node_id="EU_CHINA_LUXURY_AUTO_DEMAND",
        region="eu",
        name_zh="中国高端消费与工业景气对法国奢侈品/德国汽车外溢",
        mechanism_zh="中国消费与工业利润回暖直接驱动法国奢侈品(LVMH/爱马仕/欧莱雅/开云约占CAC40 22%)及德国汽车机械订单",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=2.0,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.30,
        unit_vol_mult=0.09,
        unit_tail_skew=0.06,
        index_betas={"GDAXI": 1.05, "FCHI": 1.35, "STOXX50E": 1.10, "FTSE": 0.40},
        etf_betas={"159561": 1.05, "513030": 1.05, "513080": 1.35, "VGK": 0.85},
        factor_graph_link="CN_MACRO_PMI_PROFIT",
    ),
    "EU_EUR_GBP_FX_TRANSLATION": RegionalFactorNode(
        node_id="EU_EUR_GBP_FX_TRANSLATION",
        region="eu",
        name_zh="欧元/英镑汇兑分化(跨国本币营收利好 vs 美元/人民币折损)",
        mechanism_zh="欧镑走弱利好富时/DAX/CAC跨国企业本币折算营收，但对未锁汇人民币QDII(159561/513030/513080)与美元离岸VGK形成显著净汇兑拖累",
        half_life_days=15.0,
        saturation_cap=1.8,
        unit_val_pct=1.6,
        unit_erp_bp=5.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.15,
        unit_vol_mult=0.10,
        unit_tail_skew=0.04,
        index_betas={"GDAXI": 0.45, "FCHI": 0.40, "STOXX50E": 0.45, "FTSE": 0.75},
        etf_betas={"159561": -0.55, "513030": -0.55, "513080": -0.60, "VGK": -0.65},
    ),
    "EU_US_TARIFF_AUTO_PHARMA": RegionalFactorNode(
        node_id="EU_US_TARIFF_AUTO_PHARMA",
        region="eu",
        name_zh="美国对欧汽车、机械、烈酒与医药(232/对等)关税威胁",
        mechanism_zh="美国关税壁垒直接压缩德国整车/工业机械与欧洲医药(诺和诺德/罗氏/诺华/赛诺菲)对美毛利率",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.1,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.15,
        unit_tail_skew=0.12,
        index_betas={"GDAXI": -1.20, "FCHI": -0.85, "STOXX50E": -0.95, "FTSE": -0.55},
        etf_betas={"159561": -1.20, "513030": -1.20, "513080": -0.85, "VGK": -0.85},
        is_stress_node=True,
        factor_graph_link="EU_TARIFF_CBAM",
    ),
    # ==================== REGION 3: SOUTH KOREA (6 NODES) ====================
    "KR_STABILIZATION_VALUEUP_NPS": RegionalFactorNode(
        node_id="KR_STABILIZATION_VALUEUP_NPS",
        region="kr",
        name_zh="韩国平准基金、企业Value-Up治理改革与国民年金(NPS)托市",
        mechanism_zh="韩国稳市基金、卖空监管与Value-Up税收激励改善韩国折价(Korea Discount)并抬升机构净买入",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_val_pct=2.1,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.45,
        unit_vol_mult=0.12,
        unit_tail_skew=0.12,
        index_betas={"KS11": 1.15},
        etf_betas={"513310": 0.65},
        factor_graph_link="KR_STABILIZATION_EM_FLOW",
    ),
    "KR_HBM_DRAM_NAND_CYCLE": RegionalFactorNode(
        node_id="KR_HBM_DRAM_NAND_CYCLE",
        region="kr",
        name_zh="三星/SK海力士HBM高带宽存储与DRAM/NAND景气周期",
        mechanism_zh="三星与海力士合计占KOSPI约30–35%且占513310中韩半导体约50%，HBM3E/HBM4与存储ASP主导盈利弹性",
        half_life_days=21.0,
        saturation_cap=2.2,
        unit_val_pct=2.8,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=1.10,
        unit_drift_20d_pct=2.10,
        unit_vol_mult=0.22,
        unit_tail_skew=0.12,
        index_betas={"KS11": 1.40},
        etf_betas={"513310": 1.55},
        factor_graph_link="US_TECH_AI_CAPEX",
    ),
    "KR_EXPORT_10D_20D_KRW": RegionalFactorNode(
        node_id="KR_EXPORT_10D_20D_KRW",
        region="kr",
        name_zh="韩国海关10日/20日高频出口数据与韩元汇率冲击",
        mechanism_zh="每月11日与21日发布的韩国旬度出口是全球最快工业景气指标，韩元贬值收紧外资敞口并放大出口链波动",
        half_life_days=18.0,
        saturation_cap=1.8,
        unit_val_pct=1.9,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.70,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.14,
        unit_tail_skew=0.08,
        index_betas={"KS11": 1.10},
        etf_betas={"513310": 0.95},
        factor_graph_link="KR_TRADE_BELLWETHER",
    ),
    "KR_CHINA_INDUSTRY_RIVALRY": RegionalFactorNode(
        node_id="KR_CHINA_INDUSTRY_RIVALRY",
        region="kr",
        name_zh="中韩在电池、造船、石化与成熟制程存储的全球份额博弈",
        mechanism_zh="中国同行份额扩张压制LG新能源/三星SDI、韩企石化与传统DRAM盈利(与A股符号相反)，513310因50/50对冲显著钝化",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.0,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=0.10,
        unit_tail_skew=0.06,
        index_betas={"KS11": -0.85},
        etf_betas={"513310": -0.20},
        is_stress_node=True,
        factor_graph_link="KR_INDUSTRY_COMPETITION",
    ),
    "KR_BOK_HOUSEHOLD_DEBT": RegionalFactorNode(
        node_id="KR_BOK_HOUSEHOLD_DEBT",
        region="kr",
        name_zh="韩国央行(BOK)利率约束与高居民杠杆/首尔地产掣肘",
        mechanism_zh="居民债务超GDP 100%及韩元保卫战限制韩国央行降息空间，推高KTB 10Y贴现率并压制内需金融估值",
        half_life_days=25.0,
        saturation_cap=1.6,
        unit_val_pct=1.5,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.00,
        unit_vol_mult=0.10,
        unit_tail_skew=0.08,
        index_betas={"KS11": -0.75},
        etf_betas={"513310": -0.40},
        is_stress_node=True,
    ),
    "KR_MSCI_DM_WATCHLIST_STATUS": RegionalFactorNode(
        node_id="KR_MSCI_DM_WATCHLIST_STATUS",
        region="kr",
        name_zh="MSCI年度市场分类审查(发达市场观察名单升级催化)",
        mechanism_zh="外汇交易时长改革、卖空审计系统完善与英文披露推进若触发MSCI发达市场观察名单，将带来长线被动配置重估",
        half_life_days=45.0,
        saturation_cap=1.6,
        unit_val_pct=2.0,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.30,
        unit_vol_mult=0.09,
        unit_tail_skew=0.10,
        index_betas={"KS11": 0.90},
        etf_betas={"513310": 0.45},
    ),
    # ==================== REGION 4: TAIWAN (4 NODES) ====================
    "TW_TSMC_ODM_MONTHLY_REV_COWOS": RegionalFactorNode(
        node_id="TW_TSMC_ODM_MONTHLY_REV_COWOS",
        region="tw",
        name_zh="台积电(占权35%)与AI服务器ODM每月10日法定月度营收及CoWoS产能",
        mechanism_zh="每月10日前台湾证交所强制披露台积电/鸿海/广达/纬创/联发科月度营收，构成全球最高频的AI硬需求验证窗口",
        half_life_days=21.0,
        saturation_cap=2.2,
        unit_val_pct=2.8,
        unit_erp_bp=10.0,
        unit_drift_5d_pct=1.05,
        unit_drift_20d_pct=2.05,
        unit_vol_mult=0.20,
        unit_tail_skew=0.10,
        index_betas={"TWII": 1.45},
        etf_betas={},
        factor_graph_link="TW_TECH_SUPPLY_CHAIN",
    ),
    "TW_US_HYPERSCALER_SOX_CAPEX": RegionalFactorNode(
        node_id="TW_US_HYPERSCALER_SOX_CAPEX",
        region="tw",
        name_zh="北美云厂AI资本开支与隔夜费城半导体(SOX)高弹性传导",
        mechanism_zh="实证隔夜r(TWII_t, SOX_{t-1})=+0.57，微软/Meta/谷歌/亚马逊资本开支与英伟达听证会直接牵动台湾电子链定价",
        half_life_days=15.0,
        saturation_cap=2.2,
        unit_val_pct=2.5,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=1.00,
        unit_drift_20d_pct=1.90,
        unit_vol_mult=0.22,
        unit_tail_skew=0.10,
        index_betas={"TWII": 1.35},
        etf_betas={},
        factor_graph_link="US_TECH_AI_CAPEX",
    ),
    "TW_TWD_LIFER_FX_HEDGE": RegionalFactorNode(
        node_id="TW_TWD_LIFER_FX_HEDGE",
        region="tw",
        name_zh="台湾寿险海外美债美元/台币避险成本(SOFR-CBC利差)挤压",
        mechanism_zh="台湾寿险持有逾7000亿美元海外债，SOFR与台湾央行利差高企推升NDF避险成本并放大台币急升时的资金回撤波动",
        half_life_days=20.0,
        saturation_cap=1.6,
        unit_val_pct=1.5,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=0.95,
        unit_vol_mult=0.12,
        unit_tail_skew=0.08,
        index_betas={"TWII": -0.65},
        etf_betas={},
        is_stress_node=True,
        factor_graph_link="US_REAL_RATE_SHOCK",
    ),
    "TW_STRAIT_GEOPOLITICAL_ERP": RegionalFactorNode(
        node_id="TW_STRAIT_GEOPOLITICAL_ERP",
        region="tw",
        name_zh="台海地缘安全折价与TSM美股ADR溢价晴雨表(尖锐左尾偏度)",
        mechanism_zh="周边军事摩擦与美方芯片出口审查推升结构性地缘风险溢价(+1.5%至+2.5%)并赋予台股显著左尾风险(-0.30偏度)",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=2.6,
        unit_erp_bp=28.0,
        unit_drift_5d_pct=1.15,
        unit_drift_20d_pct=2.10,
        unit_vol_mult=0.30,
        unit_tail_skew=0.30,
        index_betas={"TWII": -1.40},
        etf_betas={},
        is_stress_node=True,
        factor_graph_link="TW_STRAIT_GEOPOLITICS",
    ),
    # ==================== REGION 5: INDIA (7 NODES) ====================
    "IN_RBI_INR_LIQUIDITY": RegionalFactorNode(
        node_id="IN_RBI_INR_LIQUIDITY",
        region="in",
        name_zh="印度央行(RBI)利率、银行体系流动性与卢比汇率防守",
        mechanism_zh="RBI货币政策会议(12/02前瞻波动)、CRR与卢比防守直接约束印度10Y国债(G-Sec)与未锁汇印度基金汇兑收益",
        half_life_days=18.0,
        saturation_cap=1.8,
        unit_val_pct=1.6,
        unit_erp_bp=12.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.15,
        unit_vol_mult=0.14,
        unit_tail_skew=0.10,
        index_betas={"NSEI": -0.85},
        etf_betas={"164824": -0.95},
        is_stress_node=True,
    ),
    "IN_BRENT_OIL_IMPORT_BILL": RegionalFactorNode(
        node_id="IN_BRENT_OIL_IMPORT_BILL",
        region="in",
        name_zh="印度原油高进口依赖(布伦特>$85/桶非线性经常账户拖累)",
        mechanism_zh="印度原油进口依赖超85%，布油每高于$85/桶上涨$10即扩大经常账户赤字约0.4% GDP并推高通胀、挤压炼化与汽车毛利",
        half_life_days=20.0,
        saturation_cap=2.0,
        unit_val_pct=2.0,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.14,
        unit_tail_skew=0.12,
        index_betas={"NSEI": -1.15},
        etf_betas={"164824": -1.15},
        is_stress_node=True,
        factor_graph_link="RESOURCE_SUPPLY_SHOCK",
    ),
    "IN_DOMESTIC_SIP_VS_FII_FLOW": RegionalFactorNode(
        node_id="IN_DOMESTIC_SIP_VS_FII_FLOW",
        region="in",
        name_zh="印度本土月度定投(SIP约30亿美元/月)对冲外资(FII)净流出",
        mechanism_zh="持续性的国内共同基金SIP结构性买盘为Nifty 50构筑低波动底仓，缓冲美债走高时的FII阶段性撤离",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=1.8,
        unit_erp_bp=9.0,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.20,
        unit_vol_mult=-0.06,  # Structural SIP bid dampens realized volatility
        unit_tail_skew=0.08,
        index_betas={"NSEI": 1.05},
        etf_betas={"164824": 0.95},
    ),
    "IN_VALUATION_MEAN_REVERSION": RegionalFactorNode(
        node_id="IN_VALUATION_MEAN_REVERSION",
        region="in",
        name_zh="印度Nifty50高估值非线性均值回归刹车(PE>22.5x警戒)",
        mechanism_zh="静态估值惩罚归口于印度基准估值模型的1.5倍PE刹车；本节点专司PE>22.5x后的远期收益漂移收窄、波动放大与左尾偏度（零重复计值）",
        half_life_days=60.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.12,
        unit_tail_skew=0.15,
        index_betas={"NSEI": -1.20},
        etf_betas={"164824": -1.20},
        is_stress_node=True,
    ),
    "IN_MONSOON_RURAL_INFRA_CAPEX": RegionalFactorNode(
        node_id="IN_MONSOON_RURAL_INFRA_CAPEX",
        region="in",
        name_zh="印度季风降雨、农村消费通胀与联邦基建资本开支",
        mechanism_zh="西南季风决定占CPI 45%的食品通胀与农村消费，联邦政府约3.4% GDP基建资本开支支撑工程、银行与水泥盈利",
        half_life_days=45.0,
        saturation_cap=1.6,
        unit_val_pct=1.7,
        unit_erp_bp=6.0,
        unit_drift_5d_pct=0.40,
        unit_drift_20d_pct=1.10,
        unit_vol_mult=0.07,
        unit_tail_skew=0.06,
        index_betas={"NSEI": 0.85},
        etf_betas={"164824": 0.80},
    ),
    "IN_CHINA_EM_ROTATION": RegionalFactorNode(
        node_id="IN_CHINA_EM_ROTATION",
        region="in",
        name_zh="中国/港股与印度在新兴市场资金池的权重跷跷板",
        mechanism_zh="主动EM基金在中港反弹时系统性减配高估印度腾挪仓位；实证与沪深300/SPX近零相关，具组合分散价值",
        half_life_days=20.0,
        saturation_cap=1.6,
        unit_val_pct=1.5,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.05,
        unit_vol_mult=0.08,
        unit_tail_skew=0.06,
        index_betas={"NSEI": -0.80},
        etf_betas={"164824": -0.80},
        factor_graph_link="EM_INDIA_FLOW_SUBSTITUTION",
    ),
    "IN_164824_LOF_DELISTING_PREMIUM": RegionalFactorNode(
        node_id="IN_164824_LOF_DELISTING_PREMIUM",
        region="in",
        name_zh="164824印度LOF退出安排征求意见的压力情景",
        mechanism_zh="双层费归口基础费率拖累、退市折价由haircut_pct单次计入；本节点专司退市与限购引发的漂移压制、波动放大与左尾偏度（杜绝三重计值）",
        half_life_days=5.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.22,
        unit_tail_skew=0.18,
        index_betas={},
        etf_betas={"164824": -1.25},
        is_stress_node=True,
        factor_graph_link="ETF_QDII_PREMIUM_HALT",
    ),
    # ==================== REGION 6: SAUDI ARABIA (4 NODES) ====================
    "SA_BRENT_FISCAL_BREAKEVEN_REGIME": RegionalFactorNode(
        node_id="SA_BRENT_FISCAL_BREAKEVEN_REGIME",
        region="sa",
        name_zh="沙特油价双机制开关(常规需求拉动+0.85 vs 海湾战事航运受阻-0.55)",
        mechanism_zh="IMF财政盈亏油价约$90–96/桶：机制A(需求拉动/OPEC+控产)油价上涨改善财政与阿美分红(+0.85)；机制B(霍尔木兹/中东战事航运保费超货值1/3)油价飙升反转为区域风险折价(-0.55，实证5日r=-0.309)",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=2.3,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.55,
        unit_vol_mult=0.18,
        unit_tail_skew=0.14,
        # Default Regime A beta (+0.85); dynamically flipped to -0.55 under Regime B!
        index_betas={"TASI": 0.85},
        etf_betas={"520830": 0.85},
        is_stress_node=False,
        factor_graph_link="GLOBAL_SHIPPING_CHOKEPOINT",
    ),
    "SA_SAR_USD_PEG_FED_PASSTHROUGH": RegionalFactorNode(
        node_id="SA_SAR_USD_PEG_FED_PASSTHROUGH",
        region="sa",
        name_zh="沙特里亚尔3.75硬盯住美元(美联储利率1:1传导)",
        mechanism_zh="SAMA机械跟随美联储维持高SAIBOR，直接挤压占富时沙特权重>40%的拉吉希/沙特国家银行估值（人民币升值汇兑折损由境内QDII渠道层独立核算，不混入本节点）",
        half_life_days=18.0,
        saturation_cap=2.0,
        unit_val_pct=1.9,
        unit_erp_bp=14.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.14,
        unit_tail_skew=0.10,
        index_betas={"TASI": -1.05},
        etf_betas={"520830": -1.25},
        is_stress_node=True,
        factor_graph_link="US_REAL_RATE_SHOCK",
    ),
    "SA_VISION2030_PIF_CAPEX": RegionalFactorNode(
        node_id="SA_VISION2030_PIF_CAPEX",
        region="sa",
        name_zh="沙特2030愿景非油GDP转型与PIF大型项目资本开支",
        mechanism_zh="旅游、AI数据中心与非油PMI扩张提供长期增长支点，但需权衡PIF项目排期与阿美二次配售筹码供给压力",
        half_life_days=45.0,
        saturation_cap=1.6,
        unit_val_pct=1.8,
        unit_erp_bp=8.0,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.15,
        unit_vol_mult=0.08,
        unit_tail_skew=0.06,
        index_betas={"TASI": 0.90},
        etf_betas={"520830": 0.85},
        factor_graph_link="MIDEAST_SWF_CAPITAL_ORDERS",
    ),
    "SA_SUN_THU_2HOP_CALENDAR_FRICTION": RegionalFactorNode(
        node_id="SA_SUN_THU_2HOP_CALENDAR_FRICTION",
        region="sa",
        name_zh="520830三重结构摩擦(周日至周四错位跳空+1.77%双层费+沪港两跳)",
        mechanism_zh="双层费归口基础费率拖累、错位摩擦由haircut_pct单次计入；本节点专司周日跳空与两跳流动性引发的波动放大与短线漂移（杜绝重复扣减）",
        half_life_days=5.0,
        saturation_cap=2.0,
        unit_val_pct=0.0,
        unit_erp_bp=0.0,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.00,
        unit_vol_mult=0.15,
        unit_tail_skew=0.10,
        index_betas={},
        etf_betas={"520830": -1.00},
        is_stress_node=True,
        factor_graph_link="ETF_QDII_PREMIUM_HALT",
    ),
}

assert len(REGIONAL_FACTOR_NODES) == 35, f"Expected 35 regional nodes, got {len(REGIONAL_FACTOR_NODES)}"


def _parse_iso_date(raw: Any, fallback: date) -> date:
    if not raw:
        return fallback
    s = str(raw).strip()[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return fallback


def _series_return_pct(series: dict[str, Any], kid: str, lookback: int) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    closes = [
        float(b[4])
        for b in bars
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
    ]
    if len(closes) <= lookback:
        return None
    base = closes[-(lookback + 1)]
    last = closes[-1]
    return (last / base - 1.0) * 100.0 if base > 0 else None


def _empirical_5d_corr(
    series_a: list[list[Any]],
    series_b: list[list[Any]],
    *,
    max_days: int = 140,
) -> float | None:
    """Compute empirical Pearson correlation of overlapping 5-session log returns across two K-line series."""
    map_a = {
        str(b[0])[:10]: float(b[4])
        for b in series_a
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
    }
    map_b = {
        str(b[0])[:10]: float(b[4])
        for b in series_b
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
    }
    common = sorted(set(map_a) & set(map_b))[-max_days:]
    if len(common) < 20:
        return None
    ra: list[float] = []
    rb: list[float] = []
    for i in range(5, len(common)):
        d0, d1 = common[i - 5], common[i]
        ra.append(math.log(map_a[d1] / map_a[d0]))
        rb.append(math.log(map_b[d1] / map_b[d0]))
    n = len(ra)
    if n < 15:
        return None
    ma = sum(ra) / n
    mb = sum(rb) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    da = math.sqrt(sum((x - ma) ** 2 for x in ra))
    db = math.sqrt(sum((y - mb) ** 2 for y in rb))
    if da <= 1e-12 or db <= 1e-12:
        return None
    return round(num / (da * db), 3)


def resolve_saudi_oil_regime(
    *,
    brent_usd: float | None,
    vix_close: float | None,
    ttf_gas_eur: float | None,
    shipping_news_detected: bool,
    empirical_5d_corr: float | None,
    shipping_chokepoint_override: bool | None = None,
) -> dict[str, Any]:
    """Resolve Saudi Arabia Regime A (demand-pull +0.85) vs Regime B (Gulf war/chokepoint -0.55)."""
    if shipping_chokepoint_override is not None:
        is_regime_b = bool(shipping_chokepoint_override)
        reasons = ["显式情景开关覆盖"]
    else:
        reasons = []
        score = 0
        if shipping_news_detected:
            score += 2
            reasons.append("产油国/海运官方公报确认运费与保费超过货值三分之一或航运咽喉受阻")
        if empirical_5d_corr is not None and empirical_5d_corr <= -0.10:
            score += 2
            reasons.append(f"520830与布伦特5日滚动实证相关系数转负(r={empirical_5d_corr:+.3f})")
        if (vix_close is not None and vix_close >= 22.0) and (
            (brent_usd is not None and brent_usd >= 88.0)
            or (ttf_gas_eur is not None and ttf_gas_eur >= 50.0)
        ):
            score += 1
            reasons.append(
                f"避险压力与能源危机共振(VIX={vix_close:.1f}, Brent=${brent_usd or 0:.1f}, TTF=€{ttf_gas_eur or 0:.1f})"
            )
        is_regime_b = score >= 2

    if is_regime_b:
        return {
            "regime": "regime_b_war_chokepoint",
            "regime_zh": "机制B · 油价与沙特股市负相关情景",
            "oil_beta": -0.55,
            "is_negative_oil_beta": True,
            "empirical_5d_corr_520830_brent": empirical_5d_corr,
            "shipping_news_detected": shipping_news_detected,
            "evidence_zh": "；".join(reasons),
        }
    return {
        "regime": "regime_a_demand_pull",
        "regime_zh": "机制A · 需求拉动/OPEC+有序控产（油价与沙特股市正相关）",
        "oil_beta": 0.85,
        "is_negative_oil_beta": False,
        "empirical_5d_corr_520830_brent": empirical_5d_corr,
        "shipping_news_detected": shipping_news_detected,
        "evidence_zh": "当前模型输入未达到切换条件，按需求拉动情景估计油价敞口。",
    }


def _classify_satellite_news_or_event(
    item: dict[str, Any],
    as_of_date: date,
    *,
    is_scheduled_event: bool,
    primary_digest: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Map a policy brief or upcoming calendar event onto the 35 Non-US regional nodes.

    Returns `(shocks, shipping_chokepoint_hit)`.
    Upcoming scheduled events strictly emit `vol_only=True` (zero directional hallucination!).
    """
    title = str(item.get("headline") or item.get("title") or item.get("event") or "").strip()
    summary = str(
        item.get("summary") or item.get("expected_consensus") or item.get("market_transmission") or ""
    ).strip()
    impact = str(item.get("market_impact") or "").strip()
    region = str(item.get("region") or "").upper().strip()
    tier = str(item.get("impact_tier") or "P1").upper().strip()
    tier_w = 1.15 if tier == "P0" else (0.95 if tier == "P1" else 0.70)
    src_id = str(item.get("id") or item.get("event_id") or title[:24])

    item_date = _parse_iso_date(
        item.get("date_cst") or item.get("date") or item.get("published_at"),
        as_of_date,
    )
    age_days = float((as_of_date - item_date).days)

    # Drop elapsed scheduled calendar placeholders (>0d old) and stale briefs (>35d old)
    if is_scheduled_event and age_days > 0.0:
        return [], False
    if is_scheduled_event and age_days < -21.0:
        return [], False
    status = news_status(item)
    if status in INACTIVE_STATES or (not is_scheduled_event and not 0.0 <= age_days <= 35.0):
        return [], False
    verified_observation = (
        primary_digest is not None and not is_scheduled_event
        and status in {"confirmed", "effective"}
        and item.get("source_kind") in {"authority", "issuer", "exchange"}
    )

    # For scheduled calendar events, match strictly against `title` ONLY (prevents cross-references
    # in `expected_consensus` / `market_transmission` on NFP/CPI/Shutdown from polluting TW/SA nodes!)
    text = title if is_scheduled_event else f"{title} {summary} {impact}"
    text_l = text.lower()
    shocks: list[dict[str, Any]] = []

    exposures = (item.get("exposures") or ()) if verified_observation else ()

    def matching_exposures(targets, direction):
        candidates = {}
        for row in exposures:
            code = row["instrument_id"].rsplit(":", 1)[-1].removeprefix("idx_")
            if code in targets:
                candidates.setdefault(code, []).append(row)
        return [row for rows in candidates.values() if {row["direction"] for row in rows} == {direction} for row in rows]

    shipping_topic = re.search(r"国际海运和能源设施安全|霍尔木兹|红海|航运咽喉|hormuz|shipping chokepoint|war risk insurance", text_l)
    shipping_stress = re.search(r"航运.{0,12}(?:受阻|中断)|封锁.{0,12}(?:航道|航道受阻)|运费与保险.{0,12}(?:超过|高于)三分之一", text_l)
    shipping_recovery = re.search(r"恢复(?:正常|通航)|航运.{0,8}恢复|保费.{0,8}回落|解除封锁", text_l)
    shipping_targets = matching_exposures({"TASI", "520830", "02830"}, "down")
    shipping_hit = bool(shipping_topic and shipping_stress and not shipping_recovery and shipping_targets)

    def _emit(
        node_id: str,
        raw_intensity: float,
        reason_zh: str,
        dedup_bucket: str,
        *,
        force_vol_only: bool = False,
        target_exposures: list[dict[str, Any]] | None = None,
    ) -> None:
        node = REGIONAL_FACTOR_NODES.get(node_id)
        if not node:
            return
        decay = satellite_time_decay(age_days, node.half_life_days, pre_event_window_days=21.0)
        if decay <= 0.01:
            return
        eff_vol_only = bool(force_vol_only or not target_exposures)
        eff_i = abs(raw_intensity) if eff_vol_only else raw_intensity
        shock = {
                "node_id": node_id,
                "intensity": round(eff_i * tier_w * decay, 3),
                "source_type": "scheduled_event" if is_scheduled_event else "news_brief",
                "source_id": src_id,
                "age_days": age_days,
                "title_zh": title[:60],
                "detail_zh": reason_zh,
                "dedup_bucket": dedup_bucket,
                "vol_only": eff_vol_only,
        }
        if not eff_vol_only:
            shock.update(exposures=target_exposures, known_at=evidence_time(item).isoformat(),
                         expires_at=item["effect"]["expires_at"],
                         primary_sha256=primary_digest, revision=item["revision"], source_url=item["source_url"])
        shocks.append(shock)

    def _emit_policy_move(node_id, strength, reason_zh, bucket, targets):
        # A policy announcement can include the word “hike” even when rates were held.
        # Use the numerical surprise and an explicit exposure before assigning a sign.
        surprise = item.get("surprise") if verified_observation else None
        actual = item.get("actual")
        rate_unit = actual.get("unit") if isinstance(actual, dict) else None
        publisher = (urlsplit(item.get("source_url") or "").hostname or "").removeprefix("www.")
        authority = {
            "jp_boj_policy": {"boj.or.jp"}, "eu_cb_policy": {"ecb.europa.eu", "bankofengland.co.uk"},
            "in_rbi_policy": {"rbi.org.in"},
        }[bucket]
        if publisher == "bankofengland.co.uk":
            targets = targets & {"FTSE"}
        elif publisher == "ecb.europa.eu":
            targets = targets - {"FTSE"}
        if (surprise and item.get("source_kind") == "authority"
                and publisher in authority
                and rate_unit in {"bp", "bps", "%", "percentage_points", "基点", "百分点"}):
            implied_direction = "down" if surprise > 0 else "up"
            scoped = matching_exposures(targets, implied_direction)
            if scoped:
                _emit(node_id, strength, reason_zh, bucket, target_exposures=scoped)
                return
        _emit(node_id, strength, "观察公告带来的政策不确定性，等待明确的利率意外与标的暴露。", bucket, force_vol_only=True)

    # --- Region 1: Japan ---
    if region == "JP" or re.search(r"日本银行|日本央行|植田|日债|财务省|外汇干预|春斗|东证|boj|jgb|usdjpy|shunto", text_l):
        if re.search(r"外汇干预额为零|外汇干预|intervention", text_l):
            if re.search(r"为零|zero|未干预", text_l) and not is_scheduled_event:
                _emit(
                    "JP_USDJPY_EXPORTER_TRANSLATION",
                    0.45,
                    "日本财务省月度外汇干预额为零，短期容忍日元弱势但逼近160红线警惕陡增",
                    "jp_mof_fx",
                )
            elif re.search(r"实盘干预|买入日元|抛售美元|intervene", text_l):
                _emit(
                    "JP_USDJPY_EXPORTER_TRANSLATION",
                    -1.25,
                    "财务省干预汇市拉升日元，冲击日本出口商本币盈利并触发套息平仓",
                    "jp_mof_fx",
                )
        if re.search(r"货币政策决议|议息|利率决议|讲话|演讲|植田|boj", text_l):
            if is_scheduled_event:
                bkt = "jp_boj_rate_decision" if re.search(r"货币政策决议|议息|利率决议", text_l) else "jp_boj_speech_event"
                _emit("JP_BOJ_POLICY_JGB_CURVE", 0.90, "日本央行议息/总裁讲话窗口临近，显著放大日股与日元双向波动", bkt, force_vol_only=True)
            elif re.search(r"列入.{0,6}日程|日程列明", text_l) and age_days >= 1.0:
                pass  # Pre-speech calendar notice superseded by published full-text speech brief
            elif re.search(r"名古屋.*讲话|讲话全文|讲话材料", text_l):
                _emit("JP_BOJ_POLICY_JGB_CURVE", 0.55, "日本银行总裁名古屋讲话全文发布，维持日股利率事件波动监测", "jp_boj_speech_event", force_vol_only=True)
            elif re.search(r"加息|鹰派|收紧|hawkish|hike", text_l):
                _emit_policy_move("JP_BOJ_POLICY_JGB_CURVE", 0.95, "日本央行利率高于预期，影响已列示的日股标的。",
                                  "jp_boj_policy", {"N225", "TOPIX", "513800", "513000"})
            elif re.search(r"鸽派|维持宽松|暂缓加息|dovish", text_l):
                _emit_policy_move("JP_BOJ_POLICY_JGB_CURVE", 0.75, "日本央行利率意外影响已列示的日股标的。",
                                  "jp_boj_policy", {"N225", "TOPIX", "513800", "513000"})
            else:
                _emit("JP_BOJ_POLICY_JGB_CURVE", 0.55, "日本银行总裁讲话全文发布，维持日股利率事件波动监测", "jp_boj_speech_event", force_vol_only=True)
        if re.search(r"春斗|薪资|实际工资|shunto|wage", text_l):
            sign = -0.65 if re.search(r"不及预期|下滑|放缓|miss", text_l) else 0.85
            _emit("JP_SHUNTO_WAGE_CONSUMPTION", sign, "日本薪资与内需再通胀数据直接影响东证内需权重估值", "jp_shunto")
        if re.search(r"pbr|公司治理|回购|交叉持股|buyback|governance", text_l):
            _emit("JP_TSE_PBR1_GOVERNANCE_BUYBACK", 0.55, "治理或回购消息可增加市场波动；等待可量化的指数暴露。", "jp_tse_gov")

    # --- Region 2: Europe ---
    if region in ("EU", "UK") or re.search(r"欧洲央行|英国央行|英央行|欧元区|德国|法国|天然气|ttf|oat|债务刹车|ecb|boe|hicp|bund|cac|dax|ftse", text_l):
        if re.search(r"欧洲央行|英国央行|英央行|利率决议|消费者物价|hicp|ecb|boe", text_l):
            if is_scheduled_event:
                if re.search(r"消费者物价|hicp", text_l):
                    eu_bkt = "eu_hicp_event"
                elif re.search(r"英国央行|英央行|boe", text_l):
                    eu_bkt = "uk_boe_rate_decision"
                else:
                    eu_bkt = "eu_ecb_rate_decision"
                _emit("EU_ECB_BOE_RATE_PATH", 0.85, "欧/英央行议息或欧元区HICP重磅窗口临近，放大欧股利率波动", eu_bkt, force_vol_only=True)
            elif re.search(r"降息|鸽派|回落|dovish|cut", text_l):
                _emit_policy_move("EU_ECB_BOE_RATE_PATH", 0.80, "欧英央行利率意外影响已列示的欧洲股票标的。",
                                  "eu_cb_policy", {"STOXX50E", "GDAXI", "FCHI", "FTSE", "159561", "513080"})
            elif re.search(r"加息|鹰派|反弹|超预期|hawkish|hike", text_l):
                _emit_policy_move("EU_ECB_BOE_RATE_PATH", 0.90, "欧英央行利率意外影响已列示的欧洲股票标的。",
                                  "eu_cb_policy", {"STOXX50E", "GDAXI", "FCHI", "FTSE", "159561", "513080"})
        if re.search(r"法国.*赤字|法债|oat|标普.*法国|french fiscal|oat-bund", text_l):
            _emit("EU_SOVEREIGN_OAT_BUND_SPREAD", 0.95, "法国财政担忧推阔OAT-Bund利差，集中冲击CAC40/513080", "eu_oat_bund")
        if re.search(r"ttf|天然气|气价|能源危机|energy crisis", text_l):
            sign = -0.65 if re.search(r"回落|大跌|缓解|drop", text_l) else 0.95
            _emit("EU_TTF_GAS_ENERGY_SHOCK", sign, "欧洲天然气价格异动直接重定价德国化工/工业毛利", "eu_ttf")
        if re.search(r"债务刹车|防务|军费|电网|schuldenbremse|defense|rearm", text_l):
            _emit("EU_DE_FISCAL_BRAKE_DEFENSE_GRID", 0.90, "德国财政松绑与欧洲防务/电网资本开支提振DAX工业龙头", "eu_fiscal_def")
        if re.search(r"对欧关税|欧洲汽车|汽车关税|医药关税|section 232|eu tariff", text_l):
            sign = -0.70 if re.search(r"豁免|取消|缓和|waive", text_l) else 0.95
            _emit("EU_US_TARIFF_AUTO_PHARMA", sign, "美欧关税摩擦冲击德国整车与欧洲跨国药企盈利预期", "eu_us_tariff")

    # China macro industrial profit / stimulus boosts EU luxury & auto demand!
    if region == "CN" and re.search(r"工业企业利润|社零|消费补贴|以旧换新|财政刺激", text_l) and not is_scheduled_event:
        if re.search(r"同比增长|回升|改善|扩张|刺激", text_l):
            _emit("EU_CHINA_LUXURY_AUTO_DEMAND", 0.60, "中国工业利润与内需企稳外溢提振法国奢侈品与德国汽车机械需求", "eu_cn_demand")

    # --- Region 3: South Korea ---
    if region == "KR" or re.search(r"韩国|首尔|三星|海力士|kospi|value-up|平准基金|国民年金|korea|krw|hbm", text_l):
        if re.search(r"贸易数据|出口|trade|export", text_l):
            if is_scheduled_event:
                _emit("KR_EXPORT_10D_20D_KRW", 0.80, "韩国高频贸易数据窗口临近，放大KOSPI与中韩半导体波动", "kr_trade_event", force_vol_only=True)
            else:
                sign = -0.85 if re.search(r"下降|萎缩|不及预期|fall|miss", text_l) else 0.85
                _emit("KR_EXPORT_10D_20D_KRW", sign, "韩国出口实绩直接验证半导体与亚太工业周期", "kr_trade")
        if re.search(r"平准基金|稳市|value-up|卖空禁令|国民年金|nps", text_l):
            _emit("KR_STABILIZATION_VALUEUP_NPS", 1.00, "韩国稳市/Value-Up治理与NPS买盘改善韩国折价", "kr_valueup")
        if re.search(r"hbm|dram|nand|三星|海力士|存储", text_l):
            sign = -0.85 if re.search(r"砍单|跌价|不及预期|推迟|cut|miss", text_l) else 0.95
            _emit("KR_HBM_DRAM_NAND_CYCLE", sign, "存储与HBM周期直接锚定三星/海力士及513310盈利预期", "kr_hbm")
        if re.search(r"msci.*发达|dm watchlist|发达市场观察", text_l):
            _emit("KR_MSCI_DM_WATCHLIST_STATUS", 0.85, "MSCI发达市场观察名单进展构成韩国长期估值重估催化", "kr_msci_dm")

    # --- Region 4: Taiwan ---
    if region == "TW" or re.search(
        r"台湾|台积电|鸿海|广达|台海|cowos|tsmc|taiex|英伟达|人工智能与出口管制|对外投资|850|851|nvidia|export control",
        text_l,
    ):
        if re.search(r"台海|军演|封锁|strait|military", text_l):
            _emit("TW_STRAIT_GEOPOLITICAL_ERP", 1.15, "台海安全紧张推升台湾结构性地缘风险溢价并放大左尾风险", "tw_geo")
        if re.search(
            r"英伟达|黄仁勋|人工智能与出口管制|对外投资拟议规定|parts?\s*85[01]|nvidia|export control",
            text_l,
        ):
            is_outbound = bool(re.search(r"对外投资拟议规定|parts?\s*85[01]", text_l))
            if is_scheduled_event:
                capex_bkt = "tw_us_outbound_invest" if is_outbound else "tw_us_ai_hearing"
                geo_bkt = "tw_geo_outbound_invest" if is_outbound else "tw_geo_hearing"
                _emit("TW_US_HYPERSCALER_SOX_CAPEX", 0.75, "美国AI芯片听证与出口管制窗口临近，放大台积电及台股电子链波动", capex_bkt, force_vol_only=True)
                _emit("TW_STRAIT_GEOPOLITICAL_ERP", 0.55, "美方涉华/涉AI芯片管制与对外投资审查抬升半导体地缘不确定性", geo_bkt, force_vol_only=True)
            else:
                _emit("TW_STRAIT_GEOPOLITICAL_ERP", 0.65, "芯片出口管制升级增加台湾半导体产业链地缘摩擦", "tw_geo_ctrl")
        if re.search(r"台积电|月度营收|月报|cowos|tsmc", text_l) and re.search(r"营收|产能|订单|指引|revenue", text_l):
            sign = -0.85 if re.search(r"下滑|砍单|低于预期|miss|cut", text_l) else 0.95
            _emit("TW_TSMC_ODM_MONTHLY_REV_COWOS", sign, "台积电与AI服务器ODM月度营收验证CoWoS需求景气", "tw_monthly_rev")

    # --- Region 5: India ---
    if region == "IN" or re.search(r"印度|rbi|nifty|印度储备银行|季风|india|monsoon|policy repo rate", text_l):
        if re.search(r"印度储备银行|货币政策委员会|rbi|利率决议|monetary policy committee|policy repo rate", text_l):
            if is_scheduled_event:
                _emit("IN_RBI_INR_LIQUIDITY", 0.85, "印度央行(RBI) 12月货币政策委员会会议窗口临近，放大Nifty与卢比波动", "in_rbi_event", force_vol_only=True)
            elif re.search(r"降息|鸽派|cut|dovish", text_l):
                _emit_policy_move("IN_RBI_INR_LIQUIDITY", 0.80, "印度央行利率意外影响已列示的印度股票标的。",
                                  "in_rbi_policy", {"NSEI", "164824"})
            elif re.search(r"加息|鹰派|收紧|hike|hawkish|increase|raise", text_l):
                _emit_policy_move("IN_RBI_INR_LIQUIDITY", 0.85, "印度央行利率意外影响已列示的印度股票标的。",
                                  "in_rbi_policy", {"NSEI", "164824"})
        if re.search(r"国内生产总值|gdp", text_l):
            if is_scheduled_event:
                _emit("IN_MONSOON_RURAL_INFRA_CAPEX", 0.65, "印度季度GDP数据窗口影响内需与基建盈利预期", "in_gdp_event", force_vol_only=True)
            elif re.search(r"超预期|高增|加速|beat|strong", text_l):
                _emit("IN_MONSOON_RURAL_INFRA_CAPEX", 0.75, "印度GDP强劲印证内需与基建资本开支动能", "in_gdp")
            elif re.search(r"放缓|低于预期|miss|slow", text_l):
                _emit("IN_MONSOON_RURAL_INFRA_CAPEX", -0.75, "印度GDP放缓加大高估值盈利消化压力", "in_gdp")

    # --- Region 6: Saudi Arabia ---
    if region == "SA" or shipping_topic or re.search(r"沙特|产油国|opec|阿美|pif|2030愿景|saudi|aramco|tasi", text_l):
        if shipping_topic or re.search(r"opec|产油国", text_l):
            if is_scheduled_event:
                _emit("SA_BRENT_FISCAL_BREAKEVEN_REGIME", 0.80, "OPEC+部长级会议窗口临近，放大油价与沙特市场双向波动", "sa_opec_event", force_vol_only=True)
            elif shipping_hit:
                _emit("SA_BRENT_FISCAL_BREAKEVEN_REGIME", 0.90, "正式原件和适用标的证据支持航运受阻情景。", "sa_war_oil",
                      target_exposures=shipping_targets)
            elif shipping_topic:
                _emit("SA_BRENT_FISCAL_BREAKEVEN_REGIME", 0.55, "航运消息用于观察波动。", "sa_war_oil", force_vol_only=True)
        if re.search(r"2030愿景|pif|非油|vision 2030", text_l) and not is_scheduled_event:
            sign = -0.55 if re.search(r"削减|推迟|配售|scale back|offering", text_l) else 0.75
            _emit("SA_VISION2030_PIF_CAPEX", sign, "沙特2030愿景与PIF资本开支节奏重定价非油板块", "sa_pif")

    # FOMC upcoming meeting -> vol_only on SAR-USD peg (1:1 Fed pass-through!)
    if is_scheduled_event and region == "US" and re.search(r"fomc|美联储.*议息|利率决议", text_l):
        _emit("SA_SAR_USD_PEG_FED_PASSTHROUGH", 0.85, "FOMC决议通过3.75里亚尔硬盯住1:1传导至SAIBOR与沙特银行股", "sa_fomc_event", force_vol_only=True)

    return shocks, shipping_hit


def build_global_satellite_causal_state(
    repo_root: Path,
    *,
    fundamentals: dict[str, Any] | None = None,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    regime_overrides: dict[str, Any] | None = None,
    include_live_fetch: bool = False,
) -> dict[str, Any]:
    """Assemble the complete, deduplicated, strictly causal 35-node Non-US Satellite shock state.

    Integrates:
      - Central-bank probabilities enter only as explicit scenario inputs.
      - TTF gas and Brent feed regional energy-price scenarios when present.
      - All nonlinear regime switches (Saudi Regime A vs B, Japan JGB>2.0% & USDJPY>=160,
        EU OAT-Bund>70bp & TTF>€40, India PE>22.5x brake & Brent>$85)
      - Scheduled upcoming calendar catalysts strictly as `vol_only=True` (BOJ 12/18, ECB/BOE 12/17,
        RBI 12/02, TSMC 10th monthly revenue window, Korea 12/01 trade window)
    """
    repo = repo_root.resolve()
    state_dir = repo / "equity/state"

    if fundamentals is None:
        fundamentals = load_non_us_fundamentals_offline(repo, include_live_fetch=include_live_fetch)

    from .news_liquidity_engine import load_equity_model_shard

    core_klines, cb_klines = (
        load_equity_model_shard(repo, filename, fundamentals.get("as_of_cst"), fundamentals.get("calendar_overrides"))
        for filename in ("core.json", "etfs_crossborder.json")
    )
    policy_cal = json.loads((state_dir / "policy_calendar.json").read_text(encoding="utf-8"))

    require_nonhistorical_override(as_of_override, policy_cal.get("as_of_cst"))
    as_of_str = as_of_override or str(fundamentals.get("as_of_cst") or fundamentals.get("as_of_date") or "2026-11-30")
    calendar_overrides = fundamentals.get("calendar_overrides")
    series = satellite_cash_shard(core_klines, as_of_str, calendar_overrides)["series"]
    cb_series = satellite_cash_shard(cb_klines, as_of_str, calendar_overrides,
                                     markets={"etf_520830": "a-share"})["series"]
    as_of_date = _parse_iso_date(as_of_str, date(2026, 11, 30))
    overrides = dict(regime_overrides or {})

    macro = fundamentals.get("macro") or {}
    sovereigns = fundamentals.get("sovereigns") or {}
    idx_vals = fundamentals.get("index_valuations") or {}

    cb_probs = {key: parse_prob_midpoint(overrides.get(key)) for key in CENTRAL_BANK_HIKE_KEYS}
    boj_prob, ecb_prob, boe_prob, fed_prob = (cb_probs[key] for key in CENTRAL_BANK_HIKE_KEYS)

    ttf_gas_eur = overrides.get("ttf_gas_eur", macro.get("ttf_gas_eur"))
    brent_usd = overrides.get("brent_usd", macro.get("brent_usd"))
    us10y = overrides.get("us10y_pct", macro.get("us10y_pct"))
    effr = overrides.get("effr_pct", macro.get("effr_pct"))
    sofr = overrides.get("sofr_pct", macro.get("sofr_pct"))
    vix = overrides.get("vix_close", macro.get("vix_close"))
    usd_jpy = overrides.get("usd_jpy", macro.get("usd_jpy"))
    eur_usd = overrides.get("eur_usd", macro.get("eur_usd"))
    gbp_usd = overrides.get("gbp_usd", macro.get("gbp_usd"))
    usd_cny = overrides.get("usd_cny", macro.get("usd_cny"))

    jp_sov = sovereigns.get("jp") or {}
    eu_sov = sovereigns.get("eu") or {}
    tw_sov = sovereigns.get("tw") or {}
    in_val = idx_vals.get("NSEI") or {}

    jp10y = overrides.get("jp10y_pct", regional_metric(jp_sov, "jp10y_pct", as_of_str))
    jp10y_20d_bp = overrides.get("jp10y_20d_chg_bp", regional_metric(jp_sov, "jp10y_20d_chg_bp", as_of_str))
    oat_bund_bp = overrides.get("oat_bund_spread_bp", regional_metric(eu_sov, "oat_bund_spread_bp", as_of_str))
    nifty_pe = overrides.get("nifty_pe", regional_metric(in_val, "pe", as_of_str))
    cbc_policy = overrides.get("cbc_policy_pct", regional_metric(tw_sov, "cbc_policy_pct", as_of_str, max_age_days=45))

    # 1. Classify policy briefs & upcoming scheduled events FIRST (needed for shipping regime detection)
    news_shocks: list[dict[str, Any]] = []
    shipping_news_detected = False
    read = lambda path: news_materials.read_material(repo, path)
    raw_records = {}
    for row in policy_cal.get("event_records") or []:
        if not isinstance(row, dict) or not isinstance(row.get("material"), dict):
            continue
        digest = row["material"].get("binding_sha256")
        if isinstance(digest, str) and isinstance(row.get("event_id"), str) and type(row.get("revision")) is int:
            raw_records[row["event_id"], row["revision"], digest] = row
    signed_news = {}
    for record in policy_news(policy_cal, as_of_str, purpose="direction", material_reader=read):
        key = (record["event_id"], record["revision"])
        original = raw_records[key + (record["material"]["binding_sha256"],)]
        signed_news[key] = record, news_materials.primary_source_digest(original, read)
    for brief in policy_news(policy_cal, as_of_str, material_reader=read):
        if brief.get("effect") and news_materials.effect_state(brief["effect"], cutoff_time(as_of_str)) in (
            "expired", "not_yet_effective",
        ):
            continue
        signed, digest = signed_news.get((brief.get("event_id"), brief.get("revision")), (brief, None))
        sh, ship_hit = _classify_satellite_news_or_event(signed, as_of_date, is_scheduled_event=False, primary_digest=digest)
        news_shocks.extend(sh)
        shipping_news_detected = shipping_news_detected or ship_hit
    for brief in policy_news({}, as_of_str, extra_news):
        sh, _ = _classify_satellite_news_or_event(brief, as_of_date, is_scheduled_event=False)
        news_shocks.extend(sh)
    for ev in upcoming_events(policy_cal, as_of_str, horizon_days=21, material_reader=read):
        sh, _ = _classify_satellite_news_or_event(ev, as_of_date, is_scheduled_event=True)
        news_shocks.extend(sh)

    # TSMC / TWSE monthly 10th-of-month revenue statutory catalyst (always vol_only inside T-10d window!)
    next_10th = (
        date(as_of_date.year, as_of_date.month, 10)
        if as_of_date.day <= 10
        else (
            date(as_of_date.year + 1, 1, 10)
            if as_of_date.month == 12
            else date(as_of_date.year, as_of_date.month + 1, 10)
        )
    )
    days_to_tsmc_10th = (next_10th - as_of_date).days
    if 0 <= days_to_tsmc_10th <= 11:
        decay_10th = satellite_time_decay(-float(days_to_tsmc_10th), 21.0)
        if decay_10th > 0.05:
            news_shocks.append(
                {
                    "node_id": "TW_TSMC_ODM_MONTHLY_REV_COWOS",
                    "intensity": round(0.95 * decay_10th, 3),
                    "source_type": "scheduled_event",
                    "source_id": f"cal:tw_10th_rev:{next_10th.isoformat()}",
                    "age_days": -float(days_to_tsmc_10th),
                    "title_zh": f"台积电/AI服务器ODM法定月度营收窗口（{next_10th.isoformat()}前）",
                    "detail_zh": f"距每月10日法定营收截止日 {days_to_tsmc_10th} 天，仅扩大台股预测波动锥不臆造方向",
                    "dedup_bucket": "tw_10th_rev",
                    "vol_only": True,
                }
            )

    # 2. Compute empirical 5d correlation r(520830, cmd_OIL) & resolve ALL nonlinear regime switches
    emp_corr_sa_oil = _empirical_5d_corr(
        (cb_series.get("etf_520830") or {}).get("bars") or [],
        (series.get("cmd_OIL") or {}).get("bars") or [],
    )
    saudi_regime = resolve_saudi_oil_regime(
        brent_usd=brent_usd,
        vix_close=vix,
        ttf_gas_eur=ttf_gas_eur,
        shipping_news_detected=False,
        empirical_5d_corr=emp_corr_sa_oil,
        shipping_chokepoint_override=overrides.get("shipping_chokepoint"),
    )
    saudi_regime["shipping_news_detected"] = shipping_news_detected

    # M3: Under explicit Regime A counterfactual (`shipping_chokepoint=False`), suppress war-shipping
    # news shocks on `SA_BRENT_FISCAL_BREAKEVEN_REGIME` so war alerts never turn paradoxically bullish!
    if overrides.get("shipping_chokepoint") is False:
        news_shocks = [
            s
            for s in news_shocks
            if not (s.get("node_id") == "SA_BRENT_FISCAL_BREAKEVEN_REGIME" and s.get("dedup_bucket") == "sa_war_oil")
        ]

    jp_jgb_disorderly = bool(
        (jp10y is not None and jp10y > 2.0) or (jp10y_20d_bp is not None and jp10y_20d_bp > 25.0)
    )
    jp_mof_intervention_zone = (
        "active_intervention_zone"
        if (usd_jpy is not None and usd_jpy >= 160.0)
        else ("imminent_watch_159_160" if (usd_jpy is not None and usd_jpy >= 159.0) else "normal")
    )
    eu_ttf_crisis = bool(ttf_gas_eur is not None and ttf_gas_eur > 40.0)
    eu_oat_bund_stress = bool(oat_bund_bp is not None and oat_bund_bp > 70.0)
    in_pe_overvalued = bool(nifty_pe is not None and nifty_pe > 22.5)
    in_brent_cad_drag = bool(brent_usd is not None and brent_usd > 85.0)

    regime_switches: dict[str, Any] = {
        "saudi_oil_regime": saudi_regime,
        "jp_jgb_disorderly": {
            "triggered": jp_jgb_disorderly if jp10y is not None or jp10y_20d_bp is not None else None,
            "jp10y_pct": jp10y,
            "jp10y_20d_chg_bp": jp10y_20d_bp,
            "topix_boj_beta": -1.15 if jp_jgb_disorderly else -0.55,
            "threshold_zh": "JGB10Y > 2.0% 或 20日飙升 > +25bp 时东证银行对冲失效，贝塔跃升至 -1.15",
        },
        "jp_mof_intervention": {
            "zone": jp_mof_intervention_zone,
            "zone_zh": _JP_MOF_ZONE_ZH[jp_mof_intervention_zone],
            "usd_jpy": usd_jpy,
            "threshold_zh": "USD/JPY ≥ 160 触发财务省高概率实盘干预与套息急平风险（159–160为临近警戒带）",
        },
        "eu_ttf_energy_crisis": {
            "triggered": eu_ttf_crisis,
            "ttf_gas_eur": ttf_gas_eur,
            "dax_margin_haircut_pct": round(
                -1.8 * max(0.0, ((ttf_gas_eur or 0.0) - 40.0) / 20.0), 2
            ) if eu_ttf_crisis else 0.0,
            "threshold_zh": "TTF > €40/MWh 触发欧陆工业/化工非线性毛利折价（FTSE因油气权重受冲击最小）",
        },
        "eu_oat_bund_fiscal_stress": {
            "triggered": eu_oat_bund_stress if oat_bund_bp is not None else None,
            "oat_bund_spread_bp": oat_bund_bp,
            "fchi_vs_gdaxi_beta_ratio": round(1.30 / 0.30, 2),
            "threshold_zh": "OAT-Bund 10Y利差 > 70bp 集中冲击法国CAC40/513080（贝塔 -1.30 vs DAX -0.30 / FTSE -0.15）",
        },
        "in_pe_overvaluation_brake": {
            "triggered": in_pe_overvalued if nifty_pe is not None else None,
            "nifty_pe": nifty_pe,
            "upside_drift_capped_zero": bool(nifty_pe is not None and nifty_pe > 24.0),
            "threshold_zh": "Nifty50 PE > 22.5x 触发1.5倍非线性高估刹车；>24.0x封顶正漂移为0%",
        },
        "in_brent_cad_drag": {
            "triggered": in_brent_cad_drag,
            "brent_usd": brent_usd,
            "fair_val_drag_pct": round(-0.12 * max(0.0, (brent_usd or 0.0) - 85.0), 2) if in_brent_cad_drag else 0.0,
            "threshold_zh": "布伦特 > $85/桶 每高$1扣减印度估值 -0.12%（进口油账单与经常账户赤字拖累）",
        },
    }

    # 3. Emit quantitative signals for ALL 6 regions from live SSOT + K-lines
    quant_shocks: list[dict[str, Any]] = []

    def _emit_q(
        node_id: str,
        intensity: float,
        source_id: str,
        title_zh: str,
        detail_zh: str,
        dedup_bucket: str,
        *,
        vol_only: bool = False,
    ) -> None:
        if abs(intensity) < 0.05:
            return
        quant_shocks.append(
            {
                "node_id": node_id,
                "intensity": round(intensity, 3),
                "source_type": "quant_satellite_market",
                "source_id": source_id,
                "title_zh": title_zh,
                "detail_zh": detail_zh,
                "dedup_bucket": dedup_bucket,
                "age_days": 0.0,
                "vol_only": vol_only,
            }
        )

    # --- 3.1 Japan quant signals ---
    if boj_prob is not None or jp10y is not None:
        boj_i = 0.0
        notes = []
        if boj_prob is not None:
            boj_i += max(-0.6, min(1.15, (boj_prob - 40.0) / 45.0))
            notes.append(f"日本央行 12 月加息概率情景 {boj_prob:.1f}%")
        if jp10y is not None:
            boj_i += max(-0.3, min(0.85, (jp10y - 1.40) / 0.70))
            notes.append(f"JGB10Y {jp10y:.2f}%")
        if jp_jgb_disorderly:
            boj_i += 0.35
            notes.append("触发JGB>2.0%无序陡峭阈值")
        _emit_q(
            "JP_BOJ_POLICY_JGB_CURVE",
            max(-1.0, min(1.8, boj_i)),
            "quant:jp_boj_jgb",
            "日本国债利率与央行情景" if boj_prob is not None else "日本国债利率观察",
            "，".join(notes),
            "jp_boj_policy",
        )

    usdjpy_3d, _ = _fx_three_day_change(fundamentals.get("crisis_correlation_brake") or {}, as_of_str)
    usdjpy_20d = _series_return_pct(series, "fx_USDJPY", 20)
    if usd_jpy is not None:
        # Positive intensity = weak JPY (above 145 corporate budget) -> lifts local exporter EPS, drags CNY ETF
        jpy_lvl = max(-0.8, min(1.2, (usd_jpy - 145.0) / 15.0))
        jpy_mom = max(-0.6, min(0.6, (usdjpy_20d or 0.0) / 4.0))
        fx_i = 0.65 * jpy_lvl + 0.35 * jpy_mom
        if usdjpy_3d is not None and usdjpy_3d <= -1.5:
            # Rapid yen carry unwind!
            _emit_q(
                "JP_BOJ_POLICY_JGB_CURVE",
                min(1.2, abs(usdjpy_3d) / 2.0),
                "quant:jp_carry_unwind_3d",
                f"USD/JPY 3日急跌 {usdjpy_3d:+.2f}% 触发日元套息平仓",
                f"现汇 {usd_jpy:.2f}，快速升值冲击日本出口盈利与杠杆资金",
                "jp_carry_3d",
            )
        _emit_q(
            "JP_USDJPY_EXPORTER_TRANSLATION",
            max(-1.2, min(1.4, fx_i)),
            "quant:jp_usdjpy",
            f"USD/JPY {usd_jpy:.2f}（20日 {usdjpy_20d or 0:+.2f}%，干预状态：{_JP_MOF_ZONE_ZH[jp_mof_intervention_zone]}）",
            "本币出口盈利弹性与未锁汇外币ETF -1.0x汇兑折损反向分化",
            "jp_usdjpy",
        )
        # MOF intervention proximity (>=159.0) or breach (>=160.0) emits explicit volatility risk
        if usd_jpy >= 159.0:
            int_vol = 0.85 if usd_jpy >= 160.0 else 0.45
            _emit_q(
                "JP_USDJPY_EXPORTER_TRANSLATION",
                int_vol,
                "quant:jp_mof_160_watch",
                f"USD/JPY {usd_jpy:.2f} 逼近/突破160财务省干预警戒线",
                "高概率实盘干预显著放大日元与日股双向波动率",
                "jp_mof_vol",
                vol_only=True,
            )

    sox_20d = _series_return_pct(series, "idx_SOX", 20)
    twii_20d = _series_return_pct(series, "idx_TWII", 20)
    ks11_20d = _series_return_pct(series, "idx_KS11", 20)
    if sox_20d is not None or twii_20d is not None:
        semi_pulse = 0.55 * max(-1.1, min(1.1, (sox_20d or 0.0) / 10.0)) + 0.45 * max(
            -1.1, min(1.1, (twii_20d or 0.0) / 10.0)
        )
        _emit_q(
            "JP_SEMI_AI_CAPEX_CYCLE",
            semi_pulse,
            "quant:jp_semi_sox",
            f"全球半导体AI周期（SOX 20日 {sox_20d or 0:+.1f}% / TWII {twii_20d or 0:+.1f}%）",
            "价格加权日经225半导体权重超22%，对SOX弹性显著高于东证TOPIX",
            "jp_semi",
        )

    # --- 3.2 Europe quant signals ---
    if ecb_prob is not None or boe_prob is not None:
        probs = [p for p in (ecb_prob, boe_prob) if p is not None]
        avg_eu_cb = sum(probs) / len(probs)
        cb_i = max(-0.8, min(1.35, (avg_eu_cb - 45.0) / 42.0))
        _emit_q(
            "EU_ECB_BOE_RATE_PATH",
            cb_i,
            "quant:eu_ecb_boe_probs",
            "欧英央行 12 月议息概率情景",
            "、".join(f"{name} {value:.1f}%" for name, value in (("欧央行", ecb_prob), ("英央行", boe_prob))
                      if value is not None),
            "eu_cb_policy",
        )

    if ttf_gas_eur is not None and ttf_gas_eur > 40.0:
        # Nonlinear ramp above €40/MWh; at €84.85 -> 1.794 (severe energy shock!)
        ttf_i = min(1.9, (ttf_gas_eur - 40.0) / 25.0)
        _emit_q(
            "EU_TTF_GAS_ENERGY_SHOCK",
            ttf_i,
            "quant:eu_ttf_gas",
            f"欧洲TTF天然气飙升至 €{ttf_gas_eur:.2f}/MWh（远超€40警戒线）",
            "高气价严重挤压德国化工/制造与欧股盈利，富时100因油气权重相对抗跌",
            "eu_ttf",
        )

    if oat_bund_bp is not None and oat_bund_bp > 55.0:
        # Nonlinear jump above 70bp!
        oat_i = (oat_bund_bp - 55.0) / 30.0
        if oat_bund_bp > 70.0:
            oat_i += (oat_bund_bp - 70.0) / 35.0
        _emit_q(
            "EU_SOVEREIGN_OAT_BUND_SPREAD",
            min(1.8, oat_i),
            "quant:eu_oat_bund",
            f"法德10Y国债利差(OAT-Bund)走阔至 {oat_bund_bp:.0f}bp（>70bp压力区）",
            "法国财政利差集中打击CAC40(-1.30)与513080，远重于DAX(-0.30)与FTSE(-0.15)",
            "eu_oat_bund",
        )

    # M1: Pure EUR/USD & GBP/USD FX factor (ZERO USD/CNY mixing into local EU indices or USD VGK!)
    eur_20d = _series_return_pct(series, "fx_EURUSD", 20)
    gbp_20d = _series_return_pct(series, "fx_GBPUSD", 20)
    if eur_usd is not None:
        # Positive intensity = weaker EUR/GBP vs USD -> helps local multinationals, drags unhedged foreign ETFs
        eu_fx_20d_weak = -(0.65 * (eur_20d or 0.0) + 0.35 * (gbp_20d or 0.0))
        eur_lvl_weak = max(-0.6, min(0.9, (1.13 - eur_usd) / 0.08))
        gbp_lvl_weak = max(-0.5, min(0.8, (1.32 - gbp_usd) / 0.10)) if gbp_usd is not None else eur_lvl_weak
        lvl_weak = 0.65 * eur_lvl_weak + 0.35 * gbp_lvl_weak
        fx_eu_i = max(-1.1, min(1.3, 0.55 * lvl_weak + 0.45 * max(-0.9, min(0.9, eu_fx_20d_weak / 3.5))))
        _emit_q(
            "EU_EUR_GBP_FX_TRANSLATION",
            fx_eu_i,
            "quant:eu_fx_translation",
            f"EUR/USD {eur_usd:.4f} / GBP/USD {gbp_usd or 0:.4f}（欧镑汇率分化）",
            f"欧镑相对美元偏弱提振跨国企业本币盈利，但对未锁汇海外ETF形成汇兑折损（20日EUR {eur_20d or 0:+.2f}% / GBP {gbp_20d or 0:+.2f}%）",
            "eu_fx",
        )

    hsi_20d = _series_return_pct(series, "idx_hkHSI", 20)
    csi300_20d = _series_return_pct(series, "idx_sh000300", 20)
    copper_20d = _series_return_pct(series, "cmd_HG", 20)
    if copper_20d is not None or hsi_20d is not None:
        cn_lux_i = (
            0.40 * max(-0.9, min(0.9, (copper_20d or 0.0) / 8.0))
            + 0.35 * max(-0.9, min(0.9, (hsi_20d or 0.0) / 9.0))
            + 0.25 * max(-0.9, min(0.9, (csi300_20d or 0.0) / 8.0))
        )
        _emit_q(
            "EU_CHINA_LUXURY_AUTO_DEMAND",
            cn_lux_i,
            "quant:eu_china_luxury",
            f"中国需求与铜价周期（COMEX铜20日 {copper_20d or 0:+.1f}%，恒指 {hsi_20d or 0:+.1f}%）",
            "映射法国奢侈品(CAC40)与德国汽车机械(DAX)中国区盈利动能",
            "eu_cn_demand",
        )

    # --- 3.3 South Korea quant signals ---
    if sox_20d is not None or ks11_20d is not None:
        hbm_i = 0.55 * max(-1.2, min(1.2, (sox_20d or 0.0) / 10.0)) + 0.45 * max(
            -1.2, min(1.2, (ks11_20d or 0.0) / 14.0)
        )
        _emit_q(
            "KR_HBM_DRAM_NAND_CYCLE",
            hbm_i,
            "quant:kr_hbm_cycle",
            f"韩国半导体与HBM存储动量（KOSPI 20日 {ks11_20d or 0:+.1f}%，SOX {sox_20d or 0:+.1f}%）",
            "三星与海力士主导KOSPI及513310中韩半导体高贝塔波动",
            "kr_hbm",
        )
    if ks11_20d is not None and abs(ks11_20d) >= 4.0:
        _emit_q(
            "KR_EXPORT_10D_20D_KRW",
            max(-1.0, min(1.0, ks11_20d / 15.0)),
            "quant:kr_export_momentum",
            f"韩国出口与外贸景气动量（KOSPI 20日 {ks11_20d:+.1f}%）",
            "韩国高频外贸与芯片景气领先映射亚洲制造业周期",
            "kr_trade",
        )

    # --- 3.4 Taiwan quant signals ---
    if sox_20d is not None or twii_20d is not None:
        tw_capex_i = 0.60 * max(-1.2, min(1.2, (sox_20d or 0.0) / 9.0)) + 0.40 * max(
            -1.2, min(1.2, (twii_20d or 0.0) / 11.0)
        )
        _emit_q(
            "TW_US_HYPERSCALER_SOX_CAPEX",
            tw_capex_i,
            "quant:tw_sox_capex",
            f"北美AI算力与SOX传导（SOX 20日 {sox_20d or 0:+.1f}%，台加权 {twii_20d or 0:+.1f}%）",
            "隔夜SOX强传导至台积电与台湾AI服务器ODM链",
            "tw_sox",
        )
    if sofr is not None and cbc_policy is not None:
        tw_swap_spread = sofr - cbc_policy
        if tw_swap_spread > 1.5:
            _emit_q(
                "TW_TWD_LIFER_FX_HEDGE",
                min(1.1, (tw_swap_spread - 1.2) / 2.2),
                "quant:tw_lifer_hedge",
                f"美台短端利差 {tw_swap_spread:.2f}% 推升台湾寿险美债避险成本",
                f"SOFR {sofr:.2f}% vs 台湾央行 {cbc_policy:.2f}%，挤压寿险汇兑利差",
                "tw_lifer",
            )
    # --- 3.5 India quant signals ---
    if brent_usd is not None and brent_usd > 85.0:
        in_oil_i = min(1.6, (brent_usd - 85.0) / 10.0)
        _emit_q(
            "IN_BRENT_OIL_IMPORT_BILL",
            in_oil_i,
            "quant:in_brent_oil",
            f"布伦特原油 ${brent_usd:.2f}/桶（突破$85印度经常账户红线）",
            f"每高出$85一美元扣减印度公允估值-0.12%，当前拖累 {regime_switches['in_brent_cad_drag']['fair_val_drag_pct']:+.2f}%",
            "in_oil",
        )
    if nifty_pe is not None and nifty_pe > 22.0:
        # Nonlinear brake ramps sharply above 22.5x!
        pe_excess = nifty_pe - 22.0
        pe_i = min(1.8, (pe_excess / 2.2) * (1.5 if nifty_pe > 22.5 else 1.0))
        _emit_q(
            "IN_VALUATION_MEAN_REVERSION",
            pe_i,
            "quant:in_pe_brake",
            f"印度Nifty50 PE {nifty_pe:.1f}x 触发高估值均值回归刹车（>22.5x）",
            "高估值区间盈利收益率显著低于印度10Y国债，压制远期空间",
            "in_pe_val",
        )
    # Structural domestic SIP cushion: STRICTLY requires verified AMFI/L1 monthly flow data!
    # ZERO hardcoded fallback constant (banned `IN_DOMESTIC_SIP = 0.45` disabled -> 0.0 when unverified).
    in_sov = sovereigns.get("in") or {}
    amfi_sip_z = (
        safe_float(in_sov.get("amfi_sip_vs_fii_z"))
        if in_sov.get("amfi_sip_verified")
        else None
    )
    if amfi_sip_z is None and macro.get("in_amfi_sip_verified"):
        amfi_sip_z = safe_float(macro.get("in_amfi_sip_vs_fii_z"))
    if amfi_sip_z is not None and abs(amfi_sip_z) > 1e-6:
        _emit_q(
            "IN_DOMESTIC_SIP_VS_FII_FLOW",
            max(-1.0, min(1.0, amfi_sip_z)),
            "quant:in_sip_floor",
            f"印度AMFI/L1已核证本土定投(SIP)相对外资流向（z={amfi_sip_z:+.2f}）",
            "已核证AMFI官方月度SIP资金流与FII流向对比缓冲Nifty50波动",
            "in_sip",
        )
    nsei_20d = _series_return_pct(series, "idx_NSEI", 20)
    if nsei_20d is not None and (hsi_20d is not None or csi300_20d is not None):
        cn_ref = 0.5 * ((hsi_20d or 0.0) + (csi300_20d or 0.0))
        # Positive intensity = China/HK surging relative to India -> active EM funds trim India!
        cn_over_in = cn_ref - nsei_20d
        if abs(cn_over_in) >= 3.0:
            _emit_q(
                "IN_CHINA_EM_ROTATION",
                max(-0.9, min(0.9, cn_over_in / 10.0)),
                "quant:in_cn_em_rotation",
                f"中港相对印度20日强弱差 {cn_over_in:+.1f}%（EM资金跷跷板）",
                "主动新兴市场基金在中港与印度之间动态再平衡权重",
                "in_cn_rot",
            )

    # --- 3.6 Saudi Arabia quant signals ---
    if brent_usd is not None:
        oil_20d = _series_return_pct(series, "cmd_OIL", 20) or 0.0
        sa_be = float((sovereigns.get("sa") or {}).get("sa_fiscal_breakeven_brent") or 92.0)
        # Positive intensity = elevated/rising Brent oil (sign of impact controlled by Regime A +0.85 vs Regime B -0.55!)
        brent_lvl = max(-0.8, min(1.2, (brent_usd - (sa_be - 10.0)) / 18.0))
        brent_mom = max(-0.7, min(0.8, oil_20d / 12.0))
        sa_oil_i = max(-1.0, min(1.6, 0.55 * brent_lvl + 0.45 * brent_mom))
        if saudi_regime["is_negative_oil_beta"] and sa_oil_i < 0.60:
            # Under active war/chokepoint stress with $90+ oil, ensure shock intensity clearly reflects crisis stress
            sa_oil_i = max(sa_oil_i, min(1.4, (brent_usd - 78.0) / 14.0))
        _emit_q(
            "SA_BRENT_FISCAL_BREAKEVEN_REGIME",
            sa_oil_i,
            "quant:sa_brent_regime",
            f"布伦特 ${brent_usd:.2f}/桶 · {saudi_regime['regime_zh']}",
            f"当前油价贝塔 = {saudi_regime['oil_beta']:+.2f}；{saudi_regime['evidence_zh']}",
            "sa_war_oil",
        )

    # Pure SAR-USD peg Fed rate pass-through (CNY appreciation drag applied strictly to CNY QDIIs only!)
    if us10y is not None or fed_prob is not None:
        sa_rate_i = 0.0
        r_notes = []
        if us10y is not None:
            sa_rate_i += max(-0.6, min(1.0, (us10y - 4.0) / 1.0))
            r_notes.append(f"美债10Y {us10y:.2f}%")
        if effr is not None:
            r_notes.append(f"EFFR {effr:.2f}%")
        if fed_prob is not None:
            sa_rate_i += max(-0.3, min(0.65, (fed_prob - 50.0) / 70.0))
            r_notes.append(f"联储 12 月加息概率情景 {fed_prob:.2f}%")
        _emit_q(
            "SA_SAR_USD_PEG_FED_PASSTHROUGH",
            max(-0.8, min(1.6, sa_rate_i)),
            "quant:sa_sar_fed",
            "里亚尔硬盯住美元(3.75)1:1传导高位美债与SAIBOR利率压力",
            "，".join(r_notes),
            "sa_fed_peg",
        )

    # 4. Deterministic sorted geometric deduplication (identical discipline to `news_liquidity_engine.py`)
    raw_node_sums: dict[str, float] = {}
    vol_only_sums: dict[str, float] = {}
    node_traces: dict[str, list[dict[str, Any]]] = {}
    quant_buckets: set[tuple[str, str]] = set()
    all_events: list[dict[str, Any]] = []

    for s in quant_shocks:
        nid = s["node_id"]
        all_events.append(s)
        node_traces.setdefault(nid, []).append(s)
        if s.get("vol_only"):
            vol_only_sums[nid] = vol_only_sums.get(nid, 0.0) + abs(float(s["intensity"]))
        else:
            raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + float(s["intensity"])
            quant_buckets.add((nid, s["dedup_bucket"]))

    # Target direction and regional volatility have separate evidence and cannot displace one another.
    directional_news = [shock for shock in news_shocks if not shock["vol_only"]]
    contextual_news = [shock for shock in news_shocks if shock["vol_only"]]
    brief_buckets = {
        (s["node_id"], s["dedup_bucket"])
        for s in contextual_news
        if s["source_type"] == "news_brief"
    }
    grouped_news: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in contextual_news:
        k = (s["node_id"], s["dedup_bucket"])
        if s["source_type"] == "scheduled_event" and s["age_days"] == 0.0 and k in brief_buckets:
            continue
        grouped_news.setdefault(k, []).append(s)

    for (nid, bucket), items in sorted(grouped_news.items()):
        items.sort(
            key=lambda x: (0 if x["source_type"] == "news_brief" else 1, -abs(x["intensity"]), x["source_id"])
        )
        in_quant = (nid, bucket) in quant_buckets
        weights = (0.35, 0.15) if in_quant else (1.0, 0.30, 0.12)
        for idx, s in enumerate(items):
            if idx >= len(weights):
                break
            w = weights[idx]
            adj_i = round(float(s["intensity"]) * w, 3)
            if abs(adj_i) < 0.03:
                continue
            s_adj = {**s, "intensity": adj_i, "dedup_weight": w}
            all_events.append(s_adj)
            node_traces.setdefault(nid, []).append(s_adj)
            if s_adj.get("vol_only"):
                vol_only_sums[nid] = vol_only_sums.get(nid, 0.0) + abs(adj_i)
            else:
                raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + adj_i

    # Active radar summary across all triggered nodes
    active_nodes: list[dict[str, Any]] = []
    for nid in sorted(set(raw_node_sums) | set(vol_only_sums)):
        node = REGIONAL_FACTOR_NODES[nid]
        raw_i = raw_node_sums.get(nid, 0.0)
        sat_i = saturate_intensity(raw_i, node.saturation_cap)
        vol_i = saturate_intensity(vol_only_sums.get(nid, 0.0), node.saturation_cap)
        traces = node_traces.get(nid) or []
        active_nodes.append(
            {
                "node_id": nid,
                "region": node.region,
                "region_zh": SATELLITE_REGIONS[node.region]["short_zh"],
                "name_zh": node.name_zh,
                "raw_intensity": round(raw_i, 3),
                "saturated_intensity": round(sat_i, 3),
                "vol_only_intensity": round(vol_i, 3),
                "is_stress_node": node.is_stress_node,
                "evidence_count": len(traces),
                "top_evidence_zh": [t["title_zh"] for t in traces[:5]],
            }
        )
    active_nodes.sort(
        key=lambda r: abs(r["saturated_intensity"]) + 0.6 * abs(r["vol_only_intensity"]),
        reverse=True,
    )

    return {
        "edition_id": fundamentals.get("edition_id"),
        "as_of_cst": fundamentals.get("as_of_cst"),
        "as_of_date": as_of_date.isoformat(),
        "total_defined_nodes": len(REGIONAL_FACTOR_NODES),
        "central_bank_hike_probs": cb_probs,
        "central_bank_probability_basis": "scenario" if any(value is not None for value in cb_probs.values()) else "unavailable",
        "regime_switches": regime_switches,
        "node_raw_intensities": {k: round(v, 4) for k, v in sorted(raw_node_sums.items())},
        "vol_only_intensities": {k: round(v, 4) for k, v in sorted(vol_only_sums.items())},
        "directional_news_candidates": directional_news,
        "active_nodes": active_nodes,
        "event_count": len(all_events) + len(directional_news),
        "fundamentals": fundamentals,
    }


def resolve_index_betas(index_code: str, regime_switches: dict[str, Any]) -> dict[str, float]:
    """Resolve effective regional node betas for an index, honoring live nonlinear regime switches."""
    betas: dict[str, float] = {}
    jp_disorderly = bool((regime_switches.get("jp_jgb_disorderly") or {}).get("triggered"))
    sa_beta = float((regime_switches.get("saudi_oil_regime") or {}).get("oil_beta", 0.85))

    for nid, node in REGIONAL_FACTOR_NODES.items():
        b = float(node.index_betas.get(index_code, 0.0))
        if nid == "JP_BOJ_POLICY_JGB_CURVE" and index_code == "TOPIX" and jp_disorderly:
            b = -1.15
        elif nid == "SA_BRENT_FISCAL_BREAKEVEN_REGIME" and index_code == "TASI":
            b = sa_beta
        if abs(b) > 1e-6:
            betas[nid] = round(b, 4)
    return betas


def scoped_regional_news(causal_state, identifiers, venue, as_of, calendar_overrides):
    """Return verified source/target evidence with its remaining completed-session window."""
    if venue not in CASH_QUOTE_SESSIONS:
        return []
    stop = cutoff_time(as_of)
    zone = ZoneInfo(CASH_QUOTE_SESSIONS[venue][0])
    stop_day = stop.astimezone(zone).date()
    closed_by_stop = satellite_cash_filter(stop.isoformat(), calendar_overrides=calendar_overrides, london_delay=14)
    grouped = {}
    for shock in causal_state["directional_news_candidates"]:
        matches = [row for row in shock["exposures"] if row["instrument_id"] in identifiers]
        if not matches:
            continue
        known = cutoff_time(shock["known_at"])
        if known > stop:
            continue
        first_day = known.astimezone(zone).date()
        closed_at_receipt = satellite_cash_filter(known.isoformat(), calendar_overrides=calendar_overrides, london_delay=14)
        elapsed = sum(closed_by_stop(venue, day) and not closed_at_receipt(venue, day) for day in (
            (first_day + timedelta(days=offset)).isoformat() for offset in range((stop_day - first_day).days + 1)
        ))
        for exposure in matches:
            remaining = exposure["horizon_sessions"] - elapsed
            if remaining < 1:
                continue
            budget = min(20, remaining)
            if shock["expires_at"]:
                ends = cutoff_time(shock["expires_at"]) - timedelta(microseconds=1)
                closed_by_expiry = satellite_cash_filter(ends.isoformat(), calendar_overrides=calendar_overrides, london_delay=14)
                eligible = 0
                day = stop_day
                while day <= ends.astimezone(zone).date() and eligible < budget:
                    label = day.isoformat()
                    if closed_by_expiry(venue, label) and not closed_by_stop(venue, label):
                        eligible += 1
                    day += timedelta(days=1)
                budget = eligible
            row = {**exposure, "remaining_declared_sessions": remaining, "eligible_model_sessions": budget,
                   "expires_at": shock["expires_at"], "node_id": shock["node_id"],
                   "intensity": shock["intensity"], "event_id": shock["source_id"], "revision": shock["revision"],
                   "source_url": shock["source_url"], "source_sha256": shock["primary_sha256"],
                   "known_at": shock["known_at"]}
            grouped.setdefault((row["node_id"], row["source_sha256"]), []).append(row)
    return [min(rows, key=lambda row: (row["eligible_model_sessions"], row["known_at"], row["event_id"]))
            for rows in grouped.values() if len({row["direction"] for row in rows}) == 1]


def propagate_regional_impulses(
    node_intensities: dict[str, float],
    target_betas: dict[str, float],
    *,
    vol_only_intensities: dict[str, float] | None = None,
    direct_shocks: list[dict[str, Any]] | None = None,
    target_news: list[dict[str, Any]] | None = None,
    erp_duration_mult: float = 1.05,
    max_val_pct: float = 16.0,
    max_erp_bp: float = 130.0,
    max_drift_5d_pct: float = 4.8,
    max_drift_20d_pct: float = 9.0,
) -> dict[str, Any]:
    """Propagate saturated 35-node regional intensities + `vol_only` catalysts + direct shocks.

    Guarantees:
      - Smooth per-node `tanh` saturation.
      - L2 quadrature aggregation of independent positive volatility shocks.
      - Exact monotonic 3-leg additive valuation bridge (`macro_rate_fx_adj_pct + causal_news_adj_pct
        - haircut_adj_pct == total_val_adj_pct`) scaled strictly by `sat_ratio = tanh(u) / u`.
    """
    val_pct = 0.0
    erp_bp = 0.0
    drift_5d = 0.0
    drift_20d = 0.0
    pos_vol_sq = 0.0
    neg_vol_sum = 0.0
    tail_skew = 0.0
    haircut_pct = 0.0
    raw_macro_val = 0.0
    raw_news_val = 0.0
    contributions: list[dict[str, Any]] = []

    def _accum_vol(node: RegionalFactorNode, sat_i: float, beta: float, *, vol_only: bool) -> float:
        nonlocal pos_vol_sq, neg_vol_sum
        mag = abs(sat_i * beta)
        if vol_only:
            dv_v = mag * abs(node.unit_vol_mult)
            pos_vol_sq += dv_v * dv_v
            return dv_v
        if node.unit_vol_mult < 0.0:
            if sat_i * beta > 0.0:
                comp = mag * abs(node.unit_vol_mult)
                neg_vol_sum += comp
                return -comp
            dv_v = mag * abs(node.unit_vol_mult)
            pos_vol_sq += dv_v * dv_v
            return dv_v
        if node.is_stress_node and sat_i < 0.0:
            comp = 0.25 * mag * abs(node.unit_vol_mult)
            neg_vol_sum += comp
            return -comp
        dv_v = mag * abs(node.unit_vol_mult)
        pos_vol_sq += dv_v * dv_v
        return dv_v

    for nid, raw_i in node_intensities.items():
        node = REGIONAL_FACTOR_NODES.get(nid)
        if not node or abs(raw_i) < 1e-6:
            continue
        beta = float(target_betas.get(nid, 0.0))
        if abs(beta) < 1e-6:
            continue
        sat_i = saturate_intensity(raw_i, node.saturation_cap)
        signed = sat_i * beta  # Positive = bullish for target; Negative = bearish for target

        dv = signed * node.unit_val_pct
        raw_de = -signed * node.unit_erp_bp
        # Guard: crisis hedge beneficiaries shouldn't get artificial ERP compression during stress
        if node.is_stress_node and sat_i > 0.0 and signed > 0.0 and raw_de < 0.0:
            de = 0.0
        else:
            de = raw_de
        d5 = signed * node.unit_drift_5d_pct
        d20 = signed * node.unit_drift_20d_pct
        dvol = _accum_vol(node, sat_i, beta, vol_only=False)
        raw_skew = signed * node.unit_tail_skew
        if node.is_stress_node and sat_i > 0.0 and signed > 0.0 and raw_skew > 0.0:
            dskew = min(0.08, raw_skew * 0.35)
        else:
            dskew = raw_skew

        val_pct += dv
        erp_bp += de
        drift_5d += d5
        drift_20d += d20
        tail_skew += dskew
        eff_val = dv - (de / 10.0) * erp_duration_mult
        if nid in MACRO_RATE_FX_NODES:
            raw_macro_val += eff_val
        else:
            raw_news_val += eff_val

        contributions.append(
            {
                "node_id": nid,
                "region": node.region,
                "region_zh": SATELLITE_REGIONS[node.region]["short_zh"],
                "name_zh": node.name_zh,
                "intensity": round(sat_i, 3),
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

    for nid, raw_v in (vol_only_intensities or {}).items():
        node = REGIONAL_FACTOR_NODES.get(nid)
        if not node or abs(raw_v) < 1e-6:
            continue
        beta = float(target_betas.get(nid, 0.0))
        if abs(beta) < 1e-6:
            continue
        sat_v = saturate_intensity(abs(raw_v), node.saturation_cap)
        dvol = _accum_vol(node, sat_v, beta, vol_only=True)
        if dvol >= 0.015:
            contributions.append(
                {
                    "node_id": nid,
                    "region": node.region,
                    "region_zh": SATELLITE_REGIONS[node.region]["short_zh"],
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

    for ds in direct_shocks or []:
        nid = str(ds.get("node_id") or "")
        node = REGIONAL_FACTOR_NODES.get(nid)
        raw_i = float(ds.get("intensity") or 0.0)
        dh = max(0.0, float(ds.get("haircut_pct") or 0.0))
        bonus_pct = float(ds.get("bonus_pct") or 0.0)
        if abs(raw_i) < 1e-6 and dh <= 0.0 and abs(bonus_pct) < 1e-6:
            continue
        if node is not None:
            sat_i = saturate_intensity(raw_i, node.saturation_cap)
            beta = float(ds.get("beta", -1.0 if node.is_stress_node else 1.0))
            signed = sat_i * beta
            dv = signed * node.unit_val_pct + bonus_pct
            de = -signed * node.unit_erp_bp
            d5 = signed * node.unit_drift_5d_pct
            d20 = signed * node.unit_drift_20d_pct
            dvol = _accum_vol(node, sat_i, beta, vol_only=False)
            dskew = signed * node.unit_tail_skew
            reg = str(ds.get("region") or node.region)
            reg_zh = str(ds.get("region_zh") or (SATELLITE_REGIONS[reg]["short_zh"] if reg in SATELLITE_REGIONS else "跨境通道"))
            n_zh = str(ds.get("label_zh") or node.name_zh)
        else:
            dv = bonus_pct
            de = d5 = d20 = dvol = dskew = 0.0
            sat_i = raw_i
            beta = 1.0
            reg = str(ds.get("region") or "global")
            reg_zh = "跨区"
            n_zh = str(ds.get("label_zh") or nid or "直接工具摩擦")

        val_pct += dv
        erp_bp += de
        drift_5d += d5
        drift_20d += d20
        tail_skew += dskew
        haircut_pct += dh
        eff_val = dv - (de / 10.0) * erp_duration_mult
        if nid in MACRO_RATE_FX_NODES:
            raw_macro_val += eff_val
        else:
            raw_news_val += eff_val

        contributions.append(
            {
                "node_id": nid or "DIRECT_FRICTION",
                "region": reg,
                "region_zh": reg_zh,
                "name_zh": n_zh,
                "reason_zh": str(ds.get("reason_zh") or ""),
                "intensity": round(sat_i, 3),
                "beta": round(beta, 3),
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

    scoped_results = []
    for event in target_news or []:
        node = REGIONAL_FACTOR_NODES[event["node_id"]]
        beta = abs(float(target_betas.get(node.node_id, 0.0)))
        signed = math.copysign(saturate_intensity(event["intensity"], node.saturation_cap) * beta,
                               1 if event["direction"] == "up" else -1)
        # A signed short-term exposure only adjusts an existing matching return horizon.
        # A fair-value or volatility adjustment requires its own economic evidence.
        horizons = [horizon for horizon in (5, 20) if beta and event["eligible_model_sessions"] >= horizon]
        d5 = signed * abs(node.unit_drift_5d_pct) if 5 in horizons else 0.0
        d20 = signed * abs(node.unit_drift_20d_pct) if 20 in horizons else 0.0
        drift_5d += d5
        drift_20d += d20
        scoped_results.append({**event, "modelled_horizons": horizons,
                               "drift_5d_pct": round(d5, 3), "drift_20d_pct": round(d20, 3)})

    erp_val_equiv_pct = -(erp_bp / 10.0) * erp_duration_mult
    total_val_adj_raw = val_pct + erp_val_equiv_pct - haircut_pct
    total_val_adj_pct = saturate_intensity(total_val_adj_raw, max_val_pct)
    sat_ratio = 1.0 if abs(total_val_adj_raw) < 1e-9 else (total_val_adj_pct / total_val_adj_raw)

    macro_val_adj_pct = raw_macro_val * sat_ratio
    news_val_adj_pct = raw_news_val * sat_ratio
    haircut_adj_pct = haircut_pct * sat_ratio

    erp_bp_clamped = saturate_intensity(erp_bp, max_erp_bp)
    drift_5d_clamped = saturate_intensity(drift_5d, max_drift_5d_pct)
    drift_20d_clamped = saturate_intensity(drift_20d, max_drift_20d_pct)

    net_vol_delta = math.sqrt(pos_vol_sq) - min(0.22, neg_vol_sum)
    vol_multiplier = max(0.82, min(1.85, 1.0 + net_vol_delta))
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
            raw_eff = (
                float(c.get("val_pct") or 0.0)
                - (float(c.get("erp_bp") or 0.0) / 10.0) * erp_duration_mult
                - float(c.get("haircut_pct") or 0.0)
            )
            c["eff_val_pct"] = round(raw_eff * sat_ratio, 2)

    return {
        "total_val_adj_pct": round(total_val_adj_pct, 2),
        "macro_rate_fx_adj_pct": round(macro_val_adj_pct, 2),
        "causal_news_adj_pct": round(news_val_adj_pct, 2),
        "haircut_adj_pct": round(haircut_adj_pct, 2),
        "haircut_pct": round(haircut_pct, 2),
        "erp_shift_bp": round(erp_bp_clamped, 1),
        "sat_ratio": round(sat_ratio, 4),
        "drift_5d_pct": round(drift_5d_clamped, 2),
        "drift_20d_pct": round(drift_20d_clamped, 2),
        "scoped_news": scoped_results,
        "vol_multiplier": round(vol_multiplier, 3),
        "tail_skew": round(tail_skew_clamped, 3),
        "top_drivers": contributions[:8],
        "driver_count": len(contributions),
    }

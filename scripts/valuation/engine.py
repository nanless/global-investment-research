"""Single Transparent Valuation Engine SSOT (100% Pure Stdlib, Zero ML Overfitting).

Replaces fragile daily-refit Ridge ML weights with 8 transparent industry-specific
economic valuation paradigms, hard accounting quality guardrails, and a fixed-weight
economic composite Z-score:

  Composite Z = 40% Valuation + 40% Quality/Profitability + 20% Balance-Sheet/Cash-Flow Safety
  (standardized within industry peer group, winsorized strictly to [-3.0, +3.0]).

The 8 Economic Valuation Paradigms:
  1. `banks_pb_rotce`:       Banks & balance-sheet financials (P/TBV vs ROTCE - Ke; NEVER total P/B vs ROTCE!)
  2. `insurers_pev_nbv`:     Insurers (P/EV + NBV growth + 10Y sovereign rate sensitivity)
  3. `reits_p_affo`:         REITs & core rental property (P/AFFO + implied Cap Rate vs 10Y spread; NO double-counting NOI!)
  4. `saas_rule_of_40`:      SaaS / AI Software (Rule of 40 + EV/Rev + SBC-adj FCF yield; NEVER TSLA/RKLB!)
  5. `semi_normalized_pe`:   Semiconductors / Hardware (Cross-cycle normalized PE + EV/Sales + CapEx/inventory cycle)
  6. `cyclical_mid_cycle`:   Upstream Cyclicals / Shipping / Energy / Mining (Mid-cycle EV/EBITDA + peak-ROE trap guard!)
  7. `utility_dividend_ddm`: Utilities / Telecom / High-Dividend (DDM + after-tax dividend yield minus 10Y sovereign yield)
  8. `core_consumer_pharma`: Consumer / Pharma / Internet / Industrials (Core PE/EV-EBITDA vs anchor + ROIC moat + FCF)
"""

from __future__ import annotations

from collections.abc import Mapping
import math
import statistics
from typing import Any

try:
    from ..gir_core import gold_authorization, json_io, tax_rules as default_tax_rules
    from . import forensic_stdlib
except ImportError:  # Direct invocation with scripts/ on sys.path
    from gir_core import gold_authorization, json_io, tax_rules as default_tax_rules  # type: ignore[no-redef]
    from valuation import forensic_stdlib  # type: ignore[no-redef]


# =============================================================================
# 1. Fixed Economic Weights & Paradigm Taxonomy
# =============================================================================

COMPOSITE_WEIGHTS: dict[str, float] = {
    "valuation": 0.40,
    "quality": 0.40,
    "safety": 0.20,
}

Z_WINSOR_BOUNDS: tuple[float, float] = (-3.0, 3.0)

VALID_PARADIGMS: tuple[str, ...] = (
    "banks_pb_rotce",
    "insurers_pev_nbv",
    "reits_p_affo",
    "saas_rule_of_40",
    "semi_normalized_pe",
    "cyclical_mid_cycle",
    "utility_dividend_ddm",
    "core_consumer_pharma",
)

PARADIGM_METADATA: dict[str, dict[str, Any]] = {
    "banks_pb_rotce": {
        "label_zh": "银行/资本负债表金融（P/TBV vs ROTCE-Ke）",
        "primary_metrics": ("p_tbv", "rotce_pct", "nim_pct", "npl_ratio_pct", "provision_coverage_pct"),
        "rule_note": "Strictly compare P/TBV against (ROTCE - Ke); never equate total P/B with P/TBV.",
    },
    "insurers_pev_nbv": {
        "label_zh": "保险（P/EV + NBV增速 + 10Y利率敏感度）",
        "primary_metrics": ("p_ev", "nbv_growth_pct", "combined_ratio_pct", "sovereign_10y_pct"),
        "rule_note": "Anchor life insurers on P/EV & NBV growth and P&C on combined ratio + sovereign 10Y sensitivity.",
    },
    "reits_p_affo": {
        "label_zh": "REITs与核心收租地产（P/AFFO + 隐含Cap Rate利差）",
        "primary_metrics": ("p_affo", "implied_cap_rate_pct", "dividend_yield_pct", "sovereign_10y_pct"),
        "rule_note": "Evaluate P/AFFO and implied Cap Rate spread over 10Y sovereign yield once; never double-count NOI growth.",
    },
    "saas_rule_of_40": {
        "label_zh": "SaaS与AI软件（Rule of 40 + EV/Rev + 扣SBC自由现金流）",
        "primary_metrics": ("rule_of_40_pct", "ev_to_rev", "sbc_adj_fcf_yield_pct", "rev_yoy_pct"),
        "rule_note": "Pure recurring software/cloud platforms only; never stuff auto/aerospace hardware (TSLA/RKLB) here.",
    },
    "semi_normalized_pe": {
        "label_zh": "半导体与算力硬件（跨周期正常化PE + EV/Sales + 资本开支/库存周期）",
        "primary_metrics": ("normalized_pe", "pe_ttm", "ev_to_sales", "rev_yoy_pct"),
        "rule_note": "Cross-cycle normalized earnings & inventory/CapEx cycle positioning.",
    },
    "cyclical_mid_cycle": {
        "label_zh": "上游周期/航运/能源/矿业（周期中枢EV/EBITDA + 现金成本 + 顶峰PE陷阱门控）",
        "primary_metrics": ("mid_cycle_ev_ebitda", "pb", "roe_pct", "fcf_yield_pct"),
        "rule_note": "Guard against crowning cycle-peak low TTM PE stocks (e.g. 601919) as #1 undervalued.",
    },
    "utility_dividend_ddm": {
        "label_zh": "公用事业/电信高股息（DDM + 税后股息率减10Y国债利差）",
        "primary_metrics": ("after_tax_dividend_yield_pct", "dividend_spread_vs_10y_bp", "pe_ttm"),
        "rule_note": "Anchor on after-tax dividend yield spread over 10Y sovereign yield and DDM stability.",
    },
    "core_consumer_pharma": {
        "label_zh": "核心消费/医药/互联网/工业制造（Core PE/EV-EBITDA + ROIC护城河 + FCF转化）",
        "primary_metrics": ("pe_ttm", "roic_pct", "roe_pct", "fcf_yield_pct"),
        "rule_note": "Core earnings multiple vs peer anchor, ROIC/ROE durability, and cash-flow conversion.",
    },
}

# Explicit high-precision ticker overrides for the 231-stock universe (ensuring ZERO misclassifications!)
_PARADIGM_BY_TICKER: dict[str, str] = {
    # 1. banks_pb_rotce (Commercial banks & balance-sheet broker-dealers)
    "a-share:601398": "banks_pb_rotce",
    "a-share:600036": "banks_pb_rotce",
    "a-share:600919": "banks_pb_rotce",
    "a-share:600030": "banks_pb_rotce",
    "a-share:601211": "banks_pb_rotce",
    "hk-stock:00005.HK": "banks_pb_rotce",
    "hk-stock:00939.HK": "banks_pb_rotce",
    "hk-stock:01398.HK": "banks_pb_rotce",
    "hk-stock:02388.HK": "banks_pb_rotce",
    "hk-stock:02888.HK": "banks_pb_rotce",
    "hk-stock:03968.HK": "banks_pb_rotce",
    "hk-stock:06030.HK": "banks_pb_rotce",
    "us-stock:JPM": "banks_pb_rotce",
    "us-stock:GS": "banks_pb_rotce",
    "us-stock:SCHW": "banks_pb_rotce",

    # 2. insurers_pev_nbv
    "a-share:601318": "insurers_pev_nbv",
    "a-share:601601": "insurers_pev_nbv",
    "a-share:601628": "insurers_pev_nbv",
    "hk-stock:01299.HK": "insurers_pev_nbv",
    "hk-stock:02318.HK": "insurers_pev_nbv",
    "hk-stock:02328.HK": "insurers_pev_nbv",
    "hk-stock:02628.HK": "insurers_pev_nbv",
    "us-stock:CB": "insurers_pev_nbv",
    "us-stock:BRK.B": "insurers_pev_nbv",

    # 3. reits_p_affo
    "hk-stock:00823.HK": "reits_p_affo",
    "hk-stock:00016.HK": "reits_p_affo",
    "us-stock:EQIX": "reits_p_affo",
    "us-stock:PLD": "reits_p_affo",

    # 4. saas_rule_of_40 (Pure recurring SaaS / Enterprise Cloud / AI Software ONLY — NEVER TSLA/RKLB!)
    "a-share:688111": "saas_rule_of_40",
    "us-stock:CRM": "saas_rule_of_40",
    "us-stock:NOW": "saas_rule_of_40",
    "us-stock:CRWD": "saas_rule_of_40",
    "us-stock:FTNT": "saas_rule_of_40",
    "us-stock:PLTR": "saas_rule_of_40",
    "us-stock:ORCL": "saas_rule_of_40",
    "us-stock:MSFT": "saas_rule_of_40",
    "us-stock:ANT": "saas_rule_of_40",

    # 5. semi_normalized_pe (Semiconductors, Foundries, Semicap, Optical Transceivers, Hardware OEMs)
    "a-share:002371": "semi_normalized_pe",
    "a-share:002463": "semi_normalized_pe",
    "a-share:002475": "semi_normalized_pe",
    "a-share:300308": "semi_normalized_pe",
    "a-share:300502": "semi_normalized_pe",
    "a-share:600584": "semi_normalized_pe",
    "a-share:601138": "semi_normalized_pe",
    "a-share:603019": "semi_normalized_pe",
    "a-share:603501": "semi_normalized_pe",
    "a-share:603986": "semi_normalized_pe",
    "a-share:688008": "semi_normalized_pe",
    "a-share:688012": "semi_normalized_pe",
    "a-share:688041": "semi_normalized_pe",
    "a-share:688256": "semi_normalized_pe",
    "a-share:688981": "semi_normalized_pe",
    "hk-stock:00522.HK": "semi_normalized_pe",
    "hk-stock:00981.HK": "semi_normalized_pe",
    "hk-stock:01347.HK": "semi_normalized_pe",
    "hk-stock:02382.HK": "semi_normalized_pe",
    "hk-stock:02475.HK": "semi_normalized_pe",
    "hk-stock:03308.HK": "semi_normalized_pe",
    "us-stock:NVDA": "semi_normalized_pe",
    "us-stock:AVGO": "semi_normalized_pe",
    "us-stock:AMD": "semi_normalized_pe",
    "us-stock:TSM": "semi_normalized_pe",
    "us-stock:ASML": "semi_normalized_pe",
    "us-stock:KLAC": "semi_normalized_pe",
    "us-stock:LRCX": "semi_normalized_pe",
    "us-stock:SNPS": "semi_normalized_pe",
    "us-stock:ANET": "semi_normalized_pe",
    "us-stock:COHR": "semi_normalized_pe",
    "us-stock:ADI": "semi_normalized_pe",
    "us-stock:MU": "semi_normalized_pe",
    "us-stock:DELL": "semi_normalized_pe",

    # 6. cyclical_mid_cycle (Shipping, Oil & Gas, Coal, Metals & Mining, Steel, Chemicals, Airlines, Hogs)
    "a-share:601919": "cyclical_mid_cycle",
    "a-share:601872": "cyclical_mid_cycle",
    "a-share:600938": "cyclical_mid_cycle",
    "a-share:601857": "cyclical_mid_cycle",
    "a-share:601088": "cyclical_mid_cycle",
    "a-share:601225": "cyclical_mid_cycle",
    "a-share:600547": "cyclical_mid_cycle",
    "a-share:601899": "cyclical_mid_cycle",
    "a-share:601600": "cyclical_mid_cycle",
    "a-share:603993": "cyclical_mid_cycle",
    "a-share:600111": "cyclical_mid_cycle",
    "a-share:600549": "cyclical_mid_cycle",
    "a-share:600019": "cyclical_mid_cycle",
    "a-share:600309": "cyclical_mid_cycle",
    "a-share:000792": "cyclical_mid_cycle",
    "a-share:002714": "cyclical_mid_cycle",
    "hk-stock:01919.HK": "cyclical_mid_cycle",
    "hk-stock:01138.HK": "cyclical_mid_cycle",
    "hk-stock:00293.HK": "cyclical_mid_cycle",
    "hk-stock:00857.HK": "cyclical_mid_cycle",
    "hk-stock:00883.HK": "cyclical_mid_cycle",
    "hk-stock:01088.HK": "cyclical_mid_cycle",
    "hk-stock:01378.HK": "cyclical_mid_cycle",
    "hk-stock:02600.HK": "cyclical_mid_cycle",
    "hk-stock:02899.HK": "cyclical_mid_cycle",
    "hk-stock:03993.HK": "cyclical_mid_cycle",
    "us-stock:XOM": "cyclical_mid_cycle",
    "us-stock:CVX": "cyclical_mid_cycle",
    "us-stock:SLB": "cyclical_mid_cycle",
    "us-stock:LNG": "cyclical_mid_cycle",
    "us-stock:WMB": "cyclical_mid_cycle",
    "us-stock:CCJ": "cyclical_mid_cycle",
    "us-stock:NEM": "cyclical_mid_cycle",
    "us-stock:FCX": "cyclical_mid_cycle",

    # 7. utility_dividend_ddm (Regulated Utilities, Power, Telecom, Concession Rail)
    "a-share:600900": "utility_dividend_ddm",
    "a-share:601985": "utility_dividend_ddm",
    "a-share:600941": "utility_dividend_ddm",
    "a-share:601816": "utility_dividend_ddm",
    "hk-stock:00002.HK": "utility_dividend_ddm",
    "hk-stock:00006.HK": "utility_dividend_ddm",
    "hk-stock:00836.HK": "utility_dividend_ddm",
    "hk-stock:01038.HK": "utility_dividend_ddm",
    "hk-stock:01816.HK": "utility_dividend_ddm",
    "hk-stock:00728.HK": "utility_dividend_ddm",
    "hk-stock:00941.HK": "utility_dividend_ddm",
    "hk-stock:06823.HK": "utility_dividend_ddm",
    "us-stock:SO": "utility_dividend_ddm",
    "us-stock:CEG": "utility_dividend_ddm",
    "us-stock:VST": "utility_dividend_ddm",
    "us-stock:TMUS": "utility_dividend_ddm",

    # Explicit non-SaaS / non-cyclical / non-semi anchors (auto / aerospace / hardware / infra / consumer / luxury)
    "a-share:300274": "core_consumer_pharma",
    "hk-stock:06181.HK": "core_consumer_pharma",
    "us-stock:GE": "core_consumer_pharma",
    "us-stock:TSLA": "core_consumer_pharma",
    "us-stock:RKLB": "core_consumer_pharma",
    "us-stock:AAPL": "core_consumer_pharma",
    "us-stock:CRWV": "core_consumer_pharma",
    "us-stock:MSTR": "core_consumer_pharma",
}

# Shipping & acute supercycle peak-trap codes (never crown #1 cheap on low trailing P/E!)
CYCLICAL_PEAK_TRAP_WATCH_CODES: frozenset[str] = frozenset({
    "601919",
    "01919.HK",
    "601872",
    "01138.HK",
    "002714",
    "000792",
})

# Default WACC / Cost of Equity hurdles by market (%)
DEFAULT_WACC_BY_MARKET: dict[str, float] = {
    "a-share": 7.5,
    "hk-stock": 8.5,
    "us-stock": 9.0,
}

# Dynamic bank cost-of-equity anchor: max(rf_10y, 2.2%) + ERP_bank_prior (5.5%)
BANK_RF_FLOOR_PCT: float = 2.2
BANK_ERP_PRIOR_PCT: float = 5.5

# Regulatory & delisting hard-block registries (PBOC 银发〔2026〕42号 & delisted tickers)
CRYPTO_COMPLIANCE_BLOCKED_CODES: frozenset[str] = frozenset({
    "COIN",
    "MSTR",
})

DELISTED_BLOCKED_CODES: frozenset[str] = frozenset({
    "00011",
    "00011.HK",
})

# Missing-pillar gentle shrinkage toward neutral 0: weighted_sum / (avail + 0.25 * (1 - avail))
MISSING_PILLAR_SHRINKAGE_LAMBDA: float = 0.25

# Peer-group robust MAD winsorization before pooling mean/variance when n >= 4
MAD_WINSOR_MIN_N: int = 4
MAD_WINSOR_SCALE: float = 1.4826
MAD_WINSOR_SIGMA_MULT: float = 3.5

# Pseudo-defensive staple codes subject to high-PE valuation cap (>26x) in core_consumer_pharma
PSEUDO_DEFENSIVE_STAPLE_CODES: frozenset[str] = frozenset({
    "COST",
    "WMT",
    "PG",
    "KO",
    "CL",
})

# Hierarchical Empirical Bayes (EB) shrinkage strength & deterministic economic priors (mu_0, sigma_0)
EB_PRIOR_K0: float = 3.0

SIGNAL_BASIS_ECONOMIC_PRIORS: dict[str, tuple[float, float]] = {
    # Valuation pillar bases
    "after_tax_dy_minus_10y_ddm": (0.50, 1.25),
    "affo_yield_minus_10y_no_noi_double_count": (0.65, 1.10),
    "affo_yield_minus_10y": (0.65, 1.10),
    "distribution_yield_minus_10y": (0.65, 1.10),
    "p_tbv_vs_rotce_ke": (0.0, 25.0),
    "sbc_adj_fcf_yield": (3.5, 2.5),
    "rule_of_40_per_ev_rev": (6.0, 3.0),
    "inverse_p_ev": (100.0, 35.0),
    "inverse_mid_cycle_ev_ebitda": (12.5, 4.5),
    "core_earnings_yield": (6.0, 3.0),
    "core_ey_and_fcf_yield": (6.0, 3.0),
    "core_fcf_yield": (4.0, 3.0),
    "earnings_yield_tbv_pending": (10.0, 4.0),
    "earnings_yield_insurer_fallback": (9.0, 3.5),
    "earnings_yield_saas_fallback": (3.5, 2.0),
    "normalized_earnings_yield": (4.5, 2.5),
    "semi_earnings_yield_fallback": (4.5, 2.5),
    "pb_and_dampened_ey_cyclical": (7.0, 3.0),
    "dampened_ey_cyclical": (7.0, 3.0),
    "ey_minus_10y_utility_fallback": (3.0, 2.0),
    "ey_minus_10y_reit_fallback": (2.5, 2.0),
    "inverse_pb_reit_fallback": (80.0, 35.0),
    "inverse_pb_cyclical": (7.0, 3.5),
    # Quality pillar bases
    "rotce_pct": (12.0, 4.5),
    "roe_pct": (12.0, 6.0),
    "roic_pct": (11.0, 6.0),
    "rule_of_40_pct": (40.0, 15.0),
    "rule_of_40_eff_pct": (40.0, 15.0),
    "operating_margin_pct": (18.0, 12.0),
    "verified_growth_blend": (8.0, 12.0),
    "verified_rev_yoy_pct": (8.0, 12.0),
    # Safety pillar bases
    "bank_capital_and_provision_safety": (12.5, 2.5),
    "fcf_yield_pct": (4.0, 3.0),
    "ocf_to_op_profit_conversion": (10.0, 4.0),
    "interest_coverage": (8.0, 6.0),
    "cash_dividend_payout_proxy": (3.0, 2.0),
}

# Quality signal bases that share an identical economic scale and peer-pool together
_QUALITY_POOL_GROUP: dict[str, str] = {
    "rule_of_40_pct": "saas_rule_of_40_pool",
    "rule_of_40_eff_pct": "saas_rule_of_40_pool",
}

# Primary vs Secondary proxy classification for paradigm_maturity
_PRIMARY_VALUATION_BASES: frozenset[str] = frozenset({
    "p_tbv_vs_rotce_ke",
    "inverse_p_ev",
    "affo_yield_minus_10y_no_noi_double_count",
    "distribution_yield_minus_10y",
    "sbc_adj_fcf_yield",
    "rule_of_40_per_ev_rev",
    "normalized_earnings_yield",
    "inverse_mid_cycle_ev_ebitda",
    "pb_and_dampened_ey_cyclical",
    "after_tax_dy_minus_10y_ddm",
    "core_ey_and_fcf_yield",
    "core_earnings_yield",
    "core_fcf_yield",
})

_SECONDARY_VALUATION_BASES: frozenset[str] = frozenset({
    "earnings_yield_tbv_pending",
    "earnings_yield_insurer_fallback",
    "inverse_pb_reit_fallback",
    "ey_minus_10y_reit_fallback",
    "earnings_yield_saas_fallback",
    "semi_earnings_yield_fallback",
    "dampened_ey_cyclical",
    "inverse_pb_cyclical",
    "ey_minus_10y_utility_fallback",
    "loss_making_valuation_cap",
})

def _safe_float(val: Any) -> float | None:
    if isinstance(val, str):
        val = val.strip().rstrip("%")
    return json_io.safe_float(val)


def winsorize(val: float, lo: float = Z_WINSOR_BOUNDS[0], hi: float = Z_WINSOR_BOUNDS[1]) -> float:
    return max(lo, min(hi, float(val)))


def _canonical_key(market: str, code: str) -> str:
    mkt = str(market or "").strip().lower()
    raw = str(code or "").strip().upper()
    if ":" in raw:
        left, right = raw.split(":", 1)
        mkt = mkt or left.lower()
        raw = right
    if mkt == "hk-stock":
        raw = default_tax_rules.normalize_hk_code(raw)
    return f"{mkt}:{raw}"


def classify_valuation_paradigm(
    market: str,
    code: str,
    sector: str | None = None,
    name: str | None = None,
) -> str:
    """Deterministically assign one of the 8 economic valuation paradigms.

    Explicit ticker registry takes precedence (zero misclassifications across all 231 stocks,
    including TSLA/RKLB never in SaaS, SCHW/JPM/601398 in banks_pb_rotce, 601919 in cyclical_mid_cycle),
    with deterministic sector + name fallbacks for newly added securities.
    """
    ckey = _canonical_key(market, code)
    if ckey in _PARADIGM_BY_TICKER:
        return _PARADIGM_BY_TICKER[ckey]

    # Check bare code match for convenience when callers pass shortened codes
    bare = ckey.split(":", 1)[1] if ":" in ckey else ckey
    for reg_key, paradigm in _PARADIGM_BY_TICKER.items():
        if reg_key.split(":", 1)[1] == bare:
            return paradigm

    sec = str(sector or "").strip()
    nm = str(name or "").strip()
    sec_low = sec.lower()
    nm_low = nm.lower()

    # Deterministic fallback hierarchy
    if any(k in sec for k in ("银行",)) or any(k in nm for k in ("银行", "证券", "摩根", "高盛", "嘉信", "汇丰", "渣打")):
        return "banks_pb_rotce"
    if any(k in nm for k in ("保险", "人寿", "财险", "平安", "太保", "友邦", "安达")) or "insurance" in sec_low:
        return "insurers_pev_nbv"
    if any(k in sec for k in ("房地产", "地产建筑")) or "reit" in nm_low or "房产基金" in nm or "房托" in nm:
        return "reits_p_affo"
    if any(k in sec for k in ("公用事业", "电讯")) or any(k in nm for k in ("电力", "核电", "水电", "电信", "移动", "电讯", "基建")):
        return "utility_dividend_ddm"
    is_consumer_sector = any(c in sec for c in ("非必需性消费", "可选消费", "消费", "零售", "珠宝"))
    is_airline_cyclical = (
        "航空" in nm
        and "ge" not in nm_low
        and not any(x in sec for x in ("工业", "国防军工"))
    )
    is_gold_miner_name = "黄金" in nm and not is_consumer_sector
    if (
        any(k in sec for k in ("能源", "煤炭", "石油", "钢铁", "有色", "原材料", "基础化工"))
        or any(k in nm for k in ("海控", "海能", "轮船", "航运", "矿业", "铝业", "钼业", "稀土", "钨业"))
        or is_airline_cyclical
        or is_gold_miner_name
    ):
        return "cyclical_mid_cycle"
    is_opto_semi = "光电" in nm and "电源" not in nm
    if (
        any(k in nm for k in ("半导体", "芯片", "微电子", "集成电路", "中芯", "华虹", "英伟达", "博通", "美光", "阿斯麦"))
        or is_opto_semi
    ):
        return "semi_normalized_pe"
    if any(k in nm_low for k in ("saas", "software", "cloud", "cyber", "办公", "赛富时", "帕兰提尔", "飞塔")):
        return "saas_rule_of_40"
    return "core_consumer_pharma"


# =============================================================================
# 2. Hierarchical Empirical Bayes (EB) Z-Score Math (Pure Stdlib, Bessel n-1)
# =============================================================================

def _resolve_eb_prior(signal_basis: str | None) -> tuple[float, float] | None:
    """Resolve deterministic economic prior `(mu_0, sigma_0)` for a signal basis."""
    if not signal_basis:
        return None
    if signal_basis in SIGNAL_BASIS_ECONOMIC_PRIORS:
        return SIGNAL_BASIS_ECONOMIC_PRIORS[signal_basis]
    if "earnings_yield" in signal_basis or signal_basis.startswith("ey_"):
        return (6.0, 3.0)
    return None


def _mad_winsorize_peers(values: list[float]) -> list[float]:
    """Winsorize peer values to `median ± 3.5 * (1.4826 * MAD)` when `n >= 4`."""
    if len(values) < MAD_WINSOR_MIN_N:
        return list(values)
    med = statistics.median(values)
    mad = statistics.median([abs(x - med) for x in values])
    robust_sigma = MAD_WINSOR_SCALE * mad
    if robust_sigma <= 1e-12:
        return list(values)
    half_width = MAD_WINSOR_SIGMA_MULT * robust_sigma
    lo = med - half_width
    hi = med + half_width
    return [min(hi, max(lo, x)) for x in values]


def _resolve_bank_cost_of_equity(
    market: str,
    rf_10y_pct: float | None,
    *,
    erp_bank_prior_pct: float = BANK_ERP_PRIOR_PCT,
) -> tuple[float, str]:
    """Resolve bank cost of equity Ke (%): dynamic `max(rf_10y, 2.2%) + ERP` or market default."""
    if rf_10y_pct is not None and math.isfinite(rf_10y_pct):
        ke = max(float(rf_10y_pct), BANK_RF_FLOOR_PCT) + float(erp_bank_prior_pct)
        return round(ke, 4), "dynamic_rf_floor_plus_erp"
    return DEFAULT_WACC_BY_MARKET.get(str(market or "").strip().lower(), 9.0), "default_market_wacc"


def compute_shrunk_composite_z(
    weighted_sum: float,
    avail_weight: float,
    *,
    shrinkage_lambda: float = MISSING_PILLAR_SHRINKAGE_LAMBDA,
) -> float | None:
    """Shrink missing-pillar composite Z gently toward neutral 0:
    `weighted_sum / (avail_weight + shrinkage_lambda * (1.0 - avail_weight))`.
    """
    if avail_weight < 0.40 or not math.isfinite(weighted_sum) or not math.isfinite(avail_weight):
        return None
    missing_weight = max(0.0, 1.0 - avail_weight)
    denom = avail_weight + shrinkage_lambda * missing_weight
    if denom <= 1e-12:
        return None
    return round(winsorize(weighted_sum / denom), 4)


def _empirical_bayes_z_score(
    value: float,
    peers: list[float],
    *,
    signal_basis: str | None = None,
    higher_is_better: bool = True,
    k0: float = EB_PRIOR_K0,
) -> tuple[float | None, float, str]:
    """Compute winsorized Hierarchical Empirical Bayes Z-score with Bessel (n-1) variance.

    When peer sample size `n >= 4`, peer values are robustly winsorized to
    `median ± 3.5 * (1.4826 * MAD)` prior to pooling mean and variance so a single
    distorted multiple (e.g. outlier PE) cannot skew the whole peer distribution.

    Returns `(z_score, peer_shrinkage_weight, z_basis)`:
      - When an economic prior `(mu_0, sigma_0)` exists for `signal_basis`:
        * `n=1` singletons shrink toward the economic prior with `w_peer = 1/(1+k0)` instead of
          collapsing to `0.0`.
        * `n>=2` pools Bessel `n-1` sample variance with prior variance `k0 * sigma_0^2` over
          `(n - 1 + k0)` degrees of freedom, preventing `n=2` groups from locking to binary `±1.0`.
      - When no prior exists for `signal_basis`:
        * `n<2` returns `(0.0, 0.0, "peer_singleton_flat")`.
        * `n>=2` uses pure Bessel `n-1` sample standardization.
    """
    if not math.isfinite(value):
        return None, 0.0, "invalid_value"
    clean = [float(x) for x in peers if x is not None and math.isfinite(float(x))]
    pooled = _mad_winsorize_peers(clean)
    n = len(pooled)
    prior = _resolve_eb_prior(signal_basis)

    if prior is not None:
        mu_0, sigma_0 = prior
        if n == 0:
            w_peer = 0.0
            mu_post = mu_0
            sigma_post = sigma_0
            z_basis = "eb_prior_only"
        elif n == 1:
            w_peer = 1.0 / (1.0 + k0)
            mu_post = w_peer * pooled[0] + (1.0 - w_peer) * mu_0
            sigma_post = sigma_0
            z_basis = "eb_singleton_prior_shrunk"
        else:
            x_bar = sum(pooled) / n
            s2 = sum((x - x_bar) ** 2 for x in pooled) / (n - 1)
            w_peer = n / (n + k0)
            mu_post = (n * x_bar + k0 * mu_0) / (n + k0)
            var_post = ((n - 1) * s2 + k0 * (sigma_0 ** 2)) / ((n - 1) + k0)
            sigma_post = math.sqrt(max(var_post, 1e-12))
            z_basis = "eb_hierarchical_pooled"
        if sigma_post < 1e-6:
            return 0.0, round(w_peer, 4), z_basis
        z = (value - mu_post) / sigma_post
        if not higher_is_better:
            z = -z
        return round(winsorize(z), 4), round(w_peer, 4), z_basis

    if n < 2:
        return 0.0, 0.0, "peer_singleton_flat"
    mean_v = sum(pooled) / n
    var = sum((x - mean_v) ** 2 for x in pooled) / (n - 1)
    std_v = math.sqrt(var)
    if std_v < 1e-6:
        return 0.0, 1.0, "peer_sample_bessel"
    z = (value - mean_v) / std_v
    if not higher_is_better:
        z = -z
    return round(winsorize(z), 4), 1.0, "peer_sample_bessel"


def _robust_z_score(
    value: float,
    peers: list[float],
    *,
    higher_is_better: bool = True,
    signal_basis: str | None = None,
    k0: float = EB_PRIOR_K0,
) -> float | None:
    """Compute winsorized peer-group / Empirical Bayes Z-score with Bessel (n-1) safety."""
    z_val, _, _ = _empirical_bayes_z_score(
        value,
        peers,
        signal_basis=signal_basis,
        higher_is_better=higher_is_better,
        k0=k0,
    )
    return z_val


def _effective_saas_rule_of_40(rec: dict[str, Any]) -> tuple[float | None, bool]:
    """Return `(effective_rule_of_40_pct, dilution_drag_applied)` adjusting for SBC dilution when available."""
    r40 = _safe_float(rec.get("rule_of_40_pct"))
    if r40 is None:
        return None, False
    sbc_to_rev = _safe_float(rec.get("sbc_to_rev_pct"))
    sbc_dil = _safe_float(rec.get("sbc_dilution_pct"))
    share_dil = _safe_float(rec.get("share_dilution_pct"))
    if sbc_to_rev is not None and sbc_to_rev > 0.0:
        return round(r40 - sbc_to_rev, 3), True
    if sbc_dil is not None and sbc_dil > 0.0:
        return round(r40 - 2.0 * sbc_dil, 3), True
    if share_dil is not None and share_dil > 0.0:
        return round(r40 - 2.0 * share_dil, 3), True
    return round(r40, 3), False


def _stock_valuation_raw_signal(
    rec: dict[str, Any],
    paradigm: str,
    sovereign_10y_pct: float | None,
    *,
    bank_erp_prior_pct: float = BANK_ERP_PRIOR_PCT,
) -> tuple[float | None, str]:
    """Extract higher-is-cheaper raw valuation yield/signal strictly from verified fields."""
    pe = _safe_float(rec.get("pe_ttm"))
    pb = _safe_float(rec.get("pb"))
    p_tbv = _safe_float(rec.get("p_tbv"))
    p_ev = _safe_float(rec.get("p_ev"))
    p_affo = _safe_float(rec.get("p_affo"))
    if p_affo is None:
        p_affo = _safe_float(rec.get("affo_multiple"))
    dy = _safe_float(rec.get("dividend_yield_pct"))
    fcf_y = _safe_float(rec.get("fcf_yield_pct"))
    ev_rev = _safe_float(rec.get("ev_to_rev"))

    # 1. Banks: prefer P/TBV vs ROTCE; NEVER confuse total P/B with P/TBV!
    if paradigm == "banks_pb_rotce":
        rotce = _safe_float(rec.get("rotce_pct"))
        if p_tbv is not None and p_tbv > 0.05 and rotce is not None:
            effective_rf = (
                sovereign_10y_pct
                if sovereign_10y_pct is not None
                else _safe_float(rec.get("rf_10y_pct"))
            )
            rec_erp = _safe_float(rec.get("bank_erp_prior_pct"))
            ke, _ = _resolve_bank_cost_of_equity(
                str(rec.get("market") or ""),
                effective_rf,
                erp_bank_prior_pct=rec_erp if rec_erp is not None else bank_erp_prior_pct,
            )
            justified_ptbv = max(0.35, (rotce - 2.0) / max(3.0, ke - 2.0))
            return round((justified_ptbv / p_tbv - 1.0) * 100.0, 3), "p_tbv_vs_rotce_ke"
        if pe is not None and pe > 0.5:
            # Keep peer-group fallback strictly on uniform earnings-yield scale (never penalize dividend payers!)
            return round(100.0 / pe, 3), "earnings_yield_tbv_pending"
        return None, "missing_valuation_input"

    # 2. Insurers: prefer P/EV; fallback to uniform earnings yield
    if paradigm == "insurers_pev_nbv":
        if p_ev is not None and p_ev > 0.05:
            return round(100.0 / p_ev, 3), "inverse_p_ev"
        if pe is not None and pe > 0.5:
            return round(100.0 / pe, 3), "earnings_yield_insurer_fallback"
        return None, "missing_valuation_input"

    # 3. REITs: prefer P/AFFO spread over 10Y (NO double-counting NOI growth!)
    if paradigm == "reits_p_affo":
        if sovereign_10y_pct is not None and p_affo is not None and p_affo > 0.5:
            affo_yield = 100.0 / p_affo
            return round(affo_yield - sovereign_10y_pct, 3), "affo_yield_minus_10y_no_noi_double_count"
        if sovereign_10y_pct is not None and dy is not None and dy > 0.0:
            return round(dy - sovereign_10y_pct, 3), "distribution_yield_minus_10y"
        if pb is not None and pb > 0.05:
            return round(100.0 / pb, 3), "inverse_pb_reit_fallback"
        if sovereign_10y_pct is not None and pe is not None and pe > 0.5:
            return round(100.0 / pe - sovereign_10y_pct, 3), "ey_minus_10y_reit_fallback"
        return None, "missing_valuation_input"

    # 4. SaaS / AI Software: prefer SBC-adjusted FCF yield or Rule-of-40 (eff) / EV-to-Rev
    if paradigm == "saas_rule_of_40":
        sbc_fcf = _safe_float(rec.get("sbc_adj_fcf_yield_pct"))
        r40_eff, _ = _effective_saas_rule_of_40(rec)
        if sbc_fcf is not None:
            return round(sbc_fcf, 3), "sbc_adj_fcf_yield"
        if r40_eff is not None and ev_rev is not None and ev_rev > 0.1:
            return round(r40_eff / ev_rev, 3), "rule_of_40_per_ev_rev"
        if pe is not None and pe > 0.5:
            return round(100.0 / pe, 3), "earnings_yield_saas_fallback"
        return None, "missing_valuation_input"

    # 5. Semiconductors / Hardware: cross-cycle normalized PE or dampened PE
    if paradigm == "semi_normalized_pe":
        raw_norm_pe = _safe_float(rec.get("normalized_pe"))
        norm_pe = pe if raw_norm_pe is None else raw_norm_pe
        if norm_pe is not None and norm_pe > 0.5:
            return round(100.0 / norm_pe, 3), ("normalized_earnings_yield" if raw_norm_pe is not None else "semi_earnings_yield_fallback")
        return None, "missing_valuation_input"

    # 6. Upstream Cyclicals / Shipping / Energy / Mining: mid-cycle EV/EBITDA or P/B anchor
    if paradigm == "cyclical_mid_cycle":
        mid_ev_ebitda = _safe_float(rec.get("mid_cycle_ev_ebitda"))
        if mid_ev_ebitda is None:
            mid_ev_ebitda = _safe_float(rec.get("ev_to_ebitda"))
        if mid_ev_ebitda is not None and mid_ev_ebitda > 0.5:
            return round(100.0 / mid_ev_ebitda, 3), "inverse_mid_cycle_ev_ebitda"
        if pb is not None and pb > 0.05 and pe is not None and pe > 0.5:
            # Blend inverse P/B with dampened earnings yield so low peak-PE alone doesn't dominate
            dampened_ey = min(12.0, 100.0 / pe)
            return round(0.55 * (10.0 / pb) + 0.45 * dampened_ey, 3), "pb_and_dampened_ey_cyclical"
        if pe is not None and pe > 0.5:
            return round(min(12.0, 100.0 / pe), 3), "dampened_ey_cyclical"
        if pb is not None and pb > 0.05:
            return round(10.0 / pb, 3), "inverse_pb_cyclical"
        return None, "missing_valuation_input"

    # 7. Utilities / Telecom / High-Dividend: after-tax dividend yield minus 10Y sovereign yield!
    if paradigm == "utility_dividend_ddm":
        if sovereign_10y_pct is None:
            return None, "missing_sovereign_10y"
        tax_prof = rec.get("tax_profile") or {}
        retention = 1.0
        mkt = str(rec.get("market") or "").lower()
        if mkt == "hk-stock":
            tau_sb = _safe_float(tax_prof.get("tau_sb"))
            tau_off = _safe_float(tax_prof.get("tau_offshore"))
            retention = tau_sb if tau_sb is not None else (tau_off if tau_off is not None else 0.80)
        elif mkt == "us-stock":
            retention = 0.80  # 10% US W-8BEN + 10% CN IIT top-up = 20% total
        if dy is not None and dy > 0.0:
            after_tax_dy = dy * retention
            return round(after_tax_dy - sovereign_10y_pct, 3), "after_tax_dy_minus_10y_ddm"
        if pe is not None and pe > 0.5:
            return round(100.0 / pe - sovereign_10y_pct, 3), "ey_minus_10y_utility_fallback"
        return None, "missing_valuation_input"

    # 8. Core Consumer / Pharma / Internet / Industrials
    if pe is not None and pe > 0.5:
        ey = 100.0 / pe
        if fcf_y is not None:
            return round(0.60 * ey + 0.40 * fcf_y, 3), "core_ey_and_fcf_yield"
        return round(ey, 3), "core_earnings_yield"
    if fcf_y is not None:
        return round(fcf_y, 3), "core_fcf_yield"
    return None, "missing_valuation_input"


def _stock_quality_raw_signal(rec: dict[str, Any], paradigm: str) -> tuple[float | None, str]:
    """Extract higher-is-better profitability/quality metric strictly from verified inputs."""
    roic = _safe_float(rec.get("roic_pct"))
    rotce = _safe_float(rec.get("rotce_pct"))
    roe = _safe_float(rec.get("roe_pct"))
    op_margin = _safe_float(rec.get("operating_margin_pct"))
    rev_yoy = _safe_float(rec.get("rev_yoy_pct"))
    ni_yoy = _safe_float(rec.get("ni_yoy_pct"))

    if paradigm == "banks_pb_rotce":
        if rotce is not None:
            return round(rotce, 3), "rotce_pct"
        if roe is not None:
            return round(roe, 3), "roe_pct"
    if paradigm == "saas_rule_of_40":
        r40_eff, dil_applied = _effective_saas_rule_of_40(rec)
        if r40_eff is not None:
            return round(r40_eff, 3), ("rule_of_40_eff_pct" if dil_applied else "rule_of_40_pct")
    if roic is not None:
        return round(roic, 3), "roic_pct"
    if roe is not None:
        return round(roe, 3), "roe_pct"
    if op_margin is not None:
        return round(op_margin, 3), "operating_margin_pct"
    if rev_yoy is not None and ni_yoy is not None:
        return round(0.5 * rev_yoy + 0.5 * max(-50.0, min(80.0, ni_yoy)), 3), "verified_growth_blend"
    if rev_yoy is not None:
        return round(rev_yoy, 3), "verified_rev_yoy_pct"
    return None, "missing_quality_input"


def _stock_safety_raw_signal(rec: dict[str, Any], paradigm: str) -> tuple[float | None, str]:
    """Extract higher-is-safer cash-flow / balance-sheet safety metric from verified inputs."""
    fcf_y = _safe_float(rec.get("fcf_yield_pct"))
    ocf_to_op = _safe_float(rec.get("ocf_to_op_profit"))
    icov = _safe_float(rec.get("interest_coverage"))
    prov_cov = _safe_float(rec.get("provision_coverage_pct"))
    cet1 = _safe_float(rec.get("cet1_pct"))
    dy = _safe_float(rec.get("dividend_yield_pct"))

    if paradigm == "banks_pb_rotce" and (cet1 is not None or prov_cov is not None):
        parts = []
        if cet1 is not None:
            parts.append(cet1)
        if prov_cov is not None:
            parts.append(prov_cov / 20.0)
        return round(sum(parts) / len(parts), 3), "bank_capital_and_provision_safety"
    if fcf_y is not None:
        return round(fcf_y, 3), "fcf_yield_pct"
    if ocf_to_op is not None:
        return round(max(-2.0, min(3.0, ocf_to_op)) * 10.0, 3), "ocf_to_op_profit_conversion"
    if icov is not None:
        return round(min(25.0, icov), 3), "interest_coverage"
    if dy is not None and dy > 0.0:
        return round(min(10.0, dy), 3), "cash_dividend_payout_proxy"
    return None, "missing_safety_input"


# =============================================================================
# 3. Hard Accounting Quality Guardrails & Stock Evaluation
# =============================================================================

def _evaluate_guardrails(
    rec: dict[str, Any],
    paradigm: str,
    *,
    gold_locked: bool | None = None,
    forensic_screen: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run hard accounting, compliance, delisting, balance-sheet, cyclical-peak, and gold guardrails."""
    mkt = str(rec.get("market") or "").strip().lower()
    code = str(rec.get("code") or "").strip().upper()
    ckey = _canonical_key(mkt, code)
    norm_code = ckey.split(":", 1)[1] if ":" in ckey else code
    bare_code = norm_code[:-3] if norm_code.endswith(".HK") else norm_code
    is_crypto_blocked = (
        norm_code in CRYPTO_COMPLIANCE_BLOCKED_CODES
        or bare_code in CRYPTO_COMPLIANCE_BLOCKED_CODES
        or code in CRYPTO_COMPLIANCE_BLOCKED_CODES
    )
    is_delisted_blocked = (
        norm_code in DELISTED_BLOCKED_CODES
        or bare_code in DELISTED_BLOCKED_CODES
        or code in DELISTED_BLOCKED_CODES
        or (bare_code.isdigit() and bare_code.zfill(5) in DELISTED_BLOCKED_CODES)
    )
    is_gold_exposed = (
        norm_code in gold_authorization.GOLD_LOCKED_STOCK_CODES
        or ckey in gold_authorization.GOLD_DOSSIER_KEYS
    )
    if gold_locked is not None:
        is_gold_locked = bool(gold_locked)
    elif rec.get("gold_locked") is not None:
        is_gold_locked = bool(rec.get("gold_locked"))
    else:
        is_gold_locked = is_gold_exposed

    pe = _safe_float(rec.get("pe_ttm"))
    pb = _safe_float(rec.get("pb"))
    p_tbv = _safe_float(rec.get("p_tbv"))
    eps = _safe_float(rec.get("eps_ttm"))
    roe = _safe_float(rec.get("roe_pct"))
    roic = _safe_float(rec.get("roic_pct"))
    fcf_y = _safe_float(rec.get("fcf_yield_pct"))
    ocf = _safe_float(rec.get("operating_cash_flow"))
    icov = _safe_float(rec.get("interest_coverage"))
    gw_eq = _safe_float(rec.get("goodwill_to_equity_pct"))
    pledge = _safe_float(rec.get("share_pledge_pct"))
    nim = _safe_float(rec.get("nim_pct"))
    npl = _safe_float(rec.get("npl_ratio_pct"))
    prov = _safe_float(rec.get("provision_coverage_pct"))

    raw_wacc = _safe_float(rec.get("wacc_pct"))
    wacc = DEFAULT_WACC_BY_MARKET.get(mkt, 8.5) if raw_wacc is None else raw_wacc
    triggered: list[str] = []
    disclosures: list[str] = []
    safety_penalty_z = 0.0
    valuation_z_cap: float | None = None

    # Guardrail 0a: PBOC 银发〔2026〕42号 Crypto-Exposed Equity Compliance Hard Block (COIN / MSTR)
    if is_crypto_blocked:
        triggered.append("pboc_2026_42_crypto_compliance_block")

    # Guardrail 0b: Delisted Security Hard Block (00011 / 00011.HK)
    if is_delisted_blocked:
        triggered.append("delisted_security_block")

    # Guardrail 1: Gold Red-Light Mutex (ZERO new-buy override when active!)
    if is_gold_locked:
        triggered.append("gold_red_light_mutex")

    # Guardrail 2: Negative FCF / Negative Operating Cash Flow
    neg_fcf = (fcf_y is not None and fcf_y < 0.0) or (ocf is not None and ocf < 0.0)
    if neg_fcf:
        triggered.append("negative_fcf_guard")
        safety_penalty_z -= 0.75

    # Guardrail 3: ROIC < WACC (capital destruction)
    profitability_check = roic if roic is not None else roe
    roic_below_wacc = profitability_check is not None and profitability_check < wacc
    if roic_below_wacc:
        triggered.append("roic_below_wacc_guard")
        safety_penalty_z -= 0.50

    # Guardrail 4: Interest Coverage < 2.0x
    low_icov = icov is not None and icov < 2.0
    if low_icov:
        triggered.append("interest_coverage_lt_2x_guard")
        safety_penalty_z -= 0.75

    # Guardrail 5: High Goodwill / Share Pledge Flag
    high_gw_pledge = (
        bool(rec.get("high_goodwill_pledge_flag"))
        or (gw_eq is not None and gw_eq > 40.0)
        or (pledge is not None and pledge > 30.0)
    )
    if high_gw_pledge:
        triggered.append("high_goodwill_or_pledge_guard")
        safety_penalty_z -= 0.50

    # Guardrail 6: Cyclical Peak-ROE / Low-PE Trap Guard with continuous smooth cap Z_val_cap(C_i) = 1.25 - 1.25 * C_i
    # Strictly preserves <= +0.25 for peak supercycle watch names (601919 / 01919.HK / etc.)!
    cyclical_peak_guard = False
    cyclical_peak_intensity = 0.0
    if paradigm == "cyclical_mid_cycle":
        in_watch = norm_code in CYCLICAL_PEAK_TRAP_WATCH_CODES
        pe_hi = 15.0 if in_watch else 13.0
        pe_lo = 6.0
        c_pe = min(1.0, max(0.0, (pe_hi - pe) / (pe_hi - pe_lo))) if (pe is not None and 0.0 < pe < pe_hi) else 0.0
        c_roe = min(1.0, max(0.0, (roe - 12.0) / 14.0)) if (roe is not None and roe > 12.0) else 0.0
        c_i = min(1.0, max(c_pe, c_roe) + 0.25 * min(c_pe, c_roe))
        if in_watch:
            c_i = max(c_i, 0.80)
        cyclical_peak_intensity = round(c_i, 4)
        smooth_cap = round(1.25 - 1.25 * c_i, 4)
        low_ttm_pe = pe is not None and 0.0 < pe <= (12.0 if in_watch else 10.5)
        peak_roe = roe is not None and roe >= 20.0
        if low_ttm_pe or peak_roe or in_watch:
            cyclical_peak_guard = True
            triggered.append("cyclical_peak_roe_trap_guard")
            valuation_z_cap = min(0.25, smooth_cap) if in_watch else smooth_cap
        elif c_i > 0.0:
            valuation_z_cap = smooth_cap

    # Guardrail 7: Loss-Making or Extreme Valuation Multiple
    is_loss_making = eps is not None and eps <= 0.0
    loss_or_extreme = is_loss_making or (pe is not None and (pe < 0.0 or pe > 100.0))
    if loss_or_extreme:
        triggered.append("loss_making_or_extreme_multiple_guard")
        if is_loss_making:
            valuation_z_cap = min(valuation_z_cap, -0.50) if valuation_z_cap is not None else -0.50

    # Guardrail 7b: Pseudo-defensive high-PE staple cap in core_consumer_pharma (prevents >26x staples looking cheap!)
    pseudo_defensive_staple_cap_triggered = False
    sec_str = str(rec.get("sector") or "")
    if paradigm == "core_consumer_pharma":
        is_staple_candidate = (
            norm_code in PSEUDO_DEFENSIVE_STAPLE_CODES
            or bool(rec.get("pseudo_defensive_flag"))
            or ("非必需" not in sec_str and any(k in sec_str for k in ("必需消费", "必需性消费")))
        )
        if is_staple_candidate and pe is not None and pe > 26.0:
            pseudo_defensive_staple_cap_triggered = True
            triggered.append("pseudo_defensive_high_pe_staple_cap")
            staple_cap = round(max(-0.50, 0.25 - (pe - 26.0) / 40.0), 4)
            valuation_z_cap = min(valuation_z_cap, staple_cap) if valuation_z_cap is not None else staple_cap

    # Guardrail 8: Bank-specific checks (NEVER equate total P/B with P/TBV!)
    if paradigm == "banks_pb_rotce":
        if p_tbv is None and pb is not None:
            disclosures.append("bank_total_pb_not_equated_to_p_tbv")
        if nim is not None and nim < (1.30 if mkt == "a-share" else 2.0):
            triggered.append("bank_nim_compression_watch")
        if npl is not None and npl > 1.50:
            triggered.append("bank_npl_ratio_elevated")
            safety_penalty_z -= 0.50
        if prov is not None and prov < 180.0:
            triggered.append("bank_provision_coverage_low")
            safety_penalty_z -= 0.50

    # Guardrail 9: REIT NOI double-counting prevention disclosure
    if paradigm == "reits_p_affo":
        disclosures.append("reit_noi_growth_double_count_prevented")

    # Guardrail 10: Optional forensic accounting severe alerts (Beneish M / Piotroski F / Altman Z''-EM)
    forensic_alerts: list[str] = []
    if isinstance(forensic_screen, Mapping):
        for alert in forensic_screen.get("severe_alerts") or ():
            if isinstance(alert, str) and alert not in triggered:
                triggered.append(alert)
                forensic_alerts.append(alert)
        if "beneish_m_score_manipulation_alert" in forensic_alerts:
            safety_penalty_z -= 1.00
        if "piotroski_f_score_weak_alert" in forensic_alerts:
            safety_penalty_z -= 0.75
        if "altman_z_em_distress_alert" in forensic_alerts:
            safety_penalty_z -= 0.75

    hard_block = bool(is_crypto_blocked or is_delisted_blocked or is_gold_locked)

    if hard_block:
        severity = "blocked"
    elif any(
        g in triggered
        for g in (
            "negative_fcf_guard",
            "interest_coverage_lt_2x_guard",
            "cyclical_peak_roe_trap_guard",
            "beneish_m_score_manipulation_alert",
            "piotroski_f_score_weak_alert",
            "altman_z_em_distress_alert",
        )
    ):
        severity = "caution"
    elif triggered:
        severity = "watch"
    else:
        severity = "none"

    return {
        "hard_block": hard_block,
        "crypto_compliance_blocked": is_crypto_blocked,
        "delisted_blocked": is_delisted_blocked,
        "is_gold_exposed": is_gold_exposed,
        "gold_locked": is_gold_locked,
        "cyclical_peak_trap_triggered": cyclical_peak_guard,
        "cyclical_peak_intensity": cyclical_peak_intensity,
        "pseudo_defensive_staple_cap_triggered": pseudo_defensive_staple_cap_triggered,
        "loss_making_triggered": is_loss_making,
        "negative_fcf_triggered": neg_fcf,
        "roic_below_wacc_triggered": roic_below_wacc,
        "interest_coverage_lt_2x_triggered": low_icov,
        "high_goodwill_pledge_triggered": high_gw_pledge,
        "forensic_severe_alerts": forensic_alerts,
        "triggered": triggered,
        "disclosures": disclosures,
        "severity": severity,
        "valuation_z_cap": valuation_z_cap,
        "safety_penalty_z": round(safety_penalty_z, 3),
    }


def _classify_paradigm_maturity(v_basis: str) -> str:
    if v_basis in _PRIMARY_VALUATION_BASES:
        return "primary_paradigm"
    if v_basis in _SECONDARY_VALUATION_BASES:
        return "secondary_proxy"
    return "missing"


def evaluate_stock_valuation(
    record: dict[str, Any],
    peer_group: list[dict[str, Any]],
    *,
    gold_locked: bool | None = None,
    sovereign_10y_pct: float | None = None,
    sovereign_10y_by_market: Mapping[str, float | None] | None = None,
    hk_lers_proxy_10y_pct: float | None = None,
    shrink_missing_pillars: bool = False,
    include_forensic: bool = False,
    bank_erp_prior_pct: float = BANK_ERP_PRIOR_PCT,
) -> dict[str, Any]:
    """Evaluate a single stock using its economic paradigm, guardrails, and EB fixed-weight Z-score."""
    mkt = str(record.get("market") or "").strip().lower()
    code = str(record.get("code") or "").strip()
    sector = record.get("sector")
    name = record.get("name")
    paradigm = record.get("valuation_paradigm")
    if paradigm not in VALID_PARADIGMS:
        paradigm = classify_valuation_paradigm(mkt, code, sector, name)

    hk_proxy_val = _safe_float(hk_lers_proxy_10y_pct)

    def _resolve_rf(market_key: str) -> tuple[float | None, str]:
        obs = (
            _safe_float(sovereign_10y_pct)
            if (market_key == mkt and sovereign_10y_pct is not None)
            else _safe_float((sovereign_10y_by_market or {}).get(market_key))
        )
        if obs is not None:
            return obs, "observed"
        if (
            market_key == "hk-stock"
            and paradigm in ("utility_dividend_ddm", "reits_p_affo")
            and hk_proxy_val is not None
        ):
            return hk_proxy_val, "hk_lers_proxy"
        return None, "missing"

    rf_10y, rf_basis = _resolve_rf(mkt)

    forensic_screen: dict[str, Any] | None = None
    if include_forensic or isinstance(record.get("forensic_inputs"), Mapping):
        forensic_screen = forensic_stdlib.evaluate_forensic_screen(
            {**record, "valuation_paradigm": paradigm}
        )

    guardrails = _evaluate_guardrails(
        record,
        paradigm,
        gold_locked=gold_locked,
        forensic_screen=forensic_screen,
    )

    # Compute raw signals for target and peer group (strict same-basis pooling!)
    v_raw, v_basis = _stock_valuation_raw_signal(
        record, paradigm, rf_10y, bank_erp_prior_pct=bank_erp_prior_pct
    )
    q_raw, q_basis = _stock_quality_raw_signal(record, paradigm)
    s_raw, s_basis = _stock_safety_raw_signal(record, paradigm)

    peer_v: list[float] = []
    peer_q: list[float] = []
    peer_s: list[float] = []
    for p in peer_group:
        p_mkt = str(p.get("market") or mkt).strip().lower()
        p_rf, _ = _resolve_rf(p_mkt)
        pv, pv_basis = _stock_valuation_raw_signal(
            p, paradigm, p_rf, bank_erp_prior_pct=bank_erp_prior_pct
        )
        pq, pq_basis = _stock_quality_raw_signal(p, paradigm)
        ps, ps_basis = _stock_safety_raw_signal(p, paradigm)
        # Never mix trailing quote, common A/H EPS, or annual earnings multiples.
        same_denominator = (
            "earnings_yield" not in v_basis and "_ey_" not in v_basis and not v_basis.startswith("ey_")
        ) or p.get("pe_basis") == record.get("pe_basis")
        if pv is not None and pv_basis == v_basis and same_denominator:
            peer_v.append(pv)
        if pq is not None and _QUALITY_POOL_GROUP.get(pq_basis, pq_basis) == _QUALITY_POOL_GROUP.get(q_basis, q_basis):
            peer_q.append(pq)
        if ps is not None and ps_basis == s_basis:
            peer_s.append(ps)

    val_z: float | None
    qual_z: float | None
    safe_z: float | None
    val_shrink, val_z_basis = 0.0, "missing"
    qual_shrink, qual_z_basis = 0.0, "missing"
    safe_shrink, safe_z_basis = 0.0, "missing"

    if v_raw is not None:
        val_z, val_shrink, val_z_basis = _empirical_bayes_z_score(
            v_raw, peer_v, signal_basis=v_basis, higher_is_better=True
        )
    else:
        val_z = None
    if q_raw is not None:
        qual_z, qual_shrink, qual_z_basis = _empirical_bayes_z_score(
            q_raw, peer_q, signal_basis=q_basis, higher_is_better=True
        )
    else:
        qual_z = None
    if s_raw is not None:
        safe_z, safe_shrink, safe_z_basis = _empirical_bayes_z_score(
            s_raw, peer_s, signal_basis=s_basis, higher_is_better=True
        )
    else:
        safe_z = None

    # Apply hard cyclical peak / loss-making / staple valuation cap & accounting safety penalties
    if guardrails["valuation_z_cap"] is not None:
        if val_z is not None:
            val_z = round(min(val_z, float(guardrails["valuation_z_cap"])), 4)
        elif guardrails["loss_making_triggered"]:
            val_z = round(winsorize(float(guardrails["valuation_z_cap"])), 4)
            v_basis = "loss_making_valuation_cap"
            val_z_basis = "guardrail_cap"
    if safe_z is not None and guardrails["safety_penalty_z"] < 0.0:
        safe_z = round(winsorize(safe_z + float(guardrails["safety_penalty_z"])), 4)
    elif safe_z is None and guardrails["safety_penalty_z"] < 0.0:
        safe_z = round(winsorize(float(guardrails["safety_penalty_z"])), 4)
        s_basis = "accounting_guardrail_penalty"
        safe_z_basis = "guardrail_penalty"

    # Fixed-weight composite Z-score (40% Valuation + 40% Quality + 20% Safety)
    weighted_sum = 0.0
    avail_weight = 0.0
    pillar_scores = {
        "valuation": val_z,
        "quality": qual_z,
        "safety": safe_z,
    }
    pillar_shrink = {
        "valuation": val_shrink,
        "quality": qual_shrink,
        "safety": safe_shrink,
    }
    pillar_z_bases = {
        "valuation": val_z_basis,
        "quality": qual_z_basis,
        "safety": safe_z_basis,
    }
    pillar_count = 0
    shrink_w_sum = 0.0
    for pillar, weight in COMPOSITE_WEIGHTS.items():
        z_val = pillar_scores[pillar]
        if z_val is not None:
            weighted_sum += weight * z_val
            avail_weight += weight
            pillar_count += 1
            shrink_w_sum += weight * pillar_shrink[pillar]

    composite_z_shrunk = compute_shrunk_composite_z(weighted_sum, avail_weight)
    if avail_weight >= 0.40:
        composite_z_unshrunk: float | None = round(winsorize(weighted_sum / avail_weight), 4)
        composite_z: float | None = composite_z_shrunk if shrink_missing_pillars else composite_z_unshrunk
    else:
        composite_z_unshrunk = None
        composite_z = None

    if avail_weight >= 0.99:
        confidence = "high"
    elif avail_weight >= 0.60:
        confidence = "medium"
    elif avail_weight >= 0.40:
        confidence = "low_single_pillar"
    else:
        confidence = "insufficient_data"

    paradigm_maturity = _classify_paradigm_maturity(v_basis)
    if val_z is not None:
        peer_shrinkage_weight = round(val_shrink, 4)
        primary_z_basis = val_z_basis
    elif avail_weight > 0.0:
        peer_shrinkage_weight = round(shrink_w_sum / avail_weight, 4)
        primary_z_basis = qual_z_basis if qual_z is not None else safe_z_basis
    else:
        peer_shrinkage_weight = 0.0
        primary_z_basis = "insufficient_data"

    # Paradigm-specific analytical diagnostics (e.g. utility after-tax spread, bank TBV check, EB shrinkage)
    effective_weight_denom = round(
        avail_weight + MISSING_PILLAR_SHRINKAGE_LAMBDA * max(0.0, 1.0 - avail_weight), 4
    )
    paradigm_diagnostics: dict[str, Any] = {
        "paradigm_label_zh": PARADIGM_METADATA[paradigm]["label_zh"],
        "valuation_signal_basis": v_basis,
        "quality_signal_basis": q_basis,
        "safety_signal_basis": s_basis,
        "sovereign_10y_ref_pct": round(rf_10y, 4) if rf_10y is not None else None,
        "sovereign_10y_basis": rf_basis,
        "valuation_sample_size": len(peer_v),
        "peer_shrinkage_weight": peer_shrinkage_weight,
        "z_basis": primary_z_basis,
        "composite_z_shrunk": composite_z_shrunk,
        "missing_pillar_shrinkage_lambda": MISSING_PILLAR_SHRINKAGE_LAMBDA,
        "effective_weight_denominator": effective_weight_denom,
        "pillar_shrinkage_weights": {
            p: round(pillar_shrink[p], 4) for p in COMPOSITE_WEIGHTS if pillar_scores[p] is not None
        },
        "pillar_z_basis": {
            p: pillar_z_bases[p] for p in COMPOSITE_WEIGHTS if pillar_scores[p] is not None
        },
    }
    if paradigm == "utility_dividend_ddm" and v_basis == "after_tax_dy_minus_10y_ddm" and v_raw is not None:
        paradigm_diagnostics["after_tax_div_spread_vs_10y_bp"] = round(v_raw * 100.0, 1)
    if paradigm == "reits_p_affo":
        paradigm_diagnostics["noi_double_count_prevented"] = True
        if v_raw is not None and v_basis in ("affo_yield_minus_10y_no_noi_double_count", "distribution_yield_minus_10y"):
            paradigm_diagnostics["implied_spread_vs_10y_bp"] = round(v_raw * 100.0, 1)
    if paradigm == "banks_pb_rotce":
        paradigm_diagnostics["uses_p_tbv_not_total_pb"] = _safe_float(record.get("p_tbv")) is not None
        bank_rf = rf_10y if rf_10y is not None else _safe_float(record.get("rf_10y_pct"))
        rec_erp = _safe_float(record.get("bank_erp_prior_pct"))
        ke_val, ke_basis = _resolve_bank_cost_of_equity(
            mkt,
            bank_rf,
            erp_bank_prior_pct=rec_erp if rec_erp is not None else bank_erp_prior_pct,
        )
        paradigm_diagnostics["bank_ke_pct"] = ke_val
        paradigm_diagnostics["bank_ke_basis"] = ke_basis
    if paradigm == "cyclical_mid_cycle":
        paradigm_diagnostics["cyclical_peak_intensity"] = guardrails["cyclical_peak_intensity"]
    if paradigm == "saas_rule_of_40":
        r40_eff, dil_applied = _effective_saas_rule_of_40(record)
        if r40_eff is not None and dil_applied:
            paradigm_diagnostics["rule_of_40_eff_pct"] = round(r40_eff, 2)

    # Action signal strictly respects compliance/delisted/gold hard blocks, guardrails, confidence & maturity hurdle
    signal_hurdle = 0.75 if paradigm_maturity == "primary_paradigm" else 0.90
    if guardrails["delisted_blocked"]:
        action_signal = "delisted_blocked"
    elif guardrails["crypto_compliance_blocked"]:
        action_signal = "compliance_blocked_crypto"
    elif guardrails["gold_locked"]:
        action_signal = "gold_red_light_locked_zero_new_buy"
    elif composite_z is None:
        action_signal = "data_pending_neutral"
    elif guardrails["cyclical_peak_trap_triggered"]:
        action_signal = "cyclical_peak_caution"
    elif guardrails["severity"] == "caution":
        action_signal = "accounting_guardrail_caution"
    elif guardrails["loss_making_triggered"]:
        if confidence == "low_single_pillar":
            action_signal = (
                "valuation_only_rich_screen"
                if composite_z <= -signal_hurdle
                else "loss_making_caution"
            )
        else:
            action_signal = (
                "expensive_or_weak_within_peer_group"
                if composite_z <= -signal_hurdle
                else "loss_making_caution"
            )
    elif confidence == "low_single_pillar":
        if composite_z >= signal_hurdle:
            action_signal = "valuation_only_cheap_screen"
        elif composite_z <= -signal_hurdle:
            action_signal = "valuation_only_rich_screen"
        else:
            action_signal = "valuation_only_neutral"
    elif composite_z >= signal_hurdle:
        action_signal = "attractive_within_peer_group"
    elif composite_z <= -signal_hurdle:
        action_signal = "expensive_or_weak_within_peer_group"
    else:
        action_signal = "fair_value_neutral"

    result: dict[str, Any] = {
        "valuation_paradigm": paradigm,
        "model_type": "fixed_weight_economic_z_score",
        "weights": dict(COMPOSITE_WEIGHTS),
        "winsor_bounds": list(Z_WINSOR_BOUNDS),
        "available_weight": round(avail_weight, 2),
        "pillar_count": pillar_count,
        "confidence": confidence,
        "paradigm_maturity": paradigm_maturity,
        "peer_shrinkage_weight": peer_shrinkage_weight,
        "peer_group_size": len(peer_group),
        "valuation_z": val_z,
        "quality_z": qual_z,
        "safety_z": safe_z,
        "composite_z": composite_z,
        "composite_z_shrunk": composite_z_shrunk,
        "guardrails": guardrails,
        "paradigm_diagnostics": paradigm_diagnostics,
        "action_signal": action_signal,
    }
    if forensic_screen is not None:
        result["forensic_screen"] = forensic_screen
    return result


# =============================================================================
# 4. ETF Valuation & Friction Assessment
# =============================================================================

def _parse_fee_pct(record: dict[str, Any]) -> tuple[float | None, float | None, float | None, float | None]:
    """Return `(fee_total_pct, underlying_fee_pct, lookthrough_ter_pct, effective_ter_pct)`."""
    fee = _safe_float(record.get("fee_num"))
    if fee is None:
        raw_fee = str(record.get("fee_total_pct") or "")
        # Extract leading numeric percentage from strings like "0.39%（优惠截止 2026-12-30）"
        token = ""
        for ch in raw_fee:
            if ch.isdigit() or ch == ".":
                token += ch
            elif token:
                break
        fee = _safe_float(token)

    ufee = _safe_float(record.get("underlying_fee_pct"))
    lter = _safe_float(record.get("lookthrough_ter_pct"))

    if "fee_basis_disputed" in (record.get("risk_flags") or ()):
        eff = None
    elif lter is not None:
        eff = round(lter, 4)
    elif fee is not None and ufee is not None:
        eff = round(fee + ufee, 4)
    elif fee is not None:
        eff = round(fee, 4)
    else:
        eff = None
    return fee, ufee, lter, eff


def evaluate_etf_valuation(
    record: dict[str, Any],
    tax_rules_mod: Any = None,
    *,
    gold_locked: bool | None = None,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Evaluate an ETF's effective look-through cost, tax friction, and execution guardrails."""
    tr = tax_rules_mod if tax_rules_mod is not None else default_tax_rules
    asset_class = str(record.get("asset_class") or "equity").strip().lower()
    is_gold_exposed = asset_class == "gold"
    if gold_locked is not None:
        is_gold_locked = bool(gold_locked)
    elif record.get("gold_locked") is not None:
        is_gold_locked = bool(record.get("gold_locked"))
    else:
        is_gold_locked = is_gold_exposed
    fee, ufee, lter, eff_ter = _parse_fee_pct(record)

    tax_profile = tr.resolve_etf_tax_profile(
        {**record, "gold_locked": is_gold_locked},
        as_of_date=as_of_date,
    )

    if eff_ter is None:
        cost_tier = "unknown"
    elif eff_ter <= 0.15:
        cost_tier = "ultra_low_cost"
    elif eff_ter <= 0.30:
        cost_tier = "low_cost"
    elif eff_ter <= 0.65:
        cost_tier = "moderate_cost"
    else:
        cost_tier = "high_cost"

    prem_status = str(record.get("premium_status") or "normal").strip().lower()
    existing_flags = [
        str(x)
        for x in (record.get("risk_flags") or [])
        if str(x).strip() and (is_gold_locked or str(x).strip() != "gold_red_light_locked")
    ]
    derived_flags = list(tax_profile.get("regulatory_warnings") or [])
    if lter is not None and ufee is not None and ufee > 0.0 and "double_layer_fee" not in existing_flags:
        derived_flags.append("double_layer_fee")
    verified_pct = _safe_float(record.get("validated_premium_pct"))
    high_premium = verified_pct is not None and verified_pct >= 2.0
    if high_premium:
        prem_status = "high_risk"
    if high_premium and "high_premium_risk" not in existing_flags:
        derived_flags.append("high_premium_risk")

    combined_flags = sorted(set(existing_flags) | set(derived_flags))

    if is_gold_locked:
        action_status = "gold_red_light_locked_zero_new_buy"
    elif tax_profile.get("ptp_1446f") is not None:
        action_status = "avoid_irs_1446f_ptp"
    elif prem_status == "high_risk" or "suspended_subscription" in combined_flags:
        action_status = "high_risk_avoid_chasing"
    elif prem_status == "watch":
        action_status = "verify_iopv_limit_order_only"
    else:
        action_status = "eligible_limit_order"

    return {
        "is_gold_exposed": is_gold_exposed,
        "gold_locked": is_gold_locked,
        "fee_total_pct": fee,
        "underlying_fee_pct": ufee,
        "lookthrough_ter_pct": lter,
        "effective_ter_pct": eff_ter,
        "cost_efficiency_tier": cost_tier,
        "premium_status": prem_status,
        "tax_profile": tax_profile,
        "risk_flags": combined_flags,
        "action_status": action_status,
    }


__all__ = [
    "BANK_ERP_PRIOR_PCT",
    "BANK_RF_FLOOR_PCT",
    "COMPOSITE_WEIGHTS",
    "CRYPTO_COMPLIANCE_BLOCKED_CODES",
    "CYCLICAL_PEAK_TRAP_WATCH_CODES",
    "DEFAULT_WACC_BY_MARKET",
    "DELISTED_BLOCKED_CODES",
    "EB_PRIOR_K0",
    "MAD_WINSOR_MIN_N",
    "MAD_WINSOR_SCALE",
    "MAD_WINSOR_SIGMA_MULT",
    "MISSING_PILLAR_SHRINKAGE_LAMBDA",
    "PARADIGM_METADATA",
    "PSEUDO_DEFENSIVE_STAPLE_CODES",
    "SIGNAL_BASIS_ECONOMIC_PRIORS",
    "VALID_PARADIGMS",
    "Z_WINSOR_BOUNDS",
    "classify_valuation_paradigm",
    "compute_shrunk_composite_z",
    "evaluate_etf_valuation",
    "evaluate_stock_valuation",
    "winsorize",
]

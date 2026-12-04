"""Six-Ring 34-Node Gold, Precious Metals & Global Commodity Causal Factor Graph.

Defines 34 orthogonal, auditable, bounded causal factor nodes spanning 6 Commodity Rings:
  Ring C1 (9 nodes): Gold & Monetary Macro Regime (regime-switching TIPS real yield,
          breakeven inflation, CB de-dollarization floor, G4 rate path & DXY, two-stage
          ATM-vs-pivot credit/liquidity incl. BTC 0% read-only canary per 银发〔2026〕42号,
          geopolitical war tail, positioning crowding, strict same-timestamp CN parity/FX
          wedge, scheduled BCOM/GSCI rebalance & tax-loss window).
  Ring C2 (4 nodes): Gold Miners & Equity-Embedded Spread (operating leverage P/(P-AISC),
          AISC energy/diesel inflation, systematic equity beta, sovereign jurisdiction/tax).
  Ring C3 (5 nodes): Silver & PGMs (GSR reversion, PV industrial demand, SHFE/SGE/COMEX
          vault squeeze & carry, dedicated 161226 LOF premium/2027-12-31 delisting risk,
          PGM autocat/SA supply).
  Ring C4 (6 nodes): Crude Oil, Shipping & ZCE Energy/Chemicals (OPEC+ compliance,
          Hormuz/Red Sea shipping, EIA oil inventory & SPR, curve roll yield,
          China refinery/EV peak oil, bespoke ZCE PTA/Methanol/Glass/Coal cycle for 159981).
  Ring C5 (5 nodes): Copper & Non-Ferrous Metals (mine supply/TC-RC, SHFE visible
          inventory squeeze & Section 232 arb, grid/AI power demand, China 45M Al
          cap vs Indo Ni glut divergence inside 159980, China PMI/global manufacturing).
  Ring C6 (5 nodes): Natural Gas & Soymeal/Agriculture (EIA storage & winter HDD/short
          squeeze, LNG export/TTF-HH arb, US-CN agri tariff & WASDE weather, China hog
          sow biological cycle & crush carry, live Commodity ETF IOPV friction).

Mathematical & Compliance Guarantees:
  - Per-node smooth anti-double-counting saturation: `cap * tanh(raw_sum / cap)`.
  - Quadrature (L2) volatility expansion (`vol_up = sqrt(sum(v_i^2))`) with stress-sign guard.
  - `vol_only=True` for un-released calendar events (widens cones without fabricating drift).
  - Exact additive 3-leg bridge: `macro_adj + micro_carry_adj - friction_haircut == total_val_adj`,
    and exact ring sum consistency `sum(by_ring[r]["val_pct"]) == total_val_adj`.
  - Stage-2 credit-crisis/Fed-pivot decoupling: cyclical industrial copper/oil decouple negatively
    from monetary-hedge gold/miners when `SYSTEMIC_CREDIT_ATM_LIQUIDITY` intensity flips positive.
  - Zero phantom fair-value distortion for Gold Red-Light Lock (`GOLD_RED_LIGHT_LOCK.unit_val_pct == 0.0`,
    enforced strictly at Layer-B execution policy) and zero live-number hardcoding in static metadata.

Zero third-party runtime dependencies (Python 3.12 stdlib only).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import chain
import math
from typing import Any


COMMODITY_RINGS: dict[str, dict[str, str]] = {
    "ring_c1_gold_macro": {
        "order": "1",
        "title_zh": "一、黄金与货币宏观机制（TIPS实利率切换/央行去美元/G4汇率/两阶段流动性）",
        "short_zh": "黄金宏观",
    },
    "ring_c2_gold_miners": {
        "order": "2",
        "title_zh": "二、金矿股经营杠杆、AISC能源成本、权益贝塔与矿区主权风险",
        "short_zh": "金矿杠杆",
    },
    "ring_c3_silver_pgm": {
        "order": "3",
        "title_zh": "三、白银与铂钯（金银比/光伏工业/仓单挤仓/白银LOF溢价退市/汽车铂钯）",
        "short_zh": "白银铂钯",
    },
    "ring_c4_crude_energy_chem": {
        "order": "4",
        "title_zh": "四、原油、航运咽喉与郑商所能化（OPEC+/霍尔木兹/EIA库存/曲线展期/PTA玻璃煤）",
        "short_zh": "原油能化",
    },
    "ring_c5_copper_nonferrous": {
        "order": "5",
        "title_zh": "五、铜与有色金属（矿端TC-RC/上期所仓单挤仓/电网AI/国内电解铝红线vs印尼镍）",
        "short_zh": "铜与有色",
    },
    "ring_c6_natgas_agri": {
        "order": "6",
        "title_zh": "六、天然气、豆粕养殖与商品ETF二级市场折溢价摩擦",
        "short_zh": "气粕与摩擦",
    },
}

# 17 Commodity Benchmarks (all 16 in core.json + dce_meal from non_equity_commodities archive)
COMMODITY_BENCHMARKS: tuple[dict[str, Any], ...] = (
    {"id": "cmd_XAU", "symbol": "XAU", "name_zh": "伦敦现货黄金", "unit": "USD/oz", "currency": "USD", "complex": "gold", "gold_exposed": True},
    {"id": "cmd_GC", "symbol": "GC", "name_zh": "COMEX黄金连续", "unit": "USD/oz", "currency": "USD", "complex": "gold", "gold_exposed": True},
    {"id": "cmd_AU0", "symbol": "AU0", "name_zh": "沪金主力连续", "unit": "CNY/g", "currency": "CNY", "complex": "gold", "gold_exposed": True, "shfe_prod": "au"},
    {"id": "cmd_Au9999", "symbol": "Au99.99", "name_zh": "上金所Au99.99现货", "unit": "CNY/g", "currency": "CNY", "complex": "gold", "gold_exposed": True},
    {"id": "cmd_AuTD", "symbol": "AuTD", "name_zh": "上金所Au(T+D)递延", "unit": "CNY/g", "currency": "CNY", "complex": "gold", "gold_exposed": True},
    {"id": "cmd_XAG", "symbol": "XAG", "name_zh": "伦敦现货白银", "unit": "USD/oz", "currency": "USD", "complex": "silver_pgm", "gold_exposed": False},
    {"id": "cmd_SI", "symbol": "SI", "name_zh": "COMEX白银连续", "unit": "USD/oz", "currency": "USD", "complex": "silver_pgm", "gold_exposed": False},
    {"id": "cmd_AG0", "symbol": "AG0", "name_zh": "沪银主力连续", "unit": "CNY/kg", "currency": "CNY", "complex": "silver_pgm", "gold_exposed": False, "shfe_prod": "ag"},
    {"id": "cmd_AgTD", "symbol": "AgTD", "name_zh": "上金所Ag(T+D)递延", "unit": "CNY/kg", "currency": "CNY", "complex": "silver_pgm", "gold_exposed": False},
    {"id": "cmd_XPT", "symbol": "XPT", "name_zh": "现货铂金", "unit": "USD/oz", "currency": "USD", "complex": "silver_pgm", "gold_exposed": False},
    {"id": "cmd_HG", "symbol": "HG", "name_zh": "COMEX精铜连续", "unit": "USD/lb", "currency": "USD", "complex": "copper_nonferrous", "gold_exposed": False},
    {"id": "cmd_CU0", "symbol": "CU0", "name_zh": "沪铜主力连续", "unit": "CNY/t", "currency": "CNY", "complex": "copper_nonferrous", "gold_exposed": False, "shfe_prod": "cu"},
    {"id": "cmd_OIL", "symbol": "OIL", "name_zh": "布伦特原油连续", "unit": "USD/bbl", "currency": "USD", "complex": "crude_energy", "gold_exposed": False},
    {"id": "cmd_CL", "symbol": "CL", "name_zh": "WTI原油连续", "unit": "USD/bbl", "currency": "USD", "complex": "crude_energy", "gold_exposed": False},
    {"id": "cmd_SC0", "symbol": "SC0", "name_zh": "上海原油主力连续", "unit": "CNY/bbl", "currency": "CNY", "complex": "crude_energy", "gold_exposed": False, "shfe_prod": "sc"},
    {"id": "cmd_NG", "symbol": "NG", "name_zh": "NYMEX天然气连续", "unit": "USD/MMBtu", "currency": "USD", "complex": "natgas_agri", "gold_exposed": False},
    {"id": "dce_meal", "symbol": "M0", "name_zh": "大商所豆粕主力连续", "unit": "CNY/t", "currency": "CNY", "complex": "natgas_agri", "gold_exposed": False},
)

BENCHMARK_BY_ID: dict[str, dict[str, Any]] = {b["id"]: b for b in COMMODITY_BENCHMARKS}

# All 13 Gold ETFs + 4 Commodity Futures ETFs/LOFs = 17 Core ETFs
GOLD_ETF_SPECS: dict[str, dict[str, Any]] = {
    "518660": {
        "name_zh": "工银瑞信黄金ETF", "asset_class": "gold", "sub_type": "onshore_physical_gold",
        "channel": "境内场内", "currency": "CNY", "region": "global", "fee_pct": 0.20,
        "underlying": "cmd_Au9999", "us_estate_tax_situs_risk": False, "is_miner": False,
        "otc_feeder": "008142(A)/008143(C)", "kline_shard": "onshore",
    },
    "518850": {
        "name_zh": "华夏黄金ETF", "asset_class": "gold", "sub_type": "onshore_physical_gold",
        "channel": "境内场内", "currency": "CNY", "region": "global", "fee_pct": 0.20,
        "underlying": "cmd_Au9999", "us_estate_tax_situs_risk": False, "is_miner": False,
        "kline_shard": "onshore",
    },
    "518880": {
        "name_zh": "华安黄金易ETF", "asset_class": "gold", "sub_type": "onshore_physical_gold",
        "channel": "境内场内", "currency": "CNY", "region": "global", "fee_pct": 0.60,
        "underlying": "cmd_Au9999", "us_estate_tax_situs_risk": False, "is_miner": False,
        "kline_shard": "onshore",
    },
    "159937": {
        "name_zh": "博时黄金ETF", "asset_class": "gold", "sub_type": "onshore_physical_gold",
        "channel": "境内场内", "currency": "CNY", "region": "global", "fee_pct": 0.60,
        "underlying": "cmd_Au9999", "us_estate_tax_situs_risk": False, "is_miner": False,
        "kline_shard": "onshore",
    },
    "517520": {
        "name_zh": "永赢黄金股ETF", "asset_class": "gold", "sub_type": "onshore_gold_miners",
        "channel": "境内场内", "currency": "CNY", "region": "cn", "fee_pct": 0.60,
        "underlying": "cmd_Au9999", "us_estate_tax_situs_risk": False, "is_miner": True,
        "default_gold_leverage": 1.585, "default_equity_beta": 1.413, "equity_ref": "idx_sh000300",
        "gold_ref": "etf_518660", "kline_shard": "onshore",
    },
    "159562": {
        "name_zh": "华夏黄金股ETF", "asset_class": "gold", "sub_type": "onshore_gold_miners",
        "channel": "境内场内", "currency": "CNY", "region": "cn", "fee_pct": 0.20,
        "underlying": "cmd_Au9999", "us_estate_tax_situs_risk": False, "is_miner": True,
        "default_gold_leverage": 1.559, "default_equity_beta": 1.362, "equity_ref": "idx_sh000300",
        "gold_ref": "etf_518660", "kline_shard": "onshore",
    },
    "IAUM": {
        "name_zh": "iShares Gold Trust Micro", "asset_class": "gold", "sub_type": "us_physical_gold",
        "channel": "离岸美股", "currency": "USD", "region": "global", "fee_pct": 0.09,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": True, "is_miner": False,
        "fee_note": "waived <=0.07% through 2027-06-30", "kline_shard": "offshore",
    },
    "GLDM": {
        "name_zh": "SPDR Gold MiniShares", "asset_class": "gold", "sub_type": "us_physical_gold",
        "channel": "离岸美股", "currency": "USD", "region": "global", "fee_pct": 0.10,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": True, "is_miner": False,
        "kline_shard": "offshore",
    },
    "GLD": {
        "name_zh": "SPDR Gold Shares", "asset_class": "gold", "sub_type": "us_physical_gold",
        "channel": "离岸美股", "currency": "USD", "region": "global", "fee_pct": 0.40,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": True, "is_miner": False,
        "kline_shard": "offshore",
    },
    "GDX": {
        "name_zh": "VanEck Gold Miners ETF", "asset_class": "gold", "sub_type": "us_gold_miners",
        "channel": "离岸美股", "currency": "USD", "region": "global", "fee_pct": 0.51,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": True, "is_miner": True,
        "default_gold_leverage": 1.870, "default_equity_beta": 1.828, "equity_ref": "idx_SPX",
        "gold_ref": "etf_GLD", "kline_shard": "offshore",
    },
    "02840": {
        "name_zh": "SPDR金（港交所·US信托架构）", "asset_class": "gold", "sub_type": "hk_us_trust_gold",
        "channel": "离岸港交所", "currency": "HKD", "region": "global", "fee_pct": 0.40,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": True, "is_miner": False,
        "domicile_note": "US-domiciled grantor trust cross-listed on HKEX -> carries US estate-tax situs risk",
        "kline_shard": "offshore",
    },
    "03081": {
        "name_zh": "惠理价值黄金ETF（香港信托）", "asset_class": "gold", "sub_type": "hk_physical_gold",
        "channel": "离岸港交所", "currency": "HKD", "region": "global", "fee_pct": 0.40,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": False, "is_miner": False,
        "domicile_note": "HK-domiciled unit trust vaulted at HKIA -> no US estate-tax situs",
        "kline_shard": "offshore",
    },
    "IGLN": {
        "name_zh": "iShares Physical Gold ETC（爱尔兰）", "asset_class": "gold", "sub_type": "ucits_physical_gold",
        "channel": "爱尔兰UCITS", "currency": "USD", "region": "global", "fee_pct": 0.12,
        "underlying": "cmd_XAU", "us_estate_tax_situs_risk": False, "is_miner": False,
        "domicile_note": "Irish-domiciled limited-recourse secured ETC (IE00B4ND3602) -> avoids US estate-tax situs",
        "kline_shard": "offshore",
    },
}

COMMODITY_ETF_SPECS: dict[str, dict[str, Any]] = {
    "159985": {
        "name_zh": "华夏豆粕期货ETF", "asset_class": "commodity", "sub_type": "dce_soymeal_futures",
        "channel": "境内场内", "currency": "CNY", "region": "global", "fee_pct": 0.60,
        "underlying": "dce_meal", "us_estate_tax_situs_risk": False, "is_miner": False,
        "margin_tbill_carry_pct": 1.50, "default_roll_yield_pct": 4.20,
        "broker_surveillance_until": "2026-12-01", "kline_shard": "onshore",
    },
    "159980": {
        "name_zh": "大成有色金属期货ETF", "asset_class": "commodity", "sub_type": "shfe_nonferrous_futures",
        "channel": "境内场内", "currency": "CNY", "region": "global", "fee_pct": 0.70,
        "underlying": "cmd_CU0", "us_estate_tax_situs_risk": False, "is_miner": False,
        "margin_tbill_carry_pct": 1.50,
        "shfe_basket_weights": {"cu": 0.35, "al": 0.20, "zn": 0.15, "ni": 0.12, "pb": 0.10, "sn": 0.08},
        "kline_shard": "onshore",
    },
    "159981": {
        "name_zh": "建信能源化工期货ETF（郑商所PTA/甲醇/玻璃/动力煤）", "asset_class": "commodity",
        "sub_type": "zce_energy_chem_futures", "channel": "境内场内", "currency": "CNY",
        "region": "global", "fee_pct": 0.60, "underlying": "cmd_SC0",
        "us_estate_tax_situs_risk": False, "is_miner": False, "margin_tbill_carry_pct": 1.50,
        "constituents_zh": "郑商所易盛能化A（PTA、甲醇、玻璃、动力煤，非纯原油期货）",
        "kline_shard": "onshore",
    },
    "161226": {
        "name_zh": "国投瑞银白银期货LOF", "asset_class": "commodity",
        "sub_type": "shfe_silver_lof", "channel": "境内场内", "currency": "CNY",
        "region": "global", "fee_pct": 1.20, "underlying": "cmd_AG0",
        "us_estate_tax_situs_risk": False, "is_miner": False, "margin_tbill_carry_pct": 1.20,
        "product_review_required": True, "kline_shard": "onshore",
    },
}

ALL_17_ETF_SPECS: dict[str, dict[str, Any]] = {**GOLD_ETF_SPECS, **COMMODITY_ETF_SPECS}

RELATED_RESOURCE_EQUITY_ETFS: dict[str, dict[str, Any]] = {
    "512400": {"name_zh": "南方有色金属ETF", "fee_pct": 0.60, "complex": "copper_nonferrous", "gold_exposed": False},
    "515220": {"name_zh": "国泰煤炭ETF", "fee_pct": 0.60, "complex": "crude_energy", "gold_exposed": False},
    "516150": {"name_zh": "嘉实稀土ETF", "fee_pct": 0.60, "complex": "copper_nonferrous", "gold_exposed": False},
    "159870": {"name_zh": "鹏华化工ETF", "fee_pct": 0.60, "complex": "crude_energy", "gold_exposed": False},
    "XLE": {"name_zh": "Energy Select Sector SPDR", "fee_pct": 0.08, "complex": "crude_energy", "gold_exposed": False},
}

# 15 Commodity Issuers (20 Dossier Stock Listings incl. A/H dual shares & 01929.HK Zhou Da Fu);
# ALL 7 gold-linked stock listings inherit gold_locked matching equity/lint_equity.py:_GOLD_DOSSIER_KEYS!
COMMODITY_STOCK_SPECS: tuple[dict[str, Any], ...] = (
    # Gold / Gold-Copper / Gold Jewelry (7 listings across 6 issuers -> ALL inherit gold_locked!)
    {"code": "600547", "issuer_id": "sdgold", "name_zh": "山东黄金", "market": "a-share", "complex": "gold_miner", "gold_exposed": True, "note_zh": "高经营杠杆金矿龙头，对矿山开工与AISC敏感"},
    {"code": "601899", "issuer_id": "zijin", "name_zh": "紫金矿业(A)", "market": "a-share", "complex": "gold_copper_hybrid", "gold_exposed": True, "note_zh": "铜金双核全球矿业龙头"},
    {"code": "02899.HK", "issuer_id": "zijin", "name_zh": "紫金矿业(H)", "market": "hk-stock", "complex": "gold_copper_hybrid", "gold_exposed": True, "note_zh": "铜金双核港股折价腿"},
    {"code": "NEM", "issuer_id": "newmont", "name_zh": "纽蒙特(Newmont)", "market": "us-stock", "complex": "gold_miner", "gold_exposed": True, "note_zh": "全球大型黄金矿企与自由现金流标杆"},
    {"code": "FCX", "issuer_id": "freeport", "name_zh": "自由港(Freeport)", "market": "us-stock", "complex": "gold_copper_hybrid", "gold_exposed": True, "note_zh": "Grasberg铜金共伴生矿（受印尼矿权配额与复产节奏约束）"},
    {"code": "06181.HK", "issuer_id": "laopu", "name_zh": "老铺黄金", "market": "hk-stock", "complex": "gold_luxury", "gold_exposed": True, "note_zh": "古法黄金高端消费与金价波动双重贝塔"},
    {"code": "01929.HK", "issuer_id": "ctf", "name_zh": "周大福", "market": "hk-stock", "complex": "gold_luxury", "gold_exposed": True, "note_zh": "黄金珠宝零售龙头（纳入黄金互斥红灯锁清单），兼具金价库存与同店消费弹性"},
    # Non-Ferrous Metals (5 listings across 3 issuers; CMOC documents copper-cobalt primary carve-out + byproduct gold beta)
    {"code": "603993", "issuer_id": "cmoc", "name_zh": "洛阳钼业(A)", "market": "a-share", "complex": "copper_nonferrous", "gold_exposed": False, "copper_cobalt_primary_carveout": True, "note_zh": "铜钴主业放量（主营铜钴不触发纯金红灯锁，保留部分伴生金贝塔）"},
    {"code": "03993.HK", "issuer_id": "cmoc", "name_zh": "洛阳钼业(H)", "market": "hk-stock", "complex": "copper_nonferrous", "gold_exposed": False, "copper_cobalt_primary_carveout": True, "note_zh": "铜钴龙头港股（主营铜钴不触发纯金红灯锁，保留部分伴生金贝塔）"},
    {"code": "601600", "issuer_id": "chalco", "name_zh": "中国铝业(A)", "market": "a-share", "complex": "aluminum", "gold_exposed": False, "note_zh": "受益国内4500万吨电解铝产能红线与氧化铝格局"},
    {"code": "02600.HK", "issuer_id": "chalco", "name_zh": "中国铝业(H)", "market": "hk-stock", "complex": "aluminum", "gold_exposed": False, "note_zh": "电解铝央企港股"},
    {"code": "01378.HK", "issuer_id": "hongqiao", "name_zh": "中国宏桥", "market": "hk-stock", "complex": "aluminum", "gold_exposed": False, "note_zh": "高股息绿电电解铝龙头"},
    # Oil & LNG (7 listings across 5 issuers)
    {"code": "600938", "issuer_id": "cnooc", "name_zh": "中国海油(A)", "market": "a-share", "complex": "crude_oil", "gold_exposed": False, "note_zh": "低桶油成本上游油气高股息"},
    {"code": "00883.HK", "issuer_id": "cnooc", "name_zh": "中国海油(H)", "market": "hk-stock", "complex": "crude_oil", "gold_exposed": False, "note_zh": "上游油气港股高息锚"},
    {"code": "601857", "issuer_id": "petrochina", "name_zh": "中国石油(A)", "market": "a-share", "complex": "crude_oil", "gold_exposed": False, "note_zh": "上游油气与天然气顺价一体化"},
    {"code": "00857.HK", "issuer_id": "petrochina", "name_zh": "中国石油(H)", "market": "hk-stock", "complex": "crude_oil", "gold_exposed": False, "note_zh": "油气一体化港股"},
    {"code": "XOM", "issuer_id": "exxon", "name_zh": "埃克森美孚", "market": "us-stock", "complex": "crude_oil", "gold_exposed": False, "note_zh": "低盈亏平衡全球油气上游标杆"},
    {"code": "CVX", "issuer_id": "chevron", "name_zh": "雪佛龙", "market": "us-stock", "complex": "crude_oil", "gold_exposed": False, "note_zh": "全球油气上游与LNG现金流"},
    {"code": "LNG", "issuer_id": "cheniere", "name_zh": "切尼尔能源(Cheniere)", "market": "us-stock", "complex": "natgas_lng", "gold_exposed": False, "note_zh": "美国墨西哥湾LNG液化出口与欧美气价套利龙头"},
    # Hog / Soymeal Biological Cycle (1 issuer)
    {"code": "002714", "issuer_id": "muyuan", "name_zh": "牧原股份", "market": "a-share", "complex": "hog_soymeal", "gold_exposed": False, "note_zh": "生猪养殖龙头，交叉印证能繁母猪去化与豆粕饲料成本周期"},
)


@dataclass(frozen=True)
class CommodityFactorNode:
    """Single canonical orthogonal commodity causal factor node."""

    node_id: str
    ring: str
    leg: str  # "macro" | "micro_carry" | "friction" | "compliance_gate"
    name_zh: str
    mechanism_zh: str
    half_life_days: float
    saturation_cap: float
    unit_val_pct: float
    unit_drift_5d_pct: float
    unit_drift_20d_pct: float
    unit_vol_mult: float
    unit_tail_skew: float
    benchmark_betas: dict[str, float]
    etf_betas: dict[str, float]
    stock_betas: dict[str, float]
    is_stress_node: bool = False
    positive_intensity_beta_overrides: dict[str, float] = field(default_factory=dict)


def _gold_usd_betas(v: float) -> dict[str, float]:
    return {"cmd_XAU": v, "cmd_GC": v}


def _gold_cny_betas(v: float) -> dict[str, float]:
    return {"cmd_AU0": v, "cmd_Au9999": v, "cmd_AuTD": v}


def _gold_all_etf_betas(usd_phys: float, cny_phys: float, us_miner: float, cn_miner: float) -> dict[str, float]:
    return {
        "IAUM": usd_phys, "GLDM": usd_phys, "GLD": usd_phys, "02840": usd_phys,
        "03081": usd_phys, "IGLN": usd_phys,
        "518660": cny_phys, "518850": cny_phys, "518880": cny_phys, "159937": cny_phys,
        "GDX": us_miner, "517520": cn_miner, "159562": cn_miner,
    }


def _silver_bench_betas(v_usd: float, v_cny: float | None = None) -> dict[str, float]:
    vc = v_usd if v_cny is None else v_cny
    return {"cmd_XAG": v_usd, "cmd_SI": v_usd, "cmd_AG0": vc, "cmd_AgTD": vc}


# ---------------------------------------------------------------------------
# 34 Canonical Orthogonal Commodity Causal Nodes across 6 Rings (9+4+5+6+5+5)
# (Zero hardcoded live figures in static metadata — live stats live in evidence_zh!)
# ---------------------------------------------------------------------------

COMMODITY_FACTOR_NODES: dict[str, CommodityFactorNode] = {
    # ==================== RING C1: GOLD & MONETARY MACRO REGIME (9 NODES) ====================
    "GOLD_REAL_YIELD_REGIME": CommodityFactorNode(
        node_id="GOLD_REAL_YIELD_REGIME",
        ring="ring_c1_gold_macro",
        leg="macro",
        name_zh="机制切换型TIPS实际利率(w_TIPS×DFII10)",
        mechanism_zh="10年期TIPS实际利率水平与20日变幅乘以动态耦合权重w_TIPS(t)；当西方ETF成为边际定价者时利率敏感度显著抬升",
        half_life_days=16.0,
        saturation_cap=2.4,
        unit_val_pct=-3.8,
        unit_drift_5d_pct=-1.05,
        unit_drift_20d_pct=-2.20,
        unit_vol_mult=0.18,
        unit_tail_skew=-0.14,
        benchmark_betas={
            **_gold_usd_betas(1.00), **_gold_cny_betas(0.92),
            **_silver_bench_betas(1.25), "cmd_XPT": 0.75,
        },
        etf_betas={
            **_gold_all_etf_betas(1.00, 0.92, 1.75, 1.45),
            "161226": 1.25,
        },
        stock_betas={
            "NEM": 1.70, "600547": 1.50, "601899": 0.95, "02899.HK": 0.95,
            "FCX": 0.60, "06181.HK": 0.75, "01929.HK": 0.65,
            "603993": 0.20, "03993.HK": 0.20,  # Partial byproduct gold beta (copper-cobalt primary carve-out)
        },
        is_stress_node=True,
    ),
    "GOLD_BREAKEVEN_INFLATION": CommodityFactorNode(
        node_id="GOLD_BREAKEVEN_INFLATION",
        ring="ring_c1_gold_macro",
        leg="macro",
        name_zh="美债盈亏平衡通胀预期(T10YIE)与油价传导",
        mechanism_zh="分离通胀预期驱动的名义利率上行（对黄金中性偏正面）与实际利率飙升（对黄金负向冲击）",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_val_pct=1.8,
        unit_drift_5d_pct=0.40,
        unit_drift_20d_pct=0.90,
        unit_vol_mult=0.08,
        unit_tail_skew=0.05,
        benchmark_betas={
            **_gold_usd_betas(0.65), **_gold_cny_betas(0.60),
            **_silver_bench_betas(0.85), "cmd_OIL": 0.70, "cmd_CL": 0.70,
            "cmd_SC0": 0.65, "cmd_HG": 0.55, "cmd_CU0": 0.50, "dce_meal": 0.35,
        },
        etf_betas={
            **_gold_all_etf_betas(0.65, 0.60, 0.85, 0.75),
            "159980": 0.45, "159981": 0.45, "159985": 0.45, "161226": 0.80,
            "XLE": 0.65, "512400": 0.50,
        },
        stock_betas={
            "XOM": 0.55, "CVX": 0.55, "600938": 0.50, "00883.HK": 0.50,
            "601857": 0.45, "00857.HK": 0.45, "601899": 0.50, "02899.HK": 0.50,
        },
    ),
    "GOLD_CB_STRUCTURAL_BID": CommodityFactorNode(
        node_id="GOLD_CB_STRUCTURAL_BID",
        ring="ring_c1_gold_macro",
        leg="macro",
        name_zh="全球央行购金与去美元化结构底(SAFE/WGC/财政压力)",
        mechanism_zh="中国外管局月度储备变动、WGC全球央行购金与美债债务上限/拍卖尾部压力形成结构买盘，系统抬升黄金估值中枢",
        half_life_days=60.0,
        saturation_cap=2.0,
        unit_val_pct=4.2,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.10,
        unit_vol_mult=0.06,
        unit_tail_skew=0.18,
        benchmark_betas={
            **_gold_usd_betas(1.00), **_gold_cny_betas(1.00),
            **_silver_bench_betas(0.35), "cmd_XPT": 0.15,
        },
        etf_betas={
            **_gold_all_etf_betas(1.00, 1.00, 1.25, 1.25),
            "161226": 0.35,
        },
        stock_betas={
            "NEM": 1.20, "600547": 1.20, "601899": 0.85, "02899.HK": 0.85,
            "FCX": 0.45, "06181.HK": 0.65, "01929.HK": 0.55,
            "603993": 0.20, "03993.HK": 0.20,
        },
    ),
    "G4_CB_RATE_PATH_DXY": CommodityFactorNode(
        node_id="G4_CB_RATE_PATH_DXY",
        ring="ring_c1_gold_macro",
        leg="macro",
        name_zh="G4央行加息路径、2Y-FF利差与美元指数(DXY)",
        mechanism_zh="美债2Y-EFFR利差、美联储/欧央行/英央行/日央行议息加息概率与美元指数走强系统压制美元计价商品，人民币汇率变化部分缓冲境内品种",
        half_life_days=14.0,
        saturation_cap=2.2,
        unit_val_pct=-2.8,
        unit_drift_5d_pct=-0.80,
        unit_drift_20d_pct=-1.60,
        unit_vol_mult=0.16,
        unit_tail_skew=-0.12,
        benchmark_betas={
            **_gold_usd_betas(1.00), **_gold_cny_betas(0.55),
            **_silver_bench_betas(1.20, 0.75), "cmd_XPT": 0.85,
            "cmd_HG": 0.85, "cmd_CU0": 0.45, "cmd_OIL": 0.55, "cmd_CL": 0.55, "cmd_SC0": 0.30,
        },
        etf_betas={
            **_gold_all_etf_betas(1.00, 0.55, 1.35, 0.85),
            "159980": 0.50, "161226": 0.75, "512400": 0.55,
        },
        stock_betas={
            "NEM": 1.25, "FCX": 0.90, "601899": 0.65, "02899.HK": 0.80,
            "600547": 0.75, "603993": 0.65, "03993.HK": 0.80,
            "01929.HK": 0.55,
        },
        is_stress_node=True,
    ),
    "SYSTEMIC_CREDIT_ATM_LIQUIDITY": CommodityFactorNode(
        node_id="SYSTEMIC_CREDIT_ATM_LIQUIDITY",
        ring="ring_c1_gold_macro",
        leg="macro",
        name_zh="两阶段信用流动性(Stage1提款机vsStage2联储转向·BTC只读温度计)",
        mechanism_zh="融合VIX/SKEW/MOVE/HY与CCC利差/CDS/ON RRP/SRF/TGA及仅作只读0%流动性温度计的BTC（遵循银发〔2026〕42号）：Stage1流动性抽水全商品共振下挫，Stage2信用危机倒逼转向时黄金与金矿走强、顺周期铜油承压分化",
        half_life_days=10.0,
        saturation_cap=2.2,
        unit_val_pct=2.4,
        unit_drift_5d_pct=1.10,
        unit_drift_20d_pct=1.80,
        unit_vol_mult=0.28,
        unit_tail_skew=0.22,
        benchmark_betas={
            **_gold_usd_betas(1.00), **_gold_cny_betas(0.90),
            **_silver_bench_betas(1.35), "cmd_XPT": 1.00,
            "cmd_HG": 1.20, "cmd_CU0": 0.95, "cmd_OIL": 0.90, "cmd_CL": 0.90, "cmd_SC0": 0.80,
        },
        etf_betas={
            **_gold_all_etf_betas(1.00, 0.90, 1.60, 1.35),
            "159980": 0.95, "159981": 0.70, "161226": 1.30, "XLE": 0.85,
        },
        stock_betas={
            "NEM": 1.50, "FCX": 1.35, "600547": 1.25, "601899": 1.15, "02899.HK": 1.25,
            "06181.HK": 1.15, "01929.HK": 1.05, "XOM": 0.80, "CVX": 0.80,
            "600938": 0.75, "00883.HK": 0.75, "601857": 0.65, "00857.HK": 0.65,
        },
        # M1: Stage-2 (>550bp credit crisis forcing Fed pivot, intensity > 0):
        # Monetary-hedge gold/miners rally strongly while cyclical copper/oil/energy contract on recession demand!
        positive_intensity_beta_overrides={
            "cmd_HG": -0.35, "cmd_CU0": -0.30, "cmd_OIL": -0.45, "cmd_CL": -0.45, "cmd_SC0": -0.40,
            "cmd_XPT": -0.15,
            "cmd_XAG": 0.35, "cmd_SI": 0.35, "cmd_AG0": 0.30, "cmd_AgTD": 0.30, "161226": 0.30,
            "159980": -0.25, "159981": -0.30, "XLE": -0.35,
            "FCX": -0.25, "XOM": -0.35, "CVX": -0.35,
            "600938": -0.35, "00883.HK": -0.35, "601857": -0.30, "00857.HK": -0.30,
            "06181.HK": 0.25, "01929.HK": 0.20,
        },
        is_stress_node=False,
    ),
    "GEOPOLITICAL_WAR_TAIL": CommodityFactorNode(
        node_id="GEOPOLITICAL_WAR_TAIL",
        ring="ring_c1_gold_macro",
        leg="macro",
        name_zh="地缘冲突、制裁与能源冲击尾部溢价",
        mechanism_zh="中东/航道/主权制裁风险推升原油与避险黄金溢价，同时通过需求破坏压制铜价；若油价推升实际利率则黄金净弹性受阻尼",
        half_life_days=12.0,
        saturation_cap=2.0,
        unit_val_pct=2.2,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.22,
        unit_tail_skew=0.14,
        benchmark_betas={
            "cmd_OIL": 1.40, "cmd_CL": 1.35, "cmd_SC0": 1.45,
            **_gold_usd_betas(0.85), **_gold_cny_betas(0.85),
            "cmd_NG": 0.75, **_silver_bench_betas(0.55),
            "cmd_HG": -0.30, "cmd_CU0": -0.25,
        },
        etf_betas={
            **_gold_all_etf_betas(0.85, 0.85, 0.95, 0.95),
            "159981": 0.45, "159980": -0.20, "161226": 0.50, "XLE": 1.15,
        },
        stock_betas={
            "600938": 1.15, "00883.HK": 1.15, "601857": 1.00, "00857.HK": 1.00,
            "XOM": 1.05, "CVX": 1.05, "LNG": 0.85, "NEM": 0.80, "600547": 0.80,
        },
    ),
    "GOLD_POSITIONING_CROWDING": CommodityFactorNode(
        node_id="GOLD_POSITIONING_CROWDING",
        ring="ring_c1_gold_macro",
        leg="micro_carry",
        name_zh="黄金持仓拥挤度(CFTC COT/GLD吨位/境内黄金ETF净流/上期所前20净差)",
        mechanism_zh="综合多年期CFTC基金净多、GLD实物吨位、境内主要黄金ETF申赎流、上期所前20净差与200日均线乖离：极度过热负向惩罚，极度出清形成逆向缓冲",
        half_life_days=15.0,
        saturation_cap=1.8,
        unit_val_pct=2.0,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=0.10,
        unit_tail_skew=0.10,
        benchmark_betas={
            **_gold_usd_betas(1.00), **_gold_cny_betas(1.00),
            **_silver_bench_betas(0.45),
        },
        etf_betas={
            **_gold_all_etf_betas(1.00, 1.00, 1.40, 1.30),
        },
        stock_betas={
            "NEM": 1.25, "600547": 1.20, "601899": 0.75, "02899.HK": 0.75,
        },
    ),
    "CN_GOLD_PARITY_FX_WEDGE": CommodityFactorNode(
        node_id="CN_GOLD_PARITY_FX_WEDGE",
        ring="ring_c1_gold_macro",
        leg="micro_carry",
        name_zh="人民币汇率预期、境内同刻升贴水与上期所金库充裕度",
        mechanism_zh="严格执行120秒同刻SGE溢价规则（不同步留空）；人民币升值预期与高分位上期所黄金仓单对人民币计价黄金构成相对美元金的汇兑与供给差额",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_val_pct=-2.8,  # Carries the full CNY FX/parity wedge cleanly once (zero base_m double-counting!)
        unit_drift_5d_pct=-0.50,
        unit_drift_20d_pct=-1.20,
        unit_vol_mult=0.06,
        unit_tail_skew=-0.05,
        benchmark_betas={
            **_gold_cny_betas(1.00),
            "cmd_AG0": 0.55, "cmd_AgTD": 0.55,
            "cmd_CU0": 0.40, "cmd_SC0": 0.45,
        },
        etf_betas={
            "518660": 1.00, "518850": 1.00, "518880": 1.00, "159937": 1.00,
            "517520": 0.75, "159562": 0.75,
        },
        stock_betas={
            "600547": 0.80, "601899": 0.45, "06181.HK": 0.35, "01929.HK": 0.35,
        },
    ),
    "GOLD_INDEX_REBALANCE_FLOW": CommodityFactorNode(
        node_id="GOLD_INDEX_REBALANCE_FLOW",
        ring="ring_c1_gold_macro",
        leg="micro_carry",
        name_zh="商品指数年度调权(BCOM/GSCI 1月窗)与欧美年底抵税抛售",
        mechanism_zh="12月欧美机构年底卖亏本头寸抵税承压与次年1月GSCI/BCOM被动调权窗口；非执行期内主要作前瞻波动因子",
        half_life_days=10.0,
        saturation_cap=1.5,
        unit_val_pct=1.4,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.05,
        unit_vol_mult=0.14,
        unit_tail_skew=0.08,
        benchmark_betas={
            **_silver_bench_betas(1.35), **_gold_usd_betas(0.85), **_gold_cny_betas(0.80),
        },
        etf_betas={
            **_gold_all_etf_betas(0.85, 0.80, 1.10, 1.00),
            "161226": 1.10,
        },
        stock_betas={"NEM": 0.95, "600547": 0.85},
    ),

    # ==================== RING C2: GOLD MINERS & EQUITY SPREAD (4 NODES) ====================
    "MINER_OPERATING_LEVERAGE": CommodityFactorNode(
        node_id="MINER_OPERATING_LEVERAGE",
        ring="ring_c2_gold_miners",
        leg="micro_carry",
        name_zh="金矿股经营利润杠杆 P/(P-AISC) 与 GDX/GLD 相对动量",
        mechanism_zh="金价高于全维持成本时利润杠杆放大金矿盈利弹性，结合GDX/GLD相对动量与下跌日抗跌检验刻画矿股超额收益",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_val_pct=2.6,
        unit_drift_5d_pct=0.90,
        unit_drift_20d_pct=1.80,
        unit_vol_mult=0.18,
        unit_tail_skew=0.06,
        benchmark_betas={},
        etf_betas={"GDX": 1.85, "517520": 1.58, "159562": 1.56},
        stock_betas={
            "NEM": 1.70, "600547": 1.65, "601899": 0.95, "02899.HK": 0.95,
            "FCX": 0.55,
        },
    ),
    "MINER_AISC_ENERGY_INFLATION": CommodityFactorNode(
        node_id="MINER_AISC_ENERGY_INFLATION",
        ring="ring_c2_gold_miners",
        leg="macro",
        name_zh="矿企全维持成本(AISC)柴油能源与折旧通胀挤压",
        mechanism_zh="国际油价走高与停产固定折旧侵蚀高成本地下矿企EBITDA利润率，特许权/流转模式受影响最小",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=-2.4,
        unit_drift_5d_pct=-0.45,
        unit_drift_20d_pct=-1.15,
        unit_vol_mult=0.10,
        unit_tail_skew=-0.10,
        benchmark_betas={},
        etf_betas={"517520": 0.85, "159562": 0.85, "GDX": 0.70, "512400": 0.45},
        stock_betas={
            "600547": 1.35, "NEM": 0.65, "601899": 0.55, "02899.HK": 0.55,
            "FCX": 0.60, "603993": 0.55, "03993.HK": 0.55,
        },
        is_stress_node=True,
    ),
    "MINER_EQUITY_MARKET_BETA": CommodityFactorNode(
        node_id="MINER_EQUITY_MARKET_BETA",
        ring="ring_c2_gold_miners",
        leg="macro",
        name_zh="金矿股与股票大盘系统性贝塔传染",
        mechanism_zh="金矿ETF与黄金消费股兼具高权益贝塔，股市剧烈回撤时易遭股票流动性与金价双击",
        half_life_days=12.0,
        saturation_cap=2.0,
        unit_val_pct=2.2,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.60,
        unit_vol_mult=0.18,
        unit_tail_skew=-0.08,
        benchmark_betas={},
        etf_betas={"GDX": 1.00, "517520": 0.95, "159562": 0.92, "512400": 0.95, "XLE": 0.85},
        stock_betas={
            "600547": 0.85, "601899": 0.85, "02899.HK": 0.95, "NEM": 0.85,
            "FCX": 1.00, "06181.HK": 1.15, "01929.HK": 1.05,
            "603993": 0.90, "03993.HK": 0.95,
        },
    ),
    "MINER_JURISDICTION_TAX_RISK": CommodityFactorNode(
        node_id="MINER_JURISDICTION_TAX_RISK",
        ring="ring_c2_gold_miners",
        leg="macro",
        name_zh="资源民族主义、矿权税率上调与矿山安全停产",
        mechanism_zh="海外资源国特许权税率/配额收紧及境内矿山安全整顿停产对矿企估值施加结构性风险折价",
        half_life_days=45.0,
        saturation_cap=2.0,
        unit_val_pct=-3.5,
        unit_drift_5d_pct=-0.65,
        unit_drift_20d_pct=-1.55,
        unit_vol_mult=0.16,
        unit_tail_skew=-0.18,
        benchmark_betas={},
        etf_betas={"517520": 0.75, "159562": 0.75, "GDX": 0.65},
        stock_betas={
            "600547": 1.40, "FCX": 1.10, "601899": 0.60, "02899.HK": 0.60,
            "NEM": 0.45, "603993": 0.80, "03993.HK": 0.80,
        },
        is_stress_node=True,
    ),

    # ==================== RING C3: SILVER & PGMS (5 NODES) ====================
    "SILVER_GSR_REVERSION": CommodityFactorNode(
        node_id="SILVER_GSR_REVERSION",
        ring="ring_c3_silver_pgm",
        leg="micro_carry",
        name_zh="金银比(GSR)均值回归与白银COT极度出清弹性",
        mechanism_zh="当金银比处于历史高位区间且白银CFTC基金净多极度出清时，黄金企稳后白银具备显著向上修复弹性",
        half_life_days=25.0,
        saturation_cap=1.8,
        unit_val_pct=3.2,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.85,
        unit_vol_mult=0.14,
        unit_tail_skew=0.12,
        benchmark_betas={**_silver_bench_betas(1.15), **_gold_usd_betas(-0.15), **_gold_cny_betas(-0.12)},
        # L1: Align SILVER_GSR_REVERSION across cmd_XAU AND physical gold ETFs consistently
        etf_betas={
            "161226": 1.10,
            **_gold_all_etf_betas(-0.15, -0.12, 0.0, 0.0),
        },
        stock_betas={"601899": 0.20, "02899.HK": 0.20},
    ),
    "SILVER_PV_INDUSTRIAL_DEMAND": CommodityFactorNode(
        node_id="SILVER_PV_INDUSTRIAL_DEMAND",
        ring="ring_c3_silver_pgm",
        leg="macro",
        name_zh="白银工业需求的中国制造业景气参考",
        mechanism_zh="用中国制造业总指数与50点的差值估计白银工业需求方向。",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.2,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.20,
        unit_vol_mult=0.10,
        unit_tail_skew=0.05,
        benchmark_betas={**_silver_bench_betas(1.05)},
        etf_betas={"161226": 1.00},
        stock_betas={},
    ),
    "SILVER_VAULT_SQUEEZE_CARRY": CommodityFactorNode(
        node_id="SILVER_VAULT_SQUEEZE_CARRY",
        ring="ring_c3_silver_pgm",
        leg="micro_carry",
        name_zh="白银期货曲线展期、上期所仓单与递延方向",
        mechanism_zh="沪银近远月升贴水展期收益、上期所白银仓单分位与上金所Ag(T+D)递延费方向共同决定白银现货松紧",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=2.0,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.30,
        unit_vol_mult=0.14,
        unit_tail_skew=0.06,
        benchmark_betas={"cmd_XAG": 1.00, "cmd_SI": 1.00, "cmd_AG0": 1.15, "cmd_AgTD": 1.15},
        etf_betas={"161226": 0.90},
        stock_betas={},
    ),
    "LOF_161226_PREMIUM_DELIST_RISK": CommodityFactorNode(
        node_id="LOF_161226_PREMIUM_DELIST_RISK",
        ring="ring_c3_silver_pgm",
        leg="friction",
        name_zh="白银LOF(161226)折溢价收窄风险",
        mechanism_zh="有同日正式净值或同刻参考净值时，按已核正溢价值计算一次价差磨损情景。",
        half_life_days=10.0,
        saturation_cap=2.5,
        unit_val_pct=0.0,  # Exact premium haircut applied once via direct_shocks (zero double-counting!)
        unit_drift_5d_pct=-1.75,
        unit_drift_20d_pct=-3.50,
        unit_vol_mult=0.35,
        unit_tail_skew=-0.40,
        benchmark_betas={},
        etf_betas={},  # L3: Strictly applied via direct_shocks only (prevents accidental double-application!)
        stock_betas={},
        is_stress_node=True,
    ),
    "PGM_AUTO_SA_SUPPLY": CommodityFactorNode(
        node_id="PGM_AUTO_SA_SUPPLY",
        ring="ring_c3_silver_pgm",
        leg="macro",
        name_zh="铂钯汽车催化需求、南非矿供与金铂比极端估值",
        mechanism_zh="混动/燃油车铂替钯、纯电渗透对钯金结构压制、南非电力矿供瓶颈及极端金铂比回归",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.8,
        unit_drift_5d_pct=0.60,
        unit_drift_20d_pct=1.45,
        unit_vol_mult=0.14,
        unit_tail_skew=0.08,
        benchmark_betas={"cmd_XPT": 1.15},
        etf_betas={},
        stock_betas={},
    ),

    # ==================== RING C4: CRUDE OIL, SHIPPING & ZCE ENERGY/CHEM (6 NODES) ====================
    "OPEC_COMPLIANCE_QUOTA": CommodityFactorNode(
        node_id="OPEC_COMPLIANCE_QUOTA",
        ring="ring_c4_crude_energy_chem",
        leg="macro",
        name_zh="OPEC+产量基线、JMMC履约纪律与闲置产能",
        mechanism_zh="产油国联盟部长会产能基线、JMMC监督履约纪律与自愿减产协调决定中期原油供给底线",
        half_life_days=21.0,
        saturation_cap=2.2,
        unit_val_pct=3.0,
        unit_drift_5d_pct=0.85,
        unit_drift_20d_pct=1.85,
        unit_vol_mult=0.18,
        unit_tail_skew=0.08,
        benchmark_betas={"cmd_OIL": 1.30, "cmd_CL": 1.30, "cmd_SC0": 1.25},
        etf_betas={"159981": 0.25, "XLE": 1.10, "159870": 0.30},
        stock_betas={
            "600938": 1.10, "00883.HK": 1.10, "601857": 0.95, "00857.HK": 0.95,
            "XOM": 1.05, "CVX": 1.10,
        },
    ),
    "HORMUZ_REDSEA_SHIPPING": CommodityFactorNode(
        node_id="HORMUZ_REDSEA_SHIPPING",
        ring="ring_c4_crude_energy_chem",
        leg="macro",
        name_zh="霍尔木兹/红海航运咽喉与海运战险运价",
        mechanism_zh="海运咽喉与能源设施受扰推升运费与战争险保费，到岸计价的上海原油(SC0)弹性大于布伦特与WTI",
        half_life_days=14.0,
        saturation_cap=2.2,
        unit_val_pct=3.2,
        unit_drift_5d_pct=1.10,
        unit_drift_20d_pct=2.10,
        unit_vol_mult=0.26,
        unit_tail_skew=0.18,
        benchmark_betas={"cmd_OIL": 1.35, "cmd_SC0": 1.45, "cmd_CL": 1.05, "cmd_NG": 0.45},
        etf_betas={"159981": 0.25, "XLE": 0.85},
        stock_betas={
            "600938": 0.90, "00883.HK": 0.90, "601857": 0.75, "00857.HK": 0.75,
            "XOM": 0.85, "CVX": 0.85, "LNG": 0.55,
        },
    ),
    "EIA_OIL_INVENTORY_SHALE": CommodityFactorNode(
        node_id="EIA_OIL_INVENTORY_SHALE",
        ring="ring_c4_crude_energy_chem",
        leg="macro",
        name_zh="美国商业原油/成品油库存、战略储备(SPR)与页岩供给",
        mechanism_zh="EIA WPSR库存季节性偏离、低位战略石油储备缓冲约束与页岩钻机产能周期",
        half_life_days=14.0,
        saturation_cap=2.0,
        unit_val_pct=2.6,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.50,
        unit_vol_mult=0.15,
        unit_tail_skew=0.10,
        benchmark_betas={"cmd_CL": 1.25, "cmd_OIL": 1.10, "cmd_SC0": 0.85},
        etf_betas={"XLE": 0.90, "159981": 0.15},
        stock_betas={"XOM": 0.90, "CVX": 0.90, "600938": 0.75, "00883.HK": 0.75},
    ),
    "OIL_CURVE_ROLL_YIELD": CommodityFactorNode(
        node_id="OIL_CURVE_ROLL_YIELD",
        ring="ring_c4_crude_energy_chem",
        leg="micro_carry",
        name_zh="原油与油品期货贴水展期收益(Backwardation)与WTI持仓拥挤度",
        mechanism_zh="SC/燃料油/沥青与布油近远月期限结构展期收益，叠加WTI基金持仓历史分位逆向信号",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_val_pct=2.8,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.65,
        unit_vol_mult=0.12,
        unit_tail_skew=0.10,
        benchmark_betas={"cmd_SC0": 1.15, "cmd_OIL": 1.10, "cmd_CL": 1.10},
        etf_betas={"159981": 0.25, "XLE": 0.55},
        stock_betas={"600938": 0.65, "00883.HK": 0.65, "XOM": 0.50, "CVX": 0.50},
    ),
    "CN_REFINERY_EV_PEAK_OIL": CommodityFactorNode(
        node_id="CN_REFINERY_EV_PEAK_OIL",
        ring="ring_c4_crude_energy_chem",
        leg="macro",
        name_zh="中国地炼开工率与新能源/LNG重卡交通用油达峰压制",
        mechanism_zh="新能源车与LNG重卡对汽柴油的结构替代对高油价区间构成中期需求顶压制",
        half_life_days=40.0,
        saturation_cap=1.8,
        unit_val_pct=-2.2,
        unit_drift_5d_pct=-0.35,
        unit_drift_20d_pct=-0.95,
        unit_vol_mult=0.08,
        unit_tail_skew=-0.08,
        benchmark_betas={"cmd_SC0": 1.15, "cmd_OIL": 0.90, "cmd_CL": 0.65},
        etf_betas={"159981": 0.20, "XLE": 0.45},
        stock_betas={"601857": 0.60, "00857.HK": 0.60, "600938": 0.45, "00883.HK": 0.45},
        is_stress_node=True,
    ),
    "ZCE_CHEM_COAL_GLASS_CYCLE": CommodityFactorNode(
        node_id="ZCE_CHEM_COAL_GLASS_CYCLE",
        ring="ring_c4_crude_energy_chem",
        leg="macro",
        name_zh="郑商所能化专用周期(PTA/甲醇/玻璃/动力煤·159981核心驱动)",
        mechanism_zh="严格区分159981跟踪的郑商所易盛能化指数（PTA聚酯开工、煤制甲醇MTO价差、地产竣工玻璃需求、电厂动力煤日耗）与纯国际原油",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=3.6,
        unit_drift_5d_pct=0.95,
        unit_drift_20d_pct=2.00,
        unit_vol_mult=0.16,
        unit_tail_skew=0.06,
        benchmark_betas={"cmd_SC0": 0.20},
        etf_betas={"159981": 1.45, "159870": 0.95, "515220": 0.85},
        stock_betas={"601857": 0.30},
    ),

    # ==================== RING C5: COPPER & NON-FERROUS METALS (5 NODES) ====================
    "CU_MINE_SUPPLY_TCRC": CommodityFactorNode(
        node_id="CU_MINE_SUPPLY_TCRC",
        ring="ring_c5_copper_nonferrous",
        leg="macro",
        name_zh="铜矿端供给扰动(南美/印尼/刚果金)与冶炼TC/RC加工费",
        mechanism_zh="全球铜矿品位下滑、矿区干扰及极低现货TC/RC倒逼冶炼厂减产，夯实铜价成本与稀缺溢价",
        half_life_days=25.0,
        saturation_cap=2.2,
        unit_val_pct=3.0,
        unit_drift_5d_pct=0.75,
        unit_drift_20d_pct=1.70,
        unit_vol_mult=0.14,
        unit_tail_skew=0.10,
        benchmark_betas={"cmd_HG": 1.30, "cmd_CU0": 1.30},
        etf_betas={"159980": 1.05, "512400": 1.10},
        stock_betas={
            "FCX": 1.30, "603993": 1.30, "03993.HK": 1.30,
            "601899": 1.25, "02899.HK": 1.25,
        },
    ),
    "METALS_VISIBLE_INV_ARB": CommodityFactorNode(
        node_id="METALS_VISIBLE_INV_ARB",
        ring="ring_c5_copper_nonferrous",
        leg="micro_carry",
        name_zh="上期所低仓单挤仓、有色贴水展期与跨市套利",
        mechanism_zh="上期所铜/铝/锡注册仓单低分位与全线贴水展期，叠加美国铜关税引发的COMEX-LME跨市错配",
        half_life_days=14.0,
        saturation_cap=2.2,
        unit_val_pct=3.4,
        unit_drift_5d_pct=0.95,
        unit_drift_20d_pct=1.95,
        unit_vol_mult=0.16,
        unit_tail_skew=0.14,
        benchmark_betas={"cmd_CU0": 1.35, "cmd_HG": 1.15},
        etf_betas={"159980": 1.25, "512400": 0.90},
        stock_betas={
            "601899": 0.95, "02899.HK": 0.95, "603993": 1.00, "03993.HK": 1.00,
            "601600": 1.15, "02600.HK": 1.15, "01378.HK": 1.15, "FCX": 0.95,
        },
    ),
    "CU_GRID_AI_POWER_DEMAND": CommodityFactorNode(
        node_id="CU_GRID_AI_POWER_DEMAND",
        ring="ring_c5_copper_nonferrous",
        leg="macro",
        name_zh="中国特高压电网投资与全球AI数据中心电力用铜需求",
        mechanism_zh="电网升级、AI算力变压器/散热与电动车用铜构成多年度结构需求增量，对冲地产用铜拖累",
        half_life_days=45.0,
        saturation_cap=1.8,
        unit_val_pct=2.6,
        unit_drift_5d_pct=0.45,
        unit_drift_20d_pct=1.25,
        unit_vol_mult=0.08,
        unit_tail_skew=0.08,
        benchmark_betas={"cmd_HG": 1.10, "cmd_CU0": 1.10},
        etf_betas={"159980": 0.90, "512400": 0.95, "516150": 0.55},
        stock_betas={
            "FCX": 1.15, "601899": 1.15, "02899.HK": 1.15,
            "603993": 1.10, "03993.HK": 1.10, "601600": 0.65, "01378.HK": 0.65,
        },
    ),
    "INDO_NI_AL_SUPPLY_CAP": CommodityFactorNode(
        node_id="INDO_NI_AL_SUPPLY_CAP",
        ring="ring_c5_copper_nonferrous",
        leg="macro",
        name_zh="中国4500万吨电解铝产能红线 vs 印尼镍过剩分化(159980内部对冲)",
        mechanism_zh="国内4500万吨电解铝产能红线导致的紧供给与印尼HPAL/RKEF镍产能过剩在有色篮子内部形成显著分化",
        half_life_days=35.0,
        saturation_cap=2.0,
        unit_val_pct=2.8,
        unit_drift_5d_pct=0.55,
        unit_drift_20d_pct=1.35,
        unit_vol_mult=0.10,
        unit_tail_skew=0.06,
        benchmark_betas={"cmd_CU0": 0.15},
        etf_betas={"159980": 0.55, "512400": 0.70},
        stock_betas={"601600": 1.35, "02600.HK": 1.35, "01378.HK": 1.35},
    ),
    "CN_PMI_GLOBAL_MFG_CYCLE": CommodityFactorNode(
        node_id="CN_PMI_GLOBAL_MFG_CYCLE",
        ring="ring_c5_copper_nonferrous",
        leg="macro",
        name_zh="中国制造业景气与工业商品需求",
        mechanism_zh="用中国制造业总指数相对50点的差值和模型基线，估计工业金属、能化及白银需求。",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_val_pct=2.4,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.12,
        unit_tail_skew=0.06,
        benchmark_betas={
            "cmd_HG": 1.15, "cmd_CU0": 1.15, "cmd_SC0": 0.65, "cmd_OIL": 0.55,
            **_silver_bench_betas(0.55), "cmd_XPT": 0.50,
        },
        etf_betas={"159980": 1.10, "159981": 0.85, "512400": 1.05, "159870": 0.85, "161226": 0.50},
        stock_betas={
            "601899": 0.85, "02899.HK": 0.85, "603993": 0.90, "03993.HK": 0.90,
            "601600": 0.85, "02600.HK": 0.85, "01378.HK": 0.85, "FCX": 0.95,
        },
    ),

    # ==================== RING C6: NATGAS & AGRI / SOYMEAL (5 NODES) ====================
    "NG_STORAGE_WEATHER_HDD": CommodityFactorNode(
        node_id="NG_STORAGE_WEATHER_HDD",
        ring="ring_c6_natgas_agri",
        leg="macro",
        name_zh="EIA天然气储气季节偏离、供暖度日(HDD)与极端空头挤仓",
        mechanism_zh="美国本土48州储气相对季节均值偏离叠加CFTC基金极端持仓分位，冬季寒潮易触发剧烈右尾轧空",
        half_life_days=12.0,
        saturation_cap=2.4,
        unit_val_pct=3.8,
        unit_drift_5d_pct=1.35,
        unit_drift_20d_pct=2.50,
        unit_vol_mult=0.28,
        unit_tail_skew=0.28,
        benchmark_betas={"cmd_NG": 1.40},
        etf_betas={"XLE": 0.35},
        stock_betas={"LNG": 0.75, "601857": 0.35, "00857.HK": 0.35, "XOM": 0.30, "CVX": 0.35},
    ),
    "LNG_EXPORT_TTF_ARB": CommodityFactorNode(
        node_id="LNG_EXPORT_TTF_ARB",
        ring="ring_c6_natgas_agri",
        leg="macro",
        name_zh="美湾LNG出口产能与欧美TTF-HH价差套利",
        mechanism_zh="欧洲TTF与美国亨利枢纽价差及美湾液化出口扩产支撑美气需求底与液化利润，中长期受全球新产能投放制约",
        half_life_days=25.0,
        saturation_cap=2.0,
        unit_val_pct=2.6,
        unit_drift_5d_pct=0.65,
        unit_drift_20d_pct=1.40,
        unit_vol_mult=0.14,
        unit_tail_skew=0.10,
        benchmark_betas={"cmd_NG": 0.95},
        etf_betas={"XLE": 0.30},
        stock_betas={"LNG": 1.25, "CVX": 0.45, "XOM": 0.40},
    ),
    "SOY_TARIFF_WEATHER_WASDE": CommodityFactorNode(
        node_id="SOY_TARIFF_WEATHER_WASDE",
        ring="ring_c6_natgas_agri",
        leg="macro",
        name_zh="中美农产品关税冲击、南美拉尼娜天气与USDA供需报告",
        mechanism_zh="美豆关税与南美产区天气推高中国进口大豆成本，正向提振大商所豆粕与豆粕ETF，同时抬高生猪养殖饲料成本",
        half_life_days=25.0,
        saturation_cap=2.2,
        unit_val_pct=3.0,
        unit_drift_5d_pct=0.80,
        unit_drift_20d_pct=1.75,
        unit_vol_mult=0.16,
        unit_tail_skew=0.12,
        benchmark_betas={"dce_meal": 1.30},
        etf_betas={"159985": 1.25},
        stock_betas={"002714": -0.65},
    ),
    "CN_HOG_FEED_DEMAND_CRUSH": CommodityFactorNode(
        node_id="CN_HOG_FEED_DEMAND_CRUSH",
        ring="ring_c6_natgas_agri",
        leg="micro_carry",
        name_zh="能繁母猪生物周期(牧原交叉验证)、油厂压榨利润与豆粕展期收益",
        mechanism_zh="能繁母猪去化领先约10个月决定猪料豆粕需求，叠加压榨基差、豆粕结构性贴水展期与国债保证金息差",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_val_pct=2.2,
        unit_drift_5d_pct=0.50,
        unit_drift_20d_pct=1.15,
        unit_vol_mult=0.10,
        unit_tail_skew=0.04,
        benchmark_betas={"dce_meal": 1.15},
        etf_betas={"159985": 1.10},
        stock_betas={"002714": 0.45},
    ),
    "COMMODITY_ETF_IOPV_FRICTION": CommodityFactorNode(
        node_id="COMMODITY_ETF_IOPV_FRICTION",
        ring="ring_c6_natgas_agri",
        leg="friction",
        name_zh="商品ETF二级市场IOPV溢价磨损与券商重点监控警示",
        mechanism_zh="当场内收盘价显著高于官方净值时，通过direct_shocks按实单次扣除二级市场溢价磨损并施加回落负向漂移",
        half_life_days=7.0,
        saturation_cap=2.5,
        unit_val_pct=0.0,
        unit_drift_5d_pct=-1.40,
        unit_drift_20d_pct=-2.40,
        unit_vol_mult=0.26,
        unit_tail_skew=-0.30,
        benchmark_betas={},
        etf_betas={},
        stock_betas={},
        is_stress_node=True,
    ),
}

# Dedicated Layer-B Compliance Execution Gate Sentinel (ZERO phantom FV distortion, ZERO Tier/buy jargon!)
GOLD_RED_LIGHT_LOCK_NODE = CommodityFactorNode(
    node_id="GOLD_RED_LIGHT_LOCK",
    ring="ring_c1_gold_macro",
    leg="compliance_gate",
    name_zh="黄金红灯跨项目合规互斥锁",
    mechanism_zh="当黄金四关未全亮或处于红灯防守期时，仅在执行层维持零新增仓位约束（不扭曲底层公允估值）",
    half_life_days=30.0,
    saturation_cap=1.0,
    unit_val_pct=0.0,
    unit_drift_5d_pct=0.0,
    unit_drift_20d_pct=0.0,
    unit_vol_mult=0.0,
    unit_tail_skew=0.0,
    benchmark_betas={},
    etf_betas={code: 1.0 for code in GOLD_ETF_SPECS},
    stock_betas={s["code"]: 1.0 for s in COMMODITY_STOCK_SPECS if s["gold_exposed"]},
    is_stress_node=False,
)

assert len(COMMODITY_FACTOR_NODES) == 34, f"Expected 34 nodes, got {len(COMMODITY_FACTOR_NODES)}"
assert GOLD_RED_LIGHT_LOCK_NODE.unit_val_pct == 0.0
assert COMMODITY_FACTOR_NODES["LOF_161226_PREMIUM_DELIST_RISK"].unit_val_pct == 0.0
assert COMMODITY_FACTOR_NODES["LOF_161226_PREMIUM_DELIST_RISK"].etf_betas == {}
assert COMMODITY_FACTOR_NODES["COMMODITY_ETF_IOPV_FRICTION"].unit_val_pct == 0.0


def time_decay(age_days: float, half_life_days: float) -> float:
    """Strictly causal exponential decay weight in (0, 1]; pre-event ramp for upcoming events."""
    if half_life_days <= 0:
        return 1.0
    if age_days >= 0:
        return math.pow(0.5, age_days / half_life_days)
    days_until = -age_days
    if days_until > 14.0:
        return 0.0
    return 0.65 * math.exp(-days_until / 4.5)


def saturate_intensity(raw_sum: float, cap: float) -> float:
    """Smooth anti-double-counting saturation: `cap * tanh(raw_sum / cap)`."""
    if cap <= 0:
        return 0.0
    return cap * math.tanh(raw_sum / cap)


def get_target_betas(target_type: str, target_id: str) -> dict[str, float]:
    """Return `{node_id: beta}` across all 34 nodes for a benchmark, ETF, or commodity stock."""
    out: dict[str, float] = {}
    for nid, node in COMMODITY_FACTOR_NODES.items():
        if target_type == "benchmark":
            b = node.benchmark_betas.get(target_id, 0.0)
        elif target_type == "etf":
            b = node.etf_betas.get(target_id, 0.0)
        elif target_type == "stock":
            b = node.stock_betas.get(target_id, 0.0)
        else:
            raise ValueError(f"Unknown target_type: {target_type!r}")
        if abs(b) > 1e-9:
            out[nid] = float(b)
    return out


def propagate_commodity_impulses(
    node_intensities: dict[str, float],
    target_betas: dict[str, float],
    *,
    target_id: str | None = None,
    target_price_impulses: dict[str, float] | None = None,
    target_price_impulses_by_horizon: dict[int, dict[str, float]] | None = None,
    vol_only_intensities: dict[str, float] | None = None,
    direct_shocks: list[dict[str, Any]] | None = None,
    max_val_pct: float = 18.0,
    max_drift_5d_pct: float = 5.5,
    max_drift_20d_pct: float = 11.0,
) -> dict[str, Any]:
    """Propagate saturated 34-node impulses + vol-only upcoming events + exact direct friction shocks.

    Exact Mathematical Invariants:
      1. Every node is saturated via `cap * tanh(raw / cap)` before multiplication by beta.
      2. Quadrature (L2) volatility expansion: `vol_up = sqrt(sum(v_i^2))`.
      3. `vol_only_intensities` contribute strictly to `vol_multiplier` (zero val/drift hallucination).
      4. Stage-2 credit-crisis/Fed-pivot decoupling via `positive_intensity_beta_overrides` when
         `intensity > 0` and `target_id` is supplied.
      5. Exact 3-leg additive bridge:
           `round(macro_adj_pct + micro_carry_adj_pct - friction_haircut_pct, 2) == total_val_adj_pct`
         and exact ring breakdown consistency:
           `round(sum(v["val_pct"] for v in by_ring.values()), 2) == total_val_adj_pct`.
      6. `GOLD_RED_LIGHT_LOCK` carries `unit_val_pct == 0.0` (zero phantom FV distortion).
    """
    raw_macro = 0.0
    raw_micro = 0.0
    raw_haircut = 0.0
    drift_5d = 0.0
    drift_20d = 0.0
    drift_for_60d = 0.0
    pos_vol_sq = 0.0
    neg_vol_sum = 0.0
    tail_skew = 0.0

    contributions: list[dict[str, Any]] = []
    by_ring_raw: dict[str, dict[str, float]] = {}
    news_node_use: dict[str, dict[str, Any]] = {}

    def _add_ring(ring: str, dv_core: float, dh: float, d5: float, d20: float) -> None:
        b = by_ring_raw.setdefault(
            ring, {"core_val": 0.0, "haircut": 0.0, "drift_5d_pct": 0.0, "drift_20d_pct": 0.0}
        )
        b["core_val"] += dv_core
        b["haircut"] += dh
        b["drift_5d_pct"] += d5
        b["drift_20d_pct"] += d20

    def _accum_vol(node: CommodityFactorNode, intensity: float, beta: float, *, vol_only: bool = False) -> float:
        mag = abs(intensity * beta)
        nonlocal pos_vol_sq, neg_vol_sum
        if vol_only:
            dv_vol = mag * abs(node.unit_vol_mult)
            pos_vol_sq += dv_vol * dv_vol
            return dv_vol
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

    def _lookup_node(nid: str) -> CommodityFactorNode | None:
        if nid == GOLD_RED_LIGHT_LOCK_NODE.node_id:
            return GOLD_RED_LIGHT_LOCK_NODE
        return COMMODITY_FACTOR_NODES.get(nid)

    # The named-exposure input expresses target price direction. Other inputs express factor direction.
    target_price_impulses = target_price_impulses or {}
    baseline_impulses = ((nid, value, False) for nid, value in node_intensities.items())
    price_impulses = ((nid, value, True) for nid, value in target_price_impulses.items())
    for nid, raw_i, declared_price_direction in chain(baseline_impulses, price_impulses):
        node = _lookup_node(nid)
        if node is None or abs(raw_i) < 1e-6:
            continue
        beta = float(target_betas.get(nid, 0.0))
        if abs(beta) < 1e-6:
            continue

        intensity = saturate_intensity(float(raw_i), node.saturation_cap)
        if declared_price_direction:
            beta = abs(beta)
        elif intensity > 0 and target_id and target_id in node.positive_intensity_beta_overrides:
            beta = float(node.positive_intensity_beta_overrides[target_id])
            if abs(beta) < 1e-6:
                continue

        signed = intensity * beta
        dv = signed * (abs(node.unit_val_pct) if declared_price_direction else node.unit_val_pct)
        d5 = signed * (abs(node.unit_drift_5d_pct) if declared_price_direction else node.unit_drift_5d_pct)
        d20 = signed * (abs(node.unit_drift_20d_pct) if declared_price_direction else node.unit_drift_20d_pct)
        d60_input = d20
        if declared_price_direction and target_price_impulses_by_horizon is not None:
            def signed_for(horizon):
                value = target_price_impulses_by_horizon.get(horizon, {}).get(nid, 0.0)
                return saturate_intensity(value, node.saturation_cap) * beta

            d5 = signed_for(5) * abs(node.unit_drift_5d_pct)
            d20 = signed_for(20) * abs(node.unit_drift_20d_pct)
            d60_input = signed_for(60) * abs(node.unit_drift_20d_pct)
        if declared_price_direction:
            news_node_use[nid] = {
                "valuation": dv != 0 and node.leg in ("macro", "micro_carry"),
                "forecast_horizons": [days for days, drift in ((5, d5), (20, d20), (60, d60_input)) if drift != 0],
            }
        dvol = 0.0 if declared_price_direction else _accum_vol(node, intensity, beta)
        raw_dskew = 0.0 if declared_price_direction else signed * node.unit_tail_skew
        if node.is_stress_node and intensity > 0 and beta < 0 and raw_dskew > 0:
            dskew = min(0.08, raw_dskew * 0.35)
        else:
            dskew = raw_dskew

        if node.leg == "micro_carry":
            raw_micro += dv
        elif node.leg == "macro":
            raw_macro += dv

        drift_5d += d5
        drift_20d += d20
        drift_for_60d += d60_input
        tail_skew += dskew
        _add_ring(node.ring, dv if node.leg in ("macro", "micro_carry") else 0.0, 0.0, d5, d20)

        contributions.append(
            {
                "node_id": nid,
                "ring": node.ring,
                "ring_short_zh": COMMODITY_RINGS[node.ring]["short_zh"],
                "leg": node.leg,
                "name_zh": node.name_zh,
                "intensity": round(intensity, 3),
                "beta": round(beta, 3),
                "val_pct": round(dv, 2),
                "drift_5d_pct": round(d5, 2),
                "drift_20d_pct": round(d20, 2),
                "vol_mult_delta": round(dvol, 3),
                "tail_skew": round(dskew, 3),
                "haircut_pct": 0.0,
                "vol_only": False,
            }
        )

    # 2. Propagate upcoming un-released scheduled calendar events (`vol_only=True`)
    for nid, raw_v in (vol_only_intensities or {}).items():
        node = _lookup_node(nid)
        if node is None or abs(raw_v) < 1e-6:
            continue
        beta = float(target_betas.get(nid, 0.0))
        if abs(beta) < 1e-6:
            continue
        sat_v = saturate_intensity(abs(float(raw_v)), node.saturation_cap)
        dvol = _accum_vol(node, sat_v, beta, vol_only=True)
        if dvol >= 0.015:
            contributions.append(
                {
                    "node_id": nid,
                    "ring": node.ring,
                    "ring_short_zh": COMMODITY_RINGS[node.ring]["short_zh"],
                    "leg": node.leg,
                    "name_zh": f"{node.name_zh}（前瞻事件波动）",
                    "intensity": round(sat_v, 3),
                    "beta": round(beta, 3),
                    "val_pct": 0.0,
                    "drift_5d_pct": 0.0,
                    "drift_20d_pct": 0.0,
                    "vol_mult_delta": round(dvol, 3),
                    "tail_skew": 0.0,
                    "haircut_pct": 0.0,
                    "vol_only": True,
                }
            )

    # 3. Propagate per-asset direct shocks (IOPV premium haircut, 161226 delisting, gold lock audit)
    grouped_direct: dict[str, dict[str, Any]] = {}
    for ds in direct_shocks or []:
        nid = str(ds.get("node_id") or "")
        node = _lookup_node(nid)
        if node is None:
            continue
        raw_i = float(ds.get("intensity") or 0.0)
        dh = max(0.0, float(ds.get("haircut_pct") or 0.0))
        if abs(raw_i) < 1e-6 and dh <= 0 and nid != GOLD_RED_LIGHT_LOCK_NODE.node_id:
            continue
        grp = grouped_direct.setdefault(
            nid, {"raw_i": 0.0, "haircut_pct": 0.0, "labels": [], "reasons": []}
        )
        grp["raw_i"] += raw_i
        grp["haircut_pct"] = max(grp["haircut_pct"], dh)
        lbl = str(ds.get("label_zh") or "").strip()
        rsn = str(ds.get("reason_zh") or "").strip()
        if lbl and lbl not in grp["labels"]:
            grp["labels"].append(lbl)
        if rsn and rsn not in grp["reasons"]:
            grp["reasons"].append(rsn)

    for nid, grp in grouped_direct.items():
        node = _lookup_node(nid)
        assert node is not None
        intensity = saturate_intensity(grp["raw_i"], node.saturation_cap)
        dv = intensity * node.unit_val_pct
        d5 = intensity * node.unit_drift_5d_pct
        d20 = intensity * node.unit_drift_20d_pct
        dvol = _accum_vol(node, intensity, 1.0, vol_only=False)
        dskew = intensity * node.unit_tail_skew
        dh = float(grp["haircut_pct"])

        if node.leg == "micro_carry":
            raw_micro += dv
        elif node.leg == "macro":
            raw_macro += dv
        raw_haircut += dh
        drift_5d += d5
        drift_20d += d20
        drift_for_60d += d20
        tail_skew += dskew
        _add_ring(node.ring, dv if node.leg in ("macro", "micro_carry") else 0.0, dh, d5, d20)

        contributions.append(
            {
                "node_id": nid,
                "ring": node.ring,
                "ring_short_zh": COMMODITY_RINGS[node.ring]["short_zh"],
                "leg": node.leg,
                "name_zh": " / ".join(grp["labels"][:2]) or node.name_zh,
                "reason_zh": "；".join(grp["reasons"][:2]),
                "intensity": round(intensity, 3),
                "beta": 1.0,
                "val_pct": round(dv, 2),
                "drift_5d_pct": round(d5, 2),
                "drift_20d_pct": round(d20, 2),
                "vol_mult_delta": round(dvol, 3),
                "tail_skew": round(dskew, 3),
                "haircut_pct": round(dh, 2),
                "vol_only": False,
            }
        )

    # 4. Exact 3-leg additive bridge: macro_adj + micro_carry_adj - friction_haircut == total_val_adj
    raw_core = raw_macro + raw_micro
    sat_core = saturate_intensity(raw_core, max_val_pct)
    sat_ratio = 1.0 if abs(raw_core) < 1e-9 else (sat_core / raw_core)

    macro_adj_pct = round(raw_macro * sat_ratio, 2)
    sat_core_r = round(sat_core, 2)
    micro_carry_adj_pct = round(sat_core_r - macro_adj_pct, 2)
    friction_haircut_pct = round(raw_haircut, 2)
    total_val_adj_pct = round(macro_adj_pct + micro_carry_adj_pct - friction_haircut_pct, 2)

    # L2: Scale non-haircut by_ring core_val by sat_ratio so sum(by_ring[r]["val_pct"]) == total_val_adj_pct!
    by_ring_out: dict[str, dict[str, float]] = {}
    for rk, rv in by_ring_raw.items():
        ring_val = rv["core_val"] * sat_ratio - rv["haircut"]
        by_ring_out[rk] = {
            "val_pct": round(ring_val, 2),
            "drift_5d_pct": round(rv["drift_5d_pct"], 2),
            "drift_20d_pct": round(rv["drift_20d_pct"], 2),
        }
    if by_ring_out:
        ring_sum = round(sum(v["val_pct"] for v in by_ring_out.values()), 2)
        residual = round(total_val_adj_pct - ring_sum, 2)
        if abs(residual) > 0.0 and abs(residual) <= 0.05:
            anchor_ring = max(by_ring_out, key=lambda rk: abs(by_ring_out[rk]["val_pct"]))
            by_ring_out[anchor_ring]["val_pct"] = round(by_ring_out[anchor_ring]["val_pct"] + residual, 2)

    drift_5d_clamped = saturate_intensity(drift_5d, max_drift_5d_pct)
    drift_20d_clamped = saturate_intensity(drift_20d, max_drift_20d_pct)

    net_vol_delta = math.sqrt(pos_vol_sq) - min(0.22, neg_vol_sum)
    vol_multiplier = max(0.80, min(1.85, 1.0 + net_vol_delta))
    tail_skew_clamped = max(-0.50, min(0.40, tail_skew))

    contributions.sort(
        key=lambda c: (
            abs(c["val_pct"])
            + float(c.get("haircut_pct") or 0.0)
            + abs(c["drift_20d_pct"]) * 1.5
            + abs(c["vol_mult_delta"]) * 3.0
        ),
        reverse=True,
    )
    for c in contributions:
        if c.get("vol_only") or c.get("leg") == "compliance_gate":
            c["eff_val_pct"] = 0.0
        else:
            c["eff_val_pct"] = round(
                float(c["val_pct"]) * sat_ratio - float(c.get("haircut_pct") or 0.0), 2
            )

    return {
        "macro_adj_pct": macro_adj_pct,
        "micro_carry_adj_pct": micro_carry_adj_pct,
        "friction_haircut_pct": friction_haircut_pct,
        "total_val_adj_pct": total_val_adj_pct,
        "sat_ratio": round(sat_ratio, 4),
        "drift_5d_pct": round(drift_5d_clamped, 2),
        "drift_20d_pct": round(drift_20d_clamped, 2),
        "drift_60d_pct": round(saturate_intensity(drift_for_60d, max_drift_20d_pct), 2) * 1.45,
        "vol_multiplier": round(vol_multiplier, 3),
        "tail_skew": round(tail_skew_clamped, 3),
        "by_ring": by_ring_out,
        "news_node_use": news_node_use,
        "top_drivers": contributions[:8],
        "driver_count": len(contributions),
    }

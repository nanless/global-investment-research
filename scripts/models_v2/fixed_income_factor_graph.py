"""Bespoke 14-Node Fixed-Income, Credit, Convertible, REIT & 12-Channel Causal Factor Graph.

Pure Python 3.12 stdlib + internal `scripts.*` modules ONLY. Strictly read-only on `gold/*`
and `equity/state/*`. Deterministic when `include_live_fetch=False`.

Architecture:
  - 14 orthogonal causal factor nodes spanning China sovereign/PBOC YCC, CGB supply, bank/insurer
    OCI asset scarcity, equity-bond seesaw, WMP redemption feedback, deterministic repo calendar
    liquidity, US Fed SEP path, Treasury auction supply/liquidity, US breakeven inflation impulse
    (decoupled from real yields to preserve exact Fisher identity), US MOVE convexity stress,
    global TIC/BOJ repatriation, China deposit/insurance rate regulation, CB clause/reset/default
    stress, and C-REIT fundamental/supply pressure.
  - Explicit `rates_betas` (bp per unit intensity across 8 curve nodes), `spread_betas` (bp
    across 4 CN/US credit spread series), and `channel_betas` across all 12 MECE `CHANNEL_IDS`.
  - Smooth `tanh` saturation per node, L2 quadrature volatility expansion, and `vol_only=True`
    handling for strictly future scheduled catalysts without fabricating directional drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any

if __package__ and "." in __package__:
    from ..gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from ..gir_core.observations import _timestamp
    from ..gir_core.taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS
    from .. import non_equity_credit as nec
    from .. import non_equity_products as nep_source
    from .. import non_equity_rates as ner
else:  # pragma: no cover - script-dir top-level import
    from gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from gir_core.observations import _timestamp
    from gir_core.taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS
    import non_equity_credit as nec
    import non_equity_products as nep_source
    import non_equity_rates as ner

if "." in __package__:
    from ..gir_core.events import NON_DIRECTIONAL_STATES, news_status, policy_news, scheduled_events
else:
    from gir_core.events import NON_DIRECTIONAL_STATES, news_status, policy_news, scheduled_events
from .factor_graph import RINGS, saturate_intensity
from .non_equity_v2 import fit_ou_credit_spread


RATE_TARGETS: tuple[str, ...] = (
    "CN2Y",
    "CN10Y",
    "CN30Y",
    "US2Y",
    "US10Y",
    "US30Y",
    "DFII10",
    "T10YIE",
)

SPREAD_TARGETS: tuple[str, ...] = (
    "CN_AAA_3Y",
    "CN_AAA_5Y",
    "US_IG_OAS",
    "US_HY_OAS",
)


def _all_channels(overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {cid: 0.0 for cid in CHANNEL_IDS}
    if overrides:
        for k, v in overrides.items():
            if k in out:
                out[k] = float(v)
    return out


def _all_rates(overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {k: 0.0 for k in RATE_TARGETS}
    if overrides:
        for k, v in overrides.items():
            if k in out:
                out[k] = float(v)
    # Enforce exact Fisher identity on US 10Y beta: US10Y == DFII10 + T10YIE
    out["US10Y"] = round(out["DFII10"] + out["T10YIE"], 6)
    return out


def _all_spreads(overrides: dict[str, float] | None = None) -> dict[str, float]:
    out = {k: 0.0 for k in SPREAD_TARGETS}
    if overrides:
        for k, v in overrides.items():
            if k in out:
                out[k] = float(v)
    return out


@dataclass(frozen=True)
class FixedIncomeFactorNode:
    """Single canonical orthogonal causal factor node for fixed-income & 12 personal channels."""

    node_id: str
    ring: str
    name_zh: str
    mechanism_zh: str
    half_life_days: float
    saturation_cap: float
    unit_vol_mult: float
    is_stress_node: bool
    rates_betas: dict[str, float]      # bp per unit saturated intensity (+bp = yield up / bond price down)
    spread_betas: dict[str, float]     # bp per unit saturated intensity (+bp = spread wider / credit price down)
    channel_betas: dict[str, float]    # score points per unit saturated intensity across all 12 CHANNEL_IDS


FIXED_INCOME_NODES: dict[str, FixedIncomeFactorNode] = {
    "CN_PBOC_YCC_WINDOW_GUIDANCE": FixedIncomeFactorNode(
        node_id="CN_PBOC_YCC_WINDOW_GUIDANCE",
        ring="ring3_cn_macro_liquidity",
        name_zh="央行长债利率曲线引导与窗口指导",
        mechanism_zh="CN10Y跌破1.60%或CN30Y逼近2.00%时触发央行卖债/风险提示，抬升长端利率、陡峭化10s30s曲线并压制超长债ETF",
        half_life_days=14.0,
        saturation_cap=1.8,
        unit_vol_mult=0.18,
        is_stress_node=True,
        rates_betas=_all_rates({"CN2Y": 1.5, "CN10Y": 6.5, "CN30Y": 11.0}),
        spread_betas=_all_spreads({"CN_AAA_3Y": 1.0, "CN_AAA_5Y": 2.0}),
        channel_betas=_all_channels({
            "bonds": -6.0,
            "reverse_repo": 1.5,
            "large_cds": 2.0,
            "savings_insurance": 1.5,
            "c_reits": -2.0,
        }),
    ),
    "CN_GOV_BOND_SUPPLY_CALENDAR": FixedIncomeFactorNode(
        node_id="CN_GOV_BOND_SUPPLY_CALENDAR",
        ring="ring3_cn_macro_liquidity",
        name_zh="财政部超长期国债与地方专项债发行节奏",
        mechanism_zh="超长期特别国债及贴现国债集中招标带来一级供给消化压力，推升长端期限溢价",
        half_life_days=7.0,
        saturation_cap=1.6,
        unit_vol_mult=0.14,
        is_stress_node=True,
        rates_betas=_all_rates({"CN2Y": 1.0, "CN10Y": 4.5, "CN30Y": 8.5}),
        spread_betas=_all_spreads({"CN_AAA_3Y": 0.5, "CN_AAA_5Y": 1.5}),
        channel_betas=_all_channels({
            "bonds": -4.5,
            "reverse_repo": 2.5,
            "large_cds": 1.0,
        }),
    ),
    "CN_BANK_OCI_ASSET_SCARCITY": FixedIncomeFactorNode(
        node_id="CN_BANK_OCI_ASSET_SCARCITY",
        ring="ring3_cn_macro_liquidity",
        name_zh="银行自营OCI与险资长久期资产荒配置盘",
        mechanism_zh="信贷需求偏弱叠加保费现金流充裕形成结构性欠配买盘，压平长端国债收益并支撑高评级信用债与C-REITs高息资产",
        half_life_days=45.0,
        saturation_cap=1.8,
        unit_vol_mult=-0.08,
        is_stress_node=False,
        rates_betas=_all_rates({"CN2Y": -2.0, "CN10Y": -6.0, "CN30Y": -9.5}),
        spread_betas=_all_spreads({"CN_AAA_3Y": -2.5, "CN_AAA_5Y": -3.5}),
        channel_betas=_all_channels({
            "bonds": 7.5,
            "savings_insurance": 4.0,
            "large_cds": 3.0,
            "c_reits": 4.5,
            "funds_wm": 3.0,
        }),
    ),
    "CN_EQUITY_BOND_SEESAW": FixedIncomeFactorNode(
        node_id="CN_EQUITY_BOND_SEESAW",
        ring="ring4_cn_microstructure",
        name_zh="A股风险偏好回升与股债跷跷板抽水",
        mechanism_zh="A股放量上涨、融资保证金比例下调等风险偏好脉冲分流固收与场内货基资金，推高长债收益但利好可转债弹性",
        half_life_days=5.0,
        saturation_cap=1.8,
        unit_vol_mult=0.14,
        is_stress_node=False,
        rates_betas=_all_rates({"CN2Y": 1.0, "CN10Y": 4.5, "CN30Y": 7.5}),
        spread_betas=_all_spreads({"CN_AAA_3Y": 2.0, "CN_AAA_5Y": 3.0}),
        channel_betas=_all_channels({
            "bonds": -5.0,
            "reverse_repo": 2.0,
            "convertible_bonds": 6.5,
            "funds_wm": -1.5,
            "private_funds_trust": 2.0,
        }),
    ),
    "CN_WMP_REDEMPTION_FEEDBACK": FixedIncomeFactorNode(
        node_id="CN_WMP_REDEMPTION_FEEDBACK",
        ring="ring4_cn_microstructure",
        name_zh="银行理财破净赎回与信用债负反馈",
        mechanism_zh="理财破净率飙升、周度规模缩水及信托估值整改引发信用债集中抛售、AAA利差走阔与信用ETF深度贴水",
        half_life_days=12.0,
        saturation_cap=2.0,
        unit_vol_mult=0.22,
        is_stress_node=True,
        rates_betas=_all_rates({"CN2Y": 1.5, "CN10Y": 3.0, "CN30Y": 3.5}),
        spread_betas=_all_spreads({"CN_AAA_3Y": 8.5, "CN_AAA_5Y": 10.0}),
        channel_betas=_all_channels({
            "funds_wm": -9.5,
            "bonds": -3.5,
            "reverse_repo": 4.5,
            "large_cds": 5.0,
            "private_funds_trust": -4.0,
        }),
    ),
    "CN_REPO_CALENDAR_LIQUIDITY": FixedIncomeFactorNode(
        node_id="CN_REPO_CALENDAR_LIQUIDITY",
        ring="ring3_cn_macro_liquidity",
        name_zh="人民币回购日历效应与非银质押资金摩擦",
        mechanism_zh="周四3天息、月末/季末MPA考核、税期(15-18日)与节前长占款日推升GC001-DR001利差，直接抬升逆回购净收益",
        half_life_days=3.0,
        saturation_cap=2.0,
        unit_vol_mult=0.10,
        is_stress_node=True,
        rates_betas=_all_rates({"CN2Y": 2.5, "CN10Y": 1.5, "CN30Y": 0.5}),
        spread_betas=_all_spreads({"CN_AAA_3Y": 2.5, "CN_AAA_5Y": 2.0}),
        channel_betas=_all_channels({
            "reverse_repo": 9.0,
            "bonds": -1.5,
            "funds_wm": -1.0,
        }),
    ),
    "US_FED_SEP_POLICY_PATH": FixedIncomeFactorNode(
        node_id="US_FED_SEP_POLICY_PATH",
        ring="ring2_us_macro_tech",
        name_zh="美联储议息路径、点阵图与短端利率重定价",
        mechanism_zh="2Y-EFFR利差、核心PCE韧性与FOMC加息概率推升美债2Y与实际利率，利空SHY/BND/TLT但增厚SGOV/USFR/IB01票息",
        half_life_days=21.0,
        saturation_cap=2.0,
        unit_vol_mult=0.22,
        is_stress_node=True,
        rates_betas=_all_rates({
            "US2Y": 14.0,
            "US30Y": 5.5,
            "DFII10": 8.0,
            "T10YIE": 1.0,  # US10Y auto-equals 9.0
            "CN10Y": 1.5,
        }),
        spread_betas=_all_spreads({"US_IG_OAS": 4.0, "US_HY_OAS": 15.0}),
        channel_betas=_all_channels({
            "fx_deposits_wm": 3.5,
            "qdii_mrf": -4.5,
            "bonds": -1.5,
            "commodity_etfs": -2.0,
        }),
    ),
    "US_TREASURY_SUPPLY_AUCTION": FixedIncomeFactorNode(
        node_id="US_TREASURY_SUPPLY_AUCTION",
        ring="ring2_us_macro_tech",
        name_zh="美国财政部发债拍卖尾部与美元准备金抽水",
        mechanism_zh="QRA附息债供给、国债拍卖尾部走阔/认购倍数偏弱、TGA高水位叠加ON RRP耗尽与SRF启用，推升美债长端实际期限溢价",
        half_life_days=10.0,
        saturation_cap=1.8,
        unit_vol_mult=0.20,
        is_stress_node=True,
        rates_betas=_all_rates({
            "US2Y": 3.0,
            "US30Y": 12.5,
            "DFII10": 7.5,
            "T10YIE": 1.0,  # US10Y auto-equals 8.5
        }),
        spread_betas=_all_spreads({"US_IG_OAS": 3.0, "US_HY_OAS": 8.0}),
        channel_betas=_all_channels({
            "qdii_mrf": -3.5,
            "fx_deposits_wm": 1.0,
            "commodity_etfs": -1.5,
        }),
    ),
    "US_BREAKEVEN_INFLATION_IMPULSE": FixedIncomeFactorNode(
        node_id="US_BREAKEVEN_INFLATION_IMPULSE",
        ring="ring2_us_macro_tech",
        name_zh="美国盈亏平衡通胀预期与能源关税传导",
        mechanism_zh="布油走高、关税传导与通胀粘性推升T10YIE而非实际利率：严格区分名义债与TIPS，使VTIP相对SHY/BND/TLT产生纯通胀超额收益",
        half_life_days=20.0,
        saturation_cap=1.8,
        unit_vol_mult=0.16,
        is_stress_node=True,
        rates_betas=_all_rates({
            "US2Y": 5.5,
            "US30Y": 8.5,
            "DFII10": 0.0,   # Pure breakeven shock: zero real-rate shift
            "T10YIE": 9.0,   # US10Y auto-equals 9.0
        }),
        spread_betas=_all_spreads({"US_IG_OAS": 2.0, "US_HY_OAS": 6.0}),
        channel_betas=_all_channels({
            "commodity_etfs": 6.0,
            "qdii_mrf": -2.5,
            "fx_deposits_wm": -1.0,
        }),
    ),
    "US_MOVE_CONVEXITY_STRESS": FixedIncomeFactorNode(
        node_id="US_MOVE_CONVEXITY_STRESS",
        ring="ring2_us_macro_tech",
        name_zh="美债利率波动率MOVE与MBS负凸性冲击",
        mechanism_zh="MOVE指数高于80-95推升做市商VaR约束，打击BND内嵌机构MBS负凸性并走阔信用OAS与全市场债券风险锥",
        half_life_days=10.0,
        saturation_cap=2.0,
        unit_vol_mult=0.28,
        is_stress_node=True,
        rates_betas=_all_rates({
            "US2Y": 2.0,
            "US30Y": 6.5,
            "DFII10": 4.5,
            "T10YIE": 0.0,   # US10Y auto-equals 4.5
        }),
        spread_betas=_all_spreads({"US_IG_OAS": 7.5, "US_HY_OAS": 22.0}),
        channel_betas=_all_channels({
            "qdii_mrf": -4.0,
            "private_funds_trust": 3.0,
            "bonds": -1.5,
        }),
    ),
    "GLOBAL_FOREIGN_TIC_BOJ_REPAT": FixedIncomeFactorNode(
        node_id="GLOBAL_FOREIGN_TIC_BOJ_REPAT",
        ring="ring1_global_regional",
        name_zh="日央行加息、欧英央行鹰派与海外美债回流抛压",
        mechanism_zh="BOJ加息预期、USDJPY高企推升日元对冲成本及欧英央行偏鹰，引发日本等海外机构减持美债、推升美债10Y/30Y期限溢价",
        half_life_days=18.0,
        saturation_cap=1.8,
        unit_vol_mult=0.18,
        is_stress_node=True,
        rates_betas=_all_rates({
            "US2Y": 2.0,
            "US30Y": 8.5,
            "DFII10": 5.5,
            "T10YIE": 0.5,   # US10Y auto-equals 6.0
        }),
        spread_betas=_all_spreads({"US_IG_OAS": 3.0, "US_HY_OAS": 10.0}),
        channel_betas=_all_channels({
            "qdii_mrf": -2.5,
            "fx_deposits_wm": -2.0,
        }),
    ),
    "CN_DEPOSIT_INSURANCE_RATE_REG": FixedIncomeFactorNode(
        node_id="CN_DEPOSIT_INSURANCE_RATE_REG",
        ring="ring3_cn_macro_liquidity",
        name_zh="国内存款挂牌利率与人身险预定利率动态下调周期",
        mechanism_zh="大行定存/大额存单下调及金监局研究值逼近下调触发带，提升大额存单与长钱锁息配置紧迫性",
        half_life_days=60.0,
        saturation_cap=1.6,
        unit_vol_mult=-0.04,
        is_stress_node=False,
        rates_betas=_all_rates({"CN2Y": -2.5, "CN10Y": -3.0, "CN30Y": -4.0}),
        spread_betas=_all_spreads({"CN_AAA_3Y": -1.5, "CN_AAA_5Y": -1.5}),
        channel_betas=_all_channels({
            "large_cds": 8.0,
            "savings_insurance": 7.0,
            "bonds": 4.5,
            "tax_advantaged_accounts": 3.5,
            "funds_wm": 2.5,
        }),
    ),
    "CN_CB_CLAUSE_RESET_DEFAULT": FixedIncomeFactorNode(
        node_id="CN_CB_CLAUSE_RESET_DEFAULT",
        ring="ring6_micro_company_etf",
        name_zh="可转债信用排雷、强赎Z标与下修条款博弈",
        mechanism_zh="AA-以下低评级信用违约/退市冲击与强赎/到期兑付陷阱重创全市场转债511380，同时凸显AA+投资级511180的避险盾效应",
        half_life_days=15.0,
        saturation_cap=2.0,
        unit_vol_mult=0.20,
        is_stress_node=True,
        rates_betas=_all_rates({"CN10Y": -0.5, "CN30Y": -0.5}),
        spread_betas=_all_spreads({"CN_AAA_3Y": 1.5, "CN_AAA_5Y": 2.5}),
        channel_betas=_all_channels({"convertible_bonds": -7.5}),
    ),
    "CN_REIT_FUNDAMENTAL_SUPPLY": FixedIncomeFactorNode(
        node_id="CN_REIT_FUNDAMENTAL_SUPPLY",
        ring="ring5_sector_meso",
        name_zh="公募REITs扩容供给、商办破发与低换手流动性折价",
        mechanism_zh="上市扩至百只以上、商办IPO破发及日均换手低于0.5%形成供给与冲击成本压制，倒逼个人配置转向场外全收益指数基金",
        half_life_days=30.0,
        saturation_cap=1.8,
        unit_vol_mult=0.16,
        is_stress_node=True,
        rates_betas=_all_rates({}),
        spread_betas=_all_spreads({}),
        channel_betas=_all_channels({"c_reits": -7.5}),
    ),
}


# ---------------------------------------------------------------------------
# Clean Parsers (Explicit None handling; zero falsy-0.0 corruption!)
# ---------------------------------------------------------------------------

def _first_not_none(*vals: Any) -> Any:
    """Return the first element that is not None (preserves 0, 0.0, False cleanly)."""
    for v in vals:
        if v is not None:
            return v
    return None


def parse_cn_prob_pct(raw: Any) -> float | None:
    """Parse Chinese/English probability strings like '93%–94.5%（预测合约参考）' -> 93.75.

    Numeric rules (C4 fix):
      - `int` values are NEVER auto-scaled (`0 -> 0.0`, `1 -> 1.0`, `93 -> 93.0`).
      - Strictly interior `float` values `0.0 < v < 1.0` are scaled to `%` (`0.935 -> 93.5`).
      - `'0%'` returns `0.0` (never treated as falsy None).
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return round(float(raw), 3)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        return round(raw * 100.0, 3) if 0.0 < raw < 1.0 else round(raw, 3)
    text = str(raw).strip()
    if not text:
        return None
    m_range = re.search(
        r"(\d+(?:\.\d+)?)\s*%?\s*(?:–|—|-|~|～|至|到)\s*(\d+(?:\.\d+)?)\s*%",
        text,
    )
    if m_range:
        lo, hi = float(m_range.group(1)), float(m_range.group(2))
        return round(0.5 * (lo + hi), 3)
    m_single = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if m_single:
        return round(float(m_single.group(1)), 3)
    return None


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    text = str(val).strip().replace(",", "").rstrip("%")
    if not text:
        return None
    try:
        v = float(text)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _extract_first_number(text: str, pattern: str) -> float | None:
    m = re.search(pattern, text)
    if not m:
        return None
    return _safe_float(m.group(1))


def _load_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_edition_inventory(repo_root: Path, cutoff, calendar_overrides) -> dict[str, dict[str, Any]]:
    from .etf_inventory_helper import load_enriched_etf_inventory

    return load_enriched_etf_inventory(repo_root, cutoff=cutoff, calendar_overrides=calendar_overrides) if cutoff else {}


def load_non_equity_products_at(repo_root: Path, cutoff_cst: str | None) -> dict[str, Any]:
    """Read the latest eligible packet and validate each price against its own receipt."""
    cutoff = _timestamp(cutoff_cst)
    if cutoff is None:
        return {}
    folder = repo_root / nep_source.DIR
    head = _load_json_safe(folder / "latest.json")
    last_capture = cutoff.astimezone(nep_source.CST).strftime("%Y%m%dT%H%M%S%f")
    for path in sorted(folder.glob("observations-*.json"), reverse=True):
        match = re.fullmatch(r"observations-(\d{8})T(\d{6})\d{6}\.json", path.name)
        if not match or path.stem.removeprefix("observations-") > last_capture:
            continue
        try:
            raw = path.read_bytes()
            if path.name == head.get("file") and sha256(raw).hexdigest() != head.get("sha256"):
                continue
            packet = json.loads(raw)
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(packet, dict) or packet.get("schema") != 1:
            continue
        captured = _timestamp(packet.get("captured_at"))
        if (captured is None or captured > cutoff
                or captured.astimezone(nep_source.CST).strftime("%Y%m%d%H%M%S") != "".join(match.groups())
                or packet.get("as_of") != captured.astimezone(nep_source.CST).date().isoformat()
                or not isinstance(packet.get("feeds"), dict)):
            continue
        feeds = dict(packet["feeds"])
        for symbol in (*nep_source.CODES, "fx"):
            if not _eligible_product_quote(symbol, feeds.get(symbol), captured):
                feeds.pop(symbol, None)
        return {**packet, "feeds": feeds}
    return {}


def _eligible_product_quote(symbol, receipt, captured) -> bool:
    if not isinstance(receipt, dict):
        return False
    received = _timestamp(receipt.get("received_at"))
    digest = receipt.get("raw_sha256")
    if received is None or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        return False
    try:
        if symbol == "fx":
            data = receipt.get("data")
            if receipt.get("url") != nep_source.FX_URL or not isinstance(data, dict):
                return False
            bid, ask = _safe_float(data.get("bid")), _safe_float(data.get("ask"))
            if bid is None or ask is None or not (0 < bid <= ask):
                return False
            observed = _timestamp(data.get("stamp"))
        else:
            raw = receipt.get("text")
            if receipt.get("url") != f"https://qt.gtimg.cn/q={symbol}" or not isinstance(raw, str):
                return False
            if sha256(raw.encode("gb18030")).hexdigest() != digest:
                return False
            _, _, observed = nep_source.read_quote(symbol, raw)
    except (ValueError, IndexError):
        return False
    return observed is not None and observed <= received <= captured


def _parse_iso_date(raw: Any, fallback: date) -> date:
    if not raw:
        return fallback
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        return fallback


def _latest_val(series_map: dict[str, float] | None) -> float | None:
    if not series_map:
        return None
    d = max(series_map.keys())
    return _safe_float(series_map.get(d))


def _parse_channel_text_metrics(mac: dict[str, Any]) -> dict[str, Any]:
    """Extract live structured numerical metrics from multi_asset_channels.json (M1 & H4 fix)."""
    by_id = {
        str(ch.get("id")): ch
        for ch in (mac.get("channels") or [])
        if isinstance(ch, dict) and ch.get("id")
    }

    def _blob(cid: str) -> str:
        ch = by_id.get(cid) or {}
        parts = [
            str(ch.get("today_alert") or ""),
            str(ch.get("summary") or ""),
            str(ch.get("status_tag") or ""),
            str(ch.get("liquidity") or ""),
            str(ch.get("beginner_explainer") or ""),
            str(ch.get("rules_and_redlines") or ""),
        ]
        for km in ch.get("key_metrics") or []:
            parts.append(f"{km.get('label', '')}:{km.get('value', '')}")
        return " | ".join(parts)

    cb_txt = _blob("convertible_bonds")
    reit_txt = _blob("c_reits")

    # 3. Convertible bond explicit median price (None if not stated in channel JSON), index & 118064 conv price
    cb_median_price = _extract_first_number(cb_txt, r"转债中位[数价][^0-9]*?(\d+(?:\.\d+)?)")
    if cb_median_price is None:
        cb_median_price = _extract_first_number(cb_txt, r"中位价[^0-9]*?(\d+(?:\.\d+)?)")
    cb_index_close = _extract_first_number(cb_txt, r"中证转债(?:指数)?[^0-9]*?(?:收于|报|日收)?\s*(\d+(?:\.\d+)?)")
    cb_118064_conv_price = _extract_first_number(cb_txt, r"公告转股价\s*(\d+(?:\.\d+)?)\s*元")

    # 4. C-REITs daily turnover (%) & daily volume (100M RMB) strictly anchored to turnover/volume phrases
    reit_turn_pct = _extract_first_number(reit_txt, r"换手(?:率)?[^0-9]*?(\d+(?:\.\d+)?)\s*%")
    reit_vol_100m = _extract_first_number(reit_txt, r"日(?:均)?成交(?:额)?(?:仅)?[^0-9]*?(\d+(?:\.\d+)?)\s*亿")
    housing_yield = _extract_first_number(reit_txt, r"住宅[^0-9]*?(\d+(?:\.\d+)?)\s*%")

    return {
        "cb_median_price": cb_median_price,  # None if absent from JSON (honest disclosure; never mis-parsed!)
        "cb_index_close_text": cb_index_close,
        "cb_118064_conv_price": _first_not_none(cb_118064_conv_price, 48.50),
        "reit_daily_turnover_pct": _first_not_none(reit_turn_pct, 0.36),
        "reit_daily_vol_100m": _first_not_none(reit_vol_100m, 4.33),
        "tier1_housing_net_yield_pct": _first_not_none(housing_yield, 1.42),
        "parsed_fields_ok": {
            "cb_118064_conv_price": cb_118064_conv_price is not None,
            "reit_daily_turnover_pct": reit_turn_pct is not None,
            "reit_daily_vol_100m": reit_vol_100m is not None,
            "tier1_housing_net_yield_pct": housing_yield is not None,
        },
    }


def extract_fixed_income_signals(
    repo_root: Path,
    *,
    include_live_fetch: bool = False,
    rates_obs: dict[str, Any] | None = None,
    credit_pkt: dict[str, Any] | None = None,
    gold_snapshot_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only extraction of all 14 fixed-income causal node intensities & upcoming vol-only catalysts.

    Never mutates `gold/*` or `equity/state/*`. Deterministic when `include_live_fetch=False`.
    """
    _ = include_live_fetch
    root = Path(repo_root)

    gold_snap = (
        dict(gold_snapshot_override)
        if gold_snapshot_override is not None
        else _load_json_safe(root / "gold" / "data_snapshot.json")
    )
    market_state = _load_json_safe(root / "equity" / "state" / "market_state.json")
    cutoff_cst = market_state.get("as_of_cst")
    cutoff = _timestamp(cutoff_cst)
    if gold_snapshot_time(gold_snap, edition=market_state.get("edition_id"), cutoff=cutoff_cst) is None:
        gold_snap = {}
    mac = _load_json_safe(root / "equity" / "state" / "multi_asset_channels.json")
    pol_cal = _load_json_safe(root / "equity" / "state" / "policy_calendar.json")
    etf_inv = _load_edition_inventory(root, cutoff, market_state.get("calendar_overrides"))
    nep = load_non_equity_products_at(root, cutoff_cst)

    if rates_obs is None:
        try:
            rates_obs = ner.settlement_observations(root, known_at=cutoff) if cutoff else {}
        except Exception:
            rates_obs = {"captured_at": None, "series": {}}
    rate_series: dict[str, dict[str, float]] = rates_obs.get("series") or {}

    if credit_pkt is None:
        try:
            credit_pkt = nec.read_packet(root / nec.DIR, known_at=cutoff) if cutoff else {}
        except Exception:
            credit_pkt = {"sources": {}}
    credit_bundle = nec.curve_bundle(credit_pkt.get("sources") or {}, known_at=cutoff) if cutoff else {}

    as_of_raw = market_state.get("as_of_cst") or gold_snap.get("as_of_short") or "2026-11-30"
    as_of_date = _parse_iso_date(as_of_raw, date(2026, 11, 30))

    ch_metrics = _parse_channel_text_metrics(mac)
    rates_core = market_state.get("rates_bonds_core") or {}
    cn_rates_state = rates_core.get("cn_rates") or {}
    a_sh = (market_state.get("markets") or {}).get("a_share") or {}

    # M5 fix: Single matched Chinabond date across CN 2Y, 10Y, 30Y (zero 11/27 vs 11/30 splicing!)
    cn_curve_date: str | None = None
    cn2y_matched: float | None = None
    cn10y_matched: float | None = None
    cn30y_matched: float | None = None
    if credit_bundle:
        cn_2y_series = rate_series.get("cn_2Y") or {}
        common_cn_days = sorted(set(credit_bundle.keys()) & set(cn_2y_series.keys()))
        target_d = common_cn_days[-1] if common_cn_days else max(credit_bundle.keys())
        gov_row = credit_bundle[target_d].get("government") or []
        if len(gov_row) == 8 and gov_row[6] is not None and gov_row[7] is not None:
            cn_curve_date = target_d
            cn2y_matched = _safe_float(cn_2y_series.get(target_d))
            cn10y_matched = _safe_float(gov_row[6])
            cn30y_matched = _safe_float(gov_row[7])

    # C4 fix: ALWAYS use _first_not_none so genuine 0.0 readings are never overwritten by fallbacks!
    cn2y = float(_first_not_none(cn2y_matched, _latest_val(rate_series.get("cn_2Y")), _safe_float(cn_rates_state.get("cgb2y_pct")), 1.20))
    cn10y = float(_first_not_none(cn10y_matched, _latest_val(rate_series.get("cn_10Y")), _safe_float(cn_rates_state.get("cgb10y_pct")), 1.584))
    cn30y = float(_first_not_none(cn30y_matched, _latest_val(rate_series.get("cn_30Y")), _safe_float(cn_rates_state.get("cgb30y_pct")), 2.0706))
    omo = float(_first_not_none(_safe_float(cn_rates_state.get("policy_rate_overnight_omo_pct")), 1.25))
    gc001 = float(_first_not_none(_latest_val(rate_series.get("gc")), _safe_float(cn_rates_state.get("gc001_pct")), 1.285))
    dr001 = float(_first_not_none(_latest_val(rate_series.get("DR001")), _safe_float(cn_rates_state.get("dr001_pct")), 1.282))
    dr007 = float(_first_not_none(_latest_val(rate_series.get("DR007")), 1.4262))

    anchor_sources = {}

    def us_anchor(series, field, default):
        snapshot = _safe_float(gold_snap.get(field))
        if snapshot is not None:
            anchor_sources[series] = {"basis": "snapshot_anchor", "field": f"黄金状态 {field}"}
            return float(snapshot)
        values = rate_series.get(series) or {}
        archive = _latest_val(values)
        if archive is not None:
            anchor_sources[series] = {"basis": "archive"}
            return float(archive)
        anchor_sources[series] = {"basis": "assumption"}
        return float(default)

    us2y = us_anchor("us_2Y", "us2y_pct", 4.69)
    us10y = us_anchor("us_10Y", "us10y_pct", 4.94)
    us30y = us_anchor("us_30Y", "us30y_pct", 5.33)
    dfii10 = us_anchor("tips_10Y", "dfii10_live_pct", 2.79)
    t10yie = float(_first_not_none(_safe_float(gold_snap.get("t10yie_live_pct")), round(us10y - dfii10, 4)))
    effr = float(_first_not_none(_safe_float(gold_snap.get("effr_pct")), _latest_val(rate_series.get("effr")), 3.88))
    sofr = float(_first_not_none(_safe_float(gold_snap.get("sofr_pct")), _latest_val(rate_series.get("sofr")), 3.98))
    move = float(_first_not_none(_safe_float(gold_snap.get("move_index_close")), 95.3))
    hy_oas = float(_first_not_none(_safe_float(gold_snap.get("hy_oas_bp")), 377.0))
    ccc_oas = float(_first_not_none(_safe_float(gold_snap.get("ccc_oas_bp")), 1417.0))
    coreweave_cds = float(_first_not_none(_safe_float(gold_snap.get("coreweave_cds_bp")), 1314.0))
    srf_b = float(_first_not_none(_safe_float(gold_snap.get("srf_usd_b")), 0.0))
    tga_b = float(_first_not_none(_safe_float(gold_snap.get("tga_usd_b")), 923.56))
    on_rrp_m = float(_first_not_none(_safe_float(gold_snap.get("on_rrp_usd_m")), 0.0))
    auc_tail = float(_first_not_none(_safe_float(gold_snap.get("us_7y_auction_tail_bp")), 0.0))
    auc_btc = float(_first_not_none(_safe_float(gold_snap.get("us_7y_auction_btc")), 2.43))
    auc_indirect = float(_first_not_none(_safe_float(gold_snap.get("us_7y_auction_indirects_pct")), 58.2))
    core_pce_yoy = float(_first_not_none(_safe_float(gold_snap.get("us_core_pce_oct_yoy_pct")), 3.3))
    q3_gdp = float(_first_not_none(_safe_float(gold_snap.get("us_q3_gdp_2nd_pct")), 4.3))
    claims_k = float(_first_not_none(_safe_float(gold_snap.get("us_initial_claims_k")), 189.0))
    brent = float(_first_not_none(_safe_float(gold_snap.get("brent_settle_usd")), 95.44))
    usdjpy = float(_first_not_none(_safe_float(gold_snap.get("usd_jpy")), _latest_val(rate_series.get("fx_USDJPY")), 159.54))
    usdcny = float(_first_not_none(_safe_float(gold_snap.get("usd_cny_1630")), _latest_val(rate_series.get("onshore_close")), 6.6527))
    gold_locked = not gold_buy_authorized(
        gold_snap, edition=market_state.get("edition_id"), cutoff=cutoff_cst,
    )

    # Central bank hike probabilities parsed cleanly via _first_not_none (preserves 0.0!)
    fed_hike_prob = float(_first_not_none(parse_cn_prob_pct(gold_snap.get("fed_dec_hike_prob")), 50.0))
    ecb_hike_prob = float(_first_not_none(parse_cn_prob_pct(gold_snap.get("ecb_dec_hike_prob")), 50.0))
    boe_hike_prob = float(_first_not_none(parse_cn_prob_pct(gold_snap.get("boe_dec_hike_prob")), 50.0))
    boj_hike_prob = float(_first_not_none(parse_cn_prob_pct(gold_snap.get("boj_dec_hike_prob")), 50.0))

    # Credit spread 5d change & OU z-scores
    cn_aaa_3y_z, cn_aaa_5y_z, cn_aaa_3y_5d_chg = 0.0, 0.0, 0.0
    if credit_bundle:
        s3 = nec.spread_series(credit_bundle, "notes", 3)  # 3年
        s5 = nec.spread_series(credit_bundle, "notes", 4)  # 5年
        v3 = list(s3.values())
        v5 = list(s5.values())
        if len(v3) >= 25:
            ou3 = fit_ou_credit_spread(v3, horizon_days=20)
            cn_aaa_3y_z = float(ou3["z_vs_equilibrium"])
            cn_aaa_3y_5d_chg = v3[-1] - v3[-6]
        if len(v5) >= 25:
            ou5 = fit_ou_credit_spread(v5, horizon_days=20)
            cn_aaa_5y_z = float(ou5["z_vs_equilibrium"])

    # Credit ETF NAV discount stress from edition_inventory
    credit_etf_codes = ("511220", "511030", "159600", "551500", "551520", "511070", "511110")
    credit_devs = [
        float(etf_inv[c]["deviation_pct"])
        for c in credit_etf_codes
        if c in etf_inv and _safe_float(etf_inv[c].get("deviation_pct")) is not None
    ]
    avg_credit_disc_pct = (sum(credit_devs) / len(credit_devs)) if credit_devs else 0.0

    # Equity-bond seesaw inputs from market_state
    idx_mat = {str(x.get("code")): x for x in (a_sh.get("index_matrix") or []) if isinstance(x, dict)}
    csi300_chg = float(_first_not_none(_safe_float((idx_mat.get("000300") or {}).get("change_pct")), 0.0))
    csi1000_chg = float(_first_not_none(_safe_float((idx_mat.get("000852") or {}).get("change_pct")), 0.0))

    raw_intensities: dict[str, float] = {nid: 0.0 for nid in FIXED_INCOME_NODES}
    vol_only_intensities: dict[str, float] = {nid: 0.0 for nid in FIXED_INCOME_NODES}
    signal_log: list[dict[str, Any]] = []

    def _add_signal(
        node_id: str,
        delta: float,
        source: str,
        reason_zh: str,
        *,
        vol_only: bool = False,
    ) -> None:
        if node_id not in FIXED_INCOME_NODES or abs(delta) < 1e-4:
            return
        if vol_only:
            vol_only_intensities[node_id] += abs(delta)
        else:
            raw_intensities[node_id] += delta
        signal_log.append({
            "node_id": node_id,
            "delta": round(delta, 3),
            "vol_only": vol_only,
            "source": source,
            "reason_zh": reason_zh,
        })

    # 1. CN_PBOC_YCC_WINDOW_GUIDANCE
    if cn10y < 1.65:
        ycc_i = max(0.0, (1.65 - cn10y) / 0.12)
        if cn30y < 2.05:
            ycc_i += (2.05 - cn30y) / 0.10
        _add_signal(
            "CN_PBOC_YCC_WINDOW_GUIDANCE",
            min(1.4, ycc_i),
            "non_equity_credit+rates",
            f"CN10Y={cn10y:.3f}%处于1.55%-1.65%央行长债警戒带（同日CN30Y={cn30y:.4f}%）",
        )

    # 2. CN_GOV_BOND_SUPPLY_CALENDAR
    slope_10s30s_bp = (cn30y - cn10y) * 100.0
    if slope_10s30s_bp > 35.0:
        _add_signal(
            "CN_GOV_BOND_SUPPLY_CALENDAR",
            min(0.85, (slope_10s30s_bp - 35.0) / 30.0),
            "non_equity_credit",
            f"10s30s期限利差={slope_10s30s_bp:.1f}bp（超长债续发与期限溢价消化）",
        )

    # 3. CN_BANK_OCI_ASSET_SCARCITY
    scarcity_i = 0.55 + max(0.0, (omo - cn2y) * 4.0)
    _add_signal(
        "CN_BANK_OCI_ASSET_SCARCITY",
        min(1.3, scarcity_i),
        "non_equity_rates+market_state",
        f"CN2Y={cn2y:.3f}%相对隔夜OMO {omo:.2f}%偏低，反映银行保险结构性欠配与资产荒买盘",
    )

    # 4. CN_EQUITY_BOND_SEESAW
    eq_impulse = 0.45 * csi300_chg + 0.55 * csi1000_chg
    if abs(eq_impulse) > 0.6:
        _add_signal(
            "CN_EQUITY_BOND_SEESAW",
            max(-1.2, min(1.3, eq_impulse / 3.2)),
            "market_state.a_share",
            f"A股沪深300 {csi300_chg:+.2f}% / 中证1000 {csi1000_chg:+.2f}% 引发股债跷跷板资金切换",
        )

    # 5. CN_WMP_REDEMPTION_FEEDBACK
    wmp_i = 0.0
    wmp_parts = []
    if cn_aaa_3y_z > 1.0 or cn_aaa_5y_z > 1.0:
        wmp_i += min(0.6, 0.25 * max(cn_aaa_3y_z, cn_aaa_5y_z))
        wmp_parts.append("AAA信用利差高于历史中枢")
    if avg_credit_disc_pct < -0.15:
        wmp_i += min(0.4, abs(avg_credit_disc_pct) / 0.6)
        wmp_parts.append(f"所用信用债基金平均偏离{avg_credit_disc_pct:.2f}%")
    if wmp_parts:
        _add_signal("CN_WMP_REDEMPTION_FEEDBACK", min(1.8, wmp_i),
                    "non_equity_credit+edition_inventory", "信用市场压力参照：" + "、".join(wmp_parts))

    # 6. CN_REPO_CALENDAR_LIQUIDITY
    gc_dr_basis_bp = (gc001 - dr001) * 100.0
    repo_i = max(0.0, gc_dr_basis_bp / 40.0)
    if as_of_date.day >= 27 or as_of_date.day <= 2:
        repo_i += 0.35
    if as_of_date.weekday() == 3:
        repo_i += 0.55
    if 15 <= as_of_date.day <= 18:
        repo_i += 0.30
    _add_signal(
        "CN_REPO_CALENDAR_LIQUIDITY",
        min(1.5, repo_i),
        "non_equity_rates+calendar",
        f"GC001={gc001:.3f}% vs DR001={dr001:.3f}%（基差{gc_dr_basis_bp:+.1f}bp，月末/日历资金时点）",
    )

    # 7. US_FED_SEP_POLICY_PATH
    spread_2y_ff_bp = (us2y - effr) * 100.0
    fed_i = (
        max(-1.0, min(1.0, (spread_2y_ff_bp - 20.0) / 75.0))
        + max(-0.8, min(0.8, (fed_hike_prob - 50.0) / 55.0))
        + max(0.0, (core_pce_yoy - 2.5) / 1.8)
    ) * 0.55
    _add_signal(
        "US_FED_SEP_POLICY_PATH",
        max(-1.5, min(1.8, fed_i)),
        "gold/data_snapshot.json",
        f"2Y-EFFR={spread_2y_ff_bp:+.0f}bp，议息加息概率中值{fed_hike_prob:.2f}%，核心PCE {core_pce_yoy:.1f}% / GDP {q3_gdp:.1f}% / 初请{claims_k:.0f}k",
    )

    # 8. US_TREASURY_SUPPLY_AUCTION
    supply_i = 0.0
    if auc_tail > 0.0:
        supply_i += min(0.7, auc_tail / 1.5)
    if auc_btc < 2.55:
        supply_i += min(0.5, (2.55 - auc_btc) * 2.0)
    if auc_indirect < 65.0:
        supply_i += min(0.4, (65.0 - auc_indirect) / 18.0)
    if tga_b > 800.0 and on_rrp_m < 5000.0:
        supply_i += 0.35
    if srf_b > 5.0:
        supply_i += min(0.5, srf_b / 40.0)
    _add_signal(
        "US_TREASURY_SUPPLY_AUCTION",
        min(1.6, supply_i),
        "gold/data_snapshot.json",
        f"7Y美债拍卖尾部+{auc_tail:.1f}bp / BTC {auc_btc:.2f} / 间接认购{auc_indirect:.1f}%，TGA ${tga_b:.1f}B / SRF ${srf_b:.2f}B / RRP ${on_rrp_m:.0f}M",
    )

    # 9. US_BREAKEVEN_INFLATION_IMPULSE
    be_i = 0.0
    if brent > 82.0:
        be_i += min(0.8, (brent - 82.0) / 22.0)
    if core_pce_yoy > 2.6:
        be_i += min(0.6, (core_pce_yoy - 2.6) / 1.4)
    if t10yie > 2.10:
        be_i += min(0.5, (t10yie - 2.10) / 0.30)
    _add_signal(
        "US_BREAKEVEN_INFLATION_IMPULSE",
        min(1.5, be_i),
        "gold/data_snapshot.json",
        f"布伦特原油${brent:.2f}、核心PCE {core_pce_yoy:.1f}%、T10YIE={t10yie:.2f}%推升通胀盈亏平衡预期",
    )

    # 10. US_MOVE_CONVEXITY_STRESS
    move_i = max(0.0, (move - 80.0) / 25.0)
    if ccc_oas > 1100.0 or coreweave_cds > 800.0:
        move_i += 0.35
    _add_signal(
        "US_MOVE_CONVEXITY_STRESS",
        min(1.7, move_i),
        "gold/data_snapshot.json",
        f"MOVE={move:.1f}（高于80中性线），CCC利差={ccc_oas:.0f}bp / HY利差={hy_oas:.0f}bp / CoreWeave CDS={coreweave_cds:.0f}bp",
    )

    # 11. GLOBAL_FOREIGN_TIC_BOJ_REPAT
    repat_i = (
        max(0.0, (boj_hike_prob - 45.0) / 50.0) * 0.55
        + max(0.0, (usdjpy - 150.0) / 15.0) * 0.35
        + max(0.0, (ecb_hike_prob - 50.0) / 80.0) * 0.25
        + max(0.0, (boe_hike_prob - 50.0) / 80.0) * 0.20
    )
    _add_signal(
        "GLOBAL_FOREIGN_TIC_BOJ_REPAT",
        min(1.6, repat_i),
        "gold/data_snapshot.json",
        f"BOJ加息概率{boj_hike_prob:.1f}%、ECB {ecb_hike_prob:.1f}%、BOE {boe_hike_prob:.1f}%，USDJPY={usdjpy:.2f}",
    )

    # No date-bound rate or rule receipt is available for a current deposit/insurance impulse.

    # 13. CN_CB_CLAUSE_RESET_DEFAULT
    cb_med = ch_metrics["cb_median_price"]
    cb_stress = 0.45 + (max(0.0, (float(cb_med) - 115.0) / 25.0) if cb_med is not None else 0.15)
    _add_signal(
        "CN_CB_CLAUSE_RESET_DEFAULT",
        min(1.3, cb_stress),
        "multi_asset_channels.json",
        "存量可转债低评级信用排雷与临期强赎/到期兑付窗口交织",
    )

    # 14. CN_REIT_FUNDAMENTAL_SUPPLY
    reit_turn = float(ch_metrics["reit_daily_turnover_pct"])
    reit_i = 0.45 + (0.45 if reit_turn < 0.50 else 0.0)
    _add_signal(
        "CN_REIT_FUNDAMENTAL_SUPPLY",
        min(1.4, reit_i),
        "multi_asset_channels.json",
        f"公募REITs扩容百只且日均换手{reit_turn:.2f}%（低于0.5%薄量阈值，商办破发压制）",
    )

    # Upcoming Scheduled Catalysts -> strictly future (days_ahead >= 1) and vol_only=True
    upcoming_catalysts: list[dict[str, Any]] = []
    seen_cat_keys: set[str] = set()

    def _register_catalyst(ev_date: str, title: str, node_id: str, vol_mag: float, region: str) -> None:
        parsed_d = _parse_iso_date(ev_date, as_of_date)
        days_ahead = (parsed_d - as_of_date).days
        if days_ahead <= 0 or days_ahead > 21:
            return
        dedup_key = f"{parsed_d.isoformat()}:{node_id}:{title[:16]}"
        if dedup_key in seen_cat_keys:
            return
        seen_cat_keys.add(dedup_key)
        proximity = max(0.45, 1.0 - days_ahead / 28.0)
        eff_vol = round(vol_mag * proximity, 3)
        _add_signal(
            node_id,
            eff_vol,
            "policy_calendar.json",
            f"前瞻催化({parsed_d.isoformat()}, T+{days_ahead}d): {title}",
            vol_only=True,
        )
        upcoming_catalysts.append({
            "date_cst": parsed_d.isoformat(),
            "days_ahead": days_ahead,
            "region": region,
            "node_id": node_id,
            "title": title,
            "vol_only": True,
            "vol_intensity": eff_vol,
        })

    # 1) Primary source: policy_calendar.json events
    for ev in scheduled_events(pol_cal, str(market_state.get("as_of_cst") or as_of_date.isoformat())):
        ev_date = str(ev.get("date_cst") or "")
        title = str(ev.get("title") or "")
        region = str(ev.get("region") or "")
        tier = str(ev.get("impact_tier") or "P1")
        base_mag = 0.85 if tier == "P0" else 0.55
        t_low = title.lower()
        if "bcred" in t_low or "黑石" in title or "私募信贷" in title:
            _register_catalyst(ev_date, title, "US_MOVE_CONVEXITY_STRESS", 0.75, region)
        elif "fomc" in t_low or "美联储" in title or "点阵图" in title:
            _register_catalyst(ev_date, title, "US_FED_SEP_POLICY_PATH", 0.95, region)
        elif "cpi" in t_low or "消费者物价" in title or "核心 pce" in t_low:
            if region == "US":
                _register_catalyst(ev_date, title, "US_BREAKEVEN_INFLATION_IMPULSE", 0.85, region)
                _register_catalyst(ev_date, title, "US_FED_SEP_POLICY_PATH", 0.65, region)
        elif "非农" in title or "nfp" in t_low:
            _register_catalyst(ev_date, title, "US_FED_SEP_POLICY_PATH", 0.85, region)
        elif "欧洲央行" in title or "英国央行" in title or "日本银行" in title:
            _register_catalyst(ev_date, title, "GLOBAL_FOREIGN_TIC_BOJ_REPAT", base_mag, region)
        elif "国债" in title and any(w in title for w in ("发行", "续发", "招标", "拍卖")):
            node = "CN_GOV_BOND_SUPPLY_CALENDAR" if region == "CN" else "US_TREASURY_SUPPLY_AUCTION"
            _register_catalyst(ev_date, title, node, base_mag, region)
        elif "政治局" in title or "中央经济工作" in title:
            _register_catalyst(ev_date, title, "CN_PBOC_YCC_WINDOW_GUIDANCE", 0.70, region)
            _register_catalyst(ev_date, title, "CN_EQUITY_BOND_SEESAW", 0.65, region)
        elif "lpr" in t_low:
            _register_catalyst(ev_date, title, "CN_DEPOSIT_INSURANCE_RATE_REG", 0.55, region)
        elif "临时拨款" in title or "政府停摆" in title:
            _register_catalyst(ev_date, title, "US_TREASURY_SUPPLY_AUCTION", 0.70, region)

    # 2) Dynamic secondary scan of policy_calendar briefs & market_state/multi_asset_channels text
    # for scheduled MOF/CGB auction dates (zero hardcoded calendar dates!)
    aux_texts: list[str] = [
        str(b.get("headline") or "") + " " + str(b.get("summary") or "")
        for b in policy_news(pol_cal, str(market_state.get("as_of_cst") or as_of_date.isoformat()))
        if news_status(b) not in NON_DIRECTIONAL_STATES
    ]
    aux_texts.append(json.dumps(market_state.get("rates_bonds_core") or {}, ensure_ascii=False))
    aux_texts.append(json.dumps(market_state.get("policy_radars") or {}, ensure_ascii=False))
    aux_texts.append(str(mac.get("headline") or "") + " " + str(mac.get("subtitle") or ""))
    for txt in aux_texts:
        for m in re.finditer(
            r"(?:(\d{4})[-/])?(\d{1,2})[-/](\d{1,2})[^，。；;\n]{0,40}?(?:国债[^，。；;\n]{0,18}(?:招标|续发|发行)|财政部[^，。；;\n]{0,30}(?:招标|续发|发行))",
            txt,
        ):
            yr = int(m.group(1)) if m.group(1) else as_of_date.year
            mo, dy = int(m.group(2)), int(m.group(3))
            if mo < as_of_date.month and not m.group(1):
                yr += 1
            try:
                ev_d = date(yr, mo, dy)
            except ValueError:
                continue
            snippet = re.sub(r"\s+", " ", m.group(0)).strip()
            _register_catalyst(ev_d.isoformat(), snippet, "CN_GOV_BOND_SUPPLY_CALENDAR", 0.75, "CN")

    upcoming_catalysts.sort(key=lambda x: (x["days_ahead"], -x["vol_intensity"]))

    saturated_intensities: dict[str, float] = {}
    saturated_vol_only: dict[str, float] = {}
    node_states: dict[str, dict[str, Any]] = {}
    for nid, node in FIXED_INCOME_NODES.items():
        sat = saturate_intensity(raw_intensities[nid], node.saturation_cap)
        sat_vo = saturate_intensity(vol_only_intensities[nid], node.saturation_cap)
        saturated_intensities[nid] = round(sat, 4)
        saturated_vol_only[nid] = round(sat_vo, 4)
        node_states[nid] = {
            "node_id": nid,
            "ring": node.ring,
            "ring_short_zh": RINGS.get(node.ring, {}).get("short_zh", node.ring),
            "name_zh": node.name_zh,
            "raw_intensity": round(raw_intensities[nid], 4),
            "saturated_intensity": round(sat, 4),
            "vol_only_intensity": round(sat_vo, 4),
            "half_life_days": node.half_life_days,
            "saturation_cap": node.saturation_cap,
            "is_stress_node": node.is_stress_node,
        }

    boc_receipt = (nep.get("feeds") or {}).get("fx") or {}
    boc_fx_data = boc_receipt.get("data") or {}
    boc_bid, boc_ask = _safe_float(boc_fx_data.get("bid")), _safe_float(boc_fx_data.get("ask"))

    return {
        "as_of_date": as_of_date.isoformat(),
        "input_cutoff_cst": market_state.get("as_of_cst"),
        "curve_anchor_sources": anchor_sources,
        "edition_id": str(market_state.get("edition_id") or gold_snap.get("edition_id") or ""),
        "gold_locked": gold_locked,
        "node_count": len(FIXED_INCOME_NODES),
        "raw_intensities": {k: round(v, 4) for k, v in raw_intensities.items()},
        "saturated_intensities": saturated_intensities,
        "vol_only_intensities": saturated_vol_only,
        "node_states": node_states,
        "upcoming_catalysts": upcoming_catalysts,
        "signal_log": signal_log,
        "macro_snapshot": {
            "cn_curve_date": cn_curve_date or as_of_date.isoformat(),
            "cn2y_pct": cn2y,
            "cn10y_pct": cn10y,
            "cn30y_pct": cn30y,
            "omo_pct": omo,
            "gc001_pct": gc001,
            "dr001_pct": dr001,
            "dr007_pct": dr007,
            "us2y_pct": us2y,
            "us10y_pct": us10y,
            "us30y_pct": us30y,
            "dfii10_pct": dfii10,
            "t10yie_pct": t10yie,
            "effr_pct": effr,
            "sofr_pct": sofr,
            "move_index": move,
            "hy_oas_bp": hy_oas,
            "ccc_oas_bp": ccc_oas,
            "coreweave_cds_bp": coreweave_cds,
            "srf_usd_b": srf_b,
            "tga_usd_b": tga_b,
            "on_rrp_usd_m": on_rrp_m,
            "us_7y_tail_bp": auc_tail,
            "us_7y_btc": auc_btc,
            "us_7y_indirects_pct": auc_indirect,
            "core_pce_yoy_pct": core_pce_yoy,
            "q3_gdp_pct": q3_gdp,
            "initial_claims_k": claims_k,
            "brent_usd": brent,
            "usdjpy": usdjpy,
            "usdcny": usdcny,
            "boc_fx_bid": boc_bid,
            "boc_fx_ask": boc_ask,
            "boc_fx_spread_bp": round((boc_ask - boc_bid) / ((boc_ask + boc_bid) * 0.5) * 10000.0, 2)
            if boc_bid is not None and boc_ask is not None else None,
            "boc_fx_receipt": {"observed_at": boc_fx_data["stamp"], "received_at": boc_receipt["received_at"],
                               "source": boc_receipt["url"], "source_sha256": boc_receipt["raw_sha256"]}
            if boc_receipt else None,
            "wmp_break_par_pct": None,
            "wmp_weekly_outflow_100m": None,
            "wmp_receipt": None,
            "fed_dec_hike_prob_pct": fed_hike_prob,
            "ecb_dec_hike_prob_pct": ecb_hike_prob,
            "boe_dec_hike_prob_pct": boe_hike_prob,
            "boj_dec_hike_prob_pct": boj_hike_prob,
            "cn_aaa_3y_ou_z": round(cn_aaa_3y_z, 3),
            "cn_aaa_5y_ou_z": round(cn_aaa_5y_z, 3),
            "cn_aaa_3y_5d_chg_bp": round(cn_aaa_3y_5d_chg, 2),
            "avg_credit_etf_disc_pct": round(avg_credit_disc_pct, 3),
            "csi300_1d_pct": csi300_chg,
            "csi1000_1d_pct": csi1000_chg,
            **ch_metrics,
        },
    }


def propagate_fixed_income_impulses(
    raw_or_sat_intensities: dict[str, float],
    *,
    vol_only_intensities: dict[str, float] | None = None,
    horizon_days: int = 20,
    already_saturated: bool = True,
    max_rate_delta_bp: float = 45.0,
    max_spread_delta_bp: float = 60.0,
    max_channel_delta: float = 24.0,
) -> dict[str, Any]:
    """Propagate 14-node causal impulses into rates (bp), credit spreads (bp), 12 channels & L2 vol cone.

    Guarantees:
      - Smooth `tanh` saturation per node and on aggregate outputs.
      - L2 quadrature volatility expansion (`sqrt(sum(v^2))`) incorporating `vol_only=True` catalysts.
      - Exact Fisher identity on US 10Y: `rate_deltas_bp['US10Y'] == DFII10 + T10YIE`.
    """
    h_scale = math.sqrt(max(1.0, float(horizon_days)) / 20.0)
    raw_rates = {k: 0.0 for k in RATE_TARGETS}
    raw_spreads = {k: 0.0 for k in SPREAD_TARGETS}
    raw_channels = {cid: 0.0 for cid in CHANNEL_IDS}
    pos_vol_sq = 0.0
    neg_vol_sum = 0.0
    drivers: list[dict[str, Any]] = []

    for nid, node in FIXED_INCOME_NODES.items():
        val = float(raw_or_sat_intensities.get(nid, 0.0))
        if abs(val) < 1e-6:
            continue
        intensity = val if already_saturated else saturate_intensity(val, node.saturation_cap)
        for rk, beta in node.rates_betas.items():
            raw_rates[rk] += intensity * beta * h_scale
        for sk, beta in node.spread_betas.items():
            raw_spreads[sk] += intensity * beta * h_scale
        for ck, beta in node.channel_betas.items():
            raw_channels[ck] += intensity * beta

        if node.unit_vol_mult < 0 and intensity > 0:
            neg_vol_sum += abs(intensity * node.unit_vol_mult)
            dv_vol = -abs(intensity * node.unit_vol_mult)
        elif node.is_stress_node and intensity < 0:
            comp = 0.25 * abs(intensity * node.unit_vol_mult)
            neg_vol_sum += comp
            dv_vol = -comp
        else:
            dv_vol = abs(intensity * node.unit_vol_mult)
            pos_vol_sq += dv_vol * dv_vol

        drivers.append({
            "node_id": nid,
            "ring": node.ring,
            "name_zh": node.name_zh,
            "intensity": round(intensity, 3),
            "vol_mult_delta": round(dv_vol, 3),
            "vol_only": False,
            "cn10y_bp": round(intensity * node.rates_betas.get("CN10Y", 0.0) * h_scale, 2),
            "us10y_bp": round(intensity * node.rates_betas.get("US10Y", 0.0) * h_scale, 2),
            "dfii10_bp": round(intensity * node.rates_betas.get("DFII10", 0.0) * h_scale, 2),
            "t10yie_bp": round(intensity * node.rates_betas.get("T10YIE", 0.0) * h_scale, 2),
            "cn_aaa_5y_bp": round(intensity * node.spread_betas.get("CN_AAA_5Y", 0.0) * h_scale, 2),
            "us_hy_oas_bp": round(intensity * node.spread_betas.get("US_HY_OAS", 0.0) * h_scale, 2),
        })

    # Upcoming catalysts expand vol cones ONLY (zero directional rate/spread/channel shift)
    for nid, raw_vo in (vol_only_intensities or {}).items():
        node = FIXED_INCOME_NODES.get(nid)
        if not node or abs(raw_vo) < 1e-6:
            continue
        sat_vo = abs(raw_vo) if already_saturated else saturate_intensity(abs(raw_vo), node.saturation_cap)
        dv_vol = sat_vo * abs(node.unit_vol_mult)
        pos_vol_sq += dv_vol * dv_vol
        drivers.append({
            "node_id": nid,
            "ring": node.ring,
            "name_zh": f"{node.name_zh}（前瞻催化波动）",
            "intensity": round(sat_vo, 3),
            "vol_mult_delta": round(dv_vol, 3),
            "vol_only": True,
            "cn10y_bp": 0.0,
            "us10y_bp": 0.0,
            "dfii10_bp": 0.0,
            "t10yie_bp": 0.0,
            "cn_aaa_5y_bp": 0.0,
            "us_hy_oas_bp": 0.0,
        })

    # Saturate aggregates while strictly preserving US10Y == DFII10 + T10YIE
    rate_deltas_bp: dict[str, float] = {}
    for rk in RATE_TARGETS:
        if rk == "US10Y":
            continue
        cap = max_rate_delta_bp * (0.65 if rk in ("DFII10", "T10YIE") else 1.0)
        rate_deltas_bp[rk] = round(saturate_intensity(raw_rates[rk], cap), 2)
    rate_deltas_bp["US10Y"] = round(rate_deltas_bp["DFII10"] + rate_deltas_bp["T10YIE"], 2)

    spread_deltas_bp = {
        sk: round(saturate_intensity(raw_spreads[sk], max_spread_delta_bp), 2)
        for sk in SPREAD_TARGETS
    }
    channel_deltas = {
        cid: round(saturate_intensity(raw_channels[cid], max_channel_delta), 2)
        for cid in CHANNEL_IDS
    }

    net_vol_delta = math.sqrt(pos_vol_sq) - min(0.18, neg_vol_sum)
    vol_multiplier = round(max(0.85, min(1.85, 1.0 + net_vol_delta)), 3)

    drivers.sort(
        key=lambda d: (
            abs(d["cn10y_bp"])
            + abs(d["us10y_bp"])
            + abs(d["cn_aaa_5y_bp"])
            + abs(d["us_hy_oas_bp"]) * 0.4
            + abs(d["vol_mult_delta"]) * 12.0
        ),
        reverse=True,
    )

    return {
        "horizon_days": horizon_days,
        "rate_deltas_bp": rate_deltas_bp,
        "spread_deltas_bp": spread_deltas_bp,
        "channel_deltas": channel_deltas,
        "vol_multiplier": vol_multiplier,
        "l2_pos_vol_delta": round(math.sqrt(pos_vol_sq), 4),
        "top_drivers": drivers[:10],
        "driver_count": len(drivers),
        "role_tiers": dict(CHANNEL_ROLE_TIERS),
    }

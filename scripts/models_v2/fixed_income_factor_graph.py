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
from datetime import date, time
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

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

from .commodity_state_engine import reconciled_gold_rate_spread
from .factor_graph import RINGS, saturate_intensity
from .non_equity_calendar import snapshot_observation_day, upcoming_events
from .non_equity_macro_evidence import dated_macro_anchors, treasury_snapshot_observation
from .non_equity_v2 import fit_ou_credit_spread


def time_decay(age_days: float, half_life_days: float, *, pre_event_window_days: float = 21.0) -> float:
    """Strictly causal exponential half-life decay weight in (0, 1]; pre-event ramp for upcoming catalysts.

    Matches the canonical `time_decay(age_days, half_life_days)` interface across all 6 factor graphs:
      - `age_days >= 0` (realized observation/event): `0.5 ** (age_days / half_life_days)`
      - `age_days < 0` (scheduled upcoming catalyst within `pre_event_window_days`): smooth pre-event ramp
      - Non-finite inputs fail closed to `0.0`; `half_life_days <= 0` returns `1.0` for realized ages.
    """
    if (
        isinstance(age_days, bool)
        or isinstance(half_life_days, bool)
        or not math.isfinite(float(age_days))
        or not math.isfinite(float(half_life_days))
    ):
        return 0.0
    age = float(age_days)
    hl = float(half_life_days)
    if age >= 0.0:
        if hl <= 0.0:
            return 1.0
        exponent = age / hl
        return 0.0 if exponent > 1000.0 else math.pow(0.5, exponent)
    days_until = -age
    win = max(1.0, float(pre_event_window_days))
    if days_until > win:
        return 0.0
    scale = max(4.5, win / 3.0)
    return 0.65 * math.exp(-days_until / scale)


def apply_node_time_decay(
    intensities: dict[str, float],
    node_ages_days: dict[str, float] | None,
) -> dict[str, float]:
    """Apply per-node strictly causal `time_decay(age_days, node.half_life_days)` to raw node intensities."""
    if not node_ages_days:
        return {k: float(v) for k, v in intensities.items()}
    out: dict[str, float] = {}
    for nid, val in intensities.items():
        node = FIXED_INCOME_NODES.get(nid)
        age = node_ages_days.get(nid)
        if node is not None and age is not None:
            out[nid] = float(val) * time_decay(float(age), node.half_life_days)
        else:
            out[nid] = float(val)
    return out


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
    if received is None or not isinstance(digest, str) or not re.fullmatch(r"(?!0{64})[a-f0-9]{64}", digest):
        return False
    try:
        if symbol == "fx":
            return nep_source.verified_bank_quote(receipt, captured) is not None
        else:
            raw = receipt.get("text")
            if receipt.get("url") != f"https://qt.gtimg.cn/q={symbol}" or not isinstance(raw, str):
                return False
            if sha256(raw.encode("gb18030")).hexdigest() != digest:
                return False
            _, _, observed = nep_source.read_quote(symbol, raw)
    except (TypeError, ValueError, IndexError, StopIteration):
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
    gold_time = gold_snapshot_time(gold_snap, edition=market_state.get("edition_id"), cutoff=cutoff_cst)
    if gold_time is None:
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
        values = rate_series.get(series) or {}
        source_text = treasury_snapshot_observation(gold_snap, field, gold_time, archive_day=max(values, default=None))
        if source_text is not None:
            anchor_sources[series] = {"basis": "snapshot_anchor", "field": f"黄金状态 {field}",
                                      "snapshot_observation": source_text}
            return source_text["yield_pct"]
        archive = _latest_val(values)
        if archive is not None:
            anchor_sources[series] = {"basis": "archive"}
            return float(archive)
        anchor_sources[series] = {"basis": "assumption"}
        return float(default)

    us2y = us_anchor("us_2Y", "us2y_treasury_official_pct", 4.69)
    us10y = us_anchor("us_10Y", "us10y_pct", 4.94)
    us30y = us_anchor("us_30Y", "us30y_pct", 5.33)
    dfii10 = us_anchor("tips_10Y", "dfii10_live_pct", 2.79)
    macro_anchors = dated_macro_anchors(gold_snap, cutoff_cst)
    observed_t10yie = macro_anchors.get("t10yie_fred_pct", {}).get("value")
    t10yie = observed_t10yie if observed_t10yie is not None else round(us10y - dfii10, 4)
    effr = float(_first_not_none(_safe_float(gold_snap.get("effr_pct")), _latest_val(rate_series.get("effr")), 3.88))
    sofr = float(_first_not_none(_safe_float(gold_snap.get("sofr_pct")), _latest_val(rate_series.get("sofr")), 3.98))
    hy_oas = macro_anchors.get("hy_oas_bp", {}).get("value")
    ccc_oas = macro_anchors.get("ccc_oas_bp", {}).get("value")
    tga_day = snapshot_observation_day(gold_snap, "tga_observation_date", as_of_date)
    rrp_day = snapshot_observation_day(gold_snap, "on_rrp_observation_date", as_of_date)
    auction_day = snapshot_observation_day(gold_snap, "us_7y_auction_observation_date", as_of_date)
    tga_b = _safe_float(gold_snap.get("tga_usd_b")) if tga_day else None
    on_rrp_m = _safe_float(gold_snap.get("on_rrp_usd_m")) if rrp_day else None
    auc_tail = _safe_float(gold_snap.get("us_7y_auction_tail_bp")) if auction_day else None
    auc_btc = _safe_float(gold_snap.get("us_7y_auction_btc")) if auction_day else None
    auc_indirect = _safe_float(gold_snap.get("us_7y_auction_indirects_pct")) if auction_day else None
    core_pce_yoy = macro_anchors.get("us_core_pce_oct_yoy_pct", {}).get("value")
    q3_gdp = macro_anchors.get("us_q3_gdp_2nd_pct", {}).get("value")
    claims_k = macro_anchors.get("us_initial_claims_k", {}).get("value")
    jpy_ref_day = snapshot_observation_day(gold_snap, "usd_jpy_reference_date", as_of_date)
    jpy_ref_source = gold_snap.get("usd_jpy_reference_source")
    usdjpy = None
    if (jpy_ref_day and isinstance(jpy_ref_source, str)
            and jpy_ref_source.startswith("https://data-api.ecb.europa.eu/")):
        ref_url = urlsplit(jpy_ref_source)
        query = parse_qs(ref_url.query, keep_blank_values=True)
        if (ref_url.path == "/service/data/EXR/D.USD+JPY.EUR.SP00.A"
                and query.get("startPeriod") == query.get("endPeriod") == [jpy_ref_day.isoformat()]):
            reference_value = _safe_float(gold_snap.get("usd_jpy"))
            if reference_value is not None and reference_value > 0:
                usdjpy = reference_value
    usdcny = _first_not_none(_safe_float(gold_snap.get("usd_cny_1630")), _latest_val(rate_series.get("onshore_close")))
    gold_locked = not gold_buy_authorized(
        gold_snap, root=root, edition=market_state.get("edition_id"), cutoff=cutoff_cst,
    )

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
    spread_2y_ff_bp = reconciled_gold_rate_spread(gold_snap)
    pair_day = gold_snap.get("effr_observation_date") if spread_2y_ff_bp is not None else None
    pair_basis = "edition_snapshot" if spread_2y_ff_bp is not None else None
    if spread_2y_ff_bp is None:
        treasury = rate_series.get("us_2Y") or {}
        effective_funds = rate_series.get("effr") or {}
        pair_day = max(treasury.keys() & effective_funds.keys(), default=None)
        if pair_day:
            spread_2y_ff_bp = (treasury[pair_day] - effective_funds[pair_day]) * 100.0
            pair_basis = "sealed_rate_series"
    spread_signal = max(-1.0, min(1.0, (spread_2y_ff_bp - 20.0) / 75.0)) if spread_2y_ff_bp is not None else 0.0
    paired_spread_note = f"{pair_day} {spread_2y_ff_bp:+.0f}bp" if spread_2y_ff_bp is not None else "同日值待核"
    inflation_signal = max(0.0, (core_pce_yoy - 2.5) / 1.8) if core_pce_yoy is not None else 0.0
    fed_i = (spread_signal + inflation_signal) * 0.55
    pce_note = f"核心PCE {core_pce_yoy:.1f}%" if core_pce_yoy is not None else "核心PCE原始时点待核"
    _add_signal(
        "US_FED_SEP_POLICY_PATH",
        max(-1.5, min(1.8, fed_i)),
        "non_equity_rates+gold/data_snapshot.json" if pair_basis == "sealed_rate_series" else "gold/data_snapshot.json",
        f"2Y-EFFR={paired_spread_note}，{pce_note}；议息概率缺可核盘口",
    )

    # 8. US_TREASURY_SUPPLY_AUCTION
    supply_i = 0.0
    supply_evidence = []
    if auc_tail is not None and auc_tail > 0.0:
        supply_i += min(0.7, auc_tail / 1.5)
        supply_evidence.append(f"{auction_day} 7年美债拍卖尾部 {auc_tail:+.1f} 个基点")
    if auc_btc is not None and auc_btc < 2.55:
        supply_i += min(0.5, (2.55 - auc_btc) * 2.0)
        supply_evidence.append(f"{auction_day} 认购倍数 {auc_btc:.2f}")
    if auc_indirect is not None and auc_indirect < 65.0:
        supply_i += min(0.4, (65.0 - auc_indirect) / 18.0)
        supply_evidence.append(f"{auction_day} 间接认购 {auc_indirect:.1f}%")
    if tga_b is not None and on_rrp_m is not None and tga_day == rrp_day and tga_b > 800 and on_rrp_m < 5000:
        supply_i += 0.35
        supply_evidence.append(f"{tga_day} 财政部一般账户 {tga_b:.1f} 十亿美元，隔夜逆回购 {on_rrp_m:.0f} 百万美元")
    _add_signal(
        "US_TREASURY_SUPPLY_AUCTION",
        min(1.6, supply_i),
        "gold/data_snapshot.json",
        "；".join(supply_evidence),
    )

    # 9. US_BREAKEVEN_INFLATION_IMPULSE
    be_i = 0.0
    if core_pce_yoy is not None and core_pce_yoy > 2.6:
        be_i += min(0.6, (core_pce_yoy - 2.6) / 1.4)
    be_note = "10年盈亏平衡通胀原始观察待核"
    if observed_t10yie is not None:
        be_day = macro_anchors["t10yie_fred_pct"]["observation_date"]
        be_note = f"{be_day} 10年盈亏平衡通胀 {observed_t10yie:.2f}%"
        be_i += min(0.5, max(0.0, (observed_t10yie - 2.10) / 0.30))
    _add_signal(
        "US_BREAKEVEN_INFLATION_IMPULSE",
        min(1.5, be_i),
        "gold/data_snapshot.json",
        f"{be_note}；{pce_note}",
    )

    # 10. US_MOVE_CONVEXITY_STRESS
    if ccc_oas is not None and ccc_oas > 1100.0:
        _add_signal(
            "US_MOVE_CONVEXITY_STRESS", 0.35, macro_anchors["ccc_oas_bp"]["source_url"],
            f"CCC级信用利差 {ccc_oas:.0f} 个基点；利率波动指数与个别发行人 CDS 待核",
        )

    # 11. GLOBAL_FOREIGN_TIC_BOJ_REPAT
    # The ECB reference exchange rate provides context, but does not establish Treasury sales or hedge flows.

    # No date-bound rate or rule receipt is available for a current deposit/insurance impulse.

    # Issuer-specific notices do not establish market-wide convertible or REIT stress.
    # The channel copy has no dated receipt for market median price or REIT turnover.

    # Scheduled announcements change interval width while their results are pending.
    upcoming_catalysts: list[dict[str, Any]] = []
    seen_cat_keys: set[tuple] = set()
    vol_only_5d_raw: dict[str, float] = dict(vol_only_intensities)

    def _register_catalyst(event: dict, node_id: str, vol_mag: float) -> None:
        parsed_d = date.fromisoformat(event["date_cst"])
        days_ahead = (parsed_d - as_of_date).days
        title = str(event.get("title") or "")
        clock = event.get("time_cst")
        dedup_key = (parsed_d, clock, node_id, title)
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
        if 0 <= days_ahead <= 7:
            vol_only_5d_raw[node_id] = vol_only_5d_raw.get(node_id, 0.0) + eff_vol
        upcoming_catalysts.append({
            "event_id": event.get("event_id"),
            "date_cst": parsed_d.isoformat(),
            "days_ahead": days_ahead,
            "region": event.get("region"),
            "node_id": node_id,
            "title": title,
            "scheduled_time_cst": clock,
            "source_url": event.get("source_url"),
            "vol_only": True,
            "vol_intensity": eff_vol,
            "time_decay_weight": round(
                time_decay(-float(days_ahead), FIXED_INCOME_NODES[node_id].half_life_days), 4
            ) if node_id in FIXED_INCOME_NODES else 1.0,
        })

    for ev in upcoming_events(pol_cal, cutoff_cst or as_of_date.isoformat(), horizon_days=21, evidence_root=root):
        title = str(ev.get("title") or "")
        region = str(ev.get("region") or "")
        tier = str(ev.get("impact_tier") or "P1")
        base_mag = 0.85 if tier == "P0" else 0.55
        t_low = title.lower()
        if region == "US" and ("bcred" in t_low or "黑石" in title or "私募信贷" in title):
            _register_catalyst(ev, "US_MOVE_CONVEXITY_STRESS", 0.75)
        elif region == "US" and ("fomc" in t_low or "美联储" in title or "点阵图" in title):
            _register_catalyst(ev, "US_FED_SEP_POLICY_PATH", 0.95)
        elif region == "US" and ("cpi" in t_low or "消费者物价" in title or "核心 pce" in t_low):
            _register_catalyst(ev, "US_BREAKEVEN_INFLATION_IMPULSE", 0.85)
            _register_catalyst(ev, "US_FED_SEP_POLICY_PATH", 0.65)
        elif region == "US" and ("非农" in title or "nfp" in t_low or "失业救济" in title):
            _register_catalyst(ev, "US_FED_SEP_POLICY_PATH", 0.85)
        elif "欧洲央行" in title or "英国央行" in title or "日本银行" in title:
            _register_catalyst(ev, "GLOBAL_FOREIGN_TIC_BOJ_REPAT", base_mag)
        elif "国债" in title and any(w in title for w in ("发行", "续发", "招标", "拍卖")):
            if region == "CN":
                _register_catalyst(ev, "CN_GOV_BOND_SUPPLY_CALENDAR", base_mag)
            elif region == "US":
                _register_catalyst(ev, "US_TREASURY_SUPPLY_AUCTION", base_mag)
        elif region == "CN" and ("政治局" in title or "中央经济工作" in title):
            _register_catalyst(ev, "CN_PBOC_YCC_WINDOW_GUIDANCE", 0.70)
            _register_catalyst(ev, "CN_EQUITY_BOND_SEESAW", 0.65)
        elif region == "CN" and "lpr" in t_low:
            _register_catalyst(ev, "CN_DEPOSIT_INSURANCE_RATE_REG", 0.55)
        elif region == "US" and ("临时拨款" in title or "政府停摆" in title):
            _register_catalyst(ev, "US_MOVE_CONVEXITY_STRESS", 0.70)

    upcoming_catalysts.sort(key=lambda x: (x["days_ahead"], -x["vol_intensity"]))

    saturated_intensities: dict[str, float] = {}
    saturated_vol_only: dict[str, float] = {}
    saturated_vol_only_5d: dict[str, float] = {}
    node_states: dict[str, dict[str, Any]] = {}
    for nid, node in FIXED_INCOME_NODES.items():
        sat = saturate_intensity(raw_intensities[nid], node.saturation_cap)
        sat_vo = saturate_intensity(vol_only_intensities[nid], node.saturation_cap)
        sat_vo_5d = saturate_intensity(vol_only_5d_raw.get(nid, 0.0), node.saturation_cap)
        saturated_intensities[nid] = round(sat, 4)
        saturated_vol_only[nid] = round(sat_vo, 4)
        saturated_vol_only_5d[nid] = round(sat_vo_5d, 4)
        node_states[nid] = {
            "node_id": nid,
            "ring": node.ring,
            "ring_short_zh": RINGS.get(node.ring, {}).get("short_zh", node.ring),
            "name_zh": node.name_zh,
            "raw_intensity": round(raw_intensities[nid], 4),
            "saturated_intensity": round(sat, 4),
            "vol_only_intensity": round(sat_vo, 4),
            "vol_only_intensity_5d": round(sat_vo_5d, 4),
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
        "vol_only_intensities_5d": saturated_vol_only_5d,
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
            "move_index": None,
            "hy_oas_bp": hy_oas,
            "ccc_oas_bp": ccc_oas,
            "coreweave_cds_bp": None,
            "srf_usd_b": None,
            "spread_2y_ff_bp": spread_2y_ff_bp,
            "spread_2y_ff_observation_date": pair_day,
            "spread_2y_ff_basis": pair_basis,
            "tga_usd_b": tga_b,
            "tga_observation_date": tga_day.isoformat() if tga_b is not None else None,
            "on_rrp_usd_m": on_rrp_m,
            "on_rrp_observation_date": rrp_day.isoformat() if on_rrp_m is not None else None,
            "us_7y_tail_bp": auc_tail,
            "us_7y_btc": auc_btc,
            "us_7y_indirects_pct": auc_indirect,
            "us_7y_auction_observation_date": auction_day.isoformat() if auction_day else None,
            "core_pce_yoy_pct": core_pce_yoy,
            "q3_gdp_pct": q3_gdp,
            "initial_claims_k": claims_k,
            "brent_usd": None,
            "macro_input_evidence": macro_anchors,
            "usdjpy": usdjpy,
            "usdjpy_reference_date": jpy_ref_day.isoformat() if usdjpy is not None else None,
            "usdjpy_reference_source": jpy_ref_source if usdjpy is not None else None,
            "usdcny": usdcny,
            "boc_fx_bid": boc_bid,
            "boc_fx_ask": boc_ask,
            "boc_fx_spread_bp": round((boc_ask - boc_bid) / ((boc_ask + boc_bid) * 0.5) * 10000.0, 2)
            if boc_bid is not None and boc_ask is not None else None,
            "boc_fx_receipt": {"observed_at": boc_fx_data["stamp"], "received_at": boc_receipt["received_at"],
                               "source": boc_receipt["url"], "source_sha256": boc_receipt["raw_sha256"],
                               "basis": "bank_remittance_quote_from_original_html"}
            if boc_receipt else None,
            "wmp_break_par_pct": None,
            "wmp_weekly_outflow_100m": None,
            "wmp_receipt": None,
            "fed_dec_hike_prob_pct": None,
            "ecb_dec_hike_prob_pct": None,
            "boe_dec_hike_prob_pct": None,
            "boj_dec_hike_prob_pct": None,
            "cn_aaa_3y_ou_z": round(cn_aaa_3y_z, 3),
            "cn_aaa_5y_ou_z": round(cn_aaa_5y_z, 3),
            "cn_aaa_3y_5d_chg_bp": round(cn_aaa_3y_5d_chg, 2),
            "avg_credit_etf_disc_pct": round(avg_credit_disc_pct, 3),
            "csi300_1d_pct": csi300_chg,
            "csi1000_1d_pct": csi1000_chg,
            "cb_median_price": None,
            "reit_daily_turnover_pct": None,
            "reit_daily_vol_100m": None,
            "channel_market_statistics": {
                "basis": "missing",
                "catalogue_edition_id": mac.get("edition_id"),
            },
        },
    }


def propagate_fixed_income_impulses(
    raw_or_sat_intensities: dict[str, float],
    *,
    vol_only_intensities: dict[str, float] | None = None,
    node_ages_days: dict[str, float] | None = None,
    horizon_days: int = 20,
    already_saturated: bool = True,
    max_rate_delta_bp: float = 45.0,
    max_spread_delta_bp: float = 60.0,
    max_channel_delta: float = 24.0,
) -> dict[str, Any]:
    """Propagate 14-node causal impulses into rates (bp), credit spreads (bp), 12 channels & L2 vol cone.

    Guarantees:
      - Optional per-node strictly causal `time_decay(age_days, node.half_life_days)` via `node_ages_days`.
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
        if node_ages_days and nid in node_ages_days:
            val *= time_decay(float(node_ages_days[nid]), node.half_life_days)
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

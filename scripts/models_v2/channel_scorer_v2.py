"""Dynamic 12-Channel Mainland Personal Investment Scorer v2 (pure Python stdlib).

Consumes `fixed_income_valuation.evaluate_fixed_income_panoramic()`, `etf_universe.json`,
`edition_inventory`, `non_equity_commodities`, and `gold/data_snapshot.json` strictly read-only
to produce auditable 0-100 attractiveness scores, traffic-light lamps (`green/blue/amber/red`),
top-3 causal factor drivers, live actuarial metrics, and hard compliance locks across ALL 12
MECE `CHANNEL_IDS`.

Use the same cutoff for evidence and scoring. Distinguish scenarios from executable quotes
and leave recommendations empty where material contract or trading evidence is missing.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
import re
from typing import Any

if __package__ and "." in __package__:
    from .. import non_equity_products
    from ..gir_core.observations import _timestamp
    from ..providers.eia_fallback import load_commodity_archive
    from ..gir_core.private_channels import (
        PRODUCT_EVIDENCE_REQUIREMENTS, TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state,
    )
    from ..gir_core.taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS, ROLE_TIER_SPECS
else:  # pragma: no cover - script-dir top-level import
    import non_equity_products
    from gir_core.observations import _timestamp
    from providers.eia_fallback import load_commodity_archive
    from gir_core.private_channels import (
        PRODUCT_EVIDENCE_REQUIREMENTS, TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state,
    )
    from gir_core.taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS, ROLE_TIER_SPECS

from .commodity_state_engine import commodity_etf_quote
from .deposit_insurance import CONTRACT_FIELDS, MANDATE_FIELDS, compare_deposit_accounts
from .etf_inventory_helper import fund_execution_evidence, fund_execution_status, load_enriched_etf_inventory, validated_premium_observation
from .fixed_income_factor_graph import FIXED_INCOME_NODES, _safe_float
from .fixed_income_valuation import evaluate_fixed_income_panoramic
from .non_equity_v2 import (
    CSRC_2026_SALES_FEE_CAPS,
    cip_hedged_spread,
    fund_ac_breakeven_days,
    mortgage_prepay_hurdle,
    pension_eet_benefit,
    score_commodity_factors,
    solve_irr,
)


STATIC_GOLD_BLOCKED_CODES: frozenset[str] = frozenset({
    # Gold-bearing onshore FOFs / FI+ / OTC feeders
    "023226", "014617", "015377", "000216",
    # Onshore Gold & Shanghai Gold & Gold-Miner ETFs
    "518880", "159934", "518800", "518850", "159937",
    "518660", "518680", "159830", "159831", "518600", "159834",
    "517520", "159562",
    # HK & Offshore Gold / Gold-Miner ETFs & ETCs & Tokenized Gold
    "02840", "03081", "IGLN",
    "GLD", "IAU", "IAUM", "GLDM", "BAR", "AAAU", "GDX", "GDXJ", "SGOL", "PHYS",
    "XAUT", "PAXG",
})

# Negation / non-gold idioms stripped BEFORE keyword scanning (C1 fix)
_NON_GOLD_IDIOM_RE = re.compile(
    r"物理零黄金|不含黄金|零黄金|无黄金|非黄金|零金|黄金日|黄金红灯|黄金锁"
)
_GOLD_PRODUCT_RE = re.compile(
    r"上海金|spdr金|金股|金价|挂钩.{0,8}au\d{4}|挂钩.{0,8}金|au\s*\(\s*t\+d\s*\)|黄金|金条|金矿|积存金|\bgold\b|\bxau\b|\bau99",
    re.IGNORECASE,
)

DEFAULT_USER_PROFILE: dict[str, Any] = {
    "marginal_tax_pct": 20.0,
    "annual_taxable_income_rmb": None,
    "years_to_retire": 20,
    "horizon_years": 10.0,
    "is_qualified_investor": False,
    "has_existing_usd": False,
    "has_mortgage": False,
    "mortgage_rate_pct": None,
    "fund_hold_days": 180,
    "single_bank_deposit_rmb": 300000.0,
}

DEPOSIT_ACCOUNT_FIELDS = frozenset({
    "accounts", "account_id", "depositor_id", "institution_id", "balance_date", "all_insured_cny_accounts_reported",
    "institution_name", "deposit_contract", "no_insured_foreign_deposits", "currency",
    "eligible_domestic_personal_deposit", "principal_rmb", "interest_rmb",
}) | CONTRACT_FIELDS | MANDATE_FIELDS

ACCOUNT_PROFILE_MAXIMUM = {
    "marginal_tax_pct": 45,
    "annual_taxable_income_rmb": 10**12,
    "mortgage_rate_pct": 100,
    "years_to_retire": 130,
    "horizon_years": 130,
    "fund_hold_days": 130 * 366,
    "single_bank_deposit_rmb": 10**12,
}

CHANNEL_NAMES_ZH: dict[str, str] = {
    "reverse_repo": "活钱与现金管理",
    "large_cds": "人民币银行存款全家桶",
    "fx_deposits_wm": "境内个人外币存款与外币理财",
    "bonds": "债券与债券交易型基金",
    "funds_wm": "公募基金、银行理财与基金投顾",
    "savings_insurance": "储蓄型商业保险",
    "tax_advantaged_accounts": "个人养老金与个人税优账户",
    "qdii_mrf": "QDII 跨境基金（场内溢价·直销与支付宝限购）、香港互认与理财通",
    "convertible_bonds": "可转债（交易型基金、排雷与打新）",
    "c_reits": "公募不动产信托基金与住宅租金对比",
    "commodity_etfs": "非黄金大宗商品与白银铂钯渠道",
    "private_funds_trust": "合规私募与标品信托（合格投资者）",
}


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(val)))


def _score_to_lamp(score: float, *, hard_locked: bool = False) -> str:
    if hard_locked or score < 35.0:
        return "red"
    if score >= 68.0:
        return "green"
    if score >= 52.0:
        return "blue"
    return "amber"


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_gold_blocked_codes(repo_root: Path | None = None) -> frozenset[str]:
    """Dynamically union all `gold_locked`/`asset_class=='gold'` codes from `etf_universe.json` (C1 fix)."""
    codes = set(STATIC_GOLD_BLOCKED_CODES)
    if repo_root is not None:
        uni = _load_json(Path(repo_root) / "equity" / "state" / "etf_universe.json")
        for item in uni.get("etfs") or []:
            if not isinstance(item, dict):
                continue
            if bool(item.get("gold_locked")) or str(item.get("asset_class") or "").lower() == "gold":
                c = str(item.get("code") or "").strip().upper()
                if c:
                    codes.add(c)
    return frozenset(codes)


def _is_gold_product(
    item: dict[str, Any] | str,
    blocked_codes: frozenset[str] = STATIC_GOLD_BLOCKED_CODES,
) -> bool:
    """Detect gold-bearing products accurately with negation stripping and explicit-field scanning (C1 fix)."""
    if isinstance(item, str):
        raw = item.strip()
        if raw.upper() in blocked_codes:
            return True
        cleaned = _NON_GOLD_IDIOM_RE.sub("", raw)
        return bool(_GOLD_PRODUCT_RE.search(cleaned))

    code = str(item.get("code") or "").strip().upper()
    if code in blocked_codes or bool(item.get("gold_bearing")) or bool(item.get("gold_locked")):
        return True
    # Also check slash-delimited multi-code entries (e.g., "02840/03081")
    for sub in re.split(r"[/,\s]+", code):
        if sub and sub in blocked_codes:
            return True
    # Scan ONLY code, name, and explicit underlying (NEVER advisory `note`!)
    scan_text = " ".join(
        str(item.get(k) or "") for k in ("code", "name", "underlying")
    )
    cleaned = _NON_GOLD_IDIOM_RE.sub("", scan_text)
    return bool(_GOLD_PRODUCT_RE.search(cleaned))


def _filter_gold_products(
    products: list[dict[str, Any]],
    *,
    gold_locked: bool,
    blocked_codes: frozenset[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Enforce physical zero-gold filter whenever gold_locked == True."""
    if not gold_locked:
        return products, []
    allowed: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for p in products:
        if _is_gold_product(p, blocked_codes=blocked_codes):
            blocked.append({**p, "blocked_reason": "黄金处于红灯停阶段，遵循物理零黄金纪律暂不新配"})
        else:
            allowed.append(p)
    return allowed, blocked


def _top_3_causal_drivers(
    channel_id: str,
    node_states: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for nid, node in FIXED_INCOME_NODES.items():
        beta = float(node.channel_betas.get(channel_id, 0.0))
        if abs(beta) < 1e-6:
            continue
        st = node_states.get(nid) or {}
        sat_i = float(st.get("saturated_intensity", 0.0))
        contrib = round(sat_i * beta, 2)
        if not contrib:
            continue
        rows.append({
            "node_id": nid,
            "name_zh": node.name_zh,
            "intensity": round(sat_i, 3),
            "channel_beta": round(beta, 2),
            "score_contribution": contrib,
            "direction": "positive" if contrib > 0 else "negative",
        })
    rows.sort(key=lambda r: abs(r["score_contribution"]), reverse=True)
    return rows[:3]


def _evaluate_live_commodities_from_state(repo_root: Path, as_of: date, cutoff: str | None) -> dict[str, Any]:
    """Use only cutoff-eligible exchange settlements and separately identified proxy series."""
    if not cutoff:
        return {}
    try:
        archive = load_commodity_archive(repo_root, max_date=as_of.isoformat(), cutoff=cutoff)
    except (OSError, KeyError, TypeError, ValueError):
        return {}

    curves = archive["shfe_curves"]["latest"]
    stocks = archive["shfe_warehouses"]
    result = {}
    for symbol, label, cot_id in (
        ("cu", "沪铜", "cot_085692"), ("sc", "上海原油", None),
        ("al", "沪铝", None), ("ag", "沪银", "cot_084691"),
    ):
        curve = curves.get(symbol)
        if curve is None:
            continue
        core_symbol = f"cmd_{symbol.upper()}0"
        series = archive["daily"].get(core_symbol) or {}
        completed_prices = [(bar_day, price) for bar_day, value, *_ in series.get("pairs", [])
                            if bar_day <= curve["date"] and (price := _safe_float(value)) is not None and price > 0]
        prices = [price for _, price in completed_prices]
        daily_cot = archive["cot"].get(cot_id) or {}
        weekly_net = [row[1] for row in daily_cot.get("history", [])]
        cot_window = weekly_net[-156:] if len(weekly_net) >= 156 else []
        warehouse = (stocks["latest"].get(symbol) or {})
        comparable_years = {}
        if warehouse:
            week = date.fromisoformat(warehouse["date"]).isocalendar()
            for day, amount, *_ in stocks["history"].get(symbol, []):
                historical = date.fromisoformat(day).isocalendar()
                if historical.week == week.week and week.year - 5 <= historical.year < week.year:
                    comparable_years[historical.year] = amount
        factors = score_commodity_factors(
            front_price=curve["front_settle"], deferred_price=curve["deferred_settle"], months_apart=curve["months_apart"],
            price_series=prices, inventory_current=warehouse.get("quantity"),
            inventory_same_week_5y=list(comparable_years.values()) if len(comparable_years) == 5 else None,
            cot_net_current=cot_window[-1] if cot_window else None, cot_156w_history=cot_window,
        )
        result[symbol] = {
            "symbol": symbol, "label_zh": label, "observed_on": curve["date"],
            "archive_sha256": archive["archive_sha256"], "archive_received_at": archive["captured_at"],
            "front_contract": curve["front_contract"], "front_open_interest": curve["front_oi"],
            "deferred_contract": curve["deferred_contract"], "deferred_open_interest": curve["deferred_oi"],
            "months_apart": curve["months_apart"],
            "momentum_input": {"basis": "continuous_futures_proxy", "series": core_symbol,
                               "observations": len(prices), "observed_on": completed_prices[-1][0],
                               "source": series.get("url"), "received_at": series.get("received_at")}
            if prices else None,
            "inventory_same_week_prior_years": sorted(comparable_years),
            "cot_proxy_input": {"series": cot_id, "weeks_available": len(weekly_net), "used": bool(cot_window)} if cot_id else None,
            **factors,
        }
    return result


# ---------------------------------------------------------------------------
# Main 12-Channel Scoring Engine
# ---------------------------------------------------------------------------

def _deposit_rate_inputs(root: Path, as_of: date, edition: str) -> dict[str, dict[str, Any]]:
    """Keep dated issuer disclosures, edition catalogue references and scenarios distinct."""
    folder = root / "equity/state"
    result = {}
    catalogue_path = folder / "multi_asset_channels.json"
    catalogue = json.loads(catalogue_path.read_text(encoding="utf-8")) if catalogue_path.exists() else {}
    catalogue_date = str(catalogue.get("as_of_date") or "")
    products = {p.get("code"): p for c in catalogue.get("channels", []) for p in c.get("products", [])}
    for key, code, term, assumption in (
        ("cd_3y_top_pct", "股份城商大额", 3, 1.95),
        ("cd_5y_big5_pct", "国有大额存单", 5, 1.60),
        ("usd_retail_dep_pct", "外资法人行", 1, 3.60),
    ):
        product = products.get(code) or {}
        metric = str(product.get("metric") or "").split("·", 1)[0].strip()
        term_label = f"{term}年期"
        match = re.fullmatch(r"(?:约\s*)?(\d+(?:\.\d+)?)%\s*(?:[–—~-]\s*(\d+(?:\.\d+)?)%)?", metric)
        if (catalogue.get("edition_id") == edition and catalogue_date == as_of.isoformat()
                and term_label in str(product.get("name") or "") and match):
            value = float(match[1] if key == "usd_retail_dep_pct" else match[2] or match[1])
            result[key] = {"value": value, "kind": "catalogue_reference", "as_of": catalogue_date,
                           "source": f"equity/state/multi_asset_channels.json#{code}", "quote": metric,
                           "term_years": term, "executable": False}
        else:
            result[key] = {"value": assumption, "kind": "assumption", "source": None, "as_of": None,
                           "term_years": term, "executable": False}
    disclosures_path = folder / "non_equity_products/disclosures.json"
    disclosures = json.loads(disclosures_path.read_text(encoding="utf-8")) if disclosures_path.exists() else {}
    usd = disclosures.get("usd") or {}
    rate = _safe_float((usd.get("facts") or {}).get("usd_one_year_pct"))
    dated = bool(usd.get("url") and usd.get("date") and usd["date"] <= as_of.isoformat())
    result["usd_boc_posted_pct"] = (
        {"value": rate, "kind": "issuer_disclosure", "source": usd["url"], "as_of": usd["date"],
         "term_years": 1, "executable": False}
        if rate is not None and dated else
        {"value": None, "kind": "missing", "source": None, "as_of": None}
    )
    return result


def _classify_exchange_fund_candidate(
    *,
    code: str,
    name: str,
    premium_pct: float | None,
    secondary_trading: dict[str, Any] | None,
    ok_status: str,
    high_premium_lamp: str,
    score: float | None = None,
    include_note: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Classify an exchange-traded fund candidate using the shared 3-state secondary-trading & ±2% premium gate."""
    sec_state = fund_execution_status.classify_secondary_trading(secondary_trading)
    score_extra = {"score": round(score, 1)} if score is not None else {}

    if premium_pct is None:
        return None, {
            "code": code,
            "name": name,
            "premium_pct": None,
            **score_extra,
            "lamp": "amber",
            "status": "pending_nav",
            "blocked_reason": "场内交易状态、同日净值或同刻参考值待核。",
        }
    if premium_pct > 2.0:
        return None, {
            "code": code,
            "name": name,
            "premium_pct": premium_pct,
            **score_extra,
            "lamp": high_premium_lamp,
            "status": "avoid_high_premium",
            "blocked_reason": f"按原始精度计算的场内溢价 {premium_pct:+.4f}% 超过本项目 2% 上限。",
        }
    if sec_state == fund_execution_status.SECONDARY_SUSPENDED:
        return None, {
            "code": code,
            "name": name,
            "premium_pct": premium_pct,
            **score_extra,
            "lamp": "red",
            "status": "suspended",
            "blocked_reason": "交易所已公布停牌安排，暂停推荐。",
        }
    if premium_pct < -2.0:
        return None, {
            "code": code,
            "name": name,
            "premium_pct": premium_pct,
            "lamp": "amber",
            "status": "review_trading",
            "blocked_reason": "大幅贴水原因待核。",
        }

    is_open_confirmed = sec_state == fund_execution_status.SECONDARY_OPEN_CONFIRMED
    rec_item: dict[str, Any] = {
        "code": code,
        "name": name,
        "premium_pct": premium_pct,
        **score_extra,
        "status": ok_status,
        "secondary_status": sec_state,
        "open_verified": is_open_confirmed,
    }
    if include_note:
        rec_item["note"] = (
            "场内交易与一级市场申赎分开核对。"
            if is_open_confirmed
            else "场内交易与一级市场申赎分开核对；未见交易所停牌公告，成交状态待核。"
        )
    if not is_open_confirmed:
        rec_item["trading_status_badge"] = "交易状态待核（未见停牌公告）"
    return rec_item, None


def evaluate_all_12_channels(
    repo_root: Path,
    *,
    fi_result: dict[str, Any] | None = None,
    user_profile: dict[str, Any] | None = None,
    etf_inventory_override: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Dynamically score ALL 12 MECE `CHANNEL_IDS` with live actuarial & compliance guardrails."""
    root = Path(repo_root)
    inputs = user_profile or {}
    profile = {key: inputs.get(key, default) for key, default in DEFAULT_USER_PROFILE.items()}
    has_account_input = "deposit_insurance_accounts" in inputs or not DEPOSIT_ACCOUNT_FIELDS.isdisjoint(inputs)
    # Complex objects and free-form notes can contain account details even under a known key.
    for key, value in profile.items():
        if key == "single_bank_deposit_rmb" and has_account_input:
            continue
        if DEFAULT_USER_PROFILE[key] is None and value is None:
            continue
        if key == "is_qualified_investor":
            if value is None:  # Historical profiles can leave this self-declaration unanswered.
                continue
            if isinstance(value, str) and value.strip().lower() in ("true", "false"):
                profile[key] = value.strip().lower() == "true"
                continue
        if isinstance(DEFAULT_USER_PROFILE[key], bool):
            valid = type(value) in (bool, int, float) and value in (0, 1)
        else:
            try:
                number = float(value) if type(value) in (int, float, str) else math.nan
                valid = math.isfinite(number) and 0 <= number <= ACCOUNT_PROFILE_MAXIMUM[key]
                if valid:
                    if key == "marginal_tax_pct":
                        valid = number in (0, 3, 10, 20, 25, 30, 35, 45)
                    if key in ("years_to_retire", "fund_hold_days"):
                        valid = number.is_integer()
                        if valid:
                            profile[key] = int(number)
                    else:
                        profile[key] = number
            except (ValueError, OverflowError):
                valid = False
        if not valid:
            raise ValueError(f"Invalid user profile field: {key}")
    if fi_result is None:
        fi_result = evaluate_fixed_income_panoramic(root, include_backtest=False)

    fg = fi_result["factor_graph"]
    node_states = fg["node_states"]
    prop_20d = fg["propagation_20d"]
    ch_deltas = prop_20d["channel_deltas"]
    snap = fg["macro_snapshot"]
    gold_locked = bool(fi_result.get("gold_locked", True))
    gold_left_base_only = False
    gold_left_cap_pct = 0.0
    if gold_locked:
        try:
            from scripts.gir_core.gold_authorization import gold_dual_track_authorization
            _gsnap_p = root / "gold/data_snapshot.json"
            if _gsnap_p.is_file():
                _gauth = gold_dual_track_authorization(_load_json(_gsnap_p))
                if _gauth.get("mode") == "left_base_only" and _gauth.get("left_authorized"):
                    gold_left_base_only = True
                    gold_left_cap_pct = float(_gauth.get("left_cap_pct") or 0.0)
        except Exception:
            gold_left_base_only = False
    as_of_date = date.fromisoformat(str(fi_result["as_of_date"]))

    l1 = fi_result["layer1_sovereign_curves"]
    l2 = fi_result["layer2_credit_spreads"]
    l3_etfs = fi_result["layer3_etf_universe"]["etfs"]
    l4 = fi_result["layer4_cb_reit_repo"]

    gold_blocked_codes = load_gold_blocked_codes(root)
    market = _load_json(root / "equity/state/market_state.json")
    cutoff = market.get("as_of_cst") if market.get("edition_id") == fi_result["edition_id"] else None
    universe = _load_json(root / "equity/state/etf_universe.json")
    catalogue = {row["code"]: row for row in universe.get("etfs", [])
                 if universe.get("edition_id") == fi_result["edition_id"]}
    etf_inv = (
        etf_inventory_override if etf_inventory_override is not None
        else load_enriched_etf_inventory(root, cutoff=cutoff, calendar_overrides=market.get("calendar_overrides"))
        if cutoff else {}
    )
    comm_factors = _evaluate_live_commodities_from_state(root, as_of_date, cutoff)

    sovereign_rows = {row["series"]: row for row in (l1.get("curve_input_evidence") or {}).get("rows", [])}

    def _direct_sovereign_input(series: str, *, same_day: bool) -> float | None:
        row = sovereign_rows.get(series) or {}
        basis = row.get("archive_base") or {}
        if (row.get("basis") != "archive" or basis.get("known_by_cutoff") is not True
                or (same_day and basis.get("observed_on") != as_of_date.isoformat())):
            return None
        return _safe_float(row.get("used_yield_pct"))

    cn1y = _direct_sovereign_input("cn_1Y", same_day=True)
    cn3y = _direct_sovereign_input("cn_3Y", same_day=True)
    cn10y = float(l1["nodes"]["CN10Y"]["live_yield_pct"])
    cn30y = float(l1["nodes"]["CN30Y"]["live_yield_pct"])
    us1y = _direct_sovereign_input("us_1Y", same_day=False)

    def _etf_observation(code: str) -> dict[str, Any] | None:
        if not cutoff:
            return None
        inventory = etf_inv.get(code) or {}
        entry = catalogue.get(code) or {}
        row = {**entry, **inventory}
        if inventory.get("suspended") is True or entry.get("suspended") is True:
            return None
        if not row.get("premium_observation") and entry.get("iopv_observation"):
            row["premium_observation"] = entry["iopv_observation"]
        observation = validated_premium_observation(row, cutoff, require_latest_session=True,
                                                    calendar_overrides=market.get("calendar_overrides"))
        if observation is None:
            return None
        price, comparator = (Decimal(str(observation[key])) for key in ("close", "nav"))
        premium = float((price / comparator - 1) * 100)
        return {**observation, "premium_pct": premium} if math.isfinite(premium) else None

    def _etf_prem(code: str) -> float | None:
        observation = _etf_observation(code)
        return observation["premium_pct"] if observation is not None else None

    def _execution_views(codes: tuple[str, ...]) -> dict[str, dict[str, Any]]:
        views: dict[str, dict[str, Any]] = {}
        for code in codes:
            raw_view = fund_execution_evidence(root, code, (catalogue.get(code) or {}).get("channel"), cutoff)
            views[code] = fund_execution_status.enrich_execution_evidence(root, code, raw_view, cutoff)
        return views

    channels_out: dict[str, dict[str, Any]] = {}

    def _finalize_channel(
        cid: str,
        *,
        score: float | None,
        eligible: bool = True,
        hard_locked: bool = False,
        recommended_products: list[dict[str, Any]],
        extra_blocked: list[dict[str, Any]] | None = None,
        actuarial_metrics: dict[str, Any],
        red_line_alerts: list[str],
        summary_zh: str,
        sub_tracks: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_recs, gold_blocked = _filter_gold_products(
            recommended_products, gold_locked=gold_locked, blocked_codes=gold_blocked_codes
        )
        all_blocked = list(extra_blocked or []) + gold_blocked
        final_score = round(_clamp(score), 1) if score is not None else None
        locked = hard_locked or not eligible
        lamp = ("red" if locked else "amber") if final_score is None else _score_to_lamp(final_score, hard_locked=locked)
        return {
            "channel_id": cid,
            "role_tier": CHANNEL_ROLE_TIERS[cid],
            "name_zh": CHANNEL_NAMES_ZH[cid],
            "score": final_score,
            "score_available": final_score is not None,
            "lamp": lamp,
            "eligible": eligible,
            "hard_locked": hard_locked,
            "exclude_gold": gold_locked,
            "gold_lock_enforced": gold_locked,
            "compliance_badge": (
                "非金渠道独立评分（实物金左侧Track A单轨管理·右侧/金矿0%）"
                if gold_left_base_only
                else ("物理零黄金（黄金红灯防守期）" if gold_locked else "常规风控")
            ),
            "causal_macro_delta": round(float(ch_deltas.get(cid, 0.0)), 2),
            "top_3_causal_drivers": _top_3_causal_drivers(cid, node_states),
            "actuarial_metrics": actuarial_metrics,
            "recommended_products": clean_recs,
            "blocked_products": all_blocked,
            "red_line_alerts": red_line_alerts,
            "sub_tracks": sub_tracks or {},
            "summary_zh": summary_zh,
        }

    # -----------------------------------------------------------------------
    # 1. 活钱与现金管理
    # -----------------------------------------------------------------------
    repo_cal = l4["repo_calendar"]
    e511360 = l3_etfs["511360"]
    repo_day = repo_cal["as_of"]
    live_repo_rate = _safe_float(repo_day.get("expected_gc001_pct"))
    repo_net = _safe_float(repo_day.get("net_annualized_pct"))
    dr001_live = _safe_float(snap.get("dr001_pct"))
    modeled_repo_rate = _safe_float(repo_day.get("modeled_gc001_pct"))
    gc001_minus_dr001_bp = _safe_float(repo_cal.get("gc001_minus_dr001_bp"))
    # Detect SSE GC001 15:00-15:30 closing-crash distortion (tail-session idle-cash dump below DR001 / modeled rate)
    closing_crash_distorted = bool(
        live_repo_rate is not None
        and (
            (gc001_minus_dr001_bp is not None and gc001_minus_dr001_bp < -5.0)
            or (modeled_repo_rate is not None and live_repo_rate < modeled_repo_rate - 0.20)
        )
    )
    prem_360 = _etf_prem("511360")
    if repo_net is None:
        score_repo = None
    else:
        # Calibrate around 1.50% neutral cash hurdle so sub-1.1% closing-crash quotes never score green / #1.
        score_repo = _clamp(50.0 + 14.0 * (repo_net - 1.50) + 0.35 * ch_deltas["reverse_repo"])
        if closing_crash_distorted:
            score_repo = min(score_repo, 55.0)
    short_fund_display = "511360 折溢价待核" if prem_360 is None else f"511360 已核折溢价 {prem_360:+.2f}%"
    if repo_net is None:
        repo_display = "逆回购报价待核"
    elif closing_crash_distorted:
        repo_display = (
            f"按收盘报价和 {repo_day['actual_interest_days']} 天占款估算，逆回购年化净息 {repo_net:.2f}%"
            "（尾盘报价低于DR001/常态水平，存在15:00-15:30尾盘跳水失真，建议14:30前操作）"
        )
    else:
        repo_display = f"按已核报价和 {repo_day['actual_interest_days']} 天占款估算，逆回购年化净息 {repo_net:.2f}%"
    repo_alerts = [
        "按券商列示的计息天数、资金可用日、可取日与佣金比较逆回购期限。",
        "短融基金具有价格和信用风险。不同期限的逆回购年化与债券基金一年情景分开看。",
    ]
    if closing_crash_distorted:
        repo_alerts.insert(
            0,
            f"尾盘失真提示：GC001 收盘报价 {live_repo_rate:.3f}%（净年化 {repo_net:.2f}%）低于 DR001/日内常态，"
            "实操应避开 15:00-15:30 尾盘跳水时段。",
        )
    channels_out["reverse_repo"] = _finalize_channel(
        "reverse_repo",
        score=score_repo,
        recommended_products=[],
        actuarial_metrics={
            "gc001_live_pct": live_repo_rate,
            "gc001_net_annualized_pct": repo_net,
            "dr001_live_pct": dr001_live,
            "gc001_minus_dr001_bp": gc001_minus_dr001_bp,
            "gc001_closing_crash_distorted": closing_crash_distorted,
            "511360_net_yield_pct": e511360["net_carry_roll_1y_pct"],
            "511360_premium_pct": prem_360,
            "next_thursday_repo": repo_cal["next_thursday"],
            "pre_holiday_golden_day": repo_cal["pre_holiday_golden"],
            "friday_mmf_trap_check": repo_cal["friday_mmf_premium_trap"],
        },
        red_line_alerts=repo_alerts,
        summary_zh=f"{repo_display}。{short_fund_display}。",
    )

    # -----------------------------------------------------------------------
    # 2. large_cds (人民币银行存款全家桶) — LOW fix: cap <= 51 (amber) on >50w DI breach!
    # -----------------------------------------------------------------------
    deposit_rates = _deposit_rate_inputs(root, as_of_date, fi_result["edition_id"])
    cd_3y = deposit_rates["cd_3y_top_pct"]["value"]
    cd_5y_big5 = deposit_rates["cd_5y_big5_pct"]["value"]
    cd_comparison = (
        f"三年期 {cd_3y:.2f}% 和五年期 {cd_5y_big5:.2f}% 仅用于计息情景。"
        "同期限的银行合同利率、起存金额及额度待核。"
    )
    spread_vs_cgb3y_bp = round((cd_3y - cn3y) * 100.0, 1) if cn3y is not None else None
    deposit_pool = None
    if has_account_input:
        deposit_pool = compare_deposit_accounts(inputs.get("deposit_insurance_accounts"), as_of_date=as_of_date)
        if "deposit_insurance_accounts" not in inputs:
            deposit_pool["issues"] = ["misplaced_account_fields"]
            deposit_pool["summary_zh"] = "账户明细须填入 deposit_insurance_accounts 字段，当前本外币本息合计待核。"
        profile.pop("single_bank_deposit_rmb", None)
        di_breach = deposit_pool["exceeds_limit"]
    else:
        single_bank_amt = float(profile["single_bank_deposit_rmb"])
        di_breach = single_bank_amt > 500000.0
    score_cd = 42.0 if di_breach or (deposit_pool is not None and not deposit_pool["complete"]) else None
    cd_alerts = [
        "单家银行本息严格控制在50万元法定存款保险红线内（超额须分银行存放）。",
        cd_comparison,
        "按银行当期销售文件核对起存金额、提前支取利率及二手存单再次转让条件。",
    ]
    cd_summary = cd_comparison
    if deposit_pool is not None:
        cd_alerts[0] = "同一存款人在同一家投保机构的被保险人民币与外币存款本金和利息合并适用 50 万元限额。"
        cd_summary = deposit_pool["summary_zh"]
    elif di_breach:
        cd_summary = f"单家银行填报余额 {single_bank_amt/10000:.1f} 万元，超出 50 万元存保限额。"
        cd_alerts.insert(0, f"红线警示：当前单行存款{single_bank_amt:,.0f}元已超出50万元法定存款保险上限，须立即跨行分拆！")
    channels_out["large_cds"] = _finalize_channel(
        "large_cds",
        score=score_cd,
        recommended_products=[],
        actuarial_metrics={
            "rate_inputs": {k: deposit_rates[k] for k in ("cd_3y_top_pct", "cd_5y_big5_pct")},
            "cd_3y_top_pct": cd_3y,
            "cd_5y_big5_pct": cd_5y_big5,
            "cn3y_cgb_pct": cn3y,
            "tax_free_spread_vs_cgb3y_bp": None,
            "illustrative_spread_vs_cgb3y_bp": spread_vs_cgb3y_bp,
            "curve_5y_vs_3y_inverted": None,
            "auto_routed_tenor": None,
            "deposit_insurance_cap_rmb": 500000.0,
            "single_bank_exceeds_50w": di_breach,
            **({"deposit_account_comparison": deposit_pool} if deposit_pool is not None else {}),
        },
        red_line_alerts=cd_alerts,
        summary_zh=cd_summary,
    )

    # -----------------------------------------------------------------------
    # 3. 境内个人外币存款与外币理财
    boc_bid = _safe_float(snap.get("boc_fx_bid"))
    boc_ask = _safe_float(snap.get("boc_fx_ask"))
    boc_receipt = snap.get("boc_fx_receipt") or {}
    fx_stop = _timestamp(cutoff)
    fx_obs = _timestamp(boc_receipt.get("observed_at"))
    fx_received = _timestamp(boc_receipt.get("received_at"))
    fresh_fx = (boc_bid is not None and boc_ask is not None
                and 0 < boc_bid <= boc_ask and fx_obs and fx_received and fx_stop
                and fx_obs <= fx_received <= fx_stop
                and fx_obs.astimezone(non_equity_products.CST).date() == as_of_date
                and fx_received.astimezone(non_equity_products.CST).date() == as_of_date
                and boc_receipt.get("source") == non_equity_products.FX_URL
                and boc_receipt.get("basis") == "bank_remittance_quote_from_original_html")
    boc_mid = 0.5 * (boc_bid + boc_ask) if fresh_fx else None
    boc_spread_bp = _safe_float(snap.get("boc_fx_spread_bp")) if fresh_fx else None
    usd_retail_dep_pct = deposit_rates["usd_retail_dep_pct"]["value"]
    fwd_1y_fx = (boc_mid * (1.0 + cn1y / 100.0) / (1.0 + us1y / 100.0)
                 if boc_mid is not None and cn1y is not None and us1y is not None else None)
    theoretical_cip_hedge_cost_pct = (
        round(((1.0 + cn1y / 100.0) / (1.0 + us1y / 100.0) - 1.0) * 100.0, 3)
        if cn1y is not None and us1y is not None
        else None
    )
    bank_fwd_1y_fx = _safe_float(snap.get("bank_forward_1y_bid"))
    bank_fwd_verified = bool(bank_fwd_1y_fx is not None and bank_fwd_1y_fx > 0 and fresh_fx)
    if bank_fwd_verified and cn1y is not None and us1y is not None:
        cip_inst = {
            **cip_hedged_spread(
                foreign_yield_pct=us1y, domestic_yield_pct=cn1y,
                spot_fx=boc_mid, forward_1y_fx=bank_fwd_1y_fx,
            ),
            "status": "verified_bank_forward",
            "forward_basis": "observed_bank_forward_1y",
            "theoretical_cip_hedge_cost_pct": theoretical_cip_hedge_cost_pct,
        }
        cip_retail = {
            **cip_hedged_spread(
                foreign_yield_pct=usd_retail_dep_pct, domestic_yield_pct=cn1y,
                spot_fx=boc_ask, forward_1y_fx=bank_fwd_1y_fx,
            ),
            "status": "verified_bank_forward",
            "forward_basis": "observed_bank_forward_1y",
            "theoretical_cip_hedge_cost_pct": theoretical_cip_hedge_cost_pct,
        }
    elif fwd_1y_fx is not None:
        # Never evaluate cip_hedged_spread() against a self-synthesized CIP forward (which yields a tautological 0.0bp).
        cip_inst = {
            "status": "unverified_bank_forward",
            "forward_basis": "theoretical_cip_only",
            "theoretical_cip_forward_1y_fx": round(fwd_1y_fx, 4),
            "theoretical_cip_hedge_cost_pct": theoretical_cip_hedge_cost_pct,
            "hedged_foreign_yield_pct": None,
            "net_spread_vs_domestic_bp": None,
            "note_zh": "缺少可成交银行1年期远期结汇报价；仅列理论利率平价对冲成本，不自反算0.0bp套利利差。",
        }
        cip_retail = {
            "status": "unverified_bank_forward",
            "forward_basis": "theoretical_cip_only",
            "theoretical_cip_forward_1y_fx": round(fwd_1y_fx, 4),
            "theoretical_cip_hedge_cost_pct": theoretical_cip_hedge_cost_pct,
            "retail_spot_ask_slippage_bp": round(((boc_ask / boc_mid) - 1.0) * 10000.0, 1) if boc_mid else None,
            "hedged_foreign_yield_pct": None,
            "net_spread_vs_domestic_bp": None,
            "note_zh": "银行零售远期锁汇实盘报价待核；仅列理论利率平价对冲成本与现汇点差作参照。",
        }
    else:
        cip_inst = None
        cip_retail = None
    breakeven_exit_fx_retail = (round(boc_ask * (1.0 + cn1y / 100.0) / (1.0 + usd_retail_dep_pct / 100.0), 4)
                              if fresh_fx and cn1y is not None else None)
    comparison = (f"中行 {fx_obs.astimezone(non_equity_products.CST):%H:%M:%S} 美元现汇牌价，银行买入／卖出 "
                  f"{boc_bid:.4f}／{boc_ask:.4f} 元每美元。" if fresh_fx else
                  "当前截点缺少同日双边现汇报价，换汇情景待核。")
    if breakeven_exit_fx_retail is not None:
        comparison += (f"假设美元存款年利率 {usd_retail_dep_pct:.2f}%，以已核的一年人民币国债收益率作参照，"
                       f"期末银行美元买入价至少需达 {breakeven_exit_fx_retail:.4f} 才与该参照相当。")
    elif fresh_fx:
        comparison += "当前缺少同日可核的一年人民币国债收益率，暂留空期末盈亏平衡价。"
    channels_out["fx_deposits_wm"] = _finalize_channel(
        "fx_deposits_wm", score=None,
        recommended_products=[],
        actuarial_metrics={
            "boc_bid": boc_bid if fresh_fx else None, "boc_ask": boc_ask if fresh_fx else None,
            "boc_fx_receipt": boc_receipt if fresh_fx else None,
            "boc_roundtrip_spread_bp": boc_spread_bp,
            "pure_cip_forward_1y_fx": round(fwd_1y_fx, 4) if fwd_1y_fx is not None else None,
            "theoretical_cip_hedge_cost_pct": theoretical_cip_hedge_cost_pct,
            "bank_forward_1y_verified": bank_fwd_verified,
            "cip_basis_assumption": (
                "observed_bank_forward_1y"
                if bank_fwd_verified
                else "theoretical_cip_cost_unverified_bank_forward"
            ),
            "cip_institutional_1y": cip_inst, "cip_retail_usd_360": cip_retail, "cip_retail_usd": cip_retail,
            "rate_inputs": deposit_rates,
            "breakeven_exit_fx_vs_rmb_cd": None,
            "breakeven_exit_bank_bid_fx_vs_cn1y_sovereign": breakeven_exit_fx_retail,
            "breakeven_exit_fx_boc_080": None,
            "annual_facilitation_quota_usd": 50000,
        },
        sub_tracks={
            "new_rmb_conversion": {"score": None, "lamp": "amber", "verdict_zh": comparison},
            "existing_usd_stock": {"score": None, "lamp": "amber",
                                   "verdict_zh": "存量美元按办理机构的实际期限、报价、支取条件和存保另核。"},
        },
        red_line_alerts=[
            "利率平价只是理论远期，实际锁汇需核实客户能成交的银行远期买入价、费用及条件。",
            "5万美元是年度便利化额度。核对真实用途、境内合同法人及本外币合计存保。",
        ],
        summary_zh=comparison + "实际存款报价以同一期限的合同为准。",
    )

    # -----------------------------------------------------------------------
    # 4. bonds (债券与债券ETF) — H5 fix: zero active buy verbs / internal tokens!
    # -----------------------------------------------------------------------
    e511580 = l3_etfs["511580"]
    e511260 = l3_etfs["511260"]
    e511090 = l3_etfs["511090"]
    ou_aaa5_z = _safe_float((l2["cn_credit_spreads"].get("cn_aaa_mtn_5y") or {}).get("z_vs_equilibrium"))
    prem_220 = _etf_prem("511220")

    short_bucket = 74.0 + 4.0 * max(0.0, e511580["net_carry_roll_1y_pct"] - 1.0)
    credit_bucket = 66.0 + min(10.0, max(0.0, (ou_aaa5_z or 0.0) * 3.5)) + min(6.0, max(0.0, -(prem_220 or 0.0) * 10.0)) - 4.0 * max(0.0, node_states["CN_WMP_REDEMPTION_FEEDBACK"]["saturated_intensity"] - 0.8)
    ultra_bucket = 52.0 - 9.0 * node_states["CN_PBOC_YCC_WINDOW_GUIDANCE"]["saturated_intensity"] - 6.0 * node_states["CN_GOV_BOND_SUPPLY_CALENDAR"]["saturated_intensity"] + 5.0 * node_states["CN_BANK_OCI_ASSET_SCARCITY"]["saturated_intensity"]
    score_bonds = 0.40 * short_bucket + 0.40 * credit_bucket + 0.20 * ultra_bucket + 0.35 * ch_deltas["bonds"]

    mtg_rate = profile["mortgage_rate_pct"] if profile["has_mortgage"] else None
    mtg_check = mortgage_prepay_hurdle(
        mortgage_rate_pct=mtg_rate,
        candidate_after_tax_yield_pct=e511260["net_carry_roll_1y_pct"],
    ) if mtg_rate is not None else None
    if mtg_check is not None:
        mtg_check["prefer_prepay"] = None
    credit_display = ("信用利差待核" if ou_aaa5_z is None else
                      f"五年期AAA中票利差相对历史中枢为 {ou_aaa5_z:+.2f} 个标准差")
    bond_alerts = [
        "有房贷时，提前还款须按剩余本金、期限、违约金和资金用途重算，债券基金收益也会变化。",
        "超长债久期较高，收益率上升时，价格可能明显下跌。",
        "税负按底层债券、发行批次、基金承担的税费及持有人的账户情形分别核对。",
    ]
    channels_out["bonds"] = _finalize_channel(
        "bonds",
        score=score_bonds,
        recommended_products=[],
        actuarial_metrics={
            "cn10y_pct": cn10y,
            "cn30y_pct": cn30y,
            "cn_aaa_5y_ou_z": ou_aaa5_z,
            "mortgage_prepay_hurdle": mtg_check,
            "511090_dv01_per_10k": e511090["dv01_per_10k"],
            "511260_dv01_per_10k": e511260["dv01_per_10k"],
            "511580_dv01_per_10k": e511580["dv01_per_10k"],
        },
        sub_tracks={
            "short_sovereign": {"score": round(_clamp(short_bucket), 1), "lamp": _score_to_lamp(short_bucket)},
            "mid_credit_discount": {"score": round(_clamp(credit_bucket), 1), "lamp": _score_to_lamp(credit_bucket)},
            "ultra_long_30y": {"score": round(_clamp(ultra_bucket), 1), "lamp": _score_to_lamp(ultra_bucket)},
        },
        red_line_alerts=bond_alerts,
        summary_zh=f"{credit_display}。短债、信用债和超长债的分项评分分别为 {short_bucket:.0f}、{credit_bucket:.0f}、{ultra_bucket:.0f}。",
    )

    # -----------------------------------------------------------------------
    # 5. 公募基金、银行理财与基金投顾
    wmp_bp = _safe_float(snap.get("wmp_break_par_pct"))
    wmp_out = _safe_float(snap.get("wmp_weekly_outflow_100m"))
    wmp_sub_score = (_clamp(54.0 - 2.2 * max(0.0, wmp_bp - 3.0) - max(0.0, min(8.0, wmp_out / 1200.0)))
                     if wmp_bp is not None and wmp_out is not None else None)
    public_sub_score = _clamp(70.0 + 0.35 * ch_deltas["funds_wm"])
    score_funds_wm = None if wmp_sub_score is None else .35 * wmp_sub_score + .65 * public_sub_score
    wmp_summary = ("银行理财缺少截点前可核的破净率或周净流量。" if wmp_sub_score is None else
                   f"已核一周理财观测，破净率 {wmp_bp:.2f}%，规模周净流出 {wmp_out:.0f} 亿元（负数表示净流入）。")

    hold_days = profile["fund_hold_days"]
    # 2026 CSRC public-fund sales fee reform caps imported from non_equity_v2.CSRC_2026_SALES_FEE_CAPS (effective 2026-01-01).
    csrc_2026_fee_caps = {
        "effective_date": "2026-01-01",
        "equity": {
            "a_front_cap_pct": CSRC_2026_SALES_FEE_CAPS["equity"]["a_front_cap_pct"],
            "c_service_cap_pa_pct": CSRC_2026_SALES_FEE_CAPS["equity"]["c_service_cap_pa_pct"],
        },
        "mixed": {
            "a_front_cap_pct": CSRC_2026_SALES_FEE_CAPS["mixed"]["a_front_cap_pct"],
            "c_service_cap_pa_pct": CSRC_2026_SALES_FEE_CAPS["mixed"]["c_service_cap_pa_pct"],
        },
        "bond": {
            "a_front_cap_pct": CSRC_2026_SALES_FEE_CAPS["bond"]["a_front_cap_pct"],
            "c_service_cap_pa_pct": CSRC_2026_SALES_FEE_CAPS["bond"]["c_service_cap_pa_pct"],
        },
        "index_bond": {
            "a_front_cap_pct": CSRC_2026_SALES_FEE_CAPS["bond"]["a_front_cap_pct"],
            "c_service_cap_pa_pct": CSRC_2026_SALES_FEE_CAPS["mixed"]["c_service_cap_pa_pct"],
        },
        "c_service_waived_after_1y": True,
    }
    fee_scenarios = {}
    for group, ftype, front, service in (
        ("index_bond", "bond", 0.03, 0.20),
        ("bond", "bond", 0.03, 0.15),
        ("mixed", "mixed", 0.05, 0.20),
        ("active_equity", "equity", 0.08, 0.40),
    ):
        breakeven = fund_ac_breakeven_days(
            a_front_fee_pct=front,
            c_service_fee_pa_pct=service,
            fund_type=ftype,
        )
        effective_c_days = min(hold_days, 365)
        class_c_cost = service * effective_c_days / 365.0
        illustrative_class = None
        if hold_days > 0:
            illustrative_class = "相同" if math.isclose(front, class_c_cost) else "A" if front < class_c_cost else "C"
        cap_entry = csrc_2026_fee_caps[group if group in csrc_2026_fee_caps else ftype]
        fee_scenarios[group] = {
            **breakeven,
            "a_front_fee_pct": front,
            "c_service_fee_pa_pct": service,
            "a_front_cap_pct": cap_entry["a_front_cap_pct"],
            "c_service_cap_pa_pct": cap_entry["c_service_cap_pa_pct"],
            "c_fee_capped_after_1y": True,
            "c_cost_at_hold_days_pct": round(class_c_cost, 4),
            "illustrative_lower_fee_class": illustrative_class,
        }
    channels_out["funds_wm"] = _finalize_channel(
        "funds_wm", score=score_funds_wm, recommended_products=[],
        actuarial_metrics={
            "wmp_break_par_pct": wmp_bp,
            "wmp_weekly_outflow_100m_rmb": wmp_out,
            "wmp_receipt": snap.get("wmp_receipt"),
            "csrc_2026_fee_caps": csrc_2026_fee_caps,
            "ac_breakeven_index_bond_1fold": fee_scenarios["index_bond"],
            "ac_breakeven_bond_1fold": fee_scenarios["bond"],
            "ac_breakeven_mixed_1fold": fee_scenarios["mixed"],
            "ac_breakeven_active_equity_1fold": fee_scenarios["active_equity"],
            "user_hold_days": hold_days,
            "recommended_share_class": None,
            "public_fund_share_examples": ["485111", "000107", "009249"],
        },
        sub_tracks={
            "bank_wmp": {"score": wmp_sub_score, "lamp": _score_to_lamp(wmp_sub_score) if wmp_sub_score is not None else "amber"},
            "transparent_zero_gold_public_funds": {"score": round(public_sub_score, 1), "lamp": "amber"},
        },
        red_line_alerts=[
            "A/C 份额按各自有效费表、销售渠道、申购金额和持有期限核算，情景比较暂未计赎回费。",
            "公募销售费用新规自2026年1月1日施行，旧产品有过渡安排，查具体基金公告及费用生效日。",
            "银行理财净值会波动。黄金红灯时排除含黄金底层的产品。",
        ],
        summary_zh=wmp_summary + "基金份额按具体合同核对；指数债和主动股的费率情景分别显示。",
    )

    # -----------------------------------------------------------------------
    # 6. 储蓄型商业保险
    cash_flow_examples = {
        5: [-100000.0] * 5 + [486500.0],
        10: [-30000.0] * 3 + [0.0] * 7 + [102400.0],
        20: [-30000.0] * 3 + [0.0] * 17 + [126800.0],
        30: [-30000.0] * 3 + [0.0] * 27 + [154500.0],
    }
    annualized = {year: solve_irr(values) for year, values in cash_flow_examples.items()}
    example_irrs = {year: round(value * 100, 3) if value is not None else None
                    for year, value in annualized.items()}
    horizon_y = profile["horizon_years"]
    short_horizon_lock = horizon_y < 10.0
    insurance_summary = (f"预计 {horizon_y:g} 年内可能用钱，低于本渠道十年的长期资金观察期限。"
                         if short_horizon_lock else "按投保计划逐年核对保证现金价值、供款和退保金额，当前缺少可据以推荐产品的合同。")
    channels_out["savings_insurance"] = _finalize_channel(
        "savings_insurance", score=15.0 if short_horizon_lock else None,
        hard_locked=short_horizon_lock, recommended_products=[],
        actuarial_metrics={
            "horizon_years": horizon_y,
            "cash_flow_basis": "independent_illustrations",
            "cash_flow_scenarios_rmb": {str(year): values for year, values in cash_flow_examples.items()},
            **{f"irr_year_{year}_pct": value for year, value in example_irrs.items()},
            "contract_horizon_irr_pct": None,
        },
        red_line_alerts=[
            f"示例为连续五年各缴10万元，第五年领回48.65万元，年化 {example_irrs[5]:+.3f}%。",
            "十年、二十年和三十年示例采用另一套缴费安排。预定利率、演示分红和合同保证领取须分别核对。",
        ],
        summary_zh=insurance_summary,
    )

    # -----------------------------------------------------------------------
    # 7. 个人养老金与个人税优账户
    tax_pct = profile["marginal_tax_pct"]
    yrs_retire = profile["years_to_retire"]
    taxable_income = profile["annual_taxable_income_rmb"]
    pension_assumptions = {"years_to_retire": yrs_retire, "gross_return_pct": 4.0, "y_share_fee_saving_pct": 0.0}
    eet = pension_eet_benefit(marginal_tax_pct=tax_pct, annual_taxable_income_rmb=taxable_income, **pension_assumptions)
    days_to_dec31 = max(0, (date(as_of_date.year, 12, 31) - as_of_date).days)
    advantage = eet["terminal_wealth_advantage_pct"]
    if advantage is None:
        score_pension = None
    else:
        raw_pension_score = _clamp(50.0 + 1.2 * advantage)
        score_pension = min(45.0, raw_pension_score) if not eet["recommended"] else raw_pension_score
    bracket_table = {f"{bracket}%": pension_eet_benefit(marginal_tax_pct=bracket, **pension_assumptions)
                     for bracket in (0, 3, 10, 20, 25, 30, 35, 45)}
    if advantage is None:
        pension_summary = "持有期为零，终值和年化比较待核。"
    else:
        tax_basis = "按填报的综合所得应纳税所得额逐档测算" if taxable_income is not None else "按单一税档作情景测算"
        pension_summary = (f"{tax_basis}，每年可减税约 {eet['annual_tax_saved_rmb']:.0f} 元。"
                           f"在 {yrs_retire} 年和所列费率假设下，相对相同净支出的场外账户，终值差 {advantage:+.2f}%。"
                           "领取条件、投资波动和产品费用须按实际核对。")
    channels_out["tax_advantaged_accounts"] = _finalize_channel(
        "tax_advantaged_accounts", score=score_pension, recommended_products=[],
        actuarial_metrics={
            "marginal_tax_pct": tax_pct,
            "annual_contrib_cap_rmb": 12000.0,
            "tax_health_ins_cap_rmb": 2400.0,
            "days_to_dec31_deadline": days_to_dec31,
            "q4_countdown_active": days_to_dec31 <= 45,
            "eet_result": eet,
            "scenario_inputs": pension_assumptions,
            "bracket_sensitivity_table": bracket_table,
        },
        red_line_alerts=[
            "个人养老金缴费按当年实际金额在限额内扣除。领取按规定单独计税，税率为3%。",
            "个人养老金与税优健康险分别核实适用条件和申报，缴费扣除需与产品收益和锁定期限分别权衡。",
        ],
        summary_zh=pension_summary,
    )

    # -----------------------------------------------------------------------
    # 8. qdii_mrf (QDII 跨境基金、香港互认与理财通) — C2 fail-closed + H1 MRF WHT fix!
    # -----------------------------------------------------------------------
    prem_159509 = _etf_prem("159509")
    prem_513300 = _etf_prem("513300")
    prem_513800 = _etf_prem("513800")
    prem_159561 = _etf_prem("159561")
    qdii_execution = _execution_views(tuple(code for code, item in catalogue.items() if item.get("channel") == "境内QDII"))

    us_qdii_prems = [p for p in (prem_159509, prem_513300) if p is not None]
    us_qdii_unverified = (prem_159509 is None) or (prem_513300 is None)

    qdii_recs: list[dict[str, Any]] = []
    qdii_blocked: list[dict[str, Any]] = []
    for code, name, prem in (
        ("513800", "南方日本东证ETF", prem_513800),
        ("159561", "嘉实德国DAX ETF", prem_159561),
        ("159509", "景顺长城纳指科技ETF", prem_159509),
        ("513300", "华夏纳斯达克ETF", prem_513300),
    ):
        rec_item, blk_item = _classify_exchange_fund_candidate(
            code=code,
            name=name,
            premium_pct=prem,
            secondary_trading=qdii_execution.get(code, {}).get("secondary_trading"),
            ok_status="eligible_low_premium",
            high_premium_lamp="red",
            include_note=True,
        )
        if rec_item is not None:
            qdii_recs.append(rec_item)
        if blk_item is not None:
            qdii_blocked.append(blk_item)

    qualified_us = any(item["code"] in ("159509", "513300") for item in qdii_recs)
    qualified_non_us = [item["premium_pct"] for item in qdii_recs if item["code"] in ("513800", "159561")]
    # The existing US score is 55 within the permitted premium range. Blocked observations retain their own warnings.
    on_exch_us_score = 55.0 if qualified_us else None
    lock_us_track = not qualified_us and (not us_qdii_prems or any(prem > 2.0 for prem in us_qdii_prems))
    exchange_scores = ([on_exch_us_score] if on_exch_us_score is not None else []) + (
        [_clamp(64.0 - 2.0 * max(0.0, max(qualified_non_us)) + 0.30 * ch_deltas["qdii_mrf"])]
        if qualified_non_us else []
    )
    channels_out["qdii_mrf"] = _finalize_channel(
        "qdii_mrf",
        score=sum(exchange_scores) / len(exchange_scores) if exchange_scores else None,
        recommended_products=qdii_recs,
        extra_blocked=qdii_blocked,
        actuarial_metrics={
            "min_threshold_rmb": 10.0,
            "is_inclusive_non_hnw": True,
            "premium_guard_pct": 2.0,
            "fund_execution_status": qdii_execution,
            "513800_premium_pct": round(prem_513800, 2) if prem_513800 is not None else None,
            "159561_premium_pct": round(prem_159561, 2) if prem_159561 is not None else None,
            "159509_premium_pct": round(prem_159509, 2) if prem_159509 is not None else None,
            "513300_premium_pct": round(prem_513300, 2) if prem_513300 is not None else None,
            "mrf_hedged_bond_cip": None,
            "mrf_acc_net_est_pct": None,
            "mrf_gross_dist_yield_pct": None,
            "mrf_dist_after_20wht_pct": None,
            "mrf_cap_gain_exempt_until": "2027-12-31",
            "lof_delisting_draft_date": "2026-08-07",
        },
        sub_tracks={
            "on_exchange_us_qdii": {
                "score": on_exch_us_score,
                "lamp": "red" if lock_us_track else "blue",
                "nav_unverified": us_qdii_unverified,
            },
            "on_exchange_non_us_qdii": {"score": round(exchange_scores[-1], 1) if qualified_non_us else None,
                                         "lamp": _score_to_lamp(exchange_scores[-1]) if qualified_non_us else "amber"},
            "otc_direct_and_non_us_low_prem": {"score": None, "lamp": "amber", "status": "retail_sales_not_verified"},
            "mrf_hedged_bond": {"score": None, "lamp": "amber", "status": "share_class_and_retail_sales_not_verified"},
        },
        red_line_alerts=[
            "10元起普惠跨境渠道（绝非高净值专属），严守场内溢价>2.0%及待核同估值日净值标的坚决不追高纪律。",
            "TA账户按身份证号跨平台合并限购；警惕2026-08-07 LOF退市征求意见稿涉及标的（164824/161125/161130）。",
            "北向互认基金的份额转让差价暂免个人所得税政策执行至2027年12月31日，收益分配按20%代扣。",
        ],
        summary_zh=(f"本班 {len(qdii_recs)} 只基金通过场内交易和折溢价核对。场外最低金额、费率及限购按份额和销售平台核对。"),
    )

    # -----------------------------------------------------------------------
    # 9. convertible_bonds (可转债)
    # -----------------------------------------------------------------------
    e511380 = l3_etfs["511380"]
    e511180 = l3_etfs["511180"]
    cb_bm = l4["cb_benchmark"]
    cb_med = cb_bm.get("market_median_price")
    cb_val_adj = max(-10.0, min(12.0, (118.0 - float(cb_med)) * 0.6)) if cb_med is not None else 0.0
    cb_stress_i = float(node_states["CN_CB_CLAUSE_RESET_DEFAULT"]["saturated_intensity"])
    score_511180 = _clamp(60.0 + cb_val_adj + 0.50 * ch_deltas["convertible_bonds"] + (6.0 if cb_stress_i > 0.35 else 2.0))
    score_511380 = _clamp(56.0 + cb_val_adj + 0.65 * ch_deltas["convertible_bonds"] - 4.0 * cb_stress_i)
    score_cb = round(0.60 * score_511180 + 0.40 * score_511380, 1)
    cb_elections = cb_bm.get("holder_election_announcements", [])
    cb_announced_windows = [
        f"{row['code']} 公告列明{row['label']}申报日期为 {row['start_on']} 至 {row['end_on']} 的交易日，"
        f"金额为每张 {row['announced_gross_rmb_per_bond']:.2f} 元，账户受理与实际到账另核。"
        for row in cb_elections
    ]

    channels_out["convertible_bonds"] = _finalize_channel(
        "convertible_bonds",
        score=score_cb,
        recommended_products=[],
        actuarial_metrics={
            "idx_000832_close": cb_bm["close"],
            "market_median_price": cb_med,
            "511180_ann_vol_pct": e511180["ann_vol_pct"],
            "511380_ann_vol_pct": e511380["ann_vol_pct"],
            "511180_credit_tail_beta": e511180["credit_tail_beta"],
            "511380_credit_tail_beta": e511380["credit_tail_beta"],
            "511180_index_credit_filter": "主体评级AA及以上，且评级展望非负面",
            "fund_fee_management_and_custody_pct": {"511180": 0.30, "511380": 0.20},
            "balanced_cb_reset_v2": cb_bm["balanced_cb_reset_model"],
            "live_118064_non_call_sample": cb_bm["live_118064_non_call_sample"],
            "holder_election_announcements": cb_elections,
            "single_bond_gate": "10万元日均资产 + 2年交易经验",
        },
        sub_tracks={
            "511180_investment_grade": {"score": round(score_511180, 1), "lamp": _score_to_lamp(score_511180)},
            "511380_all_market": {"score": round(score_511380, 1), "lamp": _score_to_lamp(score_511380)},
        },
        red_line_alerts=cb_announced_windows + [
            "个券上市交易、转股、回购申报和计划兑付款分别核对当期交易所公告。",
            "511180 标的指数要求主体评级 AA 及以上、评级展望非负面。基金持仓和交易折溢价仍需核对。",
        ],
        summary_zh=f"按模型输入比较，511180 为 {score_511180:.0f} 分，511380 为 {score_511380:.0f} 分。择券需核对转股、强赎与信用条款。",
    )

    # -----------------------------------------------------------------------
    # 10. c_reits (公募 REITs 与不动产租金对比)
    # -----------------------------------------------------------------------
    creit = l4["c_reits"]
    index_distribution_proxy = creit["implied_ann_dist_yield_pct"]
    score_creit = None
    reit_summary = "两只指数缺少完整的 150 日共同观察，分派贡献待核。"
    if index_distribution_proxy is not None:
        market_adjustment = 6.0 * max(-1.5, min(2.0, (index_distribution_proxy - (cn10y + 3.5)) / 2.0))
        score_creit = 56.0 + market_adjustment + 0.45 * ch_deltas["c_reits"]
        window = creit["aligned_window"]
        reit_summary = (
            f"{window['start']} 至 {window['end']}，全收益与价格指数之比的年化变化为 {index_distribution_proxy:.2f}%。"
            "具体持有回报按买入价、实际分派和离场价格另算；当期全市场换手待核。"
        )
    channels_out["c_reits"] = _finalize_channel(
        "c_reits",
        score=score_creit,
        hard_locked=index_distribution_proxy is None,
        recommended_products=[],
        extra_blocked=[
            {"code": "508605_OFFICE", "name": "基本面承压/IPO破发商办类REITs", "blocked_reason": "空置率与租金下行导致风险溢价要求超400bp"},
        ],
        actuarial_metrics={
            "idx_932047_tr_close": creit["idx_932047_tr_close"],
            "implied_ann_dist_yield_pct": creit["implied_ann_dist_yield_pct"],
            "spread_vs_cn10y_bp": creit["spread_vs_cn10y_bp"],
            "property_model_required_yield_pct": creit["property_rights_model"]["rental_housing"]["fair_net_dist_hurdle_pct"],
            "tier1_housing_net_yield_pct": creit["benchmarks"]["tier1_housing_net_yield_pct"],
            "route_to_otc_index_funds": creit["route_to_otc_index_funds"],
        },
        red_line_alerts=[
            "发行审核按项目收入来源采用相应基准。二级持有人按买入价、分派、收费剩余期限和清算条款估算总回报。",
            "本班缺同日全市场换手与成交证据。比较流动性时查基金当日实际成交和买卖价差。",
        ],
        summary_zh=reit_summary,
    )

    # -----------------------------------------------------------------------
    # 11. commodity_etfs (非黄金大宗商品与白银/铂钯渠道) — C2 fail-closed + M2 active-OI!
    # -----------------------------------------------------------------------
    quotes = {}
    if cutoff:
        for code in ("159985", "159980", "159981", "161226"):
            quote = commodity_etf_quote(etf_inv.get(code, {}), catalogue.get(code, {}), "CNY", cutoff)
            observation = _etf_observation(code)
            quotes[code] = {**quote, "premium_pct": observation["premium_pct"] if observation else None,
                            "premium_basis": observation["basis"] if observation else None,
                            "premium_evidence": observation["evidence"] if observation else None}
    prem_159985 = quotes.get("159985", {}).get("premium_pct")
    prem_159980 = quotes.get("159980", {}).get("premium_pct")
    prem_159981 = quotes.get("159981", {}).get("premium_pct")
    prem_161226 = quotes.get("161226", {}).get("premium_pct")
    commodity_execution = _execution_views(("159985", "159980", "159981", "161226"))

    cu_comp = float((comm_factors.get("cu") or {}).get("composite_score", 0.0))
    sc_comp = float((comm_factors.get("sc") or {}).get("composite_score", 0.0))
    ag_comp = float((comm_factors.get("ag") or {}).get("composite_score", 0.0))

    def _comm_etf_score(base_comp: float, prem: float | None, *, is_silver_lof: bool = False) -> float:
        if is_silver_lof:
            # The project's product-review policy caps this score independently of the premium.
            premium_deduction = 4.0 * max(0.0, prem - 1.5) if prem is not None else 0.0
            return min(14.0, _clamp(15.0 + 3.0 * base_comp - premium_deduction))
        if prem is None:
            return 42.0  # Fail-closed when NAV unavailable
        if prem > 2.0:
            return min(44.0, _clamp(52.0 - 4.0 * max(0.0, prem - 1.5) - 10.0))
        return _clamp(54.0 + 4.5 * base_comp - 4.0 * max(0.0, prem - 1.5))

    score_159980 = _comm_etf_score(cu_comp, prem_159980)
    score_159981 = _comm_etf_score(sc_comp, prem_159981)
    score_159985 = _comm_etf_score(0.0, prem_159985)
    score_161226 = _comm_etf_score(ag_comp, prem_161226, is_silver_lof=True)
    score_comm = round(0.35 * score_159980 + 0.35 * score_159981 + 0.20 * score_159985 + 0.10 * score_161226, 1)

    comm_recs: list[dict[str, Any]] = []
    comm_blocked: list[dict[str, Any]] = [
        {
            "code": "161226",
            "name": "国投瑞银白银期货LOF",
            "premium_pct": round(prem_161226, 2) if prem_161226 is not None else None,
            "score": round(score_161226, 1),
            "lamp": "red",
            "status": "hard_avoid",
            "blocked_reason": (
                f"当期折溢价 {prem_161226:+.2f}%。项目红灯仍生效，复核申赎与交易状态。"
                if prem_161226 is not None
                else "当期折溢价待核。项目红灯仍生效，复核申赎与交易状态。"
            ),
        },
    ]
    for code, name, prem, sc_val in (
        ("159980", "大成有色金属期货ETF", prem_159980, score_159980),
        ("159981", "建信能源化工期货ETF（通胀对冲卫星）", prem_159981, score_159981),
        ("159985", "华夏豆粕期货ETF", prem_159985, score_159985),
    ):
        rec_item, blk_item = _classify_exchange_fund_candidate(
            code=code,
            name=name,
            premium_pct=prem,
            secondary_trading=commodity_execution.get(code, {}).get("secondary_trading"),
            ok_status="satellite_near_par",
            high_premium_lamp="amber",
            score=sc_val,
        )
        if rec_item is not None:
            comm_recs.append(rec_item)
        if blk_item is not None:
            comm_blocked.append(blk_item)

    near_par_codes = [str(p["code"]) for p in comm_recs if not p.get("gold_bearing")]
    hi_prem_codes = [
        f"{p['code']}({p['premium_pct']:+.4f}%)"
        for p in comm_blocked
        if p.get("code") != "161226" and isinstance(p.get("premium_pct"), (int, float)) and p["premium_pct"] > 2.0
    ]
    near_txt = f"{'/'.join(near_par_codes)}通过交易和折溢价核对" if near_par_codes else "暂无通过交易和折溢价核对的非金ETF"
    hi_txt = ("；" + "、".join(hi_prem_codes) + "超2%红线暂拦截") if hi_prem_codes else ""
    channels_out["commodity_etfs"] = _finalize_channel(
        "commodity_etfs",
        score=score_comm if comm_recs else None,
        recommended_products=comm_recs,
        extra_blocked=comm_blocked,
        actuarial_metrics={
            "live_shfe_cot_factors": comm_factors,
            "fund_price_comparisons": quotes,
            "fund_execution_status": commodity_execution,
            "159980_premium_pct": round(prem_159980, 2) if prem_159980 is not None else None,
            "159981_premium_pct": round(prem_159981, 2) if prem_159981 is not None else None,
            "159985_premium_pct": round(prem_159985, 2) if prem_159985 is not None else None,
            "161226_premium_pct": round(prem_161226, 2) if prem_161226 is not None else None,
        },
        sub_tracks={
            "159980_metals": {"score": round(score_159980, 1), "lamp": _score_to_lamp(score_159980)},
            "159981_energy_chem": {"score": round(score_159981, 1), "lamp": _score_to_lamp(score_159981)},
            "159985_soymeal": {"score": round(score_159985, 1), "lamp": _score_to_lamp(score_159985)},
            "161226_silver_lof": {"score": round(score_161226, 1), "lamp": "red", "hard_avoid": True,
                                 "premium_observed": prem_161226 is not None},
        },
        red_line_alerts=[
            "161226白银LOF与溢价超2%的商品基金严格拦截，严禁追高！",
            (
                f"商品基金须核对底层合约与展期费用。黄金左侧 Track A 实物金底仓在上限 {gold_left_cap_pct:.2f}% 内分批管理，右侧追涨与金矿锁 0%。"
                if gold_left_base_only
                else "商品基金需核对底层合约和展期费用。黄金红灯期间排除黄金敞口。"
            ),
        ],
        summary_zh=f"非金卫星分流：{near_txt}{hi_txt}；161226({score_161226:.0f}分红灯)严格拦截。",
    )

    # -----------------------------------------------------------------------
    private_tracks = {
        family: {
            "eligible": None,
            "status": "evidence_missing",
            "verified_products": 0,
            "product_population": None,
            "requirements": list(requirements),
        }
        for family, requirements in PRODUCT_EVIDENCE_REQUIREMENTS.items()
    }
    trust_state = trust_management_state(as_of_date)
    private_channel = _finalize_channel(
        "private_funds_trust",
        score=0.0,
        eligible=False,
        hard_locked=True,
        recommended_products=[],
        actuarial_metrics={
            "csrc_private_min_financial_assets_rmb": 3000000.0,
            "csrc_private_min_annual_income_rmb": 500000.0,
            "csrc_private_single_min_rmb": 1000000.0,
            "new_trust_regs_effective": (TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON.isoformat()
                                         if trust_state in {"announced", "effective"} else None),
            "trust_rules_status": trust_state,
        },
        sub_tracks=private_tracks,
        red_line_alerts=[
            "私募证券基金与标品信托需要分别核实资格、适当性与单只产品资料。",
            "核查当前合同版本、净值观察及收件时间，以及费用、锁定、赎回或转让安排。",
        ],
        summary_zh="两类渠道的产品资料和适当性均待核，本期无可核的产品评分或操作项。",
    )
    private_channel.update(score_available=False, causal_macro_delta=0.0, top_3_causal_drivers=[])
    channels_out["private_funds_trust"] = private_channel

    gold_leak_items = [
        (cid, p)
        for cid, ch in channels_out.items()
        for p in ch["recommended_products"]
        if _is_gold_product(p, blocked_codes=gold_blocked_codes)
    ]
    compliance_audit = {
        "all_12_channels_present": set(channels_out.keys()) == set(CHANNEL_IDS),
        "gold_locked": gold_locked,
        "gold_blocked_codes_count": len(gold_blocked_codes),
        "zero_gold_leak_ok": (not gold_locked) or (len(gold_leak_items) == 0),
        "high_premium_161226_blocked_ok": (
            channels_out["commodity_etfs"]["sub_tracks"]["161226_silver_lof"]["lamp"] == "red"
            and not any(p.get("code") == "161226" for p in channels_out["commodity_etfs"]["recommended_products"])
        ),
        "high_premium_qdii_blocked_ok": all(
            (p.get("premium_pct") is not None) and float(p["premium_pct"]) <= 2.0
            for p in channels_out["qdii_mrf"]["recommended_products"]
        ),
        "role_tier_summary": [
            {
                "tier_id": spec.tier_id,
                "label_zh": spec.label_zh,
                "channels": [
                    {
                        "id": cid,
                        "score": channels_out[cid]["score"],
                        "lamp": channels_out[cid]["lamp"],
                    }
                    for cid in spec.channel_ids
                ],
            }
            for spec in ROLE_TIER_SPECS
        ],
    }

    profile.pop("annual_taxable_income_rmb", None)
    return {
        "schema_version": "2.1",
        "as_of_date": fi_result["as_of_date"],
        "edition_id": fi_result["edition_id"],
        "gold_locked": gold_locked,
        "user_profile": profile,
        "channel_count": len(channels_out),
        "channels": channels_out,
        "compliance_audit": compliance_audit,
    }

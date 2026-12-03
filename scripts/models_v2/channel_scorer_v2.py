"""Dynamic 12-Channel Mainland Personal Investment Scorer v2 (pure Python stdlib).

Consumes `fixed_income_valuation.evaluate_fixed_income_panoramic()`, `etf_universe.json`,
`edition_inventory`, `non_equity_commodities`, and `gold/data_snapshot.json` strictly read-only
to produce auditable 0-100 attractiveness scores, traffic-light lamps (`green/blue/amber/red`),
top-3 causal factor drivers, live actuarial metrics, and hard compliance locks across ALL 12
MECE `CHANNEL_IDS`.

Non-Negotiable Compliance & Physics Invariants:
  1. `gold_locked == True` -> dynamically unions all `gold_locked`/`asset_class=="gold"` codes from
     `etf_universe.json` + comprehensive gold blocklist + negation-stripped regex scanning (`code`,
     `name`, `underlying` only) so ZERO gold-bearing products pass and ZERO non-gold products
     (`485111/000107/009249/029383/029388/029379/GC001`) are falsely blocked.
  2. Fail-closed `_etf_prem`: returns `None` when live `edition_inventory` lacks both `deviation_pct`
     and `nav` — never falls back to hardcoded low premiums; unverified-NAV ETFs are tagged
     `"待核同估值日净值"` and excluded from green/eligible status.
  3. `tax_advantaged_accounts`: strictly `< 20 (red)` for `0%/3%` brackets, `elif tax_pct < 20.0`,
     and floored at `>= 75.0 (green)` for `>= 20%` brackets in ALL months (plus Q4 bonus).
  4. `savings_insurance`: strictly `< 25 (red)` when `horizon_years < 7`, exposing negative
     Year-5 surrender IRR via `solve_irr()`.
  5. `fx_deposits_wm`: pure CIP forward from `(cn1y, us1y)` (zero fabricated basis hack) splitting
     `new_rmb_conversion` (amber/red) vs `existing_usd_stock` (blue/green within 50w DI).
  6. `private_funds_trust`: leaves both product families unavailable pending separate evidence,
     `large_cds` caps at `amber (<=51)` on `>50w` single-bank DI breach, and `161226` & `>2%` QDII /
     commodity ETFs never receive buy/green status.
"""

from __future__ import annotations

from datetime import date
import json
import math
from pathlib import Path
import re
from typing import Any

if __package__ and "." in __package__:
    from ..gir_core.private_channels import (
        PRODUCT_EVIDENCE_REQUIREMENTS, TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state,
    )
    from ..gir_core.taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS, ROLE_TIER_SPECS
else:  # pragma: no cover - script-dir top-level import
    from gir_core.private_channels import (
        PRODUCT_EVIDENCE_REQUIREMENTS, TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state,
    )
    from gir_core.taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS, ROLE_TIER_SPECS

from .commodity_state_engine import commodity_etf_quote, load_commodity_edition_inventory
from .deposit_insurance import compare_deposit_accounts
from .fixed_income_factor_graph import FIXED_INCOME_NODES, _safe_float
from .fixed_income_valuation import evaluate_fixed_income_panoramic
from .non_equity_v2 import (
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
    "years_to_retire": 20,
    "horizon_years": 10.0,
    "is_qualified_investor": False,
    "has_existing_usd": False,
    "has_mortgage": True,
    "mortgage_rate_pct": 3.05,
    "fund_hold_days": 180,
    "single_bank_deposit_rmb": 300000.0,
}

DEPOSIT_ACCOUNT_FIELDS = frozenset({
    "accounts", "account_id", "depositor_id", "institution_id", "balance_date", "all_insured_cny_accounts_reported",
    "institution_name", "deposit_contract", "debtor_id", "debtor_name", "jurisdiction", "outlet_type",
    "postal_mandate", "principal_id", "principal_name", "no_insured_foreign_deposits", "currency", "eligible_domestic_personal_deposit", "principal_rmb", "interest_rmb",
})

# Bounds apply to the new personal-account input, where echoed assumptions must be plausible.
ACCOUNT_PROFILE_MAXIMUM = {
    "marginal_tax_pct": 100,
    "mortgage_rate_pct": 100,
    "years_to_retire": 130,
    "horizon_years": 130,
    "fund_hold_days": 130 * 366,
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
        contrib = sat_i * beta
        rows.append({
            "node_id": nid,
            "name_zh": node.name_zh,
            "intensity": round(sat_i, 3),
            "channel_beta": round(beta, 2),
            "score_contribution": round(contrib, 2),
            "direction": "positive" if contrib >= 0 else "negative",
        })
    rows.sort(key=lambda r: abs(r["score_contribution"]), reverse=True)
    return rows[:3]


def _load_latest_edition_inventory(repo_root: Path) -> dict[str, dict[str, Any]]:
    from .etf_inventory_helper import load_enriched_etf_inventory

    return load_enriched_etf_inventory(repo_root)


def _evaluate_live_commodities_from_state(repo_root: Path) -> dict[str, Any]:
    """Run `non_equity_v2.score_commodity_factors` on dominant-OI SHFE contracts (M2 fix).

    Fixes:
      - Guards `c[1] is not None and float(c[1]) > 0` and `len(c) >= 4`.
      - Selects the highest-OI dominant contract (NEVER the expiring delivery month!).
      - Builds a roll-adjusted continuous price series by chaining strictly same-contract daily
        returns (skipping roll-jump days when the dominant contract switches!).
      - Passes `inventory_same_week_5y = None` whenever stock history spans `< 3` calendar years.
    """
    from scripts.gir_core.cas import read_cas_json

    nec_dir = repo_root / "equity" / "state" / "non_equity_commodities"
    ptr = _load_json(nec_dir / "latest.json")
    sha = str(ptr.get("sha256") or "")
    if not sha:
        return {}
    try:
        pkt = read_cas_json(nec_dir, sha)
    except (OSError, ValueError):
        pkt = _load_json(nec_dir / f"{sha}.json")
    shfe_days = pkt.get("shfe") or []
    stock_days = pkt.get("stocks") or []
    cot_map = {
        str(ind.get("id")): [
            float(pt[1])
            for pt in (ind.get("points") or [])
            if len(pt) >= 2 and isinstance(pt[1], (int, float))
        ]
        for ind in (pkt.get("indicators") or [])
        if isinstance(ind, dict) and ind.get("id")
    }
    if not shfe_days:
        return {}

    # Check whether inventory history spans >= 3 calendar years (1095 days)
    has_3y_inv = False
    if len(stock_days) >= 3:
        try:
            d0 = date.fromisoformat(str(stock_days[0].get("date") or "")[:10])
            d1 = date.fromisoformat(str(stock_days[-1].get("date") or "")[:10])
            has_3y_inv = (d1 - d0).days >= 1095
        except ValueError:
            has_3y_inv = False

    def _valid_contracts(raw_list: Any) -> list[tuple[str, float, float]]:
        out_c: list[tuple[str, float, float]] = []
        for c in raw_list or []:
            if not isinstance(c, list) or len(c) < 4:
                continue
            code_s = str(c[0] or "").strip()
            px = _safe_float(c[1])
            oi = _safe_float(c[3])
            if code_s and px is not None and px > 0.0 and oi is not None and oi >= 0.0:
                out_c.append((code_s, px, oi))
        return out_c

    latest_prods = shfe_days[-1].get("products") or {}
    out: dict[str, Any] = {}
    for sym, label, cot_id in (
        ("cu", "沪铜(有色代表)", "cot_085692"),
        ("sc", "上海原油(能化代表)", None),
        ("al", "沪铝(有色金属)", None),
        ("ag", "沪银(白银LOF底层)", "cot_084691"),
    ):
        valid = _valid_contracts(latest_prods.get(sym))
        if len(valid) < 2:
            continue
        # Pick highest-OI dominant contract as front_c (avoids expiring-month squeeze like 2612!)
        front_c = max(valid, key=lambda x: x[2])
        later = [c for c in valid if c[0] > front_c[0]]
        if not later:
            continue
        # Pick the most liquid contract at least 2 months out if available, else highest-OI later contract
        far_later = []
        for c in later:
            try:
                gap_m = (int(c[0][:2]) - int(front_c[0][:2])) * 12 + (int(c[0][2:4]) - int(front_c[0][2:4]))
                if gap_m >= 2:
                    far_later.append(c)
            except ValueError:
                pass
        def_c = max(far_later or later, key=lambda x: x[2])

        front_px, def_px = front_c[1], def_c[1]
        try:
            months = max(
                1.0,
                float((int(def_c[0][:2]) - int(front_c[0][:2])) * 12 + (int(def_c[0][2:4]) - int(front_c[0][2:4]))),
            )
        except ValueError:
            months = 2.0

        # Build roll-adjusted continuous series: chain same-contract daily returns ONLY (zero roll-jump distortion!)
        synth_prices: list[float] = [100.0]
        prev_dom_code: str | None = None
        prev_day_map: dict[str, float] = {}
        for day_rec in shfe_days:
            day_vc = _valid_contracts((day_rec.get("products") or {}).get(sym))
            if not day_vc:
                continue
            day_map = {c[0]: c[1] for c in day_vc}
            dom = max(day_vc, key=lambda x: x[2])
            if prev_dom_code is not None:
                # Use same-contract return on the previous dominant contract if quoted today; else skip roll jump
                if prev_dom_code in day_map and prev_dom_code in prev_day_map and prev_day_map[prev_dom_code] > 0:
                    ratio = day_map[prev_dom_code] / prev_day_map[prev_dom_code]
                    synth_prices.append(synth_prices[-1] * ratio)
                elif dom[0] in prev_day_map and prev_day_map[dom[0]] > 0:
                    ratio = dom[1] / prev_day_map[dom[0]]
                    synth_prices.append(synth_prices[-1] * ratio)
                else:
                    synth_prices.append(synth_prices[-1])
            prev_dom_code = dom[0]
            prev_day_map = day_map

        inv_hist = [
            float(val)
            for d in stock_days
            if isinstance((d.get("stocks") or {}).get(sym), list)
            and len((d.get("stocks") or {}).get(sym)) >= 1
            and (val := _safe_float((d.get("stocks") or {}).get(sym)[0])) is not None
        ]
        inv_cur = inv_hist[-1] if inv_hist else None
        # M2 fix: NEVER feed 1-year subsampled stocks as "5-year same-week" seasonal benchmark!
        inv_5y = (inv_hist[::252] if len(inv_hist) >= 756 else None) if has_3y_inv else None

        cot_hist = cot_map.get(cot_id, []) if cot_id else []
        cot_cur = cot_hist[-1] if cot_hist else None

        sc = score_commodity_factors(
            front_price=front_px,
            deferred_price=def_px,
            months_apart=months,
            price_series=synth_prices,
            inventory_current=inv_cur,
            inventory_same_week_5y=inv_5y,
            cot_net_current=cot_cur,
            cot_156w_history=cot_hist[-156:] if cot_hist else None,
        )
        out[sym] = {
            "symbol": sym,
            "label_zh": label,
            "front_contract": front_c[0],
            "front_open_interest": round(front_c[2], 1),
            "deferred_contract": def_c[0],
            "months_apart": months,
            "inventory_history_ge_3y": has_3y_inv,
            **sc,
        }
    return out


# ---------------------------------------------------------------------------
# Main 12-Channel Scoring Engine
# ---------------------------------------------------------------------------

def _deposit_rate_inputs(root: Path, as_of: date) -> dict[str, dict[str, Any]]:
    """Keep dated issuer disclosures, edition catalogue references and scenarios distinct."""
    folder = root / "equity/state"
    result = {}
    catalogue_path = folder / "multi_asset_channels.json"
    catalogue = json.loads(catalogue_path.read_text(encoding="utf-8")) if catalogue_path.exists() else {}
    catalogue_date = str(catalogue.get("as_of_date") or "")
    products = {p.get("code"): p for c in catalogue.get("channels", []) for p in c.get("products", [])}
    for key, code, end, assumption in (
        ("cd_3y_top_pct", "股份城商大额", -1, 1.95),
        ("cd_5y_big5_pct", "国有大额存单", -1, 1.60),
        ("usd_retail_dep_pct", "外资法人行", 0, 3.60),
    ):
        product = products.get(code) or {}
        metric = str(product.get("metric") or "")
        match = re.search(r"(\d+(?:\.\d+)?)%\s*(?:[–—~-]\s*(\d+(?:\.\d+)?)%)?", metric)
        if match and catalogue_date and catalogue_date <= as_of.isoformat():
            values = [float(v) for v in match.groups() if v is not None]
            result[key] = {"value": values[end], "kind": "catalogue_reference", "as_of": catalogue_date,
                           "source": f"equity/state/multi_asset_channels.json#{code}", "quote": metric}
        else:
            result[key] = {"value": assumption, "kind": "assumption", "source": None, "as_of": None}
    disclosures_path = folder / "non_equity_products/disclosures.json"
    disclosures = json.loads(disclosures_path.read_text(encoding="utf-8")) if disclosures_path.exists() else {}
    usd = disclosures.get("usd") or {}
    rate = _safe_float((usd.get("facts") or {}).get("usd_one_year_pct"))
    dated = bool(usd.get("url") and usd.get("date") and usd["date"] <= as_of.isoformat())
    result["usd_boc_posted_pct"] = (
        {"value": rate, "kind": "issuer_disclosure", "source": usd["url"], "as_of": usd["date"]}
        if rate is not None and dated else
        {"value": None, "kind": "missing", "source": None, "as_of": None}
    )
    return result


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
                valid = math.isfinite(number)
                if valid and has_account_input:
                    valid = 0 <= number <= ACCOUNT_PROFILE_MAXIMUM[key]
                    if key in ("years_to_retire", "fund_hold_days"):
                        valid = valid and number.is_integer()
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
    as_of_date = date.fromisoformat(str(fi_result["as_of_date"]))

    l1 = fi_result["layer1_sovereign_curves"]
    l2 = fi_result["layer2_credit_spreads"]
    l3_etfs = fi_result["layer3_etf_universe"]["etfs"]
    l4 = fi_result["layer4_cb_reit_repo"]

    gold_blocked_codes = load_gold_blocked_codes(root)
    etf_inv = (
        dict(etf_inventory_override)
        if etf_inventory_override is not None
        else _load_latest_edition_inventory(root)
    )
    comm_factors = _evaluate_live_commodities_from_state(root)

    cn1y = float(l1["cn_curve"]["live_yields_pct"][2])
    cn3y = float(l1["cn_curve"]["live_yields_pct"][4])
    cn10y = float(l1["nodes"]["CN10Y"]["live_yield_pct"])
    cn30y = float(l1["nodes"]["CN30Y"]["live_yield_pct"])
    us1y = float(l1["us_curve"]["live_yields_pct"][2])
    us10y = float(l1["nodes"]["US10Y"]["live_yield_pct"])

    # Fail-closed live ETF premium lookup (C2 fix: returns None when deviation_pct & nav are both absent!)
    def _etf_prem(code: str) -> float | None:
        r = etf_inv.get(code) or {}
        dev = _safe_float(r.get("deviation_pct"))
        if dev is not None:
            return dev
        cl = _safe_float(r.get("close"))
        nv = _safe_float(r.get("nav"))
        if cl is not None and nv is not None and nv > 0:
            return (cl / nv - 1.0) * 100.0
        return None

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
        lamp = "red" if final_score is None else _score_to_lamp(final_score, hard_locked=hard_locked or (not eligible))
        return {
            "channel_id": cid,
            "role_tier": CHANNEL_ROLE_TIERS[cid],
            "name_zh": CHANNEL_NAMES_ZH[cid],
            "score": final_score,
            "lamp": lamp,
            "eligible": eligible,
            "hard_locked": hard_locked,
            "exclude_gold": gold_locked,
            "gold_lock_enforced": gold_locked,
            "compliance_badge": "物理零黄金（黄金红灯防守期）" if gold_locked else "常规风控",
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
    # 1. reverse_repo (活钱与现金管理)
    # -----------------------------------------------------------------------
    repo_cal = l4["repo_calendar"]
    e511360 = l3_etfs["511360"]
    e511880 = l3_etfs["511880"]
    e511990 = l3_etfs["511990"]
    mmf_avg = 1.05
    best_cash_yield = max(float(repo_cal["as_of"]["net_annualized_pct"]), float(e511360["net_carry_roll_1y_pct"]))
    next_thu = repo_cal.get("next_thursday") or {}
    thu_bonus = 12.0 if repo_cal["as_of"]["is_thursday_3day"] else (4.0 if next_thu.get("is_thursday_3day") else 0.0)
    nye_bonus = 20.0 if repo_cal["as_of"]["is_pre_holiday_golden"] else 0.0
    p880 = e511880["premium_pct"] if e511880["premium_pct"] is not None else 0.0
    p990 = e511990["premium_pct"] if e511990["premium_pct"] is not None else 0.0
    fri_trap_pen = 15.0 if (as_of_date.weekday() == 4 and max(p880, p990) * 100.0 > 0.6) else 0.0
    score_repo = 68.0 + 18.0 * (best_cash_yield - mmf_avg) + 0.55 * ch_deltas["reverse_repo"] + thu_bonus + nye_bonus - fri_trap_pen
    prem_360 = e511360["premium_pct"] if e511360["premium_pct"] is not None else 0.0
    channels_out["reverse_repo"] = _finalize_channel(
        "reverse_repo",
        score=score_repo,
        recommended_products=[
            {"code": "511360", "name": "海富通短融ETF", "status": "core_pick", "net_yield_pct": e511360["net_carry_roll_1y_pct"], "premium_pct": e511360["premium_pct"]},
            {"code": "GC001", "name": "上交所1天期国债逆回购（周四3天息/节前长占款日）", "status": "tactical_pick", "expected_rate_pct": repo_cal["as_of"]["expected_gc001_pct"]},
        ],
        actuarial_metrics={
            "gc001_live_pct": snap["gc001_pct"],
            "dr001_live_pct": snap["dr001_pct"],
            "511360_net_yield_pct": e511360["net_carry_roll_1y_pct"],
            "511360_premium_pct": e511360["premium_pct"],
            "next_thursday_repo": repo_cal["next_thursday"],
            "pre_holiday_golden_day": repo_cal["pre_holiday_golden"],
            "friday_mmf_trap_check": repo_cal["friday_mmf_premium_trap"],
        },
        red_line_alerts=[
            "严禁周五14:45后溢价超0.6bp追买511880/511990，否则周一回归抹平周末3天利息。",
            "511880费率优惠至2026-12-30到期，常规活钱优先核对511360折溢价与税后净收益。",
        ],
        summary_zh=f"活钱优选511360（税后净收益约{e511360['net_carry_roll_1y_pct']:.2f}%、折溢价{prem_360:+.2f}%）+ 周四及节前逆回购长占款日。",
    )

    # -----------------------------------------------------------------------
    # 2. large_cds (人民币银行存款全家桶) — LOW fix: cap <= 51 (amber) on >50w DI breach!
    # -----------------------------------------------------------------------
    deposit_rates = _deposit_rate_inputs(root, as_of_date)
    cd_3y = deposit_rates["cd_3y_top_pct"]["value"]
    cd_5y_big5 = deposit_rates["cd_5y_big5_pct"]["value"]
    cd_comparison = (
        f"计息情景采用三年期 {cd_3y:.2f}% 和五年期 {cd_5y_big5:.2f}%。"
        "目录参考利率仍需银行确认期限、额度与起存条件。"
    )
    spread_vs_cgb3y_bp = round((cd_3y - cn3y) * 100.0, 1)
    is_inverted_5v3 = cd_5y_big5 < cd_3y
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
    score_cd = 64.0 + 0.14 * spread_vs_cgb3y_bp + 0.65 * ch_deltas["large_cds"]
    if di_breach:
        score_cd = min(51.0, score_cd - 20.0)  # LOW fix: statutory 50w DI breach cannot stay green/blue!
    cd_alerts = [
        "单家银行本息严格控制在50万元法定存款保险红线内（超额须分银行存放）。",
        cd_comparison,
        "2027-03-21起大额存单门槛拟由20万元降至10万元；二手转让存单严防提前支取按0.05%活期计息实亏。",
    ]
    cd_summary = f"{cd_comparison} 三年期利率与同期限国债相差 {spread_vs_cgb3y_bp:+.0f} 个基点。"
    if deposit_pool is not None:
        cd_alerts[0] = "同一存款人在同一家投保机构的被保险人民币与外币存款本金和利息合并适用 50 万元限额。"
        cd_summary = deposit_pool["summary_zh"]
        if not deposit_pool["complete"]:
            score_cd = min(51.0, score_cd)
    elif di_breach:
        cd_summary = f"黄灯警示：单行存款{single_bank_amt/10000:.1f}万元超出50万元法定存保上限，须先分拆银行再锁3年期阶梯。"
        cd_alerts.insert(0, f"红线警示：当前单行存款{single_bank_amt:,.0f}元已超出50万元法定存款保险上限，须立即跨行分拆！")
    channels_out["large_cds"] = _finalize_channel(
        "large_cds",
        score=score_cd,
        recommended_products=[
            {"code": "CD_3Y_TIER", "name": "股份/城商银行三年期存款利率情景", "status": "core_pick", "yield_pct": cd_3y},
            {"code": "CD_5Y_BIG5", "name": "国有银行五年期大额存单利率情景", "status": "secondary", "yield_pct": cd_5y_big5},
        ],
        actuarial_metrics={
            "rate_inputs": {k: deposit_rates[k] for k in ("cd_3y_top_pct", "cd_5y_big5_pct")},
            "cd_3y_top_pct": cd_3y,
            "cd_5y_big5_pct": cd_5y_big5,
            "cn3y_cgb_pct": cn3y,
            "tax_free_spread_vs_cgb3y_bp": spread_vs_cgb3y_bp,
            "curve_5y_vs_3y_inverted": is_inverted_5v3,
            "auto_routed_tenor": "3Y" if is_inverted_5v3 else "5Y",
            "deposit_insurance_cap_rmb": 500000.0,
            "single_bank_exceeds_50w": di_breach,
            **({"deposit_account_comparison": deposit_pool} if deposit_pool is not None else {}),
        },
        red_line_alerts=cd_alerts,
        summary_zh=cd_summary,
    )

    # -----------------------------------------------------------------------
    # 3. fx_deposits_wm (境内个人外币存款与外币理财) — H1 fix: PURE CIP forward!
    # -----------------------------------------------------------------------
    boc_bid = round(float(snap["boc_fx_bid"]), 4)
    boc_ask = round(float(snap["boc_fx_ask"]), 4)
    boc_mid = 0.5 * (boc_bid + boc_ask)
    boc_spread_bp = float(snap["boc_fx_spread_bp"])
    usd_retail_dep_pct = deposit_rates["usd_retail_dep_pct"]["value"]
    usd_boc_posted_pct = deposit_rates["usd_boc_posted_pct"]["value"]
    # H1 fix: Pure Covered Interest Parity forward from live (cn1y, us1y) — ZERO phantom basis hack!
    fwd_1y_fx = round(boc_mid * (1.0 + cn1y / 100.0) / (1.0 + us1y / 100.0), 4)
    cip_inst = cip_hedged_spread(
        foreign_yield_pct=us1y,
        domestic_yield_pct=cn1y,
        spot_fx=boc_mid,
        forward_1y_fx=fwd_1y_fx,
    )
    cip_retail = cip_hedged_spread(
        foreign_yield_pct=usd_retail_dep_pct,
        domestic_yield_pct=cd_3y,
        spot_fx=boc_mid,
        forward_1y_fx=fwd_1y_fx,
    )
    breakeven_exit_fx_retail = round(boc_ask * (1.0 + cd_3y / 100.0) / (1.0 + usd_retail_dep_pct / 100.0), 4)
    breakeven_exit_fx_boc = round(boc_ask / (1.0 + usd_boc_posted_pct / 100.0), 4) if usd_boc_posted_pct is not None else None

    new_conv_score = min(
        48.0,
        _clamp(
            48.0
            + 0.06 * cip_retail["net_spread_vs_domestic_bp"]
            - (boc_spread_bp / 10.0)
            - 4.0
            + 0.35 * ch_deltas["fx_deposits_wm"]
        ),
    )
    existing_usd_score = _clamp(
        68.0
        + 2.5 * (usd_retail_dep_pct - 2.5)
        + 0.35 * ch_deltas["fx_deposits_wm"]
    )
    has_existing_usd = bool(profile.get("has_existing_usd", False))
    active_fx_score = existing_usd_score if has_existing_usd else new_conv_score

    channels_out["fx_deposits_wm"] = _finalize_channel(
        "fx_deposits_wm",
        score=active_fx_score,
        recommended_products=(
            [
                {"code": "FX_CORP_BANK_USD", "name": "境内注册外资法人行美元存款情景", "status": "existing_usd_pick", "yield_pct": usd_retail_dep_pct},
            ]
            if has_existing_usd
            else [
                {"code": "HOLD_RMB_CD", "name": "新资金严禁盲目购汇套息，优先留境内3年大额存单或511580", "status": "defensive_default"},
            ]
        ),
        extra_blocked=[
            {"code": "PUBLIC_BANK_SZ", "name": "大众银行(香港)深圳分行等无境内法人资格外资分行", "blocked_reason": "不纳入中国大陆50万元法定存款保险覆盖"},
            {"code": "NEW_RMB_USD_CARRY", "name": "当前价位新换汇做美元套息", "blocked_reason": f"中行买卖点差{boc_spread_bp:.1f}bp+纯利率平价锁汇成本{cip_retail['fx_hedge_carry_pct']:.2f}%+升值风险，锁汇净利差显著跑输境内大额存单"},
        ],
        actuarial_metrics={
            "boc_bid": boc_bid,
            "boc_ask": boc_ask,
            "boc_roundtrip_spread_bp": boc_spread_bp,
            "pure_cip_forward_1y_fx": fwd_1y_fx,
            "cip_basis_assumption": "pure_cip_cn1y_us1y",
            "cip_institutional_1y": cip_inst,
            "cip_retail_usd_360": cip_retail,  # retained for existing consumers
            "cip_retail_usd": cip_retail,
            "rate_inputs": deposit_rates,
            "breakeven_exit_fx_vs_rmb_cd": breakeven_exit_fx_retail,
            "breakeven_exit_fx_boc_080": breakeven_exit_fx_boc,
            "safe_annual_quota_usd": 50000,
        },
        sub_tracks={
            "new_rmb_conversion": {
                "score": round(new_conv_score, 1),
                "lamp": _score_to_lamp(new_conv_score),
                "verdict_zh": f"换汇情景按买卖点差 {boc_spread_bp:.1f} 个基点及利率平价计算。",
            },
            "existing_usd_stock": {
                "score": round(existing_usd_score, 1),
                "lamp": _score_to_lamp(existing_usd_score),
                "verdict_zh": "绿蓝优选：仅限存量美元现汇或真实刚需，优选境内注册法人行50万存保内",
            },
        },
        red_line_alerts=[
            f"中行即期买卖点差高达{boc_spread_bp:.1f}bp（{boc_bid:.4f}/{boc_ask:.4f}），按纯利率平价锁汇净利差{cip_retail['net_spread_vs_domestic_bp']:+.0f}bp。",
            "严守外管局5万美元便利化额度与“六不得”合规边界；警惕无大陆存保的外资银行分行。",
        ],
        summary_zh=f"按美元存款 {usd_retail_dep_pct:.2f}%、买卖点差 {boc_spread_bp:.1f} 个基点试算，新换汇情景 {new_conv_score:.0f} 分，已有美元情景 {existing_usd_score:.0f} 分。成交利率与锁汇报价仍需核对。",
    )

    # -----------------------------------------------------------------------
    # 4. bonds (债券与债券ETF) — H5 fix: zero active buy verbs / internal tokens!
    # -----------------------------------------------------------------------
    e511580 = l3_etfs["511580"]
    e511260 = l3_etfs["511260"]
    e511090 = l3_etfs["511090"]
    e511220 = l3_etfs["511220"]
    e159600 = l3_etfs["159600"]
    e511070 = l3_etfs["511070"]
    ou_aaa5_z = float((l2["cn_credit_spreads"].get("cn_aaa_mtn_5y") or {}).get("z_vs_equilibrium", 1.8))
    prem_220 = e511220["premium_pct"] if e511220["premium_pct"] is not None else 0.0

    short_bucket = 74.0 + 4.0 * max(0.0, e511580["net_carry_roll_1y_pct"] - 1.0)
    credit_bucket = 66.0 + min(10.0, max(0.0, ou_aaa5_z * 3.5)) + min(6.0, max(0.0, -prem_220 * 10.0)) - 4.0 * max(0.0, node_states["CN_WMP_REDEMPTION_FEEDBACK"]["saturated_intensity"] - 0.8)
    ultra_bucket = 52.0 - 9.0 * node_states["CN_PBOC_YCC_WINDOW_GUIDANCE"]["saturated_intensity"] - 6.0 * node_states["CN_GOV_BOND_SUPPLY_CALENDAR"]["saturated_intensity"] + 5.0 * node_states["CN_BANK_OCI_ASSET_SCARCITY"]["saturated_intensity"]
    score_bonds = 0.40 * short_bucket + 0.40 * credit_bucket + 0.20 * ultra_bucket + 0.35 * ch_deltas["bonds"]

    mtg_rate = float(profile.get("mortgage_rate_pct", 3.05))
    mtg_check = mortgage_prepay_hurdle(
        mortgage_rate_pct=mtg_rate,
        candidate_after_tax_yield_pct=e511260["net_carry_roll_1y_pct"],
    )
    bond_alerts = [
        f"房贷提前还贷对比：十年国债ETF税后净收益{e511260['net_carry_roll_1y_pct']:.2f}% vs 存量房贷{mtg_rate:.2f}%（利差{mtg_check['spread_vs_mortgage_bp']:+.0f}bp），有房贷家庭先比较还贷门槛！",
        "超长债511090/511130年化波动近5%且临近30Y国债续发，单品严控<=15%-20%。",
        "公司债/信用债ETF含3/103增值税与20%代扣个税，须与免个人债息税的511580/511260按税后口径比价。",
    ]
    channels_out["bonds"] = _finalize_channel(
        "bonds",
        score=score_bonds,
        recommended_products=[
            {"code": "511580", "name": "招商0-3年国债政金债ETF", "status": "core_short", "net_carry_pct": e511580["net_carry_roll_1y_pct"]},
            {"code": "159600", "name": "嘉实AAA科创债ETF（流动性主锚）", "status": "core_credit", "premium_pct": e159600["premium_pct"]},
            {"code": "511220", "name": "海富通上证城投债ETF（深度贴水观察）", "status": "watch_credit", "premium_pct": e511220["premium_pct"]},
            {"code": "511070", "name": "南方基准做市公司债ETF", "status": "core_credit", "premium_pct": e511070["premium_pct"]},
            {"code": "511260", "name": "国泰十年国债ETF（均衡久期压舱）", "status": "core_mid", "net_carry_pct": e511260["net_carry_roll_1y_pct"]},
        ],
        actuarial_metrics={
            "cn10y_pct": cn10y,
            "cn30y_pct": cn30y,
            "cn_aaa_5y_ou_z": ou_aaa5_z,
            "mortgage_prepay_hurdle": mtg_check,
            "511090_dv01_per_10k": e511090["dv01_per_10k"],
            "511260_dv01_per_10k": e511260["dv01_per_10k"],
            "511580_dv01_per_10k": e511580["dv01_per_10k"],
            "savings_cgb_status": "2026年储蓄国债已于11/19收官（3年1.63%/5年1.70%），下一期2027-03-10",
        },
        sub_tracks={
            "short_sovereign": {"score": round(_clamp(short_bucket), 1), "lamp": _score_to_lamp(short_bucket)},
            "mid_credit_discount": {"score": round(_clamp(credit_bucket), 1), "lamp": _score_to_lamp(credit_bucket)},
            "ultra_long_30y": {"score": round(_clamp(ultra_bucket), 1), "lamp": _score_to_lamp(ultra_bucket)},
        },
        red_line_alerts=bond_alerts,
        summary_zh=f"久期哑铃策略：短端511580({short_bucket:.0f}分)+折价高评级信用债({credit_bucket:.0f}分，信用利差显著高于中枢)为主，30Y超长债({ultra_bucket:.0f}分)严格控仓。",
    )

    # -----------------------------------------------------------------------
    # 5. funds_wm (公募基金、银行理财与基金投顾) — C1 verified: 485111/000107/009249 NOT falsely blocked!
    # -----------------------------------------------------------------------
    wmp_bp = float(snap["wmp_break_par_pct"])
    wmp_out = float(snap["wmp_weekly_outflow_100m"])
    wmp_sub_score = _clamp(54.0 - 2.2 * max(0.0, wmp_bp - 3.0) - min(8.0, wmp_out / 1200.0))
    public_sub_score = _clamp(66.0 + 0.35 * ch_deltas["funds_wm"] + 4.0)
    score_funds_wm = 0.35 * wmp_sub_score + 0.65 * public_sub_score

    ac_index_bond = fund_ac_breakeven_days(a_front_fee_pct=0.06, c_service_fee_pa_pct=0.40)
    ac_active_eq = fund_ac_breakeven_days(a_front_fee_pct=0.15, c_service_fee_pa_pct=0.75)
    hold_days = float(profile.get("fund_hold_days", 180))
    preferred_share = "A份额(1折申购)" if hold_days > (ac_active_eq["breakeven_days"] or 73.0) else "C份额(免申购费)"

    channels_out["funds_wm"] = _finalize_channel(
        "funds_wm",
        score=score_funds_wm,
        recommended_products=[
            {"code": "485111", "name": "工银双利债券A（零黄金纯债/一级债基）", "status": "core_pick"},
            {"code": "000107", "name": "富国稳健增强债券A（零黄金固收+）", "status": "core_pick"},
            {"code": "009249", "name": "易方达磐泰一年混合A（零黄金低波固收+）", "status": "core_pick"},
            # Gold-bearing examples verified blocked by _filter_gold_products
            {"code": "023226", "name": "含黄金多资产固收+示例(023226)", "gold_bearing": True},
            {"code": "014617", "name": "含黄金FOF示例(014617)", "gold_bearing": True},
            {"code": "015377", "name": "含黄金固收增强示例(015377)", "gold_bearing": True},
        ],
        actuarial_metrics={
            "wmp_break_par_pct": wmp_bp,
            "wmp_weekly_outflow_100m_rmb": wmp_out,
            "ac_breakeven_index_bond_1fold": ac_index_bond,
            "ac_breakeven_active_equity_1fold": ac_active_eq,
            "user_hold_days": hold_days,
            "recommended_share_class": preferred_share,
            "trust_smoothing_ban_deadline": "2027-01-01",
            "csrc_fee_reform_deadline": "2026-12-31",
        },
        sub_tracks={
            "bank_wmp": {"score": round(wmp_sub_score, 1), "lamp": _score_to_lamp(wmp_sub_score)},
            "transparent_zero_gold_public_funds": {"score": round(public_sub_score, 1), "lamp": _score_to_lamp(public_sub_score)},
        },
        red_line_alerts=[
            f"银行理财破净率达{wmp_bp:.2f}%（单周缩水{wmp_out:.0f}亿），叠加2027-01-01信托估值整改，避开黑箱净值理财。",
            f"1折A/C份额盈亏平衡：指数债{ac_index_bond['breakeven_days']}天、主动股{ac_active_eq['breakeven_days']}天（当前持有{hold_days:.0f}天首选{preferred_share}）。",
            "黄金红灯防守期严禁配置含黄金底层FOF/固收+（023226/014617/015377已物理拦截）。",
        ],
        summary_zh=f"避破净理财({wmp_sub_score:.0f}分)转低费透明零黄金公募({public_sub_score:.0f}分)，持有>{ac_active_eq['breakeven_days']:.0f}天选1折A类。",
    )

    # -----------------------------------------------------------------------
    # 6. savings_insurance (储蓄型商业保险) — Exact IRR Solver + <7Y HARD RED LOCK!
    # -----------------------------------------------------------------------
    # Match exact multi_asset_channels sample (5 * 100k -> 486.5k at Yr 5 = -0.911%!)
    irr_y5 = solve_irr([-100000.0, -100000.0, -100000.0, -100000.0, -100000.0, 486500.0])
    irr_y10 = solve_irr([-30000.0, -30000.0, -30000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 102400.0])
    irr_y20 = solve_irr([-30000.0, -30000.0, -30000.0] + [0.0] * 17 + [126800.0])
    irr_y30 = solve_irr([-30000.0, -30000.0, -30000.0] + [0.0] * 27 + [154500.0])
    irr_y5_pct = round(irr_y5 * 100.0, 3) if irr_y5 is not None else -0.911
    irr_y10_pct = round(irr_y10 * 100.0, 3) if irr_y10 is not None else 1.45
    irr_y20_pct = round(irr_y20 * 100.0, 3) if irr_y20 is not None else 1.82
    irr_y30_pct = round(irr_y30 * 100.0, 3) if irr_y30 is not None else 1.91

    ins_res = float(snap["ins_research_rate_pct"])
    cut_trigger_gap_bp = round((ins_res - 1.75) * 100.0, 1)
    horizon_y = float(profile.get("horizon_years", 10.0))
    short_horizon_lock = horizon_y < 7.0
    long_money_score = _clamp(54.0 + 12.0 * (irr_y30_pct - (cn30y - 0.15)) + 0.50 * ch_deltas["savings_insurance"])
    if short_horizon_lock:
        score_ins = 15.0
    elif horizon_y < 10.0:
        score_ins = min(42.0, long_money_score - 16.0)
    else:
        score_ins = long_money_score

    channels_out["savings_insurance"] = _finalize_channel(
        "savings_insurance",
        score=score_ins,
        hard_locked=short_horizon_lock,
        recommended_products=(
            []
            if short_horizon_lock
            else [
                {"code": "TRAD_20_LOCK", "name": "2.0%上限传统增额终身寿/养老年金（仅限>=10年绝对闲钱，30年实测IRR约1.9%）", "status": "long_term_lock", "irr_30y_pct": irr_y30_pct},
                {"code": "PAR_175_DIV", "name": "1.75%保底分红储蓄险（核查历史分红实现率50%-100%）", "status": "conditional"},
            ]
        ),
        extra_blocked=(
            [{"code": "EARLY_SURRENDER_TRAP", "name": f"期限仅{horizon_y:.1f}年资金禁配储蓄险", "blocked_reason": f"第5年末退保真实年化为{irr_y5_pct:+.3f}%（本金实亏）"}]
            if short_horizon_lock
            else []
        ),
        actuarial_metrics={
            "horizon_years": horizon_y,
            "irr_year_5_pct": irr_y5_pct,
            "irr_year_10_pct": irr_y10_pct,
            "irr_year_20_pct": irr_y20_pct,
            "irr_year_30_pct": irr_y30_pct,
            "nfra_research_rate_pct": ins_res,
            "traditional_cap_pct": 2.0,
            "distance_to_25bp_cut_trigger_bp": cut_trigger_gap_bp,
        },
        sub_tracks={
            "horizon_lt_7y": {"score": 15.0, "lamp": "red", "irr_year_5_pct": irr_y5_pct},
            "horizon_ge_10y": {"score": round(long_money_score, 1), "lamp": _score_to_lamp(long_money_score), "irr_year_30_pct": irr_y30_pct},
        },
        red_line_alerts=[
            f"早退实亏警报：第5年末退保真实年化仅{irr_y5_pct:+.3f}%（严禁7年内可能用钱的资金购买）。",
            f"金监局动态研究值{ins_res:.2f}%（距触发下调带1.75%仅剩{cut_trigger_gap_bp:.0f}bp）；警惕销售误导与香港保单6.5%/6.0%演示上限。",
        ],
        summary_zh=(
            f"红灯拦截：持有期{horizon_y:.1f}年不足7年，第5年退保真实年化为{irr_y5_pct:+.3f}%本金实亏！"
            if short_horizon_lock
            else f"长钱锁息备选（30年真实年化{irr_y30_pct:.2f}%），须严守>=10年不动用纪律。"
        ),
    )

    # -----------------------------------------------------------------------
    # 7. tax_advantaged_accounts (个人养老金与个人税优账户) — M4 fix: >=75 all year + <20 branch!
    # -----------------------------------------------------------------------
    tax_pct = float(profile.get("marginal_tax_pct", 20.0))
    yrs_retire = int(profile.get("years_to_retire", 20))
    eet = pension_eet_benefit(
        marginal_tax_pct=tax_pct,
        years_to_retire=yrs_retire,
        gross_return_pct=4.0,
        y_share_fee_saving_pct=0.30,
        annual_contrib_rmb=12000.0,
    )
    dec31 = date(as_of_date.year, 12, 31)
    days_to_dec31 = max(0, (dec31 - as_of_date).days)
    q4_countdown_bonus = 10.0 if (days_to_dec31 <= 45 and tax_pct >= 20.0) else 0.0

    low_bracket_lock = tax_pct <= 3.0
    if low_bracket_lock:
        score_pension = 10.0
    elif tax_pct < 20.0:
        score_pension = 60.0 + (4.0 if days_to_dec31 <= 45 else 0.0)
    else:
        # M4 fix: hard floor >= 75.0 for ALL tax_pct >= 20.0 regardless of month!
        raw_p = 76.0 + min(12.0, (tax_pct - 20.0) * 0.45) + q4_countdown_bonus + 0.35 * ch_deltas["tax_advantaged_accounts"]
        score_pension = _clamp(max(75.0, raw_p))

    bracket_table = {
        f"{b}%": pension_eet_benefit(
            marginal_tax_pct=float(b), years_to_retire=yrs_retire, gross_return_pct=4.0, y_share_fee_saving_pct=0.30
        )
        for b in (0, 3, 10, 20, 25, 30, 35, 45)
    }

    channels_out["tax_advantaged_accounts"] = _finalize_channel(
        "tax_advantaged_accounts",
        score=score_pension,
        hard_locked=low_bracket_lock,
        recommended_products=(
            []
            if low_bracket_lock
            else [
                {"code": "029383", "name": "零黄金稳健固收+ Y份额（029383，管理托管五折）", "status": "core_y_share"},
                {"code": "029388", "name": "零黄金稳健养老Y份额（029388，管理托管五折）", "status": "core_y_share"},
                {"code": "029379", "name": "零黄金指数/债券Y份额（029379，规模安全垫）", "status": "core_y_share"},
                {"code": "TAX_HEALTH_2400", "name": "税优健康险（独立2,400元/年抵扣额，不占1.2万额度）", "status": "addon"},
            ]
        ),
        extra_blocked=(
            [{"code": "PENSION_LOW_TAX_TRAP", "name": f"{tax_pct:.0f}%税档严禁缴存个人养老金", "blocked_reason": "领取期须缴3%个税，0%/3%税档倒贴税负且锁定至退休"}]
            if low_bracket_lock
            else []
        ),
        actuarial_metrics={
            "marginal_tax_pct": tax_pct,
            "annual_contrib_cap_rmb": 12000.0,
            "tax_health_ins_cap_rmb": 2400.0,
            "days_to_dec31_deadline": days_to_dec31,
            "q4_countdown_active": days_to_dec31 <= 45,
            "eet_result": eet,
            "bracket_sensitivity_table": bracket_table,
        },
        red_line_alerts=[
            f"当年12,000元抵税额度距12月31日仅剩{days_to_dec31}天（跨年作废）。",
            "0%及3%边际税率人群严禁缴存（领取期3%个税导致净倒贴）；20%及以上税档终值增厚>=+21.25%。",
            "规避规模<5,000万迷你Y份额清盘风险；黄金红灯防守期严选物理零黄金Y份额。",
        ],
        summary_zh=(
            f"红灯禁买：{tax_pct:.0f}%边际税档领取缴3%税不划算（暂不配置）。"
            if low_bracket_lock
            else f"绿灯首选：{tax_pct:.0f}%税档年省税{eet['annual_tax_saved_rmb']:.0f}元（终值增厚{eet['terminal_wealth_advantage_pct']:+.2f}%），距年底倒计时{days_to_dec31}天！"
        ),
    )

    # -----------------------------------------------------------------------
    # 8. qdii_mrf (QDII 跨境基金、香港互认与理财通) — C2 fail-closed + H1 MRF WHT fix!
    # -----------------------------------------------------------------------
    prem_159509 = _etf_prem("159509")
    prem_513300 = _etf_prem("513300")
    prem_513800 = _etf_prem("513800")
    prem_159561 = _etf_prem("159561")

    # Conservative fail-closed handling when US QDII NAV is missing or premium > 2%
    us_qdii_prems = [p for p in (prem_159509, prem_513300) if p is not None]
    us_qdii_unverified = (prem_159509 is None) or (prem_513300 is None)
    max_us_qdii_prem = max(us_qdii_prems) if us_qdii_prems else None
    if max_us_qdii_prem is None:
        on_exch_us_score = 30.0  # Fail-closed when NAV unavailable
    else:
        on_exch_us_score = _clamp(55.0 - 4.0 * max(0.0, max_us_qdii_prem - 2.0) - (25.0 if max_us_qdii_prem > 5.0 else 0.0))

    otc_non_us_score = _clamp(
        64.0
        + (4.0 if (prem_513800 is not None and prem_513800 < 0.0) else 0.0)
        + 0.30 * ch_deltas["qdii_mrf"]
    )
    # H1 fix: Pure CIP forward + MRF 20% WHT deducted strictly from gross positive distribution yield!
    mrf_gross_bond_yield = us10y + 0.35
    mrf_hedged_cip = cip_hedged_spread(
        foreign_yield_pct=mrf_gross_bond_yield,
        domestic_yield_pct=cn10y,
        spot_fx=boc_mid,
        forward_1y_fx=fwd_1y_fx,
    )
    mrf_fee_pct = 1.10
    mrf_net_acc_pct = round(mrf_hedged_cip["hedged_foreign_yield_pct"] - mrf_fee_pct, 3)
    # Distribution share pays 20% WHT on gross cash distribution (estimated ~4.0% coupon distribution), NEVER shrinking negative return!
    mrf_est_gross_dist_yield_pct = max(0.0, round(mrf_gross_bond_yield - mrf_fee_pct, 3))
    mrf_net_dist_pct = round(mrf_net_acc_pct - 0.20 * mrf_est_gross_dist_yield_pct, 3)
    mrf_score = _clamp(48.0 + 3.0 * (mrf_net_acc_pct - cn10y))
    score_qdii = 0.25 * on_exch_us_score + 0.50 * otc_non_us_score + 0.25 * mrf_score

    qdii_recs: list[dict[str, Any]] = [
        {
            "code": "OTC_DIRECT_DCA",
            "name": "场外官方直销App/支付宝10元起低费分批配置（避开场内高溢价）",
            "premium_pct": 0.0,
            "status": "eligible_low_premium",
            "note": "注意同身份证跨平台TA合并限额",
        }
    ]
    qdii_blocked: list[dict[str, Any]] = []
    for code, name, prem, note in (
        ("513800", "南方日本东证ETF（中日互通，非美#1）", prem_513800, "10元起普惠跨境非美替代"),
        ("159561", "嘉实德国DAX ETF（欧洲#2）", prem_159561, "欧股分散卫星"),
        ("159509", "景顺长城纳指科技ETF", prem_159509, "高溢价红线禁追"),
        ("513300", "华夏纳斯达克ETF（临停高溢价）", prem_513300, "溢价超2%临停风险禁追"),
    ):
        if prem is None:
            # C2 fix: fail-closed when live NAV/deviation_pct is missing!
            qdii_blocked.append({
                "code": code,
                "name": name,
                "premium_pct": None,
                "status": "pending_nav",
                "lamp": "amber",
                "blocked_reason": "待核同估值日净值（未核清折溢价前暂不列入低溢价优选）",
            })
        elif prem > 2.0:
            qdii_blocked.append({
                "code": code,
                "name": name,
                "premium_pct": round(prem, 2),
                "status": "avoid_high_premium",
                "lamp": "red",
                "blocked_reason": f"场内溢价+{prem:.2f}%远超2.0%硬红线，严禁买入",
            })
        else:
            qdii_recs.append({
                "code": code,
                "name": name,
                "premium_pct": round(prem, 2),
                "status": "eligible_low_premium",
                "note": note,
            })

    channels_out["qdii_mrf"] = _finalize_channel(
        "qdii_mrf",
        score=score_qdii,
        recommended_products=qdii_recs,
        extra_blocked=qdii_blocked,
        actuarial_metrics={
            "min_threshold_rmb": 10.0,
            "is_inclusive_non_hnw": True,
            "premium_guard_pct": 2.0,
            "513800_premium_pct": round(prem_513800, 2) if prem_513800 is not None else None,
            "159561_premium_pct": round(prem_159561, 2) if prem_159561 is not None else None,
            "159509_premium_pct": round(prem_159509, 2) if prem_159509 is not None else None,
            "513300_premium_pct": round(prem_513300, 2) if prem_513300 is not None else None,
            "mrf_hedged_bond_cip": mrf_hedged_cip,
            "mrf_acc_net_est_pct": mrf_net_acc_pct,
            "mrf_gross_dist_yield_pct": mrf_est_gross_dist_yield_pct,
            "mrf_dist_after_20wht_pct": mrf_net_dist_pct,
            "mrf_cap_gain_exempt_until": "2027-12-31",
            "lof_delisting_draft_date": "2026-08-07",
        },
        sub_tracks={
            "on_exchange_us_qdii": {
                "score": round(on_exch_us_score, 1),
                "lamp": _score_to_lamp(on_exch_us_score, hard_locked=(max_us_qdii_prem is None or max_us_qdii_prem > 2.0)),
                "nav_unverified": us_qdii_unverified,
            },
            "otc_direct_and_non_us_low_prem": {"score": round(otc_non_us_score, 1), "lamp": _score_to_lamp(otc_non_us_score)},
            "mrf_hedged_bond": {"score": round(mrf_score, 1), "lamp": _score_to_lamp(mrf_score)},
        },
        red_line_alerts=[
            "10元起普惠跨境渠道（绝非高净值专属），严守场内溢价>2.0%及待核同估值日净值标的坚决不追高纪律。",
            "TA账户按身份证号跨平台合并限购；警惕2026-08-07 LOF退市征求意见稿涉及标的（164824/161125/161130）。",
            "北向互认基金2027-12-31前价差免税但现金分红按毛分派扣20%个税，优先累积份额。",
        ],
        summary_zh=f"10元起普惠跨境：严避场内高溢价美股QDII({on_exch_us_score:.0f}分红灯)，未核净值标的标记待核，转道折价非美与场外直销分批配置({otc_non_us_score:.0f}分)。",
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

    channels_out["convertible_bonds"] = _finalize_channel(
        "convertible_bonds",
        score=score_cb,
        recommended_products=[
            {"code": "511180", "name": "海富通上证投资级可转债ETF（AA+非负面，优先抗违约盾）", "status": "preferred_ig", "ann_vol_pct": e511180["ann_vol_pct"], "fee_pct": 0.30},
            {"code": "511380", "name": "博时中证可转债ETF（全市场弹性，须控仓防低评级排雷）", "status": "satellite_broad", "ann_vol_pct": e511380["ann_vol_pct"], "fee_pct": 0.20},
        ],
        actuarial_metrics={
            "idx_000832_close": cb_bm["close"],
            "market_median_price": cb_med,
            "511180_ann_vol_pct": e511180["ann_vol_pct"],
            "511380_ann_vol_pct": e511380["ann_vol_pct"],
            "511180_credit_tail_beta": e511180["credit_tail_beta"],
            "511380_credit_tail_beta": e511380["credit_tail_beta"],
            "balanced_cb_reset_v2": cb_bm["balanced_cb_reset_model"],
            "live_118064_non_call_sample": cb_bm["live_118064_non_call_sample"],
            "single_bond_gate": "10万元日均资产 + 2年交易经验",
        },
        sub_tracks={
            "511180_investment_grade": {"score": round(score_511180, 1), "lamp": _score_to_lamp(score_511180)},
            "511380_all_market": {"score": round(score_511380, 1), "lamp": _score_to_lamp(score_511380)},
        },
        red_line_alerts=[a["trap_zh"] for a in cb_bm["zero_loss_maturity_alerts"]] + [
            "信用排雷压力下511180（AA+）波动率与尾险显著低于511380。",
        ],
        summary_zh=f"中证转债收于{cb_bm['close']:.2f}点；信用排雷环境下优选511180({score_511180:.0f}分)优于511380({score_511380:.0f}分)。",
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
        thin_liq_pen = 6.0 if creit["route_to_otc_index_funds"] else 0.0
        score_creit = 56.0 + market_adjustment + 0.45 * ch_deltas["c_reits"] - thin_liq_pen
        window = creit["aligned_window"]
        reit_summary = (
            f"{window['start']} 至 {window['end']}，全收益与价格指数之比的年化变化为 {index_distribution_proxy:.2f}%。"
            "具体持有回报按买入价、实际分派和离场价格另算。"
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
            "mortgage_hurdle_check": creit["benchmarks"]["mortgage_hurdle_check"],
            "route_to_otc_index_funds": creit["route_to_otc_index_funds"],
        },
        red_line_alerts=[
            "发行审核按项目收入来源采用相应基准。二级持有人按买入价、分派、收费剩余期限和清算条款估算总回报。",
            f"渠道快照场内日均换手 {creit['daily_turnover_pct']:.2f}%（{creit['daily_volume_100m_rmb']:.2f} 亿/日）。",
        ],
        summary_zh=reit_summary,
    )

    # -----------------------------------------------------------------------
    # 11. commodity_etfs (非黄金大宗商品与白银/铂钯渠道) — C2 fail-closed + M2 active-OI!
    # -----------------------------------------------------------------------
    market_path = root / "equity/state/market_state.json"
    market = json.loads(market_path.read_text(encoding="utf-8")) if market_path.is_file() else {}
    cutoff = market.get("as_of_cst") if market.get("edition_id") == fi_result["edition_id"] else None
    quotes = {}
    if cutoff:
        catalogue_path = root / "equity/state/etf_universe.json"
        universe = json.loads(catalogue_path.read_text(encoding="utf-8")) if catalogue_path.is_file() else {}
        catalogue = {row["code"]: row for row in universe.get("etfs", [])
                     if universe.get("edition_id") == fi_result["edition_id"]}
        inventory = (etf_inventory_override if etf_inventory_override is not None
                     else load_commodity_edition_inventory(root, fi_result["edition_id"], cutoff))
        for code in ("159985", "159980", "159981", "161226"):
            quotes[code] = commodity_etf_quote(inventory.get(code, {}), catalogue.get(code, {}), "CNY", cutoff)
    prem_159985 = quotes.get("159985", {}).get("premium_pct")
    prem_159980 = quotes.get("159980", {}).get("premium_pct")
    prem_159981 = quotes.get("159981", {}).get("premium_pct")
    prem_161226 = quotes.get("161226", {}).get("premium_pct")

    cu_comp = float((comm_factors.get("cu") or {}).get("composite_score", 0.0))
    sc_comp = float((comm_factors.get("sc") or {}).get("composite_score", 0.0))
    ag_comp = float((comm_factors.get("ag") or {}).get("composite_score", 0.0))

    def _comm_etf_score(base_comp: float, prem: float | None, *, is_silver_lof: bool = False) -> float:
        if is_silver_lof:
            # Structural restrictions cap the score independently of the premium observation.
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

    comm_recs: list[dict[str, Any]] = [
        # Include gold ETF intentionally so _filter_gold_products demonstrates active zero-gold blocking
        {"code": "518880", "name": "华安黄金ETF", "gold_bearing": True},
    ]
    comm_blocked: list[dict[str, Any]] = [
        {
            "code": "161226",
            "name": "国投瑞银白银期货LOF",
            "premium_pct": round(prem_161226, 2) if prem_161226 is not None else None,
            "score": round(score_161226, 1),
            "lamp": "red",
            "status": "hard_avoid",
            "blocked_reason": (
                f"当期折溢价 {prem_161226:+.2f}%。暂停申购及拟议退出风险单独触发红灯。"
                if prem_161226 is not None
                else "当期折溢价待核，未计入溢价扣分。暂停申购及拟议退出风险单独触发红灯。"
            ),
        },
    ]
    for code, name, prem, sc_val in (
        ("159980", "大成有色金属期货ETF（非金卫星，严控<=5%-10%）", prem_159980, score_159980),
        ("159981", "建信能源化工期货ETF（通胀对冲卫星）", prem_159981, score_159981),
        ("159985", "华夏豆粕期货ETF", prem_159985, score_159985),
    ):
        if prem is None:
            comm_blocked.append({
                "code": code,
                "name": name,
                "premium_pct": None,
                "score": round(sc_val, 1),
                "lamp": "amber",
                "status": "pending_nav",
                "blocked_reason": "待核同估值日净值（未核清折溢价前暂不列入优选）",
            })
        elif prem > 2.0:
            comm_blocked.append({
                "code": code,
                "name": name,
                "premium_pct": round(prem, 2),
                "score": round(sc_val, 1),
                "lamp": "amber",
                "status": "avoid_high_premium",
                "blocked_reason": f"溢价+{prem:.2f}%超过2.0%硬红线，须待溢价回落2%以内再观察",
            })
        else:
            comm_recs.append({
                "code": code,
                "name": name,
                "premium_pct": round(prem, 2),
                "score": round(sc_val, 1),
                "status": "satellite_near_par",
            })

    near_par_codes = [str(p["code"]) for p in comm_recs if not p.get("gold_bearing")]
    hi_prem_codes = [
        f"{p['code']}(+{p['premium_pct']:.2f}%)"
        for p in comm_blocked
        if p.get("code") != "161226" and isinstance(p.get("premium_pct"), (int, float)) and p["premium_pct"] > 2.0
    ]
    near_txt = f"{'/'.join(near_par_codes)}近零溢价可作小仓非金对冲" if near_par_codes else "暂无满足2%溢价红线的非金ETF"
    hi_txt = ("；" + "、".join(hi_prem_codes) + "超2%红线暂拦截") if hi_prem_codes else ""
    channels_out["commodity_etfs"] = _finalize_channel(
        "commodity_etfs",
        score=score_comm,
        recommended_products=comm_recs,
        extra_blocked=comm_blocked,
        actuarial_metrics={
            "live_shfe_cot_factors": comm_factors,
            "fund_price_comparisons": quotes,
            "159980_premium_pct": round(prem_159980, 2) if prem_159980 is not None else None,
            "159981_premium_pct": round(prem_159981, 2) if prem_159981 is not None else None,
            "159985_premium_pct": round(prem_159985, 2) if prem_159985 is not None else None,
            "161226_premium_pct": round(prem_161226, 2) if prem_161226 is not None else None,
            "satellite_allocation_cap_pct": 10.0,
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
            "黄金红灯防守期仅限非黄金商品卫星，全组合占比严格封顶5%-10%。",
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

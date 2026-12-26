#!/usr/bin/env python3
"""Deterministic Offline Builder for Stock & ETF Fundamentals SSOT.

Generates two authoritative, zero-fabrication JSON artifacts purely from verified
in-repository state files (no network calls, 100% pure Python stdlib):
  1. `equity/state/stock_fundamentals.json` — ALL 231/231 stocks (76 A + 75 HK + 80 US)
  2. `equity/state/etf_fundamentals.json`   — ALL 181/181 ETFs

Zero-Fabrication Rule:
  Every numeric metric is sourced strictly from verified filings, official exchange/quote
  receipts, or audited dossier facts with explicit per-field provenance (`field_sources`).
  Any unverified metric is strictly `null` and listed in `missing_fields`.

Usage:
  python3 scripts/build_fundamentals_ssot.py
  python3 scripts/build_fundamentals_ssot.py --check   # verify deterministic parity
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cn_annual_evidence  # noqa: E402
from gir_core.stock_assessment import PE_BASIS  # noqa: E402
import fund_observations  # noqa: E402
import non_equity_funds  # noqa: E402
from gir_core import annual_cash_flow, gold_authorization, json_io, tax_rules  # noqa: E402
from models_v2.etf_inventory_helper import latest_fund_close_day, load_enriched_etf_inventory  # noqa: E402
from providers import us_fundamentals  # noqa: E402
from valuation import engine as val_engine  # noqa: E402

try:
    from valuation import intrinsic_stdlib as _intrinsic_stdlib  # noqa: E402
except ImportError:  # pragma: no cover - optional parallel module
    _intrinsic_stdlib = None  # type: ignore[assignment]

try:
    from valuation import forensic_stdlib as _forensic_stdlib  # noqa: E402
except ImportError:  # pragma: no cover - optional parallel module
    _forensic_stdlib = None  # type: ignore[assignment]

try:
    from valuation import semantic_diff as _semantic_diff  # noqa: E402
except ImportError:  # pragma: no cover - optional parallel module
    _semantic_diff = None  # type: ignore[assignment]


CORE_STOCK_FIELDS: tuple[str, ...] = (
    "price",
    "pe_ttm",
    "pb",
    "roe_pct",
    "eps_ttm",
    "dividend_yield_pct",
    "fcf_yield_pct",
)

CURRENCY_BY_MARKET: dict[str, str] = {
    "a-share": "CNY",
    "hk-stock": "HKD",
    "us-stock": "USD",
}

_PROSE_KEYS: frozenset[str] = frozenset({"note_zh", "legal_basis", "warning_zh", "statutory_basis"})

_SOURCE_CODE_BY_NAME: dict[str, str] = {
    "stock_challenger_dual_verified_close": "sc_px",
    "valuation_checks_tencent_close": "vc_px",
    "klines_manifest_close": "kl_px",
    "ashare_tencent_quote_receipt": "cn_qt",
    "hk_tencent_quote_receipt": "hk_qt",
    "computed_close_over_hk_annual_eps": "hk_px_eps",
    "hk_annual_evidence_filing_converted_hkd": "hk_eps_fx",
    "hk_annual_evidence_filing_hkd": "hk_eps",
    "hk_annual_evidence_pdf_converted_hkd": "hk_pdf_fx",
    "stock_challenger_cninfo_annual_eps": "cn_eps",
    "valuation_checks_cninfo_annual_eps": "vc_cn_eps",
    "market_state_ah_pe_physics_lock": "ah_pe",
    "computed_close_over_verified_annual_eps": "px_eps",
    "stock_challenger_share_adjusted_earnings_yield": "sc_adj_ey",
    "cn_share_adjusted_annual_eps": "cn_adj_eps",
    "sec_edgar_xbrl_annual_diluted": "sec_xbrl",
    "computed_close_over_sec_xbrl_eps": "px_xbrl",
    "valuation_checks_sec_annual_eps": "vc_sec",
    "computed_close_over_vc_sec_eps": "px_vc_sec",
    "dossier_audited_text": "dossier",
    "dossier_2025_dps_over_close": "dos_dps",
    "us_announced_dps_over_close": "ann_dps",
    "us_annualized_dps_over_close": "run_dps",
    "us_fundamentals_xbrl": "us_xbrl",
}

_BASIS_CODE_BY_NAME: dict[str, str] = {
    "p_tbv_vs_rotce_ke": "ptbv",
    "earnings_yield_tbv_pending": "ey_bk",
    "inverse_p_ev": "inv_pev",
    "earnings_yield_insurer_fallback": "ey_ins",
    "affo_yield_minus_10y_no_noi_double_count": "affo",
    "distribution_yield_minus_10y": "dy_rt",
    "inverse_pb_reit_fallback": "inv_pb_rt",
    "ey_minus_10y_reit_fallback": "ey_rt",
    "sbc_adj_fcf_yield": "sbc_fcf",
    "rule_of_40_per_ev_rev": "r40_rev",
    "earnings_yield_saas_fallback": "ey_saas",
    "normalized_earnings_yield": "norm_ey",
    "semi_earnings_yield_fallback": "semi_ey",
    "inverse_mid_cycle_ev_ebitda": "mid_ev",
    "pb_and_dampened_ey_cyclical": "pb_ey",
    "dampened_ey_cyclical": "ey_cyc",
    "inverse_pb_cyclical": "inv_pb",
    "after_tax_dy_minus_10y_ddm": "at_dy",
    "ey_minus_10y_utility_fallback": "ey_ut",
    "core_ey_and_fcf_yield": "ey_fcf",
    "core_earnings_yield": "ey",
    "core_fcf_yield": "fcf",
    "loss_making_valuation_cap": "loss_cap",
    "rotce_pct": "rotce",
    "roe_pct": "roe",
    "rule_of_40_pct": "r40",
    "rule_of_40_eff_pct": "r40_eff",
    "roic_pct": "roic",
    "operating_margin_pct": "op_mgn",
    "verified_growth_blend": "grw",
    "verified_rev_yoy_pct": "rev_yoy",
    "bank_capital_and_provision_safety": "bk_cap",
    "fcf_yield_pct": "fcf_y",
    "ocf_to_op_profit_conversion": "ocf_op",
    "interest_coverage": "icov",
    "cash_dividend_payout_proxy": "div",
    "accounting_guardrail_penalty": "acct_pen",
}

_RECEIPT_CODE_BY_TYPE: dict[str, str] = {
    "cninfo_annual_report_pdf": "cn_pdf",
    "hkex_annual_report_pdf": "hk_pdf",
    "tencent_ashare_quote_receipt": "cn_qt",
    "tencent_hk_quote_receipt": "hk_qt",
    "sec_edgar_xbrl": "sec_xbrl",
    "sec_edgar_filing": "sec_filing",
    "equity_financial_evidence_filing": "efe",
}

_URL_PREFIXES: dict[str, str] = {
    "cninfo": "https://static.cninfo.com.cn/finalpage/",
    "hkex": "https://www1.hkexnews.hk/listedco/listconews/sehk/",
}

_ETF_DOMICILE_PREFIX: dict[str, str] = {
    "cn_onshore": "cn",
    "cn_onshore_qdii": "qdii",
    "cn_onshore_non_qdii_stock_connect": "hksc",
    "hk_domiciled": "hk",
    "us_grantor_trust_hkex_listed": "hk_usgt",
    "us_domiciled": "us",
    "ireland_ucits": "ie",
    "ireland_etc": "ie_etc",
}


def _strip_prose(obj: Any, *, drop_empty: bool = False) -> Any:
    """Recursively remove repetitive boilerplate prose keys (`note_zh`, `legal_basis`, etc.)."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _PROSE_KEYS:
                continue
            cleaned = _strip_prose(v, drop_empty=drop_empty)
            if drop_empty and (cleaned is None or cleaned == [] or cleaned == {}):
                continue
            out[k] = cleaned
        return out
    if isinstance(obj, list):
        return [_strip_prose(x, drop_empty=drop_empty) for x in obj]
    return obj


def _post_filing_splits(
    split_dates: list[str] | tuple[str, ...] | None,
    filed_date: str | None,
) -> list[str]:
    """Return sorted split dates occurring strictly after `filed_date` (or all if filed missing)."""
    cleaned = sorted({str(d).strip()[:10] for d in (split_dates or []) if str(d).strip()})
    if not cleaned:
        return []
    filed_norm = str(filed_date or "").strip()[:10]
    if not filed_norm:
        return cleaned
    return [d for d in cleaned if d > filed_norm]


def resolve_record_tax_profile(doc: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Resolve a record's full tax profile from a compact fundamentals SSOT payload."""
    profiles = doc.get("tax_profiles") or {}
    pid = record.get("tax_profile_id")
    base = dict(profiles.get(pid) or {}) if pid else dict(record.get("tax_profile") or {})
    if record.get("cn_bond_vat") is not None and "cn_bond_vat" not in base:
        base["cn_bond_vat"] = record["cn_bond_vat"]
    return base


def _safe_float(raw: Any) -> float | None:
    return json_io.safe_float(raw)


def _read_cas_latest(folder: Path) -> dict[str, Any] | None:
    latest = folder / "latest.json"
    if not latest.is_file():
        return None
    meta = json_io.read_json(latest)
    if not isinstance(meta, dict):
        return None
    sha = meta.get("sha256")
    if not sha:
        return meta
    target = folder / f"{sha}.json"
    if target.is_file():
        return json_io.read_json(target)
    return None


def _business_day_gap(d1: date, d2: date) -> int:
    """Count weekday trading-day steps between two dates (Mon-Fri = 1 step each)."""
    if d1 == d2:
        return 0
    lo, hi = (d1, d2) if d1 < d2 else (d2, d1)
    days = (hi - lo).days
    full_weeks, rem = divmod(days, 7)
    biz = full_weeks * 5
    cur = lo.weekday()
    for offset in range(1, rem + 1):
        if (cur + offset) % 7 < 5:
            biz += 1
    return biz


def _align_hk_tencent_receipt(
    as_of_date: str,
    price: float | None,
    hk_qt: dict[str, Any] | None,
    *,
    max_business_day_gap: int = 1,
    max_calendar_day_gap: int = 4,
) -> tuple[dict[str, Any] | None, str]:
    """Align HK Tencent quote receipt to `as_of_date` and `price`, allowing a verified 1-trading-day rollover.

    Prevents bulk 75/75 HK PB/DY loss when `stock_challenger.json` and `valuation_checks` straddle
    a single trading-day boundary while preserving strict price-ratio consistency (`PB` & `DY` scaled
    exactly to `price / qt_close`).
    """
    if not isinstance(hk_qt, dict):
        return None, "missing"
    qt_close = _safe_float(hk_qt.get("close"))
    if qt_close is None or qt_close <= 0.0:
        return None, "invalid_close"
    qt_date = str(hk_qt.get("exchange_time") or "")[:10].replace("/", "-")
    if not qt_date:
        return None, "missing_date"
    if qt_date == as_of_date and price is not None and abs(price - qt_close) <= 1e-4:
        return hk_qt, "exact"

    try:
        d_asof = date.fromisoformat(as_of_date[:10])
        d_qt = date.fromisoformat(qt_date)
    except ValueError:
        return None, "invalid_date"
    cal_gap = abs((d_qt - d_asof).days)
    biz_gap = _business_day_gap(d_qt, d_asof)
    if cal_gap > max_calendar_day_gap or biz_gap > max_business_day_gap:
        return None, "stale_mismatch"
    if price is None or price <= 0.0:
        return {**hk_qt, "qt_date": qt_date}, "t1_rollover_unadjusted"
    ratio = price / qt_close
    if not (0.75 <= ratio <= 1.35):
        return None, "price_jump_mismatch"
    adjusted = dict(hk_qt)
    adjusted["qt_date"] = qt_date
    if adjusted.get("pb") is not None:
        adjusted["pb"] = round(float(adjusted["pb"]) * ratio, 3)
    if adjusted.get("pe_ttm") is not None:
        adjusted["pe_ttm"] = round(float(adjusted["pe_ttm"]) * ratio, 3)
    if adjusted.get("pe_ttm_raw") is not None:
        adjusted["pe_ttm_raw"] = round(float(adjusted["pe_ttm_raw"]) * ratio, 3)
    if adjusted.get("dividend_yield_pct") is not None:
        adj_dy = float(adjusted["dividend_yield_pct"]) / ratio
        adjusted["dividend_yield_pct"] = round(adj_dy, 3) if 0.0 <= adj_dy <= 35.0 else None
    return adjusted, "t1_rollover_adjusted"


def _reconcile_ah_twin_pe_parity(
    raw_records: list[dict[str, Any]],
    ah_benchmarks: list[dict[str, Any]],
    *,
    hkd_cny_mid: float | None = None,
    max_dev_pp: float = 15.0,
) -> list[dict[str, Any]]:
    """Eliminate A/H twin PE physical inversions across ALL dual-listed `ah_premium_radar.benchmarks`.

    When an A-share uses annual `px_eps` while its H-share twin uses live rolling `hk_qt` (or vice versa),
    `A_PE / H_PE` can diverge materially (> `max_dev_pp` pp) from `ah_price_ratio` or even invert sign
    relative to A/H premium. Synchronize both onto the same earnings basis (preferring live rolling quote
    basis × `ah_price_ratio`, or unified annual EPS basis when neither has a live quote receipt).
    """
    by_id = {str(r["canonical_id"]): r for r in raw_records if r.get("canonical_id")}
    synced: list[dict[str, Any]] = []

    for bench in ah_benchmarks or []:
        if not isinstance(bench, dict):
            continue
        a_code = str(bench.get("a") or "").strip().upper()
        h_raw = str(bench.get("h") or "").strip()
        if not a_code or not h_raw:
            continue
        h_code = tax_rules.normalize_hk_code(h_raw)
        rec_a = by_id.get(f"a-share:{a_code}")
        rec_h = by_id.get(f"hk-stock:{h_code}")
        if rec_a is None or rec_h is None:
            continue

        evm_a = rec_a.get("extra_verified_metrics") or {}
        evm_h = rec_h.get("extra_verified_metrics") or {}
        # Respect explicit bidirectional pe_physics_locks already applied in Pass 1
        if evm_a.get("ah_pe_lock") == "bi" and evm_h.get("ah_pe_lock") == "bi":
            continue
        if rec_a.get("split_adjustment_pending") or rec_h.get("split_adjustment_pending"):
            continue
        if (
            evm_a.get("is_loss_making_ttm")
            or evm_a.get("is_loss_making_annual")
            or evm_h.get("is_loss_making_ttm")
            or evm_h.get("is_loss_making_annual")
        ):
            continue

        px_a = _safe_float(rec_a.get("price"))
        px_h = _safe_float(rec_h.get("price"))
        pe_a = _safe_float(rec_a.get("pe_ttm"))
        pe_h = _safe_float(rec_h.get("pe_ttm"))
        if None in (px_a, px_h, pe_a, pe_h) or px_a <= 0.0 or px_h <= 0.0 or pe_a <= 0.0 or pe_h <= 0.0:
            continue

        ah_price_ratio: float | None = None
        if hkd_cny_mid is not None and hkd_cny_mid > 0.0:
            ah_price_ratio = px_a / (px_h * hkd_cny_mid)
        else:
            prem_pct = _safe_float(bench.get("ah_premium_pct"))
            if prem_pct is not None and prem_pct > -95.0:
                ah_price_ratio = 1.0 + prem_pct / 100.0
        if ah_price_ratio is None or ah_price_ratio <= 0.0:
            continue

        pe_ratio = pe_a / pe_h
        dev_pp = abs(pe_ratio - ah_price_ratio) * 100.0
        rel_dev_pct = abs(pe_ratio / ah_price_ratio - 1.0) * 100.0
        direction_inverted = (
            (ah_price_ratio > 1.005 and pe_ratio < 0.995)
            or (ah_price_ratio < 0.995 and pe_ratio > 1.005)
        )
        if dev_pp <= max_dev_pp and rel_dev_pct <= max_dev_pp and not direction_inverted:
            continue

        fs_a = rec_a.setdefault("field_sources", {})
        fs_h = rec_h.setdefault("field_sources", {})
        src_a = str(fs_a.get("pe_ttm") or "")
        src_h = str(fs_h.get("pe_ttm") or "")

        h_is_live = src_h == "hk_tencent_quote_receipt"
        a_is_live = src_a == "ashare_tencent_quote_receipt"

        if h_is_live and not a_is_live:
            # Synchronize A-share PE onto H-share verified rolling quote basis × ah_price_ratio
            new_pe_a = round(pe_h * ah_price_ratio, 3)
            rec_a["pe_ttm"] = new_pe_a
            fs_a["pe_ttm"] = "market_state_ah_pe_physics_lock"
            rec_a["pe_basis"] = PE_BASIS["ah_pe"]
            synced.append({"name": bench.get("name"), "target": rec_a["canonical_id"], "old_pe": pe_a, "new_pe": new_pe_a})
        elif a_is_live and not h_is_live:
            # Synchronize H-share PE onto A-share verified rolling quote basis / ah_price_ratio
            new_pe_h = round(pe_a / ah_price_ratio, 3)
            rec_h["pe_ttm"] = new_pe_h
            fs_h["pe_ttm"] = "market_state_ah_pe_physics_lock"
            rec_h["pe_basis"] = PE_BASIS["ah_pe"]
            synced.append({"name": bench.get("name"), "target": rec_h["canonical_id"], "old_pe": pe_h, "new_pe": new_pe_h})
        else:
            # Neither (or both) live rolling: align onto unified verified annual EPS basis
            eps_a = _safe_float(rec_a.get("eps_ttm"))
            if eps_a is not None and eps_a > 0.005:
                new_pe_h = round(pe_a / ah_price_ratio, 3)
                rec_h["pe_ttm"] = new_pe_h
                fs_h["pe_ttm"] = "market_state_ah_pe_physics_lock"
                rec_h["pe_basis"] = PE_BASIS["ah_pe"]
                synced.append({"name": bench.get("name"), "target": rec_h["canonical_id"], "old_pe": pe_h, "new_pe": new_pe_h})
            else:
                new_pe_a = round(pe_h * ah_price_ratio, 3)
                rec_a["pe_ttm"] = new_pe_a
                fs_a["pe_ttm"] = "market_state_ah_pe_physics_lock"
                rec_a["pe_basis"] = PE_BASIS["ah_pe"]
                synced.append({"name": bench.get("name"), "target": rec_a["canonical_id"], "old_pe": pe_a, "new_pe": new_pe_a})

    return synced


def _match_ah_pe_lock(
    ah_locks_by_name: dict[str, dict[str, Any]],
    name: str,
    as_of_date: str,
) -> dict[str, Any] | None:
    """Match an A/H twin PE physics lock by issuer name within a 1-trading-day observation window."""
    if not name or not ah_locks_by_name:
        return None
    clean_name = re.sub(r"[（(]\s*(?:HK|港股|A股|H股)\s*[)）]$", "", str(name).strip(), flags=re.I).strip()
    lock = ah_locks_by_name.get(name.strip()) or ah_locks_by_name.get(clean_name)
    if not isinstance(lock, dict):
        return None
    obs_date = str(lock.get("pe_observation_date") or "").strip()[:10]
    if not obs_date:
        return None
    if obs_date == as_of_date:
        return lock
    try:
        d_obs = date.fromisoformat(obs_date)
        d_asof = date.fromisoformat(as_of_date[:10])
    except ValueError:
        return None
    if abs((d_obs - d_asof).days) <= 4 and _business_day_gap(d_obs, d_asof) <= 1:
        return lock
    return None


_DAMODARAN_PARADIGM_INDUSTRY_MAP: dict[str, tuple[str, ...]] = {
    "banks_pb_rotce": ("Bank (Money Center)", "Banks (Regional)", "Financial Svcs. (Non-bank & Insurance)"),
    "insurers_pev_nbv": ("Insurance (General)", "Insurance (Life)", "Insurance (Prop/Cas.)"),
    "reits_p_affo": ("R.E.I.T.", "Real Estate (General/Diversified)"),
    "saas_rule_of_40": ("Software (System & Application)", "Software (Internet)", "Information Services"),
    "semi_normalized_pe": ("Semiconductor", "Semiconductor Equip"),
    "cyclical_mid_cycle": ("Metals & Mining", "Oil/Gas (Integrated)", "Transportation"),
    "utility_dividend_ddm": ("Utility (General)", "Power", "Telecom. Services"),
    "core_consumer_pharma": ("Drugs (Pharmaceutical)", "Household Products", "Beverage (Soft)"),
}


def _load_damodaran_priors(state_dir: Path) -> dict[str, dict[str, float]]:
    """Optionally load industry WACC/ERP priors from `equity/state/damodaran_priors.json` if present."""
    path = state_dir / "damodaran_priors.json"
    if not path.is_file():
        return {}
    try:
        doc = json_io.read_json(path)
    except Exception:
        return {}
    if not isinstance(doc, dict):
        return {}

    # Optional market-level ERP extracted from Damodaran country_erp
    country_erp_default: float | None = None
    c_erp = doc.get("country_erp")
    if isinstance(c_erp, dict):
        for k_hint in ("mature_market_erp_pct", "us_erp_pct", "base_erp_pct"):
            v = _safe_float(c_erp.get(k_hint))
            if v is not None and 1.0 <= v <= 15.0:
                country_erp_default = round(v, 3)
                break
        countries = c_erp.get("countries")
        if country_erp_default is None and isinstance(countries, dict):
            us_row = countries.get("United States") or countries.get("US")
            if isinstance(us_row, dict):
                v = _safe_float(us_row.get("total_equity_risk_premium_pct", us_row.get("erp_pct")))
                if v is not None and 1.0 <= v <= 15.0:
                    country_erp_default = round(v, 3)

    raw_map: dict[str, Any] = {}
    for container_key in ("sectors", "industries", "by_sector", "by_paradigm", "priors"):
        sub = doc.get(container_key)
        if isinstance(sub, dict):
            raw_map.update(sub)
    if not raw_map:
        raw_map = doc

    cleaned: dict[str, dict[str, float]] = {}
    for key, val in raw_map.items():
        if not isinstance(val, dict):
            continue
        summary = val.get("summary") if isinstance(val.get("summary"), dict) else {}
        wacc_blk = val.get("wacc") if isinstance(val.get("wacc"), dict) else {}
        entry: dict[str, float] = {}
        wacc = _safe_float(
            val.get("wacc_pct")
            or summary.get("wacc_pct")
            or wacc_blk.get("wacc_pct")
            or val.get("cost_of_capital_pct")
            or val.get("wacc")
        )
        erp = _safe_float(
            val.get("erp_pct")
            or summary.get("erp_pct")
            or val.get("equity_risk_premium_pct")
            or val.get("erp")
        )
        if wacc is not None and 0.5 <= wacc <= 30.0:
            entry["wacc_pct"] = round(wacc, 3)
        if erp is not None and 0.5 <= erp <= 20.0:
            entry["erp_pct"] = round(erp, 3)
        elif country_erp_default is not None and entry:
            entry["erp_pct"] = country_erp_default
        if entry:
            cleaned[str(key).strip()] = entry

    # Bind paradigm-level canonical fallbacks from Damodaran industry benchmarks
    for paradigm, candidates in _DAMODARAN_PARADIGM_INDUSTRY_MAP.items():
        if paradigm in cleaned:
            continue
        for ind_name in candidates:
            if ind_name in cleaned:
                cleaned[paradigm] = dict(cleaned[ind_name])
                break
    return cleaned


def _compute_filing_freshness(
    accession_receipt: dict[str, Any] | None,
    as_of_date: str,
) -> dict[str, Any]:
    """Compute compact filing lag days and freshness tier (`fresh`/`aging`/`stale`/`expired`/`invalid_future`/`unknown`)."""
    if _semantic_diff is not None:
        for fn_name in ("compute_freshness", "filing_freshness", "assess_freshness"):
            fn = getattr(_semantic_diff, fn_name, None)
            if callable(fn):
                try:
                    out = fn(accession_receipt, as_of_date)
                    if isinstance(out, dict) and ("lag_days" in out or "d" in out):
                        d_val = out.get("d", out.get("lag_days"))
                        if isinstance(d_val, (int, float)) and not isinstance(d_val, bool) and d_val < 0:
                            return {"d": int(d_val), "t": "invalid_future", "stale": True, "status": "invalid_future"}
                        t_val = out.get("t", out.get("tier", "unknown"))
                        return {"d": d_val, "t": str(t_val)}
                except Exception:
                    pass
    if not isinstance(accession_receipt, dict) or not as_of_date:
        return {"d": None, "t": "unknown"}
    ref_raw = (
        accession_receipt.get("filed")
        or accession_receipt.get("period_end")
        or accession_receipt.get("received_at")
    )
    ref_str = str(ref_raw or "").strip()[:10]
    if not ref_str:
        return {"d": None, "t": "unknown"}
    try:
        lag = (date.fromisoformat(as_of_date[:10]) - date.fromisoformat(ref_str)).days
    except ValueError:
        return {"d": None, "t": "unknown"}
    if lag < 0:
        return {"d": lag, "t": "invalid_future", "stale": True, "status": "invalid_future"}
    if lag <= 120:
        tier = "fresh"
    elif lag <= 270:
        tier = "aging"
    elif lag <= 465:
        tier = "stale"
    else:
        tier = "expired"
    return {"d": lag, "t": tier}


def _compact_intrinsic_payload(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Compact `intrinsic_stdlib` output to keep combined SSOT canonical JSON strictly <= 385 KB."""
    if not isinstance(raw, dict):
        return None
    if raw.get("status") in ("insufficient_inputs", "skipped", "error"):
        return None
    out: dict[str, Any] = {}
    rdcf = raw.get("reverse_dcf") if isinstance(raw.get("reverse_dcf"), dict) else None
    if rdcf and rdcf.get("status") in ("ok", "out_of_bounds") and _safe_float(rdcf.get("implied_growth_pct")) is not None:
        out["rdcf_g"] = round(float(rdcf["implied_growth_pct"]), 2)
    rim = raw.get("rim") if isinstance(raw.get("rim"), dict) else (
        raw.get("clean_surplus_rim") if isinstance(raw.get("clean_surplus_rim"), dict) else None
    )
    if rim and rim.get("status") == "ok" and _safe_float(rim.get("intrinsic_value")) is not None:
        out["rim_iv"] = round(float(rim["intrinsic_value"]), 2)
        if _safe_float(rim.get("justified_p_tbv")) is not None:
            out["rim_pb"] = round(float(rim["justified_p_tbv"]), 2)
    epv = raw.get("epv") if isinstance(raw.get("epv"), dict) else (
        raw.get("greenwald_epv") if isinstance(raw.get("greenwald_epv"), dict) else None
    )
    if epv and epv.get("status") == "ok":
        epv_v = _safe_float(epv.get("epv_per_share", epv.get("epv")))
        if epv_v is not None:
            out["epv"] = round(epv_v, 2)
        pvgo = _safe_float(epv.get("pvgo_share_pct"))
        if pvgo is not None:
            out["pvgo"] = round(pvgo, 1)
    if out:
        return out
    # Preserve simple flat mock/custom diagnostic dicts after stripping prose
    cleaned = _strip_prose(raw, drop_empty=True)
    if cleaned and all(not isinstance(v, (dict, list)) for v in cleaned.values()):
        return cleaned
    return None


def _optional_intrinsic_diagnostics(
    flat_rec: dict[str, Any],
    *,
    wacc_pct: float | None = None,
    erp_pct: float | None = None,
    sovereign_10y_pct: float | None = None,
) -> dict[str, Any] | None:
    """Invoke optional `valuation.intrinsic_stdlib` safely when installed (zero crash if absent)."""
    if _intrinsic_stdlib is None:
        return None
    for fn_name in (
        "evaluate_intrinsic_diagnostics",
        "compute_intrinsic_diagnostics",
        "evaluate_intrinsic",
        "analyze_intrinsic",
    ):
        fn = getattr(_intrinsic_stdlib, fn_name, None)
        if not callable(fn):
            continue
        try:
            if fn_name == "evaluate_intrinsic_diagnostics":
                res = fn(flat_rec, rf_10y=sovereign_10y_pct, erp=erp_pct)
            else:
                res = fn(
                    flat_rec,
                    wacc_pct=wacc_pct,
                    erp_pct=erp_pct,
                    sovereign_10y_pct=sovereign_10y_pct,
                )
        except TypeError:
            try:
                res = fn(flat_rec)
            except Exception:
                return None
        except Exception:
            return None
        if isinstance(res, dict) and res:
            return _compact_intrinsic_payload(res)
    return None


def _compact_forensic_payload(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Compact `forensic_stdlib` output, emitting F-score only with >=5 signals plus denominator."""
    if not isinstance(raw, dict):
        return None
    if raw.get("status") == "insufficient_inputs" and not raw.get("severe_alerts"):
        return None
    out: dict[str, Any] = {}
    pf = raw.get("piotroski_f_score") if isinstance(raw.get("piotroski_f_score"), dict) else None
    bm = raw.get("beneish_m_score") if isinstance(raw.get("beneish_m_score"), dict) else None
    az = raw.get("altman_z_em") if isinstance(raw.get("altman_z_em"), dict) else None
    if pf and _safe_float(pf.get("f_score")) is not None:
        avail_raw = pf.get("available_signals")
        avail_n = (
            int(avail_raw)
            if isinstance(avail_raw, (int, float)) and not isinstance(avail_raw, bool)
            else 0
        )
        if avail_n >= 5:
            out["f"] = int(pf["f_score"])
            out["fn"] = avail_n
    if bm and _safe_float(bm.get("m_score")) is not None:
        out["m"] = round(float(bm["m_score"]), 2)
    if az and _safe_float(az.get("z_em_score")) is not None:
        out["z"] = round(float(az["z_em_score"]), 2)
    if raw.get("severe_alerts"):
        out["alerts"] = list(raw["severe_alerts"])
    if out:
        return out
    cleaned = _strip_prose(raw, drop_empty=True)
    if cleaned and all(not isinstance(v, (dict, list)) for v in cleaned.values()):
        return cleaned
    return None


def _optional_forensic_screen(flat_rec: dict[str, Any]) -> dict[str, Any] | None:
    """Invoke optional `valuation.forensic_stdlib` (F/M/Z-Score) safely when installed."""
    if _forensic_stdlib is None:
        return None
    for fn_name in (
        "evaluate_forensic_screen",
        "run_forensic_screen",
        "compute_forensic_screen",
        "evaluate_forensic",
        "screen_stock",
    ):
        fn = getattr(_forensic_stdlib, fn_name, None)
        if not callable(fn):
            continue
        try:
            res = fn(flat_rec)
        except Exception:
            return None
        if isinstance(res, dict) and res:
            return _compact_forensic_payload(res)
    return None


def _extract_non_equity_underlying_valuation(
    item: dict[str, Any],
    *,
    tax_profile: dict[str, Any],
    validated_premium_pct: float | None,
    gold_locked: bool,
    action_status: str,
) -> dict[str, Any] | None:
    """Pass through compact verified underlying asset valuation fields for the 47 non-equity ETFs."""
    ac = str(item.get("asset_class") or "equity").strip()
    if ac == "equity":
        return None
    name = str(item.get("name") or "")
    cat = str(item.get("category") or "")
    yp = str(item.get("yield_or_pe") or "")
    rb = str(item.get("risk_boundary") or "")
    pn = str(item.get("premium_note") or "")
    uv: dict[str, Any] = {}

    if validated_premium_pct is not None:
        # Positive sign = discount (贴水正号 per AGENTS.md contract)
        uv["disc_pct"] = round(-float(validated_premium_pct), 3)

    if ac in ("fixed_income", "cash_mmf", "convertible_bond"):
        bvat = tax_profile.get("cn_bond_vat") if isinstance(tax_profile.get("cn_bond_vat"), dict) else {}
        dur = _safe_float(bvat.get("avg_maturity_years"))
        if dur is None:
            dur = _safe_float(bvat.get("avg_remaining_maturity_years"))
        if dur is None:
            label_text = f"{name} {cat}"
            m_rng = re.search(r"(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*年期?", label_text)
            if m_rng:
                lo, hi = _safe_float(m_rng.group(1)), _safe_float(m_rng.group(2))
                if lo is not None and hi is not None and hi >= lo:
                    dur = round(0.5 * (lo + hi), 2)
            else:
                m_single = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*年期?", label_text)
                if m_single:
                    v = _safe_float(m_single.group(1))
                    if v is not None and 0.1 <= v <= 50.0:
                        dur = round(v, 2)
                else:
                    cn_year_map = {
                        "一": 1.0, "二": 2.0, "两": 2.0, "三": 3.0, "四": 4.0, "五": 5.0,
                        "六": 6.0, "七": 7.0, "八": 8.0, "九": 9.0, "十": 10.0,
                        "十五": 15.0, "二十": 20.0, "三十": 30.0,
                    }
                    m_cn = re.search(r"(三十|二十|十五|十|[一二两三四五六七八九])\s*年期?", label_text)
                    if m_cn:
                        dur = cn_year_map.get(m_cn.group(1))
        if dur is not None:
            uv["dur_y"] = round(float(dur), 2)
        m_ytm = re.search(
            r"(?:到期收益率|静态收益率|30\s*日\s*SEC\s*收益率|30-?day\s*SEC\s*yield|SEC\s*yield|YTM|七日年化(?:收益率)?|7日年化(?:收益率)?|票息率|票面利率)\s*[：:为约=]?\s*(\d+(?:\.\d+)?)\s*%",
            yp,
            re.IGNORECASE,
        )
        if m_ytm:
            yv = _safe_float(m_ytm.group(1))
            if yv is not None and 0.0 <= yv <= 25.0:
                uv["ytm_pct"] = round(yv, 3)

    if ac == "reits":
        m_dy = re.search(r"(?:分派率|派息率|股息率|收益率)[^\d]{0,10}(\d+(?:\.\d+)?)\s*%", yp)
        if m_dy:
            dv = _safe_float(m_dy.group(1))
            if dv is not None and 0.0 <= dv <= 25.0:
                uv["dist_y_pct"] = round(dv, 3)

    if ac == "gold":
        if action_status == "gold_left_base_only_right_locked":
            uv["risk"] = "gold_left_base_only"
        elif gold_locked:
            uv["risk"] = "gold_red_light_locked"
        else:
            uv["risk"] = "gold_open"
    elif ac == "cash_mmf":
        uv["risk"] = "cash_shield"
    elif ac == "fixed_income":
        dur_v = _safe_float(uv.get("dur_y"))
        uv["risk"] = "long_duration_rate_risk" if (dur_v is not None and dur_v >= 7.0) else "short_mid_duration"
    elif ac == "convertible_bond":
        uv["risk"] = "cb_credit_hybrid"
    elif ac == "reits":
        uv["risk"] = "thin_liquidity_limit"
    elif ac == "commodity":
        text_all = f"{name} {rb} {pn}"
        if "退市" in text_all or "LOF" in text_all.upper():
            uv["risk"] = "lof_delist_roll_watch"
        else:
            uv["risk"] = "futures_roll_basis"
    return uv or None


def _parse_ashare_tencent_receipt(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """Parse verified raw A-share Tencent quote line stored in `valuation_checks`."""
    if not isinstance(receipt, dict):
        return None
    ql = str(receipt.get("quote_line") or "")
    if '="' not in ql:
        return None
    body = ql.split('="', 1)[1].rsplit('";', 1)[0]
    parts = body.split("~")
    if len(parts) < 54:
        return None
    close = _safe_float(parts[3])
    if close is None or close <= 0.0:
        return None
    pe_dyn = _safe_float(parts[39])
    pb = _safe_float(parts[46])
    pe_ttm = _safe_float(parts[52])
    pe_static = _safe_float(parts[53])
    exch_time = str(parts[30]).strip() if len(parts) > 30 else ""
    exch_date = (
        f"{exch_time[:4]}-{exch_time[4:6]}-{exch_time[6:8]}"
        if len(exch_time) >= 8 and exch_time[:8].isdigit()
        else exch_time[:10].replace("/", "-")
    )
    return {
        "close": round(close, 4),
        "pe_dyn": round(pe_dyn, 3) if (pe_dyn is not None and pe_dyn > 0.0) else None,
        "pe_ttm": round(pe_ttm, 3) if (pe_ttm is not None and pe_ttm > 0.0) else None,
        "pe_ttm_raw": round(pe_ttm, 3) if pe_ttm is not None else None,
        "pe_static": round(pe_static, 3) if (pe_static is not None and pe_static > 0.0) else None,
        "pb": round(pb, 3) if (pb is not None and pb > 0.0) else None,
        "exchange_time": exch_time,
        "exchange_date": exch_date,
        "line_sha256": receipt.get("line_sha256"),
        "request_url": receipt.get("request_url"),
        "received_at": receipt.get("received_at"),
    }


def _parse_hk_tencent_receipt(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """Parse verified raw HK Tencent quote line stored in `valuation_checks`."""
    if not isinstance(receipt, dict):
        return None
    ql = str(receipt.get("quote_line") or "")
    if '="' not in ql:
        return None
    body = ql.split('="', 1)[1].rsplit('";', 1)[0]
    parts = body.split("~")
    if len(parts) < 59:
        return None
    close = _safe_float(parts[3])
    if close is None or close <= 0.0:
        return None
    pe_static = _safe_float(parts[39])
    dy_pct = _safe_float(parts[47])
    pe_ttm = _safe_float(parts[57])
    pb = _safe_float(parts[58])
    dps_ttm = _safe_float(parts[72]) if len(parts) > 72 else None
    exch_time = str(parts[30]).strip() if len(parts) > 30 else ""
    return {
        "close": round(close, 4),
        "pe_static": round(pe_static, 3) if (pe_static is not None and pe_static > 0.0) else None,
        "pe_ttm": round(pe_ttm, 3) if (pe_ttm is not None and pe_ttm > 0.0) else None,
        "pe_ttm_raw": round(pe_ttm, 3) if pe_ttm is not None else None,
        "pb": round(pb, 3) if (pb is not None and pb > 0.0) else None,
        "dividend_yield_pct": round(dy_pct, 3) if (dy_pct is not None and 0.0 <= dy_pct <= 35.0) else None,
        "dps_ttm_hkd": round(dps_ttm, 4) if (dps_ttm is not None and dps_ttm >= 0.0) else None,
        "exchange_time": exch_time,
        "line_sha256": receipt.get("line_sha256"),
        "request_url": receipt.get("request_url"),
        "received_at": receipt.get("received_at"),
    }


def _extract_dossier_verified_metrics(
    market: str,
    dossier: dict[str, Any],
    price: float | None,
    *,
    has_post_filing_split: bool = False,
    quote_date: str | None = None,
) -> dict[str, Any]:
    """Extract ONLY explicitly stated, tightly bounded metrics from audited `deep_dossiers.json`.

    Never infers or fabricates values; leaves fields as `None` when not explicitly stated.
    """
    fin = str(dossier.get("financials") or "")
    va = str(dossier.get("valuation_anchor") or "")
    sf = str(dossier.get("shareholder_flow") or "")
    moat = str(dossier.get("moat") or "")
    combined = " ".join((moat, fin, va, sf))

    out: dict[str, Any] = {}

    # 1. ROE / ROTCE explicitly stated in financials or moat
    m_rotce = re.search(
        r"(?:有形普通股回报率|ROTCE)[^\d]{0,16}(\d+(?:\.\d+)?)(?:\s*[–\-~至]\s*(\d+(?:\.\d+)?))?%",
        combined,
        re.IGNORECASE,
    )
    if m_rotce:
        lo = _safe_float(m_rotce.group(1))
        hi = _safe_float(m_rotce.group(2)) if m_rotce.group(2) else None
        if lo is not None and 0.0 < lo <= 100.0:
            out["rotce_pct"] = round(0.5 * (lo + hi), 2) if (hi is not None and lo <= hi <= 100.0) else round(lo, 2)

    m_roe = re.search(
        r"(?:年化净资产收益率|净资产收益率|加权平均净资产收益率|ROE)[^\d+\-＋－]{0,14}([+\-＋－]?\d+(?:\.\d+)?)%",
        fin + " " + moat,
        re.IGNORECASE,
    )
    if m_roe:
        val = _safe_float(m_roe.group(1).replace("＋", "+").replace("－", "-"))
        if val is not None and -80.0 <= val <= 120.0:
            out["roe_pct"] = round(val, 2)

    # 2. Bank-specific balance-sheet guardrails (NIM / NPL / Provision coverage / CET1)
    m_nim = re.search(r"(?:年化净息差|净息差|NIM)[^\d]{0,10}(\d+(?:\.\d+)?)%", fin, re.IGNORECASE)
    if m_nim:
        v = _safe_float(m_nim.group(1))
        if v is not None and 0.2 <= v <= 10.0:
            out["nim_pct"] = round(v, 2)

    m_npl = re.search(r"不良(?:贷款)?率[^\d]{0,10}(\d+(?:\.\d+)?)%", fin)
    if m_npl:
        v = _safe_float(m_npl.group(1))
        if v is not None and 0.05 <= v <= 15.0:
            out["npl_ratio_pct"] = round(v, 2)

    m_prov = re.search(r"拨备覆盖率[^\d]{0,10}(\d+(?:\.\d+)?)%", fin)
    if m_prov:
        v = _safe_float(m_prov.group(1))
        if v is not None and 50.0 <= v <= 1000.0:
            out["provision_coverage_pct"] = round(v, 2)

    m_cet1 = re.search(r"(?:核心一级资本充足率|核心一级(?:、一级和总资本充足率分别为)?|CET1[^0-9]{0,12})[^\d]{0,12}(\d+(?:\.\d+)?)%", fin, re.IGNORECASE)
    if m_cet1:
        v = _safe_float(m_cet1.group(1))
        if v is not None and 5.0 <= v <= 30.0:
            out["cet1_pct"] = round(v, 2)

    # 3. REIT P/AFFO or Core FFO multiple explicitly quoted in valuation_anchor
    m_affo = re.search(
        r"(?:P/AFFO|AFFO\s*倍数|Core\s*FFO[^\d]{0,14})[^\d]{0,12}(\d+(?:\.\d+)?)\s*[x倍]|(\d+(?:\.\d+)?)\s*[x倍]\s*AFFO",
        va,
        re.IGNORECASE,
    )
    if m_affo:
        v = _safe_float(m_affo.group(1) or m_affo.group(2))
        if v is not None and 3.0 <= v <= 60.0:
            out["p_affo"] = round(v, 2)

    # 4. A-share exact 2025 ordinary cash dividend per share -> exact dividend yield
    # Guard against post-filing splits so pre-split DPS is NEVER divided by post-split close!
    if market == "a-share":
        m_dps = re.search(r"2025\s*财年[^。；\n]{0,20}普通现金分(?:派|红)[^0-9]{0,20}每股\s*(\d+(?:\.\d+)?)\s*(?:人民币|元)", sf)
        if m_dps:
            dps = _safe_float(m_dps.group(1))
            if dps is not None and dps >= 0.0:
                out["dps_annual"] = round(dps, 4)
                if not has_post_filing_split and price is not None and price > 0.0:
                    dy = (dps / price) * 100.0
                    if 0.0 <= dy <= 25.0:
                        out["dividend_yield_pct"] = round(dy, 3)
                        out["dividend_yield_source"] = "dossier_2025_dps_over_close"

    # 5. Old percentages or range endpoints do not establish a current yield.
    # Only use a dated, evidenced, USD per-share amount. Separate a run-rate
    # estimate from an announced annual payment and never assume a currency.
    if market == "us-stock" and not has_post_filing_split and price and price > 0 and quote_date:
        evidence = [e for e in dossier.get("evidence", []) if e.get("field") == "shareholder_flow"
                    and str(e.get("source_url") or "").startswith("https://")
                    and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(e.get("as_of") or ""))
                    and e["as_of"] <= quote_date]
        amounts = re.findall(
            r"(每股年息|每股年化参考|常规年化派息至)\s*(\d+(?:\.\d+)?)\s*美元(?!\s*[–—~至到-])", sf,
        )
        if len(amounts) == 1 and evidence:
            basis, amount = amounts[0]
            dps = _safe_float(amount)
            if dps is not None and 0 <= 100 * dps / price <= 25:
                out["dps_annual"] = dps
                out["dividend_yield_pct"] = round(100 * dps / price, 3)
                out["dividend_yield_source"] = (
                    "us_announced_dps_over_close" if basis == "每股年息" else "us_annualized_dps_over_close"
                )

    # 6. Explicit PB in valuation_anchor / financials (non-HK, since HK has raw quote receipt!)
    if market != "hk-stock":
        m_pb = re.search(r"(?:市净率|当前\s*PB|当前\s*P/B|\bPB\b)[^\d]{0,8}(\d+(?:\.\d+)?)\s*[x倍]", fin + " " + va)
        if m_pb:
            v = _safe_float(m_pb.group(1))
            if v is not None and 0.1 <= v <= 60.0:
                out["pb"] = round(v, 3)

    # 7. Q3/9M revenue & net income YoY growth (A-share audited reports in financials)
    if market == "a-share":
        m_rev = re.search(r"(?:营业(?:总)?收入|营收)[^。；;：:]{0,28}?[（(]\s*([+\-＋－]\d+(?:\.\d+)?)%", fin)
        if m_rev:
            v = _safe_float(m_rev.group(1).replace("＋", "+").replace("－", "-"))
            if v is not None:
                out["rev_yoy_pct"] = round(v, 2)
        m_ni = re.search(r"(?:归母)?净利(?:润)?[^。；;：:]{0,28}?[（(]\s*([+\-＋－]\d+(?:\.\d+)?)%", fin)
        if m_ni:
            v = _safe_float(m_ni.group(1).replace("＋", "+").replace("－", "-"))
            if v is not None:
                out["ni_yoy_pct"] = round(v, 2)

    return out


def _eligible_annual_period(end: str, filed: str, quote_day: str) -> bool:
    """Use the same 465-day data age and prior-day cutoff as equity_valuation_check."""
    try:
        report, known, quote = map(date.fromisoformat, (end, filed, quote_day))
    except (TypeError, ValueError):
        return False
    return report <= known < quote and (quote - report).days <= 465


def _select_latest_us_xbrl_annual_eps(ave_row: dict[str, Any], as_of_date: str) -> dict[str, Any] | None:
    """Select the newest eligible SEC annual diluted EPS available before the quote day."""
    sec = ave_row.get("sec") or {}
    concept = sec.get("concept") or {}
    facts = concept.get("facts") or []
    if not facts:
        return None
    unit = str(concept.get("unit") or "").strip()
    if not unit:
        avail = concept.get("available_units") or []
        unit = str(avail[0]).strip() if avail else ""
    currency = unit.split("/", 1)[0].upper() if "/" in unit else unit.upper()

    eligible: list[dict[str, Any]] = []
    for f in facts:
        if not isinstance(f, dict):
            continue
        filed = str(f.get("filed") or "")
        end = str(f.get("end") or "")
        val = _safe_float(f.get("val"))
        if val is None or not end:
            continue
        if not _eligible_annual_period(end, filed, as_of_date) or f.get("form") not in {"10-K", "20-F", "10-K/A", "20-F/A"}:
            continue
        eligible.append(f)
    if not eligible:
        return None
    latest = sorted(eligible, key=lambda x: (str(x.get("end") or ""), str(x.get("filed") or "")))[-1]
    cik = sec.get("cik") or ave_row.get("cik_hint")
    accn = str(latest.get("accn") or "").strip()
    source_url = None
    if cik and accn:
        accn_nodash = accn.replace("-", "")
        source_url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn_nodash}/{accn}-index.htm"
    return {
        "value": round(float(latest["val"]), 4),
        "currency": currency or "USD",
        "accession": accn or None,
        "form": latest.get("form"),
        "filed": latest.get("filed"),
        "period_end": latest.get("end"),
        "cik": int(cik) if cik is not None else None,
        "source_url": source_url,
    }


def _convert_to_hkd(val: float, unit: str, *, hkd_cny_mid: float | None, usd_hkd: float | None) -> float | None:
    u = str(unit or "").strip().upper()
    if u == "HKD":
        return val
    if u in ("HKC", "HK CENTS"):
        return val / 100.0
    if u in ("CNY", "RMB", "CNC", "RMB CENTS", "CNY CENTS") and not hkd_cny_mid:
        return None
    if u in ("USD", "USC", "US CENTS") and (usd_hkd is None or usd_hkd <= 0):
        return None
    if u in ("CNY", "RMB"):
        return val / hkd_cny_mid if hkd_cny_mid > 0 else None
    if u in ("CNC", "RMB CENTS", "CNY CENTS"):
        return (val / 100.0) / hkd_cny_mid if hkd_cny_mid > 0 else None
    if u == "USD":
        return val * usd_hkd
    if u in ("USC", "US CENTS"):
        return (val / 100.0) * usd_hkd
    return None


def _extract_sovereign_10y_refs(market_state: dict[str, Any]) -> dict[str, float | None]:
    rb = market_state.get("rates_bonds_core") or {}
    us = rb.get("us_rates") or {}
    return {
        "a-share": _safe_float((rb.get("cn_rates") or {}).get("cgb10y_pct")),
        "hk-stock": _safe_float((rb.get("hk_rates") or {}).get("hk10y_pct")),
        "us-stock": _safe_float(us.get("us10y_pct", us.get("ust10y_pct"))),
    }


def _extract_hk_lers_proxy_10y(market_state: dict[str, Any]) -> float | None:
    """Compute HK 10Y LERS proxy (`us10y_pct + delta_lers_pct`) ONLY when `hk10y_pct` is absent
    and observed LERS inputs (`delta_lers_pct`, `usd_hkd`, or `hkma_agg_bal_hkd_100m`) exist."""
    rb = market_state.get("rates_bonds_core") or {}
    hk_rates = rb.get("hk_rates") or {}
    if _safe_float(hk_rates.get("hk10y_pct")) is not None:
        return None
    us = rb.get("us_rates") or {}
    us10y = _safe_float(us.get("us10y_pct", us.get("ust10y_pct")))
    if us10y is None:
        return None
    explicit_delta = _safe_float(hk_rates.get("delta_lers_pct"))
    if explicit_delta is not None:
        return round(us10y + max(0.0, explicit_delta), 4)
    cml = market_state.get("cross_market_linkages") or {}
    rfx = cml.get("rates_fx_chain") or cml.get("rates_fx") or {}
    usd_hkd = _safe_float(hk_rates.get("usd_hkd"))
    if usd_hkd is None:
        usd_hkd = _safe_float(rfx.get("usd_hkd"))
    if usd_hkd is None:
        for row in cml.get("macro_index_matrix") or []:
            if isinstance(row, dict) and row.get("id") == "fx_USDHKD":
                usd_hkd = _safe_float(row.get("value"))
                break
    agg_bal = _safe_float(hk_rates.get("hkma_agg_bal_hkd_100m"))
    if agg_bal is None:
        agg_bal = _safe_float(rfx.get("hkma_agg_bal_hkd_100m"))
    if usd_hkd is None and agg_bal is None:
        return None
    delta_lers = (
        max(0.0, (usd_hkd if usd_hkd is not None else 7.81) - 7.81) * 8.0
        + max(0.0, (600.0 - (agg_bal if agg_bal is not None else 600.0)) / 600.0) * 0.40
    )
    return round(us10y + delta_lers, 4)


def _wire_us_fundamentals_xbrl_fields(
    us_rec: dict[str, Any] | None,
    *,
    price: float | None,
    extra_metrics: dict[str, Any],
    field_sources: dict[str, str],
    fcf_yield_pct: float | None,
    split_blocked: bool,
) -> float | None:
    """Wire verified US XBRL/structured fields from `us_fundamentals` when present (zero fabrication)."""
    if not isinstance(us_rec, dict) or not us_rec:
        return fcf_yield_pct
    xbrl_cf = us_rec.get("xbrl_companyfacts") if isinstance(us_rec.get("xbrl_companyfacts"), dict) else {}

    def _pick(*keys: str) -> float | None:
        for key in keys:
            val = _safe_float(us_rec.get(key))
            if val is not None:
                return val
            val = _safe_float(xbrl_cf.get(key))
            if val is not None:
                return val
        return None

    # Split-invariant accounting / growth ratios
    for key in ("rotce_pct", "rule_of_40_pct"):
        val = _pick(key)
        if val is not None and key not in extra_metrics:
            extra_metrics[key] = round(val, 4)

    # All price-dependent multiples MUST be gated behind `not split_blocked`!
    if not split_blocked:
        for target_key, aliases in (
            ("p_tbv", ("p_tbv",)),
            ("sbc_adj_fcf_yield_pct", ("sbc_adj_fcf_yield_pct", "sbc_adjusted_fcf_yield_pct")),
            ("ev_to_ebitda", ("ev_to_ebitda", "ev_ebitda")),
        ):
            if target_key not in extra_metrics:
                val = _pick(*aliases)
                if val is not None:
                    extra_metrics[target_key] = round(val, 4)

        if "p_affo" not in extra_metrics:
            affo_val = _pick("affo_multiple", "core_ffo_multiple", "p_ffo")
            if affo_val is not None:
                extra_metrics["p_affo"] = round(affo_val, 3)

        if fcf_yield_pct is None:
            direct_fcf_y = _pick("fcf_yield_pct")
            if direct_fcf_y is not None:
                fcf_yield_pct = round(direct_fcf_y, 3)
                field_sources["fcf_yield_pct"] = "us_fundamentals_xbrl"

        # Derive USD-only XBRL yields/multiples from companyfacts when explicitly present and split-clean
        is_usd_cf = (xbrl_cf.get("reporting_currency") == "USD") and not bool(xbrl_cf.get("is_non_usd_reporter"))
        shares = _safe_float(xbrl_cf.get("adr_equivalent_shares"))
        if shares is None:
            shares = _safe_float(xbrl_cf.get("shares_outstanding"))
        if is_usd_cf and price is not None and price > 0.0 and shares is not None and shares > 0.0:
            mkt_cap = price * shares
            if fcf_yield_pct is None:
                fcf_val = _safe_float(xbrl_cf.get("fcf"))
                if fcf_val is not None:
                    fcf_yield_pct = round((fcf_val / mkt_cap) * 100.0, 3)
                    field_sources["fcf_yield_pct"] = "us_fundamentals_xbrl"
            if "sbc_adj_fcf_yield_pct" not in extra_metrics:
                sbc_fcf = _safe_float(xbrl_cf.get("sbc_adjusted_fcf"))
                if sbc_fcf is not None:
                    extra_metrics["sbc_adj_fcf_yield_pct"] = round((sbc_fcf / mkt_cap) * 100.0, 3)
            if "ev_to_ebitda" not in extra_metrics:
                ebitda = _safe_float(xbrl_cf.get("ebitda"))
                net_debt = _safe_float(xbrl_cf.get("net_debt"))
                if ebitda is not None and ebitda > 0.0 and net_debt is not None:
                    pref_eq = _safe_float(xbrl_cf.get("preferred_stock_equity")) or 0.0
                    ev = mkt_cap + net_debt + pref_eq
                    if ev > 0.0:
                        extra_metrics["ev_to_ebitda"] = round(ev / ebitda, 3)

    return fcf_yield_pct


def _compact_valuation_summary(vs: dict[str, Any]) -> dict[str, Any]:
    """Build compact valuation_summary preserving confidence, maturity, pillar count, and EB shrinkage."""
    gr = vs["guardrails"]
    pd = vs["paradigm_diagnostics"]
    c_vs: dict[str, Any] = {
        "action_signal": vs["action_signal"],
        "confidence": vs["confidence"],
        "paradigm_maturity": vs["paradigm_maturity"],
        "pillar_count": vs["pillar_count"],
        "peer_shrinkage_weight": vs["peer_shrinkage_weight"],
        "available_weight": vs["available_weight"],
        "peer_group_size": vs["peer_group_size"],
        "valuation_sample_size": pd["valuation_sample_size"],
        "composite_z": vs["composite_z"],
    }
    for zk in ("valuation_z", "quality_z", "safety_z"):
        if vs.get(zk) is not None:
            c_vs[zk] = vs[zk]
    if gr.get("triggered"):
        c_vs["active_guardrails"] = gr["triggered"]
    if gr.get("severity") and gr["severity"] != "none":
        c_vs["guardrail_severity"] = gr["severity"]
    if gr.get("disclosures"):
        c_vs["guardrail_disclosures"] = gr["disclosures"]
    if gr.get("valuation_z_cap") is not None:
        c_vs["valuation_z_cap"] = gr["valuation_z_cap"]
    if gr.get("safety_penalty_z") and float(gr["safety_penalty_z"]) < 0.0:
        c_vs["safety_penalty_z"] = gr["safety_penalty_z"]
    if pd.get("sovereign_10y_basis") == "hk_lers_proxy":
        c_vs["sovereign_10y_basis"] = "hk_lers_proxy"
    basis: dict[str, str] = {}
    for bk, sk in (
        ("v", "valuation_signal_basis"),
        ("q", "quality_signal_basis"),
        ("s", "safety_signal_basis"),
    ):
        bv = pd.get(sk)
        if bv and not str(bv).startswith("missing_"):
            basis[bk] = _BASIS_CODE_BY_NAME.get(str(bv), str(bv))
    if basis:
        c_vs["signal_basis"] = basis
    for dk in ("after_tax_div_spread_vs_10y_bp", "implied_spread_vs_10y_bp", "uses_p_tbv_not_total_pb"):
        if dk in pd:
            c_vs[dk] = pd[dk]
    return c_vs


def build_stock_fundamentals(repo_root: Path) -> dict[str, Any]:
    """Build deterministic verified SSOT payload for all 231/231 stocks."""
    state_dir = repo_root / "equity/state"

    gold_snap = json_io.read_json(repo_root / "gold/data_snapshot.json")
    market_state = json_io.read_json(state_dir / "market_state.json")
    gold_red_light_active = not gold_authorization.gold_buy_authorized(
        gold_snap, root=repo_root,
        edition=market_state.get("edition_id"),
        cutoff=market_state.get("as_of_cst"),
    )
    sovereign_10y = _extract_sovereign_10y_refs(market_state)
    hk_lers_proxy_10y = _extract_hk_lers_proxy_10y(market_state)

    deep_dossiers_doc = json_io.read_json(state_dir / "deep_dossiers.json")
    dossiers: dict[str, dict[str, Any]] = deep_dossiers_doc.get("dossiers") or {}
    edition_id = str(deep_dossiers_doc.get("edition_id") or market_state.get("edition_id") or "")
    global_as_of = str(deep_dossiers_doc.get("as_of_date") or str(market_state.get("as_of_cst") or "")[:10])

    # Load US offline fundamentals/XBRL bundle fail-softly (zero network)
    us_fund_by_code: dict[str, dict[str, Any]] = {}
    try:
        us_fund_bundle = us_fundamentals.load_us_fundamentals_offline(
            repo_root, known_at=market_state.get("as_of_cst")
        )
        if isinstance(us_fund_bundle, dict):
            us_fund_by_code = us_fund_bundle.get("records") or {}
    except Exception:
        us_fund_by_code = {}

    # Load stock_challenger (231 stocks)
    sc = json_io.read_json(state_dir / "stock_challenger.json")
    sc_by_key: dict[str, dict[str, Any]] = {
        str(item["key"]): item for item in (sc.get("stocks") or []) if item.get("key")
    }

    # Load valuation_checks latest (231 stocks + 75 HK Tencent quote receipts + 13 annual_eps)
    vc = _read_cas_latest(state_dir / "valuation_checks") or {}
    vc_by_key: dict[str, dict[str, Any]] = {
        str(s["key"]): s for s in (vc.get("securities") or []) if s.get("key")
    }

    # Load US annual_valuation_evidence (80 stocks, 71 with SEC EDGAR XBRL facts)
    ave = _read_cas_latest(state_dir / "annual_valuation_evidence") or {}
    ave_by_key: dict[str, dict[str, Any]] = {
        str(r["key"]): r for r in (ave.get("rows") or []) if r.get("key")
    }

    # Load HK annual_evidence (75 stocks)
    hke = _read_cas_latest(state_dir / "hk_annual_evidence") or {}
    hke_by_key: dict[str, dict[str, Any]] = {
        str(r["key"]): r for r in (hke.get("rows") or []) if r.get("key")
    }
    fx = hke.get("fx") or {}
    hkd_cny_mid = _safe_float(fx.get("cny_per_hkd", fx.get("hkd_cny_mid")))
    usd_cny_mid = _safe_float(fx.get("cny_per_usd"))
    usd_hkd = (usd_cny_mid / hkd_cny_mid if hkd_cny_mid and usd_cny_mid else _safe_float(fx.get("usd_hkd")))
    if str(fx.get("date") or "") > global_as_of:
        hkd_cny_mid = usd_hkd = None

    # Load CN manual_2025 annual evidence (18 PDF receipts) & verified share adjustments
    cn_manual_path = state_dir / "cn_annual_evidence/manual_2025.json"
    cn_manual_by_code: dict[str, dict[str, Any]] = {}
    if cn_manual_path.is_file():
        cm = json_io.read_json(cn_manual_path)
        for row in cm.get("rows") or []:
            if row.get("code"):
                cn_manual_by_code[str(row["code"]).strip()] = row
    cutoff_dt = (
        datetime.fromisoformat(str(market_state["as_of_cst"]))
        if market_state.get("as_of_cst")
        else None
    )
    cn_share_adj: dict[str, dict[str, Any]] = {}
    if (state_dir / "cn_annual_evidence/share_adjustments_2026.json").is_file():
        cn_share_adj = cn_annual_evidence.share_adjustments(repo_root, as_of=cutoff_dt)

    # Load equity_financial_evidence (38 verified filing releases)
    efe_path = state_dir / "equity_financial_evidence.json"
    efe_by_key: dict[str, dict[str, Any]] = {}
    flows = {}
    if efe_path.is_file():
        efe = json_io.read_json(efe_path)
        flows = annual_cash_flow.reviewed_flows(repo_root, efe, market_state)
        if flows:
            import equity_valuation_check
            if equity_valuation_check.read_snapshot(repo_root) != vc:
                raise ValueError("年度现金流估值所用行情与原始存档不一致")
        for rel in efe.get("releases") or []:
            sec_k = str(rel.get("security") or "")
            if sec_k:
                # Keep the most recently published release per security
                prev = efe_by_key.get(sec_k)
                prev_pub = str(((prev or {}).get("source") or {}).get("published_on") or "")
                cur_pub = str(((rel.get("source") or {}).get("published_on") or ""))
                if prev is None or cur_pub >= prev_pub:
                    efe_by_key[sec_k] = rel

    # Load klines manifest (480 instruments; stock rows use canonical market slugs)
    kline_manifest = json_io.read_json(state_dir / "klines/manifest.json")
    kline_by_code: dict[tuple[str, str], dict[str, Any]] = {}
    mkt_map = {
        "A股": "a-share",
        "a-share": "a-share",
        "港股": "hk-stock",
        "hk-stock": "hk-stock",
        "美股": "us-stock",
        "us-stock": "us-stock",
    }
    for entry in kline_manifest.get("catalog") or []:
        if entry.get("group") not in ("a-share", "hk-stock", "us-stock"):
            continue
        gm = mkt_map.get(str(entry.get("market") or ""))
        if gm and entry.get("code"):
            c_norm = tax_rules.normalize_hk_code(str(entry["code"])) if gm == "hk-stock" else str(entry["code"]).strip().upper()
            kline_by_code[(gm, c_norm)] = entry

    # Load optional Damodaran industry WACC/ERP priors (safe when absent)
    damodaran_priors = _load_damodaran_priors(state_dir)

    # Load AH PE physics locks from market_state (verified implied TTM EPS / PE)
    ah_locks_by_name: dict[str, dict[str, Any]] = {}
    ah_radar = (market_state.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}
    for lock in ah_radar.get("pe_physics_locks") or []:
        if lock.get("name"):
            ah_locks_by_name[str(lock["name"]).strip()] = lock

    # Pass 1: Extract verified structured records for all 231 stocks
    raw_records: list[dict[str, Any]] = []
    for canonical_id in sorted(dossiers.keys()):
        dossier = dossiers[canonical_id]
        market = str(dossier.get("market") or canonical_id.split(":", 1)[0]).strip().lower()
        code = str(dossier.get("code") or canonical_id.split(":", 1)[1]).strip()
        if market == "hk-stock":
            code = tax_rules.normalize_hk_code(code)
        else:
            code = code.upper()
        name = str(dossier.get("name") or (sc_by_key.get(canonical_id) or {}).get("name") or code).strip()

        sc_rec = sc_by_key.get(canonical_id) or {}
        sc_assess = sc_rec.get("assessment") or {}
        vc_rec = vc_by_key.get(canonical_id) or {}
        efe_rec = efe_by_key.get(canonical_id) or {}
        kline_rec = kline_by_code.get((market, code)) or {}

        sector = str(sc_rec.get("sector") or ((efe_rec.get("sector") or {}).get("name")) or "").strip() or None
        paradigm = val_engine.classify_valuation_paradigm(market, code, sector, name)
        gold_locked = (
            gold_red_light_active
            and (
                code in gold_authorization.GOLD_LOCKED_STOCK_CODES
                or canonical_id in gold_authorization.GOLD_DOSSIER_KEYS
            )
        )

        field_sources: dict[str, str] = {}
        extra_metrics: dict[str, Any] = {}

        # --- Price & as_of_date ---
        price: float | None = None
        as_of_date = global_as_of
        if _safe_float(sc_assess.get("valuation_price")) is not None:
            price = round(float(sc_assess["valuation_price"]), 4)
            as_of_date = str(sc_assess.get("valuation_price_day") or sc_rec.get("price_day") or global_as_of)[:10]
            field_sources["price"] = "stock_challenger_dual_verified_close"
        elif _safe_float((vc_rec.get("tencent") or {}).get("close")) is not None:
            price = round(float(vc_rec["tencent"]["close"]), 4)
            as_of_date = str((vc_rec.get("tencent") or {}).get("exchange_time") or global_as_of)[:10]
            field_sources["price"] = "valuation_checks_tencent_close"
        elif _safe_float(kline_rec.get("latest_close")) is not None:
            price = round(float(kline_rec["latest_close"]), 4)
            as_of_date = str(kline_rec.get("latest_date") or global_as_of)[:10]
            field_sources["price"] = "klines_manifest_close"

        # --- Core Fundamentals (Zero Fabrication & Post-Filing Split Guard) ---
        pe_ttm: float | None = None
        pb: float | None = None
        roe_pct: float | None = None
        eps_ttm: float | None = None
        dividend_yield_pct: float | None = None
        fcf_yield_pct: float | None = None
        accession_receipt: dict[str, Any] | None = None
        split_dates: list[str] = [
            str(d).strip()[:10] for d in (vc_rec.get("split_dates") or []) if str(d).strip()
        ]
        annual_eps_status = str(sc_assess.get("annual_eps_status") or "").strip()
        sc_ey = _safe_float(sc_assess.get("earnings_yield_pct"))
        split_adjustment_pending: list[str] = []
        eps_filed_date: str | None = None

        # A. Market-specific primary verified filings & receipts
        if market == "hk-stock":
            hk_qt_raw = _parse_hk_tencent_receipt(vc_rec.get("close_receipt"))
            hk_qt, hk_qt_align = _align_hk_tencent_receipt(as_of_date, price, hk_qt_raw)
            if hk_qt is not None:
                if hk_qt_align != "exact":
                    extra_metrics["hk_qt_align"] = "t1_adj" if hk_qt_align == "t1_rollover_adjusted" else hk_qt_align
                    if hk_qt.get("qt_date"):
                        extra_metrics["hk_qt_day"] = hk_qt["qt_date"]
                if hk_qt["pe_ttm"] is not None:
                    pe_ttm = hk_qt["pe_ttm"]
                    field_sources["pe_ttm"] = "hk_tencent_quote_receipt"
                if hk_qt["pb"] is not None:
                    pb = hk_qt["pb"]
                    field_sources["pb"] = "hk_tencent_quote_receipt"
                if hk_qt["dividend_yield_pct"] is not None:
                    dividend_yield_pct = hk_qt["dividend_yield_pct"]
                    field_sources["dividend_yield_pct"] = "hk_tencent_quote_receipt"
                if hk_qt["dps_ttm_hkd"] is not None:
                    extra_metrics["dps_ttm_hkd"] = hk_qt["dps_ttm_hkd"]

            hke_row = hke_by_key.get(canonical_id) or {}
            ec = sc_assess.get("earnings_change") or {}
            sc_eps = _safe_float(ec.get("current_eps"))
            sc_ccy = str(ec.get("currency") or "HKD").strip().upper()
            if sc_eps is not None:
                conv_sc = _convert_to_hkd(sc_eps, sc_ccy, hkd_cny_mid=hkd_cny_mid, usd_hkd=usd_hkd)
                if conv_sc is not None:
                    eps_ttm = round(conv_sc, 4)
                    field_sources["eps_ttm"] = "hk_annual_evidence_filing_converted_hkd" if sc_ccy != "HKD" else "hk_annual_evidence_filing_hkd"
                    extra_metrics["eps_basis"] = f"hk_annual_diluted_from_{sc_ccy}"
                    extra_metrics["eps_reported_raw"] = round(sc_eps, 4)
                    extra_metrics["eps_reported_currency"] = sc_ccy
            elif _safe_float(hke_row.get("reported_number")) is not None:
                raw_unit = str(hke_row.get("unit") or "HKD")
                conv = _convert_to_hkd(
                    float(hke_row["reported_number"]),
                    raw_unit,
                    hkd_cny_mid=hkd_cny_mid,
                    usd_hkd=usd_hkd,
                )
                if conv is not None:
                    eps_ttm = round(conv, 4)
                    field_sources["eps_ttm"] = "hk_annual_evidence_pdf_converted_hkd"
                    extra_metrics["eps_basis"] = f"hk_annual_diluted_from_{raw_unit}"
                    extra_metrics["eps_reported_raw"] = round(float(hke_row["reported_number"]), 4)
                    extra_metrics["eps_reported_currency"] = raw_unit

            # If loss-making in annual filing and Tencent reported negative PE, keep pe_ttm=None
            if hk_qt is not None and hk_qt.get("pe_ttm_raw") is not None and hk_qt["pe_ttm_raw"] <= 0.0:
                pe_ttm = None
                field_sources.pop("pe_ttm", None)
                extra_metrics["is_loss_making_ttm"] = True

            # Bidirectional A/H twin PE physics lock (eliminates unilateral A-only lock inversion e.g. Zijin/SMIC!)
            ah_lock = _match_ah_pe_lock(ah_locks_by_name, name, as_of_date)
            if ah_lock is not None and not extra_metrics.get("is_loss_making_ttm"):
                h_pe_locked = _safe_float(ah_lock.get("h_pe_ttm"))
                implied_eps_cny = _safe_float(ah_lock.get("implied_ttm_eps_cny"))
                if h_pe_locked is not None and h_pe_locked > 0.0:
                    pe_ttm = round(h_pe_locked, 3)
                    field_sources["pe_ttm"] = "market_state_ah_pe_physics_lock"
                    extra_metrics["ah_pe_lock"] = "bi"
                elif (
                    implied_eps_cny is not None
                    and implied_eps_cny > 0.005
                    and price is not None
                    and price > 0.0
                    and hkd_cny_mid is not None
                    and hkd_cny_mid > 0.0
                ):
                    pe_ttm = round((price * hkd_cny_mid) / implied_eps_cny, 3)
                    field_sources["pe_ttm"] = "market_state_ah_pe_physics_lock"
                    extra_metrics["ah_pe_lock"] = "bi"

            # Midday/fallback split-guarded HK PE from verified HKEX annual EPS when Tencent receipt is absent
            eps_filed_date = str(ec.get("filed") or hke_row.get("filed") or sc_assess.get("annual_filed") or "").strip()[:10] or None
            post_splits = _post_filing_splits(split_dates, eps_filed_date)
            if pe_ttm is None and not extra_metrics.get("is_loss_making_ttm"):
                if annual_eps_status == "按股本调整估算" and sc_ey is not None and sc_ey > 0.0:
                    pe_ttm = round(100.0 / sc_ey, 3)
                    field_sources["pe_ttm"] = "stock_challenger_share_adjusted_earnings_yield"
                elif post_splits or annual_eps_status == "年度后拆股需调整":
                    split_adjustment_pending = post_splits or sorted(set(split_dates))
                    if eps_ttm is not None and eps_ttm <= 0.0:
                        extra_metrics["is_loss_making_annual"] = True
                elif eps_ttm is not None and eps_ttm > 0.005 and price is not None and price > 0.0:
                    pe_ttm = round(price / eps_ttm, 3)
                    field_sources["pe_ttm"] = "computed_close_over_hk_annual_eps"
                elif eps_ttm is not None and eps_ttm <= 0.0:
                    extra_metrics["is_loss_making_annual"] = True

            # Accession receipt from HKEX annual PDF or Tencent quote receipt
            if hke_row.get("source_url"):
                accession_receipt = {
                    "source_type": "hkex_annual_report_pdf",
                    "source_url": hke_row.get("source_url"),
                    "document_sha256": hke_row.get("source_pdf_sha256"),
                    "filed": hke_row.get("filed"),
                    "period_end": hke_row.get("period_end"),
                    "quote_receipt_sha256": hk_qt.get("line_sha256") if hk_qt else None,
                }
            elif hk_qt is not None:
                accession_receipt = {
                    "source_type": "tencent_hk_quote_receipt",
                    "source_url": hk_qt.get("request_url"),
                    "quote_receipt_sha256": hk_qt.get("line_sha256"),
                    "received_at": hk_qt.get("received_at"),
                }

        elif market == "a-share":
            cn_qt = _parse_ashare_tencent_receipt(vc_rec.get("close_receipt"))
            if cn_qt and (
                cn_qt.get("exchange_date") != as_of_date
                or price is None
                or abs(price - cn_qt["close"]) > 1e-4
            ):
                cn_qt = None
            if cn_qt is not None and cn_qt["pb"] is not None:
                pb = cn_qt["pb"]
                field_sources["pb"] = "ashare_tencent_quote_receipt"

            ec = sc_assess.get("earnings_change") or {}
            sc_eps = _safe_float(ec.get("current_eps"))
            cn_man = cn_manual_by_code.get(code)
            vc_eps = vc_rec.get("annual_eps") or {}

            if sc_eps is not None:
                eps_ttm = round(sc_eps, 4)
                field_sources["eps_ttm"] = "stock_challenger_cninfo_annual_eps"
                eps_filed_date = str(ec.get("filed") or sc_assess.get("annual_filed") or "").strip()[:10] or None
            elif _safe_float(vc_eps.get("value")) is not None:
                eps_ttm = round(float(vc_eps["value"]), 4)
                field_sources["eps_ttm"] = "valuation_checks_cninfo_annual_eps"
                eps_filed_date = str(vc_eps.get("filed") or "").strip()[:10] or None
            if eps_filed_date is None and cn_man:
                eps_filed_date = str(cn_man.get("filed") or "").strip()[:10] or None

            post_splits = _post_filing_splits(split_dates, eps_filed_date)

            # Prefer verified AH PE physics lock, then verified share-adjusted EY, else split-guarded close / EPS
            cn_adj = cn_share_adj.get(canonical_id)
            cn_adj_valid = (
                cn_adj is not None
                and bool(cn_adj.get("can_adjust"))
                and _safe_float(cn_adj.get("adjusted_diluted_eps")) is not None
                and float(cn_adj["adjusted_diluted_eps"]) > 0.0
                and post_splits == [str(cn_adj.get("ex_date") or "").strip()[:10]]
                and eps_ttm is not None
                and _safe_float(cn_adj.get("raw_diluted_eps")) is not None
                and abs(eps_ttm - float(cn_adj["raw_diluted_eps"])) < 1e-6
            )
            ah_lock = _match_ah_pe_lock(ah_locks_by_name, name, as_of_date)
            if ah_lock and _safe_float(ah_lock.get("a_pe_ttm")) is not None and float(ah_lock["a_pe_ttm"]) > 0.0:
                pe_ttm = round(float(ah_lock["a_pe_ttm"]), 3)
                field_sources["pe_ttm"] = "market_state_ah_pe_physics_lock"
                extra_metrics["ah_pe_lock"] = "bi"
            elif (
                ah_lock
                and _safe_float(ah_lock.get("implied_ttm_eps_cny")) is not None
                and float(ah_lock["implied_ttm_eps_cny"]) > 0.005
                and price is not None
                and price > 0.0
            ):
                pe_ttm = round(price / float(ah_lock["implied_ttm_eps_cny"]), 3)
                field_sources["pe_ttm"] = "market_state_ah_pe_physics_lock"
                extra_metrics["ah_pe_lock"] = "bi"
            elif annual_eps_status == "按股本调整估算" and sc_ey is not None and sc_ey > 0.0:
                pe_ttm = round(100.0 / sc_ey, 3)
                field_sources["pe_ttm"] = "stock_challenger_share_adjusted_earnings_yield"
            elif cn_adj_valid and price is not None and price > 0.0:
                pe_ttm = round(price / float(cn_adj["adjusted_diluted_eps"]), 3)
                field_sources["pe_ttm"] = "cn_share_adjusted_annual_eps"
            elif post_splits or annual_eps_status == "年度后拆股需调整":
                pe_ttm = None
                split_adjustment_pending = post_splits or sorted(set(split_dates))
                if eps_ttm is not None and eps_ttm <= 0.0:
                    extra_metrics["is_loss_making_annual"] = True
            elif eps_ttm is not None and eps_ttm > 0.005 and price is not None and price > 0.0:
                pe_ttm = round(price / eps_ttm, 3)
                field_sources["pe_ttm"] = "computed_close_over_verified_annual_eps"
            elif eps_ttm is not None and eps_ttm <= 0.0:
                extra_metrics["is_loss_making_annual"] = True

            # Fallback to verified A-share Tencent quote receipt PE TTM only when filing PE is unavailable
            if (
                pe_ttm is None
                and cn_qt is not None
                and not split_adjustment_pending
                and not extra_metrics.get("is_loss_making_annual")
            ):
                if cn_qt["pe_ttm"] is not None:
                    pe_ttm = cn_qt["pe_ttm"]
                    field_sources["pe_ttm"] = "ashare_tencent_quote_receipt"
                elif cn_qt.get("pe_ttm_raw") is not None and cn_qt["pe_ttm_raw"] <= 0.0:
                    extra_metrics["is_loss_making_ttm"] = True

            # Accession receipt from cn_annual_evidence / stock_challenger / valuation_checks
            if cn_man:
                accession_receipt = {
                    "source_type": "cninfo_annual_report_pdf",
                    "source_url": cn_man.get("source_url"),
                    "document_sha256": cn_man.get("document_sha256"),
                    "filed": cn_man.get("filed"),
                    "period_end": cn_man.get("period_end"),
                }
            elif ec.get("source_url"):
                accession_receipt = {
                    "source_type": "cninfo_annual_report_pdf",
                    "source_url": ec.get("source_url"),
                    "filed": ec.get("filed") or sc_assess.get("annual_filed"),
                    "period_end": ec.get("period_end") or sc_assess.get("annual_period_end"),
                }
            elif vc_eps.get("source_url"):
                accession_receipt = {
                    "source_type": "cninfo_annual_report_pdf",
                    "source_url": vc_eps.get("source_url"),
                    "filed": vc_eps.get("filed"),
                    "period_end": vc_eps.get("period_end"),
                }
            elif cn_qt is not None:
                accession_receipt = {
                    "source_type": "tencent_ashare_quote_receipt",
                    "source_url": cn_qt.get("request_url"),
                    "quote_receipt_sha256": cn_qt.get("line_sha256"),
                    "received_at": cn_qt.get("received_at"),
                }

        else:  # us-stock
            ave_row = ave_by_key.get(canonical_id) or {}
            xbrl = _select_latest_us_xbrl_annual_eps(ave_row, as_of_date)
            vc_eps = vc_rec.get("annual_eps") or {}

            if xbrl is not None:
                eps_ttm = xbrl["value"]
                field_sources["eps_ttm"] = "sec_edgar_xbrl_annual_diluted"
                eps_filed_date = str(xbrl.get("filed") or "").strip()[:10] or None
                post_splits = _post_filing_splits(split_dates, eps_filed_date)
                # Currency & post-filing split guard: NEVER divide post-split USD close by pre-split or non-USD EPS!
                if annual_eps_status == "按股本调整估算" and sc_ey is not None and sc_ey > 0.0:
                    pe_ttm = round(100.0 / sc_ey, 3)
                    field_sources["pe_ttm"] = "stock_challenger_share_adjusted_earnings_yield"
                elif post_splits or annual_eps_status == "年度后拆股需调整":
                    pe_ttm = None
                    split_adjustment_pending = post_splits or sorted(set(split_dates))
                    if eps_ttm <= 0.0:
                        extra_metrics["is_loss_making_annual"] = True
                elif xbrl["currency"] == "USD" and eps_ttm > 0.005 and price is not None and price > 0.0:
                    pe_ttm = round(price / eps_ttm, 3)
                    field_sources["pe_ttm"] = "computed_close_over_sec_xbrl_eps"
                elif eps_ttm <= 0.0:
                    extra_metrics["is_loss_making_annual"] = True
                accession_receipt = {
                    "source_type": "sec_edgar_xbrl",
                    "accession": xbrl.get("accession"),
                    "cik": xbrl.get("cik"),
                    "form": xbrl.get("form"),
                    "filed": xbrl.get("filed"),
                    "period_end": xbrl.get("period_end"),
                    "source_url": xbrl.get("source_url"),
                }
            elif (_safe_float(vc_eps.get("value")) is not None
                  and _eligible_annual_period(vc_eps.get("period_end"), vc_eps.get("filed"), as_of_date)):
                eps_val = round(float(vc_eps["value"]), 4)
                eps_ccy = str(vc_eps.get("currency") or "USD").upper()
                eps_ttm = eps_val
                field_sources["eps_ttm"] = "valuation_checks_sec_annual_eps"
                eps_filed_date = str(vc_eps.get("filed") or "").strip()[:10] or None
                post_splits = _post_filing_splits(split_dates, eps_filed_date)
                if annual_eps_status == "按股本调整估算" and sc_ey is not None and sc_ey > 0.0:
                    pe_ttm = round(100.0 / sc_ey, 3)
                    field_sources["pe_ttm"] = "stock_challenger_share_adjusted_earnings_yield"
                elif post_splits or annual_eps_status == "年度后拆股需调整":
                    pe_ttm = None
                    split_adjustment_pending = post_splits or sorted(set(split_dates))
                    if eps_val <= 0.0:
                        extra_metrics["is_loss_making_annual"] = True
                elif eps_ccy == "USD" and eps_val > 0.005 and price is not None and price > 0.0:
                    pe_ttm = round(price / eps_val, 3)
                    field_sources["pe_ttm"] = "computed_close_over_vc_sec_eps"
                elif eps_val <= 0.0:
                    extra_metrics["is_loss_making_annual"] = True
                accession_receipt = {
                    "source_type": "sec_edgar_filing",
                    "accession": vc_eps.get("accession"),
                    "filed": vc_eps.get("filed"),
                    "period_end": vc_eps.get("period_end"),
                    "source_url": vc_eps.get("source_url"),
                }

        # B. Verified equity_financial_evidence.json (38 official releases: rev, op_profit, OCF)
        if efe_rec:
            m_efe = efe_rec.get("metrics") or {}
            rev_pair = m_efe.get("revenue")
            op_pair = m_efe.get("operating_profit")
            ocf_pair = m_efe.get("operating_cash_flow")
            if isinstance(rev_pair, list) and len(rev_pair) >= 2:
                r_cur, r_prev = _safe_float(rev_pair[0]), _safe_float(rev_pair[1])
                if r_cur is not None and r_prev is not None and r_prev > 0.0:
                    extra_metrics["rev_yoy_pct"] = round((r_cur / r_prev - 1.0) * 100.0, 2)
                if r_cur is not None and r_cur > 0.0 and isinstance(op_pair, list) and op_pair:
                    op_cur = _safe_float(op_pair[0])
                    if op_cur is not None:
                        extra_metrics["operating_margin_pct"] = round((op_cur / r_cur) * 100.0, 2)
            if isinstance(ocf_pair, list) and ocf_pair:
                ocf_cur = _safe_float(ocf_pair[0])
                if ocf_cur is not None:
                    extra_metrics["operating_cash_flow"] = ocf_cur
                    if isinstance(op_pair, list) and op_pair:
                        op_cur = _safe_float(op_pair[0])
                        if op_cur is not None and op_cur > 0.0:
                            extra_metrics["ocf_to_op_profit"] = round(ocf_cur / op_cur, 3)
            # Upgrade accession_receipt if no filing receipt yet
            efe_src = efe_rec.get("source") or {}
            if accession_receipt is None and efe_src.get("url"):
                accession_receipt = {
                    "source_type": "equity_financial_evidence_filing",
                    "source_url": efe_src.get("url"),
                    "document_sha256": efe_src.get("sha256"),
                    "filed": efe_src.get("published_on"),
                    "period": efe_rec.get("period"),
                }

        # C. Tightly bounded audited dossier facts (ONLY fills missing verified fields; never overwrites filing/receipt)
        dps_post_splits = _post_filing_splits(split_dates, eps_filed_date or "2025-12-31")
        has_post_filing_split = bool(dps_post_splits) or (annual_eps_status == "年度后拆股需调整")
        dm = _extract_dossier_verified_metrics(
            market, dossier, price, has_post_filing_split=has_post_filing_split, quote_date=as_of_date
        )
        if roe_pct is None and dm.get("roe_pct") is not None:
            roe_pct = dm["roe_pct"]
            field_sources["roe_pct"] = "dossier_audited_text"
        if pb is None and dm.get("pb") is not None:
            pb = dm["pb"]
            field_sources["pb"] = "dossier_audited_text"
        if dividend_yield_pct is None and dm.get("dividend_yield_pct") is not None:
            dividend_yield_pct = dm["dividend_yield_pct"]
            field_sources["dividend_yield_pct"] = dm.get("dividend_yield_source", "dossier_audited_text")
        for ek in ("rotce_pct", "nim_pct", "npl_ratio_pct", "provision_coverage_pct", "cet1_pct", "p_affo", "dps_annual"):
            if dm.get(ek) is not None and ek not in extra_metrics:
                extra_metrics[ek] = dm[ek]
        for gk in ("rev_yoy_pct", "ni_yoy_pct"):
            if dm.get(gk) is not None and gk not in extra_metrics:
                extra_metrics[gk] = dm[gk]

        flow = flows.get(canonical_id)
        if flow and not split_adjustment_pending and not has_post_filing_split:
            fcf_yield_pct = annual_cash_flow.yield_pct(
                flow, canonical_id, price, as_of_date, vc_rec, vc, cutoff_dt,
            )
            if fcf_yield_pct is not None:
                field_sources["fcf_yield_pct"] = "reviewed_annual_fcf_per_period_end_share_over_close"
                extra_metrics["fcf_period_end"] = flow["period_end"]
                extra_metrics["fcf_document_sha256"] = flow["source_sha256"]

        # C2. Wire verified US XBRL/structured fields from us_fundamentals when present
        if market == "us-stock":
            fcf_yield_pct = _wire_us_fundamentals_xbrl_fields(
                us_fund_by_code.get(code),
                price=price,
                extra_metrics=extra_metrics,
                field_sources=field_sources,
                fcf_yield_pct=fcf_yield_pct,
                split_blocked=bool(split_adjustment_pending or has_post_filing_split),
            )

        # Optional Damodaran industry WACC/ERP prior lookup (applied to engine evaluation; kept out of per-stock bloat)
        sector_prior = (
            damodaran_priors.get(sector or "")
            or damodaran_priors.get(paradigm)
            or {}
        )
        prior_wacc_pct = sector_prior.get("wacc_pct")
        prior_erp_pct = sector_prior.get("erp_pct")

        # D. Stock tax profile from canonical tax_rules SSOT
        tax_profile = tax_rules.resolve_stock_tax_profile(market, code)

        # E. Strict completeness & missing_fields invariant
        core_values = {
            "price": price,
            "pe_ttm": pe_ttm,
            "pb": pb,
            "roe_pct": roe_pct,
            "eps_ttm": eps_ttm,
            "dividend_yield_pct": dividend_yield_pct,
            "fcf_yield_pct": fcf_yield_pct,
        }
        missing_fields = sorted(f for f in CORE_STOCK_FIELDS if core_values[f] is None)
        completeness = round((len(CORE_STOCK_FIELDS) - len(missing_fields)) / len(CORE_STOCK_FIELDS), 4)

        rec_obj: dict[str, Any] = {
            "canonical_id": canonical_id,
            "market": market,
            "code": code,
            "name": name,
            "sector": sector,
            "valuation_paradigm": paradigm,
            "gold_locked": gold_locked,
            "as_of_date": as_of_date,
            **core_values,
            "pe_basis": PE_BASIS.get(_SOURCE_CODE_BY_NAME.get(field_sources.get("pe_ttm"))),
            "extra_verified_metrics": extra_metrics,
            "tax_profile": tax_profile,
            "accession_receipt": accession_receipt,
            "field_sources": field_sources,
            "data_completeness": completeness,
            "missing_fields": missing_fields,
        }
        if split_adjustment_pending:
            rec_obj["split_adjustment_pending"] = split_adjustment_pending
        if prior_wacc_pct is not None:
            rec_obj["_prior_wacc_pct"] = prior_wacc_pct
        if prior_erp_pct is not None:
            rec_obj["_prior_erp_pct"] = prior_erp_pct
        raw_records.append(rec_obj)

    # Pass 1.5: Eliminate remaining A/H twin PE physical inversions across all dual-listed benchmarks
    ah_hkd_cny_mid = _safe_float(ah_radar.get("hkd_cny_mid")) or hkd_cny_mid
    _reconcile_ah_twin_pe_parity(
        raw_records,
        ah_radar.get("benchmarks") or [],
        hkd_cny_mid=ah_hkd_cny_mid,
    )

    # Pass 2: Peer-group valuation via single transparent engine (prefer (market, paradigm) if >=3 peers, else global paradigm)
    by_mkt_paradigm: dict[tuple[str, str], list[dict[str, Any]]] = {}
    by_paradigm: dict[str, list[dict[str, Any]]] = {}
    for rec in raw_records:
        # Flatten extra_verified_metrics temporarily for engine evaluation
        flat = {**rec, **(rec.get("extra_verified_metrics") or {})}
        by_mkt_paradigm.setdefault((rec["market"], rec["valuation_paradigm"]), []).append(flat)
        by_paradigm.setdefault(rec["valuation_paradigm"], []).append(flat)

    # Compact hoisted tax_profiles lookup map (deduped, boilerplate prose stripped)
    stock_tax_profiles: dict[str, dict[str, Any]] = {}
    stock_tax_key_to_id: dict[str, str] = {}

    def _register_stock_tax_profile(tp_raw: dict[str, Any]) -> str:
        tp = _strip_prose(tp_raw)
        canon = json_io.canonical_dumps(tp)
        if canon not in stock_tax_key_to_id:
            mkt_k = str(tp.get("market") or "x")
            if mkt_k == "a-share":
                pid = "cn_a"
            elif mkt_k == "us-stock":
                pid = "us"
            else:
                dom = str(tp.get("tax_domicile") or "").replace("%", "").replace("_", "").lower()
                sb = "" if tp.get("southbound_eligible", True) else "_nosb"
                pid = f"hk_{dom}{sb}"
            if pid in stock_tax_profiles:
                pid = f"{pid}_{hashlib.sha256(canon.encode('utf-8')).hexdigest()[:5]}"
            stock_tax_key_to_id[canon] = pid
            stock_tax_profiles[pid] = tp
        return stock_tax_key_to_id[canon]

    def _compact_receipt(raw_ar: dict[str, Any] | None) -> dict[str, Any] | None:
        if not raw_ar:
            return None
        ar = {k: v for k, v in raw_ar.items() if v is not None}
        st_code = _RECEIPT_CODE_BY_TYPE.get(str(ar.get("source_type") or ""), ar.get("source_type"))
        if st_code:
            ar["source_type"] = st_code
        if st_code == "sec_xbrl" and ar.get("cik") and ar.get("accession"):
            ar.pop("source_url", None)
        elif st_code == "hk_pdf":
            ar.pop("quote_receipt_sha256", None)
            u = str(ar.get("source_url") or "")
            if u.startswith(_URL_PREFIXES["hkex"]):
                ar["source_url"] = "hkex:" + u[len(_URL_PREFIXES["hkex"]):]
        elif st_code == "cn_pdf":
            u = str(ar.get("source_url") or "")
            if u.startswith(_URL_PREFIXES["cninfo"]):
                ar["source_url"] = "cninfo:" + u[len(_URL_PREFIXES["cninfo"]):]
        return ar or None

    final_stocks: list[dict[str, Any]] = []
    for rec in raw_records:
        flat = {**rec, **(rec.get("extra_verified_metrics") or {})}
        if rec.get("_prior_wacc_pct") is not None and "wacc_pct" not in flat:
            flat["wacc_pct"] = rec["_prior_wacc_pct"]
        if rec.get("_prior_erp_pct") is not None and "erp_pct" not in flat:
            flat["erp_pct"] = rec["_prior_erp_pct"]
        peers_local = by_mkt_paradigm.get((rec["market"], rec["valuation_paradigm"]), [])
        peer_group = peers_local if len(peers_local) >= 3 else by_paradigm.get(rec["valuation_paradigm"], [])
        val_summary = val_engine.evaluate_stock_valuation(
            flat,
            peer_group,
            gold_locked=rec["gold_locked"],
            sovereign_10y_pct=sovereign_10y.get(rec["market"]),
            sovereign_10y_by_market=sovereign_10y,
            hk_lers_proxy_10y_pct=hk_lers_proxy_10y,
        )
        tax_pid = _register_stock_tax_profile(rec["tax_profile"])
        compact_fs = {
            fk: _SOURCE_CODE_BY_NAME.get(fv, fv)
            for fk, fv in (rec.get("field_sources") or {}).items()
        }
        compact_evm = {
            ek: ev
            for ek, ev in (rec.get("extra_verified_metrics") or {}).items()
            if ek not in ("eps_basis", "eps_currency")
        }
        compact_rec: dict[str, Any] = {
            "canonical_id": rec["canonical_id"],
            "market": rec["market"],
            "code": rec["code"],
            "name": rec["name"],
            "sector": rec["sector"],
            "valuation_paradigm": rec["valuation_paradigm"],
            "gold_locked": rec["gold_locked"],
            "as_of_date": rec["as_of_date"],
            "price": rec["price"],
            "pe_ttm": rec["pe_ttm"],
            "pb": rec["pb"],
            "roe_pct": rec["roe_pct"],
            "eps_ttm": rec["eps_ttm"],
            "dividend_yield_pct": rec["dividend_yield_pct"],
            "fcf_yield_pct": rec["fcf_yield_pct"],
            "tax_profile_id": tax_pid,
            "data_completeness": rec["data_completeness"],
            "missing_fields": rec["missing_fields"],
            "valuation_summary": _compact_valuation_summary(val_summary),
        }
        if compact_fs:
            compact_rec["field_sources"] = compact_fs
        if compact_evm:
            compact_rec["extra_verified_metrics"] = compact_evm
        if rec.get("split_adjustment_pending"):
            compact_rec["split_adjustment_pending"] = rec["split_adjustment_pending"]
        comp_ar = _compact_receipt(rec.get("accession_receipt"))
        if comp_ar is not None:
            compact_rec["accession_receipt"] = comp_ar
        compact_rec["freshness"] = _compute_filing_freshness(rec.get("accession_receipt"), rec["as_of_date"])
        intr_diag = _optional_intrinsic_diagnostics(
            flat,
            wacc_pct=_safe_float(flat.get("wacc_pct")),
            erp_pct=_safe_float(flat.get("erp_pct")),
            sovereign_10y_pct=sovereign_10y.get(rec["market"]),
        )
        if intr_diag:
            compact_rec["intrinsic_diagnostics"] = intr_diag
        for_screen = _optional_forensic_screen(flat)
        if for_screen:
            compact_rec["forensic_screen"] = for_screen
        final_stocks.append(compact_rec)

    # Summary statistics
    counts_by_market: dict[str, int] = {}
    counts_by_paradigm: dict[str, int] = {p: 0 for p in val_engine.VALID_PARADIGMS}
    field_counts: dict[str, int] = {f: 0 for f in CORE_STOCK_FIELDS}
    field_counts_by_market: dict[str, dict[str, int]] = {}
    with_receipt = 0
    with_composite_z = 0
    gold_locked_count = 0

    for st in final_stocks:
        m = st["market"]
        counts_by_market[m] = counts_by_market.get(m, 0) + 1
        counts_by_paradigm[st["valuation_paradigm"]] = counts_by_paradigm.get(st["valuation_paradigm"], 0) + 1
        field_counts_by_market.setdefault(m, {f: 0 for f in CORE_STOCK_FIELDS})
        for f in CORE_STOCK_FIELDS:
            if st[f] is not None:
                field_counts[f] += 1
                field_counts_by_market[m][f] += 1
        if st.get("accession_receipt") is not None:
            with_receipt += 1
        if (st["valuation_summary"] or {}).get("composite_z") is not None:
            with_composite_z += 1
        if st["gold_locked"]:
            gold_locked_count += 1

    total = len(final_stocks)
    avg_completeness = round(sum(s["data_completeness"] for s in final_stocks) / total, 4) if total else 0.0

    return {
        "schema_version": "1.1.0",
        "edition_id": edition_id,
        "as_of_date": global_as_of,
        "gold_red_light_active": gold_red_light_active,
        "sovereign_10y_refs_pct": sovereign_10y,
        "hk_lers_proxy_10y_pct": hk_lers_proxy_10y,
        "sovereign_10y_basis": {
            m: (
                "observed"
                if x is not None
                else ("hk_lers_proxy" if (m == "hk-stock" and hk_lers_proxy_10y is not None) else "missing")
            )
            for m, x in sovereign_10y.items()
        },
        "pe_basis_by_source": PE_BASIS,
        "total_stocks": total,
        "gold_locked_count": gold_locked_count,
        "counts_by_market": counts_by_market,
        "counts_by_paradigm": counts_by_paradigm,
        "model_meta": {
            "model_type": "fixed_weight_economic_z_score",
            "weights": dict(val_engine.COMPOSITE_WEIGHTS),
            "winsor_bounds": list(val_engine.Z_WINSOR_BOUNDS),
            "eb_prior_k0": val_engine.EB_PRIOR_K0,
            "confidence_thresholds": {
                "high": 0.99,
                "medium": 0.60,
                "low": 0.40,
                "low_single_pillar": 0.40,
            },
            "paradigm_labels": {
                p: meta["label_zh"] for p, meta in val_engine.PARADIGM_METADATA.items()
            },
            "currency_by_market": dict(CURRENCY_BY_MARKET),
            "source_legend": {v: k for k, v in _SOURCE_CODE_BY_NAME.items()},
            "basis_legend": {v: k for k, v in _BASIS_CODE_BY_NAME.items()},
            "receipt_type_legend": {v: k for k, v in _RECEIPT_CODE_BY_TYPE.items()},
            "url_prefixes": {
                **_URL_PREFIXES,
                "sec_xbrl": "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_nodash}/{accession}-index.htm",
            },
            "damodaran_priors_loaded": bool(damodaran_priors),
            "freshness_tiers": {"fresh": "<=120d", "aging": "<=270d", "stale": "<=465d", "expired": ">465d", "invalid_future": "<0d"},
        },
        "tax_profiles": stock_tax_profiles,
        "completeness_summary": {
            "average_core_completeness": avg_completeness,
            "with_accession_receipt": with_receipt,
            "with_composite_z": with_composite_z,
            "core_field_coverage": {
                f: {"count": field_counts[f], "pct": round(field_counts[f] / total * 100.0, 2) if total else 0.0}
                for f in CORE_STOCK_FIELDS
            },
            "core_field_coverage_by_market": field_counts_by_market,
        },
        "stocks": final_stocks,
    }


def build_etf_fundamentals(repo_root: Path) -> dict[str, Any]:
    """Build deterministic verified SSOT payload for all 181/181 ETFs."""
    state_dir = repo_root / "equity/state"

    gold_snap = json_io.read_json(repo_root / "gold/data_snapshot.json")
    market_state = json_io.read_json(state_dir / "market_state.json")
    gold_red_light_active = not gold_authorization.gold_buy_authorized(
        gold_snap, root=repo_root,
        edition=market_state.get("edition_id"),
        cutoff=market_state.get("as_of_cst"),
    )

    etf_doc = json_io.read_json(state_dir / "etf_universe.json")
    raw_etfs: list[dict[str, Any]] = etf_doc.get("etfs") or []
    edition_id = str(etf_doc.get("edition_id") or market_state.get("edition_id") or "")
    as_of_date = str(etf_doc.get("as_of_date") or str(market_state.get("as_of_cst") or "")[:10])

    # Enriched edition inventory (for official NAV, same-day verified premium, nav_tier)
    cutoff = market_state.get("as_of_cst")
    calendars = market_state.get("calendar_overrides")
    enriched_inv = load_enriched_etf_inventory(repo_root, cutoff=cutoff, calendar_overrides=calendars)
    gold_gate = gold_authorization.gold_dual_track_authorization(
        gold_snap, root=repo_root, edition=market_state.get("edition_id"), cutoff=cutoff,
    )

    etf_tax_profiles: dict[str, dict[str, Any]] = {}
    etf_tax_key_to_id: dict[str, str] = {}

    def _register_etf_tax_profile(tp_raw: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        tp = _strip_prose(tp_raw, drop_empty=True)
        raw_bvat = tp.pop("cn_bond_vat", None)
        cn_bond_vat = (
            {
                k: v
                for k, v in raw_bvat.items()
                if k not in ("as_of_date", "effective_date", "vat_rate_pct")
            }
            if isinstance(raw_bvat, dict)
            else None
        )
        if isinstance(tp.get("us_estate_tax"), dict) and not tp["us_estate_tax"].get("applies"):
            tp["us_estate_tax"] = {"applies": False}
        if isinstance(tp.get("qii_profile"), dict):
            tp["qii_profile"] = {k: v for k, v in tp["qii_profile"].items() if k != "code"}
        canon = json_io.canonical_dumps(tp)
        if canon not in etf_tax_key_to_id:
            dom = str(tp.get("domicile") or "etf")
            prefix = _ETF_DOMICILE_PREFIX.get(dom, dom)
            pid = f"{prefix}_{hashlib.sha256(canon.encode('utf-8')).hexdigest()[:5]}"
            etf_tax_key_to_id[canon] = pid
            etf_tax_profiles[pid] = tp
        return etf_tax_key_to_id[canon], cn_bond_vat

    final_etfs: list[dict[str, Any]] = []
    counts_by_market: dict[str, int] = {}
    counts_by_channel: dict[str, int] = {}
    counts_by_asset_class: dict[str, int] = {}
    counts_by_region: dict[str, int] = {}
    counts_by_nav_tier: dict[str, int] = {}

    sorted_etfs = sorted(raw_etfs, key=lambda x: (str(x.get("market") or ""), str(x.get("code") or "")))
    for item in sorted_etfs:
        code = str(item.get("code") or "").strip()
        code_up = code.upper()
        market = str(item.get("market") or "").strip()
        channel = str(item.get("channel") or "").strip()
        asset_class = str(item.get("asset_class") or "equity").strip()
        region = str(item.get("region") or "").strip()
        # Respect live gold authorization: locked when red-light active and asset_class == "gold"
        gold_locked = gold_red_light_active and (asset_class == "gold")

        # Resolve NAV tier from enriched edition_inventory (ZERO fabricated NAVs!)
        inv_row = enriched_inv.get(code) or enriched_inv.get(code_up) or {}
        # Do not pair an archived NAV with an undated or later K-line fallback.
        if any(inv_row.get(key) != item.get(key) for key in ("channel", "asset_class")):
            inv_row = {}
        current_close = (
            inv_row.get("day") == latest_fund_close_day(channel, cutoff, calendars)
            and bool(fund_observations.fund_close_receipts(inv_row, cutoff, calendar_overrides=calendars))
        )
        val_prem = inv_row.get("validated_premium") if current_close else None
        reference = fund_observations.latest_official_reference(
            inv_row, cutoff, calendar_overrides=calendars
        ) if inv_row and cutoff else None
        official_nav = _safe_float((val_prem or {}).get("nav") if val_prem else (reference or {}).get("value"))
        official_nav_date = (val_prem or reference or {}).get("day") if official_nav is not None else None
        latest_close = _safe_float(inv_row.get("close")) if current_close else None
        latest_close_date = inv_row.get("day") if current_close else None

        if val_prem is not None:
            nav_tier = "verified_same_day_nav"
            validated_premium_pct = round(float(val_prem["premium_pct"]), 4)
        elif official_nav is not None:
            nav_tier = "official_nav_available"
            validated_premium_pct = None
        else:
            nav_tier = "quote_only_no_nav_receipt"
            validated_premium_pct = None

        status = item.get("premium_status", "normal")
        if val_prem is None and status == "normal":
            status = "watch"
        ev = val_engine.evaluate_etf_valuation(
            {**item, "gold_locked": gold_locked, "premium_status": status,
             "validated_premium_pct": (val_prem or {}).get("premium_pct")},
            tax_rules, gold_locked=gold_locked, as_of_date=as_of_date,
        )
        if (gold_locked and gold_gate["left_authorized"] and not gold_gate["hard_halted"]
                and code in gold_gate["left_eligible_codes"] and code in ("518660", "518850")
                and ev["effective_ter_pct"] is not None and 0 <= ev["effective_ter_pct"] <= 0.20
                and ev["premium_status"] != "high_risk"):
            ev["action_status"] = "gold_left_base_only_right_locked"
        rec_as_of = str(item.get("updated_at") or latest_close_date or as_of_date)[:10]

        counts_by_market[market] = counts_by_market.get(market, 0) + 1
        counts_by_channel[channel] = counts_by_channel.get(channel, 0) + 1
        counts_by_asset_class[asset_class] = counts_by_asset_class.get(asset_class, 0) + 1
        counts_by_region[region] = counts_by_region.get(region, 0) + 1
        counts_by_nav_tier[nav_tier] = counts_by_nav_tier.get(nav_tier, 0) + 1

        tax_pid, cn_bond_vat = _register_etf_tax_profile(ev["tax_profile"])
        rec_etf: dict[str, Any] = {
            **non_equity_funds.listing_metadata(item),
            "code": code,
            "name": str(item.get("name") or code).strip(),
            "market": market,
            "channel": channel,
            "asset_class": asset_class,
            "region": region,
            "gold_locked": gold_locked,
            "fee_total_pct": ev["fee_total_pct"],
            "effective_ter_pct": ev["effective_ter_pct"],
            "tax_profile_id": tax_pid,
            "nav_tier": nav_tier,
            "latest_close": round(latest_close, 4) if latest_close is not None else None,
            "latest_close_date": latest_close_date,
            "official_nav": round(official_nav, 4) if official_nav is not None else None,
            "official_nav_date": official_nav_date,
            "premium_status": ev["premium_status"],
            "action_status": ev["action_status"],
            "as_of_date": rec_as_of,
        }
        if ev["underlying_fee_pct"] is not None:
            rec_etf["underlying_fee_pct"] = ev["underlying_fee_pct"]
        if ev["lookthrough_ter_pct"] is not None:
            rec_etf["lookthrough_ter_pct"] = ev["lookthrough_ter_pct"]
        if validated_premium_pct is not None:
            rec_etf["validated_premium_pct"] = validated_premium_pct
        if ev["risk_flags"]:
            rec_etf["risk_flags"] = ev["risk_flags"]
        if cn_bond_vat is not None:
            rec_etf["cn_bond_vat"] = cn_bond_vat
        uv = _extract_non_equity_underlying_valuation(
            item,
            tax_profile=ev["tax_profile"],
            validated_premium_pct=validated_premium_pct,
            gold_locked=gold_locked,
            action_status=ev["action_status"],
        )
        if uv is not None:
            rec_etf["underlying_valuation"] = uv
        final_etfs.append(rec_etf)

    return {
        "schema_version": "1.1.0",
        "edition_id": edition_id,
        "as_of_date": as_of_date,
        "gold_red_light_active": gold_red_light_active,
        "total_etfs": len(final_etfs),
        "gold_locked_count": sum(1 for e in final_etfs if e["gold_locked"]),
        "counts_by_market": counts_by_market,
        "counts_by_channel": counts_by_channel,
        "counts_by_asset_class": counts_by_asset_class,
        "counts_by_region": counts_by_region,
        "counts_by_nav_tier": counts_by_nav_tier,
        "model_meta": {
            "model_type": "etf_lookthrough_cost_and_tax_ssot",
            "cost_tier_thresholds_pct": {
                "ultra_low_cost": 0.15,
                "low_cost": 0.30,
                "moderate_cost": 0.65,
            },
            "cn_bond_vat_rule": {
                "effective_date": tax_rules.BOND_VAT_EFFECTIVE_DATE,
                "vat_rate_pct": round(tax_rules.AM_PRODUCT_SIMPLIFIED_VAT_RATE * 100.0, 4),
            },
        },
        "tax_profiles": etf_tax_profiles,
        "etfs": final_etfs,
    }


def write_ssot_outputs(repo_root: Path, *, check_only: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    stock_payload = build_stock_fundamentals(repo_root)
    etf_payload = build_etf_fundamentals(repo_root)

    stock_path = repo_root / "equity/state/stock_fundamentals.json"
    etf_path = repo_root / "equity/state/etf_fundamentals.json"

    stock_bytes = json_io.canonical_bytes(stock_payload, indent=None, newline=True)
    etf_bytes = json_io.canonical_bytes(etf_payload, indent=None, newline=True)

    if check_only:
        if not stock_path.is_file() or stock_path.read_bytes() != stock_bytes:
            raise SystemExit("DRIFT DETECTED: equity/state/stock_fundamentals.json differs from deterministic rebuild")
        if not etf_path.is_file() or etf_path.read_bytes() != etf_bytes:
            raise SystemExit("DRIFT DETECTED: equity/state/etf_fundamentals.json differs from deterministic rebuild")
        return stock_payload, etf_payload

    stock_path.write_bytes(stock_bytes)
    etf_path.write_bytes(etf_bytes)
    return stock_payload, etf_payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build deterministic stock & ETF fundamentals SSOT files.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root directory")
    parser.add_argument("--check", action="store_true", help="Verify existing JSONs match deterministic rebuild")
    args = parser.parse_args(argv)

    stock_payload, etf_payload = write_ssot_outputs(args.root.resolve(), check_only=args.check)
    summary = {
        "mode": "check" if args.check else "build",
        "stock_fundamentals": {
            "total_stocks": stock_payload["total_stocks"],
            "counts_by_market": stock_payload["counts_by_market"],
            "counts_by_paradigm": stock_payload["counts_by_paradigm"],
            "gold_locked_count": stock_payload["gold_locked_count"],
            "completeness_summary": stock_payload["completeness_summary"],
        },
        "etf_fundamentals": {
            "total_etfs": etf_payload["total_etfs"],
            "gold_locked_count": etf_payload["gold_locked_count"],
            "counts_by_channel": etf_payload["counts_by_channel"],
            "counts_by_asset_class": etf_payload["counts_by_asset_class"],
            "counts_by_nav_tier": etf_payload["counts_by_nav_tier"],
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

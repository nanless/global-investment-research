"""Forensic Accounting & Financial Distress Screening (100% Pure Python Stdlib).

Provides three deterministic, zero-fabrication forensic accounting screens:
  1. Altman Z''-EM (Emerging Markets / Non-Manufacturing, +3.25 intercept; financial firms -> not_applicable)
  2. Piotroski F-Score (9 binary signals with explicit missing-field mask; NEVER penalizes missing fields as 0!)
  3. Beneish M-Score (8-variable threshold -1.78 and 5-variable fallback threshold -2.22)
  4. Unified entrypoint `evaluate_forensic_screen(record)` returning structured severe alerts.
"""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any


ALTMAN_EM_SAFE_THRESHOLD: float = 5.85
ALTMAN_EM_DISTRESS_THRESHOLD: float = 4.15
BENEISH_8VAR_THRESHOLD: float = -1.78
BENEISH_5VAR_THRESHOLD: float = -2.22
PIOTROSKI_WEAK_THRESHOLD: int = 2
PIOTROSKI_MIN_SIGNALS_FOR_ALERT: int = 6

FINANCIAL_PARADIGMS: frozenset[str] = frozenset({
    "banks_pb_rotce",
    "insurers_pev_nbv",
})


def _to_finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _pick_first(mapping: Mapping[str, Any] | None, *keys: str) -> float | None:
    if not isinstance(mapping, Mapping):
        return None
    for key in keys:
        if key in mapping:
            val = _to_finite(mapping.get(key))
            if val is not None:
                return val
    return None


def _safe_div(num: float | None, den: float | None, *, min_abs_den: float = 1e-12) -> float | None:
    if num is None or den is None or abs(den) <= min_abs_den:
        return None
    res = num / den
    return res if math.isfinite(res) else None


# =============================================================================
# 1. Altman Z''-EM (Emerging Markets / Non-Manufacturers)
# =============================================================================

def compute_altman_z_em(
    working_capital: Any = None,
    total_assets: Any = None,
    retained_earnings: Any = None,
    ebit: Any = None,
    book_value_equity: Any = None,
    total_liabilities: Any = None,
    *,
    is_financial: bool = False,
    paradigm: str | None = None,
) -> dict[str, Any]:
    """Compute Altman Z''-EM score: 3.25 + 6.56*X1 + 3.26*X2 + 6.72*X3 + 1.05*X4.

    Banks and insurers are explicitly excluded (`status="not_applicable"`).
    """
    if is_financial or (paradigm in FINANCIAL_PARADIGMS):
        return {
            "status": "not_applicable",
            "reason": "financial_institution_excluded",
            "z_em_score": None,
            "zone": "not_applicable",
            "distress_alert": False,
            "components": {},
        }

    wc = _to_finite(working_capital)
    ta = _to_finite(total_assets)
    re = _to_finite(retained_earnings)
    eb = _to_finite(ebit)
    bve = _to_finite(book_value_equity)
    tl = _to_finite(total_liabilities)

    missing: list[str] = []
    if wc is None:
        missing.append("working_capital")
    if ta is None or ta <= 0.0:
        missing.append("total_assets")
    if re is None:
        missing.append("retained_earnings")
    if eb is None:
        missing.append("ebit")
    if bve is None:
        missing.append("book_value_equity")
    if tl is None or tl <= 0.0:
        missing.append("total_liabilities")

    if missing:
        return {
            "status": "insufficient_inputs",
            "reason": "missing_or_non_positive_denominator",
            "missing_inputs": missing,
            "z_em_score": None,
            "zone": "unknown",
            "distress_alert": False,
            "components": {},
        }

    assert wc is not None and ta is not None and re is not None
    assert eb is not None and bve is not None and tl is not None

    x1 = wc / ta
    x2 = re / ta
    x3 = eb / ta
    x4 = bve / tl
    score = 3.25 + 6.56 * x1 + 3.26 * x2 + 6.72 * x3 + 1.05 * x4

    if score >= ALTMAN_EM_SAFE_THRESHOLD:
        zone = "safe"
    elif score >= ALTMAN_EM_DISTRESS_THRESHOLD:
        zone = "grey"
    else:
        zone = "distress"

    return {
        "status": "ok",
        "z_em_score": round(score, 4),
        "zone": zone,
        "distress_alert": bool(score < ALTMAN_EM_DISTRESS_THRESHOLD),
        "thresholds": {
            "safe_min": ALTMAN_EM_SAFE_THRESHOLD,
            "distress_max": ALTMAN_EM_DISTRESS_THRESHOLD,
        },
        "components": {
            "x1_wc_to_ta": round(x1, 4),
            "x2_re_to_ta": round(x2, 4),
            "x3_ebit_to_ta": round(x3, 4),
            "x4_bve_to_tl": round(x4, 4),
        },
    }


# =============================================================================
# 2. Piotroski F-Score (9 Signals with Missing-Field Mask)
# =============================================================================

def _extract_roa(period: Mapping[str, Any] | None) -> float | None:
    if not isinstance(period, Mapping):
        return None
    direct = _pick_first(period, "roa", "return_on_assets")
    if direct is not None:
        return direct
    roa_pct = _pick_first(period, "roa_pct")
    if roa_pct is not None:
        return roa_pct / 100.0
    ni = _pick_first(period, "net_income", "ni")
    ta = _pick_first(period, "total_assets", "assets")
    if ta is not None and ta > 0.0:
        return _safe_div(ni, ta)
    return None


def _extract_leverage(period: Mapping[str, Any] | None) -> float | None:
    if not isinstance(period, Mapping):
        return None
    direct = _pick_first(period, "leverage_ratio", "lt_debt_to_assets", "debt_to_assets")
    if direct is not None:
        return direct
    lt_debt = _pick_first(period, "long_term_debt", "lt_debt", "total_debt")
    ta = _pick_first(period, "total_assets", "assets")
    if lt_debt is not None and ta is not None and ta > 0.0:
        return _safe_div(lt_debt, ta)
    return None


def _extract_current_ratio(period: Mapping[str, Any] | None) -> float | None:
    if not isinstance(period, Mapping):
        return None
    direct = _pick_first(period, "current_ratio")
    if direct is not None:
        return direct
    ca = _pick_first(period, "current_assets")
    cl = _pick_first(period, "current_liabilities")
    if ca is not None and cl is not None and cl > 0.0:
        return _safe_div(ca, cl)
    return None


def _extract_gross_margin(period: Mapping[str, Any] | None) -> float | None:
    if not isinstance(period, Mapping):
        return None
    direct = _pick_first(period, "gross_margin")
    if direct is not None:
        return direct
    gm_pct = _pick_first(period, "gross_margin_pct")
    if gm_pct is not None:
        return gm_pct / 100.0
    gp = _pick_first(period, "gross_profit")
    rev = _pick_first(period, "revenue", "sales")
    if gp is not None and rev is not None and rev > 0.0:
        return _safe_div(gp, rev)
    cogs = _pick_first(period, "cogs", "cost_of_revenue")
    if cogs is not None and rev is not None and rev > 0.0:
        return _safe_div(rev - cogs, rev)
    return None


def _extract_asset_turnover(period: Mapping[str, Any] | None) -> float | None:
    if not isinstance(period, Mapping):
        return None
    direct = _pick_first(period, "asset_turnover")
    if direct is not None:
        return direct
    rev = _pick_first(period, "revenue", "sales")
    ta = _pick_first(period, "total_assets", "assets")
    if rev is not None and ta is not None and ta > 0.0:
        return _safe_div(rev, ta)
    return None


def compute_piotroski_f_score(
    curr: Mapping[str, Any] | None,
    prev: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute Piotroski 9-factor F-Score with strict missing-field masking.

    Missing signals are recorded as `None` (excluded from `available_signals`),
    NEVER defaulted to `0`.
    """
    curr_m = curr if isinstance(curr, Mapping) else {}
    prev_m = prev if isinstance(prev, Mapping) else {}

    roa_c = _extract_roa(curr_m)
    roa_p = _extract_roa(prev_m)
    cfo_c = _pick_first(curr_m, "operating_cash_flow", "cfo", "ocf")
    ni_c = _pick_first(curr_m, "net_income", "ni")
    ta_c = _pick_first(curr_m, "total_assets", "assets")
    cfo_to_ta_c = (
        _safe_div(cfo_c, ta_c)
        if (cfo_c is not None and ta_c is not None and ta_c > 0.0)
        else _pick_first(curr_m, "cfo_to_assets")
    )

    lev_c = _extract_leverage(curr_m)
    lev_p = _extract_leverage(prev_m)
    cr_c = _extract_current_ratio(curr_m)
    cr_p = _extract_current_ratio(prev_m)
    sh_c = _pick_first(curr_m, "shares_outstanding", "shares", "diluted_shares")
    sh_p = _pick_first(prev_m, "shares_outstanding", "shares", "diluted_shares")
    gm_c = _extract_gross_margin(curr_m)
    gm_p = _extract_gross_margin(prev_m)
    at_c = _extract_asset_turnover(curr_m)
    at_p = _extract_asset_turnover(prev_m)

    # 4 Profitability signals
    f_roa = (1 if roa_c > 0.0 else 0) if roa_c is not None else None
    f_cfo = (1 if cfo_c > 0.0 else 0) if cfo_c is not None else None
    f_delta_roa = (1 if roa_c > roa_p else 0) if (roa_c is not None and roa_p is not None) else None
    if cfo_c is not None and ni_c is not None:
        f_accruals: int | None = 1 if cfo_c > ni_c else 0
    elif cfo_to_ta_c is not None and roa_c is not None:
        f_accruals = 1 if cfo_to_ta_c > roa_c else 0
    else:
        f_accruals = None

    # 3 Leverage, Liquidity & Source of Funds signals
    f_delta_lev = (1 if lev_c < lev_p else 0) if (lev_c is not None and lev_p is not None) else None
    f_delta_liq = (1 if cr_c > cr_p else 0) if (cr_c is not None and cr_p is not None) else None
    f_no_dilution = (1 if sh_c <= sh_p else 0) if (sh_c is not None and sh_p is not None) else None

    # 2 Operating Efficiency signals
    f_delta_gm = (1 if gm_c > gm_p else 0) if (gm_c is not None and gm_p is not None) else None
    f_delta_at = (1 if at_c > at_p else 0) if (at_c is not None and at_p is not None) else None

    signals: dict[str, int | None] = {
        "roa_positive": f_roa,
        "cfo_positive": f_cfo,
        "delta_roa_positive": f_delta_roa,
        "accruals_cfo_gt_ni": f_accruals,
        "delta_leverage_lower": f_delta_lev,
        "delta_liquidity_higher": f_delta_liq,
        "no_equity_dilution": f_no_dilution,
        "delta_gross_margin_higher": f_delta_gm,
        "delta_asset_turnover_higher": f_delta_at,
    }

    available_mask: dict[str, bool] = {k: (v is not None) for k, v in signals.items()}
    available_signals = sum(1 for v in signals.values() if v is not None)
    missing_signals = [k for k, v in signals.items() if v is None]

    if available_signals == 0:
        return {
            "status": "insufficient_inputs",
            "f_score": None,
            "available_signals": 0,
            "max_possible_signals": 9,
            "scaled_score_of_9": None,
            "classification": "insufficient_inputs",
            "weak_alert": False,
            "signals": signals,
            "available_mask": available_mask,
            "missing_signals": missing_signals,
        }

    score = sum(int(v) for v in signals.values() if v is not None)
    scaled = round(score * 9.0 / available_signals, 2)
    weak_alert = bool(
        available_signals >= PIOTROSKI_MIN_SIGNALS_FOR_ALERT
        and score <= PIOTROSKI_WEAK_THRESHOLD
    )

    if available_signals < PIOTROSKI_MIN_SIGNALS_FOR_ALERT:
        classification = "incomplete_coverage"
    elif weak_alert:
        classification = "weak_alert"
    elif score >= 7:
        classification = "strong"
    else:
        classification = "moderate"

    return {
        "status": "ok",
        "f_score": score,
        "available_signals": available_signals,
        "max_possible_signals": 9,
        "scaled_score_of_9": scaled,
        "classification": classification,
        "weak_alert": weak_alert,
        "signals": signals,
        "available_mask": available_mask,
        "missing_signals": missing_signals,
    }


# =============================================================================
# 3. Beneish M-Score (8-Variable -1.78 & 5-Variable -2.22)
# =============================================================================

def _compute_beneish_ratios(
    curr: Mapping[str, Any] | None,
    prev: Mapping[str, Any] | None = None,
) -> dict[str, float | None]:
    curr_m = curr if isinstance(curr, Mapping) else {}
    prev_m = prev if isinstance(prev, Mapping) else {}

    # Allow direct pre-computed ratios when passed in curr
    dsri = _pick_first(curr_m, "dsri", "DSRI")
    gmi = _pick_first(curr_m, "gmi", "GMI")
    aqi = _pick_first(curr_m, "aqi", "AQI")
    sgi = _pick_first(curr_m, "sgi", "SGI")
    depi = _pick_first(curr_m, "depi", "DEPI")
    sgai = _pick_first(curr_m, "sgai", "SGAI")
    lvgi = _pick_first(curr_m, "lvgi", "LVGI")
    tata = _pick_first(curr_m, "tata", "TATA")

    rev_c = _pick_first(curr_m, "revenue", "sales")
    rev_p = _pick_first(prev_m, "revenue", "sales")
    rec_c = _pick_first(curr_m, "receivables", "accounts_receivable")
    rec_p = _pick_first(prev_m, "receivables", "accounts_receivable")
    gm_c = _extract_gross_margin(curr_m)
    gm_p = _extract_gross_margin(prev_m)
    ca_c = _pick_first(curr_m, "current_assets")
    ca_p = _pick_first(prev_m, "current_assets")
    ppe_c = _pick_first(curr_m, "ppe", "net_ppe", "property_plant_equipment")
    ppe_p = _pick_first(prev_m, "ppe", "net_ppe", "property_plant_equipment")
    sec_c = _pick_first(curr_m, "long_term_securities", "securities") or 0.0
    sec_p = _pick_first(prev_m, "long_term_securities", "securities") or 0.0
    ta_c = _pick_first(curr_m, "total_assets", "assets")
    ta_p = _pick_first(prev_m, "total_assets", "assets")
    dep_c = _pick_first(curr_m, "depreciation", "depreciation_and_amortization")
    dep_p = _pick_first(prev_m, "depreciation", "depreciation_and_amortization")
    sga_c = _pick_first(curr_m, "sga", "sga_expense")
    sga_p = _pick_first(prev_m, "sga", "sga_expense")
    cl_c = _pick_first(curr_m, "current_liabilities")
    cl_p = _pick_first(prev_m, "current_liabilities")
    ltd_c = _pick_first(curr_m, "long_term_debt", "lt_debt")
    ltd_p = _pick_first(prev_m, "long_term_debt", "lt_debt")
    ni_c = _pick_first(curr_m, "net_income", "income_before_extraordinary_items", "ni")
    cfo_c = _pick_first(curr_m, "operating_cash_flow", "cfo", "ocf")

    if dsri is None and None not in (rec_c, rev_c, rec_p, rev_p):
        r_c = _safe_div(rec_c, rev_c)
        r_p = _safe_div(rec_p, rev_p)
        dsri = _safe_div(r_c, r_p)

    if gmi is None and gm_p is not None and gm_c is not None:
        gmi = _safe_div(gm_p, gm_c)

    if aqi is None and None not in (ca_c, ppe_c, ta_c, ca_p, ppe_p, ta_p):
        assert ca_c is not None and ppe_c is not None and ta_c is not None
        assert ca_p is not None and ppe_p is not None and ta_p is not None
        if ta_c > 0.0 and ta_p > 0.0:
            aq_c = 1.0 - (ca_c + ppe_c + sec_c) / ta_c
            aq_p = 1.0 - (ca_p + ppe_p + sec_p) / ta_p
            aqi = _safe_div(aq_c, aq_p)

    if sgi is None and rev_c is not None and rev_p is not None:
        sgi = _safe_div(rev_c, rev_p)

    if depi is None and None not in (dep_c, ppe_c, dep_p, ppe_p):
        assert dep_c is not None and ppe_c is not None and dep_p is not None and ppe_p is not None
        rate_p = _safe_div(dep_p, dep_p + ppe_p)
        rate_c = _safe_div(dep_c, dep_c + ppe_c)
        depi = _safe_div(rate_p, rate_c)

    if sgai is None and None not in (sga_c, rev_c, sga_p, rev_p):
        s_c = _safe_div(sga_c, rev_c)
        s_p = _safe_div(sga_p, rev_p)
        sgai = _safe_div(s_c, s_p)

    if lvgi is None and None not in (cl_c, ltd_c, ta_c, cl_p, ltd_p, ta_p):
        assert cl_c is not None and ltd_c is not None and ta_c is not None
        assert cl_p is not None and ltd_p is not None and ta_p is not None
        if ta_c > 0.0 and ta_p > 0.0:
            l_c = (cl_c + ltd_c) / ta_c
            l_p = (cl_p + ltd_p) / ta_p
            lvgi = _safe_div(l_c, l_p)

    if tata is None and ni_c is not None and cfo_c is not None and ta_c is not None and ta_c > 0.0:
        tata = _safe_div(ni_c - cfo_c, ta_c)

    return {
        "dsri": dsri,
        "gmi": gmi,
        "aqi": aqi,
        "sgi": sgi,
        "depi": depi,
        "sgai": sgai,
        "lvgi": lvgi,
        "tata": tata,
    }


def compute_beneish_m_score(
    curr: Mapping[str, Any] | None,
    prev: Mapping[str, Any] | None = None,
    *,
    is_financial: bool = False,
    paradigm: str | None = None,
) -> dict[str, Any]:
    """Compute Beneish M-Score supporting both 8-variable (-1.78) and 5-variable (-2.22)."""
    if is_financial or (paradigm in FINANCIAL_PARADIGMS):
        return {
            "status": "not_applicable",
            "reason": "financial_institution_excluded",
            "model_variant": None,
            "m_score": None,
            "m_score_8var": None,
            "m_score_5var": None,
            "threshold": None,
            "manipulator_flag": False,
            "ratios": {},
        }

    ratios = _compute_beneish_ratios(curr, prev)
    core_5 = ("dsri", "gmi", "aqi", "sgi", "depi")
    extra_3 = ("sgai", "lvgi", "tata")

    has_5 = all(ratios[k] is not None for k in core_5)
    has_8 = has_5 and all(ratios[k] is not None for k in extra_3)

    if not has_5:
        missing = [k for k in (*core_5, *extra_3) if ratios[k] is None]
        return {
            "status": "insufficient_inputs",
            "model_variant": None,
            "m_score": None,
            "m_score_8var": None,
            "m_score_5var": None,
            "threshold": None,
            "manipulator_flag": False,
            "missing_ratios": missing,
            "ratios": {k: (round(v, 4) if v is not None else None) for k, v in ratios.items()},
        }

    dsri = float(ratios["dsri"])  # type: ignore[arg-type]
    gmi = float(ratios["gmi"])  # type: ignore[arg-type]
    aqi = float(ratios["aqi"])  # type: ignore[arg-type]
    sgi = float(ratios["sgi"])  # type: ignore[arg-type]
    depi = float(ratios["depi"])  # type: ignore[arg-type]

    m5 = -6.065 + 0.823 * dsri + 0.906 * gmi + 0.593 * aqi + 0.717 * sgi + 0.107 * depi
    m8: float | None = None
    if has_8:
        sgai = float(ratios["sgai"])  # type: ignore[arg-type]
        lvgi = float(ratios["lvgi"])  # type: ignore[arg-type]
        tata = float(ratios["tata"])  # type: ignore[arg-type]
        m8 = (
            -4.84
            + 0.920 * dsri
            + 0.528 * gmi
            + 0.404 * aqi
            + 0.892 * sgi
            + 0.115 * depi
            - 0.172 * sgai
            + 4.679 * tata
            - 0.327 * lvgi
        )
        variant = "8_variable"
        primary_score = m8
        threshold = BENEISH_8VAR_THRESHOLD
    else:
        variant = "5_variable"
        primary_score = m5
        threshold = BENEISH_5VAR_THRESHOLD

    manipulator_flag = bool(primary_score > threshold)
    return {
        "status": "ok",
        "model_variant": variant,
        "m_score": round(primary_score, 4),
        "m_score_8var": round(m8, 4) if m8 is not None else None,
        "m_score_5var": round(m5, 4),
        "threshold": threshold,
        "manipulator_flag": manipulator_flag,
        "ratios": {k: (round(v, 4) if v is not None else None) for k, v in ratios.items()},
    }


# =============================================================================
# 4. Unified Forensic Screen Entrypoint
# =============================================================================

def evaluate_forensic_screen(record: Mapping[str, Any]) -> dict[str, Any]:
    """Run Altman Z''-EM, Piotroski F-Score, and Beneish M-Score on a stock record.

    Accepts either nested `record["forensic_inputs"]` (with `curr`/`prev` or flat keys),
    `record["financials_curr"]` / `record["financials_prev"]`, or flat top-level keys.
    """
    if not isinstance(record, Mapping):
        return {
            "status": "insufficient_inputs",
            "has_severe_alert": False,
            "severe_alerts": [],
            "altman_z_em": {"status": "insufficient_inputs"},
            "piotroski_f_score": {"status": "insufficient_inputs"},
            "beneish_m_score": {"status": "insufficient_inputs"},
        }

    paradigm = str(record.get("valuation_paradigm") or "").strip() or None
    sector = str(record.get("sector") or "")
    is_financial = bool(
        record.get("is_financial")
        or (paradigm in FINANCIAL_PARADIGMS)
        or any(k in sector for k in ("银行", "保险", "非银金融"))
    )

    fi = record.get("forensic_inputs")
    fi_m = fi if isinstance(fi, Mapping) else {}
    extra_m = record.get("extra_verified_metrics")
    extra = extra_m if isinstance(extra_m, Mapping) else {}

    curr_nested = fi_m.get("curr") if isinstance(fi_m.get("curr"), Mapping) else (
        record.get("financials_curr") if isinstance(record.get("financials_curr"), Mapping) else {}
    )
    prev_nested = fi_m.get("prev") if isinstance(fi_m.get("prev"), Mapping) else (
        record.get("financials_prev") if isinstance(record.get("financials_prev"), Mapping) else {}
    )

    # Merge flat sources without overwriting explicit curr period values
    curr_merged: dict[str, Any] = {**extra, **dict(record), **dict(fi_m), **dict(curr_nested)}
    prev_merged: dict[str, Any] = {**dict(prev_nested)}
    if isinstance(fi_m.get("beneish_ratios"), Mapping):
        curr_merged.update(fi_m["beneish_ratios"])

    altman = compute_altman_z_em(
        working_capital=_pick_first(curr_merged, "working_capital"),
        total_assets=_pick_first(curr_merged, "total_assets", "assets"),
        retained_earnings=_pick_first(curr_merged, "retained_earnings"),
        ebit=_pick_first(curr_merged, "ebit", "operating_income"),
        book_value_equity=_pick_first(curr_merged, "book_value_equity", "total_equity", "shareholders_equity"),
        total_liabilities=_pick_first(curr_merged, "total_liabilities", "liabilities"),
        is_financial=is_financial,
        paradigm=paradigm,
    )
    piotroski = compute_piotroski_f_score(curr_merged, prev_merged or None)
    beneish = compute_beneish_m_score(
        curr_merged,
        prev_merged or None,
        is_financial=is_financial,
        paradigm=paradigm,
    )

    severe_alerts: list[str] = []
    if beneish.get("status") == "ok" and beneish.get("manipulator_flag"):
        severe_alerts.append("beneish_m_score_manipulation_alert")
    if piotroski.get("status") == "ok" and piotroski.get("weak_alert"):
        severe_alerts.append("piotroski_f_score_weak_alert")
    if altman.get("status") == "ok" and altman.get("distress_alert"):
        severe_alerts.append("altman_z_em_distress_alert")

    any_ok = any(
        block.get("status") == "ok"
        for block in (altman, piotroski, beneish)
    )
    return {
        "status": "ok" if any_ok else "insufficient_inputs",
        "is_financial": is_financial,
        "has_severe_alert": bool(severe_alerts),
        "severe_alerts": severe_alerts,
        "altman_z_em": altman,
        "piotroski_f_score": piotroski,
        "beneish_m_score": beneish,
    }


__all__ = [
    "ALTMAN_EM_DISTRESS_THRESHOLD",
    "ALTMAN_EM_SAFE_THRESHOLD",
    "BENEISH_5VAR_THRESHOLD",
    "BENEISH_8VAR_THRESHOLD",
    "FINANCIAL_PARADIGMS",
    "PIOTROSKI_MIN_SIGNALS_FOR_ALERT",
    "PIOTROSKI_WEAK_THRESHOLD",
    "compute_altman_z_em",
    "compute_beneish_m_score",
    "compute_piotroski_f_score",
    "evaluate_forensic_screen",
]

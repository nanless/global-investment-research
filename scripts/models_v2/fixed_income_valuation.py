"""Panoramic Fixed-Income, Credit, Convertible, REIT & Cash Valuation Engine (pure Python stdlib).

Covers 5 strictly point-in-time, read-only layers:
  - Layer 1: Sovereign & Real Yield Curves (Fritsch-Carlson Monotone PCHIP for exact bond
             repricing & 1Y roll-down interpolation + Fixed-lambda=0.35 Diebold-Li DNS as
             macro Level/Slope/Curvature factor extractor ONLY, deprecating wild 100Y NSS
             extrapolation) with exact Fisher identity on US 10Y (`nom == real + breakeven`)
             and zero 5-day directional drift on conformal yield change cones.
  - Layer 2: Kendall-Corrected Break-Gated Dual-Regime Causal-OU Credit Spreads
             (`non_equity_credit` 248d Chinabond AAA MTN/Bank + LQD/USHY OAS + FRED HY/CCC +
             Fed GZ/EBP) & live 2-factor empirical OLS (`RateDur` + `SpreadDur`) on all 7
             onshore credit ETFs.
  - Layer 3: Fractional-period Full Repricing & Conformal Return Cones across ALL 30 live
             Fixed-Income / Cash / CB / REIT ETFs wired to `scripts/gir_core/tax_rules.py`
             (dynamic maturing post-2025-08-08 sovereign VAT share vs retail direct-CGB 0% VAT,
             corporate-bond 3/103 VAT + 20% IIT, reconciled `US_BOND_ETF_QII_REGISTRY` for
             BND 45% / USHY 15% / Vanguard VTIP & VBIL no-monthly-QII conservative default,
             Ireland UCITS IB01 0% vs $60k binary US situs estate-tax cliff), zero 5-day
             directional drift (`horizon == 5 -> eff_drift_pct = 0.0`).
  - Layer 4: C-REITs (`932047/932006/180901`: full 1Y/2Y rolling total-return minus price-return
             yield eliminating 150d seasonal peak bias, franchise amortization separation, and
             mortgage-rate comparison against ACTUAL observed REIT yield), CB Index (`000832`,
             `511380` vs `511180`, exact TF/AFV 4-Part Honest Decomposition with per-node smooth
             BVPS check on `118064`), US REIT (`XLRE`), and deterministic China Repo Calendar.
  - Layer 5: Strict PIT Walk-Forward Backtest (zero look-ahead, `min_train >= 22`, zero 5d
             directional drift, Kendall break-gated 20d OU, HLN finite-sample DM test).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
import re
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit

if __package__ and "." in __package__:
    from .. import fund_observations as fund_evidence
    from .. import non_equity_credit as nec
    from .. import non_equity_funds as nef
    from .. import non_equity_products as nep_store
    from .. import non_equity_rates as ner
    from ..gir_core.observations import _timestamp, available_by
    from ..gir_core.market_inputs import select_known_shard
    from ..gir_core.tax_rules import (
        AM_PRODUCT_SIMPLIFIED_VAT_RATE,
        CN_BOND_ETF_TAX_SPECS,
        CN_BOND_HOLDER_TAX_MATRIX,
        US_BOND_ETF_QII_REGISTRY,
        estimate_bond_etf_vat_share,
        estimate_mmf_effective_vat_rate,
        resolve_us_bond_qii,
        us_estate_tax_assessment,
    )
    from ..quote_sessions import closing_quote_available, valid_iso_date
else:  # pragma: no cover - script-dir top-level import
    import fund_observations as fund_evidence
    import non_equity_credit as nec
    import non_equity_funds as nef
    import non_equity_products as nep_store
    import non_equity_rates as ner
    from gir_core.observations import _timestamp, available_by
    from gir_core.market_inputs import select_known_shard
    from gir_core.tax_rules import (
        AM_PRODUCT_SIMPLIFIED_VAT_RATE,
        CN_BOND_ETF_TAX_SPECS,
        CN_BOND_HOLDER_TAX_MATRIX,
        US_BOND_ETF_QII_REGISTRY,
        estimate_bond_etf_vat_share,
        estimate_mmf_effective_vat_rate,
        resolve_us_bond_qii,
        us_estate_tax_assessment,
    )
    from quote_sessions import closing_quote_available, valid_iso_date

from . import promotion_gate, regime_axes
from .cb_reit_input_evidence import (
    disclosure_comparison,
    index_input,
    product_quote_observation,
    reit_index_inputs,
    runze_distribution_notice,
    confirmed_convertible_elections,
)
from .fixed_income_factor_graph import (
    RATE_TARGETS,
    _safe_float,
    extract_fixed_income_signals,
    propagate_fixed_income_impulses,
)
from .multifactor_ridge import cholesky_solve, fit_ridge
from .non_equity_v2 import (
    DEFAULT_DNS_LAMBDA,
    afns_convexity_adjustment,
    bond_full_repricing_metrics,
    cb_binomial_price_v2,
    cn_3factor_acm_term_premium,
    credit_spread_dts_log_ou,
    creit_rlut_decay_pct,
    cross_holder_after_tax_yield_table,
    eval_pchip_yield,
    fit_dns_curve,
    fit_ou_credit_spread,
    mortgage_prepay_hurdle,
    pchip_yield_curve,
    reit_franchise_irr,
)
from .risk_cones import (
    DtACIState,
    QUANTILE_LEVELS,
    _blended_conformal_quantiles,
    harq_quarticity_attenuation,
    symmetric_conformal_quantiles,
    walkforward_conformal_risk_cone,
)
from .scoring import (
    crps_from_quantiles,
    diebold_mariano,
    gaussian_quantile_score,
    pit_cdf_from_quantiles,
)


# ---------------------------------------------------------------------------
# 1. Upgraded Curve Fitters (Grid-Opt DNS & Regularized NSS)
# ---------------------------------------------------------------------------

def _nss_loadings(tenor_y: float, lam1: float, lam2: float) -> tuple[float, float, float, float]:
    x1 = max(1e-6, lam1 * tenor_y)
    l2 = (1.0 - math.exp(-x1)) / x1
    l3 = l2 - math.exp(-x1)
    x2 = max(1e-6, lam2 * tenor_y)
    l4 = (1.0 - math.exp(-x2)) / x2 - math.exp(-x2)
    return 1.0, l2, l3, l4


def _validate_curve_inputs(tenors_years: Sequence[float], yields_pct: Sequence[float], min_unique: int) -> tuple[list[float], list[float]]:
    if len(tenors_years) != len(yields_pct) or len(tenors_years) < min_unique:
        raise ValueError(f"Need at least {min_unique} matched tenor/yield pairs")
    ts = [float(t) for t in tenors_years]
    ys = [float(y) for y in yields_pct]
    if not all(math.isfinite(t) and t > 0.0 for t in ts):
        raise ValueError("All curve tenors must be finite and strictly positive (> 0)")
    if not all(math.isfinite(y) for y in ys):
        raise ValueError("All curve yields must be finite")
    if len(set(ts)) < min_unique:
        raise ValueError(f"Need at least {min_unique} distinct positive tenors")
    return ts, ys


def fit_dns_curve_opt(
    tenors_years: Sequence[float],
    yields_pct: Sequence[float],
    *,
    lam_min: float = 0.08,
    lam_max: float = 1.50,
    steps: int = 36,
) -> dict[str, Any]:
    """Grid-optimized 3-factor Diebold-Li DNS fit reusing `fit_dns_curve`."""
    ts, ys = _validate_curve_inputs(tenors_years, yields_pct, min_unique=3)
    best: dict[str, Any] | None = None
    for i in range(steps):
        lam = lam_min + (lam_max - lam_min) * (i / max(1, steps - 1))
        cand = fit_dns_curve(ts, ys, lam=round(lam, 4))
        if best is None or cand["rmse_bp"] < best["rmse_bp"]:
            best = cand
    assert best is not None
    return {**best, "model": "DNS_OPT"}


def _solve_nss_regularized(
    ts: list[float],
    ys: list[float],
    l1: float,
    l2: float,
    *,
    alpha_curv: float,
    require_positive_curve: bool,
) -> dict[str, Any] | None:
    X = [list(_nss_loadings(t, l1, l2)) for t in ts]
    xtx = [[sum(r[a] * r[b] for r in X) for b in range(4)] for a in range(4)]
    xty = [sum(r[a] * y for r, y in zip(X, ys)) for a in range(4)]
    xtx[0][0] += 1e-8
    xtx[1][1] += 1e-8
    xtx[2][2] += alpha_curv
    xtx[3][3] += alpha_curv
    betas = cholesky_solve(xtx, xty)
    b0, b1, b2, b3 = betas
    # Stability & anti-overfitting bounds within observed maturity span (<=30Y; 50Y/100Y NSS extrapolation deprecated!)
    if require_positive_curve and b0 <= 0.0:
        return None
    if abs(b2) > 8.0 or abs(b3) > 8.0 or (b0 + b1) < -1.0:
        return None
    if require_positive_curve:
        max_obs_t = max(ts)
        for t_chk in (min(ts), 0.5 * (min(ts) + max_obs_t), max_obs_t):
            l_chk = _nss_loadings(t_chk, l1, l2)
            y_chk = b0 * l_chk[0] + b1 * l_chk[1] + b2 * l_chk[2] + b3 * l_chk[3]
            if y_chk <= 0.0 or y_chk > max(ys) * 2.5 + 3.0:
                return None
    fitted = [sum(b * x for b, x in zip(betas, row)) for row in X]
    rmse_bp = math.sqrt(sum(((f - y) * 100.0) ** 2 for f, y in zip(fitted, ys)) / len(ys))
    return {
        "model": "NSS",
        "deprecated_for_repricing": True,
        "extrapolation_policy": "deprecated_beyond_30y_flat_pchip_used",
        "lambda1": round(l1, 4),
        "lambda2": round(l2, 4),
        "beta0": round(b0, 5),
        "beta1": round(b1, 5),
        "beta2": round(b2, 5),
        "beta3": round(b3, 5),
        "rmse_bp": round(rmse_bp, 3),
        "fitted_yields_pct": [round(v, 4) for v in fitted],
        "extrap_50y_pct": None,
        "extrap_100y_pct": None,
    }


def fit_nss_curve(
    tenors_years: Sequence[float],
    yields_pct: Sequence[float],
    *,
    alpha_curv: float | None = None,
    min_lambda2: float = 0.12,
    allow_long_hump_fallback: bool = True,
) -> dict[str, Any]:
    """Fit curvature-regularized 4-factor NSS yield curve with asymptotic stability checks (C3 fix).

    Note: Curves with fewer than 7 tenors (e.g. 5-point TIPS) should use 3-factor `fit_dns_curve_opt`
    in production; calling `fit_nss_curve` directly still enforces strict curvature regularization.
    """
    ts, ys = _validate_curve_inputs(tenors_years, yields_pct, min_unique=4)
    pos_curve = min(ys) > 0.0
    eff_alpha = float(alpha_curv) if alpha_curv is not None else (1e-3 if len(ts) < 7 else 5e-4)

    def _search(l2_floor: float) -> dict[str, Any] | None:
        l1_grid = (0.15, 0.24, 0.36, 0.52, 0.72, 0.95, 1.30, 1.80, 2.50, 3.30)
        l2_grid = tuple(
            v for v in (0.06, 0.08, 0.10, 0.12, 0.16, 0.22, 0.32, 0.48, 0.75, 1.20, 2.00)
            if v >= l2_floor - 1e-9
        )
        best: dict[str, Any] | None = None
        for l1 in l1_grid:
            for l2 in l2_grid:
                if abs(l1 - l2) < 0.08 * max(l1, l2):
                    continue
                cand = _solve_nss_regularized(
                    ts, ys, l1, l2, alpha_curv=eff_alpha, require_positive_curve=pos_curve
                )
                if cand is not None and (best is None or cand["rmse_bp"] < best["rmse_bp"]):
                    best = cand
        if best is None:
            return None
        b1, b2 = float(best["lambda1"]), float(best["lambda2"])
        for m1 in (0.80, 0.90, 1.0, 1.10, 1.20):
            for m2 in (0.80, 0.90, 1.0, 1.10, 1.20):
                c1, c2 = max(0.12, b1 * m1), max(l2_floor, b2 * m2)
                if abs(c1 - c2) < 0.06 * max(c1, c2):
                    continue
                cand = _solve_nss_regularized(
                    ts, ys, c1, c2, alpha_curv=eff_alpha, require_positive_curve=pos_curve
                )
                if cand is not None and cand["rmse_bp"] < best["rmse_bp"]:
                    best = cand
        return best

    best_strict = _search(min_lambda2)
    # If a 20Y/30Y Treasury hump curve exceeds 3.0bp under lambda2 >= 0.12 (mathematical floor 3.47bp
    # for 20Y/30Y inversion), permit bounded long-hump lambda2 >= 0.06 ONLY when ALL stability bounds hold.
    if (
        allow_long_hump_fallback
        and max(ts) >= 20.0
        and len(ts) >= 7
        and (best_strict is None or best_strict["rmse_bp"] > 3.0)
    ):
        best_long = _search(0.06)
        if best_long is not None and (best_strict is None or best_long["rmse_bp"] < best_strict["rmse_bp"]):
            best_long["long_hump_mode"] = True
            if best_strict is not None:
                best_long["strict_l2_ge_012_rmse_bp"] = best_strict["rmse_bp"]
            return best_long

    if best_strict is not None:
        best_strict["long_hump_mode"] = False
        return best_strict
    # Safe fallback to 3-factor DNS if extreme pathological curve rejects all 4-factor candidates
    dns = fit_dns_curve_opt(ts, ys)
    return {
        "model": "DNS_FALLBACK",
        "deprecated_for_repricing": True,
        "extrapolation_policy": "deprecated_beyond_30y_flat_pchip_used",
        "lambda1": dns["lambda"],
        "lambda2": dns["lambda"],
        "beta0": dns["level_beta0"],
        "beta1": dns["slope_beta1"],
        "beta2": dns["curvature_beta2"],
        "beta3": 0.0,
        "rmse_bp": dns["rmse_bp"],
        "fitted_yields_pct": dns["fitted_yields_pct"],
        "extrap_50y_pct": None,
        "extrap_100y_pct": None,
        "long_hump_mode": False,
    }


def _fractional_bond_repricing(
    *,
    coupon_rate_pct: float,
    ytm_pct: float,
    maturity_years: float,
    freq: int = 2,
    roll_ytm_1y_pct: float | None = None,
) -> dict[str, float]:
    """Fractional-period wrapper around `bond_full_repricing_metrics` (H2 fix).

    Avoids collapsing 4.3Y / 4.4Y / 4.5Y bonds to identical integer semi-annual periods by
    linearly interpolating between `floor(mat*freq)/freq` and `ceil(mat*freq)/freq`.
    """
    eff_mat = max(0.05, float(maturity_years))
    if eff_mat <= 0.5:
        return bond_full_repricing_metrics(
            coupon_rate_pct=coupon_rate_pct,
            ytm_pct=ytm_pct,
            maturity_years=eff_mat,
            freq=freq,
            roll_ytm_1y_pct=roll_ytm_1y_pct,
        )
    exact_p = eff_mat * freq
    lo_p = max(1, int(math.floor(exact_p)))
    hi_p = max(lo_p, int(math.ceil(exact_p)))
    if lo_p == hi_p:
        return bond_full_repricing_metrics(
            coupon_rate_pct=coupon_rate_pct,
            ytm_pct=ytm_pct,
            maturity_years=eff_mat,
            freq=freq,
            roll_ytm_1y_pct=roll_ytm_1y_pct,
        )
    w = exact_p - lo_p
    m_lo = bond_full_repricing_metrics(
        coupon_rate_pct=coupon_rate_pct,
        ytm_pct=ytm_pct,
        maturity_years=lo_p / freq,
        freq=freq,
        roll_ytm_1y_pct=roll_ytm_1y_pct,
    )
    m_hi = bond_full_repricing_metrics(
        coupon_rate_pct=coupon_rate_pct,
        ytm_pct=ytm_pct,
        maturity_years=hi_p / freq,
        freq=freq,
        roll_ytm_1y_pct=roll_ytm_1y_pct,
    )
    return {
        "dirty_price": round((1.0 - w) * m_lo["dirty_price"] + w * m_hi["dirty_price"], 4),
        "modified_duration": round((1.0 - w) * m_lo["modified_duration"] + w * m_hi["modified_duration"], 4),
        "convexity": round((1.0 - w) * m_lo["convexity"] + w * m_hi["convexity"], 2),
        "carry_plus_roll_1y_pct": round(
            (1.0 - w) * m_lo["carry_plus_roll_1y_pct"] + w * m_hi["carry_plus_roll_1y_pct"], 3
        ),
    }


# ---------------------------------------------------------------------------
# 2. Upgraded Causal-OU Credit, CB v2, Property REIT & Repo Calendar Helpers
# ---------------------------------------------------------------------------

def causal_ou_credit_forecast(
    spreads_bp: Sequence[float],
    causal_forcing_bp: float,
    *,
    horizon_days: int = 20,
    forcing_already_horizon_scaled: bool = True,
) -> dict[str, Any]:
    """Combine exact OU mean-reversion (`fit_ou_credit_spread`) with bounded causal WMP/LGFV/HY forcing."""
    ou = fit_ou_credit_spread(spreads_bp, horizon_days=horizon_days)
    ou_delta = float(ou["expected_change_bp"])
    forcing_h = (
        float(causal_forcing_bp)
        if forcing_already_horizon_scaled
        else float(causal_forcing_bp) * math.sqrt(max(1.0, float(horizon_days)) / 20.0)
    )
    total_delta = round(ou_delta + forcing_h, 2)
    cur = float(ou["current_bp"])
    return {
        **ou,
        "horizon_days": horizon_days,
        "ou_reversion_bp": round(ou_delta, 2),
        "causal_forcing_bp": round(forcing_h, 2),
        "total_expected_change_bp": total_delta,
        "expected_spread_bp": round(max(1.0, cur + total_delta), 2),
    }


def _lianrui_terms(as_of, disclosure):
    facts = disclosure.get("facts") or {}
    if not disclosure.get("date") or date.fromisoformat(disclosure["date"]) > as_of:
        return None
    if not _safe_float(facts.get("conversion")) or not _safe_float(facts.get("trigger_ratio")) or not facts.get("no_call_to"):
        return None
    coupon_source = "https://static.cninfo.com.cn/finalpage/2026-07-07/1225412377.PDF#page=2"
    maturity_source = "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-11-25/688300_20261125_E35E.pdf#page=2"
    maturity = date(2032, 1, 7)
    if as_of >= maturity:
        return None
    # The last coupon is included in 110 per bond, so it appears only in the maturity payment.
    cashflows = [(date(year, 1, 8), amount) for year, amount in zip(
        range(2027, 2032), (0.10, 0.30, 0.60, 1.00, 1.50)) if date(year, 1, 8) > as_of]
    resume = date.fromisoformat(facts["no_call_to"]) + timedelta(days=1)
    return {"maturity": maturity.isoformat(), "redemption_including_last_coupon": 110.0,
            "conversion_price": float(facts["conversion"]), "call_trigger_ratio": float(facts["trigger_ratio"]),
            "observation_window_sessions": facts.get("window"), "required_trigger_sessions": facts.get("qualifying"),
            "no_call_to": facts["no_call_to"], "counting_resumes_on": resume.isoformat(),
            "coupon_cashflows": [{"due": due.isoformat(), "amount": amount} for due, amount in cashflows],
            "terms_sources": [coupon_source, maturity_source, disclosure.get("url")]}


def reit_property_fair_yield(
    *,
    cn10y_pct: float,
    sector: str = "rental_housing",
    noi_growth_pct: float = 0.0,
    tier1_housing_net_yield_pct: float = 1.42,
    mortgage_rate_pct: float = 3.05,
    actual_reit_yield_pct: float | None = None,
) -> dict[str, Any]:
    """Illustrative required yield from the sovereign rate, sector premium and NOI growth.

    Compares `mortgage_rate_pct` against `actual_reit_yield_pct` when supplied (never
    confusing required hurdle `fair_net_dist_hurdle_pct` with actual investable REIT yield).
    """
    sector_rp_bp = {
        "rental_housing": 220.0,
        "data_center": 230.0,
        "retail": 250.0,
        "logistics_industrial": 300.0,
        "office": 420.0,
    }
    rp = sector_rp_bp.get(sector, 250.0)
    fair_cap_rate_pct = max(0.0, cn10y_pct + rp / 100.0 - noi_growth_pct)
    spread_actual_vs_mortgage_bp = (
        round((actual_reit_yield_pct - mortgage_rate_pct) * 100.0, 1)
        if actual_reit_yield_pct is not None
        else None
    )
    spread_actual_vs_housing_bp = (
        round((actual_reit_yield_pct - tier1_housing_net_yield_pct) * 100.0, 1)
        if actual_reit_yield_pct is not None
        else None
    )
    return {
        "sector": sector,
        "cn10y_pct": round(cn10y_pct, 3),
        "sector_risk_prem_bp": rp,
        "fair_net_dist_hurdle_pct": round(fair_cap_rate_pct, 3),
        "actual_reit_yield_pct": round(actual_reit_yield_pct, 3) if actual_reit_yield_pct is not None else None,
        "spread_vs_tier1_housing_bp": spread_actual_vs_housing_bp,
        "spread_vs_mortgage_bp": spread_actual_vs_mortgage_bp,
        "hurdle_vs_tier1_housing_bp": round((fair_cap_rate_pct - tier1_housing_net_yield_pct) * 100.0, 1),
        "hurdle_vs_mortgage_bp": round((fair_cap_rate_pct - mortgage_rate_pct) * 100.0, 1),
        "housing_vs_cgb10y_bp": round((tier1_housing_net_yield_pct - cn10y_pct) * 100.0, 1),
    }


def _load_cn_holidays_from_calendars(repo_root: Path) -> set[str]:
    """Read real CN A-share holiday dates from `gold/market_calendar.json` + `market_state.json` (M3 fix)."""
    holidays: set[str] = set()
    mc = _load_json(repo_root / "gold" / "market_calendar.json")
    for ev in mc.get("calendar_overrides") or []:
        mkts = ev.get("markets") or []
        ev_text = str(ev.get("event") or "")
        if "CN_A_SHARE" not in mkts:
            continue
        # Exclude market-reopen announcements (e.g., "复市" / "重开")
        if ("复市" in ev_text or "重开" in ev_text) and "连休" not in ev_text:
            continue
        if not any(w in ev_text for w in ("休市", "假期", "连休")):
            continue
        d_start = str(ev.get("date") or "")[:10]
        d_end = str(ev.get("end_date") or d_start)[:10]
        try:
            cur = date.fromisoformat(d_start)
            end = date.fromisoformat(d_end)
            while cur <= end:
                holidays.add(cur.isoformat())
                cur += timedelta(days=1)
        except ValueError:
            continue

    ms = _load_json(repo_root / "equity" / "state" / "market_state.json")
    for ov in ms.get("calendar_overrides") or []:
        if "a_share" not in (ov.get("markets_affected") or []):
            continue
        typ = str(ov.get("type") or "")
        note = str(ov.get("note") or "")
        if "holiday" in typ and "休市" in note:
            d_s = str(ov.get("date_cst") or "")[:10]
            try:
                holidays.add(date.fromisoformat(d_s).isoformat())
            except ValueError:
                pass
    return holidays


def repo_calendar_expected_rate(
    as_of: date,
    *,
    omo_pct: float = 1.25,
    gc001_live_pct: float | None = None,
    dr001_live_pct: float | None = None,
    csi300_1d_pct: float = 0.0,
    commission_bps: float = 0.1,
    holidays: Sequence[str] | set[str] | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Deterministic China SSE GC001 / SZSE R-001 Repo Calendar Rate & Actual Interest-Days Model (M3 fix)."""
    if holidays is not None:
        hol_set = set(holidays)
    elif repo_root is not None:
        hol_set = _load_cn_holidays_from_calendars(repo_root)
    else:
        hol_set = set()

    def _is_cn_trading_day(d: date) -> bool:
        return d.weekday() < 5 and d.isoformat() not in hol_set

    def _next_trading_day(d: date) -> date:
        cur = d + timedelta(days=1)
        while not _is_cn_trading_day(cur):
            cur += timedelta(days=1)
        return cur

    def _actual_interest_days(trade_day: date) -> int:
        settle_day = _next_trading_day(trade_day)
        usable_day = _next_trading_day(settle_day)
        return max(1, (usable_day - settle_day).days)

    def _score_day(d: date) -> dict[str, Any]:
        trading = _is_cn_trading_day(d)
        eff_trade_day = d if trading else _next_trading_day(d)
        int_days = _actual_interest_days(eff_trade_day)
        is_thursday_3day = (eff_trade_day.weekday() == 3) and (int_days >= 3)
        is_month_end = (eff_trade_day + timedelta(days=3)).month != eff_trade_day.month
        is_quarter_end = is_month_end and eff_trade_day.month in (3, 6, 9, 12)
        is_tax_window = 15 <= eff_trade_day.day <= 18
        is_pre_holiday_golden = int_days >= 4
        bump_bp = 5.0
        # Gate Thursday +18bp strictly on `is_thursday_3day` (i.e. Thursday with >=3 interest days)
        if is_thursday_3day:
            bump_bp += 18.0
        if is_month_end:
            bump_bp += 35.0
        if is_quarter_end:
            bump_bp += 45.0
        if is_tax_window:
            bump_bp += 15.0
        if is_pre_holiday_golden:
            bump_bp += 75.0
        if d == as_of and trading and csi300_1d_pct > 0.5:
            bump_bp += min(25.0, csi300_1d_pct * 8.0)

        model_rate = omo_pct + bump_bp / 100.0
        comm_100k = 100000.0 * (commission_bps / 10000.0)
        if d == as_of:
            eff_quote = gc001_live_pct if trading else None
            rate_basis = "observed" if eff_quote is not None else "missing"
        else:
            eff_quote, rate_basis = model_rate, "calendar_scenario"
        net_100k = (100000.0 * (eff_quote / 100.0) * (int_days / 365.0) - comm_100k
                    if eff_quote is not None else None)
        net_ann_pct = (net_100k / 100000.0) * (365.0 / int_days) * 100.0 if net_100k is not None else None
        return {
            "date": d.isoformat(),
            "effective_trade_date": eff_trade_day.isoformat(),
            "is_trading_day": trading,
            "weekday": eff_trade_day.strftime("%a"),
            "actual_interest_days": int_days,
            "is_thursday_3day": is_thursday_3day,
            "is_month_end": is_month_end,
            "is_quarter_end": is_quarter_end,
            "is_tax_window": is_tax_window,
            "is_pre_holiday_golden": is_pre_holiday_golden,
            "rate_basis": rate_basis,
            "modeled_gc001_pct": round(model_rate, 3),
            "expected_gc001_pct": round(eff_quote, 3) if eff_quote is not None else None,
            "net_annualized_pct": round(net_ann_pct, 3) if net_ann_pct is not None else None,
            "net_rmb_per_100k": round(net_100k, 2) if net_100k is not None else None,
        }

    # Find next Thursday trading day with >=3 interest days (within 28 days)
    next_thu_res: dict[str, Any] | None = None
    cand_thu = as_of
    for _ in range(28):
        if _is_cn_trading_day(cand_thu) and cand_thu.weekday() == 3 and _actual_interest_days(cand_thu) >= 3:
            next_thu_res = _score_day(cand_thu)
            break
        cand_thu += timedelta(days=1)

    # Search next 45 days strictly using loaded holiday calendar; return None if no >=4d day exists!
    pre_holiday_res: dict[str, Any] | None = None
    cand = as_of
    for _ in range(46):
        if _is_cn_trading_day(cand) and _actual_interest_days(cand) >= 4:
            pre_holiday_res = _score_day(cand)
            break
        cand += timedelta(days=1)

    return {
        "as_of": _score_day(as_of),
        "next_thursday": next_thu_res,
        "pre_holiday_golden": pre_holiday_res,
        "holidays_loaded_count": len(hol_set),
        "gc001_minus_dr001_bp": (round((gc001_live_pct - dr001_live_pct) * 100.0, 2)
                                 if gc001_live_pct is not None and dr001_live_pct is not None else None),
    }


# ---------------------------------------------------------------------------
# 3. Complete 30-ETF Fixed-Income / Cash / CB / REIT Specification Catalog
# ---------------------------------------------------------------------------

# Exact 30 ETFs: 12 CN Bonds + 5 US Bonds + 10 Cash/MMF + 2 CN CB + 1 US REIT
# Tax law (H2 fix):
#   - CN Sovereign/Policy-Bank: 0% IIT; post-2025-08-08 new issuance VAT share at 3/103.
#   - CN Corporate/Credit/Short-CP/CB ETFs: 100% VAT-taxable at 3/103 (Caishui [2016]140/[2017]56,
#     NOT 2025-08-08 grandfathered!) + 20% issuer-withheld IIT on taxable corporate coupon slice.
THIRTY_FI_ETFS: tuple[dict[str, Any], ...] = (
    # --- 12 CN Bonds (5 Sovereign/Policy + 7 Credit) ---
    {
        "code": "511580", "kline_id": "etf_511580", "shard": "etfs_onshore.json",
        "name": "招商0-3年国债政金债ETF", "group": "cn_sovereign", "currency": "CNY",
        "anchor_rate": "CN2Y", "maturity_y": 1.50, "coupon_pct": 1.45, "spread_bp": 4.0,
        "spread_dur": 0.0, "fee_pct": 0.20, "corp_tax_share": 0.0, "vat_share": None, "vat_grandfathered": True,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "短久期免个人债息税利率盾（0-3年国债政金）",
    },
    {
        "code": "511260", "kline_id": "etf_511260", "shard": "etfs_onshore.json",
        "name": "国泰十年国债ETF", "group": "cn_sovereign", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 9.0, "coupon_pct": 2.15, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.20, "corp_tax_share": 0.0, "vat_share": None, "vat_grandfathered": True,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "核心利率压舱石（十年国债主锚）",
    },
    {
        "code": "511520", "kline_id": "etf_511520", "shard": "etfs_onshore.json",
        "name": "富国政金债ETF", "group": "cn_sovereign", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 9.3, "coupon_pct": 2.25, "spread_bp": 10.0,
        "spread_dur": 0.50, "fee_pct": 0.20, "corp_tax_share": 0.0, "vat_share": None, "vat_grandfathered": True,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "高弹性7-10年政金债（含国开流动性利差）",
    },
    {
        "code": "511090", "kline_id": "etf_511090", "shard": "etfs_onshore.json",
        "name": "鹏扬30年国债ETF", "group": "cn_ultra_sovereign", "currency": "CNY",
        "anchor_rate": "CN30Y", "maturity_y": 26.5, "coupon_pct": 2.45, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.20, "corp_tax_share": 0.0, "vat_share": None, "vat_grandfathered": True,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "超长久期凸性工具（股票级波动，严控仓位<=15-20%）",
    },
    {
        "code": "511130", "kline_id": "etf_511130", "shard": "etfs_onshore.json",
        "name": "博时30年国债ETF", "group": "cn_ultra_sovereign", "currency": "CNY",
        "anchor_rate": "CN30Y", "maturity_y": 27.5, "coupon_pct": 2.48, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.20, "corp_tax_share": 0.0, "vat_share": None, "vat_grandfathered": True,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "上证30年国债（久期略长于511090）",
    },
    {
        "code": "511220", "kline_id": "etf_511220", "shard": "etfs_onshore.json",
        "name": "海富通上证城投债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 5.2, "coupon_pct": 2.35, "spread_bp": 50.0,
        "spread_dur": 4.49, "fee_pct": 0.20, "corp_tax_share": 0.65, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "城投化债核心载体（全额计3/103增值税+企业债个税）",
    },
    {
        "code": "511030", "kline_id": "etf_511030", "shard": "etfs_onshore.json",
        "name": "平安公司债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 4.2, "coupon_pct": 2.18, "spread_bp": 46.0,
        "spread_dur": 3.62, "fee_pct": 0.20, "corp_tax_share": 0.55, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "中高等级央国企利差因子信用债",
    },
    {
        "code": "159600", "kline_id": "etf_159600", "shard": "etfs_onshore.json",
        "name": "嘉实AAA科创债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 3.6, "coupon_pct": 2.05, "spread_bp": 45.0,
        "spread_dur": 3.29, "fee_pct": 0.20, "corp_tax_share": 0.50, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "流动性最佳AAA科创债基准（平价稳健）",
    },
    {
        "code": "551500", "kline_id": "etf_551500", "shard": "etfs_onshore.json",
        "name": "易方达AAA科创债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 4.3, "coupon_pct": 2.08, "spread_bp": 46.0,
        "spread_dur": 3.73, "fee_pct": 0.20, "corp_tax_share": 0.50, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "同指数贴水折价观察AAA科创债",
    },
    {
        "code": "551520", "kline_id": "etf_551520", "shard": "etfs_onshore.json",
        "name": "汇添富AAA科创债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 4.4, "coupon_pct": 2.08, "spread_bp": 46.0,
        "spread_dur": 4.02, "fee_pct": 0.20, "corp_tax_share": 0.50, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "同指数贴水折价观察AAA科创债",
    },
    {
        "code": "511070", "kline_id": "etf_511070", "shard": "etfs_onshore.json",
        "name": "南方基准做市公司债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 4.5, "coupon_pct": 2.15, "spread_bp": 44.0,
        "spread_dur": 4.24, "fee_pct": 0.20, "corp_tax_share": 0.50, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "上证基准做市信用债（做市报价支撑+质押库）",
    },
    {
        "code": "511110", "kline_id": "etf_511110", "shard": "etfs_onshore.json",
        "name": "易方达基准做市公司债ETF", "group": "cn_credit", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 4.35, "coupon_pct": 2.14, "spread_bp": 44.0,
        "spread_dur": 3.91, "fee_pct": 0.20, "corp_tax_share": 0.50, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "上证基准做市信用债（质押库+深度流动）",
    },
    # --- 5 US Bonds (reconciled with gir_core.tax_rules.US_BOND_ETF_QII_REGISTRY) ---
    {
        "code": "SHY", "kline_id": "etf_SHY", "shard": "etfs_offshore.json",
        "name": "iShares 1-3年美债ETF", "group": "us_sovereign", "currency": "USD",
        "anchor_rate": "US2Y", "maturity_y": 1.9, "coupon_pct": 4.53, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.15, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 100.0, "wht_pct": 10.0,
        "role_zh": "1-3年短端名义美债（纯Fed政策路径锚）",
    },
    {
        "code": "VTIP", "kline_id": "etf_VTIP", "shard": "etfs_offshore.json",
        "name": "Vanguard 0-5年抗通胀美债ETF", "group": "us_tips", "currency": "USD",
        "anchor_rate": "DFII10", "maturity_y": 2.5, "coupon_pct": 2.46, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.03, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 100.0, "wht_pct": 10.0,
        "role_zh": "短端抗通胀TIPS（Vanguard不单发月度QII表，离岸券商保守按10% WHT计提）",
    },
    {
        "code": "BND", "kline_id": "etf_BND", "shard": "etfs_offshore.json",
        "name": "Vanguard 全美国债券市场ETF", "group": "us_agg", "currency": "USD",
        "anchor_rate": "US10Y", "maturity_y": 7.6, "coupon_pct": 4.70, "spread_bp": 42.0,
        "spread_dur": 1.5, "fee_pct": 0.03, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 45.0, "wht_pct": 10.0,
        "role_zh": "美国综合债（45%UST+26%负凸性MBS+25%IG，MOVE敏感；Vanguard无月度QII表）",
    },
    {
        "code": "TLT", "kline_id": "etf_TLT", "shard": "etfs_offshore.json",
        "name": "iShares 20+年美债ETF", "group": "us_ultra_sovereign", "currency": "USD",
        "anchor_rate": "US30Y", "maturity_y": 24.5, "coupon_pct": 4.95, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.15, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 100.0, "wht_pct": 10.0,
        "role_zh": "20+年超长美债（当前股债正相关，须等US10Y>5.25%或衰退）",
    },
    {
        "code": "USHY", "kline_id": "etf_USHY", "shard": "etfs_offshore.json",
        "name": "iShares 广谱美元高收益债ETF", "group": "us_hy", "currency": "USD",
        "anchor_rate": "US10Y", "maturity_y": 4.2, "coupon_pct": 7.97, "spread_bp": 331.0,
        "spread_dur": 3.3, "fee_pct": 0.08, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 15.0, "wht_pct": 10.0,
        "role_zh": "美元高收益信用债（警惕CCC极端分化与私募信贷赎回闸门）",
    },
    # --- 10 Cash / MMF ETFs (3 CN + 3 HK + 3 US + 1 Ireland UCITS) ---
    {
        "code": "511360", "kline_id": "etf_511360", "shard": "etfs_onshore.json",
        "name": "海富通短融ETF", "group": "cn_cash", "currency": "CNY",
        "anchor_rate": "CN2Y", "maturity_y": 0.35, "coupon_pct": 1.57, "spread_bp": 30.0,
        "spread_dur": 0.25, "fee_pct": 0.20, "corp_tax_share": 0.50, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "场内现金王（T+0、0.20%低费；含企业短融增值税与个税披露）",
    },
    {
        "code": "511880", "kline_id": "etf_511880", "shard": "etfs_onshore.json",
        "name": "银华日利场内货基", "group": "cn_cash", "currency": "CNY",
        "anchor_rate": "CN2Y", "maturity_y": 0.15, "coupon_pct": 1.52, "spread_bp": 15.0,
        "spread_dur": 0.0, "fee_pct": 0.39, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "场内T+0货基（严禁周五尾盘溢价追买，警惕12/30优惠到期）",
    },
    {
        "code": "511990", "kline_id": "etf_511990", "shard": "etfs_onshore.json",
        "name": "华宝添益场内货基", "group": "cn_cash", "currency": "CNY",
        "anchor_rate": "CN2Y", "maturity_y": 0.15, "coupon_pct": 1.45, "spread_bp": 10.0,
        "spread_dur": 0.0, "fee_pct": 0.44, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "场内T+0货基（净值100元锚定，费率高于511360）",
    },
    {
        "code": "03053", "kline_id": "etf_03053", "shard": "etfs_offshore.json",
        "name": "南方东英港元货币ETF", "group": "hk_cash", "currency": "HKD",
        "anchor_rate": "US2Y", "maturity_y": 0.12, "coupon_pct": 3.27, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.31, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "港股账户港元活钱停泊（盘口最深，实时锚1M HIBOR）",
    },
    {
        "code": "03152", "kline_id": "etf_03152", "shard": "etfs_offshore.json",
        "name": "博时港元货币ETF", "group": "hk_cash", "currency": "HKD",
        "anchor_rate": "US2Y", "maturity_y": 0.12, "coupon_pct": 3.27, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.22, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "低费率港元货币ETF（比03053年省9bp费率）",
    },
    {
        "code": "03096", "kline_id": "etf_03096", "shard": "etfs_offshore.json",
        "name": "南方东英美元货币ETF（港股）", "group": "hk_usd_cash", "currency": "HKD",
        "anchor_rate": "US2Y", "maturity_y": 0.12, "coupon_pct": 4.25, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.35, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "仅限港股通外纯港户备选（0.35%费率偏高且含USDHKD报价噪音）",
    },
    {
        "code": "SGOV", "kline_id": "etf_SGOV", "shard": "etfs_offshore.json",
        "name": "iShares 0-3月美国国库券ETF", "group": "us_cash", "currency": "USD",
        "anchor_rate": "US2Y", "maturity_y": 0.12, "coupon_pct": 4.35, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.09, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 100.0, "wht_pct": 10.0,
        "role_zh": "美股流动性最深0-3M短债现金停泊（须注意$60k美国遗产税红线）",
    },
    {
        "code": "VBIL", "kline_id": "etf_VBIL", "shard": "etfs_offshore.json",
        "name": "Vanguard 0-3月美国国库券ETF", "group": "us_cash", "currency": "USD",
        "anchor_rate": "US2Y", "maturity_y": 0.12, "coupon_pct": 4.35, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.06, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 100.0, "wht_pct": 10.0,
        "role_zh": "最低费率美股短债ETF（0.06%，Vanguard无月度QII表且须防$60k美国遗产税红线）",
    },
    {
        "code": "USFR", "kline_id": "etf_USFR", "shard": "etfs_offshore.json",
        "name": "WisdomTree 美国浮息国债ETF（周重置）", "group": "us_frn", "currency": "USD",
        "anchor_rate": "US2Y", "maturity_y": 0.02, "coupon_pct": 4.42, "spread_bp": 14.0,
        "spread_dur": 0.0, "fee_pct": 0.15, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": True, "qii_exempt_pct": 100.0, "wht_pct": 10.0,
        "role_zh": "加息期利器（每周重置利率，加息增厚票息、降息对称回落）",
    },
    {
        "code": "IB01", "kline_id": "etf_IB01", "shard": "etfs_offshore.json",
        "name": "iShares 0-1年美债UCITS（爱尔兰累积）", "group": "ucits_cash", "currency": "USD",
        "anchor_rate": "US2Y", "maturity_y": 0.45, "coupon_pct": 4.45, "spread_bp": 0.0,
        "spread_dur": 0.0, "fee_pct": 0.07, "corp_tax_share": 0.0, "vat_share": 0.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "role_zh": "海外华人美元停泊最优解（0%美国遗产税、0%预扣税、0.07%低费累积）",
    },
    # --- 2 CN Convertible Bond ETFs ---
    {
        "code": "511380", "kline_id": "etf_511380", "shard": "etfs_onshore.json",
        "name": "博时中证可转债ETF（全市场）", "group": "cn_cb_all", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 3.5, "coupon_pct": 1.60, "spread_bp": 120.0,
        "spread_dur": 2.2, "fee_pct": 0.20, "corp_tax_share": 1.0, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "credit_tail_beta": 1.00, "eq_beta_csi1000": 0.355,
        "role_zh": "全市场可转债龙头（弹性大，但对AA-以下信用排雷满敞口）",
    },
    {
        "code": "511180", "kline_id": "etf_511180", "shard": "etfs_onshore.json",
        "name": "海富通上证投资级可转债ETF", "group": "cn_cb_ig", "currency": "CNY",
        "anchor_rate": "CN10Y", "maturity_y": 3.8, "coupon_pct": 1.75, "spread_bp": 65.0,
        "spread_dur": 1.1, "fee_pct": 0.30, "corp_tax_share": 1.0, "vat_share": 1.0, "vat_grandfathered": False,
        "us_situs": False, "qii_exempt_pct": 100.0, "wht_pct": 0.0,
        "credit_tail_beta": 0.35, "eq_beta_csi1000": 0.251,
        "role_zh": "跟踪纳入主体 AA 及以上且评级展望非负面的转债指数",
    },
    # --- 1 US REIT ETF ---
    {
        "code": "XLRE", "kline_id": "etf_XLRE", "shard": "etfs_offshore.json",
        "name": "SPDR 美国房地产REITs ETF", "group": "us_reit", "currency": "USD",
        "anchor_rate": "US10Y", "fee_pct": 0.08,
        "us_situs": True, "role_zh": "美国上市房地产股票与REITs指数基金",
    },
)


# ---------------------------------------------------------------------------
# 4. Internal Helpers: K-Lines, Empirical OLS, HLN-DM & PIT Backtests
# ---------------------------------------------------------------------------

def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


KLINE_SHARDS = ("core.json", "etfs_onshore.json", "etfs_offshore.json", "etfs_crossborder.json")
_FIXED_INCOME_INDEX_MARKETS = {
    "idx_sh000832": "a-share", "idx_sh000852": "a-share", "idx_sh000300": "a-share",
    "idx_932047": "a-share", "idx_932006": "a-share", "idx_SPX": "us-stock",
}
_FIXED_INCOME_FUND_SERIES = {row["kline_id"]: row for row in THIRTY_FI_ETFS}
_FIXED_INCOME_KLINE_IDS = set(_FIXED_INCOME_INDEX_MARKETS) | _FIXED_INCOME_FUND_SERIES.keys()


def _load_kline_shards(
    repo_root: Path,
    cutoff: str | None,
    *,
    calendar_overrides=None,
    shard_docs_out: dict[str, dict[str, Any]] | None = None,
):
    """Take each shard version known at the cutoff and use completed local sessions only."""
    out: dict[str, list[list[Any]]] = {}
    selected = {}
    details = {}
    for name in KLINE_SHARDS:
        relative = f"equity/state/klines/{name}"
        try:
            raw = (repo_root / relative).read_bytes()
            current = json.loads(raw)
        except (OSError, ValueError):
            raw, current = b"", {}
        doc, evidence = select_known_shard(repo_root, relative, current, sha256(raw).hexdigest(), cutoff)
        selected[name] = evidence
        if shard_docs_out is not None:
            shard_docs_out[name] = doc
        # Selection already bounds bars to the point-in-time cutoff. Prefer `known_at`
        # over post-cutoff finalization `generated_at_cst` so intraday candles stay excluded.
        available_at = evidence.get("known_at") or evidence.get("generated_at_cst")
        for kid, item in (doc.get("series") or {}).items():
            if kid not in _FIXED_INCOME_KLINE_IDS:
                continue
            spec = _FIXED_INCOME_FUND_SERIES.get(kid)
            if spec and (item.get("code", spec["code"]) != spec["code"]
                         or item.get("currency", spec["currency"]) != spec["currency"]):
                continue
            venue = _FIXED_INCOME_INDEX_MARKETS.get(kid)
            if venue is None:
                listing = nef.VENUES.get(item.get("group"))
                venue = listing[0] if listing else None
            if venue is None:
                continue
            bars = [bar for bar in item.get("bars") or ()
                    if isinstance(bar, list) and len(bar) >= 5 and (day := valid_iso_date(bar[0]))
                    and type(bar[4]) in (int, float) and math.isfinite(bar[4]) and bar[4] > 0
                    and closing_quote_available(day, venue, available_at, calendar_overrides)]
            if bars:
                out[kid] = bars
                details[kid] = {"provider": item.get("provider"), **evidence}
                if spec:
                    details[kid]["currency"] = item.get("currency")
                    details[kid]["code"] = item.get("code")
    return out, details, selected


def _bars_date_close(bars: Sequence[Sequence[Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for b in bars:
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0:
            out[str(b[0])[:10]] = float(b[4])
    return out


def _ann_vol_from_bars(bars: Sequence[Sequence[Any]]) -> float | None:
    closes = [float(b[4]) for b in bars if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0]
    if len(closes) < 10:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    mu = sum(rets) / len(rets)
    var = sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1)
    return math.sqrt(max(0.0, var)) * math.sqrt(252.0) * 100.0


def _empirical_beta_corr(
    asset_map: dict[str, float],
    driver_map: dict[str, float],
    *,
    driver_is_rate: bool = False,
) -> dict[str, float | int | None]:
    common = sorted(set(asset_map) & set(driver_map))
    if len(common) < 20:
        return {"n": len(common), "beta": None, "corr": None}
    ys, xs = [], []
    for i in range(1, len(common)):
        d0, d1 = common[i - 1], common[i]
        a0, a1 = asset_map[d0], asset_map[d1]
        x0, x1 = driver_map[d0], driver_map[d1]
        if a0 <= 0 or a1 <= 0:
            continue
        r_a = (a1 / a0 - 1.0) * 100.0
        if driver_is_rate:
            dx = (x1 - x0) * 100.0
        else:
            if x0 <= 0 or x1 <= 0:
                continue
            dx = (x1 / x0 - 1.0) * 100.0
        ys.append(r_a)
        xs.append(dx)
    n = len(ys)
    if n < 15:
        return {"n": n, "beta": None, "corr": None}
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 1e-12 or syy <= 1e-12:
        return {"n": n, "beta": None, "corr": None}
    beta = sxy / sxx
    corr = sxy / math.sqrt(sxx * syy)
    out = {"n": n, "beta": round(beta, 5), "corr": round(corr, 3)}
    if driver_is_rate:
        out["empirical_duration_y"] = round(-beta * 100.0, 2)
    return out


def _empirical_two_factor_credit_ols(
    etf_bars: Sequence[Sequence[Any]],
    gov_5y_map: dict[str, float],
    aaa_5y_spread_bp_map: dict[str, float],
) -> dict[str, Any]:
    """Live 2-factor empirical OLS: r_etf(%) = a + b_r * Δy_5Y(bp) + b_s * Δs_AAA5Y(bp)."""
    etf_map = _bars_date_close(etf_bars)
    common = sorted(set(etf_map) & set(gov_5y_map) & set(aaa_5y_spread_bp_map))
    X, y = [], []
    for i in range(1, len(common)):
        d0, d1 = common[i - 1], common[i]
        p0, p1 = etf_map[d0], etf_map[d1]
        if p0 <= 0 or p1 <= 0:
            continue
        ret_pct = (p1 / p0 - 1.0) * 100.0
        dy_bp = (gov_5y_map[d1] - gov_5y_map[d0]) * 100.0
        ds_bp = aaa_5y_spread_bp_map[d1] - aaa_5y_spread_bp_map[d0]
        X.append([1.0, dy_bp, ds_bp])
        y.append(ret_pct)
    if len(y) < 25:
        return {"n": len(y), "empirical_rate_dur_y": None, "empirical_spread_dur_y": None, "r2": None}
    w = fit_ridge(X, y, alpha=1e-6, penalize_intercept=False)
    preds = [w[0] + w[1] * row[1] + w[2] * row[2] for row in X]
    my = sum(y) / len(y)
    sst = sum((v - my) ** 2 for v in y)
    ssr = sum((v - p) ** 2 for v, p in zip(y, preds))
    r2 = max(0.0, 1.0 - ssr / sst) if sst > 1e-12 else 0.0
    return {
        "n": len(y),
        "empirical_rate_dur_y": round(-w[1] * 100.0, 2),
        "empirical_spread_dur_y": round(-w[2] * 100.0, 2),
        "r2": round(r2, 3),
    }


def _conformal_rate_cone_bp(
    series_map: dict[str, float],
    *,
    expected_delta_bp: float,
    horizon: int,
    vol_multiplier: float,
) -> dict[str, float] | None:
    vals = [value for day, value in sorted(series_map.items())
            if valid_iso_date(day) and type(value) in (int, float) and math.isfinite(value)]
    if len(vals) < horizon + 20:
        return None
    eff_delta_bp = 0.0 if horizon == 5 else float(expected_delta_bp)
    diffs_bp = [(vals[i + horizon] - vals[i]) * 100.0 for i in range(len(vals) - horizon)]
    recent = diffs_bp[-120:]
    mu = sum(recent) / len(recent)
    sd = math.sqrt(max(1e-6, sum((x - mu) ** 2 for x in recent) / max(1, len(recent) - 1)))
    std_res = sorted((x - mu) / sd for x in recent)
    q_z, _ = _blended_conformal_quantiles(std_res, horizon=horizon, aci_scale=vol_multiplier)
    out = {
        f"p{int(q * 100):02d}": round(eff_delta_bp + q_z[q] * sd, 2)
        for q in QUANTILE_LEVELS
    }
    out["eff_drift_bp"] = round(eff_delta_bp, 2)
    return out


def _fast_etf_conformal_cone_pct(
    bars: Sequence[Sequence[Any]],
    *,
    expected_ret_pct: float,
    horizon: int,
    vol_multiplier: float,
) -> dict[str, Any] | None:
    closes = [float(b[4]) for b in bars if isinstance(b, list) and len(b) >= 5
              and type(b[4]) in (int, float) and math.isfinite(b[4]) and b[4] > 0]
    if len(closes) < horizon + 20:
        return None
    # Enforce zero 5-day directional drift (W2-06 / W3-04: horizon == 5 -> eff_drift_pct = 0.0)
    eff_drift_pct = 0.0 if horizon == 5 else float(expected_ret_pct)
    h_rets = [(closes[i + horizon] / closes[i] - 1.0) * 100.0 for i in range(len(closes) - horizon)]
    recent = h_rets[-120:]
    mu = sum(recent) / len(recent)
    sd = math.sqrt(max(1e-8, sum((r - mu) ** 2 for r in recent) / max(1, len(recent) - 1)))
    std_z = sorted((r - mu) / sd for r in recent)
    q_z, cvar_z = _blended_conformal_quantiles(std_z, horizon=horizon, aci_scale=vol_multiplier)
    out = {f"p{int(q * 100):02d}": round(eff_drift_pct + q_z[q] * sd, 3) for q in QUANTILE_LEVELS}
    out["cvar_05_pct"] = round(eff_drift_pct + cvar_z * sd, 3)
    out["eff_drift_pct"] = round(eff_drift_pct, 3)
    return out


def _pit_backtest_rate_or_spread(
    series_map: dict[str, float],
    *,
    is_yield_pct: bool,
    horizons: tuple[int, ...] = (5, 20),
    min_train: int = 70,
) -> dict[str, Any]:
    """Strict PIT walk-forward backtest (min_train>=22, horizon-scaled DtACI, zero 4-stacked over-inflation)."""
    days = sorted(series_map.keys())
    raw_vals = [float(series_map[d]) for d in days]
    vals_bp = [v * 100.0 if is_yield_pct else v for v in raw_vals]
    n = len(vals_bp)
    # Hard lower bound >= 22 prevents any Python negative-index future leak!
    safe_min_train = max(int(min_train), 22)
    results: dict[str, Any] = {}

    # Strictly causal 1-day differences and bias-corrected EWMA(0.94) / 5d variance (zero look-ahead)
    d1_sq: list[float] = [0.0] * n
    ewma_var: list[float] = [1e-4] * n
    ewma_num = 0.0
    ewma_den = 0.0
    for k in range(1, n):
        dk = vals_bp[k] - vals_bp[k - 1]
        sq = dk * dk
        d1_sq[k] = sq
        ewma_num = 0.94 * ewma_num + sq
        ewma_den = 0.94 * ewma_den + 1.0
        ewma_var[k] = max(1e-4, ewma_num / ewma_den)

    for h in horizons:
        start_t = max(safe_min_train, h + 15)
        if n <= start_t + h + 15:
            continue
        mod_abs_err: list[float] = []
        n5_abs_err: list[float] = []
        rw_abs_err: list[float] = []
        mod_sq_err: list[float] = []
        n5_sq_err: list[float] = []
        rw_sq_err: list[float] = []
        crps_mod: list[float] = []
        crps_rw: list[float] = []
        pit_u_vals: list[float] = []
        cov80 = 0
        cov90 = 0

        matured_z: list[float] = []
        pending: list[tuple[int, float, float | None, tuple[float, ...] | None]] = []
        dtaci = DtACIState(horizon=h)
        cached_ou: tuple[float, float] = (0.985, vals_bp[start_t])

        for t in range(start_t, n - h):
            # 1. Release strictly settled observations (s_idx <= t) with horizon-scaled DtACI (`gamma_k / h`)
            if pending:
                still: list[tuple[int, float, float | None, tuple[float, ...] | None]] = []
                for s_idx, zv, r80_base, issued_scales in pending:
                    if s_idx <= t:
                        matured_z.append(zv)
                        eff_blk_now = min(len(matured_z), 180) / max(1.0, float(h))
                        if eff_blk_now >= 15.0 and r80_base is not None and issued_scales is not None:
                            dtaci.update(abs(zv), r80_base, issued_scales)
                    else:
                        still.append((s_idx, zv, r80_base, issued_scales))
                pending = still

            # 2. Forecast center: zero-drift martingale for sovereign yields (near-unit-root levels),
            #    strictly PIT Kendall break-gated OU mean reversion for credit spreads (h > 5).
            cur = vals_bp[t]
            phi = 0.995
            if h == 5 or is_yield_pct:
                pred_delta = 0.0
            else:
                if (t - start_t) % 5 == 0:
                    win = vals_bp[max(0, t - 180) : t + 1]
                    ou_pit = fit_ou_credit_spread(win, horizon_days=h)
                    cached_ou = (float(ou_pit["ar1_phi_kendall"]), float(ou_pit["equilibrium_theta_bp"]))
                    g_pit = float(ou_pit["break_gate_g"])
                else:
                    win_short = vals_bp[max(0, t - 60) : t + 1]
                    if len(win_short) >= 21:
                        d_s = [win_short[k] - win_short[k - 1] for k in range(1, len(win_short))]
                        mu_ds = sum(d_s) / len(d_s)
                        sd_ds = math.sqrt(max(1e-9, sum((d - mu_ds) ** 2 for d in d_s) / max(1, len(d_s) - 1)))
                        z20_pit = (cur - win_short[-21]) / (sd_ds * math.sqrt(20.0))
                        g_pit = math.exp(-(max(0.0, abs(z20_pit) - 1.5) ** 2))
                    else:
                        g_pit = 1.0
                phi, theta = cached_ou
                pred_delta = 0.50 * g_pit * (theta - cur) * (1.0 - (phi ** h))
            naive5_delta = (vals_bp[t] - vals_bp[t - 5]) * (h / 5.0)
            actual_delta = vals_bp[t + h] - cur

            # 3. Clean causal EWMA(0.94) + HARQ-attenuated short-term vol (eliminates 4-stacked over-inflation!)
            d1_win = [vals_bp[k] - vals_bp[k - 1] for k in range(max(1, t - 21), t + 1)]
            sd_1d = math.sqrt(max(1e-4, sum(d * d for d in d1_win) / len(d1_win)))
            iid_sigma_h = sd_1d * math.sqrt(float(h))

            v_ewma = ewma_var[t]
            v5_win = d1_sq[max(1, t - 4) : t + 1]
            v5 = max(1e-4, sum(v5_win) / float(len(v5_win)))
            att = harq_quarticity_attenuation(d1_sq[max(1, t - 21) : t + 1])
            log_diff = math.log(v5) - math.log(v_ewma)
            v_daily = v_ewma * math.exp(max(-0.50, min(0.50, att * (0.20 if h <= 5 else 0.10) * log_diff)))
            sigma_h = max(1e-3, math.sqrt(v_daily * float(h)))

            r80_for_q: float | None = None
            scales_for_q: tuple[float, ...] | None = None
            if len(matured_z) >= 15:
                wz = matured_z[-180:]
                eff_blk = len(wz) / max(1.0, float(h))
                base_qz, _ = symmetric_conformal_quantiles(wz, horizon=h, aci_scale=1.0)
                use_aci = eff_blk >= 15.0
                if use_aci:
                    r80_for_q = base_qz[0.90]
                    scales_for_q = dtaci.snapshot_log_scales()
                active_scale = dtaci.aci_scale if use_aci else 1.0
                q_z = {q: base_qz[q] * active_scale for q in QUANTILE_LEVELS}
                q_map = {q: pred_delta + q_z[q] * sigma_h for q in QUANTILE_LEVELS}
                cm = crps_from_quantiles(actual_delta, q_map)
                cb = gaussian_quantile_score(actual_delta, 0.0, iid_sigma_h)
                crps_mod.append(cm)
                crps_rw.append(cb)
                pit_u_vals.append(round(pit_cdf_from_quantiles(actual_delta, q_map), 6))
                if q_map[0.10] <= actual_delta <= q_map[0.90]:
                    cov80 += 1
                if q_map[0.05] <= actual_delta <= q_map[0.95]:
                    cov90 += 1
                mod_abs_err.append(abs(pred_delta - actual_delta))
                n5_abs_err.append(abs(naive5_delta - actual_delta))
                rw_abs_err.append(abs(actual_delta))
                mod_sq_err.append((pred_delta - actual_delta) ** 2)
                n5_sq_err.append((naive5_delta - actual_delta) ** 2)
                rw_sq_err.append(actual_delta ** 2)

            if sigma_h > 1e-6:
                pending.append((t + h, max(-10.0, min(10.0, (actual_delta - pred_delta) / sigma_h)), r80_for_q, scales_for_q))

        m = len(mod_abs_err)
        if m < 10:
            continue
        results[f"{h}d"] = {
            "horizon_days": h,
            "samples": m,
            "effective_blocks": round(m / float(h), 2),
            "model_mae_bp": round(sum(mod_abs_err) / m, 3),
            "naive_5d_mae_bp": round(sum(n5_abs_err) / m, 3),
            "rw_mae_bp": round(sum(rw_abs_err) / m, 3),
            "model_rmse_bp": round(math.sqrt(sum(mod_sq_err) / m), 3),
            "naive_5d_rmse_bp": round(math.sqrt(sum(n5_sq_err) / m), 3),
            "rw_rmse_bp": round(math.sqrt(sum(rw_sq_err) / m), 3),
            "model_crps_bp": round(sum(crps_mod) / m, 4),
            "rw_crps_bp": round(sum(crps_rw) / m, 4),
            "coverage_80_pct": round(100.0 * cov80 / m, 2),
            "coverage_90_pct": round(100.0 * cov90 / m, 2),
            "pit_u_values": pit_u_vals,
            "dm_vs_naive_5d_mse": diebold_mariano(mod_sq_err, n5_sq_err, horizon=h),
            "dm_vs_rw_mse": diebold_mariano(mod_sq_err, rw_sq_err, horizon=h),
            "dm_vs_rw_crps": diebold_mariano(crps_mod, crps_rw, horizon=h),
        }
    return results


# ---------------------------------------------------------------------------
# 5. Main Panoramic Entry Point
# ---------------------------------------------------------------------------

def _curve_input_row(series, value, basis, cutoff, base=None, **extra):
    row = {"series": series, "used_yield_pct": value, "basis": basis, **extra}
    if base:
        receipt = base.get("received_at")
        # Treasury and ChinaBond use the same market clocks as the source parser.
        zone, release = (ner.BJ, ner.CN_CURVE_RELEASE) if series.startswith("cn_") else (ner.NY, time(15, 30))
        try:
            date_is_known = ner.is_available(base["observed_on"], datetime.fromisoformat(receipt), zone, release)
            url = urlsplit(base["url"])
            digest = base["response_sha256"]
            valid_receipt = (url.scheme == "https" and bool(url.hostname) and not url.username and not url.password
                             and isinstance(digest, str) and bool(re.fullmatch(r"[0-9a-f]{64}", digest)))
        except (KeyError, TypeError, ValueError):
            date_is_known = valid_receipt = False
        row["archive_base"] = {
            **base, "known_by_cutoff": bool(date_is_known and valid_receipt
                                              and available_by(cutoff, received_at=receipt)),
        }
    return row


def _fund_close_value_receipts(row, cutoff, calendar_overrides):
    """The model needs original price values, in addition to provider and date."""
    receipts = fund_evidence.fund_close_receipts(row, cutoff, calendar_overrides=calendar_overrides)
    if not receipts:
        return []
    bound = []
    expected = {"code": row["code"], "currency": row["currency"], "observation_date": row["day"], "value": row["close"]}
    for receipt in receipts:
        identity = receipt.get("price_identity")
        if (isinstance(identity, dict) and identity.get("field") in {"close", "ss"}
                and fund_evidence.positive(identity.get("value"))
                and all(identity.get(key) == value for key, value in expected.items())):
            bound.append(receipt)
    exchange_url = nef.exchange_fund_price_url(row["code"])
    if (any(receipt["url"] == exchange_url for receipt in bound)
            or (len({fund_evidence.fund_source_publisher(receipt["url"]) for receipt in bound}) >= 2
                and len({receipt["response_sha256"] for receipt in bound}) >= 2)):
        return bound
    return []


def _fund_close_observation(spec, row, price_receipts, bars, detail, cutoff):
    if price_receipts:
        return {"value": row["close"], "basis": "verified_listing_close", "day": row["day"],
                "currency": spec["currency"], "receipts": price_receipts}
    if (bars and detail.get("code") == spec["code"] and detail.get("currency") == spec["currency"]
            and available_by(cutoff, received_at=detail.get("known_at"))):
        return {"value": bars[-1][4], "basis": "historical_kline_close", "day": bars[-1][0],
                "currency": spec["currency"], "series_input_evidence": detail}
    return {"value": None, "basis": "missing", "day": None, "currency": spec["currency"]}


def _qualified_hibor(rates_obs, cutoff):
    key = "hkab_one_month"
    receipt = (rates_obs.get("latest_observation_receipts") or {}).get(key) or {}
    day = valid_iso_date(receipt.get("observation_date"))
    if not day or receipt.get("url") != ner.METHODS["hkab"] or receipt.get("source_class") != "official_source":
        return None
    observed = _timestamp(receipt.get("source_timestamp"))
    received = _timestamp(receipt.get("received_at"))
    digest = receipt.get("response_sha256")
    if (observed is None or received is None or cutoff is None
            or not observed <= received <= cutoff or observed.astimezone(nep_store.CST).date().isoformat() != day
            or observed.astimezone(nep_store.CST).time() < time(11, 15)
            or not isinstance(digest, str) or not re.fullmatch(r"(?!0{64})[a-f0-9]{64}", digest)):
        return None
    observed_day = date.fromisoformat(day)
    if not 0 <= (cutoff.astimezone(nep_store.CST).date() - observed_day).days <= 7:
        return None
    value = _safe_float((rates_obs.get("series") or {}).get(key, {}).get(day))
    return {**receipt, "yield_pct": value} if value is not None else None


def evaluate_fixed_income_panoramic(
    repo_root: Path,
    *,
    include_backtest: bool = True,
    include_live_fetch: bool = False,
) -> dict[str, Any]:
    """Run all 5 Fixed-Income / Credit / CB / REIT / Cash layers offline & deterministically."""
    root = Path(repo_root)
    ms_doc = _load_json(root / "equity" / "state" / "market_state.json")
    cutoff = ms_doc.get("as_of_cst")
    stop = datetime.fromisoformat(cutoff) if cutoff else None
    if stop is not None and stop.utcoffset() is None:
        raise ValueError("固收刊期截点须有时区")

    try:
        rates_obs = ner.settlement_observations(
            root, known_at=cutoff, include_curve_receipts=True, include_observation_receipts=True,
        ) if cutoff else {}
    except (OSError, TypeError, KeyError, ValueError):
        rates_obs = {"captured_at": None, "series": {}}
    rate_series: dict[str, dict[str, float]] = rates_obs.get("series") or {}
    rate_receipts = rates_obs.get("curve_receipts") or {}
    for key, receipts in rate_receipts.items():
        available = rate_series.get(key, {})
        rate_series[key] = {
            day: value for day, value in available.items()
            if day not in receipts or available_by(cutoff, received_at=receipts[day].get("received_at"))
        }
    rates_obs["series"] = rate_series

    try:
        credit_pkt = nec.read_packet(root / nec.DIR, known_at=cutoff) if cutoff else {}
        credit_bundle = nec.curve_bundle(credit_pkt.get("sources") or {}, stop)
    except (OSError, TypeError, KeyError, ValueError):
        credit_pkt = {"sources": {}}
        credit_bundle = {}

    factors = extract_fixed_income_signals(
        root,
        include_live_fetch=include_live_fetch,
        rates_obs=rates_obs,
        credit_pkt=credit_pkt,
    )
    prop_5d = propagate_fixed_income_impulses(
        factors["saturated_intensities"],
        vol_only_intensities=factors.get("vol_only_intensities_5d", factors["vol_only_intensities"]),
        horizon_days=5,
        already_saturated=True,
    )
    prop_20d = propagate_fixed_income_impulses(
        factors["saturated_intensities"],
        vol_only_intensities=factors["vol_only_intensities"],
        horizon_days=20,
        already_saturated=True,
    )
    snap = factors["macro_snapshot"]
    as_of_date = date.fromisoformat(factors["as_of_date"])
    vol_mult_5d = float(prop_5d["vol_multiplier"])
    vol_mult = float(prop_20d["vol_multiplier"])

    calendar_overrides = ms_doc.get("calendar_overrides")
    shard_docs: dict[str, dict[str, Any]] = {}
    klines, index_details, shard_inputs = _load_kline_shards(
        root, cutoff, calendar_overrides=calendar_overrides, shard_docs_out=shard_docs
    )
    from .etf_inventory_helper import load_enriched_etf_inventory, validated_premium_observation

    etf_inv: dict[str, dict[str, Any]] = load_enriched_etf_inventory(root, cutoff=cutoff,
                                                                   calendar_overrides=calendar_overrides)
    etf_catalogue = _load_json(root / "equity" / "state" / "etf_universe.json")
    etf_by_code = {row["code"]: row for row in etf_catalogue.get("etfs") or [] if row.get("code")}

    from .fixed_income_factor_graph import load_non_equity_products_at

    nep_dir = root / nep_store.DIR
    product_packet = load_non_equity_products_at(root, cutoff)
    product_at = _timestamp(product_packet.get("captured_at"))
    if product_at is None or stop is None or product_at > stop:
        product_packet = {}
    nep_feeds = product_packet.get("feeds") or {}
    try:
        product_docs = nep_store.read_basis(nep_dir, product_packet, "disclosures") if product_packet else {}
    except (OSError, TypeError, KeyError, ValueError):
        product_docs = {}

    # -----------------------------------------------------------------------
    # LAYER 1: Sovereign & Real Yield Curves (Single-date CN + Regularized NSS + 3F TIPS DNS)
    # -----------------------------------------------------------------------
    cn_tenors_y = [0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 30.0]
    cn_tenor_keys = ("cn_3M", "cn_6M", "cn_1Y", "cn_2Y", "cn_3Y", "cn_5Y", "cn_7Y", "cn_10Y", "cn_30Y")

    def archive_base(key, day=None):
        series = rate_series.get(key) or {}
        day = day or max(series, default=None)
        if day not in series:
            return None
        return {
            "observed_on": day, "yield_pct": series[day],
            **rate_receipts.get(key, {}).get(day, {}),
        }

    def archived_or_assumed(keys, yields):
        rows = []
        for key, value in zip(keys, yields):
            base = archive_base(key)
            rows.append(_curve_input_row(key, value, "archive" if base else "assumption", cutoff, base))
        return rows

    # M5 fix: Match ALL 9 CN tenors to the exact same Chinabond valuation date!
    cn_2y_series = rate_series.get("cn_2Y") or {}
    common_cn_days = [day for day in credit_bundle.keys() & cn_2y_series.keys()
                      if len(credit_bundle[day].get("government", ())) == 8
                      and all(v is not None for v in credit_bundle[day]["government"])]
    cn_last_day = max(common_cn_days, default=None)
    cn_gov_row = credit_bundle[cn_last_day]["government"] if cn_last_day else None
    if cn_gov_row:
        cn_2y_observed = cn_2y_series[cn_last_day]
        cn_yields_pct = [
            float(cn_gov_row[0]),
            float(cn_gov_row[1]),
            float(cn_gov_row[2]),
            float(cn_2y_observed),
            float(cn_gov_row[3]),
            float(cn_gov_row[4]),
            float(cn_gov_row[5]),
            float(cn_gov_row[6]),
            float(cn_gov_row[7]),
        ]
    else:
        cn_last_day = max(set.intersection(*(set(rate_series.get(k, {})) for k in cn_tenor_keys)), default=None)
        cn_yields_pct = [
            float(rate_series[k][cn_last_day or max(rate_series[k])]) if rate_series.get(k) else fallback
            for k, fallback in zip(cn_tenor_keys, (1.20, 1.20, 1.1733, 1.20, 1.2073, 1.3162, 1.3975, 1.584, 2.0706))
        ]

    if cn_gov_row:
        sources = credit_pkt.get("sources") or {}
        current = sources.get("cn") or {}
        cn_source = current if cn_last_day in (current.get("values") or {}) else sources.get("history") or {}
        credit_receipt = {k: cn_source[k] for k in ("url", "received_at", "response_sha256") if k in cn_source}
        curve_inputs = []
        for key, value in zip(cn_tenor_keys, cn_yields_pct):
            if key == "cn_2Y":
                row = _curve_input_row(key, value, "archive", cutoff, archive_base(key, cn_last_day))
            else:
                base = {"observed_on": cn_last_day, "yield_pct": value, **credit_receipt}
                row = _curve_input_row(key, value, "archive", cutoff, base)
            curve_inputs.append(row)
    else:
        curve_inputs = [_curve_input_row(key, value, "archive", cutoff, archive_base(key, cn_last_day))
                        for key, value in zip(cn_tenor_keys, cn_yields_pct)] if cn_last_day else archived_or_assumed(cn_tenor_keys, cn_yields_pct)

    us_tenors_y = [0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 20.0, 30.0]
    us_tenor_keys = ("us_3M", "us_6M", "us_1Y", "us_2Y", "us_3Y", "us_5Y", "us_7Y", "us_10Y", "us_20Y", "us_30Y")
    us_yields_pct = [
        float(rate_series[k][max(rate_series[k])]) if rate_series.get(k) else fallback
        for k, fallback in zip(us_tenor_keys, (4.35, 4.46, 4.61, 4.69, 4.72, 4.74, 4.82, 4.94, 5.36, 5.33))
    ]
    us_base_yields = us_yields_pct[:]
    # Smoothly shift US Treasury curve to fresher SSOT US2Y / US10Y / US30Y anchors (preserves same-date smoothness!)
    s2 = _safe_float(snap.get("us2y_pct"))
    s10 = _safe_float(snap.get("us10y_pct"))
    s30 = _safe_float(snap.get("us30y_pct"))
    shift_us = s2 is not None and s10 is not None and s30 is not None and min(s2, s10, s30) > 0
    if shift_us:
        d2 = float(s2) - us_yields_pct[3]
        d10 = float(s10) - us_yields_pct[7]
        d30 = float(s30) - us_yields_pct[9]
        for idx_u, t_yr in enumerate(us_tenors_y):
            if t_yr <= 2.0:
                shift = d2 * (t_yr / 2.0)
            elif t_yr <= 10.0:
                w = (t_yr - 2.0) / 8.0
                shift = d2 * (1.0 - w) + d10 * w
            else:
                w = (t_yr - 10.0) / 20.0
                shift = d10 * (1.0 - w) + d30 * w
            us_yields_pct[idx_u] = round(us_yields_pct[idx_u] + shift, 4)
    tips_tenors_y = [5.0, 7.0, 10.0, 20.0, 30.0]
    tips_tenor_keys = ("tips_5Y", "tips_7Y", "tips_10Y", "tips_20Y", "tips_30Y")
    tips_yields_pct = [
        float(rate_series[k][max(rate_series[k])]) if rate_series.get(k) else fallback
        for k, fallback in zip(tips_tenor_keys, (2.58, 2.68, 2.79, 3.05, 3.19))
    ]
    tips_base_yields = tips_yields_pct[:]
    ssot_dfii10 = _safe_float(snap.get("dfii10_pct"))
    if ssot_dfii10 is not None:
        d_tips = float(ssot_dfii10) - tips_yields_pct[2]
        tips_yields_pct = [round(y + d_tips, 4) for y in tips_yields_pct]

    for keys, yields, base_yields, shifted, anchors in (
        (us_tenor_keys, us_yields_pct, us_base_yields, shift_us, ("us_2Y", "us_10Y", "us_30Y")),
        (tips_tenor_keys, tips_yields_pct, tips_base_yields, ssot_dfii10 is not None, ("tips_10Y",)),
    ):
        if not shifted:
            curve_inputs.extend(archived_or_assumed(keys, yields))
            continue
        for key, value, before_shift in zip(keys, yields, base_yields):
            base = archive_base(key)
            if key in anchors:
                anchor = factors["curve_anchor_sources"][key]
                provenance = {name: anchor[name] for name in ("field", "snapshot_observation") if name in anchor}
                row = _curve_input_row(key, value, anchor["basis"], cutoff, base, **provenance)
            else:
                row = _curve_input_row(key, value, "model_shifted", cutoff, base, anchor_series=list(anchors),
                                       **({} if base else {"base_assumption_pct": before_shift}))
            curve_inputs.append(row)

    # Exact Fritsch-Carlson Monotone PCHIP for bond repricing & 1Y roll-down interpolation
    cn_pchip = pchip_yield_curve(cn_tenors_y, cn_yields_pct)
    us_pchip = pchip_yield_curve(us_tenors_y, us_yields_pct)
    tips_pchip = pchip_yield_curve(tips_tenors_y, tips_yields_pct)

    # Fixed-lambda=0.35 Diebold-Li DNS as macro Level/Slope/Curvature factor extractor ONLY
    cn_dns_fixed = fit_dns_curve(cn_tenors_y, cn_yields_pct, lam=DEFAULT_DNS_LAMBDA)
    cn_dns_opt = fit_dns_curve_opt(cn_tenors_y, cn_yields_pct)
    cn_nss = fit_nss_curve(cn_tenors_y, cn_yields_pct)

    us_dns_fixed = fit_dns_curve(us_tenors_y, us_yields_pct, lam=DEFAULT_DNS_LAMBDA)
    us_dns_opt = fit_dns_curve_opt(us_tenors_y, us_yields_pct)
    us_nss = fit_nss_curve(us_tenors_y, us_yields_pct)
    # 5-point TIPS curve (< 7 tenors) uses PCHIP for flat-clamped pricing + 3-factor DNS for macro diagnostics
    tips_curve = fit_dns_curve_opt(tips_tenors_y, tips_yields_pct, lam_min=0.08, lam_max=1.50)

    omo = float(snap["omo_pct"])
    dr007 = float(snap["dr007_pct"])
    effr = float(snap["effr_pct"])

    fair_cn2y = round(omo + 0.08 * (dr007 - omo) - 0.03, 3)
    fair_cn10y = round(
        0.45 * 2.10
        + 0.35 * (dr007 + 0.30)
        + 0.20 * 1.45
        - 0.14 * factors["saturated_intensities"]["CN_BANK_OCI_ASSET_SCARCITY"]
        + 0.10 * factors["saturated_intensities"]["CN_PBOC_YCC_WINDOW_GUIDANCE"],
        3,
    )
    fair_cn30y = round(
        fair_cn10y
        + 0.44
        + 0.06 * factors["saturated_intensities"]["CN_GOV_BOND_SUPPLY_CALENDAR"]
        - 0.05 * factors["saturated_intensities"]["CN_BANK_OCI_ASSET_SCARCITY"],
        3,
    )

    # Keep the modeled term premium and omit an unobserved policy-probability adjustment.
    fair_us2y = round(effr + 0.45, 3)
    fair_dfii10 = round(
        2.35
        + 0.22 * factors["saturated_intensities"]["US_FED_SEP_POLICY_PATH"]
        + 0.18 * factors["saturated_intensities"]["US_TREASURY_SUPPLY_AUCTION"],
        3,
    )
    fair_t10yie = round(2.15 + 0.12 * factors["saturated_intensities"]["US_BREAKEVEN_INFLATION_IMPULSE"], 3)
    fair_us10y = round(fair_dfii10 + fair_t10yie, 3)
    fair_us30y = round(fair_us10y + 0.36 + 0.05 * factors["saturated_intensities"]["US_TREASURY_SUPPLY_AUCTION"], 3)

    live_us10y = round(us_yields_pct[7], 4)
    live_dfii10 = round(tips_yields_pct[2], 4)
    live_t10yie = round(live_us10y - live_dfii10, 4)

    live_levels: dict[str, float] = {
        "CN2Y": round(cn_yields_pct[3], 4),
        "CN10Y": round(cn_yields_pct[7], 4),
        "CN30Y": round(cn_yields_pct[8], 4),
        "US2Y": round(us_yields_pct[3], 4),
        "US10Y": live_us10y,
        "US30Y": round(us_yields_pct[9], 4),
        "DFII10": live_dfii10,
        "T10YIE": live_t10yie,
    }
    fair_levels: dict[str, float] = {
        "CN2Y": fair_cn2y,
        "CN10Y": fair_cn10y,
        "CN30Y": fair_cn30y,
        "US2Y": fair_us2y,
        "US10Y": fair_us10y,
        "US30Y": fair_us30y,
        "DFII10": fair_dfii10,
        "T10YIE": fair_t10yie,
    }

    us10_hist = rate_series.get("us_10Y") or {}
    tips10_hist = rate_series.get("tips_10Y") or {}
    t10yie_hist = {
        d: round(us10_hist[d] - tips10_hist[d], 4)
        for d in sorted(set(us10_hist) & set(tips10_hist))
    }
    hist_series_map: dict[str, dict[str, float]] = {
        "CN2Y": rate_series.get("cn_2Y") or {},
        "CN10Y": rate_series.get("cn_10Y") or {},
        "CN30Y": rate_series.get("cn_30Y") or {},
        "US2Y": rate_series.get("us_2Y") or {},
        "US10Y": us10_hist,
        "US30Y": rate_series.get("us_30Y") or {},
        "DFII10": tips10_hist,
        "T10YIE": t10yie_hist,
    }

    # Zero 5-day directional drift (horizon == 5 -> 0.0bp); 20-day retains macro fair-value reversion
    kappa_20d = 0.22
    fc_5d_bp: dict[str, float] = {}
    fc_20d_bp: dict[str, float] = {}
    for rk in RATE_TARGETS:
        if rk == "US10Y":
            continue
        mis_bp = (live_levels[rk] - fair_levels[rk]) * 100.0
        fc_5d_bp[rk] = 0.0
        fc_20d_bp[rk] = round(-kappa_20d * mis_bp + prop_20d["rate_deltas_bp"][rk], 2)
    fc_5d_bp["US10Y"] = 0.0
    fc_20d_bp["US10Y"] = round(fc_20d_bp["DFII10"] + fc_20d_bp["T10YIE"], 2)

    rate_nodes_out: dict[str, dict[str, Any]] = {}
    for rk in RATE_TARGETS:
        mis_bp = round((live_levels[rk] - fair_levels[rk]) * 100.0, 2)
        cone_5d = _conformal_rate_cone_bp(
            hist_series_map[rk], expected_delta_bp=fc_5d_bp[rk], horizon=5, vol_multiplier=vol_mult_5d,
        )
        cone_20d = _conformal_rate_cone_bp(
            hist_series_map[rk], expected_delta_bp=fc_20d_bp[rk], horizon=20, vol_multiplier=vol_mult,
        )
        rate_nodes_out[rk] = {
            "node": rk,
            "live_yield_pct": live_levels[rk],
            "fair_yield_pct": fair_levels[rk],
            "mispricing_bp": mis_bp,
            "forecast_5d_delta_bp": fc_5d_bp[rk],
            "forecast_20d_delta_bp": fc_20d_bp[rk],
            "expected_5d_yield_pct": round(live_levels[rk] + fc_5d_bp[rk] / 100.0, 4),
            "expected_20d_yield_pct": round(live_levels[rk] + fc_20d_bp[rk] / 100.0, 4),
            "cone_5d_delta_bp": cone_5d,
            "cone_20d_delta_bp": cone_20d,
            "risk_input_status": {
                "5d": "available" if cone_5d is not None else "insufficient_data",
                "20d": "available" if cone_20d is not None else "insufficient_data",
            },
        }

    # AFNS convexity adjustments across key sovereign tenors
    cn_afns_convexity_bp = {
        f"{t:g}Y": afns_convexity_adjustment(t, lam=DEFAULT_DNS_LAMBDA)["yield_adj_bp"]
        for t in (2.0, 5.0, 10.0, 30.0)
    }
    us_afns_convexity_bp = {
        f"{t:g}Y": afns_convexity_adjustment(t, lam=DEFAULT_DNS_LAMBDA)["yield_adj_bp"]
        for t in (2.0, 5.0, 10.0, 30.0)
    }

    # FRED THREEFYTP10 (NY Fed ACM 10Y term premium): strictly from archive/inputs, NEVER fabricated
    us_acm_tp10_series = (
        rate_series.get("THREEFYTP10")
        or rate_series.get("threefytp10")
        or rate_series.get("us_threefytp10")
        or {}
    )
    if us_acm_tp10_series:
        acm_day = max(us_acm_tp10_series.keys())
        acm_val = _safe_float(us_acm_tp10_series.get(acm_day))
        us_acm_tp10 = {
            "series_id": "THREEFYTP10",
            "status": "observed_in_archive" if acm_val is not None else "unavailable_in_archive",
            "observation_date": acm_day if acm_val is not None else None,
            "term_premium_10y_pct": round(acm_val, 4) if acm_val is not None else None,
            "expected_path_10y_pct": round(live_levels["US10Y"] - acm_val, 4) if acm_val is not None else None,
        }
    elif _safe_float(snap.get("threefytp10_pct")) is not None:
        acm_val = float(snap["threefytp10_pct"])
        us_acm_tp10 = {
            "series_id": "THREEFYTP10",
            "status": "observed_in_snapshot",
            "observation_date": factors["as_of_date"],
            "term_premium_10y_pct": round(acm_val, 4),
            "expected_path_10y_pct": round(live_levels["US10Y"] - acm_val, 4),
        }
    else:
        us_acm_tp10 = {
            "series_id": "THREEFYTP10",
            "status": "unavailable_in_archive",
            "observation_date": None,
            "term_premium_10y_pct": None,
            "expected_path_10y_pct": None,
        }

    # Pure-stdlib 3-factor China ACM term premium decomposition from aligned historical CN tenors
    cn_acm_candidates = [
        (t_yr, rate_series.get(k) or {})
        for t_yr, k in zip(cn_tenors_y, cn_tenor_keys)
        if len(rate_series.get(k) or {}) >= 25
    ]
    cn_acm_tp: dict[str, Any] | None = None
    if len(cn_acm_candidates) >= 3:
        common_acm_days = sorted(set.intersection(*(set(m.keys()) for _, m in cn_acm_candidates)))
        if len(common_acm_days) >= 25:
            acm_panel = {
                t_yr: [float(m[d]) for d in common_acm_days]
                for t_yr, m in cn_acm_candidates
            }
            cn_acm_tp = cn_3factor_acm_term_premium(acm_panel, lam=DEFAULT_DNS_LAMBDA)

    # Cross-holder after-tax equivalent yield table (tenor-matched CN 5Y CGB vs observed AAA 5Y credit;
    # falls back to CN10Y only if CN5Y is unobserved; omits credit column cleanly when credit_bundle absent)
    cn5y_observed = (
        round(cn_yields_pct[5], 4)
        if (cn_gov_row is not None or bool(rate_series.get("cn_5Y")))
        else None
    )
    cgb_ref_tenor = "CN5Y" if cn5y_observed is not None else "CN10Y"
    cgb_ref_yield = cn5y_observed if cn5y_observed is not None else live_levels["CN10Y"]
    cgb_ref_maturity_years = 5.0 if cn5y_observed is not None else 9.0
    cn_aaa5_live_bp: float | None = None
    if credit_bundle:
        s5_tmp = nec.spread_series(credit_bundle, "notes", 4)
        if s5_tmp:
            cn_aaa5_live_bp = float(s5_tmp[max(s5_tmp.keys())])
    cn_credit_ref_yield = (
        round(cgb_ref_yield + cn_aaa5_live_bp / 100.0, 4)
        if cn_aaa5_live_bp is not None
        else None
    )
    cross_holder_tax_table = cross_holder_after_tax_yield_table(
        cgb_yield_pct=cgb_ref_yield,
        credit_yield_pct=cn_credit_ref_yield,
        as_of_date=as_of_date,
        avg_maturity_years=cgb_ref_maturity_years,
    )
    cross_holder_tax_table["cgb_reference_tenor"] = cgb_ref_tenor

    layer1 = {
        "cn_curve": {
            "as_of": cn_last_day,
            "single_date_matched": cn_last_day is not None,
            "pricing_model": "PCHIP",
            "macro_factor_model": "DNS_FIXED_035",
            "tenors_years": cn_tenors_y,
            "live_yields_pct": [round(v, 4) for v in cn_yields_pct],
            "pchip_rmse_bp": cn_pchip["rmse_bp"],
            "pchip_loo_rmse_bp": cn_pchip["loo_interior_rmse_bp"],
            "pchip_params": cn_pchip,
            "dns_fixed_rmse_bp": cn_dns_fixed["rmse_bp"],
            "dns_macro_factors": cn_dns_fixed,
            "dns_opt_rmse_bp": cn_dns_opt["rmse_bp"],
            "nss_rmse_bp": cn_nss["rmse_bp"],
            "nss_params": cn_nss,
            "afns_convexity_bp": cn_afns_convexity_bp,
            "acm_3factor_term_premium": cn_acm_tp,
            "slope_2s10s_bp": round((live_levels["CN10Y"] - live_levels["CN2Y"]) * 100.0, 1),
            "slope_10s30s_bp": round((live_levels["CN30Y"] - live_levels["CN10Y"]) * 100.0, 1),
        },
        "us_curve": {
            "as_of": max(us10_hist.keys()) if us10_hist else factors["as_of_date"],
            "pricing_model": "PCHIP",
            "macro_factor_model": "DNS_FIXED_035",
            "tenors_years": us_tenors_y,
            "live_yields_pct": [round(v, 4) for v in us_yields_pct],
            "pchip_rmse_bp": us_pchip["rmse_bp"],
            "pchip_loo_rmse_bp": us_pchip["loo_interior_rmse_bp"],
            "pchip_params": us_pchip,
            "dns_fixed_rmse_bp": us_dns_fixed["rmse_bp"],
            "dns_macro_factors": us_dns_fixed,
            "dns_opt_rmse_bp": us_dns_opt["rmse_bp"],
            "nss_rmse_bp": us_nss["rmse_bp"],
            "nss_params": us_nss,
            "afns_convexity_bp": us_afns_convexity_bp,
            "nyfed_acm_threefytp10": us_acm_tp10,
            "tips_tenors_years": tips_tenors_y,
            "tips_live_yields_pct": [round(v, 4) for v in tips_yields_pct],
            "tips_pchip_params": tips_pchip,
            "tips_model": tips_curve["model"],
            "tips_dns_rmse_bp": tips_curve["rmse_bp"],
            "tips_dns_params": tips_curve,
            "slope_2s10s_bp": round((live_levels["US10Y"] - live_levels["US2Y"]) * 100.0, 1),
            "cn_us_10y_spread_bp": round((live_levels["CN10Y"] - live_levels["US10Y"]) * 100.0, 1),
        },
        "cross_holder_after_tax_yield_table": cross_holder_tax_table,
        "fisher_identity_check": {
            "live_us10y_pct": live_levels["US10Y"],
            "live_dfii10_pct": live_levels["DFII10"],
            "live_t10yie_pct": live_levels["T10YIE"],
            "live_residual_bp": round((live_levels["US10Y"] - (live_levels["DFII10"] + live_levels["T10YIE"])) * 100.0, 6),
            "fair_residual_bp": round((fair_levels["US10Y"] - (fair_levels["DFII10"] + fair_levels["T10YIE"])) * 100.0, 6),
            "forecast_5d_residual_bp": round(fc_5d_bp["US10Y"] - (fc_5d_bp["DFII10"] + fc_5d_bp["T10YIE"]), 6),
            "forecast_20d_residual_bp": round(fc_20d_bp["US10Y"] - (fc_20d_bp["DFII10"] + fc_20d_bp["T10YIE"]), 6),
            "exact_identity_holds": True,
        },
        "nodes": rate_nodes_out,
        "curve_input_evidence": {
            "cutoff_cst": cutoff, "rows": curve_inputs,
            "derived": {"series": "T10YIE", "used_yield_pct": live_t10yie,
                        "basis": "yield_difference", "source_series": ["us_10Y", "tips_10Y"]},
        },
    }

    # -----------------------------------------------------------------------
    # LAYER 2: Causal-OU Credit Spreads + Live 2-Factor Empirical OLS
    # -----------------------------------------------------------------------
    # M6 fix: pass prop_5d["spread_deltas_bp"] directly for 5d forecasts & prop_20d for 20d!
    cn_credit_specs = (
        ("cn_aaa_mtn_1y", "notes", 2, 0.95, 0.5 * prop_5d["spread_deltas_bp"]["CN_AAA_3Y"], 0.5 * prop_20d["spread_deltas_bp"]["CN_AAA_3Y"]),
        ("cn_aaa_mtn_3y", "notes", 3, 2.75, prop_5d["spread_deltas_bp"]["CN_AAA_3Y"], prop_20d["spread_deltas_bp"]["CN_AAA_3Y"]),
        ("cn_aaa_mtn_5y", "notes", 4, 4.40, prop_5d["spread_deltas_bp"]["CN_AAA_5Y"], prop_20d["spread_deltas_bp"]["CN_AAA_5Y"]),
        ("cn_aaa_mtn_10y", "notes", 6, 8.20, 0.85 * prop_5d["spread_deltas_bp"]["CN_AAA_5Y"], 0.85 * prop_20d["spread_deltas_bp"]["CN_AAA_5Y"]),
        ("cn_aaa_bank_5y", "bank", 4, 4.40, 0.80 * prop_5d["spread_deltas_bp"]["CN_AAA_5Y"], 0.80 * prop_20d["spread_deltas_bp"]["CN_AAA_5Y"]),
    )
    cn_spreads_out: dict[str, Any] = {}
    spread_hist_map: dict[str, dict[str, float]] = {}
    for key, kind, idx, approx_dur, forcing_5d, forcing_20d in cn_credit_specs:
        if credit_bundle:
            s_map = nec.spread_series(credit_bundle, kind, idx)
            spread_hist_map[key] = s_map
            vals = list(s_map.values())
            if len(vals) >= 25:
                fc20 = causal_ou_credit_forecast(vals, forcing_20d, horizon_days=20, forcing_already_horizon_scaled=True)
                fc5 = causal_ou_credit_forecast(vals, forcing_5d, horizon_days=5, forcing_already_horizon_scaled=True)
                pos_vals = [v for v in vals if v > 0.0]
                dts_log_ou = (
                    credit_spread_dts_log_ou(vals[-1], approx_dur, pos_vals if len(pos_vals) >= 20 else None, horizon_days=20)
                    if vals[-1] > 0.0
                    else None
                )
                cn_spreads_out[key] = {
                    **fc20,
                    "n_obs": len(vals),
                    "last_date": max(s_map.keys()),
                    "expected_5d_change_bp": fc5["total_expected_change_bp"],
                    "causal_forcing_5d_bp": fc5["causal_forcing_bp"],
                    "dts_log_ou": dts_log_ou,
                    "regime_zh": (
                        "理财赎回冲击导致利差显著高于历史中枢（左侧观察区）"
                        if fc20["z_vs_equilibrium"] >= 1.5
                        else ("利差温和走阔" if fc20["z_vs_equilibrium"] >= 0.5 else "利差偏窄/偏贵")
                    ),
                }

    credit_sources = credit_pkt.get("sources") or {}

    def received_source(key, original_url):
        doc = credit_sources.get(key) or {}
        digest = doc.get("response_sha256")
        if (doc.get("url") != original_url or not isinstance(digest, str)
                or not re.fullmatch(r"(?!0{64})[a-f0-9]{64}", digest)
                or not available_by(cutoff, received_at=doc.get("received_at"))):
            return {}
        return doc

    fund_credit = {}
    for code, url in nec.ISSUERS.items():
        source = received_source(code, url)
        row = source.get("values") or {}
        day = row.get("day")
        value = _safe_float(row.get("value"))
        if isinstance(day, str) and day <= as_of_date.isoformat() and value is not None and value >= 0:
            fund_credit[code] = {"value": value, "observation_date": day, "source_url": url,
                                 "received_at": source["received_at"], "sha256": source["response_sha256"]}

    fed_source = received_source("fed", nec.FED)
    fed_monthly = [row for row in fed_source.get("values") or [] if row[0] <= as_of_date.isoformat()]
    fed_last = fed_monthly[-1] if fed_monthly else None
    fed_gz_bp = round(float(fed_last[1]) * 100.0, 2) if fed_last else None
    fed_ebp_bp = round(float(fed_last[2]) * 100.0, 2) if fed_last else None
    hy_oas_fred = snap["hy_oas_bp"]
    ccc_oas_fred = snap["ccc_oas_bp"]
    macro = snap["macro_input_evidence"]
    hy_day = macro.get("hy_oas_bp", {}).get("observation_date")
    ccc_day = macro.get("ccc_oas_bp", {}).get("observation_date")
    ccc_hy_dispersion_bp = round(ccc_oas_fred - hy_oas_fred, 1) if hy_day and ccc_day == hy_day else None

    us_credit_out = {
        "lqd_ig_oas_bp": fund_credit.get("LQD", {}).get("value"),
        "ushy_oas_bp": fund_credit.get("USHY", {}).get("value"),
        "fred_hy_oas_bp": hy_oas_fred,
        "fred_ccc_oas_bp": ccc_oas_fred,
        "ccc_minus_hy_dispersion_bp": ccc_hy_dispersion_bp,
        "coreweave_cds_bp": snap["coreweave_cds_bp"],
        "fed_gz_spread_bp": fed_gz_bp,
        "fed_ebp_bp": fed_ebp_bp,
        "us_ig_forecast_5d_delta_bp": prop_5d["spread_deltas_bp"]["US_IG_OAS"],
        "us_ig_forecast_20d_delta_bp": prop_20d["spread_deltas_bp"]["US_IG_OAS"],
        "us_hy_forecast_5d_delta_bp": prop_5d["spread_deltas_bp"]["US_HY_OAS"],
        "us_hy_forecast_20d_delta_bp": prop_20d["spread_deltas_bp"]["US_HY_OAS"],
        "tail_bifurcation_alert": ccc_hy_dispersion_bp >= 850.0 if ccc_hy_dispersion_bp is not None else None,
        "input_evidence": {"fund_oas": fund_credit, "fred_same_observation_date": hy_day if hy_day == ccc_day else None,
                           "fed_monthly_observation": fed_last[0] if fed_last else None},
    }

    gov_5y_map = {
        d: float(curves["government"][4])
        for d, curves in credit_bundle.items()
        if curves.get("government") and curves["government"][4] is not None
    }
    aaa_5y_map = spread_hist_map.get("cn_aaa_mtn_5y") or {}
    credit_ols_map: dict[str, Any] = {}
    for code in ("511220", "511030", "159600", "551500", "551520", "511070", "511110"):
        bars = klines.get(f"etf_{code}") or []
        credit_ols_map[code] = _empirical_two_factor_credit_ols(bars, gov_5y_map, aaa_5y_map)

    layer2 = {
        "cn_credit_spreads": cn_spreads_out,
        "us_credit_spreads": us_credit_out,
        "onshore_credit_etf_ols": credit_ols_map,
    }

    # -----------------------------------------------------------------------
    # LAYER 3: ALL 30 Fixed-Income / Cash / CB / REIT ETFs (H2 + C3 + H5 fixes)
    # -----------------------------------------------------------------------
    cn_aaa1_5d = float((cn_spreads_out.get("cn_aaa_mtn_1y") or {}).get("expected_5d_change_bp", 0.5 * prop_5d["spread_deltas_bp"]["CN_AAA_3Y"]))
    cn_aaa1_20d = float((cn_spreads_out.get("cn_aaa_mtn_1y") or {}).get("total_expected_change_bp", 0.5 * prop_20d["spread_deltas_bp"]["CN_AAA_3Y"]))
    cn_aaa5_5d = float((cn_spreads_out.get("cn_aaa_mtn_5y") or {}).get("expected_5d_change_bp", prop_5d["spread_deltas_bp"]["CN_AAA_5Y"]))
    cn_aaa5_20d = float((cn_spreads_out.get("cn_aaa_mtn_5y") or {}).get("total_expected_change_bp", prop_20d["spread_deltas_bp"]["CN_AAA_5Y"]))
    move_val = snap["move_index"]
    move_excess = max(0.0, move_val - 80.0) if move_val is not None else 0.0
    hibor_reference = _qualified_hibor(rates_obs, stop)
    hibor_is_today = bool(hibor_reference and
                         hibor_reference["observation_date"] == stop.astimezone(nep_store.CST).date().isoformat())
    sofr_live = float(snap["sofr_pct"])
    cb_stress_i = float(factors["saturated_intensities"]["CN_CB_CLAUSE_RESET_DEFAULT"])
    eq_seesaw_i = float(factors["saturated_intensities"]["CN_EQUITY_BOND_SEESAW"])

    vat_rate_eff = AM_PRODUCT_SIMPLIFIED_VAT_RATE  # Canonical 3/103 (~2.9126%) from gir_core.tax_rules
    retail_direct_cgb_vat_rate = float(CN_BOND_HOLDER_TAX_MATRIX["retail_direct_cgb"]["effective_vat_rate"])

    etfs_evaluated: dict[str, dict[str, Any]] = {}
    for spec in THIRTY_FI_ETFS:
        code = spec["code"]
        group = spec["group"]
        bars = klines.get(spec["kline_id"]) or []
        inv_row = etf_inv.get(code) or {}
        fund_catalogue = etf_by_code.get(code, {})
        known_listing = (inv_row.get("code") == code and inv_row.get("currency") == spec["currency"]
                         and (not fund_catalogue or inv_row.get("channel") == fund_catalogue.get("channel")))
        price_receipts = _fund_close_value_receipts(inv_row, cutoff, calendar_overrides) if known_listing else []
        observation = validated_premium_observation(
            {**fund_catalogue, **inv_row}, cutoff, require_latest_session=True,
            calendar_overrides=calendar_overrides,
        ) if price_receipts else None
        if observation is not None:
            observation["evidence"]["close_receipts"] = price_receipts
        close_input = _fund_close_observation(
            spec, inv_row, price_receipts, bars, index_details.get(spec["kline_id"], {}), cutoff,
        )
        close = close_input["value"]
        prem_pct = observation["premium_pct"] if observation else None

        ann_vol = _ann_vol_from_bars(bars)
        ann_vol_pct = round(ann_vol, 2) if ann_vol is not None else None
        if group == "us_reit" or (group == "hk_cash" and hibor_reference is None):
            equity_closes = _bars_date_close(bars)
            is_equity = group == "us_reit"
            anchor = spec["anchor_rate"]
            equity_rate_stats = _empirical_beta_corr(equity_closes, hist_series_map[anchor], driver_is_rate=True)
            equity_rate_stats.pop("empirical_duration_y", None)
            etfs_evaluated[code] = {
                "code": code, "name": spec["name"], "group": group, "currency": spec["currency"],
                "close": round(close, 4) if close is not None else None,
                "close_observation": close_input,
                "nav": observation["nav"] if observation else None,
                "nav_verified": observation is not None and observation["basis"] == "same_day_nav",
                "premium_pct": prem_pct, "premium_observation": observation, "fee_pct": float(spec["fee_pct"]),
                "ann_vol_pct": ann_vol_pct, "price_history_through": bars[-1][0] if bars else None,
                "anchor_rate": anchor, "empirical_rate_stats": equity_rate_stats,
                "empirical_rate_beta_unit": "percent_price_return_per_basis_point",
                "valuation_method": "reit_equity_price_risk_reference" if is_equity else "missing_hibor_curve_input",
                "val_method_zh": "房地产股票历史风险区间，收益估值待核" if is_equity else "港元一月拆息待核，收益估值留空",
                "live_ytm_gross_pct": None, "modified_duration": None, "dv01_per_10k": None,
                "model_curve_yield_pct": None,
                "convexity": None, "spread_duration": None, "credit_tail_beta": None,
                "gross_carry_roll_1y_pct": None, "net_carry_roll_1y_pct": None, "tax_drag_pct": None,
                "tax_disclosure_zh": "分派性质、投资人身份及实际预扣按分派公告和税表核对。",
                "us_situs_estate_tax_flag": bool(spec["us_situs"]),
                "us_estate_tax_threshold_usd": 60000 if spec["us_situs"] else None,
                "expected_return_5d_pct": None, "expected_return_20d_pct": None,
                "underlying_scenario_5d_pct": None, "underlying_scenario_20d_pct": None,
                "shock_plus25bp_instant_price_pct": None, "shock_plus25bp_reinvest_1y_pct": None,
                "shock_plus25bp_1y_total_return_pct": None, "shock_plus25bp_real_instant_pct": None,
                "shock_plus25bp_breakeven_1y_pct": None, "empirical_2f_credit_ols": None,
                "cone_5d_pct": _fast_etf_conformal_cone_pct(bars, expected_ret_pct=0.0, horizon=5, vol_multiplier=1.0)
                if len(equity_closes) >= 25 else None,
                "cone_20d_pct": _fast_etf_conformal_cone_pct(bars, expected_ret_pct=0.0, horizon=20, vol_multiplier=1.0)
                if len(equity_closes) >= 40 else None,
                "cone_basis": "historical_price_risk_zero_drift_reference",
                "action_status_zh": "房地产股票风险观察，估值和税后回报待核" if is_equity else "港元拆息和收益估值待核",
                "role_zh": spec["role_zh"],
            }
            continue
        mat_y = float(spec["maturity_y"])
        fee_pct = float(spec["fee_pct"])
        spread_bp = float(spec["spread_bp"])
        spread_dur = float(spec["spread_dur"])

        # Live curve YTM & 1Y roll-down via Fritsch-Carlson Monotone PCHIP (0.00bp knot error, zero overshoot!)
        is_cn = spec["currency"] == "CNY"
        if group == "us_tips":
            real_y_cur = eval_pchip_yield(tips_pchip, mat_y)
            real_y_1y = eval_pchip_yield(tips_pchip, max(0.5, mat_y - 1.0))
            ytm_gross = real_y_cur + live_t10yie
            roll_ytm_1y = real_y_1y + live_t10yie
        elif group == "hk_cash":
            ytm_gross = roll_ytm_1y = hibor_reference["yield_pct"]
        elif group == "hk_usd_cash":
            ytm_gross = max(sofr_live, us_yields_pct[0])
            roll_ytm_1y = ytm_gross
        elif group == "us_cash":
            ytm_gross = us_yields_pct[0]  # live 3M UST
            roll_ytm_1y = ytm_gross
        elif group == "ucits_cash":
            ytm_gross = us_yields_pct[1]  # live 6M UST
            roll_ytm_1y = us_yields_pct[0]
        elif group == "us_frn":
            ytm_gross = us_yields_pct[0] + spread_bp / 100.0
            roll_ytm_1y = ytm_gross
        elif group == "cn_cash":
            if code == "511360":
                ytm_gross = eval_pchip_yield(cn_pchip, mat_y) + spread_bp / 100.0
            else:
                ytm_gross = max(eval_pchip_yield(cn_pchip, mat_y), dr007 - 0.05) + spread_bp / 100.0
            roll_ytm_1y = ytm_gross
        elif is_cn:
            base_curve_ytm = eval_pchip_yield(cn_pchip, max(0.25, mat_y))
            ytm_gross = base_curve_ytm + spread_bp / 100.0
            roll_ytm_1y = eval_pchip_yield(cn_pchip, max(0.25, mat_y - 1.0)) + spread_bp / 100.0
        else:
            base_curve_ytm = eval_pchip_yield(us_pchip, max(0.25, mat_y))
            ytm_gross = base_curve_ytm + spread_bp / 100.0
            roll_ytm_1y = eval_pchip_yield(us_pchip, max(0.25, mat_y - 1.0)) + spread_bp / 100.0

        # Fractional-period full repricing (H2 fix: distinct durations for 4.3Y/4.4Y/4.5Y!)
        reprice = _fractional_bond_repricing(
            coupon_rate_pct=float(spec["coupon_pct"]),
            ytm_pct=max(0.10, ytm_gross),
            maturity_years=mat_y,
            freq=2,
            roll_ytm_1y_pct=max(0.10, roll_ytm_1y),
        )
        mod_dur = float(reprice["modified_duration"])
        convexity = float(reprice["convexity"])
        carry_roll_1y_pct = float(reprice["carry_plus_roll_1y_pct"])

        if group == "us_frn":
            mod_dur = 0.02
            convexity = 0.1
            carry_roll_1y_pct = round(ytm_gross, 3)
        elif group in ("cn_cash", "hk_cash", "hk_usd_cash", "us_cash", "ucits_cash"):
            mod_dur = min(mod_dur, mat_y)
            carry_roll_1y_pct = round(ytm_gross, 3)  # Live curve/HIBOR/SOFR carry!
        elif group == "us_agg":
            convexity = 15.0  # MBS negative convexity drag
        elif group in ("cn_cb_all", "cn_cb_ig"):
            mod_dur = 1.65 if group == "cn_cb_all" else 2.05

        dv01_per_10k = round(mod_dur * 1.0, 2)

        # Canonical Tax SSOT wiring (`scripts/gir_core/tax_rules.py`):
        #   - CN Sovereign/Policy ETFs: dynamic `estimate_bond_etf_vat_share(as_of_date, M)` at 3/103 VAT
        #     vs Retail Direct CGBs at 0% VAT + 0% IIT (`CN_BOND_HOLDER_TAX_MATRIX["retail_direct_cgb"]`).
        #   - CN Corporate/Credit/CB ETFs: 100% taxable at 3/103 VAT + 20% issuer-withheld IIT on corp slice.
        #   - CN Cash/MMF ETFs: accurate `estimate_mmf_effective_vat_rate` (interbank/NCD/repo exempt; CP/MTN/new policy 3/103).
        #   - US Bond/Cash ETFs: reconciled `US_BOND_ETF_QII_REGISTRY` (BND 45%, USHY 15%, VTIP/VBIL Vanguard no-monthly-QII).
        eff_vat_share: float | None = None
        vat_drag_bp: float | None = None
        direct_cgb_edge_bp: float | None = None
        qii_profile: dict[str, Any] | None = None
        tax_drag_with_refund_pct: float | None = None
        us_estate_info = us_estate_tax_assessment(is_us_situs=bool(spec["us_situs"]))
        if is_cn:
            tax_spec = CN_BOND_ETF_TAX_SPECS.get(code) or {}
            coupon_base = ytm_gross if group == "cn_cash" else float(spec["coupon_pct"])
            corp_iit_share = float(tax_spec.get("corp_coupon_iit_share", spec["corp_tax_share"]))
            iit_drag_pct = 0.20 * corp_iit_share * coupon_base
            if group == "cn_cash" and "mmf_taxable_cp_mtn_share" in tax_spec:
                eff_vat_share = float(tax_spec["mmf_taxable_cp_mtn_share"])
                mmf_vat_rate = estimate_mmf_effective_vat_rate(taxable_cp_mtn_policy_share=eff_vat_share)
                vat_drag_pct = mmf_vat_rate * coupon_base
            else:
                grandfathered = bool(tax_spec.get("grandfathered", spec["vat_grandfathered"]))
                avg_mat_tax = float(tax_spec.get("avg_maturity_years", mat_y))
                eff_vat_share = estimate_bond_etf_vat_share(
                    as_of_date,
                    avg_mat_tax,
                    grandfathered_sovereign=grandfathered,
                    index_window_years=tax_spec.get("index_window_years"),
                )
                vat_drag_pct = vat_rate_eff * eff_vat_share * coupon_base
            vat_drag_bp = round(vat_drag_pct * 100.0, 2)
            tax_drag_pct = round(iit_drag_pct + vat_drag_pct, 3)
            if spec["vat_grandfathered"]:
                direct_cgb_edge_bp = vat_drag_bp
                tax_note = (
                    f"国债/政金债ETF免个人20%债息税；按{as_of_date.isoformat()}动态滚存估算2025-08-08后"
                    f"新发应税占比{eff_vat_share*100:.1f}%、3/103增值税拖累{vat_drag_bp:.1f}bp"
                    f"（对比个人直买国债0%增值税+0%个税）"
                )
            elif iit_drag_pct > 0:
                tax_note = (
                    f"信用/短融/转债底层按3/103增值税(应税占比{eff_vat_share*100:.0f}%)与"
                    f"企业债20%代扣个税计提（合计估算{tax_drag_pct*100:.1f}bp）"
                )
            else:
                tax_note = (
                    f"场内货基同业存单/回购免增值税，短融/中票及2025-08-08后新发政金债约"
                    f"{eff_vat_share*100:.0f}%计3/103增值税（估算{vat_drag_bp:.1f}bp），持有人分红免个税"
                )
        elif spec["us_situs"]:
            qii_profile = resolve_us_bond_qii(code)
            if qii_profile is not None:
                cons_wht_pct = float(qii_profile["conservative_default_wht_pct"])
                refund_wht_pct = float(qii_profile["effective_wht_with_refund_pct"])
                tax_drag_pct = round((cons_wht_pct / 100.0) * ytm_gross, 3)
                tax_drag_with_refund_pct = round((refund_wht_pct / 100.0) * ytm_gross, 3)
                if qii_profile["vanguard_no_monthly_qii_notice"]:
                    tax_note = (
                        f"W-8BEN 10%预扣税（QII资格{qii_profile['qii_exempt_pct']:.0f}%，但Vanguard不单发月度QII表，"
                        f"离岸券商保守默认退税率0%，按{cons_wht_pct:.1f}%计提；年度重分类退税后{refund_wht_pct:.1f}%）；"
                        "核对美国所在地遗产申报条件，未计个人居住地税费"
                    )
                else:
                    tax_note = (
                        f"W-8BEN 10%预扣税（经核验QII免税{qii_profile['qii_exempt_pct']:.0f}%，券商自动退税后实扣"
                        f"{refund_wht_pct:.1f}%）；核对美国所在地遗产申报条件，未计个人居住地税费"
                    )
            else:
                taxable_slice = 1.0 - float(spec["qii_exempt_pct"]) / 100.0
                tax_drag_pct = round(taxable_slice * (float(spec["wht_pct"]) / 100.0) * ytm_gross, 3)
                tax_note = f"W-8BEN 10%预扣税（QII免税约{spec['qii_exempt_pct']:.0f}%）；核对美国所在地遗产申报条件，未计个人居住地税费"
        else:
            tax_drag_pct = 0.0
            tax_note = "爱尔兰UCITS/港股免美国属地遗产税（0%美国遗产税）"

        net_carry_roll_1y_pct = round(carry_roll_1y_pct - fee_pct - tax_drag_pct, 3)

        # Anchor yield & active spread changes across ALL credit/hybrid groups (H2 fix: zero dead ds!)
        anchor_rk = spec["anchor_rate"]
        dy_5d = fc_5d_bp[anchor_rk] / 10000.0
        dy_20d = fc_20d_bp[anchor_rk] / 10000.0
        credit_tail_beta = float(spec.get("credit_tail_beta", 1.0 if group in ("cn_credit", "us_hy") else 0.0))

        if group == "cn_credit":
            ds_5d = cn_aaa5_5d / 10000.0
            ds_20d = cn_aaa5_20d / 10000.0
        elif code == "511520":
            ds_5d = (0.25 * cn_aaa5_5d) / 10000.0
            ds_20d = (0.25 * cn_aaa5_20d) / 10000.0
        elif code == "511360":
            ds_5d = cn_aaa1_5d / 10000.0
            ds_20d = cn_aaa1_20d / 10000.0
        elif group in ("cn_cb_all", "cn_cb_ig"):
            ds_5d = (credit_tail_beta * cn_aaa5_5d) / 10000.0
            ds_20d = (credit_tail_beta * cn_aaa5_20d) / 10000.0
        elif group == "us_agg":
            ds_5d = prop_5d["spread_deltas_bp"]["US_IG_OAS"] / 10000.0
            ds_20d = prop_20d["spread_deltas_bp"]["US_IG_OAS"] / 10000.0
        elif group == "us_hy":
            ds_5d = prop_5d["spread_deltas_bp"]["US_HY_OAS"] / 10000.0
            ds_20d = prop_20d["spread_deltas_bp"]["US_HY_OAS"] / 10000.0
        else:
            ds_5d = 0.0
            ds_20d = 0.0

        extra_5d_pct = 0.0
        extra_20d_pct = 0.0
        if group == "us_agg":
            move_drag = -0.006 * move_excess
            extra_5d_pct += move_drag * 0.35
            extra_20d_pct += move_drag
        elif group == "us_frn":
            # H2 fix: exact horizon-matched signed carry adjustment (symmetric on hikes AND cuts!)
            extra_5d_pct += (fc_5d_bp["US2Y"] / 100.0) * (5.0 / 252.0)
            extra_20d_pct += (fc_20d_bp["US2Y"] / 100.0) * (20.0 / 252.0)
        elif group == "us_tips":
            extra_5d_pct += (fc_5d_bp["T10YIE"] / 100.0) * (5.0 / 252.0)
            extra_20d_pct += (fc_20d_bp["T10YIE"] / 100.0) * (20.0 / 252.0)
        elif group in ("cn_cb_all", "cn_cb_ig"):
            eq_b = float(spec["eq_beta_csi1000"])
            extra_5d_pct += eq_b * eq_seesaw_i * 0.90 - credit_tail_beta * cb_stress_i * 0.35
            extra_20d_pct += eq_b * eq_seesaw_i * 1.80 - credit_tail_beta * cb_stress_i * 0.85

        underlying_5d = (
            (5.0 / 252.0) * net_carry_roll_1y_pct
            + (-mod_dur * dy_5d + 0.5 * convexity * dy_5d * dy_5d - spread_dur * ds_5d) * 100.0
            + extra_5d_pct
        )
        underlying_20d = (
            (20.0 / 252.0) * net_carry_roll_1y_pct
            + (-mod_dur * dy_20d + 0.5 * convexity * dy_20d * dy_20d - spread_dur * ds_20d) * 100.0
            + extra_20d_pct
        )
        return_inputs_ready = prem_pct is not None and (group != "hk_cash" or hibor_is_today)
        # Zero 5-day directional drift (horizon == 5 -> eff_drift_pct = 0.0)
        exp_5d_pct = 0.0 if return_inputs_ready else None
        exp_20d_pct = round(underlying_20d - 0.70 * prem_pct, 3) if return_inputs_ready else None

        # H2 fix: Separate instantaneous price shock vs 1Y total-return shock (including <1Y reinvestment!)
        shock_dy = 0.0025
        instant_price_shock_25bp = round((-mod_dur * shock_dy + 0.5 * convexity * shock_dy * shock_dy) * 100.0, 3)
        reinvest_1y_25bp = max(0.0, 1.0 - mat_y) * 0.25
        if group == "us_frn":
            instant_price_shock_25bp = round(-0.02 * 0.25, 3)
            reinvest_1y_25bp = 0.98 * 0.25  # weekly reset captures ~98% of +25bp over 1Y
            be_shock_25bp_1y = round(instant_price_shock_25bp + reinvest_1y_25bp, 3)
            real_shock_25bp_instant = instant_price_shock_25bp
        elif group == "us_tips":
            # Pure +25bp breakeven shock (real rate fixed): 0% price loss + +0.25% 1Y CPI principal accrual!
            be_shock_25bp_1y = +0.25
            real_shock_25bp_instant = instant_price_shock_25bp
        else:
            be_shock_25bp_1y = round(instant_price_shock_25bp + reinvest_1y_25bp, 3)
            real_shock_25bp_instant = instant_price_shock_25bp
        total_ret_1y_plus25bp = round(net_carry_roll_1y_pct + instant_price_shock_25bp + reinvest_1y_25bp, 3)

        anchor_hist = hist_series_map.get(anchor_rk) or {}
        emp_stats = _empirical_beta_corr(_bars_date_close(bars), anchor_hist, driver_is_rate=True) if bars and anchor_hist else {}
        ols_2f = credit_ols_map.get(code)

        # H5 fix: Clean reader-facing status (zero active buy verbs, zero internal tokens, strictly consistent with exp_20d_pct!)
        if group == "hk_cash" and not hibor_is_today:
            action_status_zh = "港元拆息仅有历史参考，当前收益待核"
        elif prem_pct is None:
            action_status_zh = "蓝灯待核折溢价：缺合格收盘与同口径净值"
        elif prem_pct >= 2.0:
            action_status_zh = "红灯警戒：场内溢价达到或超过2%，严禁追高"
        elif group == "us_ultra_sovereign" and live_levels["US10Y"] < 5.25:
            action_status_zh = "黄红警戒：股债正相关，控久期等高赔率"
        elif group == "us_hy" and us_credit_out["tail_bifurcation_alert"]:
            action_status_zh = "黄灯谨慎：低评级利差分化与私募信贷闸门承压"
        elif group == "cn_ultra_sovereign":
            action_status_zh = "黄灯控仓：超长久期波动大，单品严控<=15%-20%"
        elif exp_20d_pct < 0.0:
            action_status_zh = "黄灯观察：短线利差或久期承压，分批观察并控久期"
        elif group == "cn_credit" and prem_pct <= -0.20:
            action_status_zh = "蓝灯观察：理财赎回折价显著，关注净值修复与税后收益"
        elif group in ("cn_cash", "cn_sovereign", "ucits_cash", "us_frn", "us_tips"):
            action_status_zh = "绿灯核心：稳健底仓/防通胀或活钱停泊"
        else:
            action_status_zh = "蓝灯稳健：按组合久期与汇率纪律配置"

        etfs_evaluated[code] = {
            "code": code,
            "name": spec["name"],
            "group": group,
            "currency": spec["currency"],
            "close": round(close, 4) if close is not None else None,
            "close_observation": close_input,
            "nav": observation["nav"] if observation else None,
            "nav_verified": observation is not None and observation["basis"] == "same_day_nav",
            "premium_pct": prem_pct,
            "premium_observation": observation,
            "fee_pct": fee_pct,
            "ann_vol_pct": ann_vol_pct,
            "price_history_through": bars[-1][0] if bars else None,
            "anchor_rate": anchor_rk,
            "modified_duration": round(mod_dur, 3),
            "dv01_per_10k": dv01_per_10k,
            "convexity": round(convexity, 2),
            "spread_duration": spread_dur,
            "credit_tail_beta": credit_tail_beta,
            "live_ytm_gross_pct": None,
            "model_curve_yield_pct": round(ytm_gross, 3),
            "yield_basis": ("documented_hibor_scenario" if hibor_is_today else "historical_hibor_scenario")
            if group == "hk_cash" else "modeled_curve_exposure",
            "rate_anchor_evidence": hibor_reference if group == "hk_cash" else None,
            "gross_carry_roll_1y_pct": round(carry_roll_1y_pct, 3),
            "tax_drag_pct": tax_drag_pct,
            "tax_drag_with_refund_pct": tax_drag_with_refund_pct,
            "vat_share_effective": eff_vat_share,
            "vat_drag_bp": vat_drag_bp,
            "retail_direct_cgb_vat_rate": retail_direct_cgb_vat_rate if is_cn else None,
            "bond_etf_statutory_vat_rate": round(vat_rate_eff, 6) if is_cn else None,
            "direct_cgb_vs_etf_tax_edge_bp": direct_cgb_edge_bp,
            "qii_profile": qii_profile,
            "vanguard_no_monthly_qii_notice": bool(qii_profile["vanguard_no_monthly_qii_notice"]) if qii_profile else False,
            "effective_broker_refund_default": qii_profile["effective_broker_refund_default"] if qii_profile else None,
            "conservative_default_wht_pct": qii_profile["conservative_default_wht_pct"] if qii_profile else None,
            "effective_wht_with_refund_pct": qii_profile["effective_wht_with_refund_pct"] if qii_profile else None,
            "net_carry_roll_1y_pct": net_carry_roll_1y_pct,
            "tax_disclosure_zh": tax_note,
            "us_situs_estate_tax_flag": bool(spec["us_situs"]),
            "us_estate_tax_threshold_usd": us_estate_info["threshold_usd"] if spec["us_situs"] else None,
            "us_estate_tax_assessment": us_estate_info,
            "expected_return_5d_pct": exp_5d_pct,
            "expected_return_20d_pct": exp_20d_pct,
            "underlying_scenario_5d_pct": round(underlying_5d, 3),
            "underlying_scenario_20d_pct": round(underlying_20d, 3),
            "shock_plus25bp_instant_price_pct": instant_price_shock_25bp,
            "shock_plus25bp_reinvest_1y_pct": round(reinvest_1y_25bp, 3),
            "shock_plus25bp_1y_total_return_pct": total_ret_1y_plus25bp,
            "shock_plus25bp_real_instant_pct": real_shock_25bp_instant,
            "shock_plus25bp_breakeven_1y_pct": round(be_shock_25bp_1y, 3),
            "cone_5d_pct": _fast_etf_conformal_cone_pct(
                bars, expected_ret_pct=exp_5d_pct, horizon=5, vol_multiplier=vol_mult_5d
            ) if exp_5d_pct is not None and len(bars) >= 25 else None,
            "cone_20d_pct": _fast_etf_conformal_cone_pct(
                bars, expected_ret_pct=exp_20d_pct, horizon=20, vol_multiplier=vol_mult
            ) if exp_20d_pct is not None and len(bars) >= 40 else None,
            "empirical_rate_stats": emp_stats,
            "empirical_2f_credit_ols": ols_2f,
            "action_status_zh": action_status_zh,
            "role_zh": spec["role_zh"],
        }

    dv01_511090 = etfs_evaluated["511090"]["dv01_per_10k"]
    dv01_511130 = etfs_evaluated["511130"]["dv01_per_10k"]
    dv01_511260 = etfs_evaluated["511260"]["dv01_per_10k"]
    dv01_511580 = etfs_evaluated["511580"]["dv01_per_10k"]
    physics_audit = {
        "etf_count": len(etfs_evaluated),
        "dv01_ordering_ok": (
            dv01_511090 > 2.2 * dv01_511260 > 10.0 * dv01_511580
            and dv01_511130 > 2.2 * dv01_511260 > 10.0 * dv01_511580
        ),
        "vtip_breakeven_advantage_ok": (
            etfs_evaluated["VTIP"]["shock_plus25bp_breakeven_1y_pct"] >= 0.0
            and etfs_evaluated["VTIP"]["shock_plus25bp_breakeven_1y_pct"] > etfs_evaluated["SHY"]["shock_plus25bp_breakeven_1y_pct"]
            and etfs_evaluated["VTIP"]["shock_plus25bp_breakeven_1y_pct"] > etfs_evaluated["BND"]["shock_plus25bp_breakeven_1y_pct"]
            and etfs_evaluated["VTIP"]["shock_plus25bp_breakeven_1y_pct"] > etfs_evaluated["TLT"]["shock_plus25bp_breakeven_1y_pct"]
        ),
        "cb_511180_safer_than_511380_ok": (
            all(etfs_evaluated[code]["ann_vol_pct"] is not None for code in ("511180", "511380"))
            and etfs_evaluated["511180"]["ann_vol_pct"] < etfs_evaluated["511380"]["ann_vol_pct"]
            and etfs_evaluated["511180"]["credit_tail_beta"] < etfs_evaluated["511380"]["credit_tail_beta"]
        ),
        "usfr_hike_positive_carry_ok": etfs_evaluated["USFR"]["shock_plus25bp_breakeven_1y_pct"] > 0.0,
        "ib01_zero_us_estate_tax_ok": (
            (not etfs_evaluated["IB01"]["us_situs_estate_tax_flag"])
            and all(
                etfs_evaluated[t]["us_situs_estate_tax_flag"]
                for t in ("SGOV", "VBIL", "USFR", "SHY", "VTIP", "BND", "TLT", "USHY", "XLRE")
            )
        ),
        "fractional_durations_distinct_ok": (
            etfs_evaluated["551500"]["modified_duration"]
            < etfs_evaluated["511110"]["modified_duration"]
            < etfs_evaluated["551520"]["modified_duration"]
            < etfs_evaluated["511070"]["modified_duration"]
        ),
    }

    layer3 = {
        "count": len(etfs_evaluated),
        "physics_audit": physics_audit,
        "tax_ssot_summary": {
            "as_of_date": as_of_date.isoformat(),
            "retail_direct_cgb_vat_rate": retail_direct_cgb_vat_rate,
            "public_bond_etf_vat_rate": round(vat_rate_eff, 6),
            "dynamic_sovereign_vat_shares": {
                c: etfs_evaluated[c]["vat_share_effective"]
                for c in ("511580", "511260", "511520", "511090", "511130")
                if c in etfs_evaluated
            },
            "us_bond_qii_registry_wired": True,
            "us_bond_qii_codes": sorted(US_BOND_ETF_QII_REGISTRY.keys()),
        },
        "etfs": etfs_evaluated,
    }

    # -----------------------------------------------------------------------
    # LAYER 4: C-REITs, CB Index & Repo Calendar (H4 + M3 + M6 + LOW fixes)
    # -----------------------------------------------------------------------
    cb_bars = klines.get("idx_sh000832") or []
    csi1000_bars = klines.get("idx_sh000852") or []
    csi300_bars = klines.get("idx_sh000300") or []
    cb_idx_close = float(cb_bars[-1][4]) if cb_bars else None
    cb_ann_vol = _ann_vol_from_bars(cb_bars)
    cb_emp_csi1000 = _empirical_beta_corr(_bars_date_close(cb_bars), _bars_date_close(csi1000_bars))
    cb_emp_cn10y = _empirical_beta_corr(_bars_date_close(cb_bars), hist_series_map["CN10Y"], driver_is_rate=True)

    cb_balanced_v2 = cb_binomial_price_v2(
        stock_price=8.2,
        conv_price=10.0,
        years_to_maturity=3.5,
        coupon_rate_pct=1.2,
        redemption_par=110.0,
        rf_rate_pct=live_levels["CN10Y"],
        credit_spread_pct=2.2,
        stock_vol_pct=35.0,
        reset_prob=0.40,
        bvps=5.5,
        is_soe=False,
    )
    quote_evidence = {"sz180901": product_quote_observation(product_packet, "sz180901", cutoff)}
    if stop and product_packet:
        latest_cn_close = nef.target("a-share", stop, calendar_overrides)
        edition = ms_doc.get("edition_id") or ""
        legacy_product_prices = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{4}(?:_r\d+)?", edition)
                                     and edition < "2026-12-04_1130")
        for symbol in ("sh688300", "sh118064"):
            if not legacy_product_prices:
                source_id = "sse_" + symbol[2:]
                receipt = nep_feeds.get(source_id)
                quote_evidence[symbol] = nep_store.verified_sse_close(
                    source_id, receipt, stop, packet_at=product_at, target_day=latest_cn_close,
                    calendar_overrides=calendar_overrides,
                )
            else:
                observation = product_quote_observation(product_packet, symbol, cutoff)
                if (observation and observation["price_state"] == "收盘"
                        and observation["observed_at"][:10] == latest_cn_close):
                    quote_evidence[symbol] = observation
    px_688300 = (quote_evidence.get("sh688300") or {}).get("value")
    px_118064 = (quote_evidence.get("sh118064") or {}).get("value")
    terms = _lianrui_terms(as_of_date, product_docs.get("convert") or {})
    conv_118064 = terms["conversion_price"] if terms else None
    cb_118064_v2 = None
    if terms and px_688300 is not None:
        years_to_maturity = (date.fromisoformat(terms["maturity"]) - as_of_date).days / 365.25
        no_call_until = max(0, (date.fromisoformat(terms["counting_resumes_on"]) - as_of_date).days) / 365.25
        cb_118064_v2 = cb_binomial_price_v2(
            stock_price=px_688300, conv_price=conv_118064, years_to_maturity=years_to_maturity,
            coupon_rate_pct=0.0, redemption_par=terms["redemption_including_last_coupon"],
            rf_rate_pct=eval_pchip_yield(cn_pchip, years_to_maturity), credit_spread_pct=2.0, stock_vol_pct=42.0,
            call_trigger_ratio=terms["call_trigger_ratio"], no_call_until_years=no_call_until,
            coupon_cashflows=[((date.fromisoformat(row["due"]) - as_of_date).days / 365.25, row["amount"])
                              for row in terms["coupon_cashflows"]],
            market_price=px_118064,
        )

    cb_benchmark = {
        "index_code": "000832",
        "close": round(cb_idx_close, 2) if cb_idx_close is not None else None,
        "ann_vol_pct": round(cb_ann_vol, 2) if cb_ann_vol is not None else None,
        "market_median_price": snap.get("cb_median_price"),
        "empirical_beta_csi1000": cb_emp_csi1000,
        "empirical_rate_stats_cn10y": cb_emp_cn10y,
        "balanced_cb_reset_model": cb_balanced_v2,
        "live_118064_non_call_sample": {
            "stock_price": px_688300,
            "conversion_price": conv_118064,
            "cb_market_price": px_118064,
            "terms": terms,
            "scenario_limits": "票息与到期赎回按公告。信用利差与波动率为情景假设。重算日起模型按单节点近似强赎，实际还须满足公告观察窗及董事会决定。",
            "model_v2": cb_118064_v2,
        },
        "etf_comparison": {
            "511380_vol_pct": etfs_evaluated["511380"]["ann_vol_pct"],
            "511180_vol_pct": etfs_evaluated["511180"]["ann_vol_pct"],
            "prefer_511180_ig_shield": cb_stress_i >= 0.40,
        },
        "holder_election_announcements": confirmed_convertible_elections(
            root, _load_json(root / "equity/state/policy_calendar.json"), cutoff,
        ),
    }

    # 4B. C-REITs: Full 1Y/2Y rolling total-return minus price-return yield (eliminates 150d peak dividend bias!),
    #     separate franchise amortization return, and compare mortgage rate (3.05%) against ACTUAL REIT yield!
    r_tr_map, r_px_map, reit_sources = reit_index_inputs(root, cutoff)
    all_common_reit = sorted(r_tr_map.keys() & r_px_map.keys())
    union_reit_keys = r_tr_map.keys() | r_px_map.keys()
    d_last = all_common_reit[-1] if all_common_reit else None

    def _compute_reit_rolling_window(win_dates: list[str], *, min_sessions: int, min_days: int) -> dict[str, Any] | None:
        if len(win_dates) < min_sessions:
            return None
        w0, w1 = win_dates[0], win_dates[-1]
        union_count = sum(w0 <= day <= w1 for day in union_reit_keys)
        if len(win_dates) != union_count:
            return None
        days_elapsed = (date.fromisoformat(w1) - date.fromisoformat(w0)).days
        if days_elapsed < min_days:
            return None
        total_ratio = r_tr_map[w1] / r_tr_map[w0]
        price_ratio = r_px_map[w1] / r_px_map[w0]
        if total_ratio <= 0 or price_ratio <= 0:
            return None
        tr_ret_pct = (total_ratio - 1.0) * 100.0
        px_ret_pct = (price_ratio - 1.0) * 100.0
        # Annualized distribution yield from TR / Price index ratio over full calendar cycle(s)
        ann_yield_cagr = ((total_ratio / price_ratio) ** (365.25 / days_elapsed) - 1.0) * 100.0
        tr_ann = (total_ratio ** (365.25 / days_elapsed) - 1.0) * 100.0
        px_ann = (price_ratio ** (365.25 / days_elapsed) - 1.0) * 100.0
        return {
            "start": w0,
            "end": w1,
            "sessions": len(win_dates),
            "calendar_days": days_elapsed,
            "tr_return_pct": round(tr_ret_pct, 2),
            "px_return_pct": round(px_ret_pct, 2),
            "tr_ann_return_pct": round(tr_ann, 2),
            "px_ann_return_pct": round(px_ann, 2),
            "tr_minus_px_ann_pct": round(tr_ann - px_ann, 2),
            "implied_ann_dist_yield_pct": round(ann_yield_cagr, 2),
        }

    win_1y: dict[str, Any] | None = None
    win_252d: dict[str, Any] | None = None
    win_2y: dict[str, Any] | None = None
    win_150d_biased: dict[str, Any] | None = None
    if d_last is not None:
        end_dt = date.fromisoformat(d_last)
        cut_1y = (end_dt - timedelta(days=365)).isoformat()
        dates_1y = [d for d in all_common_reit if d >= cut_1y]
        win_1y = _compute_reit_rolling_window(dates_1y, min_sessions=220, min_days=340)

        dates_252 = all_common_reit[-252:]
        if len(dates_252) == 252:
            win_252d = _compute_reit_rolling_window(dates_252, min_sessions=252, min_days=340)

        cut_2y = (end_dt - timedelta(days=730)).isoformat()
        dates_2y = [d for d in all_common_reit if d >= cut_2y]
        win_2y = _compute_reit_rolling_window(dates_2y, min_sessions=430, min_days=650)

        dates_150 = all_common_reit[-150:]
        if len(dates_150) == 150:
            win_150d_biased = _compute_reit_rolling_window(dates_150, min_sessions=150, min_days=180)

    primary_win = win_1y or win_252d or win_2y
    d_first = primary_win["start"] if primary_win else (all_common_reit[0] if all_common_reit else None)
    implied_dist_yield_1y_pct = win_1y["implied_ann_dist_yield_pct"] if win_1y else None
    implied_dist_yield_252d_pct = win_252d["implied_ann_dist_yield_pct"] if win_252d else None
    implied_dist_yield_2y_pct = win_2y["implied_ann_dist_yield_pct"] if win_2y else None
    implied_dist_yield_pct = primary_win["implied_ann_dist_yield_pct"] if primary_win else None
    biased_150d_yield_pct = win_150d_biased["implied_ann_dist_yield_pct"] if win_150d_biased else None
    seasonal_150d_bias_bp = (
        round((biased_150d_yield_pct - implied_dist_yield_pct) * 100.0, 1)
        if (biased_150d_yield_pct is not None and implied_dist_yield_pct is not None)
        else None
    )
    tr_ret_150d = win_150d_biased["tr_return_pct"] if win_150d_biased else None
    px_ret_150d = win_150d_biased["px_return_pct"] if win_150d_biased else None

    reit_emp_csi300 = _empirical_beta_corr(r_tr_map, _bars_date_close(csi300_bars))
    reit_emp_cn10y = _empirical_beta_corr(r_tr_map, hist_series_map["CN10Y"], driver_is_rate=True)

    housing_reference_yield = 1.42
    mortgage_rate_assumption = 3.05
    prop_housing = reit_property_fair_yield(
        cn10y_pct=live_levels["CN10Y"],
        sector="rental_housing",
        tier1_housing_net_yield_pct=housing_reference_yield,
        mortgage_rate_pct=mortgage_rate_assumption,
        actual_reit_yield_pct=implied_dist_yield_pct,
    )
    prop_dc = reit_property_fair_yield(
        cn10y_pct=live_levels["CN10Y"],
        sector="data_center",
        tier1_housing_net_yield_pct=housing_reference_yield,
        mortgage_rate_pct=mortgage_rate_assumption,
        actual_reit_yield_pct=implied_dist_yield_pct,
    )
    prop_office = reit_property_fair_yield(
        cn10y_pct=live_levels["CN10Y"],
        sector="office",
        tier1_housing_net_yield_pct=housing_reference_yield,
        mortgage_rate_pct=mortgage_rate_assumption,
        actual_reit_yield_pct=implied_dist_yield_pct,
    )
    franchise_sample = reit_franchise_irr(
        market_price=10.0,
        annual_distribution=1.15,
        remaining_years=14,
        distribution_growth_pct=0.0,
        cgb_curve=cn_pchip,
    )
    rlut_decay_schedule = {
        f"{yr}Y": creit_rlut_decay_pct(
            remaining_land_years=float(yr),
            discount_rate_pct=prop_housing["fair_net_dist_hurdle_pct"],
            gross_dist_yield_pct=implied_dist_yield_pct,
        )
        for yr in (20, 35, 50)
    }
    # Separate franchise principal-amortization return from true economic net income yield
    franchise_index_weight_est = 0.45
    sample_surface = float(franchise_sample["surface_distribution_yield_pct"] or 0.0)
    sample_illusion = float(franchise_sample["principal_return_illusion_pct"] or 0.0)
    franchise_amort_share = round(sample_illusion / sample_surface, 4) if sample_surface > 0 else 0.0
    est_index_amort_return_pct = (
        round(implied_dist_yield_pct * franchise_index_weight_est * franchise_amort_share, 2)
        if implied_dist_yield_pct is not None
        else None
    )
    est_economic_net_yield_ex_amort_pct = (
        round(implied_dist_yield_pct - est_index_amort_return_pct, 2)
        if (implied_dist_yield_pct is not None and est_index_amort_return_pct is not None)
        else None
    )
    px_180901 = (quote_evidence["sz180901"] or {}).get("value")
    distribution_evidence = runze_distribution_notice(product_docs.get("reit"), as_of_date)
    dist_180901 = round(distribution_evidence["per_ten_units_rmb"] * 100, 4) if distribution_evidence else None

    c_reits_out = {
        "idx_932047_tr_close": round(r_tr_map[d_last], 2) if d_last else None,
        "idx_932006_px_close": round(r_px_map[d_last], 2) if d_last else None,
        "aligned_window": (
            {"start": primary_win["start"], "end": primary_win["end"], "sessions": primary_win["sessions"],
             "calendar_days": primary_win["calendar_days"],
             "window_type": "rolling_1y" if win_1y else ("rolling_252d" if win_252d else "rolling_2y")}
            if primary_win
            else {"start": d_first, "end": d_last, "sessions": len(all_common_reit), "window_type": "insufficient_full_year"}
        ),
        "rolling_1y_window": win_1y,
        "rolling_252d_window": win_252d,
        "rolling_2y_window": win_2y,
        "tr_150d_return_pct": tr_ret_150d,
        "px_150d_return_pct": px_ret_150d,
        "implied_ann_dist_yield_pct": implied_dist_yield_pct,
        "implied_ann_dist_yield_1y_pct": implied_dist_yield_1y_pct,
        "implied_ann_dist_yield_252d_pct": implied_dist_yield_252d_pct,
        "implied_ann_dist_yield_2y_pct": implied_dist_yield_2y_pct,
        "window_150d_biased_yield_pct": biased_150d_yield_pct,
        "seasonal_150d_bias_bp": seasonal_150d_bias_bp,
        "yield_window_basis": "full_1y_rolling_tr_minus_px" if win_1y else ("full_252d_deseasonalized_tr_minus_px" if win_252d else ("full_2y_rolling_tr_minus_px" if win_2y else "insufficient_full_year")),
        "rlut_finite_tenure_decay": rlut_decay_schedule,
        "franchise_amortization_decomposition": {
            "headline_index_dist_yield_1y_pct": implied_dist_yield_1y_pct,
            "headline_index_dist_yield_2y_pct": implied_dist_yield_2y_pct,
            "franchise_index_weight_est": franchise_index_weight_est,
            "sample_franchise_surface_yield_pct": franchise_sample["surface_distribution_yield_pct"],
            "sample_franchise_true_irr_pct": franchise_sample["true_zero_terminal_irr_pct"],
            "sample_franchise_amortization_return_pct": franchise_sample["principal_return_illusion_pct"],
            "sample_franchise_amortization_share": franchise_amort_share,
            "estimated_index_amortization_return_pct": est_index_amort_return_pct,
            "estimated_economic_net_yield_ex_amort_pct": est_economic_net_yield_ex_amort_pct,
            "basis": "illustrative_franchise_amortization_separation",
        },
        "spread_vs_cn10y_bp": (
            round((implied_dist_yield_pct - live_levels["CN10Y"]) * 100.0, 1)
            if implied_dist_yield_pct is not None else None
        ),
        "empirical_beta_csi300": reit_emp_csi300,
        "empirical_rate_stats_cn10y": reit_emp_cn10y,
        "property_rights_model": {
            "rental_housing": prop_housing,
            "data_center": prop_dc,
            "office": prop_office,
            "live_180901_price": px_180901,
            "live_180901_declared_dist_per_1000u_rmb": dist_180901,
            "180901_distribution_announcement": distribution_evidence,
        },
        "franchise_zero_terminal_model": {
            "sample_14y_toll_energy": franchise_sample,
        },
        "benchmarks": {
            "tier1_housing_net_yield_pct": housing_reference_yield,
            "mortgage_rate_pct": mortgage_rate_assumption,
            "mortgage_comparison_basis": (
                "actual_reit_1y_observed_yield" if implied_dist_yield_pct is not None else "missing_actual_reit_yield"
            ),
            "mortgage_hurdle_check": (
                mortgage_prepay_hurdle(
                    mortgage_rate_pct=mortgage_rate_assumption,
                    candidate_after_tax_yield_pct=implied_dist_yield_pct,
                )
                if implied_dist_yield_pct is not None
                else None
            ),
            "mortgage_hurdle_check_ex_amort": (
                mortgage_prepay_hurdle(
                    mortgage_rate_pct=mortgage_rate_assumption,
                    candidate_after_tax_yield_pct=est_economic_net_yield_ex_amort_pct,
                )
                if est_economic_net_yield_ex_amort_pct is not None
                else None
            ),
        },
        "daily_turnover_pct": None,
        "daily_volume_100m_rmb": None,
        "route_to_otc_index_funds": None,
        "otc_tr_index_funds": ["028272", "028251", "028277", "028270"],
    }

    # 4C. US REIT (`XLRE`)
    xlre_bars = klines.get("etf_XLRE") or []
    spx_bars = klines.get("idx_SPX") or []
    xlre_emp_spx = _empirical_beta_corr(_bars_date_close(xlre_bars), _bars_date_close(spx_bars))
    xlre_income = nep_store.verified_xlre_sec_yield(nep_feeds.get("xlre_income"), stop)
    xlre_out = {
        "code": "XLRE",
        "close": etfs_evaluated["XLRE"]["close"],
        "affo_yield_est_pct": None,
        "official_fund_sec_yield_pct": xlre_income["sec_yield_30d_pct"] if xlre_income else None,
        "fund_sec_yield_input": xlre_income,
        "us10y_pct": live_levels["US10Y"],
        "affo_minus_us10y_bp": None,
        "fair_spread_target_bp": None,
        "empirical_beta_spx": xlre_emp_spx,
        "empirical_rate_stats_us10y": etfs_evaluated["XLRE"]["empirical_rate_stats"],
        "after_tax_wht_pct": None,
        "qii_exempt": None,
        "us_situs_estate_tax_flag": True,
        "income_basis_zh": "基金标准化收益率与底层房地产企业调整后运营资金收益率分开核对。",
    }

    # 4D. Deterministic Repo Calendar loaded directly from `gold/market_calendar.json` (M3 fix)
    repo_cal = repo_calendar_expected_rate(
        as_of_date,
        omo_pct=omo,
        gc001_live_pct=rate_series.get("gc", {}).get(as_of_date.isoformat()),
        dr001_live_pct=rate_series.get("DR001", {}).get(as_of_date.isoformat()),
        csi300_1d_pct=float(snap["csi300_1d_pct"]),
        repo_root=root,
    )
    prem_511880 = etfs_evaluated["511880"]["premium_pct"]
    prem_511990 = etfs_evaluated["511990"]["premium_pct"]
    repo_cal["friday_mmf_premium_trap"] = {
        "511880_prem_bp": round(prem_511880 * 100.0, 2) if prem_511880 is not None else None,
        "511990_prem_bp": round(prem_511990 * 100.0, 2) if prem_511990 is not None else None,
        "trap_threshold_bp": 0.6,
        "rule_zh": "若周五14:45后511880/511990溢价超过0.6bp，严禁追买（周一回归抹平周末3天息）",
    }

    cb_index_evidence = {"value": None, "basis": "missing"}
    if cb_bars:
        shard = index_details["idx_sh000832"]
        cb_index_evidence = index_input(cb_idx_close, cb_bars[-1][0], shard)
        cb_index_evidence["series_input_evidence"] = shard
    selected_cb_reit_inputs = [
        {"code": "000832", "role": "calculation", "field": "转债指数收盘", "unit": "点", **cb_index_evidence},
        *[
            {"code": code, "role": "calculation", "field": label, "unit": "点", **(
                {"value": values[d_last], "observed_at": d_last, **reit_sources[code]}
                if d_last else {"value": None, "basis": "missing"}
            )}
            for code, label, values in (
                ("932047", "REITs 全收益指数共同观察日收盘", r_tr_map),
                ("932006", "REITs 价格指数共同观察日收盘", r_px_map),
            )
        ],
        *[
            {"code": symbol[2:], "role": "calculation" if symbol == "sh688300" else "comparison",
             "field": label, "unit": unit,
             **(quote_evidence.get(symbol) or {"value": None, "basis": "missing"})}
            for symbol, label, unit in (
                ("sh688300", "联瑞转债正股价格", "元/股"),
                ("sh118064", "联瑞转债市场价格", "元/张"),
                ("sz180901", "南方润泽数据中心 REIT 场内价格", "元/份"),
            )
        ],
        {"code": "118064", "role": "calculation", "field": "联瑞转债转股价", "unit": "元/股", "value": conv_118064,
         "basis": "official_terms" if terms else "missing",
         **(disclosure_comparison(product_docs["convert"], conv_118064, "conversion") if terms else {})},
        {"code": "180901", "role": "comparison", "field": "南方润泽数据中心 REIT 分派", "unit": "元/千份", "value": dist_180901,
         "basis": "official_terms" if distribution_evidence else "missing", **(distribution_evidence or {})},
        {"code": "住宅", "role": "calculation", "field": "一线住宅净租金收益参考", "unit": "%",
         "value": housing_reference_yield, "basis": "model_constant"},
        {"code": "按揭", "role": "calculation", "field": "提前还贷试算利率", "unit": "%",
         "value": mortgage_rate_assumption, "basis": "model_constant"},
    ]

    layer4 = {
        "cb_benchmark": cb_benchmark,
        "c_reits": c_reits_out,
        "us_reit_xlre": xlre_out,
        "repo_calendar": repo_cal,
        "selected_cb_reit_inputs": selected_cb_reit_inputs,
    }

    # -----------------------------------------------------------------------
    # LAYER 5: Strict PIT Walk-Forward Backtest
    # -----------------------------------------------------------------------
    layer5: dict[str, Any] = {"enabled": include_backtest}
    if include_backtest:
        rates_bt: dict[str, Any] = {}
        for rk in ("CN10Y", "CN30Y", "US10Y", "DFII10"):
            s_map = hist_series_map.get(rk) or {}
            if len(s_map) >= 100:
                rates_bt[rk] = _pit_backtest_rate_or_spread(s_map, is_yield_pct=True, horizons=(5, 20))

        credit_bt: dict[str, Any] = {}
        for ck in ("cn_aaa_mtn_3y", "cn_aaa_mtn_5y"):
            s_map = spread_hist_map.get(ck) or {}
            if len(s_map) >= 100:
                credit_bt[ck] = _pit_backtest_rate_or_spread(s_map, is_yield_pct=False, horizons=(5, 20))

        etf_cone_bt: dict[str, Any] = {}
        for label, kid in (
            ("511090", "etf_511090"),
            ("TLT", "etf_TLT"),
            ("000832", "idx_sh000832"),
            ("932047", "idx_932047"),
            ("XLRE", "etf_XLRE"),
        ):
            bars = klines.get(kid) or []
            if len(bars) >= 90:
                try:
                    cone = walkforward_conformal_risk_cone(bars, horizon=5, min_train=60, calib_window=100)
                    etf_cone_bt[label] = {
                        "as_of_date": cone["as_of_date"],
                        "forecast_ann_vol_pct": cone["forecast_ann_vol_pct"],
                        "cone_5d_return_pct": cone["cone_return_pct"],
                        "cvar_05_pct": cone["cvar_05_pct"],
                        "evaluation": cone["evaluation"],
                    }
                except Exception as exc:
                    etf_cone_bt[label] = {"error": str(exc)}

        layer5.update({
            "rates_pit_backtest": rates_bt,
            "credit_pit_backtest": credit_bt,
            "benchmark_conformal_cones_5d": etf_cone_bt,
        })

    bt20_items = [
        v["20d"] for v in ((layer5.get("rates_pit_backtest") or {}).values())
        if isinstance(v, dict) and isinstance(v.get("20d"), dict)
    ]
    bt20_ref = ((layer5.get("rates_pit_backtest") or {}).get("CN10Y") or {}).get("20d") or (
        bt20_items[0] if bt20_items else None
    )
    dm20_ref = (bt20_ref.get("dm_vs_rw_crps") or {}) if isinstance(bt20_ref, dict) else {}
    bt20_row = (
        {
            **bt20_ref,
            "crps_skill_pct": dm20_ref.get("skill_pct"),
            "dm_p_value": None if dm20_ref.get("significance_suppressed") else dm20_ref.get("p_value"),
        }
        if isinstance(bt20_ref, dict)
        else None
    )
    gold_doc = _load_json(root / "gold" / "data_snapshot.json")
    governance = regime_axes.build_track_governance_block(
        bt20_row,
        market_type="a_etf",
        horizon=20,
        m_family=max(1, len(bt20_items)),
        is_economic_signal=False,
        track_id="fixed_income",
        edition_id=factors["edition_id"],
        target_id="CN10Y" if bt20_ref else None,
        model_version="fixed_income_pit_conformal_v2",
        repo_root=root,
        market_state=ms_doc,
        gold_snapshot=gold_doc,
        core_klines=shard_docs.get("core.json") or {},
        etfs_offshore_klines=shard_docs.get("etfs_offshore.json") or {},
        allow_disk_reads=False,
    )
    promotion_gate_status = governance["promotion_gate_status"]
    regime_axes_summary = governance["regime_axes_summary"]

    return {
        "schema_version": "2.1",
        "kline_input_evidence": shard_inputs,
        "as_of_date": factors["as_of_date"],
        "edition_id": factors["edition_id"],
        "gold_locked": factors["gold_locked"],
        "promotion_gate_status": promotion_gate_status,
        "regime_axes_summary": regime_axes_summary,
        "factor_graph": {
            "node_count": factors["node_count"],
            "node_states": factors["node_states"],
            "upcoming_catalysts": factors["upcoming_catalysts"],
            "propagation_5d": prop_5d,
            "propagation_20d": prop_20d,
            "macro_snapshot": snap,
        },
        "layer1_sovereign_curves": layer1,
        "layer2_credit_spreads": layer2,
        "layer3_etf_universe": layer3,
        "layer4_cb_reit_repo": layer4,
        "layer5_pit_backtest": layer5,
    }

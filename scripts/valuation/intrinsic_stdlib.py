"""Absolute Intrinsic Valuation & Diagnostics Engine (100% Pure Python Stdlib).

Zero third-party dependencies; zero-fabrication policy (returns `status="insufficient_inputs"`
when required core inputs are missing rather than fabricating numbers).

Implemented models:
  1. `compute_reverse_dcf`            — 64-step bisection implied 10Y FCF CAGR + ±100bp WACC sensitivity
  2. `compute_clean_surplus_rim`      — Multi-stage Clean Surplus Residual Income for banks/insurers
                                        (enforces `ke - terminal_g >= 50bp` circuit breaker)
  3. `compute_greenwald_epv`          — Bruce Greenwald Earnings Power Value, Moat Ratio & PVGO bubble share
  4. `compute_dcf_sensitivity_matrix` — 3x3 / 5x5 WACC × terminal-growth matrix centered on self WACC
  5. `run_monte_carlo_dcf`            — Fixed-seed Monte Carlo DCF with mandatory `wacc <= g + 50bp` resampling
  6. `evaluate_intrinsic_diagnostics` — Paradigm-aware unified router (Financial -> RIM, Non-Financial -> Reverse DCF + EPV)
"""

from __future__ import annotations

from collections.abc import Mapping
import math
import random
from typing import Any


MIN_TERMINAL_SPREAD: float = 0.005  # 50 bp mandatory safety cushion (ke/wacc - terminal_g >= 0.005)
REVERSE_DCF_BISECTION_STEPS: int = 64
REVERSE_DCF_GROWTH_BOUNDS: tuple[float, float] = (-0.50, 1.50)

DEFAULT_WACC_DEC_BY_MARKET: dict[str, float] = {
    "a-share": 0.075,
    "hk-stock": 0.085,
    "us-stock": 0.090,
}

BANK_RF_FLOOR_DEC: float = 0.022
DEFAULT_BANK_ERP_DEC: float = 0.055
DEFAULT_EQUITY_ERP_DEC: float = 0.050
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


def _is_valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _first_finite(record: Mapping[str, Any], *keys: str) -> float | None:
    """Return the first present finite numeric value across `keys` (preserving valid 0.0)."""
    for key in keys:
        val = _to_finite(record.get(key))
        if val is not None:
            return val
    return None


def _first_rate_decimal(record: Mapping[str, Any], *keys: str, pct_threshold: float = 0.35) -> float | None:
    """Return the first present finite normalized rate across `keys` (preserving valid 0.0)."""
    for key in keys:
        val = _normalize_rate_decimal(record.get(key), pct_threshold=pct_threshold)
        if val is not None:
            return val
    return None


def _normalize_rate_decimal(val: Any, *, pct_threshold: float = 0.35) -> float | None:
    """Normalize a rate that may be passed as decimal (0.045) or percentage (4.5)."""
    num = _to_finite(val)
    if num is None:
        return None
    if abs(num) > pct_threshold:
        return num / 100.0
    return num


def _dcf_present_value(
    fcf_per_share: float,
    growth: float,
    wacc: float,
    terminal_growth: float,
    years: int,
) -> float:
    """Standard two-stage DCF present value per share."""
    pv_explicit = 0.0
    fcf_t = fcf_per_share
    for t in range(1, years + 1):
        fcf_t = fcf_t * (1.0 + growth)
        pv_explicit += fcf_t / ((1.0 + wacc) ** t)
    terminal_value = (fcf_t * (1.0 + terminal_growth)) / (wacc - terminal_growth)
    pv_terminal = terminal_value / ((1.0 + wacc) ** years)
    return pv_explicit + pv_terminal


def _bisect_implied_growth(
    price: float,
    fcf_per_share: float,
    wacc: float,
    terminal_growth: float,
    years: int,
    *,
    lo: float = REVERSE_DCF_GROWTH_BOUNDS[0],
    hi: float = REVERSE_DCF_GROWTH_BOUNDS[1],
    steps: int = REVERSE_DCF_BISECTION_STEPS,
) -> tuple[float, bool, str | None]:
    """Run exact `steps`-iteration bisection to solve `PV(g) == price`."""
    pv_lo = _dcf_present_value(fcf_per_share, lo, wacc, terminal_growth, years)
    pv_hi = _dcf_present_value(fcf_per_share, hi, wacc, terminal_growth, years)
    if price < pv_lo:
        return lo, True, "price_below_lower_growth_bound"
    if price > pv_hi:
        return hi, True, "price_above_upper_growth_bound"

    low = lo
    high = hi
    for _ in range(steps):
        mid = 0.5 * (low + high)
        pv_mid = _dcf_present_value(fcf_per_share, mid, wacc, terminal_growth, years)
        if pv_mid < price:
            low = mid
        else:
            high = mid
    return 0.5 * (low + high), False, None


# =============================================================================
# 1. Reverse DCF (64-Step Bisection + ±100bp WACC Sensitivity)
# =============================================================================

def compute_reverse_dcf(
    price: Any,
    fcf_per_share: Any,
    wacc: Any,
    terminal_growth: Any = 0.025,
    years: int = 10,
) -> dict[str, Any]:
    """Back out implied annualized FCF growth rate over `years` via 64-step bisection."""
    px = _to_finite(price)
    fcf = _to_finite(fcf_per_share)
    r_wacc = _to_finite(wacc)
    r_tg = _to_finite(terminal_growth)

    if px is None or fcf is None or r_wacc is None or r_tg is None:
        return {
            "status": "insufficient_inputs",
            "reason": "missing_or_non_finite_numeric_input",
            "implied_growth": None,
            "implied_growth_pct": None,
        }
    if not _is_valid_int(years) or years < 1 or years > 50:
        return {
            "status": "invalid_inputs",
            "reason": "years_out_of_range",
            "implied_growth": None,
            "implied_growth_pct": None,
        }
    if px <= 0.0 or fcf <= 0.0:
        return {
            "status": "invalid_inputs",
            "reason": "price_and_fcf_must_be_positive",
            "implied_growth": None,
            "implied_growth_pct": None,
        }
    if r_wacc - r_tg < MIN_TERMINAL_SPREAD:
        return {
            "status": "invalid_inputs",
            "reason": "wacc_minus_terminal_growth_below_50bp",
            "implied_growth": None,
            "implied_growth_pct": None,
        }

    g_base, bounded, bound_reason = _bisect_implied_growth(px, fcf, r_wacc, r_tg, years)
    pv_check = _dcf_present_value(fcf, g_base, r_wacc, r_tg, years)
    err_pct = abs(pv_check - px) / px * 100.0

    # ±100bp WACC sensitivity band
    wacc_lo = r_wacc - 0.01
    wacc_hi = r_wacc + 0.01
    g_lo_pct: float | None = None
    if wacc_lo - r_tg >= MIN_TERMINAL_SPREAD:
        g_lo, _, _ = _bisect_implied_growth(px, fcf, wacc_lo, r_tg, years)
        g_lo_pct = round(g_lo * 100.0, 4)

    g_hi, _, _ = _bisect_implied_growth(px, fcf, wacc_hi, r_tg, years)
    g_hi_pct = round(g_hi * 100.0, 4)

    return {
        "status": "out_of_bounds" if bounded else "ok",
        "bound_reason": bound_reason,
        "implied_growth": round(g_base, 6),
        "implied_growth_pct": round(g_base * 100.0, 4),
        "wacc_pct": round(r_wacc * 100.0, 4),
        "terminal_growth_pct": round(r_tg * 100.0, 4),
        "years": years,
        "iterations": REVERSE_DCF_BISECTION_STEPS,
        "reconstructed_price": round(pv_check, 6),
        "pricing_error_pct": round(err_pct, 8),
        "wacc_minus_100bp_implied_growth_pct": g_lo_pct,
        "wacc_plus_100bp_implied_growth_pct": g_hi_pct,
        "wacc_sensitivity_band_pct": [g_lo_pct, g_hi_pct],
    }


# =============================================================================
# 2. Clean Surplus Residual Income Model (RIM) for Banks & Insurers
# =============================================================================

def compute_clean_surplus_rim(
    tbvps: Any,
    rotce: Any,
    ke: Any,
    target_roe: Any = 0.10,
    years: int = 10,
    terminal_g: Any = 0.025,
    payout_ratio: Any = None,
) -> dict[str, Any]:
    """Multi-stage Clean Surplus Residual Income Model with `ke - terminal_g >= 50bp` breaker."""
    b0 = _to_finite(tbvps)
    r_rotce = _to_finite(rotce)
    r_ke = _to_finite(ke)
    r_target = _to_finite(target_roe)
    r_tg = _to_finite(terminal_g)
    r_payout = _to_finite(payout_ratio) if payout_ratio is not None else None

    if b0 is None or r_rotce is None or r_ke is None or r_target is None or r_tg is None:
        return {
            "status": "insufficient_inputs",
            "reason": "missing_or_non_finite_numeric_input",
            "intrinsic_value": None,
        }
    if not _is_valid_int(years) or years < 1 or years > 50:
        return {
            "status": "invalid_inputs",
            "reason": "years_out_of_range",
            "intrinsic_value": None,
        }
    if b0 <= 0.0 or r_ke <= 0.0:
        return {
            "status": "invalid_inputs",
            "reason": "tbvps_and_ke_must_be_positive",
            "intrinsic_value": None,
        }
    if r_ke - r_tg < MIN_TERMINAL_SPREAD:
        return {
            "status": "circuit_breaker_triggered",
            "reason": "ke_minus_terminal_g_below_50bp",
            "ke_spread_bp": round((r_ke - r_tg) * 10000.0, 2),
            "intrinsic_value": None,
        }

    b_prev = b0
    pv_explicit_ri = 0.0
    for t in range(1, years + 1):
        # Smooth multi-stage linear fade from initial ROTCE to long-run target ROE
        frac = (t - 1) / max(1, years - 1) if years > 1 else 0.0
        roe_t = r_rotce + (r_target - r_rotce) * frac
        ri_t = (roe_t - r_ke) * b_prev
        pv_explicit_ri += ri_t / ((1.0 + r_ke) ** t)

        if r_payout is not None:
            payout_t = max(0.0, min(1.0, r_payout))
        elif roe_t > max(r_tg, 0.01):
            payout_t = max(0.20, min(0.85, 1.0 - max(0.0, r_tg) / roe_t))
        else:
            payout_t = 0.50

        ni_t = b_prev * roe_t
        b_next = b_prev + ni_t * (1.0 - payout_t)
        b_prev = max(1e-6, b_next)

    ri_terminal_next = (r_target - r_ke) * b_prev
    pv_terminal_ri = (ri_terminal_next / (r_ke - r_tg)) / ((1.0 + r_ke) ** years)
    intrinsic = b0 + pv_explicit_ri + pv_terminal_ri
    justified_p_tbv = intrinsic / b0

    return {
        "status": "ok",
        "intrinsic_value": round(intrinsic, 4),
        "tbvps": round(b0, 4),
        "justified_p_tbv": round(justified_p_tbv, 4),
        "pv_explicit_ri": round(pv_explicit_ri, 4),
        "pv_terminal_ri": round(pv_terminal_ri, 4),
        "terminal_book_value": round(b_prev, 4),
        "rotce_pct": round(r_rotce * 100.0, 4),
        "target_roe_pct": round(r_target * 100.0, 4),
        "ke_pct": round(r_ke * 100.0, 4),
        "terminal_g_pct": round(r_tg * 100.0, 4),
        "ke_spread_bp": round((r_ke - r_tg) * 10000.0, 2),
        "years": years,
    }


# =============================================================================
# 3. Bruce Greenwald Earnings Power Value (EPV) & PVGO Bubble Share
# =============================================================================

def compute_greenwald_epv(
    normalized_ebit: Any,
    tax_rate: Any,
    maintenance_capex: Any,
    wacc: Any,
    net_debt: Any,
    shares: Any,
    price: Any,
    *,
    depreciation: Any = 0.0,
    reproduction_asset_value: Any = None,
) -> dict[str, Any]:
    """Compute Greenwald Earnings Power Value (EPV), Moat Ratio, and PVGO growth-bubble share."""
    ebit = _to_finite(normalized_ebit)
    tax = _to_finite(tax_rate)
    mcapex = _to_finite(maintenance_capex)
    r_wacc = _to_finite(wacc)
    nd = _to_finite(net_debt)
    sh = _to_finite(shares)
    px = _to_finite(price)
    dep = _to_finite(depreciation)
    repro = _to_finite(reproduction_asset_value) if reproduction_asset_value is not None else None

    if None in (ebit, tax, mcapex, r_wacc, nd, sh, px, dep):
        return {
            "status": "insufficient_inputs",
            "reason": "missing_or_non_finite_numeric_input",
            "epv_per_share": None,
            "pvgo_share_pct": None,
        }

    assert ebit is not None and tax is not None and mcapex is not None
    assert r_wacc is not None and nd is not None and sh is not None
    assert px is not None and dep is not None

    if sh <= 0.0 or px <= 0.0 or r_wacc <= MIN_TERMINAL_SPREAD or tax < 0.0 or tax >= 1.0:
        return {
            "status": "invalid_inputs",
            "reason": "invalid_shares_price_wacc_or_tax_rate",
            "epv_per_share": None,
            "pvgo_share_pct": None,
        }

    nopat = ebit * (1.0 - tax)
    adjusted_earnings = nopat + dep - mcapex
    epv_firm = adjusted_earnings / r_wacc
    epv_equity = epv_firm - nd
    epv_per_share = epv_equity / sh

    pvgo_per_share = px - epv_per_share
    pvgo_share_pct = (pvgo_per_share / px) * 100.0
    epv_to_price_ratio = epv_per_share / px

    if repro is not None and repro > 0.0:
        moat_ratio = epv_firm / repro
        moat_ratio_basis = "epv_firm_over_reproduction_asset_value"
    else:
        moat_ratio = epv_to_price_ratio
        moat_ratio_basis = "epv_per_share_over_price_proxy"

    return {
        "status": "ok",
        "nopat": round(nopat, 4),
        "adjusted_earnings": round(adjusted_earnings, 4),
        "epv_firm": round(epv_firm, 4),
        "epv_equity": round(epv_equity, 4),
        "epv_per_share": round(epv_per_share, 4),
        "price": round(px, 4),
        "pvgo_per_share": round(pvgo_per_share, 4),
        "pvgo_share_pct": round(pvgo_share_pct, 4),
        "epv_to_price_ratio": round(epv_to_price_ratio, 4),
        "moat_ratio": round(moat_ratio, 4),
        "moat_ratio_basis": moat_ratio_basis,
        "has_franchise_moat": bool(moat_ratio > 1.0),
    }


# =============================================================================
# 4. DCF Sensitivity Matrix (3x3 / 5x5 centered on own WACC)
# =============================================================================

def compute_dcf_sensitivity_matrix(
    fcf_per_share: Any,
    growth: Any,
    wacc: Any,
    terminal_g: Any,
    *,
    years: int = 10,
    grid_size: int = 5,
    wacc_step: float = 0.01,
    terminal_g_step: float = 0.005,
) -> dict[str, Any]:
    """Compute a symmetric 3x3 or 5x5 DCF sensitivity grid centered on the stock's own WACC."""
    fcf = _to_finite(fcf_per_share)
    g = _to_finite(growth)
    r_wacc = _to_finite(wacc)
    r_tg = _to_finite(terminal_g)

    if None in (fcf, g, r_wacc, r_tg):
        return {
            "status": "insufficient_inputs",
            "reason": "missing_or_non_finite_numeric_input",
            "matrix": [],
        }
    assert fcf is not None and g is not None and r_wacc is not None and r_tg is not None

    w_step = _to_finite(wacc_step)
    tg_step = _to_finite(terminal_g_step)
    if (
        not _is_valid_int(grid_size)
        or grid_size not in (3, 5)
        or not _is_valid_int(years)
        or fcf <= 0.0
        or years < 1
        or years > 50
        or w_step is None
        or tg_step is None
        or w_step <= 0.0
        or tg_step <= 0.0
    ):
        return {
            "status": "invalid_inputs",
            "reason": "grid_size_must_be_3_or_5_and_fcf_positive",
            "matrix": [],
        }

    half = grid_size // 2
    offsets = list(range(-half, half + 1))
    wacc_axis = [round(r_wacc + k * w_step, 6) for k in offsets]
    tg_axis = [round(r_tg + k * tg_step, 6) for k in offsets]

    matrix: list[list[float | None]] = []
    valid_vals: list[float] = []
    for w in wacc_axis:
        row: list[float | None] = []
        for tg in tg_axis:
            if w <= 0.0 or tg < 0.0 or (w - tg) < MIN_TERMINAL_SPREAD:
                row.append(None)
            else:
                val = round(_dcf_present_value(fcf, g, w, tg, years), 4)
                row.append(val)
                valid_vals.append(val)
        matrix.append(row)

    center_value = matrix[half][half]
    return {
        "status": "ok" if valid_vals else "invalid_inputs",
        "grid_size": grid_size,
        "years": years,
        "wacc_axis_pct": [round(w * 100.0, 3) for w in wacc_axis],
        "terminal_g_axis_pct": [round(tg * 100.0, 3) for tg in tg_axis],
        "matrix": matrix,
        "center_value": center_value,
        "min_valid_value": min(valid_vals) if valid_vals else None,
        "max_valid_value": max(valid_vals) if valid_vals else None,
    }


# =============================================================================
# 5. Fixed-Seed Monte Carlo DCF (Mandatory 50bp Resampling Guard)
# =============================================================================

def _percentile_sorted(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        raise ValueError("empty sample")
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = q * (len(sorted_vals) - 1)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_vals[lo]
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def run_monte_carlo_dcf(
    fcf_per_share: Any,
    growth_mean: Any,
    wacc_mean: Any,
    terminal_g_mean: Any = 0.025,
    price: Any = None,
    *,
    growth_std: float = 0.03,
    wacc_std: float = 0.01,
    terminal_g_std: float = 0.005,
    years: int = 10,
    n_sims: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Deterministic Monte Carlo DCF using `random.Random(seed)` with `wacc <= g + 0.005` resampling."""
    fcf = _to_finite(fcf_per_share)
    g_mu = _to_finite(growth_mean)
    w_mu = _to_finite(wacc_mean)
    tg_mu = _to_finite(terminal_g_mean)
    px = _to_finite(price) if price is not None else None

    if None in (fcf, g_mu, w_mu, tg_mu):
        return {
            "status": "insufficient_inputs",
            "reason": "missing_or_non_finite_numeric_input",
            "p10": None,
            "p50": None,
            "p90": None,
            "prob_below_price": None,
        }
    assert fcf is not None and g_mu is not None and w_mu is not None and tg_mu is not None

    g_std = _to_finite(growth_std)
    w_std = _to_finite(wacc_std)
    tg_std = _to_finite(terminal_g_std)
    if (
        not _is_valid_int(n_sims)
        or not _is_valid_int(years)
        or not _is_valid_int(seed)
        or fcf <= 0.0
        or n_sims < 1
        or years < 1
        or years > 50
        or g_std is None
        or w_std is None
        or tg_std is None
        or g_std < 0.0
        or w_std < 0.0
        or tg_std < 0.0
    ):
        return {
            "status": "invalid_inputs",
            "reason": "invalid_simulation_parameters",
            "p10": None,
            "p50": None,
            "p90": None,
            "prob_below_price": None,
        }
    if w_mu - tg_mu < MIN_TERMINAL_SPREAD and w_std == 0.0 and tg_std == 0.0:
        return {
            "status": "invalid_inputs",
            "reason": "wacc_minus_terminal_g_below_50bp_with_zero_dispersion",
            "p10": None,
            "p50": None,
            "p90": None,
            "prob_below_price": None,
        }

    rng = random.Random(seed)
    draws: list[float] = []
    resampled_count = 0
    max_attempts = max(n_sims * 25, 2000)
    attempts = 0

    while len(draws) < n_sims and attempts < max_attempts:
        attempts += 1
        g_s = max(-0.35, min(0.80, rng.gauss(g_mu, g_std))) if g_std > 0.0 else g_mu
        w_s = rng.gauss(w_mu, w_std) if w_std > 0.0 else w_mu
        tg_s = max(0.0, min(0.06, rng.gauss(tg_mu, tg_std))) if tg_std > 0.0 else tg_mu

        # Mandatory 50bp safety cushion resampling guard: wacc must strictly exceed terminal_g + 0.005
        if w_s <= tg_s + MIN_TERMINAL_SPREAD:
            resampled_count += 1
            continue

        val = _dcf_present_value(fcf, g_s, w_s, tg_s, years)
        if math.isfinite(val) and val > 0.0:
            draws.append(val)

    if not draws:
        return {
            "status": "invalid_inputs",
            "reason": "no_valid_draws_cleared_50bp_spread_guard",
            "resampled_count": resampled_count,
            "p10": None,
            "p50": None,
            "p90": None,
            "prob_below_price": None,
        }

    draws.sort()
    n_valid = len(draws)
    mean_v = sum(draws) / n_valid
    var_v = sum((x - mean_v) ** 2 for x in draws) / max(1, n_valid - 1)
    p10 = _percentile_sorted(draws, 0.10)
    p25 = _percentile_sorted(draws, 0.25)
    p50 = _percentile_sorted(draws, 0.50)
    p75 = _percentile_sorted(draws, 0.75)
    p90 = _percentile_sorted(draws, 0.90)

    prob_below: float | None = None
    prob_above: float | None = None
    p50_upside_pct: float | None = None
    if px is not None and px > 0.0:
        below_cnt = sum(1 for x in draws if x < px)
        prob_below = round(below_cnt / n_valid, 4)
        prob_above = round(1.0 - prob_below, 4)
        p50_upside_pct = round((p50 / px - 1.0) * 100.0, 2)

    return {
        "status": "ok",
        "seed": seed,
        "requested_sims": n_sims,
        "valid_sims": n_valid,
        "resampled_count": resampled_count,
        "p10": round(p10, 4),
        "p25": round(p25, 4),
        "p50": round(p50, 4),
        "p75": round(p75, 4),
        "p90": round(p90, 4),
        "mean": round(mean_v, 4),
        "std": round(math.sqrt(max(0.0, var_v)), 4),
        "price": round(px, 4) if px is not None else None,
        "prob_below_price": prob_below,
        "prob_above_price": prob_above,
        "p50_upside_pct": p50_upside_pct,
    }


# =============================================================================
# 6. Unified Paradigm-Aware Intrinsic Diagnostics Entrypoint
# =============================================================================

def _resolve_paradigm_for_record(record: Mapping[str, Any]) -> str:
    explicit = str(record.get("valuation_paradigm") or "").strip()
    if explicit:
        return explicit
    try:
        from . import engine as val_engine
    except ImportError:
        from valuation import engine as val_engine  # type: ignore[no-redef]
    return val_engine.classify_valuation_paradigm(
        str(record.get("market") or ""),
        str(record.get("code") or ""),
        record.get("sector"),
        record.get("name"),
    )


def evaluate_intrinsic_diagnostics(
    stock_record: Mapping[str, Any],
    rf_10y: Any = None,
    erp: Any = None,
) -> dict[str, Any]:
    """Paradigm-aware absolute intrinsic valuation router (zero fabrication).

    - Financial stocks (`banks_pb_rotce`, `insurers_pev_nbv`): Clean Surplus RIM
    - Non-financial stocks: Reverse DCF + Sensitivity Matrix + Monte Carlo DCF + Greenwald EPV/PVGO
    - Returns `status="insufficient_inputs"` gracefully when core inputs are missing.
    """
    if not isinstance(stock_record, Mapping):
        return {
            "status": "insufficient_inputs",
            "reason": "invalid_stock_record",
            "model_route": None,
        }

    extra = stock_record.get("extra_verified_metrics")
    rec: dict[str, Any] = {
        **dict(stock_record),
        **(dict(extra) if isinstance(extra, Mapping) else {}),
    }

    mkt = str(rec.get("market") or "").strip().lower()
    paradigm = _resolve_paradigm_for_record(rec)
    price = _to_finite(rec.get("price"))

    rf_dec = _normalize_rate_decimal(rf_10y)
    if rf_dec is None:
        rf_dec = _normalize_rate_decimal(rec.get("rf_10y_pct"))
    erp_dec = _normalize_rate_decimal(erp)

    # Route A: Financial Institutions -> Clean Surplus RIM
    if paradigm in FINANCIAL_PARADIGMS:
        tbvps = _to_finite(rec.get("tbvps"))
        if tbvps is None:
            p_tbv = _to_finite(rec.get("p_tbv"))
            if price is not None and price > 0.0 and p_tbv is not None and p_tbv > 0.05:
                tbvps = price / p_tbv

        rotce_pct = _to_finite(rec.get("rotce_pct"))
        if rotce_pct is None:
            rotce_pct = _to_finite(rec.get("roe_pct"))
        rotce_dec = (rotce_pct / 100.0) if rotce_pct is not None else None

        bank_erp = erp_dec if erp_dec is not None else DEFAULT_BANK_ERP_DEC
        if rf_dec is not None:
            ke_dec = max(rf_dec, BANK_RF_FLOOR_DEC) + bank_erp
            ke_basis = "dynamic_rf_floor_plus_erp"
        else:
            ke_dec = DEFAULT_WACC_DEC_BY_MARKET.get(mkt, 0.090)
            ke_basis = "default_market_wacc"

        missing_fin: list[str] = []
        if tbvps is None or tbvps <= 0.0:
            missing_fin.append("tbvps_or_p_tbv")
        if rotce_dec is None:
            missing_fin.append("rotce_pct_or_roe_pct")

        if missing_fin:
            return {
                "status": "insufficient_inputs",
                "paradigm": paradigm,
                "model_route": "clean_surplus_rim",
                "ke_pct": round(ke_dec * 100.0, 4),
                "ke_basis": ke_basis,
                "missing_inputs": missing_fin,
                "rim": None,
            }

        target_roe_opt = _normalize_rate_decimal(rec.get("target_roe_pct"))
        target_roe = 0.10 if target_roe_opt is None else target_roe_opt
        term_g_opt = _normalize_rate_decimal(rec.get("terminal_growth_pct"))
        term_g = 0.025 if term_g_opt is None else term_g_opt
        rim_res = compute_clean_surplus_rim(
            tbvps=tbvps,
            rotce=rotce_dec,
            ke=ke_dec,
            target_roe=target_roe,
            terminal_g=term_g,
        )
        upside_pct: float | None = None
        if rim_res.get("status") == "ok" and price is not None and price > 0.0 and rim_res.get("intrinsic_value") is not None:
            upside_pct = round((float(rim_res["intrinsic_value"]) / price - 1.0) * 100.0, 2)

        return {
            "status": rim_res.get("status", "insufficient_inputs"),
            "paradigm": paradigm,
            "model_route": "clean_surplus_rim",
            "ke_pct": round(ke_dec * 100.0, 4),
            "ke_basis": ke_basis,
            "price": price,
            "upside_to_intrinsic_pct": upside_pct,
            "rim": rim_res,
        }

    # Route B: Non-Financials -> Reverse DCF + Sensitivity + Monte Carlo + Greenwald EPV/PVGO
    raw_wacc_pct = _to_finite(rec.get("wacc_pct"))
    if raw_wacc_pct is not None and raw_wacc_pct > 0.5:
        wacc_dec = raw_wacc_pct / 100.0
        wacc_basis = "record_wacc"
    elif rf_dec is not None:
        eq_erp = erp_dec if erp_dec is not None else DEFAULT_EQUITY_ERP_DEC
        wacc_dec = max(0.05, rf_dec + eq_erp)
        wacc_basis = "rf_plus_erp"
    else:
        wacc_dec = DEFAULT_WACC_DEC_BY_MARKET.get(mkt, 0.085)
        wacc_basis = "default_market_wacc"

    term_g_opt = _normalize_rate_decimal(rec.get("terminal_growth_pct"))
    term_g = 0.025 if term_g_opt is None else term_g_opt

    fcf_ps = _to_finite(rec.get("fcf_per_share"))
    if fcf_ps is None:
        fcf_total = _first_finite(rec, "free_cash_flow", "fcf")
        shares = _first_finite(rec, "shares_outstanding", "shares")
        if fcf_total is not None and shares is not None and shares > 0.0:
            fcf_ps = fcf_total / shares
    if fcf_ps is None:
        fcf_y = _to_finite(rec.get("fcf_yield_pct"))
        if price is not None and price > 0.0 and fcf_y is not None and fcf_y > 0.0:
            fcf_ps = price * (fcf_y / 100.0)

    reverse_dcf: dict[str, Any] | None = None
    sensitivity: dict[str, Any] | None = None
    monte_carlo: dict[str, Any] | None = None
    missing_nonfin: list[str] = []

    if price is not None and price > 0.0 and fcf_ps is not None and fcf_ps > 0.0:
        reverse_dcf = compute_reverse_dcf(
            price=price,
            fcf_per_share=fcf_ps,
            wacc=wacc_dec,
            terminal_growth=term_g,
        )
        base_g = _first_rate_decimal(rec, "fcf_growth_pct", "rev_yoy_pct")
        if base_g is None and reverse_dcf.get("implied_growth") is not None:
            base_g = max(-0.10, min(0.25, float(reverse_dcf["implied_growth"])))
        if base_g is None:
            base_g = 0.06
        sensitivity = compute_dcf_sensitivity_matrix(
            fcf_per_share=fcf_ps,
            growth=base_g,
            wacc=wacc_dec,
            terminal_g=term_g,
            grid_size=5,
        )
        monte_carlo = run_monte_carlo_dcf(
            fcf_per_share=fcf_ps,
            growth_mean=base_g,
            wacc_mean=wacc_dec,
            terminal_g_mean=term_g,
            price=price,
            n_sims=2000,
            seed=42,
        )
    else:
        if price is None or price <= 0.0:
            missing_nonfin.append("price")
        if fcf_ps is None or fcf_ps <= 0.0:
            missing_nonfin.append("fcf_per_share_or_positive_fcf_yield_pct")

    epv_res: dict[str, Any] | None = None
    norm_ebit = _first_finite(rec, "normalized_ebit", "ebit", "operating_income")
    maint_capex = _to_finite(rec.get("maintenance_capex"))
    net_debt = _to_finite(rec.get("net_debt"))
    shares_epv = _first_finite(rec, "shares_outstanding", "shares")
    if None not in (norm_ebit, maint_capex, net_debt, shares_epv, price):
        tax_r = _first_rate_decimal(rec, "effective_tax_rate", "tax_rate")
        if tax_r is None:
            tax_r = 0.21 if mkt == "us-stock" else (0.165 if mkt == "hk-stock" else 0.25)
        dep_opt = _to_finite(rec.get("depreciation"))
        dep_val = 0.0 if dep_opt is None else dep_opt
        epv_res = compute_greenwald_epv(
            normalized_ebit=norm_ebit,
            tax_rate=tax_r,
            maintenance_capex=maint_capex,
            wacc=wacc_dec,
            net_debt=net_debt,
            shares=shares_epv,
            price=price,
            depreciation=dep_val,
            reproduction_asset_value=rec.get("reproduction_asset_value"),
        )

    dcf_ok = isinstance(reverse_dcf, dict) and reverse_dcf.get("status") in ("ok", "out_of_bounds")
    epv_ok = isinstance(epv_res, dict) and epv_res.get("status") == "ok"

    if not dcf_ok and not epv_ok:
        return {
            "status": "insufficient_inputs",
            "paradigm": paradigm,
            "model_route": "reverse_dcf_and_epv",
            "wacc_pct": round(wacc_dec * 100.0, 4),
            "wacc_basis": wacc_basis,
            "missing_inputs": missing_nonfin or ["fcf_per_share_and_epv_inputs"],
            "reverse_dcf": reverse_dcf,
            "epv": epv_res,
            "sensitivity_matrix": None,
            "monte_carlo_dcf": None,
        }

    return {
        "status": "ok",
        "paradigm": paradigm,
        "model_route": "reverse_dcf_and_epv",
        "wacc_pct": round(wacc_dec * 100.0, 4),
        "wacc_basis": wacc_basis,
        "price": price,
        "fcf_per_share": round(fcf_ps, 4) if fcf_ps is not None else None,
        "reverse_dcf": reverse_dcf,
        "epv": epv_res,
        "sensitivity_matrix": sensitivity,
        "monte_carlo_dcf": monte_carlo,
    }


__all__ = [
    "BANK_RF_FLOOR_DEC",
    "DEFAULT_BANK_ERP_DEC",
    "DEFAULT_EQUITY_ERP_DEC",
    "DEFAULT_WACC_DEC_BY_MARKET",
    "MIN_TERMINAL_SPREAD",
    "REVERSE_DCF_BISECTION_STEPS",
    "compute_clean_surplus_rim",
    "compute_dcf_sensitivity_matrix",
    "compute_greenwald_epv",
    "compute_reverse_dcf",
    "evaluate_intrinsic_diagnostics",
    "run_monte_carlo_dcf",
]

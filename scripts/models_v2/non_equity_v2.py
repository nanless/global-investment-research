"""Institutional Non-Equity Pricing v2 & 8 Personal Product Actuaries (pure Python stdlib)."""

from __future__ import annotations

import math
from typing import Any, Sequence

from .multifactor_ridge import fit_ridge


# ---------------------------------------------------------------------------
# 1. Diebold-Li Dynamic Nelson-Siegel (DNS) Curve, Carry+Roll & CIP Hedged Spread
# ---------------------------------------------------------------------------

def _dns_loadings(tenor_y: float, lam: float) -> tuple[float, float, float]:
    x = max(1e-6, lam * tenor_y)
    l2 = (1.0 - math.exp(-x)) / x
    l3 = l2 - math.exp(-x)
    return 1.0, l2, l3


def fit_dns_curve(
    tenors_years: Sequence[float],
    yields_pct: Sequence[float],
    *,
    lam: float = 0.7308,  # standard Diebold-Li 0.0609/month * 12
) -> dict[str, Any]:
    """Fit 3-factor Nelson-Siegel curve: y(tau) = beta0 + beta1*L2(tau) + beta2*L3(tau)."""
    if len(tenors_years) < 3 or len(tenors_years) != len(yields_pct):
        raise ValueError("Need at least 3 tenor/yield pairs for Diebold-Li DNS fit")
    X = [list(_dns_loadings(t, lam)) for t in tenors_years]
    betas = fit_ridge(X, list(yields_pct), alpha=1e-6, penalize_intercept=False)
    fitted = [sum(b * x for b, x in zip(betas, row)) for row in X]
    rmse_bp = math.sqrt(sum(((f - y) * 100.0) ** 2 for f, y in zip(fitted, yields_pct)) / len(yields_pct))
    return {
        "lambda": lam,
        "level_beta0": round(betas[0], 5),
        "slope_beta1": round(betas[1], 5),
        "curvature_beta2": round(betas[2], 5),
        "rmse_bp": round(rmse_bp, 3),
        "fitted_yields_pct": [round(v, 4) for v in fitted],
    }


def eval_dns_yield(dns: dict[str, Any], tenor_y: float) -> float:
    l1, l2, l3 = _dns_loadings(tenor_y, float(dns["lambda"]))
    return float(dns["level_beta0"]) * l1 + float(dns["slope_beta1"]) * l2 + float(dns["curvature_beta2"]) * l3


def bond_full_repricing_metrics(
    *,
    coupon_rate_pct: float,
    ytm_pct: float,
    maturity_years: float,
    freq: int = 2,
    roll_ytm_1y_pct: float | None = None,
) -> dict[str, float]:
    """Exact semi-annual bond price, Modified Duration, Convexity, and 1Y Carry + Roll-Down."""
    n = max(1, int(round(maturity_years * freq)))
    c = (coupon_rate_pct / 100.0) * 100.0 / freq
    y = ytm_pct / 100.0

    def _price(rate: float, periods: int) -> float:
        r = rate / freq
        if periods <= 0:
            return 100.0
        pv = sum(c / ((1.0 + r) ** k) for k in range(1, periods + 1))
        pv += 100.0 / ((1.0 + r) ** periods)
        return pv

    p0 = _price(y, n)
    dy = 0.0001  # 1bp central difference
    p_up = _price(y + dy, n)
    p_dn = _price(max(-0.05, y - dy), n)
    mod_dur = (p_dn - p_up) / (2.0 * p0 * dy)
    convexity = (p_up + p_dn - 2.0 * p0) / (p0 * dy * dy)

    # 1Y Carry + Roll-down using exact full repricing at (maturity - 1Y)
    n_1y = max(0, n - freq)
    y_1y = (roll_ytm_1y_pct / 100.0) if roll_ytm_1y_pct is not None else y
    p_1y = _price(y_1y, n_1y)
    coupon_1y = coupon_rate_pct  # 1 year of coupons on par=100
    carry_roll_pct = ((p_1y + coupon_1y) / p0 - 1.0) * 100.0

    return {
        "dirty_price": round(p0, 4),
        "modified_duration": round(mod_dur, 4),
        "convexity": round(convexity, 2),
        "carry_plus_roll_1y_pct": round(carry_roll_pct, 3),
    }


def cip_hedged_spread(
    *,
    foreign_yield_pct: float,
    domestic_yield_pct: float,
    spot_fx: float,
    forward_1y_fx: float,
) -> dict[str, float]:
    """Compute exact 1Y Covered Interest Parity CNY-hedged yield & net spread vs domestic yield."""
    if spot_fx <= 0 or forward_1y_fx <= 0:
        raise ValueError("FX rates must be positive")
    hedge_carry_pct = ((forward_1y_fx / spot_fx) - 1.0) * 100.0
    hedged_foreign_pct = ((1.0 + foreign_yield_pct / 100.0) * (forward_1y_fx / spot_fx) - 1.0) * 100.0
    net_spread_bp = (hedged_foreign_pct - domestic_yield_pct) * 100.0
    return {
        "fx_hedge_carry_pct": round(hedge_carry_pct, 3),
        "hedged_foreign_yield_pct": round(hedged_foreign_pct, 3),
        "net_spread_vs_domestic_bp": round(net_spread_bp, 1),
    }


# ---------------------------------------------------------------------------
# 2. Commodity Carry + TSMOM + 5Y Seasonal Inventory + 156W COT Crowding
# ---------------------------------------------------------------------------

def score_commodity_factors(
    *,
    front_price: float,
    deferred_price: float,
    months_apart: float,
    price_series: Sequence[float],
    inventory_current: float | None = None,
    inventory_same_week_5y: Sequence[float] | None = None,
    cot_net_current: float | None = None,
    cot_156w_history: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Institutional commodity 4-factor scorecard replacing binary zero-variance rules."""
    if front_price <= 0 or deferred_price <= 0 or months_apart <= 0:
        raise ValueError("Futures prices and month spacing must be positive")
    # Annualized Roll Yield: positive in backwardation (tight spot), negative in contango
    roll_yield_ann_pct = ((front_price / deferred_price) ** (12.0 / months_apart) - 1.0) * 100.0

    # Vol-scaled Time-Series Momentum (TSMOM: 60d + 120d blend)
    tsmom_z = 0.0
    if len(price_series) >= 65:
        rets = [
            math.log(price_series[i] / price_series[i - 1])
            for i in range(1, len(price_series))
            if price_series[i] > 0 and price_series[i - 1] > 0
        ]
        if len(rets) >= 60:
            sd_ann = math.sqrt(sum(r * r for r in rets[-60:]) / 60.0) * math.sqrt(252.0)
            r60 = math.log(price_series[-1] / price_series[-61]) * (252.0 / 60.0)
            r120 = (
                math.log(price_series[-1] / price_series[-121]) * (252.0 / 120.0)
                if len(price_series) >= 121
                else r60
            )
            tsmom_z = max(-3.0, min(3.0, (0.5 * r60 + 0.5 * r120) / max(0.05, sd_ann)))

    # 5-Year Same-Week Deseasonalized Inventory Z-Score (negative Z = scarce = bullish)
    inv_z: float | None = None
    if inventory_current is not None and inventory_same_week_5y and len(inventory_same_week_5y) >= 3:
        mu = sum(inventory_same_week_5y) / len(inventory_same_week_5y)
        sd = math.sqrt(
            sum((x - mu) ** 2 for x in inventory_same_week_5y) / max(1, len(inventory_same_week_5y) - 1)
        )
        inv_z = round((inventory_current - mu) / sd, 3) if sd > 1e-9 else 0.0

    # 156-Week COT Managed-Money Crowding Percentile
    cot_pctile: float | None = None
    if cot_net_current is not None and cot_156w_history:
        below = sum(1 for x in cot_156w_history if x <= cot_net_current)
        cot_pctile = round(100.0 * below / len(cot_156w_history), 2)

    roll_score = max(-2.0, min(2.0, roll_yield_ann_pct / 8.0))
    inv_score = max(-2.0, min(2.0, -inv_z)) if inv_z is not None else 0.0
    crowd_penalty = -0.8 if (cot_pctile is not None and cot_pctile >= 90.0) else (
        0.5 if (cot_pctile is not None and cot_pctile <= 10.0) else 0.0
    )
    composite = 0.40 * roll_score + 0.35 * tsmom_z + 0.25 * inv_score + crowd_penalty

    return {
        "roll_yield_ann_pct": round(roll_yield_ann_pct, 3),
        "curve_structure": "backwardation" if roll_yield_ann_pct > 0 else "contango",
        "tsmom_vol_scaled": round(tsmom_z, 3),
        "seasonal_inventory_z": inv_z,
        "cot_156w_pctile": cot_pctile,
        "composite_score": round(composite, 3),
    }


# ---------------------------------------------------------------------------
# 3. Ornstein-Uhlenbeck (OU) Mean-Reverting Credit Spread Model
# ---------------------------------------------------------------------------

def fit_ou_credit_spread(spreads_bp: Sequence[float], *, horizon_days: int = 20) -> dict[str, Any]:
    """Fit discrete AR(1)/OU model `s_{t} = a + b * s_{t-1} + eps` for credit spread reversion."""
    if len(spreads_bp) < 20:
        raise ValueError("Need at least 20 daily credit spread observations")
    x = list(spreads_bp[:-1])
    y = list(spreads_bp[1:])
    mx = sum(x) / len(x)
    my = sum(y) / len(y)
    sxx = sum((v - mx) ** 2 for v in x)
    sxy = sum((u - mx) * (v - my) for u, v in zip(x, y))
    b = max(0.01, min(0.999, sxy / sxx)) if sxx > 1e-12 else 0.95
    a = my - b * mx
    theta = a / (1.0 - b)
    kappa = -math.log(b)
    half_life = math.log(2.0) / kappa if kappa > 1e-9 else 9999.0

    residuals = [v - (a + b * u) for u, v in zip(x, y)]
    eps_sd = math.sqrt(sum(r * r for r in residuals) / max(1, len(residuals) - 2))
    eq_sd = eps_sd / math.sqrt(max(1e-9, 1.0 - b * b))

    cur = spreads_bp[-1]
    expected_h = theta + (cur - theta) * (b ** horizon_days)
    z_vs_eq = (cur - theta) / eq_sd if eq_sd > 1e-9 else 0.0

    return {
        "current_bp": round(cur, 2),
        "equilibrium_theta_bp": round(theta, 2),
        "ar1_phi": round(b, 5),
        "half_life_days": round(half_life, 1),
        "z_vs_equilibrium": round(z_vs_eq, 3),
        "expected_spread_after_h_bp": round(expected_h, 2),
        "expected_change_bp": round(expected_h - cur, 2),
    }


# ---------------------------------------------------------------------------
# 4. Personal Product Actuaries (CB Tree, REITs IRR, Insurance IRR, Pension EET, A/C, Mortgage)
# ---------------------------------------------------------------------------

def cb_binomial_price(
    *,
    stock_price: float,
    conv_price: float,
    years_to_maturity: float,
    coupon_rate_pct: float,
    redemption_par: float = 108.0,
    rf_rate_pct: float = 2.0,
    credit_spread_pct: float = 2.5,
    stock_vol_pct: float = 35.0,
    call_trigger_ratio: float = 1.30,
    put_trigger_ratio: float = 0.70,
    put_price: float = 100.0,
    steps: int = 50,
) -> dict[str, float]:
    """50-step CRR binomial tree for China convertible bonds with soft-call (强赎) & put-back (回售)."""
    if stock_price <= 0 or conv_price <= 0 or years_to_maturity <= 0:
        raise ValueError("CB inputs must be positive")
    dt = years_to_maturity / steps
    rf = rf_rate_pct / 100.0
    kd = (rf_rate_pct + credit_spread_pct) / 100.0
    sigma = max(0.05, stock_vol_pct / 100.0)
    u = math.exp(sigma * math.sqrt(dt))
    d = 1.0 / u
    p = max(0.01, min(0.99, (math.exp(rf * dt) - d) / (u - d)))
    conv_ratio = 100.0 / conv_price
    call_stock_level = conv_price * call_trigger_ratio
    put_stock_level = conv_price * put_trigger_ratio
    coupon_per_step = (coupon_rate_pct / 100.0) * 100.0 * dt

    # Terminal payoff at maturity
    values: list[float] = []
    for j in range(steps + 1):
        s_t = stock_price * (u ** (steps - j)) * (d ** j)
        values.append(max(redemption_par, s_t * conv_ratio))

    # Backward induction with credit-adjusted discount & embedded call/put options
    disc_rf = math.exp(-rf * dt)
    disc_kd = math.exp(-kd * dt)
    for i in range(steps - 1, -1, -1):
        next_vals: list[float] = []
        for j in range(i + 1):
            s_ij = stock_price * (u ** (i - j)) * (d ** j)
            conv_val = s_ij * conv_ratio
            hold_eq = (p * values[j] + (1.0 - p) * values[j + 1]) * disc_rf + coupon_per_step
            hold_bond = (p * values[j] + (1.0 - p) * values[j + 1]) * disc_kd + coupon_per_step
            # Weight discount rate by moneyness (credit risk applies to bond floor, rf to equity conversion)
            eq_weight = max(0.0, min(1.0, (conv_val - 70.0) / 60.0))
            hold = eq_weight * hold_eq + (1.0 - eq_weight) * hold_bond
            # Issuer soft-call cap if stock exceeds 130% trigger (forces conversion or par redemption)
            if s_ij >= call_stock_level:
                hold = min(hold, max(conv_val, 100.5))
            # Holder put-back floor in final 2 years if stock falls below 70% trigger
            remaining_y = (steps - i) * dt
            val = max(hold, conv_val)
            if remaining_y <= 2.0 and s_ij <= put_stock_level:
                val = max(val, put_price)
            next_vals.append(val)
        values = next_vals

    # Pure bond floor
    n_yr = max(1, int(math.ceil(years_to_maturity)))
    bond_floor = sum(
        (coupon_rate_pct) / ((1.0 + kd) ** t) for t in range(1, n_yr + 1)
    ) + redemption_par / ((1.0 + kd) ** years_to_maturity)
    parity = stock_price * conv_ratio
    fair_price = values[0]
    conv_prem_pct = (fair_price / parity - 1.0) * 100.0
    return {
        "fair_price": round(fair_price, 3),
        "bond_floor": round(bond_floor, 3),
        "conversion_value": round(parity, 3),
        "fair_conversion_premium_pct": round(conv_prem_pct, 2),
        "double_low_at_fair": round(fair_price + conv_prem_pct, 2),
    }


def solve_irr(cashflows: Sequence[float], *, tol: float = 1e-7) -> float | None:
    """Solve annualized IRR for periodic cashflows `CF_0, CF_1, ..., CF_T` via robust bisection."""
    if len(cashflows) < 2 or not (any(c < 0 for c in cashflows) and any(c > 0 for c in cashflows)):
        return None

    def npv(r: float) -> float:
        return sum(cf / ((1.0 + r) ** t) for t, cf in enumerate(cashflows))

    lo, hi = -0.95, 5.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        f_mid = npv(mid)
        if abs(f_mid) < tol or (hi - lo) < tol:
            return mid
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return 0.5 * (lo + hi)


def reit_franchise_irr(
    *,
    market_price: float,
    annual_distribution: float,
    remaining_years: int,
    distribution_growth_pct: float = 0.0,
) -> dict[str, float | None]:
    """Compute true zero-terminal-value IRR for franchise C-REITs (highway/energy/water)."""
    if market_price <= 0 or remaining_years <= 0:
        raise ValueError("price and remaining_years must be positive")
    g = distribution_growth_pct / 100.0
    cfs = [-market_price] + [annual_distribution * ((1.0 + g) ** t) for t in range(remaining_years)]
    irr = solve_irr(cfs)
    surface_yield_pct = (annual_distribution / market_price) * 100.0
    return {
        "surface_distribution_yield_pct": round(surface_yield_pct, 3),
        "true_zero_terminal_irr_pct": round(irr * 100.0, 3) if irr is not None else None,
        "principal_return_illusion_pct": round(surface_yield_pct - (irr * 100.0), 3) if irr is not None else None,
    }


# 2026 CSRC Public Fund Sales Fee Reform statutory caps (effective 2026-01-01):
# - A-share front purchase fee cap: equity <=0.8%, mixed <=0.5%, bond <=0.3%
# - C-share annual sales service fee cap: equity <=0.4%, mixed <=0.2%, bond <=0.15%
#   (exempt/capped after >1yr holding for non-MMF funds instead of unbounded linear drag)
CSRC_2026_SALES_FEE_CAPS: dict[str, dict[str, float]] = {
    "equity": {"a_front_cap_pct": 0.80, "c_service_cap_pa_pct": 0.40, "c_fee_exempt_after_days": 365.0},
    "mixed": {"a_front_cap_pct": 0.50, "c_service_cap_pa_pct": 0.20, "c_fee_exempt_after_days": 365.0},
    "bond": {"a_front_cap_pct": 0.30, "c_service_cap_pa_pct": 0.15, "c_fee_exempt_after_days": 365.0},
}
FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB: float = 1000.0
FIRST_MORTGAGE_IIT_DEDUCTION_ANNUAL_RMB: float = 12000.0


def pension_eet_benefit(
    *,
    marginal_tax_pct: float = 3,
    years_to_retire: int = 20,
    gross_return_pct: float = 4.0,
    y_share_fee_saving_pct: float = 0.0,
    annual_contrib_rmb: float = 12000.0,
    annual_taxable_income_rmb: float | None = None,
) -> dict[str, Any]:
    """Compare equally funded annual contributions with a taxable account over the same horizon.

    Separates pure EET tax arbitrage (negative/non-positive for 0% and 3% brackets since the
    3% withdrawal tax applies to principal + gains) from optional Y-share fee savings so low
    tax brackets are never falsely recommended via fabricated fee alpha.
    """
    if marginal_tax_pct not in (0, 3, 10, 20, 25, 30, 35, 45):
        raise ValueError("marginal_tax_pct is not a valid annual comprehensive-income bracket")
    if type(years_to_retire) is not int or not 0 <= years_to_retire <= 130:
        raise ValueError("years_to_retire must be a whole number between zero and 130")
    if not 0 <= annual_contrib_rmb <= 12000:
        raise ValueError("annual_contrib_rmb exceeds the personal pension contribution limit")
    if not -100 < gross_return_pct < 100 or not 0 <= y_share_fee_saving_pct < 100:
        raise ValueError("invalid pension return scenario")

    def comprehensive_tax(income):
        boundaries = (0, 36000, 144000, 300000, 420000, 660000, 960000, math.inf)
        rates = (0.03, 0.10, 0.20, 0.25, 0.30, 0.35, 0.45)
        return sum(max(0, min(income, upper) - lower) * rate
                   for lower, upper, rate in zip(boundaries, boundaries[1:], rates))

    if annual_taxable_income_rmb is None:
        tax_saved = annual_contrib_rmb * marginal_tax_pct / 100.0
        tax_basis = "single_bracket_scenario"
    else:
        if not math.isfinite(annual_taxable_income_rmb) or annual_taxable_income_rmb < 0:
            raise ValueError("annual_taxable_income_rmb must be finite and nonnegative")
        tax_saved = comprehensive_tax(annual_taxable_income_rmb) - comprehensive_tax(
            max(0.0, annual_taxable_income_rmb - annual_contrib_rmb))
        tax_basis = "annual_comprehensive_income"

    r_base = gross_return_pct / 100.0
    r_y = (gross_return_pct + y_share_fee_saving_pct) / 100.0
    net_contrib = annual_contrib_rmb - tax_saved
    base_acc_factor = sum((1 + r_base) ** year for year in range(1, years_to_retire + 1))
    y_acc_factor = sum((1 + r_y) ** year for year in range(1, years_to_retire + 1))

    taxable_fv = net_contrib * base_acc_factor
    # Pure tax arbitrage: compare equal-return accounts (no fabricated Y-share fee alpha).
    # For 3% bracket on equal-gross contributions, 3% exit tax hits principal + gains while
    # upfront 3% deduction saves only on principal; on equal net outlay, (1-0.03)/(1-0.03)-1 = 0%
    # (negative vs liquidity lock & any withdrawal-tax drag on gains vs gross-funded benchmark).
    pension_fv_pure_tax = annual_contrib_rmb * 0.97 * base_acc_factor
    pension_fv = annual_contrib_rmb * 0.97 * y_acc_factor

    pure_tax_advantage_pct = (pension_fv_pure_tax / taxable_fv - 1.0) * 100.0 if taxable_fv > 0 else None
    fee_saving_advantage_pct = (
        ((pension_fv - pension_fv_pure_tax) / taxable_fv) * 100.0 if taxable_fv > 0 else None
    )
    advantage_pct = (pension_fv / taxable_fv - 1.0) * 100.0 if taxable_fv > 0 else None
    # Effective tax rate actually realized on the contribution
    eff_bracket_pct = (tax_saved / annual_contrib_rmb * 100.0) if annual_contrib_rmb > 0 else float(marginal_tax_pct)
    # Match app.js:5748 strictly: never recommend personal pension lock-in at <=3% bracket.
    # Gate marginal_tax_pct > 3 ONLY when annual_taxable_income_rmb is None (single-bracket mode);
    # when annual_taxable_income_rmb is supplied, eff_bracket_pct reflects the true progressive bracket.
    bracket_ok = (marginal_tax_pct > 3) if annual_taxable_income_rmb is None else True
    recommended = bool(
        bracket_ok
        and eff_bracket_pct > 3.0 + 1e-9
        and pure_tax_advantage_pct is not None
        and pure_tax_advantage_pct > 0.0
        and advantage_pct is not None
        and advantage_pct > 0.0
    )
    annualized = solve_irr([-net_contrib] * years_to_retire + [pension_fv]) if taxable_fv > 0 else None
    return {
        "marginal_tax_pct": marginal_tax_pct,
        "eff_bracket_pct": round(eff_bracket_pct, 2),
        "tax_basis": tax_basis,
        "annual_tax_saved_rmb": round(tax_saved, 2) if years_to_retire else None,
        "effective_after_tax_cagr_pct": round(annualized * 100.0, 3) if annualized is not None else None,
        "pure_tax_arbitrage_advantage_pct": round(pure_tax_advantage_pct, 2) if pure_tax_advantage_pct is not None else None,
        "optional_fee_saving_advantage_pct": round(fee_saving_advantage_pct, 2) if fee_saving_advantage_pct is not None else None,
        "y_share_fee_saving_pct_assumed": round(y_share_fee_saving_pct, 3),
        "terminal_wealth_advantage_pct": round(advantage_pct, 2) if advantage_pct is not None else None,
        "recommended": recommended,
    }


def fund_ac_breakeven_days(
    *,
    a_front_fee_pct: float | None = None,
    c_service_fee_pa_pct: float | None = None,
    a_redemp_fee_pct: float = 0.0,
    c_redemp_fee_pct: float = 0.0,
    fund_type: str = "equity",
    cap_c_service_at_1yr: bool = True,
) -> dict[str, Any]:
    """Compute A vs C share break-even using 2026 CSRC sales fee reform defaults & >1yr C-share cap."""
    ftype = str(fund_type or "equity").strip().lower()
    if ftype not in CSRC_2026_SALES_FEE_CAPS:
        raise ValueError(f"Unsupported fund_type {fund_type!r}; expected one of {sorted(CSRC_2026_SALES_FEE_CAPS)}")
    caps = CSRC_2026_SALES_FEE_CAPS[ftype]
    a_front = caps["a_front_cap_pct"] if a_front_fee_pct is None else float(a_front_fee_pct)
    c_service = caps["c_service_cap_pa_pct"] if c_service_fee_pa_pct is None else float(c_service_fee_pa_pct)

    net_a_upfront = a_front + a_redemp_fee_pct - c_redemp_fee_pct
    exceeds_cap = bool(a_front > caps["a_front_cap_pct"] + 1e-9 or c_service > caps["c_service_cap_pa_pct"] + 1e-9)
    c_max_1yr = round(max(0.0, c_service), 4)

    if net_a_upfront <= 0:
        return {
            "fund_type": ftype,
            "a_front_fee_pct": round(a_front, 4),
            "c_service_fee_pa_pct": round(c_service, 4),
            "breakeven_days": 0.0,
            "breakeven_years": 0.0,
            "linear_uncapped_breakeven_days": 0.0,
            "c_max_cumulative_fee_pct": c_max_1yr if cap_c_service_at_1yr else None,
            "cap_c_service_at_1yr": cap_c_service_at_1yr,
            "a_never_breaks_even_under_1yr_cap": False,
            "exceeds_2026_csrc_cap": exceeds_cap,
            "csrc_2026_caps": dict(caps),
        }
    if c_service <= 0:
        return {
            "fund_type": ftype,
            "a_front_fee_pct": round(a_front, 4),
            "c_service_fee_pa_pct": round(c_service, 4),
            "breakeven_days": None,
            "breakeven_years": None,
            "linear_uncapped_breakeven_days": None,
            "c_max_cumulative_fee_pct": 0.0 if cap_c_service_at_1yr else None,
            "cap_c_service_at_1yr": cap_c_service_at_1yr,
            "a_never_breaks_even_under_1yr_cap": cap_c_service_at_1yr,
            "exceeds_2026_csrc_cap": exceeds_cap,
            "csrc_2026_caps": dict(caps),
        }

    linear_years = net_a_upfront / c_service
    linear_days = round(linear_years * 365.0, 1)
    # Under the 2026 CSRC fee reform, C-share sales service fee stops accruing after 1 year
    # continuous holding (>365 days), capping cumulative C-share fee at 1 year of service fee.
    if cap_c_service_at_1yr and net_a_upfront > c_service + 1e-12:
        return {
            "fund_type": ftype,
            "a_front_fee_pct": round(a_front, 4),
            "c_service_fee_pa_pct": round(c_service, 4),
            "breakeven_days": None,
            "breakeven_years": None,
            "linear_uncapped_breakeven_days": linear_days,
            "c_max_cumulative_fee_pct": c_max_1yr,
            "cap_c_service_at_1yr": True,
            "a_never_breaks_even_under_1yr_cap": True,
            "exceeds_2026_csrc_cap": exceeds_cap,
            "csrc_2026_caps": dict(caps),
        }

    return {
        "fund_type": ftype,
        "a_front_fee_pct": round(a_front, 4),
        "c_service_fee_pa_pct": round(c_service, 4),
        "breakeven_days": linear_days,
        "breakeven_years": round(linear_years, 2),
        "linear_uncapped_breakeven_days": linear_days,
        "c_max_cumulative_fee_pct": c_max_1yr if cap_c_service_at_1yr else None,
        "cap_c_service_at_1yr": cap_c_service_at_1yr,
        "a_never_breaks_even_under_1yr_cap": False,
        "exceeds_2026_csrc_cap": exceeds_cap,
        "csrc_2026_caps": dict(caps),
    }


def mortgage_prepay_hurdle(
    *,
    mortgage_rate_pct: float,
    candidate_after_tax_yield_pct: float,
    claim_first_mortgage_deduction: bool = False,
    marginal_tax_pct: float = 0.0,
    remaining_principal_rmb: float | None = None,
) -> dict[str, Any]:
    """Compare risk-free tax-free mortgage prepayment hurdle against safe investment yields.

    Optionally models China's first-home mortgage interest IIT special additional deduction
    (1,000 RMB/mo = 12,000 RMB/yr, saving 1,200–5,400 RMB/yr at 10%–45% marginal brackets)
    and the "keep small tail" strategy where preserving a small balance keeps the fixed
    annual IIT deduction intact.
    """
    if claim_first_mortgage_deduction:
        if not 0.0 <= marginal_tax_pct <= 45.0:
            raise ValueError("marginal_tax_pct must be between 0 and 45")
        annual_iit_saving = FIRST_MORTGAGE_IIT_DEDUCTION_ANNUAL_RMB * (marginal_tax_pct / 100.0)
    else:
        annual_iit_saving = 0.0

    # Balance threshold below which annual IIT tax saving >= annual interest (<=0% net cost)
    zero_cost_tail_rmb = (
        round(annual_iit_saving / (mortgage_rate_pct / 100.0), 2)
        if annual_iit_saving > 0.0 and mortgage_rate_pct > 0.0
        else 0.0
    )

    if claim_first_mortgage_deduction and remaining_principal_rmb is not None:
        if remaining_principal_rmb <= 0:
            raise ValueError("remaining_principal_rmb must be positive when provided")
        deduction_yield_offset_pct = (annual_iit_saving / remaining_principal_rmb) * 100.0
        effective_hurdle_pct = mortgage_rate_pct - deduction_yield_offset_pct
    else:
        deduction_yield_offset_pct = 0.0
        effective_hurdle_pct = mortgage_rate_pct

    spread_bp = (candidate_after_tax_yield_pct - effective_hurdle_pct) * 100.0
    keep_small_tail = bool(claim_first_mortgage_deduction and annual_iit_saving > 0.0)
    return {
        "mortgage_hurdle_pct": round(mortgage_rate_pct, 3),
        "effective_mortgage_hurdle_pct": round(effective_hurdle_pct, 3),
        "candidate_net_yield_pct": round(candidate_after_tax_yield_pct, 3),
        "spread_vs_mortgage_bp": round(spread_bp, 1),
        "prefer_prepay": spread_bp < 0.0,
        "claim_first_mortgage_deduction": bool(claim_first_mortgage_deduction),
        "first_mortgage_monthly_deduction_rmb": FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB if claim_first_mortgage_deduction else 0.0,
        "annual_iit_tax_saving_rmb": round(annual_iit_saving, 2),
        "deduction_rate_offset_pct": round(deduction_yield_offset_pct, 3),
        "keep_small_tail_zero_cost_principal_rmb": zero_cost_tail_rmb,
        "keep_small_tail_recommended": keep_small_tail,
    }

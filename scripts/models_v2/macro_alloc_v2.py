"""Macro 4-Axis Clock, Real/Total-Return ERP, 7-Factor FSCI & Shrinkage Risk-Parity Allocator."""

from __future__ import annotations

import math
from typing import Any, Sequence


def pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Compute sample Pearson correlation coefficient safely."""
    n = min(len(xs), len(ys))
    if n < 5:
        return None
    a = xs[-n:]
    b = ys[-n:]
    ma = sum(a) / n
    mb = sum(b) / n
    num = sum((u - ma) * (v - mb) for u, v in zip(a, b))
    da = math.sqrt(sum((u - ma) ** 2 for u in a))
    db = math.sqrt(sum((v - mb) ** 2 for v in b))
    if da <= 1e-12 or db <= 1e-12:
        return None
    return max(-1.0, min(1.0, num / (da * db)))


def macro_clock_4axis(
    *,
    growth_z: float,
    inflation_z: float,
    liquidity_z: float,
    policy_z: float,
) -> dict[str, Any]:
    """Continuous 4-axis macro regime classifier (zero arbitrary 6-dim subjectivity)."""
    if growth_z >= 0 and inflation_z < 0.5:
        quadrant = "goldilocks_expansion"
    elif growth_z >= 0 and inflation_z >= 0.5:
        quadrant = "reflation_overheating"
    elif growth_z < 0 and inflation_z >= 0.5:
        quadrant = "stagflation_squeeze"
    else:
        quadrant = "disinflation_slowdown"

    # Liquidity + Policy impulse shifts risk tolerance smoothly on [-1, +1]
    macro_impulse = max(-1.0, min(1.0, 0.30 * growth_z - 0.25 * inflation_z + 0.25 * liquidity_z + 0.20 * policy_z))
    return {
        "quadrant": quadrant,
        "axes": {
            "growth_z": round(growth_z, 3),
            "inflation_z": round(inflation_z, 3),
            "liquidity_z": round(liquidity_z, 3),
            "policy_z": round(policy_z, 3),
        },
        "risk_impulse": round(macro_impulse, 3),
    }


def compute_real_erp(
    *,
    pe_ttm: float,
    nominal_10y_pct: float,
    breakeven_inflation_pct: float,
    buyback_yield_pct: float = 0.0,
) -> dict[str, Any]:
    """Compute real-rate ERP (eliminating nominal-vs-real illusion) + shareholder total-return ERP."""
    if pe_ttm <= 0 or pe_ttm > 200:
        raise ValueError(f"PE TTM failed sanity bounds (0, 200]: {pe_ttm}")
    earnings_yield_pct = 100.0 / pe_ttm
    real_10y_pct = nominal_10y_pct - breakeven_inflation_pct
    nominal_erp = earnings_yield_pct - nominal_10y_pct
    real_erp = earnings_yield_pct - real_10y_pct
    total_return_erp = earnings_yield_pct + buyback_yield_pct - real_10y_pct
    return {
        "pe_ttm": round(pe_ttm, 2),
        "earnings_yield_pct": round(earnings_yield_pct, 3),
        "real_10y_pct": round(real_10y_pct, 3),
        "nominal_erp_pct": round(nominal_erp, 3),
        "real_erp_pct": round(real_erp, 3),
        "total_return_real_erp_pct": round(total_return_erp, 3),
    }


def compute_fsci_7factor(
    *,
    vix: float | None = None,
    vix_to_vix3m: float | None = None,
    move: float | None = None,
    hy_oas_pct: float | None = None,
    sofr_iorb_bp: float | None = None,
    usdjpy_3d_pct: float | None = None,
    eq_bond_corr_20d: float | None = None,
    eq_gold_corr_20d: float | None = None,
) -> dict[str, Any]:
    """7-Factor Financial Stress & Correlation Index (FSCI, 0-100) with real cross-asset correlations."""
    components: dict[str, float] = {}
    if vix is not None:
        components["vix_stress"] = max(0.0, min(100.0, (vix - 15.0) / 25.0 * 100.0))
    if vix_to_vix3m is not None:
        components["vol_term_stress"] = max(0.0, min(100.0, (vix_to_vix3m - 0.88) / 0.22 * 100.0))
    if move is not None:
        components["rate_vol_move"] = max(0.0, min(100.0, (move - 80.0) / 60.0 * 100.0))
    if hy_oas_pct is not None:
        components["credit_hy_oas"] = max(0.0, min(100.0, (hy_oas_pct - 3.0) / 3.5 * 100.0))
    if sofr_iorb_bp is not None:
        components["funding_sofr_iorb"] = max(0.0, min(100.0, (sofr_iorb_bp + 5.0) / 25.0 * 100.0))
    if usdjpy_3d_pct is not None:
        components["carry_usdjpy_3d"] = max(0.0, min(100.0, (max(0.0, -usdjpy_3d_pct) - 0.5) / 3.0 * 100.0))
    # Positive stock-bond correlation (> +0.35) means bonds stop hedging equity drawdowns!
    if eq_bond_corr_20d is not None:
        components["stock_bond_corr_breakdown"] = max(0.0, min(100.0, (eq_bond_corr_20d - 0.10) / 0.65 * 100.0))

    factor_names = ("vix_stress", "vol_term_stress", "rate_vol_move", "credit_hy_oas",
                    "funding_sofr_iorb", "carry_usdjpy_3d", "stock_bond_corr_breakdown")
    # Require a majority of the seven indicators before assigning a stress regime.
    minimum = 4
    score = round(sum(components.values()) / len(components), 2) if len(components) >= minimum else None
    if score is None:
        regime = "insufficient_data"
    elif score >= 70.0:
        regime = "red_crisis_defense"
    elif score >= 45.0:
        regime = "amber_elevated_stress"
    else:
        regime = "green_normal_diversification"

    return {
        "fsci_score_0_100": score,
        "observed_components": len(components),
        "total_components": len(factor_names),
        "missing_components": [name for name in factor_names if name not in components],
        "minimum_components": minimum,
        "regime": regime,
        "components": {k: round(v, 2) for k, v in components.items()},
        "eq_bond_corr_20d": round(eq_bond_corr_20d, 3) if eq_bond_corr_20d is not None else None,
        "eq_gold_corr_20d": round(eq_gold_corr_20d, 3) if eq_gold_corr_20d is not None else None,
        "bond_hedge_impaired": eq_bond_corr_20d >= 0.35 if eq_bond_corr_20d is not None else None,
    }


def ledoit_wolf_shrunk_cov(returns_by_asset: dict[str, Sequence[float]], *, shrinkage: float = 0.25) -> tuple[list[str], list[list[float]]]:
    """Compute diagonal-shrunk sample covariance matrix (stabilized for small windows)."""
    names = list(returns_by_asset)
    k = len(names)
    if k == 0:
        return [], []
    n = min(len(returns_by_asset[name]) for name in names)
    if n < 5:
        raise ValueError("Need at least 5 aligned return observations per asset")
    trimmed = [list(returns_by_asset[name][-n:]) for name in names]
    means = [sum(col) / n for col in trimmed]
    cov = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(i, k):
            c_ij = sum((trimmed[i][t] - means[i]) * (trimmed[j][t] - means[j]) for t in range(n)) / max(1, n - 1)
            cov[i][j] = cov[j][i] = c_ij
    avg_var = sum(cov[i][i] for i in range(k)) / k
    shrunk = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(k):
            target = avg_var if i == j else 0.0
            shrunk[i][j] = (1.0 - shrinkage) * cov[i][j] + shrinkage * target
        shrunk[i][i] = max(shrunk[i][i], 1e-8)
    return names, shrunk


def risk_parity_allocate(
    returns_by_asset: dict[str, Sequence[float]],
    *,
    gold_locked: bool = False,
    gold_keys: Sequence[str] = ("gold", "xau", "au"),
    max_weights: dict[str, float] | None = None,
    shrinkage: float = 0.25,
) -> dict[str, Any]:
    """Equal-Risk-Contribution (ERC) allocator on shrunk covariance with strict Gold red-light mutex."""
    names, cov = ledoit_wolf_shrunk_cov(returns_by_asset, shrinkage=shrinkage)
    k = len(names)
    if k == 0:
        return {"weights": {}, "risk_contributions_pct": {}, "portfolio_ann_vol_pct": 0.0}

    gold_set = {g.lower() for g in gold_keys}
    caps = dict(max_weights or {})
    active_idx = [i for i, name in enumerate(names) if not (gold_locked and name.lower() in gold_set)]
    if not active_idx:
        return {"weights": {n: 0.0 for n in names}, "risk_contributions_pct": {n: 0.0 for n in names}, "portfolio_ann_vol_pct": 0.0}

    # Initialize inverse-vol weights on active assets
    w = [0.0] * k
    inv_vols = [1.0 / math.sqrt(cov[i][i]) for i in active_idx]
    s_iv = sum(inv_vols)
    for idx, iv in zip(active_idx, inv_vols):
        w[idx] = iv / s_iv

    # Iterative multiplicative Spinu/Roncalli ERC solver (converges rapidly in ~60 steps)
    target_rc = 1.0 / len(active_idx)
    for _ in range(80):
        sigma_w = [sum(cov[i][j] * w[j] for j in range(k)) for i in range(k)]
        port_var = sum(w[i] * sigma_w[i] for i in range(k))
        if port_var <= 1e-12:
            break
        for i in active_idx:
            rc_i = (w[i] * sigma_w[i]) / port_var
            if rc_i > 1e-12:
                w[i] *= (target_rc / rc_i) ** 0.35
            cap = caps.get(names[i])
            if cap is not None:
                w[i] = min(w[i], max(0.0, float(cap)))
        total_w = sum(w[i] for i in active_idx)
        if total_w > 0:
            for i in active_idx:
                w[i] /= total_w

    # Final cap enforcement + re-normalize remaining uncapped assets
    for _ in range(10):
        excess = 0.0
        uncapped = []
        for i in active_idx:
            cap = caps.get(names[i])
            if cap is not None and w[i] > cap + 1e-9:
                excess += w[i] - cap
                w[i] = cap
            elif cap is None or w[i] < cap - 1e-9:
                uncapped.append(i)
        if excess <= 1e-9 or not uncapped:
            break
        s_u = sum(w[i] for i in uncapped)
        for i in uncapped:
            w[i] += excess * (w[i] / s_u if s_u > 0 else 1.0 / len(uncapped))

    sigma_w = [sum(cov[i][j] * w[j] for j in range(k)) for i in range(k)]
    port_var = max(0.0, sum(w[i] * sigma_w[i] for i in range(k)))
    rc = {
        names[i]: round((w[i] * sigma_w[i] / port_var) * 100.0, 2) if port_var > 1e-12 else 0.0
        for i in range(k)
    }
    return {
        "weights": {names[i]: round(w[i], 4) for i in range(k)},
        "risk_contributions_pct": rc,
        "portfolio_ann_vol_pct": round(math.sqrt(port_var * 252.0) * 100.0, 2),
        "gold_locked_enforced": gold_locked,
    }


def ah_after_tax_parity(
    *,
    a_price_cny: float,
    h_price_hkd: float,
    hkd_cny_fx: float,
    a_div_cny: float,
    h_div_hkd: float,
    hold_bucket: str = ">1y",
    southbound_div_tax: float = 0.20,
    fx_friction_bps: float = 15.0,
) -> dict[str, Any]:
    """Single-source-of-truth A/H after-tax dividend & total-return parity across holding buckets.

    China onshore A-share personal dividend tax tiers:
      - `<=1m`: 20%
      - `1m-1y`: 10%
      - `>1y`: 0%
    """
    if a_price_cny <= 0 or h_price_hkd <= 0 or hkd_cny_fx <= 0:
        raise ValueError("Prices and FX must be positive")
    a_tax_map = {"<=1m": 0.20, "1m-1y": 0.10, ">1y": 0.0}
    if hold_bucket not in a_tax_map:
        raise ValueError(f"Unsupported hold_bucket: {hold_bucket!r}")
    a_tax = a_tax_map[hold_bucket]
    h_price_cny = h_price_hkd * hkd_cny_fx
    ah_premium_pct = (a_price_cny / h_price_cny - 1.0) * 100.0

    a_gross_y = (a_div_cny / a_price_cny) * 100.0
    a_net_y = a_gross_y * (1.0 - a_tax)
    h_gross_y = (h_div_hkd / h_price_hkd) * 100.0
    # Southbound net dividend yield minus annualized FX friction for short holds
    fx_drag_pct = (fx_friction_bps / 100.0) if hold_bucket == "<=1m" else (fx_friction_bps / 200.0)
    h_net_y = max(0.0, h_gross_y * (1.0 - southbound_div_tax) - fx_drag_pct)

    # Exact parity premium threshold where H after-tax yield equals A after-tax yield
    parity_premium_pct = (((1.0 - a_tax) / max(0.01, 1.0 - southbound_div_tax)) - 1.0) * 100.0
    return {
        "hold_bucket": hold_bucket,
        "ah_premium_pct": round(ah_premium_pct, 2),
        "a_net_yield_pct": round(a_net_y, 3),
        "h_net_yield_pct": round(h_net_y, 3),
        "net_yield_advantage_h_minus_a_pct": round(h_net_y - a_net_y, 3),
        "breakeven_ah_premium_pct": round(parity_premium_pct, 2),
        "prefer_leg": "H" if h_net_y > a_net_y else "A",
    }

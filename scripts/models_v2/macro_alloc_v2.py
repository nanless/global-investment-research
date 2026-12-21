"""Macro 4-Axis Clock, Real ERP (zero buyback double-count), 7-Factor FSCI (120d SPX-TLT + 11-SPDR),
Hybrid 1d-EWMA + 5d-Sync Correlation-Shrunk Ledoit-Wolf Covariance & Two-Stage Core-Reserve RMB All-Weather Allocator.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

if __package__ and "." in __package__:
    from ..gir_core.tax_rules import ASHARE_DIVIDEND_RATES
    from ..providers import cboe as _cboe_provider
else:  # pragma: no cover
    from gir_core.tax_rules import ASHARE_DIVIDEND_RATES
    from providers import cboe as _cboe_provider


# Ultra-low-volatility safe reserve tickers that MUST be excluded from Stage 1 risky ERC
# (solving the unlevered ERC trap where 511360 steals ~91.8% or 511260 steals ~82.4%).
DEFAULT_SAFE_RESERVE_KEYS: frozenset[str] = frozenset({
    "511360",
    "etf_511360",
    "cn_mmf_511360",
    "cn_mmf",
    "mmf",
    "cash",
    "511260",
    "etf_511260",
    "cn_10y_cgb_511260",
    "cn_10y_cgb",
    "10y_cgb",
    "sgov",
    "etf_sgov",
})

DEFAULT_30Y_CGB_KEYS: frozenset[str] = frozenset({
    "511090",
    "etf_511090",
    "cn_30y_cgb",
    "cn_30y_cgb_511090",
    "30y_cgb",
})

DEFAULT_GOLD_KEYS: tuple[str, ...] = (
    "gold",
    "xau",
    "au",
    "cmd_xau",
    "518880",
    "etf_518880",
)

FSCI_REGIME_MULTIPLIERS: dict[str, float] = {
    "green_normal_diversification": 1.00,
    "green": 1.00,
    "amber_elevated_stress": 0.75,
    "amber": 0.75,
    "insufficient_data": 0.75,
    "red_crisis_defense": 0.50,
    "red": 0.50,
}

# Canonical Stage 2 Safe Reserve annualized volatility fallbacks (used only when
# safe reserve return series are not supplied directly in `returns_by_asset`).
_FALLBACK_SAFE_RESERVE_ANN_VOL: dict[str, float] = {
    "cn_10y_cgb_511260": 0.0135,
    "511260": 0.0135,
    "cn_mmf_511360": 0.0012,
    "511360": 0.0012,
}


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
    """Compute real-rate ERP with ZERO buyback double-counting.

    Economic identity:
        E/P = 100 / PE_TTM already encompasses dividends, share buybacks, and retained earnings.
        Adding buyback_yield on top of E/P double-counts earnings spent on repurchases.
        Therefore:
            real_erp_pct = 100 / pe_ttm - (nominal_10y_pct - breakeven_inflation_pct)
        `buyback_yield_pct` is exposed strictly as a separate informational note (`buyback_yield_note`)
        and is NEVER added into `erp_pct` or `real_erp_pct`.
    """
    if pe_ttm <= 0 or pe_ttm > 200:
        raise ValueError(f"PE TTM failed sanity bounds (0, 200]: {pe_ttm}")
    earnings_yield_pct = 100.0 / pe_ttm
    real_10y_pct = nominal_10y_pct - breakeven_inflation_pct
    nominal_erp = earnings_yield_pct - nominal_10y_pct
    real_erp = earnings_yield_pct - real_10y_pct

    if buyback_yield_pct > 0:
        buyback_note = (
            f"参考项：回购收益率 {buyback_yield_pct:.2f}% 已由净利润（E/P={earnings_yield_pct:.2f}%）支付，"
            "不再叠加计入真实 ERP（杜绝回购重复计入）。"
        )
    else:
        buyback_note = (
            f"参考项：未计额外回购；盈利收益率 E/P={earnings_yield_pct:.2f}% 已涵盖分红、回购与留存收益。"
        )

    return {
        "pe_ttm": round(pe_ttm, 2),
        "earnings_yield_pct": round(earnings_yield_pct, 3),
        "real_10y_pct": round(real_10y_pct, 3),
        "nominal_erp_pct": round(nominal_erp, 3),
        "erp_pct": round(real_erp, 3),
        "real_erp_pct": round(real_erp, 3),
        "total_return_real_erp_pct": round(real_erp, 3),
        "buyback_yield_pct": round(float(buyback_yield_pct), 3),
        "buyback_yield_note": buyback_note,
        "buyback_double_count_eliminated": True,
    }


def compute_spdr_11_realized_corr(
    sector_returns: Mapping[str, Sequence[float]],
    *,
    window: int = 20,
    min_sectors: int = 6,
) -> dict[str, Any]:
    """Compute 20-day average pairwise realized correlation across the 11 US SPDR sector ETFs.

    Delegates directly to `providers.cboe.compute_spdr11_realized_correlation` (zero-cost L1
    replacement for the deprecated/404 Cboe COR1M implied-correlation feed).
    """
    normalized: dict[str, Sequence[Any]] = {}
    orig_keys: dict[str, str] = {}
    for code, rets in (sector_returns or {}).items():
        if rets is None:
            continue
        raw_key = str(code).strip()
        canon = raw_key.upper()
        if canon.startswith("ETF_"):
            canon = canon[4:]
        normalized[canon] = rets
        orig_keys[canon] = raw_key

    res = _cboe_provider.compute_spdr11_realized_correlation(normalized, window=window)
    m = int(res.get("sector_count") or 0)
    avg_corr = res.get("avg_correlation")
    if m < min_sectors or avg_corr is None:
        return {
            "correlation": None,
            "window_days": window,
            "num_sectors": m,
            "num_pairs": 0,
            "min_pair_corr": None,
            "max_pair_corr": None,
            "cor1m_replacement_method": "11_spdr_20d_realized_pairwise_corr",
        }
    return {
        "correlation": avg_corr,
        "window_days": window,
        "num_sectors": m,
        "num_pairs": int(res.get("pair_count") or 0),
        "min_pair_corr": res.get("min_pair_correlation"),
        "max_pair_corr": res.get("max_pair_correlation"),
        "sectors": sorted(orig_keys.get(c, c) for c in (res.get("sectors_used") or ())),
        "cor1m_replacement_method": "11_spdr_20d_realized_pairwise_corr",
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
    eq_bond_corr_120d: float | None = None,
    eq_gold_corr_20d: float | None = None,
    spdr_11_corr_20d: float | None = None,
) -> dict[str, Any]:
    """7-Factor Financial Stress & Correlation Index (FSCI, 0-100).

    Upgraded correlation wiring:
      - Uses genuine 120-day rolling `SPX <-> TLT` correlation (`eq_bond_corr_120d`, falling back
        to `eq_bond_corr_20d` only when 120d TLT is unavailable) to detect the Stock-Bond Fire
        regime whenever correlation turns positive (`corr > 0`).
      - Integrates 11-SPDR 20-day realized average pairwise correlation (`spdr_11_corr_20d`) as
        the zero-cost L1 replacement for the 404 Cboe COR1M implied correlation index.
    """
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

    # Prefer genuine 120-day SPX <-> TLT correlation over legacy 20d yield-change proxy.
    eff_bond_corr = eq_bond_corr_120d if eq_bond_corr_120d is not None else eq_bond_corr_20d
    bond_corr_basis = "120d_spx_tlt" if eq_bond_corr_120d is not None else ("20d_fallback" if eq_bond_corr_20d is not None else None)
    # Any positive stock-bond correlation (> 0.0) indicates the Stock-Bond Fire regime where
    # Treasuries lose their negative-beta equity hedging property.
    if eff_bond_corr is not None:
        components["stock_bond_corr_breakdown"] = max(0.0, min(100.0, (eff_bond_corr / 0.60) * 100.0))

    spdr_stress: float | None = None
    spdr_regime: str | None = None
    if spdr_11_corr_20d is not None:
        spdr_stress = round(max(0.0, min(100.0, (spdr_11_corr_20d - 0.25) / 0.55 * 100.0)), 2)
        if spdr_11_corr_20d >= 0.65:
            spdr_regime = "systemic_crowding_correlation_spike"
        elif spdr_11_corr_20d >= 0.45:
            spdr_regime = "elevated_sector_comovement"
        else:
            spdr_regime = "normal_sector_dispersion"

    factor_names = (
        "vix_stress",
        "vol_term_stress",
        "rate_vol_move",
        "credit_hy_oas",
        "funding_sofr_iorb",
        "carry_usdjpy_3d",
        "stock_bond_corr_breakdown",
    )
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

    fire_regime = (eff_bond_corr > 0.0) if eff_bond_corr is not None else None
    return {
        "fsci_score_0_100": score,
        "observed_components": len(components),
        "total_components": len(factor_names),
        "missing_components": [name for name in factor_names if name not in components],
        "minimum_components": minimum,
        "regime": regime,
        "fsci_risk_multiplier": FSCI_REGIME_MULTIPLIERS.get(regime, 0.75),
        "components": {k: round(v, 2) for k, v in components.items()},
        # Backward-compatible field populated with the active bond correlation
        "eq_bond_corr_20d": round(eff_bond_corr, 3) if eff_bond_corr is not None else None,
        "eq_bond_corr_120d": round(eq_bond_corr_120d, 4) if eq_bond_corr_120d is not None else None,
        "stock_bond_corr_basis": bond_corr_basis,
        "stock_bond_fire_regime": fire_regime,
        "eq_gold_corr_20d": round(eq_gold_corr_20d, 3) if eq_gold_corr_20d is not None else None,
        "bond_hedge_impaired": fire_regime,
        "spdr_11_corr_20d": round(spdr_11_corr_20d, 4) if spdr_11_corr_20d is not None else None,
        "spdr_11_corr_stress_0_100": spdr_stress,
        "equity_dispersion_regime": spdr_regime,
        "cor1m_replacement_method": "11_spdr_20d_realized_pairwise_corr",
    }


def _ewma_1d_vol(returns: Sequence[float], *, lam: float = 0.94) -> float:
    """Compute demeaned 1-day EWMA standard deviation (preserving true low-vol assets like 511360)."""
    n = len(returns)
    if n < 2:
        return 1e-6
    mean_r = sum(returns) / n
    centered = [float(r) - mean_r for r in returns]
    init_m = min(20, n)
    var = sum(e * e for e in centered[:init_m]) / max(1, init_m - 1)
    for e in centered:
        var = lam * var + (1.0 - lam) * (e * e)
    return math.sqrt(max(var, 1e-12))


def _jacobi_eigen_symmetric(matrix: Sequence[Sequence[float]], *, max_sweeps: int = 60, tol: float = 1e-12) -> tuple[list[float], list[list[float]]]:
    """Pure-stdlib cyclic Jacobi eigendecomposition for real symmetric k x k matrices.

    Returns `(eigenvalues, eigenvectors)` where `eigenvectors[row][col]` is the `col`-th eigenvector.
    """
    k = len(matrix)
    if k == 0:
        return [], []
    if k == 1:
        return [float(matrix[0][0])], [[1.0]]

    a = [[float(matrix[i][j]) for j in range(k)] for i in range(k)]
    # Symmetrize explicitly
    for i in range(k):
        for j in range(i + 1, k):
            avg = 0.5 * (a[i][j] + a[j][i])
            a[i][j] = a[j][i] = avg
    v = [[1.0 if i == j else 0.0 for j in range(k)] for i in range(k)]

    max_rotations = max(1, max_sweeps * k * (k - 1) // 2)
    for _ in range(max_rotations):
        # Locate largest off-diagonal magnitude
        p, q, max_off = 0, 1, 0.0
        for i in range(k):
            for j in range(i + 1, k):
                val = abs(a[i][j])
                if val > max_off:
                    max_off = val
                    p, q = i, j
        if max_off < tol:
            break

        app, aqq, apq = a[p][p], a[q][q], a[p][q]
        tau = (aqq - app) / (2.0 * apq)
        t = (1.0 / (tau + math.sqrt(1.0 + tau * tau))) if tau >= 0.0 else (-1.0 / (-tau + math.sqrt(1.0 + tau * tau)))
        c = 1.0 / math.sqrt(1.0 + t * t)
        s = t * c

        a[p][p] = app - t * apq
        a[q][q] = aqq + t * apq
        a[p][q] = a[q][p] = 0.0
        for r in range(k):
            if r != p and r != q:
                arp, arq = a[r][p], a[r][q]
                a[r][p] = a[p][r] = c * arp - s * arq
                a[r][q] = a[q][r] = s * arp + c * arq
        for r in range(k):
            vrp, vrq = v[r][p], v[r][q]
            v[r][p] = c * vrp - s * vrq
            v[r][q] = s * vrp + c * vrq

    return [a[i][i] for i in range(k)], v


def _project_corr_psd(corr: list[list[float]], *, min_eigenvalue: float = 1e-4) -> tuple[list[list[float]], float]:
    """Project a symmetric unit-diagonal correlation matrix onto PSD cone with lambda_min >= min_eigenvalue.

    Preserves exact 1.0 diagonal entries so scaling by D_sigma preserves EXACT 1d EWMA volatilities.
    """
    k = len(corr)
    if k == 0:
        return [], 0.0
    if k == 1:
        return [[1.0]], 1.0

    eigvals, eigvecs = _jacobi_eigen_symmetric(corr)
    lam_min = min(eigvals)
    if lam_min >= min_eigenvalue:
        out = [[1.0 if i == j else 0.5 * (corr[i][j] + corr[j][i]) for j in range(k)] for i in range(k)]
        return out, lam_min

    # Spectral floor clip + unit-diagonal re-normalization
    clipped = [max(ev, min_eigenvalue) for ev in eigvals]
    rebuilt = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(i, k):
            val = sum(eigvecs[i][m] * clipped[m] * eigvecs[j][m] for m in range(k))
            rebuilt[i][j] = rebuilt[j][i] = val
    diag_sqrt = [math.sqrt(max(rebuilt[i][i], 1e-12)) for i in range(k)]
    normed = [
        [1.0 if i == j else max(-0.9999, min(0.9999, rebuilt[i][j] / (diag_sqrt[i] * diag_sqrt[j]))) for j in range(k)]
        for i in range(k)
    ]

    # Exact closed-form minimal identity blend if diagonal rescaling nudged min_eig below threshold
    eigvals2, _ = _jacobi_eigen_symmetric(normed)
    lam_min2 = min(eigvals2)
    if lam_min2 < min_eigenvalue:
        alpha = min(1.0, max(0.0, (min_eigenvalue - lam_min2) / max(1e-9, 1.0 - lam_min2) + 1e-6))
        for i in range(k):
            for j in range(k):
                normed[i][j] = 1.0 if i == j else (1.0 - alpha) * normed[i][j]
        eigvals2, _ = _jacobi_eigen_symmetric(normed)
        lam_min2 = min(eigvals2)
    return normed, lam_min2


def hybrid_lw_5dsync_cov(
    returns_by_asset: Mapping[str, Sequence[float]],
    *,
    ewma_lambda: float = 0.94,
    sync_horizon: int = 5,
    shrinkage: float | None = None,
    min_eigenvalue: float = 1e-4,
) -> dict[str, Any]:
    """Hybrid 1d-EWMA Volatility + 5d-Synchronized Correlation-Shrunk Ledoit-Wolf Covariance.

    Formula:
        Sigma_hat = D_{sigma_1d_EWMA} * [(1 - delta_eff*) * R_5d_sync + delta_eff* * F_{rho_bar}] * D_{sigma_1d_EWMA}

    Key properties:
      1. Eliminates catastrophic `0.25 * avg_var * I` diagonal corruption: diagonal equals exact
         1-day EWMA variance (`sigma_{i,1d_EWMA}^2`), preserving ultra-low-vol assets (e.g. 511360 at 0.12%).
      2. Aligns asynchronous global close timezones via overlapping `h=5`-day cumulative returns.
      3. Adjusts analytical Ledoit-Wolf constant-correlation shrinkage for overlapping sample
         autocorrelation via exact Bartlett VIF:
             VIF_cov(h) = (2 * h^2 + 1) / (3 * h)  =>  VIF_cov(5) = 3.40,  T_eff,cov = T_5d / 3.40.
      4. Projects the shrunk correlation matrix onto the nearest PSD correlation cone with
         `lambda_min(R_psd) >= min_eigenvalue` (default 1e-4) while preserving exact unit diagonal.
    """
    names = list(returns_by_asset)
    k = len(names)
    if k == 0:
        return {
            "names": [],
            "cov": [],
            "corr_shrunk": [],
            "corr_5d_sync": [],
            "vol_1d_ewma_daily": {},
            "vol_1d_ewma_ann_pct": {},
            "delta_eff_star": 0.0,
            "rho_bar": 0.0,
            "sync_horizon": sync_horizon,
            "vif_cov": 1.0,
            "t_1d": 0,
            "t_5d": 0,
            "t_eff_cov": 0.0,
            "min_corr_eigenvalue": 0.0,
            "min_cov_eigenvalue": 0.0,
            "is_psd": True,
        }

    n = min(len(returns_by_asset[name]) for name in names)
    if n < 5:
        raise ValueError("Need at least 5 aligned return observations per asset")
    trimmed = [[float(x) for x in returns_by_asset[name][-n:]] for name in names]

    # Step 1: Exact 1-day EWMA volatilities (strictly preserved on final covariance diagonal!)
    vols_1d = [_ewma_1d_vol(col, lam=ewma_lambda) for col in trimmed]

    # Step 2: Overlapping h-day synchronized returns (graceful fallback to h=1 if n < h + 5)
    h = sync_horizon if (sync_horizon > 1 and n >= sync_horizon + 5) else 1
    vif_cov = (2.0 * h * h + 1.0) / (3.0 * h)
    t_sync = n - h + 1
    t_eff_cov = max(2.0, t_sync / vif_cov)

    sync_rets = [
        [sum(col[t : t + h]) for t in range(t_sync)]
        for col in trimmed
    ]

    # Standardize h-day returns to compute R_5d_sync and analytical LW shrinkage intensity
    z_mat: list[list[float]] = []
    valid_var: list[bool] = []
    for i in range(k):
        col = sync_rets[i]
        m = sum(col) / t_sync
        var = sum((x - m) ** 2 for x in col) / max(1, t_sync - 1)
        if var > 1e-16:
            sd = math.sqrt(var)
            z_mat.append([(x - m) / sd for x in col])
            valid_var.append(True)
        else:
            z_mat.append([0.0] * t_sync)
            valid_var.append(False)

    r_sync = [[1.0 if i == j else 0.0 for j in range(k)] for i in range(k)]
    off_vals: list[float] = []
    for i in range(k):
        for j in range(i + 1, k):
            if valid_var[i] and valid_var[j]:
                c = sum(z_mat[i][t] * z_mat[j][t] for t in range(t_sync)) / max(1, t_sync - 1)
                c = max(-0.999, min(0.999, c))
                off_vals.append(c)
            else:
                c = 0.0
            r_sync[i][j] = r_sync[j][i] = c

    n_valid = sum(1 for flag in valid_var if flag)
    if n_valid > 1 and off_vals:
        raw_rho_bar = sum(off_vals) / len(off_vals)
        # Keep constant-correlation target F_{rho_bar} strictly PSD on the valid-variance block
        min_psd_rho = -1.0 / (n_valid - 1) + 0.01
        rho_bar = max(min_psd_rho, min(0.95, raw_rho_bar))
    else:
        rho_bar = 0.0

    # Step 3: Analytical Ledoit-Wolf / Schafer-Strimmer shrinkage on correlation matrix
    # using the exact correlation influence function psi_{ij,t} = z_{it}*z_{jt} - 0.5*r_{ij}*(z_{it}^2 + z_{jt}^2)
    # adjusted by overlapping effective sample size T_eff,cov = T_5d / VIF_cov(h).
    if shrinkage is not None:
        delta_eff = max(0.0, min(1.0, float(shrinkage)))
    elif n_valid <= 1:
        delta_eff = 0.0
    else:
        num_valid_pairs = n_valid * (n_valid - 1) // 2
        gamma_hat = 0.0
        var_sum = 0.0
        for i in range(k):
            for j in range(i + 1, k):
                if not (valid_var[i] and valid_var[j]):
                    continue
                rij = r_sync[i][j]
                gamma_hat += (rij - rho_bar) ** 2
                zi, zj = z_mat[i], z_mat[j]
                psi_sq = (
                    sum(
                        (zi[t] * zj[t] - 0.5 * rij * (zi[t] * zi[t] + zj[t] * zj[t])) ** 2
                        for t in range(t_sync)
                    )
                    / t_sync
                )
                var_sum += psi_sq / t_eff_cov
        if gamma_hat <= 1e-12:
            delta_eff = 1.0
        else:
            target_cov_adj = 1.0 - (1.0 / max(1, num_valid_pairs))
            delta_eff = max(0.0, min(1.0, (target_cov_adj * var_sum) / gamma_hat))

    # Step 4: Convex shrinkage toward F_{rho_bar} = (1 - rho_bar) I + rho_bar 11^T + PSD projection
    # Zero-variance constant series strictly retain 0.0 off-diagonal correlation.
    r_shrunk_raw = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(k):
            if i == j:
                r_shrunk_raw[i][j] = 1.0
            elif valid_var[i] and valid_var[j]:
                r_shrunk_raw[i][j] = (1.0 - delta_eff) * r_sync[i][j] + delta_eff * rho_bar
            else:
                r_shrunk_raw[i][j] = 0.0

    r_psd, min_corr_eig = _project_corr_psd(r_shrunk_raw, min_eigenvalue=min_eigenvalue)
    if not all(valid_var):
        for i in range(k):
            for j in range(k):
                if i != j and not (valid_var[i] and valid_var[j]):
                    r_psd[i][j] = 0.0
        eig_after, _ = _jacobi_eigen_symmetric(r_psd)
        min_corr_eig = min(eig_after) if eig_after else 0.0

    # Step 5: Reconstruct covariance D_sigma * R_psd * D_sigma (EXACT 1d EWMA vol on diagonal!)
    cov = [
        [vols_1d[i] * vols_1d[j] * r_psd[i][j] for j in range(k)]
        for i in range(k)
    ]
    cov_eigvals, _ = _jacobi_eigen_symmetric(cov)
    min_cov_eig = min(cov_eigvals) if cov_eigvals else 0.0

    return {
        "names": names,
        "cov": cov,
        "corr_shrunk": r_psd,
        "corr_5d_sync": r_sync,
        "vol_1d_ewma_daily": {names[i]: vols_1d[i] for i in range(k)},
        "vol_1d_ewma_ann_pct": {names[i]: round(vols_1d[i] * math.sqrt(252.0) * 100.0, 4) for i in range(k)},
        "delta_eff_star": round(delta_eff, 4),
        "rho_bar": round(rho_bar, 4),
        "sync_horizon": h,
        "vif_cov": round(vif_cov, 4),
        "t_1d": n,
        "t_5d": t_sync,
        "t_eff_cov": round(t_eff_cov, 3),
        "min_corr_eigenvalue": round(min_corr_eig, 6),
        "min_cov_eigenvalue": min_cov_eig,
        "is_psd": (min_corr_eig >= min_eigenvalue - 1e-9) and (min_cov_eig > 0.0),
    }


def ledoit_wolf_shrunk_cov(
    returns_by_asset: Mapping[str, Sequence[float]],
    *,
    shrinkage: float | None = None,
    ewma_lambda: float = 0.94,
    sync_horizon: int = 5,
    min_eigenvalue: float = 1e-4,
) -> tuple[list[str], list[list[float]]]:
    """Hybrid 1d-EWMA Vol + 5d-Sync Correlation-Shrunk Ledoit-Wolf Covariance (PSD, zero diagonal corruption)."""
    res = hybrid_lw_5dsync_cov(
        returns_by_asset,
        ewma_lambda=ewma_lambda,
        sync_horizon=sync_horizon,
        shrinkage=shrinkage,
        min_eigenvalue=min_eigenvalue,
    )
    return res["names"], res["cov"]


def _solve_capped_erc(
    names: Sequence[str],
    cov: Sequence[Sequence[float]],
    active_idx: Sequence[int],
    caps: Mapping[str, float],
    risk_budgets: Mapping[str, float] | None = None,
) -> list[float]:
    """Solve Risk-Budgeted Equal-Risk-Contribution via exact Spinu (2013) quadratic coordinate descent.

    At each coordinate `i`, solves:
        cov[i][i] * w_i^2 + (sum_{j != i} cov[i][j] * w_j) * w_i - b_i * lam = 0
    taking the unique positive root clamped to `[0, cap_i]` with monotone `lam` scaling so
    `sum(w) == 1.0` whenever `sum(caps) >= 1.0`. Handles negatively correlated hedge assets
    cleanly without stalling on negative marginal risk contributions.
    """
    k = len(names)
    w = [0.0] * k
    if not active_idx:
        return w

    # Normalize target risk budgets across active assets
    raw_budgets = [max(1e-6, float((risk_budgets or {}).get(names[i], 1.0))) for i in active_idx]
    b_sum = sum(raw_budgets)
    budgets = {idx: b / b_sum for idx, b in zip(active_idx, raw_budgets)}

    cap_map: dict[int, float] = {}
    for i in active_idx:
        c = caps.get(names[i])
        cap_map[i] = max(0.0, float(c)) if c is not None else 1.0

    # Check feasibility of caps
    cap_sum = sum(cap_map[i] for i in active_idx)
    if cap_sum <= 1e-12:
        return w
    if cap_sum <= 1.0 + 1e-12:
        # Over-constrained caps: fill every active asset to its exact upper cap (sum <= 1.0)
        for i in active_idx:
            w[i] = cap_map[i]
        return w

    # Initialize inverse-vol weights on active assets
    inv_vols = [1.0 / math.sqrt(max(cov[i][i], 1e-12)) for i in active_idx]
    s_iv = sum(inv_vols)
    for idx, iv in zip(active_idx, inv_vols):
        w[idx] = iv / s_iv

    def _project_capped_simplex() -> None:
        total = sum(w[i] for i in active_idx)
        if total > 0.0:
            for i in active_idx:
                w[i] /= total
        for _ in range(30):
            excess = 0.0
            uncapped: list[int] = []
            for i in active_idx:
                cap = cap_map[i]
                if w[i] > cap + 1e-12:
                    excess += w[i] - cap
                    w[i] = cap
                elif w[i] < cap - 1e-12:
                    uncapped.append(i)
            if excess <= 1e-12 or not uncapped:
                break
            s_u = sum(w[i] for i in uncapped)
            for i in uncapped:
                w[i] += excess * (w[i] / s_u if s_u > 0.0 else 1.0 / len(uncapped))

    _project_capped_simplex()

    sigma_w = [sum(cov[r][s] * w[s] for s in active_idx) for r in range(k)]
    port_var = sum(w[r] * sigma_w[r] for r in active_idx)
    if port_var <= 1e-18:
        return w
    lam = port_var

    # Exact Spinu (2013) quadratic coordinate descent with monotone KKT lambda scaling
    for _ in range(400):
        max_delta = 0.0
        for i in active_idx:
            diag = cov[i][i]
            if diag <= 1e-16:
                continue
            # c_i = sum_{j != i} cov[i][j] * w[j]
            c_i = sigma_w[i] - diag * w[i]
            target_rc = budgets[i] * lam
            if target_rc <= 0.0:
                continue
            disc = c_i * c_i + 4.0 * diag * target_rc
            sqrt_disc = math.sqrt(max(0.0, disc))
            if c_i >= 0.0:
                w_star = (2.0 * target_rc) / max(1e-18, c_i + sqrt_disc)
            else:
                w_star = (-c_i + sqrt_disc) / (2.0 * diag)
            w_new = min(max(0.0, w_star), cap_map[i])
            delta = w_new - w[i]
            if abs(delta) > 0.0:
                w[i] = w_new
                for r in active_idx:
                    sigma_w[r] += cov[r][i] * delta
                max_delta = max(max_delta, abs(delta))

        total = sum(w[i] for i in active_idx)
        if total <= 1e-12:
            break
        err = abs(total - 1.0)
        if max_delta < 1e-11 and err < 1e-10:
            break

        uncapped = [i for i in active_idx if w[i] < cap_map[i] - 1e-9]
        if total > 1.0 + 1e-12 and not uncapped:
            ratio = 1.0 / total
        elif uncapped:
            capped_sum = sum(w[i] for i in active_idx if i not in uncapped)
            rem = max(1e-12, 1.0 - capped_sum)
            u_sum = sum(w[i] for i in uncapped)
            ratio = (rem / u_sum) if u_sum > 1e-12 else (1.0 / total)
        else:
            ratio = 1.0 / total
        lam *= max(0.1, min(10.0, ratio ** 1.5))
        lam = max(1e-24, min(1e6, lam))

    # Final cap-preserving normalization for any tiny residual < 1e-9
    total = sum(w[i] for i in active_idx)
    if total > 0.0 and abs(total - 1.0) > 1e-12:
        uncapped = [i for i in active_idx if w[i] < cap_map[i] - 1e-9]
        if uncapped:
            capped_sum = sum(w[i] for i in active_idx if i not in uncapped)
            rem = max(0.0, 1.0 - capped_sum)
            u_sum = sum(w[i] for i in uncapped)
            if u_sum > 0.0:
                for i in uncapped:
                    w[i] = min(cap_map[i], w[i] * (rem / u_sum))
        if abs(sum(w[i] for i in active_idx) - 1.0) > 1e-9:
            _project_capped_simplex()
    return w


def _hrp_agglomerative_order(
    corr_matrix: Sequence[Sequence[float]],
    *,
    linkage: str = "average",
) -> list[int]:
    """Pure-stdlib correlation-distance agglomerative clustering & quasi-diagonal seriation."""
    k = len(corr_matrix)
    if k <= 1:
        return list(range(k))
    if linkage not in ("single", "average"):
        raise ValueError(f"Unsupported HRP linkage {linkage!r}; expected 'single' or 'average'")

    # Correlation distance d_ij = sqrt(0.5 * (1 - rho_ij))
    dist = [
        [
            0.0 if i == j else math.sqrt(max(0.0, 0.5 * (1.0 - max(-1.0, min(1.0, float(corr_matrix[i][j]))))))
            for j in range(k)
        ]
        for i in range(k)
    ]

    # Active clusters: list of (leaf_indices, tree_node)
    clusters: list[tuple[list[int], Any]] = [([i], i) for i in range(k)]

    def _cluster_dist(c1: list[int], c2: list[int]) -> float:
        if linkage == "single":
            return min(dist[a][b] for a in c1 for b in c2)
        return sum(dist[a][b] for a in c1 for b in c2) / float(len(c1) * len(c2))

    while len(clusters) > 1:
        best_i, best_j, best_d = 0, 1, float("inf")
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                d_ij = _cluster_dist(clusters[i][0], clusters[j][0])
                if d_ij < best_d - 1e-15:
                    best_d = d_ij
                    best_i, best_j = i, j
        left_leaves, left_tree = clusters[best_i]
        right_leaves, right_tree = clusters[best_j]
        merged = (left_leaves + right_leaves, (left_tree, right_tree))
        # Replace best_i with merged and pop best_j (best_j > best_i)
        clusters[best_i] = merged
        clusters.pop(best_j)

    def _flatten(node: Any) -> list[int]:
        if isinstance(node, int):
            return [node]
        return _flatten(node[0]) + _flatten(node[1])

    return _flatten(clusters[0][1])


def _hrp_inverse_variance_bisection(
    cov_matrix: Sequence[Sequence[float]],
    ordered_idx: Sequence[int],
    risk_budgets: Sequence[float] | None = None,
) -> list[float]:
    """Pure-stdlib Lopez de Prado (2016) recursive bisection with inverse-variance cluster weights.

    When `risk_budgets` is provided, weights intra-cluster inverse-variance and cluster splits
    cleanly by `b_i` while reducing identically to standard HRP under uniform budgets.
    """
    k = len(cov_matrix)
    if k == 0:
        return []
    if k == 1:
        return [1.0]

    budgets = [max(1e-6, float(b)) for b in risk_budgets] if risk_budgets is not None else None
    weights = [1.0] * k

    def _cluster_var(indices: Sequence[int]) -> float:
        if budgets is None:
            inv_vars = [1.0 / max(float(cov_matrix[i][i]), 1e-12) for i in indices]
        else:
            inv_vars = [budgets[i] / max(float(cov_matrix[i][i]), 1e-12) for i in indices]
        s_iv = sum(inv_vars)
        w_iv = [v / s_iv for v in inv_vars]
        var = 0.0
        for a_pos, ia in enumerate(indices):
            for b_pos, ib in enumerate(indices):
                var += w_iv[a_pos] * float(cov_matrix[ia][ib]) * w_iv[b_pos]
        return max(var, 1e-16)

    queue: list[list[int]] = [list(ordered_idx)]
    while queue:
        cluster = queue.pop(0)
        if len(cluster) <= 1:
            continue
        mid = len(cluster) // 2
        left = cluster[:mid]
        right = cluster[mid:]
        v_left = _cluster_var(left)
        v_right = _cluster_var(right)
        if budgets is None:
            alpha = v_right / max(1e-18, v_left + v_right)
        else:
            b_left = sum(budgets[i] for i in left) / len(left)
            b_right = sum(budgets[j] for j in right) / len(right)
            inv_left = b_left / v_left
            inv_right = b_right / v_right
            alpha = inv_left / max(1e-18, inv_left + inv_right)
        for i in left:
            weights[i] *= alpha
        for j in right:
            weights[j] *= (1.0 - alpha)
        if len(left) > 1:
            queue.append(left)
        if len(right) > 1:
            queue.append(right)

    total = sum(weights)
    return [w / total for w in weights] if total > 0.0 else [1.0 / k] * k


def erc_hrp_blend_weights(
    cov_matrix: Sequence[Sequence[float]],
    asset_names: Sequence[str],
    *,
    erc_weight: float = 0.5,
    caps: Mapping[str, float] | None = None,
    risk_budgets: Mapping[str, float] | None = None,
    linkage: str = "average",
) -> dict[str, Any]:
    """Blend Equal Risk Contribution (ERC) + stabilized Hierarchical Risk Parity (HRP).

    Default `erc_weight=0.5` computes 50% Spinu (2013) ERC + 50% Lopez de Prado (2016)
    average-linkage HRP on `cov_matrix`, guaranteeing `sum(weights) == 1.0` when caps permit.
    Validates symmetry and positive semi-definiteness of `cov_matrix`, enforces upper caps
    under all `cap_sum` regimes, and optionally forwards `risk_budgets` to both ERC and HRP.
    """
    names = [str(n) for n in asset_names]
    k = len(names)
    if k == 0 or len(cov_matrix) != k or any(len(row) != k for row in cov_matrix):
        raise ValueError("cov_matrix must be a non-empty square matrix matching asset_names")
    lam_erc = float(erc_weight)
    if not (math.isfinite(lam_erc) and 0.0 <= lam_erc <= 1.0):
        raise ValueError(f"erc_weight must be finite in [0.0, 1.0], got {erc_weight!r}")

    cov = [[float(cov_matrix[i][j]) for j in range(k)] for i in range(k)]
    if any(not math.isfinite(cov[i][j]) for i in range(k) for j in range(k)):
        raise ValueError("cov_matrix entries must be finite")
    for i in range(k):
        for j in range(i + 1, k):
            if abs(cov[i][j] - cov[j][i]) > 1e-8 * max(1.0, abs(cov[i][j]), abs(cov[j][i])):
                raise ValueError(
                    f"cov_matrix must be symmetric (cov[{i}][{j}]={cov[i][j]} != cov[{j}][{i}]={cov[j][i]})"
                )
    if any(cov[i][i] <= 0.0 for i in range(k)):
        raise ValueError("cov_matrix diagonal variances must be strictly positive")
    eigvals, _ = _jacobi_eigen_symmetric(cov)
    max_diag = max(cov[i][i] for i in range(k))
    if eigvals and min(eigvals) < -1e-10 * max(1.0, max_diag):
        raise ValueError(
            f"cov_matrix must be positive semi-definite (min eigenvalue={min(eigvals):.6g})"
        )
    if risk_budgets is not None:
        for nm, val in risk_budgets.items():
            fv = float(val)
            if not math.isfinite(fv) or fv < 0.0:
                raise ValueError(f"risk_budgets[{nm!r}] must be finite and non-negative, got {val!r}")

    # Correlation matrix for HRP distance
    stds = [math.sqrt(cov[i][i]) for i in range(k)]
    corr = [
        [
            1.0 if i == j else max(-1.0, min(1.0, cov[i][j] / (stds[i] * stds[j])))
            for j in range(k)
        ]
        for i in range(k)
    ]

    cap_map = {str(nm): max(0.0, float(v)) for nm, v in (caps or {}).items()}
    active_idx = [i for i in range(k) if cap_map.get(names[i], 1.0) > 0.0]
    if not active_idx:
        zero_map = {n: 0.0 for n in names}
        return {
            "weights": zero_map,
            "erc_weights": dict(zero_map),
            "hrp_weights": dict(zero_map),
            "hrp_order": list(names),
            "erc_weight": lam_erc,
            "hrp_weight": 1.0 - lam_erc,
            "linkage": linkage,
            "portfolio_var": 0.0,
            "risk_contributions_pct": dict(zero_map),
        }

    # 1. ERC component on active assets
    w_erc = _solve_capped_erc(names, cov, active_idx, cap_map, risk_budgets=risk_budgets)

    # 2. Stabilized HRP component on active submatrix
    sub_corr = [[corr[i][j] for j in active_idx] for i in active_idx]
    sub_cov = [[cov[i][j] for j in active_idx] for i in active_idx]
    sub_budgets = (
        [max(1e-6, float(risk_budgets.get(names[i], 1.0))) for i in active_idx]
        if risk_budgets is not None
        else None
    )
    order_sub = _hrp_agglomerative_order(sub_corr, linkage=linkage)
    w_hrp_sub = _hrp_inverse_variance_bisection(sub_cov, order_sub, risk_budgets=sub_budgets)
    w_hrp = [0.0] * k
    for pos, orig_i in enumerate(active_idx):
        w_hrp[orig_i] = w_hrp_sub[pos]

    # Enforce optional caps on HRP component across ALL cap_sum regimes (matching _solve_capped_erc)
    if cap_map:
        cap_sum = sum(cap_map.get(names[i], 1.0) for i in active_idx)
        if cap_sum <= 1.0 + 1e-12:
            for i in active_idx:
                w_hrp[i] = cap_map.get(names[i], 1.0)
        else:
            for _ in range(30):
                excess = 0.0
                uncapped: list[int] = []
                for i in active_idx:
                    c_i = cap_map.get(names[i], 1.0)
                    if w_hrp[i] > c_i + 1e-12:
                        excess += w_hrp[i] - c_i
                        w_hrp[i] = c_i
                    elif w_hrp[i] < c_i - 1e-12:
                        uncapped.append(i)
                if excess <= 1e-12 or not uncapped:
                    break
                s_u = sum(w_hrp[i] for i in uncapped)
                for i in uncapped:
                    w_hrp[i] += excess * (w_hrp[i] / s_u if s_u > 0.0 else 1.0 / len(uncapped))

    # 3. Blend ERC + HRP and normalize cleanly to exact sum == 1.0 (when feasible)
    w_blend = [lam_erc * w_erc[i] + (1.0 - lam_erc) * w_hrp[i] for i in range(k)]
    s_blend = sum(w_blend)
    cap_sum_active = sum(cap_map.get(names[i], 1.0) for i in active_idx)
    if s_blend > 0.0 and cap_sum_active >= 1.0 - 1e-12:
        w_blend = [w / s_blend for w in w_blend]

    sigma_w = [sum(cov[i][j] * w_blend[j] for j in range(k)) for i in range(k)]
    port_var = max(0.0, sum(w_blend[i] * sigma_w[i] for i in range(k)))
    rc = {
        names[i]: round((w_blend[i] * sigma_w[i] / port_var) * 100.0, 2) if port_var > 1e-16 else 0.0
        for i in range(k)
    }

    return {
        "weights": {names[i]: w_blend[i] for i in range(k)},
        "erc_weights": {names[i]: w_erc[i] for i in range(k)},
        "hrp_weights": {names[i]: w_hrp[i] for i in range(k)},
        "hrp_order": [names[active_idx[idx]] for idx in order_sub],
        "erc_weight": lam_erc,
        "hrp_weight": 1.0 - lam_erc,
        "linkage": linkage,
        "portfolio_var": port_var,
        "risk_contributions_pct": rc,
    }


def shreve_soner_no_trade_bands(
    target_weights: Mapping[str, float],
    vol_vec: Mapping[str, float] | Sequence[float],
    *,
    cost_bps: float = 25.0,
    risk_aversion: float = 3.0,
    min_band: float = 0.001,
    max_band: float = 0.25,
) -> dict[str, dict[str, float]]:
    """Shreve-Soner (1994) cube-root asymptotic no-trade rebalancing bands.

    Half-width formula:
        delta_i = (3 * c * w_i^2 * (1 - w_i)^2 / (4 * gamma * sigma_i^2))^(1/3)
    where `c = cost_bps / 10000`, `gamma = risk_aversion`, and `sigma_i` is annualized
    volatility in decimal units (e.g. 0.15 for 15%). Clamped cleanly to `[min_band, max_band]`
    when `0 < w_i < 1` and `cost_bps > 0`; strictly `0.0` when `w_i <= 0`, `w_i >= 1`, or `cost_bps == 0`.
    """
    c = float(cost_bps) / 10000.0
    gamma = float(risk_aversion)
    if not (math.isfinite(c) and c >= 0.0):
        raise ValueError(f"cost_bps must be finite and non-negative, got {cost_bps!r}")
    if not (math.isfinite(gamma) and gamma > 0.0):
        raise ValueError(f"risk_aversion must be finite and strictly positive, got {risk_aversion!r}")

    names = list(target_weights.keys())
    if isinstance(vol_vec, Mapping):
        vols = {k: float(vol_vec[k]) for k in names}
    else:
        if len(vol_vec) != len(names):
            raise ValueError("Sequence vol_vec length must match target_weights")
        vols = {k: float(v) for k, v in zip(names, vol_vec)}

    bands: dict[str, dict[str, float]] = {}
    for name in names:
        w = float(target_weights[name])
        sig = vols[name]
        if not (math.isfinite(w) and 0.0 <= w <= 1.0):
            raise ValueError(f"target weight for {name!r} must be finite in [0, 1], got {w!r}")
        if not (math.isfinite(sig) and sig > 0.0):
            raise ValueError(f"volatility for {name!r} must be finite and positive, got {sig!r}")

        if c <= 0.0 or w <= 0.0 or w >= 1.0:
            raw_delta = 0.0
            delta = 0.0
        else:
            ratio = (3.0 * c * (w * w) * ((1.0 - w) ** 2)) / (4.0 * gamma * (sig * sig))
            raw_delta = ratio ** (1.0 / 3.0)
            delta = max(float(min_band), min(float(max_band), raw_delta))

        bands[name] = {
            "target": w,
            "raw_half_width": raw_delta,
            "half_width": delta,
            "lower": max(0.0, w - delta),
            "upper": min(1.0, w + delta),
            "sigma": sig,
        }
    return bands


def rebalance_with_cashflow_first(
    current_weights: Mapping[str, float],
    target_weights: Mapping[str, float],
    bands: Mapping[str, float | Mapping[str, float]],
    *,
    net_cashflow_pct: float = 0.0,
) -> dict[str, Any]:
    """Cash-flow-first band rebalancing: deploy new inflows to most underweight assets first,
    then trade ONLY breached assets back to their Shreve-Soner band boundary.

    `net_cashflow_pct` is expressed in percent of current portfolio value (e.g. `10.0` = +10% new cash
    inflow, `-5.0` = -5% withdrawal). Guarantees `sum(new_weights.values()) == 1.0`.
    """
    assets = list(dict.fromkeys([*target_weights.keys(), *current_weights.keys()]))
    if not assets:
        raise ValueError("Portfolio must contain at least one asset")
    cf = float(net_cashflow_pct) / 100.0
    if not math.isfinite(cf) or cf <= -0.99:
        raise ValueError(f"net_cashflow_pct must be finite and > -99%, got {net_cashflow_pct!r}")

    w_cur = {a: max(0.0, float(current_weights.get(a, 0.0))) for a in assets}
    s_cur = sum(w_cur.values())
    if s_cur <= 1e-12:
        raise ValueError("current_weights must sum to a positive value")
    w_cur = {a: w / s_cur for a, w in w_cur.items()}

    w_tgt = {a: max(0.0, float(target_weights.get(a, 0.0))) for a in assets}
    s_tgt = sum(w_tgt.values())
    if s_tgt <= 1e-12:
        raise ValueError("target_weights must sum to a positive value")
    w_tgt = {a: w / s_tgt for a, w in w_tgt.items()}

    # Parse bands: accept either {asset: half_width} or {asset: {"lower": ..., "upper": ..., "half_width": ...}}
    lower: dict[str, float] = {}
    upper: dict[str, float] = {}
    for a in assets:
        spec = bands.get(a, 0.0)
        if isinstance(spec, Mapping):
            hw = float(spec.get("half_width", 0.0))
            lower[a] = max(0.0, float(spec.get("lower", w_tgt[a] - hw)))
            upper[a] = min(1.0, float(spec.get("upper", w_tgt[a] + hw)))
        else:
            hw = max(0.0, float(spec))
            lower[a] = max(0.0, w_tgt[a] - hw)
            upper[a] = min(1.0, w_tgt[a] + hw)

    # Step 1: Dilute/scale pre-trade weights by cashflow and route cashflow to most underweight/overweight first
    scale = 1.0 + cf
    w_diluted = {a: w_cur[a] / scale for a in assets}
    cashflow_allocated = {a: 0.0 for a in assets}
    w_after_cf = dict(w_diluted)

    if cf > 1e-12:
        cash_avail = cf / scale  # fraction of post-inflow NAV
        # Priority order: largest underweight deficit (target - current_diluted) first
        underweight = sorted(
            [a for a in assets if w_tgt[a] > w_after_cf[a] + 1e-12],
            key=lambda a: (w_tgt[a] - w_after_cf[a]),
            reverse=True,
        )
        for a in underweight:
            if cash_avail <= 1e-12:
                break
            need = w_tgt[a] - w_after_cf[a]
            add = min(cash_avail, need)
            w_after_cf[a] += add
            cashflow_allocated[a] += add
            cash_avail -= add
        if cash_avail > 1e-12:
            # All deficits filled: distribute residual cash proportionally to targets
            for a in assets:
                add = cash_avail * w_tgt[a]
                w_after_cf[a] += add
                cashflow_allocated[a] += add
    elif cf < -1e-12:
        cash_needed = (-cf) / scale
        # Fund withdrawal from most overweight assets first (cannot withdraw more than held)
        overweight = sorted(
            [a for a in assets if w_after_cf[a] > w_tgt[a] + 1e-12],
            key=lambda a: (w_after_cf[a] - w_tgt[a]),
            reverse=True,
        )
        for a in overweight:
            if cash_needed <= 1e-12:
                break
            excess = min(w_after_cf[a], w_after_cf[a] - w_tgt[a])
            take = min(cash_needed, excess)
            w_after_cf[a] -= take
            cashflow_allocated[a] -= take
            cash_needed -= take
        if cash_needed > 1e-12:
            rem_total = sum(w_after_cf.values())
            for a in assets:
                take = min(w_after_cf[a], cash_needed * (w_after_cf[a] / max(1e-12, rem_total)))
                w_after_cf[a] -= take
                cashflow_allocated[a] -= take

    # Step 2: Check Shreve-Soner no-trade bands and trade ONLY breached assets back to boundary
    w_new = dict(w_after_cf)
    breached: list[str] = []
    for a in assets:
        if w_new[a] > upper[a] + 1e-12:
            breached.append(a)
            w_new[a] = upper[a]
        elif w_new[a] < lower[a] - 1e-12:
            breached.append(a)
            w_new[a] = lower[a]

    # Step 3: Self-financing budget balance (sum(w_new) == 1.0) by moving residual into most underweight/overweight
    # while staying within bands (or relaxing toward target if needed)
    for _ in range(10):
        residual = 1.0 - sum(w_new.values())
        if abs(residual) <= 1e-12:
            break
        if residual > 0.0:
            # Excess proceeds from trimming overweight breaches -> buy most underweight assets up to their upper band/target
            cands = sorted(
                [a for a in assets if w_tgt[a] > 0.0 and w_new[a] < upper[a] - 1e-12],
                key=lambda a: (w_tgt[a] - w_new[a]),
                reverse=True,
            )
            if not cands:
                cands = [a for a in assets if w_tgt[a] > 0.0]
            for a in cands:
                if residual <= 1e-12:
                    break
                room = max(0.0, (w_tgt[a] if w_new[a] < w_tgt[a] else upper[a]) - w_new[a])
                if room <= 1e-12:
                    room = max(0.0, upper[a] - w_new[a])
                add = min(residual, room) if room > 1e-12 else residual
                w_new[a] += add
                residual -= add
        else:
            need_sell = -residual
            # Cash needed for buying underweight breaches -> trim most overweight assets down to their lower band/target
            cands = sorted(
                [a for a in assets if w_new[a] > lower[a] + 1e-12],
                key=lambda a: (w_new[a] - w_tgt[a]),
                reverse=True,
            )
            if not cands:
                cands = [a for a in assets if w_new[a] > 1e-12]
            for a in cands:
                if need_sell <= 1e-12:
                    break
                room = max(0.0, w_new[a] - (w_tgt[a] if w_new[a] > w_tgt[a] else lower[a]))
                if room <= 1e-12:
                    room = max(0.0, w_new[a] - lower[a])
                take = min(need_sell, room) if room > 1e-12 else min(need_sell, w_new[a])
                w_new[a] -= take
                need_sell -= take

    # Exact final normalization guard
    s_new = sum(w_new.values())
    if s_new > 0.0 and abs(s_new - 1.0) > 1e-12:
        w_new = {a: w / s_new for a, w in w_new.items()}

    rebalance_trades = {a: w_new[a] - w_after_cf[a] for a in assets}
    total_trades = {a: w_new[a] - w_diluted[a] for a in assets}
    rebalance_turnover = 0.5 * sum(abs(v) for v in rebalance_trades.values())
    full_rebalance_turnover = 0.5 * sum(abs(w_tgt[a] - w_after_cf[a]) for a in assets)
    naive_pre_cf_turnover = 0.5 * sum(abs(w_tgt[a] - w_cur[a]) for a in assets)

    return {
        "new_weights": w_new,
        "post_cashflow_pre_rebalance_weights": w_after_cf,
        "cashflow_allocated": cashflow_allocated,
        "rebalance_trades": rebalance_trades,
        "total_trades": total_trades,
        "breached_assets": breached,
        "rebalance_turnover": rebalance_turnover,
        "full_rebalance_turnover": full_rebalance_turnover,
        "naive_pre_cf_turnover": naive_pre_cf_turnover,
        "turnover_saved": max(0.0, full_rebalance_turnover - rebalance_turnover),
        "turnover_saved_vs_naive": max(0.0, naive_pre_cf_turnover - rebalance_turnover),
        "net_cashflow_pct": float(net_cashflow_pct),
    }


def risk_parity_allocate(
    returns_by_asset: Mapping[str, Sequence[float]],
    *,
    gold_locked: bool = False,
    gold_keys: Sequence[str] = DEFAULT_GOLD_KEYS,
    max_weights: Mapping[str, float] | None = None,
    risk_budgets: Mapping[str, float] | None = None,
    shrinkage: float | None = None,
    ewma_lambda: float = 0.94,
    sync_horizon: int = 5,
    stage1_method: str = "erc",
    erc_weight: float = 0.5,
) -> dict[str, Any]:
    """Equal-Risk-Contribution (ERC) or ERC/HRP blend allocator on Hybrid LW-5dSync covariance with strict Gold red-light mutex."""
    if stage1_method not in ("erc", "erc_hrp"):
        raise ValueError(f"Unsupported stage1_method {stage1_method!r}; expected 'erc' or 'erc_hrp'")
    cov_info = hybrid_lw_5dsync_cov(
        returns_by_asset,
        ewma_lambda=ewma_lambda,
        sync_horizon=sync_horizon,
        shrinkage=shrinkage,
    )
    names, cov = cov_info["names"], cov_info["cov"]
    k = len(names)
    if k == 0:
        return {"weights": {}, "risk_contributions_pct": {}, "portfolio_ann_vol_pct": 0.0}

    gold_set = {g.lower() for g in gold_keys}
    caps = {str(k_name): max(0.0, float(v)) for k_name, v in (max_weights or {}).items()}
    active_idx = [
        i
        for i, name in enumerate(names)
        if not (gold_locked and name.lower() in gold_set) and caps.get(name, 1.0) > 0.0
    ]
    if not active_idx:
        return {
            "weights": {n: 0.0 for n in names},
            "risk_contributions_pct": {n: 0.0 for n in names},
            "portfolio_ann_vol_pct": 0.0,
            "gold_locked_enforced": gold_locked,
            "covariance_diagnostics": {
                "delta_eff_star": cov_info["delta_eff_star"],
                "vif_cov": cov_info["vif_cov"],
                "t_eff_cov": cov_info["t_eff_cov"],
                "min_corr_eigenvalue": cov_info["min_corr_eigenvalue"],
                "is_psd": cov_info["is_psd"],
            },
        }

    if stage1_method == "erc_hrp":
        active_caps = {
            name: (0.0 if (gold_locked and name.lower() in gold_set) else caps.get(name, 1.0))
            for name in names
        }
        blend = erc_hrp_blend_weights(
            cov,
            names,
            erc_weight=erc_weight,
            caps=active_caps,
            risk_budgets=risk_budgets,
        )
        w = [blend["weights"][name] for name in names]
    else:
        w = _solve_capped_erc(names, cov, active_idx, caps, risk_budgets=risk_budgets)
    sigma_w = [sum(cov[i][j] * w[j] for j in range(k)) for i in range(k)]
    port_var = max(0.0, sum(w[i] * sigma_w[i] for i in range(k)))
    rc = {
        names[i]: round((w[i] * sigma_w[i] / port_var) * 100.0, 2) if port_var > 1e-16 else 0.0
        for i in range(k)
    }
    return {
        "weights": {names[i]: round(w[i], 4) for i in range(k)},
        "risk_contributions_pct": rc,
        "portfolio_ann_vol_pct": round(math.sqrt(port_var * 252.0) * 100.0, 2),
        "gold_locked_enforced": gold_locked,
        "covariance_diagnostics": {
            "delta_eff_star": cov_info["delta_eff_star"],
            "rho_bar": cov_info["rho_bar"],
            "sync_horizon": cov_info["sync_horizon"],
            "vif_cov": cov_info["vif_cov"],
            "t_eff_cov": cov_info["t_eff_cov"],
            "min_corr_eigenvalue": cov_info["min_corr_eigenvalue"],
            "is_psd": cov_info["is_psd"],
            "vol_1d_ewma_ann_pct": cov_info["vol_1d_ewma_ann_pct"],
        },
    }


def two_stage_rmb_all_weather(
    returns_by_asset: Mapping[str, Sequence[float]],
    *,
    fsci_regime: str = "green_normal_diversification",
    target_ann_vol_pct: float = 6.0,
    gold_locked: bool = False,
    gold_dual_track_cap_pct: float | None = None,
    gold_max_weight: float = 0.15,
    cgb_30y_max_weight: float = 0.35,
    safe_reserve_keys: Sequence[str] | None = None,
    cgb_30y_keys: Sequence[str] | None = None,
    gold_keys: Sequence[str] = DEFAULT_GOLD_KEYS,
    safe_reserve_split: Mapping[str, float] | None = None,
    stock_bond_fire_regime: bool = False,
    risk_budgets: Mapping[str, float] | None = None,
    max_weights: Mapping[str, float] | None = None,
    shrinkage: float | None = None,
    ewma_lambda: float = 0.94,
    sync_horizon: int = 5,
    stage1_method: str = "erc",
    erc_weight: float = 0.5,
) -> dict[str, Any]:
    """Two-Stage Core-Reserve RMB All-Weather Allocator (W2-05).

    Solves BOTH unlevered ERC traps (`511360` stealing 91.8% and `511260` stealing 82.4%)
    AND eliminates 100%-equity red-light allocations:
      - Stage 1 (Risky Growth & Duration Sleeve):
          CN_A, HK_HSI, US_SPX, JP_TPX, EU_DAX, GOLD (capped by Dual-Track <= 15%, or 0% if
          `gold_locked=True`), and 30Y CGB `511090` (capped <= 35%), explicitly EXCLUDING
          ultra-low-vol `511360` and `511260` -> balanced Risk-Budgeted ERC (~7%-9% sleeve vol).
      - Stage 2 (Safe Reserve Sleeve: `511260` 10Y CGB + `511360`/MMF):
          alpha_risky = min(1, (sigma_target / sigma_Stage1) * m_FSCI)
          with m_FSCI in {1.0 (Green), 0.75 (Amber), 0.50 (Red)};
          safe_reserve = 1 - alpha_risky.
    """
    safe_set = {k.lower() for k in (safe_reserve_keys if safe_reserve_keys is not None else DEFAULT_SAFE_RESERVE_KEYS)}
    cgb30_set = {k.lower() for k in (cgb_30y_keys if cgb_30y_keys is not None else DEFAULT_30Y_CGB_KEYS)}
    gold_set = {k.lower() for k in gold_keys}

    # Partition input return series into Stage 1 risky sleeve vs excluded Stage 2 safe reserves
    stage1_returns: dict[str, Sequence[float]] = {}
    excluded_safe_returns: dict[str, Sequence[float]] = {}
    for name, series in returns_by_asset.items():
        if name.lower() in safe_set:
            excluded_safe_returns[name] = series
        else:
            stage1_returns[name] = series

    if not stage1_returns:
        raise ValueError("Stage 1 risky sleeve has no eligible assets after excluding safe reserves")

    # Build Stage 1 per-asset weight caps
    stage1_caps: dict[str, float] = {k: max(0.0, float(v)) for k, v in (max_weights or {}).items()}
    effective_gold_cap = 0.0 if gold_locked else max(0.0, min(0.15, float(gold_max_weight)))
    if not gold_locked and gold_dual_track_cap_pct is not None:
        effective_gold_cap = max(0.0, min(effective_gold_cap, float(gold_dual_track_cap_pct) / 100.0))

    for name in stage1_returns:
        low = name.lower()
        if low in gold_set:
            stage1_caps[name] = min(stage1_caps.get(name, 1.0), effective_gold_cap)
        elif low in cgb30_set:
            stage1_caps[name] = min(stage1_caps.get(name, 1.0), max(0.0, float(cgb_30y_max_weight)))

    # Stage 1: Balanced Risk-Budgeted ERC on Hybrid LW-5dSync covariance
    stage1_cov_info = hybrid_lw_5dsync_cov(
        stage1_returns,
        ewma_lambda=ewma_lambda,
        sync_horizon=sync_horizon,
        shrinkage=shrinkage,
    )
    s1_names, s1_cov = stage1_cov_info["names"], stage1_cov_info["cov"]
    s1_active = [
        i
        for i, name in enumerate(s1_names)
        if not (gold_locked and name.lower() in gold_set) and stage1_caps.get(name, 1.0) > 0.0
    ]
    if not s1_active:
        raise ValueError("Stage 1 risky sleeve has no active assets after applying gold lock and caps")

    if stage1_method == "erc_hrp":
        active_caps = {
            name: (0.0 if (gold_locked and name.lower() in gold_set) else stage1_caps.get(name, 1.0))
            for name in s1_names
        }
        blend = erc_hrp_blend_weights(
            s1_cov, s1_names, erc_weight=erc_weight, caps=active_caps, risk_budgets=risk_budgets
        )
        w_s1 = [blend["weights"][name] for name in s1_names]
    elif stage1_method == "erc":
        w_s1 = _solve_capped_erc(s1_names, s1_cov, s1_active, stage1_caps, risk_budgets=risk_budgets)
    else:
        raise ValueError(f"Unsupported stage1_method {stage1_method!r}; expected 'erc' or 'erc_hrp'")
    k1 = len(s1_names)
    s1_sigma_w = [sum(s1_cov[i][j] * w_s1[j] for j in range(k1)) for i in range(k1)]
    s1_var_daily = max(0.0, sum(w_s1[i] * s1_sigma_w[i] for i in range(k1)))
    s1_ann_vol = math.sqrt(s1_var_daily * 252.0)  # decimal, e.g. 0.082 for 8.2%
    s1_ann_vol_pct = s1_ann_vol * 100.0
    s1_rc = {
        s1_names[i]: round((w_s1[i] * s1_sigma_w[i] / s1_var_daily) * 100.0, 2) if s1_var_daily > 1e-16 else 0.0
        for i in range(k1)
    }

    # Stage 2: Regime-bounded volatility-targeted Core-Reserve scaling modulated by FSCI regime
    regime_key = str(fsci_regime or "green_normal_diversification").strip().lower()
    m_fsci = FSCI_REGIME_MULTIPLIERS.get(regime_key, 0.75)
    sigma_target = max(0.005, float(target_ann_vol_pct) / 100.0)
    s1_sum = sum(w_s1)
    alpha_max = min(0.85, m_fsci)
    alpha_min = 0.15 if m_fsci >= 0.75 else 0.10
    if s1_sum <= 1e-9:
        alpha_risky = 0.0
    else:
        raw_alpha = (sigma_target / max(s1_ann_vol, 1e-6)) * m_fsci
        alpha_risky = max(alpha_min, min(alpha_max, raw_alpha))
    effective_risky_weight = alpha_risky * s1_sum
    alpha_safe = max(0.0, 1.0 - effective_risky_weight)

    # Determine Stage 2 Safe Reserve split (`511260` 10Y CGB + `511360` Short-Bond/MMF)
    if safe_reserve_split:
        raw_split = {str(k): max(0.0, float(v)) for k, v in safe_reserve_split.items()}
        sp_sum = sum(raw_split.values())
        if sp_sum <= 0.0:
            raise ValueError("safe_reserve_split must sum to a positive value")
        split_norm = {k: v / sp_sum for k, v in raw_split.items()}
    else:
        # Preserve caller's 511260/511360 key names if present in `returns_by_asset`, else canonical names
        key_10y = next((k for k in excluded_safe_returns if "511260" in k.lower() or "10y" in k.lower()), "cn_10y_cgb_511260")
        key_mmf = next((k for k in excluded_safe_returns if "511360" in k.lower() or "mmf" in k.lower() or "cash" in k.lower()), "cn_mmf_511360")
        if key_10y == key_mmf:
            key_10y, key_mmf = "cn_10y_cgb_511260", "cn_mmf_511360"
        if m_fsci <= 0.50:
            w_10y_share = 0.35
        elif m_fsci <= 0.75 or stock_bond_fire_regime:
            w_10y_share = 0.50
        else:
            w_10y_share = 0.60
        split_norm = {key_10y: w_10y_share, key_mmf: 1.0 - w_10y_share}

    # Combine Stage 1 + Stage 2 into final portfolio weights summing to 1.0
    final_weights_raw: dict[str, float] = {}
    for i, name in enumerate(s1_names):
        final_weights_raw[name] = alpha_risky * w_s1[i]
    for sr_key, share in split_norm.items():
        final_weights_raw[sr_key] = final_weights_raw.get(sr_key, 0.0) + alpha_safe * share

    # Compute exact combined portfolio volatility & risk contributions
    all_available_returns = {**stage1_returns, **{k: v for k, v in excluded_safe_returns.items() if k in final_weights_raw}}
    if set(final_weights_raw).issubset(all_available_returns):
        full_cov_info = hybrid_lw_5dsync_cov(
            {k: all_available_returns[k] for k in final_weights_raw},
            ewma_lambda=ewma_lambda,
            sync_horizon=sync_horizon,
            shrinkage=shrinkage,
        )
        f_names, f_cov = full_cov_info["names"], full_cov_info["cov"]
        wf = [final_weights_raw[name] for name in f_names]
        f_sigma_w = [sum(f_cov[i][j] * wf[j] for j in range(len(f_names))) for i in range(len(f_names))]
        port_var_daily = max(0.0, sum(wf[i] * f_sigma_w[i] for i in range(len(f_names))))
        final_rc = {
            f_names[i]: round((wf[i] * f_sigma_w[i] / port_var_daily) * 100.0, 2) if port_var_daily > 1e-16 else 0.0
            for i in range(len(f_names))
        }
    else:
        # Stage 1 covariance + conservative independent low-vol variance for non-supplied safe reserves
        safe_var_daily = 0.0
        safe_var_by_key: dict[str, float] = {}
        for sr_key, share in split_norm.items():
            w_sr = alpha_safe * share
            ann_v = _FALLBACK_SAFE_RESERVE_ANN_VOL.get(sr_key.lower(), 0.005)
            v_contrib = (w_sr ** 2) * ((ann_v ** 2) / 252.0)
            safe_var_by_key[sr_key] = v_contrib
            safe_var_daily += v_contrib
        port_var_daily = (alpha_risky ** 2) * s1_var_daily + safe_var_daily
        final_rc = {}
        for i, name in enumerate(s1_names):
            rc_num = (alpha_risky ** 2) * w_s1[i] * s1_sigma_w[i]
            final_rc[name] = round((rc_num / port_var_daily) * 100.0, 2) if port_var_daily > 1e-16 else 0.0
        for sr_key, v_contrib in safe_var_by_key.items():
            final_rc[sr_key] = round((v_contrib / port_var_daily) * 100.0, 2) if port_var_daily > 1e-16 else 0.0

    # Round weights cleanly while keeping exact sum == 1.0000 and gold == 0.0 when locked
    final_weights = {k: round(v, 4) for k, v in final_weights_raw.items()}
    if gold_locked:
        for k in list(final_weights):
            if k.lower() in gold_set:
                final_weights[k] = 0.0
    rounding_drift = round(1.0 - sum(final_weights.values()), 4)
    if abs(rounding_drift) >= 1e-4:
        if abs(rounding_drift) > 0.005:
            raise ValueError(
                f"Portfolio weight rounding drift {rounding_drift:+.4f} exceeds 0.005 cap-safety tolerance"
            )
        # Absorb <=0.005 rounding drift ONLY into safe reserves or uncapped sleeves (NEVER into capped sleeves!)
        safe_candidates = [k for k in split_norm if final_weights.get(k, 0.0) + rounding_drift >= 0.0]
        if safe_candidates:
            target_k = max(safe_candidates, key=lambda x: final_weights.get(x, 0.0))
            final_weights[target_k] = round(final_weights[target_k] + rounding_drift, 4)
        else:
            uncapped_candidates = [
                k
                for k in final_weights
                if not (gold_locked and k.lower() in gold_set)
                and k not in stage1_caps
                and final_weights[k] + rounding_drift >= 0.0
            ]
            if uncapped_candidates:
                target_k = max(uncapped_candidates, key=lambda x: final_weights[x])
                final_weights[target_k] = round(final_weights[target_k] + rounding_drift, 4)

    gold_w = round(sum(v for k, v in final_weights.items() if k.lower() in gold_set), 4)
    bond_cash_w = round(
        sum(
            v
            for k, v in final_weights.items()
            if k.lower() in cgb30_set or k.lower() in safe_set or k in split_norm
        ),
        4,
    )
    equity_w = round(max(0.0, 1.0 - gold_w - bond_cash_w), 4)

    return {
        "allocator_mode": "two_stage_rmb_all_weather",
        "weights": final_weights,
        "risk_contributions_pct": final_rc,
        "portfolio_ann_vol_pct": round(math.sqrt(port_var_daily * 252.0) * 100.0, 2),
        "target_ann_vol_pct": round(float(target_ann_vol_pct), 2),
        "gold_locked_enforced": gold_locked,
        "gold_effective_cap_pct": round(effective_gold_cap * 100.0, 2),
        "fsci_regime": regime_key,
        "fsci_multiplier": m_fsci,
        "alpha_risky": round(effective_risky_weight, 4),
        "alpha_risky_bounds": {"min": alpha_min, "max": alpha_max},
        "safe_reserve_weight": round(alpha_safe, 4),
        "total_equity_weight": equity_w,
        "total_bond_cash_weight": bond_cash_w,
        "gold_weight": gold_w,
        "stage1_risky_sleeve": {
            "weights": {s1_names[i]: round(w_s1[i], 4) for i in range(k1)},
            "risk_contributions_pct": s1_rc,
            "sleeve_ann_vol_pct": round(s1_ann_vol_pct, 2),
            "excluded_safe_reserve_keys": sorted(excluded_safe_returns),
            "cgb_30y_cap": round(float(cgb_30y_max_weight), 4),
        },
        "stage2_safe_reserve": {
            "total_weight": round(alpha_safe, 4),
            "split_within_reserve": {k: round(v, 4) for k, v in split_norm.items()},
            "weights": {k: round(alpha_safe * v, 4) for k, v in split_norm.items()},
        },
        "covariance_diagnostics": {
            "delta_eff_star": stage1_cov_info["delta_eff_star"],
            "rho_bar": stage1_cov_info["rho_bar"],
            "sync_horizon": stage1_cov_info["sync_horizon"],
            "vif_cov": stage1_cov_info["vif_cov"],
            "t_eff_cov": stage1_cov_info["t_eff_cov"],
            "min_corr_eigenvalue": stage1_cov_info["min_corr_eigenvalue"],
            "is_psd": stage1_cov_info["is_psd"],
            "vol_1d_ewma_ann_pct": stage1_cov_info["vol_1d_ewma_ann_pct"],
        },
    }


def risk_parity_weights(
    returns_by_asset: Mapping[str, Sequence[float]],
    *,
    two_stage: bool = True,
    fsci_regime: str = "green_normal_diversification",
    target_ann_vol_pct: float = 6.0,
    gold_locked: bool = False,
    gold_dual_track_cap_pct: float | None = None,
    gold_max_weight: float = 0.15,
    cgb_30y_max_weight: float = 0.35,
    max_weights: Mapping[str, float] | None = None,
    shrinkage: float | None = None,
) -> dict[str, Any]:
    """Upgraded risk-parity allocator defaulting to Two-Stage Core-Reserve RMB All-Weather."""
    if two_stage:
        return two_stage_rmb_all_weather(
            returns_by_asset,
            fsci_regime=fsci_regime,
            target_ann_vol_pct=target_ann_vol_pct,
            gold_locked=gold_locked,
            gold_dual_track_cap_pct=gold_dual_track_cap_pct,
            gold_max_weight=gold_max_weight,
            cgb_30y_max_weight=cgb_30y_max_weight,
            max_weights=max_weights,
            shrinkage=shrinkage,
        )
    return risk_parity_allocate(
        returns_by_asset,
        gold_locked=gold_locked,
        max_weights=max_weights,
        shrinkage=shrinkage,
    )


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
    a_tax_map = ASHARE_DIVIDEND_RATES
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

    # Solve for A price at fixed H quote, actual dividends and the same FX drag.
    parity_premium_pct = ((a_div_cny * (1 - a_tax) / (h_net_y / 100) / h_price_cny - 1) * 100
                          if h_net_y > 0 and a_div_cny > 0 else None)
    return {
        "hold_bucket": hold_bucket,
        "ah_premium_pct": round(ah_premium_pct, 2),
        "a_net_yield_pct": round(a_net_y, 3),
        "h_net_yield_pct": round(h_net_y, 3),
        "net_yield_advantage_h_minus_a_pct": round(h_net_y - a_net_y, 3),
        "breakeven_ah_premium_pct": round(parity_premium_pct, 2) if parity_premium_pct is not None else None,
        "prefer_leg": "H" if h_net_y > a_net_y else "A",
    }

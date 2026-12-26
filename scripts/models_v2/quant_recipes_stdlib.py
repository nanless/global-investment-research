"""Pure-Stdlib Institutional Quantitative Recipes & Causal Regime Shift Primitives.

100% Python 3.12+ standard library ONLY (zero numpy/scipy/pandas dependencies).
Deterministic, strictly read-only, and numerically guarded against singular/degenerate inputs.

Implemented Recipes:
  1. Woodbury Black-Litterman + Idzorek (2005) View-Confidence Calibration
  2. Meucci (2008) Entropy Pooling (Minimum Relative Entropy Posterior Probabilities)
  3. NCO + HERC-CDaR + Ellipsoidal DRO Robust Portfolio Optimization
  4. Alphalens-Style Industry-Neutralized IC, Quantile Monotonicity & Turnover Diagnostics
  5. QuantStats 4 Reader Risk Metrics (Ulcer / Top-5 Drawdowns / Omega & Tail / Downside Beta)
     + Brinson-Fachler & Carino (1999) Multi-Period Exact-Linking Attribution
  6. Fixed-Income Tent Key Rate Duration (KRD), Z-Spread & Pure Roll-Down Analytics
  7. Convertible Bond Tsiveriotis-Fernandes Binomial CB-IV & OAS Inversion
  8. ETF 3-Layer Tracking Error & Tracking Difference Attribution
  + Causal Online 3-State Statistical Jump Model (Viterbi DP) & 16-Direction Sliced Wasserstein Shift
    (shared with `regime_axes.py`, strictly locked to `direction_mode = "vol_only"`).
"""

from __future__ import annotations

import math
import random
from typing import Any, Mapping, Sequence


# ---------------------------------------------------------------------------
# Pure-Stdlib Linear Algebra & Rank Primitives
# ---------------------------------------------------------------------------

def _is_finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _all_finite_1d(vals: Sequence[Any]) -> bool:
    return all(_is_finite(v) for v in vals)


def _all_finite_2d(mat: Sequence[Sequence[Any]]) -> bool:
    return all(_all_finite_1d(row) for row in mat)


def _invalid_input_result(reason: str) -> dict[str, Any]:
    return {"status": "invalid_inputs", "reason": reason, "error": reason}


def _mat_transpose(a: Sequence[Sequence[float]]) -> list[list[float]]:
    if not a:
        return []
    rows, cols = len(a), len(a[0])
    return [[float(a[r][c]) for r in range(rows)] for c in range(cols)]


def _mat_mul(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> list[list[float]]:
    m = len(a)
    k = len(a[0]) if m else 0
    n = len(b[0]) if b else 0
    bt = _mat_transpose(b)
    out: list[list[float]] = []
    for i in range(m):
        ai = a[i]
        out.append([sum(float(ai[t]) * bt[j][t] for t in range(k)) for j in range(n)])
    return out


def _mat_vec(a: Sequence[Sequence[float]], v: Sequence[float]) -> list[float]:
    return [sum(float(a[i][j]) * float(v[j]) for j in range(len(v))) for i in range(len(a))]


def _dot(u: Sequence[float], v: Sequence[float]) -> float:
    return sum(float(a) * float(b) for a, b in zip(u, v))


def _solve_linear(a: Sequence[Sequence[float]], b: Sequence[float], *, ridge: float = 1e-10) -> list[float]:
    """Gaussian elimination with partial pivoting and tiny diagonal ridge fallback."""
    n = len(a)
    if n == 0:
        return []
    aug = [[float(a[i][j]) + (ridge if i == j else 0.0) for j in range(n)] + [float(b[i])] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-15:
            aug[piv][col] = 1e-12
        if piv != col:
            aug[col], aug[piv] = aug[piv], aug[col]
        diag = aug[col][col]
        inv_d = 1.0 / diag
        for j in range(col, n + 1):
            aug[col][j] *= inv_d
        for r in range(n):
            if r == col:
                continue
            fac = aug[r][col]
            if abs(fac) > 1e-18:
                for j in range(col, n + 1):
                    aug[r][j] -= fac * aug[col][j]
    return [aug[i][n] for i in range(n)]


def _invert_matrix(a: Sequence[Sequence[float]], *, ridge: float = 1e-10) -> list[list[float]]:
    n = len(a)
    if n == 0:
        return []
    cols: list[list[float]] = []
    for j in range(n):
        ej = [1.0 if i == j else 0.0 for i in range(n)]
        cols.append(_solve_linear(a, ej, ridge=ridge))
    return _mat_transpose(cols)


def _average_ranks(values: Sequence[float]) -> list[float]:
    """Compute average tie-aware ranks (1..n) for Spearman correlation."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    return ranks


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 2:
        return None
    mx = sum(xs[:n]) / float(n)
    my = sum(ys[:n]) / float(n)
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    dx = math.sqrt(sum((xs[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((ys[i] - my) ** 2 for i in range(n)))
    if dx <= 1e-15 or dy <= 1e-15:
        return None
    return max(-1.0, min(1.0, num / (dx * dy)))


def _spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 2:
        return None
    return _pearson(_average_ranks(xs[:n]), _average_ranks(ys[:n]))


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(float(n - 1), q * (n - 1)))
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def _project_bounded_simplex(weights: Sequence[float], *, max_weight: float = 1.0) -> list[float]:
    """Euclidean projection onto {w >= 0, w_i <= max_weight, sum(w) = 1} via bisection."""
    n = len(weights)
    if n == 0:
        return []
    cap = max(1.0 / float(n), min(1.0, float(max_weight)))
    vals = [float(w) for w in weights]
    lo = min(vals) - cap - 1.0
    hi = max(vals) + 1.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        s = sum(max(0.0, min(cap, v - mid)) for v in vals)
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    proj = [max(0.0, min(cap, v - 0.5 * (lo + hi))) for v in vals]
    tot = sum(proj)
    return [x / tot for x in proj] if tot > 1e-12 else [1.0 / float(n)] * n


# ---------------------------------------------------------------------------
# Recipe 1: Woodbury Black-Litterman + Idzorek (2005)
# ---------------------------------------------------------------------------

def woodbury_black_litterman(
    cov: Sequence[Sequence[float]],
    market_weights: Sequence[float],
    P: Sequence[Sequence[float]],
    Q: Sequence[float],
    *,
    tau: float = 0.05,
    risk_aversion: float = 2.5,
    omega_diag: Sequence[float] | None = None,
    view_confidences: Sequence[float] | None = None,
) -> dict[str, Any]:
    """O(K^3 + N^2 K) Woodbury Black-Litterman with Idzorek (2005) confidence-to-Omega mapping.

    Avoids inverting the full N x N covariance matrix in the view-update step:
        M = P (tau * Sigma) P^T + Omega          (K x K)
        mu_BL = Pi + (tau * Sigma) P^T M^{-1} (Q - P Pi)
        Sigma_BL = Sigma + tau * Sigma - (tau * Sigma) P^T M^{-1} P (tau * Sigma)

    When `omega_diag` is omitted and `view_confidences` in (0, 1] is provided, computes
    Idzorek's exact confidence-implied view variance:
        omega_k = ((1 - c_k) / c_k) * tau * (P_k Sigma P_k^T).
    """
    n = len(market_weights)
    if n == 0 or len(cov) != n or any(len(row) != n for row in cov):
        return _invalid_input_result("cov_must_match_market_weights")
    k = len(Q)
    if len(P) != k or any(len(row) != n for row in P):
        return _invalid_input_result("P_must_match_Q_and_market_weights")
    if not _is_finite(tau) or float(tau) <= 0.0 or not _is_finite(risk_aversion) or float(risk_aversion) <= 0.0:
        return _invalid_input_result("tau_and_risk_aversion_must_be_positive_finite")
    if not (_all_finite_2d(cov) and _all_finite_1d(market_weights) and _all_finite_2d(P) and _all_finite_1d(Q)):
        return _invalid_input_result("non_finite_matrix_or_vector_input")
    if omega_diag is not None and (len(omega_diag) != k or any(not _is_finite(v) or float(v) < 0.0 for v in omega_diag)):
        return _invalid_input_result("invalid_omega_diag")
    if omega_diag is None and view_confidences is not None:
        if len(view_confidences) != k or any(not _is_finite(v) or not (0.0 < float(v) <= 1.0) for v in view_confidences):
            return _invalid_input_result("invalid_view_confidences")

    sigma = [[float(cov[i][j]) for j in range(n)] for i in range(n)]
    w_mkt = [float(w) for w in market_weights]
    pi = [risk_aversion * x for x in _mat_vec(sigma, w_mkt)]

    if k == 0:
        post_cov = [[(1.0 + tau) * sigma[i][j] for j in range(n)] for i in range(n)]
        return {
            "prior_returns": [round(x, 8) for x in pi],
            "posterior_returns": [round(x, 8) for x in pi],
            "posterior_cov": post_cov,
            "omega_diag": [],
            "unconstrained_weights": [round(w, 6) for w in w_mkt],
            "normalized_weights": [round(w, 6) for w in _project_bounded_simplex(w_mkt)],
            "view_fit_residuals": [],
            "status": "ok",
        }

    tau_sigma = [[tau * sigma[i][j] for j in range(n)] for i in range(n)]
    p_mat = [[float(P[r][c]) for c in range(n)] for r in range(k)]
    pt = _mat_transpose(p_mat)
    ts_pt = _mat_mul(tau_sigma, pt)  # N x K
    p_ts_pt = _mat_mul(p_mat, ts_pt)  # K x K

    if omega_diag is not None:
        if len(omega_diag) != k or any(not _is_finite(v) or float(v) < 0.0 for v in omega_diag):
            raise ValueError("omega_diag must have length K with nonnegative finite values")
        omegas = [float(v) for v in omega_diag]
    elif view_confidences is not None:
        if len(view_confidences) != k:
            raise ValueError("view_confidences must have length K")
        omegas = []
        for idx, conf in enumerate(view_confidences):
            cf = float(conf)
            if not (0.0 < cf <= 1.0):
                raise ValueError(f"view_confidences[{idx}] must be in (0, 1], got {conf!r}")
            prior_view_var = max(1e-12, p_ts_pt[idx][idx])
            if cf >= 1.0 - 1e-12:
                omegas.append(1e-12 * prior_view_var)
            else:
                omegas.append(((1.0 - cf) / cf) * prior_view_var)
    else:
        # He & Litterman (1999) proportional default: diag(P tau Sigma P^T)
        omegas = [max(1e-12, p_ts_pt[idx][idx]) for idx in range(k)]

    m_mat = [
        [p_ts_pt[i][j] + (omegas[i] if i == j else 0.0) for j in range(k)]
        for i in range(k)
    ]
    p_pi = _mat_vec(p_mat, pi)
    innov = [float(Q[i]) - p_pi[i] for i in range(k)]
    m_inv_innov = _solve_linear(m_mat, innov, ridge=1e-12)
    adj = _mat_vec(ts_pt, m_inv_innov)
    mu_bl = [pi[i] + adj[i] for i in range(n)]

    # Woodbury posterior covariance: Sigma + tau*Sigma - (tau*Sigma P^T) M^{-1} (P tau*Sigma)
    m_inv = _invert_matrix(m_mat, ridge=1e-12)
    p_ts = _mat_transpose(ts_pt)  # K x N (since Sigma is symmetric)
    corr = _mat_mul(_mat_mul(ts_pt, m_inv), p_ts)  # N x N
    post_cov = [
        [sigma[i][j] + tau_sigma[i][j] - corr[i][j] for j in range(n)]
        for i in range(n)
    ]

    # Unconstrained reverse-optimized weights w* = (delta * Sigma_BL)^{-1} mu_BL
    raw_w = _solve_linear(post_cov, [r / risk_aversion for r in mu_bl], ridge=1e-10)
    norm_w = _project_bounded_simplex(raw_w, max_weight=1.0)
    p_mu_bl = _mat_vec(p_mat, mu_bl)
    view_residuals = [round(p_mu_bl[i] - float(Q[i]), 8) for i in range(k)]

    return {
        "prior_returns": [round(x, 8) for x in pi],
        "posterior_returns": [round(x, 8) for x in mu_bl],
        "posterior_cov": post_cov,
        "omega_diag": [round(x, 10) for x in omegas],
        "unconstrained_weights": [round(w, 6) for w in raw_w],
        "normalized_weights": [round(w, 6) for w in norm_w],
        "view_fit_residuals": view_residuals,
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 2: Meucci (2008) Entropy Pooling
# ---------------------------------------------------------------------------

def meucci_entropy_pooling(
    prior_probs: Sequence[float],
    *,
    eq_matrix: Sequence[Sequence[float]] | None = None,
    eq_targets: Sequence[float] | None = None,
    ineq_matrix: Sequence[Sequence[float]] | None = None,
    ineq_upper: Sequence[float] | None = None,
    max_iter: int = 250,
    tol: float = 1e-9,
) -> dict[str, Any]:
    """Meucci (2008) Minimum Relative Entropy Pooling on J discrete market scenarios.

    Solves:
        min_{p in Delta^{J-1}} sum_j p_j log(p_j / q_j)
        subject to  A p = b   (equality views)
                    G p <= h  (inequality views)

    via exact convex dual optimization (damped projected Newton with backtracking line search).
    """
    j_len = len(prior_probs)
    if j_len < 2:
        return _invalid_input_result("prior_probs_requires_at_least_2_scenarios")
    if any(not _is_finite(x) or float(x) <= 0.0 for x in prior_probs):
        return _invalid_input_result("non_finite_or_non_positive_prior_probs")
    if not _is_finite(tol) or float(tol) <= 0.0:
        return _invalid_input_result("tol_must_be_positive_finite")
    q_raw = [float(x) for x in prior_probs]
    q_sum = sum(q_raw)
    q = [x / q_sum for x in q_raw]
    log_q = [math.log(x) for x in q]

    eq_m = eq_matrix or ()
    eq_t = eq_targets or ()
    if len(eq_m) != len(eq_t) or any(len(r) != j_len for r in eq_m):
        return _invalid_input_result("eq_matrix_dimension_mismatch")
    if not (_all_finite_2d(eq_m) and _all_finite_1d(eq_t)):
        return _invalid_input_result("non_finite_eq_constraint_input")
    a_rows = [[float(v) for v in row] for row in eq_m]
    b_vec = [float(v) for v in eq_t]

    ineq_m = ineq_matrix or ()
    ineq_u = ineq_upper or ()
    if len(ineq_m) != len(ineq_u) or any(len(r) != j_len for r in ineq_m):
        return _invalid_input_result("ineq_matrix_dimension_mismatch")
    if not (_all_finite_2d(ineq_m) and _all_finite_1d(ineq_u)):
        return _invalid_input_result("non_finite_ineq_constraint_input")
    g_rows = [[float(v) for v in row] for row in ineq_m]
    h_vec = [float(v) for v in ineq_u]

    k_eq = len(a_rows)
    k_ineq = len(g_rows)
    k_tot = k_eq + k_ineq
    if k_tot == 0:
        ens = math.exp(-sum(p * math.log(p) for p in q))
        return {
            "posterior_probs": [round(p, 10) for p in q],
            "kl_divergence": 0.0,
            "effective_num_scenarios": round(ens, 4),
            "max_constraint_violation": 0.0,
            "iterations": 0,
            "converged": True,
            "status": "ok",
        }

    # Combine C = [A; G], d = [b; h]; dual variables lam = [nu (free); mu (>= 0)]
    # Minimize dual: L(lam) = log(sum_j q_j exp(-(C^T lam)_j)) + lam^T d
    # Gradient: grad = d - C p(lam), Hessian: H = Cov_{p(lam)}(C)
    c_mat = a_rows + g_rows
    d_vec = b_vec + h_vec
    lam = [0.0] * k_tot

    def _eval_dual(lv: list[float]) -> tuple[float, list[float], list[float]]:
        exps = [log_q[j] - sum(lv[r] * c_mat[r][j] for r in range(k_tot)) for j in range(j_len)]
        m_e = max(exps)
        w = [math.exp(max(-700.0, e - m_e)) for e in exps]
        sw = sum(w)
        p = [wi / sw for wi in w]
        val = (m_e + math.log(sw)) + _dot(lv, d_vec)
        cp = [_dot(c_mat[r], p) for r in range(k_tot)]
        grad = [d_vec[r] - cp[r] for r in range(k_tot)]
        return val, p, grad

    def _project_dual(lv: list[float]) -> list[float]:
        return [lv[r] if r < k_eq else max(0.0, lv[r]) for r in range(k_tot)]

    converged = False
    it_used = 0
    val, p, grad = _eval_dual(lam)

    for it in range(1, max_iter + 1):
        it_used = it
        # KKT residual: |grad_r| for eq, max(0, -grad_r) and |lam_r * grad_r| for ineq
        max_eq_viol = max((abs(grad[r]) for r in range(k_eq)), default=0.0)
        max_ineq_viol = max((max(0.0, -grad[r]) for r in range(k_eq, k_tot)), default=0.0)
        max_comp = max((abs(lam[r] * grad[r]) for r in range(k_eq, k_tot)), default=0.0)
        if max(max_eq_viol, max_ineq_viol, max_comp) <= tol:
            converged = True
            break

        # Active set: all equality coords + inequality coords that are either >0 or pushing inward (grad < 0)
        active = [r for r in range(k_eq)] + [
            r for r in range(k_eq, k_tot) if (lam[r] > 1e-12 or grad[r] < -1e-12)
        ]
        if not active:
            converged = True
            break

        # Build reduced Hessian H_sub = Cov_p(C_active)
        cp_act = [_dot(c_mat[r], p) for r in active]
        na = len(active)
        h_sub = [[0.0] * na for _ in range(na)]
        for a_i, r_i in enumerate(active):
            ci = c_mat[r_i]
            mi = cp_act[a_i]
            for a_j in range(a_i, na):
                r_j = active[a_j]
                cj = c_mat[r_j]
                mj = cp_act[a_j]
                cov_ij = sum(p[j] * (ci[j] - mi) * (cj[j] - mj) for j in range(j_len))
                h_sub[a_i][a_j] = cov_ij
                h_sub[a_j][a_i] = cov_ij

        neg_g = [-grad[r] for r in active]
        delta_sub = _solve_linear(h_sub, neg_g, ridge=1e-8)
        direction = [0.0] * k_tot
        for a_i, r_i in enumerate(active):
            direction[r_i] = delta_sub[a_i]

        # Backtracking line search with dual projection
        step = 1.0
        accepted = False
        while step >= 1e-6:
            cand = _project_dual([lam[r] + step * direction[r] for r in range(k_tot)])
            cand_val, cand_p, cand_grad = _eval_dual(cand)
            if cand_val <= val + 1e-12:
                lam, val, p, grad = cand, cand_val, cand_p, cand_grad
                accepted = True
                break
            step *= 0.5
        if not accepted:
            break

    eq_viol = max((abs(_dot(a_rows[r], p) - b_vec[r]) for r in range(k_eq)), default=0.0)
    ineq_viol = max((max(0.0, _dot(g_rows[r], p) - h_vec[r]) for r in range(k_ineq)), default=0.0)
    max_viol = max(eq_viol, ineq_viol)
    kl = sum(pi * math.log(max(1e-300, pi) / qi) for pi, qi in zip(p, q) if pi > 1e-18)
    ens = math.exp(-sum(pi * math.log(pi) for pi in p if pi > 1e-18))

    return {
        "posterior_probs": p,
        "kl_divergence": round(max(0.0, kl), 8),
        "effective_num_scenarios": round(ens, 4),
        "max_constraint_violation": round(max_viol, 10),
        "iterations": it_used,
        "converged": bool(converged or max_viol <= 1e-5),
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 3: NCO + HERC-CDaR + Ellipsoidal DRO Portfolio Optimizer
# ---------------------------------------------------------------------------

def _series_cdar(returns: Sequence[float], alpha: float = 0.05) -> float:
    """Conditional Drawdown at Risk (CDaR_alpha) from periodic return series."""
    eq = 1.0
    peak = 1.0
    dds: list[float] = []
    for r in returns:
        eq *= max(1e-6, 1.0 + float(r))
        peak = max(peak, eq)
        dds.append(max(0.0, 1.0 - eq / peak))
    if not dds:
        return 1e-4
    dds.sort(reverse=True)
    k = max(1, int(math.ceil(alpha * len(dds))))
    return max(1e-4, sum(dds[:k]) / float(k))


def _agglomerative_clusters(dist_mat: list[list[float]], n_clusters: int) -> list[list[int]]:
    """Average-linkage agglomerative clustering on distance matrix."""
    n = len(dist_mat)
    k_target = max(1, min(n, int(n_clusters)))
    clusters: list[list[int]] = [[i] for i in range(n)]
    while len(clusters) > k_target:
        best_d = float("inf")
        best_pair = (0, 1)
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                d_ij = sum(dist_mat[a][b] for a in clusters[i] for b in clusters[j]) / float(
                    len(clusters[i]) * len(clusters[j])
                )
                if d_ij < best_d:
                    best_d = d_ij
                    best_pair = (i, j)
        i, j = best_pair
        clusters[i] = sorted(clusters[i] + clusters[j])
        clusters.pop(j)
    return clusters


def nco_herc_cdar_dro_optimize(
    returns_matrix: Sequence[Sequence[float]],
    *,
    alpha_cdar: float = 0.05,
    dro_radius: float = 0.05,
    risk_aversion: float = 2.0,
    n_clusters: int | None = None,
    max_weight: float = 0.50,
    shrinkage: float = 0.15,
) -> dict[str, Any]:
    """Pure-stdlib NCO + HERC-CDaR + Ellipsoidal DRO multi-asset portfolio optimizer.

    Inputs:
      - `returns_matrix`: T x N periodic returns (each row is a period, each column an asset).
    Outputs:
      - `weights_herc_cdar`: Hierarchical Equal Risk Contribution weighted by Conditional Drawdown at Risk.
      - `weights_nco`: Nested Clustered Optimization (intra-cluster min-var + inter-cluster min-var).
      - `weights_dro`: Ellipsoidal Distributionally Robust weights maximizing
            mu^T w - dro_radius * sqrt(w^T Sigma w) - 0.5 * risk_aversion * (w^T Sigma w)
        subject to simplex & `max_weight` cap.
    """
    t_len = len(returns_matrix)
    if t_len < 10:
        return _invalid_input_result("returns_matrix_requires_at_least_10_periods")
    n = len(returns_matrix[0])
    if n < 2 or any(len(row) != n for row in returns_matrix):
        return _invalid_input_result("returns_matrix_must_be_rectangular_with_at_least_2_assets")
    if not _all_finite_2d(returns_matrix):
        return _invalid_input_result("non_finite_returns_matrix")
    if (
        not _is_finite(alpha_cdar) or not (0.0 < float(alpha_cdar) <= 1.0)
        or not _is_finite(dro_radius) or float(dro_radius) < 0.0
        or not _is_finite(risk_aversion) or float(risk_aversion) <= 0.0
        or not _is_finite(max_weight) or float(max_weight) <= 0.0
        or not _is_finite(shrinkage) or not (0.0 <= float(shrinkage) <= 1.0)
    ):
        return _invalid_input_result("invalid_optimizer_hyperparameters")

    cols = [[float(returns_matrix[t][j]) for t in range(t_len)] for j in range(n)]
    means = [sum(col) / float(t_len) for col in cols]
    cov_raw = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i, n):
            cij = sum((cols[i][t] - means[i]) * (cols[j][t] - means[j]) for t in range(t_len)) / float(t_len - 1)
            cov_raw[i][j] = cij
            cov_raw[j][i] = cij

    # Diagonal shrinkage to ensure strict positive definiteness
    sh = max(0.0, min(0.8, float(shrinkage)))
    avg_var = sum(max(1e-10, cov_raw[i][i]) for i in range(n)) / float(n)
    cov = [
        [
            (1.0 - sh) * cov_raw[i][j] + (sh * avg_var if i == j else 0.0)
            for j in range(n)
        ]
        for i in range(n)
    ]
    sds = [math.sqrt(max(1e-12, cov[i][i])) for i in range(n)]
    dist = [
        [
            0.0 if i == j else math.sqrt(max(0.0, 0.5 * (1.0 - max(-1.0, min(1.0, cov[i][j] / (sds[i] * sds[j]))))))
            for j in range(n)
        ]
        for i in range(n)
    ]

    k_clust = n_clusters if (n_clusters is not None and n_clusters >= 1) else max(2, min(n, int(math.sqrt(n))))
    clusters = _agglomerative_clusters(dist, k_clust)
    cluster_labels = [0] * n
    for c_idx, members in enumerate(clusters):
        for m_idx in members:
            cluster_labels[m_idx] = c_idx

    # 1. HERC-CDaR: intra-cluster inverse-CDaR + inter-cluster inverse cluster-CDaR
    asset_cdar = [_series_cdar(cols[j], alpha=alpha_cdar) for j in range(n)]
    cluster_local_w: list[dict[int, float]] = []
    cluster_cdars: list[float] = []
    for members in clusters:
        inv_c = [1.0 / asset_cdar[m] for m in members]
        s_inv = sum(inv_c)
        lw = {m: ic / s_inv for m, ic in zip(members, inv_c)}
        cluster_local_w.append(lw)
        c_rets = [sum(lw[m] * cols[m][t] for m in members) for t in range(t_len)]
        cluster_cdars.append(_series_cdar(c_rets, alpha=alpha_cdar))

    inv_cluster_c = [1.0 / c for c in cluster_cdars]
    s_inv_cc = sum(inv_cluster_c)
    cluster_budgets = [ic / s_inv_cc for ic in inv_cluster_c]
    w_herc_raw = [0.0] * n
    for c_idx, lw in enumerate(cluster_local_w):
        for m, loc_w in lw.items():
            w_herc_raw[m] = cluster_budgets[c_idx] * loc_w
    w_herc = _project_bounded_simplex(w_herc_raw, max_weight=max_weight)

    # 2. NCO: intra-cluster min-variance + inter-cluster min-variance
    def _min_var_weights(sub_cov: list[list[float]]) -> list[float]:
        m = len(sub_cov)
        if m == 1:
            return [1.0]
        ones = [1.0] * m
        sol = _solve_linear(sub_cov, ones, ridge=1e-8)
        sol_pos = [max(0.0, x) for x in sol]
        s = sum(sol_pos)
        return [x / s for x in sol_pos] if s > 1e-12 else [1.0 / float(m)] * m

    intra_mat: list[list[float]] = []  # N x K cluster loading matrix
    for c_idx, members in enumerate(clusters):
        sub_c = [[cov[a][b] for b in members] for a in members]
        mw = _min_var_weights(sub_c)
        col_vec = [0.0] * n
        for m, val in zip(members, mw):
            col_vec[m] = val
        intra_mat.append(col_vec)
    w_intra_nk = _mat_transpose(intra_mat)  # N x K
    reduced_cov = _mat_mul(_mat_mul(intra_mat, cov), w_intra_nk)  # K x K
    w_inter = _min_var_weights(reduced_cov)
    w_nco_raw = _mat_vec(w_intra_nk, w_inter)
    w_nco = _project_bounded_simplex(w_nco_raw, max_weight=max_weight)

    # 3. Ellipsoidal DRO: max mu^T w - rho * sqrt(w^T Sigma w) - 0.5 * gamma * w^T Sigma w
    rho = max(0.0, float(dro_radius))
    gamma = max(1e-6, float(risk_aversion))
    w_dro = list(w_nco)

    def _dro_obj(wv: list[float]) -> float:
        sw = _mat_vec(cov, wv)
        var_w = max(1e-12, _dot(wv, sw))
        return _dot(means, wv) - rho * math.sqrt(var_w) - 0.5 * gamma * var_w

    cur_obj = _dro_obj(w_dro)
    step = 0.25
    for _ in range(120):
        sw = _mat_vec(cov, w_dro)
        var_w = max(1e-12, _dot(w_dro, sw))
        sd_w = math.sqrt(var_w)
        grad = [means[i] - (rho / sd_w + gamma) * sw[i] for i in range(n)]
        cand = _project_bounded_simplex([w_dro[i] + step * grad[i] for i in range(n)], max_weight=max_weight)
        cand_obj = _dro_obj(cand)
        if cand_obj >= cur_obj - 1e-12:
            diff = max(abs(cand[i] - w_dro[i]) for i in range(n))
            w_dro, cur_obj = cand, cand_obj
            if diff < 1e-7:
                break
        else:
            step *= 0.5
            if step < 1e-5:
                break

    def _port_cdar(wv: list[float]) -> float:
        p_rets = [sum(wv[j] * cols[j][t] for j in range(n)) for t in range(t_len)]
        return round(_series_cdar(p_rets, alpha=alpha_cdar), 6)

    return {
        "n_assets": n,
        "n_periods": t_len,
        "n_clusters": len(clusters),
        "cluster_labels": cluster_labels,
        "weights_herc_cdar": [round(x, 6) for x in w_herc],
        "weights_nco": [round(x, 6) for x in w_nco],
        "weights_dro": [round(x, 6) for x in w_dro],
        "asset_cdar": [round(c, 6) for c in asset_cdar],
        "portfolio_cdar": {
            "herc_cdar": _port_cdar(w_herc),
            "nco": _port_cdar(w_nco),
            "dro": _port_cdar(w_dro),
        },
        "dro_objective": round(cur_obj, 8),
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 4: Alphalens-Style Industry-Neutralized IC, Monotonicity & Turnover
# ---------------------------------------------------------------------------

def alphalens_factor_diagnostics(
    factor_by_date: Mapping[str, Mapping[str, float]],
    fwd_returns_by_date: Mapping[str, Mapping[str, float]],
    *,
    sector_map: Mapping[str, str] | None = None,
    n_quantiles: int = 5,
) -> dict[str, Any]:
    """Cross-sectional factor health audit: industry-neutral Rank IC, quantile monotonicity & turnover."""
    q_cnt = max(2, int(n_quantiles))
    common_dates = sorted(set(factor_by_date.keys()) & set(fwd_returns_by_date.keys()))
    if not common_dates:
        raise ValueError("factor_by_date and fwd_returns_by_date share no common dates")

    rank_ics: list[float] = []
    pearson_ics: list[float] = []
    q_ret_buckets: list[list[float]] = [[] for _ in range(q_cnt)]
    ls_rets: list[float] = []
    prev_top_set: set[str] | None = None
    prev_rank_map: dict[str, float] | None = None
    top_turnovers: list[float] = []
    rank_autocorrs: list[float] = []

    for dt in common_dates:
        f_raw = factor_by_date[dt]
        r_raw = fwd_returns_by_date[dt]
        assets = sorted(
            a for a in (set(f_raw.keys()) & set(r_raw.keys()))
            if _is_finite(f_raw[a]) and _is_finite(r_raw[a])
        )
        if len(assets) < max(5, q_cnt):
            continue

        f_vals = {a: float(f_raw[a]) for a in assets}
        if sector_map:
            by_sec: dict[str, list[str]] = {}
            for a in assets:
                by_sec.setdefault(str(sector_map.get(a, "_OTHER_")), []).append(a)
            for grp in by_sec.values():
                if len(grp) >= 2:
                    m_sec = sum(f_vals[a] for a in grp) / float(len(grp))
                    for a in grp:
                        f_vals[a] -= m_sec

        xs = [f_vals[a] for a in assets]
        ys = [float(r_raw[a]) for a in assets]
        ric = _spearman(xs, ys)
        pic = _pearson(xs, ys)
        if ric is not None:
            rank_ics.append(ric)
        if pic is not None:
            pearson_ics.append(pic)

        # Quantile bucketing (0 = bottom, q_cnt-1 = top)
        order = sorted(assets, key=lambda a: (f_vals[a], a))
        m_a = len(order)
        buckets: list[list[str]] = [[] for _ in range(q_cnt)]
        for idx, asset in enumerate(order):
            q_idx = min(q_cnt - 1, int(idx * q_cnt / m_a))
            buckets[q_idx].append(asset)
        for q_idx in range(q_cnt):
            if buckets[q_idx]:
                q_ret_buckets[q_idx].append(sum(float(r_raw[a]) for a in buckets[q_idx]) / float(len(buckets[q_idx])))
        if buckets[0] and buckets[-1]:
            top_r = sum(float(r_raw[a]) for a in buckets[-1]) / float(len(buckets[-1]))
            bot_r = sum(float(r_raw[a]) for a in buckets[0]) / float(len(buckets[0]))
            ls_rets.append(top_r - bot_r)

        # Top-quantile turnover & rank autocorrelation
        cur_top = set(buckets[-1])
        if prev_top_set is not None and cur_top:
            overlap = len(cur_top & prev_top_set)
            top_turnovers.append(1.0 - overlap / float(max(len(cur_top), len(prev_top_set))))
        prev_top_set = cur_top

        cur_ranks = dict(zip(assets, _average_ranks(xs)))
        if prev_rank_map is not None:
            shared = sorted(set(cur_ranks.keys()) & set(prev_rank_map.keys()))
            if len(shared) >= 5:
                ac = _pearson([prev_rank_map[a] for a in shared], [cur_ranks[a] for a in shared])
                if ac is not None:
                    rank_autocorrs.append(ac)
        prev_rank_map = cur_ranks

    n_ic = len(rank_ics)
    mean_ic = sum(rank_ics) / float(n_ic) if n_ic else 0.0
    ic_std = math.sqrt(sum((x - mean_ic) ** 2 for x in rank_ics) / max(1, n_ic - 1)) if n_ic >= 2 else 0.0
    icir = (mean_ic / ic_std) if ic_std > 1e-12 else 0.0
    ic_t = (mean_ic / (ic_std / math.sqrt(n_ic))) if (n_ic >= 2 and ic_std > 1e-12) else 0.0
    q_means = [
        round(sum(b) / float(len(b)), 6) if b else 0.0
        for b in q_ret_buckets
    ]
    mono = _spearman(list(range(1, q_cnt + 1)), q_means)

    return {
        "n_periods": n_ic,
        "n_quantiles": q_cnt,
        "industry_neutralized": bool(sector_map),
        "mean_rank_ic": round(mean_ic, 6),
        "mean_pearson_ic": round(sum(pearson_ics) / float(len(pearson_ics)), 6) if pearson_ics else 0.0,
        "ic_std": round(ic_std, 6),
        "icir": round(icir, 4),
        "ic_t_stat": round(ic_t, 4),
        "positive_ic_ratio": round(sum(1 for x in rank_ics if x > 0.0) / float(n_ic), 4) if n_ic else 0.0,
        "quantile_mean_returns": q_means,
        "long_short_mean_return": round(sum(ls_rets) / float(len(ls_rets)), 6) if ls_rets else 0.0,
        "monotonicity_spearman": round(mono, 4) if mono is not None else 0.0,
        "top_quantile_turnover": round(sum(top_turnovers) / float(len(top_turnovers)), 4) if top_turnovers else None,
        "factor_rank_autocorr": round(sum(rank_autocorrs) / float(len(rank_autocorrs)), 4) if rank_autocorrs else None,
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 5: QuantStats 4 Reader Risk Metrics + Brinson-Fachler & Carino
# ---------------------------------------------------------------------------

def quantstats_reader_risk_metrics(
    returns: Sequence[float],
    benchmark_returns: Sequence[float] | None = None,
    *,
    dates: Sequence[str] | None = None,
    mar: float = 0.0,
    top_k_drawdowns: int = 5,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """4 transparent reader risk metrics: Ulcer Index, Top-5 Drawdown Table, Omega & Tail, Downside Beta."""
    n = len(returns)
    if n < 2:
        return _invalid_input_result("returns_requires_at_least_2_observations")
    if not _is_finite(periods_per_year) or float(periods_per_year) <= 0.0:
        return _invalid_input_result("periods_per_year_must_be_positive_finite")
    if not _is_finite(mar):
        return _invalid_input_result("mar_must_be_finite")
    if not _all_finite_1d(returns):
        return _invalid_input_result("non_finite_returns")
    if benchmark_returns is not None and len(benchmark_returns) == n and not _all_finite_1d(benchmark_returns):
        return _invalid_input_result("non_finite_benchmark_returns")
    rets = [float(r) for r in returns]

    # Equity curve & drawdown episodes
    eq = [1.0]
    for r in rets:
        eq.append(eq[-1] * max(1e-9, 1.0 + r))
    peak = eq[0]
    dds_pct: list[float] = []
    episodes: list[dict[str, Any]] = []
    in_dd = False
    start_idx = 0
    trough_idx = 0
    trough_dd = 0.0

    for i in range(1, len(eq)):
        if eq[i] >= peak:
            if in_dd:
                episodes.append({
                    "start_index": start_idx,
                    "trough_index": trough_idx,
                    "recovery_index": i - 1,
                    "start_date": str(dates[start_idx]) if (dates and start_idx < len(dates)) else None,
                    "trough_date": str(dates[trough_idx]) if (dates and trough_idx < len(dates)) else None,
                    "recovery_date": str(dates[i - 1]) if (dates and (i - 1) < len(dates)) else None,
                    "max_drawdown_pct": round(trough_dd * 100.0, 3),
                    "duration_periods": (i - 1) - start_idx + 1,
                    "recovery_periods": (i - 1) - trough_idx,
                    "recovered": True,
                })
                in_dd = False
            peak = eq[i]
            dds_pct.append(0.0)
        else:
            dd = (eq[i] / peak) - 1.0  # negative
            dds_pct.append(dd * 100.0)
            if not in_dd:
                in_dd = True
                start_idx = i - 1
                trough_idx = i - 1
                trough_dd = dd
            elif dd < trough_dd:
                trough_idx = i - 1
                trough_dd = dd

    if in_dd:
        episodes.append({
            "start_index": start_idx,
            "trough_index": trough_idx,
            "recovery_index": None,
            "start_date": str(dates[start_idx]) if (dates and start_idx < len(dates)) else None,
            "trough_date": str(dates[trough_idx]) if (dates and trough_idx < len(dates)) else None,
            "recovery_date": None,
            "max_drawdown_pct": round(trough_dd * 100.0, 3),
            "duration_periods": (n - 1) - start_idx + 1,
            "recovery_periods": None,
            "recovered": False,
        })

    episodes.sort(key=lambda e: e["max_drawdown_pct"])
    top_dd = episodes[: max(1, int(top_k_drawdowns))]

    # 1. Ulcer Index (RMS of % drawdowns) & Ulcer Performance Index
    ulcer_idx = math.sqrt(sum(d * d for d in dds_pct) / float(len(dds_pct)))
    cagr_pct = ((eq[-1] ** (periods_per_year / float(n))) - 1.0) * 100.0 if eq[-1] > 0.0 else -100.0
    upi = (cagr_pct / ulcer_idx) if ulcer_idx > 1e-9 else None

    # 3. Omega Ratio & Tail Ratio (P95 / |P05|)
    gains_mar = sum(max(0.0, r - mar) for r in rets)
    losses_mar = sum(max(0.0, mar - r) for r in rets)
    omega = (gains_mar / losses_mar) if losses_mar > 1e-12 else (float("inf") if gains_mar > 0.0 else 1.0)
    sorted_r = sorted(rets)
    p95 = _quantile(sorted_r, 0.95)
    p05 = _quantile(sorted_r, 0.05)
    tail_ratio = (p95 / abs(p05)) if abs(p05) > 1e-12 else None

    # 4. Downside Beta (regression on benchmark_returns < 0 sessions only)
    downside_beta: float | None = None
    downside_capture_pct: float | None = None
    down_days = 0
    if benchmark_returns is not None and len(benchmark_returns) == n:
        down_pairs = [
            (float(r), float(b))
            for r, b in zip(rets, benchmark_returns)
            if _is_finite(b) and float(b) < 0.0
        ]
        down_days = len(down_pairs)
        if down_days >= 2:
            mp = sum(x for x, _ in down_pairs) / float(down_days)
            mb = sum(y for _, y in down_pairs) / float(down_days)
            var_b = sum((y - mb) ** 2 for _, y in down_pairs)
            cov_pb = sum((x - mp) * (y - mb) for x, y in down_pairs)
            if var_b > 1e-15:
                downside_beta = round(cov_pb / var_b, 4)
            if abs(mb) > 1e-12:
                downside_capture_pct = round((mp / mb) * 100.0, 2)

    return {
        "n_periods": n,
        "ulcer_index_pct": round(ulcer_idx, 4),
        "ulcer_performance_index": round(upi, 4) if upi is not None else None,
        "top_drawdowns": top_dd,
        "omega_ratio": round(omega, 4) if math.isfinite(omega) else None,
        "tail_ratio": round(tail_ratio, 4) if tail_ratio is not None else None,
        "downside_beta": downside_beta,
        "downside_capture_pct": downside_capture_pct,
        "downside_days": down_days,
        "status": "ok",
    }


def brinson_fachler_carino_attribution(
    periods_data: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Brinson-Fachler single-period & Carino (1999) log-linked multi-period attribution.

    Each element in `periods_data` has:
      - `wp`: mapping `{sector: portfolio_weight}`
      - `wb`: mapping `{sector: benchmark_weight}`
      - `rp`: mapping `{sector: portfolio_sector_return}`
      - `rb`: mapping `{sector: benchmark_sector_return}`
    Guarantees exact multi-period additivity:
        total_allocation + total_selection + total_interaction == cum_portfolio_return - cum_benchmark_return.
    """
    if not periods_data:
        return _invalid_input_result("periods_data_must_be_non_empty")
    for pd in periods_data:
        for key in ("wp", "wb", "rp", "rb"):
            mp = pd.get(key) or {}
            if any(not _is_finite(v) for v in mp.values()):
                return _invalid_input_result(f"non_finite_attribution_input:{key}")

    def _carino_k(rp_v: float, rb_v: float) -> float:
        diff = rp_v - rb_v
        if abs(diff) < 1e-12:
            return 1.0 / max(1e-9, 1.0 + rp_v)
        return (math.log(max(1e-9, 1.0 + rp_v)) - math.log(max(1e-9, 1.0 + rb_v))) / diff

    per_period: list[dict[str, Any]] = []
    all_sectors: set[str] = set()
    eq_p = 1.0
    eq_b = 1.0

    for idx, pd in enumerate(periods_data):
        wp = pd.get("wp") or {}
        wb = pd.get("wb") or {}
        rp = pd.get("rp") or {}
        rb = pd.get("rb") or {}
        secs = sorted(set(wp.keys()) | set(wb.keys()) | set(rp.keys()) | set(rb.keys()))
        all_sectors.update(secs)
        port_r = sum(float(wp.get(s, 0.0)) * float(rp.get(s, 0.0)) for s in secs)
        bench_r = sum(float(wb.get(s, 0.0)) * float(rb.get(s, 0.0)) for s in secs)
        eq_p *= 1.0 + port_r
        eq_b *= 1.0 + bench_r

        sec_breakdown: dict[str, dict[str, float]] = {}
        tot_a, tot_s, tot_i = 0.0, 0.0, 0.0
        for s in secs:
            w_pi = float(wp.get(s, 0.0))
            w_bi = float(wb.get(s, 0.0))
            r_pi = float(rp.get(s, 0.0))
            r_bi = float(rb.get(s, 0.0))
            alloc = (w_pi - w_bi) * (r_bi - bench_r)
            select = w_bi * (r_pi - r_bi)
            inter = (w_pi - w_bi) * (r_pi - r_bi)
            tot_a += alloc
            tot_s += select
            tot_i += inter
            sec_breakdown[s] = {"allocation": alloc, "selection": select, "interaction": inter}

        per_period.append({
            "period_index": idx,
            "portfolio_return": port_r,
            "benchmark_return": bench_r,
            "active_return": port_r - bench_r,
            "allocation": tot_a,
            "selection": tot_s,
            "interaction": tot_i,
            "carino_k_t": _carino_k(port_r, bench_r),
            "by_sector": sec_breakdown,
        })

    cum_p = eq_p - 1.0
    cum_b = eq_b - 1.0
    cum_active = cum_p - cum_b
    k_total = _carino_k(cum_p, cum_b)

    linked_alloc = 0.0
    linked_select = 0.0
    linked_inter = 0.0
    linked_by_sector = {s: {"allocation": 0.0, "selection": 0.0, "interaction": 0.0} for s in sorted(all_sectors)}

    for pr in per_period:
        scale = pr["carino_k_t"] / k_total if abs(k_total) > 1e-15 else 1.0
        linked_alloc += scale * pr["allocation"]
        linked_select += scale * pr["selection"]
        linked_inter += scale * pr["interaction"]
        for s, vals in pr["by_sector"].items():
            linked_by_sector[s]["allocation"] += scale * vals["allocation"]
            linked_by_sector[s]["selection"] += scale * vals["selection"]
            linked_by_sector[s]["interaction"] += scale * vals["interaction"]

    residual = (linked_alloc + linked_select + linked_inter) - cum_active
    return {
        "n_periods": len(per_period),
        "cumulative_portfolio_return": round(cum_p, 8),
        "cumulative_benchmark_return": round(cum_b, 8),
        "cumulative_active_return": round(cum_active, 8),
        "total_allocation": round(linked_alloc, 8),
        "total_selection": round(linked_select, 8),
        "total_interaction": round(linked_inter, 8),
        "linking_residual": round(residual, 12),
        "by_sector": {
            s: {k: round(v, 8) for k, v in d.items()}
            for s, d in linked_by_sector.items()
        },
        "periods": [
            {
                "period_index": pr["period_index"],
                "portfolio_return": round(pr["portfolio_return"], 8),
                "benchmark_return": round(pr["benchmark_return"], 8),
                "active_return": round(pr["active_return"], 8),
                "allocation": round(pr["allocation"], 8),
                "selection": round(pr["selection"], 8),
                "interaction": round(pr["interaction"], 8),
            }
            for pr in per_period
        ],
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 6: Fixed-Income Tent KRD / Z-Spread / Pure Roll-Down
# ---------------------------------------------------------------------------

def _interp_spot_rate(t: float, curve_pts: list[tuple[float, float]]) -> float:
    if t <= curve_pts[0][0]:
        return curve_pts[0][1]
    if t >= curve_pts[-1][0]:
        return curve_pts[-1][1]
    for i in range(len(curve_pts) - 1):
        t0, r0 = curve_pts[i]
        t1, r1 = curve_pts[i + 1]
        if t0 <= t <= t1:
            w = (t - t0) / max(1e-12, t1 - t0)
            return r0 + w * (r1 - r0)
    return curve_pts[-1][1]


def _tent_weight(t: float, idx: int, tenors: Sequence[float]) -> float:
    tk = tenors[idx]
    if len(tenors) == 1:
        return 1.0
    if idx == 0:
        if t <= tk:
            return 1.0
        t_next = tenors[1]
        return max(0.0, (t_next - t) / max(1e-12, t_next - tk)) if t < t_next else 0.0
    if idx == len(tenors) - 1:
        if t >= tk:
            return 1.0
        t_prev = tenors[idx - 1]
        return max(0.0, (t - t_prev) / max(1e-12, tk - t_prev)) if t > t_prev else 0.0
    t_prev, t_next = tenors[idx - 1], tenors[idx + 1]
    if t <= t_prev or t >= t_next:
        return 0.0
    if t <= tk:
        return (t - t_prev) / max(1e-12, tk - t_prev)
    return (t_next - t) / max(1e-12, t_next - tk)


def fixed_income_curve_analytics(
    cashflows: Sequence[tuple[float, float]],
    spot_curve: Mapping[float, float] | Sequence[tuple[float, float]],
    *,
    market_price: float | None = None,
    key_tenors: Sequence[float] = (1.0, 2.0, 5.0, 10.0, 30.0),
    horizon_years: float = 0.25,
    bump_bp: float = 1.0,
) -> dict[str, Any]:
    """Pure-stdlib Fixed-Income Tent Key Rate Durations (KRD), Z-Spread & Pure Roll-Down.

    - `cashflows`: sequence of `(time_in_years, cashflow_amount)` with `time_in_years > 0`.
    - `spot_curve`: continuous-compounding zero curve `{tenor_years: decimal_rate}` (e.g. `0.035` for 3.5%).
    - Tent KRD partitions total effective duration across `key_tenors` such that `sum(KRD) == effective_duration`.
    - Z-Spread solves `sum_i CF_i * exp(-(r(t_i) + z) * t_i) = market_price`.
    - Pure Roll-Down isolates curve-slide price appreciation from coupon carry under unchanged spot curve.
    """
    if not _is_finite(bump_bp) or float(bump_bp) <= 0.0:
        return _invalid_input_result("bump_bp_must_be_positive_finite")
    if not _is_finite(horizon_years) or float(horizon_years) <= 0.0:
        return _invalid_input_result("horizon_years_must_be_positive_finite")
    if any(not (_is_finite(t) and _is_finite(cf)) for t, cf in cashflows):
        return _invalid_input_result("non_finite_cashflow_input")
    cfs = [(float(t), float(cf)) for t, cf in cashflows if float(t) > 0.0]
    if not cfs:
        return _invalid_input_result("cashflows_requires_positive_maturity")
    raw_pts = list(spot_curve.items()) if isinstance(spot_curve, Mapping) else list(spot_curve)
    if not raw_pts or any(not (_is_finite(k) and _is_finite(v)) for k, v in raw_pts):
        return _invalid_input_result("invalid_or_non_finite_spot_curve")
    pts = sorted((float(k), float(v)) for k, v in raw_pts)
    if any(not _is_finite(t) for t in key_tenors):
        return _invalid_input_result("non_finite_key_tenors")
    tenors = sorted(float(t) for t in key_tenors if float(t) > 0.0)
    if not tenors:
        tenors = [1.0, 2.0, 5.0, 10.0, 30.0]
    if market_price is not None and (not _is_finite(market_price) or float(market_price) <= 0.0):
        return _invalid_input_result("market_price_must_be_positive_finite")

    def _pv(z_spread: float = 0.0, bump_fn: Any = None) -> float:
        total = 0.0
        for t, cf in cfs:
            r = _interp_spot_rate(t, pts) + z_spread + (bump_fn(t) if bump_fn is not None else 0.0)
            total += cf * math.exp(-r * t)
        return total

    model_price = _pv(0.0)
    if not math.isfinite(model_price) or model_price <= 1e-12:
        return _invalid_input_result("bond_present_value_must_be_positive_finite")

    # Solve Z-Spread via bisection when market_price is given
    z_spread = 0.0
    if market_price is not None:
        mp = float(market_price)
        if mp <= 0.0:
            raise ValueError("market_price must be positive")
        lo, hi = -0.20, 1.00
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            if _pv(mid) > mp:
                lo = mid
            else:
                hi = mid
        z_spread = 0.5 * (lo + hi)

    ref_price = _pv(z_spread)
    dy = float(bump_bp) / 10000.0

    # Parallel Effective Duration & Convexity
    p_up = _pv(z_spread, lambda _t: dy)
    p_dn = _pv(z_spread, lambda _t: -dy)
    eff_dur = (p_dn - p_up) / (2.0 * ref_price * dy)
    convexity = (p_up + p_dn - 2.0 * ref_price) / (ref_price * dy * dy)

    # Tent Key Rate Durations (weights sum identically to 1.0 for every t -> sum(KRD) == eff_dur)
    krds: dict[str, float] = {}
    for idx, tk in enumerate(tenors):
        pu = _pv(z_spread, lambda t, i=idx: dy * _tent_weight(t, i, tenors))
        pd = _pv(z_spread, lambda t, i=idx: -dy * _tent_weight(t, i, tenors))
        krds[f"{tk:g}Y"] = round((pd - pu) / (2.0 * ref_price * dy), 6)

    # Pure Roll-Down over static spot curve over `horizon_years`
    h = max(1e-6, float(horizon_years))
    coupon_cash = 0.0
    pv_rolled_same_curve = 0.0
    pv_flat_yield_carry = 0.0
    # Flat-yield benchmark: same cashflows discounted at each original rate r(t_i) + z_spread over t_i - h
    for t, cf in cfs:
        r_orig = _interp_spot_rate(t, pts) + z_spread
        if t <= h:
            # Cashflow received during holding horizon, reinvested at short rate over remainder (h - t)
            r_short = _interp_spot_rate(h - t, pts) if (h - t) > 0.0 else 0.0
            coupon_cash += cf * math.exp(r_short * (h - t))
        else:
            t_rem = t - h
            r_rolled = _interp_spot_rate(t_rem, pts) + z_spread
            pv_rolled_same_curve += cf * math.exp(-r_rolled * t_rem)
            pv_flat_yield_carry += cf * math.exp(-r_orig * t_rem)

    total_horizon_return_pct = ((pv_rolled_same_curve + coupon_cash) / ref_price - 1.0) * 100.0
    carry_return_pct = ((pv_flat_yield_carry + coupon_cash) / ref_price - 1.0) * 100.0
    pure_rolldown_pct = ((pv_rolled_same_curve - pv_flat_yield_carry) / ref_price) * 100.0

    return {
        "model_price": round(model_price, 6),
        "reference_price": round(ref_price, 6),
        "z_spread_bp": round(z_spread * 10000.0, 3),
        "effective_duration": round(eff_dur, 6),
        "krd_sum": round(sum(krds.values()), 6),
        "key_rate_durations": krds,
        "convexity": round(convexity, 4),
        "horizon_years": h,
        "total_static_return_pct": round(total_horizon_return_pct, 4),
        "carry_return_pct": round(carry_return_pct, 4),
        "pure_rolldown_pct": round(pure_rolldown_pct, 4),
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 7: Convertible Bond CB-IV & OAS Inversion (Tsiveriotis-Fernandes)
# ---------------------------------------------------------------------------

def _tf_convertible_price(
    stock_price: float,
    conv_ratio: float,
    maturity_years: float,
    coupon_rate: float,
    risk_free_rate: float,
    credit_spread: float,
    volatility: float,
    *,
    face_value: float = 100.0,
    call_price: float | None = None,
    put_price: float | None = None,
    n_steps: int = 40,
) -> tuple[float, float, float]:
    """Tsiveriotis-Fernandes (1998) binomial tree separating equity (rf) & debt (rf + spread) components."""
    steps = max(8, int(n_steps))
    dt = maturity_years / float(steps)
    sigma = max(1e-4, float(volatility))
    u = math.exp(sigma * math.sqrt(dt))
    d = 1.0 / u
    growth = math.exp(risk_free_rate * dt)
    p = max(0.01, min(0.99, (growth - d) / max(1e-12, u - d)))
    q = 1.0 - p
    df_rf = math.exp(-risk_free_rate * dt)
    df_risky = math.exp(-(risk_free_rate + credit_spread) * dt)
    step_coupon = face_value * coupon_rate * dt

    # Terminal payoff at maturity
    eq_vals = [0.0] * (steps + 1)
    bd_vals = [0.0] * (steps + 1)
    redemption = face_value + step_coupon
    for j in range(steps + 1):
        s_t = stock_price * (u ** (steps - j)) * (d ** j)
        conv_v = conv_ratio * s_t
        if conv_v >= redemption:
            eq_vals[j] = conv_v
            bd_vals[j] = 0.0
        else:
            eq_vals[j] = 0.0
            bd_vals[j] = redemption

    v_step1: list[float] = [0.0, 0.0]
    v_step2: list[float] = [0.0, 0.0, 0.0]

    for i in range(steps - 1, -1, -1):
        next_eq = [0.0] * (i + 1)
        next_bd = [0.0] * (i + 1)
        # Coupons accrue over (0, T] at steps i = 1..steps (never an extra coupon at t = 0)
        node_coupon = step_coupon if i > 0 else 0.0
        for j in range(i + 1):
            s_ij = stock_price * (u ** (i - j)) * (d ** j)
            conv_v = conv_ratio * s_ij
            hold_eq = df_rf * (p * eq_vals[j] + q * eq_vals[j + 1])
            hold_bd = df_risky * (p * bd_vals[j] + q * bd_vals[j + 1]) + node_coupon
            hold_tot = hold_eq + hold_bd

            # Issuer soft/hard call constraint (holder can force conversion upon call)
            if call_price is not None and hold_tot > call_price:
                if conv_v >= call_price:
                    hold_eq, hold_bd = conv_v, 0.0
                else:
                    hold_eq, hold_bd = 0.0, call_price
                hold_tot = hold_eq + hold_bd

            # Holder put floor
            if put_price is not None and hold_tot < put_price:
                hold_eq, hold_bd = 0.0, put_price
                hold_tot = put_price

            # Voluntary conversion
            if conv_v > hold_tot:
                next_eq[j], next_bd[j] = conv_v, 0.0
            else:
                next_eq[j], next_bd[j] = hold_eq, hold_bd

        eq_vals, bd_vals = next_eq, next_bd
        if i == 2:
            v_step2 = [eq_vals[k] + bd_vals[k] for k in range(3)]
        elif i == 1:
            v_step1 = [eq_vals[k] + bd_vals[k] for k in range(2)]

    price = eq_vals[0] + bd_vals[0]
    s_u = stock_price * u
    s_d = stock_price * d
    delta = (v_step1[0] - v_step1[1]) / max(1e-12, s_u - s_d)
    s_uu = stock_price * u * u
    s_dd = stock_price * d * d
    d1 = (v_step2[0] - v_step2[1]) / max(1e-12, s_uu - stock_price)
    d2 = (v_step2[1] - v_step2[2]) / max(1e-12, stock_price - s_dd)
    gamma = (d1 - d2) / max(1e-12, 0.5 * (s_uu - s_dd))
    return price, delta, gamma


def convertible_bond_iv_oas(
    market_price: float,
    stock_price: float,
    conversion_price: float,
    *,
    maturity_years: float = 3.0,
    coupon_rate: float = 0.015,
    risk_free_rate: float = 0.02,
    credit_spread: float = 0.025,
    volatility: float = 0.30,
    face_value: float = 100.0,
    call_trigger_ratio: float | None = 1.30,
    put_trigger_ratio: float | None = 0.70,
    n_steps: int = 40,
) -> dict[str, Any]:
    """Invert Convertible Bond Implied Volatility (CB-IV) & Option-Adjusted Spread (OAS)."""
    required_pos = (market_price, stock_price, conversion_price, maturity_years, face_value)
    all_scalars = (
        *required_pos,
        coupon_rate,
        risk_free_rate,
        credit_spread,
        volatility,
        *(v for v in (call_trigger_ratio, put_trigger_ratio) if v is not None),
    )
    if any(not _is_finite(v) for v in all_scalars) or any(float(v) <= 0.0 for v in required_pos) or float(volatility) <= 0.0:
        return _invalid_input_result("invalid_or_non_finite_convertible_inputs")

    conv_ratio = face_value / conversion_price
    parity = conv_ratio * stock_price
    conv_premium_pct = ((market_price / parity) - 1.0) * 100.0
    call_px = (face_value * call_trigger_ratio) if call_trigger_ratio is not None else None
    put_px = (face_value * put_trigger_ratio) if put_trigger_ratio is not None else None

    # Straight bond floor (pure debt discounted at rf + credit_spread)
    dt_f = maturity_years / float(max(1, int(round(maturity_years))))
    n_c = max(1, int(round(maturity_years / dt_f)))
    y_disc = risk_free_rate + credit_spread
    bond_floor = sum(
        (face_value * coupon_rate * dt_f) * math.exp(-y_disc * (k * dt_f)) for k in range(1, n_c + 1)
    ) + face_value * math.exp(-y_disc * maturity_years)

    theo_price, delta, gamma = _tf_convertible_price(
        stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, credit_spread, volatility,
        face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
    )

    # 1. Invert CB-IV holding credit_spread fixed
    lo_iv, hi_iv = 0.01, 2.50
    p_lo, _, _ = _tf_convertible_price(
        stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, credit_spread, lo_iv,
        face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
    )
    p_hi, _, _ = _tf_convertible_price(
        stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, credit_spread, hi_iv,
        face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
    )
    implied_vol: float | None = None
    if p_lo <= market_price <= p_hi:
        a, b = lo_iv, hi_iv
        for _ in range(55):
            mid = 0.5 * (a + b)
            pm, _, _ = _tf_convertible_price(
                stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, credit_spread, mid,
                face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
            )
            if pm < market_price:
                a = mid
            else:
                b = mid
        implied_vol = round(0.5 * (a + b), 6)

    # 2. Invert OAS holding volatility fixed (price decreases monotonically with credit_spread)
    lo_s, hi_s = -0.05, 0.50
    ps_lo, _, _ = _tf_convertible_price(
        stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, lo_s, volatility,
        face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
    )
    ps_hi, _, _ = _tf_convertible_price(
        stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, hi_s, volatility,
        face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
    )
    oas_bp: float | None = None
    if ps_hi <= market_price <= ps_lo:
        a, b = lo_s, hi_s
        for _ in range(55):
            mid = 0.5 * (a + b)
            pm, _, _ = _tf_convertible_price(
                stock_price, conv_ratio, maturity_years, coupon_rate, risk_free_rate, mid, volatility,
                face_value=face_value, call_price=call_px, put_price=put_px, n_steps=n_steps,
            )
            if pm > market_price:
                a = mid
            else:
                b = mid
        oas_bp = round(0.5 * (a + b) * 10000.0, 2)

    return {
        "market_price": round(market_price, 4),
        "theoretical_price": round(theo_price, 4),
        "parity": round(parity, 4),
        "bond_floor": round(bond_floor, 4),
        "conversion_premium_pct": round(conv_premium_pct, 3),
        "delta": round(delta, 5),
        "gamma": round(gamma, 6),
        "implied_volatility": implied_vol,
        "implied_volatility_pct": round(implied_vol * 100.0, 3) if implied_vol is not None else None,
        "oas_bp": oas_bp,
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Recipe 8: ETF 3-Layer Tracking Error & Tracking Difference Attribution
# ---------------------------------------------------------------------------

def etf_tracking_error_attribution(
    etf_returns: Sequence[float],
    index_returns: Sequence[float],
    *,
    nav_returns: Sequence[float] | None = None,
    ter_ann_pct: float = 0.0,
    cash_drag_ann_pct: float = 0.0,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """Decompose ETF tracking error & tracking difference into 3 orthogonal layers:

      1. Fee & Cash Drag Layer (deterministic TER + cash drag per period).
      2. NAV Portfolio Replication Layer (`NAV - Index - fee_cash_drag`: sampling, taxes, rebalancing).
      3. Secondary-Market Premium/Discount Layer (`Price - NAV`: intraday/closing microstructure noise).
    """
    n = len(etf_returns)
    if n < 2 or len(index_returns) != n:
        return _invalid_input_result("etf_and_index_returns_must_have_equal_length_ge_2")
    if not _is_finite(periods_per_year) or float(periods_per_year) <= 0.0:
        return _invalid_input_result("periods_per_year_must_be_positive_finite")
    if not (_is_finite(ter_ann_pct) and _is_finite(cash_drag_ann_pct)):
        return _invalid_input_result("non_finite_fee_or_cash_drag")
    if not (_all_finite_1d(etf_returns) and _all_finite_1d(index_returns)):
        return _invalid_input_result("non_finite_etf_or_index_returns")
    if nav_returns is not None and len(nav_returns) == n and not _all_finite_1d(nav_returns):
        return _invalid_input_result("non_finite_nav_returns")
    etf_r = [float(x) for x in etf_returns]
    idx_r = [float(x) for x in index_returns]
    nav_r = [float(x) for x in nav_returns] if (nav_returns is not None and len(nav_returns) == n) else list(etf_r)

    fee_cash_per_p = -((float(ter_ann_pct) + float(cash_drag_ann_pct)) / 100.0) / float(periods_per_year)
    layer1_fee_cash = [fee_cash_per_p] * n
    layer2_nav_repl = [(nav_r[t] - idx_r[t]) - fee_cash_per_p for t in range(n)]
    layer3_prem_disc = [etf_r[t] - nav_r[t] for t in range(n)]
    total_active = [etf_r[t] - idx_r[t] for t in range(n)]

    def _ann_mean_pct(xs: list[float]) -> float:
        return (sum(xs) / float(n)) * float(periods_per_year) * 100.0

    def _ann_vol_pct(xs: list[float]) -> float:
        mu = sum(xs) / float(n)
        v = sum((x - mu) ** 2 for x in xs) / max(1, n - 1)
        return math.sqrt(max(0.0, v) * float(periods_per_year)) * 100.0

    def _var(xs: list[float]) -> float:
        mu = sum(xs) / float(n)
        return sum((x - mu) ** 2 for x in xs) / max(1, n - 1)

    tot_td = _ann_mean_pct(total_active)
    l1_td = _ann_mean_pct(layer1_fee_cash)
    l2_td = _ann_mean_pct(layer2_nav_repl)
    l3_td = _ann_mean_pct(layer3_prem_disc)

    tot_var = _var(total_active)
    v2 = _var(layer2_nav_repl)
    v3 = _var(layer3_prem_disc)
    cov23 = (
        sum(
            (layer2_nav_repl[t] - sum(layer2_nav_repl) / n) * (layer3_prem_disc[t] - sum(layer3_prem_disc) / n)
            for t in range(n)
        )
        / max(1, n - 1)
    )

    return {
        "n_periods": n,
        "has_separate_nav": nav_returns is not None and len(nav_returns) == n,
        "total_tracking_difference_ann_pct": round(tot_td, 4),
        "total_tracking_error_ann_pct": round(_ann_vol_pct(total_active), 4),
        "layers": {
            "fee_and_cash_drag": {
                "td_ann_pct": round(l1_td, 4),
                "te_ann_pct": 0.0,
                "ter_ann_pct": round(float(ter_ann_pct), 4),
                "cash_drag_ann_pct": round(float(cash_drag_ann_pct), 4),
            },
            "nav_replication": {
                "td_ann_pct": round(l2_td, 4),
                "te_ann_pct": round(_ann_vol_pct(layer2_nav_repl), 4),
                "variance_share_pct": round((v2 / tot_var) * 100.0, 2) if tot_var > 1e-18 else 0.0,
            },
            "secondary_premium_discount": {
                "td_ann_pct": round(l3_td, 4),
                "te_ann_pct": round(_ann_vol_pct(layer3_prem_disc), 4),
                "variance_share_pct": round((v3 / tot_var) * 100.0, 2) if tot_var > 1e-18 else 0.0,
            },
        },
        "nav_prem_covariance_share_pct": round((2.0 * cov23 / tot_var) * 100.0, 2) if tot_var > 1e-18 else 0.0,
        "td_identity_residual_pct": round((l1_td + l2_td + l3_td) - tot_td, 10),
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Causal Online 3-State Jump Model (Viterbi DP) & 16-Dir Sliced Wasserstein
# (Shared with `regime_axes.py`; strictly locked to `direction_mode = "vol_only"`)
# ---------------------------------------------------------------------------

def _as_feature_rows(observations: Sequence[Any]) -> list[list[float]]:
    rows: list[list[float]] = []
    dim: int | None = None
    for obs in observations:
        if isinstance(obs, (int, float)) and not isinstance(obs, bool):
            val = float(obs)
            if not math.isfinite(val):
                continue
            vec = [val]
        elif isinstance(obs, Sequence) and not isinstance(obs, (str, bytes)):
            vec = [float(x) for x in obs if _is_finite(x)]
            if len(vec) != len(obs) or not vec:
                continue
        else:
            continue
        if dim is None:
            dim = len(vec)
        if len(vec) == dim:
            rows.append(vec)
    return rows


def fit_causal_jump_model(
    observations: Sequence[Any],
    *,
    n_states: int = 3,
    jump_penalty: float = 5.0,
    min_window: int = 20,
    max_iter: int = 15,
) -> dict[str, Any]:
    """Strictly causal online 3-state Statistical Jump Model (Viterbi DP, locked `vol_only`).

    Uses ONLY the provided historical observation window `observations` to estimate state
    centroids and solve the exact penalized Viterbi path, returning ONLY the terminal state
    `current_state` at the end of the causal window.
    """
    k = max(2, min(5, int(n_states)))
    lam = max(0.0, float(jump_penalty))
    rows = _as_feature_rows(observations)
    t_len = len(rows)
    state_labels = {0: "calm", 1: "transition", 2: "stress"}

    if t_len < max(k * 3, int(min_window)):
        return {
            "status": "insufficient_history",
            "n_obs": t_len,
            "n_states": k,
            "current_state": None,
            "current_state_label": None,
            "n_jumps": 0,
            "jump_penalty": lam,
            "vol_multiplier_hint": 1.0,
            "direction_mode": "vol_only",
            "promoted": False,
        }

    dim = len(rows[0])
    # Causal standardization strictly inside the provided historical window
    means = [sum(rows[t][d] for t in range(t_len)) / float(t_len) for d in range(dim)]
    stds = [
        math.sqrt(max(1e-12, sum((rows[t][d] - means[d]) ** 2 for t in range(t_len)) / float(t_len)))
        for d in range(dim)
    ]
    z_rows = [[(rows[t][d] - means[d]) / stds[d] for d in range(dim)] for t in range(t_len)]

    # Deterministic quantile-based centroid initialization ordered by stress intensity
    scores_order = sorted(range(t_len), key=lambda t: sum(z_rows[t]) / float(dim))
    centroids = [
        list(z_rows[scores_order[min(t_len - 1, int((s + 0.5) * t_len / k))]])
        for s in range(k)
    ]

    path = [0] * t_len
    for _ in range(max(1, int(max_iter))):
        # Exact Viterbi DP: min sum_t ||z_t - mu_{s_t}||^2 + lam * 1{s_t != s_{t-1}}
        dp = [[0.0] * k for _ in range(t_len)]
        back = [[0] * k for _ in range(t_len)]
        for s in range(k):
            dp[0][s] = sum((z_rows[0][d] - centroids[s][d]) ** 2 for d in range(dim))
        for t in range(1, t_len):
            zt = z_rows[t]
            for s in range(k):
                emit = sum((zt[d] - centroids[s][d]) ** 2 for d in range(dim))
                best_prev = 0
                best_cost = dp[t - 1][0] + (0.0 if s == 0 else lam)
                for sp in range(1, k):
                    cand = dp[t - 1][sp] + (0.0 if s == sp else lam)
                    if cand < best_cost:
                        best_cost = cand
                        best_prev = sp
                dp[t][s] = best_cost + emit
                back[t][s] = best_prev

        new_path = [0] * t_len
        cur_s = min(range(k), key=lambda s: dp[t_len - 1][s])
        new_path[t_len - 1] = cur_s
        for t in range(t_len - 1, 0, -1):
            cur_s = back[t][cur_s]
            new_path[t - 1] = cur_s

        if new_path == path:
            break
        path = new_path

        # Update state centroids
        for s in range(k):
            idxs = [t for t in range(t_len) if path[t] == s]
            if idxs:
                centroids[s] = [
                    sum(z_rows[t][d] for t in idxs) / float(len(idxs))
                    for d in range(dim)
                ]

    # Canonical state ordering: 0 = lowest stress/mean, k-1 = highest stress/mean
    order_s = sorted(range(k), key=lambda s: sum(centroids[s]) / float(dim))
    remap = {old: new for new, old in enumerate(order_s)}
    canon_path = [remap[s] for s in path]
    canon_centroids = [[round(v, 4) for v in centroids[old]] for old in order_s]

    term_state = canon_path[-1]
    n_jumps = sum(1 for t in range(1, t_len) if canon_path[t] != canon_path[t - 1])
    vol_hint = 1.0 if term_state == 0 else (1.12 if term_state == 1 else 1.32)

    return {
        "status": "ok",
        "n_obs": t_len,
        "n_states": k,
        "feature_dim": dim,
        "current_state": term_state,
        "current_state_label": state_labels.get(term_state, f"state_{term_state}"),
        "state_counts": {s: canon_path.count(s) for s in range(k)},
        "centroids_z": canon_centroids,
        "n_jumps": n_jumps,
        "jump_penalty": lam,
        "vol_multiplier_hint": vol_hint,
        "direction_mode": "vol_only",
        "promoted": False,
    }


def _wasserstein_1d(xs: list[float], ys: list[float]) -> float:
    """Exact 1D Wasserstein-1 distance between two empirical distributions (arbitrary sizes)."""
    sx = sorted(xs)
    sy = sorted(ys)
    nx, ny = len(sx), len(sy)
    ix = iy = 0
    cdf_x = cdf_y = 0.0
    events = sorted(set(sx + sy))
    if len(events) <= 1:
        return 0.0
    dist = 0.0
    prev = events[0]
    for pt in events:
        dist += abs(cdf_x - cdf_y) * (pt - prev)
        while ix < nx and sx[ix] <= pt:
            ix += 1
        while iy < ny and sy[iy] <= pt:
            iy += 1
        cdf_x = ix / float(nx)
        cdf_y = iy / float(ny)
        prev = pt
    return dist


def sliced_wasserstein_shift(
    ref_samples: Sequence[Any],
    cur_samples: Sequence[Any],
    *,
    n_projections: int = 16,
    seed: int = 42,
    shift_threshold: float = 0.75,
) -> dict[str, Any]:
    """16-direction Sliced Wasserstein-1 regime distribution shift detector (locked `vol_only`)."""
    ref_rows = _as_feature_rows(ref_samples)
    cur_rows = _as_feature_rows(cur_samples)
    if len(ref_rows) < 5 or len(cur_rows) < 5 or len(ref_rows[0]) != len(cur_rows[0]):
        return {
            "status": "insufficient_samples",
            "n_ref": len(ref_rows),
            "n_cur": len(cur_rows),
            "n_projections": int(n_projections),
            "swd_1": None,
            "normalized_shift": None,
            "regime_shift_detected": False,
            "vol_multiplier_hint": 1.0,
            "direction_mode": "vol_only",
            "promoted": False,
        }

    dim = len(ref_rows[0])
    n_proj = max(1, int(n_projections))

    # Standardize strictly using the historical reference window (zero lookahead!)
    ref_means = [sum(r[d] for r in ref_rows) / float(len(ref_rows)) for d in range(dim)]
    ref_stds = [
        math.sqrt(max(1e-12, sum((r[d] - ref_means[d]) ** 2 for r in ref_rows) / float(len(ref_rows))))
        for d in range(dim)
    ]
    z_ref = [[(r[d] - ref_means[d]) / ref_stds[d] for d in range(dim)] for r in ref_rows]
    z_cur = [[(r[d] - ref_means[d]) / ref_stds[d] for d in range(dim)] for r in cur_rows]

    rng = random.Random(int(seed))
    w1_vals: list[float] = []
    for _ in range(n_proj):
        if dim == 1:
            unit = [1.0]
        else:
            raw_u = [rng.gauss(0.0, 1.0) for _ in range(dim)]
            norm_u = math.sqrt(sum(v * v for v in raw_u))
            unit = [v / norm_u for v in raw_u] if norm_u > 1e-12 else [1.0 / math.sqrt(dim)] * dim
        proj_ref = [_dot(r, unit) for r in z_ref]
        proj_cur = [_dot(r, unit) for r in z_cur]
        w1_vals.append(_wasserstein_1d(proj_ref, proj_cur))

    swd = sum(w1_vals) / float(len(w1_vals))
    detected = swd >= float(shift_threshold)
    vol_hint = round(max(1.0, min(1.50, 1.0 + 0.25 * max(0.0, swd - 0.35))), 4)

    return {
        "status": "ok",
        "n_ref": len(ref_rows),
        "n_cur": len(cur_rows),
        "feature_dim": dim,
        "n_projections": n_proj,
        "swd_1": round(swd, 6),
        "normalized_shift": round(swd, 6),
        "shift_threshold": float(shift_threshold),
        "regime_shift_detected": detected,
        "vol_multiplier_hint": vol_hint,
        "direction_mode": "vol_only",
        "promoted": False,
    }


__all__ = [
    "alphalens_factor_diagnostics",
    "brinson_fachler_carino_attribution",
    "convertible_bond_iv_oas",
    "etf_tracking_error_attribution",
    "fit_causal_jump_model",
    "fixed_income_curve_analytics",
    "meucci_entropy_pooling",
    "nco_herc_cdar_dro_optimize",
    "quantstats_reader_risk_metrics",
    "sliced_wasserstein_shift",
    "woodbury_black_litterman",
]

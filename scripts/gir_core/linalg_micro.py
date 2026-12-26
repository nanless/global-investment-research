"""Zero-Dependency Linear Algebra, Root-Finding & Statistics Micro-Kernel (100% Pure Stdlib).

Provides numerically stable, deterministic building blocks shared across valuation, portfolio,
risk, and actuarial modules without NumPy or SciPy:
  - `cholesky_decomp`: symmetric positive-definite Cholesky factorization `A = L @ L.T`.
  - `cholesky_solve`: linear solve `A x = b` via Cholesky forward/back substitution.
  - `jacobi_eigen_symmetric`: cyclic Jacobi eigendecomposition of real symmetric matrices.
  - `brentq_root`: classic Brent root-finder matching `scipy.optimize.brentq` guarantees.
  - `project_simplex_duchi`: O(n log n) exact Euclidean projection onto `{w >= 0, sum(w) = z}`.
  - `spearman_rank`: tie-aware average-rank Spearman correlation coefficient.
  - `quantile_linear`: Type-7 linear-interpolation quantile matching NumPy/R defaults.
"""

from __future__ import annotations

import math
from typing import Callable, Sequence


def _validate_square_matrix(matrix: Sequence[Sequence[float]]) -> list[list[float]]:
    n = len(matrix)
    if n == 0:
        raise ValueError("Matrix must be non-empty")
    out: list[list[float]] = []
    for i, row in enumerate(matrix):
        if len(row) != n:
            raise ValueError(f"Matrix must be square ({n}x{n}), row {i} has length {len(row)}")
        vals = [float(x) for x in row]
        if any(not math.isfinite(x) for x in vals):
            raise ValueError(f"Matrix row {i} contains non-finite value")
        out.append(vals)
    return out


def cholesky_decomp(
    matrix: Sequence[Sequence[float]],
    *,
    jitter: float = 0.0,
    sym_tol: float = 1e-9,
) -> list[list[float]]:
    """Compute lower-triangular Cholesky factor `L` such that `L @ L.T == A`."""
    a = _validate_square_matrix(matrix)
    n = len(a)
    if any(isinstance(v, bool) for v in (jitter, sym_tol)):
        raise ValueError("Numeric parameters to cholesky_decomp must not be booleans")
    if not math.isfinite(jitter) or jitter < 0.0:
        raise ValueError(f"jitter must be finite and >= 0, got {jitter!r}")
    if not math.isfinite(float(sym_tol)) or float(sym_tol) < 0.0:
        raise ValueError(f"sym_tol must be finite and >= 0, got {sym_tol!r}")
    for i in range(n):
        for j in range(i + 1, n):
            if abs(a[i][j] - a[j][i]) > sym_tol * max(1.0, abs(a[i][j]), abs(a[j][i])):
                raise ValueError(f"Matrix is not symmetric at ({i},{j}): {a[i][j]} vs {a[j][i]}")

    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = sum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                diag = a[i][i] + jitter - s
                if diag <= 0.0 or not math.isfinite(diag):
                    raise ValueError(f"Matrix is not positive definite at pivot {i} (diag={diag!r})")
                lower[i][j] = math.sqrt(diag)
            else:
                lower[i][j] = (a[i][j] - s) / lower[j][j]
    return lower


def cholesky_solve(
    matrix_or_l: Sequence[Sequence[float]],
    b: Sequence[float],
    *,
    is_lower_factor: bool = False,
    jitter: float = 0.0,
) -> list[float]:
    """Solve `A x = b` for symmetric positive-definite `A` (or precomputed lower factor `L`)."""
    if isinstance(jitter, bool):
        raise ValueError("Numeric parameter jitter to cholesky_solve must not be a boolean")
    rhs = [float(x) for x in b]
    if any(not math.isfinite(x) for x in rhs):
        raise ValueError("Right-hand side vector b contains non-finite value")
    lower = (
        _validate_square_matrix(matrix_or_l)
        if is_lower_factor
        else cholesky_decomp(matrix_or_l, jitter=jitter)
    )
    n = len(lower)
    if len(rhs) != n:
        raise ValueError(f"Dimension mismatch: matrix is {n}x{n}, b has length {len(rhs)}")

    # Forward substitution: L y = b
    y = [0.0] * n
    for i in range(n):
        if lower[i][i] == 0.0:
            raise ValueError(f"Zero diagonal in lower factor at index {i}")
        s = sum(lower[i][k] * y[k] for k in range(i))
        y[i] = (rhs[i] - s) / lower[i][i]

    # Back substitution: L.T x = y
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = sum(lower[k][i] * x[k] for k in range(i + 1, n))
        x[i] = (y[i] - s) / lower[i][i]
    return x


def jacobi_eigen_symmetric(
    matrix: Sequence[Sequence[float]],
    *,
    tol: float = 1e-12,
    max_sweeps: int = 100,
    sym_tol: float = 1e-9,
) -> tuple[list[float], list[list[float]]]:
    """Compute eigenvalues and orthonormal eigenvectors of a real symmetric matrix via Jacobi rotations.

    Returns `(eigenvalues, eigenvectors)` sorted in descending order of `eigenvalues`, where
    column `j` (`[eigenvectors[i][j] for i in range(n)]`) is the unit eigenvector for `eigenvalues[j]`.
    """
    a = _validate_square_matrix(matrix)
    n = len(a)
    if any(isinstance(v, bool) for v in (tol, max_sweeps, sym_tol)):
        raise ValueError("Numeric parameters to jacobi_eigen_symmetric must not be booleans")
    if not math.isfinite(float(tol)) or float(tol) <= 0.0:
        raise ValueError(f"tol must be positive finite, got {tol!r}")
    if not math.isfinite(float(sym_tol)) or float(sym_tol) < 0.0:
        raise ValueError(f"sym_tol must be finite and >= 0, got {sym_tol!r}")
    if not isinstance(max_sweeps, int) or max_sweeps < 1:
        raise ValueError(f"max_sweeps must be an integer >= 1, got {max_sweeps!r}")
    for i in range(n):
        for j in range(i + 1, n):
            if abs(a[i][j] - a[j][i]) > sym_tol * max(1.0, abs(a[i][j]), abs(a[j][i])):
                raise ValueError(f"Matrix is not symmetric at ({i},{j}): {a[i][j]} vs {a[j][i]}")
            avg = 0.5 * (a[i][j] + a[j][i])
            a[i][j] = avg
            a[j][i] = avg

    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    if n == 1:
        return [a[0][0]], v

    for _ in range(max_sweeps):
        max_off = 0.0
        for p in range(n - 1):
            for q in range(p + 1, n):
                apq = a[p][q]
                if abs(apq) > max_off:
                    max_off = abs(apq)
                if abs(apq) <= tol:
                    continue
                app = a[p][p]
                aqq = a[q][q]
                tau = (aqq - app) / (2.0 * apq)
                t = (1.0 / (tau + math.hypot(1.0, tau))) if tau >= 0.0 else (-1.0 / (-tau + math.hypot(1.0, tau)))
                c = 1.0 / math.hypot(1.0, t)
                s = t * c
                a[p][p] = app - t * apq
                a[q][q] = aqq + t * apq
                a[p][q] = 0.0
                a[q][p] = 0.0

                for r in range(n):
                    if r == p or r == q:
                        continue
                    arp = a[r][p]
                    arq = a[r][q]
                    a[r][p] = c * arp - s * arq
                    a[p][r] = a[r][p]
                    a[r][q] = s * arp + c * arq
                    a[q][r] = a[r][q]

                for r in range(n):
                    vrp = v[r][p]
                    vrq = v[r][q]
                    v[r][p] = c * vrp - s * vrq
                    v[r][q] = s * vrp + c * vrq

        if max_off <= tol:
            break

    order = sorted(range(n), key=lambda idx: a[idx][idx], reverse=True)
    evals = [a[idx][idx] for idx in order]
    evecs = [[v[r][idx] for idx in order] for r in range(n)]
    return evals, evecs


def brentq_root(
    func: Callable[[float], float],
    a: float,
    b: float,
    *,
    xtol: float = 1e-12,
    rtol: float = 8.881784197001252e-16,
    max_iter: int = 100,
) -> float:
    """Find a root of continuous scalar function `func` on bracket `[a, b]` using Brent's method."""
    if any(isinstance(v, bool) for v in (a, b, xtol, rtol, max_iter)):
        raise ValueError("Numeric parameters to brentq_root must not be booleans")
    xa = float(a)
    xb = float(b)
    xt = float(xtol)
    rt = float(rtol)
    if not (math.isfinite(xa) and math.isfinite(xb)):
        raise ValueError("Bracket endpoints must be finite")
    if not (math.isfinite(xt) and math.isfinite(rt)) or xt <= 0.0 or rt <= 0.0:
        raise ValueError("xtol and rtol must be positive finite numbers")
    if not isinstance(max_iter, int) or max_iter < 1:
        raise ValueError(f"max_iter must be an integer >= 1, got {max_iter!r}")

    fa = float(func(xa))
    fb = float(func(xb))
    if not (math.isfinite(fa) and math.isfinite(fb)):
        raise ValueError("Function values at bracket endpoints must be finite")
    if fa == 0.0:
        return xa
    if fb == 0.0:
        return xb
    if (fa > 0.0 and fb > 0.0) or (fa < 0.0 and fb < 0.0):
        raise ValueError(f"func(a)={fa} and func(b)={fb} must have opposite signs")

    xc = xa
    fc = fa
    d = xb - xa
    e = d

    for _ in range(max_iter):
        if (fb > 0.0 and fc > 0.0) or (fb < 0.0 and fc < 0.0):
            xc = xa
            fc = fa
            d = xb - xa
            e = d
        if abs(fc) < abs(fb):
            xa, xb, xc = xb, xc, xb
            fa, fb, fc = fb, fc, fb

        tol = 2.0 * rt * abs(xb) + 0.5 * xt
        xm = 0.5 * (xc - xb)
        if abs(xm) <= tol or fb == 0.0:
            return xb

        if abs(e) >= tol and abs(fa) > abs(fb):
            s = fb / fa
            if xa == xc:
                p = 2.0 * xm * s
                q = 1.0 - s
            else:
                q = fa / fc
                r = fb / fc
                p = s * (2.0 * xm * q * (q - r) - (xb - xa) * (r - 1.0))
                q = (q - 1.0) * (r - 1.0) * (s - 1.0)
            if p > 0.0:
                q = -q
            p = abs(p)
            cond1 = 2.0 * p < min(3.0 * xm * q - abs(tol * q), abs(e * q))
            if cond1:
                e = d
                d = p / q
            else:
                d = xm
                e = d
        else:
            d = xm
            e = d

        xa = xb
        fa = fb
        if abs(d) > tol:
            xb += d
        else:
            xb += math.copysign(tol, xm)
        fb = float(func(xb))
        if not math.isfinite(fb):
            raise ValueError(f"Function returned non-finite value at x={xb}")

    raise RuntimeError(f"brentq_root failed to converge within {max_iter} iterations")


def project_simplex_duchi(v: Sequence[float], *, z: float = 1.0) -> list[float]:
    """Euclidean projection of vector `v` onto simplex `{w >= 0 : sum(w) == z}` (Duchi et al. 2008)."""
    if isinstance(z, bool):
        raise ValueError("Simplex radius z must not be a boolean")
    vals = [float(x) for x in v]
    if not vals:
        raise ValueError("Input vector v must be non-empty")
    if any(not math.isfinite(x) for x in vals):
        raise ValueError("Input vector v contains non-finite value")
    target = float(z)
    if not math.isfinite(target) or target <= 0.0:
        raise ValueError(f"Simplex radius z must be positive finite, got {z!r}")

    u = sorted(vals, reverse=True)
    cssv = 0.0
    rho = -1
    theta = 0.0
    for idx, ui in enumerate(u, start=1):
        cssv += ui
        t = (cssv - target) / idx
        if ui - t > 0.0:
            rho = idx
            theta = t
    if rho < 0:
        # Defensive fallback (should not happen for finite v and z > 0)
        return [target / len(vals)] * len(vals)
    return [max(x - theta, 0.0) for x in vals]


def _average_ranks(values: Sequence[float]) -> list[float]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def spearman_rank(x: Sequence[float], y: Sequence[float]) -> float:
    """Compute tie-aware Spearman rank correlation coefficient in `[-1.0, 1.0]`."""
    xs = [float(v) for v in x]
    ys = [float(v) for v in y]
    if len(xs) != len(ys):
        raise ValueError(f"Length mismatch: len(x)={len(xs)} != len(y)={len(ys)}")
    n = len(xs)
    if n < 2:
        raise ValueError("Need at least 2 observations for Spearman rank correlation")
    if any(not math.isfinite(v) for v in xs) or any(not math.isfinite(v) for v in ys):
        raise ValueError("Inputs must contain only finite numbers")

    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    mean_x = sum(rx) / n
    mean_y = sum(ry) / n
    dx = [r - mean_x for r in rx]
    dy = [r - mean_y for r in ry]
    var_x = sum(d * d for d in dx)
    var_y = sum(d * d for d in dy)
    if var_x <= 0.0 or var_y <= 0.0:
        raise ValueError("Spearman rank correlation is undefined for constant input")
    cov = sum(a * b for a, b in zip(dx, dy))
    corr = cov / math.sqrt(var_x * var_y)
    return max(-1.0, min(1.0, corr))


def quantile_linear(values: Sequence[float], q: float) -> float:
    """Compute Type-7 linear-interpolated quantile `q in [0, 1]` (matches NumPy/R default)."""
    if isinstance(q, bool):
        raise ValueError("Quantile q must not be a boolean")
    vals = [float(v) for v in values]
    if not vals:
        raise ValueError("values must be non-empty")
    if any(not math.isfinite(v) for v in vals):
        raise ValueError("values must contain only finite numbers")
    qf = float(q)
    if not math.isfinite(qf) or qf < 0.0 or qf > 1.0:
        raise ValueError(f"Quantile q must be in [0, 1], got {q!r}")

    ordered = sorted(vals)
    n = len(ordered)
    if n == 1:
        return ordered[0]
    pos = (n - 1) * qf
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    frac = pos - lo
    return ordered[lo] + frac * (ordered[hi] - ordered[lo])


__all__ = [
    "brentq_root",
    "cholesky_decomp",
    "cholesky_solve",
    "jacobi_eigen_symmetric",
    "project_simplex_duchi",
    "quantile_linear",
    "spearman_rank",
]

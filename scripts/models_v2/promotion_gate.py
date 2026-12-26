"""Hardened 6-Gate Anti-Goodhart / Anti-p-Hacking Portal Promotion Gate.

Enforces strict institutional promotion discipline before ANY directional factor,
macro regime axis, or trading signal may graduate from `"vol_only"` / `"shadow_suppressed"`
to `"reader_promoted"` on the portal:

  Gate 1 (`gate1_pit_canary`):
      Explicit `pit_timestamp_ok is True` (fail-closed default False) + `t_pub <= t_decision`
      PIT audit + bit-exact truncation canary (`max_abs_diff == 0.0` on t <= t_0) + `t + h`
      maturity queue enforcement.
  Gate 2 (`gate2_effective_sample_and_regimes`):
      Strict `horizon >= 1`, `n_eval >= 1` (rejecting <=0 and NaN/Inf to `shadow_suppressed`),
      `N_eff = floor(n_eval / h) >= 20` (`<12` hard-suppressed `"shadow_accumulating"`,
      `12..19` `"lab_exploratory_only"`) AND `>= 2` volatility regimes
      (`max/min 60d vol >= 1.8x` + drawdown `>= 10%` or rate shock `>= 75bp`).
  Gate 3 (`gate3_calibration_and_scoring`):
      Deterministic `n_eff = n_eval // h` (never trusting caller-spoofed `n_eff`),
      effective-sample coverage tolerance `|c_hat - (1 - alpha)| <= 1.96*sqrt(alpha*(1-alpha)/N_eff) + 0.02`,
      fail-closed non-overlapping PIT KS uniformity `p >= 0.05` (rejecting any NaN/Inf/out-of-range),
      and proper-scoring beat (`crps_skill > 0` OR `brier_skill_score > 0` with Murphy `reliability <= 0.025`).
  Gate 4 (`gate4_skill_and_multiple_testing`):
      100% delegated to canonical `scripts/models_v2/scoring.py` for Hansen-Hodrick + HLN +
      Student-t(N_eff - 1) Diebold-Mariano / Clark-West (`p < 0.05`, fail-closed `skill_positive = False`),
      Benjamini-Hochberg FDR (`q <= 0.10`, explicit `m_family >= 1`, `bh_q >= p_skill` and
      `bh_q >= min(1.0, p_skill * m_family)` unless genuine `family_p_values` supplied), and
      hardened Deflated Sharpe Ratio (`DSR >= 0.95`, explicit `m_trials >= 1`, strict `dsr_n_obs <= n_eff`).
  Gate 5 (`gate5_net_economic_feasibility`):
      Real China/HK/US statutory friction floors (cannot undercut schedule or pass negative turnover),
      consistent CGT on net realized positive gain (zero asymmetric daily clipping), `2x` slippage
      stress test (`net_sharpe >= bench + 0.15` OR signed `net_cvar_2x > bench_cvar` improvement).
  Gate 6 (`gate6_stress_and_perturbation_stability`):
      Strictly positive `base_score > 0.0`, +/-20% parameter perturbation (`{0.8x, 1.0x, 1.2x}`)
      with ZERO sign flips and worst-case retention `>= 70%`, plus tail stress MDD `<= 1.0x`
      benchmark and zero `NaN`/`Inf` blow-ups.

Zero third-party dependencies; 100% pure Python stdlib. All statistical inference delegates
to `scripts/models_v2/scoring.py` (Single Source of Truth).
"""

from __future__ import annotations

import math
from datetime import date, datetime
import hashlib
import json
from typing import Any, Callable, Sequence

from . import scoring

# Canonical China / HK / US / UCITS execution & tax friction schedule (Gate 5 SSOT)
MARKET_FRICTION_SCHEDULE: dict[str, dict[str, Any]] = {
    "a_stock": {
        "trade_cost_bps": 20.0,
        "div_wht_rate": 0.0,
        "cgt_rate": 0.0,
        "qdii_premium_threshold_pct": None,
        "note": "A股直投：单边约20bp综合摩擦（含卖出0.05%印花税+佣金冲击）",
    },
    "a_etf": {
        "trade_cost_bps": 10.0,
        "div_wht_rate": 0.0,
        "cgt_rate": 0.0,
        "qdii_premium_threshold_pct": None,
        "note": "境内场内ETF：免印花税、现金分红免个税，单边约10bp综合摩擦",
    },
    "hk_southbound": {
        "trade_cost_bps": 43.0,
        "div_wht_rate": 0.20,
        "cgt_rate": 0.0,
        "qdii_premium_threshold_pct": None,
        "note": "港股通南向：43bp交易与换汇综合摩擦 + 20%股息个税（红筹可达28%）",
    },
    "qdii": {
        "trade_cost_bps": 15.0,
        "div_wht_rate": 0.0,
        "cgt_rate": 0.0,
        "qdii_premium_threshold_pct": 0.5,
        "note": "境内QDII：15bp场内交易摩擦 + 溢价率超0.5%部分全额计入交易拖累",
    },
    "us_offshore": {
        "trade_cost_bps": 10.0,
        "div_wht_rate": 0.10,
        "cgt_rate": 0.20,
        "qdii_premium_threshold_pct": None,
        "note": "离岸美股（W-8BEN）：10bp摩擦 + 10%美股预扣/20%CRS资本利得税",
    },
    "ucits_acc": {
        "trade_cost_bps": 12.0,
        "div_wht_rate": 0.15,
        "cgt_rate": 0.20,
        "qdii_premium_threshold_pct": None,
        "note": "爱尔兰累积UCITS：12bp摩擦 + 15%基金层WHT + 20%CRS卖出CGT",
    },
    "ucits_dist": {
        "trade_cost_bps": 12.0,
        "div_wht_rate": 0.32,
        "cgt_rate": 0.20,
        "qdii_premium_threshold_pct": None,
        "note": "爱尔兰分红UCITS(如EQQQ)：12bp摩擦 + 32%实际股息税 + 20%CRS卖出CGT",
    },
}


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_nan_or_inf(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and not math.isfinite(float(val))


def _parse_int(val: Any) -> int | None:
    """Strictly parse a finite integer without ever raising on NaN/Inf/str/bool."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            return None
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if not math.isfinite(f) or not f.is_integer():
            return None
        return int(f)
    return None


def _parse_finite_float(val: Any) -> float | None:
    """Strictly parse a finite real number without raising on NaN/Inf/bool/garbage."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        try:
            f = float(val.strip())
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


# ---------------------------------------------------------------------------
# Thin backward-compatible wrappers delegating 100% to `scoring.py` SSOT
# ---------------------------------------------------------------------------

def student_t_two_sided_pvalue(t_stat: float, df: int) -> float:
    """Exact two-sided Student-t p-value delegated to `scoring.student_t_two_sided_p`."""
    if not _is_finite_number(t_stat) or not _is_finite_number(df) or float(df) <= 0.0:
        return 1.0
    return scoring.student_t_two_sided_p(float(t_stat), float(df))


def hansen_hodrick_long_run_var(series: Sequence[float], *, max_lag: int) -> tuple[float, str]:
    """Long-run variance delegated to canonical `scoring._hansen_hodrick_hln_stats`."""
    n = len(series)
    if n < 2:
        return 0.0, "insufficient_effective_blocks"
    h = max(1, int(max_lag) + 1)
    st = scoring._hansen_hodrick_hln_stats(series, horizon=h)
    lrv = (float(st["se"]) * float(st["hln_factor"])) ** 2 * float(n)
    return lrv, str(st["variance_method"])


def diebold_mariano_hh_hln(
    loss_model: Sequence[float],
    loss_bench: Sequence[float],
    *,
    horizon: int = 1,
) -> dict[str, Any]:
    """HH+HLN+Student-t(N_eff - 1) Diebold-Mariano test delegated 100% to `scoring.diebold_mariano`."""
    res = scoring.diebold_mariano(loss_model, loss_bench, horizon=horizon)
    t_hln = float(res["dm_t_stat"])
    hln_f = float(res["hln_factor"])
    raw_t = (t_hln / hln_f) if hln_f > 0.0 else 0.0
    if res["variance_method"] == "insufficient_effective_blocks":
        p_one_beat = 1.0
    else:
        p_one_beat = scoring.student_t_one_sided_p(t_hln, int(res["df"]), upper=False)
    return {
        "n": res["n"],
        "horizon": res["horizon"],
        "n_eff": res["non_overlapping_eval_blocks"],
        "df": res["df"],
        "variance_estimator": res["variance_method"],
        "variance_method": res["variance_method"],
        "hln_factor": res["hln_factor"],
        "mean_loss_diff": res["mean_loss_diff"],
        "hac_se": res["hac_se"],
        "dm_t_stat": res["dm_t_stat"],
        "dm_t_stat_raw": round(raw_t, 4),
        "dm_t_stat_hln": res["dm_t_stat"],
        "p_value": res["p_value"],
        "p_value_one_sided_beat": round(p_one_beat, 6),
        "skill_pct": res["skill_pct"],
        "status": res["status"],
        "model_beats_benchmark": float(res["mean_loss_diff"]) < 0.0,
    }


def clark_west_test(
    e_bench: Sequence[float],
    e_model: Sequence[float],
    yhat_bench: Sequence[float],
    yhat_model: Sequence[float],
    *,
    horizon: int = 1,
) -> dict[str, Any]:
    """Clark-West (2007) nested-model MSPE-adjusted test delegated 100% to `scoring.clark_west_from_errors`."""
    res = scoring.clark_west_from_errors(e_bench, e_model, yhat_bench, yhat_model, horizon=horizon)
    return {
        "n": res["n"],
        "horizon": res["horizon"],
        "n_eff": res["non_overlapping_eval_blocks"],
        "df": res["df"],
        "variance_estimator": res["variance_method"],
        "variance_method": res["variance_method"],
        "hln_factor": res["hln_factor"],
        "mean_cw_diff": res["mean_f"],
        "cw_t_stat_hln": res["cw_t_stat"],
        "p_value": res["p_value_one_sided"],
        "p_value_two_sided": res["p_value_two_sided"],
        "status": res["status"],
        "model_beats_benchmark": float(res["mean_f"]) > 0.0,
    }


def benjamini_hochberg_fdr(p_values: Sequence[float], *, q_level: float = 0.10) -> dict[str, Any]:
    """Exact step-up Benjamini-Hochberg FDR control delegated 100% to `scoring.benjamini_hochberg_fdr`."""
    res = scoring.benjamini_hochberg_fdr(p_values, q=q_level)
    return {
        "m_family": res["n_tests"],
        "q_level": res["q_level"],
        "q_values": [round(float(x), 6) for x in res["adjusted_p_values"]],
        "rejected": list(res["rejected"]),
    }


def deflated_sharpe_ratio(
    sharpe_ratio: float,
    *,
    n_obs: int,
    m_trials: int = 1,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: float = 252.0,
    sharpe_is_annualized: bool = True,
    trial_sharpe_std: float | None = None,
) -> dict[str, Any]:
    """Bailey & Lopez de Prado (2014) DSR delegated 100% to hardened `scoring.deflated_sharpe_ratio`."""
    n_obs_int = _parse_int(n_obs)
    m_int = _parse_int(m_trials)

    def _fail(status: str) -> dict[str, Any]:
        return {
            "dsr": 0.0,
            "z_stat": 0.0,
            "e_max_z": 0.0,
            "sr_star_ann": None,
            "observed_sr_ann": None,
            "m_trials": m_int if (m_int is not None and m_int >= 1) else 0,
            "n_obs": n_obs_int if (n_obs_int is not None and n_obs_int >= 0) else 0,
            "passed": False,
            "status": status,
        }

    if (
        not _is_finite_number(sharpe_ratio)
        or not _is_finite_number(skewness)
        or not _is_finite_number(kurtosis)
        or not _is_finite_number(periods_per_year)
        or float(periods_per_year) <= 0.0
        or n_obs_int is None
        or n_obs_int < 3
        or m_int is None
        or m_int < 1
    ):
        return _fail("invalid_input")
    if trial_sharpe_std is not None and (not _is_finite_number(trial_sharpe_std) or float(trial_sharpe_std) < 0.0):
        return _fail("invalid_trial_sharpe_std")

    ann_scale = math.sqrt(float(periods_per_year)) if sharpe_is_annualized else 1.0
    sr_per = float(sharpe_ratio) / ann_scale
    sr_trials_var = (
        (float(trial_sharpe_std) / ann_scale) ** 2
        if (trial_sharpe_std is not None and float(trial_sharpe_std) > 0.0)
        else 0.0
    )
    res = scoring.deflated_sharpe_ratio(
        sr_per,
        sr_trials_var,
        n_eff=float(n_obs_int),
        m_trials=m_int,
        skewness=float(skewness),
        kurtosis=float(kurtosis),
    )
    sr_star_ann = (
        round(float(res["sr_benchmark_max"]) * ann_scale, 4)
        if _is_finite_number(res.get("sr_benchmark_max"))
        else None
    )
    if res["status"] != "ok":
        return {
            "dsr": 0.0,
            "z_stat": 0.0,
            "e_max_z": res["e_max_z"],
            "sr_star_ann": sr_star_ann,
            "observed_sr_ann": round(sr_per * ann_scale, 4),
            "m_trials": m_int,
            "n_obs": n_obs_int,
            "passed": False,
            "status": res["status"],
        }
    return {
        "dsr": res["dsr"],
        "z_stat": res["z_stat"],
        "e_max_z": res["e_max_z"],
        "sr_star_ann": sr_star_ann,
        "observed_sr_ann": round(sr_per * ann_scale, 4),
        "m_trials": m_int,
        "n_obs": n_obs_int,
        "passed": bool(res["passes_95"]),
        "status": res["status"],
    }


def kolmogorov_smirnov_uniform(u_values: Sequence[float], *, stride: int = 1) -> dict[str, Any]:
    """One-sample Kolmogorov-Smirnov uniformity test on strictly non-overlapping PIT values.

    Fails closed (`passed = False, p_value = 0.0`) on ANY NaN/Inf or out-of-range value
    anywhere in `u_values`, or invalid `stride < 1`.
    """
    step = _parse_int(stride)
    if step is None or step < 1:
        return {"n_non_overlapping": 0, "ks_stat": None, "p_value": 0.0, "passed": False, "has_nan_inf": True}

    clean_all: list[float] = []
    for raw_u in u_values:
        if not _is_finite_number(raw_u):
            return {"n_non_overlapping": 0, "ks_stat": None, "p_value": 0.0, "passed": False, "has_nan_inf": True}
        uf = float(raw_u)
        if uf < 0.0 or uf > 1.0:
            return {"n_non_overlapping": 0, "ks_stat": None, "p_value": 0.0, "passed": False, "has_nan_inf": False}
        clean_all.append(uf)

    sub = sorted(clean_all[i] for i in range(0, len(clean_all), step))
    n = len(sub)
    if n < 5:
        return {"n_non_overlapping": n, "ks_stat": None, "p_value": 0.0, "passed": False, "has_nan_inf": False}
    d_max = 0.0
    for i, u in enumerate(sub, start=1):
        d_plus = (i / n) - u
        d_minus = u - ((i - 1) / n)
        d_max = max(d_max, d_plus, d_minus)
    root_n = math.sqrt(n)
    lam = (root_n + 0.12 + 0.11 / root_n) * d_max
    if lam <= 1e-9:
        p_val = 1.0
    else:
        s = 0.0
        for k in range(1, 101):
            term = math.exp(-2.0 * (k * k) * (lam * lam))
            s += term if (k % 2 == 1) else -term
            if term < 1e-12:
                break
        p_val = max(0.0, min(1.0, 2.0 * s))
    return {
        "n_non_overlapping": n,
        "ks_stat": round(d_max, 5),
        "p_value": round(p_val, 6),
        "passed": p_val >= 0.05,
        "has_nan_inf": False,
    }


# ---------------------------------------------------------------------------
# Hardened 6 Promotion Gates (Zero Goodhart Bypasses, Fail-Closed on NaN/Inf)
# ---------------------------------------------------------------------------

def gate1_pit_canary(report: dict[str, Any]) -> dict[str, Any]:
    """Gate 1: Explicit pit_timestamp_ok=True + t_pub <= t_decision + bit-exact canary + t+h maturity."""
    reasons: list[str] = []
    has_nan_inf = False

    # 1a. Timestamp causality t_pub <= t_decision (explicit pit_timestamp_ok MUST be True!)
    raw_pv = report.get("pit_violations")
    pit_viol_valid = True
    if raw_pv is None:
        pit_violations = 0
    else:
        pv_parsed = _parse_int(raw_pv)
        if pv_parsed is None or pv_parsed < 0:
            if _is_nan_or_inf(raw_pv):
                has_nan_inf = True
            pit_violations = -1
            pit_viol_valid = False
        else:
            pit_violations = pv_parsed

    timestamps = report.get("pit_timestamps")
    if not isinstance(timestamps, (list, tuple)) or not timestamps:
        pit_viol_valid = False
    else:
        for pair in timestamps:
            try:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise ValueError
                publication, decision = (datetime.fromisoformat(stamp) for stamp in pair)
                if publication.tzinfo is None or decision.tzinfo is None or publication > decision:
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                pit_violations = max(0, pit_violations) + 1

    pit_timestamp_ok = (report.get("pit_timestamp_ok") is True) and pit_viol_valid and (pit_violations == 0)
    if not pit_timestamp_ok:
        reasons.append(
            f"PIT时间因果未显式通过或存在违例（pit_timestamp_ok={report.get('pit_timestamp_ok')!r}, "
            f"pit_violations={pit_violations}，须显式为 True 且 t_pub <= t_decision）"
        )

    # 1b. Bit-exact truncation canary (max_abs_diff == 0.0 on t <= t_0)
    max_abs_diff = report.get("truncation_canary_max_abs_diff")
    if _is_nan_or_inf(max_abs_diff):
        has_nan_inf = True
    full_s = report.get("canary_full_series")
    trunc_s = report.get("canary_truncated_series")
    if isinstance(full_s, Sequence) and isinstance(trunc_s, Sequence) and not isinstance(full_s, (str, bytes)) and not isinstance(trunc_s, (str, bytes)) and len(trunc_s) > 0:
        if len(full_s) < len(trunc_s):
            max_abs_diff = float("inf")
        else:
            diffs = []
            for a, b in zip(full_s[: len(trunc_s)], trunc_s):
                if not (_is_finite_number(a) and _is_finite_number(b)):
                    has_nan_inf = True
                    diffs.append(float("inf"))
                else:
                    diffs.append(abs(float(a) - float(b)))
            max_abs_diff = max(diffs) if diffs else 0.0
    canary_ok = (
        isinstance(full_s, (tuple, list)) and isinstance(trunc_s, (tuple, list))
        and 0 < len(trunc_s) < len(full_s)
        and _is_finite_number(max_abs_diff) and float(max_abs_diff) == 0.0
        and ("truncation_canary_max_abs_diff" not in report or
             (_is_finite_number(report["truncation_canary_max_abs_diff"])
              and report["truncation_canary_max_abs_diff"] == 0))
    )
    if not canary_ok:
        reasons.append(f"截断金丝雀检验未过（max_abs_diff={max_abs_diff!r} != 0.0，疑似前视泄露）")

    # 1c. t+h maturity queue enforcement
    maturity_enforced = report.get("maturity_queue_enforced") is True
    raw_mv = report.get("maturity_violations")
    mv_valid = True
    if raw_mv is None:
        maturity_violations = 0
    else:
        mv_parsed = _parse_int(raw_mv)
        if mv_parsed is None or mv_parsed < 0:
            if _is_nan_or_inf(raw_mv):
                has_nan_inf = True
            maturity_violations = -1
            mv_valid = False
        else:
            maturity_violations = mv_parsed
    maturity_ok = maturity_enforced and mv_valid and (maturity_violations == 0)
    if not maturity_ok:
        reasons.append(f"t+h成熟队列未严格执行（enforced={maturity_enforced}, violations={maturity_violations}）")

    # 1d. Optional LLM pretraining knowledge-cutoff anti-memorization check
    llm_used = report.get("llm_used") is True
    raw_llm_cutoff = report.get("llm_knowledge_cutoff_date")
    llm_cutoff_iso: str | None = None
    llm_leakage_ok = True
    if llm_used:
        def _parse_iso_day_strict(val: Any) -> date | None:
            if isinstance(val, datetime):
                return val.date()
            if isinstance(val, date):
                return val
            if isinstance(val, str) and len(val.strip()) >= 10:
                try:
                    return date.fromisoformat(val.strip()[:10])
                except ValueError:
                    return None
            return None

        cutoff_day = _parse_iso_day_strict(raw_llm_cutoff)
        if cutoff_day is None:
            llm_leakage_ok = False
            reasons.append(
                f"LLM参与评估但缺少有效的知识截止日期 llm_knowledge_cutoff_date={raw_llm_cutoff!r}，无法排除预训练记忆泄露"
            )
        else:
            llm_cutoff_iso = cutoff_day.isoformat()
            raw_ev_dates: list[Any] = []
            if report.get("event_date") is not None:
                raw_ev_dates.append(report.get("event_date"))
            if isinstance(report.get("event_dates"), (list, tuple)):
                raw_ev_dates.extend(report["event_dates"])
            if not raw_ev_dates and isinstance(timestamps, (list, tuple)):
                for pair in timestamps:
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        raw_ev_dates.append(pair[1])
            if not raw_ev_dates:
                llm_leakage_ok = False
                reasons.append("LLM参与评估但缺少待核事件日期 event_date，拒绝放行")
            else:
                leaked_days: list[str] = []
                for ev_raw in raw_ev_dates:
                    ev_day = _parse_iso_day_strict(ev_raw)
                    if ev_day is None:
                        llm_leakage_ok = False
                        reasons.append(f"LLM评估事件日期非法：{ev_raw!r}")
                        break
                    if ev_day <= cutoff_day:
                        leaked_days.append(ev_day.isoformat())
                if leaked_days:
                    llm_leakage_ok = False
                    reasons.append(
                        f"疑似LLM预训练记忆泄露：事件日期 {leaked_days[0]} <= 知识截止日 {llm_cutoff_iso}（共{len(leaked_days)}条），强制阻断"
                    )

    passed = (not has_nan_inf) and pit_timestamp_ok and canary_ok and maturity_ok and llm_leakage_ok
    out_g1: dict[str, Any] = {
        "gate": "G1_pit_canary",
        "passed": passed,
        "has_nan_inf": has_nan_inf,
        "pit_violations": pit_violations,
        "truncation_canary_max_abs_diff": float(max_abs_diff) if _is_finite_number(max_abs_diff) else max_abs_diff,
        "maturity_queue_enforced": maturity_enforced,
        "maturity_violations": maturity_violations,
        "reasons": reasons,
    }
    if llm_used or raw_llm_cutoff is not None:
        out_g1["llm_used"] = llm_used
        out_g1["llm_knowledge_cutoff_date"] = llm_cutoff_iso
        out_g1["llm_leakage_ok"] = llm_leakage_ok
    return out_g1


def gate2_effective_sample_and_regimes(report: dict[str, Any]) -> dict[str, Any]:
    """Gate 2: Strict horizon>=1, n_eval>=1, N_eff = floor(n_eval / h) >= 20 AND >= 2 vol regimes."""
    reasons: list[str] = []
    has_nan_inf = False

    raw_h = report.get("horizon")
    raw_n_eval = report.get("n_eval")
    h_parsed = _parse_int(raw_h)
    n_eval_parsed = _parse_int(raw_n_eval)
    if _is_nan_or_inf(raw_h):
        has_nan_inf = True
    if _is_nan_or_inf(raw_n_eval):
        has_nan_inf = True

    inputs_valid = (h_parsed is not None and h_parsed >= 1) and (n_eval_parsed is not None and n_eval_parsed >= 1)
    if h_parsed is None or h_parsed < 1:
        reasons.append(f"预测期限 horizon 非法（{raw_h!r}，须为 >= 1 的有限整数）")
    if n_eval_parsed is None or n_eval_parsed < 1:
        reasons.append(f"评估样本数 n_eval 非法（{raw_n_eval!r}，须为 >= 1 的有限整数）")

    if inputs_valid:
        h = h_parsed
        n_eval = n_eval_parsed
        n_eff = n_eval // h
    else:
        h = h_parsed if (h_parsed is not None and h_parsed >= 1) else 0
        n_eval = n_eval_parsed if (n_eval_parsed is not None and n_eval_parsed >= 0) else 0
        n_eff = 0

    if n_eff < 12:
        sample_tier = "shadow_accumulating"
        reasons.append(f"有效独立样本不足（N_eff={n_eff} < 12，强制影子累积抑制）")
    elif n_eff < 20:
        sample_tier = "lab_exploratory_only"
        reasons.append(f"有效独立样本处于探索区间（N_eff={n_eff} in [12, 19]，仅限实验室观察）")
    else:
        sample_tier = "eligible"

    # Compute vol regime ratio from raw 60d vol series if supplied, else explicit vol_60d_ratio
    vol_60d_series = report.get("realized_vol_60d")
    vol_ratio = report.get("vol_60d_ratio")
    if _is_nan_or_inf(vol_ratio):
        has_nan_inf = True
        vol_ratio = None
    if isinstance(vol_60d_series, Sequence) and not isinstance(vol_60d_series, (str, bytes)):
        if any(_is_nan_or_inf(v) for v in vol_60d_series):
            has_nan_inf = True
            vol_ratio = None
        else:
            clean_v = [float(v) for v in vol_60d_series if _is_finite_number(v) and float(v) > 0.0]
            if len(clean_v) >= 2:
                vol_ratio = max(clean_v) / min(clean_v)

    raw_dd = report.get("max_drawdown_pct")
    raw_rs = report.get("rate_shock_bp")
    if _is_nan_or_inf(raw_dd) or _is_nan_or_inf(raw_rs):
        has_nan_inf = True
    max_dd = abs(float(raw_dd)) if _is_finite_number(raw_dd) else 0.0
    rate_shock_bp = abs(float(raw_rs)) if _is_finite_number(raw_rs) else 0.0

    # Strict `is not None` check so explicit vol_regimes_covered=0 NEVER falls through to 2!
    raw_vrc = report.get("vol_regimes_covered")
    if raw_vrc is not None:
        vrc_parsed = _parse_int(raw_vrc)
        if vrc_parsed is None:
            if _is_nan_or_inf(raw_vrc):
                has_nan_inf = True
            vol_regimes_covered = 0
        else:
            vol_regimes_covered = vrc_parsed
    else:
        vol_regimes_covered = 2 if (_is_finite_number(vol_ratio) and float(vol_ratio) >= 1.8) else 1

    vol_ratio_ok = _is_finite_number(vol_ratio) and float(vol_ratio) >= 1.8
    stress_event_ok = (max_dd >= 10.0) or (rate_shock_bp >= 75.0)
    regimes_ok = vol_ratio_ok and stress_event_ok and (vol_regimes_covered >= 2)
    if not vol_ratio_ok:
        reasons.append(f"60日波动体制跨度不足（max/min={vol_ratio!r} < 1.8x）")
    if not stress_event_ok:
        reasons.append(f"样本未经历充分压力体制（最大回撤 {max_dd:.1f}% < 10% 且利率冲击 {rate_shock_bp:.0f}bp < 75bp）")
    if vol_regimes_covered < 2:
        reasons.append(f"覆盖波动体制数 {vol_regimes_covered} < 2")

    passed = (not has_nan_inf) and inputs_valid and (n_eff >= 20) and regimes_ok
    return {
        "gate": "G2_effective_sample_and_regimes",
        "passed": passed,
        "has_nan_inf": has_nan_inf,
        "n_eval": n_eval,
        "horizon": h,
        "n_eff": n_eff,
        "sample_tier": sample_tier,
        "vol_60d_ratio": round(float(vol_ratio), 3) if _is_finite_number(vol_ratio) else None,
        "max_drawdown_pct": round(max_dd, 2),
        "rate_shock_bp": round(rate_shock_bp, 1),
        "vol_regimes_covered": vol_regimes_covered,
        "reasons": reasons,
    }


def gate3_calibration_and_scoring(report: dict[str, Any]) -> dict[str, Any]:
    """Gate 3: Deterministic n_eff=n_eval//h coverage tolerance + fail-closed PIT KS + CRPS/Brier beat."""
    reasons: list[str] = []
    has_nan_inf = False

    raw_h = report.get("horizon")
    raw_n_eval = report.get("n_eval")
    h_parsed = _parse_int(raw_h)
    n_eval_parsed = _parse_int(raw_n_eval)
    if _is_nan_or_inf(raw_h) or _is_nan_or_inf(raw_n_eval):
        has_nan_inf = True

    # Deterministic n_eff = n_eval // h ONLY (NEVER trust caller-spoofed report["n_eff"]!)
    n_eff = (n_eval_parsed // h_parsed) if (h_parsed is not None and h_parsed >= 1 and n_eval_parsed is not None and n_eval_parsed >= 1) else 0

    raw_alpha = report.get("alpha")
    if raw_alpha is None:
        alpha = 0.20
        alpha_valid = True
    else:
        alpha_f = _parse_finite_float(raw_alpha)
        if _is_nan_or_inf(raw_alpha):
            has_nan_inf = True
        if alpha_f is not None and 0.0 < alpha_f < 1.0:
            alpha = alpha_f
            alpha_valid = True
        else:
            alpha = 0.20
            alpha_valid = False
            reasons.append(f"名义尾部水平 alpha 非法（{raw_alpha!r}，须位于 (0, 1)）")
    nominal = 1.0 - alpha

    # 3a. Effective-sample coverage tolerance
    raw_cov = report.get("coverage")
    if _is_nan_or_inf(raw_cov):
        has_nan_inf = True
    if raw_cov is None and report.get("coverage_pct") is not None:
        if _is_nan_or_inf(report.get("coverage_pct")):
            has_nan_inf = True
        elif _is_finite_number(report.get("coverage_pct")):
            raw_cov = float(report["coverage_pct"]) / 100.0

    if n_eff >= 1 and alpha_valid:
        tol: float | None = 1.96 * math.sqrt(alpha * (1.0 - alpha) / float(n_eff)) + 0.02
        cov_ok = (
            _is_finite_number(raw_cov)
            and 0.0 <= float(raw_cov) <= 1.0
            and abs(float(raw_cov) - nominal) <= tol
        )
    else:
        tol = None
        cov_ok = False
    if not cov_ok:
        tol_str = f"±{tol:.4f}" if tol is not None else "N/A"
        reasons.append(f"区间覆盖率越界或样本无效（coverage={raw_cov!r}, nominal={nominal:.2f}, tol={tol_str} @ N_eff={n_eff}）")

    # 3b. Non-overlapping PIT KS uniformity p >= 0.05 (fail-closed on any NaN/Inf!)
    ks_detail = None
    pit_u = report.get("pit_u_values")
    if isinstance(pit_u, Sequence) and not isinstance(pit_u, (str, bytes)) and len(pit_u) > 0:
        stride_val = h_parsed if (h_parsed is not None and h_parsed >= 1) else 0
        ks_detail = kolmogorov_smirnov_uniform(pit_u, stride=stride_val)
        if ks_detail.get("has_nan_inf"):
            has_nan_inf = True
        ks_p = ks_detail["p_value"]
        ks_ok = bool(ks_detail["passed"]) and not has_nan_inf and len(pit_u) == n_eval_parsed
    else:
        ks_p = report.get("pit_ks_p_value")
        if _is_nan_or_inf(ks_p):
            has_nan_inf = True
        ks_ok = False  # A summary p-value cannot establish sample identity.
    if not ks_ok:
        reasons.append(f"非重叠PIT均匀性KS检验未过（p={ks_p!r} < 0.05 或含非法值）")

    # 3c. Proper scoring rule beat: CRPS skill > 0 OR (BSS > 0 AND Murphy reliability <= 0.025)
    crps_skill = report.get("crps_skill")
    if _is_nan_or_inf(crps_skill):
        has_nan_inf = True
    if crps_skill is None and report.get("crps_skill_pct") is not None:
        if _is_nan_or_inf(report.get("crps_skill_pct")):
            has_nan_inf = True
        elif _is_finite_number(report.get("crps_skill_pct")):
            crps_skill = float(report["crps_skill_pct"]) / 100.0
    crps_ok = _is_finite_number(crps_skill) and float(crps_skill) > 0.0

    bss = report.get("brier_skill_score")
    reliability = report.get("murphy_reliability")
    if _is_nan_or_inf(bss) or _is_nan_or_inf(reliability):
        has_nan_inf = True
    if (bss is None or reliability is None) and report.get("probs") and report.get("outcomes"):
        probs_in = report["probs"]
        outs_in = report["outcomes"]
        if (
            isinstance(probs_in, Sequence)
            and isinstance(outs_in, Sequence)
            and len(probs_in) == len(outs_in)
            and all(_is_finite_number(p) for p in probs_in)
            and all(_is_finite_number(o) for o in outs_in)
        ):
            bd = scoring.brier_decomposition(probs_in, outs_in)
            bss = bd["brier_skill_score"]
            reliability = bd["reliability"]
        else:
            has_nan_inf = True
    brier_ok = (
        _is_finite_number(bss)
        and float(bss) > 0.0
        and _is_finite_number(reliability)
        and 0.0 <= float(reliability) <= 0.025
    )

    scoring_ok = crps_ok or brier_ok
    if not scoring_ok:
        reasons.append(
            f"严格评分规则未胜出（crps_skill={crps_skill!r}, bss={bss!r}, reliability={reliability!r}）"
        )

    passed = (not has_nan_inf) and (n_eff >= 1) and cov_ok and ks_ok and scoring_ok
    return {
        "gate": "G3_calibration_and_scoring",
        "passed": passed,
        "has_nan_inf": has_nan_inf,
        "n_eff": n_eff,
        "coverage": round(float(raw_cov), 4) if _is_finite_number(raw_cov) else None,
        "nominal_coverage": round(nominal, 4),
        "coverage_tolerance": round(tol, 4) if tol is not None else None,
        "pit_ks_p_value": round(float(ks_p), 6) if _is_finite_number(ks_p) else None,
        "pit_ks_detail": ks_detail,
        "crps_skill": round(float(crps_skill), 6) if _is_finite_number(crps_skill) else None,
        "brier_skill_score": round(float(bss), 6) if _is_finite_number(bss) else None,
        "murphy_reliability": round(float(reliability), 6) if _is_finite_number(reliability) else None,
        "reasons": reasons,
    }


def gate4_skill_and_multiple_testing(report: dict[str, Any]) -> dict[str, Any]:
    """Gate 4: HH+HLN+Student-t DM/CW p<0.05 + BH-FDR q<=0.10 + hardened DSR>=0.95 (dsr_n_obs <= n_eff)."""
    reasons: list[str] = []
    has_nan_inf = False

    raw_h = report.get("horizon")
    raw_n_eval = report.get("n_eval")
    h_parsed = _parse_int(raw_h)
    n_eval_parsed = _parse_int(raw_n_eval)
    if _is_nan_or_inf(raw_h) or _is_nan_or_inf(raw_n_eval):
        has_nan_inf = True

    h = h_parsed if (h_parsed is not None and h_parsed >= 1) else 0
    n_eval = n_eval_parsed if (n_eval_parsed is not None and n_eval_parsed >= 1) else 0
    # Deterministic n_eff = n_eval // h (NEVER trust spoofed report["n_eff"]!)
    n_eff = (n_eval // h) if (h >= 1 and n_eval >= 1) else 0

    # 4a. HH+HLN+Student-t DM or Clark-West test (100% delegated to scoring.py)
    dm_res = None
    cw_res = None
    p_skill: Any = None
    skill_positive = False

    loss_m = report.get("loss_model")
    loss_b = report.get("loss_bench")
    if (
        isinstance(loss_m, Sequence)
        and isinstance(loss_b, Sequence)
        and not isinstance(loss_m, (str, bytes))
        and not isinstance(loss_b, (str, bytes))
        and len(loss_m) == len(loss_b)
        and len(loss_m) >= 5
        and h >= 1
    ):
        if all(_is_finite_number(x) for x in loss_m) and all(_is_finite_number(x) for x in loss_b):
            dm_res = diebold_mariano_hh_hln(loss_m, loss_b, horizon=h)
            p_skill = dm_res["p_value"]
            skill_positive = bool(dm_res["model_beats_benchmark"])
        else:
            has_nan_inf = True
    elif (
        all(
            isinstance(report.get(k), Sequence) and not isinstance(report.get(k), (str, bytes))
            for k in ("e_bench", "e_model", "yhat_bench", "yhat_model")
        )
        and h >= 1
    ):
        eb, em, yb, ym = report["e_bench"], report["e_model"], report["yhat_bench"], report["yhat_model"]
        if len(eb) == len(em) == len(yb) == len(ym) and len(eb) >= 5:
            if all(_is_finite_number(x) for seq in (eb, em, yb, ym) for x in seq):
                cw_res = clark_west_test(eb, em, yb, ym, horizon=h)
                p_skill = cw_res["p_value"]
                skill_positive = bool(cw_res["model_beats_benchmark"])
            else:
                has_nan_inf = True
    else:
        p_skill = report.get("dm_p_value") if report.get("dm_p_value") is not None else report.get("cw_p_value")
        if _is_nan_or_inf(p_skill):
            has_nan_inf = True
        # Fail-closed: skill_positive defaults to False when omitted!
        if "skill_positive" in report:
            skill_positive = report["skill_positive"] is True
        elif _is_finite_number(report.get("mean_loss_diff")):
            skill_positive = float(report["mean_loss_diff"]) < 0.0
        else:
            skill_positive = False

    raw_sample = dm_res or cw_res
    sample_aligned = raw_sample is not None and raw_sample.get("n") == n_eval
    if not sample_aligned:
        reasons.append("原始配对损失或嵌套检验序列缺失，或条数与评估样本不一致")
    skill_ok = (
        sample_aligned and
        (not has_nan_inf)
        and (n_eff >= 2)
        and _is_finite_number(p_skill)
        and (0.0 <= float(p_skill) < 0.05)
        and skill_positive
    )
    if not skill_ok:
        reasons.append(f"HH+HLN+Student-t检验未显著胜出（p={p_skill!r}, skill_positive={skill_positive}, N_eff={n_eff}）")

    # 4b. Benjamini-Hochberg FDR q <= 0.10 across explicit M_family >= 1 tested models
    family_ps = report.get("family_p_values")
    family_provided = family_ps is not None
    has_family_seq = (
        isinstance(family_ps, Sequence)
        and not isinstance(family_ps, (str, bytes))
        and len(family_ps) > 0
    )
    family_valid = False
    family_invalid = False
    if family_provided:
        if not has_family_seq:
            family_invalid = True
            if _is_nan_or_inf(family_ps):
                has_nan_inf = True
        elif any(not _is_finite_number(p) for p in family_ps):
            family_invalid = True
            has_nan_inf = True
        elif not all(0.0 <= float(p) <= 1.0 for p in family_ps):
            family_invalid = True
        else:
            family_valid = True

    raw_m_family = report.get("m_family")
    if raw_m_family is not None:
        m_family_parsed = _parse_int(raw_m_family)
        if _is_nan_or_inf(raw_m_family):
            has_nan_inf = True
        m_family_valid = (m_family_parsed is not None) and (m_family_parsed >= 1)
        if m_family_valid and family_valid and m_family_parsed < len(family_ps):
            m_family_valid = False
    elif family_valid:
        m_family_parsed = len(family_ps)
        m_family_valid = True
    else:
        m_family_parsed = None
        m_family_valid = False

    m_family_out = m_family_parsed if (m_family_parsed is not None and m_family_parsed >= 1) else 0
    bh_q: float | None = 1.0
    fdr_ok = False

    if family_invalid:
        bh_q = 1.0
        fdr_ok = False
        reasons.append("family_p_values 包含越界(<0 或 >1)、非数值或 NaN/Inf 项，拒绝通过")
    elif not m_family_valid:
        reasons.append(f"m_family 非法或缺失（m_family={raw_m_family!r}，须显式 >= 1 或提供有效 family_p_values）")
    elif not (_is_finite_number(p_skill) and 0.0 <= float(p_skill) <= 1.0):
        reasons.append("缺少有效的检验 p 值，无法完成 Benjamini-Hochberg FDR 验收")
    elif family_valid:
        raw_tidx = report.get("family_target_index", 0)
        tidx = _parse_int(raw_tidx)
        if _is_nan_or_inf(raw_tidx):
            has_nan_inf = True
        if tidx is None or tidx < 0 or tidx >= len(family_ps):
            bh_q = 1.0
            fdr_ok = False
            reasons.append(f"family_target_index 越界或非法（{raw_tidx!r}）")
        else:
            eff_family_ps = [float(p) for p in family_ps]
            eff_family_ps[tidx] = max(eff_family_ps[tidx], float(p_skill))
            bh = benjamini_hochberg_fdr(eff_family_ps, q_level=0.10)
            raw_q = float(bh["q_values"][tidx])
            if m_family_out > len(eff_family_ps):
                raw_q = min(1.0, raw_q * (float(m_family_out) / float(len(eff_family_ps))))
            # BH adjusted q-value can NEVER be smaller than the candidate's own p_skill!
            bh_q = max(raw_q, float(p_skill))
            fdr_ok = (not has_nan_inf) and (bh_q <= 0.10)
    else:
        # Without genuine family_p_values, enforce BOTH bh_q >= p_skill AND bh_q >= min(1.0, p_skill * m_family)
        conservative_q = min(1.0, float(p_skill) * float(m_family_out))
        raw_bh_q = report.get("bh_q_value")
        if raw_bh_q is not None:
            if not _is_finite_number(raw_bh_q) or not (0.0 <= float(raw_bh_q) <= 1.0):
                if _is_nan_or_inf(raw_bh_q):
                    has_nan_inf = True
                bh_q = 1.0
                fdr_ok = False
            else:
                bh_q = max(float(raw_bh_q), float(p_skill), conservative_q)
                fdr_ok = (not has_nan_inf) and (bh_q <= 0.10)
        else:
            bh_q = max(float(p_skill), conservative_q)
            fdr_ok = (not has_nan_inf) and (bh_q <= 0.10)

    if not fdr_ok and m_family_valid and not family_invalid:
        bh_str = f"{bh_q:.4f}" if _is_finite_number(bh_q) else repr(bh_q)
        reasons.append(f"Benjamini-Hochberg FDR未通过（q={bh_str} > 0.10, M_family={m_family_out}）")

    # 4c. Deflated Sharpe Ratio >= 0.95 for economic / trading signals
    is_econ = bool(report.get("is_economic_signal", True))
    dsr_detail: dict[str, Any] | None = None
    dsr_ok = True
    if is_econ:
        sr = report.get("sharpe_ratio")
        raw_m_trials = report.get("m_trials")
        m_trials_parsed = _parse_int(raw_m_trials)
        if _is_nan_or_inf(raw_m_trials):
            has_nan_inf = True
        m_trials_valid = (m_trials_parsed is not None) and (m_trials_parsed >= 1)

        raw_dsr_n = report.get("dsr_n_obs")
        dsr_n_exceeds_neff = False
        dsr_n_valid = True
        if raw_dsr_n is None:
            eff_dsr_n_obs = n_eff
        else:
            dsr_n_parsed = _parse_int(raw_dsr_n)
            if _is_nan_or_inf(raw_dsr_n):
                has_nan_inf = True
            if dsr_n_parsed is None or dsr_n_parsed < 1:
                dsr_n_valid = False
                eff_dsr_n_obs = 0
            elif dsr_n_parsed > n_eff:
                # Strict anti-Goodhart rule: dsr_n_obs MUST NEVER exceed non-overlapping n_eff!
                dsr_n_exceeds_neff = True
                eff_dsr_n_obs = n_eff
            else:
                eff_dsr_n_obs = dsr_n_parsed

        raw_skew = report.get("return_skewness", 0.0)
        raw_kurt = report.get("return_kurtosis", 3.0)
        raw_ppy = report.get("periods_per_year", 252.0)
        trial_std = report.get("trial_sharpe_std")
        for val_chk in (sr, raw_skew, raw_kurt, raw_ppy, trial_std):
            if _is_nan_or_inf(val_chk):
                has_nan_inf = True

        sr_ann = bool(report.get("sharpe_is_annualized", True))
        if (
            not has_nan_inf
            and m_trials_valid
            and dsr_n_valid
            and _is_finite_number(sr)
            and _is_finite_number(raw_skew)
            and _is_finite_number(raw_kurt)
            and _is_finite_number(raw_ppy)
            and float(raw_ppy) > 0.0
        ):
            dsr_detail = deflated_sharpe_ratio(
                float(sr),
                n_obs=eff_dsr_n_obs,
                m_trials=m_trials_parsed,
                skewness=float(raw_skew),
                kurtosis=float(raw_kurt),
                periods_per_year=float(raw_ppy),
                sharpe_is_annualized=sr_ann,
                trial_sharpe_std=trial_std,
            )
            if dsr_n_exceeds_neff:
                dsr_detail["passed"] = False
                dsr_detail["status"] = "dsr_n_obs_exceeds_n_eff"
                dsr_detail["requested_dsr_n_obs"] = _parse_int(raw_dsr_n)
                dsr_detail["max_allowed_n_eff"] = n_eff
                dsr_ok = False
                reasons.append(
                    f"dsr_n_obs({_parse_int(raw_dsr_n)}) > n_eff({n_eff})，禁止使用重叠样本或虚报独立观测数"
                )
            else:
                dsr_ok = bool(dsr_detail["passed"])
        else:
            dsr_detail = {
                "dsr": 0.0,
                "z_stat": 0.0,
                "e_max_z": 0.0,
                "sr_star_ann": None,
                "observed_sr_ann": None,
                "m_trials": m_trials_parsed if m_trials_valid else 0,
                "n_obs": eff_dsr_n_obs,
                "passed": False,
                "status": "invalid_dsr_inputs",
            }
            dsr_ok = False

        if not dsr_ok and not dsr_n_exceeds_neff:
            val_str = dsr_detail["dsr"] if dsr_detail else None
            reasons.append(
                f"Deflated Sharpe Ratio未达0.95门槛或输入非法（DSR={val_str!r}, "
                f"M_trials={raw_m_trials!r}, n_obs={eff_dsr_n_obs}, status={dsr_detail.get('status')!r}）"
            )

    passed = (not has_nan_inf) and skill_ok and fdr_ok and dsr_ok
    return {
        "gate": "G4_skill_and_multiple_testing",
        "passed": passed,
        "has_nan_inf": has_nan_inf,
        "n_eff": n_eff,
        "skill_p_value": round(float(p_skill), 6) if _is_finite_number(p_skill) else None,
        "skill_positive": skill_positive,
        "dm_hh_hln": dm_res,
        "clark_west": cw_res,
        "m_family": m_family_out,
        "bh_q_value": round(float(bh_q), 6) if _is_finite_number(bh_q) else None,
        "dsr_required": is_econ,
        "dsr_detail": dsr_detail,
        "reasons": reasons,
    }


def _compute_cvar_05(returns: Sequence[float]) -> float:
    clean = sorted(float(r) for r in returns if _is_finite_number(r))
    if not clean:
        return 0.0
    k = max(1, int(math.floor(0.05 * len(clean))))
    return sum(clean[:k]) / k


def gate5_net_economic_feasibility(report: dict[str, Any]) -> dict[str, Any]:
    """Gate 5: Statutory CN/HK/US friction floors + consistent CGT + 2x slippage + signed CVaR."""
    reasons: list[str] = []
    has_nan_inf = False
    statutory_violation = False

    market_type = str(report.get("market_type") or "").strip().lower()
    if market_type not in MARKET_FRICTION_SCHEDULE:
        return {"gate": "G5_net_economic_feasibility", "passed": False,
                "market_type": market_type, "statutory_violation": True,
                "has_nan_inf": False, "reasons": ["市场或交易渠道未知，无法核对交易成本"]}
    sched = MARKET_FRICTION_SCHEDULE[market_type]

    def _parse_rate_with_floor(key: str, floor_val: float, *, upper: float | None = None) -> float:
        nonlocal has_nan_inf, statutory_violation
        raw = report.get(key)
        if raw is None:
            return float(floor_val)
        parsed = _parse_finite_float(raw)
        if parsed is None:
            if _is_nan_or_inf(raw):
                has_nan_inf = True
            statutory_violation = True
            reasons.append(f"{key} 非法（{raw!r}）")
            return float(floor_val)
        if parsed < float(floor_val) - 1e-12:
            statutory_violation = True
            reasons.append(f"{key}={parsed} 低于法定底线 {floor_val}（market={market_type}，禁止下调税费摩擦）")
            return float(floor_val)
        if upper is not None and parsed > upper:
            statutory_violation = True
            reasons.append(f"{key}={parsed} 超过合法上限 {upper}")
            return float(upper)
        return parsed

    trade_cost_bps = _parse_rate_with_floor("trade_cost_bps", float(sched["trade_cost_bps"]))
    div_wht_rate = _parse_rate_with_floor("div_wht_rate", float(sched["div_wht_rate"]), upper=1.0)
    cgt_rate = _parse_rate_with_floor("cgt_rate", float(sched["cgt_rate"]), upper=1.0)
    qdii_prem_pct = _parse_rate_with_floor("qdii_premium_pct", 0.0)
    div_yield_ann_pct = _parse_rate_with_floor("div_yield_ann_pct", 0.0)

    raw_rf = report.get("risk_free_ann_pct")
    if raw_rf is None:
        rf_pct = 0.0
    else:
        rf_parsed = _parse_finite_float(raw_rf)
        if rf_parsed is None:
            has_nan_inf = has_nan_inf or _is_nan_or_inf(raw_rf)
            statutory_violation = True
            rf_pct = 0.0
        else:
            rf_pct = rf_parsed

    raw_ppy = report.get("periods_per_year")
    if raw_ppy is None:
        ppy = 252.0
    else:
        ppy_parsed = _parse_finite_float(raw_ppy)
        if ppy_parsed is None or ppy_parsed <= 0.0:
            has_nan_inf = has_nan_inf or _is_nan_or_inf(raw_ppy)
            statutory_violation = True
            ppy = 252.0
        else:
            ppy = ppy_parsed

    qdii_thresh = sched.get("qdii_premium_threshold_pct")

    raw_bs = report.get("benchmark_sharpe")
    raw_br = report.get("benchmark_ann_return_pct")
    bench_cvar = report.get("benchmark_cvar_05_pct")
    if any(_is_nan_or_inf(v) for v in (raw_bs, raw_br, bench_cvar)):
        has_nan_inf = True
    bench_sharpe = float(raw_bs) if _is_finite_number(raw_bs) else 0.0
    bench_ret_pct = float(raw_br) if _is_finite_number(raw_br) else 0.0

    positions = report.get("positions")
    period_rets = report.get("period_returns")
    raw_bench = report.get("benchmark_returns")
    path_provided = positions is not None or period_rets is not None
    use_path = (
        isinstance(positions, Sequence)
        and isinstance(period_rets, Sequence)
        and not isinstance(positions, (str, bytes))
        and not isinstance(period_rets, (str, bytes))
        and len(positions) == len(period_rets)
        and len(positions) >= 5
    )
    if path_provided and not use_path:
        reasons.append("持仓与收益时间序列不完整或长度不一致")
        statutory_violation = True
    if use_path and "n_eval" in report and len(positions) != _parse_int(report["n_eval"]):
        statutory_violation = True
        reasons.append("持仓序列与评估样本不一致")
    if raw_bench is not None:
        if not (use_path and isinstance(raw_bench, (list, tuple)) and len(raw_bench) == len(positions)):
            statutory_violation = True
            reasons.append("基准回报与持仓样本未对齐")
    elif not (_is_finite_number(raw_bs) and _is_finite_number(raw_br)):
        statutory_violation = True
        reasons.append("缺少可核验的基准夏普和基准收益")
    if use_path:
        if not (all(_is_finite_number(x) for x in positions) and all(_is_finite_number(x) for x in period_rets)):
            return {
                "gate": "G5_net_economic_feasibility",
                "passed": False,
                "has_nan_inf": True,
                "statutory_violation": statutory_violation,
                "market_type": market_type,
                "reasons": ["持仓或收益序列包含 NaN/Inf 非法数值"],
            }

        # TRUE mark-to-market holdings turnover under 1x and 2x slippage stress;
        # CGT applies consistently to net realized positive gain (NO asymmetric daily clipping!).
        def _sim(slip_mult: float) -> dict[str, float]:
            eff_bps = trade_cost_bps * slip_mult
            prem_bps = (
                (max(0.0, qdii_prem_pct - float(qdii_thresh)) * 100.0)
                if (qdii_thresh is not None and qdii_prem_pct > float(qdii_thresh))
                else 0.0
            )
            total_bps = eff_bps + prem_bps
            cost_rate = total_bps / 10000.0
            div_drag_per_p = (div_yield_ann_pct / 100.0) * div_wht_rate / ppy
            prev_pos = 0.0
            total_to = 0.0
            net_rs: list[float] = []
            for pos, r in zip(positions, period_rets):
                p_f = float(pos)
                r_f = float(r)
                to = abs(p_f - prev_pos)
                total_to += to
                nr = p_f * r_f - to * cost_rate - abs(p_f) * div_drag_per_p
                gross_eq = 1.0 + nr
                prev_pos = (p_f * (1.0 + r_f) / gross_eq) if gross_eq > 1e-9 else 0.0
                net_rs.append(nr)
            n = len(net_rs)
            mean_r = sum(net_rs) / n
            var_r = sum((r - mean_r) ** 2 for r in net_rs) / max(1, n - 1)
            sd_r = math.sqrt(max(0.0, var_r))
            pre_cgt_ann_ret = mean_r * ppy * 100.0
            if pre_cgt_ann_ret > 0.0 and cgt_rate > 0.0:
                ann_ret = pre_cgt_ann_ret * (1.0 - cgt_rate)
                net_mean_r = mean_r * (1.0 - cgt_rate)
            else:
                ann_ret = pre_cgt_ann_ret
                net_mean_r = mean_r
            rf_per = (rf_pct / 100.0) / ppy
            sharpe = ((net_mean_r - rf_per) / sd_r) * math.sqrt(ppy) if sd_r > 1e-12 else 0.0
            return {
                "net_sharpe": round(sharpe, 4),
                "net_ann_return_pct": round(ann_ret, 3),
                "ann_turnover": round((total_to / n) * ppy, 3),
                "net_cvar_05_pct": round(_compute_cvar_05(net_rs) * 100.0, 4),
            }

        sim1 = _sim(1.0)
        sim2 = _sim(2.0)
        net_sharpe_1x, net_sharpe_2x = sim1["net_sharpe"], sim2["net_sharpe"]
        net_ret_1x, net_ret_2x = sim1["net_ann_return_pct"], sim2["net_ann_return_pct"]
        ann_turnover = sim1["ann_turnover"]
        net_cvar_2x = sim2["net_cvar_05_pct"]
        if isinstance(report.get("benchmark_returns"), Sequence) and not isinstance(report.get("benchmark_returns"), (str, bytes)):
            raw_brs = report["benchmark_returns"]
            if any(not _is_finite_number(x) for x in raw_brs):
                has_nan_inf = True
            else:
                b_rs = [float(x) for x in raw_brs]
                if b_rs:
                    bench_cvar = round(_compute_cvar_05(b_rs) * 100.0, 4)
                    b_mu = sum(b_rs) / len(b_rs)
                    b_sd = math.sqrt(sum((x - b_mu) ** 2 for x in b_rs) / max(1, len(b_rs) - 1))
                    bench_ret_pct = round(b_mu * ppy * 100.0, 3)
                    bench_sharpe = round(((b_mu - (rf_pct / 100.0) / ppy) / b_sd) * math.sqrt(ppy), 4) if b_sd > 1e-12 else 0.0
    else:
        gross_ret_pct = report.get("gross_ann_return_pct")
        ann_vol_pct = report.get("ann_vol_pct")
        raw_to = report.get("ann_turnover")
        if any(_is_nan_or_inf(v) for v in (gross_ret_pct, ann_vol_pct, raw_to, report.get("net_cvar_05_pct"))):
            has_nan_inf = True
        if raw_to is None:
            statutory_violation = True
            reasons.append("未提供持仓与收益时必须提供年换手率")
            ann_turnover = 0.0
        else:
            to_parsed = _parse_finite_float(raw_to)
            if to_parsed is None or to_parsed < 0.0:
                statutory_violation = True
                reasons.append(f"ann_turnover 非法（{raw_to!r}，须 >= 0.0）")
                ann_turnover = 0.0
            else:
                ann_turnover = to_parsed

        if not (_is_finite_number(gross_ret_pct) and _is_finite_number(ann_vol_pct) and float(ann_vol_pct) > 1e-9):
            return {
                "gate": "G5_net_economic_feasibility",
                "passed": False,
                "has_nan_inf": has_nan_inf,
                "statutory_violation": statutory_violation,
                "market_type": market_type,
                "reasons": reasons + ["缺少可核净收益/波动率或持仓换手序列，无法完成净经济可行性验收"],
            }
        gross_f = float(gross_ret_pct)
        vol_f = float(ann_vol_pct)
        qdii_excess = (
            max(0.0, qdii_prem_pct - float(qdii_thresh))
            if (qdii_thresh is not None and qdii_prem_pct > float(qdii_thresh))
            else 0.0
        )
        qdii_drag_pct = qdii_excess * max(1.0, 0.5 * ann_turnover)
        div_drag_pct = div_yield_ann_pct * div_wht_rate

        def _net_from_gross(slip_mult: float) -> tuple[float, float]:
            trade_drag = ann_turnover * (trade_cost_bps * slip_mult / 100.0)
            pre_cgt = gross_f - trade_drag - qdii_drag_pct - div_drag_pct
            net_r = pre_cgt * (1.0 - cgt_rate) if (pre_cgt > 0.0 and cgt_rate > 0.0) else pre_cgt
            return round(net_r, 3), round((net_r - rf_pct) / vol_f, 4)

        net_ret_1x, net_sharpe_1x = _net_from_gross(1.0)
        net_ret_2x, net_sharpe_2x = _net_from_gross(2.0)
        net_cvar_2x = report.get("net_cvar_05_pct")

    sharpe_beat = (net_sharpe_1x >= bench_sharpe + 0.15) and (net_sharpe_2x >= bench_sharpe + 0.15)
    cvar_beat = False
    if _is_finite_number(net_cvar_2x) and _is_finite_number(bench_cvar):
        nc = float(net_cvar_2x)
        bc = float(bench_cvar)
        # Signed CVaR beat: strictly smaller tail loss magnitude when bench_cvar < 0 (e.g. -3.5% > -5.5% * 0.95)
        if bc < 0.0:
            cvar_improved = (nc > bc) and (nc > bc * 0.95)
        else:
            cvar_improved = nc > bc
        cvar_beat = (net_ret_2x >= bench_ret_pct - 0.5) and cvar_improved

    passed = (not has_nan_inf) and (not statutory_violation) and (sharpe_beat or cvar_beat)
    if not passed and not statutory_violation:
        reasons.append(
            f"2x滑点压力后净经济效益未达标（net_sharpe_1x={net_sharpe_1x:.3f}, "
            f"net_sharpe_2x={net_sharpe_2x:.3f} vs bench+0.15={bench_sharpe + 0.15:.3f}, "
            f"ann_turnover={ann_turnover:.2f}x, market={market_type}）"
        )

    return {
        "gate": "G5_net_economic_feasibility",
        "passed": passed,
        "has_nan_inf": has_nan_inf,
        "statutory_violation": statutory_violation,
        "market_type": market_type,
        "friction_schedule": {
            "trade_cost_bps": trade_cost_bps,
            "stress_2x_bps": round(trade_cost_bps * 2.0, 2),
            "div_wht_rate": div_wht_rate,
            "cgt_rate": cgt_rate,
            "qdii_premium_pct": qdii_prem_pct,
        },
        "ann_turnover": round(ann_turnover, 3),
        "net_ann_return_1x_pct": net_ret_1x,
        "net_ann_return_2x_pct": net_ret_2x,
        "net_sharpe_1x": net_sharpe_1x,
        "net_sharpe_2x": net_sharpe_2x,
        "benchmark_sharpe": round(bench_sharpe, 4),
        "benchmark_ann_return_pct": round(bench_ret_pct, 3),
        "net_cvar_05_2x_pct": round(float(net_cvar_2x), 4) if _is_finite_number(net_cvar_2x) else None,
        "benchmark_cvar_05_pct": round(float(bench_cvar), 4) if _is_finite_number(bench_cvar) else None,
        "sharpe_beat": sharpe_beat,
        "tail_cvar_beat": cvar_beat,
        "reasons": reasons,
    }


def gate6_stress_and_perturbation_stability(report: dict[str, Any]) -> dict[str, Any]:
    """Gate 6: Strictly positive base_score > 0 + +/-20% perturbation >=70% retention + tail MDD <= 1.0x bench."""
    reasons: list[str] = []
    has_nan_inf = False

    scores_map: dict[str, float] = {}
    fn: Callable[[float], float] | None = report.get("perturbation_fn")
    raw_scores = report.get("perturbation_scores")
    if callable(fn):
        for lbl, mult in (("0.8x", 0.8), ("1.0x", 1.0), ("1.2x", 1.2)):
            try:
                val = fn(mult)
            except (ValueError, TypeError, ZeroDivisionError, OverflowError):
                has_nan_inf = True
                continue
            if not _is_finite_number(val):
                has_nan_inf = True
            else:
                scores_map[lbl] = float(val)
    elif isinstance(raw_scores, dict):
        for k, v in raw_scores.items():
            if not _is_finite_number(v):
                has_nan_inf = True
            else:
                scores_map[str(k)] = float(v)

    base_score = scores_map.get("1.0x")
    if base_score is None and _is_finite_number(report.get("base_score")):
        base_score = float(report["base_score"])
        scores_map.setdefault("1.0x", base_score)

    for extra_key in ("stress_mdd_pct", "benchmark_stress_mdd_pct", "extra_stress_metrics"):
        val = report.get(extra_key)
        if isinstance(val, dict):
            if any(not _is_finite_number(x) for x in val.values()):
                has_nan_inf = True
        elif isinstance(val, (list, tuple)):
            if any(not _is_finite_number(x) for x in val):
                has_nan_inf = True
        elif val is not None and not _is_finite_number(val):
            has_nan_inf = True

    if has_nan_inf:
        reasons.append("压力/扰动测试出现 NaN 或 Inf 数值爆炸")

    # Strictly require base_score > 0.0 (reject all-negative perturbation scores!)
    zero_sign_flips = False
    worst_retention: float | None = None
    has_required_grid = all(k in scores_map for k in ("0.8x", "1.0x", "1.2x"))
    if not has_nan_inf and base_score is not None and base_score > 1e-12 and has_required_grid:
        perturbed_vals = [scores_map[k] for k in ("0.8x", "1.0x", "1.2x")]
        zero_sign_flips = all(v > 0.0 for v in perturbed_vals)
        ratios = [v / base_score for v in perturbed_vals]
        worst_retention = min(ratios)
        if not zero_sign_flips:
            reasons.append(f"±20%参数扰动出现符号翻转或非正得分（scores={scores_map}）")
        if worst_retention < 0.70:
            reasons.append(f"±20%参数扰动最差留存率不足70%（retention={worst_retention * 100:.1f}%）")
    else:
        reasons.append("缺少完整的 {0.8x, 1.0x, 1.2x} 参数扰动基线得分，或基线得分非正（须 > 0）")

    # Tail stress MDD <= 1.0x benchmark MDD
    stress_mdd = report.get("stress_mdd_pct")
    bench_mdd = report.get("benchmark_stress_mdd_pct")
    mdd_ok = False
    mdd_ratio: float | None = None
    if _is_finite_number(stress_mdd) and _is_finite_number(bench_mdd) and abs(float(bench_mdd)) > 1e-9:
        mdd_ratio = abs(float(stress_mdd)) / abs(float(bench_mdd))
        mdd_ok = mdd_ratio <= 1.0 + 1e-9
        if not mdd_ok:
            reasons.append(
                f"尾部压力最大回撤劣于基准（|stress_mdd|={abs(float(stress_mdd)):.2f}% > |bench_mdd|={abs(float(bench_mdd)):.2f}%）"
            )
    else:
        reasons.append("缺少有效的压力期最大回撤对比数据（stress_mdd_pct / benchmark_stress_mdd_pct）")

    passed = (
        not has_nan_inf
        and zero_sign_flips
        and (worst_retention is not None and worst_retention >= 0.70)
        and mdd_ok
    )
    return {
        "gate": "G6_stress_and_perturbation_stability",
        "passed": passed,
        "has_nan_inf": has_nan_inf,
        "perturbation_scores": {k: round(v, 5) for k, v in sorted(scores_map.items())},
        "zero_sign_flips": zero_sign_flips,
        "worst_case_retention": round(worst_retention, 4) if worst_retention is not None else None,
        "stress_mdd_ratio_vs_bench": round(mdd_ratio, 4) if mdd_ratio is not None else None,
        "reasons": reasons,
    }


def evaluate_promotion_gate(candidate_report: dict[str, Any]) -> dict[str, Any]:
    """Run all 6 anti-Goodhart promotion gates and classify portal publication tier."""
    rep = candidate_report if isinstance(candidate_report, dict) else {}
    g1 = gate1_pit_canary(rep)
    g2 = gate2_effective_sample_and_regimes(rep)
    g3 = gate3_calibration_and_scoring(rep)
    g4 = gate4_skill_and_multiple_testing(rep)
    g5 = gate5_net_economic_feasibility(rep)
    g6 = gate6_stress_and_perturbation_stability(rep)

    gates = {
        "G1_pit_canary": g1,
        "G2_effective_sample_and_regimes": g2,
        "G3_calibration_and_scoring": g3,
        "G4_skill_and_multiple_testing": g4,
        "G5_net_economic_feasibility": g5,
        "G6_stress_and_perturbation_stability": g6,
    }
    failed = [name for name, res in gates.items() if not res["passed"]]
    promoted = len(failed) == 0
    any_nan_inf = any(bool(res.get("has_nan_inf")) for res in gates.values())

    if promoted:
        tier = "reader_promoted"
        direction_mode = "promoted_directional"
        summary_zh = "全部6道实证晋级门禁通过，允许向门户读者展示方向性信号。"
    elif (not g1["passed"]) or (g2["n_eff"] < 12) or any_nan_inf:
        tier = "shadow_suppressed"
        direction_mode = "vol_only"
        summary_zh = (
            f"未通过强制底线门禁（失败项：{', '.join(failed)}），维持影子累积/波动率只读模式，禁止输出方向预测。"
        )
    else:
        tier = "lab_exploratory"
        direction_mode = "vol_only"
        summary_zh = (
            f"仅限实验室探索评估（失败项：{', '.join(failed)}），门户端维持纯波动率风险锥模式。"
        )

    # Orthogonal additive vol-cone qualification (NEVER alters directional `promoted`, `tier`, or `direction_mode`!).
    # Requires G1 + G2 + G3 + G4[DM/CW + BH-FDR, without directional DSR] + G6[perturbation retention >= 70%].
    raw_skill_sample = g4.get("dm_hh_hln") or g4.get("clark_west")
    vc_g4_sample_ok = (
        isinstance(raw_skill_sample, dict)
        and raw_skill_sample.get("n") == g2["n_eval"]
        and g2["n_eval"] >= 5
    )
    vc_g4_skill_ok = (
        (not g4["has_nan_inf"])
        and vc_g4_sample_ok
        and (g4["n_eff"] >= 2)
        and bool(g4.get("skill_positive"))
        and _is_finite_number(g4.get("skill_p_value"))
        and (0.0 <= float(g4["skill_p_value"]) < 0.05)
    )
    vc_g4_fdr_ok = (
        (not g4["has_nan_inf"])
        and (int(g4.get("m_family") or 0) >= 1)
        and _is_finite_number(g4.get("bh_q_value"))
        and (0.0 <= float(g4["bh_q_value"]) <= 0.10)
    )
    vc_g4_passed = vc_g4_skill_ok and vc_g4_fdr_ok

    vc_g6_ret = g6.get("worst_case_retention")
    vc_g6_passed = (
        (not g6["has_nan_inf"])
        and (g6.get("zero_sign_flips") is True)
        and _is_finite_number(vc_g6_ret)
        and (float(vc_g6_ret) >= 0.70)
    )

    vol_cone_gates = {
        "G1_pit_canary": {"passed": bool(g1["passed"]), "reasons": list(g1["reasons"])},
        "G2_effective_sample_and_regimes": {"passed": bool(g2["passed"]), "reasons": list(g2["reasons"])},
        "G3_calibration_and_scoring": {"passed": bool(g3["passed"]), "reasons": list(g3["reasons"])},
        "G4_vol_cone_skill_and_fdr": {
            "passed": vc_g4_passed,
            "skill_ok": vc_g4_skill_ok,
            "fdr_ok": vc_g4_fdr_ok,
            "skill_p_value": g4.get("skill_p_value"),
            "bh_q_value": g4.get("bh_q_value"),
            "m_family": g4.get("m_family"),
        },
        "G6_perturbation_retention": {
            "passed": vc_g6_passed,
            "zero_sign_flips": bool(g6.get("zero_sign_flips")),
            "worst_case_retention": vc_g6_ret,
            "perturbation_scores": dict(g6.get("perturbation_scores") or {}),
        },
    }
    vol_cone_failed = [name for name, res in vol_cone_gates.items() if not res["passed"]]
    vol_cone_promoted = (len(vol_cone_failed) == 0) and (not any_nan_inf)

    return {
        "promoted": promoted,
        "tier": tier,
        "direction_mode": direction_mode,
        "gates": gates,
        "failed_gates": failed,
        "vol_cone_promoted": vol_cone_promoted,
        "vol_cone_gates": vol_cone_gates,
        "vol_cone_failed_gates": vol_cone_failed,
        "summary_zh": summary_zh,
        "candidate_report": dict(rep),
    }


TRACK_IDS = ("a_share", "us_stock", "hk_stock", "non_us_satellites", "commodities", "fixed_income")


def evidence_digest(value: dict[str, Any]) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verified_verdict(track: str, verdict: dict[str, Any], *, edition: str | None = None) -> bool:
    """Recompute the exact gates from a track-specific report, never from six flags."""
    report = verdict.get("candidate_report")
    if not isinstance(report, dict) or report.get("track_id") != track:
        return False
    if edition is not None and report.get("edition_id") != edition:
        return False
    claims_promo = verdict.get("promoted") is True
    claims_vol_cone = verdict.get("vol_cone_promoted") is True
    if claims_promo or claims_vol_cone:
        if not all(isinstance(report.get(k), str) and report[k].strip()
                   for k in ("edition_id", "target_id", "model_version")):
            return False
        n_eval_parsed = _parse_int(report.get("n_eval"))
        if (
            n_eval_parsed is None
            or n_eval_parsed <= 0
            or not isinstance(report.get("pit_timestamps"), list)
            or len(report["pit_timestamps"]) != n_eval_parsed
        ):
            return False
    if claims_promo:
        if report.get("is_economic_signal", True) and not all(
            isinstance(report.get(k), list) for k in ("benchmark_returns", "positions", "period_returns")
        ):
            return False
    expected = evaluate_promotion_gate(report)
    core_ok = all(verdict.get(k) == expected[k] for k in (
        "promoted", "tier", "direction_mode", "gates", "failed_gates"
    ))
    if not core_ok:
        return False
    for opt_key in ("vol_cone_promoted", "vol_cone_gates", "vol_cone_failed_gates"):
        if opt_key in verdict and verdict.get(opt_key) != expected[opt_key]:
            return False
    return True


def audit_track_reports(status: dict[str, Any], edition: str) -> dict[str, str]:
    if not edition or not isinstance(status, dict) or set(status) != set(TRACK_IDS):
        raise ValueError("Promotion Gate requires the six edition tracks")
    audited = {}
    for track in TRACK_IDS:
        row = status[track]
        if not isinstance(row, dict) or not verified_verdict(track, row, edition=edition):
            raise ValueError(f"Promotion Gate evidence mismatch for {track}")
        audited[track] = evidence_digest(row)
    return audited


__all__ = [
    "MARKET_FRICTION_SCHEDULE",
    "benjamini_hochberg_fdr",
    "clark_west_test",
    "deflated_sharpe_ratio",
    "diebold_mariano_hh_hln",
    "evaluate_promotion_gate",
    "gate1_pit_canary",
    "gate2_effective_sample_and_regimes",
    "gate3_calibration_and_scoring",
    "gate4_skill_and_multiple_testing",
    "gate5_net_economic_feasibility",
    "gate6_stress_and_perturbation_stability",
    "hansen_hodrick_long_run_var",
    "kolmogorov_smirnov_uniform",
    "student_t_two_sided_pvalue",
]

"""Semantic Valuation Diff & Single-Factor Repricing Attribution (100% Pure Stdlib).

Inspired by FinRobot V2 attribution methodology: compares two snapshots of a stock
or an entire fundamentals database and decomposes valuation/price changes via
One-Factor-at-a-Time (OFAT) counterfactual repricing into five explicit components:
  1. `price_driver`        — Pure market multiple / sentiment repricing holding fundamentals, rates & regime fixed
  2. `rate_driver`         — Discount-rate / sovereign 10Y yield repricing holding fundamentals, multiple & regime fixed
  3. `fundamental_driver`  — Core fundamental anchor (EPS / BVPS / FCF per share) change holding multiple, rates & regime fixed
  4. `event_regime_driver` — Guardrail activation/removal, paradigm switch, or compliance/signal regime shift
  5. `residual`            — Explicit nonlinear cross-factor interaction residual (exact accounting closure!)

Changes below the materiality threshold (default `< 3.0%` without regime shift) are flagged
`materially_unchanged=True`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any


DEFAULT_MATERIALITY_THRESHOLD_PCT: float = 3.0
DEFAULT_ERP_DEC: float = 0.055
DEFAULT_TERMINAL_G_DEC: float = 0.025

# Regime severity penalty weights used for deterministic counterfactual event repricing
_HIGH_SEVERITY_GUARDRAILS: frozenset[str] = frozenset({
    "pboc_2026_42_crypto_compliance_block",
    "delisted_security_block",
    "gold_red_light_mutex",
    "beneish_m_score_manipulation_alert",
    "piotroski_f_score_weak_alert",
    "altman_z_em_distress_alert",
})
_MEDIUM_SEVERITY_GUARDRAILS: frozenset[str] = frozenset({
    "negative_fcf_guard",
    "interest_coverage_lt_2x_guard",
    "cyclical_peak_roe_trap_guard",
    "loss_making_or_extreme_multiple_guard",
    "roic_below_wacc_guard",
    "high_goodwill_or_pledge_guard",
    "pseudo_defensive_high_pe_staple_cap",
})


def _to_finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _extract_summary(rec: Mapping[str, Any]) -> Mapping[str, Any]:
    vs = rec.get("valuation_summary")
    return vs if isinstance(vs, Mapping) else {}


def _extract_guardrails(rec: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    vs = _extract_summary(rec)
    for container in (rec, vs):
        ag = container.get("active_guardrails")
        if isinstance(ag, (list, tuple, set)):
            for x in ag:
                if isinstance(x, str) and x.strip():
                    out.add(x.strip())
        gr = container.get("guardrails")
        if isinstance(gr, Mapping):
            tr = gr.get("triggered")
            if isinstance(tr, (list, tuple, set)):
                for x in tr:
                    if isinstance(x, str) and x.strip():
                        out.add(x.strip())
    return out


def _extract_rf_decimal(rec: Mapping[str, Any]) -> float | None:
    vs = _extract_summary(rec)
    pd = vs.get("paradigm_diagnostics") if isinstance(vs.get("paradigm_diagnostics"), Mapping) else {}
    for candidate in (
        rec.get("rf_10y_pct"),
        rec.get("sovereign_10y_pct"),
        rec.get("sovereign_10y_ref_pct"),
        vs.get("sovereign_10y_ref_pct"),
        pd.get("sovereign_10y_ref_pct"),
    ):
        val = _to_finite(candidate)
        if val is not None:
            return val / 100.0 if abs(val) > 0.35 else val
    return None


def _extract_fundamental_anchor(
    prev: Mapping[str, Any],
    curr: Mapping[str, Any],
) -> tuple[float | None, float | None, str]:
    """Select the highest-priority matched positive fundamental anchor present in BOTH snapshots."""
    # 1. EPS (direct or implied from price / pe_ttm)
    e0 = _to_finite(prev.get("eps_ttm"))
    e1 = _to_finite(curr.get("eps_ttm"))
    if e0 is None:
        p0, pe0 = _to_finite(prev.get("price")), _to_finite(prev.get("pe_ttm"))
        if p0 is not None and p0 > 0.0 and pe0 is not None and pe0 > 0.0:
            e0 = p0 / pe0
    if e1 is None:
        p1, pe1 = _to_finite(curr.get("price")), _to_finite(curr.get("pe_ttm"))
        if p1 is not None and p1 > 0.0 and pe1 is not None and pe1 > 0.0:
            e1 = p1 / pe1
    if e0 is not None and e1 is not None and e0 > 0.0 and e1 > 0.0:
        return e0, e1, "eps_ttm"

    # 2. BVPS (direct or implied from price / pb)
    b0 = _to_finite(prev.get("bvps") or prev.get("tbvps"))
    b1 = _to_finite(curr.get("bvps") or curr.get("tbvps"))
    if b0 is None:
        p0, pb0 = _to_finite(prev.get("price")), _to_finite(prev.get("pb"))
        if p0 is not None and p0 > 0.0 and pb0 is not None and pb0 > 0.0:
            b0 = p0 / pb0
    if b1 is None:
        p1, pb1 = _to_finite(curr.get("price")), _to_finite(curr.get("pb"))
        if p1 is not None and p1 > 0.0 and pb1 is not None and pb1 > 0.0:
            b1 = p1 / pb1
    if b0 is not None and b1 is not None and b0 > 0.0 and b1 > 0.0:
        return b0, b1, "bvps"

    # 3. FCF per share (direct or implied from price * fcf_yield_pct)
    f0 = _to_finite(prev.get("fcf_per_share"))
    f1 = _to_finite(curr.get("fcf_per_share"))
    if f0 is None:
        p0, fy0 = _to_finite(prev.get("price")), _to_finite(prev.get("fcf_yield_pct"))
        if p0 is not None and p0 > 0.0 and fy0 is not None and fy0 > 0.0:
            f0 = p0 * (fy0 / 100.0)
    if f1 is None:
        p1, fy1 = _to_finite(curr.get("price")), _to_finite(curr.get("fcf_yield_pct"))
        if p1 is not None and p1 > 0.0 and fy1 is not None and fy1 > 0.0:
            f1 = p1 * (fy1 / 100.0)
    if f0 is not None and f1 is not None and f0 > 0.0 and f1 > 0.0:
        return f0, f1, "fcf_per_share"

    return None, None, "none"


def _regime_multiplier(
    guardrails: set[str],
    paradigm: str,
    action_signal: str,
) -> float:
    """Deterministic regime valuation multiplier reflecting structural/compliance state."""
    penalty = 0.0
    for g in guardrails:
        if g in _HIGH_SEVERITY_GUARDRAILS:
            penalty += 0.15
        elif g in _MEDIUM_SEVERITY_GUARDRAILS:
            penalty += 0.06
        else:
            penalty += 0.02
    if action_signal in ("compliance_blocked_crypto", "delisted_blocked", "gold_red_light_locked_zero_new_buy"):
        penalty += 0.10
    # Bound multiplier strictly in [0.40, 1.00] to avoid zero/negative collapse
    return max(0.40, 1.0 - min(0.60, penalty))


def _discount_multiplier(rf_dec: float | None, erp_dec: float = DEFAULT_ERP_DEC, g_dec: float = DEFAULT_TERMINAL_G_DEC) -> float:
    """Gordon-style discount factor 1 / (rf + erp - g) for rate-driven OFAT repricing."""
    if rf_dec is None:
        return 1.0
    denom = max(0.02, rf_dec + erp_dec - g_dec)
    return 1.0 / denom


def _record_id(rec: Mapping[str, Any]) -> str:
    cid = str(rec.get("canonical_id") or "").strip()
    if cid:
        return cid
    mkt = str(rec.get("market") or "").strip().lower()
    code = str(rec.get("code") or "").strip().upper()
    return f"{mkt}:{code}" if mkt else code


def compute_stock_valuation_diff(
    prev_record: Mapping[str, Any],
    curr_record: Mapping[str, Any],
    *,
    materiality_threshold_pct: float = DEFAULT_MATERIALITY_THRESHOLD_PCT,
) -> dict[str, Any]:
    """Decompose valuation change between two snapshots via single-factor OFAT repricing.

    Guarantees exact accounting closure:
      `total_change_pct == price_driver + rate_driver + fundamental_driver + event_regime_driver + residual`
    (within rounding tolerance `<= 1e-4`).
    """
    cid = _record_id(curr_record) or _record_id(prev_record)
    p0 = _to_finite(prev_record.get("price"))
    p1 = _to_finite(curr_record.get("price"))

    vs0 = _extract_summary(prev_record)
    vs1 = _extract_summary(curr_record)
    cz0 = _to_finite(vs0.get("composite_z") if vs0 else prev_record.get("composite_z"))
    cz1 = _to_finite(vs1.get("composite_z") if vs1 else curr_record.get("composite_z"))
    vz0 = _to_finite(vs0.get("valuation_z") if vs0 else prev_record.get("valuation_z"))
    vz1 = _to_finite(vs1.get("valuation_z") if vs1 else curr_record.get("valuation_z"))

    sig0 = str(vs0.get("action_signal") or prev_record.get("action_signal") or "")
    sig1 = str(vs1.get("action_signal") or curr_record.get("action_signal") or "")
    par0 = str(prev_record.get("valuation_paradigm") or "")
    par1 = str(curr_record.get("valuation_paradigm") or "")

    g0 = _extract_guardrails(prev_record)
    g1 = _extract_guardrails(curr_record)
    added_guardrails = sorted(g1 - g0)
    removed_guardrails = sorted(g0 - g1)
    paradigm_changed = bool(par0 and par1 and par0 != par1)
    signal_changed = bool(sig0 and sig1 and sig0 != sig1)
    event_regime_changed = bool(added_guardrails or removed_guardrails or paradigm_changed or signal_changed)

    cz_delta = round(cz1 - cz0, 4) if (cz0 is not None and cz1 is not None) else None
    vz_delta = round(vz1 - vz0, 4) if (vz0 is not None and vz1 is not None) else None

    if p0 is None or p1 is None or p0 <= 0.0 or p1 <= 0.0:
        # Graceful fallback when price is unavailable
        return {
            "canonical_id": cid,
            "name": curr_record.get("name") or prev_record.get("name"),
            "status": "insufficient_price_inputs",
            "total_change_pct": None,
            "drivers": {
                "price_driver": 0.0,
                "rate_driver": 0.0,
                "fundamental_driver": 0.0,
                "event_regime_driver": 0.0,
                "residual": 0.0,
            },
            "dominant_driver": "event_regime_driver" if event_regime_changed else "none",
            "fundamental_anchor_basis": "none",
            "composite_z_delta": cz_delta,
            "valuation_z_delta": vz_delta,
            "event_regime_changed": event_regime_changed,
            "added_guardrails": added_guardrails,
            "removed_guardrails": removed_guardrails,
            "signal_transition": [sig0, sig1] if signal_changed else None,
            "materially_unchanged": not event_regime_changed and (cz_delta is None or abs(cz_delta) < 0.15),
        }

    total_change_pct = (p1 / p0 - 1.0) * 100.0

    # 1. Fundamental anchor factor (OFAT holding multiple, rate & regime at prev)
    f0, f1, anchor_basis = _extract_fundamental_anchor(prev_record, curr_record)
    if f0 is None or f1 is None:
        f0, f1 = 1.0, 1.0

    # 2. Discount-rate factor (OFAT holding multiple, fundamental & regime at prev)
    rf0 = _extract_rf_decimal(prev_record)
    rf1 = _extract_rf_decimal(curr_record)
    if rf0 is not None and rf1 is not None:
        d0 = _discount_multiplier(rf0)
        d1 = _discount_multiplier(rf1)
    else:
        d0, d1 = 1.0, 1.0

    # 3. Event / Regime factor (OFAT holding multiple, fundamental & rate at prev)
    r0 = _regime_multiplier(g0, par0, sig0)
    r1 = _regime_multiplier(g1, par1, sig1)
    # Only attribute regime repricing when structural guardrails/paradigm/blocking signal changed
    if not (added_guardrails or removed_guardrails or paradigm_changed):
        if sig0 not in ("compliance_blocked_crypto", "delisted_blocked", "gold_red_light_locked_zero_new_buy") and sig1 not in ("compliance_blocked_crypto", "delisted_blocked", "gold_red_light_locked_zero_new_buy"):
            r1 = r0

    # 4. Implied pure market-multiple / price-sentiment factor M = P / (F * D * R)
    m0 = p0 / (f0 * d0 * r0)
    m1 = p1 / (f1 * d1 * r1)

    # Single-factor OFAT counterfactual repricing contributions (in %)
    price_driver = (m1 / m0 - 1.0) * 100.0
    rate_driver = (d1 / d0 - 1.0) * 100.0
    fundamental_driver = (f1 / f0 - 1.0) * 100.0
    event_regime_driver = (r1 / r0 - 1.0) * 100.0

    # Explicit cross-factor nonlinear interaction residual (guarantees exact closure!)
    residual = total_change_pct - (price_driver + rate_driver + fundamental_driver + event_regime_driver)

    drivers_map = {
        "price_driver": round(price_driver, 4),
        "rate_driver": round(rate_driver, 4),
        "fundamental_driver": round(fundamental_driver, 4),
        "event_regime_driver": round(event_regime_driver, 4),
        "residual": round(residual, 4),
    }

    named_four = (
        ("price_driver", abs(price_driver)),
        ("rate_driver", abs(rate_driver)),
        ("fundamental_driver", abs(fundamental_driver)),
        ("event_regime_driver", abs(event_regime_driver)),
    )
    top_name, top_mag = max(named_four, key=lambda kv: kv[1])
    dominant_driver = top_name if top_mag >= 1e-6 else "none"

    materially_unchanged = bool(
        abs(total_change_pct) < materiality_threshold_pct
        and not added_guardrails
        and not removed_guardrails
        and not paradigm_changed
    )

    return {
        "canonical_id": cid,
        "market": curr_record.get("market") or prev_record.get("market"),
        "code": curr_record.get("code") or prev_record.get("code"),
        "name": curr_record.get("name") or prev_record.get("name"),
        "status": "ok",
        "prev_price": round(p0, 4),
        "curr_price": round(p1, 4),
        "total_change_pct": round(total_change_pct, 4),
        "drivers": drivers_map,
        "dominant_driver": dominant_driver,
        "fundamental_anchor_basis": anchor_basis,
        "rf_prev_pct": round(rf0 * 100.0, 4) if rf0 is not None else None,
        "rf_curr_pct": round(rf1 * 100.0, 4) if rf1 is not None else None,
        "composite_z_delta": cz_delta,
        "valuation_z_delta": vz_delta,
        "event_regime_changed": event_regime_changed,
        "added_guardrails": added_guardrails,
        "removed_guardrails": removed_guardrails,
        "paradigm_transition": [par0, par1] if paradigm_changed else None,
        "signal_transition": [sig0, sig1] if signal_changed else None,
        "materially_unchanged": materially_unchanged,
    }


def _normalize_db_to_map(db: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    if isinstance(db, Mapping):
        if isinstance(db.get("stocks"), Sequence) and not isinstance(db.get("stocks"), (str, bytes)):
            return {_record_id(row): row for row in db["stocks"] if isinstance(row, Mapping) and _record_id(row)}
        return {
            str(k): v
            for k, v in db.items()
            if isinstance(v, Mapping)
        }
    return {_record_id(row): row for row in db if isinstance(row, Mapping) and _record_id(row)}


def compute_batch_valuation_diffs(
    prev_db: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    curr_db: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    top_n: int = 15,
    materiality_threshold_pct: float = DEFAULT_MATERIALITY_THRESHOLD_PCT,
) -> dict[str, Any]:
    """Run batch semantic diff across two stock databases and emit market-wide Top Movers."""
    prev_map = _normalize_db_to_map(prev_db)
    curr_map = _normalize_db_to_map(curr_db)

    prev_keys = set(prev_map.keys())
    curr_keys = set(curr_map.keys())
    matched_keys = sorted(prev_keys & curr_keys)
    added_ids = sorted(curr_keys - prev_keys)
    removed_ids = sorted(prev_keys - curr_keys)

    diffs: list[dict[str, Any]] = []
    driver_breakdown: dict[str, int] = {
        "price_driver": 0,
        "rate_driver": 0,
        "fundamental_driver": 0,
        "event_regime_driver": 0,
        "none": 0,
    }
    material_count = 0
    unchanged_count = 0
    regime_shift_alerts: list[dict[str, Any]] = []

    for cid in matched_keys:
        diff = compute_stock_valuation_diff(
            prev_map[cid],
            curr_map[cid],
            materiality_threshold_pct=materiality_threshold_pct,
        )
        diffs.append(diff)
        if diff["materially_unchanged"]:
            unchanged_count += 1
        else:
            material_count += 1
            dom = diff["dominant_driver"]
            driver_breakdown[dom] = driver_breakdown.get(dom, 0) + 1
        if diff["event_regime_changed"]:
            regime_shift_alerts.append({
                "canonical_id": cid,
                "name": diff.get("name"),
                "total_change_pct": diff.get("total_change_pct"),
                "added_guardrails": diff.get("added_guardrails"),
                "removed_guardrails": diff.get("removed_guardrails"),
                "signal_transition": diff.get("signal_transition"),
                "paradigm_transition": diff.get("paradigm_transition"),
            })

    def _mover_sort_key(d: dict[str, Any]) -> tuple[float, float, str]:
        tc = d.get("total_change_pct")
        czd = d.get("composite_z_delta")
        return (
            abs(float(tc)) if tc is not None else -1.0,
            abs(float(czd)) if czd is not None else -1.0,
            str(d.get("canonical_id") or ""),
        )

    material_diffs = [d for d in diffs if not d["materially_unchanged"]]
    ranked_all = sorted(material_diffs, key=_mover_sort_key, reverse=True)
    top_movers = ranked_all[: max(0, top_n)]

    positive_movers = sorted(
        [d for d in material_diffs if (d.get("total_change_pct") or 0.0) > 0.0],
        key=lambda d: float(d["total_change_pct"]),
        reverse=True,
    )[: max(0, top_n)]
    negative_movers = sorted(
        [d for d in material_diffs if (d.get("total_change_pct") or 0.0) < 0.0],
        key=lambda d: float(d["total_change_pct"]),
    )[: max(0, top_n)]

    return {
        "status": "ok",
        "materiality_threshold_pct": materiality_threshold_pct,
        "matched_count": len(matched_keys),
        "added_ids": added_ids,
        "removed_ids": removed_ids,
        "material_change_count": material_count,
        "materially_unchanged_count": unchanged_count,
        "driver_breakdown": driver_breakdown,
        "top_movers": top_movers,
        "top_positive_movers": positive_movers,
        "top_negative_movers": negative_movers,
        "regime_shift_alerts": regime_shift_alerts,
        "diffs": diffs,
    }


__all__ = [
    "DEFAULT_MATERIALITY_THRESHOLD_PCT",
    "compute_batch_valuation_diffs",
    "compute_stock_valuation_diff",
]

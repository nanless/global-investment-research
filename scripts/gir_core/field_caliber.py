"""Financial & Valuation Field Caliber Declarations and Accounting Auditors (Pure Python Stdlib).

Inspired by FinRobot V2 caliber discipline:
  1. `FieldCaliber(unit, currency_source, period_type, sign_flip_sensitive)` declares exact
     measurement semantics for core valuation & accounting metrics.
  2. Four deterministic caliber auditors:
     - `audit_cross_currency_division`: blocks dividing trading price in one currency (e.g. HKD/USD)
       by reporting-currency fundamentals (e.g. CNY) without explicit FX conversion.
     - `audit_ev_components`: blocks Enterprise Value calculations that omit preferred stock or
       minority interest (or fail EV reconciliation `MCap + Debt + Preferred + Minority - Cash`).
     - `audit_interim_period_stitching`: blocks semi-annual (182d) reports mistakenly stitched 4x
       into a doubled ~728d "TTM", incomplete coverage, or overlapping reporting windows.
     - `audit_sign_flip`: flags sign-flip sensitive fields (negative denominators producing bogus
       multiples, unexpected sign inversions across periods, or negative values on positive-only ratios).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import math
from typing import Any, Mapping, Sequence


def _safe_finite_float(val: Any) -> float | None:
    """Coerce numeric inputs to finite float, rejecting booleans and non-numeric strings."""
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _coerce_date(raw: Any) -> date | None:
    """Normalize `datetime`, `date`, or ISO date string into a plain `date` safely."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class FieldCaliber:
    """Declarative measurement caliber for a financial or valuation field."""

    unit: str
    currency_source: str
    period_type: str
    sign_flip_sensitive: bool
    name: str = ""
    description_zh: str = ""


@dataclass(frozen=True)
class CaliberIssue:
    """Structured audit finding emitted by field-caliber checks."""

    code: str
    severity: str
    field: str
    message_zh: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "field": self.field,
            "message_zh": self.message_zh,
            "details": dict(self.details),
        }


CORE_FIELD_CALIBERS: dict[str, FieldCaliber] = {
    "price": FieldCaliber("per_share", "trading_currency", "point_in_time", True, "price", "二级市场交易价格"),
    "market_cap": FieldCaliber("currency_amount", "trading_currency", "point_in_time", True, "market_cap", "总市值"),
    "enterprise_value": FieldCaliber("currency_amount", "reporting_currency", "point_in_time", True, "enterprise_value", "企业价值 EV"),
    "total_debt": FieldCaliber("currency_amount", "reporting_currency", "point_in_time", False, "total_debt", "总有息负债"),
    "cash_and_equivalents": FieldCaliber("currency_amount", "reporting_currency", "point_in_time", False, "cash_and_equivalents", "现金及现金等价物"),
    "preferred_stock": FieldCaliber("currency_amount", "reporting_currency", "point_in_time", False, "preferred_stock", "优先股"),
    "minority_interest": FieldCaliber("currency_amount", "reporting_currency", "point_in_time", False, "minority_interest", "少数股东权益"),
    "net_debt": FieldCaliber("currency_amount", "reporting_currency", "point_in_time", True, "net_debt", "净负债（可正可负）"),
    "eps_ttm": FieldCaliber("per_share", "reporting_currency", "ttm", True, "eps_ttm", "滚动 12 个月每股收益"),
    "bps": FieldCaliber("per_share", "reporting_currency", "point_in_time", True, "bps", "每股净资产"),
    "dps_annual": FieldCaliber("per_share", "reporting_currency", "annual", True, "dps_annual", "年度每股股息"),
    "revenue_ttm": FieldCaliber("currency_amount", "reporting_currency", "ttm", False, "revenue_ttm", "滚动 12 个月营业收入"),
    "ebitda_ttm": FieldCaliber("currency_amount", "reporting_currency", "ttm", True, "ebitda_ttm", "滚动 12 个月 EBITDA"),
    "net_income_ttm": FieldCaliber("currency_amount", "reporting_currency", "ttm", True, "net_income_ttm", "滚动 12 个月归母净利润"),
    "fcf_ttm": FieldCaliber("currency_amount", "reporting_currency", "ttm", True, "fcf_ttm", "滚动 12 个月自由现金流"),
    "pe_ttm": FieldCaliber("ratio", "mixed_requires_fx", "ttm", True, "pe_ttm", "滚动市盈率（股价/EPS，须同币种）"),
    "pb": FieldCaliber("ratio", "mixed_requires_fx", "point_in_time", True, "pb", "市净率（股价/BPS，须同币种）"),
    "ev_to_ebitda": FieldCaliber("ratio", "reporting_currency", "ttm", True, "ev_to_ebitda", "EV/EBITDA 倍数"),
    "ev_to_rev": FieldCaliber("ratio", "reporting_currency", "ttm", True, "ev_to_rev", "EV/Revenue 倍数"),
    "roe_pct": FieldCaliber("pct", "reporting_currency", "ttm", True, "roe_pct", "净资产收益率（%）"),
    "roic_pct": FieldCaliber("pct", "reporting_currency", "ttm", True, "roic_pct", "投入资本回报率（%）"),
    "fcf_yield_pct": FieldCaliber("pct", "mixed_requires_fx", "ttm", True, "fcf_yield_pct", "自由现金流收益率（%）"),
    "dividend_yield_pct": FieldCaliber("pct", "mixed_requires_fx", "annual", True, "dividend_yield_pct", "股息率（%）"),
}


def get_field_caliber(field_name: str) -> FieldCaliber | None:
    """Look up a declared `FieldCaliber` by canonical field name."""
    return CORE_FIELD_CALIBERS.get(str(field_name or "").strip())


def audit_cross_currency_division(
    numerator_field: str,
    numerator_currency: str | None,
    denominator_field: str,
    denominator_currency: str | None,
    *,
    fx_converted: bool = False,
    fx_rate: float | None = None,
    ratio_name: str | None = None,
) -> list[CaliberIssue]:
    """Audit whether a ratio divides numerator and denominator in mismatched currencies without FX alignment.

    Classic bug caught: HK-listed Mainland stock price in HKD divided directly by CNY-reported EPS/BPS/DPS,
    or US-listed ADR market cap in USD divided by CNY revenue.
    """
    issues: list[CaliberIssue] = []
    num_ccy = str(numerator_currency or "").strip().upper()
    den_ccy = str(denominator_currency or "").strip().upper()
    target = ratio_name or f"{numerator_field}/{denominator_field}"

    if not num_ccy or not den_ccy:
        issues.append(
            CaliberIssue(
                code="currency_missing",
                severity="error",
                field=target,
                message_zh=f"{target} 缺少分子或分母币种声明（分子={num_ccy or '缺失'}，分母={den_ccy or '缺失'}），无法确认同币种口径。",
                details={"numerator_currency": num_ccy or None, "denominator_currency": den_ccy or None},
            )
        )
        return issues

    if num_ccy != den_ccy:
        if not fx_converted:
            issues.append(
                CaliberIssue(
                    code="cross_currency_division",
                    severity="error",
                    field=target,
                    message_zh=(
                        f"{target} 存在跨币种混除错误：分子 {numerator_field}（{num_ccy}）与分母 "
                        f"{denominator_field}（{den_ccy}）币种不同且未做汇率折算！"
                    ),
                    details={
                        "numerator_field": numerator_field,
                        "numerator_currency": num_ccy,
                        "denominator_field": denominator_field,
                        "denominator_currency": den_ccy,
                        "fx_converted": False,
                    },
                )
            )
        else:
            fx_num = _safe_finite_float(fx_rate)
            if fx_num is None or fx_num <= 0.0:
                issues.append(
                    CaliberIssue(
                        code="cross_currency_missing_fx_rate",
                        severity="error",
                        field=target,
                        message_zh=(
                            f"{target} 声明已做 {num_ccy}/{den_ccy} 汇率折算，但未提供有效正汇率 fx_rate={fx_rate!r}。"
                        ),
                        details={
                            "numerator_currency": num_ccy,
                            "denominator_currency": den_ccy,
                            "fx_rate": fx_rate,
                        },
                    )
                )
    return issues


def audit_ev_components(
    market_cap: float | None,
    total_debt: float | None,
    cash_and_equivalents: float | None,
    *,
    reported_ev: float | None = None,
    preferred_stock: float | None = None,
    minority_interest: float | None = None,
    has_preferred_stock: bool = False,
    has_minority_interest: bool = False,
    tolerance_pct: float = 1.0,
    field: str = "enterprise_value",
) -> list[CaliberIssue]:
    """Audit Enterprise Value (`EV = MCap + TotalDebt + PreferredStock + MinorityInterest - Cash`).

    Flags:
      1. Missing core inputs (`market_cap`, `total_debt`, `cash_and_equivalents`).
      2. Omitted `preferred_stock` when issuer carries preferred stock (`has_preferred_stock=True`).
      3. Omitted `minority_interest` when issuer carries non-controlling interest (`has_minority_interest=True`).
      4. Discrepancy between `reported_ev` and recomputed EV exceeding `tolerance_pct`.
    """
    issues: list[CaliberIssue] = []

    mc_num = _safe_finite_float(market_cap)
    debt_num = _safe_finite_float(total_debt)
    cash_num = _safe_finite_float(cash_and_equivalents)
    pref_num = _safe_finite_float(preferred_stock)
    mi_num = _safe_finite_float(minority_interest)
    tol_num = _safe_finite_float(tolerance_pct)
    tol_eff = tol_num if (tol_num is not None and tol_num >= 0.0) else 1.0

    for key, raw_val, num_val in (
        ("market_cap", market_cap, mc_num),
        ("total_debt", total_debt, debt_num),
        ("cash_and_equivalents", cash_and_equivalents, cash_num),
    ):
        if num_val is None:
            issues.append(
                CaliberIssue(
                    code="ev_missing_core_component",
                    severity="error",
                    field=field,
                    message_zh=f"企业价值 EV 缺少必要基础项 {key}（当前={raw_val!r}）。",
                    details={"missing_component": key},
                )
            )

    if has_preferred_stock and pref_num is None:
        issues.append(
            CaliberIssue(
                code="ev_missing_preferred_stock",
                severity="error",
                field=field,
                message_zh="发行人资产负债表存在优先股，但 EV 计算未计入 preferred_stock，将系统性低估企业价值。",
                details={"has_preferred_stock": True, "preferred_stock": preferred_stock},
            )
        )

    if has_minority_interest and mi_num is None:
        issues.append(
            CaliberIssue(
                code="ev_missing_minority_interest",
                severity="error",
                field=field,
                message_zh="发行人存在少数股东权益（非控制性权益），但 EV 计算遗漏 minority_interest，将与合并报表 EBITDA/营收口径错配。",
                details={"has_minority_interest": True, "minority_interest": minority_interest},
            )
        )

    if issues:
        return issues

    assert mc_num is not None and debt_num is not None and cash_num is not None
    pref_eff = pref_num if pref_num is not None else 0.0
    mi_eff = mi_num if mi_num is not None else 0.0
    recomputed = mc_num + debt_num + pref_eff + mi_eff - cash_num

    if reported_ev is not None:
        rep = _safe_finite_float(reported_ev)
        if rep is None:
            issues.append(
                CaliberIssue(
                    code="ev_invalid_reported_value",
                    severity="error",
                    field=field,
                    message_zh=f"传入 reported_ev={reported_ev!r} 非有限实数。",
                    details={"reported_ev": reported_ev},
                )
            )
        else:
            denom = max(abs(recomputed), abs(rep), 1e-9)
            diff_pct = abs(rep - recomputed) / denom * 100.0
            if diff_pct > tol_eff:
                # Detect if reported_ev forgot preferred/minority specifically
                simple_ev = mc_num + debt_num - cash_num
                forgot_pref_or_mi = (
                    (pref_eff != 0.0 or mi_eff != 0.0)
                    and abs(rep - simple_ev) / max(abs(simple_ev), 1e-9) * 100.0 <= tol_eff
                )
                issues.append(
                    CaliberIssue(
                        code="ev_omitted_preferred_or_minority" if forgot_pref_or_mi else "ev_reconciliation_mismatch",
                        severity="error",
                        field=field,
                        message_zh=(
                            f"reported_ev ({rep:,.2f}) 与标准 EV ({recomputed:,.2f}) 偏差 {diff_pct:.2f}%，"
                            + (
                                "疑似漏加优先股或少数股东权益。"
                                if forgot_pref_or_mi
                                else f"超过容差 {tol_eff:.2f}%。"
                            )
                        ),
                        details={
                            "reported_ev": rep,
                            "recomputed_ev": round(recomputed, 4),
                            "diff_pct": round(diff_pct, 4),
                            "preferred_stock": preferred_stock,
                            "minority_interest": minority_interest,
                        },
                    )
                )
    return issues


def _period_duration_days(entry: Mapping[str, Any]) -> tuple[int | None, date | None, date | None]:
    if entry.get("start_date") is not None and entry.get("end_date") is not None:
        start_d = _coerce_date(entry["start_date"])
        end_d = _coerce_date(entry["end_date"])
        if start_d is None or end_d is None:
            return None, None, None
        return (end_d - start_d).days + 1, start_d, end_d
    if entry.get("duration_days") is not None:
        dur_num = _safe_finite_float(entry["duration_days"])
        if dur_num is None:
            return None, None, None
        return int(dur_num), None, None
    return None, None, None


def audit_interim_period_stitching(
    periods: Sequence[Mapping[str, Any]],
    *,
    expected_annual_days_range: tuple[int, int] = (350, 380),
    field: str = "ttm_stitch",
) -> list[CaliberIssue]:
    """Audit TTM period stitching against semi-annual (182d) 4-period double-counting & overlaps.

    Classic HK/A-share/EU bug caught: stitching 4 semi-annual (~182-day) reports as if they were
    quarters yields ~728 days (2x annual earnings/revenue), artificially halving P/E!
    """
    issues: list[CaliberIssue] = []
    if not periods:
        issues.append(
            CaliberIssue(
                code="period_empty",
                severity="error",
                field=field,
                message_zh="TTM 拼接期间列表为空，无法核验覆盖天数。",
                details={},
            )
        )
        return issues

    min_days, max_days = expected_annual_days_range
    durations: list[int] = []
    spans: list[tuple[date, date, int]] = []
    semi_annual_count = 0

    for idx, p in enumerate(periods):
        dur, sd, ed = _period_duration_days(p)
        if dur is None or dur <= 0:
            issues.append(
                CaliberIssue(
                    code="period_invalid_duration",
                    severity="error",
                    field=field,
                    message_zh=f"第 {idx + 1} 期缺少有效时长或起止日期（duration={dur!r}）。",
                    details={"index": idx, "period": dict(p)},
                )
            )
            continue
        durations.append(dur)
        ptype = str(p.get("period_type") or "").strip().upper()
        if ptype in ("H1", "H2", "SEMIANNUAL", "HALF", "INTERIM_6M") or (165 <= dur <= 200):
            semi_annual_count += 1
        if sd is not None and ed is not None:
            if ed < sd:
                issues.append(
                    CaliberIssue(
                        code="period_inverted_dates",
                        severity="error",
                        field=field,
                        message_zh=f"第 {idx + 1} 期结束日 {ed} 早于起始日 {sd}。",
                        details={"index": idx, "start_date": sd.isoformat(), "end_date": ed.isoformat()},
                    )
                )
            else:
                spans.append((sd, ed, idx))

    # Overlap check when explicit date spans are supplied
    if len(spans) >= 2:
        spans_sorted = sorted(spans, key=lambda x: (x[0], x[1]))
        for (s1, e1, i1), (s2, e2, i2) in zip(spans_sorted, spans_sorted[1:]):
            if s2 <= e1:
                overlap_days = (min(e1, e2) - s2).days + 1
                issues.append(
                    CaliberIssue(
                        code="period_overlap",
                        severity="error",
                        field=field,
                        message_zh=(
                            f"期间 #{i1 + 1}（{s1}..{e1}）与期间 #{i2 + 1}（{s2}..{e2}）存在 {overlap_days} 天重叠，"
                            "禁止直接加总为 TTM。"
                        ),
                        details={"overlap_days": overlap_days, "indices": [i1, i2]},
                    )
                )

    total_days = sum(durations)
    if semi_annual_count >= 3 and total_days > max_days:
        issues.append(
            CaliberIssue(
                code="interim_double_count_ttm",
                severity="error",
                field=field,
                message_zh=(
                    f"检测到将 {semi_annual_count} 个半年报（约 182 天/期）误拼为 TTM，总覆盖 {total_days} 天"
                    f"（正常 TTM 为 {min_days}–{max_days} 天），将导致利润/营收翻倍、估值倍数腰斩！"
                ),
                details={
                    "period_count": len(periods),
                    "semi_annual_count": semi_annual_count,
                    "total_days": total_days,
                    "durations": durations,
                },
            )
        )
    elif durations and (total_days < min_days or total_days > max_days):
        issues.append(
            CaliberIssue(
                code="period_coverage_mismatch",
                severity="error",
                field=field,
                message_zh=(
                    f"TTM 拼接总覆盖天数 {total_days} 天超出合理年化区间 [{min_days}, {max_days}] 天。"
                ),
                details={
                    "period_count": len(periods),
                    "total_days": total_days,
                    "expected_range": [min_days, max_days],
                    "durations": durations,
                },
            )
        )
    return issues


def audit_sign_flip(
    field_name: str,
    values: Mapping[str, float | None] | Sequence[float | None],
    *,
    expected_positive: bool | None = None,
    ratio_denominator: float | None = None,
    ratio_value: float | None = None,
) -> list[CaliberIssue]:
    """Detect sign-flip anomalies on valuation multiples or sign-flip-sensitive financial series.

    Checks:
      1. Negative or zero denominator paired with a reported multiple (e.g., negative EPS / EBITDA
         producing negative or inverted P/E or EV/EBITDA).
      2. Sign flip across a sequence / mapping of observations on a `sign_flip_sensitive=True` field.
      3. Unexpected negative value when `expected_positive=True`.
    """
    issues: list[CaliberIssue] = []
    caliber = get_field_caliber(field_name)
    sensitive = caliber.sign_flip_sensitive if caliber is not None else True

    if ratio_denominator is not None:
        den = _safe_finite_float(ratio_denominator)
        rv = _safe_finite_float(ratio_value)
        if den is None or den <= 0.0:
            if rv is not None:
                issues.append(
                    CaliberIssue(
                        code="sign_flip_negative_denominator",
                        severity="error",
                        field=field_name,
                        message_zh=(
                            f"{field_name} 分母为非正值或无效值（{ratio_denominator!r}），却仍输出估值倍数 {rv:g}；"
                            "负分母下倍数发生翻号失真，应置空或转用替代估值范式。"
                        ),
                        details={"ratio_denominator": den if den is not None else ratio_denominator, "ratio_value": rv},
                    )
                )

    items: list[tuple[str, float]] = []
    if isinstance(values, Mapping):
        for k, v in values.items():
            fv = _safe_finite_float(v)
            if fv is not None:
                items.append((str(k), fv))
    else:
        for idx, v in enumerate(values):
            fv = _safe_finite_float(v)
            if fv is not None:
                items.append((f"#{idx}", fv))

    if expected_positive is True:
        neg_labels = [lbl for lbl, v in items if v < 0.0]
        if neg_labels:
            issues.append(
                CaliberIssue(
                    code="sign_flip_unexpected_negative",
                    severity="error",
                    field=field_name,
                    message_zh=f"{field_name} 预期为正值口径，但在 {neg_labels} 出现负值。",
                    details={"negative_labels": neg_labels},
                )
            )

    if sensitive and len(items) >= 2:
        prev_lbl, prev_val = items[0]
        for cur_lbl, cur_val in items[1:]:
            if (prev_val > 0.0 and cur_val < 0.0) or (prev_val < 0.0 and cur_val > 0.0):
                issues.append(
                    CaliberIssue(
                        code="sign_flip_detected",
                        severity="warn",
                        field=field_name,
                        message_zh=(
                            f"翻号敏感字段 {field_name} 在 {prev_lbl} ({prev_val:g}) → {cur_lbl} ({cur_val:g}) "
                            "发生正负号翻转，请核验是否存在盈亏切换、净现金/净负债符号反转或数据源取反。"
                        ),
                        details={
                            "from_label": prev_lbl,
                            "from_value": prev_val,
                            "to_label": cur_lbl,
                            "to_value": cur_val,
                        },
                    )
                )
            if cur_val != 0.0:
                prev_lbl, prev_val = cur_lbl, cur_val
    return issues


__all__ = [
    "CORE_FIELD_CALIBERS",
    "CaliberIssue",
    "FieldCaliber",
    "audit_cross_currency_division",
    "audit_ev_components",
    "audit_interim_period_stitching",
    "audit_sign_flip",
    "get_field_caliber",
]

"""China Deposit Insurance & PBOC Large-CD Ladder Engine (100% Pure Python Stdlib).

Encodes:
1. Statutory ¥500,000 per-depositor, per-independent-legal-person-bank principal + interest
   deposit insurance cap (`存款保险条例`第二条、第四条、第五条).
   - Explicitly flags the high-risk foreign bank branch confusion trap (`check_foreign_bank_branch_trap`):
     foreign bank branches in mainland China are NOT covered by China deposit insurance, even though
     their statutory minimum single-deposit threshold for domestic citizens is also ¥500,000.
2. Multi-bank safe principal cap calculator (`500000 / (1 + r * T)`) preventing principal-looks-safe
   interest overflow across 3Y/5Y fixed deposits & large CDs.
3. PBOC large-CD minimum purchase threshold transition (`中国人民银行公告〔2026〕第30号`):
   - Current: ¥200,000 (`CD_MIN_THRESHOLD_CURRENT_YUAN = 200000`)
   - Effective `2027-03-21`: ¥100,000 (`CD_MIN_THRESHOLD_2027_YUAN = 100000`,
     `CD_THRESHOLD_EFFECTIVE_DATE = "2027-03-21"`) and expanded third-party transfer platforms.
   - Secondary-transfer boundary: single-transfer / no-early-withdrawal limits on secondary CDs
     are common contractual terms in issuing-bank transfer agreements rather than a blanket
     statutory ban.
4. Maturity-spaced CD ladder builder (`build_cd_ladder`) with deterministic 1-yuan conservation.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
import math
from typing import Any, Sequence

DEPOSIT_INSURANCE_CAP_YUAN: int = 500_000
FOREIGN_BANK_BRANCH_MIN_TERM_DEPOSIT_YUAN: int = 500_000
FOREIGN_BANK_BRANCH_LEGAL_BASIS: str = (
    "《存款保险条例》第二条（外国银行在中华人民共和国境内设立的分行不适用存款保险，另有互惠安排除外）；"
    "《中华人民共和国外资银行管理条例》第三十一条（外国银行分行可吸收中国境内公民每笔不少于 50 万元人民币的定期存款）"
)
CD_MIN_THRESHOLD_CURRENT_YUAN: int = 200_000
CD_MIN_THRESHOLD_2027_YUAN: int = 100_000
CD_THRESHOLD_EFFECTIVE_DATE: str = "2027-03-21"
CD_PBOC_2026_NO30_NOTICE: str = "中国人民银行公告〔2026〕第30号"

CD_TRANSFER_RULES_NOTE_ZH: str = (
    "大额存单常见的“仅支持单次转让（禁二次转让）”及“二级市场受让后不可提前支取（二手禁提支）”属于各银行每期转让协议的常见合同约定，"
    "而非国家一刀切立法禁止；自 2027-03-21 起按《中国人民银行公告〔2026〕第30号》，个人大额存单起存门槛降至 10 万元并拓宽至第三方平台转让，"
    "实操须逐期核对发行行与平台协议。同一独立法人银行下的活期、定存、大额存单与结构性存款本金及应计利息合并适用 50 万元存款保险上限。"
)

CD_TRANSFER_POLICY_DETAILS: dict[str, Any] = {
    "notice": CD_PBOC_2026_NO30_NOTICE,
    "effective_date": CD_THRESHOLD_EFFECTIVE_DATE,
    "min_threshold_before_yuan": CD_MIN_THRESHOLD_CURRENT_YUAN,
    "min_threshold_from_20270321_yuan": CD_MIN_THRESHOLD_2027_YUAN,
    "third_party_transfer_platforms_enabled": True,
    "secondary_retransfer_limit_nature": "bank_contractual_convention_not_blanket_statute",
    "secondary_early_withdrawal_limit_nature": "bank_contractual_convention_not_blanket_statute",
    "note_zh": CD_TRANSFER_RULES_NOTE_ZH,
}


def check_foreign_bank_branch_trap(
    *,
    is_foreign_bank_branch: bool = True,
    deposit_yuan: float | None = None,
    bank_name: str | None = None,
) -> dict[str, Any]:
    """Validate the foreign bank branch deposit-insurance exclusion & ¥500,000 threshold confusion trap.

    Under Article 2 of China's Deposit Insurance Regulations (`存款保险条例`第二条),
    branches of foreign banks operating in mainland China (non-subsidiary branches) are NOT
    covered by China's ¥500,000 deposit insurance scheme (unlike locally incorporated foreign-bank
    subsidiaries such as HSBC China / Standard Chartered China). Yet under Article 31 of the
    Foreign-Funded Banks Regulations, foreign bank branches may accept time deposits from mainland
    citizens starting at ¥500,000 per deposit — creating an acute ¥500,000 numerical confusion trap.
    """
    amt: float | None = None
    if deposit_yuan is not None:
        amt = float(deposit_yuan)
        if not math.isfinite(amt) or amt < 0.0:
            raise ValueError(f"deposit_yuan must be finite and >= 0, got {deposit_yuan!r}")

    label = f"（{bank_name}）" if bank_name else ""
    if not is_foreign_bank_branch:
        return {
            "is_foreign_bank_branch": False,
            "covered_by_cn_deposit_insurance": True,
            "severity": "INFO",
            "confusion_trap_triggered": False,
            "statutory_min_deposit_yuan": None,
            "deposit_insurance_cap_yuan": DEPOSIT_INSURANCE_CAP_YUAN,
            "deposit_yuan": _round_half_up(amt, 2) if amt is not None else None,
            "uninsured_amount_yuan": (
                _round_half_up(max(0.0, amt - DEPOSIT_INSURANCE_CAP_YUAN), 2) if amt is not None else 0.0
            ),
            "meets_branch_50w_min_threshold": None,
            "legal_basis": "《存款保险条例》第二条、第五条（境内独立法人银行适用最高 50 万元存款保险限额）",
            "warning_zh": (
                f"境内设立的独立法人银行{label}（含外资法人银行，如“XX银行（中国）有限公司”）适用中国存款保险制度，"
                "同一独立法人银行本息合计最高受保 50 万元。"
            ),
        }

    meets_min = (amt >= FOREIGN_BANK_BRANCH_MIN_TERM_DEPOSIT_YUAN) if amt is not None else None
    return {
        "is_foreign_bank_branch": True,
        "covered_by_cn_deposit_insurance": False,
        "severity": "RED_HIGH_RISK",
        "confusion_trap_triggered": True,
        "statutory_min_deposit_yuan": FOREIGN_BANK_BRANCH_MIN_TERM_DEPOSIT_YUAN,
        "deposit_insurance_cap_yuan": 0,
        "deposit_yuan": _round_half_up(amt, 2) if amt is not None else None,
        "uninsured_amount_yuan": _round_half_up(amt, 2) if amt is not None else None,
        "meets_branch_50w_min_threshold": meets_min,
        "legal_basis": FOREIGN_BANK_BRANCH_LEGAL_BASIS,
        "warning_zh": (
            f"【红灯高危混淆警示】外国银行境内分行{label}依据《存款保险条例》第二条**不投保中国存款保险**"
            "（中国存保受保上限为 ¥0，而非 ¥500,000）！"
            "其向境内居民吸收定期存款的“单笔不少于 50 万元”起存门槛恰与存款保险 50 万元限额数字重合，切勿误认为 50 万元受保；"
            "请核实合同主体是否为境内独立法人外资银行（通常全称含“（中国）有限公司”）。"
        ),
    }


def _parse_iso_date(val: str | date) -> date:
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val).strip()[:10])


def _add_months(start: date, months: int) -> date:
    total_months = (start.year * 12 + (start.month - 1)) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    # Clamp day to end of target month
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    last_day = (next_month - date(year, month, 1)).days
    return date(year, month, min(start.day, last_day))


def _round_half_up(val: float, digits: int = 2) -> float:
    if not math.isfinite(val):
        return val
    q = Decimal("1") if digits <= 0 else Decimal(f"1e-{digits}")
    out = float(Decimal(f"{val:.15g}").quantize(q, rounding=ROUND_HALF_UP))
    return 0.0 if out == 0.0 else out


def cd_min_threshold_yuan(as_of_date: str | date | None = None) -> int:
    """Return statutory personal large-CD minimum purchase threshold in yuan.

    Returns ¥100,000 on/after `2027-03-21` (`CD_THRESHOLD_EFFECTIVE_DATE`), else ¥200,000.
    """
    if as_of_date is None:
        return CD_MIN_THRESHOLD_CURRENT_YUAN
    d = _parse_iso_date(as_of_date)
    eff = _parse_iso_date(CD_THRESHOLD_EFFECTIVE_DATE)
    return CD_MIN_THRESHOLD_2027_YUAN if d >= eff else CD_MIN_THRESHOLD_CURRENT_YUAN


def multi_bank_safe_principal_cap(
    rate_pct: float,
    term_years: float,
    *,
    total_deposit_yuan: float | None = None,
    cap_yuan: float = float(DEPOSIT_INSURANCE_CAP_YUAN),
    compound: bool = False,
    is_foreign_bank_branch: bool = False,
) -> dict[str, Any]:
    """Compute per-bank safe principal cap under the ¥500,000 principal+interest deposit insurance rule.

    For standard simple-interest Chinese fixed deposits / CDs:
        max_safe_principal_per_bank = cap_yuan / (1 + (rate_pct / 100) * term_years)

    Uses exact Decimal flooring so `max_safe_principal_per_bank * growth_factor <= cap_yuan`
    strictly without floating-point overflow. When `is_foreign_bank_branch=True`, flags the
    statutory non-coverage under Article 2 of China's Deposit Insurance Regulations (cap = ¥0).
    """
    r_pct = float(rate_pct)
    t_yrs = float(term_years)
    cap = float(cap_yuan)
    if not math.isfinite(r_pct) or r_pct < 0.0 or r_pct > 100.0:
        raise ValueError(f"rate_pct must be finite and in [0, 100], got {rate_pct!r}")
    if not math.isfinite(t_yrs) or t_yrs <= 0.0 or t_yrs > 50.0:
        raise ValueError(f"term_years must be positive finite and <= 50, got {term_years!r}")
    if not math.isfinite(cap) or cap <= 0.0:
        raise ValueError(f"cap_yuan must be positive finite, got {cap_yuan!r}")

    d_rate = Decimal(str(r_pct)) / Decimal("100")
    d_term = Decimal(str(t_yrs))
    d_cap = Decimal(str(cap))

    if compound:
        factor_f = (1.0 + r_pct / 100.0) ** t_yrs
        d_factor = Decimal(f"{factor_f:.15g}")
    else:
        d_factor = Decimal("1") + d_rate * d_term

    if is_foreign_bank_branch:
        trap = check_foreign_bank_branch_trap(
            is_foreign_bank_branch=True,
            deposit_yuan=total_deposit_yuan,
        )
        res_fb: dict[str, Any] = {
            "cap_yuan": 0.0,
            "rate_pct": _round_half_up(r_pct, 4),
            "term_years": _round_half_up(t_yrs, 4),
            "compound": bool(compound),
            "is_foreign_bank_branch": True,
            "covered_by_cn_deposit_insurance": False,
            "foreign_bank_branch_trap": trap,
            "growth_factor": _round_half_up(float(d_factor), 6),
            "max_safe_principal_per_bank_yuan": 0.0,
            "max_safe_principal_floor_yuan": 0,
            "total_deposit_yuan": None,
            "single_bank_interest_yuan": None,
            "single_bank_maturity_total_yuan": None,
            "interest_overflow_yuan": None,
            "interest_overflow_warning": True,
            "principal_within_cap_but_interest_overflows": False,
            "min_bank_count": None,
            "recommended_per_bank_principal_yuan": 0.0,
            "warning_zh": trap["warning_zh"],
        }
        if total_deposit_yuan is not None:
            tot = float(total_deposit_yuan)
            if not math.isfinite(tot) or tot < 0.0:
                raise ValueError(f"total_deposit_yuan must be finite and >= 0, got {total_deposit_yuan!r}")
            d_tot = Decimal(str(tot))
            d_maturity = d_tot * d_factor
            d_interest = d_maturity - d_tot
            res_fb.update(
                {
                    "total_deposit_yuan": _round_half_up(tot, 2),
                    "single_bank_interest_yuan": _round_half_up(float(d_interest), 2),
                    "single_bank_maturity_total_yuan": _round_half_up(float(d_maturity), 2),
                    "interest_overflow_yuan": _round_half_up(float(d_maturity), 2),
                    "interest_overflow_warning": tot > 0.0,
                }
            )
        return res_fb

    # Exact floor to 2 decimal places (cents) and whole yuan so principal * factor <= cap strictly
    d_exact_safe = d_cap / d_factor
    d_safe_cent = d_exact_safe.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    safe_floor_yuan = int(d_exact_safe.to_integral_value(rounding=ROUND_FLOOR))
    safe_cap_yuan = float(d_safe_cent)

    res: dict[str, Any] = {
        "cap_yuan": _round_half_up(cap, 2),
        "rate_pct": _round_half_up(r_pct, 4),
        "term_years": _round_half_up(t_yrs, 4),
        "compound": bool(compound),
        "is_foreign_bank_branch": False,
        "covered_by_cn_deposit_insurance": True,
        "foreign_bank_branch_trap": None,
        "growth_factor": _round_half_up(float(d_factor), 6),
        "max_safe_principal_per_bank_yuan": safe_cap_yuan,
        "max_safe_principal_floor_yuan": safe_floor_yuan,
        "total_deposit_yuan": None,
        "single_bank_interest_yuan": None,
        "single_bank_maturity_total_yuan": None,
        "interest_overflow_yuan": None,
        "interest_overflow_warning": False,
        "principal_within_cap_but_interest_overflows": False,
        "min_bank_count": None,
        "recommended_per_bank_principal_yuan": None,
        "warning_zh": (
            f"按年利率 {r_pct:.2f}%、期限 {t_yrs:g} 年核算，单家独立法人银行安全本金上限为 "
            f"¥{safe_cap_yuan:,.2f}（整元下限 ¥{safe_floor_yuan:,}），确保到期本息不超过 ¥{cap:,.0f}。"
        ),
    }

    if total_deposit_yuan is not None:
        tot = float(total_deposit_yuan)
        if not math.isfinite(tot) or tot < 0.0:
            raise ValueError(f"total_deposit_yuan must be finite and >= 0, got {total_deposit_yuan!r}")
        d_tot = Decimal(str(tot))
        d_maturity = d_tot * d_factor
        d_interest = d_maturity - d_tot
        d_overflow = max(Decimal("0"), d_maturity - d_cap)
        overflows = d_maturity > d_cap
        principal_safe_interest_over = (d_tot <= d_cap) and overflows

        if d_tot == 0:
            min_banks = 0
            per_bank = 0.0
        else:
            # Exact bank count guaranteeing (tot / n) * factor <= cap <=> tot * factor <= n * cap
            min_banks = int((d_maturity / d_cap).to_integral_value(rounding=ROUND_FLOOR))
            if Decimal(min_banks) * d_cap < d_maturity:
                min_banks += 1
            min_banks = max(1, min_banks)
            d_per_bank = min(
                d_safe_cent,
                (d_tot / Decimal(min_banks)).quantize(Decimal("0.01"), rounding=ROUND_FLOOR),
            )
            per_bank = float(d_per_bank)

        if principal_safe_interest_over:
            warn_msg = (
                f"本金 ¥{tot:,.2f} 虽未超 ¥{cap:,.0f}，但 {t_yrs:g} 年期按 {r_pct:.2f}% 计息后到期本息达 "
                f"¥{float(d_maturity):,.2f}，利息溢出存款保险上限 ¥{float(d_overflow):,.2f}！"
                f"请至少分散至 {min_banks} 家独立法人银行（每家不超过 ¥{safe_cap_yuan:,.2f}）。"
            )
        elif overflows:
            warn_msg = (
                f"单家银行存入 ¥{tot:,.2f} 到期本息将达 ¥{float(d_maturity):,.2f}，"
                f"超出 ¥{cap:,.0f} 存款保险上限 ¥{float(d_overflow):,.2f}；"
                f"至少需分散至 {min_banks} 家独立法人银行（建议每家约 ¥{per_bank:,.2f}）。"
            )
        else:
            warn_msg = (
                f"单家银行存入 ¥{tot:,.2f} 到期本息约 ¥{float(d_maturity):,.2f}，"
                f"在 ¥{cap:,.0f} 存款保险上限内（仍须合并同一银行其他受保存款核算）。"
            )

        res.update(
            {
                "total_deposit_yuan": _round_half_up(tot, 2),
                "single_bank_interest_yuan": _round_half_up(float(d_interest), 2),
                "single_bank_maturity_total_yuan": _round_half_up(float(d_maturity), 2),
                "interest_overflow_yuan": _round_half_up(float(d_overflow), 2),
                "interest_overflow_warning": bool(overflows),
                "principal_within_cap_but_interest_overflows": bool(principal_safe_interest_over),
                "min_bank_count": min_banks,
                "recommended_per_bank_principal_yuan": per_bank,
                "warning_zh": warn_msg,
            }
        )
    return res


def _split_whole_yuan_equal(total_yuan: int, count: int) -> list[int]:
    """Deterministic whole-yuan equal split with exact conservation (remainder to earliest rungs)."""
    base, rem = divmod(total_yuan, count)
    return [base + (1 if idx < rem else 0) for idx in range(count)]


def build_cd_ladder(
    total_principal_yuan: float,
    *,
    tenors_years: Sequence[float] = (1, 2, 3),
    rates_pct: Sequence[float] | None = None,
    as_of_date: str | date | None = None,
    start_date: str | date | None = None,
    cap_yuan: float = float(DEPOSIT_INSURANCE_CAP_YUAN),
    is_foreign_bank_branch: bool = False,
) -> dict[str, Any]:
    """Build a maturity-spaced CD / fixed-deposit ladder with PBOC threshold & deposit insurance checks.

    - Preserves exact 1-yuan conservation across rungs (`sum(rung["principal_yuan"]) == round(total_principal_yuan)`).
    - Applies `CD_MIN_THRESHOLD_2027_YUAN` (¥100,000) on/after `2027-03-21`, else ¥200,000.
    - When `rates_pct` is omitted, does NOT fabricate bank quotes (`rate_pct=None`).
    """
    tot = float(total_principal_yuan)
    if not math.isfinite(tot) or tot <= 0.0:
        raise ValueError(f"total_principal_yuan must be positive finite, got {total_principal_yuan!r}")
    if not tenors_years:
        raise ValueError("tenors_years must be a non-empty sequence of positive maturities")
    tenors = [float(t) for t in tenors_years]
    if any((not math.isfinite(t) or t <= 0.0 or t > 50.0) for t in tenors):
        raise ValueError("All tenors_years entries must be positive finite and <= 50")
    if rates_pct is not None:
        if len(rates_pct) != len(tenors):
            raise ValueError("rates_pct length must match tenors_years length")
        rates = [float(r) for r in rates_pct]
        if any((not math.isfinite(r) or r < 0.0 or r > 100.0) for r in rates):
            raise ValueError("All rates_pct entries must be finite and in [0, 100]")
    else:
        rates = None

    ref_date_raw = as_of_date if as_of_date is not None else start_date
    ref_date = _parse_iso_date(ref_date_raw) if ref_date_raw is not None else None
    threshold = cd_min_threshold_yuan(ref_date)

    total_int_yuan = int(round(tot))
    rung_principals = _split_whole_yuan_equal(total_int_yuan, len(tenors))
    rungs: list[dict[str, Any]] = []

    total_maturity_interest = 0.0
    total_maturity_value = 0.0
    min_banks_needed = 1

    for idx, (tenor, principal) in enumerate(zip(tenors, rung_principals), start=1):
        mat_date = _add_months(ref_date, max(1, int(round(tenor * 12)))) if ref_date is not None else None
        meets_cd = principal >= threshold
        rung: dict[str, Any] = {
            "rung_index": idx,
            "tenor_years": _round_half_up(tenor, 4),
            "maturity_date": mat_date.isoformat() if mat_date is not None else None,
            "principal_yuan": principal,
            "meets_cd_threshold": meets_cd,
            "rate_pct": None,
            "maturity_interest_yuan": None,
            "maturity_total_yuan": None,
            "safe_principal_cap_yuan": None,
            "min_banks_for_rung": None,
            "interest_overflow_warning": False,
        }
        if rates is not None:
            r_pct = rates[idx - 1]
            cap_info = multi_bank_safe_principal_cap(
                r_pct,
                tenor,
                total_deposit_yuan=float(principal),
                cap_yuan=cap_yuan,
                is_foreign_bank_branch=is_foreign_bank_branch,
            )
            rung["rate_pct"] = cap_info["rate_pct"]
            rung["maturity_interest_yuan"] = cap_info["single_bank_interest_yuan"]
            rung["maturity_total_yuan"] = cap_info["single_bank_maturity_total_yuan"]
            rung["safe_principal_cap_yuan"] = cap_info["max_safe_principal_per_bank_yuan"]
            rung["min_banks_for_rung"] = cap_info["min_bank_count"]
            rung["interest_overflow_warning"] = cap_info["interest_overflow_warning"]
            total_maturity_interest += float(cap_info["single_bank_interest_yuan"] or 0.0)
            total_maturity_value += float(cap_info["single_bank_maturity_total_yuan"] or 0.0)
        rungs.append(rung)

    # Combined single-bank check across the whole ladder (if placed in 1 bank)
    if is_foreign_bank_branch:
        min_banks_needed: int | None = None
    elif rates is not None:
        d_total_mat = Decimal(str(_round_half_up(total_maturity_value, 2)))
        d_cap = Decimal(str(cap_yuan))
        min_banks_needed = int((d_total_mat / d_cap).to_integral_value(rounding=ROUND_FLOOR))
        if Decimal(min_banks_needed) * d_cap < d_total_mat:
            min_banks_needed += 1
        min_banks_needed = max(1, min_banks_needed)
    else:
        min_banks_needed = max(1, math.ceil(total_int_yuan / cap_yuan))

    trap = (
        check_foreign_bank_branch_trap(is_foreign_bank_branch=True, deposit_yuan=float(total_int_yuan))
        if is_foreign_bank_branch
        else None
    )

    all_meet_cd = all(r["meets_cd_threshold"] for r in rungs)
    max_affordable_rungs = total_int_yuan // threshold
    return {
        "total_principal_yuan": total_int_yuan,
        "rung_count": len(rungs),
        "tenors_years": [_round_half_up(t, 4) for t in tenors],
        "as_of_date": ref_date.isoformat() if ref_date is not None else None,
        "cd_threshold_yuan": threshold,
        "cd_threshold_effective_date": CD_THRESHOLD_EFFECTIVE_DATE,
        "all_rungs_meet_cd_threshold": all_meet_cd,
        "max_affordable_rungs_at_cd_threshold": max_affordable_rungs,
        "total_maturity_interest_yuan": _round_half_up(total_maturity_interest, 2) if rates is not None else None,
        "total_maturity_value_yuan": _round_half_up(total_maturity_value, 2) if rates is not None else None,
        "min_banks_needed": min_banks_needed,
        "is_foreign_bank_branch": bool(is_foreign_bank_branch),
        "covered_by_cn_deposit_insurance": not bool(is_foreign_bank_branch),
        "foreign_bank_branch_trap": trap,
        "rungs": rungs,
        "transfer_rules_note_zh": CD_TRANSFER_RULES_NOTE_ZH,
    }


__all__ = [
    "CD_MIN_THRESHOLD_2027_YUAN",
    "CD_MIN_THRESHOLD_CURRENT_YUAN",
    "CD_PBOC_2026_NO30_NOTICE",
    "CD_THRESHOLD_EFFECTIVE_DATE",
    "CD_TRANSFER_POLICY_DETAILS",
    "CD_TRANSFER_RULES_NOTE_ZH",
    "DEPOSIT_INSURANCE_CAP_YUAN",
    "FOREIGN_BANK_BRANCH_LEGAL_BASIS",
    "FOREIGN_BANK_BRANCH_MIN_TERM_DEPOSIT_YUAN",
    "build_cd_ladder",
    "cd_min_threshold_yuan",
    "check_foreign_bank_branch_trap",
    "multi_bank_safe_principal_cap",
]

"""Server-rendered, pure-local Household Actuarial Calculators (#3-#6 + Bonus FX) & 7-Tool Hub.

Computes exact server-side defaults directly from `scripts/models_v2/non_equity_v2.py` so every
calculator renders verified institutional math even when JavaScript is disabled, while exposing
clean semantic `data-*` hooks for live client-side recalculation in `scripts/web_assets/app.js`.
"""

from __future__ import annotations

from html import escape
import math
from typing import Any, Sequence

if __package__ and "." in __package__:
    from ..gir_core.tax_rules import SAFE_ANNUAL_FACILITATION_QUOTA_USD, SAFE_FACILITATION_QUOTA_NOTICE_ZH
    from ..models_v2 import non_equity_v2
else:
    from gir_core.tax_rules import SAFE_ANNUAL_FACILITATION_QUOTA_USD, SAFE_FACILITATION_QUOTA_NOTICE_ZH
    from models_v2 import non_equity_v2

_PENSION_BRACKETS: tuple[int, ...] = (0, 3, 10, 20, 25, 30, 35, 45)
_EXTENDED_CSRC_2026_CAPS: dict[str, dict[str, float | None]] = {
    **non_equity_v2.CSRC_2026_SALES_FEE_CAPS,
    "mmf": {
        "a_front_cap_pct": 0.00,
        "c_service_cap_pa_pct": 0.15,
        "c_fee_exempt_after_days": None,
    },
    "money_market": {
        "a_front_cap_pct": 0.00,
        "c_service_cap_pa_pct": 0.15,
        "c_fee_exempt_after_days": None,
    },
}
_FUND_TYPE_LABELS = (
    ("equity", "主动偏股"),
    ("mixed", "混合型"),
    ("bond", "普通债基"),
    ("index", "宽基指数"),
    ("index_bond", "指数债基"),
    ("money_market", "货币基金"),
)


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _render_compare_bars(rows: Sequence[tuple[str, float | None, str, str]]) -> str:
    """Render lightweight pure-CSS horizontal comparison bars using declared classes only."""
    valid = [abs(float(v)) for _, v, _, _ in rows if _is_finite_number(v)]
    max_v = max(valid) if valid else 0.0
    if max_v <= 0.0:
        return ""
    bars: list[str] = []
    for label, val, disp, color in rows:
        pct = min(100.0, max(3.0, abs(float(val)) / max_v * 100.0)) if (_is_finite_number(val) and float(val) != 0.0) else 0.0
        bars.append(
            '<div style="display:grid;grid-template-columns:minmax(96px,136px) 1fr auto;align-items:center;gap:8px;margin:4px 0;">'
            f'<span class="sec-sub" style="margin:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{escape(label)}</span>'
            '<div style="height:8px;border-radius:999px;background:var(--surface-subtle,#e5e7eb);overflow:hidden;" aria-hidden="true">'
            f'<div style="width:{pct:.1f}%;height:100%;border-radius:999px;background:{color};"></div>'
            "</div>"
            f'<strong style="font-size:12.5px;font-variant-numeric:tabular-nums;white-space:nowrap;">{escape(disp)}</strong>'
            "</div>"
        )
    return (
        '<div class="calc-note" data-calc-bars="1" style="margin-top:8px;">'
        '<div class="sec-sub" style="margin:0 0 4px;font-weight:650;">直观横向对比</div>'
        f'{"".join(bars)}</div>'
    )


def _field(
    prefix,
    key,
    label,
    default="",
    *,
    minimum=0,
    maximum=1000000000,
    step="any",
    placeholder="",
    title="",
    input_style="",
):
    ident = f"{prefix}-{key}"
    attr = f"{prefix.split('-')[-1]}-{key}"
    title_attr = f' title="{escape(title, quote=True)}"' if title else ""
    ph_attr = f' placeholder="{escape(placeholder, quote=True)}"' if placeholder else ""
    style_attr = f' style="{escape(input_style, quote=True)}"' if input_style else ""
    return (
        f'<div class="calc-field"><label for="{ident}"{title_attr}>{escape(label)}</label>'
        f'<input id="{ident}" type="number" class="wcalc-input" data-{attr}="1" '
        f'min="{minimum}" max="{maximum}" step="{step}" value="{default}"{ph_attr}{style_attr}></div>'
    )


def _fmt_rmb(val: float | None) -> str:
    if val is None or not math.isfinite(val):
        return "—"
    return f"¥{round(val):,}"


def _fmt_rmb_2(val: float | None) -> str:
    if val is None or not math.isfinite(val):
        return "—"
    return f"¥{val:,.2f}"


def _fmt_signed_pct(val: float | None, digits: int = 2) -> str:
    if val is None or not math.isfinite(val):
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.{digits}f}%"


def _bracket_options_html(default_bracket: int) -> str:
    labels = {
        0: "0%（年应纳税所得额 ≤ 0）",
        3: "3%（≤ 3.6 万）",
        10: "10%（3.6 万–14.4 万）",
        20: "20%（14.4 万–30 万）",
        25: "25%（30 万–42 万）",
        30: "30%（42 万–66 万）",
        35: "35%（66 万–96 万）",
        45: "45%（> 96 万）",
    }
    return "".join(
        f'<option value="{b}"{" selected" if b == default_bracket else ""}>{escape(labels[b])}</option>'
        for b in _PENSION_BRACKETS
    )


# ---------------------------------------------------------------------------
# Deterministic Backend Math Wrappers (100% Parity w/ non_equity_v2 & app.js)
# ---------------------------------------------------------------------------

def compute_pension_eet(
    *,
    marginal_tax_pct: float = 20,
    annual_taxable_income_rmb: float | None = None,
    annual_contrib_rmb: float = 12000.0,
    years_to_retire: int = 20,
    gross_return_pct: float = 4.0,
    y_share_fee_saving_pct: float = 0.0,
) -> dict[str, Any]:
    """Compute personal pension EET vs taxable account metrics using `non_equity_v2.pension_eet_benefit`."""
    if (
        not _is_finite_number(marginal_tax_pct)
        or not 0.0 <= float(marginal_tax_pct) <= 45.0
        or (annual_taxable_income_rmb is not None and (not _is_finite_number(annual_taxable_income_rmb) or float(annual_taxable_income_rmb) < 0.0))
        or not _is_finite_number(annual_contrib_rmb)
        or float(annual_contrib_rmb) < 0.0
        or not _is_finite_number(years_to_retire)
        or int(years_to_retire) < 0
        or not _is_finite_number(gross_return_pct)
        or float(gross_return_pct) <= -100.0
        or not _is_finite_number(y_share_fee_saving_pct)
        or float(y_share_fee_saving_pct) < 0.0
    ):
        return {
            "status": "invalid_input",
            "error_zh": "请填写合法的非负年缴费额、距退休年数与收益率（综合所得应纳税所得额单位为元）。",
            "annual_contrib_rmb": None,
            "years_to_retire": None,
            "gross_return_pct": None,
            "annual_tax_saved_rmb": None,
            "net_annual_outlay_rmb": None,
            "pension_fv_pure_tax_rmb": None,
            "taxable_fv_rmb": None,
            "pure_tax_arbitrage_advantage_pct": None,
            "effective_after_tax_cagr_pct": None,
            "recommended": False,
        }
    res = non_equity_v2.pension_eet_benefit(
        marginal_tax_pct=marginal_tax_pct,
        years_to_retire=years_to_retire,
        gross_return_pct=gross_return_pct,
        y_share_fee_saving_pct=y_share_fee_saving_pct,
        annual_contrib_rmb=annual_contrib_rmb,
        annual_taxable_income_rmb=annual_taxable_income_rmb,
    )
    return {
        **res,
        "status": "ok",
        "annual_contrib_rmb": round(annual_contrib_rmb, 2),
        "years_to_retire": years_to_retire,
        "gross_return_pct": round(gross_return_pct, 3),
    }


def compute_fund_ac(
    *,
    fund_type: str = "equity",
    a_front_fee_pct: float | None = None,
    c_service_fee_pa_pct: float | None = None,
    hold_days: int = 365,
    amount_rmb: float = 100000.0,
    cap_c_service_at_1yr: bool = True,
    redemption_rmb: float | None = None,
    a_redemp_fee_pct: float | None = None,
    c_redemp_fee_pct: float | None = None,
    direct: bool = False,
) -> dict[str, Any]:
    """Static principal, common redemption base. Contract fees override ordinary minima upwards."""
    if not _is_finite_number(amount_rmb) or float(amount_rmb) <= 0.0:
        return {
            "status": "invalid_input",
            "error_zh": "投入金额须大于 0 元（请填写正数金额后再比较 A/C 份额费用）。",
            "requested_fund_type": fund_type,
            "hold_days": hold_days if isinstance(hold_days, int) and not isinstance(hold_days, bool) else None,
            "amount_rmb": None,
            "a_fee_pct": None,
            "c_fee_pct": None,
            "a_fee_rmb": None,
            "c_fee_rmb": None,
            "cheaper_share": None,
            "saving_rmb": None,
            "redemption_pending": False,
        }
    if type(hold_days) is not int or hold_days <= 0:
        return {
            "status": "invalid_input",
            "error_zh": "预计持有天数须为大于 0 的整数天。",
            "requested_fund_type": fund_type,
            "hold_days": None,
            "amount_rmb": non_equity_v2._round_half_up(float(amount_rmb), 2),
            "a_fee_pct": None,
            "c_fee_pct": None,
            "a_fee_rmb": None,
            "c_fee_rmb": None,
            "cheaper_share": None,
            "saving_rmb": None,
            "redemption_pending": False,
        }
    redemption = amount_rmb if redemption_rmb is None else redemption_rmb
    if (
        not _is_finite_number(redemption)
        or float(redemption) < 0.0
        or any(
            v is not None and (not _is_finite_number(v) or not 0.0 <= float(v) <= 100.0)
            for v in (a_redemp_fee_pct, c_redemp_fee_pct, a_front_fee_pct, c_service_fee_pa_pct)
        )
    ):
        raise ValueError("Invalid amount or holding period")

    norm_type = str(fund_type or "equity").strip().lower()
    if norm_type in ("money_market", "mmf"):
        caps = _EXTENDED_CSRC_2026_CAPS[norm_type]
        a_front = 0.0 if direct else float(caps["a_front_cap_pct"] if a_front_fee_pct is None else a_front_fee_pct)
        c_serv = 0.0 if direct else float(caps["c_service_cap_pa_pct"] if c_service_fee_pa_pct is None else c_service_fee_pa_pct)
        a_exit = float(a_redemp_fee_pct or 0.0) * float(redemption) / float(amount_rmb)
        c_exit = float(c_redemp_fee_pct or 0.0) * float(redemption) / float(amount_rmb)
        a_pct = a_front + a_exit
        c_pct = c_serv * (hold_days / 365.0) + c_exit
        a_rmb, c_rmb = (non_equity_v2._round_half_up(float(amount_rmb) * pct / 100.0, 2) for pct in (a_pct, c_pct))
        be_days = 0.0 if a_front == 0.0 and c_serv > 0.0 else (
            non_equity_v2._round_half_up((a_front / c_serv) * 365.0, 1) if c_serv > 0.0 else None
        )
        return {
            "status": "ok",
            "fund_type": norm_type,
            "requested_fund_type": fund_type,
            "a_front_fee_pct": non_equity_v2._round_half_up(a_front, 4),
            "c_service_fee_pa_pct": non_equity_v2._round_half_up(c_serv, 4),
            "cap_c_service_at_1yr": False,
            "exceeds_2026_csrc_cap": bool(a_front > 0.0 + 1e-9 or c_serv > 0.15 + 1e-9),
            "csrc_2026_caps": dict(caps),
            "c_max_cumulative_fee_pct": None,
            "breakeven_days": be_days,
            "breakeven_years": non_equity_v2._round_half_up(be_days / 365.0, 2) if be_days is not None else None,
            "linear_uncapped_breakeven_days": be_days,
            "a_never_breaks_even_under_1yr_cap": False,
            "hold_days": hold_days,
            "amount_rmb": non_equity_v2._round_half_up(float(amount_rmb), 2),
            "a_fee_pct": non_equity_v2._round_half_up(a_pct, 4),
            "c_fee_pct": non_equity_v2._round_half_up(c_pct, 4),
            "a_fee_rmb": a_rmb,
            "c_fee_rmb": c_rmb,
            "redemption_floor_pct": 0.0,
            "redemption_pending": False,
            "redemption_rmb": redemption,
            "cheaper_share": "tie" if a_rmb == c_rmb else ("A" if a_rmb < c_rmb else "C"),
            "saving_rmb": non_equity_v2._round_half_up(abs(a_rmb - c_rmb), 2),
        }

    minimum = non_equity_v2.redemption_floor_pct(fund_type, hold_days)
    unresolved = minimum is None and (a_redemp_fee_pct is None or c_redemp_fee_pct is None)
    a_exit = max(minimum or 0, a_redemp_fee_pct or 0) * redemption / amount_rmb
    c_exit = max(minimum or 0, c_redemp_fee_pct or 0) * redemption / amount_rmb
    res = non_equity_v2.fund_ac_breakeven_days(
        fund_type=fund_type, cap_c_service_at_1yr=cap_c_service_at_1yr,
        a_front_fee_pct=0 if direct else a_front_fee_pct,
        c_service_fee_pa_pct=0 if direct else c_service_fee_pa_pct,
        a_redemp_fee_pct=a_exit, c_redemp_fee_pct=c_exit,
    )
    eff_days = min(hold_days, 365) if cap_c_service_at_1yr else hold_days
    a_pct = res["a_front_fee_pct"] + a_exit
    c_pct = res["c_service_fee_pa_pct"] * eff_days / 365 + c_exit
    a_rmb, c_rmb = (non_equity_v2._round_half_up(amount_rmb * pct / 100, 2) for pct in (a_pct, c_pct))
    return {
        **res,
        "status": "ok",
        "requested_fund_type": fund_type,
        "hold_days": hold_days,
        "amount_rmb": non_equity_v2._round_half_up(amount_rmb, 2),
        "a_fee_pct": non_equity_v2._round_half_up(a_pct, 4),
        "c_fee_pct": non_equity_v2._round_half_up(c_pct, 4),
        "a_fee_rmb": a_rmb,
        "c_fee_rmb": c_rmb,
        "redemption_floor_pct": minimum,
        "redemption_pending": unresolved,
        "redemption_rmb": redemption,
        "cheaper_share": None if unresolved else "tie" if a_rmb == c_rmb else "A" if a_rmb < c_rmb else "C",
        "saving_rmb": None if unresolved else non_equity_v2._round_half_up(abs(a_rmb - c_rmb), 2),
    }


def compute_mortgage_tail(
    *,
    mortgage_rate_pct: float = 3.05,
    remaining_principal_rmb: float = 800000.0,
    marginal_tax_pct: float = 20.0,
    claim_first_mortgage_deduction: bool = True,
    candidate_after_tax_yield_pct: float = 1.70,
    **scenario: Any,
) -> dict[str, Any]:
    """Compute mortgage prepayment hurdle & keep-small-tail threshold via `non_equity_v2.mortgage_prepay_hurdle`."""
    if (
        not _is_finite_number(mortgage_rate_pct)
        or float(mortgage_rate_pct) < 0.0
        or not _is_finite_number(remaining_principal_rmb)
        or float(remaining_principal_rmb) < 0.0
        or not _is_finite_number(marginal_tax_pct)
        or not 0.0 <= float(marginal_tax_pct) <= 45.0
        or not _is_finite_number(candidate_after_tax_yield_pct)
        or float(candidate_after_tax_yield_pct) <= -100.0
    ):
        return {
            "status": "invalid_input",
            "error_zh": "请填写合法的非负房贷利率、剩余本金与税后参照收益率。",
            "remaining_principal_rmb": None,
            "marginal_tax_pct": None,
            "partial_saving_pv_rmb": None,
            "full_saving_pv_rmb": None,
            "effective_mortgage_hurdle_pct": None,
        }
    res = non_equity_v2.mortgage_prepay_hurdle(
        mortgage_rate_pct=mortgage_rate_pct,
        candidate_after_tax_yield_pct=candidate_after_tax_yield_pct,
        claim_first_mortgage_deduction=claim_first_mortgage_deduction,
        marginal_tax_pct=marginal_tax_pct,
        remaining_principal_rmb=remaining_principal_rmb,
        **scenario,
    )
    return {
        **res,
        "status": "ok",
        "remaining_principal_rmb": round(remaining_principal_rmb, 2),
        "marginal_tax_pct": marginal_tax_pct,
    }


def compute_insurance_irr(
    *,
    annual_premium_rmb: float = 50000.0,
    pay_years: int = 5,
    hold_years: int = 20,
    surrender_value_rmb: float = 360000.0,
    realize_pct: float = 100.0,
    guaranteed_surrender_rmb: float | None = None,
) -> dict[str, Any]:
    """Compute true compound IRR for savings insurance using `non_equity_v2.solve_irr`.

    Explicitly rejects `annual_premium_rmb <= 0`, `pay_years <= 0`, `hold_years <= 0`,
    negative surrender values, or out-of-range realization rates instead of silently
    clamping to ¥100 or 1 year. Supports early surrender during the payment period
    (`pay_years > hold_years`) by capping paid installments at `min(pay_years, hold_years)`.
    """
    def _invalid_result(msg: str) -> dict[str, Any]:
        return {
            "annual_premium_rmb": None,
            "pay_years": None,
            "hold_years": None,
            "total_paid_rmb": None,
            "guaranteed_floor_rmb": None,
            "illustrated_surrender_rmb": None,
            "effective_surrender_rmb": None,
            "net_profit_rmb": None,
            "true_irr_pct": None,
            "guaranteed_irr_pct": None,
            "illustrated_irr_pct": None,
            "simple_yield_illusion_pct": None,
            "principal_loss": None,
            "status": "invalid_input",
            "error_zh": msg,
            "error": msg,
        }

    if not _is_finite_number(annual_premium_rmb) or float(annual_premium_rmb) <= 0.0:
        return _invalid_result("年交保费须大于 0 元（请填写合同实际正数保费，避免零值或负值产生失真 IRR）。")
    if not _is_finite_number(pay_years) or float(pay_years) <= 0.0 or int(pay_years) != float(pay_years):
        return _invalid_result("缴费年期须为大于 0 的整数年。")
    if not _is_finite_number(hold_years) or float(hold_years) <= 0.0 or int(hold_years) != float(hold_years):
        return _invalid_result("持有至退保年数须为大于 0 的整数年。")
    pay_n = int(pay_years)
    hold_n = int(hold_years)
    early_surrender_during_pay = pay_n > hold_n
    actual_pay_n = min(pay_n, hold_n)
    if not _is_finite_number(surrender_value_rmb) or float(surrender_value_rmb) < 0.0:
        return _invalid_result("演示退保现金价值须为非负数（元）。")
    if not _is_finite_number(realize_pct) or not 0.0 <= float(realize_pct) <= 200.0:
        return _invalid_result("分红实现率须在 0% 至 200% 之间。")

    prem = float(annual_premium_rmb)
    total_paid = prem * actual_pay_n
    surr = float(surrender_value_rmb)
    real = float(realize_pct)

    def annualized(value):
        if value is None:
            return None
        cfs = [-prem] * actual_pay_n + [0.0] * (hold_n - actual_pay_n) + [value]
        result = non_equity_v2.solve_irr(cfs)
        return non_equity_v2._round_half_up(result * 100, 3) if result is not None else None

    guaranteed_floor = guaranteed_surrender_rmb
    if guaranteed_floor is not None and (not _is_finite_number(guaranteed_floor) or not 0 <= float(guaranteed_floor) <= surr):
        raise ValueError("Guarantee must lie between zero and the illustration")
    if guaranteed_floor is None and real != 100:
        return {
            "guaranteed_floor_rmb": None,
            "effective_surrender_rmb": None,
            "true_irr_pct": None,
            "guaranteed_irr_pct": None,
            "illustrated_irr_pct": annualized(surr),
            "principal_loss": None,
            "total_paid_rmb": total_paid,
            "status": "missing_guarantee",
        }
    eff_surrender = surr if guaranteed_floor is None else float(guaranteed_floor) + (surr - float(guaranteed_floor)) * real / 100

    irr_pct = annualized(eff_surrender)
    simple_illusion = (
        non_equity_v2._round_half_up(((eff_surrender / total_paid - 1.0) / hold_n) * 100.0, 3)
        if total_paid > 0 else None
    )
    early_note = (
        f"提示：第 {hold_n} 年处于 {pay_n} 年缴费期内提前退保，按实际已缴 {actual_pay_n} 期测算。"
        if early_surrender_during_pay else ""
    )
    return {
        "annual_premium_rmb": non_equity_v2._round_half_up(prem, 2),
        "pay_years": actual_pay_n,
        "hold_years": hold_n,
        "early_surrender_during_payment_period": early_surrender_during_pay,
        "early_surrender_note_zh": early_note,
        "total_paid_rmb": non_equity_v2._round_half_up(total_paid, 2),
        "guaranteed_floor_rmb": non_equity_v2._round_half_up(float(guaranteed_floor), 2) if guaranteed_floor is not None else None,
        "status": "ok" if irr_pct is not None else "irr_unavailable",
        "guaranteed_irr_pct": annualized(float(guaranteed_floor)) if guaranteed_floor is not None else None,
        "illustrated_irr_pct": annualized(surr),
        "illustrated_surrender_rmb": non_equity_v2._round_half_up(surr, 2),
        "realize_pct": non_equity_v2._round_half_up(real, 1),
        "effective_surrender_rmb": non_equity_v2._round_half_up(eff_surrender, 2),
        "net_profit_rmb": non_equity_v2._round_half_up(eff_surrender - total_paid, 2),
        "true_irr_pct": irr_pct,
        "simple_yield_illusion_pct": simple_illusion,
        "principal_loss": eff_surrender < total_paid,
    }


def compute_fx_deposit(
    *,
    fx_rate_pct: float = 4.20,
    rmb_rate_pct: float = 1.65,
    spread_pct: float = 0.40,
    years: float = 1.0,
    compound: bool = True,
) -> dict[str, Any]:
    """Compute foreign currency deposit vs RMB deposit breakeven FX depreciation threshold."""
    if (
        not _is_finite_number(fx_rate_pct)
        or float(fx_rate_pct) < 0.0
        or not _is_finite_number(rmb_rate_pct)
        or float(rmb_rate_pct) < 0.0
        or not _is_finite_number(spread_pct)
        or not 0.0 <= float(spread_pct) <= 100.0
        or not _is_finite_number(years)
        or float(years) <= 0.0
    ):
        return {
            "status": "invalid_input",
            "error_zh": "请填写合法的非负利率、0%–100% 购结汇点差与大于 0 的持有期限（年）。",
            "breakeven_cum_depreciation_pct": None,
            "breakeven_ann_depreciation_pct": None,
            "flat_fx_net_cagr_pct": None,
            "flat_fx_spread_vs_rmb_pct": None,
            "fx_terminal_per_10k_rmb": None,
            "rmb_terminal_per_10k_rmb": None,
            "fx_beats_rmb_at_flat": None,
        }
    yrs = max(0.25, float(years))
    r_fx = float(fx_rate_pct) / 100.0
    r_rmb = float(rmb_rate_pct) / 100.0
    spr = max(0.0, float(spread_pct)) / 100.0
    rmb_factor = (1.0 + r_rmb) ** yrs if compound else 1 + r_rmb * yrs
    fx_flat_factor = (1.0 - spr) * ((1.0 + r_fx) ** yrs if compound else 1 + r_fx * yrs)
    ratio = (rmb_factor / fx_flat_factor) if fx_flat_factor > 0 else math.inf
    be_cum = (1.0 - ratio) * 100.0 if math.isfinite(ratio) else -100.0
    be_ann = (1.0 - (ratio ** (1.0 / yrs))) * 100.0 if math.isfinite(ratio) and ratio > 0 else -100.0
    flat_cagr = ((fx_flat_factor ** (1.0 / yrs)) - 1.0) * 100.0 if fx_flat_factor > 0 else -100.0
    return {
        "status": "ok",
        "fx_rate_pct": non_equity_v2._round_half_up(fx_rate_pct, 3),
        "rmb_rate_pct": non_equity_v2._round_half_up(rmb_rate_pct, 3),
        "spread_pct": non_equity_v2._round_half_up(spread_pct, 3),
        "years": non_equity_v2._round_half_up(yrs, 2),
        "breakeven_cum_depreciation_pct": non_equity_v2._round_half_up(be_cum, 3),
        "breakeven_ann_depreciation_pct": non_equity_v2._round_half_up(be_ann, 3),
        "flat_fx_net_cagr_pct": non_equity_v2._round_half_up(flat_cagr, 3),
        "flat_fx_spread_vs_rmb_pct": non_equity_v2._round_half_up(flat_cagr - (rmb_factor ** (1 / yrs) - 1) * 100, 3),
        "fx_terminal_per_10k_rmb": non_equity_v2._round_half_up(10000.0 * fx_flat_factor, 2),
        "rmb_terminal_per_10k_rmb": non_equity_v2._round_half_up(10000.0 * rmb_factor, 2),
        "fx_beats_rmb_at_flat": fx_flat_factor > rmb_factor,
    }


# ---------------------------------------------------------------------------
# W3-B2 Upgrades: 5-Bucket Emergency Wallet, Mortgage Comparisons & Channel Actuaries
# ---------------------------------------------------------------------------

_WALLET_PROFILES: dict[str, dict[str, Any]] = {
    "conservative": {"label": "保守稳健", "liquid": 25, "stable": 50, "equity": 18, "multi": 7, "goldSlot": 5},
    "balanced": {"label": "均衡成长", "liquid": 20, "stable": 40, "equity": 30, "multi": 10, "goldSlot": 8},
    "aggressive": {"label": "积极进取", "liquid": 15, "stable": 28, "equity": 42, "multi": 15, "goldSlot": 10},
}


def allocate_largest_remainder(
    total_yuan: int,
    exact_targets: Sequence[tuple[str, float]],
) -> dict[str, int]:
    """Deterministic Hamilton / largest-remainder integer allocator guaranteeing exact 1-yuan conservation.

    Matches JS `GIRCalculators.allocateLargestRemainder` identically (tie-breaks by input order).
    """
    pool = int(total_yuan)
    if pool < 0:
        raise ValueError(f"total_yuan must be >= 0, got {total_yuan!r}")
    if not exact_targets:
        return {}
    keys = [str(k) for k, _ in exact_targets]
    raw = [max(0.0, float(v)) for _, v in exact_targets]
    if pool == 0:
        return {k: 0 for k in keys}
    sum_raw = sum(raw)
    if sum_raw <= 0.0:
        out = {k: 0 for k in keys}
        out[keys[0]] = pool
        return out
    scaled = [v * pool / sum_raw for v in raw] if abs(sum_raw - pool) > 1e-12 else list(raw)
    bases = [int(math.floor(x)) for x in scaled]
    rems = [round(x - b, 12) for x, b in zip(scaled, bases)]
    leftover = pool - sum(bases)
    order = sorted(range(len(keys)), key=lambda idx: (-rems[idx], idx))
    for idx in order[:max(0, leftover)]:
        bases[idx] += 1
    return {k: b for k, b in zip(keys, bases)}


def _to_basis_points(pct: float) -> int:
    if pct < 0.01:
        return 0
    s = f"{pct:.12g}"
    parts = s.split(".")
    whole = int(parts[0])
    frac = ((parts[1] if len(parts) > 1 else "") + "00")[:2]
    return whole * 100 + int(frac)


def _js_round_nonneg(val: float) -> int:
    """Match JavaScript Math.round for non-negative numbers (half-up, never banker's rounding)."""
    return int(math.floor(val + 0.5))


def compute_wallet_five_bucket(
    *,
    total_wan: float = 10.0,
    profile: str = "balanced",
    held_gold_rmb: float = 0.0,
    existing_risk_rmb: float = 0.0,
    pending_risk_rmb: float = 0.0,
    emergency_months: int = 0,
    monthly_expense_rmb: float = 0.0,
    w_cfg: dict[str, Any] | None = None,
    expired: bool = False,
) -> dict[str, Any]:
    """5-Bucket Personal Wallet allocator with emergency reserve carve-out & exact 1-yuan conservation.

    Exact 1-for-1 mirror of `scripts/web_assets/app.js` `computeWalletPlan` / `GIRCalculators.walletFiveBucketPlan`:
      - Sums existing risk holdings & pending orders ONCE (zero double-deduction).
      - Optional `emergency_months` (6–12m) × `monthly_expense_rmb` carve-out:
        if `total_cash < emergency_target`, strictly locks new equity, multi & gold additions to ¥0.
      - Uses deterministic largest-remainder rounding so `sum(all buckets) == total` to the single yuan.
    """
    cfg = dict(w_cfg or {})
    eff_expired = bool(expired or cfg.get("expired") is True or cfg.get("gold_expired") is True)
    if (
        not _is_finite_number(total_wan)
        or float(total_wan) < 0.1
        or float(total_wan) > 10000.0
        or round(float(total_wan) * 10000.0) / 10000.0 != float(total_wan)
    ):
        return {
            "error": "可投资总额单位为「万元」（1 万元 = 10,000 元），须在 0.1 至 10000 万元之间，最小单位为 1 元。"
        }

    total = int(round(float(total_wan) * 10000.0))
    if not _is_finite_number(held_gold_rmb) or float(held_gold_rmb) < 0.0 or float(held_gold_rmb) > total:
        return {"error": f"请填写已有黄金市值（单位：元，范围 0 至 ¥{total:,}；注意总额按万元、持仓按元填写）。金额待核，黄金新增为 0 元。"}
    if (
        not _is_finite_number(existing_risk_rmb)
        or float(existing_risk_rmb) < 0.0
        or not _is_finite_number(pending_risk_rmb)
        or float(pending_risk_rmb) < 0.0
    ):
        return {"error": "请核实股票、转债和挂单金额（单位：元）。所有已有持仓向上取整后不能超过总资产。"}
    if (
        not _is_finite_number(emergency_months)
        or float(emergency_months) < 0.0
        or not _is_finite_number(monthly_expense_rmb)
        or float(monthly_expense_rmb) < 0.0
    ):
        return {"error": "请填写有效的应急储备月数与月刚性支出金额（单位：元）。"}

    held_gold_amt = int(math.ceil(held_gold_rmb))
    # Combine existing risk holdings + pending risk orders ONCE (zero double-deduction!)
    risk_held_amt = int(math.ceil(existing_risk_rmb + pending_risk_rmb))
    if risk_held_amt + held_gold_amt > total:
        return {"error": "请核实股票、转债和挂单金额。所有已有持仓向上取整后不能超过总资产。"}

    total_cash = total - held_gold_amt - risk_held_amt
    clamped_em_months = (
        max(6, min(12, int(_js_round_nonneg(float(emergency_months)))))
        if (emergency_months > 0 and monthly_expense_rmb > 0.0)
        else 0
    )
    emergency_target = int(math.ceil(monthly_expense_rmb * clamped_em_months)) if clamped_em_months > 0 else 0
    emergency_locked = bool(emergency_target > 0 and total_cash < emergency_target)
    emergency_shortfall = max(0, emergency_target - total_cash) if emergency_locked else 0

    prof = _WALLET_PROFILES.get(str(profile or "balanced"), _WALLET_PROFILES["balanced"])
    codes = cfg.get("gold_codes") if isinstance(cfg.get("gold_codes"), list) else []
    tb = cfg.get("track_b_pct")
    right = (
        float(tb)
        if cfg.get("gold_new_buy_allowed") is True
        and isinstance(tb, (int, float))
        and not isinstance(tb, bool)
        and math.isfinite(tb)
        and 0.0 < tb <= 8.0
        else 0.0
    )
    left_raw = cfg.get("track_a_pct") if right else (cfg.get("gold_left_cap_pct") if cfg.get("gold_left_ok") is True else 0.0)
    left_cap = (
        float(left_raw)
        if codes
        and isinstance(left_raw, (int, float))
        and not isinstance(left_raw, bool)
        and math.isfinite(left_raw)
        and 0.0 < left_raw <= 7.0
        else 0.0
    )
    gold_allowed = (not eff_expired) and (right > 0.0)
    gold_left_ok = (not eff_expired) and (not gold_allowed) and (left_cap > 0.0)
    raw_eq_cap = cfg.get("eq_cap_pct")
    eq_cap = (
        max(0.0, min(100.0, float(raw_eq_cap)))
        if isinstance(raw_eq_cap, (int, float)) and not isinstance(raw_eq_cap, bool) and math.isfinite(raw_eq_cap)
        else 0.0
    )

    a_left = cfg.get("a_left_budget_pct")
    a_right = cfg.get("a_right_budget_pct")
    complete = all(
        isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and 0.0 <= x <= 100.0
        for x in (a_left, a_right)
    )
    eq_target = min(prof["equity"], eq_cap, float(a_left) + float(a_right)) if complete else 0.0
    multi_target = float(prof["multi"])
    if eq_cap < prof["equity"]:
        multi_target = (
            min(prof["multi"], 5)
            if eq_cap == 0.0
            else min(prof["multi"], max(5, _js_round_nonneg(prof["multi"] * (eq_cap / prof["equity"]))))
        )

    edition_bp = min(prof["goldSlot"] * 100, _to_basis_points(left_cap) + _to_basis_points(right))
    edition_gold_limit = (total * edition_bp) // 10000
    edition_gold_new = max(0, min(edition_gold_limit, total - risk_held_amt) - held_gold_amt)
    gold_bp = 0 if eff_expired else edition_bp
    gold_limit = (total * gold_bp) // 10000
    joint_cap = (total * _to_basis_points(eq_cap)) // 10000

    if emergency_locked:
        gold_new_amt = 0
        gold_amt = held_gold_amt
        eq_amt = 0
        multi_amt = 0
        liq_amt = total_cash
        stab_amt = 0
    else:
        deployable_cash = total_cash - emergency_target
        gold_new_amt = max(0, min(gold_limit - held_gold_amt, deployable_cash))
        gold_amt = held_gold_amt + gold_new_amt
        scale = (total - gold_amt) / (total - gold_limit)
        from_eq = min(eq_target, gold_bp // 200) if gold_allowed else 0.0
        deployable_after_gold = deployable_cash - gold_new_amt
        room = max(0, min(joint_cap - risk_held_amt, deployable_after_gold))
        eq_bp = max(0, _to_basis_points(eq_target) - _to_basis_points(from_eq))
        eq_amt = min(room, max(0, int(math.floor(total * eq_bp / 10000.0 * scale)) - risk_held_amt))
        multi_amt = min(room - eq_amt, _js_round_nonneg(total * multi_target / 100.0 * scale))
        free = total - risk_held_amt - eq_amt - multi_amt - gold_amt
        liq_exact = min(float(free), max(float(emergency_target), total * prof["liquid"] / 100.0 * scale))
        stab_exact = max(0.0, float(free) - liq_exact)
        split = allocate_largest_remainder(free, [("stab", stab_exact), ("liq", liq_exact)])
        liq_amt = split["liq"]
        stab_amt = split["stab"]

    pct = lambda amt: round(amt * 100.0 / total, 2)
    single_stock_cap = min((total * 8) // 100, eq_amt // 4)
    sample_rate_pct = 1.8
    deposit_cd_5y_total = int(math.ceil(stab_amt * (100.0 + sample_rate_pct * 5.0) / 100.0))
    needs_bank_split = (deposit_cd_5y_total > 500000) or (stab_amt > 450000)

    return {
        "total": total,
        "profile": str(profile or "balanced"),
        "totalCash": total_cash,
        "emergencyMonths": clamped_em_months,
        "emergencyTarget": emergency_target,
        "emergencyLocked": emergency_locked,
        "emergencyShortfallAmt": emergency_shortfall,
        "goldAllowed": gold_allowed,
        "goldLeftOk": gold_left_ok,
        "expired": eff_expired,
        "goldStatusZh": (
            "快照已过期 · 黄金新增统一锁 0 元"
            if eff_expired
            else (
                "黄金右侧开放"
                if gold_allowed
                else (f"黄金左侧 Track A 单轨（≤{left_cap:.2f}%）" if gold_left_ok else "黄金红灯全锁 · 新增 0 元")
            )
        ),
        "unitNoticeZh": "单位提示：可投资总额按「万元」填写（1 万元 = 10,000 元），持仓与支出按「元」填写，防差 10,000 倍。",
        "editionGoldNew": edition_gold_new,
        "goldCapPct": gold_bp / 100.0,
        "goldLimit": gold_limit,
        "heldGoldAmt": held_gold_amt,
        "goldNewAmt": gold_new_amt,
        "goldAmt": gold_amt,
        "riskHeldAmt": risk_held_amt,
        "jointCap": joint_cap,
        "liqAmt": liq_amt,
        "stabAmt": stab_amt,
        "eqAmt": eq_amt,
        "multiAmt": multi_amt,
        "liqPct": pct(liq_amt),
        "stabPct": pct(stab_amt),
        "eqPct": pct(eq_amt),
        "multiPct": pct(multi_amt),
        "goldPct": pct(gold_amt),
        "singleStockCap": single_stock_cap,
        "depositCdAmt": stab_amt,
        "depositCd5yTotal": deposit_cd_5y_total,
        "needsBankSplit": needs_bank_split,
        "conservedSum": liq_amt + stab_amt + eq_amt + multi_amt + risk_held_amt + gold_amt,
    }


def _simulate_amortization(
    *,
    principal: float,
    monthly_rate: float,
    months: int,
    method: str,
    discount_monthly: float,
    fixed_payment: float | None = None,
    fixed_principal_pmt: float | None = None,
) -> dict[str, Any]:
    """Exact month-by-month amortization simulator for equal_installment & equal_principal."""
    if principal <= 1e-9 or months <= 0:
        return {
            "months": 0,
            "first_payment_rmb": 0.0,
            "last_payment_rmb": 0.0,
            "monthly_decrease_rmb": 0.0,
            "total_interest_rmb": 0.0,
            "total_payment_rmb": 0.0,
            "payment_pv_rmb": 0.0,
        }
    bal = float(principal)
    total_int = 0.0
    total_pmt = 0.0
    pv = 0.0
    first_pmt = 0.0
    last_pmt = 0.0
    actual_m = 0

    if method == "equal_installment":
        pmt_sched = (
            float(fixed_payment)
            if fixed_payment is not None
            else (
                bal * monthly_rate / (1.0 - (1.0 + monthly_rate) ** (-months))
                if monthly_rate > 0.0
                else bal / months
            )
        )
        for m in range(1, months + 1):
            if bal <= 1e-9:
                break
            interest = bal * monthly_rate
            if fixed_payment is None and m == months:
                prin_paid = bal
            else:
                prin_paid = min(bal, max(0.0, pmt_sched - interest))
            actual_pmt = prin_paid + interest
            bal = max(0.0, bal - prin_paid)
            total_int += interest
            total_pmt += actual_pmt
            pv += actual_pmt / (discount_monthly ** m)
            if m == 1:
                first_pmt = actual_pmt
            last_pmt = actual_pmt
            actual_m = m
            if bal <= 1e-9:
                break
        monthly_dec = 0.0
    elif method == "equal_principal":
        prin_sched = float(fixed_principal_pmt) if fixed_principal_pmt is not None else (bal / months)
        for m in range(1, months + 1):
            if bal <= 1e-9:
                break
            interest = bal * monthly_rate
            prin_paid = bal if (fixed_principal_pmt is None and m == months) else min(bal, prin_sched)
            actual_pmt = prin_paid + interest
            bal = max(0.0, bal - prin_paid)
            total_int += interest
            total_pmt += actual_pmt
            pv += actual_pmt / (discount_monthly ** m)
            if m == 1:
                first_pmt = actual_pmt
            last_pmt = actual_pmt
            actual_m = m
            if bal <= 1e-9:
                break
        monthly_dec = prin_sched * monthly_rate
    else:
        raise ValueError(f"Unsupported repayment_method {method!r}; expected 'equal_installment' or 'equal_principal'")

    return {
        "months": actual_m,
        "first_payment_rmb": non_equity_v2._round_half_up(first_pmt, 2),
        "last_payment_rmb": non_equity_v2._round_half_up(last_pmt, 2),
        "monthly_decrease_rmb": non_equity_v2._round_half_up(monthly_dec, 2),
        "total_interest_rmb": non_equity_v2._round_half_up(total_int, 2),
        "total_payment_rmb": non_equity_v2._round_half_up(total_pmt, 2),
        "payment_pv_rmb": non_equity_v2._round_half_up(pv, 2),
    }


def compute_mortgage_comparison(
    *,
    mortgage_rate_pct: float = 3.05,
    remaining_principal_rmb: float = 800000.0,
    remaining_months: int = 240,
    partial_prepayment_rmb: float = 200000.0,
    candidate_after_tax_yield_pct: float = 1.70,
    repayment_method: str = "equal_installment",
    penalty_pct: float = 0.0,
) -> dict[str, Any]:
    """Compare Equal-Installment vs Equal-Principal AND Shorten-Term vs Reduce-Payment (`缩期 vs 减供`)."""
    rate_pct = float(mortgage_rate_pct)
    principal = float(remaining_principal_rmb)
    months = int(remaining_months)
    prepay = float(partial_prepayment_rmb)
    alt_yield = float(candidate_after_tax_yield_pct)
    pen_pct = float(penalty_pct)
    if (
        not math.isfinite(rate_pct) or not 0.0 <= rate_pct <= 100.0
        or not math.isfinite(principal) or principal <= 0.0
        or months < 1 or months > 600
        or not math.isfinite(prepay) or prepay < 0.0 or prepay >= principal
        or not math.isfinite(alt_yield) or not 0.0 <= alt_yield <= 100.0
        or not math.isfinite(pen_pct) or not 0.0 <= pen_pct <= 100.0
    ):
        raise ValueError("Invalid mortgage comparison parameters")

    r_m = rate_pct / 1200.0
    disc_m = (1.0 + alt_yield / 100.0) ** (1.0 / 12.0)
    penalty_rmb = prepay * pen_pct / 100.0
    new_principal = principal - prepay

    orig_eq_inst = _simulate_amortization(
        principal=principal, monthly_rate=r_m, months=months, method="equal_installment", discount_monthly=disc_m
    )
    orig_eq_prin = _simulate_amortization(
        principal=principal, monthly_rate=r_m, months=months, method="equal_principal", discount_monthly=disc_m
    )
    orig = orig_eq_inst if repayment_method == "equal_installment" else orig_eq_prin
    if repayment_method not in ("equal_installment", "equal_principal"):
        raise ValueError(f"Unsupported repayment_method {repayment_method!r}")

    # Mode 1: Reduce payment (`减供`, keep term = months)
    reduce_sim = _simulate_amortization(
        principal=new_principal, monthly_rate=r_m, months=months, method=repayment_method, discount_monthly=disc_m
    )
    reduce_int_saved = non_equity_v2._round_half_up(orig["total_interest_rmb"] - reduce_sim["total_interest_rmb"], 2)
    reduce_pv_saved = non_equity_v2._round_half_up(
        orig["payment_pv_rmb"] - reduce_sim["payment_pv_rmb"] - prepay - penalty_rmb, 2
    )

    # Mode 2: Shorten term (`缩期`, keep original monthly payment or monthly principal)
    if repayment_method == "equal_installment":
        orig_pmt = (
            principal * r_m / (1.0 - (1.0 + r_m) ** (-months)) if r_m > 0.0 else principal / months
        )
        shorten_sim = _simulate_amortization(
            principal=new_principal,
            monthly_rate=r_m,
            months=months,
            method="equal_installment",
            discount_monthly=disc_m,
            fixed_payment=orig_pmt,
        )
    else:
        orig_prin_pmt = principal / months
        shorten_sim = _simulate_amortization(
            principal=new_principal,
            monthly_rate=r_m,
            months=months,
            method="equal_principal",
            discount_monthly=disc_m,
            fixed_principal_pmt=orig_prin_pmt,
        )

    shorten_int_saved = non_equity_v2._round_half_up(orig["total_interest_rmb"] - shorten_sim["total_interest_rmb"], 2)
    shorten_pv_saved = non_equity_v2._round_half_up(
        orig["payment_pv_rmb"] - shorten_sim["payment_pv_rmb"] - prepay - penalty_rmb, 2
    )
    months_saved = months - shorten_sim["months"]
    extra_int_saved = non_equity_v2._round_half_up(shorten_int_saved - reduce_int_saved, 2)

    better_nom = (
        "shorten_term"
        if shorten_int_saved > reduce_int_saved + 1e-6
        else ("reduce_payment" if reduce_int_saved > shorten_int_saved + 1e-6 else "tie")
    )
    better_pv = (
        "shorten_term"
        if shorten_pv_saved > reduce_pv_saved + 1e-6
        else ("reduce_payment" if reduce_pv_saved > shorten_pv_saved + 1e-6 else "tie")
    )

    return {
        "repayment_method": repayment_method,
        "mortgage_rate_pct": non_equity_v2._round_half_up(rate_pct, 3),
        "remaining_principal_rmb": non_equity_v2._round_half_up(principal, 2),
        "partial_prepayment_rmb": non_equity_v2._round_half_up(prepay, 2),
        "penalty_rmb": non_equity_v2._round_half_up(penalty_rmb, 2),
        "original": orig,
        "equal_installment_baseline": orig_eq_inst,
        "equal_principal_baseline": orig_eq_prin,
        "equal_principal_interest_saving_vs_installment_rmb": non_equity_v2._round_half_up(
            orig_eq_inst["total_interest_rmb"] - orig_eq_prin["total_interest_rmb"], 2
        ),
        "reduce_payment": {
            **reduce_sim,
            "interest_saved_rmb": reduce_int_saved,
            "pv_saving_rmb": reduce_pv_saved,
            "monthly_payment_drop_rmb": non_equity_v2._round_half_up(
                orig["first_payment_rmb"] - reduce_sim["first_payment_rmb"], 2
            ),
        },
        "shorten_term": {
            **shorten_sim,
            "months_saved": months_saved,
            "interest_saved_rmb": shorten_int_saved,
            "pv_saving_rmb": shorten_pv_saved,
        },
        "extra_interest_saved_by_shorten_rmb": extra_int_saved,
        "better_nominal_interest_mode": better_nom,
        "better_pv_mode": better_pv,
    }


def optimal_mortgage_tail_principal(
    *,
    mortgage_rate_pct: float = 3.05,
    remaining_principal_rmb: float = 800000.0,
    remaining_months: int = 240,
    candidate_after_tax_yield_pct: float = 1.70,
    claim_first_mortgage_deduction: bool = True,
    marginal_tax_pct: float = 20.0,
    deductible_months: int = 120,
    deduction_share_pct: int = 100,
    annual_taxable_income_rmb: float | None = None,
    repayment_method: str = "equal_installment",
    penalty_pct: float = 0.0,
    min_tail_principal_rmb: float = 10000.0,
) -> dict[str, Any]:
    """Dynamic PV-exact solver for optimal remaining mortgage tail principal under first-home IIT deduction."""
    rate_pct = float(mortgage_rate_pct)
    principal = float(remaining_principal_rmb)
    months = int(remaining_months)
    alt_yield = float(candidate_after_tax_yield_pct)
    pen_pct = float(penalty_pct)
    min_tail = max(0.0, float(min_tail_principal_rmb))
    if (
        not math.isfinite(rate_pct) or not 0.0 <= rate_pct <= 100.0
        or not math.isfinite(principal) or principal <= 0.0
        or months < 1 or months > 600
        or not math.isfinite(alt_yield) or not 0.0 <= alt_yield <= 100.0
        or not math.isfinite(pen_pct) or not 0.0 <= pen_pct <= 100.0
        or deduction_share_pct not in (50, 100)
        or not 0.0 <= marginal_tax_pct <= 45.0
        or repayment_method not in ("equal_installment", "equal_principal")
    ):
        raise ValueError("Invalid optimal mortgage tail parameters")

    r_m = rate_pct / 1200.0
    disc_m = (1.0 + alt_yield / 100.0) ** (1.0 / 12.0)
    ten_k_sim = _simulate_amortization(
        principal=10000.0, monthly_rate=r_m, months=months, method=repayment_method, discount_monthly=disc_m
    )
    # Exact unrounded unit PV for precision
    unit_pv = 0.0
    if repayment_method == "equal_installment":
        pmt_1 = r_m / (1.0 - (1.0 + r_m) ** (-months)) if r_m > 0.0 else 1.0 / months
        unit_pv = sum(pmt_1 / (disc_m ** m) for m in range(1, months + 1))
    else:
        p_1 = 1.0 / months
        unit_pv = sum((p_1 + (1.0 - (m - 1) / months) * r_m) / (disc_m ** m) for m in range(1, months + 1))

    benefit_per_yuan = unit_pv - 1.0 - pen_pct / 100.0
    monthly_ded = (
        non_equity_v2.FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB * (deduction_share_pct / 100.0)
        if claim_first_mortgage_deduction
        else 0.0
    )
    eff_ded_months = min(max(0, int(deductible_months)), min(months, 240)) if monthly_ded > 0.0 else 0

    def _tax_save(n_mo: int) -> float:
        ded = monthly_ded * n_mo
        if annual_taxable_income_rmb is None:
            return ded * marginal_tax_pct / 100.0
        return non_equity_v2.comprehensive_tax(annual_taxable_income_rmb) - non_equity_v2.comprehensive_tax(
            max(0.0, annual_taxable_income_rmb - ded)
        )

    annual_tax_save = _tax_save(min(12, eff_ded_months))
    tax_pv = sum(
        _tax_save(min(12, eff_ded_months - i)) / (disc_m ** min(i + 12, months))
        for i in range(0, eff_ded_months, 12)
    )
    static_zero_cost_tail = (annual_tax_save * 100.0 / rate_pct) if rate_pct > 0.0 else 0.0

    if benefit_per_yuan <= 1e-12:
        strategy = "keep_full_loan"
        opt_tail = principal
        pv_breakeven_tail = None
    elif tax_pv <= 0.0:
        strategy = "full_payoff"
        opt_tail = 0.0
        pv_breakeven_tail = 0.0
    else:
        pv_breakeven_tail = tax_pv / benefit_per_yuan
        eff_min_tail = min(principal, min_tail)
        if eff_min_tail * benefit_per_yuan < tax_pv:
            strategy = "keep_min_tail_for_deduction"
            opt_tail = eff_min_tail
        else:
            strategy = "full_payoff"
            opt_tail = 0.0

    rec_prepay = max(0.0, principal - opt_tail)
    full_payoff_pv = principal * benefit_per_yuan - tax_pv
    opt_pv_vs_no_prepay = (
        0.0
        if strategy == "keep_full_loan"
        else (full_payoff_pv if strategy == "full_payoff" else rec_prepay * benefit_per_yuan)
    )
    net_pv_vs_full = opt_pv_vs_no_prepay - full_payoff_pv

    note_map = {
        "keep_full_loan": "参照税后收益率高于或等于房贷实际成本，建议保留全部贷款、不提前还款。",
        "keep_min_tail_for_deduction": (
            f"保留银行允许的最小尾款 ¥{opt_tail:,.0f}（并提前偿还 ¥{rec_prepay:,.0f}）可锁住约 "
            f"¥{tax_pv:,.0f} 个税抵扣现值，较全部结清多省现值 ¥{net_pv_vs_full:,.0f}。"
        ),
        "full_payoff": "房贷利差显著高于剩余个税抵扣现值（或无首套扣除资格），建议直接全部结清。",
    }
    return {
        "repayment_method": repayment_method,
        "strategy": strategy,
        "optimal_tail_principal_rmb": non_equity_v2._round_half_up(opt_tail, 2),
        "recommended_prepayment_rmb": non_equity_v2._round_half_up(rec_prepay, 2),
        "pv_breakeven_tail_principal_rmb": (
            non_equity_v2._round_half_up(pv_breakeven_tail, 2) if pv_breakeven_tail is not None else None
        ),
        "static_zero_cost_tail_rmb": non_equity_v2._round_half_up(static_zero_cost_tail, 2),
        "preserved_tax_pv_rmb": non_equity_v2._round_half_up(tax_pv, 2),
        "net_pv_vs_full_payoff_rmb": non_equity_v2._round_half_up(net_pv_vs_full, 2),
        "net_pv_vs_no_prepay_rmb": non_equity_v2._round_half_up(opt_pv_vs_no_prepay, 2),
        "unit_debt_pv": non_equity_v2._round_half_up(unit_pv, 6),
        "first_payment_per_10k_rmb": ten_k_sim["first_payment_rmb"],
        "note_zh": note_map[strategy],
    }


# ---------------------------------------------------------------------------
# Channel Actuarial Upgrades (Reverse Repo, FX Dual-Track, CSRC T/A/C, Insurance 4-Scen/Annuity, Pension 6 Triggers)
# ---------------------------------------------------------------------------

REVERSE_REPO_STATUTORY_COMMISSION_PCT: dict[int, float] = {
    1: 0.001,
    2: 0.002,
    3: 0.003,
    4: 0.004,
    7: 0.005,
    14: 0.010,
    28: 0.020,
}


def reverse_repo_holiday_arbitrage(
    *,
    principal_rmb: float = 100000.0,
    tenors: Sequence[dict[str, Any]] | None = None,
    holiday_days: int = 3,
    mmf_yield_pct: float = 1.50,
    commission_discount: float = 1.0,
) -> dict[str, Any]:
    """Multi-tenor GC001/R-001 reverse-repo holiday arbitrage calculator (actual occupied days)."""
    principal = float(principal_rmb)
    if not math.isfinite(principal) or principal <= 0.0:
        raise ValueError("principal_rmb must be positive finite")
    if not math.isfinite(commission_discount) or not 0.0 <= commission_discount <= 1.0:
        raise ValueError("commission_discount must be in [0, 1]")
    if not math.isfinite(mmf_yield_pct) or mmf_yield_pct < 0.0:
        raise ValueError("mmf_yield_pct must be non-negative finite")
    h_days = max(0, int(holiday_days))

    if tenors is None:
        tenors = (
            {"code": "GC001", "tenor_days": 1, "rate_pct": 3.50, "actual_occupied_days": 1 + h_days},
            {"code": "GC002", "tenor_days": 2, "rate_pct": 3.20, "actual_occupied_days": 2 + h_days},
            {"code": "GC003", "tenor_days": 3, "rate_pct": 2.90, "actual_occupied_days": 3 + h_days},
            {"code": "GC007", "tenor_days": 7, "rate_pct": 2.50, "actual_occupied_days": max(7, 1 + h_days)},
        )

    rows: list[dict[str, Any]] = []
    for item in tenors:
        t_days = int(item["tenor_days"])
        r_pct = float(item["rate_pct"])
        occ_days = int(item.get("actual_occupied_days", t_days))
        if t_days < 1 or occ_days < 1 or not math.isfinite(r_pct) or r_pct < 0.0:
            raise ValueError(f"Invalid reverse repo tenor specification: {item!r}")
        base_comm = float(
            item.get(
                "commission_rate_pct",
                REVERSE_REPO_STATUTORY_COMMISSION_PCT.get(t_days, 0.005),
            )
        )
        eff_comm_pct = base_comm * float(commission_discount)
        gross_int = principal * (r_pct / 100.0) * (occ_days / 365.0)
        comm_rmb = principal * (eff_comm_pct / 100.0)
        net_int = gross_int - comm_rmb
        eff_ann_pct = (net_int / principal) * (365.0 / occ_days) * 100.0
        mmf_equiv = principal * (mmf_yield_pct / 100.0) * (occ_days / 365.0)
        spread_vs_mmf = net_int - mmf_equiv
        rows.append(
            {
                "code": str(item.get("code") or f"GC{t_days:03d}"),
                "tenor_days": t_days,
                "actual_occupied_days": occ_days,
                "rate_pct": non_equity_v2._round_half_up(r_pct, 3),
                "commission_rate_pct": non_equity_v2._round_half_up(eff_comm_pct, 5),
                "gross_interest_rmb": non_equity_v2._round_half_up(gross_int, 2),
                "commission_rmb": non_equity_v2._round_half_up(comm_rmb, 2),
                "net_interest_rmb": non_equity_v2._round_half_up(net_int, 2),
                "effective_annualized_yield_pct": non_equity_v2._round_half_up(eff_ann_pct, 3),
                "mmf_benchmark_interest_rmb": non_equity_v2._round_half_up(mmf_equiv, 2),
                "net_spread_vs_mmf_rmb": non_equity_v2._round_half_up(spread_vs_mmf, 2),
                "beats_mmf": net_int > mmf_equiv,
            }
        )

    best_by_yield = max(rows, key=lambda x: (x["effective_annualized_yield_pct"], x["net_interest_rmb"]))
    best_by_net = max(rows, key=lambda x: (x["net_interest_rmb"], x["effective_annualized_yield_pct"]))
    return {
        "principal_rmb": non_equity_v2._round_half_up(principal, 2),
        "holiday_days": h_days,
        "mmf_yield_pct": non_equity_v2._round_half_up(mmf_yield_pct, 3),
        "best_by_yield_code": best_by_yield["code"],
        "best_by_net_interest_code": best_by_net["code"],
        "rows": rows,
        "t_minus_2_window_note_zh": (
            "节前逆回购须在放假前倒数第 2 个交易日（T-2）15:30 前下单，方可覆盖整个假期实际占款天数；"
            "若拖至 T-1 下单，资金于节后首日交收，将错过全部假期计息天数。"
        ),
    }


def fx_dual_track_pnl(
    *,
    principal_rmb: float = 100000.0,
    fx_rate_pct: float = 4.20,
    rmb_rate_pct: float = 1.65,
    entry_spread_pct: float = 0.20,
    exit_spread_pct: float = 0.20,
    years: float = 1.0,
    fx_change_pct: float = 0.0,
    compound: bool = False,
    spot_usd_cny: float | None = 7.20,
) -> dict[str, Any]:
    """Dual-track FX deposit PnL: Track 1 (Existing FX balance, no entry spread) vs Track 2 (New RMB conversion)."""
    principal = float(principal_rmb)
    yrs = float(years)
    r_fx = float(fx_rate_pct) / 100.0
    r_rmb = float(rmb_rate_pct) / 100.0
    s_in = float(entry_spread_pct) / 100.0
    s_out = float(exit_spread_pct) / 100.0
    fx_chg = float(fx_change_pct) / 100.0
    if (
        not math.isfinite(principal) or principal <= 0.0
        or not math.isfinite(yrs) or yrs <= 0.0
        or not math.isfinite(r_fx) or r_fx <= -1.0
        or not math.isfinite(r_rmb) or r_rmb <= -1.0
        or not math.isfinite(s_in) or not 0.0 <= s_in < 1.0
        or not math.isfinite(s_out) or not 0.0 <= s_out < 1.0
        or not math.isfinite(fx_chg) or fx_chg <= -1.0
    ):
        raise ValueError("Invalid fx_dual_track_pnl parameters")

    rmb_mult = ((1.0 + r_rmb) ** yrs) if compound else (1.0 + r_rmb * yrs)
    fx_mult = ((1.0 + r_fx) ** yrs) if compound else (1.0 + r_fx * yrs)
    rmb_terminal = principal * rmb_mult

    def _eval_track(apply_entry_spread: bool) -> dict[str, Any]:
        in_factor = (1.0 - s_in) if apply_entry_spread else 1.0
        out_factor = 1.0 - s_out
        # Flat FX terminal (fx_chg = 0)
        flat_mult = in_factor * fx_mult * out_factor
        actual_mult = flat_mult * (1.0 + fx_chg)
        terminal_rmb = principal * actual_mult
        pnl_rmb = terminal_rmb - principal
        vs_rmb = terminal_rmb - rmb_terminal
        # Breakeven FX depreciation threshold relative to RMB deposit (positive = max tolerable FX drop)
        ratio = rmb_mult / flat_mult if flat_mult > 0.0 else math.inf
        be_cum_dep = (1.0 - ratio) * 100.0 if math.isfinite(ratio) else -100.0
        net_cagr = ((actual_mult ** (1.0 / yrs)) - 1.0) * 100.0 if actual_mult > 0.0 else -100.0
        return {
            "effective_spread_pct": non_equity_v2._round_half_up((1.0 - in_factor * out_factor) * 100.0, 4),
            "terminal_rmb": non_equity_v2._round_half_up(terminal_rmb, 2),
            "net_pnl_rmb": non_equity_v2._round_half_up(pnl_rmb, 2),
            "spread_vs_rmb_deposit_rmb": non_equity_v2._round_half_up(vs_rmb, 2),
            "net_cagr_pct": non_equity_v2._round_half_up(net_cagr, 3),
            "breakeven_cum_depreciation_pct": non_equity_v2._round_half_up(be_cum_dep, 3),
            "beats_rmb_deposit": terminal_rmb > rmb_terminal,
        }

    existing_track = _eval_track(apply_entry_spread=False)
    new_conv_track = _eval_track(apply_entry_spread=True)
    usd_equiv = (principal / spot_usd_cny) if (spot_usd_cny and spot_usd_cny > 0) else None
    exceeds_safe_quota = bool(usd_equiv > SAFE_ANNUAL_FACILITATION_QUOTA_USD) if usd_equiv is not None else None

    return {
        "principal_rmb": non_equity_v2._round_half_up(principal, 2),
        "years": non_equity_v2._round_half_up(yrs, 3),
        "fx_change_pct": non_equity_v2._round_half_up(fx_change_pct, 3),
        "rmb_deposit_terminal_rmb": non_equity_v2._round_half_up(rmb_terminal, 2),
        "existing_fx_track": existing_track,
        "new_conversion_track": new_conv_track,
        "new_conversion_entry_drag_rmb": non_equity_v2._round_half_up(
            existing_track["terminal_rmb"] - new_conv_track["terminal_rmb"], 2
        ),
        "safe_annual_quota_usd": SAFE_ANNUAL_FACILITATION_QUOTA_USD,
        "usd_equivalent": non_equity_v2._round_half_up(usd_equiv, 2) if usd_equiv is not None else None,
        "exceeds_safe_annual_quota": exceeds_safe_quota,
        "safe_quota_notice_zh": SAFE_FACILITATION_QUOTA_NOTICE_ZH,
    }


def csrc_2026_share_class_compare(
    *,
    fund_type: str = "equity",
    hold_days: int = 365,
    amount_rmb: float = 100000.0,
    a_front_fee_pct: float | None = None,
    c_service_fee_pa_pct: float | None = None,
    t_advisory_fee_pa_pct: float = 0.0,
    redemp_fee_override_pct: float | None = None,
    cap_c_service_at_1yr: bool = True,
) -> dict[str, Any]:
    """CSRC 2026 tiered redemption fee + T-share (direct/advisory zero-sales-fee) vs A/C share comparison."""
    ftype = str(fund_type or "equity").strip().lower()
    if ftype not in _EXTENDED_CSRC_2026_CAPS:
        raise ValueError(f"Unsupported fund_type {fund_type!r}")
    days = int(hold_days)
    amt = float(amount_rmb)
    if days < 1 or not math.isfinite(amt) or amt <= 0.0:
        raise ValueError("Invalid hold_days or amount_rmb")
    if not math.isfinite(t_advisory_fee_pa_pct) or t_advisory_fee_pa_pct < 0.0:
        raise ValueError("t_advisory_fee_pa_pct must be non-negative finite")

    caps = _EXTENDED_CSRC_2026_CAPS[ftype]
    a_front = float(caps["a_front_cap_pct"]) if a_front_fee_pct is None else float(a_front_fee_pct)
    c_serv = float(caps["c_service_cap_pa_pct"]) if c_service_fee_pa_pct is None else float(c_service_fee_pa_pct)
    statutory_floor = 0.0 if ftype in ("money_market", "mmf") else non_equity_v2.redemption_floor_pct(ftype, days)
    if statutory_floor is None and redemp_fee_override_pct is None:
        eff_redemp = 0.0
        redemp_pending = True
    else:
        eff_redemp = max(statutory_floor or 0.0, float(redemp_fee_override_pct or 0.0))
        redemp_pending = False

    if ftype in ("money_market", "mmf"):
        tier_label = "货币基金（通常免赎回费，销售服务费法定上限 0.15%/年）"
    elif days < 7:
        tier_label = "<7天（法定惩罚性赎回费下限 1.50%，全额计入基金财产）"
    elif days < 30:
        tier_label = "7–29天（普通权益/混合赎回费下限 1.00%，指数/债基另核合同）"
    elif days < 180:
        tier_label = "30–179天（普通权益/混合赎回费下限 0.50%，指数/债基另核合同）"
    else:
        tier_label = "≥180天（法定普通份额下限 0.00%）"

    c_days = days if ftype in ("money_market", "mmf") else (min(days, 365) if cap_c_service_at_1yr else days)
    a_total_pct = a_front + eff_redemp
    c_total_pct = c_serv * (c_days / 365.0) + eff_redemp
    t_total_pct = float(t_advisory_fee_pa_pct) * (days / 365.0) + eff_redemp

    a_rmb = non_equity_v2._round_half_up(amt * a_total_pct / 100.0, 2)
    c_rmb = non_equity_v2._round_half_up(amt * c_total_pct / 100.0, 2)
    t_rmb = non_equity_v2._round_half_up(amt * t_total_pct / 100.0, 2)

    fee_map = {"A": a_rmb, "C": c_rmb, "T": t_rmb}
    min_fee = min(fee_map.values())
    if redemp_pending:
        winners: list[str] = []
        cheapest: str | None = None
        max_saving: float | None = None
    else:
        winners = [k for k, v in fee_map.items() if v == min_fee]
        cheapest = winners[0] if len(winners) == 1 else "tie"
        max_saving = non_equity_v2._round_half_up(max(fee_map.values()) - min_fee, 2)

    return {
        "fund_type": ftype,
        "hold_days": days,
        "amount_rmb": non_equity_v2._round_half_up(amt, 2),
        "redemption_tier_label_zh": tier_label,
        "statutory_redemption_floor_pct": statutory_floor,
        "effective_redemption_fee_pct": non_equity_v2._round_half_up(eff_redemp, 4),
        "redemption_pending": redemp_pending,
        "a_share": {
            "front_fee_pct": non_equity_v2._round_half_up(a_front, 4),
            "total_fee_pct": non_equity_v2._round_half_up(a_total_pct, 4),
            "total_fee_rmb": a_rmb,
        },
        "c_share": {
            "service_fee_pa_pct": non_equity_v2._round_half_up(c_serv, 4),
            "capped_at_1yr": cap_c_service_at_1yr,
            "total_fee_pct": non_equity_v2._round_half_up(c_total_pct, 4),
            "total_fee_rmb": c_rmb,
        },
        "t_share": {
            "advisory_fee_pa_pct": non_equity_v2._round_half_up(t_advisory_fee_pa_pct, 4),
            "total_fee_pct": non_equity_v2._round_half_up(t_total_pct, 4),
            "total_fee_rmb": t_rmb,
        },
        "cheapest_share": cheapest,
        "cheapest_shares_tied": winners,
        "max_saving_rmb": max_saving,
    }


def solve_irr_newton_bisection(cashflows: Sequence[float], *, tol: float = 1e-9) -> float | None:
    """Safeguarded Bisection + Newton-Raphson pure-stdlib IRR solver (exact parity with JS `solveIrr`)."""
    if len(cashflows) < 2:
        return None
    cfs = [float(c) for c in cashflows]
    if any(not math.isfinite(c) for c in cfs):
        return None
    if not (any(c < 0.0 for c in cfs) and any(c > 0.0 for c in cfs)):
        return None

    def _npv_and_deriv(r: float) -> tuple[float, float]:
        val = 0.0
        deriv = 0.0
        base = 1.0 + r
        for t, cf in enumerate(cfs):
            if cf == 0.0:
                continue
            try:
                denom = base ** t
                val += cf / denom
            except (ZeroDivisionError, OverflowError):
                return math.nan, math.nan
            if t > 0:
                try:
                    deriv -= (t * cf) / (denom * base)
                except (ZeroDivisionError, OverflowError):
                    deriv = math.nan
        return val, deriv

    lo, hi = -0.95, 5.0
    f_lo, _ = _npv_and_deriv(lo)
    f_hi, _ = _npv_and_deriv(hi)
    if not math.isfinite(f_lo) or not math.isfinite(f_hi):
        return None
    if abs(f_lo) < tol:
        return lo
    if abs(f_hi) < tol:
        return hi
    if f_lo * f_hi > 0.0:
        return None

    x = 0.5 * (lo + hi)
    for step in range(120):
        val, deriv = _npv_and_deriv(x)
        if not math.isfinite(val):
            return None
        if abs(val) < tol or (hi - lo) < tol:
            return x
        if f_lo * val <= 0.0:
            hi = x
        else:
            lo = x
            f_lo = val
        mid = 0.5 * (lo + hi)
        next_x = mid
        if step >= 8 and math.isfinite(deriv) and abs(deriv) > 1e-12:
            cand = x - val / deriv
            if math.isfinite(cand) and lo < cand < hi:
                next_x = cand
        x = next_x
    return 0.5 * (lo + hi)


NFRA_374_DIVIDEND_SCENARIOS: tuple[tuple[float, str], ...] = (
    (0.0, "0% 极端压力（纯保证利益底线）"),
    (50.0, "50% 严峻下行（分红折半）"),
    (70.0, "70% 审慎基准（低利率常态压测）"),
    (100.0, "100% 计划书演示（上限参考，非保证）"),
)


def insurance_dividend_stress_4scenarios(
    *,
    annual_premium_rmb: float = 50000.0,
    pay_years: int = 5,
    hold_years: int = 20,
    surrender_value_rmb: float = 360000.0,
    guaranteed_surrender_rmb: float = 280000.0,
) -> dict[str, Any]:
    """NFRA-374 4-scenario savings insurance dividend realization stress test (0% / 50% / 70% / 100%)."""
    if (
        not _is_finite_number(pay_years) or int(pay_years) <= 0
        or not _is_finite_number(hold_years) or int(hold_years) <= 0
        or int(pay_years) > int(hold_years)
    ):
        raise ValueError("pay_years and hold_years must be positive and pay_years <= hold_years")
    actual_pay = int(pay_years)
    hold_n = int(hold_years)
    prem = float(annual_premium_rmb)
    surr = float(surrender_value_rmb)
    guar = float(guaranteed_surrender_rmb)
    if (
        not math.isfinite(prem) or prem <= 0.0
        or not math.isfinite(surr) or surr < 0.0
        or not math.isfinite(guar) or not 0.0 <= guar <= surr
    ):
        raise ValueError("Invalid insurance stress test parameters (guaranteed must be in [0, surrender])")

    total_paid = prem * actual_pay
    guar_cfs = [-prem] * actual_pay + [0.0] * (hold_n - actual_pay) + [guar]
    guar_irr = solve_irr_newton_bisection(guar_cfs)
    guar_irr_pct = non_equity_v2._round_half_up(guar_irr * 100.0, 3) if guar_irr is not None else None

    scenarios: list[dict[str, Any]] = []
    for real_pct, label_zh in NFRA_374_DIVIDEND_SCENARIOS:
        eff_surr = guar + (surr - guar) * (real_pct / 100.0)
        cfs = [-prem] * actual_pay + [0.0] * (hold_n - actual_pay) + [eff_surr]
        irr = solve_irr_newton_bisection(cfs)
        irr_pct = non_equity_v2._round_half_up(irr * 100.0, 3) if irr is not None else None
        spread_bp = (
            non_equity_v2._round_half_up((irr_pct - guar_irr_pct) * 100.0, 1)
            if (irr_pct is not None and guar_irr_pct is not None)
            else None
        )
        scenarios.append(
            {
                "realize_pct": real_pct,
                "label_zh": label_zh,
                "effective_surrender_rmb": non_equity_v2._round_half_up(eff_surr, 2),
                "net_profit_rmb": non_equity_v2._round_half_up(eff_surr - total_paid, 2),
                "true_irr_pct": irr_pct,
                "principal_loss": eff_surr < total_paid,
                "spread_vs_guaranteed_bp": spread_bp,
            }
        )

    return {
        "annual_premium_rmb": non_equity_v2._round_half_up(prem, 2),
        "pay_years": actual_pay,
        "hold_years": hold_n,
        "total_paid_rmb": non_equity_v2._round_half_up(total_paid, 2),
        "guaranteed_surrender_rmb": non_equity_v2._round_half_up(guar, 2),
        "illustrated_surrender_rmb": non_equity_v2._round_half_up(surr, 2),
        "guaranteed_irr_pct": guar_irr_pct,
        "illustrated_irr_pct": scenarios[-1]["true_irr_pct"],
        "scenarios": scenarios,
        "nfra_374_note_zh": (
            "依据金融监管总局分红险限高与信息披露规范（NFRA-374 审慎压测口径），"
            "分红部分属非保证利益；须以 0% 保证底线与 50%/70% 下行情景共同校验真实复利 IRR。"
        ),
    }


def annuity_multi_cashflow_irr(
    *,
    cashflows: Sequence[float] | None = None,
    annual_premium_rmb: float = 50000.0,
    pay_years: int = 5,
    payout_start_year: int = 10,
    payout_end_year: int = 30,
    annual_payout_rmb: float = 20000.0,
    terminal_value_rmb: float = 0.0,
) -> dict[str, Any]:
    """Solve true annualized IRR for multi-cashflow annuities via safeguarded Newton/Bisection solver."""
    if cashflows is not None:
        cfs = [float(c) for c in cashflows]
        if len(cfs) < 2 or any(not math.isfinite(c) for c in cfs):
            raise ValueError("cashflows must contain at least 2 finite numbers")
    else:
        prem = float(annual_premium_rmb)
        p_yrs = int(pay_years)
        start_y = int(payout_start_year)
        end_y = int(payout_end_year)
        payout = float(annual_payout_rmb)
        term_v = float(terminal_value_rmb)
        if (
            not math.isfinite(prem) or prem <= 0.0
            or p_yrs < 1 or start_y < 1 or end_y < start_y
            or not math.isfinite(payout) or payout < 0.0
            or not math.isfinite(term_v) or term_v < 0.0
        ):
            raise ValueError("Invalid annuity schedule parameters")
        horizon = max(p_yrs, end_y)
        cfs = [0.0] * (horizon + 1)
        for t in range(p_yrs):
            cfs[t] -= prem
        for t in range(start_y, end_y + 1):
            cfs[t] += payout
        cfs[horizon] += term_v

    irr = solve_irr_newton_bisection(cfs, tol=1e-9)
    total_paid = sum(-c for c in cfs if c < 0.0)
    total_received = sum(c for c in cfs if c > 0.0)
    cum = 0.0
    payback_year: int | None = None
    for t, cf in enumerate(cfs):
        cum += cf
        if t > 0 and cum >= 0.0 and payback_year is None:
            payback_year = t

    return {
        "horizon_years": len(cfs) - 1,
        "total_premium_paid_rmb": non_equity_v2._round_half_up(total_paid, 2),
        "total_payout_received_rmb": non_equity_v2._round_half_up(total_received, 2),
        "net_profit_rmb": non_equity_v2._round_half_up(total_received - total_paid, 2),
        "payback_year": payback_year,
        "irr_pct": non_equity_v2._round_half_up(irr * 100.0, 3) if irr is not None else None,
        "cashflows": [non_equity_v2._round_half_up(c, 2) for c in cfs],
    }


PERSONAL_PENSION_EARLY_TRIGGERS: tuple[dict[str, Any], ...] = (
    {
        "id": "statutory_retirement",
        "title_zh": "达到领取基本养老金年龄（法定退休）",
        "statutory_condition_zh": "参加人达到法定领取基本养老金年龄后，可按月、分次或一次性领取个人养老金。",
        "is_early_before_retirement": False,
        "tax_rule_zh": "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
        "id": "complete_loss_of_work_capacity",
        "title_zh": "完全丧失劳动能力",
        "statutory_condition_zh": "经法定劳动能力鉴定机构鉴定为完全丧失劳动能力，可申请提前领取。",
        "is_early_before_retirement": True,
        "tax_rule_zh": "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
        "id": "emigration_abroad",
        "title_zh": "出国（境）定居",
        "statutory_condition_zh": "参加人取得出国（境）定居资格并按规定办理核验，可申请提前领取。",
        "is_early_before_retirement": True,
        "tax_rule_zh": "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
        "id": "major_medical_expense",
        "title_zh": "大病/大额自付医药费（人社部发〔2025〕39号新增，2025-09-01 施行）",
        "statutory_condition_zh": "申请之日前 12 个月内，本人（或配偶、未成年子女）医保目录范围内自付医药费累计超过本省上一年度居民人均可支配收入。",
        "is_early_before_retirement": True,
        "policy_doc": "人社部发〔2025〕39号",
        "effective_date": "2025-09-01",
        "tax_rule_zh": "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
        "id": "long_term_unemployment",
        "title_zh": "长期失业领取失业金满 12 个月（人社部发〔2025〕39号新增，2025-09-01 施行）",
        "statutory_condition_zh": "申请之日前 2 年内领取失业保险金累计达到 12 个月，可申请提前领取。",
        "is_early_before_retirement": True,
        "policy_doc": "人社部发〔2025〕39号",
        "effective_date": "2025-09-01",
        "tax_rule_zh": "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
        "id": "minimum_living_allowance",
        "title_zh": "正在领取城乡最低生活保障金（人社部发〔2025〕39号新增，2025-09-01 施行）",
        "statutory_condition_zh": "参加人正在领取城乡最低生活保障金，经核验可申请提前领取。",
        "is_early_before_retirement": True,
        "policy_doc": "人社部发〔2025〕39号",
        "effective_date": "2025-09-01",
        "tax_rule_zh": "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
)


def personal_pension_lifecycle_irr(
    *,
    marginal_tax_pct: float = 20,
    years_to_retire: int = 20,
    gross_return_pct: float = 4.0,
    annual_contrib_rmb: float = 12000.0,
    y_share_fee_saving_pct: float = 0.0,
    annual_taxable_income_rmb: float | None = None,
    sensitivity_horizons: Sequence[int] = (1, 5, 10, 15, 20, 30),
) -> dict[str, Any]:
    """Compute personal pension years-to-retirement tax-advantaged IRR & multi-horizon sensitivity curve."""
    base = compute_pension_eet(
        marginal_tax_pct=marginal_tax_pct,
        annual_taxable_income_rmb=annual_taxable_income_rmb,
        annual_contrib_rmb=annual_contrib_rmb,
        years_to_retire=years_to_retire,
        gross_return_pct=gross_return_pct,
        y_share_fee_saving_pct=y_share_fee_saving_pct,
    )
    eff_irr = base["effective_after_tax_cagr_pct"]
    irr_boost_bp = (
        non_equity_v2._round_half_up((eff_irr - gross_return_pct) * 100.0, 1)
        if eff_irr is not None
        else None
    )
    curve: list[dict[str, Any]] = []
    for h in sensitivity_horizons:
        h_int = int(h)
        if h_int < 1 or h_int > 130:
            continue
        sub = compute_pension_eet(
            marginal_tax_pct=marginal_tax_pct,
            annual_taxable_income_rmb=annual_taxable_income_rmb,
            annual_contrib_rmb=annual_contrib_rmb,
            years_to_retire=h_int,
            gross_return_pct=gross_return_pct,
            y_share_fee_saving_pct=y_share_fee_saving_pct,
        )
        sub_irr = sub["effective_after_tax_cagr_pct"]
        curve.append(
            {
                "years_to_retire": h_int,
                "effective_after_tax_irr_pct": sub_irr,
                "irr_boost_over_gross_bp": (
                    non_equity_v2._round_half_up((sub_irr - gross_return_pct) * 100.0, 1)
                    if sub_irr is not None
                    else None
                ),
                "pure_tax_arbitrage_advantage_pct": sub["pure_tax_arbitrage_advantage_pct"],
            }
        )
    return {
        **base,
        "tax_arbitrage_irr_boost_bp": irr_boost_bp,
        "horizon_sensitivity": curve,
        "early_withdrawal_trigger_count": len(PERSONAL_PENSION_EARLY_TRIGGERS),
        "early_withdrawal_triggers": list(PERSONAL_PENSION_EARLY_TRIGGERS),
    }


# ---------------------------------------------------------------------------
# HTML Renderers (Accessible, Server-Rendered Verified Defaults, Zero Network)
# ---------------------------------------------------------------------------

def render_pension_eet_calculator(*, id_prefix: str = "") -> str:
    """Calculator #3: Personal Pension EET Tax-Arbitrage vs Taxable Account."""
    res = compute_pension_eet(
        marginal_tax_pct=20,
        annual_contrib_rmb=12000.0,
        years_to_retire=20,
        gross_return_pct=4.0,
        y_share_fee_saving_pct=0.0,
    )
    low_ref = compute_pension_eet(
        marginal_tax_pct=3,
        annual_contrib_rmb=12000.0,
        years_to_retire=20,
        gross_return_pct=4.0,
        y_share_fee_saving_pct=0.0,
    )
    p = f"{id_prefix}peet"
    pure_txt = _fmt_signed_pct(res["pure_tax_arbitrage_advantage_pct"], 2)
    cagr_txt = f'{res["effective_after_tax_cagr_pct"]:.2f}%' if res["effective_after_tax_cagr_pct"] is not None else "—"
    verdict_badge = (
        '<span class="status-chip chip-ok">同档示例，未核家庭税额</span>'
        if res["recommended"]
        else '<span class="status-chip chip-warn">不建议为节税锁仓</span>'
    )
    peet_bars = _render_compare_bars([
        ("个人养老金税后", res["pension_fv_pure_tax_rmb"], _fmt_rmb(res["pension_fv_pure_tax_rmb"]), "var(--st-green,#15803d)"),
        ("普通账户等净投入", res["taxable_fv_rmb"], _fmt_rmb(res["taxable_fv_rmb"]), "var(--ink-3,#64748b)"),
    ])
    return (
        '<section class="calc-card" id="calc-pension-eet" data-calc="pension-eet" data-calc-strict-validation="1" aria-label="个人养老金 EET 抵税精算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🧓 个人养老金与普通账户的税后终值比较</div>'
        '<div class="sec-sub">填入已扣除其他项目、尚未扣减本笔缴费的全年应纳税所得额（单位：元，1 万元 = 10,000 元），可跨档核算；留空假设整笔同档。大病/失业/低保 3 项新增提前领取情形按人社部发〔2025〕39号（2025-09-01 施行）执行。</div></div>'
        f"{verdict_badge}"
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-bracket">个税边际税档（综合所得）</label>'
        f'<select id="{p}-bracket" class="wcalc-input" data-peet-bracket="1">{_bracket_options_html(20)}</select></div>'
        + _field(
            p,
            "income",
            "扣前应纳税所得额（元，选填）",
            placeholder="单位：元，如 180000",
            title="缴费扣除前年应纳税所得额（单位：元，1 万元 = 10,000 元，选填）",
            input_style="min-width:210px;",
        ) +
        f'<div class="calc-field"><label for="{p}-contrib">年缴费额（元，上限 12,000）</label>'
        f'<input id="{p}-contrib" type="number" class="wcalc-input" data-peet-contrib="1" min="0" max="12000" step="1000" value="12000"></div>'
        f'<div class="calc-field"><label for="{p}-years">距退休锁定期（年）</label>'
        f'<input id="{p}-years" type="number" class="wcalc-input" data-peet-years="1" min="1" max="50" step="1" value="20"></div>'
        f'<div class="calc-field"><label for="{p}-ret">假设年化毛收益（%）</label>'
        f'<input id="{p}-ret" type="number" class="wcalc-input" data-peet-ret="1" min="0" max="15" step="0.5" value="4.0"></div>'
        f'<div class="calc-field"><label for="{p}-ysave">可选 Y 份额年费差（%，默认 0）</label>'
        f'<input id="{p}-ysave" type="number" class="wcalc-input" data-peet-ysave="1" min="0" max="1.0" step="0.05" value="0.0"></div>'
        "</div>"
        '<div class="wcalc-extra-row">'
        f'<label class="wcalc-check" for="{p}-treasury">'
        f'<input id="{p}-treasury" type="checkbox" data-peet-treasury="1"> '
        '<strong>叠加对比：电子储蓄国债入池（领取 3% 税）vs 场外直买（0% 免税）</strong></label>'
        "</div>"
        '<div class="calc-note" data-peet-treasury-note="1">'
        '<strong>电子储蓄国债入池 vs 场外直买对比提示：</strong>储蓄国债（电子式）在普通银行渠道场外直买利息免征个人所得税（0% 税）；'
        '纳入个人养老金资金账户购买后，领取时本金与利息一并按 3% 单独计税。0% / 3% 低税档人群切勿在个人养老金账户内购买储蓄国债；'
        '10% 及以上高税档人群仅在首年抵税收益高于 3% 领取税与资金锁定期成本时才具净优势。'
        '提前领取按人社部发〔2025〕39号（2025-09-01 施行）支持法定退休、完全丧失劳动能力、出国（境）定居及大病自付/长期失业/低保 6 类情形。'
        "</div>"
        '<div class="calc-out" data-peet-out="1">'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>测算指标（默认：20% 税档 · 年缴 ¥12,000 · 20 年 · 4.0%）</th><th class=\"num-cell\">测算结果</th><th>口径说明</th></tr></thead>"
        "<tbody>"
        f'<tr><td>每年直接节省个税</td><td class="num-cell val-pos"><strong>{_fmt_rmb(res["annual_tax_saved_rmb"])}</strong></td><td>年净实付仅 {_fmt_rmb(res["net_annual_outlay_rmb"])}（按同档税额差估算）</td></tr>'
        f'<tr><td>纯税收套利终值优势</td><td class="num-cell val-pos"><strong>{escape(pure_txt)}</strong></td><td>养老金税后 {_fmt_rmb(res["pension_fv_pure_tax_rmb"])} vs 普通等净投入 {_fmt_rmb(res["taxable_fv_rmb"])}</td></tr>'
        f'<tr><td>税后演示年化复利 IRR</td><td class="num-cell"><strong>{escape(cagr_txt)}</strong></td><td>领取时对本金与收益统一计提 3% 个税后的真实复利</td></tr>'
        f'<tr><td>低税档对照（3% 税档）</td><td class="num-cell">{_fmt_signed_pct(low_ref["pure_tax_arbitrage_advantage_pct"], 2)}</td><td>0%/3% 税档不建议为节税锁仓（退出 3% 抵消首年抵税且丧失流动性）</td></tr>'
        "</tbody></table></div>"
        f"{peet_bars}"
        "</div>"
        "</section>"
    )


def render_fund_ac_calculator(*, id_prefix: str = "") -> str:
    """Calculator #4: 2026 CSRC Fee-Reform Fund A vs C Share Breakeven."""
    res = compute_fund_ac(
        fund_type="equity",
        a_front_fee_pct=0.80,
        c_service_fee_pa_pct=0.40,
        hold_days=365,
        amount_rmb=100000.0,
        cap_c_service_at_1yr=True,
    )
    disc_ref = compute_fund_ac(
        fund_type="equity",
        a_front_fee_pct=0.15,
        c_service_fee_pa_pct=0.40,
        hold_days=365,
        amount_rmb=100000.0,
        cap_c_service_at_1yr=True,
    )
    p = f"{id_prefix}fac"
    caps = _EXTENDED_CSRC_2026_CAPS
    type_opt_parts: list[str] = []
    for k, lbl in _FUND_TYPE_LABELS:
        sel = " selected" if k == "equity" else ""
        if k == "money_market":
            opt_txt = f"{lbl} ≤0.15%"
        else:
            opt_txt = f'{lbl} {caps[k]["a_front_cap_pct"]:.1f}/{caps[k]["c_service_cap_pa_pct"]:.1f}%'
        type_opt_parts.append(f'<option value="{escape(k)}"{sel}>{escape(opt_txt)}</option>')
    type_opts = "".join(type_opt_parts)
    be_txt = (
        "永不反超（C 类满 1 年免后续服务费）"
        if res["a_never_breaks_even_under_1yr_cap"]
        else f'{res["breakeven_days"]:.1f} 天'
    )
    winner_txt = "选 C 类更省" if res["cheaper_share"] == "C" else ("选 A 类更省" if res["cheaper_share"] == "A" else "两类打平")
    fac_bars = _render_compare_bars([
        ("A 类预计总费用", res["a_fee_rmb"], _fmt_rmb_2(res["a_fee_rmb"]), "var(--st-amber,#d97706)"),
        ("C 类预计总费用", res["c_fee_rmb"], _fmt_rmb_2(res["c_fee_rmb"]), "var(--st-green,#15803d)"),
    ])
    return (
        '<section class="calc-card" id="calc-fund-ac" data-calc="fund-ac" data-calc-strict-validation="1" aria-label="2026 费改公募基金 A/C 类份额对比计算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">📐 2026 证监会费改 · 公募基金 A/C 类份额打平天数计算器</div>'
        '<div class="sec-sub">按已完成费改的普通场外个人份额举例（含货币基金销售服务费上限 0.15%/年）。申购费按投入金额近似，服务费按净值不变估算；投入金额须大于 0 元。</div></div>'
        f'<span class="status-chip chip-ok">{escape(winner_txt)}（省 {_fmt_rmb(res["saving_rmb"])}）</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-type">基金大类（A/C 费改上限）</label>'
        f'<select id="{p}-type" class="wcalc-input" data-fac-type="1">{type_opts}</select></div>'
        f'<div class="calc-field"><label for="{p}-afront">A 类实际申购费（%）</label>'
        f'<input id="{p}-afront" type="number" class="wcalc-input" data-fac-afront="1" min="0" max="3.0" step="0.05" value="0.80"></div>'
        f'<div class="calc-field"><label for="{p}-cserv">C 类年销售服务费（%）</label>'
        f'<input id="{p}-cserv" type="number" class="wcalc-input" data-fac-cserv="1" min="0" max="2.0" step="0.05" value="0.40"></div>'
        f'<div class="calc-field"><label for="{p}-days">预计持有天数（天）</label>'
        f'<input id="{p}-days" type="number" class="wcalc-input" data-fac-days="1" min="1" max="3650" step="1" value="365"></div>'
        f'<div class="calc-field"><label for="{p}-amount">投入金额（元）</label>'
        f'<input id="{p}-amount" type="number" class="wcalc-input" data-fac-amount="1" min="1" max="10000000" step="10000" value="100000"></div>'
        + _field(p, "redemption", "假设赎回金额（元，留空同投入）")
        + _field(p, "aexit", "A 类合同赎回费率（%）", maximum=100)
        + _field(p, "cexit", "C 类合同赎回费率（%）", maximum=100) +
        "</div>"
        '<div class="wcalc-extra-row">'
        '<label class="wcalc-check"><input type="checkbox" data-fac-direct="1">管理人自销（免申购及销售服务费）</label>'
        f'<label class="wcalc-check" for="{p}-cap1y">'
        f'<input id="{p}-cap1y" type="checkbox" data-fac-cap1y="1" checked> '
        '<strong>按持续持有超过一年停止收取服务费估算（按365天简化）</strong></label>'
        "</div>"
        '<div class="calc-note">普通份额不满7天、7至29天、30至179天赎回费下限分别为1.5%、1%、0.5%；货币基金销售服务费上限 0.15%/年。个人持有指数或债券基金满7天可另约，须填合同费率。'
        '<a href="https://www.csrc.gov.cn/csrc/c101954/c7606091/content.shtml">证监会销售费用规定</a></div>'
        '<div class="calc-out" data-fac-out="1">'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>对比维度（默认：股票型法定上限 A 0.80% vs C 0.40%/年 · ¥10 万 · 365 天）</th><th class=\"num-cell\">数值</th><th>结论与实操提示</th></tr></thead>"
        "<tbody>"
        f'<tr><td>A 类预计申购费用</td><td class="num-cell"><strong>{_fmt_rmb_2(res["a_fee_rmb"])}</strong>（{res["a_fee_pct"]:.2f}%）</td><td>管理人自销免申购及销售服务费，代销按产品实际费率</td></tr>'
        f'<tr><td>C 类预计销售服务费</td><td class="num-cell val-pos"><strong>{_fmt_rmb_2(res["c_fee_rmb"])}</strong>（{res["c_fee_pct"]:.2f}%）</td><td>启用满 1 年封顶后累计最高 {res["c_max_cumulative_fee_pct"]:.2f}%</td></tr>'
        f'<tr><td>A/C 盈亏平衡天数</td><td class="num-cell"><strong>{escape(be_txt)}</strong></td><td>未封顶线性打平 {res["linear_uncapped_breakeven_days"]:.1f} 天；若 A 类费率为 0.15%，打平约 {disc_ref["breakeven_days"]:.1f} 天</td></tr>'
        "</tbody></table></div>"
        f"{fac_bars}"
        "</div>"
        "</section>"
    )


def render_mortgage_tail_calculator(*, id_prefix: str = "", default_yield_pct: float = 1.70) -> str:
    """Calculator #5: Mortgage Prepayment Hurdle vs First-Home ¥1,000/mo IIT Deduction."""
    res = compute_mortgage_tail(
        mortgage_rate_pct=3.05,
        remaining_principal_rmb=800000.0,
        marginal_tax_pct=20.0,
        claim_first_mortgage_deduction=True,
        candidate_after_tax_yield_pct=default_yield_pct,
    )
    p = f"{id_prefix}mt"
    mt_bars = _render_compare_bars([
        (
            "部分偿还现值差",
            res["partial_saving_pv_rmb"],
            _fmt_rmb(res["partial_saving_pv_rmb"]),
            "var(--st-green,#15803d)" if (res["partial_saving_pv_rmb"] or 0) >= 0 else "var(--st-red,#b91c1c)",
        ),
        (
            "全部结清现值差",
            res["full_saving_pv_rmb"],
            _fmt_rmb(res["full_saving_pv_rmb"]),
            "var(--st-green,#15803d)" if (res["full_saving_pv_rmb"] or 0) >= 0 else "var(--st-red,#b91c1c)",
        ),
    ])
    return (
        f'<section class="calc-card" id="calc-mortgage-tail" data-calc="mortgage-tail" data-calc-strict-validation="1" data-default-yield="{default_yield_pct:.2f}" aria-label="房贷部分偿还与结清比较">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🏠 维持月供、部分提前还贷与全部结清</div>'
        '<div class="sec-sub">按等额本息、固定利率、剩余期数不变举例（本金与所得额单位均为「元」，1 万元 = 10,000 元）。按参照收益折现月供，逐年估算节税，比较与原计划的现值差。</div></div>'
        f'<span class="status-chip chip-neutral">与维持原计划比较</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-rate">房贷年利率（%）</label>'
        f'<input id="{p}-rate" type="number" class="wcalc-input" data-mt-rate="1" min="0.5" max="10.0" step="0.05" value="3.05"></div>'
        f'<div class="calc-field"><label for="{p}-principal">剩余房贷本金（元）</label>'
        f'<input id="{p}-principal" type="number" class="wcalc-input" data-mt-principal="1" min="10000" max="20000000" step="10000" value="800000"></div>'
        f'<div class="calc-field"><label for="{p}-bracket">个税边际税档</label>'
        f'<select id="{p}-bracket" class="wcalc-input" data-mt-bracket="1">{_bracket_options_html(20)}</select></div>'
        f'<div class="calc-field"><label for="{p}-yield">税后参照收益（%）</label>'
        f'<input id="{p}-yield" type="number" class="wcalc-input" data-mt-yield="1" min="0" max="15.0" step="0.05" value="{default_yield_pct:.2f}"></div>'
        + _field(p, "term", "剩余还款月数（月）", 240, minimum=1, maximum=600, step=1)
        + _field(
            p,
            "months",
            "剩余可扣月数（月）",
            12,
            maximum=240,
            step=1,
            title="下月起剩余可申报首套房贷扣除月数（不含结清当月，最长 240 个月）",
        )
        + _field(
            p,
            "income",
            "扣前所得额（元，选填）",
            placeholder="单位：元，如 180000",
            title="扣本笔房贷前年应纳税所得额（单位：元，1 万元 = 10,000 元，选填）",
            input_style="min-width:210px;",
        )
        + _field(p, "partial", "部分提前还本（元）", 100000)
        + _field(p, "penalty", "提前还贷违约金（%）", 0, maximum=100) +
        f'<div class="calc-field"><label for="{p}-share">本人扣除份额</label>'
        f'<select id="{p}-share" class="wcalc-input" data-mt-share="1"><option value="100">100%</option><option value="50">50%（夫妻分别扣除）</option></select></div>'
        "</div>"
        '<div class="wcalc-extra-row">'
        f'<label class="wcalc-check" for="{p}-firsthome">'
        f'<input id="{p}-firsthome" type="checkbox" data-mt-firsthome="1" checked> '
        '<strong>正在申报首套房贷利息个税专项附加扣除（¥1,000/月 = ¥12,000/年，最长 240 个月）</strong></label>'
        "</div>"
        '<div class="calc-out" data-mt-out="1">'
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>测算指标（默认：房贷 3.05% · 余额 ¥80 万 · 20% 税档 · 参照收益 {default_yield_pct:.2f}%）</th><th class=\"num-cell\">测算结果</th><th>实操解读</th></tr></thead>"
        "<tbody>"
        f'<tr><td>部分偿还相对原计划的现值差</td><td>{_fmt_rmb(res["partial_saving_pv_rmb"])}</td><td>假设仍享受原扣除，节税相消。</td></tr>'
        f'<tr><td>全部结清相对原计划的现值差</td><td>{_fmt_rmb(res["full_saving_pv_rmb"])}</td><td>已减去后续节税现值和违约金，正数表示节省。</td></tr>'
        f'<tr><td>首年静态参考</td><td>{res["effective_mortgage_hurdle_pct"]:.2f}%</td><td>按余额不变计算，首年节税可抵消 {_fmt_rmb(res["keep_small_tail_zero_cost_principal_rmb"])} 本金的一年利息，不能据此确定尾款。</td></tr>'
        "</tbody></table></div>"
        f"{mt_bars}"
        "</div>"
        "</section>"
    )


def render_insurance_irr_calculator(*, id_prefix: str = "") -> str:
    """Calculator #6: Savings Insurance True Compound IRR & Dividend Realization."""
    res = compute_insurance_irr(
        annual_premium_rmb=50000.0,
        pay_years=5,
        hold_years=20,
        surrender_value_rmb=360000.0,
        realize_pct=100.0,
    )
    p = f"{id_prefix}ins"
    irr_txt = f'{res["true_irr_pct"]:.2f}%' if res["true_irr_pct"] is not None else "—"
    simple_txt = f'{res["simple_yield_illusion_pct"]:.2f}%' if res["simple_yield_illusion_pct"] is not None else "—"
    ins_bars = _render_compare_bars([
        ("真实复利 IRR", res["true_irr_pct"], irr_txt, "var(--st-green,#15803d)"),
        ("销售单利折算", res["simple_yield_illusion_pct"], simple_txt, "var(--st-amber,#d97706)"),
    ])
    return (
        '<section class="calc-card" id="calc-insurance-irr" data-calc="insurance-irr" data-calc-strict-validation="1" aria-label="储蓄型商业保险演示复利 IRR 计算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🛡️ 储蓄型商业保险演示复利 IRR 与分红实现率拆解器</div>'
        '<div class="sec-sub">按年初缴费和年末一次退保计算内部收益率（IRR）。保费与年期须为正数，支持试算缴费期内提前退保（按实际已缴期数扣算，通常会呈现显著负 IRR 提示退保本金损失）；不适用于中途领取年金合同，分红压测须填保证现价。</div></div>'
        f'<span class="status-chip chip-neutral">演示复利 IRR {escape(irr_txt)}</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-annual">年交保费（元）</label>'
        f'<input id="{p}-annual" type="number" class="wcalc-input" data-ins-annual="1" min="1" max="5000000" step="5000" value="50000"></div>'
        f'<div class="calc-field"><label for="{p}-payyears">缴费年期（年）</label>'
        f'<input id="{p}-payyears" type="number" class="wcalc-input" data-ins-payyears="1" min="1" max="30" step="1" value="5"></div>'
        f'<div class="calc-field"><label for="{p}-holdyears">持有至退保年数（年）</label>'
        f'<input id="{p}-holdyears" type="number" class="wcalc-input" data-ins-holdyears="1" min="1" max="60" step="1" value="20"></div>'
        f'<div class="calc-field"><label for="{p}-surrender">演示退保现金价值（元）</label>'
        f'<input id="{p}-surrender" type="number" class="wcalc-input" data-ins-surrender="1" min="0" max="50000000" step="10000" value="360000"></div>'
        f'<div class="calc-field"><label for="{p}-realize">分红实现率压测（%）</label>'
        f'<input id="{p}-realize" type="number" class="wcalc-input" data-ins-realize="1" min="0" max="150" step="5" value="100"></div>'
        f'<div class="calc-field"><label for="{p}-guaranteed">合同保证底线（元，选填）</label>'
        f'<input id="{p}-guaranteed" type="number" class="wcalc-input" data-ins-guaranteed="1" min="0" max="50000000" step="10000" value="" placeholder="查合同同年度现价表"></div>'
        "</div>"
        '<div class="calc-out" data-ins-out="1">'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>精算指标（默认：年交 ¥5 万 × 5 年 · 第 20 年末现价 ¥36 万 · 实现率 100%）</th><th class=\"num-cell\">测算结果</th><th>防坑提示</th></tr></thead>"
        "<tbody>"
        f'<tr><td>演示年化复利 IRR</td><td class="num-cell val-pos"><strong>{escape(irr_txt)}</strong></td><td>按年初缴费（t=0..4）至第 20 年末退保精确贴现求解</td></tr>'
        f'<tr><td>累计实交保费 / 退保现价</td><td class="num-cell">{_fmt_rmb(res["total_paid_rmb"])} / <strong>{_fmt_rmb(res["effective_surrender_rmb"])}</strong></td><td>演示净增值 {_fmt_rmb(res["net_profit_rmb"])}。提前退保可能低于实交保费。</td></tr>'
        f'<tr><td>常见销售单利折算（对比参照）</td><td class="num-cell">{escape(simple_txt)}</td><td>单利未反映分年缴费时点。请核查保证利益、保障责任与退保条件。</td></tr>'
        '<tr><td>保证现价与压力情景</td><td>待核</td><td>请按合同填写同年度保证现价。</td></tr>'
        "</tbody></table></div>"
        f"{ins_bars}"
        "</div>"
        "</section>"
    )


def render_fx_deposit_calculator(*, id_prefix: str = "") -> str:
    """Bonus Calculator: Foreign Currency Deposit vs RMB Deposit Breakeven FX Depreciation."""
    res = compute_fx_deposit(
        fx_rate_pct=4.20,
        rmb_rate_pct=1.65,
        spread_pct=0.40,
        years=1.0,
        compound=False,
    )
    p = f"{id_prefix}fxd"
    diff_10k = res["fx_terminal_per_10k_rmb"] - res["rmb_terminal_per_10k_rmb"]
    fxd_bars = _render_compare_bars([
        ("外币定存（汇率走平）", res["fx_terminal_per_10k_rmb"], _fmt_rmb_2(res["fx_terminal_per_10k_rmb"]), "var(--st-green,#15803d)"),
        ("人民币定存终值", res["rmb_terminal_per_10k_rmb"], _fmt_rmb_2(res["rmb_terminal_per_10k_rmb"]), "var(--ink-3,#64748b)"),
    ])
    return (
        '<section class="calc-card" id="calc-fx-deposit" data-calc="fx-deposit" data-calc-strict-validation="1" aria-label="外币定存利差与购结汇点差打平计算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">💱 外币定存利差 vs 购结汇点差「赚息亏汇」盈亏平衡计算器</div>'
        '<div class="sec-sub">利率与点差为假设，按同期限合同填写。计算扣除往返点差后，与人民币定存打平的汇率变化。</div></div>'
        f'<span class="status-chip chip-ok">汇率安全垫 {res["breakeven_cum_depreciation_pct"]:.2f}%</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-fxrate">外币存款年利率（%）</label>'
        f'<input id="{p}-fxrate" type="number" class="wcalc-input" data-fxd-fxrate="1" min="0" max="15" step="0.05" value="4.20"></div>'
        f'<div class="calc-field"><label for="{p}-rmbrate">人民币定存年利率（%）</label>'
        f'<input id="{p}-rmbrate" type="number" class="wcalc-input" data-fxd-rmbrate="1" min="0" max="10" step="0.05" value="1.65"></div>'
        f'<div class="calc-field"><label for="{p}-spread">往返购结汇点差（%）</label>'
        f'<input id="{p}-spread" type="number" class="wcalc-input" data-fxd-spread="1" min="0" max="5" step="0.05" value="0.40"></div>'
        f'<div class="calc-field"><label for="{p}-years">计划持有期限（年）</label>'
        f'<input id="{p}-years" type="number" class="wcalc-input" data-fxd-years="1" min="0.25" max="10" step="0.25" value="1.0"></div>'
        "</div>"
        '<label class="wcalc-check"><input type="checkbox" data-fxd-compound="1">两边均按同利率复利滚存（默认均按到期单利）</label>'
        '<div class="calc-out" data-fxd-out="1">'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>测算指标（默认：外币 4.20% vs 人民币 1.65% · 往返点差 0.40% · 1 年）</th><th class=\"num-cell\">测算结果</th><th>防坑提示</th></tr></thead>"
        "<tbody>"
        f'<tr><td>外币累计贬值盈亏平衡线</td><td class="num-cell val-pos"><strong>{res["breakeven_cum_depreciation_pct"]:.2f}%</strong></td><td>贬值超过该幅度会跑输人民币定存，但本金未必亏损</td></tr>'
        f'<tr><td>年均贬值容忍阈值</td><td class="num-cell"><strong>{res["breakeven_ann_depreciation_pct"]:.2f}%/年</strong></td><td>示例利率仅供试算，请按同期限合同填写</td></tr>'
        f'<tr><td>汇率走平扣点差后年化</td><td class="num-cell"><strong>{res["flat_fx_net_cagr_pct"]:.2f}%</strong></td><td>较人民币定存净胜 {_fmt_signed_pct(res["flat_fx_spread_vs_rmb_pct"], 2)}；每 ¥1 万多赚 {_fmt_rmb_2(diff_10k)}</td></tr>'
        "</tbody></table></div>"
        f"{fxd_bars}"
        "</div>"
        "</section>"
    )


def render_channel_calculator(channel_id: str) -> str:
    """Return the dedicated household actuarial calculator HTML for a given channel detail page."""
    cid = str(channel_id or "").strip()
    if cid == "tax_advantaged_accounts":
        return render_pension_eet_calculator(id_prefix="ch-")
    if cid == "funds_wm":
        return render_fund_ac_calculator(id_prefix="ch-")
    if cid == "bonds":
        return render_mortgage_tail_calculator(id_prefix="ch-")
    if cid == "savings_insurance":
        return render_insurance_irr_calculator(id_prefix="ch-")
    if cid == "fx_deposits_wm":
        return render_fx_deposit_calculator(id_prefix="ch-")
    return ""


def render_guide_calculators_hub() -> str:
    """Render the dedicated '7 大本地零上传精算工具箱' directory & mounted household calculators on guide.html."""
    directory_cards = (
        '<a class="guide-tool-card" href="index.html#sec-four-buckets">'
        '<div class="guide-tool-title">① 💼 我的钱包 5 桶一键试算器</div>'
        '<p class="guide-tool-desc">直连当日红绿灯与 50 万存保/6 万美元美股遗产税阈值（注意：总额单位「万元」，已有持仓与支出单位「元」，防差 10,000 倍）。</p>'
        "</a>"
        '<a class="guide-tool-card" href="channels/qdii_mrf.html#sec-three-route-calc">'
        '<div class="guide-tool-title">② 🌍 全球跨境三路线税费对比器</div>'
        '<p class="guide-tool-desc">对比境内 QDII、离岸美籍 ETF 与爱尔兰 UCITS 在不同居民税、股息补税与换汇情景下的终值。</p>'
        "</a>"
        '<a class="guide-tool-card" href="#calc-pension-eet">'
        '<div class="guide-tool-title">③ 🧓 个人养老金 EET 抵税 vs 普通账户精算器</div>'
        '<p class="guide-tool-desc">按综合所得逐档核算个税差额，分开看税收优惠与 Y 份额费差。</p>'
        "</a>"
        '<a class="guide-tool-card" href="#calc-fund-ac">'
        '<div class="guide-tool-title">④ 📐 2026 费改公募 A/C 类份额打平计算器</div>'
        '<p class="guide-tool-desc">内置 2026 销售费改上限与持有满 1 年免 C 类服务费新规，精准对比不同折扣与持有期省钱方案。</p>'
        "</a>"
        '<a class="guide-tool-card" href="#calc-mortgage-tail">'
        '<div class="guide-tool-title">⑤ 🏠 房贷提前还款比较器</div>'
        '<p class="guide-tool-desc">分别比较维持月供、部分提前还款与结清的成本，计入违约金和剩余扣除月份。</p>'
        "</a>"
        '<a class="guide-tool-card" href="#calc-insurance-irr">'
        '<div class="guide-tool-title">⑥ 🛡️ 储蓄险演示复利 IRR 与分红实现率拆解器</div>'
        '<p class="guide-tool-desc">按真实缴费与退保现金流求解复利 IRR，戳破单利话术并压测分红实现率下滑情景。</p>'
        "</a>"
        '<a class="guide-tool-card" href="screener.html#view=ah-matrix">'
        '<div class="guide-tool-title">⑦ ↔ 27 对 A/H 孪生股动态持有期税后矩阵</div>'
        '<p class="guide-tool-desc">一键切换 A 股持有期限（&gt;1 年免税 / 1 月–1 年 10% / ≤1 月 20%）实时对比港股通税后股息胜负。</p>'
        "</a>"
        '<a class="guide-tool-card" href="#calc-fx-deposit">'
        '<div class="guide-tool-title">＋ 💱 外币定存利差 vs 购结汇点差打平计算器</div>'
        '<p class="guide-tool-desc">换汇存美元/港元前必算：扣除往返点差后外币贬值容忍安全垫，防范「赚息亏汇」。</p>'
        "</a>"
    )
    return (
        '<div class="sec-head" id="sec-guide-calculators">'
        "<h2>④ 🧮 7 大本地零上传精算工具箱（含外币汇损加餐工具）</h2>"
        '<span class="sec-sub">全部公式 100% 与后端精算引擎对齐 · 纯浏览器本地运算零数据上传 · 离线可用</span>'
        "</div>"
        f'<section class="guide-tool-grid" aria-label="7 大本地零上传精算工具箱目录">{directory_cards}</section>'
        '<div id="sec-guide-calc-panels">'
        f'{render_pension_eet_calculator(id_prefix="guide-")}'
        f'{render_fund_ac_calculator(id_prefix="guide-")}'
        f'{render_mortgage_tail_calculator(id_prefix="guide-")}'
        f'{render_insurance_irr_calculator(id_prefix="guide-")}'
        f'{render_fx_deposit_calculator(id_prefix="guide-")}'
        "</div>"
    )


__all__ = [
    "NFRA_374_DIVIDEND_SCENARIOS",
    "PERSONAL_PENSION_EARLY_TRIGGERS",
    "REVERSE_REPO_STATUTORY_COMMISSION_PCT",
    "allocate_largest_remainder",
    "annuity_multi_cashflow_irr",
    "compute_fund_ac",
    "compute_fx_deposit",
    "compute_insurance_irr",
    "compute_mortgage_comparison",
    "compute_mortgage_tail",
    "compute_pension_eet",
    "compute_wallet_five_bucket",
    "csrc_2026_share_class_compare",
    "fx_dual_track_pnl",
    "insurance_dividend_stress_4scenarios",
    "optimal_mortgage_tail_principal",
    "personal_pension_lifecycle_irr",
    "render_channel_calculator",
    "render_fund_ac_calculator",
    "render_fx_deposit_calculator",
    "render_guide_calculators_hub",
    "render_insurance_irr_calculator",
    "render_mortgage_tail_calculator",
    "render_pension_eet_calculator",
    "reverse_repo_holiday_arbitrage",
    "solve_irr_newton_bisection",
]

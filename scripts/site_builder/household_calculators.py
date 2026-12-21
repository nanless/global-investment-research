"""Server-rendered, pure-local Household Actuarial Calculators (#3-#6 + Bonus FX) & 7-Tool Hub.

Computes exact server-side defaults directly from `scripts/models_v2/non_equity_v2.py` so every
calculator renders verified institutional math even when JavaScript is disabled, while exposing
clean semantic `data-*` hooks for live client-side recalculation in `scripts/web_assets/app.js`.
"""

from __future__ import annotations

from html import escape
import math
from typing import Any

if __package__ and "." in __package__:
    from ..models_v2 import non_equity_v2
else:
    from models_v2 import non_equity_v2

_PENSION_BRACKETS: tuple[int, ...] = (0, 3, 10, 20, 25, 30, 35, 45)
_FUND_TYPE_LABELS = (
    ("equity", "主动偏股型"), ("mixed", "其他混合型"), ("bond", "债券型"),
    ("index", "指数型"), ("index_bond", "指数债基"),
)


def _field(prefix, key, label, default="", *, minimum=0, maximum=1000000000, step="any"):
    ident = f"{prefix}-{key}"
    attr = f"{prefix.split('-')[-1]}-{key}"
    return (f'<div class="calc-field"><label for="{ident}">{escape(label)}</label>'
            f'<input id="{ident}" type="number" class="wcalc-input" data-{attr}="1" '
            f'min="{minimum}" max="{maximum}" step="{step}" value="{default}"></div>')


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
    redemption = amount_rmb if redemption_rmb is None else redemption_rmb
    if (not math.isfinite(amount_rmb) or amount_rmb <= 0 or not math.isfinite(redemption) or redemption < 0
            or type(hold_days) is not int
            or any(v is not None and not 0 <= v <= 100 for v in
                   (a_redemp_fee_pct, c_redemp_fee_pct, a_front_fee_pct, c_service_fee_pa_pct))):
        raise ValueError("Invalid amount or holding period")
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
    """Compute true compound IRR for savings insurance using `non_equity_v2.solve_irr`."""
    actual_pay = min(max(1, int(pay_years)), max(1, int(hold_years)))
    hold_n = max(1, int(hold_years))
    total_paid = float(annual_premium_rmb) * actual_pay
    surr = max(0.0, float(surrender_value_rmb))
    real = max(0.0, min(200.0, float(realize_pct)))
    def annualized(value):
        if value is None:
            return None
        cfs = [-float(annual_premium_rmb)] * actual_pay + [0.0] * (hold_n - actual_pay) + [value]
        result = non_equity_v2.solve_irr(cfs)
        return non_equity_v2._round_half_up(result * 100, 3) if result is not None else None

    guaranteed_floor = guaranteed_surrender_rmb
    if guaranteed_floor is not None and not 0 <= guaranteed_floor <= surr:
        raise ValueError("Guarantee must lie between zero and the illustration")
    if guaranteed_floor is None and real != 100:
        return {"guaranteed_floor_rmb": None, "effective_surrender_rmb": None, "true_irr_pct": None,
                "guaranteed_irr_pct": None, "illustrated_irr_pct": annualized(surr),
                "principal_loss": None, "total_paid_rmb": total_paid, "status": "missing_guarantee"}
    eff_surrender = surr if guaranteed_floor is None else guaranteed_floor + (surr - guaranteed_floor) * real / 100

    irr_pct = annualized(eff_surrender)
    simple_illusion = (
        non_equity_v2._round_half_up(((eff_surrender / total_paid - 1.0) / hold_n) * 100.0, 3)
        if total_paid > 0 else None
    )
    return {
        "annual_premium_rmb": non_equity_v2._round_half_up(annual_premium_rmb, 2),
        "pay_years": actual_pay,
        "hold_years": hold_n,
        "total_paid_rmb": non_equity_v2._round_half_up(total_paid, 2),
        "guaranteed_floor_rmb": non_equity_v2._round_half_up(guaranteed_floor, 2) if guaranteed_floor is not None else None,
        "status": "ok" if irr_pct is not None else "irr_unavailable",
        "guaranteed_irr_pct": annualized(guaranteed_floor),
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
    return (
        '<section class="calc-card" id="calc-pension-eet" data-calc="pension-eet" aria-label="个人养老金 EET 抵税精算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🧓 个人养老金与普通账户的税后终值比较</div>'
        '<div class="sec-sub">填入已扣除其他项目、尚未扣减本笔缴费的全年应纳税所得额，可跨档核算。留空假设整笔同档。只在本机计算。</div></div>'
        f"{verdict_badge}"
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-bracket">个税边际税档（综合所得）</label>'
        f'<select id="{p}-bracket" class="wcalc-input" data-peet-bracket="1">{_bracket_options_html(20)}</select></div>'
        + _field(p, "income", "缴费扣除前年应纳税所得额（元，选填）") +
        f'<div class="calc-field"><label for="{p}-contrib">年缴费额（元，上限 12,000）</label>'
        f'<input id="{p}-contrib" type="number" class="wcalc-input" data-peet-contrib="1" min="0" max="12000" step="1000" value="12000"></div>'
        f'<div class="calc-field"><label for="{p}-years">距退休锁定期（年）</label>'
        f'<input id="{p}-years" type="number" class="wcalc-input" data-peet-years="1" min="1" max="50" step="1" value="20"></div>'
        f'<div class="calc-field"><label for="{p}-ret">假设年化毛收益（%）</label>'
        f'<input id="{p}-ret" type="number" class="wcalc-input" data-peet-ret="1" min="0" max="15" step="0.5" value="4.0"></div>'
        f'<div class="calc-field"><label for="{p}-ysave">可选 Y 份额年费差（%，默认 0 不虚增）</label>'
        f'<input id="{p}-ysave" type="number" class="wcalc-input" data-peet-ysave="1" min="0" max="1.0" step="0.05" value="0.0"></div>'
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
    caps = non_equity_v2.CSRC_2026_SALES_FEE_CAPS
    type_opts = "".join(
        f'<option value="{escape(k)}"{" selected" if k == "equity" else ""}>'
        f'{escape(lbl)}（A ≤ {caps[k]["a_front_cap_pct"]:.2f}% / C ≤ {caps[k]["c_service_cap_pa_pct"]:.2f}%每年）</option>'
        for k, lbl in _FUND_TYPE_LABELS
    )
    be_txt = (
        "永不反超（C 类满 1 年免后续服务费）"
        if res["a_never_breaks_even_under_1yr_cap"]
        else f'{res["breakeven_days"]:.1f} 天'
    )
    winner_txt = "选 C 类更省" if res["cheaper_share"] == "C" else ("选 A 类更省" if res["cheaper_share"] == "A" else "两类打平")
    return (
        '<section class="calc-card" id="calc-fund-ac" data-calc="fund-ac" aria-label="2026 费改公募基金 A/C 类份额对比计算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">📐 2026 证监会费改 · 公募基金 A/C 类份额打平天数计算器</div>'
        '<div class="sec-sub">按已完成费改的普通场外个人份额举例。申购费按投入金额近似，服务费按净值不变估算。存量调整看公告，ETF、货币及同业存单基金等特殊份额另核合同。</div></div>'
        f'<span class="status-chip chip-ok">{escape(winner_txt)}（省 {_fmt_rmb(res["saving_rmb"])}）</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-type">基金大类（2026 费改上限）</label>'
        f'<select id="{p}-type" class="wcalc-input" data-fac-type="1">{type_opts}</select></div>'
        f'<div class="calc-field"><label for="{p}-afront">A 类实际申购费（%）</label>'
        f'<input id="{p}-afront" type="number" class="wcalc-input" data-fac-afront="1" min="0" max="3.0" step="0.05" value="0.80"></div>'
        f'<div class="calc-field"><label for="{p}-cserv">C 类年销售服务费（%）</label>'
        f'<input id="{p}-cserv" type="number" class="wcalc-input" data-fac-cserv="1" min="0" max="2.0" step="0.05" value="0.40"></div>'
        f'<div class="calc-field"><label for="{p}-days">预计持有天数（天）</label>'
        f'<input id="{p}-days" type="number" class="wcalc-input" data-fac-days="1" min="1" max="3650" step="1" value="365"></div>'
        f'<div class="calc-field"><label for="{p}-amount">投入金额（元）</label>'
        f'<input id="{p}-amount" type="number" class="wcalc-input" data-fac-amount="1" min="100" max="10000000" step="10000" value="100000"></div>'
        + _field(p, "redemption", "两类假设赎回金额（元，留空同投入）")
        + _field(p, "aexit", "该持有期 A 类合同赎回费率（%）", maximum=100)
        + _field(p, "cexit", "该持有期 C 类合同赎回费率（%）", maximum=100) +
        "</div>"
        '<div class="wcalc-extra-row">'
        '<label class="wcalc-check"><input type="checkbox" data-fac-direct="1">管理人自销（免申购及销售服务费）</label>'
        f'<label class="wcalc-check" for="{p}-cap1y">'
        f'<input id="{p}-cap1y" type="checkbox" data-fac-cap1y="1" checked> '
        '<strong>按持续持有超过一年停止收取服务费估算（按365天简化）</strong></label>'
        "</div>"
        '<div class="calc-note">普通份额不满7天、7至29天、30至179天赎回费下限分别为1.5%、1%、0.5%。个人持有指数或债券基金满7天可另约，须填合同费率。'
        '<a href="https://www.csrc.gov.cn/csrc/c101954/c7606091/content.shtml">证监会销售费用规定</a></div>'
        '<div class="calc-out" data-fac-out="1">'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>对比维度（默认：股票型法定上限 A 0.80% vs C 0.40%/年 · ¥10 万 · 365 天）</th><th class=\"num-cell\">数值</th><th>结论与实操提示</th></tr></thead>"
        "<tbody>"
        f'<tr><td>A 类预计申购费用</td><td class="num-cell"><strong>{_fmt_rmb_2(res["a_fee_rmb"])}</strong>（{res["a_fee_pct"]:.2f}%）</td><td>管理人自销免申购及销售服务费，代销按产品实际费率</td></tr>'
        f'<tr><td>C 类预计销售服务费</td><td class="num-cell val-pos"><strong>{_fmt_rmb_2(res["c_fee_rmb"])}</strong>（{res["c_fee_pct"]:.2f}%）</td><td>启用满 1 年封顶后累计最高 {res["c_max_cumulative_fee_pct"]:.2f}%</td></tr>'
        f'<tr><td>A/C 盈亏平衡天数</td><td class="num-cell"><strong>{escape(be_txt)}</strong></td><td>未封顶线性打平 {res["linear_uncapped_breakeven_days"]:.1f} 天；若 A 类费率为 0.15%，打平约 {disc_ref["breakeven_days"]:.1f} 天</td></tr>'
        "</tbody></table></div>"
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
    return (
        f'<section class="calc-card" id="calc-mortgage-tail" data-calc="mortgage-tail" data-default-yield="{default_yield_pct:.2f}" aria-label="房贷部分偿还与结清比较">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🏠 维持月供、部分提前还贷与全部结清</div>'
        '<div class="sec-sub">按等额本息、固定利率、剩余期数不变举例。按参照收益折现月供，逐年估算节税，比较与原计划的现值差。提前还款条件请查银行合同。</div></div>'
        f'<span class="status-chip chip-neutral">与维持原计划比较</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-rate">当前房贷年利率（%）</label>'
        f'<input id="{p}-rate" type="number" class="wcalc-input" data-mt-rate="1" min="0.5" max="10.0" step="0.05" value="3.05"></div>'
        f'<div class="calc-field"><label for="{p}-principal">剩余房贷本金（元）</label>'
        f'<input id="{p}-principal" type="number" class="wcalc-input" data-mt-principal="1" min="10000" max="20000000" step="10000" value="800000"></div>'
        f'<div class="calc-field"><label for="{p}-bracket">个税边际税档（综合所得）</label>'
        f'<select id="{p}-bracket" class="wcalc-input" data-mt-bracket="1">{_bracket_options_html(20)}</select></div>'
        f'<div class="calc-field"><label for="{p}-yield">参照收益（%，税后）</label>'
        f'<input id="{p}-yield" type="number" class="wcalc-input" data-mt-yield="1" min="0" max="15.0" step="0.05" value="{default_yield_pct:.2f}"></div>'
        + _field(p, "term", "剩余还款月数", 240, minimum=1, maximum=600, step=1)
        + _field(p, "months", "下月起剩余可扣月数（不含结清当月）", 12, maximum=240, step=1)
        + _field(p, "income", "扣本笔房贷前年应纳税所得额（元，选填）")
        + _field(p, "partial", "部分提前偿还本金（元）", 100000)
        + _field(p, "penalty", "按提前还款金额计违约金（%）", 0, maximum=100) +
        f'<div class="calc-field"><label for="{p}-share">本人适用扣除份额</label>'
        f'<select id="{p}-share" data-mt-share="1"><option value="100">100%</option><option value="50">50%（符合夫妻分别扣除条件）</option></select></div>'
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
    return (
        '<section class="calc-card" id="calc-insurance-irr" data-calc="insurance-irr" aria-label="储蓄型商业保险演示复利 IRR 计算器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🛡️ 储蓄型商业保险演示复利 IRR 与分红实现率拆解器</div>'
        '<div class="sec-sub">按年初缴费和年末一次退保计算内部收益率（IRR）。不适用于中途领取年金或其他给付的合同。分红不保证，压力测试须填保证现价。</div></div>'
        f'<span class="status-chip chip-neutral">演示复利 IRR {escape(irr_txt)}</span>'
        "</div>"
        '<div class="calc-grid">'
        f'<div class="calc-field"><label for="{p}-annual">年交保费（元）</label>'
        f'<input id="{p}-annual" type="number" class="wcalc-input" data-ins-annual="1" min="1000" max="5000000" step="5000" value="50000"></div>'
        f'<div class="calc-field"><label for="{p}-payyears">缴费年期（年）</label>'
        f'<input id="{p}-payyears" type="number" class="wcalc-input" data-ins-payyears="1" min="1" max="30" step="1" value="5"></div>'
        f'<div class="calc-field"><label for="{p}-holdyears">持有至第几年退保（年）</label>'
        f'<input id="{p}-holdyears" type="number" class="wcalc-input" data-ins-holdyears="1" min="1" max="60" step="1" value="20"></div>'
        f'<div class="calc-field"><label for="{p}-surrender">演示退保现金价值（元）</label>'
        f'<input id="{p}-surrender" type="number" class="wcalc-input" data-ins-surrender="1" min="0" max="50000000" step="10000" value="360000"></div>'
        f'<div class="calc-field"><label for="{p}-realize">分红实现率压测（%，保证产品填 100）</label>'
        f'<input id="{p}-realize" type="number" class="wcalc-input" data-ins-realize="1" min="0" max="150" step="5" value="100"></div>'
        f'<div class="calc-field"><label for="{p}-guaranteed">合同保证退保底线（元，选填）</label>'
        f'<input id="{p}-guaranteed" type="number" class="wcalc-input" data-ins-guaranteed="1" min="0" max="50000000" step="10000" value="" placeholder="查合同同年度现金价值表"></div>'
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
    return (
        '<section class="calc-card" id="calc-fx-deposit" data-calc="fx-deposit" aria-label="外币定存利差与购结汇点差打平计算器">'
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
        '<p class="guide-tool-desc">直连当日红绿灯与 50 万存保/6 万美元美股遗产税阈值，按四笔钱实时拆算金额（亦见上方本页试算）。</p>'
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
    "compute_fund_ac",
    "compute_fx_deposit",
    "compute_insurance_irr",
    "compute_mortgage_tail",
    "compute_pension_eet",
    "render_channel_calculator",
    "render_fund_ac_calculator",
    "render_fx_deposit_calculator",
    "render_guide_calculators_hub",
    "render_insurance_irr_calculator",
    "render_mortgage_tail_calculator",
    "render_pension_eet_calculator",
]

"""Interactive 3-Route & 7-Route Cross-Border Cost, Tax & Compliance Decision Tree."""

from __future__ import annotations

from html import escape
import math
from typing import Any, Sequence

if __package__ and "." in __package__:
    from ..gir_core.tax_rules import (
        HK_SOUTHBOUND_CGT_EXEMPT_UNTIL,
        HK_STOCK_STAMP_DUTY_PER_SIDE,
        MRF_BANNED_CODES,
        MRF_CGT_EXEMPT_UNTIL,
        MRF_DIVIDEND_IIT_RATE,
        MRF_MAINLAND_SALES_CAP_PCT,
        MRF_WARNING_CODES,
        QDII_ETF_PREMIUM_HARD_WARN_PCT,
        SAFE_ANNUAL_FACILITATION_QUOTA_USD,
        SAFE_FACILITATION_QUOTA_NOTICE_ZH,
        US_ESTATE_TAX_NRA_THRESHOLD_USD,
        WMC_2_CLOSED_LOOP_QUOTA_RMB,
        resolve_hk_dividend_tax,
        simulate_crs_annual_loss_asymmetry,
        us_direct_equity_dividend_tax,
        us_ptp_1446f_warning,
    )
else:
    from gir_core.tax_rules import (
        HK_SOUTHBOUND_CGT_EXEMPT_UNTIL,
        HK_STOCK_STAMP_DUTY_PER_SIDE,
        MRF_BANNED_CODES,
        MRF_CGT_EXEMPT_UNTIL,
        MRF_DIVIDEND_IIT_RATE,
        MRF_MAINLAND_SALES_CAP_PCT,
        MRF_WARNING_CODES,
        QDII_ETF_PREMIUM_HARD_WARN_PCT,
        SAFE_ANNUAL_FACILITATION_QUOTA_USD,
        SAFE_FACILITATION_QUOTA_NOTICE_ZH,
        US_ESTATE_TAX_NRA_THRESHOLD_USD,
        WMC_2_CLOSED_LOOP_QUOTA_RMB,
        resolve_hk_dividend_tax,
        simulate_crs_annual_loss_asymmetry,
        us_direct_equity_dividend_tax,
        us_ptp_1446f_warning,
    )


def compute_three_route_comparison(
    *,
    principal_wan: float = 50.0,
    years: int = 10,
    gross_return_pct: float = 8.0,
    div_yield_pct: float = 1.4,
    qdii_premium_pct: float = 2.0,
    us_wht_pct: float = 10.0,
    crs_china_iit: bool = True,
    cn_creditable_pct: float | None = None,
    treaty_eligible: bool = True,
    ucits_mode: str = "acc",
    qdii_sub_fee_pct: float = 0.0,
    fx_roundtrip_pct: float = 0.60,
    wire_roundtrip_rmb: float = 600.0,
) -> list[dict[str, Any]]:
    """Mirror the client-side 3-route cross-border simulator for deterministic verification.

    Models:
    - China tax-resident CRS 20% offshore capital gains tax (CGT) on exit (default ON)
    - +10% China dividend IIT top-up on US ETFs (10% US WHT credited + 10% CN top-up = 20% total)
    - Irish UCITS Accumulating (15% internal US->IE WHT, 20% CGT deferred to exit) vs
      Distributing (1 - 0.85 * 0.80 = 32% effective dividend tax under China IIT, + 20% CGT on appreciation)
    - Onshore QDII 0% CGT (2026 CSRC 0% direct purchase fee option vs 0.12% third-party)
    - Round-trip FX spread + round-trip bank wire fee on offshore routes
    """
    principal = max(1.0, float(principal_wan)) * 10000.0
    yrs = max(1, min(30, int(round(years))))
    gross_ret = max(0.0, float(gross_return_pct)) / 100.0
    div_y = max(0.0, float(div_yield_pct)) / 100.0
    qdii_prem = max(0.0, float(qdii_premium_pct)) / 100.0
    us_wht = max(0.0, float(us_wht_pct)) / 100.0
    qdii_sub_fee = max(0.0, float(qdii_sub_fee_pct)) / 100.0
    fx_one_way = max(0.0, float(fx_roundtrip_pct)) / 200.0
    wire_one_way = max(0.0, float(wire_roundtrip_rmb)) / 2.0
    is_dist_ucits = str(ucits_mode or "acc").strip().lower() == "dist"

    cgt_rate = 0.20 if crs_china_iit else 0.0
    us_tax = us_direct_equity_dividend_tax(has_w8ben_cn_treaty=treaty_eligible, actual_wht_pct=us_wht_pct,
                                           cn_creditable_pct=cn_creditable_pct)
    pending = crs_china_iit and us_tax["cn_dividend_iit_topup_pct"] is None
    us_cn_topup = (us_tax["cn_dividend_iit_topup_pct"] or 0) / 100 if crs_china_iit else 0.0
    us_div_eff = us_wht + us_cn_topup
    ucits_div_eff = (1.0 - 0.85 * 0.80) if (crs_china_iit and is_dist_ucits) else 0.15

    specs = [
        {
            "id": "qdii_otc",
            "entry_drag": qdii_sub_fee,
            "exit_fx": 0.0,
            "wire_in": 0.0,
            "wire_out": 0.0,
            "annual_fee": 0.0065,
            "div_tax_rate": 0.10,
            "accumulating": True,
            "cgt_rate": 0.0,
        },
        {
            "id": "qdii_exch",
            "entry_drag": qdii_prem + 0.0005,
            "exit_fx": 0.0,
            "wire_in": 0.0,
            "wire_out": 0.0,
            "annual_fee": 0.0065,
            "div_tax_rate": 0.10,
            "accumulating": True,
            "cgt_rate": 0.0,
        },
        {
            "id": "us_etf",
            "entry_drag": fx_one_way,
            "exit_fx": fx_one_way,
            "wire_in": wire_one_way,
            "wire_out": wire_one_way,
            "annual_fee": 0.0003,
            "div_tax_rate": us_div_eff,
            "accumulating": False,
            "cgt_rate": cgt_rate,
        },
        {
            "id": "ucits",
            "entry_drag": fx_one_way,
            "exit_fx": fx_one_way,
            "wire_in": wire_one_way,
            "wire_out": wire_one_way,
            "annual_fee": 0.0007,
            "div_tax_rate": ucits_div_eff,
            "accumulating": not is_dist_ucits,
            "cgt_rate": cgt_rate,
        },
    ]

    out: list[dict[str, Any]] = []
    for sp in specs:
        if sp["id"] == "us_etf" and pending:
            out.append({"id": sp["id"], "final_val": None, "eff_cagr_pct": None, "cgt_paid": None,
                        "effective_div_tax_pct": None, "annual_fee_pct": sp["annual_fee"] * 100,
                        "tax_credit_pending": True})
            continue
        cap = max(0.0, (principal - sp["wire_in"]) / (1.0 + sp["entry_drag"]))
        basis = cap
        price_ret = max(-0.5, gross_ret - div_y - sp["annual_fee"])
        for _ in range(yrs):
            div_net = cap * div_y * (1.0 - sp["div_tax_rate"])
            cap = cap * (1.0 + price_ret) + div_net
            if not sp["accumulating"]:
                basis += div_net
        taxable_gain = max(0.0, cap - basis)
        cgt_paid = taxable_gain * sp["cgt_rate"]
        after_cgt = cap - cgt_paid
        final_val = max(0.0, after_cgt * (1.0 - sp["exit_fx"]) - sp["wire_out"])
        eff_cagr = ((final_val / principal) ** (1.0 / yrs) - 1.0) * 100.0 if final_val > 0 else -100.0
        blocked_premium = sp["id"] == "qdii_exch" and qdii_prem >= 0.02
        out.append(
            {
                "id": sp["id"],
                "final_val": final_val,
                "cgt_paid": cgt_paid,
                "eff_cagr_pct": eff_cagr,
                "effective_div_tax_pct": round(sp["div_tax_rate"] * 100.0, 2),
                "annual_fee_pct": round(sp["annual_fee"] * 100.0, 2),
                "blocked_premium": blocked_premium,
            }
        )
    eligible_vals = [
        r["final_val"]
        for r in out
        if r.get("final_val") is not None and not r.get("tax_credit_pending") and not r.get("blocked_premium")
    ]
    best_val = max(eligible_vals) if eligible_vals else None
    for r in out:
        r["is_best"] = bool(
            not pending
            and best_val is not None
            and r.get("final_val") is not None
            and not r.get("tax_credit_pending")
            and not r.get("blocked_premium")
            and abs(r["final_val"] - best_val) < 1.0
        )
    return out


def render_three_route_comparator(*, compact: bool = False, usd_cny: float | None = None, fx_observation: str = "") -> str:
    """Render pure client-side 3-route cross-border total cost, CRS China IIT & estate-tax comparator."""
    fx_val = str(usd_cny) if usd_cny and usd_cny > 0 and fx_observation else ""
    subtitle = (
        "对比境内 QDII（场内与场外分算）、离岸美籍 ETF（如 VOO/QQQ）与爱尔兰 UCITS（如 CSPX/VUSD）在境外所得个税情景、美股股息补税、爱尔兰累积/派息份额、2026 费改直销 0 申购费、往返汇兑电汇摩擦与遗产申报条件下的模拟终值差异（纯本地测算零上传）"
    )
    compact_cls = " route3-compact" if compact else ""
    return (
        f'<section class="route3-card{compact_cls}" id="sec-three-route-calc" data-route3-calc="1" data-usd-cny="{fx_val}" data-fx-observation="{escape(fx_observation, quote=True)}" aria-label="全球跨境投资三路线成本与税负对比器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🌍 全球跨境三路线费用与税负对比器（QDII vs 美籍 ETF vs 爱尔兰 UCITS）</div>'
        f'<div class="sec-sub">{subtitle}</div></div>'
        "</div>"
        '<div class="route3-controls" style="align-items:end;">'
        '<label class="route3-field"><span>投入本金（万元人民币）</span>'
        '<input type="number" class="wcalc-input" data-r3-amt="1" min="1" max="5000" step="5" value="50"></label>'
        '<label class="route3-field"><span>计划持有年限（年）</span>'
        '<input type="number" class="wcalc-input" data-r3-years="1" min="1" max="30" step="1" value="10"></label>'
        '<label class="route3-field"><span>标的年化总回报（%）</span>'
        '<input type="number" class="wcalc-input" data-r3-ret="1" min="0" max="20" step="0.5" value="8.0"></label>'
        '<label class="route3-field"><span>标的年化股息率（%）</span>'
        '<input type="number" class="wcalc-input" data-r3-div="1" min="0" max="10" step="0.1" value="1.4"></label>'
        '<label class="route3-field"><span>QDII 场内买入溢价（%）</span>'
        '<input type="number" class="wcalc-input" data-r3-prem="1" min="0" step="any" value="2.0"></label>'
        '<label class="route3-field"><span title="QDII 场外申购费（2026 费改）">QDII 场外申购费</span>'
        '<select class="wcalc-input" data-r3-qdiifee="1">'
        '<option value="0" selected>0.00% 费改直销</option>'
        '<option value="0.12">0.12% 代销示例</option>'
        "</select></label>"
        '<label class="route3-field"><span>美籍股息预扣税口径</span>'
        '<select class="wcalc-input" data-r3-ustax="1">'
        '<option value="10" selected>10% 中美协定</option>'
        '<option value="30">30% 超扣待核</option>'
        '<option value="non_treaty">30% 非协定</option>'
        "</select></label>"
        '<label class="route3-field"><span title="预扣30%时已核可抵免额占毛股息比例（%，留空待核）">预扣30%可抵免（%）</span>'
        '<input type="number" class="wcalc-input" data-r3-credit="1" min="0" max="20" step="any" placeholder="留空待核"></label>'
        '<label class="route3-field"><span title="爱尔兰 UCITS 份额类型">爱尔兰 UCITS 份额</span>'
        '<select class="wcalc-input" data-r3-ucits-mode="1">'
        '<option value="acc" selected>累积 Acc 15%税</option>'
        '<option value="dist">派息 Dist 32%税</option>'
        "</select></label>"
        '<label class="route3-field"><span>离岸往返汇兑点差（%）</span>'
        '<input type="number" class="wcalc-input" data-r3-fxrt="1" min="0" max="5" step="0.1" value="0.60"></label>'
        '<label class="route3-field"><span>离岸往返电汇费（元）</span>'
        '<input type="number" class="wcalc-input" data-r3-wire="1" min="0" max="5000" step="100" value="600"></label>'
        "</div>"
        '<div class="wcalc-extra-row" style="margin-top:8px;">'
        '<label class="wcalc-check"><input type="checkbox" data-r3-crs="1" checked> '
        '<strong>按中国税收居民情景计入境外财产转让个税与股息补税（取消后仅扣费用和境外预扣）</strong></label>'
        "</div>"
        '<div class="route3-results" data-r3-results="1"></div>'
        '<div class="sec-sub" style="margin-top:8px;" data-r3-note="1">'
        "假设已具备合规渠道与资金。<strong>购汇额度澄清：</strong>人民币申购人民币份额 QDII 不占用个人 5 万美元购汇额度，仅新购汇申购美元份额时占用（且个人便利化购汇额度不得用于直接境外证券投资）。境内 QDII 个人买卖暂免资本利得个税，按主流宽基管理+托管费 0.65%/年计（场外直销可选 2026 费改 0% 申购费零溢价，场内按所填溢价折损）；"
        "离岸美籍 ETF（如 VOO/QQQ）按示例年费 0.03% + 往返汇兑与电汇成本计，默认情景按中美协定 10% 美方预扣抵免后补缴 10%（合计 20% 股息税）+ 退出时按 20% 计征境外财产转让个税，且非美国公民/非美国住所者适用 6 万美元美国所在地资产遗产申报条件；"
        "爱尔兰 UCITS（如 CSPX/VUSD）按示例年费 0.07% 计：累积型（Acc）在基金内扣 15% 美爱股息预扣税、退出时递延按 20% 计征财产转让税，派息型（Dist）爱尔兰端零预扣无法抵免、中国居民收息再扣 20%（有效股息税 1 - 0.85×0.80 = 32%）。"
        '<div style="margin-top:6px;color:var(--st-red-txt,#b91c1c);">'
        "<strong>CRS 境外补税三大实操提醒：</strong>"
        "① <strong>人民币汇兑损益税负</strong>：境外所得按人民币折算计税，外币盈利叠加人民币贬值产生的汇兑收益同样计入应纳税所得额；"
        "② <strong>缺 IRS 1042-S 变 30% 双重征税</strong>：按来源国与完税凭证核定抵免，若缺少境外券商出具的 IRS Form 1042-S 等完税证明，美方已预扣的 10% 股息税可能无法抵免、叠加境内 20% 补税演变为 30% 双重征税（协定外超扣亦不能直接抵免，境外退税另核）；"
        "③ <strong>每日万五滞纳金</strong>：未按期办理境外所得年度汇算清缴补税的，自滞纳税款之日起按日加收滞纳税款万分之五（0.05%/日，折合年化 18.25%）滞纳金。"
        '<a href="https://www.chinatax.gov.cn/chinatax/n810214/n810641/n2985871/n2985888/n2985983/c5143075/content.html">境外抵免规则</a>。'
        '美国公开交易合伙企业（PTP，如 USO / UNG / DBC）适用第1446(f)条且没有适用例外时，经纪商一般按转让实现总额预扣10%。另查当期合格通知。'
        '<a href="https://www.irs.gov/publications/p515">美国国税局预扣说明</a>。'
        '遗产申报需合并死亡时全部美国所在地资产及调整后应税赠与，资产示例只作参考。'
        '<a href="https://www.irs.gov/individuals/international-taxpayers/some-nonresidents-with-us-assets-must-file-estate-tax-returns">IRS 遗产申报条件</a></div>'
        "</div>"
        "</section>"
    )


def compute_qdii_queue_opportunity_cost(
    *,
    principal_rmb: float,
    daily_limit_rmb: float | None,
    years: int = 10,
    gross_return_pct: float = 8.0,
    div_yield_pct: float = 1.4,
    annual_fee_pct: float = 0.65,
    div_tax_rate: float = 0.10,
    sub_fee_pct: float = 0.0,
    idle_cash_yield_pct: float = 1.5,
    trading_days_per_year: int = 252,
) -> dict[str, Any]:
    """Quantify OTC QDII daily purchase-limit queue opportunity cost vs immediate lump-sum deployment."""
    principal = max(0.0, float(principal_rmb))
    yrs = max(1, min(30, int(round(years))))
    sub_fee = max(0.0, float(sub_fee_pct)) / 100.0
    gross_ret = max(0.0, float(gross_return_pct)) / 100.0
    div_y = max(0.0, float(div_yield_pct)) / 100.0
    ann_fee = max(0.0, float(annual_fee_pct)) / 100.0
    idle_r = max(0.0, float(idle_cash_yield_pct)) / 100.0
    tdpy = max(1, int(trading_days_per_year))

    price_ret = max(-0.5, gross_ret - div_y - ann_fee)
    qdii_growth_1y = max(1e-6, 1.0 + price_ret + div_y * (1.0 - div_tax_rate))
    net_start = principal / (1.0 + sub_fee)
    lump_sum_final = net_start * (qdii_growth_1y ** yrs)

    if daily_limit_rmb is not None and daily_limit_rmb <= 0.0:
        idle_final = principal * ((1.0 + idle_r) ** yrs)
        opp_cost = max(0.0, lump_sum_final - idle_final)
        opp_pct = (opp_cost / lump_sum_final * 100.0) if lump_sum_final > 0 else 0.0
        return {
            "queue_days": None,
            "avg_wait_trading_days": round(float(yrs * tdpy), 2),
            "avg_wait_years": round(float(yrs), 4),
            "lump_sum_final_rmb": round(lump_sum_final, 2),
            "queued_final_rmb": round(idle_final, 2),
            "opportunity_cost_rmb": round(opp_cost, 2),
            "opportunity_cost_pct": round(opp_pct, 3),
            "paused": True,
        }

    if daily_limit_rmb is None or daily_limit_rmb >= principal:
        return {
            "queue_days": 1,
            "avg_wait_trading_days": 0.0,
            "avg_wait_years": 0.0,
            "lump_sum_final_rmb": round(lump_sum_final, 2),
            "queued_final_rmb": round(lump_sum_final, 2),
            "opportunity_cost_rmb": 0.0,
            "opportunity_cost_pct": 0.0,
            "paused": False,
        }

    limit = float(daily_limit_rmb)
    full_days = int(principal // limit)
    rem = principal - full_days * limit
    queue_days = full_days + (1 if rem > 1e-9 else 0)
    max_deploy_days = int(round(yrs * tdpy))
    if queue_days > max_deploy_days:
        deployed_principal = min(principal, float(max_deploy_days) * limit)
        undeployed_principal = max(0.0, principal - deployed_principal)
        deployed_wait_years = float(yrs) / 2.0
        deployed_hold_years = float(yrs) - deployed_wait_years
        deployed_final = (
            (deployed_principal / (1.0 + sub_fee))
            * ((1.0 + idle_r) ** deployed_wait_years)
            * (qdii_growth_1y ** deployed_hold_years)
        )
        undeployed_final = undeployed_principal * ((1.0 + idle_r) ** yrs)
        queued_final = deployed_final + undeployed_final
        avg_wait_years = (
            (deployed_principal * deployed_wait_years + undeployed_principal * float(yrs)) / principal
            if principal > 0
            else 0.0
        )
        weighted_wait_days = avg_wait_years * float(tdpy)
    else:
        # Exact tranche-weighted waiting days (tranche 0 deploys on day 0, tranche d on day d)
        weighted_wait_days = (
            ((full_days * (full_days - 1) / 2.0) * limit + full_days * rem) / principal
            if principal > 0
            else 0.0
        )
        avg_wait_years = min(float(yrs), weighted_wait_days / float(tdpy))
        deployed_years = max(0.0, float(yrs) - avg_wait_years)
        queued_final = net_start * ((1.0 + idle_r) ** avg_wait_years) * (qdii_growth_1y ** deployed_years)
    opp_cost = max(0.0, lump_sum_final - queued_final)
    opp_pct = (opp_cost / lump_sum_final * 100.0) if lump_sum_final > 0 else 0.0
    return {
        "queue_days": queue_days,
        "avg_wait_trading_days": round(weighted_wait_days, 2),
        "avg_wait_years": round(avg_wait_years, 4),
        "lump_sum_final_rmb": round(lump_sum_final, 2),
        "queued_final_rmb": round(queued_final, 2),
        "opportunity_cost_rmb": round(opp_cost, 2),
        "opportunity_cost_pct": round(opp_pct, 3),
        "paused": False,
    }


def compute_seven_route_comparison(
    *,
    principal_wan: float = 50.0,
    years: int = 10,
    gross_return_pct: float = 8.0,
    div_yield_pct: float = 1.4,
    qdii_premium_pct: float = 2.0,
    qdii_sub_fee_pct: float = 0.0,
    qdii_daily_limit_rmb: float | None = None,
    idle_cash_yield_pct: float = 1.5,
    hk_tax_domicile: str = "H_20%",
    stock_connect_is_etf: bool = False,
    stock_connect_fx_rt_pct: float = 0.30,
    mrf_annual_fee_pct: float = 1.20,
    mrf_sub_fee_pct: float = 0.15,
    mrf_code: str | None = None,
    wmc_annual_fee_pct: float = 0.85,
    wmc_fx_rt_pct: float = 0.30,
    gba_eligible: bool = True,
    us_wht_pct: float = 10.0,
    crs_china_iit: bool = True,
    cn_creditable_pct: float | None = None,
    treaty_eligible: bool = True,
    ucits_mode: str = "acc",
    fx_roundtrip_pct: float = 0.60,
    wire_roundtrip_rmb: float = 600.0,
    usd_cny: float | None = 7.20,
    us_ticker: str | None = None,
    annual_returns_pct: Sequence[float] | None = None,
) -> dict[str, Any]:
    """7-Route Cross-Border Tax & Compliance Decision Tree (100% parity with JS GIRCalculators.sevenRouteComparison).

    Covers all 7 canonical routes:
      1. `qdii_otc`: OTC QDII fund (includes daily purchase-limit queue opportunity cost drag)
      2. `qdii_etf`: On-exchange QDII ETF (`>= 2%` premium hard warning & exclusion from best route)
      3. `stock_connect`: HK Stock Connect (CGT-exempt through `2027-12-31`, 20%/28% dividend WHT per `tax_rules`)
      4. `mrf`: Mutual Recognition of Funds (80% mainland sales cap, CGT-exempt through `2027-12-31`, 20% div tax,
         bans `968118`, warns `968001`)
      5. `wmc_2`: Wealth Management Connect 2.0 (¥3M closed-loop quota, GBA eligibility note)
      6. `us_etf`: Offshore US-domiciled ETF (20% CRS CGT, 10% treaty WHT + CN top-up, $60k NRA estate cliff + §1446(f) PTP warning)
      7. `ucits_ie`: Ireland-domiciled UCITS ETF (Acc 15% vs Dist 32% div tax under CRS, no US estate cliff, 20% exit CGT)
    """
    principal = max(1.0, float(principal_wan)) * 10000.0
    yrs = max(1, min(30, int(round(years))))
    gross_ret = max(0.0, float(gross_return_pct)) / 100.0
    div_y = max(0.0, float(div_yield_pct)) / 100.0
    qdii_prem = max(0.0, float(qdii_premium_pct)) / 100.0
    qdii_sub_fee = max(0.0, float(qdii_sub_fee_pct)) / 100.0
    sc_fx_one_way = max(0.0, float(stock_connect_fx_rt_pct)) / 200.0
    sc_stamp_one_way = 0.0 if stock_connect_is_etf else HK_STOCK_STAMP_DUTY_PER_SIDE
    sc_ann_fee = 0.0050 if stock_connect_is_etf else 0.0
    tau_sb, _, _ = resolve_hk_dividend_tax(hk_tax_domicile, southbound_eligible=True)
    sc_div_tax = round(1.0 - (tau_sb if tau_sb is not None else 0.80), 6)

    mrf_ann_fee = max(0.0, float(mrf_annual_fee_pct)) / 100.0
    mrf_sub_fee = max(0.0, float(mrf_sub_fee_pct)) / 100.0
    mrf_code_norm = str(mrf_code or "").strip().upper()
    mrf_banned = mrf_code_norm in MRF_BANNED_CODES
    mrf_warned = mrf_code_norm in MRF_WARNING_CODES

    wmc_ann_fee = max(0.0, float(wmc_annual_fee_pct)) / 100.0
    wmc_fx_one_way = max(0.0, float(wmc_fx_rt_pct)) / 200.0
    wmc_exceeds_quota = principal > float(WMC_2_CLOSED_LOOP_QUOTA_RMB)

    us_wht = max(0.0, float(us_wht_pct)) / 100.0
    fx_one_way = max(0.0, float(fx_roundtrip_pct)) / 200.0
    wire_one_way = max(0.0, float(wire_roundtrip_rmb)) / 2.0
    is_dist_ucits = str(ucits_mode or "acc").strip().lower() == "dist"

    cgt_rate = 0.20 if crs_china_iit else 0.0
    us_tax = us_direct_equity_dividend_tax(
        has_w8ben_cn_treaty=treaty_eligible,
        actual_wht_pct=us_wht_pct,
        cn_creditable_pct=cn_creditable_pct,
    )
    us_credit_pending = crs_china_iit and us_tax["cn_dividend_iit_topup_pct"] is None
    us_cn_topup = (us_tax["cn_dividend_iit_topup_pct"] or 0.0) / 100.0 if crs_china_iit else 0.0
    us_div_eff = us_wht + us_cn_topup
    ucits_div_eff = (1.0 - 0.85 * 0.80) if (crs_china_iit and is_dist_ucits) else 0.15

    ptp_specific = us_ptp_1446f_warning(us_ticker) if us_ticker else None
    queue_info = compute_qdii_queue_opportunity_cost(
        principal_rmb=principal,
        daily_limit_rmb=qdii_daily_limit_rmb,
        years=yrs,
        gross_return_pct=gross_return_pct,
        div_yield_pct=div_yield_pct,
        annual_fee_pct=0.65,
        div_tax_rate=0.10,
        sub_fee_pct=qdii_sub_fee_pct,
        idle_cash_yield_pct=idle_cash_yield_pct,
    )

    def _sim_standard(
        *,
        entry_drag: float,
        exit_drag: float,
        wire_in: float,
        wire_out: float,
        annual_fee: float,
        div_tax_rate: float,
        accumulating: bool,
        route_cgt_rate: float,
    ) -> tuple[float, float, float, float]:
        cap = max(0.0, (principal - wire_in) / (1.0 + entry_drag))
        basis = cap
        price_ret = max(-0.5, gross_ret - div_y - annual_fee)
        for _ in range(yrs):
            div_net = cap * div_y * (1.0 - div_tax_rate)
            cap = cap * (1.0 + price_ret) + div_net
            if not accumulating:
                basis += div_net
        taxable_gain = max(0.0, cap - basis)
        cgt_paid = taxable_gain * route_cgt_rate
        after_cgt = cap - cgt_paid
        final_val = max(0.0, after_cgt * (1.0 - exit_drag) - wire_out)
        eff_cagr = ((final_val / principal) ** (1.0 / yrs) - 1.0) * 100.0 if final_val > 0 else -100.0
        return final_val, cgt_paid, eff_cagr, cap

    routes: list[dict[str, Any]] = []

    # 1. qdii_otc
    otc_final = queue_info["queued_final_rmb"]
    otc_cagr = ((otc_final / principal) ** (1.0 / yrs) - 1.0) * 100.0 if otc_final > 0 else -100.0
    otc_paused = bool(queue_info["paused"])
    otc_warnings: list[str] = []
    if otc_paused:
        otc_warnings.append("场外申购暂停（限额为 0），当前无法买入。")
    elif queue_info["queue_days"] > 1:
        otc_warnings.append(
            f"单日限购 ¥{float(qdii_daily_limit_rmb):,.0f}，需排队 {queue_info['queue_days']} 个交易日，"
            f"资金滞留机会成本约 ¥{queue_info['opportunity_cost_rmb']:,.2f}（{queue_info['opportunity_cost_pct']:.2f}%）。"
        )
    routes.append(
        {
            "id": "qdii_otc",
            "name_zh": "境内场外 QDII 基金（零溢价）",
            "final_val": round(otc_final, 2),
            "cgt_paid": 0.0,
            "eff_cagr_pct": round(otc_cagr, 4),
            "effective_div_tax_pct": 10.0,
            "annual_fee_pct": 0.65,
            "blocked_premium": False,
            "blocked_compliance": otc_paused,
            "queue_days": queue_info["queue_days"],
            "queue_opportunity_cost_rmb": queue_info["opportunity_cost_rmb"],
            "queue_opportunity_cost_pct": queue_info["opportunity_cost_pct"],
            "us_estate_tax_applies": False,
            "warnings_zh": otc_warnings,
        }
    )

    # 2. qdii_etf
    etf_final, etf_cgt, etf_cagr, _ = _sim_standard(
        entry_drag=qdii_prem + 0.0005,
        exit_drag=0.0,
        wire_in=0.0,
        wire_out=0.0,
        annual_fee=0.0065,
        div_tax_rate=0.10,
        accumulating=True,
        route_cgt_rate=0.0,
    )
    etf_blocked_prem = qdii_prem >= (QDII_ETF_PREMIUM_HARD_WARN_PCT / 100.0)
    etf_warnings = (
        [f"场内溢价 {qdii_premium_pct:.2f}% 达到或超过 {QDII_ETF_PREMIUM_HARD_WARN_PCT:.0f}% 回避红线，排除出最优路线。"]
        if etf_blocked_prem
        else []
    )
    routes.append(
        {
            "id": "qdii_etf",
            "name_zh": "境内场内 QDII ETF",
            "final_val": round(etf_final, 2),
            "cgt_paid": round(etf_cgt, 2),
            "eff_cagr_pct": round(etf_cagr, 4),
            "effective_div_tax_pct": 10.0,
            "annual_fee_pct": 0.65,
            "blocked_premium": etf_blocked_prem,
            "blocked_compliance": False,
            "premium_hard_warn_pct": QDII_ETF_PREMIUM_HARD_WARN_PCT,
            "us_estate_tax_applies": False,
            "warnings_zh": etf_warnings,
        }
    )

    # 3. stock_connect
    sc_final, sc_cgt, sc_cagr, _ = _sim_standard(
        entry_drag=sc_fx_one_way + sc_stamp_one_way,
        exit_drag=sc_fx_one_way + sc_stamp_one_way,
        wire_in=0.0,
        wire_out=0.0,
        annual_fee=sc_ann_fee,
        div_tax_rate=sc_div_tax,
        accumulating=False,
        route_cgt_rate=0.0,
    )
    routes.append(
        {
            "id": "stock_connect",
            "name_zh": "港股通（沪港通/深港通）",
            "final_val": round(sc_final, 2),
            "cgt_paid": round(sc_cgt, 2),
            "eff_cagr_pct": round(sc_cagr, 4),
            "effective_div_tax_pct": round(sc_div_tax * 100.0, 2),
            "annual_fee_pct": round(sc_ann_fee * 100.0, 2),
            "hk_tax_domicile": hk_tax_domicile,
            "cgt_exempt_until": HK_SOUTHBOUND_CGT_EXEMPT_UNTIL,
            "blocked_premium": False,
            "blocked_compliance": False,
            "us_estate_tax_applies": False,
            "warnings_zh": (
                [f"标的属红筹 28% 股息税口径（10%企税+20%红利税）；差价个税暂免至 {HK_SOUTHBOUND_CGT_EXEMPT_UNTIL}。"]
                if hk_tax_domicile == "RED_28%"
                else [f"差价个税暂免至 {HK_SOUTHBOUND_CGT_EXEMPT_UNTIL}，H股/常规港股通红利税按 {sc_div_tax * 100:.0f}% 计提。"]
            ),
        }
    )

    # 4. mrf
    mrf_final, mrf_cgt, mrf_cagr, _ = _sim_standard(
        entry_drag=mrf_sub_fee,
        exit_drag=0.0,
        wire_in=0.0,
        wire_out=0.0,
        annual_fee=mrf_ann_fee,
        div_tax_rate=MRF_DIVIDEND_IIT_RATE,
        accumulating=False,
        route_cgt_rate=0.0,
    )
    mrf_warnings: list[str] = [
        f"内地销售占比上限 {MRF_MAINLAND_SALES_CAP_PCT:.0f}%，差价暂免个税至 {MRF_CGT_EXEMPT_UNTIL}，分红代扣 20% 个税。"
    ]
    if mrf_banned:
        mrf_warnings.append(f"标的 {mrf_code_norm} 属合规禁用清单（严禁配置 968118），已阻断。")
    if mrf_warned:
        mrf_warnings.append(f"标的 {mrf_code_norm} 属重点警示清单（核查 968001 费率与限额风险）。")
    routes.append(
        {
            "id": "mrf",
            "name_zh": "香港互认基金（MRF）",
            "final_val": round(mrf_final, 2),
            "cgt_paid": round(mrf_cgt, 2),
            "eff_cagr_pct": round(mrf_cagr, 4),
            "effective_div_tax_pct": round(MRF_DIVIDEND_IIT_RATE * 100.0, 2),
            "annual_fee_pct": round(mrf_ann_fee * 100.0, 2),
            "mainland_sales_cap_pct": MRF_MAINLAND_SALES_CAP_PCT,
            "cgt_exempt_until": MRF_CGT_EXEMPT_UNTIL,
            "banned_codes": sorted(MRF_BANNED_CODES),
            "warning_codes": sorted(MRF_WARNING_CODES),
            "blocked_premium": False,
            "blocked_compliance": mrf_banned,
            "us_estate_tax_applies": False,
            "warnings_zh": mrf_warnings,
        }
    )

    # 5. wmc_2
    wmc_final, wmc_cgt, wmc_cagr, _ = _sim_standard(
        entry_drag=wmc_fx_one_way,
        exit_drag=wmc_fx_one_way,
        wire_in=0.0,
        wire_out=0.0,
        annual_fee=wmc_ann_fee,
        div_tax_rate=0.15,
        accumulating=True,
        route_cgt_rate=0.0,
    )
    wmc_warnings: list[str] = [
        f"仅限粤港澳大湾区内地九市合资格投资者，个人闭环总额度上限 ¥{WMC_2_CLOSED_LOOP_QUOTA_RMB:,}。"
    ]
    if not gba_eligible:
        wmc_warnings.append("当前未满足大湾区户籍/社保/个税资格条件，不可选用。")
    if wmc_exceeds_quota:
        wmc_warnings.append(
            f"投入本金 ¥{principal:,.0f} 超出跨境理财通 2.0 个人闭环额度 ¥{WMC_2_CLOSED_LOOP_QUOTA_RMB:,}。"
        )
    routes.append(
        {
            "id": "wmc_2",
            "name_zh": "跨境理财通 2.0（大湾区闭环）",
            "final_val": round(wmc_final, 2),
            "cgt_paid": round(wmc_cgt, 2),
            "eff_cagr_pct": round(wmc_cagr, 4),
            "effective_div_tax_pct": 15.0,
            "annual_fee_pct": round(wmc_ann_fee * 100.0, 2),
            "closed_loop_quota_rmb": WMC_2_CLOSED_LOOP_QUOTA_RMB,
            "exceeds_quota": wmc_exceeds_quota,
            "gba_eligible": bool(gba_eligible),
            "blocked_premium": False,
            "blocked_compliance": (not gba_eligible) or wmc_exceeds_quota,
            "us_estate_tax_applies": False,
            "warnings_zh": wmc_warnings,
        }
    )

    # 6. us_etf
    if us_credit_pending:
        us_route: dict[str, Any] = {
            "id": "us_etf",
            "name_zh": "离岸美籍 ETF（如 VOO / QQQ）",
            "final_val": None,
            "cgt_paid": None,
            "eff_cagr_pct": None,
            "effective_div_tax_pct": None,
            "annual_fee_pct": 0.03,
            "tax_credit_pending": True,
            "blocked_premium": False,
            "blocked_compliance": False,
            "us_estate_tax_applies": True,
            "us_estate_tax_threshold_usd": US_ESTATE_TAX_NRA_THRESHOLD_USD,
            "estate_cliff_exceeded": None,
            "ptp_1446f_warning": ptp_specific or {
                "is_ptp_1446f": False,
                "gross_proceeds_wht_pct": 10.0,
                "warning_zh": "美国商品 PTP（如 USO/UNG/DBC/DBO/GSG）适用 IRS 第 1446(f) 条，卖出按成交总额预扣 10%，须彻底规避。",
            },
            "warnings_zh": ["境外预扣抵免额度待核，暂不计入终值排序。"],
        }
    else:
        us_final, us_cgt, us_cagr, us_gross_cap = _sim_standard(
            entry_drag=fx_one_way,
            exit_drag=fx_one_way,
            wire_in=wire_one_way,
            wire_out=wire_one_way,
            annual_fee=0.0003,
            div_tax_rate=us_div_eff,
            accumulating=False,
            route_cgt_rate=cgt_rate,
        )
        end_fmv_usd = (us_gross_cap / float(usd_cny)) if (usd_cny and usd_cny > 0) else None
        cliff_exceeded = bool(end_fmv_usd > US_ESTATE_TAX_NRA_THRESHOLD_USD) if end_fmv_usd is not None else None
        us_warnings = [
            f"非美居民美国所在地资产超 ${US_ESTATE_TAX_NRA_THRESHOLD_USD:,} USD 触发美国遗产税申报悬崖（IRS Form 706-NA）。",
            "美国商品 PTP（USO/UNG/DBC/DBO/GSG）适用第 1446(f) 条 10% 成交总额预扣，须严禁误买。",
        ]
        if ptp_specific:
            us_warnings.append(ptp_specific["warning_zh"])
        us_route = {
            "id": "us_etf",
            "name_zh": "离岸美籍 ETF（如 VOO / QQQ）",
            "final_val": round(us_final, 2),
            "cgt_paid": round(us_cgt, 2),
            "eff_cagr_pct": round(us_cagr, 4),
            "effective_div_tax_pct": round(us_div_eff * 100.0, 2),
            "annual_fee_pct": 0.03,
            "tax_credit_pending": False,
            "blocked_premium": False,
            "blocked_compliance": bool(ptp_specific),
            "us_estate_tax_applies": True,
            "us_estate_tax_threshold_usd": US_ESTATE_TAX_NRA_THRESHOLD_USD,
            "terminal_gross_fmv_usd": round(end_fmv_usd, 2) if end_fmv_usd is not None else None,
            "estate_cliff_exceeded": cliff_exceeded,
            "ptp_1446f_warning": ptp_specific or {
                "is_ptp_1446f": False,
                "gross_proceeds_wht_pct": 10.0,
                "warning_zh": "美国商品 PTP（如 USO/UNG/DBC/DBO/GSG）适用 IRS 第 1446(f) 条，卖出按成交总额预扣 10%，须彻底规避。",
            },
            "warnings_zh": us_warnings,
        }
    routes.append(us_route)

    # 7. ucits_ie
    uc_final, uc_cgt, uc_cagr, _ = _sim_standard(
        entry_drag=fx_one_way,
        exit_drag=fx_one_way,
        wire_in=wire_one_way,
        wire_out=wire_one_way,
        annual_fee=0.0007,
        div_tax_rate=ucits_div_eff,
        accumulating=not is_dist_ucits,
        route_cgt_rate=cgt_rate,
    )
    uc_warnings = [
        "无美国 6 万美元遗产税悬崖；"
        + (
            "派息型（Dist）美爱 15% 预扣无法抵免中国 20% 股息税，有效股息税 32%。"
            if is_dist_ucits
            else "累积型（Acc）基金内 15% 预扣、卖出时计征 20% 境外资本利得税。"
        )
    ]
    routes.append(
        {
            "id": "ucits_ie",
            "name_zh": "爱尔兰 UCITS ETF（派息 Dist）" if is_dist_ucits else "爱尔兰 UCITS ETF（累积 Acc）",
            "final_val": round(uc_final, 2),
            "cgt_paid": round(uc_cgt, 2),
            "eff_cagr_pct": round(uc_cagr, 4),
            "effective_div_tax_pct": round(ucits_div_eff * 100.0, 2),
            "annual_fee_pct": 0.07,
            "ucits_mode": "dist" if is_dist_ucits else "acc",
            "blocked_premium": False,
            "blocked_compliance": False,
            "us_estate_tax_applies": False,
            "warnings_zh": uc_warnings,
        }
    )

    eligible_vals = [
        r["final_val"]
        for r in routes
        if r.get("final_val") is not None
        and not r.get("tax_credit_pending")
        and not r.get("blocked_premium")
        and not r.get("blocked_compliance")
    ]
    best_val = max(eligible_vals) if eligible_vals else None
    best_route_id: str | None = None
    for r in routes:
        is_best = bool(
            not us_credit_pending
            and best_val is not None
            and r.get("final_val") is not None
            and not r.get("tax_credit_pending")
            and not r.get("blocked_premium")
            and not r.get("blocked_compliance")
            and abs(r["final_val"] - best_val) < 1.0
        )
        r["is_best"] = is_best
        if is_best and best_route_id is None:
            best_route_id = r["id"]

    crs_asym = (
        simulate_crs_annual_loss_asymmetry(annual_returns_pct, principal_rmb=principal)
        if annual_returns_pct
        else None
    )
    return {
        "principal_rmb": round(principal, 2),
        "years": yrs,
        "crs_china_iit": bool(crs_china_iit),
        "route_count": len(routes),
        "best_route_id": best_route_id,
        "routes": routes,
        "qdii_queue_cost": queue_info,
        "crs_loss_asymmetry": crs_asym,
        "safe_annual_quota_usd": SAFE_ANNUAL_FACILITATION_QUOTA_USD,
        "safe_quota_notice_zh": SAFE_FACILITATION_QUOTA_NOTICE_ZH,
    }


def render_seven_route_decision_tree(
    *,
    principal_wan: float = 50.0,
    years: int = 10,
    usd_cny: float | None = 7.20,
) -> str:
    """Render a server-side 7-route cross-border tax & compliance decision summary table (zero leaks)."""
    res = compute_seven_route_comparison(principal_wan=principal_wan, years=years, usd_cny=usd_cny)
    rows_html = []
    for r in res["routes"]:
        val_txt = f"¥{r['final_val'] / 10000:.2f} 万" if r["final_val"] is not None else "待核"
        cagr_txt = f"{r['eff_cagr_pct']:.2f}%" if r["eff_cagr_pct"] is not None else "待核"
        div_txt = f"{r['effective_div_tax_pct']:.0f}%" if r["effective_div_tax_pct"] is not None else "待核"
        status_txt = (
            "本情景最优"
            if r["is_best"]
            else ("溢价回避" if r["blocked_premium"] else ("合规/额度受限" if r["blocked_compliance"] else "情景对照"))
        )
        note_txt = "；".join(r.get("warnings_zh") or []) or "按常规税务与渠道规则核算。"
        rows_html.append(
            f'<tr><td><strong>{escape(r["name_zh"])}</strong></td>'
            f'<td class="num-cell">{escape(val_txt)}</td>'
            f'<td class="num-cell">{escape(cagr_txt)}</td>'
            f'<td class="num-cell">{escape(div_txt)}</td>'
            f'<td>{escape(status_txt)}</td>'
            f'<td>{escape(note_txt)}</td></tr>'
        )
    return (
        '<section class="calc-card" id="sec-seven-route-tree" data-route7-tree="1" aria-label="全球跨境七路线税负与合规决策树">'
        '<div class="wcalc-head"><div><div class="wcalc-title">🌐 全球跨境七路线税负与合规决策树</div>'
        '<div class="sec-sub">覆盖场外 QDII、场内 QDII ETF、港股通、香港互认基金、跨境理财通 2.0、离岸美籍 ETF 与爱尔兰 UCITS 七条合规路径。</div></div></div>'
        '<div class="table-wrap"><table class="data-table">'
        '<thead><tr><th>跨境路径</th><th class="num-cell">模拟终值</th><th class="num-cell">净年化</th><th class="num-cell">有效股息税</th><th>结论</th><th>合规与税制边界</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody></table></div>'
        f'<div class="calc-note">{escape(res["safe_quota_notice_zh"])} '
        '人民币申购人民币份额 QDII 不占用个人 5 万美元购汇额度，仅新购汇申购美元份额时占用；'
        'CRS 境外补税须留意人民币汇兑损益税负、留存 IRS 1042-S 防 30% 双重征税及逾期每日万五滞纳金。</div>'
        "</section>"
    )


__all__ = [
    "compute_qdii_queue_opportunity_cost",
    "compute_seven_route_comparison",
    "compute_three_route_comparison",
    "render_seven_route_decision_tree",
    "render_three_route_comparator",
    "simulate_crs_annual_loss_asymmetry",
]

"""Interactive 3-Route Cross-Border Cost & Tax Comparator (QDII vs US ETF vs Irish UCITS)."""

from __future__ import annotations

from html import escape
from typing import Any

if __package__ and "." in __package__:
    from ..gir_core.tax_rules import us_direct_equity_dividend_tax
else:
    from gir_core.tax_rules import us_direct_equity_dividend_tax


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
        '<div class="route3-controls">'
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
        '<label class="route3-field"><span>QDII 场外申购费（2026 费改）</span>'
        '<select class="wcalc-input" data-r3-qdiifee="1">'
        '<option value="0" selected>0.00%（2026 费改·基金公司直销 0 申购费）</option>'
        '<option value="0.12">0.12%（代销费率示例）</option>'
        "</select></label>"
        '<label class="route3-field"><span>美籍股息预扣税口径</span>'
        '<select class="wcalc-input" data-r3-ustax="1">'
        '<option value="10" selected>10%（协定受益人，假设可抵10%）</option>'
        '<option value="30">30%（有协定资格但发生超扣）</option>'
        '<option value="non_treaty">30%（不适用协定，另核税收居民身份）</option>'
        "</select></label>"
        '<label class="route3-field"><span>预扣30%时已核可抵免额占毛股息比例（%，留空待核）</span>'
        '<input type="number" class="wcalc-input" data-r3-credit="1" min="0" max="20" step="any"></label>'
        '<label class="route3-field"><span>爱尔兰 UCITS 份额类型</span>'
        '<select class="wcalc-input" data-r3-ucits-mode="1">'
        '<option value="acc" selected>累积型 Acc（如 CSPX/IWDA：内部 15% 预扣，退出按 20% 利得税）</option>'
        '<option value="dist">派息型 Dist（如 VUSD：15% 源头 + 20% 境内 = 32% 有效股息税）</option>'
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
        "假设已具备合规渠道与资金。个人便利化购汇额度不得用于境外证券投资。境内 QDII 个人买卖暂免资本利得个税，按主流宽基管理+托管费 0.65%/年计（场外直销可选 2026 费改 0% 申购费零溢价，场内按所填溢价折损）；"
        "离岸美籍 ETF（如 VOO/QQQ）按示例年费 0.03% + 往返汇兑与电汇成本计，默认情景按中美协定 10% 美方预扣抵免后补缴 10%（合计 20% 股息税）+ 退出时按 20% 计征境外财产转让个税，且非美国公民/非美国住所者适用 6 万美元美国所在地资产遗产申报条件；"
        "爱尔兰 UCITS（如 CSPX/VUSD）按示例年费 0.07% 计：累积型（Acc）在基金内扣 15% 美爱股息预扣税、退出时递延按 20% 计征财产转让税，派息型（Dist）爱尔兰端零预扣无法抵免、中国居民收息再扣 20%（有效股息税 1 - 0.85×0.80 = 32%）。"
        '<div style="margin-top:4px;color:var(--st-red-txt,#b91c1c);">'
        "CRS 是金融账户信息交换标准。按来源国和凭证核定抵免，协定外超扣不能直接抵免，境外退税另核。"
        '<a href="https://www.chinatax.gov.cn/chinatax/n810214/n810641/n2985871/n2985888/n2985983/c5143075/content.html">境外抵免规则</a>。'
        '美国公开交易合伙企业（PTP，如 USO / UNG / DBC）适用第1446(f)条且没有适用例外时，经纪商一般按转让实现总额预扣10%。另查当期合格通知。'
        '<a href="https://www.irs.gov/publications/p515">美国国税局预扣说明</a>。'
        '遗产申报需合并死亡时全部美国所在地资产及调整后应税赠与，资产示例只作参考。'
        '<a href="https://www.irs.gov/individuals/international-taxpayers/some-nonresidents-with-us-assets-must-file-estate-tax-returns">IRS 遗产申报条件</a></div>'
        "</div>"
        "</section>"
    )

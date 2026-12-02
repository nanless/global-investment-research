"""Interactive 3-Route Cross-Border Cost & Tax Comparator (QDII vs US ETF vs Irish UCITS)."""

from __future__ import annotations

from html import escape


def render_three_route_comparator(*, compact: bool = False, usd_cny: float | None = None, fx_observation: str = "") -> str:
    """Render pure client-side 3-route cross-border total cost & estate-tax comparator."""
    fx_val = str(usd_cny) if usd_cny and usd_cny > 0 and fx_observation else ""
    subtitle = (
        "对比境内 QDII（人民币 10 元起）、离岸美籍 ETF（如 VOO/QQQ）与爱尔兰 UCITS（欧洲合规低税基金，如 CSPX/IWDA）在真实费率、美股股息预扣税、场内溢价与遗产申报条件下的长期模拟终值差异（纯本地测算零上传）"
    )
    compact_cls = " route3-compact" if compact else ""
    return (
        f'<section class="route3-card{compact_cls}" id="sec-three-route-calc" data-route3-calc="1" data-usd-cny="{fx_val}" data-fx-observation="{escape(fx_observation, quote=True)}" aria-label="全球跨境投资三路线成本与税负对比器">'
        '<div class="wcalc-head">'
        '<div><div class="wcalc-title">🌍 全球跨境三路线费用与股息预扣对比器（QDII vs 美籍 ETF vs 爱尔兰 UCITS）</div>'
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
        '<label class="route3-field"><span>美籍股息预扣税口径</span>'
        '<select class="wcalc-input" data-r3-ustax="1">'
        '<option value="10" selected>10%（填妥 W-8BEN 享中美税收协定）</option>'
        '<option value="30">30%（未享协定 / 境外非协定身份）</option>'
        "</select></label>"
        "</div>"
        '<div class="route3-results" data-r3-results="1"></div>'
        '<div class="sec-sub" style="margin-top:8px;" data-r3-note="1">'
        "口径说明：境内 QDII 按主流宽基管理+托管费 0.65%/年计（场外直销/支付宝零溢价，场内按所填溢价折损）；美籍宽基 ETF 按 0.03%/年 + 换汇摩擦 0.30% 计，非美国公民且死亡时未在美国设住所者，适用死亡时美国所在地资产等申报条件，模拟终值不决定是否欠税；爱尔兰 UCITS（如 CSPX/IWDA）按 0.07%/年 + 爱尔兰端 15% 股息预扣税 + 换汇摩擦 0.30% 计，实际税额取决于持有人身份、资产结构和适用规则。"
        ' <a href="https://www.irs.gov/individuals/international-taxpayers/some-nonresidents-with-us-assets-must-file-estate-tax-returns">IRS 遗产申报条件</a></div>'
        "</section>"
    )

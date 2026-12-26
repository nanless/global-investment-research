#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pure-web Vector SVG chart renderer for the China A-Share Cross-Cycle Handbook & Dailies.
Exports svg_chart_a1..a7(meta_override) consumed by scripts/build_site.py and equity/build_daily.py.
"""

from __future__ import annotations

import html as html_mod
import json
import sys
from pathlib import Path

from pdf_common import (
    missing_chart_data,
    BASE_DIR,
    clean_svg_text,
    darken_text_hex,
    norm_chart_title as _norm_chart_title,
    sanitize_hex_color,
    sanitize_svg_anchor,
    svg_shape,
)

from report_corrections import a1_requires_edition_history, a1_weekly_review

OUT_DIR = BASE_DIR
META_PATH = OUT_DIR / "report_meta_a_share.json"

_A2_COOL_COLORS = frozenset({
    "#0f766e", "#009e73", "#115e59", "#15803d", "#16a34a",
    "#0072b2", "#0d9488", "#047857", "#134e4a", "#064e3b",
})
_A2_WARM_COLORS = frozenset({
    "#c2410c", "#d55e00", "#b91c1c", "#dc2626", "#ef4444",
    "#9f2326", "#c94a4a", "#dc5c4b", "#e67e22", "#f0934b",
})

# LEGACY_STATIC_FALLBACK_WARNING: 以下为 2026-11 历史静态退化兜底坐标与估值样本，
# 仅供无本期 chart_live.a7.points 时保持旧版渲染不崩，严禁当作最新实时行情使用。
DEFAULT_A7_POINTS = [
    ("招商银行 7.2x(A折H)",  76, 114, "g", "#009E73",  8,   3, "start"),
    ("工商银行 8.5x",        96, 148, "g", "#009E73",  0,  15, "middle"),
    ("紫金矿业 8.6x(防铜)", 114,  88, "b", "#0072B2",  8,   3, "start"),
    ("中国石油 10.5x",      162, 134, "g", "#009E73",  8,   3, "start"),
    ("中国海油 10.1x",      154,  66, "g", "#009E73",  8,   3, "start"),
    ("宁德时代 12.0x",      224, 102, "g", "#009E73",  8,   3, "start"),
    ("美的集团 15.1x",      284, 140, "g", "#009E73",  0,  15, "middle"),
    ("工业富联 15.3x",      292,  72, "b", "#0072B2",  0, -10, "middle"),
    ("药明康德(1260H移除)",  336,  96, "b", "#0072B2",  8,   3, "start"),
    ("中际旭创 18.8x",      378,  66, "y", "#D97706",  0, -10, "middle"),
    ("贵州茅台 22.1x",      414, 196, "y", "#D97706", -8,   4, "end"),
    ("五粮液(Q3-48%倒挂)",   292, 234, "r", "#D55E00",  0,  14, "middle"),
    ("山东黄金(Q3首亏)",     462, 240, "r", "#D55E00",  0,  14, "middle"),
    ("长鑫(1.27大解禁)",     384, 218, "r", "#D55E00",  8,   3, "start"),
    ("恒瑞医药 38x",        488,  92, "b", "#0072B2",  8,   3, "start"),
    ("中微公司 50x",        548,  70, "b", "#0072B2",  0, -10, "middle"),
    ("北方华创(11/25急挫)",  592, 186, "y", "#D97706",  0,  15, "middle"),
    ("寒武纪 140x",         696, 102, "y", "#D97706",  0, -10, "middle"),
    ("宇树科技 518x",       782, 218, "r", "#D55E00", -8, -10, "end"),
]


def load_meta(meta_override: dict | None = None) -> dict:
    if meta_override:
        return meta_override
    if META_PATH.exists():
        return json.loads(META_PATH.read_text(encoding="utf-8"))
    return {}


def resolve_flagship_md(meta: dict) -> Path:
    slug = str(meta.get("period_slug", "2026_11")).strip() or "2026_11"
    return OUT_DIR / f"a_share_market_report_{slug}.md"


def svg_chart_a1_cycles(meta_override: dict | None = None) -> str:
    """Chart A1: Dynamic Proportional Time-Axis 2015-2026+ A-Share Cycles + Collision-Free Labels"""
    meta = load_meta(meta_override)
    cl = meta.get("chart_live", {})
    as_short = html_mod.escape(clean_svg_text(str(cl.get("as_of_short", "11/24收"))))
    as_full = html_mod.escape(clean_svg_text(str(cl.get("as_of_full", "2026-11-24 18:00 北京时间"))))
    cur_yr = float(cl.get("as_of_year_float", 2026.905))
    max_yr = max(2026.90, cur_yr)
    if any(cl.get(field) is None for field in ("csi300", "sse")):
        return missing_chart_data("A 股长期走势与 200 周均线")
    c3_now = float(cl["csi300"])
    ss_now = float(cl["sse"])
    weekly = a1_weekly_review(meta)
    require_history = a1_requires_edition_history(meta)
    if not weekly and (require_history or any(cl.get(field) is None for field in ("csi300_200w", "sse_200w"))):
        return missing_chart_data("A 股长期走势与 200 周均线（缺同期完整周线记录）")
    if weekly:
        w300, wsse = (row["value"] for row in weekly)
        source_links = " · ".join(
            f'<a href="{html_mod.escape(row["source_url"], quote=True)}">{name}日表</a>'
            for name, row in zip(("沪深 300", "上证指数"), weekly)
        )
        review_label = "均线取" if require_history else "2026 年 12 月 1 日复核均线，取"
        reference_note = (f'{review_label} {weekly[0]["sample_start"]} 至 {weekly[0]["sample_end"]} '
                          f'共 200 个完整交易周的周收盘点位。{source_links}')
        if not require_history:
            reference_note += (f' 原刊的 {float(cl["csi300_200w"]):,.0f} 和 '
                               f'{float(cl["sse_200w"]):,.0f} 点分别是两个指数的固定观察线。')
    else:
        w300 = float(cl["csi300_200w"])
        wsse = float(cl["sse_200w"])
        reference_note = "两条参考线取自本期报告所列数值。"
    dd_pct = (c3_now / 5064 - 1) * 100

    def position(current: float, reference: float) -> str:
        if current == reference:
            return "等于"
        return "高于" if current > reference else "低于"

    raw_pts = [
        ("15.06顶", 2015.46, 5380, 5178),
        ("16.02底", 2016.12, 2821, 2638),
        ("19.01底", 2019.04, 2936, 2441),
        ("21.02顶", 2021.14, 5931, 3732),
        ("24.02底", 2024.10, 3108, 2635),
        ("24.10高", 2024.78, 4450, 3674),
        ("25.04坑", 2025.27, 3514, 3041),
        ("26.06顶", 2026.46, 5064, 4259),
        (as_short,  cur_yr,  c3_now, ss_now),
    ]

    def x_yr(yr: float) -> float:
        return round(74 + ((yr - 2015.46) / (max_yr - 2015.46)) * 716, 1)

    def y_p(val: float) -> float:
        clamped = max(2000, min(6300, val))
        return round(262 - ((clamped - 2000) / 4300.0) * 214, 1)

    pts = [(lbl, x_yr(yr), c3, ss) for lbl, yr, c3, ss in raw_pts]
    p300 = " ".join(f"{x},{y_p(c3)}" for _, x, c3, _ in pts)
    psse = " ".join(f"{x},{y_p(ss)}" for _, x, _, ss in pts)
    y_300_200w = y_p(w300)
    y_sse_200w = y_p(wsse)

    grid = ""
    for val in [2000, 3000, 4000, 5000, 6000]:
        y = y_p(val)
        grid += f'<line x1="60" y1="{y}" x2="834" y2="{y}" stroke="#f1f5f9" stroke-width="1"/>'
        grid += f'<text x="53" y="{y+4}" text-anchor="end" font-size="10.0" fill="#475569">{val:,}</text>'

    halo = 'paint-order="stroke" stroke="#ffffff" stroke-width="3.2" stroke-linejoin="round"'
    nodes = ""
    for idx, (lbl, x, c3, ss) in enumerate(pts):
        y3, ys = y_p(c3), y_p(ss)
        tick_y = 290 if idx in (5, 7) else 278
        if idx in (5, 7):
            nodes += f'<line x1="{x}" y1="264" x2="{x}" y2="279" stroke="#cbd5e1" stroke-width="0.8"/>'
        nodes += f'<text x="{x}" y="{tick_y}" text-anchor="middle" font-size="9.0" fill="#334155" font-weight="600">{lbl}</text>'
        nodes += f'<circle cx="{x}" cy="{y3}" r="4.0" fill="#0072B2"/>'
        nodes += f'<circle cx="{x}" cy="{ys}" r="3.4" fill="#d97706"/>'

        if idx == 1:
            nodes += f'<text x="{x+7}" y="{y3-3}" text-anchor="start" font-size="9.2" fill="#0072B2" font-weight="700" {halo}>{c3:,.0f}</text>'
        elif idx == 2:
            nodes += f'<text x="{x+7}" y="{y3+4}" text-anchor="start" font-size="9.2" fill="#0072B2" font-weight="700" {halo}>{c3:,.0f}</text>'
        elif idx == 4:
            nodes += f'<text x="{x-7}" y="{y3+3}" text-anchor="end" font-size="9.2" fill="#0072B2" font-weight="700" {halo}>{c3:,.0f}</text>'
        elif idx == 6:
            y_3514 = round(min(y3 - 26.0, y_300_200w - 6.0), 1)
            nodes += (
                f'<line x1="{x}" y1="{y3-5}" x2="{x+1}" y2="{y_3514+3}" '
                'stroke="#0072B2" stroke-width="0.9" stroke-dasharray="2,2" opacity="0.78"/>'
            )
            nodes += f'<text x="{x+1}" y="{y_3514}" text-anchor="middle" font-size="9.0" fill="#0072B2" font-weight="700" {halo}>{c3:,.0f}</text>'
        elif idx == 8:
            nodes += f'<text x="{x+7}" y="{y3+3}" text-anchor="start" font-size="9.6" fill="#0072B2" font-weight="800" {halo}>{c3:,.0f}</text>'
        else:
            nodes += f'<text x="{x}" y="{y3-10}" text-anchor="middle" font-size="9.4" fill="#0072B2" font-weight="700" {halo}>{c3:,.0f}</text>'

        if idx == 0:
            nodes += f'<text x="{x+12}" y="{ys+4}" text-anchor="start" font-size="9.0" fill="#b45309" font-weight="600" {halo}>{ss:,.0f}</text>'
        elif idx in (1, 2, 4, 6):
            nodes += f'<text x="{x}" y="{ys+15}" text-anchor="middle" font-size="9.0" fill="#b45309" font-weight="600" {halo}>{ss:,.0f}</text>'
        elif idx == 7:
            nodes += f'<text x="{x-8}" y="{ys+5}" text-anchor="end" font-size="9.0" fill="#b45309" font-weight="700" {halo}>{ss:,.0f}</text>'
        elif idx == 8:
            nodes += f'<text x="{x+7}" y="{ys+5}" text-anchor="start" font-size="9.4" fill="#b45309" font-weight="700" {halo}>{ss:,.0f}</text>'

    c3_tag = f"沪深 300 的 200 周均线 {w300:,.2f}"
    sse_tag = f"上证指数的 200 周均线 {wsse:,.2f}"
    title_txt = _norm_chart_title(f"沪深 300 较 2026 年 6 月参考点位变动 {dd_pct:+.1f}%")

    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_txt}</div>
      <div class="chart-sub">蓝色实线连接沪深 300 的阶段点位，橙色虚线连接上证指数的阶段点位。横线标出本期两条均线。</div>
      <svg viewBox="0 0 850 298" width="100%" role="img" aria-label="{title_txt}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="298" fill="#ffffff" rx="6"/>
        {grid}
        <line x1="60" y1="{y_300_200w}" x2="834" y2="{y_300_200w}" stroke="#D55E00" stroke-width="1.5" stroke-dasharray="5,3"/>
        <line x1="60" y1="{y_sse_200w}" x2="834" y2="{y_sse_200w}" stroke="#009E73" stroke-width="1.4" stroke-dasharray="4,3"/>
        <polyline fill="none" stroke="#0072B2" stroke-width="2.6" points="{p300}"/>
        <polyline fill="none" stroke="#d97706" stroke-width="2.0" stroke-dasharray="4,2" points="{psse}"/>
        <rect x="136" y="{y_300_200w-21}" width="218" height="17" fill="#fef2f2" fill-opacity="0.96" stroke="#fca5a5" stroke-width="0.8" rx="3"/>
        <text x="245" y="{y_300_200w-9}" text-anchor="middle" font-size="9.0" fill="#b91c1c" font-weight="700">{c3_tag}</text>
        <rect x="122" y="{y_sse_200w+5}" width="180" height="17" fill="#ecfdf5" fill-opacity="0.96" stroke="#86efac" stroke-width="0.8" rx="3"/>
        <text x="212" y="{y_sse_200w+17}" text-anchor="middle" font-size="9.0" fill="#065f46" font-weight="700">{sse_tag}</text>
        {nodes}
        <rect x="64" y="10" width="14" height="4.5" fill="#0072B2"/>
        <text x="83" y="16" font-size="10.0" fill="#1e293b" font-weight="600">沪深 300（本期 {c3_now:,.0f}，较 2026.06 参考点 {dd_pct:+.1f}%）</text>
        <rect x="448" y="10" width="14" height="4.5" fill="#d97706"/>
        <text x="467" y="16" font-size="10.0" fill="#1e293b" font-weight="600">上证指数（本期 {ss_now:,.0f}）</text>
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>沪深 300 {position(c3_now, w300)}本期 200 周均线，上证指数{position(ss_now, wsse)}其 200 周均线。均线取每周末的收盘点位算平均，一个观察时点只能说明当时的位置。</div>
      <div class="chart-note">点位取自本期报告，截至 {as_full}。横轴按年份绘制，相邻阶段之间的折线省略了期间波动。{reference_note}</div>
    </div>
    '''


def svg_chart_a2_split_and_futures(meta_override: dict | None = None) -> str:
    """Chart A2: Broad Index Divergence (Unified Proportional Scale) + CFFEX Futures Sentiment"""
    cl = load_meta(meta_override).get("chart_live", {})
    a2_nest = cl.get("a2") if isinstance(cl.get("a2"), dict) else {}
    as_full = html_mod.escape(clean_svg_text(str(cl.get("as_of_full") or "本期截点")))
    idxs = a2_nest.get("indices") or cl.get("indices")
    futs = a2_nest.get("futures") or cl.get("futures")
    if not idxs or not futs:
        return missing_chart_data("本期宽基涨跌与股指期货")

    title_a2 = _norm_chart_title(
        a2_nest.get("title") or cl.get("a2_title")
        or "宽基指数涨跌与股指期货"
    )
    sub_a2 = html_mod.escape(clean_svg_text(str(
        a2_nest.get("sub") or cl.get("a2_sub")
        or "左侧为本期各指数涨跌幅，右侧为对应期货合约与现货的价差。"
    )))
    takeaway_a2 = html_mod.escape(clean_svg_text(str(
        a2_nest.get("takeaway") or cl.get("a2_takeaway")
        or "比较各条宽基指数的方向和幅度，再按合约期限看期货相对现货的折价或升水。"
    )))
    note_a2 = html_mod.escape(clean_svg_text(str(
        a2_nest.get("note") or cl.get("a2_note")
        or f"数据取自本期指数及期货合约记录，截至 {as_full}。"
    )))

    x0 = 192
    n_idx = max(1, len(idxs))
    step_y = min(22.5, 248.0 / n_idx)
    max_pos = max([float(x[1]) for x in idxs if float(x[1]) >= 0] + [0.5])
    max_neg = max([abs(float(x[1])) for x in idxs if float(x[1]) < 0] + [0.3])
    px_per_pct = min(155.0 / max_pos, 42.0 / max_neg)

    left = f'<line x1="{x0}" y1="38" x2="{x0}" y2="292" stroke="#334155" stroke-width="1.2"/>'
    for i, item in enumerate(idxs):
        name, pct, col = item[0], float(item[1]), sanitize_hex_color(item[2], "#334155")
        if abs(pct) < 1e-9:
            col = "#64748b"
        elif pct > 0 and col.lower() in _A2_COOL_COLORS:
            col = "#c2410c"
        elif pct < 0 and col.lower() in _A2_WARM_COLORS:
            col = "#0f766e"
        txt_col = col if abs(pct) < 1e-9 else darken_text_hex(col)
        y = 44 + i * step_y
        left += f'<text x="142" y="{y+12}" text-anchor="end" font-size="9.3" fill="#1e293b" font-weight="600">{html_mod.escape(clean_svg_text(str(name)))}</text>'
        if abs(pct) < 1e-9:
            left += f'<rect x="{x0}" y="{y+1}" width="2.0" height="13.5" fill="{col}" opacity="0.86" rx="1"/>'
            left += f'<text x="{x0+7}" y="{y+12}" font-size="9.0" fill="{txt_col}" font-weight="700">0.00%</text>'
        elif pct > 0:
            w = max(round(pct * px_per_pct, 1), 2.0)
            left += f'<rect x="{x0}" y="{y+1}" width="{w}" height="13.5" fill="{col}" opacity="0.86" rx="2.5"/>'
            left += f'<text x="{x0+w+5}" y="{y+12}" font-size="9.0" fill="{txt_col}" font-weight="700">▲+{pct:.2f}%</text>'
        else:
            w = max(round(abs(pct) * px_per_pct, 1), 2.0)
            left += f'<rect x="{x0-w}" y="{y+1}" width="{w}" height="13.5" fill="{col}" opacity="0.86" rx="2.5"/>'
            left += f'<text x="{x0+6}" y="{y+12}" font-size="9.0" fill="{txt_col}" font-weight="700">▼{pct:.2f}%</text>'

    right = ""
    for i, item in enumerate(futs[:4]):
        nm, ann, headline, sub, col_raw, bg_raw = item
        col = sanitize_hex_color(col_raw, "#334155")
        bg = sanitize_hex_color(bg_raw, "#f8fafc")
        y = 46 + i * 61
        is_settlement_pending = ann is None
        if is_settlement_pending:
            ann_lbl = "结算单待次日补核"
            if col.lower() in ("#009e73", "#16a34a", "#15803d"):
                col, bg = "#64748b", "#f8fafc"
        else:
            # ann_f > 0 => annualized discount (折价/贴水); ann_f < 0 => annualized premium (升水)
            ann_f = float(ann)
            if ann_f > 0:
                ann_lbl = f"折价约 {ann_f:.1f}%/年"
            elif ann_f < 0:
                ann_lbl = f"升水约 {abs(ann_f):.1f}%/年"
            else:
                ann_lbl = "期现平水"
        right += f'<rect x="440" y="{y}" width="396" height="53" fill="{bg}" stroke="{col}" stroke-width="1.1" rx="5"/>'
        right += f'<text x="450" y="{y+16}" font-size="9.4" fill="#0f172a" font-weight="700">{html_mod.escape(clean_svg_text(str(nm)))}</text>'
        right += f'<text x="828" y="{y+16}" text-anchor="end" font-size="9.0" fill="#475569">{ann_lbl}</text>'
        right += f'<text x="450" y="{y+32}" font-size="9.0" fill="{darken_text_hex(col)}" font-weight="700">{html_mod.escape(clean_svg_text(str(headline)))}</text>'
        right += f'<text x="450" y="{y+46}" font-size="9.0" fill="#475569">{html_mod.escape(clean_svg_text(str(sub)))}</text>'

    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_a2}</div>
      <div class="chart-sub">{sub_a2}</div>
      <svg viewBox="0 0 850 302" width="100%" role="img" aria-label="{title_a2}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="302" fill="#ffffff" rx="6"/>
        <text x="16" y="24" font-size="10.0" fill="#0f172a" font-weight="700">A. 宽基涨跌对比（权重蓝筹 vs 中小成长）</text>
        <text x="440" y="24" font-size="10.0" fill="#0f172a" font-weight="700">B. 股指期货与现货价差</text>
        <line x1="426" y1="10" x2="426" y2="292" stroke="#e2e8f0" stroke-width="1.2"/>
        {left}
        {right}
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>{takeaway_a2}</div>
      <div class="chart-note">{note_a2}</div>
    </div>
    '''


def svg_chart_a3_macro_k_split(meta_override: dict | None = None) -> str:
    """Chart A3: China Macro Cold vs Hot K-Shape Split (Dynamic a3 Override Supported)"""
    cl = load_meta(meta_override).get("chart_live", {})
    a3_nest = cl.get("a3") if isinstance(cl.get("a3"), dict) else {}
    cold = a3_nest.get("cold") or a3_nest.get("cold_items") or [
        ("制造业景气度（10 月 PMI）", "49.3%（略冷）", "低于 50 荣枯线，社零仅 +0.4%，传统内需偏弱"),
        ("上游原料 vs 下游消费物价", "差 5.0 百分点", "PPI 涨 5.7% 但 CPI 仅涨 0.7%，中游利润受挤"),
        ("民企与居民借钱意愿", "单月转负", "10 月主要靠政府发债撑场面，私人贷款疲软"),
        ("地方卖地收入与 12 月解禁", "解禁 4,742 亿", "土地收入仍降，12 月迎年内最大规模解禁洪峰"),
        ("8·28 地产新政后销量分化", "二手 +11.4%", "一线房价环比 +0.2% 止跌，但三四线去库仍慢"),
        ("光伏硅料与期铜入熊传导", "铜跌 -4.7%", "弱周期过剩产能出清中，短线防有色矿股飞刀"),
    ]
    hot = a3_nest.get("hot") or a3_nest.get("hot_items") or [
        ("全 A 非金融前三季净利", "稳增 +16.6%", "国产芯片设备/光模块业绩高增，实业底色偏硬"),
        ("11/25 央行全口径大对冲", "总净投 +3,210 亿", "隔夜锚定 1.25%，辟谣回笼传闻，稳住跨月资金"),
        ("国家队 10–11 月 ETF 托底", "买超 7,300 亿", "11/20 单日净买 924 亿创纪录，大盘底线明确"),
        ("保险长钱与红利风险溢价", "溢价 +5.85%", "红利股息率远超 1.58% 国债，险资开门红托底"),
        ("出口与新能源车渗透率", "出口 +35.2%", "10 月出口 4,123 亿美元，新能源车渗透率 67.5%"),
        ("人民币中间价走强至 6.7088", "外资锚定稳", "吸引长钱配置人民币核心资产（略压纯汇兑股）"),
    ]
    title_a3 = _norm_chart_title(
        a3_nest.get("title")
        or "为什么 A 股难有全面疯牛、必须“一手红利一手硬科技”？看经济冷热两极"
    )
    sub_a3 = html_mod.escape(clean_svg_text(str(
        a3_nest.get("sub")
        or "2026 下半年中国经济六维账本：左冷（CPI/PPI 剪刀差、内需偏弱与 12 月解禁） vs 右热（央行对冲、国家队托底与硬科技真盈利）"
    )))
    takeaway_a3 = html_mod.escape(clean_svg_text(str(
        a3_nest.get("takeaway")
        or "普通内需还没全面热起来，所以闭眼追高不现实；但右边两股力量很硬——经济慢也能稳发高利息的红利股，加上靠国产替代真赚大钱的半导体/储能龙头，这就是“哑铃配置”的底层逻辑。"
    )))
    note_a3 = html_mod.escape(clean_svg_text(str(
        a3_nest.get("note")
        or "数据口径：国家统计局、央行（11/25 公开市场实操）、财政部、金融监管总局与上市公司 2026 三季报公开数据。"
    )))
    rows_c = ""
    for i, item in enumerate(cold[:6]):
        k, v, sub = item[0], item[1], item[2]
        y = 46 + i * 39
        rows_c += f'<rect x="14" y="{y}" width="404" height="33" fill="#f8fafc" stroke="#cbd5e1" stroke-width="0.9" rx="4"/>'
        rows_c += f'<text x="22" y="{y+14}" font-size="9.3" fill="#1e293b" font-weight="700">{html_mod.escape(clean_svg_text(str(k)))}</text>'
        rows_c += f'<text x="22" y="{y+27}" font-size="9.0" fill="#475569">{html_mod.escape(clean_svg_text(str(sub)))}</text>'
        rows_c += f'<text x="410" y="{y+18}" text-anchor="end" font-size="9.4" fill="#b45309" font-weight="800">{html_mod.escape(clean_svg_text(str(v)))}</text>'

    rows_h = ""
    for i, item in enumerate(hot[:6]):
        k, v, sub = item[0], item[1], item[2]
        y = 46 + i * 39
        rows_h += f'<rect x="432" y="{y}" width="404" height="33" fill="#f0fdf4" stroke="#bbf7d0" stroke-width="0.9" rx="4"/>'
        rows_h += f'<text x="440" y="{y+14}" font-size="9.3" fill="#064e3b" font-weight="700">{html_mod.escape(clean_svg_text(str(k)))}</text>'
        rows_h += f'<text x="440" y="{y+27}" font-size="9.0" fill="#065f46">{html_mod.escape(clean_svg_text(str(sub)))}</text>'
        rows_h += f'<text x="828" y="{y+18}" text-anchor="end" font-size="9.4" fill="#007a59" font-weight="800">{html_mod.escape(clean_svg_text(str(v)))}</text>'

    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_a3}</div>
      <div class="chart-sub">{sub_a3}</div>
      <svg viewBox="0 0 850 284" width="100%" role="img" aria-label="{title_a3}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="284" fill="#ffffff" rx="6"/>
        <rect x="14" y="10" width="404" height="26" fill="#475569" rx="4"/>
        <text x="216" y="27" text-anchor="middle" font-size="9.8" fill="#ffffff" font-weight="700">▼ 偏冷的一面：传统内需与财政承压（封顶全面普涨）</text>
        <rect x="432" y="10" width="404" height="26" fill="#007a59" rx="4"/>
        <text x="634" y="27" text-anchor="middle" font-size="9.8" fill="#ffffff" font-weight="700">▲ 偏热的一面：硬科技业绩爆发 + 央行/长钱托底</text>
        {rows_c}
        {rows_h}
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>{takeaway_a3}</div>
      <div class="chart-note">{note_a3}</div>
    </div>
    '''


def svg_chart_a4_clock(meta_override: dict | None = None) -> str:
    """Chart A4: Cross-Year Event Clock (Full Nested a4 Override) + Red/Yellow/Green Master Switch"""
    cl = load_meta(meta_override).get("chart_live", {})
    a4_nest = cl.get("a4") if isinstance(cl.get("a4"), dict) else {}
    cards = a4_nest.get("cards")
    if not cards:
        return missing_chart_data("本期事件日程与市场状态")
    as_full = html_mod.escape(clean_svg_text(str(cl.get("as_of_full") or "本期截点")))
    horizon = html_mod.escape(clean_svg_text(str(
        a4_nest.get("horizon") or cl.get("a4_horizon_label") or "本期"
    )))
    score = cl.get("score")
    score_s = f"{float(score):g} / 6" if score is not None else "暂缺"
    tier_s = html_mod.escape(clean_svg_text(str(cl.get("tier_short") or "本期未列灯号")))
    line1 = html_mod.escape(clean_svg_text(str(cl.get("status_line1") or "本期未另列状态说明。")))
    line2 = html_mod.escape(clean_svg_text(str(cl.get("status_line2") or "后续观察条件见本期正文。")))

    title_a4 = _norm_chart_title(
        a4_nest.get("title") or cl.get("a4_title")
        or f"{horizon}事件与市场状态"
    )
    sub_a4 = html_mod.escape(clean_svg_text(str(
        a4_nest.get("sub") or cl.get("a4_sub")
        or f"北京时间排雷路线图 ＋ 当前大盘综合水温开关，截至 {as_full}"
    )))
    takeaway_a4 = html_mod.escape(clean_svg_text(str(
        a4_nest.get("takeaway") or cl.get("a4_takeaway")
        or "图中按原刊记录列出事件与判断。到期后应核实实际结果。"
    )))
    note_a4 = html_mod.escape(clean_svg_text(str(
        a4_nest.get("note") or cl.get("a4_note")
        or f"数据口径：沪深交易所、中证指数、央行与公开宏观日程，截至 {as_full}。"
    )))

    card_specs = [(16, 194, "#64748b"), (228, 198, "#64748b"), (444, 188, "#009E73"), (650, 186, None)]
    cards_svg = ""
    for idx, c in enumerate(cards[:4]):
        cx, cw, arrow_col = card_specs[idx]
        hdr = html_mod.escape(clean_svg_text(str(c.get("header", ""))))
        col = sanitize_hex_color(c.get("color"), "#ea580c")
        hdr_bg = darken_text_hex(col)
        bg = sanitize_hex_color(c.get("bg"), "#fff7ed")
        bd = sanitize_hex_color(c.get("border"), col)
        cards_svg += f'<rect x="{cx}" y="34" width="{cw}" height="102" fill="{bg}" stroke="{bd}" stroke-width="1.4" rx="5"/>'
        cards_svg += f'<rect x="{cx}" y="34" width="{cw}" height="22" fill="{hdr_bg}" rx="4"/>'
        cards_svg += f'<text x="{cx + cw/2}" y="49" text-anchor="middle" font-size="9.2" fill="#ffffff" font-weight="700">{hdr}</text>'
        ys = [72, 87, 102, 120]
        for j, it in enumerate(c.get("items", [])[:4]):
            if isinstance(it, (list, tuple)):
                txt, tc, bold = str(it[0]), darken_text_hex(it[1], "#1e293b"), bool(it[2])
            else:
                txt, tc, bold = str(it), "#1e293b", False
            fw = "700" if bold else "500"
            cards_svg += f'<text x="{cx+8}" y="{ys[j]}" font-size="9.0" fill="{tc}" font-weight="{fw}">{html_mod.escape(clean_svg_text(txt))}</text>'
        if arrow_col:
            ax = cx + cw + 4
            cards_svg += f'<polygon points="{ax},81 {ax+10},85 {ax},89" fill="{arrow_col}"/>'

    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_a4}</div>
      <div class="chart-sub">{sub_a4}</div>
      <svg viewBox="0 0 850 268" width="100%" role="img" aria-label="{title_a4}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="268" fill="#ffffff" rx="6"/>
        <text x="16" y="22" font-size="10.0" fill="#0f172a" font-weight="700">A. {horizon}需要核对的事件</text>
        {cards_svg}
        <text x="16" y="162" font-size="10.0" fill="#0f172a" font-weight="700">B. 本期体检得分与风险评级</text>
        <rect x="16" y="173" width="820" height="26" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2" rx="4"/>
        <text x="426" y="190" text-anchor="middle" font-size="10.0" fill="#1e293b" font-weight="700">体检得分 {score_s}　｜　本期报告采用 {tier_s}</text>
        <rect x="16" y="218" width="820" height="40" fill="#f8fafc" stroke="#cbd5e1" stroke-width="0.9" rx="4"/>
        <text x="426" y="234" text-anchor="middle" font-size="9.0" fill="#0f172a" font-weight="700">{line1}</text>
        <text x="426" y="250" text-anchor="middle" font-size="9.0" fill="#475569">{line2}</text>
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>{takeaway_a4}</div>
      <div class="chart-note">{note_a4}</div>
    </div>
    '''


def svg_chart_a5_targets_and_math(meta_override: dict | None = None) -> str:
    """Chart A5: CSI 300 2027 Scenarios + 21-Year Gold Math"""
    meta = load_meta(meta_override)
    cl = meta.get("chart_live", {})
    if not cl.get("csi300") or not cl.get("as_of_short"):
        return missing_chart_data("沪深 300 情景与组合回测")
    as_short = html_mod.escape(clean_svg_text(str(cl.get("as_of_short") or "原刊观察")))
    c3_now = int(round(float(cl["csi300"])))
    bands = [
        ("极端压力 ●●○○○○○○○○", 3500, 3700, 3600, "#D55E00"),
        ("长期震荡 ●○○○○○○○○○", 3800, 4200, 4000, "#64748b"),
        ("基准修复 ●●●●●○○○○○", 4300, 4550, 4425, "#0072B2"),
        ("高盛 2027 年目标",          4500, 4500, 4500, "#0284c7"),
        ("摩根士丹利 2027 年目标",    4550, 4550, 4550, "#009E73"),
        ("乐观大涨 ●●○○○○○○○○", 4800, 5064, 4932, "#15803d"),
    ]

    def x_c(val: float) -> float:
        clamped = max(3350, min(5250, val))
        return round(176 + ((clamped - 3300) / 2050.0) * 218, 1)

    x_now = x_c(c3_now)
    left = f'<line x1="{x_now}" y1="42" x2="{x_now}" y2="210" stroke="#D55E00" stroke-width="1.5" stroke-dasharray="4,3"/>'
    left += f'<text x="{x_now}" y="36" text-anchor="middle" font-size="9.0" fill="#b54900" font-weight="700">{as_short} {c3_now:,}</text>'
    for v in [3500, 4000, 4500, 5000]:
        xv = x_c(v)
        left += f'<line x1="{xv}" y1="44" x2="{xv}" y2="210" stroke="#f1f5f9" stroke-width="1"/>'
        left += f'<text x="{xv}" y="224" text-anchor="middle" font-size="9.0" fill="#475569">{v:,}</text>'

    for i, (nm, lo, hi, mid, col) in enumerate(bands):
        y = 52 + i * 26.5
        x1, x2, xm = x_c(lo), x_c(hi), x_c(mid)
        pct = ((mid - c3_now) / max(1.0, float(c3_now))) * 100.0
        txt_col = darken_text_hex(col)
        left += f'<text x="169" y="{y+10}" text-anchor="end" font-size="9.0" fill="#1e293b" font-weight="600">{nm}</text>'
        left += f'<line x1="{x1}" y1="{y+6}" x2="{x2}" y2="{y+6}" stroke="{col}" stroke-width="5.0" opacity="0.28" stroke-linecap="round"/>'
        left += f'<circle cx="{xm}" cy="{y+6}" r="4.0" fill="{col}"/>'
        lbl = f"{mid:,} ({pct:+.0f}%)"
        if i == 0:
            left += f'<text x="{xm}" y="{y-2}" text-anchor="middle" font-size="9.0" fill="{txt_col}" font-weight="700">{lbl}</text>'
        else:
            left += f'<text x="{x2+5}" y="{y+9.5}" font-size="9.0" fill="{txt_col}" font-weight="700">{lbl}</text>'

    cards = [
        ("2006–2026.11 年化收益（含2026回调）", "纯股债 7.65%", "加15%黄金 8.12%", "相差 0.47 个百分点", "#007a59"),
        ("2006–2025 长期年化收益", "纯股债 8.21%", "加15%黄金 8.89%", "相差 0.68 个百分点", "#007a59"),
        ("历史上最惨一年跌了多少（越少越好）", "纯股债 -21.2%", "加15%黄金 -18.3%", "相差约 3 个百分点", "#0072B2"),
        ("每承担 1 份波动换来的回报（性价比）", "纯股债 0.349", "加15%黄金 0.391", "综合性价比 +12%", "#7c3aed"),
    ]
    right = ""
    for i, (title_c, v1, v2, badge, col) in enumerate(cards):
        y = 42 + i * 47
        right += f'<rect x="466" y="{y}" width="370" height="39" fill="#f8fafc" stroke="#e2e8f0" stroke-width="0.9" rx="5"/>'
        right += f'<text x="476" y="{y+15}" font-size="9.0" fill="#0f172a" font-weight="700">{title_c}</text>'
        right += f'<text x="826" y="{y+15}" text-anchor="end" font-size="9.0" fill="{col}" font-weight="700">{badge}</text>'
        right += f'<text x="476" y="{y+31}" font-size="9.0" fill="#475569">{v1}  →  <tspan fill="{col}" font-weight="800">{v2}</tspan></text>'

    title_a5 = _norm_chart_title("原刊对 2027 年的沪深 300 情景估计与历史组合比较")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_a5}</div>
      <div class="chart-sub">左：沪深 300 四大情景（圆点为作者分配的情景权重）与外资目标 ｜ 右：原刊人民币组合回测摘要</div>
      <svg viewBox="0 0 850 236" width="100%" role="img" aria-label="{title_a5}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="236" fill="#ffffff" rx="6"/>
        <text x="16" y="20" font-size="9.8" fill="#0f172a" font-weight="700">A. 沪深 300 2027 年情景与主流外资目标</text>
        <text x="466" y="20" font-size="9.8" fill="#0f172a" font-weight="700">B. 原刊回测的两种组合（右侧组合黄金占 15%）</text>
        <line x1="454" y1="10" x2="454" y2="226" stroke="#e2e8f0" stroke-width="1.2"/>
        {left}
        {right}
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>左侧给出原刊当时设想的几种可能走势，圆点是主观权重。右侧引自黄金主报告，其历史结果取决于权重、指数、调仓和费用。</div>
      <div class="chart-note">机构目标为原刊引述点位。组合终值和风险指标来自黄金主报告，原刊未附可独立复算的逐期收益与调仓记录。</div>
    </div>
    '''


def svg_chart_a6_sector_heatmap(meta_override: dict | None = None) -> str:
    """Chart A6: 16 Shenwan Sectors Return vs Main Capital Net Flow (Nested a6 Priority + Unified Scale)"""
    cl = load_meta(meta_override).get("chart_live", {})
    a6_nest = cl.get("a6") if isinstance(cl.get("a6"), dict) else {}
    as_short = html_mod.escape(clean_svg_text(str(a6_nest.get("date_short") or cl.get("a6_date_short") or "本期观察")))
    as_full = html_mod.escape(clean_svg_text(str(cl.get("as_of_full", "见本期来源"))))
    total_flow = html_mod.escape(clean_svg_text(str(
        a6_nest.get("sectors_total_flow") or cl.get("sectors_total_flow") or "待核"
    )))
    sectors = a6_nest.get("sectors") or cl.get("sectors")
    if not sectors:
        return missing_chart_data("申万行业涨跌与资金净额")
    n = len(sectors)
    row_h = 21.5
    svg_h = int(60 + n * row_h)

    x_pct0 = 186
    x_flw0 = 532
    max_p_pos = max([float(s["pct"]) for s in sectors if float(s["pct"]) >= 0] + [1.0])
    max_p_neg = max([abs(float(s["pct"])) for s in sectors if float(s["pct"]) < 0] + [0.5])
    px_pct = min(166.0 / max_p_pos, 50.0 / max_p_neg)

    max_f_pos = max([float(s["flow"]) for s in sectors if float(s["flow"]) >= 0] + [10.0])
    max_f_neg = max([abs(float(s["flow"])) for s in sectors if float(s["flow"]) < 0] + [5.0])
    px_flw = min(176.0 / max_f_pos, 72.0 / max_f_neg)

    bg_rects = ""
    bars = ""
    for i, s in enumerate(sectors):
        y = 42 + i * row_h
        nm = html_mod.escape(clean_svg_text(str(s["name"])))
        pct = float(s["pct"])
        flw = float(s["flow"])
        is_contra = bool(s.get("highlight")) or (s.get("camp") == "def" and pct < 0 and flw >= 5.0)
        if is_contra:
            bg_rects += f'<rect x="10" y="{y-2}" width="830" height="{row_h-1}" fill="#fefce8" stroke="#facc15" stroke-width="0.9" rx="3"/>'

        bars += f'<text x="124" y="{y+12.5}" text-anchor="end" font-size="9.3" fill="{"#92400e" if is_contra else "#1e293b"}" font-weight="{"800" if is_contra else "600"}">{nm}</text>'
        if pct >= 0:
            w = max(round(pct * px_pct, 1), 2.0)
            col = "#c94a4a" if pct >= 2.5 else "#e67e22"
            txt_col = "#b91c1c" if pct >= 2.5 else "#b45309"
            bars += f'<rect x="{x_pct0}" y="{y+1.5}" width="{w}" height="13" fill="{col}" opacity="0.86" rx="2"/>'
            bars += f'<text x="{x_pct0+w+5}" y="{y+12.5}" font-size="9.0" fill="{txt_col}" font-weight="700">▲+{pct:.2f}%</text>'
        else:
            w = max(round(abs(pct) * px_pct, 1), 2.0)
            bars += f'<rect x="{x_pct0-w}" y="{y+1.5}" width="{w}" height="13" fill="#0f766e" opacity="0.86" rx="2"/>'
            bars += f'<text x="{x_pct0+5}" y="{y+12.5}" font-size="9.0" fill="#0f766e" font-weight="700">▼{pct:.2f}%</text>'

        if flw >= 0:
            wf = max(round(flw * px_flw, 1), 2.0)
            fcol = "#b45309" if is_contra else "#0072B2"
            bars += f'<rect x="{x_flw0}" y="{y+1.5}" width="{wf}" height="13" fill="{fcol}" opacity="0.85" rx="2"/>'
            lbl_f = f"+{flw:.1f}亿"
            if is_contra and flw > 0:
                lbl_f += "（净流入）"
            bars += f'<text x="{x_flw0+wf+5}" y="{y+12.5}" font-size="9.0" fill="{fcol}" font-weight="700">{lbl_f}</text>'
        else:
            wf = max(round(abs(flw) * px_flw, 1), 2.0)
            bars += f'<rect x="{x_flw0-wf}" y="{y+1.5}" width="{wf}" height="13" fill="#64748b" opacity="0.85" rx="2"/>'
            bars += f'<text x="{x_flw0+5}" y="{y+12.5}" font-size="9.0" fill="#475569" font-weight="700">{flw:.1f}亿</text>'

    axes = (
        f'<line x1="442" y1="10" x2="442" y2="{svg_h-12}" stroke="#e2e8f0" stroke-width="1.2"/>'
        f'<line x1="{x_pct0}" y1="36" x2="{x_pct0}" y2="{svg_h-14}" stroke="#334155" stroke-width="1.1"/>'
        f'<line x1="{x_flw0}" y1="36" x2="{x_flw0}" y2="{svg_h-14}" stroke="#334155" stroke-width="1.1"/>'
    )
    title_a6 = _norm_chart_title(
        a6_nest.get("title") or cl.get("a6_title")
        or "申万行业涨跌与主力资金净额"
    )
    sub_a6 = html_mod.escape(clean_svg_text(str(
        a6_nest.get("sub") or cl.get("a6_sub")
        or f"{as_short} 申万 {n} 个行业（左：当日涨跌 ▲红涨 ▼青跌 ｜ 右：主力净流向，全市场 {total_flow}）"
    )))
    takeaway = html_mod.escape(clean_svg_text(str(
        a6_nest.get("takeaway") or cl.get("a6_takeaway")
        or "左列显示行业涨跌，右列显示按数据来源口径统计的主力资金净额。"
    )))
    note_a6 = html_mod.escape(clean_svg_text(str(
        a6_nest.get("note") or cl.get("a6_note")
        or f"数据口径：{as_short} 行业收盘与来源所列资金统计，文档截点 {as_full}。"
    )))

    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_a6}</div>
      <div class="chart-sub">{sub_a6}</div>
      <svg viewBox="0 0 850 {svg_h}" width="100%" role="img" aria-label="{title_a6}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="{svg_h}" fill="#ffffff" rx="6"/>
        {bg_rects}
        <text x="16" y="23" font-size="9.8" fill="#0f172a" font-weight="700">A. 行业涨跌（%）</text>
        <text x="458" y="23" font-size="9.8" fill="#0f172a" font-weight="700">B. 主力资金净额（亿元）</text>
        {axes}
        {bars}
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>{takeaway}</div>
      <div class="chart-note">{note_a6}</div>
    </div>
    '''


def svg_chart_a7_stock_quadrant(meta_override: dict | None = None) -> str:
    """Chart A7: 19 Representative A-Share Stocks 4-Quadrant Map (Full Nested a7 Override + 11/24 Multiples)"""
    cl = load_meta(meta_override).get("chart_live", {})
    a7_nest = cl.get("a7") if isinstance(cl.get("a7"), dict) else {}
    pool_cnt = int(cl.get("stock_pool_count", 76))
    pts = a7_nest.get("points") or DEFAULT_A7_POINTS

    title_a7 = _norm_chart_title(
        a7_nest.get("title") or cl.get("a7_title")
        or "A 股精选 19 只核心龙头“贵不贵 × 赚不赚钱”四象限地图（一眼分清谁便宜、谁泡沫）"
    )
    sub_a7 = html_mod.escape(clean_svg_text(str(
        a7_nest.get("sub") or cl.get("a7_sub")
        or f"横轴：从左到右越来越贵（严格按 11/24 市盈率递增） ｜ 纵轴：业绩与安全垫越强（颜色 + 形状双编码，全量 {pool_cnt} 只见下表）"
    )))
    takeaway_a7 = html_mod.escape(clean_svg_text(str(
        a7_nest.get("takeaway") or cl.get("a7_takeaway")
        or "左上角藏着最多宝藏——工行/建行/海油/美的/宁德便宜稳健适合当下打底，紫金/盐湖/工业富联适合 12 月底主攻；而左下红叉长鑫（550 亿大解禁）与右下角宇树（约 518 倍）则是普通人最该避开的雷区。"
    )))
    note_a7 = html_mod.escape(clean_svg_text(str(
        a7_nest.get("note") or cl.get("a7_note")
        or "数据口径：2026 年 11 月 24 日官方收盘价与 2026 三季报公开业绩（注：长鑫虽账面市盈率不高，但 2027 年 1 月 27 日 550 亿网下配售解禁使其安全边际落入高危红叉）。"
    )))

    dots = ""
    for item in pts:
        nm, x, y, sh, col_raw, dx, dy, anc_raw = item
        col = sanitize_hex_color(col_raw, "#334155")
        txt_col = darken_text_hex(col)
        anc = sanitize_svg_anchor(anc_raw, "start")
        dots += svg_shape(str(sh), float(x), float(y), col)
        dots += f'<text x="{float(x)+float(dx)}" y="{float(y)+float(dy)}" text-anchor="{anc}" font-size="9.0" fill="{txt_col}" font-weight="700">{html_mod.escape(clean_svg_text(str(nm)))}</text>'

    return f'''
    <div class="chart-box">
      <div class="chart-title">{title_a7}</div>
      <div class="chart-sub">{sub_a7}</div>
      <svg viewBox="0 0 850 322" width="100%" role="img" aria-label="{title_a7}" font-family="PingFang SC, Hiragino Sans GB, sans-serif" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="850" height="322" fill="#ffffff" rx="6"/>
        <rect x="34" y="34" width="406" height="132" fill="#f0fdf4" opacity="0.72"/>
        <rect x="440" y="34" width="394" height="132" fill="#eff6ff" opacity="0.72"/>
        <rect x="34" y="166" width="406" height="110" fill="#fffbeb" opacity="0.65"/>
        <rect x="440" y="166" width="394" height="110" fill="#fef2f2" opacity="0.75"/>
        <line x1="440" y1="34" x2="440" y2="276" stroke="#94a3b8" stroke-width="1.2" stroke-dasharray="4,3"/>
        <line x1="34" y1="166" x2="834" y2="166" stroke="#94a3b8" stroke-width="1.2" stroke-dasharray="4,3"/>
        <rect x="34" y="34" width="800" height="242" fill="none" stroke="#cbd5e1" stroke-width="1"/>
        <text x="44" y="50" font-size="9.0" fill="#166534" font-weight="800">● 黄金性价比区：估值便宜 + 赚钱给力</text>
        <text x="824" y="50" text-anchor="end" font-size="9.0" fill="#1e40af" font-weight="800">◆ 高成长偏贵区：好公司但等回调/解锁</text>
        <text x="44" y="268" font-size="9.0" fill="#92400e" font-weight="800">▲ 底部磨底/事件或解禁扰动区：耐心排雷</text>
        <text x="824" y="268" text-anchor="end" font-size="9.0" fill="#991b1b" font-weight="800">× 泡沫/减速/高危区：新手坚决绕开</text>
        <text x="34" y="24" font-size="9.0" fill="#475569" font-weight="700">↑ 纵轴越高 = 业绩增速与筹码安全垫越高</text>
        <text x="44" y="292" font-size="9.0" fill="#475569" font-weight="600">← 极便宜（8–15年回本）</text>
        <text x="440" y="292" text-anchor="middle" font-size="9.0" fill="#475569" font-weight="600">估值合理分界（约 25–30 倍）</text>
        <text x="824" y="292" text-anchor="end" font-size="9.0" fill="#b91c1c" font-weight="600">极贵/泡沫（100–500 倍）→</text>
        {dots}
        <rect x="34" y="300" width="800" height="18" fill="#f8fafc" stroke="#e2e8f0" stroke-width="0.7" rx="3"/>
        <text x="434" y="313" text-anchor="middle" font-size="9.0" fill="#334155" font-weight="600">图例：<tspan fill="#007a59" font-weight="800">●</tspan> 当下底座（可逢低配） ｜ <tspan fill="#0072B2" font-weight="800">◆</tspan> 未来主攻（已上锁，等转绿/回调） ｜ <tspan fill="#b45309" font-weight="800">▲</tspan> 分歧观察 ｜ <tspan fill="#b54900" font-weight="800">×</tspan> 高危回避（不碰）</text>
      </svg>
      <div class="chart-takeaway"><span class="vtag vt-tip">要</span><strong>一句话看懂这张图：</strong>{takeaway_a7}</div>
      <div class="chart-note">{note_a7}</div>
    </div>
    '''


def main() -> None:
    if "--check" in sys.argv[1:]:
        meta = load_meta()
        md_path = resolve_flagship_md(meta)
        assert md_path.exists(), f"Missing {md_path}"
        for fn in (
            svg_chart_a1_cycles,
            svg_chart_a2_split_and_futures,
            svg_chart_a3_macro_k_split,
            svg_chart_a4_clock,
            svg_chart_a5_targets_and_math,
            svg_chart_a6_sector_heatmap,
            svg_chart_a7_stock_quadrant,
        ):
            assert "<svg" in fn(meta)
        print(f"A-Share pure-web SVG check OK: {md_path.name} (7 vector charts ready)")
        return
    print("Pure-web mode: build_a_share_pdf.py exports SVG charts A1–A7 for scripts/build_site.py.")


if __name__ == "__main__":
    main()

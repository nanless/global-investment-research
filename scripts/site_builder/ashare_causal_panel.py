"""Render the Six-Ring Global Causal Factor Radar & 4-Layer A-Share Real-Time Valuation Panel.

Displays quantitatively how global/regional spillovers (Korea, Taiwan, Japan, EU, resources,
shipping, Middle East), US/China liquidity & credit, China microstructure, sector crowding,
and live exchange disclosures adjust valuation and 5d/20d risk cones across ALL A-share
indices, Shenwan L1 sectors, onshore ETFs (strict Gold red-light compliance mutex), and
A-share core stocks, backed by a strictly causal 5d/20d conformal backtest scorecard.
"""

from __future__ import annotations

import html as _html
import re
from typing import Any

from .global_all_asset_panel import (
    equity_current_valuation,
    equity_risk_cell,
    equity_status,
    equity_valuation_cell,
    equity_valuation_components,
)


def _esc(val: Any) -> str:
    return _html.escape(str(val if val is not None else ""), quote=True)


def _fmt_signed(val: Any, suffix: str = "%", digits: int = 2) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "待核"
    return f"{val:+.{digits}f}{suffix}"


def _fmt_num(val: Any, suffix: str = "", digits: int = 2) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _val_cls(val: Any) -> str:
    """Semantic valuation color class matching status chips (green=cheap/favorable, red=expensive/pressure)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return ""
    if val >= 0.05:
        return "val-pos"
    if val <= -0.05:
        return "val-neg"
    return ""


def _status_chip(status_zh: str) -> str:
    """Map valuation/action verdict to clean non-colliding status chip (fixes R4 Review H2!)."""
    s = str(status_zh or "")
    if "红灯禁买" in s or "黄金红灯锁" in s or "高估警戒" in s:
        cls = "chip-danger"
    elif "偏高溢价" in s or "偏贵" in s or "偏高" in s:
        cls = "chip-warn"
    elif "高溢价" in s or "LOF警戒" in s:
        cls = "chip-danger"
    elif "明显低估" in s or "偏低" in s:
        cls = "chip-ok"
    else:
        cls = "chip-neutral"
    return f'<span class="status-chip {cls}">{_esc(s)}</span>'


def _clean_short_label(text: str, max_len: int = 16) -> str:
    """Strip parenthetical English acronyms cleanly and avoid cutting mid-number or leaving unclosed parens."""
    s = re.sub(r"[（(][^）)]{1,40}[）)]", "", str(text or "")).strip()
    s = re.sub(r"\s+", " ", s)
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    # Avoid chopping in the middle of a decimal/integer number
    if cut and cut[-1].isdigit() and max_len < len(s) and (s[max_len].isdigit() or s[max_len] == "."):
        cut = re.sub(r"\d+(?:\.\d*)?$", "", cut).rstrip()
    # Remove any dangling opener
    cut = re.sub(r"[（(\[/、，,·\s]+$", "", cut)
    return (cut or s[:max_len]) + "…"


def _driver_pills(
    drivers: list[dict[str, Any]],
    *,
    limit: int = 3,
    skip_direct: bool = False,
    suppress_directional: bool = False,
) -> str:
    out: list[str] = []
    for d in drivers or []:
        if len(out) >= limit:
            break
        if skip_direct and d.get("is_direct_shock") and str(d.get("node_id") or "").startswith("COMPANY_"):
            continue
        full_nm = str(d.get("name_zh") or "")
        if not full_nm:
            continue
        short_nm = _clean_short_label(full_nm, max_len=14)
        if suppress_directional:
            tag = f"{short_nm}（波动观察）"
        elif d.get("vol_only"):
            tag = f"{short_nm}（波动警戒）"
        else:
            eff = d.get("eff_val_pct")
            if not isinstance(eff, (int, float)):
                eff = float(d.get("val_pct") or 0.0) - float(d.get("haircut_pct") or 0.0)
            tag = f"{short_nm} {eff:+.1f}%"
        out.append(f'<span class="causal-driver-pill" title="{_esc(full_nm)}">{_esc(tag)}</span>')
    return f'<div class="causal-driver-list">{"".join(out)}</div>' if out else "—"


def _etf_filter_bucket(row: dict[str, Any]) -> str:
    ch = str(row.get("channel") or "")
    ac = str(row.get("asset_class") or "")
    if ac == "gold":
        return "gold"
    if ch in ("境内QDII", "境内非QDII港股通"):
        return "crossborder"
    if ac in ("fixed_income", "cash_mmf"):
        return "rates"
    if ac == "convertible_bond":
        return "cb"
    if ac == "commodity":
        return "commodity"
    return "cn_equity"


def _render_radar(
    active_nodes: list[dict[str, Any]],
    *,
    compact: bool,
    suppress_directional: bool = False,
) -> str:
    """Render active global causal radar with strictly aligned bearish/bullish/compliance badges (fixes C1!)."""
    items = active_nodes[:8] if compact else active_nodes[:18]
    if not items:
        return ""
    cards: list[str] = []
    for n in items:
        sat = float(n.get("saturated_intensity") or 0.0)
        vonly = float(n.get("vol_only_intensity") or 0.0)
        impact = str(n.get("a_share_impact") or "")
        ring_zh = str(n.get("ring_short_zh") or "")
        full_nm = str(n.get("name_zh") or "")
        clean_nm = _clean_short_label(full_nm, max_len=24)
        srcs = n.get("sources") or []
        src0 = str((srcs[0] or {}).get("title_zh") or "") if srcs else ""

        if impact == "compliance_lock":
            badge_cls, badge_txt = "chip-danger", "红灯禁买锁"
        elif suppress_directional:
            mag = vonly if vonly > 0.0 else abs(sat)
            badge_cls = "chip-warn" if mag >= 0.05 else "chip-neutral"
            badge_txt = f"事件波动 {mag:.2f}"
        elif impact == "bearish":
            badge_cls, badge_txt = "chip-danger", f"偏空承压 {abs(sat):.2f}"
        elif impact == "bullish":
            badge_cls, badge_txt = "chip-ok", f"偏多托底 {abs(sat):.2f}"
        elif impact == "vol_only" or abs(sat) < 0.05:
            badge_cls, badge_txt = "chip-warn", f"事件波动 {vonly:.2f}"
        else:
            badge_cls, badge_txt = "chip-neutral", f"中性 {sat:+.2f}"

        cards.append(
            f'<div class="causal-radar-card" title="{_esc(n.get("mechanism_zh") or full_nm)}">'
            '<div class="causal-radar-top">'
            f'<span class="code-tag">{_esc(ring_zh)}</span>'
            f'<span class="status-chip {badge_cls}">{_esc(badge_txt)}</span>'
            "</div>"
            f'<div class="causal-radar-name">{_esc(clean_nm)}</div>'
            f'<div class="causal-radar-src">{_esc(_clean_short_label(src0, max_len=44))}</div>'
            "</div>"
        )
    return '<div class="causal-radar-grid">' + "".join(cards) + "</div>"


def _render_indices_table(indices: list[dict[str, Any]], *, suppress_directional: bool = False) -> str:
    rows: list[str] = []
    for r in indices:
        pe_txt = _fmt_num(r.get("est_pe"), "倍", 1) if r.get("est_pe") is not None else "债底锚"
        erp_txt = f"股权风险溢价 {_fmt_num(r.get('erp_pct'), '%', 1)}" if r.get("erp_pct") is not None else "转债价格分位"
        if suppress_directional:
            comp_cells = '<td class="num-cell">—</td><td class="num-cell">—</td><td class="num-cell">—</td>'
            val_cell = '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
        else:
            comp_cells = equity_valuation_components(r, "base_mispricing_pct", "liquidity_val_adj_pct", "news_spillover_val_adj_pct")
            val_cell = equity_valuation_cell(r)
        rows.append(
            "<tr>"
            f'<td><strong>{_esc(r.get("name"))}</strong> <span class="code-tag">{_esc(r.get("code"))}</span>'
            f'<div class="sec-sub">{_esc(pe_txt)} · {_esc(erp_txt)}</div></td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(r)}'
            f'<td>{_status_chip(equity_status(r))}'
            f'{_driver_pills(r.get("top_drivers") or [], limit=2, suppress_directional=suppress_directional) if equity_current_valuation(r) is not None else ""}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>A股核心指数</th>"
        '<th class="num-cell">基础估值锚</th>'
        '<th class="num-cell">流动性修正</th>'
        '<th class="num-cell">新闻/全球外溢</th>'
        f'<th class="num-cell">{"方向授权状态" if suppress_directional else "本期相对估值"}</th>'
        '<th class="num-cell">5日80%区间</th>'
        "<th>证据状态与因子</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def _render_sectors_table(
    sectors: list[dict[str, Any]],
    *,
    compact: bool,
    suppress_directional: bool = False,
) -> str:
    omitted = max(0, len(sectors) - 12) if compact else 0
    top_part = sectors[:6] if (compact and omitted > 0) else sectors
    bot_part = sectors[-6:] if (compact and omitted > 0) else []

    def _row_html(r: dict[str, Any]) -> str:
        crowd = str(r.get("crowded_level") or "正常")
        crowd_chip = (
            f'<span class="status-chip chip-danger">{_esc(crowd)}</span>'
            if crowd == "高度拥挤"
            else (
                f'<span class="status-chip chip-warn">{_esc(crowd)}</span>'
                if crowd == "偏热警戒"
                else f'<span class="sec-sub">{_esc(crowd)}</span>'
            )
        )
        if suppress_directional:
            comp_cells = '<td class="num-cell">—</td><td class="num-cell">—</td><td class="num-cell">—</td>'
            val_cell = '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
        else:
            comp_cells = equity_valuation_components(r, "base_mispricing_pct", "liquidity_val_adj_pct", "news_spillover_val_adj_pct")
            val_cell = equity_valuation_cell(r)
        return (
            "<tr>"
            f'<td><strong>{_esc(r.get("sector_zh"))}</strong> <span class="code-tag">{_esc(r.get("code"))}</span>'
            f'<div class="sec-sub">{_esc(r.get("val_method_zh"))}</div></td>'
            f'<td class="num-cell">市盈 {_fmt_num(r.get("pe"), "", 1)} / 市净 {_fmt_num(r.get("pb"), "", 2)}'
            f'<div class="sec-sub">股息 {_fmt_num(r.get("dp_pct"), "%", 2)}</div></td>'
            f'<td class="num-cell">{_fmt_num(r.get("vol_share_pct"), "%", 2)}<div>{crowd_chip}</div></td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(r)}'
            f'<td>{_status_chip(equity_status(r))}'
            f'{_driver_pills(r.get("top_drivers") or [], limit=2, suppress_directional=suppress_directional) if equity_current_valuation(r) is not None else ""}</td>'
            "</tr>"
        )

    rows = [_row_html(r) for r in top_part]
    if bot_part:
        rows.append(
            f'<tr class="causal-sep-row"><td colspan="9">…… 首页精简展示部分行业，其余 {omitted} 个行业请点上方按钮查看全量表 ……</td></tr>'
        )
        rows.extend(_row_html(r) for r in bot_part)

    return (
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>申万一级行业</th>"
        '<th class="num-cell">估值倍数与股息参考</th>'
        '<th class="num-cell">成交占比/拥挤</th>'
        '<th class="num-cell">基础估值锚</th>'
        '<th class="num-cell">流动性修正</th>'
        '<th class="num-cell">新闻/外溢</th>'
        f'<th class="num-cell">{"方向授权状态" if suppress_directional else "本期相对估值"}</th>'
        '<th class="num-cell">5日80%区间</th>'
        "<th>证据状态与因子</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def _render_etfs_table(
    etfs: list[dict[str, Any]],
    *,
    compact: bool,
    gold_left_base_only: bool = False,
    suppress_directional: bool = False,
) -> str:
    if compact:
        featured_codes = {
            "510300", "588000", "512890", "512480", "512880", "512070",
            "511090", "511360", "511380", "518880", "161226", "513300",
            "513310", "513800", "520830", "159545",
        }
        items = [e for e in etfs if e.get("code") in featured_codes]
    else:
        items = etfs

    bucket_counts: dict[str, int] = {"all": len(items)}
    for e in items:
        bk = _etf_filter_bucket(e)
        bucket_counts[bk] = bucket_counts.get(bk, 0) + 1

    filter_bar = ""
    if not compact:
        pills = [
            ("all", f"全部 ({bucket_counts.get('all', 0)})"),
            ("cn_equity", f"A股权益 ({bucket_counts.get('cn_equity', 0)})"),
            ("crossborder", f"QDII与港股通 ({bucket_counts.get('crossborder', 0)})"),
            ("rates", f"债基与现金 ({bucket_counts.get('rates', 0)})"),
            ("cb", f"可转债 ({bucket_counts.get('cb', 0)})"),
            ("commodity", f"商品 ({bucket_counts.get('commodity', 0)})"),
            ("gold", f'{"黄金双轨管控" if gold_left_base_only else "黄金红灯锁"} ({bucket_counts.get("gold", 0)})'),
        ]
        btns = "".join(
            f'<button type="button" class="filter-pill{" active" if k == "all" else ""}" '
            f'aria-pressed="{"true" if k == "all" else "false"}" '
            f'data-causal-etf-cat="{k}">{_esc(lbl)}</button>'
            for k, lbl in pills
        )
        filter_bar = (
            '<div class="causal-toolbar">'
            f'<div class="filter-row">{btns}</div>'
            f'<input type="search" class="causal-search" data-causal-search="etf" placeholder="按代码、名称或状态筛选 {len(items)} 只境内基金（支持空格多词）…" aria-label="筛选境内基金">'
            f'<span class="sec-sub" data-causal-count="etf">显示 {len(items)} / {len(items)} 只</span>'
            "</div>"
        )

    rows: list[str] = []
    for e in items:
        bk = _etf_filter_bucket(e)
        row_code = str(e.get("code") or "").strip()
        hc = float(e.get("haircut_adj_pct") or 0.0)
        hc_txt = f"-{hc:.1f}%" if hc >= 0.1 else "0.0%"
        c5 = (e.get("cone_5d") or {}).get("factor_adjusted") or {}
        c5_txt = (
            f'{_fmt_signed(c5.get("lo80_pct"), digits=1)}～{_fmt_signed(c5.get("hi80_pct"), digits=1)}'
            if c5
            else "—"
        )
        search_txt = (
            f"{row_code} {e.get('name', '')} {e.get('channel', '')} "
            f"{e.get('val_method_zh', '')} {e.get('action_status_zh', '')}"
        ).lower()
        gold_label = (
            "实物金左侧Track A · 右侧锁0%"
            if (e.get("gold_locked") and gold_left_base_only and row_code in {"518660", "518850"})
            else (
                "黄金右侧锁 · 新仓0%"
                if (e.get("gold_locked") and gold_left_base_only)
                else ("黄金红灯 · 新仓0%" if e.get("gold_locked") else ("波动观察（未获方向授权）" if suppress_directional else "权益模型情景"))
            )
        )
        if suppress_directional:
            etf_val_cells = (
                '<td class="num-cell">—</td>'
                '<td class="num-cell">—</td>'
                '<td class="num-cell">—</td>'
                f'<td class="num-cell">{_esc(hc_txt)}</td>'
                f'<td class="num-cell"><span class="sec-sub">{_esc(gold_label)}</span></td>'
            )
        else:
            etf_val_cells = (
                f'<td class="num-cell {_val_cls(e.get("base_mispricing_pct"))}">{_fmt_signed(e.get("base_mispricing_pct"))}</td>'
                f'<td class="num-cell {_val_cls(e.get("liquidity_val_adj_pct"))}">{_fmt_signed(e.get("liquidity_val_adj_pct"))}</td>'
                f'<td class="num-cell {_val_cls(e.get("news_spillover_val_adj_pct"))}">{_fmt_signed(e.get("news_spillover_val_adj_pct"))}</td>'
                f'<td class="num-cell {"val-neg" if hc >= 1.0 else ""}">{_esc(hc_txt)}</td>'
                f'<td class="num-cell"><strong>{_fmt_signed(e.get("adjusted_mispricing_pct"))}</strong>'
                f'<div class="sec-sub">{_esc(gold_label)}</div></td>'
            )
        rows.append(
            f'<tr data-causal-row="etf" data-causal-cat="{bk}" data-causal-q="{_esc(search_txt)}">'
            f'<td><strong>{_esc(e.get("name"))}</strong> <span class="code-tag">{_esc(row_code)}</span>'
            f'<div class="sec-sub">{_esc(e.get("channel"))} · {_esc(e.get("val_method_zh"))}</div>'
            f'<a href="asset-news.html?asset_id=fund%3Aa-share%3A{_esc(row_code)}#asset-news-index">核对份额资料</a></td>'
            f'{etf_val_cells}'
            f'<td class="num-cell">{_esc(c5_txt)}</td>'
            "</tr>"
        )
    empty_row = '<tr class="causal-empty-row" data-causal-empty="etf" hidden><td colspan="7">未找到匹配的境内基金，请尝试清空筛选词或切换品种分类。</td></tr>'
    return (
        filter_bar
        + '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>境内 ETF（穿透估值与参考净值折溢价口径）</th>"
        '<th class="num-cell">基础锚</th>'
        '<th class="num-cell">流动性</th>'
        '<th class="num-cell">新闻/外溢</th>'
        '<th class="num-cell">溢价扣减</th>'
        f'<th class="num-cell">{"方向授权与风控状态" if suppress_directional else "权益模型估值情景"}</th>'
        '<th class="num-cell">5日模型情景（80%）</th>'
        "</tr></thead>"
        f'<tbody>{"".join(rows)}{empty_row}</tbody></table></div>'
    )


def _render_stocks_table(
    stocks: list[dict[str, Any]],
    *,
    compact: bool,
    suppress_directional: bool = False,
) -> str:
    if compact:
        featured_codes = {
            "600519", "601398", "601318", "600030", "300750", "600150",
            "600900", "601985", "600276", "603259", "300308", "688256",
            "600118", "600309", "601919", "601888",
        }
        items = [s for s in stocks if s.get("code") in featured_codes]
    else:
        items = stocks

    toolbar = (
        '<div class="causal-toolbar">'
        f'<input type="search" class="causal-search" data-causal-search="stock" placeholder="按代码、名称、申万行业或状态筛选 {len(items)} 只 A 股核心标的（支持空格多词）…" aria-label="筛选A股核心个股">'
        f'<span class="sec-sub" data-causal-count="stock">显示 {len(items)} / {len(items)} 只</span>'
        "</div>"
        if not compact
        else ""
    )

    rows: list[str] = []
    for s in items:
        current = equity_current_valuation(s) is not None
        pe_txt = f'市盈 {s["stock_pe"]:.1f} 倍' if isinstance(s.get("stock_pe"), (int, float)) else "安全锚估值"
        sw_txt = f'（行业基准 {s["peer_pe_benchmark"]:.1f} 倍）' if isinstance(s.get("peer_pe_benchmark"), (int, float)) else ""
        discs = s.get("live_disclosures") or []
        disc_html = "".join(
            f'<div class="causal-driver-pill" title="{_esc(d)}">公告：{_esc(_clean_short_label(d, max_len=20))}</div>'
            for d in discs[:2]
        )
        hc = float(s.get("haircut_adj_pct") or 0.0)
        hc_badge = f'<div class="causal-caveat">治理/风险折价 -{hc:.1f}%</div>' if current and hc >= 0.5 else ""
        cav = str(s.get("valuation_caveat_zh") or "")
        cav_html = f'<div class="causal-caveat">{_esc(cav)}</div>' if cav else ""
        is_gold_locked = bool(s.get("gold_locked"))
        status_zh = equity_status(s, gold_locked=is_gold_locked)
        search_txt = (
            f"{s.get('code', '')} {s.get('name', '')} {s.get('sector_zh', '')} {status_zh}"
        ).lower()
        if suppress_directional:
            comp_cells = '<td class="num-cell">—</td><td class="num-cell">—</td><td class="num-cell">—</td>'
            val_cell = '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
        else:
            comp_cells = equity_valuation_components(s, "base_mispricing_pct", "liquidity_val_adj_pct", "news_spillover_val_adj_pct")
            val_cell = equity_valuation_cell(s)
        rows.append(
            f'<tr data-causal-row="stock" data-causal-q="{_esc(search_txt)}">'
            f'<td><strong>{_esc(s.get("name"))}</strong> <span class="code-tag">{_esc(s.get("code"))}</span> '
            f'<span class="sec-sub">{_esc(s.get("sector_zh"))}</span>'
            f'<div class="sec-sub">{_esc(pe_txt)}{_esc(sw_txt)}</div>{hc_badge}{cav_html}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(s)}'
            f'<td>{_status_chip(status_zh)}{disc_html}'
            f'{_driver_pills(s.get("top_drivers") or [], limit=2, skip_direct=bool(discs), suppress_directional=suppress_directional) if current else ""}</td>'
            "</tr>"
        )
    empty_row = '<tr class="causal-empty-row" data-causal-empty="stock" hidden><td colspan="7">未找到匹配的 A 股标的，请尝试更换代码、行业或状态关键词。</td></tr>'
    return (
        toolbar
        + '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>A股核心个股（官方申万行业基准）</th>"
        '<th class="num-cell">基础估值锚</th>'
        '<th class="num-cell">流动性</th>'
        '<th class="num-cell">新闻/公告/外溢</th>'
        f'<th class="num-cell">{"方向授权状态" if suppress_directional else "本期相对估值"}</th>'
        '<th class="num-cell">5日80%区间</th>'
        "<th>证据状态、公告与因子</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}{empty_row}</tbody></table></div>'
    )


def _render_backtest_box(backtest: dict[str, Any] | None) -> str:
    if not isinstance(backtest, dict):
        return ""
    rows: list[str] = []
    for h_key, h_lbl in (("horizon_5d", "5 个交易日"), ("horizon_20d", "20 个交易日")):
        bt = backtest.get(h_key) or {}
        for t in bt.get("targets") or []:
            sk = t.get("crps_skill_vs_price_pct")
            rows.append(
                "<tr>"
                f'<td><strong>{_esc(t.get("name"))}</strong> <span class="code-tag">{_esc(t.get("code"))}</span></td>'
                f'<td>{_esc(h_lbl)}</td>'
                f'<td class="num-cell">{_fmt_num(t.get("crps_price_only"), "", 3)} → {_fmt_num(t.get("crps_factor_adjusted"), "", 3)}</td>'
                f'<td class="num-cell {_val_cls(sk)}"><strong>{_fmt_signed(sk)}</strong></td>'
                f'<td class="num-cell">{_fmt_num(t.get("cov80_price_only_pct"), "%", 1)} → {_fmt_num(t.get("cov80_factor_adjusted_pct"), "%", 1)}</td>'
                f'<td class="num-cell">{_fmt_num(t.get("effective_blocks"), " 区块", 1)} · 检验值 {_fmt_signed(t.get("dm_t_stat_hln"), "", 2)}</td>'
                f'<td>{_esc(t.get("verdict_zh"))}</td>'
                "</tr>"
            )
    if not rows:
        return ""
    return (
        '<div class="causal-bt-box">'
        '<div class="sec-head" style="margin-top:16px;">'
        '<div><h3>🧪 严格因果滚动验证：纯价格自适应基线 vs 跨市场/流动性因子融合</h3>'
        '<span class="sec-sub">每日预测仅用严格早于当日的跨市场与利率历史数据（零未来函数）；按连续分级概率误差（越低越准）打分，检验值为负代表融合更优，独立区块不足 4 个不宣称显著</span></div>'
        "</div>"
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>基准指数</th>"
        "<th>预测窗口</th>"
        '<th class="num-cell">概率误差（基准→融合）</th>'
        '<th class="num-cell">相对改进</th>'
        '<th class="num-cell">80%区间实测覆盖</th>'
        '<th class="num-cell">独立样本与检验</th>'
        "<th>客观结论</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        "</div>"
    )


def render_ashare_causal_panel(
    panoramic: dict[str, Any] | None,
    *,
    compact: bool = False,
    detail_href: str = "equity-accuracy.html#ashare-causal-panel",
    gold_left_base_only: bool = False,
    site_profile: str = "lab",
    track_promoted: bool = False,
) -> str:
    """Render the Six-Ring Global Causal Radar & 4-Layer A-Share Valuation Cockpit."""
    if not isinstance(panoramic, dict):
        return ""
    is_reader = site_profile == "reader"
    suppress_directional = is_reader and not track_promoted
    indices = panoramic.get("indices_12") or []
    sectors = panoramic.get("sectors_31") or []
    etfs = panoramic.get("onshore_etfs_116") or []
    stocks = panoramic.get("a_share_stocks_76") or []
    active_nodes = panoramic.get("active_factor_radar") or []
    cov = panoramic.get("coverage") or {}
    if not indices:
        return ""

    total_targets = len(indices) + len(sectors) + len(etfs) + len(stocks)
    heading = (
        '<div class="sec-head" id="sec-ashare-causal">'
        '<div><h3>🌐 全球事件·流动性·跨市场传导引擎（A 股本期估值与风险）</h3>'
        f'<span class="sec-sub">本期跟踪 {int(cov.get("factor_graph_nodes") or 54)} 个六圈层因果因子、{int(cov.get("global_events_ingested") or 0)} 条宏观/跨市/政策信号与 {int(cov.get("disclosures_parsed") or 0)} 条交易所公告，量化修正 {len(indices)} 指数 / {len(sectors)} 行业 / {len(etfs)} 境内基金 / {len(stocks)} 核心股</span></div>'
        f'<a class="btn btn-sm" href="{_esc(detail_href)}">展开全部 {total_targets} 只标的与因果回测 →</a>'
        "</div>"
        if compact
        else '<div class="sec-head" id="ashare-causal-panel">'
        f'<div><h3>🌐 全球事件·流动性·跨市场传导引擎（全量 {total_targets} 只 A 股生态标的估值与风险）</h3>'
        f'<span class="sec-sub">覆盖六大圈层（韩/台/日/欧/资源国/航运 → 美债实际利率与离岸拆借/私募信贷 → 国内货币信用财政 → 国家队/险资吃息/两融微结构 → 行业反内卷与拥挤度 → 交易所公告与参考净值折溢价），{"黄金执行左右双轨门控（实物金左侧Track A单轨管控·右侧与金矿新仓0%）" if gold_left_base_only else "黄金严格执行红灯禁买锁"}</span></div>'
        "</div>"
    )

    sign_legend = (
        '<div class="causal-legend">'
        '口径说明：当前 A 股模型处于<strong>波动观察（未获方向授权）</strong>状态，仅展示事件波动强度、已校准 5 日 80% 风险区间与证据状态，'
        '不展示未晋级方向性相对估值百分比；个股、行业和指数分别核对交易时点。'
        "</div>"
        if suppress_directional
        else (
            '<div class="causal-legend">'
            '口径说明：数值 <strong>+（绿）</strong> 代表相对锚点低估安全边际或利好上修，'
            '<strong>-（红）</strong> 代表相对偏贵、溢价扣减或利空承压（非当日涨跌幅）；'
            '个股、行业和指数的本期估值与风险分别核对交易时点。历史参考列明所用日期，当期资料待核时保留空缺。'
            "</div>"
        )
    )

    radar_html = _render_radar(active_nodes, compact=compact, suppress_directional=suppress_directional)
    idx_html = _render_indices_table(indices, suppress_directional=suppress_directional)
    sec_html = _render_sectors_table(sectors, compact=compact, suppress_directional=suppress_directional)
    etf_html = _render_etfs_table(
        etfs, compact=compact, gold_left_base_only=gold_left_base_only, suppress_directional=suppress_directional
    )
    stk_html = _render_stocks_table(stocks, compact=compact, suppress_directional=suppress_directional)
    bt_html = "" if compact else _render_backtest_box(panoramic.get("causal_backtest"))

    sec_lbl = f"{len(sectors)} 申万行业（首尾 12 览）" if compact else f"全部 {len(sectors)} 申万行业"
    etf_lbl = "核心代表基金（16 只）" if compact else f"全部 {len(etfs)} 境内 ETF"
    stk_lbl = "焦点核心股（16 只）" if compact else f"全部 {len(stocks)} A 股核心股"

    tabs_html = (
        '<div class="causal-tabs-wrap" data-causal-tabs="1">'
        '<div class="filter-row causal-tablist" role="tablist">'
        f'<button type="button" role="tab" aria-selected="true" class="filter-pill active" data-causal-tab="indices">全部 {len(indices)} 大 A 股指数</button>'
        f'<button type="button" role="tab" aria-selected="false" class="filter-pill" data-causal-tab="sectors">{_esc(sec_lbl)}</button>'
        f'<button type="button" role="tab" aria-selected="false" class="filter-pill" data-causal-tab="etfs">{_esc(etf_lbl)}</button>'
        f'<button type="button" role="tab" aria-selected="false" class="filter-pill" data-causal-tab="stocks">{_esc(stk_lbl)}</button>'
        "</div>"
        f'<div role="tabpanel" data-causal-pane="indices">{idx_html}</div>'
        f'<div role="tabpanel" data-causal-pane="sectors" hidden>{sec_html}</div>'
        f'<div role="tabpanel" data-causal-pane="etfs" hidden>{etf_html}</div>'
        f'<div role="tabpanel" data-causal-pane="stocks" hidden>{stk_html}</div>'
        "</div>"
    )
    if compact:
        tabs_block = (
            '<details class="rt-ashare-fold">'
            f'<summary class="rt-ashare-fold-sum">展开 A 股 {len(indices)} 指数 · 申万行业 · 核心基金 · 焦点股本期估值与风险明细 ▾</summary>'
            f"{tabs_html}"
            "</details>"
        )
    else:
        tabs_block = tabs_html

    return (
        '<div class="causal-panel">'
        f"{heading}"
        f"{sign_legend}"
        f"{radar_html}"
        f"{tabs_block}"
        f"{bt_html}"
        "</div>"
    )

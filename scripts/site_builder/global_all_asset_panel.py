"""Render the Global All-Asset Causal Valuation & Real-Time Prediction Cockpit (Phase P5).

Presents ALL 6 global asset universes side by side — A-Share (linked to the
dedicated 6-ring panel above), US Equities & Cross-Border ETFs, Hong Kong
Equities & Southbound ETFs, Non-US Global Satellites (Japan/Europe/Korea/Taiwan/
India/Saudi), Gold & Global Commodities, Sovereign Bonds/Credit/Convertibles/
REITs/Cash, and ALL 12 Mainland Personal Compliance Channels — with beginner-safe
summary cards on `index.html` and full searchable institutional drilldown tables
on `equity-accuracy.html#global-all-asset-panel`.

Strict zero-dependency pure-HTML rendering obeying every portal gate:
  - Zero backticks, zero internal jargon (`Tier 0-3`, `P0/P1`, `SSOT`, `RSI`, `Gate`).
  - Strict Gold red-light compliance mutex (`new_buy_allowed == False`) & PBOC
    `银发〔2026〕42号` 0% crypto read-only firewall (zero buy verbs on locked items).
  - Every CSS class explicitly declared in `scripts/web_assets/app.css`.
"""

from __future__ import annotations

import html as _html
from datetime import datetime
from math import isclose, isfinite
import re
from typing import Any

if __package__ and "." in __package__:
    from ..gir_core.time_cst import CST, parse_iso_aware
    from ..quote_sessions import valid_iso_date
    from ..source_links import is_https_source
else:
    from gir_core.time_cst import CST, parse_iso_aware
    from quote_sessions import valid_iso_date
    from source_links import is_https_source


_INTERNAL_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:Tier\s*[0-3]|P[0-3]|SSOT|RSI|Gate\s*[A-Z0-9]+|vol_only|new_buy_allowed)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

_US_METRIC_ZH: dict[str, str] = {
    "Annual_PE": "年报市盈率",
    "Fwd_PE": "前瞻市盈率",
    "NonGAAP_Fwd_PE": "非GAAP前瞻PE",
    "Fwd_PE_HyperDuration": "高久期前瞻PE",
    "MidCycle_Fwd_PE": "中周期前瞻PE",
    "MidCycle_Resource_PE": "资源中周期PE",
    "Normalized_MidCycle_PE": "景气归一PE",
    "ExCash_OpPE": "剔现经营PE",
    "PB_ROTCE": "市净率/ROTCE",
    "PB_CR": "市净率/综合成本率",
    "SOTP_PB": "分部市净率",
    "FRE_DE_Structural": "资管FRE估值",
    "AFFO": "调整营运资金AFFO",
    "Core_FFO": "核心FFO倍数",
    "EV_ARR_Rule40": "40法则营收倍数",
    "Distressed_CDS_Equity_Option": "高信用利差期权锚",
    "BTC_mNAV_ReadOnly": "加密只读净值锚",
}


def _clean_text(val: Any) -> str:
    s = str(val if val is not None else "").replace("`", "")
    s = _INTERNAL_SCRUB_RE.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _esc(val: Any) -> str:
    return _html.escape(_clean_text(val), quote=True)


def _fmt_signed(val: Any, suffix: str = "%", digits: int = 2) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "待核"
    return f"{val:+.{digits}f}{suffix}"


def _fmt_num(val: Any, suffix: str = "", digits: int = 2) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _val_cls(val: Any) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return ""
    if val >= 0.05:
        return "val-pos"
    if val <= -0.05:
        return "val-neg"
    return ""


def _status_chip(status_zh: str, *, lamp: str | None = None) -> str:
    s = _clean_text(status_zh)
    if lamp == "green":
        cls = "chip-ok"
    elif lamp == "red":
        cls = "chip-danger"
    elif lamp == "amber":
        cls = "chip-warn"
    elif lamp == "blue":
        cls = "chip-neutral"
    elif "现金防御盾" in s or "防御盾" in s:
        cls = "chip-ok"
    elif any(k in s for k in ("数据暂缺", "待复核")):
        cls = "chip-warn"
    elif any(k in s for k in ("红灯", "禁开", "禁买", "高危", "回避", "高估", "溢价警戒", "不可配", "加密只读", "锁")):
        cls = "chip-danger"
    elif any(k in s for k in ("偏贵", "偏高", "警戒", "警惕", "控仓", "谨慎", "待核", "观察")):
        cls = "chip-warn"
    elif ("0 绿灯" not in s) and any(k in s for k in ("低估", "偏低", "绿灯", "优选", "占优", "核心")):
        cls = "chip-ok"
    else:
        cls = "chip-neutral"
    return f'<span class="status-chip {cls}">{_esc(s or "中性观测")}</span>'


def _short_label(text: str, max_len: int = 14) -> str:
    s = re.sub(r"[（(][^）)]{1,40}[）)]", "", _clean_text(text)).strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    if cut and cut[-1].isdigit() and max_len < len(s) and (s[max_len].isdigit() or s[max_len] == "."):
        cut = re.sub(r"\d+(?:\.\d*)?$", "", cut).rstrip()
    cut = re.sub(r"[（(\[/、，,·\s]+$", "", cut)
    return (cut or s[:max_len]) + "…"


def _driver_pills(
    drivers: list[dict[str, Any]] | None,
    *,
    limit: int = 2,
    suppress_directional: bool = False,
) -> str:
    out: list[str] = []
    for d in drivers or []:
        if len(out) >= limit or not isinstance(d, dict):
            break
        full_nm = _clean_text(d.get("name_zh") or d.get("node_id") or "")
        if not full_nm:
            continue
        short_nm = _short_label(full_nm, max_len=13)
        if suppress_directional:
            tag = f"{short_nm}（波动观察）"
        elif d.get("vol_only"):
            tag = f"{short_nm}（波动警戒）"
        else:
            eff = d.get("eff_val_pct")
            if not isinstance(eff, (int, float)):
                eff = d.get("val_pct")
            if isinstance(eff, (int, float)):
                tag = f"{short_nm} {eff:+.1f}%"
            else:
                tag = short_nm
        out.append(f'<span class="causal-driver-pill" title="{_esc(full_nm)}">{_esc(tag)}</span>')
    return f'<div class="causal-driver-list">{"".join(out)}</div>' if out else "—"


def _cone_range_txt(cone: dict[str, Any] | None) -> str:
    if not isinstance(cone, dict):
        return "—"
    fa = cone.get("factor_adjusted") if isinstance(cone.get("factor_adjusted"), dict) else cone
    lo = fa.get("lo80_pct")
    hi = fa.get("hi80_pct")
    if lo is None:
        lo = fa.get("p10_pct")
    if hi is None:
        hi = fa.get("p90_pct")
    if lo is None:
        lo = fa.get("p10")
    if hi is None:
        hi = fa.get("p90")
    if any(type(value) not in (int, float) or not isfinite(value) for value in (lo, hi)) or lo > hi:
        return "—"
    return f"[{lo:+.1f}%, {hi:+.1f}%]"


def equity_current_valuation(row: dict[str, Any]) -> float | None:
    evidence = row.get("evidence_assessment") or {}
    price = evidence.get("price_evidence") or {}
    value = (evidence.get("decision_basis") or {}).get("relative_valuation_pct")
    if price.get("valuation_status") == "current" and type(value) in (int, float) and isfinite(value):
        return value
    return None


def equity_valuation_cell(row: dict[str, Any]) -> str:
    current = equity_current_valuation(row)
    if current is not None:
        return f'<td class="num-cell {_val_cls(current)}"><strong>{_fmt_signed(current)}</strong></td>'
    evidence = row.get("evidence_assessment") or {}
    price = evidence.get("price_evidence") or {}
    previous = (evidence.get("decision_basis") or {}).get("reference_valuation_pct")
    day = valid_iso_date(price.get("valuation_price_day"))
    reference = ""
    if price.get("valuation_status") == "stale" and day and type(previous) in (int, float) and isfinite(previous):
        reference = f'<div class="sec-sub">历史参考 {day} {_fmt_signed(previous)}</div>'
    return f'<td class="num-cell">本期待核{reference}</td>'


def equity_current_risk(row: dict[str, Any]) -> dict[str, Any] | None:
    evidence = row.get("evidence_assessment") or {}
    if (evidence.get("price_evidence") or {}).get("risk_status") != "current":
        return None
    return (evidence.get("market_risk") or {}).get("5")


def equity_risk_cell(row: dict[str, Any]) -> str:
    evidence = row.get("evidence_assessment") or {}
    price = evidence.get("price_evidence") or {}
    status = price.get("risk_status")
    if status == "current":
        bounds = _cone_range_txt(equity_current_risk(row))
        if bounds != "—":
            return f'<td class="num-cell">{_esc(bounds)}</td>'
    if status == "stale":
        day = valid_iso_date(price.get("risk_history_through"))
        bounds = _cone_range_txt((evidence.get("historical_risk") or {}).get("5"))
        if day and bounds != "—":
            return f'<td class="num-cell">本期待核<div class="sec-sub">历史参考 {day} {_esc(bounds)}</div></td>'
    return '<td class="num-cell">本期待核</td>'


def equity_status(row: dict[str, Any], *, gold_locked: bool = False) -> str:
    if gold_locked or row.get("gold_locked") is True:
        return "黄金红灯锁·新仓0%"
    decision = (row.get("evidence_assessment") or {}).get("decision_basis") or {}
    if decision.get("new_buy_allowed") is False:
        return "本期新增受限"
    return {
        "price_session_unresolved": "价格证据待核",
        "fundamentals_unresolved": "经营证据待核",
        "conflicting_evidence": "经营与估值证据有分歧",
        "risk_window_incomplete": "风险区间待核",
        "reviewed_axes": "多项证据已核",
    }.get(decision.get("conclusion"), "证据待核")


def equity_valuation_components(row: dict[str, Any], *keys: str) -> str:
    current = equity_current_valuation(row) is not None
    return "".join(f'<td class="num-cell">{_fmt_signed(row.get(key) if current else None)}</td>' for key in keys)


def _render_scoreboard_cards(
    scoreboard: list[dict[str, Any]],
    *,
    compact: bool,
    detail_href: str,
    models: dict[str, Any],
    is_reader: bool = False,
    promoted_by_track: dict[str, bool] | None = None,
) -> str:
    equity_anchors = {
        "a_share": ("ashare_panoramic", "indices_12", "000001"),
        "us_stock": ("us_panoramic", "indices", "SPX"),
        "hk_stock": ("hk_panoramic", "indices", "HSI"),
        "non_us_satellites": ("global_satellites_panoramic", "indices", "TOPIX"),
    }
    promo_map = promoted_by_track if isinstance(promoted_by_track, dict) else {}
    cards: list[str] = []
    for c in scoreboard or []:
        if not isinstance(c, dict):
            continue
        track_id = str(c.get("track_id") or "")
        promo_key = "fixed_income" if track_id == "rates_channels" else track_id
        track_promoted = bool(promo_map.get(track_id, promo_map.get(promo_key, False)))
        suppress_directional = is_reader and not track_promoted
        bt = c.get("backtest") or {}
        c5 = bt.get("cov80_5d_pct")
        c20 = bt.get("cov80_20d_pct")
        sk20 = bt.get("crps_skill_20d_pct")
        bt_parts: list[str] = []
        if isinstance(c5, (int, float)):
            bt_parts.append(f"5日80%覆盖 {c5:.1f}%")
        if isinstance(c20, (int, float)):
            bt_parts.append(f"20日 {c20:.1f}%")
        if not suppress_directional and isinstance(sk20, (int, float)):
            bt_parts.append(f"概率误差技巧 {sk20:+.1f}%")
        bt_line = " · ".join(bt_parts) if bt_parts else "实时样本持续积累中"

        status = str(c.get("status_zh") or "")
        equity = equity_anchors.get(track_id)
        if equity:
            model, group, code = equity
            rows = (models.get(model) or {}).get(group) or []
            anchor = next((row for row in rows if row.get("code") == code), {})
            adj = equity_current_valuation(anchor)
            status = equity_status(anchor)
            metric = "波动观察（未获方向授权）" if suppress_directional else f"本期相对估值 {_fmt_signed(adj)}"
        else:
            adj = c.get("adjusted_mispricing_pct")
            if suppress_directional:
                metric = "波动观察（未获方向授权）"
            else:
                metric = f"综合估值偏离 {_fmt_signed(adj)}" if isinstance(adj, (int, float)) else "利率与渠道综合评分"
        val_cls_txt = "" if suppress_directional else f" {_val_cls(adj)}" if _val_cls(adj) else ""
        adj_html = f'<span class="gaa-card-metric{val_cls_txt}">{_esc(metric)}</span>'
        cards.append(
            f'<div class="gaa-score-card" data-track-id="{_esc(track_id)}">'
            f'<div class="gaa-card-top"><strong>{_esc(c.get("title_zh"))}</strong>'
            f'{_status_chip(status)}</div>'
            f'<div class="gaa-card-anchor">{_esc(c.get("anchor_label_zh"))} · {adj_html}</div>'
            f'<div class="causal-radar-src">{_esc(c.get("scope_zh"))}</div>'
            f'<div class="causal-radar-src">历史回测：{_esc(bt_line)}</div>'
            "</div>"
        )
    if compact and is_reader:
        more_link = (
            '<div class="gaa-more-row">'
            '<a href="screener.html">筛选核心股 →</a> · '
            '<a href="etfs.html">检索全市场 ETF →</a> · '
            '<a href="channels.html">对比 12 大合规渠道 →</a> · '
            '<a href="scorecard.html">查看公开预测记分卡 →</a>'
            '</div>'
        )
    elif compact:
        more_link = (
            f'<div class="gaa-more-row"><a href="{_esc(detail_href)}">'
            "进入全球全资产估值与预测明细（全市场指数 · 行业 · 181 只 ETF · 231 只核心股 · 大宗商品 · 中美国债与 12 大渠道） →</a></div>"
        )
    else:
        more_link = ""
    return f'<div class="gaa-score-grid">{"".join(cards)}</div>{more_link}'


def _join_alerts(alerts: list[Any], *, limit: int = 2) -> str:
    cleaned = [
        _clean_text(a).rstrip("。；; ")
        for a in (alerts or [])[:limit]
        if _clean_text(a).strip("。；; ")
    ]
    return ("；".join(cleaned) + "。") if cleaned else ""


def _compact_cone_txt(cone: dict[str, Any] | None) -> str:
    """Compact unified 5d cone label (-3.6%～+5.0%) for screener/ETF pills."""
    if not isinstance(cone, dict):
        return ""
    fa = cone.get("factor_adjusted") if isinstance(cone.get("factor_adjusted"), dict) else cone
    lo = fa.get("lo80_pct")
    hi = fa.get("hi80_pct")
    if lo is None:
        lo = fa.get("p10_pct", fa.get("p10"))
    if hi is None:
        hi = fa.get("p90_pct", fa.get("p90"))
    if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
        return ""
    return f"{lo:+.1f}%～{hi:+.1f}%"


def _render_channels_12_strip(ch12: dict[str, Any] | None, *, compact: bool, link_prefix: str = "channels/") -> str:
    if not isinstance(ch12, dict):
        return ""
    ch_map = ch12.get("channels") or {}
    if not isinstance(ch_map, dict) or not ch_map:
        return ""
    if compact:
        pills: list[str] = []
        for cid, row in ch_map.items():
            if not isinstance(row, dict):
                continue
            sc = row.get("score")
            lamp = str(row.get("lamp") or "blue")
            if row.get("score_available") is False:
                sc_txt = "产品资料待核"
            else:
                sc_txt = f"{sc:.0f}分" if isinstance(sc, (int, float)) else "—"
            chip = _status_chip(sc_txt, lamp=lamp)
            href = f"{link_prefix}{cid}.html"
            pills.append(
                f'<a class="gaa-ch-pill" href="{_esc(href)}">'
                f'<span class="gaa-ch-name">{_esc(row.get("name_zh") or cid)}</span>'
                f"{chip}</a>"
            )
        return (
            '<div class="gaa-ch-strip-wrap">'
            '<div class="sec-sub">中国大陆 12 大个人合规投资渠道实时动态量化参考（0–100 分，已叠加黄金红灯锁与高溢价拦截；点击直达详评）：</div>'
            f'<div class="gaa-ch-strip">{"".join(pills)}</div>'
            "</div>"
        )

    rows_html: list[str] = []
    for cid, row in ch_map.items():
        if not isinstance(row, dict):
            continue
        sc = row.get("score")
        lamp = str(row.get("lamp") or "blue")
        lamp_zh = {"green": "绿灯首选", "blue": "蓝灯均衡", "amber": "黄灯谨慎", "red": "红灯警戒"}.get(lamp, "观察")
        if row.get("score_available") is False:
            score_cell = '<strong>产品资料待核</strong>'
        else:
            score_cell = f'<strong>{_fmt_num(sc, "分", 1)}</strong>'
        drivers = row.get("top_3_causal_drivers") or []
        drv_txt = "；".join(
            _short_label(str(d.get("name_zh") or d), max_len=16)
            if isinstance(d, dict)
            else _short_label(str(d), max_len=16)
            for d in drivers[:3]
        ) or "—"
        alert_str = _join_alerts(row.get("red_line_alerts") or [], limit=2)
        alert_html = f'<div class="causal-caveat">{_esc(alert_str)}</div>' if alert_str else ""
        href = f"{link_prefix}{cid}.html"
        rows_html.append(
            "<tr>"
            f'<td><a class="ch-score-link" href="{_esc(href)}"><strong>{_esc(row.get("name_zh") or cid)}</strong></a>'
            f'<div class="sec-sub">{_esc(row.get("compliance_badge") or "")}</div></td>'
            f'<td class="num-cell th-nowrap">{score_cell}</td>'
            f'<td class="th-nowrap">{_status_chip(lamp_zh, lamp=lamp)}</td>'
            f'<td>{_esc(row.get("summary_zh") or "—")}{alert_html}</td>'
            f'<td><div class="sec-sub">{_esc(drv_txt)}</div></td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>个人合规渠道</th><th class=\"th-nowrap\">动态评分</th><th class=\"th-nowrap\">状态灯</th><th>核心精算与合规结论</th><th>主导因果因子</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table></div>"
    )


def _render_us_pane(us: dict[str, Any] | None, *, suppress_directional: bool = False) -> str:
    if not isinstance(us, dict):
        return '<p class="sec-sub">美股全览数据暂未就绪。</p>'
    indices = us.get("indices") or []
    sectors = us.get("sectors") or []
    etfs = us.get("etfs") or []
    stocks = us.get("stocks") or []

    idx_rows: list[str] = []
    for x in indices:
        pe_txt = f"{x['est_fwd_pe']:.1f}x" if isinstance(x.get("est_fwd_pe"), (int, float)) else "波动曲面"
        erp_txt = _fmt_signed(x.get("erp_fwd_pct")) if isinstance(x.get("erp_fwd_pct"), (int, float)) else "—"
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(x, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(x)
        )
        idx_rows.append(
            "<tr>"
            f'<td><strong>{_esc(x.get("name"))}</strong> <span class="sec-sub">{_esc(x.get("code"))}</span></td>'
            f'<td class="num-cell">{_fmt_num(x.get("close"))}</td>'
            f'<td class="num-cell">{_esc(pe_txt)} / {_esc(erp_txt)}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(x)}'
            f'<td>{_status_chip(equity_status(x))}</td>'
            f'<td>{_driver_pills(x.get("top_drivers") if equity_current_valuation(x) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    sec_rows: list[str] = []
    for s in sectors:
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(s, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(s)
        )
        sec_rows.append(
            "<tr>"
            f'<td><strong>{_esc(s.get("sector_zh"))}</strong> <span class="sec-sub">{_esc(s.get("spdr_etf"))}</span></td>'
            f'<td class="num-cell">{_fmt_num(s.get("spdr_close"))}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(s)}'
            f'<td>{_status_chip(equity_status(s))}</td>'
            f'<td>{_driver_pills(s.get("top_drivers") if equity_current_valuation(s) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    etf_rows: list[str] = []
    for e in etfs:
        code = str(e.get("code") or "")
        nm = str(e.get("name") or "")
        ch = str(e.get("channel") or "")
        prem = e.get("effective_premium_pct")
        prem_txt = _fmt_signed(prem) if isinstance(prem, (int, float)) else "—"
        tags: list[str] = []
        if e.get("gold_locked"):
            tags.append("黄金红灯锁")
        if e.get("halt_active"):
            tags.append("高溢价临停")
        if e.get("us_estate_tax_flag"):
            tags.append("美籍遗产税提示")
        tag_html = f'<div class="causal-caveat">{_esc(" · ".join(tags))}</div>' if tags else ""
        annual = _fmt_signed(e.get("effective_expected_return_1y_pct"))
        breakdown = e.get("return_1y_breakdown")
        underlying = _fmt_signed(breakdown.get("underlying_1y_ret_pct")) if isinstance(breakdown, dict) else "待核"
        annual_basis = (
            f'<div class="sec-sub">底层回报假设 {underlying}</div>'
            if annual != "待核" and underlying != "待核" else ""
        )
        etf_val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else f'<td class="num-cell {_val_cls(e.get("adjusted_mispricing_pct"))}"><strong>{_fmt_signed(e.get("adjusted_mispricing_pct"))}</strong></td>'
        )
        etf_ann_cell = '<td class="num-cell">—</td>' if suppress_directional else f'<td class="num-cell">{annual}{annual_basis}</td>'
        q = _clean_text(f"{code} {nm} {ch} {e.get('action_status_zh')}").lower()
        etf_rows.append(
            f'<tr data-gaa-row="us_etf" data-gaa-q="{_esc(q)}">'
            f'<td><strong>{_esc(code)}</strong> {_esc(nm)}<div class="sec-sub">{_esc(ch)} · 年费 {_fmt_num(e.get("fee_pct"), "%")}</div>{tag_html}</td>'
            f'<td class="num-cell">{_fmt_num(e.get("close"))}</td>'
            f'<td class="num-cell">{_esc(prem_txt)}</td>'
            f'{etf_val_cell}'
            f'{etf_ann_cell}'
            f'<td>{_status_chip(str(e.get("action_status_zh") or ""))}</td>'
            f'<td>{_driver_pills(e.get("top_drivers"), suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    stk_rows: list[str] = []
    for st in stocks:
        tk = str(st.get("ticker") or st.get("code") or "")
        nm = str(st.get("name") or "")
        sec = str(st.get("sector_zh") or "")
        cav = str(st.get("valuation_caveat_zh") or "")
        cav_html = f'<div class="causal-caveat">{_esc(cav)}</div>' if cav else ""
        raw_met = str(st.get("valuation_metric_used") or "")
        met_zh = _US_METRIC_ZH.get(raw_met, _clean_text(st.get("val_method_zh") or "综合估值"))
        mult = st.get("active_multiple")
        met_txt = f"{_esc(met_zh)} {_fmt_num(mult, 'x', 1)}" if isinstance(mult, (int, float)) else _esc(met_zh)
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(st, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(st)
        )
        q = _clean_text(f"{tk} {nm} {sec} {equity_status(st)}").lower()
        stk_rows.append(
            f'<tr data-gaa-row="us_stk" data-gaa-q="{_esc(q)}">'
            f'<td><strong>{_esc(tk)}</strong> {_esc(nm)}<div class="sec-sub">{_esc(sec)} · {met_txt}</div>{cav_html}</td>'
            f'<td class="num-cell">{_fmt_num(st.get("close"))}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(st)}'
            f'<td>{_status_chip(equity_status(st))}</td>'
            f'<td>{_driver_pills(st.get("top_drivers") if equity_current_valuation(st) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    val_col_hdr = "方向授权状态" if suppress_directional else "本期相对估值"
    etf_val_hdr = "方向授权状态" if suppress_directional else "修正估值"
    return (
        '<div class="gaa-sub-wrap" data-gaa-subtabs="us">'
        '<div class="causal-toolbar">'
        '<div class="filter-row" role="tablist" aria-label="美股分层视图">'
        f'<button type="button" class="filter-pill active" role="tab" aria-selected="true" data-gaa-subtab="us_idx">8 大美股指数（含 VIX）</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-subtab="us_sec">11 大 GICS 板块</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-subtab="us_etf">{len(etfs)} 只美股/UCITS/QDII ETF</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-subtab="us_stk">{len(stocks)} 只美股核心龙头</button>'
        "</div></div>"
        '<div role="tabpanel" data-gaa-subpane="us_idx"><div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>指数</th><th>收盘</th><th>前瞻PE/ERP</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(idx_rows)}</tbody></table></div></div>"
        '<div role="tabpanel" data-gaa-subpane="us_sec" hidden><div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>GICS 板块</th><th>SPDR 收盘</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(sec_rows)}</tbody></table></div></div>"
        '<div role="tabpanel" data-gaa-subpane="us_etf" hidden>'
        '<div class="causal-toolbar">'
        '<input type="search" class="causal-search" data-gaa-search="us_etf" aria-label="检索美股与跨境ETF" placeholder="检索美股/UCITS/QDII ETF（如 VOO / CSPX / 513500 / GLD）">'
        f'<span class="sec-sub" data-gaa-count="us_etf">显示 {len(etfs)} / {len(etfs)} 只</span>'
        "</div>"
        '<p class="sec-sub">一年收益为条件情景，由底层回报假设扣减模型所列费用与税费等摩擦后得到。'
        '部分底层假设使用固定输入，实际账户税费以适用规则及到账记录为准。</p>'
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>ETF / 通道</th><th>收盘</th><th>参考溢价</th><th>{etf_val_hdr}</th><th>1年收益情景</th><th>合规与操作灯</th><th>核心驱动</th></tr></thead>"
        f'<tbody>{"".join(etf_rows)}<tr class="causal-empty-row" data-gaa-empty="us_etf" hidden><td colspan="7">未匹配到符合条件的美股/跨境 ETF。</td></tr></tbody></table></div></div>'
        '<div role="tabpanel" data-gaa-subpane="us_stk" hidden>'
        '<div class="causal-toolbar">'
        '<input type="search" class="causal-search" data-gaa-search="us_stk" aria-label="检索美股核心龙头" placeholder="检索美股代码、中文名或行业（如 NVDA / 微软 / 金融）">'
        f'<span class="sec-sub" data-gaa-count="us_stk">显示 {len(stocks)} / {len(stocks)} 只</span>'
        "</div>"
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>美股龙头 / 估值法</th><th>收盘</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f'<tbody>{"".join(stk_rows)}<tr class="causal-empty-row" data-gaa-empty="us_stk" hidden><td colspan="8">未匹配到符合条件的美股龙头。</td></tr></tbody></table></div></div>'
        "</div>"
    )


def _render_hk_pane(hk: dict[str, Any] | None, *, suppress_directional: bool = False) -> str:
    if not isinstance(hk, dict):
        return '<p class="sec-sub">港股全览数据暂未就绪。</p>'
    indices = hk.get("indices") or []
    sectors = hk.get("sectors") or []
    etfs = hk.get("etfs") or []
    stocks = hk.get("stocks") or []

    idx_rows: list[str] = []
    for x in indices:
        erp_txt = (
            f"美 {_fmt_signed(x.get('erp_usd_pct'))} / 中 {_fmt_signed(x.get('erp_cny_pct'))}"
            if isinstance(x.get("erp_usd_pct"), (int, float))
            else "A/H比价分位"
        )
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(x, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(x)
        )
        idx_rows.append(
            "<tr>"
            f'<td><strong>{_esc(x.get("name"))}</strong> <span class="sec-sub">{_esc(x.get("code"))}</span></td>'
            f'<td class="num-cell">{_fmt_num(x.get("close"))}</td>'
            f'<td class="num-cell">{_esc(erp_txt)}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(x)}'
            f'<td>{_status_chip(equity_status(x))}</td>'
            f'<td>{_driver_pills(x.get("top_drivers") if equity_current_valuation(x) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    sec_rows: list[str] = []
    for s in sectors:
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(s, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(s)
        )
        sec_rows.append(
            "<tr>"
            f'<td><strong>{_esc(s.get("sector_zh"))}</strong> <span class="sec-sub">{_esc(s.get("code"))}</span></td>'
            f'<td class="num-cell">{_fmt_num(s.get("pe"), "x", 1)} / {_fmt_num(s.get("pb"), "x", 2)}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(s)}'
            f'<td>{_status_chip(equity_status(s))}</td>'
            f'<td>{_driver_pills(s.get("top_drivers") if equity_current_valuation(s) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    etf_rows: list[str] = []
    for e in etfs:
        code = str(e.get("code") or "")
        nm = str(e.get("name") or "")
        ch = str(e.get("channel") or "")
        dev = e.get("deviation_pct")
        dev_txt = _fmt_signed(dev) if isinstance(dev, (int, float)) else "待核"
        ter = e.get("look_through_ter_pct") or e.get("fee_pct")
        etf_val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else f'<td class="num-cell {_val_cls(e.get("adjusted_mispricing_pct"))}"><strong>{_fmt_signed(e.get("adjusted_mispricing_pct"))}</strong></td>'
        )
        q = _clean_text(f"{code} {nm} {ch} {e.get('action_status_zh')}").lower()
        etf_rows.append(
            f'<tr data-gaa-row="hk_etf" data-gaa-q="{_esc(q)}">'
            f'<td><strong>{_esc(code)}</strong> {_esc(nm)}<div class="sec-sub">{_esc(ch)} · 穿透费率 {_fmt_num(ter, "%")}</div></td>'
            f'<td class="num-cell">{_fmt_num(e.get("close"))}</td>'
            f'<td class="num-cell">{_esc(dev_txt)}</td>'
            f'{etf_val_cell}'
            f'<td class="num-cell">{_esc(_cone_range_txt(e.get("cone_5d")))}</td>'
            f'<td>{_status_chip(str(e.get("action_status_zh") or ""))}</td>'
            f'<td>{_driver_pills(e.get("top_drivers"), suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    stk_rows: list[str] = []
    for st in stocks:
        tk = str(st.get("ticker") or st.get("code") or "")
        nm = str(st.get("name") or "")
        sec = str(st.get("sector_zh") or "")
        tax_note = f"南向税留存 {int(round(float(st.get('tau_sb') or 0.8) * 100))}%"
        ah = st.get("ah_premium_pct")
        ah_txt = f" · A/H溢价 {ah:+.1f}%" if isinstance(ah, (int, float)) else ""
        cav = str(st.get("valuation_caveat_zh") or "")
        cav_html = f'<div class="causal-caveat">{_esc(cav)}</div>' if cav else ""
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(st, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(st)
        )
        q = _clean_text(f"{tk} {nm} {sec} {equity_status(st)}").lower()
        stk_rows.append(
            f'<tr data-gaa-row="hk_stk" data-gaa-q="{_esc(q)}">'
            f'<td><strong>{_esc(tk)}</strong> {_esc(nm)}<div class="sec-sub">{_esc(sec)} · {_esc(tax_note + ah_txt)}</div>{cav_html}</td>'
            f'<td class="num-cell">{_fmt_num(st.get("close"))}</td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(st)}'
            f'<td>{_status_chip(equity_status(st))}</td>'
            f'<td>{_driver_pills(st.get("top_drivers") if equity_current_valuation(st) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    val_col_hdr = "方向授权状态" if suppress_directional else "本期相对估值"
    etf_val_hdr = "方向授权状态" if suppress_directional else "修正估值"
    return (
        '<div class="gaa-sub-wrap" data-gaa-subtabs="hk">'
        '<div class="causal-toolbar">'
        '<div class="filter-row" role="tablist" aria-label="港股分层视图">'
        '<button type="button" class="filter-pill active" role="tab" aria-selected="true" data-gaa-subtab="hk_idx">5 大港股指数（含 AH 溢价）</button>'
        '<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-subtab="hk_sec">12 恒生行业</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-subtab="hk_etf">{len(etfs)} 只港股/港股通/QDII ETF</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-subtab="hk_stk">{len(stocks)} 只港股核心龙头</button>'
        "</div></div>"
        '<div role="tabpanel" data-gaa-subpane="hk_idx"><div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>港股指数</th><th>收盘</th><th>双分母 ERP</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(idx_rows)}</tbody></table></div></div>"
        '<div role="tabpanel" data-gaa-subpane="hk_sec" hidden><div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>恒生行业</th><th>自下而上PE/PB</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(sec_rows)}</tbody></table></div></div>"
        '<div role="tabpanel" data-gaa-subpane="hk_etf" hidden>'
        '<div class="causal-toolbar">'
        '<input type="search" class="causal-search" data-gaa-search="hk_etf" aria-label="检索港股与跨境ETF" placeholder="检索港股/港股通/QDII ETF（如 02800 / 159545 / 513130）">'
        f'<span class="sec-sub" data-gaa-count="hk_etf">显示 {len(etfs)} / {len(etfs)} 只</span>'
        "</div>"
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>ETF / 通道</th><th>收盘</th><th>折溢价</th><th>{etf_val_hdr}</th><th>5日80%区间</th><th>合规与操作灯</th><th>核心驱动</th></tr></thead>"
        f'<tbody>{"".join(etf_rows)}<tr class="causal-empty-row" data-gaa-empty="hk_etf" hidden><td colspan="7">未匹配到符合条件的港股 ETF。</td></tr></tbody></table></div></div>'
        '<div role="tabpanel" data-gaa-subpane="hk_stk" hidden>'
        '<div class="causal-toolbar">'
        '<input type="search" class="causal-search" data-gaa-search="hk_stk" aria-label="检索港股核心龙头" placeholder="检索港股代码、中文名或行业（如 00700 / 腾讯 / 汇丰 / 红利）">'
        f'<span class="sec-sub" data-gaa-count="hk_stk">显示 {len(stocks)} / {len(stocks)} 只</span>'
        "</div>"
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>港股龙头 / 税制与AH</th><th>收盘</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f'<tbody>{"".join(stk_rows)}<tr class="causal-empty-row" data-gaa-empty="hk_stk" hidden><td colspan="8">未匹配到符合条件的港股龙头。</td></tr></tbody></table></div></div>'
        "</div>"
    )


def _render_satellites_pane(gs: dict[str, Any] | None, *, suppress_directional: bool = False) -> str:
    if not isinstance(gs, dict):
        return '<p class="sec-sub">非美全球卫星数据暂未就绪。</p>'
    indices = list(gs.get("indices") or [])
    if isinstance(gs.get("saudi_benchmark"), dict):
        indices.append(gs["saudi_benchmark"])
    etfs = gs.get("etfs") or []

    idx_rows: list[str] = []
    for x in indices:
        comp_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td>'
            if suppress_directional
            else equity_valuation_components(x, "base_mispricing_pct", "total_val_adj_pct")
        )
        val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else equity_valuation_cell(x)
        )
        idx_rows.append(
            "<tr>"
            f'<td><strong>{_esc(x.get("name"))}</strong> <span class="sec-sub">{_esc(x.get("region_zh"))} · {_esc(x.get("code"))}</span></td>'
            f'<td class="num-cell">{_fmt_num(x.get("close"))}'
            f'<div class="sec-sub">{_esc(x.get("as_of_date") or "待核")}</div></td>'
            f'{comp_cells}'
            f'{val_cell}'
            f'{equity_risk_cell(x)}'
            f'<td class="num-cell">{_esc(_cone_range_txt(x.get("cone_20d")))}</td>'
            f'<td>{_status_chip(equity_status(x))}</td>'
            f'<td>{_driver_pills(x.get("top_drivers") if equity_current_valuation(x) is not None else None, suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    etf_rows: list[str] = []
    for e in etfs:
        prem = e.get("effective_premium_pct")
        reference = e.get("sync_inav") or {}
        nav_pending = bool(reference.get("nav_pending"))
        prem_txt = _fmt_signed(prem) if isinstance(prem, (int, float)) else ("待核" if nav_pending else "—")
        indicative = reference.get("indicative_iopv") or {}
        scenario = indicative.get("premium_pct")
        if prem is None and isinstance(scenario, (int, float)):
            label = "目录参考" if indicative.get("source_kind") == "catalogue_observation" else "未核参考"
            prem_txt = f"待核（{label} {_fmt_signed(scenario)}）"
        alts = e.get("recommended_alternatives") or []
        alt_html = (
            f'<div class="causal-caveat">合规替代：{_esc(" / ".join(str(a) for a in alts))}</div>'
            if alts and e.get("high_risk_blocked")
            else ""
        )
        fee_text = ("计费基数待核，模型情景 " + _fmt_num(e.get("fee_scenario_pct"), "%")
                    if e.get("fee_basis_disputed") else "费用估算 " + _fmt_num(e.get("lookthrough_ter_pct"), "%"))
        etf_val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else f'<td class="num-cell {_val_cls(e.get("adjusted_mispricing_pct"))}"><strong>{_fmt_signed(e.get("adjusted_mispricing_pct"))}</strong></td>'
        )
        etf_rows.append(
            "<tr>"
            f'<td><strong>{_esc(e.get("listing_code") or e.get("code"))}</strong> {_esc(e.get("name"))}'
            f'<div class="sec-sub">{_esc(e.get("channel"))} · {fee_text}</div>{alt_html}</td>'
            f'<td class="num-cell">{_fmt_num(e.get("close"))}'
            f'<div class="sec-sub">{_esc(e.get("as_of_date") or "待核")}</div></td>'
            f'<td class="num-cell">{_esc(prem_txt)}</td>'
            f'{etf_val_cell}'
            f'<td class="num-cell">{_esc(_cone_range_txt(e.get("cone_5d")))}</td>'
            f'<td>{_status_chip(str(e.get("action_status_zh") or ""))}</td>'
            f'<td>{_driver_pills(e.get("top_drivers"), suppress_directional=suppress_directional)}</td>'
            "</tr>"
        )

    val_col_hdr = "方向授权状态" if suppress_directional else "本期相对估值"
    etf_val_hdr = "方向授权状态" if suppress_directional else "修正估值"
    return (
        '<h4 class="gaa-subhead">一、日 / 欧 / 韩 / 台 / 印 / 沙特 9+1 全球卫星指数（450 日拼接风险锥）</h4>'
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>区域指数</th><th>入模收盘与日期</th><th>基础估值</th><th>因果修正</th><th>{val_col_hdr}</th><th>5日80%区间</th><th>20日80%区间</th><th>证据状态</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(idx_rows)}</tbody></table></div>"
        f'<h4 class="gaa-subhead">二、{len(etfs)} 只非美与全球宽基 ETF（精准穿透国家权重 · 异步公允净值 · 费率税楔）</h4>'
        '<div class="causal-caveat">表中标为目录参考的同刻净值缺少独立凭证，仅供观察。</div>'
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>ETF / 通道</th><th>行情与日期</th><th>参考溢价</th><th>{etf_val_hdr}</th><th>5日80%区间</th><th>风控与操作灯</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(etf_rows)}</tbody></table></div>"
    )


def _commodity_news_assessments(row: dict[str, Any]) -> str:
    notes = []
    for item in row.get("news_assessments") or ():
        source = item.get("source_url")
        if not is_https_source(source, published_source=True, direct=True):
            continue
        horizons = item["forecast_horizons_applied"]
        uses = (["计入估值调整"] if item["valuation_input_used"] else [])
        if horizons:
            uses.append("计入 " + "、".join(str(days) for days in horizons) + " 日区间")
        use = "净方向调整为零" if item["net_direction_zero"] else ("，".join(uses) if uses else "列为条件情景")
        known = parse_iso_aware(item["known_at"]).astimezone(CST)
        notes.append(
            f'<p class="sec-sub"><a href="{_esc(source)}">{_esc(item["headline"])}</a>。'
            f'北京时间 {known:%m 月 %d 日 %H:%M} 可用。{_esc(use)}，观察 {item["horizon_sessions"]} 个交易日。{_esc(item["mechanism"])}。'
            f'失效条件为{_esc(item["invalidation"])}。</p>'
        )
    return "".join(notes)


def _commodity_price_basis(row: dict[str, Any]) -> str:
    selected = row.get("selected_price_input") or {}
    valuation = row.get("valuation_input_basis") or {}
    day = selected.get("observed_on") or row.get("as_of") or "观察日待核"
    source = {"core": "核心日线", "archive": "截点内行情"}.get(selected.get("basis"), "取值来源待核")
    closing_price = _fmt_num(row.get("last_close"))
    basis = valuation.get("basis")
    if not basis or basis == "benchmark_daily_observation":
        return f'{closing_price}<div class="sec-sub">{_esc(day)} · {_esc(source)}</div>'
    value = _fmt_num(row.get("valuation_price"))
    if basis in {"edition_spot_snapshot", "edition_spot_ny_close", "selected_spot_daily_history", "usd_spot_structure_for_cn_gold"}:
        clock = valuation.get("observation_or_snapshot_clock") or "观察时点待核"
        label = "国际现货折算参考" if basis == "usd_spot_structure_for_cn_gold" else "估值采用的现货"
        price_html = f'{value}<div class="sec-sub">{label}（美元/盎司） · {_esc(clock)}</div>'
    else:
        price_html = '<div class="sec-sub">估值用价待核</div>'
    return price_html + f'<div class="sec-sub">区间起点 {_esc(day)} · {closing_price} {_esc(row.get("unit"))}</div>'


def _render_commodities_pane(cm: dict[str, Any] | None, *, suppress_directional: bool = False) -> str:
    if not isinstance(cm, dict):
        return '<p class="sec-sub">黄金与大宗商品数据暂未就绪。</p>'
    bms = cm.get("benchmarks") or []
    etfs = cm.get("etfs") or []
    backtest = cm.get("causal_backtest") or {}
    checks = []
    if cm.get("backtest_model_basis") == "five_factor_ridge_price_proxy":
        for key, name in (("horizon_5d", "5 期"), ("horizon_20d", "20 期")):
            report = backtest.get(key) or {}
            targets = report.get("targets") or []
            if targets:
                friction_cases = sum(target.get("economic_basis") == "next_observation_close_scenario" for target in targets)
                checks.append(f"{name}回验 {len(targets)} 个价格基准，其中 {friction_cases} 个现货基准可做含假设成本的情景演算")
    live_model = (
        "下表区间由本期因子调整的价格模型产生。"
        if cm.get("live_interval_model_basis") == "factor_graph_adjusted_price_interval" else "本期价格区间的模型版本待核。"
    )
    historical_model = (
        "历史回验使用五类因子的岭回归价格代理，与价格不变基准比较。" + "。".join(checks) +
        "。期货缺少逐合约和换月交易账本，按价格误差报告。"
        if checks else "本期计算未给出可展示的历史回验样本。"
    )
    layer1 = cm.get("layer1_gold_valuation_and_policy") or {}
    pol = layer1.get("execution_policy") or {}
    g_auth = cm.get("gold_dual_track_auth") if isinstance(cm.get("gold_dual_track_auth"), dict) else {}
    g_left_only = bool(g_auth.get("mode") == "left_base_only" and (g_auth.get("left_authorized") or g_auth.get("left_buy_allowed")))
    g_left_cap = float(g_auth.get("left_cap_pct") or g_auth.get("left_buy_cap_pct") or 0.0)
    if g_left_only:
        pol_banner = (
            f'<div class="causal-legend"><strong>🛡️ 黄金左右双轨门控：</strong>'
            f'左侧 Track A 实物金底仓上限 <strong>{g_left_cap:.2f}%</strong>（逢回调分批限价） · '
            f'右侧追涨（Track B）与高弹性金矿股/金矿 ETF 仍严锁 <strong>0%</strong>'
            "（无偏结构估值与执行权限完全解耦）。</div>"
        )
    else:
        pol_banner = (
            f'<div class="causal-legend"><strong>🛡️ 黄金跨项目互斥门控：</strong>'
            f'{_esc(pol.get("action_status_zh") or "红灯禁开新仓")} · '
            f'目标新仓上限 <strong>{_fmt_num(pol.get("target_new_tranche_pct"), "%", 0)}</strong>'
            "（无偏结构估值与执行权限完全解耦，严禁以伪估值惩罚替代合规锁）。</div>"
        )

    pmi = (cm.get("data_provenance") or {}).get("manufacturing_pmi") or {}
    pmi_note = ""
    if pmi.get("basis") == "missing":
        pmi_note = ('<p class="causal-caveat">当班缺少有收件记录的中国制造业总指数，'
                    '白银、工业金属和能化估值未计入这个指标。</p>')
    elif pmi.get("basis") == "authority_record":
        source = pmi.get("source_url") or ""
        link = (f' <a href="{_esc(source)}">国家统计局原文</a>'
                if source.startswith(("https://www.stats.gov.cn/", "https://stats.gov.cn/")) else "")
        published = str(pmi.get("published_at") or "")[:19].replace("T", " ")
        received = str(pmi.get("received_at") or "")[:19].replace("T", " ")
        pmi_note = (f'<p class="causal-caveat">{_esc(pmi.get("period"))} 中国制造业总指数 '
                    f'{_fmt_num(pmi.get("value"), " 点", 1)}。北京时间 {_esc(published)} 公布，'
                    f'项目于 {_esc(received)} 收件。{link}</p>')

    bm_rows: list[str] = []
    for b in bms:
        val = b.get("valuation") or {}
        cones = b.get("cones") or {}
        roll = b.get("shfe_roll_yield_ann_pct")
        roll_txt = _fmt_signed(roll, "%", 1) if isinstance(roll, (int, float)) else "—"
        bm_val_cells = (
            '<td class="num-cell">—</td><td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else (
                f'<td class="num-cell {_val_cls(val.get("base_mispricing_pct"))}">{_fmt_signed(val.get("base_mispricing_pct"))}</td>'
                f'<td class="num-cell {_val_cls(val.get("adjusted_mispricing_pct"))}"><strong>{_fmt_signed(val.get("adjusted_mispricing_pct"))}</strong></td>'
            )
        )
        bm_rows.append(
            "<tr>"
            f'<td><strong>{_esc(b.get("name_zh"))}</strong> <span class="sec-sub">{_esc(b.get("symbol"))} · {_esc(b.get("unit"))}</span></td>'
            f'<td class="num-cell">{_commodity_price_basis(b)}</td>'
            f'<td class="num-cell">{_esc(roll_txt)}</td>'
            f'{bm_val_cells}'
            f'<td class="num-cell">{_esc(_cone_range_txt(cones.get("5d")))}</td>'
            f'<td class="num-cell">{_esc(_cone_range_txt(cones.get("20d")))}</td>'
            f'<td>{_status_chip(str(b.get("action_status_zh") or val.get("adjusted_status_zh") or ""))}</td>'
            f'<td>{_driver_pills(val.get("top_drivers"), suppress_directional=suppress_directional)}{_commodity_news_assessments(b)}</td>'
            "</tr>"
        )

    _track_a_whitelist_codes = {"518660", "518850"}
    etf_rows: list[str] = []
    for e in etfs:
        val = e.get("valuation") or {}
        fr = e.get("structural_frictions") or {}
        notes: list[str] = []
        if e.get("gold_locked"):
            ecode_u = str(e.get("code") or "").strip().upper()
            if g_left_only and ecode_u in _track_a_whitelist_codes:
                notes.append(f"实物金左侧Track A(≤{g_left_cap:.2f}%) · 右侧锁0%")
            else:
                notes.append("红灯互斥锁·右侧/金矿新仓0%" if g_left_only else "红灯互斥锁·新仓0%")
        if fr.get("lof_delisting_risk"):
            notes.append("LOF 2027-12-31 拟议退出风险")
        if fr.get("us_estate_tax_situs_risk"):
            notes.append("美籍遗产税提示")
        note_html = f'<div class="causal-caveat">{_esc(" · ".join(notes))}</div>' if notes else ""
        etf_val_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else f'<td class="num-cell"><strong>{_fmt_signed(val.get("adjusted_mispricing_pct"))}</strong><div class="sec-sub">商品模型情景</div></td>'
        )
        etf_rows.append(
            "<tr>"
            f'<td><strong>{_esc(e.get("code"))}</strong> {_esc(e.get("name_zh"))}'
            f'<div class="sec-sub">{_esc(e.get("channel"))} · {_esc(e.get("currency"))}</div>{note_html}</td>'
            f'<td class="num-cell">{_fmt_num(e.get("close"))}</td>'
            f'<td class="num-cell">{_fmt_signed(e.get("premium_pct"))}</td>'
            f'{etf_val_cell}'
            f'<td>{_status_chip(str(e.get("action_status_zh") or ""))}</td>'
            f'<td>{_driver_pills(val.get("top_drivers"), suppress_directional=suppress_directional)}{_commodity_news_assessments(e)}</td>'
            "</tr>"
        )

    n_gold_etf = sum(1 for e in etfs if isinstance(e, dict) and e.get("gold_locked"))
    n_non_gold_cmd = len(etfs) - n_gold_etf
    bm_val_hdr = "方向授权状态" if suppress_directional else "修正估值"
    etf_val_hdr = "方向授权状态" if suppress_directional else "商品估值情景"
    return (
        f"{pol_banner}{pmi_note}"
        f'<h4 class="gaa-subhead">一、本期 {len(bms)} 个黄金、贵金属与大宗商品价格基准</h4>'
        f'<p class="sec-sub">{_esc(live_model)} {_esc(historical_model)} '
        '<a href="non-equity-research.html#commodities">查看原始报价、历史研究与回验记录 →</a></p>'
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>商品基准</th><th>估值价与区间起点</th><th>展期年化</th><th>基础估值</th><th>{bm_val_hdr}</th><th>5日80%收益区间</th><th>20日80%收益区间</th><th>合规与状态</th><th>估值与预测依据</th></tr></thead>"
        f"<tbody>{''.join(bm_rows)}</tbody></table></div>"
        f'<h4 class="gaa-subhead">二、{len(etfs)} 只黄金与大宗商品 ETF（{n_gold_etf} 只{"黄金双轨管控" if g_left_only else "黄金红灯锁"} + {n_non_gold_cmd} 只商品期货溢价/展期）</h4>'
        '<div class="table-wrap"><table class="data-table">'
        f"<thead><tr><th>ETF / 通道</th><th>收盘</th><th>同日净值折溢价</th><th>{etf_val_hdr}</th><th>合规与交易状态</th><th>核心驱动</th></tr></thead>"
        f"<tbody>{''.join(etf_rows)}</tbody></table></div>"
    )


_RATE_SERIES = {
    "CN2Y": "cn_2Y", "CN10Y": "cn_10Y", "CN30Y": "cn_30Y",
    "US2Y": "us_2Y", "US10Y": "us_10Y", "US30Y": "us_30Y",
    "DFII10": "tips_10Y",
}
_CURVE_BASIS_LABEL = {
    "archive": "归档观测",
    "snapshot_anchor": "快照参考",
    "model_shifted": "由曲线平移估算",
    "assumption": "情景假设",
}


def _curve_clock(value: object, cutoff: datetime | None) -> datetime | None:
    if not isinstance(value, str) or cutoff is None:
        return None
    try:
        instant = parse_iso_aware(value)
    except ValueError:
        return None
    return instant.astimezone(CST) if instant <= cutoff else None


def _rate_observation(row: dict, value: Any, cutoff: datetime | None) -> dict:
    # A base curve receipt may document a different value from the snapshot anchor.
    proof = row.get("archive_base") if row.get("basis") == "archive" else None
    if not isinstance(proof, dict) or proof.get("known_by_cutoff") is not True:
        return {}
    used, original = row.get("used_yield_pct"), proof.get("yield_pct")
    if (
        any(type(v) not in (int, float) or not isfinite(v) for v in (used, original, value))
        or not isclose(used, original, rel_tol=0, abs_tol=1e-8)
        or not isclose(used, value, rel_tol=0, abs_tol=0.00005)
    ):
        return {}
    observed = valid_iso_date(proof.get("observed_on"))
    received = _curve_clock(proof.get("received_at"), cutoff)
    url = proof.get("url")
    if not observed or not received or observed > received.date().isoformat() or not is_https_source(url):
        return {}
    raw_published_at = proof.get("published_at")
    published = _curve_clock(raw_published_at, received)
    if raw_published_at not in (None, "") and (published is None or published.date().isoformat() < observed):
        return {}
    raw_published_on = proof.get("published_on")
    published_on = valid_iso_date(raw_published_on)
    if raw_published_on not in (None, "") and not observed <= published_on <= received.date().isoformat():
        return {}
    return {
        "day": observed,
        "received": received,
        "published": published,
        "published_on": published_on,
        "value": used,
        "urls": [url],
    }


def _rate_clock_cell(observation: dict, label: str) -> str:
    day = observation.get("day") or "待核"
    published = observation.get("published")
    published_day = observation.get("published_on")
    first_public = f"{published:%Y-%m-%d %H:%M:%S}" if published else (f"{published_day}（仅日期）" if published_day else "待核")
    receipt = observation.get("received")
    received = f"{receipt:%Y-%m-%d %H:%M:%S}" if receipt else "待核"
    links = " · ".join(f'<a href="{_html.escape(url, quote=True)}" rel="noreferrer">来源{i}</a>'
                       for i, url in enumerate(observation.get("urls", []), 1))
    return (f'<td>{_esc(label)}<div class="sec-sub">观察日 {_esc(day)}<br>公布 {_esc(first_public)}'
            f'<br>项目实收 {_esc(received)}' + (f"<br>{links}" if links else "") + "</div></td>")


def _render_rates_pane(fi: dict[str, Any] | None, *, suppress_directional: bool = False) -> str:
    if not isinstance(fi, dict):
        return '<p class="sec-sub">全球国债与固收 ETF 数据暂未就绪。</p>'
    l1 = fi.get("layer1_sovereign_curves") or {}
    nodes = l1.get("nodes") or {}
    l3 = (fi.get("layer3_etf_universe") or {}).get("etfs") or {}
    cn_c = l1.get("cn_curve") or {}
    us_c = l1.get("us_curve") or {}
    evidence = l1.get("curve_input_evidence") or {}
    with_cutoff = evidence.get("cutoff_cst")
    try:
        cutoff = parse_iso_aware(with_cutoff) if isinstance(with_cutoff, str) else None
    except ValueError:
        cutoff = None
    input_rows = {
        row.get("series"): row for row in evidence.get("rows") or []
        if isinstance(row, dict) and isinstance(row.get("series"), str)
    }
    observations = {}
    for key, series in _RATE_SERIES.items():
        if isinstance(nodes.get(key), dict):
            observations[key] = _rate_observation(input_rows.get(series, {}), nodes[key].get("live_yield_pct"), cutoff)
    nominal, real = observations.get("US10Y"), observations.get("DFII10")
    spread = evidence.get("derived")
    spread_node = nodes.get("T10YIE")
    spread_value = spread_node.get("live_yield_pct") if isinstance(spread_node, dict) else None
    if (
        isinstance(spread, dict)
        and spread.get("basis") == "yield_difference"
        and spread.get("source_series") == ["us_10Y", "tips_10Y"]
        and nominal and real and nominal["day"] == real["day"]
        and type(spread_value) in (int, float)
        and isclose(spread_value, nominal["value"] - real["value"], rel_tol=0, abs_tol=0.00005)
        and type(spread.get("used_yield_pct")) in (int, float)
        and isclose(spread_value, spread["used_yield_pct"], rel_tol=0, abs_tol=0.00005)
    ):
        publications = nominal["published"], real["published"]
        observations["T10YIE"] = {
            "day": nominal["day"],
            "published": max(publications) if all(publications) else None,
            "received": max(nominal["received"], real["received"]),
            "urls": list(dict.fromkeys(nominal["urls"] + real["urls"])),
        }
    curve_banner = (
        f'<div class="causal-legend"><strong>📐 主权曲线拟合精度：</strong>'
        f'中国 9 期限 NSS 拟合误差 <strong>{_fmt_num(cn_c.get("nss_rmse_bp"), "bp")}</strong> · '
        f'美国 10 期限 NSS 拟合误差 <strong>{_fmt_num(us_c.get("nss_rmse_bp"), "bp")}</strong> · '
        f'5 期限 TIPS 拟合误差 <strong>{_fmt_num(us_c.get("tips_dns_rmse_bp"), "bp")}</strong> · '
        "美债严格遵循费雪恒等（名义利率 = 实际利率 + 盈亏平衡通胀）。"
        '拟合误差衡量当期各期限，与未来变化的预测误差分开列示。'
        '观察日沿用来源的日期。公布与项目实收时刻均按北京时间列出。'
        ' <a href="non-equity-research.html#rate-target-day-scores">查看首发预测与水平不变基准</a></div>'
    )

    node_rows: list[str] = []
    for k in ("CN2Y", "CN10Y", "CN30Y", "US2Y", "US10Y", "US30Y", "DFII10", "T10YIE"):
        n = nodes.get(k)
        if not isinstance(n, dict):
            continue
        c20 = n.get("cone_20d_delta_bp") or {}
        lo_bp = c20.get("p10") if c20.get("p10") is not None else c20.get("p10_bp")
        hi_bp = c20.get("p90") if c20.get("p90") is not None else c20.get("p90_bp")
        band_txt = (
            f"[{lo_bp:+.1f}, {hi_bp:+.1f}]bp"
            if isinstance(lo_bp, (int, float)) and isinstance(hi_bp, (int, float))
            else "—"
        )
        basis = input_rows.get(_RATE_SERIES.get(k), {}).get("basis")
        type_label = _CURVE_BASIS_LABEL.get(basis, "来源待核") if isinstance(basis, str) else "来源待核"
        if k == "T10YIE":
            type_label = "名义和实际利率相减，两条输入齐备时点"
        dir_cells = (
            '<td class="num-cell">—</td><td class="num-cell">—</td><td class="num-cell"><span class="sec-sub">波动观察</span></td>'
            if suppress_directional
            else (
                f'<td class="num-cell">{_fmt_signed(n.get("mispricing_bp"), "bp", 1)}</td>'
                f'<td class="num-cell">{_fmt_signed(n.get("forecast_5d_delta_bp"), "bp", 1)}</td>'
                f'<td class="num-cell">{_fmt_signed(n.get("forecast_20d_delta_bp"), "bp", 1)}</td>'
            )
        )
        node_rows.append(
            "<tr>"
            f'<td><strong>{_esc(k)}</strong></td>'
            f'<td class="num-cell">{_fmt_num(n.get("live_yield_pct"), "%", 3)}</td>'
            f'{_rate_clock_cell(observations.get(k, {}), type_label)}'
            f'<td class="num-cell">{_fmt_num(n.get("fair_yield_pct"), "%", 3)}</td>'
            f'{dir_cells}'
            f'<td class="num-cell">{_esc(band_txt)}</td>'
            "</tr>"
        )

    etf_rows: list[str] = []
    for code, e in l3.items():
        if not isinstance(e, dict):
            continue
        ret_cell = (
            '<td class="num-cell"><span class="sec-sub">波动观察（未获方向授权）</span></td>'
            if suppress_directional
            else f'<td class="num-cell {_val_cls(e.get("expected_return_20d_pct"))}"><strong>{_fmt_signed(e.get("expected_return_20d_pct"))}</strong></td>'
        )
        etf_rows.append(
            "<tr>"
            f'<td><strong>{_esc(code)}</strong> {_esc(e.get("name"))}'
            f'<div class="sec-sub">{_esc(e.get("role_zh") or e.get("group"))} · 年费 {_fmt_num(e.get("fee_pct"), "%")}</div></td>'
            f'<td class="num-cell">{_fmt_num(e.get("modified_duration"), "年", 2)}</td>'
            f'<td class="num-cell">{_fmt_num(e.get("dv01_per_10k"), "元", 2)}</td>'
            f'<td class="num-cell">{_fmt_num(e.get("net_carry_roll_1y_pct"), "%", 2)}</td>'
            f'{ret_cell}'
            f'<td class="num-cell">{_fmt_signed(e.get("shock_plus25bp_instant_price_pct"))}</td>'
            f'<td>{_status_chip(str(e.get("action_status_zh") or ""))}</td>'
            "</tr>"
        )

    return (
        f"{curve_banner}"
        '<h4 class="gaa-subhead">一、中美主权利率、实际利率与盈亏平衡通胀 8 大曲线节点</h4>'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>利率节点</th><th>模型采用利率</th><th>来源与时点</th><th>结构公允</th><th>偏离(bp)</th><th>5日预测变动</th><th>20日预测变动</th><th>20日80%变动区间</th></tr></thead>"
        f"<tbody>{''.join(node_rows)}</tbody></table></div>"
        f'<h4 class="gaa-subhead">二、{len(l3)} 只全球债券、现金、可转债与 REITs ETF（久期、凸性及税费情景估算）</h4>'
        '<p class="sec-sub">应税券占比按期限滚动或固定情景估计，未逐券核对持仓。实际税费看基金年报、分派及券商凭证。境外预扣或退税也以凭证为准。</p>'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>ETF / 角色</th><th>修正久期</th><th>万元DV01</th><th>1年息+骑乘（扣费及模型预扣，未计个人居住地税费）</th><th>20日收益情景</th><th>+25bp即时冲击</th><th>操作状态</th></tr></thead>"
        f"<tbody>{''.join(etf_rows)}</tbody></table></div>"
    )


def render_global_all_asset_panel(
    global_all_assets: dict[str, Any] | None,
    *,
    compact: bool = False,
    detail_href: str = "equity-accuracy.html#global-all-asset-panel",
    site_profile: str = "lab",
    promoted_by_track: dict[str, bool] | None = None,
) -> str:
    """Render compact cross-asset summary on homepage or full 6-tab cockpit on equity-accuracy.html."""
    if not isinstance(global_all_assets, dict) or not global_all_assets.get("cross_asset_scoreboard"):
        return ""
    is_reader = (
        site_profile == "reader"
        or detail_href.strip().lower().split("#", 1)[0].endswith("scorecard.html")
    )
    promo_map = promoted_by_track if isinstance(promoted_by_track, dict) else {}
    any_promoted = any(bool(v) for v in promo_map.values())

    counts = global_all_assets.get("universe_counts") or {}
    scoreboard = global_all_assets.get("cross_asset_scoreboard") or []
    ch12 = global_all_assets.get("channel_scores_12")
    audit = global_all_assets.get("global_compliance_audit") or {}

    n_idx = counts.get("equity_and_global_indices", 0)
    n_cmd = counts.get("commodity_benchmarks", 0)
    n_sec = counts.get("industry_sectors_total", 0)
    n_etf = counts.get("unique_etfs_evaluated", 0)
    n_stk = counts.get("core_stocks_total", 0)
    n_ch = counts.get("personal_channels_12", 12)
    n_nodes = sum(int(v or 0) for v in (counts.get("bespoke_causal_nodes_by_track") or {}).values())

    n_gold_locked_etfs = int(audit.get("gold_locked_etf_count") or 13)
    g_dt_auth = global_all_assets.get("gold_dual_track_auth") if isinstance(global_all_assets.get("gold_dual_track_auth"), dict) else {}
    g_dt_left_only = bool(audit.get("gold_locked_global") and g_dt_auth.get("mode") == "left_base_only" and (g_dt_auth.get("left_authorized") or g_dt_auth.get("left_buy_allowed")))
    g_dt_cap = float(g_dt_auth.get("left_cap_pct") or g_dt_auth.get("left_buy_cap_pct") or 0.0)
    gold_badge = (
        f'<span class="status-chip chip-warn">🛡️ 黄金左右双轨门控（实物金左侧Track A≤{g_dt_cap:.2f}% · 右侧追涨与金矿新仓0%）</span>'
        if g_dt_left_only
        else (
            f'<span class="status-chip chip-danger">🛡️ 黄金红灯全域锁（{n_gold_locked_etfs} 黄金 ETF + 涉金矿企新仓 0%）</span>'
            if audit.get("gold_locked_global")
            else '<span class="status-chip chip-ok">黄金四关齐备放行</span>'
        )
    )
    mode_badge = (
        '<span class="status-chip chip-warn">波动观察模式（未获方向授权 · 保留风险区间覆盖）</span>'
        if (is_reader and not any_promoted)
        else '<span class="status-chip chip-neutral">分资产独立建模 · 正(+%)偏低估 · 负(-%)偏高估</span>'
    )

    header_html = (
        '<div class="sec-head" id="global-all-asset-panel">'
        "<div>"
        "<h3>🌐 本期分资产因果估值与渠道评分</h3>"
        f'<span class="sec-sub">本期模型目录 {n_idx} 股市指数 · {n_sec} 行业 · {n_etf} 只 ETF · {n_stk} 只核心股 · {n_cmd} 大宗基准 · {n_ch} 大个人合规渠道 · 共 {n_nodes} 个分资产专属因果节点（估值偏离仅衡量相对贵贱，总仓位上限以大盘红绿灯为准）</span>'
        "</div>"
        "</div>"
        f'<div class="gaa-audit-strip">{gold_badge}'
        '<span class="status-chip chip-neutral">加密资产遵守银发〔2026〕42号·只读配置0%</span>'
        f"{mode_badge}"
        "</div>"
    )

    cards_html = _render_scoreboard_cards(
        scoreboard,
        compact=compact,
        detail_href=detail_href,
        models=global_all_assets,
        is_reader=is_reader,
        promoted_by_track=promo_map,
    )
    if compact:
        ch_strip = "" if is_reader else _render_channels_12_strip(ch12, compact=True)
        return f'<div class="gaa-panel">{header_html}{cards_html}{ch_strip}</div>'

    us_pane = _render_us_pane(
        global_all_assets.get("us_panoramic"),
        suppress_directional=(is_reader and not bool(promo_map.get("us_stock", False))),
    )
    hk_pane = _render_hk_pane(
        global_all_assets.get("hk_panoramic"),
        suppress_directional=(is_reader and not bool(promo_map.get("hk_stock", False))),
    )
    sat_pane = _render_satellites_pane(
        global_all_assets.get("global_satellites_panoramic"),
        suppress_directional=(is_reader and not bool(promo_map.get("non_us_satellites", False))),
    )
    cmd_pane = _render_commodities_pane(
        global_all_assets.get("commodities_panoramic"),
        suppress_directional=(is_reader and not bool(promo_map.get("commodities", False))),
    )
    rates_pane = _render_rates_pane(
        global_all_assets.get("fixed_income_panoramic"),
        suppress_directional=(
            is_reader and not bool(promo_map.get("fixed_income", promo_map.get("rates_channels", False)))
        ),
    )
    ch_pane = _render_channels_12_strip(ch12, compact=False)

    gs_obj = global_all_assets.get("global_satellites_panoramic") or {}
    n_gs_idx_lbl = len(gs_obj.get("indices") or []) + (1 if isinstance(gs_obj.get("saudi_benchmark"), dict) else 0)
    n_gs_etf_lbl = len(gs_obj.get("etfs") or [])
    cm_obj = global_all_assets.get("commodities_panoramic") or {}
    n_cm_bm_lbl = len(cm_obj.get("benchmarks") or [])
    n_cm_etf_lbl = len(cm_obj.get("etfs") or [])
    fi_obj = global_all_assets.get("fixed_income_panoramic") or {}
    n_fi_etf_lbl = len(((fi_obj.get("layer3_etf_universe") or {}).get("etfs") or {}))

    tabs_html = (
        '<div class="gaa-tabs-wrap" data-gaa-tabs="1">'
        '<div class="filter-row" role="tablist" aria-label="全球全资产市场切换">'
        '<button type="button" class="filter-pill active" role="tab" aria-selected="true" data-gaa-tab="us">美股与跨境 ETF</button>'
        '<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-tab="hk">港股与港股通</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-tab="satellites">非美全球卫星（{n_gs_idx_lbl} 指数 / {n_gs_etf_lbl} ETF）</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-tab="commodities">黄金与全球大宗（{n_cm_bm_lbl} 基准 / {n_cm_etf_lbl} ETF）</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-tab="rates">中美主权债与 {n_fi_etf_lbl} 只固收 ETF</button>'
        f'<button type="button" class="filter-pill" role="tab" aria-selected="false" data-gaa-tab="channels12">{n_ch} 大个人合规渠道本期评分</button>'
        "</div>"
        f'<div role="tabpanel" data-gaa-pane="us">{us_pane}</div>'
        f'<div role="tabpanel" data-gaa-pane="hk" hidden>{hk_pane}</div>'
        f'<div role="tabpanel" data-gaa-pane="satellites" hidden>{sat_pane}</div>'
        f'<div role="tabpanel" id="commodity-model" data-gaa-pane="commodities" tabindex="-1" hidden>{cmd_pane}</div>'
        f'<div role="tabpanel" data-gaa-pane="rates" hidden>{rates_pane}</div>'
        f'<div role="tabpanel" data-gaa-pane="channels12" hidden>{ch_pane}</div>'
        "</div>"
    )

    return f'<div class="gaa-panel">{header_html}{cards_html}{tabs_html}</div>'


def _extract_drivers_text(drivers: Any, *, limit: int = 2) -> str:
    if not isinstance(drivers, list):
        return ""
    parts: list[str] = []
    for item in drivers[:limit]:
        if isinstance(item, dict):
            lbl = _short_label(str(item.get("name_zh") or item.get("node_id") or ""), max_len=14)
        else:
            lbl = _short_label(str(item), max_len=14)
        if lbl:
            parts.append(lbl)
    return " · ".join(parts)


def build_p5_asset_lookup(realtime_eval: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Build normalized per-stock, per-ETF, and per-channel causal valuation lookups for site pages."""
    stocks_map: dict[str, dict[str, Any]] = {}
    etfs_map: dict[str, dict[str, Any]] = {}
    channels_map: dict[str, dict[str, Any]] = {}
    if not isinstance(realtime_eval, dict):
        return {"stocks": stocks_map, "etfs": etfs_map, "channels": channels_map}

    gaa = realtime_eval.get("global_all_assets") or {}
    ap = realtime_eval.get("ashare_panoramic") or {}

    def _put_stock(market: str, code: str, payload: dict[str, Any], source: dict[str, Any]) -> None:
        code = code.strip().upper()
        if code:
            assessment = source.get("evidence_assessment")
            if isinstance(assessment, dict):
                payload["evidence_assessment"] = assessment
            stocks_map[f"{market}:{code}"] = payload

    # Build authoritative gold-locked stock set from commodities_panoramic["commodity_stocks"]
    cm_pane_pre = gaa.get("commodities_panoramic") if isinstance(gaa, dict) else None
    gold_locked_stock_codes: set[tuple[str, str]] = set()
    for cs in (cm_pane_pre.get("commodity_stocks") or []) if isinstance(cm_pane_pre, dict) else []:
        if not isinstance(cs, dict) or cs.get("gold_locked") is not True:
            continue
        market = cs.get("market")
        code = str(cs.get("code") or cs.get("ticker") or "").strip().upper()
        if market in ("a-share", "hk-stock", "us-stock") and code:
            gold_locked_stock_codes.add((market, code))

    # 1. A-share stocks (76)
    for st in (ap.get("a_share_stocks_76") or ap.get("stocks") or []) if isinstance(ap, dict) else []:
        if not isinstance(st, dict):
            continue
        code = str(st.get("code") or "").strip()
        cone_txt = _compact_cone_txt(equity_current_risk(st))
        mp = equity_current_valuation(st)
        is_gl = bool(st.get("gold_locked")) or (("a-share", code.upper()) in gold_locked_stock_codes)
        _put_stock(
            "a-share",
            code,
            {
                "mispricing_pct": round(float(mp), 2) if isinstance(mp, (int, float)) else None,
                "status_zh": equity_status(st, gold_locked=is_gl),
                "cone_5d_txt": cone_txt,
                "drivers_txt": _extract_drivers_text(st.get("top_drivers")) if mp is not None else "",
                "gold_locked": is_gl,
            },
            st,
        )

    # 2. HK stocks (75) & US stocks (80)
    for m_slug, pane_key in (
        ("hk-stock", "hk_panoramic"),
        ("us-stock", "us_panoramic"),
    ):
        pane = gaa.get(pane_key) if isinstance(gaa, dict) else None
        for st in (pane.get("stocks") or []) if isinstance(pane, dict) else []:
            if not isinstance(st, dict):
                continue
            code = str(st.get("ticker") or st.get("code") or "").strip()
            cone_txt = _compact_cone_txt(equity_current_risk(st))
            mp = equity_current_valuation(st)
            is_gl = bool(st.get("gold_locked")) or ((m_slug, code.upper()) in gold_locked_stock_codes)
            _put_stock(
                m_slug,
                code,
                {
                    "mispricing_pct": round(float(mp), 2) if isinstance(mp, (int, float)) else None,
                    "status_zh": equity_status(st, gold_locked=is_gl),
                    "cone_5d_txt": cone_txt,
                    "drivers_txt": _extract_drivers_text(st.get("top_drivers")) if mp is not None else "",
                    "gold_locked": is_gl,
                },
                st,
            )

    def _put_etf(code: str, payload: dict[str, Any], source: dict[str, Any], *,
                 model_label: str, overwrite: bool = False) -> None:
        c = str(code or "").strip().upper()
        if not c:
            return
        cases = list(etfs_map.get(c, {}).get("model_cases", ()))
        value = payload.get("mispricing_pct")
        if type(value) in (int, float) and isfinite(value):
            cases.append({
                "label": model_label, "value": value,
                "observation": source.get("valuation_price_day") or source.get("close_date") or source.get("as_of"),
            })
        if overwrite or c not in etfs_map:
            for key in ("evidence_assessment", "fund_assessment"):
                assessment = source.get(key)
                if isinstance(assessment, dict):
                    payload[key] = assessment
            etfs_map[c] = payload
        etfs_map[c]["model_cases"] = cases

    # 3. ETFs: first onshore A-share panoramic (base layer), then specialized panes overwrite
    for e in (ap.get("onshore_etfs_116") or ap.get("etfs") or []) if isinstance(ap, dict) else []:
        if not isinstance(e, dict):
            continue
        c5_compact = _compact_cone_txt(e.get("cone_5d"))
        cone_txt = f"5日 {c5_compact}" if c5_compact else ""
        mp = e.get("adjusted_mispricing_pct")
        _put_etf(
            str(e.get("code") or ""),
            {
                "mispricing_pct": round(float(mp), 2) if isinstance(mp, (int, float)) else None,
                "horizon_txt": cone_txt,
                "status_zh": _clean_text(e.get("action_status_zh") or ""),
                "drivers_txt": _extract_drivers_text(e.get("top_drivers")),
                "gold_locked": bool(e.get("gold_locked")),
            },
            e,
            model_label="权益模型",
            overwrite=False,
        )

    # US / HK / Global Satellites ETFs
    for pane_key in ("us_panoramic", "hk_panoramic", "global_satellites_panoramic"):
        pane = gaa.get(pane_key) if isinstance(gaa, dict) else None
        for e in (pane.get("etfs") or []) if isinstance(pane, dict) else []:
            if not isinstance(e, dict):
                continue
            mp = e.get("adjusted_mispricing_pct")
            c5_txt = _compact_cone_txt(e.get("cone_5d"))
            if c5_txt:
                h_txt = f"5日 {c5_txt}"
            elif isinstance(e.get("effective_expected_return_1y_pct"), (int, float)):
                h_txt = f"1年情景 {e['effective_expected_return_1y_pct']:+.1f}%"
            else:
                h_txt = ""
            _put_etf(
                str(e.get("code") or ""),
                {
                    "mispricing_pct": round(float(mp), 2) if isinstance(mp, (int, float)) else None,
                    "horizon_txt": h_txt,
                    "status_zh": _clean_text(e.get("action_status_zh") or ""),
                    "drivers_txt": _extract_drivers_text(e.get("top_drivers")),
                    "gold_locked": bool(e.get("gold_locked")),
                },
                e,
                model_label={"us_panoramic": "美股模型", "hk_panoramic": "港股模型",
                             "global_satellites_panoramic": "非美市场模型"}[pane_key],
                overwrite=True,
            )

    # Commodities & Gold ETFs (authoritative gold_locked & commodity valuation)
    cm_pane = gaa.get("commodities_panoramic") if isinstance(gaa, dict) else None
    for e in (cm_pane.get("etfs") or []) if isinstance(cm_pane, dict) else []:
        if not isinstance(e, dict):
            continue
        val = e.get("valuation") or {}
        mp = val.get("adjusted_mispricing_pct")
        _put_etf(
            str(e.get("code") or ""),
            {
                "mispricing_pct": round(float(mp), 2) if isinstance(mp, (int, float)) else None,
                "horizon_txt": "",
                "status_zh": _clean_text(e.get("action_status_zh") or ""),
                "drivers_txt": _extract_drivers_text(val.get("top_drivers")),
                "gold_locked": bool(e.get("gold_locked")),
            },
            e,
            model_label="商品模型",
            overwrite=True,
        )

    # Fixed Income / Cash / CB / REITs ETFs (authoritative duration/carry/20d expected return)
    fi_pane = gaa.get("fixed_income_panoramic") if isinstance(gaa, dict) else None
    l3_etfs = ((fi_pane.get("layer3_etf_universe") or {}).get("etfs") or {}) if isinstance(fi_pane, dict) else {}
    for code, e in l3_etfs.items():
        if not isinstance(e, dict):
            continue
        ret20 = e.get("expected_return_20d_pct")
        carry1y = e.get("net_carry_roll_1y_pct")
        parts: list[str] = []
        if isinstance(carry1y, (int, float)):
            parts.append(f"1年息+骑乘 {carry1y:.2f}%（未计个人居住地税费）")
        if isinstance(ret20, (int, float)):
            parts.append(f"20日情景 {ret20:+.2f}%")
        _put_etf(
            str(code),
            {
                "mispricing_pct": None,
                "horizon_txt": " · ".join(parts),
                "status_zh": _clean_text(e.get("action_status_zh") or ""),
                "drivers_txt": "",
                "gold_locked": False,
            },
            e,
            model_label="固收模型",
            overwrite=True,
        )

    # 4. 12 Mainland Personal Channels
    ch12 = (gaa.get("channel_scores_12") or {}).get("channels") if isinstance(gaa, dict) else None
    if isinstance(ch12, dict):
        for cid, row in ch12.items():
            if isinstance(row, dict):
                channels_map[str(cid)] = row

    return {"stocks": stocks_map, "etfs": etfs_map, "channels": channels_map}


def render_channels_live_score_section(realtime_eval: dict[str, Any] | None) -> str:
    """Render the edition's 0–100 scoring matrix for channels.html."""
    if not isinstance(realtime_eval, dict):
        return ""
    ch12 = (realtime_eval.get("global_all_assets") or {}).get("channel_scores_12")
    table_html = _render_channels_12_strip(ch12, compact=False)
    if not table_html:
        return ""
    cutoff = str(realtime_eval.get("snapshot_cutoff_cst") or "").replace("T", " ").removesuffix("+08:00")
    time_label = f"输入截点为北京时间 {cutoff}。" if cutoff else "输入截点待核。"
    return (
        '<section class="gaa-panel" id="sec-channels-live-scores">'
        '<div class="sec-head">'
        "<h2>12 大个人合规渠道本期评分（0–100 分）</h2>"
        f'<span class="sec-sub">{_esc(time_label)}各项的观察时点和产品证据分别核对。</span>'
        "</div>"
        f"{table_html}"
        "</section>"
    )


def channel_summary_zh(row: dict[str, Any]) -> str:
    return _clean_text(row.get("summary_zh")) or "本期产品条件和可用证据待核。"


def render_channel_live_score_banner(cid: str, realtime_eval: dict[str, Any] | None) -> str:
    """Render per-channel live causal score & compliance breakdown banner on channels/<id>.html."""
    report = realtime_eval if isinstance(realtime_eval, dict) else {}
    ch_map = ((report.get("global_all_assets") or {}).get("channel_scores_12") or {}).get("channels") or {}
    row = ch_map.get(cid)
    summary_id = f"channel-model-summary-{_esc(cid)}"
    if not isinstance(row, dict):
        return ('<aside class="causal-legend ch-live-banner"><strong>本期渠道评估未生成</strong>'
                f'<p id="{summary_id}">{_esc(channel_summary_zh({}))}</p></aside>')
    sc = row.get("score")
    lamp = str(row.get("lamp") or "blue")
    lamp_zh = {"green": "绿灯首选", "blue": "蓝灯均衡", "amber": "黄灯谨慎", "red": "红灯警戒"}.get(lamp, "观察")
    if row.get("score_available") is False:
        sc_txt = "产品资料待核"
    else:
        sc_txt = f"{sc:.1f} 分" if isinstance(sc, (int, float)) else "待核"
    drivers_html = _driver_pills(row.get("top_3_causal_drivers"), limit=3)
    alert_str = _join_alerts(row.get("red_line_alerts") or [], limit=2)
    alert_html = f'<div class="causal-caveat">红线提示：{_esc(alert_str)}</div>' if alert_str else ""
    badge = _clean_text(row.get("compliance_badge") or "")
    badge_html = f' <span class="status-chip chip-neutral">{_esc(badge)}</span>' if badge else ""
    cutoff = str(realtime_eval.get("snapshot_cutoff_cst") or "").replace("T", " ").removesuffix("+08:00")
    return (
        '<div class="causal-legend ch-live-banner">'
        '<div class="ch-live-head">'
        f"<strong>本期模型评分：{_esc(sc_txt)}</strong> "
        f"{_status_chip(lamp_zh, lamp=lamp)}{badge_html}"
        f'<span class="sec-sub">{_esc("输入截点（北京）" + cutoff if cutoff else "输入截点待核")}</span>'
        "</div>"
        f'<div class="ch-live-summary" id="{summary_id}">{_esc(channel_summary_zh(row))}</div>'
        f'<div class="ch-live-drivers">主导因子：{drivers_html}</div>'
        f"{alert_html}"
        "</div>"
    )

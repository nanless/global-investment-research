"""Render the live Dual-Engine Real-Time Risk Cones, 7-Factor FSCI & Risk-Parity panel."""

from __future__ import annotations

import html as _html
from typing import Any

from .ashare_causal_panel import render_ashare_causal_panel
from .global_all_asset_panel import render_global_all_asset_panel

_BENCHMARK_LABELS: dict[str, tuple[str, str]] = {
    "a_share_shcomp": ("🇨🇳 上证指数", "000001"),
    "a_share_csi300": ("🇨🇳 沪深 300", "000300"),
    "hk_hsi": ("🇭🇰 恒生指数", "HSI"),
    "us_sp500": ("🇺🇸 标普 500", "SPX"),
    "us_ndx": ("🇺🇸 纳斯达克 100", "NDX"),
    "gold_xau": ("🥇 伦敦现货金", "XAU"),
}

_FSCI_REGIME_LABELS: dict[str, tuple[str, str]] = {
    "green_normal_diversification": ("正常分散态（股债对冲有效）", "chip-ok"),
    "amber_elevated_stress": ("压力升温（留意跨资产联动）", "chip-warn"),
    "red_crisis_defense": ("高压防守态（相关性趋近 1）", "chip-danger"),
}

_SLEEVE_LABELS: dict[str, str] = {
    "a_share": "A 股（沪深 300）",
    "hk_stock": "港股（恒指）",
    "us_stock": "美股（标普 500）",
    "gold": "黄金（伦敦金）",
}


def _esc(text: Any) -> str:
    return _html.escape(str(text if text is not None else ""), quote=True)


def _fmt_pct(val: Any, *, signed: bool = True, digits: int = 2) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "待核"
    fmt = f"{{:{'+' if signed else ''}.{digits}f}}%"
    return fmt.format(val)


def _render_cone_rows(cones: dict[str, Any], *, gold_locked: bool) -> str:
    rows: list[str] = []
    for key, (label, code) in _BENCHMARK_LABELS.items():
        item = cones.get(key)
        if not isinstance(item, dict):
            continue
        c = item.get("cone_return_pct") or {}
        ev = item.get("evaluation") or {}
        dm = ev.get("diebold_mariano") or {}
        skill = dm.get("skill_pct")
        skill_cls = (
            "val-pos"
            if isinstance(skill, (int, float)) and skill >= 0.05
            else ("val-neg" if isinstance(skill, (int, float)) and skill <= -0.05 else "")
        )
        skill_txt = _fmt_pct(skill, signed=True, digits=1) if isinstance(skill, (int, float)) else "待核"
        cov80 = ev.get("coverage_80_pct")
        cov90 = ev.get("coverage_90_pct")
        cov_txt = (
            f"{cov80:.1f}% / {cov90:.1f}%"
            if isinstance(cov80, (int, float)) and isinstance(cov90, (int, float))
            else "待核"
        )
        lock_note = " · 红灯观察（零新仓）" if (key == "gold_xau" and gold_locked) else ""
        rows.append(
            "<tr>"
            f'<td><strong>{_esc(label)}</strong> <span class="code-tag">{_esc(code)}</span>'
            f'<div class="sec-sub">截至 {_esc(item.get("as_of_date") or "待核")}{_esc(lock_note)}</div></td>'
            f'<td class="num-cell">{_fmt_pct(item.get("forecast_ann_vol_pct"), signed=False, digits=1)}</td>'
            f'<td class="num-cell">{_fmt_pct(c.get("p10"))} ～ {_fmt_pct(c.get("p90"))}'
            f'<div class="sec-sub">中位 {_fmt_pct(c.get("p50"))}</div></td>'
            f'<td class="num-cell val-neg">{_fmt_pct(item.get("cvar_05_pct"))}</td>'
            f'<td class="num-cell {skill_cls}"><strong>{skill_txt}</strong>'
            f'<div class="sec-sub">样本 {int(ev.get("samples") or 0)} 期</div></td>'
            f'<td class="num-cell">{cov_txt}</td>'
            "</tr>"
        )
    return "".join(rows)


def render_realtime_eval_panel(
    eval_report: dict[str, Any] | None,
    *,
    compact: bool = False,
    accuracy_href: str = "equity-accuracy.html#realtime-eval",
) -> str:
    """Render the live strictly-causal Risk Cones + 7-Factor FSCI + Risk-Parity panel."""
    if not isinstance(eval_report, dict):
        return ""
    cones_5d = eval_report.get("risk_cones_5d") or {}
    cones_20d = eval_report.get("risk_cones_20d") or {}
    fsci = eval_report.get("fsci_7factor") or {}
    rp = eval_report.get("risk_parity_equity_gold_sleeve") or {}
    gold_locked = bool(eval_report.get("gold_locked"))
    if not cones_5d and not fsci:
        return ""

    fsci_score = fsci.get("fsci_score_0_100")
    fsci_score_txt = f"{fsci_score:.1f} / 100" if isinstance(fsci_score, (int, float)) else "待核"
    regime_txt, regime_cls = _FSCI_REGIME_LABELS.get(
        str(fsci.get("regime") or ""), ("常规监测", "chip-ok")
    )
    eq_bond = fsci.get("eq_bond_corr_20d")
    eq_gold = fsci.get("eq_gold_corr_20d")
    eq_bond_txt = f"{eq_bond:+.2f}" if isinstance(eq_bond, (int, float)) else "待核"
    eq_gold_txt = f"{eq_gold:+.2f}" if isinstance(eq_gold, (int, float)) else "待核"
    bond_hedge_txt = (
        "债券对冲受损（股债同涨同跌）"
        if fsci.get("bond_hedge_impaired")
        else "股债负相关（国债对冲有效）"
    )

    rp_weights = rp.get("weights") or {}
    rp_rcs = rp.get("risk_contributions_pct") or {}
    rp_pills: list[str] = []
    for skey, slabel in _SLEEVE_LABELS.items():
        w = rp_weights.get(skey)
        rc = rp_rcs.get(skey)
        if not isinstance(w, (int, float)):
            continue
        is_gold_lock = skey == "gold" and gold_locked
        w_txt = "0.0%（红灯锁）" if is_gold_lock else f"{w * 100.0:.1f}%"
        rc_txt = f"风险贡献 {rc:.1f}%" if isinstance(rc, (int, float)) else ""
        cls = "rt-rp-pill rt-rp-locked" if is_gold_lock else "rt-rp-pill"
        rp_pills.append(
            f'<div class="{cls}"><span class="rt-rp-name">{_esc(slabel)}</span>'
            f'<strong class="rt-rp-val">{w_txt}</strong>'
            f'<span class="sec-sub">{_esc(rc_txt)}</span></div>'
        )

    rows_5d = _render_cone_rows(cones_5d, gold_locked=gold_locked)
    rows_20d = _render_cone_rows(cones_20d, gold_locked=gold_locked)

    heading = (
        '<div class="sec-head" id="sec-realtime-eval">'
        '<div><h2>📊 实时波动风险锥与跨资产相关性体检（严格时点样本外评估）</h2>'
        '<span class="sec-sub">基于开高低收（OHLC）价格波动 + 严格到期自适应保形分位（零未来泄露），持续用连续分级概率误差（CRPS，越低越准）相对朴素基准打分</span></div>'
        f'<a class="btn btn-sm" href="{_esc(accuracy_href)}">查看完整 5 日 / 20 日评估明细 →</a>'
        "</div>"
        if compact
        else '<div class="sec-head" id="realtime-eval">'
        '<div><h2>📊 双引擎实时风险锥、跨资产压力指数与收缩风险平价</h2>'
        '<span class="sec-sub">所有区间与准确度均严格按交易日到期结算，杜绝重叠窗口未来泄露；黄金红灯期风险平价自动执行 0% 新仓硬锁</span></div>'
        "</div>"
    )

    table_head = (
        "<thead><tr>"
        "<th>核心基准</th>"
        '<th class="num-cell">预测年化波动</th>'
        '<th class="num-cell">80% 收益区间（10%–90%）</th>'
        '<th class="num-cell">5% 尾部预期亏损</th>'
        '<th class="num-cell">样本外概率误差改进</th>'
        '<th class="num-cell">80% / 90% 实测覆盖</th>'
        "</tr></thead>"
    )

    rows_20d_body = rows_20d or '<tr><td colspan="6" class="sec-sub">20 日波段样本积累中，暂未生成覆盖统计。</td></tr>'
    tables_html = (
        '<div class="rt-cone-tabs" data-rt-cone-tabs="1">'
        '<div class="filter-row" role="tablist" style="margin-bottom:10px;">'
        '<button type="button" role="tab" aria-selected="true" class="filter-pill active" data-rt-horizon="5d">5 个交易日短期风险锥</button>'
        '<button type="button" role="tab" aria-selected="false" class="filter-pill" data-rt-horizon="20d">20 个交易日波段风险锥</button>'
        "</div>"
        '<div class="table-wrap" role="tabpanel" data-rt-pane="5d">'
        f'<table class="data-table">{table_head}<tbody>{rows_5d}</tbody></table>'
        "</div>"
        '<div class="table-wrap" role="tabpanel" data-rt-pane="20d" hidden>'
        f'<table class="data-table">{table_head}<tbody>{rows_20d_body}</tbody></table>'
        "</div>"
        "</div>"
    )

    rp_vol_txt = (
        f"组合年化波动参考 {rp['portfolio_ann_vol_pct']:.1f}%"
        if isinstance(rp.get("portfolio_ann_vol_pct"), (int, float))
        else ""
    )
    causal_html = render_ashare_causal_panel(
        eval_report.get("ashare_panoramic"),
        compact=compact,
        detail_href="equity-accuracy.html#ashare-causal-panel",
    )
    global_all_html = render_global_all_asset_panel(
        eval_report.get("global_all_assets"),
        compact=compact,
        detail_href="equity-accuracy.html#global-all-asset-panel",
    )
    # Only hide in beginner mode on compact homepage (NEVER hide dedicated equity-accuracy.html! fixes H4)
    pro_attr = ' data-pro-section="1"' if compact else ""
    gaa_counts = ((eval_report.get("global_all_assets") or {}).get("universe_counts")) or {}
    t_idx = int(gaa_counts.get("equity_and_global_indices") or 35)
    t_etf = int(gaa_counts.get("unique_etfs_evaluated") or 181)
    t_stk = int(gaa_counts.get("core_stocks_total") or 231)
    t_cmd = int(gaa_counts.get("commodity_benchmarks") or 17)
    t_ch = int(gaa_counts.get("personal_channels_12") or 12)
    beginner_teaser = (
        '<div class="causal-beginner-teaser" data-beginner-only="1">'
        '<strong>🌐 专业数据提示：</strong>当前为「新手 3 分钟视图」，实时波动风险锥与全球全资产因果估值总控台已为您自动折叠；'
        f'<a href="{_esc(accuracy_href)}">点此查看全球 {t_idx} 指数 · {t_etf} ETF · {t_stk} 龙头 · {t_cmd} 大宗与 {t_ch} 渠道实时评估 →</a>'
        "</div>"
        if compact
        else ""
    )

    return (
        f"{beginner_teaser}"
        f'<section class="rt-eval-section"{pro_attr} aria-label="实时风险锥与跨资产相关性评估">'
        f"{heading}"
        '<div class="rt-kpi-grid">'
        '<div class="rt-kpi-card">'
        '<div class="rt-kpi-top"><span>跨市场压力指数（FSCI）</span>'
        f'<span class="status-chip {regime_cls}">{_esc(regime_txt)}</span></div>'
        f'<div class="rt-kpi-val">{_esc(fsci_score_txt)}</div>'
        '<div class="sec-sub">综合波动率、套息变动与真实跨资产相关性实时测算（0 为极松，100 为危机）</div>'
        "</div>"
        '<div class="rt-kpi-card">'
        '<div class="rt-kpi-top"><span>20 日美股—美债真实相关性</span>'
        f'<span class="status-chip {"chip-danger" if fsci.get("bond_hedge_impaired") else "chip-ok"}">{_esc(bond_hedge_txt)}</span></div>'
        f'<div class="rt-kpi-val">{_esc(eq_bond_txt)}</div>'
        f'<div class="sec-sub">同步监测 20 日美股—黄金相关性：<strong>{_esc(eq_gold_txt)}</strong>（正相关越高，风偏回撤时同跌风险越大）</div>'
        "</div>"
        '<div class="rt-kpi-card">'
        '<div class="rt-kpi-top"><span>等风险贡献基线（收缩协方差）</span>'
        f'<span class="sec-sub">{_esc(rp_vol_txt)}</span></div>'
        f'<div class="rt-rp-grid">{"".join(rp_pills)}</div>'
        "</div>"
        "</div>"
        f"{tables_html}"
        f"{global_all_html}"
        f"{causal_html}"
        "</section>"
    )

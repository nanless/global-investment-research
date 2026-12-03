"""Render the live Dual-Engine Real-Time Risk Cones, 7-Factor FSCI & Risk-Parity panel."""

from __future__ import annotations

import html as _html
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

if __package__ and "." in __package__:
    from ..equity_research_page import stamp, table
else:
    from equity_research_page import stamp, table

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
    "green_normal_diversification": ("压力较低", "chip-ok"),
    "insufficient_data": ("资料不足", "chip-warn"),
    "amber_elevated_stress": ("压力升温（留意跨资产联动）", "chip-warn"),
    "red_crisis_defense": ("压力偏高", "chip-danger"),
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
        overlay_info = ""
        overlay = item.get("live_overlay")
        if overlay:
            overlay_info = (
                f'<div class="sec-sub">基础模型 {_fmt_pct(item.get("base_forecast_ann_vol_pct"), signed=False)}；'
                f'本次叠加波动率指数 {_fmt_pct(overlay["implied_vol_ann_pct"], signed=False)}，权重 30%。'
                '叠加版本独立验证 0 期，成绩待核。</div>'
            )
        rows.append(
            "<tr>"
            f'<td><strong>{_esc(label)}</strong> <span class="code-tag">{_esc(code)}</span>'
            f'<div class="sec-sub">截至 {_esc(item.get("as_of_date") or "待核")}{_esc(lock_note)}</div></td>'
            f'<td class="num-cell">{_fmt_pct(item.get("forecast_ann_vol_pct"), signed=False, digits=1)}{overlay_info}</td>'
            f'<td class="num-cell">{_fmt_pct(c.get("p10"))} ～ {_fmt_pct(c.get("p90"))}'
            f'<div class="sec-sub">中位 {_fmt_pct(c.get("p50"))}</div></td>'
            f'<td class="num-cell val-neg">{_fmt_pct(item.get("cvar_05_pct"))}</td>'
            f'<td class="num-cell {skill_cls}"><strong>{skill_txt}</strong>'
            f'<div class="sec-sub">样本 {int(ev.get("samples") or 0)} 期</div></td>'
            f'<td class="num-cell">{cov_txt}</td>'
            "</tr>"
        )
    return "".join(rows)


def _render_valuation_inputs(tracks: dict[str, Any]) -> str:
    satellites = tracks.get("global_satellites_panoramic") or {}
    channels = (tracks.get("channel_scores_12") or {}).get("channels") or {}
    rows = []
    labels = {
        "usd_jpy": "美元兑日元", "jp10y_pct": "日本十年国债利率（%）", "jp_core_cpi_pct": "日本核心通胀（%）",
        "fwd_pe": "远期市盈率（倍）", "pb": "市净率（倍）", "roe_fwd_pct": "预期净资产收益率（%）",
        "buyback_yield_pct": "回购收益率（%）", "cd_3y_top_pct": "三年人民币存款（%）",
        "cd_5y_big5_pct": "五年人民币存款（%）", "usd_retail_dep_pct": "外资银行美元存款示例（%）",
        "usd_boc_posted_pct": "中行一年期美元挂牌利率（%）",
    }
    kinds = {
        "observation": "有日期的观测", "issuer_disclosure": "发行人披露",
        "assumption": "模型情景", "catalogue_reference": "渠道库参考", "missing": "待核",
    }
    examples = [
        (item["name"], item.get("valuation_input_basis") or {})
        for item in satellites.get("indices") or [] if item.get("code") == "TOPIX"
    ]
    rates = (channels.get("fx_deposits_wm") or {}).get("actuarial_metrics", {}).get("rate_inputs") or {}
    if rates:
        examples.append(("个人存款试算", rates))
    for name, evidence in examples:
        for key, record in evidence.items():
            value = record.get("value")
            source = str(record.get("source") or "")
            if record.get("kind") == "catalogue_reference":
                source = "当期渠道产品目录 · " + source.partition("#")[2]
            elif source == "fx_USDJPY":
                source = "美元兑日元日线"
            elif source and not source.startswith("https://"):
                source = "已归档的观测记录"
            rows.append(
                "<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in (
                    name, labels.get(key, key), value if value is not None else "待核",
                    kinds.get(record.get("kind"), "待核"), record.get("as_of") or "—",
                    source or ("情景参数" if record.get("kind") == "assumption" else "待核"),
                )) + "</tr>"
            )
    if not rows:
        return ""
    return ('<details><summary>东证指数估值与存款试算使用了哪些输入</summary>'
            '<p>模型情景保留假设，渠道库参考需向银行核实当前条件。发行人披露沿用原文件日期。</p>'
            '<div class="table-wrap"><table class="data-table"><thead><tr><th>用途</th><th>输入</th>'
            '<th>取值</th><th>依据</th><th>日期</th><th>出处</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table></div></details>")


def _known_time(value):
    if not value:
        return "待核"
    if "T" not in value:
        return value
    try:
        return stamp(value)
    except ValueError:
        return "待核"


def _render_card_coverage(family, evidence):
    rows = evidence.get("rows") or []
    if family == "funds" and rows:
        basis = {"catalogue_iopv": "目录同刻参考净值", "dated_iopv": "有时间的参考净值",
                 "same_day_nav": "同日单位净值", "missing": "待核"}
        return table(
            ("基金", "折溢价依据", "报价或估值日（北京）", "入模折溢价", "一年预期回报扣减", "凭证"),
            ((_esc(r["code"]), _esc(basis[r["basis"]]), _esc(_known_time(r.get("observation_at"))),
              _fmt_pct(r.get("selected_premium_pct")), _fmt_pct(r.get("return_1y_deduction_pct"), signed=False),
              _esc("成对凭证齐" if r.get("comparison_receipts")
                   else "仅收盘凭证齐" if r.get("close_status") == "凭证齐" else "待核"))
             for r in rows),
        )
    if family == "rates" and rows:
        basis = {"archive": "直接采用官表", "snapshot_anchor": "状态参考值",
                 "model_shifted": "模型平移", "assumption": "模型假设"}
        markets = {"cn": "中债国债", "us": "美国国债", "tips": "美国通胀保值国债"}
        entries = []
        for row in rows:
            series, term = row["series"].split("_", 1)
            term_label = term[:-1] + ("个月" if term.endswith("M") else "年")
            base = row.get("archive_base") or {}
            receipt = base.get("received_at")
            timing = "待核"
            if receipt:
                prefix = "截点前 " if base.get("known_by_cutoff") else "截点前待核 "
                timing = prefix + _known_time(receipt)
            url = base.get("url")
            source = f'<a href="{_esc(url)}">官表</a>' if isinstance(url, str) and url.startswith("https://") else "待核"
            entries.append((_esc(f"{markets[series]} {term_label}"), _fmt_pct(row["used_yield_pct"], signed=False, digits=4),
                            _esc(basis[row["basis"]]), _fmt_pct(base.get("yield_pct"), signed=False, digits=4),
                            _esc(base.get("observed_on") or "待核"), _esc(timing), source))
        spread = evidence["derived"]
        return table(("曲线期限", "进入拟合的收益率", "模型取值", "官表基底", "官表观察日", "官表实收到件（北京）", "官表来源"), entries) + (
            '<p>美国 10 年通胀补偿率由模型采用的名义收益率减去实际收益率。'
            f'本次差值为 {_fmt_pct(spread["used_yield_pct"], signed=False, digits=4)}，单独列示。</p>'
        )
    if family == "cb_reits" and rows:
        names = {"model_constant": "模型固定值", "source_quote": "行情源原件",
                 "quote_unverified": "原件或收件待核", "index_series": "指数日线分片", "channel_text": "渠道资料",
                 "missing": "共同指数观察待核"}
        providers = {"csindex_perf": "中证指数", "tencent_newfqkline": "腾讯行情"}
        entries = []
        for row in rows:
            role = "用于计算" if row["role"] == "calculation" else "展示参考"
            source = row.get("source") or row.get("disclosure_url")
            cite_text = "行情原址" if row.get("source") else "公告对照"
            cite = f'<a href="{_esc(source)}">{cite_text}</a>' if isinstance(source, str) and source.startswith("https://") else ""
            dates = []
            for field, name in (("observed_at", "行情观察"), ("received_at", "行情实收"),
                                ("series_written_at", "分片生成"), ("disclosure_date", "披露日期"),
                                ("terms_review_date", "条款核查日")):
                if row.get(field):
                    dates.append(f"{name} {_known_time(row[field])}")
            description = names[row["basis"]]
            if row.get("provider") in providers:
                description += f' · {providers[row["provider"]]}'
            value = f'{row["value"]:g} {row["unit"]}' if row["value"] is not None else "待核"
            entries.append((_esc(f'{row["code"]} {row["field"]}'), _esc(role), _esc(value),
                            _esc(description), _esc("；".join(dates) or "待核"), cite))
        return table(("字段", "用途", "取值", "依据", "时间（北京）", "原址"), entries)
    if family in {"precious", "commodities"} and rows:
        identities = {"exchange": "交易所品种", "vendor_spot": "分发商现货", "continuous_proxy": "连续期货"}
        basis_labels = {"core": "核心日线分片", "archive": "规范化行情存档", "missing": "待核"}
        entries = []
        for row in rows:
            source = row.get("selected_receipt") or {}
            comparison = row.get("comparison_point") or {}
            receipt = source.get("received_at")
            selected = basis_labels[row["basis"]]
            if row.get("series_written_at"):
                selected += f'，分片生成 {_known_time(row["series_written_at"])}'
            if receipt:
                selected += f'，源实收 {_known_time(receipt)}'
                if not source.get("known_by_cutoff"):
                    selected += "，截点前待核"
            compared = "同日归档待核"
            if comparison:
                compared = ("同日同值 " if comparison["same_value"] else "同日值不同 ") + _known_time(comparison.get("received_at"))
                if not comparison.get("known_by_cutoff"):
                    compared += "，截点前待核"
            url = source.get("source") or comparison.get("source")
            cite = f'<a href="{_esc(url)}">来源</a>' if isinstance(url, str) and url.startswith("https://") else ""
            value = f'{row["value"]:g} {row["unit"]}' if row["value"] is not None else "待核"
            entries.append((_esc(row["name"]), _esc(identities[row["instrument_basis"]]), _esc(value),
                            _esc(row.get("observed_on") or "待核"), _esc(selected), _esc(compared), cite))
        return table(("基准", "价格口径", "模型末档", "观察日", "所选来源（北京）", "归档对照（北京）", "原址"), entries)
    return ""


def _input_proof(report: dict[str, Any], labels: dict[str, str]) -> str:
    shared = report.get("shared_input_sha256") or {}
    frozen = report.get("frozen_input_comparison") or {}
    factors = report.get("stress_factor_inputs") or {}
    if not shared:
        return ""
    source_names = {
        "gold/data_snapshot.json": "黄金快照", "equity/state/market_state.json": "权益快照",
        "equity/state/klines/core.json": "核心行情",
    }
    frozen_status = {
        "same_edition_and_bytes": "本次采用的三份共享资料与截点前封存的同刊版本一致。",
        "version_differs": "截至本刊截点找到的冻结版本与此次三个实际输入未全部核对一致。",
        "no_version_by_cutoff": "截至本刊截点，尚无可核的同批模型输入冻结版本。",
        "verification_failed": "模型输入冻结版本未通过检查。",
    }.get(frozen.get("status"), "模型输入的历史冻结状态待核。")
    archive_stamp = frozen.get("frozen_captured_at")
    if archive_stamp:
        frozen_status += f"查到版本的采集时间为 {archive_stamp}。"
    parts = [
        '<details><summary>本期模型的共享资料与金融压力输入</summary>'
        '<p>下列摘要来自本次计算读入的原始文件。子模型还会读取其他资料。'
        '这些摘要校验三份共享输入的内容，资料是否在历史截点可用另行检查。</p><ul>'
    ]
    for path, name in source_names.items():
        if checksum := shared.get(path):
            parts.append(
                f'<li>{_esc(name)} <code title="{_esc(checksum)}">{_esc(checksum[:16])}</code></li>'
            )
    parts.append('</ul><p>' + _esc(frozen_status) + '</p>')
    source_labels = {
        "gold_snapshot#vix_close": "黄金快照 VIX 收盘",
        "gold_snapshot#vix_term_evidence.vix": "Cboe VIX 收盘",
        "gold_snapshot#vix_term_evidence.vix3m": "Cboe VIX3M 收盘",
        "gold_snapshot#move_index_close": "黄金快照美债波动率收盘",
        "gold_snapshot#move_index": "黄金快照美债波动率参考值",
        "gold_snapshot#hy_oas_bp": "黄金快照高收益债利差（原单位为基点）",
        "gold_snapshot#sofr_iorb_bp": "黄金快照 SOFR 与准备金利率之差",
        "core_klines#fx_USDJPY": "核心行情美元兑日元日线",
        "core_klines#idx_SPX": "核心行情标普 500 日线",
        "core_klines#rate_US10Y": "核心行情美国十年国债收益率日线",
    }
    if factors:
        rows = []
        for factor, name in labels.items():
            entry = factors.get(factor)
            if entry is None:
                continue
            value = entry.get("model_input")
            shown_value = f'{value:.5g} {entry["unit"]}' if isinstance(value, (int, float)) else "待核"
            date = entry.get("observed_date") or "待核"
            if start := entry.get("reference_start_date"):
                date = f"{start} 至 {date}"
            source = "、".join(source_labels.get(key, "已登记资料") for key in entry["source_selectors"])
            if receipts := entry.get("source_receipts"):
                times = []
                for symbol, receipt in receipts.items():
                    received = datetime.fromisoformat(receipt["received_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
                    times.append(f"{symbol} {received:%Y-%m-%d %H:%M:%S}")
                source += "。北京收件 " + "、".join(times)
            if entry.get("negative_yield_change_proxy"):
                source += "。债券侧用收益率负变动代理"
            score = entry.get("component_score")
            rows.append("<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in (
                name, shown_value, date, source, f"{score:.2f}" if score is not None else "待核",
            )) + "</tr>")
        parts.append('<div class="table-wrap"><table class="data-table"><thead><tr><th>压力因子</th>'
                     '<th>实际输入</th><th>观察日或窗口</th><th>计算取值依据</th><th>分项得分</th>'
                     '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")
    return "".join(parts) + "</details>"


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
        str(fsci.get("regime") or ""), ("资料待核", "chip-warn")
    )
    factor_labels = {
        "vix_stress": "VIX", "vol_term_stress": "同期 VIX 与三个月波动率之比",
        "rate_vol_move": "美债波动率", "credit_hy_oas": "高收益债利差",
        "funding_sofr_iorb": "SOFR 与准备金利率之差", "carry_usdjpy_3d": "美元兑日元三期变化",
        "stock_bond_corr_breakdown": "股债相关性",
    }
    missing = "、".join(factor_labels[k] for k in fsci.get("missing_components", []) if k in factor_labels)
    missing_text = f"待补{missing}。" if missing else ""
    eq_bond = fsci.get("eq_bond_corr_20d")
    eq_gold = fsci.get("eq_gold_corr_20d")
    eq_bond_txt = f"{eq_bond:+.2f}" if isinstance(eq_bond, (int, float)) else "待核"
    eq_gold_txt = f"{eq_gold:+.2f}" if isinstance(eq_gold, (int, float)) else "待核"
    if eq_bond is None:
        bond_hedge_txt = "相关性待核"
    elif eq_bond < 0:
        bond_hedge_txt = "股债负相关"
    elif eq_bond == 0:
        bond_hedge_txt = "线性相关为零"
    elif eq_bond < 0.35:
        bond_hedge_txt = "股债弱正相关"
    else:
        bond_hedge_txt = "股债正相关，对冲可能减弱"

    def window_text(name: str) -> str:
        win = (eval_report.get("pair_windows") or {}).get(name) or {}
        if not win.get("end_date"):
            return "配对区间待核"
        return f'{win["start_date"]} 至 {win["end_date"]}，{win["samples"]} 个配对收益'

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
        '<span class="sec-sub">风险区间采用日线开高低收数据。对照基准采用过去 20 期波动率，以相同七个分位数比较误差。</span></div>'
        f'<a class="btn btn-sm" href="{_esc(accuracy_href)}">查看完整 5 日 / 20 日评估明细 →</a>'
        "</div>"
        if compact
        else '<div class="sec-head" id="realtime-eval">'
        '<div><h2>📊 双引擎实时风险锥、跨资产压力指数与收缩风险平价</h2>'
        '<span class="sec-sub">基础模型用已到期的日线收益校准区间。表内成绩属于纯价格模型，正数表示七分位平均损失小于基准。</span></div>'
        "</div>"
    )

    table_head = (
        "<thead><tr>"
        "<th>核心基准</th>"
        '<th class="num-cell">预测年化波动</th>'
        '<th class="num-cell">80% 收益区间（10%–90%）</th>'
        '<th class="num-cell">5% 尾部预期亏损</th>'
        '<th class="num-cell">基础模型误差改善</th>'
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

    method_card = (
        '<details class="sec-sub"><summary>风险区间研究方法与适用范围</summary>'
        '<p>预测未来 5 或 20 个交易日的累计收益。每日开高低收用于估算波动，只使用已到期的预测误差校准区间。'
        '朴素基准取零均值与过去 20 个交易日的收盘收益标准差。两者在相同预测起点比较七个分位数的平均损失，误差越低越好。</p>'
        '<p>评分版本 equal-pinball-7-v2。覆盖率反映已有样本中落入区间的比例。相邻多日预测存在重叠，'
        '这些成绩未扣交易费用，也不能直接折算为策略收益。美国指数的当期波动率叠加另列，采用它的预测尚待独立验证。</p></details>'
    )
    if not compact:
        method_card += _render_valuation_inputs(eval_report.get("global_all_assets") or {})
        method_card += _input_proof(eval_report, factor_labels)
        cards = []
        for card in eval_report.get("method_cards") or []:
            state = "有本期模型输出" if card["result_available"] else "本期模型输出待核"
            evidence = card.get("factor_coverage")
            if evidence:
                status = f'{evidence["label"]} {evidence["observed"]} / {evidence["denominator"]}。'
                status += " ".join(evidence["notes"])
            else:
                status = "此页尚未逐项核查该方法的因子覆盖。"
            version = card.get("method_source_sha256")
            method = (f'<p class="sec-sub">所列方法及因子源码摘要 '
                      f'<code title="{_esc(version)}">{_esc(version[:16])}</code></p>') if version else ""
            cards.append(
                f'<details><summary>{_esc(card["name"])} · {_esc(state)}</summary>'
                f'<p>{_esc(card["target"])} {_esc(card["baseline"])}</p>'
                f'<p>方法使用{_esc(card["inputs"])}。{_esc(card["limits"])}</p>'
                f'<p>{_esc(status)}</p>{_render_card_coverage(card["family"], evidence or {})}{method}</details>'
            )
        if cards:
            method_card += '<details><summary>各类资产的方法与判断边界</summary>' + "".join(cards) + '</details>'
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
        f'<div class="sec-sub">实际取得 {int(fsci.get("observed_components", len(fsci.get("components") or {})))} / 7 项。至少 4 项可用才计分，按已取得的指标等权。{_esc(missing_text)}</div>'
        "</div>"
        '<div class="rt-kpi-card">'
        '<div class="rt-kpi-top"><span>美股与十年美债收益率反向变动</span>'
        f'<span class="status-chip {"chip-danger" if fsci.get("bond_hedge_impaired") else "chip-ok"}">{_esc(bond_hedge_txt)}</span></div>'
        f'<div class="rt-kpi-val">{_esc(eq_bond_txt)}</div>'
        f'<div class="sec-sub">{_esc(window_text("stock_bond"))}。用收益率对数变化的相反数近似债价变化。</div>'
        f'<div class="sec-sub">美股与现货黄金相关性 <strong>{_esc(eq_gold_txt)}</strong> · {_esc(window_text("stock_gold"))}</div>'
        "</div>"
        '<div class="rt-kpi-card">'
        '<div class="rt-kpi-top"><span>等风险贡献基线（收缩协方差）</span>'
        f'<span class="sec-sub">{_esc(rp_vol_txt)}</span></div>'
        f'<div class="rt-rp-grid">{"".join(rp_pills)}</div>'
        "</div>"
        "</div>"
        f"{tables_html}{method_card}"
        f"{global_all_html}"
        f"{causal_html}"
        "</section>"
    )

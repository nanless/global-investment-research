"""Render the live Dual-Engine Real-Time Risk Cones, 7-Factor FSCI & Risk-Parity panel."""

from __future__ import annotations

import html as _html
from datetime import datetime
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

if __package__ and "." in __package__:
    from ..equity_research_page import stamp, table
    from ..models_v2 import promotion_gate
    from ..models_v2.scoring import QUANTILE_SCORE_VERSION
    from ..quote_sessions import valid_iso_date
else:
    from equity_research_page import stamp, table
    from models_v2 import promotion_gate
    from models_v2.scoring import QUANTILE_SCORE_VERSION
    from quote_sessions import valid_iso_date

from .ashare_causal_panel import render_ashare_causal_panel
from .global_all_asset_panel import render_global_all_asset_panel
from .regime_axes_panel import render_regime_axes_panel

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
    "a_share": "A股（沪深 300）",
    "hk_stock": "港股（恒指）",
    "us_stock": "美股（标普 500）",
    "jp_stock": "日本（东证）",
    "eu_stock": "欧洲（德国 DAX）",
    "gold": "黄金（伦敦金）",
    "cn_30y_cgb": "30年国债(511090)",
    "cn_10y_cgb_511260": "10年国债(511260)",
    "cn_mmf_511360": "短融/货基安全垫(511360)",
}

_SLEEVE_LABEL_ALIASES: dict[str, str] = {
    "511090": "30年国债(511090)",
    "etf_511090": "30年国债(511090)",
    "cn_30y_cgb_511090": "30年国债(511090)",
    "511260": "10年国债(511260)",
    "etf_511260": "10年国债(511260)",
    "cn_10y_cgb": "10年国债(511260)",
    "511360": "短融/货基安全垫(511360)",
    "etf_511360": "短融/货基安全垫(511360)",
    "cn_mmf": "短融/货基安全垫(511360)",
    "mmf": "短融/货基安全垫(511360)",
    "cash": "短融/货基安全垫(511360)",
}

_GOLD_SLEEVE_KEYS: frozenset[str] = frozenset({"gold", "xau", "au", "cmd_xau", "518880", "etf_518880"})
_SAFE_RESERVE_SLEEVE_KEYS: frozenset[str] = frozenset({
    "cn_10y_cgb_511260",
    "511260",
    "etf_511260",
    "cn_10y_cgb",
    "cn_mmf_511360",
    "511360",
    "etf_511360",
    "cn_mmf",
    "mmf",
    "cash",
})


def _round_weights_to_tenths_pct(
    ordered_weights: list[tuple[str, float]],
    *,
    gold_locked: bool,
) -> dict[str, float]:
    """Largest-remainder 0.1% rounding so displayed sleeve pills sum cleanly to 100.0%."""
    raw_tenths: dict[str, float] = {}
    for skey, w in ordered_weights:
        eff_w = 0.0 if (gold_locked and skey.lower() in _GOLD_SLEEVE_KEYS) else max(0.0, float(w))
        raw_tenths[skey] = eff_w * 1000.0
    if not raw_tenths:
        return {}
    target_tenths = round(sum(raw_tenths.values()))
    floors = {k: math.floor(v) if v > 0.0 else 0 for k, v in raw_tenths.items()}
    remainder = target_tenths - sum(floors.values())
    if remainder > 0:
        eligible = sorted(
            (k for k, v in raw_tenths.items() if v > 0.0),
            key=lambda k: (raw_tenths[k] - floors[k], raw_tenths[k]),
            reverse=True,
        )
        for k in eligible[:remainder]:
            floors[k] += 1
    elif remainder < 0:
        eligible = sorted(
            (k for k, f in floors.items() if f > 0),
            key=lambda k: (raw_tenths[k] - floors[k], raw_tenths[k]),
        )
        for k in eligible[:-remainder]:
            floors[k] -= 1
    return {k: floors[k] / 10.0 for k in raw_tenths}


def _esc(text: Any) -> str:
    return _html.escape(str(text if text is not None else ""), quote=True)


def _fmt_pct(val: Any, *, signed: bool = True, digits: int = 2) -> str:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "待核"
    fmt = f"{{:{'+' if signed else ''}.{digits}f}}%"
    return fmt.format(val)


def _render_cone_rows(
    cones: dict[str, Any],
    status: dict[str, Any],
    horizon: str,
    *,
    gold_locked: bool,
    gold_left_base_only: bool = False,
) -> tuple[str, list[str]]:
    rows: list[str] = []
    table_notes: list[str] = []
    for key, (label, code) in _BENCHMARK_LABELS.items():
        item = cones.get(key)
        lock_note = (
            " · 右侧红灯锁（左侧实物Track A单轨分批）"
            if (key == "gold_xau" and gold_locked and gold_left_base_only)
            else (" · 红灯观察（零新仓）" if (key == "gold_xau" and gold_locked) else "")
        )
        state = (status.get(key) or {}).get(horizon)
        if state in {"insufficient_data", "unavailable"}:
            text = "缺少截点前合格行情，或可用样本不足。" if state == "insufficient_data" else "本期计算未完成，结果待复核。"
            rows.append(
                f'<tr data-risk-state="{state}"><td data-col="benchmark"><strong>{_esc(label)}</strong> '
                f'<span class="code-tag">{_esc(code)}</span>{_esc(lock_note)}</td>'
                f'<td colspan="5" class="sec-sub">{text}</td></tr>'
            )
            continue
        if not isinstance(item, dict):
            continue
        risk_attr = history = ""
        if state == "historical_reference":
            risk_attr = ' data-risk-state="historical_reference"'
            latest_label = "最新应有观察日" if key == "gold_xau" else "最近完成会话"
            history = (f'<div class="sec-sub">历史参考 · {latest_label} '
                       f'{_esc(item.get("latest_completed_session"))}</div>')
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
        overlay_marker = ""
        overlay = item.get("live_overlay")
        if overlay:
            overlay_marker = '<sup>*</sup><div class="sec-sub">含隐含波动叠加<sup>*</sup></div>'
            table_notes.append(
                f'* {_esc(label)}（{_esc(code)}）：基础模型年化波动 {_fmt_pct(item.get("base_forecast_ann_vol_pct"), signed=False)}；'
                f'本次叠加波动率指数 {_fmt_pct(overlay["implied_vol_ann_pct"], signed=False)}（权重 30%）。'
                '叠加版本独立验证 0 期，成绩待核。'
            )
        rows.append(
            f'<tr{risk_attr}>'
            f'<td data-col="benchmark"><strong>{_esc(label)}</strong> <span class="code-tag">{_esc(code)}</span>'
            f'<div class="sec-sub">截至 {_esc(item.get("as_of_date") or "待核")}{_esc(lock_note)}</div>{history}</td>'
            f'<td class="num-cell" data-col="ann-vol">{_fmt_pct(item.get("forecast_ann_vol_pct"), signed=False, digits=1)}{overlay_marker}</td>'
            f'<td class="num-cell" data-col="cone-80">{_fmt_pct(c.get("p10"))} ～ {_fmt_pct(c.get("p90"))}'
            f'<div class="sec-sub">中位 {_fmt_pct(c.get("p50"))}</div></td>'
            f'<td class="num-cell val-neg" data-col="cvar-05">{_fmt_pct(item.get("cvar_05_pct"))}</td>'
            f'<td class="num-cell {skill_cls}" data-col="skill"><strong>{skill_txt}</strong>'
            f'<div class="sec-sub">样本 {int(ev.get("samples") or 0)} 期</div></td>'
            f'<td class="num-cell" data-col="coverage">{cov_txt}</td>'
            "</tr>"
        )
    return "".join(rows), table_notes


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
    if not isinstance(value, str) or not value:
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
            ("基金", "折溢价依据", "报价或估值日（北京）", "入模折溢价", "一年收益情景的扣减项", "凭证"),
            ((_esc(r["code"]), _esc(basis.get(r.get("basis"), "依据待核")), _esc(_known_time(r.get("observation_at"))),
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
            series, _, term = str(row.get("series") or "").partition("_")
            term_label = term[:-1] + ("个月" if term.endswith("M") else "年") if term[:-1].isdigit() else "期限待核"
            base = row.get("archive_base") or {}
            receipt = base.get("received_at")
            timing = "待核"
            if receipt:
                prefix = "截点前 " if base.get("known_by_cutoff") else "截点前待核 "
                timing = prefix + _known_time(receipt)
            url = base.get("url")
            source = f'<a href="{_esc(url)}">官表</a>' if isinstance(url, str) and url.startswith("https://") else "待核"
            entries.append((_esc(f'{markets.get(series, "曲线待核")} {term_label}'), _fmt_pct(row.get("used_yield_pct"), signed=False, digits=4),
                            _esc(basis.get(row.get("basis"), "依据待核")), _fmt_pct(base.get("yield_pct"), signed=False, digits=4),
                            _esc(base.get("observed_on") or "待核"), _esc(timing), source))
        spread = evidence.get("derived") or {}
        return table(("曲线期限", "进入拟合的收益率", "模型取值", "官表基底", "官表观察日", "官表实收到件（北京）", "官表来源"), entries) + (
            '<p>美国 10 年通胀补偿率由模型采用的名义收益率减去实际收益率。'
            f'本次差值为 {_fmt_pct(spread.get("used_yield_pct"), signed=False, digits=4)}，单独列示。</p>'
        )
    if family == "cb_reits" and rows:
        names = {"model_constant": "模型固定值", "source_quote": "行情源原件",
                 "quote_unverified": "原件或收件待核", "index_series": "指数日线分片", "channel_text": "渠道资料",
                 "official_terms": "官方条款 · 行情和收件另核", "missing": "共同指数观察待核"}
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
            description = names.get(row.get("basis"), "依据待核")
            if row.get("provider") in providers:
                description += f' · {providers[row["provider"]]}'
            value = f'{row["value"]:g} {row.get("unit", "")}' if isinstance(row.get("value"), (int, float)) else "待核"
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
            selected = basis_labels.get(row.get("basis"), "依据待核")
            if row.get("series_written_at"):
                selected += f'，分片生成 {_known_time(row["series_written_at"])}'
            if receipt:
                selected += f'，源实收 {_known_time(receipt)}'
                if not source.get("known_by_cutoff"):
                    selected += "，截点前待核"
            compared = "同日归档待核"
            if comparison:
                agreement = {True: "同日同值", False: "同日值不同"}.get(comparison.get("same_value"), "同值待核")
                compared = agreement + " " + _known_time(comparison.get("received_at"))
                if not comparison.get("known_by_cutoff"):
                    compared += "，截点前待核"
            url = source.get("source") or comparison.get("source")
            cite = f'<a href="{_esc(url)}">来源</a>' if isinstance(url, str) and url.startswith("https://") else ""
            value = f'{row["value"]:g} {row.get("unit", "")}' if isinstance(row.get("value"), (int, float)) else "待核"
            entries.append((_esc(row["name"]), _esc(identities.get(row.get("instrument_basis"), "口径待核")), _esc(value),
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
        "etfs_offshore_klines#etf_TLT": "离岸 ETF K 线（TLT）",
        "etfs_onshore_klines#etf_511090": "境内 ETF K 线（511090）",
        "etfs_onshore_klines#etf_511260": "境内 ETF K 线（511260）",
        "etfs_onshore_klines#etf_511360": "境内 ETF K 线（511360）",
    }

    def _selector_label(key: str) -> str:
        if key in source_labels:
            return source_labels[key]
        if key.startswith("etfs_offshore_klines#"):
            ticker = key.partition("#")[2].removeprefix("etf_")
            return f"离岸 ETF K 线（{ticker}）"
        if key.startswith("etfs_onshore_klines#"):
            ticker = key.partition("#")[2].removeprefix("etf_")
            return f"境内 ETF K 线（{ticker}）"
        return "已登记资料"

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
            source = "、".join(_selector_label(key) for key in entry["source_selectors"])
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


_ASHARE_LAB_CTA_RE = re.compile(
    r'<a class="btn btn-sm" href="[^"]*equity-accuracy\.html#ashare-causal-panel">展开全部\s+\d+\s+只标的与因果回测\s*→</a>'
)
_ASHARE_LAB_SEP_ROW_RE = re.compile(
    r'<tr class="causal-sep-row"><td colspan="9">……\s*首页精简展示部分行业，其余\s+\d+\s+个行业请点上方按钮查看全量表\s*……</td></tr>'
)
_ASHARE_FUND_LINK_RE = re.compile(
    r'href="asset-news\.html\?asset_id=fund%3Aa-share%3A([^"&]+)#asset-news-index"'
)


def _verified_promoted_by_track(eval_report: dict[str, Any] | None) -> dict[str, bool]:
    """Fail-closed per-track promotion lookup verified against `promotion_gate.verified_verdict`."""
    out: dict[str, bool] = {tid: False for tid in promotion_gate.TRACK_IDS}
    if not isinstance(eval_report, dict):
        out["rates_channels"] = False
        return out
    ga = eval_report.get("global_all_assets")
    if not isinstance(ga, dict):
        out["rates_channels"] = False
        return out
    pmap = ga.get("promotion_gate_status")
    edition = ga.get("edition_id") or eval_report.get("edition_id")
    if not isinstance(pmap, dict) or set(pmap) != set(promotion_gate.TRACK_IDS) or not edition:
        out["rates_channels"] = False
        return out
    gold_blocked = bool(eval_report.get("gold_locked"))
    for tid in promotion_gate.TRACK_IDS:
        val = pmap.get(tid)
        if not isinstance(val, dict) or val.get("promoted") is not True:
            out[tid] = False
            continue
        if tid == "commodities" and gold_blocked:
            out[tid] = False
            continue
        out[tid] = bool(promotion_gate.verified_verdict(tid, val, edition=edition))
    out["rates_channels"] = out["fixed_income"]
    return out


def _adapt_ashare_panel_for_reader(causal_html: str) -> str:
    """Replace lab-only expansion CTAs inside the compact A-share panel with honest reader targets."""
    if not causal_html:
        return causal_html
    out = _ASHARE_LAB_CTA_RE.sub(
        '<a class="btn btn-sm" href="screener.html">筛选全部核心股与估值 →</a>',
        causal_html,
    )
    out = _ASHARE_LAB_SEP_ROW_RE.sub("", out)
    out = _ASHARE_FUND_LINK_RE.sub(r'href="etfs.html#q=\1"', out)
    return out


def render_realtime_eval_panel(
    eval_report: dict[str, Any] | None,
    *,
    compact: bool = False,
    accuracy_href: str = "equity-accuracy.html#realtime-eval",
    site_profile: str | None = None,
) -> str:
    """Render the edition's risk estimates and disclose any missing model output."""
    is_reader = (
        site_profile == "reader"
        if site_profile is not None
        else accuracy_href.strip().lower().split("#", 1)[0].endswith("scorecard.html")
    )
    if not isinstance(eval_report, dict):
        anchor = "sec-realtime-eval" if compact else "realtime-eval"
        return (
            f'<section id="{anchor}" class="callout" data-model-build-state="unavailable">'
            '<h2>本期模型未生成</h2><p>本期风险区间、相对估值和渠道评分均待复核。已登记的历史研究仍可查阅。</p>'
            '<span id="global-all-asset-panel"></span><span id="ashare-causal-panel"></span>'
            '<span id="commodity-model"></span></section>'
        )
    labels = {
        "ashare": "A 股因果估值", "us": "美股因果估值", "hk": "港股因果估值",
        "global_satellites": "非美市场估值", "commodities": "黄金与商品估值",
        "fixed_income": "固收与现金估值", "channels_12": "个人渠道评分",
    }
    status = eval_report.get("model_status")
    missing = [label for key, label in labels.items() if not isinstance(status, dict) or status.get(key) != "ready"]
    cones_5d = eval_report.get("risk_cones_5d") or {}
    cones_20d = eval_report.get("risk_cones_20d") or {}
    fsci = eval_report.get("fsci_7factor") or {}
    rp = eval_report.get("risk_parity_equity_gold_sleeve") or {}
    gold_locked = bool(eval_report.get("gold_locked"))
    price_input = eval_report.get("risk_series_input") or {}
    input_status = price_input.get("status")
    risk_status = eval_report.get("risk_status") or {}
    for key, (name, _) in _BENCHMARK_LABELS.items():
        states = risk_status.get(key) or {}
        for horizon, duration in (("5d", "5 日"), ("20d", "20 日")):
            if states.get(horizon) == "unavailable":
                missing.append(f"{name} {duration}风险区间")
    if not risk_status and not cones_5d and not cones_20d and input_status != "unavailable":
        missing.append("风险区间")
    if not fsci:
        missing.append("跨市场压力指数")
    if missing:
        display_status = (
            '<aside class="callout" data-model-build-state="partial" aria-label="本期模型缺口">'
            f'<strong>本期部分模型未生成</strong><p>以下结果待复核：{_esc("、".join(missing))}。'
            '已生成的结果和已登记的历史研究仍可分别查看。</p></aside>'
        )
    else:
        display_status = '<span hidden data-model-build-state="ready"></span>'
    cutoff = str(eval_report.get("snapshot_cutoff_cst") or "").replace("T", " ").removesuffix("+08:00")
    edition = str(eval_report.get("edition_id") or "")
    dated_input = _esc(f"输入截点：北京时间 {cutoff} · 期号 {edition}" if cutoff and edition else "输入截点待核")
    price_edition = price_input.get("edition")
    price_receipt = _known_time(price_input.get("known_at"))
    if input_status == "unavailable":
        price_note = "截点前缺可核日线，本期价格风险区间、股债相关性及组合共同收益各项按证据列示。"
    elif input_status in {"frozen_input", "published_archive"}:
        label = "已封存行情" if input_status == "frozen_input" else "已发布行情档案"
        price_note = f"价格模型采用截点前可用的{label}，行情期号 {price_edition or '待核'}，可核时点（北京）{price_receipt}。"
    elif input_status == "current_file":
        price_note = f"价格模型采用当前行情分片，行情期号 {price_edition or '待核'}，可核时点（北京）{price_receipt}。"
    else:
        price_note = "所用价格序列的封存与收件时点待核。"
    stress_time = _known_time(eval_report.get("stress_gold_snapshot_at"))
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
        bond_hedge_txt, bond_chip_cls = "相关性待核", "chip-warn"
    elif eq_bond < 0:
        bond_hedge_txt, bond_chip_cls = "股债负相关", "chip-ok"
    elif eq_bond == 0:
        bond_hedge_txt, bond_chip_cls = "线性相关为零", "chip-ok"
    elif eq_bond < 0.35:
        bond_hedge_txt, bond_chip_cls = "股债弱正相关", "chip-warn"
    else:
        bond_hedge_txt, bond_chip_cls = "股债正相关，对冲可能减弱", "chip-danger"

    def window_text(name: str) -> str:
        win = (eval_report.get("pair_windows") or {}).get(name) or {}
        if not win.get("end_date"):
            return "配对区间待核"
        return f'{win["start_date"]} 至 {win["end_date"]}，{win["samples"]} 个配对收益'

    sb_meta = (eval_report.get("pair_windows") or {}).get("stock_bond") or {}
    if "negative_yield_change_proxy" not in sb_meta:
        sb_input_meta = (eval_report.get("stress_factor_inputs") or {}).get("stock_bond_corr_breakdown") or {}
        if "negative_yield_change_proxy" in sb_input_meta:
            sb_meta = sb_input_meta
    neg_yield_proxy = sb_meta.get("negative_yield_change_proxy")
    if neg_yield_proxy is True:
        bond_card_title = "美股与十年美债收益率反向变动"
        bond_card_footnote = f'{window_text("stock_bond")}。用收益率对数变化的相反数近似债价变化。'
    elif neg_yield_proxy is False:
        bond_card_title = "美股与长期美债 ETF (TLT) 120 日相关性"
        bond_card_footnote = f'{window_text("stock_bond")}。基于 120 个交易日 SPX 与 TLT 真实收盘价收益计算。'
    else:
        bond_card_title = "美股与长期美债相关性"
        bond_card_footnote = f'{window_text("stock_bond")}。'

    rp_weights = rp.get("weights") or {}
    rp_rcs = rp.get("risk_contributions_pct") or {}
    ordered_rp_items: list[tuple[str, float]] = []
    seen_rp_keys: set[str] = set()
    for skey in _SLEEVE_LABELS:
        val = rp_weights.get(skey)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            ordered_rp_items.append((skey, float(val)))
            seen_rp_keys.add(skey)
    for skey, val in rp_weights.items():
        if skey in seen_rp_keys:
            continue
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            ordered_rp_items.append((skey, float(val)))
            seen_rp_keys.add(skey)

    disp_pcts = _round_weights_to_tenths_pct(ordered_rp_items, gold_locked=gold_locked)
    s2_block = rp.get("stage2_safe_reserve") if isinstance(rp.get("stage2_safe_reserve"), dict) else {}
    s2_explicit = set((s2_block.get("weights") or {}).keys())
    stage2_keys = [
        k for k, _ in ordered_rp_items
        if (k in s2_explicit) or (not s2_explicit and k.lower() in _SAFE_RESERVE_SLEEVE_KEYS)
    ]
    stage2_key_set = set(stage2_keys)
    stage1_keys = [k for k, _ in ordered_rp_items if k not in stage2_key_set]

    dt_gauth = ((eval_report.get("dual_track_signals") or {}).get("gold_authorization") or {}) if isinstance(eval_report, dict) else {}
    gold_left_base_only = bool(
        gold_locked and dt_gauth.get("mode") == "left_base_only" and dt_gauth.get("left_authorized")
    )
    gold_left_cap_pct = float(dt_gauth.get("left_cap_pct") or 0.0) if gold_left_base_only else 0.0

    def _render_sleeve_pill(skey: str) -> str:
        slabel = _SLEEVE_LABELS.get(skey) or _SLEEVE_LABEL_ALIASES.get(skey.lower()) or skey
        is_gold_lock = skey.lower() in _GOLD_SLEEVE_KEYS and gold_locked
        pct_val = 0.0 if is_gold_lock else disp_pcts.get(skey, 0.0)
        w_txt = (
            f"0.0%（右侧锁·实物左侧≤{gold_left_cap_pct:.2f}%单轨）"
            if (is_gold_lock and gold_left_base_only and gold_left_cap_pct > 0)
            else ("0.0%（红灯锁）" if is_gold_lock else f"{pct_val:.1f}%")
        )
        rc = rp_rcs.get(skey)
        rc_txt = f"风险贡献 {rc:.1f}%" if isinstance(rc, (int, float)) and not isinstance(rc, bool) else ""
        cls = "rt-rp-pill rt-rp-locked" if is_gold_lock else "rt-rp-pill"
        return (
            f'<div class="{cls}" data-rp-sleeve="{_esc(skey)}"><span class="rt-rp-name">{_esc(slabel)}</span>'
            f'<strong class="rt-rp-val">{w_txt}</strong>'
            f'<span class="sec-sub">{_esc(rc_txt)}</span></div>'
        )

    is_two_stage_alloc = rp.get("allocator_mode") == "two_stage_rmb_all_weather" or bool(stage2_keys)
    rp_card_title = "两阶段人民币全天候配置（风险预算 + 安全垫）" if is_two_stage_alloc else "等风险贡献基线（收缩协方差）"
    if stage1_keys and stage2_keys:
        s1_pills = "".join(_render_sleeve_pill(k) for k in stage1_keys)
        s2_pills = "".join(_render_sleeve_pill(k) for k in stage2_keys)
        s1_total = sum(0.0 if (k.lower() in _GOLD_SLEEVE_KEYS and gold_locked) else disp_pcts.get(k, 0.0) for k in stage1_keys)
        s2_total = sum(disp_pcts.get(k, 0.0) for k in stage2_keys)
        grand_total = s1_total + s2_total
        rp_body_html = (
            f'<div data-rp-stage="stage1" style="margin-top:6px;">'
            f'<div class="sec-sub"><strong>第一阶段 · 风险增长与久期仓（合计 {s1_total:.1f}%）</strong></div>'
            f'<div class="rt-rp-grid">{s1_pills}</div></div>'
            f'<div data-rp-stage="stage2" style="margin-top:8px;">'
            f'<div class="sec-sub"><strong>第二阶段 · 安全垫储备仓（合计 {s2_total:.1f}%）</strong></div>'
            f'<div class="rt-rp-grid">{s2_pills}</div></div>'
            f'<div class="sec-sub" style="margin-top:6px;">全组合 {len(ordered_rp_items)} 项权重合计 <strong>{grand_total:.1f}%</strong></div>'
        )
    else:
        all_pills = "".join(_render_sleeve_pill(k) for k, _ in ordered_rp_items)
        rp_body_html = f'<div class="rt-rp-grid">{all_pills}</div>'

    rows_5d, notes_5d = _render_cone_rows(cones_5d, risk_status, "5d", gold_locked=gold_locked, gold_left_base_only=gold_left_base_only)
    rows_20d, notes_20d = _render_cone_rows(cones_20d, risk_status, "20d", gold_locked=gold_locked, gold_left_base_only=gold_left_base_only)

    compact_cta_label = "查看公开预测记分卡 →" if is_reader else "查看完整 5 日 / 20 日评估明细 →"
    heading = (
        '<div class="sec-head" id="sec-realtime-eval">'
        '<div><h2>📊 本期价格风险区间与跨资产相关性</h2>'
        '<span class="sec-sub">风险区间采用日线开高低收数据。对照基准采用过去 20 期波动率，以相同七个分位数比较误差。</span></div>'
        f'<a class="btn btn-sm" href="{_esc(accuracy_href)}">{compact_cta_label}</a>'
        "</div>"
        if compact
        else '<div class="sec-head" id="realtime-eval">'
        '<div><h2>📊 本期价格风险区间、跨资产压力与等风险贡献</h2>'
        '<span class="sec-sub">基础模型用已到期的日线收益校准区间。表内成绩属于纯价格模型，正数表示七分位平均损失小于基准。</span></div>'
        "</div>"
    )

    table_colgroup = (
        "<colgroup>"
        '<col style="width:26%;">'
        '<col style="width:14%;">'
        '<col style="width:20%;">'
        '<col style="width:13%;">'
        '<col style="width:14%;">'
        '<col style="width:13%;">'
        "</colgroup>"
    )
    table_head = (
        "<thead><tr>"
        '<th data-col="benchmark">核心基准</th>'
        '<th class="num-cell" data-col="ann-vol">预测年化波动</th>'
        '<th class="num-cell" data-col="cone-80">80% 收益区间（10%–90%）</th>'
        '<th class="num-cell" data-col="cvar-05">5% 尾部预期亏损</th>'
        '<th class="num-cell" data-col="skill">基础模型误差改善</th>'
        '<th class="num-cell" data-col="coverage">80% / 90% 实测覆盖</th>'
        "</tr></thead>"
    )

    rows_5d_body = rows_5d or '<tr><td colspan="6" class="sec-sub">本期暂缺 5 日风险区间。</td></tr>'
    rows_20d_body = rows_20d or '<tr><td colspan="6" class="sec-sub">20 日波段样本积累中，暂未生成覆盖统计。</td></tr>'
    notes_5d_html = "".join(f'<p class="risk-table-note">{note}</p>' for note in notes_5d)
    notes_20d_html = "".join(f'<p class="risk-table-note">{note}</p>' for note in notes_20d)
    tables_html = (
        '<div class="rt-cone-tabs" data-rt-cone-tabs="1">'
        '<div class="filter-row" role="tablist" style="margin-bottom:10px;">'
        '<button type="button" role="tab" aria-selected="true" class="filter-pill active" data-rt-horizon="5d">5 个交易日短期风险锥</button>'
        '<button type="button" role="tab" aria-selected="false" class="filter-pill" data-rt-horizon="20d">20 个交易日波段风险锥</button>'
        "</div>"
        '<div class="table-wrap" role="tabpanel" data-rt-pane="5d">'
        f'<table class="data-table" style="table-layout:fixed;min-width:680px;">{table_colgroup}{table_head}<tbody>{rows_5d_body}</tbody></table>'
        f"{notes_5d_html}"
        "</div>"
        '<div class="table-wrap" role="tabpanel" data-rt-pane="20d" hidden>'
        f'<table class="data-table" style="table-layout:fixed;min-width:680px;">{table_colgroup}{table_head}<tbody>{rows_20d_body}</tbody></table>'
        f"{notes_20d_html}"
        "</div>"
        "</div>"
    )

    score_version = None
    for cone_group in (cones_5d, cones_20d):
        if not isinstance(cone_group, dict):
            continue
        for cone_item in cone_group.values():
            if isinstance(cone_item, dict):
                method_tag = (cone_item.get("evaluation") or {}).get("method")
                if isinstance(method_tag, str) and method_tag.strip():
                    score_version = method_tag.strip()
                    break
        if score_version:
            break
    score_version = score_version or QUANTILE_SCORE_VERSION

    score_version_prefix = "" if is_reader else f"评分版本 {_esc(score_version)}。"
    method_card = (
        '<details class="sec-sub"><summary>风险区间研究方法与适用范围</summary>'
        '<p>预测未来 5 或 20 个交易日的累计收益。每日开高低收用于估算波动，只使用已到期的预测误差校准区间。'
        '朴素基准取零均值与过去 20 个交易日的收盘收益标准差。两者在相同预测起点比较七个分位数的连续 CRPS 误差，误差越低越好。</p>'
        f'<p>{score_version_prefix}覆盖率反映已有样本中落入区间的比例。相邻多日预测存在重叠，'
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
    promoted_by_track = _verified_promoted_by_track(eval_report)
    overall_dir_mode = (
        "promoted_directional"
        if any(promoted_by_track.get(tid, False) for tid in promotion_gate.TRACK_IDS)
        else "vol_only"
    )
    eff_profile = "reader" if is_reader else "lab"

    causal_html = render_ashare_causal_panel(
        eval_report.get("ashare_panoramic"),
        compact=compact,
        detail_href="equity-accuracy.html#ashare-causal-panel",
        gold_left_base_only=gold_left_base_only,
        site_profile=eff_profile,
        track_promoted=bool(promoted_by_track.get("a_share", False)),
    )
    if is_reader and compact:
        causal_html = _adapt_ashare_panel_for_reader(causal_html)
    raw_gaa = eval_report.get("global_all_assets")
    gaa_payload = dict(raw_gaa) if isinstance(raw_gaa, dict) else raw_gaa
    if isinstance(gaa_payload, dict):
        if not gaa_payload.get("ashare_panoramic") and isinstance(eval_report.get("ashare_panoramic"), dict):
            gaa_payload["ashare_panoramic"] = eval_report["ashare_panoramic"]
        if dt_gauth:
            gaa_payload["gold_dual_track_auth"] = dt_gauth
            if isinstance(gaa_payload.get("commodities_panoramic"), dict):
                gaa_payload["commodities_panoramic"] = {
                    **gaa_payload["commodities_panoramic"],
                    "gold_dual_track_auth": dt_gauth,
                }
    regime_axes_src = (
        (gaa_payload.get("regime_axes_summary") if isinstance(gaa_payload, dict) else None)
        or (
            (eval_report.get("ashare_panoramic") or {}).get("regime_axes_summary")
            if isinstance(eval_report.get("ashare_panoramic"), dict)
            else None
        )
    )
    regime_axes_html = render_regime_axes_panel(
        regime_axes_src,
        direction_mode=overall_dir_mode,
        compact=compact,
    )
    global_all_html = render_global_all_asset_panel(
        gaa_payload,
        compact=compact,
        detail_href="screener.html" if is_reader else "equity-accuracy.html#global-all-asset-panel",
        site_profile=eff_profile,
        promoted_by_track=promoted_by_track,
    )
    global_all_html = global_all_html or '<div id="global-all-asset-panel"><span id="commodity-model"></span>本期跨资产估值未生成。</div>'
    causal_html = causal_html or '<div id="ashare-causal-panel">本期 A 股估值未生成。</div>'
    allocation_window = eval_report.get("allocation_input_window") or {}
    allocation_description = (
        "人民币共同计价，先对齐各资产及汇率的共同日期，再计算收益。"
        if allocation_window.get("currency") == "CNY" else "共用计价信息待核。"
    )
    start = valid_iso_date(allocation_window.get("start_date"))
    end = valid_iso_date(allocation_window.get("end_date"))
    aligned = allocation_window.get("aligned_returns")
    allocation_sample = (
        f"{start} 至 {end}，{aligned} 个配对收益。"
        if start and end and start < end and type(aligned) is int and aligned > 0 else "组合计算窗口与配对收益数待核。"
    )
    # Only hide in beginner mode on compact homepage (NEVER hide dedicated equity-accuracy.html! fixes H4)
    pro_attr = ' data-pro-section="1"' if compact else ""
    beginner_teaser_label = (
        "查看公开预测记分卡与历史准确度 →" if is_reader else "查看本期风险区间、估值与历史准确度 →"
    )
    beginner_teaser = (
        '<div class="causal-beginner-teaser" data-beginner-only="1">'
        '<strong>各资产模型</strong> '
        f'<a href="{_esc(accuracy_href)}">{beginner_teaser_label}</a>'
        "</div>"
        if compact
        else ""
    )

    return (
        f"{display_status}{beginner_teaser}"
        f'<section class="rt-eval-section"{pro_attr} aria-label="本期风险区间与跨资产相关性">'
        f'{heading}<p class="sec-sub">{dated_input}。盘中报价与交易日口径见行情页。</p>'
        f'<p class="sec-sub" data-risk-input-state="{_esc(input_status or "unknown")}">{_esc(price_note)}</p>'
        '<div class="rt-kpi-grid">'
        '<div class="rt-kpi-card">'
        '<div class="rt-kpi-top"><span>跨市场压力指数（FSCI）</span>'
        f'<span class="status-chip {regime_cls}">{_esc(regime_txt)}</span></div>'
        f'<div class="rt-kpi-val">{_esc(fsci_score_txt)}</div>'
        f'<div class="sec-sub">实际取得 {int(fsci.get("observed_components", len(fsci.get("components") or {})))} / 7 项。至少 4 项可用才计分，按已取得的指标等权。{_esc(missing_text)}黄金快照输入时点（北京）{_esc(stress_time)}。</div>'
        "</div>"
        '<div class="rt-kpi-card">'
        f'<div class="rt-kpi-top"><span>{_esc(bond_card_title)}</span>'
        f'<span class="status-chip {bond_chip_cls}">{_esc(bond_hedge_txt)}</span></div>'
        f'<div class="rt-kpi-val">{_esc(eq_bond_txt)}</div>'
        f'<div class="sec-sub">{_esc(bond_card_footnote)}</div>'
        f'<div class="sec-sub">美股与现货黄金相关性 <strong>{_esc(eq_gold_txt)}</strong> · {_esc(window_text("stock_gold"))}</div>'
        "</div>"
        '<div class="rt-kpi-card">'
        f'<div class="rt-kpi-top"><span>{_esc(rp_card_title)}</span>'
        f'<span class="sec-sub">{_esc(allocation_description)} {_esc(rp_vol_txt)}</span></div>'
        f'<div class="sec-sub">{_esc(allocation_sample)}</div>'
        f"{rp_body_html}"
        "</div>"
        "</div>"
        f"{tables_html}{method_card}"
        f"{regime_axes_html}"
        f"{global_all_html}"
        f"{causal_html}"
        "</section>"
    )

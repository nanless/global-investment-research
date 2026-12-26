"""Unified four-section dossier card builder & renderer for all registered and watch-only assets."""

from __future__ import annotations

from html import escape
from math import isfinite
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

GAP_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "current_chart_file_arrived_after_cutoff": (
        "当前行情图表文件在正式模型截点之后收到",
        "模型估值锚定当期冻结快照，不将刊后图表混入未重跑模型。",
    ),
    "missing_before_cutoff": (
        "正式截点内缺同口径收盘行情",
        "仅保留最近已核历史收盘作参照，不做当日估值外推。",
    ),
    "archived_series_flagged_stale": (
        "已归档参考序列存在接口超时或滞后",
        "保留上一已核观测值（如 ECB 欧元曲线），不作为当期跨市触发器。",
    ),
    "issuer_disclosures_not_fully_checked": (
        "公司公告原文或分钟级时间戳覆盖尚待补齐",
        "以日级披露易/交易所公告索引作参考，事件归因保留时序边界。",
    ),
    "fund_close_delivered_by_fewer_than_two_independent_sources": (
        "基金收盘价未完成双独立数据源交叉印证",
        "保留历史可读读数备查，不计入最新交易日双源覆盖。",
    ),
    "fund_price_nav_does_not_have_a_verified_same_day_pair": (
        "尚未取得同估值日官方净值与双源收盘配对",
        "严禁将前日历史净值与最新收盘跨日拼算折溢价；披露按管理人文件。",
    ),
    "no_native_model_output_for_this_registry_identity": (
        "本标的暂无独立模型输出",
        "仅展示已核事实观测与同类估值/风控方法论参照。",
    ),
    "no_chart_selector_match_reported_for_this_asset_model": (
        "模型用价与前端图表版本映射关系待核",
        "估值输入以冻结快照账本为准，前端图表单独标明自身报价时点。",
    ),
    "fundamental_evidence_missing_or_partial": (
        "经营财务证据或非 A/H 股分红明细缺失或不完整",
        "可用当期冻结估值及最近完整财报期 TTM 数据作历史参照。",
    ),
    "no_same_instrument_forecast_registration": (
        "暂无同标的事前预测登记",
        "以所属资产类别的目标与中性基准作对照，不给出确定性点位预测。",
    ),
    "no_scored_outcome_for_registered_forecasts": (
        "已登记预测尚无可计分到期终值",
        "按预设观察窗与实际截止日结算，不提前截断成绩。",
    ),
    "news_ablation_has_no_verified_event_material": (
        "新闻增量对照尚无当期核证事件原件",
        "保持事实观察中性，等待后续官方公告或权威新闻原件。",
    ),
}

_FUND_KINDS = frozenset({"listed_fund", "lof", "otc_fund"})
_EQUITY_KINDS = frozenset({"stock", "index", "sector"})
_MACRO_KINDS = frozenset({"rate", "credit", "fx", "fx_reference", "commodity", "repo", "liquidity_reference"})
_GOLD_IDS = frozenset({"cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999", "cmd_AuTD"})
_UNVERIFIED_STATUS_TOKENS = ("无可核", "失败", "待核", "尚待核")
_QUERY_ROUTE_TOKENS = ("查询", "部分窗口", "当班", "线索")
_VERIFIED_STATUS_TOKENS = ("事实原件已收", "分发行情已收", "交易所查询已收", "已核会话")


def _num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and isfinite(val)


def _fmt_num_exact(val: float) -> str:
    """Preserve original decimal precision without :g 6-sig-fig truncation."""
    text = f"{val:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _https_ok(url: Any) -> bool:
    if not isinstance(url, str) or not url:
        return False
    p = urlsplit(url)
    return p.scheme == "https" and bool(p.hostname)


def _classify_sources(sources: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[str], list[str], list[str]]:
    verified: list[str] = []
    routes: list[str] = []
    secondary: list[str] = []
    unverified: list[str] = []
    for src in sources:
        lbl = str(src.get("label") or "").strip() or "未命名来源"
        st = str(src.get("status") or "").strip()
        stype = str(src.get("source_type") or "").strip()
        has_url = _https_ok(src.get("url"))

        if stype == "unverified" or any(tok in st for tok in _UNVERIFIED_STATUS_TOKENS):
            unverified.append(f"{lbl}（{st or '无回执'}）")
        elif stype == "query_route" or any(tok in st for tok in _QUERY_ROUTE_TOKENS):
            routes.append(f"{lbl}（{st or '查询'}）")
        elif stype == "verified_receipt" or any(tok in st for tok in _VERIFIED_STATUS_TOKENS):
            if has_url or "已核会话" in st:
                verified.append(f"{lbl}（{st or '已收'}）")
            else:
                unverified.append(f"{lbl}（缺URL）")
        elif stype == "secondary_ref" or (has_url and "使用条件另核" in st):
            secondary.append(f"{lbl}（{st or '参考'}）")
        else:
            unverified.append(f"{lbl}（{st or '未分类'}）")
    return verified, routes, secondary, unverified


def _not_applicable_note(kind: str, asset_id: str) -> str:
    if kind in {"index", "sector"}:
        return "单体企业自由现金流（FCF）与股息贴现不适用；改用指数/行业成分权重聚合与宽基相对强弱。"
    if kind == "otc_fund":
        return "场外基金无二级市场实时成交价，场内折溢价指标不适用；改用净值总收益与申赎费率对比。"
    if kind in {"rate", "credit", "repo", "fx", "fx_reference", "liquidity_reference"}:
        return "权益市盈率（PE）/市净率（PB）不适用；改用收益率曲线、利差基点、利率平价及占款净息。"
    if kind == "commodity" or asset_id in _GOLD_IDS:
        return "企业盈利折现模型不适用；改用实际利率（DFII10）、现货交割口径（SGE）及远期期限结构。"
    if kind in {"channel", "channel_product"}:
        return "高频二级市场价格弹性不适用；改用合同现金流、税费新老划断及流动性退出条件。"
    return "跨市场/跨日未经同源核验的估算倍数不适用；各指标仅在其同口径同日样本内比较。"


def _detect_gold_lock(asset_id: str, proof: Mapping[str, Any], eval_out: Mapping[str, Any]) -> bool | None:
    native = [r for r in (proof.get("model_rows") or ()) if isinstance(r, Mapping)]
    for row in native:
        cond = row.get("conditions")
        if isinstance(cond, Mapping) and "gold_locked" in cond:
            return bool(cond["gold_locked"])
    if asset_id in _GOLD_IDS:
        return eval_out.get("status") == "黄金红灯"
    return None


def build_dossier_card(
    asset: Mapping[str, Any],
    proof: Mapping[str, Any],
    method: Mapping[str, Any],
    outputs: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]],
    cutoff_iso: str,
    *,
    edition_id: str = "",
    post_fund_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build canonical four-section dossier card (评估 / 估值 / 条件式观点 / 证据与缺证)."""
    asset_id = str(asset.get("id") or "")
    code = str(asset.get("code") or asset_id)
    name = str(asset.get("name") or asset_id)
    kind = str(asset.get("kind") or "reference")
    market = str(asset.get("market") or asset.get("venue") or "non-equity")
    watch_only = bool(asset.get("watch_only"))
    edition_lbl = edition_id or cutoff_iso[:10]

    eval_out = outputs.get("evaluation") or {}
    val_out = outputs.get("valuation") or {}
    fc_out = outputs.get("forecast") or {}
    gold_locked = _detect_gold_lock(asset_id, proof, eval_out)

    # 1. 评估
    eval_parts = [
        f"状态：{eval_out.get('status') or '证据待齐'}（{eval_out.get('summary') or '按同类口径独立核对'}）",
    ]
    if eval_out.get("value") is not None:
        eval_parts.append(f"计分/读数：{eval_out['value']}")
    if kind in {"channel", "channel_product"} and ("private" in code or "trust" in code):
        eval_parts.append("合规红线：无当期核验合同文本，强制维持「产品资料待核」")
    if gold_locked is True:
        eval_parts.append(f"黄金风控（版次 {edition_lbl}）：黄金红灯生效中，新开黄金仓位 0%")
    elif gold_locked is False and asset_id in _GOLD_IDS:
        eval_parts.append(f"黄金风控（版次 {edition_lbl}）：红灯未锁定，按当期条件评估")
    eval_parts.append(f"不适用与替代：{ _not_applicable_note(kind, asset_id) }")
    evaluation_text = "；".join(eval_parts) + "。"

    # 2. 估值 + 就近原件链接
    val_parts = [
        f"冻结模型口径（版次 {edition_lbl}，截点 {cutoff_iso}）：{val_out.get('status') or '待核'} — {val_out.get('summary') or ''}",
    ]
    if val_out.get("value") is not None:
        val_method = method.get("valuation") or "同口径冻结估值模型"
        val_parts.append(f"冻结模型读数：{val_out['value']}（指标/方法：{val_method}）")

    same_day_paired = False
    has_dual_source_close = bool(
        post_fund_info
        and _num(post_fund_info.get("close"))
        and (post_fund_info.get("has_dual_source_close") or post_fund_info.get("same_day_nav"))
    )
    same_day_prem: float | None = None
    valuation_links: list[dict[str, str]] = []
    if kind == "otc_fund":
        val_parts.append("场内折溢价：不适用（场外基金无二级市场实时成交价，仅跟踪官方净值与申赎费率对比）")
        if post_fund_info and post_fund_info.get("hist_nav_day") and _num(post_fund_info.get("hist_nav_val")):
            val_parts.append(
                f"官方净值参考（{post_fund_info['hist_nav_day']}）："
                f"{_fmt_num_exact(post_fund_info['hist_nav_val'])} {post_fund_info.get('currency', '')}"
            )
            if _https_ok(post_fund_info.get("hist_nav_url")):
                valuation_links.append({"label": f"{post_fund_info['hist_nav_day']} 官净原件", "url": str(post_fund_info["hist_nav_url"])})
    elif kind in _FUND_KINDS:
        if post_fund_info and _num(post_fund_info.get("close")) and _num(post_fund_info.get("nav")) and post_fund_info.get("same_day_nav"):
            prem = (post_fund_info["close"] / post_fund_info["nav"] - 1.0) * 100.0
            same_day_paired = True
            same_day_prem = prem
            val_parts.append(
                f"刊后同估值日配对（{post_fund_info['day']}）：双源收盘 {_fmt_num_exact(post_fund_info['close'])} "
                f"/ 官方净值 {_fmt_num_exact(post_fund_info['nav'])} {post_fund_info.get('currency', '')}，"
                f"同日折溢价 {prem:+.2f}%"
            )
            if _https_ok(post_fund_info.get("close_url")):
                valuation_links.append({"label": "收盘原件", "url": str(post_fund_info["close_url"])})
            if _https_ok(post_fund_info.get("nav_url")):
                valuation_links.append({"label": "同日官净原件", "url": str(post_fund_info["nav_url"])})
        elif post_fund_info and post_fund_info.get("hist_nav_day") and _num(post_fund_info.get("hist_nav_val")):
            close_seg = (
                f"双源收盘 {_fmt_num_exact(post_fund_info['close'])} {post_fund_info.get('currency', '')}；"
                if _num(post_fund_info.get("close"))
                else ""
            )
            val_parts.append(
                f"刊后观测（{post_fund_info.get('day', '')}）：{close_seg}场内基金缺同估值日官净配对，折溢价置空；"
                f"仅列 {post_fund_info['hist_nav_day']} 历史官净参照 {_fmt_num_exact(post_fund_info['hist_nav_val'])} "
                f"{post_fund_info.get('currency', '')}，严禁跨日拼算"
            )
            if _https_ok(post_fund_info.get("close_url")):
                valuation_links.append({"label": "收盘原件", "url": str(post_fund_info["close_url"])})
            if _https_ok(post_fund_info.get("hist_nav_url")):
                valuation_links.append({"label": f"{post_fund_info['hist_nav_day']} 官净原件", "url": str(post_fund_info["hist_nav_url"])})
        elif has_dual_source_close:
            val_parts.append(
                f"刊后观测（{post_fund_info.get('day', '')}）：双源收盘 {_fmt_num_exact(post_fund_info['close'])} "
                f"{post_fund_info.get('currency', '')}；场内基金缺同估值日官净配对，折溢价置空，严禁与历史净值跨日拼算"
            )
            if _https_ok(post_fund_info.get("close_url")):
                valuation_links.append({"label": "收盘原件", "url": str(post_fund_info["close_url"])})
        else:
            val_parts.append("刊后折溢价：场内基金缺同估值日官净配对，折溢价置空，严禁与历史净值跨日拼算")

    val_parts.append(f"估值方法：{method.get('valuation', '')}")
    val_parts.append("假设与失效条件：依赖截点前同口径可核报价与财务/合同基准；若跨日混算、除权分红未同步或底层停牌则失效")
    valuation_text = "；".join(p for p in val_parts if p) + "。"

    # 3. 条件式观点（按标的实测状态分化，明确站内观察分类与交易成本/申赎条件）
    triggers: list[str] = []
    risks: list[str] = ["行情/净值时滞或接口超时导致参数偏移", "流动性冲击或跨市场汇率波动放大"]
    if gold_locked is True:
        triggers.append("仅当黄金风控门控重新满足开仓门槛时才评估恢复试仓；红灯期间新仓维持 0%")
        risks.insert(0, "实际利率（DFII10）维持高位压制无息黄金机会成本")
    elif kind == "otc_fund":
        triggers.append(
            f"场内折溢价不适用，聚焦最新官方净值、申购赎回费率及持有期流动性条件（目标：{method.get('target', '净值与费用')}）"
        )
        if "债" in name or "短融" in name or "国债" in name:
            triggers.append("测算债基税后净收益时须计入 2025-08-08 国债/地方债/金融债增值税新老划断边界")
    elif kind in _FUND_KINDS:
        if same_day_paired and same_day_prem is not None:
            if same_day_prem < -0.5:
                triggers.append(
                    f"站内观察分类：同日折价（{same_day_prem:+.2f}%，偏离超过 -0.5% 观察带）；继续观察折价收敛及二级交易成本、流动性与一级申赎折算条件，不盲目外推套利"
                )
            elif abs(same_day_prem) <= 0.5:
                triggers.append(
                    f"站内观察分类：同日折溢价窄幅波动（{same_day_prem:+.2f}%，±0.5% 观察带内）；维持中性观察，结合买卖滑点、交易成本与跟踪误差判断"
                )
            else:
                triggers.append(
                    f"站内观察分类：同日溢价偏高（{same_day_prem:+.2f}%，超过 +0.5% 观察带）；结合交易成本与一级申赎条件，优先等待溢价回落或改用场外合规申赎渠道"
                )
        else:
            triggers.append(
                f"当日真实折溢价未知（场内基金缺同估值日官净配对），需待取得同估值日官净原件后再复算（目标：{method.get('target', '净值与价差')}）"
            )
        if "债" in name or "短融" in name or "国债" in name:
            triggers.append("测算债基/债券 ETF 税后净收益时须计入 2025-08-08 国债/地方债/金融债增值税新老划断边界")
    elif kind in _EQUITY_KINDS:
        if val_out.get("value") is not None:
            val_method = method.get("valuation") or "同口径估值模型"
            triggers.append(
                f"绑定冻结模型读数 {val_out['value']}（口径：{val_method}，截点 {cutoff_iso}），待盈利预期修正或估值向行业中枢收敛（检验目标：{method.get('target', '相对行业收益')}）"
            )
        else:
            triggers.append(
                f"尚无独立模型定量估值支撑，待补齐同口径财务与行情原件后再评估（分析框架：{method.get('target', '相对行业收益')}）"
            )
    elif kind in _MACRO_KINDS:
        triggers.append("按央行政策信号、实际利差及流动性水位阈值触发久期或汇率敞口微调")
    else:
        triggers.append("核验当期有效合同、税费新老划断及退出限制与家庭现金流匹配后方可配置")

    conditional_text = (
        f"触发条件：{'；'.join(triggers)}；"
        f"主要风险：{'；'.join(risks)}；"
        f"纪律约束：仅作条件式情景观察，不作确定性买卖建议，预测状态「{fc_out.get('status') or '目标待登记'}」。"
    )

    # 4. 证据与缺证
    verified_srcs, query_routes, secondary_refs, unverified_routes = _classify_sources(sources)
    if same_day_paired:
        verified_srcs.append(f"刊后同日收盘与官净配对（{post_fund_info['day']}）")
    elif has_dual_source_close:
        verified_srcs.append(f"刊后双源收盘原件（{post_fund_info['day']}）")

    pending_codes = list((proof.get("remaining_checks") or []))
    if same_day_paired:
        pending_codes = [
            c for c in pending_codes
            if c not in {
                "fund_price_nav_does_not_have_a_verified_same_day_pair",
                "fund_close_delivered_by_fewer_than_two_independent_sources",
            }
        ]
    elif has_dual_source_close:
        pending_codes = [
            c for c in pending_codes
            if c != "fund_close_delivered_by_fewer_than_two_independent_sources"
        ]
    gap_lines: list[str] = []
    for gcode in pending_codes:
        if gcode in GAP_DESCRIPTIONS:
            miss, ref = GAP_DESCRIPTIONS[gcode]
            gap_lines.append(f"{miss}（历史参照：{ref}）")
        else:
            gap_lines.append(str(gcode))

    ev_parts = [
        f"已核直接凭证 {len(verified_srcs)} 项"
        + (f"（{'；'.join(verified_srcs[:3])}）" if verified_srcs else "（当前零可用直接原件）"),
        f"查询/线索入口 {len(query_routes)} 项",
        f"事件 {len(events)} 条",
    ]
    if secondary_refs:
        ev_parts.append(f"二手/合同参考 {len(secondary_refs)} 项")
    if unverified_routes:
        ev_parts.append(f"无回执/待核入口 {len(unverified_routes)} 项（{'；'.join(unverified_routes[:2])}）")
    if gap_lines:
        evidence_text = "；".join(ev_parts) + f"；缺证与历史参照：{'；'.join(gap_lines)}。"
    elif verified_srcs:
        evidence_text = "；".join(ev_parts) + "；当前截点已核凭证覆盖完整。"
    else:
        evidence_text = "；".join(ev_parts) + "；当前无可用逐标的原件，仅作方法论参照。"

    card_out: dict[str, Any] = {
        "asset_id": asset_id,
        "code": code,
        "name": name,
        "kind": kind,
        "market": market,
        "watch_only": watch_only,
        "edition_id": edition_lbl,
        "as_of": cutoff_iso,
        "same_day_paired": same_day_paired,
        "has_dual_source_close": has_dual_source_close,
        "verified_source_count": len(verified_srcs),
        "valuation_links": valuation_links,
        "sections": {
            "evaluation": evaluation_text,
            "valuation": valuation_text,
            "conditional_view": conditional_text,
            "evidence_and_gaps": evidence_text,
        },
        "gap_codes": pending_codes,
        "has_explicit_gap": bool(gap_lines) or len(verified_srcs) == 0,
    }

    # Optional institutional diagnostics pass-through (gracefully omitted when absent)
    for field_key in ("intrinsic_diagnostics", "forensic_screen", "freshness", "valuation_diff"):
        val_candidate = (
            asset.get(field_key)
            or outputs.get(field_key)
            or (val_out.get(field_key) if isinstance(val_out, Mapping) else None)
            or (eval_out.get(field_key) if isinstance(eval_out, Mapping) else None)
        )
        if val_candidate is not None:
            card_out[field_key] = val_candidate
    code_computed = (
        asset.get("code_computed")
        if "code_computed" in asset
        else asset.get("code-computed")
        if "code-computed" in asset
        else outputs.get("code_computed")
        if "code_computed" in outputs
        else outputs.get("code-computed")
        if "code-computed" in outputs
        else (val_out.get("code_computed") if isinstance(val_out, Mapping) else None)
    )
    if code_computed:
        card_out["code_computed"] = True
    return card_out


def _fmt_signed_pct_opt(val: Any, digits: int = 2) -> str | None:
    if not _num(val):
        return None
    f = float(val)
    return f"{f:+.{digits}f}%"


def _render_intrinsic_diagnostics_html(diag: Any) -> str:
    if not isinstance(diag, Mapping) or not diag:
        return ""
    parts: list[str] = []
    # Reverse DCF implied growth
    rdcf = diag.get("reverse_dcf") if isinstance(diag.get("reverse_dcf"), Mapping) else {}
    imp_g = (
        diag.get("reverse_dcf_implied_growth_pct")
        if _num(diag.get("reverse_dcf_implied_growth_pct"))
        else (
            diag.get("implied_growth_pct")
            if _num(diag.get("implied_growth_pct"))
            else rdcf.get("implied_growth_pct")
        )
    )
    if _num(imp_g):
        parts.append(f'<span class="status-chip chip-neutral">Reverse DCF 隐含增速 {float(imp_g):+.2f}%</span>')
    # Bank RIM
    rim = diag.get("rim") if isinstance(diag.get("rim"), Mapping) else {}
    rim_pb = diag.get("rim_fair_pb") if _num(diag.get("rim_fair_pb")) else rim.get("fair_pb")
    rim_up = diag.get("rim_upside_pct") if _num(diag.get("rim_upside_pct")) else rim.get("upside_pct")
    if _num(rim_pb) or _num(rim_up):
        seg = []
        if _num(rim_pb):
            seg.append(f"公允 PB {float(rim_pb):.2f}x")
        if _num(rim_up):
            seg.append(f"空间 {float(rim_up):+.1f}%")
        parts.append(f'<span class="status-chip chip-neutral">银行 RIM {" · ".join(seg)}</span>')
    # EPV
    epv = diag.get("epv") if isinstance(diag.get("epv"), Mapping) else {}
    epv_px = diag.get("epv_per_share") if _num(diag.get("epv_per_share")) else epv.get("per_share")
    epv_up = diag.get("epv_upside_pct") if _num(diag.get("epv_upside_pct")) else epv.get("upside_pct")
    if _num(epv_px) or _num(epv_up):
        seg = []
        if _num(epv_px):
            seg.append(f"每股 {_fmt_num_exact(float(epv_px))}")
        if _num(epv_up):
            seg.append(f"偏离 {float(epv_up):+.1f}%")
        parts.append(f'<span class="status-chip chip-neutral">EPV 盈利价值 {" · ".join(seg)}</span>')
    method_zh = str(diag.get("method_zh") or "").strip()
    summary_zh = str(diag.get("summary_zh") or "").strip()
    tail = "；".join(t for t in (method_zh, summary_zh) if t)
    if not parts and not tail:
        return ""
    body = " ".join(parts) + (f' <span class="sec-sub">{escape(tail)}</span>' if tail else "")
    return f'<div class="brief-dossier-row" data-dossier-ext="intrinsic_diagnostics"><dt>内在价值诊断</dt><dd>{body}</dd></div>'


def _render_forensic_screen_html(fs: Any) -> str:
    if not isinstance(fs, Mapping) or not fs:
        return ""
    chips: list[str] = []
    f_val = fs.get("f_score") if _num(fs.get("f_score")) else fs.get("piotroski_f")
    if _num(f_val):
        fv = int(round(float(f_val)))
        cls = "chip-ok" if fv >= 7 else ("chip-danger" if fv <= 3 else "chip-warn")
        chips.append(f'<span class="status-chip {cls}">F-Score {fv}/9</span>')
    m_val = fs.get("m_score") if _num(fs.get("m_score")) else fs.get("beneish_m")
    if _num(m_val):
        mv = float(m_val)
        cls = "chip-danger" if mv > -1.78 else "chip-ok"
        chips.append(f'<span class="status-chip {cls}">M-Score {mv:.2f}</span>')
    z_val = fs.get("z_score") if _num(fs.get("z_score")) else fs.get("altman_z")
    if _num(z_val):
        zv = float(z_val)
        cls = "chip-ok" if zv >= 2.99 else ("chip-danger" if zv < 1.81 else "chip-warn")
        chips.append(f'<span class="status-chip {cls}">Z-Score {zv:.2f}</span>')
    summary_zh = str(fs.get("summary_zh") or fs.get("status_zh") or fs.get("flag_zh") or "").strip()
    if not chips and not summary_zh:
        return ""
    body = " ".join(chips) + (f' <span class="sec-sub">{escape(summary_zh)}</span>' if summary_zh else "")
    return f'<div class="brief-dossier-row" data-dossier-ext="forensic_screen"><dt>财务体检</dt><dd>{body}</dd></div>'


def _render_freshness_html(fresh: Any) -> str:
    if not isinstance(fresh, Mapping) or not fresh:
        return ""
    period = str(fresh.get("report_period") or fresh.get("period_end") or "").strip()
    filing = str(fresh.get("filing_date") or "").strip()
    age_days = fresh.get("age_days") if _num(fresh.get("age_days")) else None
    tier_zh = str(fresh.get("tier_zh") or fresh.get("status_zh") or fresh.get("label_zh") or "").strip()
    if not any((period, filing, age_days is not None, tier_zh)):
        return ""
    if age_days is not None:
        days_int = int(round(float(age_days)))
        cls = "chip-ok" if days_int <= 90 else ("chip-warn" if days_int <= 180 else "chip-danger")
        badge_txt = tier_zh or ("较新" if days_int <= 90 else ("次新" if days_int <= 180 else "滞后"))
        meta_parts = [p for p in (f"报告期 {period}" if period else "", f"披露 {filing}" if filing else "", f"距今 {days_int} 天") if p]
    else:
        cls = "chip-neutral"
        badge_txt = tier_zh or "财报时效"
        meta_parts = [p for p in (f"报告期 {period}" if period else "", f"披露 {filing}" if filing else "") if p]
    meta_html = f' <span class="sec-sub">{" · ".join(escape(p) for p in meta_parts)}</span>' if meta_parts else ""
    return (
        '<div class="brief-dossier-row" data-dossier-ext="freshness">'
        f'<dt>财报新鲜度</dt><dd><span class="status-chip {cls}">{escape(badge_txt)}</span>{meta_html}</dd></div>'
    )


def _render_valuation_diff_html(vdiff: Any) -> str:
    if not isinstance(vdiff, Mapping) or not vdiff:
        return ""
    delta = vdiff.get("delta_pct") if _num(vdiff.get("delta_pct")) else vdiff.get("change_pct")
    price_c = vdiff.get("price_contrib_pct") if _num(vdiff.get("price_contrib_pct")) else None
    earn_c = vdiff.get("earnings_contrib_pct") if _num(vdiff.get("earnings_contrib_pct")) else None
    fx_c = vdiff.get("fx_contrib_pct") if _num(vdiff.get("fx_contrib_pct")) else None
    reason_zh = str(vdiff.get("reason_zh") or vdiff.get("summary_zh") or "").strip()
    if delta is None and price_c is None and earn_c is None and fx_c is None and not reason_zh:
        return ""
    parts: list[str] = []
    if delta is not None:
        dval = float(delta)
        vcls = "val-pos" if dval > 0 else ("val-neg" if dval < 0 else "")
        parts.append(f'<strong class="{vcls}">{dval:+.2f}%</strong>')
    contribs: list[str] = []
    if price_c is not None:
        contribs.append(f"价格 {float(price_c):+.2f}%")
    if earn_c is not None:
        contribs.append(f"盈利 {float(earn_c):+.2f}%")
    if fx_c is not None:
        contribs.append(f"汇率 {float(fx_c):+.2f}%")
    if contribs:
        parts.append(f'<span class="sec-sub">（{" · ".join(contribs)}）</span>')
    if reason_zh:
        parts.append(f'<span class="sec-sub">{escape(reason_zh)}</span>')
    return (
        '<div class="brief-dossier-row" data-dossier-ext="valuation_diff">'
        f'<dt>较上日变动</dt><dd>{" ".join(parts)}</dd></div>'
    )


def render_dossier_card_html(card: Mapping[str, Any]) -> str:
    """Render four-section dossier card grid with optional institutional diagnostics & code-computed badge."""
    sec = card.get("sections") or {}
    val_links = card.get("valuation_links") or ()
    links_html = (
        " " + " · ".join(
            f'<a href="{escape(str(lnk["url"]), quote=True)}">{escape(str(lnk["label"]))}</a>'
            for lnk in val_links if lnk.get("url")
        )
        if val_links
        else ""
    )
    diag = card.get("intrinsic_diagnostics")
    is_code_computed = bool(
        card.get("code_computed")
        or card.get("code-computed")
        or (isinstance(diag, Mapping) and (diag.get("code_computed") or diag.get("code-computed")))
    )
    cc_badge = (
        '<span class="status-chip chip-ok" data-code-computed="1" style="margin-right:6px;">程序复算</span>'
        if is_code_computed
        else ""
    )
    rows = (
        ("评估", escape(str(sec.get("evaluation", "")))),
        ("估值", cc_badge + escape(str(sec.get("valuation", ""))) + links_html),
        ("条件式观点", escape(str(sec.get("conditional_view", "")))),
        ("证据与缺证", escape(str(sec.get("evidence_and_gaps", "")))),
    )
    items = "".join(
        f'<div class="brief-dossier-row"><dt>{escape(lbl)}</dt><dd>{val_html}</dd></div>'
        for lbl, val_html in rows
    )
    ext_html = "".join((
        _render_intrinsic_diagnostics_html(diag),
        _render_forensic_screen_html(card.get("forensic_screen")),
        _render_freshness_html(card.get("freshness")),
        _render_valuation_diff_html(card.get("valuation_diff")),
    ))
    return f'<dl class="brief-dossier-grid" data-dossier-id="{escape(str(card.get("asset_id", "")), quote=True)}">{items}{ext_html}</dl>'

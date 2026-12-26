"""Deterministic Novice Guardrail Card ('⛔ 什么情况下今天绝对不要动手').

100% pure Python stdlib, driven strictly by live SSOT (`gold/data_snapshot.json`,
`equity/state/market_state.json`, and verified `gold_dual_track_authorization`).
Zero hardcoded live quotes, zero raw English/internal leaks, compliant with
PBOC Doc 42 (`银发〔2026〕42号`) and Gold Dual-Track red-light mutex rules.
"""

from __future__ import annotations

import html as html_mod
import math
from typing import Any

if __package__ and "." in __package__:
    from ..gir_core.compliance_firewall import LOW_FEE_GOLD_CODES
    from ..gir_core.gold_authorization import gold_dual_track_authorization
else:
    from gir_core.compliance_firewall import LOW_FEE_GOLD_CODES
    from gir_core.gold_authorization import gold_dual_track_authorization


def _esc(val: Any) -> str:
    return html_mod.escape(str(val or ""), quote=True)


def _num(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _resolve_gold_auth(
    gold_snapshot: dict[str, Any] | None,
    eq_state: dict[str, Any] | None,
    gold_auth: dict[str, Any] | None,
) -> dict[str, Any]:
    if isinstance(gold_auth, dict) and gold_auth:
        return gold_auth
    gs = gold_snapshot if isinstance(gold_snapshot, dict) else {}
    eq = eq_state if isinstance(eq_state, dict) else {}
    edition = str(eq.get("edition_id") or gs.get("edition_id") or "").strip() or None
    cutoff = str(eq.get("as_of_cst") or gs.get("as_of_cst") or "").strip() or None
    if edition and cutoff:
        return gold_dual_track_authorization(gs, edition=edition, cutoff=cutoff)
    return gold_dual_track_authorization(gs, allow_unbounded_diagnostic=False)


def _extract_vix_prev_close(
    gold_snapshot: dict[str, Any],
    brake: dict[str, Any],
    vix_val: float | None,
) -> float | None:
    prev = _num(brake.get("vix_prev_close"))
    if prev is None:
        prev = _num(gold_snapshot.get("vix_prev_close"))
    if prev is not None:
        return prev
    series = gold_snapshot.get("vix_10d_session_closes")
    if isinstance(series, list):
        valid: list[tuple[str, float]] = []
        for row in series:
            if not isinstance(row, dict):
                continue
            c = _num(row.get("close"))
            if c is None:
                continue
            valid.append((str(row.get("date") or ""), c))
        valid.sort(key=lambda item: item[0])
        if len(valid) >= 2:
            if vix_val is None or abs(valid[-1][1] - vix_val) <= 1e-6:
                return valid[-2][1]
            return valid[-1][1]
        if len(valid) == 1 and vix_val is not None and abs(valid[0][1] - vix_val) > 1e-6:
            return valid[0][1]
    return None


def _extract_macro_breakers(
    gold_snapshot: dict[str, Any] | None,
    eq_state: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    gs = gold_snapshot if isinstance(gold_snapshot, dict) else {}
    eq = eq_state if isinstance(eq_state, dict) else {}
    cml = eq.get("cross_market_linkages") if isinstance(eq.get("cross_market_linkages"), dict) else {}
    brake = cml.get("crisis_correlation_brake") if isinstance(cml.get("crisis_correlation_brake"), dict) else {}
    rfc = cml.get("rates_fx_chain") if isinstance(cml.get("rates_fx_chain"), dict) else {}

    vix_val = _num(brake.get("vix_close"))
    if vix_val is None:
        vix_val = _num(gs.get("vix_close"))
    vix_thr = _num(brake.get("vix_brake_threshold")) or 30.0
    vix_prev = _extract_vix_prev_close(gs, brake, vix_val)
    vix_2d_flag = brake.get("vix_2d_triggered") if isinstance(brake.get("vix_2d_triggered"), bool) else None
    vix_consec = _num(brake.get("vix_consecutive_days_above_30"))

    if vix_val is None:
        vix_triggered = False
        vix_warn = False
        vix_pending = True
        vix_reading = "待核"
    elif vix_val <= vix_thr:
        vix_triggered = False
        vix_warn = False
        vix_pending = False
        vix_reading = f"{vix_val:.2f}"
    else:
        confirmed_2d = (
            vix_2d_flag is True
            or (vix_consec is not None and vix_consec >= 2)
            or (vix_prev is not None and vix_prev > vix_thr)
        )
        denied_2d = (
            vix_2d_flag is False
            or (vix_consec is not None and vix_consec < 2)
            or (vix_prev is not None and vix_prev <= vix_thr)
        )
        if confirmed_2d:
            vix_triggered = True
            vix_warn = False
            vix_pending = False
            vix_reading = f"{vix_val:.2f}（连2日>{vix_thr:g}）"
        elif denied_2d:
            vix_triggered = False
            vix_warn = True
            vix_pending = False
            vix_reading = f"{vix_val:.2f}（单日>{vix_thr:g}，未连2日）"
        else:
            vix_triggered = False
            vix_warn = True
            vix_pending = True
            vix_reading = f"{vix_val:.2f}（单日>{vix_thr:g}，前日待核）"

    jpy_3d = _num(brake.get("usdjpy_3d_change_pct"))
    jpy_thr = _num(brake.get("usdjpy_3d_drop_brake_pct"))
    if jpy_thr is None:
        jpy_thr = -3.0

    us10y_val = _num(brake.get("us10y_pct"))
    if us10y_val is None:
        us10y_val = _num(rfc.get("us10y_pct"))
    us10y_thr = _num(brake.get("us10y_brake_pct")) or 5.25

    hkma_val = _num(brake.get("hkma_agg_bal_hkd_100m"))
    if hkma_val is None:
        hkma_val = _num(rfc.get("hkma_agg_bal_hkd_100m"))
    hkma_thr = _num(brake.get("hkma_agg_bal_brake_100m")) or 400.0

    return [
        {
            "key": "vix",
            "short_label": "VIX恐慌指数",
            "label": "美股恐慌指数连 2 日 > 30",
            "reading": vix_reading,
            "triggered": vix_triggered,
            "warn": vix_warn,
            "pending": vix_pending,
        },
        {
            "key": "usdjpy",
            "short_label": "美元/日元3日",
            "label": "美元/日元 3 交易日跌幅 > 3%",
            "reading": f"{jpy_3d:+.2f}%" if jpy_3d is not None else "三日变动待核",
            "triggered": bool(jpy_3d is not None and jpy_3d <= jpy_thr),
            "warn": False,
            "pending": jpy_3d is None,
        },
        {
            "key": "us10y",
            "short_label": "10Y美债",
            "label": "10 年期美债收益率 > 5.25%",
            "reading": f"{us10y_val:.2f}%" if us10y_val is not None else "待核",
            "triggered": bool(us10y_val is not None and us10y_val > us10y_thr),
            "warn": False,
            "pending": us10y_val is None,
        },
        {
            "key": "hkma",
            "short_label": "港银总结余",
            "label": "香港银行体系总结余 < 400 亿港元",
            "reading": f"{hkma_val:.2f} 亿港元" if hkma_val is not None else "待核",
            "triggered": bool(hkma_val is not None and hkma_val < hkma_thr),
            "warn": False,
            "pending": hkma_val is None,
        },
    ]


_HIGH_PREM_RISK_FLAGS: frozenset[str] = frozenset({
    "high_premium",
    "high_premium_warning",
    "verified_high_premium",
    "szse_lof_delisting_proposal_2027",
    "lof_delisting_risk",
})


def _count_high_premium_etfs(
    etf_data: dict[str, Any] | list[dict[str, Any]] | None,
    eq_state: dict[str, Any] | None,
) -> int:
    rows: list[Any] | None = None
    if isinstance(etf_data, dict) and isinstance(etf_data.get("etfs"), list):
        rows = etf_data["etfs"]
    elif isinstance(etf_data, list):
        rows = etf_data
    if rows is not None:
        count = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("premium_status") or "").strip().lower() == "high_risk":
                count += 1
                continue
            flags = row.get("risk_flags")
            if isinstance(flags, (list, tuple, set)) and any(str(f).strip() in _HIGH_PREM_RISK_FLAGS for f in flags):
                count += 1
                continue
            prem = _num(row.get("iopv_premium_pct"))
            if prem is not None and prem >= 2.0:
                count += 1
        return count
    if isinstance(eq_state, dict):
        explicit_cnt = eq_state.get("high_premium_etf_count")
        if isinstance(explicit_cnt, int) and not isinstance(explicit_cnt, bool) and explicit_cnt >= 0:
            return explicit_cnt
    return 0


def build_do_not_act_items(
    gold_snapshot: dict[str, Any] | None,
    eq_state: dict[str, Any] | None,
    *,
    gold_auth: dict[str, Any] | None = None,
    etf_data: dict[str, Any] | list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return deterministic, SSOT-driven 'Do Not Act Today' guardrail rules."""
    gs = gold_snapshot if isinstance(gold_snapshot, dict) else {}
    eq = eq_state if isinstance(eq_state, dict) else {}
    auth = _resolve_gold_auth(gs, eq, gold_auth)

    mode = str(auth.get("mode") or "full_red_halt").strip()
    hard_halted = bool(auth.get("hard_halted"))
    left_ok = bool(auth.get("left_authorized")) and not hard_halted
    right_ok = bool(auth.get("right_authorized")) and not hard_halted
    left_cap = _num(auth.get("left_cap_pct")) or 0.0
    left_codes_raw = auth.get("left_eligible_codes")
    left_codes = [
        str(c).strip()
        for c in (left_codes_raw if isinstance(left_codes_raw, (list, tuple)) else LOW_FEE_GOLD_CODES)
        if str(c).strip() in LOW_FEE_GOLD_CODES
    ] or list(LOW_FEE_GOLD_CODES)
    left_codes_str = "/".join(left_codes)

    t1_passed = gs.get("tier1_passed")
    t1_total = gs.get("tier1_total")
    gate_text = (
        f"右侧四关通过 {int(t1_passed)}/{int(t1_total)}"
        if isinstance(t1_passed, int) and isinstance(t1_total, int)
        else "右侧四关待核"
    )

    # 1. Gold dual-track red-light lock rule (dynamic title & verdict per auth state)
    if mode == "left_base_only" and left_ok and left_cap > 0 and not right_ok:
        gold_trigger = True
        gold_level = "stop"
        gold_badge = "⛔ 本期触发"
        gold_title = "黄金右侧红灯期：绝不追涨、不碰杠杆与金矿"
        gold_reading = f"{gate_text} · 右侧锁 0%，仅限 {left_codes_str} 左侧底仓上限 {left_cap:.2f}%"
        gold_rule = (
            f"空仓或轻仓者仅限 {left_codes_str} 左侧底仓上限（{left_cap:.2f}%）内分 3 批限价，"
            "右侧追涨、杠杆、联接基金、高费品种及全部金矿股与金矿基金新增均严格 0%。"
        )
    elif not right_ok:
        gold_trigger = True
        gold_level = "stop"
        gold_badge = "⛔ 全线暂停"
        gold_title = "黄金全线暂停期：严禁新增任何金类与金矿仓位"
        gold_reading = f"{gate_text} · 黄金全线暂停新增（新仓 0%）"
        gold_rule = (
            "当前处于黄金全线暂停新增状态，无论实物金、联接基金、杠杆产品还是金矿股与金矿基金均严禁新增仓位。"
        )
    else:
        gold_trigger = False
        gold_level = "guard"
        gold_badge = "🛡️ 纪律红线"
        gold_title = "黄金配置纪律线：绝不追高梭哈与加杠杆"
        gold_reading = f"{gate_text} · 严守家庭黄金总上限与分批纪律"
        gold_rule = "单次绝不梭哈、不加杠杆、不突破家庭资产配置上限。"

    # 2. Equity red-light defense markets from SSOT
    markets = eq.get("markets") if isinstance(eq.get("markets"), dict) else {}
    red_markets: list[str] = []
    for mk, lbl in (("a_share", "A股"), ("hk_stock", "港股"), ("us_stock", "美股")):
        m_obj = markets.get(mk) if isinstance(markets.get(mk), dict) else {}
        lamp = str(m_obj.get("lamp") or "").strip().lower()
        if mk in ("a_share", "us_stock"):
            cap = _num(m_obj.get("equity_cap_pct"))
        else:
            cap = _num(m_obj.get("onshore_connect_cap_pct"))
            if cap is None:
                cap = _num(m_obj.get("onshore_equity_cap_pct"))
            if cap is None:
                cap = _num(m_obj.get("offshore_equity_cap_pct"))
        if lamp == "red":
            red_markets.append(f"{lbl}红灯防守" + (f"（上限≤{cap:.0f}%）" if cap is not None else ""))

    # 3. Macro circuit breakers from SSOT
    breakers = _extract_macro_breakers(gs, eq)
    triggered_breakers = [b for b in breakers if b["triggered"]]
    warn_breakers = [b for b in breakers if b.get("warn")]
    pending_breakers = [b for b in breakers if b["pending"]]
    breaker_summary = " · ".join(f"{b['short_label']} {b['reading']}" for b in breakers)
    if triggered_breakers:
        macro_trigger = True
        macro_level = "stop"
        macro_badge = f"⛔ {len(triggered_breakers)} 项触发"
    elif pending_breakers or warn_breakers or red_markets:
        macro_trigger = bool(red_markets)
        macro_level = "warn"
        macro_badge = "⚠️ 防守戒备"
    else:
        macro_trigger = False
        macro_level = "guard"
        macro_badge = "🛡️ 常态监控"
    macro_reading = breaker_summary
    if red_markets:
        macro_reading = f"{'、'.join(red_markets)} ｜ {breaker_summary}"
    macro_rule = (
        "恐慌指数连 2 日高于 30、美元兑日元 3 交易日跌幅超 3%、10 年美债收益率高于 5.25% "
        "或香港银行体系总结余低于 400 亿港元，任一熔断触发当日暂停新增权益仓位。"
    )

    # 4. PBOC Doc 42 0% crypto ban (permanent invariant)
    crypto_item = {
        "id": "pboc_doc42_crypto_ban",
        "level": "stop",
        "badge": "⛔ 永久禁令",
        "title": "任何虚拟货币、稳定币及涉币股票与基金",
        "trigger_now": True,
        "reading": "依据央行等部门《银发〔2026〕42号》 · 配置严格 0%",
        "rule": (
            "境内严禁开展或参与虚拟货币及涉币业务。站内比特币行情仅作全球流动性只读温度计，"
            "严禁交易或导流至任何加密现货、境外现货加密基金及涉币个股。"
        ),
    }

    # 5. >= 2% IOPV premium prohibition & LOF delisting guard (live count driven)
    high_prem_count = _count_high_premium_etfs(etf_data, eq)
    iopv_trigger = high_prem_count > 0
    iopv_item = {
        "id": "iopv_premium_prohibition",
        "level": "warn" if iopv_trigger else "guard",
        "badge": f"⛔ {high_prem_count} 只高溢价" if iopv_trigger else "🛡️ 溢价防线",
        "title": "场内基金溢价率 ≥ 2% 或拟退市 LOF 绝不追高",
        "trigger_now": iopv_trigger,
        "reading": (
            f"本期检出 {high_prem_count} 只高溢价/拟退市风险基金 · 严查参考净值（IOPV）与停复牌公告"
            if iopv_trigger
            else "跨境 QDII / 商品基金严查参考净值（IOPV）与停复牌公告"
        ),
        "rule": (
            "下单前先核对盘口实时参考净值：场内价格高于同估值日净值达到或超过 2% 一律禁止追买；"
            "暂停申购且面临 2027 年末拟议退市安排的高溢价 LOF（如 164824、161226）严禁场内接盘。"
        ),
    }

    # 6. Liquidity trap guard
    liq_item = {
        "id": "liquidity_trap_guard",
        "level": "guard",
        "badge": "🛡️ 流动性防线",
        "title": "成交稀疏、盘口断层的薄量品种绝不用市价单",
        "trigger_now": False,
        "reading": "低换手 ETF / 公募 REITs / 小盘股严防冲击滑点",
        "rule": (
            "日成交额偏低或买卖一档价差过宽时，绝不使用市价单或扫盘挂单；"
            "仅在盘口深度充足时分笔限价，若买不到宁可放弃也不追价。"
        ),
    }

    # 7. Incomplete emergency fund guard
    emergency_item = {
        "id": "emergency_fund_incomplete",
        "level": "guard",
        "badge": "🛡️ 家庭底线",
        "title": "应急备用金未满 6 个月，或 1 年内必用钱绝不入场",
        "trigger_now": False,
        "reading": "先备足活钱与刚性支出，再谈中长期波动资产",
        "rule": (
            "尚未备齐至少 6 个月家庭刚性开支的活钱池，或未来 1 年内要用于房贷、学费、医疗及大额消费的资金，"
            "今天绝对不要投入股票、可转债或大宗商品等波动资产。"
        ),
    }

    return [
        {
            "id": "gold_dual_track_lock",
            "level": gold_level,
            "badge": gold_badge,
            "title": gold_title,
            "trigger_now": gold_trigger,
            "reading": gold_reading,
            "rule": gold_rule,
        },
        crypto_item,
        {
            "id": "macro_circuit_breakers",
            "level": macro_level,
            "badge": macro_badge,
            "title": "四大宏观熔断或红灯防守期：绝不逆势加仓",
            "trigger_now": macro_trigger,
            "reading": macro_reading,
            "rule": macro_rule,
        },
        iopv_item,
        liq_item,
        emergency_item,
    ]


def render_do_not_act_card(
    gold_snapshot: dict[str, Any] | None,
    eq_state: dict[str, Any] | None,
    *,
    gold_auth: dict[str, Any] | None = None,
    etf_data: dict[str, Any] | list[dict[str, Any]] | None = None,
    compact: bool = False,
    base_prefix: str = "",
    market_slug: str = "",
) -> str:
    """Render accessible pure-Chinese '#sec-do-not-act' guardrail card HTML."""
    items = build_do_not_act_items(gold_snapshot, eq_state, gold_auth=gold_auth, etf_data=etf_data)
    active_count = sum(1 for it in items if it.get("trigger_now"))
    gs = gold_snapshot if isinstance(gold_snapshot, dict) else {}
    eq = eq_state if isinstance(eq_state, dict) else {}
    as_of = str(eq.get("as_of_cst") or gs.get("as_of_bjt") or gs.get("as_of_short") or "").strip()
    as_of_short = as_of[:16].replace("T", " ") if as_of else "本期快照"

    visible_items = items[:4] if compact else items
    cards_html: list[str] = []
    for it in visible_items:
        level = str(it.get("level") or "guard")
        item_cls = "dna-item dna-item-guard"
        accent_border = (
            "border-left:3px solid var(--st-red,#b91c1c);"
            if level == "stop"
            else ("border-left:3px solid var(--st-amber,#d97706);" if level == "warn" else "border-left:3px solid var(--border-strong,#cbd5e1);")
        )
        badge_cls = (
            "dna-badge dna-badge-stop"
            if level == "stop"
            else ("dna-badge dna-badge-warn" if level == "warn" else "dna-badge dna-badge-rule")
        )
        cards_html.append(
            f'<article class="{item_cls}" data-dna-id="{_esc(it["id"])}" data-dna-level="{_esc(level)}" style="{accent_border}">'
            '<div class="dna-item-head">'
            f'<span class="{badge_cls}">{_esc(it["badge"])}</span>'
            f'<h3 class="dna-item-title">{_esc(it["title"])}</h3>'
            "</div>"
            f'<div class="dna-reading">{_esc(it["reading"])}</div>'
            f'<p class="dna-rule">{_esc(it["rule"])}</p>'
            "</article>"
        )

    compact_cls = " dna-compact" if compact else ""
    market_note = ""
    if market_slug == "gold":
        market_note = " · 黄金双轨红灯约束实时联动"
    elif market_slug in ("a-share", "hk-stock", "us-stock"):
        market_note = " · 权益仓位上限与宏观熔断实时联动"

    full_link = (
        f'<a class="btn btn-sm" href="{_esc(base_prefix)}index.html#sec-do-not-act">查看全部 6 条不动手护栏 →</a>'
        if compact
        else f'<a class="btn btn-sm" href="{_esc(base_prefix)}guide.html">新手防坑指南 →</a>'
    )

    discipline_tip = (
        '<p class="sec-sub" style="margin:4px 0 0;">'
        '<strong>高现金纪律 · 少折腾：</strong>信号未共振或红线生效时，宁可保留高现金观望，不逆势补仓、不追高溢价、不频繁换手。'
        "</p>"
    )

    if compact:
        body_html = f'<div class="dna-grid">{"".join(cards_html)}</div>'
    else:
        body_html = (
            '<details class="dt-details" style="margin-top:8px;">'
            f'<summary class="dt-details-summary">展开查看全部 {len(visible_items)} 条不动手护栏明细'
            f'（当前 {active_count} 条红线生效 · 含黄金双轨、宏观熔断与银发〔2026〕42号禁令） ▾</summary>'
            f'<div class="dt-details-body"><div class="dna-grid">{"".join(cards_html)}</div></div>'
            "</details>"
        )

    card_style = (
        "background:var(--surface,#ffffff);border:1px solid var(--border,#e2e8f0);"
        "border-left:3px solid var(--st-red,#b91c1c);"
    )
    return (
        f'<section class="dna-card{compact_cls}" id="sec-do-not-act" data-dna-accent="left-bar-3px" '
        f'style="{card_style}" aria-labelledby="dna-heading">'
        '<div class="dna-head">'
        '<div class="dna-head-copy">'
        '<h2 class="dna-title" id="dna-heading">⛔ 什么情况下今天绝对不要动手</h2>'
        f'<p class="dna-sub">依据本期实时快照（{_esc(as_of_short)}）自动生成 · 当前 <strong>{active_count}</strong> 条红线生效中{_esc(market_note)} · 先排除硬风险，再谈买什么</p>'
        f"{discipline_tip}"
        "</div>"
        f'<div class="dna-head-act">{full_link}</div>'
        "</div>"
        f"{body_html}"
        "</section>"
    )


__all__ = ["build_do_not_act_items", "render_do_not_act_card"]

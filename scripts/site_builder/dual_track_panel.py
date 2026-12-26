"""Site-builder HTML renderers for the Unified All-Asset Dual-Track (Left x Right) System.

Pure Python 3.12+ stdlib. Every CSS class emitted here MUST be declared in
`scripts/web_assets/app.css` (Gate S5 invariant), every `<table>` MUST live inside
`<div class="table-wrap">` (Gate S5 responsive invariant), and public HTML MUST
contain zero raw `Tier 0-3` / `P0-P2` / `NaN` / internal filenames (Gate S3).
"""
from __future__ import annotations

from html import escape as esc
import math
import re
from typing import Any
from urllib.parse import quote as url_quote

from gold.entry_rules import LOW_FEE_GOLD_CODES

_STRIP_TAG_RE = re.compile(r"[（(](?:红灯锁(?:[·・][^）)]{1,14})?|高危溢价！?)[）)]\s*$")
_BRACKET_EMOJI_TRIGGER_RE = re.compile(
    r"^\s*([^（()）]+?)\s*[（(]\s*([🔴🟢🟡🟠🧭🎯🔥🚀🛡️⏳⛔⚠️]+)\s*([^）)]+?)\s*[）)]\s*$"
)
_LEADING_BADGE_EMOJI_RE = re.compile(r"^[🔴🟢🟡🟠🧭🎯🔥🚀🛡️⏳⛔⚠️\s]+")


def _strip_leading_badge_emoji(text: Any) -> str:
    return _LEADING_BADGE_EMOJI_RE.sub("", str(text or "")).strip()


def _badge_tone_from_label(label: str) -> str:
    if any(k in label for k in ("强", "深坑", "高分")):
        return "left"
    if any(k in label for k in ("价值", "绿", "优")):
        return "ok"
    if any(k in label for k in ("趋势", "共振", "右侧")):
        return "right"
    if any(k in label for k in ("高危", "红灯", "回避", "锁", "停")):
        return "danger"
    if any(k in label for k in ("警惕", "警戒", "谨慎", "防守")):
        return "warn"
    return "neutral"


def _render_trigger_badge_or_text(trigs: list[str], *, fallback: str = "") -> str:
    """Convert raw bracket-emoji triggers like `日经225(🔴 左侧价值)` into clean semantic pills."""
    pills: list[str] = []
    plain: list[str] = []
    for raw in trigs:
        s = str(raw or "").strip()
        if not s:
            continue
        m = _BRACKET_EMOJI_TRIGGER_RE.match(s)
        if m:
            subj = m.group(1).strip()
            lbl = m.group(3).strip()
            tone = _badge_tone_from_label(lbl)
            pills.append(f'<span class="dt-pill {_tone_cls(tone)}">{esc(subj)} · {esc(lbl)}</span>')
        else:
            plain.append(esc(s))
    if pills:
        tail = f' <span class="sec-sub">{"；".join(plain)}</span>' if plain else ""
        return f'<div class="dt-pill-row" style="margin-top:4px;">{"".join(pills)}{tail}</div>'
    if plain:
        return f'<div class="sec-sub">{"；".join(plain)}</div>'
    return f'<div class="sec-sub">{esc(fallback)}</div>' if fallback else ""


def _clean_hl_name(raw: Any, max_len: int = 20) -> str:
    s = _STRIP_TAG_RE.sub("", str(raw or "").strip()).strip()
    if len(s) <= max_len:
        return s
    cut = s[: max_len - 1].rstrip("（([·・- ")
    if cut.count("（") > cut.count("）"):
        cut = cut.rsplit("（", 1)[0].rstrip()
    if cut.count("(") > cut.count(")"):
        cut = cut.rsplit("(", 1)[0].rstrip()
    return (cut or s[: max_len - 1]) + "…"


def _tone_cls(tone: str | None) -> str:
    t = str(tone or "neutral").strip().lower()
    if t in ("ok", "left", "right", "warn", "danger", "neutral"):
        return f"dt-pill-{t}"
    return "dt-pill-neutral"


def _left_tone(left_tier: str | None) -> str:
    t = str(left_tier or "")
    if t == "strong_dip":
        return "left"
    if t == "staged_value":
        return "ok"
    if t == "watch_wait":
        return "neutral"
    return "danger"


def _right_tone(right_tier: str | None) -> str:
    t = str(right_tier or "")
    if t == "right_go":
        return "right"
    if t == "right_probe":
        return "warn"
    return "neutral"


def _fmt_num(val: Any, suffix: str = "", signed: bool = False, digits: int = 1) -> str:
    if isinstance(val, bool) or val is None:
        return "待核"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return "待核"
    if not math.isfinite(f):
        return "待核"
    spec = f"+.{digits}f" if signed else f".{digits}f"
    return f"{format(f, spec)}{suffix}"


def _clean_reader_sym(sym_id: Any) -> str:
    """Strip internal prefixes (`cmd_`, `idx_`, `dce_`, `sh`/`hk`) for reader-facing code tags."""
    s = str(sym_id or "").strip()
    for pfx in ("cmd_", "idx_sh", "idx_sz", "idx_hk", "idx_bj", "idx_", "dce_"):
        if s.startswith(pfx):
            s = s[len(pfx):]
            break
    return s.upper() if s.isascii() and len(s) <= 8 else s


def _left_codes(gold: dict[str, Any]) -> tuple[str, ...]:
    allowed = gold.get("left_eligible_codes", LOW_FEE_GOLD_CODES)
    return tuple(code for code in LOW_FEE_GOLD_CODES if code in allowed)


_QDII_VEHICLES = "东证 513800 和德国 159561 是境内场内 ETF，交易前核对溢价和停牌公告。"
_QDII_LEFT = _QDII_VEHICLES + "基金直销和支付宝场外申购须另查基金份额代码、销售渠道和当日限额。"


def _limit(value: Any) -> str:
    """Keep the published cap exact, including zero and fractional percentages."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        return "待核"
    return f"{int(value) if value == int(value) else value}%"


def market_action_text(key: str, market: dict[str, Any]) -> str:
    """Use the same execution guidance on the market card and in the overview."""
    if key == "non_us_global":
        return _QDII_VEHICLES + "避开高溢价品种，留意印度 LOF 拟议退市风险。"
    if key == "gold" and market.get("mode") == "left_base_only":
        cap = _limit(market.get("left_budget_pct"))
        codes = _left_codes(market)
        if not codes or market.get("hard_halted") or cap in ("0%", "待核"):
            return "暂停新增黄金仓位，等待复核。"
        return (f"左侧 Track A 上限 {cap}，已有实物金仓位计入上限。"
                f"空仓或轻仓者仅在剩余额度内分三批限价，限低费实物金 ETF（{' / '.join(codes)}），518880 / 159934 仅作流动性对照。"
                "右侧追涨、杠杆与金矿股及金矿基金新仓均为 0%。")
    return str(market.get("action_zh") or "").strip()


def _ladder_text(key: str, market: dict[str, Any], step: int) -> tuple[str, str]:
    """A signal prompts review. It never grants a larger budget or lifts a lock."""
    left = _limit(market.get("left_budget_pct"))
    right = _limit(market.get("right_budget_pct"))
    if key == "gold":
        if market.get("hard_halted"):
            return f"第{step}档 · 暂停", "黄金暂停新增仓位，待风控复核。"
        if step == 1:
            return "第一档 · 左侧底仓", market_action_text(key, market)
        if step == 2:
            return "第二档 · 深度回撤复评", f"仅触发重评，左侧 Track A 上限仍为 {left}，不增加额度。"
        miners = "金矿股和金矿基金新仓仍为 0%" if market.get("miners_right_locked", True) else "另核金矿投资限制"
        return "第三档 · 右侧趋势复评", f"重新核对四关，本期右侧 Track B 上限 {right}，{miners}。"

    total = _limit(market.get("total_cap_pct"))
    if key == "hk_stock":
        connect = _limit(market.get("onshore_connect_cap_pct"))
        limits = f"本期账户上限为离岸 {total}、港股通 {connect}，两者不相加"
        account = "离岸"
    else:
        limits = f"本期权益上限 {total}"
        account = ""
    if step == 1:
        return "一档 · 左侧估值复评", f"核对现有持仓和{account}左侧预算（{left}）。{limits}。"
    if step == 2:
        return "二档 · 深度回撤复评", f"仅触发重评，不自动加仓。{limits}，{account}左侧预算仍为 {left}。"
    return "三档 · 右侧趋势复评", f"复核趋势和风控条件，{account}右侧预算仍为 {right}。{limits}。"


def _etf_view(code: str, item: dict[str, Any], gold: dict[str, Any]) -> dict[str, Any]:
    """Restrict the displayed Track A list without changing research signals."""
    item = {**item, "action_authorized": False}
    if item.get("hard_block") or item.get("gold_sub_type") == "miner":
        return item
    if item.get("gold_sub_type") != "physical":
        left = {"strong_dip": "回撤较深", "staged_value": "价值观察", "watch_wait": "等待观察"}.get(item.get("left_tier"), "风险较高")
        right = {"right_go": "趋势较强", "right_probe": "趋势转强"}.get(item.get("right_tier"), "动量偏弱")
        return {**item, "left_badge": left, "left_label": left, "right_badge": right,
                "combined_label": "仅供观察，未授权交易", "combined_tone": "neutral"}
    bare = code.split(".", 1)[0]
    cap = _limit(gold.get("left_budget_pct"))
    if (bare in _left_codes(gold) and gold.get("mode") in ("left_base_only", "dual_open")
            and not gold.get("hard_halted") and cap not in ("待核", "0%")
            and item.get("left_tier") in ("strong_dip", "staged_value")):
        label = f"本刊左侧实物底仓上限 {cap}"
        return {**item, "action_authorized": True, "left_badge": f"左侧底仓≤{cap}",
                "left_label": label, "combined_label": label}
    label = "仅作流动性对照" if bare in ("518880", "159934") else "仅观察，左侧不新增"
    return {**item, "left_tier": "watch_wait", "left_badge": label, "left_label": label,
            "left_triggers": [], "combined_label": label, "combined_tone": "neutral"}


def render_market_card_dual_track_strip(
    dt_data: dict[str, Any] | None,
    market_key: str,
) -> str:
    """Render compact Left-Side x Right-Side pill strip inside each 3x2 market card."""
    if not isinstance(dt_data, dict):
        return ""
    core = dt_data.get("core_markets") or {}
    item = core.get(market_key)
    if market_key == "rates":
        fi_list = [x for x in (dt_data.get("fixed_income_reits_cb") or []) if isinstance(x, dict)]
        item = fi_list[0] if fi_list else None
        if not isinstance(item, dict):
            return ""
        l_score = _fmt_num(item.get("left_score"), "分", digits=0)
        r_score = _fmt_num(item.get("right_score"), "分", digits=0)
        l_badge = str(item.get("left_badge") or "⏳ 左侧等待")
        r_badge = str(item.get("right_badge") or "🛡️ 右侧防守")
        c_label = str(item.get("combined_label") or "")
        l_cls = _tone_cls(_left_tone(item.get("left_tier")))
        r_cls = _tone_cls(_right_tone(item.get("right_tier")))
        c_cls = _tone_cls(item.get("combined_tone"))
        fi_short_names = {
            "fi_cn_bonds": "中债",
            "fi_us_treasury": "美债",
            "fi_convertible_bonds": "转债",
            "fi_c_reits": "REITs",
        }
        fi_pills: list[str] = []
        for x in fi_list:
            nm = fi_short_names.get(str(x.get("id") or ""), str(x.get("name") or "")[:4])
            lbl = _strip_leading_badge_emoji(x.get("left_badge", "")) or "观察"
            sc_txt = _fmt_num(x.get("left_score"), "分", digits=0)
            tone_c = _tone_cls(_left_tone(x.get("left_tier")))
            fi_pills.append(f'<span class="dt-pill {tone_c}">{esc(nm)} · {esc(lbl)} {esc(sc_txt)}</span>')
        return (
            '<div class="dt-card-strip" data-dual-track-card="1">'
            '<div class="dt-pill-row">'
            f'<span class="dt-pill {l_cls}">中债左侧 {esc(l_badge)} · {esc(l_score)}</span>'
            f'<span class="dt-pill {r_cls}">右侧 {esc(r_badge)} · {esc(r_score)}</span>'
            f'<span class="dt-pill {c_cls}">{esc(c_label)}</span>'
            "</div>"
            + (f'<div class="dt-pill-row" style="margin-top:5px;">{"".join(fi_pills)}</div>' if fi_pills else "")
            + "</div>"
        )
    if not isinstance(item, dict):
        return ""

    l_score = _fmt_num(item.get("left_score"), "分", digits=0)
    r_score = _fmt_num(item.get("right_score"), "分", digits=0)
    l_badge = str(item.get("left_badge") or "⏳ 左侧等待")
    r_badge = str(item.get("right_badge") or "🛡️ 右侧防守")
    c_label = str(item.get("combined_label") or "")
    trigs = [str(t) for t in (item.get("left_triggers") or ()) if str(t).strip()]
    anti = [str(t) for t in (item.get("anti_trap_flags") or ()) if str(t).strip()]
    note_html = ""
    if trigs and any(_BRACKET_EMOJI_TRIGGER_RE.match(t) for t in trigs[:3]):
        note_html = _render_trigger_badge_or_text(trigs[:3])
    elif trigs:
        note_html = f'<div class="dt-card-note">{esc(trigs[0])}</div>'
    elif anti:
        note_html = f'<div class="dt-card-note">{esc(anti[0])}</div>'
    else:
        act = market_action_text(market_key, item)
        note = act.split("。", 1)[0] + ("。" if "。" in act else "") if len(act) > 68 else act
        if note:
            note_html = f'<div class="dt-card-note">{esc(note)}</div>'

    l_cls = _tone_cls(_left_tone(item.get("left_tier")))
    r_cls = _tone_cls(_right_tone(item.get("right_tier")))
    c_cls = _tone_cls(item.get("combined_tone"))

    return (
        '<div class="dt-card-strip" data-dual-track-card="1">'
        '<div class="dt-pill-row">'
        f'<span class="dt-pill {l_cls}">左侧 {esc(l_badge)} · {esc(l_score)}</span>'
        f'<span class="dt-pill {r_cls}">右侧 {esc(r_badge)} · {esc(r_score)}</span>'
        f'<span class="dt-pill {c_cls}">{esc(c_label)}</span>'
        "</div>"
        + note_html
        + "</div>"
    )


def render_home_dual_track_radar(
    dt_data: dict[str, Any] | None,
    *,
    is_reader: bool = True,
) -> str:
    """Render the homepage Dual-Track (Left-Side Dip-Buying x Right-Side Trend) Radar section."""
    if not isinstance(dt_data, dict):
        return ""
    core = dt_data.get("core_markets") or {}
    fi_items = dt_data.get("fixed_income_reits_cb") or []
    hl = dt_data.get("highlights") or {}
    summary = dt_data.get("summary") or {}
    sectors = dt_data.get("sectors") or []
    # Preserve the boundary even when reading an earlier edition's frozen signals.
    commodities = [
        {**c, "left_badge": "观察", "right_badge": "观察",
         "left_tier": "watch_wait", "right_tier": "right_defend",
         "left_score": 0, "right_score": 0, "combined_tone": "neutral",
         "combined_label": "金价基准，仅观察", "vehicle_note": "本项不分配仓位。"}
        if c.get("id") in ("cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999") else c
        for c in (dt_data.get("commodities") or [])
    ]
    backtest = dt_data.get("pit_backtest") if isinstance(dt_data.get("pit_backtest"), dict) else None

    # 1. Core Markets + Fixed Income/CB/REITs Overview Rows
    overview_rows: list[str] = []
    for key in ("a_share", "hk_stock", "us_stock", "gold", "non_us_global"):
        m = core.get(key)
        if not isinstance(m, dict):
            continue
        l_cls = _tone_cls(_left_tone(m.get("left_tier")))
        r_cls = _tone_cls(_right_tone(m.get("right_tier")))
        c_cls = _tone_cls(m.get("combined_tone"))
        trigs = [str(x) for x in (m.get("left_triggers") or ())][:3]
        anti = [str(x) for x in (m.get("anti_trap_flags") or ())][:1]
        trig_html = _render_trigger_badge_or_text(trigs if trigs else anti, fallback="待深回撤或估值锚到位")
        lb_pct = m.get("left_budget_pct")
        rb_pct = m.get("right_budget_pct")
        budget_txt = f"左 {lb_pct}% / 右 {rb_pct}%" if (lb_pct is not None and rb_pct is not None) else ""
        overview_rows.append(
            "<tr>"
            f'<td><strong>{esc(m.get("name", key))}</strong>'
            + (f'<div class="sec-sub">{esc(budget_txt)}</div>' if budget_txt else "")
            + "</td>"
            f'<td><span class="dt-pill {l_cls}">{esc(m.get("left_badge", ""))} · {_fmt_num(m.get("left_score"), "分", digits=0)}</span>'
            f"{trig_html}</td>"
            f'<td><span class="dt-pill {r_cls}">{esc(m.get("right_badge", ""))} · {_fmt_num(m.get("right_score"), "分", digits=0)}</span></td>'
            f'<td><span class="dt-pill {c_cls}">{esc(m.get("combined_label", ""))}</span>'
            f'<div class="sec-sub">{esc(market_action_text(key, m))}</div></td>'
            "</tr>"
        )
    for fi in fi_items:
        if not isinstance(fi, dict):
            continue
        l_cls = _tone_cls(_left_tone(fi.get("left_tier")))
        r_cls = _tone_cls(_right_tone(fi.get("right_tier")))
        c_cls = _tone_cls(fi.get("combined_tone"))
        trig_txt = "；".join(str(x) for x in (fi.get("left_triggers") or ())[:2]) or "核对利率和利差变化"
        overview_rows.append(
            "<tr>"
            f'<td><strong>{esc(fi.get("name", ""))}</strong></td>'
            f'<td><span class="dt-pill {l_cls}">{esc(fi.get("left_badge", ""))} · {_fmt_num(fi.get("left_score"), "分", digits=0)}</span>'
            f'<div class="sec-sub">{esc(trig_txt)}</div></td>'
            f'<td><span class="dt-pill {r_cls}">{esc(fi.get("right_badge", ""))} · {_fmt_num(fi.get("right_score"), "分", digits=0)}</span></td>'
            f'<td><span class="dt-pill {c_cls}">{esc(fi.get("combined_label", ""))}</span>'
            f'<div class="sec-sub">{esc(fi.get("action_zh", ""))}</div></td>'
            "</tr>"
        )

    # 2. Top Clear Left-Side Dip Signals + Symmetric Right-Side / Dual-Resonance Highlights ("左右都要写")
    def stock_row(row):
        if __package__ and __package__.startswith("scripts."):
            from scripts.gir_core.stock_assessment import stock_observation
        else:
            from gir_core.stock_assessment import stock_observation
        return {**row, **stock_observation(row.get("left_tier"), row.get("right_tier"), bool(row.get("hard_block")))}

    stock_cards = []
    for raw in (hl.get("top_left_stocks") or ())[:6]:
        s = stock_row(raw)
        if s.get("hard_block"):
            continue
        dd = _fmt_num(s.get("dd_peak_pct", s.get("dd_250d_pct")), "%", signed=True)
        window = s.get("dd_window_bars")
        dd_basis = f"近{window}个交易日" if type(window) is int and window > 0 else "样本期"
        rsi = _fmt_num(s.get("rsi_14"), "", digits=0)
        pe = _fmt_num(s.get("pe_ttm"), "x", digits=1)
        trigs_s = " · ".join(str(x) for x in (s.get("left_triggers") or ())[:2])
        s_code = str(s.get("code") or "").strip()
        s_href = f"screener.html#q={url_quote(s_code)}" if s_code else "screener.html#preset=left-strong-dip"
        stock_cards.append(
            f'<a class="dt-hl-item" href="{s_href}">'
            f'<div class="dt-hl-top"><strong>{esc(_clean_hl_name(s.get("name", ""), 18))} <span class="code-tag">{esc(s_code)}</span></strong>'
            f'<span class="dt-pill {_tone_cls(_left_tone(s.get("left_tier")))}">{esc(s.get("left_badge", ""))} {_fmt_num(s.get("left_score"), "分", digits=0)}</span></div>'
            f'<div class="dt-hl-meta">{esc(dd_basis)}收盘高点回撤 {esc(dd)} · 14日强弱指标(RSI14) {esc(rsi)} · 市盈率 {esc(pe)} · {esc(s.get("combined_label", ""))}</div>'
            f'<div class="dt-hl-sub">{esc(trigs_s)}</div>'
            "</a>"
        )

    etf_cards = []
    for raw in (hl.get("top_left_etfs") or ()):
        e = _etf_view(str(raw.get("code") or ""), raw, core.get("gold") or {})
        if e.get("left_tier") not in ("strong_dip", "staged_value") or e.get("hard_block"):
            continue
        if len(etf_cards) >= 6:
            break
        trigs_e = " · ".join(str(x) for x in (list(e.get("anti_trap_flags") or ())[:2] + list(e.get("left_triggers") or ())[:2]))
        e_code = str(e.get("code") or "").strip()
        e_href = f"etfs.html#q={url_quote(e_code)}" if e_code else "etfs.html#preset=left-dip"
        etf_cards.append(
            f'<a class="dt-hl-item" href="{e_href}">'
            f'<div class="dt-hl-top"><strong>{esc(_clean_hl_name(e.get("name", ""), 20))} <span class="code-tag">{esc(e_code)}</span></strong>'
            f'<span class="dt-pill {_tone_cls(_left_tone(e.get("left_tier")))}">{esc(e.get("left_badge", ""))} {_fmt_num(e.get("left_score"), "分", digits=0)}</span></div>'
            f'<div class="dt-hl-meta">{esc(e.get("combined_label", ""))}</div>'
            f'<div class="dt-hl-sub">{esc(trigs_e)}</div>'
            "</a>"
        )

    right_stock_src = list(hl.get("top_resonance_stocks") or ())
    seen_r_codes = {str(x.get("code") or "") for x in right_stock_src}
    for s in (hl.get("top_right_stocks") or ()):
        if len(right_stock_src) >= 6:
            break
        if str(s.get("code") or "") not in seen_r_codes:
            right_stock_src.append(s)
            seen_r_codes.add(str(s.get("code") or ""))
    right_stock_cards = []
    for raw in right_stock_src[:6]:
        s = stock_row(raw)
        if s.get("hard_block"):
            continue
        s_code = str(s.get("code") or "").strip()
        s_href = f"screener.html#q={url_quote(s_code)}" if s_code else "screener.html#preset=right-trend"
        r_trigs = " · ".join(str(x) for x in (s.get("right_triggers") or ())[:2]) or "趋势依据待核"
        right_stock_cards.append(
            f'<a class="dt-hl-item" href="{s_href}">'
            f'<div class="dt-hl-top"><strong>{esc(_clean_hl_name(s.get("name", ""), 18))} <span class="code-tag">{esc(s_code)}</span></strong>'
            f'<span class="dt-pill {_tone_cls(_right_tone(s.get("right_tier")))}">{esc(s.get("right_badge", ""))} {_fmt_num(s.get("right_score"), "分", digits=0)}</span></div>'
            f'<div class="dt-hl-meta">左侧 {_fmt_num(s.get("left_score"), "分", digits=0)} · 右侧 {_fmt_num(s.get("right_score"), "分", digits=0)} · {esc(s.get("combined_label", ""))}</div>'
            f'<div class="dt-hl-sub">{esc(r_trigs)}</div>'
            "</a>"
        )

    right_etf_cards = []
    for raw in (hl.get("top_right_etfs") or ())[:6]:
        e = _etf_view(str(raw.get("code") or ""), raw, core.get("gold") or {})
        if e.get("hard_block"):
            continue
        e_code = str(e.get("code") or "").strip()
        e_href = f"etfs.html#q={url_quote(e_code)}" if e_code else "etfs.html#preset=right-trend"
        anti_e = (e.get("anti_trap_flags") or [])[:1]
        sub_e = f"⚠️ {anti_e[0]}" if anti_e else f"左侧 {_fmt_num(e.get('left_score'), '分', digits=0)} · 趋势动量占优（须防追高）"
        right_etf_cards.append(
            f'<a class="dt-hl-item" href="{e_href}">'
            f'<div class="dt-hl-top"><strong>{esc(_clean_hl_name(e.get("name", ""), 20))} <span class="code-tag">{esc(e_code)}</span></strong>'
            f'<span class="dt-pill {_tone_cls(_right_tone(e.get("right_tier")))}">{esc(e.get("right_badge", ""))} {_fmt_num(e.get("right_score"), "分", digits=0)}</span></div>'
            f'<div class="dt-hl-meta">{esc(e.get("combined_label", ""))}</div>'
            f'<div class="dt-hl-sub">{esc(sub_e)}</div>'
            "</a>"
        )

    trap_pills = "".join(
        f'<span class="dt-trap-chip">⛔ {esc(t.get("kind", ""))} {esc(_clean_hl_name(t.get("name", ""), 18))}({esc(t.get("code", ""))})：{esc(t.get("reason", ""))}</span>'
        for t in (hl.get("blocked_traps") or ())[:8]
    )

    # 3. Four-Market Symmetric Deep-Pit Ladder
    ladder_blocks = []
    for mk in ("a_share", "hk_stock", "us_stock", "gold"):
        m = core.get(mk)
        if not isinstance(m, dict) or not m.get("deep_pit_ladder"):
            continue
        rows = []
        for step, st in enumerate(m["deep_pit_ladder"], 1):
            stage, action = _ladder_text(mk, m, step)
            rows.append(
                f'<div class="dt-ladder-row{" dt-ladder-active" if st.get("active") else ""}">'
                f'<div class="dt-ladder-stage">{"已触发" if st.get("active") else "待触发"} · {esc(stage)}</div>'
                f'<div class="dt-ladder-trig"><strong>触发线：</strong>{esc(st.get("trigger", ""))}</div>'
                f'<div class="dt-ladder-act"><strong>本期限制：</strong>{esc(action)}</div>'
                "</div>"
            )
        ladder_blocks.append(
            f'<div class="dt-ladder-card"><div class="dt-ladder-head">{esc(m.get("name", mk))} · 左右阶梯复评</div>{"".join(rows)}</div>'
        )

    # 4. All 54 Sectors Table (inside collapsible details)
    sec_rows = "".join(
        "<tr>"
        f'<td class="nw">{esc(s.get("market_label", ""))}</td>'
        f'<td><strong>{esc(s.get("name", ""))}</strong></td>'
        f'<td><span class="dt-pill {_tone_cls(_left_tone(s.get("left_tier")))}">{esc(s.get("left_badge", ""))} {_fmt_num(s.get("left_score"), "分", digits=0)}</span></td>'
        f'<td><span class="dt-pill {_tone_cls(_right_tone(s.get("right_tier")))}">{esc(s.get("right_badge", ""))} {_fmt_num(s.get("right_score"), "分", digits=0)}</span></td>'
        f'<td><span class="dt-pill {_tone_cls(s.get("combined_tone"))}">{esc(s.get("combined_label", ""))}</span></td>'
        f'<td class="sec-sub">{esc("；".join(list(s.get("left_triggers") or ())[:2] + list(s.get("anti_trap_flags") or ())[:1]))}</td>'
        "</tr>"
        for s in sectors
    )

    # 5. All 18 Commodities Table (with 138w COT & domestic vehicle safety)
    comm_rows = "".join(
        "<tr>"
        f'<td class="nw">{esc(c.get("group", ""))}</td>'
        f'<td><strong>{esc(c.get("name", ""))}</strong> <span class="code-tag">{esc(_clean_reader_sym(c.get("id", "")))}</span></td>'
        f'<td><span class="dt-pill {_tone_cls(_left_tone(c.get("left_tier")))}">{esc(c.get("left_badge", ""))} {_fmt_num(c.get("left_score"), "分", digits=0)}</span></td>'
        f'<td><span class="dt-pill {_tone_cls(_right_tone(c.get("right_tier")))}">{esc(c.get("right_badge", ""))} {_fmt_num(c.get("right_score"), "分", digits=0)}</span></td>'
        f'<td class="nw">{_fmt_num(c.get("cot_percentile"), "%", digits=1)}</td>'
        f'<td><span class="dt-pill {_tone_cls(c.get("combined_tone"))}">{esc(c.get("combined_label", ""))}</span>'
        f'<div class="sec-sub">{esc(c.get("vehicle_note", ""))}'
        + (f' · ⚠️ {esc(c["vehicle_risk"])}' if c.get("vehicle_risk") else "")
        + "</div></td>"
        "</tr>"
        for c in commodities
    )

    # 6. PIT Backtest & +/-20% Perturbation Proof Table
    bt_html = ""
    if not is_reader and backtest and backtest.get("per_asset") and backtest.get("validation_scope") == "benchmark_prices_only":
        bt_rows = "".join(
            "<tr>"
            f'<td><strong>{esc(v.get("name", k))}</strong> <span class="code-tag">{esc(_clean_reader_sym(k))}</span></td>'
            f'<td class="nw">{esc(str(v.get("eval_days", 0)))} 天 / {_fmt_num(v.get("one_way_cost_bps"), "基点", digits=1)}</td>'
            f'<td class="nw">{_fmt_num(v["right_only"]["sharpe"], "", digits=3)} / {_fmt_num(v["right_only"]["mdd_pct"], "%", digits=1)}</td>'
            f'<td class="nw"><strong>{_fmt_num(v["dual_track"]["sharpe"], "", digits=3)}</strong> / {_fmt_num(v["dual_track"]["mdd_pct"], "%", digits=1)}</td>'
            f'<td class="nw">{esc(str(v.get("left_dip_days", 0)))} 次，20日到期 {esc(str(v.get("left_20d_matured", 0)))} 次（价格上涨比例 {_fmt_num(v.get("left_20d_win_rate_pct"), "%", digits=1)}）</td>'
            "</tr>"
            for k, v in (backtest.get("per_asset") or {}).items()
        )
        pert = backtest.get("perturbation_20pct") or {}
        changes = " / ".join(_fmt_num(v, "", signed=True, digits=3) for v in pert.get("uplift_grid", ()))
        excluded = "，".join(f"{esc(backtest['per_asset'][key]['name'])} {_fmt_num(val, '', signed=True, digits=3)}"
                             for key, val in backtest.get("leave_one_out_uplift", {}).items())
        bt_summary = (
            "仅模拟价格规则。收盘观察，下一交易日收盘再调整仓位，扣除假定单边成本。"
            "不包含完整估值、账户约束和实际成交。各资产夏普简单平均，不能代表组合或实时规则的业绩。"
            f'双轨均值 {_fmt_num(backtest.get("avg_dual_sharpe"), "", digits=3)}，'
            f'纯趋势 {_fmt_num(backtest.get("avg_right_only_sharpe"), "", digits=3)}。'
            f'同一标的在相同评价日期、参数倍数 0.8 / 1 / 1.2 下的平均夏普差为 {changes}。'
            f'默认参数下逐一剔除单项后的平均差为 {excluded}。'
        )
        bt_html = (
            '<details class="dt-details">'
            '<summary class="dt-details-summary">价格规则试验与参数敏感性</summary>'
            f'<div class="dt-details-body"><p class="sec-sub">{bt_summary}</p>'
            '<div class="table-wrap"><table class="data-table">'
            "<thead><tr><th>基准标的</th><th>评价天数 / 单边成本</th><th>纯右侧（夏普 / 最大回撤）</th><th>左右双轨（夏普 / 最大回撤）</th><th>回撤观察与20日结果</th></tr></thead>"
            f"<tbody>{bt_rows}</tbody></table></div></div></details>"
        )

    n_strong_stk = int((summary.get("stock_left_tiers") or {}).get("strong_dip", 0))
    n_val_stk = int((summary.get("stock_left_tiers") or {}).get("staged_value", 0))
    n_right_stk = int((summary.get("stock_right_tiers") or {}).get("right_go", 0)) + int((summary.get("stock_right_tiers") or {}).get("right_probe", 0))
    n_strong_sec = int((summary.get("sector_left_tiers") or {}).get("strong_dip", 0))
    etf_dict = {
        code: _etf_view(code, item, core.get("gold") or {})
        for code, item in (dt_data.get("etfs") or {}).items() if isinstance(item, dict)
    }
    n_left_etf_preset = sum(
        1
        for e in etf_dict.values()
        if isinstance(e, dict)
        and not e.get("hard_block")
        and e.get("asset_class") != "cash_mmf"
        and e.get("left_tier") in ("strong_dip", "staged_value")
    )
    n_right_etf_preset = sum(
        1
        for e in etf_dict.values()
        if isinstance(e, dict)
        and not e.get("hard_block")
        and e.get("asset_class") != "cash_mmf"
        and e.get("right_tier") in ("right_go", "right_probe")
    )
    n_strong_etf = sum(
        1
        for e in etf_dict.values()
        if isinstance(e, dict)
        and not e.get("hard_block")
        and e.get("asset_class") != "cash_mmf"
        and e.get("left_tier") == "strong_dip"
    )
    n_strong_cmd = sum(c.get("left_tier") == "strong_dip" and not c.get("hard_block") for c in commodities)

    return (
        '<section class="panel-card dt-radar-section" id="sec-dual-track-radar" data-dual-track-radar="1" aria-label="全资产左右双轨观察">'
        '<div class="sec-head" style="margin-top:0;">'
        '<div><h2>🎯 全资产左右双轨雷达（估值与趋势观察）</h2>'
        '<span class="sec-sub">左侧看估值和回撤，右侧看趋势和动量。分数仅供比较，不表示上涨概率，不授予新增额度。'
        '先核对风险限制与现有持仓。黄金按照当期独立授权执行。</span></div>'
        '<div class="dt-head-links">'
        f'<a class="btn btn-sm btn-primary" href="screener.html#preset=left-strong-dip">🎯 左侧高分股 ({n_strong_stk})</a>'
        f'<a class="btn btn-sm" href="screener.html#preset=dual-resonance">🔥 左右共振/右侧股 ({n_right_stk})</a>'
        f'<a class="btn btn-sm" href="etfs.html#preset=left-dip">🧭 左侧观察 ETF ({n_left_etf_preset})</a>'
        f'<a class="btn btn-sm" href="etfs.html#preset=right-trend">🚀 右侧趋势ETF ({n_right_etf_preset})</a>'
        '<a class="btn btn-sm" href="charts.html">📈 480+ K线诊断</a>'
        "</div></div>"
        '<div class="dt-kpi-bar">'
        f'<span class="dt-kpi-chip">左侧高分个股 <strong>{n_strong_stk}</strong> 只 · 左侧价值 <strong>{n_val_stk}</strong> 只 · 右侧强 <strong>{n_right_stk}</strong> 只</span>'
        f'<span class="dt-kpi-chip">左侧高分板块 <strong>{n_strong_sec}</strong> / {summary.get("total_sectors", 54)} 个</span>'
        f'<span class="dt-kpi-chip">左侧观察 ETF <strong>{n_strong_etf}</strong> 强 / <strong>{n_left_etf_preset}</strong> 只 · 右侧强 <strong>{n_right_etf_preset}</strong> 只</span>'
        f'<span class="dt-kpi-chip">左侧高分大宗 <strong>{n_strong_cmd}</strong> / {summary.get("total_commodities", 18)} 项</span>'
        "</div>"
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>市场 / 大类资产</th><th>左侧估值及回撤</th><th>右侧趋势与动量轨</th><th>观察结论与限制</th></tr></thead>"
        f"<tbody>{''.join(overview_rows)}</tbody></table></div>"
        '<div class="dt-hl-grid">'
        '<div class="dt-hl-col"><div class="dt-hl-title">🎯 估值与回撤观察名单</div>'
        f'<div class="dt-hl-list">{"".join(stock_cards) or """<div class="sec-sub">当前无左侧高分个股。</div>"""}</div></div>'
        '<div class="dt-hl-col"><div class="dt-hl-title">🧭 左侧观察 ETF（成交前另核净值与交易状态）</div>'
        f'<div class="dt-hl-list">{"".join(etf_cards) or """<div class="sec-sub">当前无明确左侧观察 ETF。</div>"""}</div></div>'
        '<div class="dt-hl-col"><div class="dt-hl-title">🔥 估值与趋势同向或动量较强的个股</div>'
        f'<div class="dt-hl-list">{"".join(right_stock_cards) or """<div class="sec-sub">当前无右侧高分个股。</div>"""}</div></div>'
        '<div class="dt-hl-col"><div class="dt-hl-title">🚀 右侧趋势强 ETF（动量占优 · 注意高位追涨警示）</div>'
        f'<div class="dt-hl-list">{"".join(right_etf_cards) or """<div class="sec-sub">当前无右侧趋势强 ETF。</div>"""}</div></div>'
        "</div>"
        + (
            '<div class="dt-trap-bar"><div class="dt-trap-title">⛔ 已触发风险限制的标的：</div>'
            f'<div class="dt-trap-list">{trap_pills}</div></div>'
            if trap_pills
            else ""
        )
        + '<details class="dt-details">'
        '<summary class="dt-details-summary">🪜 四大市场阶梯复评（A股 / 港股 / 美股 / 黄金） ▾</summary>'
        f'<div class="dt-details-body"><div class="dt-ladder-grid">{"".join(ladder_blocks)}</div></div>'
        "</details>"
        '<details class="dt-details">'
        f'<summary class="dt-details-summary">🏭 全市场 {len(sectors)} 个行业板块左右双轨全景（申万 31 × 恒生 12 × 美股 GICS 11） ▾</summary>'
        '<div class="dt-details-body"><div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>市场</th><th>行业板块</th><th>左侧观察</th><th>右侧观察</th><th>左右合参</th><th>核心触发与护栏</th></tr></thead>"
        f"<tbody>{sec_rows}</tbody></table></div></div>"
        "</details>"
        '<details class="dt-details">'
        f'<summary class="dt-details-summary">🛢️ 全市场 {len(commodities)} 项大宗商品左右双轨全景（含 138 周美期监会投机持仓 COT 分位与境内工具避雷） ▾</summary>'
        '<div class="dt-details-body"><div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>分组</th><th>大宗基准</th><th>左侧观察</th><th>右侧观察</th><th>COT分位</th><th>左右合参与境内执行工具</th></tr></thead>"
        f"<tbody>{comm_rows}</tbody></table></div></div>"
        "</details>"
        + bt_html
        + "</section>"
    )


def render_channel_card_dual_track_badge(
    dt_data: dict[str, Any] | None,
    channel_id: str,
    *,
    compact: bool = False,
) -> str:
    """Render compact Dual-Track badge (+ 1-line Left/Right summary on channels.html)."""
    if not isinstance(dt_data, dict):
        return ""
    ch = (dt_data.get("channels") or {}).get(channel_id)
    if not isinstance(ch, dict):
        return ""
    badge = str(ch.get("dual_badge") or "").strip()
    if not badge:
        return ""
    if compact:
        return f'<div class="dt-mini-row"><span class="dt-pill dt-pill-left">{esc(badge)}</span></div>'
    l_txt = _QDII_LEFT if channel_id == "qdii_mrf" else str(ch.get("left_role_zh") or "").split("。", 1)[0]
    return (
        '<div class="dt-ch-card-strip">'
        f'<span class="dt-pill dt-pill-left">{esc(badge)}</span>'
        + (f'<div class="sec-sub">{esc(l_txt)}</div>' if l_txt else "")
        + "</div>"
    )


def render_channel_dual_track_banner(
    dt_data: dict[str, Any] | None,
    channel_id: str,
) -> str:
    """Render Left-Side vs Right-Side execution guide banner on each channel detail page."""
    if not isinstance(dt_data, dict):
        return ""
    ch_map = dt_data.get("channels") or {}
    ch = ch_map.get(channel_id)
    if not isinstance(ch, dict):
        return ""
    left_role = ch.get("left_role_zh", "")
    right_role = ch.get("right_role_zh", "")
    if channel_id == "qdii_mrf":
        left_role = _QDII_LEFT
        right_role = "场内 QDII 停牌或溢价达到2%时回避，留意 968001 风险警示及 LOF 拟议退市风险。"
    return (
        '<section class="panel-card dt-channel-box" data-channel-dual-track="1">'
        f'<div class="dt-channel-head"><strong>🎯 本渠道核对事项</strong>'
        f'<span class="dt-pill dt-pill-left">{esc(ch.get("dual_badge", ""))}</span></div>'
        '<div class="dt-channel-grid">'
        f'<div class="dt-channel-side"><div class="dt-channel-lbl">成本与适用条件</div><p>{esc(left_role)}</p></div>'
        f'<div class="dt-channel-side"><div class="dt-channel-lbl">风险与退出条件</div><p>{esc(right_role)}</p></div>'
        "</div></section>"
    )


def build_compact_stock_dual_track(dt_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Build non-executable diagnostics, including for older cached scoring inputs."""
    if __package__ and __package__.startswith("scripts."):
        from scripts.gir_core.stock_assessment import stock_observation
    else:
        from gir_core.stock_assessment import stock_observation
    if not isinstance(dt_data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for ckey, s in (dt_data.get("stocks") or {}).items():
        if not isinstance(s, dict):
            continue
        out[ckey] = {
            "left_score": s.get("left_score"),
            "left_tier": s.get("left_tier"),
            **stock_observation(s.get("left_tier"), s.get("right_tier"), bool(s.get("hard_block"))),
            "left_triggers": s.get("left_triggers") or [],
            "anti_trap_flags": s.get("anti_trap_flags") or [],
            "right_score": s.get("right_score"),
            "right_tier": s.get("right_tier"),
            "combined_tier": s.get("combined_tier"),
            "combined_tone": s.get("combined_tone"),
            "hard_block": bool(s.get("hard_block")),
            "hard_block_reason": s.get("hard_block_reason") or "",
            "dd_window_bars": s.get("dd_window_bars"),
            "dd_peak_pct": s.get("dd_peak_pct"),
            "dev_200d_basis": s.get("dev_200d_basis"),
            "dd_250d_pct": s.get("dd_250d_pct"),
            "dev_200d_pct": s.get("dev_200d_pct"),
            "rsi_14": s.get("rsi_14"),
        }
    return out


def build_compact_etf_dual_track(dt_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Build compact per-ETF dual-track dict for embedding into `#etf-data` & `#ch-etf-data`."""
    if not isinstance(dt_data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for code, e in (dt_data.get("etfs") or {}).items():
        if not isinstance(e, dict):
            continue
        e = _etf_view(str(code), e, (dt_data.get("core_markets") or {}).get("gold") or {})
        out[str(code).upper()] = {
            "left_score": e.get("left_score"),
            "left_tier": e.get("left_tier"),
            "left_badge": e.get("left_badge"),
            "left_label": e.get("left_label"),
            "left_triggers": e.get("left_triggers") or [],
            "anti_trap_flags": e.get("anti_trap_flags") or [],
            "right_score": e.get("right_score"),
            "right_tier": e.get("right_tier"),
            "right_badge": e.get("right_badge"),
            "combined_tier": e.get("combined_tier"),
            "combined_label": e.get("combined_label"),
            "combined_tone": e.get("combined_tone"),
            "hard_block": bool(e.get("hard_block")),
            "hard_block_reason": e.get("hard_block_reason") or "",
            "dd_250d_pct": e.get("dd_250d_pct"),
            "dd_window_bars": e.get("dd_window_bars"),
            "dd_peak_pct": e.get("dd_peak_pct"),
            "action_authorized": bool(e.get("action_authorized")),
            "rsi_14": e.get("rsi_14"),
            "gold_sub_type": e.get("gold_sub_type"),
        }
    return out

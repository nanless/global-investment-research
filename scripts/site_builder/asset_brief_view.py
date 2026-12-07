"""Reader presentation for official valuations and subsequent research evidence."""

from datetime import datetime
from html import escape
from math import isfinite
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

if "." in __package__:
    from ..source_links import is_https_source
else:
    from source_links import is_https_source
from . import dossier_cards


MARKETS = {
    "gold": "黄金",
    "a-share": "A 股",
    "hk-stock": "港股",
    "us-stock": "美股",
    "non-equity": "利率、商品与跨市场",
}
OUTPUTS = {"valuation": "估值", "evaluation": "评价与执行", "forecast": "预测与对账"}
STATUS = {
    "verified": "已核", "confirmed": "已证实", "available": "资料可用", "observed": "已取得观察",
    "ready": "可复核", "supported": "有证据支持", "partial": "部分待核", "unknown": "待核",
    "pending": "待核", "unavailable": "资料待核", "unverified": "尚未核证", "conditional": "条件情景",
    "context": "研究背景", "context_only": "仅作观察", "not_registered": "暂无相应事前登记",
    "registered": "已登记", "settled": "已结算", "scored": "已计分", "late": "截点后核查",
    "missing": "待补", "excluded": "未纳入", "no_event": "当期无对应核证事件", "ineligible": "不满足条件",
}
GAPS = {
    "current_chart_file_arrived_after_cutoff": "当前图表在正式截点之后收到",
    "missing_before_cutoff": "正式截点内的行情待核",
    "archived_series_flagged_stale": "已归档行情滞后",
    "issuer_disclosures_not_fully_checked": "公司公告原文覆盖待补",
    "fund_close_delivered_by_fewer_than_two_independent_sources": "收盘双源待核",
    "fund_price_nav_does_not_have_a_verified_same_day_pair": "收盘与同日净值配对待核",
    "no_native_model_output_for_this_registry_identity": "本标的暂无模型结果",
    "no_chart_selector_match_reported_for_this_asset_model": "模型用价与图表版本关系待核",
    "fundamental_evidence_missing_or_partial": "经营财务证据缺失或不完整",
    "no_same_instrument_forecast_registration": "暂无同标的事前登记",
    "no_scored_outcome_for_registered_forecasts": "登记尚无可计分终值",
    "news_ablation_has_no_verified_event_material": "新闻对照尚无核证原件",
}
_GOLD = {"cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999", "cmd_AuTD"}
_GOLD_RELATED_PREFIXES = ("cmd_", "rate_", "fx_")
_GOLD_RELATED_CODES = frozenset({
    "518880", "159934", "518660", "518800", "518850", "159937", "159812",
    "518600", "518680", "159830", "159831", "159834", "161226", "GLD", "IAUM",
    "SLV", "02840", "02840.HK", "03081", "03081.HK", "601899", "600547",
    "600489", "000975", "02899", "02899.HK", "01818", "01818.HK", "NEM", "FCX", "AEM",
})
_GOLD_KEYWORDS = (
    "黄金", "金价", "现货金", "期金", "沪金", "伦敦金", "上金所", "白银", "贵金属",
    "黄金债", "xau", "xag", "au99", "au(t+d)", "comex",
)
_NON_EQUITY = {"rate", "credit", "fx", "fx_reference", "commodity", "repo", "channel",
               "channel_product", "reit", "convertible_bond", "liquidity_reference"}
_CST = ZoneInfo("Asia/Shanghai")


def _dict(value):
    return value if isinstance(value, dict) else {}


def _records(values):
    return [value for value in values if isinstance(value, dict)] if isinstance(values, (tuple, list)) else []


def _text(value):
    if isinstance(value, str):
        return value.strip()
    if type(value) in (int, float) and isfinite(value):
        return str(value)
    return ""


def _status(value):
    label = _text(value)
    return STATUS.get(label, label if any("\u4e00" <= ch <= "\u9fff" for ch in label) else "")


def _datetime(value):
    raw = _text(value)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _instant(value):
    instant = _datetime(value)
    return instant if instant is not None and instant.utcoffset() is not None else None


def _clock(value):
    instant = _datetime(value)
    if instant is None:
        return ""
    if len(_text(value)) == 10:
        return instant.date().isoformat()
    if instant.utcoffset() is None:
        return ""
    return instant.astimezone(_CST).strftime("%Y-%m-%d %H:%M:%S")


def _clock_html(value):
    formatted = _clock(value)
    return f'<time datetime="{escape(_text(value), quote=True)}">{escape(formatted)}</time>' if formatted else "时点待核"


def _source(url, label):
    return (f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'
            if is_https_source(url, published_source=True, direct=True) else escape(label))


def asset_link(identifier="", *, market="", base_prefix=""):
    args = {"asset_id": identifier} if identifier else {"market": market} if market else {}
    query = "?" + urlencode(args) if args else ""
    return f"{base_prefix}asset-news.html{query}#asset-news-index"


def publication_cutoff(market, equity_snapshot, gold_snapshot):
    if market == "gold":
        gold_time = str(gold_snapshot.get("as_of_short") or "")
        return gold_time.replace(" ", "T") + ":00+08:00" if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", gold_time) else ""
    return str(equity_snapshot.get("as_of_cst") or "")


def _output(value):
    entry = _dict(value)
    if not entry:
        label = _text(value)
        return escape(label) if label else "待核"
    status = _status(entry.get("status"))
    summary = _text(entry.get("summary"))
    figure = _text(entry.get("value"))
    unit = _text(entry.get("unit"))
    if figure and unit:
        figure = f"{figure} {unit}"
    if figure and figure in summary:
        figure = ""
    pieces = list(dict.fromkeys(filter(None, (status, summary, figure))))
    html = "。".join(escape(piece) for piece in pieces) or "待核"
    if _clock(entry.get("as_of")):
        html += f'<small>观察时点 {_clock_html(entry["as_of"])}</small>'
    return html


def _axes(values):
    values = _dict(values)
    if not any(key in values for key in OUTPUTS):
        return ""
    return '<dl class="brief-axes">' + "".join(
        f"<div><dt>{label}</dt><dd>{_output(values.get(key))}</dd></div>" for key, label in OUTPUTS.items()
    ) + "</dl>"


def _forecast_scope(record):
    def label(value):
        if isinstance(value, (tuple, list)):
            return "、".join(filter(None, (_text(item) for item in value)))
        return _text(value)

    parts = (("检验对象", label(record.get("target"))), ("期限", label(record.get("horizon"))),
             ("对照基准", label(record.get("benchmarks"))))
    return "；".join(f"{name} {data}" for name, data in parts if data)


def _event_card(event, official_cutoff=None, *, linked_assets=None, base_prefix="", report_links=None):
    title = _text(event.get("title"))
    if not title:
        return ""
    when = event.get("available_at")
    official_clock, known_clock = _instant(official_cutoff), _instant(when)
    # Date-only values communicate precision and cannot establish a same-day cutoff.
    status = _status(event.get("status")) or "研究观察"
    classification = ("截点后核查" if official_clock and known_clock and known_clock > official_clock
                      else status)
    summary = _text(event.get("summary"))
    target = _forecast_scope(event)
    reports = [f'<a href="{escape(report_links[key], quote=True)}">{escape(MARKETS[key])}研报</a>'
               for key in event.get("markets", ()) if key in (report_links or {})]
    crosswalk = ""
    if linked_assets:
        for exposure in _records(event.get("exposures")):
            identifier = exposure.get("asset_id")
            if identifier not in linked_assets:
                continue
            href = escape(asset_link(identifier, base_prefix=base_prefix), quote=True)
            crosswalk = (
                f'<p><a href="{href}">{escape(linked_assets[identifier]["name"])} · 相关判断</a></p>'
                + _axes(exposure)
                + (f'<p class="brief-timing">{escape(scope)}</p>' if (scope := _forecast_scope(exposure)) else "")
            )
            break
    pub_raw = _text(event.get("published_at"))
    if _clock(pub_raw):
        pub_prefix = "公开日期" if len(pub_raw) == 10 else "公开"
        timing_inner = f'{pub_prefix} {_clock_html(pub_raw)} <span>证据可用 {_clock_html(when)}</span>'
    elif _clock(when):
        timing_inner = f'<span>证据可用 {_clock_html(when)}</span>'
    else:
        timing_inner = f'公开 {_clock_html(pub_raw)} <span>证据可用 {_clock_html(when)}</span>'
    return (
        '<article class="brief-event">'
        f'<p class="brief-event-status">{escape(classification)}</p>'
        f'<h3>{_source(event.get("url"), title)}</h3>'
        f'<p class="brief-timing">{timing_inner}</p>'
        + (f'<p>{escape(summary)}</p>' if summary else "")
        + (_axes(event) or crosswalk)
        + (f'<p class="brief-timing">{escape(target)}</p>' if target else "")
        + ('<p>' + ' · '.join(reports) + '</p>' if reports else "")
        + "</article>"
    )


def later_events(asset, model_cutoff):
    cutoff = _instant(model_cutoff)
    events = [(when, event) for event in _records(asset.get("events"))
              if (when := _instant(event.get("available_at"))) and (not cutoff or when > cutoff)]
    events.sort(key=lambda pair: (pair[1].get("role") != "comparison", pair[0]), reverse=True)
    return [event for _, event in events]


def asset_summary(asset, official_cutoff=None, *, research_cutoff=None, shared_urls=(), report_links=None,
                  has_current_quote=False):
    if not asset:
        return ""
    source_records = _records(asset.get("sources"))
    common = list(dict.fromkeys(_text(source.get("label")) for source in source_records
                                if source.get("url") in shared_urls and _text(source.get("label"))))
    direct = [source for source in source_records if source.get("url") not in shared_urls]
    sources = "".join(
        f'<li>{_source(source.get("url"), label)}'
        + (f' · {escape(status)}' if (status := _status(source.get("status"))) else "") + "</li>"
        for source in direct if (label := _text(source.get("label")))
    )
    method = _dict(asset.get("method"))
    scope = _forecast_scope(method)
    coverage = _dict(asset.get("coverage"))
    gaps = [GAPS[name] for name in (coverage.get("pending_checks") or ()) if name in GAPS]
    bounds = []
    for name, label in (("source_routes", "资料入口"), ("native_models", "模型结果")):
        if type(coverage.get(name)) is int:
            bounds.append(f'{label} {coverage[name]} 项')
    methods = "".join(
        f'<li>{label} · {escape(text)}</li>'
        for name, label in OUTPUTS.items() if (text := _text(method.get(name)))
    )
    model_clock = _instant(official_cutoff)
    research_clock = _instant(research_cutoff)
    stale_model = bool(model_clock and research_clock and
                       model_clock.astimezone(_CST).date() < research_clock.astimezone(_CST).date())
    fresh = later_events(asset, official_cutoff)
    events = "".join(_event_card(event, report_links=report_links) for event in fresh)
    earlier_events = [event for event in _records(asset.get("events")) if event not in fresh]
    summary = _axes(asset.get("outputs")) if not stale_model else ""
    card_data = asset.get("dossier_card") if isinstance(asset.get("dossier_card"), dict) else None
    has_post_card_evidence = bool(card_data and (card_data.get("same_day_paired") or card_data.get("has_dual_source_close")))
    dossier_html = dossier_cards.render_dossier_card_html(card_data) if card_data else ""
    if not any((summary, dossier_html, sources, common, methods, scope, events, earlier_events, gaps, bounds, stale_model)):
        return ""
    return (
        '<section class="brief-asset-detail" aria-label="研究判断与依据">'
        + events
        + ('<p class="brief-timing">本轮暂无逐标的新证据。</p>' if stale_model and not events and not has_current_quote and not has_post_card_evidence else "")
        + ('<p class="brief-timing">统一模型的估值、评级与预测待复算。</p>' if stale_model else "")
        + dossier_html
        + (f'<p class="brief-timing">模型截点 {_clock_html(official_cutoff)}（北京时间）</p>{summary}' if summary else "")
        + (f'<details><summary>方法、期限与来源</summary>'
           + (f'<p>{escape(" · ".join(bounds))}</p>' if bounds else "")
           + (f'<p>冻结模型截点待核 · {escape("；".join(gaps))}</p>' if gaps else "")
           + (f'<ul>{methods}</ul>' if methods else "")
           + (f'<p>{escape(scope)}</p>' if scope else "")
           + ('<p><a href="#asset-source-directory">共用查询入口</a> · ' + escape("、".join(common)) + '</p>'
              if common else "")
           + (f'<ul>{sources}</ul>' if sources else "")
           + '</details>' if any((sources, common, methods, scope, gaps, bounds)) else "")
        + ('<details><summary>此前核对的事件</summary>'
           + ''.join(_event_card(event) for event in earlier_events) + '</details>'
           if earlier_events else "")
        + '</section>'
    )


def matches_market(asset, market):
    if market == "gold":
        return asset.get("market") == market or asset.get("id") in _GOLD
    if market == "non-equity":
        return asset.get("market") == market or asset.get("kind") in _NON_EQUITY
    return asset.get("market") == market


def _is_gold_relevant_asset_id(asset_id: str, asset_map: dict[str, dict]) -> bool:
    aid = _text(asset_id)
    if not aid:
        return False
    if aid in _GOLD or aid.startswith(_GOLD_RELATED_PREFIXES):
        return True
    asset = asset_map.get(aid)
    if isinstance(asset, dict):
        if asset.get("market") == "gold" or asset.get("kind") in {"commodity", "rate", "fx", "fx_reference"}:
            return True
        code = _text(asset.get("code")).upper()
        if code in _GOLD_RELATED_CODES:
            return True
        name = _text(asset.get("name")).casefold()
        if any(k in name for k in _GOLD_KEYWORDS):
            return True
    tail = aid.rsplit(":", 1)[-1].upper()
    return tail in _GOLD_RELATED_CODES


def _event_matches_gold(event: dict, asset_map: dict[str, dict]) -> bool:
    """Reject mis-tagged non-gold equity items (e.g. A-share tech stocks) from gold-latest.html."""
    exposures = _records(event.get("exposures"))
    if not exposures:
        return True
    if any(_is_gold_relevant_asset_id(exp.get("asset_id"), asset_map) for exp in exposures):
        return True
    text = f'{_text(event.get("title"))} {_text(event.get("summary"))}'.casefold()
    return any(k in text for k in _GOLD_KEYWORDS)


def _overview_events(brief, market):
    results, seen = [], set()
    assets = _records(brief.get("assets"))
    asset_map = {asset["id"]: asset for asset in assets if asset.get("id")}
    headlines = [
        event for event in _records(brief.get("events"))
        if (not market or market in (event.get("markets") or ()))
        and (market != "gold" or _event_matches_gold(event, asset_map))
    ]
    for event in headlines + [
        event for asset in assets if not market or matches_market(asset, market)
        for event in _records(asset.get("events"))
        if market != "gold" or _event_matches_gold(event, asset_map)
    ]:
        identity = _text(event.get("id")) or _text(event.get("title"))
        if identity and identity not in seen:
            seen.add(identity)
            results.append(event)
    return results


def render_overview(brief, updates, *, market=None, base_prefix="", official_cutoff=None):
    brief = _dict(brief)
    if not brief and not updates:
        return ""
    cutoff = official_cutoff or brief.get("as_of")
    cutoff_at = _instant(cutoff)
    review_clock = _clock(brief.get("research_cutoff"))
    review_at = _instant(brief.get("research_cutoff"))
    has_newer_research = bool(review_at and (cutoff_at is None or review_at > cutoff_at))
    stale_saved_brief = bool(review_at and cutoff_at and review_at <= cutoff_at)
    summary = _dict(brief.get("summary"))
    update_rows = []
    for key in MARKETS:
        if key not in updates or (market and key != market):
            continue
        when, filename, description = updates[key]
        if cutoff_at and isinstance(when, datetime) and when.utcoffset() is not None and when <= cutoff_at:
            continue
        update_rows.append(
            '<li>'
            f'<a href="{base_prefix}research/{escape(filename, quote=True)}">{escape(MARKETS.get(key, key))}核查</a>'
            f'<time datetime="{when.isoformat()}">{when.astimezone(_CST):%m 月 %d 日 %H:%M}</time>'
            f'<p>{escape(description)}</p></li>'
        )
    if stale_saved_brief:
        event_list = []
    else:
        event_list = []
        for event in _overview_events(brief, market):
            ev_at = _instant(event.get("available_at"))
            if cutoff_at and ev_at is not None and ev_at <= cutoff_at:
                continue
            event_list.append(event)
    if market and not has_newer_research and not update_rows and not event_list:
        return ""
    linked_assets = {asset["id"]: asset for asset in _records(brief.get("assets"))
                     if not market or matches_market(asset, market)}
    events = "".join(_event_card(event, cutoff, linked_assets=linked_assets, base_prefix=base_prefix)
                     for event in event_list[:(2 if market else 3)])
    totals = ""
    registered = summary.get("registry_count")
    shown = summary.get("asset_count")
    verified = summary.get("verified_news_pairs")
    if not market and all(type(n) is int for n in (registered, shown, verified)):
        totals = (f'<p class="brief-timing">正式登记 {registered} 个标的与参照对象。'
                  + (f'逐标的页面共展示 {shown} 项，含后续研究观察。' if shown > registered else "")
                  + f'有核证新闻的配对登记 {verified} 条。</p>')
    scan = _dict(summary.get("latest_news_search"))
    scan_at = _instant(scan.get("received_at"))
    if (not market and scan_at and (cutoff_at is None or scan_at > cutoff_at) and all(
            type(scan.get(key)) is int for key in ("sources", "failed", "complete", "candidates"))):
        totals += (f'<p class="brief-timing">后续新闻检索 {_clock_html(scan["received_at"])}。'
                   f'尝试 {scan["sources"]} 个入口，{scan["complete"]} 个完整覆盖时窗，{scan["failed"]} 个失败。'
                   f'返回 {scan["candidates"]} 条候选，逐条核证后才能用于判断。</p>')
    href = escape(asset_link(market=market or "", base_prefix=base_prefix), quote=True)
    return (
        '<section class="research-brief" id="research-brief" aria-labelledby="research-brief-title">'
        '<div class="brief-head"><div><h2 id="research-brief-title">本期判断与后续核查</h2>'
        + (f'<p>正式期号 {escape(_text(brief.get("edition_id")))}</p>' if brief.get("edition_id") else "")
        + f'</div><a class="btn btn-sm" href="{href}">逐标的核对 →</a></div>'
        '<dl class="brief-clocks">'
        f'<div><dt>正式研报截点 · 北京时间</dt><dd>{_clock_html(cutoff)}</dd></div>'
        + (f'<div><dt>后续研究截至 · 北京时间</dt><dd>{_clock_html(brief["research_cutoff"])}</dd></div>'
           if review_clock and has_newer_research else "")
        + '</dl>'
        + totals
        + ('<ul class="brief-updates" aria-label="截点后的市场核查">' + "".join(update_rows) + '</ul>'
           if update_rows else "")
        + (f'<div class="brief-events">{events}</div>' if events else "")
        + '</section>'
    )

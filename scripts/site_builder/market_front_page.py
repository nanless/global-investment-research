"""Present the latest reviewed reports alongside separately timed market observations."""

from datetime import datetime
from html import escape
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .asset_brief_view import asset_link, matches_market

CST = ZoneInfo("Asia/Shanghai")
MARKETS = {
    "a-share": "A 股",
    "hk-stock": "港股",
    "us-stock": "美股",
    "rates": "债券与利率",
    "gold": "黄金与白银",
    "non-equity": "非美市场",
}


def _instant(value):
    return datetime.fromisoformat(value) if value else None


def _time(value):
    stamp = _instant(value)
    if len(value) == 10:
        return f"{stamp.month} 月 {stamp.day} 日"
    local = stamp.astimezone(CST)
    return f"{local.month} 月 {local.day} 日 {local:%H:%M}"


def _quote_row(observation, sources):
    label = escape(observation["label"])
    if asset_id := observation.get("asset_id"):
        label = f'<a href="{escape(asset_link(asset_id), quote=True)}">{label}</a>'
    value = f'{observation["value"]:,.{observation["digits"]}f}'
    unit = escape(observation["unit"])
    change = observation["change_pct"]
    move = ""
    if change is not None:
        direction = "gain" if change > 0 else "loss" if change < 0 else "flat"
        move = f'<span class="market-number-{direction}">{change:+.2f}%</span>'
    observed = observation["observed_at"]
    links = " · ".join(
        f'<a href="{escape(sources[key]["url"], quote=True)}" aria-label="{escape(observation["label"], quote=True)}的报价来源 {index}">{"来源" if index == 1 else f"来源 {index}"}</a>'
        for index, key in enumerate(observation["source_ids"], 1)
    )
    return (
        '<li class="market-quote">'
        f'<div class="market-quote-line"><span>{label}</span><strong>{value} <small>{unit}</small></strong>{move}</div>'
        f'<p class="market-quote-clock">{escape(observation["basis"])} · '
        f'<time datetime="{escape(observed, quote=True)}">{_time(observed)}</time> · {links}</p></li>'
    )


def _market_card(market, title, block, updates, sources):
    rows = [_quote_row(row, sources) for row in block.get("quotes", ())]
    update = updates.get("non-equity" if market == "rates" else market)
    description = block.get("summary") or (update[2] if update else "")
    more = ""
    if len(rows) > 2:
        more = '<details class="market-extra-quotes"><summary>展开其余报价</summary><ul>' + "".join(rows[2:]) + "</ul></details>"
    if market in ("rates", "non-equity"):
        path = "non-equity-research.html" if update is None else f"research/{quote(update[1])}"
    else:
        path = f"daily/{market}-latest.html"
    return (
        f'<article class="market-edition-card" data-current-market="{market}">'
        f'<h3><a href="{path}">{title}</a></h3>'
        + ('<ul class="market-edition-quotes">' + "".join(rows[:2]) + "</ul>" if rows else "")
        + (f'<p class="market-edition-summary">{escape(description)}</p>' if description else "")
        + more + '</article>'
    )


def _recent_event_links(brief, current_day):
    alerts = []
    assets = {row["id"]: row for row in brief.get("assets", ())}
    events = sorted(brief.get("events", ()), key=lambda row: row.get("available_at") or "", reverse=True)
    seen_markets = set()
    for event in events:
        available = _instant(event.get("available_at"))
        if available is None or available.astimezone(CST).date() != current_day:
            continue
        for market in event["markets"]:
            if market in seen_markets:
                continue
            exposure = next((row for row in event["exposures"] if row.get("role") != "comparison"
                             and (asset := assets.get(row["asset_id"])) and matches_market(asset, market)), None)
            if exposure is None:
                continue
            seen_markets.add(market)
            alerts.append(f'<li><a href="{escape(asset_link(exposure["asset_id"]), quote=True)}">'
                          f'{escape(event["title"])}</a><span>{escape(MARKETS[market])}</span></li>')
            break
        if len(alerts) == 3:
            break
    if not alerts:
        return ""
    return '<section class="market-edition-changes"><h2>消息与标的影响</h2><ul>' + "".join(alerts) + '</ul></section>'


def _header(clock, report_link):
    return (
        '<header class="market-edition-header">'
        '<h1 id="market-edition-title">全球市场</h1>'
        f'<p><time datetime="{escape(clock, quote=True)}">{_time(clock)}</time> · 北京时间</p>'
        '<div class="market-edition-actions">'
        + (f'<a href="{report_link}">读最新研报</a>' if report_link else "")
        + '<a href="asset-news.html#asset-news-index">查标的</a><a href="charts.html">看图表</a>'
        '</div></header>'
    )


def render_formal(brief):
    """Keep the overview navigation when a new unified edition is the latest source."""
    clock = _instant(brief.get("as_of"))
    if clock is None:
        return ""
    return ('<section class="market-edition" id="research-brief" aria-labelledby="market-edition-title">'
            + _header(clock.astimezone(CST).isoformat(), "#sec-latest-dailies") + '</section>')


def render(brief, updates, tape):
    """Use a newer research cutoff or newer reviewed quotes, whichever is available."""
    formal = _instant(brief.get("as_of"))
    tape_clock = _instant(tape.get("observed_through"))
    if tape_clock is None or (formal is not None and tape_clock <= formal):
        tape = {}
        tape_clock = None
    instants = [update[0] for update in updates.values()]
    if tape_clock is not None:
        instants.append(tape_clock)
    research_clock = _instant(brief.get("research_cutoff"))
    if research_clock is not None and (formal is None or research_clock > formal):
        instants.append(research_clock)
    if not instants:
        return ""
    latest = max(instants).astimezone(CST)
    clock = latest.isoformat()
    markets = tape.get("markets", {})
    sources = tape.get("sources", {})
    cards = "".join(
        _market_card(market, title, markets.get(market, {}), updates, sources)
        for market, title in MARKETS.items()
        if market in markets or market in updates
    )
    reports = "".join(
        '<li>'
        f'<time datetime="{stamp.isoformat()}">{_time(stamp.isoformat())}</time>'
        f'<h3><a href="research/{quote(filename)}">{MARKETS[market]}</a></h3>'
        f'<p>{escape(description)}</p></li>'
        for market, (stamp, filename, description) in updates.items()
    )
    editions = ('<section class="market-edition-reports" id="market-edition-reports">'
                '<h2>最新研报</h2><ul>' + reports + '</ul></section>') if reports else ""
    return (
        '<section class="market-edition" id="research-brief" aria-labelledby="market-edition-title">'
        + _header(clock, "#market-edition-reports" if reports else "#sec-latest-dailies")
        + '<section class="market-edition-board" aria-label="各市场最新可核报价">'
        '<div class="market-edition-board-heading"><h2>市场报价</h2>'
        '<p>各行标明交易时点。收盘、盘中与期货报价按各自口径列示。</p></div>'
        f'<div class="market-edition-grid">{cards}</div></section>'
        + _recent_event_links(brief, latest.date()) + editions + '</section>'
    )

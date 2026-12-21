"""Point-in-time news coverage and market-move checks for the editorial review receipt."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from math import isfinite
import posixpath
import re
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from . import quote_sessions
    from .gir_core.events import record_available_at
    from .quote_sessions import quote_timestamp
    from .source_links import is_https_source
else:
    import quote_sessions
    from gir_core.events import record_available_at
    from quote_sessions import quote_timestamp
    from source_links import is_https_source

from gold.edition_validation import vix_quote_status


FIRST_EDITION = "2026-12-04_0730"
CST = ZoneInfo("Asia/Shanghai")
MARKET_ZONES = {
    "a_share": CST, "hk_stock": ZoneInfo("Asia/Hong_Kong"), "us_stock": ZoneInfo("America/New_York"),
}
NEWS_TOPICS = {
    "a_share": "中国 A 股市场", "hk_stock": "香港市场", "us_stock": "美国市场",
    "global_satellite": "非美海外市场", "sectors": "行业与产业链", "companies": "公司公告与财报",
    "funds": "基金净值、申赎与公告", "rates": "利率、债券与信用", "fx": "汇率与跨境流动性",
    "gold": "黄金和贵金属", "commodities": "能源及其他商品", "macro": "宏观统计与央行",
    "politics": "财政、监管及地缘政策", "channels": "个人投资渠道、产品条款与风险",
}
MOVE_THRESHOLDS = {"equity_index": 2.0, "sector": 3.0, "gold": 2.0, "commodity": 3.5,
                   "fx": 1.0, "volatility": 10.0}
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
MANUAL_MOVE_ID = re.compile(r"manual:[a-zA-Z0-9_.:-]{1,64}")
SESSIONS = ("pre_market", "after_hours", "midday", "overnight", "close", "settlement", "intraday")
DOCUMENT_QUERY_KEYS = {
    ("rbi.org.in", "/scripts/bs_pressreleasedisplay.aspx"): {"prid"},
    ("rbi.org.in", "/scripts/fs_pressrelease.aspx"): {"prid"},
    ("stat.go.jp", "/data/cpi/sokuhou/tsuki/index-z.html"): {"year", "month"},
}


_CONTINUOUS_CLOSES = {
    "a-share": time(14, 57),
    "hk-stock": time(16, 0),
    "us-stock": time(16, 0),
}
_MARKET_TO_VENUE = {
    **quote_sessions.CASH_INDEX_MARKETS,
    "jp_stock": "jp-stock",
    "de_stock": "de-stock",
    "euro_stock": "euro-stock",
    "fr_stock": "fr-stock",
    "uk_stock": "uk-stock",
    "tw_stock": "tw-stock",
    "kr_stock": "kr-stock",
    "in_stock": "in-stock",
}


def _venue_session_bounds(day, venue, overrides):
    rules = quote_sessions._session_types(day.isoformat(), venue, overrides)
    special = quote_sessions.SPECIAL_SESSIONS.get((venue, day))
    if special is not None:
        start, close = special
        return start, close, None, None
    start = quote_sessions.CASH_REGULAR_OPENS[venue]
    continuous_close = _CONTINUOUS_CLOSES.get(venue) or quote_sessions.regular_close_for_day(venue, day)
    if "half_day" in rules:
        close = min(continuous_close, quote_sessions.HALF_DAY_CLOSES.get(venue, continuous_close))
    else:
        close = continuous_close
    midday = quote_sessions.MORNING_CLOSES.get(venue)
    resume = quote_sessions.AFTERNOON_OPENS.get(venue)
    return start, close, midday, resume


def _venue_session_phase(moment, venue, overrides):
    zone = ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[venue][0])
    local = moment.astimezone(zone)
    day = local.date()
    if not quote_sessions.closing_quote_available(day.isoformat(), venue, day.isoformat(), overrides):
        return "closed_day"
    start, close, midday, resume = _venue_session_bounds(day, venue, overrides)
    clock_now = local.time()
    if clock_now < start:
        return "pre_market"
    if clock_now >= close:
        return "after_hours"
    if midday is not None and resume is not None and midday <= clock_now < resume:
        return "midday_break"
    return "regular_session"


def _first_regular_trade(moment, venue, overrides):
    zone = ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[venue][0])
    local = moment.astimezone(zone)
    for offset in range(28):
        day = local.date() + timedelta(days=offset)
        if not quote_sessions.closing_quote_available(day.isoformat(), venue, day.isoformat(), overrides):
            continue
        start, close, midday, resume = _venue_session_bounds(day, venue, overrides)
        periods = [(start, close)]
        if midday is not None and resume is not None:
            periods = [(start, min(midday, close))]
            if resume < close:
                periods.append((resume, close))
        for open_t, end_t in periods:
            opened = datetime.combine(day, open_t, zone)
            closed = datetime.combine(day, end_t, zone)
            if opened < closed and local < closed:
                return max(local, opened).isoformat()
    return None


def _confounding_within_30m(record, anchor, other_events):
    if anchor is None or not other_events or record.get("source_publication_precision") == "day":
        return []
    self_id = record.get("event_id")
    matches = []
    for other in other_events:
        if not isinstance(other, dict) or other.get("source_publication_precision") == "day":
            continue
        other_id = other.get("event_id")
        if self_id is not None and other_id == self_id:
            continue
        other_clock = _clock(other.get("published_at")) or _clock(other.get("received_at"))
        if other_clock is None:
            continue
        delta_s = (other_clock - anchor).total_seconds()
        if abs(delta_s) <= 1800:
            matches.append({
                "event_id": other_id or other.get("id") or "unknown",
                "published_at": other_clock.isoformat(),
                "delta_minutes": round(delta_s / 60.0, 2),
            })
    return sorted(matches, key=lambda item: (abs(item["delta_minutes"]), str(item["event_id"])))


def event_trade_timing(record, overrides=(), *, other_events=None):
    """Expose evidence availability and the first supported regular cash window across all cash venues."""
    supported = set(quote_sessions.CASH_QUOTE_SESSIONS)
    venues = set()
    for market in record.get("affected_markets", ()):
        if market in _MARKET_TO_VENUE:
            venues.add(_MARKET_TO_VENUE[market])
        elif market in supported:
            venues.add(market)
    for exposure in record.get("exposures", ()):
        target = exposure["instrument_id"]
        venue = target.partition(":")[0]
        if venue not in supported:
            venue = quote_sessions.INDEX_QUOTE_MARKETS.get(target)
        if venue in supported:
            venues.add(venue)
    precision = record.get("source_publication_precision", "timestamp")
    published = _clock(record.get("published_at")) if precision != "day" else None
    scheduled = _clock(record.get("scheduled_release_at"))
    available = record_available_at(record)
    effect = record.get("effect") or {}
    begins = _clock(effect.get("effective_at"))
    ends = _clock(effect.get("expires_at"))
    first_direction = (max(available, begins) if available and begins
                       and record.get("status") in ("confirmed", "effective") else None)
    if first_direction is not None and ends is not None and first_direction >= ends:
        first_direction = None
    sorted_venues = sorted(venues)
    pub_phases = {
        venue: _venue_session_phase(published, venue, overrides) if published else None
        for venue in sorted_venues
    }
    known_phases = {
        venue: _venue_session_phase(available, venue, overrides) if available else None
        for venue in sorted_venues
    }
    gap_phases = frozenset({"pre_market", "after_hours", "closed_day"})
    overnight_gap = {}
    for venue in sorted_venues:
        ref_phase = known_phases[venue] if known_phases[venue] is not None else pub_phases[venue]
        overnight_gap[venue] = (ref_phase in gap_phases) if ref_phase is not None else None
    clocks = {
        "publication_exact": published.isoformat() if published else None,
        "publication_precision": precision,
        "publication_day": (record.get("published_at") or "")[:10] or None,
        "scheduled_release_at": scheduled.isoformat() if scheduled else None,
        "project_received_at": record.get("received_at"),
        "project_known_at": available.isoformat() if available else None,
        "formal_event_eligible_from": first_direction.isoformat() if first_direction else None,
        "publication_session_phase": pub_phases,
        "known_session_phase": known_phases,
        "overnight_gap_required": overnight_gap,
    }
    if other_events is not None:
        clocks["confounding_events_within_30m"] = _confounding_within_30m(
            record, published or available, other_events,
        )
    clocks["regular_cash_windows"] = {
        venue: {
            "after_publication": _first_regular_trade(published, venue, overrides) if published else None,
            "after_project_known": _first_regular_trade(available, venue, overrides) if available else None,
        } for venue in sorted_venues
    }
    return clocks


def minimum_lookback(edition):
    slot = datetime.strptime(edition[:15], "%Y-%m-%d_%H%M").replace(tzinfo=CST)
    hours = {"0730": 13.5, "1130": 4, "1800": 6.5}
    return slot - timedelta(hours=hours[edition[11:15]], minutes=5)


def _clock(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return stamp if stamp.utcoffset() is not None else None


def _observed_clock(value):
    if not isinstance(value, str):
        return None
    day = ISO_DAY.search(value)
    return _clock(value) or (quote_timestamp(value, day[0]) if day else None)


def _number(value):
    return type(value) in (float, int) and isfinite(value)


def _text(value):
    return isinstance(value, str) and sum(char.isalnum() for char in value) >= 8


def _url(value):
    return is_https_source(value, published_source=True, direct=True)


def _coverage_source(url):
    parsed = urlsplit(url)
    host = parsed.hostname.removeprefix("www.")
    def unreserved(match):
        value = chr(int(match[0][1:], 16))
        return value if re.fullmatch(r"[A-Za-z0-9._~-]", value) else match[0].upper()
    decoded = re.sub(r"%[0-9a-fA-F]{2}", unreserved, parsed.path)
    page = posixpath.normpath("/" + decoded.lstrip("/")).rstrip("/")
    meaningful = DOCUMENT_QUERY_KEYS.get((host, page.lower()), ())
    native = sorted((key.lower(), value) for key, value in parse_qsl(parsed.query) if key.lower() in meaningful)
    return host, page, tuple(native)


def _session(row, default):
    label = (str(row.get("quote_status") or "") + " " + str(row.get("as_of") or "").split("；", 1)[0])
    for token, session in (
        ("午盘前", "intraday"), ("午市前", "intraday"), ("盘前", "pre_market"), ("盘后", "after_hours"),
        ("午收", "midday"), ("早盘收", "midday"), ("夜盘", "overnight"), ("官结", "settlement"),
        ("官方结算", "settlement"), ("盘中", "intraday"), ("实盘", "intraday"),
        ("官收", "close"), ("日线", "close"),
    ):
        if token in label:
            return session
    return default


def _recent_day(day, now):
    return (isinstance(day, str) and ISO_DAY.fullmatch(day)
            and (now - timedelta(days=1)).date().isoformat() <= day <= now.date().isoformat())


def market_moves(state, gold, sectors, calendar, *, include_satellites=True):
    """Select recent observations already in the candidate based on asset-specific thresholds."""
    cutoff = _clock(state.get("as_of_cst"))
    if cutoff is None:
        raise ValueError("新闻审查需要带时区的权益截点")
    rows = {}

    latest_close = {}

    def select(row, group, kind, default_session, now, venue=None):
        move = row.get("change_pct")
        code, source = row.get("code"), row.get("source_url")
        if not isinstance(code, str) or not code or not _number(move) or abs(move) < MOVE_THRESHOLDS[kind]:
            return
        observed = row.get("as_of") or row.get("observation_date")
        stamped_day = ISO_DAY.search(observed) if isinstance(observed, str) else None
        day = row.get("observation_date") or (stamped_day[0] if stamped_day else None)
        if not _recent_day(day, now):
            if not venue or not include_satellites:
                return
            if venue not in latest_close:
                latest_close[venue] = next((
                    local_day.isoformat() for offset in range(28)
                    if quote_sessions.closing_quote_available(
                        (local_day := now.date() - timedelta(days=offset)).isoformat(),
                        venue, now.isoformat(), state.get("calendar_overrides", []))
                ), None)
            if not day or day != latest_close[venue]:
                return
        at = quote_timestamp(observed, stamped_day[0] if stamped_day else day)
        if at is not None and at > now:
            return
        key = f"{group}:{code}"
        rows[key] = {
            "id": key, "label": row.get("name") or code, "change_pct": move,
            "observation": observed, "session": _session(row, default_session),
            "comparison": row.get("comparison_basis") or row.get("previous_observation_date"),
            "source_urls": list(dict.fromkeys(url for url in (source, row.get("previous_source_url")) if _url(url))),
        }

    for market, zone in MARKET_ZONES.items():
        local_cutoff = cutoff.astimezone(zone)
        for row in (state.get("markets", {}).get(market) or {}).get("index_matrix", ()):
            kind = "volatility" if row.get("code") == "VIX" else "equity_index"
            select(row, market, kind, "close", local_cutoff, quote_sessions.CASH_INDEX_MARKETS[market])
        for row in (sectors.get("markets", {}).get(market) or {}).get("sectors", ()):
            select(row, market + "_sector", "sector", "close", local_cutoff, quote_sessions.CASH_INDEX_MARKETS[market])

    if include_satellites:
        for bucket in (state.get("non_us_global_satellite") or {}).get("markets", ()):
            for row in bucket.get("benchmarks", ()):
                venue = quote_sessions.index_quote_market("non_us_global_satellite", row)
                if venue:
                    local = cutoff.astimezone(ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[venue][0]))
                    default = "intraday" if "欧盘" in str(row.get("as_of")) else "close"
                    select(row, "non_us_global_satellite", "equity_index", default, local, venue)

    for row in gold.get("index_matrix", ()):
        kind = "gold" if row.get("code") in {"XAU", "GC", "AU0", "Au99.99"} else "commodity"
        select(row, "gold", kind, "intraday", cutoff.astimezone(CST))
    for row in state.get("cross_market_linkages", {}).get("macro_index_matrix", ()):
        code = row.get("code")
        if code in {"OIL", "CL", "HG"}:
            select(row, "cross_asset", "commodity", "intraday", cutoff.astimezone(CST))
        elif code in {"DXY", "EURUSD", "GBPUSD", "USDCNH", "USDJPY"}:
            select(row, "cross_asset", "fx", "intraday", cutoff.astimezone(CST))

    observed = _clock(gold.get("vix_live_source_observed_at"))
    received = _clock(gold.get("vix_live_received_at"))
    live, close = gold.get("vix_live"), gold.get("vix_close")
    gold_cutoff = _clock(gold.get("as_of_cst"))
    if not gold_cutoff and isinstance(gold.get("as_of_short"), str):
        gold_cutoff = _clock(gold["as_of_short"] + "+08:00")
    previous = gold.get("vix_10d_window_end")
    if (observed and received and gold_cutoff and observed <= received <= gold_cutoff <= cutoff
            and _number(live) and _number(close) and min(live, close) > 0
            and isinstance(previous, str) and ISO_DAY.fullmatch(previous)
            and previous < observed.astimezone(MARKET_ZONES["us_stock"]).date().isoformat()
            and vix_quote_status(gold_cutoff, observed, live, calendar.get("vix_session_exceptions", {}))["qualified"]):
        phase = "pre_market" if observed.astimezone(MARKET_ZONES["us_stock"]).time() < time(9, 30) else "intraday"
        select({"code": "VIX", "name": "Cboe VIX 当班报价", "change_pct": round(100 * (live / close - 1), 2),
                "as_of": gold["vix_live_source_observed_at"], "source_url": gold.get("vix_live_source"),
                "previous_observation_date": previous,
                "previous_source_url": gold.get("vix_daily_source")},
               "live_us", "volatility", phase, cutoff.astimezone(CST))
    return list(rows.values())


def market_move_queue(root):
    """Optional follow-up research leads, separate from mandatory manuscript review."""
    if __package__:
        from .asset_news_alerts import build_alerts
    else:
        from asset_news_alerts import build_alerts
    try:
        return {"status": "available", **build_alerts(root)}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "unavailable", "alerts": [], "coverage": {}}


def _checks(rows):
    if (not isinstance(rows, list) or not rows or any(
        not isinstance(row, dict) or set(row) != {"url", "result", "note"}
        or not _url(row["url"]) or row["result"] not in ("opened", "unavailable") or not _text(row["note"])
        for row in rows
    ) or len({row["url"] for row in rows}) != len(rows)):
        raise ValueError("新闻审查须记录互异的原始链接、读取状态和具体核对结果")
    return {row["url"] for row in rows if row["result"] == "opened"}


def _claim(proof, claims, kinds):
    if not isinstance(proof, dict) or set(proof) != {"file", "excerpt", "source_url"}:
        return None
    fields = tuple(proof[key] for key in ("file", "excerpt", "source_url"))
    if not all(isinstance(value, str) for value in fields):
        return None
    return fields if claims.get(fields) in kinds else None


def validate(review, candidate, claims, has_backfill):
    """Require original-source checks, disclosed gaps and a separate review for every detected move."""
    if not isinstance(review, dict) or set(review) != {"topics", "moves"}:
        raise ValueError("发前新闻回执须包含各主题覆盖和行情异动审查")
    cutoff = _clock(candidate["news_cutoff_cst"])
    floor = _clock(candidate["news_search_floor_cst"])
    topics = review["topics"]
    if not isinstance(topics, list) or len(topics) != len(NEWS_TOPICS):
        raise ValueError("发前新闻回执须覆盖全部新闻主题")
    source_clocks = {}
    for brief in candidate.get("published_policy_briefs", ()):
        timing = brief.get("timing") or {}
        bound = _clock(timing.get("project_known_at"))
        if bound:
            # Bind only the original receipt, not unrelated supplemental links.
            urls = brief.get("source_urls", ())
            if not brief.get("event_id"):
                urls = urls[:1]
            for url in urls:
                source_clocks.setdefault(_coverage_source(url), set()).add(bound)
    covered = set()
    unchanged_checks = set()
    for row in topics:
        topic = row.get("topic") if isinstance(row, dict) else None
        if not isinstance(topic, str) or topic not in NEWS_TOPICS or topic in covered:
            raise ValueError("新闻覆盖主题未知或重复")
        covered.add(topic)
        start, end, checked = (_clock(row.get(key)) for key in ("window_start", "window_end", "checked_at"))
        if (start is None or end is None or checked is None or not start <= floor < end == cutoff <= checked
                or not _text(row.get("scope"))):
            raise ValueError(f"新闻主题 {topic} 须记录覆盖窗口、实际核对时间和范围")
        opened = _checks(row.get("sources"))
        status = row.get("status")
        fields = {"topic", "scope", "window_start", "window_end", "checked_at", "status", "sources"}
        if status == "verified":
            proof = _claim(row.get("proof"), claims, {"fact", "calculation"})
            known = _clock(row.get("known_at"))
            if not proof or proof[2] not in opened or known is None or not start <= known <= cutoff:
                raise ValueError(f"新闻主题 {topic} 须有截点前已知、已打开原件的审定事实")
            indexed_clocks = source_clocks.get(_coverage_source(proof[2]))
            if indexed_clocks and indexed_clocks != {known}:
                raise ValueError(f"新闻主题 {topic} 的已知时点与候选绑定的实际收件不符")
            fields |= {"proof", "known_at"}
        elif status == "no_change":
            if not opened:
                raise ValueError(f"新闻主题 {topic} 原始来源均失败时不得填无新增")
            identities = {_coverage_source(url) for url in opened}
            if not identities - unchanged_checks:
                raise ValueError(f"新闻主题 {topic} 须有本主题的独立检索范围和核对结果")
            unchanged_checks.update(identities)
        elif status == "pending":
            if not has_backfill(row.get("backfill")):
                raise ValueError(f"新闻主题 {topic} 暂缺须绑定本班公开说明及未来复查")
            fields.add("backfill")
        else:
            raise ValueError(f"新闻主题 {topic} 的核查状态无效")
        if set(row) != fields:
            raise ValueError(f"新闻主题 {topic} 的回执字段与状态不匹配")

    moves = review["moves"]
    if not isinstance(moves, list):
        raise ValueError("异动原件审查须为列表")
    required = {row["id"]: row for row in candidate["required_news_moves"]}
    seen = set()
    for row in moves:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or key in seen:
            raise ValueError("异动标识无效或重复")
        seen.add(key)
        fields = {"id", "session", "observation", "price", "primary", "counter", "attribution", "assessment"}
        expected = required.get(key)
        if expected is None:
            observed = _clock(row.get("observation"))
            if (not MANUAL_MOVE_ID.fullmatch(key) or row.get("session") not in SESSIONS
                    or observed is None or not floor <= observed <= cutoff
                    or not _text(row.get("label")) or not _text(row.get("comparison"))
                    or not _number(row.get("change_pct"))):
                raise ValueError(f"额外异动 {key} 须有可核对的标的、观察时间、盘口和涨跌基准")
            fields |= {"label", "comparison", "change_pct"}
        elif any(row.get(field) != expected[field] for field in ("session", "observation")):
            raise ValueError(f"异动 {key} 必须对应候选报价时段和原观察时间")
        price_opened = _checks(row.get("price"))
        prices = {source["url"] for source in row["price"]}
        if expected and not set(expected["source_urls"]).issubset(prices):
            raise ValueError(f"异动 {key} 必须核对候选行情及可用的比较出处")
        primary = _checks(row.get("primary"))
        counter = _checks(row.get("counter"))
        primary_urls = {_coverage_source(source["url"]) for source in row["primary"]}
        counter_urls = {_coverage_source(source["url"]) for source in row["counter"]}
        if not (counter_urls - primary_urls) or not _text(row.get("assessment")):
            raise ValueError(f"异动 {key} 需要单独反证核查和有内容的归因说明")
        if row.get("attribution") == "supported":
            proof = _claim(row.get("proof"), claims, {"inference"})
            known = _clock(row.get("known_at"))
            observed = _observed_clock(row.get("observation"))
            if (not price_opened or not ({_coverage_source(url) for url in counter} - primary_urls)
                    or not proof or proof[2] not in primary
                    or _coverage_source(proof[2]) in {_coverage_source(url) for url in prices}
                    or known is None or observed is None or known > min(observed, cutoff)):
                raise ValueError(f"异动 {key} 有条件归因须有截点前原件，且不晚于报价观察。同时须有已核反证及候选推论")
            indexed_clocks = source_clocks.get(_coverage_source(proof[2]))
            if indexed_clocks != {known}:
                raise ValueError(f"异动 {key} 的已知时点与候选绑定的实际收件不符")
            fields |= {"proof", "known_at"}
        elif row.get("attribution") == "uncertain":
            if not price_opened or not (primary or counter):
                if not has_backfill(row.get("backfill")):
                    raise ValueError(f"异动 {key} 的关键原始数据暂缺时须绑定未来复查")
                fields.add("backfill")
        else:
            raise ValueError(f"异动 {key} 归因状态无效")
        if set(row) != fields:
            raise ValueError(f"异动 {key} 的回执字段与归因状态不匹配")
    if missing := required.keys() - seen:
        raise ValueError(f"发前新闻回执遗漏异动原件核查：{', '.join(sorted(missing))}")

"""Point-in-time news coverage and market-move checks for the editorial review receipt."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from math import isfinite
import re
from zoneinfo import ZoneInfo

if __package__:
    from .quote_sessions import quote_timestamp
    from .source_links import is_https_source
else:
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


def _number(value):
    return type(value) in (float, int) and isfinite(value)


def _text(value):
    return isinstance(value, str) and sum(char.isalnum() for char in value) >= 8


def _url(value):
    return is_https_source(value, published_source=True, direct=True)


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


def market_moves(state, gold, sectors, calendar):
    """Select recent observations already in the candidate based on asset-specific thresholds."""
    cutoff = _clock(state.get("as_of_cst"))
    if cutoff is None:
        raise ValueError("新闻审查需要带时区的权益截点")
    rows = {}

    def select(row, group, kind, default_session, now):
        move = row.get("change_pct")
        code, source = row.get("code"), row.get("source_url")
        if not isinstance(code, str) or not code or not _number(move) or abs(move) < MOVE_THRESHOLDS[kind]:
            return
        observed = row.get("as_of") or row.get("observation_date")
        stamped_day = ISO_DAY.search(observed) if isinstance(observed, str) else None
        day = row.get("observation_date") or (stamped_day[0] if stamped_day else None)
        if not _recent_day(day, now):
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
            select(row, market, kind, "close", local_cutoff)
        for row in (sectors.get("markets", {}).get(market) or {}).get("sectors", ()):
            select(row, market + "_sector", "sector", "close", local_cutoff)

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
    covered = set()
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
            fields |= {"proof", "known_at"}
        elif status == "no_change":
            if not opened:
                raise ValueError(f"新闻主题 {topic} 原始来源均失败时不得填无新增")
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
        primary_urls = {source["url"] for source in row["primary"]}
        counter_urls = {source["url"] for source in row["counter"]}
        if not (counter_urls - primary_urls) or not _text(row.get("assessment")):
            raise ValueError(f"异动 {key} 需要单独反证核查和有内容的归因说明")
        if row.get("attribution") == "supported":
            proof = _claim(row.get("proof"), claims, {"inference"})
            known = _clock(row.get("known_at"))
            if (not price_opened or not (counter - primary_urls) or not proof or proof[2] not in primary - prices
                    or known is None or known > cutoff):
                raise ValueError(f"异动 {key} 有条件归因须有截点前原件、已核反证及候选推论")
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

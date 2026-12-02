"""Point-in-time closing prices and same-date NAV evidence for satellite funds."""

from __future__ import annotations

import math
import re
from urllib.parse import parse_qs, unquote, urlsplit

if "." in __package__:
    from ..fund_observations import dated_stamp, fund_source_publisher, fund_source_receipts, positive, premium_observation
    from ..quote_sessions import valid_iso_date
else:
    from fund_observations import dated_stamp, fund_source_publisher, fund_source_receipts, positive, premium_observation
    from quote_sessions import valid_iso_date

VENUES = {
    "境内QDII": ("a-share", "CNY"),
    "离岸美股": ("us-stock", "USD"),
    "爱尔兰UCITS": ("uk-stock", "USD"),
    "离岸港交所": ("hk-stock", "HKD"),
}
PRODUCT_IDS = {"IEMG": "244050", "SWDA": "251882", "VWRA": "9679"}


def _identified_official_receipt(fund, source, venue):
    host = source["host"]
    allowed = {
        "a-share": ("sse.com.cn", "szse.cn"),
        "us-stock": ("vanguard.com", "ishares.com", "blackrock.com"),
        "uk-stock": ("vanguard.co.uk", "vanguard.com", "ishares.com", "blackrock.com"),
        "hk-stock": ("hkex.com.hk", "hkexnews.hk"),
    }[venue]
    if not any(host == base or host.endswith("." + base) for base in allowed):
        return False
    code = str(fund.get("code") or fund.get("ticker") or "")
    if not code:
        return False
    endpoint = urlsplit(source["url"])
    identifiers = {code.upper(), PRODUCT_IDS.get(code, code)}
    query = parse_qs(endpoint.query)
    named = {value.upper() for key, values in query.items() if key.lower() in {"fundcode", "symbol", "ticker"}
             for value in values}
    return bool(named & identifiers) or any(
        re.search(rf"(?<![\w]){re.escape(identifier)}(?![\w])", unquote(endpoint.path), re.I) for identifier in identifiers
    )


def _successful_receipts(sources, cutoff, *, not_before=None):
    return fund_source_receipts(
        [row for row in sources if isinstance(row, dict) and not (row.get("issue") or row.get("error"))],
        cutoff, not_before=not_before,
    )


def _visible_close(record, horizon, venue, currency, closed_by):
    received = dated_stamp(record.get("quote_received_at"))
    day = record.get("day")
    if (not positive(record.get("close")) or record.get("currency") != currency
            or record.get("quality") != "双渠道收盘相符" or not received or received > horizon
            or not closed_by(day, venue, received)):
        return []
    receipts = _successful_receipts(record.get("price_sources") or (), received)
    visible = [source for source in receipts if closed_by(day, venue, dated_stamp(source["received_at"]))]
    return visible if len({fund_source_publisher(source["url"]) for source in visible}) >= 2 else []


def verified_snapshot(fund, record, cutoff, closed_by, *, inventory_captured_at=None):
    """Expose actual close/NAV and explicitly separate less complete references."""
    clock = dated_stamp(cutoff)
    channel = str(fund.get("channel") or record.get("channel") or "")
    if clock is None or channel not in VENUES:
        return {}
    venue, currency = VENUES[channel]
    inventory_clock = dated_stamp(inventory_captured_at)
    price_receipts = _visible_close(record, min(clock, inventory_clock), venue, currency, closed_by) if inventory_clock else []
    close = record["close"] if price_receipts else None
    day = record.get("day") if price_receipts else None
    nav_day = record.get("last_nav_date")
    nav = record.get("nav")
    official_nav = []
    if positive(nav) and day and valid_iso_date(nav_day) == nav_day and nav_day <= day:
        sources = _successful_receipts(record.get("nav_sources") or (), min(clock, inventory_clock))
        official_nav = [source for source in sources if _identified_official_receipt(fund, source, venue)
                        and closed_by(nav_day, venue, dated_stamp(source["received_at"]))]
    observation = premium_observation(record, day, inventory_clock.isoformat()) if inventory_clock else None
    observation_clock = min(clock, inventory_clock) if observation else clock
    if not observation:
        observation = premium_observation(fund, day, cutoff)
    paired = None
    indicative = None
    if observation and close is not None and math.isclose(observation["close"], close, rel_tol=0, abs_tol=0.0005):
        at = dated_stamp(observation["observed_at"])
        sources = _successful_receipts([{
            "url": observation.get("source_url") or observation.get("url"),
            "received_at": observation.get("received_at"),
            "response_sha256": observation.get("response_sha256"),
            "issue": observation.get("issue"), "error": observation.get("error"),
        }], observation_clock, not_before=at)
        issuer_pair = (observation.get("source_kind") in {"issuer", "exchange"} and observation.get("currency") == currency
                       and closed_by(day, venue, at)
                       and any(_identified_official_receipt(fund, source, venue) for source in sources))
        if issuer_pair:
            paired = observation
        else:
            indicative = observation
    same_day = bool(official_nav and nav_day == day)
    return {
        "close": close, "close_date": day, "price_receipts": price_receipts,
        "close_received_at": record.get("quote_received_at") if price_receipts else None,
        "nav_live": nav if same_day else None,
        "deviation_pct_live": 100 * (close / nav - 1) if same_day else None,
        "nav_fallback": nav if official_nav else None, "nav_date": nav_day if official_nav else None,
        "nav_receipts": official_nav,
        "nav_anchor_source": "official_dated_nav" if official_nav else "unavailable",
        "iopv_observation": paired, "indicative_iopv": indicative,
    }

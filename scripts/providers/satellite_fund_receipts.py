"""Point-in-time closing prices and same-date NAV evidence for satellite funds."""

from __future__ import annotations

import math

if "." in __package__:
    from ..fund_observations import dated_stamp, fund_close_receipts, fund_nav_receipts, fund_source_publisher, latest_official_reference, positive, premium_observation
    from ..quote_sessions import valid_iso_date
else:
    from fund_observations import dated_stamp, fund_close_receipts, fund_nav_receipts, fund_source_publisher, latest_official_reference, positive, premium_observation
    from quote_sessions import valid_iso_date

VENUES = {
    "境内QDII": ("a-share", "CNY"),
    "离岸美股": ("us-stock", "USD"),
    "爱尔兰UCITS": ("uk-stock", "USD"),
    "离岸港交所": ("hk-stock", "HKD"),
}


def _visible_close(record, horizon, venue, currency, closed_by):
    received = dated_stamp(record.get("quote_received_at"))
    day = record.get("day")
    if (not positive(record.get("close")) or record.get("currency") != currency
            or record.get("quality") != "双渠道收盘相符" or not received or received > horizon
            or not closed_by(day, venue, received)):
        return []
    receipts = fund_close_receipts(record, received)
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
    if record and (fund.get("code") != record.get("code") or channel != record.get("channel")):
        return {}
    price_receipts = _visible_close(record, min(clock, inventory_clock), venue, currency, closed_by) if inventory_clock else []
    close = record["close"] if price_receipts else None
    day = record.get("day") if price_receipts else None
    nav_day = record.get("last_nav_date")
    nav = record.get("nav")
    official_nav = []
    if positive(nav) and day and valid_iso_date(nav_day) == day:
        horizon = min(clock, inventory_clock)
        official_nav = [source for source in fund_nav_receipts(record, horizon)
                        if closed_by(nav_day, venue, dated_stamp(source["received_at"]))]
    observation = premium_observation(record, day, min(clock, inventory_clock).isoformat()) if inventory_clock else None
    if observation is None:
        observation = premium_observation(fund, day, cutoff)
    indicative = None
    if observation and close is not None and math.isclose(observation["close"], close, rel_tol=0, abs_tol=0.0005):
        indicative = observation
    same_day = bool(official_nav and nav_day == day)
    reference = latest_official_reference(record, min(clock, inventory_clock)) if inventory_clock else None
    if reference and reference["day"] >= (day or record.get("day") or ""):
        reference = None
    return {
        "close": close, "close_date": day, "price_receipts": price_receipts,
        "close_received_at": record.get("quote_received_at") if price_receipts else None,
        "nav_live": nav if same_day else None,
        "deviation_pct_live": 100 * (close / nav - 1) if same_day else None,
        "nav_fallback": nav if official_nav else reference["value"] if reference else None,
        "nav_date": nav_day if official_nav else reference["day"] if reference else None,
        "nav_receipts": official_nav,
        "latest_official_reference": reference,
        "nav_anchor_source": "official_dated_nav" if official_nav else "official_prior_nav_reference" if reference else "unavailable",
        "iopv_observation": None, "indicative_iopv": indicative,
    }

"""Shared CST session clock, trading-day horizon, and settlement helpers for v1/v2 equity trials.

Zero third-party dependencies; 100% Python 3.12+ standard library.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .time_cst import CST, UTC

if __package__ and "." in __package__:
    from .. import equity_trial_clock, quote_sessions
else:  # pragma: no cover - script-dir top-level import
    import equity_trial_clock
    import quote_sessions

# Core cash equity exchange zones (preserved for v1 archive & v2 compatibility).
ZONES: dict[str, str] = {
    "a-share": "Asia/Shanghai",
    "hk-stock": "Asia/Hong_Kong",
    "us-stock": "America/New_York",
}

# Cash exchanges' first order, ATS pre-market, or block window, local time
# (`at < limit` strictly requires registration before the window opens, e.g. <=07:59:59).
# European composite venues retain the restrictive midnight rule. A named version
# preserves the stricter midnight deadline used by the first sealed batches.
CLOCK_VERSION: int = 2
EARLY_WINDOWS: dict[str, tuple[time, str]] = {
    "jp-stock": (
        time(8),
        "https://www.jpx.co.jp/english/equities/trading/domestic/01.html",
    ),
    # Covers both KRX pre-hours (08:00 KST) and Nextrade ATS pre-market (08:00 KST, FSC 2025-03-04).
    "kr-stock": (
        time(8),
        "https://www.fsc.go.kr/eng/pr010101/83967",
    ),
    "tw-stock": (time(8), "https://www.twse.com.tw/en/products/system/trading.html"),
    "in-stock": (
        time(8, 45),
        "https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_FAQs_on_Block_Deal.pdf",
    ),
}


def stamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp requiring an explicit timezone offset."""
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("时间戳必须有时区")
    return result


def to_cst(value: str | datetime) -> datetime:
    """Convert an aware datetime or ISO-8601 string into Beijing CST (UTC+8)."""
    dt = stamp(value) if isinstance(value, str) else value
    if dt.utcoffset() is None:
        raise ValueError("时间戳必须有时区")
    return dt.astimezone(CST)


def next_session(market: str, base: str, rules: Any) -> str:
    """Find the next valid cash trading session ISO date strictly after `base`."""
    current = date.fromisoformat(base)
    for _ in range(20):
        current += timedelta(days=1)
        day = current.isoformat()
        if quote_sessions.closing_quote_available(day, market, day, rules):
            return day
    raise ValueError("未找到下一交易日")


def planned_sessions(market: str, origin: str, horizon: int, rules: Any) -> list[str]:
    """Return `[origin, session_1, ..., session_horizon]` for a trading-day horizon."""
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon < 0:
        raise ValueError("期限必须是非负整数")
    days = [origin]
    for _ in range(horizon):
        days.append(next_session(market, days[-1], rules))
    return days


def settlement_date(market: str, origin: str, horizon: int, rules: Any) -> str:
    """Return the settlement session ISO date `horizon` trading sessions after `origin`."""
    return planned_sessions(market, origin, horizon, rules)[-1]


def planned_close(market: str, target: str, rules: Any) -> datetime:
    """Return the exact exchange-local closing datetime for `target`, honoring declared half-days."""
    day = date.fromisoformat(target)
    zone = ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0])
    ordinary = quote_sessions.regular_close_for_day(market, day)
    declared_half_day = quote_sessions.HALF_DAY_CLOSES.get(market, ordinary)
    for clock in sorted({ordinary, declared_half_day}):
        close = datetime.combine(day, clock, zone)
        if quote_sessions.closing_quote_available(target, market, close.isoformat(), rules):
            return close
    raise ValueError("登记目标交易日没有可核的收盘时点")


def issue_deadline(market: str, day: str) -> datetime:
    """Return pre-open registration deadline for a core cash equity session."""
    # Asian exchanges begin price discovery in opening auctions before 09:30.
    cutoff = {"a-share": time(9, 15), "hk-stock": time(9), "us-stock": time(9, 30)}[
        market
    ]
    return datetime.combine(date.fromisoformat(day), cutoff, ZoneInfo(ZONES[market]))


def settled_at(market: str, target_date: str, at: datetime, rules_or_calendar: Any) -> bool:
    """Return True iff `target_date`'s closing quote for `market` is available at `at`."""
    rules = (
        rules_or_calendar["rules"]
        if isinstance(rules_or_calendar, dict)
        else rules_or_calendar
    )
    return quote_sessions.closing_quote_available(
        target_date, market, at.isoformat(), rules
    )


def deadline(
    market: str,
    origin: str,
    rules: Any,
    clock_version: int = CLOCK_VERSION,
) -> datetime:
    """Return the pre-open registration deadline for `market` after `origin` under `clock_version`."""
    if clock_version not in (1, 2, equity_trial_clock.STRICT_US_CLOCK_VERSION):
        raise ValueError("未知登记时钟版本")
    first = next_session(market, origin, rules)
    if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION:
        if market != "us-stock":
            raise ValueError("美股严格登记时钟不能用于其他市场")
        return equity_trial_clock.strict_us_deadline(first)
    if market in ZONES:
        return issue_deadline(market, first)
    local = (
        EARLY_WINDOWS.get(market, (time.min, None))[0]
        if clock_version == 2
        else time.min
    )
    return datetime.combine(
        date.fromisoformat(first),
        local,
        ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0]),
    )


def registration_clock(market: str, origin: str, registered_at: datetime, rules: Any) -> int:
    """Choose the applicable registration clock version when recording a batch; preserve on replay."""
    strict = equity_trial_clock.STRICT_US_CLOCK_VERSION
    if market == "us-stock" and registered_at < deadline(market, origin, rules, strict):
        return strict
    return CLOCK_VERSION


__all__ = [
    "CLOCK_VERSION",
    "CST",
    "EARLY_WINDOWS",
    "UTC",
    "ZONES",
    "deadline",
    "issue_deadline",
    "next_session",
    "planned_close",
    "planned_sessions",
    "registration_clock",
    "settled_at",
    "settlement_date",
    "stamp",
    "to_cst",
]

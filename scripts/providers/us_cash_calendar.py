"""NYSE Group cash calendar published before the frozen U.S. observations."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

if "." in __package__:
    from ..quote_sessions import closing_quote_available
else:
    from quote_sessions import closing_quote_available


CALENDAR_NOTICE = {
    "published_date": "2024-11-08",
    "source_url": (
        "https://ir.theice.com/press/news-details/2024/"
        "NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx"
    ),
}
CALENDAR_NOTICE_2024 = {
    "published_date": "2023-11-10",
    "source_url": (
        "https://ir.theice.com/press/news-details/2023/"
        "NYSE-Group-Announces-2024-2025-and-2026-Holiday-and-Early-Closings-Calendar/default.aspx"
    ),
}
MOURNING_NOTICE = {
    "published_date": "2024-12-30",
    "source_url": (
        "https://ir.theice.com/press/news-details/2024/"
        "The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-"
        "Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx"
    ),
}
CLOSED_DATES = {
    2024: (
        "2024-01-01", "2024-01-15", "2024-02-19", "2024-03-29", "2024-05-27",
        "2024-06-19", "2024-07-04", "2024-09-02", "2024-11-28", "2024-12-25",
    ),
    2025: (
        "2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26",
        "2025-06-19", "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25",
    ),
    2026: (
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    ),
    2027: (
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    ),
}
HALF_DAYS = {
    2024: ("2024-07-03", "2024-11-29", "2024-12-24"),
    2025: ("2025-07-03", "2025-11-28", "2025-12-24"),
    2026: ("2026-11-27", "2026-12-24"),
    2027: ("2027-11-26",),
}
NEW_YORK = ZoneInfo("America/New_York")


def completed_sessions(start, end, observation_cutoff, *, close_delay_minutes=0):
    """Enumerate officially scheduled cash closes. NAV publication can occur later."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    iso_cutoff = observation_cutoff[:-1] + "+00:00" if isinstance(observation_cutoff, str) and observation_cutoff.endswith("Z") else observation_cutoff
    cutoff = datetime.fromisoformat(iso_cutoff)
    if first > last or cutoff.utcoffset() is None:
        raise ValueError("美股交易日范围无效或截点没有时区")
    known_by = cutoff.astimezone(NEW_YORK).date().isoformat()
    years = list(range(first.year, last.year + 1))
    if any(year not in CLOSED_DATES for year in years):
        raise ValueError("截点前缺少可核对的美股现金交易日历")
    notices = []
    if 2024 in years:
        notices.append(CALENDAR_NOTICE_2024)
    if last.year > 2024:
        notices.append(CALENDAR_NOTICE)
    if start <= "2025-01-09" <= end:
        notices.append(MOURNING_NOTICE)
    if any(notice["published_date"] >= known_by for notice in notices):
        raise ValueError("截点前缺少可核对的美股现金交易日历")
    rules = [
        {"type": classification, "date_cst": day, "markets_affected": ["us_stock"]}
        for classification, calendar in (("full_holiday", CLOSED_DATES), ("half_day", HALF_DAYS))
        for year in years for day in calendar[year]
    ]
    session_days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    return [
        day for day in session_days
        if closing_quote_available(day, "us-stock", observation_cutoff, rules,
                                   close_delay_minutes=close_delay_minutes, published_calendars=False)
    ], [dict(notice) for notice in notices]

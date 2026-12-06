"""Source calendars used when validating gaps in dated observations."""

from datetime import date, timedelta
from functools import cache


@cache
def _gregorian_easter(year: int) -> date:
    """Gregorian computus (Meeus/Jones/Butcher)."""
    cycle = year % 19
    century, remainder = divmod(year, 100)
    epact = (19 * cycle + century - century // 4 - (century - (century + 8) // 25 + 1) // 3 + 15) % 30
    offset = (32 + 2 * (century % 4) + 2 * (remainder // 4) - epact - remainder % 4) % 7
    correction = (cycle + 11 * epact + 22 * offset) // 451
    month, day = divmod(epact + offset - 7 * correction + 114, 31)
    return date(year, month, day + 1)


def target_open(day: date) -> bool:
    """TARGET closing days since 2002. ECB calendars distinguish these from ECB office holidays."""
    if day.year < 2002:
        raise ValueError("TARGET closing-day rules are defined here from 2002")
    easter = _gregorian_easter(day.year)
    return (day.weekday() < 5 and (day.month, day.day) not in {(1, 1), (5, 1), (12, 25), (12, 26)}
            and day not in {easter - timedelta(days=2), easter + timedelta(days=1)})


# Published JPX cash-market closures, including substitute holidays and year-end.
# https://www.jpx.co.jp/english/corporate/about-jpx/calendar/index.html
JPX_CLOSED = {
    year: frozenset(date.fromisoformat(f"{year}-{md}") for md in dates.split())
    for year, dates in {
        2026: "01-01 01-02 01-03 01-12 02-11 02-23 03-20 04-29 05-03 05-04 05-05 05-06 07-20 08-11 09-21 09-22 09-23 10-12 11-03 11-23 12-31",
        2027: "01-01 01-02 01-03 01-11 02-11 02-23 03-21 03-22 04-29 05-03 05-04 05-05 07-19 08-11 09-20 09-23 10-11 11-03 11-23 12-31",
    }.items()
}

# Mainland exchange cash closures in SSE notice 2025-45 and the corresponding SZSE calendar.
# https://www.sse.com.cn/disclosure/dealinstruc/closed/
MAINLAND_CLOSURES_2026 = frozenset(
    "2026-" + md for md in (
        "01-01 01-02 02-16 02-17 02-18 02-19 02-20 02-23 04-06 05-01 05-04 05-05 06-19 "
        "09-25 10-01 10-02 10-05 10-06 10-07"
    ).split()
)

MAINLAND_CASH_CLOSURES = {
    # SSE notice 2024-38, https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml
    2025: frozenset(
        "2025-" + month_day for month_day in (
            "01-01 01-28 01-29 01-30 01-31 02-03 02-04 04-04 05-01 05-02 05-05 "
            "06-02 10-01 10-02 10-03 10-06 10-07 10-08"
        ).split()
    ),
    2026: MAINLAND_CLOSURES_2026,
}


# Exchange-specific dates from STOXX's published per-exchange 2026 calendar.
# https://www.stoxx.com/documents/stoxxnet/Documents/Resources/Methodology/Dissemination/Realtime_Data/dissemination_calendar_2026.csv
# NSE cash circular CMTR71775 plus CMTR72260 (the Maharashtra election).
# JPX and the pan-European index use their own dissemination calendars.
MARKET_CLOSURES_2026 = {
    market: frozenset(date.fromisoformat("2026-" + md) for md in dates.split())
    for market, dates in {
        "de-stock": "01-01 04-03 04-06 05-01 12-24 12-25 12-31",
        "fr-stock": "01-01 04-03 04-06 05-01 12-25",
        "euro-stock": "01-01 04-03 04-06 12-25",
        "uk-stock": "01-01 04-03 04-06 05-04 05-25 08-31 12-25 12-28",
        "tw-stock": "01-01 02-12 02-13 02-16 02-17 02-18 02-19 02-20 02-27 04-03 04-06 05-01 06-19 09-25 09-28 10-09 10-23 10-26 12-25",
        "kr-stock": "01-01 02-16 02-17 02-18 03-02 05-01 05-05 05-25 06-03 07-17 08-17 09-24 09-25 10-05 10-09 12-25 12-31",
        "in-stock": "01-15 01-26 03-03 03-26 03-31 04-03 04-14 05-01 05-28 06-26 09-14 10-02 10-20 11-10 11-24 12-25",
    }.items()
}

# NYSE Group scheduled cash-market full closures and 13:00 ET early closes (2024–2027).
US_CLOSED_DATES: dict[int, frozenset[str]] = {
    2024: frozenset((
        "2024-01-01", "2024-01-15", "2024-02-19", "2024-03-29", "2024-05-27",
        "2024-06-19", "2024-07-04", "2024-09-02", "2024-11-28", "2024-12-25",
    )),
    2025: frozenset((
        "2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26",
        "2025-06-19", "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25",
    )),
    2026: frozenset((
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    )),
    2027: frozenset((
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    )),
}
US_HALF_DAYS: frozenset[str] = frozenset((
    "2024-07-03", "2024-11-29", "2024-12-24",
    "2025-07-03", "2025-11-28", "2025-12-24",
    "2026-11-27", "2026-12-24", "2027-11-26",
))

# HKEX SEHK scheduled cash-market full closures and 12:10 HKT half-day closes (2025–2026).
HK_CLOSED_DATES: dict[int, frozenset[str]] = {
    2025: frozenset((
        "2025-01-01", "2025-01-29", "2025-01-30", "2025-01-31", "2025-04-04", "2025-04-18",
        "2025-04-21", "2025-05-01", "2025-05-05", "2025-07-01", "2025-10-01", "2025-10-07",
        "2025-10-29", "2025-12-25", "2025-12-26",
    )),
    2026: frozenset((
        "2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03", "2026-04-06",
        "2026-04-07", "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01", "2026-10-01",
        "2026-10-19", "2026-12-25",
    )),
}
HK_HALF_DAYS: frozenset[str] = frozenset((
    "2025-01-28", "2025-12-24", "2025-12-31",
    "2026-02-16", "2026-12-24", "2026-12-31",
))

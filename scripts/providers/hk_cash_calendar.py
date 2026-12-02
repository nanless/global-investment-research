"""Dated HKEX cash-market circulars used by the frozen Hong Kong price replay."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


CIRCULAR_ROOT = (
    "https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/"
    "Participant-and-Members-Circulars/SEHK/"
)
# Full holidays exclude weekends. The half days are trading sessions, even
# though the circulars designate them non-settlement days.
CIRCULARS = {
    2025: {
        "published_date": "2024-05-17",
        "source_url": CIRCULAR_ROOT + "2024/ce_SEHK_CT_063_2024.pdf",
        "source_sha256": "517377ccb83466229d20d262dc8e1acfa168036e58cc4c0edc9d3b60ebc38980",
        "closed_dates": (
            "2025-01-01", "2025-01-29", "2025-01-30", "2025-01-31", "2025-04-04", "2025-04-18",
            "2025-04-21", "2025-05-01", "2025-05-05", "2025-07-01", "2025-10-01", "2025-10-07",
            "2025-10-29", "2025-12-25", "2025-12-26",
        ),
        "half_days": ("2025-01-28", "2025-12-24", "2025-12-31"),
    },
    2026: {
        "published_date": "2025-06-02",
        "source_url": CIRCULAR_ROOT + "2025/ce_SEHK_CT_075_2025.pdf",
        "source_sha256": "783afe4db4e8e410bfd016cc2e212287691377b5d0680a8bc83d6e30bc469819",
        "closed_dates": (
            "2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03", "2026-04-06",
            "2026-04-07", "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01", "2026-10-01",
            "2026-10-19", "2026-12-25",
        ),
        "half_days": ("2026-02-16", "2026-12-24", "2026-12-31"),
    },
}
HONG_KONG = ZoneInfo("Asia/Hong_Kong")


def completed_sessions(start, end, observation_cutoff):
    """Check official planned sessions and the end of the closing auction for date-only bars."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    cutoff = datetime.fromisoformat(observation_cutoff)
    if first > last or cutoff.utcoffset() is None:
        raise ValueError("港股交易日范围无效或截点没有时区")
    known_by = cutoff.astimezone(HONG_KONG).date().isoformat()
    references = []
    for year in range(first.year, last.year + 1):
        entry = CIRCULARS.get(year)
        if entry is None or entry["published_date"] >= known_by:
            raise ValueError(f"截点前缺少可核对的 {year} 港交所证券交易日历")
        references.append({"year": year, **{key: entry[key] for key in ("published_date", "source_url", "source_sha256")}})
    sessions = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        entry = CIRCULARS[day.year]
        text = day.isoformat()
        if day.weekday() >= 5 or text in entry["closed_dates"]:
            continue
        close = time(12, 10) if text in entry["half_days"] else time(16, 10)
        if datetime.combine(day, close, HONG_KONG) <= cutoff:
            sessions.append(text)
    return sessions, references

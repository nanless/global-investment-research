"""Canonical timezone, edition-ID, and time-window utilities."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")
HK = ZoneInfo("Asia/Hong_Kong")
LONDON = ZoneInfo("Europe/London")
UTC = timezone.utc

EDITION_REVISION_PATTERN = r"(?:_r([2-9]|[1-9]\d+))?"
EDITION_ID_RE = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_(0730|1130|1800){EDITION_REVISION_PATTERN}$")
FLEXIBLE_SLOT_EDITION_ID_RE = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_(\d{{4}}){EDITION_REVISION_PATTERN}$")


def now_cst() -> datetime:
    return datetime.now(CST)


def now_cst_iso(*, timespec: str = "seconds") -> str:
    return now_cst().isoformat(timespec=timespec)


def parse_iso_aware(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp and require explicit timezone offset."""
    dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must include explicit timezone: {raw!r}")
    return dt


def parse_edition_id(edition_id: str) -> tuple[date, int, int]:
    """Parse `YYYY-MM-DD_HHMM[_rN]` into `(date, hhmm_int, revision_int)`."""
    m = EDITION_ID_RE.fullmatch(edition_id.strip())
    if not m:
        raise ValueError(f"Invalid edition_id: {edition_id!r}")
    return date.fromisoformat(m[1]), int(m[2]), int(m[3] or 1)


def edition_window(edition_id: str) -> tuple[datetime, datetime]:
    """Return the unified CST scheduling window `[-5 minutes, +6 hours]`."""
    day, hhmm, _ = parse_edition_id(edition_id)
    slot = datetime(day.year, day.month, day.day, hhmm // 100, hhmm % 100, tzinfo=CST)
    return slot - timedelta(minutes=5), slot + timedelta(hours=6)

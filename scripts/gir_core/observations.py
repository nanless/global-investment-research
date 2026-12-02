"""Point-in-time comparisons shared by data collection and market displays."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from math import isfinite


def _timestamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.utcoffset() is not None else None


def available_by(cutoff, *, observed_at=None, published_at=None, received_at=None):
    """Test known instants. A date-only label cannot establish availability."""
    end = _timestamp(cutoff)
    if end is None or (received_at is None and published_at is None):
        return False
    for value in (observed_at, published_at, received_at):
        if value is not None:
            stamp = _timestamp(value)
            if stamp is None or stamp > end:
                return False
    return True


def prior_session_close(bars, quote_day, *, sessions=3, is_session=None):
    """Return the prior session's (ISO date, close) only for a complete window."""
    try:
        current = date.fromisoformat(quote_day) if isinstance(quote_day, str) else quote_day
    except ValueError:
        return None
    if type(current) is not date or type(sessions) is not int or sessions < 1:
        return None
    is_session = is_session or (lambda day: day.weekday() < 5)
    if not is_session(current):
        return None
    points = {}
    for bar in bars:
        if isinstance(bar, (tuple, list)) and len(bar) >= 5:
            price = bar[4]
            if type(price) in (int, float) and isfinite(price) and price > 0:
                points[bar[0]] = price
    if not points:
        return None
    oldest = min(points)
    seen = 0
    while seen < sessions:
        current -= timedelta(days=1)
        label = current.isoformat()
        if label < oldest:
            return None
        if is_session(current):
            if label not in points:
                return None
            seen += 1
    return label, float(points[label])

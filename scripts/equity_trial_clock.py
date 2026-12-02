"""Versioned U.S. registration threshold and reader labels for forward trials."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


STRICT_US_CLOCK_VERSION = 3
US_CLOCK_STRICT = "before_overnight_threshold"
US_CLOCK_REGULAR = "before_regular_open"
BLUE_OCEAN_HOURS = "https://my.blueocean-tech.io/faq/how-does-blue-oceanats-operate"
US_CLOCK_LABELS = {
    US_CLOCK_STRICT: "严格截止前",
    US_CLOCK_REGULAR: "常规开盘前",
}


def strict_us_deadline(session):
    """Use the previous New York evening, as a bound rather than a security-availability claim."""
    previous = date.fromisoformat(session) - timedelta(days=1)
    return datetime.combine(previous, time(20), ZoneInfo("America/New_York"))


def us_issue_window(batch):
    if batch["market"] != "us-stock":
        return ""
    return US_CLOCK_STRICT if batch.get("clock_version") == STRICT_US_CLOCK_VERSION else US_CLOCK_REGULAR

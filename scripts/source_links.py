"""HTTPS citation checks shared by publishing, editorial lint and the portal."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit


POLICY_EVENT_AUDIT_START = "2026-11-30_0730"
_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_CLOCK_TOKEN = re.compile(r"(?<![\d:])\d+(?::\d+)+(?![\d:])")
_LOCAL_CLOCK_TOKEN = re.compile(r"(?<!\d)(\d+)\s*(?:时|点)\s*(?:(\d+)\s*分)?")


def valid_policy_event_window(value: object, *, spans_days: bool) -> bool:
    """Allow a time to be unconfirmed, while rejecting invalid or backwards clock ranges."""
    if not isinstance(value, str) or not value.strip() or _CLOCK.fullmatch(value.strip()):
        return False
    clocks = _CLOCK_TOKEN.findall(value)
    if any(not _CLOCK.fullmatch(clock) for clock in clocks):
        return False
    if any(int(hour) > 23 or (minute and int(minute) > 59) for hour, minute in _LOCAL_CLOCK_TOKEN.findall(value)):
        return False
    return spans_days or clocks == sorted(clocks)


def is_yahoo_hk_quote_reference(field_path: str, value: str) -> bool:
    """Yahoo uses four digits in the source endpoint for Hong Kong closing prices."""
    return field_path.endswith(".source_url") and bool(re.fullmatch(
        r"https://query[12]\.finance\.yahoo\.com/v8/finance/chart/[0-9]{4}\.HK(?:\?[^\s#]+)?", value
    ))


def is_https_source(value: object, *, published_source: bool = False, direct: bool = False) -> bool:
    if not isinstance(value, str) or not value or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\" for char in value
    ) or re.search(r"%(?![0-9a-fA-F]{2})", value):
        return False
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https" or parsed.username is not None or port == 0
        or "." not in host or not any(char.isalpha() for char in host)
        or any(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None for label in host.split("."))
        or (direct and not (parsed.path.strip("/") or parsed.query))
    ):
        return False
    if not published_source:
        return True
    return (
        port in (None, 443)
        and not host.endswith((".invalid", ".example", ".test", ".localhost", ".local", ".internal"))
        and re.search(r"(?:^|\.)example\.(?:com|net|org)$", host) is None
    )


def is_policy_event_source(value: object) -> bool:
    """Require an event announcement or schedule, including meaningful query-only routes."""
    if not is_https_source(value, published_source=True, direct=True):
        return False
    url = urlsplit(value)
    page = url.path.strip("/").lower()
    if page and not re.fullmatch(r"(?:index|default|home)(?:\.[a-z0-9]+)?", page):
        return True
    return any(
        key.lower() not in {"fbclid", "gclid", "ref", "source", "sc_lang", "lang"}
        and not key.lower().startswith("utm_")
        and any(entry.strip() for entry in values)
        for key, values in parse_qs(url.query, keep_blank_values=True).items()
    )


def is_sse_daily_quote(value: object, code: object) -> bool:
    """Match a single row on the official Shanghai daily quote feed."""
    if not isinstance(code, str) or re.fullmatch(r"6[0-9]{5}", code) is None:
        return False
    if not is_https_source(value, direct=True):
        return False
    url = urlsplit(value)
    if (
        url.hostname != "yunhq.sse.com.cn" or url.port != 32042
        or url.path != f"/v1/sh1/dayk/{code}" or url.fragment
    ):
        return False
    query = parse_qs(url.query, keep_blank_values=True)
    if query.keys() != {"select", "begin", "end"} or any(len(values) != 1 for values in query.values()):
        return False
    begin, end = query["begin"][0], query["end"][0]
    return (
        query["select"][0] in {"date,close", "date,open,high,low,close,volume,amount"}
        and re.fullmatch(r"[0-9]{1,6}", begin) is not None
        and re.fullmatch(r"[0-9]{1,6}", end) is not None
        and int(end) == int(begin) + 1
    )


def policy_extra_source_error(brief: dict) -> str | None:
    if "source_urls" not in brief:
        return None
    sources = brief["source_urls"]
    if not isinstance(sources, list) or not sources or not all(
        is_https_source(url, published_source=True, direct=True) for url in sources
    ):
        return "invalid"
    if brief.get("source_url") in sources or len(set(sources)) != len(sources):
        return "duplicate"
    return None


def policy_brief_links(brief: dict) -> list[str]:
    """Return usable links for a brief, suppressing malformed or repeated entries."""
    extra = brief.get("source_urls")
    main = brief.get("source_url")
    links = [main] if is_https_source(main, published_source=True) else []
    if isinstance(extra, list):
        links.extend(url for url in extra if is_https_source(url, published_source=True, direct=True))
    return list(dict.fromkeys(links))

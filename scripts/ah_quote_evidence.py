"""Capture the HKEX quotation rows needed for the A/H comparison."""

from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
from http.client import HTTPException
from math import isfinite
import re
from urllib.error import HTTPError

if __package__:
    from .ah_dividends import official_hk_visible
    from .providers import http
    from .quote_sessions import closing_quote_available
else:
    from ah_dividends import official_hk_visible
    from providers import http
    from quote_sessions import closing_quote_available


QUOTE_SECTION = re.compile(r'<a\s+name\s*=\s*["\']quotations["\']\s*>', re.I)
NEXT_SECTION = re.compile(r'<a\s+name\s*=\s*["\']sales_all["\']\s*>', re.I)
PAGE_BREAK = re.compile(r"^(?:</(?:font|pre)>|<(?:pre|font)(?:\s+[^<>]*)?>)+", re.I)
QUOTE_LINE = re.compile(
    r"^\*?\s*([0-9]{1,5})\s+.+?\s+HKD\s+[\d.]+\s+[\d.]+\s+[\d.]+\s+[\d,]+\s*$"
)
CLOSING_LINE = re.compile(r"^\s+([\d.]+)\s+[\d.\-]+\s+[\d.\-]+\s+[\d,\-]+\s*$")
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def tracked_codes(state):
    benchmarks = (state.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}
    return sorted({
        row["h"] for row in benchmarks.get("benchmarks") or []
        if isinstance(row, dict) and re.fullmatch(r"\d{5}\.HK", str(row.get("h") or ""))
    })


def official_url(day):
    return f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{date.fromisoformat(day):%y%m%d}e.htm"


def quotation_rows(raw, day, codes):
    """Verify the original date and extract closing rows within the quotation section."""
    parsed = date.fromisoformat(day)
    heading = f"DATE: {parsed.day:02} {MONTHS[parsed.month - 1]} {parsed.year} ("
    document = raw.decode("latin1")
    begin = QUOTE_SECTION.search(document)
    end = NEXT_SECTION.search(document, begin.end()) if begin else None
    if not begin or not end or heading not in document[:begin.start()] or "DAILY QUOTATIONS" not in document[:begin.start()]:
        raise ValueError("HKEX quotation section or its report date does not match")
    lines = document[begin.end():end.start()].splitlines()
    wanted = set(codes)
    rows = {}
    ambiguous = set()
    for original, following in zip(lines, lines[1:]):
        # HKEX can start a stock row on the same line as its HTML page break.
        line, next_line = PAGE_BREAK.sub("", original), PAGE_BREAK.sub("", following)
        first = QUOTE_LINE.fullmatch(line)
        if not first:
            continue
        code = first[1].zfill(5) + ".HK"
        second = CLOSING_LINE.fullmatch(next_line)
        if code not in wanted or not second:
            continue
        try:
            close = float(second[1])
        except ValueError:
            continue
        if not isfinite(close) or close <= 0:
            continue
        pair = [line, next_line]
        row = {
            "close": close,
            "raw_quote": {"raw_lines": pair, "sha256": sha256("\n".join(pair).encode()).hexdigest()},
        }
        if pair != [original, following]:
            row["raw_quote"]["original_lines"] = [original, following]
        if code in rows and rows[code] != row:
            ambiguous.add(code)
        rows[code] = row
    return {k: v for k, v in rows.items() if k not in ambiguous}


def parsed_receipt(raw, receipt, day, codes):
    url = official_url(day)
    if (receipt.url != url or receipt.byte_length != len(raw)
            or receipt.source_sha256 != sha256(raw).hexdigest()
            or datetime.fromisoformat(receipt.received_at).tzinfo is None):
        raise ValueError("HKEX response receipt does not match its bytes and source")
    data = quotation_rows(raw, day, codes)
    return {
        "status": "received", "date": day, "source_url": url,
        "receipt": receipt.as_dict(),
        "rows": {code: data.get(code) for code in codes},
    }


def capture(day, codes, calendar):
    """Use one bounded request. This optional proof cannot stop the valuation step."""
    url = official_url(day)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pending = {"date": day, "source_url": url, "attempted_at": now, "rows": dict.fromkeys(codes)}
    if not codes or not closing_quote_available(day, "hk-stock", now, calendar):
        return {**pending, "status": "not_attempted"}
    try:
        raw, receipt = http.fetch_bytes(url, timeout=32, retries=1)
    except HTTPError as exc:
        return {**pending, "status": "http_error", "http_status": exc.code}
    except (OSError, HTTPException):
        return {**pending, "status": "transport_error"}
    try:
        return parsed_receipt(raw, receipt, day, codes)
    except ValueError:
        return {**pending, "status": "invalid_report", "receipt": receipt.as_dict()}


def visible_quotes(packet, day, cutoff, calendar):
    """Expose only rows whose actual fetch receipt is available by the cutoff."""
    if not isinstance(packet, dict) or packet.get("status") != "received" or packet.get("date") != day:
        return {}
    receipt, rows = packet.get("receipt"), packet.get("rows")
    if not isinstance(receipt, dict) or not isinstance(rows, dict):
        return {}
    received_at = receipt.get("received_at")
    url = official_url(day)
    if (packet.get("source_url") != url or receipt.get("url") != url
            or not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("source_sha256") or ""))
            or type(receipt.get("byte_length")) is not int or receipt["byte_length"] <= 0):
        return {}
    valid = {}
    for code, row in rows.items():
        if not isinstance(row, dict) or not re.fullmatch(r"\d{5}\.HK", code):
            continue
        candidate = {**row, "code": code, "currency": "HKD", "date": day,
                     "received_at": received_at, "source_url": url}
        if official_hk_visible(candidate, cutoff, calendar):
            valid[code] = {
                "latest_close": row["close"], "latest_date": day, "currency": "HKD",
                "provider": "exchange", "source_url": url, "replay_url": None, "stale": False,
                "received_at": received_at, "line_sha256": row["raw_quote"]["sha256"],
            }
    return valid

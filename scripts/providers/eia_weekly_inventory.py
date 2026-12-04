"""Parse the source bytes of EIA weekly petroleum and gas inventory releases."""

from base64 import b64decode, b64encode
import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from html import unescape
from io import StringIO
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if "." in __package__:
    from ..gir_core.observations import _timestamp
else:
    from gir_core.observations import _timestamp

NY = ZoneInfo("America/New_York")
GAS_URL = "https://ir.eia.gov/ngs/ngs.html"
OIL_URL = "https://www.eia.gov/petroleum/supply/weekly/archive/{year}/{day}/download/table4.csv"


def source_matches(identifier, url):
    if identifier == "gas_inventory":
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        return (parsed.scheme == "https" and parsed.netloc == "ir.eia.gov"
                and parsed.path in ("/ngs/ngs.html", "/secure/ngs/ngs.html"))
    return identifier == "oil_inventory" and bool(re.fullmatch(
        r"https://www\.eia\.gov/petroleum/supply/weekly/archive/\d{4}/\d{4}_\d{2}_\d{2}/download/table4\.csv", url,
    ))


def _parse_oil(url, raw):
    match = re.search(r"/(\d{4})/(\d{4}_\d{2}_\d{2})/", url)
    release_day = date.fromisoformat(match[2].replace("_", "-"))
    if str(release_day.year) != match[1] or release_day.weekday() != 2:
        raise ValueError("EIA WPSR publication day did not match the dated Wednesday edition")
    header, *rows = csv.reader(StringIO(raw.decode("utf-8-sig")))
    if header[:1] != ["STUB_1"] or header[3:4] != ["Difference"]:
        raise ValueError("Wrong EIA WPSR table")
    week, previous = (datetime.strptime(v, "%m/%d/%y").date() for v in header[1:3])
    if previous != week - timedelta(days=7) or week.weekday() != 4 or not week < release_day <= week + timedelta(days=7):
        raise ValueError("Wrong EIA WPSR observation weeks")
    observations = {}
    for title, name in (("Commercial (Excluding SPR)", "commercial"), ("SPR", "strategic")):
        level, prior, change = (Decimal(v) for v in next(row[1:4] for row in rows if row and row[0] == title))
        if not all(v.is_finite() for v in (level, prior, change)) or min(level, prior) <= 0:
            raise ValueError("Invalid EIA WPSR quantities")
        if abs(level - prior - change) > Decimal("0.001"):
            raise ValueError("EIA WPSR quantities disagree")
        observations[name] = {"level": float(level * 1000), "weekly_change": float(change * 1000)}
    return week, datetime.combine(release_day, time(10, 30), NY), "thousand_barrels", observations


def _parse_gas(raw):
    html = raw.decode("utf-8-sig")
    page = " ".join(unescape(re.sub("<[^>]*>", " ", html)).split())
    release = re.search(r"Released:\s+([A-Za-z]+ \d{1,2}, \d{4}) at (\d{1,2}:\d{2}) ([ap])\.m\.", page)
    level = re.search(r"Working gas in storage was ([\d,]+) Bcf as of Friday, ([A-Za-z]+ \d{1,2}, \d{4})", page)
    change = re.search(r"a net (increase|decrease) of ([\d,]+) Bcf from the previous week", page)
    no_change = "no net change from the previous week" in page
    average = re.search(r"([\d,]+) Bcf (above|below) the five-year average of ([\d,]+) Bcf", page)
    if not release or not level or bool(change) == no_change:
        raise ValueError("EIA gas summary is missing title, week or units")
    release_day = datetime.strptime(release[1], "%B %d, %Y").date()
    release_time = datetime.strptime(f"{release[2]} {release[3].upper()}M", "%I:%M %p").time()
    week = datetime.strptime(level[2], "%B %d, %Y").date()
    if week.weekday() != 4 or not week < release_day <= week + timedelta(days=8):
        raise ValueError("Wrong EIA gas observation week")
    total = int(level[1].replace(",", ""))
    delta = int(change[2].replace(",", "")) * (1 if change[1] == "increase" else -1) if change else 0
    if total <= 0 or total - delta <= 0:
        raise ValueError("Invalid EIA gas quantities")
    working_gas = {"level": total, "weekly_change": delta}
    if average:
        gap = int(average[1].replace(",", "")) * (1 if average[2] == "above" else -1)
        mean = int(average[3].replace(",", ""))
        if mean <= 0 or total - mean != gap:
            raise ValueError("EIA gas five-year comparison disagrees")
        working_gas["five_year_average_diff"] = gap
    return week, datetime.combine(release_day, release_time, NY), "billion_cubic_feet", {"working_gas": working_gas}


def release_evidence(identifier, url, raw, received_at, *, cutoff=None):
    if not source_matches(identifier, url):
        return None
    received = _timestamp(received_at)
    stop = _timestamp(cutoff) if cutoff is not None else received
    if received is None or stop is None or received > stop:
        return None
    try:
        week, published, unit, observations = _parse_gas(raw) if identifier == "gas_inventory" else _parse_oil(url, raw)
    except (ArithmeticError, ValueError, IndexError, StopIteration):
        return None
    if published > received:
        return None
    return {"observation_date": week.isoformat(), "published_at": published.isoformat(),
            "received_at": received.isoformat(), "url": url, "source_sha256": sha256(raw).hexdigest(),
            "unit": unit, "observations": observations}


def indicator_source(encoded, *, cutoff=None):
    raw_text = encoded.get("release_source_bytes_b64")
    if not isinstance(raw_text, str) or len(raw_text) > 240_000:
        return None
    try:
        raw = b64decode(raw_text, validate=True)
    except ValueError:
        return None
    if sha256(raw).hexdigest() != encoded.get("source_sha256"):
        return None
    url = encoded.get("url")
    if not isinstance(url, str):
        return None
    return release_evidence(encoded.get("id"), url, raw, encoded.get("received_at"), cutoff=cutoff)


def make_indicator(identifier, name, url, raw, received_at):
    release = release_evidence(identifier, url, raw, received_at)
    if release is None:
        raise ValueError("EIA weekly inventory source or publication clock is invalid")
    row = release["observations"]["working_gas" if identifier == "gas_inventory" else "commercial"]
    return {"id": identifier, "name": name, "kind": "inventory",
            "url": url, "unit": "十亿立方英尺" if identifier == "gas_inventory" else "千桶",
            "source_sha256": release["source_sha256"], "received_at": received_at,
            "points": [[release["observation_date"], row["level"]]],
            "release_source_bytes_b64": b64encode(raw).decode("ascii")}

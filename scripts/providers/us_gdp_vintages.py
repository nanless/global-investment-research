"""Reconstruct dated US GDP surveys and release vintages from the original institutional pages."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

if not __package__ or "." not in __package__:
    import sys
    if not __package__:
        # Direct execution otherwise makes providers/http.py shadow stdlib http.client.
        sys.path[0] = str(Path(__file__).resolve().parents[1])
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from providers.release_archive import capture_records, html_text, verify_records
    from gir_core.time_cst import parse_iso_aware
    from providers.http import fetch_bytes
    from state_transaction import state_read_lock
else:
    from .release_archive import capture_records, html_text, verify_records
    from ..gir_core.time_cst import parse_iso_aware
    from ..state_transaction import state_read_lock
    from .http import fetch_bytes

ROOT = Path(__file__).resolve().parents[2]
STORE = Path("equity/state/us_gdp_vintages")
NY = ZoneInfo("America/New_York")
FED = "https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/"
BEA = "https://www.bea.gov/news/2025/"
SOURCES = {
    "2024Q4": {
        "survey": FED + "spf-q4-2024",
        "advance": BEA + "gross-domestic-product-4th-quarter-and-year-2024-advance-estimate",
        "second": BEA + "gross-domestic-product-4th-quarter-and-year-2024-second-estimate",
        "third": BEA + "gross-domestic-product-4th-quarter-and-year-2024-third-estimate-gdp-industry-and",
    },
    "2025Q1": {
        "survey": FED + "spf-q1-2025",
        "advance": BEA + "gross-domestic-product-1st-quarter-2025-advance-estimate",
        "second": BEA + "gross-domestic-product-second-estimate-corporate-profits-preliminary-estimate-1st-quarter",
        "third": BEA + "gross-domestic-product-1st-quarter-2025-third-estimate-gdp-industry-and-corporate-profits",
    },
}
WORDS = ("first", "second", "third", "fourth")


def extract(raw: bytes, quarter: str, stage: str):
    html = raw.decode("utf-8")
    text = html_text(html)
    year, number = quarter.split("Q")
    period = WORDS[int(number) - 1] + " quarter"
    if stage == "survey":
        if not re.search(period + " " + year + " Survey of Professional Forecasters", text, re.I):
            raise ValueError("Unexpected survey or target quarter")
        date_tag = re.search(r'<[^>]+itemprop=["\']datePublished["\'][^>]*>([^<]+)<', html, re.I)
        if not date_tag:
            raise ValueError("Survey issue date is unavailable")
        day = datetime.strptime(date_tag[1].strip().replace("’", "").replace("'", ""), "%d %b %y").date()
        # The release has day precision. Use it in public-history views only once that NY day is complete.
        limit = datetime.combine(day + timedelta(days=1), time.min, NY)
        for table in re.findall(r"<table\b[^>]*>(.*?)</table>", html, re.I | re.S):
            content = html_text(table)
            if not content.startswith("Real GDP (%)") or "Previous New" not in content:
                continue
            match = re.search(rf"\b{year}:Q{number}\s+(?:N\.A\.|[-+\d.]+)\s+(-?\d+(?:\.\d+)?)\s", content)
            if match:
                return {"value_pct_saar": float(match[1]), "published_date": day.isoformat(),
                        "published_at": None, "precision": "day", "public_by": limit.isoformat()}
        raise ValueError("Survey table lacks a current median for the target quarter")
    clock = re.search(r"EMBARGOED UNTIL RELEASE AT\s+(\d{1,2}:\d{2})\s+([ap])\.m\.\s+(EST|EDT),\s+([A-Za-z]+, [A-Za-z]+ \d{1,2}, \d{4})", text, re.I)
    value = re.search(r"Real gross domestic product \(GDP\) (increased|decreased) at an annual rate of (\d+(?:\.\d+)?) percent in the "
                      + period + r" of " + year + r"\b.{0,100}?according to the .?" + stage + r" estimate", text, re.I)
    if not clock or not value:
        raise ValueError(f"Missing {quarter} {stage} time or signed quarterly annualized GDP value")
    stamp = datetime.strptime(clock[4] + " " + clock[1] + clock[2] + "m", "%A, %B %d, %Y %I:%M%p").replace(tzinfo=NY)
    if clock[3].upper() != stamp.tzname():
        raise ValueError("BEA embargo time zone disagrees with the local date")
    result = float(value[2]) * (-1 if value[1].lower() == "decreased" else 1)
    return {"value_pct_saar": result, "published_date": stamp.date().isoformat(), "published_at": stamp.isoformat(),
            "precision": "minute", "public_by": stamp.isoformat()}


def verify(root):
    return verify_records(root, STORE, SOURCES, extract, ("quarter", "stage"))


def capture(root, fetch=fetch_bytes):
    return capture_records(root, STORE, SOURCES, extract, ("quarter", "stage"), fetch)


def view(document, cutoff, *, archive_known=False):
    """Historical public reconstruction or actually archived-as-of research view."""
    end = parse_iso_aware(cutoff)
    result = {}
    first_seen = set()
    for row in sorted(document["records"], key=lambda r: parse_iso_aware(r["received_at"])):
        key = row["quarter"], row["stage"]
        obs = row["observation"]
        received = parse_iso_aware(row["received_at"])
        eligible = received if archive_known or key in first_seen else min(received, parse_iso_aware(obs["public_by"]))
        first_seen.add(key)
        if eligible > end:
            continue
        result.setdefault(row["quarter"], {})[row["stage"]] = row
    for rows in result.values():
        if "advance" in rows and "survey" in rows:
            prediction = Decimal(str(rows["survey"]["observation"]["value_pct_saar"]))
            actual = Decimal(str(rows["advance"]["observation"]["value_pct_saar"]))
            rows["advance_minus_survey_pp"] = float(actual - prediction)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify", "show"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--as-of")
    parser.add_argument("--archive-known", action="store_true")
    args = parser.parse_args()
    if args.action == "capture":
        doc = capture(args.root)
    else:
        with state_read_lock(args.root):
            doc = verify(args.root)
    if args.action == "show":
        if not args.as_of:
            parser.error("show requires --as-of with an explicit time zone")
        print(json.dumps(view(doc, args.as_of, archive_known=args.archive_known), ensure_ascii=False, indent=2))
    else:
        print(f"Verified {len(doc['records'])} release versions for {len(SOURCES)} quarters")


if __name__ == "__main__":
    main()

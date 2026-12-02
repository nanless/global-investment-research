"""Replay ONS quarter-on-quarter real GDP first estimates and the next quarterly national accounts."""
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
    from gir_core.time_cst import parse_iso_aware
    from providers.release_archive import capture_records, html_text, verify_records
    from state_transaction import state_read_lock
else:
    from .release_archive import capture_records, html_text, verify_records
    from ..gir_core.time_cst import parse_iso_aware
    from ..state_transaction import state_read_lock

ROOT = Path(__file__).resolve().parents[2]
STORE = Path("equity/state/uk_gdp_vintages")
LONDON = ZoneInfo("Europe/London")
MONTHS = ("January to March", "April to June", "July to September", "October to December")
BULLETINS = {"first": "gdpfirstquarterlyestimateuk", "revised": "quarterlynationalaccounts"}
TITLES = {"first": "GDP first quarterly estimate, UK", "revised": "GDP quarterly national accounts, UK"}
BASE = "https://www.ons.gov.uk/economy/grossdomesticproductgdp/bulletins/"
SOURCES = {
    f"{year}Q{q}": {stage: BASE + series + "/" + months.lower().replace(" ", "") + str(year)
                    for stage, series in BULLETINS.items()}
    for year in (2024, 2025) for q, months in enumerate(MONTHS, 1)
}
FIELDS = ("quarter", "stage")


def extract(raw: bytes, quarter: str, stage: str):
    html = raw.decode("utf-8")
    title = re.search(r"<h1\b[^>]*>(.*?)</h1>", html, re.I | re.S)
    year, number = quarter.split("Q")
    expected = f"{TITLES[stage]}: {MONTHS[int(number)-1]} {year}"
    if not title or html_text(title[1]) != expected:
        raise ValueError(f"Unexpected ONS release for {quarter} {stage}")
    text = html_text(html)
    release = re.search(r"Release date:\s*(\d{1,2} [A-Za-z]+ \d{4})\b", text)
    gdp = re.search(r"UK (?:real )?gross domestic product \(GDP\) is estimated to have "
                    r"(?:(increased|grown|decreased|fallen) by (?:an unrevised )?(\d+(?:\.\d+)?)%|"
                    r"(shown no growth)) in Quarter " + number + r"\b", text, re.I)
    if release is None or gdp is None:
        raise ValueError("Missing ONS release date or target-quarter growth statement")
    day = datetime.strptime(release[1], "%d %B %Y").date()
    # Archived article schema encodes the local date at midnight; it is not evidence of an intraday release.
    limit = datetime.combine(day + timedelta(days=1), time.min, LONDON)
    pct = 0.0 if gdp[3] else float(gdp[2]) * (-1 if gdp[1].lower() in {"decreased", "fallen"} else 1)
    return {"series": "UK_real_GDP", "unit": "quarter_on_quarter_pct", "seasonal_adjustment": "seasonally_adjusted",
            "price_basis": "volume", "value_pct_qoq": pct, "published_date": day.isoformat(),
            "published_at": None, "public_by": limit.isoformat(), "precision": "day"}


def verify(root):
    return verify_records(root, STORE, SOURCES, extract, FIELDS)


def view(doc, cutoff, *, archive_known=False):
    end = parse_iso_aware(cutoff)
    quarters, prior_versions = {}, set()
    for row in sorted(doc["records"], key=lambda r: parse_iso_aware(r["received_at"])):
        key = row["quarter"], row["stage"]
        received = parse_iso_aware(row["received_at"])
        public_by = parse_iso_aware(row["observation"]["public_by"])
        visible = received if archive_known or key in prior_versions else min(public_by, received)
        prior_versions.add(key)
        if visible <= end:
            quarters.setdefault(row["quarter"], {})[row["stage"]] = row
    for stages in quarters.values():
        if "first" in stages and "revised" in stages:
            first = Decimal(str(stages["first"]["observation"]["value_pct_qoq"]))
            revised = Decimal(str(stages["revised"]["observation"]["value_pct_qoq"]))
            stages["revision_pp"] = float(revised - first)
    return quarters


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify", "show"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--as-of", help="Timezone-aware cutoff.")
    parser.add_argument("--archive-known", action="store_true")
    args = parser.parse_args()
    if args.action == "capture":
        doc = capture_records(args.root, STORE, SOURCES, extract, FIELDS)
    else:
        with state_read_lock(args.root):
            doc = verify(args.root)
    if args.action == "show":
        if not args.as_of:
            parser.error("show requires a timezone-aware --as-of")
        print(json.dumps(view(doc, args.as_of, archive_known=args.archive_known), indent=2))
    else:
        print(f"Verified {len(doc['records'])} release versions for {len(SOURCES)} quarters")


if __name__ == "__main__":
    main()

"""Nasdaq-100 annual reconstitution notices. Report changes without inferring the entire universe."""
from __future__ import annotations

import argparse
from datetime import datetime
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
STORE = Path("equity/state/ndx_membership_history")
NY = ZoneInfo("America/New_York")
SOURCES = {year: {"annual": f"https://www.nasdaq.com/press-release/annual-changes-nasdaq-100-indexr-{year}-12-13"}
           for year in ("2024", "2025")}
FIELDS = ("year", "review")


def extract(raw: bytes, year: str, review: str):
    text = html_text(raw.decode("utf-8"))
    publication = re.search(r"Published ([A-Za-z]{3} \d{1,2}, \d{4} \d{1,2}:\d{2}[ap]m) (EST|EDT)\b", text, re.I)
    effective = re.search(r"effective prior to market open on ([A-Za-z]+, [A-Za-z]+ \d{1,2}, \d{4})", text, re.I)
    if review != "annual" or not publication or not effective or "annual reconstitution of the Nasdaq-100 Index" not in text:
        raise ValueError("Missing reconstitution identity or timing")
    stamp = datetime.strptime(publication[1], "%b %d, %Y %I:%M%p").replace(tzinfo=NY)
    day = datetime.strptime(effective[1], "%A, %B %d, %Y").date()
    if publication[2] != stamp.tzname() or stamp.year != int(year) or not stamp.date() < day or day.weekday() >= 5:
        raise ValueError("Unsupported or inconsistent publication/effective date")
    changes = {}
    for action, prep in (("added", "to"), ("removed", "from")):
        match = re.search(r"following (\w+) companies will be " + action + " " + prep + r" the Index:\s*(.+?)\)\s*\.", text, re.I)
        if not match:
            raise ValueError(f"Missing {action} list for {year}")
        symbols = re.findall(r"\(Nasdaq:\s*([A-Z.\-]+)\b", match[2])
        expected_count = {"three": 3, "six": 6}.get(match[1].lower())
        if len(set(symbols)) != expected_count or len(symbols) != expected_count:
            raise ValueError(f"Constituent count mismatch for {year} {action}")
        changes[action] = sorted(symbols)
    if set(changes["added"]) & set(changes["removed"]):
        raise ValueError("A company cannot be simultaneously added and removed")
    return {"index": "NDX", "scope": "annual_changes_only", "published_at": stamp.isoformat(), "public_by": stamp.isoformat(),
            "effective_session": day.isoformat(), "effective_phase": "prior_to_regular_open", **changes}


def verify(root):
    return verify_records(root, STORE, SOURCES, extract, FIELDS)


def visible_changes(document, cutoff, *, archive_known=False):
    end = parse_iso_aware(cutoff)
    selected, seen = {}, set()
    for row in sorted(document["records"], key=lambda r: parse_iso_aware(r["received_at"])):
        key = (row["year"], row["review"])
        obs = row["observation"]
        eligible = row["received_at"] if archive_known or key in seen else obs["published_at"]
        seen.add(key)
        if parse_iso_aware(eligible) <= end:
            opening = datetime.fromisoformat(obs["effective_session"] + "T09:30:00").replace(tzinfo=NY)
            selected[key] = {**row, "session_status": "effective" if end >= opening else "announced"}
    return list(selected.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify", "show"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--as-of")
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
        print(json.dumps(visible_changes(doc, args.as_of, archive_known=args.archive_known), indent=2))
    else:
        print(f"Verified {len(doc['records'])} annual change notices")


if __name__ == "__main__":
    main()

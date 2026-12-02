"""Recover dated NSE semiannual review notices and their effective NIFTY 50 trading sessions."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

if not __package__ or "." not in __package__:
    import sys
    if not __package__:
        sys.path[0] = str(Path(__file__).resolve().parents[1])
    from gir_core.json_io import canonical_bytes
    from gir_core.pdf_text import open_pdf_bytes
    from gir_core.time_cst import parse_iso_aware
    from providers.http import fetch_bytes
    from state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from ..gir_core.json_io import canonical_bytes
    from ..gir_core.pdf_text import open_pdf_bytes
    from ..gir_core.time_cst import parse_iso_aware
    from ..state_transaction import install_locked, state_read_lock, state_write_lock
    from .http import fetch_bytes

INDIA = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[2]
CACHE = Path.home() / ".cache/global-investment-research/nifty50-reviews"
FILE = Path("equity/state/nifty50_reviews/reviews.json")
SOURCES = {period: "https://www.niftyindices.com/Press_Release/ind_prs" + day + ".pdf"
           for period, day in {"2025-03": "21022025", "2025-09": "22082025",
                               "2026-03": "23022026", "2026-09": "10082026"}.items()}
DATE = r"([A-Za-z]+ \d{1,2}, \d{4})"


def parse_review(text, period):
    flat = " ".join(text.split())
    published = re.search(r"PRESS RELEASE Mumbai, " + DATE, flat)
    effect = re.search(r"effective from " + DATE + r" \(close of " + DATE + r"\)", flat)
    head = re.search(r"^\s*(?:a|1)\)\s*Nifty 50\s*$", text, re.M)
    if not published or not effect or not head or "semi-annual review of broad market indices" not in flat:
        raise ValueError("Missing official Nifty 50 review identity or timing")
    announced, effective, previous = [
        datetime.strptime(d, "%B %d, %Y").date() for d in (published[1], effect[1], effect[2])
    ]
    if not announced <= previous < effective or effective.strftime("%Y-%m") != period:
        raise ValueError("Review dates disagree with the registered period")
    section = re.split(r"^\s*(?:(?:b|2)\)\s*Nifty|Note:)", text[head.end():], maxsplit=1, flags=re.M)[0]
    changes = {}
    if "No changes are being made in Nifty 50 and Nifty50 Equal Weight indices." in " ".join(section.split()):
        changes = {"added": [], "removed": []}
    else:
        tables = re.split(r"The following compan(?:y is|ies are) being (excluded|included):", section)
        if len(tables) != 5 or (tables[1], tables[3]) != ("excluded", "included"):
            raise ValueError("Incomplete Nifty 50 exclusion or inclusion table")
        for key, table in (("removed", tables[2]), ("added", tables[4])):
            if not re.search(r"Sr\. No\.\s+Company Name\s+Symbol", table):
                raise ValueError("No symbol column")
            lines = [line.strip() for line in table.splitlines() if re.match(r"^\s*\d+\s", line)]
            matches = [re.fullmatch(r"(\d+)\s+.+?\s+([A-Z0-9&-]+)", line) for line in lines]
            if (not matches or any(not m for m in matches) or
                    [int(m[1]) for m in matches] != list(range(1, len(matches)+1))):
                raise ValueError("Invalid or discontinuous Nifty 50 table")
            changes[key] = sorted(m[2] for m in matches)
        all_codes = changes["added"] + changes["removed"]
        if len(set(all_codes)) != len(all_codes) or len(changes["added"]) != len(changes["removed"]):
            raise ValueError("Duplicate or unbalanced Nifty 50 changes")
    public_by = datetime.combine(announced + timedelta(days=1), time.min, INDIA)
    return {"published_date": announced.isoformat(), "published_precision": "day",
            "public_by": public_by.isoformat(), "implementation_close_session": previous.isoformat(),
            "effective_session": effective.isoformat(), "added_count": len(changes["added"]),
            "removed_count": len(changes["removed"]), "changes_sha256": sha256(canonical_bytes(changes)).hexdigest()}, changes


def from_pdf(raw, period):
    with open_pdf_bytes(raw) as doc:
        return parse_review(doc[0].get_text(sort=True), period)


def checked_raw(row, cache):
    raw = (cache / row["source_sha256"]).read_bytes()
    if sha256(raw).hexdigest() != row["source_sha256"] or len(raw) != row["byte_length"]:
        raise ValueError("NSE PDF digest or length mismatch")
    return raw


def verify_original(row, cache):
    facts, changes = from_pdf(checked_raw(row, cache), row["period"])
    if any(value != row.get(key) for key, value in facts.items()):
        raise ValueError("Original NSE notice disagrees with recorded review")
    return changes


def verify(doc, cache=None):
    if doc.get("index") != "NIFTY 50" or doc.get("schema_version") != 1:
        raise ValueError("Invalid NSE record format")
    identities = set()
    for row in doc["reviews"]:
        p, digest = row["period"], row["source_sha256"]
        if (row["url"] != SOURCES[p] or row["byte_length"] <= 0 or not re.fullmatch("[a-f0-9]{64}", digest)
                or not re.fullmatch("[a-f0-9]{64}", row["changes_sha256"]) or (p, digest) in identities):
            raise ValueError("Invalid notice identity or repeated version")
        announced = date.fromisoformat(row["published_date"])
        expected_bound = datetime.combine(announced + timedelta(days=1), time.min, INDIA)
        if (row["published_precision"] != "day" or parse_iso_aware(row["public_by"]) != expected_bound
                or type(row["added_count"]) is not int or type(row["removed_count"]) is not int
                or row["added_count"] < 0 or row["added_count"] != row["removed_count"]
                or row["effective_session"][:7] != p
                or not announced <= date.fromisoformat(row["implementation_close_session"]) < date.fromisoformat(row["effective_session"])
                or parse_iso_aware(row["received_at"]).astimezone(INDIA).date() < announced):
            raise ValueError("Inconsistent NSE public and receipt dates")
        identities.add((p, digest))
        if cache is not None:
            verify_original(row, cache)
    if {p for p, _ in identities} != set(SOURCES):
        raise ValueError("Missing registered Nifty 50 review")


def capture(root, cache, fetch=fetch_bytes):
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    def get(p):
        raw, receipt = fetch(SOURCES[p], timeout=30)
        facts, _ = from_pdf(raw, p)
        row = {**receipt.as_dict(), "period": p, **facts}
        if sha256(raw).hexdigest() != receipt.source_sha256:
            raise ValueError("Source hash differs from receipt")
        path = cache / receipt.source_sha256
        if not path.exists():
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
                tmp.write(raw)
            try:
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        checked_raw(row, cache)
        return row
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(get, SOURCES))
    with state_write_lock(root):
        path = root / FILE
        doc = json.loads(path.read_bytes()) if path.exists() else {
            "schema_version": 1, "index": "NIFTY 50", "scope": "semiannual_review_changes",
            "terms_url": "https://www.niftyindices.com/terms-of-use", "reviews": [],
        }
        known = {(r["period"], r["source_sha256"]) for r in doc["reviews"]}
        doc["reviews"].extend(r for r in rows if (r["period"], r["source_sha256"]) not in known)
        verify(doc)
        content = canonical_bytes(doc)
        if not path.exists() or path.read_bytes() != content:
            install_locked(root, [(path, content)])
    return doc


def visible(doc, cutoff, *, archive_known=False):
    stop = parse_iso_aware(cutoff)
    selected, seen = {}, set()
    for row in sorted(doc["reviews"], key=lambda r: parse_iso_aware(r["received_at"])):
        received = parse_iso_aware(row["received_at"])
        bound = received if archive_known or row["period"] in seen else min(received, parse_iso_aware(row["public_by"]))
        seen.add(row["period"])
        if bound <= stop:
            local_open = datetime.combine(date.fromisoformat(row["effective_session"]), time(9, 15), INDIA)
            selected[row["period"]] = {**row, "session_status": "effective" if stop >= local_open else "announced"}
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify", "verify-manifest", "show"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache-dir", type=Path, default=CACHE)
    parser.add_argument("--as-of")
    parser.add_argument("--archive-known", action="store_true")
    parser.add_argument("--show-codes", action="store_true")
    args = parser.parse_args()
    if args.action == "capture":
        doc = capture(args.root, args.cache_dir)
    else:
        with state_read_lock(args.root):
            doc = json.loads((args.root / FILE).read_bytes())
            verify(doc, args.cache_dir if args.action == "verify" else None)
    if args.action == "show":
        if not args.as_of:
            parser.error("show requires --as-of with time zone")
        result = visible(doc, args.as_of, archive_known=args.archive_known)
        if args.show_codes:
            for row in result.values():
                row.update(verify_original(row, args.cache_dir))
        print(json.dumps(result, indent=2))
    else:
        print(f"{args.action}: {len(doc['reviews'])} official Nifty 50 review versions")


if __name__ == "__main__":
    main()

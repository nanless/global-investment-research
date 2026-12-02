"""Verify annual TOPIX Core30 change notices against JPX and resolve them by Tokyo session."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from urllib.parse import urljoin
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
    from .http import fetch_bytes
    from ..state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path("equity/state/jpx_core30_changes/reviews.json")
CACHE = Path.home() / ".cache/global-investment-research/jpx-core30"
JST = ZoneInfo("Asia/Tokyo")
NEWS = "https://www.jpx.co.jp/english/news/6030/"
SOURCES = {
    "2025": (NEWS + "20251007-01.html", NEWS + "sjcobq0000025n0g-att/e_mei2_12_size.pdf"),
    "2026": (NEWS + "20261007-01.html", NEWS + "vk0khi000002iub1-att/e_mei2_12_size.pdf"),
}
TERMS = "https://www.jpx.co.jp/english/term-of-use/"
CODE = r"(?:[1-9]\d{2}[\dA-Z]|-)"


class Notice(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            self.links.append(href)

    def handle_data(self, data):
        self.text.append(data)


def parse_changes(layout, year):
    text = unicodedata.normalize("NFKC", layout)
    published = re.search(r"Published on (\d{1,2} [A-Za-z]+ " + year + r")\b", text)
    effective = re.search(r"Constituent Changes TOPIX New Index Series\s*\(effective (\d{1,2} [A-Za-z]+ " + year + r")\)", text)
    table = re.search(r"\(1\)\s+TOPIX Core30\b(.*?)\(2\)\s+TOPIX Large70\b", text, re.S)
    if not published or not effective or not table:
        raise ValueError("Unrecognized JPX review heading, index or version")
    counts = re.search(r"Addition\(\s*(\d+)\s*\)\s+Deletion\(\s*(\d+)\s*\)", table[1])
    rows = re.findall(r"^\s*(" + CODE + r")[^\S\n]{2,}[^\n]*?[^\S\n]{2,}(" + CODE + r")[^\S\n]{2,}[^\n]+$", table[1], re.M)
    changes = {key: sorted(pair[i] for pair in rows if pair[i] != "-") for i, key in enumerate(("added", "removed"))}
    if not counts or tuple(map(int, counts.groups())) != (len(changes["added"]), len(changes["removed"])):
        raise ValueError("TOPIX Core30 column totals differ from publisher's table")
    if any(len(v) != len(set(v)) for v in changes.values()) or set(changes["added"]) & set(changes["removed"]):
        raise ValueError("Duplicated TOPIX Core30 change code")
    published_day = datetime.strptime(published[1], "%d %B %Y").date()
    effective_day = datetime.strptime(effective[1], "%d %B %Y").date()
    if published_day >= effective_day or effective_day.weekday() > 4:
        raise ValueError("Invalid effective trading day")
    return published_day, effective_day, changes


def analyze(year, page, pdf):
    page_url, pdf_url = SOURCES[year]
    notice = Notice()
    notice.feed(page.decode("utf-8"))
    if pdf_url not in {urljoin(page_url, link) for link in notice.links}:
        raise ValueError("The cited official notice does not link to the captured PDF")
    with open_pdf_bytes(pdf) as document:
        published, effective, changes = parse_changes(document[0].get_text(sort=True), year)
    if published.strftime("%b. %d, %Y") not in " ".join(notice.text):
        raise ValueError("JPX notice and attached review disagree on publication date")
    return {
        "published_date": published.isoformat(), "precision": "day",
        "public_by": datetime.combine(published + timedelta(days=1), time.min, JST).isoformat(),
        "effective_session": effective.isoformat(), "added_count": len(changes["added"]),
        "removed_count": len(changes["removed"]), "changes_sha256": sha256(canonical_bytes(changes)).hexdigest(),
    }, changes


def cache_object(cache, record, content=None):
    digest = record["source_sha256"]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid JPX source digest")
    target = cache / digest
    if content is not None and sha256(content).hexdigest() != digest:
        raise ValueError("JPX network receipt and bytes disagree")
    if content is not None and not target.exists():
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
            tmp.write(content)
            temp_path = Path(tmp.name)
        try:
            os.replace(temp_path, target)
        finally:
            temp_path.unlink(missing_ok=True)
    raw = target.read_bytes()
    if sha256(raw).hexdigest() != digest or len(raw) != record["byte_length"]:
        raise ValueError("JPX private original differs from its receipt")
    return raw


def verify_manifest(manifest):
    if manifest.get("index") != "TOPIX Core30" or manifest.get("schema_version") != 1:
        raise ValueError("Unknown TOPIX review identity or schema")
    seen = set()
    for row in manifest["reviews"]:
        year = row["year"]
        if (row["notice"]["url"], row["attachment"]["url"]) != SOURCES[year]:
            raise ValueError("Unregistered JPX source")
        for rec in (row["notice"], row["attachment"]):
            if (not re.fullmatch("[a-f0-9]{64}", rec["source_sha256"]) or rec["byte_length"] <= 0
                    or parse_iso_aware(rec["received_at"]).astimezone(JST).date() < date.fromisoformat(row["published_date"])):
                raise ValueError("Unusable JPX original receipt")
        key = (year, row["notice"]["source_sha256"], row["attachment"]["source_sha256"])
        if key in seen or not re.fullmatch("[a-f0-9]{64}", row["changes_sha256"]):
            raise ValueError("Repeated review version or invalid changes digest")
        seen.add(key)
    if {key[0] for key in seen} != set(SOURCES):
        raise ValueError("Missing a registered review")


def verify_originals(row, cache):
    facts, changes = analyze(row["year"], cache_object(cache, row["notice"]), cache_object(cache, row["attachment"]))
    if any(value != row[key] for key, value in facts.items()):
        raise ValueError("Original local bytes do not reproduce the public facts")
    return changes


def capture(root, cache, fetch=fetch_bytes):
    def pair(year):
        records, raws = [], []
        for url in SOURCES[year]:
            raw, receipt = fetch(url, timeout=30)
            records.append(receipt.as_dict())
            raws.append(raw)
        facts, _ = analyze(year, *raws)
        for rec, raw in zip(records, raws):
            cache_object(cache, rec, raw)
        return {"year": year, "notice": records[0], "attachment": records[1], **facts}

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(pair, SOURCES))
    with state_write_lock(root):
        path = root / MANIFEST
        doc = json.loads(path.read_bytes()) if path.exists() else {
            "schema_version": 1, "index": "TOPIX Core30", "scope": "annual_changes_only", "terms_url": TERMS, "reviews": [],
        }
        known = {(r["year"], r["notice"]["source_sha256"], r["attachment"]["source_sha256"]) for r in doc["reviews"]}
        for r in rows:
            identity = (r["year"], r["notice"]["source_sha256"], r["attachment"]["source_sha256"])
            if identity not in known:
                doc["reviews"].append(r)
        verify_manifest(doc)
        content = canonical_bytes(doc)
        if not path.exists() or path.read_bytes() != content:
            install_locked(root, [(path, content)])
    return doc


def visible(doc, cutoff, *, archive_known=False):
    end = parse_iso_aware(cutoff)
    selected, seen = {}, set()
    for row in sorted(doc["reviews"], key=lambda r: max(parse_iso_aware(r[k]["received_at"]) for k in ("notice", "attachment"))):
        received = max(parse_iso_aware(row[k]["received_at"]) for k in ("notice", "attachment"))
        earliest = received if archive_known or row["year"] in seen else min(received, parse_iso_aware(row["public_by"]))
        seen.add(row["year"])
        if earliest <= end:
            opening = datetime.combine(date.fromisoformat(row["effective_session"]), time(9), JST)
            selected[row["year"]] = {**row, "session_status": "effective" if end >= opening else "announced"}
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify-manifest", "verify", "show"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache-dir", type=Path, default=CACHE)
    parser.add_argument("--as-of")
    parser.add_argument("--archive-known", action="store_true")
    parser.add_argument("--show-codes", action="store_true", help="Read the original privately cached files to show constituent changes.")
    args = parser.parse_args()
    if args.action == "capture":
        doc = capture(args.root, args.cache_dir)
    else:
        with state_read_lock(args.root):
            doc = json.loads((args.root / MANIFEST).read_bytes())
            verify_manifest(doc)
    if args.action == "verify":
        for row in doc["reviews"]:
            verify_originals(row, args.cache_dir)
    if args.action == "show":
        if not args.as_of:
            parser.error("show needs --as-of with a time zone")
        result = visible(doc, args.as_of, archive_known=args.archive_known)
        if args.show_codes:
            for row in result.values():
                row.update(verify_originals(row, args.cache_dir))
        print(json.dumps(result, indent=2))
    else:
        print(f"{args.action}: {len(doc['reviews'])} JPX review versions")


if __name__ == "__main__":
    main()

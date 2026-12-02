"""Verify two KOSPI 200 review notices archived by the Korea Institute of Finance."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

if not __package__ or "." not in __package__:
    import sys
    if not __package__:
        sys.path[0] = str(Path(__file__).resolve().parents[1])
    from gir_core.json_io import canonical_bytes
    from gir_core.pdf_text import open_pdf_bytes
    from gir_core.time_cst import parse_iso_aware
    from state_transaction import state_read_lock
else:
    from ..gir_core.json_io import canonical_bytes
    from ..gir_core.pdf_text import open_pdf_bytes
    from ..gir_core.time_cst import parse_iso_aware
    from ..state_transaction import state_read_lock

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path("equity/state/kospi200_reviews/reviews.json")
CACHE = Path.home() / ".cache/global-investment-research/kospi200-discovery/20261203"
SEOUL = ZoneInfo("Asia/Seoul")
KIF = "https://www.kif.re.kr"
TERMS = "https://kif.re.kr/kif4/service/terms?mid=70&mode=0"
TRADING_HOURS = "https://global.krx.co.kr/contents/GLB/06/0602/0602010201/GLB0602010201T1.jsp"
SOURCES = {"2025-06": ("349279", "133928044913939413"), "2026-12": ("369925", "134395236359807289")}
ISSUER = "Korea Exchange"
DISTRIBUTOR = "Korea Institute of Finance"
CODE = re.compile(r"(?<![0-9A-Z])([0-9][0-9A-Z]{5})$")
DIGEST = re.compile(r"[0-9a-f]{64}")


class Notice(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            self.links.append(href)

    def handle_data(self, data):
        if data.strip():
            self.text.append(data.strip())


def parse_review(page_text, words):
    text = unicodedata.normalize("NFKC", page_text).translate(str.maketrans({"’": "'", "‘": "'"}))
    published = re.search(r"배포\s*(20\d{2})\.\s*(\d{2})\.\s*(\d{2})\(", text)
    effective = re.search(r"'(\d{2})\.\s*(\d{2})\.\s*(\d{2})\([^)]+\)부터\s*반영될\s*예정", text)
    section = re.search(
        r"1\.\s*KOSPI\s*200\s*정기변경\s*결과\s*[ㅇᄋ]?\s*"
        r"\(교체종목\)\s*(\d+)\s*종목편입,\s*(\d+)\s*종목편출",
        text,
    )
    if not published or not effective or not section or not re.search(r"한국거래소\s*\(", text):
        raise ValueError("Missing Korea Exchange publication, date, or KOSPI 200 table identity")
    columns = sorted((word for word in words if word[4] == "종목코드"), key=lambda word: word[0])
    if len(columns) != 2 or abs(columns[0][1] - columns[1][1]) > 3 or columns[0][2] >= columns[1][0]:
        raise ValueError("Missing or ambiguous KOSPI 200 code columns")
    changes = {}
    for label, (left, _, right, bottom, *_) in zip(("added", "removed"), columns):
        # A sector label can share the code's PDF text span, so compare the span's right edge.
        codes = [
            match[1] for _, y, end, _, word, *_ in words
            if y > bottom and left <= end <= right and (match := CODE.search(word))
        ]
        changes[label] = sorted(codes)
    if tuple(map(int, section.groups())) != (len(changes["added"]), len(changes["removed"])):
        raise ValueError("KOSPI 200 parsed directions disagree with the table totals")
    all_codes = changes["added"] + changes["removed"]
    if len(all_codes) != len(set(all_codes)):
        raise ValueError("Repeated KOSPI 200 code")
    announced = date(*map(int, published.groups()))
    effective_year, month, day = map(int, effective.groups())
    session = date(2000 + effective_year, month, day)
    if announced >= session or session.weekday() > 4:
        raise ValueError("Invalid KOSPI 200 effective session")
    return {
        "published_date": announced.isoformat(),
        "precision": "day",
        "public_by": datetime.combine(announced + timedelta(days=1), time.min, SEOUL).isoformat(),
        "effective_session": session.isoformat(),
        "added_count": len(changes["added"]),
        "removed_count": len(changes["removed"]),
        "changes_sha256": sha256(canonical_bytes(changes)).hexdigest(),
    }


def analyze(row, page, pdf):
    notice = Notice()
    notice.feed(page.decode("utf-8"))
    expected = unquote(urlsplit(row["attachment"]["url"]).path)
    if not any(
        urlsplit(link).hostname in {"www.kif.re.kr", "server6.kif.re.kr"}
        and unquote(urlsplit(link).path) == expected for link in notice.links
    ):
        raise ValueError("KIF catalog does not link to the recorded attachment")
    with open_pdf_bytes(pdf) as doc:
        first = doc[0]
        facts = parse_review(first.get_text(sort=True), first.get_text("words"))
    if facts["published_date"] not in notice.text or "한국거래소" not in notice.text:
        raise ValueError("KIF catalog disagrees with the date or issuer on the attached release")
    return facts


def verify_manifest(doc):
    if set(doc) != {"schema_version", "index", "issuer", "distributor", "scope",
                    "terms_url", "trading_hours_url", "reviews"} or (
            doc.get("schema_version"), doc.get("index"), doc.get("issuer"), doc.get("distributor"),
            doc.get("scope"), doc.get("terms_url"), doc.get("trading_hours_url")) != (
            1, "KOSPI 200", ISSUER, DISTRIBUTOR, "nonconsecutive_periodic_reviews", TERMS, TRADING_HOURS):
        raise ValueError("Invalid Korea review manifest identity")
    seen = set()
    for row in doc["reviews"]:
        if set(row) != {"period", "notice", "attachment", "published_date", "precision", "public_by",
                        "effective_session", "added_count", "removed_count", "changes_sha256"}:
            raise ValueError("Invalid public KOSPI 200 review fields")
        period = row["period"]
        if period in seen or period not in SOURCES:
            raise ValueError("Unknown or duplicate Korea review period")
        seen.add(period)
        control_no, prefix = SOURCES[period]
        expected_notice = f"{KIF}/KIF/Publication/OthersDetail.aspx?ControlNo={control_no}&NodeID=402"
        attachment = urlsplit(row["attachment"]["url"])
        if (row["notice"]["url"] != expected_notice or attachment.scheme != "https"
                or attachment.netloc != "www.kif.re.kr" or attachment.query or attachment.fragment
                or not re.fullmatch(r"/KMFileDir/" + prefix + r"_[^/]+\.pdf", unquote(attachment.path))):
            raise ValueError("Unregistered KIF source")
        announced = date.fromisoformat(row["published_date"])
        session = date.fromisoformat(row["effective_session"])
        bound = datetime.combine(announced + timedelta(days=1), time.min, SEOUL)
        if (session.isoformat()[:7] != period or announced >= session or session.weekday() > 4
                or row["precision"] != "day" or parse_iso_aware(row["public_by"]) != bound
                or any(type(row[key]) is not int or row[key] < 0 for key in ("added_count", "removed_count"))
                or not DIGEST.fullmatch(row["changes_sha256"])):
            raise ValueError("Invalid Korea review dates, totals or change digest")
        for entry in (row["notice"], row["attachment"]):
            if (set(entry) != {"url", "received_at", "source_sha256", "byte_length"}
                    or type(entry["byte_length"]) is not int or entry["byte_length"] <= 0
                    or not DIGEST.fullmatch(entry["source_sha256"])
                    or parse_iso_aware(entry["received_at"]).astimezone(SEOUL).date() < announced):
                raise ValueError("Invalid KIF receipt")
    if seen != set(SOURCES):
        raise ValueError("Missing a supported KOSPI 200 announcement")


def verify_originals(row, cache):
    originals = []
    for key, suffix in (("notice", ".html"), ("attachment", ".pdf")):
        source = row[key]
        digest = source["source_sha256"]
        if not DIGEST.fullmatch(digest):
            raise ValueError("Invalid private source digest")
        raw = (cache / (digest + suffix)).read_bytes()
        if len(raw) != source["byte_length"] or sha256(raw).hexdigest() != digest:
            raise ValueError("Private original differs from its KIF receipt")
        originals.append(raw)
    facts = analyze(row, *originals)
    if any(row[key] != value for key, value in facts.items()):
        raise ValueError("Private originals disagree with the published review summary")


def visible(doc, cutoff, *, archive_known=False):
    end = parse_iso_aware(cutoff)
    selected = {}
    for row in doc["reviews"]:
        receipt = max(parse_iso_aware(row[key]["received_at"]) for key in ("notice", "attachment"))
        earliest = receipt if archive_known else min(receipt, parse_iso_aware(row["public_by"]))
        if earliest <= end:
            session_open = datetime.combine(date.fromisoformat(row["effective_session"]), time(9), SEOUL)
            selected[row["period"]] = {**row, "session_status":
                                      "effective_by_notice" if end >= session_open else "announced"}
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify-manifest", "verify", "show"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache-dir", type=Path, default=CACHE)
    parser.add_argument("--as-of")
    parser.add_argument("--archive-known", action="store_true")
    args = parser.parse_args()
    with state_read_lock(args.root):
        doc = json.loads((args.root / MANIFEST).read_bytes())
        verify_manifest(doc)
    if args.action == "verify":
        for row in doc["reviews"]:
            verify_originals(row, args.cache_dir)
    if args.action == "show":
        if not args.as_of:
            parser.error("show requires an --as-of timestamp with time zone")
        print(json.dumps(visible(doc, args.as_of, archive_known=args.archive_known), indent=2))
    else:
        print(f"{args.action}: {len(doc['reviews'])} KRX review notices from KIF")


if __name__ == "__main__":
    main()

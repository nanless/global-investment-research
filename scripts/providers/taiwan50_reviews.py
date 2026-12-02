"""Verify two official FTSE TWSE Taiwan 50 quarterly reviews."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import unicodedata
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
MANIFEST = Path("equity/state/taiwan50_reviews/reviews.json")
CACHE = Path.home() / ".cache/global-investment-research/taiwan50-quarterly-reviews-20261203"
TAIPEI = ZoneInfo("Asia/Taipei")
INDEX = "FTSE TWSE Taiwan 50"
TIP_TERMS = "https://taiwanindex.com.tw/statement"
TWSE_LICENSING = "https://www.twse.com.tw/zh/indices/indices/auth.html"
TRADING_HOURS = "https://twse-regulation.twse.com.tw/ENG/EN/law/DOC01.aspx?FLCODE=FL007304&FLNO=3"
SOURCES = {"2026-06": "https://taiwanindex.com.tw/news/424", "2026-09": "https://taiwanindex.com.tw/news/450"}
FTSE_JUNE = "https://research.ftserussell.com/products/index-notices/home/getnotice/?id=2620903"
TITLE = "臺灣證券交易所與富時國際有限公司合編之臺灣指數系列及臺灣高股息指數成分股定期審核結果"
DAY = r"(20\d\d)年(\d{1,2})月(\d{1,2})日"
DIGEST = re.compile(r"[0-9a-f]{64}")


class NoticeText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ignored = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.ignored = True

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.ignored = False

    def handle_data(self, data):
        if not self.ignored and data.strip():
            self.parts.append(unicodedata.normalize("NFKC", data.strip()))


def parse_review(raw):
    notice = NoticeText()
    notice.feed(raw.decode("utf-8"))
    parts = notice.parts
    try:
        title = parts.index(TITLE)
        start = parts.index("臺灣50指數", title + 2)
        end = parts.index("臺灣中型100指數", start + 1)
        published = datetime.strptime(parts[title + 1], "%Y/%m/%d %H:%M").replace(tzinfo=TAIPEI)
    except (IndexError, ValueError) as exc:
        raise ValueError("Missing official Taiwan 50 review heading or timestamp") from exc
    body = "".join(parts[title + 2:start])
    schedule = re.search(DAY + r"\(星期.\)交易結束後生效\(亦即自" + DAY + r"\(星期.\)起生效\)", body)
    input_day = re.search(r"富時羅素依據" + DAY + "資料審核結果", body)
    if schedule is None or input_day is None:
        raise ValueError("Missing Taiwan 50 review session or input dates")
    last_close = date(*map(int, schedule.groups()[:3]))
    effective = date(*map(int, schedule.groups()[3:]))
    observed = date(*map(int, input_day.groups()))
    if not observed < published.date() < last_close < effective or effective.weekday() > 4:
        raise ValueError("Taiwan 50 review dates are out of order")
    section = "".join(parts[start + 1:end])
    changes = {}
    for action, label in (("added", "納入"), ("removed", "刪除")):
        text = re.findall(r"成分股" + label + r":([^。]*)。", section)
        if len(text) != 1:
            raise ValueError("Missing or repeated Taiwan 50 direction field")
        if text[0] == "無":
            changes[action] = []
            continue
        entries = [re.fullmatch(r"[^()]+\(([0-9]{4}[A-Z]?)\)", item.strip()) for item in text[0].split("、")]
        if not all(entries):
            raise ValueError("Incomplete Taiwan 50 change list")
        changes[action] = sorted(match[1] for match in entries)
    all_codes = changes["added"] + changes["removed"]
    if len(changes["added"]) != len(changes["removed"]) or len(all_codes) != len(set(all_codes)):
        raise ValueError("Duplicate or unbalanced Taiwan 50 changes")
    return {
        "published_at": published.isoformat(),
        "published_precision": "minute",
        "review_input_date": observed.isoformat(),
        "implementation_close_session": last_close.isoformat(),
        "effective_session": effective.isoformat(),
        "added_count": len(changes["added"]),
        "removed_count": len(changes["removed"]),
        "changes_sha256": sha256(canonical_bytes(changes)).hexdigest(),
    }


def _check_source(row, url, published):
    if (set(row) != {"url", "received_at", "source_sha256", "byte_length"}
            or row["url"] != url or not DIGEST.fullmatch(row["source_sha256"])
            or type(row["byte_length"]) is not int or row["byte_length"] <= 0
            or parse_iso_aware(row["received_at"]) < published):
        raise ValueError("Invalid source or project receipt for Taiwan 50")


def verify_manifest(doc):
    metadata = {
        "schema_version": 1, "index": INDEX, "scope": "two_quarterly_reviews_only",
        "market_timezone": TAIPEI.key, "terms_url": TIP_TERMS, "licensing_url": TWSE_LICENSING,
        "trading_hours_url": TRADING_HOURS,
    }
    if (set(doc) != set(metadata) | {"reviews", "ftse_june_notice"}
            or any(doc[key] != value for key, value in metadata.items())):
        raise ValueError("Invalid Taiwan 50 archive metadata")
    seen = set()
    for row in doc["reviews"]:
        if set(row) != {"period", "notice", "published_at", "published_precision", "review_input_date",
                        "implementation_close_session", "effective_session", "added_count", "removed_count",
                        "changes_sha256"}:
            raise ValueError("Invalid Taiwan 50 public review fields")
        period = row["period"]
        if period in seen or period not in SOURCES:
            raise ValueError("Unknown or duplicate Taiwan 50 review")
        seen.add(period)
        published = parse_iso_aware(row["published_at"]).astimezone(TAIPEI)
        last_close = date.fromisoformat(row["implementation_close_session"])
        effective = date.fromisoformat(row["effective_session"])
        if (row["published_precision"] != "minute" or row["published_at"] != published.isoformat()
                or published.second or published.microsecond
                or not date.fromisoformat(row["review_input_date"]) < published.date() < last_close < effective
                or effective.weekday() > 4 or effective.isoformat()[:7] != period
                or any(type(row[key]) is not int or row[key] < 0 for key in ("added_count", "removed_count"))
                or row["added_count"] != row["removed_count"] or not DIGEST.fullmatch(row["changes_sha256"])):
            raise ValueError("Invalid Taiwan 50 dates, counts or change digest")
        _check_source(row["notice"], SOURCES[period], published)
    if seen != set(SOURCES):
        raise ValueError("Missing a Taiwan 50 review")
    _check_source(doc["ftse_june_notice"], FTSE_JUNE, datetime(2026, 6, 5, tzinfo=TAIPEI))


def _private_original(cache, source, suffix):
    digest = source["source_sha256"]
    if not DIGEST.fullmatch(digest):
        raise ValueError("Invalid private source digest")
    raw = (cache / (digest + suffix)).read_bytes()
    if len(raw) != source["byte_length"] or sha256(raw).hexdigest() != digest:
        raise ValueError("Taiwan 50 private original differs from its receipt")
    return raw


def verify_originals(doc, cache):
    for row in doc["reviews"]:
        facts = parse_review(_private_original(cache, row["notice"], ".html"))
        if any(row[key] != value for key, value in facts.items()):
            raise ValueError("Taiwan 50 private original differs from the public review")
    with open_pdf_bytes(_private_original(cache, doc["ftse_june_notice"], ".pdf")) as pdf:
        text = " ".join(pdf[0].get_text().split())
    june = next(row for row in doc["reviews"] if row["period"] == "2026-06")
    if not all(token in text for token in ("05 June 2026", "Thursday, 18 June 2026",
                                           "Monday, 22 June 2026", "Friday, 19 June 2026")):
        raise ValueError("FTSE notice did not corroborate the June dates and holiday")
    if (june["published_at"][:10], june["implementation_close_session"], june["effective_session"]) != (
            "2026-06-05", "2026-06-18", "2026-06-22"):
        raise ValueError("TIP and FTSE June review dates differ")


def visible(doc, cutoff, *, archive_known=False):
    end = parse_iso_aware(cutoff)
    selected = {}
    for row in doc["reviews"]:
        earliest = row["notice"]["received_at"] if archive_known else row["published_at"]
        if parse_iso_aware(earliest) <= end:
            next_session = datetime.combine(date.fromisoformat(row["effective_session"]), time(9), TAIPEI)
            selected[row["period"]] = {**row, "session_status":
                                      "effective_by_notice" if end >= next_session else "announced"}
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
        verify_originals(doc, args.cache_dir)
    if args.action == "show":
        if not args.as_of:
            parser.error("show requires an --as-of timestamp with time zone")
        print(json.dumps(visible(doc, args.as_of, archive_known=args.archive_known), indent=2))
    else:
        print(f"{args.action}: {len(doc['reviews'])} official Taiwan 50 reviews")


if __name__ == "__main__":
    main()

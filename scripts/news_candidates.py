"""Collect publication-time leads for editorial review using the existing feed readers."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlsplit

if __package__:
    from .gir_core.events import cutoff_time
    from .realtime_monitor import FEED_SOURCES, RESEARCH_FEED_SOURCES, news_item_digest, poll_all_feeds
else:
    from gir_core.events import cutoff_time
    from realtime_monitor import FEED_SOURCES, RESEARCH_FEED_SOURCES, news_item_digest, poll_all_feeds

SOURCE_NAMES = tuple(item[0] for item in FEED_SOURCES + RESEARCH_FEED_SOURCES)


def _source_coverage(name, errors, feeds_with_candidates):
    if name not in errors:
        return {"name": name, "state": "取得线索" if name in feeds_with_candidates else "没有符合时窗的线索"}
    error = errors[name]
    http_status = re.match(r"HTTPError: HTTP Error ([45]\d\d)(?:\D|$)", error)
    if http_status:
        status = int(http_status[1])
        return {"name": name, "state": "取数失败", "error_kind": "http", "http_status": status}
    exception = error.partition(":")[0]
    error_kind = {
        "TimeoutError": "timeout", "URLError": "connection",
        "ValueError": "format", "JSONDecodeError": "format", "ParseError": "format",
    }.get(exception, "other")
    return {"name": name, "state": "取数失败", "error_kind": error_kind}


def collect_candidates(*, sources=None, timeout=8, since=None, poll=poll_all_feeds,
                       clock=lambda: datetime.now(timezone.utc)):
    selected = sources or set(SOURCE_NAMES)
    started_at = clock()
    if since and since > started_at:
        raise ValueError("检索起点晚于本次收集时刻")
    items, errors = poll(sources_filter=selected, timeout=timeout, now_ts=started_at.timestamp(),
                         include_research=True)
    received = clock()
    rows = {}
    invalid_feeds = set()
    usable_feeds = set()
    for item in items:
        try:
            source = urlsplit(item.url)
            published = datetime.fromtimestamp(item.published_ts, timezone.utc) if item.publication_known else None
            updated = datetime.fromtimestamp(item.updated_ts, timezone.utc) if item.updated_ts is not None else None
            observed = updated or published
        except (OSError, ValueError, TypeError, OverflowError):
            invalid_feeds.add(item.source)
            continue
        if (source.scheme != "https" or not source.hostname or source.username or source.password
                or not item.title.strip() or observed is None or observed > received
                or published is not None and published > observed):
            invalid_feeds.add(item.source)
            continue
        usable_feeds.add(item.source)
        clock_fields = {}
        if published and item.date_only:
            clock_fields["publication_date"] = cutoff_time(published.isoformat()).date().isoformat()
        elif published:
            clock_fields["published_at"] = published.isoformat()
        if since:
            if item.date_only and updated is None:
                if clock_fields["publication_date"] < cutoff_time(since.isoformat()).date().isoformat():
                    continue
            elif observed < since:
                continue
        if updated:
            clock_fields["updated_at"] = updated.isoformat()
        if item.entry_id:
            clock_fields["source_item_id"] = item.entry_id
        identity = news_item_digest(item)
        rows[identity] = {
            "candidate_id": identity,
            "feed": item.source,
            "source_url": item.url,
            "headline": item.title,
            "time_precision": "unknown" if published is None else "day" if item.date_only else "timestamp",
            "available_for_review_at": received.isoformat(),
            "official_feed": item.is_official,
            **clock_fields,
        }
    feeds_with_candidates = {row["feed"] for row in rows.values()}
    errors = {**{feed: "ValueError: no usable source items" for feed in invalid_feeds - usable_feeds}, **errors}
    return {
        "started_at": started_at.isoformat(),
        "finished_at": received.isoformat(),
        "sources": [_source_coverage(name, errors, feeds_with_candidates) for name in sorted(selected)],
        "candidates": list(rows.values()),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", choices=SOURCE_NAMES)
    parser.add_argument("--since", type=cutoff_time, help="Start time with an explicit timezone")
    args = parser.parse_args(argv)
    print(json.dumps(collect_candidates(
        sources=set(args.source or ()), since=args.since,
    ), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

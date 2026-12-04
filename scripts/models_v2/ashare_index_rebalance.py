"""The reviewed FTSE China rebalance belongs to identified listings, not a broad proxy."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

if "." in __package__:
    from ..gir_core.events import cutoff_time, source_document_url
    from ..quote_sessions import CASH_REGULAR_OPENS, closing_quote_available
else:  # pragma: no cover - script-dir top-level import
    from gir_core.events import cutoff_time, source_document_url
    from quote_sessions import CASH_REGULAR_OPENS, closing_quote_available


SOURCE_PATH = Path("equity/state/a_share_index_rebalance.json")
SOURCE_URL = (
    "https://www.lseg.com/en/media-centre/press-releases/ftse-russell/"
    "2026/ftse-china-index-series-quarterly-review-q4-2026"
)
# Canonical UTF-8 JSON of the reviewed facts. The document digest in the record is
# the original LSEG response, distinct from the digest of this reviewed extraction.
REVIEW_SHA256 = "58e6d4953732d20f39b8bf23a9f03273932b9ea6a0257ab0782106839e784784"


def is_ftse_china_review(item: dict) -> bool:
    return source_document_url(item.get("source_url")) == source_document_url(SOURCE_URL)


def read_review(repo: Path) -> dict | None:
    path = repo / SOURCE_PATH
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def reviewed_rebalance(record: dict | None, cutoff: str, calendar_overrides=None) -> dict | None:
    if not isinstance(record, dict):
        return None
    review_bytes = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if sha256(review_bytes).hexdigest() != REVIEW_SHA256:
        return None
    stop = cutoff_time(cutoff)
    if cutoff_time(record["captured_at"]) > stop:
        return None
    day = stop.date().isoformat()
    if not closing_quote_available(
        record["implementation_after_session"], "a-share", stop.isoformat(), calendar_overrides,
    ):
        stage = "announced"
    elif day < record["effective_session"] or (
        day == record["effective_session"] and stop.time() < CASH_REGULAR_OPENS["a-share"]
    ):
        stage = "implementation_window"
    elif day == record["effective_session"]:
        stage = "effective_session"
    else:
        stage = "historical_membership_change"
    return {
        **record,
        "stage": stage,
        "return_effect": None,
        "weight_changes": None,
    }

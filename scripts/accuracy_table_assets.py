"""Build immutable reader-table assets while retaining an HTML preview at each anchor."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from html import escape, unescape
import json
from pathlib import Path
import re

_output = ContextVar("accuracy_table_output", default=None)
PREVIEW_ROWS = 25


@contextmanager
def publishing_to(output: Path | None):
    token = _output.set(output)
    try:
        yield
    finally:
        _output.reset(token)


def render_table(identifier, headings, items):
    heading = "".join(f'<th scope="col">{escape(title)}</th>' for title in headings)
    records = []
    for market, cells in items:
        market = market.replace("_", "-")
        row = '<tr data-market="' + escape(market, quote=True) + '">' + "".join(
            "<td>" + cell + "</td>" for cell in cells
        ) + "</tr>"
        records.append((market, unescape(re.sub(r"<[^>]*>", " ", row)).lower(), row))
    attrs = ""
    output = _output.get()
    if output is not None and len(records) > PREVIEW_ROWS:
        data = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
        basename = identifier + "-" + sha256(data).hexdigest()[:16] + ".json"
        output.mkdir(parents=True, exist_ok=True)
        (output / basename).write_bytes(data)
        attrs = f' data-detail-src="assets/accuracy/{basename}" data-total="{len(records)}"'
        records = records[:PREVIEW_ROWS]
    return (
        f'<div class="table-wrap accuracy-scroll"><table class="data-table" id="{identifier}"{attrs}>'
        f'<thead><tr>{heading}</tr></thead><tbody>'
        + "".join(r[2] for r in records) + "</tbody></table></div>"
    )

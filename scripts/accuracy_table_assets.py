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
SPLIT_BYTES = 256 * 1024


@contextmanager
def publishing_to(output: Path | None):
    token = _output.set(output)
    try:
        yield
    finally:
        _output.reset(token)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _asset(output, name, data):
    basename = name + "-" + sha256(data).hexdigest()[:16] + ".json"
    (output / basename).write_bytes(data)
    return "assets/accuracy/" + basename


def search_text(row):
    return unescape(re.sub(r"<[^>]*>", " ", row)).lower()


def row_part_paths(attrs):
    if "data-row-parts" not in attrs:
        return []
    identifier = attrs.get("id") or ""
    total = attrs.get("data-total") or ""
    paths = (attrs["data-row-parts"] or "").split()
    if (not re.fullmatch(r"[a-z0-9_-]+", identifier) or not total.isdigit() or int(total) <= PREVIEW_ROWS
            or len(paths) != (int(total) + PREVIEW_ROWS - 1) // PREVIEW_ROWS):
        raise ValueError("Invalid accuracy table partition count.")
    base = "assets/accuracy/" + identifier
    if not re.fullmatch(re.escape(base) + r"-index-[0-9a-f]{16}\.json", attrs.get("data-detail-src") or ""):
        raise ValueError("Invalid accuracy table index path.")
    for i, path in enumerate(paths):
        prefix = f"{base}-rows-{i * PREVIEW_ROWS}-"
        if not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{16}\.json", path):
            raise ValueError("Invalid accuracy table row partition order.")
    return paths


def render_table(identifier, headings, items):
    heading = "".join(f'<th scope="col">{escape(title)}</th>' for title in headings)
    records = []
    for market, cells in items:
        market = market.replace("_", "-")
        row = '<tr data-market="' + escape(market, quote=True) + '">' + "".join(
            "<td>" + cell + "</td>" for cell in cells
        ) + "</tr>"
        records.append((market, search_text(row), row))
    attrs = ""
    output = _output.get()
    if output is not None and len(records) > PREVIEW_ROWS:
        output.mkdir(parents=True, exist_ok=True)
        data = _encode(records)
        if len(data) >= SPLIT_BYTES:
            # Search the entire original row text but transfer HTML only for visible results.
            index = _asset(output, identifier + "-index", _encode([r[:2] for r in records]))
            chunks = []
            for start in range(0, len(records), PREVIEW_ROWS):
                html = [r[2] for r in records[start:start + PREVIEW_ROWS]]
                chunks.append(_asset(output, f"{identifier}-rows-{start}", _encode(html)))
            part_paths = " ".join(chunks)
            attrs = f' data-detail-src="{index}" data-row-parts="{part_paths}"'
        else:
            attrs = f' data-detail-src="{_asset(output, identifier, data)}"'
        attrs += f' data-total="{len(records)}"'
        records = records[:PREVIEW_ROWS]
    return (
        f'<div class="table-wrap accuracy-scroll"><table class="data-table" id="{identifier}"{attrs}>'
        f'<thead><tr>{heading}</tr></thead><tbody>'
        + "".join(r[2] for r in records) + "</tbody></table></div>"
    )

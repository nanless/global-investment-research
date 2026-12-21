"""Reader-profile link rewriting and legacy scorecard scrubbing helpers."""

from __future__ import annotations

import re
import urllib.parse

if __package__ and "." in __package__:
    from ..gir_core.leak_patterns import scrub_reader_legacy_text
    from ..gir_core.taxonomy import CHANNEL_IDS
    from .config import LAB_ONLY_HTML_PAGES
else:
    from gir_core.leak_patterns import scrub_reader_legacy_text
    from gir_core.taxonomy import CHANNEL_IDS
    from site_builder.config import LAB_ONLY_HTML_PAGES

_LAB_STEMS_PATTERN = "|".join(
    re.escape(page.removesuffix(".html")) for page in sorted(LAB_ONLY_HTML_PAGES)
)
_SAME_ORIGIN_PAGES_PREFIX_RE = re.compile(
    r"^https?://nanless\.github\.io/global-investment-research/",
    re.IGNORECASE,
)
_LAB_HREF_RE = re.compile(
    rf'href=(["\'])((?:https?://nanless\.github\.io/global-investment-research/|(?!https?://|//))(?:[^"\']*/)?(?:{_LAB_STEMS_PATTERN})\.html[^"\']*)\1',
    re.IGNORECASE,
)
_READER_SCORECARD_LAB_ANCHOR_RE = re.compile(
    r'href=(["\'])((?:https?://nanless\.github\.io/global-investment-research/|(?:\.\./)+|\./|/)?scorecard\.html)#(?:edition-coverage|edition-judgments|event-evidence|news-receipt-coverage|publication-timing)\1',
    re.IGNORECASE,
)


def _rewrite_lab_href_for_reader(href: str, base_prefix: str = "") -> str:
    """Route any excluded lab-page href cleanly to a valid Reader Portal target."""
    same_origin_m = _SAME_ORIGIN_PAGES_PREFIX_RE.match(href)
    if same_origin_m:
        parsed = urllib.parse.urlsplit(href[same_origin_m.end() :])
        prefix = base_prefix
    else:
        parsed = urllib.parse.urlsplit(href)
        if parsed.scheme or parsed.netloc:
            return href
        prefix = "../" if parsed.path.startswith("../") else base_prefix
    page_name = parsed.path.rsplit("/", 1)[-1].lower()
    frag = parsed.fragment.lower()
    qs = urllib.parse.parse_qs(parsed.query)
    if page_name == "asset-news.html":
        market = (qs.get("market") or [""])[0].strip().lower()
        if market == "gold":
            return f"{prefix}daily/gold-latest.html"
        if market == "non-equity":
            return f"{prefix}channels.html"
        if market in ("a-share", "hk-stock", "us-stock"):
            return f"{prefix}daily/{market}-latest.html"
        asset_id = (qs.get("asset_id") or [""])[0]
        if asset_id.startswith("fund:"):
            return f"{prefix}etfs.html"
        if asset_id.startswith(("channel:", "channel_product:")):
            parts = asset_id.split(":")
            if len(parts) >= 2 and parts[1] in CHANNEL_IDS:
                return f"{prefix}channels/{parts[1]}.html"
            return f"{prefix}channels.html"
        if asset_id.startswith(("a-share:", "hk-stock:", "us-stock:")):
            return f"{prefix}screener.html"
        return f"{prefix}screener.html"
    if page_name in ("equity-accuracy.html", "equity-research.html"):
        return f"{prefix}scorecard.html"
    if page_name == "non-equity-research.html":
        if frag == "commodities":
            return f"{prefix}channels/commodity_etfs.html"
        if frag == "funds":
            return f"{prefix}etfs.html"
        if frag.startswith("rate"):
            return f"{prefix}channels/bonds.html"
        if frag.startswith("product-"):
            cid = frag.removeprefix("product-")
            if cid in CHANNEL_IDS:
                return f"{prefix}channels/{cid}.html"
        return f"{prefix}channels.html"
    return href


def _strip_lab_links_for_reader(html_text: str, *, base_prefix: str = "") -> str:
    """Guarantee zero dangling href links to excluded lab-only pages or lab scorecard anchors in reader profile HTML."""
    if not html_text:
        return html_text

    def _sub(m: re.Match[str]) -> str:
        q = m.group(1)
        new_href = _rewrite_lab_href_for_reader(m.group(2), base_prefix=base_prefix)
        return f"href={q}{new_href}{q}"

    cleaned = _LAB_HREF_RE.sub(_sub, html_text)
    return _READER_SCORECARD_LAB_ANCHOR_RE.sub(r"href=\1\2\1", cleaned)


def _scrub_reader_scorecard_md(text: str, *, is_reader: bool = True) -> str:
    """Scrub legacy internal/lab wording from reader-facing scorecard and ledger markdown."""
    if not is_reader:
        return text
    return scrub_reader_legacy_text(text)


__all__ = [
    "_LAB_HREF_RE",
    "_LAB_STEMS_PATTERN",
    "_READER_SCORECARD_LAB_ANCHOR_RE",
    "_SAME_ORIGIN_PAGES_PREFIX_RE",
    "_rewrite_lab_href_for_reader",
    "_scrub_reader_scorecard_md",
    "_strip_lab_links_for_reader",
]

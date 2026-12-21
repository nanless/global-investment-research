"""Shared reader-facing leak-detection patterns and safe version-tag scrubbers.

Single Source of Truth imported by both `scripts/lint_site.py` (Gate S3) and
`scripts/build_site.py` (reader-profile scrubbing of legacy scorecard / research HTML).
Zero third-party dependencies; 100% pure Python stdlib.
"""

from __future__ import annotations

import re

# Exempts Federal Reserve commercial paper credit-rating notation ("A2/P2级" / "A2/P2评级") from
# internal priority-tag leak detection (P0/P1/P2), without exempting bare "A2/P2 优先".
CREDIT_RATING_EXEMPT_RE: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9_])A2/P2(?=级|评级)"
)

# Internal model/document version tags (e.g. V6.0, V7.2, V2.2.1) banned in reader HTML.
VERSION_LEAK_RE: re.Pattern[str] = re.compile(
    r"\bV\d+\.\d+(?:\.\d+)?\b"
)

# Internal engineering, workflow, and archive-storage tokens forbidden in reader-facing prose.
READER_INTERNAL_LEAK_RE: re.Pattern[str] = re.compile(
    r"(?:法证"
    r"|\bSubagents?\b"
    r"|Recursive\s+Self-Improvement"
    r"|\bMeta-RSI\b"
    r"|\bTier\s*[A-C]\b"
    r"|\b[A-Za-z0-9_-]+\.py\b"
    r"|(?<![A-Za-z0-9_])\.gz\b"
    r"|\b[A-Za-z0-9_.-]+\.gz\b)",
    re.IGNORECASE,
)

_VERSION_STRIP_RE: re.Pattern[str] = re.compile(
    r"\bV\d+\.\d+(?:\.\d+)?(?:\s*/\s*V\d+\.\d+(?:\.\d+)?)*\s*"
)
_EMPTY_PARENS_RE: re.Pattern[str] = re.compile(r"[（(]\s*[）)]")

_LEGACY_READER_TEXT_REPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"独立(?:独立)?核查质检与法证审计账本"), "独立核查与辟谣账本"),
    (re.compile(r"法证审计账本"), "独立核查账本"),
    (re.compile(r"法证"), "独立核查"),
    (re.compile(r"[（(]\s*Recursive\s+Self-Improvement(?:\s+Playbook)?\s*[）)]", re.IGNORECASE), ""),
    (re.compile(r"Recursive\s+Self-Improvement(?:\s+Playbook)?", re.IGNORECASE), "持续复盘"),
    (re.compile(r"\bMeta-RSI\b", re.IGNORECASE), "阶段复盘"),
    (re.compile(r"\bSubagents?\b", re.IGNORECASE), "独立核查模块"),
    (re.compile(r"\bTier\s*[A-C]\b(?:\s*/\s*[A-C])*", re.IGNORECASE), "分级复核"),
    (re.compile(r"\b[A-Za-z0-9_-]+\.py\b"), "站内计算模块"),
    (re.compile(r"(?:[A-Za-z0-9_.-]+)?\.gz\b", re.IGNORECASE), "归档原件"),
)


def strip_reader_version_tags(text: str) -> str:
    """Strip internal V-major.minor(.patch) version tags cleanly from reader-facing text."""
    if not text:
        return text
    out = _VERSION_STRIP_RE.sub("", text)
    out = _EMPTY_PARENS_RE.sub("", out)
    return out


def scrub_reader_legacy_text(text: str) -> str:
    """Scrub legacy internal terms and version tags from plain prose (no HTML tags)."""
    if not text:
        return text
    out = strip_reader_version_tags(text)
    for pat, repl in _LEGACY_READER_TEXT_REPS:
        out = pat.sub(repl, out)
    return out


def scrub_reader_legacy_html(html_text: str) -> str:
    """Scrub legacy internal terms and version tags in HTML text nodes only, preserving tags/URLs."""
    if not html_text:
        return html_text
    parts = re.split(r"(<[^>]+>)", html_text)
    in_skip = False
    for idx, seg in enumerate(parts):
        if idx % 2 == 1:
            low = seg.lower()
            if low.startswith(("<script", "<style")):
                in_skip = True
            elif low.startswith(("</script", "</style")):
                in_skip = False
            continue
        if in_skip or not seg:
            continue
        parts[idx] = scrub_reader_legacy_text(seg)
    return "".join(parts)


__all__ = [
    "CREDIT_RATING_EXEMPT_RE",
    "READER_INTERNAL_LEAK_RE",
    "VERSION_LEAK_RE",
    "scrub_reader_legacy_html",
    "scrub_reader_legacy_text",
    "strip_reader_version_tags",
]

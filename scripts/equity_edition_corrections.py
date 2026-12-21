"""Documented corrections to the reader view of already-sealed editions."""
from __future__ import annotations

if __package__:
    from .gir_core.correction_registry import load_correction_manifest
else:
    from gir_core.correction_registry import load_correction_manifest


_MANIFEST = load_correction_manifest("equity_edition_corrections")
_REPORT_HTML_REPLACEMENTS: dict[str, tuple[tuple[str, str], ...]] = {
    slug: tuple((str(orig), str(corr)) for orig, corr in pairs)
    for slug, pairs in _MANIFEST["payload"]["report_html_replacements"].items()
}


def correct_report_html(slug: str, body: str) -> str:
    changes = _REPORT_HTML_REPLACEMENTS.get(slug)
    if not changes:
        return body
    for original, corrected in changes:
        body = body.replace(original, corrected)
    return body

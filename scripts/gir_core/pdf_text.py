"""Unified optional PDF text extraction helper (pymupdf with legacy fitz fallback)."""

from __future__ import annotations

from typing import Any


def open_pdf_bytes(raw: bytes) -> Any:
    """Open raw PDF bytes via pymupdf (or legacy fitz alias)."""
    try:
        import pymupdf as mod
    except ImportError:
        try:
            import fitz as mod
        except ImportError as exc:
            raise RuntimeError(
                "PyMuPDF (pymupdf / fitz) is required only for live PDF annual report extraction."
            ) from exc
    return mod.open(stream=raw, filetype="pdf")

"""Shared zero-dependency core utilities for global-investment-research."""

from __future__ import annotations

from .cas import cas_path, compress_json_gz, read_cas_bytes, read_cas_json, write_cas_bytes, write_cas_json
from .json_io import canonical_bytes, canonical_dumps, read_json, safe_float, sha256_bytes, sha256_json
from .pdf_text import open_pdf_bytes
from .taxonomy import CHANNEL_IDS, CHANNEL_ROLE_TIERS, ROLE_TIER_ORDER, channel_role_tier
from .time_cst import CST, NY, UTC, edition_window, now_cst_iso, parse_edition_id, parse_iso_aware

__all__ = [
    "CHANNEL_IDS",
    "CHANNEL_ROLE_TIERS",
    "CST",
    "NY",
    "ROLE_TIER_ORDER",
    "UTC",
    "canonical_bytes",
    "canonical_dumps",
    "cas_path",
    "channel_role_tier",
    "compress_json_gz",
    "edition_window",
    "now_cst_iso",
    "open_pdf_bytes",
    "parse_edition_id",
    "parse_iso_aware",
    "read_cas_bytes",
    "read_cas_json",
    "read_json",
    "safe_float",
    "sha256_bytes",
    "sha256_json",
    "write_cas_bytes",
    "write_cas_json",
]

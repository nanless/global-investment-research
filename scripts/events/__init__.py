"""Structured in-session event claim verification package (pure stdlib)."""

from __future__ import annotations

from . import verify_event_claims
from .verify_event_claims import (
    ALLOWED_DIRECTIONS,
    ALLOWED_MECHANISM_TAGS,
    ALLOWED_SOURCE_TIERS,
    CasSourceStore,
    GOLD_ASSET_IDS,
    KNOWN_MARKET_TAGS,
    PRIMARY_SOURCE_DOMAINS,
    REJECTION_REASONS,
    extract_source_text,
    is_gold_asset,
    is_trusted_primary_domain,
    load_known_asset_universe,
    normalize_text_for_match,
    verify_event_claims as verify_claims,
)

__all__ = [
    "ALLOWED_DIRECTIONS",
    "ALLOWED_MECHANISM_TAGS",
    "ALLOWED_SOURCE_TIERS",
    "CasSourceStore",
    "GOLD_ASSET_IDS",
    "KNOWN_MARKET_TAGS",
    "PRIMARY_SOURCE_DOMAINS",
    "REJECTION_REASONS",
    "extract_source_text",
    "is_gold_asset",
    "is_trusted_primary_domain",
    "load_known_asset_universe",
    "normalize_text_for_match",
    "verify_claims",
    "verify_event_claims",
]

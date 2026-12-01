"""Zero-dependency institutional primary data provider adapters (zero-key first)."""

from __future__ import annotations

from . import cboe, cffex, fiscal_data, fred, http, lbma

__all__ = ["cboe", "cffex", "fiscal_data", "fred", "http", "lbma"]

"""Zero-dependency institutional primary data provider adapters (zero-key first)."""

from __future__ import annotations

from . import ashare_fundamentals, cboe, cffex, fiscal_data, fred, http, lbma, regional_spillover

__all__ = [
    "ashare_fundamentals",
    "cboe",
    "cffex",
    "fiscal_data",
    "fred",
    "http",
    "lbma",
    "regional_spillover",
]

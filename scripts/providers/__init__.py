"""Zero-dependency institutional primary data provider adapters (zero-key first)."""

from __future__ import annotations

from . import (
    ashare_fundamentals,
    cboe,
    cffex,
    eia_fallback,
    fiscal_data,
    fred,
    hk_fundamentals,
    http,
    lbma,
    non_us_fundamentals,
    regional_spillover,
    us_fundamentals,
)

__all__ = [
    "ashare_fundamentals",
    "cboe",
    "cffex",
    "eia_fallback",
    "fiscal_data",
    "fred",
    "hk_fundamentals",
    "http",
    "lbma",
    "non_us_fundamentals",
    "regional_spillover",
    "us_fundamentals",
]

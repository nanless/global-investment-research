"""Zero-dependency institutional primary data provider adapters (zero-key first)."""

from __future__ import annotations

import importlib
from typing import Any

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

_EXPORT_SET = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name in _EXPORT_SET:
        mod = importlib.import_module(f".{name}", __name__)
        globals()[name] = mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

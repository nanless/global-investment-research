"""LBMA official precious metals benchmark JSON adapter (zero-key)."""

from __future__ import annotations

from datetime import date
import math
from typing import Any

from .http import FetchReceipt, fetch_json

LBMA_ENDPOINTS: dict[str, str] = {
    "gold_am": "https://prices.lbma.org.uk/json/gold_am.json",
    "gold_pm": "https://prices.lbma.org.uk/json/gold_pm.json",
    "silver": "https://prices.lbma.org.uk/json/silver.json",
    "platinum_pm": "https://prices.lbma.org.uk/json/platinum_pm.json",
    "palladium_pm": "https://prices.lbma.org.uk/json/palladium_pm.json",
}


def parse_lbma_json(payload: Any, *, currency_index: int = 0) -> list[tuple[str, float]]:
    """Parse LBMA JSON `[{'d': 'YYYY-MM-DD', 'v': [usd, gbp, eur]}, ...]`."""
    if not isinstance(payload, list):
        raise ValueError("LBMA response must be a JSON list")
    out: list[tuple[str, float]] = []
    seen: set[str] = set()
    for row in payload:
        if not isinstance(row, dict):
            continue
        day_raw = row.get("d")
        vals = row.get("v")
        if not isinstance(day_raw, str) or not isinstance(vals, list) or len(vals) <= currency_index:
            continue
        val = vals[currency_index]
        if val is None or isinstance(val, bool):
            continue
        num = float(val)
        if not math.isfinite(num) or num <= 0:
            continue
        day = date.fromisoformat(day_raw.strip()).isoformat()
        if day in seen:
            continue
        seen.add(day)
        out.append((day, num))
    out.sort(key=lambda pair: pair[0])
    return out


def fetch_lbma_series(
    metal: str = "gold_pm",
    *,
    currency_index: int = 0,
    timeout: int = 20,
) -> tuple[list[tuple[str, float]], FetchReceipt]:
    if metal not in LBMA_ENDPOINTS:
        raise ValueError(f"Unsupported LBMA series: {metal!r}")
    payload, receipt = fetch_json(LBMA_ENDPOINTS[metal], timeout=timeout)
    return parse_lbma_json(payload, currency_index=currency_index), receipt

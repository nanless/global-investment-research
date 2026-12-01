"""Cboe official volatility term-structure & tail-risk CSV adapter (zero-key)."""

from __future__ import annotations

import csv
from datetime import datetime
from io import StringIO
import math
from typing import Any

from .http import FetchReceipt, fetch_bytes

CBOE_URLS: dict[str, str] = {
    "VIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "VIX9D": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX9D_History.csv",
    "VIX3M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    "VIX6M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX6M_History.csv",
    "VVIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
    "SKEW": "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv",
}


def _parse_cboe_date(raw: str) -> str:
    text = raw.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized Cboe date format: {raw!r}")


def parse_cboe_csv(raw: bytes | str, symbol: str) -> list[tuple[str, float]]:
    """Parse Cboe official daily CSV into ascending `[(YYYY-MM-DD, close), ...]`."""
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        raise ValueError(f"Cboe CSV missing headers for {symbol}")
    fields = {f.strip().upper(): f for f in reader.fieldnames if f}
    date_col = fields.get("DATE")
    close_col = fields.get("CLOSE") or fields.get(symbol.upper())
    if not date_col or not close_col:
        raise ValueError(f"Cboe CSV missing DATE/CLOSE columns for {symbol}: {reader.fieldnames}")

    out: list[tuple[str, float]] = []
    seen: set[str] = set()
    for row in reader:
        d_raw = (row.get(date_col) or "").strip()
        v_raw = (row.get(close_col) or "").strip()
        if not d_raw or not v_raw:
            continue
        val = float(v_raw)
        if not math.isfinite(val) or val <= 0:
            continue
        day = _parse_cboe_date(d_raw)
        if day in seen:
            continue
        seen.add(day)
        out.append((day, val))
    out.sort(key=lambda pair: pair[0])
    return out


def compute_vol_surface_regime(series_map: dict[str, list[tuple[str, float]]]) -> dict[str, Any]:
    """Compute options volatility term-structure & tail-risk stress indicators."""
    latest: dict[str, tuple[str, float]] = {}
    for sym, pts in series_map.items():
        if pts:
            latest[sym] = pts[-1]

    vix = latest.get("VIX")
    vix9d = latest.get("VIX9D")
    vix3m = latest.get("VIX3M")
    vvix = latest.get("VVIX")
    skew = latest.get("SKEW")

    term_ratio = round(vix[1] / vix3m[1], 4) if (vix and vix3m and vix3m[1] > 0) else None
    front_ratio = round(vix9d[1] / vix[1], 4) if (vix9d and vix and vix[1] > 0) else None

    regime = "unknown"
    if vix is not None:
        v = vix[1]
        if v >= 30.0 or (term_ratio is not None and term_ratio >= 1.05):
            regime = "acute_backwardation_stress"
        elif v >= 22.0 or (term_ratio is not None and term_ratio >= 0.98) or (vvix and vvix[1] >= 115.0):
            regime = "elevated_caution"
        else:
            regime = "calm_contango"

    return {
        "as_of_date": vix[0] if vix else None,
        "vix": vix[1] if vix else None,
        "vix9d": vix9d[1] if vix9d else None,
        "vix3m": vix3m[1] if vix3m else None,
        "vvix": vvix[1] if vvix else None,
        "skew": skew[1] if skew else None,
        "vix_to_vix3m": term_ratio,
        "vix9d_to_vix": front_ratio,
        "backwardation": bool(term_ratio is not None and term_ratio >= 1.02),
        "regime": regime,
    }


def fetch_cboe_series(symbol: str, *, timeout: int = 20) -> tuple[list[tuple[str, float]], FetchReceipt]:
    key = symbol.upper()
    if key not in CBOE_URLS:
        raise ValueError(f"Unsupported Cboe volatility series: {symbol!r}")
    raw, receipt = fetch_bytes(CBOE_URLS[key], timeout=timeout)
    return parse_cboe_csv(raw, key), receipt

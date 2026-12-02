"""Cboe official volatility term-structure & tail-risk CSV adapter (zero-key)."""

from __future__ import annotations

import csv
from datetime import date, datetime
from io import StringIO
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

from .http import FetchReceipt, fetch_bytes

if "." in (__package__ or ""):
    from ..quote_sessions import closing_quote_available
else:
    from quote_sessions import closing_quote_available

CBOE_URLS: dict[str, str] = {
    "VIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "VIX9D": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX9D_History.csv",
    "VIX3M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    "VIX6M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX6M_History.csv",
    "VVIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
    "SKEW": "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv",
}
VOL_TERM_SYMBOLS = ("VIX", "VIX3M")
VIX_TERM_EVIDENCE = "vix_term_evidence"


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

    term_ratio = round(vix[1] / vix3m[1], 4) if (vix and vix3m and vix[0] == vix3m[0] and vix3m[1] > 0) else None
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


def vol_term_evidence(series: dict, receipts: dict[str, FetchReceipt]) -> dict | None:
    """Keep the latest same-session closes and the original source receipts."""
    if any(not series.get(symbol) or symbol not in receipts for symbol in VOL_TERM_SYMBOLS):
        return None
    day, vix = series["VIX"][-1]
    day_3m, vix_3m = series["VIX3M"][-1]
    if day != day_3m:
        return None
    return {"observation_date": day,
            "vix": {"observation_date": day, "close": vix, **receipts["VIX"].as_dict()},
            "vix3m": {"observation_date": day_3m, "close": vix_3m, **receipts["VIX3M"].as_dict()}}


def snapshot_vol_term_evidence(
    gold: dict, *, cutoff_cst: str | None = None, calendar_overrides: list[dict] | None = None,
) -> dict | None:
    """Verify receipt clocks against both the Gold lock time and any earlier market cutoff."""
    try:
        evidence = gold[VIX_TERM_EVIDENCE]
        day = date.fromisoformat(evidence["observation_date"])
        if day.isoformat() != gold["vix_10d_window_end"]:
            return None
        cutoff = datetime.strptime(gold["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        if cutoff_cst is not None:
            market_cutoff = datetime.fromisoformat(cutoff_cst)
            if market_cutoff.utcoffset() is None:
                return None
            cutoff = min(cutoff, market_cutoff)
        verified: dict[str, Any] = {"observation_date": day.isoformat()}
        for symbol in VOL_TERM_SYMBOLS:
            leg = evidence[symbol.lower()]
            raw_close = leg["close"]
            url, digest, size = leg["url"], leg["source_sha256"], leg["byte_length"]
            official_url = CBOE_URLS[symbol]
            if (leg["observation_date"] != day.isoformat()
                    or type(raw_close) not in (int, float) or not math.isfinite(raw_close) or raw_close <= 0
                    or url not in (official_url, official_url.replace("cdn.cboe.com", "cdn-api.cboe.com", 1))
                    or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or type(size) is not int or size <= 0):
                return None
            received = datetime.fromisoformat(leg["received_at"])
            # Cboe's index close is 15 minutes after the corresponding US cash session.
            if (received.utcoffset() is None or received > cutoff
                    or not closing_quote_available(day.isoformat(), "us-stock", received.isoformat(),
                                                   calendar_overrides, close_delay_minutes=15)):
                return None
            verified[symbol.lower()] = {"observation_date": day.isoformat(), "close": raw_close, "url": url, "source_sha256": digest,
                                        "byte_length": size, "received_at": received.isoformat()}
        if isinstance(gold["vix_close"], bool) or float(gold["vix_close"]) != verified["vix"]["close"]:
            return None
        return verified
    except (TypeError, ValueError, KeyError, OverflowError):
        return None

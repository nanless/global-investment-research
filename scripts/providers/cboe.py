"""Cboe official volatility term-structure & tail-risk CSV adapter (zero-key)."""

from __future__ import annotations

import csv
from datetime import date, datetime
from io import StringIO
import math
import re
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from .http import FetchReceipt, fetch_bytes

if "." in (__package__ or ""):
    from ..quote_sessions import closing_quote_available
else:
    from quote_sessions import closing_quote_available

# Verified zero-key L1 Cboe official CDN endpoints (paid/404 COR1M is explicitly
# retired under L4 sunset and replaced by `compute_spdr11_realized_correlation`).
CBOE_URLS: dict[str, str] = {
    "VIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "VIX1D": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX1D_History.csv",
    "VIX9D": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX9D_History.csv",
    "VIX3M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    "VIX6M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX6M_History.csv",
    "VVIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
    "SKEW": "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv",
    "VXN": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VXN_History.csv",
    "GVZ": "https://cdn.cboe.com/api/global/us_indices/daily_prices/GVZ_History.csv",
    "OVX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/OVX_History.csv",
}
SPDR_11_SECTORS: tuple[str, ...] = (
    "XLK", "XLF", "XLV", "XLY", "XLP", "XLE", "XLI", "XLB", "XLU", "XLC", "XLRE",
)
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
    vix1d = latest.get("VIX1D")
    vix9d = latest.get("VIX9D")
    vix3m = latest.get("VIX3M")
    vvix = latest.get("VVIX")
    skew = latest.get("SKEW")
    vxn = latest.get("VXN")
    gvz = latest.get("GVZ")
    ovx = latest.get("OVX")

    term_ratio = round(vix[1] / vix3m[1], 4) if (vix and vix3m and vix[0] == vix3m[0] and vix3m[1] > 0) else None
    front_ratio = round(vix9d[1] / vix[1], 4) if (vix9d and vix and vix[1] > 0) else None
    vix1d_ratio = round(vix1d[1] / vix[1], 4) if (vix1d and vix and vix[1] > 0) else None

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
        "vix1d": vix1d[1] if vix1d else None,
        "vix9d": vix9d[1] if vix9d else None,
        "vix3m": vix3m[1] if vix3m else None,
        "vvix": vvix[1] if vvix else None,
        "skew": skew[1] if skew else None,
        "vxn": vxn[1] if vxn else None,
        "gvz": gvz[1] if gvz else None,
        "ovx": ovx[1] if ovx else None,
        "vix_to_vix3m": term_ratio,
        "vix9d_to_vix": front_ratio,
        "vix1d_to_vix": vix1d_ratio,
        "backwardation": bool(term_ratio is not None and term_ratio >= 1.02),
        "regime": regime,
    }


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = 0.0
    syy = 0.0
    sxy = 0.0
    for x, y in zip(xs, ys):
        dx = x - mx
        dy = y - my
        sxx += dx * dx
        syy += dy * dy
        sxy += dx * dy
    denom = math.sqrt(sxx * syy)
    if denom <= 1e-18 or not math.isfinite(denom):
        return None
    return max(-1.0, min(1.0, sxy / denom))


def compute_spdr11_realized_correlation(
    spdr_returns_by_code: dict[str, Sequence[Any]],
    window: int = 20,
) -> dict[str, Any]:
    """Compute average off-diagonal realized pairwise correlation across the 11 GICS SPDR ETFs.

    Zero-cost L1 replacement for the decommissioned/paid Cboe COR1M implied correlation feed.
    Accepts either plain return sequences (`{"XLK": [0.01, -0.02, ...]}`) or date-paired
    sequences (`{"XLK": [("2026-11-03", 0.01), ...]}`).
    """
    if not isinstance(window, int) or isinstance(window, bool) or window < 2:
        raise ValueError(f"window must be an integer >= 2, got {window!r}")

    normalized: dict[str, Sequence[Any]] = {
        str(k).strip().upper(): v for k, v in (spdr_returns_by_code or {}).items()
    }

    dated_mode = False
    for code in SPDR_11_SECTORS:
        seq = normalized.get(code)
        if seq:
            first = seq[0]
            if isinstance(first, (list, tuple)) and len(first) >= 2 and isinstance(first[0], str):
                dated_mode = True
            break

    aligned_returns: dict[str, list[float]] = {}
    as_of_date: str | None = None
    observations = 0

    if dated_mode:
        per_sector_map: dict[str, dict[str, float]] = {}
        for code in SPDR_11_SECTORS:
            seq = normalized.get(code) or []
            day_map: dict[str, float] = {}
            for item in seq:
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                d_str = str(item[0]).strip()[:10]
                try:
                    val = float(item[1])
                except (TypeError, ValueError):
                    continue
                if d_str and math.isfinite(val):
                    day_map[d_str] = val
            if len(day_map) >= window:
                per_sector_map[code] = day_map

        if len(per_sector_map) >= 2:
            common_dates = sorted(set.intersection(*(set(m.keys()) for m in per_sector_map.values())))
            if len(common_dates) >= window:
                tail_dates = common_dates[-window:]
                as_of_date = tail_dates[-1]
                observations = len(tail_dates)
                for code, day_map in per_sector_map.items():
                    aligned_returns[code] = [day_map[d] for d in tail_dates]
    else:
        for code in SPDR_11_SECTORS:
            seq = normalized.get(code) or []
            vals: list[float] = []
            for item in seq:
                if isinstance(item, bool):
                    continue
                try:
                    val = float(item)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(val):
                    vals.append(val)
            if len(vals) >= window:
                aligned_returns[code] = vals[-window:]
        if len(aligned_returns) >= 2:
            observations = window

    sectors_used = sorted(aligned_returns.keys())
    missing_sectors = [c for c in SPDR_11_SECTORS if c not in aligned_returns]

    if len(sectors_used) < 2 or observations < window:
        return {
            "status": "insufficient_history",
            "avg_correlation": None,
            "implied_cor1m_equiv_pct": None,
            "min_pair_correlation": None,
            "max_pair_correlation": None,
            "pair_count": 0,
            "sector_count": len(sectors_used),
            "sectors_used": sectors_used,
            "missing_sectors": missing_sectors,
            "window": window,
            "observations": observations,
            "as_of_date": as_of_date,
            "regime": "unknown",
            "method": "spdr11_equal_weight_pairwise_pearson",
            "replaces": "CBOE_COR1M_L4_SUNSET",
        }

    pair_corrs: list[float] = []
    for i in range(len(sectors_used)):
        xs = aligned_returns[sectors_used[i]]
        for j in range(i + 1, len(sectors_used)):
            ys = aligned_returns[sectors_used[j]]
            rho = _pearson_corr(xs, ys)
            if rho is not None:
                pair_corrs.append(rho)

    if not pair_corrs:
        return {
            "status": "degenerate_zero_variance",
            "avg_correlation": None,
            "implied_cor1m_equiv_pct": None,
            "min_pair_correlation": None,
            "max_pair_correlation": None,
            "pair_count": 0,
            "sector_count": len(sectors_used),
            "sectors_used": sectors_used,
            "missing_sectors": missing_sectors,
            "window": window,
            "observations": observations,
            "as_of_date": as_of_date,
            "regime": "unknown",
            "method": "spdr11_equal_weight_pairwise_pearson",
            "replaces": "CBOE_COR1M_L4_SUNSET",
        }

    avg_corr = sum(pair_corrs) / len(pair_corrs)
    if avg_corr >= 0.70:
        regime = "crisis_correlation_spike"
    elif avg_corr >= 0.50:
        regime = "elevated_co_movement"
    elif avg_corr <= 0.25:
        regime = "dispersed_stock_pickers"
    else:
        regime = "normal_dispersion"

    return {
        "status": "ok",
        "avg_correlation": round(avg_corr, 4),
        "implied_cor1m_equiv_pct": round(avg_corr * 100.0, 2),
        "min_pair_correlation": round(min(pair_corrs), 4),
        "max_pair_correlation": round(max(pair_corrs), 4),
        "pair_count": len(pair_corrs),
        "sector_count": len(sectors_used),
        "sectors_used": sectors_used,
        "missing_sectors": missing_sectors,
        "window": window,
        "observations": observations,
        "as_of_date": as_of_date,
        "regime": regime,
        "method": "spdr11_equal_weight_pairwise_pearson",
        "replaces": "CBOE_COR1M_L4_SUNSET",
    }


def fetch_cboe_series(symbol: str, *, timeout: int = 20) -> tuple[list[tuple[str, float]], FetchReceipt]:
    key = symbol.upper()
    if key.startswith("COR1M"):
        raise ValueError(
            "COR1M is decommissioned under L4 sunset (paid/404); use compute_spdr11_realized_correlation()."
        )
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

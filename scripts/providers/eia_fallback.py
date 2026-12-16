"""Zero-key EIA v2 JSON/CSV / FRED fallback, 3-2-1 crack spread & 520-day commodity archive stitcher.

Pure Python stdlib:
  1. FRED zero-key CSV spot oil/gas/copper/macro helpers (`DCOILWTICO`, `DCOILBRENTEU`,
     `DHHNGSP`, `PCOPPUSDM`, `DFII10`, `T10YIE`, `M2SL`, `CPIAUCSL`).
  2. Clean EIA v2 JSON/CSV fallback using `EIA_API_KEY` from environment (strictly redacted
     in URLs, receipts, and error strings) with zero-key FRED fallback, graceful
     stale-preservation, and institutional 3-2-1 refinery crack spread calculation.
     (Legacy OLE2/BIFF8 `.xls` binary parser and L4-sunset COMEX `.xls` URLs retired.)
  3. Deterministic offline loader & OHLCV stitcher fusing the 520-day commodity CAS archive
     (`equity/state/non_equity_commodities/latest.json` + `institutions/*.json` +
     `retail/*.json`) with `equity/state/klines/core.json` (150-bar OHLCV), with optional
     strict `as_of_date` point-in-time truncation.

Strictly read-only on repository SSOT files; deterministic when `include_live_fetch=False`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import nullcontext
import csv
from datetime import date, datetime
import gzip
from io import StringIO
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Sequence
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

from . import eia_weekly_inventory, fred
from .http import fetch_bytes, redact_secrets

if __package__ and "." in __package__:
    from ..gir_core.cas import read_cas_json
    from ..gir_core.observations import (
        available_by,
        filter_shard_document_at_cutoff,
        shard_available_for_cutoff,
    )
else:  # script-dir top-level import
    from gir_core.cas import read_cas_json
    from gir_core.observations import (
        available_by,
        filter_shard_document_at_cutoff,
        shard_available_for_cutoff,
    )

try:
    from ..state_transaction import state_read_lock
except ImportError:  # pragma: no cover
    state_read_lock = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 1. Zero-Key FRED Commodity Catalog & EIA v2 JSON/CSV Series Definitions
# ---------------------------------------------------------------------------

FRED_COMMODITY_CATALOG: dict[str, dict[str, str]] = {
    "DCOILWTICO": {
        "alias": "eia_wti",
        "name": "Crude Oil Prices: West Texas Intermediate (WTI) - Cushing, OK",
        "unit": "USD/bbl",
        "frequency": "daily",
    },
    "DCOILBRENTEU": {
        "alias": "eia_brent",
        "name": "Crude Oil Prices: Brent - Europe",
        "unit": "USD/bbl",
        "frequency": "daily",
    },
    "DHHNGSP": {
        "alias": "eia_gas",
        "name": "Henry Hub Natural Gas Spot Price",
        "unit": "USD/MMBtu",
        "frequency": "daily",
    },
    "PCOPPUSDM": {
        "alias": "fred_copper",
        "name": "Global Price of Copper (IMF/FRED)",
        "unit": "USD/mt",
        "frequency": "monthly",
    },
    "DFII10": {
        "alias": "us10y_real",
        "name": "Market Yield on U.S. Treasury Securities at 10-Year Constant Maturity, Inflation-Indexed",
        "unit": "%",
        "frequency": "daily",
    },
    "T10YIE": {
        "alias": "us10y_breakeven",
        "name": "10-Year Breakeven Inflation Rate",
        "unit": "%",
        "frequency": "daily",
    },
    "M2SL": {
        "alias": "us_m2",
        "name": "M2 Money Stock",
        "unit": "USD_B",
        "frequency": "monthly",
    },
    "CPIAUCSL": {
        "alias": "us_cpi_u",
        "name": "Consumer Price Index for All Urban Consumers",
        "unit": "index",
        "frequency": "monthly",
    },
}

EIA_V2_SERIES_BASE = "https://api.eia.gov/v2/seriesid"

# Official EIA v2 API WPSR series definitions (uses EIA_API_KEY env var when configured).
EIA_V2_WPSR_SERIES: dict[str, dict[str, str]] = {
    "crude_commercial": {
        "series_id": "PET.WCESTUS1.W",
        "series_code": "WCESTUS1",
        "name": "US Commercial Crude Oil Stocks (Excl. SPR)",
        "unit": "thousand_bbl",
    },
    "distillate_stocks": {
        "series_id": "PET.WDISTUS1.W",
        "series_code": "WDISTUS1",
        "name": "US Ending Stocks of Distillate Fuel Oil",
        "unit": "thousand_bbl",
    },
    "spr_stocks": {
        "series_id": "PET.WCSSTUS1.W",
        "series_code": "WCSSTUS1",
        "name": "US Ending Stocks of Crude Oil in Strategic Petroleum Reserve (SPR)",
        "unit": "thousand_bbl",
    },
    "refinery_utilization": {
        "series_id": "PET.WPULEUS3.W",
        "series_code": "WPULEUS3",
        "name": "US Percent Utilization of Refinery Operable Capacity",
        "unit": "pct",
    },
}

EIA_V2_TO_FRED_FALLBACK: dict[str, str] = {
    "PET.RWTC.D": "DCOILWTICO",
    "PET.RBRTE.D": "DCOILBRENTEU",
    "NG.RNGWHHD.D": "DHHNGSP",
}

BENCHMARK_17_IDS: tuple[str, ...] = (
    "cmd_XAU",
    "cmd_GC",
    "cmd_AU0",
    "cmd_Au9999",
    "cmd_AuTD",
    "cmd_XAG",
    "cmd_SI",
    "cmd_AG0",
    "cmd_AgTD",
    "cmd_XPT",
    "cmd_HG",
    "cmd_CU0",
    "cmd_OIL",
    "cmd_CL",
    "cmd_SC0",
    "cmd_NG",
    "dce_meal",
)

_DATE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"), "ymd"),
    (re.compile(r"^(\d{4})(\d{2})(\d{2})$"), "ymd"),
    (re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$"), "ymd"),
    (re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$"), "mdy"),
    (re.compile(r"^([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{4})$"), "mon_dy"),
    (re.compile(r"^(\d{1,2})-([A-Za-z]{3})-(\d{2,4})$"), "d_mon_y"),
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


# ---------------------------------------------------------------------------
# 2. Pure-Stdlib EIA v2 JSON / CSV Parsing & 3-2-1 Crack Spread Analytics
# ---------------------------------------------------------------------------

def _parse_any_date(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip().strip('"').strip("'")
    if not s:
        return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        try:
            return date.fromisoformat(s[:10]).isoformat()
        except ValueError:
            pass
    for pat, kind in _DATE_PATTERNS:
        m = pat.match(s)
        if not m:
            continue
        try:
            if kind == "ymd":
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            if kind == "mdy":
                return date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat()
            if kind == "mon_dy":
                mo = _MONTH_MAP.get(m.group(1).lower())
                if mo:
                    return date(int(m.group(3)), mo, int(m.group(2))).isoformat()
            if kind == "d_mon_y":
                mo = _MONTH_MAP.get(m.group(2).lower())
                yr = int(m.group(3))
                if yr < 100:
                    yr += 1900 if yr >= 70 else 2000
                if mo:
                    return date(yr, mo, int(m.group(1))).isoformat()
        except ValueError:
            continue
    return None


def _safe_float(raw: Any) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return v if math.isfinite(v) else None
    if isinstance(raw, str):
        s = raw.strip().replace(",", "").replace("$", "").rstrip("%")
        if not s or s in (".", "-", "--", "NA", "N/A", "null", "None"):
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def _sanitize_stale_points(
    points: Sequence[Sequence[Any]] | None,
) -> list[tuple[str, float]]:
    """Safely sanitize stale/cached `(date, value)` sequences (never crashes on None/NaN)."""
    cleaned: dict[str, float] = {}
    for row in points or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        d_iso = _parse_any_date(str(row[0]))
        v = _safe_float(row[1])
        if d_iso is not None and v is not None and math.isfinite(v):
            cleaned[d_iso] = v
    return sorted(cleaned.items())


def build_eia_v2_url(series_id: str, *, api_key: str | None = None) -> tuple[str, str]:
    """Build `(request_url, redacted_url)` for EIA v2 API using `EIA_API_KEY` env var."""
    sid = str(series_id).strip()
    if not sid:
        raise ValueError("series_id must be non-empty")
    base_url = f"{EIA_V2_SERIES_BASE}/{quote(sid, safe='.')}"
    key = (api_key if api_key is not None else os.getenv("EIA_API_KEY", "")).strip()
    if not key:
        return "", base_url
    request_url = f"{base_url}?api_key={quote(key, safe='')}"
    return request_url, redact_secrets(request_url)


def parse_eia_v2_json(raw: bytes | str | dict[str, Any]) -> list[tuple[str, float]]:
    """Parse EIA v2 JSON response into ascending `[(YYYY-MM-DD, finite_value), ...]`."""
    if isinstance(raw, (bytes, bytearray)):
        payload = json.loads(raw.decode("utf-8-sig"))
    elif isinstance(raw, str):
        payload = json.loads(raw)
    elif isinstance(raw, dict):
        payload = raw
    else:
        raise TypeError(f"Unsupported EIA v2 payload type: {type(raw).__name__}")

    pairs: dict[str, float] = {}
    resp_obj = payload.get("response") if isinstance(payload, dict) else None
    raw_rows = resp_obj.get("data") if isinstance(resp_obj, dict) else None
    rows = raw_rows if isinstance(raw_rows, list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        d_iso = _parse_any_date(str(row.get("period") or row.get("date") or ""))
        v = _safe_float(row.get("value"))
        if d_iso is not None and v is not None and math.isfinite(v):
            pairs[d_iso] = v
    if not pairs and isinstance(payload, dict) and isinstance(payload.get("series"), list):
        for s_obj in payload["series"]:
            for row in (s_obj.get("data") or []) if isinstance(s_obj, dict) else []:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    d_iso = _parse_any_date(str(row[0]))
                    v = _safe_float(row[1])
                    if d_iso is not None and v is not None and math.isfinite(v):
                        pairs[d_iso] = v
    return sorted(pairs.items())


def parse_eia_csv(raw: bytes | str) -> list[tuple[str, float]]:
    """Parse EIA CSV/TSV text (accepting finite negative spot prices) into `[(YYYY-MM-DD, value), ...]`."""
    text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    delim = "\t" if ("\t" in text[:1000] and "," not in text[:1000]) else ","
    pairs: dict[str, float] = {}
    for row in csv.reader(StringIO(text), delimiter=delim):
        if len(row) < 2:
            continue
        d_iso = _parse_any_date(row[0])
        v = _safe_float(row[1])
        if d_iso is not None and v is not None and math.isfinite(v):
            pairs[d_iso] = v
    return sorted(pairs.items())


def compute_321_crack_spread(
    wti_bbl: float,
    rbob_gal: float,
    ulsd_gal: float,
) -> dict[str, Any]:
    """Compute the institutional 3-2-1 refinery crack spread (`USD/bbl`).

    Formula (42 US gallons per barrel):
        3-2-1 Crack = (2 * (42 * RBOB) + 1 * (42 * ULSD) - 3 * WTI) / 3
                    = 28 * RBOB + 14 * ULSD - WTI
    """
    for name, val in (("wti_bbl", wti_bbl), ("rbob_gal", rbob_gal), ("ulsd_gal", ulsd_gal)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{name} must be a finite number, got {val!r}")
    wti = float(wti_bbl)
    rbob = float(rbob_gal)
    ulsd = float(ulsd_gal)
    if rbob < 0 or ulsd < 0:
        raise ValueError(f"Refined product prices must be non-negative: rbob={rbob}, ulsd={ulsd}")

    rbob_bbl = rbob * 42.0
    ulsd_bbl = ulsd * 42.0
    crack_321 = (2.0 * rbob_bbl + ulsd_bbl - 3.0 * wti) / 3.0
    gas_crack = rbob_bbl - wti
    dist_crack = ulsd_bbl - wti
    margin_pct = round((crack_321 / wti) * 100.0, 2) if wti > 0 else None

    if crack_321 >= 30.0:
        regime = "refiner_windfall"
    elif crack_321 >= 15.0:
        regime = "healthy_margin"
    elif crack_321 >= 5.0:
        regime = "compressed_margin"
    else:
        regime = "negative_or_stressed_margin"

    return {
        "wti_usd_bbl": round(wti, 4),
        "rbob_usd_gal": round(rbob, 4),
        "ulsd_usd_gal": round(ulsd, 4),
        "rbob_usd_bbl": round(rbob_bbl, 4),
        "ulsd_usd_bbl": round(ulsd_bbl, 4),
        "crack_321_usd_bbl": round(crack_321, 4),
        "gasoline_crack_usd_bbl": round(gas_crack, 4),
        "distillate_crack_usd_bbl": round(dist_crack, 4),
        "crack_margin_pct": margin_pct,
        "regime": regime,
        "unit": "USD/bbl",
    }


# ---------------------------------------------------------------------------
# 3. Live Zero-Key FRED & Redacted EIA v2 JSON/CSV Fetchers
# ---------------------------------------------------------------------------

def _redact_secret_forms(text: str, *env_names: str) -> str:
    """Redact URL query secrets plus raw and percent-encoded forms of configured API keys."""
    msg = redact_secrets(text)
    forms: set[str] = set()
    for name in env_names:
        raw_key = os.getenv(name, "").strip()
        if raw_key:
            forms.add(raw_key)
            forms.add(quote(raw_key, safe=""))
            forms.add(quote_plus(raw_key))
    for form in sorted(forms, key=len, reverse=True):
        msg = msg.replace(form, "REDACTED")
    return msg


def fetch_fred_commodity_series(
    series_id: str,
    *,
    start_date: str | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch a single FRED commodity/macro series via zero-key CSV (with optional FRED_API_KEY)."""
    meta = FRED_COMMODITY_CATALOG.get(series_id, {"name": series_id, "unit": "", "frequency": "daily"})
    try:
        points, receipt = fred.fetch_series(series_id, start_date=start_date, timeout=timeout)
        return {
            "series_id": series_id,
            "name": meta["name"],
            "unit": meta["unit"],
            "status": "ok" if points else "empty",
            "stale": False,
            "points": points,
            "latest": points[-1] if points else None,
            "receipt": receipt.as_dict(),
            "issue": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "series_id": series_id,
            "name": meta["name"],
            "unit": meta["unit"],
            "status": "error",
            "stale": True,
            "points": [],
            "latest": None,
            "receipt": None,
            "issue": _redact_secret_forms(str(exc), "FRED_API_KEY")[:180],
        }


def fetch_eia_v2_series(
    series_id: str,
    *,
    stale_fallback: Sequence[Sequence[Any]] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch an EIA v2 JSON/CSV series using `EIA_API_KEY` (strictly redacted) with FRED/stale fallback."""
    request_url, safe_url = build_eia_v2_url(series_id)
    fallback_pts = _sanitize_stale_points(stale_fallback)

    if not request_url:
        fred_sid = EIA_V2_TO_FRED_FALLBACK.get(series_id)
        if fred_sid:
            fb = fetch_fred_commodity_series(fred_sid, timeout=timeout)
            return {
                "series_id": series_id,
                "url": safe_url,
                "provider": "fred_fallback",
                "fred_series_id": fred_sid,
                "status": "fred_fallback_ok" if fb["status"] == "ok" else fb["status"],
                "stale": fb["stale"],
                "points": fb["points"],
                "latest": fb["latest"],
                "receipt": fb["receipt"],
                "issue": fb["issue"],
            }
        return {
            "series_id": series_id,
            "url": safe_url,
            "provider": "eia_v2",
            "status": "stale_preserved" if fallback_pts else "api_key_missing",
            "stale": True,
            "points": fallback_pts,
            "latest": fallback_pts[-1] if fallback_pts else None,
            "receipt": None,
            "issue": "EIA_API_KEY not set; avoided DEMO_KEY 429",
        }

    try:
        raw, receipt = fetch_bytes(request_url, timeout=timeout, retries=2)
        stripped = raw.lstrip()
        points = parse_eia_v2_json(raw) if stripped.startswith((b"{", b"[")) else parse_eia_csv(raw)
        if not points:
            raise ValueError(f"EIA v2 parser returned 0 rows for {series_id}")
        return {
            "series_id": series_id,
            "url": safe_url,
            "provider": "eia_v2",
            "status": "live_ok",
            "stale": False,
            "points": points[-260:],
            "latest": points[-1],
            "receipt": receipt.as_dict(),
            "issue": None,
        }
    except Exception as exc:  # noqa: BLE001
        err_msg = _redact_secret_forms(str(exc), "EIA_API_KEY")
        fred_sid = EIA_V2_TO_FRED_FALLBACK.get(series_id)
        if fred_sid:
            fb = fetch_fred_commodity_series(fred_sid, timeout=timeout)
            if fb["status"] == "ok":
                return {
                    "series_id": series_id,
                    "url": safe_url,
                    "provider": "fred_fallback",
                    "fred_series_id": fred_sid,
                    "status": "fred_fallback_ok",
                    "stale": False,
                    "points": fb["points"],
                    "latest": fb["latest"],
                    "receipt": fb["receipt"],
                    "issue": f"EIA v2 error ({err_msg[:120]}); served via FRED {fred_sid}",
                }
        return {
            "series_id": series_id,
            "url": safe_url,
            "provider": "eia_v2",
            "status": "stale_preserved" if fallback_pts else "unavailable",
            "stale": True,
            "points": fallback_pts,
            "latest": fallback_pts[-1] if fallback_pts else None,
            "receipt": None,
            "issue": err_msg[:180],
        }


def fetch_eia_wpsr_series(
    key: str,
    *,
    stale_fallback: Sequence[Sequence[Any]] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch an EIA WPSR inventory series via EIA v2 JSON/CSV (redacted key) with safe stale-preservation."""
    spec = EIA_V2_WPSR_SERIES.get(key)
    if not spec:
        raise KeyError(f"Unknown EIA WPSR series key: {key!r}")
    res = fetch_eia_v2_series(spec["series_id"], stale_fallback=stale_fallback, timeout=timeout)
    return {
        "key": key,
        "series_code": spec["series_code"],
        "series_id": spec["series_id"],
        "name": spec["name"],
        "unit": spec["unit"],
        "url": res["url"],
        "status": res["status"],
        "stale": res["stale"],
        "points": res["points"],
        "latest": res["latest"],
        "receipt": res["receipt"],
        "issue": res["issue"],
    }


def fetch_eia_wpsr_bundle(
    *,
    include_live_fetch: bool = False,
    stale_cache: dict[str, Sequence[Sequence[Any]]] | None = None,
    timeout: int = 12,
    overall_timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Return EIA v2 WPSR & FRED spot oil/gas bundle; strictly offline when `include_live_fetch=False`."""
    stale_cache = stale_cache or {}
    eia_v2_urls = {k: f"{EIA_V2_SERIES_BASE}/{v['series_id']}" for k, v in EIA_V2_WPSR_SERIES.items()}
    if not include_live_fetch:
        wpsr: dict[str, Any] = {}
        for key, spec in EIA_V2_WPSR_SERIES.items():
            pts = _sanitize_stale_points(stale_cache.get(key))
            wpsr[key] = {
                "key": key,
                "series_code": spec["series_code"],
                "series_id": spec["series_id"],
                "name": spec["name"],
                "unit": spec["unit"],
                "url": eia_v2_urls[key],
                "status": "offline_cached" if pts else "offline_deferred",
                "stale": not bool(pts),
                "points": pts,
                "latest": pts[-1] if pts else None,
                "receipt": None,
                "issue": None if pts else "include_live_fetch=False (deterministic offline mode)",
            }
        return {
            "mode": "offline",
            "wpsr": wpsr,
            "fred_spot": {},
            "eia_v2_urls": eia_v2_urls,
            "fred_series_ids": ["DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM"],
        }

    # Concurrent live fetch with strict overall wall-clock budget
    wpsr = {}
    fred_spot: dict[str, dict[str, Any]] = {}
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        wpsr_futs = {
            pool.submit(
                fetch_eia_wpsr_series, key, stale_fallback=stale_cache.get(key), timeout=timeout
            ): key
            for key in EIA_V2_WPSR_SERIES
        }
        fred_futs = {
            pool.submit(fetch_fred_commodity_series, sid, timeout=timeout): sid
            for sid in ("DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM")
        }
        all_futs = list(wpsr_futs) + list(fred_futs)
        done, _ = wait(all_futs, timeout=overall_timeout_s)

        for fut, key in wpsr_futs.items():
            if fut in done:
                wpsr[key] = fut.result()
            else:
                fut.cancel()
                spec = EIA_V2_WPSR_SERIES[key]
                pts = _sanitize_stale_points(stale_cache.get(key))
                wpsr[key] = {
                    "key": key,
                    "series_code": spec["series_code"],
                    "series_id": spec["series_id"],
                    "name": spec["name"],
                    "unit": spec["unit"],
                    "url": eia_v2_urls[key],
                    "status": "stale_preserved" if pts else "timeout",
                    "stale": True,
                    "points": pts,
                    "latest": pts[-1] if pts else None,
                    "receipt": None,
                    "issue": f"overall_timeout_s={overall_timeout_s} exceeded",
                }
        for fut, sid in fred_futs.items():
            alias = FRED_COMMODITY_CATALOG[sid]["alias"]
            if fut in done:
                fred_spot[alias] = fut.result()
            else:
                fut.cancel()
                meta = FRED_COMMODITY_CATALOG[sid]
                fred_spot[alias] = {
                    "series_id": sid,
                    "name": meta["name"],
                    "unit": meta["unit"],
                    "status": "timeout",
                    "stale": True,
                    "points": [],
                    "latest": None,
                    "receipt": None,
                    "issue": f"overall_timeout_s={overall_timeout_s} exceeded",
                }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return {
        "mode": "live",
        "wpsr": wpsr,
        "fred_spot": fred_spot,
        "eia_v2_urls": eia_v2_urls,
        "fred_series_ids": ["DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM"],
    }


# ---------------------------------------------------------------------------
# 4. Deterministic Commodity CAS Archive Loader & 520d+150d OHLCV Stitcher
# ---------------------------------------------------------------------------

def _read_cas_payload(folder: Path, sha: str) -> dict[str, Any]:
    return dict(read_cas_json(folder, sha))


def _load_latest_subdir_json(
    folder: Path,
    *,
    preferred_snapshot_sha: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any] | None:
    """Deterministically load newest JSON inside `institutions/` or `retail/` by `(captured_at, filename)`."""
    if not folder.is_dir():
        return None
    latest_ptr = folder / "latest.json"
    if latest_ptr.is_file():
        try:
            ptr = json.loads(latest_ptr.read_text(encoding="utf-8"))
            sha = ptr.get("sha256")
            if isinstance(sha, str) and len(sha) == 64:
                doc = _read_cas_payload(folder, sha)
                if (cutoff is None or available_by(cutoff, received_at=doc.get("captured_at"))) and (
                    not preferred_snapshot_sha or doc.get("price_snapshot_sha256") == preferred_snapshot_sha
                ):
                    return doc
        except Exception:  # noqa: BLE001
            pass

    candidates: list[tuple[int, str, str, dict[str, Any]]] = []
    for path in sorted(folder.iterdir()):
        if path.name == "latest.json":
            continue
        if not (path.name.endswith(".json") or path.name.endswith(".json.gz")):
            continue
        try:
            raw = gzip.decompress(path.read_bytes()) if path.name.endswith(".json.gz") else path.read_bytes()
            doc = json.loads(raw.decode("utf-8"))
            if not isinstance(doc, dict):
                continue
            cap = str(doc.get("captured_at") or "")
            if cutoff is not None and not available_by(cutoff, received_at=cap):
                continue
            sha_match = 1 if (preferred_snapshot_sha and doc.get("price_snapshot_sha256") == preferred_snapshot_sha) else 0
            candidates.append((sha_match, cap, path.name, doc))
        except Exception:  # noqa: BLE001
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[-1][3]


def _months_apart(ym_front: str, ym_back: str) -> int:
    y1, m1 = int(ym_front[:2]), int(ym_front[2:4])
    y2, m2 = int(ym_back[:2]), int(ym_back[2:4])
    return (y2 - y1) * 12 + (m2 - m1)


def compute_shfe_curve_history(
    shfe_records: Sequence[dict[str, Any]],
    *,
    max_date: str | None = None,
) -> dict[str, Any]:
    """Compute 260-day top-2-OI annualized roll yield history & latest curve metrics per SHFE product."""
    history: dict[str, list[tuple[str, float]]] = {}
    latest_summary: dict[str, dict[str, Any]] = {}
    valid_days = 0

    ordered_records = sorted(
        (r for r in shfe_records if isinstance(r, dict) and r.get("date")),
        key=lambda r: str(r.get("date") or ""),
    )
    for rec in ordered_records:
        products = rec.get("products")
        day = str(rec.get("date") or "")[:10]
        if not isinstance(products, dict) or not day:
            continue
        if max_date is not None and day > max_date:
            continue
        valid_days += 1
        for prod, contracts in products.items():
            valid = [
                c for c in contracts
                if isinstance(c, list) and len(c) >= 4 and c[1] and c[1] > 0 and c[2] is not None and c[2] > 0
            ]
            if len(valid) < 2:
                continue
            top2 = sorted(valid, key=lambda c: int(c[2]), reverse=True)[:2]
            top2.sort(key=lambda c: str(c[0]))
            m_front, p_front, oi_front = str(top2[0][0]), float(top2[0][1]), int(top2[0][2])
            m_back, p_back, oi_back = str(top2[1][0]), float(top2[1][1]), int(top2[1][2])
            md = _months_apart(m_front, m_back)
            if md <= 0 or p_back <= 0:
                continue
            ann_roll_pct = ((p_front / p_back) ** (12.0 / md) - 1.0) * 100.0
            if not math.isfinite(ann_roll_pct):
                continue
            history.setdefault(prod, []).append((day, round(ann_roll_pct, 4)))
            prev = latest_summary.get(prod)
            if prev is None or day >= str(prev.get("date") or ""):
                latest_summary[prod] = {
                    "date": day,
                    "front_contract": m_front,
                    "front_settle": p_front,
                    "front_oi": oi_front,
                    "deferred_contract": m_back,
                    "deferred_settle": p_back,
                    "deferred_oi": oi_back,
                    "months_apart": md,
                    "roll_yield_ann_pct": round(ann_roll_pct, 2),
                    "curve_structure": "backwardation" if ann_roll_pct > 0 else "contango",
                }

    for prod, pts in history.items():
        pts.sort(key=lambda x: x[0])
        if prod in latest_summary and pts:
            vals = [v for _, v in pts]
            cur = vals[-1]
            pctile = 100.0 * sum(1 for v in vals if v <= cur) / len(vals)
            latest_summary[prod]["history_sessions"] = len(vals)
            latest_summary[prod]["roll_pctile"] = round(pctile, 1)

    return {
        "valid_sessions": valid_days,
        "latest": latest_summary,
        "history": history,
    }


def compute_shfe_warehouse_history(
    stock_records: Sequence[dict[str, Any]],
    *,
    max_date: str | None = None,
) -> dict[str, Any]:
    """Compute 230-day SHFE registered warehouse stock history & scarcity percentiles."""
    history: dict[str, list[tuple[str, int, int]]] = {}
    valid_days = 0
    for rec in stock_records:
        stocks = rec.get("stocks")
        day = str(rec.get("date") or "")[:10]
        if not isinstance(stocks, dict) or not day:
            continue
        if max_date is not None and day > max_date:
            continue
        valid_days += 1
        for prod, vals in stocks.items():
            if isinstance(vals, list) and len(vals) >= 2:
                try:
                    qty = int(vals[0])
                    chg = int(vals[1])
                except (TypeError, ValueError):
                    continue
                if qty >= 0:
                    history.setdefault(prod, []).append((day, qty, chg))

    latest_summary: dict[str, dict[str, Any]] = {}
    for prod, pts in history.items():
        pts.sort(key=lambda x: x[0])
        qtys = [q for _, q, _ in pts]
        day, cur_q, cur_chg = pts[-1]
        pctile = 100.0 * sum(1 for q in qtys if q <= cur_q) / len(qtys)
        mu = sum(qtys) / len(qtys)
        sd = math.sqrt(sum((q - mu) ** 2 for q in qtys) / max(1, len(qtys) - 1))
        z = (cur_q - mu) / sd if sd > 1e-9 else 0.0
        latest_summary[prod] = {
            "date": day,
            "quantity": cur_q,
            "daily_change": cur_chg,
            "history_sessions": len(qtys),
            "percentile": round(pctile, 1),
            "z_score": round(z, 3),
            "squeeze_alert": pctile <= 5.0 and cur_q > 0,
        }

    return {
        "valid_sessions": valid_days,
        "latest": latest_summary,
        "history": history,
    }


def compute_cot_analytics(
    indicators: Sequence[dict[str, Any]],
    *,
    max_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute 137-week CFTC Disaggregated Managed Money net positions, % OI, and percentiles."""
    out: dict[str, dict[str, Any]] = {}
    for ind in indicators:
        iid = str(ind.get("id") or "")
        if not iid.startswith("cot_"):
            continue
        pts = ind.get("points") or []
        parsed: list[tuple[str, int, float, int]] = []
        for row in pts:
            if not isinstance(row, list) or len(row) < 4:
                continue
            day = str(row[0])[:10]
            if max_date is not None and day > max_date:
                continue
            lng, sht, oi = int(row[1]), int(row[2]), int(row[3])
            net = lng - sht
            net_oi_pct = (100.0 * net / oi) if oi > 0 else 0.0
            parsed.append((day, net, net_oi_pct, oi))
        if not parsed:
            continue
        parsed.sort(key=lambda x: x[0])
        cur_day, cur_net, cur_oi_pct, cur_oi = parsed[-1]
        pct_series = [x[2] for x in parsed]
        net_series = [x[1] for x in parsed]
        pctile_oi = 100.0 * sum(1 for v in pct_series if v <= cur_oi_pct) / len(pct_series)
        pctile_net = 100.0 * sum(1 for v in net_series if v <= cur_net) / len(net_series)
        mu = sum(pct_series) / len(pct_series)
        sd = math.sqrt(sum((v - mu) ** 2 for v in pct_series) / max(1, len(pct_series) - 1))
        z = (cur_oi_pct - mu) / sd if sd > 1e-9 else 0.0
        out[iid] = {
            "id": iid,
            "name": ind.get("name"),
            "latest_date": cur_day,
            "weeks": len(parsed),
            "net_lots": cur_net,
            "open_interest": cur_oi,
            "net_oi_pct": round(cur_oi_pct, 2),
            "pctile_oi": round(pctile_oi, 1),
            "pctile_net": round(pctile_net, 1),
            "z_score": round(z, 3),
            "history": parsed,
        }
    return out


def compute_seasonal_inventory_analytics(
    points: Sequence[Sequence[Any]],
    *,
    max_date: str | None = None,
) -> dict[str, Any] | None:
    """Compute same-week seasonal mean & z-score with circular ISO year-boundary week wrap."""
    clean: list[tuple[str, float]] = []
    for row in points:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            day = str(row[0])[:10]
            if max_date is not None and day > max_date:
                continue
            v = _safe_float(row[1])
            if v is not None and math.isfinite(v) and v >= 0.0:
                clean.append((day, v))
    if len(clean) < 10:
        return None
    clean.sort(key=lambda x: x[0])
    cur_day, cur_val = clean[-1]
    cur_wk = date.fromisoformat(cur_day).isocalendar().week

    def _wk_near(d_iso: str) -> bool:
        w = date.fromisoformat(d_iso).isocalendar().week
        diff = abs(w - cur_wk)
        return min(diff, abs(52 - diff), abs(53 - diff)) <= 1

    same_wk_vals = [v for d, v in clean[:-1] if _wk_near(d)]
    if len(same_wk_vals) < 2:
        same_wk_vals = [v for _, v in clean[:-1]]
    mu = sum(same_wk_vals) / len(same_wk_vals)
    sd = math.sqrt(sum((v - mu) ** 2 for v in same_wk_vals) / max(1, len(same_wk_vals) - 1))
    diff = cur_val - mu
    z = diff / sd if sd > 1e-9 else 0.0
    return {
        "latest_date": cur_day,
        "latest_value": round(cur_val, 2),
        "same_week_mean": round(mu, 2),
        "diff_vs_seasonal": round(diff, 2),
        "seasonal_z": round(z, 3),
        "weeks": len(clean),
        "history": clean,
    }


def archived_real_yield_points(indicator, *, max_date=None):
    """Load the retained real yield points before applying any fallback."""
    real_yield_map: dict[str, float] = {}
    for r in indicator.get("points") or []:
        if isinstance(r, list) and len(r) >= 2:
            day = str(r[0])[:10]
            if max_date is not None and day > max_date:
                continue
            v = _safe_float(r[1])
            if v is not None:
                real_yield_map[day] = v
    return real_yield_map


def is_gold_only_receipt(payload):
    """D1 daily-price receipts share the store, but cannot settle broad commodity trials."""
    return payload.get("purpose") == "gold_d1_completed_ny_sessions"


def select_commodity_archive(folder, cutoff, *, pointer, reader):
    """Read the eligible snapshot through the caller's closure-aware object reader."""
    digest = str(pointer["sha256"])
    if cutoff is None or available_by(cutoff, received_at=pointer.get("captured_at")):
        payload = reader(digest)
        if is_gold_only_receipt(payload):
            raise ValueError("商品资料指针不能指向黄金单项凭证")
        if pointer.get("captured_at") != payload.get("captured_at"):
            raise ValueError("商品归档指针与收件时间不符")
        return digest, payload
    candidates = []
    for path in sorted(folder.glob("*.json")):
        if path.stem == digest or not re.fullmatch(r"[a-f0-9]{64}", path.stem):
            continue
        candidate = reader(path.stem)
        if is_gold_only_receipt(candidate):
            continue
        captured = candidate.get("captured_at")
        if available_by(cutoff, received_at=captured):
            candidates.append((datetime.fromisoformat(captured), path.stem, candidate))
    if not candidates:
        raise ValueError("该刊截点缺少商品归档")
    _, digest, payload = max(candidates)
    return digest, payload


def _inventory_history(record, series, unit, max_date):
    """The dated weekly release is never an inventory history."""
    if "release_source_bytes_b64" in record or record.get("unit") != unit:
        return None
    url = record.get("url")
    if not isinstance(url, str):
        return None
    try:
        source = urlsplit(url)
    except ValueError:
        return None
    if (source.scheme, source.netloc, source.path) != ("https", "api.eia.gov", f"/v2/seriesid/{series}"):
        return None
    return compute_seasonal_inventory_analytics(record.get("points") or [], max_date=max_date)


def load_commodity_archive(
    repo_root: Path,
    *,
    max_date: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any]:
    """Load the full `equity/state/non_equity_commodities/` CAS archive + institutions + retail.

    When `max_date` (ISO YYYY-MM-DD) is provided, strictly truncates all time series `<= max_date`.
    """
    repo = Path(repo_root).resolve()
    nec_dir = repo / "equity/state/non_equity_commodities"
    lock_ctx = state_read_lock(repo) if state_read_lock is not None else nullcontext()

    with lock_ctx:
        latest_path = nec_dir / "latest.json"
        if not latest_path.is_file():
            raise FileNotFoundError(f"Missing {latest_path}")
        ptr = json.loads(latest_path.read_text(encoding="utf-8"))
        sha, payload = select_commodity_archive(
            nec_dir, cutoff, pointer=ptr, reader=lambda digest: _read_cas_payload(nec_dir, digest),
        )
        institutions = _load_latest_subdir_json(
            nec_dir / "institutions", preferred_snapshot_sha=sha, cutoff=cutoff,
        )
        retail = _load_latest_subdir_json(nec_dir / "retail", cutoff=cutoff)

    def visible(record):
        return cutoff is None or available_by(cutoff, received_at=record.get("received_at"))

    # Truncate daily pairs if max_date set
    raw_daily = payload.get("daily") or {}
    daily: dict[str, Any] = {}
    for k, rec in raw_daily.items():
        if not isinstance(rec, dict):
            continue
        pairs = (rec.get("pairs") or []) if visible(rec) else []
        if max_date is not None:
            pairs = [p for p in pairs if isinstance(p, (list, tuple)) and len(p) >= 2 and str(p[0])[:10] <= max_date]
        daily[k] = {**rec, "pairs": pairs}

    indicators = [row for row in payload.get("indicators") or [] if visible(row) or row.get("issue")]
    ind_by_id = {str(ind.get("id")): ind for ind in indicators if isinstance(ind, dict)}
    cot_analytics = compute_cot_analytics(indicators, max_date=max_date)

    gas_inv_ind = ind_by_id.get("gas_inventory") or {}
    gas_inv = _inventory_history(gas_inv_ind, "NG.NW2_EPG0_SWO_R48_BCF.W", "十亿立方英尺", max_date)

    oil_inv_ind = ind_by_id.get("oil_inventory") or {}
    oil_inv = _inventory_history(oil_inv_ind, "PET.WCESTUS1.W", "千桶", max_date)
    oil_inv_issue = oil_inv_ind.get("issue")
    weekly_releases = {}
    for identifier, indicator in (("oil_inventory", oil_inv_ind), ("gas_inventory", gas_inv_ind)):
        release = eia_weekly_inventory.indicator_source(indicator, cutoff=cutoff)
        if release is not None and (max_date is None or release["observation_date"] <= max_date):
            weekly_releases[identifier] = release

    real_yield_map = archived_real_yield_points(ind_by_id.get("real_yield") or {}, max_date=max_date)
    # Fallback 1: non_equity_rates verified US Treasury 10Y TIPS curve (daily CSV archive)
    if len(real_yield_map) < 20:
        try:
            from scripts import non_equity_rates as _ner

            ner_obs = _ner.settlement_observations(repo, known_at=cutoff)
            tips_10y = (ner_obs.get("series") or {}).get("tips_10Y") or {}
            if isinstance(tips_10y, dict):
                for day, val in tips_10y.items():
                    d_str = str(day)[:10]
                    if max_date is not None and d_str > max_date:
                        continue
                    fv = _safe_float(val)
                    if fv is not None and d_str not in real_yield_map:
                        real_yield_map[d_str] = fv
        except Exception:
            pass
    # Fallback 2: core.json rate_DFII10 K-line archive
    if len(real_yield_map) < 20:
        core_path = repo / "equity" / "state" / "klines" / "core.json"
        if core_path.is_file():
            try:
                core_doc = json.loads(core_path.read_text(encoding="utf-8"))
                if cutoff is not None:
                    if shard_available_for_cutoff(
                        cutoff,
                        edition_id=core_doc.get("edition_id"),
                        generated_at=core_doc.get("generated_at_cst"),
                    ):
                        core_doc = filter_shard_document_at_cutoff(core_doc, cutoff)
                    else:
                        core_doc = {}
                dfii_bars = ((core_doc.get("series") or {}).get("rate_DFII10") or {}).get("bars") or []
                for bar in dfii_bars:
                    if isinstance(bar, (list, tuple)) and len(bar) >= 5:
                        d_str = str(bar[0])[:10]
                        if max_date is not None and d_str > max_date:
                            continue
                        fv = _safe_float(bar[4])
                        if fv is not None and d_str not in real_yield_map:
                            real_yield_map[d_str] = fv
            except (OSError, ValueError):
                pass
    real_yield_pts = sorted(real_yield_map.items(), key=lambda x: x[0])

    safe_reserves: dict[str, Any] | None = None
    gld_tonnes: dict[str, Any] | None = None
    gld_signals: list[tuple[str, bool]] = []
    if isinstance(institutions, dict):
        for row in institutions.get("rows") or []:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or "")
            if rid == "china_official_reserves":
                pts = row.get("points") or []
                if max_date is not None:
                    pts = [p for p in pts if isinstance(p, list) and len(p) >= 2 and str(p[0])[:10] <= max_date]
                safe_reserves = dict(row)
                safe_reserves["points"] = pts
                if pts:
                    safe_reserves["value"] = float(pts[-1][1])
                    safe_reserves["observed_on"] = str(pts[-1][0])[:10]
                    if len(pts) >= 2:
                        safe_reserves["change"] = round(float(pts[-1][1]) - float(pts[-2][1]), 2)
                    if len(pts) >= 13 and float(pts[-13][1]) > 0:
                        safe_reserves["yoy_pct"] = round((float(pts[-1][1]) / float(pts[-13][1]) - 1.0) * 100.0, 2)
            elif rid == "gld_tonnes":
                gld_tonnes = dict(row)
        for pair in institutions.get("gld_signals") or []:
            if isinstance(pair, list) and len(pair) >= 2:
                day = str(pair[0])[:10]
                if max_date is not None and day > max_date:
                    continue
                gld_signals.append((day, bool(pair[1])))
        gld_signals.sort(key=lambda x: x[0])

    shfe_curves = compute_shfe_curve_history([row for row in payload.get("shfe") or [] if visible(row)], max_date=max_date)
    shfe_warehouses = compute_shfe_warehouse_history([row for row in payload.get("stocks") or [] if visible(row)], max_date=max_date)

    wb_doc = payload.get("worldbank") or {}
    raw_wb = (wb_doc.get("series") or {}) if visible(wb_doc) else {}
    worldbank_series: dict[str, list[Any]] = {}
    for k, rows in raw_wb.items():
        if max_date is not None:
            worldbank_series[k] = [r for r in rows if isinstance(r, list) and len(r) >= 2 and str(r[0])[:10] <= max_date]
        else:
            worldbank_series[k] = list(rows)

    return {
        "archive_sha256": sha,
        "captured_at": payload.get("captured_at"),
        "daily": daily,
        "intraday": payload.get("intraday") or {},
        "shfe_curves": shfe_curves,
        "shfe_warehouses": shfe_warehouses,
        "cot": cot_analytics,
        "gas_inventory": gas_inv,
        "oil_inventory": oil_inv,
        "oil_inventory_issue": oil_inv_issue,
        "weekly_inventory_releases": weekly_releases,
        "real_yield_series": real_yield_pts,
        "worldbank": worldbank_series,
        "safe_reserves": safe_reserves,
        "gld_tonnes": gld_tonnes,
        "gld_signals": gld_signals,
        "retail_quotes": (retail or {}).get("rows") or [],
        "signed_gold": payload.get("signed_gold") or {},
    }


def stitch_benchmark_ohlcv(
    nec_pairs: Sequence[Sequence[Any]] | None,
    core_bars: Sequence[Sequence[Any]] | None,
    *,
    max_date: str | None = None,
    allow_nonpositive: bool = False,
    selected_origins: dict[str, str] | None = None,
    nonpositive_breaks: list[str] | None = None,
) -> list[list[Any]]:
    """Stitch 520-day close archive with 150-day OHLCV bars (core OHLCV overrides overlapping dates)."""
    merged: dict[str, list[Any]] = {}
    breaks = set()
    for row in nec_pairs or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        day = str(row[0])[:10]
        if max_date is not None and day > max_date:
            continue
        c = _safe_float(row[1])
        if c is None or not math.isfinite(c):
            continue
        if not allow_nonpositive and c <= 0:
            breaks.add(day)
            continue
        merged[day] = [day, c, c, c, c, 0]
        if selected_origins is not None:
            selected_origins[day] = "archive"

    for bar in core_bars or []:
        if not isinstance(bar, (list, tuple)) or len(bar) < 5:
            continue
        day = str(bar[0])[:10]
        if max_date is not None and day > max_date:
            continue
        o, h, l, c = (_safe_float(bar[i]) for i in range(1, 5))
        if None in (o, h, l, c):
            continue
        assert o is not None and h is not None and l is not None and c is not None
        if not allow_nonpositive and min(o, h, l, c) <= 0:
            breaks.add(day)
            continue
        vol = _safe_float(bar[5]) if len(bar) >= 6 else 0.0
        merged[day] = [day, o, max(h, o, c), min(l, o, c), c, vol if vol is not None else 0.0]
        if selected_origins is not None:
            selected_origins[day] = "core"

    last_break = max(breaks, default="")
    if nonpositive_breaks is not None:
        nonpositive_breaks.extend(sorted(breaks))
    return [merged[d] for d in sorted(merged) if d > last_break]


_SGE_BENCHMARKS = {"cmd_Au9999": "Au99.99", "cmd_AuTD": "Au(T+D)", "cmd_AgTD": "Ag(T+D)"}


def _benchmark_archive_point(archive, kid, record, day, cutoff):
    value = next((_safe_float(pair[1]) for pair in record.get("pairs") or []
                  if isinstance(pair, (list, tuple)) and len(pair) >= 2 and pair[0] == day), None)
    if value is None:
        return None
    point = {"value": value, "observed_on": day, "source": record.get("url"),
             "received_at": record.get("received_at"), "source_sha256": record.get("source_sha256"),
             "archive_sha256": archive.get("archive_sha256"), "archive_written_at": archive.get("captured_at")}
    try:
        receipt = datetime.fromisoformat(point["received_at"])
        captured = datetime.fromisoformat(point["archive_written_at"])
        url = urlsplit(point["source"])
        has_receipt = (
            not record.get("issue") and receipt <= captured and date.fromisoformat(day) <= receipt.date()
            and re.fullmatch(r"[0-9a-f]{64}", point["source_sha256"])
            and url.scheme == "https" and bool(url.hostname) and not url.username and not url.password
            and available_by(cutoff, received_at=receipt)
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        has_receipt = False
    point["known_by_cutoff"] = bool(has_receipt)
    point["official_exchange_receipt"] = bool(
        has_receipt and kid in _SGE_BENCHMARKS and url.hostname == "www.sge.com.cn"
        and url.path == "/graph/Dailyhq" and parse_qs(url.query).get("instid") == [_SGE_BENCHMARKS[kid]]
    )
    # This archive retains a normalized point and the source response digest.
    return point


def build_stitched_commodity_universe(
    repo_root: Path,
    *,
    core_klines: dict[str, Any] | None = None,
    include_live_fetch: bool = False,
    max_date: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any]:
    """Build the unified 520d+150d stitched benchmark universe + archive analytics + EIA fallback status."""
    repo = Path(repo_root).resolve()
    archive = load_commodity_archive(repo, max_date=max_date, cutoff=cutoff)
    if core_klines is None:
        core_path = repo / "equity/state/klines/core.json"
        lock_ctx = state_read_lock(repo) if state_read_lock is not None else nullcontext()
        with lock_ctx:
            core_klines = json.loads(core_path.read_text(encoding="utf-8")) if core_path.is_file() else {}

    if cutoff is None:
        bounded_core = core_klines or {}
    elif isinstance(core_klines, dict) and shard_available_for_cutoff(
        cutoff,
        edition_id=core_klines.get("edition_id"),
        generated_at=core_klines.get("generated_at_cst"),
    ):
        bounded_core = filter_shard_document_at_cutoff(core_klines, cutoff)
    else:
        bounded_core = {}
    core_series = bounded_core.get("series") or {}
    daily = archive["daily"]

    stitched_benchmarks: dict[str, list[list[Any]]] = {}
    stitch_stats: dict[str, dict[str, Any]] = {}
    selected_last = {}
    for kid in BENCHMARK_17_IDS:
        daily_record = daily.get(kid) or {}
        core_record = core_series.get(kid) or {}
        nec_pairs = daily_record.get("pairs") or []
        core_bars = core_record.get("bars") or []
        selected_origins = {}
        breaks = []
        bars = stitch_benchmark_ohlcv(nec_pairs, core_bars, max_date=max_date,
                                     selected_origins=selected_origins, nonpositive_breaks=breaks)
        stitched_benchmarks[kid] = bars
        if bars:
            day, value = bars[-1][0], bars[-1][4]
            basis = selected_origins[day]
            selected = {"basis": basis, "observed_on": day, "value": value}
            archive_point = _benchmark_archive_point(archive, kid, daily_record, day, cutoff)
            if basis == "core":
                selected["series_written_at"] = (core_klines or {}).get("generated_at_cst")
                selected["provider"] = core_record.get("provider")
                if archive_point:
                    selected["comparison_point"] = {**archive_point, "same_value": archive_point["value"] == value}
            elif archive_point:
                selected["selected_receipt"] = archive_point
            selected_last[kid] = selected
        else:
            selected_last[kid] = {"basis": "missing", "value": None}
        if breaks:
            selected_last[kid]["recent_nonpositive_barrier"] = breaks[-1]
        stitch_stats[kid] = {
            "total_bars": len(bars),
            "nec_close_bars": len(nec_pairs),
            "core_ohlcv_bars": len(core_bars),
            "start_date": bars[0][0] if bars else None,
            "end_date": bars[-1][0] if bars else None,
            "last_close": bars[-1][4] if bars else None,
        }

    aux_series: dict[str, list[list[Any]]] = {}
    for aux_id in ("cmd_XPD", "sge_pt", "sge_au100", "eia_gas"):
        pairs = (daily.get(aux_id) or {}).get("pairs") or []
        if pairs:
            aux_series[aux_id] = stitch_benchmark_ohlcv(pairs, None, max_date=max_date)

    eia_api_issues = {
        k: (daily.get(k) or {}).get("issue")
        for k in ("eia_wti", "eia_brent")
        if (daily.get(k) or {}).get("issue")
    }
    if archive.get("oil_inventory_issue"):
        eia_api_issues["oil_inventory"] = archive["oil_inventory_issue"]

    stale_cache: dict[str, Sequence[Sequence[Any]]] = {}
    if archive.get("oil_inventory") and archive["oil_inventory"].get("history"):
        stale_cache["crude_commercial"] = archive["oil_inventory"]["history"]

    eia_fallback = fetch_eia_wpsr_bundle(
        include_live_fetch=include_live_fetch and cutoff is None,
        stale_cache=stale_cache,
    )
    eia_fallback["archive_api_429_issues"] = eia_api_issues

    return {
        "archive": archive,
        "stitched_benchmarks": stitched_benchmarks,
        "stitch_stats": stitch_stats,
        "selected_last": selected_last,
        "aux_series": aux_series,
        "eia_fallback": eia_fallback,
    }

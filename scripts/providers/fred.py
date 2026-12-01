"""FRED official macroeconomic & credit spread adapter (zero-key CSV + optional API key)."""

from __future__ import annotations

import csv
from datetime import date
from io import StringIO
import math
import os
from typing import Any
from urllib.parse import urlencode

from .http import FetchReceipt, fetch_bytes, fetch_json

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"

# Institutional macro, real-rate, credit OAS & liquidity catalog (all available zero-key).
CATALOG: dict[str, dict[str, str]] = {
    "DGS2": {"name": "US 2Y Treasury Yield", "unit": "%", "basis": "yield"},
    "DGS10": {"name": "US 10Y Treasury Yield", "unit": "%", "basis": "yield"},
    "DGS30": {"name": "US 30Y Treasury Yield", "unit": "%", "basis": "yield"},
    "DFII5": {"name": "US 5Y TIPS Real Yield", "unit": "%", "basis": "yield"},
    "DFII10": {"name": "US 10Y TIPS Real Yield", "unit": "%", "basis": "yield"},
    "T10Y2Y": {"name": "US 10Y-2Y Term Spread", "unit": "%", "basis": "spread"},
    "T5YIE": {"name": "US 5Y Breakeven Inflation", "unit": "%", "basis": "yield"},
    "T10YIE": {"name": "US 10Y Breakeven Inflation", "unit": "%", "basis": "yield"},
    "T5YIFR": {"name": "US 5Y5Y Forward Inflation Expectation", "unit": "%", "basis": "yield"},
    "THREEFYTP10": {"name": "US 10Y Term Premium (Kim-Wright)", "unit": "%", "basis": "spread"},
    "BAMLC0A0CM": {"name": "ICE BofA US IG Corporate OAS", "unit": "%", "basis": "spread"},
    "BAMLC0A4CBBB": {"name": "ICE BofA US BBB Corporate OAS", "unit": "%", "basis": "spread"},
    "BAMLH0A0HYM2": {"name": "ICE BofA US High Yield OAS", "unit": "%", "basis": "spread"},
    "BAMLH0A3HYC": {"name": "ICE BofA US CCC & Lower HY OAS", "unit": "%", "basis": "spread"},
    "BAMLHE00EHYIOAS": {"name": "ICE BofA Euro High Yield OAS", "unit": "%", "basis": "spread"},
    "BAMLEMCBPIOAS": {"name": "ICE BofA EM Corporate Plus OAS", "unit": "%", "basis": "spread"},
    "DTWEXBGS": {"name": "Nominal Broad US Dollar Index", "unit": "index", "basis": "index"},
    "SOFR": {"name": "Secured Overnight Financing Rate", "unit": "%", "basis": "yield"},
    "IORB": {"name": "Interest Rate on Reserve Balances", "unit": "%", "basis": "yield"},
    "EFFR": {"name": "Effective Federal Funds Rate", "unit": "%", "basis": "yield"},
    "ECBDFR": {"name": "ECB Deposit Facility Rate", "unit": "%", "basis": "yield"},
    "WALCL": {"name": "Federal Reserve Total Assets", "unit": "USD_M", "basis": "raw"},
    "WRESBAL": {"name": "Federal Reserve Bank Reserve Balances", "unit": "USD_M", "basis": "raw"},
    "WTREGEN": {"name": "Treasury General Account Weekly Avg", "unit": "USD_M", "basis": "raw"},
    "RRPONTSYD": {"name": "Overnight Reverse Repo Agreements", "unit": "USD_B", "basis": "raw"},
    "MORTGAGE30US": {"name": "US 30Y Fixed Mortgage Average", "unit": "%", "basis": "yield"},
    "ICSA": {"name": "US Weekly Initial Jobless Claims", "unit": "count", "basis": "raw"},
    "UNRATE": {"name": "US Unemployment Rate", "unit": "%", "basis": "raw"},
    "PAYEMS": {"name": "US Total Nonfarm Payrolls", "unit": "thousands", "basis": "raw"},
    "PCEPILFE": {"name": "US Core PCE Price Index", "unit": "index", "basis": "index"},
    "CPIAUCSL": {"name": "US CPI All Urban Consumers", "unit": "index", "basis": "index"},
    "M2SL": {"name": "US M2 Money Stock", "unit": "USD_B", "basis": "raw"},
    "GFDEBTN": {"name": "US Federal Debt Total Public Debt", "unit": "USD_M", "basis": "raw"},
    "STLFSI4": {"name": "St. Louis Fed Financial Stress Index", "unit": "zscore", "basis": "raw"},
    "NFCI": {"name": "Chicago Fed National Financial Conditions", "unit": "zscore", "basis": "raw"},
    "DCOILWTICO": {"name": "WTI Crude Oil Spot Price (EIA/FRED)", "unit": "USD/bbl", "basis": "price"},
    "DCOILBRENTEU": {"name": "Brent Crude Oil Spot Price (EIA/FRED)", "unit": "USD/bbl", "basis": "price"},
    "DHHNGSP": {"name": "Henry Hub Natural Gas Spot Price", "unit": "USD/MMBtu", "basis": "price"},
    "PCOPPUSDM": {"name": "Global Price of Copper (IMF/FRED)", "unit": "USD/mt", "basis": "price"},
    "DEXKOUS": {"name": "South Korean Won to US Dollar", "unit": "KRW/USD", "basis": "fx"},
    "DEXTAUS": {"name": "Taiwan New Dollar to US Dollar", "unit": "TWD/USD", "basis": "fx"},
    "DEXINUS": {"name": "Indian Rupee to US Dollar", "unit": "INR/USD", "basis": "fx"},
    "IRLTLT01JPM156N": {"name": "Japan 10Y Government Bond Yield (Monthly)", "unit": "%", "basis": "yield"},
    "IRLTLT01DEM156N": {"name": "Germany 10Y Government Bond Yield (Monthly)", "unit": "%", "basis": "yield"},
    "IRLTLT01FRM156N": {"name": "France 10Y Government Bond Yield (Monthly)", "unit": "%", "basis": "yield"},
    "IRLTLT01GBM156N": {"name": "UK 10Y Government Bond Yield (Monthly)", "unit": "%", "basis": "yield"},
}


def parse_fred_csv(raw: bytes | str, series_id: str) -> list[tuple[str, float]]:
    """Parse FRED `fredgraph.csv` ignoring missing '.' cells and validating dates."""
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    reader = csv.reader(StringIO(text))
    header = next(reader, None)
    if not header or len(header) < 2:
        raise ValueError(f"FRED CSV missing header for {series_id}")
    if header[0].strip().upper() not in ("DATE", "OBSERVATION_DATE"):
        raise ValueError(f"Unexpected FRED date column {header[0]!r} for {series_id}")
    if header[1].strip().upper() != series_id.upper():
        raise ValueError(f"FRED CSV series mismatch: expected {series_id}, got {header[1]}")

    out: list[tuple[str, float]] = []
    seen: set[str] = set()
    for row in reader:
        if len(row) < 2:
            continue
        day_s, val_s = row[0].strip(), row[1].strip()
        if not day_s or not val_s or val_s == ".":
            continue
        day = date.fromisoformat(day_s).isoformat()
        val = float(val_s)
        if not math.isfinite(val):
            continue
        if day in seen:
            raise ValueError(f"Duplicate FRED date {day} in {series_id}")
        seen.add(day)
        out.append((day, val))
    out.sort(key=lambda pair: pair[0])
    return out


def parse_fred_api_json(payload: dict[str, Any], series_id: str) -> list[tuple[str, float]]:
    obs = payload.get("observations")
    if not isinstance(obs, list):
        raise ValueError(f"FRED API JSON missing observations for {series_id}")
    out: list[tuple[str, float]] = []
    for row in obs:
        if not isinstance(row, dict):
            continue
        val_s = str(row.get("value", "")).strip()
        if not val_s or val_s == ".":
            continue
        day = date.fromisoformat(str(row["date"]).strip()).isoformat()
        val = float(val_s)
        if math.isfinite(val):
            out.append((day, val))
    out.sort(key=lambda pair: pair[0])
    return out


def fetch_series(
    series_id: str,
    *,
    start_date: str | None = None,
    timeout: int = 20,
) -> tuple[list[tuple[str, float]], FetchReceipt]:
    """Fetch a FRED series using optional FRED_API_KEY, defaulting cleanly to zero-key CSV."""
    api_key = os.getenv("FRED_API_KEY", "").strip()
    if api_key:
        params: dict[str, str] = {
            "series_id": series_id,
            "api_key": api_key,
            "file_type": "json",
        }
        if start_date:
            params["observation_start"] = date.fromisoformat(start_date).isoformat()
        payload, receipt = fetch_json(f"{FRED_API_URL}?{urlencode(params)}", timeout=timeout)
        return parse_fred_api_json(payload, series_id), receipt

    params = {"id": series_id}
    if start_date:
        params["cosd"] = date.fromisoformat(start_date).isoformat()
    raw, receipt = fetch_bytes(f"{FRED_CSV_URL}?{urlencode(params)}", timeout=timeout)
    return parse_fred_csv(raw, series_id), receipt

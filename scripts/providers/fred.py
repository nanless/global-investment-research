"""FRED official macroeconomic & credit spread adapter (zero-key CSV + optional API key)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import date, timedelta
from io import StringIO
import math
import os
from typing import Any, Sequence
from urllib.parse import quote, quote_plus, urlencode

from .http import FetchReceipt, fetch_bytes, fetch_json, redact_secrets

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
    "A091RC1Q027SBEA": {"name": "US Federal Government Interest Payments (SAAR)", "unit": "USD_B", "basis": "raw"},
    "W006RC1Q027SBEA": {"name": "US Federal Government Current Tax Receipts (SAAR)", "unit": "USD_B", "basis": "raw"},
    "SAUPZPIOILBEGUSD": {"name": "Saudi Arabia Fiscal Breakeven Oil Price (IMF/FRED)", "unit": "USD/bbl", "basis": "price"},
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

# Activated 32-series institutional macro, Fed Net Liquidity, term premium,
# housing, credit stress, fiscal dominance & Saudi oil breakeven pack.
ACTIVE_MACRO_32_SERIES: tuple[str, ...] = (
    # Rates, Real Yields, Breakevens & Term Premium (10)
    "DGS2",
    "DGS10",
    "DGS30",
    "DFII5",
    "DFII10",
    "T10Y2Y",
    "T5YIE",
    "T10YIE",
    "T5YIFR",
    "THREEFYTP10",
    # Credit OAS & Financial Stress (6)
    "BAMLC0A0CM",
    "BAMLC0A4CBBB",
    "BAMLH0A0HYM2",
    "BAMLH0A3HYC",
    "STLFSI4",
    "NFCI",
    # Policy Rates, Broad USD & Fed Net Liquidity Components (8)
    "DTWEXBGS",
    "SOFR",
    "IORB",
    "EFFR",
    "WALCL",
    "WRESBAL",
    "WTREGEN",
    "RRPONTSYD",
    # Housing, Labor, Core Inflation & Broad Money (5)
    "MORTGAGE30US",
    "ICSA",
    "UNRATE",
    "PCEPILFE",
    "M2SL",
    # Fiscal Dominance & OPEC+ Fiscal Breakeven (3)
    "A091RC1Q027SBEA",
    "W006RC1Q027SBEA",
    "SAUPZPIOILBEGUSD",
)
ACTIVE_MACRO_SERIES = ACTIVE_MACRO_32_SERIES

_UNIT_TO_USD_B: dict[str, float] = {
    "USD_B": 1.0,
    "USD_M": 1e-3,
    "USD_T": 1e3,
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


def dfii10_10y_start_date(
    as_of_date: str | date | None = None,
    *,
    years: int = 10,
) -> str:
    """Compute ISO start date for seeding a 10-year `DFII10` TIPS real-yield history."""
    if years < 1:
        raise ValueError(f"years must be >= 1, got {years!r}")
    if as_of_date is None:
        anchor = date.today()
    elif isinstance(as_of_date, date):
        anchor = as_of_date
    else:
        anchor = date.fromisoformat(str(as_of_date)[:10])
    # Include 3 extra days to absorb leap years and weekend boundaries.
    return (anchor - timedelta(days=365 * years + 3)).isoformat()


def fetch_dfii10_10y_history(
    *,
    as_of_date: str | date | None = None,
    years: int = 10,
    timeout: int = 20,
) -> tuple[list[tuple[str, float]], FetchReceipt]:
    """Fetch a 10-year `DFII10` real-yield seed history from FRED (zero-key CSV or API)."""
    start = dfii10_10y_start_date(as_of_date=as_of_date, years=years)
    return fetch_series("DFII10", start_date=start, timeout=timeout)


def _is_series(obj: Any) -> bool:
    return isinstance(obj, (list, tuple))


def _latest_causal_value(series: list[tuple[str, float]], target_day: str) -> float | None:
    """Return latest observation value on or before `target_day` (strictly PIT causal)."""
    best: float | None = None
    for day, val in series:
        if day <= target_day:
            best = val
        else:
            break
    return best


def _to_usd_b(value: float, unit: str, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    factor = _UNIT_TO_USD_B.get(unit.upper())
    if factor is None:
        raise ValueError(f"Unsupported unit {unit!r} for {label}")
    return float(value) * factor


def compute_fed_net_liquidity(
    walcl: float | Sequence[tuple[str, float]],
    wtregen: float | Sequence[tuple[str, float]],
    rrpontsyd: float | Sequence[tuple[str, float]],
    *,
    walcl_unit: str = "USD_M",
    tga_unit: str = "USD_M",
    rrp_unit: str = "USD_B",
) -> dict[str, Any]:
    """Compute Fed Net Liquidity = WALCL - TGA (WTREGEN) - ON RRP (RRPONTSYD).

    Default units match FRED's official `CATALOG` definitions:
      - `WALCL`: USD_M (millions)
      - `WTREGEN`: USD_M (millions)
      - `RRPONTSYD`: USD_B (billions)

    Accepts either scalar floats or `[(YYYY-MM-DD, value), ...]` time series (strictly
    causal PIT alignment on `WALCL` release dates using latest `<= date` TGA & RRP).
    """
    if _is_series(walcl) or _is_series(wtregen) or _is_series(rrpontsyd):
        if not (_is_series(walcl) and _is_series(wtregen) and _is_series(rrpontsyd)):
            raise TypeError("All three inputs must be either scalars or date-value series")
        w_pts = sorted((str(d)[:10], float(v)) for d, v in walcl if math.isfinite(float(v)))
        t_pts = sorted((str(d)[:10], float(v)) for d, v in wtregen if math.isfinite(float(v)))
        r_pts = sorted((str(d)[:10], float(v)) for d, v in rrpontsyd if math.isfinite(float(v)))
        history: list[tuple[str, float]] = []
        last_components: tuple[str, float, float, float] | None = None
        for day, w_val in w_pts:
            t_val = _latest_causal_value(t_pts, day)
            r_val = _latest_causal_value(r_pts, day)
            if t_val is None or r_val is None:
                continue
            wb = _to_usd_b(w_val, walcl_unit, "walcl")
            tb = _to_usd_b(t_val, tga_unit, "wtregen")
            rb = _to_usd_b(r_val, rrp_unit, "rrpontsyd")
            net_b = round(wb - tb - rb, 3)
            history.append((day, net_b))
            last_components = (day, wb, tb, rb)
        if not history or last_components is None:
            return {
                "status": "insufficient_data",
                "as_of_date": None,
                "net_liquidity_usd_b": None,
                "net_liquidity_usd_m": None,
                "net_liquidity_usd_t": None,
                "walcl_usd_b": None,
                "tga_usd_b": None,
                "rrp_usd_b": None,
                "delta_4w_usd_b": None,
                "delta_13w_usd_b": None,
                "observations": 0,
                "history_usd_b": [],
            }
        day, wb, tb, rb = last_components
        latest_b = history[-1][1]
        delta_4w = round(latest_b - history[-5][1], 3) if len(history) >= 5 else None
        delta_13w = round(latest_b - history[-14][1], 3) if len(history) >= 14 else None
        return {
            "status": "ok",
            "as_of_date": day,
            "net_liquidity_usd_b": latest_b,
            "net_liquidity_usd_m": round(latest_b * 1000.0, 2),
            "net_liquidity_usd_t": round(latest_b / 1000.0, 4),
            "walcl_usd_b": round(wb, 3),
            "tga_usd_b": round(tb, 3),
            "rrp_usd_b": round(rb, 3),
            "delta_4w_usd_b": delta_4w,
            "delta_13w_usd_b": delta_13w,
            "observations": len(history),
            "history_usd_b": history,
        }

    wb = _to_usd_b(float(walcl), walcl_unit, "walcl")
    if wb <= 0:
        raise ValueError(f"walcl must be positive, got {walcl!r}")
    tb = _to_usd_b(float(wtregen), tga_unit, "wtregen")
    rb = _to_usd_b(float(rrpontsyd), rrp_unit, "rrpontsyd")
    net_b = wb - tb - rb
    return {
        "status": "ok",
        "as_of_date": None,
        "net_liquidity_usd_b": round(net_b, 3),
        "net_liquidity_usd_m": round(net_b * 1000.0, 2),
        "net_liquidity_usd_t": round(net_b / 1000.0, 4),
        "walcl_usd_b": round(wb, 3),
        "tga_usd_b": round(tb, 3),
        "rrp_usd_b": round(rb, 3),
    }


def _classify_fiscal_dominance_regime(ratio_pct: float) -> str:
    if ratio_pct >= 35.0:
        return "acute_fiscal_dominance"
    if ratio_pct >= 25.0:
        return "elevated_fiscal_strain"
    if ratio_pct >= 18.0:
        return "watch_interest_burden"
    return "contained_debt_service"


def compute_us_fiscal_dominance_ratio(
    interest_payments: float | Sequence[tuple[str, float]],
    tax_receipts: float | Sequence[tuple[str, float]],
) -> dict[str, Any]:
    """Compute US Federal Interest Payments / Current Tax Receipts (`A091RC1Q027SBEA / W006RC1Q027SBEA`).

    Both BEA/FRED series are reported in USD billions (SAAR). Accepts scalars or
    `[(YYYY-MM-DD, value), ...]` series with strict causal PIT alignment.
    """
    if _is_series(interest_payments) or _is_series(tax_receipts):
        if not (_is_series(interest_payments) and _is_series(tax_receipts)):
            raise TypeError("Both inputs must be either scalars or date-value series")
        i_pts = sorted((str(d)[:10], float(v)) for d, v in interest_payments if math.isfinite(float(v)))
        t_pts = sorted((str(d)[:10], float(v)) for d, v in tax_receipts if math.isfinite(float(v)))
        history: list[tuple[str, float]] = []
        last_pair: tuple[str, float, float] | None = None
        for day, intr in i_pts:
            tax = _latest_causal_value(t_pts, day)
            if tax is None or tax <= 0 or intr < 0:
                continue
            pct = round((intr / tax) * 100.0, 2)
            history.append((day, pct))
            last_pair = (day, intr, tax)
        if not history or last_pair is None:
            return {
                "status": "insufficient_data",
                "as_of_date": None,
                "ratio": None,
                "ratio_pct": None,
                "interest_payments_usd_b": None,
                "tax_receipts_usd_b": None,
                "yoy_change_pp": None,
                "regime": "unknown",
                "observations": 0,
                "history_pct": [],
            }
        day, intr, tax = last_pair
        ratio = intr / tax
        ratio_pct = round(ratio * 100.0, 2)
        yoy_change_pp = round(history[-1][1] - history[-5][1], 2) if len(history) >= 5 else None
        return {
            "status": "ok",
            "as_of_date": day,
            "ratio": round(ratio, 6),
            "ratio_pct": ratio_pct,
            "interest_payments_usd_b": round(intr, 3),
            "tax_receipts_usd_b": round(tax, 3),
            "yoy_change_pp": yoy_change_pp,
            "regime": _classify_fiscal_dominance_regime(ratio_pct),
            "observations": len(history),
            "history_pct": history,
        }

    if isinstance(interest_payments, bool) or isinstance(tax_receipts, bool):
        raise ValueError("interest_payments and tax_receipts must be numeric")
    intr = float(interest_payments)
    tax = float(tax_receipts)
    if not (math.isfinite(intr) and math.isfinite(tax)) or intr < 0 or tax <= 0:
        raise ValueError(
            f"Invalid fiscal dominance inputs: interest={interest_payments!r}, tax={tax_receipts!r}"
        )
    ratio = intr / tax
    ratio_pct = round(ratio * 100.0, 2)
    return {
        "status": "ok",
        "as_of_date": None,
        "ratio": round(ratio, 6),
        "ratio_pct": ratio_pct,
        "interest_payments_usd_b": round(intr, 3),
        "tax_receipts_usd_b": round(tax, 3),
        "regime": _classify_fiscal_dominance_regime(ratio_pct),
    }


def _redact_fred_error(exc: BaseException) -> str:
    """Redact URL secrets plus raw/percent-encoded `FRED_API_KEY` forms from error text."""
    msg = redact_secrets(f"{type(exc).__name__}: {exc}")
    raw_key = os.getenv("FRED_API_KEY", "").strip()
    if raw_key:
        for form in sorted(
            {raw_key, quote(raw_key, safe=""), quote_plus(raw_key)},
            key=len,
            reverse=True,
        ):
            if form:
                msg = msg.replace(form, "REDACTED")
    return msg


def fetch_macro_pack(
    series_ids: Sequence[str] = ACTIVE_MACRO_32_SERIES,
    *,
    start_date: str | None = None,
    timeout: int = 20,
    max_workers: int = 8,
) -> dict[str, Any]:
    """Fetch the activated 32-series FRED macro pack concurrently with derived liquidity & fiscal metrics."""
    targets = tuple(dict.fromkeys(str(s).strip().upper() for s in series_ids if str(s).strip()))
    series_out: dict[str, dict[str, Any]] = {}
    raw_points: dict[str, list[tuple[str, float]]] = {}
    errors: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(targets) or 1))) as pool:
        futs = {
            pool.submit(fetch_series, sid, start_date=start_date, timeout=timeout): sid
            for sid in targets
        }
        for fut in as_completed(futs):
            sid = futs[fut]
            meta = CATALOG.get(sid, {"name": sid, "unit": "", "basis": "raw"})
            try:
                pts, receipt = fut.result()
                raw_points[sid] = pts
                series_out[sid] = {
                    "series_id": sid,
                    "name": meta["name"],
                    "unit": meta["unit"],
                    "basis": meta["basis"],
                    "status": "ok" if pts else "empty",
                    "count": len(pts),
                    "latest": pts[-1] if pts else None,
                    "prev": pts[-2] if len(pts) >= 2 else None,
                    "receipt": receipt.as_dict(),
                }
            except Exception as exc:  # noqa: BLE001
                errors[sid] = _redact_fred_error(exc)[:160]
                series_out[sid] = {
                    "series_id": sid,
                    "name": meta["name"],
                    "unit": meta["unit"],
                    "basis": meta["basis"],
                    "status": "error",
                    "count": 0,
                    "latest": None,
                    "prev": None,
                    "receipt": None,
                }

    derived: dict[str, Any] = {}
    if all(k in raw_points and raw_points[k] for k in ("WALCL", "WTREGEN", "RRPONTSYD")):
        derived["fed_net_liquidity"] = compute_fed_net_liquidity(
            raw_points["WALCL"], raw_points["WTREGEN"], raw_points["RRPONTSYD"],
        )
    if all(k in raw_points and raw_points[k] for k in ("A091RC1Q027SBEA", "W006RC1Q027SBEA")):
        derived["us_fiscal_dominance"] = compute_us_fiscal_dominance_ratio(
            raw_points["A091RC1Q027SBEA"], raw_points["W006RC1Q027SBEA"],
        )

    return {
        "requested_count": len(targets),
        "succeeded_count": sum(1 for v in series_out.values() if v["status"] == "ok"),
        "series": series_out,
        "derived": derived,
        "errors": errors,
    }

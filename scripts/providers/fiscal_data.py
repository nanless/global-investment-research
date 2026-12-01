"""US Treasury Fiscal Data official API adapter (zero-key: TGA cash balance & Treasury auctions)."""

from __future__ import annotations

from datetime import date
import math
from typing import Any
from urllib.parse import urlencode

from .http import FetchReceipt, fetch_json

FISCAL_BASE = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
TGA_ENDPOINT = f"{FISCAL_BASE}/v1/accounting/dts/operating_cash_balance"
AUCTIONS_ENDPOINT = f"{FISCAL_BASE}/v1/accounting/od/auctions_query"


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in ("null", "none", "n/a"):
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def parse_tga_response(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract daily Treasury General Account (TGA) closing balance (USD millions)."""
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError("Treasury Fiscal Data TGA response missing data list")
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        acct = str(row.get("account_type") or "")
        if "Treasury General Account (TGA) Closing Balance" not in acct:
            continue
        day = date.fromisoformat(str(row["record_date"])).isoformat()
        bal = _to_float(row.get("open_today_bal"))
        if bal is None:
            bal = _to_float(row.get("close_today_bal"))
        if bal is None:
            continue
        out.append({"date": day, "tga_usd_m": bal, "account_type": acct})
    out.sort(key=lambda r: r["date"])
    return out


def parse_auctions_response(
    payload: dict[str, Any],
    *,
    security_types: tuple[str, ...] = ("Note", "Bond"),
) -> list[dict[str, Any]]:
    """Extract Treasury auction demand metrics (high_yield, bid_to_cover, indirect/direct/dealer pct)."""
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError("Treasury Fiscal Data auctions response missing data list")
    allowed = set(security_types)
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        sec_type = str(row.get("security_type") or "")
        if allowed and sec_type not in allowed:
            continue
        issue_date = row.get("issue_date") or row.get("record_date")
        if not issue_date:
            continue
        day = date.fromisoformat(str(issue_date)).isoformat()
        total_accepted = _to_float(row.get("total_accepted"))
        indirect_accepted = _to_float(row.get("indirect_bidder_accepted"))
        direct_accepted = _to_float(row.get("direct_bidder_accepted"))
        dealer_accepted = _to_float(row.get("primary_dealer_accepted"))
        indirect_pct = (
            round(100.0 * indirect_accepted / total_accepted, 2)
            if total_accepted and total_accepted > 0 and indirect_accepted is not None
            else None
        )
        direct_pct = (
            round(100.0 * direct_accepted / total_accepted, 2)
            if total_accepted and total_accepted > 0 and direct_accepted is not None
            else None
        )
        dealer_pct = (
            round(100.0 * dealer_accepted / total_accepted, 2)
            if total_accepted and total_accepted > 0 and dealer_accepted is not None
            else None
        )
        out.append(
            {
                "issue_date": day,
                "security_type": sec_type,
                "security_term": str(row.get("security_term") or ""),
                "high_yield_pct": _to_float(row.get("high_yield")),
                "bid_to_cover": _to_float(row.get("bid_to_cover_ratio")),
                "indirect_pct": indirect_pct,
                "direct_pct": direct_pct,
                "primary_dealer_pct": dealer_pct,
                "offering_amt_usd": _to_float(row.get("offering_amt")),
            }
        )
    out.sort(key=lambda r: (r["issue_date"], r["security_term"]))
    return out


def fetch_tga_balance(*, since: str | None = None, page_size: int = 120, timeout: int = 20) -> tuple[list[dict[str, Any]], FetchReceipt]:
    params: dict[str, str] = {"sort": "-record_date", "page[size]": str(page_size)}
    if since:
        params["filter"] = f"record_date:gte:{date.fromisoformat(since).isoformat()}"
    payload, receipt = fetch_json(f"{TGA_ENDPOINT}?{urlencode(params)}", timeout=timeout)
    return parse_tga_response(payload), receipt


def fetch_treasury_auctions(*, since: str | None = None, page_size: int = 100, timeout: int = 20) -> tuple[list[dict[str, Any]], FetchReceipt]:
    params: dict[str, str] = {"sort": "-issue_date", "page[size]": str(page_size)}
    if since:
        params["filter"] = f"issue_date:gte:{date.fromisoformat(since).isoformat()}"
    payload, receipt = fetch_json(f"{AUCTIONS_ENDPOINT}?{urlencode(params)}", timeout=timeout)
    return parse_auctions_response(payload), receipt

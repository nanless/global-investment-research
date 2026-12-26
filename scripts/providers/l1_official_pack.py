"""Pure-stdlib Top-12 L1 official parsers, fetchers & zero-new-source institutional signals.

All live network fetches route exclusively through `gir_core.http_transport` with TLS
hardening, per-host pacing, secret redaction, and SHA-256 `FetchReceipt` capture. Every
parser and derived signal is strictly deterministic and offline-testable.
"""

from __future__ import annotations

from calendar import monthcalendar
import csv
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from io import StringIO
import json
import math
import re
from statistics import median
from typing import Any, Sequence
from urllib.parse import urlencode, urlsplit

try:
    from ..gir_core import http_transport
    from . import cffex
    from .eia_fallback import (
        compute_321_crack_spread,
        fetch_eia_v2_series,
        parse_eia_csv,
        parse_eia_v2_json,
    )
    from .l1_registry import L1_OFFICIAL_TIER, L2_PROBABILITY_TIER, L4_SUNSET_STATUS
except ImportError:  # pragma: no cover - script-dir top-level import
    from gir_core import http_transport
    from providers import cffex
    from providers.eia_fallback import (
        compute_321_crack_spread,
        fetch_eia_v2_series,
        parse_eia_csv,
        parse_eia_v2_json,
    )
    from providers.l1_registry import L1_OFFICIAL_TIER, L2_PROBABILITY_TIER, L4_SUNSET_STATUS


# Official L1 Endpoint Constants
HKEX_DAYQUOT_URL = "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{yymmdd}e.htm"
HKEX_SOUTHBOUND_URL = "https://www.hkex.com.hk/eng/csm/DailyStat/data_tab_daily_{yyyymmdd}e.js"
HKMA_INTERBANK_URL = (
    "https://api.hkma.gov.hk/public/market-data-and-statistics/"
    "daily-monetary-statistics/daily-figures-interbank-liquidity"
)
HKMA_MONETARY_BASE_URL = (
    "https://api.hkma.gov.hk/public/market-data-and-statistics/"
    "daily-monetary-statistics/daily-figures-monetary-base"
)
NYFED_REPO_URL = "https://markets.newyorkfed.org/api/rp/all/all/results/last/10.json"
NYFED_SOMA_URL = "https://markets.newyorkfed.org/api/soma/summary.json"
NYFED_PRIMARY_DEALERS_URL = "https://markets.newyorkfed.org/api/pd/latest/SBN2024.json"
TREASURY_MSPD_TABLE1_URL = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/debt/mspd/mspd_table_1"
)
TREASURY_DTS_TGA_URL = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
)
CFTC_TFF_API_URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
CFTC_DISAGGREGATED_COT_API_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
BIS_SDMX_V2_URL_TEMPLATE = "https://stats.bis.org/api/v2/data/dataflow/BIS/{dataflow}/{version}/{key}"
BOJ_STAT_URLS: dict[str, str] = {
    "policy_rate": "https://www.stat-search.boj.or.jp/ssi/mtshtml/ir01_m_1_en.html",
    "monetary_base": "https://www.boj.or.jp/en/statistics/boj/other/mb/index.htm",
}
IMF_DATAMAPPER_URL_TEMPLATE = "https://www.imf.org/external/datamapper/api/v1/{indicator}/{iso3}"
SAFE_GOLD_RESERVES_URL = "https://www.safe.gov.cn/safe/whcb/index.html"
SAFE_FX_SETTLEMENT_URL = "https://www.safe.gov.cn/safe/yhjsh/index.html"
PBOC_TSF_M2_URL = "https://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html"
AMFI_INDIA_NAV_URL = "https://www.amfiindia.com/spages/NAVAll.txt"
JAPAN_MOF_WEEKLY_URL = (
    "https://www.mof.go.jp/english/policy/international_policy/reference/"
    "itn_transactions_in_securities/week.csv"
)
TWSE_MONTHLY_REVENUE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"

# Verified Polymarket & Kalshi L2 Macro Endpoints & Liquidity Gate Defaults
POLYMARKET_ECONOMY_EVENTS_URL = (
    "https://gamma-api.polymarket.com/events"
    "?active=true&closed=false&tag_slug=economy&order=volume24hr&ascending=false&limit=15"
)
POLYMARKET_GEOPOLITICS_EVENTS_URL = (
    "https://gamma-api.polymarket.com/events"
    "?active=true&closed=false&tag_slug=geopolitics&order=volume24hr&ascending=false&limit=15"
)
POLYMARKET_PRICES_HISTORY_V2_URL = "https://data-api.polymarket.com/v2/prices-history"
POLYMARKET_LIQUIDITY_GATE_DEFAULTS: dict[str, float] = {
    "min_vol24h": 25_000.0,
    "min_liquidity": 50_000.0,
    "max_spread": 0.04,
    "min_prob": 0.03,
    "max_prob": 0.97,
    "min_hours_to_end": 24.0,
}

KALSHI_V2_MARKETS_URL = "https://api.elections.kalshi.com/trade-api/v2/markets"
KALSHI_MACRO_SERIES_TICKERS: tuple[str, ...] = (
    "KXFEDDECISION",
    "KXCPI",
    "KXGDP",
    "KXRECSSNBER",
)

# Graceful degradation policy notes for intermittently unstable external L1 hosts
BIS_SDMX_DEGRADATION_NOTE = (
    "BIS SDMX v2 (stats.bis.org) occasionally returns HTTP 503 during statistical maintenance; "
    "use fetch_bis_sdmx_v2_resilient(..., cached_fallback=...) for non-blocking stale preservation."
)
EIA_WPSR_DEGRADATION_NOTE = (
    "EIA WPSR weekly static CSVs (eia.gov/petroleum/supply/weekly/archive/...) can return HTTP 403 "
    "under edge WAF; degrade cleanly to EIA v2 JSON -> FRED CSV (DCOILWTICO/DCOILBRENTEU) -> cached snapshot."
)

TROY_OZ_PER_METRIC_TONNE = 32150.746568628
TEN_K_TROY_OZ_TO_TONNES = 10_000.0 / TROY_OZ_PER_METRIC_TONNE

# Canonical National Team Big-12 A-Share Broad-Based ETFs
# (100% reconciled against `equity/state/etf_universe.json` & SSE/SZSE share inventory)
NATIONAL_TEAM_BIG12_ETFS: dict[str, dict[str, str]] = {
    "510300": {"name": "华泰柏瑞沪深300ETF", "bucket": "csi300", "exchange": "SSE"},
    "510310": {"name": "易方达沪深300ETF", "bucket": "csi300", "exchange": "SSE"},
    "510050": {"name": "华夏上证50ETF", "bucket": "sse50", "exchange": "SSE"},
    "563360": {"name": "华泰柏瑞中证A500ETF", "bucket": "csia500", "exchange": "SSE"},
    "159352": {"name": "南方中证A500ETF", "bucket": "csia500", "exchange": "SZSE"},
    "159338": {"name": "国泰中证A500ETF", "bucket": "csia500", "exchange": "SZSE"},
    "512050": {"name": "华夏中证A500ETF", "bucket": "csia500", "exchange": "SSE"},
    "510500": {"name": "南方中证500ETF", "bucket": "csi500", "exchange": "SSE"},
    "512100": {"name": "南方中证1000ETF", "bucket": "csi1000", "exchange": "SSE"},
    "588000": {"name": "华夏科创50ETF", "bucket": "star50", "exchange": "SSE"},
    "159915": {"name": "易方达创业板ETF", "bucket": "chinext", "exchange": "SZSE"},
    "159949": {"name": "华安创业板50ETF", "bucket": "chinext", "exchange": "SZSE"},
}

# Canonical A-share margin buy % of total turnover thresholds:
#   <8.0% cold | 8.0%-10.0% normal | 10.0%-11.0% hot | >11.0% overheat
MARGIN_TURNOVER_THRESHOLDS: tuple[float, float, float] = (8.0, 10.0, 11.0)

TWSE_AI_BELLWETHERS: dict[str, str] = {
    "2330": "TSMC",
    "2317": "Hon Hai",
    "2454": "MediaTek",
    "2382": "Quanta",
    "2308": "Delta Electronics",
    "3711": "ASE Tech",
}


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------

def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _decode_text(raw: bytes | str, *, fallback_encoding: str = "utf-8") -> str:
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8-sig", fallback_encoding, "gb18030", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    s = str(val).strip().replace(",", "").replace("$", "").replace("HK$", "").rstrip("%")
    if not s or s.lower() in ("-", "--", "n/a", "na", "null", "none", "."):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    return int(round(f)) if f is not None else None


_EN_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_DMY_MON_RE = re.compile(r"^(\d{1,2})[\s-]+([A-Za-z]{3,9})\.?[\s-]+(\d{4})$")
_MDY_MON_RE = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$")
_MY_MON_RE = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{4})$")


def _validate_official_https_url(url: str, allowed_hosts: Sequence[str]) -> str:
    """Strictly validate an official HTTPS endpoint URL against an explicit host allowlist."""
    if not isinstance(url, str):
        raise ValueError(f"Official HTTPS URL must be a string, got {type(url).__name__}")
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError(f"Invalid whitespace or control characters in URL: {url!r}")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() != "https":
        raise ValueError(f"Official endpoint must use https scheme: {url!r}")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError(f"Official endpoint URL must not contain userinfo: {url!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL: {url!r}") from exc
    if port not in (None, 443):
        raise ValueError(f"Official endpoint URL must use default HTTPS port 443, got {port!r}: {url!r}")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError(f"Official endpoint URL missing hostname: {url!r}")
    normalized_allowed = tuple(
        str(h).strip().lower().rstrip(".")
        for h in allowed_hosts
        if str(h or "").strip()
    )
    if not normalized_allowed or not any(
        host == allowed or host.endswith(f".{allowed}") for allowed in normalized_allowed
    ):
        raise ValueError(
            f"Official endpoint host {host!r} not in allowed hosts {normalized_allowed!r}: {url!r}"
        )
    return cleaned


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date:
    """Return the nth (1-based, or -1 for last) occurrence of weekday (0=Mon..6=Sun) in (year, month)."""
    days = [week[weekday] for week in monthcalendar(year, month) if week[weekday] != 0]
    return date(year, month, days[-1] if nth < 0 else days[nth - 1])


def _us_federal_holidays(year: int) -> frozenset[date]:
    """Return observed US federal holiday dates for `year` (pure stdlib, OPM observance rule)."""
    holidays: set[date] = set()

    def _add_observed(m: int, d: int, yr: int = year) -> None:
        raw = date(yr, m, d)
        if raw.weekday() == 5:  # Saturday -> observed Friday
            obs = raw - timedelta(days=1)
        elif raw.weekday() == 6:  # Sunday -> observed Monday
            obs = raw + timedelta(days=1)
        else:
            obs = raw
        if obs.year == year:
            holidays.add(obs)

    _add_observed(1, 1, year)
    _add_observed(1, 1, year + 1)  # Dec 31 observance when next Jan 1 falls on Saturday
    holidays.add(_nth_weekday(year, 1, 0, 3))   # MLK Jr. Day (3rd Mon Jan)
    holidays.add(_nth_weekday(year, 2, 0, 3))   # Washington's Birthday (3rd Mon Feb)
    holidays.add(_nth_weekday(year, 5, 0, -1))  # Memorial Day (last Mon May)
    if year >= 2021:
        _add_observed(6, 19, year)              # Juneteenth
    _add_observed(7, 4, year)                   # Independence Day
    holidays.add(_nth_weekday(year, 9, 0, 1))   # Labor Day (1st Mon Sep)
    holidays.add(_nth_weekday(year, 10, 0, 2))  # Columbus Day (2nd Mon Oct)
    _add_observed(11, 11, year)                 # Veterans Day
    holidays.add(_nth_weekday(year, 11, 3, 4))  # Thanksgiving Day (4th Thu Nov)
    _add_observed(12, 25, year)                 # Christmas Day
    return frozenset(holidays)


def _next_us_business_day(day: date) -> date:
    """Advance `day` to the next US federal business day (skipping weekends and federal holidays)."""
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5 or nxt in _us_federal_holidays(nxt.year):
        nxt += timedelta(days=1)
    return nxt


def _parse_iso_date(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        try:
            return date.fromisoformat(s[:10]).isoformat()
        except ValueError:
            pass
    if len(s) == 8 and s.isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        except ValueError:
            pass
    m_dmy = _DMY_MON_RE.fullmatch(s)
    if m_dmy:
        mo = _EN_MONTH_MAP.get(m_dmy.group(2).lower())
        if mo is not None:
            try:
                return date(int(m_dmy.group(3)), mo, int(m_dmy.group(1))).isoformat()
            except ValueError:
                pass
    m_mdy = _MDY_MON_RE.fullmatch(s)
    if m_mdy:
        mo = _EN_MONTH_MAP.get(m_mdy.group(1).lower())
        if mo is not None:
            try:
                return date(int(m_mdy.group(3)), mo, int(m_mdy.group(2))).isoformat()
            except ValueError:
                pass
    if "/" in s:
        for fmt in ("%d/%m/%Y", "%Y/%m/%d", "%m/%d/%Y"):
            try:
                return datetime.strptime(s, fmt).date().isoformat()
            except ValueError:
                continue
    return None


def _normalize_hk_ticker(code: Any) -> tuple[str, str]:
    digits = re.sub(r"\D", "", str(code or ""))
    if not digits:
        return "", ""
    padded = digits.zfill(5)
    return f"{padded}.HK", padded


def _normalize_a_code(code: Any) -> str:
    digits = re.sub(r"\D", "", str(code or ""))
    return digits[-6:].zfill(6) if digits else ""


def _third_friday_of_month(year: int, month: int) -> date:
    """Return the 3rd Friday of `(year, month)` (official CFFEX index futures expiry rule)."""
    fridays = [week[4] for week in monthcalendar(year, month) if week[4] != 0]
    return date(year, month, fridays[2])


def _sample_std(values: Sequence[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mu = sum(values) / n
    var = sum((x - mu) ** 2 for x in values) / (n - 1)
    return math.sqrt(max(0.0, var))


# ---------------------------------------------------------------------------
# 1. HKEX Daily Quotation #short_selling Parser (0 Extra HTTP Requests)
# ---------------------------------------------------------------------------

_HKEX_SHORT_ANCHOR_RE = re.compile(
    r"""<a\s+name\s*=\s*["']?short_selling["']?\s*>""", re.IGNORECASE,
)
_HKEX_NEXT_ANCHOR_RE = re.compile(r"""<a\s+name\s*=\s*["']?[^"'>\s]+["']?\s*>""", re.IGNORECASE)
_HKEX_SHORT_ROW_RE = re.compile(
    r"""^\s*([%*])?\s*(\d{1,5})\s+(.+?)\s+([\d,]+)\s+([\d,]+(?:\.\d+)?)\s*$"""
)
_HKEX_DATE_RE = re.compile(r"DATE\s*:\s*(\d{1,2}\s+[A-Z]{3}\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE)
_HKEX_TOTAL_RE = re.compile(r"TOTAL[^0-9\n]{0,45}?(?:HK\$|HKD|\$)?\s*([\d,]+(?:\.\d+)?)", re.IGNORECASE)


def parse_hkex_daily_short_selling(html_text: str | bytes) -> dict[str, Any]:
    """Parse `#short_selling` stock-level short-sell turnover from HKEX `d{yymmdd}e.htm` (0 extra requests)."""
    text = _decode_text(html_text, fallback_encoding="latin1")
    m_date = _HKEX_DATE_RE.search(text[:4000])
    trade_date = _parse_iso_date(m_date.group(1)) if m_date else None

    m_anchor = _HKEX_SHORT_ANCHOR_RE.search(text)
    if m_anchor:
        tail = text[m_anchor.end():]
        m_next = _HKEX_NEXT_ANCHOR_RE.search(tail)
        section_raw = tail[: m_next.start()] if m_next else tail
    else:
        idx = text.upper().find("SHORT SELLING TURNOVER")
        if idx < 0:
            return {
                "source": "hkex_dayquot_short_selling",
                "tier": L1_OFFICIAL_TIER,
                "extra_http_requests": 0,
                "pit_lag_days": 0,
                "found": False,
                "trade_date": trade_date,
                "stock_count": 0,
                "total_short_turnover_hkd": 0.0,
                "total_short_turnover_cny": 0.0,
                "reported_total_hkd": None,
                "by_ticker": {},
                "top_by_turnover": [],
            }
        section_raw = text[idx:]

    plain = unescape(re.sub(r"<[^>]+>", "", section_raw))
    by_ticker: dict[str, dict[str, Any]] = {}
    reported_total_hkd: float | None = None
    total_hkd = 0.0
    total_cny = 0.0

    for line in plain.splitlines():
        s = line.rstrip()
        if not s.strip():
            continue
        upper = s.upper()
        if "TOTAL" in upper and ("SHORT" in upper or "HKD" in upper or "TURNOVER" in upper):
            m_tot = _HKEX_TOTAL_RE.search(s)
            if m_tot:
                val = _to_float(m_tot.group(1))
                if val is not None:
                    reported_total_hkd = val
            continue
        m_row = _HKEX_SHORT_ROW_RE.match(s)
        if not m_row:
            continue
        marker, code_str, name, shares_s, turnover_s = m_row.groups()
        shares = _to_int(shares_s)
        turnover = _to_float(turnover_s)
        if shares is None or turnover is None or shares <= 0 or turnover < 0:
            continue
        ticker, padded = _normalize_hk_ticker(code_str)
        if not ticker:
            continue
        currency = "CNY" if (marker == "%" or padded.startswith("8")) else "HKD"
        row = {
            "ticker": ticker,
            "code": padded,
            "name": " ".join(name.split()),
            "shares": shares,
            "turnover": round(turnover, 2),
            "currency": currency,
        }
        by_ticker[ticker] = row
        if currency == "CNY":
            total_cny += turnover
        else:
            total_hkd += turnover

    top_rows = sorted(by_ticker.values(), key=lambda r: r["turnover"], reverse=True)[:20]
    return {
        "source": "hkex_dayquot_short_selling",
        "tier": L1_OFFICIAL_TIER,
        "extra_http_requests": 0,
        "pit_lag_days": 0,
        "found": bool(by_ticker or reported_total_hkd is not None),
        "trade_date": trade_date,
        "stock_count": len(by_ticker),
        "total_short_turnover_hkd": round(total_hkd, 2),
        "total_short_turnover_cny": round(total_cny, 2),
        "reported_total_hkd": round(reported_total_hkd, 2) if reported_total_hkd is not None else None,
        "by_ticker": by_ticker,
        "top_by_turnover": top_rows,
    }


# ---------------------------------------------------------------------------
# 2. HKEX Stock Connect Southbound Daily Parser & Fetcher
# ---------------------------------------------------------------------------

def _extract_js_json_array(js_text: str) -> Any:
    cleaned = js_text.strip()
    cleaned = re.sub(r"^(?:var|let|const)?\s*tabData\s*=\s*", "", cleaned)
    cleaned = cleaned.rstrip().rstrip(";")
    return json.loads(cleaned)


def _flatten_td_cells(td_field: Any) -> list[str]:
    if not isinstance(td_field, list):
        return []
    out: list[str] = []
    for item in td_field:
        if isinstance(item, list):
            for sub in item:
                out.append(str(sub).strip())
        else:
            out.append(str(item).strip())
    return out


def _parse_southbound_channel(entry: dict[str, Any]) -> dict[str, Any]:
    buy_val: float | None = None
    sell_val: float | None = None
    total_val: float | None = None
    top10: list[dict[str, Any]] = []

    content = _as_list(entry.get("content"))
    for block in content:
        if not isinstance(block, dict):
            continue
        table = _as_dict(block.get("table"))
        schema = _as_list(table.get("schema"))
        rows = _as_list(table.get("tr"))
        style = block.get("style")

        # Summary table (style 1 or label-value pairs)
        if style == 1 or (not top10 and rows and len(_flatten_td_cells(_as_dict(rows[0]).get("td"))) <= 2):
            schema_labels: list[str] = []
            if schema and isinstance(schema[0], list):
                schema_labels = [str(x).strip().lower() for x in schema[0]]
            for idx, r in enumerate(rows):
                cells = _flatten_td_cells(_as_dict(r).get("td"))
                if len(cells) >= 2:
                    lbl = cells[0].lower()
                    num = _to_float(cells[1])
                elif len(cells) == 1 and idx < len(schema_labels):
                    lbl = schema_labels[idx]
                    num = _to_float(cells[0])
                elif len(cells) == 1:
                    num = _to_float(cells[0])
                    lbl = ("total", "buy", "sell")[idx] if idx < 3 else ""
                else:
                    continue
                if num is None:
                    continue
                if "buy" in lbl and "count" not in lbl and "sell" not in lbl:
                    buy_val = num
                elif "sell" in lbl and "count" not in lbl and "buy" not in lbl:
                    sell_val = num
                elif "total" in lbl and "count" not in lbl:
                    total_val = num
        else:
            # Top-10 most actively traded stocks table
            for r in rows:
                cells = _flatten_td_cells(_as_dict(r).get("td"))
                if len(cells) < 6:
                    continue
                rank = _to_int(cells[0])
                ticker, code = _normalize_hk_ticker(cells[1])
                name = " ".join(cells[2].split())
                b_hkd = _to_float(cells[3])
                s_hkd = _to_float(cells[4])
                t_hkd = _to_float(cells[5])
                if not ticker or b_hkd is None or s_hkd is None:
                    continue
                top10.append({
                    "rank": rank,
                    "ticker": ticker,
                    "code": code,
                    "name": name,
                    "buy_hkd": round(b_hkd, 2),
                    "sell_hkd": round(s_hkd, 2),
                    "net_hkd": round(b_hkd - s_hkd, 2),
                    "total_hkd": round(t_hkd if t_hkd is not None else (b_hkd + s_hkd), 2),
                })

    if total_val is None and buy_val is not None and sell_val is not None:
        total_val = round(buy_val + sell_val, 4)
    net_val = round(buy_val - sell_val, 4) if (buy_val is not None and sell_val is not None) else None

    return {
        "market": str(entry.get("market") or ""),
        "trade_date": _parse_iso_date(entry.get("date")),
        "buy_hkd_m": round(buy_val, 2) if buy_val is not None else None,
        "sell_hkd_m": round(sell_val, 2) if sell_val is not None else None,
        "net_flow_hkd_m": round(net_val, 2) if net_val is not None else None,
        "total_turnover_hkd_m": round(total_val, 2) if total_val is not None else None,
        "top10_actives": top10,
    }


def parse_hkex_southbound_daily(js_text: str | bytes) -> dict[str, Any]:
    """Parse HKEX `data_tab_daily_{YYYYMMDD}e.js` Southbound net flow & Top-10 actives."""
    raw_text = _decode_text(js_text)
    parsed = _extract_js_json_array(raw_text)
    if not isinstance(parsed, list):
        raise ValueError("HKEX Southbound JS payload must decode to a JSON array")

    sse_sb: dict[str, Any] | None = None
    szse_sb: dict[str, Any] | None = None
    for item in parsed:
        if not isinstance(item, dict):
            continue
        mkt = str(item.get("market") or "").lower()
        item_id = item.get("id")
        if ("southbound" in mkt and "sse" in mkt) or item_id == 1:
            sse_sb = _parse_southbound_channel(item)
        elif ("southbound" in mkt and "szse" in mkt) or item_id == 3:
            szse_sb = _parse_southbound_channel(item)

    channels = [c for c in (sse_sb, szse_sb) if c is not None]
    trade_date = next((c["trade_date"] for c in channels if c.get("trade_date")), None)

    buys = [c["buy_hkd_m"] for c in channels if c.get("buy_hkd_m") is not None]
    sells = [c["sell_hkd_m"] for c in channels if c.get("sell_hkd_m") is not None]
    combined_buy = round(sum(buys), 2) if buys else None
    combined_sell = round(sum(sells), 2) if sells else None
    combined_net = (
        round(combined_buy - combined_sell, 2)
        if (combined_buy is not None and combined_sell is not None)
        else None
    )

    merged_actives: dict[str, dict[str, Any]] = {}
    for ch in channels:
        for row in ch.get("top10_actives") or []:
            tk = row["ticker"]
            acc = merged_actives.setdefault(
                tk,
                {
                    "ticker": tk,
                    "code": row["code"],
                    "name": row["name"],
                    "buy_hkd": 0.0,
                    "sell_hkd": 0.0,
                    "net_hkd": 0.0,
                    "total_hkd": 0.0,
                },
            )
            acc["buy_hkd"] = round(acc["buy_hkd"] + row["buy_hkd"], 2)
            acc["sell_hkd"] = round(acc["sell_hkd"] + row["sell_hkd"], 2)
            acc["net_hkd"] = round(acc["buy_hkd"] - acc["sell_hkd"], 2)
            acc["total_hkd"] = round(acc["total_hkd"] + row["total_hkd"], 2)

    combined_top10 = sorted(merged_actives.values(), key=lambda r: r["total_hkd"], reverse=True)[:10]

    return {
        "source": "hkex_southbound_daily",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "northbound_daily_status": L4_SUNSET_STATUS,
        "trade_date": trade_date,
        "sse_southbound": sse_sb,
        "szse_southbound": szse_sb,
        "combined_buy_hkd_m": combined_buy,
        "combined_sell_hkd_m": combined_sell,
        "combined_net_flow_hkd_m": combined_net,
        "combined_top10_actives": combined_top10,
    }


def fetch_hkex_southbound_daily(
    trade_date: str,
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse HKEX Stock Connect Southbound daily JS file via `gir_core.http_transport`."""
    day = date.fromisoformat(trade_date)
    url = HKEX_SOUTHBOUND_URL.format(yyyymmdd=day.strftime("%Y%m%d"))
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout)
    return parse_hkex_southbound_daily(raw), receipt


# ---------------------------------------------------------------------------
# 3. SFC Weekly Aggregated Short Position CSV Parser (Mandatory lag_days = 7)
# ---------------------------------------------------------------------------

def parse_sfc_weekly_short_csv(csv_text: str | bytes) -> dict[str, Any]:
    """Parse Hong Kong SFC weekly short-position CSV with mandatory `lag_days = 7` PIT tag."""
    text = _decode_text(csv_text)
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        raise ValueError("SFC weekly short CSV missing header row")

    norm_fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    date_col = next((v for k, v in norm_fields.items() if "date" in k), None)
    code_col = next((v for k, v in norm_fields.items() if "code" in k), None)
    name_col = next((v for k, v in norm_fields.items() if "name" in k), None)
    shares_col = next((v for k, v in norm_fields.items() if "share" in k), None)
    value_col = next((v for k, v in norm_fields.items() if "hk$" in k or "value" in k or "hkd" in k), None)

    if not date_col or not code_col or not shares_col or not value_col:
        raise ValueError(f"SFC weekly short CSV missing required columns: {reader.fieldnames}")

    lag_days = 7
    snapshot_dates: set[str] = set()
    by_ticker: dict[str, dict[str, Any]] = {}
    total_value_hkd = 0.0

    for row in reader:
        snap_day = _parse_iso_date(row.get(date_col))
        ticker, code = _normalize_hk_ticker(row.get(code_col))
        shares = _to_int(row.get(shares_col))
        val_hkd = _to_float(row.get(value_col))
        if not snap_day or not ticker or shares is None or val_hkd is None:
            continue
        snapshot_dates.add(snap_day)
        avail_day = (date.fromisoformat(snap_day) + timedelta(days=lag_days)).isoformat()
        by_ticker[ticker] = {
            "ticker": ticker,
            "code": code,
            "name": str(row.get(name_col) or "").strip() if name_col else "",
            "snapshot_date": snap_day,
            "earliest_pit_available_date": avail_day,
            "lag_days": lag_days,
            "short_shares": shares,
            "short_value_hkd": round(val_hkd, 2),
        }
        total_value_hkd += val_hkd

    latest_snap = max(snapshot_dates) if snapshot_dates else None
    earliest_avail = (
        (date.fromisoformat(latest_snap) + timedelta(days=lag_days)).isoformat()
        if latest_snap
        else None
    )
    top_by_value = sorted(by_ticker.values(), key=lambda r: r["short_value_hkd"], reverse=True)[:20]

    return {
        "source": "sfc_weekly_short_positions",
        "tier": L1_OFFICIAL_TIER,
        "lag_days": lag_days,
        "pit_lag_days": lag_days,
        "pit_policy": "sfc_weekly_t_plus_7_lag",
        "snapshot_date": latest_snap,
        "earliest_pit_available_date": earliest_avail,
        "stock_count": len(by_ticker),
        "total_short_value_hkd": round(total_value_hkd, 2),
        "by_ticker": by_ticker,
        "top_by_value": top_by_value,
    }


# ---------------------------------------------------------------------------
# 4. HKMA Open API Liquidity Pack (Discount Window + EFBN Interest Payment)
# ---------------------------------------------------------------------------

def _extract_hkma_records(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    recs = _as_list(_as_dict(_as_dict(payload).get("result")).get("records"))
    return [r for r in recs if isinstance(r, dict)]


def parse_hkma_liquidity_pack(
    interbank_payload: dict[str, Any] | None,
    monetary_base_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse HKMA Open API `discount_window_activities` & EFBN `interest_payment` payloads."""
    ib_recs = _extract_hkma_records(interbank_payload)
    mb_recs = _extract_hkma_records(monetary_base_payload)

    ib_latest = ib_recs[0] if ib_recs else {}
    mb_latest = mb_recs[0] if mb_recs else {}

    dw_val = _to_float(
        ib_latest.get("discount_window_activities")
        if ib_latest.get("discount_window_activities") is not None
        else ib_latest.get("disc_win_activities")
    )
    if dw_val is None:
        dw_val = _to_float(
            mb_latest.get("discount_window_activities")
            if mb_latest.get("discount_window_activities") is not None
            else mb_latest.get("disc_win_activities")
        )

    efbn_interest = _to_float(
        mb_latest.get("interest_payment")
        if mb_latest.get("interest_payment") is not None
        else mb_latest.get("efbn_interest_payment")
    )
    if efbn_interest is None:
        efbn_interest = _to_float(
            ib_latest.get("interest_payment")
            if ib_latest.get("interest_payment") is not None
            else ib_latest.get("efbn_interest_payment")
        )

    agg_bal = _to_float(
        ib_latest.get("closing_balance")
        if ib_latest.get("closing_balance") is not None
        else mb_latest.get("aggr_balance_af_disc_win")
    )
    efbn_outstanding = _to_float(
        mb_latest.get("efbn_outstanding")
        if mb_latest.get("efbn_outstanding") is not None
        else mb_latest.get("outstanding_efbn")
    )

    as_of = _parse_iso_date(ib_latest.get("end_of_date") or mb_latest.get("end_of_date"))
    return {
        "source": "hkma_liquidity_pack",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "as_of_date": as_of,
        "discount_window_activities_hkd_m": round(dw_val, 2) if dw_val is not None else None,
        "discount_window_stress": bool(dw_val is not None and dw_val > 0.0),
        "efbn_interest_payment_hkd_m": round(efbn_interest, 2) if efbn_interest is not None else None,
        "efbn_outstanding_hkd_m": round(efbn_outstanding, 2) if efbn_outstanding is not None else None,
        "aggregate_balance_hkd_m": round(agg_bal, 2) if agg_bal is not None else None,
        "base_rate_pct": _to_float(ib_latest.get("disc_win_base_rate")),
        "hibor_overnight_pct": _to_float(ib_latest.get("hibor_overnight")),
        "hibor_1m_pct": _to_float(ib_latest.get("hibor_fixing_1m")),
        "hibor_3m_pct": _to_float(ib_latest.get("hibor_fixing_3m")),
        "forecast_t1_hkd_m": _to_float(ib_latest.get("closing_balance_f1")),
        "forecast_t2_hkd_m": _to_float(ib_latest.get("closing_balance_f2")),
        "interbank_records_count": len(ib_recs),
        "monetary_base_records_count": len(mb_recs),
    }


def fetch_hkma_liquidity_pack(*, pagesize: int = 15, timeout: int = 15) -> dict[str, Any]:
    """Fetch HKMA Open API `discount_window_activities` + EFBN `interest_payment` via `http_transport`."""
    qs = urlencode({"pagesize": str(pagesize), "sortby": "end_of_date", "sortorder": "desc"})
    endpoints = {
        "interbank_liquidity": f"{HKMA_INTERBANK_URL}?{qs}",
        "monetary_base": f"{HKMA_MONETARY_BASE_URL}?{qs}",
    }
    payloads: dict[str, Any] = {}
    receipts: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}

    for key, url in endpoints.items():
        try:
            body, receipt = http_transport.fetch_json(url, timeout=timeout)
            payloads[key] = body
            receipts[key] = receipt.as_dict()
        except Exception as exc:  # noqa: BLE001
            errors[key] = http_transport.redact_secrets(f"{type(exc).__name__}: {exc}")[:160]

    parsed = parse_hkma_liquidity_pack(
        payloads.get("interbank_liquidity"),
        payloads.get("monetary_base"),
    )
    parsed["ok"] = bool(payloads) and not errors
    parsed["receipts"] = receipts
    parsed["errors"] = errors
    return parsed


# ---------------------------------------------------------------------------
# 5. CFFEX rtj CSV (Dividend-Adjusted Basis) + ccpm XML (<shortname> Net Delta)
# ---------------------------------------------------------------------------

_CFFEX_EQUITY_PRODUCTS = ("IF", "IH", "IC", "IM")
_CONTRACT_RE = re.compile(r"^(IF|IH|IC|IM)(\d{4})$")


def _parse_cffex_rtj_csv(
    rtj_csv: str | bytes,
    *,
    spot_prices: dict[str, float] | None = None,
    expected_div_points: dict[str, float] | None = None,
    trade_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    text = _decode_text(rtj_csv, fallback_encoding="gb18030")
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CFFEX rtj CSV missing header")

    fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    col_inst = next((v for k, v in fields.items() if k in ("合约代码", "instrumentid", "contract")), None)
    col_close = next((v for k, v in fields.items() if k in ("今收盘", "close", "closeprice")), None)
    col_settle = next((v for k, v in fields.items() if k in ("今结算", "settlement", "settlementprice")), None)
    col_oi = next((v for k, v in fields.items() if k in ("持仓量", "open_interest", "openinterest", "oi")), None)
    col_vol = next((v for k, v in fields.items() if k in ("成交量", "volume")), None)

    if not col_inst:
        raise ValueError(f"CFFEX rtj CSV missing contract column: {reader.fieldnames}")

    contracts_by_prod: dict[str, list[dict[str, Any]]] = {p: [] for p in _CFFEX_EQUITY_PRODUCTS}
    for row in reader:
        inst = str(row.get(col_inst) or "").strip().upper()
        m = _CONTRACT_RE.match(inst)
        if not m:
            continue
        prod, yymm = m.group(1), m.group(2)
        close_px = _to_float(row.get(col_close)) if col_close else None
        settle_px = _to_float(row.get(col_settle)) if col_settle else None
        oi = _to_int(row.get(col_oi)) if col_oi else 0
        vol = _to_int(row.get(col_vol)) if col_vol else 0
        px = settle_px if settle_px is not None else close_px
        if px is None or px <= 0:
            continue
        yr = 2000 + int(yymm[:2])
        mo = int(yymm[2:4])
        expiry = _third_friday_of_month(yr, mo).isoformat() if 1 <= mo <= 12 else None
        contracts_by_prod[prod].append({
            "contract": inst,
            "product": prod,
            "yymm": yymm,
            "expiry_date": expiry,
            "close": round(close_px, 2) if close_px is not None else None,
            "settlement": round(settle_px, 2) if settle_px is not None else None,
            "price_used": round(px, 2),
            "open_interest": oi or 0,
            "volume": vol or 0,
        })

    spots = {k.upper(): float(v) for k, v in (spot_prices or {}).items() if _to_float(v) is not None}
    divs = {k.upper(): float(v) for k, v in (expected_div_points or {}).items() if _to_float(v) is not None}
    td_obj = date.fromisoformat(trade_date) if trade_date else None

    out: dict[str, dict[str, Any]] = {}
    for prod, rows in contracts_by_prod.items():
        if not rows:
            continue
        rows.sort(key=lambda r: (-r["open_interest"], r["yymm"]))
        main = dict(rows[0])
        spot = spots.get(prod)
        div_pts = divs.get(prod, 0.0)
        if spot is not None and spot > 0:
            raw_basis = main["price_used"] - spot
            div_adj_basis = raw_basis + div_pts
            raw_basis_pct = (raw_basis / spot) * 100.0
            div_adj_pct = (div_adj_basis / spot) * 100.0
            dte: int | None = None
            ann_div_adj_pct: float | None = None
            if td_obj is not None and main.get("expiry_date"):
                dte = max(1, (date.fromisoformat(main["expiry_date"]) - td_obj).days)
                ann_div_adj_pct = round(div_adj_pct * (365.0 / dte), 2)
            main.update({
                "spot_price": round(spot, 2),
                "expected_div_points": round(div_pts, 2),
                "raw_basis": round(raw_basis, 2),
                "raw_basis_pct": round(raw_basis_pct, 3),
                "div_adjusted_basis": round(div_adj_basis, 2),
                "div_adjusted_basis_pct": round(div_adj_pct, 3),
                "days_to_expiry": dte,
                "ann_div_adjusted_basis_pct": ann_div_adj_pct,
            })
        main["all_contracts_count"] = len(rows)
        out[prod] = main
    return out


def parse_cffex_rtj_and_ccpm(
    rtj_csv: str | bytes,
    ccpm_xml: str | bytes | dict[str, str | bytes],
    *,
    spot_prices: dict[str, float] | None = None,
    expected_div_points: dict[str, float] | None = None,
    trade_date: str | None = None,
) -> dict[str, Any]:
    """Parse CFFEX daily settlement CSV (`rtj`) + member XML (`ccpm`) for `IF/IH/IC/IM`."""
    xml_date: str | None = None
    positioning: dict[str, dict[str, Any]] = {}
    if isinstance(ccpm_xml, dict):
        items = [(str(k).strip().upper(), v) for k, v in ccpm_xml.items() if v]
    elif ccpm_xml:
        items = [("", ccpm_xml)]
    else:
        items = []

    for key_hint, blob in items:
        prods = (key_hint,) if key_hint in _CFFEX_EQUITY_PRODUCTS else _CFFEX_EQUITY_PRODUCTS
        for prod in prods:
            try:
                res = cffex.parse_cffex_member_xml(blob, prod, include_members=True)
            except ValueError:
                continue
            if res.get("trade_date"):
                xml_date = res["trade_date"]
            positioning[prod] = res

    resolved_date = trade_date or xml_date
    basis = _parse_cffex_rtj_csv(
        rtj_csv,
        spot_prices=spot_prices,
        expected_div_points=expected_div_points,
        trade_date=resolved_date,
    )
    return {
        "source": "cffex_rtj_and_ccpm",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": resolved_date,
        "basis_by_product": basis,
        "positioning_by_product": positioning,
    }


# ---------------------------------------------------------------------------
# 6. National Team Big-12 ETF Flow & A-Share Margin Turnover Regime
# ---------------------------------------------------------------------------

def compute_national_team_big12_flow(
    etf_shares_by_code: dict[str, Any],
) -> dict[str, Any]:
    """Track daily net creation/redemption flow across the National Team Big-12 A-share ETFs."""
    normalized: dict[str, Any] = {}
    for raw_code, val in (etf_shares_by_code or {}).items():
        code = _normalize_a_code(raw_code)
        if code:
            normalized[code] = val

    per_etf: dict[str, dict[str, Any]] = {}
    by_bucket: dict[str, float] = {}
    total_cny = 0.0

    for code, meta in NATIONAL_TEAM_BIG12_ETFS.items():
        entry = normalized.get(code)
        if entry is None:
            continue
        share_delta: float | None = None
        nav: float | None = None

        if isinstance(entry, dict):
            nav = _to_float(entry.get("nav") or entry.get("price") or entry.get("iopv"))
            if entry.get("share_change") is not None:
                share_delta = _to_float(entry.get("share_change"))
            elif entry.get("curr_shares") is not None and entry.get("prev_shares") is not None:
                c_sh = _to_float(entry.get("curr_shares"))
                p_sh = _to_float(entry.get("prev_shares"))
                if c_sh is not None and p_sh is not None:
                    share_delta = c_sh - p_sh
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            # Series of (date, shares, nav) sorted ascending
            prev_row, curr_row = entry[-2], entry[-1]
            if isinstance(prev_row, (list, tuple)) and isinstance(curr_row, (list, tuple)):
                p_sh = _to_float(prev_row[1]) if len(prev_row) >= 2 else None
                c_sh = _to_float(curr_row[1]) if len(curr_row) >= 2 else None
                nav = _to_float(curr_row[2]) if len(curr_row) >= 3 else None
                if p_sh is not None and c_sh is not None:
                    share_delta = c_sh - p_sh

        if share_delta is None or nav is None or nav <= 0:
            continue

        flow_cny = share_delta * nav
        flow_100m = flow_cny / 1e8
        total_cny += flow_cny
        bucket = meta["bucket"]
        by_bucket[bucket] = round(by_bucket.get(bucket, 0.0) + flow_100m, 2)
        per_etf[code] = {
            "code": code,
            "name": meta["name"],
            "bucket": bucket,
            "share_delta": round(share_delta, 2),
            "nav": round(nav, 4),
            "net_flow_cny": round(flow_cny, 2),
            "net_flow_cny_100m": round(flow_100m, 2),
        }

    total_100m = round(total_cny / 1e8, 2)
    if total_100m >= 50.0:
        signal = "heavy_support_inflow"
    elif total_100m >= 15.0:
        signal = "moderate_support_inflow"
    elif total_100m <= -15.0:
        signal = "net_redemption_outflow"
    else:
        signal = "neutral_flow"

    missing = [code for code in NATIONAL_TEAM_BIG12_ETFS if code not in per_etf]
    return {
        "source": "national_team_big12_etf_flow",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "tracked_universe_size": len(NATIONAL_TEAM_BIG12_ETFS),
        "covered_count": len(per_etf),
        "missing_codes": missing,
        "total_net_flow_cny": round(total_cny, 2),
        "total_net_flow_cny_100m": total_100m,
        "by_index_bucket_100m": by_bucket,
        "by_etf": per_etf,
        "intervention_signal": signal,
    }


def classify_margin_turnover_regime(margin_buy_pct: float) -> dict[str, Any]:
    """Classify A-share margin buy % of total turnover (`<8%` cold / `10-11%` hot / `>11%` overheat)."""
    if isinstance(margin_buy_pct, bool) or not isinstance(margin_buy_pct, (int, float)):
        raise ValueError(f"margin_buy_pct must be numeric, got {margin_buy_pct!r}")
    val = float(margin_buy_pct)
    if not math.isfinite(val) or val < 0:
        raise ValueError(f"margin_buy_pct must be finite and non-negative, got {margin_buy_pct!r}")

    cold_upper, hot_lower, overheat_lower = MARGIN_TURNOVER_THRESHOLDS
    if val < cold_upper:
        regime, band, risk_flag = "cold", f"<{cold_upper:g}%", "low_leverage_sentiment"
    elif val < hot_lower:
        regime, band, risk_flag = "normal", f"{cold_upper:g}%-{hot_lower:g}%", "healthy_participation"
    elif val <= overheat_lower:
        regime, band, risk_flag = "hot", f"{hot_lower:g}%-{overheat_lower:g}%", "elevated_leverage_watch"
    else:
        regime, band, risk_flag = "overheat", f">{overheat_lower:g}%", "crowded_leverage_red_flag"

    return {
        "margin_buy_pct": round(val, 3),
        "regime": regime,
        "threshold_band": band,
        "risk_flag": risk_flag,
    }


# ---------------------------------------------------------------------------
# 7. NY Fed (Repo/RRP, SOMA, Primary Dealers FR 2004) & Treasury QRA Pack
# ---------------------------------------------------------------------------

_NYFED_UNIT_DIVISORS: dict[str, float] = {
    "usd": 1e9,
    "usd_b": 1.0,
}


def _nyfed_usd_b_divisor(input_unit: str) -> float:
    unit_key = str(input_unit).strip().lower()
    divisor = _NYFED_UNIT_DIVISORS.get(unit_key)
    if divisor is None:
        raise ValueError(f"Unsupported NY Fed input_unit {input_unit!r}; expected 'usd' or 'usd_b'")
    return divisor


def parse_nyfed_repo_json(
    payload: dict[str, Any],
    *,
    input_unit: str = "usd",
) -> dict[str, Any]:
    """Parse NY Fed Repo / ON RRP operations JSON (official fields are in USD dollars)."""
    scale = _nyfed_usd_b_divisor(input_unit)
    ops = _as_list(_as_dict(_as_dict(payload).get("repo")).get("operations"))
    latest_rrp: dict[str, Any] | None = None
    latest_repo: dict[str, Any] | None = None

    def _op_date(op: dict[str, Any]) -> str:
        return _parse_iso_date(op.get("operationDate")) or ""

    for op in sorted((o for o in ops if isinstance(o, dict)), key=_op_date):
        op_type = str(op.get("operationType") or "").lower()
        amt_raw = _to_float(op.get("totalAmtAccepted"))
        if amt_raw is None:
            continue
        amt_usd_b = round(amt_raw / scale, 6)
        rec = {
            "operation_date": _op_date(op),
            "operation_type": op.get("operationType"),
            "accepted_usd_b": amt_usd_b,
            "participating_counterparties": _to_int(op.get("participatingCpty")),
        }
        if "reverse" in op_type:
            latest_rrp = rec
        elif "repo" in op_type:
            latest_repo = rec

    return {
        "latest_on_rrp": latest_rrp,
        "latest_srf_repo": latest_repo,
        "operations_parsed": len(ops),
    }


def parse_nyfed_soma_json(
    payload: dict[str, Any],
    *,
    input_unit: str = "usd",
) -> dict[str, Any]:
    """Parse NY Fed SOMA summary JSON (official fields are in USD dollars)."""
    scale = _nyfed_usd_b_divisor(input_unit)
    rows = _as_list(_as_dict(_as_dict(payload).get("soma")).get("summary"))
    cleaned: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        day = _parse_iso_date(r.get("asOfDate"))
        total = _to_float(r.get("total"))
        if not day or total is None:
            continue
        bills = (_to_float(r.get("bills")) or 0.0) / scale
        notesbonds = (_to_float(r.get("notesbonds")) or 0.0) / scale
        tips = (_to_float(r.get("tips")) or 0.0) / scale
        mbs = (_to_float(r.get("mbs")) or 0.0) / scale
        cleaned.append({
            "as_of_date": day,
            "total_usd_b": round(total / scale, 6),
            "treasuries_usd_b": round(bills + notesbonds + tips, 6),
            "mbs_usd_b": round(mbs, 6),
        })
    cleaned.sort(key=lambda x: x["as_of_date"])
    if not cleaned:
        return {"as_of_date": None, "total_usd_b": None, "weekly_change_usd_b": None, "count": 0}
    latest = cleaned[-1]
    weekly_chg = round(latest["total_usd_b"] - cleaned[-2]["total_usd_b"], 6) if len(cleaned) >= 2 else None
    return {**latest, "weekly_change_usd_b": weekly_chg, "count": len(cleaned)}


def parse_nyfed_primary_dealers_json(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse NY Fed FR 2004 Primary Dealer Statistics JSON (`pit_lag_days = 8`)."""
    rows = _as_list(_as_dict(_as_dict(payload).get("pd")).get("timeseries"))
    latest_date: str | None = None
    values_by_key: dict[str, float] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        day = _parse_iso_date(r.get("asofdate") or r.get("asOfDate"))
        kid = str(r.get("keyid") or r.get("keyId") or "").strip()
        val = _to_float(r.get("value"))
        if not day or not kid or val is None:
            continue
        if latest_date is None or day > latest_date:
            latest_date = day
            values_by_key = {kid: val}
        elif day == latest_date:
            values_by_key[kid] = val
    return {
        "as_of_date": latest_date,
        "pit_lag_days": 8,
        "series_count": len(values_by_key),
        "positions_usd_m": values_by_key,
    }


def parse_treasury_mspd_qra_bills_share(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse Treasury Fiscal Data `mspd_table_1` and compute QRA T-Bills Share % of Marketable Debt."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Treasury MSPD Table 1 payload missing data list")

    by_date: dict[str, dict[str, float]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        day = _parse_iso_date(r.get("record_date"))
        desc = str(r.get("security_type_desc") or "").strip()
        amt = _to_float(r.get("total_mil_amt"))
        if not day or not desc or amt is None:
            continue
        by_date.setdefault(day, {})[desc.lower()] = amt

    if not by_date:
        return {
            "record_date": None,
            "bills_usd_m": None,
            "total_marketable_usd_m": None,
            "bills_share_pct": None,
            "above_tbac_20pct_guideline": None,
        }

    latest_day = max(by_date.keys())
    snap = by_date[latest_day]
    bills = snap.get("bills")
    total_mkt = snap.get("total marketable")
    if total_mkt is None:
        mkt_keys = (
            "bills",
            "notes",
            "bonds",
            "treasury inflation-protected securities (tips)",
            "floating rate notes (frn)",
            "federal financing bank",
        )
        parts = [snap[k] for k in mkt_keys if k in snap]
        total_mkt = sum(parts) if parts else None

    share_pct = round((bills / total_mkt) * 100.0, 2) if (bills is not None and total_mkt and total_mkt > 0) else None
    return {
        "record_date": latest_day,
        "bills_usd_m": round(bills, 2) if bills is not None else None,
        "total_marketable_usd_m": round(total_mkt, 2) if total_mkt is not None else None,
        "bills_share_pct": share_pct,
        "tbac_recommended_band_pct": [15.0, 20.0],
        "above_tbac_20pct_guideline": bool(share_pct is not None and share_pct > 20.0),
    }


def fetch_nyfed_and_qra_pack(*, timeout: int = 15) -> dict[str, Any]:
    """Fetch NY Fed Repo/RRP + SOMA + Primary Dealers FR 2004 + Treasury MSPD QRA via `http_transport`."""
    mspd_url = f"{TREASURY_MSPD_TABLE1_URL}?{urlencode({'sort': '-record_date', 'page[size]': '50'})}"
    endpoints = {
        "nyfed_repo": (NYFED_REPO_URL, parse_nyfed_repo_json),
        "nyfed_soma": (NYFED_SOMA_URL, parse_nyfed_soma_json),
        "nyfed_primary_dealers": (NYFED_PRIMARY_DEALERS_URL, parse_nyfed_primary_dealers_json),
        "treasury_mspd_qra": (mspd_url, parse_treasury_mspd_qra_bills_share),
    }
    data: dict[str, Any] = {}
    receipts: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}

    for key, (url, parser) in endpoints.items():
        try:
            body, receipt = http_transport.fetch_json(url, timeout=timeout)
            data[key] = parser(body)
            receipts[key] = receipt.as_dict()
        except Exception as exc:  # noqa: BLE001
            errors[key] = http_transport.redact_secrets(f"{type(exc).__name__}: {exc}")[:160]

    return {
        "source": "nyfed_and_treasury_qra_pack",
        "tier": L1_OFFICIAL_TIER,
        "ok": bool(data) and not errors,
        "data": data,
        "receipts": receipts,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 8. CFTC Traders in Financial Futures (TFF) JSON Parser (Mandatory lag_days=3)
# ---------------------------------------------------------------------------

def parse_cftc_tff_json(payload: list[dict[str, Any]] | dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse CFTC TFF JSON into Leveraged-Money & Asset-Manager net positioning (`lag_days = 3`)."""
    if isinstance(payload, (bytes, bytearray)):
        parsed = json.loads(_decode_text(payload))
    elif isinstance(payload, str):
        parsed = json.loads(payload)
    else:
        parsed = payload

    rows = parsed.get("data") if isinstance(parsed, dict) else parsed
    if not isinstance(rows, list):
        raise ValueError("CFTC TFF payload must be a JSON list or dict containing 'data' list")

    lag_days = 3
    by_code_rows: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        day = _parse_iso_date(r.get("report_date_as_yyyy_mm_dd") or r.get("as_of_date_in_form_yyyy_mm_dd"))
        code = str(r.get("cftc_contract_market_code") or "").strip().upper()
        if not day or not code:
            continue
        oi = _to_int(r.get("open_interest_all")) or 0
        lev_l = _to_int(r.get("lev_money_positions_long"))
        lev_s = _to_int(r.get("lev_money_positions_short"))
        am_l = _to_int(r.get("asset_mgr_positions_long"))
        am_s = _to_int(r.get("asset_mgr_positions_short"))
        dlr_l = _to_int(r.get("dealer_positions_long_all"))
        dlr_s = _to_int(r.get("dealer_positions_short_all"))
        if lev_l is None or lev_s is None or am_l is None or am_s is None:
            continue
        lev_net = lev_l - lev_s
        am_net = am_l - am_s
        dlr_net = (dlr_l - dlr_s) if (dlr_l is not None and dlr_s is not None) else None
        avail_day = (date.fromisoformat(day) + timedelta(days=lag_days)).isoformat()
        by_code_rows.setdefault(code, []).append({
            "report_date": day,
            "earliest_pit_available_date": avail_day,
            "lag_days": lag_days,
            "cftc_code": code,
            "market_name": str(r.get("market_and_exchange_names") or "").strip(),
            "open_interest": oi,
            "lev_money_long": lev_l,
            "lev_money_short": lev_s,
            "lev_money_net": lev_net,
            "lev_money_net_oi_pct": round(100.0 * lev_net / oi, 2) if oi > 0 else 0.0,
            "asset_mgr_long": am_l,
            "asset_mgr_short": am_s,
            "asset_mgr_net": am_net,
            "asset_mgr_net_oi_pct": round(100.0 * am_net / oi, 2) if oi > 0 else 0.0,
            "dealer_net": dlr_net,
            "am_minus_lev_divergence": am_net - lev_net,
        })

    contracts: dict[str, dict[str, Any]] = {}
    for code, recs in by_code_rows.items():
        recs.sort(key=lambda x: x["report_date"])
        latest = dict(recs[-1])
        if len(recs) >= 2:
            latest["lev_money_net_wow"] = latest["lev_money_net"] - recs[-2]["lev_money_net"]
            latest["asset_mgr_net_wow"] = latest["asset_mgr_net"] - recs[-2]["asset_mgr_net"]
        else:
            latest["lev_money_net_wow"] = None
            latest["asset_mgr_net_wow"] = None
        latest["history_weeks"] = len(recs)
        contracts[code] = latest

    latest_report_date = max((c["report_date"] for c in contracts.values()), default=None)
    return {
        "source": "cftc_tff_positioning",
        "tier": L1_OFFICIAL_TIER,
        "lag_days": lag_days,
        "pit_lag_days": lag_days,
        "latest_report_date": latest_report_date,
        "contract_count": len(contracts),
        "contracts": contracts,
    }


def parse_cftc_disaggregated_cot_json(
    payload: list[dict[str, Any]] | dict[str, Any] | bytes | str,
) -> dict[str, Any]:
    """Parse CFTC Disaggregated Futures-Only COT JSON (`72hh-3qpy.json`, mandatory `lag_days = 3`)."""
    if isinstance(payload, (bytes, bytearray)):
        parsed = json.loads(_decode_text(payload))
    elif isinstance(payload, str):
        parsed = json.loads(payload)
    else:
        parsed = payload

    rows = parsed.get("data") if isinstance(parsed, dict) else parsed
    if not isinstance(rows, list):
        raise ValueError("CFTC Disaggregated COT payload must be a JSON list or dict containing 'data' list")

    lag_days = 3
    by_code_date: dict[str, dict[str, dict[str, Any]]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        day = _parse_iso_date(
            r.get("report_date_as_yyyy_mm_dd") or r.get("as_of_date_in_form_yyyy_mm_dd")
        )
        code = str(r.get("cftc_contract_market_code") or "").strip().upper()
        if not day or not code:
            continue
        oi = _to_int(r.get("open_interest_all")) or 0
        mm_l = _to_int(r.get("m_money_positions_long_all"))
        mm_s = _to_int(r.get("m_money_positions_short_all"))
        mm_sp = _to_int(r.get("m_money_positions_spread_all"))
        pm_l = _to_int(r.get("prod_merc_positions_long_all"))
        pm_s = _to_int(r.get("prod_merc_positions_short_all"))
        sw_l = _to_int(r.get("swap_positions_long_all"))
        sw_s = _to_int(
            r.get("swap__positions_short_all")
            if r.get("swap__positions_short_all") is not None
            else r.get("swap_positions_short_all")
        )
        if mm_l is None or mm_s is None:
            continue
        mm_net = mm_l - mm_s
        pm_net = (pm_l - pm_s) if (pm_l is not None and pm_s is not None) else None
        sw_net = (sw_l - sw_s) if (sw_l is not None and sw_s is not None) else None
        avail_day = (date.fromisoformat(day) + timedelta(days=lag_days)).isoformat()
        # Deduplicate (cftc_code, report_date), keeping the latest row in payload order
        by_code_date.setdefault(code, {})[day] = {
            "report_date": day,
            "earliest_pit_available_date": avail_day,
            "lag_days": lag_days,
            "cftc_code": code,
            "market_name": str(r.get("market_and_exchange_names") or "").strip(),
            "open_interest": oi,
            "m_money_long": mm_l,
            "m_money_short": mm_s,
            "m_money_spread": mm_sp,
            "m_money_net": mm_net,
            "m_money_net_oi_pct": round(100.0 * mm_net / oi, 2) if oi > 0 else 0.0,
            "prod_merc_long": pm_l,
            "prod_merc_short": pm_s,
            "prod_merc_net": pm_net,
            "prod_merc_net_oi_pct": (
                round(100.0 * pm_net / oi, 2) if (pm_net is not None and oi > 0) else None
            ),
            "swap_net": sw_net,
        }

    if not by_code_date:
        raise ValueError("CFTC Disaggregated COT payload yielded zero valid contract observations")

    contracts: dict[str, dict[str, Any]] = {}
    for code, date_map in by_code_date.items():
        recs = [date_map[d] for d in sorted(date_map.keys())]
        latest = dict(recs[-1])
        if len(recs) >= 2:
            latest["m_money_net_wow"] = latest["m_money_net"] - recs[-2]["m_money_net"]
            if latest["prod_merc_net"] is not None and recs[-2]["prod_merc_net"] is not None:
                latest["prod_merc_net_wow"] = latest["prod_merc_net"] - recs[-2]["prod_merc_net"]
            else:
                latest["prod_merc_net_wow"] = None
        else:
            latest["m_money_net_wow"] = None
            latest["prod_merc_net_wow"] = None
        latest["history_weeks"] = len(recs)
        contracts[code] = latest

    latest_report_date = max((c["report_date"] for c in contracts.values()), default=None)
    return {
        "source": "cftc_disaggregated_cot",
        "tier": L1_OFFICIAL_TIER,
        "lag_days": lag_days,
        "pit_lag_days": lag_days,
        "pit_release_clock": "Friday 15:30 ET (America/New_York)",
        "latest_report_date": latest_report_date,
        "contract_count": len(contracts),
        "contracts": contracts,
    }


def fetch_cftc_disaggregated_cot(
    *,
    limit: int = 200,
    contract_codes: Sequence[str] | None = None,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse CFTC Disaggregated COT JSON with mandatory Friday 15:30 ET PIT lag metadata."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    params: dict[str, str] = {
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": str(limit),
    }
    if contract_codes:
        cleaned_codes: list[str] = []
        for code in contract_codes:
            c = str(code or "").strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{4,10}", c):
                raise ValueError(f"Invalid CFTC contract market code: {code!r}")
            cleaned_codes.append(f"'{c}'")
        if cleaned_codes:
            params["$where"] = f"cftc_contract_market_code in ({','.join(cleaned_codes)})"
    url = _validate_official_https_url(
        f"{CFTC_DISAGGREGATED_COT_API_URL}?{urlencode(params)}",
        ("publicreporting.cftc.gov",),
    )
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout, pin_public_ip=True)
    parsed = parse_cftc_disaggregated_cot_json(raw)
    return parsed, receipt


# ---------------------------------------------------------------------------
# 8B. US Treasury Daily TGA (DTS Operating Cash Balance) Parser & Fetcher
# ---------------------------------------------------------------------------

def parse_treasury_dts_tga_json(
    payload: dict[str, Any] | bytes | str,
) -> dict[str, Any]:
    """Parse US Treasury Fiscal Data DTS `operating_cash_balance` for daily TGA & -delta_TGA flows."""
    if isinstance(payload, (bytes, bytearray)):
        parsed = json.loads(_decode_text(payload))
    elif isinstance(payload, str):
        parsed = json.loads(payload)
    else:
        parsed = payload

    if not isinstance(parsed, dict) or not isinstance(parsed.get("data"), list):
        raise ValueError("Treasury DTS TGA payload must be a JSON object with a 'data' list")

    by_date: dict[str, dict[str, Any]] = {}
    for row in parsed["data"]:
        if not isinstance(row, dict):
            continue
        acct = str(row.get("account_type") or "").strip()
        acct_low = acct.lower()
        if "opening balance" in acct_low:
            continue
        is_closing_row = "closing balance" in acct_low and (
            "treasury general account" in acct_low or "(tga)" in acct_low
        )
        is_legacy_tga = (
            "treasury general account" in acct_low
            and "closing balance" not in acct_low
            and "opening balance" not in acct_low
        )
        if not (is_closing_row or is_legacy_tga):
            continue
        rec_date = _parse_iso_date(row.get("record_date"))
        if not rec_date:
            continue
        close_bal = _to_float(row.get("close_today_bal"))
        open_bal = _to_float(row.get("open_today_bal"))
        bal = close_bal if close_bal is not None else (open_bal if is_closing_row else None)
        if bal is None or bal < 0.0:
            continue
        by_date[rec_date] = {
            "record_date": rec_date,
            "tga_usd_m": round(bal, 2),
            "tga_usd_b": round(bal / 1000.0, 3),
            "account_type": acct,
        }

    history = [by_date[d] for d in sorted(by_date.keys())]
    if not history:
        raise ValueError("Treasury DTS TGA payload yielded zero valid TGA closing balance observations")

    latest = history[-1]
    latest_bal = latest["tga_usd_m"]
    latest_date = latest["record_date"]
    earliest_avail = _next_us_business_day(date.fromisoformat(latest_date)).isoformat()

    def _window_delta(lookback: int) -> tuple[float | None, float | None, float | None]:
        if len(history) <= lookback:
            return None, None, None
        delta_m = round(latest_bal - history[-1 - lookback]["tga_usd_m"], 2)
        liq_m = round(-delta_m, 2)
        liq_b = round(liq_m / 1000.0, 3)
        return delta_m, liq_m, liq_b

    d1_m, liq1_m, liq1_b = _window_delta(1)
    d5_m, liq5_m, liq5_b = _window_delta(5)
    d20_m, liq20_m, liq20_b = _window_delta(20)

    return {
        "source": "treasury_dts_tga",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "pit_release_clock": "16:00 ET (America/New_York) next US federal business day",
        "record_date": latest_date,
        "earliest_pit_available_date": earliest_avail,
        "observations": len(history),
        "tga_closing_balance_usd_m": latest_bal,
        "tga_closing_balance_usd_b": latest["tga_usd_b"],
        "delta_1d_usd_m": d1_m,
        "delta_5d_usd_m": d5_m,
        "delta_20d_usd_m": d20_m,
        "liquidity_impact_1d_usd_m": liq1_m,
        "liquidity_impact_5d_usd_m": liq5_m,
        "liquidity_impact_20d_usd_m": liq20_m,
        "liquidity_impact_1d_usd_b": liq1_b,
        "liquidity_impact_5d_usd_b": liq5_b,
        "liquidity_impact_20d_usd_b": liq20_b,
        "history": history,
    }


def fetch_treasury_dts_tga(
    *,
    since: str | None = None,
    page_size: int = 120,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse US Treasury DTS daily TGA operating cash balance via `http_transport`."""
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
        raise ValueError(f"page_size must be a positive integer, got {page_size!r}")
    params: dict[str, str] = {"sort": "-record_date", "page[size]": str(page_size)}
    if since:
        params["filter"] = f"record_date:gte:{date.fromisoformat(since).isoformat()}"
    url = _validate_official_https_url(
        f"{TREASURY_DTS_TGA_URL}?{urlencode(params)}",
        ("api.fiscaldata.treasury.gov",),
    )
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout, pin_public_ip=True)
    return parse_treasury_dts_tga_json(raw), receipt


# ---------------------------------------------------------------------------
# 9. Prediction Market Odds Parser (Polymarket + Kalshi — Strictly L2 Reference)
# ---------------------------------------------------------------------------

def _parse_iso_datetime_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        iso_d = _parse_iso_date(s)
        if iso_d:
            d = date.fromisoformat(iso_d)
            return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=timezone.utc)
    return None


def _parse_polymarket_list(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, (bytes, bytearray, str)):
        payload = json.loads(_decode_text(payload))

    raw_markets: list[dict[str, Any]] = []
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                if isinstance(item.get("markets"), list):
                    ev_vol24 = item.get("volume24hr")
                    ev_liq = item.get("liquidity")
                    ev_end = item.get("endDate")
                    for m in item["markets"]:
                        if isinstance(m, dict):
                            merged = dict(m)
                            if merged.get("volume24hr") is None and ev_vol24 is not None:
                                merged["volume24hr"] = ev_vol24
                            if merged.get("liquidityNum") is None and merged.get("liquidity") is None and ev_liq is not None:
                                merged["liquidity"] = ev_liq
                            if not merged.get("endDate") and ev_end:
                                merged["endDate"] = ev_end
                            raw_markets.append(merged)
                else:
                    raw_markets.append(item)
    elif isinstance(payload, dict):
        if isinstance(payload.get("markets"), list):
            raw_markets.extend(m for m in payload["markets"] if isinstance(m, dict))
        elif isinstance(payload.get("events"), list):
            for ev in payload["events"]:
                if isinstance(ev, dict) and isinstance(ev.get("markets"), list):
                    raw_markets.extend(m for m in ev["markets"] if isinstance(m, dict))

    out: list[dict[str, Any]] = []
    for m in raw_markets:
        question = str(m.get("question") or m.get("title") or "").strip()
        outcomes = m.get("outcomes")
        prices = m.get("outcomePrices")
        clob_ids = m.get("clobTokenIds")
        if isinstance(outcomes, str):
            try:
                outcomes = json.loads(outcomes)
            except ValueError:
                outcomes = []
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except ValueError:
                prices = []
        if isinstance(clob_ids, str):
            try:
                clob_ids = json.loads(clob_ids)
            except ValueError:
                clob_ids = []
        yes_prob: float | None = None
        if isinstance(outcomes, list) and isinstance(prices, list) and len(outcomes) == len(prices):
            for label, px in zip(outcomes, prices):
                if str(label).strip().lower() == "yes":
                    yes_prob = _to_float(px)
                    break
            if yes_prob is None and prices:
                yes_prob = _to_float(prices[0])
        elif m.get("yes_prob") is not None:
            yes_prob = _to_float(m.get("yes_prob"))

        if not question or yes_prob is None:
            continue
        if yes_prob > 1.0 and yes_prob <= 100.0:
            yes_prob /= 100.0
        yes_prob = max(0.0, min(1.0, yes_prob))

        best_bid = _to_float(m.get("bestBid"))
        best_ask = _to_float(m.get("bestAsk"))
        spread = _to_float(m.get("spread"))
        if spread is None and best_bid is not None and best_ask is not None and best_ask >= best_bid:
            spread = round(best_ask - best_bid, 4)

        vol_24h = _to_float(
            m.get("volume24hr")
            if m.get("volume24hr") is not None
            else m.get("volume_24h")
        )
        liq_usd = _to_float(m.get("liquidityNum") if m.get("liquidityNum") is not None else m.get("liquidity"))
        end_raw = m.get("endDate") or m.get("end_date")
        out.append({
            "venue": "polymarket",
            "id": str(m.get("slug") or m.get("id") or ""),
            "question": question,
            "yes_prob": round(yes_prob, 4),
            "no_prob": round(1.0 - yes_prob, 4),
            "volume_usd": _to_float(m.get("volumeNum") if m.get("volumeNum") is not None else m.get("volume")),
            "volume_24h_usd": vol_24h,
            "liquidity_usd": liq_usd,
            "spread": round(spread, 4) if spread is not None else None,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "clob_token_ids": list(clob_ids) if isinstance(clob_ids, list) else [],
            "end_date": _parse_iso_date(end_raw),
            "end_timestamp_raw": str(end_raw) if end_raw else None,
            "active": m.get("active", True),
            "closed": bool(m.get("closed", False)),
        })
    return out


def filter_polymarket_liquidity_gate(
    markets: Sequence[dict[str, Any]],
    *,
    min_vol24h: float = 25_000.0,
    min_liquidity: float = 50_000.0,
    max_spread: float = 0.04,
    min_prob: float = 0.03,
    max_prob: float = 0.97,
    min_hours_to_end: float = 24.0,
    now_utc: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply Polymarket 4-stage institutional liquidity gate.

    Stages:
      1. `volume_24h_usd >= min_vol24h` (default `$25,000`)
      2. `liquidity_usd >= min_liquidity` (default `$50,000`)
      3. `spread <= max_spread` (default `0.04`)
      4. Exclude expiring tail contracts (`hours_to_end < min_hours_to_end` or `closed=True`)
         and extreme settled/near-certain probabilities (`<= min_prob` or `>= max_prob`).
    """
    ref_now = now_utc.astimezone(timezone.utc) if (now_utc and now_utc.tzinfo) else (
        now_utc.replace(tzinfo=timezone.utc) if now_utc else datetime.now(timezone.utc)
    )
    passed: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for m in markets:
        reasons: list[str] = []
        vol24 = _to_float(m.get("volume_24h_usd"))
        liq = _to_float(m.get("liquidity_usd"))
        sp = _to_float(m.get("spread"))
        prob = _to_float(m.get("yes_prob"))

        if vol24 is None or vol24 < min_vol24h:
            reasons.append(f"vol24h_below_{int(min_vol24h)}")
        if liq is None or liq < min_liquidity:
            reasons.append(f"liquidity_below_{int(min_liquidity)}")
        if sp is None or sp > max_spread:
            reasons.append(f"spread_above_{max_spread:g}")
        if prob is None or prob <= min_prob or prob >= max_prob:
            reasons.append("extreme_probability")
        if bool(m.get("closed")):
            reasons.append("market_closed")
        end_dt = _parse_iso_datetime_utc(m.get("end_timestamp_raw") or m.get("end_date"))
        if end_dt is not None:
            hours_left = (end_dt - ref_now).total_seconds() / 3600.0
            if hours_left < min_hours_to_end:
                reasons.append("near_expiry_tail")

        enriched = {
            **m,
            "passes_liquidity_gate": len(reasons) == 0,
            "gate_rejection_reasons": reasons,
        }
        if not reasons:
            passed.append(enriched)
        else:
            rejected.append(enriched)
    return passed, rejected


def parse_polymarket_prices_history_v2(
    payload: dict[str, Any] | bytes | str,
    *,
    token_id: str | None = None,
) -> dict[str, Any]:
    """Parse Polymarket `data-api.polymarket.com/v2/prices-history` JSON response."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    if not isinstance(data, dict):
        raise ValueError("Polymarket prices-history v2 payload must be a JSON object")
    raw_pts = data.get("history") or data.get("data") or []
    if not isinstance(raw_pts, list):
        raise ValueError("Polymarket prices-history v2 payload missing history list")

    points: list[dict[str, Any]] = []
    for item in raw_pts:
        if not isinstance(item, dict):
            continue
        ts = _to_int(item.get("t") if item.get("t") is not None else item.get("timestamp"))
        px = _to_float(item.get("p") if item.get("p") is not None else item.get("price"))
        if ts is None or px is None:
            continue
        if px > 1.0 and px <= 100.0:
            px /= 100.0
        points.append({
            "timestamp": ts,
            "iso_utc": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
            "prob": round(max(0.0, min(1.0, px)), 4),
        })
    points.sort(key=lambda x: x["timestamp"])
    return {
        "source": "polymarket_prices_history_v2",
        "data_tier": L2_PROBABILITY_TIER,
        "is_l1_official": False,
        "token_id": token_id,
        "observations": len(points),
        "latest": points[-1] if points else None,
        "history": points,
    }


def fetch_polymarket_macro_events(
    *,
    tag_slugs: Sequence[str] = ("economy", "geopolitics"),
    limit: int = 15,
    apply_liquidity_gate: bool = True,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch active Polymarket macro events (`economy`/`geopolitics`) with 4-stage liquidity gate."""
    all_raw: list[dict[str, Any]] = []
    receipts: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for slug in tag_slugs:
        slug_clean = str(slug or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{2,40}", slug_clean):
            raise ValueError(f"Invalid Polymarket tag_slug: {slug!r}")
        qs = urlencode({
            "active": "true",
            "closed": "false",
            "tag_slug": slug_clean,
            "order": "volume24hr",
            "ascending": "false",
            "limit": str(limit),
        })
        url = _validate_official_https_url(
            f"https://gamma-api.polymarket.com/events?{qs}",
            ("gamma-api.polymarket.com",),
        )
        try:
            body, rec = http_transport.fetch_json(url, timeout=timeout, pin_public_ip=True)
            receipts[slug_clean] = rec.as_dict()
            all_raw.extend(_parse_polymarket_list(body))
        except Exception as exc:  # noqa: BLE001
            errors[slug_clean] = http_transport.redact_secrets(f"{type(exc).__name__}: {exc}")[:160]

    # Deduplicate by market id
    dedup = {m["id"]: m for m in all_raw if m.get("id")}
    markets = list(dedup.values())
    if apply_liquidity_gate:
        passed, rejected = filter_polymarket_liquidity_gate(markets)
    else:
        passed, rejected = markets, []

    return {
        "source": "polymarket_macro_events",
        "data_tier": L2_PROBABILITY_TIER,
        "is_l1_official": False,
        "advisory_only": True,
        "ok": bool(receipts) and not errors,
        "total_fetched": len(markets),
        "passed_count": len(passed),
        "rejected_count": len(rejected),
        "markets": passed,
        "rejected": rejected,
        "receipts": receipts,
        "errors": errors,
    }


def fetch_polymarket_prices_history_v2(
    token_id: str,
    *,
    interval: str = "1w",
    fidelity: int = 60,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch Polymarket v2 prices-history series via `data-api.polymarket.com/v2/prices-history`."""
    tid = str(token_id or "").strip()
    if not tid or not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", tid):
        raise ValueError(f"Invalid Polymarket tokenId: {token_id!r}")
    qs = urlencode({"tokenId": tid, "interval": interval, "fidelity": str(fidelity)})
    url = _validate_official_https_url(
        f"{POLYMARKET_PRICES_HISTORY_V2_URL}?{qs}",
        ("data-api.polymarket.com",),
    )
    raw, rec = http_transport.fetch_with_receipt(url, timeout=timeout, pin_public_ip=True)
    return parse_polymarket_prices_history_v2(raw, token_id=tid), rec


def _parse_kalshi_list(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, (bytes, bytearray, str)):
        payload = json.loads(_decode_text(payload))

    rows = payload.get("markets") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []

    def _norm_prob(val: Any) -> float | None:
        f = _to_float(val)
        if f is None:
            return None
        if f > 1.0 and f <= 100.0:
            f /= 100.0
        return max(0.0, min(1.0, f)) if 0.0 <= f <= 1.0 else None

    out: list[dict[str, Any]] = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        ticker = str(m.get("ticker") or "").strip()
        title = str(m.get("title") or m.get("subtitle") or ticker).strip()
        bid = _norm_prob(m.get("yes_bid_dollars") if m.get("yes_bid_dollars") is not None else m.get("yes_bid"))
        ask = _norm_prob(m.get("yes_ask_dollars") if m.get("yes_ask_dollars") is not None else m.get("yes_ask"))
        last = _norm_prob(m.get("last_price_dollars") if m.get("last_price_dollars") is not None else m.get("last_price"))

        if bid is not None and ask is not None and ask >= bid:
            yes_prob = 0.5 * (bid + ask)
        elif last is not None:
            yes_prob = last
        elif bid is not None:
            yes_prob = bid
        elif ask is not None:
            yes_prob = ask
        else:
            continue

        # Support Kalshi v2 fixed-point string/float fields (`volume_fp`, `volume_24h_fp`,
        # `open_interest_fp`) with clean fallback to legacy integer fields (`volume`, `open_interest`).
        vol_fp = _to_float(m.get("volume_fp") if m.get("volume_fp") is not None else m.get("volume"))
        vol_24h_fp = _to_float(m.get("volume_24h_fp") if m.get("volume_24h_fp") is not None else m.get("volume_24h"))
        oi_fp = _to_float(m.get("open_interest_fp") if m.get("open_interest_fp") is not None else m.get("open_interest"))

        out.append({
            "venue": "kalshi",
            "id": ticker,
            "series_ticker": str(m.get("series_ticker") or (ticker.split("-", 1)[0] if "-" in ticker else "")),
            "question": title,
            "yes_prob": round(yes_prob, 4),
            "no_prob": round(1.0 - yes_prob, 4),
            "bid_prob": round(bid, 4) if bid is not None else None,
            "ask_prob": round(ask, 4) if ask is not None else None,
            "volume_contracts": _to_int(vol_fp),
            "open_interest": _to_int(oi_fp),
            "volume_fp": round(vol_fp, 4) if vol_fp is not None else None,
            "volume_24h_fp": round(vol_24h_fp, 4) if vol_24h_fp is not None else None,
            "open_interest_fp": round(oi_fp, 4) if oi_fp is not None else None,
        })
    return out


def fetch_kalshi_macro_series(
    *,
    series_tickers: Sequence[str] = KALSHI_MACRO_SERIES_TICKERS,
    status: str = "open",
    limit: int = 50,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch Kalshi v2 markets targeted strictly by macro `series_ticker` (Fed/CPI/GDP/Recession)."""
    markets: list[dict[str, Any]] = []
    receipts: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for st in series_tickers:
        st_clean = str(st or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{3,40}", st_clean):
            raise ValueError(f"Invalid Kalshi series_ticker: {st!r}")
        qs = urlencode({"series_ticker": st_clean, "status": status, "limit": str(limit)})
        url = _validate_official_https_url(
            f"{KALSHI_V2_MARKETS_URL}?{qs}",
            ("api.elections.kalshi.com",),
        )
        try:
            body, rec = http_transport.fetch_json(url, timeout=timeout, pin_public_ip=True)
            receipts[st_clean] = rec.as_dict()
            markets.extend(_parse_kalshi_list(body))
        except Exception as exc:  # noqa: BLE001
            errors[st_clean] = http_transport.redact_secrets(f"{type(exc).__name__}: {exc}")[:160]

    return {
        "source": "kalshi_macro_series_v2",
        "data_tier": L2_PROBABILITY_TIER,
        "is_l1_official": False,
        "advisory_only": True,
        "ok": bool(receipts) and not errors,
        "series_tickers": list(series_tickers),
        "market_count": len(markets),
        "markets": markets,
        "receipts": receipts,
        "errors": errors,
    }


def parse_prediction_market_odds(
    polymarket_json: Any = None,
    kalshi_json: Any = None,
    *,
    apply_liquidity_gate: bool = False,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Parse free no-key Polymarket & Kalshi odds, strictly tagged as L2 probability reference.

    Set `apply_liquidity_gate=True` to enforce Polymarket's 4-stage institutional liquidity gate
    (`vol24h>=25000`, `liq>=50000`, `spread<=0.04`, excluding near-expiry & extreme probabilities).
    """
    poly_raw = _parse_polymarket_list(polymarket_json)
    if apply_liquidity_gate:
        poly, poly_rejected = filter_polymarket_liquidity_gate(poly_raw, now_utc=now_utc)
    else:
        poly, poly_rejected = poly_raw, []
    kalshi = _parse_kalshi_list(kalshi_json)
    return {
        "source": "prediction_market_odds",
        "data_tier": L2_PROBABILITY_TIER,
        "tier": L2_PROBABILITY_TIER,
        "is_l1_official": False,
        "advisory_only": True,
        "liquidity_gate_applied": apply_liquidity_gate,
        "polymarket_count": len(poly),
        "polymarket_rejected_count": len(poly_rejected),
        "kalshi_count": len(kalshi),
        "total_markets": len(poly) + len(kalshi),
        "polymarket": poly,
        "kalshi": kalshi,
    }


# ---------------------------------------------------------------------------
# 10. Non-US Satellite (Japan MOF, ECB SDMX, TWSE) & Energy L1 Pack
# ---------------------------------------------------------------------------

def parse_japan_mof_weekly_csv(csv_text: str | bytes) -> dict[str, Any]:
    """Parse Japan MOF weekly foreign securities investment CSV (inward equity & bond flows, 100M JPY)."""
    text = _decode_text(csv_text)
    rows_out: list[dict[str, Any]] = []
    reader = csv.reader(StringIO(text))
    header: list[str] | None = None
    eq_col: int | None = None
    bond_col: int | None = None

    for row in reader:
        if not row or len(row) < 2:
            continue
        cells = [c.strip() for c in row]
        # Detect header row if present
        joined_low = " ".join(cells).lower()
        if header is None and ("equity" in joined_low or "stock" in joined_low or "bond" in joined_low):
            header = [c.lower() for c in cells]
            eq_col = next(
                (i for i, h in enumerate(header) if ("equity" in h or "stock" in h) and ("net" in h or len(header) <= 4)),
                None,
            )
            bond_col = next(
                (i for i, h in enumerate(header) if "bond" in h and ("net" in h or len(header) <= 4)),
                None,
            )
            continue

        # Parse week-end date (supports "2026/11/22-2026/11/28" or single ISO/slash date)
        d_raw = cells[0]
        if "-" in d_raw and len(d_raw) > 12:
            d_raw = d_raw.split("-")[-1].strip()
        elif "~" in d_raw:
            d_raw = d_raw.split("~")[-1].strip()
        week_end = _parse_iso_date(d_raw)
        if not week_end:
            continue

        if eq_col is not None and eq_col < len(cells):
            eq_net = _to_float(cells[eq_col])
            bond_net = _to_float(cells[bond_col]) if (bond_col is not None and bond_col < len(cells)) else None
        else:
            eq_net = _to_float(cells[1])
            bond_net = _to_float(cells[2]) if len(cells) >= 3 else None

        if eq_net is None and bond_net is None:
            continue
        rows_out.append({
            "week_end": week_end,
            "foreign_equity_net_100m_jpy": round(eq_net, 2) if eq_net is not None else None,
            "foreign_bond_net_100m_jpy": round(bond_net, 2) if bond_net is not None else None,
        })

    rows_out.sort(key=lambda r: r["week_end"])
    eq_vals = [r["foreign_equity_net_100m_jpy"] for r in rows_out[-4:] if r["foreign_equity_net_100m_jpy"] is not None]
    bond_vals = [r["foreign_bond_net_100m_jpy"] for r in rows_out[-4:] if r["foreign_bond_net_100m_jpy"] is not None]
    return {
        "source": "japan_mof_weekly_flow",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 5,
        "weeks": len(rows_out),
        "latest": rows_out[-1] if rows_out else None,
        "rolling_4w_equity_net_100m_jpy": round(sum(eq_vals), 2) if eq_vals else None,
        "rolling_4w_bond_net_100m_jpy": round(sum(bond_vals), 2) if bond_vals else None,
        "history": rows_out,
    }


def parse_ecb_sdmx_series(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse ECB SDMX Data API (`IRS` long-term rates or `BLS` bank lending survey) in SDMX-JSON or SDMX-CSV."""
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        if text.startswith("{"):
            payload = json.loads(text)
        else:
            payload = text
    elif isinstance(payload, str) and payload.strip().startswith("{"):
        payload = json.loads(payload)

    series_map: dict[str, list[tuple[str, float]]] = {}
    if isinstance(payload, dict):
        datasets = _as_list(payload.get("dataSets"))
        structure = _as_dict(payload.get("structure"))
        dimensions = _as_dict(structure.get("dimensions"))
        obs_dims = _as_list(dimensions.get("observation"))
        time_values: list[str] = []
        if obs_dims and isinstance(obs_dims[0], dict):
            time_values = [
                str(v.get("id") or "")
                for v in _as_list(obs_dims[0].get("values"))
                if isinstance(v, dict)
            ]
        if datasets and isinstance(datasets[0], dict):
            raw_series = _as_dict(datasets[0].get("series"))
            for s_key, s_body in raw_series.items():
                obs = _as_dict(_as_dict(s_body).get("observations"))
                pts: list[tuple[str, float]] = []
                for idx_s, arr in obs.items():
                    idx = _to_int(idx_s)
                    if idx is None or not (0 <= idx < len(time_values)):
                        continue
                    val = _to_float(arr[0]) if isinstance(arr, list) and arr else _to_float(arr)
                    if val is not None:
                        pts.append((time_values[idx], val))
                pts.sort(key=lambda x: x[0])
                if pts:
                    series_map[str(s_key)] = pts
    elif isinstance(payload, str):
        reader = csv.DictReader(StringIO(payload))
        if reader.fieldnames:
            fields = {f.strip().upper(): f for f in reader.fieldnames if f}
            col_time = fields.get("TIME_PERIOD")
            col_val = fields.get("OBS_VALUE")
            col_key = fields.get("KEY") or fields.get("SERIES_KEY")
            if col_time and col_val:
                for row in reader:
                    period = str(row.get(col_time) or "").strip()
                    val = _to_float(row.get(col_val))
                    key = str(row.get(col_key) or "default").strip() if col_key else "default"
                    if period and val is not None:
                        series_map.setdefault(key, []).append((period, val))
                for pts in series_map.values():
                    pts.sort(key=lambda x: x[0])

    latest_by_series = {k: v[-1] for k, v in series_map.items() if v}
    return {
        "source": "ecb_sdmx",
        "tier": L1_OFFICIAL_TIER,
        "series_count": len(series_map),
        "latest_by_series": latest_by_series,
        "series": series_map,
    }


def parse_bis_sdmx_v2_series(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse BIS SDMX v2 Open Data payloads in SDMX-JSON 2.0 (`structures` plural) or SDMX-CSV."""
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        payload = json.loads(text) if text.startswith("{") else text
    elif isinstance(payload, str):
        text = payload.strip()
        payload = json.loads(text) if text.startswith("{") else text
    elif not isinstance(payload, dict):
        raise ValueError("BIS SDMX v2 payload must be a JSON object, SDMX-CSV string, or bytes")

    series_map: dict[str, list[tuple[str, float]]] = {}
    if isinstance(payload, dict):
        root = _as_dict(payload.get("data")) if isinstance(payload.get("data"), dict) else payload
        datasets = _as_list(root.get("dataSets"))
        structures_raw = root.get("structures")
        if isinstance(structures_raw, list):
            structures = [s for s in structures_raw if isinstance(s, dict)]
        elif isinstance(root.get("structure"), dict):
            structures = [root["structure"]]
        else:
            structures = []

        for ds in datasets:
            if not isinstance(ds, dict):
                continue
            struct_idx = _to_int(ds.get("structure"))
            if struct_idx is None or not (0 <= struct_idx < len(structures)):
                struct_idx = 0
            struct = structures[struct_idx] if structures else {}
            dims = _as_dict(struct.get("dimensions"))
            obs_dims = _as_list(dims.get("observation"))
            time_values: list[str] = []
            for od in obs_dims:
                if not isinstance(od, dict):
                    continue
                if str(od.get("id") or "").upper() == "TIME_PERIOD" or not time_values:
                    time_values = [
                        str(v.get("id") or "")
                        for v in _as_list(od.get("values"))
                        if isinstance(v, dict)
                    ]
                    if str(od.get("id") or "").upper() == "TIME_PERIOD":
                        break

            raw_series = _as_dict(ds.get("series"))
            if raw_series:
                for s_key, s_body in raw_series.items():
                    obs = _as_dict(_as_dict(s_body).get("observations"))
                    pts: list[tuple[str, float]] = []
                    for idx_s, arr in obs.items():
                        idx = _to_int(idx_s)
                        if idx is None or not (0 <= idx < len(time_values)):
                            continue
                        val = _to_float(arr[0]) if isinstance(arr, list) and arr else _to_float(arr)
                        if val is not None:
                            pts.append((time_values[idx], val))
                    pts.sort(key=lambda x: x[0])
                    if pts:
                        series_map[str(s_key)] = pts
            else:
                flat_obs = _as_dict(ds.get("observations"))
                for obs_key, arr in flat_obs.items():
                    parts = str(obs_key).split(":")
                    t_idx = _to_int(parts[-1]) if parts else None
                    if t_idx is None or not (0 <= t_idx < len(time_values)):
                        continue
                    val = _to_float(arr[0]) if isinstance(arr, list) and arr else _to_float(arr)
                    if val is None:
                        continue
                    s_key = ":".join(parts[:-1]) if len(parts) > 1 else "default"
                    series_map.setdefault(s_key, []).append((time_values[t_idx], val))
                for pts in series_map.values():
                    pts.sort(key=lambda x: x[0])
    elif isinstance(payload, str):
        reader = csv.DictReader(StringIO(payload))
        if reader.fieldnames:
            fields = {f.strip().upper(): f for f in reader.fieldnames if f}
            col_time = fields.get("TIME_PERIOD")
            col_val = fields.get("OBS_VALUE")
            col_key = fields.get("KEY") or fields.get("SERIES_KEY")
            fallback_dim_cols = [
                fields[k]
                for k in ("DATAFLOW", "FREQ", "REF_AREA", "BORROWERS_CTY", "EER_TYPE", "EER_BASKET")
                if k in fields
            ]
            if col_time and col_val:
                for row in reader:
                    period = str(row.get(col_time) or "").strip()
                    val = _to_float(row.get(col_val))
                    if not period or val is None:
                        continue
                    if col_key and str(row.get(col_key) or "").strip():
                        key = str(row.get(col_key) or "").strip()
                    elif fallback_dim_cols:
                        dim_vals = [str(row.get(c) or "").strip() for c in fallback_dim_cols]
                        key = ".".join(v for v in dim_vals if v) or "default"
                    else:
                        key = "default"
                    series_map.setdefault(key, []).append((period, val))
                for pts in series_map.values():
                    pts.sort(key=lambda x: x[0])

    latest_by_series = {k: v[-1] for k, v in series_map.items() if v}
    return {
        "source": "bis_sdmx_v2",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "series_count": len(series_map),
        "latest_by_series": latest_by_series,
        "series": series_map,
    }


def fetch_bis_sdmx_v2(
    dataflow: str = "WS_CREDIT_GAP",
    key: str = "Q.US+CN+JP+XM.P.A.C",
    *,
    version: str = "1.0",
    fmt: str = "sdmx-json",
    start_period: str | None = None,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse BIS SDMX v2 series (Credit-to-GDP gap, EER, Policy Rates) via `http_transport`."""
    df_clean = str(dataflow or "").strip().upper()
    ver_clean = str(version or "").strip()
    key_clean = str(key or "").strip()
    fmt_clean = str(fmt or "").strip().lower()
    if not re.fullmatch(r"[A-Z0-9_]+", df_clean):
        raise ValueError(f"Invalid BIS SDMX dataflow identifier: {dataflow!r}")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", ver_clean):
        raise ValueError(f"Invalid BIS SDMX version: {version!r}")
    if (
        not key_clean
        or not re.fullmatch(r"[A-Za-z0-9_.+-]+", key_clean)
        or ".." in key_clean
        or key_clean.startswith(".")
        or key_clean.endswith(".")
    ):
        raise ValueError(f"Invalid BIS SDMX series key: {key!r}")
    if fmt_clean not in {"sdmx-json", "csv"}:
        raise ValueError(f"Unsupported BIS SDMX format {fmt!r}; expected 'sdmx-json' or 'csv'")

    base_url = BIS_SDMX_V2_URL_TEMPLATE.format(dataflow=df_clean, version=ver_clean, key=key_clean)
    params: dict[str, str] = {"format": fmt_clean}
    if start_period:
        params["startPeriod"] = str(start_period).strip()
    url = _validate_official_https_url(f"{base_url}?{urlencode(params)}", ("stats.bis.org",))
    accept = (
        "application/vnd.sdmx.data+json;version=2.0.0"
        if fmt_clean == "sdmx-json"
        else "application/vnd.sdmx.data+csv;version=2.0.0"
    )
    raw, receipt = http_transport.fetch_with_receipt(
        url, headers={"Accept": accept}, timeout=timeout, pin_public_ip=True,
    )
    parsed = parse_bis_sdmx_v2_series(raw)
    if parsed["series_count"] == 0:
        raise ValueError(f"BIS SDMX v2 returned zero parseable series for {df_clean}/{key_clean}")
    parsed["dataflow"] = df_clean
    parsed["key"] = key_clean
    return parsed, receipt


def fetch_bis_sdmx_v2_resilient(
    dataflow: str = "WS_CREDIT_GAP",
    key: str = "Q.US+CN+JP+XM.P.A.C",
    *,
    version: str = "1.0",
    fmt: str = "sdmx-json",
    start_period: str | None = None,
    cached_fallback: dict[str, Any] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Graceful wrapper over `fetch_bis_sdmx_v2` handling intermittent BIS HTTP 503 outages.

    Preserves `cached_fallback` with explicit `status="stale_cache_degraded"` when `stats.bis.org`
    returns HTTP 503/502/504/429 or times out, rather than aborting a multi-source batch.
    """
    try:
        parsed, receipt = fetch_bis_sdmx_v2(
            dataflow=dataflow,
            key=key,
            version=version,
            fmt=fmt,
            start_period=start_period,
            timeout=timeout,
        )
        return {
            **parsed,
            "status": "live_ok",
            "stale": False,
            "receipt": receipt.as_dict(),
            "degradation_note": None,
        }
    except Exception as exc:  # noqa: BLE001
        err_msg = http_transport.redact_secrets(f"{type(exc).__name__}: {exc}")[:180]
        if cached_fallback is not None:
            return {
                **dict(cached_fallback),
                "source": "bis_sdmx_v2",
                "tier": L1_OFFICIAL_TIER,
                "status": "stale_cache_degraded",
                "stale": True,
                "degradation_note": f"{BIS_SDMX_DEGRADATION_NOTE} Upstream error: {err_msg}",
            }
        return {
            "source": "bis_sdmx_v2",
            "tier": L1_OFFICIAL_TIER,
            "status": "degraded_unavailable",
            "stale": True,
            "series_count": 0,
            "latest_by_series": {},
            "series": {},
            "degradation_note": f"{BIS_SDMX_DEGRADATION_NOTE} Upstream error: {err_msg}",
        }


class _BojTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._cur_row = []
        elif t in ("td", "th") and self._cur_row is not None:
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._cur_cell is not None and self._cur_row is not None:
            cell = " ".join(unescape("".join(self._cur_cell)).split())
            self._cur_row.append(cell)
            self._cur_cell = None
        elif t == "tr" and self._cur_row is not None:
            if any(c for c in self._cur_row):
                self.rows.append(self._cur_row)
            self._cur_row = None

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)


def _parse_boj_period(raw: str) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    iso_day = _parse_iso_date(s)
    if iso_day:
        return iso_day
    m_ym = re.fullmatch(r"(\d{4})[/.-](\d{1,2})", s)
    if m_ym:
        yr, mo = int(m_ym.group(1)), int(m_ym.group(2))
        if 1900 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    if len(s) == 6 and s.isdigit():
        yr, mo = int(s[:4]), int(s[4:6])
        if 1900 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    m_my = _MY_MON_RE.fullmatch(s)
    if m_my:
        mo = _EN_MONTH_MAP.get(m_my.group(1).lower())
        yr = int(m_my.group(2))
        if mo is not None and 1900 <= yr <= 2100:
            return f"{yr:04d}-{mo:02d}"
    return None


def parse_boj_stat_series(payload: bytes | str) -> dict[str, Any]:
    """Parse Bank of Japan statistical time-series CSV or HTML tables (policy rate, JGB yields)."""
    text = _decode_text(payload)
    stripped = text.lstrip()
    is_html = bool(re.search(r"<(?:html|table|tr|td|th)\b", stripped[:4000], re.IGNORECASE))

    if is_html:
        parser = _BojTableParser()
        parser.feed(text)
        raw_rows = parser.rows
        fmt = "html"
    else:
        raw_rows = [
            [c.strip() for c in row]
            for row in csv.reader(StringIO(text))
            if any(c.strip() for c in row)
        ]
        fmt = "csv"

    header: list[str] | None = None
    series_map: dict[str, list[tuple[str, float]]] = {}
    for row in raw_rows:
        if len(row) < 2:
            continue
        period = _parse_boj_period(row[0])
        if period is None:
            # Candidate column header row (remember most recent non-date row with >=2 columns)
            if any(cell for cell in row[1:]):
                header = row
            continue
        for idx in range(1, len(row)):
            val = _to_float(row[idx])
            if val is None:
                continue
            col_name = (
                header[idx].strip()
                if (header is not None and idx < len(header) and header[idx].strip())
                else f"series_{idx}"
            )
            series_map.setdefault(col_name, []).append((period, val))

    for pts in series_map.values():
        pts.sort(key=lambda x: x[0])

    latest_by_series = {k: v[-1] for k, v in series_map.items() if v}
    return {
        "source": "boj_stat_series",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "format": fmt,
        "series_count": len(series_map),
        "latest_by_series": latest_by_series,
        "series": series_map,
    }


def fetch_boj_stat_series(
    series: str = "policy_rate",
    *,
    url: str | None = None,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse Bank of Japan statistical series via `gir_core.http_transport`."""
    if url is not None:
        target_url = _validate_official_https_url(url, ("boj.or.jp",))
    else:
        if series not in BOJ_STAT_URLS:
            raise ValueError(f"Unknown BOJ series {series!r}; expected one of {sorted(BOJ_STAT_URLS)}")
        target_url = _validate_official_https_url(BOJ_STAT_URLS[series], ("boj.or.jp",))
    raw, receipt = http_transport.fetch_with_receipt(target_url, timeout=timeout, pin_public_ip=True)
    parsed = parse_boj_stat_series(raw)
    if parsed["series_count"] == 0:
        raise ValueError(f"BOJ stat payload yielded zero parseable series from {target_url}")
    parsed["series_id"] = series
    return parsed, receipt


# ---------------------------------------------------------------------------
# 10B. IMF DataMapper v1, SAFE Official Gold Reserves, PBOC TSF/M2 & AMFI India NAV
# ---------------------------------------------------------------------------

def parse_imf_datamapper_json(
    payload: dict[str, Any] | bytes | str,
    *,
    indicator: str | None = None,
) -> dict[str, Any]:
    """Parse IMF DataMapper v1 JSON (`external/datamapper/api/v1/<indicator>/<iso3>`)."""
    if isinstance(payload, (bytes, bytearray)):
        parsed = json.loads(_decode_text(payload))
    elif isinstance(payload, str):
        parsed = json.loads(payload)
    else:
        parsed = payload

    if not isinstance(parsed, dict) or not isinstance(parsed.get("values"), dict):
        raise ValueError("IMF DataMapper v1 payload must be a JSON object with a 'values' dict")

    raw_values = parsed["values"]
    target_ind = str(indicator).strip() if indicator else None
    extracted: dict[str, dict[str, list[tuple[str, float]]]] = {}
    latest_by_country: dict[str, dict[str, tuple[str, float]]] = {}
    series_count = 0

    for ind_key, country_map in raw_values.items():
        ind_str = str(ind_key or "").strip()
        if not ind_str or (target_ind and ind_str != target_ind):
            continue
        if not isinstance(country_map, dict):
            raise ValueError(f"IMF DataMapper indicator {ind_str!r} must map to a country dict")
        ind_out: dict[str, list[tuple[str, float]]] = {}
        ind_latest: dict[str, tuple[str, float]] = {}
        for iso3, year_map in country_map.items():
            iso_clean = str(iso3 or "").strip().upper()
            if not iso_clean or not isinstance(year_map, dict):
                continue
            pts: list[tuple[str, float]] = []
            for yr, raw_v in year_map.items():
                yr_str = str(yr or "").strip()
                val = _to_float(raw_v)
                if re.fullmatch(r"\d{4}", yr_str) and val is not None:
                    pts.append((yr_str, round(val, 6)))
            pts.sort(key=lambda x: x[0])
            if pts:
                ind_out[iso_clean] = pts
                ind_latest[iso_clean] = pts[-1]
                series_count += 1
        if ind_out:
            extracted[ind_str] = ind_out
            latest_by_country[ind_str] = ind_latest

    if series_count == 0:
        raise ValueError("IMF DataMapper v1 payload contained zero valid country time series")

    single_latest = next(iter(latest_by_country.values())) if len(latest_by_country) == 1 else {}
    return {
        "source": "imf_datamapper",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "pit_release_clock": "Semi-annual WEO/FM updates & ad-hoc revisions (UTC)",
        "indicators": sorted(extracted.keys()),
        "series_count": series_count,
        "latest_by_country": latest_by_country,
        "latest_by_iso3": single_latest,
        "values": extracted,
    }


def fetch_imf_datamapper(
    indicator: str,
    iso3: str | Sequence[str] = ("USA", "CHN", "JPN", "DEU", "IND"),
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse IMF DataMapper v1 JSON via `gir_core.http_transport`."""
    ind_clean = str(indicator or "").strip()
    if (
        not re.fullmatch(r"[A-Za-z0-9_.-]+", ind_clean)
        or ".." in ind_clean
        or ind_clean.startswith(".")
        or ind_clean.endswith(".")
    ):
        raise ValueError(f"Invalid IMF DataMapper indicator: {indicator!r}")
    if isinstance(iso3, str):
        iso_parts = [p.strip().upper() for p in iso3.split("/") if p.strip()]
    else:
        iso_parts = [str(p or "").strip().upper() for p in iso3 if str(p or "").strip()]
    if not iso_parts or any(not re.fullmatch(r"[A-Z0-9]{2,6}", p) for p in iso_parts):
        raise ValueError(f"Invalid IMF DataMapper ISO3 country list: {iso3!r}")
    url = _validate_official_https_url(
        IMF_DATAMAPPER_URL_TEMPLATE.format(indicator=ind_clean, iso3="/".join(iso_parts)),
        ("imf.org",),
    )
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout, pin_public_ip=True)
    return parse_imf_datamapper_json(raw, indicator=ind_clean), receipt


def _parse_cn_year_month(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    m_cn = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", s)
    if m_cn:
        yr, mo = int(m_cn.group(1)), int(m_cn.group(2))
        if 1990 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    m_sep = re.fullmatch(r"(\d{4})[/.-](\d{1,2})(?:[/.-]\d{1,2})?", s)
    if m_sep:
        yr, mo = int(m_sep.group(1)), int(m_sep.group(2))
        if 1990 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    if len(s) == 6 and s.isdigit():
        yr, mo = int(s[:4]), int(s[4:6])
        if 1990 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    return _parse_boj_period(s)


def parse_safe_gold_reserves(
    payload: dict[str, Any] | list[dict[str, Any]] | bytes | str,
) -> dict[str, Any]:
    """Parse SAFE/PBOC monthly official gold reserves (10k fine troy oz + MoM delta in tonnes)."""
    by_period: dict[str, dict[str, Any]] = {}

    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        if text.startswith(("{", "[")):
            payload = json.loads(text)
        else:
            payload = text
    elif isinstance(payload, str) and payload.strip().startswith(("{", "[")):
        payload = json.loads(payload)

    def _add_obs(period: str | None, oz_10k: float | None, usd_100m: float | None = None) -> None:
        if not period or oz_10k is None or oz_10k <= 0.0:
            return
        by_period[period] = {
            "period": period,
            "gold_10k_troy_oz": round(oz_10k, 2),
            "gold_tonnes": round(oz_10k * TEN_K_TROY_OZ_TO_TONNES, 3),
            "gold_usd_100m": round(usd_100m, 2) if usd_100m is not None else None,
        }

    if isinstance(payload, (dict, list)):
        rows = (
            payload.get("data") or payload.get("records") or payload.get("rows")
            if isinstance(payload, dict)
            else payload
        )
        if not isinstance(rows, list):
            raise ValueError("SAFE gold reserves JSON payload missing list of records")
        for r in rows:
            if not isinstance(r, dict):
                continue
            period = _parse_cn_year_month(
                r.get("period") or r.get("month") or r.get("date") or r.get("月份") or r.get("日期")
            )
            oz_10k = _to_float(
                r.get("gold_10k_troy_oz")
                if r.get("gold_10k_troy_oz") is not None
                else r.get("gold_10k_oz")
                if r.get("gold_10k_oz") is not None
                else r.get("黄金储备")
                if r.get("黄金储备") is not None
                else r.get("黄金(万盎司)")
                if r.get("黄金(万盎司)") is not None
                else r.get("value")
            )
            usd_100m = _to_float(r.get("gold_usd_100m") or r.get("usd_100m") or r.get("亿美元"))
            _add_obs(period, oz_10k, usd_100m)
    elif isinstance(payload, str):
        text = payload.strip()
        is_html = bool(re.search(r"<(?:html|table|tr|td|th)\b", text[:4000], re.IGNORECASE))
        if is_html:
            parser = _BojTableParser()
            parser.feed(text)
            rows_tbl = parser.rows
            # Horizontal layout: header row with months, row labeled 黄金 / Gold
            month_cols: dict[int, str] = {}
            for row in rows_tbl:
                detected = {
                    idx: p
                    for idx, cell in enumerate(row)
                    if (p := _parse_cn_year_month(cell)) is not None
                }
                if len(detected) >= 2:
                    month_cols = detected
                    continue
                if month_cols and row and ("黄金" in row[0] or "gold" in row[0].lower()):
                    label_low = row[0].lower()
                    # Skip USD / SDR valuation rows BEFORE checking the horizontal numeric fallback
                    if any(tok in label_low for tok in ("美元", "usd", "sdr", "特别提款权", "特別提款權")):
                        continue
                    has_oz_unit = (
                        "万盎司" in row[0]
                        or "萬盎司" in row[0]
                        or "oz" in label_low
                        or "ounce" in label_low
                    )
                    numeric_vals = [
                        v for i in month_cols if i < len(row) and (v := _to_float(row[i])) is not None
                    ]
                    if has_oz_unit or (numeric_vals and all(v > 1000 for v in numeric_vals)):
                        for idx, p in month_cols.items():
                            if idx < len(row):
                                _add_obs(p, _to_float(row[idx]))
            # Vertical layout: [period, gold_10k_oz, (optional usd_100m)]
            if not by_period:
                oz_col = 1
                usd_col: int | None = None
                for row in rows_tbl:
                    if len(row) < 2:
                        continue
                    p = _parse_cn_year_month(row[0])
                    if p is None:
                        for i, cell in enumerate(row[1:], 1):
                            low = cell.lower()
                            if any(tok in low for tok in ("美元", "usd", "sdr", "特别提款权", "特別提款權")):
                                if "亿美元" in cell or "usd" in low or "美元" in cell:
                                    usd_col = i
                                continue
                            if "黄金" in cell or "万盎司" in cell or "oz" in low or "gold" in low:
                                oz_col = i
                        continue
                    if oz_col < len(row):
                        usd_v = _to_float(row[usd_col]) if (usd_col is not None and usd_col < len(row)) else None
                        _add_obs(p, _to_float(row[oz_col]), usd_v)
        else:
            reader = csv.DictReader(StringIO(text))
            if reader.fieldnames:
                fields = {f.strip().lower(): f for f in reader.fieldnames if f}
                p_col = next((v for k, v in fields.items() if any(t in k for t in ("period", "date", "month", "月份", "日期"))), None)
                oz_col = next(
                    (
                        v for k, v in fields.items()
                        if any(t in k for t in ("黄金", "gold", "oz", "万盎司"))
                        and not any(bad in k for bad in ("美元", "usd", "sdr", "特别提款权", "特別提款權"))
                    ),
                    None,
                )
                usd_col = next((v for k, v in fields.items() if any(t in k for t in ("usd", "亿美元", "美元"))), None)
                if p_col and oz_col:
                    for row in reader:
                        _add_obs(
                            _parse_cn_year_month(row.get(p_col)),
                            _to_float(row.get(oz_col)),
                            _to_float(row.get(usd_col)) if usd_col else None,
                        )
    else:
        raise ValueError("SAFE gold reserves payload must be JSON, CSV, HTML, or bytes")

    if not by_period:
        raise ValueError("SAFE gold reserves payload yielded zero valid monthly observations")

    history: list[dict[str, Any]] = []
    prev_oz: float | None = None
    for period in sorted(by_period.keys()):
        rec = dict(by_period[period])
        if prev_oz is not None:
            delta_oz = round(rec["gold_10k_troy_oz"] - prev_oz, 2)
            rec["mom_delta_10k_troy_oz"] = delta_oz
            rec["mom_delta_tonnes"] = round(delta_oz * TEN_K_TROY_OZ_TO_TONNES, 3)
        else:
            rec["mom_delta_10k_troy_oz"] = None
            rec["mom_delta_tonnes"] = None
        prev_oz = rec["gold_10k_troy_oz"]
        history.append(rec)

    streak = 0
    for rec in reversed(history):
        d = rec["mom_delta_10k_troy_oz"]
        if d is not None and d > 0.0:
            streak += 1
        else:
            break

    latest = history[-1]
    return {
        "source": "safe_gold_reserves",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 7,
        "pit_release_clock": "7th of each month 16:00 CST (Asia/Shanghai)",
        "observations": len(history),
        "latest_period": latest["period"],
        "latest_gold_10k_troy_oz": latest["gold_10k_troy_oz"],
        "latest_gold_tonnes": latest["gold_tonnes"],
        "mom_delta_10k_troy_oz": latest["mom_delta_10k_troy_oz"],
        "mom_delta_tonnes": latest["mom_delta_tonnes"],
        "buying_streak_months": streak,
        "history": history,
    }


def fetch_safe_gold_reserves(
    *,
    url: str = SAFE_GOLD_RESERVES_URL,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse China SAFE/PBOC official monthly gold reserves via `http_transport`."""
    target_url = _validate_official_https_url(url, ("safe.gov.cn", "pbc.gov.cn"))
    raw, receipt = http_transport.fetch_with_receipt(target_url, timeout=timeout, pin_public_ip=True)
    return parse_safe_gold_reserves(raw), receipt


_PBOC_PERIOD_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月末?")
_PBOC_TSF_YOY_RE = re.compile(r"社会融资规模存量[^。；;]{0,60}?同比(?:增长|下降)\s*([+-]?\d+(?:\.\d+)?)\s*%")
_PBOC_TSF_NEW_TRIL_RE = re.compile(
    r"(?:新增社会融资规模|社会融资规模增量)(?:(?!累计)[^。；;]){0,40}?(?<!累计)为\s*([+-]?\d+(?:\.\d+)?)\s*万亿元"
)
_PBOC_TSF_NEW_100M_RE = re.compile(
    r"(?:新增社会融资规模|新增社融|社会融资规模增量)(?:(?!累计)[^。；;]){0,40}?(?<!累计)为?\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*亿元"
)
_PBOC_YTD_CLAUSE_RE = re.compile(r"(?:累计|前\s*\d+\s*个?月)")
_PBOC_M2_YOY_RE = re.compile(r"广义货币\s*[（(]?\s*M2\s*[)）]?[^。；;]{0,60}?同比(?:增长|下降)\s*([+-]?\d+(?:\.\d+)?)\s*%")
_PBOC_M1_YOY_RE = re.compile(r"狭义货币\s*[（(]?\s*M1\s*[)）]?[^。；;]{0,60}?同比(?:增长|下降)\s*([+-]?\d+(?:\.\d+)?)\s*%")


def _extract_signed_pct(match: re.Match[str] | None) -> float | None:
    if not match:
        return None
    val = _to_float(match.group(1))
    if val is None:
        return None
    if "下降" in match.group(0) and val > 0:
        val = -val
    return round(val, 2)


def parse_pboc_tsf_m2(
    payload: dict[str, Any] | list[dict[str, Any]] | bytes | str,
) -> dict[str, Any]:
    """Parse PBOC monthly Total Social Financing (社融存量同比/新增社融) & M2/M1 YoY scissor (M1 - M2)."""
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        payload = json.loads(text) if text.startswith(("{", "[")) else text
    elif isinstance(payload, str) and payload.strip().startswith(("{", "[")):
        payload = json.loads(payload)

    by_period: dict[str, dict[str, Any]] = {}

    def _add_rec(
        period: str | None,
        tsf_yoy: float | None,
        tsf_new: float | None,
        m2_yoy: float | None,
        m1_yoy: float | None,
    ) -> None:
        if not period:
            return
        if all(v is None for v in (tsf_yoy, tsf_new, m2_yoy, m1_yoy)):
            return
        scissor = round(m1_yoy - m2_yoy, 2) if (m1_yoy is not None and m2_yoy is not None) else None
        by_period[period] = {
            "period": period,
            "tsf_stock_yoy_pct": round(tsf_yoy, 2) if tsf_yoy is not None else None,
            "tsf_new_100m_cny": round(tsf_new, 2) if tsf_new is not None else None,
            "m2_yoy_pct": round(m2_yoy, 2) if m2_yoy is not None else None,
            "m1_yoy_pct": round(m1_yoy, 2) if m1_yoy is not None else None,
            "m1_minus_m2_scissor_pp": scissor,
        }

    if isinstance(payload, (dict, list)):
        rows = (
            payload.get("data") or payload.get("records") or payload.get("rows")
            if isinstance(payload, dict)
            else payload
        )
        if not isinstance(rows, list):
            raise ValueError("PBOC TSF/M2 JSON payload missing list of records")
        for r in rows:
            if not isinstance(r, dict):
                continue
            period = _parse_cn_year_month(
                r.get("period") or r.get("month") or r.get("date") or r.get("月份")
            )
            tsf_yoy = _to_float(
                r.get("tsf_stock_yoy_pct")
                if r.get("tsf_stock_yoy_pct") is not None
                else r.get("社融存量同比")
            )
            tsf_new = _to_float(
                r.get("tsf_new_100m_cny")
                if r.get("tsf_new_100m_cny") is not None
                else r.get("新增社融")
            )
            m2_yoy = _to_float(
                r.get("m2_yoy_pct") if r.get("m2_yoy_pct") is not None else r.get("M2同比")
            )
            m1_yoy = _to_float(
                r.get("m1_yoy_pct") if r.get("m1_yoy_pct") is not None else r.get("M1同比")
            )
            _add_rec(period, tsf_yoy, tsf_new, m2_yoy, m1_yoy)
    elif isinstance(payload, str):
        text = payload.strip()
        plain = unescape(re.sub(r"<[^>]+>", " ", text))
        # First try structured CSV if commas & header present
        first_line = text.splitlines()[0] if text else ""
        if "," in first_line and not re.search(r"<(?:html|table|p|div)\b", text[:1000], re.IGNORECASE):
            reader = csv.DictReader(StringIO(text))
            if reader.fieldnames:
                fields = {f.strip().lower(): f for f in reader.fieldnames if f}
                def _is_yoy_col(col_low: str) -> bool:
                    return any(t in col_low for t in ("yoy", "同比", "%", "pct", "增速", "增长"))

                p_col = next((v for k, v in fields.items() if any(t in k for t in ("period", "date", "month", "月份"))), None)
                tsf_y_col = next(
                    (
                        v for k, v in fields.items()
                        if any(t in k for t in ("tsf_stock_yoy", "社融存量同比"))
                        or (("tsf" in k or "社融" in k) and _is_yoy_col(k))
                    ),
                    None,
                )
                tsf_n_col = next((v for k, v in fields.items() if any(t in k for t in ("tsf_new", "新增社融"))), None)
                m2_col = next((v for k, v in fields.items() if "m2" in k and _is_yoy_col(k)), None)
                m1_col = next((v for k, v in fields.items() if "m1" in k and _is_yoy_col(k)), None)
                if p_col:
                    for row in reader:
                        _add_rec(
                            _parse_cn_year_month(row.get(p_col)),
                            _to_float(row.get(tsf_y_col)) if tsf_y_col else None,
                            _to_float(row.get(tsf_n_col)) if tsf_n_col else None,
                            _to_float(row.get(m2_col)) if m2_col else None,
                            _to_float(row.get(m1_col)) if m1_col else None,
                        )
        # Fallback: PBOC press release narrative text / HTML
        if not by_period:
            m_p = _PBOC_PERIOD_RE.search(plain)
            period = f"{int(m_p.group(1)):04d}-{int(m_p.group(2)):02d}" if m_p else None
            tsf_yoy = _extract_signed_pct(_PBOC_TSF_YOY_RE.search(plain))
            m2_yoy = _extract_signed_pct(_PBOC_M2_YOY_RE.search(plain))
            m1_yoy = _extract_signed_pct(_PBOC_M1_YOY_RE.search(plain))
            tsf_new: float | None = None
            for clause in re.split(r"[。；;]+", plain):
                if not clause.strip() or _PBOC_YTD_CLAUSE_RE.search(clause):
                    continue
                m_tril = _PBOC_TSF_NEW_TRIL_RE.search(clause)
                if m_tril:
                    v_tril = _to_float(m_tril.group(1))
                    if v_tril is not None:
                        tsf_new = round(v_tril * 10_000.0, 2)
                        break
                m_100m = _PBOC_TSF_NEW_100M_RE.search(clause)
                if m_100m:
                    tsf_new = _to_float(m_100m.group(1))
                    if tsf_new is not None:
                        break
            _add_rec(period, tsf_yoy, tsf_new, m2_yoy, m1_yoy)
    else:
        raise ValueError("PBOC TSF/M2 payload must be JSON, CSV, HTML/text, or bytes")

    if not by_period:
        raise ValueError("PBOC TSF/M2 payload yielded zero valid financial statistics observations")

    history = [by_period[p] for p in sorted(by_period.keys())]
    latest = history[-1]
    scissor = latest["m1_minus_m2_scissor_pp"]
    if scissor is None:
        scissor_regime = "unknown"
    elif scissor >= 0.0:
        scissor_regime = "positive_active_money"
    elif scissor >= -4.0:
        scissor_regime = "mild_negative_scissor"
    else:
        scissor_regime = "deep_negative_deposit_regularization"

    return {
        "source": "pboc_tsf_m2",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 15,
        "pit_release_clock": "Monthly 10th-15th 16:00-17:00 CST (Asia/Shanghai) official PBOC release",
        "observations": len(history),
        "latest_period": latest["period"],
        "tsf_stock_yoy_pct": latest["tsf_stock_yoy_pct"],
        "tsf_new_100m_cny": latest["tsf_new_100m_cny"],
        "m2_yoy_pct": latest["m2_yoy_pct"],
        "m1_yoy_pct": latest["m1_yoy_pct"],
        "m1_minus_m2_scissor_pp": scissor,
        "scissor_regime": scissor_regime,
        "history": history,
    }


def fetch_pboc_tsf_m2(
    *,
    url: str = PBOC_TSF_M2_URL,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse PBOC monthly TSF & M2/M1 statistics via `gir_core.http_transport`."""
    target_url = _validate_official_https_url(url, ("pbc.gov.cn",))
    raw, receipt = http_transport.fetch_with_receipt(target_url, timeout=timeout, pin_public_ip=True)
    return parse_pboc_tsf_m2(raw), receipt


def parse_amfi_india_nav_txt(
    raw_text: str | bytes,
    *,
    scheme_codes: Sequence[str] | None = None,
    isins: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Parse AMFI India official `NAVAll.txt` semicolon-delimited daily NAV file."""
    if not isinstance(raw_text, (str, bytes, bytearray)):
        raise ValueError("AMFI NAVAll.txt payload must be str or bytes")
    text = _decode_text(raw_text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("AMFI NAVAll.txt payload is empty")

    header_idx = next(
        (
            i
            for i, ln in enumerate(lines[:20])
            if "scheme code" in ln.lower() and "net asset value" in ln.lower() and ";" in ln
        ),
        None,
    )
    if header_idx is None:
        raise ValueError("AMFI NAVAll.txt payload missing canonical semicolon-delimited header")

    code_filter = {str(c).strip() for c in scheme_codes} if scheme_codes else None
    isin_filter = {str(x).strip().upper() for x in isins} if isins else None

    current_category = ""
    current_amc = ""
    by_scheme_code: dict[str, dict[str, Any]] = {}
    by_isin: dict[str, dict[str, Any]] = {}
    dates_seen: set[str] = set()

    for ln in lines[header_idx + 1 :]:
        if ";" not in ln:
            if "(" in ln and ")" in ln and ("scheme" in ln.lower() or "open ended" in ln.lower() or "close ended" in ln.lower()):
                current_category = ln
            else:
                current_amc = ln
            continue
        parts = [p.strip() for p in ln.split(";")]
        if len(parts) < 6:
            continue
        code, isin_div_growth, isin_reinv, scheme_name, nav_str, date_str = parts[:6]
        if not code.isdigit():
            continue
        nav_val = _to_float(nav_str)
        nav_date = _parse_iso_date(date_str)
        if nav_val is None or nav_val <= 0.0 or not nav_date:
            continue
        isin_primary = isin_div_growth.upper() if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin_div_growth.upper()) else None
        isin_secondary = isin_reinv.upper() if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin_reinv.upper()) else None

        if code_filter is not None or isin_filter is not None:
            matched_code = code_filter is not None and code in code_filter
            matched_isin = isin_filter is not None and bool({isin_primary, isin_secondary} & isin_filter)
            if not (matched_code or matched_isin):
                continue

        rec = {
            "scheme_code": code,
            "isin_growth": isin_primary,
            "isin_div_reinvest": isin_secondary,
            "scheme_name": scheme_name,
            "nav_inr": round(nav_val, 4),
            "nav_date": nav_date,
            "category": current_category or None,
            "amc": current_amc or None,
        }
        by_scheme_code[code] = rec
        dates_seen.add(nav_date)
        if isin_primary:
            by_isin[isin_primary] = rec
        if isin_secondary:
            by_isin[isin_secondary] = rec

    if not by_scheme_code:
        raise ValueError("AMFI NAVAll.txt payload yielded zero valid NAV rows")

    return {
        "source": "amfi_india_nav",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "pit_release_clock": "23:00 IST (Asia/Kolkata) India business days",
        "latest_date": max(dates_seen),
        "scheme_count": len(by_scheme_code),
        "by_scheme_code": by_scheme_code,
        "by_isin": by_isin,
    }


def fetch_amfi_india_nav(
    *,
    scheme_codes: Sequence[str] | None = None,
    isins: Sequence[str] | None = None,
    timeout: int = 20,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse AMFI India official daily `NAVAll.txt` via `gir_core.http_transport`."""
    target_url = _validate_official_https_url(AMFI_INDIA_NAV_URL, ("amfiindia.com",))
    raw, receipt = http_transport.fetch_with_receipt(target_url, timeout=timeout, pin_public_ip=True)
    return parse_amfi_india_nav_txt(raw, scheme_codes=scheme_codes, isins=isins), receipt


def _roc_ym_to_iso(raw_ym: str) -> str | None:
    s = re.sub(r"\D", "", str(raw_ym or ""))
    if len(s) == 5:  # ROC YYYMM e.g. "11510" -> "2026-10"
        yr = int(s[:3]) + 1911
        mo = int(s[3:5])
        return f"{yr:04d}-{mo:02d}" if 1 <= mo <= 12 else None
    if len(s) == 6:  # Gregorian YYYYMM
        yr = int(s[:4])
        mo = int(s[4:6])
        return f"{yr:04d}-{mo:02d}" if 1 <= mo <= 12 else None
    if re.fullmatch(r"\d{4}-\d{2}", str(raw_ym or "").strip()):
        return str(raw_ym).strip()
    return None


def parse_twse_monthly_revenue_json(payload: list[dict[str, Any]] | bytes | str) -> dict[str, Any]:
    """Parse TWSE OpenAPI `t187ap05_L` monthly revenue JSON with ROC Minguo calendar conversion."""
    if isinstance(payload, (bytes, bytearray, str)):
        payload = json.loads(_decode_text(payload))
    if not isinstance(payload, list):
        raise ValueError("TWSE t187ap05_L payload must be a JSON list")

    by_code: dict[str, dict[str, Any]] = {}
    ai_yoy_vals: list[float] = []
    report_ym: str | None = None

    for row in payload:
        if not isinstance(row, dict):
            continue
        code = str(row.get("公司代號") or row.get("code") or "").strip()
        if not code:
            continue
        ym = _roc_ym_to_iso(str(row.get("資料年月") or row.get("year_month") or ""))
        if ym:
            report_ym = ym
        rev_k_twd = _to_float(row.get("營業收入-當月營收") or row.get("monthly_revenue_ktwd"))
        mom_pct = _to_float(row.get("營業收入-上月比較增減(%)") or row.get("mom_pct"))
        yoy_pct = _to_float(row.get("營業收入-去年同月增減(%)") or row.get("yoy_pct"))
        ytd_yoy_pct = _to_float(row.get("累計營業收入-前期比較增減(%)") or row.get("ytd_yoy_pct"))
        name = str(row.get("公司名稱") or row.get("name") or "").strip()

        rec = {
            "code": code,
            "name": name,
            "year_month": ym,
            "monthly_revenue_ktwd": rev_k_twd,
            "mom_pct": round(mom_pct, 2) if mom_pct is not None else None,
            "yoy_pct": round(yoy_pct, 2) if yoy_pct is not None else None,
            "ytd_yoy_pct": round(ytd_yoy_pct, 2) if ytd_yoy_pct is not None else None,
            "is_ai_bellwether": code in TWSE_AI_BELLWETHERS,
        }
        by_code[code] = rec
        if code in TWSE_AI_BELLWETHERS and yoy_pct is not None:
            ai_yoy_vals.append(yoy_pct)

    bellwethers = {c: by_code[c] for c in TWSE_AI_BELLWETHERS if c in by_code}
    return {
        "source": "twse_monthly_revenue_t187ap05_L",
        "tier": L1_OFFICIAL_TIER,
        "report_year_month": report_ym,
        "company_count": len(by_code),
        "ai_bellwethers": bellwethers,
        "ai_bellwether_avg_yoy_pct": round(sum(ai_yoy_vals) / len(ai_yoy_vals), 2) if ai_yoy_vals else None,
        "by_code": by_code,
    }


def parse_non_us_and_energy_l1(
    *,
    mof_csv: str | bytes | None = None,
    ecb_sdmx_payload: dict[str, Any] | str | bytes | None = None,
    twse_json: list[dict[str, Any]] | str | bytes | None = None,
    eia_v2_payload: dict[str, Any] | str | bytes | None = None,
    crack_inputs: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Unified offline parser for Japan MOF, ECB SDMX, TWSE OpenAPI, EIA v2 & 3-2-1 crack spread."""
    out: dict[str, Any] = {
        "source": "non_us_and_energy_l1_pack",
        "tier": L1_OFFICIAL_TIER,
    }
    if mof_csv is not None:
        out["japan_mof"] = parse_japan_mof_weekly_csv(mof_csv)
    if ecb_sdmx_payload is not None:
        out["ecb_sdmx"] = parse_ecb_sdmx_series(ecb_sdmx_payload)
    if twse_json is not None:
        out["twse_revenue"] = parse_twse_monthly_revenue_json(twse_json)
    if eia_v2_payload is not None:
        if isinstance(eia_v2_payload, dict) or (
            isinstance(eia_v2_payload, (str, bytes, bytearray))
            and _decode_text(eia_v2_payload).lstrip().startswith(("{", "["))
        ):
            pts = parse_eia_v2_json(eia_v2_payload)
        else:
            pts = parse_eia_csv(eia_v2_payload)
        out["eia_v2"] = {
            "count": len(pts),
            "latest": pts[-1] if pts else None,
            "points": pts,
        }
    if crack_inputs is not None:
        out["crack_321"] = compute_321_crack_spread(
            crack_inputs["wti_bbl"],
            crack_inputs["rbob_gal"],
            crack_inputs["ulsd_gal"],
        )
    return out


# ---------------------------------------------------------------------------
# 11. Zero-New-Source Institutional Derived Signals (6 Pure-Stdlib Models)
# ---------------------------------------------------------------------------

def compute_vol_control_flow_signal(
    returns: Sequence[float],
    target_vol: float = 0.10,
    *,
    max_leverage: float = 1.5,
    aum_usd_b: float = 350.0,
    calm_daily_vol: float = 0.005,
) -> dict[str, Any]:
    """Model systematic Vol-Control fund exposure & 5-day 20d/63d roll-off flow signal."""
    if isinstance(target_vol, bool) or not math.isfinite(float(target_vol)) or float(target_vol) <= 0:
        raise ValueError(f"target_vol must be positive finite, got {target_vol!r}")
    clean = [float(r) for r in returns if not isinstance(r, bool) and math.isfinite(float(r))]
    if len(clean) < 20:
        return {
            "status": "insufficient_history",
            "observations": len(clean),
            "target_vol": float(target_vol),
            "rv20_ann": None,
            "rv63_ann": None,
            "current_exposure": None,
            "projected_exposure_5d_calm": None,
            "projected_delta_exposure": None,
            "estimated_flow_usd_b": None,
            "flow_direction": "unknown",
        }

    sqrt252 = math.sqrt(252.0)
    rv20 = _sample_std(clean[-20:]) * sqrt252
    rv63 = _sample_std(clean[-63:]) * sqrt252 if len(clean) >= 63 else None
    eff_vol = max(rv20, rv63) if rv63 is not None else rv20
    cur_exp = min(max_leverage, float(target_vol) / max(eff_vol, 1e-6))

    # Inspect oldest 5 returns rolling off the 20d (and 63d) window over the next 5 sessions
    leaving_20 = clean[-20:-15]
    rolloff_20_rms_ann = math.sqrt(sum(r * r for r in leaving_20) / len(leaving_20)) * sqrt252
    calm_5 = [calm_daily_vol, -calm_daily_vol, calm_daily_vol, -calm_daily_vol, 0.0]

    proj_rv20 = _sample_std(clean[-15:] + calm_5) * sqrt252
    proj_rv63 = _sample_std(clean[-58:] + calm_5) * sqrt252 if len(clean) >= 63 else None
    proj_eff = max(proj_rv20, proj_rv63) if proj_rv63 is not None else proj_rv20
    proj_exp = min(max_leverage, float(target_vol) / max(proj_eff, 1e-6))

    delta_exp = proj_exp - cur_exp
    est_flow = delta_exp * float(aum_usd_b)
    if delta_exp > 0.02:
        direction = "systematic_buying_tailwind"
    elif delta_exp < -0.02:
        direction = "systematic_deleveraging_supply"
    else:
        direction = "neutral_balanced"

    return {
        "status": "ok",
        "observations": len(clean),
        "target_vol": round(float(target_vol), 4),
        "rv20_ann": round(rv20, 4),
        "rv63_ann": round(rv63, 4) if rv63 is not None else None,
        "effective_vol_ann": round(eff_vol, 4),
        "rolloff_20d_5session_ann_vol": round(rolloff_20_rms_ann, 4),
        "current_exposure": round(cur_exp, 4),
        "projected_rv20_5d_calm": round(proj_rv20, 4),
        "projected_rv63_5d_calm": round(proj_rv63, 4) if proj_rv63 is not None else None,
        "projected_exposure_5d_calm": round(proj_exp, 4),
        "projected_delta_exposure": round(delta_exp, 4),
        "estimated_flow_usd_b": round(est_flow, 2),
        "flow_direction": direction,
    }


def compute_cta_trigger_map(
    closes: Sequence[float],
    *,
    windows: tuple[int, ...] = (21, 50, 100, 200),
) -> dict[str, Any]:
    """Compute CTA trend-following `21/50/100/200d` SMA distance & exact 1-session flip levels."""
    clean = [float(c) for c in closes if not isinstance(c, bool) and math.isfinite(float(c)) and float(c) > 0]
    if not clean:
        return {
            "status": "insufficient_history",
            "spot": None,
            "observations": 0,
            "horizons": {},
            "composite_trend_score": None,
            "nearest_flip_horizon": None,
            "regime": "unknown",
        }

    spot = clean[-1]
    horizons: dict[str, dict[str, Any]] = {}
    scores: list[float] = []

    for w in windows:
        key = f"{w}d"
        if len(clean) < w:
            horizons[key] = {"available": False, "window": w}
            continue
        sma = sum(clean[-w:]) / w
        dist_pct = ((spot - sma) / sma) * 100.0
        # Exact next-session price P* satisfying P* = (sum(last w-1 closes) + P*) / w => P* = mean(last w-1)
        flip_level = sum(clean[-(w - 1):]) / (w - 1) if w > 1 else spot
        flip_dist_pct = ((flip_level - spot) / spot) * 100.0
        sig = "long" if spot >= sma else "short"
        scores.append(1.0 if sig == "long" else -1.0)
        horizons[key] = {
            "available": True,
            "window": w,
            "sma": round(sma, 4),
            "distance_pct": round(dist_pct, 3),
            "signal": sig,
            "flip_level": round(flip_level, 4),
            "flip_distance_pct": round(flip_dist_pct, 3),
        }

    if not scores:
        return {
            "status": "insufficient_history",
            "spot": round(spot, 4),
            "observations": len(clean),
            "horizons": horizons,
            "composite_trend_score": None,
            "nearest_flip_horizon": None,
            "regime": "unknown",
        }

    comp_score = sum(scores) / len(scores)
    if comp_score == 1.0:
        regime = "all_long_trend"
    elif comp_score == -1.0:
        regime = "all_short_breakdown"
    elif comp_score > 0:
        regime = "bullish_bias_mixed"
    elif comp_score < 0:
        regime = "bearish_bias_mixed"
    else:
        regime = "neutral_chop"

    avail_keys = [k for k, v in horizons.items() if v.get("available")]
    nearest_key = min(avail_keys, key=lambda k: abs(horizons[k]["flip_distance_pct"]))

    return {
        "status": "ok",
        "spot": round(spot, 4),
        "observations": len(clean),
        "horizons": horizons,
        "composite_trend_score": round(comp_score, 3),
        "nearest_flip_horizon": nearest_key,
        "nearest_flip_level": horizons[nearest_key]["flip_level"],
        "regime": regime,
    }


def compute_month_end_rebalance_60_40(
    eq_mtd_ret: float,
    bond_mtd_ret: float,
    *,
    eq_weight: float = 0.60,
    bond_weight: float = 0.40,
    pension_aum_usd_b: float = 5000.0,
) -> dict[str, Any]:
    """Compute month-end 60/40 pension & balanced-fund drift and equity/bond rebalance flow."""
    for name, val in (("eq_mtd_ret", eq_mtd_ret), ("bond_mtd_ret", bond_mtd_ret)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{name} must be finite numeric, got {val!r}")
    re_f = float(eq_mtd_ret)
    rb_f = float(bond_mtd_ret)
    if re_f <= -1.0 or rb_f <= -1.0:
        raise ValueError("MTD returns must be strictly greater than -1.0 (-100%)")
    if eq_weight <= 0 or bond_weight <= 0 or abs((eq_weight + bond_weight) - 1.0) > 1e-6:
        raise ValueError("eq_weight and bond_weight must be positive and sum to 1.0")

    v_eq = eq_weight * (1.0 + re_f)
    v_bd = bond_weight * (1.0 + rb_f)
    v_tot = v_eq + v_bd
    drifted_eq_w = v_eq / v_tot
    drifted_bd_w = v_bd / v_tot

    eq_trade_w = eq_weight - drifted_eq_w
    bd_trade_w = bond_weight - drifted_bd_w

    if eq_trade_w > 0.0025:
        direction = "buy_equities_sell_bonds"
    elif eq_trade_w < -0.0025:
        direction = "sell_equities_buy_bonds"
    else:
        direction = "negligible_rebalance"

    return {
        "eq_mtd_ret": round(re_f, 6),
        "bond_mtd_ret": round(rb_f, 6),
        "eq_minus_bond_spread_pct": round((re_f - rb_f) * 100.0, 2),
        "drifted_eq_weight": round(drifted_eq_w, 6),
        "drifted_bond_weight": round(drifted_bd_w, 6),
        "equity_rebalance_weight_pct": round(eq_trade_w * 100.0, 3),
        "bond_rebalance_weight_pct": round(bd_trade_w * 100.0, 3),
        "estimated_equity_flow_usd_b": round(eq_trade_w * float(pension_aum_usd_b), 2),
        "estimated_bond_flow_usd_b": round(bd_trade_w * float(pension_aum_usd_b), 2),
        "direction": direction,
    }


def compute_vrp(vix_pct: float, rv20_ann_pct: float) -> dict[str, Any]:
    """Compute Variance Risk Premium (`VIX - RV_20d`) in vol points and variance basis points."""
    for name, val in (("vix_pct", vix_pct), ("rv20_ann_pct", rv20_ann_pct)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0:
            raise ValueError(f"{name} must be finite non-negative, got {val!r}")
    vix = float(vix_pct)
    rv20 = float(rv20_ann_pct)
    vrp_vol = vix - rv20
    vrp_var_bps = ((vix / 100.0) ** 2 - (rv20 / 100.0) ** 2) * 10000.0
    ratio = (vix / rv20) if rv20 > 0 else None

    if vrp_vol < 0.0:
        regime = "negative_vrp_realized_exceeds_implied"
    elif vrp_vol < 2.0:
        regime = "thin_vrp_complacency"
    elif vrp_vol <= 6.5:
        regime = "normal_positive_vrp"
    else:
        regime = "rich_vrp_elevated_fear_premium"

    return {
        "vix_pct": round(vix, 3),
        "rv20_ann_pct": round(rv20, 3),
        "vrp_vol_pts": round(vrp_vol, 3),
        "vrp_var_bps": round(vrp_var_bps, 2),
        "vix_to_rv20_ratio": round(ratio, 4) if ratio is not None else None,
        "regime": regime,
    }


def compute_all_a_broken_net_ratio(pb_values: Sequence[Any]) -> dict[str, Any]:
    """Compute All-A Share broken-net ratio (`0 < PB < 1.0` share) for structural bottom detection."""
    positive_pbs: list[float] = []
    negative_pb_count = 0
    for raw in pb_values or ():
        v = _to_float(raw)
        if v is None:
            continue
        if v <= 0.0:
            negative_pb_count += 1
        else:
            positive_pbs.append(v)

    if not positive_pbs:
        return {
            "status": "insufficient_data",
            "valid_count": 0,
            "broken_net_count": 0,
            "negative_pb_count": negative_pb_count,
            "broken_net_ratio": None,
            "broken_net_pct": None,
            "median_pb": None,
            "regime": "unknown",
        }

    broken = sum(1 for pb in positive_pbs if pb < 1.0)
    ratio = broken / len(positive_pbs)
    pct = round(ratio * 100.0, 2)
    if pct >= 12.0:
        regime = "historical_deep_value_bottom"
    elif pct >= 8.0:
        regime = "elevated_value_stress"
    elif pct >= 4.0:
        regime = "normal_valuation_dispersion"
    else:
        regime = "frothy_low_broken_net"

    return {
        "status": "ok",
        "valid_count": len(positive_pbs),
        "broken_net_count": broken,
        "negative_pb_count": negative_pb_count,
        "broken_net_ratio": round(ratio, 6),
        "broken_net_pct": pct,
        "median_pb": round(float(median(positive_pbs)), 4),
        "regime": regime,
    }


def estimate_pboc_counter_cyclical_factor(
    fixing: float,
    prev_close_1630: float,
    basket_implied_move: float,
) -> dict[str, Any]:
    """Estimate implied PBOC CNY Counter-Cyclical Factor (CCF) from daily central parity fixing.

    Model:
        neutral_fixing = prev_close_1630 + basket_implied_move
        ccf_raw = fixing - neutral_fixing   (negative pips = stronger CNY / RMB defense)
    """
    for name, val in (
        ("fixing", fixing),
        ("prev_close_1630", prev_close_1630),
        ("basket_implied_move", basket_implied_move),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{name} must be finite numeric, got {val!r}")
    fix = float(fixing)
    prev = float(prev_close_1630)
    basket = float(basket_implied_move)
    if fix <= 0 or prev <= 0:
        raise ValueError("fixing and prev_close_1630 must be positive")

    neutral = prev + basket
    ccf_raw = fix - neutral
    ccf_pips = round(ccf_raw * 10000.0, 1)

    if ccf_pips <= -500.0:
        regime = "strong_rmb_defense"
    elif ccf_pips <= -150.0:
        regime = "moderate_rmb_smoothing"
    elif ccf_pips >= 500.0:
        regime = "strong_appreciation_cap"
    elif ccf_pips >= 150.0:
        regime = "moderate_appreciation_smoothing"
    else:
        regime = "neutral_market_driven"

    return {
        "fixing": round(fix, 4),
        "prev_close_1630": round(prev, 4),
        "basket_implied_move": round(basket, 4),
        "model_neutral_fixing": round(neutral, 4),
        "ccf_raw": round(ccf_raw, 4),
        "ccf_pips": ccf_pips,
        "daily_band_lower": round(fix * 0.98, 4),
        "daily_band_upper": round(fix * 1.02, 4),
        "regime": regime,
    }


def fetch_cftc_tff_positioning(
    *,
    limit: int = 200,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse CFTC Traders in Financial Futures (TFF) JSON via `gir_core.http_transport`."""
    url = f"{CFTC_TFF_API_URL}?{urlencode({'$order': 'report_date_as_yyyy_mm_dd DESC', '$limit': str(limit)})}"
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout)
    return parse_cftc_tff_json(raw), receipt


def fetch_japan_mof_weekly_flow(
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse Japan MOF weekly foreign securities flow CSV via `gir_core.http_transport`."""
    raw, receipt = http_transport.fetch_with_receipt(JAPAN_MOF_WEEKLY_URL, timeout=timeout)
    return parse_japan_mof_weekly_csv(raw), receipt


def fetch_twse_monthly_revenue(
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch & parse TWSE OpenAPI `t187ap05_L` monthly revenue JSON via `gir_core.http_transport`."""
    raw, receipt = http_transport.fetch_with_receipt(TWSE_MONTHLY_REVENUE_URL, timeout=timeout)
    return parse_twse_monthly_revenue_json(raw), receipt


def compute_zero_new_source_signals(
    *,
    returns: Sequence[float] | None = None,
    closes: Sequence[float] | None = None,
    eq_mtd_ret: float | None = None,
    bond_mtd_ret: float | None = None,
    vix_pct: float | None = None,
    rv20_ann_pct: float | None = None,
    a_share_pb_values: Sequence[Any] | None = None,
    pboc_fixing: float | None = None,
    pboc_prev_close_1630: float | None = None,
    pboc_basket_move: float | None = None,
) -> dict[str, Any]:
    """Unified public entrypoint computing any/all of the 6 zero-new-source institutional signals."""
    signals: dict[str, Any] = {}
    if returns is not None:
        signals["vol_control_flow"] = compute_vol_control_flow_signal(returns)
    if closes is not None:
        signals["cta_trigger_map"] = compute_cta_trigger_map(closes)
    if eq_mtd_ret is not None and bond_mtd_ret is not None:
        signals["month_end_rebalance_60_40"] = compute_month_end_rebalance_60_40(eq_mtd_ret, bond_mtd_ret)
    if vix_pct is not None and rv20_ann_pct is not None:
        signals["vrp"] = compute_vrp(vix_pct, rv20_ann_pct)
    if a_share_pb_values is not None:
        signals["all_a_broken_net_ratio"] = compute_all_a_broken_net_ratio(a_share_pb_values)
    if (
        pboc_fixing is not None
        and pboc_prev_close_1630 is not None
        and pboc_basket_move is not None
    ):
        signals["pboc_ccf"] = estimate_pboc_counter_cyclical_factor(
            pboc_fixing, pboc_prev_close_1630, pboc_basket_move
        )
    return {
        "source": "zero_new_source_institutional_signals",
        "tier": L1_OFFICIAL_TIER,
        "extra_http_requests": 0,
        "computed_count": len(signals),
        "signals": signals,
    }


__all__ = [
    "AMFI_INDIA_NAV_URL",
    "BIS_SDMX_DEGRADATION_NOTE",
    "BIS_SDMX_V2_URL_TEMPLATE",
    "BOJ_STAT_URLS",
    "CFTC_DISAGGREGATED_COT_API_URL",
    "CFTC_TFF_API_URL",
    "EIA_WPSR_DEGRADATION_NOTE",
    "HKEX_DAYQUOT_URL",
    "HKEX_SOUTHBOUND_URL",
    "HKMA_INTERBANK_URL",
    "HKMA_MONETARY_BASE_URL",
    "IMF_DATAMAPPER_URL_TEMPLATE",
    "JAPAN_MOF_WEEKLY_URL",
    "KALSHI_MACRO_SERIES_TICKERS",
    "KALSHI_V2_MARKETS_URL",
    "MARGIN_TURNOVER_THRESHOLDS",
    "NATIONAL_TEAM_BIG12_ETFS",
    "NYFED_PRIMARY_DEALERS_URL",
    "NYFED_REPO_URL",
    "NYFED_SOMA_URL",
    "PBOC_TSF_M2_URL",
    "POLYMARKET_ECONOMY_EVENTS_URL",
    "POLYMARKET_GEOPOLITICS_EVENTS_URL",
    "POLYMARKET_LIQUIDITY_GATE_DEFAULTS",
    "POLYMARKET_PRICES_HISTORY_V2_URL",
    "SAFE_FX_SETTLEMENT_URL",
    "SAFE_GOLD_RESERVES_URL",
    "TEN_K_TROY_OZ_TO_TONNES",
    "TREASURY_DTS_TGA_URL",
    "TREASURY_MSPD_TABLE1_URL",
    "TROY_OZ_PER_METRIC_TONNE",
    "TWSE_AI_BELLWETHERS",
    "TWSE_MONTHLY_REVENUE_URL",
    "classify_margin_turnover_regime",
    "compute_321_crack_spread",
    "compute_all_a_broken_net_ratio",
    "compute_cta_trigger_map",
    "compute_month_end_rebalance_60_40",
    "compute_national_team_big12_flow",
    "compute_vol_control_flow_signal",
    "compute_vrp",
    "compute_zero_new_source_signals",
    "estimate_pboc_counter_cyclical_factor",
    "fetch_amfi_india_nav",
    "fetch_bis_sdmx_v2",
    "fetch_bis_sdmx_v2_resilient",
    "fetch_boj_stat_series",
    "fetch_cftc_disaggregated_cot",
    "fetch_cftc_tff_positioning",
    "fetch_eia_v2_series",
    "fetch_hkex_southbound_daily",
    "fetch_hkma_liquidity_pack",
    "fetch_imf_datamapper",
    "fetch_japan_mof_weekly_flow",
    "fetch_kalshi_macro_series",
    "fetch_nyfed_and_qra_pack",
    "fetch_pboc_tsf_m2",
    "fetch_polymarket_macro_events",
    "fetch_polymarket_prices_history_v2",
    "fetch_safe_gold_reserves",
    "fetch_treasury_dts_tga",
    "fetch_twse_monthly_revenue",
    "filter_polymarket_liquidity_gate",
    "parse_amfi_india_nav_txt",
    "parse_bis_sdmx_v2_series",
    "parse_boj_stat_series",
    "parse_cffex_rtj_and_ccpm",
    "parse_cftc_disaggregated_cot_json",
    "parse_cftc_tff_json",
    "parse_ecb_sdmx_series",
    "parse_hkex_daily_short_selling",
    "parse_hkex_southbound_daily",
    "parse_hkma_liquidity_pack",
    "parse_imf_datamapper_json",
    "parse_japan_mof_weekly_csv",
    "parse_non_us_and_energy_l1",
    "parse_nyfed_primary_dealers_json",
    "parse_nyfed_repo_json",
    "parse_nyfed_soma_json",
    "parse_pboc_tsf_m2",
    "parse_polymarket_prices_history_v2",
    "parse_prediction_market_odds",
    "parse_safe_gold_reserves",
    "parse_sfc_weekly_short_csv",
    "parse_treasury_dts_tga_json",
    "parse_treasury_mspd_qra_bills_share",
    "parse_twse_monthly_revenue_json",
]

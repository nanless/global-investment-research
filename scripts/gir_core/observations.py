"""Point-in-time comparisons shared by data collection and market displays."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from .calendars import (
    HK_CLOSED_DATES,
    HK_HALF_DAYS,
    JPX_CLOSED,
    MAINLAND_CASH_CLOSURES,
    MARKET_CLOSURES_2026,
    US_CLOSED_DATES,
    US_HALF_DAYS,
)
from .time_cst import CST, NY, UTC, edition_window, parse_edition_id

SHARD_FINALIZATION_GRACE = timedelta(minutes=30)

_CASH_CLOSE_SESSIONS: dict[str, tuple[str, time]] = {
    "a-share": ("Asia/Shanghai", time(15, 0)),
    "hk-stock": ("Asia/Hong_Kong", time(16, 10)),
    "us-stock": ("America/New_York", time(16, 0)),
    "jp-stock": ("Asia/Tokyo", time(15, 30)),
    "de-stock": ("Europe/Berlin", time(18, 0)),
    "euro-stock": ("Europe/Paris", time(18, 0)),
    "fr-stock": ("Europe/Paris", time(18, 5)),
    "uk-stock": ("Europe/London", time(16, 35)),
    "tw-stock": ("Asia/Taipei", time(13, 30)),
    "kr-stock": ("Asia/Seoul", time(15, 30)),
    "in-stock": ("Asia/Kolkata", time(15, 30)),
}
# Machine-parseable IANA keys remain required for ZoneInfo() in _CASH_CLOSE_SESSIONS;
# human-facing display layers should localize IANA names via format_timezone_label_zh().
TIMEZONE_DISPLAY_ZH: dict[str, str] = {
    "Asia/Shanghai": "北京时间",
    "Asia/Hong_Kong": "香港时间",
    "America/New_York": "美东时间",
    "Asia/Tokyo": "东京时间",
    "Europe/Berlin": "欧洲中部时间",
    "Europe/Paris": "欧洲中部时间",
    "Europe/Zurich": "欧洲中部时间",
    "Europe/London": "伦敦时间",
    "Asia/Taipei": "台北时间",
    "Asia/Seoul": "首尔时间",
    "Asia/Kolkata": "印度标准时间",
    "UTC": "协调世界时",
}


def format_timezone_label_zh(zone_name: str | None) -> str:
    """Return a plain-Chinese display label for an IANA timezone name."""
    raw = str(zone_name or "").strip()
    if not raw:
        return ""
    return TIMEZONE_DISPLAY_ZH.get(raw, raw)
_NSE_CAS_EFFECTIVE_DATE = date(2026, 12, 7)
_SPECIAL_CLOSE_TIMES: dict[tuple[str, date], time] = {
    ("in-stock", date(2026, 2, 1)): time(15, 30),
    ("in-stock", date(2026, 11, 8)): time(15, 35),
    ("uk-stock", date(2026, 12, 24)): time(12, 35),
    ("uk-stock", date(2026, 12, 31)): time(12, 35),
}
_CN_FUTURES_SYMBOLS: frozenset[str] = frozenset({
    "cmd_AU0", "cmd_AG0", "cmd_CU0", "cmd_SC0", "dce_meal",
})
_SGE_SYMBOLS: frozenset[str] = frozenset({
    "cmd_Au9999", "cmd_AuTD", "cmd_AgTD",
})
_GLOBAL_24H_COMMODITY_SYMBOLS: frozenset[str] = frozenset({
    "cmd_XAU", "cmd_GC", "cmd_XAG", "cmd_SI", "cmd_XPT",
    "cmd_HG", "cmd_OIL", "cmd_CL", "cmd_NG",
})
_CRYPTO_SYMBOLS: frozenset[str] = frozenset({
    "crypto_BTC", "crypto_ETH",
})
_SYMBOL_CASH_VENUES: dict[str, str] = {
    "idx_N225": "jp-stock",
    "idx_TOPIX": "jp-stock",
    "idx_GDAXI": "de-stock",
    "idx_STOXX50E": "euro-stock",
    "idx_FCHI": "fr-stock",
    "idx_FTSE": "uk-stock",
    "idx_TWII": "tw-stock",
    "idx_KS11": "kr-stock",
    "idx_NSEI": "in-stock",
    "idx_932047": "a-share",
    "idx_932006": "a-share",
    "idx_VIX": "us-stock",
}
_GROUP_CASH_VENUES: dict[str, str] = {
    "a_index": "a-share",
    "a-share": "a-share",
    "境内场内": "a-share",
    "境内QDII": "a-share",
    "境内非QDII港股通": "a-share",
    "hk_index": "hk-stock",
    "hk-stock": "hk-stock",
    "离岸港交所": "hk-stock",
    "us_index": "us-stock",
    "us-stock": "us-stock",
    "离岸美股": "us-stock",
    "爱尔兰UCITS": "uk-stock",
}
_MARKET_LABEL_VENUES: dict[str, str] = {
    "A股": "a-share",
    "港股": "hk-stock",
    "美股": "us-stock",
}


def _timestamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.utcoffset() is not None else None


def available_by(cutoff, *, observed_at=None, published_at=None, received_at=None):
    """Test known instants. A date-only label cannot establish availability."""
    end = _timestamp(cutoff)
    if end is None or (received_at is None and published_at is None):
        return False
    for value in (observed_at, published_at, received_at):
        if value is not None:
            stamp = _timestamp(value)
            if stamp is None or stamp > end:
                return False
    return True


def shard_available_for_cutoff(
    cutoff,
    *,
    edition_id=None,
    generated_at=None,
    expected_edition_id=None,
) -> bool:
    """Return True when a K-line shard may supply point-in-time bars at `cutoff`.

    Decouples same-edition file serialization time (`generated_at_cst`, which Gate S7
    requires to be >= market cutoff because `fetch_kline_data.py` runs after `market_state.json`)
    from point-in-time bar validity:
    - Classic pre-cutoff shards (`generated_at <= cutoff`) are always eligible.
    - Same-edition post-cutoff shards (`generated_at > cutoff`) are eligible ONLY when
      `edition_id` is a valid canonical edition ID, matches `expected_edition_id` when
      supplied, `cutoff` falls inside `edition_window(edition_id)`, and `generated_at`
      falls inside that same edition's finalization window
      (`edition_window(edition_id)` + `SHARD_FINALIZATION_GRACE`).
    - Historical replay cutoffs and synthetic shards without a matching `edition_id`
      remain rejected so future editions can never contaminate historical evaluations.
    """
    stop = _timestamp(cutoff)
    gen = _timestamp(generated_at)
    if stop is None or gen is None:
        return False
    if gen <= stop:
        return True
    if not isinstance(edition_id, str) or not edition_id.strip():
        return False
    if expected_edition_id is not None:
        if not isinstance(expected_edition_id, str) or edition_id.strip() != expected_edition_id.strip():
            return False
    try:
        parse_edition_id(edition_id)
        window_start, window_end = edition_window(edition_id)
    except ValueError:
        return False
    if expected_edition_id is not None:
        return gen <= stop + timedelta(hours=6) or (
            window_start <= stop <= window_end and window_start <= gen <= window_end + SHARD_FINALIZATION_GRACE
        )
    return window_start <= stop <= window_end and window_start <= gen <= window_end + SHARD_FINALIZATION_GRACE


def _resolve_cash_venue(symbol: str, item: dict[str, Any]) -> str | None:
    if symbol in _SYMBOL_CASH_VENUES:
        return _SYMBOL_CASH_VENUES[symbol]
    if symbol.startswith(("idx_sh", "idx_sz", "idx_bj")):
        return "a-share"
    if symbol.startswith("idx_hk"):
        return "hk-stock"
    group = item.get("group")
    if isinstance(group, str) and group in _GROUP_CASH_VENUES:
        return _GROUP_CASH_VENUES[group]
    market = item.get("market")
    if isinstance(market, str):
        mapped = _MARKET_LABEL_VENUES.get(market, market)
        if mapped in _CASH_CLOSE_SESSIONS:
            return mapped
    if len(symbol) == 10 and symbol.startswith(("etf_1", "etf_5")) and symbol[4:].isdigit():
        return "a-share"
    if len(symbol) == 9 and symbol.startswith("etf_") and symbol[4:].isdigit():
        return "hk-stock"
    if symbol in {"etf_IGLN", "etf_CSPX", "etf_VUAA", "etf_VWRA", "etf_CNDX", "etf_SWDA", "etf_XDEW", "etf_EQQQ", "etf_IUIT", "etf_IB01"}:
        return "uk-stock"
    if symbol.startswith("etf_") and symbol[4:].isalpha():
        return "us-stock"
    return None


def _cash_bar_completed(symbol: str, venue: str, day_iso: str, effective_stop: datetime) -> bool:
    try:
        day = date.fromisoformat(day_iso)
    except ValueError:
        return False
    if symbol == "idx_VIX":
        ny_stop = effective_stop.astimezone(NY)
        if day < ny_stop.date():
            return True
        if day > ny_stop.date():
            return False
        if day.weekday() >= 5 or day_iso in US_CLOSED_DATES.get(day.year, ()):
            return False
        close_t = time(13, 15) if day_iso in US_HALF_DAYS else time(16, 15)
        return datetime.combine(day, close_t, NY) <= effective_stop

    special_close = _SPECIAL_CLOSE_TIMES.get((venue, day))
    if day.weekday() >= 5 and special_close is None:
        return False
    if venue == "a-share" and day_iso in MAINLAND_CASH_CLOSURES.get(day.year, ()):
        return False
    if venue == "hk-stock" and day_iso in HK_CLOSED_DATES.get(day.year, ()):
        return False
    if venue == "us-stock" and day_iso in US_CLOSED_DATES.get(day.year, ()):
        return False
    if venue == "jp-stock" and day in JPX_CLOSED.get(day.year, ()):
        return False
    if day.year == 2026 and day in MARKET_CLOSURES_2026.get(venue, ()):
        return False

    zone_name, regular_close = _CASH_CLOSE_SESSIONS[venue]
    if special_close is not None:
        close_t = special_close
    elif venue == "us-stock" and day_iso in US_HALF_DAYS:
        close_t = time(13, 0)
    elif venue == "hk-stock" and day_iso in HK_HALF_DAYS:
        close_t = time(12, 10)
    elif venue == "in-stock" and day >= _NSE_CAS_EFFECTIVE_DATE:
        close_t = time(15, 40)
    else:
        close_t = regular_close
    return datetime.combine(day, close_t, ZoneInfo(zone_name)) <= effective_stop


def _bar_allowed_at_cutoff(symbol: str, item: dict[str, Any], day_iso: str, effective_stop: datetime) -> bool:
    if not isinstance(day_iso, str) or len(day_iso) != 10:
        return False
    try:
        day = date.fromisoformat(day_iso)
    except ValueError:
        return False
    if symbol in _CN_FUTURES_SYMBOLS:
        if day.weekday() >= 5 or day_iso in MAINLAND_CASH_CLOSURES.get(day.year, ()):
            return False
        return datetime.combine(day, time(15, 0), CST) <= effective_stop
    if symbol in _SGE_SYMBOLS:
        if day.weekday() >= 5 or day_iso in MAINLAND_CASH_CLOSURES.get(day.year, ()):
            return False
        return datetime.combine(day, time(15, 30), CST) <= effective_stop
    if symbol in _GLOBAL_24H_COMMODITY_SYMBOLS or symbol.startswith("fx_"):
        return datetime.combine(day, time(17, 0), NY) <= effective_stop
    if symbol in _CRYPTO_SYMBOLS or symbol.startswith("crypto_"):
        return day < effective_stop.astimezone(UTC).date()
    if symbol.startswith("rate_US") or symbol == "rate_DFII10":
        ny_stop = effective_stop.astimezone(NY)
        if day < ny_stop.date():
            return True
        return day == ny_stop.date() and ny_stop.time() >= time(15, 30)
    if symbol.startswith("rate_CN"):
        cn_stop = effective_stop.astimezone(CST)
        if day < cn_stop.date():
            return True
        return day == cn_stop.date() and cn_stop.time() >= time(17, 30)
    venue = _resolve_cash_venue(symbol, item)
    if venue is not None:
        return _cash_bar_completed(symbol, venue, day_iso, effective_stop)
    return day < effective_stop.astimezone(CST).date()


def filter_shard_document_at_cutoff(document: dict[str, Any], cutoff) -> dict[str, Any]:
    """Return a copy of a K-line shard with bars bounded to completed observations at `cutoff`.

    Uses `effective_stop = min(cutoff, generated_at_cst)` when `generated_at_cst` is valid so
    neither a post-cutoff serialization clock nor an intraday shard can leak future or unclosed bars.
    """
    stop = _timestamp(cutoff)
    if stop is None or not isinstance(document, dict):
        return {}
    gen = _timestamp(document.get("generated_at_cst"))
    effective_stop = min(stop, gen) if gen is not None else stop
    series = document.get("series")
    if not isinstance(series, dict):
        return dict(document)
    filtered_series: dict[str, Any] = {}
    for symbol, item in series.items():
        if not isinstance(item, dict):
            filtered_series[symbol] = item
            continue
        raw_bars = item.get("bars")
        if not isinstance(raw_bars, list):
            filtered_series[symbol] = dict(item)
            continue
        bars = [
            bar for bar in raw_bars
            if isinstance(bar, (list, tuple)) and len(bar) >= 5
            and isinstance(bar[0], str)
            and _bar_allowed_at_cutoff(symbol, item, bar[0], effective_stop)
        ]
        updated = {**item, "bars": bars}
        if "latest_date" in item:
            updated["latest_date"] = bars[-1][0] if bars else None
        if "bars_count" in item:
            updated["bars_count"] = len(bars)
        latest_close = (
            bars[-1][4]
            if bars and type(bars[-1][4]) in (int, float) and isfinite(bars[-1][4])
            else None
        )
        prev_close = (
            bars[-2][4]
            if len(bars) >= 2 and type(bars[-2][4]) in (int, float) and isfinite(bars[-2][4])
            else None
        )
        change_pct = (
            round((latest_close - prev_close) / prev_close * 100.0, 2)
            if latest_close is not None and prev_close is not None and prev_close > 0
            else None
        )
        if "latest_close" in item:
            updated["latest_close"] = latest_close
        if "prev_close" in item:
            updated["prev_close"] = prev_close
        if "change_pct" in item:
            updated["change_pct"] = change_pct
        filtered_series[symbol] = updated
    return {**document, "series": filtered_series}


def bound_shard_if_available(
    document: dict[str, Any] | None,
    cutoff,
    *,
    expected_edition_id: str | None = None,
) -> dict[str, Any]:
    """Return a cutoff-bounded copy of `document` if it is PIT-eligible at `cutoff`, else `{}`."""
    if not isinstance(document, dict) or not document.get("series"):
        return {}
    if not shard_available_for_cutoff(
        cutoff,
        edition_id=document.get("edition_id"),
        generated_at=document.get("generated_at_cst"),
        expected_edition_id=expected_edition_id,
    ):
        return {}
    return filter_shard_document_at_cutoff(document, cutoff)


def prior_session_close(bars, quote_day, *, sessions=3, is_session=None):
    """Return the prior session's (ISO date, close) only for a complete window."""
    try:
        current = date.fromisoformat(quote_day) if isinstance(quote_day, str) else quote_day
    except ValueError:
        return None
    if type(current) is not date or type(sessions) is not int or sessions < 1:
        return None
    is_session = is_session or (lambda day: day.weekday() < 5)
    if not is_session(current):
        return None
    points = {}
    for bar in bars:
        if isinstance(bar, (tuple, list)) and len(bar) >= 5:
            price = bar[4]
            if type(price) in (int, float) and isfinite(price) and price > 0:
                points[bar[0]] = price
    if not points:
        return None
    oldest = min(points)
    seen = 0
    while seen < sessions:
        current -= timedelta(days=1)
        label = current.isoformat()
        if label < oldest:
            return None
        if is_session(current):
            if label not in points:
                return None
            seen += 1
    return label, float(points[label])

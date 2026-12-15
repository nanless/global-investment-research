"""Cash-market session rules shared by snapshot validation and the portal."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from functools import cache
import re
from typing import Any, Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


if __package__:
    from .gir_core.calendars import JPX_CLOSED, MARKET_CLOSURES_2026
else:
    from gir_core.calendars import JPX_CLOSED, MARKET_CLOSURES_2026


CASH_INDEX_MARKETS = {"a_share": "a-share", "hk_stock": "hk-stock", "us_stock": "us-stock"}
CASH_QUOTE_PHASE_CUTOVER = datetime(2026, 11, 29, 11, 25, tzinfo=ZoneInfo("Asia/Shanghai"))
MORNING_CLOSES = {"a-share": time(11, 30), "hk-stock": time(12), "jp-stock": time(11, 30)}
AFTERNOON_OPENS = {"a-share": time(13), "hk-stock": time(13), "jp-stock": time(12, 30)}
CLOSED_SESSION_TYPES = frozenset({"partial_holiday", "long_holiday_start", "full_holiday", "full_holiday_and_rollover"})
HALF_DAY_CLOSES = {"hk-stock": time(12, 10), "us-stock": time(13)}
# SEBI/NSE Closing Auction Session (CAS) runs 15:30-15:40 IST starting 2026-12-07.
NSE_CAS_EFFECTIVE_DATE = date(2026, 12, 7)
# Official NSE/CMTR/76941 Muhurat cash session.
SPECIAL_SESSIONS = {
    ("in-stock", date(2026, 11, 8)): (time(14, 20), time(15, 35)),
    # NSE/CMTR/72349, Sunday budget presentation.
    ("in-stock", date(2026, 2, 1)): (time(9, 15), time(15, 30)),
    # LSE business days: the closing auction starts at 12:30 on these two days.
    ("uk-stock", date(2026, 12, 24)): (time(8), time(12, 35)),
    ("uk-stock", date(2026, 12, 31)): (time(8), time(12, 35)),
}


# Regular local close or index dissemination cutoff. Declared holidays are checked separately.
CASH_QUOTE_SESSIONS = {
    "a-share": ("Asia/Shanghai", time(15)),
    "hk-stock": ("Asia/Hong_Kong", time(16, 10)),
    "us-stock": ("America/New_York", time(16)),
    "jp-stock": ("Asia/Tokyo", time(15, 30)),
    # STOXX publishes DAX through 18:00 local time, after the Xetra closing auction.
    "de-stock": ("Europe/Berlin", time(18)),
    "euro-stock": ("Europe/Paris", time(18)),
    "fr-stock": ("Europe/Paris", time(18, 5)),
    "uk-stock": ("Europe/London", time(16, 35)),
    "tw-stock": ("Asia/Taipei", time(13, 30)),
    "kr-stock": ("Asia/Seoul", time(15, 30)),
    "in-stock": ("Asia/Kolkata", time(15, 30)),
}


def regular_close_for_day(market: str, day: date) -> time:
    """Return the local closing cutoff for `market` on `day`, accounting for dated exchange rule shifts."""
    if (market, day) in SPECIAL_SESSIONS:
        return SPECIAL_SESSIONS[market, day][1]
    if market == "in-stock" and day >= NSE_CAS_EFFECTIVE_DATE:
        return time(15, 40)
    return CASH_QUOTE_SESSIONS[market][1]
# Regular continuous cash session. An indicative or auction update before this time
# is insufficient to label a date-only price as a regular intraday last trade.
CASH_REGULAR_OPENS = {
    "a-share": time(9, 30), "hk-stock": time(9, 30), "us-stock": time(9, 30),
    "jp-stock": time(9), "tw-stock": time(9), "kr-stock": time(9), "in-stock": time(9, 15),
    "de-stock": time(9), "fr-stock": time(9), "euro-stock": time(9), "uk-stock": time(8),
}
INDEX_QUOTE_MARKETS = {
    "idx_N225": "jp-stock", "idx_TOPIX": "jp-stock", "idx_GDAXI": "de-stock",
    "idx_STOXX50E": "euro-stock", "idx_FCHI": "fr-stock", "idx_FTSE": "uk-stock",
    "idx_TWII": "tw-stock", "idx_KS11": "kr-stock", "idx_NSEI": "in-stock",
    "idx_932047": "a-share", "idx_sh000832": "a-share", "etf_511260": "a-share",
    "etf_511090": "a-share", "etf_511360": "a-share", "etf_513800": "a-share", "etf_159561": "a-share",
    "etf_IB01": "uk-stock", "etf_SGOV": "us-stock", "etf_TLT": "us-stock", "etf_XLRE": "us-stock",
    "etf_VXUS": "us-stock",
}
INDEX_CODE_ALIASES = {
    "idx_GDAXI": "GDAXI", "idx_STOXX50E": "STOXX50E", "idx_FCHI": "FCHI",
    "idx_KS11": "KS11", "idx_NSEI": "NSEI",
}
_CASH_CODES = {symbol.removeprefix("idx_").removeprefix("etf_").upper(): market
               for symbol, market in INDEX_QUOTE_MARKETS.items()}
_CASH_CODES.update(DAX="de-stock", SX5E="euro-stock", CAC40="fr-stock", KOSPI="kr-stock", NIFTY50="in-stock")
_QUOTE_CLOCK = re.compile(r"(?<![\d+-])([01]?\d|2[0-3])(:[0-5]\d(?::[0-5]\d)?(?:Z|[+-]\d{2}:?\d{2})?)(?![\d:])")
_REGIONAL_ZONE = re.compile(
    r"(?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)"
    r"(?:/[A-Za-z][A-Za-z0-9_+.-]*)+"
)
_NAMED_UTC_OFFSETS = {"EDT": -4, "EST": -5, "GMT": 0, "UTC": 0, "BST": 1, "CET": 1, "CEST": 2,
                      "HKT": 8, "JST": 9, "KST": 9}


def valid_iso_date(raw: Any) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return ""
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return ""


def is_vix_index(row: dict) -> bool:
    return any(str(row.get(field) or "").upper() in {"IDX_VIX", "VIX", "^VIX"} for field in ("id", "kline_id", "code"))


def index_quote_market(group: str, row: dict) -> str | None:
    """Resolve an index or listed fund to the market whose session governs the row."""
    symbol = row.get("id") or row.get("kline_id")
    code = str(row.get("code") or "").upper()
    if is_vix_index(row):
        return "us-stock"
    return CASH_INDEX_MARKETS.get(group) or INDEX_QUOTE_MARKETS.get(str(symbol)) or _CASH_CODES.get(code)


def _quote_phase(stamp: str, *, cash_realtime: bool = False) -> str:
    for pattern, label in (
        (r"官结|官方结算", "官结"), (r"夜盘", "夜盘"), (r"午盘前|午市前", "盘中"),
        (r"午收|午盘|早盘收|\bmidday\b", "午盘"),
        (r"官收|官方收盘|官方终盘|黑五\s*早收|半日(?:市)?\s*(?:早收|收盘)|提前收盘|\bofficial_close\b", "官收"),
        (r"盘中|实盘|\bintraday\b", "盘中"), (r"前收|收盘|\bclose\b", "收盘参考"),
    ):
        if re.search(pattern, stamp, re.IGNORECASE):
            return label
    if cash_realtime and re.search(r"实时|\breal[- ]?time\b|\blive\b", stamp, re.IGNORECASE):
        return "盘中"
    return "盘口待核"


def quote_timestamp(stamp: str, observed_day: str) -> datetime | None:
    if not observed_day:
        return None
    clock = _QUOTE_CLOCK.search(stamp)
    if not clock:
        return None
    try:
        observation = datetime.fromisoformat(f"{observed_day}T{clock[1].zfill(2)}{clock[2]}")
    except ValueError:
        return None
    if observation.tzinfo is not None:
        return observation
    suffix = stamp[clock.end():].strip()
    if regional := _REGIONAL_ZONE.match(suffix):
        try:
            return observation.replace(tzinfo=ZoneInfo(regional[0]))
        except ZoneInfoNotFoundError:
            return None
    timezone_label = suffix.upper()
    if re.match(r"ET\b|美东", timezone_label):
        return observation.replace(tzinfo=ZoneInfo("America/New_York"))
    named = re.match(r"[A-Z]+\b", timezone_label)
    if named and named[0] in _NAMED_UTC_OFFSETS:
        return observation.replace(tzinfo=timezone(timedelta(hours=_NAMED_UTC_OFFSETS[named[0]])))
    return observation.replace(tzinfo=timezone(timedelta(hours=8)))


def extract_iso_date(raw: Any) -> str:
    """Extract YYYY-MM-DD date string from ISO or Chinese date stamps."""
    s = str(raw or "").strip()
    if not s:
        return ""
    m_iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_cn = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if m_cn:
        return f"{m_cn.group(1)}-{int(m_cn.group(2)):02d}-{int(m_cn.group(3)):02d}"
    return ""


def _session_types(observed: str, market: str, calendar_overrides: list[dict] | None, *, published_calendars=True) -> set[str]:
    market_id = market.replace("-", "_")
    rules = {
        entry["type"] for entry in calendar_overrides or []
        if isinstance(entry, dict) and isinstance(entry.get("type"), str)
        and isinstance(entry.get("markets_affected"), list) and market_id in entry["markets_affected"]
        and (first := valid_iso_date(entry.get("date_cst"))) and first <= observed
        and observed <= valid_iso_date(entry.get("end_date_cst", first))
    }
    if published_calendars and (day := valid_iso_date(observed)):
        session = date.fromisoformat(day)
        closures = JPX_CLOSED.get(session.year, ()) if market == "jp-stock" else MARKET_CLOSURES_2026.get(market, ())
        if session in closures:
            rules.add("full_holiday")
    return rules


def closing_quote_available(
    observed: str, market: str, cutoff: str, calendar_overrides: list[dict] | None = None,
    *,
    close_delay_minutes: int = 0,
    observed_closing_time: bool = False,
    published_calendars: bool = True,
) -> bool:
    """Check a dated daily bar against the local cash session and declared holidays."""
    try:
        day = date.fromisoformat(observed)
        iso_cut = cutoff[:-1] + "+00:00" if isinstance(cutoff, str) and cutoff.endswith("Z") else cutoff
        stamp = datetime.fromisoformat(iso_cut)
    except (TypeError, ValueError):
        return False
    if day.weekday() >= 5 and (market, day) not in SPECIAL_SESSIONS:
        return False

    session_rules = _session_types(observed, market, calendar_overrides, published_calendars=published_calendars)
    if session_rules & CLOSED_SESSION_TYPES:
        return False
    if cutoff == cutoff[:10]:
        return day <= stamp.date()
    beijing = ZoneInfo("Asia/Shanghai")
    zone_name, _ = CASH_QUOTE_SESSIONS[market]
    ordinary_close = regular_close_for_day(market, day)
    zone = ZoneInfo(zone_name)
    close = HALF_DAY_CLOSES.get(market, ordinary_close) if "half_day" in session_rules else ordinary_close
    cutoff_at = stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=beijing)
    # HKEX's auction ends at a random instant in the last two minutes of the window.
    # A timestamped official close can fall there. Date-only data wait until the window has ended.
    earliest_offset = 2 if market == "hk-stock" and observed_closing_time else 0
    return datetime.combine(day, close, zone) + timedelta(minutes=close_delay_minutes - earliest_offset) <= cutoff_at


def cash_bar_day_filter(
    calendar_overrides: list[dict] | None = None, *, london_cutoff: str | None = None, published_calendars: bool = True,
) -> Callable[[str, str], bool]:
    """Validate session dates once per market and date for a daily OHLCV batch."""
    @cache
    def allowed(market: str, day: str) -> bool:
        # The date-only cutoff checks session identity even if a feed updates its current
        # candle before that session's official close.
        cutoff = london_cutoff if market == "uk-stock" and london_cutoff else day
        return closing_quote_available(day, market, cutoff, calendar_overrides, published_calendars=published_calendars)

    return allowed


def _cash_intraday_available(
    row: dict, market: str, stamp: datetime, session_rules: set[str],
) -> bool:
    if market == "us-stock" and is_vix_index(row):
        # Cboe publishes VIX in its own index windows, independent of the equity cash session.
        return True
    zone, _ = CASH_QUOTE_SESSIONS[market]
    local_stamp = stamp.astimezone(ZoneInfo(zone))
    regular_close = regular_close_for_day(market, local_stamp.date())
    intraday_time = local_stamp.time()
    early_close = HALF_DAY_CLOSES.get(market) if "half_day" in session_rules else None
    opening = SPECIAL_SESSIONS.get((market, local_stamp.date()), (CASH_REGULAR_OPENS[market],))[0]
    if not opening <= intraday_time <= (early_close or regular_close):
        return False
    if early_close is None and market in MORNING_CLOSES:
        return not MORNING_CLOSES[market] < intraday_time < AFTERNOON_OPENS[market]
    return True


def _matches_gold_vix_live(row: dict, observed_at: datetime, gold_snapshot: dict | None) -> bool:
    """Gold validates Cboe windows. Cash-index rows may mirror the validated observation."""
    if not isinstance(gold_snapshot, dict):
        return False
    value = row.get("value")
    if value is None:
        value = row.get("close")
    gold_value = gold_snapshot.get("vix_live")
    stamp = gold_snapshot.get("vix_live_as_of")
    return (
        type(value) in (int, float) and type(gold_value) in (int, float)
        and 0 < value < float("inf") and value == gold_value
        and isinstance(stamp, str) and quote_timestamp(stamp, valid_iso_date(extract_iso_date(stamp))) == observed_at
    )


def snapshot_quote_timing(
    row: dict, market: str | None, cutoff: str, calendar_overrides: list[dict] | None,
    *, close_delay_minutes: int = 0, gold_snapshot: dict | None = None,
) -> tuple[str, str, str | None]:
    """Return the market date and display label, with a reason if timing cannot support the quote."""
    stamp = str(row.get("as_of") or "")
    raw_stamp_day = extract_iso_date(stamp)
    stamp_day = valid_iso_date(raw_stamp_day)
    observed_at = quote_timestamp(stamp, stamp_day)
    supplied_days = [row[key] for key in ("quote_date", "observation_date") if key in row and row[key] is not None]
    declared_day = supplied_days[0] if supplied_days else None
    observed_day = valid_iso_date(declared_day) or stamp_day
    cutoff_day = valid_iso_date(cutoff[:10])
    cutoff_at = quote_timestamp(cutoff, cutoff_day)
    enforce_cash_phase = (
        cutoff_at is not None and cutoff_at >= CASH_QUOTE_PHASE_CUTOVER and market in CASH_QUOTE_SESSIONS
    )
    kind = str(row.get("quote_status") or stamp)
    phase = _quote_phase(kind, cash_realtime=enforce_cash_phase)
    if phase == "盘口待核" and kind != stamp:
        phase = _quote_phase(stamp, cash_realtime=enforce_cash_phase)
    carried = row.get("stale") is True or bool(re.search(r"沿用|缓存", kind))
    status = "沿用报价" if carried else phase
    if (raw_stamp_day and not stamp_day) or any(not valid_iso_date(value) for value in supplied_days):
        return observed_day, status, "行情日期无效"
    if len(supplied_days) == 2 and supplied_days[0] != supplied_days[1]:
        return observed_day, status, "行情日期字段不一致"
    if observed_at is None and re.search(r"(?<![\d+-])\d{1,2}:\d{2}", stamp):
        return observed_day, status, "观察时间无效或缺少完整日期"
    if phase == "夜盘":
        if market in CASH_QUOTE_SESSIONS:
            return observed_day, status, "现金指数不得标为夜盘"
        if observed_at is None:
            return observed_day, status, "夜盘报价须记录有日期的观察时间"
    if market and phase == "盘中" and observed_at is None:
        return observed_day, status, "盘中报价须记录有日期的观察时间"

    if market and observed_at is not None:
        zone = ZoneInfo(CASH_QUOTE_SESSIONS[market][0])
        local_day = observed_at.astimezone(zone).date().isoformat()
        if declared_day is not None and declared_day != local_day:
            return observed_day, status, "行情交易日与观察时间不一致（按交易所当地时区核对）"
        observed_day = local_day
    if (cutoff_day and observed_day > cutoff_day) or (observed_at and cutoff_at and observed_at > cutoff_at):
        return observed_day, status, "行情晚于本刊截点"
    if market and observed_day and cutoff_at:
        day = date.fromisoformat(observed_day)
        session_rules = _session_types(observed_day, market, calendar_overrides)
        if (day.weekday() >= 5 and (market, day) not in SPECIAL_SESSIONS) or session_rules & CLOSED_SESSION_TYPES:
            return observed_day, status, "该日无此市场的现金交易"
        # Without a close label, a fresh timestamp cannot justify an off-session quote.
        check_intraday = phase == "盘中" or (enforce_cash_phase and phase == "盘口待核" and not carried)
        if check_intraday and observed_at is not None:
            if enforce_cash_phase and market == "us-stock" and is_vix_index(row):
                if not _matches_gold_vix_live(row, observed_at, gold_snapshot):
                    return observed_day, status, "现货 VIX 盘中值与时间须和已核验的黄金快照一致"
            elif not _cash_intraday_available(row, market, observed_at, session_rules):
                return observed_day, status, "该时点不在现金指数盘中发布窗口"
        check_at = observed_at or cutoff_at
        if phase == "午盘" and market in MORNING_CLOSES:
            zone = ZoneInfo(CASH_QUOTE_SESSIONS[market][0])
            if check_at < datetime.combine(day, MORNING_CLOSES[market], zone):
                return observed_day, status, "午盘收盘晚于记录时点或本刊截点"
        elif phase in {"官收", "收盘参考"} or (phase == "盘口待核" and (observed_at is None or carried)):
            if not closing_quote_available(observed_day, market, check_at.isoformat(), calendar_overrides,
                                           close_delay_minutes=close_delay_minutes,
                                           observed_closing_time=observed_at is not None and phase == "官收"):
                return observed_day, status, "日终收盘晚于记录时点或本刊截点"
    if status == "官收":
        # A final cash-session price from a distributor does not establish that
        # the direct issuer or exchange file has already been checked.
        try:
            host = urlsplit(str(row.get("source_url") or "")).hostname or ""
        except ValueError:
            host = ""
        if row.get("official_pending") is True or any(
            host == domain or host.endswith("." + domain)
            for domain in ("cnfin.com", "stockanalysis.com", "cnbc.com", "kabutan.jp")
        ):
            status = "收盘参考"
    return observed_day, status, None

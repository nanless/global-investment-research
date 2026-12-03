"""Replay dated global index forecasts and 80% five-session return intervals."""

from __future__ import annotations

import argparse
import io
import json
import math
from bisect import bisect_left
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from csv import DictReader
from datetime import date, datetime, timedelta, timezone
from functools import cache
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from statistics import fmean
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.cas import checked_object_bytes, compress_json_gz
    from . import market_observations as observations
    from .fetch_kline_data import (
        build_core_specs,
        cash_kline_market,
        parse_cnbc_harmony,
    )
    from .quote_sessions import (
        CASH_QUOTE_SESSIONS,
        INDEX_QUOTE_MARKETS,
        closing_quote_available,
        regular_close_for_day,
    )
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from gir_core.cas import checked_object_bytes, compress_json_gz
    import market_observations as observations
    from fetch_kline_data import build_core_specs, cash_kline_market, parse_cnbc_harmony
    from quote_sessions import (
        CASH_QUOTE_SESSIONS,
        INDEX_QUOTE_MARKETS,
        closing_quote_available,
        regular_close_for_day,
    )
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state/market_state.json")
CORE = Path("equity/state/klines/core.json")
REPORT = Path("equity/state/market_challenger.json")
REPORT_VERSIONS = REPORT.parent / "market_challenger_versions"
LEGACY_VERSION = "global-close-probability-range-v1"
VERSION = "global-close-probability-range-v2"
START = "2016-01-04"
LAUNCH = {
    "idx_sh000510": "2024-09-23",
    "idx_sh000688": "2020-07-23",
    "idx_bj899050": "2022-11-21",
    "idx_hkHSTECH": "2020-07-27",
}
CONTEXT = {"idx_VIX", "idx_HSAHP", "idx_sh000832"}
FEATURE_KEYS = ("idx_SPX", "idx_N225", "idx_KS11", "idx_VIX")
YAHOO = {
    "idx_sz399001": "399001.SZ",
    "idx_hkHSI": "^HSI",
    "idx_hkHSTECH": "HSTECH.HK",
    "idx_hkHSCEI": "^HSCE",
    "idx_HSCI": "^HSCI",
    "idx_SPX": "^GSPC",
    "idx_IXIC": "^IXIC",
    "idx_NDX": "^NDX",
    "idx_DJI": "^DJI",
    "idx_RUT": "IWM",
    "idx_SPXEW": "RSP",
    "idx_SOX": "^SOX",
    "idx_N225": "^N225",
    "idx_GDAXI": "^GDAXI",
    "idx_FCHI": "^FCHI",
    "idx_STOXX50E": "^STOXX50E",
    "idx_FTSE": "^FTSE",
    "idx_NSEI": "^NSEI",
    "idx_TWII": "^TWII",
    "idx_KS11": "^KS11",
}
# Only dates from these tickers enter the calendar. Their prices never stand in for a target.
CALENDAR_SYMBOLS = {
    "jp-stock": "1306.T",
    "de-stock": "EXS1.DE",
    "fr-stock": "MC.PA",
    "euro-stock": "^FCHI",
    "uk-stock": "^FTMC",
    "tw-stock": "2330.TW",
    "kr-stock": "005930.KS",
    "in-stock": "^NSEBANK",
}
HS_CODES = {
    "idx_hkHSI": "00001.00",
    "idx_hkHSTECH": "02083.00",
    "idx_HSCI": "00011.00",
    "idx_hkHSCEI": "00003.00",
}
VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
SPX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv"
UTC = timezone.utc  # noqa: UP017 - the system Python is 3.9


def specs():
    return [
        s
        for s in build_core_specs()
        if s.group in {"a_index", "hk_index", "us_index", "global_index"}
    ]


def venue(spec):
    if spec.id == "idx_VIX":
        return "us-stock"
    return cash_kline_market(spec) or INDEX_QUOTE_MARKETS[spec.id]


def encode(data):
    return (
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode()


def digest(data):
    return sha256(data).hexdigest()


def download(url):
    for attempt in range(2):
        try:
            with urlopen(
                Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"}),
                timeout=20,
            ) as res:
                return res.read()
        except (HTTPException, OSError):
            if attempt:
                raise


def yahoo(symbol, start, end):
    start_at = datetime.fromisoformat(start).replace(tzinfo=UTC) - timedelta(days=2)
    end_at = datetime.fromisoformat(end).replace(tzinfo=UTC) + timedelta(days=2)
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?"
        f"period1={int(start_at.timestamp())}&period2={int(end_at.timestamp())}&interval=1d"
    )
    data = json.loads(download(url))["chart"]["result"][0]
    meta = data["meta"]
    if meta["symbol"].upper() != symbol.upper() or meta["dataGranularity"] != "1d":
        raise ValueError(f"unexpected Yahoo instrument or frequency for {symbol}")
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    if len(data["timestamp"]) != len(data["indicators"]["quote"][0]["close"]):
        raise ValueError("date and close arrays differ in length")
    rows = (
        (datetime.fromtimestamp(t, zone).date().isoformat(), x)
        for t, x in zip(data["timestamp"], data["indicators"]["quote"][0]["close"])
        if x is not None
    )
    return observations.checked_history(rows, start, end), url


def cboe(symbol, start, end):
    url = VIX_URL if symbol == "VIX" else SPX_URL
    table = DictReader(io.StringIO(download(url).decode("utf-8-sig")))
    values = (
        (
            datetime.strptime(row["DATE"].strip(), "%m/%d/%Y").date().isoformat(),
            row.get("CLOSE") or row[symbol],
        )
        for row in table
    )
    return observations.checked_history(values, start, end), url


def primary(code, market, start, end):
    result = observations.fetch_series(market, code, start, end)
    return result["series"], result["source_url"]


def cnbc(symbol, start, end):
    url = "https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=" + quote(symbol)
    points = parse_cnbc_harmony(download(url).decode())
    rows = [(row[0], row[4]) for row in points]
    return observations.checked_history(rows, start, end), url


def basis(s):
    if s.id == "idx_HSAHP":
        return "恒生 AH 溢价比率指数，无货币单位，仅作参照"
    if s.id == "idx_GDAXI":
        return "EUR 德国 DAX 业绩指数收盘点位，指数内股息再投资"
    if s.id in {"idx_RUT", "idx_SPXEW"}:
        return f"USD {s.code} ETF 拆股可比收盘价，现金分配未再投资"
    if s.id in CONTEXT:
        return f"{s.currency} {s.name}公布点位，仅作参照"
    return f"{s.currency} {s.name}本地价格指数收盘点位，现金分红未再投资"


def tencent_year_url(symbol, first, last):
    return f"https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={symbol},day,{first},{last},640,qfq"


def tencent_shenzhen(symbol, start, end):
    # The provider caps responses at 640 records and may precede the requested start.
    values = []
    for year in range(int(start[:4]), int(end[:4]) + 1):
        first, last = max(start, f"{year}-01-01"), min(end, f"{year}-12-31")
        data = json.loads(download(tencent_year_url(symbol, first, last)))["data"][
            symbol
        ]
        rows = data.get("day") or data.get("qfqday") or []
        values.extend((r[0], r[2]) for r in rows if first <= r[0] <= last)
    return observations.checked_history(values, start, end), tencent_year_url(
        symbol, f"{end[:4]}-01-01", end
    )


def verify_prices(values, fallback, admitted):
    rows = [[d, round(float(x), 7)] for d, x in values if admitted(d)]
    remote = dict(rows)
    matched = [(v, remote[d]) for d, v in fallback[-30:] if d in remote]
    if (
        not rows
        or len(matched) < min(5, len(fallback))
        or any(abs(x / y - 1) > 0.005 for x, y in matched)
    ):
        raise ValueError("与近期同标的收盘相差超过 0.5% 或重合日期不足")
    suffix = [r for r in fallback if r[0] > rows[-1][0]]
    if suffix and (
        len(matched) < 5 or any(abs(x / y - 1) > 0.0001 for x, y in matched)
    ):
        raise ValueError("补接日线前的基准收盘不一致")
    return rows + suffix, suffix


def collect_target(s, core, state, previous=None):
    cutoff = state["as_of_cst"]
    market = venue(s)
    start, end = LAUNCH.get(s.id, START), cutoff[:10]
    exceptions = state.get("calendar_overrides") or []
    asof_instant = datetime.fromisoformat(cutoff).timestamp()
    admitted = lambda d: (
        start <= d <= end
        and available_at(d, market, s.id == "idx_VIX") <= asof_instant
        and closing_quote_available(
            d,
            market,
            cutoff,
            exceptions,
            close_delay_minutes=35 if s.id == "idx_VIX" else 20,
        )
    )
    # Revalidate archived candles against the report timestamp; foreign intraday candles may already exist.
    item = core.get(s.id, {})
    fallback = [[r[0], r[4]] for r in item.get("bars", []) if admitted(r[0])]
    routes = []
    if s.group == "a_index":
        routes.append(("中证指数", lambda: primary(s.code, "a_share", start, end)))
    if s.id in ("idx_SPX", "idx_VIX"):
        routes.append(("Cboe", lambda: cboe(s.code, start, end)))
    if s.id in YAHOO:
        routes.append(
            ("Yahoo Finance 行情分发", lambda: yahoo(YAHOO[s.id], start, end))
        )
    if s.id in {"idx_sz399001", "idx_sz399006"}:
        routes.append(
            ("腾讯分年日行情", lambda: tencent_shenzhen(s.provider_symbol, start, end))
        )
    if s.id in HS_CODES:
        routes.append(
            ("恒生指数公司", lambda: primary(HS_CODES[s.id], "hk_stock", start, end))
        )
    if s.kind == "cnbc_harmony":
        routes.append(("CNBC 行情分发", lambda: cnbc(s.provider_symbol, start, end)))
    found = fallback
    provider = item.get("provider", "")
    url = f"{CORE.as_posix()}#{s.id}"
    issues = []
    for name, fetch in routes:
        try:
            rows, link = fetch()
            rows, suffix = verify_prices(rows, fallback, admitted)
            if len(rows) <= len(found):
                issues.append(f"{name}可用日数 {len(rows)}")
                continue
            found, provider, url = rows, name, link
            if suffix:
                issues.append(
                    f"{suffix[0][0]}起由本地 {item.get('provider')} 日线补接，重合点位相差不超过万分之一"
                )
            break
        except (
            HTTPException,
            OSError,
            TypeError,
            KeyError,
            IndexError,
            ValueError,
            UnicodeError,
        ) as exc:
            issues.append(f"{name}路线未通过核验（{type(exc).__name__}）")
    if previous and len(previous["series"]) > len(found):
        try:
            rows, suffix = verify_prices(previous["series"], fallback, admitted)
            if len(rows) > len(found) and (not found or rows[-1][0] >= found[-1][0]):
                found, provider, url = rows, previous["provider"], previous["url"]
                issues.append("保留上期已核实的较长历史，本期与本地日线复核")
                if suffix:
                    issues.append(
                        f"{suffix[0][0]}起由本地 {item.get('provider')} 日线补接"
                    )
        except ValueError:
            issues.append("上期历史与本地重合行情不一致")
    return s.id, {
        "id": s.id,
        "name": s.name,
        "market": market,
        "basis": basis(s),
        "url": url,
        "provider": provider,
        "issues": issues,
        "series": found,
    }


def collect_calendar(market, cutoff):
    try:
        rows, url = yahoo(CALENDAR_SYMBOLS[market], START, cutoff[:10])
        dates = [
            d
            for d, _ in rows
            if closing_quote_available(d, market, cutoff, close_delay_minutes=20)
        ]
        return market, {"url": url, "days": dates}
    except (HTTPException, OSError, TypeError, KeyError, IndexError, ValueError):
        return market, {"url": "", "days": []}


def collect(state, core, previous=None):
    with ThreadPoolExecutor(max_workers=4) as pool:
        targets = dict(
            pool.map(
                lambda s: collect_target(
                    s,
                    core["series"],
                    state,
                    (previous or {}).get("targets", {}).get(s.id),
                ),
                specs(),
            )
        )
        calendars = dict(
            pool.map(
                lambda m: collect_calendar(m, state["as_of_cst"]), CALENDAR_SYMBOLS
            )
        )
    for market, old in (previous or {}).get("calendars", {}).items():
        new = calendars.get(market)
        if new is not None and old["days"]:
            retained = [
                d
                for d in old["days"]
                if closing_quote_available(
                    d, market, state["as_of_cst"], close_delay_minutes=20
                )
            ]
            new["days"] = sorted(set(new["days"]) | set(retained))
            if not new["url"]:
                new["url"] = old["url"]
    return {"targets": targets, "calendars": calendars}


def calendar_days(inputs):
    result = defaultdict(set)
    for row in inputs["targets"].values():
        # Volatility, cross-listing premia and convertible bonds have separate fixing schedules.
        if row["id"] not in CONTEXT:
            result[row["market"]].update(d for d, _ in row["series"])
    for market, calendar in inputs["calendars"].items():
        result[market].update(calendar["days"])
    return {market: sorted(days) for market, days in result.items()}


def dated_prices(row, calendars):
    values = dict(row["series"])
    if not values:
        return [], []
    first = min(values)
    days = sorted(
        d for d in set(calendars.get(row["market"], [])) | values.keys() if d >= first
    )
    return days, [values.get(d) for d in days]


@cache
def available_at(day, market, vix=False):
    zone_name, _ = CASH_QUOTE_SESSIONS[market]
    day_obj = date.fromisoformat(day)
    close = regular_close_for_day(market, day_obj)
    # Historic early closes stay behind the ordinary close as a conservative reconstruction.
    close_local = datetime.combine(day_obj, close, ZoneInfo(zone_name))
    return (close_local + timedelta(minutes=35 if vix else 20)).timestamp()


def foreign_tape(inputs, calendars):
    tapes = {}
    for key in FEATURE_KEYS:
        row = inputs["targets"].get(key)
        if not row:
            continue
        days, levels = dated_prices(row, calendars)
        observed, values = [], []
        for i, close in enumerate(levels):
            observed.append(available_at(days[i], row["market"], key == "idx_VIX"))
            val = None
            if key == "idx_VIX":
                window = levels[i - 20 : i] if i >= 20 else []
                if close is not None and window and None not in window:
                    val = int(close > fmean(window))
            elif i and close is not None and levels[i - 1] is not None:
                val = int(close > levels[i - 1])
            values.append(val)
        tapes[key] = (observed, days, values)
    return tapes


def external_features(instant, key, tapes):
    result = {}
    for symbol, (timestamps, dates, states) in tapes.items():
        if key == symbol:
            continue
        i = bisect_left(timestamps, instant) - 1
        if i >= 0 and instant - timestamps[i] <= 7 * 86400 and states[i] is not None:
            result[symbol] = (states[i], dates[i])
    return result


def pct_change(x, previous):
    return (x / previous - 1) * 100


def rounded(x, decimals=4):
    return round(x, decimals) if x is not None else None


def quantile(sorted_x, p):
    ix = (len(sorted_x) - 1) * p
    lo = int(ix)
    frac = ix - lo
    return sorted_x[lo] + frac * (
        sorted_x[min(lo + 1, len(sorted_x) - 1)] - sorted_x[lo]
    )


def interval_score(interval, y):
    lo, hi = interval
    return hi - lo + 10 * (max(lo - y, 0) + max(y - hi, 0))


def calibration_range(past, sigma, i):
    # Same 252 historical origins and realised five-day changes for both models.
    eligible = [(y, scaled) for end, y, scaled in past if i - 252 < end <= i]
    if len(eligible) < 100 or sigma is None:
        return None
    changes, scaled = map(sorted, zip(*eligible))
    unscaled = tuple(quantile(changes, q) for q in (0.1, 0.9))
    adaptive = tuple(sigma * quantile(scaled, q) for q in (0.1, 0.9))
    return adaptive, unscaled


def forecast_path(row, calendars, tapes, *, clamp_probs=True):
    """At origin i use only levels through i and targets already settled at i."""
    from collections import deque

    dates, closes = dated_prices(row, calendars)
    runs, vols, rets, past = [], [], [], deque(maxlen=252)
    direction, risk, counts = [], [], defaultdict(lambda: [0, 0])
    wins, total = 0, 0
    previous_features = None
    current = {}
    last_valid = max((i for i, x in enumerate(closes) if x is not None), default=-1)
    for i, close in enumerate(closes):
        run = (runs[-1] + 1 if runs else 1) if close is not None else 0
        runs.append(run)
        daily = pct_change(close, closes[i - 1]) if run >= 2 else None
        rets.append(daily)
        sigma = rms22 = None
        if run >= 23:
            rms22 = math.sqrt(fmean(x * x for x in rets[-22:]))
            rms5 = math.sqrt(fmean(x * x for x in rets[-5:]))
            sigma = math.sqrt(5 * (0.5 * rms22 * rms22 + 0.5 * rms5 * rms5))
            if sigma <= 1e-10:
                sigma = None
        vols.append(sigma)
        if run >= 2 and previous_features is not None:
            label = int(daily > 1e-10)
            total += 1
            wins += label
            for name, state in previous_features.items():
                pair = counts[name, state]
                pair[0] += label
                pair[1] += 1
        previous_features = None
        if run >= 6 and vols[i - 5] is not None and (not clamp_probs or vols[i - 5] > 1e-12):
            realized = pct_change(close, closes[i - 5])
            past.append((i, realized, realized / vols[i - 5]))
        if run < 21:
            continue
        trend = int(pct_change(close, closes[i - 20]) > 1e-10)
        domestic = {"trend20": trend, "last1": int(daily > 1e-10)}
        if sigma is not None:
            domestic["volatility"] = int(rms5 > rms22)
        abroad = external_features(
            available_at(dates[i], row["market"]), row["id"], tapes
        )
        features = {**domestic, **{key: pair[0] for key, pair in abroad.items()}}
        previous_features = features
        baseline = (wins + 1) / (total + 2)
        w, n = counts["trend20", trend]
        old = (w + 1) / (n + 2) if n >= 15 else baseline

        def estimate(group, historical_frequency):
            adjustments = [
                (counts[k, v][0] - counts[k, v][1] * historical_frequency)
                / (counts[k, v][1] + 80)
                for k, v in group.items()
            ]
            raw_prob = (
                historical_frequency + fmean(adjustments)
                if adjustments
                else historical_frequency
            )
            return min(1.0, max(0.0, raw_prob)) if clamp_probs else raw_prob

        local, new = estimate(domestic, baseline), estimate(features, baseline)
        if total >= 60 and i + 1 < len(dates) and closes[i + 1] is not None:
            y = int(pct_change(closes[i + 1], close) > 1e-10)
            direction.append((dates[i], y, new, old, baseline, local))
        evaluate_risk = (
            i % 5 == 0 and i + 5 < len(dates) and None not in closes[i + 1 : i + 6]
        )
        intervals = (
            calibration_range(past, sigma, i)
            if evaluate_risk or i == last_valid
            else None
        )
        if evaluate_risk and intervals:
            risk.append((dates[i], pct_change(closes[i + 5], close), *intervals))
        if i == last_valid:
            peak_window = closes[max(0, i - 251) : i + 1]
            current = {
                "close": close,
                "as_of": dates[i],
                "return_20d_pct": rounded(pct_change(close, closes[i - 20])),
                "drawdown_252d_pct": rounded(pct_change(close, max(peak_window)))
                if len(peak_window) == 252 and None not in peak_window
                else None,
                "annual_vol_22d_pct": rounded(rms22 * math.sqrt(252))
                if rms22 is not None
                else None,
                "up_probability": rounded(new, 8) if total >= 60 else None,
                "legacy_probability": rounded(old, 8),
                "baseline_probability": rounded(baseline, 8),
                "matured_training": total,
                "observed_external": {
                    k: {"binary_state": v, "date": d} for k, (v, d) in abroad.items()
                },
                "adaptive_5d_range_pct": [rounded(x) for x in intervals[0]]
                if intervals
                else None,
                "baseline_5d_range_pct": [rounded(x) for x in intervals[1]]
                if intervals
                else None,
            }
    return direction, risk, current


def paired(deltas, *, handle_degenerate=True):
    """One-sided normal approximation for paired loss gain with Bartlett autocovariance."""
    n = len(deltas)
    half = n // 2
    mean = fmean(deltas) if n else None
    result = {
        "gain": rounded(mean, 8),
        "early_gain": rounded(fmean(deltas[:half]), 8) if half else None,
        "late_gain": rounded(fmean(deltas[half:]), 8) if half else None,
        "p_one_sided": None,
    }
    if n < 80:
        return result
    centered = [x - mean for x in deltas]
    s2 = math.fsum(v * v for v in centered) / n
    var = s2
    for lag in range(1, 11):
        cov = math.fsum(centered[i] * centered[i - lag] for i in range(lag, n)) / n
        var += 2 * (1 - lag / 11) * cov
    if var > 1e-18:
        result["p_one_sided"] = round(0.5 * math.erfc(mean / math.sqrt(2 * var / n)), 12)
    elif handle_degenerate:
        if s2 > 1e-18:
            result["p_one_sided"] = round(
                0.5 * math.erfc(mean / math.sqrt(2 * s2 / n)), 12
            )
        elif abs(mean) > 1e-18:
            result["p_one_sided"] = 0.0 if mean > 0 else 1.0
    return result


def improvement(current, baseline):
    return rounded(100 * (1 - current / baseline)) if baseline else None


def direction_metrics(records, *, handle_degenerate=True):
    losses = [[(prob - r[1]) ** 2 for prob in r[2:]] for r in records]
    values = [fmean(col) for col in zip(*losses)] if losses else [None] * 4
    new, old, base, local = values

    def hit(idx):
        return (
            rounded(100 * fmean((r[idx] >= 0.5) == bool(r[1]) for r in records))
            if records
            else None
        )

    return {
        "n": len(records),
        "first_origin": records[0][0] if records else None,
        "last_origin": records[-1][0] if records else None,
        "new_brier": rounded(new, 8),
        "old_brier": rounded(old, 8),
        "baseline_brier": rounded(base, 8),
        "neutral_probability": 0.5,
        "neutral_brier": 0.25 if records else None,
        "skill_vs_neutral_pct": improvement(new, 0.25) if records else None,
        "vs_neutral": paired(
            [0.25 - v for v, _, _, _ in losses], handle_degenerate=handle_degenerate
        ),
        "local_only_brier": rounded(local, 8),
        "hit_pct": hit(2),
        "old_hit_pct": hit(3),
        "baseline_hit_pct": hit(4),
        "skill_vs_old_pct": improvement(new, old),
        "skill_vs_baseline_pct": improvement(new, base),
        "vs_old": paired(
            [o - v for v, o, _, _ in losses], handle_degenerate=handle_degenerate
        ),
        "vs_baseline": paired(
            [b - v for v, _, b, _ in losses], handle_degenerate=handle_degenerate
        ),
    }


def risk_metrics(records, *, handle_degenerate=True):
    score = [interval_score(a, y) for _, y, a, b in records]
    base = [interval_score(b, y) for _, y, a, b in records]
    mean, old = (fmean(score), fmean(base)) if records else (None, None)

    def covered(idx):
        return (
            rounded(100 * fmean(r[idx][0] <= r[1] <= r[idx][1] for r in records))
            if records
            else None
        )

    return {
        "n": len(records),
        "first_origin": records[0][0] if records else None,
        "last_origin": records[-1][0] if records else None,
        "coverage_pct": covered(2),
        "baseline_coverage_pct": covered(3),
        "interval_score": rounded(mean, 6),
        "baseline_interval_score": rounded(old, 6),
        "skill_pct": improvement(mean, old),
        "vs_baseline": paired(
            [b - v for v, b in zip(score, base)], handle_degenerate=handle_degenerate
        ),
    }


def holm(rows, section, against):
    family = sorted(
        (
            row[section][against]["p_one_sided"]
            if row[section][against]["p_one_sided"] is not None
            else 1.0,
            i,
        )
        for i, row in enumerate(rows)
    )
    previous = 0.0
    for rank, (p, i) in enumerate(family):
        previous = max(previous, min(1.0, (len(family) - rank) * p))
        rows[i][section][against]["p_holm"] = rounded(previous, 8)


def supported(comparison):
    return (
        comparison["p_holm"] < 0.05
        and comparison["early_gain"] is not None
        and min(comparison["early_gain"], comparison["late_gain"]) > 0
    )


METHOD = {
    "direction": "每个收盘日判断下一个当地交易日能否收得更高。平盘记为未上涨。先取本市场当时已经结算的上涨频率，再按上日涨跌、20 日趋势、近 5 日与 22 日波动大小，以及海外最近可用的涨跌或波动状态分别估计。每个状态加入相当于 80 次历史频率的权重，最后等权平均。至少积累 60 个已知结果才计分。",
    "reference": "同一组日期比较新方法、旧方法、历史上涨频率和固定 50% 四种概率。固定报一半的布里尔分数恒为 0.25。原方法按 20 日趋势分组，某一组积满 15 次后使用该组频率。简单基准采用所有已结算日期的上涨频率。两种频率均加一平滑。概率按布里尔分数评估，分数越低越好。另算只用本市场信息的分数。",
    "range": "另算从收盘到第 5 个当地交易日收盘的涨跌幅区间。当前波动取近 5 日和近 22 日每日涨跌幅平方均值的等权平均，再开方并乘以根号 5。用过去 252 个交易日内已经结算的五日涨跌幅，除以各起点的波动，再取第 10 和第 90 百分位。简单基准直接取同一批涨跌幅的两个百分位。至少有 100 个可比结果才给区间。",
    "test": "五日检验每隔五个交易日取一次，结算窗口互不重叠。区间分数包含区间宽度和超出边界的幅度，越低越好。每个标的按同一起点、同一结果成对比较。单侧检验用 10 阶 Bartlett 自相关修正，并在全部股指中按 Holm 法校正同一类比较。至少 80 次、校正后 p 小于 0.05 且前后半段都改善才通过。区间还须覆盖 75% 至 85% 的实际结果。",
    "clock": "采用交易所当地日期和时区，等常规收盘 20 分钟；VIX 再多等 15 分钟。海外数据采用早于目标时刻且七天内可得的最近完整收盘。同刻收盘使用上一次资料。部分交易日提前闭市时继续等常规收盘，避免提前引用。常规工作日样本未覆盖个别市场的周末特别交易。",
    "scope": "截至当班已结束的各地收盘，价格采用本币。跨市场比较的是涨跌状态，未换算汇率。历史行情为事后下载版本，可能已经修订。这里的样本外指训练只用早于预测和已经结算的结果，事后设计的规则仍须在今后真实登记的新预测中复验。",
}
SOURCES = [
    {
        "name": "国际市场先后收盘与信息传递",
        "url": "https://onlinelibrary.wiley.com/doi/abs/10.1111/jofi.12041",
        "use": "论文研究月度市场回报。这里只据此提出跨市场假设，日频效果另行实测。",
    },
    {
        "name": "Goyal、Welch 和 Zafirov 的股票溢价样本外复查",
        "url": "https://doi.org/10.1093/rfs/hhae044",
        "use": "保留历史频率等简单对照，并单列比较失利的市场。论文的收益溢价目标和本研究的日方向不同。",
    },
    {
        "name": "Corsi 的多周期波动率研究",
        "url": "https://doi.org/10.1093/jjfinec/nbp001",
        "use": "检验短期及较长波动是否能改善风险范围。这里使用日收盘估计，权重事先固定。",
    },
    {
        "name": "Gneiting 和 Raftery 的概率与区间评分",
        "url": "https://sites.stat.washington.edu/raftery/Research/PDF/Gneiting2007jasa.pdf",
        "use": "次日概率与五日区间分开评价，区间分数同时计算宽度与超界程度。",
    },
    {
        "name": "Cboe 波动率指数历史说明",
        "url": "https://www.cboe.com/tradable_products/vix/vix_historical_data",
        "use": "VIX 表示市场对美股波动的定价，模型只使用已公布的收盘和过去 20 天的比较。",
    },
    {
        "name": "港交所沪深港通披露安排",
        "url": "https://www.hkex.com.hk/News/Market-Communications/2024/2404122news?sc_lang=en",
        "use": "跨境交易数据披露有制度变化，北向交易成交额与净流入须分别核对。",
    },
    {
        "name": "上交所科创 50 上线日期",
        "url": "https://english.sse.com.cn/news/newsrelease/c/5135800.shtml",
        "use": "只采用正式发布后的实盘记录。",
    },
    {
        "name": "上交所中证 A500 上线说明",
        "url": "https://english.sse.com.cn/news/newsrelease/voice/c/c_20240923_10762281.shtml",
        "use": "中证 A500 从正式发布日开始计算。",
    },
    {
        "name": "北交所发布北证 50 历史数据与正式上线日期",
        "url": "https://www.bse.cn/important_news/200013826.html",
        "use": "剔除正式上线前回补的点位。",
    },
    {
        "name": "恒生科技指数历史口径",
        "url": "https://www1.hkexnews.hk/listedco/listconews/sehk/2025/0306/2025030601406.pdf",
        "use": "截去正式推出前的回填数据。",
    },
    {
        "name": "德国 DAX 指数计算规则",
        "url": "https://www.stoxx.com/document/News/2024/July/DAX%20Equity%20Index%20Calculation%20Guide_V1.3.pdf",
        "use": "区分价格指数与股息再投资的业绩指数。",
    },
]
LIMITS = [
    "观察的是当期收盘与未来收盘的差异。交易者在收盘后看到消息，通常只能在下一次交易时成交。这里没有把判断命中率换算成策略收益。",
    "国内政策、汇金等机构实际买卖、未证实的传言、估值和盈利预期修订缺少连续且逐日可追溯的发布时间。这些因素留作当班证据核对。",
    "港股还受南向资金、港元利率、人民币及配售影响；美股还受实际利率、盈利预期、期权对冲和指数集中度影响。当前检验还缺少这些因素在各历史时点可知的完整数据。",
    "日本汇率和央行政策、韩国及台湾芯片出口、欧洲能源价格、印度本地资金与油价各有影响。海外收盘和波动仅覆盖其中一部分。",
    "交易日按同市场多个证券或指数共同观察到的日期合并。某日只要有同行情记录，该日缺失的目标即留空。若全市场数据源同时漏报，仍可能漏认该日。各市场采用现存的指数名单，结果不代表历年所有指数。",
]


CLOCK_SOURCES = {
    "a-share": (
        "https://english.sse.com.cn/access/stockconnect/settlement/",
        "沪深收市集合竞价到当地 15:00。",
    ),
    "hk-stock": (
        "https://www.hkex.com.hk/Global/Exchange/FAQ/Securities-Market?sc_lang=en",
        "港股收市竞价通常于 16:08 至 16:10 随机结束。",
    ),
    "us-stock": (
        "https://www.nyse.com/trade/hours-calendars",
        "美国现金股票常规收盘为美东 16:00；遇已列明的提早收盘日，再注明当地实际收盘。",
    ),
    "jp-stock": (
        "https://www.jpx.co.jp/english/equities/trading/domestic/01.html",
        "东京现行下午收市为 15:30。历史时段统一等至该时刻。",
    ),
    "kr-stock": (
        "https://global.krx.co.kr/contents/GLB/06/0602/0602020204/GLB0602020204T1.jsp",
        "韩国常规时段至首尔 15:30。",
    ),
    "tw-stock": (
        "https://www.twse.com.tw/en/products/system/trading.html",
        "台湾集中市场常规收盘为台北 13:30，个别证券可能延后撮合。",
    ),
    "in-stock": (
        "https://betanseapi.nseindia.com/static/market-data/market-timings",
        "印度通常于当地 15:30 结束正常交易。",
    ),
    "de-stock": (
        "https://stoxx.com/index/dax/",
        "按 DAX 指数分发窗口核对，模型等至柏林 18:20。",
    ),
    "euro-stock": (
        "https://stoxx.com/index/sx5E/",
        "欧元区斯托克 50 的分发窗口至中欧当地 18:00。",
    ),
    "fr-stock": (
        "https://live.euronext.com/en/popout-page/getIntradayPrice/FR0003500008-XPAR",
        "泛欧交易所列示 CAC 40 日终参考指数至巴黎 18:05 左右。",
    ),
    "uk-stock": (
        "https://www.lseg.com/content/dam/ftse-russell/en_us/documents/ground-rules/ftse-uk-index-series-ground-rules.pdf",
        "富时英国规则列示 16:30 指数收盘，采用伦敦交易所官方收盘价。模型从 16:35 再等 20 分钟。",
    ),
}


CLOCK_SOURCES_V2 = {
    **CLOCK_SOURCES,
    "kr-stock": (
        "https://www.fsc.go.kr/eng/pr010101/83967",
        "韩国交易所常规收盘为首尔 15:30；Nextrade 替代交易系统另设 08:00–20:00 时段。",
    ),
    "in-stock": (
        "https://www.nseindia.com/static/products-services/closing-auction-session",
        "印度常规交易至当地 15:30；2026-12-07 起收盘竞价延长至 15:40。",
    ),
}


def market_clock(market, day, cutoff, rules, is_vix=False, *, is_legacy=False):
    zone = ZoneInfo(CASH_QUOTE_SESSIONS[market][0])
    when = datetime.fromisoformat(cutoff).astimezone(zone)
    url, note = (CLOCK_SOURCES if is_legacy else CLOCK_SOURCES_V2)[market]
    result = {
        "timezone": str(zone),
        "cutoff_local": when.isoformat(),
        "observation_day_local": day,
        "session_source_url": url,
        "session_note": note,
        "quote_type": "交易日收盘日线，观测日按交易地计算",
    }
    if day:
        result["model_available_after_local"] = datetime.fromtimestamp(
            available_at(day, market, is_vix), zone
        ).isoformat()
    if is_vix:
        result["session_note"] = (
            "VIX 依 Cboe 指数公布时段判断，常规日等至美东 16:35 后使用。"
        )
        result["session_source_url"] = (
            "https://www.cboe.com/tradable_products/vix/vix_historical_data"
        )
    for rule in rules:
        if (
            rule.get("date_cst") == day
            and market.replace("-", "_") in rule.get("markets_affected", [])
            and rule["type"] == "half_day"
        ):
            result["session_type"] = "交易所提前收市"
            result["exception_source_url"] = rule.get("source_url")
            if market == "us-stock" and not is_vix:
                official = rule.get("session_closes_cst", {}).get("us_equities_regular")
                if official:
                    result["actual_regular_close_local"] = (
                        datetime.fromisoformat(official).astimezone(zone).isoformat()
                    )
    return result


def describe(inputs, cutoff, captured, manifest, rules=(), *, method_version=VERSION):
    is_legacy = method_version == LEGACY_VERSION
    calendars = calendar_days(inputs)
    tapes = foreign_tape(inputs, calendars)
    rows, context = [], []
    for row in inputs["targets"].values():
        key = row["id"]
        records = row["series"]
        as_of = records[-1][0] if records else None
        overview = {
            "id": key,
            "market": row["market"],
            "name": row["name"],
            "price_basis": row["basis"],
            "as_of": as_of,
            "n_history": len(records),
            "first_session": records[0][0] if records else None,
            "quote_clock": market_clock(
                row["market"],
                as_of,
                cutoff,
                rules,
                key == "idx_VIX",
                is_legacy=is_legacy,
            ),
            "provider": row["provider"],
            "source_url": row["url"],
            "source_notes": row["issues"],
        }
        if row["provider"] == "腾讯分年日行情" and records:
            symbol = key.removeprefix("idx_")
            overview["request_urls"] = [
                tencent_year_url(
                    symbol,
                    max(START, f"{year}-01-01"),
                    min(cutoff[:10], f"{year}-12-31"),
                )
                for year in range(int(records[0][0][:4]), int(cutoff[:4]) + 1)
            ]
        if key in CONTEXT:
            context.append({**overview, "close": records[-1][1] if records else None})
            continue
        dates, levels = dated_prices(row, calendars)
        external_calendar = inputs["calendars"].get(row["market"], {})
        overview.update(
            {
                "missing_sessions": levels.count(None),
                "latest_market_session": dates[-1] if dates else None,
                "calendar_source": external_calendar.get("url")
                or "同市场现有股指的交易日并集",
            }
        )
        one, five, current = forecast_path(
            row, calendars, tapes, clamp_probs=not is_legacy
        )
        if not current:
            current = {
                "close": records[-1][1] if records else None,
                "as_of": as_of,
                "up_probability": None,
            }
        rows.append(
            {
                **overview,
                "current": current,
                "direction": direction_metrics(one, handle_degenerate=not is_legacy),
                "risk": risk_metrics(five, handle_degenerate=not is_legacy),
            }
        )
    for section, against in (
        ("direction", "vs_neutral"),
        ("direction", "vs_old"),
        ("direction", "vs_baseline"),
        ("risk", "vs_baseline"),
    ):
        holm(rows, section, against)
    for row in rows:
        d, r, current = row["direction"], row["risk"], row["current"]
        good = all(supported(d[key]) for key in ("vs_old", "vs_baseline", "vs_neutral"))
        risk_good = supported(r["vs_baseline"]) and 75 <= (r["coverage_pct"] or 0) <= 85
        d["evidence"] = "历史检验通过，等待前瞻" if good else "仅作跟踪"
        r["evidence"] = "历史检验通过，等待前瞻" if risk_good else "沿用历史区间"
        row["status"] = (
            "缺少最近交易日"
            if row["as_of"] != row["latest_market_session"]
            else "历史不足"
            if current.get("up_probability") is None
            else "已核对收盘"
        )
        current["signal_status"] = (
            d["evidence"] if row["status"] == "已核对收盘" else row["status"]
        )
        current["next_5d_range_pct"] = current.get(
            "adaptive_5d_range_pct" if risk_good else "baseline_5d_range_pct"
        )
    for row in rows:
        day = row["as_of"]
        if not day:
            continue
        peers = [
            peer
            for peer in inputs["targets"].values()
            if peer["market"] == row["market"]
            and peer["id"] != row["id"]
            and peer["id"] not in CONTEXT
        ]
        grid = calendars[row["market"]]
        position = bisect_left(grid, day)
        if position == 0:
            continue
        day_before = grid[position - 1]
        changes = []
        for peer in peers:
            values = dict(peer["series"])
            if day in values and day_before in values:
                changes.append(pct_change(values[day], values[day_before]))
        row["current"]["peer_breadth"] = {
            "as_of": day,
            "peers_available": len(changes),
            "total_peers": len(peers),
            "up": sum(x > 0 for x in changes),
            "down": sum(x < 0 for x in changes),
            "flat": sum(x == 0 for x in changes),
            "basis": "本市场其余基准指数或 ETF，一项算一票，成份会有重复。",
        }
    return {
        "method_version": method_version,
        "calendar_rules_sha256": digest(encode(list(rules))),
        "cutoff": cutoff,
        "captured_at": captured,
        "inputs_sha256": digest(encode(inputs)),
        "input_parts": manifest,
        "method": METHOD,
        "sources": SOURCES,
        "limits": LIMITS,
        "context": context,
        "rows": rows,
    }


def split_inputs(inputs):
    # Reuse unchanged years across editions. Old, date-stamped forecasts can still find the exact bytes.
    groups = defaultdict(lambda: {"targets": {}, "calendars": {}})
    metadata = {"targets": {}, "calendars": {}}
    for kind, series_key in (("targets", "series"), ("calendars", "days")):
        for key, row in inputs[kind].items():
            metadata[kind][key] = {k: v for k, v in row.items() if k != series_key}
            for item in row[series_key]:
                year = item[0][:4] if kind == "targets" else item[:4]
                groups[year][kind].setdefault(key, []).append(item)
    parts = {"meta": metadata, **dict(sorted(groups.items()))}
    files = {label: encode(part) for label, part in parts.items()}
    return {key: digest(raw) for key, raw in files.items()}, files


def part_path(root, signature):
    if len(signature) != 64 or any(c not in "0123456789abcdef" for c in signature):
        raise ValueError("行情分片摘要格式有误")
    return root / "equity/state/market_challenger_inputs" / (signature + ".json")


def _report_received(report):
    stamp = datetime.fromisoformat(report["captured_at"])
    cutoff = datetime.fromisoformat(report["cutoff"])
    if stamp.utcoffset() is None or cutoff.utcoffset() is None or cutoff > stamp:
        raise ValueError("历史行情收件时刻无效")
    return stamp


def report_version_path(root, report, raw):
    key = _report_received(report).astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return root / REPORT_VERSIONS / key / (digest(raw) + ".json.gz")


def select_report(root, known_at, *, min_year=2016):
    """Select the latest market-history report actually received before the model cutoff."""
    end = datetime.fromisoformat(known_at) if isinstance(known_at, str) else known_at
    if end is None or end.utcoffset() is None:
        return None
    def candidate(path, *, archived=False):
        try:
            raw = checked_object_bytes(path) if archived else path.read_bytes()
            report = json.loads(raw)
            received = _report_received(report)
            if received > end or (archived and report_version_path(root, report, raw) != path):
                return None
            paths = [part_path(root, signature) for year, signature in report["input_parts"].items()
                     if year.isdigit() and int(year) >= min_year]
            if not paths or any(not isinstance(json.loads(checked_object_bytes(part)).get("targets"), dict)
                                 for part in paths):
                return None
            return received, path, report
        except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
            return None

    active = candidate(root / REPORT)
    limit = end.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for folder in sorted((root / REPORT_VERSIONS).glob("*"), reverse=True):
        if not folder.is_dir() or folder.name > limit:
            continue
        for path in sorted(folder.glob("*.json.gz"), reverse=True):
            saved = candidate(path, archived=True)
            if saved:
                return (saved if active is None or saved[0] >= active[0] else active)[1:]
    return active[1:] if active else None


def capture_current_report_candidate(closure, known_at=None):
    """Retain the active candidate bytes while keeping malformed data out of replay."""
    path = closure.root / REPORT
    if path.is_file():
        try:
            report = closure.read(path)
            if known_at is not None:
                stop = datetime.fromisoformat(known_at) if isinstance(known_at, str) else known_at
                if _report_received(report) > stop:
                    return {}
        except (ValueError, TypeError, KeyError, AttributeError):
            return {}
        if isinstance(report, dict) and isinstance(report.get("input_parts"), dict):
            return report
    return {}


def capture_selected_report(closure, known_at, *, min_year=2016):
    """Record the actual time-eligible report and yearly observations for replay."""
    selected = select_report(closure.root, known_at, min_year=min_year)
    if selected is None:
        return
    path, report = selected
    if path.name.endswith(".gz"):
        closure.source_file(path)
        provenance = path.parent / "provenance.json"
        if provenance.is_file():
            meta = closure.read(provenance)
            if meta["capture_time"] != report["captured_at"] or meta["source_sha256"] != path.name.split(".")[0]:
                raise ValueError("历史行情原件来历与摘要不符")
    else:
        closure.read(path)
    for year, signature in report["input_parts"].items():
        if year.isdigit() and int(year) >= min_year:
            parent = part_path(closure.root, signature).parent
            closure.source(parent, signature, allow_gzip=False)


def read_inputs(root, report):
    def read(signature):
        raw = part_path(root, signature).read_bytes()
        if digest(raw) != signature:
            raise ValueError("历史行情与保留的分片摘要不符")
        return json.loads(raw)

    parts = report["input_parts"]
    meta = read(parts["meta"])
    for key, row in meta["targets"].items():
        row["series"] = []
    for key, row in meta["calendars"].items():
        row["days"] = []
    for year in sorted(k for k in parts if k != "meta"):
        data = read(parts[year])
        for kind, group in (("targets", "series"), ("calendars", "days")):
            for key, values in data[kind].items():
                meta[kind][key][group].extend(values)
    if digest(encode(meta)) != report["inputs_sha256"]:
        raise ValueError("行情总摘要不符")
    return meta


def install(root, inputs, state_raw, core_raw, *, captured=None):
    manifest, files = split_inputs(inputs)
    stamp = captured or datetime.now(UTC).isoformat(timespec="seconds")
    state = json.loads(state_raw)
    cutoff = state["as_of_cst"]
    report = describe(
        inputs, cutoff, stamp, manifest, state.get("calendar_overrides", [])
    )
    report["core_sha256"] = digest(core_raw)
    with state_write_lock(root):
        if (root / STATE).read_bytes() != state_raw or (
            root / CORE
        ).read_bytes() != core_raw:
            raise RuntimeError("行情截点在计算期间变动，请按新截点重算")
        writes = []
        for kind, signature in manifest.items():
            path = part_path(root, signature)
            if not path.exists():
                writes.append((path, files[kind]))
            elif digest(path.read_bytes()) != signature:
                raise ValueError("已保留的行情分片内容与名称不符")
        report_path = root / REPORT
        raw = encode(report)
        payloads = [(report, raw)]
        if report_path.is_file():
            previous_raw = report_path.read_bytes()
            previous = json.loads(previous_raw)
            if previous.get("captured_at") and previous.get("cutoff"):
                payloads.append((previous, previous_raw))
        for retained, contents in payloads:
            retained_path = report_version_path(root, retained, contents)
            if not retained_path.exists() and not any(path == retained_path for path, _ in writes):
                writes.append((retained_path, compress_json_gz(contents)))
            elif retained_path.exists() and checked_object_bytes(retained_path) != contents:
                raise ValueError("留存的长期行情报告原件不符")
        install_locked(root, [*writes, (report_path, raw)])
    return report


def refresh(root=ROOT, force=False):
    root = Path(root).resolve()
    with state_read_lock(root):
        state_raw, core_raw = (root / STATE).read_bytes(), (root / CORE).read_bytes()
        state = json.loads(state_raw)
        previous = (
            json.loads((root / REPORT).read_bytes()) if (root / REPORT).exists() else {}
        )
    if (
        not force
        and previous.get("cutoff") == state["as_of_cst"]
        and previous.get("method_version") == VERSION
        and previous.get("core_sha256") == digest(core_raw)
        and previous.get("calendar_rules_sha256")
        == digest(encode(state.get("calendar_overrides", [])))
    ):
        check(root)
        return previous
    cached = (
        read_inputs(root, previous)
        if previous and previous["cutoff"] <= state["as_of_cst"]
        else None
    )
    inputs = collect(state, json.loads(core_raw), cached)
    return install(root, inputs, state_raw, core_raw)


def check(root=ROOT):
    root = Path(root).resolve()
    with state_read_lock(root):
        report = json.loads((root / REPORT).read_bytes())
        state = json.loads((root / STATE).read_bytes())
        if report["cutoff"] != state["as_of_cst"] or report["core_sha256"] != digest(
            (root / CORE).read_bytes()
        ):
            raise ValueError("大盘比较研究与本班截点或行情不同步")
        inputs = read_inputs(root, report)
    expected = describe(
        inputs,
        report["cutoff"],
        report["captured_at"],
        report["input_parts"],
        state.get("calendar_overrides", []),
        method_version=report.get("method_version", LEGACY_VERSION),
    )
    if {k: v for k, v in report.items() if k != "core_sha256"} != expected:
        raise ValueError("大盘概率或风险区间未通过完整复算")
    return report


def trial_series(root, report):
    """Keep outcome tapes even on days where limited features prevent issuing a forecast."""
    inputs = read_inputs(Path(root), report)
    calendars = calendar_days(inputs)
    for row in report["rows"]:
        days, closes = dated_prices(inputs["targets"][row["id"]], calendars)
        if not days:
            days = [
                d
                for d in calendars.get(row["market"], [])
                if d >= LAUNCH.get(row["id"], START)
            ]
            closes = [None] * len(days)
        yield {
            "market": row["market"],
            "key": row["id"],
            "basis": row["price_basis"],
            "series": [[d, x, None] for d, x in zip(days, closes)],
            "calendar": days,
        }


def trial_rows(root, report):
    for row, observed in zip(report["rows"], trial_series(root, report)):
        cur = row["current"]
        if row["status"] != "已核对收盘":
            continue
        identity = {**observed, "name": row["name"], "origin": row["as_of"]}
        if cur.get("up_probability") is not None:
            yield {
                **identity,
                "target": "absolute",
                "horizon": 1,
                "probability": cur["up_probability"],
                "legacy_probability": cur["legacy_probability"],
                "baseline_probability": cur["baseline_probability"],
            }
        if cur.get("adaptive_5d_range_pct") and cur.get("baseline_5d_range_pct"):
            yield {
                **identity,
                "target": "interval",
                "horizon": 5,
                "candidate_interval": cur["adaptive_5d_range_pct"],
                "baseline_interval": cur["baseline_5d_range_pct"],
            }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=("refresh", "check"))
    cli.add_argument("--root", type=Path, default=ROOT)
    cli.add_argument("--force", action="store_true", help="按同一截点重新采集行情")
    args = cli.parse_args()
    report = (
        refresh(args.root, args.force)
        if args.command == "refresh"
        else check(args.root)
    )
    print(
        f"{report['cutoff']}  大盘判断 {len(report['rows'])} 项，参照 {len(report['context'])} 项"
    )

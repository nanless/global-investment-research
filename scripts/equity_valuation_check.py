"""Compare the same security and trading date across two quotes, then audit annual EPS bases."""

from __future__ import annotations

import argparse
from base64 import b64encode
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from threading import Event, Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import urlopen
from zoneinfo import ZoneInfo

if __package__:
    from . import ah_quote_evidence
    from .gir_core.http_transport import (
        FetchReceipt,
        HostRateLimiter,
        build_ssl_context,
        fetch_bytes,
        is_sec_host,
        sec_user_agent,
    )
    from .providers import market_daily_evidence
    from .quote_sessions import closing_quote_available
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import ah_quote_evidence
    from gir_core.http_transport import (
        FetchReceipt,
        HostRateLimiter,
        build_ssl_context,
        fetch_bytes,
        is_sec_host,
        sec_user_agent,
    )
    from providers import market_daily_evidence
    from quote_sessions import closing_quote_available
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/valuation_checks")
CST = ZoneInfo("Asia/Shanghai")
MARKETS = {
    "a-share": ("stocks_a", "CNY", "Asia/Shanghai"),
    "hk-stock": ("stocks_hk", "HKD", "Asia/Hong_Kong"),
    "us-stock": ("stocks_us", "USD", "America/New_York"),
}
HEADERS = {
    "User-Agent": sec_user_agent(),
    "Accept": "application/json, */*",
}


def encoded(value):
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode()


def load(path):
    return json.loads(path.read_bytes())


_NO_RATE_LIMIT = HostRateLimiter(default_interval_s=0.0, host_intervals={})


def download(url):
    headers = {"Accept": HEADERS["Accept"]} if is_sec_host(url) else dict(HEADERS)
    return fetch_bytes(
        url,
        headers=headers,
        timeout=10,
        retries=1,
        backoff_base=0.0,
        rate_limiter=_NO_RATE_LIMIT,
        opener=urlopen,
    )


def symbols(market, code):
    if market == "hk-stock":
        number = str(int(code.removesuffix(".HK")))
        return "hk" + number.zfill(5), number.zfill(4) + ".HK"
    if market == "us-stock":
        return "us" + code, code.replace(".", "-")
    if code[0] in "489":
        return "bj" + code, code + ".BJ"
    return (
        ("sh" + code, code + ".SS")
        if code.startswith("6")
        else ("sz" + code, code + ".SZ")
    )


def price(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) and result > 0 else None


def parse_tencent(raw, symbol, market, goal, calendar_overrides=None):
    match = re.search(r"(?:^|\n)v_" + re.escape(symbol) + r'="([^"]*)";', raw)
    if not match:
        return None
    fields = match[1].split("~")
    if len(fields) < 31:
        return None
    reported = fields[2]
    if market == "us-stock":
        reported = re.sub(r"\.(OQ|O|N|AM|A|K|P|PK)$", "", reported)
    if reported != symbol[2:]:
        return None
    try:
        dt = (
            datetime.strptime(fields[30], "%Y%m%d%H%M%S")
            if market == "a-share"
            else datetime.fromisoformat(fields[30].replace("/", "-"))
        )
    except ValueError:
        return None
    stamped = dt.replace(tzinfo=ZoneInfo(MARKETS[market][2])).isoformat()
    if not closing_quote_available(
        goal, market, stamped, calendar_overrides, observed_closing_time=True
    ):
        return None
    if dt.date().isoformat() != goal or price(fields[3]) is None:
        return None
    return {
        "close": price(fields[3]),
        "exchange_time": dt.replace(tzinfo=ZoneInfo(MARKETS[market][2])).isoformat(),
    }


def yahoo_url(symbol, goal, start):
    day = date.fromisoformat(goal)
    lo = datetime.combine(start, time(), timezone.utc) - timedelta(days=1)
    hi = datetime.combine(day + timedelta(days=1), time(), timezone.utc)
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}?period1={int(lo.timestamp())}&period2={int(hi.timestamp())}&interval=1d&events=div%2Csplits"


def parse_yahoo(raw, symbol, currency, dates):
    item = json.loads(raw)["chart"]["result"][0]
    meta = item["meta"]
    if meta["symbol"].upper() != symbol or meta["currency"] != currency:
        raise ValueError("报价标识或币种不匹配")
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    ticks = item.get("timestamp", [])
    closes = item["indicators"]["quote"][0]["close"]
    if len(ticks) != len(closes):
        raise ValueError("日线价格与日期无法对齐")
    result = {}
    for tick, value in zip(ticks, closes):
        day = datetime.fromtimestamp(tick, zone).date().isoformat()
        if day in dates and price(value) is not None:
            if day in result:
                raise ValueError("同日存在重复价格")
            result[day] = round(float(value), 6)
    splits = sorted(
        datetime.fromtimestamp(entry["date"], zone).date().isoformat()
        for entry in (item.get("events", {}).get("splits") or {}).values()
    )
    return result, splits


def _cash_pair_dates(market, goal, cutoff, calendar):
    current = date.fromisoformat(goal)
    for days_ago in range(1, 12):
        previous = (current - timedelta(days=days_ago)).isoformat()
        if closing_quote_available(previous, market, cutoff, calendar):
            return previous, goal
    return None


def _yahoo_pair(raw, receipt, symbol, market, days, calendar):
    item = json.loads(raw)["chart"]["result"][0]
    if item["meta"]["exchangeTimezoneName"] != MARKETS[market][2]:
        raise ValueError("独立日线交易时区不符")
    zone = ZoneInfo(MARKETS[market][2])
    closes, _ = parse_yahoo(raw, symbol, MARKETS[market][1], days)
    table = item["indicators"]["quote"][0]
    observations = {}
    timestamps = list(item["timestamp"])
    volumes = list(table["volume"])
    if len(timestamps) != len(volumes):
        raise ValueError("独立日线时间戳与成交量长度不符")
    for tick, shares in zip(timestamps, volumes):
        day = datetime.fromtimestamp(tick, zone).date().isoformat()
        if day in closes and type(shares) is int and shares > 0 and closing_quote_available(
                day, market, receipt.received_at, calendar):
            observations[day] = {"date": day, "close": closes[day], "shares_traded": shares,
                                 "currency": MARKETS[market][1]}
    actions = {}
    for group in ("dividends", "splits"):
        actions[group] = [row for row in (item.get("events") or {}).get(group, {}).values()
                          if datetime.fromtimestamp(row["date"], zone).date().isoformat() in days]
    return {"provider": "yahoo_finance", "receipt": receipt.as_dict(),
            "observations": observations, "reported_corporate_actions": actions}


def _direct_cash_pairs(securities, dates, calendar, ah_codes):
    """Optional supplemental sources with one wall clock and host pacing."""
    if __package__:
        from .news_candidates import _bounded_jobs
    else:
        from news_candidates import _bounded_jobs
    hk_codes = [row["code"] for row in securities if row["market"] == "hk-stock"]
    nasdaq_lock, nasdaq_paused = Lock(), Event()
    next_request = 0.0

    def hk(day, remaining):
        raw, receipt = market_daily_evidence.receive(
            ah_quote_evidence.official_url(day), timeout=remaining, max_bytes=32_000_000,
        )
        rows = market_daily_evidence.hkex_cash_day(raw, receipt, day, hk_codes,
                                                   cutoff=receipt.received_at, calendar=calendar)
        ah = ah_quote_evidence.parsed_receipt(raw, receipt, day, ah_codes) if (ah_codes and day == dates["hk-stock"][-1]) else None
        return receipt.as_dict(), rows, ah

    def us(code, remaining):
        nonlocal next_request
        deadline = monotonic() + remaining
        with nasdaq_lock:
            scheduled = max(monotonic(), next_request)
            if nasdaq_paused.is_set() or scheduled >= deadline:
                return None
            sleep(max(0.0, scheduled - monotonic()))
            if nasdaq_paused.is_set():
                return None
            next_request = scheduled + 0.55
        symbol = market_daily_evidence.NASDAQ_SYMBOLS.get(code, code)
        days = dates["us-stock"]
        try:
            raw, receipt = market_daily_evidence.receive(
                market_daily_evidence.nasdaq_url(symbol, "prices", days),
                timeout=max(0.2, min(8, deadline - monotonic())), max_bytes=100_000,
            )
        except HTTPError as exc:
            if exc.code in (403, 429):
                nasdaq_paused.set()
            raise
        return {"provider": "nasdaq_public_history", "receipt": receipt.as_dict(),
                "observations": market_daily_evidence.nasdaq_price_days(
                    raw, receipt, symbol, days, cutoff=receipt.received_at, calendar=calendar,
                )}

    jobs = {}
    if dates["hk-stock"]:
        jobs.update({("hk", day): lambda remaining, day=day: hk(day, remaining) for day in dates["hk-stock"]})
    if dates["us-stock"]:
        jobs.update({("us", row["code"]): lambda remaining, code=row["code"]: us(code, remaining)
                     for row in securities if row["market"] == "us-stock"})
    return _bounded_jobs(jobs, 56)[0]


def _cash_pair(row, days, yahoo, replies):
    sources = [yahoo] if yahoo else []
    markets = {"hk-stock": "hkex_daily_quotations", "us-stock": "nasdaq_public_history"}
    if row["market"] == "hk-stock":
        for day in days:
            response = replies.get(("hk", day))
            if isinstance(response, tuple) and (observed := response[1].get(row["code"])):
                sources.append({"provider": markets[row["market"]], "receipt": response[0], "observations": {day: observed}})
        timed, proof = row.get("tencent"), row.get("close_receipt")
        if timed and proof:
            day = datetime.fromisoformat(timed["exchange_time"]).date().isoformat()
            if day in days:
                sources.append({
                    "provider": "tencent_timed_quote",
                    "receipt": {"url": proof["request_url"], "received_at": proof["received_at"],
                                "source_sha256": proof["response_sha256"], "byte_length": proof["byte_length"]},
                    "observations": {day: {"date": day, "close": timed["close"], "currency": "HKD",
                                            "exchange_time": timed["exchange_time"], "line_sha256": proof["line_sha256"]}},
                })
    elif isinstance(response := replies.get(("us", row["code"])), dict):
        sources.append(response)
    direct = {day: value for source in sources if source["provider"] == markets[row["market"]]
              for day, value in source["observations"].items()}
    matching, conflicts = [], []
    for day in days:
        others = [source["observations"][day]["close"] for source in sources
                  if source["provider"] != markets[row["market"]] and day in source["observations"]]
        if day not in direct or not others:
            continue
        if all(agree(direct[day]["close"], other) for other in others):
            matching.append(day)
        else:
            conflicts.append(day)
    return {"target_dates": list(days), "quote_sources": sources, "matched_close_dates": matching,
            "conflicting_close_dates": conflicts,
            "volume_scope": "provider_reported_separately", "corporate_action_scope": (
                "hkex_daily_entitlements" if row["market"] == "hk-stock" else "reported_yahoo_events_only"
            )}


def _cash_only_hkex_entitlement(text):
    """Recognize a cash amount per share without assuming other entitlements are cash."""
    currency = r"(?:HKD|RMB|CNY|USD|EUR|GBP|JPY|SGD)"
    amount = rf"{currency}\s*\$?\d[\d,]*(?:\.\d+)?\s+PER\s+(?:\d[\d,]*\s+)?SHARES?"
    currencies = rf"{currency}(?:\s*(?:,|OR|AND)\s*{currency})*"
    payment = rf"\(WITH OPTION TO ELECT TO RECEIVE IN {currencies}\)"
    conversion = rf"\(EQUIVALENT TO\s+(?:APPROXIMATELY\s+)?{amount}\)"
    return re.search(rf"\bDIVIDEND\s+{amount}(?:\s*{conversion})?(?:\s*{payment})?$", text.strip(), re.I) is not None


def _paired_valuation_quote(row, pair, goal, priced_at, calendar):
    """Release a raw close only when actual same-security sources agree on both days."""
    if not pair or row["market"] not in ("hk-stock", "us-stock"):
        return None
    market, code, currency = row["market"], row["code"], row["currency"]
    days = pair["target_dates"]
    if not isinstance(days, list) or len(days) != 2 or days != list(_cash_pair_dates(
            market, goal, priced_at.isoformat(), calendar) or ()):
        return None
    primary = "hkex_daily_quotations" if market == "hk-stock" else "nasdaq_public_history"
    nasdaq_symbol = market_daily_evidence.NASDAQ_SYMBOLS.get(code, code)
    independent = {day: {} for day in days}
    structural_action = False
    missing_entitlement_table = False
    for source in pair["quote_sources"]:
        provider, proof = source["provider"], source["receipt"]
        url = proof["url"]
        for day, observation in source["observations"].items():
            if (day not in independent or observation.get("date") != day
                    or observation.get("currency") != currency or price(observation.get("close")) is None
                    or not closing_quote_available(day, market, proof["received_at"], calendar)):
                continue
            if provider == "hkex_daily_quotations" and market == "hk-stock":
                if url != ah_quote_evidence.official_url(day) or observation.get("security_code") != code:
                    continue
                entitlement_status = observation.get("entitlement_status")
                missing_entitlement_table |= entitlement_status not in {"listed", "not_listed"}
                action = observation.get("entitlement") or ""
                structural_action |= entitlement_status == "listed" and not _cash_only_hkex_entitlement(action)
            elif provider == "nasdaq_public_history" and market == "us-stock":
                if (url != market_daily_evidence.nasdaq_url(nasdaq_symbol, "prices", days)
                        or observation.get("security_code") != nasdaq_symbol or observation.get("price_label") != "Close/Last"):
                    continue
            elif provider == "yahoo_finance":
                ticker = symbols(market, code)[1]
                parsed = urlsplit(url)
                if ((parsed.scheme, parsed.netloc, parsed.path) !=
                        ("https", "query1.finance.yahoo.com", f"/v8/finance/chart/{quote(ticker)}")
                        or url != row.get("yahoo_url")):
                    continue
                structural_action |= bool((source.get("reported_corporate_actions") or {}).get("splits"))
            elif provider == "tencent_timed_quote" and market == "hk-stock":
                timed = row.get("close_receipt") or {}
                line = timed.get("quote_line")
                if not line or url != timed.get("request_url") or proof["source_sha256"] != timed.get("response_sha256"):
                    continue
                if sha256(line.encode()).hexdigest() != observation.get("line_sha256"):
                    continue
                replay = parse_tencent(line, symbols(market, code)[0], market, day, calendar)
                if not replay or replay["close"] != observation["close"]:
                    continue
            else:
                continue
            readings = independent[day].setdefault(provider, [])
            readings.append((observation["close"], url))

    matched, conflicted = set(), set()
    for day, sources in independent.items():
        if len(sources.get(primary, ())) != 1:
            continue
        official_close, _ = sources[primary][0]
        comparisons = [quote for provider, rows in sources.items() if provider != primary for quote, _ in rows]
        if day == goal:
            comparisons.extend([value for value in (
                (row.get("tencent") or {}).get("close"), row["yahoo_closes"].get(goal),
            ) if value is not None])
        if any(not agree(official_close, quote) for quote in comparisons):
            conflicted.add(day)
        elif len(sources) >= 2 and all(len(rows) == 1 for rows in sources.values()):
            matched.add(day)
    if goal in conflicted:
        return {"conflict": True}
    if matched != set(days):
        return None
    return {
        "close": independent[goal][primary][0][0],
        "urls": [rows[0][1] for rows in independent[goal].values()],
        "providers": list(independent[goal]),
        "corporate_action_issue": (
            "本期除权股份口径待核" if structural_action else
            "本期除权原表待核" if missing_entitlement_table else None
        ),
    }


def annual_eps(raw, cik, goal):
    report = json.loads(raw)
    if (
        report.get("cik") != cik
        or report["tag"] != "EarningsPerShareDiluted"
        or report["taxonomy"] != "us-gaap"
    ):
        raise ValueError("每股收益标签或发行人不符")
    candidates = []
    for row in report["units"].get("USD/shares", []):
        if row["form"] not in ("10-K", "10-K/A") or row["filed"] >= goal:
            continue
        span = (date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])).days
        if 350 <= span <= 378 and row["end"] < goal and row["filed"] >= row["end"]:
            candidates.append(row)
    if not candidates:
        return None
    key = max((row["end"], row["filed"]) for row in candidates)
    latest = [r for r in candidates if (r["end"], r["filed"]) == key]
    if (
        len({r["val"] for r in latest}) != 1
        or (date.fromisoformat(goal) - date.fromisoformat(key[0])).days > 465
    ):
        return None
    r = latest[0]
    return {
        "value": r["val"],
        "period_end": r["end"],
        "filed": r["filed"],
        "currency": "USD",
        "accession": r["accn"],
        "source_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{r['accn'].replace('-','')}/{r['accn']}-index.htm",
    }


def supplemental_ah_quotes(market_state, securities):
    """Quote both sides of the A/H table without expanding the research or ratings universe."""
    radar = (market_state.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}
    tracked = {row["code"] for row in securities if row.get("market") == "a-share"}
    missing = {
        pair["a"] for pair in radar.get("benchmarks") or []
        if isinstance(pair, dict) and isinstance(pair.get("a"), str)
        and re.fullmatch(r"[036][0-9]{5}", pair["a"]) and pair["a"] not in tracked
    }
    return [{"market": "a-share", "code": code} for code in sorted(missing)]


def capture(root, goals):
    now = datetime.now(CST)
    with state_read_lock(root):
        state = root / "equity/state"
        bases = load(state / "valuation_bases.json")
        book = load(state / "deep_dossiers.json")
        market_state = load(state / "market_state.json")
        calendar = market_state.get("calendar_overrides", [])
        ah_codes = ah_quote_evidence.tracked_codes(market_state)
        previous_path = root / DIR / "latest.json"
        previous_ah = read_snapshot(root).get("ah_hk_closes") if previous_path.exists() else None
        raw = [
            entry
            for name, _, _ in MARKETS.values()
            for entry in load(state / f"klines/{name}.json")["series"].values()
        ]
        edition = book["edition_id"]
    securities = []
    for item in raw:
        key = item["dossier_key"]
        dossier = book["dossiers"][key]
        securities.append(
            {
                "key": key,
                "market": item["market"],
                "code": item["code"],
                "name": item["name"],
                "currency": item["currency"],
                "archive_date": item["latest_date"],
                "archive_close": item["latest_close"],
                "dossier_date": dossier["updated_at"],
                "valuation_evidence_dates": sorted(
                    {
                        e["as_of"]
                        for e in dossier.get("evidence", [])
                        if e["field"] == "valuation_anchor" and e.get("as_of")
                    }
                ),
            }
        )
    if {r["key"] for r in securities} != set(book["dossiers"]):
        raise ValueError("证券清单无法与原报告一一对应")
    for market, target in goals.items():
        if not closing_quote_available(target, market, now.isoformat(), calendar):
            raise ValueError(f"{market} 所选交易日尚无已收盘的交易时段")
    pair_dates = {market: _cash_pair_dates(market, goals[market], now.isoformat(), calendar)
                  for market in ("hk-stock", "us-stock")}
    yahoo_pairs = {}
    tencent_responses = {}
    additional = supplemental_ah_quotes(market_state, securities)
    quote_rows = securities + additional
    for i in range(0, len(quote_rows), 30):
        batch = quote_rows[i : i + 30]
        ids = [symbols(r["market"], r["code"])[0] for r in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(ids)
        try:
            response = download(url)
            received_at = datetime.now(CST).isoformat()
            text = response.decode("gb18030", "replace")
        except OSError:
            text = ""
        if text and any(row["market"] == "a-share" for row in batch):
            tencent_responses[sha256(response).hexdigest()] = b64encode(response).decode("ascii")
        for symbol, r in zip(ids, batch):
            r["tencent_url"] = "https://qt.gtimg.cn/q=" + symbol
            r["tencent"] = parse_tencent(
                text, symbol, r["market"], goals[r["market"]], calendar
            )
            if r["market"] in {"a-share", "hk-stock"} and r["tencent"]:
                raw = re.search(r'(?:^|\n)(v_' + re.escape(symbol) + r'="[^"]*";)', text)
                r["close_receipt"] = {
                    "quote_line": raw[1], "received_at": received_at, "request_url": url,
                    "response_sha256": sha256(response).hexdigest(),
                    "byte_length": len(response),
                    "line_sha256": sha256(raw[1].encode("utf-8")).hexdigest(),
                }

    def quote_one(r):
        market, goal = r["market"], goals[r["market"]]
        _, symbol = symbols(market, r["code"])
        # Include at least the full fiscal review period to identify splits after year-end.
        start = date.fromisoformat(goal) - timedelta(days=470)
        url = yahoo_url(symbol, goal, start)
        r["yahoo_url"] = url
        try:
            raw = download(url)
            stamp = datetime.now(CST).isoformat()
            r["yahoo_closes"], r["split_dates"] = parse_yahoo(raw, symbol, r["currency"], {r["archive_date"], goal})
            if days := pair_dates.get(market):
                receipt = FetchReceipt(url, stamp, sha256(raw).hexdigest(), len(raw))
                try:
                    yahoo_pairs[r["key"]] = _yahoo_pair(raw, receipt, symbol, market, days, calendar)
                except (ValueError, TypeError, KeyError, IndexError):
                    pass
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            r.update(yahoo_closes={}, split_dates=[], yahoo_issue=type(exc).__name__)
        r["annual_eps"] = None
        if r["key"] in bases["issuer_reports"]:
            basis = bases["issuer_reports"][r["key"]]
            if (
                basis["filed"] < goal
                and (
                    date.fromisoformat(goal) - date.fromisoformat(basis["period_end"])
                ).days
                <= 465
            ):
                r["annual_eps"] = basis

    hk_day = goals["hk-stock"]
    previous_visible = ah_quote_evidence.visible_quotes(previous_ah, hk_day, now.isoformat(), calendar)
    ah_packet = None
    with ThreadPoolExecutor(max_workers=6) as pool:
        reuse_ah = ah_codes and set(previous_visible) == set(ah_codes)
        cash_pairs = pool.submit(_direct_cash_pairs, securities, pair_dates, calendar, [] if reuse_ah else ah_codes)
        list(pool.map(quote_one, securities))
        replies = cash_pairs.result()
    if ah_codes:
        new_cash_day = replies.get(("hk", hk_day))
        ah_packet = new_cash_day[2] if isinstance(new_cash_day, tuple) else None
        if reuse_ah or (ah_packet is None and previous_visible):
            ah_packet = previous_ah
        elif (ah_packet and previous_visible and set(previous_ah["rows"]) == set(ah_codes)
              and sum(row is not None for row in ah_packet["rows"].values()) < len(previous_visible)):
            ah_packet = {**previous_ah, "last_attempt": {k: v for k, v in ah_packet.items() if k != "rows"}}
    for row in securities:
        if days := pair_dates.get(row["market"]):
            row["daily_market_pair"] = _cash_pair(row, days, yahoo_pairs.get(row["key"]), replies)
    # The SEC subset is restricted to researched ordinary shares with a checked filing identifier.
    for r in securities:
        cik = bases["sec_common_shares"].get(r["key"])
        if cik:
            url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/EarningsPerShareDiluted.json"
            r["sec_url"] = url
            try:
                identity = json.loads(
                    download(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
                )
                if r["code"] not in identity["tickers"] or int(identity["cik"]) != cik:
                    raise ValueError("证券和发行人不符")
                r["annual_eps"] = annual_eps(download(url), cik, goals[r["market"]])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                r["eps_issue"] = type(exc).__name__
    if not any(
        (r["tencent"] and goals[r["market"]] in r["yahoo_closes"])
        or goals[r["market"]] in r.get("daily_market_pair", {}).get("matched_close_dates", ())
        for r in securities
    ):
        raise ValueError("没有取得当日双源收盘，保留已存证据")
    snap = {
        "version": 1,
        "captured_at": datetime.now(CST).isoformat(),
        "goals": goals,
        "edition": edition,
        "calendar_overrides": calendar,
        "securities": securities,
    }
    if tencent_responses:
        snap["tencent_cash_responses_b64"] = tencent_responses
    if additional:
        snap["ah_a_supplement"] = additional
    if ah_packet:
        snap["ah_hk_closes"] = ah_packet
    evaluate(snap)
    payload = encoded(snap)
    digest = sha256(payload).hexdigest()
    pointer = root / DIR / "latest.json"
    with state_write_lock(root):
        if pointer.exists():
            previous = read_snapshot(root)
            if (
                any(goals[m] < previous["goals"][m] for m in MARKETS)
                or previous["captured_at"] > snap["captured_at"]
            ):
                raise ValueError("已有更新的观察")
            if {**previous, "captured_at": snap["captured_at"]} == snap:
                return previous
        install_locked(
            root,
            [
                (root / DIR / f"{digest}.json", payload),
                (pointer, encoded({"sha256": digest})),
            ],
        )
    return snap


def agree(first, second):
    return abs(first - second) <= 0.00501 + max(first, second) * 0.000001


def unadjusted_splits_after_eps(market, eps, split_dates, goal):
    """Return split dates not yet reflected in `eps`.

    Under US GAAP ASC 260-10-55-12, splits completed after `period_end` but strictly
    before `10-K`/`10-K/A` issuance (`filed`) are already retrospectively reflected in
    reported diluted EPS; only splits on or after `filed` require post-filing adjustment.
    Mainland/HK issuer annual reports propose post-AGM bonus/capitalization plans prior
    to execution, so all splits in `(period_end, goal]` remain flagged until reconciled.
    """
    if not eps:
        return []
    if market == "us-stock" and eps.get("accession"):
        return [d for d in split_dates if eps["filed"] <= d <= goal]
    return [d for d in split_dates if eps["period_end"] < d <= goal]


def evaluate(snap, *, as_of=None):
    if snap.get("version") != 1 or set(snap["goals"]) != set(MARKETS):
        raise ValueError("报价观察格式不符")
    seen = set()
    results = []
    capture_time = datetime.fromisoformat(snap["captured_at"])
    if capture_time.tzinfo is None:
        raise ValueError("缺少采集时区")
    if as_of is not None and capture_time > as_of:
        return []
    visible = visible_cash_pairs(snap, capture_time.isoformat())
    calendar = snap.get("calendar_overrides") or []
    for r in snap["securities"]:
        m = r["market"]
        goal = snap["goals"][m]
        if (
            r["key"] in seen
            or r["currency"] != MARKETS[m][1]
            or r["key"] != m + ":" + r["code"]
        ):
            raise ValueError("证券标识不唯一或币种有误")
        seen.add(r["key"])
        first = r["tencent"]
        if first:
            stamped = datetime.fromisoformat(first["exchange_time"])
            if (
                stamped.tzinfo is None
                or stamped.utcoffset()
                != stamped.astimezone(ZoneInfo(MARKETS[m][2])).utcoffset()
                or stamped.date().isoformat() != goal
                or stamped > capture_time
                or price(first["close"]) is None
            ):
                raise ValueError("盘口日期、价格或时间有误")
        second = r["yahoo_closes"].get(goal)
        if any(price(v) is None for v in r["yahoo_closes"].values()):
            raise ValueError("日线数值无效")
        status = (
            "双源相符"
            if first and second and agree(first["close"], second)
            else (
                "双源有分歧"
                if first and second
                else "单源待核" if first or second else "两源缺数"
            )
        )
        current = first["close"] if status == "双源相符" else None
        proof = _paired_valuation_quote(r, visible.get(r["key"]), goal, capture_time, calendar)
        attribution = {}
        corporate_action_issue = None
        if proof and proof.get("conflict"):
            status, current = "双源有分歧", None
        elif proof:
            status, current = "双源相符", proof["close"]
            corporate_action_issue = proof["corporate_action_issue"]
            attribution = {"confirmed_price_source_urls": proof["urls"],
                           "confirmed_price_providers": proof["providers"]}
        if r["archive_date"] > goal or price(r["archive_close"]) is None:
            raise ValueError("档案价格或交易日与观察范围不符")
        previous = r["yahoo_closes"].get(r["archive_date"])
        after_split = any(r["archive_date"] < d <= goal for d in r["split_dates"])
        archive_status = (
            "跨拆股待核"
            if after_split
            else (
                "同日相符"
                if previous and agree(previous, r["archive_close"])
                else "同日有分歧" if previous else "缺同日报价"
            )
        )
        eps = r["annual_eps"]
        fiscal_pe = None
        reason = "未核年报每股收益"
        if eps:
            if (
                eps["currency"] != r["currency"]
                or eps["filed"] >= goal
                or eps["period_end"] > eps["filed"]
                or (
                    date.fromisoformat(goal) - date.fromisoformat(eps["period_end"])
                ).days
                > 465
                or not isfinite(eps["value"])
            ):
                raise ValueError("年报口径或可得日期有误")
            if current is None:
                reason = "收盘待核"
            elif eps["value"] <= 0:
                reason = "年度盈利非正"
            elif unadjusted_splits_after_eps(m, eps, r["split_dates"], goal):
                reason = "年度后拆股需调整"
            elif corporate_action_issue:
                reason = corporate_action_issue
            else:
                fiscal_pe = current / eps["value"]
                reason = "已按全年稀释收益复算"
        results.append(
            {
                **r,
                "goal": goal,
                "price_status": status,
                "current": current,
                "archive_status": archive_status,
                "fiscal_pe": fiscal_pe,
                "pe_status": reason,
                **attribution,
            }
        )
    return results


def us_share_adjustments(root):
    path = root / "equity/state/annual_valuation_evidence/price_actions.json"
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != path.with_suffix(".sha256").read_text().strip():
        raise ValueError("公司行动材料与留存摘要不符")
    result = {}
    for a in json.loads(raw):
        split = a["kind"] == "split"
        value = a["adjusted_diluted_eps"]
        if (
            a["key"] in result
            or a["kind"] not in ("split", "spinoff")
            or (not split and value is not None)
            or not all(
                a[k].startswith("https://www.sec.gov/Archives/")
                for k in ("source_url", "confirmation_url")
            )
        ):
            raise ValueError("公司行动的类型或来源无效")
        if split and (
            min(a["numerator"], a["denominator"], value) <= 0
            or abs(value - a["raw_diluted_eps"] * a["denominator"] / a["numerator"])
            > 1e-8
        ):
            raise ValueError("美股拆股比例或调整数字有误")
        result[a["key"]] = {
            **a,
            "ex_date": a["day"],
            "annual_period_end": a["period_end"],
            "can_adjust": split,
        }
    return result


def reviewed_rows(root, snapshot, *, as_of=None):
    if __package__:
        from . import cn_annual_evidence, equity_annual_evidence, hk_annual_evidence
    else:
        import cn_annual_evidence, equity_annual_evidence, hk_annual_evidence
    mainland = cn_annual_evidence.load_verified(root, as_of=as_of)
    usa = equity_annual_evidence.read_snapshot(root)
    us_available = as_of is None or datetime.fromisoformat(usa["captured_at"]) <= as_of
    us_matches = (
        equity_annual_evidence.verified(usa)
        if usa["quote_goal"] == snapshot["goals"]["us-stock"]
        and us_available
        else {}
    )
    if as_of is None:
        digest, hk = hk_annual_evidence.read_bundle_with_digest(root)
        hk_annual_evidence.require_reviewed_extractions(root, hk, digest)
        hk_matches = hk_annual_evidence.materialize(hk) if hk["goal"] == snapshot["goals"]["hk-stock"] else {}
    else:
        _, hk, hk_matches = hk_annual_evidence.select_verified_bundle(root, snapshot["goals"]["hk-stock"], as_of)
    hk_available = bool(hk)
    sources = {**mainland, **us_matches, **hk_matches}
    exclusions = {
        r["key"]: r["status"] for r in usa["rows"] if us_available and r["key"] not in us_matches
    }
    exclusions.update(
        {r["key"]: r["exclusion"] for r in hk["rows"] if hk_available and r.get("exclusion")}
    )
    if us_available and usa["quote_goal"] != snapshot["goals"]["us-stock"]:
        exclusions.update(
            {r["key"]: "须核对本交易日的挂牌主体和申报" for r in usa["rows"]}
        )
    if hk_available and hk["goal"] != snapshot["goals"]["hk-stock"]:
        exclusions.update(
            {r["key"]: "须刷新本交易日的汇率和股份调整" for r in hk["rows"]}
        )
    updated = []
    for original in snapshot["securities"]:
        row = original.copy()
        goal = snapshot["goals"][row["market"]]
        proposal = sources.get(row["key"])
        # The full listing review supersedes preliminary SEC entity-wide or manual samples.
        row["annual_eps"] = None
        if (
            proposal
            and proposal["filed"] < goal
            and (
                date.fromisoformat(goal) - date.fromisoformat(proposal["period_end"])
            ).days
            <= 465
        ):
            if proposal.get("fx_date") and proposal["fx_date"] != goal:
                raise ValueError("跨币种年报使用了其他交易日的汇率")
            row["annual_eps"] = proposal
        updated.append(row)
    result = evaluate({**snapshot, "securities": updated}, as_of=as_of)
    adjustments = {
        **cn_annual_evidence.share_adjustments(root, as_of=as_of),
        **us_share_adjustments(root),
    }
    for row in result:
        basis = row["annual_eps"]
        action = adjustments.get(row["key"])
        if basis and action and row["pe_status"] == "年度后拆股需调整":
            splits = unadjusted_splits_after_eps(
                row["market"], basis, row["split_dates"], row["goal"]
            )
            if (
                splits == [action["ex_date"]]
                and basis["value"] == action["raw_diluted_eps"]
                and basis["period_end"] == action["annual_period_end"]
            ):
                row["share_adjustment"] = action
                if action["can_adjust"] and action["adjusted_diluted_eps"] > 0:
                    row["fiscal_pe"] = row["current"] / action["adjusted_diluted_eps"]
                    row["pe_status"] = (
                        "按拆股折算"
                        if action.get("kind") == "split"
                        else "按股本调整估算"
                    )
                elif action.get("kind") == "spinoff":
                    row["pe_status"] = "分拆后持续经营收益待核"
        if not basis:
            row["filing_issue"] = exclusions.get(
                row["key"], "缺符合该期日期与股类口径的年报"
            )
    return result


def read_snapshot(root, digest=None):
    if digest is None:
        digest = load(root / DIR / "latest.json")["sha256"]
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("报价观察摘要无效")
    raw = (root / DIR / f"{digest}.json").read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("报价观察内容与留存摘要不同")
    return json.loads(raw)


def select_snapshot(root, cutoff, *, market, goal):
    """Return the newest physically received same-session quotation packet and its path."""
    if cutoff is None or cutoff.utcoffset() is None or goal is None:
        return None, None
    selected = None
    for path in (root / DIR).glob("*.json"):
        if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
            continue
        try:
            snapshot = read_snapshot(root, path.stem)
            received = datetime.fromisoformat(snapshot["captured_at"])
            if received.utcoffset() is None or received > cutoff or snapshot["goals"][market] != goal:
                continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if selected is None or (received, path.name) > selected[:2]:
            selected = received, path.name, path, snapshot
    return selected[2:] if selected else (None, None)


def select_latest_snapshot_as_of(root, cutoff, *, market, max_goal):
    """Return the newest verified quotation packet on or before `max_goal` visible at `cutoff`."""
    if cutoff is None or cutoff.utcoffset() is None or max_goal is None:
        return None, None
    selected = None
    for path in (root / DIR).glob("*.json"):
        if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
            continue
        try:
            snapshot = read_snapshot(root, path.stem)
            received = datetime.fromisoformat(snapshot["captured_at"])
            snap_goal = snapshot["goals"][market]
            if received.utcoffset() is None or received > cutoff or not isinstance(snap_goal, str) or snap_goal > max_goal:
                continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        key = (snap_goal, received, path.name)
        if selected is None or key > selected[:3]:
            selected = snap_goal, received, path.name, path, snapshot
    return selected[3:] if selected else (None, None)


def visible_cash_pairs(snapshot, cutoff):
    """Read before-cutoff pairs from an already selected valuation capture."""
    limit = datetime.fromisoformat(cutoff)
    received = datetime.fromisoformat(snapshot["captured_at"])
    if limit.utcoffset() is None or received.utcoffset() is None or received > limit:
        return {}
    result = {}
    for row in snapshot["securities"]:
        pair = row.get("daily_market_pair")
        if not isinstance(pair, dict):
            continue
        try:
            proofs = [source["receipt"] for source in pair["quote_sources"]]
            times = [datetime.fromisoformat(proof["received_at"]) for proof in proofs]
            if (times and all(stamp.utcoffset() is not None and stamp <= received for stamp in times)
                    and all(re.fullmatch(r"[a-f0-9]{64}", proof["source_sha256"])
                            and type(proof["byte_length"]) is int and proof["byte_length"] > 0 for proof in proofs)):
                result[row["key"]] = pair
        except (KeyError, ValueError, TypeError):
            continue
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="mode", required=True)
    get = sub.add_parser("capture")
    for market in MARKETS:
        get.add_argument("--" + market, required=True, type=date.fromisoformat)
    sub.add_parser("check")
    args = ap.parse_args()
    if args.mode == "capture":
        result = capture(
            ROOT, {m: getattr(args, m.replace("-", "_")).isoformat() for m in MARKETS}
        )
    else:
        with state_read_lock(ROOT):
            result = read_snapshot(ROOT)
    rows = reviewed_rows(ROOT, result)
    ah = result.get("ah_hk_closes")
    if ah:
        print("港交所收盘凭证", ah["date"], ah["status"],
              f'{sum(row is not None for row in ah["rows"].values())}/{len(ah["rows"])}')
    extra = result.get("ah_a_supplement") or []
    if extra:
        print("A/H 池外 A 股收盘凭证", f'{sum(bool(row.get("close_receipt")) for row in extra)}/{len(extra)}')
    print(
        result["captured_at"],
        len(rows),
        dict(Counter(r["price_status"] for r in rows)),
        dict(Counter(r["archive_status"] for r in rows)),
        dict(Counter(r["pe_status"] for r in rows)),
    )

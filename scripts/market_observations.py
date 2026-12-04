"""Fetch and replay closing industry data and independently calculated long moving averages."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
from statistics import mean, median
import sys
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
import zipfile
from zoneinfo import ZoneInfo

if __package__:
    from .quote_sessions import closing_quote_available
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from quote_sessions import closing_quote_available
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state/market_state.json")
OBSERVATIONS = Path("equity/state/market_observations.json")
ARCHIVE = Path("equity/state/market_observations_history")
CSI = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
HSI = ("https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy/"
       "v1/product-data/pub/indexes/metadata/v2?data=valueHistoryPub&language=en-hk&indexCodes=")
SSGA = "https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-"
SPLIT_SOURCE = ("https://investors.statestreet.com/investor-news-events/press-releases/news-details/2025/"
                "State-Street-Investment-Management-Announces-Share-Splits-for-Five-Select-Sector-SPDR-ETFs/default.aspx")
SPLITS = {code: {"2025-12-05": 2} for code in ("XLB", "XLE", "XLK", "XLU", "XLY")}
SECTORS = {
    "a_share": {"000986": "能源", "000987": "原材料", "000988": "工业", "000989": "可选消费",
                "000990": "主要消费", "000991": "医药卫生", "932075": "金融", "932076": "房地产",
                "000993": "信息技术", "000994": "通信服务", "000995": "公用事业"},
    "hk_stock": {"00011.01": "能源业", "00011.02": "原材料业", "00011.03": "工业",
                 "00011.12": "非必需性消费", "00011.13": "必需性消费", "00011.14": "医疗保健业",
                 "00011.06": "电讯业", "00011.07": "公用事业", "00011.08": "金融业",
                 "00011.09": "地产建筑业", "00011.10": "资讯科技业", "00011.11": "综合企业"},
    "us_stock": {"XLB": "原材料", "XLC": "通信服务", "XLE": "能源", "XLF": "金融",
                 "XLI": "工业", "XLK": "信息技术", "XLP": "必需消费", "XLRE": "房地产",
                 "XLU": "公用事业", "XLV": "医疗保健", "XLY": "非必需消费"},
}
BENCHMARKS = {"a_share": ("000985", "中证全指"), "hk_stock": ("00011.00", "恒生综合指数"),
              "us_stock": ("SPY", "道富标普 500 ETF")}
MARKET_BASIS = {"a_share": "中证全指行业价格指数", "hk_stock": "恒生综合行业价格指数",
                "us_stock": "道富行业 ETF 每股净值，校正拆股，现金分配未再投资"}
# state field -> market, provider code, index matrix code, state price field, frequency
TRENDS = {
    "sse_200w": ("a_share", "000001", "000001", "benchmark_sse", "weekly"),
    "csi300_200w": ("a_share", "000300", "000300", "benchmark_csi300", "weekly"),
    "hsi_200d": ("hk_stock", "00001.00", "HSI", "benchmark_hsi", "daily"),
    "hstech_200d": ("hk_stock", "02083.00", "HSTECH", "benchmark_hstech", "daily"),
    "sp500_200d": ("us_stock", "SPX", "SPX", "benchmark_sp500", "daily"),
}


def iso_day(value: str) -> str:
    if re.fullmatch(r"[0-9]{8}", value):
        return date(int(value[:4]), int(value[4:6]), int(value[6:])).isoformat()
    return date.fromisoformat(value).isoformat()


def checked_history(rows, start: str, end: str) -> list:
    """Reject conflicting rows and retain only dated finite positive observations."""
    values = {}
    for day, value in rows:
        day = iso_day(day)
        if start <= day <= end:
            value = float(value)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{day}: invalid closing level {value}")
            if day in values and values[day] != value:
                raise ValueError(f"{day}: conflicting closes")
            values[day] = value
    if not values:
        raise ValueError(f"no closing records for {start} through {end}")
    return [[day, values[day]] for day in sorted(values)]


def _download(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    if url.startswith(CSI):
        request.add_header("Referer", "https://www.csindex.com.cn/")
    error = None
    for _ in range(2):
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except OSError as exc:
            error = exc
    raise ValueError(f"source unavailable: {url}: {error}")


def nav_history(data: bytes, code: str, start: str, end: str) -> list:
    """Read the issuer's NAV worksheet, checking ticker, column and native date format."""
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        strings = ["".join(node.itertext()) for node in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml")).find("{*}sheetData")
    values = []
    found_header = found_ticker = False
    for row in sheet:
        columns = {}
        for cell in row.findall("{*}c"):
            column = re.match(r"[A-Z]+", cell.get("r", "")).group()
            if column in ("A", "B"):
                val = cell.findtext("{*}v") or ""
                columns[column] = strings[int(val)] if cell.get("t") == "s" else val
        left, right = columns.get("A", ""), columns.get("B", "")
        if left == "Ticker Symbol:":
            found_ticker = right.strip().rstrip("®") == code
        if left == "Date" and right == "NAV":
            found_header = True
        elif found_header and re.fullmatch(r"\d{1,2}-[A-Za-z]{3}-\d{4}", left):
            day = datetime.strptime(left, "%d-%b-%Y").date().isoformat()
            if start <= day <= end:
                # Convert earlier units to the share basis at the cutoff, not to today's basis.
                factor = math.prod(multiple for when, multiple in SPLITS.get(code, {}).items()
                                   if day < when <= end)
                values.append((day, float(right) / factor))
    if not (found_ticker and found_header):
        raise ValueError(f"{code}: unexpected issuer worksheet or ticker")
    out = checked_history(values, start, end)
    for before, after in zip(out, out[1:]):
        if not 0.55 < after[1] / before[1] < 1.65:
            raise ValueError(f"{code} {after[0]}: verify corporate action or exceptional NAV move")
    return out


def source_url(market: str, code: str, start: str, end: str) -> str:
    if market == "a_share":
        # CSI may echo a non-trading start date with the next session's OHLC. Request a
        # preceding buffer, then discard that boundary when filtering to the desired dates.
        query_start = date.fromisoformat(start) - timedelta(days=14)
        return f"{CSI}?indexCode={code}&startDate={query_start:%Y%m%d}&endDate={end.replace('-', '')}"
    if market == "hk_stock":
        return HSI + code
    if code == "SPX":
        return f"https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=us.INX,day,{start},{end},640,qfq"
    return SSGA + code.lower() + ".xlsx"


def fetch_series(market: str, code: str, start: str, end: str) -> dict:
    url = source_url(market, code, start, end)
    body = _download(url)
    received_at = datetime.now(timezone.utc).isoformat()
    if market == "a_share":
        payload = json.loads(body)
        data = payload["data"]
        if not data or any(str(row["indexCode"]) != code for row in data):
            raise ValueError(f"CSI returned no data or unexpected index for {code}")
        rows = ((datetime.strptime(row["tradeDate"], "%Y%m%d").date().isoformat(), row["close"]) for row in data)
        series = checked_history(rows, start, end)
        # CSIndex edge CDN can cache an intraday pre-close query for the exact (startDate, endDate) pair;
        # Shifting the query buffer preserves the economic window. Record the URL that supplied the result.
        if series[-1][0] < end:
            for shift_days in (1, 2, 3):
                alt_start = (date.fromisoformat(start) - timedelta(days=shift_days)).isoformat()
                alt_url = source_url(market, code, alt_start, end)
                try:
                    alt_body = _download(alt_url)
                    alt_received = datetime.now(timezone.utc).isoformat()
                    alt_payload = json.loads(alt_body)
                    alt_data = alt_payload.get("data") or []
                    if alt_data and all(str(row["indexCode"]) == code for row in alt_data):
                        alt_rows = ((datetime.strptime(row["tradeDate"], "%Y%m%d").date().isoformat(), row["close"]) for row in alt_data)
                        alt_series = checked_history(alt_rows, start, end)
                        if alt_series[-1][0] > series[-1][0]:
                            series = alt_series
                            url, body, received_at = alt_url, alt_body, alt_received
                            if series[-1][0] >= end:
                                break
                except (OSError, ValueError, KeyError, IndexError):
                    continue
    elif market == "hk_stock":
        item = json.loads(body)["data"][0]
        if item.get("indexCode") != code:
            raise ValueError(f"Hang Seng returned a different index for {code}")
        series = checked_history(((row["date"], row["close"]) for row in item["valueHistory"]), start, end)
    elif code == "SPX":
        # The quote distribution route matches the project's existing SPX K-line input.
        item = json.loads(body)["data"]["us.INX"]
        series = checked_history(((row[0], row[2]) for row in item["day"]), start, end)
    else:
        series = nav_history(body, code, start, end)
    return {"code": code, "source_url": url, "series": series,
            "source_received_at": received_at, "response_sha256": sha256(body).hexdigest()}


def percentage(now: float, previous: float) -> float:
    return 100 * (now / previous - 1)


def summarize_market(market: str, benchmark: dict, sectors: list, expected_date: str) -> dict:
    """Anchor all same-day comparisons to consecutive benchmark sessions, including missingness."""
    day, close = benchmark["series"][-1]
    if len(benchmark["series"]) < 2:
        raise ValueError(f"{market}: need a previous benchmark close")
    prev_day, prev_close = benchmark["series"][-2]
    benchmark = {**benchmark, "name": BENCHMARKS[market][1], "change_pct": round(percentage(close, prev_close), 6)}
    levels = [dict(row["series"]) for row in sectors]
    daily = []
    for row, values in zip(sectors, levels):
        available_day = max((date_key for date_key in values if date_key <= day), default=None)
        change = percentage(values[day], values[prev_day]) if day in values and prev_day in values else None
        daily.append({**row, "name": SECTORS[market][row["code"]], "observation_date": available_day,
                      "change_pct": round(change, 6) if change is not None else None,
                      "relative_pct": round(change - percentage(close, prev_close), 6) if change is not None else None})
    trailing = benchmark["series"][-251:]
    spreads, mixed = [], 0
    for (a, _), (b, _) in zip(trailing, trailing[1:]):
        if all(a in col and b in col for col in levels):
            daily_moves = [percentage(col[b], col[a]) for col in levels]
            low, high = min(daily_moves), max(daily_moves)
            spreads.append(high - low)
            mixed += int(low < 0 < high)
    changes = [row["change_pct"] for row in daily if row["change_pct"] is not None]
    return {"basis": MARKET_BASIS[market], "expected_date": expected_date, "observation_date": day,
            "benchmark": benchmark, "sectors": daily,
            "dispersion": {"up": sum(v > 0 for v in changes), "down": sum(v < 0 for v in changes),
                           "flat": sum(v == 0 for v in changes), "covered": len(changes), "total": len(daily),
                           "spread_pct": round(max(changes) - min(changes), 6) if len(changes) == len(daily) else None,
                           "session_count": len(spreads), "mixed_sessions": mixed,
                           "median_spread_pct": round(median(spreads), 6) if spreads else None}}


def moving_average(quote: dict, frequency: str, through: str) -> dict:
    rows = quote["series"]
    points = rows
    if frequency == "weekly":
        # A week ending Friday can be sealed once its Friday has passed.
        day = date.fromisoformat(through)
        last_friday = day - timedelta(days=(day.weekday() - 4) % 7)
        weeks = {}
        for entry in rows:
            observed = date.fromisoformat(entry[0])
            if observed <= last_friday:
                weeks[observed.isocalendar()[:2]] = entry
        points = list(weeks.values())
    points = points[-200:]
    if len(points) < 200:
        raise ValueError(f"{quote['code']}: only {len(points)} usable {frequency} observations")
    value = mean(row[1] for row in points)
    close = rows[-1][1]
    return {**quote, "frequency": frequency, "count": len(points), "observation_date": rows[-1][0],
            "sample_start": points[0][0], "sample_end": points[-1][0], "close": close,
            "value": round(value, 6), "gap_pct": round(percentage(close, value), 6)}


def _market_days(state: dict) -> dict:
    stamp = datetime.fromisoformat(state["as_of_cst"])
    if stamp.tzinfo is None:
        raise ValueError("edition cutoff must include its timezone")
    result = {}
    for market, zone in (("a_share", "Asia/Shanghai"), ("hk_stock", "Asia/Hong_Kong"),
                         ("us_stock", "America/New_York")):
        local = stamp.astimezone(ZoneInfo(zone))
        matrix = state.get("markets", {}).get(market, {}).get("index_matrix", [])
        first = matrix[0] if matrix else {}
        target = min(local.date(), date.fromisoformat(first.get("observation_date", local.date().isoformat())))
        while not closing_quote_available(target.isoformat(), market.replace("_", "-"),
                                          stamp.isoformat(), state.get("calendar_overrides")):
            target -= timedelta(days=1)
        result[market] = target.isoformat()
    return result


def cached_sector(previous: dict | None, market: str, code: str, start: str, end: str) -> dict | None:
    if previous is None:
        return None
    info = previous["markets"][market]
    if end < info["expected_date"]:
        return None
    item = next((row for row in info["sectors"] if row["code"] == code), None)
    if not item or not item["series"]:
        return None
    factor = math.prod(m for d, m in SPLITS.get(code, {}).items() if info["expected_date"] < d <= end)
    rows = [[d, v / factor] for d, v in item["series"] if start <= d <= end]
    if not rows:
        return None
    result = {"code": code, "source_url": item["source_url"], "series": rows}
    result.update(source_status="沿用此前已核收盘",
                  last_verified_at=item.get("last_verified_at") or item.get("source_received_at") or previous["retrieved_at"])
    if "source_received_at" in item and "response_sha256" in item:
        result.update(source_received_at=item["source_received_at"], response_sha256=item["response_sha256"])
    return result


def collect(state: dict, workers: int = 5, previous: dict | None = None) -> dict:
    end = _market_days(state)
    specs = [(market, code, 600) for market, rows in SECTORS.items() for code in (BENCHMARKS[market][0], *rows)]
    specs += [(market, code, 1550 if frequency == "weekly" else 450)
              for market, code, _, _, frequency in TRENDS.values()]
    def fetch(args):
        market, code, span = args
        start = (date.fromisoformat(end[market]) - timedelta(days=span)).isoformat()
        try:
            row = fetch_series(market, code, start, end[market])
        except (OSError, ValueError, KeyError, IndexError, ET.ParseError, zipfile.BadZipFile) as exc:
            if code not in SECTORS[market]:
                raise
            print(f"{market} {code}: source unavailable: {exc}", file=sys.stderr)
            row = cached_sector(previous, market, code, start, end[market])
            if row is None:
                row = {"code": code, "source_url": source_url(market, code, start, end[market]),
                       "series": [], "source_status": "本次未取得可核日线"}
        return (market, code), row
    with ThreadPoolExecutor(max_workers=workers) as pool:
        data = dict(pool.map(fetch, specs))
    markets = {}
    for market, codes in SECTORS.items():
        sectors = [data[market, code] for code in codes]
        markets[market] = summarize_market(market, data[market, BENCHMARKS[market][0]], sectors, end[market])
    trends = {field: moving_average(data[market, code], frequency, end[market])
              for field, (market, code, _, _, frequency) in TRENDS.items()}
    return {"schema_version": 1, "edition_id": state["edition_id"], "as_of_cst": state["as_of_cst"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "split_actions": {"source_url": SPLIT_SOURCE, "by_symbol": SPLITS},
            "markets": markets, "moving_averages": trends}


def _trend_updates(state: dict, observations: dict):
    if (observations.get("edition_id"), observations.get("as_of_cst")) != (state.get("edition_id"), state.get("as_of_cst")):
        return
    for field, (market, _, matrix_code, price_field, _) in TRENDS.items():
        existing = state["markets"][market]
        trend = observations["moving_averages"][field]
        anchor = next((row for row in existing["index_matrix"] if row.get("code") == matrix_code), {})
        price = existing.get(price_field)
        if (anchor.get("observation_date") != trend["observation_date"] or not isinstance(price, (int, float))
                or abs(price - trend["close"]) > 0.02 or abs(float(anchor["value"]) - trend["close"]) > 0.02):
            continue
        yield market, field, round(trend["value"], 2)
        if market == "hk_stock":
            yield market, field.replace("_200d", "_ma200_gap_pct"), round(trend["gap_pct"], 2)


def merged_market_state(state: dict, observations: dict) -> dict:
    """Correct the matching reader view while retaining all editorial policy levels and original bytes."""
    result = deepcopy(state)
    for market, field, value in _trend_updates(state, observations):
        result["markets"][market][field] = value
        if field in TRENDS:
            result["markets"][market].setdefault("verified_trends", {})[field] = observations["retrieved_at"]
    return result


def check_state_trends(state: dict, observations: dict) -> list[str]:
    """Differences applicable to this edition and its original market reference prices."""
    if (observations.get("edition_id"), observations.get("as_of_cst")) != (state.get("edition_id"), state.get("as_of_cst")):
        return ["market state and observation edition/cutoff differ"]
    errors = []
    for market, field, value in _trend_updates(state, observations):
        actual = state["markets"][market].get(field)
        if not isinstance(actual, (int, float)) or abs(actual - value) > 0.011:
            errors.append(f"{market}.{field}: state {actual}, measured {value}")
    return errors


def _verify_series_source(market: str, row: dict, upper: str, retrieval: datetime) -> None:
    code = row["code"]
    source = urlsplit(row["source_url"])
    expected = urlsplit(source_url(market, code, "2025-01-15", "2025-01-15"))
    if ((source.scheme, source.netloc, source.path) != (expected.scheme, expected.netloc, expected.path)
            or source.fragment):
        raise ValueError(f"{code}: unexpected closing source URL")
    query = parse_qs(source.query)
    if market == "a_share":
        if query.get("indexCode") != [code] or set(query) != {"indexCode", "startDate", "endDate"}:
            raise ValueError(f"{code}: source requested a different index")
        start, end = (iso_day(query[key][0]) if len(query[key]) == 1 else "" for key in ("startDate", "endDate"))
    elif code == "SPX":
        params = query.get("param", [])
        parts = params[0].split(",") if len(params) == 1 else []
        if set(query) != {"param"} or len(parts) != 6 or parts[:2] != ["us.INX", "day"] or parts[-2:] != ["640", "qfq"]:
            raise ValueError(f"{code}: source requested a different series")
        start, end = map(iso_day, parts[2:4])
    else:
        if query != parse_qs(expected.query):
            raise ValueError(f"{code}: source requested a different series")
        start = end = upper
    if not start or not start <= end <= upper:
        raise ValueError(f"{code}: source query dates exceed the observation window")
    if (market == "a_share" or code == "SPX") and any(not start <= day <= end for day, _ in row["series"]):
        raise ValueError(f"{code}: a closing date is outside the actual source query")
    received = row.get("source_received_at")
    digest = row.get("response_sha256")
    if received is not None or digest is not None:
        if not received or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError(f"{code}: incomplete source receipt")
        received = datetime.fromisoformat(received)
        if received.tzinfo is None or received > retrieval:
            raise ValueError(f"{code}: source receipt after the snapshot")
        if row["series"] and not closing_quote_available(row["series"][-1][0], market.replace("_", "-"), received.isoformat()):
            raise ValueError(f"{code}: daily source was received before the closing session")
    if cached_at := row.get("last_verified_at"):
        verified_at = datetime.fromisoformat(cached_at)
        if verified_at.tzinfo is None or verified_at > retrieval or (received and verified_at != received):
            raise ValueError(f"{code}: invalid cached receipt")


def verify_snapshot(snapshot: dict) -> None:
    """Offline structure, calendar and arithmetic check against the recorded evidence."""
    if snapshot.get("schema_version") != 1 or not snapshot.get("edition_id"):
        raise ValueError("invalid observations version or edition")
    cutoff = datetime.fromisoformat(snapshot["as_of_cst"])
    retrieval = datetime.fromisoformat(snapshot["retrieved_at"])
    if cutoff.tzinfo is None or retrieval.tzinfo is None or retrieval < cutoff:
        raise ValueError("cutoff and acquisition need ordered, timezone-aware timestamps")
    if set(snapshot["markets"]) != set(SECTORS) or set(snapshot["moving_averages"]) != set(TRENDS):
        raise ValueError("missing or unknown markets/long averages")
    for market, info in snapshot["markets"].items():
        upper = iso_day(info["expected_date"])
        local_zone = ZoneInfo("America/New_York") if market == "us_stock" else ZoneInfo("Asia/Shanghai")
        if upper > cutoff.astimezone(local_zone).date().isoformat():
            raise ValueError(f"{market}: expected date after edition")
        rows = info["sectors"]
        if sorted(r["code"] for r in rows) != sorted(SECTORS[market]):
            raise ValueError(f"{market}: incomplete sector identities")
        benchmark = info["benchmark"]
        if benchmark["code"] != BENCHMARKS[market][0]:
            raise ValueError(f"{market}: unexpected benchmark")
        for row in [benchmark] + rows:
            _verify_series_source(market, row, upper, retrieval)
            if not row["series"] and row is not benchmark and row.get("source_status"):
                continue
            if checked_history(row["series"], "0001-01-01", upper) != row["series"]:
                raise ValueError(f"{row['code']}: unordered, duplicate or future dates")
        if summarize_market(market, benchmark, rows, upper) != info:
            raise ValueError(f"{market}: sector return, calendar or dispersion mismatch")
    for field, (market, code, _, _, freq) in TRENDS.items():
        item = snapshot["moving_averages"][field]
        upper = snapshot["markets"][market]["expected_date"]
        if item["code"] != code:
            raise ValueError(f"{field}: invalid trend input")
        _verify_series_source(market, item, upper, retrieval)
        if checked_history(item["series"], "0001-01-01", upper) != item["series"]:
            raise ValueError(f"{field}: invalid trend history")
        if moving_average(item, freq, upper) != item:
            raise ValueError(f"{field}: stored average or deviation differs from closes")
        dates = {row[0] for row in item["series"]}
        bench = snapshot["markets"][market]["benchmark"]["series"]
        common_start = max(item["sample_start"], bench[0][0])
        missing_days = [day for day, _ in bench if common_start <= day <= item["sample_end"] and day not in dates]
        if missing_days:
            raise ValueError(f"{field}: missing known market sessions starting {missing_days[0]}")
    actions = snapshot["split_actions"]
    if actions["source_url"] != SPLIT_SOURCE or not isinstance(actions["by_symbol"], dict):
        raise ValueError("invalid issuer corporate action evidence")
    for code, items in actions["by_symbol"].items():
        if code not in (*SECTORS["us_stock"], BENCHMARKS["us_stock"][0]):
            raise ValueError("corporate action on unknown fund")
        for day, multiple in items.items():
            if not iso_day(day) or not math.isfinite(multiple) or multiple <= 0:
                raise ValueError("invalid fund split date or ratio")


def replay(snapshot: dict, through: str) -> dict:
    """Replay recorded levels up through a market date; source revisions retain their acquisition time."""
    day = iso_day(through)
    markets = {}
    for market, info in snapshot["markets"].items():
        upper = min(day, info["expected_date"])
        def trim(row):
            return {**row, "series": [entry for entry in row["series"] if entry[0] <= upper]}
        benchmark = trim(info["benchmark"])
        sectors = [trim(row) for row in info["sectors"]]
        if len(benchmark["series"]) < 2:
            raise ValueError(f"{market}: no comparable industry history by {day}")
        result = summarize_market(market, benchmark, sectors, upper)
        for row in [result["benchmark"]] + result["sectors"]:
            del row["series"]
        markets[market] = result
    return {"through": day, "edition_id": snapshot["edition_id"], "retrieved_at": snapshot["retrieved_at"],
            "as_of_cst": snapshot["as_of_cst"], "markets": markets}


def _encoded(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def store_snapshot(root: Path, snapshot: dict) -> bool:
    """Retain earlier editions/revisions and atomically promote the latest candidate."""
    verify_snapshot(snapshot)
    dest = root / OBSERVATIONS
    with state_write_lock(root):
        state = json.loads((root / STATE).read_bytes())
        if (state["edition_id"], state["as_of_cst"]) != (snapshot["edition_id"], snapshot["as_of_cst"]):
            raise ValueError("edition advanced while collecting; retry for the current market state")
        writes = []
        if dest.exists():
            old_bytes = dest.read_bytes()
            old = json.loads(old_bytes)
            verify_snapshot(old)
            if {**old, "retrieved_at": snapshot["retrieved_at"]} == snapshot:
                return False
            if datetime.fromisoformat(snapshot["retrieved_at"]) <= datetime.fromisoformat(old["retrieved_at"]):
                raise ValueError("older acquisition cannot supersede a newer snapshot")
            key = sha256(old_bytes).hexdigest()
            archive = root / ARCHIVE / f"{key}.json"
            if archive.exists() and archive.read_bytes() != old_bytes:
                raise ValueError("historical snapshot hash mismatch")
            if not archive.exists():
                writes.append((archive, old_bytes))
        writes.append((dest, _encoded(snapshot)))
        install_locked(root, writes)
    return True


def store_observation(root: Path, cutoff_text: str) -> tuple[Path, dict]:
    """Freeze an off-cycle measurement separately from the report-edition evidence."""
    cutoff = datetime.fromisoformat(cutoff_text)
    if cutoff.tzinfo is None or cutoff > datetime.now(timezone.utc):
        raise ValueError("--observe needs a timezone-aware cutoff no later than now")
    stamp = cutoff.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    state = {"edition_id": f"observation-{stamp}", "as_of_cst": cutoff.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()}
    result = collect(state)
    verify_snapshot(result)
    with state_write_lock(root):
        # Content addressing retains independently captured revisions at the same economic cutoff.
        matches = sorted((root / ARCHIVE).glob(f"observation-{stamp}-*.json"))
        prior = [(json.loads(path.read_bytes()), path) for path in matches]
        if prior:
            old, path = max(prior, key=lambda pair: pair[0]["retrieved_at"])
            if {**old, "retrieved_at": result["retrieved_at"]} == result:
                return path, old
        raw = _encoded(result)
        dest = root / ARCHIVE / f"observation-{stamp}-{sha256(raw).hexdigest()[:16]}.json"
        if not dest.exists():
            install_locked(root, [(dest, raw)])
    return dest, result


def load_vintage(root: Path, known_at: str | None = None, *, include_observations: bool = False) -> dict:
    with state_read_lock(root):
        if not known_at and not include_observations:
            return json.loads((root / OBSERVATIONS).read_bytes())
        cutoff = datetime.fromisoformat(known_at) if known_at else datetime.now(timezone.utc)
        if cutoff.tzinfo is None:
            raise ValueError("--known-at must include its timezone")
        files = [root / OBSERVATIONS, *(root / ARCHIVE).glob("*.json")]
        eligible = []
        for path in files:
            snap = json.loads(path.read_bytes())
            acquired = datetime.fromisoformat(snap["retrieved_at"])
            economic_cutoff = datetime.fromisoformat(snap["as_of_cst"])
            if acquired <= cutoff and economic_cutoff <= cutoff:
                eligible.append((economic_cutoff, acquired, snap))
        if not eligible:
            raise ValueError("no snapshot actually captured by that time")
        return max(eligible, key=lambda row: row[:2])[2]


def select_verified_vintage(root: Path, cutoff: datetime):
    """Return the most recent immutable, verified capture visible by the model clock."""
    if cutoff is None or cutoff.utcoffset() is None:
        return None, {}
    eligible = []
    for path in (root / OBSERVATIONS, *(root / ARCHIVE).glob("*.json")):
        try:
            raw = path.read_bytes()
            if path != root / OBSERVATIONS:
                digest = sha256(raw).hexdigest()
                ordinary = path.stem == digest
                observation = re.fullmatch(r"observation-\d{8}T\d{6}Z-([0-9a-f]{16})", path.stem)
                if not ordinary and (not observation or not digest.startswith(observation[1])):
                    continue
            snap = json.loads(raw)
            acquired = datetime.fromisoformat(snap["retrieved_at"])
            economic = datetime.fromisoformat(snap["as_of_cst"])
            if acquired.utcoffset() is None or economic.utcoffset() is None or not economic <= acquired <= cutoff:
                continue
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        eligible.append((economic, acquired, path.as_posix(), path, snap))
    for _, _, _, path, snap in sorted(eligible, key=lambda row: row[:3], reverse=True):
        try:
            verify_snapshot(snap)
            return path, snap
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, ZeroDivisionError):
            continue
    return None, {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--refresh", action="store_true", help="fetch official closes for the existing edition")
    mode.add_argument("--observe", metavar="ISO_CUTOFF", help="capture a separate, dated observation without advancing the edition")
    mode.add_argument("--verify", action="store_true", help="recompute and validate the saved evidence")
    mode.add_argument("--replay", metavar="YYYY-MM-DD", help="show industry performance through a local session date")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--known-at", help="use only snapshots already captured at this ISO timestamp")
    parser.add_argument("--strict-state", action="store_true", help="also require new-edition legacy numeric fields to match")
    args = parser.parse_args(argv)
    if args.known_at and not args.replay:
        parser.error("--known-at requires --replay")
    if args.strict_state and not args.verify:
        parser.error("--strict-state requires --verify")
    root = args.root.resolve()
    try:
        if args.observe:
            dest, result = store_observation(root, args.observe)
            print(f"{result['edition_id']} saved separately in {dest}")
        elif args.refresh:
            with state_read_lock(root):
                state = json.loads((root / STATE).read_bytes())
                dest = root / OBSERVATIONS
                previous = json.loads(dest.read_bytes()) if dest.exists() else None
            result = collect(state, previous=previous)
            changed = store_snapshot(root, result)
            print(f"{result['edition_id']} observations {'updated' if changed else 'already current'}")
        else:
            result = load_vintage(root, args.known_at, include_observations=bool(args.replay))
            verify_snapshot(result)
            if args.replay:
                print(json.dumps(replay(result, args.replay), ensure_ascii=False, indent=2))
            else:
                if args.strict_state:
                    errors = check_state_trends(json.loads((root / STATE).read_bytes()), result)
                    if errors:
                        raise ValueError("; ".join(errors))
                print(f"{result['edition_id']} verified: {sum(map(len, SECTORS.values()))} sectors, {len(TRENDS)} long averages")
    except (ArithmeticError, KeyError, OSError, ValueError, IndexError, zipfile.BadZipFile, ET.ParseError) as exc:
        print(f"market observations: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

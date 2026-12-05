"""Find unusual comparable moves worth an editorial source check."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import cache
from hashlib import sha256
import json
from math import ceil, isfinite
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import edition_inventory, non_equity_funds, non_equity_rates
from scripts.fund_observations import fund_close_receipts
from scripts.gir_core.market_inputs import select_known_shard
from scripts.news_candidates import is_news_source_name
from scripts.providers.non_us_fundamentals import satellite_cash_filter
from scripts.quote_sessions import CASH_QUOTE_SESSIONS, INDEX_QUOTE_MARKETS


ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state")
CST = ZoneInfo("Asia/Shanghai")
HISTORY_SESSIONS = 80
MIN_HISTORY_MOVES = 40
PERCENTILE = 0.95
# Full closures for the U.S. bond market. An early close still allows a Treasury observation.
# https://www.sifma.org/resources/general/us-holiday-archive
# https://www.sifma.org/resources/general/holiday-schedule
TREASURY_CLOSURES = {
    2025: frozenset("01-01 01-20 02-17 04-18 05-26 06-19 07-04 09-01 10-13 11-11 11-27 12-25".split()),
    2026: frozenset("01-01 01-19 02-16 05-25 06-19 07-03 09-07 10-12 11-11 11-26 12-25".split()),
    2027: frozenset("01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 10-11 11-11 11-25 12-24".split()),
}
# ChinaBond publishes on official working days, including designated weekend workdays.
# https://yield.chinabond.com.cn/cbweb-czb-web/czb/bzcxsmDown?locale=cn_ZH
# https://www.gov.cn/zhengce/zhengceku/202411/content_6986383.htm
# https://www.gov.cn/zhengce/zhengceku/202511/content_7047091.htm
# https://www.gov.cn/zhengce/content/202611/content_7085101.htm
CGB_CLOSURES = {
    2025: frozenset(("01-01 01-28 01-29 01-30 01-31 02-03 02-04 04-04 05-01 05-02 05-05 06-02 "
                     "10-01 10-02 10-03 10-06 10-07 10-08").split()),
    2026: frozenset(("01-01 01-02 02-16 02-17 02-18 02-19 02-20 02-23 04-06 05-01 05-04 05-05 06-19 "
                     "09-25 10-01 10-02 10-05 10-06 10-07").split()),
    2027: frozenset(("01-01 02-05 02-08 02-09 02-10 02-11 02-12 04-05 05-03 05-04 05-05 06-09 09-15 "
                     "10-01 10-04 10-05 10-06 10-07").split()),
}
CGB_MAKEUP_DAYS = {
    2025: frozenset("01-26 02-08 04-27 09-28 10-11".split()),
    2026: frozenset("01-04 02-14 02-28 05-09 09-20 10-10".split()),
    2027: frozenset("01-31 02-14 05-08 09-26 10-09".split()),
}
RATE_CLOSURES = {"us-stock": TREASURY_CLOSURES, "a-share": CGB_CLOSURES}
RATES = {
    "cn_2Y": ("rate_CN2Y", "中国国债 2 年", "a-share", time(17, 30)),
    "cn_10Y": ("rate_CN10Y", "中国国债 10 年", "a-share", time(17, 30)),
    "cn_30Y": ("rate_CN30Y", "中国国债 30 年", "a-share", time(17, 30)),
    "us_2Y": ("rate_US2Y", "美国国债 2 年", "us-stock", time(16, 15)),
    "us_10Y": ("rate_US10Y", "美国国债 10 年", "us-stock", time(16, 15)),
    "us_30Y": ("rate_US30Y", "美国国债 30 年", "us-stock", time(16, 15)),
    "tips_10Y": ("rate_DFII10", "美国实际收益率 10 年", "us-stock", time(16, 15)),
}


def _stamp(text):
    try:
        value = text if isinstance(text, datetime) else datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return value if value.utcoffset() is not None else None


def _finite(value):
    return type(value) in (int, float) and isfinite(value)


def _read(root, path):
    return json.loads((root / path).read_bytes())


def _asset(chart):
    code, identity = chart["code"], chart["id"]
    if chart["shard"].startswith("stocks_"):
        return "stock", chart["market"], f"{chart['market']}:{code}"
    if chart["shard"].startswith("etfs_"):
        venue = non_equity_funds.VENUES[chart["group"]][0]
        return "fund", venue, f"fund:{venue}:{code}"
    if chart["group"] == "global_index" and identity in INDEX_QUOTE_MARKETS:
        return "global_index", INDEX_QUOTE_MARKETS[identity], identity
    return None


def _completed_sessions(venue, cutoff, rules, *, release=None):
    rate_calendar = RATE_CLOSURES[venue] if release is not None else None
    allowed = satellite_cash_filter(cutoff.isoformat(), calendar_overrides=rules)
    zone = ZoneInfo(CASH_QUOTE_SESSIONS[venue][0])
    local = cutoff.astimezone(zone)
    days = []
    current = local.date()
    for days_ago in range(160):
        day = current - timedelta(days=days_ago)
        iso = day.isoformat()
        if rate_calendar is not None:
            closures = rate_calendar.get(day.year)
            if closures is None:
                break
            month_day = iso[5:]
            makeup = venue == "a-share" and month_day in CGB_MAKEUP_DAYS.get(day.year, ())
            scheduled = (day.weekday() < 5 and month_day not in closures) or makeup
        else:
            scheduled = allowed(venue, iso)
        if scheduled and (release is None or datetime.combine(day, release, zone) <= cutoff):
            days.append(iso)
            if len(days) >= HISTORY_SESSIONS + 2:
                break
    return list(reversed(days))


def _fund_archive(root, known, rows, rules):
    """Read only the inventory versions whose required days are visible."""
    results = {}
    if not rows:
        return results
    first, last = min(day for _, _, day in rows), max(day for _, _, day in rows)
    directory = root / edition_inventory.DIR
    for folder in sorted(directory.iterdir()) if directory.is_dir() else ():
        if not folder.is_dir() or not re.match(r"\d{4}-\d{2}-\d{2}_\d{4}$", folder.name):
            continue
        if not (first <= folder.name[:10] <= max(last, known.astimezone(CST).date().isoformat())):
            continue
        selected = edition_inventory.select_as_of(folder, known)
        if not selected:
            continue
        digest, packet = selected
        for row in packet["rows"]:
            venue = non_equity_funds.VENUES.get(row.get("channel"), (None,))[0]
            key = (venue, row["code"], row["day"])
            if key not in rows:
                continue
            receipts = fund_close_receipts(row, known, calendar_overrides=rules)
            if receipts:
                results[key] = {"close": row["close"], "currency": row["currency"], "sha256": digest,
                                "packet_received_at": packet["captured_at"], "sources": receipts}
    return results


def _history(prices, sessions, *, basis):
    def change(start, stop):
        if basis == "bp":
            return float((Decimal(str(stop)) - Decimal(str(start))) * 100)
        return (stop / start - 1) * 100.0

    if len(sessions) < 2 or any(day not in prices for day in sessions[-2:]):
        return None, []
    past = sessions[:-1]
    series = [abs(change(prices[older], prices[newer]))
              for older, newer in zip(past, past[1:]) if older in prices and newer in prices]
    return change(prices[sessions[-2]], prices[sessions[-1]]), series


def _threshold(baseline):
    if len(baseline) < MIN_HISTORY_MOVES:
        return None, "short_history"
    if sum(move > 0 for move in baseline) < MIN_HISTORY_MOVES // 2:
        return None, "insufficient_variation"
    return sorted(baseline)[ceil(len(baseline) * PERCENTILE) - 1], "comparable"


def _as_alert(kind, identifier, code, name, venue, days, prices, unit, evidence):
    change, baseline = _history(prices, days, basis=unit)
    if change is None:
        return "missing_current_pair", None
    threshold, state = _threshold(baseline)
    if threshold is None or abs(change) <= threshold:
        return state, None
    return "unusual_move", {
        "asset_id": identifier, "code": code, "name": name, "kind": kind, "venue": venue,
        "previous_day": days[-2], "observation_day": days[-1],
        "previous_value": prices[days[-2]], "observation_value": prices[days[-1]],
        "move": change, "move_unit": unit, "empirical_threshold": threshold,
        "baseline_moves": len(baseline), "status": "needs_editorial_review", "evidence": evidence,
    }


def _cash_alert(shard, clock, chart, identity, kind, venue, days, known, rules, fund_rows):
    item = shard.get("series", {}).get(chart["id"])
    if not item:
        return "no_eligible_shard", None
    if "stale" in item and item["stale"]:
        return "stale_provider", None
    if (item.get("currency"), item.get("code")) != (chart["currency"], chart["code"]):
        return "identity_or_currency_mismatch", None
    closed = satellite_cash_filter(known.isoformat(), clock.get("generated_at_cst"), rules, require_shard_clock=True)
    bars = item.get("bars")
    if not isinstance(bars, list):
        return "malformed_observations", None
    prices = {}
    for bar in bars:
        if not isinstance(bar, (list, tuple)) or len(bar) < 5 or not isinstance(bar[0], str):
            return "malformed_observations", None
        day = bar[0]
        if not closed(venue, day) or not _finite(bar[4]) or bar[4] <= 0:
            continue
        if kind != "global_index" and (len(bar) < 6 or not _finite(bar[5]) or bar[5] <= 0):
            continue
        if day in prices:
            return "duplicate_observations", None
        prices[day] = bar[4]

    evidence = {
        "history_shard": f"equity/state/klines/{chart['shard']}.json", "history_clock": clock,
        "provider": item["provider"], "currency": item["currency"],
        "price_basis": item.get("price_adjustment") or "same_provider_same_shard",
    }
    if kind == "fund" and len(days) >= 2 and all(day in prices for day in days[-2:]):
        current = [fund_rows.get((venue, chart["code"], day)) for day in days[-2:]]
        if any(receipt is None for receipt in current):
            return "missing_fund_close_receipts", None
        if len(days[-2:]) != len(current) or any(
            receipt["currency"] != item["currency"] or abs(receipt["close"] - prices[day]) > 0.00051
            for day, receipt in zip(days[-2:], current)
        ):
            return "fund_close_disagreement", None
        evidence["paired_close_receipts"] = current
    return _as_alert(kind, identity, chart["code"], chart["name"], venue, days, prices, "pct", evidence)


def _rates_alerts(root, as_of, known, rules):
    try:
        pack = non_equity_rates.settlement_observations(root, known_at=known, include_curve_receipts=True)
    except (OSError, ValueError):
        return Counter(no_eligible_rate_archive=len(RATES)), []
    coverage, alerts = Counter(), []
    for key, (identifier, name, venue, release) in RATES.items():
        days = _completed_sessions(venue, as_of, rules, release=release)
        if not days:
            coverage["unverified_rate_calendar"] += 1
            continue
        observations = pack["series"].get(key, {})
        receipts = pack.get("curve_receipts", {}).get(key, {})
        prices = {day: value for day, value in observations.items() if _finite(value)}
        pair = [receipts.get(day) for day in days[-2:]]
        if len(pair) != 2 or any(not receipt or not re.fullmatch(r"[a-f0-9]{64}", receipt.get("response_sha256", ""))
                                or not (received := _stamp(receipt.get("received_at"))) or received > known
                                for receipt in pair):
            coverage["missing_dated_rate_receipts"] += 1
            continue
        status, alert = _as_alert("rate", identifier, key, name, venue, days, prices, "bp", {
            "rate_series": key, "archive_captured_at": pack["captured_at"], "paired_rate_receipts": pair,
            "price_basis": "same_official_constant_maturity_series",
        })
        coverage[status] += 1
        if alert:
            alerts.append(alert)
    return coverage, alerts


def build_alerts(root, *, cutoff=None, _focus_only=False):
    """Read the edition and identify unusually large moves without reassigning their causes."""
    root = Path(root).resolve()
    state = _read(root, STATE / "market_state.json")
    as_of = _stamp(state["as_of_cst"])
    known = _stamp(cutoff) if cutoff is not None else as_of
    if as_of is None or known is None or not as_of <= known <= datetime.now(CST):
        raise ValueError("观察时点须带时区，审计实收时限须介于正文截点和当前时间之间")
    rules = state.get("calendar_overrides") or []
    manifest = _read(root, STATE / "klines/manifest.json")

    @cache
    def sessions(venue):
        return _completed_sessions(venue, as_of, rules)

    @cache
    def shard(key):
        path = STATE / "klines" / manifest["shards"][key]["file"]
        try:
            body = (root / path).read_bytes()
            current = json.loads(body)
        except (OSError, ValueError):
            current, body = {}, b""
        return select_known_shard(root, path.as_posix(), current, sha256(body).hexdigest(), known.isoformat())

    catalog = [(chart, matched) for chart in manifest["catalog"] if (matched := _asset(chart))
               and (not _focus_only or matched[0] in {"stock", "fund"})]
    fund_days = {(venue, chart["code"], day) for chart, (kind, venue, _) in catalog if kind == "fund"
                 for day in sessions(venue)[-2:]}
    fund_rows = _fund_archive(root, known, fund_days, rules)
    coverage = defaultdict(Counter)
    alerts = []
    for chart, (kind, venue, identity) in catalog:
        selected, clock = shard(chart["shard"])
        status, alert = _cash_alert(selected, clock, chart, identity, kind, venue, sessions(venue), known, rules, fund_rows)
        coverage[kind][status] += 1
        if alert:
            alerts.append(alert)
    if not _focus_only:
        coverage["rate"], rate_alerts = _rates_alerts(root, as_of, known, rules)
        alerts.extend(rate_alerts)
    alerts.sort(key=lambda row: (-abs(row["move"]) / row["empirical_threshold"], row["asset_id"]))
    return {
        "edition_id": state["edition_id"], "as_of_cst": as_of.isoformat(), "source_cutoff": known.isoformat(),
        "retrospective": known > as_of, "coverage": {kind: dict(totals) for kind, totals in sorted(coverage.items())},
        "alerts": alerts,
    }


def lookup_focus(root, *, cutoff, cik_by_ticker=None):
    """Translate current alerts into supported exact issuer queries, excluding later observations."""
    state = _read(Path(root), STATE / "market_state.json")
    at = _stamp(cutoff)
    if at is None or at != _stamp(state["as_of_cst"]):
        return ()
    report = build_alerts(root, _focus_only=True)
    if (report["edition_id"] != state["edition_id"] or _stamp(report["as_of_cst"]) != at
            or report["retrospective"]):
        return ()
    result = []
    for alert in report["alerts"]:
        code, venue, kind = alert["code"], alert["venue"], alert["kind"]
        if kind not in ("stock", "fund"):
            continue
        if venue == "a-share":
            if kind == "stock":
                exchange = "sse" if code.startswith("6") else "bse" if code[0] in "489" else "szse"
            else:
                exchange = "sse" if code.startswith("5") else "szse"
        elif venue == "hk-stock":
            exchange, code = "hkex", code.removesuffix(".HK").zfill(5)
        elif venue == "us-stock":
            exchange, code = "us", code.replace(".", "-")
            cik = (cik_by_ticker or {}).get(code)
            if type(cik) is not int or not 0 < cik < 10**10:
                continue
            code = f"{code}@{cik:010d}"
        else:
            continue
        key = f"{exchange}_{kind}:{code}"
        if is_news_source_name(key) and key not in result:
            result.append(key)
    return tuple(result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--known-at", help="Audit only. Keep the original edition's target observations.")
    args = parser.parse_args(argv)
    print(json.dumps(build_alerts(args.root, cutoff=args.known_at), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

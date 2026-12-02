"""Select the event versions a model was allowed to see at its cutoff."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from itertools import chain
from math import isfinite
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
NON_DIRECTIONAL_STATES = frozenset({
    "rumor", "proposed", "scheduled", "delayed",
})
INACTIVE_STATES = frozenset({"denied", "withdrawn", "superseded"})
EVENT_STATES = NON_DIRECTIONAL_STATES | INACTIVE_STATES | {"confirmed", "effective"}
MAX_NEWS_AGE_DAYS = 45


def cutoff_time(value: str) -> datetime:
    if len(value) == 10:
        return datetime.combine(date.fromisoformat(value), time.max, tzinfo=CST)
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("Research cutoff must contain a timezone")
    return stamp.astimezone(CST)


def require_nonhistorical_override(requested: str | None, available: str | None) -> None:
    if requested and available and cutoff_time(requested) < cutoff_time(available):
        raise ValueError("指定历史截点缺少完整封存的市场评估输入")


def _explicit_time(value: str) -> datetime:
    if len(value) <= 10:
        raise ValueError("Exact event time must include a time and timezone")
    return cutoff_time(value)


def _known_time(item: dict) -> datetime | None:
    clocks = [item.get(key) for key in ("published_at", "available_at", "received_at", "retrieved_at")]
    stamps = [_explicit_time(value) for value in clocks if value]
    if stamps:
        return max(stamps)
    day = item.get("date_cst")
    clock = item.get("time_cst")
    if day and clock and re.fullmatch(r"\d\d:\d\d(?::\d\d)?", clock):
        return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), tzinfo=CST)
    return None


def _identity(item: dict) -> tuple[str, ...]:
    if item.get("event_id"):
        return ("event", str(item["event_id"]))
    title = str(item.get("headline") or item.get("title") or "")
    normalized = " ".join(unicodedata.normalize("NFKC", title).casefold().split())
    if normalized:
        return ("headline", str(item.get("date_cst", "")), normalized)
    return ("id", str(item.get("id", "")))


def policy_news(calendar: dict, cutoff: str, extra_news=(), *, include_inactive=False) -> list[dict]:
    """Return one visible revision per event. Legacy briefs retain day precision."""
    instant = cutoff_time(cutoff)
    edition_stamp = calendar.get("as_of_cst")
    verified_at_cutoff = bool(edition_stamp and cutoff_time(edition_stamp) <= instant)
    selected: dict[tuple[str, ...], tuple[int, int, datetime, dict]] = {}
    for item, origin in chain(
        ((item, "brief") for item in calendar.get("policy_briefs") or ()),
        ((item, "record") for item in calendar.get("event_records") or ()),
        ((item, "scenario") for item in extra_news or ()),
    ):
        if not isinstance(item, dict):
            continue
        if origin == "record" and event_record_error(item):
            continue
        try:
            seen = _known_time(item)
            precision = "timestamp" if seen else "day"
            day = date.fromisoformat(item["date_cst"]) if item.get("date_cst") else None
            if day and not instant.date() - timedelta(days=MAX_NEWS_AGE_DAYS) <= day <= instant.date():
                continue
            if seen is None:
                if day is None:
                    continue
                if origin == "brief":
                    if edition_stamp and not verified_at_cutoff:
                        continue
                    seen = cutoff_time(edition_stamp) if verified_at_cutoff else cutoff_time(day.isoformat())
                else:
                    # Day-only standalone material is usable after the stated day.
                    seen = cutoff_time(day.isoformat())
            if seen > instant:
                continue
            if day is None and seen.date() < instant.date() - timedelta(days=MAX_NEWS_AGE_DAYS):
                continue
            revision = int(item.get("revision", 0))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        result = {**item, "time_precision": precision}
        if origin == "brief" and item.get("id") == "us_rates_oil96_premarket_ai_20261202e":
            # The archived brief links only VIX, one filing and the ADP index.
            result["status"] = "rumor"
        if origin == "record":
            result["id"] = result.get("id") or str(result["event_id"])
            result["surprise"] = observed_surprise(result)
            if result["source_kind"] == "reporter" and news_status(result) in {"confirmed", "effective"}:
                result["status"] = "rumor"
                result["surprise"] = None
        if not day:
            result["date_cst"] = seen.date().isoformat()
        identity = _identity(result)
        if origin == "scenario":
            identity = ("scenario", *identity)
        priority = int(origin != "record" or result["source_kind"] != "reporter")
        # Once two numbered revisions are available, the version order decides
        # which facts still apply. A delayed embargo must not revive an older version.
        version = (priority, revision if result.get("event_id") else 0, seen)
        current = selected.get(identity)
        if current is None or version > current[:3]:
            selected[identity] = (*version, result)
    return [result for _, _, _, result in selected.values()
            if include_inactive or news_status(result) not in INACTIVE_STATES]


def news_status(item: dict) -> str:
    status = item.get("status")
    return str(status).strip().lower() if status else ""


def scheduled_events(calendar: dict, cutoff: str) -> list[dict]:
    """Select schedules known at the cutoff independently of the event's future date."""
    stop = cutoff_time(cutoff)
    edition_stamp = calendar.get("as_of_cst")
    edition_known = bool(edition_stamp and cutoff_time(edition_stamp) <= stop)
    visible = []
    for event in calendar.get("events") or ():
        if not isinstance(event, dict):
            continue
        try:
            official_at = event.get("announced_at")
            clocks = [_explicit_time(event[field]) for field in (
                "published_at", "available_at", "received_at", "retrieved_at",
            ) if event.get(field)]
            if official_at:
                clocks.append(_explicit_time(official_at))
            if (clocks and max(clocks) <= stop) or (not clocks and edition_known):
                visible.append(event)
        except (TypeError, ValueError):
            continue
    return visible


def _share_repurchase_error(item: dict) -> str | None:
    action = item["share_repurchase"]
    if not isinstance(action, dict):
        return "回购事实须为对象"
    if item.get("source_kind") not in {"issuer", "exchange", "authority"}:
        return "回购事实须有发行人、交易所或主管机关原文"
    instrument = action.get("instrument_id")
    if not isinstance(instrument, str) or not re.fullmatch(r"a-share:[0-9]{6}", instrument):
        return "回购事实须有明确 A 股标的"
    if action.get("purpose") not in ("employee_plan", "capital_reduction", "mixed", "other", "unknown"):
        return "回购用途无效"
    shares = action.get("repurchased_shares")
    cancelled = action.get("cancelled_shares")
    if type(shares) is not int or shares < 0:
        return "实际回购股数须为非负整数"
    if cancelled is not None and (type(cancelled) is not int or not 0 <= cancelled <= shares):
        return "已注销股数须属于同一回购方案且不大于实际回购股数"
    digest = action.get("document_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return "回购事实须有原件摘要"
    return None


def event_record_error(item: dict) -> str | None:
    """Check the identity, version, source, facts and clocks before storage."""
    if not isinstance(item, dict):
        return "事件须为对象"
    for key in ("event_id", "headline", "summary", "source_url", "published_at", "received_at"):
        if not isinstance(item.get(key), str) or not item[key].strip():
            return f"缺少 {key}"
    if type(item.get("revision")) is not int or item["revision"] < 1:
        return "revision 须为正整数"
    if news_status(item) not in EVENT_STATES:
        return "事件状态无效"
    if item.get("source_kind") not in {"authority", "issuer", "exchange", "reporter"}:
        return "来源类型无效"
    if not isinstance(item.get("affected_markets"), list) or not item["affected_markets"]:
        return "缺少受影响市场"
    if not all(isinstance(market, str) and market for market in item["affected_markets"]):
        return "受影响市场须为非空标识"
    exposures = item.get("exposures", [])
    if not isinstance(exposures, list):
        return "资产传导须为列表"
    for exposure in exposures:
        if not isinstance(exposure, dict):
            return "资产传导须为对象"
        if not all(isinstance(exposure.get(key), str) and exposure[key].strip()
                   for key in ("instrument_id", "mechanism", "invalidation")):
            return "资产传导缺少标的、机制或失效条件"
        if (exposure.get("direction") not in ("up", "down", "uncertain")
                or type(exposure.get("horizon_sessions")) is not int or exposure["horizon_sessions"] < 1):
            return "资产传导缺少有效方向或观察期限"
    if "share_repurchase" in item:
        problem = _share_repurchase_error(item)
        if problem:
            return problem
    try:
        source = urlsplit(item["source_url"])
        if source.scheme != "https" or not source.hostname or source.username or source.password:
            return "须提供 HTTPS 原始来源"
        if item.get("date_cst"):
            date.fromisoformat(item["date_cst"])
        if _explicit_time(item["received_at"]) < _explicit_time(item["published_at"]):
            return "实际收件早于首次公布"
        _known_time(item)
    except (ValueError, TypeError):
        return "事件时点或来源无效"
    return None


def observed_surprise(item: dict) -> float | None:
    """Use the expectation that was available before the confirmed release."""
    if news_status(item) not in {"confirmed", "effective"}:
        return None
    observation = item.get("actual")
    expectation = item.get("expectation")
    if not isinstance(observation, dict) or not isinstance(expectation, dict):
        return None
    try:
        source = urlsplit(expectation["source_url"])
        available = _explicit_time(expectation["available_at"])
        expect_clock = _known_time(expectation)
        observed_clock = _known_time(observation)
        if (not observation["unit"] or observation["unit"] != expectation["unit"]
                or observation["period"] != expectation["period"]
                or source.scheme != "https" or not source.hostname or source.username or source.password
                or (observed_clock is not None and observed_clock > _known_time(item))
                or max(available, expect_clock or available) >= _explicit_time(item["published_at"])):
            return None
        actual, expected = observation["value"], expectation["value"]
        if type(actual) not in (int, float) or type(expected) not in (int, float):
            return None
        result = actual - expected
        return result if isfinite(result) else None
    except (TypeError, ValueError, KeyError, OverflowError):
        return None


def document_visible(document: dict, cutoff: datetime, *, publication_zone: ZoneInfo | None = None) -> bool:
    """Index dates alone cannot establish an intraday availability time."""
    raw = next((document.get(field) for field in (
        "at", "published_at", "filed", "date", "printed_date",
    ) if document.get(field)), None)
    if not raw:
        return False
    zone = publication_zone or (ZoneInfo("America/New_York") if document.get("filed") else CST)

    def documented_time(value: str) -> datetime:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), time.max, tzinfo=zone)
        return _explicit_time(value)

    try:
        reported_at = (
            documented_time(raw[:10]) if document.get("precision") == "day" or len(raw) == 10
            else _explicit_time(raw)
        )
        known = [reported_at, *(
            documented_time(document[key]) for key in (
                "published_at", "available_at", "received_at", "retrieved_at",
            ) if document.get(key)
        )]
        return max(known) <= cutoff
    except (TypeError, ValueError):
        return False


def visible_disclosures(payload: dict | None, as_of: str) -> dict | None:
    if not payload:
        return payload
    cutoff = cutoff_time(as_of)
    captured_at = payload.get("captured_at")
    if captured_at and _explicit_time(captured_at) > cutoff:
        return None
    rows = [{
        **row,
        "documents": [doc for doc in row.get("documents") or ()
                      if document_visible(
                          doc, cutoff, publication_zone=ZoneInfo("America/New_York")
                          if str(row.get("key", "")).startswith("us-stock:") else CST,
                      )],
    } for row in payload.get("rows") or ()]
    return {**payload, "rows": rows}

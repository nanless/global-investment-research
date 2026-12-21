"""Select the event versions a model was allowed to see at its cutoff."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from itertools import chain
from math import isfinite
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from . import news_materials
from .time_cst import EDITION_ID_RE, EDITION_REVISION_PATTERN

if __package__ and "." in __package__:
    from ..source_links import is_policy_event_source
else:
    from source_links import is_policy_event_source

CST = ZoneInfo("Asia/Shanghai")
NON_DIRECTIONAL_STATES = frozenset({
    "rumor", "proposed", "scheduled", "delayed",
})
INACTIVE_STATES = frozenset({"denied", "withdrawn", "superseded", "cancelled", "canceled"})
EVENT_STATES = NON_DIRECTIONAL_STATES | INACTIVE_STATES | {"confirmed", "effective"}
MAX_NEWS_AGE_DAYS = 45
_EVIDENCE_CLOCKS = ("published_at", "available_at", "received_at", "retrieved_at", "known_at", "verified_at")
_EDITION_ID_RE = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_(0730|1130|1800){EDITION_REVISION_PATTERN}$")
_GOLD_TO_EQUITY_LAG_MAX = timedelta(hours=6)
_EDITION_PRE_WINDOW = timedelta(minutes=5)
_AUTHORITY_DOMAINS = ("gov", "gov.cn", "gov.hk", "gov.uk", "gov.au", "gov.sg", "govt.nz", "go.jp", "go.kr",
                      "gov.tw", "gov.in", "nic.in", "gc.ca", "gouv.fr", "admin.ch", "europa.eu",
                      "newyorkfed.org", "stlouisfed.org", "sfc.hk", "bankofengland.co.uk", "bankofcanada.ca",
                      "boj.or.jp", "bis.org", "imf.org", "worldbank.org", "oecd.org", "bok.or.kr",
                      "bundesbank.de", "banque-france.fr", "riksbank.se", "mas.gov.sg")
_EXCHANGE_DOMAINS = ("hkex.com.hk", "hkexnews.hk", "sse.com.cn", "szse.cn", "bse.cn", "cninfo.com.cn",
                     "sec.gov", "cboe.com", "nyse.com", "nasdaqtrader.com", "jpx.co.jp", "krx.co.kr",
                     "twse.com.tw", "nseindia.com", "bseindia.com", "euronext.com", "deutsche-boerse.com")
_ISSUER_SOURCES = {
    "us-stock:CRM": ("investor.salesforce.com",),
    "us-stock:NVDA": ("investor.nvidia.com", "blogs.nvidia.com", "nvidianews.nvidia.com"),
    "hk-stock:00388": ("hkex.com.hk",),
    "index-provider:MSCI": ("msci.com",),
    "survey-provider:ISM": ("ismworld.org",),
}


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


def evidence_time(item: dict, *, schedule: bool = False, include_verification: bool = True) -> datetime | None:
    """Return the latest explicit evidence clock, ignoring the scheduled occurrence time."""
    keys = (*_EVIDENCE_CLOCKS, "announced_at") if schedule else _EVIDENCE_CLOCKS
    stamps = {key: _explicit_time(item[key]) for key in keys if item.get(key) is not None}
    published = stamps.get("published_at", stamps.get("announced_at"))
    for field in ("received_at", "retrieved_at"):
        if published and field in stamps and stamps[field] < published:
            raise ValueError(f"{field} 早于公布时刻")
    if not include_verification:
        stamps.pop("verified_at", None)
    if "received_at" in stamps and any(
        stamps[field] < stamps["received_at"] for field in ("verified_at", "known_at") if field in stamps
    ):
        raise ValueError("首次知悉或核验时间早于收件")
    material = item.get("material")
    if include_verification and isinstance(material, dict) and "verified_at" in material:
        stamps["material_verified_at"] = _explicit_time(material["verified_at"])
    if stamps:
        return max(stamps.values())
    return None


def _known_time(item: dict, *, include_verification=True) -> datetime | None:
    explicit = evidence_time(item, include_verification=include_verification)
    day = item.get("date_cst")
    clock = item.get("time_cst")
    if day and clock and re.fullmatch(r"\d\d:\d\d(?::\d\d)?", clock):
        reported = datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), tzinfo=CST)
        return max(explicit, reported) if explicit else reported
    return explicit


def _calendar_time(calendar: dict) -> datetime | None:
    try:
        stamp = calendar.get("as_of_cst")
        return cutoff_time(stamp) if stamp else None
    except (TypeError, ValueError):
        return None


def _edition_slot_start(calendar: dict) -> datetime | None:
    edition_id = calendar.get("edition_id")
    if not isinstance(edition_id, str):
        return None
    match = _EDITION_ID_RE.fullmatch(edition_id.strip())
    if not match:
        return None
    day_part, hhmm = match.group(1), match.group(2)
    try:
        return datetime.combine(
            date.fromisoformat(day_part),
            time(int(hhmm[:2]), int(hhmm[2:])),
            tzinfo=CST,
        )
    except ValueError:
        return None


def _same_edition_lag_ok(
    calendar: dict,
    instant: datetime,
    edition_stamp: datetime | None,
    *,
    target_edition_id: str | None = None,
) -> bool:
    """Allow same-edition gold->equity lag (0..6h inside the edition slot window) without lookahead."""
    if edition_stamp is None:
        return False
    instant_cst = instant.astimezone(CST)
    edition_cst = edition_stamp.astimezone(CST)
    if instant_cst >= edition_cst:
        return False
    if (edition_cst - instant_cst) > _GOLD_TO_EQUITY_LAG_MAX:
        return False
    if instant_cst.date() != edition_cst.date():
        return False
    calendar_edition = calendar.get("edition_id")
    if target_edition_id is not None and calendar_edition != target_edition_id:
        return False
    slot_start = _edition_slot_start(calendar)
    if slot_start is None:
        return False
    window_start = slot_start - _EDITION_PRE_WINDOW
    window_end = slot_start + _GOLD_TO_EQUITY_LAG_MAX
    return window_start <= instant_cst <= edition_cst <= window_end


def _identity(item: dict) -> tuple[str, ...]:
    if item.get("event_id"):
        return ("event", str(item["event_id"]))
    title = str(item.get("headline") or item.get("title") or "")
    normalized = " ".join(unicodedata.normalize("NFKC", title).casefold().split())
    if normalized:
        return ("headline", str(item.get("date_cst", "")), normalized)
    return ("id", str(item.get("id", "")))


def policy_news(calendar: dict, cutoff: str, extra_news=(), *, include_inactive=False,
                max_age_days: int | None = MAX_NEWS_AGE_DAYS, purpose="context", evidence_root=None,
                material_reader=None, legacy_replay=False, target_edition_id: str | None = None) -> list[dict]:
    """Select visible event heads, with opt-in source verification for formal model direction."""
    if purpose not in ("context", "direction") or (evidence_root is not None and material_reader is not None):
        raise ValueError("新闻用途或原件读取方式无效")
    read = material_reader
    if evidence_root is not None:
        read = lambda path: news_materials.read_material(evidence_root, path)
    version = calendar.get("edition_id")
    restore_legacy = (legacy_replay is True and isinstance(version, str)
                      and EDITION_ID_RE.fullmatch(version)
                      and version[:15] < news_materials.FIRST_EDITION)
    instant = cutoff_time(cutoff)
    oldest = instant.date() - timedelta(days=max_age_days) if max_age_days is not None else date.min
    edition_stamp = _calendar_time(calendar)
    edition_at_or_before = bool(edition_stamp and edition_stamp <= instant)
    records = [record for record in calendar.get("event_records") or ()
               if not event_record_error(record, validate_materials=False)]
    records = _related_revisions(records)
    visible_event_ids = {record["event_id"] for record in records
                         if record["source_kind"] != "reporter" and record_available_at(record) <= instant}
    selected: dict[tuple[str, ...], tuple[int, int, datetime, dict, dict | None]] = {}
    for item, origin in chain(
        ((item, "brief") for item in calendar.get("policy_briefs") or ()),
        ((item, "record") for item in records),
        ((item, "scenario") for item in extra_news or ()),
    ):
        if not isinstance(item, dict):
            continue
        if purpose == "direction" and (origin == "scenario" or (origin == "brief" and not restore_legacy)):
            continue
        try:
            # A calendar compiled after an earlier track cannot prove that a public
            # timestamp was already known by that track. Require a project clock.
            if origin == "brief":
                if (calendar.get("as_of_cst") and not edition_at_or_before
                        and not any(item.get(k) for k in ("received_at", "retrieved_at", "known_at", "verified_at"))):
                    continue
                if item.get("receipt_sha256"):
                    if read is None:
                        continue
                    news_materials.verify_brief_receipt(item, read)
            seen = record_available_at(item) if origin == "record" else _known_time(item)
            precision = "timestamp" if item.get("published_at") or item.get("time_cst") else "day"
            if item.get("source_publication_precision") == "day":
                precision = "day"
            day = date.fromisoformat(item["date_cst"]) if item.get("date_cst") else None
            if day and (day > instant.date() or (origin != "record" and day < oldest)):
                continue
            if seen is None:
                if day is None:
                    continue
                if origin == "brief":
                    seen = edition_stamp if edition_at_or_before else cutoff_time(day.isoformat())
                else:
                    # Day-only standalone material is usable after the stated day.
                    seen = cutoff_time(day.isoformat())
            if seen > instant:
                continue
            if day is None and origin != "record" and seen.date() < oldest:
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
        if (origin == "brief" and not result.get("event_id") and isinstance(result.get("id"), str)
                and result["id"] in visible_event_ids):
            identity = ("event", result["id"])
        if origin == "scenario":
            identity = ("scenario", *identity)
        priority = 1 if origin != "record" else 0 if result["source_kind"] == "reporter" else 2
        # Once two numbered revisions are available, the version order decides
        # which facts still apply. A delayed embargo must not revive an older version.
        version = (priority, revision if result.get("event_id") else 0, seen)
        current = selected.get(identity)
        if current is None or version > current[:3]:
            selected[identity] = (*version, result, item if origin == "record" else None)
    output = []
    for priority, _, _, result, record in selected.values():
        status = news_status(result)
        if (purpose == "context" and record and record["source_kind"] != "reporter"
                and record_available_at(record).date().isoformat() >= news_materials.FIRST_EDITION[:10]):
            roles = news_materials.checked_material_roles(record, read)
            result["material_status"] = "verified" if "primary" in roles else "unverified"
            if result.get("surprise") is not None and not _surprise_material_verified(record, roles):
                result["surprise"] = None
            if "primary" not in roles and status in INACTIVE_STATES | {"delayed"}:
                result["reported_status"] = status
                result["status"] = status = "proposed"
        if not include_inactive and status in INACTIVE_STATES:
            continue
        if purpose == "direction" and (priority == 0 or status in NON_DIRECTIONAL_STATES | INACTIVE_STATES):
            continue
        old_style = "effect" not in result and "material" not in result
        if purpose == "direction" and not (restore_legacy and old_style):
            if (record is None or status not in {"confirmed", "effective"}
                    or news_materials.effect_state(result.get("effect"), instant) != "active"):
                continue
            roles = news_materials.checked_material_roles(record, read)
            if "primary" not in roles:
                continue
            if result.get("surprise") is not None and not _surprise_material_verified(record, roles):
                result["surprise"] = None
        elif date.fromisoformat(result["date_cst"]) < oldest and not (
            purpose == "context" and isinstance(effect := result.get("effect"), dict)
            and effect.get("kind") == "policy" and news_materials.effect_state(effect, instant) == "active"
        ):
            continue
        output.append(result)
    return output


def _surprise_material_verified(record, roles):
    actual_source = record["actual"].get("source_url", record["source_url"])
    return {"primary", "expectation"} <= roles and ("actual" in roles or actual_source == record["source_url"])


def record_available_at(item):
    """Use the same point-in-time clock for selection and editorial evidence."""
    try:
        return _known_time(item)
    except (TypeError, ValueError, OverflowError):
        # A broken proof cannot revive the previous revision once this version's
        # publication and receipt are already visible.
        return _known_time(item, include_verification=False)


def _related_revisions(records):
    """Preserve stored order while rejecting unrelated official supersessions."""
    official_heads = {}
    accepted = set()
    for row in sorted(records, key=lambda item: item["revision"]):
        if row["source_kind"] != "reporter":
            previous = official_heads.get(row["event_id"])
            if previous is None and news_materials.is_modern_event(row) and news_status(row) in INACTIVE_STATES | {"delayed"}:
                continue
            if news_materials.needs_amendment(previous, row) and news_materials.amendment_error(previous, row):
                continue
            official_heads[row["event_id"]] = row
        accepted.add(id(row))
    return [row for row in records if id(row) in accepted]


def news_status(item: dict) -> str:
    status = item.get("status")
    return str(status).strip().lower() if status else ""


def schedule_visible(event: object, cutoff: datetime, *, legacy_known: bool = False) -> bool:
    """An upcoming time is usable only once its active schedule is known."""
    if not isinstance(event, dict) or news_status(event) not in {"", "scheduled", "confirmed", "effective"}:
        return False
    try:
        known = evidence_time(event, schedule=True)
        return known <= cutoff if known else legacy_known
    except (TypeError, ValueError):
        return False


def scheduled_events(calendar: dict, cutoff: str, *, evidence_root=None, material_reader=None,
                     target_edition_id: str | None = None) -> list[dict]:
    """Select active schedules at the cutoff independently of the future occurrence date."""
    stop = cutoff_time(cutoff)
    edition_stamp = _calendar_time(calendar)
    edition_known = (
        bool(edition_stamp and edition_stamp <= stop)
        or _same_edition_lag_ok(calendar, stop, edition_stamp, target_edition_id=target_edition_id)
    )
    read = material_reader
    if evidence_root is not None:
        read = lambda path: news_materials.read_material(evidence_root, path)
    by_revision = {(row["event_id"], row["revision"]): row for row in calendar.get("event_records") or ()
                   if not event_record_error(row, validate_materials=False)}
    inactive = set()
    for row in policy_news(calendar, cutoff, include_inactive=True, max_age_days=None, material_reader=read,
                           target_edition_id=target_edition_id):
        if row.get("source_kind") not in {"authority", "exchange", "issuer"} or news_status(row) not in INACTIVE_STATES | {"delayed"}:
            continue
        original = by_revision.get((row.get("event_id"), row.get("revision")))
        if original is None:
            continue
        historical = ("material" not in original
                      and cutoff_time(original["received_at"]).date().isoformat() < news_materials.FIRST_EDITION[:10])
        if historical or "primary" in news_materials.checked_material_roles(original, read):
            inactive.add(row["event_id"])
    return [event for event in calendar.get("events") or ()
            if schedule_visible(event, stop, legacy_known=edition_known)
            and str(event.get("event_id", "")) not in inactive]


def _matches_domain(url: str, domains: tuple[str, ...]) -> bool:
    host = urlsplit(url).hostname or ""
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def source_document_url(url: object) -> str:
    """Identify the same direct HTTPS document across common tracking variants."""
    if not is_policy_event_source(url):
        return ""
    if release := rbi_release_id(url):
        return f"https://rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid={release}"
    parsed = urlsplit(url)
    query = sorted((key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                   if key.lower() not in {"fbclid", "gclid", "ref", "source"} and not key.lower().startswith("utm_"))
    return urlunsplit(("https", parsed.hostname.removeprefix("www."), parsed.path.rstrip("/"), urlencode(query), ""))


def rbi_release_id(url: object) -> str:
    """Identify a direct Reserve Bank of India public release, apart from its listings."""
    if not is_policy_event_source(url):
        return ""
    parts = urlsplit(url)
    if parts.hostname not in {"rbi.org.in", "www.rbi.org.in"}:
        return ""
    path = parts.path.lower()
    if path not in {"/scripts/bs_pressreleasedisplay.aspx", "/scripts/fs_pressrelease.aspx"}:
        return ""
    query = parse_qs(parts.query, keep_blank_values=True)
    release = query.pop("prid", [])
    function = query.pop("fn", []) if path.endswith("/fs_pressrelease.aspx") else []
    if (query or len(release) != 1 or not re.fullmatch(r"[1-9]\d{3,7}", release[0])
            or (function and (len(function) != 1 or not re.fullmatch(r"\d{1,5}", function[0])))):
        return ""
    return release[0]


def event_source_valid(url: object, kind: str, issuer_id: str | None = None) -> bool:
    """Check exact citations against the stated source category where the category has a registry."""
    if not is_policy_event_source(url):
        return False
    if kind == "authority":
        parts = urlsplit(url)
        if rbi_release_id(url) or (parts.hostname == "rbidocs.rbi.org.in" and not parts.query
                                   and re.fullmatch(r"/rdocs/PressRelease/PDFs/PR[A-Z0-9]+\.PDF", parts.path, re.I)):
            return True
        return _matches_domain(url, _AUTHORITY_DOMAINS)
    if kind == "exchange":
        return _matches_domain(url, _EXCHANGE_DOMAINS)
    if kind == "issuer":
        if issuer_id is not None:
            return isinstance(issuer_id, str) and _matches_domain(url, _ISSUER_SOURCES.get(issuer_id, ()))
        return any(_matches_domain(url, domains) for domains in _ISSUER_SOURCES.values())
    return kind == "reporter"


def _share_repurchase_error(item: dict) -> str | None:
    action = item["share_repurchase"]
    if not isinstance(action, dict):
        return "回购事实须为对象"
    instrument = action.get("instrument_id")
    if not isinstance(instrument, str) or not re.fullmatch(r"a-share:[0-9]{6}", instrument):
        return "回购事实须有明确 A 股标的"
    url = item.get("source_url")
    code = instrument.split(":")[1]
    kind = item.get("source_kind")
    if kind == "issuer":
        if not event_source_valid(url, kind, instrument):
            return "回购事实须绑定该标的的发行人原文"
    elif kind == "exchange" and event_source_valid(url, kind):
        path = urlsplit(url).path
        filename = path.rsplit("/", 1)[-1]
        if _matches_domain(url, ("sse.com.cn",)):
            valid = "/disclosure/listedinfo/announcement/" in path and filename.startswith(f"{code}_")
        elif _matches_domain(url, ("szse.cn",)):
            valid = code.startswith(("0", "3")) and "/finalpage/" in path
        else:
            valid = _matches_domain(url, ("cninfo.com.cn", "bse.cn")) and "/finalpage/" in path
        if not valid or not filename.lower().endswith(".pdf"):
            return "回购事实须有对应标的的交易所披露文件"
    else:
        return "回购事实须有独立核对的发行人或境内披露原文"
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


def event_record_error(item: dict, *, validate_materials: bool = True) -> str | None:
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
    if validate_materials and "material" in item and (problem := news_materials.material_error(item)):
        return problem
    if validate_materials and "effect" in item and (problem := news_materials.effect_error(item["effect"])):
        return problem
    try:
        if not event_source_valid(item["source_url"], item["source_kind"], item.get("issuer_id")):
            return "须提供与来源类型相符的 HTTPS 原始来源"
        if item.get("date_cst"):
            date.fromisoformat(item["date_cst"])
        if _explicit_time(item["received_at"]) < _explicit_time(item["published_at"]):
            return "实际收件早于首次公布"
        _known_time(item, include_verification=validate_materials)
    except (ValueError, TypeError):
        return "事件时点或来源无效"
    return None


def observed_surprise(item: dict) -> float | None:
    """Use the expectation that was available before the confirmed release."""
    kind = item.get("source_kind")
    parent_source = item.get("source_url")
    if news_status(item) not in {"confirmed", "effective"} or kind not in {"authority", "exchange", "issuer"}:
        return None
    if not event_source_valid(parent_source, kind, item.get("issuer_id")):
        return None
    observation = item.get("actual")
    expectation = item.get("expectation")
    if not isinstance(observation, dict) or not isinstance(expectation, dict):
        return None
    try:
        if news_materials.is_modern_event(item) and not news_materials.measurement_identity_valid(item):
            return None
        forecast_source = source_document_url(expectation.get("source_url"))
        if not forecast_source:
            return None
        actual_source = observation.get("source_url", parent_source)
        actual_document = source_document_url(actual_source)
        parent_document = source_document_url(parent_source)
        if forecast_source in {actual_document, parent_document}:
            return None
        if actual_document != parent_document and not any(
            event_source_valid(actual_source, source_kind) for source_kind in ("authority", "exchange")
        ):
            return None
        available = _explicit_time(expectation["available_at"])
        expect_clock = _known_time(expectation)
        observed_clock = _known_time(observation)
        release_known = evidence_time(item)
        observed_day = date.fromisoformat(observation["date_cst"]) if observation.get("date_cst") else None
        expected_day = date.fromisoformat(expectation["date_cst"]) if expectation.get("date_cst") else None
        released = _explicit_time(item["published_at"])
        if item.get("source_publication_precision") == "day":
            release_day = date.fromisoformat(item["date_cst"]) if item.get("date_cst") else released.date()
            released = datetime.combine(release_day, time.min, tzinfo=CST)
        if (any(not isinstance(observation.get(key), str) or not observation[key].strip()
                or observation[key] != expectation.get(key) for key in ("unit", "period"))
                or (actual_document != parent_document and observed_clock is None)
                or (observed_clock is not None and observed_clock > release_known)
                or (observed_day is not None and observed_day > release_known.date())
                or (expected_day is not None and expected_day > available.date())
                or max(available, expect_clock or available) >= released):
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

"""Capture and resolve official ETF primary and secondary trading evidence separately."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timezone
from functools import lru_cache
from hashlib import sha256
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

if __package__:
    from .gir_core.calendars import MAINLAND_CASH_CLOSURES
    from .gir_core.observations import bound_shard_if_available
    from .gir_core.time_cst import CST
    from .quote_sessions import closing_quote_available, regular_close_for_day
    from .state_transaction import install_locked, state_write_lock
else:
    from gir_core.calendars import MAINLAND_CASH_CLOSURES
    from gir_core.observations import bound_shard_if_available
    from gir_core.time_cst import CST
    from quote_sessions import closing_quote_available, regular_close_for_day
    from state_transaction import install_locked, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/fund_execution_status")
PCF = "https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode="
PCF_SPEC = "https://star.sse.com.cn/services/tradingtech/data/c/10831317/files/3a5b2285a65f40b5a571547b9869c92d.pdf#page=15"
CLOCK_FORMAT = "%Y%m%dT%H%M%S.%fZ"
MAX_BYTES = 2 * 1024 * 1024
PRIMARY = "primary_creation_redemption"
SECONDARY = "secondary_trading"
SECONDARY_OPEN_CONFIRMED = "open_confirmed"
SECONDARY_SUSPENDED = "suspended"
SECONDARY_UNVERIFIED = "unverified_no_halt_notice"
SECONDARY_STATUSES = frozenset({
    SECONDARY_OPEN_CONFIRMED,
    SECONDARY_SUSPENDED,
    SECONDARY_UNVERIFIED,
})
KLINE_SHARD_FILES = ("etfs_onshore.json", "etfs_crossborder.json")
SWITCH = {"0": (False, False), "1": (True, True), "2": (True, False), "3": (False, True)}
PCF_LIMITS = (
    "CreationLimit", "RedemptionLimit", "NetCreationLimit", "NetRedemptionLimit",
    "NetCreationLimitPerAcct", "NetRedemptionLimitPerAcct", "CreationLimitPerAcct", "RedemptionLimitPerAcct",
)
NOTICE_PATHS = {
    "etf.sse.com.cn": r"/disclosure/ssenotice/c/c_(\d{8})_\d+\.shtml",
    "www.sse.com.cn": r"/disclosure/announcement/general/c/c_(\d{8})_\d+\.shtml",
}
HALT = re.compile(
    r"(?:根据[^，。；]+申请，)?本所于(?P<day>\d{4}年\d{1,2}月\d{1,2}日)"
    r"(?P<window>盘中即时起至收市|开市起至当日\d{1,2}[:：]\d{2})"
    r"暂停[^。；]+?[（(]证券代码[:：](?P<code>5\d{5})[）)]交易业务。"
)


def _sse_code(code):
    if not isinstance(code, str) or not re.fullmatch(r"5\d{5}", code):
        raise ValueError("证券代码超出本入口覆盖的上交所基金范围")
    return code


def _aware(value):
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("基金状态核对时点须带时区")
    return stamp


def _receipt_stamp(value):
    return _aware(value).astimezone(timezone.utc).strftime(CLOCK_FORMAT)


def _parse_iso_or_compact_date(value: str) -> date:
    s = str(value).strip()
    if len(s) == 8 and s.isdigit():
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    return date.fromisoformat(s)


def _notice_date(url):
    source = urlsplit(url)
    rule = NOTICE_PATHS.get(source.netloc)
    match = re.fullmatch(rule, source.path) if rule else None
    if source.scheme != "https" or not match or source.query or source.fragment:
        raise ValueError("需要上交所的停牌公告原始地址")
    return _parse_iso_or_compact_date(match[1])


def _parse_pcf(raw, code, receipt_time):
    doc = ElementTree.fromstring(raw)
    if doc.tag != "SSEPortfolioCompositionFile":
        raise ValueError("上交所原件缺少 ETF 申购赎回清单根节点")

    def field(name, *, optional=False):
        items = doc.findall(name)
        if not items and optional:
            return None
        if len(items) != 1 or items[0].text is None:
            raise ValueError(f"申赎文件字段缺失或重复 {name}")
        return items[0].text.strip()

    trade_day, prior_day = field("TradingDay"), field("PreTradingDay")
    if not all(re.fullmatch(r"\d{8}", value) for value in (trade_day, prior_day)):
        raise ValueError("申赎清单日期格式无效")
    day, pre_day = _parse_iso_or_compact_date(trade_day), _parse_iso_or_compact_date(prior_day)
    switch = field("CreationRedemptionSwitch")
    unit = field("CreationRedemptionUnit")
    if (field("FundInstrumentID") != code or switch not in SWITCH or not re.fullmatch(r"[1-9]\d{0,7}", unit)
            or pre_day >= day or day > receipt_time.astimezone(CST).date()
            or not closing_quote_available(day.isoformat(), "a-share", day.isoformat())):
        raise ValueError("申赎清单代码、交易日或申赎开关无效")
    limits = {}
    for name in PCF_LIMITS:
        value = field(name, optional=True)
        if value is not None:
            if not re.fullmatch(r"\d{1,12}", value) or int(value) < int(unit):
                raise ValueError(f"申赎份额限额无效 {name}")
            limits[name] = int(value)
    creation, redemption = SWITCH[switch]
    return {"session_date": day.isoformat(), "prior_nav_date": pre_day.isoformat(),
            "status": "documented", "creation_allowed": creation, "redemption_allowed": redemption,
            "switch_code": switch,
            "minimum_unit_shares": int(unit), "limits_shares": limits, "specification_url": PCF_SPEC}


class _Paragraphs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.active = True
            self.parts = []

    def handle_endtag(self, tag):
        if tag == "p" and self.active:
            self.paragraphs.append("".join(self.parts))
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def _parse_halt(raw, code, url, receipt_time):
    notice_day = _notice_date(url)
    paragraphs = _Paragraphs()
    paragraphs.feed(raw.decode("utf-8-sig"))
    matches = [match for text in paragraphs.paragraphs if (match := HALT.fullmatch("".join(text.split())))]
    if len(matches) != 1 or matches[0]["code"] != code:
        raise ValueError("停牌公告缺少与证券代码相符的交易所明确指令")
    match = matches[0]
    day = datetime.strptime(match["day"], "%Y年%m月%d日").date()
    if (notice_day > min(day, receipt_time.astimezone(CST).date())
            or not closing_quote_available(day.isoformat(), "a-share", day.isoformat())):
        raise ValueError("公告日、停牌交易日或收件日不符")
    if match["window"] == "盘中即时起至收市":
        start_basis = "intraday_immediate"
        end = regular_close_for_day("a-share", day)
    else:
        start_basis = "session_open_unspecified"
        end = time.fromisoformat(match["window"].split("当日")[1].replace("：", ":").zfill(5))
        if not time(9, 15) < end <= regular_close_for_day("a-share", day):
            raise ValueError("停牌公告的复牌时刻超出普通交易时段")
    return {"session_date": day.isoformat(), "status": "suspension_recorded",
            "notice_date": notice_day.isoformat(), "effective_start_at": None, "effective_start_basis": start_basis,
            "effective_end_at": datetime.combine(day, end, CST).isoformat(), "open_verified": False}


def _verified_record(raw, *, code, url, received_at, kind):
    _sse_code(code)
    clock = _aware(received_at)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("基金状态原件缺失或超长")
    if kind == PRIMARY and url == PCF + code:
        details = _parse_pcf(raw, code, clock)
    elif kind == SECONDARY:
        details = _parse_halt(raw, code, url, clock)
    else:
        raise ValueError("基金状态来源与用途不符")
    return {"version": 1, "venue": "sse", "code": code, "kind": kind, "details": details,
            "source": {"url": url, "received_at": clock.isoformat(),
                       "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw)}}


def _private_archive(archive, root):
    archive = archive.expanduser().resolve()
    if archive.is_relative_to(root.resolve()) or any((p / ".git").exists() for p in (archive, *archive.parents)):
        raise ValueError("原始响应须存入仓库外私有目录")
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    if archive.stat().st_mode & 0o077:
        raise ValueError("原始响应目录仅可向所属用户开放")
    return archive


def capture(root, code, archive, *, notice_url=None):
    """Receive and archive a current SSE PCF or one identified SSE suspension notice."""
    _sse_code(code)
    if notice_url:
        _notice_date(notice_url)
    archive = _private_archive(archive, root)
    kind, url = (SECONDARY, notice_url) if notice_url else (PRIMARY, PCF + code)
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.sse.com.cn/"})
    with urlopen(request, timeout=15) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("上交所原始地址未成功返回原件")
        raw = response.read(MAX_BYTES + 1)
    received = datetime.now(timezone.utc)
    record = _verified_record(raw, code=code, url=url, received_at=received, kind=kind)
    source = record["source"]
    original = archive / (source["source_sha256"] + ".response")
    try:
        with os.fdopen(os.open(original, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(raw)
    except FileExistsError:
        if original.read_bytes() != raw:
            raise ValueError("既有基金状态私存原件摘要不符")
    payload = (json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    destination = root / DIR / "sse" / code / _receipt_stamp(received) / (sha256(payload).hexdigest() + ".json")
    with state_write_lock(root):
        install_locked(root, [(destination, payload)])
    return record


def _load_receipt(path, code, stamp):
    data = path.read_bytes()
    if sha256(data).hexdigest() != path.stem:
        raise ValueError("基金状态收件摘要不符")
    record = json.loads(data)
    source = record["source"]
    kind = record["kind"]
    url = source["url"]
    if (record["version"] != 1 or record["venue"] != "sse" or record["code"] != code
            or not re.fullmatch(r"[a-f0-9]{64}", source["source_sha256"]) or not 0 < source["byte_length"] <= MAX_BYTES
            or _receipt_stamp(source["received_at"]) != stamp):
        raise ValueError("基金状态收件时点或身份不符")
    details = record["details"]
    directions = details.get("creation_allowed"), details.get("redemption_allowed")
    if (kind == PRIMARY and url == PCF + code and details["status"] == "documented"
            and all(type(direction) is bool for direction in directions)
            and directions == SWITCH.get(details.get("switch_code"))):
        return record
    if (kind == SECONDARY and details["status"] == "suspension_recorded" and details["open_verified"] is False
            and _notice_date(url).isoformat() == details["notice_date"]):
        return record
    raise ValueError("基金状态收件来源与作用范围不符")


def verify_raw(record, archive):
    """Reproduce one receipt from the privately held original without network access."""
    source = record["source"]
    digest = source["source_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("基金状态原件摘要无效")
    raw = (archive / (digest + ".response")).read_bytes()
    rebuilt = _verified_record(raw, code=record["code"], url=source["url"],
                               received_at=source["received_at"], kind=record["kind"])
    if (record["kind"] == SECONDARY and "effective_start_basis" not in record["details"]
            and rebuilt["details"]["effective_start_basis"] == "intraday_immediate"):
        del rebuilt["details"]["effective_start_basis"]
    if rebuilt != record:
        raise ValueError("基金状态记录与私存原件不符")
    return rebuilt


@lru_cache(maxsize=8)
def _load_kline_shard(path_str: str, mtime_ns: int):
    del mtime_ns
    try:
        data = json.loads(Path(path_str).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _open_confirmed_record(session_day: str, kline_vol: dict[str, object]) -> dict[str, object]:
    """Build the standardized secondary-trading confirmation record from verified kline volume."""
    return {
        "status": SECONDARY_OPEN_CONFIRMED,
        "secondary_status": SECONDARY_OPEN_CONFIRMED,
        "open_verified": True,
        "session_date": session_day,
        "kline_volume": kline_vol["volume"],
        "kline_source": kline_vol["shard"],
        "verification_basis": "verified_kline_volume_no_halt_notice",
    }


def _verified_kline_session_volume(root: Path, code: str, session_day: str, horizon: datetime):
    """Confirm active secondary-market trading on a completed session via positive kline volume."""
    try:
        day = date.fromisoformat(session_day)
    except ValueError:
        return None
    if session_day in MAINLAND_CASH_CLOSURES.get(day.year, ()):
        return None
    if not closing_quote_available(session_day, "a-share", horizon.isoformat()):
        return None
    klines_dir = Path(root) / "equity" / "state" / "klines"
    if not klines_dir.is_dir():
        return None
    sym_key = f"etf_{code}"
    for shard_name in KLINE_SHARD_FILES:
        shard_path = klines_dir / shard_name
        if not shard_path.is_file():
            continue
        try:
            mtime_ns = shard_path.stat().st_mtime_ns
        except OSError:
            continue
        shard = _load_kline_shard(str(shard_path.resolve()), mtime_ns)
        bounded = bound_shard_if_available(shard, horizon)
        series = bounded.get("series")
        if not isinstance(series, dict):
            continue
        entry = series.get(sym_key)
        if not isinstance(entry, dict) or entry.get("has_volume") is False:
            continue
        for bar in reversed(entry.get("bars") or ()):
            if not isinstance(bar, (list, tuple)) or len(bar) < 6:
                continue
            if str(bar[0]) != session_day:
                continue
            close_val, vol_val = bar[4], bar[5]
            if (type(close_val) in (int, float) and math.isfinite(close_val) and close_val > 0
                    and type(vol_val) in (int, float) and math.isfinite(vol_val) and vol_val > 0):
                return {
                    "session_date": session_day,
                    "volume": vol_val,
                    "close": close_val,
                    "provider": entry.get("provider"),
                    "shard": shard_name,
                }
            break
    return None


def classify_secondary_trading(secondary) -> str:
    """Normalize any secondary-trading record into the 3-state enum."""
    if not isinstance(secondary, dict):
        return SECONDARY_UNVERIFIED
    sec_st = str(secondary.get("secondary_status") or "").strip().lower()
    raw_st = str(secondary.get("status") or "").strip().lower()
    if sec_st == SECONDARY_SUSPENDED or raw_st in {"suspended", "suspension_recorded", "halted"}:
        return SECONDARY_SUSPENDED
    if secondary.get("open_verified") is True or sec_st == SECONDARY_OPEN_CONFIRMED or raw_st in {"open_confirmed", "open"}:
        return SECONDARY_OPEN_CONFIRMED
    return SECONDARY_UNVERIFIED


def enrich_execution_evidence(root, code, execution, cutoff, *, session_day=None):
    """Apply clean 3-state secondary-trading resolution (including kline volume check) to an execution view."""
    base = dict(execution) if isinstance(execution, dict) else {}
    sec = dict(base.get(SECONDARY) or {})
    state = classify_secondary_trading(sec)
    if state == SECONDARY_SUSPENDED:
        sec["secondary_status"] = SECONDARY_SUSPENDED
        sec["open_verified"] = False
        base[SECONDARY] = sec
        return base
    if state == SECONDARY_OPEN_CONFIRMED:
        sec["secondary_status"] = SECONDARY_OPEN_CONFIRMED
        sec["open_verified"] = True
        base[SECONDARY] = sec
        return base

    # Unverified and no recorded halt notice: check verified exchange kline volume for unintegrated venues (e.g., SZSE).
    if (base.get("exchange") == "szse" and base.get("status") == "source_not_integrated"
            and isinstance(code, str) and re.fullmatch(r"1\d{5}", code) and cutoff):
        try:
            horizon = _aware(cutoff)
            day = date.fromisoformat(
                session_day or base.get("session_date") or horizon.astimezone(CST).date().isoformat()
            ).isoformat()
            kline_vol = _verified_kline_session_volume(Path(root), code, day, horizon)
        except (OSError, TypeError, ValueError):
            kline_vol = None
        if kline_vol is not None:
            sec.update(_open_confirmed_record(day, kline_vol))
            base[SECONDARY] = sec
            return base

    sec.setdefault("status", SECONDARY_UNVERIFIED)
    if sec.get("status") == "unknown":
        sec["status"] = SECONDARY_UNVERIFIED
    sec["secondary_status"] = SECONDARY_UNVERIFIED
    sec["open_verified"] = False
    base[SECONDARY] = sec
    return base


def resolve(root, code, cutoff, *, venue="sse", session_day=None):
    """Resolve separate evidence for a specified session using actual receipt time."""
    horizon = _aware(cutoff)
    day = session_day or horizon.astimezone(CST).date().isoformat()
    day = date.fromisoformat(day).isoformat()
    states = {
        PRIMARY: {"status": "unknown"},
        SECONDARY: {
            "status": SECONDARY_UNVERIFIED,
            "secondary_status": SECONDARY_UNVERIFIED,
            "open_verified": False,
        },
    }
    if venue == "szse" and isinstance(code, str) and re.fullmatch(r"1\d{5}", code):
        kline_vol = _verified_kline_session_volume(Path(root), code, day, horizon)
        if kline_vol is not None:
            states[SECONDARY] = _open_confirmed_record(day, kline_vol)
        return states
    if venue != "sse" or not isinstance(code, str) or not re.fullmatch(r"5\d{5}", code):
        return states
    folder = Path(root) / DIR / "sse" / code
    resolved_kinds = set()
    for group in sorted(folder.iterdir(), reverse=True) if folder.is_dir() else ():
        if (not re.fullmatch(r"\d{8}T\d{6}\.\d{6}Z", group.name)
                or datetime.strptime(group.name, CLOCK_FORMAT).replace(tzinfo=timezone.utc) > horizon):
            continue
        matching = {}
        for path in sorted(group.glob("*.json")):
            record = _load_receipt(path, code, group.name)
            kind, details = record["kind"], record["details"]
            if details["session_date"] == day and kind not in resolved_kinds:
                if kind in matching and matching[kind]["details"] != details:
                    raise ValueError("同一收件时间的同类基金状态相互矛盾")
                matching.setdefault(kind, record)
        for kind, record in matching.items():
            entry = {**record["details"], "source": record["source"]}
            if kind == SECONDARY:
                entry["secondary_status"] = classify_secondary_trading(entry)
            states[kind] = entry
            resolved_kinds.add(kind)
        if PRIMARY in resolved_kinds and SECONDARY in resolved_kinds:
            break
    if SECONDARY not in resolved_kinds:
        kline_vol = _verified_kline_session_volume(Path(root), code, day, horizon)
        if kline_vol is not None:
            states[SECONDARY] = _open_confirmed_record(day, kline_vol)
    return states


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    receive = commands.add_parser("capture", help="接收上交所申赎清单或一份指定的停牌公告")
    receive.add_argument("--code", required=True)
    receive.add_argument("--private-archive", type=Path, required=True)
    receive.add_argument("--notice-url")
    lookup = commands.add_parser("resolve", help="按真实收件截止分别核对指定交易日的两种证据")
    lookup.add_argument("--code", required=True)
    lookup.add_argument("--known-at", required=True)
    lookup.add_argument("--session-day")
    verify = commands.add_parser("verify", help="用私存原件断网复算一条收件记录")
    verify.add_argument("--receipt", required=True, type=Path)
    verify.add_argument("--private-archive", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == "capture":
        result = capture(args.root.resolve(), args.code, args.private_archive, notice_url=args.notice_url)
    elif args.command == "verify":
        result = verify_raw(json.loads(args.receipt.read_bytes()), args.private_archive.expanduser())
    else:
        result = resolve(args.root.resolve(), args.code, args.known_at, session_day=args.session_day)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Version company industry evidence, business exposures and policy/news observations."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

if __package__:
    from .company_research_sources import SECTORS, fetch_memberships
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from company_research_sources import SECTORS, fetch_memberships
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state")
COMPANIES = STATE / "company_research.json"
EVENTS = STATE / "event_research.json"
CALENDAR = STATE / "policy_calendar.json"
DOSSIERS = STATE / "deep_dossiers.json"
MARKET = STATE / "market_state.json"
CST = timezone(timedelta(hours=8))
BASES = {"unknown", "research_mapping", "issuer_evidence"}
EVENT_STATES = {"已排期", "已公布", "已澄清", "未证实", "部分证实", "已实施", "政策意向", "已披露交易", "已撤回", "已立案", "已处罚"}


def instant(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError(f"时间缺少时区：{value}")
    return dt


def now() -> str:
    return datetime.now(CST).isoformat(timespec="microseconds")


def load(root, path):
    return json.loads((root / path).read_text(encoding="utf-8"))


def ledger(root, path):
    if (root / path).is_file():
        value = load(root, path)
        if value.get("schema_version") != 1 or not isinstance(value.get("records"), dict):
            raise ValueError(f"版本记录格式错误：{path}")
        return value["records"]
    return {}


def encoded(records):
    return (json.dumps({"schema_version": 1, "records": records}, ensure_ascii=False,
                       indent=2, allow_nan=False) + "\n").encode()


def view(records, cutoff=None):
    limit = instant(cutoff) if cutoff else datetime.max.replace(tzinfo=timezone.utc)
    result = {}
    for key, history in records.items():
        for row in reversed(history):
            if instant(row["available_at"]) <= limit:
                result[key] = row
                break
    return result


def company_view(root: Path, cutoff: str | None = None) -> dict:
    with state_read_lock(root):
        return {k: v for k, v in view(ledger(root, COMPANIES), cutoff).items() if v["active"]}


def describe_event(row):
    # Link the archived narrative and verified version without counting the
    # scheduled release or an ETF flow estimate as another confirmed event.
    related = {
        "schedule:cn_nov_pmi_margin80_msci_20261130": "cn_manufacturing_pmi_20261130",
        "brief:cn_state_council_national_team_20261127": "csrc_stabilization_20261127",
    }
    row = dict(row, topic_id=related.get(row["event_id"], row["event_id"]))
    if row["event_id"].startswith("brief:"):
        return dict(row, status="日历摘录", source_kind="原政策日历摘要，原文和推断未逐条复核")
    if row["event_id"].startswith("schedule:"):
        return dict(row, source_kind="原政策日历排期")
    return dict(row, source_kind="研究员核查原件")


def event_view(root: Path, cutoff: str | None = None, *, clock="project") -> list:
    with state_read_lock(root):
        records = ledger(root, EVENTS)
        if clock == "project":
            rows = (describe_event(r) for r in view(records, cutoff).values())
            return sorted(rows, key=lambda x: (instant(x["available_at"]), x["event_id"]), reverse=True)
        if clock != "public":
            raise ValueError("clock 必须为 project 或 public")
        limit = instant(cutoff) if cutoff else datetime.max.replace(tzinfo=timezone.utc)
        rows = []
        for history in records.values():
            visible = [r for r in history if instant(r.get("public_at", r["available_at"])) <= limit]
            if visible:
                rows.append(max(visible, key=lambda r: (instant(r.get("public_at", r["available_at"])),
                                                        instant(r["available_at"]))))
        return sorted((describe_event(r) for r in rows),
                      key=lambda r: (instant(r.get("public_at", r["available_at"])), r["event_id"]),
                      reverse=True)


def record_history(root, key, *, kind, cutoff=None, clock="project"):
    """Return every visible revision, leaving the project and public clocks distinct."""
    if kind not in {"company", "event"} or clock not in {"project", "public"}:
        raise ValueError("记录类型或时钟无效")
    if kind == "company" and clock != "project":
        raise ValueError("公司档案只支持项目留存时间")
    limit = instant(cutoff) if cutoff else datetime.max.replace(tzinfo=timezone.utc)
    path = COMPANIES if kind == "company" else EVENTS
    with state_read_lock(root):
        history = ledger(root, path).get(key, [])
        def visible_at(row):
            return instant(row.get("public_at", row["available_at"]) if clock == "public" else row["available_at"])
        return [describe_event(row) if kind == "event" else row
                for row in sorted(history, key=visible_at) if visible_at(row) <= limit]


def data_only(row):
    return {k: v for k, v in row.items() if k not in {"available_at", "provenance"}}


def observe(records, key, payload, seen, provenance):
    """Append only when knowledge changes. Identical imports, including archived replays, are idempotent."""
    when = instant(seen)
    rows = records.setdefault(key, [])
    if rows:
        latest = instant(rows[-1]["available_at"])
        if when <= latest:
            prior = next((r for r in reversed(rows) if instant(r["available_at"]) <= when), None)
            if prior and data_only(prior) == payload:
                return False
            raise ValueError(f"历史版本冲突：{key} {seen}")
        if data_only(rows[-1]) == payload:
            return False
    rows.append({**payload, "available_at": seen, "provenance": provenance})
    return True


def url_ok(value):
    url = urlsplit(str(value))
    return url.scheme == "https" and bool(url.hostname) and not url.username


def nonempty(value, message):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)


def check_data(companies, events):
    for book in (companies, events):
        for key, rows in book.items():
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"无记录：{key}")
            times = [instant(r["available_at"]) for r in rows]
            if times != sorted(set(times)):
                raise ValueError(f"记录时间逆序或重复：{key}")
            for r in rows:
                nonempty(r["provenance"], f"缺少版本来源：{key}")
    for key, rows in companies.items():
        for r in rows:
            market = r["market"]
            if market not in SECTORS or key != f"{market}:{r['code']}":
                raise ValueError(f"证券标识不匹配：{key}")
            nonempty(r["name"], f"缺少公司名：{key}")
            nonempty(r["issuer_id"], f"缺少发行人：{key}")
            if not isinstance(r["active"], bool):
                raise ValueError(f"证券有效状态错误：{key}")
            basis, sector = r["sector_basis"], r["sector"]
            if basis not in BASES or (basis == "unknown") != (sector is None):
                raise ValueError(f"行业及证据等级不一致：{key}")
            if sector:
                if sector not in SECTORS[market].values() or not url_ok(r["sector_source_url"]):
                    raise ValueError(f"行业或来源无法验证：{key}")
                if date.fromisoformat(r["sector_observed_on"]) > instant(r["available_at"]).astimezone(CST).date():
                    raise ValueError(f"行业观察日晚于版本时间：{key}")
            seen = set()
            for exposure in r["exposures"]:
                nonempty(exposure["label"], f"缺少业务名称：{key}")
                nonempty(exposure["detail"], f"缺少业务证据：{key}")
                if exposure["label"] in seen or not url_ok(exposure["source_url"]):
                    raise ValueError(f"业务标签重复或无原始来源：{key}")
                seen.add(exposure["label"])
                if date.fromisoformat(exposure["period_end"]) > instant(r["available_at"]).astimezone(CST).date():
                    raise ValueError(f"业务观察日晚于版本时间：{key}")
    for key, rows in events.items():
        public_stamps = set()
        for r in rows:
            if key != r["event_id"] or not url_ok(r["source_url"]) or r["status"] not in EVENT_STATES:
                raise ValueError(f"事件标识、状态或来源无效：{key}")
            for field in ["title", "detail", "category"]:
                nonempty(r[field], f"事件缺少 {field}：{key}")
            for field in ["markets", "securities"]:
                if not isinstance(r[field], list) or not all(isinstance(v, str) for v in r[field]):
                    raise ValueError(f"事件关联格式错误：{key}")
            if any(k not in companies for k in r["securities"]):
                raise ValueError(f"事件关联证券不存在：{key}")
            for opt_str in ("transmission_chain", "falsification"):
                if opt_str in r and r[opt_str] is not None:
                    nonempty(r[opt_str], f"事件字段 {opt_str} 不能为空串：{key}")
            for opt_list in ("sector_impacts", "etf_codes"):
                if opt_list in r and r[opt_list] is not None:
                    if not isinstance(r[opt_list], list) or not all(
                        isinstance(v, str) and v.strip() for v in r[opt_list]
                    ):
                        raise ValueError(f"事件关联列表 {opt_list} 格式错误：{key}")
            if r.get("public_at"):
                published = instant(r["public_at"])
                if published > instant(r["available_at"]):
                    raise ValueError(f"确认公开时间晚于入库：{key}")
                if published in public_stamps:
                    raise ValueError(f"不同事件版本使用同一公开时间：{key}")
                public_stamps.add(published)
                if r.get("published_on") and published.date() < date.fromisoformat(r["published_on"]):
                    raise ValueError(f"公开可见时点早于公告日期：{key}")
            if r.get("published_on"):
                if date.fromisoformat(r["published_on"]) > instant(r["available_at"]).astimezone(CST).date():
                    raise ValueError(f"公告晚于系统可见时间：{key}")
            if r.get("scheduled_for"):
                date.fromisoformat(r["scheduled_for"])


def validate(root: Path) -> None:
    with state_read_lock(root):
        companies, events = ledger(root, COMPANIES), ledger(root, EVENTS)
        if not companies or not events:
            raise ValueError("公司与事件台账尚未生成")
        check_data(companies, events)
        active = {k for k, r in view(companies).items() if r["active"]}
        universe = set(load(root, DOSSIERS)["dossiers"])
        if active != universe:
            raise ValueError("公司研究覆盖与现行股票池不同，请运行 sync")


def calendar_entries(calendar):
    for brief in calendar["policy_briefs"]:
        key = "brief:" + brief["id"]
        yield key, dict(event_id=key, title=brief["headline"], detail=brief["summary"],
                        category=brief["category"], status="已公布", source_url=brief["source_url"],
                        markets=brief["affected_markets"], securities=[], reference_date=brief["date_cst"],
                        authority=brief["authority"])
    for item in calendar["events"]:
        key = "schedule:" + item["event_id"]
        yield key, dict(event_id=key, title=item["title"], detail=item["expected_consensus"],
                        category=item["category"], status="已排期", source_url=item["source_url"],
                        markets=item["affected_markets"], securities=[], scheduled_for=item["date_cst"],
                        scheduled_time_cst=item["time_cst"], date_precision=item["date_precision"])


def commits_for(root, path):
    cmd = ["git", "-C", str(root)]
    return (line.split() for line in subprocess.check_output(
        cmd + ["log", "--reverse", "--first-parent", "--format=%H %cI", "HEAD", "--", str(path)],
        text=True).splitlines())


def git_json(root, commit, path):
    return json.loads(subprocess.check_output(["git", "-C", str(root), "show", f"{commit}:{path}"]))


def archived_calendars(root):
    for sha, stamp in commits_for(root, CALENDAR):
        yield stamp, "git:" + sha, git_json(root, sha, CALENDAR)


def archived_companies(root):
    for sha, stamp in commits_for(root, DOSSIERS):
        yield stamp, "git-stock:" + sha, git_json(root, sha, DOSSIERS)["dossiers"], git_json(root, sha, MARKET)


def merge_archives(events, archives):
    # An operator may enable historical import after a current-only sync. Rebuild
    # each calendar timeline from the union, leaving manual event evidence intact.
    updates = {}
    for stamp, origin, calendar in archives:
        for key, payload in calendar_entries(calendar):
            updates.setdefault(key, []).append((stamp, origin, payload))
    for key, entries in updates.items():
        entries.extend((r["available_at"], r["provenance"], data_only(r)) for r in events.get(key, []))
        merged = {}
        for stamp, origin, payload in sorted(entries, key=lambda entry: instant(entry[0])):
            observe(merged, key, payload, stamp, origin)
        events[key] = merged[key]


def new_company(dossier):
    key = dossier["market"] + ":" + dossier["code"]
    return dict(market=dossier["market"], code=dossier["code"], name=dossier["name"],
                issuer_id=key, sector=None, sector_basis="unknown", sector_source_url=None,
                sector_observed_on=None, sector_source=None, sector_source_code=None,
                exposures=[], active=True)


def issuer_pairs(market):
    pairs = market["cross_market_linkages"]["ah_premium_radar"]["benchmarks"]
    return {"hk-stock:" + pair["h"]: "a-share:" + pair["a"] for pair in pairs}


def roster_fields(key, dossier, issuers):
    return dict(name=dossier["name"], active=True, issuer_id=issuers.get(key, key),
                business_profile={"detail": dossier["moat"], "source_basis": "公司档案研究陈述",
                                  "as_of": dossier["updated_at"], "source_path": str(DOSSIERS)})


def merge_company_archives(companies, snapshots):
    # Archived dossiers establish roster membership and editorial profiles only.
    # Mix those field-level observations with the fully dated industry and issuer
    # evidence already in the ledger, so later evidence survives every replay.
    changes = {}
    previous = set()
    defaults = {}
    for stamp, origin, dossiers, market in snapshots:
        issuers = issuer_pairs(market)
        for key, dossier in dossiers.items():
            defaults.setdefault(key, new_company(dossier))
            changes.setdefault(key, []).append((stamp, origin, roster_fields(key, dossier, issuers)))
        for key in previous - dossiers.keys():
            changes[key].append((stamp, origin, {"active": False}))
        previous = set(dossiers)
    for key, updates in changes.items():
        rows = companies.get(key, [])
        updates.extend((r["available_at"], r["provenance"], data_only(r))
                       for r in rows if not r["provenance"].startswith("git-stock:"))
        current = defaults[key]
        merged = {}
        for stamp, origin, fields in sorted(updates, key=lambda u: instant(u[0])):
            current = dict(current, **fields)
            observe(merged, key, current, stamp, origin)
        companies[key] = merged[key]


def sync(root, *, refresh=False, history=False, company_history=False):
    memberships = {}
    if refresh:
        with state_read_lock(root):
            universe = set(load(root, DOSSIERS)["dossiers"])
        memberships = fetch_memberships(universe, datetime.now(CST).date().isoformat())
    archives = list(archived_calendars(root)) if history else []
    company_archives = list(archived_companies(root)) if company_history else []
    with state_write_lock(root):
        companies, events = ledger(root, COMPANIES), ledger(root, EVENTS)
        dossiers = load(root, DOSSIERS)["dossiers"]
        if refresh and set(dossiers) != universe:
            raise ValueError("取数期间股票池发生变化，请重新抓取")
        merge_company_archives(companies, company_archives)
        previous = view(companies)
        issuers = issuer_pairs(load(root, MARKET))
        seen = now()
        for key, d in dossiers.items():
            r = data_only(previous[key]) if key in previous else new_company(d)
            r.update(roster_fields(key, d, issuers))
            observation = memberships.get(key)
            if observation and (r["sector_basis"] != "issuer_evidence" or
                                observation["sector_observed_on"] >= r["sector_observed_on"]):
                r.update(observation)
            observe(companies, key, r, seen, "行业成分与股票档案" if refresh else "股票档案")
        for key in previous.keys() - dossiers.keys():
            observe(companies, key, dict(data_only(previous[key]), active=False), seen, "股票档案退出")
        merge_archives(events, archives)
        for key, payload in calendar_entries(load(root, CALENDAR)):
            observe(events, key, payload, seen, "现行政策日历")
        save(root, companies, events)


def save(root, companies, events):
    check_data(companies, events)
    writes = {}
    for path, records in [(COMPANIES, companies), (EVENTS, events)]:
        data = encoded(records)
        if not (root / path).exists() or (root / path).read_bytes() != data:
            writes[root / path] = data
    if writes:
        install_locked(root, list(writes.items()))


def apply(root, patch):
    """Merge analyst observations at actual receipt time. Newer evidence never rewrites past views."""
    if not isinstance(patch, dict) or not patch or set(patch) - {"companies", "events"}:
        raise ValueError("补丁仅支持 companies / events")
    with state_write_lock(root):
        companies, events = ledger(root, COMPANIES), ledger(root, EVENTS)
        current = view(companies)
        seen = now()
        for key, edit in patch.get("companies", {}).items():
            if key not in current or not current[key]["active"]:
                raise ValueError(f"证券不在当前档案：{key}")
            fields = {"sector", "sector_basis", "sector_source", "sector_source_url",
                      "sector_observed_on", "sector_source_code", "exposures"}
            if not edit or set(edit) - fields:
                raise ValueError(f"公司补丁字段错误：{key}")
            updated = data_only(current[key])
            updated.update(edit)
            observe(companies, key, updated, seen, "研究员核查原件")
        for r in patch.get("events", []):
            key = r["event_id"]
            if key.startswith(("brief:", "schedule:")) or "available_at" in r or "provenance" in r:
                raise ValueError("事件补丁不可覆盖日历或指定过去入库时间")
            observe(events, key, dict(r), seen, "研究员核查原件")
        save(root, companies, events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="action", required=True)
    cmd = commands.add_parser("sync", help="同步股票池与政策；可选行业官源和 Git 历史")
    cmd.add_argument("--refresh-sectors", action="store_true")
    cmd.add_argument("--calendar-history", action="store_true")
    cmd.add_argument("--company-history", action="store_true", help="回放有 Git 原件的历次股票池身份与档案")
    cmd = commands.add_parser("apply", help="追加新的业务或事件原件，自动记录当前时刻")
    cmd.add_argument("patch", type=Path)
    cmd = commands.add_parser("show")
    cmd.add_argument("--cutoff")
    selectors = cmd.add_mutually_exclusive_group()
    selectors.add_argument("--security")
    selectors.add_argument("--event")
    cmd.add_argument("--history", action="store_true", help="按指定时钟打印全部可见版本")
    cmd.add_argument("--clock", choices=("project", "public"), default="project")
    commands.add_parser("validate")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.action == "sync":
        sync(root, refresh=args.refresh_sectors, history=args.calendar_history, company_history=args.company_history)
    elif args.action == "apply":
        apply(root, json.loads(args.patch.read_text(encoding="utf-8")))
    elif args.action == "validate":
        validate(root)
    if args.action == "show" and args.history:
        if not (args.security or args.event):
            parser.error("--history 需要 --security 或 --event")
        rows = record_history(root, args.security or args.event, kind="company" if args.security else "event",
                              cutoff=args.cutoff, clock=args.clock)
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif args.action == "show" and args.security:
        if args.clock != "project":
            parser.error("公司档案只支持项目留存时间")
        print(json.dumps(company_view(root, args.cutoff).get(args.security), ensure_ascii=False, indent=2))
    elif args.action == "show" and args.event:
        rows = event_view(root, args.cutoff, clock=args.clock)
        print(json.dumps(next((r for r in rows if r["event_id"] == args.event), None), ensure_ascii=False, indent=2))
    else:
        cutoff = getattr(args, "cutoff", None)
        companies = company_view(root, cutoff)
        print(json.dumps({"companies": len(companies), "industry_basis": dict(Counter(
            r["sector_basis"] for r in companies.values())),
            "with_exposures": sum(bool(r["exposures"]) for r in companies.values()),
            "events": len(event_view(root, cutoff, clock=getattr(args, "clock", "project")))}, ensure_ascii=False))


if __name__ == "__main__":
    main()

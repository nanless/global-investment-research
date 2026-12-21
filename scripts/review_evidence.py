"""Content-bound receipts for the two pre-publication manuscript reviews."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
import hashlib
import html
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from urllib.parse import urlsplit

if __package__:
    from . import edition_news_review
    from .gir_core import cas, news_materials
    from .gir_core.json_io import sha256_json
    from .gir_core.time_cst import EDITION_REVISION_PATTERN
    from .inventory_evidence import load_research_json
    from .gir_core.events import policy_news
    from .research_depth import RESEARCH_DEPTH_STARTS, depth_row_urls, depth_rows, markdown_prose
    from .source_links import POLICY_EVENT_AUDIT_START, is_https_source, is_policy_event_source, policy_brief_links
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import edition_news_review
    from gir_core import cas, news_materials
    from gir_core.json_io import sha256_json
    from gir_core.time_cst import EDITION_REVISION_PATTERN
    from inventory_evidence import load_research_json
    from gir_core.events import policy_news
    from research_depth import RESEARCH_DEPTH_STARTS, depth_row_urls, depth_rows, markdown_prose
    from source_links import POLICY_EVENT_AUDIT_START, is_https_source, is_policy_event_source, policy_brief_links

from equity.edition_plan import edition_plan, parse_edition_id, requires_weekend_news


LAST_LEGACY_EDITION = ("2026-11-28", 1130, 1)
LAST_LEGACY_CLAIMS_SLOT = "2026-11-28_1800"
LAST_LEGACY_BACKFILL_SLOT = "2026-11-28_1800"
RESEARCH_REVIEW_CUTOVER = "2026-11-29_0730"
FROZEN_RESEARCH_REQUIRED = "2026-11-30_1800"
RESEARCH_SAMPLE_COUNT_CUTOVER = "2026-11-29_1130"
NEWS_REVIEW_FROM = edition_news_review.FIRST_EDITION
COUNTED_RESEARCH_LANES = ("domestic_channels", "cross_border_channels", "etfs", "focus_stocks")
WEEKEND_NEWS_HEADING = "## 周末新增与下一交易日预期"
CHECK_IDS = (
    "cross_track",
    "calculations",
    "editorial",
    "charts_and_fees",
    "primary_sources",
)
GOLD_DAILY_RE = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_(\d{{4}})_.*黄金深度研报{EDITION_REVISION_PATTERN}\.md$")
MARKETS = ("a_share", "hk_stock", "us_stock")
PUBLIC_DAILY_PATTERNS = {
    "gold": re.compile(r"\d{4}-\d{2}-\d{2}_(\d{4})_.*\.md"),
    "equity": re.compile(rf"\d{{4}}-\d{{2}}-\d{{2}}_(\d{{4}})_({'|'.join(MARKETS)}){EDITION_REVISION_PATTERN}\.md"),
}
PUBLIC_LEDGER_PREFIXES = {"gold": ("CHANGELOG_", "AUDIT_LOG_"), "equity": ("CHANGELOG_",)}
STATE_PATH = "equity/state/market_state.json"
GOLD_CALENDAR_PATH = "gold/market_calendar.json"
CHANNELS_PATH = "equity/state/multi_asset_channels.json"
ETFS_PATH = "equity/state/etf_universe.json"
DOSSIERS_PATH = "equity/state/deep_dossiers.json"
BACKFILL_STATE_PATHS = {"gold": "gold/data_snapshot.json", "equity": STATE_PATH}
BACKFILL_KINDS = {"gold": ("data_caveats",), "equity": ("data_caveats", "pending_backfills")}
BACKFILL_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
BACKFILL_CONTENT_FIELDS = ("item", "detail", "impact", "category", "severity", "release_schedule")
POLICY_CALENDAR_PATH = "equity/state/policy_calendar.json"
MARKDOWN_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
FIXED_PATHS = (
    "gold/data_snapshot.json",
    "gold/master_snapshot.json",
    GOLD_CALENDAR_PATH,
    "gold/黄金跨世纪周期与2026-2030终审研究报告.md",
    "gold/daily/SCORECARD.md",
    "gold/daily/AUDIT_LOG.md",
    "gold/daily/CHANGELOG.md",
    "equity/daily/INDEX.md",
    "equity/daily/SCORECARD.md",
    "equity/daily/CHANGELOG.md",
    "equity/state/audit_ledger.md",
    CHANNELS_PATH,
    ETFS_PATH,
    DOSSIERS_PATH,
    POLICY_CALENDAR_PATH,
    *(f"equity/report_meta_{market}.json" for market in MARKETS),
    *(f"equity/{market}_market_report_latest.md" for market in MARKETS),
)
RESEARCH_LANES = {
    "gold": "国内外贵金属、价差和资金流",
    "a_share": "A 股指数、成交、资金和公告",
    "hk_stock": "港股指数、HIBOR、互联互通和公告",
    "us_stock": "美股指数、利率、流动性和公告",
    "cross_asset": "跨资产宏观、利率、汇率、大宗和非美市场",
    "community": "内地、香港、美国社区线索和辟谣",
    "domestic_channels": "现金、存款、债券、公募理财、保险和税优渠道",
    "cross_border_channels": "外币、跨境基金、转债、REITs、非金商品、私募与打新反诈",
    "etfs": "当班适用的 ETF 溢价、申赎、规模和费率",
    "focus_stocks": "当班焦点股七维与过去 24 小时官方公告",
}
LANE_STATE_FILES = {
    "gold": {BACKFILL_STATE_PATHS["gold"]},
    **dict.fromkeys(MARKETS, {STATE_PATH}),
    "cross_asset": {STATE_PATH, BACKFILL_STATE_PATHS["gold"], POLICY_CALENDAR_PATH},
    "community": {POLICY_CALENDAR_PATH},
    "domestic_channels": {CHANNELS_PATH},
    "cross_border_channels": {CHANNELS_PATH},
    "etfs": {ETFS_PATH},
    "focus_stocks": {DOSSIERS_PATH},
}
MARKET_CALENDAR_HOSTS = {
    "a_share": {"sse.com.cn", "szse.cn", "bse.cn"},
    "hk_stock": {"hkex.com.hk", "hkexnews.hk"},
    "us_stock": {"nyse.com", "nasdaq.com", "nasdaqtrader.com", "cboe.com"},
}
LANE_BACKFILL_MARKETS = {
    "gold": {"gold"},
    **{market: {market} for market in MARKETS},
    "cross_asset": {"global", "gold", "rates_bonds_core", "non_us_global_satellite", "us_stock", "cn_macro"},
    **dict.fromkeys(("community", "etfs", "focus_stocks"), {"global", *MARKETS}),
    **dict.fromkeys(("domestic_channels", "cross_border_channels"),
                    {"global", "a_share", "hk_stock", "rates_bonds_core", "non_us_global_satellite"}),
}


def _policy_briefs(raw: bytes | str) -> dict[str, dict]:
    calendar = json.loads(raw)
    briefs = calendar.get("policy_briefs") if isinstance(calendar, dict) else None
    if not isinstance(briefs, list):
        raise ValueError("The review candidate policy calendar must contain policy_briefs.")
    by_id: dict[str, dict] = {}
    for brief in briefs:
        brief_id = brief.get("id") if isinstance(brief, dict) else None
        if not isinstance(brief_id, str) or not brief_id.strip() or brief_id in by_id:
            raise ValueError("The review candidate policy briefs must have distinct, nonempty IDs.")
        by_id[brief_id] = brief
    return by_id


def _near_term_policy_events(raw: str | bytes, edition: str) -> dict[str, dict]:
    """Select the edition day and following six Beijing calendar days for source review."""
    if edition[:15] < POLICY_EVENT_AUDIT_START:
        return {}
    first = date.fromisoformat(edition[:10])
    last = (first + timedelta(days=6)).isoformat()
    calendar = json.loads(raw)
    rows = calendar.get("events", []) if isinstance(calendar, dict) else None
    if not isinstance(rows, list):
        raise ValueError("The review candidate policy calendar must have an events array.")
    return {
        row["event_id"]: row
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("event_id"), str)
        and isinstance(row.get("date_cst"), str) and isinstance(row.get("end_date_cst"), str)
        and row["date_cst"] <= last and row["end_date_cst"] >= edition[:10]
    }


def _published_policy_brief(brief: dict) -> bool:
    if brief.get("event_record") is True:
        return True
    markets = brief.get("affected_markets")
    return brief.get("home_featured") is True or (
        isinstance(markets, list) and any(market in markets for market in ("gold", *MARKETS))
    )


def _reviewable_policy_briefs(raw: str | bytes, *, material_reader=None) -> dict[str, dict]:
    briefs = _policy_briefs(raw)
    calendar = json.loads(raw)
    if not calendar.get("event_records"):
        return briefs
    for item in policy_news(calendar | {"policy_briefs": []}, calendar["as_of_cst"],
                            include_inactive=True, material_reader=material_reader):
        key = f"event:{item['event_id']}:{item['revision']}"
        if key in briefs:
            raise ValueError(f"Policy review source ID is duplicated: {key}.")
        briefs[key] = {**item, "event_record": True}
    return briefs


def _published_daily_paths(paths: Iterable[str]) -> set[str]:
    """Select the top-level and archived manuscripts that can generate portal pages."""
    reports = set()
    for name in paths:
        parts = PurePosixPath(name).parts
        if (len(parts) not in {3, 5} or parts[1] != "daily" or parts[0] not in PUBLIC_DAILY_PATTERNS
                or (len(parts) == 5 and parts[2] != "archive")):
            continue
        match = PUBLIC_DAILY_PATTERNS[parts[0]].fullmatch(parts[-1])
        if match and (len(parts) == 3 or match[1] in {"0730", "1130", "1800"}):
            reports.add(name)
    return reports


def _public_ledger_archive_paths(paths: Iterable[str]) -> set[str]:
    return {
        name for name in paths
        if len(parts := PurePosixPath(name).parts) >= 4 and parts[1:3] == ("daily", "archive")
        and parts[-1].endswith(".md") and parts[-1].startswith(PUBLIC_LEDGER_PREFIXES.get(parts[0], ()))
    }


def _news_candidate(edition, state, read, paths, digests, sector_observations):
    if __package__:
        from . import edition_research
    else:
        import edition_research
    directory = edition_research.DIRECTORY / edition
    seal = (directory / "evidence.json").as_posix()
    if seal not in paths:
        raise ValueError("发前新闻审查须先完成当班研究收件封存")
    raw = read(seal)
    receipt = json.loads(raw)
    if receipt.get("edition_id") != edition or not isinstance(receipt.get("files"), dict):
        raise ValueError("发前新闻审查遇到不匹配的研究收件")
    digests[seal] = hashlib.sha256(raw).hexdigest()
    cutoff = datetime.fromisoformat(state["as_of_cst"])
    floor = edition_news_review.minimum_lookback(edition)
    prior = None
    for name in receipt["files"]:
        path = PurePosixPath(name)
        if path.name != "deployment.json" or path.parent.parent != PurePosixPath("equity/state/editorial_forecasts"):
            continue
        manuscript = str(path.with_name("manuscripts.json"))
        for source in (name, manuscript):
            actual = hashlib.sha256(read(source)).hexdigest()
            if actual != receipt["files"].get(source):
                raise ValueError("新闻核查用的上一刊部署凭证已变化")
            digests[source] = actual
        release, sealed = json.loads(read(name)), json.loads(read(manuscript))
        if (release["edition_id"] != path.parent.name or sealed["edition_id"] != path.parent.name
                or release["manuscripts_sha256"] != digests[manuscript]
                or not datetime.fromisoformat(sealed["as_of_cst"]) <= datetime.fromisoformat(release["public_at"]) <= cutoff):
            raise ValueError("新闻审查的前次公开时刻、稿件或摘要不一致")
        previous = datetime.fromisoformat(sealed["as_of_cst"])
        floor = min(floor, previous)
        prior = {"edition_id": release["edition_id"], "as_of_cst": sealed["as_of_cst"],
                 "public_at": release["public_at"], "proof": release["proof"]}
    attachments = []
    for name, expected in sorted(edition_research._bound_news_digests(receipt["files"], edition).items()):
        path = Path(name)
        if path.parent != directory:
            raise ValueError("发前新闻审查遇到无效的编辑线索收件路径")
        collection, actual = edition_research.checked_news_attachment(read(name), edition, path.name)
        if actual != expected:
            raise ValueError("发前新闻审查发现编辑线索摘要和当班封口不符")
        digests[name] = actual
        attachments.append({
            "file": name, "started_at": collection["started_at"], "received_at": collection["finished_at"],
            "within_cutoff": datetime.fromisoformat(collection["finished_at"]) <= cutoff,
            "search_from": collection.get("since"),
            "complete_queries": sum(row.get("window_complete") is True for row in collection["sources"]),
            "sources_attempted": len(collection["sources"]),
            "sources_failed": sum(row["state"] == "取数失败" for row in collection["sources"]),
            "unverified_candidate_count": len(collection["candidates"]),
        })
    return {
        "news_cutoff_cst": state["as_of_cst"],
        "news_search_floor_cst": floor.isoformat(),
        "news_previous_publication": prior,
        "required_news_topics": edition_news_review.NEWS_TOPICS.copy(),
        "news_discovery_receipts": attachments,
        "required_news_moves": edition_news_review.market_moves(
            state, _read_bound_json(read, digests, BACKFILL_STATE_PATHS["gold"]), sector_observations,
            _read_bound_json(read, digests, GOLD_CALENDAR_PATH),
            # Original signed reviews predate the cross-market expansion.
            include_satellites=prior is not None or any(
                Path(name).parent == edition_research.frozen_inputs.MODEL_VERSIONS for name in receipt["files"]
            ),
        ),
    }


def _read_bound_json(read, digests, path):
    raw = read(path)
    if hashlib.sha256(raw).hexdigest() != digests[path]:
        raise ValueError(f"候选文件在新闻审查期间发生变化：{path}")
    return json.loads(raw)


def snapshot(
    edition: str,
    read: Callable[[str], bytes],
    daily_names: Iterable[str],
) -> dict:
    state_bytes = read(STATE_PATH)
    state = json.loads(state_bytes)
    if not isinstance(state, dict) or state.get("edition_id") != edition:
        raise ValueError(f"Review candidate market state must match {edition}.")
    if edition[:15] >= FROZEN_RESEARCH_REQUIRED and not isinstance(state.get("frozen_research_inputs"), dict):
        raise ValueError("本期尚未绑定研究冻结清单，先完成研究冻结再取得盲审候选。")
    daily_names = tuple(daily_names)
    published_dailies = _published_daily_paths(daily_names)
    gold = []
    for path in sorted(published_dailies):
        if not path.startswith("gold/daily/"):
            continue
        match = GOLD_DAILY_RE.fullmatch(PurePosixPath(path).name)
        if match:
            key = f"{match[1]}_{match[2]}" + (f"_r{match[3]}" if match[3] else "")
            if key == edition:
                gold.append(path)
    if len(gold) != 1:
        raise ValueError(f"Review candidate {edition} must have exactly one matching gold manuscript.")

    markets = state.get("markets")
    if not isinstance(markets, dict):
        raise ValueError("Review candidate market state has no markets object.")
    equity_paths = []
    for market in MARKETS:
        info = markets.get(market)
        name = info.get("latest_daily") if isinstance(info, dict) else None
        path = PurePosixPath(name) if isinstance(name, str) else None
        in_archive = path is not None and len(path.parts) == 4 and path.parts[1] == "archive"
        if (
            path is None or (len(path.parts) != 2 and not in_archive) or path.parts[0] != "daily"
            or ".." in path.parts
            or not re.fullmatch(rf"\d{{4}}-\d{{2}}-\d{{2}}_\d{{4}}_{market}{EDITION_REVISION_PATTERN}\.md", path.name)
        ):
            raise ValueError(f"Review candidate has an invalid latest_daily path for {market}.")
        equity_paths.append(f"equity/{path}")

    digests = {STATE_PATH: hashlib.sha256(state_bytes).hexdigest()}
    featured_policy_briefs = []
    published_policy_briefs = []
    near_term_policy_events = {}
    archived_content = set()
    closed_research_lanes = []
    current_equity = {
        market: path for market, path in zip(MARKETS, equity_paths) if _equity_edition(path) == edition
    }
    if edition[:15] > LAST_LEGACY_CLAIMS_SLOT:
        archived_content = published_dailies.difference(gold, equity_paths) | _public_ledger_archive_paths(daily_names)
    for path in (*FIXED_PATHS, *gold, *equity_paths, *sorted(archived_content)):
        raw = read(path)
        digests[path] = hashlib.sha256(raw).hexdigest()
        if path == GOLD_CALENDAR_PATH and edition[:15] >= RESEARCH_REVIEW_CUTOVER:
            plan, errors = edition_plan(edition, state, json.loads(raw))
            if not errors:
                closed_research_lanes = [
                    market for market, entry in plan["markets"].items()
                    if entry["reason"] == "calendar_reuse" and market not in current_equity
                ]
        if path == POLICY_CALENDAR_PATH and edition[:15] > LAST_LEGACY_CLAIMS_SLOT:
            near_term_policy_events = _near_term_policy_events(raw, edition)
            if edition[:15] >= news_materials.FIRST_EDITION:
                materials = news_materials.event_material_paths(json.loads(raw))
                for relative in materials:
                    material = read(relative.as_posix())
                    if hashlib.sha256(material).hexdigest() != relative.stem:
                        raise ValueError(f"候选新闻原件归档摘要不符：{relative}")
                    digests[relative.as_posix()] = relative.stem
            for brief_id, brief in _reviewable_policy_briefs(raw, material_reader=lambda relative: read(relative.as_posix())).items():
                if not brief.get("event_record"):
                    news_materials.verify_brief_receipt(brief, lambda relative: read(relative.as_posix()))
                details = {"id": brief_id, "headline": brief.get("headline"), "source_urls": policy_brief_links(brief)}
                if brief.get("home_featured") is True:
                    featured_policy_briefs.append(details)
                if _published_policy_brief(brief):
                    published_policy_briefs.append({
                        **details, "summary": brief.get("summary"),
                        **{field: brief[field] for field in (
                            "authority", "date_cst", "time_cst",
                            "event_id", "revision", "published_at", "received_at", "status",
                            "effect", "material", "known_at", "verified_at", "retrieved_at",
                            "receipt_sha256", "source_sha256", "byte_length",
                            "exposures", "material_status",
                        ) if field in brief},
                        **({"timing": edition_news_review.event_trade_timing(brief, state.get("calendar_overrides", ()))}
                           if brief.get("material_status") == "verified" or (
                               not brief.get("event_record") and any(brief.get(k) for k in
                                   ("received_at", "retrieved_at", "known_at", "verified_at"))) else {}),
                    })
    # Older editions can optionally cite auxiliary research; new editions always bind it.
    # Validate from the same reader (working tree or exact Git commit) as the manuscripts.
    news = {}
    sectors = {}
    if "frozen_research_inputs" in state:
        if __package__:
            from .freeze_research_inputs import object_path, verify_evidence
        else:
            from freeze_research_inputs import object_path, verify_evidence
        digests.update(verify_evidence(edition, state["as_of_cst"], state["frozen_research_inputs"], read))
        if edition[:15] >= NEWS_REVIEW_FROM:
            manifest = _read_bound_json(read, digests, state["frozen_research_inputs"]["path"])
            sector_group = manifest["groups"]["market_observations"]
            if sector_group["status"] == "available":
                sectors = _read_bound_json(read, digests, object_path(sector_group["sha256"]).as_posix())
    if edition[:15] >= NEWS_REVIEW_FROM:
        news = _news_candidate(edition, state, read, daily_names, digests, sectors)
    encoded = json.dumps(digests, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    candidate = {
        "edition_id": edition,
        "candidate_sha256": hashlib.sha256(encoded).hexdigest(),
        "current_manuscripts": [*gold, *current_equity.values()],
        "check_ids": list(CHECK_IDS),
        **news,
    }
    if edition[:15] >= RESEARCH_REVIEW_CUTOVER:
        candidate.update(
            required_research_coverage=RESEARCH_LANES.copy(), market_closed_research_lanes=closed_research_lanes,
        )
    if edition[:15] >= RESEARCH_SAMPLE_COUNT_CUTOVER:
        candidate["required_research_sample_counts"] = list(COUNTED_RESEARCH_LANES)
    if edition[:15] >= POLICY_EVENT_AUDIT_START:
        fields = ("event_id", "title", "date_cst", "end_date_cst", "time_cst", "date_precision", "source_url")
        candidate["policy_events_to_verify"] = [
            {field: row.get(field) for field in fields} for row in near_term_policy_events.values()
        ]
    candidate.update(
        featured_policy_briefs=featured_policy_briefs, published_policy_briefs=published_policy_briefs, files=digests,
    )
    return candidate


def _equity_edition(path: str) -> str:
    stem = PurePosixPath(path).stem
    match = re.fullmatch(rf"(\d{{4}}-\d{{2}}-\d{{2}}_\d{{4}})_(?:a_share|hk_stock|us_stock){EDITION_REVISION_PATTERN}", stem)
    assert match is not None
    return match[1] + (f"_r{match[2]}" if match[2] else "")


def read_working_file(root: Path, relative: str) -> bytes:
    root = root.resolve()
    path = root / relative
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f"Review candidate must use an ordinary path inside the project: {relative}")
    return path.read_bytes()


def working_snapshot(root: Path, edition: str | None = None) -> dict:
    def read(rel: str) -> bytes:
        return read_working_file(root, rel)

    if edition is None:
        state = json.loads(read(STATE_PATH))
        edition = state.get("edition_id") if isinstance(state, dict) else None
        if not isinstance(edition, str) or not edition:
            raise ValueError("Review candidate market state has no edition_id.")
    names = [
        path.relative_to(root).as_posix()
        for track in ("gold", "equity")
        for pattern in ("*.md", "archive/*/*.md", "archive/**/CHANGELOG_*.md", "archive/**/AUDIT_LOG_*.md")
        for path in (root / track / "daily").glob(pattern)
    ]
    if edition[:15] >= NEWS_REVIEW_FROM:
        seal = Path("equity/state/edition_research") / edition / "evidence.json"
        if (root / seal).is_file():
            names.append(seal.as_posix())
    return snapshot(edition, read, names)


def inspect_changed_historical_manuscripts(
    root: Path, candidate: dict, *, baseline: str = "HEAD", revision: str | None = None,
) -> list[dict[str, str]]:
    if candidate["edition_id"][:15] <= LAST_LEGACY_CLAIMS_SLOT or not (root / ".git").exists():
        return []
    try:
        scope = ("--", "gold/daily", "equity/daily")
        committed = subprocess.check_output(
            ["git", "ls-tree", "--name-only", "-rz", baseline, *scope], cwd=root, timeout=15,
        )
        revisions = [baseline, revision] if revision else [baseline]
        changed = subprocess.check_output(
            ["git", "diff", "--name-only", "-z", *revisions, *scope], cwd=root, timeout=15,
        )
        prior_paths = _published_daily_paths(committed.decode("utf-8").split("\0"))
        changed_paths = set(changed.decode("utf-8").split("\0"))
        current_paths = _published_daily_paths(candidate["files"])
        current_manuscripts = set(candidate["current_manuscripts"])
        changes = [
            {"path": path, "status": "modified"}
            for path in (prior_paths & current_paths & changed_paths) - current_manuscripts
        ]
        removed_paths = prior_paths - current_paths
        removed_by_name = {(path.split("/", 1)[0], PurePosixPath(path).name): path for path in removed_paths}
        for path in (current_paths - prior_paths) - current_manuscripts:
            previous = removed_by_name.get((path.split("/", 1)[0], PurePosixPath(path).name))
            if previous is None:
                changes.append({"path": path, "status": "added"})
                continue
            removed_paths.remove(previous)
            raw = subprocess.check_output(["git", "show", f"{baseline}:{previous}"], cwd=root, timeout=15)
            if hashlib.sha256(raw).hexdigest() != candidate["files"][path]:
                changes.append({"path": path, "status": "modified"})
        changes.extend({"path": path, "status": "removed"} for path in removed_paths)
        return sorted(changes, key=lambda entry: entry["path"])
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot compare historical manuscripts with the committed baseline.") from exc


def _planned_slot(value: object) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}_(0730|1130|1800)", value):
        return None
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return None
    return value


def _backfill_rows(raw: bytes, track: str) -> dict[tuple[str, str], dict]:
    state = json.loads(raw)
    if not isinstance(state, dict):
        raise ValueError(f"{track} backfill state must be an object.")
    records: dict[tuple[str, str], dict] = {}
    for kind in BACKFILL_KINDS[track]:
        rows = state.get(kind, [])
        if not isinstance(rows, list):
            raise ValueError(f"{track}.{kind} must be an array for backfill continuity.")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"{track}.{kind} contains a non-object backfill.")
            item = row.get("item")
            market = row.get("market", "gold" if track == "gold" else "global")
            backfill_id = row.get("id")
            due = row.get("next_review" if kind == "data_caveats" else "due_session")
            if not isinstance(item, str) or not item.strip() or not isinstance(market, str) or not market:
                raise ValueError(f"{track}.{kind} requires a market and item for each backfill.")
            if kind == "pending_backfills" and backfill_id is None:
                # Pre-ID queue rows use their existing market and normalized item to keep a stable identity.
                identity = market + "\n" + " ".join(item.split())
                backfill_id = "legacy-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
            if not isinstance(backfill_id, str) or BACKFILL_ID_RE.fullmatch(backfill_id) is None:
                raise ValueError(f"{track}.{kind} requires a stable backfill ID.")
            key = (kind, backfill_id)
            if key in records or _planned_slot(due) is None:
                raise ValueError(f"{track}.{kind} {backfill_id} has a duplicate ID or invalid review slot.")
            records[key] = {
                "kind": kind, "id": backfill_id, "market": market, "due_session": due,
                **{field: row[field] for field in BACKFILL_CONTENT_FIELDS if field in row},
            }
    return records


def previous_backfills(edition: str, track: str, raw: bytes) -> dict[tuple[str, str], dict]:
    current_slot = edition[:15]
    if current_slot <= LAST_LEGACY_BACKFILL_SLOT:
        return {}
    prior = json.loads(raw)
    prior_edition = prior.get("edition_id") if isinstance(prior, dict) else None
    if not isinstance(prior_edition, str) or _planned_slot(prior_edition[:15]) is None:
        raise ValueError(f"The previous {track} snapshot does not identify a valid edition.")
    if prior_edition[:15] > current_slot:
        raise ValueError(f"The committed {track} snapshot is newer than the edition under review.")
    if prior_edition[:15] < LAST_LEGACY_BACKFILL_SLOT:
        return {}
    return _backfill_rows(raw, track)


def read_working_backfill_baseline(root: Path, edition: str, track: str) -> bytes | None:
    if edition[:15] <= LAST_LEGACY_BACKFILL_SLOT or not (root / ".git").exists():
        return None
    path = BACKFILL_STATE_PATHS[track]
    try:
        return subprocess.check_output(["git", "show", f"HEAD:{path}"], cwd=root, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cannot read the committed {track} backfill baseline: {path}.") from exc


def inspect_previous_backfills(root: Path, edition: str) -> dict[str, list[dict]]:
    return {
        track: list(previous_backfills(edition, track, raw).values())
        for track in BACKFILL_STATE_PATHS
        if (raw := read_working_backfill_baseline(root, edition, track)) is not None
    }


def validate_backfill_rechecks(closure: dict, edition: str, track: str, previous: bytes, current: bytes) -> None:
    if edition[:15] <= LAST_LEGACY_BACKFILL_SLOT:
        return
    old = previous_backfills(edition, track, previous)
    new = _backfill_rows(current, track)
    evidence = closure.get("backfill_rechecks", [])
    if not isinstance(evidence, list):
        raise ValueError(f"{track} review_closure.backfill_rechecks must be an array.")
    decisions = {}
    for row in evidence:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(field), str) and row[field].strip()
            for field in ("kind", "id", "status", "source_url", "note")
        ):
            raise ValueError(f"{track} backfill recheck requires kind, id, status, source_url and note.")
        key = (row["kind"], row["id"])
        if key not in old or key in decisions or row["status"] not in {"resolved", "still_pending"}:
            raise ValueError(f"{track} backfill recheck must name a unique prior item: {row['kind']}/{row['id']}.")
        if not is_https_source(row["source_url"], published_source=True, direct=True):
            raise ValueError(f"{track} backfill recheck {row['id']} requires specific public HTTPS evidence.")
        decisions[key] = row["status"]

    for row in new.values():
        label = f"{track} backfill {row['kind']}/{row['id']}"
        if row["due_session"] <= edition[:15]:
            raise ValueError(f"{label} must set a review slot after the current edition.")
        if "release_schedule" in row:
            schedule = row["release_schedule"]
            if (not isinstance(schedule, dict) or set(schedule) != {"not_before_cst", "source_url"}
                    or not isinstance(schedule["not_before_cst"], str)
                    or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} (?:[01][0-9]|2[0-3]):[0-5][0-9]",
                                        schedule["not_before_cst"])
                    or not is_https_source(schedule["source_url"], published_source=True, direct=True)):
                raise ValueError(f"{label} release_schedule requires an official direct URL and Beijing release time.")
            try:
                earliest = datetime.strptime(schedule["not_before_cst"], "%Y-%m-%d %H:%M")
            except ValueError as exc:
                raise ValueError(f"{label} release_schedule has an invalid Beijing release time.") from exc
            review = datetime.strptime(row["due_session"], "%Y-%m-%d_%H%M")
            if review + timedelta(hours=6) < earliest:
                raise ValueError(f"{label} review window ends before the scheduled source release.")

    for key, prior in old.items():
        current_row = new.get(key)
        decision = decisions.get(key)
        label = f"{track} backfill {prior['kind']}/{prior['id']}"
        if current_row is None:
            if decision != "resolved":
                raise ValueError(f"{label} disappeared without a resolved recheck and evidence.")
            continue
        if current_row["market"] != prior["market"] or decision == "resolved":
            raise ValueError(f"{label} cannot change market or remain open after a resolved recheck.")
        changed = current_row["due_session"] != prior["due_session"] or any(
            current_row.get(field) != prior.get(field) for field in BACKFILL_CONTENT_FIELDS
        )
        if changed and decision != "still_pending":
            raise ValueError(f"{label} requires a still_pending recheck and evidence before changing its item or review slot.")


REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEW_RECEIPTS_DIR = Path("equity/state/review_receipts")
GOLD_RECEIPT_REF = "gold_source_receipt_sha256"
PRIMARY_SOURCES_CAS_REF = "primary_sources_sha256"
RESEARCH_COVERAGE_CAS_REF = "research_coverage_sha256"
SUPERSEDED_REVIEWS_CAS_REF = "superseded_reviews_sha256"


def review_receipt_path(root: Path, digest: str) -> Path:
    """Return the sharded `.json.gz` CAS path for a review receipt payload."""
    digest = cas.validate_sha256(digest)
    return root / REVIEW_RECEIPTS_DIR / digest[:2] / f"{digest}.json.gz"


def read_review_receipt_blob(
    digest: str,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
    allow_repo_fallback: bool | None = None,
) -> object:
    digest = cas.validate_sha256(digest)
    rel_path = REVIEW_RECEIPTS_DIR / digest[:2] / f"{digest}.json.gz"
    if read_blob is not None:
        disk = read_blob(rel_path.as_posix())
        raw = cas.checked_object_bytes(rel_path, disk=disk)
        return load_research_json(raw.decode("utf-8"))

    fallback = (root is None) if allow_repo_fallback is None else allow_repo_fallback
    base = (root or REPO_ROOT).resolve()
    shard_dir = base / REVIEW_RECEIPTS_DIR / digest[:2]
    cas.check_no_symlink_ancestors(shard_dir, root=base)
    try:
        raw = cas.read_cas_bytes(shard_dir, digest, root=base)
    except FileNotFoundError:
        if (
            root is not None
            and fallback
            and base != REPO_ROOT.resolve()
            and not (base / REVIEW_RECEIPTS_DIR).exists()
        ):
            repo_base = REPO_ROOT.resolve()
            repo_shard = repo_base / REVIEW_RECEIPTS_DIR / digest[:2]
            cas.check_no_symlink_ancestors(repo_shard, root=repo_base)
            raw = cas.read_cas_bytes(repo_shard, digest, root=repo_base)
        else:
            raise
    return load_research_json(raw.decode("utf-8"))


_read_review_receipt_blob = read_review_receipt_blob


def hydrate_closure(
    closure: dict,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
    allow_repo_fallback: bool | None = None,
) -> dict:
    """Rehydrate CAS-offloaded `primary_sources` and `research_coverage` fields bit-for-bit."""
    if not isinstance(closure, dict):
        return closure
    checks = closure.get("checks")
    has_ps_ref = isinstance(checks, dict) and PRIMARY_SOURCES_CAS_REF in checks
    has_rc_ref = RESEARCH_COVERAGE_CAS_REF in closure
    if not has_ps_ref and not has_rc_ref:
        return closure

    expanded = dict(closure)
    if has_ps_ref:
        assert isinstance(checks, dict)
        if "primary_sources" in checks:
            raise ValueError("Ambiguous review_closure.checks with both primary_sources and primary_sources_sha256.")
        ref = checks[PRIMARY_SOURCES_CAS_REF]
        payload = read_review_receipt_blob(
            ref, root=root, read_blob=read_blob, allow_repo_fallback=allow_repo_fallback,
        )
        if not isinstance(payload, dict):
            raise ValueError(f"Hydrated primary_sources receipt {ref} must be a JSON object.")
        new_checks = dict(checks)
        del new_checks[PRIMARY_SOURCES_CAS_REF]
        new_checks["primary_sources"] = payload
        expanded["checks"] = new_checks

    if has_rc_ref:
        if "research_coverage" in closure:
            raise ValueError("Ambiguous review_closure with both research_coverage and research_coverage_sha256.")
        ref = closure[RESEARCH_COVERAGE_CAS_REF]
        payload = read_review_receipt_blob(
            ref, root=root, read_blob=read_blob, allow_repo_fallback=allow_repo_fallback,
        )
        if not isinstance(payload, list):
            raise ValueError(f"Hydrated research_coverage receipt {ref} must be a JSON array.")
        del expanded[RESEARCH_COVERAGE_CAS_REF]
        expanded["research_coverage"] = payload

    return expanded


def hydrate_run(
    run: dict,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
    allow_repo_fallback: bool | None = None,
    max_depth: int = 8,
    _depth: int = 0,
) -> dict:
    """Rehydrate a compacted RSI run entry (closure + superseded_reviews) losslessly."""
    if type(max_depth) is not int or max_depth < 0:
        raise ValueError(f"max_depth must be a nonnegative integer, got {max_depth!r}")
    if _depth > max_depth:
        raise ValueError(f"superseded_reviews hydration exceeded max_depth={max_depth}")
    if not isinstance(run, dict):
        return run
    closure = run.get("review_closure")
    hydrated_closure = (
        hydrate_closure(
            closure, root=root, read_blob=read_blob, allow_repo_fallback=allow_repo_fallback,
        )
        if isinstance(closure, dict)
        else closure
    )
    has_sr_ref = SUPERSEDED_REVIEWS_CAS_REF in run
    inline_sr = run.get("superseded_reviews")
    if has_sr_ref and "superseded_reviews" in run:
        raise ValueError("Ambiguous RSI run with both superseded_reviews and superseded_reviews_sha256.")

    needs_sr_hydration = has_sr_ref or (
        isinstance(inline_sr, list)
        and any(
            isinstance(item, dict)
            and (
                SUPERSEDED_REVIEWS_CAS_REF in item
                or isinstance(item.get("superseded_reviews"), list)
                or (
                    isinstance(item.get("review_closure"), dict)
                    and (
                        RESEARCH_COVERAGE_CAS_REF in item["review_closure"]
                        or (
                            isinstance(item["review_closure"].get("checks"), dict)
                            and PRIMARY_SOURCES_CAS_REF in item["review_closure"]["checks"]
                        )
                    )
                )
            )
            for item in inline_sr
        )
    )
    if hydrated_closure is closure and not needs_sr_hydration:
        return run

    expanded = dict(run)
    if isinstance(closure, dict):
        expanded["review_closure"] = hydrated_closure
    if has_sr_ref:
        if _depth >= max_depth:
            raise ValueError(f"superseded_reviews hydration exceeded max_depth={max_depth}")
        ref = run[SUPERSEDED_REVIEWS_CAS_REF]
        payload = read_review_receipt_blob(
            ref, root=root, read_blob=read_blob, allow_repo_fallback=allow_repo_fallback,
        )
        if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
            raise ValueError(f"Hydrated superseded_reviews receipt {ref} must be a list of objects.")
        del expanded[SUPERSEDED_REVIEWS_CAS_REF]
        expanded["superseded_reviews"] = [
            hydrate_run(
                row,
                root=root,
                read_blob=read_blob,
                allow_repo_fallback=allow_repo_fallback,
                max_depth=max_depth,
                _depth=_depth + 1,
            )
            for row in payload
        ]
    elif needs_sr_hydration and isinstance(inline_sr, list):
        expanded["superseded_reviews"] = [
            hydrate_run(
                row,
                root=root,
                read_blob=read_blob,
                allow_repo_fallback=allow_repo_fallback,
                max_depth=max_depth,
                _depth=_depth + 1,
            )
            for row in inline_sr
        ]
    return expanded


def hydrate_review_book(
    book: dict,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
    allow_repo_fallback: bool | None = None,
) -> dict:
    """Rehydrate all runs in an RSI metrics ledger."""
    if not isinstance(book, dict) or not isinstance(book.get("runs"), list):
        raise ValueError("Review ledger requires a runs list.")
    hydrated_runs = [
        hydrate_run(
            run, root=root, read_blob=read_blob, allow_repo_fallback=allow_repo_fallback,
        )
        if isinstance(run, dict)
        else run
        for run in book["runs"]
    ]
    if all(new is old for new, old in zip(hydrated_runs, book["runs"])):
        return book
    return {**book, "runs": hydrated_runs}


def load_rsi_metrics(
    path: Path | str,
    *,
    root: Path | None = None,
    hydrate: bool = True,
    allow_repo_fallback: bool | None = None,
) -> dict:
    """Load and optionally hydrate a gold/equity `rsi_metrics.json` file."""
    target = Path(path).resolve()
    inferred_root = root
    if inferred_root is None:
        parts = target.parts
        if len(parts) >= 3 and parts[-3:] in (("gold", "daily", "rsi_metrics.json"), ("equity", "state", "rsi_metrics.json")):
            inferred_root = target.parents[2]
    return read_review_book(
        target.read_bytes(),
        root=inferred_root,
        hydrate=hydrate,
        allow_repo_fallback=allow_repo_fallback,
    )


def read_review_book(
    raw: bytes,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
    hydrate: bool = True,
    allow_repo_fallback: bool | None = None,
) -> dict:
    """Refuse duplicate keys and nonfinite values before resolving any source digest."""
    book = load_research_json(raw.decode("utf-8"))
    if not isinstance(book, dict) or not isinstance(book.get("runs"), list):
        raise ValueError("Review ledger requires a runs list.")
    if hydrate:
        return hydrate_review_book(
            book, root=root, read_blob=read_blob, allow_repo_fallback=allow_repo_fallback,
        )
    return book


def gold_receipt_digest(
    gold_run: dict,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
) -> str:
    """Bind the complete signing entry. Replacement history is stored separately."""
    hydrated = hydrate_run(gold_run, root=root, read_blob=read_blob)
    record = {
        key: value
        for key, value in hydrated.items()
        if key not in ("superseded_reviews", SUPERSEDED_REVIEWS_CAS_REF)
    }
    return sha256_json(record, newline=False)


def resolve_equity_receipt(
    equity_run: dict,
    gold_run: dict,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
) -> dict:
    """Expand only the two independently checked shared fields, never equity findings or scores."""
    hydrated_equity = hydrate_run(equity_run, root=root, read_blob=read_blob)
    hydrated_gold = hydrate_run(gold_run, root=root, read_blob=read_blob)
    closure = hydrated_equity.get("review_closure")
    if not isinstance(closure, dict):
        raise ValueError("Missing equity review_closure.")
    if GOLD_RECEIPT_REF not in closure:
        return closure  # historical or independently supplied full receipt
    ref = closure[GOLD_RECEIPT_REF]
    run_id = hydrated_equity.get("run_id")
    source = hydrated_gold.get("review_closure")
    if (not isinstance(run_id, str) or run_id[:15] < RESEARCH_REVIEW_CUTOVER
            or hydrated_gold.get("run_id") != run_id or not isinstance(source, dict)
            or source.get("reviewer_completed") is not True or GOLD_RECEIPT_REF in source
            or "reuse_gold_source_evidence" in source
            or not re.fullmatch(r"[a-f0-9]{64}", str(closure.get("candidate_sha256", "")))
            or source.get("candidate_sha256") != closure["candidate_sha256"]
            or not isinstance(ref, str) or ref != gold_receipt_digest(hydrated_gold, root=root, read_blob=read_blob)):
        raise ValueError(f"{run_id} gold source receipt digest, edition or candidate mismatch.")
    checks = closure.get("checks")
    if (not isinstance(checks, dict) or "primary_sources" in checks or "research_coverage" in closure
            or "reuse_gold_source_evidence" in closure or not isinstance(source.get("checks"), dict)
            or not isinstance(source["checks"].get("primary_sources"), dict)
            or not isinstance(source.get("research_coverage"), list)):
        raise ValueError(f"{run_id} ambiguous or incomplete gold source receipt.")
    expanded = dict(closure)
    del expanded[GOLD_RECEIPT_REF]
    expanded["checks"] = {**checks, "primary_sources": source["checks"]["primary_sources"]}
    expanded["research_coverage"] = source["research_coverage"]
    return expanded


def _review_versions(run, *, root: Path | None = None, read_blob: Callable[[str], bytes] | None = None):
    hydrated = hydrate_run(run, root=root, read_blob=read_blob)
    history = hydrated.get("superseded_reviews", [])
    if not isinstance(history, list) or not all(isinstance(row, dict) for row in history):
        raise ValueError("Invalid superseded review history.")
    return (hydrated, *history)


def check_shared_review_history(
    equity_book: dict,
    gold_book: dict | None = None,
    *,
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
) -> None:
    """Check all links, including superseded candidates, against this same checkout or commit."""
    if not isinstance(equity_book, dict) or not isinstance(equity_book.get("runs"), list):
        raise ValueError("Invalid equity review ledger.")
    for current in equity_book["runs"]:
        if not isinstance(current, dict):
            continue
        for item in _review_versions(current, root=root, read_blob=read_blob):
            closure = item.get("review_closure")
            if not isinstance(closure, dict) or GOLD_RECEIPT_REF not in closure:
                continue
            if gold_book is None and (read_blob is not None or root is not None):
                raw_gold = (
                    read_blob("gold/daily/rsi_metrics.json")
                    if read_blob is not None
                    else read_working_file(root, "gold/daily/rsi_metrics.json")
                )
                gold_book = read_review_book(raw_gold, root=root, read_blob=read_blob)
            if not isinstance(gold_book, dict) or not isinstance(gold_book.get("runs"), list):
                raise ValueError("Invalid gold review ledger.")
            edition = current.get("run_id")
            matches = [g for g in gold_book["runs"] if isinstance(g, dict) and g.get("run_id") == edition]
            if len(matches) != 1 or item.get("run_id") != edition:
                raise ValueError(f"{edition} requires one saved gold receipt.")
            candidates = [
                g for g in _review_versions(matches[0], root=root, read_blob=read_blob)
                if isinstance(g.get("review_closure"), dict)
                and g["review_closure"].get("candidate_sha256") == closure.get("candidate_sha256")
            ]
            if len(candidates) != 1:
                raise ValueError(f"{edition} requires one matching gold review candidate.")
            resolve_equity_receipt(item, candidates[0], root=root, read_blob=read_blob)


def validate_receipt(
    closure: dict, candidate: dict, label: str, *, read: Callable[[str], bytes],
    historical_changes: Iterable[dict[str, str]] = (),
    root: Path | None = None,
    read_blob: Callable[[str], bytes] | None = None,
) -> None:
    closure = hydrate_closure(closure, root=root, read_blob=read_blob)
    if GOLD_RECEIPT_REF in closure or "reuse_gold_source_evidence" in closure:
        raise ValueError(f"{label} contains an unresolved gold source receipt.")
    if closure.get("candidate_sha256") != candidate["candidate_sha256"]:
        raise ValueError(f"{label} review candidate digest differs from the current manuscripts and source data.")
    checks = closure.get("checks")
    if not isinstance(checks, dict) or set(checks) != set(CHECK_IDS):
        raise ValueError(f"{label} requires evidence for exactly these five checks: {', '.join(CHECK_IDS)}.")
    for check_id in CHECK_IDS:
        check = checks[check_id]
        evidence = check.get("evidence") if isinstance(check, dict) else None
        paths = check.get("files") if isinstance(check, dict) else None
        if (
            not isinstance(evidence, str) or not evidence.strip()
            or not isinstance(paths, list) or not paths
            or any(not isinstance(path, str) or path not in candidate["files"] for path in paths)
            or len(set(paths)) != len(paths)
        ):
            raise ValueError(f"{label} check {check_id} requires an evidence note and candidate file paths.")
    if not {"gold/data_snapshot.json", STATE_PATH} <= set(checks["cross_track"]["files"]):
        raise ValueError(f"{label} cross_track check must reference both source snapshots.")
    sources = checks["primary_sources"].get("source_urls")
    if (
        not isinstance(sources, list) or not sources
        or not all(is_https_source(url, published_source=True, direct=True) for url in sources)
        or len(set(sources)) != len(sources)
    ):
        raise ValueError(f"{label} primary_sources check requires distinct public HTTPS source URLs.")
    _validate_claims(checks["primary_sources"], candidate, label, read)
    if candidate["edition_id"][:15] >= NEWS_REVIEW_FROM:
        _validate_news_review(checks["primary_sources"], candidate, label, read)
    if candidate["edition_id"][:15] >= RESEARCH_REVIEW_CUTOVER:
        _validate_research_coverage(closure, candidate, label, read)
    if candidate["edition_id"][:15] > LAST_LEGACY_BACKFILL_SLOT:
        _validate_resolved_backfill_evidence(closure, candidate, label)
    _validate_historical_review(closure, checks["primary_sources"], historical_changes, label)


def _claim_identity(row: dict) -> tuple:
    return tuple(row.get(field) for field in ("file", "excerpt", "source_url"))


def _validate_news_review(primary_sources, candidate, label, read):
    research = "equity/state/edition_research/"
    claims = {
        _claim_identity(row): row["kind"] for row in primary_sources["claims"]
        if not row["source_file"].startswith(research) and not row["file"].startswith(research)
    }
    caveats = {}

    def has_backfill(ref):
        if not isinstance(ref, dict) or set(ref) != {"track", "id"}:
            return False
        track, item = ref["track"], ref["id"]
        if not isinstance(track, str) or track not in BACKFILL_STATE_PATHS or not isinstance(item, str):
            return False
        if track not in caveats:
            path = BACKFILL_STATE_PATHS[track]
            raw = read(path)
            if hashlib.sha256(raw).hexdigest() != candidate["files"][path]:
                raise ValueError(f"{label} candidate file changed during news verification: {path}.")
            caveats[track] = _backfill_rows(raw, track)
        row = caveats[track].get(("data_caveats", item))
        return row is not None and row["due_session"] > candidate["edition_id"][:15]

    edition_news_review.validate(primary_sources.get("news_review"), candidate, claims, has_backfill)


def _weekend_news_lines(manuscript: str) -> list[str]:
    lines = markdown_prose(manuscript, portal_fences=True).splitlines()
    headings = [index for index, line in enumerate(lines) if line.rstrip() == WEEKEND_NEWS_HEADING]
    if len(headings) != 1:
        return []
    section = []
    for line in lines[headings[0] + 1:]:
        if re.match(r"^#{1,2}\s+\S", line):
            break
        if line.strip() and not re.match(r"^#{1,6}\s+\S", line):
            section.append(line)
    return section


def _validate_research_coverage(
    closure: dict, candidate: dict, label: str, read: Callable[[str], bytes],
) -> None:
    coverage = closure.get("research_coverage")
    if not isinstance(coverage, list):
        raise ValueError(f"{label} requires research_coverage for all ten research lanes.")

    def read_candidate_file(path: str) -> bytes:
        raw = read(path)
        if hashlib.sha256(raw).hexdigest() != candidate["files"][path]:
            raise ValueError(f"{label} candidate file changed during research verification: {path}.")
        return raw

    equity_state = read_candidate_file(STATE_PATH)
    exceptions = json.loads(equity_state).get("publication_exceptions", {})
    outage_dates = {}
    if isinstance(exceptions, dict) and exceptions.get("edition_id") == candidate["edition_id"]:
        market_exceptions = exceptions.get("markets")
        if isinstance(market_exceptions, dict):
            outage_dates = {
                market: entry.get("next_review_session") for market, entry in market_exceptions.items()
                if market in MARKETS and isinstance(entry, dict) and entry.get("kind") == "source_outage"
            }
    seen = set()
    proof_used = set()
    caveats = {}
    verified = {
        _claim_identity(row): row for row in closure["checks"]["primary_sources"]["claims"]
        if row["kind"] in ("fact", "calculation")
    }
    edition = parse_edition_id(candidate["edition_id"])
    weekend_news = edition is not None and requires_weekend_news(edition)
    manuscripts = {}
    for path in candidate["current_manuscripts"]:
        lane = "gold" if path.startswith("gold/") else PUBLIC_DAILY_PATTERNS["equity"].fullmatch(Path(path).name)[2]
        manuscripts[lane] = path
    for row in coverage:
        lane = row.get("lane") if isinstance(row, dict) else None
        if not isinstance(lane, str) or lane not in RESEARCH_LANES or lane in seen:
            raise ValueError(f"{label} research_coverage requires each of the ten known lanes exactly once.")
        seen.add(lane)
        where = f"{label} research_coverage {lane}"
        status = row.get("status")
        if status not in ("verified", "no_change", "market_closed", "pending"):
            raise ValueError(f"{where} requires a valid status.")
        if any(
            not isinstance(value, str) or sum(char.isalnum() for char in value) < 8
            for value in (row.get("scope"), row.get("note"))
        ):
            raise ValueError(f"{where} requires a substantive checked scope and result.")
        urls = row.get("source_urls")
        if (not isinstance(urls, list) or not urls
                or not all(is_https_source(url, published_source=True, direct=True) for url in urls)
                or len(set(urls)) != len(urls)):
            raise ValueError(f"{where} requires distinct direct public HTTPS source URLs.")
        fields = {"lane", "status", "scope", "note", "source_urls"}
        if candidate["edition_id"][:15] >= RESEARCH_SAMPLE_COUNT_CUTOVER and lane in COUNTED_RESEARCH_LANES:
            counts = row.get("sample_counts")
            if (
                not isinstance(counts, dict) or counts.keys() != {"planned", "checked"}
                or type(counts["planned"]) is not int or type(counts["checked"]) is not int
                or not 0 <= counts["checked"] <= counts["planned"]
            ):
                raise ValueError(f"{where} requires sample_counts with 0 <= checked <= planned.")
            if not counts["checked"] and (status == "verified" or (status == "no_change" and counts["planned"])):
                raise ValueError(f"{where} cannot report a checked result without a checked item; disclose pending research.")
            fields.add("sample_counts")
        extra = {"verified": {"evidence"}, "pending": {"backfill"}}.get(status, set())
        if row.keys() != fields | extra:
            raise ValueError(f"{where} has missing or unexpected fields for status {status}.")
        if lane in manuscripts and status not in ("verified", "pending"):
            raise ValueError(f"{where} for a new manuscript requires a verified claim or disclosed pending data.")
        if lane in outage_dates and status != "pending":
            raise ValueError(f"{where} for a source_outage requires pending research and a public disclosure.")

        weekend_lines = None
        if weekend_news and lane in MARKETS and lane in manuscripts:
            weekend_lines = _weekend_news_lines(read_candidate_file(manuscripts[lane]).decode("utf-8"))
            if not any(sum(char.isalnum() for char in line) >= 8 for line in weekend_lines):
                raise ValueError(f"{where} requires a nonempty '{WEEKEND_NEWS_HEADING}' in its current manuscript.")

        if status == "verified":
            proof = row["evidence"]
            identity = _claim_identity(proof) if isinstance(proof, dict) else ()
            paths = LANE_STATE_FILES[lane]
            if lane in ("cross_asset", "community", "focus_stocks"):
                paths = paths.union(manuscripts.values())
            elif lane in manuscripts:
                paths = paths | {manuscripts[lane]}
            if (not identity or not all(isinstance(value, str) for value in identity)
                    or proof.keys() != {"file", "excerpt", "source_url"}
                    or identity not in verified or identity[0] not in paths or identity[2] not in urls):
                raise ValueError(f"{where} must bind a verified fact or calculation from a relevant candidate file and source.")
            if weekend_lines is not None:
                claim = verified[identity]
                if (
                    claim["kind"] != "fact" or claim["file"] != manuscripts[lane]
                    or claim["source_file"] != claim["file"]
                    or not any(
                        claim["excerpt"] in MARKDOWN_LINK_RE.sub(r"\1", line)
                        and claim["source_url"] in depth_row_urls(line)
                        for line in weekend_lines
                    )
                ):
                    raise ValueError(
                        f"{where} requires a fact and its direct source on the same line in "
                        f"'{WEEKEND_NEWS_HEADING}' of its current manuscript."
                    )
            if identity in proof_used:
                raise ValueError(f"{where} repeats a proof already used by another lane.")
            proof_used.add(identity)
        elif status == "market_closed":
            if lane not in candidate["market_closed_research_lanes"]:
                raise ValueError(f"{where} may use market_closed only for a calendar-planned market reuse.")
            hosts = MARKET_CALENDAR_HOSTS[lane]
            if not any(
                hostname == host or hostname.endswith("." + host)
                for url in urls for hostname in (urlsplit(url).hostname,) for host in hosts
            ):
                raise ValueError(f"{where} requires an official exchange calendar source.")
        elif status == "pending":
            ref = row["backfill"]
            track, item = (ref.get("track"), ref.get("id")) if isinstance(ref, dict) else (None, None)
            if (not isinstance(track, str) or track not in BACKFILL_STATE_PATHS
                    or not isinstance(item, str) or ref.keys() != {"track", "id"}):
                raise ValueError(f"{where} pending requires a valid track and backfill ID.")
            path = BACKFILL_STATE_PATHS[track]
            if track not in caveats:
                raw = equity_state if track == "equity" else read_candidate_file(path)
                caveats[track] = _backfill_rows(raw, track)
            caveat = caveats[track].get(("data_caveats", item))
            if (not caveat or caveat["market"] not in LANE_BACKFILL_MARKETS[lane]
                    or caveat["due_session"] <= candidate["edition_id"][:15]):
                raise ValueError(f"{where} requires a matching disclosed data caveat with a future review slot.")
            if lane in outage_dates and (track != "equity" or caveat["due_session"] != outage_dates[lane]):
                raise ValueError(f"{where} source_outage requires the corresponding equity disclosure's review slot.")
            if (track, item) in proof_used:
                raise ValueError(f"{where} repeats a disclosed data caveat already used by another lane.")
            proof_used.add((track, item))
    if missing := RESEARCH_LANES.keys() - seen:
        raise ValueError(f"{label} research_coverage missing lanes: {', '.join(sorted(missing))}.")


def _validate_resolved_backfill_evidence(closure: dict, candidate: dict, label: str) -> None:
    rechecks = closure.get("backfill_rechecks", [])
    if not isinstance(rechecks, list):
        raise ValueError(f"{label} review_closure.backfill_rechecks must be an array.")
    current_files = {STATE_PATH, *FIXED_PATHS, *candidate["current_manuscripts"]}
    verified = {
        (claim["file"], claim["excerpt"], claim["source_url"])
        for claim in closure["checks"]["primary_sources"]["claims"]
        if claim["kind"] in {"fact", "calculation"} and claim["file"] in current_files
    }
    for recheck in rechecks:
        if not isinstance(recheck, dict):
            raise ValueError(f"{label} review_closure.backfill_rechecks entries must be objects.")
        if recheck.get("status") != "resolved":
            continue
        path, excerpt, source = (recheck.get(key) for key in ("file", "excerpt", "source_url"))
        item = recheck.get("id")
        if any(not isinstance(value, str) or not value.strip() for value in (path, excerpt, source)):
            raise ValueError(f"{label} resolved backfill {item} requires its verified file and excerpt.")
        if (path, excerpt, source) not in verified:
            raise ValueError(f"{label} resolved backfill {item} must cite a verified fact or calculation with the same source.")


def _validate_historical_review(closure: dict, primary_sources: dict, changes: Iterable[dict[str, str]], label: str) -> None:
    removals = closure.get("historical_removals", [])
    if not isinstance(removals, list):
        raise ValueError(f"{label} historical_removals must be an array.")
    reasons = set()
    for entry in removals:
        path = entry.get("file") if isinstance(entry, dict) else None
        reason = entry.get("reason") if isinstance(entry, dict) else None
        if (not isinstance(path, str) or not _published_daily_paths((path,)) or path in reasons
                or not isinstance(reason, str) or sum(char.isalnum() for char in reason) < 8):
            raise ValueError(f"{label} historical removal requires a unique manuscript file and substantive reason.")
        reasons.add(path)
    claims = {row["file"] for row in primary_sources["claims"]}
    for change in changes:
        path = change["path"]
        if change["status"] == "removed":
            if path not in reasons:
                raise ValueError(f"{label} must document why this historical manuscript was removed: {path}.")
        elif path not in claims:
            raise ValueError(f"{label} must cite evidence for a claim in the changed historical manuscript: {path}.")


def _validate_event_checks(check: dict, events: dict[str, dict], label: str) -> set[str]:
    rows = check.get("schedule_checks", [])
    if not isinstance(rows, list) or (events and POLICY_CALENDAR_PATH not in check["files"]):
        raise ValueError(f"{label} primary_sources requires schedule_checks and the candidate policy calendar.")
    seen = set()
    sources = set()
    fields = ("date_cst", "end_date_cst", "time_cst", "source_url")
    for row in rows:
        key = row.get("event_id") if isinstance(row, dict) else None
        event = events.get(key) if isinstance(key, str) else None
        if event is None or key in seen or any(row.get(field) != event.get(field) for field in fields):
            raise ValueError(f"{label} schedule_checks must match an outstanding event's date, time and source: {key!r}.")
        url = row.get("source_url")
        note = row.get("verification")
        if (not is_policy_event_source(url) or url not in check["source_urls"]
                or not isinstance(note, str) or sum(char.isalnum() for char in note) < 8):
            raise ValueError(f"{label} schedule_checks {key!r} requires its direct source and a substantive verification note.")
        seen.add(key)
        sources.add(url)
    if missing := events.keys() - seen:
        raise ValueError(f"{label} schedule_checks missing imminent policy events: {', '.join(sorted(missing))}.")
    return sources


def _validate_claims(
    check: dict, candidate: dict, label: str, read: Callable[[str], bytes],
) -> None:
    claims = check.get("claims")
    if not isinstance(claims, list) or not claims:
        raise ValueError(f"{label} primary_sources requires claim-level verification entries.")
    strict_claims = candidate["edition_id"][:15] > LAST_LEGACY_CLAIMS_SLOT
    current_manuscripts = set(candidate["current_manuscripts"])
    contents: dict[str, str] = {}
    claim_texts: dict[str, str] = {}
    markdown_sources: dict[str, set[str]] = {}

    def content(path: str) -> str:
        if path not in contents:
            raw = read(path)
            if hashlib.sha256(raw).hexdigest() != candidate["files"][path]:
                raise ValueError(f"{label} reviewed file changed during verification: {path}.")
            text = raw.decode("utf-8")
            contents[path] = markdown_prose(text, portal_fences=strict_claims) if path.endswith(".md") else text
        return contents[path]

    def checked_material(relative):
        path = relative.as_posix()
        raw = read(path)
        if hashlib.sha256(raw).hexdigest() != candidate["files"].get(path):
            raise ValueError(f"{label} reviewed material changed during verification: {path}.")
        return raw

    policy_briefs = _reviewable_policy_briefs(
        content(POLICY_CALENDAR_PATH), material_reader=checked_material,
    ) if strict_claims else {}
    reviewed_briefs = set()
    reviewed_policy_sources = set()
    reviewed_policy_exposures = set()
    reviewed_kinds: dict[str, set[str]] = {}
    checked_manuscript_claims: dict[tuple[str, str, str], set[tuple[str, str]]] = {}
    reviewed_excerpts: dict[str, list[tuple[str, str]]] = {}
    used_sources = set()
    if candidate["edition_id"][:15] >= POLICY_EVENT_AUDIT_START:
        events = _near_term_policy_events(content(POLICY_CALENDAR_PATH), candidate["edition_id"])
        used_sources.update(_validate_event_checks(check, events, label))
    seen = set()
    for index, entry in enumerate(claims, start=1):
        where = f"{label} primary_sources claim {index}"
        if not isinstance(entry, dict):
            raise ValueError(f"{where} must be an object.")
        path, excerpt, source_path, url, verification = (
            entry.get(key) for key in ("file", "excerpt", "source_file", "source_url", "verification")
        )
        if any(not isinstance(value, str) or not value.strip() for value in (path, excerpt, source_path, url, verification)):
            raise ValueError(f"{where} requires file, excerpt, source_file, source_url and verification.")
        if sum(char.isalnum() for char in excerpt) < 8 or sum(char.isalnum() for char in verification) < 8:
            raise ValueError(f"{where} requires a substantive excerpt and verification note.")
        if path not in check["files"] or source_path not in check["files"] or url not in check["source_urls"]:
            raise ValueError(f"{where} references a file or source outside the primary_sources check.")
        kind = entry.get("kind")
        if kind not in ("fact", "calculation", "inference"):
            raise ValueError(f"{where} requires kind fact, calculation or inference.")
        brief_id = None
        if strict_claims and path == POLICY_CALENDAR_PATH:
            brief_id = entry.get("policy_brief_id")
            brief = policy_briefs.get(brief_id) if isinstance(brief_id, str) else None
            if brief is None or source_path != path:
                raise ValueError(f"{where} must cite its policy_brief_id in {path}.")
            if kind == "inference" and brief.get("event_record") and "material" in brief:
                instrument = entry.get("instrument_id")
                if not any(row["instrument_id"] == instrument and row["direction"] != "uncertain"
                           and row["mechanism"] == excerpt for row in brief.get("exposures", ())):
                    raise ValueError(f"{where} must cite the exact exposure mechanism and instrument.")
                reviewed_policy_exposures.add((brief_id, instrument, excerpt))
            elif not any(isinstance(value, str) and excerpt in value
                         for value in (brief.get("headline"), brief.get("summary"))):
                raise ValueError(f"{where} must cite the headline or summary of its policy_brief_id in {path}.")
            if url not in policy_brief_links(brief):
                raise ValueError(f"{where} source URL does not belong to policy brief {brief_id}.")
            if kind == "fact":
                reviewed_policy_sources.add((brief_id, url))
                if excerpt == brief.get("summary"):
                    reviewed_briefs.add(brief_id)
        else:
            if excerpt != excerpt.strip() or len(excerpt.splitlines()) != 1:
                raise ValueError(f"{where} excerpt does not match the reviewed file: {path}.")
            if path not in claim_texts:
                text = content(path)
                claim_texts[path] = MARKDOWN_LINK_RE.sub(r"\1", text) if strict_claims and path.endswith(".md") else text
            if excerpt not in claim_texts[path]:
                raise ValueError(f"{where} excerpt does not match the reviewed file: {path}.")
            source_text = content(source_path)
            if strict_claims and source_path.endswith(".md"):
                if source_path not in markdown_sources:
                    markup = re.sub(r"`[^`\n]+`|<code>[^\n]*?</code>", " ", source_text, flags=re.IGNORECASE)
                    if source_path.startswith("gold/"):
                        markup = re.sub(r"<strong>[^\n]*?</strong>", " ", markup, flags=re.IGNORECASE)
                    markdown_sources[source_path] = {
                        target for caption, target in MARKDOWN_LINK_RE.findall(markup) if caption.strip()
                    }
                if url not in markdown_sources[source_path]:
                    raise ValueError(f"{where} source URL does not match a citation link target in {source_path}.")
            elif not re.search(rf"[\s<('=\"]{re.escape(url)}(?=$|[\s>')\"])", " " + html.unescape(source_text)):
                raise ValueError(f"{where} source URL does not match a citation in {source_path}.")
        if strict_claims and path in current_manuscripts:
            normalized = "".join(char for char in excerpt if char.isalnum())
            earlier = reviewed_excerpts.setdefault(path, [])
            if any(
                prior_kind != kind and (prior_excerpt in normalized or normalized in prior_excerpt)
                for prior_kind, prior_excerpt in earlier
            ):
                raise ValueError(f"{where} classifies the same claim excerpt as multiple kinds.")
            earlier.append((kind, normalized))
            checked_manuscript_claims.setdefault((path, kind, excerpt), set()).add((source_path, url))
        key = (path, brief_id, excerpt, url, entry.get("instrument_id") if brief_id and kind == "inference" else None)
        if key in seen:
            raise ValueError(f"{where} repeats an already verified claim and source.")
        seen.add(key)
        reviewed_kinds.setdefault(path, set()).add(kind)
        used_sources.add(url)
    if missing := current_manuscripts - reviewed_kinds.keys():
        raise ValueError(f"{label} primary_sources missing claims for current manuscripts: {', '.join(sorted(missing))}.")
    for path in candidate["current_manuscripts"]:
        kinds = reviewed_kinds[path]
        if strict_claims and kinds != {"fact", "calculation", "inference"}:
            raise ValueError(f"{label} primary_sources must review a fact, calculation and inference in {path}.")
        if not strict_claims and ("inference" not in kinds or not kinds.intersection({"fact", "calculation"})):
            raise ValueError(f"{label} primary_sources must review an observed fact or calculation and an inference in {path}.")
        if candidate["edition_id"][:15] >= RESEARCH_DEPTH_STARTS:
            rows = depth_rows(content(path))
            for row, kind in (("复算", "calculation"), ("核心判断", "inference")):
                excerpt = MARKDOWN_LINK_RE.sub(r"\1", rows.get(row, ""))
                if (path, kind, excerpt) not in checked_manuscript_claims:
                    raise ValueError(f"{label} primary_sources must review the exact {row} as {kind} in {path}.")
            for row in ("支持证据", "反面证据"):
                sentence = rows[row]
                excerpt = MARKDOWN_LINK_RE.sub(r"\1", sentence)
                urls = depth_row_urls(sentence)
                if not urls:
                    raise ValueError(f"{label} primary_sources requires a visible direct source for {row} in {path}.")
                checked = checked_manuscript_claims.get((path, "fact", excerpt), set())
                for url in sorted(urls):
                    if (path, url) not in checked:
                        raise ValueError(
                            f"{label} primary_sources must verify the exact {row} as fact in {path} with its source {url}."
                        )
    published_briefs = {brief_id: brief for brief_id, brief in policy_briefs.items() if _published_policy_brief(brief)}
    missing_briefs = published_briefs.keys() - reviewed_briefs
    if missing_briefs:
        raise ValueError(f"{label} primary_sources missing summary facts for published policy briefs: {', '.join(sorted(missing_briefs))}.")
    for brief_id, brief in published_briefs.items():
        for url in policy_brief_links(brief):
            if (brief_id, url) not in reviewed_policy_sources:
                raise ValueError(f"{label} primary_sources has unverified published policy source for {brief_id}: {url}.")
        if (brief.get("material_status") == "verified" and brief.get("status") in {"confirmed", "effective"}
                and any((brief_id, row["instrument_id"], row["mechanism"]) not in reviewed_policy_exposures
                        for row in brief.get("exposures", ()) if row["direction"] != "uncertain")):
            raise ValueError(f"{label} primary_sources has unreviewed directional exposure for {brief_id}.")
    if used_sources != set(check["source_urls"]):
        raise ValueError(f"{label} primary_sources includes unused source URLs.")

#!/usr/bin/env python3
"""Serialize editions and complete them against their own publication receipts."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import difflib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Callable, NamedTuple
from urllib.parse import urlsplit
from uuid import uuid4

if __package__:
    from . import edition_coordination as coordination, pages_release, review_evidence
    from .gir_core.time_cst import edition_window
    from .state_transaction import state_read_lock
else:
    import edition_coordination as coordination
    import pages_release
    import review_evidence
    from gir_core.time_cst import edition_window
    from state_transaction import state_read_lock

ROOT = Path(__file__).resolve().parent.parent
BEIJING = timezone(timedelta(hours=8))
EDITION_RE = re.compile(r"(\d{4}-\d{2}-\d{2})_(0730|1130|1800)(?:_r([2-9]|[1-9]\d+))?")
PHASES = ("research", "gold", "equity", "publish")
GOLD_HISTORY_LEDGERS = ("gold/daily/AUDIT_LOG.md", "gold/daily/CHANGELOG.md")
SCHEDULED_RUNTIME_PATHS = (
    "scripts", "tests", ".github/workflows", "automations", "AGENTS.md", ".agents",
    ":(glob)gold/**/*.py", ":(glob)equity/**/*.py",
    ":(glob)gold/**/AGENTS.md", ":(glob)equity/**/AGENTS.md",
    "gold/daily/DAILY_FORMAT_SPEC.md", "equity/GEMINI.md", "equity/DAILY_REPORT_SPEC.md",
)
EXTENDED_EQUITY_STATE_FILES = (
    "equity/state/multi_asset_channels.json",
    "equity/state/etf_universe.json",
    "equity/state/deep_dossiers.json",
    "equity/state/policy_calendar.json",
)
LAST_EDITION_WITHOUT_REVIEW = ("2026-11-25", 1800, 2)
LAST_EDITION_WITHOUT_REVIEW_CLOSURE = ("2026-11-25", 1800, 3)
SHA_RE = re.compile(r"[a-f0-9]{40}")
REPOSITORY_RE = re.compile(r"[\w.-]+/[\w.-]+", re.ASCII)
DEPLOY_JOB = "Deploy to GitHub Pages"
PAGES_ACTIONS_PROBE_SECONDS = 15
PAGES_PUBLIC_VERIFY_SECONDS = 100
_STRIPPED_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GH_REPO",
    "GIT_TERMINAL_PROMPT",
)
_PROXY_ENV_VARS = (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
)


class DeploymentPending(ValueError):
    """The push is recorded, but Pages has not reported a deployment yet."""


def _clean_env() -> dict[str, str]:
    """Return a sanitized subprocess environment isolated from inherited Git/GitHub overrides."""
    env = os.environ.copy()
    for key in _STRIPPED_ENV_VARS:
        env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    return env


def _strip_proxy_env(env: dict[str, str]) -> dict[str, str]:
    """Return a copy of env with HTTP/HTTPS/ALL proxy variables removed for direct fallback."""
    cleaned = dict(env)
    for key in _PROXY_ENV_VARS:
        cleaned.pop(key, None)
    return cleaned


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cst_now() -> str:
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def _load_phase_timestamps(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(obj, dict):
        return {}
    return {str(k): str(v) for k, v in obj.items() if isinstance(k, str) and isinstance(v, str)}


def _parse_iso_ts(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=BEIJING)
    except (TypeError, ValueError):
        return None


def _compute_phase_durations(
    timestamps: dict[str, str], final_phase: str | None = None,
) -> dict[str, float]:
    parsed: dict[str, datetime] = {}
    for key, raw_ts in timestamps.items():
        dt = _parse_iso_ts(raw_ts)
        if dt is not None:
            parsed[key] = dt
    if not parsed:
        return {}
    durations: dict[str, float] = {}
    for label, start_k, end_k in (
        ("research", "begin", "gold"),
        ("gold", "gold", "equity"),
        ("equity", "equity", "publish"),
        ("publish", "publish", "complete"),
    ):
        if start_k in parsed and end_k in parsed:
            durations[label] = round(max(0.0, (parsed[end_k] - parsed[start_k]).total_seconds()), 1)
    if "fail" in parsed:
        fail_phase = final_phase if final_phase in PHASES else None
        if fail_phase is not None and fail_phase not in durations:
            start_k = "begin" if fail_phase == "research" else fail_phase
            if start_k in parsed:
                durations[fail_phase] = round(
                    max(0.0, (parsed["fail"] - parsed[start_k]).total_seconds()), 1
                )
    if "begin" in parsed:
        end_key = "complete" if "complete" in parsed else ("fail" if "fail" in parsed else None)
        if end_key is not None:
            durations["total"] = round(
                max(0.0, (parsed[end_key] - parsed["begin"]).total_seconds()), 1
            )
    return durations


def _record_phase_timestamp(
    runs: sqlite3.Connection, token: str, key: str, ts: str | None = None,
) -> dict[str, str]:
    row = runs.execute(
        "SELECT timestamps_json FROM phase_timestamps WHERE token = ?", (token,),
    ).fetchone()
    data = _load_phase_timestamps(row["timestamps_json"] if row is not None else None)
    data[key] = ts or cst_now()
    runs.execute(
        "INSERT INTO phase_timestamps(token, timestamps_json) VALUES (?, ?) "
        "ON CONFLICT(token) DO UPDATE SET timestamps_json = excluded.timestamps_json",
        (token, json.dumps(data, ensure_ascii=False)),
    )
    return data


def edition_id(value: str) -> str:
    match = EDITION_RE.fullmatch(value)
    if match is None:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD_0730, YYYY-MM-DD_1130 or YYYY-MM-DD_1800, optionally followed by _rN")
    try:
        datetime.strptime(match[1], "%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def git_value(*args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, env=_clean_env(), text=True, timeout=15
    ).strip()


def github_repository(url: str) -> str:
    """Read a repository name from the GitHub URL forms used by Git."""
    patterns = (
        r"(?i:https://)(?:[^/@\s]+@)?(?i:github\.com)/([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        r"(?i:ssh://)(?:[\w.-]+@)?(?i:github\.com|[\w.-]*github[\w.-]*)(?::\d+)?/([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        r"(?:[\w.-]+@)?(?i:github\.com|[\w.-]*github[\w.-]*):([\w.-]+/[\w.-]+?)(?:\.git)?/?",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, url.strip(), flags=re.ASCII)
        if match:
            return match[1]
    raise ValueError("Publication requires an origin URL that identifies a github.com repository.")


def _git_object_exists(spec: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", spec],
        cwd=ROOT,
        env=_clean_env(),
        capture_output=True,
        timeout=15,
    )
    return result.returncode == 0


def _git_is_ancestor(ancestor: str, descendant: str) -> bool:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=ROOT,
        env=_clean_env(),
        capture_output=True,
        timeout=15,
    )
    return result.returncode == 0


def git_directory() -> Path:
    return Path(git_value("rev-parse", "--path-format=absolute", "--git-common-dir"))


def push_intent_path(git_dir: Path, token: str) -> Path:
    return git_dir / f"edition-push-{token}.json"


@contextmanager
def _idle_publish_lock():
    with (git_directory() / "publish_site.lock").open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("The publisher is active in this checkout. Retry after it exits.") from exc
        yield


def open_runs(*, git_dir: Path | None = None) -> sqlite3.Connection:
    db_path = (git_directory() if git_dir is None else git_dir) / "edition-runs.sqlite3"
    if not db_path.exists():
        try:
            fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
    runs = sqlite3.connect(db_path, timeout=10)
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    runs.row_factory = sqlite3.Row
    runs.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            token TEXT PRIMARY KEY, edition TEXT NOT NULL, phase TEXT NOT NULL,
            status TEXT NOT NULL, started TEXT NOT NULL, updated TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_running_edition ON runs(status) WHERE status = 'running';
        CREATE UNIQUE INDEX IF NOT EXISTS one_completed_edition ON runs(edition) WHERE status = 'complete';
        CREATE TABLE IF NOT EXISTS attempts (
            token TEXT PRIMARY KEY REFERENCES runs(token),
            source TEXT NOT NULL, base_sha TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS publication_inputs (
            token TEXT PRIMARY KEY REFERENCES runs(token),
            preexisting TEXT NOT NULL, admitted TEXT
        );
        CREATE TABLE IF NOT EXISTS publication_upstreams (
            token TEXT NOT NULL REFERENCES runs(token), sha TEXT NOT NULL,
            repository TEXT NOT NULL, upstream TEXT NOT NULL, PRIMARY KEY (token, sha, repository)
        );
        CREATE TABLE IF NOT EXISTS publications (
            token TEXT PRIMARY KEY REFERENCES runs(token),
            sha TEXT NOT NULL, repository TEXT NOT NULL, assets_json TEXT,
            deployed_sha TEXT
        );
        CREATE TABLE IF NOT EXISTS phase_timestamps (
            token TEXT PRIMARY KEY REFERENCES runs(token),
            timestamps_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS run_leases (
            token TEXT PRIMARY KEY REFERENCES runs(token),
            fencing_token TEXT NOT NULL
        );
    """)
    pub_cols = {row["name"] for row in runs.execute("PRAGMA table_info(publications)").fetchall()}
    if "deployed_sha" not in pub_cols:
        runs.execute("ALTER TABLE publications ADD COLUMN deployed_sha TEXT")
    return runs


def _ensure_run_leases_table(runs: sqlite3.Connection) -> None:
    runs.execute(
        "CREATE TABLE IF NOT EXISTS run_leases ("
        "token TEXT PRIMARY KEY REFERENCES runs(token), "
        "fencing_token TEXT NOT NULL"
        ")"
    )


def _stored_fencing_token(runs: sqlite3.Connection, token: str) -> str | None:
    _ensure_run_leases_table(runs)
    row = runs.execute("SELECT fencing_token FROM run_leases WHERE token = ?", (token,)).fetchone()
    if row is None:
        return None
    val = row["fencing_token"]
    return str(val) if isinstance(val, str) and val.strip() else None


def _store_fencing_token(runs: sqlite3.Connection, token: str, fencing_token: str | None) -> None:
    if isinstance(fencing_token, str) and fencing_token.strip():
        _ensure_run_leases_table(runs)
        runs.execute(
            "INSERT INTO run_leases(token, fencing_token) VALUES (?, ?) "
            "ON CONFLICT(token) DO UPDATE SET fencing_token = excluded.fencing_token",
            (token, fencing_token),
        )


def active_run(runs: sqlite3.Connection, token: str) -> sqlite3.Row:
    row = runs.execute("SELECT * FROM runs WHERE token = ? AND status = 'running'", (token,)).fetchone()
    if row is None:
        raise ValueError("This run token does not hold the current edition lock.")
    return row


def _publication(runs: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return runs.execute("SELECT * FROM publications WHERE token = ?", (token,)).fetchone()


def scheduled_edition(slot: str) -> str:
    """Resolve today's or yesterday's slot without blocking on schedule time windows."""
    if slot not in {"0730", "1130", "1800"}:
        raise ValueError(f"Unknown scheduled slot: {slot!r}")
    now = datetime.now(BEIJING)
    for day in (now.date(), now.date() - timedelta(days=1)):
        edition = f"{day.isoformat()}_{slot}"
        first, last = edition_window(edition)
        if first <= now <= last:
            return edition
    if slot == "1800" and now.hour < 6:
        return f"{(now.date() - timedelta(days=1)).isoformat()}_{slot}"
    return f"{now.date().isoformat()}_{slot}"


def _reap_stale_unpushed_run(
    runs: sqlite3.Connection, next_edition: str, max_idle_hours: float = 2.0,
) -> tuple[str, str] | None:
    """Internal helper assuming _idle_publish_lock() and BEGIN IMMEDIATE are already held.

    Does NOT touch active.json directly; callers must sync coordination only AFTER SQLite commits.
    """
    if runs.execute(
        "SELECT 1 FROM runs WHERE edition = ? AND status = 'complete'", (next_edition,),
    ).fetchone():
        return None
    active = runs.execute(
        "SELECT token, edition, phase, updated FROM runs WHERE status = 'running'"
    ).fetchone()
    if active is None or active["edition"] == next_edition:
        return None
    active_key = _edition_key(active["edition"])
    next_key = _edition_key(next_edition)
    if active_key is None or next_key is None or active_key >= next_key:
        return None
    token = active["token"]
    push_started = (
        _publication(runs, token) is not None
        or push_intent_path(git_directory(), token).exists()
    )
    if push_started:
        return None
    try:
        raw_updated = str(active["updated"]).replace("Z", "+00:00")
        updated_dt = datetime.fromisoformat(raw_updated)
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    now_dt = datetime.fromisoformat(utc_now().replace("Z", "+00:00"))
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    if now_dt - updated_dt <= timedelta(hours=max_idle_hours):
        return None
    outcome = f"Auto-reaped stale unpushed lock (>{max_idle_hours:g}h inactive) before {next_edition}"
    runs.execute(
        "UPDATE runs SET status = 'failed', updated = ?, outcome = ? WHERE token = ? AND status = 'running'",
        (utc_now(), outcome, token),
    )
    _record_phase_timestamp(runs, token, "fail")
    print(
        f"[NOTICE] Auto-reaped stale unpushed run {active['edition']} "
        f"({active['phase']}, attempt {token[:12]}, last update {active['updated']}) "
        f"before {next_edition}.",
        file=sys.stderr,
    )
    return active["edition"], token


def reap_stale_unpushed_run(
    runs: sqlite3.Connection, next_edition: str, max_idle_hours: float = 2.0,
) -> str | None:
    """Reap an orphaned unpushed running lock from an older edition after prolonged inactivity."""
    with _idle_publish_lock():
        with runs:
            runs.execute("BEGIN IMMEDIATE")
            reaped = _reap_stale_unpushed_run(runs, next_edition, max_idle_hours=max_idle_hours)
        if reaped is not None:
            reaped_edition, reaped_token = reaped
            _sync_terminal(runs, reaped_token)
            return reaped_edition
        return None


def _check_scheduled_floor(runs: sqlite3.Connection, edition: str, base_sha: str) -> None:
    candidates = [
        row["edition"] for row in runs.execute("""
            SELECT runs.edition FROM runs
            LEFT JOIN attempts USING(token)
            LEFT JOIN publications USING(token)
            WHERE runs.status = 'complete' OR publications.sha IS NOT NULL
               OR attempts.source LIKE 'antigravity-%'
        """)
    ]
    for file in pages_release.EDITION_PATHS:
        reference = f"{base_sha}:{file}"
        if _git_object_exists(reference):
            snapshot = json.loads(git_value("show", reference))
            if not isinstance(snapshot, dict) or _edition_key(snapshot.get("edition_id")) is None:
                raise ValueError(f"Cannot establish the scheduled edition floor from {file}.")
            candidates.append(snapshot["edition_id"])
    floor = max((key for value in candidates if (key := _edition_key(value))), default=None)
    requested = _edition_key(edition)
    if requested is None:
        raise ValueError(f"Invalid scheduled edition {edition}.")
    if floor is not None and requested < floor:
        day, slot, revision = floor
        label = f"{day}_{slot:04d}" + (f"_r{revision}" if revision > 1 else "")
        raise ValueError(f"Scheduled edition {edition} cannot go back before {label}.")


def check_scheduled_runtime(git: Callable[..., str]) -> None:
    """Keep a scheduled edition on the reviewed workflow and rule baseline."""
    drift = git("--no-optional-locks", "status", "--short", "--untracked-files=all", "--", *SCHEDULED_RUNTIME_PATHS)
    if drift:
        examples = ", ".join(line.strip() for line in drift.splitlines()[:5])
        raise ValueError(
            "Scheduled edition cannot continue with uncommitted workflow or research code or publishing rules. "
            f"Publish the maintenance baseline separately. Local changes: {examples}"
        )


def _check_frozen_scheduled_runtime(base_sha: str, candidate: str) -> None:
    paths = git_value(
        "diff", "--name-only", "--no-renames", "-z", base_sha, candidate, "--", *SCHEDULED_RUNTIME_PATHS,
    )
    if paths:
        examples = ", ".join(paths.rstrip("\0").split("\0")[:5])
        raise ValueError(
            f"Scheduled edition workflow differs from its starting commit {base_sha[:12]}: {examples}. "
            "Publish the maintenance baseline separately before starting another attempt."
        )


def _check_scheduled_checkout(base_sha: str) -> None:
    """Catch worktree states that publication would reject after research has started."""
    try:
        branch = git_value("symbolic-ref", "--quiet", "--short", "HEAD")
    except subprocess.CalledProcessError:
        branch = ""
    if branch != "main":
        raise ValueError("Scheduled editions require branch main, the branch used for publication.")
    checkout_dir = Path(git_value("rev-parse", "--absolute-git-dir"))
    if any((checkout_dir / name).exists() for name in ("MERGE_HEAD", "rebase-merge", "rebase-apply")):
        raise ValueError("Complete the current Git merge or rebase before starting scheduled research.")
    check_scheduled_runtime(git_value)
    staged = git_value("diff", "--cached", "--name-only", "--no-renames", "-z")
    if staged:
        examples = ", ".join(staged.rstrip("\0").split("\0")[:5])
        raise ValueError(f"Scheduled editions cannot start with existing staged changes: {examples}.")
    with state_read_lock(ROOT):
        _check_gold_ledger_history(base_sha, None)


def _coordination_folder():
    """Local-only repositories have no publication destination or shared lease."""
    if not (ROOT / ".github/workflows/deploy-pages.yml").is_file():
        return None
    origin = subprocess.run(["git", "--git-dir", str(git_directory()), "remote", "get-url", "origin"],
                            cwd=ROOT, env=_clean_env(),
                            text=True, capture_output=True, timeout=10)
    if origin.returncode:
        return None
    return coordination.location(github_repository(origin.stdout.strip()))


def preflight(edition):
    """Inspect only. The real begin still acquires locks and checks for races."""
    edition_id(edition)
    base = git_value("rev-parse", "HEAD")
    _check_scheduled_checkout(base)
    common = git_directory()
    folder = _coordination_folder()
    if folder:
        coordination.check(folder, common, edition)
    changes = _publication_changes()
    if changes:
        raise ValueError("Preexisting publication inputs would be excluded: " + ", ".join(sorted(changes)[:5]))
    db = common / "edition-runs.sqlite3"
    if db.exists():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as runs:
            record = runs.execute("SELECT edition, status FROM runs WHERE status = 'running' OR "
                                  "(status = 'complete' AND edition = ?) LIMIT 1", (edition,)).fetchone()
            if record:
                raise ValueError(f"{record[0]} is {record[1]}. Check status before opening an edition.")
    for name in pages_release.EDITION_PATHS:
        if _git_object_exists(f"{base}:{name}"):
            previous = json.loads(git_value("show", f"{base}:{name}"))["edition_id"]
            if _edition_key(edition) <= _edition_key(previous):
                raise ValueError(f"Formal edition must follow {previous}. Use a revision for corrections.")
    return {"edition": edition, "base_sha": base, "shared_coordination": folder is not None}


def import_receipts(source, *, apply=False):
    """Read trusted local history, never replicate credentials or assume deployment from a push."""
    folder = _coordination_folder()
    if not folder:
        raise ValueError("A GitHub publication origin is required for receipt import.")
    records = []
    skipped = []
    with closing(sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        cols = {r["name"] for r in db.execute("PRAGMA table_info(publications)")}
        field = "deployed_sha" if "deployed_sha" in cols else "NULL AS deployed_sha"
        for row in db.execute(f"SELECT edition, updated, sha, {field}, repository, "
                              "substr(outcome,1,40) AS verified_sha FROM runs "
                              "LEFT JOIN publications USING(token) WHERE status = 'complete' ORDER BY edition"):
            item = dict(row)
            if (not _edition_key(item["edition"]) or not SHA_RE.fullmatch(item["sha"] or "")
                    or not SHA_RE.fullmatch(item["verified_sha"] or "")
                    or not REPOSITORY_RE.fullmatch(item["repository"] or "")
                    or coordination.location(item["repository"]) != folder
                    or not _parse_iso_ts(item["updated"])):
                skipped.append(item["edition"])
                continue
            if item["deployed_sha"] and item["deployed_sha"] != item["verified_sha"]:
                raise ValueError(f"Completion proof disagrees for {item['edition']}")
            item["deployed_sha"] = item["verified_sha"]
            records.append(coordination.proof(item))
    if apply:
        with coordination.locked(folder):
            for receipt in records:
                coordination.check_receipt(folder, receipt)
            for receipt in records:
                coordination.store_receipt(folder, receipt)
    return {"mode": "import" if apply else "dry-run", "eligible": len(records),
            "editions": [r["edition"] for r in records], "skipped": skipped}


def _sync_terminal(runs, token, url=None):
    folder = _coordination_folder()
    if not folder:
        return
    row = runs.execute("SELECT edition, status, updated, sha, deployed_sha, repository "
                       "FROM runs LEFT JOIN publications USING(token) WHERE token = ?", (token,)).fetchone()
    edition_id(row["edition"])
    receipt = None
    if row["status"] == "complete":
        if folder != coordination.location(row["repository"]):
            raise ValueError("Origin changed since publication. Check the recorded repository.")
        receipt = coordination.proof(row, getattr(url, "manifest_digest", None))
    coordination.finish(
        folder, git_directory(), row["edition"], receipt,
        expected_fencing_token=_stored_fencing_token(runs, token),
    )


def begin(
    runs: sqlite3.Connection,
    edition: str,
    source: str = "manual",
    *,
    reap_stale: bool = False,
    max_idle_hours: float = 2.0,
    scheduled_slot: str | None = None,
) -> str:
    edition_id(edition)
    folder = _coordination_folder()
    with _idle_publish_lock(), runs:
        base_sha = git_value("rev-parse", "HEAD")
        scheduled = source.startswith("antigravity-")
        if scheduled:
            _check_scheduled_checkout(base_sha)
        runs.execute("BEGIN IMMEDIATE")
        if scheduled:
            _check_scheduled_floor(runs, edition, base_sha)
        if reap_stale:
            _reap_stale_unpushed_run(runs, edition, max_idle_hours=max_idle_hours)
        token = _begin(runs, edition, source, base_sha=base_sha)
        if folder:
            with coordination.locked(folder):
                lease_rec = coordination.reserve(folder, git_directory(), edition, allow_reclaim_stale=reap_stale)
            if isinstance(lease_rec, dict) and lease_rec.get("fencing_token"):
                _store_fencing_token(runs, token, lease_rec["fencing_token"])
        return token


def _publication_changes() -> set[str]:
    """Exact changed paths in both tracks, including deletions and untracked files."""
    changed = git_value("diff", "HEAD", "--name-only", "--no-renames", "-z", "--", "gold", "equity")
    staged = git_value("diff", "--cached", "--name-only", "--no-renames", "-z", "--", "gold", "equity")
    untracked = git_value("ls-files", "--others", "--exclude-standard", "-z", "--", "gold", "equity")
    return set("\0".join((changed, staged, untracked)).split("\0")) - {""}


def _begin(runs: sqlite3.Connection, edition: str, source: str, *, base_sha: str | None = None) -> str:
    if base_sha is None:
        base_sha = git_value("rev-parse", "HEAD")
        runs.execute("BEGIN IMMEDIATE")
    active = runs.execute("SELECT edition, phase, token, updated FROM runs WHERE status = 'running'").fetchone()
    if active is not None:
        receipt = _publication(runs, active["token"])
        push_started = receipt is not None or push_intent_path(git_directory(), active["token"]).exists()
        next_step = (
            "resume the recorded publication or check its deployment"
            if push_started
            else "check the named session before recovering the exact attempt"
        )
        raise ValueError(
            f"{active['edition']} is still running ({active['phase']}, attempt {active['token'][:12]}, "
            f"last update {active['updated']}); {next_step}."
        )
    if runs.execute("SELECT 1 FROM runs WHERE edition = ? AND status = 'complete'", (edition,)).fetchone():
        raise ValueError(f"Edition {edition} is already complete. Use a revision number for new content.")
    token = uuid4().hex
    now = utc_now()
    runs.execute(
        "INSERT INTO runs(token, edition, phase, status, started, updated) VALUES (?, ?, ?, 'running', ?, ?)",
        (token, edition, PHASES[0], now, now),
    )
    runs.execute("INSERT INTO attempts VALUES (?, ?, ?)", (token, source, base_sha))
    runs.execute("INSERT INTO publication_inputs(token, preexisting) VALUES (?, ?)",
                 (token, json.dumps(sorted(_publication_changes()))))
    _record_phase_timestamp(runs, token, "begin")
    return token


def _check_edition_document(edition: str, file: str, sha: str | None = None) -> None:
    if sha:
        try:
            contents = git_value("show", f"{sha}:{file}")
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"{file} is missing in commit {sha} for edition {edition}.") from exc
    else:
        path = ROOT / file
        if not path.is_file():
            raise ValueError(f"{file} is missing for edition {edition}.")
        contents = path.read_text(encoding="utf-8")
    document = json.loads(contents)
    if not isinstance(document, dict) or document.get("edition_id") != edition:
        raise ValueError(f"{file} does not belong to edition {edition}.")


def _check_extended_equity_documents(
    edition: str, *, sha: str | None = None, base_sha: str | None = None
) -> None:
    """Verify multi_asset_channels, etf_universe & deep_dossiers edition_id sync whenever tracked/present."""
    for file in EXTENDED_EQUITY_STATE_FILES:
        if sha is not None:
            present = _git_object_exists(f"{sha}:{file}") or (
                base_sha is not None and _git_object_exists(f"{base_sha}:{file}")
            )
        else:
            present = (ROOT / file).exists() or _git_object_exists(f"HEAD:{file}")
        if present:
            _check_edition_document(edition, file, sha)


def _edition_key(value: object) -> tuple[str, int, int] | None:
    if not isinstance(value, str):
        return None
    try:
        edition_id(value)
    except argparse.ArgumentTypeError:
        return None
    match = EDITION_RE.fullmatch(value)
    assert match is not None
    return match[1], int(match[2]), int(match[3] or 1)


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_http_url(value: object) -> bool:
    if not isinstance(value, str) or re.search(r"\s", value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in {"http", "https"} and bool(url.hostname)
    except ValueError:
        return False


def _has_deferred_data_evidence(evidence: object, current: tuple[str, int, int]) -> bool:
    if not isinstance(evidence, dict):
        return False
    due = _edition_key(evidence.get("due_edition"))
    if due is None or due <= current or not _has_text(evidence.get("disposition")):
        return False
    return _is_http_url(evidence.get("source"))


def _has_disclosed_caveat_evidence(evidence: object, current: tuple[str, int, int]) -> bool:
    if not isinstance(evidence, dict) or not _has_text(evidence.get("disposition")):
        return False
    if "source" in evidence and evidence["source"] is not None:
        if not _is_http_url(evidence["source"]):
            return False
    if "due_edition" in evidence and evidence["due_edition"] is not None:
        due = _edition_key(evidence["due_edition"])
        if due is None or due <= current:
            return False
    return True


def _check_review_closure(review: dict, file: str, current: tuple[str, int, int]) -> None:
    closure = review.get("review_closure")
    if not isinstance(closure, dict) or closure.get("reviewer_completed") is not True:
        raise ValueError(f"{file} requires review_closure.reviewer_completed to be true.")
    findings = closure.get("findings")
    if not isinstance(findings, list):
        raise ValueError(f"{file} requires a review_closure.findings list.")
    for index, finding in enumerate(findings, start=1):
        label = f"{file} review finding {index}"
        if not isinstance(finding, dict) or not _has_text(finding.get("description")):
            raise ValueError(f"{label} requires a description.")
        status = finding.get("status")
        evidence = finding.get("evidence")
        if status == "resolved":
            if not _has_text(evidence):
                raise ValueError(f"{label} requires evidence of resolution.")
        elif status == "deferred_data":
            if not _has_deferred_data_evidence(evidence, current):
                raise ValueError(f"{label} requires a source URL, future due_edition and disposition for deferred data.")
        elif status == "disclosed_caveat":
            if not _has_disclosed_caveat_evidence(evidence, current):
                raise ValueError(
                    f"{label} requires a disposition (and valid HTTP(S) source URL / future due_edition if provided) "
                    "for disclosed_caveat."
                )
        else:
            raise ValueError(
                f"{label} must be resolved or documented as deferred_data/disclosed_caveat before publication."
            )


def check_edition_reviews(
    edition: str, *, root: Path = ROOT, sha: str | None = None, base_sha: str | None = None,
) -> None:
    current = _edition_key(edition)
    if current is None:
        raise ValueError(f"Invalid edition ID for blind review: {edition!r}.")
    if current <= LAST_EDITION_WITHOUT_REVIEW:
        return
    commit_files: dict[str, tuple[str, str]] = {}
    if sha:
        for entry in git_value("ls-tree", "-r", "-z", sha, "--", "gold", "equity").split("\0"):
            if entry:
                metadata, filename = entry.split("\t", 1)
                mode, _kind, object_id = metadata.split()
                commit_files[filename] = mode, object_id

    def read_candidate(path: str) -> bytes:
        if not sha:
            return review_evidence.read_working_file(root, path)
        if path not in commit_files:
            raise ValueError(f"Review candidate file {path} is missing from {sha}.")
        mode, object_id = commit_files[path]
        if mode not in {"100644", "100755"}:
            raise ValueError(f"Review candidate must use an ordinary file in {sha}: {path}.")
        return subprocess.check_output(
            ["git", "cat-file", "blob", object_id], cwd=ROOT, env=_clean_env(), timeout=15,
        )

    candidate = None
    historical_changes = []
    research_coverage = None
    gold_book = gold_run = None
    for track, file in (("gold", "gold/daily/rsi_metrics.json"), ("equity", "equity/state/rsi_metrics.json")):
        document = review_evidence.read_review_book(read_candidate(file))
        reviews = document.get("runs") if isinstance(document, dict) else None
        matches = [
            review for review in reviews if isinstance(review, dict) and review.get("run_id") == edition
        ] if isinstance(reviews, list) else []
        if len(matches) != 1:
            raise ValueError(f"{file} requires one completed independent review for {edition}.")
        if current > LAST_EDITION_WITHOUT_REVIEW_CLOSURE:
            _check_review_closure(matches[0], file, current)
        if current > review_evidence.LAST_LEGACY_EDITION:
            if candidate is None:
                if sha:
                    candidate = review_evidence.snapshot(edition, read_candidate, commit_files)
                else:
                    candidate = review_evidence.working_snapshot(root, edition)
                if base_sha is not None or not sha:
                    historical_changes = review_evidence.inspect_changed_historical_manuscripts(
                        ROOT if sha else root, candidate, baseline=base_sha or "HEAD", revision=sha,
                    )
            if track == "gold":
                gold_book, gold_run = document, matches[0]
                closure = gold_run["review_closure"]
            else:
                review_evidence.check_shared_review_history(document, gold_book)
                closure = review_evidence.resolve_equity_receipt(matches[0], gold_run)
            review_evidence.validate_receipt(
                closure, candidate, file, read=read_candidate, historical_changes=historical_changes,
            )
            if edition[:15] >= review_evidence.RESEARCH_REVIEW_CUTOVER:
                coverage = {row["lane"]: row for row in closure["research_coverage"]}
                if research_coverage is not None and coverage != research_coverage:
                    raise ValueError(f"{file} research_coverage differs from the other track for {edition}.")
                research_coverage = coverage
            if base_sha is not None and edition[:15] > review_evidence.LAST_LEGACY_BACKFILL_SLOT:
                path = review_evidence.BACKFILL_STATE_PATHS[track]
                review_evidence.validate_backfill_rechecks(
                    closure, edition, track,
                    git_value("show", f"{base_sha}:{path}").encode("utf-8"), read_candidate(path),
                )


def _check_publish_entry_window(edition: str) -> None:
    edition_window(edition)


def advance(runs: sqlite3.Connection, token: str, phase: str) -> str:
    # Perform read-only state and filesystem checks before acquiring the SQLite write lock.
    row = active_run(runs, token)
    if PHASES.index(phase) != PHASES.index(row["phase"]) + 1:
        raise ValueError(f"Cannot advance from {row['phase']} to {phase}.")
    attempt = runs.execute("SELECT base_sha, source FROM attempts WHERE token = ?", (token,)).fetchone()
    scheduled = attempt is not None and attempt["source"].startswith("antigravity-")
    if scheduled:
        if phase == "publish":
            _check_publish_entry_window(row["edition"])
        check_scheduled_runtime(git_value)
        _check_frozen_scheduled_runtime(attempt["base_sha"], "HEAD")
    admitted = None
    if phase in ("equity", "publish"):
        with state_read_lock(ROOT):
            _check_edition_document(row["edition"], "gold/data_snapshot.json")
            if phase == "equity" and attempt is not None:
                _check_gold_ledger_history(attempt["base_sha"], None)
            if phase == "publish":
                _check_edition_document(row["edition"], "equity/state/market_state.json")
                _check_extended_equity_documents(row["edition"])
                check_edition_reviews(row["edition"], root=ROOT, base_sha=attempt["base_sha"] if attempt is not None else None)
                baseline = runs.execute("SELECT preexisting FROM publication_inputs WHERE token = ?", (token,)).fetchone()
                if baseline is None:
                    raise ValueError("This attempt has no starting worktree inventory. Start a new attempt before publication.")
                admitted = sorted(_publication_changes() - set(json.loads(baseline["preexisting"])))

    runs.execute("BEGIN IMMEDIATE")
    current = active_run(runs, token)
    if PHASES.index(phase) != PHASES.index(current["phase"]) + 1:
        raise ValueError(f"Cannot advance from {current['phase']} to {phase}.")
    if scheduled and phase == "publish":
        _check_publish_entry_window(current["edition"])
    if admitted is not None:
        runs.execute("UPDATE publication_inputs SET admitted = ? WHERE token = ?", (json.dumps(admitted), token))
    # Adopt an in-flight legacy pre-v2 run in this same Git directory (when no fencing_token is persisted)
    # and verify fencing_token on v2 runs so a reclaimed/finished lease is never silently resurrected.
    folder = _coordination_folder()
    if folder:
        fencing = _stored_fencing_token(runs, token)
        lease_rec = coordination.heartbeat(
            folder,
            git_directory(),
            current["edition"],
            phase=phase,
            expected_fencing_token=fencing,
            allow_adopt_legacy=(fencing is None),
        )
        if fencing is None and isinstance(lease_rec, dict) and lease_rec.get("fencing_token"):
            _store_fencing_token(runs, token, lease_rec["fencing_token"])
    runs.execute("UPDATE runs SET phase = ?, updated = ? WHERE token = ?", (phase, utc_now(), token))
    _record_phase_timestamp(runs, token, phase)
    return phase


def _publishing_run(runs: sqlite3.Connection, token: str) -> sqlite3.Row:
    row = active_run(runs, token)
    if row["phase"] != "publish":
        raise ValueError("Only an edition in its publish phase can publish or complete.")
    return row


def publication_context(token: str) -> str:
    with closing(open_runs()) as runs, runs:
        return _publishing_run(runs, token)["edition"]


def publication_paths(token: str) -> list[str]:
    """Read the retained publication file selection on first use or retry."""
    with closing(open_runs()) as runs:
        _publishing_run(runs, token)
        row = runs.execute("SELECT admitted FROM publication_inputs WHERE token = ?", (token,)).fetchone()
        if row is None or row["admitted"] is None:
            raise ValueError("This attempt has no reviewed worktree inventory. Start a new attempt before creating a commit.")
        return json.loads(row["admitted"])


def assert_manual_publish_allowed() -> None:
    with closing(open_runs()) as runs, runs:
        row = runs.execute("SELECT edition FROM runs WHERE status = 'running'").fetchone()
        if row:
            raise ValueError(f"{row['edition']} owns publication. Use its edition token.")


def publication_commit(token: str) -> str | None:
    with closing(open_runs()) as runs, runs:
        _publishing_run(runs, token)
        receipt = _publication(runs, token)
        return receipt["sha"] if receipt else None


def _ledger_bytes(sha: str | None, path: str) -> bytes:
    if sha is None:
        disk_path = ROOT / path
        if not disk_path.is_file():
            raise ValueError(f"Cannot verify the Gold ledger {path} in working tree.")
        try:
            return disk_path.read_bytes()
        except OSError as exc:
            raise ValueError(f"Cannot read the Gold ledger {path} in working tree: {exc}") from exc

    result = subprocess.run(
        ["git", "cat-file", "blob", f"{sha}:{path}"],
        cwd=ROOT, env=_clean_env(), capture_output=True, timeout=15,
    )
    if result.returncode:
        raise ValueError(f"Cannot verify the Gold ledger {path} in revision {sha}.")
    return result.stdout


def _ledger_indexed_lines(sha: str | None, path: str) -> list[tuple[int, bytes]]:
    normalized = _ledger_bytes(sha, path).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return [
        (lineno, line)
        for lineno, line in enumerate(normalized.split(b"\n"), start=1)
        if line.strip()
    ]


def _ledger_lines(sha: str | None, path: str) -> list[bytes]:
    return [line for _, line in _ledger_indexed_lines(sha, path)]


def _preserves_order(prior: list[bytes], candidate_lines: list[bytes]) -> bool:
    # Searching the remaining iterator consumes each match and preserves the old order.
    remaining = iter(candidate_lines)
    return all(line in remaining for line in prior)


def _preserves_partitioned_order(
    prior: list[bytes], first: list[bytes], second: list[bytes],
) -> bool:
    """True iff prior can be cleanly partitioned in order across subsequences of first and second."""
    first_pos: dict[bytes, list[int]] = {}
    for idx, line in enumerate(first):
        first_pos.setdefault(line, []).append(idx)
    second_pos: dict[bytes, list[int]] = {}
    for idx, line in enumerate(second):
        second_pos.setdefault(line, []).append(idx)

    # Pareto frontier of reachable (next_first_idx, next_second_idx) cursors,
    # kept sorted by ascending first cursor and strictly descending second cursor.
    frontier: list[tuple[int, int]] = [(0, 0)]
    for line in prior:
        pos1 = first_pos.get(line)
        pos2 = second_pos.get(line)
        if not pos1 and not pos2:
            return False
        candidates: list[tuple[int, int]] = []
        for i1, i2 in frontier:
            if pos1:
                k1 = bisect_left(pos1, i1)
                if k1 < len(pos1):
                    candidates.append((pos1[k1] + 1, i2))
            if pos2:
                k2 = bisect_left(pos2, i2)
                if k2 < len(pos2):
                    candidates.append((i1, pos2[k2] + 1))
        if not candidates:
            return False
        candidates.sort()
        pruned: list[tuple[int, int]] = []
        best_i2 = len(second) + 1
        for i1, i2 in candidates:
            if i2 < best_i2:
                pruned.append((i1, i2))
                best_i2 = i2
        frontier = pruned
    return True


def _archived_ledger_paths(sha: str | None, path: str) -> list[str]:
    ledger = Path(path)
    archive_dir = f"{ledger.parent.as_posix()}/archive"
    prefix = f"{ledger.stem}_"
    if sha is None:
        archive_root = ROOT / archive_dir
        if not archive_root.is_dir():
            return []
        matches = [
            entry.relative_to(ROOT).as_posix()
            for entry in archive_root.rglob("*.md")
            if entry.is_file() and entry.name.startswith(prefix)
        ]
        return sorted(matches, key=lambda entry: (Path(entry).name, entry))
    result = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", sha, "--", archive_dir],
        cwd=ROOT, env=_clean_env(), capture_output=True, text=True, timeout=15,
    )
    if result.returncode:
        raise ValueError(f"Cannot list the Gold ledger archives in revision {sha}.")
    matches = [
        entry
        for entry in result.stdout.split("\0")
        if entry.endswith(".md") and Path(entry).name.startswith(prefix)
    ]
    return sorted(matches, key=lambda entry: (Path(entry).name, entry))


def _format_char_diff(base_text: str, cand_text: str, *, max_hunks: int = 3, context: int = 14) -> str:
    matcher = difflib.SequenceMatcher(None, base_text, cand_text, autojunk=False)
    hunks: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        left = base_text[max(0, i1 - context) : i1]
        right = base_text[i2 : min(len(base_text), i2 + context)]
        old_seg = base_text[i1:i2]
        new_seg = cand_text[j1:j2]
        if len(old_seg) > 48:
            old_seg = old_seg[:45] + "..."
        if len(new_seg) > 48:
            new_seg = new_seg[:45] + "..."
        parts = [left]
        if old_seg:
            parts.append(f"[-{old_seg}]")
        if new_seg:
            parts.append(f"[+{new_seg}]")
        parts.append(right)
        hunks.append("".join(parts))
        if len(hunks) >= max_hunks:
            break
    return " | ".join(hunks) if hunks else base_text[:80]


def _diagnose_ledger_mismatch(
    prior_indexed: list[tuple[int, bytes]],
    candidate_indexed: list[tuple[str, int, bytes]],
    *,
    max_items: int = 5,
) -> str:
    cand_positions: dict[bytes, list[int]] = {}
    cand_decoded: list[tuple[str, int, str]] = []
    for idx, (src_lbl, cand_ln, line_bytes) in enumerate(candidate_indexed):
        cand_positions.setdefault(line_bytes, []).append(idx)
        cand_decoded.append((src_lbl, cand_ln, line_bytes.decode("utf-8", errors="replace")))

    diagnostics: list[str] = []
    pos = 0
    for base_ln, line_bytes in prior_indexed:
        positions = cand_positions.get(line_bytes)
        if positions:
            k = bisect_left(positions, pos)
            if k < len(positions):
                pos = positions[k] + 1
                continue
            first_src, first_ln, first_str = cand_decoded[positions[0]]
            preview = first_str.strip()[:80]
            diagnostics.append(
                f"  - [REORDERED] base L{base_ln} -> found earlier at {first_src}L{first_ln}: {preview!r}"
            )
        else:
            base_str = line_bytes.decode("utf-8", errors="replace")
            best_ratio = 0.0
            best_match: tuple[str, int, str] | None = None
            sm = difflib.SequenceMatcher(None, base_str, "", autojunk=False)
            for src_lbl, cand_ln, cand_str in cand_decoded:
                sm.set_seq2(cand_str)
                if sm.real_quick_ratio() < max(0.55, best_ratio):
                    continue
                if sm.quick_ratio() < max(0.55, best_ratio):
                    continue
                ratio = sm.ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_match = (src_lbl, cand_ln, cand_str)
            if best_match is not None and best_ratio >= 0.55:
                src_lbl, cand_ln, cand_str = best_match
                snippet = _format_char_diff(base_str, cand_str)
                diagnostics.append(
                    f"  - [MODIFIED] base L{base_ln} -> closest {src_lbl}L{cand_ln} "
                    f"(similarity {best_ratio:.1%}): {snippet}"
                )
            else:
                preview = base_str.strip()[:90]
                diagnostics.append(f"  - [MISSING] base L{base_ln}: {preview!r}")
        if len(diagnostics) >= max_items:
            break
    if not diagnostics:
        return ""
    return "\n" + "\n".join(diagnostics)


def _check_gold_ledger_history(base: str, candidate: str | None) -> None:
    for path in GOLD_HISTORY_LEDGERS:
        for archive_path in _archived_ledger_paths(base, path):
            if _ledger_bytes(base, archive_path) != _ledger_bytes(candidate, archive_path):
                raise ValueError(f"{archive_path} must preserve its previously archived Gold ledger bytes.")

        prior_indexed = _ledger_indexed_lines(base, path)
        active_indexed = _ledger_indexed_lines(candidate, path)
        prior = [line for _, line in prior_indexed]
        active = [line for _, line in active_indexed]
        if _preserves_order(prior, active):
            continue
        archived_paths = _archived_ledger_paths(candidate, path)
        archived_indexed: list[tuple[str, int, bytes]] = []
        if archived_paths:
            archived_by_path = [(ap, _ledger_indexed_lines(candidate, ap)) for ap in archived_paths]
            archived_chrono = [line for _, rows in archived_by_path for _, line in rows]
            archived_rev = [line for _, rows in reversed(archived_by_path) for _, line in rows]
            if (
                _preserves_order(prior, archived_chrono + active)
                or _preserves_order(prior, active + archived_rev)
                or _preserves_partitioned_order(prior, active, archived_chrono)
                or _preserves_partitioned_order(prior, active, archived_rev)
            ):
                continue
            for ap, rows in archived_by_path:
                prefix = f"{Path(ap).name}:"
                archived_indexed.extend((prefix, ln, line) for ln, line in rows)
        candidate_pool: list[tuple[str, int, bytes]] = [("", ln, line) for ln, line in active_indexed]
        candidate_pool.extend(archived_indexed)
        diag = _diagnose_ledger_mismatch(prior_indexed, candidate_pool, max_items=5)
        raise ValueError(f"{path} must preserve every prior nonblank line in its original order.{diag}")


def check_gold_ledger_history_for_token(token: str, candidate_ref: str | None = None) -> None:
    """Verify Gold ledger history against the active run's base_sha for a commit/tree ref or working tree."""
    with closing(open_runs()) as runs:
        active_run(runs, token)
        attempt = runs.execute("SELECT base_sha FROM attempts WHERE token = ?", (token,)).fetchone()
        if attempt is None:
            raise ValueError("This run has no recorded base commit for Gold ledger history verification.")
        base_sha = attempt["base_sha"]
    _check_gold_ledger_history(base_sha, candidate_ref)


class PublicationSelectionMismatch(ValueError):
    """An outgoing commit touches files outside the retained edition selection."""


def _check_publication_candidate(runs: sqlite3.Connection, token: str, sha: str, repository: str,
                                 confirmed_upstream: str | None = None) -> None:
    if not SHA_RE.fullmatch(sha) or not REPOSITORY_RE.fullmatch(repository):
        raise ValueError("Invalid publication commit or GitHub repository.")
    row = _publishing_run(runs, token)
    attempt = runs.execute("SELECT base_sha, source FROM attempts WHERE token = ?", (token,)).fetchone()
    if attempt is None or attempt["base_sha"] == sha:
        raise ValueError("This commit existed before the run. Start a new attempt for an unrecorded legacy run.")
    if attempt["source"].startswith("antigravity-"):
        _check_frozen_scheduled_runtime(attempt["base_sha"], sha)
    receipt = _publication(runs, token)
    selection = runs.execute("SELECT preexisting, admitted FROM publication_inputs WHERE token = ?", (token,)).fetchone()
    if selection is None or selection["admitted"] is None:
        intent = push_intent_path(git_directory(), token)
        saved_intent = json.loads(intent.read_bytes()) if intent.is_file() else {}
        if (not (receipt and (receipt["sha"], receipt["repository"]) == (sha, repository))
                and saved_intent != {"edition": row["edition"], "sha": sha, "repository": repository}):
            raise ValueError("A legacy attempt without a frozen selection may recover only its saved publication.")
    else:
        saved = runs.execute("SELECT upstream FROM publication_upstreams WHERE token=? AND sha=? AND repository=?",
                             (token, sha, repository)).fetchone()
        upstream = confirmed_upstream or (saved["upstream"] if saved else None)
        exclude_upstream = []
        if upstream is not None:
            if not SHA_RE.fullmatch(upstream) or upstream == sha or not _git_is_ancestor(upstream, sha):
                raise ValueError("The confirmed upstream is not a strict ancestor of this publication.")
            exclude_upstream = [f"^{upstream}"]
        # Exclude commits already published upstream. Check every remaining commit, even if later reverted.
        changes = git_value("log", "--full-history", "--format=", "--name-only", "--no-renames", "--diff-merges=first-parent",
                            "-z", f"{attempt['base_sha']}..{sha}", *exclude_upstream, "--", "gold", "equity")
        extra = set(filter(None, changes.split("\0"))) - set(json.loads(selection["admitted"]))
        if extra:
            original = sorted(extra.intersection(json.loads(selection["preexisting"])))
            if original:
                raise PublicationSelectionMismatch(f"Publication includes a path modified before this edition began: {original[0]}")
            raise PublicationSelectionMismatch(f"Outgoing commits include a path outside the frozen selection: {min(extra)}")
    _check_edition_document(row["edition"], "gold/data_snapshot.json", sha)
    _check_edition_document(row["edition"], "equity/state/market_state.json", sha)
    _check_extended_equity_documents(row["edition"], sha=sha, base_sha=attempt["base_sha"])
    check_edition_reviews(row["edition"], sha=sha, base_sha=attempt["base_sha"])
    _check_gold_ledger_history(attempt["base_sha"], sha)
    if receipt is not None and (receipt["sha"], receipt["repository"]) != (sha, repository):
        raise ValueError("A published edition cannot switch commit or repository during recovery.")


def check_publication_candidate(token: str, *, sha: str, repository: str, confirmed_upstream: str | None = None) -> None:
    with closing(open_runs()) as runs, runs:
        _check_publication_candidate(runs, token, sha, repository, confirmed_upstream)
        if confirmed_upstream is not None:
            runs.execute("INSERT OR REPLACE INTO publication_upstreams VALUES (?, ?, ?, ?)",
                         (token, sha, repository, confirmed_upstream))


def _record_push(runs: sqlite3.Connection, token: str, *, sha: str, repository: str) -> None:
    with runs:
        runs.execute("BEGIN IMMEDIATE")
        _check_publication_candidate(runs, token, sha, repository)
        row = _publishing_run(runs, token)
        receipt = runs.execute(
            "INSERT OR IGNORE INTO publications (token, sha, repository) VALUES (?, ?, ?)",
            (token, sha, repository),
        )
        if receipt.rowcount:
            _record_phase_timestamp(runs, token, "pushed")
        runs.execute("UPDATE runs SET updated = ? WHERE token = ?", (utc_now(), token))
        folder = _coordination_folder()
        if folder:
            fencing = _stored_fencing_token(runs, token)
            lease_rec = coordination.heartbeat(
                folder,
                git_directory(),
                row["edition"],
                phase="publish",
                push_started=True,
                expected_fencing_token=fencing,
                allow_adopt_legacy=(fencing is None),
            )
            if fencing is None and isinstance(lease_rec, dict) and lease_rec.get("fencing_token"):
                _store_fencing_token(runs, token, lease_rec["fencing_token"])


def mark_push_started(token: str, *, git_dir: Path | None = None) -> None:
    """Protect the push window against stale lease reclaim BEFORE git push begins."""
    common = git_directory() if git_dir is None else git_dir
    with closing(open_runs(git_dir=common)) as runs, runs:
        runs.execute("BEGIN IMMEDIATE")
        row = _publishing_run(runs, token)
        runs.execute("UPDATE runs SET updated = ? WHERE token = ?", (utc_now(), token))
        folder = _coordination_folder()
        if folder:
            fencing = _stored_fencing_token(runs, token)
            lease_rec = coordination.heartbeat(
                folder,
                common,
                row["edition"],
                phase="publish",
                push_started=True,
                expected_fencing_token=fencing,
                allow_adopt_legacy=(fencing is None),
            )
            if fencing is None and isinstance(lease_rec, dict) and lease_rec.get("fencing_token"):
                _store_fencing_token(runs, token, lease_rec["fencing_token"])


def record_push(token: str, *, sha: str, repository: str) -> None:
    with closing(open_runs()) as runs:
        _record_push(runs, token, sha=sha, repository=repository)


def _gh_timeout(cmd: list[str], deadline: float | None) -> float:
    timeout = 30.0 if deadline is None else min(30.0, deadline - time.monotonic())
    if timeout <= 0:
        raise subprocess.TimeoutExpired(cmd, 0)
    return timeout


def _gh_text(*args: str, deadline: float | None = None) -> str:
    gh = shutil.which("gh") or next(
        (str(p) for p in (Path("/opt/homebrew/bin/gh"), Path("/usr/local/bin/gh")) if p.is_file()), None,
    )
    if gh is None:
        raise ValueError("GitHub CLI is required to verify Pages deployment.")
    cmd = [gh, *args]
    env = _clean_env()
    has_proxy = any(env.get(k) for k in _PROXY_ENV_VARS)
    first_err = ""
    rc = 1
    try:
        proc = subprocess.run(
            cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=_gh_timeout(cmd, deadline),
        )
        if proc.returncode == 0:
            return proc.stdout
        first_err = (proc.stderr or proc.stdout or "").strip()
        rc = proc.returncode
    except subprocess.TimeoutExpired as exc:
        if not has_proxy:
            raise
        first_err = f"timeout after {exc.timeout}s"
        rc = 124
    if has_proxy:
        # Retry once directly without proxy env vars if local proxy is stopped/refusing/failing TLS.
        retry = subprocess.run(
            cmd, cwd=ROOT, env=_strip_proxy_env(env), capture_output=True, text=True,
            timeout=_gh_timeout(cmd, deadline),
        )
        if retry.returncode == 0:
            return retry.stdout
        retry_err = (retry.stderr or retry.stdout or "").strip()
        detail = retry_err or first_err
        raise ValueError(
            f"gh {' '.join(args)} failed (exit {retry.returncode}; direct retry after proxy failure): {detail}"
        )
    raise ValueError(f"gh {' '.join(args)} failed (exit {rc}): {first_err}")


def _gh_json(*args: str, deadline: float | None = None):
    return json.loads(_gh_text(*args, deadline=deadline))


class PagesProof(NamedTuple):
    edition: str
    source_hashes: dict[str, str]
    minimum_schema: int
    has_actions_receipt: bool


def _remote_main_head_sha(repository: str, *, deadline: float | None = None) -> str | None:
    """Best-effort lookup of remote origin/main HEAD SHA via GitHub API."""
    try:
        ref = _gh_json("api", f"repos/{repository}/git/ref/heads/main", deadline=deadline)
        head = ref.get("object", {}).get("sha") if isinstance(ref, dict) else None
        if isinstance(head, str) and SHA_RE.fullmatch(head):
            return head
    except (subprocess.SubprocessError, ValueError, OSError, KeyError, TypeError, StopIteration):
        return None
    return None


def _gh_is_ancestor(repository: str, ancestor: str, descendant: str) -> bool:
    """Check ancestry via GitHub Compare API when local refs do not yet contain descendant."""
    try:
        cmp_data = _gh_json("api", f"repos/{repository}/compare/{ancestor}...{descendant}")
        return isinstance(cmp_data, dict) and cmp_data.get("status") in {"ahead", "identical"}
    except (subprocess.SubprocessError, ValueError, OSError, KeyError, TypeError, StopIteration):
        return False


def _expected_pages_schema_versions(
    writer: str,
    *,
    workflow: str = "",
    has_snapshots: bool | None = None,
) -> tuple[int, tuple[int, ...]]:
    """Parse expected Pages schema version(s) from committed `scripts/pages_release.py` text.

    Read the serializer as data without executing code from the commit:
    - Dual-persona releases export `CURRENT_READER_SCHEMA_VERSION` / `CURRENT_LAB_SCHEMA_VERSION`
      (supporting both v9 `reader` and v8 `lab`).
    - Historical releases (v1..v8) fall back to the literal `"schema_version": N` regex
      (including the v6/v7 conditional snapshot form).
    """
    reader_match = re.search(r"^\s*CURRENT_READER_SCHEMA_VERSION(?:\s*:\s*int)?\s*=\s*(\d+)\s*$", writer, re.M)
    lab_match = re.search(r"^\s*CURRENT_LAB_SCHEMA_VERSION(?:\s*:\s*int)?\s*=\s*(\d+)\s*$", writer, re.M)
    if reader_match or lab_match:
        versions = tuple(sorted({int(m[1]) for m in (lab_match, reader_match) if m}))
        pages_line = next((line for line in workflow.splitlines() if "scripts/pages_release.py" in line), "")
        site_build_line = next(
            (line for line in workflow.splitlines() if "scripts/build_site.py" in line and "--out _site" in line),
            "",
        )
        hint = f"{pages_line}\n{site_build_line}".strip() or workflow
        if reader_match and re.search(r"--profile(?:=|\s+)reader\b", hint):
            minimum = int(reader_match[1])
        elif lab_match and re.search(r"--profile(?:=|\s+)lab\b", hint):
            minimum = int(lab_match[1])
        else:
            minimum = min(versions)
        return minimum, versions

    schema = re.search(r'"schema_version": (\d+)(?: if snapshots or details else (\d+))?,?\s*$', writer, re.M)
    if not schema:
        raise ValueError("Cannot determine the Pages schema from the target commit.")
    primary = int(schema[1])
    if schema[2]:
        secondary = int(schema[2])
        minimum = secondary if has_snapshots is False else primary
        return minimum, tuple(sorted({primary, secondary}))
    return primary, (primary,)


def _pages_release_proof(sha: str) -> PagesProof | None:
    """Use the deployed revision itself to distinguish legacy and stamped releases."""
    workflow = git_value("show", f"{sha}:.github/workflows/deploy-pages.yml")
    if "scripts/pages_release.py" not in workflow:
        if _git_object_exists(f"{sha}:scripts/pages_release.py"):
            raise ValueError("The deployed commit has Pages release support but its workflow does not stamp the release.")
        return None

    def source(relative: str) -> bytes:
        return subprocess.check_output(
            ["git", "cat-file", "blob", f"{sha}:{relative}"], cwd=ROOT, env=_clean_env(), timeout=15,
        )

    edition = pages_release.edition_from_snapshots([source(path) for path in pages_release.EDITION_PATHS])
    hashes = {site_path: pages_release.hash_bytes(source(repo_path))
              for site_path, repo_path in pages_release.COPIED_ASSETS.items()}
    writer = source("scripts/pages_release.py").decode("utf-8")
    has_snapshots: bool | None = None
    if "if snapshots or details else" in writer:
        files = git_value("ls-tree", "-r", "--name-only", sha, "--", "research/snapshots")
        has_snapshots = any(path.endswith("/snapshot.json") for path in files.splitlines())
    minimum, _supported = _expected_pages_schema_versions(writer, workflow=workflow, has_snapshots=has_snapshots)
    return PagesProof(edition, hashes, minimum, pages_release.ACTIONS_MANIFEST_RECEIPT in writer)


def _actions_manifest_digest(repository: str, sha: str, details: dict, *, deadline: float | None = None) -> str:
    job_name = "Build & Strict Lint Static Portal"
    step_name = "Stamp verifiable Pages release"
    jobs = [job for job in details["jobs"] if job["name"] == job_name and job.get("conclusion") == "success"]
    if len(jobs) != 1 or type(jobs[0].get("databaseId")) is not int:
        raise ValueError("The successful Pages build job is missing or ambiguous.")
    log = _gh_text("run", "view", "--job", str(jobs[0]["databaseId"]), "--repo", repository, "--log",
                   deadline=deadline)
    pattern = (re.escape(job_name + "\t" + step_name + "\t") + r"[^\s]+Z "
               + re.escape(pages_release.ACTIONS_MANIFEST_RECEIPT + " " + sha + " ") + r"([a-f0-9]{64})")
    digests = [match[1] for line in log.splitlines() if (match := re.fullmatch(pattern, line))]
    if len(digests) != 1:
        raise ValueError("The successful Pages stamp step must report one hash for this commit.")
    return digests[0]


def _pages_run_summaries(payload, sha: str) -> tuple[list[dict], ValueError | None]:
    if not isinstance(payload, list):
        raise ValueError("GitHub Actions returned a malformed workflow run list.")
    matching = []
    malformed = None
    for run in payload:
        if not isinstance(run, dict) or any(
            not isinstance(run.get(key), str) or not run[key].strip()
            for key in ("headSha", "headBranch", "status", "url")
        ) or type(run.get("databaseId")) is not int or run["databaseId"] <= 0:
            malformed = ValueError("GitHub Actions returned a malformed workflow run summary.")
            continue
        if run["headSha"] == sha and run["headBranch"] == "main":
            matching.append(run)
    return matching, malformed


def _pages_deploy_job(details, sha: str) -> str | None:
    if (
        not isinstance(details, dict) or details.get("headSha") != sha or details.get("headBranch") != "main"
        or not isinstance(details.get("url"), str) or not details["url"].strip()
        or not isinstance(details.get("jobs"), list)
    ):
        raise ValueError("GitHub Actions returned malformed or mismatched workflow job details.")
    jobs = details["jobs"]
    if any(not isinstance(job, dict) or not isinstance(job.get("name"), str) for job in jobs):
        raise ValueError("GitHub Actions returned a malformed workflow job.")
    deploy_jobs = [job for job in jobs if job["name"] == DEPLOY_JOB]
    if len(deploy_jobs) > 1:
        raise ValueError("GitHub Actions returned more than one Pages deploy job for this run.")
    if not deploy_jobs:
        return None
    job = deploy_jobs[0]
    if not isinstance(job.get("conclusion"), str) or job.get("status", "completed") != "completed":
        raise ValueError("GitHub Actions has not reported a completed Pages deploy job.")
    return details["url"] if job["conclusion"] == "success" else None


def _verify_public_pages(
    sha: str, repository: str, proof: PagesProof, *, retry: bool, manifest_sha256: str | None = None,
) -> None:
    deadline = time.monotonic() + PAGES_PUBLIC_VERIFY_SECONDS
    remaining = deadline - time.monotonic()
    while True:
        try:
            pages_release.verify_release(sha, proof.edition, repository, proof.source_hashes, timeout=remaining,
                                         minimum_schema=proof.minimum_schema, manifest_sha256=manifest_sha256)
        except (OSError, ValueError) as exc:
            remaining = deadline - time.monotonic()
            if retry and remaining > 5:
                time.sleep(5)
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    continue
            raise DeploymentPending(
                f"Pages verification is pending for {sha}: {exc}; rerun complete for this attempt."
            ) from exc
        else:
            return


class _VerifiedURL(str):
    """Keep the already-verified Actions digest alongside the ordinary URL."""
    manifest_digest = None


def verify_pages(sha: str, repository: str, wait: int = 180) -> str:
    """Wait for Actions, then verify stamped public bytes on a separate deadline."""
    if not SHA_RE.fullmatch(sha) or not REPOSITORY_RE.fullmatch(repository):
        raise ValueError("Invalid commit or repository for Pages verification.")
    deadline = time.monotonic() + (wait if wait > 0 else PAGES_ACTIONS_PROBE_SECONDS)
    while True:
        try:
            candidates = _gh_json(
                "run", "list", "--repo", repository, "--workflow", "deploy-pages.yml", "--branch", "main",
                "--commit", sha, "--json", "databaseId,headSha,headBranch,status,conclusion,url", "--limit", "10",
                deadline=deadline,
            )
            runs, transient_err = _pages_run_summaries(candidates, sha)
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            if wait <= 0 or time.monotonic() >= deadline:
                raise DeploymentPending(
                    f"Pages status check failed transiently for {sha}: {exc}; rerun complete for this attempt."
                ) from exc
            time.sleep(min(5, max(0, deadline - time.monotonic())))
            continue

        completed = [run for run in runs if run.get("status") == "completed"]
        has_pending = any(run.get("status") != "completed" for run in runs)

        failed_url: str | None = None
        for run in completed:
            try:
                details = _gh_json(
                    "run", "view", str(run["databaseId"]), "--repo", repository,
                    "--json", "headSha,headBranch,jobs,url",
                    deadline=deadline,
                )
                success_url = _pages_deploy_job(details, sha)
            except (subprocess.SubprocessError, ValueError, OSError) as exc:
                transient_err = exc
                continue
            if success_url is not None:
                proof = _pages_release_proof(sha)
                if proof is None:
                    print("[NOTICE] Legacy Pages release verified by its Actions deploy job.", file=sys.stderr)
                else:
                    try:
                        digest = _actions_manifest_digest(repository, sha, details, deadline=deadline) if proof.has_actions_receipt else None
                    except (OSError, ValueError, subprocess.SubprocessError) as exc:
                        transient_err = exc
                        continue
                    _verify_public_pages(sha, repository, proof, retry=wait > 0, manifest_sha256=digest)
                result = _VerifiedURL(success_url)
                result.manifest_digest = digest if proof is not None else None
                return result
            if failed_url is None:
                failed_url = run["url"]

        if completed and not has_pending and transient_err is None and failed_url is not None:
            current_main = _remote_main_head_sha(repository, deadline=deadline)
            if current_main is not None and current_main != sha:
                raise ValueError(
                    f"Pages deploy job did not succeed for {sha} ({failed_url}), and remote origin/main has "
                    f"already moved ahead to {current_main}. Run edition_run.py complete-superseded "
                    "(if deployed via a follow-up commit) or close-superseded (if abandoned)."
                )
            raise ValueError(
                f"Pages deploy job did not succeed for {sha}: {failed_url}. Rerun the workflow, then complete."
            )
        if wait <= 0 or time.monotonic() >= deadline:
            if transient_err is not None:
                raise DeploymentPending(
                    f"Pages verification is pending for {sha}: {transient_err}; rerun complete for this attempt."
                ) from transient_err
            raise DeploymentPending(f"Pages is still pending for {sha}; rerun complete for this attempt.")
        time.sleep(min(5, max(0, deadline - time.monotonic())))


def _completion_state(runs: sqlite3.Connection, token: str) -> sqlite3.Row:
    """Read the run and its proof together so a concurrent completion cannot split the result."""
    row = runs.execute("""
        SELECT phase, status, outcome, sha, repository, deployed_sha
        FROM runs LEFT JOIN publications USING(token) WHERE token = ?
    """, (token,)).fetchone()
    if row is None or row["status"] not in ("running", "complete"):
        raise ValueError("This run token does not hold the current edition lock.")
    if row["phase"] != "publish":
        raise ValueError("The current edition is not in its publish phase.")
    if not row["sha"] or not row["repository"]:
        raise ValueError("No verified push receipt for this edition. Finish the same publication first.")
    return row


def _completed_publication_url(row: sqlite3.Row) -> str | None:
    if row["status"] != "complete":
        return None
    sha = row["sha"]
    prefix = f"{sha} "
    if row["deployed_sha"] != sha or not row["outcome"].startswith(prefix):
        raise ValueError("This publication was completed with a different revision. Check the run status.")
    url = row["outcome"][len(prefix):].strip()
    if not url:
        raise ValueError("The completed publication is missing its verification URL.")
    return url


def complete(runs: sqlite3.Connection, token: str, wait: int = 180) -> str:
    receipt = _completion_state(runs, token)
    if recorded_url := _completed_publication_url(receipt):
        return recorded_url
    sha, repository = receipt["sha"], receipt["repository"]
    try:
        url = verify_pages(sha, repository, wait)
    except DeploymentPending:
        current = _completion_state(runs, token)
        if ((current["sha"], current["repository"]) == (sha, repository)
                and (recorded_url := _completed_publication_url(current))):
            return recorded_url
        raise
    runs.execute("BEGIN IMMEDIATE")
    current = _completion_state(runs, token)
    if (current["sha"], current["repository"]) != (sha, repository):
        raise ValueError("The recorded publication changed during verification. Check the run status.")
    if recorded_url := _completed_publication_url(current):
        return recorded_url
    runs.execute("UPDATE publications SET deployed_sha = ? WHERE token = ?", (sha, token))
    runs.execute(
        "UPDATE runs SET status = 'complete', updated = ?, outcome = ? WHERE token = ?",
        (utc_now(), f"{sha} {url}", token),
    )
    _record_phase_timestamp(runs, token, "complete")
    _sync_terminal(runs, token, url)
    return url


def _restore_unrecorded_push(runs: sqlite3.Connection, token: str, intent: Path) -> bool:
    with _idle_publish_lock():
        if _publication(runs, token) is not None:
            return True
        if not intent.is_file():
            return False
        active = _publishing_run(runs, token)
        record = json.loads(intent.read_text(encoding="utf-8"))
        sha = record.get("sha") if isinstance(record, dict) else None
        repository = record.get("repository") if isinstance(record, dict) else None
        if (not isinstance(sha, str) or not SHA_RE.fullmatch(sha)
                or not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository)
                or record.get("edition") != active["edition"]):
            raise ValueError(f"The saved push intent is invalid for {active['edition']} (attempt {token[:12]}).")
        push_urls = git_value("remote", "get-url", "--push", "--all", "origin").splitlines()
        origin = github_repository(git_value("remote", "get-url", "origin"))
        if (len(push_urls) != 1 or github_repository(push_urls[0]).lower() != repository.lower()
                or origin.lower() != repository.lower()):
            raise ValueError(f"The saved push repository differs from origin for {active['edition']} (attempt {token[:12]}).")
        head = _remote_main_head_sha(repository, deadline=time.monotonic() + PAGES_ACTIONS_PROBE_SECONDS)
        if head != sha:
            raise DeploymentPending(
                f"Cannot confirm the saved push on origin/main for {active['edition']} (attempt {token[:12]}). "
                "The publication lock remains active. Resume the same attempt or verify whether a later commit superseded it."
            )
        _record_push(runs, token, sha=sha, repository=repository)
        try:
            intent.unlink(missing_ok=True)
        except OSError as exc:
            print(f"[NOTICE] The push receipt was saved but the old intent could not be removed: {exc.strerror}.", file=sys.stderr)
        print(f"[NOTICE] Recovered the confirmed push receipt for {active['edition']} at {sha[:12]}.", file=sys.stderr)
        return True


def reconcile_previous_deployment(runs: sqlite3.Connection, wait: int = 0) -> str | None:
    row = runs.execute("""
        SELECT runs.token, publications.sha FROM runs LEFT JOIN publications USING(token)
         WHERE runs.status = 'running' AND runs.phase = 'publish'
    """).fetchone()
    if row is None:
        return None
    if row["sha"] is None:
        intent = push_intent_path(git_directory(), row["token"])
        if not _restore_unrecorded_push(runs, row["token"], intent):
            return None
    return complete(runs, row["token"], wait=wait)


def heartbeat(runs: sqlite3.Connection, token: str) -> str:
    with runs:
        runs.execute("BEGIN IMMEDIATE")
        row = active_run(runs, token)
        runs.execute("UPDATE runs SET updated = ? WHERE token = ?", (utc_now(), token))
        folder = _coordination_folder()
        if folder:
            fencing = _stored_fencing_token(runs, token)
            lease_rec = coordination.heartbeat(
                folder,
                git_directory(),
                row["edition"],
                phase=row["phase"],
                expected_fencing_token=fencing,
                allow_adopt_legacy=(fencing is None),
            )
            if fencing is None and isinstance(lease_rec, dict) and lease_rec.get("fencing_token"):
                _store_fencing_token(runs, token, lease_rec["fencing_token"])
        return row["phase"]


def _identify_attempt(runs: sqlite3.Connection, edition: str, attempt: str) -> sqlite3.Row:
    row = runs.execute("SELECT * FROM runs WHERE edition = ? AND status = 'running'", (edition,)).fetchone()
    if row is None or len(attempt) != 12 or row["token"][:12] != attempt:
        raise ValueError("That attempt is no longer active. Read status and recheck the running session.")
    return row


def fail(runs: sqlite3.Connection, identity: str, reason: str, *, attempt: str | None = None) -> str:
    with _idle_publish_lock(), runs:
        runs.execute("BEGIN IMMEDIATE")
        row = _identify_attempt(runs, identity, attempt) if attempt is not None else active_run(runs, identity)
        token = row["token"]
        if _publication(runs, token) or push_intent_path(git_directory(), token).exists():
            raise ValueError("A push has been attempted or recorded. Resume this publication to verify it first.")
        runs.execute(
            "UPDATE runs SET status = 'failed', updated = ?, outcome = ? WHERE token = ?",
            (utc_now(), reason[:500], token),
        )
        _record_phase_timestamp(runs, token, "fail")
        _sync_terminal(runs, token)
        return row["edition"]


def resume(runs: sqlite3.Connection, edition: str, attempt: str) -> str:
    """Recover a publisher's token after the previous session has ended."""
    row = _identify_attempt(runs, edition, attempt)
    if row["phase"] != "publish":
        raise ValueError("Only publication can be resumed after a session ends. Recover other phases explicitly.")
    return row["token"]


def close_superseded(runs: sqlite3.Connection, edition: str, attempt: str, reason: str) -> str:
    """Let a maintainer close an interrupted publication superseded on main."""
    with _idle_publish_lock(), runs:
        row = _identify_attempt(runs, edition, attempt)
        receipt = _publication(runs, row["token"])
        if receipt is None:
            intent = push_intent_path(git_directory(), row["token"])
            if not intent.is_file():
                raise ValueError("The attempt has no push intent. Use recover after its session ends.")
            receipt = json.loads(intent.read_text(encoding="utf-8"))
            if receipt.get("edition") != edition:
                raise ValueError("The saved push intent does not identify this edition.")
        if not SHA_RE.fullmatch(receipt["sha"]) or not REPOSITORY_RE.fullmatch(receipt["repository"]):
            raise ValueError("The saved push intent contains an invalid commit or repository.")
        main_ref = _gh_json("api", f"repos/{receipt['repository']}/git/ref/heads/main")
        current = main_ref["object"]["sha"]
        if not SHA_RE.fullmatch(current) or current == receipt["sha"]:
            raise ValueError("The commit is on main. Resume this publication.")
        runs.execute("BEGIN IMMEDIATE")
        _identify_attempt(runs, edition, attempt)
        runs.execute(
            "UPDATE runs SET status = 'failed', updated = ?, outcome = ? WHERE token = ?",
            (utc_now(), f"Attempted {receipt['sha']}; main is {current}: {reason[:320]}", row["token"]),
        )
        _record_phase_timestamp(runs, row["token"], "fail")
        _sync_terminal(runs, row["token"])
        return edition


def complete_superseded(
    runs: sqlite3.Connection,
    edition: str,
    attempt: str,
    deployed_sha: str,
    reason: str,
    *,
    allow_content_hotfix: bool = False,
) -> str:
    """Maintainer-only: complete a publish-phase attempt deployed via a follow-up commit on main."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("A non-empty reason is required for complete-superseded.")
    with _idle_publish_lock(), runs:
        # 1. Identify active running attempt in publish phase with an existing publication receipt.
        row = _identify_attempt(runs, edition, attempt)
        if row["phase"] != "publish":
            raise ValueError("Only an edition in its publish phase can be completed via complete-superseded.")
        token = row["token"]
        receipt = _publication(runs, token)
        if receipt is None or not receipt["sha"] or not receipt["repository"]:
            raise ValueError("No recorded publication receipt for this attempt; cannot complete-superseded.")
        orig_sha = receipt["sha"]
        repository = receipt["repository"]
        if not SHA_RE.fullmatch(orig_sha) or not REPOSITORY_RE.fullmatch(repository):
            raise ValueError("Recorded publication receipt contains an invalid commit or repository.")
        attempt_row = runs.execute("SELECT base_sha FROM attempts WHERE token = ?", (token,)).fetchone()
        if attempt_row is None:
            raise ValueError("Recorded attempt metadata missing base_sha; cannot verify publication history.")
        base_sha = attempt_row["base_sha"]

        # 2. Validate deployed_sha is a 40-hex commit distinct from orig_sha and descending from orig_sha.
        if not isinstance(deployed_sha, str) or not SHA_RE.fullmatch(deployed_sha):
            raise ValueError(f"Invalid deployed_sha (must be 40-hex git commit): {deployed_sha!r}.")
        if deployed_sha == orig_sha:
            raise ValueError("deployed_sha equals the original pushed commit; use normal complete instead.")
        if not _git_object_exists(f"{deployed_sha}^{{commit}}"):
            raise ValueError(f"Commit {deployed_sha} does not exist in local git repository.")
        if not _git_is_ancestor(orig_sha, deployed_sha):
            raise ValueError(f"Original pushed commit {orig_sha} is not an ancestor of {deployed_sha}.")

        # 3. Verify deployed_sha is reachable from remote origin/main (is HEAD or ancestor of it).
        remote_main = _remote_main_head_sha(repository)
        if remote_main is None:
            raise ValueError(f"Cannot resolve remote origin/main HEAD for {repository}.")
        if deployed_sha != remote_main:
            if not _git_is_ancestor(deployed_sha, remote_main) and not _gh_is_ancestor(
                repository, deployed_sha, remote_main
            ):
                raise ValueError(
                    f"Commit {deployed_sha} is not reachable from remote origin/main ({remote_main})."
                )

        # 4. Verify deployed_sha still passes core edition publication checks.
        if base_sha == deployed_sha:
            raise ValueError("deployed_sha existed before the run started.")
        _check_edition_document(edition, "gold/data_snapshot.json", deployed_sha)
        _check_edition_document(edition, "equity/state/market_state.json", deployed_sha)
        _check_extended_equity_documents(edition, sha=deployed_sha, base_sha=base_sha)
        check_edition_reviews(edition, sha=deployed_sha, base_sha=base_sha)
        _check_gold_ledger_history(base_sha, deployed_sha)

        # 5. Refuse content mutations under gold/ or equity/ unless --allow-content-hotfix is explicitly set.
        if not allow_content_hotfix:
            content_changes = list(filter(None, git_value(
                "diff", "--name-only", "--no-renames", "-z", orig_sha, deployed_sha, "--", "gold", "equity"
            ).split("\0")))
            if content_changes:
                raise ValueError(
                    f"Follow-up commits between {orig_sha[:12]} and {deployed_sha[:12]} modified content paths "
                    f"({', '.join(content_changes[:5])}); pass --allow-content-hotfix only for an intentional content hotfix."
                )

        # 6. Check the Actions result once, then verify the public files.
        url = verify_pages(deployed_sha, repository, wait=0)

        runs.execute("BEGIN IMMEDIATE")
        _identify_attempt(runs, edition, attempt)
        _publishing_run(runs, token)
        outcome = f"{deployed_sha} {url} (superseded {orig_sha[:12]}: {reason.strip()[:240]})"
        runs.execute("UPDATE publications SET deployed_sha = ? WHERE token = ?", (deployed_sha, token))
        runs.execute(
            "UPDATE runs SET status = 'complete', updated = ?, outcome = ? WHERE token = ?",
            (utc_now(), outcome, token),
        )
        _record_phase_timestamp(runs, token, "complete")
        _sync_terminal(runs, token, url)
        return url


def status(runs: sqlite3.Connection) -> list[dict]:
    rows = runs.execute("""
        SELECT runs.token, edition, phase, status, started, updated, outcome, substr(runs.token, 1, 12) AS attempt,
               coalesce(attempts.source, 'legacy') AS source, publications.sha AS pushed_commit,
               publications.deployed_sha AS deployed_commit,
               phase_timestamps.timestamps_json AS phase_timestamps_json
          FROM runs
          LEFT JOIN attempts USING(token)
          LEFT JOIN publications USING(token)
          LEFT JOIN phase_timestamps USING(token)
         ORDER BY runs.rowid DESC LIMIT 10
    """)
    git_dir = git_directory()
    results = []
    for row in rows:
        result = dict(row)
        token = result.pop("token")
        ts_raw = result.pop("phase_timestamps_json", None)
        phase_ts = _load_phase_timestamps(ts_raw)
        result["push_started"] = bool(result["pushed_commit"] or push_intent_path(git_dir, token).exists())
        result["phase_timestamps"] = phase_ts
        if phase_ts:
            result["phase_durations_sec"] = _compute_phase_durations(phase_ts, result.get("phase"))
        results.append(result)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("begin")
    edition_choice = start.add_mutually_exclusive_group(required=True)
    edition_choice.add_argument("edition", nargs="?", type=edition_id)
    edition_choice.add_argument("--scheduled", choices=("0730", "1130", "1800"))
    advance_cmd = commands.add_parser("advance")
    advance_cmd.add_argument("token")
    advance_cmd.add_argument("phase", choices=PHASES[1:])
    complete_cmd = commands.add_parser("complete")
    complete_cmd.add_argument("token")
    commands.add_parser("heartbeat").add_argument("token")
    fail_cmd = commands.add_parser("fail")
    fail_cmd.add_argument("token")
    fail_cmd.add_argument("reason")
    commands.add_parser("status")
    history = commands.add_parser("import-receipts", help="preview or import local completed receipts")
    history.add_argument("source", type=Path)
    history.add_argument("--apply", action="store_true")
    commands.add_parser("preflight", help="read-only publication readiness check").add_argument("edition", type=edition_id)
    recover_cmd = commands.add_parser("recover", help="release a specific crashed attempt after confirming it ended")
    recover_cmd.add_argument("edition", type=edition_id)
    recover_cmd.add_argument("attempt")
    recover_cmd.add_argument("reason")
    resume_cmd = commands.add_parser("resume", help="resume publication after confirming its previous session ended")
    resume_cmd.add_argument("edition", type=edition_id)
    resume_cmd.add_argument("attempt")
    superseded_cmd = commands.add_parser("close-superseded", help="close an interrupted push after main moved")
    superseded_cmd.add_argument("edition", type=edition_id)
    superseded_cmd.add_argument("attempt")
    superseded_cmd.add_argument("reason")
    complete_sup_cmd = commands.add_parser(
        "complete-superseded",
        help="maintainer-only: complete a publish-phase attempt deployed via a follow-up commit on main",
    )
    complete_sup_cmd.add_argument("edition", type=edition_id)
    complete_sup_cmd.add_argument("attempt")
    complete_sup_cmd.add_argument("deployed_sha")
    complete_sup_cmd.add_argument("reason")
    complete_sup_cmd.add_argument(
        "--allow-content-hotfix",
        action="store_true",
        help="allow follow-up commits modifying gold/ or equity/ content paths",
    )
    args = parser.parse_args()

    try:
        if args.command == "import-receipts":
            print(json.dumps(import_receipts(args.source, apply=args.apply)))
            return 0
        if args.command == "preflight":
            print(json.dumps(preflight(args.edition)))
            return 0
        with closing(open_runs()) as runs, runs:
            if args.command == "begin":
                if args.scheduled:
                    edition = scheduled_edition(args.scheduled)
                    if reconcile_previous_deployment(runs, wait=PAGES_ACTIONS_PROBE_SECONDS):
                        runs.commit()
                    token = begin(
                        runs, edition, f"antigravity-{args.scheduled}", reap_stale=True,
                        scheduled_slot=args.scheduled,
                    )
                    print(json.dumps({"edition_id": edition, "token": token}))
                else:
                    print(begin(runs, args.edition))
            elif args.command == "advance":
                print(advance(runs, args.token, args.phase))
            elif args.command == "complete":
                print(complete(runs, args.token))
            elif args.command == "heartbeat":
                print(heartbeat(runs, args.token))
            elif args.command == "fail":
                print(fail(runs, args.token, args.reason))
            elif args.command == "recover":
                print(fail(runs, args.edition, args.reason, attempt=args.attempt))
            elif args.command == "resume":
                print(resume(runs, args.edition, args.attempt))
            elif args.command == "close-superseded":
                print(close_superseded(runs, args.edition, args.attempt, args.reason))
            elif args.command == "complete-superseded":
                print(
                    complete_superseded(
                        runs,
                        args.edition,
                        args.attempt,
                        args.deployed_sha,
                        args.reason,
                        allow_content_hotfix=args.allow_content_hotfix,
                    )
                )
            else:
                print(json.dumps(status(runs), ensure_ascii=False, indent=2))
    except DeploymentPending as exc:
        print(f"[PENDING] {exc}", file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, OSError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

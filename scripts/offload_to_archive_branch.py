#!/usr/bin/env python3
"""Safe bloat audit and orphan-branch offload tooling for `archive/editions`.

Default mode is --dry-run (strictly read-only).
Pass --apply to stage offloadable historical snapshots/captures onto the orphan branch
`archive/editions` using pure git plumbing (`git hash-object`, `git mktree`,
`git commit-tree`, `git update-ref`) WITHOUT ever touching the active working tree or
git index.

After publishing the archive separately, --apply --prune --manifest PATH removes files ONLY AFTER
cryptographic SHA-256 manifest parity verification against the committed `archive/editions`
tree succeeds 100%.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
from typing import Any
from zoneinfo import ZoneInfo

try:
    from . import gc_state_inputs as gc
    from .gir_core import cas
    from .gir_core.git_env import clean_git_env
    from .gir_core.time_cst import EDITION_REVISION_PATTERN
    from .state_transaction import install_locked, state_write_lock
except ImportError:  # pragma: no cover - direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gc_state_inputs as gc
    from gir_core import cas
    from gir_core.git_env import clean_git_env
    from gir_core.time_cst import EDITION_REVISION_PATTERN
    from state_transaction import install_locked, state_write_lock

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARCHIVE_BRANCH = "archive/editions"
DEFAULT_AGE_DAYS = 14
DEFAULT_KEEP_RECENT_EDITIONS = 5
ARCHIVE_STUB_FILENAME = "archive_stub.json"
TEST_PINNED_EDITIONS: frozenset[str] = frozenset({
    "2026-12-03_1800",  # Pinned by test_edition_seal_recovery.py & replay tests
})
CST = ZoneInfo("Asia/Shanghai")
SKIP_TOP_DIRS: frozenset[str] = frozenset({".git", "_site", ".venv", "__pycache__"})

COMPACT_UTC_RE = re.compile(r"(20\d{6}T\d{6}(?:\d{6})?Z)")
ISO_DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
EDITION_ID_RE = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_(\d{{4}}){EDITION_REVISION_PATTERN}$")
TIMESTAMP_FIELDS = ("captured_at", "frozen_at", "retrieved_at", "archived_at_cst", "as_of_cst")

HISTORICAL_CAPTURE_GLOBS: tuple[str, ...] = (
    "equity/state/frozen_research/editions/*.json",
    "equity/state/frozen_research/captures/*.json",
    "equity/state/frozen_research/model_versions/*.json",
    "equity/state/frozen_research/*_versions*/*.json",
    "equity/state/*_versions*/*.json",
    "equity/state/market_challenger_versions/*.json",
    "equity/state/market_observations_history/*.json",
    "equity/state/edition_research/*/*",
    "equity/state/edition_inventory/*/*",
    "equity/state/edition_disclosures/*/*",
    "equity/state/editorial_forecasts/*/*",
    "equity/state/non_equity_commodities/*.json",
    "equity/state/non_equity_funds/*.json",
    "equity/state/non_equity_products/observations-*.json",
    "equity/state/non_equity_rates/captures/*.json",
    "equity/state/valuation_checks/*.json",
    "equity/state/hk_annual_evidence/*.json",
    "equity/state/annual_valuation_evidence/*.json",
    "research/market-source-audits/*",
    "research/release-witnesses/*",
    "research/market-observations/*",
    "research/current-analysis/*",
)


@dataclass(frozen=True)
class OffloadCandidate:
    rel_path: str
    size_bytes: int
    category: str
    captured_at_utc: str | None = None


@dataclass(frozen=True)
class BloatAudit:
    reference_time_utc: str
    age_days: int
    equity_state_files: int
    equity_state_bytes: int
    research_files: int
    research_bytes: int
    top_directories: tuple[tuple[str, int, int], ...]
    snapshots: tuple[OffloadCandidate, ...]
    old_frozen_captures: tuple[OffloadCandidate, ...]
    historical_capture_count: int
    oldest_capture_utc: str | None
    newest_capture_utc: str | None
    cas_orphans: tuple[OffloadCandidate, ...]
    exact_duplicate_groups: int
    exact_duplicate_triple_plus_groups: int
    exact_duplicate_extra_bytes: int
    logical_duplicate_extra_bytes: int
    offload_candidates: tuple[OffloadCandidate, ...]

    @property
    def total_bytes(self) -> int:
        return self.equity_state_bytes + self.research_bytes

    @property
    def snapshots_bytes(self) -> int:
        return sum(c.size_bytes for c in self.snapshots)

    @property
    def old_frozen_bytes(self) -> int:
        return sum(c.size_bytes for c in self.old_frozen_captures)

    @property
    def cas_orphans_bytes(self) -> int:
        return sum(c.size_bytes for c in self.cas_orphans)

    @property
    def offloadable_bytes(self) -> int:
        return sum(c.size_bytes for c in self.offload_candidates)


def _mib(num_bytes: int) -> float:
    return round(num_bytes / (1024 * 1024), 2)


def _git_env() -> dict[str, str]:
    env = clean_git_env()
    env.setdefault("GIT_AUTHOR_NAME", "GIR Archive Offload")
    env.setdefault("GIT_AUTHOR_EMAIL", "archive-offload@global-investment-research.local")
    env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
    env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
    return env


def _has_symlink_prefix(repo: Path, rel_path: Path) -> bool:
    """Return True if any path prefix from `repo` down to `repo / rel_path` is a symlink."""
    cur = repo
    for part in rel_path.parts:
        if len(part.encode("utf-8", errors="ignore")) > 250:
            return False
        cur = cur / part
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return False
    return False


def _safe_in_repo_path(repo: Path, raw_rel: str | Path) -> Path:
    """Validate an in-repo relative path by checking every prefix for symlinks BEFORE `.resolve()`."""
    repo_resolved = repo.resolve()
    raw_text = str(raw_rel)
    if "\0" in raw_text:
        raise ValueError(f"Offload path contains NUL byte: {raw_rel!r}")
    rel_path = Path(raw_rel)
    if (
        not rel_path.parts
        or rel_path.is_absolute()
        or ".." in rel_path.parts
        or ".git" in rel_path.parts
    ):
        raise ValueError(f"Offload path must stay inside repository: {raw_rel}")
    candidate = repo_resolved
    for part in rel_path.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError(f"Offload path must not target or traverse a symlink: {raw_rel}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(repo_resolved) or resolved != candidate:
        raise ValueError(f"Offload path escapes repository or resolves outside expected path: {raw_rel}")
    return candidate


def _git(repo: Path, *args: str, input_bytes: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input_bytes,
        capture_output=True,
        check=check,
        env=_git_env(),
    )


def _parse_capture_timestamp(path: Path, rel_path: str) -> datetime | None:
    """Infer an aware UTC timestamp from filename, edition dir, embedded JSON, or mtime."""
    compact = COMPACT_UTC_RE.search(path.name)
    if compact:
        token = compact.group(1)
        fmt = "%Y%m%dT%H%M%S%fZ" if len(token) > 16 else "%Y%m%dT%H%M%SZ"
        try:
            return datetime.strptime(token, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass

    if path.suffix == ".json" and path.stat().st_size <= 2 * 1024 * 1024:
        try:
            doc = json.loads(path.read_bytes())
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict):
            for field_name in TIMESTAMP_FIELDS:
                val = doc.get(field_name)
                if isinstance(val, str) and val.strip():
                    try:
                        parsed = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
                        if parsed.tzinfo is not None:
                            return parsed.astimezone(timezone.utc)
                    except ValueError:
                        continue

    date_match = ISO_DATE_RE.search(rel_path)
    if date_match:
        try:
            d = datetime.strptime(date_match.group(1), "%Y-%m-%d").replace(tzinfo=CST)
            return d.astimezone(timezone.utc)
        except ValueError:
            pass

    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _dir_footprint(repo: Path, rel_dir: str) -> tuple[int, int]:
    base = repo / rel_dir
    if not base.is_dir():
        return 0, 0
    files = 0
    total = 0
    for p in base.rglob("*"):
        if p.is_file() and not p.is_symlink():
            files += 1
            total += p.stat().st_size
    return files, total


def _top_subdirectories(repo: Path, bases: tuple[str, ...] = ("equity/state", "research"), limit: int = 15) -> tuple[tuple[str, int, int], ...]:
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for base_rel in bases:
        base = repo / base_rel
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if entry.name in SKIP_TOP_DIRS:
                continue
            rel = entry.relative_to(repo).as_posix()
            if entry.is_file() and not entry.is_symlink():
                totals[base_rel + "/<files>"][0] += 1
                totals[base_rel + "/<files>"][1] += entry.stat().st_size
            elif entry.is_dir() and not entry.is_symlink():
                c, b = _dir_footprint(repo, rel)
                totals[rel][0] += c
                totals[rel][1] += b
    ranked = sorted(((k, v[0], v[1]) for k, v in totals.items()), key=lambda x: (-x[2], x[0]))
    return tuple(ranked[:limit])


def _build_duplicate_bundles(
    grouped: dict[str, list[tuple[str, int]]],
    *,
    logical: bool,
) -> tuple[gc.DuplicateBundle, ...]:
    bundles: list[gc.DuplicateBundle] = []
    for digest, items in grouped.items():
        if len(items) < 2:
            continue
        items_sorted = sorted(items, key=lambda x: x[0])
        total_disk = sum(sz for _, sz in items_sorted)
        min_disk = min(sz for _, sz in items_sorted)
        bundles.append(
            gc.DuplicateBundle(
                sha256=digest,
                size_bytes=items_sorted[0][1],
                paths=tuple(rel for rel, _ in items_sorted),
                extra_bytes=total_disk - min_disk,
                logical=logical,
            )
        )
    bundles.sort(key=lambda b: (-b.extra_bytes, -len(b.paths), b.sha256))
    return tuple(bundles)


def _scan_footprint_and_duplicates(
    repo: Path,
    *,
    bases: tuple[str, ...] = ("equity/state", "research"),
    top_limit: int = 15,
) -> dict[str, Any]:
    """Compute directory footprints, top subdirs, exact & logical duplicates in a single pass."""
    base_counts: dict[str, list[int]] = {b: [0, 0] for b in bases}
    top_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    exact_grouped: dict[str, list[tuple[str, int]]] = defaultdict(list)
    logical_grouped: dict[str, list[tuple[str, int]]] = defaultdict(list)
    exact_sha_by_rel: dict[str, str] = {}
    logical_sha_by_rel: dict[str, str] = {}

    for base_rel in bases:
        base = repo / base_rel
        if not base.is_dir() or base.is_symlink() or _has_symlink_prefix(repo, Path(base_rel)):
            continue
        base_depth = len(Path(base_rel).parts)
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dir_obj = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in SKIP_TOP_DIRS and not (dir_obj / d).is_symlink()
            )
            for fname in sorted(filenames):
                path = dir_obj / fname
                if path.is_symlink() or not path.is_file():
                    continue
                rel_obj = path.relative_to(repo)
                parts = rel_obj.parts
                if any(part in SKIP_TOP_DIRS for part in parts):
                    continue
                raw = path.read_bytes()
                disk_size = len(raw)
                rel_posix = rel_obj.as_posix()

                base_counts[base_rel][0] += 1
                base_counts[base_rel][1] += disk_size
                if len(parts) == base_depth + 1:
                    bucket = base_rel + "/<files>"
                else:
                    bucket = f"{base_rel}/{parts[base_depth]}"
                top_totals[bucket][0] += 1
                top_totals[bucket][1] += disk_size

                exact_digest = sha256(raw).hexdigest()
                exact_grouped[exact_digest].append((rel_posix, disk_size))
                exact_sha_by_rel[rel_posix] = exact_digest

                logical_digest = exact_digest
                if fname.endswith(".gz"):
                    try:
                        with gzip.GzipFile(fileobj=BytesIO(raw), mode="rb") as gz:
                            h = sha256()
                            total_uncompressed = 0
                            exceeded = False
                            while True:
                                chunk = gz.read(65536)
                                if not chunk:
                                    break
                                total_uncompressed += len(chunk)
                                if total_uncompressed > cas.DEFAULT_MAX_CAS_BYTES:
                                    exceeded = True
                                    break
                                h.update(chunk)
                        if not exceeded:
                            logical_digest = h.hexdigest()
                    except (OSError, EOFError, ValueError):
                        logical_digest = exact_digest
                logical_grouped[logical_digest].append((rel_posix, disk_size))
                logical_sha_by_rel[rel_posix] = logical_digest

    ranked_top = sorted(((k, v[0], v[1]) for k, v in top_totals.items()), key=lambda x: (-x[2], x[0]))
    return {
        "base_counts": base_counts,
        "top_directories": tuple(ranked_top[:top_limit]),
        "exact_dups": _build_duplicate_bundles(exact_grouped, logical=False),
        "logical_dups": _build_duplicate_bundles(logical_grouped, logical=True),
        "exact_sha_by_rel": exact_sha_by_rel,
        "logical_sha_by_rel": logical_sha_by_rel,
    }


def _collect_json_strings(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj.strip())
    elif isinstance(obj, dict):
        for val in obj.values():
            _collect_json_strings(val, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_json_strings(item, out)


def _record_ref_path(repo: Path, anchor_dir: Path, raw_ref: str, protected_paths: set[str]) -> None:
    if not raw_ref or "\0" in raw_ref or "://" in raw_ref or "\n" in raw_ref or len(raw_ref) > 512:
        return
    if any(ch in raw_ref for ch in ("。", "；", "，", "：")):
        return
    ref = Path(raw_ref)
    if ref.is_absolute() or ".." in ref.parts or not ref.parts:
        return
    if any(len(part.encode("utf-8", errors="ignore")) > 250 for part in ref.parts):
        return
    for base in (anchor_dir, repo, repo / "equity/state"):
        candidate = base / ref
        try:
            rel = candidate.relative_to(repo)
        except ValueError:
            continue
        if ".." in rel.parts or _has_symlink_prefix(repo, rel):
            continue
        protected_paths.add(rel.as_posix())


def _edition_sort_key(edition_id: str) -> tuple[int, str, int, int, str]:
    match = EDITION_ID_RE.fullmatch(edition_id)
    if not match:
        return (0, "", 0, 0, edition_id)
    return (1, match.group(1), int(match.group(2)), int(match.group(3) or 1), edition_id)


def _edition_slot(edition_id: str) -> str | None:
    match = EDITION_ID_RE.fullmatch(edition_id)
    return f"{match.group(1)}_{match.group(2)}" if match else None


def _collect_active_protections(
    repo: Path,
    *,
    keep_recent_editions: int = DEFAULT_KEEP_RECENT_EDITIONS,
    pinned_editions: frozenset[str] = TEST_PINNED_EDITIONS,
    protect_snapshots: bool = False,
) -> tuple[set[str], set[str], set[str]]:
    """Collect tiered active edition_ids, protected rel_paths, and protected SHA-256 digests.

    Tiered protection policy:
      1. Live `market_state.json` and `gold/data_snapshot.json` editions + all `latest.json` pointers.
      2. Explicit `TEST_PINNED_EDITIONS` (e.g. `2026-12-03_1800`) when sealed on disk.
      3. Most recent `keep_recent_editions` non-superseded sealed editions under
         `equity/state/edition_research/*/evidence.json` (aged/superseded editions outside this
         window become eligible for archive offload with a verifiable `archive_stub.json`).
      4. Aged `research/snapshots/*` bundles (such as `2026-12-01-midday`) are eligible for
         offload unless `protect_snapshots=True` or tied to a protected active edition.
      5. Versioned replay stores (`*_versions*`, including `*_versions_v2`, `*_versions_v3`,
         and `market_challenger_versions`) and chronological observation histories remain protected.
    """
    active_edition_ids: set[str] = set()
    protected_rel_paths: set[str] = set()
    protected_shas: set[str] = set()

    def _scan_pointer_file(pointer: Path) -> dict[str, Any] | None:
        if not pointer.is_file() or pointer.is_symlink():
            return None
        try:
            rel = pointer.relative_to(repo)
        except ValueError:
            return None
        if _has_symlink_prefix(repo, rel):
            return None
        protected_rel_paths.add(rel.as_posix())
        try:
            raw_text = pointer.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        protected_shas.update(gc.SHA256_RE.findall(raw_text))
        try:
            doc = json.loads(raw_text)
        except ValueError:
            return None
        strings: list[str] = []
        _collect_json_strings(doc, strings)
        for text in strings:
            protected_shas.update(gc.SHA256_RE.findall(text))
            _record_ref_path(repo, pointer.parent, text, protected_rel_paths)
        return doc if isinstance(doc, dict) else None

    market_state_doc = _scan_pointer_file(repo / "equity/state/market_state.json")
    for live_state_name in (
        "market_challenger.json",
        "stock_challenger.json",
        "sector_challenger.json",
        "stock_accuracy.json",
        "market_accuracy_audit.json",
        "forecast_research.json",
        "equity_funding_study.json",
    ):
        _scan_pointer_file(repo / "equity/state" / live_state_name)
    if isinstance(market_state_doc, dict):
        ed = market_state_doc.get("edition_id")
        if isinstance(ed, str) and ed.strip():
            active_edition_ids.add(ed.strip())
        ssot = market_state_doc.get("ssot_links")
        if isinstance(ssot, dict):
            gold_ed = ssot.get("gold_edition_id")
            if isinstance(gold_ed, str) and gold_ed.strip():
                active_edition_ids.add(gold_ed.strip())

    gold_snap = repo / "gold/data_snapshot.json"
    if gold_snap.is_file() and not gold_snap.is_symlink() and not _has_symlink_prefix(repo, Path("gold/data_snapshot.json")):
        try:
            gold_doc = json.loads(gold_snap.read_bytes())
        except (OSError, ValueError):
            gold_doc = None
        if isinstance(gold_doc, dict):
            ed = gold_doc.get("edition_id")
            if isinstance(ed, str) and ed.strip():
                active_edition_ids.add(ed.strip())

    for base_rel in ("equity/state", "research"):
        base = repo / base_rel
        if not base.is_dir() or base.is_symlink() or _has_symlink_prefix(repo, Path(base_rel)):
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dir_obj = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in SKIP_TOP_DIRS and not (dir_obj / d).is_symlink()
            )
            if "latest.json" in filenames:
                _scan_pointer_file(dir_obj / "latest.json")
            if ARCHIVE_STUB_FILENAME in filenames:
                stub = dir_obj / ARCHIVE_STUB_FILENAME
                if stub.is_file() and not stub.is_symlink():
                    rel_stub = stub.relative_to(repo)
                    if not _has_symlink_prefix(repo, rel_stub):
                        protected_rel_paths.add(rel_stub.as_posix())

    # Tiered protection for sealed editions: keep live editions, explicit TEST_PINNED_EDITIONS,
    # and the most recent `keep_recent_editions` non-superseded editions.
    sealed_by_id: dict[str, Path] = {}
    for seal in sorted((repo / "equity/state/edition_research").glob("*/evidence.json")):
        if seal.is_file() and not seal.is_symlink() and not _has_symlink_prefix(repo, seal.relative_to(repo)):
            sealed_by_id[seal.parent.name] = seal

    slot_heads: dict[str, str] = {}
    for ed in sorted(sealed_by_id, key=_edition_sort_key):
        slot = _edition_slot(ed) or ed
        slot_heads[slot] = ed

    head_editions = sorted(set(slot_heads.values()), key=_edition_sort_key, reverse=True)
    protected_seals: set[str] = set()
    for ed in active_edition_ids:
        if ed in sealed_by_id:
            protected_seals.add(ed)
    for ed in pinned_editions:
        if ed in sealed_by_id:
            protected_seals.add(ed)
    if keep_recent_editions > 0:
        recent_heads = head_editions[:keep_recent_editions]
        protected_seals.update(recent_heads)
        if len(recent_heads) < keep_recent_editions:
            remaining = [ed for ed in sorted(sealed_by_id, key=_edition_sort_key, reverse=True) if ed not in protected_seals]
            protected_seals.update(remaining[: keep_recent_editions - len(recent_heads)])

    for ed in sorted(protected_seals):
        active_edition_ids.add(ed)
        _scan_pointer_file(sealed_by_id[ed])

    # Snapshot bundles: offloadable by default once aged (verified archive_stub.json supported);
    # protect only when tied to a protected active edition or when protect_snapshots=True.
    for bundle in sorted((repo / "research/snapshots").glob("*/snapshot.json")):
        if not bundle.is_file() or bundle.is_symlink() or _has_symlink_prefix(repo, bundle.relative_to(repo)):
            continue
        try:
            manifest = json.loads(bundle.read_bytes())
        except (OSError, ValueError):
            manifest = None
        if not isinstance(manifest, dict) or not manifest.get("files"):
            continue
        bundle_ed = str(manifest.get("edition", "")).strip()
        if protect_snapshots or (bundle_ed and bundle_ed in active_edition_ids):
            _scan_pointer_file(bundle)
            protected_rel_paths.update(
                p.relative_to(repo).as_posix()
                for p in bundle.parent.rglob("*")
                if p.is_file() and not p.is_symlink()
            )

    # Regression tests and historical replays read observation files by both
    # filename and chronological listing. Keep the series intact.
    for parent in (
        "equity/state/market_observations_history",
        "equity/state/frozen_research/editions",
        *gc.FULL_HISTORY_STORES,
    ):
        parent_dir = repo / parent
        if parent_dir.is_dir() and not parent_dir.is_symlink() and not _has_symlink_prefix(repo, Path(parent)):
            protected_rel_paths.update(
                p.relative_to(repo).as_posix()
                for p in parent_dir.rglob("*")
                if p.is_file() and not p.is_symlink() and not _has_symlink_prefix(repo, p.relative_to(repo))
            )
    for capture in (repo / "equity/state/frozen_research/captures").glob("*.json"):
        if capture.is_symlink() or _has_symlink_prefix(repo, capture.relative_to(repo)):
            continue
        # known_capture() searches all historical groups as of a supplied cutoff.
        if "groups" in json.loads(capture.read_bytes()):
            protected_rel_paths.add(capture.relative_to(repo).as_posix())
    for base in (repo / "equity/state/frozen_research", repo / "equity/state"):
        if not base.is_dir():
            continue
        for folder in base.glob("*_versions*"):
            if folder.is_dir() and not folder.is_symlink():
                protected_rel_paths.update(p.relative_to(repo).as_posix() for p in folder.glob("*.json"))
    return active_edition_ids, protected_rel_paths, protected_shas


def _is_protected_capture(
    path: Path,
    rel: str,
    active_edition_ids: set[str],
    protected_rel_paths: set[str],
    protected_shas: set[str],
    exact_sha_by_rel: dict[str, str],
    logical_sha_by_rel: dict[str, str],
) -> bool:
    if path.name == "latest.json" or rel in protected_rel_paths:
        return True
    rel_parts = Path(rel).parts
    if active_edition_ids and (any(part in active_edition_ids for part in rel_parts) or path.stem in active_edition_ids):
        return True
    if protected_shas:
        if exact_sha_by_rel.get(rel) in protected_shas or logical_sha_by_rel.get(rel) in protected_shas:
            return True
        if any(digest in protected_shas for digest in gc.SHA256_RE.findall(path.name)):
            return True
    return False


def audit_repository_bloat(
    root: Path = REPO_ROOT,
    *,
    age_days: int = DEFAULT_AGE_DAYS,
    reference_time: datetime | None = None,
    include_snapshots: bool = True,
    include_old_frozen: bool = True,
    include_cas_orphans: bool = True,
    explicit_paths: tuple[str, ...] = (),
    keep_recent_editions: int = DEFAULT_KEEP_RECENT_EDITIONS,
    pinned_editions: frozenset[str] = TEST_PINNED_EDITIONS,
    protect_snapshots: bool = False,
) -> BloatAudit:
    """Audit `equity/state/` and `research/` bloat and compute exact offloadable candidates."""
    repo = root.resolve()
    now_utc = (reference_time or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_utc = now_utc - timedelta(days=age_days)

    scan = _scan_footprint_and_duplicates(repo)
    eq_files, eq_bytes = scan["base_counts"]["equity/state"]
    res_files, res_bytes = scan["base_counts"]["research"]
    top_dirs = scan["top_directories"]
    exact_dups = scan["exact_dups"]
    logical_dups = scan["logical_dups"]
    exact_sha_by_rel = scan["exact_sha_by_rel"]
    logical_sha_by_rel = scan["logical_sha_by_rel"]

    active_edition_ids, protected_rel_paths, protected_shas = _collect_active_protections(
        repo,
        keep_recent_editions=keep_recent_editions,
        pinned_editions=pinned_editions,
        protect_snapshots=protect_snapshots,
    )

    # 1. Dated site snapshots under research/snapshots/
    snapshots: list[OffloadCandidate] = []
    snap_root = repo / "research/snapshots"
    if snap_root.is_dir() and not snap_root.is_symlink() and not _has_symlink_prefix(repo, Path("research/snapshots")):
        for path in sorted(snap_root.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            rel_obj = path.relative_to(repo)
            if _has_symlink_prefix(repo, rel_obj):
                continue
            rel = rel_obj.as_posix()
            if rel in protected_rel_paths:
                continue
            ts = _parse_capture_timestamp(path, rel)
            snapshots.append(
                OffloadCandidate(
                    rel_path=rel,
                    size_bytes=path.stat().st_size,
                    category="research_snapshots",
                    captured_at_utc=ts.isoformat() if ts else None,
                )
            )

    # 2. Historical frozen captures / dated archives older than age_days
    old_captures: list[OffloadCandidate] = []
    seen_capture_paths: set[str] = set()
    all_capture_times: list[datetime] = []
    for pattern in HISTORICAL_CAPTURE_GLOBS:
        for path in sorted(repo.glob(pattern)):
            if not path.is_file() or path.is_symlink():
                continue
            rel_obj = path.relative_to(repo)
            if _has_symlink_prefix(repo, rel_obj):
                continue
            rel = rel_obj.as_posix()
            if rel in seen_capture_paths:
                continue
            seen_capture_paths.add(rel)
            ts = _parse_capture_timestamp(path, rel)
            if ts is not None:
                all_capture_times.append(ts)
                if ts < cutoff_utc and not _is_protected_capture(
                    path,
                    rel,
                    active_edition_ids,
                    protected_rel_paths,
                    protected_shas,
                    exact_sha_by_rel,
                    logical_sha_by_rel,
                ):
                    old_captures.append(
                        OffloadCandidate(
                            rel_path=rel,
                            size_bytes=path.stat().st_size,
                            category=f"historical_capture_gt_{age_days}d",
                            captured_at_utc=ts.isoformat(),
                        )
                    )

    # 3. Exact byte-identical & logical duplicate bundles (single-pass above) + unreachable CAS orphans
    gc_plan = gc.build_gc_plan(repo, detect_duplicates=False)
    exact_extra = sum(b.extra_bytes for b in exact_dups)
    logical_extra = sum(b.extra_bytes for b in logical_dups)
    triple_plus = sum(1 for b in exact_dups if len(b.paths) >= 3)

    cas_orphans = tuple(
        OffloadCandidate(
            rel_path=item.rel_path,
            size_bytes=item.size_bytes,
            category="unreachable_cas_orphan",
        )
        for item in gc_plan.orphans
    )

    # 4. Deduplicated offload candidate union
    selected: dict[str, OffloadCandidate] = {}
    if explicit_paths:
        for raw_rel in explicit_paths:
            target = _safe_in_repo_path(repo, raw_rel)
            if target.is_file():
                rel = target.relative_to(repo).as_posix()
                selected[rel] = OffloadCandidate(rel_path=rel, size_bytes=target.stat().st_size, category="explicit")
            elif target.is_dir():
                for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                    dir_obj = Path(dirpath)
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if d not in SKIP_TOP_DIRS and not (dir_obj / d).is_symlink()
                    )
                    for fname in sorted(filenames):
                        child = dir_obj / fname
                        if child.is_symlink() or not child.is_file():
                            continue
                        safe_child = _safe_in_repo_path(repo, child.relative_to(repo))
                        rel = safe_child.relative_to(repo).as_posix()
                        selected[rel] = OffloadCandidate(
                            rel_path=rel,
                            size_bytes=safe_child.stat().st_size,
                            category="explicit",
                        )
            else:
                raise FileNotFoundError(f"Explicit offload target does not exist: {raw_rel}")
    else:
        if include_snapshots:
            for item in snapshots:
                selected.setdefault(item.rel_path, item)
        if include_old_frozen:
            for item in old_captures:
                selected.setdefault(item.rel_path, item)
        if include_cas_orphans:
            for item in cas_orphans:
                selected.setdefault(item.rel_path, item)

    if explicit_paths:
        for rel in selected:
            if _is_protected_capture(repo / rel, rel, active_edition_ids, protected_rel_paths,
                                     protected_shas, exact_sha_by_rel, logical_sha_by_rel):
                raise ValueError(f"Protected historical or current input: {rel}")
    ordered_candidates = tuple(selected[k] for k in sorted(selected))
    return BloatAudit(
        reference_time_utc=now_utc.isoformat(),
        age_days=age_days,
        equity_state_files=eq_files,
        equity_state_bytes=eq_bytes,
        research_files=res_files,
        research_bytes=res_bytes,
        top_directories=top_dirs,
        snapshots=tuple(snapshots),
        old_frozen_captures=tuple(old_captures),
        historical_capture_count=len(seen_capture_paths),
        oldest_capture_utc=min(all_capture_times).isoformat() if all_capture_times else None,
        newest_capture_utc=max(all_capture_times).isoformat() if all_capture_times else None,
        cas_orphans=cas_orphans,
        exact_duplicate_groups=len(exact_dups),
        exact_duplicate_triple_plus_groups=triple_plus,
        exact_duplicate_extra_bytes=exact_extra,
        logical_duplicate_extra_bytes=logical_extra,
        offload_candidates=ordered_candidates,
    )


def _branch_head(repo: Path, branch: str) -> str | None:
    res = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    if res.returncode != 0:
        return None
    return res.stdout.decode().strip() or None


def _read_tree_entries(repo: Path, commit_oid: str) -> dict[str, tuple[str, str]]:
    """Return {posix_path: (mode, blob_oid)} for all blobs in a commit tree."""
    res = _git(repo, "ls-tree", "-r", "-z", commit_oid)
    entries: dict[str, tuple[str, str]] = {}
    for raw_entry in res.stdout.split(b"\0"):
        if not raw_entry or b"\t" not in raw_entry:
            continue
        meta_bytes, rel_bytes = raw_entry.split(b"\t", 1)
        parts = meta_bytes.decode("ascii").split()
        if len(parts) >= 3 and parts[1] == "blob":
            entries[rel_bytes.decode("utf-8")] = (parts[0], parts[2])
    return entries


def _hash_object_bytes(repo: Path, data: bytes) -> str:
    res = _git(repo, "hash-object", "-w", "--stdin", input_bytes=data)
    return res.stdout.decode().strip()


def _build_tree_recursive(repo: Path, node: dict[str, Any]) -> str:
    """Recursively construct git tree objects bottom-up using `git mktree -z`."""
    chunks: list[bytes] = []
    for name in sorted(node):
        if "\0" in name:
            raise ValueError(f"Invalid NUL byte in tree entry name: {name!r}")
        value = node[name]
        name_bytes = name.encode("utf-8")
        if isinstance(value, dict):
            subtree_oid = _build_tree_recursive(repo, value)
            chunks.append(f"040000 tree {subtree_oid}\t".encode("ascii") + name_bytes + b"\0")
        else:
            mode, blob_oid = value
            chunks.append(f"{mode} blob {blob_oid}\t".encode("ascii") + name_bytes + b"\0")
    res = _git(repo, "mktree", "-z", input_bytes=b"".join(chunks))
    return res.stdout.decode().strip()


def _mktree_from_flat_map(repo: Path, entries: dict[str, tuple[str, str]]) -> str:
    root_node: dict[str, Any] = {}
    for rel_path, entry in entries.items():
        parts = rel_path.split("/")
        cursor = root_node
        for part in parts[:-1]:
            child = cursor.setdefault(part, {})
            if not isinstance(child, dict):
                raise ValueError(f"Path conflict between file and directory at {part} in {rel_path}")
            cursor = child
        leaf = parts[-1]
        if leaf in cursor and isinstance(cursor[leaf], dict):
            raise ValueError(f"Path conflict between directory and file at {rel_path}")
        cursor[leaf] = entry
    return _build_tree_recursive(repo, root_node)


def stage_offload_to_archive_branch(
    root: Path,
    candidates: tuple[OffloadCandidate, ...],
    *,
    branch: str = DEFAULT_ARCHIVE_BRANCH,
    batch_id: str | None = None,
    commit_message: str | None = None,
) -> dict[str, Any]:
    """Commit offload candidates to orphan branch `branch` via pure git plumbing.

    Never touches the active working tree, HEAD, or git index.
    Returns commit metadata and manifest path for subsequent parity verification.
    """
    repo = root.resolve()
    if not candidates:
        raise ValueError("No offload candidates to stage")

    # Verify we are in a git repo
    if _git(repo, "rev-parse", "--git-dir", check=False).returncode != 0:
        raise ValueError(f"Not a git repository: {repo}")

    parent_commit = _branch_head(repo, branch)
    tree_entries = _read_tree_entries(repo, parent_commit) if parent_commit else {}

    now_utc = datetime.now(timezone.utc)
    if batch_id is None:
        seed = "\n".join(c.rel_path for c in candidates).encode("utf-8")
        batch_id = f"{now_utc.strftime('%Y%m%dT%H%M%S%fZ')}-{sha256(seed).hexdigest()[:8]}-{secrets.token_hex(4)}"
    elif not batch_id or "/" in batch_id or "\\" in batch_id or ".." in batch_id or "\0" in batch_id:
        raise ValueError(f"Unsafe batch_id: {batch_id!r}")

    source_head_res = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    source_head = source_head_res.stdout.decode().strip() if source_head_res.returncode == 0 else None
    source_branch_res = _git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    source_branch = source_branch_res.stdout.decode().strip() if source_branch_res.returncode == 0 else "DETACHED"

    manifest_files: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for item in candidates:
        abs_path = _safe_in_repo_path(repo, item.rel_path)
        if not abs_path.is_file():
            raise ValueError(f"Offload candidate must be a regular in-repo file: {item.rel_path}")
        raw = abs_path.read_bytes()
        digest = sha256(raw).hexdigest()
        mode = "100755" if (abs_path.stat().st_mode & stat.S_IXUSR) else "100644"
        blob_oid = _hash_object_bytes(repo, raw)

        archive_path = item.rel_path
        if archive_path in tree_entries:
            existing_oid = tree_entries[archive_path][1]
            if existing_oid != blob_oid:
                # Never clobber an existing historical object with different bytes
                archive_path = f"offloads/{batch_id}/{item.rel_path}"

        tree_entries[archive_path] = (mode, blob_oid)
        total_bytes += len(raw)
        manifest_files[item.rel_path] = {
            "archive_path": archive_path,
            "sha256": digest,
            "bytes": len(raw),
            "git_blob_oid": blob_oid,
            "category": item.category,
        }

    manifest_rel = f"offload_manifests/{batch_id}.json"
    manifest_doc = {
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at_utc": now_utc.isoformat(),
        "source_branch": source_branch,
        "source_head": source_head,
        "archive_branch": branch,
        "file_count": len(manifest_files),
        "total_bytes": total_bytes,
        "files": manifest_files,
    }
    manifest_raw = (json.dumps(manifest_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    manifest_sha256 = sha256(manifest_raw).hexdigest()
    manifest_oid = _hash_object_bytes(repo, manifest_raw)
    tree_entries[manifest_rel] = ("100644", manifest_oid)

    root_tree_oid = _mktree_from_flat_map(repo, tree_entries)
    msg = commit_message or (
        f"archive: offload {len(manifest_files)} files ({_mib(total_bytes):.2f} MiB) "
        f"[batch {batch_id}]"
    )
    commit_cmd = ["commit-tree", root_tree_oid]
    if parent_commit:
        commit_cmd.extend(["-p", parent_commit])
    commit_cmd.extend(["-m", msg])
    new_commit_oid = _git(repo, *commit_cmd).stdout.decode().strip()

    ref_name = f"refs/heads/{branch}"
    if parent_commit:
        _git(repo, "update-ref", ref_name, new_commit_oid, parent_commit)
    else:
        _git(repo, "update-ref", ref_name, new_commit_oid, "0" * 40)

    return {
        "branch": branch,
        "parent_commit": parent_commit,
        "commit_oid": new_commit_oid,
        "tree_oid": root_tree_oid,
        "batch_id": batch_id,
        "manifest_path": manifest_rel,
        "manifest_sha256": manifest_sha256,
        "file_count": len(manifest_files),
        "total_bytes": total_bytes,
    }


def verify_archive_manifest(
    root: Path,
    *,
    branch: str = DEFAULT_ARCHIVE_BRANCH,
    manifest_path: str,
    check_local_parity: bool = False,
    commit_oid: str | None = None,
) -> dict[str, Any]:
    """Verify 100% SHA-256 & git blob parity of an offload manifest pinned to `commit_oid`."""
    repo = root.resolve()
    pinned_oid = commit_oid or _branch_head(repo, branch)
    if not pinned_oid:
        raise ValueError(f"Archive branch does not exist: {branch}")

    manifest_res = _git(repo, "cat-file", "blob", f"{pinned_oid}:{manifest_path}", check=False)
    if manifest_res.returncode != 0:
        raise ValueError(f"Manifest not found on {branch} ({pinned_oid[:12]}): {manifest_path}")
    manifest_raw = manifest_res.stdout
    manifest = json.loads(manifest_raw)
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError(f"Invalid or empty offload manifest: {manifest_path}")

    verified_count = 0
    verified_bytes = 0
    mismatches: list[str] = []
    for source_rel, record in sorted(files.items()):
        legacy = manifest_path == "manifest.json" and manifest.get("status") == "retrospective_source_archive"
        archive_path = source_rel if legacy else record.get("archive_path")
        if not archive_path:
            raise ValueError(f"Missing archive path in {manifest_path}: {source_rel}")
        expected_sha = record["sha256"]
        expected_bytes = record["bytes"]
        expected_oid = record.get("git_blob_oid")
        if not isinstance(expected_bytes, int) or isinstance(expected_bytes, bool) or expected_bytes < 0:
            raise ValueError(f"Invalid byte count in {manifest_path}: {source_rel}")

        oid_res = _git(repo, "rev-parse", "--verify", "--quiet", f"{pinned_oid}:{archive_path}", check=False)
        if oid_res.returncode != 0:
            mismatches.append(f"missing_on_archive:{archive_path}")
            continue
        actual_oid = oid_res.stdout.decode().strip()
        if expected_oid and actual_oid != expected_oid:
            mismatches.append(f"blob_oid_mismatch:{archive_path}")
            continue

        blob_res = _git(repo, "cat-file", "blob", actual_oid, check=False)
        if blob_res.returncode != 0:
            mismatches.append(f"blob_read_failed:{archive_path}")
            continue
        blob = blob_res.stdout
        if len(blob) != expected_bytes or sha256(blob).hexdigest() != expected_sha:
            mismatches.append(f"archive_sha256_mismatch:{archive_path}")
            continue

        if check_local_parity:
            try:
                local_path = _safe_in_repo_path(repo, source_rel)
            except ValueError:
                mismatches.append(f"local_invalid_or_symlink:{source_rel}")
                continue
            if not local_path.is_file():
                mismatches.append(f"local_missing:{source_rel}")
                continue
            local_raw = local_path.read_bytes()
            if sha256(local_raw).hexdigest() != expected_sha or len(local_raw) != expected_bytes:
                mismatches.append(f"local_parity_mismatch:{source_rel}")
                continue

        verified_count += 1
        verified_bytes += len(blob)

    if mismatches:
        raise ValueError(
            f"Archive parity verification failed on {branch} ({manifest_path}): "
            + ", ".join(mismatches[:10])
        )

    return {
        "verified": True,
        "branch": branch,
        "commit_oid": pinned_oid,
        "manifest_path": manifest_path,
        "manifest_sha256": sha256(manifest_raw).hexdigest(),
        "verified_files": verified_count,
        "verified_bytes": verified_bytes,
        "local_parity_checked": check_local_parity,
    }


def verify_all_archive_manifests(root: Path, *, branch: str = DEFAULT_ARCHIVE_BRANCH) -> list[dict[str, Any]]:
    """Verify every manifest stored under `offload_manifests/` on `branch`."""
    repo = root.resolve()
    commit_oid = _branch_head(repo, branch)
    if not commit_oid:
        raise ValueError(f"Archive branch does not exist: {branch}")
    entries = _read_tree_entries(repo, commit_oid)
    manifests = sorted(p for p in entries if p.startswith("offload_manifests/") and p.endswith(".json"))
    if "manifest.json" in entries:
        manifests.insert(0, "manifest.json")
    if not manifests:
        raise ValueError(f"No archive manifests on {branch}")
    verified = []
    covered = set(manifests)
    if "manifest.json" in manifests:
        covered.add("README.md")  # the original archive's explanatory cover sheet
    for m in manifests:
        verified.append(verify_archive_manifest(repo, branch=branch, manifest_path=m, commit_oid=commit_oid))
        doc = json.loads(_git(repo, "cat-file", "blob", f"{commit_oid}:{m}").stdout)
        covered.update(rel if m == "manifest.json" else item["archive_path"] for rel, item in doc["files"].items())
    unknown = sorted(entries.keys() - covered)
    if unknown:
        raise ValueError(f"Archive contains {len(unknown)} files outside its manifests: {unknown[:3]}")
    return verified


_STUB_ROOT_PREFIXES: tuple[tuple[str, int], ...] = (
    ("research/snapshots", 3),
    ("equity/state/edition_research", 4),
    ("equity/state/edition_inventory", 4),
    ("equity/state/edition_disclosures", 4),
)


def _stub_directory_for(rel_path: str) -> str | None:
    parts = Path(rel_path).parts
    for prefix, depth in _STUB_ROOT_PREFIXES:
        prefix_parts = Path(prefix).parts
        if len(parts) > depth and parts[: len(prefix_parts)] == prefix_parts:
            return "/".join(parts[:depth])
    return None


def build_archive_stub(
    directory_rel: str,
    *,
    branch: str,
    commit_oid: str,
    manifest_path: str,
    manifest_sha256: str,
    file_records: dict[str, dict[str, Any]],
    created_at_utc: str | None = None,
) -> dict[str, Any]:
    """Build a verifiable `archive_stub.json` payload for an offloaded directory."""
    prefix = directory_rel.rstrip("/") + "/"
    rel_files: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for source_rel in sorted(file_records):
        rec = file_records[source_rel]
        sub_rel = source_rel[len(prefix):] if source_rel.startswith(prefix) else source_rel
        rel_files[sub_rel] = {
            "source_path": source_rel,
            "archive_path": rec["archive_path"],
            "sha256": rec["sha256"],
            "bytes": int(rec["bytes"]),
            "git_blob_oid": rec.get("git_blob_oid"),
        }
        total_bytes += int(rec["bytes"])
    return {
        "schema_version": 1,
        "kind": "archive_stub",
        "directory": directory_rel.rstrip("/"),
        "archive_branch": branch,
        "commit_oid": commit_oid,
        "manifest_path": manifest_path,
        "manifest_sha256": manifest_sha256,
        "created_at_utc": created_at_utc or datetime.now(timezone.utc).isoformat(),
        "file_count": len(rel_files),
        "total_bytes": total_bytes,
        "files": rel_files,
    }


def verify_archive_stub(root: Path, stub_path: Path | str) -> dict[str, Any]:
    """Cryptographically verify an `archive_stub.json` against its pinned git archive commit."""
    repo = root.resolve()
    raw_stub = Path(stub_path)
    if raw_stub.is_absolute():
        try:
            raw_stub_rel = raw_stub.relative_to(root)
        except ValueError:
            try:
                raw_stub_rel = raw_stub.relative_to(repo)
            except ValueError as exc:
                raise ValueError(f"Archive stub path escapes repository: {stub_path}") from exc
    else:
        raw_stub_rel = raw_stub
    abs_stub = _safe_in_repo_path(repo, raw_stub_rel)
    if not abs_stub.is_file():
        raise FileNotFoundError(f"Archive stub not found: {raw_stub_rel}")
    stub = json.loads(abs_stub.read_bytes())
    if (
        not isinstance(stub, dict)
        or stub.get("schema_version") != 1
        or stub.get("kind") != "archive_stub"
        or not isinstance(stub.get("files"), dict)
        or not stub["files"]
    ):
        raise ValueError(f"Invalid archive stub structure: {raw_stub_rel}")

    expected_dir = raw_stub_rel.parent.as_posix()
    stub_dir = stub.get("directory")
    if not isinstance(stub_dir, str) or stub_dir != expected_dir:
        raise ValueError(
            f"Archive stub directory mismatch in {raw_stub_rel}: expected {expected_dir!r}, got {stub_dir!r}"
        )

    expected_file_count = stub.get("file_count")
    expected_total_bytes = stub.get("total_bytes")
    if (
        not isinstance(expected_file_count, int)
        or isinstance(expected_file_count, bool)
        or expected_file_count < 1
        or not isinstance(expected_total_bytes, int)
        or isinstance(expected_total_bytes, bool)
        or expected_total_bytes < 0
    ):
        raise ValueError(f"Archive stub file_count or total_bytes invalid: {raw_stub_rel}")

    branch = str(stub.get("archive_branch", "")).strip()
    commit_oid = str(stub.get("commit_oid", "")).strip()
    manifest_path = str(stub.get("manifest_path", "")).strip()
    expected_manifest_sha = str(stub.get("manifest_sha256", "")).strip()
    if not branch or not re.fullmatch(r"[0-9a-f]{40}", commit_oid) or not manifest_path:
        raise ValueError(f"Archive stub missing branch, commit_oid, or manifest_path: {raw_stub_rel}")
    if not _branch_head(repo, branch):
        raise ValueError(f"Archive branch does not exist: {branch}")

    manifest_cache: dict[tuple[str, str, str], dict[str, Any]] = {}

    def _load_verified_manifest(c_oid: str, m_path: str, m_sha: str) -> dict[str, Any]:
        key = (c_oid, m_path, m_sha)
        if key in manifest_cache:
            return manifest_cache[key]
        if not re.fullmatch(r"[0-9a-f]{40}", c_oid) or not m_path or not cas.SHA256_HEX_RE.fullmatch(m_sha):
            raise ValueError(f"Archive stub has invalid commit/manifest metadata in {raw_stub_rel}")
        anc = _git(repo, "merge-base", "--is-ancestor", c_oid, f"refs/heads/{branch}", check=False)
        if anc.returncode != 0:
            raise ValueError(f"Archive stub commit {c_oid[:12]} is not reachable from refs/heads/{branch}")
        m_res = _git(repo, "cat-file", "blob", f"{c_oid}:{m_path}", check=False)
        if m_res.returncode != 0:
            raise ValueError(f"Archive stub manifest missing at {c_oid[:12]}:{m_path}")
        if sha256(m_res.stdout).hexdigest() != m_sha:
            raise ValueError(f"Archive stub manifest SHA-256 mismatch: {m_path}")
        parsed = json.loads(m_res.stdout)
        m_files = parsed.get("files") if isinstance(parsed, dict) else None
        if not isinstance(m_files, dict) or not m_files:
            raise ValueError(f"Invalid or empty archive manifest: {m_path}")
        manifest_cache[key] = m_files
        return m_files

    _load_verified_manifest(commit_oid, manifest_path, expected_manifest_sha)

    verified_files = 0
    verified_bytes = 0
    for sub_rel, rec in sorted(stub["files"].items()):
        if not isinstance(rec, dict):
            raise ValueError(f"Archive stub entry invalid for {sub_rel} in {raw_stub_rel}")
        source_path = rec.get("source_path")
        archive_path = rec.get("archive_path")
        expected_sha = rec.get("sha256")
        expected_bytes = rec.get("bytes")
        expected_oid = rec.get("git_blob_oid")
        if (
            not isinstance(source_path, str)
            or not source_path
            or source_path != f"{expected_dir}/{sub_rel}"
            or not isinstance(archive_path, str)
            or not archive_path
            or not isinstance(expected_sha, str)
            or not cas.SHA256_HEX_RE.fullmatch(expected_sha)
            or not isinstance(expected_bytes, int)
            or isinstance(expected_bytes, bool)
            or expected_bytes < 0
        ):
            raise ValueError(f"Archive stub entry invalid for {sub_rel} in {raw_stub_rel}")

        rec_commit = str(rec.get("commit_oid", commit_oid)).strip()
        rec_mpath = str(rec.get("manifest_path", manifest_path)).strip()
        rec_msha = str(rec.get("manifest_sha256", expected_manifest_sha)).strip()
        manifest_files = _load_verified_manifest(rec_commit, rec_mpath, rec_msha)
        mrec = manifest_files.get(source_path)
        if not isinstance(mrec, dict):
            raise ValueError(f"Archive stub entry {source_path!r} missing from manifest {rec_mpath}")
        if mrec.get("sha256") != expected_sha:
            raise ValueError(f"Archive stub SHA-256 mismatch against manifest: {archive_path}")
        m_bytes = mrec.get("bytes")
        if (
            mrec.get("archive_path") != archive_path
            or not isinstance(m_bytes, int)
            or isinstance(m_bytes, bool)
            or m_bytes != expected_bytes
            or (expected_oid is not None and mrec.get("git_blob_oid") != expected_oid)
        ):
            raise ValueError(f"Archive stub metadata mismatch against manifest for {sub_rel} in {raw_stub_rel}")

        oid_res = _git(repo, "rev-parse", "--verify", "--quiet", f"{rec_commit}:{archive_path}", check=False)
        if oid_res.returncode != 0:
            raise ValueError(f"Archive stub blob missing: {rec_commit[:12]}:{archive_path}")
        actual_oid = oid_res.stdout.decode().strip()
        if expected_oid and actual_oid != expected_oid:
            raise ValueError(f"Archive stub blob oid mismatch: {archive_path}")
        blob_res = _git(repo, "cat-file", "blob", actual_oid, check=False)
        if blob_res.returncode != 0:
            raise ValueError(f"Archive stub blob unreadable: {archive_path}")
        blob = blob_res.stdout
        if len(blob) != expected_bytes or sha256(blob).hexdigest() != expected_sha:
            raise ValueError(f"Archive stub SHA-256 mismatch: {archive_path}")
        verified_files += 1
        verified_bytes += len(blob)

    if verified_files != expected_file_count:
        raise ValueError(
            f"Archive stub file_count mismatch in {raw_stub_rel}: expected {expected_file_count}, got {verified_files}"
        )
    if verified_bytes != expected_total_bytes:
        raise ValueError(
            f"Archive stub total_bytes mismatch in {raw_stub_rel}: expected {expected_total_bytes}, got {verified_bytes}"
        )

    return {
        "verified": True,
        "stub_path": raw_stub_rel.as_posix(),
        "directory": stub_dir,
        "archive_branch": branch,
        "commit_oid": commit_oid,
        "manifest_path": manifest_path,
        "verified_files": verified_files,
        "verified_bytes": verified_bytes,
    }


def verify_all_archive_stubs(root: Path) -> list[dict[str, Any]]:
    """Verify every `archive_stub.json` found under `research/snapshots` and `equity/state`."""
    repo = root.resolve()
    results: list[dict[str, Any]] = []
    for base_rel in ("research/snapshots", "equity/state"):
        base = repo / base_rel
        if not base.is_dir() or base.is_symlink():
            continue
        for stub in sorted(base.rglob(ARCHIVE_STUB_FILENAME)):
            if stub.is_file() and not stub.is_symlink():
                results.append(verify_archive_stub(repo, stub.relative_to(repo)))
    return results


def prune_verified_files(
    root: Path,
    *,
    branch: str = DEFAULT_ARCHIVE_BRANCH,
    manifest_path: str,
    commit_oid: str | None = None,
    emit_stubs: bool = False,
    keep_recent_editions: int = DEFAULT_KEEP_RECENT_EDITIONS,
    age_days: int = DEFAULT_AGE_DAYS,
    reference_time: datetime | None = None,
) -> dict[str, Any]:
    """Delete local working-tree files ONLY AFTER full pinned archive + local SHA-256 parity passes."""
    repo = root.resolve()
    pinned_oid = commit_oid or _branch_head(repo, branch)
    if not pinned_oid:
        raise ValueError(f"Archive branch does not exist: {branch}")

    manifest_res = _git(repo, "cat-file", "blob", f"{pinned_oid}:{manifest_path}", check=False)
    if manifest_res.returncode != 0:
        raise ValueError(f"Manifest not found on {branch} ({pinned_oid[:12]}): {manifest_path}")
    manifest_raw = manifest_res.stdout
    manifest = json.loads(manifest_raw)
    manifest_sha = sha256(manifest_raw).hexdigest()
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError(f"Invalid or empty offload manifest: {manifest_path}")

    if (repo / ".github/workflows/deploy-pages.yml").is_file() and gc.confirmed_archive_tip(repo, branch) != pinned_oid:
        raise ValueError("Refusing to prune a superseded archive batch.")
    with state_write_lock(repo):
        verification = verify_archive_manifest(
            repo,
            branch=branch,
            manifest_path=manifest_path,
            check_local_parity=True,
            commit_oid=pinned_oid,
        )
        validated_targets: list[tuple[str, Path]] = []
        for source_rel in sorted(files):
            target = _safe_in_repo_path(repo, source_rel)
            if not target.is_file():
                raise ValueError(f"Refusing to prune invalid target: {source_rel}")
            validated_targets.append((source_rel, target))

        # Re-evaluate after taking the writer lock. A new citation can appear
        # between the initial dry run and the final parity check.
        allowed = {
            x.rel_path
            for x in audit_repository_bloat(
                repo,
                age_days=age_days,
                reference_time=reference_time,
                keep_recent_editions=keep_recent_editions,
            ).offload_candidates
        }
        for rel, _ in validated_targets:
            if rel not in allowed:
                raise ValueError(f"Not currently eligible for pruning: {rel}")
        removed_paths: list[str] = []
        removed_bytes = 0
        parent_dirs: set[Path] = set()
        for source_rel, target in validated_targets:
            removed_bytes += target.stat().st_size
            removed_paths.append(source_rel)
            parent_dirs.add(target.parent)

        updates: list[tuple[Path, bytes | None]] = [(target, None) for _, target in validated_targets]
        emitted_stubs: list[str] = []
        if emit_stubs:
            grouped: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
            for source_rel in removed_paths:
                stub_dir = _stub_directory_for(source_rel)
                if stub_dir:
                    grouped[stub_dir][source_rel] = files[source_rel]
            for stub_dir, records in sorted(grouped.items()):
                stub_rel = f"{stub_dir}/{ARCHIVE_STUB_FILENAME}"
                stub_abs = _safe_in_repo_path(repo, stub_rel)
                stub_doc = build_archive_stub(
                    stub_dir,
                    branch=branch,
                    commit_oid=pinned_oid,
                    manifest_path=manifest_path,
                    manifest_sha256=manifest_sha,
                    file_records=records,
                )
                if stub_abs.is_file():
                    verify_archive_stub(repo, stub_rel)
                    prior_stub = json.loads(stub_abs.read_bytes())
                    if prior_stub.get("archive_branch") != branch:
                        raise ValueError(
                            f"Cannot merge archive stub across branches: "
                            f"{prior_stub.get('archive_branch')!r} vs {branch!r}"
                        )
                    merged_files: dict[str, dict[str, Any]] = {}
                    for sub_rel, prev_rec in prior_stub["files"].items():
                        carried = dict(prev_rec)
                        prev_commit = carried.get("commit_oid", prior_stub["commit_oid"])
                        prev_mpath = carried.get("manifest_path", prior_stub["manifest_path"])
                        prev_msha = carried.get("manifest_sha256", prior_stub["manifest_sha256"])
                        if (prev_commit, prev_mpath, prev_msha) != (pinned_oid, manifest_path, manifest_sha):
                            carried["commit_oid"] = prev_commit
                            carried["manifest_path"] = prev_mpath
                            carried["manifest_sha256"] = prev_msha
                        merged_files[sub_rel] = carried
                    merged_files.update(stub_doc["files"])
                    ordered_files = {k: merged_files[k] for k in sorted(merged_files)}
                    stub_doc["files"] = ordered_files
                    stub_doc["file_count"] = len(ordered_files)
                    stub_doc["total_bytes"] = sum(int(r["bytes"]) for r in ordered_files.values())
                stub_bytes = (json.dumps(stub_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
                updates.append((stub_abs, stub_bytes))
                emitted_stubs.append(stub_rel)

        install_locked(repo, updates)

        # Remove empty leaf directories inside repo (never removing repo root or top-level dirs)
        for folder in sorted(parent_dirs, key=lambda p: len(p.parts), reverse=True):
            cur = folder
            while (
                cur != repo
                and not cur.is_symlink()
                and cur.is_relative_to(repo)
                and len(cur.relative_to(repo).parts) >= 2
            ):
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent

    return {
        "pruned_files": len(removed_paths),
        "pruned_bytes": removed_bytes,
        "verification": verification,
        "paths": removed_paths,
        "emitted_stubs": emitted_stubs,
    }


def _audit_to_dict(audit: BloatAudit) -> dict[str, Any]:
    return {
        "reference_time_utc": audit.reference_time_utc,
        "age_days": audit.age_days,
        "inventory": {
            "equity_state_files": audit.equity_state_files,
            "equity_state_bytes": audit.equity_state_bytes,
            "equity_state_mib": _mib(audit.equity_state_bytes),
            "research_files": audit.research_files,
            "research_bytes": audit.research_bytes,
            "research_mib": _mib(audit.research_bytes),
            "combined_bytes": audit.total_bytes,
            "combined_mib": _mib(audit.total_bytes),
        },
        "bloat_breakdown": {
            "research_snapshots": {
                "file_count": len(audit.snapshots),
                "bytes": audit.snapshots_bytes,
                "mib": _mib(audit.snapshots_bytes),
            },
            "historical_captures_over_age": {
                "age_days_threshold": audit.age_days,
                "total_dated_captures_scanned": audit.historical_capture_count,
                "oldest_capture_utc": audit.oldest_capture_utc,
                "newest_capture_utc": audit.newest_capture_utc,
                "file_count": len(audit.old_frozen_captures),
                "bytes": audit.old_frozen_bytes,
                "mib": _mib(audit.old_frozen_bytes),
            },
            "unreachable_cas_orphans": {
                "file_count": len(audit.cas_orphans),
                "bytes": audit.cas_orphans_bytes,
                "mib": _mib(audit.cas_orphans_bytes),
            },
            "exact_byte_duplicates": {
                "group_count": audit.exact_duplicate_groups,
                "triple_plus_group_count": audit.exact_duplicate_triple_plus_groups,
                "extra_bytes": audit.exact_duplicate_extra_bytes,
                "extra_mib": _mib(audit.exact_duplicate_extra_bytes),
            },
            "logical_gz_duplicates": {
                "extra_bytes": audit.logical_duplicate_extra_bytes,
                "extra_mib": _mib(audit.logical_duplicate_extra_bytes),
            },
        },
        "offload_plan": {
            "candidate_count": len(audit.offload_candidates),
            "offloadable_bytes": audit.offloadable_bytes,
            "offloadable_mib": _mib(audit.offloadable_bytes),
            "candidates": [
                {
                    "path": c.rel_path,
                    "size_bytes": c.size_bytes,
                    "category": c.category,
                    "captured_at_utc": c.captured_at_utc,
                }
                for c in audit.offload_candidates
            ],
        },
        "top_directories": [
            {"path": rel, "files": cnt, "bytes": sz, "mib": _mib(sz)}
            for rel, cnt, sz in audit.top_directories
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root path")
    parser.add_argument("--branch", default=DEFAULT_ARCHIVE_BRANCH, help="Target orphan archive branch")
    parser.add_argument("--age-days", type=int, default=DEFAULT_AGE_DAYS, help="Age cutoff in days for historical frozen captures")
    parser.add_argument("--keep-recent-editions", type=int, default=DEFAULT_KEEP_RECENT_EDITIONS, help="Number of recent non-superseded sealed editions to keep protected")
    parser.add_argument("--reference-date", default=None, help="Optional UTC reference date YYYY-MM-DD (default: now)")
    parser.add_argument("--dry-run", action="store_true", help="Audit and plan without mutating git refs or files (default)")
    parser.add_argument("--apply", action="store_true", help="Stage offload candidates onto archive branch via git plumbing")
    parser.add_argument("--prune", action="store_true", help="Delete local copies ONLY AFTER archive SHA-256 parity passes (requires --apply)")
    parser.add_argument("--emit-stubs", action="store_true", help="Emit verifiable archive_stub.json files when pruning offloaded snapshot/edition directories")
    parser.add_argument("--verify-only", action="store_true", help="Verify existing offload manifests on the archive branch")
    parser.add_argument("--manifest", default=None, help="Specific manifest path on archive branch for --verify-only")
    parser.add_argument("--paths", nargs="*", default=None, help="Explicit repo-relative file/dir paths to offload")
    parser.add_argument("--no-snapshots", action="store_true", help="Exclude research/snapshots/ from offload plan")
    parser.add_argument("--no-old-frozen", action="store_true", help="Exclude >age-days frozen captures from offload plan")
    parser.add_argument("--no-cas-orphans", action="store_true", help="Exclude unreachable CAS orphans from offload plan")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")
    if args.prune and (not args.apply or not args.manifest or args.verify_only or args.paths is not None):
        parser.error("--prune requires --apply --manifest PATH from a previously published archive")
    if args.verify_only and args.apply:
        parser.error("--verify-only and --apply are mutually exclusive")
    if args.manifest and not (args.verify_only or args.prune):
        parser.error("--manifest requires --verify-only or --prune")
    if args.age_days < 0:
        parser.error("--age-days must be nonnegative")
    if args.keep_recent_editions < 0:
        parser.error("--keep-recent-editions must be nonnegative")

    repo = args.root.resolve()
    try:
        ref_time = None
        if args.reference_date:
            ref_time = datetime.strptime(args.reference_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)

        if args.prune:
            result = prune_verified_files(
                repo,
                branch=args.branch,
                manifest_path=args.manifest,
                emit_stubs=args.emit_stubs,
                keep_recent_editions=args.keep_recent_editions,
                age_days=args.age_days,
                reference_time=ref_time,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.verify_only:
            if args.manifest:
                result = verify_archive_manifest(repo, branch=args.branch, manifest_path=args.manifest)
            else:
                result = {
                    "branch": args.branch,
                    "manifests": verify_all_archive_manifests(repo, branch=args.branch),
                    "stubs": verify_all_archive_stubs(repo),
                }
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"[offload_to_archive_branch] verified branch={args.branch}: {json.dumps(result, ensure_ascii=False)}")
            return 0

        audit = audit_repository_bloat(
            repo,
            age_days=args.age_days,
            reference_time=ref_time,
            include_snapshots=not args.no_snapshots,
            include_old_frozen=not args.no_old_frozen,
            include_cas_orphans=not args.no_cas_orphans,
            explicit_paths=tuple(args.paths or ()),
            keep_recent_editions=args.keep_recent_editions,
        )
        summary = _audit_to_dict(audit)
        summary["mode"] = "apply" if args.apply else "dry-run"
        summary["archive_branch"] = args.branch

        if args.apply:
            if not audit.offload_candidates:
                summary["offload_result"] = {"status": "nothing_to_offload"}
            else:
                staged = stage_offload_to_archive_branch(repo, audit.offload_candidates, branch=args.branch)
                verified = verify_archive_manifest(
                    repo,
                    branch=args.branch,
                    manifest_path=staged["manifest_path"],
                    check_local_parity=True,
                    commit_oid=staged["commit_oid"],
                )
                summary["offload_result"] = staged
                summary["verification"] = verified
    except (OSError, EOFError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"[offload_to_archive_branch] ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    inv = summary["inventory"]
    brk = summary["bloat_breakdown"]
    plan = summary["offload_plan"]
    print(
        f"[offload_to_archive_branch] mode={summary['mode']} branch={args.branch} "
        f"age_cutoff={args.age_days}d"
    )
    print(
        f"  Inventory: equity/state={inv['equity_state_files']} files ({inv['equity_state_mib']:.2f} MiB), "
        f"research={inv['research_files']} files ({inv['research_mib']:.2f} MiB), "
        f"combined={inv['combined_mib']:.2f} MiB"
    )
    print(
        f"  Eligible research/snapshots/: {brk['research_snapshots']['file_count']} files "
        f"({brk['research_snapshots']['mib']:.2f} MiB)"
    )
    hist = brk["historical_captures_over_age"]
    print(
        f"  Eligible historical captures >{args.age_days}d: {hist['file_count']}/{hist['total_dated_captures_scanned']} files "
        f"({hist['mib']:.2f} MiB) [span: {hist['oldest_capture_utc']} .. {hist['newest_capture_utc']}]"
    )
    print(
        f"  Unreachable CAS orphans: {brk['unreachable_cas_orphans']['file_count']} files "
        f"({brk['unreachable_cas_orphans']['mib']:.2f} MiB)"
    )
    dups = brk["exact_byte_duplicates"]
    print(
        f"  Exact byte-identical duplicates: {dups['group_count']} groups "
        f"({dups['triple_plus_group_count']} >=3x), {dups['extra_mib']:.2f} MiB redundant "
        f"(logical incl. .gz: {brk['logical_gz_duplicates']['extra_mib']:.2f} MiB)"
    )
    print(
        f"  Deduplicated offloadable total: {plan['candidate_count']} files "
        f"({plan['offloadable_mib']:.2f} MiB)"
    )
    if args.apply and "offload_result" in summary:
        off = summary["offload_result"]
        print(f"  Staged commit: {off.get('commit_oid')} manifest={off.get('manifest_path')}")
        if "verification" in summary:
            v = summary["verification"]
            print(f"  SHA-256 parity verified: {v['verified_files']} files ({_mib(v['verified_bytes']):.2f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

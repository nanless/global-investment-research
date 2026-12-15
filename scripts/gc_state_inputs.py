#!/usr/bin/env python3
"""Conservative transitive SHA-256 garbage collector for equity/state CAS stores.

Safely prunes unreferenced content-addressed input snapshots while strictly preserving:
  1. Every SHA-256 transitively referenced by any root file (state JSONs, edition_research
     evidence manifests, challenger_trials, forward_trials, non_equity_fund_trials,
     frozen_research/editions, latest.json pointers, reports, scripts, and tests).
  2. Every chronological snapshot in directory-scanned observation stores
     (`non_equity_funds`, `non_equity_commodities`) captured after the earliest
     registered forward trial/registration window, so historical settlement replays
     never lose an eligible observation.

Default mode is --dry-run. Pass --apply --verify-archive-branch BRANCH to
delete verified unreachable orphans atomically under `scripts.state_transaction.state_write_lock`.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import gzip
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

try:
    from .gir_core.cas import checked_object_bytes, object_digest
    from .state_transaction import install_locked, state_read_lock, state_write_lock
except ImportError:  # pragma: no cover - direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gir_core.cas import checked_object_bytes, object_digest
    from state_transaction import install_locked, state_read_lock, state_write_lock

REPO_ROOT = Path(__file__).resolve().parent.parent
SHA256_RE = re.compile(r"\b[0-9a-f]{64}\b")

# Pure content-addressed lookup stores (never directory-globbed for time-series replay).
PURE_CAS_DIRS: tuple[str, ...] = (
    "equity/state/stock_accuracy_inputs",
    "equity/state/stock_challenger_inputs",
    "equity/state/market_accuracy_audit_inputs",
    "equity/state/market_challenger_inputs",
    "equity/state/forecast_research_inputs",
    "equity/state/sector_challenger_inputs",
    "equity/state/sector_challenger_history_inputs",
    "equity/state/equity_funding_inputs",
    "equity/state/frozen_research/objects",
    "equity/state/forward_trials/inputs",
)

# read_packet(known_at=...) selects any historical credit vintage, without a
# lower bound from a registered trial. All dates must remain available.
FULL_HISTORY_STORES = ("equity/state/non_equity_credit",)

# Chronological stores whose top-level SHA files are globbed during trial settlement.
# Key -> (store_rel_dir, trial_glob_pattern, timestamp_field_in_trial)
CHRONOLOGICAL_STORES: tuple[tuple[str, str, str], ...] = (
    (
        "equity/state/non_equity_funds",
        "equity/state/non_equity_fund_trials/registrations/*/*.json",
        "registered_at",
    ),
    (
        "equity/state/non_equity_commodities",
        "equity/state/non_equity_commodities/trials/*.json",
        "issued_at",
    ),
)

SCAN_EXTENSIONS: frozenset[str] = frozenset(
    {".json", ".jsonl", ".md", ".py", ".txt", ".sha256", ".yaml", ".yml"}
)
SKIP_TOP_DIRS: frozenset[str] = frozenset({".git", "_site", ".venv", "__pycache__"})
_STRIPPED_GIT_ENV_VARS: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
)


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _STRIPPED_GIT_ENV_VARS}


@dataclass(frozen=True)
class OrphanCandidate:
    path: Path
    rel_path: str
    store: str
    size_bytes: int


@dataclass(frozen=True)
class DuplicateBundle:
    sha256: str
    size_bytes: int
    paths: tuple[str, ...]
    extra_bytes: int
    logical: bool = False


@dataclass(frozen=True)
class GCPlan:
    scanned_cas_files: int
    reachable_shas: int
    protected_chronological: int
    orphans: tuple[OrphanCandidate, ...]
    retention_paths: dict[str, tuple[str, ...]]
    duplicates: tuple[DuplicateBundle, ...] = ()
    archive_branch: str | None = None
    archive_verified: dict[str, str] = field(default_factory=dict)
    archive_unverified_orphans: tuple[OrphanCandidate, ...] = ()

    @property
    def total_orphan_bytes(self) -> int:
        return sum(item.size_bytes for item in self.orphans)

    @property
    def total_duplicate_extra_bytes(self) -> int:
        return sum(bundle.extra_bytes for bundle in self.duplicates)


def _iter_cas_files(root: Path, rel_dir: str, *, recursive: bool) -> list[Path]:
    folder = root / rel_dir
    if not folder.is_dir():
        return []
    iterator = folder.rglob("*") if recursive else folder.iterdir()
    return sorted(
        p for p in iterator if p.is_file() and object_digest(p)
    )


def _parse_iso(ts: object) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        dt = datetime.fromisoformat(ts.strip())
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _earliest_trial_cutoff(root: Path, glob_pattern: str, field: str) -> datetime | None:
    cutoffs: list[datetime] = []
    for path in sorted(root.glob(glob_pattern)):
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, ValueError):
            # Conservative: if a trial file is unreadable, do not prune chronological store.
            return datetime.min.replace(tzinfo=datetime.now().astimezone().tzinfo)
        dt = _parse_iso(payload.get(field)) if isinstance(payload, dict) else None
        if dt is None:
            return None
        cutoffs.append(dt)
    return min(cutoffs) if cutoffs else None


def _snapshot_captured_at(path: Path) -> datetime | None:
    try:
        payload = json.loads(checked_object_bytes(path))
    except (OSError, ValueError):
        return None
    return _parse_iso(payload.get("captured_at"))


def detect_duplicate_bundles(
    root: Path = REPO_ROOT,
    *,
    scan_dirs: tuple[str, ...] = ("equity/state", "research"),
    logical: bool = False,
) -> tuple[DuplicateBundle, ...]:
    """Detect exact byte-identical (or logical gzip-normalized) duplicate input bundles."""
    repo = root.resolve()
    grouped: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for rel_dir in scan_dirs:
        base = repo / rel_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(repo)
            if any(part in SKIP_TOP_DIRS or part == "__pycache__" for part in rel.parts):
                continue
            raw = path.read_bytes()
            disk_size = len(raw)
            content = raw
            if logical and path.name.endswith(".gz"):
                try:
                    content = gzip.decompress(raw)
                except (OSError, EOFError, ValueError):
                    content = raw
            digest = sha256(content).hexdigest()
            grouped[digest].append((rel.as_posix(), disk_size))

    bundles: list[DuplicateBundle] = []
    for digest, items in grouped.items():
        if len(items) < 2:
            continue
        items_sorted = sorted(items, key=lambda x: x[0])
        total_disk = sum(sz for _, sz in items_sorted)
        min_disk = min(sz for _, sz in items_sorted)
        extra = total_disk - min_disk
        bundles.append(
            DuplicateBundle(
                sha256=digest,
                size_bytes=items_sorted[0][1],
                paths=tuple(rel for rel, _ in items_sorted),
                extra_bytes=extra,
                logical=logical,
            )
        )
    bundles.sort(key=lambda b: (-b.extra_bytes, -len(b.paths), b.sha256))
    return tuple(bundles)


def verify_orphans_on_archive_branch(
    root: Path,
    orphans: tuple[OrphanCandidate, ...],
    archive_branch: str,
) -> tuple[dict[str, str], tuple[OrphanCandidate, ...]]:
    """Verify every candidate orphan has an exact SHA-256-matched blob on `archive_branch`."""
    repo = root.resolve()
    git_env = _clean_git_env()
    ref_check = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{archive_branch}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
        env=git_env,
    )
    if ref_check.returncode != 0:
        raise ValueError(f"Archive branch does not exist or is not a commit: {archive_branch}")
    archive_commit = ref_check.stdout.strip()

    tree_out = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", archive_commit],
        env=git_env,
    )
    by_path: dict[str, str] = {}
    by_cas_sha: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for raw_entry in tree_out.split(b"\0"):
        if not raw_entry or b"\t" not in raw_entry:
            continue
        meta_bytes, path_bytes = raw_entry.split(b"\t", 1)
        parts = meta_bytes.decode("ascii").split()
        if len(parts) < 3 or parts[1] != "blob":
            continue
        arch_path = path_bytes.decode("utf-8")
        oid = parts[2]
        by_path[arch_path] = oid
        cas_sha = object_digest(Path(arch_path))
        if cas_sha:
            by_cas_sha[cas_sha].append((arch_path, oid))

    verified: dict[str, str] = {}
    unverified: list[OrphanCandidate] = []
    for item in orphans:
        raw_disk = item.path.read_bytes()
        disk_sha = sha256(raw_disk).hexdigest()
        cas_sha = object_digest(item.path)

        candidates: list[tuple[str, str]] = []
        if item.rel_path in by_path:
            candidates.append((item.rel_path, by_path[item.rel_path]))
        for arch_path, oid in by_path.items():
            if arch_path.endswith("/" + item.rel_path) and arch_path.startswith("offloads/"):
                candidates.append((arch_path, oid))
        if cas_sha:
            candidates.extend(by_cas_sha.get(cas_sha, ()))

        matched_path: str | None = None
        seen_oids: set[str] = set()
        for arch_path, oid in candidates:
            if oid in seen_oids:
                continue
            seen_oids.add(oid)
            blob_res = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "blob", oid],
                capture_output=True,
                check=False,
                env=git_env,
            )
            if blob_res.returncode != 0:
                continue
            blob = blob_res.stdout
            if sha256(blob).hexdigest() == disk_sha:
                matched_path = arch_path
                break
            if cas_sha:
                try:
                    unpacked = gzip.decompress(blob) if arch_path.endswith(".json.gz") else blob
                except (OSError, EOFError, ValueError):
                    continue
                if sha256(unpacked).hexdigest() == cas_sha:
                    matched_path = arch_path
                    break

        if matched_path is not None:
            verified[item.rel_path] = matched_path
        else:
            unverified.append(item)

    return verified, tuple(unverified)


def build_gc_plan(
    root: Path = REPO_ROOT,
    *,
    verify_archive_branch: str | None = None,
    detect_duplicates: bool = True,
) -> GCPlan:
    """Compute unreachable CAS orphan files via conservative transitive SHA-256 closure."""
    repo = root.resolve()
    cas_by_sha: dict[str, list[Path]] = {}
    cas_store_by_path: dict[Path, str] = {}

    for rel_dir in (*PURE_CAS_DIRS, *FULL_HISTORY_STORES):
        recursive = rel_dir.endswith("/objects")
        for path in _iter_cas_files(repo, rel_dir, recursive=recursive):
            if path.is_symlink():
                raise ValueError(f"CAS object may not be a symbolic link: {path}")
            resolved = path.resolve()
            cas_by_sha.setdefault(object_digest(path), []).append(resolved)
            cas_store_by_path[resolved] = rel_dir

    chronological_cutoffs: dict[str, datetime | None] = dict.fromkeys(FULL_HISTORY_STORES)
    for rel_dir, trial_glob, field in CHRONOLOGICAL_STORES:
        chronological_cutoffs[rel_dir] = _earliest_trial_cutoff(repo, trial_glob, field)
        for path in _iter_cas_files(repo, rel_dir, recursive=False):
            if path.is_symlink():
                raise ValueError(f"CAS object may not be a symbolic link: {path}")
            resolved = path.resolve()
            cas_by_sha.setdefault(object_digest(path), []).append(resolved)
            cas_store_by_path[resolved] = rel_dir

    cas_paths = set(cas_store_by_path)
    root_refs: set[str] = set()
    retention_paths = {}
    cas_edges: dict[Path, set[str]] = {}

    protected_chronological = 0
    def files_to_scan():
        for directory, names, basenames in os.walk(repo, followlinks=False):
            parent = Path(directory)
            names[:] = [name for name in names if name not in SKIP_TOP_DIRS
                        and parent / name != repo / "research/source-archive"]
            for name in basenames:
                candidate = parent / name
                if candidate.is_file() and not candidate.is_symlink():
                    yield candidate

    for path in files_to_scan():
        rel = path.relative_to(repo)
        resolved = path.resolve()
        is_cas = resolved in cas_paths
        if not is_cas and path.suffix not in SCAN_EXTENSIONS and not path.name.endswith(".json.gz"):
            continue
        if is_cas:
            raw = checked_object_bytes(path)
            if cas_store_by_path[resolved].endswith("/objects"):
                # Seals hash the original file bytes. The CAS extension only describes
                # the outer envelope. An original may itself be gzip, JSONL or prose.
                if raw.startswith(b"\x1f\x8b"):
                    raw = gzip.decompress(raw)
                try:
                    text = raw.decode("utf-8")
                    json.loads(text)
                except ValueError:
                    # Unknown originals must survive, including any SHA references
                    # embedded in a binary/text export. Never weaken canonical stores.
                    digest = object_digest(path)
                    root_refs.add(digest)
                    retention_paths[digest] = (f"retained non-JSON original: {rel.as_posix()}",)
                    text = raw.decode("latin-1")
            else:
                if path.name.endswith((".json", ".json.gz")):
                    json.loads(raw)
                text = raw.decode("utf-8")
        elif path.name.endswith(".json.gz"):
            text = gzip.decompress(path.read_bytes()).decode("utf-8")
            json.loads(text)
        else:
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".jsonl":
                for line in text.splitlines():
                    if line.strip():
                        json.loads(line)
        found = set(SHA256_RE.findall(text))
        if is_cas:
            sha = object_digest(path)
            found.discard(sha)
            cas_edges[resolved] = found
            store = cas_store_by_path[resolved]
            if store in chronological_cutoffs and sha not in root_refs:
                captured = _snapshot_captured_at(path)
                cutoff = chronological_cutoffs[store]
                if cutoff is None or captured is None or captured >= cutoff:
                    root_refs.add(sha)
                    retention_paths[sha] = (f"trial window: {rel.as_posix()}",)
                    protected_chronological += 1
        else:
            root_refs.update(found)
            for sha in found.intersection(cas_by_sha):
                retention_paths.setdefault(sha, (rel.as_posix(),))

    reachable: set[str] = set(root_refs)
    queue = list(root_refs)
    while queue:
        digest = queue.pop()
        for target in cas_by_sha.get(digest, ()):
            for child in cas_edges.get(target, ()):
                if child not in reachable:
                    reachable.add(child)
                    if child in cas_by_sha:
                        retention_paths[child] = (*retention_paths[digest], target.relative_to(repo).as_posix())
                    queue.append(child)

    orphans: list[OrphanCandidate] = []
    for resolved, store in sorted(cas_store_by_path.items()):
        if object_digest(resolved) in reachable:
            continue
        rel_path = resolved.relative_to(repo).as_posix()
        orphans.append(
            OrphanCandidate(
                path=resolved,
                rel_path=rel_path,
                store=store,
                size_bytes=resolved.stat().st_size,
            )
        )

    orphan_tuple = tuple(orphans)
    duplicates = detect_duplicate_bundles(repo) if detect_duplicates else ()
    archive_verified: dict[str, str] = {}
    archive_unverified: tuple[OrphanCandidate, ...] = ()
    if verify_archive_branch:
        archive_verified, archive_unverified = verify_orphans_on_archive_branch(
            repo, orphan_tuple, verify_archive_branch
        )

    return GCPlan(
        scanned_cas_files=len(cas_paths),
        reachable_shas=len(reachable),
        protected_chronological=protected_chronological,
        orphans=orphan_tuple,
        retention_paths=retention_paths,
        duplicates=duplicates,
        archive_branch=verify_archive_branch,
        archive_verified=archive_verified,
        archive_unverified_orphans=archive_unverified,
    )


def confirmed_archive_tip(root: Path, branch: str) -> str:
    """Require a pinned, independently recoverable archive before deleting files."""
    env = _clean_git_env()
    env.update(GIT_TERMINAL_PROMPT="0")
    ref = f"refs/heads/{branch}"
    local = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", ref],
                           env=env, capture_output=True, timeout=15, text=True)
    if local.returncode:
        raise ValueError(f"No local archive branch {branch}")
    tip = local.stdout.strip()
    if not re.fullmatch(r"[a-f0-9]{40}", tip):
        raise ValueError("Invalid archive commit")
    remote = subprocess.run(["git", "-C", str(root), "ls-remote", "--exit-code", "--refs", "origin", ref],
                            env=env, capture_output=True, timeout=30, text=True)
    if remote.returncode or remote.stdout.strip() != f"{tip}\t{ref}":
        raise ValueError(f"Archive {branch} is not confirmed on origin at {tip}. No files deleted.")
    return tip


def apply_gc_plan(root: Path = REPO_ROOT, *, verify_archive_branch: str | None = None) -> GCPlan:
    """Atomically delete all unreachable CAS orphans under state_write_lock."""
    repo = root.resolve()
    if (repo / ".github/workflows/deploy-pages.yml").is_file():
        if not verify_archive_branch:
            raise ValueError("A published archive is required for garbage collection.")
        verify_archive_branch = confirmed_archive_tip(repo, verify_archive_branch)
    with state_write_lock(repo):
        plan = build_gc_plan(repo, verify_archive_branch=verify_archive_branch)
        if verify_archive_branch and plan.archive_unverified_orphans:
            sample = ", ".join(item.rel_path for item in plan.archive_unverified_orphans[:5])
            raise ValueError(
                f"Refusing to prune {len(plan.archive_unverified_orphans)} unarchived orphan(s) "
                f"not verified on {verify_archive_branch}: {sample}. "
                f"Run scripts/offload_to_archive_branch.py --apply first."
            )
        if plan.orphans:
            writes = [(item.path, None) for item in plan.orphans]
            install_locked(repo, writes)
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Conservative SHA-256 reachability GC and duplicate detector for equity/state CAS input stores."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (default: repo containing this script).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete unreachable orphan files atomically under state_write_lock.",
    )
    parser.add_argument(
        "--verify-archive-branch",
        metavar="BRANCH",
        default=None,
        help="Verify every historical orphan exists with matching SHA-256 on git branch (e.g. archive/editions) before pruning.",
    )
    parser.add_argument(
        "--no-duplicates",
        action="store_true",
        help="Skip scanning equity/state and research for exact byte-identical duplicate bundles.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON summary.",
    )
    parser.add_argument("--explain", metavar="SHA256", help="Show the root and reference path retaining an object.")
    args = parser.parse_args(argv)
    if args.explain and (args.apply or not SHA256_RE.fullmatch(args.explain)):
        parser.error("--explain requires a SHA-256 digest in dry-run mode")
    repo = args.root.resolve()
    if args.apply and not args.verify_archive_branch:
        parser.error("--apply requires --verify-archive-branch with a verified archive revision")

    try:
        if args.apply:
            plan = apply_gc_plan(repo, verify_archive_branch=args.verify_archive_branch)
            mode = "applied"
        else:
            with state_read_lock(repo):
                plan = build_gc_plan(
                    repo,
                    verify_archive_branch=args.verify_archive_branch,
                    detect_duplicates=not args.no_duplicates,
                )
            mode = "dry-run"
    except (OSError, EOFError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[gc_state_inputs] ERROR: {exc}", file=sys.stderr)
        return 1

    if args.explain:
        print(json.dumps({"sha256": args.explain, "retained_via": plan.retention_paths.get(args.explain),
                          "orphan": any(object_digest(item.path) == args.explain for item in plan.orphans)}, ensure_ascii=False))
        return 0

    if args.json:
        payload = {
            "mode": mode,
            "scanned_cas_files": plan.scanned_cas_files,
            "reachable_shas": plan.reachable_shas,
            "protected_chronological": plan.protected_chronological,
            "orphan_count": len(plan.orphans),
            "total_orphan_bytes": plan.total_orphan_bytes,
            "orphans": [
                {
                    "path": item.rel_path,
                    "store": item.store,
                    "size_bytes": item.size_bytes,
                    **(
                        {"archived_on_branch": item.rel_path in plan.archive_verified,
                         "archive_path": plan.archive_verified.get(item.rel_path)}
                        if plan.archive_branch else {}
                    ),
                }
                for item in plan.orphans
            ],
            "duplicate_group_count": len(plan.duplicates),
            "total_duplicate_extra_bytes": plan.total_duplicate_extra_bytes,
            "duplicate_bundles": [
                {
                    "sha256": b.sha256,
                    "count": len(b.paths),
                    "size_bytes": b.size_bytes,
                    "extra_bytes": b.extra_bytes,
                    "paths": list(b.paths),
                }
                for b in plan.duplicates
            ],
        }
        if plan.archive_branch:
            payload.update(
                {
                    "archive_branch": plan.archive_branch,
                    "archive_verified_count": len(plan.archive_verified),
                    "archive_unverified_count": len(plan.archive_unverified_orphans),
                    "archive_unverified_orphans": [item.rel_path for item in plan.archive_unverified_orphans],
                }
            )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(
        f"[gc_state_inputs] mode={mode} scanned={plan.scanned_cas_files} "
        f"protected_chronological={plan.protected_chronological} "
        f"orphans={len(plan.orphans)} ({plan.total_orphan_bytes / (1024 * 1024):.2f} MiB) "
        f"duplicates={len(plan.duplicates)} groups ({plan.total_duplicate_extra_bytes / (1024 * 1024):.2f} MiB extra)"
    )
    if plan.archive_branch:
        print(
            f"[gc_state_inputs] archive_branch={plan.archive_branch} "
            f"verified_orphans={len(plan.archive_verified)}/{len(plan.orphans)} "
            f"unverified={len(plan.archive_unverified_orphans)}"
        )
    for item in plan.orphans:
        arch_tag = ""
        if plan.archive_branch:
            arch_tag = " [archived]" if item.rel_path in plan.archive_verified else " [UNARCHIVED]"
        print(f"  - {item.rel_path} ({item.size_bytes / 1024:.1f} KiB){arch_tag}")
    if plan.duplicates:
        triple_count = sum(1 for b in plan.duplicates if len(b.paths) >= 3)
        print(
            f"[gc_state_inputs] exact byte-identical duplicate bundles: {len(plan.duplicates)} groups "
            f"({triple_count} groups >=3x), {plan.total_duplicate_extra_bytes / (1024 * 1024):.2f} MiB redundant"
        )
        for bundle in plan.duplicates[:10]:
            print(
                f"  * {len(bundle.paths)}x {bundle.size_bytes / 1024:.1f} KiB "
                f"(extra {bundle.extra_bytes / 1024:.1f} KiB) {bundle.sha256[:12]}: "
                + ", ".join(bundle.paths)
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

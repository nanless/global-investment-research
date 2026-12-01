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

Default mode is --dry-run. Pass --apply to delete unreachable orphans atomically
under `scripts.state_transaction.state_write_lock`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sys

try:
    from .state_transaction import install_locked, state_read_lock, state_write_lock
except ImportError:  # pragma: no cover - direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from state_transaction import install_locked, state_read_lock, state_write_lock

REPO_ROOT = Path(__file__).resolve().parent.parent
SHA256_RE = re.compile(r"\b[0-9a-f]{64}\b")
SHA256_FULL_RE = re.compile(r"^[0-9a-f]{64}$")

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
    "equity/state/non_equity_credit",
    "equity/state/frozen_research/objects",
    "equity/state/forward_trials/inputs",
)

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
    {".json", ".md", ".py", ".txt", ".sha256", ".yaml", ".yml"}
)
SKIP_TOP_DIRS: frozenset[str] = frozenset({".git", "_site", ".venv", "__pycache__"})


@dataclass(frozen=True)
class OrphanCandidate:
    path: Path
    rel_path: str
    store: str
    size_bytes: int


@dataclass(frozen=True)
class GCPlan:
    scanned_cas_files: int
    reachable_shas: int
    protected_chronological: int
    orphans: tuple[OrphanCandidate, ...]

    @property
    def total_orphan_bytes(self) -> int:
        return sum(item.size_bytes for item in self.orphans)


def _iter_cas_files(root: Path, rel_dir: str, *, recursive: bool) -> list[Path]:
    folder = root / rel_dir
    if not folder.is_dir():
        return []
    iterator = folder.rglob("*") if recursive else folder.iterdir()
    return sorted(
        p for p in iterator if p.is_file() and SHA256_FULL_RE.match(p.stem)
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
        dt = _parse_iso(payload.get(field))
        if dt is not None:
            cutoffs.append(dt)
    return min(cutoffs) if cutoffs else None


def _snapshot_captured_at(path: Path) -> datetime | None:
    try:
        payload = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return _parse_iso(payload.get("captured_at"))


def build_gc_plan(root: Path = REPO_ROOT) -> GCPlan:
    """Compute unreachable CAS orphan files via conservative transitive SHA-256 closure."""
    repo = root.resolve()
    cas_by_sha: dict[str, list[Path]] = {}
    cas_store_by_path: dict[Path, str] = {}

    for rel_dir in PURE_CAS_DIRS:
        recursive = rel_dir.endswith("/objects")
        for path in _iter_cas_files(repo, rel_dir, recursive=recursive):
            resolved = path.resolve()
            cas_by_sha.setdefault(path.stem, []).append(resolved)
            cas_store_by_path[resolved] = rel_dir

    chronological_cutoffs: dict[str, datetime | None] = {}
    for rel_dir, trial_glob, field in CHRONOLOGICAL_STORES:
        chronological_cutoffs[rel_dir] = _earliest_trial_cutoff(repo, trial_glob, field)
        for path in _iter_cas_files(repo, rel_dir, recursive=False):
            resolved = path.resolve()
            cas_by_sha.setdefault(path.stem, []).append(resolved)
            cas_store_by_path[resolved] = rel_dir

    cas_paths = set(cas_store_by_path)
    root_refs: set[str] = set()
    cas_edges: dict[Path, set[str]] = {}

    for path in repo.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(repo)
        parts = rel.parts
        if not parts or parts[0] in SKIP_TOP_DIRS or "__pycache__" in parts:
            continue
        if parts[:2] == ("research", "source-archive"):
            continue
        if path.suffix not in SCAN_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        found = set(SHA256_RE.findall(text))
        resolved = path.resolve()
        if resolved in cas_paths:
            found.discard(path.stem)
            cas_edges[resolved] = found
        else:
            root_refs.update(found)

    reachable: set[str] = set(root_refs)
    queue = list(root_refs)
    while queue:
        digest = queue.pop()
        for target in cas_by_sha.get(digest, ()):
            for child in cas_edges.get(target, ()):
                if child not in reachable:
                    reachable.add(child)
                    queue.append(child)

    orphans: list[OrphanCandidate] = []
    protected_chronological = 0
    for resolved, store in sorted(cas_store_by_path.items()):
        if resolved.stem in reachable:
            continue
        if store in chronological_cutoffs:
            cutoff = chronological_cutoffs[store]
            captured = _snapshot_captured_at(resolved)
            # Protect if no trial cutoff exists (keep conservatively unless superseded by
            # a trial window), timestamp unreadable, or captured at/after earliest trial.
            if cutoff is None or captured is None or captured >= cutoff:
                protected_chronological += 1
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

    return GCPlan(
        scanned_cas_files=len(cas_paths),
        reachable_shas=len(reachable),
        protected_chronological=protected_chronological,
        orphans=tuple(orphans),
    )


def apply_gc_plan(root: Path = REPO_ROOT) -> GCPlan:
    """Atomically delete all unreachable CAS orphans under state_write_lock."""
    repo = root.resolve()
    with state_write_lock(repo):
        plan = build_gc_plan(repo)
        if plan.orphans:
            writes = [(item.path, None) for item in plan.orphans]
            install_locked(repo, writes)
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Conservative SHA-256 reachability GC for equity/state CAS input stores."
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
        "--json",
        action="store_true",
        help="Emit machine-readable JSON summary.",
    )
    args = parser.parse_args(argv)
    repo = args.root.resolve()

    if args.apply:
        plan = apply_gc_plan(repo)
        mode = "applied"
    else:
        with state_read_lock(repo):
            plan = build_gc_plan(repo)
        mode = "dry-run"

    if args.json:
        print(
            json.dumps(
                {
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
                        }
                        for item in plan.orphans
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(
        f"[gc_state_inputs] mode={mode} scanned={plan.scanned_cas_files} "
        f"protected_chronological={plan.protected_chronological} "
        f"orphans={len(plan.orphans)} ({plan.total_orphan_bytes / (1024 * 1024):.2f} MiB)"
    )
    for item in plan.orphans:
        print(f"  - {item.rel_path} ({item.size_bytes / 1024:.1f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

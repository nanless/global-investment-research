#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic Longest-Processing-Time-first (LPT) test shard planner.

Uses recorded module durations from ``tests/test_timings.json`` with a
deterministic LOC/keyword fallback for newly added test files not yet present
in the manifest. 100% Python standard library.

Usage:
  python3 scripts/shard_tests.py --shard 0 --total 4 --manifest tests/test_timings.json
  python3 scripts/shard_tests.py --verify-partition --total 4 --manifest tests/test_timings.json
  python3 scripts/shard_tests.py --run-timed --total 4 --manifest tests/test_timings.json
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TESTS_DIR = REPO_ROOT / "tests"
DEFAULT_MANIFEST = DEFAULT_TESTS_DIR / "test_timings.json"

# Deterministic keyword weight modifiers applied only when a test module is
# absent from the timings manifest. Order is fixed so fallback weights are
# stable across runs and platforms.
_FALLBACK_KEYWORD_RULES: tuple[tuple[tuple[str, ...], float, float], ...] = (
    (("panoramic", "replay"), 2.4, 4.0),
    (("site_upgrades", "dual_persona", "calculators_and_pwa", "portal_upgrades", "site_freshness"), 2.1, 4.5),
    (("pipeline", "patch_state_dbs", "workflow", "publishing"), 1.9, 3.0),
    (("challenger", "research", "audit", "seal_recovery", "observations"), 1.5, 1.5),
    (("kline", "monitor", "notify", "event_claim"), 1.3, 1.0),
)


def discover_test_files(tests_dir: Path = DEFAULT_TESTS_DIR, repo_root: Path = REPO_ROOT) -> list[str]:
    """Return sorted POSIX paths (relative to repo_root when possible) of all tests/**/test_*.py."""
    base = tests_dir.resolve()
    root = repo_root.resolve()
    if not base.is_dir():
        raise FileNotFoundError(f"Tests directory not found: {base}")
    found: list[str] = []
    for path in sorted(base.rglob("test_*.py")):
        if not path.is_file():
            continue
        resolved = path.resolve()
        try:
            rel = resolved.relative_to(root).as_posix()
        except ValueError:
            rel = resolved.as_posix()
        found.append(rel)
    return sorted(found)


def load_timings_manifest(manifest_path: Path | None) -> dict[str, float]:
    """Load positive finite per-module timing weights from a JSON manifest."""
    if manifest_path is None or not manifest_path.is_file():
        return {}
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("timings"), dict):
        table = raw["timings"]
    elif isinstance(raw, dict):
        table = raw
    else:
        raise ValueError(f"Invalid timings manifest format in {manifest_path}")
    out: dict[str, float] = {}
    for key, value in table.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        val = float(value)
        if math.isfinite(val) and val > 0.0:
            out[key.replace("\\", "/")] = round(val, 4)
    return out


def estimate_fallback_weight(rel_path: str, repo_root: Path = REPO_ROOT) -> float:
    """Deterministic LOC + keyword fallback weight (in seconds) for unseen test files."""
    normalized = rel_path.replace("\\", "/")
    candidate = Path(normalized)
    if not candidate.is_absolute():
        candidate = repo_root / normalized
    loc = 80
    if candidate.is_file():
        try:
            loc = max(1, len(candidate.read_text(encoding="utf-8", errors="ignore").splitlines()))
        except OSError:
            loc = 80
    weight = max(0.25, loc * 0.008)
    lower_name = Path(normalized).name.lower()
    for tokens, mult, bonus in _FALLBACK_KEYWORD_RULES:
        if any(tok in lower_name for tok in tokens):
            weight = weight * mult + bonus
            break
    return round(max(0.1, weight), 3)


def resolve_weights(
    files: Sequence[str],
    timings: Mapping[str, float] | None = None,
    *,
    repo_root: Path = REPO_ROOT,
) -> dict[str, float]:
    """Resolve positive finite weights for all files using manifest + fallback."""
    known = timings or {}
    weights: dict[str, float] = {}
    for raw in files:
        norm = raw.replace("\\", "/")
        val = known.get(norm)
        if val is not None and not isinstance(val, bool) and math.isfinite(float(val)) and float(val) > 0.0:
            weights[norm] = round(float(val), 4)
        else:
            weights[norm] = estimate_fallback_weight(norm, repo_root=repo_root)
    return weights


def assign_shards(
    files: Sequence[str],
    total: int,
    timings: Mapping[str, float] | None = None,
    *,
    repo_root: Path = REPO_ROOT,
) -> tuple[list[list[str]], dict[str, float]]:
    """Deterministically pack test files into ``total`` shards via LPT bin packing.

    Returns ``(buckets, weights)`` where each bucket is alphabetically sorted.
    """
    if isinstance(total, bool) or not isinstance(total, int) or total < 1:
        raise ValueError(f"--total must be a positive integer, got {total!r}")

    unique_files = sorted({f.replace("\\", "/") for f in files})
    weights = resolve_weights(unique_files, timings, repo_root=repo_root)
    ordered = sorted(unique_files, key=lambda path: (-weights[path], path))

    loads = [0.0] * total
    buckets: list[list[str]] = [[] for _ in range(total)]
    for path in ordered:
        idx = min(range(total), key=lambda i: (loads[i], len(buckets[i]), i))
        buckets[idx].append(path)
        loads[idx] += weights[path]

    for bucket in buckets:
        bucket.sort()
    return buckets, weights


def compute_balance(buckets: Sequence[Sequence[str]], weights: Mapping[str, float]) -> dict[str, Any]:
    """Compute per-shard loads and max/mean balance ratio."""
    shard_loads = [round(sum(float(weights[f]) for f in bucket), 4) for bucket in buckets]
    shard_counts = [len(bucket) for bucket in buckets]
    total_weight = round(sum(shard_loads), 4)
    mean_load = (total_weight / len(buckets)) if buckets else 0.0
    max_load = max(shard_loads) if shard_loads else 0.0
    min_load = min(shard_loads) if shard_loads else 0.0
    ratio = (max_load / mean_load) if mean_load > 0.0 else 1.0
    return {
        "total_shards": len(buckets),
        "total_files": sum(shard_counts),
        "shard_counts": shard_counts,
        "shard_loads": shard_loads,
        "total_weight": total_weight,
        "mean_load": round(mean_load, 4),
        "max_load": round(max_load, 4),
        "min_load": round(min_load, 4),
        "max_to_mean_ratio": round(ratio, 4),
    }


def verify_partition(
    files: Sequence[str],
    total: int,
    timings: Mapping[str, float] | None = None,
    *,
    repo_root: Path = REPO_ROOT,
    max_ratio: float = 1.15,
) -> tuple[bool, dict[str, Any]]:
    """Verify partition completeness, disjointness, determinism, and load balance."""
    expected = sorted({f.replace("\\", "/") for f in files})
    buckets_a, weights_a = assign_shards(expected, total, timings, repo_root=repo_root)
    buckets_b, _ = assign_shards(list(reversed(expected)), total, timings, repo_root=repo_root)

    flattened = [item for bucket in buckets_a for item in bucket]
    missing = sorted(set(expected) - set(flattened))
    extra = sorted(set(flattened) - set(expected))
    duplicates = sorted({item for item in flattened if flattened.count(item) > 1})
    deterministic = buckets_a == buckets_b
    empty_shards = [i for i, b in enumerate(buckets_a) if not b] if len(expected) >= total else []
    stats = compute_balance(buckets_a, weights_a)
    manifest_keys = set(timings or {})
    fallback_files = sorted(f for f in expected if f not in manifest_keys)

    errors: list[str] = []
    if missing:
        errors.append(f"missing files from partition: {missing[:5]}")
    if extra:
        errors.append(f"unexpected files in partition: {extra[:5]}")
    if duplicates:
        errors.append(f"duplicate files across shards: {duplicates[:5]}")
    if not deterministic:
        errors.append("non-deterministic LPT shard assignment")
    if empty_shards:
        errors.append(f"empty shard(s) despite sufficient files: {empty_shards}")
    if stats["max_to_mean_ratio"] > max_ratio:
        errors.append(
            f"load imbalance: max/mean={stats['max_to_mean_ratio']:.4f} exceeds limit {max_ratio:.4f}"
        )

    report = {
        "ok": not errors,
        "errors": errors,
        "max_ratio_limit": max_ratio,
        "manifest_coverage": f"{len(expected) - len(fallback_files)}/{len(expected)}",
        "fallback_count": len(fallback_files),
        **stats,
    }
    return not errors, report


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def run_timed_modules(
    files: Sequence[str],
    *,
    repo_root: Path = REPO_ROOT,
    python_bin: str = sys.executable,
) -> tuple[dict[str, float], list[str]]:
    """Run each test module individually with unittest and measure wall-clock seconds."""
    measured: dict[str, float] = {}
    failed: list[str] = []
    for rel in files:
        p = Path(rel)
        if p.is_absolute():
            cmd = [python_bin, "-m", "unittest", "discover", "-s", str(p.parent), "-p", p.name]
            run_cwd = str(p.parent)
        else:
            cmd = [python_bin, "-m", "unittest", rel]
            run_cwd = str(repo_root)
        t0 = time.perf_counter()
        proc = subprocess.run(
            cmd,
            cwd=run_cwd,
            capture_output=True,
            text=True,
        )
        elapsed = round(max(0.05, time.perf_counter() - t0), 3)
        measured[rel] = elapsed
        if proc.returncode != 0:
            failed.append(rel)
    return measured, failed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Deterministic LPT test sharding planner for CI unittest shards."
    )
    parser.add_argument(
        "--shard",
        type=int,
        default=None,
        help="0-indexed shard to print (requires --total).",
    )
    parser.add_argument(
        "--total",
        type=int,
        default=4,
        help="Total number of shards (default: 4).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="Path to test timings JSON manifest (default: tests/test_timings.json).",
    )
    parser.add_argument(
        "--tests-dir",
        type=Path,
        default=DEFAULT_TESTS_DIR,
        help="Directory to discover test_*.py files from (default: tests).",
    )
    parser.add_argument(
        "--verify-partition",
        action="store_true",
        help="Verify partition completeness, determinism, and load balance across all shards.",
    )
    parser.add_argument(
        "--max-ratio",
        type=float,
        default=1.15,
        help="Maximum allowed max/mean shard load ratio for --verify-partition (default: 1.15).",
    )
    parser.add_argument(
        "--run-timed",
        action="store_true",
        help="Run test modules individually to measure wall-clock timings and output JSON.",
    )
    parser.add_argument(
        "--write-manifest",
        action="store_true",
        help="With --run-timed, atomically write measured timings into --manifest.",
    )
    args = parser.parse_args(argv)
    if args.total < 1:
        parser.error("--total must be >= 1")
    if args.shard is not None and not (0 <= args.shard < args.total):
        parser.error(f"--shard must be in [0, {args.total - 1}], got {args.shard}")
    if args.write_manifest and not args.run_timed:
        parser.error("--write-manifest requires --run-timed")
    if not args.verify_partition and not args.run_timed and args.shard is None:
        parser.error("Specify one of --shard <N>, --verify-partition, or --run-timed.")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tests_dir = args.tests_dir.resolve()
    repo_root = REPO_ROOT
    try:
        files = discover_test_files(tests_dir=tests_dir, repo_root=repo_root)
        timings = load_timings_manifest(args.manifest)
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    if args.verify_partition:
        ok, report = verify_partition(
            files,
            args.total,
            timings,
            repo_root=repo_root,
            max_ratio=args.max_ratio,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    buckets, _ = assign_shards(files, args.total, timings, repo_root=repo_root)

    if args.run_timed:
        target_files = buckets[args.shard] if args.shard is not None else files
        measured, failed = run_timed_modules(target_files, repo_root=repo_root)
        merged = dict(timings)
        merged.update(measured)
        payload = {
            "schema_version": 1,
            "unit": "seconds",
            "source": "measured_run_timed",
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "timings": dict(sorted(merged.items())),
        }
        if args.write_manifest and not failed:
            _atomic_write_json(args.manifest, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if failed:
            print(f"[FAIL] {len(failed)} test module(s) failed during --run-timed: {failed}", file=sys.stderr)
            return 1
        return 0

    assert args.shard is not None
    for rel in buckets[args.shard]:
        print(rel)
    return 0


if __name__ == "__main__":
    sys.exit(main())

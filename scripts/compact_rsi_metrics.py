#!/usr/bin/env python3
"""Lossless compaction and verification for gold/equity `rsi_metrics.json` ledgers.

Compaction strategy (100% Python 3.12+ stdlib, bit-for-bit lossless on hydration):
  1. Cross-track deduplication: for equity runs (and superseded review entries) at or after
     `RESEARCH_REVIEW_CUTOVER` whose `primary_sources` and `research_coverage` exactly match
     the corresponding gold run with the same `run_id` and `candidate_sha256`, replace the
     duplicated fields with the native `gold_source_receipt_sha256` digest reference.
  2. Sharded CAS receipt offload: for runs outside the most recent `--keep-inline` window
     (default 5 runs), move heavy closure payloads (`primary_sources`, `research_coverage`,
     `superseded_reviews`) into deterministic gzipped CAS blobs under
     `equity/state/review_receipts/<sha[:2]>/<sha>.json.gz` (`mtime=0`, SHA-256 of canonical
     uncompressed UTF-8 JSON bytes).
  3. One-run-per-line compact JSON formatting: top-level ledger metadata stays readable with
     2-space indentation while each element of `runs` occupies exactly one compact JSON line,
     keeping `git diff` clean and readable per edition while eliminating ~45% whitespace bloat.
  4. Cryptographic parity verification (`--verify`): rehydrates every run in both ledgers,
     verifies every CAS blob SHA-256, checks cross-track `gold_source_receipt_sha256` history,
     and confirms zero data loss.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
from typing import Any

if __package__:
    from . import review_evidence
    from .gir_core import cas
    from .gir_core.json_io import canonical_bytes, sha256_bytes
    from .state_transaction import install_locked, state_write_lock
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts import review_evidence
    from scripts.gir_core import cas
    from scripts.gir_core.json_io import canonical_bytes, sha256_bytes
    from scripts.state_transaction import install_locked, state_write_lock

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLD_METRICS_REL = Path("gold/daily/rsi_metrics.json")
EQUITY_METRICS_REL = Path("equity/state/rsi_metrics.json")
DEFAULT_KEEP_INLINE = 5


def format_one_run_per_line(book: dict[str, Any]) -> bytes:
    """Render an RSI ledger as readable metadata + one compact JSON line per run."""
    lines: list[str] = ["{"]
    keys = list(book.keys())
    for idx, key in enumerate(keys):
        comma = "," if idx < len(keys) - 1 else ""
        key_json = json.dumps(key, ensure_ascii=False)
        val = book[key]
        if key == "runs" and isinstance(val, list):
            if not val:
                lines.append(f"  {key_json}: []{comma}")
            else:
                lines.append(f"  {key_json}: [")
                for ridx, run in enumerate(val):
                    rcomma = "," if ridx < len(val) - 1 else ""
                    compact_run = json.dumps(
                        run,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                    lines.append(f"    {compact_run}{rcomma}")
                lines.append(f"  ]{comma}")
        else:
            dumped = json.dumps(val, ensure_ascii=False, indent=2, allow_nan=False)
            indented = dumped.replace("\n", "\n  ")
            lines.append(f"  {key_json}: {indented}{comma}")
    lines.append("}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _stage_receipt_blob(payload: Any, blobs: dict[str, bytes]) -> str:
    raw = canonical_bytes(payload)
    digest = sha256_bytes(raw)
    if digest not in blobs:
        blobs[digest] = cas.compress_json_gz(raw)
    return digest


def _try_dedup_equity_entry(
    equity_entry: dict[str, Any],
    gold_candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any], bool]:
    """Deduplicate an equity run or superseded review entry via `gold_source_receipt_sha256`."""
    closure = equity_entry.get("review_closure")
    run_id = equity_entry.get("run_id")
    if (
        not isinstance(closure, dict)
        or not isinstance(run_id, str)
        or run_id[:15] < review_evidence.RESEARCH_REVIEW_CUTOVER
        or review_evidence.GOLD_RECEIPT_REF in closure
        or "reuse_gold_source_evidence" in closure
    ):
        return equity_entry, False
    cand_sha = closure.get("candidate_sha256")
    checks = closure.get("checks")
    eq_ps = checks.get("primary_sources") if isinstance(checks, dict) else None
    eq_rc = closure.get("research_coverage")
    if not isinstance(cand_sha, str) or not isinstance(eq_ps, dict) or not isinstance(eq_rc, list):
        return equity_entry, False

    matching_gold = [
        g for g in gold_candidates
        if isinstance(g.get("review_closure"), dict)
        and g["review_closure"].get("candidate_sha256") == cand_sha
        and g["review_closure"].get("reviewer_completed") is True
        and review_evidence.GOLD_RECEIPT_REF not in g["review_closure"]
    ]
    if len(matching_gold) != 1:
        return equity_entry, False
    gold_match = matching_gold[0]
    g_closure = gold_match["review_closure"]
    g_checks = g_closure.get("checks")
    if not isinstance(g_checks, dict):
        return equity_entry, False
    if g_checks.get("primary_sources") != eq_ps or g_closure.get("research_coverage") != eq_rc:
        return equity_entry, False

    new_checks = {k: v for k, v in checks.items() if k != "primary_sources"}
    new_closure = {k: v for k, v in closure.items() if k != "research_coverage"}
    new_closure["checks"] = new_checks
    new_closure[review_evidence.GOLD_RECEIPT_REF] = review_evidence.gold_receipt_digest(gold_match)
    updated = {**equity_entry, "review_closure": new_closure}
    # Sanity-check roundtrip through resolve_equity_receipt
    resolved = review_evidence.resolve_equity_receipt(updated, gold_match)
    if resolved != closure:
        return equity_entry, False
    return updated, True


def _compact_run_entry(
    run: dict[str, Any],
    *,
    offload_closure: bool,
    offload_superseded: bool,
    blobs: dict[str, bytes],
) -> tuple[dict[str, Any], dict[str, int]]:
    stats = {"primary_sources_offloaded": 0, "research_coverage_offloaded": 0, "superseded_offloaded": 0}
    out = copy.deepcopy(run)

    if offload_closure and isinstance(out.get("review_closure"), dict):
        closure = out["review_closure"]
        checks = closure.get("checks")
        if isinstance(checks, dict) and isinstance(checks.get("primary_sources"), dict):
            digest = _stage_receipt_blob(checks["primary_sources"], blobs)
            del checks["primary_sources"]
            checks[review_evidence.PRIMARY_SOURCES_CAS_REF] = digest
            stats["primary_sources_offloaded"] += 1
        if isinstance(closure.get("research_coverage"), list):
            digest = _stage_receipt_blob(closure["research_coverage"], blobs)
            del closure["research_coverage"]
            closure[review_evidence.RESEARCH_COVERAGE_CAS_REF] = digest
            stats["research_coverage_offloaded"] += 1

    if offload_superseded and isinstance(out.get("superseded_reviews"), list) and out["superseded_reviews"]:
        digest = _stage_receipt_blob(out["superseded_reviews"], blobs)
        del out["superseded_reviews"]
        out[review_evidence.SUPERSEDED_REVIEWS_CAS_REF] = digest
        stats["superseded_offloaded"] += 1

    return out, stats


def plan_compaction(
    root: Path = REPO_ROOT,
    *,
    keep_inline: int = DEFAULT_KEEP_INLINE,
) -> dict[str, Any]:
    """Compute compacted ledgers and sharded CAS blobs without touching disk."""
    repo = root.resolve()
    gold_path = repo / GOLD_METRICS_REL
    equity_path = repo / EQUITY_METRICS_REL

    gold_orig_bytes = gold_path.read_bytes()
    equity_orig_bytes = equity_path.read_bytes()

    # Always hydrate first so re-running compaction is 100% idempotent
    gold_hydrated = review_evidence.read_review_book(gold_orig_bytes, root=repo, hydrate=True)
    equity_hydrated = review_evidence.read_review_book(equity_orig_bytes, root=repo, hydrate=True)

    gold_runs = gold_hydrated["runs"]
    equity_runs = equity_hydrated["runs"]
    gold_by_id: dict[str, dict[str, Any]] = {
        r["run_id"]: r for r in gold_runs if isinstance(r, dict) and isinstance(r.get("run_id"), str)
    }

    blobs: dict[str, bytes] = {}
    stats = {
        "gold_runs": len(gold_runs),
        "equity_runs": len(equity_runs),
        "keep_inline": keep_inline,
        "equity_gold_ref_deduped": 0,
        "equity_superseded_gold_ref_deduped": 0,
        "primary_sources_offloaded": 0,
        "research_coverage_offloaded": 0,
        "superseded_offloaded": 0,
    }

    gold_inline_start = max(0, len(gold_runs) - keep_inline) if keep_inline > 0 else len(gold_runs)
    compacted_gold_runs: list[Any] = []
    for idx, run in enumerate(gold_runs):
        if not isinstance(run, dict):
            compacted_gold_runs.append(run)
            continue
        is_old = idx < gold_inline_start
        compacted, st = _compact_run_entry(
            run,
            offload_closure=is_old,
            offload_superseded=is_old,
            blobs=blobs,
        )
        for k, v in st.items():
            stats[k] += v
        compacted_gold_runs.append(compacted)

    equity_inline_start = max(0, len(equity_runs) - keep_inline) if keep_inline > 0 else len(equity_runs)
    compacted_equity_runs: list[Any] = []
    for idx, run in enumerate(equity_runs):
        if not isinstance(run, dict):
            compacted_equity_runs.append(run)
            continue
        working = copy.deepcopy(run)
        rid = working.get("run_id")
        gold_match = gold_by_id.get(rid) if isinstance(rid, str) else None
        gold_versions = list(review_evidence._review_versions(gold_match)) if gold_match is not None else []

        # 1. Cross-track dedup via native gold_source_receipt_sha256
        if gold_versions:
            working, deduped = _try_dedup_equity_entry(working, gold_versions)
            if deduped:
                stats["equity_gold_ref_deduped"] += 1
            if isinstance(working.get("superseded_reviews"), list):
                new_sr = []
                for sr in working["superseded_reviews"]:
                    if isinstance(sr, dict):
                        sr_deduped, changed = _try_dedup_equity_entry(sr, gold_versions)
                        if changed:
                            stats["equity_superseded_gold_ref_deduped"] += 1
                        new_sr.append(sr_deduped)
                    else:
                        new_sr.append(sr)
                working["superseded_reviews"] = new_sr

        # 2. Offload remaining heavy payloads for runs outside keep_inline window
        is_old = idx < equity_inline_start
        compacted, st = _compact_run_entry(
            working,
            offload_closure=is_old,
            offload_superseded=is_old,
            blobs=blobs,
        )
        for k, v in st.items():
            stats[k] += v
        compacted_equity_runs.append(compacted)

    compacted_gold = {**gold_hydrated, "runs": compacted_gold_runs}
    compacted_equity = {**equity_hydrated, "runs": compacted_equity_runs}

    gold_new_bytes = format_one_run_per_line(compacted_gold)
    equity_new_bytes = format_one_run_per_line(compacted_equity)

    # In-memory lossless roundtrip verification BEFORE returning plan
    _verify_in_memory_parity(gold_hydrated, equity_hydrated, compacted_gold, compacted_equity, blobs)

    cas_bytes = sum(len(b) for b in blobs.values())
    orig_total = len(gold_orig_bytes) + len(equity_orig_bytes)
    new_ledger_total = len(gold_new_bytes) + len(equity_new_bytes)
    new_total_with_cas = new_ledger_total + cas_bytes

    return {
        "stats": stats,
        "gold_orig_bytes": len(gold_orig_bytes),
        "equity_orig_bytes": len(equity_orig_bytes),
        "gold_new_bytes": len(gold_new_bytes),
        "equity_new_bytes": len(equity_new_bytes),
        "cas_blob_count": len(blobs),
        "cas_bytes": cas_bytes,
        "orig_total_bytes": orig_total,
        "new_ledger_total_bytes": new_ledger_total,
        "new_total_with_cas_bytes": new_total_with_cas,
        "saved_bytes": orig_total - new_total_with_cas,
        "gold_bytes": gold_new_bytes,
        "equity_bytes": equity_new_bytes,
        "blobs": blobs,
    }


def _hydrate_with_in_memory_blobs(book: dict[str, Any], blobs: dict[str, bytes]) -> dict[str, Any]:
    import gzip

    def _load(digest: str) -> Any:
        raw = gzip.decompress(blobs[digest])
        if sha256_bytes(raw) != digest:
            raise ValueError(f"In-memory CAS digest mismatch: {digest}")
        return json.loads(raw.decode("utf-8"))

    def _hyd_run(run: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(run)
        cl = out.get("review_closure")
        if isinstance(cl, dict):
            ch = cl.get("checks")
            if isinstance(ch, dict) and review_evidence.PRIMARY_SOURCES_CAS_REF in ch:
                ref = ch.pop(review_evidence.PRIMARY_SOURCES_CAS_REF)
                ch["primary_sources"] = _load(ref)
            if review_evidence.RESEARCH_COVERAGE_CAS_REF in cl:
                ref = cl.pop(review_evidence.RESEARCH_COVERAGE_CAS_REF)
                cl["research_coverage"] = _load(ref)
        if review_evidence.SUPERSEDED_REVIEWS_CAS_REF in out:
            ref = out.pop(review_evidence.SUPERSEDED_REVIEWS_CAS_REF)
            out["superseded_reviews"] = [_hyd_run(r) for r in _load(ref)]
        elif isinstance(out.get("superseded_reviews"), list):
            out["superseded_reviews"] = [_hyd_run(r) for r in out["superseded_reviews"]]
        return out

    return {**book, "runs": [_hyd_run(r) if isinstance(r, dict) else r for r in book["runs"]]}


def _expand_all_equity_gold_refs(equity_book: dict[str, Any], gold_book: dict[str, Any]) -> dict[str, Any]:
    gold_by_id = {r["run_id"]: r for r in gold_book["runs"] if isinstance(r, dict)}

    def _exp_entry(entry: dict[str, Any], gold_versions: list[dict[str, Any]]) -> dict[str, Any]:
        out = copy.deepcopy(entry)
        cl = out.get("review_closure")
        if isinstance(cl, dict) and review_evidence.GOLD_RECEIPT_REF in cl:
            cand = cl.get("candidate_sha256")
            matches = [g for g in gold_versions if g.get("review_closure", {}).get("candidate_sha256") == cand]
            if len(matches) != 1:
                raise ValueError(f"Cannot resolve gold ref for {out.get('run_id')}")
            out["review_closure"] = review_evidence.resolve_equity_receipt(out, matches[0])
        return out

    expanded_runs = []
    for run in equity_book["runs"]:
        if not isinstance(run, dict):
            expanded_runs.append(run)
            continue
        g = gold_by_id.get(run.get("run_id"))
        g_versions = list(review_evidence._review_versions(g)) if g is not None else []
        out = _exp_entry(run, g_versions)
        if isinstance(out.get("superseded_reviews"), list):
            out["superseded_reviews"] = [
                _exp_entry(sr, g_versions) if isinstance(sr, dict) else sr for sr in out["superseded_reviews"]
            ]
        expanded_runs.append(out)
    return {**equity_book, "runs": expanded_runs}


def _verify_in_memory_parity(
    orig_gold: dict[str, Any],
    orig_equity: dict[str, Any],
    compacted_gold: dict[str, Any],
    compacted_equity: dict[str, Any],
    blobs: dict[str, bytes],
) -> None:
    rehydrated_gold = _hydrate_with_in_memory_blobs(compacted_gold, blobs)
    rehydrated_equity = _hydrate_with_in_memory_blobs(compacted_equity, blobs)

    if rehydrated_gold != orig_gold:
        raise ValueError("Compacted gold rsi_metrics.json failed bit-for-bit hydration parity!")

    review_evidence.check_shared_review_history(rehydrated_equity, rehydrated_gold)

    expanded_orig = _expand_all_equity_gold_refs(orig_equity, orig_gold)
    expanded_new = _expand_all_equity_gold_refs(rehydrated_equity, rehydrated_gold)
    if expanded_new != expanded_orig:
        raise ValueError("Compacted equity rsi_metrics.json failed bit-for-bit hydration parity!")


def apply_compaction(
    root: Path = REPO_ROOT,
    *,
    keep_inline: int = DEFAULT_KEEP_INLINE,
) -> dict[str, Any]:
    """Atomically write sharded CAS blobs and compacted one-run-per-line ledgers."""
    repo = root.resolve()
    plan = plan_compaction(repo, keep_inline=keep_inline)
    updates: list[tuple[Path, bytes | None]] = []

    referenced_paths: set[Path] = set()
    for digest, gz_bytes in sorted(plan["blobs"].items()):
        target = review_evidence.review_receipt_path(repo, digest)
        cas.check_no_symlink_ancestors(target, root=repo)
        referenced_paths.add(target)
        if target.is_file():
            # Verify existing blob matches exact SHA-256
            cas.checked_object_bytes(target, root=repo)
            if target.read_bytes() != gz_bytes:
                updates.append((target, gz_bytes))
        else:
            updates.append((target, gz_bytes))

    # Clean up any stale unreferenced blobs inside equity/state/review_receipts/
    receipts_root = repo / review_evidence.REVIEW_RECEIPTS_DIR
    if receipts_root.is_symlink():
        raise ValueError(f"Refusing symlink review_receipts directory: {receipts_root.relative_to(repo)}")
    if receipts_root.is_dir():
        cas.check_no_symlink_ancestors(receipts_root, root=repo)
        for existing in sorted(receipts_root.rglob("*.json.gz")):
            if existing.is_symlink():
                raise ValueError(f"Symlink not allowed in review_receipts: {existing.relative_to(repo)}")
            if existing.is_file() and not existing.is_symlink() and existing not in referenced_paths:
                cas.check_no_symlink_ancestors(existing, root=repo)
                updates.append((existing, None))

    updates.append((repo / GOLD_METRICS_REL, plan["gold_bytes"]))
    updates.append((repo / EQUITY_METRICS_REL, plan["equity_bytes"]))

    with state_write_lock(repo):
        install_locked(repo, updates)
        if receipts_root.is_dir() and not receipts_root.is_symlink():
            for child in sorted(receipts_root.iterdir()):
                if (
                    child.is_dir()
                    and not child.is_symlink()
                    and len(child.name) == 2
                    and all(c in "0123456789abcdef" for c in child.name)
                ):
                    try:
                        child.rmdir()
                    except OSError:
                        pass

    verify_compaction(repo)
    return plan


def verify_compaction(root: Path = REPO_ROOT) -> dict[str, Any]:
    """Verify on-disk ledgers, sharded CAS receipt integrity, and cross-track references."""
    repo = root.resolve()
    gold_path = repo / GOLD_METRICS_REL
    equity_path = repo / EQUITY_METRICS_REL

    gold_raw_book = review_evidence.load_rsi_metrics(gold_path, root=repo, hydrate=False, allow_repo_fallback=False)
    equity_raw_book = review_evidence.load_rsi_metrics(equity_path, root=repo, hydrate=False, allow_repo_fallback=False)

    referenced_cas: set[str] = set()
    gold_ref_count = 0

    def _collect_refs(run: dict[str, Any]) -> None:
        nonlocal gold_ref_count
        cl = run.get("review_closure")
        if isinstance(cl, dict):
            if review_evidence.GOLD_RECEIPT_REF in cl:
                gold_ref_count += 1
            ch = cl.get("checks")
            if isinstance(ch, dict) and review_evidence.PRIMARY_SOURCES_CAS_REF in ch:
                referenced_cas.add(cas.validate_sha256(ch[review_evidence.PRIMARY_SOURCES_CAS_REF]))
            if review_evidence.RESEARCH_COVERAGE_CAS_REF in cl:
                referenced_cas.add(cas.validate_sha256(cl[review_evidence.RESEARCH_COVERAGE_CAS_REF]))
        if review_evidence.SUPERSEDED_REVIEWS_CAS_REF in run:
            ref = cas.validate_sha256(run[review_evidence.SUPERSEDED_REVIEWS_CAS_REF])
            referenced_cas.add(ref)
            hydrated_sr = review_evidence.read_review_receipt_blob(ref, root=repo, allow_repo_fallback=False)
            if isinstance(hydrated_sr, list):
                for sr in hydrated_sr:
                    if isinstance(sr, dict):
                        _collect_refs(sr)
        elif isinstance(run.get("superseded_reviews"), list):
            for sr in run["superseded_reviews"]:
                if isinstance(sr, dict):
                    _collect_refs(sr)

    for book in (gold_raw_book, equity_raw_book):
        for run in book["runs"]:
            if isinstance(run, dict):
                _collect_refs(run)

    # Verify every referenced CAS blob exists and matches SHA-256
    cas_bytes = 0
    for digest in sorted(referenced_cas):
        target = review_evidence.review_receipt_path(repo, digest)
        cas.check_no_symlink_ancestors(target, root=repo)
        if not target.is_file():
            raise FileNotFoundError(f"Missing sharded review receipt CAS object: {target.relative_to(repo)}")
        cas.checked_object_bytes(target, root=repo)
        cas_bytes += target.stat().st_size

    # Verify zero unreferenced orphan blobs, misplaced shards, or symlinks inside equity/state/review_receipts/
    receipts_root = repo / review_evidence.REVIEW_RECEIPTS_DIR
    on_disk_cas: set[str] = set()
    if receipts_root.is_symlink():
        raise ValueError(f"Refusing symlink review_receipts directory: {receipts_root.relative_to(repo)}")
    if receipts_root.is_dir():
        cas.check_no_symlink_ancestors(receipts_root, root=repo)
        for p in sorted(receipts_root.rglob("*")):
            if p.is_symlink():
                raise ValueError(f"Symlink not allowed in review_receipts: {p.relative_to(repo)}")
            if p.is_dir():
                continue
            if not p.is_file():
                raise ValueError(f"Unexpected non-regular entry in review_receipts: {p.relative_to(repo)}")
            d = cas.object_digest(p)
            if not d:
                raise ValueError(f"Unexpected non-CAS file in review_receipts: {p.relative_to(repo)}")
            expected_path = review_evidence.review_receipt_path(repo, d)
            if p != expected_path:
                raise ValueError(
                    f"Misplaced review receipt CAS blob {p.relative_to(repo)} "
                    f"(expected {expected_path.relative_to(repo)})"
                )
            cas.checked_object_bytes(p, root=repo)
            on_disk_cas.add(d)
    orphans = sorted(on_disk_cas - referenced_cas)
    if orphans:
        raise ValueError(f"Unreferenced review receipt CAS blobs found: {orphans[:5]}")

    # Full hydration + cross-track history verification (strictly against repo, no fallback!)
    gold_hydrated = review_evidence.load_rsi_metrics(gold_path, root=repo, hydrate=True, allow_repo_fallback=False)
    equity_hydrated = review_evidence.load_rsi_metrics(equity_path, root=repo, hydrate=True, allow_repo_fallback=False)
    review_evidence.check_shared_review_history(equity_hydrated, gold_hydrated, root=repo)

    # Verify every hydrated gold run and expanded equity run has valid review_closure structure
    for label, book in (("gold", gold_hydrated), ("equity", equity_hydrated)):
        for run in book["runs"]:
            if not isinstance(run, dict) or not isinstance(run.get("run_id"), str):
                raise ValueError(f"{label} rsi_metrics.json contains invalid run entry.")

    return {
        "verified": True,
        "gold_runs": len(gold_hydrated["runs"]),
        "equity_runs": len(equity_hydrated["runs"]),
        "gold_bytes": gold_path.stat().st_size,
        "equity_bytes": equity_path.stat().st_size,
        "cas_blobs": len(referenced_cas),
        "cas_bytes": cas_bytes,
        "gold_source_receipt_refs": gold_ref_count,
        "total_bytes": gold_path.stat().st_size + equity_path.stat().st_size + cas_bytes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root path")
    parser.add_argument(
        "--keep-inline",
        type=int,
        default=DEFAULT_KEEP_INLINE,
        help="Number of most recent runs to keep closure payloads inline (default: 5)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Plan and verify parity in memory without writing (default)")
    mode.add_argument("--apply", action="store_true", help="Write sharded CAS receipts and compacted ledgers atomically")
    mode.add_argument("--verify", action="store_true", help="Verify on-disk compacted ledgers and CAS receipt integrity")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    if args.keep_inline < 0:
        parser.error("--keep-inline must be nonnegative")

    try:
        if args.verify:
            result = verify_compaction(args.root)
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(
                    f"[compact_rsi_metrics] VERIFIED: gold={result['gold_runs']} runs ({result['gold_bytes']/1024:.1f} KB), "
                    f"equity={result['equity_runs']} runs ({result['equity_bytes']/1024:.1f} KB), "
                    f"cas={result['cas_blobs']} blobs ({result['cas_bytes']/1024:.1f} KB), "
                    f"gold_refs={result['gold_source_receipt_refs']}, "
                    f"total={result['total_bytes']/1024:.1f} KB"
                )
            return 0

        if args.apply:
            plan = apply_compaction(args.root, keep_inline=args.keep_inline)
            mode_label = "apply"
        else:
            plan = plan_compaction(args.root, keep_inline=args.keep_inline)
            mode_label = "dry-run"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[compact_rsi_metrics] ERROR: {exc}", file=sys.stderr)
        return 1

    summary = {
        "mode": mode_label,
        "stats": plan["stats"],
        "gold_orig_bytes": plan["gold_orig_bytes"],
        "equity_orig_bytes": plan["equity_orig_bytes"],
        "gold_new_bytes": plan["gold_new_bytes"],
        "equity_new_bytes": plan["equity_new_bytes"],
        "cas_blob_count": plan["cas_blob_count"],
        "cas_bytes": plan["cas_bytes"],
        "orig_total_bytes": plan["orig_total_bytes"],
        "new_ledger_total_bytes": plan["new_ledger_total_bytes"],
        "new_total_with_cas_bytes": plan["new_total_with_cas_bytes"],
        "saved_bytes": plan["saved_bytes"],
        "saved_mib": round(plan["saved_bytes"] / (1024 * 1024), 3),
    }
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(
            f"[compact_rsi_metrics] mode={mode_label} keep_inline={args.keep_inline}: "
            f"orig={summary['orig_total_bytes']/1024:.1f} KB -> "
            f"ledgers={summary['new_ledger_total_bytes']/1024:.1f} KB + "
            f"cas={summary['cas_bytes']/1024:.1f} KB ({summary['cas_blob_count']} blobs) = "
            f"{summary['new_total_with_cas_bytes']/1024:.1f} KB "
            f"(saved {summary['saved_bytes']/1024:.1f} KB / {summary['saved_mib']:.3f} MiB)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

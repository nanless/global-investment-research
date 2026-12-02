"""Replay a frozen edition locally with baseline and candidate code. No publication or scheduling."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MARKETS = ("gold", "a-share", "hk-stock", "us-stock")
INPUTS = ("gold/data_snapshot.json", "equity/state/market_state.json")
MARKET_OBSERVATIONS = "equity/state/market_observations.json"


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def commit(root, value):
    return git(root, "rev-parse", "--verify", "--end-of-options", value + "^{commit}").decode().strip()


def implementation(path):
    # Frozen original-publication and model audit catalogs are reference material for
    # the renderer, distinct from the edition's prices, forecasts and manuscripts.
    return path.startswith(("scripts/", "research/baselines/", "research/model-audits/", "gold/reader_reviews/")) or (
        path.endswith(".py") and path.startswith(("gold/", "equity/"))
    )


def copy_implementation(source, checkout, revision):
    current = {p.decode() for p in git(checkout, "ls-files", "-z").split(b"\0") if p}
    if revision == "WORKTREE":
        names = git(source, "ls-files", "-z", "-c", "-o", "--exclude-standard").split(b"\0")
        paths = {n.decode() for n in names if n and (source / n.decode()).is_file()}
    else:
        paths = {n.decode() for n in git(source, "ls-tree", "-r", "--name-only", "-z", revision).split(b"\0") if n}
    for path in filter(implementation, current - paths):
        (checkout / path).unlink()
    for path in filter(implementation, paths):
        destination = checkout / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        if revision == "WORKTREE":
            candidate = source / path
            if candidate.is_symlink():
                raise ValueError(f"Implementation files must be regular files: {path}")
            shutil.copyfile(candidate, destination)
        else:
            destination.write_bytes(git(source, "show", f"{revision}:{path}"))


def replay(checkout, out):
    site = out / "site"
    out.mkdir()
    checks = {}
    for args, log in ((["build_site.py", "--out", str(site)], "build.log"),
                      (["lint_site.py", str(site), "--strict"], "lint.log")):
        with (out / log).open("wb") as stream:
            result = subprocess.run([sys.executable, checkout / "scripts" / args[0], *args[1:]],
                                    cwd=checkout, stdout=stream, stderr=subprocess.STDOUT)
        checks[args[0]] = result.returncode
        if result.returncode:
            print(f"Replay {args[0]} returned {result.returncode}, see {out / log}", file=sys.stderr)
            break
    pages = {}
    if checks.get("build_site.py") == 0:
        pages = {m: sha256((site / "daily" / (m + "-latest.html")).read_bytes()).hexdigest() for m in MARKETS}
    return pages, checks


def market_comparison(baseline_pages, baseline_checks, candidate_pages, candidate_checks):
    required = ("build_site.py", "lint_site.py")
    if any(checks.get(step) != 0 for checks in (baseline_checks, candidate_checks) for step in required):
        return {"comparison_status": "not_comparable", "changed_markets": None}
    return {"comparison_status": "compared", "changed_markets": [
        market for market in MARKETS if baseline_pages[market] != candidate_pages[market]
    ]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="Reviewed local Git commit holding the frozen edition.")
    parser.add_argument("--candidate", help="Candidate implementation commit or WORKTREE. Omit for recovery preview.")
    parser.add_argument("--out", required=True, type=Path, help="New external directory for preview sites and receipts.")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if out.is_relative_to(ROOT) or out.exists():
        parser.error("--out must be a new directory outside the repository")
    base = commit(ROOT, args.baseline)
    candidate = commit(ROOT, args.candidate) if args.candidate and args.candidate != "WORKTREE" else args.candidate
    out.mkdir(parents=True)
    try:
        with tempfile.TemporaryDirectory(prefix="gir-shadow-") as tmp:
            checkout = Path(tmp) / "source"
            subprocess.run(["git", "clone", "--quiet", "--local", "--no-hardlinks", "--no-checkout",
                            str(ROOT), str(checkout)], check=True)
            git(checkout, "remote", "remove", "origin")
            git(checkout, "checkout", "--quiet", "--detach", base)
            observations_retained = (checkout / MARKET_OBSERVATIONS).is_file()
            frozen_paths = (*INPUTS, MARKET_OBSERVATIONS) if observations_retained else INPUTS
            frozen = {path: sha256((checkout / path).read_bytes()).hexdigest() for path in frozen_paths}
            edition = json.loads((checkout / INPUTS[1]).read_bytes())["edition_id"]
            if json.loads((checkout / INPUTS[0]).read_bytes())["edition_id"] != edition:
                raise ValueError("Frozen snapshots have different editions")
            baseline_pages, baseline_checks = replay(checkout, out / "baseline")
            results = {"baseline": base, "edition_id": edition, "input_sha256": frozen,
                       "baseline_market_observations_retained": observations_retained,
                       "baseline_pages": baseline_pages, "baseline_checks": baseline_checks,
                       "comparison_status": "recovery_only"}
            if candidate:
                copy_implementation(ROOT, checkout, candidate)
                results["candidate"] = candidate
                paths = git(checkout, "ls-files", "-z", "-c", "-o", "--exclude-standard").split(b"\0")
                h = sha256()
                for path in sorted(set(p for p in paths if p and implementation(p.decode()))):
                    file = checkout / path.decode()
                    if file.is_file():
                        h.update(path + b"\0" + sha256(file.read_bytes()).digest())
                results["candidate_implementation_sha256"] = h.hexdigest()
                results["candidate_pages"], results["candidate_checks"] = replay(checkout, out / "candidate")
                results.update(market_comparison(
                    baseline_pages, baseline_checks, results["candidate_pages"], results["candidate_checks"],
                ))
            changed = git(checkout, "diff", "--name-only", "--no-renames", "-z").split(b"\0")
            extra = git(checkout, "ls-files", "-o", "--exclude-standard", "-z").split(b"\0")
            if any(p and not implementation(p.decode()) for p in [*changed, *extra]):
                raise ValueError("Replay modified files outside the implementation overlay")
            if any(sha256((checkout / k).read_bytes()).hexdigest() != v for k, v in frozen.items()):
                raise ValueError("Replay changed a frozen input")
        (out / "replay.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(out / "replay.json")
    return int(any(results["baseline_checks"].values()) or any(results.get("candidate_checks", {}).values()))


if __name__ == "__main__":
    raise SystemExit(main())

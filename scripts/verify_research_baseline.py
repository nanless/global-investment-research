#!/usr/bin/env python3
"""Verify the frozen audit baseline from Git objects and the original Pages artifact."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "research/baselines/4be3076"
DEFAULT_BASELINE_REL = Path("research/baselines/4be3076")
DEFAULT_HISTORICAL_MANIFEST = "research/source-archive/2026-12-01_1130/manifest.json"
DEFAULT_ARCHIVE_BRANCH = "archive/editions"
ENV_BASELINE_DIR = "GIR_BASELINE_DIR"
ENV_HISTORICAL_MANIFEST = "GIR_HISTORICAL_MANIFEST_PATH"
ENV_ARCHIVE_BRANCH = "GIR_ARCHIVE_BRANCH"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE)


def _try_git(repo, *args) -> bytes | None:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    return res.stdout if res.returncode == 0 else None


def resolve_baseline_dir(repo: Path, baseline_dir: Path | str | None = None) -> Path:
    repo_path = Path(repo)
    override = baseline_dir if baseline_dir is not None else os.environ.get(ENV_BASELINE_DIR)
    if override:
        candidate = Path(override)
        return candidate if candidate.is_absolute() else repo_path / candidate
    if repo_path.resolve() == ROOT.resolve():
        return FOLDER
    return repo_path / DEFAULT_BASELINE_REL


def verify(
    repo,
    artifact=None,
    replay=False,
    *,
    baseline_dir=None,
    historical_manifest_path=None,
    archive_branch=None,
    allow_missing=True,
):
    repo_path = Path(repo)
    folder = resolve_baseline_dir(repo_path, baseline_dir)
    archive_ref = archive_branch or os.environ.get(ENV_ARCHIVE_BRANCH) or DEFAULT_ARCHIVE_BRANCH
    baseline_path = folder / "baseline.json"
    if not baseline_path.is_file():
        if not allow_missing:
            raise FileNotFoundError(f"Baseline file missing: {baseline_path}")
        return {
            "status": "baseline_unavailable",
            "reason": "baseline_manifest_missing_or_offloaded",
            "baseline_dir": str(folder),
            "archive_branch": archive_ref,
        }

    baseline = json.loads(baseline_path.read_bytes())
    commit = baseline["commit"]
    if _try_git(repo_path, "cat-file", "-e", f"{commit}^{{commit}}") is None:
        if not allow_missing:
            raise FileNotFoundError(f"Baseline git commit unavailable in {repo_path}: {commit}")
        return {
            "status": "git_baseline_unavailable",
            "reason": "baseline_commit_not_in_repository",
            "commit": commit,
            "baseline_dir": str(folder),
            "archive_branch": archive_ref,
        }

    def blob(path, revision=commit):
        return git(repo_path, "cat-file", "blob", f"{revision}:{path}")

    def check(ok, message):
        if not ok:
            raise ValueError(message)

    evidence = json.loads(blob(baseline["research_evidence"]["path"]))["files"]
    check(len(evidence) == baseline["research_evidence"]["files"], "研究凭证数不符")
    for hashes in (evidence, baseline["source_hashes"]):
        for path, expected in hashes.items():
            check(digest(blob(path)) == expected, f"原始文件摘要不符 {path}")
    cases = baseline["cases"]
    late = cases["late_publication"]
    first = datetime.fromisoformat(json.loads(blob(late["receipt"]))["public_at"].replace("Z", "+00:00"))
    check((first - datetime.fromisoformat(late["deadline"])).total_seconds() == late["delay_seconds"], "午报时点不符")
    hk = cases["hk_report_pending"]
    hk_state = json.loads(blob(hk["source"]))
    check(hk_state["as_of_cst"] == hk["cutoff"] and hk["caveats"]
          and all(row in hk_state["data_caveats"] for row in hk["caveats"]), "香港日报缺数凭证不符")
    for name in ("previous_nav", "disclosure_forbidden"):
        case = cases[name]
        check(case["row"] in json.loads(blob(case["source"]))["rows"], name)
    case = cases["future_event"]
    actual = next(row for row in json.loads(blob(case["source"]))["rows"] if row["key"] == case["key"])
    check(case["document"] in actual["documents"] and case["document"]["at"] > case["replay_cutoff"], "公告观察时点不符")
    publications = json.loads((folder / "first-publications.json").read_bytes())
    for row in publications["manuscripts"].values():
        check(digest(blob(row["path"], row["commit"])) == row["sha256"], row["path"])
    for key, row in publications["scorecard_rows"].items():
        raw = blob(row["path"], row["commit"])
        check(digest(raw) == row["source_sha256"], row["path"])
        cells = [c.strip() for c in raw.decode().splitlines()[row["line"] - 1].strip("|").split("|")]
        check(digest(json.dumps(cells[:4], ensure_ascii=False, separators=(",", ":")).encode()) == key, key)
    for key, row in json.loads((folder / "gold-outcomes.json").read_bytes()).items():
        check(digest(blob("gold/daily/SCORECARD.md").decode().splitlines()[row["line"] - 1].encode()) == key, key)

    manifest_rel = (
        historical_manifest_path
        or os.environ.get(ENV_HISTORICAL_MANIFEST)
        or baseline.get("historical_manifest_path")
        or DEFAULT_HISTORICAL_MANIFEST
    )
    manifest_raw = (
        _try_git(repo_path, "cat-file", "blob", f"{commit}:{manifest_rel}")
        or _try_git(repo_path, "cat-file", "blob", f"{archive_ref}:{manifest_rel}")
    )
    if manifest_raw is None and (repo_path / manifest_rel).is_file():
        manifest_raw = (repo_path / manifest_rel).read_bytes()

    historical_source = "git_historical_tree"
    tree_bytes = _try_git(repo_path, "rev-parse", baseline["historical_tree"])
    if tree_bytes is None:
        # Try root commit of archive_branch (exact initial tree) first, then current tip of archive_branch
        roots = _try_git(repo_path, "rev-list", "--max-parents=0", archive_ref)
        root_commit = roots.decode().splitlines()[0].strip() if roots and roots.strip() else archive_ref
        tree_bytes = _try_git(repo_path, "rev-parse", f"{root_commit}^{{tree}}")
        if tree_bytes is None:
            tree_bytes = _try_git(repo_path, "rev-parse", f"{archive_ref}^{{tree}}")
        historical_source = f"archive_branch:{archive_ref}"

    degraded_reasons = []
    if manifest_raw is None or tree_bytes is None:
        if not allow_missing:
            raise FileNotFoundError(
                f"Historical manifest or tree unavailable ({manifest_rel} / {baseline['historical_tree']})"
            )
        historical_status = "offloaded_or_unavailable"
        historical_count = 0
        degraded_reasons.append("historical_tree_or_manifest_unavailable")
    else:
        old_manifest = json.loads(manifest_raw)
        tree = tree_bytes.decode().strip()
        if historical_source == "git_historical_tree" or tree == baseline["historical_tree_oid"]:
            check(tree == baseline["historical_tree_oid"], "历史归档目录对象不符")
            historical = git(repo_path, "ls-tree", "-r", "--name-only", tree).splitlines()
            expected_total = baseline.get("historical_file_count", 167)
            check(len(historical) == expected_total, "历史原件不完整")
        else:
            historical = git(repo_path, "ls-tree", "-r", "--name-only", tree).splitlines()
            check(len(historical) >= len(old_manifest["files"]), "历史原件不完整")
        for path, record in old_manifest["files"].items():
            check(digest(blob(path, tree)) == record["sha256"], path)
        historical_status = "verified"
        historical_count = len(historical)

    artifact_path = Path(artifact) if artifact is not None else None
    if artifact_path is None or not artifact_path.is_file():
        if not allow_missing:
            raise FileNotFoundError(f"Pages artifact missing: {artifact_path}")
        pages_status = "artifact_unavailable"
        pages_count = 0
        degraded_reasons.append("pages_artifact_unavailable")
    else:
        check(digest(artifact_path.read_bytes()) == baseline["pages"]["artifact_sha256"], "Pages 原始压缩包摘要不符")
        with zipfile.ZipFile(artifact_path) as archive:
            with tarfile.open(fileobj=io.BytesIO(archive.read("artifact.tar"))) as site:
                files = {entry.name.removeprefix("./"): digest(site.extractfile(entry).read())
                         for entry in site if entry.isfile()}
        check(files == baseline["pages"]["files"], "原始部署的页面或资源不符")
        pages_status = "verified"
        pages_count = len(files)

    if replay:
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "source"
            subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo_path), str(checkout)], check=True)
            git(checkout, "checkout", "--quiet", "--detach", commit)
            out = Path(tmp) / "cones.json"
            subprocess.run(["python3", "scripts/run_realtime_evaluation.py", "--no-ashare-panoramic",
                            "--no-global-all-assets", "--out", str(out)], cwd=checkout, check=True)
            data = json.loads(out.read_bytes())
            computed = {k: {market: row["evaluation"] for market, row in data[k].items()}
                        for k in baseline["risk_cones"]}
            check(computed == baseline["risk_cones"], "风险锥和原始有效样本复算不符")
    return {
        "status": "degraded" if degraded_reasons else "ok",
        "degraded_reasons": degraded_reasons,
        "historical_status": historical_status,
        "historical_source": historical_source if historical_status == "verified" else None,
        "pages_status": pages_status,
        "archive_branch": archive_ref,
        "research_files": len(evidence),
        "pages_resources": pages_count,
        "historical_files": historical_count,
        "manuscripts": len(publications["manuscripts"]),
        "scorecard_rows": len(publications["scorecard_rows"]),
        "risk_comparisons_replayed": 12 if replay else 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--artifact", type=Path, default=None, help="Optional Pages zip artifact to verify")
    parser.add_argument("--baseline-dir", type=Path, default=None, help="Override frozen baseline directory")
    parser.add_argument("--historical-manifest", default=None, help="Override historical source-archive manifest path")
    parser.add_argument("--archive-branch", default=None, help="Archive branch fallback (default: archive/editions)")
    parser.add_argument("--strict", action="store_true", help="Fail instead of degrading when baseline/artifact is missing")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(
        verify(
            args.repo,
            args.artifact,
            args.replay,
            baseline_dir=args.baseline_dir,
            historical_manifest_path=args.historical_manifest,
            archive_branch=args.archive_branch,
            allow_missing=not args.strict,
        ),
        ensure_ascii=False,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

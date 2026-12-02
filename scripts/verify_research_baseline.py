#!/usr/bin/env python3
"""Verify the frozen audit baseline from Git objects and the original Pages artifact."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "research/baselines/4be3076"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def verify(repo, artifact, replay=False):
    baseline = json.loads((FOLDER / "baseline.json").read_bytes())
    commit = baseline["commit"]
    def blob(path, revision=commit):
        return git(repo, "cat-file", "blob", f"{revision}:{path}")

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
    from datetime import datetime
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
    publications = json.loads((FOLDER / "first-publications.json").read_bytes())
    for row in publications["manuscripts"].values():
        check(digest(blob(row["path"], row["commit"])) == row["sha256"], row["path"])
    for key, row in publications["scorecard_rows"].items():
        raw = blob(row["path"], row["commit"])
        check(digest(raw) == row["source_sha256"], row["path"])
        cells = [c.strip() for c in raw.decode().splitlines()[row["line"] - 1].strip("|").split("|")]
        check(digest(json.dumps(cells[:4], ensure_ascii=False, separators=(",", ":")).encode()) == key, key)
    for key, row in json.loads((FOLDER / "gold-outcomes.json").read_bytes()).items():
        check(digest(blob("gold/daily/SCORECARD.md").decode().splitlines()[row["line"] - 1].encode()) == key, key)
    old_manifest = json.loads(blob("research/source-archive/2026-12-01_1130/manifest.json"))
    tree = git(repo, "rev-parse", baseline["historical_tree"]).decode().strip()
    check(tree == baseline["historical_tree_oid"], "历史归档目录对象不符")
    historical = git(repo, "ls-tree", "-r", "--name-only", tree).splitlines()
    check(len(historical) == 167, "历史原件不完整")
    for path, record in old_manifest["files"].items():
        check(digest(blob(path, tree)) == record["sha256"], path)
    check(digest(artifact.read_bytes()) == baseline["pages"]["artifact_sha256"], "Pages 原始压缩包摘要不符")
    with zipfile.ZipFile(artifact) as archive:
        with tarfile.open(fileobj=io.BytesIO(archive.read("artifact.tar"))) as site:
            files = {entry.name.removeprefix("./"): digest(site.extractfile(entry).read())
                     for entry in site if entry.isfile()}
    check(files == baseline["pages"]["files"], "原始部署的页面或资源不符")
    if replay:
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "source"
            subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo), str(checkout)], check=True)
            git(checkout, "checkout", "--quiet", "--detach", commit)
            out = Path(tmp) / "cones.json"
            subprocess.run(["python3", "scripts/run_realtime_evaluation.py", "--no-ashare-panoramic",
                            "--no-global-all-assets", "--out", str(out)], cwd=checkout, check=True)
            data = json.loads(out.read_bytes())
            computed = {k: {market: row["evaluation"] for market, row in data[k].items()}
                        for k in baseline["risk_cones"]}
            check(computed == baseline["risk_cones"], "风险锥和原始有效样本复算不符")
    return {"research_files": len(evidence), "pages_resources": len(files), "historical_files": len(historical),
            "manuscripts": len(publications["manuscripts"]), "scorecard_rows": len(publications["scorecard_rows"]),
            "risk_comparisons_replayed": 12 if replay else 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.repo, args.artifact, args.replay), ensure_ascii=False))

"""Seal exact editorial judgments and identify when a matching edition became public."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import Request

if __package__:
    from . import edition_research, forecast_research, research_depth, research_http, review_evidence
    from .state_transaction import install_locked, state_write_lock
else:
    import edition_research, forecast_research, research_depth, research_http, review_evidence
    from state_transaction import install_locked, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
FOLDER = Path("equity/state/editorial_forecasts")
REPO = "nanless/global-investment-research"
API = "https://api.github.com/repos/" + REPO
WEB = "https://github.com/" + REPO
DECLARATION = re.compile(r"<!--\s*PUBLIC_FORECAST\s+(\{.*?\})\s*-->", re.S)
RULE_FIELDS = {"id", "version", "session_date", "expires_at", "window_start", "label", "target",
               "source_quote", "rule", "scenario_weight"}


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def seal(root, edition):
    edition_research.window(edition)
    with state_write_lock(root):
        state = json.loads((root / edition_research.MARKET).read_bytes())
        if state["edition_id"] != edition:
            raise ValueError("须封存当班已成稿的判断")
        stamp = datetime.now(timezone.utc).isoformat()
        gold = root / "gold/daily"
        by_market = {}
        for path in gold.glob(edition[:15] + "_*.md"):
            match = review_evidence.GOLD_DAILY_RE.fullmatch(path.name)
            if match and (f"{match[1]}_{match[2]}" + (f"_r{match[3]}" if match[3] else "")) == edition:
                by_market["gold"] = path
        if "gold" not in by_market:
            raise ValueError("缺少本期黄金稿")
        for market in review_evidence.MARKETS:
            name = Path(state["markets"][market]["latest_daily"])
            if name.is_absolute() or ".." in name.parts or name.parts[0] != "daily":
                raise ValueError("日报路径无效")
            path = root / "equity" / name
            if review_evidence._equity_edition(path.as_posix()) == edition:
                by_market[market] = path
        rows = {}
        for market, path in by_market.items():
            raw = path.read_bytes()
            prose = raw.decode()
            claims = research_depth.depth_rows(prose)
            if not claims:
                raise ValueError(f"{market} 缺少能与正文逐字核对的判断和失效条件")
            rules = []
            for match in DECLARATION.finditer(prose):
                rec = json.loads(match[1])
                if not isinstance(rec, dict) or set(rec) != RULE_FIELDS or market == "gold":
                    raise ValueError("可计分规则必须符合权益预测的完整字段")
                sentence = rec["source_quote"]
                if not isinstance(sentence, str) or not sentence.strip() or sentence not in DECLARATION.sub("", prose):
                    raise ValueError("预测必须绑定正文原句")
                first = forecast_research.timestamp(rec["window_start"])
                due = forecast_research.timestamp(rec["expires_at"])
                if not first < due or first.date() > due.date():
                    raise ValueError("目标观察窗口无效")
                dummy = event(market, rec, stamp, stamp, "https://example.org/proof", "https://example.org/source")
                # Validate the declared rule independently of whether this particular window has opened.
                dummy["entry_mode"] = "archived"
                before = first.isoformat()
                dummy.update(issued_at=before, registered_at=before)
                forecast_research.validate(dummy)
                rules.append(rec)
            rows[market] = {"path": path.relative_to(root).as_posix(), "sha256": sha256(raw).hexdigest(),
                            "judgment": claims["核心判断"], "mechanism": claims["传导机制"],
                            "support": claims["支持证据"], "contrary": claims["反面证据"],
                            "calculation": claims["复算"], "invalidation": claims["失效条件"], "rules": rules}
        output = {"edition_id": edition, "as_of_cst": state["as_of_cst"], "tracks": rows}
        path = root / FOLDER / edition / "manuscripts.json"
        if path.exists():
            old = json.loads(path.read_bytes())
            if {k: v for k, v in old.items() if k != "sealed_at"} != output:
                raise ValueError("本期已封存的正文发生变化；同版已公开后使用修订期号")
            return old
        output["sealed_at"] = stamp
        install_locked(root, [(path, encode(output))])
        return output


def event(market, rule, public, registered, proof, source):
    event = {k: v for k, v in rule.items() if k != "window_start"}
    event.update(kind="forecast", market=market, issued_at=public, publication_url=proof, source_url=source,
                 entry_mode="prospective" if forecast_research.timestamp(registered) < forecast_research.timestamp(rule["window_start"]) else "archived")
    return event


def github(path):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Investment-Research-Pages",
    }
    token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(API + path, headers=headers)
    return json.loads(research_http.read(req, timeout=15))


def deployments(earliest):
    # A successful workflow run can finish even if its deployment was skipped. Query Pages deployment statuses.
    results = []
    page = 1
    while True:
        items = github(f"/deployments?environment=github-pages&per_page=100&page={page}")
        if not isinstance(items, list):
            raise ValueError("GitHub 未返回部署记录")
        if not items:
            break
        for d in items:
            if datetime.fromisoformat(d["created_at"].replace("Z", "+00:00")) < earliest:
                return sorted(results, key=lambda r: r["public_at"])
            if d.get("environment") != "github-pages" or not re.fullmatch("[a-f0-9]{40}", d.get("sha", "")):
                continue
            records = github(f"/deployments/{int(d['id'])}/statuses?per_page=100")
            published = [x for x in records if x["state"] == "success"]
            if published:
                first = min(published, key=lambda x: x["created_at"])
                results.append({"commit": d["sha"], "public_at": first["created_at"], "proof": first["url"]})
        if len(items) < 100:
            break
        page += 1
    return sorted(results, key=lambda r: r["public_at"])


def reconcile(root, edition):
    edition_research.window(edition)
    dossiers = {}
    for path in (root / FOLDER).glob("*/manuscripts.json"):
        if path.parent.name != edition and not (path.parent / "deployment.json").exists():
            dossiers[path] = json.loads(path.read_bytes())
    if not dossiers:
        return []
    oldest = min(forecast_research.timestamp(d["sealed_at"]) for d in dossiers.values())
    # A later deployment often still contains the seal of a superseded draft.
    # Only the actual edition selected at that commit may receive its timestamp.
    by_edition = {}
    for rec in sorted(deployments(oldest), key=lambda r: forecast_research.timestamp(r["public_at"])):
        state = subprocess.run(["git", "-C", str(root), "cat-file", "blob",
                                rec["commit"] + ":" + edition_research.MARKET.as_posix()],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        if state.returncode:
            continue  # Missing local Git history cannot prove publication.
        live = json.loads(state.stdout)
        by_edition.setdefault(live["edition_id"], []).append(rec)
    added = []
    conflicts = []
    for path, sealed in sorted(dossiers.items()):
        for rec in by_edition.get(sealed["edition_id"], ()):
            name = path.relative_to(root).as_posix()
            if forecast_research.timestamp(rec["public_at"]) < forecast_research.timestamp(sealed["sealed_at"]):
                continue
            blob = subprocess.run(["git", "-C", str(root), "cat-file", "blob", rec["commit"] + ":" + name],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
            if blob.returncode:
                continue
            if blob.stdout != path.read_bytes():
                conflicts.append(f"{sealed['edition_id']} 封存清单不一致")
                break
            events = []
            missed = 0
            now = datetime.now(timezone.utc).isoformat()
            for market, track in sealed["tracks"].items():
                result = subprocess.run(["git", "-C", str(root), "cat-file", "blob",
                                         rec["commit"] + ":" + track["path"]],
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
                draft = result.stdout
                if result.returncode or sha256(draft).hexdigest() != track["sha256"]:
                    conflicts.append(f"{sealed['edition_id']} {market} 缺原件或已部署正文与预先封存的原句不符")
                    break
                for rule in track["rules"]:
                    if forecast_research.timestamp(rec["public_at"]) >= forecast_research.timestamp(rule["window_start"]):
                        missed += 1
                        continue
                    line = draft.decode().split(rule["source_quote"])[0].count("\n") + 1
                    source = f"{WEB}/blob/{rec['commit']}/{track['path']}#L{line}"
                    events.append(event(market, rule, rec["public_at"], now, rec["proof"], source))
            else:
                with state_write_lock(root):
                    out = path.parent / "deployment.json"
                    if out.exists():
                        break
                    raw, rows = forecast_research.read_ledger(root / forecast_research.LEDGER)
                    complete, delta = forecast_research.append_events(rows, events, forecast_research.timestamp(now))
                    receipt = {**rec, "edition_id": sealed["edition_id"], "manuscripts_sha256": sha256(blob.stdout).hexdigest(),
                               "rules_evidenced_before_window": len(events), "rules_already_started": missed, "checked_at": now}
                    if __package__:
                        from .published_equity_accuracy import issued_scorecard_rows
                    else:
                        from published_equity_accuracy import issued_scorecard_rows
                    # Early archives may lack the manual scorecard. Sealed manuscript verification remains independent.
                    has_card = subprocess.run(["git", "-C", str(root), "cat-file", "-e", rec["commit"] + ":equity/daily/SCORECARD.md"],
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if has_card.returncode == 0:
                        receipt["scorecard_rows"] = issued_scorecard_rows(root, rec["commit"], sealed["edition_id"][:10], sealed["tracks"])
                    writes = []
                    if delta:
                        writes, _ = forecast_research.updated_files(root, raw + delta, complete, delta, forecast_research.timestamp(now))
                    writes.append((out, encode(receipt)))
                    install_locked(root, writes)
                    added.append(receipt)
            break
    if conflicts:
        raise ValueError("原稿与部署冲突，其他期号已独立核对。" + "、".join(conflicts))
    return added


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("seal", "reconcile"))
    p.add_argument("--edition", required=True)
    args = p.parse_args()
    if args.action == "seal":
        d = seal(ROOT, args.edition)
        print(d["edition_id"], "已封存", len(d["tracks"]), "份原稿；明示可计分规则",
              sum(len(r["rules"]) for r in d["tracks"].values()), "条。")
    else:
        receipts = reconcile(ROOT, args.edition)
        pending = [p for p in (ROOT / FOLDER).glob("*/manuscripts.json")
                   if p.parent.name != args.edition and not (p.parent / "deployment.json").exists()]
        print("新核实公开时间", len(receipts), "期，尚待公开凭证", len(pending), "期。")


if __name__ == "__main__":
    main()

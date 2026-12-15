"""Read-only forward evidence for the public rules, independent of model promotion.

Run python -B scripts/public_rule_audit.py [--known-at ISO] [--edition ID].
Optional --observe-current emits a fresh diagnostic for independent preservation,
never a backdated registration. No network, broker, or state writes. The existing
manuscript seals, deployment receipts and forecast ledger accumulate the sample.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from zoneinfo import ZoneInfo

if __package__:
    from . import edition_public_claims as claims, equity_forward_trial as forward
    from . import forecast_research as forecasts, freeze_research_inputs as freeze, quote_sessions
    from .state_transaction import state_read_lock
else:
    import edition_public_claims as claims, equity_forward_trial as forward
    import forecast_research as forecasts, freeze_research_inputs as freeze, quote_sessions
    from state_transaction import state_read_lock

ROOT = Path(__file__).resolve().parents[1]
stamp = forecasts.timestamp
ENGINE = "scripts/models_v2/dual_track_signals.py"


def _blob(root, commit, path):
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("部署提交号不完整")
    return subprocess.check_output(["git", "cat-file", "blob", f"{commit}:{path}"],
                                   cwd=root, stderr=subprocess.DEVNULL, timeout=20)


def _next_open(market, public, calendar):
    """Earliest subsequent regular open. Never a quote or a claim of execution."""
    venue = market.replace("_", "-")
    zone = ZoneInfo(forward.ZONES[venue])
    day = public.astimezone(zone).date() - timedelta(days=1)
    for _ in range(2):
        session = forward.next_session(venue, day.isoformat(), calendar)
        day = datetime.fromisoformat(session).date()
        opening = datetime.combine(day, quote_sessions.CASH_REGULAR_OPENS[venue], zone)
        if opening > public:
            return opening.isoformat()
    raise ValueError("下一开市时刻待核")


def _verify_public(root, file, raw, seal, receipt):
    commit = receipt["commit"]
    if (receipt["edition_id"] != seal["edition_id"]
            or receipt["manuscripts_sha256"] != sha256(raw).hexdigest()
            or not re.fullmatch(re.escape(claims.API) + r"/deployments/\d+/statuses/\d+", receipt["proof"])
            or not stamp(seal["as_of_cst"]) <= stamp(seal["sealed_at"])
            <= stamp(receipt["public_at"]) <= stamp(receipt["checked_at"])):
        raise ValueError("封存时间、期号或部署凭证冲突")
    if _blob(root, commit, file.relative_to(root)) != raw:
        raise ValueError("部署版本与封存正文清单不符")
    state = json.loads(_blob(root, commit, "equity/state/market_state.json"))
    if (state["edition_id"], state["as_of_cst"]) != (seal["edition_id"], seal["as_of_cst"]):
        raise ValueError("部署时生效的期号或截点不符")
    drafts = {}
    for market, track in seal["tracks"].items():
        buf = _blob(root, commit, track["path"])
        if sha256(buf).hexdigest() != track["sha256"]:
            raise ValueError("原件摘要不符")
        text = buf.decode()
        declared = [json.loads(match[1]) for match in claims.DECLARATION.finditer(text)]
        if declared != track["rules"]:
            raise ValueError("正文声明与规则不符")
        drafts[market] = text
    return drafts, state.get("calendar_overrides") or {}


def _rule(market, declaration, track, text, receipt, rows, at):
    """Use the existing registration and resolution functions on the exact public sentence."""
    source = declaration["source_quote"]
    if (set(declaration) != claims.RULE_FIELDS or not source.strip()
            or source not in claims.DECLARATION.sub("", text)):
        raise ValueError("规则未绑定公开原句")
    start, due = stamp(declaration["window_start"]), stamp(declaration["expires_at"])
    if start >= due:
        raise ValueError("观察窗口无效")
    issued = stamp(receipt["public_at"])
    result = {key: declaration[key] for key in ("id", "version", "window_start", "expires_at", "target")}
    result.update(market=market, source_sha256=track["sha256"], rule_sha256=sha256(forecasts.encoded(declaration)).hexdigest())
    if issued >= start:
        return dict(result, status="published_after_start")
    matches = [r for r in rows if r["kind"] == "forecast" and r["id"] == declaration["id"]
               and r["version"] == declaration["version"]]
    if not matches:
        return dict(result, status="registration_unverified")
    row = matches[0]
    line = text.split(source)[0].count("\n") + 1
    url = f"{claims.WEB}/blob/{receipt['commit']}/{track['path']}#L{line}"
    expected = claims.event(market, declaration, receipt["public_at"], row["registered_at"], receipt["proof"], url)
    if len(matches) != 1 or row != dict(expected, registered_at=row["registered_at"]):
        return dict(result, status="registration_conflict")
    if not issued <= stamp(row["registered_at"]) < start or row["entry_mode"] != "prospective":
        return dict(result, status="late_registration")
    # Freeze the first assessment to facts actually available and registered by the deadline.
    # Later corrections never replace the first score or manufacture a timely observation.
    facts = {r["id"]: r for r in rows if r["kind"] == "observation"
             and start <= stamp(r["observed_at"]) <= stamp(r["available_at"])
             <= stamp(r["registered_at"]) <= min(at, due)}
    return dict(result, registered_at=row["registered_at"], prospective=True,
                **forecasts.result(row, facts, at))


def _edition(root, file, rows, at):
    raw = file.read_bytes()
    seal = json.loads(raw)
    if seal["edition_id"] != file.parent.name:
        raise ValueError("期号不匹配")
    if stamp(seal["sealed_at"]) > at:
        return None
    edition = seal["edition_id"]
    count = sum(len(t["rules"]) for t in seal["tracks"].values())
    out = dict(edition_id=edition, as_of_cst=seal["as_of_cst"], sealed_at=seal["sealed_at"],
               declared_rules=count, rules=[], publication="receipt_unverified")
    path = file.with_name("deployment.json")
    if not path.exists():
        return out
    receipt = json.loads(path.read_bytes())
    if stamp(receipt["checked_at"]) > at:
        return out
    drafts, calendar = _verify_public(root, file, raw, seal, receipt)
    public = stamp(receipt["public_at"])
    out.update(publication="verified_commit", public_at=receipt["public_at"],
               commit=receipt["commit"], proof=receipt["proof"])
    out["next_regular_open_only"] = {
        market: _next_open(market, public, calendar) for market in drafts if market in forecasts.WEB_MARKET
    }
    seen = set()
    for market, track in seal["tracks"].items():
        for declaration in track["rules"]:
            identity = (declaration["id"], declaration["version"])
            if identity in seen:
                raise ValueError("同一份稿件存在重复的规则编号和版本")
            seen.add(identity)
            out["rules"].append(_rule(market, declaration, track, drafts[market], receipt, rows, at))
    # Check the historical edition only. A generic "latest" capture can belong to another issue.
    try:
        model = freeze.replay_inputs(root, public, edition_id=edition)
        out["model_archive"] = ({k: model[k] for k in ("manifest_sha256", "captured_at", "post_cutoff_inputs")}
                                if model else None)
    except (OSError, ValueError, KeyError):
        out["model_archive"] = None
        out["archive_error"] = "封存模型输入待核"
    try:
        out["deployed_engine_sha256"] = sha256(_blob(root, receipt["commit"], ENGINE)).hexdigest()
    except subprocess.CalledProcessError:
        out["deployed_engine_sha256"] = None
    return out


def audit(root: Path, known_at: str, edition=None):
    at = stamp(known_at)
    with state_read_lock(root):
        _, ledger = forecasts.read_ledger(root / forecasts.LEDGER)
        rows = [r for r in ledger if stamp(r["registered_at"]) <= at]
        issues = []
        for file in sorted((root / claims.FOLDER).glob("*/manuscripts.json")):
            if edition and file.parent.name != edition:
                continue
            try:
                record = _edition(root, file, rows, at)
            except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError) as exc:
                record = dict(edition_id=file.parent.name, publication="evidence_conflict",
                              error=type(exc).__name__, rules=[])
            if record:
                issues.append(record)
    rules = [rule for item in issues for rule in item["rules"]]
    return {
        "known_at": known_at, "editions": issues, "sealed_issues": len(issues),
        "publication_counts": dict(Counter(item["publication"] for item in issues)),
        "declared_rules": sum(item.get("declared_rules", 0) for item in issues),
        "prospective_rules": sum(bool(r.get("prospective")) for r in rules),
        "rule_statuses": dict(Counter(r["status"] for r in rules)),
        "scoring_function": "forecast_research.result",
        "execution": {
            "status": "unverified", "net_performance": None, "eligible_trades": 0,
            "missing_evidence": [
                "同一部署版本、同一生产决策函数、截点可知输入与逐标的授权输出的完整绑定",
                "首发后的首个可成交报价与停牌、限价、数量和真实成交凭证",
                "期初持仓、现金、逐笔持仓漂移、分红与公司行为",
                "双边费用、滑点、税费、汇兑及同日可交易基准",
            ],
            "note": "仅核对公开条件、区间与概率。开市时间不是成交证明，任何计分均不计作策略收益。",
        },
    }


def observe_current(root: Path):
    """Capture current production observations without attributing them to an earlier publication."""
    if __package__:
        from .run_realtime_evaluation import run_evaluation
    else:
        from run_realtime_evaluation import run_evaluation
    report = run_evaluation(root)
    signals = report["dual_track_signals"]
    if not signals:
        raise ValueError("本期生产信号不可用")
    return {
        "kind": "unpublished_observation", "recorded_at": datetime.now(timezone.utc).isoformat(),
        "edition_id": signals["edition_id"], "economic_cutoff": signals["as_of_cst"],
        "function": "run_realtime_evaluation.run_evaluation / dual_track_signals.evaluate_all_assets_dual_track",
        "source_sha256": {p: sha256((root / p).read_bytes()).hexdigest()
                          for p in (ENGINE, "scripts/run_realtime_evaluation.py")},
        "shared_input_sha256": report["shared_input_sha256"],
        "input_comparison": report["frozen_input_comparison"],
        "signal_sha256": sha256(forecasts.encoded(signals)).hexdigest(),
        "observations": {k: {f: v.get(f) for f in ("left_tier", "right_tier", "hard_block")}
                         for k, v in signals["stocks"].items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--known-at")
    parser.add_argument("--edition")
    parser.add_argument("--observe-current", action="store_true")
    args = parser.parse_args()
    if args.observe_current and (args.known_at or args.edition):
        parser.error("实时观察不能指定历史时点或回填期号")
    data = observe_current(ROOT) if args.observe_current else audit(
        ROOT, args.known_at or datetime.now(timezone.utc).isoformat(), args.edition)
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if data.get("publication_counts", {}).get("evidence_conflict") else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Replay all six repository non-equity forward ledgers; emit descriptive, paired score evidence."""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean

import sys

# Research-only replay against an explicitly selected repository checkout.
def load_modules(root):
    global benchmarks, commodities, credit, funds, products, rates
    sys.path.insert(0, str(root))
    from scripts import non_equity_benchmarks as benchmarks, non_equity_commodities as commodities
    from scripts import non_equity_credit as credit, non_equity_forward as funds, non_equity_products as products
    from scripts import non_equity_rates as rates


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def errors(row, actual, model, baseline, metric, saved_model, saved_base):
    dm, db = model - actual, baseline - actual
    model_error, base_error = (abs(dm), abs(db)) if metric == "absolute" else (dm**2, db**2)
    if not math.isclose(model_error, saved_model, abs_tol=1e-10) or not math.isclose(base_error, saved_base, abs_tol=1e-10):
        raise ValueError(f"Recomputed score disagrees with frozen result for {row['id']}")
    return dict(actual=actual, model=model, baseline=baseline, model_error=model_error, baseline_error=base_error)


def packet_evidence(folder, pattern, key, row):
    # Confirm the prediction actually appeared in a pre-outcome packet. The final summary alone cannot establish this.
    issue = None
    outcome = None
    for path in folder.glob(pattern):
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if re.fullmatch('[a-f0-9]{64}', path.stem) and path.stem != digest:
            raise ValueError("Archive content hash mismatch")
        doc = json.loads(raw)
        if not isinstance(doc, dict) or "captured_at" not in doc:
            continue
        seen = datetime.fromisoformat(doc["captured_at"])
        for entry in doc.get(key, []):
            if not all(entry.get(k) == row.get(k) for k in ("code", "id", "origin", "origin_day", "registered_at")):
                continue
            if not all(entry.get(k) == row.get(k) for k in ("prediction", "baseline", "target", "unit")):
                raise ValueError("Prediction changed after first registration")
            if issue is None or seen < issue[0]:
                issue = (seen, digest, bool(entry.get("settled_at")))
            if entry.get("settled_at"):
                if any(entry.get(k) != row.get(k) for k in ("settled_at", "actual", "observation", "target_day", "error", "baseline_error")):
                    raise ValueError("Retained settlement differs from the first outcome")
                if outcome is None or seen < outcome[0]:
                    outcome = (seen, digest)
    if not issue or issue[2]:
        raise ValueError("Earliest retained packet already includes result")
    return issue[1], outcome[1] if outcome else None, issue[0]


def audit(root):
    rows = []
    for family, ledger in (("rates", rates.forward_results(root)), ("benchmarks", benchmarks.forward_results(root))):
        for x in ledger["rows"]:
            f, o = x["forecast"], x["settlement"]
            group = rates.definitions()[x["id"]]["group"] if family == "rates" else "REITs/转债基准"
            rec = dict(family=family, group=group, id=x["id"], window=x["forecast_window"]["kind"],
                       unit=f["unit"], metric="squared", target=f["target"], registered_at=x["registered_at"],
                       registration_evidence=x["registration_sha256"], day=f["target_date"], status="pending")
            if o:
                rec.update(status="scored" if o["status"] == "已计分" else "excluded",
                           outcome_evidence=o["evidence_sha256"], settled_at=o["settled_at"])
                if rec["status"] == "scored":
                    rec.update(errors(rec, o["actual_change"], f["model_change"], f["baseline_change"], "squared",
                                      o["model_squared_error"], o["baseline_squared_error"]))
            rows.append(rec)
    for x in funds.load_verified(root)["rows"]:
        venue, day = x["venue"], x["target_day"]
        rec = dict(family="funds", group=venue, id=x["code"], window="before_venue_open", unit="溢价百分点",
                   metric="absolute", target="目标日收盘对单位净值的溢价", registered_at=x["registered_at"],
                   registration_evidence=file_sha(root / x["registration_path"]), day=day, status="pending")
        o = x["outcome"]
        if o:
            raw_path = root / funds.DIR / "outcomes" / venue / day / (x["code"] + ".json")
            rec.update(status="scored", outcome_evidence=file_sha(raw_path), settled_at=x["recorded_at"])
            rec.update(errors(rec, o["realized_premium_pct"], x["model_premium_pct"], x["baseline_premium_pct"],
                              "absolute", o["absolute_error_pp"], o["baseline_error_pp"]))
        rows.append(rec)
    for family, module, kind, pattern in (("credit", credit, "registrations", "*.json"),
                                           ("products", products, "forward", "observations-*.json")):
        ledger = module.load_verified(root)["forward"]
        for x in ledger:
            ident = x.get("id") or x["code"]
            unit = x.get("unit", "基点")
            day = x.get("observation") if family == "credit" else x.get("target_day")
            issue, outcome, first_seen = packet_evidence(root / module.DIR, pattern, kind, x)
            rec = dict(family=family, group=("中债信用利差" if family == "credit" else "管理人基金份额"),
                       id=ident, unit=unit, metric="absolute", window="next_valuation", target=x["target"],
                       registration_evidence=issue, registered_at=x["registered_at"], day=day, status="pending")
            if x.get("settled_at"):
                if not outcome or first_seen.astimezone(rates.BJ).date().isoformat() >= day:
                    raise ValueError("Prediction before target day not established")
                rec.update(status="scored", outcome_evidence=outcome, settled_at=x["settled_at"])
                rec.update(errors(rec, x["actual"], x["prediction"], x["baseline"], "absolute",
                                  x["error"], x["baseline_error"]))
            rows.append(rec)
    commodity_receipts = {}
    for path in (root / commodities.STORE / "trials").glob("*.json"):
        raw = path.read_bytes()
        doc = json.loads(raw)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != path.stem:
            raise ValueError("Commodity registration hash mismatch")
        commodity_receipts[(doc["source_sha256"], doc["issued_at"])] = digest
    for x in commodities.load_verified(root)["forward_trial"]["rows"]:
        rec = dict(family="commodities", group="商品方向", id=x["id"], window=x["window"], unit="布里尔分数",
                   metric="brier", target="登记合约与口径的方向", registered_at=x["issued_at"],
                   registration_evidence=commodity_receipts[(x["source_sha256"], x["issued_at"])],
                   input_sha256=x["source_sha256"], day=x.get("outcome_on"), status="pending")
        if x["settled"]:
            rec.update(status="scored" if x["score_eligible"] else "settled_outside_full_window",
                       settled_at=x.get("first_received_at"), outcome_evidence=x.get("outcome_snapshot_sha256"))
            if x.get("model_brier") is not None:
                rec.update(errors(rec, int(x["actual_up"]), x["p_up"], x["p_baseline"], "brier",
                                  x["model_brier"], x["baseline_brier"]))
        rows.append(rec)
    return rows


def summarize(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["family"], row["group"], row["window"], row["unit"], row["metric"])].append(row)
    output = []
    for (family, group, window, unit, metric), items in sorted(grouped.items()):
        decided = [i for i in items if i["status"] != "pending"]
        measured = [i for i in items if "model_error" in i]
        by_day = defaultdict(list)
        for x in measured:
            by_day[x["day"]].append(x)
        avg = lambda errors: math.sqrt(mean(errors)) if metric == "squared" else mean(errors)
        scores = [
            {"day": day, "n": len(members),
             "candidate": avg([x["model_error"] for x in members]),
             "baseline": avg([x["baseline_error"] for x in members])}
            for day, members in sorted(by_day.items())
        ]
        output.append({
            "family": family, "group": group, "window": window, "unit": unit,
            "metric": "rmse" if metric == "squared" else metric,
            "registered": len(items), "settled": len(decided), "pending": len(items) - len(decided),
            "protocol_scored": sum(i["status"] == "scored" for i in items),
            "full_window_scored": sum(i["status"] == "scored" and i["window"] != "nowcast" for i in items),
            "outside_full_window": sum(i["status"] == "settled_outside_full_window" or
                                       i["status"] == "scored" and i["window"] == "nowcast" for i in items),
            "paired_outcomes": len(measured), "terminal_dates": len(scores), "score_by_target_day": scores,
        })
    return output


def evidence(rows):
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    return {
        "capture_edition": "2026-12-02_1800",
        "code_and_data_revision": "1a5d3c1d7c1c924fed47a5a6c743c217e1b34204",
        "scope": "All six retained non-equity forward ledgers. No historical model was refitted.",
        "row_count": len(rows),
        "row_list_sha256": hashlib.sha256(payload).hexdigest(),
        "summary": summarize(rows),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="Root of the specified immutable source revision")
    parser.add_argument("--rows", action="store_true", help="Emit the entire registered denominator and receipts")
    parser.add_argument("--check", action="store_true", help="Compare recomputation with the retained evidence")
    args = parser.parse_args()
    root = args.repo.resolve()
    load_modules(root)
    trial_rows = audit(root)
    summary = evidence(trial_rows)
    if args.check:
        expected = json.loads(Path(__file__).with_name("evidence.json").read_bytes())
        if summary != expected:
            raise SystemExit("The retained evidence differs from the recomputed entries or metrics.")
        print(f"Verified {summary['row_count']} entries across {len(summary['summary'])} groups.")
    else:
        print(json.dumps(trial_rows if args.rows else summary, ensure_ascii=False, indent=2, allow_nan=False))

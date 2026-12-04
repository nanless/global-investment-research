"""Register the stock news overlay on a sealed price trial before its original deadline."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

if __package__:
    from . import equity_challenger_trials as trials, stock_news_trial
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import equity_challenger_trials as trials
    import stock_news_trial
    from state_transaction import install_locked, state_read_lock, state_write_lock

POLICY = Path("equity/state/policy_calendar.json")


def _raw(root, folder, digest):
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("新闻试验原件摘要无效")
    raw = (root / trials.DIRECTORY / folder / f"{digest}.json").read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("新闻试验原件与登记摘要不同")
    return raw


def make_record(root, base_id, base, raw, at, *, updates=None, frozen=None):
    if base["layer"] != "stock" or "experiment" in base:
        return None
    market, origin = base["market"], base["origin"]
    clock_version = base.get("clock_version", 1)
    deadline = trials.deadline(market, origin, base["calendar_rules"], clock_version)
    deadline = min(deadline, trials.old.stamp(base["latest_issue"]))
    if at < trials.old.stamp(base["issued_at"]) or at >= deadline:
        return None
    calendar = json.loads(raw)
    model_raw = _raw(root, "models", base["model_sha256"])
    if calendar["edition_id"] != json.loads(model_raw)["edition_id"]:
        return None
    cutoff = trials.old.stamp(calendar["as_of_cst"])
    if cutoff > at:
        return None
    version, forecasts, prices = trials.parse_model(root, "stock", model_raw)
    packets = trials.trial_materials(root, raw, at, frozen=frozen)
    experiment = trials.sealed_experiment(raw, at, clock_version, packets=packets, frozen=False,
                                         original_protocol=frozen["protocol"] if frozen is not None else None)
    packet = trials.make_batch("stock", market, origin, forecasts.get(("stock", market, origin), []), prices,
                               (base["model_sha256"], model_raw, version), at, base["calendar_rules"],
                               clock_version, experiment, news_calendar_raw=raw, news_packets=packets)
    if packet is None:
        return None
    rows = {}
    for idx, row in enumerate(packet["rows"]):
        variant = row.get("news_trial")
        original = {k: v for k, v in row.items() if k != "news_trial"}
        if original != base["rows"][idx]:
            raise ValueError("新闻附加登记和原始首发的预测行不一致")
        if variant:
            rows[str(idx)] = variant
    if not rows or len(packet["rows"]) != len(base["rows"]):
        raise ValueError("新闻附加登记没有完整的可比对象")
    if updates is not None:
        for material in packets.values():
            trials.store_object(root, "news_inputs", None, updates, raw=material)
    return {"base_sha256": base_id, "calendar_sha256": sha256(raw).hexdigest(),
            "issued_at": packet["issued_at"], "latest_issue": packet["latest_issue"],
            "experiment": experiment, "rows": rows}


def append_open(root, bases, at, updates):
    """Prepare attachments for the same atomic state transaction as the regular forecast refresh."""
    supplements = trials.saved_records(root, "news_registrations")
    known = {record["base_sha256"] for record in supplements.values()}
    raw = None
    for digest, base in bases.items():
        if (digest in known or base["layer"] != "stock" or "experiment" in base
                or at < trials.old.stamp(base["issued_at"]) or at >= trials.old.stamp(base["latest_issue"])):
            continue
        if raw is None:
            raw = (root / POLICY).read_bytes()
        record = make_record(root, digest, base, raw, at, updates=updates)
        if record is not None:
            path = root / trials.DIRECTORY / "news_inputs" / (record["calendar_sha256"] + ".json")
            if path.exists() and path.read_bytes() != raw:
                raise ValueError("已存的政策日历原件摘要不符")
            if not path.exists():
                updates[path] = raw
            key = trials.store_object(root, "news_registrations", record, updates)
            supplements[key] = record
    return supplements


def register(root):
    """Use the actual clock. Existing baseline registrations, forecast counts and outcome bytes stay immutable."""
    with state_write_lock(root):
        updates = {}
        result = append_open(root, trials.saved_records(root, "registrations"), datetime.now(timezone.utc), updates)
        if updates:
            install_locked(root, list(updates.items()))
        return result


def report(root, *, verify=True):
    """Replay the attachment against its own source and reuse the original settlement observations."""
    with state_read_lock(root):
        if verify:
            trials.check(root)
        bases = trials.saved_records(root, "registrations")
        outcomes = trials.saved_records(root, "outcomes")
        supplements = trials.saved_records(root, "news_registrations")
        seen = set()
        for record in supplements.values():
            digest = record["base_sha256"]
            if digest in seen or digest not in bases or "experiment" in bases[digest]:
                raise ValueError("新闻批次缺少唯一的基础首发记录")
            seen.add(digest)
            base = bases[digest]
            at = trials.old.stamp(record["issued_at"])
            raw = _raw(root, "news_inputs", record["calendar_sha256"])
            if verify and make_record(root, digest, base, raw, at, frozen=record["experiment"]) != record:
                raise ValueError("新闻附加登记与首发原始输入复算不同")
            rows = [{**row, **({"news_trial": record["rows"][str(i)]} if str(i) in record["rows"] else {})}
                    for i, row in enumerate(base["rows"])]
            bases[digest] = {**base, "experiment": record["experiment"], "rows": rows,
                             "issued_at": record["issued_at"]}
        for packet in outcomes.values():
            if packet["batch_sha256"] not in seen:
                continue
            base = bases[packet["batch_sha256"]]
            raw = _raw(root, "models", packet["settlement_model_sha256"])
            _, _, prices = trials.parse_model(root, "stock", raw)
            for item in packet["outcomes"]:
                row = base["rows"][item["row"]]
                if "news_trial" in row and item["status"] == "已结算":
                    stable = packet.get("evidence_version") == trials.EVIDENCE_VERSION
                    known = packet["price_cutoff"] if stable else packet["settled_at"]
                    replay = trials.settle_one(base, row, prices, trials.old.stamp(known), packet["calendar_rules"], stable=stable)
                    if not replay or replay["outcome"] != item["outcome"]:
                        raise ValueError("附加试验与原预测结算不一致")
                    item["news_trial_execution_return"] = replay["news_trial_execution_return"]
        output = stock_news_trial.report(bases, outcomes)
        output["attached_batches"] = len(supplements)
        stamps = [trials.old.stamp(r["issued_at"]) for r in supplements.values()]
        output["last_attachment_at"] = max(stamps).isoformat() if stamps else None
        output["attached_rows"] = sum(len(r["rows"]) for r in supplements.values())
        output["attachments"] = [
            {"digest": digest, "market": bases[rec["base_sha256"]]["market"],
             "origin": bases[rec["base_sha256"]]["origin"], "issued_at": rec["issued_at"],
             "latest_issue": rec["latest_issue"], "rows": len(rec["rows"]),
             **({"us_issue_window": trials.equity_trial_clock.us_issue_window(bases[rec["base_sha256"]])}
                if bases[rec["base_sha256"]]["market"] == "us-stock" else {})}
            for digest, rec in sorted(supplements.items(), key=lambda item: (item[1]["issued_at"], item[0]))
        ]
        return output


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("register", "check"))
    args = cli.parse_args()
    if args.action == "register":
        register(trials.ROOT)
    print(json.dumps(report(trials.ROOT), ensure_ascii=False, indent=2))

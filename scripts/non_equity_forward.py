"""基金折溢价的事前试验：固定下一次常规交易日及其收盘和净值口径。"""

from __future__ import annotations

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

if __package__:
    from . import non_equity_funds as funds
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import non_equity_funds as funds
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = funds.ROOT
DIR = Path("equity/state/non_equity_fund_trials")


def file_hash(raw):
    return sha256(raw).hexdigest()


def checked_file(path):
    data = path.read_bytes()
    if file_hash(data) != path.with_suffix(".sha256").read_text().strip():
        raise ValueError("首发预测或结算的摘要不符")
    return json.loads(data)


def save(root, path, record):
    buf = funds.quotes.encoded(record)
    install_locked(
        root,
        [(path, buf), (path.with_suffix(".sha256"), (file_hash(buf) + "\n").encode())],
    )


def propose(snapshot, raw_sha, registered):
    received = datetime.fromisoformat(snapshot["captured_at"])
    if registered.tzinfo is None or registered < received:
        raise ValueError("登记早于收到行情")
    groups = {}
    for row in snapshot["rows"]:
        test = row["test"]
        venue = row["venue"]
        start = row["goal"]
        if row["premium_pct"] is None or test["candidate"] is None or test["n"] < 20:
            continue
        day = funds.following(venue, start, snapshot["rules"])
        zone = ZoneInfo(funds.VENUES[row["channel"]][2])
        deadline = datetime.combine(
            datetime.fromisoformat(day).date(), funds.CLOCK[venue], zone
        )
        if registered >= deadline:
            continue
        key = (venue, day)
        group = groups.setdefault(
            key,
            {
                "version": 1,
                "registered_at": registered.isoformat(),
                "venue": venue,
                "base_day": start,
                "target_day": day,
                "input_sha256": raw_sha,
                "deadline": deadline.isoformat(),
                "entries": [],
            },
        )
        group["entries"].append(
            {
                "code": row["code"],
                "name": row["name"],
                "base_close": row["close"],
                "base_nav": row["reported_nav"],
                "model_premium_pct": test["candidate"],
                "baseline_premium_pct": row["premium_pct"],
                "n_backtest": test["n"],
            }
        )
    return groups


def register(root):
    with state_write_lock(root):
        digest = json.loads((root / funds.DIR / "latest.json").read_bytes())["sha256"]
        data = funds.evaluate(funds.read_frozen(root, digest))
        groups = propose(data, digest, datetime.now(funds.CST).replace(microsecond=0))
        cache = {digest: data}
        added = 0
        for (venue, day), record in groups.items():
            path = root / DIR / "registrations" / venue / (day + ".json")
            if path.exists():
                first = recheck_registration(root, path, cache)
                recorded = {e["code"] for e in first["entries"]}
                for prior in path.parent.glob(day + "_*.json"):
                    recorded.update(
                        e["code"]
                        for e in recheck_registration(root, prior, cache)["entries"]
                    )
                entries = [e for e in record["entries"] if e["code"] not in recorded]
                if not entries:
                    continue
                record = {
                    **record,
                    "entries": entries,
                    "initial_sha256": file_hash(path.read_bytes()),
                }
                path = path.with_name(day + "_" + digest + ".json")
            save(root, path, record)
            added += len(record["entries"])
        return added


def recheck_registration(root, path, cache):
    record = checked_file(path)
    digest = record["input_sha256"]
    if digest not in cache:
        cache[digest] = funds.evaluate(funds.read_frozen(root, digest))
    expected = propose(
        cache[digest], digest, datetime.fromisoformat(record["registered_at"])
    )
    day = record["target_day"]
    original = expected.get((path.parent.name, day))
    if original is not None and "initial_sha256" in record:
        first = path.with_name(day + ".json")
        if (
            path.name != day + "_" + digest + ".json"
            or not first.is_file()
            or record["initial_sha256"] != file_hash(first.read_bytes())
            or datetime.fromisoformat(record["registered_at"])
            < datetime.fromisoformat(checked_file(first)["registered_at"])
        ):
            raise ValueError("补充基金预测须关联同交易日首发回执")
        selected = {e["code"] for e in record["entries"]}
        original = {
            **original,
            "entries": [e for e in original["entries"] if e["code"] in selected],
            "initial_sha256": record["initial_sha256"],
        }
    elif path.stem != day:
        raise ValueError("基金预测与目标交易日不符")
    if not record["entries"] or record != original:
        raise ValueError("基金首发溢价预测与冻结数据重算不符")
    return record


def observations(record, dataset):
    if datetime.fromisoformat(dataset["captured_at"]) <= datetime.fromisoformat(
        record["registered_at"]
    ):
        return {}
    goal = record["target_day"]
    outcomes = {}
    for row in dataset["rows"]:
        if row["venue"] != record["venue"] or row["goal"] < goal:
            continue
        if not funds.quote_sessions.closing_quote_available(
            goal, row["venue"], dataset["quote_cutoff"], dataset["rules"]
        ):
            continue
        p = funds.verified_series(row["price"], goal).get(goal)
        a = funds.verified_series(row["alternate"], goal).get(goal)
        if not p or not a or not funds.close_match(p, a, row["currency"]):
            continue
        navs = [
            nav
            for rec in row["nav"]
            if (nav := funds.verified_series(rec, goal).get(goal)) is not None
        ]
        if not navs or max(navs) - min(navs) > max(0.000051, max(navs) * 0.000001):
            continue
        # Retrospective split-adjusted price histories cannot represent a pre-split settlement.
        if any(
            goal < day <= row["goal"] for day in row["price"].get("split_dates", [])
        ):
            continue
        outcomes[row["code"]] = (100 * (p / navs[-1] - 1), p, navs[-1])
    return outcomes


def payoff(entry, observation):
    actual, price, nav = observation
    return {
        "code": entry["code"],
        "realized_premium_pct": actual,
        "close": price,
        "nav": nav,
        "absolute_error_pp": abs(entry["model_premium_pct"] - actual),
        "baseline_error_pp": abs(entry["baseline_premium_pct"] - actual),
    }


def publisher(url):
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        return None
    parts = host.split(".")
    two = ".".join(parts[-2:])
    domain = (
        ".".join(parts[-3:]) if two in {"com.cn", "com.hk", "co.uk", "org.uk"} else two
    )
    groups = {
        "gtimg.cn": "tencent",
        "gtimg.com": "tencent",
        "qq.com": "tencent",
        "tencent.com": "tencent",
        "yahoo.com": "yahoo",
        "yahooapis.com": "yahoo",
        "yimg.com": "yahoo",
        "sina.com.cn": "sina",
        "sina.cn": "sina",
        "sinajs.cn": "sina",
        "sina.com": "sina",
    }
    return groups.get(domain, domain)


def received_evidence(source, field, digest, dataset, registered, goal, venue):
    if not source or not source.get("url") or source.get("issue"):
        return None
    captured = datetime.fromisoformat(dataset["captured_at"])
    received = datetime.fromisoformat(source.get("received_at", dataset["captured_at"]))
    if received.tzinfo is None or not registered < received <= captured:
        return None
    if field.startswith("nav."):
        zone = next(ZoneInfo(z) for v, c, z in funds.VENUES.values() if v == venue)
        if received.astimezone(zone).date().isoformat() < goal:
            return None
    elif not funds.quote_sessions.closing_quote_available(
        goal, venue, received.isoformat(), dataset["rules"]
    ):
        return None
    value = funds.verified_series(source, goal).get(goal)
    provider = publisher(source["url"])
    if value is None or provider is None:
        return None
    return {
        "field": field,
        "snapshot_sha256": digest,
        "publisher": provider,
        "url": source["url"],
        "received_at": received.isoformat(),
        "response_sha256": source.get("response_sha256"),
        "value": value,
    }


def joined_outcomes(record, archives, cutoff):
    """Freeze the first agreeing two-publisher close and first nonconflicting dated NAV."""
    registered = datetime.fromisoformat(record["registered_at"])
    goal = record["target_day"]
    venue = record["venue"]
    codes = {e["code"] for e in record["entries"]}
    work = {
        code: {"available_prices": {}, "close": None, "nav": None} for code in codes
    }
    outcomes = {}
    for digest, dataset in archives:
        if len(outcomes) == len(work):
            break
        captured = datetime.fromisoformat(dataset["captured_at"])
        if (
            not registered < captured <= cutoff
            or not funds.quote_sessions.closing_quote_available(
                goal, venue, dataset["quote_cutoff"], dataset["rules"]
            )
        ):
            continue
        for row in dataset["rows"]:
            code = row["code"]
            if (
                code not in work
                or code in outcomes
                or row["venue"] != venue
                or row["goal"] < goal
            ):
                continue
            if any(
                goal < s <= row["goal"] for s in row["price"].get("split_dates", [])
            ):
                continue
            state = work[code]

            def get(source, field):
                return received_evidence(
                    source, field, digest, dataset, registered, goal, venue
                )

            if state["close"] is None:
                sources = [("price", row["price"]), ("alternate", row["alternate"])]
                hist = row.get("historical_alternate")
                if hist:
                    sources.extend(
                        (f"historical_alternate.{i}", s)
                        for i, s in enumerate(
                            hist if isinstance(hist, list) else [hist]
                        )
                    )
                if row.get("long_price"):
                    sources.append(("long_price", row["long_price"]))
                # A publisher can change its price until two independently sourced closes agree.
                # Multiple endpoints of one publisher remain one vote.
                batch = {}
                for field, source in sources:
                    evidence = get(source, field)
                    if evidence:
                        batch.setdefault(evidence["publisher"], []).append(evidence)
                for key, items in batch.items():
                    if all(
                        funds.close_match(
                            items[0]["value"], x["value"], row["currency"]
                        )
                        for x in items
                    ):
                        previous = state["available_prices"].get(key)
                        if previous is None or previous["value"] != items[0]["value"]:
                            state["available_prices"][key] = items[0]
                    else:
                        state["available_prices"].pop(key, None)
                votes = list(state["available_prices"].values())
                if len(votes) >= 2 and all(
                    funds.close_match(a["value"], b["value"], row["currency"])
                    for i, a in enumerate(votes)
                    for b in votes[i + 1 :]
                ):
                    votes.sort(
                        key=lambda e: (
                            e["field"] != "price",
                            e["received_at"],
                            e["publisher"],
                        )
                    )
                    state["close"] = votes[:2]
            if state["nav"] is None:
                navs = [
                    ev for i, s in enumerate(row["nav"]) if (ev := get(s, f"nav.{i}"))
                ]
                if navs:
                    vs = [v["value"] for v in navs]
                    if max(vs) - min(vs) <= max(0.000051, max(vs) * 0.000001):
                        state["nav"] = navs
            if state["close"] and state["nav"]:
                p = state["close"][0]["value"]
                n = state["nav"][-1]["value"]
                outcomes[code] = (
                    digest,
                    (100 * (p / n - 1), p, n),
                    {"close": state["close"], "nav": state["nav"]},
                )
    return outcomes


def all_archives(root, cache):
    for path in (root / funds.DIR).glob("*.json"):
        if path.name == "latest.json" or path.stem in cache:
            continue
        cache[path.stem] = funds.evaluate(funds.read_frozen(root, path.stem))
    return sorted(
        cache.items(), key=lambda p: (datetime.fromisoformat(p[1]["captured_at"]), p[0])
    )


def resolve(root):
    with state_write_lock(root):
        # Retried settlements use the earliest qualifying receipt, including archived observations.
        cache = {}
        chronological = all_archives(root, cache)
        cutoff = datetime.now(funds.CST)
        added = 0
        for path in sorted((root / DIR / "registrations").glob("*/*.json")):
            record = recheck_registration(root, path, cache)
            obs = joined_outcomes(record, chronological, cutoff)
            for entry in record["entries"]:
                code = entry["code"]
                dest = (
                    root
                    / DIR
                    / "outcomes"
                    / record["venue"]
                    / record["target_day"]
                    / (code + ".json")
                )
                if code not in obs or dest.exists():
                    continue
                save(
                    root,
                    dest,
                    {
                        "version": 2,
                        "evidence": obs[code][2],
                        "input_sha256": obs[code][0],
                        "registration_sha256": file_hash(path.read_bytes()),
                        "recorded_at": datetime.now(funds.CST).isoformat(
                            timespec="seconds"
                        ),
                        "result": payoff(entry, obs[code][1]),
                    },
                )
                added += 1
        return added


def physical_gold_trial(rows, known_at=None):
    """Compare the frozen paired forecasts, weighting complete target dates equally."""
    if known_at is not None and (known_at.tzinfo is None or known_at.utcoffset() is None):
        raise ValueError("黄金基金试验的复核截点需要时区")
    groups = {}
    last_receipt = None
    for row in rows:
        if row["exposure"] not in {"实物黄金敞口", "实物黄金担保证券"}:
            continue
        registered = datetime.fromisoformat(row["registered_at"])
        if known_at is not None and registered > known_at:
            continue
        last_receipt = max(last_receipt, registered) if last_receipt else registered
        bucket = groups.setdefault(row["target_day"], {"registered": 0, "errors": [], "receipts": set(), "codes": []})
        bucket["registered"] += 1
        bucket["codes"].append(row["code"])
        bucket["receipts"].add((row["registration_path"], row["source_sha256"]))
        outcome = row["outcome"]
        if outcome is None or (known_at is not None and datetime.fromisoformat(row["recorded_at"]) > known_at):
            continue
        last_receipt = max(last_receipt, datetime.fromisoformat(row["recorded_at"]))
        bucket["errors"].append((outcome["absolute_error_pp"], outcome["baseline_error_pp"]))
    dates = []
    for day, group in sorted(groups.items()):
        errors = group["errors"]
        complete = len(errors) == group["registered"]
        dates.append({
            "target_day": day, "registered": group["registered"], "settled": len(errors),
            "codes": sorted(group["codes"]), "receipts": sorted(group["receipts"]),
            "model_mae_pp": mean(e[0] for e in errors) if complete else None,
            "baseline_mae_pp": mean(e[1] for e in errors) if complete else None,
        })
    complete = [row for row in dates if row["model_mae_pp"] is not None]
    return {
        "dates": dates, "complete_days": len(complete),
        "last_receipt": last_receipt.isoformat() if last_receipt else None,
        "model_mae_pp": mean(row["model_mae_pp"] for row in complete) if complete else None,
        "baseline_mae_pp": mean(row["baseline_mae_pp"] for row in complete) if complete else None,
    }


def load_verified(root):
    rows = []
    cache = {}
    archives = None
    known = set()
    with state_read_lock(root):
        for path in sorted((root / DIR / "registrations").glob("*/*.json")):
            rec = recheck_registration(root, path, cache)
            reg_hash = file_hash(path.read_bytes())
            joined_cache = {}
            exposures = {
                row["code"]: row["exposure"] for row in cache[rec["input_sha256"]]["rows"]
                if row["venue"] == rec["venue"]
            }
            for e in rec["entries"]:
                dst = (
                    root
                    / DIR
                    / "outcomes"
                    / rec["venue"]
                    / rec["target_day"]
                    / (e["code"] + ".json")
                )
                if dst in known:
                    raise ValueError("同一基金同一目标交易日出现多条首发")
                known.add(dst)
                outcome = None
                if dst.is_file():
                    receipt = checked_file(dst)
                    dg = receipt["input_sha256"]
                    if dg not in cache:
                        cache[dg] = funds.evaluate(funds.read_frozen(root, dg))
                    proof = None
                    if receipt.get("version", 1) == 2:
                        if archives is None:
                            archives = all_archives(root, cache)
                        at = receipt["recorded_at"]
                        if at not in joined_cache:
                            joined_cache[at] = joined_outcomes(
                                rec, archives, datetime.fromisoformat(at)
                            )
                        evidence = joined_cache[at].get(e["code"])
                        if (
                            not evidence
                            or evidence[0] != dg
                            or evidence[2] != receipt["evidence"]
                        ):
                            raise ValueError("结算来源、单位或最早可复核回执不符")
                        _, result, proof = evidence
                    elif receipt.get("version", 1) == 1:
                        result = observations(rec, cache[dg]).get(e["code"])
                    else:
                        raise ValueError("未知基金结算版本")
                    if (
                        not result
                        or payoff(e, result) != receipt["result"]
                        or receipt["registration_sha256"] != reg_hash
                        or datetime.fromisoformat(receipt["recorded_at"])
                        < datetime.fromisoformat(cache[dg]["captured_at"])
                    ):
                        raise ValueError("基金到期结算与双源行情或首发不符")
                    outcome = (
                        {**receipt["result"], "evidence": proof}
                        if proof
                        else receipt["result"]
                    )
                rows.append(
                    {
                        **e,
                        "venue": rec["venue"],
                        "base_day": rec["base_day"],
                        "target_day": rec["target_day"],
                        "registered_at": rec["registered_at"],
                        "exposure": exposures[e["code"]],
                        "registration_path": path.relative_to(root).as_posix(),
                        "source_sha256": rec["input_sha256"],
                        "recorded_at": receipt["recorded_at"] if outcome is not None else None,
                        "outcome": outcome,
                    }
                )
        if set((root / DIR / "outcomes").glob("*/*/*.json")) - known:
            raise ValueError("到期记录缺少对应的首发判断")
    return {"rows": rows, "settled": sum(r["outcome"] is not None for r in rows),
            "physical_gold": physical_gold_trial(rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("register", "settle", "verify"))
    command = parser.parse_args().command
    if command == "register":
        print("新增登记", register(ROOT))
    if command == "settle":
        print("新增结算", resolve(ROOT))
    result = load_verified(ROOT)
    print("已登记", len(result["rows"]), "已结算", result["settled"])

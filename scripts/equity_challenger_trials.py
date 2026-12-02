"""Record competing equity probabilities before the next session and settle matched outcomes."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timezone
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
from math import isfinite
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

if __package__:
    from . import equity_forward_trial as old
    from . import equity_trial_clock, quote_sessions, stock_news_trial
    from .equity_market_challenger import interval_score
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import equity_forward_trial as old
    import equity_trial_clock, quote_sessions, stock_news_trial
    from equity_market_challenger import interval_score
    from state_transaction import install_locked, state_read_lock, state_write_lock


UTC = timezone.utc  # noqa: UP017 - system Python compatibility
ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = Path("equity/state/challenger_trials")
MODULES = {
    "market": "equity_market_challenger",
    "sector": "equity_sector_challenger",
    "stock": "equity_stock_challenger",
    "funding": "equity_funding_study",
}
PROBABILITIES = ("probability", "legacy_probability", "baseline_probability")
INTERVALS = ("candidate_interval", "baseline_interval")
MARKET_STATE = Path("equity/state/market_state.json")


def encoded(doc):
    return (
        json.dumps(
            doc,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode()


def model_path(layer):
    return Path("equity/state") / (
        ("equity_funding_study" if layer == "funding" else layer + "_challenger")
        + ".json"
    )


def parse_model(root, layer, raw):
    name = MODULES[layer]
    module = (
        import_module("." + name, __package__) if __package__ else import_module(name)
    )
    report = json.loads(raw)
    version = str(report.get("method_version", report.get("version", "")))
    if not version:
        raise ValueError(f"{layer} 方法缺少版本")
    markets, forecasts = {}, {}
    for row in module.trial_series(root, report):
        key = (layer, row["market"], row["key"], row["basis"])
        seq = row["series"]
        values = {d: (v, b) for d, v, b in seq}
        dates = row.get("calendar") or list(values)
        if (
            key in markets
            or list(dates) != sorted(set(dates))
            or list(values) != sorted(set(values))
            or len(values) != len(seq)
            or values.keys() - set(dates)
        ):
            raise ValueError("交易日或观察对象重复、日历不相容")
        markets[key] = (list(dates), values)
    seen = set()
    for item in module.trial_rows(root, report):
        row = {k: v for k, v in item.items() if k not in ("series", "calendar")}
        ident = (row["market"], row["key"], row["target"], row["horizon"])
        if (
            ident in seen
            or row["market"] not in quote_sessions.CASH_QUOTE_SESSIONS
            or (layer, row["market"], row["key"], row["basis"]) not in markets
        ):
            raise ValueError("前瞻标的重复或缺少同口径价格")
        seen.add(ident)
        if (
            row["target"] not in ("absolute", "excess", "interval")
            or type(row["horizon"]) is not int
            or not 1 <= row["horizon"] <= 60
        ):
            raise ValueError("预测目标或期限无效")
        if row["target"] == "interval":
            if (
                layer != "market"
                or row["horizon"] != 5
                or not all(
                    isinstance(row[k], (tuple, list))
                    and len(row[k]) == 2
                    and all(type(x) in (int, float) and isfinite(x) for x in row[k])
                    and row[k][0] <= row[k][1]
                    for k in INTERVALS
                )
            ):
                raise ValueError("风险区间须含两套有效的上下限")
        elif not all(
            type(row[k]) in (int, float) and isfinite(row[k]) and 0 <= row[k] <= 1
            for k in PROBABILITIES
        ):
            raise ValueError("三种待比较的方法必须给出同口径概率")
        forecasts.setdefault((layer, row["market"], row["origin"]), []).append(row)
    return version, forecasts, markets


def load_models(root):
    reports, forecasts, markets = {}, {}, {}
    for layer in MODULES:
        raw = (root / model_path(layer)).read_bytes()
        version, rows, obs = parse_model(root, layer, raw)
        reports[layer] = (sha256(raw).hexdigest(), raw, version)
        forecasts.update(rows)
        markets.update(obs)
    return reports, forecasts, markets


# Cash exchanges' first order, ATS pre-market, or block window, local time
# (`at < limit` strictly requires registration before the window opens, e.g. <=07:59:59).
# European composite venues retain the restrictive midnight rule. A named version
# preserves the stricter midnight deadline used by the first sealed batches.
CLOCK_VERSION = 2
EARLY_WINDOWS = {
    "jp-stock": (
        time(8),
        "https://www.jpx.co.jp/english/equities/trading/domestic/01.html",
    ),
    # Covers both KRX pre-hours (08:00 KST) and Nextrade ATS pre-market (08:00 KST, FSC 2025-03-04).
    "kr-stock": (
        time(8),
        "https://www.fsc.go.kr/eng/pr010101/83967",
    ),
    "tw-stock": (time(8), "https://www.twse.com.tw/en/products/system/trading.html"),
    "in-stock": (
        time(8, 45),
        "https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_FAQs_on_Block_Deal.pdf",
    ),
}


def deadline(market, origin, rules, clock_version=CLOCK_VERSION):
    if clock_version not in (1, 2, equity_trial_clock.STRICT_US_CLOCK_VERSION):
        raise ValueError("未知登记时钟版本")
    first = old.next_session(market, origin, rules)
    if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION:
        if market != "us-stock":
            raise ValueError("美股严格登记时钟不能用于其他市场")
        return equity_trial_clock.strict_us_deadline(first)
    if market in old.ZONES:
        return old.issue_deadline(market, first)
    local = (
        EARLY_WINDOWS.get(market, (time.min, None))[0]
        if clock_version == 2
        else time.min
    )
    return datetime.combine(
        date.fromisoformat(first),
        local,
        ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0]),
    )


def registration_clock(market, origin, registered_at, rules):
    """Choose the applicable policy when first recording a batch; keep its version on replay."""
    strict = equity_trial_clock.STRICT_US_CLOCK_VERSION
    if market == "us-stock" and registered_at < deadline(market, origin, rules, strict):
        return strict
    return CLOCK_VERSION


def make_batch(
    layer,
    market,
    origin,
    rows,
    market_data,
    model,
    at,
    rules,
    clock_version=CLOCK_VERSION,
    experiment=None,
):
    limit = deadline(market, origin, rules, clock_version)
    if at >= limit or not quote_sessions.closing_quote_available(
        origin, market, at.isoformat(), rules
    ):
        return None
    records = []
    event_forecasts = {}
    if experiment is not None:
        if layer != "stock" or experiment.get("protocol") != stock_news_trial.protocol_for_clock(clock_version):
            raise ValueError("未知个股新闻试验方案")
        event_cutoff = old.stamp(experiment["cutoff"])
        if event_cutoff > at:
            raise ValueError("个股新闻试验资料截点晚于登记")
        visible = stock_news_trial.eligible_events({"event_records": experiment["events"]}, event_cutoff.isoformat())
        if visible != experiment["events"]:
            raise ValueError("个股新闻试验含未确认、重复或登记时尚不可知事件")
        event_forecasts = stock_news_trial.forecasts(rows, visible)
    for row in rows:
        _, prices = market_data[(layer, market, row["key"], row["basis"])]
        values = prices.get(origin)
        if (
            not values
            or not valid_price(values[0])
            or (row["target"] == "excess" and not valid_price(values[1]))
        ):
            continue
        fields = (
            "key",
            "name",
            "basis",
            "target",
            "horizon",
            *(INTERVALS if row["target"] == "interval" else PROBABILITIES),
        )
        records.append(
            {
                **{k: row[k] for k in fields},
                **({"news_trial": event_forecasts[(row["key"], row["horizon"])]}
                   if row["target"] == "absolute" and (row["key"], row["horizon"]) in event_forecasts else {}),
                "origin_price": values[0],
                "origin_benchmark": values[1],
            }
        )
    if not records:
        return None
    clock = {"clock_version": clock_version} if clock_version > 1 else {}
    return {
        **clock,
        **({"experiment": experiment} if experiment is not None else {}),
        "layer": layer,
        "market": market,
        "origin": origin,
        "issued_at": at.isoformat(timespec="seconds"),
        "latest_issue": limit.isoformat(),
        "calendar_rules": rules,
        "model_sha256": model[0],
        "method_version": model[2],
        "rows": sorted(records, key=lambda r: (r["key"], r["horizon"], r["target"])),
    }


def valid_price(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and value > 0
    )


def settle_one(batch, row, market_data, now, rules):
    source = market_data.get(
        (batch["layer"], batch["market"], row["key"], row["basis"])
    )
    origin = batch["origin"]
    if source:
        days, prices = source
    else:
        # A removed security still expires with its market. Never substitute a later trade.
        days = sorted(
            {
                d
                for (_, m, _, _), (calendar, _) in market_data.items()
                if m == batch["market"]
                for d in calendar
            }
        )
        prices = {}
    if origin not in days:
        return None
    offset = days.index(origin) + row["horizon"]
    if offset >= len(days):
        return None
    end = days[offset]
    if not quote_sessions.closing_quote_available(
        end, batch["market"], now.isoformat(), rules
    ):
        return None
    window = days[offset - row["horizon"] : offset + 1]
    required = 2 if row["target"] == "excess" else 1
    missing = [
        d
        for d in window
        if not all(valid_price(v) for v in (prices.get(d) or (None, None))[:required])
    ]
    start = prices.get(origin) or (None, None)
    finish = prices.get(end) or (None, None)
    excess = row["target"] == "excess"
    result = {"end": end, "start_prices": list(start), "end_prices": list(finish)}
    if missing:
        return {**result, "status": "持有期缺同口径收盘", "missing_sessions": missing}
    if not all(
        abs(v - ref) / ref < 1e-6
        for v, ref in [(start[0], row["origin_price"])]
        + ([(start[1], row["origin_benchmark"])] if excess else [])
    ):
        return {**result, "status": "起点价或复权口径修订"}
    threshold = finish[1] / start[1] if excess else 1
    relative = finish[0] / start[0] - threshold
    payout = relative * 100
    done = {**result, "status": "已结算", "return_pct": payout}
    if row["target"] == "interval":
        return {
            **done,
            "scores": [interval_score(row[k], payout) for k in INTERVALS],
            "covered": [row[k][0] <= payout <= row[k][1] for k in INTERVALS],
        }
    threshold = {"market": 1e-12, "sector": 1e-12, "stock": 1e-10, "funding": 0}[
        batch["layer"]
    ]
    if "news_trial" in row:
        # A forecast issued after the origin close cannot earn that close-to-close return.
        execution_return = finish[0] / prices[window[1]][0] - 1 if row["horizon"] > 1 else None
        done["news_trial_execution_return"] = execution_return
    return {**done, "outcome": int(relative > threshold)}


def saved_records(root, subdir):
    folder = root / DIRECTORY / subdir
    data = {}
    for p in sorted(folder.glob("*.json")):
        raw = p.read_bytes()
        if sha256(raw).hexdigest() != p.stem:
            raise ValueError("前瞻记录与首存摘要不符")
        data[p.stem] = json.loads(raw)
    return data


def summary(batches, results, late, at):
    split_us = any(
        equity_trial_clock.us_issue_window(batch) == equity_trial_clock.US_CLOCK_STRICT
        for batch in batches.values()
    )
    buckets = defaultdict(
        lambda: {"issued": 0, "scored": 0, "excluded": 0, "daily": defaultdict(list)}
    )
    closed = {}
    for packet in results.values():
        for item in packet["outcomes"]:
            key = (packet["batch_sha256"], item["row"])
            if key in closed:
                raise ValueError("同一判断重复结算")
            closed[key] = item
    for digest, batch in batches.items():
        us_window = equity_trial_clock.us_issue_window(batch) if split_us else ""
        for idx, r in enumerate(batch["rows"]):
            cell = buckets[
                (
                    batch["layer"],
                    batch["method_version"],
                    batch["market"],
                    r["target"],
                    r["horizon"],
                    us_window,
                )
            ]
            cell["issued"] += 1
            item = closed.pop((digest, idx), None)
            if not item:
                continue
            if item["status"] != "已结算":
                cell["excluded"] += 1
                continue
            cell["scored"] += 1
            metrics = (
                [*item["scores"], *item["covered"]]
                if r["target"] == "interval"
                else [(r[k] - item["outcome"]) ** 2 for k in PROBABILITIES]
            )
            cell["daily"][batch["origin"]].append(metrics)
    if closed:
        raise ValueError("结算找不到对应首发记录")
    rows = []
    for (layer, version, market, target, horizon, us_window), c in sorted(buckets.items()):
        daily = [list(map(mean, zip(*samples))) for samples in c["daily"].values()]
        losses = list(map(mean, zip(*daily))) if daily else []
        if target == "interval":
            new, base, covered, base_covered = losses or (None, None, None, None)
            metrics = {
                "interval_score": new,
                "baseline_interval_score": base,
                "coverage_pct": covered * 100 if covered is not None else None,
                "baseline_coverage_pct": base_covered * 100
                if base_covered is not None
                else None,
            }
        else:
            metrics = {
                "brier": losses or [None, None, None],
                "neutral_brier": 0.25 if c["scored"] else None,
            }
        rows.append(
            {
                "layer": layer,
                "method_version": version,
                "market": market,
                **({"us_issue_window": us_window} if us_window else {}),
                "target": target,
                "horizon": horizon,
                "issued": c["issued"],
                "scored": c["scored"],
                "excluded": c["excluded"],
                "distinct_scored_origins": len(c["daily"]),
                **metrics,
            }
        )
    return {
        "version": 2 if split_us else 1,
        "checked_at": at,
        "late_in_current_run": dict(sorted(late.items())),
        "groups": rows,
        "issued": sum(r["issued"] for r in rows),
        "scored": sum(r["scored"] for r in rows),
        "excluded": sum(r["excluded"] for r in rows),
    }


def store_object(root, folder, obj, updates):
    content = encoded(obj)
    digest = sha256(content).hexdigest()
    path = root / DIRECTORY / folder / (digest + ".json")
    if not path.exists():
        updates[path] = content
    return digest


def refresh(root=ROOT):
    with state_write_lock(root):
        reports, forecasts, observations = load_models(root)
        rules = json.loads((root / MARKET_STATE).read_bytes())["calendar_overrides"]
        at = datetime.now(UTC)
        batches = saved_records(root, "registrations")
        results = saved_records(root, "outcomes")
        existing = {
            (b["layer"], b["market"], b["origin"], b["method_version"])
            for b in batches.values()
        }
        closed = {
            (p["batch_sha256"], r["row"])
            for p in results.values()
            for r in p["outcomes"]
        }
        updates, late = {}, Counter()
        for (layer, market, origin), rows in sorted(forecasts.items()):
            model = reports[layer]
            if (layer, market, origin, model[2]) in existing:
                continue
            clock_version = registration_clock(market, origin, at, rules)
            experiment = None
            if layer == "stock":
                calendar = json.loads((root / "equity/state/policy_calendar.json").read_bytes())
                event_cutoff = min(at, old.stamp(calendar["as_of_cst"])).isoformat()
                experiment = {"protocol": stock_news_trial.protocol_for_clock(clock_version), "cutoff": event_cutoff,
                              "events": stock_news_trial.eligible_events(calendar, event_cutoff)}
            batch = make_batch(
                layer, market, origin, rows, observations, model, at, rules,
                clock_version, experiment=experiment,
            )
            if not batch:
                if at >= deadline(market, origin, rules):
                    late[market] += len(rows)
                continue
            digest = store_object(root, "registrations", batch, updates)
            batches[digest] = batch
            updates[root / DIRECTORY / "models" / (model[0] + ".json")] = model[1]
        for digest, batch in batches.items():
            outcomes = []
            for idx, row in enumerate(batch["rows"]):
                if (digest, idx) not in closed:
                    result = settle_one(batch, row, observations, at, rules)
                    if result:
                        outcomes.append({**result, "row": idx})
            if outcomes:
                current = reports[batch["layer"]]
                packet = {
                    "batch_sha256": digest,
                    "settled_at": at.isoformat(timespec="seconds"),
                    "settlement_model_sha256": current[0],
                    "calendar_rules": rules,
                    "outcomes": outcomes,
                }
                results[store_object(root, "outcomes", packet, updates)] = packet
                updates[root / DIRECTORY / "models" / (current[0] + ".json")] = current[
                    1
                ]
        report = summary(batches, results, late, at.isoformat(timespec="seconds"))
        if any("experiment" in batch for batch in batches.values()):
            report["stock_news_trial"] = stock_news_trial.report(batches, results)
        updates[root / DIRECTORY / "summary.json"] = encoded(report)
        supplement = import_module(".stock_news_supplement", __package__) if __package__ else import_module("stock_news_supplement")
        supplement.append_open(root, batches, at, updates)
        install_locked(root, list(updates.items()))
    return report


def check(root=ROOT):
    with state_read_lock(root):
        batches = saved_records(root, "registrations")
        outcomes = saved_records(root, "outcomes")
        report = json.loads((root / DIRECTORY / "summary.json").read_bytes())
        models = {r["model_sha256"] for r in batches.values()} | {
            p["settlement_model_sha256"] for p in outcomes.values()
        }
        for digest in models:
            if (
                not re.fullmatch("[a-f0-9]{64}", digest)
                or sha256(
                    (root / DIRECTORY / "models" / (digest + ".json")).read_bytes()
                ).hexdigest()
                != digest
            ):
                raise ValueError("前瞻模型原件摘要不符")

        @lru_cache(maxsize=1)
        def snapshot(layer, digest):
            raw = (root / DIRECTORY / "models" / (digest + ".json")).read_bytes()
            version, rows, prices = parse_model(root, layer, raw)
            return (digest, raw, version), rows, prices

        seen = set()
        for b in sorted(batches.values(), key=lambda b: b["model_sha256"]):
            layer, market, origin = b["layer"], b["market"], b["origin"]
            identity = (layer, market, origin, b["method_version"])
            if identity in seen:
                raise ValueError("同方法同起点重复首发")
            seen.add(identity)
            model, rows, observations = snapshot(layer, b["model_sha256"])
            batch = make_batch(
                layer,
                market,
                origin,
                rows.get((layer, market, origin), []),
                observations,
                model,
                old.stamp(b["issued_at"]),
                b["calendar_rules"],
                b.get("clock_version", 1), experiment=b.get("experiment"),
            )
            if batch != b:
                raise ValueError("开盘前原始判断与留档资料不符")
        for packet in sorted(
            outcomes.values(), key=lambda p: p["settlement_model_sha256"]
        ):
            b = batches[packet["batch_sha256"]]
            settled = old.stamp(packet["settled_at"])
            if settled < old.stamp(b["issued_at"]):
                raise ValueError("结算早于首发")
            _, _, observations = snapshot(b["layer"], packet["settlement_model_sha256"])
            for item in packet["outcomes"]:
                idx = item["row"]
                if type(idx) is not int or not 0 <= idx < len(b["rows"]):
                    raise ValueError("结算序号无效")
                expected = settle_one(
                    b, b["rows"][idx], observations, settled, packet["calendar_rules"]
                )
                if not expected or {**expected, "row": idx} != item:
                    raise ValueError("实际到期价格、结果与原始行情不同")
        expected = summary(
            batches, outcomes, report["late_in_current_run"], report["checked_at"]
        )
        if any("experiment" in batch for batch in batches.values()):
            expected["stock_news_trial"] = stock_news_trial.report(batches, outcomes)
        if expected != report:
            raise ValueError("前瞻汇总与逐项登记不符")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "check", "check-all", "news-trial", "review-news"))
    parser.add_argument("--case", type=Path, help="private prepared announcement case for review-news")
    parser.add_argument("--receipt", type=Path, help="original issuer response receipt for review-news")
    parser.add_argument("--raw", type=Path, help="original issuer HTML for review-news")
    args = parser.parse_args()
    if args.action == "review-news":
        if not all((args.case, args.receipt, args.raw)):
            parser.error("review-news requires --case, --receipt and --raw")
        preflight = import_module(".stock_news_preflight", __package__) if __package__ else import_module("stock_news_preflight")
        result = preflight.read(ROOT, args.case, args.receipt, args.raw, datetime.now(UTC))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(0)
    if any((args.case, args.receipt, args.raw)):
        parser.error("--case, --receipt and --raw require review-news")
    if args.action == "news-trial":
        supplement = import_module(".stock_news_supplement", __package__) if __package__ else import_module("stock_news_supplement")
        print(json.dumps(supplement.report(ROOT), ensure_ascii=False, indent=2))
        raise SystemExit(0)
    if args.action == "check-all":
        for name in (*MODULES.values(), "equity_sector_history"):
            module = (
                import_module("." + name, __package__)
                if __package__
                else import_module(name)
            )
            module.check(ROOT)
            print(f"{name} 已用留档资料重算", flush=True)
    doc = (refresh if args.action == "refresh" else check)()
    if args.action in {"check", "check-all"} and (ROOT / DIRECTORY / "news_registrations").is_dir():
        supplement = import_module(".stock_news_supplement", __package__) if __package__ else import_module("stock_news_supplement")
        supplement.report(ROOT, verify=True)
    print(
        f"事前登记 {doc['issued']} 项，已结算 {doc['scored']} 项，到期缺数或口径变化 {doc['excluded']} 项。"
    )

"""Issue immutable internal next-session forecasts before the open; settle from dated closing evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

if __package__:
    from . import (
        equity_stock_accuracy as stocks,
        equity_valuation_check as quotes,
        market_observations as observations,
        quote_sessions,
    )
    from .state_transaction import state_read_lock, state_write_lock, install_locked
else:
    import equity_stock_accuracy as stocks, equity_valuation_check as quotes, market_observations as observations, quote_sessions
    from state_transaction import state_read_lock, state_write_lock, install_locked

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = Path("equity/state/forward_trials")
ZONES = {
    "a-share": "Asia/Shanghai",
    "hk-stock": "Asia/Hong_Kong",
    "us-stock": "America/New_York",
}
EXTRA = {
    "sse_200w": ("a-share", "上证指数"),
    "csi300_200w": ("a-share", "沪深300"),
    "hsi_200d": ("hk-stock", "恒生指数"),
    "hstech_200d": ("hk-stock", "恒生科技"),
    "sp500_200d": ("us-stock", "标普500"),
}
METHOD = "raw-close-direction-v1"
DRAFT = "内部事前登记"
MAX_DELAY = 1


def stamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("时间戳必须有时区")
    return result


def digest(raw):
    return sha256(raw).hexdigest()


def source_bytes(root, kind, checksum):
    folders = {
        "model": stocks.ARCHIVE,
        "quotes": quotes.DIR,
        "markets": DIRECTORY / "inputs",
    }
    if not re.fullmatch(r"[a-f0-9]{64}", checksum):
        raise ValueError("无效来源摘要")
    if kind == "model":
        return stocks.frozen_bytes(root / stocks.ARCHIVE, checksum)
    raw = (root / folders[kind] / (checksum + ".json")).read_bytes()
    if digest(raw) != checksum:
        raise ValueError("来源摘要与已登记版本不符")
    return raw


def next_session(market, base, rules):
    current = date.fromisoformat(base)
    for _ in range(20):
        current += timedelta(days=1)
        day = current.isoformat()
        if quote_sessions.closing_quote_available(day, market, day, rules):
            return day
    raise ValueError("未找到下一交易日")


def issue_deadline(market, day):
    # Asian exchanges begin price discovery in opening auctions before 09:30.
    cutoff = {"a-share": time(9, 15), "hk-stock": time(9), "us-stock": time(9, 30)}[
        market
    ]
    return datetime.combine(date.fromisoformat(day), cutoff, ZoneInfo(ZONES[market]))


def model(series, calendar, anchor):
    """Fit the same observation lag as the live signal, with strictly matured training labels."""
    lookup = dict(series)
    index = calendar.index(anchor)
    available = [i for i, d in enumerate(calendar[: index + 1]) if d in lookup]
    if not available or index - available[-1] > MAX_DELAY:
        return None, "信号距收盘超过一个本地市场交易日"
    lag = index - available[-1]
    values = [lookup.get(d) for d in calendar[: index + 1]]
    missing = [0]
    for v in values:
        missing.append(missing[-1] + int(v is None))

    def complete(start, end):
        return start >= 0 and missing[end + 1] == missing[start]

    def up(i, j):
        return int(values[j] / values[i] > 1 + 1e-10)

    signal = index - lag
    if not complete(signal - stocks.LOOKBACK, signal):
        return None, "缺少连续二十日价格强弱输入"
    sign = up(signal - stocks.LOOKBACK, signal)
    n, wins, matching, same_wins = 0, 0, 0, 0
    last = None
    # A label from the anchor close itself is not in the estimation sample.
    for i in range(stocks.LOOKBACK + lag, index - 1):
        first = i - lag - stocks.LOOKBACK
        if not complete(first, i + 1):
            continue
        y = up(i, i + 1)
        n += 1
        wins += y
        if up(first, i - lag) == sign:
            matching += 1
            same_wins += y
        last = calendar[i + 1]
    if n < stocks.WARMUP:
        return None, "不足四十个严格到期的历史标签"
    baseline = (wins + 1) / (n + 2)
    p = (same_wins + stocks.SHRINKAGE * baseline) / (matching + stocks.SHRINKAGE)
    return {
        "signal_date": calendar[signal],
        "signal_lag_sessions": lag,
        "train_last_outcome": last,
        "n_train": n,
        "train_up": wins,
        "n_matching": matching,
        "matching_up": same_wins,
        "signal_up": bool(sign),
        "p_up": p,
        "p_baseline": baseline,
    }, None


def instruments(snap, market):
    panel = snap["markets"][market.replace("-", "_")]
    for typ, items in (("market", [panel["benchmark"]]), ("sector", panel["sectors"])):
        for item in items:
            yield f'{typ}:{market}:{item["code"]}', typ, item["name"], item[
                "source_url"
            ], item["series"]
    for key, (place, name) in EXTRA.items():
        if market == place:
            item = snap["moving_averages"][key]
            yield f"index:{market}:{key}", "market", name, item["source_url"], item[
                "series"
            ]


def build(market, when, model_input, valuation, snapshot, calendar_data):
    registered = stamp(when)
    if (
        max(
            stamp(v)
            for v in (
                model_input["captured_at"],
                valuation["captured_at"],
                snapshot["retrieved_at"],
                snapshot["as_of_cst"],
            )
        )
        > registered
    ):
        raise ValueError("来源在登记时尚不可得")
    panel = snapshot["markets"][market.replace("-", "_")]
    anchor = valuation["goals"][market]
    if panel["observation_date"] != anchor:
        raise ValueError("市场与个股行情起点未对齐")
    rules = calendar_data["rules"]
    if not quote_sessions.closing_quote_available(
        anchor, market, snapshot["as_of_cst"], rules
    ):
        raise ValueError("市场观察截点早于起点收盘")
    target = next_session(market, anchor, rules)
    if (
        not calendar_data["coverage_start"]
        <= anchor
        <= target
        <= calendar_data["coverage_end"]
    ):
        raise ValueError("目标不在已核交易日历范围内")
    zone = ZoneInfo(ZONES[market])
    opens = datetime.combine(date.fromisoformat(target), time(9, 30), tzinfo=zone)
    if registered >= issue_deadline(
        market, target
    ) or not quote_sessions.closing_quote_available(
        anchor, market, registered.isoformat(), rules
    ):
        raise ValueError("只在起点收盘后、下一场现金交易开盘前登记")
    calendar = [d for d, _ in panel["benchmark"]["series"] if d <= anchor]
    if not calendar or calendar[-1] != anchor:
        raise ValueError("市场交易日历缺少起点")
    entries = []
    exclusions = []

    def one(key, kind, name, source, prices, base, reason=None):
        fit, issue = (
            model(prices, calendar, anchor) if reason is None else (None, reason)
        )
        if issue or base is None:
            exclusions.append(
                {
                    "key": key,
                    "kind": kind,
                    "name": name,
                    "reason": issue or "未取得当日起点",
                }
            )
        else:
            entries.append(
                {
                    "key": key,
                    "kind": kind,
                    "name": name,
                    "base_close": base,
                    "source_urls": source,
                    **fit,
                }
            )

    for key, typ, name, url, prices in instruments(snapshot, market):
        one(key, typ, name, [url], prices, dict(prices).get(anchor))
    for row in valuation["securities"]:
        if row["market"] != market:
            continue
        key = row["key"]
        stock = model_input["stocks"].get(key)
        first = row.get("tencent")
        second = row["yahoo_closes"].get(anchor)
        ok = (
            first
            and stamp(first["exchange_time"]).astimezone(zone).date().isoformat()
            == anchor
            and stamp(first["exchange_time"]) <= stamp(valuation["captured_at"])
            and quote_sessions.closing_quote_available(
                anchor,
                market,
                first["exchange_time"],
                rules,
                observed_closing_time=True,
            )
            and second
            and quotes.agree(first["close"], second)
        )
        prices = (
            []
            if stock is None
            else [[d, raw] for d, raw, _ in stock["alternate"]["series"] if d <= anchor]
        )
        # Keep the observed anchor separate from possibly delayed model history.
        one(
            key,
            "stock",
            row["name"],
            [row["tencent_url"], row["yahoo_url"]],
            prices,
            first["close"] if ok else None,
            None if ok else "起点未获双源一致的原始收盘",
        )
    return {
        "market": market,
        "base_date": anchor,
        "target_date": target,
        "target_open": opens.isoformat(),
        "entries": sorted(entries, key=lambda r: r["key"]),
        "exclusions": sorted(exclusions, key=lambda r: r["key"]),
    }


def selected_observation(root):
    listing = [
        root / observations.OBSERVATIONS,
        *(root / observations.ARCHIVE).glob("*.json"),
    ]
    candidates = [(p.read_bytes(), p) for p in listing]

    def order(item):
        row = json.loads(item[0])
        return stamp(row["as_of_cst"]), stamp(row["retrieved_at"])

    return max(candidates, key=order)[0]


def register(root, *, eligible_only=False):
    with state_write_lock(root):
        current = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        report = stocks.read(root / stocks.REPORT)
        model_sha = report["inputs_sha256"]
        model_data = json.loads(source_bytes(root, "model", model_sha))
        q_sha = stocks.read(root / quotes.DIR / "latest.json")["sha256"]
        qdata = json.loads(source_bytes(root, "quotes", q_sha))
        quotes.evaluate(qdata)
        market_raw = selected_observation(root)
        market_sha = digest(market_raw)
        snap = json.loads(market_raw)
        observations.verify_snapshot(snap)
        cal = stocks.read(root / "gold/market_calendar.json")
        equity_calendar = stocks.read(root / "equity/state/market_state.json")
        if stamp(equity_calendar["as_of_cst"]) > stamp(current):
            raise ValueError("交易日历在登记时尚不可得")
        calendar = {
            "coverage_start": cal["coverage"]["start_date"],
            "coverage_end": cal["coverage"]["end_date"],
            "rules": equity_calendar["calendar_overrides"],
            "as_of_cst": equity_calendar["as_of_cst"],
        }
        input_file = root / DIRECTORY / "inputs" / (market_sha + ".json")
        files = [] if input_file.exists() else [(input_file, market_raw)]
        if input_file.is_file() and input_file.read_bytes() != market_raw:
            raise ValueError("行情输入被改写")
        paths = []
        for market in ZONES:
            target = next_session(market, qdata["goals"][market], calendar["rules"])
            dest = root / DIRECTORY / "registrations" / market / (target + ".json")
            if eligible_only and not dest.exists() and stamp(current) >= issue_deadline(market, target):
                print(f"{market} {target} 已开始，跳过这一场的新登记")
                continue
            paths.append(dest)
            receipt = receipt_path(root, market, target)
            if dest.exists():
                record, checksum = verify_registration(
                    root, dest, require_receipt=False
                )
                if not receipt.exists():
                    if stamp(current) >= issue_deadline(market, target):
                        raise ValueError("开盘后不得补封登记摘要")
                    files.append((receipt, (checksum + "\n").encode()))
                continue
            m = build(market, current, model_data, qdata, snap, calendar)
            row = {
                "version": 1,
                "method": METHOD,
                "status": DRAFT,
                "registered_at": current,
                "sources": {"model": model_sha, "quotes": q_sha, "markets": market_sha},
                "calendar": calendar,
                **m,
            }
            raw = stocks.encode(row)
            if receipt.exists():
                raise ValueError("登记摘要已存在但原文缺失")
            files.extend(((dest, raw), (receipt, (digest(raw) + "\n").encode())))
        if files:
            install_locked(root, files)
    return paths


def receipt_path(root, market, day):
    return root / DIRECTORY / "receipts" / market / (day + ".sha256")


def effective_calendar(root, record, checksum):
    """Verify the first batch using the equity calendar already published before issue."""
    calendar = record["calendar"]
    if not calendar["rules"] or "date_cst" in calendar["rules"][0]:
        return calendar
    review = stocks.read(root / DIRECTORY / "calendar_review.json")
    if checksum not in review["registration_sha256"]:
        raise ValueError("旧日历格式缺少对应登记摘要")
    known = stamp(review["verified_at"])
    if not stamp(record["registered_at"]) <= known < stamp(record["target_open"]):
        raise ValueError("交易日历补充核验不在真实开盘前")
    evidence = json.loads(source_bytes(root, "markets", review["source_sha256"]))
    if stamp(evidence["as_of_cst"]) > stamp(record["registered_at"]):
        raise ValueError("交易日历在初始登记时尚不可得")
    return {**calendar, "rules": evidence["rules"]}


def _replay_matches(saved, expected, *, abs_tol=1e-12):
    """Compare replayed values strictly while tolerating 1-ULP cross-Python/libm float rounding."""
    if type(saved) is not type(expected):
        if (
            isinstance(saved, (int, float))
            and not isinstance(saved, bool)
            and isinstance(expected, (int, float))
            and not isinstance(expected, bool)
        ):
            return math.isclose(float(saved), float(expected), rel_tol=0.0, abs_tol=abs_tol)
        return False
    if isinstance(saved, float):
        return math.isclose(saved, expected, rel_tol=0.0, abs_tol=abs_tol)
    if isinstance(saved, dict):
        return saved.keys() == expected.keys() and all(
            _replay_matches(saved[k], expected[k], abs_tol=abs_tol) for k in saved
        )
    if isinstance(saved, (list, tuple)):
        return len(saved) == len(expected) and all(
            _replay_matches(a, b, abs_tol=abs_tol) for a, b in zip(saved, expected)
        )
    return saved == expected


def verify_registration(root, path, *, require_receipt=True):
    raw = path.read_bytes()
    record = json.loads(raw)
    receipt = receipt_path(root, path.parent.name, path.stem)
    if receipt.exists() or require_receipt:
        if not receipt.is_file() or receipt.read_text().strip() != digest(raw):
            raise ValueError("登记原文与首发摘要不符")
    if (
        record["method"] != METHOD
        or record["version"] != 1
        or record["status"] != DRAFT
    ):
        raise ValueError("前瞻记录版本或状态错误")
    data = {
        k: json.loads(source_bytes(root, k, value))
        for k, value in record["sources"].items()
    }
    calendar = effective_calendar(root, record, digest(raw))
    generated = build(
        record["market"],
        record["registered_at"],
        data["model"],
        data["quotes"],
        data["markets"],
        calendar,
    )
    if (
        path.parent.name != record["market"]
        or path.stem != record["target_date"]
        or any(not _replay_matches(record[k], v) for k, v in generated.items())
    ):
        raise ValueError("前瞻登记与冻结输入复算不符")
    return {**record, "calendar": calendar}, digest(raw)


def settled_at(market, target_date, at, calendar):
    return quote_sessions.closing_quote_available(
        target_date, market, at.isoformat(), calendar["rules"]
    )


def close_evidence(reg, obj, entry, kind, now):
    """Return evidence only for the specified completed local session."""
    market, day, base = reg["market"], reg["target_date"], reg["base_date"]
    if kind not in {"quotes", "markets"}:
        raise ValueError("结算来源类型无效")
    known = stamp(obj["captured_at"] if kind == "quotes" else obj["retrieved_at"])
    if (
        known > now
        or known <= stamp(reg["registered_at"])
        or not settled_at(market, day, known, reg["calendar"])
    ):
        return None
    if kind == "quotes":
        if entry["kind"] != "stock" or obj["goals"][market] != day:
            return None
        row = next((r for r in obj["securities"] if r["key"] == entry["key"]), None)
        if row is None:
            return None
        first, second = row["tencent"], row["yahoo_closes"].get(day)
        if not first or second is None or not quotes.agree(first["close"], second):
            return None
        tick = stamp(first["exchange_time"])
        if (
            tick > known
            or tick.astimezone(ZoneInfo(ZONES[market])).date().isoformat() != day
            or not quote_sessions.closing_quote_available(
                day,
                market,
                first["exchange_time"],
                reg["calendar"]["rules"],
                observed_closing_time=True,
            )
        ):
            return None
        if any(base < d <= day for d in row["split_dates"]):
            return {
                "status": "拆股或合股，该项不计分",
                "source_urls": [row["tencent_url"], row["yahoo_url"]],
            }
        closing_price = first["close"]
        urls = [row["tencent_url"], row["yahoo_url"]]
    else:
        as_of = stamp(obj["as_of_cst"])
        if (
            entry["kind"] == "stock"
            or as_of > known
            or not settled_at(market, day, as_of, reg["calendar"])
        ):
            return None
        panel = obj["markets"][market.replace("-", "_")]
        if panel["observation_date"] < day:
            return None
        item = next((r for r in instruments(obj, market) if r[0] == entry["key"]), None)
        if item is None:
            return None
        history = dict(item[-1])
        if base not in history or day not in history:
            return None
        urls = [item[-2]]
        if not math.isclose(
            history[base], entry["base_close"], rel_tol=1e-8, abs_tol=0.00001
        ):
            return {"status": "基准历史值发生调整，该项不计分", "source_urls": urls}
        closing_price = history[day]
    outcome = int(closing_price > entry["base_close"])
    return {
        "status": "已结算",
        "observed_close": closing_price,
        "up": outcome,
        "brier": (entry["p_up"] - outcome) ** 2,
        "baseline_brier": (entry["p_baseline"] - outcome) ** 2,
        "source_urls": urls,
    }


def outcomes_path(root, reg):
    return (
        root
        / DIRECTORY
        / "settlements"
        / reg["market"]
        / (reg["target_date"] + ".jsonl")
    )


def outcome_rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def resolve_all(root):
    """Append new settlements, preserving all earlier forecasts and observations."""
    now = datetime.now(timezone.utc)
    with state_write_lock(root):
        registrations = list((root / DIRECTORY / "registrations").glob("*/*.json"))
        pending = {}
        snapshots = []
        for kind, paths in (
            ("quotes", (root / quotes.DIR).glob("*.json")),
            (
                "markets",
                [
                    root / observations.OBSERVATIONS,
                    *(root / observations.ARCHIVE).glob("*.json"),
                ],
            ),
        ):
            for path in paths:
                if path.name == "latest.json" or not path.is_file():
                    continue
                raw = path.read_bytes()
                obj = json.loads(raw)
                if kind == "quotes":
                    if path.stem != digest(raw):
                        raise ValueError("结算报价内容与存档摘要不符")
                    quotes.evaluate(obj)
                else:
                    observations.verify_snapshot(obj)
                timestamp = stamp(
                    obj["captured_at"] if kind == "quotes" else obj["retrieved_at"]
                )
                snapshots.append((timestamp, kind, digest(raw), raw, obj))
        new = 0
        for path in registrations:
            reg, reg_sha = verify_registration(root, path)
            if not settled_at(reg["market"], reg["target_date"], now, reg["calendar"]):
                continue
            outcomes = outcomes_path(root, reg)
            seen = {r["key"] for r in outcome_rows(outcomes)}
            additions = []
            for _, kind, checksum, raw, obj in sorted(
                snapshots, key=lambda x: (x[0], x[2])
            ):
                for entry in reg["entries"]:
                    key = entry["key"]
                    if key in seen:
                        continue
                    value = close_evidence(reg, obj, entry, kind, now)
                    if value is None:
                        continue
                    if kind == "markets":
                        dest = root / DIRECTORY / "inputs" / (checksum + ".json")
                        if not dest.exists():
                            pending[dest] = raw
                    additions.append(
                        stocks.encode(
                            {
                                "key": key,
                                "registration_sha256": reg_sha,
                                "source_kind": kind,
                                "source_sha256": checksum,
                                "settled_at": now.isoformat(),
                                **value,
                            }
                        )
                    )
                    seen.add(key)
            if additions:
                pending[outcomes] = (
                    outcomes.read_bytes() if outcomes.exists() else b""
                ) + b"".join(additions)
                new += len(additions)
        if pending:
            install_locked(root, list(pending.items()))
    return new


def verify_saved(root, *, now=None):
    root = Path(root)
    observed_now = now or datetime.now(timezone.utc)
    rows = []
    omitted = []
    batches = []
    loaded = {}
    with state_read_lock(root):
        for path in sorted((root / DIRECTORY / "registrations").glob("*/*.json")):
            reg, checksum = verify_registration(root, path)
            if stamp(reg["registered_at"]) > observed_now:
                raise ValueError("登记凭证时刻晚于核验时刻")
            valid = {r["key"]: r for r in reg["entries"]}
            scores = {}
            for settled in outcome_rows(outcomes_path(root, reg)):
                if stamp(settled["settled_at"]) > observed_now:
                    raise ValueError("到期凭证时刻晚于核验时刻")
                key = settled["key"]
                if (
                    key not in valid
                    or key in scores
                    or settled["registration_sha256"] != checksum
                ):
                    raise ValueError("到期凭证重复或与首发不符")
                kind, sha = settled["source_kind"], settled["source_sha256"]
                if (kind, sha) not in loaded:
                    loaded[kind, sha] = json.loads(source_bytes(root, kind, sha))
                result = close_evidence(
                    reg,
                    loaded[kind, sha],
                    valid[key],
                    kind,
                    stamp(settled["settled_at"]),
                )
                if result is None or any(
                    not _replay_matches(settled.get(k), v) for k, v in result.items()
                ):
                    raise ValueError("到期分数与封存行情不符")
                scores[key] = settled
            shared = {
                k: reg[k]
                for k in (
                    "market",
                    "registered_at",
                    "base_date",
                    "target_date",
                    "target_open",
                )
            }
            rows.extend(
                {**shared, **e, "settlement": scores.get(e["key"])}
                for e in reg["entries"]
            )
            omitted.extend({**shared, **e} for e in reg["exclusions"])
            batches.append(
                {
                    **shared,
                    "sha256": checksum,
                    "counts": dict(Counter(e["kind"] for e in reg["entries"])),
                    "excluded": len(reg["exclusions"]),
                    "resolved": len(scores),
                }
            )
    return {
        "batches": batches,
        "rows": rows,
        "excluded": omitted,
        "n_registered": len(rows),
        "n_resolved": sum(r["settlement"] is not None for r in rows),
        "n_scored": sum(
            r["settlement"] is not None and r["settlement"]["status"] == "已结算"
            for r in rows
        ),
        "method": "预测下一本地交易日收盘严格高于已核起点的概率。训练按信号滞后量配对；基准用单标的历史上涨频率。"
        "个股按挂牌币种未复权收盘，除息计入价格涨跌，跨拆股不计分。宽基、行业用原始指数或基金净值，须取得同口径公布值。"
        "获得到期行情后比较模型与基准布里尔误差；同日股票共同波动。以上均为内部事前试验。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("register", "settle", "verify"))
    parser.add_argument("--eligible-only", action="store_true", help="按市场跳过已开始的观察窗，继续登记其他市场")
    args = parser.parse_args()
    if args.eligible_only and args.action != "register":
        parser.error("--eligible-only 只适用于 register")
    if args.action == "register":
        register(ROOT, eligible_only=args.eligible_only)
    if args.action == "settle":
        print(f"新增结算或有凭据排除 {resolve_all(ROOT)} 条")
    report = verify_saved(ROOT)
    print(
        json.dumps(
            {
                k: report[k]
                for k in ("batches", "n_registered", "n_resolved", "n_scored")
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

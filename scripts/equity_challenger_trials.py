"""Record competing equity probabilities before the next session and settle matched outcomes."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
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
    from .gir_core import news_materials
    from .equity_market_challenger import interval_score
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import equity_forward_trial as old
    import equity_trial_clock, quote_sessions, stock_news_trial
    from gir_core import news_materials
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
POLICY = Path("equity/state/policy_calendar.json")
EVIDENCE_VERSION = 2

# Only the retained first-issue and settlement collections may use the original
# format, whose per-model receipt time and target session were not independently sealed.
LEGACY_INDEX = {
    "registrations": ("evidence_version", "0f3e0200832da6d4abdac73ca75b7534b4bb143e08f656b8b24448678db126da"),
    "outcomes": ("evidence_version", "ff5c30332400d74f8f7760fa2c995d4f2d9200a25f561a80acee20ba5bfd81bc"),
}
LEGACY_MODEL_ANCHOR = "ae8ee33f2014ac0008ffd08998b24a05d4d2269a452661362f6895ddab4765e7"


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


def _frozen_bytes(root, path, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("前瞻输入摘要无效")
    if path == old.stocks.ARCHIVE:
        return old.stocks.frozen_bytes(root / path, digest)
    raw = (root / path / (digest + ".json")).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("前瞻输入原件摘要不符")
    return raw


def _frozen_input(root, path, digest):
    return json.loads(_frozen_bytes(root, path, digest))


@dataclass(frozen=True)
class ModelReceipts:
    model_received_at: datetime | None
    price_received_at: datetime
    price_cutoff: datetime
    shenwan_cutoff: datetime | None = None

    def __post_init__(self):
        if (self.price_cutoff > self.price_received_at
                or (self.model_received_at is not None and self.price_received_at > self.model_received_at)
                or (self.shenwan_cutoff is not None and self.shenwan_cutoff > self.price_cutoff)):
            raise ValueError("模型资料截点与真实收件时点倒序")

    def cutoff_for(self, row):
        if self.shenwan_cutoff is not None and row["key"].startswith("sector:a_share:shenwan:"):
            return self.shenwan_cutoff
        return self.price_cutoff


def model_receipts(root, layer, model):
    """Return latest input receipt and the no-later-than cutoff for settled prices."""
    report = json.loads(model[1])
    if layer == "market":
        received = old.stamp(report["captured_at"])
        return ModelReceipts(received, received, old.stamp(report["cutoff"]))
    if layer == "funding":
        inputs = _frozen_input(root, Path("equity/state/equity_funding_inputs"), report["input_sha256"])
        prices = old.stamp(inputs["captured_at"])
        return ModelReceipts(old.stamp(report["captured_at"]), prices, prices)
    if layer == "sector":
        price = _frozen_input(root, Path("equity/state/market_accuracy_audit_inputs"), report["input_sha256"])
        supplement = _frozen_input(root, Path("equity/state/sector_challenger_inputs"), report["supplement_sha256"])
        market_at, shenwan_at = (old.stamp(price[name]) for name in ("market_retrieved_at", "shenwan_retrieved_at"))
        price_received = max(market_at, shenwan_at)
        cutoff = old.stamp(price["observation_cutoff"])
        if cutoff > market_at:
            raise ValueError("行业价格截点晚于对应行情实收")
        received = old.stamp(supplement["captured_at"]) if supplement.get("captured_at") else None
        if received is not None and old.stamp(supplement["rates_captured_at"]) > received:
            raise ValueError("行业利率收件晚于补充资料实收")
        return ModelReceipts(received, price_received, cutoff, min(cutoff, shenwan_at))
    if layer == "stock":
        price = _frozen_input(root, Path("equity/state/stock_accuracy_inputs"), report["inputs_sha256"])
        supplement = _frozen_input(root, Path("equity/state/stock_challenger_inputs"), report["supplement_sha256"])
        prices = old.stamp(price["captured_at"])
        received = old.stamp(supplement["captured_at"]) if supplement.get("captured_at") else None
        if received is not None and (
            old.stamp(price["sector_history_retrieved_at"]) > received
            or (supplement.get("window_end") and old.stamp(supplement["window_end"]) > received)
        ):
            raise ValueError("个股行业或公告资料晚于补充资料实收")
        return ModelReceipts(received, prices, prices)
    raise ValueError("未知的前瞻模型")


def planned_sessions(market, origin, horizon, rules):
    days = [origin]
    for _ in range(horizon):
        days.append(old.next_session(market, days[-1], rules))
    return days


def planned_close(market, target, rules):
    day = date.fromisoformat(target)
    zone = ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0])
    ordinary = quote_sessions.regular_close_for_day(market, day)
    declared_half_day = quote_sessions.HALF_DAY_CLOSES.get(market, ordinary)
    for clock in sorted({ordinary, declared_half_day}):
        close = datetime.combine(day, clock, zone)
        if quote_sessions.closing_quote_available(target, market, close.isoformat(), rules):
            return close
    raise ValueError("登记目标交易日没有可核的收盘时点")


def trial_materials(root, calendar_raw, at, *, frozen=None):
    """Freeze the list of available receipt objects, including an explicitly empty first collection."""
    if not stock_news_trial.requires_material(at):
        return {}
    calendar = json.loads(calendar_raw)
    cutoff = old.stamp(calendar["as_of_cst"])
    paths = news_materials.event_material_paths(calendar)
    if frozen is not None:
        digests = frozen.get("material_sha256")
        if (not isinstance(digests, list) or digests != sorted(set(digests))
                or not set(digests) <= {path.stem for path in paths}):
            raise ValueError("个股新闻首发缺少匹配的封存材料清单")
        packets = {digest: _frozen_bytes(root, DIRECTORY / "news_inputs", digest) for digest in digests}
        if any(old.stamp(json.loads(raw)["receipt"]["received_at"]) > cutoff for raw in packets.values()):
            raise ValueError("封存材料收件晚于个股新闻预测截点")
        return packets
    packets = {}
    for path in paths:
        try:
            raw = news_materials.read_material(root, path)
            if sha256(raw).hexdigest() == path.stem and old.stamp(json.loads(raw)["receipt"]["received_at"]) <= cutoff:
                packets[path.stem] = raw
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            # A malformed live attachment is unavailable. A missing sealed attachment above fails replay.
            continue
    return packets


def sealed_experiment(calendar_raw, at, clock_version, *, packets=None, frozen=True, original_protocol=None):
    calendar = json.loads(calendar_raw)
    cutoff = old.stamp(calendar["as_of_cst"])
    if cutoff > at:
        raise ValueError("政策日历资料截点晚于实际登记时点")
    strict = stock_news_trial.requires_material(at)
    four_arm = strict and (original_protocol is None or stock_news_trial.uses_four_arms(original_protocol))
    packets = packets or {}
    events = stock_news_trial.eligible_events(calendar, cutoff.isoformat(), require_material=strict,
                                              material_reader=lambda path: packets.get(path.stem), four_arm=four_arm)
    if strict and cutoff != at:
        # A signal known at model cutoff must still be live at the later first registration.
        still_active = stock_news_trial.eligible_events(calendar, at.isoformat(), require_material=True,
                                                        material_reader=lambda path: packets.get(path.stem), four_arm=four_arm)
        heads = {(entry["event_id"], entry["revision"]) for entry in still_active}
        events = [entry for entry in events if (entry["event_id"], entry["revision"]) in heads]
    return {"protocol": stock_news_trial.protocol_for_clock(clock_version, frozen=frozen,
                                                            material=strict, four_arm=four_arm),
            "cutoff": cutoff.isoformat(), **({"material_sha256": sorted(packets)} if strict else {}),
            **({"calendar_sha256": sha256(calendar_raw).hexdigest()} if frozen or strict else {}), "events": events}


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
    *,
    receipts=None,
    news_calendar_raw=None,
    news_packets=None,
):
    limit = deadline(market, origin, rules, clock_version)
    if at >= limit or not quote_sessions.closing_quote_available(
        origin, market, at.isoformat(), rules
    ):
        return None
    frozen = receipts is not None
    if frozen:
        received = receipts.model_received_at
        if received is None or received.tzinfo is None or received > at:
            return None
        rows = [
            row for row in rows if quote_sessions.closing_quote_available(
                origin, market, receipts.cutoff_for(row).isoformat(), rules
            )
        ]
    records = []
    event_forecasts = {}
    if experiment is not None:
        strict = stock_news_trial.requires_material(at)
        four_arm = stock_news_trial.uses_four_arms(experiment.get("protocol"))
        if layer != "stock" or experiment.get("protocol") != stock_news_trial.protocol_for_clock(
                clock_version, frozen=frozen, material=strict, four_arm=four_arm):
            raise ValueError("未知个股新闻试验方案")
        event_cutoff = old.stamp(experiment["cutoff"])
        if event_cutoff > at:
            raise ValueError("个股新闻试验资料截点晚于登记")
        if strict:
            if news_calendar_raw is None or sealed_experiment(news_calendar_raw, at, clock_version, packets=news_packets,
                                                             frozen=frozen, original_protocol=experiment["protocol"]) != experiment:
                raise ValueError("个股方向新闻与登记时封存的原文或核证结果不同")
            visible = experiment["events"]
        else:
            visible = stock_news_trial.eligible_events({"event_records": experiment["events"]}, event_cutoff.isoformat(),
                                                       require_material=False)
            if visible != experiment["events"]:
                raise ValueError("个股新闻试验含未确认、重复或登记时尚不可知事件")
        event_forecasts = stock_news_trial.forecasts(rows, visible, reject_conflicts=frozen or strict, four_arm=four_arm)
    targets = planned_sessions(market, origin, max(r["horizon"] for r in rows), rules) if rows and frozen else []
    target_closes = {target: planned_close(market, target, rules) for target in targets[1:]}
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
                **({"target_date": targets[row["horizon"]],
                    "target_close_at": target_closes[targets[row["horizon"]]].isoformat()} if frozen else {}),
            }
        )
    if not records:
        return None
    clock = {"clock_version": clock_version} if clock_version > 1 else {}
    return {
        **clock,
        **({"evidence_version": EVIDENCE_VERSION, "model_received_at": received.isoformat(),
            "origin_price_cutoff": receipts.price_cutoff.isoformat(),
            "target_sessions": targets[1:]} if frozen else {}),
        **({"shenwan_origin_price_cutoff": receipts.shenwan_cutoff.isoformat()}
           if frozen and receipts.shenwan_cutoff is not None else {}),
        **({"experiment": experiment} if experiment is not None else {}),
        "layer": layer,
        "market": market,
        "origin": origin,
        "issued_at": at.isoformat() if frozen else at.isoformat(timespec="seconds"),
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


def settle_one(batch, row, market_data, now, rules, *, stable=False):
    source = market_data.get(
        (batch["layer"], batch["market"], row["key"], row["basis"])
    )
    origin = batch["origin"]
    stable = stable or batch.get("evidence_version") == EVIDENCE_VERSION
    if stable:
        horizon = row["horizon"]
        if batch.get("evidence_version") == EVIDENCE_VERSION:
            window = [origin, *batch["target_sessions"][:horizon]]
            if len(window) != horizon + 1 or window[-1] != row["target_date"]:
                raise ValueError("结算目标与登记交易日不同")
        else:
            window = planned_sessions(batch["market"], origin, horizon, batch["calendar_rules"])
        prices = source[1] if source else {}
    elif source:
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
    if not stable:
        if origin not in days:
            return None
        offset = days.index(origin) + row["horizon"]
        if offset >= len(days):
            return None
        window = days[offset - row["horizon"] : offset + 1]
    end = window[-1]
    if stable:
        if batch.get("evidence_version") == EVIDENCE_VERSION:
            if now < old.stamp(row["target_close_at"]):
                return None
        elif not quote_sessions.closing_quote_available(
            end, batch["market"], now.isoformat(), batch["calendar_rules"]
        ):
            return None
    if not quote_sessions.closing_quote_available(
        end, batch["market"], now.isoformat(), rules
    ):
        return None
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
        return None if stable else {**result, "status": "持有期缺同口径收盘", "missing_sessions": missing}
    if not all(
        abs(v - ref) / ref < 1e-6
        for v, ref in [(start[0], row["origin_price"])]
        + ([(start[1], row["origin_benchmark"])] if excess else [])
    ):
        return None if stable else {**result, "status": "起点价或复权口径修订"}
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
    if subdir in LEGACY_INDEX:
        field, index = LEGACY_INDEX[subdir]
        legacy = sorted(key for key, row in data.items() if field not in row)
        if legacy and sha256("\n".join(legacy).encode()).hexdigest() != index:
            raise ValueError("旧版前瞻记录集合与已保全的原件不符")
        if any(type(r[field]) is not int or r[field] != EVIDENCE_VERSION for r in data.values() if field in r):
            raise ValueError("未知前瞻凭证版本")
    return data


def saved_trial(root):
    batches = saved_records(root, "registrations")
    outcomes = saved_records(root, "outcomes")
    legacy_batches = any("evidence_version" not in row for row in batches.values())
    legacy_outcomes = any("evidence_version" not in row for row in outcomes.values())
    retained_model = (root / DIRECTORY / "models" / (LEGACY_MODEL_ANCHOR + ".json")).is_file()
    if (retained_model or legacy_batches or legacy_outcomes) and not (legacy_batches and legacy_outcomes):
        raise ValueError("已保全的旧版登记及结算必须同时存在")
    return batches, outcomes


def summary(batches, results, late, at):
    modern = any("evidence_version" in row for row in (*batches.values(), *results.values()))
    split_us = any(
        equity_trial_clock.us_issue_window(batch) == equity_trial_clock.US_CLOCK_STRICT
        for batch in batches.values()
    )
    buckets = defaultdict(
        lambda: {"issued": 0, "scored": 0, "excluded": 0, "daily": defaultdict(list), "ends": defaultdict(set)}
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
            if modern:
                cell["ends"][batch["origin"]].add(item["end"])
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
        if modern:
            non_overlapping, prior_end = 0, ""
            for origin, ends in sorted(c["ends"].items()):
                if origin >= prior_end:
                    non_overlapping += 1
                    prior_end = max(ends)
            metrics.update(pending=c["issued"] - c["scored"] - c["excluded"],
                           distinct_scored_targets=len({d for days in c["ends"].values() for d in days}),
                           non_overlapping_scored_origins=non_overlapping)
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


def store_object(root, folder, obj, updates, *, raw=None):
    content = encoded(obj) if raw is None else raw
    digest = sha256(content).hexdigest()
    path = root / DIRECTORY / folder / (digest + ".json")
    if not path.exists():
        updates[path] = content
    elif raw is not None and path.read_bytes() != content:
        raise ValueError("前瞻原件与冻结摘要不同")
    return digest


def refresh(root=ROOT):
    with state_write_lock(root):
        reports, forecasts, observations = load_models(root)
        rules = json.loads((root / MARKET_STATE).read_bytes())["calendar_overrides"]
        receipts = {layer: model_receipts(root, layer, model) for layer, model in reports.items()}
        at = datetime.now(UTC)
        batches, results = saved_trial(root)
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
        calendar_raw = None
        packets = {}
        for (layer, market, origin), rows in sorted(forecasts.items()):
            model = reports[layer]
            if (layer, market, origin, model[2]) in existing:
                continue
            clock_version = registration_clock(market, origin, at, rules)
            if at >= deadline(market, origin, rules, clock_version):
                late[market] += len(rows)
                continue
            clock_receipts = receipts[layer]
            known = clock_receipts.model_received_at
            if known is None or known > at:
                continue
            experiment = None
            if layer == "stock":
                if calendar_raw is None:
                    calendar_raw = (root / POLICY).read_bytes()
                    packets = trial_materials(root, calendar_raw, at)
                experiment = sealed_experiment(calendar_raw, at, clock_version, packets=packets)
            batch = make_batch(
                layer, market, origin, rows, observations, model, at, rules,
                clock_version, experiment=experiment, receipts=clock_receipts, news_calendar_raw=calendar_raw, news_packets=packets,
            )
            if not batch:
                continue
            digest = store_object(root, "registrations", batch, updates)
            batches[digest] = batch
            updates[root / DIRECTORY / "models" / (model[0] + ".json")] = model[1]
            if experiment is not None:
                store_object(root, "news_inputs", None, updates, raw=calendar_raw)
                for material in packets.values():
                    store_object(root, "news_inputs", None, updates, raw=material)
        for digest, batch in batches.items():
            clocks = receipts[batch["layer"]]
            if not old.stamp(batch["issued_at"]) < clocks.price_cutoff <= clocks.price_received_at <= at:
                continue
            outcomes = []
            for idx, row in enumerate(batch["rows"]):
                if (digest, idx) not in closed:
                    result = settle_one(batch, row, observations, clocks.cutoff_for(row), rules, stable=True)
                    if result:
                        outcomes.append({**result, "row": idx})
            if outcomes:
                current = reports[batch["layer"]]
                packet = {
                    "evidence_version": EVIDENCE_VERSION,
                    "batch_sha256": digest,
                    "settled_at": at.isoformat(),
                    "settlement_received_at": clocks.price_received_at.isoformat(),
                    "price_cutoff": clocks.price_cutoff.isoformat(),
                    **({"shenwan_price_cutoff": clocks.shenwan_cutoff.isoformat()} if clocks.shenwan_cutoff is not None else {}),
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
        batches, outcomes = saved_trial(root)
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
            issued = old.stamp(b["issued_at"])
            clock_version = b.get("clock_version", 1)
            experiment = b.get("experiment")
            clocks = None
            calendar_raw, packets = None, {}
            if b.get("evidence_version") == EVIDENCE_VERSION:
                clocks = model_receipts(root, layer, model)
                received = clocks.model_received_at
                if received is None or received > issued or clock_version != registration_clock(market, origin, issued, b["calendar_rules"]):
                    raise ValueError("模型真实收件或登记时钟与前瞻凭证不符")
                if layer == "stock":
                    if not experiment:
                        raise ValueError("个股前瞻登记缺少公告资料凭证")
                    calendar_raw = _frozen_bytes(root, DIRECTORY / "news_inputs", experiment["calendar_sha256"])
                    packets = trial_materials(root, calendar_raw, issued, frozen=experiment)
                    experiment = sealed_experiment(calendar_raw, issued, clock_version, packets=packets,
                                                   original_protocol=experiment["protocol"])
            batch = make_batch(
                layer,
                market,
                origin,
                rows.get((layer, market, origin), []),
                observations,
                model,
                issued,
                b["calendar_rules"],
                clock_version, experiment=experiment, receipts=clocks, news_calendar_raw=calendar_raw, news_packets=packets,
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
            model, _, observations = snapshot(b["layer"], packet["settlement_model_sha256"])
            stable = packet.get("evidence_version") == EVIDENCE_VERSION
            if stable:
                clocks = model_receipts(root, b["layer"], model)
                shenwan = clocks.shenwan_cutoff.isoformat() if clocks.shenwan_cutoff is not None else None
                if (not old.stamp(b["issued_at"]) < clocks.price_cutoff <= clocks.price_received_at <= settled
                        or packet["settlement_received_at"] != clocks.price_received_at.isoformat()
                        or packet["price_cutoff"] != clocks.price_cutoff.isoformat()
                        or packet.get("shenwan_price_cutoff") != shenwan):
                    raise ValueError("到期行情真实收件与凭证不符")
            elif b.get("evidence_version") == EVIDENCE_VERSION:
                raise ValueError("新版登记必须使用新版结算凭证")
            for item in packet["outcomes"]:
                idx = item["row"]
                if type(idx) is not int or not 0 <= idx < len(b["rows"]):
                    raise ValueError("结算序号无效")
                known = clocks.cutoff_for(b["rows"][idx]) if stable else settled
                expected = settle_one(
                    b, b["rows"][idx], observations, known, packet["calendar_rules"], stable=stable
                )
                if not expected or {**expected, "row": idx} != item:
                    raise ValueError("实际到期价格、结果与原始行情不同")
        expected = summary(
            batches, outcomes, report["late_in_current_run"], report["checked_at"]
        )
        if any("experiment" in batch for batch in batches.values()):
            expected["stock_news_trial"] = stock_news_trial.report(batches, outcomes)
        if not old._replay_matches(report, expected):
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

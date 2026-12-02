"""Prospective, paired stock forecasts with a frozen event record and negative controls."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from itertools import accumulate
from math import ceil
from random import Random
from statistics import NormalDist, mean, stdev
from urllib.parse import urlsplit

if __package__:
    from . import equity_trial_clock
    from .gir_core import events as event_evidence
else:
    import equity_trial_clock
    from gir_core import events as event_evidence


# Changing any specification requires another protocol/version in the append-only trial archive.
PROTOCOL = {
    "version": "issuer-news-v1",
    "hypothesis": "Confirmed issuer-specific news improves the Brier score over price and earnings.",
    "baseline": "price_and_earnings",
    "primary": "paired_brier_gain",
    "alternatives": ["price", "price_and_earnings", "news", "news_and_surprise", "shuffled", "reversed", "duplicated"],
    "scope": "absolute stock direction, A/HK/US; one-session diagnostic only; five-session executable evaluation",
    "uncertainty": "fixed holdout; circular moving blocks of forecast dates, length ceil(n^(1/3)); Bonferroni 6 groups",
    "surprise": "sign of the same-unit same-period miss times explicit sensitivity to an upward miss known before release",
    "evidence_gate": "size the holdout on event-bearing independent dates, score all independent dates in that fixed calendar interval",
    "family_size": 6,
    "alpha": .05,
    "power": .80,
    "minimum_gain": .005,
    "pilot_dates": 20,
    "news_window_hours": 72,
    "news_shift": .025,
    "surprise_shift": .025,
    "participation_probability": .55,
    "fee_bps_per_side": 5,
    "slippage_bps_per_side": 10,
    "execution": "next regular close to target close, long or cash, one round trip",
    "holdout": "first non-overlapping dates for variance only, next fixed number for final test",
    "risk_limit": "net return lower confidence bound versus baseline must exceed zero",
    "maximum_excess_drawdown": .02,
    "coverage": "no unexplained or unscored predictions within the final holdout date interval",
    "abstention": "missing executable closes, dated source, matched outcome or adequate holdout",
}


STRICT_US_PROTOCOL = {
    **PROTOCOL,
    "version": "issuer-news-us-before-overnight-v1",
    "scope": "absolute stock direction in the U.S. strict registration window; one-session diagnostic and five-session evaluation",
    "uncertainty": "fixed holdout; circular moving blocks of forecast dates, length ceil(n^(1/3)); Bonferroni 2 groups",
    "family_size": 2,
}


def protocol_for_clock(clock_version):
    return STRICT_US_PROTOCOL if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION else PROTOCOL


def eligible_events(calendar, timestamp):
    cutoff = event_evidence.cutoff_time(timestamp)
    first = cutoff - timedelta(hours=PROTOCOL["news_window_hours"])
    records = event_evidence.policy_news({"event_records": calendar.get("event_records", [])}, timestamp)
    return sorted((r for r in records if r.get("source_kind") in {"authority", "issuer", "exchange"}
                   and r.get("status") in {"confirmed", "effective"}
                   and first <= event_evidence.cutoff_time(r["published_at"]) <= cutoff),
                  key=lambda r: r["event_id"])


def _surprise_direction(event, exposure):
    surprise = event.get("surprise")
    sensitivity = {"up": 1, "down": -1}.get(exposure.get("sensitivity_to_positive_surprise"))
    if not surprise or not sensitivity:
        return 0
    try:
        known = event_evidence.cutoff_time(exposure["sensitivity_as_of"])
        release = event_evidence.cutoff_time(event["published_at"])
        source = urlsplit(exposure["sensitivity_source_url"])
        if (known >= release or source.scheme != "https" or not source.hostname or source.username or source.password):
            return 0
    except (KeyError, ValueError, TypeError):
        return 0
    return sensitivity if surprise > 0 else -sensitivity


def _by_security(events):
    by_security = defaultdict(dict)
    for event in events:
        for exposure in event.get("exposures", []):
            direction = {"up": 1, "down": -1}.get(exposure.get("direction"))
            if direction is None or not exposure.get("mechanism") or not exposure.get("invalidation"):
                continue
            key = exposure.get("instrument_id"), exposure.get("horizon_sessions")
            by_security[key][event["event_id"]] = direction, _surprise_direction(event, exposure)
    return by_security


def forecasts(rows, events):
    """Assign signed changes only to named securities, matching the stated horizon."""
    by_security = _by_security(events)
    repeated = _by_security([*events, *events])
    def shifts_for(evidence):
        return (mean(s for s, _ in evidence.values()), mean(delta for _, delta in evidence.values())) if evidence else (0, 0)

    eligible = sorted((r for r in rows if r["target"] == "absolute" and r["horizon"] in {1, 5}
                       and r.get("price_probability") is not None), key=lambda r: (r["horizon"], r["key"]))
    shifts = {}
    for row in eligible:
        key = row["key"], row["horizon"]
        evidence = by_security[key]
        shifts[key] = shifts_for(evidence)
    # Same-date permutation preserves the marginal news distribution without seeing future articles.
    shuffled = {}
    for horizon in {r["horizon"] for r in eligible}:
        keys = sorted((k for k in shifts if k[1] == horizon), key=lambda k: sha256(k[0].encode()).digest())
        for i, key in enumerate(keys):
            shuffled[key] = shifts[keys[(i + 1) % len(keys)]]
    predictions = {}
    for row in eligible:
        key = row["key"], row["horizon"]
        base = row["probability"]
        def adjust(shift):
            return round(max(0., min(1., base + PROTOCOL["news_shift"] * shift[0]
                                     + PROTOCOL["surprise_shift"] * shift[1])), 8)
        direction, surprise = shifts[key]
        predictions[key] = {
            "price": row["price_probability"], "price_and_earnings": base, "news": adjust((direction, 0)),
            "news_and_surprise": adjust((direction, surprise)), "shuffled": adjust(shuffled[key]),
            "reversed": adjust((-direction, -surprise)), "duplicated": adjust(shifts_for(repeated[key])),
            "event_ids": sorted(by_security[key]),
        }
    return predictions


def report(batches, packets):
    """Apply the predeclared test once, on equal-weight non-overlapping forecast dates."""
    grouped = defaultdict(lambda: defaultdict(list))
    outstanding = defaultdict(Counter)
    excluded = Counter()
    excluded_dates = defaultdict(Counter)
    issued = Counter()
    def has_registered_protocol(batch):
        expected = protocol_for_clock(batch.get("clock_version", 1))
        return batch.get("experiment", {}).get("protocol") == expected

    split_us = any(
        has_registered_protocol(batch)
        and equity_trial_clock.us_issue_window(batch) == equity_trial_clock.US_CLOCK_STRICT
        for batch in batches.values()
    )

    def group_for(batch, row):
        window = equity_trial_clock.us_issue_window(batch) if split_us else ""
        return batch["method_version"], batch["market"], row["horizon"], window

    for batch in batches.values():
        if not has_registered_protocol(batch):
            continue
        for row in batch["rows"]:
            if row.get("news_trial"):
                group = group_for(batch, row)
                outstanding[group][batch["origin"]] += 1
                issued[group] += 1
    for packet in packets.values():
        batch = batches[packet["batch_sha256"]]
        if not has_registered_protocol(batch):
            continue
        for item in packet["outcomes"]:
            row = batch["rows"][item["row"]]
            forecast = row.get("news_trial")
            if not forecast:
                continue
            group = group_for(batch, row)
            outstanding[group][batch["origin"]] -= 1
            if item.get("status") != "已结算":
                excluded[group] += 1
                excluded_dates[group][batch["origin"]] += 1
                continue
            result = item["outcome"]
            losses = {k: (forecast[k] - result) ** 2 for k in PROTOCOL["alternatives"]}
            execution = item.get("news_trial_execution_return")
            base = "price_and_earnings"
            candidate = "news_and_surprise"
            net_gain = None
            net_returns = None
            if execution is not None:
                cost = 2 * (PROTOCOL["fee_bps_per_side"] + PROTOCOL["slippage_bps_per_side"]) / 10000
                trade = int(forecast[candidate] >= PROTOCOL["participation_probability"])
                ref = int(forecast[base] >= PROTOCOL["participation_probability"])
                net_returns = trade * (execution - cost), ref * (execution - cost)
                net_gain = net_returns[0] - net_returns[1]
            regime = "偏强" if forecast["price"] >= .55 else "偏弱" if forecast["price"] <= .45 else "中性"
            grouped[group][batch["origin"]].append((item["end"], losses, net_gain, bool(forecast["event_ids"]), regime, net_returns))
    groups = []
    for group in sorted(issued):
        version, market, horizon, us_window = group
        # A new time window has its own fixed testing family. It cannot
        # change the previous protocol's pilot and holdout sample sizes.
        protocol = STRICT_US_PROTOCOL if us_window == equity_trial_clock.US_CLOCK_STRICT else PROTOCOL
        family_size = protocol["family_size"]
        dates = grouped[group]
        # Never advance a fixed holdout past an unresolved earlier cross-section.
        pending_dates = [day for day, n in outstanding[group].items() if n]
        first_pending = min(pending_dates) if pending_dates else None
        independent = []
        last_end = ""
        for day, rows in sorted(dates.items()):
            if first_pending and day >= first_pending:
                break
            if day < last_end:
                continue
            last_end = max(r[0] for r in rows)
            daily = {k: mean(r[1][k] for r in rows) for k in PROTOCOL["alternatives"]}
            daily["net_gain"] = mean(r[2] for r in rows) if all(r[2] is not None for r in rows) else None
            daily["net_returns"] = ([mean(r[5][i] for r in rows) for i in (0, 1)]
                                    if daily["net_gain"] is not None else None)
            daily["has_event"] = any(r[3] for r in rows)
            independent.append((day, daily))
        regimes = {}
        for label in ("偏强", "中性", "偏弱"):
            samples = []
            for day, _ in independent:
                matched = [r for r in dates[day] if r[4] == label]
                if matched:
                    samples.append(mean(r[1]["price_and_earnings"] - r[1]["news_and_surprise"] for r in matched))
            regimes[label] = {"independent_dates": len(samples), "mean_gain": mean(samples) if samples else None}
        size = PROTOCOL["pilot_dates"]
        minimum = PROTOCOL["minimum_gain"]
        def gain(day):
            return day[1]["price_and_earnings"] - day[1]["news_and_surprise"]
        z = NormalDist().inv_cdf(1 - PROTOCOL["alpha"] / family_size)
        required = None
        held = []
        event_dates = [i for i, (_, values) in enumerate(independent) if values["has_event"]]
        if len(event_dates) >= size:
            pilot_end = event_dates[size - 1] + 1
            sd = stdev(map(gain, independent[:pilot_end]))
            required = max(size, ceil(((z + NormalDist().inv_cdf(PROTOCOL["power"])) * sd / minimum) ** 2))
            holdout_end = event_dates[size + required - 1] + 1 if len(event_dates) >= size + required else len(independent)
            held = independent[pilot_end:holdout_end]
        bounds = {}
        held_events = sum(day[1]["has_event"] for day in held)
        held_excluded = sum(n for day, n in excluded_dates[group].items() if held and held[0][0] <= day <= held[-1][0])
        drawdowns = None
        if required is not None and held_events == required:
            def lower(xs):
                n = len(xs)
                block = ceil(n ** (1 / 3))
                rng = Random(8263)
                samples = []
                sums = [0., *accumulate(xs + xs)]
                for _ in range(1999):
                    total = 0.
                    for offset in range(0, n, block):
                        start = rng.randrange(n)
                        total += sums[start + min(block, n - offset)] - sums[start]
                    samples.append(total / n)
                return sorted(samples)[int(len(samples) * PROTOCOL["alpha"] / family_size)]
            bounds["brier_gain"] = lower(list(map(gain, held)))
            for control in ("shuffled", "reversed"):
                bounds[control] = lower([x[1][control] - x[1]["news_and_surprise"] for x in held])
            returns = [x[1]["net_gain"] for x in held]
            if all(x is not None for x in returns):
                bounds["net_gain"] = lower(returns)
                drawdowns = []
                for side in (0, 1):
                    nav = peak = 1.
                    drawdown = 0.
                    for _, values in held:
                        nav *= max(0., 1. + values["net_returns"][side])
                        peak = max(peak, nav)
                        drawdown = max(drawdown, 1. - nav / peak)
                    drawdowns.append(drawdown)
        avg = {k: mean(x[1][k] for x in independent) if independent else None for k in PROTOCOL["alternatives"]}
        groups.append({
            "issued_rows": issued[group], "excluded_rows": excluded[group], "pending_rows": sum(outstanding[group].values()),
            "market": market, "method_version": version, "horizon": horizon, "issued_dates_scored": len(dates),
            **({"us_issue_window": us_window} if us_window else {}),
            "independent_dates": len(independent), "pilot_event_dates": min(size, len(event_dates)),
            "holdout_dates": len(held), "holdout_event_dates": held_events, "required_holdout_event_dates": required, "mean_brier": avg,
            "holdout_excluded_rows": held_excluded, "holdout_max_drawdowns": drawdowns,
            "holdout_first": held[0][0] if held else None, "holdout_last": held[-1][0] if held else None,
            "regimes": regimes, "lower_bounds": bounds, "event_matched_outcomes": sum(r[3] for rows in dates.values() for r in rows),
            "status": "前瞻已验证" if (
                horizon == 5 and held_excluded == 0 and drawdowns is not None
                and drawdowns[0] - drawdowns[1] <= PROTOCOL["maximum_excess_drawdown"]
                and bounds.get("brier_gain", 0) > minimum
                and all(bounds.get(k, 0) > 0 for k in ("net_gain", "shuffled", "reversed"))
            ) else "试验中",
        })
    return {
        "protocol": PROTOCOL,
        "groups": groups,
        **({"strict_us_protocol": STRICT_US_PROTOCOL} if split_us else {}),
    }

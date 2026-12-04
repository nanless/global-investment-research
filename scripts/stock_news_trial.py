"""Prospective, paired stock forecasts with a frozen event record and negative controls."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from itertools import accumulate
from math import ceil
from random import Random
import re
from statistics import NormalDist, mean, stdev
from urllib.parse import urlsplit

if __package__:
    from . import equity_trial_clock
    from .gir_core import events as event_evidence, news_materials
else:
    import equity_trial_clock
    from gir_core import events as event_evidence, news_materials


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

FIXED_PROTOCOL = {
    **PROTOCOL,
    "version": "issuer-news-v2",
    "holdout": "select dates and event-bearing status from first registrations and fixed targets, before scoring",
    "coverage": "unresolved or excluded rows in the selected pilot or holdout prevent validation",
}
STRICT_US_FIXED_PROTOCOL = {
    **STRICT_US_PROTOCOL,
    "version": "issuer-news-us-before-overnight-v2",
    "holdout": FIXED_PROTOCOL["holdout"],
    "coverage": FIXED_PROTOCOL["coverage"],
}


MATERIAL_CUTOVER = event_evidence.cutoff_time("2026-12-04T00:00:00+08:00")
ARMS = ("price", "price_and_earnings", "news", "news_and_surprise")

# This route is a research hypothesis. A confirmed rise in the issuer's comparable
# guidance supports the hypothesized sign, without proving a tradable price effect.
_GUIDANCE = re.compile(
    r"(?:the company|we) (raises|raise|lowers|lower) (?:its|our) "
    r"(?:full-year|fiscal year) (revenue|diluted earnings per share) guidance\.",
    re.IGNORECASE,
)
_METRICS = {"revenue": "issuer_revenue_guidance", "diluted earnings per share": "issuer_diluted_eps_guidance"}


def requires_material(registered_at):
    return registered_at >= MATERIAL_CUTOVER


def protocol_for_clock(clock_version, *, frozen=False, material=False, four_arm=False):
    if material:
        base = STRICT_US_FIXED_PROTOCOL if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION else FIXED_PROTOCOL
        if four_arm:
            return {**base, "version": base["version"].replace("-v2", "-four-arm-v4"),
                    "news_evidence": "issuer and direction bound to the original guidance statement",
                    "surprise": "verified surprise in the same guidance metric and reporting period"}
        return {**base, "version": base["version"].replace("-v2", "-material-v3"),
                "news_evidence": "visible primary source bytes, active effect and separately verified surprise"}
    if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION:
        return STRICT_US_FIXED_PROTOCOL if frozen else STRICT_US_PROTOCOL
    return FIXED_PROTOCOL if frozen else PROTOCOL


def uses_four_arms(protocol):
    return isinstance(protocol, dict) and protocol.get("version", "").endswith("-four-arm-v4")


def verified_effects(event, resolved, read):
    """Accept a direct issuer's confirmed guidance revision attested in its own words."""
    issuer = event.get("issuer_id")
    if not isinstance(issuer, str) or not event_evidence.event_source_valid(event["source_url"], "issuer", issuer):
        return []
    if event.get("source_kind") != "issuer":
        return []
    roles = news_materials.checked_material_roles(event, read)
    if "primary" not in roles:
        return []
    quote = next(doc["quote"] for doc in event["material"]["documents"] if doc["role"] == "primary")
    match = _GUIDANCE.match(quote.strip())
    if not match:
        return []
    verb, metric = (value.casefold() for value in match.groups())
    direction = "up" if verb.startswith("raise") else "down"
    # The qualitative revision supplies one leg. An independently evidenced
    # observation/expectation in the same issuer's named metric supplies the other.
    actual, expectation = event.get("actual"), event.get("expectation")
    same_metric = all(isinstance(doc, dict) and doc.get("metric_id") == _METRICS[metric] and doc.get("issuer_id") == issuer
                      and str(doc.get("source_label", "")).casefold() == metric
                      for doc in (actual, expectation))
    surprise = resolved.get("surprise") if same_metric and "expectation" in roles else None
    if surprise:
        expected_quote = next(doc["quote"] for doc in event["material"]["documents"] if doc["role"] == "expectation")
        # A manual issuer label cannot be transferred to another company's poll.
        issuer_name = {"us-stock:CRM": "Salesforce", "us-stock:NVDA": "NVIDIA"}.get(issuer)
        if issuer_name is None or not re.search(rf"\b{issuer_name}\b", expected_quote, re.IGNORECASE):
            surprise = None
    effects = []
    for horizon in (1, 5):
        matches = [e for e in event.get("exposures", []) if e["instrument_id"] == issuer
                   and e["horizon_sessions"] == horizon]
        if {e["direction"] for e in matches} == {direction}:
            effects.append({"instrument_id": issuer, "horizon_sessions": horizon,
                            "document_sha256": news_materials.primary_source_digest(event, read),
                            "direction": 1 if direction == "up" else -1,
                            "surprise": (1 if surprise > 0 else -1) if surprise else 0})
    return effects


def eligible_events(calendar, timestamp, *, require_material=None, material_reader=None, four_arm=False):
    cutoff = event_evidence.cutoff_time(timestamp)
    first = cutoff - timedelta(hours=PROTOCOL["news_window_hours"])
    strict = requires_material(cutoff) if require_material is None else require_material
    records = event_evidence.policy_news({"event_records": calendar.get("event_records", [])}, timestamp,
        purpose="direction" if strict else "context", material_reader=material_reader)
    records = sorted((r for r in records if r.get("source_kind") in {"authority", "issuer", "exchange"}
                   and r.get("status") in {"confirmed", "effective"}
                   and first <= event_evidence.cutoff_time(r["published_at"]) <= cutoff),
                  key=lambda r: r["event_id"])
    if not four_arm:
        return records
    originals = {}
    for item in calendar.get("event_records", []):
        if event_evidence.event_record_error(item, validate_materials=False):
            continue
        key = item["event_id"], item["revision"]
        if key in originals:
            raise ValueError("Duplicate original issuer event version in the assessment window")
        originals[key] = item
    return [{**r, "trial_effects": verified_effects(originals[r["event_id"], r["revision"]], r, material_reader)}
            for r in records]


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


def _by_security(events, *, reject_conflicts=True):
    by_security = defaultdict(dict)
    candidates = defaultdict(lambda: defaultdict(set))
    for event in events:
        for exposure in event.get("exposures", []):
            direction = {"up": 1, "down": -1}.get(exposure.get("direction"))
            if reject_conflicts and exposure.get("direction") == "uncertain":
                direction = 0
            if direction is None or not exposure.get("mechanism") or not exposure.get("invalidation"):
                continue
            key = exposure.get("instrument_id"), exposure.get("horizon_sessions")
            signal = direction, _surprise_direction(event, exposure)
            if reject_conflicts:
                candidates[key][event["event_id"]].add(signal)
            else:
                by_security[key][event["event_id"]] = signal
    for key, entries in candidates.items():
        for identity, signals in entries.items():
            directions, surprises = map(set, zip(*signals))
            if len(directions) == 1 and 0 not in directions:
                by_security[key][identity] = directions.pop(), surprises.pop() if len(surprises) == 1 else 0
    return by_security


def forecasts(rows, events, *, reject_conflicts=True, four_arm=False):
    """Assign signed changes only to named securities, matching the stated horizon."""
    if four_arm:
        by_security = defaultdict(dict)
        documents = defaultdict(set)
        for event in events:
            for effect in event["trial_effects"]:
                key = effect["instrument_id"], effect["horizon_sessions"]
                document = key, effect["document_sha256"]
                documents[document].add((effect["direction"], effect["surprise"], event["event_id"]))
        for (key, _), versions in documents.items():
            directions = {(direction, surprise) for direction, surprise, _ in versions}
            if len(directions) == 1:
                by_security[key][min(event for _, _, event in versions)] = directions.pop()
        repeated = by_security
    else:
        by_security = _by_security(events, reject_conflicts=reject_conflicts)
        repeated = _by_security([*events, *events], reject_conflicts=reject_conflicts)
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
            if four_arm and not any(shift):
                return base
            return round(max(0., min(1., base + PROTOCOL["news_shift"] * shift[0]
                                     + PROTOCOL["surprise_shift"] * shift[1])), 8)
        direction, surprise = shifts[key]
        predictions[key] = {
            "price": row["price_probability"], "price_and_earnings": base, "news": adjust((direction, 0)),
            "news_and_surprise": adjust((direction, surprise)), "shuffled": adjust(shuffled[key]),
            "reversed": adjust((-direction, -surprise)), "duplicated": adjust(shifts_for(repeated[key])),
            "event_ids": sorted(by_security[key]),
        }
        if four_arm:
            predictions[key]["surprise_event_ids"] = sorted(
                event for event, (_, effect) in by_security[key].items() if effect
            )
    return predictions


def report(batches, packets):
    """Apply the predeclared test once, on equal-weight non-overlapping forecast dates."""
    grouped = defaultdict(lambda: defaultdict(list))
    outstanding = defaultdict(Counter)
    excluded = Counter()
    excluded_dates = defaultdict(Counter)
    issued = Counter()
    horizons = defaultdict(lambda: defaultdict(set))
    events_by_origin = defaultdict(set)
    protocols = {}

    def registered_protocol(batch):
        material = "material_sha256" in batch.get("experiment", {})
        if batch.get("issued_at") and requires_material(event_evidence.cutoff_time(batch["issued_at"])) != material:
            return None
        expected = protocol_for_clock(batch.get("clock_version", 1), frozen=batch.get("evidence_version") == 2,
                                      material=material, four_arm=uses_four_arms(batch.get("experiment", {}).get("protocol")))
        return expected if batch.get("experiment", {}).get("protocol") == expected else None

    def has_registered_protocol(batch):
        return registered_protocol(batch) is not None

    split_us = any(
        has_registered_protocol(batch)
        and equity_trial_clock.us_issue_window(batch) == equity_trial_clock.US_CLOCK_STRICT
        for batch in batches.values()
    )

    def group_for(batch, row):
        window = equity_trial_clock.us_issue_window(batch) if split_us else ""
        protocol = registered_protocol(batch)
        group = batch["method_version"], batch["market"], row["horizon"], window, protocol["version"]
        protocols[group] = protocol
        return group

    for batch in batches.values():
        if not has_registered_protocol(batch):
            continue
        for row in batch["rows"]:
            if row.get("news_trial"):
                group = group_for(batch, row)
                origin = batch["origin"]
                outstanding[group][origin] += 1
                if row.get("target_date"):
                    horizons[group][origin].add(row["target_date"])
                if row["news_trial"]["event_ids"]:
                    events_by_origin[group].add(origin)
                issued[group] += 1
    settled = set()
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
            origin = batch["origin"]
            identity = packet["batch_sha256"], item["row"]
            if identity in settled:
                raise ValueError("同一公告对照预测重复结算")
            settled.add(identity)
            outstanding[group][origin] -= 1
            if item.get("end"):
                if row.get("target_date") and item["end"] != row["target_date"]:
                    raise ValueError("公告试验终值日期与登记不符")
                horizons[group][origin].add(item["end"])
            if item.get("status") != "已结算":
                excluded[group] += 1
                excluded_dates[group][origin] += 1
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
            grouped[group][origin].append((losses, net_gain, bool(forecast["event_ids"]), regime, net_returns))
    groups = []
    for group in sorted(issued):
        version, market, horizon, us_window, protocol_version = group
        # A new time window has its own fixed testing family. It cannot
        # change the previous protocol's pilot and holdout sample sizes.
        protocol = protocols[group]
        family_size = protocol["family_size"]
        dates = grouped[group]
        # Never advance a fixed holdout past an unresolved earlier cross-section.
        planned = []
        last_end = ""
        for day in sorted(outstanding[group]):
            if day < last_end:
                continue
            if not horizons[group][day]:
                break
            last_end = max(horizons[group][day])
            planned.append(day)
        first_pending = next((day for day in planned if outstanding[group][day]), None)

        def daily_scores(day):
            rows = dates[day]
            daily = {k: mean(r[0][k] for r in rows) for k in PROTOCOL["alternatives"]}
            daily["net_gain"] = mean(r[1] for r in rows) if all(r[1] is not None for r in rows) else None
            daily["net_returns"] = ([mean(r[4][i] for r in rows) for i in (0, 1)]
                                    if daily["net_gain"] is not None else None)
            daily["has_event"] = day in events_by_origin[group]
            return day, daily

        independent = [
            daily_scores(day) for day in planned if day in dates and (not first_pending or day < first_pending)
        ]
        regimes = {}
        for label in ("偏强", "中性", "偏弱"):
            samples = []
            for day, _ in independent:
                matched = [r for r in dates[day] if r[3] == label]
                if matched:
                    samples.append(mean(r[0]["price_and_earnings"] - r[0]["news_and_surprise"] for r in matched))
            regimes[label] = {"independent_dates": len(samples), "mean_gain": mean(samples) if samples else None}
        size = PROTOCOL["pilot_dates"]
        minimum = PROTOCOL["minimum_gain"]
        def gain(day):
            return day[1]["price_and_earnings"] - day[1]["news_and_surprise"]
        z = NormalDist().inv_cdf(1 - PROTOCOL["alpha"] / family_size)
        required = None
        held, holdout = [], []
        event_dates = [i for i, day in enumerate(planned) if day in events_by_origin[group]]
        if len(event_dates) >= size:
            pilot_end = event_dates[size - 1] + 1
            pilot = planned[:pilot_end]
            if all(day in dates and not (outstanding[group][day] or excluded_dates[group][day]) for day in pilot):
                sd = stdev(gain(daily_scores(day)) for day in planned[:pilot_end])
                required = max(size, ceil(((z + NormalDist().inv_cdf(PROTOCOL["power"])) * sd / minimum) ** 2))
                holdout_end = event_dates[size + required - 1] + 1 if len(event_dates) >= size + required else len(planned)
                holdout = planned[pilot_end:holdout_end]
                held = [daily_scores(day) for day in holdout
                        if day in dates and not (outstanding[group][day] or excluded_dates[group][day])]
        bounds = {}
        held_events = sum(day[1]["has_event"] for day in held)
        held_excluded = sum(excluded_dates[group][day] for day in holdout)
        held_pending = sum(outstanding[group][day] for day in holdout)
        drawdowns = None
        if required is not None and held_events == required and not (held_excluded or held_pending):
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
            "holdout_first": holdout[0] if holdout else None, "holdout_last": holdout[-1] if holdout else None,
            "regimes": regimes, "lower_bounds": bounds, "event_matched_outcomes": sum(r[2] for rows in dates.values() for r in rows),
            **({"protocol_version": protocol_version, "planned_non_overlapping_dates": len(planned),
                "planned_holdout_dates": len(holdout), "holdout_pending_rows": held_pending}
               if protocol in (FIXED_PROTOCOL, STRICT_US_FIXED_PROTOCOL) or "news_evidence" in protocol else {}),
            "status": "前瞻已验证" if (
                "news_evidence" not in protocol and horizon == 5 and held_excluded == 0 and drawdowns is not None
                and drawdowns[0] - drawdowns[1] <= PROTOCOL["maximum_excess_drawdown"]
                and bounds.get("brier_gain", 0) > minimum
                and all(bounds.get(k, 0) > 0 for k in ("net_gain", "shuffled", "reversed"))
            ) else "试验中",
        })
    return {
        "protocol": PROTOCOL,
        "groups": groups,
        **({"material_protocols": {p["version"]: p for p in protocols.values() if "news_evidence" in p}}
           if any("news_evidence" in p for p in protocols.values()) else {}),
        **({"strict_us_protocol": STRICT_US_PROTOCOL} if split_us else {}),
        **({"fixed_protocol": FIXED_PROTOCOL, "strict_us_fixed_protocol": STRICT_US_FIXED_PROTOCOL}
           if any(p in (FIXED_PROTOCOL, STRICT_US_FIXED_PROTOCOL) for p in protocols.values()) else {}),
    }

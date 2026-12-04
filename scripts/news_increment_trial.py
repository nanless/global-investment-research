"""Read-only paired out-of-sample diagnostics, separate from the original stock trial.

Run with --known-at and an explicit timezone. The new observation window starts with
the first future edition after this protocol was designed and ends after June 2027.
These dates are an administrative research window; they carry no market forecast.
Only the stock adapter currently reads genuine paired registrations. Other families
can supply Pair objects from equally immutable, pre-outcome forecasters. The two
arms must differ only in the named news overlay. No forecast is reconstructed using
subsequent information. The stock control retains price and earnings features.

Losses weight each market session equally after averaging its companies. Sampling
uses whole non-overlapping dates. Event identity and normalized original URLs plus
publication day and exact source-body hashes block development/holdout reuse. Unlinked aliases require editorial
identity resolution. Intervals are descriptive within each predeclared stratum,
conditional on observed data, not a simultaneous test over markets or trading rule.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
import json
from math import isfinite
from pathlib import Path
from random import Random
from statistics import fmean
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if __package__:
    from . import equity_challenger_trials as trials, stock_news_supplement as supplements
    from . import stock_news_trial
    from .gir_core.news_materials import primary_source_digest
    from .gir_core.events import event_record_error, policy_news, source_document_url
    from .providers import us_cash_calendar
    from .state_transaction import state_read_lock
else:
    import equity_challenger_trials as trials, stock_news_supplement as supplements
    import stock_news_trial
    from gir_core.news_materials import primary_source_digest
    from gir_core.events import event_record_error, policy_news, source_document_url
    from providers import us_cash_calendar
    from state_transaction import state_read_lock


# A new diagnostic on future forecasts. Earlier registrations remain visible as development data.
START = datetime.fromisoformat("2026-12-04T07:25:00+08:00")
END = datetime.fromisoformat("2027-07-01T00:00:00+08:00")
MIN_COHORTS = 20
FAMILIES = ("stock", "equity_index", "sector", "fund", "gold", "commodity", "rates", "credit", "fx")
LOSSES = {"direction_up": "brier", "close_price": "absolute_error_pct_of_origin",
          "return_pct": "absolute_error_percentage_points", "yield_bp": "absolute_error_basis_points"}
FOUR_ARM_PROTOCOL = "four-arm-news-holdout-v2"
COMPARISONS = (("fundamentals", "price", "price_and_earnings"),
               ("news", "price_and_earnings", "news"),
               ("surprise", "news", "news_and_surprise"))


@dataclass(frozen=True, order=True)
class Target:
    asset_family: str
    market: str
    horizon_sessions: int
    target: str
    unit: str
    basis: str
    method: str
    protocol: str
    session_timezone: str = "UTC"


@dataclass(frozen=True)
class Pair:
    """Aligned arms from the same pre-outcome registration; events must be the matched sealed versions."""
    target: Target
    instrument: str
    origin_close: datetime
    issued: datetime
    target_close: datetime
    baseline: float
    with_news: float
    events: tuple[dict, ...]
    origin_value: float | None = None
    outcome: float | None = None
    outcome_received: datetime | None = None
    excluded: bool = False
    uses_surprise: bool = False
    arms: ArmForecasts | None = None
    window: ForecastWindow | None = None
    execution: Execution | None = None
    execution_exclusion: str | None = None
    legacy_arms: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class ArmForecasts:
    price: float
    price_and_earnings: float
    news: float
    news_and_surprise: float
    surprise_event_ids: tuple[str, ...]


@dataclass(frozen=True)
class ForecastWindow:
    mode: str
    input_received: datetime
    deadline: datetime
    closes: tuple[datetime, ...]
    calendar_rules: tuple = ()


@dataclass(frozen=True)
class Execution:
    entry_at: datetime
    exit_at: datetime
    received_at: datetime
    entry_price: float
    exit_price: float
    entry_cost_bps: float
    exit_cost_bps: float


def _finite(value):
    return type(value) in (int, float) and isfinite(value)


def _event_evidence(pair, material_reader):
    keys = set()
    verified = True
    for event in pair.events:
        if event_record_error(event, validate_materials=False):
            raise ValueError("Invalid archived event")
        event_key = ("event", event["event_id"])
        if event_key in keys:
            raise ValueError("Event revision repeated within one forecast")
        keys.add(event_key)
        published = trials.old.stamp(event["published_at"]).astimezone(timezone.utc)
        keys.add(("document", source_document_url(event["source_url"]), published.date().isoformat()))
        raw_digest = primary_source_digest(event, material_reader)
        if raw_digest:
            keys.add(("original_bytes", raw_digest))
        directions = {e["direction"] for e in event.get("exposures", [])
                      if e["instrument_id"] == pair.instrument and e["horizon_sessions"] == pair.target.horizon_sessions}
        eligible = policy_news({"event_records": [event]}, pair.issued.isoformat(), purpose="direction",
                               material_reader=material_reader)
        needs_surprise = (event["event_id"] in pair.arms.surprise_event_ids if pair.arms is not None
                          else pair.uses_surprise and event.get("expectation"))
        if (directions not in ({"up"}, {"down"}) or not eligible
                or (needs_surprise and eligible[0].get("surprise") is None)):
            verified = False
    if pair.uses_surprise and not any(e.get("expectation") for e in pair.events):
        verified = False
    return keys, verified


def _validate(pair):
    t = pair.target
    if (t.asset_family not in FAMILIES or t.target not in LOSSES or type(t.horizon_sessions) is not int
            or t.horizon_sessions < 1 or not all(isinstance(s, str) and s.strip()
            for s in (t.market, t.unit, t.basis, t.method, t.protocol, pair.instrument))):
        raise ValueError("Unknown or incomplete forecast target")
    if t.target in {"direction_up", "return_pct", "yield_bp"} and t.unit != {
            "direction_up": "probability", "return_pct": "percentage_points", "yield_bp": "basis_points"}[t.target]:
        raise ValueError("Unit does not match forecast target")
    try:
        ZoneInfo(t.session_timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError("Unknown session timezone") from exc
    times = [pair.origin_close, pair.issued, pair.target_close]
    if pair.outcome_received is not None:
        times.append(pair.outcome_received)
    if any(not isinstance(d, datetime) or d.utcoffset() is None for d in times):
        raise ValueError("Forecast and settlement clocks require a timezone")
    if not pair.origin_close <= pair.issued < pair.target_close:
        raise ValueError("Forecast must be sealed before its target closes")
    if (not _finite(pair.baseline) or not _finite(pair.with_news)
            or (pair.outcome is not None and not _finite(pair.outcome))):
        raise ValueError("Non-finite paired observation")
    if pair.excluded and pair.outcome is not None:
        raise ValueError("An excluded outcome cannot also carry a score")
    if (pair.outcome is not None or pair.excluded) != (pair.outcome_received is not None):
        raise ValueError("Settlement requires its receipt time")
    if pair.outcome_received is not None and pair.outcome_received < pair.target_close:
        raise ValueError("Settlement precedes the target close")
    if not pair.events and pair.with_news != pair.baseline:
        raise ValueError("A no-event control must leave the registered baseline unchanged")
    if t.target == "direction_up" and (not 0 <= pair.baseline <= 1 or not 0 <= pair.with_news <= 1
                                       or pair.outcome not in (None, 0, 1)):
        raise ValueError("Invalid binary probability or target")
    if t.target == "close_price" and (not _finite(pair.origin_value) or pair.origin_value == 0):
        raise ValueError("A price target requires a nonzero registered origin price")
    if pair.arms is not None:
        _validate_arms(pair)


def official_us_cash_window(pair):
    # New adapters must register their own official session calendar before accepting other venues.
    if (pair.target.asset_family not in {"stock", "equity_index", "sector", "fund"}
            or pair.target.market != "us-stock" or pair.target.session_timezone != "America/New_York"
            or pair.target.horizon_sessions > 252):
        raise ValueError("This producer adapter supports U.S. cash-market horizons only")
    local = us_cash_calendar.NEW_YORK
    start, finish = (x.astimezone(local).date() for x in (pair.origin_close, pair.target_close))
    if not 0 < (finish - start).days <= 400:
        raise ValueError("Invalid cash session period")
    sessions, notices = us_cash_calendar.completed_sessions(start.isoformat(), finish.isoformat(),
                                                            pair.target_close.isoformat())
    if (not sessions or sessions[0] != start.isoformat() or sessions[-1] != finish.isoformat()
            or len(sessions) != pair.target.horizon_sessions + 1
            or any(n["published_date"] >= pair.issued.astimezone(local).date().isoformat() for n in notices)):
        raise ValueError("Declared horizon does not match the available exchange calendar")
    if pair.issued >= trials.equity_trial_clock.strict_us_deadline(sessions[1]):
        raise ValueError("Registration must precede the first target session's overnight trading window")
    dates = tuple(date.fromisoformat(day) for day in sessions)
    closes = tuple(datetime.combine(day, time(13 if day.isoformat() in us_cash_calendar.HALF_DAYS[day.year] else 16),
                                    local) for day in dates)
    if pair.origin_close != closes[0] or pair.target_close != closes[-1]:
        raise ValueError("Origin or target is not the registered exchange close")
    return closes, trials.equity_trial_clock.strict_us_deadline(sessions[1])


def _validate_arms(pair):
    arms = pair.arms
    if not all(_finite(getattr(arms, arm)) for arm in stock_news_trial.ARMS):
        raise ValueError("Four-arm forecast scores must be finite")
    if pair.target.target == "direction_up" and not all(0 <= getattr(arms, arm) <= 1 for arm in stock_news_trial.ARMS):
        raise ValueError("Four-arm probabilities must be between zero and one")
    ids = {event["event_id"] for event in pair.events}
    if (pair.baseline != arms.price_and_earnings or pair.with_news != arms.news_and_surprise
            or not isinstance(arms.surprise_event_ids, tuple)
            or any(not isinstance(key, str) or not key for key in arms.surprise_event_ids)
            or len(arms.surprise_event_ids) != len(set(arms.surprise_event_ids))
            or not set(arms.surprise_event_ids) <= ids
            or pair.uses_surprise != bool(arms.surprise_event_ids)
            or (not ids and arms.news != arms.price_and_earnings)
            or (not arms.surprise_event_ids and arms.news_and_surprise != arms.news)):
        raise ValueError("Four-arm scores and explicit component adoption differ")
    window = pair.window
    if (not window or window.mode not in {"strict_before_overnight", "before_regular_cash_session", "official_us_cash"}
            or pair.target.market not in trials.old.ZONES
            or pair.target.session_timezone != trials.old.ZONES[pair.target.market]):
        raise ValueError("A four-arm forecast requires a clock-verified session window")
    times = (window.input_received, window.deadline, *window.closes)
    if (any(not isinstance(t, datetime) or t.utcoffset() is None for t in times)
            or len(window.closes) != pair.target.horizon_sessions + 1
            or window.closes[0] != pair.origin_close or window.closes[-1] != pair.target_close
            or not all(a < b for a, b in zip(window.closes, window.closes[1:]))
            or not pair.origin_close <= window.input_received <= pair.issued < window.deadline < window.closes[1]):
        raise ValueError("Four-arm issue time, evidence or maturity disagrees with the frozen sessions")
    if window.mode == "official_us_cash":
        expected, deadline = official_us_cash_window(pair)
    else:
        market = pair.target.market
        origin = pair.origin_close.astimezone(ZoneInfo(pair.target.session_timezone)).date().isoformat()
        dates = trials.planned_sessions(market, origin, pair.target.horizon_sessions, window.calendar_rules)
        expected = tuple(trials.planned_close(market, day, window.calendar_rules) for day in dates)
        clock_version = (trials.equity_trial_clock.STRICT_US_CLOCK_VERSION if window.mode == "strict_before_overnight"
                         else trials.CLOCK_VERSION)
        deadline = trials.deadline(market, origin, window.calendar_rules, clock_version)
    if window.closes != expected or window.deadline != deadline:
        raise ValueError("Four-arm maturity must follow the registered market calendar")
    if pair.execution and pair.execution_exclusion:
        raise ValueError("Settled execution and an execution exclusion cannot coexist")
    execution = pair.execution
    if execution:
        if (pair.target.target != "direction_up" or pair.outcome is None or pair.excluded
                or any(t.utcoffset() is None for t in (execution.entry_at, execution.exit_at, execution.received_at))
                or not pair.issued < execution.entry_at < execution.exit_at == pair.target_close
                <= execution.received_at <= pair.outcome_received
                or not all(_finite(x) and x > 0 for x in (execution.entry_price, execution.exit_price))
                or not all(_finite(x) and 0 <= x < 10000 for x in (execution.entry_cost_bps, execution.exit_cost_bps))):
            raise ValueError("Four-arm net execution requires matched dated prices and explicit costs")


def _verified_arms(pair, reader):
    for event in pair.events:
        for clock in (pair.window.input_received, pair.issued):
            result = policy_news({"event_records": [event]}, clock.isoformat(), purpose="direction", material_reader=reader)
            effects = stock_news_trial.verified_effects(event, result[0], reader) if result else []
            matched = [x for x in effects if x["instrument_id"] == pair.instrument
                       and x["horizon_sessions"] == pair.target.horizon_sessions]
            if not matched or (event["event_id"] in pair.arms.surprise_event_ids and not matched[0]["surprise"]):
                return False
    return True


def _economic_scope(pair):
    t = pair.target
    return t.asset_family, t.market, t.target, t.unit, t.basis, t.horizon_sessions, t.session_timezone


def execution_result(pair, known_at):
    if pair.arms is None:
        return {"status": "legacy_reference"}
    if pair.target.target != "direction_up":
        return {"status": "not_applicable", "reason": "not_a_registered_long_cash_strategy"}
    if pair.outcome_received is None or pair.outcome_received > known_at:
        return {"status": "pending", "reason": "terminal_observation_pending"}
    if pair.execution_exclusion or pair.excluded:
        return {"status": "excluded", "reason": pair.execution_exclusion or "terminal_observation_excluded"}
    if pair.execution is None:
        return {"status": "pending", "reason": "executable_prices_and_costs_unverified"}
    if pair.execution.received_at > known_at:
        return {"status": "pending", "reason": "execution_receipt_not_yet_visible"}
    entry, exit = pair.execution.entry_price, pair.execution.exit_price
    buy = 1 + pair.execution.entry_cost_bps / 10000
    sell = 1 - pair.execution.exit_cost_bps / 10000
    net = exit / entry * sell / buy - 1
    limit = stock_news_trial.PROTOCOL["participation_probability"]
    return {"status": "scored",
            "net_returns": {arm: net if getattr(pair.arms, arm) >= limit else 0.0 for arm in stock_news_trial.ARMS}}


def _four_arm_report(groups, known_at, start, end):
    development_end = {}
    training_events = set()
    windows = defaultdict(list)
    for rows in groups.values():
        for pair, keys, verified, session in rows:
            if pair.issued < start:
                scope = _economic_scope(pair)
                development_end[scope] = max(pair.target_close, development_end.get(scope, pair.target_close))
                training_events.update(keys)
            if pair.arms is not None:
                windows[pair.target, pair.window.mode].append((pair, keys, verified, session))

    strata = []
    for (target, mode), rows in sorted(windows.items()):
        counts = Counter(registered=len(rows))
        calendar = defaultdict(list)
        for pair, keys, verified, session in rows:
            if pair.issued < start:
                counts["development"] += 1
            elif pair.origin_close < start or pair.target_close >= end:
                counts["outside_complete_holdout"] += 1
            else:
                maturity = pair.target_close.astimezone(ZoneInfo(target.session_timezone)).date()
                calendar[session, maturity].append((pair, keys, verified))
        event_ids, losses, net = set(), [], []
        last_close = None
        for _, cohort in sorted(calendar.items()):
            first = min(p.origin_close for p, _, _ in cohort)
            keys = set().union(*(k for _, k, _ in cohort))
            if keys & (event_ids | training_events):
                counts["reused_events"] += 1
            elif any(p.origin_close < development_end.get(_economic_scope(p), start) for p, _, _ in cohort):
                counts["development_overlap"] += 1
            elif last_close is not None and first < last_close:
                counts["holdout_overlap"] += 1
            else:
                last_close = max(p.target_close for p, _, _ in cohort)
                event_ids.update(keys)
                counts["selected_target_windows"] += 1
                counts["selected_rows"] += len(cohort)
                if any(not ok for _, _, ok in cohort):
                    counts["unverified_event_windows"] += 1
                    continue
                if any(p.outcome_received is None or p.outcome_received > known_at for p, _, _ in cohort):
                    counts["pending_target_windows"] += 1
                    continue
                if any(p.excluded for p, _, _ in cohort):
                    counts["excluded_target_windows"] += 1
                    continue
                counts["scored_target_windows"] += 1
                counts["scored_event_windows"] += bool(keys)
                counts["scored_surprise_windows"] += any(p.uses_surprise for p, _, _ in cohort)
                losses.append({arm: fmean(_loss(p, getattr(p.arms, arm)) for p, _, _ in cohort)
                               for arm in stock_news_trial.ARMS})
                execution = [execution_result(p, known_at) for p, _, _ in cohort]
                for result in execution:
                    counts["execution_" + result["status"] + "_rows"] += 1
                if all(r["status"] == "scored" for r in execution):
                    counts["scored_execution_windows"] += 1
                    net.append({arm: fmean(r["net_returns"][arm] for r in execution)
                                for arm in stock_news_trial.ARMS})
        complete = known_at >= end and not any(counts[k] for k in (
            "pending_target_windows", "excluded_target_windows", "unverified_event_windows"))
        deltas = {}
        for label, left, right in COMPARISONS:
            diffs = [row[left] - row[right] for row in losses]
            effective = counts[{"fundamentals": "scored_target_windows", "news": "scored_event_windows",
                                "surprise": "scored_surprise_windows"}[label]]
            deltas[label] = {"loss_reduction": fmean(diffs) if diffs and effective else None,
                             "participating_windows": effective,
                             "descriptive_95pct_interval": _interval(diffs) if complete and effective >= MIN_COHORTS else None}
        strata.append({"target": vars(target), "window": mode, "counts": dict(counts), "comparisons": deltas,
                       "mean_loss": {arm: fmean(row[arm] for row in losses) if losses else None
                                     for arm in stock_news_trial.ARMS},
                       "mean_net_return": {arm: fmean(row[arm] for row in net) if net else None
                                           for arm in stock_news_trial.ARMS}})
    return {"protocol": FOUR_ARM_PROTOCOL, "strata": strata,
            "registered_rows": sum(s["counts"]["registered"] for s in strata),
            "verified_event_windows": sum(s["counts"].get("scored_event_windows", 0) for s in strata)}


def _loss(pair, forecast):
    err = abs(forecast - pair.outcome)
    if pair.target.target == "direction_up":
        return err ** 2
    if pair.target.target == "close_price":
        return 100 * err / abs(pair.origin_value)
    return err


def _interval(differences):
    """Paired moving-block bootstrap of non-overlapping cohort losses, never of individual securities."""
    rng = Random(317431)
    n = len(differences)
    block = max(1, round(n ** (1 / 3)))
    draws = []
    for _ in range(2000):
        sample = []
        while len(sample) < n:
            start = rng.randrange(n)
            sample.extend(differences[(start + j) % n] for j in range(min(block, n - len(sample))))
        draws.append(fmean(sample))
    draws.sort()
    return [draws[49], draws[1949]]


def evaluate(pairs, *, known_at, start=START, end=END, material_reader=None):
    """Compare the two registered arms. Strata are separate and never confer trade authorization."""
    if any(not isinstance(d, datetime) or d.utcoffset() is None for d in (known_at, start, end)) or not start < end:
        raise ValueError("Invalid holdout boundaries")
    groups = defaultdict(list)
    train_events = set()
    identities = set()
    for pair in pairs:
        if not isinstance(pair.issued, datetime) or pair.issued.utcoffset() is None:
            raise ValueError("Registration clock requires a timezone")
        if pair.issued > known_at:
            continue
        _validate(pair)
        keys, verified = _event_evidence(pair, material_reader)
        if pair.arms is not None:
            verified = verified and _verified_arms(pair, material_reader)
        session = pair.origin_close.astimezone(ZoneInfo(pair.target.session_timezone)).date()
        identity = (pair.target, pair.instrument, session)
        if identity in identities:
            raise ValueError("Duplicate economic forecast within a stratum")
        identities.add(identity)
        groups[pair.target].append((pair, keys, verified, session))
        if pair.issued < start:
            train_events.update(keys)

    result = []
    for target, rows in sorted(groups.items()):
        counts = Counter()
        cohorts = defaultdict(list)
        for pair, keys, verified, session in rows:
            counts["registered_rows"] += 1
            counts["event_matched_rows"] += bool(keys)
            counts["verified_event_rows"] += bool(keys) and verified
            if pair.issued < start:
                counts["development_rows"] += 1
                if pair.outcome_received is not None and pair.outcome_received <= known_at:
                    counts["development_excluded_rows" if pair.excluded else "development_settled_rows"] += 1
                if pair.target_close >= start:
                    counts["development_crossing_boundary"] += 1
            elif pair.origin_close < start or pair.target_close >= end:
                counts["outside_complete_holdout_window"] += 1
            else:
                cohorts[session].append((pair, keys, verified))

        last_close = None
        held_keys = set()
        losses = []
        exposed_dates = 0
        for _, cohort in sorted(cohorts.items()):
            origin = min(p.origin_close for p, _, _ in cohort)
            keys = set().union(*(keys for _, keys, _ in cohort))
            reason = None
            if keys & train_events:
                reason = "shares_development_event"
            elif last_close is not None and origin < last_close:
                reason = "overlapping_holdout_window"
            elif keys & held_keys:
                reason = "repeated_holdout_event"
            if reason:
                counts[reason] += len(cohort)
                continue
            # Choose the full date before looking at any outcomes. A missing date never shifts the test.
            last_close = max(pair.target_close for pair, _, _ in cohort)
            held_keys.update(keys)
            counts["selected_cohorts"] += 1
            counts["selected_rows"] += len(cohort)
            unverified = sum(not verified for _, _, verified in cohort)
            counts["unverified_selected_rows"] += unverified
            pending = excluded = 0
            for pair, _, _ in cohort:
                if pair.outcome_received is None or pair.outcome_received > known_at:
                    pending += 1
                elif pair.excluded:
                    excluded += 1
            counts["pending_rows"] += pending
            counts["excluded_rows"] += excluded
            if pending or excluded or unverified:
                continue
            exposed_dates += bool(keys)
            losses.append((fmean(_loss(p, p.baseline) for p, _, _ in cohort),
                           fmean(_loss(p, p.with_news) for p, _, _ in cohort)))
        gaps = []
        if known_at < end:
            gaps.append("holdout_not_closed")
        if not counts["verified_event_rows"]:
            gaps.append("no_verified_matched_event")
        if counts["unverified_selected_rows"]:
            gaps.append("unverified_selected_event_material")
        if counts["pending_rows"] or counts["excluded_rows"]:
            gaps.append("incomplete_selected_pairs")
        if exposed_dates < MIN_COHORTS:
            gaps.append("insufficient_independent_event_cohorts")
        differences = [base - news for base, news in losses]
        result.append({
            **vars(target), "loss": LOSSES[target.target], "counts": dict(counts),
            "scored_cohorts": len(losses), "scored_event_cohorts": exposed_dates,
            "required_event_cohorts": MIN_COHORTS, "gaps": gaps,
            "baseline_loss": fmean(p[0] for p in losses) if losses else None,
            "with_news_loss": fmean(p[1] for p in losses) if losses else None,
            "paired_loss_reduction": fmean(differences) if differences else None,
            "paired_95pct_interval": _interval(differences) if not gaps else None,
        })
    present = {target.asset_family for target in groups}
    return {"protocol": "paired-news-holdout-v1", "known_at": known_at.isoformat(),
            "holdout_start": start.isoformat(), "holdout_end_exclusive": end.isoformat(),
            "interval_scope": "per_stratum_descriptive", "strata": result,
            "registered_rows": sum(group["counts"]["registered_rows"] for group in result),
            "verified_event_rows": sum(group["counts"]["verified_event_rows"] for group in result),
            "families_without_paired_registrations": sorted(set(FAMILIES) - present),
            "four_arm": _four_arm_report(groups, known_at, start, end)}


def stock_archive_pairs(root):
    """Use only registrations and settlements reproducible from the retained stock trial."""
    with state_read_lock(root):
        trials.check(root)
        batches, settlements = trials.saved_trial(root)
        attachments = trials.saved_records(root, "news_registrations")
        attached = {}
        for record in attachments.values():
            digest = record["base_sha256"]
            raw = supplements._raw(root, "news_inputs", record["calendar_sha256"])
            issued = trials.old.stamp(record["issued_at"])
            if (digest in attached or digest not in batches or "experiment" in batches[digest]
                    or supplements.make_record(root, digest, batches[digest], raw, issued, frozen=record["experiment"]) != record):
                raise ValueError("Inconsistent supplemental news registration")
            attached[digest] = record
        outcomes = {}
        for packet in settlements.values():
            for outcome in packet["outcomes"]:
                outcomes[packet["batch_sha256"], outcome["row"]] = (outcome, trials.old.stamp(packet["settled_at"]))
        pairs = []
        for digest, batch in batches.items():
            record = attached.get(digest, batch)
            experiment = record.get("experiment")
            if batch["layer"] != "stock" or not experiment:
                continue
            calendar_hash = record["calendar_sha256"] if digest in attached else experiment["calendar_sha256"]
            calendar = json.loads(supplements._raw(root, "news_inputs", calendar_hash))
            originals = {(e["event_id"], e["revision"]): e for e in calendar.get("event_records", [])}
            events = {e["event_id"]: originals[e["event_id"], e["revision"]] for e in experiment["events"]}
            issued = trials.old.stamp(record["issued_at"])
            market = batch["market"]
            rules = batch["calendar_rules"]
            origin_close = trials.planned_close(market, batch["origin"], rules)
            for i, row in enumerate(batch["rows"]):
                arms = record["rows"].get(str(i)) if digest in attached else row.get("news_trial")
                if not arms:
                    continue
                if row["target"] != "absolute":
                    raise ValueError("Stock news overlay is registered only for absolute direction")
                horizon = row["horizon"]
                if row.get("target_close_at"):
                    close = trials.old.stamp(row["target_close_at"])
                else:
                    day = trials.planned_sessions(market, batch["origin"], horizon, rules)[-1]
                    close = trials.planned_close(market, day, rules)
                outcome, received = outcomes.get((digest, i), ({}, None))
                target = Target("stock", market, horizon, "direction_up", "probability", row["basis"],
                                batch["method_version"], experiment["protocol"]["version"],
                                trials.quote_sessions.CASH_QUOTE_SESSIONS[market][0])
                forecasts = tuple(arms[k] for k in stock_news_trial.ARMS)
                modern = stock_news_trial.uses_four_arms(experiment["protocol"])
                full = None
                window = None
                if modern and digest not in attached and batch.get("evidence_version") == trials.EVIDENCE_VERSION:
                    full = ArmForecasts(*forecasts, surprise_event_ids=tuple(arms["surprise_event_ids"]))
                    mode = ("strict_before_overnight" if batch.get("clock_version") ==
                            trials.equity_trial_clock.STRICT_US_CLOCK_VERSION else "before_regular_cash_session")
                    sessions = batch["target_sessions"][:horizon]
                    window = ForecastWindow(
                        mode, max(trials.old.stamp(batch["model_received_at"]), trials.old.stamp(experiment["cutoff"])),
                        trials.old.stamp(batch["latest_issue"]),
                        (origin_close, *(trials.planned_close(market, day, rules) for day in sessions)),
                        tuple(rules),
                    )
                pairs.append(Pair(target, row["key"], origin_close, issued, close, arms["price_and_earnings"],
                                  arms["news_and_surprise"], tuple(events[k] for k in arms["event_ids"]),
                                  outcome=outcome.get("outcome"), outcome_received=received,
                                  uses_surprise=bool(arms["surprise_event_ids"]) if modern
                                  else arms["news"] != arms["news_and_surprise"],
                                  excluded=bool(outcome) and outcome["status"] != "已结算",
                                  arms=full, window=window, legacy_arms=forecasts if full is None else None,
                                  execution_exclusion="no_complete_holding_session_after_entry"
                                  if full is not None and horizon == 1 else None))
        return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--known-at", required=True, help="ISO timestamp with timezone")
    args = parser.parse_args()
    cutoff = trials.old.stamp(args.known_at)
    report = evaluate(stock_archive_pairs(args.root), known_at=cutoff,
                      material_reader=lambda path: trials._frozen_bytes(args.root, trials.DIRECTORY / "news_inputs", path.stem))
    if __package__:
        from .non_equity_forward import load_verified
    else:
        from non_equity_forward import load_verified
    reference = [r for r in load_verified(args.root)["rows"] if trials.old.stamp(r["registered_at"]) <= cutoff]
    report["reference_only"] = {"fund_premium_registrations": len(reference),
                                "fund_premium_settled": sum(bool(r["recorded_at"]) and
                                trials.old.stamp(r["recorded_at"]) <= cutoff for r in reference),
                                "reason": "model_premium_vs_unchanged_premium_has_no_registered_news_ablation"}
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

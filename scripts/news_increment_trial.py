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
from math import isfinite, sqrt
from pathlib import Path
from random import Random
from statistics import fmean
from typing import Any, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if __package__:
    from . import equity_challenger_trials as trials, stock_news_supplement as supplements
    from . import quote_sessions, stock_news_trial
    from .gir_core import calendars as repo_calendars
    from .gir_core.news_materials import primary_source_digest
    from .gir_core.events import event_record_error, policy_news, source_document_url
    from .models_v2 import scoring
    from .models_v2.scoring import (
        benjamini_hochberg_fdr,
        clark_west_test as clark_west_nested_test,
        deflated_sharpe_ratio,
        diebold_mariano as diebold_mariano_hln,
        stationary_block_bootstrap_ci,
        student_t_one_sided_p,
    )
    from .providers import us_cash_calendar
    from .state_transaction import state_read_lock
else:
    import equity_challenger_trials as trials, stock_news_supplement as supplements
    import quote_sessions, stock_news_trial
    from gir_core import calendars as repo_calendars
    from gir_core.news_materials import primary_source_digest
    from gir_core.events import event_record_error, policy_news, source_document_url
    from models_v2 import scoring
    from models_v2.scoring import (
        benjamini_hochberg_fdr,
        clark_west_test as clark_west_nested_test,
        deflated_sharpe_ratio,
        diebold_mariano as diebold_mariano_hln,
        stationary_block_bootstrap_ci,
        student_t_one_sided_p,
    )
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
PROTOCOL_V5 = stock_news_trial.PROTOCOL_V5
FOUR_ARM_PROTOCOL_V5 = "four-arm-news-holdout-v5"
V5_PROTOCOLS = frozenset({PROTOCOL_V5, FOUR_ARM_PROTOCOL_V5})
MARKET_FRICTION_SCHEDULE = stock_news_trial.MARKET_FRICTION_SCHEDULE
COMPARISONS = (("fundamentals", "price", "price_and_earnings"),
               ("news", "price_and_earnings", "news"),
               ("surprise", "news", "news_and_surprise"))


def is_v5_protocol(protocol: Any) -> bool:
    if isinstance(protocol, str):
        return protocol in V5_PROTOCOLS or stock_news_trial.uses_v5_protocol(protocol)
    return stock_news_trial.uses_v5_protocol(protocol)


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


_REPO_ROOT = Path(__file__).resolve().parents[1]
_MARKET_STATE_PATH = _REPO_ROOT / "equity" / "state" / "market_state.json"


def default_cash_calendar_rules(
    market: str | None = None,
    *,
    root: Path | None = None,
) -> tuple[dict[str, Any], ...]:
    """Load statutory market holiday & half-day rules from `gir_core.calendars` + repo `market_state.json`."""
    raw_rules: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, tuple[str, ...]]] = set()

    def _add_rule(rule_type: str, start_day: str, markets_affected: Sequence[str], end_day: str | None = None) -> None:
        m_tuple = tuple(sorted(str(m) for m in markets_affected if m))
        if not rule_type or not start_day or not m_tuple:
            return
        end_s = end_day or start_day
        sig = (rule_type, start_day, end_s, m_tuple)
        if sig in seen:
            return
        seen.add(sig)
        rec: dict[str, Any] = {
            "type": rule_type,
            "date_cst": start_day,
            "markets_affected": list(m_tuple),
        }
        if end_day and end_day != start_day:
            rec["end_date_cst"] = end_day
        raw_rules.append(rec)

    for closures in repo_calendars.MAINLAND_CASH_CLOSURES.values():
        for day in sorted(closures):
            _add_rule("full_holiday", day, ("a_share",))
    for closures in repo_calendars.HK_CLOSED_DATES.values():
        for day in sorted(closures):
            _add_rule("full_holiday", day, ("hk_stock",))
    for day in sorted(repo_calendars.HK_HALF_DAYS):
        _add_rule("half_day", day, ("hk_stock",))
    for closures in repo_calendars.US_CLOSED_DATES.values():
        for day in sorted(closures):
            _add_rule("full_holiday", day, ("us_stock",))
    for day in sorted(repo_calendars.US_HALF_DAYS):
        _add_rule("half_day", day, ("us_stock",))

    state_path = (Path(root) / "equity" / "state" / "market_state.json") if root is not None else _MARKET_STATE_PATH
    if state_path.is_file():
        try:
            state_doc = json.loads(state_path.read_text(encoding="utf-8"))
            overrides = state_doc.get("calendar_overrides") if isinstance(state_doc, dict) else None
            if isinstance(overrides, list):
                session_types = quote_sessions.CLOSED_SESSION_TYPES | {"half_day"}
                for entry in overrides:
                    if not isinstance(entry, dict):
                        continue
                    r_type = entry.get("type")
                    start_day = quote_sessions.valid_iso_date(entry.get("date_cst"))
                    mkts = entry.get("markets_affected")
                    if r_type not in session_types or not start_day or not isinstance(mkts, list):
                        continue
                    end_day = quote_sessions.valid_iso_date(entry.get("end_date_cst", start_day)) or start_day
                    _add_rule(r_type, start_day, mkts, end_day=end_day)
        except (OSError, ValueError, TypeError):
            pass

    if market is not None:
        market_id = str(market).replace("-", "_")
        return tuple(r for r in raw_rules if market_id in r["markets_affected"])
    return tuple(raw_rules)


def official_cash_window(pair, *, calendar_rules=None):
    """Verify official cash trading-calendar session alignment for US, HK, and A-share venues."""
    market = pair.target.market
    if market == "us-stock":
        return official_us_cash_window(pair)
    if (
        pair.target.asset_family not in {"stock", "equity_index", "sector", "fund"}
        or market not in {"hk-stock", "a-share"}
        or pair.target.session_timezone != trials.old.ZONES[market]
        or pair.target.horizon_sessions > 252
    ):
        raise ValueError("This producer adapter supports US, HK, and A-share cash-market horizons only")
    default_rules = default_cash_calendar_rules(market)
    effective_rules = (*default_rules, *calendar_rules) if calendar_rules else default_rules
    local = ZoneInfo(pair.target.session_timezone)
    origin_day = pair.origin_close.astimezone(local).date().isoformat()
    sessions = trials.planned_sessions(market, origin_day, pair.target.horizon_sessions, effective_rules)
    closes = tuple(trials.planned_close(market, day, effective_rules) for day in sessions)
    deadline = trials.deadline(market, origin_day, effective_rules, trials.CLOCK_VERSION)
    if pair.origin_close != closes[0] or pair.target_close != closes[-1]:
        raise ValueError("Origin or target is not the registered exchange close")
    if pair.issued >= deadline:
        raise ValueError("Registration must precede the next regular cash session open")
    return closes, deadline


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
    if (not window or window.mode not in {
        "strict_before_overnight", "before_regular_cash_session",
        "official_us_cash", "official_hk_cash", "official_cn_cash",
    }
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
    elif window.mode in {"official_hk_cash", "official_cn_cash"}:
        expected_market = "hk-stock" if window.mode == "official_hk_cash" else "a-share"
        if pair.target.market != expected_market:
            raise ValueError("Cash calendar window mode does not match target market")
        expected, deadline = official_cash_window(pair, calendar_rules=window.calendar_rules)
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
    v5 = is_v5_protocol(pair.target.protocol)
    for event in pair.events:
        for clock in (pair.window.input_received, pair.issued):
            result = policy_news({"event_records": [event]}, clock.isoformat(), purpose="direction", material_reader=reader)
            effects = stock_news_trial.verified_effects(event, result[0], reader, v5=v5) if result else []
            matched = [x for x in effects if x["instrument_id"] == pair.instrument
                       and x["horizon_sessions"] == pair.target.horizon_sessions]
            if not matched or (event["event_id"] in pair.arms.surprise_event_ids and not matched[0]["surprise"]):
                return False
    return True


def _sample_moments(series: Sequence[float]) -> tuple[float, float, float, float]:
    """Return (mean, std, skewness, kurtosis) for a finite sequence."""
    n = len(series)
    if n < 2:
        mu = float(series[0]) if n == 1 else 0.0
        return mu, 0.0, 0.0, 3.0
    mu = sum(series) / n
    diffs = [x - mu for x in series]
    var = sum(d * d for d in diffs) / (n - 1)
    sd = sqrt(max(0.0, var))
    if sd <= 1e-12:
        return mu, 0.0, 0.0, 3.0
    m3 = sum((d / sd) ** 3 for d in diffs) / n
    m4 = sum((d / sd) ** 4 for d in diffs) / n
    return mu, sd, m3, max(m4, m3 * m3 + 1.0)


def evaluate_v5_four_arm_statistics(
    losses: Sequence[dict[str, float]],
    *,
    actuals: Sequence[float] | None = None,
    arm_forecasts: Sequence[dict[str, float]] | None = None,
    cw_f_series_by_comparison: dict[str, Sequence[float]] | None = None,
    cw_mspe_by_comparison: dict[str, tuple[float, float]] | None = None,
    net_returns: Sequence[dict[str, float]] | None = None,
    horizon: int = 5,
    alpha: float = 0.05,
    fdr_q: float = 0.10,
    m_trials: int = 3,
    n_boot: int = 1000,
    seed: int = 42,
    market: str | None = None,
) -> dict[str, Any]:
    """Rigorous v5 statistical inference: Stationary Block Bootstrap, Clark-West, DM-HLN, BH-FDR & DSR."""
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon < 1:
        raise ValueError(f"horizon must be a positive integer, got {horizon!r}")
    n = len(losses)
    n_eff_int = n // horizon
    comparisons_out: dict[str, dict[str, Any]] = {}
    fdr_labels: list[str] = []
    fdr_p_values: list[float] = []
    fdr_eligible_improvement: list[bool] = []

    has_cw_point_inputs = (
        actuals is not None
        and arm_forecasts is not None
        and len(actuals) == n
        and len(arm_forecasts) == n
        and n >= 5
    )

    for label, left, right in COMPARISONS:
        left_losses = [float(row[left]) for row in losses]
        right_losses = [float(row[right]) for row in losses]
        diffs = [l_val - r_val for l_val, r_val in zip(left_losses, right_losses)]
        mean_red = fmean(diffs) if diffs else None

        if n >= 2:
            sbb = stationary_block_bootstrap_ci(diffs, alpha=alpha, n_boot=n_boot, seed=seed)
        else:
            sbb = {"n": n, "status": "insufficient_observations", "significant": False, "p_value": 1.0}

        if n >= 5:
            dm = diebold_mariano_hln(right_losses, left_losses, horizon=horizon)
            if dm.get("status") == "ok":
                dm["p_value_one_sided_improvement"] = round(
                    student_t_one_sided_p(float(dm["dm_t_stat"]), int(dm["df"]), upper=False), 6,
                )
            else:
                dm["p_value_one_sided_improvement"] = 1.0
        else:
            dm = {
                "n": n,
                "horizon": horizon,
                "status": "insufficient_observations",
                "p_value": 1.0,
                "p_value_one_sided_improvement": 1.0,
                "significant_at_05": False,
            }

        has_precomputed_cw = (
            cw_f_series_by_comparison is not None
            and label in cw_f_series_by_comparison
            and len(cw_f_series_by_comparison[label]) == n
            and n >= 5
        )
        if has_precomputed_cw:
            sq1_m, sq2_m = (
                cw_mspe_by_comparison[label]
                if (cw_mspe_by_comparison is not None and label in cw_mspe_by_comparison)
                else (fmean(left_losses), fmean(right_losses))
            )
            cw = scoring._clark_west_from_f_series(
                [float(v) for v in cw_f_series_by_comparison[label]],
                sq1_mean=float(sq1_m),
                sq2_mean=float(sq2_m),
                horizon=horizon,
            )
        elif has_cw_point_inputs:
            cw = clark_west_nested_test(
                [float(y) for y in actuals],
                [float(f[left]) for f in arm_forecasts],
                [float(f[right]) for f in arm_forecasts],
                horizon=horizon,
            )
        else:
            cw = {
                "n": n,
                "horizon": horizon,
                "status": "forecasts_not_supplied" if n >= 5 else "insufficient_observations",
                "p_value": 1.0,
                "p_value_one_sided": 1.0,
                "significant_at_05": False,
            }

        # Fail closed whenever N_eff < 12 (never bypass via small-sample SBB) and strictly
        # gate improvement direction (mean_loss_reduction > 0) with one-sided improvement p-values.
        improved = mean_red is not None and mean_red > 0.0
        if n_eff_int < 12:
            p_primary = 1.0
            p_source = "insufficient_effective_blocks" if n >= 5 else "insufficient_observations"
        elif not improved:
            p_primary = 1.0
            p_source = "non_positive_loss_reduction"
        elif (has_precomputed_cw or has_cw_point_inputs) and cw.get("status") == "ok":
            p_primary = float(cw["p_value_one_sided"])
            p_source = "clark_west_nested"
        elif n >= 5 and dm.get("status") == "ok":
            p_primary = float(dm["p_value_one_sided_improvement"])
            p_source = "diebold_mariano_hln"
        else:
            p_primary = 1.0
            p_source = "insufficient_effective_blocks"

        fdr_labels.append(label)
        fdr_p_values.append(p_primary)
        fdr_eligible_improvement.append(bool(n_eff_int >= 12 and improved))
        comparisons_out[label] = {
            "restricted_arm": left,
            "unrestricted_arm": right,
            "mean_loss_reduction": round(mean_red, 6) if mean_red is not None else None,
            "stationary_block_bootstrap": sbb,
            "diebold_mariano_hln": dm,
            "clark_west_nested": cw,
            "primary_p_value": round(p_primary, 6),
            "primary_p_source": p_source,
        }

    bh_fdr = benjamini_hochberg_fdr(fdr_p_values, q=fdr_q)
    gated_rejected = [
        bool(bh_fdr["rejected"][idx] and fdr_eligible_improvement[idx])
        for idx in range(len(fdr_labels))
    ]
    bh_fdr["rejected"] = gated_rejected
    bh_fdr["rejected_indices"] = [i for i, flag in enumerate(gated_rejected) if flag]
    bh_fdr["n_rejected"] = sum(gated_rejected)
    bh_by_label = {
        label: {
            "raw_p_value": round(fdr_p_values[idx], 6),
            "adjusted_q_value": bh_fdr["adjusted_p_values"][idx],
            "rejected_at_fdr": gated_rejected[idx],
        }
        for idx, label in enumerate(fdr_labels)
    }
    bh_fdr["by_comparison"] = bh_by_label

    # Deflated Sharpe Ratio across net-of-cost arm returns
    dsr_by_arm: dict[str, dict[str, Any]] = {}
    if net_returns and len(net_returns) >= 2:
        n_ret = len(net_returns)
        n_eff = n_ret / float(horizon)
        arm_series = {arm: [float(r[arm]) for r in net_returns] for arm in stock_news_trial.ARMS}
        arm_sharpes: dict[str, float] = {}
        arm_moments: dict[str, tuple[float, float, float, float]] = {}
        for arm, vals in arm_series.items():
            mu, sd, skew, kurt = _sample_moments(vals)
            arm_moments[arm] = (mu, sd, skew, kurt)
            arm_sharpes[arm] = (mu / sd) if sd > 1e-12 else 0.0
        sr_vals = list(arm_sharpes.values())
        sr_mean = fmean(sr_vals)
        sr_var = sum((s - sr_mean) ** 2 for s in sr_vals) / max(1, len(sr_vals) - 1)
        eff_trials = max(int(m_trials), len(stock_news_trial.ARMS))
        for arm in stock_news_trial.ARMS:
            _, _, skew, kurt = arm_moments[arm]
            dsr_by_arm[arm] = deflated_sharpe_ratio(
                arm_sharpes[arm],
                sr_var,
                n_eff=n_eff,
                m_trials=eff_trials,
                skewness=skew,
                kurtosis=kurt,
            )
    else:
        for arm in stock_news_trial.ARMS:
            dsr_by_arm[arm] = {
                "dsr": 0.0,
                "passes_95": False,
                "status": "insufficient_net_returns",
            }

    out: dict[str, Any] = {
        "protocol": PROTOCOL_V5,
        "n_windows": n,
        "horizon": horizon,
        "alpha": alpha,
        "fdr_q": fdr_q,
        "comparisons": comparisons_out,
        "bh_fdr": bh_fdr,
        "deflated_sharpe_by_arm": dsr_by_arm,
    }
    if market is not None and market in MARKET_FRICTION_SCHEDULE:
        out["friction_schedule"] = stock_news_trial.market_friction_bps(market)
    return out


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
        cohort_cw_f, cohort_sq_errors = [], []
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
                # Compute per-security Clark-West differentials f_{i,t} BEFORE averaging across cohort
                # so balanced up/down cohorts never suffer Jensen's inequality collapse.
                cw_row: dict[str, float] = {}
                for label, left, right in COMPARISONS:
                    f_vals = []
                    for p, _, _ in cohort:
                        y_i = float(p.outcome)
                        p1_i = float(getattr(p.arms, left))
                        p2_i = float(getattr(p.arms, right))
                        f_vals.append((y_i - p1_i) ** 2 - ((y_i - p2_i) ** 2 - (p1_i - p2_i) ** 2))
                    cw_row[label] = fmean(f_vals)
                cohort_cw_f.append(cw_row)
                cohort_sq_errors.append({
                    arm: fmean((float(p.outcome) - float(getattr(p.arms, arm))) ** 2 for p, _, _ in cohort)
                    for arm in stock_news_trial.ARMS
                })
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
        stratum_row = {"target": vars(target), "window": mode, "counts": dict(counts), "comparisons": deltas,
                       "mean_loss": {arm: fmean(row[arm] for row in losses) if losses else None
                                     for arm in stock_news_trial.ARMS},
                       "mean_net_return": {arm: fmean(row[arm] for row in net) if net else None
                                           for arm in stock_news_trial.ARMS}}
        if is_v5_protocol(target.protocol):
            cw_f_by_comp = (
                {label: [row[label] for row in cohort_cw_f] for label, _, _ in COMPARISONS}
                if len(cohort_cw_f) == len(losses)
                else None
            )
            cw_mspe_by_comp = (
                {
                    label: (
                        fmean(row[left] for row in cohort_sq_errors),
                        fmean(row[right] for row in cohort_sq_errors),
                    )
                    for label, left, right in COMPARISONS
                }
                if cohort_sq_errors
                else None
            )
            # Cohorts above are already filtered to strictly non-overlapping (first >= last_close),
            # so pass horizon=1 to avoid double-penalizing effective sample size N_eff.
            stratum_row["v5_statistics"] = evaluate_v5_four_arm_statistics(
                losses,
                cw_f_series_by_comparison=cw_f_by_comp,
                cw_mspe_by_comparison=cw_mspe_by_comp,
                net_returns=net if net else None,
                horizon=1,
                market=target.market,
            )
            if target.market in MARKET_FRICTION_SCHEDULE:
                stratum_row["friction_schedule"] = stock_news_trial.market_friction_bps(target.market)
        strata.append(stratum_row)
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

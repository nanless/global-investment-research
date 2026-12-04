"""Select forward events for the commodity and fixed-income risk models."""

from __future__ import annotations

from datetime import date, datetime, time
import re

if "." in __package__:
    from ..gir_core.events import INACTIVE_STATES, cutoff_time, evidence_time, news_status, schedule_visible, scheduled_events
    from ..source_links import is_policy_event_source
else:
    from gir_core.events import INACTIVE_STATES, cutoff_time, evidence_time, news_status, schedule_visible, scheduled_events
    from source_links import is_policy_event_source


def upcoming_events(calendar: dict, cutoff: str, *, horizon_days: int, evidence_root=None, material_reader=None) -> list[dict]:
    """Use known schedules whose stated occurrence has not started at the cutoff."""
    stop = cutoff_time(cutoff)
    try:
        edition_known = bool(calendar.get("as_of_cst") and cutoff_time(calendar["as_of_cst"]) <= stop)
    except (TypeError, ValueError):
        edition_known = False
    by_id = {}
    unidentified = []
    for event in calendar.get("events") or ():
        if not isinstance(event, dict) or not is_policy_event_source(event.get("source_url")):
            continue
        if not schedule_visible({**event, "status": "scheduled"}, stop, legacy_known=edition_known):
            continue
        identity = event.get("event_id")
        if not isinstance(identity, str) or not identity.strip():
            unidentified.append(event)
            continue
        evidence = evidence_time(event, schedule=True)
        previous = by_id.get(identity)
        revised = previous is not None and evidence is not None and (previous[0] is None or evidence > previous[0])
        withdrawn = (previous is not None and evidence == previous[0]
                     and news_status(event) in INACTIVE_STATES | {"delayed"})
        if previous is None or revised or withdrawn:
            by_id[identity] = (evidence, event)

    events = []
    selected_schedules = [row for _, row in by_id.values()] + unidentified
    for event in scheduled_events({**calendar, "events": selected_schedules}, cutoff,
                                  evidence_root=evidence_root, material_reader=material_reader):
        try:
            day = date.fromisoformat(event.get("date_cst") or "")
        except (TypeError, ValueError):
            continue
        days_ahead = (day - stop.date()).days
        if not 0 <= days_ahead <= horizon_days:
            continue
        if days_ahead == 0:
            clock = event.get("time_cst")
            if not isinstance(clock, str) or event.get("date_precision") == "window_tbd":
                continue
            # For a stated interval, count down to its start, not its end.
            start = re.fullmatch(
                r"([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?"
                r"(?:\s*[–—-]\s*(?:[01]\d|2[0-3]):[0-5]\d(?:\s+\S.*)?)?",
                clock.strip(),
            )
            if not start:
                continue
            hour, minute, second = (int(part or 0) for part in start.groups())
            if datetime.combine(day, time(hour, minute, second), stop.tzinfo) <= stop:
                continue
        events.append(event)
    return events


def snapshot_observation_day(snapshot: dict, field: str, cutoff: date) -> date | None:
    """Require a named observation day before a snapshot numeric field contributes."""
    try:
        value = date.fromisoformat(snapshot.get(field) or "")
    except (TypeError, ValueError):
        return None
    return value if value <= cutoff else None

"""Field-Level Freshness & Rollup Assessment (100% Pure Python Stdlib).

Inspired by AI-Exchange freshness governance:
  1. `FieldFreshness`: immutable record capturing observed timestamp, evaluation `as_of`,
     age in hours, status (`fresh | warn | stale | future | missing`), and explicit `stale` flag.
  2. `assess_freshness(observed_at, as_of, warn_after_hours, error_after_hours)`:
     - Strictly treats future timestamps (`age < 0`) as `stale=True` (`status="future"`),
       preventing clock skew or future-dated entries from masquerading as fresh.
     - Fails closed (`stale=True`) on missing or unparseable timestamps.
  3. `aggregate_freshness(children)`:
     - Local-staleness rollup invariant: `stale = any(c.stale for c in children)`.
     - Fresh sibling partitions NEVER mask a stale partition.
  4. `assess_news_vs_snapshot_freshness(...)`:
     - Explicitly separates news publication time from snapshot refresh time so a newly
       rebuilt snapshot cannot disguise stale underlying news.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
import math
import re
from typing import Any, Sequence

from .time_cst import CST

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_SPACE_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})(?::(\d{2}))?(?:\s*(CST|UTC))?$")

_STATUS_SEVERITY: dict[str, int] = {
    "fresh": 0,
    "warn": 1,
    "stale": 2,
    "missing": 3,
    "invalid": 4,
    "future": 5,
}


def parse_timestamp(
    raw: str | date | datetime | None,
    *,
    default_tz: tzinfo = CST,
    date_only_end_of_day: bool = False,
) -> datetime | None:
    """Parse aware/naive ISO timestamp, `YYYY-MM-DD`, `YYYY-MM-DD HH:MM [CST]`, `date`, or `datetime`."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=default_tz)
    if isinstance(raw, date):
        t = time(23, 59, 59) if date_only_end_of_day else time(0, 0, 0)
        return datetime.combine(raw, t, tzinfo=default_tz)
    text = str(raw).strip()
    if not text:
        return None
    if _DATE_ONLY_RE.fullmatch(text):
        d = date.fromisoformat(text)
        t = time(23, 59, 59) if date_only_end_of_day else time(0, 0, 0)
        return datetime.combine(d, t, tzinfo=default_tz)
    m = _DATE_SPACE_TIME_RE.fullmatch(text)
    if m:
        d = date.fromisoformat(m.group(1))
        hh, mm = (int(x) for x in m.group(2).split(":"))
        ss = int(m.group(3) or 0)
        tz = CST if (m.group(4) in (None, "CST")) else datetime.fromisoformat("2000-01-01T00:00:00+00:00").tzinfo
        return datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=tz)
    norm = text.replace("Z", "+00:00")
    dt = datetime.fromisoformat(norm)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


@dataclass(frozen=True)
class FieldFreshness:
    """Immutable freshness assessment for a single field or rolled-up partition."""

    field: str
    observed_at: str | None
    as_of: str
    age_hours: float | None
    status: str
    stale: bool
    warn: bool
    warn_after_hours: float
    error_after_hours: float
    reason: str
    published_at: str | None = None
    snapshot_refreshed_at: str | None = None
    children: tuple[FieldFreshness, ...] = ()

    @property
    def stale_children(self) -> tuple[str, ...]:
        return tuple(c.field for c in self.children if c.stale)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "field": self.field,
            "observed_at": self.observed_at,
            "as_of": self.as_of,
            "age_hours": self.age_hours,
            "status": self.status,
            "stale": self.stale,
            "warn": self.warn,
            "warn_after_hours": self.warn_after_hours,
            "error_after_hours": self.error_after_hours,
            "reason": self.reason,
        }
        if self.published_at is not None:
            out["published_at"] = self.published_at
        if self.snapshot_refreshed_at is not None:
            out["snapshot_refreshed_at"] = self.snapshot_refreshed_at
        if self.children:
            out["stale_children"] = list(self.stale_children)
            out["children"] = [c.to_dict() for c in self.children]
        return out


def assess_freshness(
    observed_at: str | date | datetime | None,
    as_of: str | date | datetime,
    warn_after_hours: float,
    error_after_hours: float,
    *,
    field: str = "value",
    default_tz: tzinfo = CST,
    future_tolerance_seconds: float = 0.0,
    date_only_end_of_day: bool = False,
) -> FieldFreshness:
    """Assess single-field freshness against an explicit `as_of` cutoff.

    Hard invariants:
      - Missing or unparseable `observed_at` -> `stale=True`.
      - Future timestamp (`age_seconds < -future_tolerance_seconds`, i.e., `age < 0`) ->
        `status="future"`, `stale=True`, `reason="future_timestamp"`.
      - `age_hours > error_after_hours` -> `status="stale"`, `stale=True`.
      - `age_hours > warn_after_hours` -> `status="warn"`, `stale=False`, `warn=True`.
      - Otherwise -> `status="fresh"`, `stale=False`, `warn=False`.
    """
    warn_h = float(warn_after_hours)
    err_h = float(error_after_hours)
    if not math.isfinite(warn_h) or warn_h < 0.0:
        raise ValueError(f"warn_after_hours must be finite and >= 0, got {warn_after_hours!r}")
    if not math.isfinite(err_h) or err_h < warn_h:
        raise ValueError(
            f"error_after_hours ({error_after_hours!r}) must be finite and >= warn_after_hours ({warn_after_hours!r})"
        )
    tol_s = float(future_tolerance_seconds)
    if not math.isfinite(tol_s) or tol_s < 0.0:
        raise ValueError(f"future_tolerance_seconds must be finite and >= 0, got {future_tolerance_seconds!r}")

    as_of_dt = parse_timestamp(as_of, default_tz=default_tz, date_only_end_of_day=False)
    if as_of_dt is None:
        raise ValueError(f"as_of timestamp is required and must be valid, got {as_of!r}")
    as_of_iso = as_of_dt.isoformat()

    if observed_at is None or (isinstance(observed_at, str) and not observed_at.strip()):
        return FieldFreshness(
            field=field,
            observed_at=None,
            as_of=as_of_iso,
            age_hours=None,
            status="missing",
            stale=True,
            warn=True,
            warn_after_hours=warn_h,
            error_after_hours=err_h,
            reason="missing_timestamp",
        )

    try:
        obs_dt = parse_timestamp(observed_at, default_tz=default_tz, date_only_end_of_day=date_only_end_of_day)
    except (ValueError, TypeError):
        return FieldFreshness(
            field=field,
            observed_at=str(observed_at),
            as_of=as_of_iso,
            age_hours=None,
            status="invalid",
            stale=True,
            warn=True,
            warn_after_hours=warn_h,
            error_after_hours=err_h,
            reason="invalid_timestamp",
        )
    if obs_dt is None:
        return FieldFreshness(
            field=field,
            observed_at=None,
            as_of=as_of_iso,
            age_hours=None,
            status="missing",
            stale=True,
            warn=True,
            warn_after_hours=warn_h,
            error_after_hours=err_h,
            reason="missing_timestamp",
        )

    age_seconds = (as_of_dt - obs_dt).total_seconds()
    age_hours = round(age_seconds / 3600.0, 6)
    obs_iso = obs_dt.isoformat()

    if age_seconds < -tol_s:
        return FieldFreshness(
            field=field,
            observed_at=obs_iso,
            as_of=as_of_iso,
            age_hours=age_hours,
            status="future",
            stale=True,
            warn=True,
            warn_after_hours=warn_h,
            error_after_hours=err_h,
            reason="future_timestamp",
        )

    if age_hours > err_h:
        return FieldFreshness(
            field=field,
            observed_at=obs_iso,
            as_of=as_of_iso,
            age_hours=age_hours,
            status="stale",
            stale=True,
            warn=True,
            warn_after_hours=warn_h,
            error_after_hours=err_h,
            reason="expired",
        )

    if age_hours > warn_h:
        return FieldFreshness(
            field=field,
            observed_at=obs_iso,
            as_of=as_of_iso,
            age_hours=age_hours,
            status="warn",
            stale=False,
            warn=True,
            warn_after_hours=warn_h,
            error_after_hours=err_h,
            reason="aging_warn",
        )

    return FieldFreshness(
        field=field,
        observed_at=obs_iso,
        as_of=as_of_iso,
        age_hours=age_hours,
        status="fresh",
        stale=False,
        warn=False,
        warn_after_hours=warn_h,
        error_after_hours=err_h,
        reason="ok",
    )


def aggregate_freshness(
    children: Sequence[FieldFreshness],
    *,
    field: str = "aggregate",
    as_of: str | date | datetime | None = None,
) -> FieldFreshness:
    """Roll up partition freshness with strict local-staleness preservation.

    Hard invariant: `stale = any(c.stale for c in children)` (and fail-closed `True` on empty
    or invalid explicit `as_of`). Fresh partitions can NEVER mask a stale sibling partition.
    """
    items = tuple(children)
    resolved_as_of: str
    if as_of is not None:
        try:
            as_of_dt = parse_timestamp(as_of)
        except (ValueError, TypeError):
            as_of_dt = None
        if as_of_dt is None:
            return FieldFreshness(
                field=field,
                observed_at=None,
                as_of=str(as_of),
                age_hours=None,
                status="invalid",
                stale=True,
                warn=True,
                warn_after_hours=min((c.warn_after_hours for c in items), default=0.0),
                error_after_hours=min((c.error_after_hours for c in items), default=0.0),
                reason="invalid_as_of",
                children=items,
            )
        resolved_as_of = as_of_dt.isoformat()
    else:
        resolved_as_of = items[0].as_of if items else ""

    if not items:
        return FieldFreshness(
            field=field,
            observed_at=None,
            as_of=resolved_as_of,
            age_hours=None,
            status="missing",
            stale=True,
            warn=True,
            warn_after_hours=0.0,
            error_after_hours=0.0,
            reason="empty_children",
            children=(),
        )

    any_stale = any(c.stale for c in items)
    any_warn = any_stale or any(c.warn for c in items)
    worst = max(items, key=lambda c: (_STATUS_SEVERITY.get(c.status, 2), c.age_hours if c.age_hours is not None else float("inf")))

    finite_ages = [c.age_hours for c in items if c.age_hours is not None]
    # Preserve negative (future) age if any child is future-dated; else worst (max) age.
    neg_ages = [a for a in finite_ages if a < 0.0]
    agg_age: float | None
    if neg_ages:
        agg_age = min(neg_ages)
    elif finite_ages:
        agg_age = max(finite_ages)
    else:
        agg_age = None

    reason = (
        f"child_stale:{','.join(c.field for c in items if c.stale)}"
        if any_stale
        else (f"child_warn:{','.join(c.field for c in items if c.warn)}" if any_warn else "ok")
    )
    status = worst.status if (any_stale or any_warn) else "fresh"

    return FieldFreshness(
        field=field,
        observed_at=worst.observed_at,
        as_of=resolved_as_of,
        age_hours=agg_age,
        status=status,
        stale=any_stale,
        warn=any_warn,
        warn_after_hours=min(c.warn_after_hours for c in items),
        error_after_hours=min(c.error_after_hours for c in items),
        reason=reason,
        children=items,
    )


def assess_news_vs_snapshot_freshness(
    *,
    published_at: str | date | datetime | None,
    snapshot_refreshed_at: str | date | datetime | None,
    as_of: str | date | datetime,
    news_warn_hours: float = 24.0,
    news_error_hours: float = 72.0,
    snapshot_warn_hours: float = 4.0,
    snapshot_error_hours: float = 12.0,
    field: str = "news_snapshot",
    default_tz: tzinfo = CST,
) -> dict[str, Any]:
    """Evaluate news publication time and snapshot refresh time independently, then roll up.

    Prevents a freshly rebuilt snapshot from disguising stale underlying news articles, and
    flags logical inversion when `snapshot_refreshed_at < published_at`.
    """
    try:
        as_of_dt = parse_timestamp(as_of, default_tz=default_tz, date_only_end_of_day=False)
    except (ValueError, TypeError):
        as_of_dt = None
    if as_of_dt is None:
        raw_as_of = "" if as_of is None else str(as_of)
        raw_pub = None if published_at is None else str(published_at)
        raw_snap = None if snapshot_refreshed_at is None else str(snapshot_refreshed_at)
        pub_inv = FieldFreshness(
            field=f"{field}.published_at",
            observed_at=raw_pub,
            as_of=raw_as_of,
            age_hours=None,
            status="invalid",
            stale=True,
            warn=True,
            warn_after_hours=float(news_warn_hours),
            error_after_hours=float(news_error_hours),
            reason="invalid_as_of",
        )
        snap_inv = FieldFreshness(
            field=f"{field}.snapshot_refreshed_at",
            observed_at=raw_snap,
            as_of=raw_as_of,
            age_hours=None,
            status="invalid",
            stale=True,
            warn=True,
            warn_after_hours=float(snapshot_warn_hours),
            error_after_hours=float(snapshot_error_hours),
            reason="invalid_as_of",
        )
        agg_inv = FieldFreshness(
            field=field,
            observed_at=raw_pub or raw_snap,
            as_of=raw_as_of,
            age_hours=None,
            status="invalid",
            stale=True,
            warn=True,
            warn_after_hours=min(float(news_warn_hours), float(snapshot_warn_hours)),
            error_after_hours=min(float(news_error_hours), float(snapshot_error_hours)),
            reason="invalid_as_of",
            published_at=raw_pub,
            snapshot_refreshed_at=raw_snap,
            children=(pub_inv, snap_inv),
        )
        return {
            "field": field,
            "status": "invalid",
            "publication_freshness": pub_inv,
            "snapshot_freshness": snap_inv,
            "aggregate": agg_inv,
            "snapshot_predates_publication": False,
            "stale": True,
            "warn": True,
        }

    pub_f = assess_freshness(
        published_at,
        as_of_dt,
        news_warn_hours,
        news_error_hours,
        field=f"{field}.published_at",
        default_tz=default_tz,
    )
    snap_f = assess_freshness(
        snapshot_refreshed_at,
        as_of_dt,
        snapshot_warn_hours,
        snapshot_error_hours,
        field=f"{field}.snapshot_refreshed_at",
        default_tz=default_tz,
    )

    try:
        pub_dt = parse_timestamp(published_at, default_tz=default_tz) if published_at is not None else None
    except (ValueError, TypeError):
        pub_dt = None
    try:
        snap_dt = parse_timestamp(snapshot_refreshed_at, default_tz=default_tz) if snapshot_refreshed_at is not None else None
    except (ValueError, TypeError):
        snap_dt = None
    snapshot_predates_publication = bool(pub_dt is not None and snap_dt is not None and snap_dt < pub_dt)

    rolled = aggregate_freshness((pub_f, snap_f), field=field, as_of=as_of_dt)
    aggregate = FieldFreshness(
        field=rolled.field,
        observed_at=rolled.observed_at,
        as_of=rolled.as_of,
        age_hours=rolled.age_hours,
        status="future" if snapshot_predates_publication and not rolled.stale else rolled.status,
        stale=rolled.stale or snapshot_predates_publication,
        warn=rolled.warn or snapshot_predates_publication,
        warn_after_hours=rolled.warn_after_hours,
        error_after_hours=rolled.error_after_hours,
        reason="snapshot_predates_publication" if snapshot_predates_publication else rolled.reason,
        published_at=pub_f.observed_at,
        snapshot_refreshed_at=snap_f.observed_at,
        children=rolled.children,
    )
    return {
        "field": field,
        "status": aggregate.status,
        "publication_freshness": pub_f,
        "snapshot_freshness": snap_f,
        "aggregate": aggregate,
        "snapshot_predates_publication": snapshot_predates_publication,
        "stale": aggregate.stale,
        "warn": aggregate.warn,
    }


__all__ = [
    "FieldFreshness",
    "aggregate_freshness",
    "assess_freshness",
    "assess_news_vs_snapshot_freshness",
    "parse_timestamp",
]

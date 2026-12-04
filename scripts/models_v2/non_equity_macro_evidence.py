"""Dated inputs shared by the commodity and fixed-income models."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from math import isfinite
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

if "." in __package__:
    from ..gir_core.events import cutoff_time
    from ..gir_core.observations import _timestamp
else:
    from gir_core.events import cutoff_time
    from gir_core.observations import _timestamp

from .non_equity_calendar import snapshot_observation_day


def finite_number(value):
    if type(value) in (int, float) and isfinite(value):
        return float(value)
    return None


def _link(value):
    if not isinstance(value, str) or not value.startswith("https://"):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    return parsed if parsed.netloc == parsed.hostname and parsed.hostname else None


def _series_source(value, series):
    url = _link(value)
    if not url or url.netloc != "fred.stlouisfed.org":
        return False
    return url.path == f"/series/{series}" or (
        url.path == "/graph/fredgraph.csv" and parse_qs(url.query).get("id") == [series]
    )


def _source_matches(value, key):
    url = _link(value)
    if not url:
        return False
    if key in {"PCE", "GDP"}:
        kind = "personal-income-and-outlays-" if key == "PCE" else "gross-domestic-product-"
        return url.netloc == "www.bea.gov" and url.path.startswith("/news/") and kind in url.path
    if key == "claims":
        return url.netloc == "www.dol.gov" and (
            url.path == "/ui/data.pdf"
            or (url.path.startswith("/sites/dolgov/files/OPA/newsreleases/ui-claims/") and url.path.endswith(".pdf"))
        )
    return _series_source(value, key)


def dated_macro_anchors(snapshot, cutoff):
    """Keep input-specific source and observation clocks. A missing input stays missing."""
    if not cutoff:
        return {}
    stop = cutoff_time(cutoff)
    definitions = (
        ("hy_oas_bp", "hy_oas", "BAMLH0A0HYM2", 7),
        ("ccc_oas_bp", "ccc_oas", "BAMLH0A3HYC", 7),
        ("us_core_pce_oct_yoy_pct", "us_core_pce", "PCE", 75),
        ("us_q3_gdp_2nd_pct", "us_q3_gdp", "GDP", 140),
        ("us_initial_claims_k", "us_initial_claims", "claims", 18),
        ("t10yie_fred_pct", "t10yie_fred", "T10YIE", 7),
    )
    anchors = {}
    for field, prefix, source_kind, max_age in definitions:
        value = finite_number(snapshot.get(field))
        day = snapshot_observation_day(snapshot, f"{prefix}_observation_date", stop.date())
        source = snapshot.get(f"{prefix}_source")
        received_at = _timestamp(snapshot.get(f"{prefix}_received_at"))
        if value is None or not day or stop.date() - day > timedelta(days=max_age):
            continue
        if not _source_matches(source, source_kind):
            continue
        # The existing same-edition FRED reference already carries its exact observed date and series.
        if received_at is None and (source_kind != "T10YIE" or f"{prefix}_received_at" in snapshot):
            continue
        if received_at is not None and (received_at > stop or received_at.astimezone(stop.tzinfo).date() < day):
            continue
        if source_kind not in {"PCE", "GDP", "T10YIE"} and value < 0.0:
            continue
        anchors[field] = {"value": value, "observation_date": day.isoformat(), "source_url": source,
                          "received_at": received_at.isoformat() if received_at else None}
    return anchors


def treasury_snapshot_observation(snapshot, field, snapshot_at, *, archive_day=None):
    """Select a dated U.S. Treasury curve observation known when the snapshot was made."""
    if snapshot_at is None:
        return None
    real = field == "dfii10_live_pct"
    prefix = "dfii10_treasury" if real else "us_nominal_treasury"
    day_key = prefix + ("_date" if real else "_observation_date")
    curve_path = "daily_treasury_real_yield_curve" if real else "daily_treasury_yield_curve"
    source = f"https://home.treasury.gov/api/rates/{curve_path}/current.json"
    ny = ZoneInfo("America/New_York")
    local_day = snapshot_at.astimezone(ny).date()
    day = snapshot_observation_day(snapshot, day_key, local_day)
    value = finite_number(snapshot.get(field))
    if (day is None or value is None or snapshot.get(f"{prefix}_source") != source
            or (archive_day is not None and day.isoformat() < archive_day)):
        return None
    available_from = datetime.combine(day, time(15, 30), ny)
    if available_from > snapshot_at:
        return None
    receipt_key = f"{prefix}_received_at"
    received = _timestamp(snapshot.get(receipt_key))
    if (day == local_day or receipt_key in snapshot) and (received is None or not available_from <= received <= snapshot_at):
        return None
    observation = {"observed_on": day.isoformat(), "url": source, "yield_pct": value,
                   "basis": "edition_snapshot_reference"}
    if received is not None:
        observation["received_at"] = received.isoformat()
    return observation


def live_vix_anchor(snapshot, cutoff):
    if not cutoff:
        return None
    stop = cutoff_time(cutoff)
    value = finite_number(snapshot.get("vix_live"))
    observed = _timestamp(snapshot.get("vix_live_source_observed_at"))
    received = _timestamp(snapshot.get("vix_live_received_at"))
    if (snapshot.get("vix_live_source") != "https://cdn-api.cboe.com/api/global/delayed_quotes/quotes/_VIX.json"
            or not value or value < 0 or observed is None or received is None
            or not stop - timedelta(minutes=30) <= observed <= received <= stop):
        return None
    return {"value": value, "observed_at": observed.isoformat(), "received_at": received.isoformat(),
            "source_url": snapshot["vix_live_source"]}

"""Authorize a new gold allocation from the same edition's verified gate state."""
from __future__ import annotations

from datetime import datetime, timedelta

from .time_cst import CST, edition_window, parse_iso_aware

ENTRY_GATE_IDS = ("real_yield", "rate_spread", "vix", "ny_close")

ASHARE_GOLD_LOCKED_STOCKS: frozenset[str] = frozenset({"600547", "601899"})
GOLD_LOCKED_STOCK_CODES: frozenset[str] = frozenset({
    "600547",
    "601899",
    "02899.HK",
    "06181.HK",
    "01929.HK",
    "NEM",
    "FCX",
})
GOLD_DOSSIER_KEYS: frozenset[str] = frozenset({
    "a-share:600547",
    "a-share:601899",
    "hk-stock:02899.HK",
    "hk-stock:06181.HK",
    "hk-stock:01929.HK",
    "us-stock:NEM",
    "us-stock:FCX",
})

GOLD_COMMODITY_IDS: frozenset[str] = frozenset({
    "gold",
    "cmd_XAU",
    "cmd_GC",
    "cmd_AU0",
    "cmd_Au9999",
    "cmd_AuTD",
    "XAU",
    "XAUUSD",
    "GC",
    "AU0",
})

GOLD_ETF_CODES: frozenset[str] = frozenset({
    "518660",
    "518880",
    "518850",
    "159934",
    "159937",
    "518800",
    "517520",
    "159562",
    "02840",
    "02840.HK",
    "03081",
    "03081.HK",
    "GLD",
    "IAU",
    "IAUM",
    "GLDM",
    "IGLN",
    "GDX",
    "GDXJ",
})

GOLD_EXTRA_STOCK_CODES: frozenset[str] = frozenset({
    "600489",
    "600988",
    "000975",
    "01818.HK",
    "01787.HK",
    "02099.HK",
    "B",
    "AEM",
    "WPM",
    "FNV",
})

GOLD_EXTRA_DOSSIER_KEYS: frozenset[str] = frozenset({
    "a-share:600489",
    "a-share:600988",
    "a-share:000975",
    "hk-stock:01818.HK",
    "hk-stock:01787.HK",
    "hk-stock:02099.HK",
    "us-stock:B",
    "us-stock:AEM",
    "us-stock:WPM",
    "us-stock:FNV",
})


def gold_snapshot_time(snapshot: dict, *, edition: str | None, cutoff: str | None) -> datetime | None:
    """Return the known observation time of the requested edition's gold snapshot."""
    if not edition or snapshot.get("edition_id") != edition or not cutoff:
        return None
    try:
        full_time = parse_iso_aware(snapshot["as_of_cst"]) if "as_of_cst" in snapshot else None
        if "as_of_short" in snapshot:
            minute = datetime.strptime(snapshot["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=CST)
            if full_time is not None and full_time.replace(second=0, microsecond=0) != minute:
                return None
            observed_at = full_time or minute
        else:
            observed_at = full_time
        stop = parse_iso_aware(cutoff)
        start, end = edition_window(edition)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if observed_at is not None and start <= observed_at <= stop <= end and stop - observed_at <= timedelta(hours=6):
        return observed_at
    return None


def gold_buy_authorized(snapshot: dict, *, edition: str | None, cutoff: str | None) -> bool:
    if (
        snapshot.get("new_buy_allowed") is not True
        or snapshot.get("tier_code") not in ("Tier 1", "Tier 2", "Tier 3")
        or type(snapshot.get("tier1_passed")) is not int
        or snapshot.get("tier1_passed") != 4
        or type(snapshot.get("tier1_total")) is not int
        or snapshot.get("tier1_total") != 4
    ):
        return False
    gates = snapshot.get("tier1_gates")
    if not isinstance(gates, list) or len(gates) != 4 or any(
        not isinstance(gate, dict) or gate.get("passed") is not True for gate in gates
    ):
        return False
    if tuple(gate.get("id") for gate in gates) != ENTRY_GATE_IDS:
        return False
    return gold_snapshot_time(snapshot, edition=edition, cutoff=cutoff) is not None

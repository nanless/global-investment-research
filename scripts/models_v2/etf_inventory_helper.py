"""Select dated fund inventories and verify a comparable close and fund value."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

if "." in __package__:
    from .. import fund_execution_status, fund_observations as funds, non_equity_funds
    from ..edition_inventory import DIR, read_packet, select_as_of
    from ..gir_core.time_cst import CST, edition_window, parse_edition_id
else:  # Direct replay CLIs import models_v2 from the scripts directory.
    import fund_observations as funds
    import fund_execution_status
    import non_equity_funds
    from edition_inventory import DIR, read_packet, select_as_of
    from gir_core.time_cst import CST, edition_window, parse_edition_id


def latest_fund_close_day(channel: str | None, cutoff: str | datetime | None, calendar_overrides=None):
    """Return the most recent completed session for the actual fund listing."""
    horizon = funds.dated_stamp(cutoff)
    venue = non_equity_funds.VENUES.get(channel)
    if venue and horizon:
        try:
            return non_equity_funds.target(venue[0], horizon, calendar_overrides or [])
        except ValueError:
            return None
    return None


def fund_execution_evidence(root, code, channel, cutoff, *, session_day=None):
    """Keep exchange trading, creation/redemption and retail sales on separate evidence paths."""
    listing = non_equity_funds.VENUES.get(channel)
    exchange = None
    if listing:
        exchange = {"hk-stock": "hkex", "uk-stock": "lse"}.get(listing[0])
        if listing[0] == "a-share" and isinstance(code, str) and len(code) == 6 and code.isdecimal():
            exchange = {"1": "szse", "5": "sse"}.get(code[0])
        if session_day is None and (horizon := funds.dated_stamp(cutoff)):
            session_day = horizon.astimezone(ZoneInfo(listing[2])).date().isoformat()
    states = {"exchange": exchange, "session_date": session_day,
              "status": "not_observed" if exchange == "sse" else "source_not_integrated",
              "secondary_trading": {"status": "unknown", "open_verified": False},
              "primary_creation_redemption": {"status": "unknown"},
              "retail_sales": {"status": "not_verified"}}
    if exchange == "sse" and cutoff and session_day:
        try:
            result = fund_execution_status.resolve(root, code, cutoff, venue=exchange, session_day=session_day)
        except (OSError, KeyError, TypeError, ValueError):
            return {**states, "status": "receipt_unusable"}
        return {**states, **result,
                "status": "receipt_present" if any(item.get("source") for item in result.values()) else states["status"]}
    return states


def validated_premium_observation(
    row: dict[str, Any],
    cutoff: str | datetime | None,
    *,
    require_latest_session: bool = False,
    calendar_overrides: list[dict] | None = None,
) -> dict[str, Any] | None:
    """Recompute a premium from eligible observations, retaining the exact evidence."""
    horizon = funds.dated_stamp(cutoff)
    if horizon is None or not isinstance(row, dict):
        return None
    if row.get("suspended") is True or row.get("tradable") is False:
        return None
    if any(
        str(row.get(field, "")).strip().lower() in {
            "suspended", "halted", "delisted", "closed", "停牌", "暂停交易", "已退市",
        }
        for field in ("premium_status", "trade_status", "status")
    ):
        return None

    day = row.get("day")
    try:
        valuation_day = date.fromisoformat(day)
    except (TypeError, ValueError):
        return None
    if valuation_day > horizon.astimezone(CST).date():
        return None
    if require_latest_session and day != latest_fund_close_day(row.get("channel"), horizon, calendar_overrides):
        return None
    for key in ("quote_received_at", "received_at"):
        if key in row and ((stamp := funds.dated_stamp(row[key])) is None or stamp > horizon):
            return None

    close = row.get("close")
    currency = row.get("currency")
    if not funds.positive(close) or not isinstance(currency, str) or not currency:
        return None
    close_receipts = funds.fund_close_receipts(row, horizon, calendar_overrides=calendar_overrides)
    if not close_receipts:
        return None

    # There is no verified direct IOPV feed in the archive. Catalogue indications
    # remain available in the reader view, while this model path uses official NAVs.
    nav = row.get("nav")
    if row.get("last_nav_date") != day or not funds.positive(nav) or row.get("nav_currency", currency) != currency:
        return None
    nav_receipts = funds.fund_nav_receipts(row, horizon, calendar_overrides=calendar_overrides)
    if not nav_receipts:
        return None
    return {
        "basis": "same_day_nav", "day": day, "observed_at": day,
        "currency": currency, "close": close, "nav": nav, "premium_pct": (close / nav - 1) * 100,
        "evidence": {
            "basis": "same_day_nav", "observation_at": day, "close_value": close,
            "comparison_value": nav, "close_status": "凭证齐",
            "close_receipts": close_receipts, "comparison_receipts": nav_receipts,
        },
    }


def _verified_rows(
    rows: list[dict[str, Any]],
    *,
    cutoff: str | datetime | None = None,
    calendar_overrides: list[dict] | None = None,
) -> dict[str, dict[str, Any]]:
    """Retain original data and expose only independently supported premiums to callers."""
    enriched = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("code"):
            continue
        observation = validated_premium_observation(row, cutoff, calendar_overrides=calendar_overrides)
        enriched[str(row["code"]).strip()] = {
            **row,
            "deviation_pct": observation["premium_pct"] if observation else None,
            "validated_premium": observation,
        }
    return enriched


def load_enriched_etf_inventory(
    repo_root: Path,
    *,
    cutoff: str | datetime | None = None,
    calendar_overrides: list[dict] | None = None,
) -> dict[str, dict[str, Any]]:
    """Select the newest eligible edition packet, including older revisions if needed."""
    inventory_root = repo_root / DIR
    if not inventory_root.is_dir():
        return {}
    horizon = funds.dated_stamp(cutoff)
    if cutoff is not None and horizon is None:
        return {}
    editions = []
    for folder in inventory_root.iterdir():
        if not folder.is_dir():
            continue
        try:
            edition = parse_edition_id(folder.name)
        except ValueError:
            continue
        if horizon is None or edition_window(folder.name)[0] <= horizon:
            editions.append((edition, folder))
    for _, folder in sorted(editions, reverse=True):
        try:
            if horizon is None:
                if not (folder / "latest.json").is_file():
                    continue
                packet = read_packet(folder)
            else:
                selected = select_as_of(folder, horizon)
                if selected is None:
                    continue
                _, packet = selected
        except (OSError, TypeError, ValueError, KeyError):
            return {}
        return _verified_rows(
            packet["rows"], cutoff=horizon or packet["captured_at"],
            calendar_overrides=calendar_overrides,
        )
    return {}

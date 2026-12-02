"""Describe the dated prices in a published K-line snapshot using its own clock."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from . import fetch_kline_data, quote_sessions
else:
    import fetch_kline_data
    import quote_sessions


def bundle(manifest, state_dir: Path, rules, edition_cutoff):
    specs = fetch_kline_data.load_instrument_specs(
        "all", state_dir / "etf_universe.json", state_dir / "deep_dossiers.json"
    )
    return describe(manifest, specs, rules, edition_cutoff)


def describe(manifest, specs, rules, edition_cutoff):
    markets = {
        spec.id: quote_sessions.INDEX_QUOTE_MARKETS.get(spec.id)
        or fetch_kline_data.cash_kline_market(spec)
        or {"a_index": "a-share", "hk_index": "hk-stock", "us_index": "us-stock"}.get(spec.group)
        for spec in specs
    }
    generated = manifest["generated_at_cst"]
    stamp = datetime.fromisoformat(generated)
    if stamp.tzinfo is None:
        raise ValueError("K线快照须记录带时区的生成时间")
    rows = {}
    for item in manifest["catalog"]:
        key = item["id"]
        day = quote_sessions.valid_iso_date(item.get("latest_date"))
        market = markets.get(key)
        note = {"day": day, "status": "source"}
        rows[key] = note
        if market:
            note["market"] = market
        if item.get("stale"):
            # This manifest copied an existing bar. Its generation time is not the original receipt.
            note["status"] = "cached"
        elif not day or not market:
            continue
        elif not quote_sessions.closing_quote_available(day, market, day, rules):
            note["status"] = "unconfirmed"
        elif quote_sessions.closing_quote_available(
            day, market, generated, rules, close_delay_minutes=15 if key == "idx_VIX" else 0
        ):
            # The source records no receipt time per quote. If the batch could span
            # the close, the file completion time alone cannot certify its last bar.
            available_before_fetch = quote_sessions.closing_quote_available(
                day, market, edition_cutoff, rules, close_delay_minutes=15 if key == "idx_VIX" else 0
            )
            note["status"] = "closed" if available_before_fetch else "unconfirmed"
        else:
            local = stamp.astimezone(ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0]))
            if local.date().isoformat() == day and local.time() >= quote_sessions.CASH_REGULAR_OPENS[market]:
                ltime = local.strftime("%H:%M")
                if market == "a-share" and "11:30" <= ltime < "13:00":
                    ltime = "11:30"
                note.update(status="provisional", local_time=ltime)
            else:
                note["status"] = "unconfirmed"
    return {"edition_id": manifest["edition_id"], "generated_at_cst": generated, "rows": rows}

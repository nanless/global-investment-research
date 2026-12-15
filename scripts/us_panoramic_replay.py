"""Capture or replay all local inputs of the U.S. equity panoramic model."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

if __package__:
    from . import edition_inventory, equity_annual_evidence, equity_market_challenger
    from . import freeze_research_inputs as freeze, panoramic_archive as archive
    from .gir_core.calendars import MAINLAND_CLOSURES_2026
    from .gir_core.news_materials import event_material_paths
    from .gir_core.observations import filter_shard_document_at_cutoff
    from .models_v2.news_liquidity_engine import capture_equity_shard_dependencies
    from .models_v2.us_news_liquidity_engine import BEA_EVIDENCE_PATH, us_etf_in_scope
    from .models_v2.us_valuation import STITCHED_HISTORY_YEARS, STITCHED_INDEX_IDS, evaluate_us_panoramic
    from .providers import hk_cash_calendar, us_cash_calendar
    from .us_factor_replay import block_network, source_coverage
else:
    import edition_inventory
    import equity_annual_evidence
    import equity_market_challenger
    import freeze_research_inputs as freeze
    import panoramic_archive as archive
    from gir_core.calendars import MAINLAND_CLOSURES_2026
    from gir_core.news_materials import event_material_paths
    from gir_core.observations import filter_shard_document_at_cutoff
    from models_v2.news_liquidity_engine import capture_equity_shard_dependencies
    from models_v2.us_news_liquidity_engine import BEA_EVIDENCE_PATH, us_etf_in_scope
    from models_v2.us_valuation import STITCHED_HISTORY_YEARS, STITCHED_INDEX_IDS, evaluate_us_panoramic
    from providers import hk_cash_calendar, us_cash_calendar
    from us_factor_replay import block_network, source_coverage


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = freeze.FOLDER / "us_model_versions"
CORE_INPUTS = {
    key: freeze.MODEL_FILES[key] for key in (
        "market_state", "gold_snapshot", "policy_calendar", "etf_universe", "core_klines",
        "stock_challenger", "deep_dossiers", "etf_crossborder_klines",
    )
} | {
    "us_stock_klines": freeze.STATE / "klines/stocks_us.json",
    "etf_offshore_klines": freeze.STATE / "klines/etfs_offshore.json",
}
EDITION_DISCLOSURES = freeze.STATE / "edition_disclosures"
ETF_MARKETS = {"离岸美股": "us-stock", "爱尔兰UCITS": "uk-stock", "离岸港交所": "hk-stock", "境内QDII": "a-share"}
INDEX_MARKETS = {"idx_TWII": "tw-stock", "idx_N225": "jp-stock"}
NEW_YORK = ZoneInfo("America/New_York")

def _check_bar_cutoff(symbol, rows, at, market="us-stock", calendar_overrides=None):
    if not rows:
        return
    last_date = max(date.fromisoformat(row[0][:10]) for row in rows)
    last = last_date.isoformat()
    stamp = at.isoformat()
    if market == "us-stock":
        is_vix = symbol == "idx_VIX"
        # The archived Cboe daily file can include a full previous day's global session
        # on a cash-equity holiday. Today's date-only quote waits for the usual last window.
        prior_vix = is_vix and last_date < at.astimezone(NEW_YORK).date() and last_date.weekday() < 5
        delay = 15 if is_vix else 0
        closed = prior_vix or bool(us_cash_calendar.completed_sessions(last, last, stamp, close_delay_minutes=delay)[0])
    elif market == "hk-stock":
        closed = bool(hk_cash_calendar.completed_sessions(last, last, stamp)[0])
    else:
        # Wait for possible closing-auction extensions on a date-only bar.
        delay = {"tw-stock": 3, "uk-stock": 14}.get(market, 0)
        mainland_holiday = market == "a-share" and last in MAINLAND_CLOSURES_2026
        closed = not mainland_holiday and freeze.quote_sessions.closing_quote_available(
            last, market, stamp, calendar_overrides, close_delay_minutes=delay,
        )
    if not closed:
        raise ValueError(f"模型行情尚未达到当地收盘或遇休市 {symbol}")


def _is_open_intraday_session(last_day, at, market, calendar_overrides=None):
    if market not in freeze.quote_sessions.CASH_QUOTE_SESSIONS or market not in freeze.quote_sessions.CASH_REGULAR_OPENS:
        return False
    tz = ZoneInfo(freeze.quote_sessions.CASH_QUOTE_SESSIONS[market][0])
    local_at = at.astimezone(tz)
    if last_day != local_at.date().isoformat() or local_at.time() < freeze.quote_sessions.CASH_REGULAR_OPENS[market]:
        return False
    end_of_day = datetime.combine(local_at.date(), time(23, 59), tzinfo=tz).isoformat()
    if market == "us-stock":
        return bool(us_cash_calendar.completed_sessions(last_day, last_day, end_of_day)[0])
    if market == "hk-stock":
        return bool(hk_cash_calendar.completed_sessions(last_day, last_day, end_of_day)[0])
    if market == "a-share" and last_day in MAINLAND_CLOSURES_2026:
        return False
    return freeze.quote_sessions.closing_quote_available(last_day, market, end_of_day, calendar_overrides)


def _check_shard_bar_cutoff(symbol, raw_rows, bounded_rows, at, market="us-stock", calendar_overrides=None):
    if raw_rows:
        last_day = max(date.fromisoformat(row[0][:10]) for row in raw_rows).isoformat()
        if not _is_open_intraday_session(last_day, at, market, calendar_overrides):
            _check_bar_cutoff(symbol, raw_rows, at, market, calendar_overrides)
    _check_bar_cutoff(symbol, bounded_rows, at, market, calendar_overrides)


def _check_etfs(core, inventory, at, calendar_overrides):
    funds = core["etf_universe"]["etfs"]
    markets = {}
    for row in funds:
        code = row.get("code") or row.get("ticker")
        channel = row.get("channel")
        if code and us_etf_in_scope(code, channel, row.get("region")):
            if channel not in ETF_MARKETS:
                raise ValueError(f"美股模型基金缺少挂牌市场 {code}")
            markets[str(code)] = ETF_MARKETS[channel]
    for key in ("etf_crossborder_klines", "etf_offshore_klines"):
        bounded_series = filter_shard_document_at_cutoff(core[key], at).get("series", {})
        for symbol, series in core[key]["series"].items():
            venue = markets.get(symbol.removeprefix("etf_"))
            if venue:
                _check_shard_bar_cutoff(
                    symbol, series.get("bars") or [],
                    (bounded_series.get(symbol) or {}).get("bars") or [],
                    at, venue, calendar_overrides,
                )
    for row in inventory.get("rows", ()):
        venue = markets.get(str(row.get("code")))
        if venue and row.get("close") is not None:
            received = freeze.instant(row["quote_received_at"])
            if received > at:
                raise ValueError(f"基金报价收件晚于封存时刻 {row['code']}")
            _check_bar_cutoff(row["code"], [[row["day"]]], received, venue, calendar_overrides)


def _objects(root, at, *, legacy_history=False):
    snapshot = archive.Closure(root, at, "美股")
    core = {key: snapshot.read(root / relative) for key, relative in CORE_INPUTS.items()}
    for relative in (freeze.FINANCIAL_RELEASES, freeze.MODEL_FILES["equity_valuation_method"],
                     BEA_EVIDENCE_PATH,
                     *event_material_paths(core["policy_calendar"])):
        if (root / relative).is_file():
            snapshot.read(root / relative)
    market = core["market_state"]
    capture_equity_shard_dependencies(snapshot, CORE_INPUTS.values(), market["as_of_cst"])
    edition = market["edition_id"]
    freeze.manifest_path(edition)
    for key, data in core.items():
        if data.get("edition_id") not in (None, edition) or not freeze._model_input_visible(key, data, at):
            raise ValueError(f"美股模型输入期号不符或超出封存时刻 {key}")
    gold_at = datetime.strptime(core["gold_snapshot"]["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_at > at:
        raise ValueError("黄金输入超出美股模型封存时刻")
    snapshot.capture_right_receipts(core["gold_snapshot"], market)
    for key in ("core_klines", "us_stock_klines"):
        bounded_series = filter_shard_document_at_cutoff(core[key], at).get("series", {})
        for symbol, series in core[key]["series"].items():
            if key == "us_stock_klines" or symbol in STITCHED_INDEX_IDS:
                _check_shard_bar_cutoff(
                    symbol, series.get("bars") or [],
                    (bounded_series.get(symbol) or {}).get("bars") or [],
                    at, INDEX_MARKETS.get(symbol, "us-stock"), market.get("calendar_overrides"),
                )

    state = root / freeze.STATE
    for folder in (state / "annual_valuation_evidence", root / EDITION_DISCLOSURES / edition):
        receipt = snapshot.source(folder, snapshot.read(folder / "latest.json")["sha256"])
        if receipt.get("edition") not in (None, edition):
            raise ValueError(f"美股模型引用资料期号不符 {folder.relative_to(root)}")
        if folder.name == "annual_valuation_evidence":
            _, selected = equity_annual_evidence.snapshot_with_digest(root, market["as_of_cst"])
            if selected:
                snapshot.source(folder, selected, allow_gzip=False)
    inventory_cutoff = freeze.instant(market["as_of_cst"])
    inventory = (
        edition_inventory.resolve_folder_as_of(root, inventory_cutoff, preferred_edition=edition)
        or (root / edition_inventory.DIR / edition)
    )
    selected_inventory = edition_inventory.capture_selection(snapshot, inventory, inventory_cutoff)
    _check_etfs(core, selected_inventory[1] if selected_inventory else {}, at, market.get("calendar_overrides"))
    history_cutoff = None if legacy_history else market["as_of_cst"]
    if history := equity_market_challenger.capture_current_report_candidate(snapshot, history_cutoff):
        for year in STITCHED_HISTORY_YEARS:
            part = snapshot.source(state / "market_challenger_inputs", history["input_parts"][year], allow_gzip=False)
            for symbol in STITCHED_INDEX_IDS:
                _check_bar_cutoff(symbol, part["targets"].get(symbol, []), at, INDEX_MARKETS.get(symbol, "us-stock"))
    equity_market_challenger.capture_selected_report(
        snapshot, market["as_of_cst"], min_year=int(min(STITCHED_HISTORY_YEARS)),
    )
    return edition, market["as_of_cst"], snapshot.files


def capture(root, archive_root):
    return archive.private_capture(root, archive_root, VERSIONS, "美股", _objects, model_clock="edition_cutoff")

def replay(archive_root, known_at):
    with archive.frozen_view(
        archive_root, known_at, VERSIONS, "美股", _objects,
        legacy_gather=lambda view, at: _objects(view, at, legacy_history=True),
    ) as (view, evidence):
        result = evaluate_us_panoramic(
            view, include_backtest=True, include_live_fetch=False, _legacy_direction_replay=True,
            _legacy_valuation_inputs=(
                freeze.MODEL_FILES["equity_valuation_method"].as_posix() not in evidence["source_sha256"]
            ),
        )
        # Repeat the calculation at its original economic cutoff, after the entire version is available.
        evidence["model_cutoff_cst"] = result["as_of_cst"]
        folder = view / EDITION_DISCLOSURES / result["edition_id"]
        snapshot = archive.Closure(view, freeze.instant(evidence["captured_at"]), "美股")
        disclosures = snapshot.source(folder, snapshot.read(folder / "latest.json")["sha256"])
        replay_cutoff = freeze.instant(result["as_of_cst"])
        folder = (
            edition_inventory.resolve_folder_as_of(view, replay_cutoff, preferred_edition=result["edition_id"])
            or (view / edition_inventory.DIR / result["edition_id"])
        )
        selection = edition_inventory.select_as_of(folder, replay_cutoff)
        inventory = selection[1] if selection else {"rows": []}
        catalogue = snapshot.read(view / CORE_INPUTS["etf_universe"])
        return {**result, "replay_evidence": evidence,
                **source_coverage(disclosures, result["etfs"], catalogue, inventory, result["as_of_cst"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "replay"))
    parser.add_argument("--root", type=Path, help="Capture source repository; defaults to this checkout.")
    parser.add_argument("--archive", type=Path, required=True, help="Private local archive directory.")
    parser.add_argument("--known-at", help="Timezone-qualified replay availability cutoff.")
    args = parser.parse_args(argv)
    sys.addaudithook(block_network)
    if args.mode == "capture":
        if args.known_at is not None:
            parser.error("capture uses the actual acquisition clock")
        print(capture(args.root or ROOT, args.archive))
        return
    if not args.known_at or args.root is not None:
        parser.error("replay requires --known-at and uses only --archive")
    print(freeze.encoded(replay(args.archive, args.known_at)).decode(), end="")


if __name__ == "__main__":
    main()

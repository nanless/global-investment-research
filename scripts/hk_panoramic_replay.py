"""Freeze the offline Hong Kong panoramic model's file closure for point-in-time replay."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from . import edition_inventory, equity_market_challenger, freeze_research_inputs as freeze, market_observations
    from . import panoramic_archive as archive
    from .gir_core.cas import validate_sha256
    from .gir_core.news_materials import event_material_paths
    from .gir_core.observations import filter_shard_document_at_cutoff
    from .models_v2.news_liquidity_engine import capture_equity_shard_dependencies
    from .providers.hk_fundamentals import hk_model_source_packets
else:
    import edition_inventory
    import equity_market_challenger
    import freeze_research_inputs as freeze
    import market_observations
    import panoramic_archive as archive
    from gir_core.cas import validate_sha256
    from gir_core.news_materials import event_material_paths
    from gir_core.observations import filter_shard_document_at_cutoff
    from models_v2.news_liquidity_engine import capture_equity_shard_dependencies
    from providers.hk_fundamentals import hk_model_source_packets

ROOT = Path(__file__).resolve().parents[1]
GOLD = archive.GOLD
STATE = freeze.STATE
LEGACY_VERSIONS = freeze.FOLDER / "hk_model_versions"
VERSIONS = freeze.FOLDER / "hk_model_versions_v2"
CORE_INPUTS = {
    "market_state": STATE / "market_state.json", "gold_snapshot": GOLD,
    "policy_calendar": STATE / "policy_calendar.json", "etf_universe": STATE / "etf_universe.json",
    "core_klines": STATE / "klines/core.json", "hk_stock_klines": STATE / "klines/stocks_hk.json",
    "etf_offshore_klines": STATE / "klines/etfs_offshore.json",
    "etf_crossborder_klines": STATE / "klines/etfs_crossborder.json",
    "stock_challenger": STATE / "stock_challenger.json", "deep_dossiers": STATE / "deep_dossiers.json",
    "market_observations": STATE / "market_observations.json",
}
_name = archive.receipt_name


def _receipt(path):
    return archive.read_receipt(path, "港股")


def _objects(root, at, *, legacy_history=False, legacy_fundamentals=False):
    snapshot = archive.Closure(root, at, "港股")
    read, source = snapshot.read, snapshot.source
    core = {key: read(root / relative) for key, relative in CORE_INPUTS.items()
            if legacy_fundamentals or key != "market_observations"}
    for relative in (freeze.FINANCIAL_RELEASES, STATE / "hstech_weights.json", *event_material_paths(core["policy_calendar"])):
        if (root / relative).is_file():
            read(root / relative)
    market = core["market_state"]
    capture_equity_shard_dependencies(snapshot, CORE_INPUTS.values(), market["as_of_cst"])
    edition = market["edition_id"]
    freeze.manifest_path(edition)
    for key, data in core.items():
        if data.get("edition_id") not in (None, edition) or not freeze._model_input_visible(key, data, at):
            raise ValueError(f"港股模型输入期号不符或超出封存时刻 {key}")
    gold_at = datetime.strptime(core["gold_snapshot"]["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_at > at:
        raise ValueError("黄金输入超出港股模型封存时刻")
    snapshot.capture_right_receipts(core["gold_snapshot"], market)
    if legacy_fundamentals:
        market_observations.verify_snapshot(core["market_observations"])
    hk_tz = ZoneInfo("Asia/Hong_Kong")
    local_hk = at.astimezone(hk_tz)
    local_day = local_hk.date().isoformat()
    hk_open_intraday = (
        local_hk.time() >= freeze.quote_sessions.CASH_REGULAR_OPENS["hk-stock"]
        and freeze.quote_sessions.closing_quote_available(
            local_day, "hk-stock",
            datetime.combine(local_hk.date(), time(23, 59), tzinfo=hk_tz).isoformat(),
            market.get("calendar_overrides"),
        )
    )
    for key in ("hk_stock_klines", "core_klines", "etf_offshore_klines"):
        bounded_series = filter_shard_document_at_cutoff(core[key], at).get("series", {})
        for symbol, series in core[key].get("series", {}).items():
            if key != "hk_stock_klines" and series.get("group") not in {"hk_index", "hk_etf"}:
                continue
            raw_bars = series.get("bars") or []
            if raw_bars and raw_bars[-1][0] >= local_day and not (hk_open_intraday and raw_bars[-1][0] == local_day):
                if not freeze.quote_sessions.closing_quote_available(
                    raw_bars[-1][0], "hk-stock", at.isoformat(), market.get("calendar_overrides"),
                ):
                    raise ValueError(f"港股行情尚未达到当日收市时刻 {symbol}")
            bars = (bounded_series.get(symbol) or {}).get("bars") or []
            if bars and bars[-1][0] >= local_day and not freeze.quote_sessions.closing_quote_available(
                bars[-1][0], "hk-stock", at.isoformat(), market.get("calendar_overrides"),
            ):
                raise ValueError(f"港股行情尚未达到当日收市时刻 {symbol}")
    state_dir = root / STATE

    folders = [state_dir / "edition_disclosures" / edition]
    if legacy_fundamentals:
        folders.insert(0, state_dir / "hk_annual_evidence")
    else:
        for path in hk_model_source_packets(root, market)[-1]:
            if path.relative_to(root).as_posix() not in snapshot.files:
                read(path)
    for folder in folders:
        pointer = folder / "latest.json"
        if pointer.is_file():
            data = source(folder, read(pointer)["sha256"])
            if data.get("edition") not in (None, edition):
                raise ValueError(f"港股模型引用资料期号不符 {folder.relative_to(root)}")
    inventory_cutoff = freeze.instant(market["as_of_cst"])
    inventory = (
        edition_inventory.resolve_folder_as_of(root, inventory_cutoff, preferred_edition=edition)
        or (root / edition_inventory.DIR / edition)
    )
    edition_inventory.capture_selection(snapshot, inventory, inventory_cutoff)
    for parent, child, keys in (
        ("sector_challenger.json", "sector_challenger_inputs", ("supplement_sha256", "input_sha256")),
        ("equity_funding_study.json", "equity_funding_inputs", ("input_sha256",)),
    ):
        pointer = state_dir / parent
        folder = state_dir / child
        if pointer.is_file():
            meta = read(pointer)
            if meta.get("edition_id") not in (None, edition) or not freeze._model_input_visible(parent, meta, at):
                raise ValueError(f"港股模型汇总期号或收件时刻不符 {parent}")
            sha = next((meta.get(key) for key in keys if meta.get(key)), None)
            if sha is not None:
                source(folder, sha)
            elif folder.exists():
                raise ValueError(f"港股模型缺少可核资料指针 {parent}")
        elif folder.exists():
            raise ValueError(f"港股模型缺少资料清单 {parent}")
    history_cutoff = None if legacy_history else market["as_of_cst"]
    if meta := equity_market_challenger.capture_current_report_candidate(snapshot, history_cutoff):
        folder = state_dir / "market_challenger_inputs"
        for year, sha in meta["input_parts"].items():
            if year != "meta":
                source(folder, sha, allow_gzip=False)
    equity_market_challenger.capture_selected_report(snapshot, market["as_of_cst"])
    nav_dir = state_dir / "non_equity_hk_nav"
    for path in sorted(nav_dir.glob("*.json")):
        nav = read(path)
        freeze.instant(nav["received_at"])
        if nav.get("series") or not nav.get("error"):
            validate_sha256(nav["response_sha256"])
    return edition, market["as_of_cst"], snapshot.files


def capture(root, *, archive_root=None):
    if archive_root is not None:
        return archive.private_capture(root, archive_root, VERSIONS, "港股", _objects, model_clock="edition_cutoff")
    return archive.capture(root, VERSIONS, "港股", _objects, model_clock="edition_cutoff")


@contextmanager
def frozen_view(root, known_at):
    end = freeze.instant(known_at).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    _, versions = max(((path.name, versions) for versions in (VERSIONS, LEGACY_VERSIONS)
                       for path in (root / versions).glob("*.json") if path.name.split("-", 1)[0] <= end),
                      default=("", VERSIONS))
    older = versions == LEGACY_VERSIONS
    with archive.frozen_view(
        root, known_at, versions, "港股",
        lambda view, at: _objects(view, at, legacy_fundamentals=older),
        legacy_gather=lambda view, at: _objects(view, at, legacy_history=True, legacy_fundamentals=older),
    ) as (view, receipt):
        yield view, {**receipt, "legacy_fundamentals": older}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "replay"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--known-at", help="Timezone-qualified cutoff for replay.")
    args = parser.parse_args(argv)
    if args.mode == "capture":
        if args.known_at is not None:
            parser.error("capture uses the actual acquisition clock")
        print(capture(args.root))
        return
    if not args.known_at:
        parser.error("replay requires --known-at")
    if __package__:
        from .models_v2.hk_valuation import evaluate_hk_panoramic
    else:
        from models_v2.hk_valuation import evaluate_hk_panoramic
    result = evaluate_hk_panoramic(args.root, as_of_override=args.known_at, include_backtest=False)
    print(freeze.encoded(result).decode(), end="")


if __name__ == "__main__":
    main()

"""Capture and replay the local inputs of the non-U.S. satellite model."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from . import edition_inventory, equity_market_challenger
    from . import freeze_research_inputs as freeze, panoramic_archive as archive
    from .gir_core.events import policy_news
    from .gir_core.gold_authorization import gold_snapshot_time
    from .gir_core.news_materials import event_material_paths, read_material
    from .gir_core.observations import _timestamp
    from .models_v2.global_satellite_valuation import evaluate_global_satellites_panoramic
    from .models_v2.news_liquidity_engine import capture_equity_shard_dependencies
    from .models_v2.non_equity_calendar import upcoming_events
    from .us_factor_replay import block_network
else:
    import edition_inventory
    import equity_market_challenger
    import freeze_research_inputs as freeze
    import panoramic_archive as archive
    from gir_core.events import policy_news
    from gir_core.gold_authorization import gold_snapshot_time
    from gir_core.news_materials import event_material_paths, read_material
    from gir_core.observations import _timestamp
    from models_v2.global_satellite_valuation import evaluate_global_satellites_panoramic
    from models_v2.news_liquidity_engine import capture_equity_shard_dependencies
    from models_v2.non_equity_calendar import upcoming_events
    from us_factor_replay import block_network


ROOT = Path(__file__).resolve().parents[1]
STATE = freeze.STATE
LEGACY_VERSIONS = freeze.FOLDER / "satellite_model_versions"
VERSIONS = freeze.FOLDER / "satellite_model_versions_v2"
CORE_INPUTS = {
    key: freeze.MODEL_FILES[key] for key in (
        "market_state", "gold_snapshot", "policy_calendar", "etf_universe",
        "core_klines", "deep_dossiers", "etf_crossborder_klines",
    )
} | {"etf_offshore_klines": STATE / "klines/etfs_offshore.json"}


def _objects(root, at, *, legacy_history=False, legacy_materials=False):
    snapshot = archive.Closure(root, at, "非美卫星")
    core = {key: snapshot.read(root / relative) for key, relative in CORE_INPUTS.items()}
    market = core["market_state"]
    calendar, cutoff = core["policy_calendar"], market["as_of_cst"]
    if legacy_materials:
        for relative in event_material_paths(calendar):
            if (root / relative).is_file():
                snapshot.read(root / relative)
    else:
        def capture_news(relative):
            raw = read_material(root, relative)
            if sha256(raw).hexdigest() != relative.stem:
                raise ValueError("新闻原件档案摘要不符")
            receipt = json.loads(raw)["receipt"]
            if freeze.instant(receipt["received_at"]) > freeze.instant(cutoff):
                raise ValueError("当班截点尚无原件")
            snapshot.files[relative.as_posix()] = raw
            return raw

        policy_news(calendar, cutoff, purpose="direction", material_reader=capture_news)
        policy_news(calendar, cutoff, material_reader=capture_news)
        upcoming_events(calendar, cutoff, horizon_days=21, material_reader=capture_news)
    capture_equity_shard_dependencies(snapshot, CORE_INPUTS.values(), market["as_of_cst"])
    edition = market["edition_id"]
    freeze.manifest_path(edition)
    for key, data in core.items():
        if key == "gold_snapshot" and not legacy_materials:
            continue  # Retain the received bytes even if the model rejects this edition or observation clock.
        if data.get("edition_id") not in (None, edition) or not freeze._model_input_visible(key, data, at):
            raise ValueError(f"非美卫星模型输入期号不符或超出封存时刻 {key}")
    gold = core["gold_snapshot"]
    try:
        gold_at = datetime.strptime(gold["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    except (KeyError, TypeError, ValueError):
        if legacy_materials:
            raise
        gold_at = None
    if any(stamp is not None and stamp > at for stamp in (gold_at, _timestamp(gold.get("as_of_cst")))):
        raise ValueError("黄金输入超出非美卫星模型封存时刻")
    snapshot.capture_right_receipts(core["gold_snapshot"], market)

    state = root / STATE
    inventory_cutoff = freeze.instant(market["as_of_cst"])
    inventory = (
        edition_inventory.resolve_folder_as_of(root, inventory_cutoff, preferred_edition=edition)
        or (state / "edition_inventory" / edition)
    )
    edition_inventory.capture_selection(snapshot, inventory, inventory_cutoff)

    history_cutoff = None if legacy_history else market["as_of_cst"]
    if history := equity_market_challenger.capture_current_report_candidate(snapshot, history_cutoff):
        for year, sha in history["input_parts"].items():
            if year.isdigit() and int(year) >= 2024:
                snapshot.source(state / "market_challenger_inputs", sha, allow_gzip=False)
    equity_market_challenger.capture_selected_report(snapshot, market["as_of_cst"], min_year=2024)
    cache = state / "non_us_fundamentals_cache.json"
    if cache.is_file():
        snapshot.read(cache)
    return edition, market["as_of_cst"], snapshot.files


def capture(root, archive_root):
    return archive.private_capture(root, archive_root, VERSIONS, "非美卫星", _objects, model_clock="edition_cutoff")


def replay(archive_root, known_at):
    end = freeze.instant(known_at).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    latest = max(((path.name, versions) for versions in (VERSIONS, LEGACY_VERSIONS)
                  for path in (archive_root / versions).glob("*.json") if path.name.split("-", 1)[0] <= end),
                 default=("", VERSIONS))
    versions = latest[1]
    older = versions == LEGACY_VERSIONS
    with archive.frozen_view(
        archive_root, known_at, versions, "非美卫星",
        lambda view, at: _objects(view, at, legacy_materials=older),
        legacy_gather=lambda view, at: _objects(view, at, legacy_history=True, legacy_materials=older),
    ) as (view, evidence):
        result = evaluate_global_satellites_panoramic(view, include_backtest=True, include_live_fetch=False)
        evidence["model_cutoff_cst"] = result["as_of_cst"]
        if not older:
            gold = json.loads((view / archive.GOLD).read_bytes())
            evidence["gold_snapshot_status"] = (
                "compatible_with_cutoff" if gold_snapshot_time(gold, edition=result["edition_id"], cutoff=result["as_of_cst"])
                else "rejected_at_model_cutoff"
            )
        return {**result, "replay_evidence": evidence}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "replay"))
    parser.add_argument("--root", type=Path, help="Capture source checkout, defaults to the executing checkout.")
    parser.add_argument("--archive", type=Path, required=True, help="Private local archive outside Git.")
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

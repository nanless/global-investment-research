"""Capture and replay the local inputs of the non-U.S. satellite model."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sys

if __package__:
    from . import edition_inventory
    from . import freeze_research_inputs as freeze, panoramic_archive as archive
    from .models_v2.global_satellite_valuation import evaluate_global_satellites_panoramic
    from .us_factor_replay import block_network
else:
    import edition_inventory
    import freeze_research_inputs as freeze
    import panoramic_archive as archive
    from models_v2.global_satellite_valuation import evaluate_global_satellites_panoramic
    from us_factor_replay import block_network


ROOT = Path(__file__).resolve().parents[1]
STATE = freeze.STATE
VERSIONS = freeze.FOLDER / "satellite_model_versions"
CORE_INPUTS = {
    key: freeze.MODEL_FILES[key] for key in (
        "market_state", "gold_snapshot", "policy_calendar", "etf_universe",
        "core_klines", "deep_dossiers", "etf_crossborder_klines",
    )
} | {"etf_offshore_klines": STATE / "klines/etfs_offshore.json"}


def _objects(root, at):
    snapshot = archive.Closure(root, at, "非美卫星")
    core = {key: snapshot.read(root / relative) for key, relative in CORE_INPUTS.items()}
    market = core["market_state"]
    edition = market["edition_id"]
    freeze.manifest_path(edition)
    for key, data in core.items():
        if data.get("edition_id") not in (None, edition) or not freeze._model_input_visible(key, data, at):
            raise ValueError(f"非美卫星模型输入期号不符或超出封存时刻 {key}")
    gold_at = datetime.strptime(core["gold_snapshot"]["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_at > at:
        raise ValueError("黄金输入超出非美卫星模型封存时刻")

    state = root / STATE
    inventory = state / "edition_inventory" / edition
    pointer = inventory / "latest.json"
    if pointer.is_file():
        latest = snapshot.read(pointer)["sha256"]
        selected = edition_inventory.select_as_of(inventory, freeze.instant(market["as_of_cst"]))
        snapshot.source(inventory, latest, allow_gzip=False)
        if selected and selected[0] != latest:
            snapshot.source(inventory, selected[0], allow_gzip=False)

    challenger = state / "market_challenger.json"
    if challenger.is_file():
        history = snapshot.read(challenger)
        if not freeze._model_input_visible("market_challenger", history, at):
            raise ValueError("非美卫星长期行情收件晚于封存时刻")
        for year, sha in history["input_parts"].items():
            if year.isdigit() and int(year) >= 2024:
                snapshot.source(state / "market_challenger_inputs", sha, allow_gzip=False)
    cache = state / "non_us_fundamentals_cache.json"
    if cache.is_file():
        snapshot.read(cache)
    return edition, market["as_of_cst"], snapshot.files


def capture(root, archive_root):
    return archive.private_capture(root, archive_root, VERSIONS, "非美卫星", _objects)


def replay(archive_root, known_at):
    with archive.frozen_view(archive_root, known_at, VERSIONS, "非美卫星", _objects) as (view, evidence):
        result = evaluate_global_satellites_panoramic(view, include_backtest=True, include_live_fetch=False)
        evidence["model_cutoff_cst"] = result["as_of_cst"]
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

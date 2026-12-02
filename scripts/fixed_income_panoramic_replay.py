"""Privately capture and replay the actual inputs of the five-layer fixed-income model."""

from __future__ import annotations

import argparse
from datetime import datetime
import gzip
import os
from pathlib import Path
import re
import sys

if __package__:
    from . import freeze_research_inputs as freeze, panoramic_archive as archive
    from . import non_equity_credit as credit, non_equity_rates as rates
    from .models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic
    from .us_factor_replay import block_network
else:
    import freeze_research_inputs as freeze
    import panoramic_archive as archive
    import non_equity_credit as credit
    import non_equity_rates as rates
    from models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic
    from us_factor_replay import block_network


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = freeze.FOLDER / "fixed_income_model_versions"
MARKET = "固收与现金"
GOLD_CALENDAR = Path("gold/market_calendar.json")
ALLOWED_GOLD = {archive.GOLD, GOLD_CALENDAR}
DATA_FOLDERS = {"equity", "gold", "research"}
REQUIRED = ALLOWED_GOLD | {
    freeze.STATE / name for name in (
        "market_state.json", "multi_asset_channels.json", "policy_calendar.json",
        "klines/core.json", "klines/etfs_onshore.json", "klines/etfs_offshore.json",
        "klines/etfs_crossborder.json", "non_equity_rates/latest.json",
        "non_equity_credit/latest.json", "non_equity_products/latest.json",
    )
}


def _audited_model(root):
    """Use the normal model and track actual data opens, including swallowed failures."""
    root = root.resolve()
    live = ROOT.resolve()
    paths, forbidden = set(), set()
    active = True

    def audit(event, args):
        if not active:
            return
        try:
            block_network(event, args)
        except RuntimeError:
            forbidden.add(event)
            raise
        if event != "open" or not isinstance(args[0], (str, bytes, os.PathLike)):
            return
        path = Path(os.path.abspath(os.fsdecode(args[0])))
        if path.is_relative_to(root):
            relative = path.relative_to(root)
            if relative in ALLOWED_GOLD or relative.is_relative_to(freeze.STATE):
                if (args[2] & os.O_ACCMODE) == os.O_RDONLY:
                    paths.add(relative)
                    return
            elif not relative.parts or relative.parts[0] not in DATA_FOLDERS:
                return
        else:
            live_parts = path.relative_to(live).parts if path.is_relative_to(live) else ()
            if not any(part in DATA_FOLDERS for part in live_parts[:1]) and path.suffix not in {".json", ".gz"}:
                return
        forbidden.add(str(path))
        raise RuntimeError(f"固收离线回放遇到范围外或可写的资料 {path}")

    sys.addaudithook(audit)
    try:
        result = evaluate_fixed_income_panoramic(root, include_backtest=True, include_live_fetch=False)
    finally:
        active = False
    if forbidden:
        raise ValueError("固收模型尝试使用离线档案以外的资料：" + ", ".join(sorted(forbidden)))
    return result, paths


def _read_audited_file(closure, relative):
    path = closure.root / relative
    if path.suffix == ".gz" and relative.parent == rates.DIR / "raw":
        if freeze.digest(gzip.decompress(closure.bytes(path))) != path.stem:
            raise ValueError(f"固收模型压缩原件摘要不符 {relative}")
        return None
    if re.fullmatch(r"[0-9a-f]{64}\.json(?:\.gz)?", path.name):
        return closure.source_file(path)
    return closure.read(path)


def _objects(root, at):
    result, paths = _audited_model(root)
    edition = result["edition_id"]
    freeze.manifest_path(edition)
    required = REQUIRED | {freeze.STATE / "edition_inventory" / edition / "latest.json"}
    if missing := required - paths:
        raise ValueError("固收模型缺少实际读取的输入：" + ", ".join(map(str, sorted(missing))))
    closure = archive.Closure(root, at, MARKET)
    docs = {path: _read_audited_file(closure, path) for path in sorted(paths)}
    market = docs[freeze.STATE / "market_state.json"]
    cutoff = market["as_of_cst"]
    if market["edition_id"] != edition or freeze.instant(cutoff) > at:
        raise ValueError("固收模型期号或经济截点无效")
    gold_time = datetime.strptime(docs[archive.GOLD]["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_time > at:
        raise ValueError("固收模型黄金共享锚超出封存时刻")
    # The valuation can gracefully use assumptions. Capturing an incomplete or corrupt packet must still fail.
    rates.settlement_observations(root, include_curve_receipts=True)
    credit.curve_bundle(credit.read_packet(root / credit.DIR)["sources"])
    return edition, cutoff, closure.files


def capture(root, archive_root):
    return archive.private_capture(root, archive_root, VERSIONS, MARKET, _objects)


def replay(archive_root, known_at):
    with archive.frozen_view(archive_root, known_at, VERSIONS, MARKET, _objects) as (view, evidence):
        result, paths = _audited_model(view)
        if {path.as_posix() for path in paths} != set(evidence["source_sha256"]):
            raise ValueError("固收模型实际复算读集与封存不符")
        evidence["model_cutoff_cst"] = result["layer1_sovereign_curves"]["curve_input_evidence"]["cutoff_cst"]
        evidence["result_sha256"] = freeze.digest(freeze.encoded(result))
        return {**result, "replay_evidence": evidence}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "replay"))
    parser.add_argument("--root", type=Path, help="Capture source checkout.")
    parser.add_argument("--archive", type=Path, required=True, help="Private local archive outside Git.")
    parser.add_argument("--known-at", help="Timezone-qualified replay availability cutoff.")
    args = parser.parse_args(argv)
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

"""Privately capture and replay the actual inputs of the five-layer fixed-income model."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re

if __package__:
    from . import edition_inventory, freeze_research_inputs as freeze, panoramic_archive as archive
    from . import non_equity_benchmarks as benchmarks, non_equity_credit as credit, non_equity_rates as rates
    from .models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic
else:
    import edition_inventory
    import freeze_research_inputs as freeze
    import panoramic_archive as archive
    import non_equity_benchmarks as benchmarks
    import non_equity_credit as credit
    import non_equity_rates as rates
    from models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic


ROOT = Path(__file__).resolve().parents[1]
LEGACY_VERSIONS = freeze.FOLDER / "fixed_income_model_versions"
CSI_VERSIONS = freeze.FOLDER / "fixed_income_model_versions_csindex_v1"
SHARD_VERSIONS = freeze.FOLDER / "fixed_income_model_versions_shard_receipts_v2"
VERSIONS = freeze.FOLDER / "fixed_income_model_versions_treasury_receipts_v3"
LEGACY_MODEL_COMMIT = "f628c622d19aee9062d325c0412195262e0136e7"
CSI_MODEL_COMMIT = "6affbc735b7787978fe64abc6b4ae06f20513ea0"
SHARD_MODEL_COMMIT = "a5e8df432b33e6420b53620f89e71558bbbb5ac5"
MARKET = "固收与现金"
GOLD_CALENDAR = Path("gold/market_calendar.json")
ALLOWED_GOLD = {archive.GOLD, GOLD_CALENDAR}
REQUIRED = ALLOWED_GOLD | {
    freeze.STATE / name for name in (
        "market_state.json", "multi_asset_channels.json", "policy_calendar.json",
        "klines/core.json", "klines/etfs_onshore.json", "klines/etfs_offshore.json",
        "klines/etfs_crossborder.json", "non_equity_rates/latest.json",
        "non_equity_credit/latest.json", "non_equity_products/latest.json",
    )
}


def _audited_model(root, *, expected=None):
    # Discovery has no manifest yet. Allow only the CSV named by this edition, never the directory.
    gold_csv = None
    root = root.resolve()
    if expected is None and (root / archive.GOLD).is_file():
        # Enforce the same symlink restrictions on these two preflight reads as on model reads.
        preflight = archive.Closure(root, None, MARKET)
        gold = json.loads(preflight.bytes(root / archive.GOLD))
        market = json.loads(preflight.bytes(root / freeze.MARKET_STATE))
        gold_csv = freeze.right_receipt_paths(gold, market).get("gold_d1_dfii10")
    result, paths = archive.audited_model(
        root,
        lambda: evaluate_fixed_income_panoramic(root, include_backtest=True, include_live_fetch=False),
        expected=expected, gold_csv=gold_csv,
        allow_published_shards=True,
    )
    return result, {Path(path) for path in paths}


def _read_audited_file(closure, relative):
    path = closure.root / relative
    if path.suffix == ".gz" and relative.parent in {rates.DIR / "raw", benchmarks.DIR / "raw"}:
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
    market_cutoff = freeze.instant(
        result.get("as_of_cst") or result["layer1_sovereign_curves"]["curve_input_evidence"]["cutoff_cst"]
    )
    resolved_inventory = edition_inventory.resolve_folder_as_of(root, market_cutoff, preferred_edition=edition)
    inventory = (
        resolved_inventory.relative_to(root)
        if resolved_inventory is not None
        else freeze.STATE / "edition_inventory" / edition
    )
    index = inventory / edition_inventory.AVAILABILITY
    required = REQUIRED | {index if index in paths else inventory / "latest.json"}
    if missing := required - paths:
        raise ValueError("固收模型缺少实际读取的输入：" + ", ".join(map(str, sorted(missing))))
    closure = archive.Closure(root, at, MARKET)
    market = closure.read(root / freeze.MARKET_STATE)
    gold = closure.read(root / archive.GOLD)
    receipts = closure.capture_right_receipts(gold, market)
    if not receipts <= paths:
        raise ValueError("固收模型未读取完整黄金双轨凭证")
    for path in sorted(paths - receipts - {freeze.MARKET_STATE, archive.GOLD}):
        _read_audited_file(closure, path)
    cutoff = market["as_of_cst"]
    if market["edition_id"] != edition or freeze.instant(cutoff) > at:
        raise ValueError("固收模型期号或经济截点无效")
    gold_time = datetime.strptime(gold["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_time > at:
        raise ValueError("固收模型黄金共享锚超出封存时刻")
    # The valuation can gracefully use assumptions. Capturing an incomplete or corrupt packet must still fail.
    rates.settlement_observations(root, include_curve_receipts=True)
    credit.curve_bundle(credit.read_packet(root / credit.DIR)["sources"])
    return edition, cutoff, closure.files


def capture(root, archive_root):
    return archive.private_capture(root, archive_root, VERSIONS, MARKET, _objects)


def replay(archive_root, known_at):
    end = freeze.instant(known_at).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for folder, legacy_commit in (
        (VERSIONS, None), (SHARD_VERSIONS, SHARD_MODEL_COMMIT),
        (CSI_VERSIONS, CSI_MODEL_COMMIT), (LEGACY_VERSIONS, LEGACY_MODEL_COMMIT),
    ):
        if any(p.name.split("-", 1)[0] <= end for p in (archive_root / folder).glob("*.json")):
            if legacy_commit:
                raise ValueError(f"该历史截点使用旧版固收模型，请用提交 {legacy_commit} 的回放入口")
            break
    with archive.frozen_view(archive_root, known_at, VERSIONS, MARKET, _objects) as (view, evidence):
        result, _ = _audited_model(view, expected=set(evidence["source_sha256"]))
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

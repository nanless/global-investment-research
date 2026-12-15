"""Capture and replay the exact local inputs of the gold and commodity model."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re
import sys

if __package__:
    from . import edition_inventory, freeze_research_inputs as freeze, non_equity_rates as rates, panoramic_archive as archive
    from .gir_core.cas import cas_path, validate_sha256
    from .gir_core.events import policy_news
    from .gir_core.gold_authorization import requires_gold_receipts
    from .gir_core.news_materials import read_material
    from .models_v2.commodity_state_engine import _visible_manufacturing_pmi, select_commodity_news_context
    from .models_v2.commodity_valuation import evaluate_commodities_panoramic
    from .models_v2.non_equity_calendar import upcoming_events
    from .providers.eia_fallback import archived_real_yield_points, select_commodity_archive
    from .us_factor_replay import block_network
else:
    import edition_inventory
    import freeze_research_inputs as freeze
    import non_equity_rates as rates
    import panoramic_archive as archive
    from gir_core.cas import cas_path, validate_sha256
    from gir_core.events import policy_news
    from gir_core.gold_authorization import requires_gold_receipts
    from gir_core.news_materials import read_material
    from models_v2.commodity_state_engine import _visible_manufacturing_pmi, select_commodity_news_context
    from models_v2.commodity_valuation import evaluate_commodities_panoramic
    from models_v2.non_equity_calendar import upcoming_events
    from providers.eia_fallback import archived_real_yield_points, select_commodity_archive
    from us_factor_replay import block_network


ROOT = Path(__file__).resolve().parents[1]
STATE = freeze.STATE
LEGACY_VERSIONS = freeze.FOLDER / "commodity_model_versions"
VERSIONS = freeze.FOLDER / "commodity_model_versions_treasury_inventory_v2"
LEGACY_MODEL_COMMIT = "a5e8df432b33e6420b53620f89e71558bbbb5ac5"
MARKET = "黄金与大宗"
COMMODITIES = STATE / "non_equity_commodities"
CORE = {
    key: freeze.MODEL_FILES[key] for key in (
        "market_state", "gold_snapshot", "policy_calendar", "etf_universe", "core_klines", "deep_dossiers",
    )
} | {
    "etf_onshore_klines": STATE / "klines/etfs_onshore.json",
    "etf_offshore_klines": STATE / "klines/etfs_offshore.json",
    "gold_calendar": Path("gold/market_calendar.json"),
}


def _cas(snapshot, folder, digest):
    path = cas_path(folder, digest)
    if path is None:
        raise FileNotFoundError(f"{MARKET}模型缺少引用对象 {folder.relative_to(snapshot.root)}/{digest}")
    return snapshot.source_file(path)


def _supplement(snapshot, folder):
    """Keep all candidates when the live selector ranks the directory."""
    if not folder.is_dir():
        return
    pointer = folder / "latest.json"
    if pointer.is_file():
        _cas(snapshot, folder, snapshot.read(pointer)["sha256"])
        return
    for path in sorted(folder.iterdir()):
        if path.name.endswith((".json", ".json.gz")):
            if not re.fullmatch(r"[a-f0-9]{64}\.json(?:\.gz)?", path.name):
                raise ValueError(f"{MARKET}模型补充输入没有有效摘要 {path.name}")
            snapshot.source_file(path)


def _rate_archive(snapshot, folder):
    pointer = snapshot.read(folder / "latest.json")
    manifest = snapshot.source(folder / "captures", pointer["sha256"], allow_gzip=False)
    for source in manifest["sources"].values():
        if "issue" in source:
            continue
        digest = validate_sha256(source["sha256"])
        raw = snapshot.bytes(folder / "raw" / (digest + ".gz"))
        if freeze.digest(gzip.decompress(raw)) != digest:
            raise ValueError("实际利率回退的原始资料摘要不匹配")


def _gold_receipts(snapshot, gold, gold_at):
    """Bind D1 to its own archived price history and CSV, independently of latest.json."""
    if not requires_gold_receipts(gold):
        return
    refs = (gold.get("gold_dual_track") or {}).get("input_receipts")
    if not isinstance(refs, dict):
        raise ValueError("黄金双轨缺少原始输入凭证")
    commodity_sha = validate_sha256(refs.get("commodity_sha256"))
    dfii_sha = validate_sha256(refs.get("dfii10_sha256"))
    if freeze.instant(refs["dfii10_received_at"]) > gold_at:
        raise ValueError("黄金实际利率凭证晚于黄金截点")
    source = snapshot.source(snapshot.root / COMMODITIES, commodity_sha, allow_gzip=False)
    if freeze.instant(source["captured_at"]) > gold_at:
        raise ValueError("黄金历史行情凭证晚于黄金截点")
    raw = snapshot.bytes(snapshot.root / "gold/evidence" / f"{dfii_sha}.csv")
    if freeze.digest(raw) != dfii_sha:
        raise ValueError("黄金实际利率原件摘要不匹配")


def _objects(root, at):
    snapshot = archive.Closure(root, at, MARKET)
    core = {key: snapshot.read(root / relative) for key, relative in CORE.items()}
    market = core["market_state"]
    edition = market["edition_id"]
    freeze.manifest_path(edition)
    for key, data in core.items():
        if data.get("edition_id") not in (None, edition) or not freeze._model_input_visible(key, data, at):
            raise ValueError(f"{MARKET}模型输入期号不符或超出封存时刻 {key}")
    gold_at = datetime.strptime(core["gold_snapshot"]["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_at > at:
        raise ValueError("黄金快照晚于实际封存")
    _gold_receipts(snapshot, core["gold_snapshot"], gold_at)

    def capture_news_material(relative):
        raw = read_material(root, relative)
        snapshot.files[relative.as_posix()] = raw
        archive.check_clocks(json.loads(raw), at, relative, MARKET)
        return raw

    select_commodity_news_context(core["policy_calendar"], market["as_of_cst"], material_reader=capture_news_material)
    policy_news(core["policy_calendar"], market["as_of_cst"], purpose="direction", material_reader=capture_news_material)
    _visible_manufacturing_pmi(core["policy_calendar"], market["as_of_cst"], material_reader=capture_news_material)
    upcoming_events(core["policy_calendar"], market["as_of_cst"], horizon_days=14, material_reader=capture_news_material)

    folder = root / COMMODITIES
    pointer = snapshot.read(folder / "latest.json")
    _, commodity = select_commodity_archive(
        folder, market["as_of_cst"], pointer=pointer, reader=lambda digest: _cas(snapshot, folder, digest),
    )
    for subfolder in ("institutions", "retail"):
        _supplement(snapshot, folder / subfolder)

    inventory = root / STATE / "edition_inventory" / edition
    cutoff = freeze.instant(market["as_of_cst"])
    edition_inventory.capture_selection(snapshot, inventory, cutoff)

    indicators = {r.get("id"): r for r in commodity["indicators"] if isinstance(r, dict)}
    if len(archived_real_yield_points(indicators.get("real_yield") or {})) < 20:
        rates_dir = root / rates.DIR
        if (rates_dir / "latest.json").is_file():
            _rate_archive(snapshot, rates_dir)
    return edition, market["as_of_cst"], snapshot.files


def _evaluate_in_scope(root, files):
    result, _ = archive.audited_model(
        root, lambda: evaluate_commodities_panoramic(root, include_backtest=True, include_live_fetch=False),
        expected=files,
    )
    return result


def _capture_inputs(root, at):
    edition, cutoff, files = _objects(root, at)
    _evaluate_in_scope(root, files)
    return edition, cutoff, files


def capture(root, private):
    return archive.private_capture(root, private, VERSIONS, MARKET, _capture_inputs)


def _late_file_clocks(view, evidence):
    cutoff = freeze.instant(evidence["edition_cutoff"])
    late = {}
    for name in evidence["source_sha256"]:
        if not name.endswith((".json", ".json.gz")):
            continue
        body = (view / name).read_bytes()
        data = json.loads(gzip.decompress(body) if name.endswith(".gz") else body)
        clocks = {k: v for k, v in data.items() if k in archive.ACQUISITION_CLOCKS and v and freeze.instant(v) > cutoff}
        if clocks:
            late[name] = clocks
    return late


def replay(private, known_at):
    end = freeze.instant(known_at).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if (not any(p.name.split("-", 1)[0] <= end for p in (private / VERSIONS).glob("*.json"))
            and any(p.name.split("-", 1)[0] <= end for p in (private / LEGACY_VERSIONS).glob("*.json"))):
        raise ValueError(f"该历史截点使用旧版黄金与大宗模型，请用提交 {LEGACY_MODEL_COMMIT} 的回放入口")
    with archive.frozen_view(private, known_at, VERSIONS, MARKET, _objects) as (view, evidence):
        result = _evaluate_in_scope(view, evidence["source_sha256"])
        evidence["model_cutoff_cst"] = evidence["edition_cutoff"]
        evidence["gold_snapshot_cutoff"] = result["as_of_short"]
        evidence["late_file_clocks"] = _late_file_clocks(view, evidence)
        evidence["limits"] = [
            "按原计算口径重放私有资料，项目获得完整本地版本的时间见实际封存。",
            "日线分片的生成时刻与原盘口收件及最后结算各有不同口径。主连续期货沿用分发商滚动序列。",
            "封存校验本地字节和留存时钟。缺逐笔凭证的字段仍待核，原始行情授权未由封存认证。",
        ]
        return {**result, "replay_evidence": evidence}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("capture", "replay"))
    parser.add_argument("--root", type=Path, help="Source checkout for the actual capture.")
    parser.add_argument("--archive", type=Path, required=True, help="Private local archive outside Git.")
    parser.add_argument("--known-at", help="Replay availability cutoff with an explicit timezone.")
    args = parser.parse_args(argv)
    sys.addaudithook(block_network)
    if args.mode == "capture":
        if args.known_at is not None:
            parser.error("capture uses the actual acquisition clock")
        print(capture(args.root or ROOT, args.archive))
        return
    if not args.known_at or args.root is not None:
        parser.error("replay requires --known-at and only uses --archive")
    print(freeze.encoded(replay(args.archive, args.known_at)).decode(), end="")


if __name__ == "__main__":
    main()

"""Freeze the offline Hong Kong panoramic model's file closure for point-in-time replay."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

if __package__:
    from . import freeze_research_inputs as freeze, market_observations
    from .gir_core.cas import cas_path, checked_object_bytes, validate_sha256
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import freeze_research_inputs as freeze
    import market_observations
    from gir_core.cas import cas_path, checked_object_bytes, validate_sha256
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
GOLD = Path("gold/data_snapshot.json")
STATE = freeze.STATE
VERSIONS = freeze.FOLDER / "hk_model_versions"
CORE_INPUTS = {
    "market_state": STATE / "market_state.json", "gold_snapshot": GOLD,
    "policy_calendar": STATE / "policy_calendar.json", "etf_universe": STATE / "etf_universe.json",
    "core_klines": STATE / "klines/core.json", "hk_stock_klines": STATE / "klines/stocks_hk.json",
    "etf_offshore_klines": STATE / "klines/etfs_offshore.json",
    "etf_crossborder_klines": STATE / "klines/etfs_crossborder.json",
    "stock_challenger": STATE / "stock_challenger.json", "deep_dossiers": STATE / "deep_dossiers.json",
    "market_observations": STATE / "market_observations.json",
}
ACQUISITION_CLOCKS = {"received_at", "retrieved_at", "captured_at", "fetched_at", "generated_at_cst"}


def _check_clocks(data, at, relative):
    if isinstance(data, dict):
        for field, value in data.items():
            if field in ACQUISITION_CLOCKS and value and freeze.instant(value) > at:
                raise ValueError(f"港股模型来源收件晚于封存时刻 {relative}/{field}")
            if isinstance(value, (dict, list)):
                _check_clocks(value, at, relative)
    elif isinstance(data, list):
        for value in data:
            if isinstance(value, (dict, list)):
                _check_clocks(value, at, relative)


def _objects(root, at):
    files = {}

    def read(path):
        relative = path.relative_to(root)
        if path.resolve() != path:
            raise ValueError(f"港股模型输入路径无效 {relative}")
        raw = path.read_bytes()
        files[relative.as_posix()] = raw
        data = json.loads(raw)
        _check_clocks(data, at, relative)
        return data

    def source(folder, sha, *, allow_gzip=True):
        sha = validate_sha256(sha)
        path = folder / f"{sha}.json"
        if not path.is_file() and allow_gzip:
            path = cas_path(folder, sha, prefer_gz=False)
        if path is None or not path.is_file():
            raise FileNotFoundError(f"港股模型引用资料缺失 {folder.relative_to(root)}/{sha}")
        if path.resolve() != path:
            raise ValueError("港股模型引用资料路径无效")
        decoded = checked_object_bytes(path)
        data = json.loads(decoded)
        files[path.relative_to(root).as_posix()] = path.read_bytes()
        _check_clocks(data, at, path.relative_to(root))
        if data.get("as_of_cst") and freeze.instant(data["as_of_cst"]) > at:
            raise ValueError(f"港股模型引用资料超出封存时刻 {path.relative_to(root)}")
        return data

    core = {key: read(root / relative) for key, relative in CORE_INPUTS.items()}
    market = core["market_state"]
    edition = market["edition_id"]
    freeze.manifest_path(edition)
    for key, data in core.items():
        if data.get("edition_id") not in (None, edition) or not freeze._model_input_visible(key, data, at):
            raise ValueError(f"港股模型输入期号不符或超出封存时刻 {key}")
    gold_at = datetime.strptime(core["gold_snapshot"]["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=freeze.CST)
    if gold_at > at:
        raise ValueError("黄金输入超出港股模型封存时刻")
    market_observations.verify_snapshot(core["market_observations"])
    local_day = at.astimezone(ZoneInfo("Asia/Hong_Kong")).date().isoformat()
    for key in ("hk_stock_klines", "core_klines", "etf_offshore_klines"):
        for symbol, series in core[key].get("series", {}).items():
            if key != "hk_stock_klines" and series.get("group") not in {"hk_index", "hk_etf"}:
                continue
            bars = series.get("bars") or []
            if bars and bars[-1][0] >= local_day and not freeze.quote_sessions.closing_quote_available(
                bars[-1][0], "hk-stock", at.isoformat(), market.get("calendar_overrides"),
            ):
                raise ValueError(f"港股行情尚未达到当日收市时刻 {symbol}")
    state_dir = root / STATE

    for folder in (
        state_dir / "hk_annual_evidence", state_dir / "edition_disclosures" / edition,
        state_dir / "edition_inventory" / edition,
    ):
        pointer = folder / "latest.json"
        if pointer.is_file():
            data = source(folder, read(pointer)["sha256"])
            if data.get("edition") not in (None, edition):
                raise ValueError(f"港股模型引用资料期号不符 {folder.relative_to(root)}")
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
    challenger = state_dir / "market_challenger.json"
    if challenger.is_file():
        meta = read(challenger)
        if not freeze._model_input_visible("market_challenger", meta, at):
            raise ValueError("港股长期行情收件时刻超出封存时刻")
        folder = state_dir / "market_challenger_inputs"
        for year, sha in meta["input_parts"].items():
            if year != "meta":
                source(folder, sha, allow_gzip=False)
    nav_dir = state_dir / "non_equity_hk_nav"
    for path in sorted(nav_dir.glob("*.json")):
        nav = read(path)
        freeze.instant(nav["received_at"])
        if nav.get("series") or not nav.get("error"):
            validate_sha256(nav["response_sha256"])
    return edition, market["as_of_cst"], files


def _name(receipt, raw):
    stamp = freeze.instant(receipt["captured_at"]).astimezone(timezone.utc)
    return stamp.strftime("%Y%m%dT%H%M%S%fZ") + "-" + freeze.digest(raw) + ".json"


def _receipt(path):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if receipt.get("schema_version") != 1 or path.name != _name(receipt, raw):
        raise ValueError("港股模型封存清单的时间、摘要或版本无效")
    return receipt


def capture(root):
    root = root.resolve()
    with state_write_lock(root):
        at = datetime.now(timezone.utc)
        edition, cutoff, files = _objects(root, at)
        blobs = {}
        refs = {name: freeze.remember(raw, blobs) for name, raw in files.items()}
        folder = root / VERSIONS
        previous = max(folder.glob("*.json"), default=None)
        if previous:
            prior = _receipt(previous)
            if freeze.instant(prior["captured_at"]) > at:
                raise ValueError("港股模型封存时间须递增")
            if prior["sources"] == refs:
                if freeze._model_blob_writes(root, blobs):
                    raise ValueError("港股模型封存对象缺失")
                return previous
        receipt = {"schema_version": 1, "edition_id": edition, "as_of_cst": cutoff,
                   "captured_at": at.isoformat(), "sources": refs}
        raw = freeze.encoded(receipt)
        path = folder / _name(receipt, raw)
        install_locked(root, [*freeze._model_blob_writes(root, blobs), (path, raw)])
        return path


@contextmanager
def frozen_view(root, known_at):
    root = root.resolve()
    end = freeze.instant(known_at)
    limit = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with TemporaryDirectory(prefix="gir_hk_model_") as folder:
        view = Path(folder).resolve()
        with state_read_lock(root):
            eligible = [path for path in (root / VERSIONS).glob("*.json") if path.name.split("-", 1)[0] <= limit]
            if not eligible:
                raise ValueError("指定历史截点没有完整封存的港股全景输入")
            path = max(eligible)
            receipt = _receipt(path)
            captured = freeze.instant(receipt["captured_at"])
            if not freeze.instant(receipt["as_of_cst"]) <= captured <= end:
                raise ValueError("港股模型封存时点超出查询边界")
            for filename, sha in receipt["sources"].items():
                relative = Path(filename)
                if (relative.is_absolute() or ".." in relative.parts
                        or (relative != GOLD and not relative.is_relative_to(STATE))):
                    raise ValueError(f"港股模型封存路径无效 {filename}")
                source = freeze._model_object_path(root, sha)
                if source is None:
                    raise FileNotFoundError(f"港股模型封存对象缺失 {filename}")
                target = view / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(checked_object_bytes(source))
        edition, cutoff, files = _objects(view, captured)
        if set(files) != set(receipt["sources"]) or (edition, cutoff) != (receipt["edition_id"], receipt["as_of_cst"]):
            raise ValueError("港股模型回放文件范围或期号与封存不符")
        yield view, {"receipt": path.name, "captured_at": receipt["captured_at"], "edition_cutoff": cutoff,
                     "model_cutoff_cst": captured.astimezone(freeze.CST).isoformat(),
                     "source_sha256": receipt["sources"]}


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

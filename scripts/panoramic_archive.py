"""Content-address the local data that a panoramic model can replay."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory

if __package__:
    from . import freeze_research_inputs as freeze
    from .gir_core.cas import cas_path, checked_object_bytes, validate_sha256
    from .panoramic_replay_audit import audited_run
    from .state_transaction import _storage, install_locked, state_read_lock, state_write_lock
else:
    import freeze_research_inputs as freeze
    from gir_core.cas import cas_path, checked_object_bytes, validate_sha256
    from panoramic_replay_audit import audited_run
    from state_transaction import _storage, install_locked, state_read_lock, state_write_lock


GOLD = Path("gold/data_snapshot.json")
GOLD_INPUTS = frozenset({GOLD, Path("gold/market_calendar.json")})
ACQUISITION_CLOCKS = {"received_at", "retrieved_at", "captured_at", "fetched_at", "generated_at_cst"}


def check_clocks(data, at, relative, market):
    if isinstance(data, dict):
        for field, value in data.items():
            if field in ACQUISITION_CLOCKS and value and freeze.instant(value) > at:
                raise ValueError(f"{market}模型来源收件晚于封存时刻 {relative}/{field}")
            if isinstance(value, (dict, list)):
                check_clocks(value, at, relative, market)
    elif isinstance(data, list):
        for value in data:
            if isinstance(value, (dict, list)):
                check_clocks(value, at, relative, market)


class Closure:
    """Read model inputs and keep the exact bytes, including inner CAS wrappers."""

    def __init__(self, root, at, market):
        self.root = root
        self.at = at
        self.market = market
        self.files = {}

    def bytes(self, path):
        relative = path.relative_to(self.root)
        if path.resolve() != path:
            raise ValueError(f"{self.market}模型输入路径无效 {relative}")
        raw = path.read_bytes()
        self.files[relative.as_posix()] = raw
        return raw

    def read(self, path):
        data = json.loads(self.bytes(path))
        check_clocks(data, self.at, path.relative_to(self.root), self.market)
        return data

    def source_file(self, path):
        relative = path.relative_to(self.root)
        data = json.loads(checked_object_bytes(path, disk=self.bytes(path)))
        check_clocks(data, self.at, relative, self.market)
        if data.get("as_of_cst") and freeze.instant(data["as_of_cst"]) > self.at:
            raise ValueError(f"{self.market}模型引用资料超出封存时刻 {relative}")
        return data

    def source(self, folder, sha, *, allow_gzip=True):
        sha = validate_sha256(sha)
        path = folder / f"{sha}.json"
        if not path.is_file() and allow_gzip:
            path = cas_path(folder, sha, prefer_gz=False)
        if path is None or not path.is_file():
            raise FileNotFoundError(f"{self.market}模型引用资料缺失 {folder.relative_to(self.root)}/{sha}")
        return self.source_file(path)


def receipt_name(receipt, raw):
    stamp = freeze.instant(receipt["captured_at"]).astimezone(timezone.utc)
    return stamp.strftime("%Y%m%dT%H%M%S%fZ") + "-" + freeze.digest(raw) + ".json"


def read_receipt(path, market):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if receipt.get("schema_version") != 1 or path.name != receipt_name(receipt, raw):
        raise ValueError(f"{market}模型封存清单的时间、摘要或版本无效")
    return receipt


def _model_input_path(filename, market):
    relative = Path(filename)
    if (relative.is_absolute() or ".." in relative.parts or relative.as_posix() != filename
            or (relative not in GOLD_INPUTS and not relative.is_relative_to(freeze.STATE))):
        raise ValueError(f"{market}模型封存路径无效 {filename}")
    return relative


def audited_model(root, run, *, expected=None):
    root = root.resolve()
    return audited_run(root, run, storage=_storage(root), directory=freeze.STATE,
                       is_data=lambda path: path in GOLD_INPUTS or path.is_relative_to(freeze.STATE),
                       expected=expected)


def _save(root, versions, market, at, inputs):
    edition, cutoff, files = inputs
    if not files or freeze.instant(cutoff) > at:
        raise ValueError(f"{market}模型期号截点超出封存时刻或缺输入")
    blobs = {}
    refs = {_model_input_path(name, market).as_posix(): freeze.remember(raw, blobs)
            for name, raw in files.items()}
    folder = root / versions
    previous = max(folder.glob("*.json"), default=None)
    if previous:
        prior = read_receipt(previous, market)
        if freeze.instant(prior["captured_at"]) > at:
            raise ValueError(f"{market}模型封存时间须递增")
        if prior["sources"] == refs:
            if freeze._model_blob_writes(root, blobs):
                raise ValueError(f"{market}模型封存对象缺失")
            return previous
    receipt = {"schema_version": 1, "edition_id": edition, "as_of_cst": cutoff,
               "captured_at": at.isoformat(), "sources": refs}
    raw = freeze.encoded(receipt)
    path = folder / receipt_name(receipt, raw)
    install_locked(root, [*freeze._model_blob_writes(root, blobs), (path, raw)])
    return path


def private_capture(source_root, archive_root, versions, market, gather):
    private = archive_root.resolve()
    if private.is_relative_to(source_root.resolve()) or any((path / ".git").exists() for path in (private, *private.parents)):
        raise ValueError(f"{market}本机封存目录须在 Git 工作区外")
    if private.exists() and S_IMODE(private.stat().st_mode) & 0o077:
        raise ValueError(f"{market}本机封存目录只应允许当前用户访问")
    return capture(source_root, versions, market, gather, archive_root=private)


def capture(source_root, versions, market, gather, *, archive_root=None):
    source_root = source_root.resolve()
    root = source_root if archive_root is None else archive_root.resolve()
    if root == source_root:
        with state_write_lock(root):
            at = datetime.now(timezone.utc)
            return _save(root, versions, market, at, gather(root, at))
    with state_read_lock(source_root):
        at = datetime.now(timezone.utc)
        inputs = gather(source_root, at)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with state_write_lock(root):
        return _save(root, versions, market, at, inputs)


@contextmanager
def frozen_view(root, known_at, versions, market, gather):
    root = root.resolve()
    end = freeze.instant(known_at)
    limit = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if not root.is_dir():
        raise ValueError(f"指定历史截点没有完整封存的{market}全景输入")
    with TemporaryDirectory(prefix="gir_panoramic_model_") as folder:
        view = Path(folder).resolve()
        with state_read_lock(root):
            eligible = [path for path in (root / versions).glob("*.json") if path.name.split("-", 1)[0] <= limit]
            if not eligible:
                raise ValueError(f"指定历史截点没有完整封存的{market}全景输入")
            path = max(eligible)
            receipt = read_receipt(path, market)
            captured = freeze.instant(receipt["captured_at"])
            if not freeze.instant(receipt["as_of_cst"]) <= captured <= end:
                raise ValueError(f"{market}模型封存时点超出查询边界")
            for filename, sha in receipt["sources"].items():
                relative = _model_input_path(filename, market)
                source = freeze._model_object_path(root, sha)
                if source is None:
                    raise FileNotFoundError(f"{market}模型封存对象缺失 {filename}")
                target = view / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(checked_object_bytes(source))
        edition, cutoff, files = gather(view, captured)
        if set(files) != set(receipt["sources"]) or (edition, cutoff) != (receipt["edition_id"], receipt["as_of_cst"]):
            raise ValueError(f"{market}模型回放文件范围或期号与封存不符")
        yield view, {"receipt": path.name, "captured_at": receipt["captured_at"], "edition_cutoff": cutoff,
                     "model_cutoff_cst": captured.astimezone(freeze.CST).isoformat(),
                     "source_sha256": receipt["sources"]}

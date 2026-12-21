"""Content-address the local data that a panoramic model can replay."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from stat import S_IMODE
import subprocess
from tempfile import TemporaryDirectory

if __package__:
    from . import freeze_research_inputs as freeze
    from .gir_core.cas import cas_path, checked_object_bytes, validate_sha256
    from .gir_core.time_cst import EDITION_ID_RE
    from .panoramic_replay_audit import audited_run
    from .state_transaction import _storage, install_locked, state_read_lock, state_write_lock
else:
    import freeze_research_inputs as freeze
    from gir_core.cas import cas_path, checked_object_bytes, validate_sha256
    from gir_core.time_cst import EDITION_ID_RE
    from panoramic_replay_audit import audited_run
    from state_transaction import _storage, install_locked, state_read_lock, state_write_lock


GOLD = Path("gold/data_snapshot.json")
GOLD_INPUTS = frozenset({GOLD, Path("gold/market_calendar.json")})
ACQUISITION_CLOCKS = {"received_at", "retrieved_at", "captured_at", "fetched_at", "generated_at_cst"}
_PUBLIC_SNAPSHOTS = Path("research/snapshots")
_SOURCE_ARCHIVE = Path("research/source-archive")
ENV_PUBLIC_SNAPSHOTS_DIR = "GIR_PUBLIC_SNAPSHOTS_DIR"
ENV_SOURCE_ARCHIVE_DIR = "GIR_SOURCE_ARCHIVE_DIR"
ENV_ARCHIVE_BRANCH = "GIR_ARCHIVE_BRANCH"
DEFAULT_ARCHIVE_BRANCH = "archive/editions"
_MARKET_SHARDS = {"core.json", "etfs_onshore.json", "etfs_offshore.json", "etfs_crossborder.json",
                  "stocks_a.json", "stocks_hk.json", "stocks_us.json"}


def _resolve_relative_dir(default_rel: Path, override: Path | str | None, env_var: str) -> Path:
    raw = override if override is not None else os.environ.get(env_var)
    if not raw:
        return default_rel
    candidate = Path(raw)
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.parts:
        raise ValueError(f"发布快照目录覆盖须为仓库内相对路径：{raw}")
    return candidate


def _published_shard_evidence(path, *, snapshots_dir=None, source_archive_dir=None):
    snapshots_rel = _resolve_relative_dir(_PUBLIC_SNAPSHOTS, snapshots_dir, ENV_PUBLIC_SNAPSHOTS_DIR)
    source_archive_rel = _resolve_relative_dir(_SOURCE_ARCHIVE, source_archive_dir, ENV_SOURCE_ARCHIVE_DIR)
    if path.is_relative_to(source_archive_rel):
        tail = path.relative_to(source_archive_rel).parts
        return (len(tail) == 2 and tail[1] == "manifest.json"
                and EDITION_ID_RE.fullmatch(tail[0]) is not None)
    if not path.is_relative_to(snapshots_rel):
        return False
    tail = path.relative_to(snapshots_rel).parts
    if len(tail) < 2 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}-(?:morning|midday|evening)(?:-r[1-9]\d*)?", tail[0]):
        return False
    return tail[1:] == ("snapshot.json",) or (
        len(tail) == 4 and tail[1:3] == ("assets", "klines") and tail[3] in _MARKET_SHARDS)


def published_snapshot_status(
    root: Path,
    *,
    snapshots_dir: Path | str | None = None,
    source_archive_dir: Path | str | None = None,
    archive_branch: str | None = None,
) -> dict[str, object]:
    """Report availability of local published snapshots or archive-branch offload status without raising."""
    root_path = Path(root).resolve()
    snapshots_rel = _resolve_relative_dir(_PUBLIC_SNAPSHOTS, snapshots_dir, ENV_PUBLIC_SNAPSHOTS_DIR)
    source_archive_rel = _resolve_relative_dir(_SOURCE_ARCHIVE, source_archive_dir, ENV_SOURCE_ARCHIVE_DIR)
    archive_ref = archive_branch or os.environ.get(ENV_ARCHIVE_BRANCH) or DEFAULT_ARCHIVE_BRANCH

    snap_root = root_path / snapshots_rel
    arch_root = root_path / source_archive_rel
    local_snapshots = sorted(
        p.name for p in snap_root.iterdir()
        if p.is_dir() and (p / "snapshot.json").is_file()
    ) if snap_root.is_dir() else []
    local_source_archives = sorted(
        p.name for p in arch_root.iterdir()
        if p.is_dir() and (p / "manifest.json").is_file()
    ) if arch_root.is_dir() else []

    if local_snapshots or local_source_archives:
        status = "available"
    else:
        probe = subprocess.run(
            ["git", "-C", str(root_path), "rev-parse", "--verify", "--quiet", f"{archive_ref}^{{commit}}"],
            capture_output=True,
            check=False,
        )
        status = "offloaded_to_archive" if probe.returncode == 0 else "snapshot_unavailable"

    return {
        "status": status,
        "snapshots_dir": snapshots_rel.as_posix(),
        "source_archive_dir": source_archive_rel.as_posix(),
        "local_snapshots": local_snapshots,
        "local_source_archives": local_source_archives,
        "archive_branch": archive_ref,
    }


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

    def capture_right_receipts(self, gold, market):
        """Cross-market models consume gold receipts only if a timely snapshot enables buying."""
        paths = freeze.verified_right_receipts(self.root, gold, market)
        for relative in paths.values():
            path = self.root / relative
            if path.suffix == ".json":
                self.source_file(path)
            elif freeze.digest(self.bytes(path)) != path.stem:
                raise ValueError("黄金实际利率原件摘要不匹配")
        return set(paths.values())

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
    if (receipt.get("schema_version") != 1 or path.name != receipt_name(receipt, raw)
            or receipt.get("model_clock") not in (None, "edition_cutoff")):
        raise ValueError(f"{market}模型封存清单的时间、摘要或版本无效")
    return receipt


def _gold_receipt_path(path: Path) -> bool:
    return bool(re.fullmatch(r"gold/evidence/[0-9a-f]{64}\.csv", path.as_posix()))


def _model_input_path(filename, market):
    relative = Path(filename)
    if (relative.is_absolute() or ".." in relative.parts or relative.as_posix() != filename
            or (relative not in GOLD_INPUTS and not relative.is_relative_to(freeze.STATE)
                and not (market in {"黄金与大宗", "固收与现金", "港股", "美股", "非美卫星"} and _gold_receipt_path(relative))
                and not (market in {"固收与现金", "港股", "美股", "非美卫星"} and _published_shard_evidence(relative)))):
        raise ValueError(f"{market}模型封存路径无效 {filename}")
    return relative


def audited_model(root, run, *, expected=None, allow_published_shards=False, snapshots_dir=None,
                  source_archive_dir=None, gold_csv=None):
    root = root.resolve()
    snapshots_rel = _resolve_relative_dir(_PUBLIC_SNAPSHOTS, snapshots_dir, ENV_PUBLIC_SNAPSHOTS_DIR)
    return audited_run(
        root,
        run,
        storage=_storage(root),
        directory=freeze.STATE,
        is_data=lambda path: (
            path in GOLD_INPUTS
            or (_gold_receipt_path(path) and (
                path.as_posix() in expected if expected is not None else path == gold_csv
            ))
            or path.is_relative_to(freeze.STATE)
            or (
                allow_published_shards
                and _published_shard_evidence(
                    path, snapshots_dir=snapshots_dir, source_archive_dir=source_archive_dir
                )
            )
        ),
        expected=expected,
        extra_listing=(snapshots_rel,) if allow_published_shards else (),
    )


def _save(root, versions, market, at, inputs, *, model_clock=None):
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
        if prior["sources"] == refs and prior.get("model_clock") == model_clock:
            if freeze._model_blob_writes(root, blobs):
                raise ValueError(f"{market}模型封存对象缺失")
            return previous
    receipt = {"schema_version": 1, "edition_id": edition, "as_of_cst": cutoff,
               "captured_at": at.isoformat(), "sources": refs}
    if model_clock is not None:
        receipt["model_clock"] = model_clock
    raw = freeze.encoded(receipt)
    path = folder / receipt_name(receipt, raw)
    install_locked(root, [*freeze._model_blob_writes(root, blobs), (path, raw)])
    return path


def private_capture(source_root, archive_root, versions, market, gather, *, model_clock=None):
    private = archive_root.resolve()
    if private.is_relative_to(source_root.resolve()) or any((path / ".git").exists() for path in (private, *private.parents)):
        raise ValueError(f"{market}本机封存目录须在 Git 工作区外")
    if private.exists() and S_IMODE(private.stat().st_mode) & 0o077:
        raise ValueError(f"{market}本机封存目录只应允许当前用户访问")
    return capture(source_root, versions, market, gather, archive_root=private, model_clock=model_clock)


def capture(source_root, versions, market, gather, *, archive_root=None, model_clock=None):
    source_root = source_root.resolve()
    root = source_root if archive_root is None else archive_root.resolve()
    if root == source_root:
        with state_write_lock(root):
            at = datetime.now(timezone.utc)
            return _save(root, versions, market, at, gather(root, at), model_clock=model_clock)
    with state_read_lock(source_root):
        at = datetime.now(timezone.utc)
        inputs = gather(source_root, at)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with state_write_lock(root):
        return _save(root, versions, market, at, inputs, model_clock=model_clock)


def _read_archived_model_object(root: Path, filename: str, sha: str, archive_branch: str) -> bytes | None:
    """Attempt SHA-256 verified recovery of an offloaded model object from a git archive branch."""
    candidates = (
        (f"equity/state/frozen_research/objects/{sha[:2]}/{sha}.json.gz", True),
        (f"equity/state/frozen_research/objects/{sha[:2]}/{sha}.txt", False),
        (filename, filename.endswith(".gz")),
    )
    for rel, is_gz in candidates:
        res = subprocess.run(
            ["git", "-C", str(root), "cat-file", "blob", f"{archive_branch}:{rel}"],
            capture_output=True,
            check=False,
        )
        if res.returncode != 0:
            continue
        blob = res.stdout
        try:
            payload = gzip.decompress(blob) if is_gz else blob
        except (OSError, EOFError, ValueError):
            continue
        if sha256(payload).hexdigest() == sha:
            return payload
    return None


@contextmanager
def frozen_view(
    root,
    known_at,
    versions,
    market,
    gather,
    *,
    legacy_gather=None,
    archive_branch=None,
    allow_missing=False,
):
    root = root.resolve()
    end = freeze.instant(known_at)
    limit = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive_ref = archive_branch if archive_branch is not None else os.environ.get(ENV_ARCHIVE_BRANCH)

    def _unavailable(reason: str) -> dict[str, object]:
        return {
            "status": "snapshot_unavailable",
            "market": market,
            "known_at": str(known_at),
            "reason": reason,
            "archive_branch": archive_ref or DEFAULT_ARCHIVE_BRANCH,
        }

    if not root.is_dir():
        if allow_missing:
            yield None, _unavailable("archive_root_missing")
            return
        raise ValueError(f"指定历史截点没有完整封存的{market}全景输入")
    with TemporaryDirectory(prefix="gir_panoramic_model_") as folder:
        view = Path(folder).resolve()
        with state_read_lock(root):
            versions_dir = root / versions
            eligible = [path for path in versions_dir.glob("*.json") if path.name.split("-", 1)[0] <= limit] if versions_dir.is_dir() else []
            if not eligible:
                if allow_missing:
                    yield None, _unavailable("no_eligible_receipt_before_cutoff")
                    return
                raise ValueError(f"指定历史截点没有完整封存的{market}全景输入")
            path = max(eligible)
            receipt = read_receipt(path, market)
            captured = freeze.instant(receipt["captured_at"])
            if not freeze.instant(receipt["as_of_cst"]) <= captured <= end:
                raise ValueError(f"{market}模型封存时点超出查询边界")
            for filename, sha in receipt["sources"].items():
                relative = _model_input_path(filename, market)
                source = freeze._model_object_path(root, sha)
                data = None
                if source is not None:
                    try:
                        data = checked_object_bytes(source)
                    except (OSError, EOFError, ValueError) as exc:
                        raise ValueError(f"{market}模型封存对象无法核验 {filename}") from exc
                elif archive_ref:
                    data = _read_archived_model_object(root, filename, sha, archive_ref)
                if data is None:
                    if allow_missing:
                        yield None, _unavailable(f"missing_sealed_object:{filename}")
                        return
                    raise FileNotFoundError(f"{market}模型封存对象缺失 {filename}")
                target = view / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        gather_receipt = legacy_gather if legacy_gather is not None and receipt.get("model_clock") is None else gather
        edition, cutoff, files = gather_receipt(view, captured)
        if set(files) != set(receipt["sources"]) or (edition, cutoff) != (receipt["edition_id"], receipt["as_of_cst"]):
            raise ValueError(f"{market}模型回放文件范围或期号与封存不符")
        model_cutoff = freeze.instant(cutoff) if receipt.get("model_clock") == "edition_cutoff" else captured
        yield view, {"receipt": path.name, "captured_at": receipt["captured_at"], "edition_cutoff": cutoff,
                     "model_cutoff_cst": model_cutoff.astimezone(freeze.CST).isoformat(),
                     "source_sha256": receipt["sources"]}

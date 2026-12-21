"""Content-addressed storage (CAS) with transparent deterministic .json.gz support.

Key invariant:
  The SHA-256 digest is ALWAYS computed over the uncompressed canonical JSON bytes,
  whether the object is persisted on disk as `<sha256>.json` or `<sha256>.json.gz`.
  Gzip streams use mtime=0 for byte-for-byte deterministic builds.
"""

from __future__ import annotations

import gzip
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from typing import Any

from .json_io import canonical_bytes, sha256_bytes

SHA256_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
DEFAULT_MAX_CAS_BYTES = 32 * 1024 * 1024
_DARWIN_SYSTEM_SYMLINKS = frozenset({Path("/var"), Path("/tmp"), Path("/etc")})


def check_no_symlink_ancestors(path: Path, *, root: Path | None = None) -> None:
    """Reject symlinks at `path` or any intermediate parent directory (up to `root` if given)."""
    if root is not None:
        base = root.resolve()
        try:
            rel = path.relative_to(root)
        except ValueError:
            try:
                rel = path.relative_to(base)
            except ValueError as exc:
                raise ValueError(f"CAS path escapes root: {path}") from exc
        if ".." in rel.parts:
            raise ValueError(f"CAS path escapes root: {path}")
        cur = base
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"Refusing symlink in CAS path: {cur.name}")
        return
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            if sys.platform == "darwin" and candidate in _DARWIN_SYSTEM_SYMLINKS:
                continue
            raise ValueError(f"Refusing symlink in CAS path: {candidate.name}")


def object_digest(path: Path) -> str | None:
    """Recognize canonical JSON and historical frozen text objects."""
    match = re.fullmatch(r"\A([0-9a-f]{64})\.(?:json(?:\.gz)?|txt)\Z", path.name)
    return match[1] if match else None


def checked_object_bytes(
    path: Path,
    *,
    disk: bytes | None = None,
    max_bytes: int = DEFAULT_MAX_CAS_BYTES,
    root: Path | None = None,
) -> bytes:
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError(f"max_bytes must be a positive integer, got {max_bytes!r}")
    if disk is None:
        check_no_symlink_ancestors(path, root=root)
    expected = object_digest(path)
    if not expected:
        raise ValueError(f"Unrecognized content-addressed object: {path.name}")
    if disk is None:
        size = path.stat().st_size
        if size > max_bytes:
            raise ValueError(f"CAS object {path.name} exceeds {max_bytes} byte limit ({size} bytes)")
        disk = path.read_bytes()
    elif len(disk) > max_bytes:
        raise ValueError(f"CAS object {path.name} exceeds {max_bytes} byte limit ({len(disk)} bytes)")
    if path.name.endswith(".json.gz"):
        try:
            with gzip.GzipFile(fileobj=BytesIO(disk), mode="rb") as gz:
                raw = gz.read(max_bytes + 1)
        except (OSError, EOFError, ValueError) as exc:
            raise ValueError(f"Corrupt gzip CAS object: {path.name}") from exc
        if len(raw) > max_bytes:
            raise ValueError(f"Decompressed CAS object {path.name} exceeds {max_bytes} byte limit")
    else:
        raw = disk
    if sha256_bytes(raw) != expected:
        raise ValueError(f"CAS SHA-256 mismatch for {path.name}")
    return raw


def validate_sha256(digest: str) -> str:
    if not isinstance(digest, str) or not SHA256_HEX_RE.fullmatch(digest):
        raise ValueError(f"Invalid SHA-256 digest: {digest!r}")
    return digest


def compress_json_gz(raw: bytes, *, compresslevel: int = 6) -> bytes:
    """Produce deterministic gzip bytes (mtime=0, empty filename header)."""
    buf = BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=compresslevel, mtime=0) as gz:
        gz.write(raw)
    return buf.getvalue()


def cas_path(folder: Path, digest: str, *, prefer_gz: bool = True, root: Path | None = None) -> Path | None:
    """Locate an existing CAS object (.json.gz or .json) for `digest`."""
    digest = validate_sha256(digest)
    check_no_symlink_ancestors(folder, root=root)
    gz_path = folder / f"{digest}.json.gz"
    raw_path = folder / f"{digest}.json"
    candidates = (gz_path, raw_path) if prefer_gz else (raw_path, gz_path)
    for candidate in candidates:
        if candidate.is_symlink():
            raise ValueError(f"Refusing symlink CAS object: {candidate.name}")
        if candidate.is_file():
            return candidate
    return None


def read_cas_bytes(
    folder: Path,
    digest: str,
    *,
    max_bytes: int = DEFAULT_MAX_CAS_BYTES,
    root: Path | None = None,
) -> bytes:
    """Read and SHA-256 verify uncompressed canonical bytes from .json.gz or .json."""
    digest = validate_sha256(digest)
    target = cas_path(folder, digest, prefer_gz=True, root=root)
    if target is None:
        raise FileNotFoundError(f"CAS object missing for {digest} in {folder}")
    return checked_object_bytes(target, max_bytes=max_bytes, root=root)


def read_cas_json(
    folder: Path,
    digest: str,
    *,
    max_bytes: int = DEFAULT_MAX_CAS_BYTES,
    root: Path | None = None,
) -> Any:
    return json.loads(read_cas_bytes(folder, digest, max_bytes=max_bytes, root=root))


def write_cas_bytes(folder: Path, raw: bytes, *, compress: bool = True) -> tuple[str, Path, bytes]:
    """Prepare or write content-addressed bytes. Returns (uncompressed_sha256, target_path, disk_bytes)."""
    digest = sha256_bytes(raw)
    if compress:
        target = folder / f"{digest}.json.gz"
        disk_bytes = compress_json_gz(raw)
    else:
        target = folder / f"{digest}.json"
        disk_bytes = raw
    return digest, target, disk_bytes


def write_cas_json(folder: Path, payload: Any, *, compress: bool = True) -> tuple[str, Path, bytes]:
    """Serialize canonically and return (uncompressed_sha256, target_path, disk_bytes)."""
    raw = canonical_bytes(payload)
    return write_cas_bytes(folder, raw, compress=compress)

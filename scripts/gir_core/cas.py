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
from typing import Any

from .json_io import canonical_bytes, sha256_bytes

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def object_digest(path: Path) -> str | None:
    """Recognize canonical JSON and historical frozen text objects."""
    match = re.fullmatch(r"([0-9a-f]{64})\.(?:json(?:\.gz)?|txt)", path.name)
    return match[1] if match else None


def checked_object_bytes(path: Path, *, disk: bytes | None = None) -> bytes:
    expected = object_digest(path)
    if not expected:
        raise ValueError(f"Unrecognized content-addressed object: {path.name}")
    if disk is None:
        disk = path.read_bytes()
    raw = gzip.decompress(disk) if path.name.endswith(".json.gz") else disk
    if sha256_bytes(raw) != expected:
        raise ValueError(f"CAS SHA-256 mismatch for {path.name}")
    return raw


def validate_sha256(digest: str) -> str:
    if not isinstance(digest, str) or not SHA256_HEX_RE.match(digest):
        raise ValueError(f"Invalid SHA-256 digest: {digest!r}")
    return digest


def compress_json_gz(raw: bytes, *, compresslevel: int = 6) -> bytes:
    """Produce deterministic gzip bytes (mtime=0, empty filename header)."""
    buf = BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=compresslevel, mtime=0) as gz:
        gz.write(raw)
    return buf.getvalue()


def cas_path(folder: Path, digest: str, *, prefer_gz: bool = True) -> Path | None:
    """Locate an existing CAS object (.json.gz or .json) for `digest`."""
    digest = validate_sha256(digest)
    gz_path = folder / f"{digest}.json.gz"
    raw_path = folder / f"{digest}.json"
    candidates = (gz_path, raw_path) if prefer_gz else (raw_path, gz_path)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def read_cas_bytes(folder: Path, digest: str) -> bytes:
    """Read and SHA-256 verify uncompressed canonical bytes from .json.gz or .json."""
    digest = validate_sha256(digest)
    target = cas_path(folder, digest, prefer_gz=True)
    if target is None:
        raise FileNotFoundError(f"CAS object missing for {digest} in {folder}")
    return checked_object_bytes(target)


def read_cas_json(folder: Path, digest: str) -> Any:
    return json.loads(read_cas_bytes(folder, digest))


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

"""Declarative correction registry with strict schema validation and target SHA-256 binding.

All historical reader-view corrections and post-edition evidence manifests live under
``equity/state/corrections/<module>.json`` with mandatory ``target_source_sha256`` bindings
for every frozen on-disk source file referenced by the module.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import copy
from functools import lru_cache
import gzip
import io
import json
from pathlib import Path
import re
import sys
from typing import Any
import zlib

if __package__:
    from .json_io import canonical_bytes, sha256_bytes
    from .time_cst import parse_iso_aware
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gir_core.json_io import canonical_bytes, sha256_bytes
    from gir_core.time_cst import parse_iso_aware


SCHEMA_VERSION = 1
CORRECTIONS_DIR = Path("equity/state/corrections")
REGISTERED_MODULES: tuple[str, ...] = (
    "equity_edition_corrections",
    "policy_claim_review",
    "gold_reader_review",
    "report_corrections",
    "post_edition_evidence",
)
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_TARGET_BYTES = 64 * 1024 * 1024

_MODULE_NAME_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
_SHA256_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_ALLOWED_HASH_MODES = frozenset({"raw_bytes", "decompressed_bytes"})
_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]


class CorrectionRegistryError(ValueError):
    """Fail-closed validation or integrity error for declarative correction manifests."""


def _validate_module_name(module_name: Any) -> str:
    if not isinstance(module_name, str) or not _MODULE_NAME_RE.fullmatch(module_name):
        raise CorrectionRegistryError(f"Invalid correction module name: {module_name!r}")
    return module_name


def _validate_rel_posix_path(raw: Any, *, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise CorrectionRegistryError(f"{field} must be a non-empty relative path string")
    if "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise CorrectionRegistryError(f"{field} must be a clean relative POSIX path: {raw!r}")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise CorrectionRegistryError(f"{field} contains forbidden path segment: {raw!r}")
    if ":" in parts[0]:
        raise CorrectionRegistryError(f"{field} must not include a drive prefix: {raw!r}")
    return raw


def _resolve_repo_root(repo_root: Path | str | None) -> Path:
    root = _DEFAULT_REPO_ROOT if repo_root is None else Path(repo_root)
    if root.is_symlink():
        raise CorrectionRegistryError(f"Refusing symlink repository root: {root}")
    resolved = root.resolve()
    if not resolved.is_dir():
        raise CorrectionRegistryError(f"Repository root does not exist: {root}")
    return resolved


def _resolve_safe_path(root: Path, rel_path: str | Path) -> Path:
    """Resolve `rel_path` strictly inside `root`, rejecting traversal and symlinks."""
    rel_str = rel_path.as_posix() if isinstance(rel_path, Path) else str(rel_path)
    clean_rel = _validate_rel_posix_path(rel_str, field="path")
    base = root.resolve()
    cur = base
    for part in clean_rel.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise CorrectionRegistryError(f"Refusing symlink in path: {clean_rel}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(base):
        raise CorrectionRegistryError(f"Path escapes repository root: {clean_rel}")
    return resolved


def compute_manifest_checksum(manifest: Mapping[str, Any]) -> str:
    """Return the deterministic SHA-256 checksum over all fields except `checksum_sha256`."""
    if not isinstance(manifest, Mapping):
        raise CorrectionRegistryError("Manifest must be a JSON object")
    body = {k: v for k, v in manifest.items() if k != "checksum_sha256"}
    try:
        raw = canonical_bytes(body, indent=None, newline=False)
    except (TypeError, ValueError) as exc:
        raise CorrectionRegistryError(f"Manifest cannot be canonically serialized: {exc}") from exc
    return sha256_bytes(raw)


def _validate_entry(entry: Any, *, idx: int, seen_ids: set[str]) -> None:
    if not isinstance(entry, dict):
        raise CorrectionRegistryError(f"entries[{idx}] must be an object")
    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not entry_id.strip():
        raise CorrectionRegistryError(f"entries[{idx}].id must be a non-empty string")
    if entry_id in seen_ids:
        raise CorrectionRegistryError(f"Duplicate entry id {entry_id!r}")
    seen_ids.add(entry_id)

    synthetic = entry.get("synthetic_pattern", False)
    if type(synthetic) is not bool:
        raise CorrectionRegistryError(f"entries[{idx}].synthetic_pattern must be a boolean")

    if synthetic:
        if "target_path" in entry or "target_source_sha256" in entry:
            raise CorrectionRegistryError(
                f"entries[{idx}] ({entry_id!r}) marked synthetic_pattern=true must not declare target_path or target_source_sha256"
            )
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise CorrectionRegistryError(
                f"entries[{idx}] ({entry_id!r}) marked synthetic_pattern=true requires a non-empty reason"
            )
        return

    _validate_rel_posix_path(entry.get("target_path"), field=f"entries[{idx}].target_path")
    digest = entry.get("target_source_sha256")
    if not isinstance(digest, str) or not _SHA256_HEX_RE.fullmatch(digest):
        raise CorrectionRegistryError(
            f"entries[{idx}] ({entry_id!r}) has invalid target_source_sha256: {digest!r}"
        )
    hash_mode = entry.get("hash_mode", "raw_bytes")
    if hash_mode not in _ALLOWED_HASH_MODES:
        raise CorrectionRegistryError(
            f"entries[{idx}] ({entry_id!r}) has unsupported hash_mode: {hash_mode!r}"
        )


def validate_manifest(doc: Any, *, expected_module: str | None = None) -> dict[str, Any]:
    """Strictly validate a parsed correction manifest (fail-closed)."""
    if not isinstance(doc, dict):
        raise CorrectionRegistryError("Correction manifest root must be a JSON object")

    version = doc.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise CorrectionRegistryError(
            f"Unsupported correction manifest schema_version: {version!r} (expected {SCHEMA_VERSION})"
        )

    module = _validate_module_name(doc.get("module"))
    if expected_module is not None and module != expected_module:
        raise CorrectionRegistryError(
            f"Manifest module {module!r} does not match expected module {expected_module!r}"
        )

    updated_at = doc.get("updated_at_cst")
    if not isinstance(updated_at, str) or not updated_at.strip():
        raise CorrectionRegistryError("Manifest updated_at_cst must be a timezone-aware ISO-8601 string")
    try:
        parse_iso_aware(updated_at)
    except ValueError as exc:
        raise CorrectionRegistryError(f"Invalid updated_at_cst {updated_at!r}: {exc}") from exc

    entries = doc.get("entries")
    if not isinstance(entries, list) or not entries:
        raise CorrectionRegistryError("Manifest entries must be a non-empty list")
    seen_ids: set[str] = set()
    for idx, entry in enumerate(entries):
        _validate_entry(entry, idx=idx, seen_ids=seen_ids)

    payload = doc.get("payload")
    if not isinstance(payload, dict) or not payload:
        raise CorrectionRegistryError("Manifest payload must be a non-empty JSON object")

    checksum = doc.get("checksum_sha256")
    if not isinstance(checksum, str) or not _SHA256_HEX_RE.fullmatch(checksum):
        raise CorrectionRegistryError(f"Manifest checksum_sha256 must be 64-hex lowercase, got {checksum!r}")
    expected_checksum = compute_manifest_checksum(doc)
    if checksum != expected_checksum:
        raise CorrectionRegistryError(
            f"Manifest checksum_sha256 mismatch for {module}: expected {expected_checksum}, got {checksum}"
        )
    return doc


def _read_bounded_bytes(path: Path, *, max_bytes: int, label: str) -> bytes:
    try:
        with path.open("rb") as fh:
            data = fh.read(max_bytes + 1)
    except OSError as exc:
        raise CorrectionRegistryError(f"Failed to read {label}: {exc}") from exc
    if len(data) > max_bytes:
        raise CorrectionRegistryError(f"{label} exceeds {max_bytes} byte limit")
    return data


def _verify_target_binding(root: Path, entry: Mapping[str, Any]) -> bool:
    """Verify one manifest entry against disk. Returns True if a live file was checked, False if synthetic."""
    if entry.get("synthetic_pattern") is True:
        return False

    rel_path = str(entry["target_path"])
    expected_sha = str(entry["target_source_sha256"])
    hash_mode = str(entry.get("hash_mode", "raw_bytes"))

    target = _resolve_safe_path(root, rel_path)
    used_gzip_fallback = False

    if not target.is_file():
        if not target.exists() and rel_path.endswith(".json"):
            gz_rel = rel_path + ".gz"
            gz_target = _resolve_safe_path(root, gz_rel)
            if gz_target.is_file():
                target = gz_target
                used_gzip_fallback = True
            else:
                raise CorrectionRegistryError(f"Missing bound target file: {rel_path}")
        else:
            raise CorrectionRegistryError(f"Missing bound target file: {rel_path}")

    disk_bytes = _read_bounded_bytes(target, max_bytes=MAX_TARGET_BYTES, label=rel_path)

    if hash_mode == "decompressed_bytes" or used_gzip_fallback:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(disk_bytes), mode="rb") as gzf:
                content_bytes = gzf.read(MAX_TARGET_BYTES + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise CorrectionRegistryError(f"Corrupt gzip bound target {rel_path}: {exc}") from exc
        if len(content_bytes) > MAX_TARGET_BYTES:
            raise CorrectionRegistryError(
                f"Decompressed bound target {rel_path} exceeds {MAX_TARGET_BYTES} byte limit"
            )
    else:
        content_bytes = disk_bytes

    actual_sha = sha256_bytes(content_bytes)
    if actual_sha != expected_sha:
        raise CorrectionRegistryError(
            f"target_source_sha256 mismatch for {rel_path}: expected {expected_sha}, got {actual_sha}"
        )
    return True


@lru_cache(maxsize=32)
def _load_validated_manifest_cached(
    root_str: str,
    module_name: str,
    mtime_ns: int,
    size: int,
) -> dict[str, Any]:
    del mtime_ns, size
    root = Path(root_str)
    manifest_path = _resolve_safe_path(root, CORRECTIONS_DIR / f"{module_name}.json")
    raw = _read_bounded_bytes(manifest_path, max_bytes=MAX_MANIFEST_BYTES, label=f"{module_name}.json")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorrectionRegistryError(f"Failed to parse {module_name}.json: {exc}") from exc
    return validate_manifest(doc, expected_module=module_name)


def clear_cache() -> None:
    """Clear the internal manifest cache."""
    _load_validated_manifest_cached.cache_clear()


def load_correction_manifest(
    module_name: str,
    *,
    repo_root: Path | str | None = None,
    verify_targets: bool = False,
) -> dict[str, Any]:
    """Load and strictly validate `equity/state/corrections/<module_name>.json`.

    Always returns a deep copy so callers cannot mutate the cached manifest.
    """
    clean_module = _validate_module_name(module_name)
    root = _resolve_repo_root(repo_root)
    manifest_path = _resolve_safe_path(root, CORRECTIONS_DIR / f"{clean_module}.json")
    if not manifest_path.is_file():
        raise CorrectionRegistryError(f"Missing correction manifest: {CORRECTIONS_DIR / f'{clean_module}.json'}")
    stat = manifest_path.stat()
    doc = _load_validated_manifest_cached(str(root), clean_module, stat.st_mtime_ns, stat.st_size)
    if verify_targets:
        for entry in doc["entries"]:
            _verify_target_binding(root, entry)
    return copy.deepcopy(doc)


def verify_all_corrections(
    repo_root: Path | str | None = None,
    *,
    modules: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Verify all registered correction manifests and every bound target_source_sha256 on disk."""
    errors: list[str] = []
    module_reports: dict[str, dict[str, Any]] = {}
    verified_targets = 0
    synthetic_entries = 0

    try:
        root = _resolve_repo_root(repo_root)
    except CorrectionRegistryError as exc:
        return {
            "ok": False,
            "verified_modules": [],
            "verified_targets": 0,
            "synthetic_entries": 0,
            "modules": {},
            "errors": [str(exc)],
        }

    target_modules: list[str] = list(REGISTERED_MODULES if modules is None else modules)
    try:
        corr_dir = _resolve_safe_path(root, CORRECTIONS_DIR)
    except CorrectionRegistryError as exc:
        return {
            "ok": False,
            "verified_modules": [],
            "verified_targets": 0,
            "synthetic_entries": 0,
            "modules": {},
            "errors": [str(exc)],
        }

    if modules is None and corr_dir.is_dir():
        for extra in sorted(corr_dir.iterdir()):
            if extra.is_symlink():
                errors.append(f"Refusing symlink inside {CORRECTIONS_DIR}: {extra.name}")
                continue
            if extra.suffix == ".json" and extra.stem not in target_modules:
                target_modules.append(extra.stem)

    verified_modules: list[str] = []
    for module_name in target_modules:
        mod_errors: list[str] = []
        mod_targets = 0
        mod_synthetic = 0
        try:
            doc = load_correction_manifest(module_name, repo_root=root, verify_targets=False)
        except CorrectionRegistryError as exc:
            msg = f"[{module_name}] {exc}"
            errors.append(msg)
            module_reports[module_name] = {
                "ok": False,
                "verified_targets": 0,
                "synthetic_entries": 0,
                "errors": [str(exc)],
            }
            continue

        for entry in doc["entries"]:
            try:
                if _verify_target_binding(root, entry):
                    mod_targets += 1
                else:
                    mod_synthetic += 1
            except CorrectionRegistryError as exc:
                mod_errors.append(f"[{module_name}:{entry['id']}] {exc}")

        verified_targets += mod_targets
        synthetic_entries += mod_synthetic
        if mod_errors:
            errors.extend(mod_errors)
        else:
            verified_modules.append(module_name)
        module_reports[module_name] = {
            "ok": not mod_errors,
            "verified_targets": mod_targets,
            "synthetic_entries": mod_synthetic,
            "errors": mod_errors,
        }

    return {
        "ok": not errors,
        "verified_modules": verified_modules,
        "verified_targets": verified_targets,
        "synthetic_entries": synthetic_entries,
        "modules": module_reports,
        "errors": errors,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify declarative correction manifests and target_source_sha256 bindings."
    )
    parser.add_argument("--verify", action="store_true", help="Verify all correction manifests against disk.")
    parser.add_argument("--repo-root", type=Path, default=None, help="Repository root override.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary output.")
    args = parser.parse_args(argv)

    if not args.verify:
        parser.print_help()
        return 2

    report = verify_all_corrections(args.repo_root)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    elif report["ok"]:
        print(
            f"OK: verified {len(report['verified_modules'])} correction manifests, "
            f"{report['verified_targets']} bound targets, "
            f"{report['synthetic_entries']} synthetic/template rules."
        )
    else:
        print(
            f"FAIL: correction registry verification failed with {len(report['errors'])} error(s):",
            file=sys.stderr,
        )
        for err in report["errors"]:
            print(f"  - {err}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Version selection for market files evaluated at an edition cutoff."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from .observations import filter_shard_document_at_cutoff, shard_available_for_cutoff
from .time_cst import parse_edition_id, parse_iso_aware


def select_known_shard(
    repo: Path, relative_path: str, current: dict[str, Any], current_sha256: str, cutoff: str | None,
    *, frozen_input: dict[str, Any] | None = None, frozen_key: str | None = None,
    expected_edition_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Prefer a bounded active shard, then verify the newest eligible archive version."""
    target = Path(relative_path)
    if target.parent != Path("equity/state/klines") or target.suffix != ".json":
        raise ValueError("Invalid market shard path")
    public_path = f"assets/klines/{target.name}"

    def candidate(document, checksum, source, received_at, stop):
        generated_at = document.get("generated_at_cst")
        try:
            generated = parse_iso_aware(generated_at)
            received = parse_iso_aware(received_at)
        except (AttributeError, TypeError, ValueError):
            return None
        if generated <= received <= stop and document.get("series"):
            return received, document, {
                "status": source, "edition": document.get("edition_id"),
                "generated_at_cst": generated_at, "known_at": received_at, "sha256": checksum,
            }
        return None

    try:
        stop = parse_iso_aware(cutoff)
    except (AttributeError, TypeError, ValueError):
        return {}, {"status": "unavailable"}
    available = candidate(current, current_sha256, "current_file", current.get("generated_at_cst"), stop)
    if available:
        return filter_shard_document_at_cutoff(available[1], stop), available[2]
    if (
        isinstance(current, dict)
        and current.get("series")
        and shard_available_for_cutoff(
            stop,
            edition_id=current.get("edition_id"),
            generated_at=current.get("generated_at_cst"),
            expected_edition_id=expected_edition_id,
        )
    ):
        bounded = filter_shard_document_at_cutoff(current, stop)
        return bounded, {
            "status": "current_file",
            "edition": current.get("edition_id"),
            "generated_at_cst": current.get("generated_at_cst"),
            "known_at": stop.isoformat(),
            "sha256": current_sha256,
        }

    alternatives = []
    if frozen_input and frozen_key and frozen_input["inputs"].get(frozen_key):
        archived = candidate(
            frozen_input["inputs"][frozen_key], frozen_input["source_sha256"][frozen_key],
            "frozen_input", frozen_input["captured_at"], stop,
        )
        if archived:
            alternatives.append(archived)

    snapshot_root = repo / "research/snapshots"
    for folder in snapshot_root.iterdir() if snapshot_root.is_dir() else ():
        manifest_path = folder / "snapshot.json"
        try:
            manifest = json.loads(manifest_path.read_bytes())
            edition = manifest["edition"]
            parse_edition_id(edition)
            witness_path = repo / "research/source-archive" / edition / "manifest.json"
            witness = json.loads(witness_path.read_bytes())
            if witness["edition"] != edition or parse_iso_aware(witness["archived_at_cst"]) > stop:
                continue
            shard_path = manifest_path.parent / public_path
            raw = shard_path.read_bytes()
            checksum = sha256(raw).hexdigest()
            if checksum != manifest["files"][public_path] or checksum != witness["files"][relative_path]["sha256"]:
                continue
            document = json.loads(raw)
            if document.get("edition_id") != edition:
                continue
            archived = candidate(document, checksum, "published_archive", witness["archived_at_cst"], stop)
            if archived:
                archived[2]["paths"] = [
                    path.relative_to(repo).as_posix() for path in (manifest_path, witness_path, shard_path)
                ]
                alternatives.append(archived)
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            continue
    if alternatives:
        _, chosen_doc, chosen_evidence = max(alternatives, key=lambda item: item[0])
        return filter_shard_document_at_cutoff(chosen_doc, stop), chosen_evidence
    return {}, {"status": "unavailable"}

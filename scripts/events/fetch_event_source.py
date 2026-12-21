"""Zero-friction Step 2 CAS fetcher for event primary sources (100% stdlib).

Fetches a direct public HTTPS primary source via `gir_core.http_transport.fetch_with_receipt()`,
persists a deterministic `.json.gz` (`mtime=0`) CAS envelope into
`equity/state/event_sources/<sha[:2]>/<sha>.json.gz`, extracts a visible text preview,
and prints a ready-to-use `source_accession_sha256` JSON scaffold.
"""

from __future__ import annotations

import argparse
from base64 import b64encode
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable

if __package__ and "." in __package__:
    from ..gir_core.cas import write_cas_json
    from ..gir_core.http_transport import fetch_with_receipt
    from ..gir_core.json_io import canonical_bytes, sha256_bytes
    from ..source_links import is_https_source
    from .verify_event_claims import (
        EVENT_SOURCES_REL_DIR,
        MAX_SOURCE_BYTES,
        REPO_ROOT,
        extract_source_text,
        is_trusted_primary_domain,
    )
else:
    _SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)
    from events.verify_event_claims import (
        EVENT_SOURCES_REL_DIR,
        MAX_SOURCE_BYTES,
        REPO_ROOT,
        extract_source_text,
        is_trusted_primary_domain,
    )
    from gir_core.cas import write_cas_json
    from gir_core.http_transport import fetch_with_receipt
    from gir_core.json_io import canonical_bytes, sha256_bytes
    from source_links import is_https_source


ALLOWED_MEDIA: frozenset[str] = frozenset({"auto", "html", "text", "pdf"})
_HTML_HEAD_RE = re.compile(
    r"^(?:<!doctype\s+html|<html\b|<head\b|<body\b|<main\b|<article\b|<section\b|<div\b|<p\b|<h[1-6]\b|<table\b)",
    re.IGNORECASE,
)


def _detect_media(raw: bytes, requested: str) -> str:
    mode = str(requested or "auto").strip().lower()
    if mode not in ALLOWED_MEDIA:
        raise ValueError(f"Unsupported media type {requested!r} (allowed: {sorted(ALLOWED_MEDIA)}).")
    if mode == "pdf":
        if not raw.startswith(b"%PDF-"):
            raise ValueError("Declared media='pdf' but fetched bytes do not start with %PDF-.")
        return "pdf"
    if mode in ("html", "text"):
        return mode
    if raw.startswith(b"%PDF-"):
        return "pdf"
    head = raw[:2048].decode("utf-8-sig", errors="replace").lstrip()
    if _HTML_HEAD_RE.match(head):
        return "html"
    return "text"


def _ensure_no_symlinks(repo_root: Path, target: Path) -> None:
    root_resolved = repo_root.resolve()
    rel = target.relative_to(repo_root)
    cur = repo_root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing symlink path in CAS tree: {cur}")
    if target.parent.exists() and not target.parent.resolve().is_relative_to(root_resolved):
        raise ValueError(f"CAS target escapes repo_root: {target}")


def _write_atomic_cas(target: Path, disk_bytes: bytes) -> bool:
    """Write deterministic gzip CAS bytes atomically; idempotent if identical bytes already exist."""
    if target.is_symlink():
        raise ValueError(f"Refusing to write to symlink CAS target: {target}")
    if target.exists():
        existing = target.read_bytes()
        if existing == disk_bytes:
            return False
        raise ValueError(f"Refusing to overwrite existing CAS object with differing bytes: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=".tmp_evsrc_",
            suffix=".json.gz",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(disk_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        try:
            os.link(tmp_path, target)
        except FileExistsError:
            if target.read_bytes() == disk_bytes:
                return False
            raise ValueError(f"Refusing to overwrite existing CAS object: {target}") from None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return True


def fetch_event_source(
    url: str,
    *,
    repo_root: Path | None = None,
    media: str = "auto",
    stage_only: bool = False,
    timeout: float | int = 15,
    preview_chars: int = 400,
    referer: str | None = None,
    headers: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    reader: Callable[..., bytes] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Fetch a direct public HTTPS source, archive into sharded `.json.gz` CAS, and return a claim scaffold."""
    cleaned_url = url.strip() if isinstance(url, str) else ""
    if not is_https_source(cleaned_url, published_source=True, direct=True):
        raise ValueError(f"URL must be a direct public HTTPS document source: {url!r}")

    req_headers: dict[str, str] = dict(headers) if headers else {}
    if referer is not None and str(referer).strip():
        cleaned_ref = str(referer).strip()
        if not is_https_source(cleaned_ref, published_source=True, direct=False):
            raise ValueError(f"Referer must be a public HTTPS origin/URL: {referer!r}")
        req_headers.setdefault("Referer", cleaned_ref)

    try:
        raw, receipt = fetch_with_receipt(
            cleaned_url,
            headers=req_headers or None,
            timeout=timeout,
            max_bytes=MAX_SOURCE_BYTES,
            follow_redirects=False,
            pin_public_ip=True,
            opener=opener,
            reader=reader,
            now_fn=now_fn,
        )
    except ValueError as exc:
        msg = str(exc)
        if "198.18." in msg or "198.19." in msg:
            raise ValueError(
                f"{msg} (Detected RFC 2544 Fake-IP transparent proxy DNS 198.18.0.0/15; "
                "configure an explicit HTTPS_PROXY/ALL_PROXY or bypass Fake-IP DNS for official domains.)"
            ) from exc
        raise
    if not raw or len(raw) > MAX_SOURCE_BYTES:
        raise ValueError(f"Fetched source bytes empty or exceed {MAX_SOURCE_BYTES} byte limit.")

    resolved_media = _detect_media(raw, media)
    visible_text = extract_source_text(raw, media=resolved_media)
    preview = visible_text[: max(0, int(preview_chars))]

    receipt_dict: dict[str, Any] = {
        "url": receipt.url,
        "received_at": receipt.received_at,
        "source_sha256": receipt.source_sha256,
        "byte_length": receipt.byte_length,
    }
    packet: dict[str, Any] = {
        "schema_version": 2,
        "receipt": receipt_dict,
        "media": resolved_media,
        "body_b64": b64encode(raw).decode("ascii"),
    }

    root = (repo_root or REPO_ROOT).resolve()
    packet_sha = sha256_bytes(canonical_bytes(packet))
    shard_dir = root / EVENT_SOURCES_REL_DIR / packet_sha[:2]
    digest, target_path, disk_bytes = write_cas_json(shard_dir, packet, compress=True)
    assert digest == packet_sha

    _ensure_no_symlinks(root, target_path)
    written = False
    if not stage_only:
        written = _write_atomic_cas(target_path, disk_bytes)

    rel_path = (EVENT_SOURCES_REL_DIR / packet_sha[:2] / f"{packet_sha}.json.gz").as_posix()
    trusted_l1 = is_trusted_primary_domain(cleaned_url)
    scaffold: dict[str, Any] = {
        "claim_id": "<event-slug-YYYYMMDD>",
        "published_at_cst": receipt.received_at,
        "received_at": receipt.received_at,
        "source_tier": "L1" if trusted_l1 else "L2_hint",
        "source_url": receipt.url,
        "source_accession_sha256": receipt.source_sha256,
        "receipt_sha256": packet_sha,
        "verbatim_excerpt": preview[:160],
        "summary_zh": "<读者向中文摘要（勿与外文原字节逐字比对）>",
        "affected_assets": ["<asset-or-market-id>"],
        "mechanism_tag": "<monetary_policy|fiscal_tax|earnings_guidance|capital_return_buyback|dilution_offering|regulatory_index_rebalance|supply_shock_geopolitical|liquidity_flow|credit_default_risk>",
        "direction": "vol_only" if not trusted_l1 else "<bullish|bearish|vol_only|neutral>",
        "falsification_rule": "<明确可证伪条件>",
    }

    return {
        "schema_version": 2,
        "url": receipt.url,
        "media": resolved_media,
        "trusted_l1_domain": trusted_l1,
        "packet_sha256": packet_sha,
        "source_sha256": receipt.source_sha256,
        "byte_length": receipt.byte_length,
        "compressed_bytes": len(disk_bytes),
        "rel_path": rel_path,
        "stage_only": bool(stage_only),
        "written": written,
        "receipt": receipt_dict,
        "text_preview": preview,
        "scaffold": scaffold,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Direct public HTTPS URL of the primary event source.")
    parser.add_argument(
        "--media",
        default="auto",
        choices=sorted(ALLOWED_MEDIA),
        help="Source media type (default: auto).",
    )
    parser.add_argument(
        "--stage-only",
        action="store_true",
        help="Validate and print scaffold without writing the .json.gz CAS file to disk.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (defaults to current monorepo).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="HTTP fetch timeout in seconds (default: 15).",
    )
    parser.add_argument(
        "--preview-chars",
        type=int,
        default=400,
        help="Maximum visible text preview characters (default: 400).",
    )
    parser.add_argument(
        "--referer",
        default=None,
        help="Optional public HTTPS Referer header required by official exchange APIs.",
    )
    args = parser.parse_args(argv)
    try:
        result = fetch_event_source(
            args.url,
            repo_root=args.repo_root,
            media=args.media,
            stage_only=args.stage_only,
            timeout=args.timeout,
            preview_chars=args.preview_chars,
            referer=args.referer,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

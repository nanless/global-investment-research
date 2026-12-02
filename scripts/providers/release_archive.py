"""Collect and verify dated extracts of institutional releases using their original HTML bytes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re

if not __package__ or "." not in __package__:
    import sys
    if not __package__:
        # Direct execution otherwise makes providers/http.py shadow stdlib http.client.
        sys.path[0] = str(Path(__file__).resolve().parents[1])
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gir_core.cas import compress_json_gz
    from gir_core.json_io import canonical_bytes
    from gir_core.time_cst import parse_iso_aware
    from providers.http import fetch_bytes
    from state_transaction import install_locked, state_write_lock
else:
    from ..gir_core.cas import compress_json_gz
    from ..gir_core.json_io import canonical_bytes
    from ..gir_core.time_cst import parse_iso_aware
    from ..state_transaction import install_locked, state_write_lock
    from .http import fetch_bytes


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def html_text(raw):
    parser = _Text()
    parser.feed(raw)
    return " ".join(" ".join(parser.parts).split())


def raw_path(folder, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid source digest")
    return folder / "raw" / (digest + ".html.gz")


def _receipt_plausible(received, observation):
    stamp = parse_iso_aware(received)
    bound = parse_iso_aware(observation["public_by"])
    if observation.get("precision") == "day":
        # A witnessed copy on the issue day proves earlier availability than our end-of-day bound.
        return stamp.astimezone(bound.tzinfo).date().isoformat() >= observation["published_date"]
    return stamp >= bound


def verify_records(root, store, sources, extract, fields):
    period_key, stage_key = fields
    folder = Path(root) / store
    document = json.loads((folder / "releases.json").read_bytes())
    if document.get("schema_version") != 1 or not isinstance(document.get("records"), list):
        raise ValueError("Unknown release manifest version")
    keys = set()
    for row in document["records"]:
        period, stage = row[period_key], row[stage_key]
        if row["source_url"] != sources[period][stage]:
            raise ValueError("Unknown release source")
        digest = row["source_sha256"]
        identity = (period, stage, digest)
        if identity in keys:
            raise ValueError("Repeated source version")
        keys.add(identity)
        raw = gzip.decompress(raw_path(folder, digest).read_bytes())
        if sha256(raw).hexdigest() != digest or extract(raw, period, stage) != row["observation"]:
            raise ValueError("Source bytes or extracted observation have changed")
        if not _receipt_plausible(row["received_at"], row["observation"]):
            raise ValueError("Recovered copy predates the declared release")
    expected = {(period, stage) for period, stages in sources.items() for stage in stages}
    if {(p, s) for p, s, _ in keys} != expected:
        raise ValueError("Incomplete release coverage")
    return document


def capture_records(root, store, sources, extract, fields, fetch=fetch_bytes):
    period_key, stage_key = fields
    folder = Path(root) / store
    targets = [(q, k, url) for q, stages in sources.items() for k, url in stages.items()]

    def get(target):
        q, k, url = target
        raw, receipt = fetch(url, timeout=18)
        obs = extract(raw, q, k)
        if sha256(raw).hexdigest() != receipt.source_sha256 or not _receipt_plausible(receipt.received_at, obs):
            raise ValueError(f"Inconsistent retrieval receipt for {q} {k}")
        return {period_key: q, stage_key: k, "source_url": url, "received_at": receipt.received_at,
                "source_sha256": receipt.source_sha256, "observation": obs}, raw

    with ThreadPoolExecutor(max_workers=3) as pool:
        recovered = list(pool.map(get, targets))
    with state_write_lock(root):
        doc = verify_records(root, store, sources, extract, fields) if (folder / "releases.json").exists() else {"schema_version": 1, "records": []}
        known = {(r[period_key], r[stage_key], r["source_sha256"]) for r in doc["records"]}
        writes = []
        for row, raw in recovered:
            identity = row[period_key], row[stage_key], row["source_sha256"]
            if identity not in known:
                known.add(identity)
                doc["records"].append(row)
                writes.append((raw_path(folder, row["source_sha256"]), compress_json_gz(raw)))
        if writes:
            doc["records"].sort(key=lambda row: (row[period_key], row["observation"]["public_by"], row["received_at"]))
            writes.append((folder / "releases.json", canonical_bytes(doc)))
            install_locked(root, writes)
        return doc

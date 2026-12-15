"""Same-user, same-host publication coordination across independent Git clones.

An origin-scoped lock serializes opening/closing a run, never a network call.
The private reservation identifies the owning Git directory by hash. The
durable completion log has no path, run token, environment, or free text.
"""

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import uuid4


def location(repository):
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if not base.is_absolute():
        raise ValueError("XDG_STATE_HOME must be absolute")
    key = sha256(repository.casefold().encode()).hexdigest()
    return base / "global-investment-research" / "publications" / key


def owner(common):
    return sha256(os.fsencode(common.resolve())).hexdigest()


def _save(folder, name, record):
    tmp = folder / (".pending-" + uuid4().hex)
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(record, f, sort_keys=True, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, folder / name)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def locked(folder):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
        os.fsync(fd)
    finally:
        os.close(fd)


def check(folder, common, edition):
    if (folder / (edition + ".json")).exists():
        raise ValueError(f"{edition} already completed on this host. Use a new revision.")
    lease = folder / "active.json"
    if lease.exists():
        active = json.loads(lease.read_bytes())
        if active["owner"] != owner(common):
            raise ValueError(f"{active['edition']} is reserved by another clone. Recover it in that clone first.")


def reserve(folder, common, edition):
    check(folder, common, edition)
    _save(folder, "active.json", {"edition": edition, "owner": owner(common)})


def check_receipt(folder, receipt):
    target = folder / (receipt["edition"] + ".json")
    if target.exists():
        existing = json.loads(target.read_bytes())
        if any(existing[k] != receipt[k] for k in ("edition", "repository", "pushed_sha", "deployed_sha")):
            raise ValueError("Conflicting completed publication for this edition.")
        if (existing.get("pages_manifest_sha256") and receipt.get("pages_manifest_sha256")
                and existing["pages_manifest_sha256"] != receipt["pages_manifest_sha256"]):
            raise ValueError("Conflicting Pages manifest digest.")
        return not existing.get("pages_manifest_sha256") and bool(receipt.get("pages_manifest_sha256"))
    return True


def store_receipt(folder, receipt):
    if check_receipt(folder, receipt):
        _save(folder, receipt["edition"] + ".json", receipt)


def finish(folder, common, edition, receipt=None):
    with locked(folder):
        lease = folder / "active.json"
        if receipt is not None:
            store_receipt(folder, receipt)
        if lease.exists() and json.loads(lease.read_bytes()) == {"edition": edition, "owner": owner(common)}:
            lease.unlink()


def proof(row, manifest_digest=None):
    if not re.fullmatch(r"[a-f0-9]{40}", row["sha"]) or not re.fullmatch(r"[a-f0-9]{40}", row["deployed_sha"]):
        raise ValueError("Bad completion commit")
    if manifest_digest is not None and not re.fullmatch(r"[a-f0-9]{64}", manifest_digest):
        raise ValueError("Bad completion manifest digest")
    return {"version": 1, "edition": row["edition"], "repository": row["repository"].casefold(),
            "pushed_sha": row["sha"], "deployed_sha": row["deployed_sha"],
            "completed_at": row["updated"], "pages_manifest_sha256": manifest_digest}

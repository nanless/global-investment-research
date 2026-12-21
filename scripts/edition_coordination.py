"""Same-user, same-host publication coordination across independent Git clones.

An origin-scoped lock serializes opening/closing a run, never a network call.
The private reservation identifies the owning Git directory by hash. The
durable completion log has no path, run token, environment, or free text.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import uuid4

if __package__:
    from .gir_core.time_cst import EDITION_ID_RE
else:
    from gir_core.time_cst import EDITION_ID_RE

ACTIVE_LEASE_VERSION = 2
DEFAULT_LEASE_TTL_SECONDS = 7200


def _validate_edition_id(edition: object) -> str:
    if not isinstance(edition, str) or EDITION_ID_RE.fullmatch(edition) is None:
        raise ValueError(f"Invalid edition_id for coordination: {edition!r}")
    return edition


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now.astimezone(timezone.utc) if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return _utc_now(dt).isoformat(timespec="seconds")


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _is_lease_expired(active: dict, *, now: datetime | None = None) -> bool:
    expires = _parse_iso_utc(active.get("expires_at"))
    if expires is None:
        return False
    return _utc_now(now) > expires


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


def check(folder, common, edition, *, allow_reclaim_stale=False, now=None):
    _validate_edition_id(edition)
    if (folder / (edition + ".json")).exists():
        raise ValueError(f"{edition} already completed on this host. Use a new revision.")
    lease = folder / "active.json"
    if lease.exists():
        active = json.loads(lease.read_bytes())
        if active.get("owner") != owner(common):
            if allow_reclaim_stale and _is_lease_expired(active, now=now) and not active.get("push_started"):
                return
            raise ValueError(f"{active['edition']} is reserved by another clone. Recover it in that clone first.")


def _build_lease(
    edition,
    owner_hash,
    *,
    phase="research",
    push_started=False,
    ttl_seconds=DEFAULT_LEASE_TTL_SECONDS,
    fencing_token=None,
    acquired_at=None,
    now=None,
):
    if ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive")
    now_dt = _utc_now(now)
    now_iso = _iso_utc(now_dt)
    return {
        "version": ACTIVE_LEASE_VERSION,
        "edition": edition,
        "owner": owner_hash,
        "fencing_token": fencing_token or uuid4().hex,
        "acquired_at": acquired_at or now_iso,
        "heartbeat_at": now_iso,
        "expires_at": _iso_utc(now_dt + timedelta(seconds=ttl_seconds)),
        "phase": phase or "research",
        "push_started": bool(push_started),
    }


def reserve(
    folder,
    common,
    edition,
    *,
    phase="research",
    push_started=False,
    ttl_seconds=DEFAULT_LEASE_TTL_SECONDS,
    allow_reclaim_stale=False,
    now=None,
):
    check(folder, common, edition, allow_reclaim_stale=allow_reclaim_stale, now=now)
    me = owner(common)
    lease = folder / "active.json"
    fencing_token = None
    acquired_at = None
    eff_push_started = bool(push_started)
    if lease.exists():
        existing = json.loads(lease.read_bytes())
        if existing.get("owner") == me and existing.get("edition") == edition:
            fencing_token = existing.get("fencing_token")
            acquired_at = existing.get("acquired_at")
            eff_push_started = bool(existing.get("push_started")) or eff_push_started
    record = _build_lease(
        edition,
        me,
        phase=phase,
        push_started=eff_push_started,
        ttl_seconds=ttl_seconds,
        fencing_token=fencing_token,
        acquired_at=acquired_at,
        now=now,
    )
    _save(folder, "active.json", record)
    return record


def heartbeat(
    folder,
    common,
    edition,
    *,
    phase=None,
    push_started=None,
    ttl_seconds=DEFAULT_LEASE_TTL_SECONDS,
    expected_fencing_token=None,
    allow_adopt_legacy=False,
    now=None,
):
    _validate_edition_id(edition)
    with locked(folder):
        if (folder / (edition + ".json")).exists():
            raise ValueError(f"{edition} already completed on this host. Use a new revision.")
        me = owner(common)
        lease = folder / "active.json"
        if not lease.exists():
            if allow_adopt_legacy and expected_fencing_token is None:
                return reserve(
                    folder,
                    common,
                    edition,
                    phase=phase or "research",
                    push_started=bool(push_started),
                    ttl_seconds=ttl_seconds,
                    now=now,
                )
            raise ValueError(
                f"Active coordination lease for {edition} is missing or was released; refusing to resurrect stale lease."
            )
        active = json.loads(lease.read_bytes())
        if active.get("owner") != me:
            raise ValueError(f"{active['edition']} is reserved by another clone. Recover it in that clone first.")
        if active.get("edition") != edition:
            raise ValueError(f"{active['edition']} is active in this clone, not {edition}.")
        if expected_fencing_token is not None and active.get("fencing_token") != expected_fencing_token:
            raise ValueError(
                f"Coordination lease fencing token mismatch for {edition}; lease was superseded."
            )
        eff_phase = phase if phase is not None else (active.get("phase") or "research")
        eff_push = bool(active.get("push_started", False))
        if push_started is not None:
            eff_push = eff_push or bool(push_started)
        record = _build_lease(
            edition,
            me,
            phase=eff_phase,
            push_started=eff_push,
            ttl_seconds=ttl_seconds,
            fencing_token=active.get("fencing_token"),
            acquired_at=active.get("acquired_at"),
            now=now,
        )
        _save(folder, "active.json", record)
        return record


def check_receipt(folder, receipt):
    if not isinstance(receipt, dict):
        raise ValueError("Invalid receipt payload for coordination.")
    edition = _validate_edition_id(receipt.get("edition"))
    target = folder / (edition + ".json")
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
    if not isinstance(receipt, dict):
        raise ValueError("Invalid receipt payload for coordination.")
    edition = _validate_edition_id(receipt.get("edition"))
    if check_receipt(folder, receipt):
        _save(folder, edition + ".json", receipt)


def finish(folder, common, edition, receipt=None, *, expected_fencing_token=None):
    _validate_edition_id(edition)
    if receipt is not None:
        if not isinstance(receipt, dict):
            raise ValueError("Invalid receipt payload for coordination.")
        receipt_edition = _validate_edition_id(receipt.get("edition"))
        if receipt_edition != edition:
            raise ValueError(f"Receipt edition {receipt_edition!r} does not match finish edition {edition!r}.")
    with locked(folder):
        lease = folder / "active.json"
        if receipt is not None:
            store_receipt(folder, receipt)
        if lease.exists():
            active = json.loads(lease.read_bytes())
            if (
                active.get("edition") == edition
                and active.get("owner") == owner(common)
                and (expected_fencing_token is None or active.get("fencing_token") == expected_fencing_token)
            ):
                lease.unlink()


def proof(row, manifest_digest=None):
    _validate_edition_id(row["edition"])
    if not re.fullmatch(r"[a-f0-9]{40}", row["sha"]) or not re.fullmatch(r"[a-f0-9]{40}", row["deployed_sha"]):
        raise ValueError("Bad completion commit")
    if manifest_digest is not None and not re.fullmatch(r"[a-f0-9]{64}", manifest_digest):
        raise ValueError("Bad completion manifest digest")
    return {"version": 1, "edition": row["edition"], "repository": row["repository"].casefold(),
            "pushed_sha": row["sha"], "deployed_sha": row["deployed_sha"],
            "completed_at": row["updated"], "pages_manifest_sha256": manifest_digest}

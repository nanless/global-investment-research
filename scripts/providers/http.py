"""Unified zero-dependency HTTP transport with per-host pacing, macOS TLS & secret redaction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from threading import Lock
import time
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request

try:
    from .. import research_http
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research_http

PRICE_BASIS_VALUES: frozenset[str] = frozenset({"qfq", "adj", "raw", "yield", "index", "spread"})

DEFAULT_UA = "GlobalInvestmentResearch/2.0"
DEFAULT_SEC_UA = "GlobalInvestmentResearch/2.0 (nanless@users.noreply.github.com)"

_SECRET_QUERY_RE = re.compile(
    r"([?&](?:api_key|apikey|token|key)=)(?!DEMO_KEY(?:&|$))[^&]+", re.IGNORECASE
)


def redact_url_secrets(url: str) -> str:
    """Strip sensitive query-string API keys before persisting any receipt."""
    return _SECRET_QUERY_RE.sub(r"\1REDACTED", url)


class HostRateLimiter:
    """Thread-safe minimum interval pacer per destination host."""

    def __init__(self, default_interval_s: float = 0.0) -> None:
        self._default_interval = default_interval_s
        self._host_intervals: dict[str, float] = {
            "data.sec.gov": 0.25,
            "www.sec.gov": 0.25,
            "api.stlouisfed.org": 0.20,
            "fred.stlouisfed.org": 0.20,
            "api.fiscaldata.treasury.gov": 0.15,
            "query1.finance.yahoo.com": 0.35,
            "qt.gtimg.cn": 0.15,
        }
        self._lock = Lock()
        self._next_allowed: dict[str, float] = {}

    def wait(self, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        interval = self._host_intervals.get(host, self._default_interval)
        if interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            target = self._next_allowed.get(host, now)
            sleep_for = target - now
            self._next_allowed[host] = max(now, target) + interval
        if sleep_for > 0:
            time.sleep(sleep_for)


_LIMITER = HostRateLimiter()


@dataclass(frozen=True)
class FetchReceipt:
    url: str
    received_at: str
    source_sha256: str
    byte_length: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "received_at": self.received_at,
            "source_sha256": self.source_sha256,
            "byte_length": self.byte_length,
        }


def build_headers(url: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    host = (urlparse(url).hostname or "").lower()
    headers: dict[str, str] = {"User-Agent": DEFAULT_UA}
    if host.endswith("sec.gov"):
        headers["User-Agent"] = os.getenv("GIR_SEC_USER_AGENT", DEFAULT_SEC_UA)
        headers["From"] = "nanless@users.noreply.github.com"
    elif host == "api.github.com":
        headers["Accept"] = "application/vnd.github+json"
        token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    return headers


def fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    retries: int = 2,
) -> tuple[bytes, FetchReceipt]:
    """Fetch raw bytes via macOS-safe verified transport and return (payload, receipt)."""
    req = Request(url, headers=build_headers(url, headers))
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        _LIMITER.wait(url)
        try:
            body = research_http.read(req, timeout=timeout)
            received_at = datetime.now(timezone.utc).isoformat()
            receipt = FetchReceipt(
                url=redact_url_secrets(url),
                received_at=received_at,
                source_sha256=sha256(body).hexdigest(),
                byte_length=len(body),
            )
            return body, receipt
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def fetch_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    retries: int = 2,
) -> tuple[Any, FetchReceipt]:
    raw, receipt = fetch_bytes(url, headers=headers, timeout=timeout, retries=retries)
    return json.loads(raw.decode("utf-8")), receipt

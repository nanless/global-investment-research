"""Thin backward-compatible shim delegating provider HTTP transport to `gir_core.http_transport`."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

try:
    from .. import research_http
    from ..gir_core import http_transport
except ImportError:  # pragma: no cover
    from pathlib import Path
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research_http
    from gir_core import http_transport

AccessionCAS = http_transport.AccessionCAS
AccessionRecord = http_transport.AccessionRecord
DEFAULT_SEC_FROM = http_transport.DEFAULT_SEC_FROM
DEFAULT_SEC_UA = http_transport.DEFAULT_SEC_UA
DEFAULT_UA = http_transport.DEFAULT_UA
FetchReceipt = http_transport.FetchReceipt
HostRateLimiter = http_transport.HostRateLimiter
MAX_RESPONSE_BYTES = http_transport.MAX_RESPONSE_BYTES
PRICE_BASIS_VALUES = http_transport.PRICE_BASIS_VALUES
SEC_USER_AGENT = http_transport.SEC_USER_AGENT
_LIMITER = http_transport._LIMITER
build_headers = http_transport.build_headers
build_ssl_context = http_transport.build_ssl_context
curl_read = http_transport.curl_read
is_sec_host = http_transport.is_sec_host
is_ssl_eof_error = http_transport.is_ssl_eof_error
normalize_accession_key = http_transport.normalize_accession_key
redact_secrets = http_transport.redact_secrets
redact_url_secrets = http_transport.redact_url_secrets
sec_accession_key = http_transport.sec_accession_key
sec_user_agent = http_transport.sec_user_agent


def fetch_with_receipt(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | int = 20,
    max_bytes: int = MAX_RESPONSE_BYTES,
    retries: int = 2,
    backoff_base: float = 0.5,
    follow_redirects: bool = True,
    rate_limiter: HostRateLimiter | None = None,
) -> tuple[bytes, FetchReceipt]:
    """Fetch raw bytes via unified transport and return `(payload, FetchReceipt)`."""
    return http_transport.fetch_with_receipt(
        url,
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        retries=retries,
        backoff_base=backoff_base,
        follow_redirects=follow_redirects,
        rate_limiter=rate_limiter if rate_limiter is not None else _LIMITER,
        reader=research_http.read,
        now_fn=lambda: datetime.now(timezone.utc),
    )


def fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    retries: int = 2,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
) -> tuple[bytes, FetchReceipt]:
    """Fetch raw bytes via macOS-safe verified transport and return `(payload, receipt)`."""
    return http_transport.fetch_with_receipt(
        url,
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        retries=max(0, retries - 1),
        backoff_base=1.5,
        follow_redirects=follow_redirects,
        rate_limiter=_LIMITER,
        reader=research_http.read,
        now_fn=lambda: datetime.now(timezone.utc),
    )


def fetch_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    retries: int = 2,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
) -> tuple[Any, FetchReceipt]:
    raw, receipt = fetch_bytes(
        url,
        headers=headers,
        timeout=timeout,
        retries=retries,
        max_bytes=max_bytes,
        follow_redirects=follow_redirects,
    )
    return json.loads(raw.decode("utf-8")), receipt


__all__ = [
    "AccessionCAS",
    "AccessionRecord",
    "DEFAULT_SEC_FROM",
    "DEFAULT_SEC_UA",
    "DEFAULT_UA",
    "FetchReceipt",
    "HostRateLimiter",
    "MAX_RESPONSE_BYTES",
    "PRICE_BASIS_VALUES",
    "SEC_USER_AGENT",
    "_LIMITER",
    "build_headers",
    "build_ssl_context",
    "curl_read",
    "datetime",
    "fetch_bytes",
    "fetch_json",
    "fetch_with_receipt",
    "is_sec_host",
    "is_ssl_eof_error",
    "normalize_accession_key",
    "redact_secrets",
    "redact_url_secrets",
    "research_http",
    "sec_accession_key",
    "sec_user_agent",
    "timezone",
]

"""Thin backward-compatible shim delegating HTTPS/TLS transport to `gir_core.http_transport`."""

from __future__ import annotations

import subprocess
import sys
from urllib.request import Request, urlopen

if __package__:
    from .gir_core import http_transport
else:
    from gir_core import http_transport

MAX_RESPONSE_BYTES = http_transport.MAX_RESPONSE_BYTES
build_ssl_context = http_transport.build_ssl_context
is_ssl_eof_error = http_transport.is_ssl_eof_error


def curl_read(
    request: Request,
    timeout: float | int,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
    cause: BaseException | None = None,
) -> bytes:
    """Fetch a public HTTPS GET request using verified `/usr/bin/curl`."""
    return http_transport.curl_read(
        request,
        timeout=timeout,
        max_bytes=max_bytes,
        follow_redirects=follow_redirects,
        cause=cause,
    )


def read(
    request: Request,
    timeout: float | int,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
) -> bytes:
    """Read a public HTTP/HTTPS request with hardened OpenSSL 3.x TLS and curl fallback."""
    return http_transport.read_request(
        request,
        timeout=timeout,
        max_bytes=max_bytes,
        follow_redirects=follow_redirects,
        opener=urlopen,
    )


__all__ = [
    "MAX_RESPONSE_BYTES",
    "build_ssl_context",
    "curl_read",
    "is_ssl_eof_error",
    "read",
    "subprocess",
    "sys",
    "urlopen",
]

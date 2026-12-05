"""Read a public HTTPS source with the platform trust store when needed on macOS."""

from __future__ import annotations

import ssl
import subprocess
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen


MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def read(request: Request, timeout: int, *, max_bytes: int = MAX_RESPONSE_BYTES) -> bytes:
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    try:
        with urlopen(request, timeout=timeout) as response:
            final_url = str(response.geturl() or "")
            if request.full_url.startswith("https://") and final_url and not final_url.startswith("https://"):
                raise ValueError(f"Refusing insecure redirect from HTTPS request: {final_url}")
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
            return body
    except URLError as exc:
        if (sys.platform != "darwin" or not isinstance(exc.reason, ssl.SSLCertVerificationError)
                or request.get_method() != "GET" or not request.full_url.startswith("https://")):
            raise
        # Some Python distributions use their own CA bundle. macOS curl verifies with system trust.
        headers = [arg for k, v in request.header_items() for arg in ("-H", f"{k}: {v}")]
        result = subprocess.run(
            ["/usr/bin/curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
             "--proto-redir", "=https", "--max-filesize", str(max_bytes), "--max-time", str(timeout),
             *headers, request.full_url],
            capture_output=True, timeout=timeout + 2,
        )
        if result.returncode:
            raise OSError(result.stderr.decode(errors="replace").strip()) from exc
        if len(result.stdout) > max_bytes:
            raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
        return result.stdout

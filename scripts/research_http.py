"""Read a public HTTPS source with the platform trust store when needed on macOS."""

from __future__ import annotations

import ssl
import subprocess
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen


def read(request: Request, timeout: int) -> bytes:
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read()
    except URLError as exc:
        if (sys.platform != "darwin" or not isinstance(exc.reason, ssl.SSLCertVerificationError)
                or request.get_method() != "GET" or not request.full_url.startswith("https://")):
            raise
        # Some Python distributions use their own CA bundle. macOS curl verifies with system trust.
        headers = [arg for k, v in request.header_items() for arg in ("-H", f"{k}: {v}")]
        result = subprocess.run(
            ["/usr/bin/curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
             "--proto-redir", "=https", "--max-time", str(timeout), *headers, request.full_url],
            capture_output=True, timeout=timeout + 2,
        )
        if result.returncode:
            raise OSError(result.stderr.decode(errors="replace").strip()) from exc
        return result.stdout

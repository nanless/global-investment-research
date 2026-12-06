"""Read a public HTTPS source with hardened OpenSSL 3.x TLS and verified curl fallback."""

from __future__ import annotations

import re
import ssl
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_CURL_HTTP_ERROR_RE = re.compile(r"returned error:\s*([45]\d\d)(?:\D|$)")


def build_ssl_context() -> ssl.SSLContext:
    """Build a verified default SSLContext tolerating OpenSSL 3.x unexpected EOF."""
    ctx = ssl.create_default_context()
    ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    return ctx


def is_ssl_eof_error(exc: BaseException) -> bool:
    """Return True if exc (or its wrapped reason/cause) is an OpenSSL unexpected-EOF TLS error."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLEOFError):
            return True
        if isinstance(cur, (ssl.SSLError, OSError)):
            msg = str(cur)
            if "UNEXPECTED_EOF_WHILE_READING" in msg or "EOF occurred in violation of protocol" in msg:
                return True
        if isinstance(cur, URLError) and isinstance(cur.reason, BaseException):
            cur = cur.reason
            continue
        cur = cur.__cause__ or cur.__context__
    return False


def curl_read(
    request: Request,
    timeout: float | int,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
    cause: BaseException | None = None,
) -> bytes:
    """Fetch a public HTTPS GET request using system /usr/bin/curl with strict TLS verification."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if request.get_method() != "GET" or not request.full_url.startswith("https://"):
        raise ValueError("curl fallback only supports HTTPS GET requests")
    headers = [arg for k, v in request.header_items() for arg in ("-H", f"{k}: {v}")]
    cmd = ["/usr/bin/curl", "--fail", "--silent", "--show-error", "--location"]
    if not follow_redirects:
        cmd.extend(["--max-redirs", "0"])
    cmd.extend([
        "--proto", "=https", "--proto-redir", "=https",
        "--max-filesize", str(max_bytes), "--max-time", str(timeout),
        *headers, request.full_url,
    ])
    result = subprocess.run(cmd, capture_output=True, timeout=timeout + 2)
    if result.returncode:
        stderr = result.stderr.decode(errors="replace").strip()
        match = _CURL_HTTP_ERROR_RE.search(stderr)
        if match:
            raise HTTPError(request.full_url, int(match[1]), stderr, None, None) from cause
        raise OSError(stderr) from cause
    if len(result.stdout) > max_bytes:
        raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
    return result.stdout


def read(request: Request, timeout: float | int, *, max_bytes: int = MAX_RESPONSE_BYTES) -> bytes:
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    is_https = request.full_url.startswith("https://")
    open_kwargs = {"context": build_ssl_context()} if is_https else {}
    try:
        with urlopen(request, timeout=timeout, **open_kwargs) as response:
            final_url = str(response.geturl() or "")
            if is_https and final_url and not final_url.startswith("https://"):
                raise ValueError(f"Refusing insecure redirect from HTTPS request: {final_url}")
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
            return body
    except (URLError, ssl.SSLError, OSError) as exc:
        is_cert = isinstance(exc, URLError) and isinstance(exc.reason, ssl.SSLCertVerificationError)
        is_eof = is_ssl_eof_error(exc)
        if not is_https or request.get_method() != "GET" or not (is_cert or is_eof):
            raise
        if is_cert and not is_eof and sys.platform != "darwin":
            raise
        # Some Python distributions use their own CA bundle or OpenSSL 3.x strict EOF rules.
        # Verified system curl avoids both without disabling TLS certificate checks.
        try:
            return curl_read(request, timeout, max_bytes=max_bytes, follow_redirects=True, cause=exc)
        except FileNotFoundError:
            raise exc from None

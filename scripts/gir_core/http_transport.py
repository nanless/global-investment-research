"""Unified zero-dependency HTTP/TLS transport and accession-level immutable CAS.

Consolidates all core HTTPS/TLS transport primitives for Global Investment Research:
  - SEC EDGAR contact-email `User-Agent` & `From` enforcement (`sec.gov`, `*.sec.gov`)
  - Hardened OpenSSL 3.x `SSLContext` (`OP_IGNORE_UNEXPECTED_EOF` + strict verification)
  - Binary-safe verified `/usr/bin/curl` fallback (`--proto =https --proto-redir =https`)
  - Bounded exponential backoff + jitter retries on `429`/`5xx`/`SSLEOFError`/transient errors
  - Thread-safe per-host pacing (`HostRateLimiter`), secret redaction, and `FetchReceipt`
  - Immutable accession-level `.json.gz` Content-Addressed Storage (`AccessionCAS`) keyed by
    canonical accession IDs (`sec:<cik>:<accession>`, `hkex:<news_id>`,
    `cninfo:<announcement_id>`, or `<provider>:<id>`) so filings are fetched once and
    verified bit-for-bit thereafter.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import email.parser
import gzip
from hashlib import sha256
import http.client
from http.client import IncompleteRead
import inspect
import io
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Lock
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPSHandler, Request, build_opener, urlopen

from .cas import compress_json_gz
from .json_io import canonical_bytes, sha256_bytes
from .time_cst import now_cst_iso, parse_iso_aware

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_CAS_ENVELOPE_BYTES = 48 * 1024 * 1024
PRICE_BASIS_VALUES: frozenset[str] = frozenset({"qfq", "adj", "raw", "yield", "index", "spread"})

DEFAULT_UA = "GlobalInvestmentResearch/2.0"
DEFAULT_SEC_FROM = "nanless@users.noreply.github.com"
DEFAULT_SEC_UA = "GlobalInvestmentResearch/2.0 (nanless@users.noreply.github.com)"
SEC_USER_AGENT = DEFAULT_SEC_UA

RETRYABLE_HTTP_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

_CURL_HTTP_ERROR_RE = re.compile(r"returned error:\s*([45]\d\d)(?:\D|$)")
_URL_USERINFO_RE = re.compile(r"(://)[^/?#\s]+@")
_SECRET_QUERY_RE = re.compile(
    r"((?:[?&#]|^|(?<=\s))(?:api_key|apikey|access_token|auth_token|token|key|secret|"
    r"apptoken|app_token|client_secret|api_secret|password|passwd|sendkey|send_key)=)"
    r"(?!DEMO_KEY(?:&|#|\s|$))[^&\s#]+",
    re.IGNORECASE,
)
_AUTH_HEADER_SECRET_RE = re.compile(
    r"((?:Proxy-)?Authorization\s*:\s*(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{4,}",
    re.IGNORECASE,
)
_BEARER_BASIC_SECRET_RE = re.compile(
    r"\b((?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{8,}",
    re.IGNORECASE,
)
_GH_TOKEN_RE = re.compile(
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
)
_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z", re.ASCII)
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}\Z", re.ASCII)
_SEC_CIK_RE = re.compile(r"^[0-9]{1,10}\Z", re.ASCII)
_MAX_ACCESSION_SEGMENTS = 6


# ---------------------------------------------------------------------------
# URL Parsing, SEC Host Detection & Header Policy
# ---------------------------------------------------------------------------

def _safe_urlparse(url: str):
    try:
        return urlparse(url)
    except ValueError:
        return None


def _is_https_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    parsed = _safe_urlparse(url)
    return parsed is not None and parsed.scheme.lower() == "https"


def _extract_host(url: str) -> str:
    if not url or not isinstance(url, str):
        return ""
    parsed = _safe_urlparse(url if "://" in url else f"https://{url}")
    if parsed is None:
        return ""
    return (parsed.hostname or "").lower().rstrip(".")


def sec_user_agent() -> str:
    """Return an SEC EDGAR-compliant User-Agent guaranteed to carry a contact email."""
    candidate = (os.getenv("GIR_SEC_USER_AGENT") or "").strip()
    if candidate and "@" in candidate:
        return candidate
    return DEFAULT_SEC_UA


def is_sec_host(url: str) -> bool:
    """Return True iff `url` (or bare hostname) targets `sec.gov` or `*.sec.gov`."""
    host = _extract_host(url)
    return host == "sec.gov" or host.endswith(".sec.gov")


def enforce_sec_headers(url: str, headers: dict[str, str]) -> dict[str, str]:
    """Ensure email-bearing `User-Agent` and `From` headers whenever targeting `sec.gov`."""
    out = dict(headers)
    if not is_sec_host(url):
        return out

    ua_keys = [k for k in out if k.lower() == "user-agent"]
    ua_val = out[ua_keys[-1]] if ua_keys else ""
    if "@" not in str(ua_val):
        for k in ua_keys:
            del out[k]
        out["User-Agent"] = sec_user_agent()

    from_keys = [k for k in out if k.lower() == "from"]
    from_val = out[from_keys[-1]] if from_keys else ""
    if "@" not in str(from_val):
        for k in from_keys:
            del out[k]
        out["From"] = DEFAULT_SEC_FROM

    return out


def build_headers(url: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build policy-compliant HTTP request headers for `url`."""
    raw_parsed = _safe_urlparse(url) if isinstance(url, str) and url else None
    is_https = raw_parsed is not None and raw_parsed.scheme.lower() == "https"
    raw_host = (raw_parsed.hostname or "").lower() if raw_parsed is not None else ""
    sec = is_sec_host(url)
    headers: dict[str, str] = {"User-Agent": DEFAULT_UA}
    if sec:
        headers["User-Agent"] = sec_user_agent()
        headers["From"] = DEFAULT_SEC_FROM
    elif raw_host == "api.github.com":
        headers["Accept"] = "application/vnd.github+json"
        if is_https:
            token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    if sec:
        headers = enforce_sec_headers(url, headers)
    return headers


# ---------------------------------------------------------------------------
# Hardened OpenSSL 3.x TLS Context & Error Classification
# ---------------------------------------------------------------------------

def build_ssl_context() -> ssl.SSLContext:
    """Build a verified default SSLContext tolerating OpenSSL 3.x unexpected EOF."""
    ctx = ssl.create_default_context()
    ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    return ctx


def _iter_exception_chain(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        if isinstance(cur, URLError) and isinstance(cur.reason, BaseException):
            cur = cur.reason
            continue
        cur = cur.__cause__ or cur.__context__


def is_ssl_eof_error(exc: BaseException) -> bool:
    """Return True if exc (or its wrapped reason/cause) is an OpenSSL unexpected-EOF TLS error."""
    for cur in _iter_exception_chain(exc):
        if isinstance(cur, ssl.SSLEOFError):
            return True
        if isinstance(cur, (ssl.SSLError, OSError)):
            msg = str(cur)
            if "UNEXPECTED_EOF_WHILE_READING" in msg or "EOF occurred in violation of protocol" in msg:
                return True
    return False


def is_macos_cert_error(exc: BaseException) -> bool:
    """Return True on macOS when Python's bundled CA store raises SSLCertVerificationError."""
    if sys.platform != "darwin":
        return False
    for cur in _iter_exception_chain(exc):
        if isinstance(cur, ssl.SSLCertVerificationError):
            return True
    return False


def should_curl_fallback(url: str, method: str, exc: BaseException) -> bool:
    """Return True if an HTTPS GET TLS failure should retry via verified system `/usr/bin/curl`."""
    if not _is_https_url(url) or method.upper() != "GET":
        return False
    return is_ssl_eof_error(exc) or is_macos_cert_error(exc)


# ---------------------------------------------------------------------------
# Secret Redaction, Per-Host Pacing & Fetch Receipts
# ---------------------------------------------------------------------------

def redact_secrets(text: str) -> str:
    """Strip sensitive URL credentials, query/fragment secrets, and auth tokens before persisting."""
    if not text:
        return text
    out = _URL_USERINFO_RE.sub(r"\1REDACTED@", text)
    out = _SECRET_QUERY_RE.sub(r"\1REDACTED", out)
    out = _AUTH_HEADER_SECRET_RE.sub(r"\1REDACTED", out)
    out = _BEARER_BASIC_SECRET_RE.sub(r"\1REDACTED", out)
    out = _GH_TOKEN_RE.sub("REDACTED", out)
    return out


redact_url_secrets = redact_secrets


class HostRateLimiter:
    """Thread-safe minimum interval pacer per destination host."""

    DEFAULT_HOST_INTERVALS: dict[str, float] = {
        "sec.gov": 0.25,
        "api.stlouisfed.org": 0.20,
        "fred.stlouisfed.org": 0.20,
        "api.fiscaldata.treasury.gov": 0.15,
        "query1.finance.yahoo.com": 0.35,
        "qt.gtimg.cn": 0.15,
    }

    def __init__(
        self,
        default_interval_s: float = 0.0,
        *,
        host_intervals: dict[str, float] | None = None,
    ) -> None:
        self._default_interval = default_interval_s
        self._host_intervals: dict[str, float] = (
            {k.lower(): float(v) for k, v in host_intervals.items()}
            if host_intervals is not None
            else dict(self.DEFAULT_HOST_INTERVALS)
        )
        self._lock = Lock()
        self._next_allowed: dict[str, float] = {}

    def _resolve_bucket_and_interval(self, url: str) -> tuple[str, float]:
        host = _extract_host(url)
        if not host:
            return "", self._default_interval
        if host in self._host_intervals:
            return host, self._host_intervals[host]
        parts = host.split(".")
        for idx in range(1, len(parts) - 1):
            parent = ".".join(parts[idx:])
            if parent in self._host_intervals:
                return parent, self._host_intervals[parent]
        return host, self._default_interval

    def interval_for(self, url: str) -> float:
        _, interval = self._resolve_bucket_and_interval(url)
        return interval

    def wait(self, url: str) -> float:
        bucket, interval = self._resolve_bucket_and_interval(url)
        if interval <= 0 or not bucket:
            return 0.0
        with self._lock:
            now = time.monotonic()
            target = self._next_allowed.get(bucket, now)
            sleep_for = max(0.0, target - now)
            self._next_allowed[bucket] = max(now, target) + interval
        if sleep_for > 0:
            time.sleep(sleep_for)
        return sleep_for


_LIMITER = HostRateLimiter()

_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")


def _is_public_ip(raw_ip: str) -> bool:
    if not raw_ip or "%" in raw_ip:
        return False
    try:
        ip_obj = ipaddress.ip_address(raw_ip.strip("[]"))
    except ValueError:
        return False
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NETWORK:
        return False
    return (
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_multicast
        and not ip_obj.is_reserved
        and not ip_obj.is_unspecified
    )


def resolve_and_validate_public_ips(host: str, port: int = 443) -> list[str]:
    """Resolve `host` via `socket.getaddrinfo` and reject any private/loopback/link-local/CGNAT/reserved IP."""
    cleaned = (host or "").strip().lower().rstrip(".")
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned:
        raise ValueError("Empty hostname for public IP validation")
    infos = socket.getaddrinfo(cleaned, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if not _is_public_ip(ip_str):
            raise ValueError(f"Refusing non-public IP {ip_str!r} resolved for host {cleaned!r}")
        if ip_str not in seen:
            seen.append(ip_str)
    if not seen:
        raise ValueError(f"DNS resolution returned no addresses for host {cleaned!r}")
    return seen


class PinningHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that validates resolved IPs as public and pins the socket directly to them."""

    def connect(self) -> None:
        pinned_ips = resolve_and_validate_public_ips(self.host, self.port)
        last_err: OSError | None = None
        sock = None
        for ip in pinned_ips:
            try:
                sock = socket.create_connection((ip, self.port), self.timeout, self.source_address)
                break
            except OSError as exc:
                last_err = exc
        if sock is None:
            if last_err is not None:
                raise last_err
            raise OSError(f"Failed to connect to any validated IP for {self.host}")
        self.sock = sock
        if self._tunnel_host:
            server_hostname = self._tunnel_host
            self._tunnel()
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)


class PinningHTTPSHandler(HTTPSHandler):
    """urllib HTTPSHandler enforcing public-IP DNS pinning against DNS rebinding."""

    def __init__(self, *, context: ssl.SSLContext | None = None, debuglevel: int = 0) -> None:
        super().__init__(debuglevel=debuglevel, context=context or build_ssl_context())

    def https_open(self, req: Request):
        return self.do_open(PinningHTTPSConnection, req, context=self._context)


def _opener_uses_pinning(opener: Any) -> bool:
    if opener is None:
        return False
    if getattr(opener, "_uses_pinning_https", None) is True:
        return True
    for candidate in (opener, getattr(opener, "__self__", None)):
        handlers = getattr(candidate, "handlers", None)
        if isinstance(handlers, (list, tuple)) and any(
            isinstance(h, PinningHTTPSHandler) for h in handlers
        ):
            return True
    return False


def _check_not_sunset_endpoint(url: str) -> None:
    if not url:
        return
    try:
        from scripts.providers.l1_registry import is_sunset_endpoint
    except ImportError:
        try:
            from providers.l1_registry import is_sunset_endpoint  # type: ignore[no-redef]
        except ImportError:
            return
    hit = is_sunset_endpoint(url)
    if hit is not None:
        raise ValueError(
            f"Refusing decommissioned L4 sunset endpoint ({hit['id']}): {redact_secrets(url)}"
        )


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


# ---------------------------------------------------------------------------
# Low-Level Verified Transport (urllib + Hardened SSLContext + curl Fallback)
# ---------------------------------------------------------------------------

def _accepts_keyword(fn: Callable[..., Any], kw: str) -> bool:
    if fn is urlopen:
        return True
    side_effect = getattr(fn, "side_effect", None)
    target = side_effect if callable(side_effect) else fn
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return True
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or (
            param.name == kw
            and param.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        ):
            return True
    return False


def call_opener(
    opener: Callable[..., Any],
    request: Request,
    *,
    timeout: float | int,
    context: ssl.SSLContext | None = None,
) -> Any:
    """Invoke `urlopen` (or a custom test stub) passing `context` whenever supported."""
    if context is not None and _accepts_keyword(opener, "context"):
        return opener(request, timeout=timeout, context=context)
    return opener(request, timeout=timeout)


def _read_bounded(response: Any, max_bytes: int, oversize_error: str | None = None) -> bytes:
    read_fn = response.read
    accepts_size = True
    side_effect = getattr(read_fn, "side_effect", None)
    target = side_effect if callable(side_effect) else read_fn
    try:
        sig = inspect.signature(target)
        accepts_size = any(
            p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_size = True
    body = read_fn(max_bytes + 1) if accepts_size else read_fn()
    if len(body) > max_bytes:
        raise ValueError(oversize_error or f"HTTP response exceeded {max_bytes} byte limit")
    return body


_CURL_STATUS_LINE_RE = re.compile(r"^HTTP/\d(?:\.\d)?\s+(\d{3})(?:\s+(.*))?$")
_REDIRECT_HTTP_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})


def _parse_curl_header_dump(raw_headers: bytes) -> tuple[int | None, str, Any]:
    """Parse the final HTTP response status & headers from curl `--dump-header` output."""
    if not raw_headers:
        return None, "", None
    text = raw_headers.decode("iso-8859-1", errors="replace").replace("\r\n", "\n")
    blocks = [blk.strip("\n") for blk in text.split("\n\n") if blk.strip()]
    http_blocks = [blk for blk in blocks if blk.lstrip().startswith("HTTP/")]
    if not http_blocks:
        return None, "", None
    lines = http_blocks[-1].splitlines()
    match = _CURL_STATUS_LINE_RE.match(lines[0].strip())
    if not match:
        return None, "", None
    status_code = int(match.group(1))
    reason = (match.group(2) or "").strip()
    header_body = "\n".join(lines[1:]) + "\n"
    parsed_headers = email.parser.Parser().parsestr(header_body)
    return status_code, reason, parsed_headers


def curl_read(
    url: str | Request,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | int = 15,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
    resolve_ip: str | None = None,
    cause: BaseException | None = None,
) -> bytes:
    """Fetch a public HTTPS GET resource using verified `/usr/bin/curl` (binary-safe)."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if timeout <= 0:
        raise TimeoutError("HTTP timeout exhausted before curl fallback")

    if isinstance(url, Request):
        if url.get_method() != "GET" or not _is_https_url(url.full_url):
            raise ValueError("curl fallback only supports HTTPS GET requests")
        full_url = url.full_url
        merged_headers = dict(url.header_items())
        if headers:
            merged_headers.update(headers)
        if is_sec_host(full_url):
            merged_headers = enforce_sec_headers(full_url, merged_headers)
        header_items = list(merged_headers.items())
    else:
        full_url = str(url)
        if not _is_https_url(full_url):
            raise ValueError("curl fallback only supports HTTPS GET requests")
        resolved = build_headers(full_url, headers) if headers is None else enforce_sec_headers(full_url, headers)
        header_items = list(resolved.items())

    resolve_args: list[str] = []
    if resolve_ip is not None:
        cleaned_ip = str(resolve_ip).strip().strip("[]")
        if not _is_public_ip(cleaned_ip):
            raise ValueError(f"Refusing non-public resolve_ip {resolve_ip!r} for curl_read")
        parsed = _safe_urlparse(full_url)
        host = (parsed.hostname or "").lower().rstrip(".") if parsed is not None else ""
        port = (parsed.port or 443) if parsed is not None else 443
        if not host:
            raise ValueError(f"Cannot pin curl --resolve without hostname in {redact_secrets(full_url)}")
        formatted_ip = f"[{cleaned_ip}]" if ":" in cleaned_ip else cleaned_ip
        resolve_args = ["--resolve", f"{host}:{port}:{formatted_ip}"]

    safe_url = redact_secrets(full_url)
    header_args = [arg for k, v in header_items for arg in ("-H", f"{k}: {v}")]
    cmd = ["/usr/bin/curl", "--fail", "--silent", "--show-error"]
    hdr_path: Path | None = None
    if follow_redirects:
        cmd.append("--location")
    else:
        fd, tmp_hdr = tempfile.mkstemp(prefix="gir_curl_hdr_", suffix=".txt")
        os.close(fd)
        hdr_path = Path(tmp_hdr)
        cmd.extend(["--max-redirs", "0", "--dump-header", str(hdr_path)])
    cmd.extend([
        "--proto", "=https",
        "--proto-redir", "=https",
        "--max-filesize", str(max_bytes),
        "--max-time", str(timeout),
        *resolve_args,
        *header_args,
        full_url,
    ])
    try:
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=float(timeout) + 2.0)
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"curl timed out for {safe_url}") from None
        if result.returncode:
            stderr = redact_secrets(result.stderr.decode(errors="replace").strip())
            match = _CURL_HTTP_ERROR_RE.search(stderr)
            if match:
                raise HTTPError(safe_url, int(match[1]), stderr, None, None) from cause
            raise OSError(stderr or f"curl exited with code {result.returncode} for {safe_url}") from cause
        if hdr_path is not None and hdr_path.is_file():
            status_code, reason, resp_headers = _parse_curl_header_dump(hdr_path.read_bytes())
            if status_code in _REDIRECT_HTTP_CODES:
                raise HTTPError(
                    safe_url,
                    status_code,
                    redact_secrets(reason or f"HTTP {status_code}"),
                    resp_headers,
                    io.BytesIO(result.stdout),
                ) from cause
        if len(result.stdout) > max_bytes:
            raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
        return result.stdout
    finally:
        if hdr_path is not None:
            hdr_path.unlink(missing_ok=True)


def read_request(
    request: Request,
    timeout: float | int = 15,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
    require_exact_url: bool = False,
    exact_url_error: str | None = None,
    empty_error: str | None = None,
    oversize_error: str | None = None,
    opener: Callable[..., Any] | None = None,
    allow_sunset: bool = False,
    pin_public_ip: bool = False,
) -> bytes:
    """Execute one verified HTTP/HTTPS request with OpenSSL 3.x hardening & curl fallback."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    full_url = request.full_url
    if not allow_sunset:
        _check_not_sunset_endpoint(full_url)
    safe_url = redact_secrets(full_url)
    is_https = _is_https_url(full_url)
    ctx = build_ssl_context() if is_https else None
    if opener is not None:
        active_opener = opener
    elif pin_public_ip and is_https:
        active_opener = build_opener(PinningHTTPSHandler(context=ctx)).open
    else:
        active_opener = urlopen
    effective_pin = bool(pin_public_ip or _opener_uses_pinning(active_opener))

    try:
        with call_opener(active_opener, request, timeout=timeout, context=ctx) as response:
            raw_final_url = response.geturl() if hasattr(response, "geturl") else ""
            final_url = raw_final_url if isinstance(raw_final_url, str) else ""
            safe_final_url = redact_secrets(final_url)
            if require_exact_url:
                if final_url != full_url:
                    raise ValueError(
                        exact_url_error or f"Refusing redirect from {safe_url} to {safe_final_url}"
                    )
            elif not follow_redirects and final_url and final_url != full_url:
                raise ValueError(
                    exact_url_error or f"Refusing redirect from {safe_url} to {safe_final_url}"
                )
            if is_https and final_url and not _is_https_url(final_url):
                raise ValueError(f"Refusing insecure redirect from HTTPS request: {safe_final_url}")
            body = _read_bounded(response, max_bytes, oversize_error=oversize_error)
            if empty_error is not None and not body:
                raise ValueError(empty_error)
            return body
    except HTTPError as exc:
        redacted_url = redact_secrets(str(getattr(exc, "url", None) or exc.filename or full_url))
        exc.filename = redacted_url
        exc.url = redacted_url
        exc.msg = redact_secrets(str(exc.msg or ""))
        raise
    except (URLError, ssl.SSLError, OSError) as exc:
        if isinstance(exc, URLError) and isinstance(exc.reason, str):
            exc.reason = redact_secrets(exc.reason)
        if not should_curl_fallback(full_url, request.get_method(), exc):
            raise
        pinned_ip: str | None = None
        if effective_pin:
            parsed = _safe_urlparse(full_url)
            host = (parsed.hostname or "") if parsed is not None else ""
            port = (parsed.port or 443) if parsed is not None else 443
            pinned_ip = resolve_and_validate_public_ips(host, port)[0]
        try:
            body = curl_read(
                request,
                timeout=timeout,
                max_bytes=max_bytes,
                follow_redirects=(False if effective_pin else (follow_redirects and not require_exact_url)),
                resolve_ip=pinned_ip,
                cause=exc,
            )
        except FileNotFoundError:
            raise exc from None
        if empty_error is not None and not body:
            raise ValueError(empty_error)
        return body


def _is_retryable_exception(exc: BaseException) -> bool:
    if isinstance(exc, HTTPError):
        return exc.code in RETRYABLE_HTTP_CODES
    if is_ssl_eof_error(exc):
        return True
    return isinstance(exc, (URLError, TimeoutError, IncompleteRead, ConnectionError, OSError))


def _retry_delay(attempt: int, *, backoff_base: float, backoff_max: float, exc: BaseException) -> float:
    if backoff_base <= 0:
        return 0.0
    base = min(backoff_max, backoff_base * (2 ** attempt))
    jitter = random.uniform(0.0, min(0.25, backoff_base * 0.5))
    delay = min(backoff_max, base + jitter)
    if isinstance(exc, HTTPError) and exc.headers is not None:
        retry_after = exc.headers.get("Retry-After")
        if retry_after:
            try:
                parsed = float(str(retry_after).strip())
                if parsed > 0:
                    delay = min(backoff_max, max(delay, parsed))
            except ValueError:
                pass
    return delay


def fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | int = 15,
    max_bytes: int = MAX_RESPONSE_BYTES,
    retries: int = 2,
    backoff_base: float = 0.5,
    backoff_max: float = 8.0,
    follow_redirects: bool = True,
    rate_limiter: HostRateLimiter | None = None,
    data: bytes | None = None,
    opener: Callable[..., Any] | None = None,
    reader: Callable[..., bytes] | None = None,
    allow_sunset: bool = False,
    pin_public_ip: bool = False,
) -> bytes:
    """Fetch raw bytes with SEC headers, per-host pacing, TLS hardening, curl fallback & retries."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if not allow_sunset:
        _check_not_sunset_endpoint(url)
    reader_kwargs: dict[str, Any] = {}
    if reader is not None:
        if _accepts_keyword(reader, "max_bytes"):
            reader_kwargs["max_bytes"] = max_bytes
        if _accepts_keyword(reader, "follow_redirects"):
            reader_kwargs["follow_redirects"] = follow_redirects
        elif not follow_redirects:
            raise TypeError(
                "Custom reader does not accept 'follow_redirects'; refusing to ignore follow_redirects=False"
            )
    req = Request(url, data=data, headers=build_headers(url, headers))
    limiter = rate_limiter if rate_limiter is not None else _LIMITER
    total_attempts = 1 + max(0, int(retries))
    last_exc: Exception | None = None

    for attempt in range(total_attempts):
        limiter.wait(url)
        try:
            if reader is not None:
                body = reader(req, timeout=timeout, **reader_kwargs)
                if len(body) > max_bytes:
                    raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
                return body
            return read_request(
                req,
                timeout=timeout,
                max_bytes=max_bytes,
                follow_redirects=follow_redirects,
                opener=opener,
                allow_sunset=allow_sunset,
                pin_public_ip=pin_public_ip,
            )
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 >= total_attempts or not _is_retryable_exception(exc):
                raise
            delay = _retry_delay(attempt, backoff_base=backoff_base, backoff_max=backoff_max, exc=exc)
            if delay > 0:
                time.sleep(delay)

    assert last_exc is not None
    raise last_exc


def fetch_with_receipt(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | int = 15,
    max_bytes: int = MAX_RESPONSE_BYTES,
    retries: int = 2,
    backoff_base: float = 0.5,
    backoff_max: float = 8.0,
    follow_redirects: bool = True,
    rate_limiter: HostRateLimiter | None = None,
    data: bytes | None = None,
    opener: Callable[..., Any] | None = None,
    reader: Callable[..., bytes] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    pin_public_ip: bool = False,
) -> tuple[bytes, FetchReceipt]:
    """Fetch raw bytes and return `(payload, FetchReceipt)` with redacted URL & SHA-256."""
    body = fetch_bytes(
        url,
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        retries=retries,
        backoff_base=backoff_base,
        backoff_max=backoff_max,
        follow_redirects=follow_redirects,
        rate_limiter=rate_limiter,
        data=data,
        opener=opener,
        reader=reader,
        pin_public_ip=pin_public_ip,
    )
    now = now_fn() if now_fn is not None else datetime.now(timezone.utc)
    receipt = FetchReceipt(
        url=redact_secrets(url),
        received_at=now.isoformat(),
        source_sha256=sha256(body).hexdigest(),
        byte_length=len(body),
    )
    return body, receipt


def fetch_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | int = 20,
    max_bytes: int = MAX_RESPONSE_BYTES,
    retries: int = 2,
    backoff_base: float = 0.5,
    follow_redirects: bool = True,
    rate_limiter: HostRateLimiter | None = None,
    opener: Callable[..., Any] | None = None,
    reader: Callable[..., bytes] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    pin_public_ip: bool = False,
) -> tuple[Any, FetchReceipt]:
    """Fetch UTF-8 JSON and return `(parsed_json, FetchReceipt)`."""
    raw, receipt = fetch_with_receipt(
        url,
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        retries=retries,
        backoff_base=backoff_base,
        follow_redirects=follow_redirects,
        rate_limiter=rate_limiter,
        opener=opener,
        reader=reader,
        now_fn=now_fn,
        pin_public_ip=pin_public_ip,
    )
    return json.loads(raw.decode("utf-8")), receipt


def receive_strict(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | int = 15,
    max_bytes: int = MAX_RESPONSE_BYTES,
    opener: Callable[..., Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    allow_sunset: bool = False,
) -> tuple[bytes, FetchReceipt]:
    """Read an exact non-redirected HTTPS response under strict byte and total-time budgets."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if not allow_sunset:
        _check_not_sunset_endpoint(url)
    deadline = time.monotonic() + timeout
    request = Request(url, headers=build_headers(url, headers))
    is_https = _is_https_url(url)
    active_opener = opener if opener is not None else urlopen
    ctx = build_ssl_context() if is_https else None
    data = bytearray()
    try:
        with call_opener(active_opener, request, timeout=min(timeout, 10), context=ctx) as response:
            if response.geturl() != url or getattr(response, "status", 200) != 200:
                raise ValueError("数据取件落在未核证的地址")
            content_length = response.headers.get("Content-Length")
            if content_length is not None and int(content_length) > max_bytes:
                raise ValueError("数据响应超出字节限制")
            while chunk := response.read1(65_536):
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("数据响应超出字节限制")
                if time.monotonic() > deadline:
                    raise TimeoutError("数据响应超出总收件时限")
        if not data or (content_length is not None and int(content_length) != len(data)):
            raise ValueError("数据响应为空或未接收完整")
        if time.monotonic() > deadline:
            raise TimeoutError("数据响应超出总收件时限")
        raw = bytes(data)
    except HTTPError as exc:
        redacted_url = redact_secrets(str(getattr(exc, "url", None) or exc.filename or url))
        exc.filename = redacted_url
        exc.url = redacted_url
        exc.msg = redact_secrets(str(exc.msg or ""))
        raise
    except (URLError, ssl.SSLError, OSError) as exc:
        if not should_curl_fallback(url, "GET", exc):
            raise
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("数据响应超出总收件时限") from exc
        try:
            raw = curl_read(
                request,
                timeout=remaining,
                max_bytes=max_bytes,
                follow_redirects=False,
                cause=exc,
            )
        except FileNotFoundError:
            raise exc from None
        if not raw:
            raise ValueError("数据响应为空或未接收完整")
        if len(raw) > max_bytes:
            raise ValueError("数据响应超出字节限制")
        if time.monotonic() > deadline:
            raise TimeoutError("数据响应超出总收件时限")

    now = now_fn() if now_fn is not None else datetime.now(timezone.utc)
    receipt = FetchReceipt(
        url=redact_secrets(url),
        received_at=now.isoformat(),
        source_sha256=sha256(raw).hexdigest(),
        byte_length=len(raw),
    )
    return raw, receipt


# ---------------------------------------------------------------------------
# Accession-Level Immutable `.json.gz` CAS
# ---------------------------------------------------------------------------

def normalize_accession_key(accession_key: str) -> str:
    """Validate and canonicalize an immutable accession key.

    Supported canonical forms:
      - `sec:<cik>:<accession>` (zero-pads `<cik>` to 10 digits)
      - `hkex:<news_id>`
      - `cninfo:<announcement_id>`
      - `<provider>:<id>` (or `<provider>:<seg1>:<seg2>...`)
    """
    if not isinstance(accession_key, str) or not accession_key.strip():
        raise ValueError("Accession key must be a non-empty string")
    raw = accession_key.strip()
    if raw != accession_key or "/" in raw or "\\" in raw or "\x00" in raw:
        raise ValueError(f"Unsafe characters in accession key: {accession_key!r}")
    parts = raw.split(":")
    if len(parts) < 2 or len(parts) > _MAX_ACCESSION_SEGMENTS:
        raise ValueError(f"Accession key must have format '<provider>:<id>': {accession_key!r}")
    provider = parts[0]
    if not _PROVIDER_RE.fullmatch(provider):
        raise ValueError(f"Invalid accession provider {provider!r} in {accession_key!r}")
    rest = parts[1:]
    for seg in rest:
        if (
            seg in (".", "..")
            or ".." in seg
            or seg.lower().endswith(".json.gz")
            or not _SEGMENT_RE.fullmatch(seg)
        ):
            raise ValueError(f"Invalid accession segment {seg!r} in {accession_key!r}")
    if provider == "sec":
        if len(rest) < 2 or not _SEC_CIK_RE.fullmatch(rest[0]):
            raise ValueError(
                f"SEC accession key must have format 'sec:<cik>:<accession>': {accession_key!r}"
            )
        rest[0] = f"{int(rest[0]):010d}"
    return ":".join([provider, *rest])


def sec_accession_key(cik: int | str, accession_number: str) -> str:
    """Build a canonical SEC filing accession key `sec:<10-digit-cik>:<accession>`."""
    cik_str = str(cik).strip()
    if not _SEC_CIK_RE.fullmatch(cik_str):
        raise ValueError(f"Invalid SEC CIK: {cik!r}")
    return normalize_accession_key(f"sec:{int(cik_str):010d}:{accession_number}")


@dataclass(frozen=True)
class AccessionRecord:
    """Verified immutable filing record loaded from or stored in `AccessionCAS`."""

    accession_key: str
    url: str
    received_at_cst: str
    sha256: str
    byte_length: int
    payload_encoding: str
    payload: Any
    metadata: dict[str, Any]
    path: Path

    @property
    def raw_bytes(self) -> bytes:
        if self.payload_encoding == "base64":
            assert isinstance(self.payload, bytes)
            return self.payload
        return canonical_bytes(self.payload)

    def as_json(self) -> Any:
        if self.payload_encoding == "json":
            return self.payload
        return json.loads(self.raw_bytes.decode("utf-8"))

    def as_receipt(self) -> FetchReceipt:
        return FetchReceipt(
            url=self.url,
            received_at=self.received_at_cst,
            source_sha256=self.sha256,
            byte_length=self.byte_length,
        )

    def as_metadata_dict(self) -> dict[str, Any]:
        return {
            "accession_key": self.accession_key,
            "url": self.url,
            "received_at_cst": self.received_at_cst,
            "sha256": self.sha256,
            "byte_length": self.byte_length,
            "payload_encoding": self.payload_encoding,
            "metadata": dict(self.metadata),
        }


class AccessionCAS:
    """Immutable accession-keyed `.json.gz` Content-Addressed Store.

    Immutable filings (SEC accessions, HKEX news items, CNINFO announcements, etc.) are
    stored deterministically (canonical sorted JSON + gzip `mtime=0`) alongside their
    SHA-256 payload digest, envelope digest, redacted URL, and CST receipt timestamp.

    Guarantees:
      - Fetch-once idempotence: re-putting identical content preserves the original file
        and original `received_at_cst` bit-for-bit.
      - Immutability enforcement: attempting to overwrite an existing accession key with
        different payload bytes raises `ValueError`.
      - Bit-for-bit tamper detection: every read verifies gzip decompression, accession
        key binding, envelope SHA-256, payload SHA-256, and byte length.
    """

    SCHEMA_VERSION = 1

    def __init__(self, root: Path | str, *, max_envelope_bytes: int = MAX_CAS_ENVELOPE_BYTES) -> None:
        if max_envelope_bytes <= 0:
            raise ValueError("max_envelope_bytes must be positive")
        self.root = Path(root)
        self.max_envelope_bytes = int(max_envelope_bytes)
        self._lock = Lock()

    def path_for(self, accession_key: str) -> Path:
        canonical = normalize_accession_key(accession_key)
        parts = canonical.split(":")
        rel = Path(*parts[:-1]) / f"{parts[-1]}.json.gz"
        candidate = self.root / rel
        resolved_root = self.root.resolve()
        resolved_candidate = candidate.resolve()
        if not resolved_candidate.is_relative_to(resolved_root):
            raise ValueError(f"Accession path escapes CAS root: {accession_key!r}")
        return candidate

    def exists(self, accession_key: str) -> bool:
        return self.path_for(accession_key).is_file()

    def _parse_and_verify(self, expected_key: str, path: Path) -> AccessionRecord:
        try:
            with gzip.open(path, "rb") as gz:
                uncompressed = gz.read(self.max_envelope_bytes + 1)
        except (OSError, EOFError, gzip.BadGzipFile) as exc:
            raise ValueError(f"Corrupted AccessionCAS object {path.name}: {exc}") from exc
        if len(uncompressed) > self.max_envelope_bytes:
            raise ValueError(
                f"AccessionCAS object {path.name} exceeds {self.max_envelope_bytes} byte decompressed limit"
            )
        try:
            envelope = json.loads(uncompressed.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Corrupted AccessionCAS object {path.name}: {exc}") from exc

        if not isinstance(envelope, dict):
            raise ValueError(f"Invalid AccessionCAS envelope type in {path.name}")
        if envelope.get("schema_version") != self.SCHEMA_VERSION:
            raise ValueError(f"Unsupported AccessionCAS schema_version in {path.name}")
        if envelope.get("accession_key") != expected_key:
            raise ValueError(
                f"AccessionCAS key mismatch in {path.name}: "
                f"expected {expected_key!r}, got {envelope.get('accession_key')!r}"
            )

        received_at_cst = envelope.get("received_at_cst")
        if not isinstance(received_at_cst, str):
            raise ValueError(f"Missing received_at_cst in {path.name}")
        parse_iso_aware(received_at_cst)

        url = envelope.get("url")
        if not isinstance(url, str) or not url:
            raise ValueError(f"Missing url in {path.name}")

        stored_env_sha = envelope.get("envelope_sha256")
        if not isinstance(stored_env_sha, str) or len(stored_env_sha) != 64:
            raise ValueError(f"Missing or invalid envelope_sha256 in {path.name}")
        body_without_sig = {k: v for k, v in envelope.items() if k != "envelope_sha256"}
        computed_env_sha = sha256_bytes(canonical_bytes(body_without_sig))
        if computed_env_sha != stored_env_sha:
            raise ValueError(f"AccessionCAS envelope tamper detected for {expected_key}")

        encoding = envelope.get("payload_encoding")
        if encoding == "json":
            if "payload" not in envelope:
                raise ValueError(f"Missing JSON payload in {path.name}")
            payload = envelope["payload"]
            raw = canonical_bytes(payload)
        elif encoding == "base64":
            encoded_b64 = envelope.get("payload_b64")
            if not isinstance(encoded_b64, str):
                raise ValueError(f"Missing base64 payload in {path.name}")
            try:
                raw = base64.b64decode(encoded_b64.encode("ascii"), validate=True)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"Corrupted base64 payload in {path.name}") from exc
            payload = raw
        else:
            raise ValueError(f"Unsupported payload_encoding {encoding!r} in {path.name}")

        stored_sha = envelope.get("sha256")
        stored_len = envelope.get("byte_length")
        if sha256_bytes(raw) != stored_sha or len(raw) != stored_len:
            raise ValueError(f"AccessionCAS payload SHA-256 mismatch for {expected_key}")

        metadata = envelope.get("metadata")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise ValueError(f"Invalid metadata mapping in {path.name}")

        return AccessionRecord(
            accession_key=expected_key,
            url=url,
            received_at_cst=received_at_cst,
            sha256=stored_sha,
            byte_length=stored_len,
            payload_encoding=encoding,
            payload=payload,
            metadata=metadata,
            path=path,
        )

    def _write_envelope(
        self,
        accession_key: str,
        *,
        url: str,
        encoding: str,
        payload_field_name: str,
        payload_field_value: Any,
        raw_sha256: str,
        byte_length: int,
        received_at_cst: str | None,
        metadata: dict[str, Any] | None,
    ) -> AccessionRecord:
        canonical = normalize_accession_key(accession_key)
        if not isinstance(url, str) or not url.strip():
            raise ValueError("AccessionCAS url must be a non-empty string")
        stamp = received_at_cst if received_at_cst is not None else now_cst_iso()
        parse_iso_aware(stamp)
        clean_url = redact_secrets(url.strip())
        meta = dict(metadata) if metadata else {}
        target = self.path_for(canonical)

        with self._lock:
            if target.is_file():
                existing = self._parse_and_verify(canonical, target)
                if existing.sha256 == raw_sha256 and existing.byte_length == byte_length:
                    return existing
                raise ValueError(
                    f"Immutable accession {canonical!r} already stored with SHA-256 "
                    f"{existing.sha256}; refusing overwrite with {raw_sha256}"
                )

            body: dict[str, Any] = {
                "schema_version": self.SCHEMA_VERSION,
                "accession_key": canonical,
                "url": clean_url,
                "received_at_cst": stamp,
                "sha256": raw_sha256,
                "byte_length": byte_length,
                "payload_encoding": encoding,
                payload_field_name: payload_field_value,
                "metadata": meta,
            }
            envelope = {
                **body,
                "envelope_sha256": sha256_bytes(canonical_bytes(body)),
            }
            raw_envelope = canonical_bytes(envelope)
            if len(raw_envelope) > self.max_envelope_bytes:
                raise ValueError(
                    f"AccessionCAS envelope for {canonical!r} exceeds {self.max_envelope_bytes} byte limit"
                )
            disk_bytes = compress_json_gz(raw_envelope)

            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=target.parent,
                    prefix=".tmp_acc_",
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
                    existing = self._parse_and_verify(canonical, target)
                    if existing.sha256 == raw_sha256 and existing.byte_length == byte_length:
                        return existing
                    raise ValueError(
                        f"Immutable accession {canonical!r} already stored with SHA-256 "
                        f"{existing.sha256}; refusing overwrite with {raw_sha256}"
                    ) from None
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass

            return self._parse_and_verify(canonical, target)

    def put_bytes(
        self,
        accession_key: str,
        raw: bytes,
        *,
        url: str,
        received_at_cst: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AccessionRecord:
        """Store immutable raw bytes for `accession_key` (idempotent on identical SHA-256)."""
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise TypeError("put_bytes requires bytes-like payload")
        payload_bytes = bytes(raw)
        return self._write_envelope(
            accession_key,
            url=url,
            encoding="base64",
            payload_field_name="payload_b64",
            payload_field_value=base64.b64encode(payload_bytes).decode("ascii"),
            raw_sha256=sha256_bytes(payload_bytes),
            byte_length=len(payload_bytes),
            received_at_cst=received_at_cst,
            metadata=metadata,
        )

    def put_json(
        self,
        accession_key: str,
        data: Any,
        *,
        url: str,
        received_at_cst: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AccessionRecord:
        """Store an immutable JSON document for `accession_key` (idempotent on identical SHA-256)."""
        raw = canonical_bytes(data)
        return self._write_envelope(
            accession_key,
            url=url,
            encoding="json",
            payload_field_name="payload",
            payload_field_value=json.loads(raw.decode("utf-8")),
            raw_sha256=sha256_bytes(raw),
            byte_length=len(raw),
            received_at_cst=received_at_cst,
            metadata=metadata,
        )

    def put(
        self,
        accession_key: str,
        payload: Any,
        *,
        url: str,
        received_at_cst: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AccessionRecord:
        """Store immutable raw bytes or JSON data for `accession_key`."""
        if isinstance(payload, (bytes, bytearray, memoryview)):
            return self.put_bytes(
                accession_key,
                bytes(payload),
                url=url,
                received_at_cst=received_at_cst,
                metadata=metadata,
            )
        return self.put_json(
            accession_key,
            payload,
            url=url,
            received_at_cst=received_at_cst,
            metadata=metadata,
        )

    def get(self, accession_key: str) -> AccessionRecord | None:
        """Load and bit-for-bit verify `accession_key`, returning `None` if absent."""
        canonical = normalize_accession_key(accession_key)
        target = self.path_for(canonical)
        if not target.is_file():
            return None
        return self._parse_and_verify(canonical, target)

    def require(self, accession_key: str) -> AccessionRecord:
        """Load and verify `accession_key`, raising `FileNotFoundError` if absent."""
        record = self.get(accession_key)
        if record is None:
            raise FileNotFoundError(f"AccessionCAS object missing for {accession_key!r}")
        return record

    def verify(self, accession_key: str) -> AccessionRecord:
        """Explicitly verify on-disk integrity for `accession_key`."""
        return self.require(accession_key)

    def get_bytes(self, accession_key: str) -> bytes | None:
        record = self.get(accession_key)
        return record.raw_bytes if record is not None else None

    def get_json(self, accession_key: str) -> Any | None:
        record = self.get(accession_key)
        return record.as_json() if record is not None else None

    def get_or_fetch(
        self,
        accession_key: str,
        url: str,
        *,
        as_json: bool = False,
        headers: dict[str, str] | None = None,
        timeout: float | int = 15,
        max_bytes: int = MAX_RESPONSE_BYTES,
        retries: int = 2,
        backoff_base: float = 0.5,
        follow_redirects: bool = True,
        rate_limiter: HostRateLimiter | None = None,
        fetcher: Callable[[str], bytes] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AccessionRecord:
        """Return verified cached accession without network I/O, or fetch once and freeze."""
        existing = self.get(accession_key)
        if existing is not None:
            return existing
        raw = (
            fetcher(url)
            if fetcher is not None
            else fetch_bytes(
                url,
                headers=headers,
                timeout=timeout,
                max_bytes=max_bytes,
                retries=retries,
                backoff_base=backoff_base,
                follow_redirects=follow_redirects,
                rate_limiter=rate_limiter,
            )
        )
        if as_json:
            return self.put_json(
                accession_key,
                json.loads(raw.decode("utf-8")),
                url=url,
                metadata=metadata,
            )
        return self.put_bytes(accession_key, raw, url=url, metadata=metadata)

    def keys(self) -> list[str]:
        """List all canonical accession keys currently persisted under `self.root`."""
        if not self.root.is_dir():
            return []
        found: list[str] = []
        for path in sorted(self.root.rglob("*.json.gz")):
            if path.name.startswith(".tmp_"):
                continue
            rel = path.relative_to(self.root)
            parts = list(rel.parts)
            parts[-1] = parts[-1].removesuffix(".json.gz")
            try:
                found.append(normalize_accession_key(":".join(parts)))
            except ValueError:
                continue
        return sorted(found)


__all__ = [
    "AccessionCAS",
    "AccessionRecord",
    "DEFAULT_SEC_FROM",
    "DEFAULT_SEC_UA",
    "DEFAULT_UA",
    "FetchReceipt",
    "HostRateLimiter",
    "MAX_CAS_ENVELOPE_BYTES",
    "MAX_RESPONSE_BYTES",
    "PRICE_BASIS_VALUES",
    "PinningHTTPSConnection",
    "PinningHTTPSHandler",
    "RETRYABLE_HTTP_CODES",
    "SEC_USER_AGENT",
    "_LIMITER",
    "build_headers",
    "build_ssl_context",
    "call_opener",
    "curl_read",
    "enforce_sec_headers",
    "fetch_bytes",
    "fetch_json",
    "fetch_with_receipt",
    "is_macos_cert_error",
    "is_sec_host",
    "is_ssl_eof_error",
    "normalize_accession_key",
    "read_request",
    "receive_strict",
    "redact_secrets",
    "redact_url_secrets",
    "resolve_and_validate_public_ips",
    "sec_accession_key",
    "sec_user_agent",
    "should_curl_fallback",
]

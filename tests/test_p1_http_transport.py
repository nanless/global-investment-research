"""Comprehensive offline unit tests for Phase P1-A unified HTTP/TLS transport & AccessionCAS."""

from __future__ import annotations

from datetime import datetime, timezone
import gzip
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

from scripts import (
    equity_annual_evidence,
    equity_valuation_check,
    fetch_kline_data,
    microsoft_ir_receipt,
    news_candidates,
    realtime_monitor,
    research_http,
)
from scripts.gir_core import http_transport as ht
from scripts.gir_core.cas import compress_json_gz
from scripts.gir_core.json_io import canonical_bytes
from scripts.providers import http as providers_http
from scripts.providers import issuer_news, market_daily_evidence


class _FakeStreamResp(io.BytesIO):
    def __init__(self, body: bytes, *, url: str = "https://example.org/ok", status: int = 200, headers=None):
        super().__init__(body)
        self._url = url
        self.status = status
        self.headers = dict(headers or {})

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestSecHeadersAndHostDetection(unittest.TestCase):
    def test_sec_user_agent_env_and_fallback(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIR_SEC_USER_AGENT", None)
            self.assertEqual(ht.sec_user_agent(), ht.DEFAULT_SEC_UA)
            self.assertEqual(ht.SEC_USER_AGENT, ht.DEFAULT_SEC_UA)
            self.assertIn("@", ht.DEFAULT_SEC_UA)

        with mock.patch.dict(os.environ, {"GIR_SEC_USER_AGENT": "CustomResearch/3.0 (ops@example.org)"}):
            self.assertEqual(ht.sec_user_agent(), "CustomResearch/3.0 (ops@example.org)")

        # Email-less env override MUST be rejected in favor of DEFAULT_SEC_UA
        with mock.patch.dict(os.environ, {"GIR_SEC_USER_AGENT": "Mozilla/5.0 (no-email)"}):
            self.assertEqual(ht.sec_user_agent(), ht.DEFAULT_SEC_UA)

    def test_is_sec_host_boundaries(self) -> None:
        for url in (
            "https://sec.gov/Archives/edgar/data/1/a.htm",
            "https://data.sec.gov/submissions/CIK0001045810.json",
            "https://www.sec.gov/files/company_tickers.json",
            "https://sub.data.sec.gov/x",
            "https://data.sec.gov.",
            "https://data.sec.gov./submissions/CIK0001045810.json",
            "https://sec.gov./files/company_tickers.json",
            "HTTPS://DATA.SEC.GOV/submissions/CIK0001045810.json",
            "HTTPS://DATA.SEC.GOV./x",
            "DATA.SEC.GOV",
            "data.sec.gov.",
        ):
            self.assertTrue(ht.is_sec_host(url), url)
        for url in (
            "",
            "https://[::1",
            "[::1",
            "https://evilsec.gov/x",
            "https://evilsec.gov./x",
            "https://sec.gov.attacker.invalid/x",
            "https://www.hkexnews.hk/",
            "https://api.nasdaq.com/api/quote/NVDA",
        ):
            self.assertFalse(ht.is_sec_host(url), url)

    def test_build_headers_enforces_sec_email_even_with_case_variant_overrides(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIR_SEC_USER_AGENT", None)
            hdrs = ht.build_headers(
                "https://data.sec.gov/submissions/CIK0001045810.json",
                {"user-agent": "Mozilla/5.0", "from": "invalid-no-at", "Accept": "application/json"},
            )
            self.assertEqual(hdrs["User-Agent"], ht.DEFAULT_SEC_UA)
            self.assertEqual(hdrs["From"], ht.DEFAULT_SEC_FROM)
            self.assertEqual(hdrs["Accept"], "application/json")
            self.assertNotIn("user-agent", hdrs)
            self.assertNotIn("from", hdrs)

            # Valid email-bearing caller override is preserved
            custom = ht.build_headers(
                "https://www.sec.gov/files/company_tickers.json",
                {"User-Agent": "Desk/1.0 (desk@firm.example)", "From": "desk@firm.example"},
            )
            self.assertEqual(custom["User-Agent"], "Desk/1.0 (desk@firm.example)")
            self.assertEqual(custom["From"], "desk@firm.example")

        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_secret1234567890abcdef"}):
            gh = ht.build_headers("https://api.github.com/repos/org/repo")
            self.assertEqual(gh["Accept"], "application/vnd.github+json")
            self.assertEqual(gh["Authorization"], "Bearer ghp_secret1234567890abcdef")

            gh_upper = ht.build_headers("HTTPS://api.github.com/repos/org/repo")
            self.assertEqual(gh_upper["Authorization"], "Bearer ghp_secret1234567890abcdef")

            # NEVER send GITHUB_TOKEN over cleartext http:// or schemeless URLs
            gh_http = ht.build_headers("http://api.github.com/repos/org/repo")
            self.assertNotIn("Authorization", gh_http)
            gh_bare = ht.build_headers("api.github.com/repos/org/repo")
            self.assertNotIn("Authorization", gh_bare)

            # Malformed IPv6 URL must not crash build_headers
            bad_ipv6 = ht.build_headers("https://[::1")
            self.assertEqual(bad_ipv6["User-Agent"], ht.DEFAULT_UA)
            self.assertNotIn("Authorization", bad_ipv6)


class TestTlsAndSecretRedaction(unittest.TestCase):
    def test_build_ssl_context_enables_ignore_unexpected_eof_with_strict_verification(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        for builder in (
            ht.build_ssl_context,
            research_http.build_ssl_context,
            providers_http.build_ssl_context,
            market_daily_evidence.build_ssl_context,
            fetch_kline_data.build_ssl_context,
            realtime_monitor.build_ssl_context,
            news_candidates.build_ssl_context,
            equity_valuation_check.build_ssl_context,
        ):
            ctx = builder()
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(ctx.options & flag, flag)

    def test_is_ssl_eof_error_and_cycle_safety(self) -> None:
        self.assertTrue(ht.is_ssl_eof_error(ssl.SSLEOFError(8, "EOF")))
        self.assertTrue(ht.is_ssl_eof_error(URLError(ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING"))))
        self.assertTrue(ht.is_ssl_eof_error(OSError("[SSL: UNEXPECTED_EOF_WHILE_READING] failed")))
        self.assertTrue(ht.is_ssl_eof_error(ssl.SSLError("EOF occurred in violation of protocol")))
        self.assertFalse(ht.is_ssl_eof_error(URLError("connection refused")))
        self.assertFalse(ht.is_ssl_eof_error(HTTPError("https://a.test", 429, "Too Many", None, None)))

        # Cyclic __cause__ chain must terminate cleanly
        a = OSError("outer")
        b = OSError("inner")
        a.__cause__ = b
        b.__cause__ = a
        self.assertFalse(ht.is_ssl_eof_error(a))

    def test_redact_secrets_urls_and_tokens(self) -> None:
        self.assertEqual(
            ht.redact_secrets("https://api.stlouisfed.org/fred?series_id=DGS10&api_key=secret999#top"),
            "https://api.stlouisfed.org/fred?series_id=DGS10&api_key=REDACTED#top",
        )
        self.assertEqual(
            ht.redact_secrets("https://api.eia.gov/v2/series?api_key=DEMO_KEY&limit=5"),
            "https://api.eia.gov/v2/series?api_key=DEMO_KEY&limit=5",
        )
        self.assertEqual(
            ht.redact_secrets("https://example.org/q?access_token=tok_abc&key=k123&token=t999"),
            "https://example.org/q?access_token=REDACTED&key=REDACTED&token=REDACTED",
        )
        self.assertEqual(
            ht.redact_secrets("Authorization: Bearer abcdef1234567890 failed with ghp_1234567890abcdef123456"),
            "Authorization: Bearer REDACTED failed with REDACTED",
        )
        # URL Basic Auth userinfo, OAuth fragment, Basic headers, and expanded secret keys
        self.assertEqual(
            ht.redact_secrets("https://alice:s3cr3t@api.example.org/v1/data?x=1"),
            "https://REDACTED@api.example.org/v1/data?x=1",
        )
        self.assertEqual(
            ht.redact_secrets("https://user:p@ssword@api.example.org/v1"),
            "https://REDACTED@api.example.org/v1",
        )
        # Query email must NOT be misclassified as URL userinfo
        self.assertEqual(
            ht.redact_secrets("https://example.org?contact=ops@example.org"),
            "https://example.org?contact=ops@example.org",
        )
        self.assertEqual(
            ht.redact_secrets("https://example.org/cb#access_token=oauth_tok_999&state=ok"),
            "https://example.org/cb#access_token=REDACTED&state=ok",
        )
        self.assertEqual(
            ht.redact_secrets("Authorization: Basic dXNlcjpwYXNz"),
            "Authorization: Basic REDACTED",
        )
        self.assertEqual(
            ht.redact_secrets("Basic dXNlcjpwYXNz=="),
            "Basic REDACTED",
        )
        self.assertEqual(
            ht.redact_secrets(
                "https://push.example/send?appToken=AT_111&client_secret=cs_222"
                "&api_secret=as_333&password=pw_444&passwd=pw_555&sendkey=SCT_666"
            ),
            "https://push.example/send?appToken=REDACTED&client_secret=REDACTED"
            "&api_secret=REDACTED&password=REDACTED&passwd=REDACTED&sendkey=REDACTED",
        )
        self.assertIs(ht.redact_url_secrets, ht.redact_secrets)


class TestHostRateLimiter(unittest.TestCase):
    def test_per_host_pacing_and_thread_safety(self) -> None:
        limiter = ht.HostRateLimiter(default_interval_s=0.0, host_intervals={"data.sec.gov": 0.25, "other.test": 0.10})
        self.assertEqual(limiter.interval_for("https://data.sec.gov/submissions/CIK0001.json"), 0.25)
        self.assertEqual(limiter.interval_for("https://unthrottled.example/x"), 0.0)

        # Deterministic clock: two immediate calls on same host sleep 0.25s; different host sleeps 0.0s
        sleeps: list[float] = []
        with mock.patch.object(ht.time, "monotonic", return_value=100.0), \
                mock.patch.object(ht.time, "sleep", side_effect=sleeps.append):
            self.assertEqual(limiter.wait("https://data.sec.gov/a"), 0.0)
            self.assertAlmostEqual(limiter.wait("https://data.sec.gov/b"), 0.25)
            self.assertAlmostEqual(limiter.wait("https://data.sec.gov/c"), 0.50)
            self.assertEqual(limiter.wait("https://other.test/a"), 0.0)
            self.assertEqual(limiter.wait("https://unthrottled.example/z"), 0.0)
        self.assertEqual([round(x, 2) for x in sleeps], [0.25, 0.50])

        # Multi-threaded pacing allocates strictly increasing slots without overlap
        mt_limiter = ht.HostRateLimiter(host_intervals={"data.sec.gov": 0.25})
        observed: list[float] = []
        lock = threading.Lock()

        def worker():
            w = mt_limiter.wait("https://data.sec.gov/item")
            with lock:
                observed.append(round(w, 2))

        with mock.patch.object(ht.time, "monotonic", return_value=50.0), \
                mock.patch.object(ht.time, "sleep"):
            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(sorted(observed), [0.0, 0.25, 0.50, 0.75])


class TestCurlReadAndFetchBytes(unittest.TestCase):
    def test_curl_read_binary_safe_flags_and_http_error_mapping(self) -> None:
        binary_payload = b"\x00\x89PNG\r\n\x1a\n\xff\xfe\x00binary"
        ok_proc = subprocess.CompletedProcess([], 0, binary_payload, b"")
        with mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run:
            got = ht.curl_read(
                "https://data.sec.gov/submissions/CIK0001045810.json",
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=10,
                max_bytes=4096,
                follow_redirects=False,
            )
        self.assertEqual(got, binary_payload)
        cmd = m_run.call_args.args[0]
        self.assertEqual(cmd[0], "/usr/bin/curl")
        self.assertEqual(cmd[cmd.index("--proto") + 1], "=https")
        self.assertEqual(cmd[cmd.index("--proto-redir") + 1], "=https")
        self.assertNotIn("--location", cmd)
        self.assertIn("--max-redirs", cmd)
        self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")
        self.assertIn("--dump-header", cmd)
        self.assertNotIn("-k", cmd)
        self.assertNotIn("--insecure", cmd)
        self.assertIn(f"User-Agent: {ht.DEFAULT_SEC_UA}", cmd)
        self.assertIn(f"From: {ht.DEFAULT_SEC_FROM}", cmd)

        # HTTP status error mapping from curl stderr + secret redaction
        err_proc = subprocess.CompletedProcess(
            [], 22, b"", b"curl: (22) The requested URL returned error: 429?api_key=topsecret"
        )
        with mock.patch.object(ht.subprocess, "run", return_value=err_proc):
            with self.assertRaises(HTTPError) as ctx:
                ht.curl_read("https://example.org/data?api_key=topsecret", timeout=5)
        self.assertEqual(ctx.exception.code, 429)
        self.assertNotIn("topsecret", str(ctx.exception.msg))
        self.assertNotIn("topsecret", str(ctx.exception.url))
        self.assertNotIn("topsecret", str(ctx.exception.filename))

        # Uppercase HTTPS scheme is accepted by curl_read & should_curl_fallback
        with mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_upper:
            self.assertEqual(ht.curl_read("HTTPS://DATA.SEC.GOV./submissions/CIK0001045810.json"), binary_payload)
        upper_cmd = m_upper.call_args.args[0]
        self.assertIn(f"User-Agent: {ht.DEFAULT_SEC_UA}", upper_cmd)
        self.assertTrue(ht.should_curl_fallback("HTTPS://example.org/x", "GET", ssl.SSLEOFError(8, "EOF")))

        # subprocess.TimeoutExpired -> TimeoutError without leaking Authorization header or URL secrets
        secret_bearer = "ghp_supersecretbearertoken987654"
        timeout_exc = subprocess.TimeoutExpired(
            cmd=["/usr/bin/curl", "-H", f"Authorization: Bearer {secret_bearer}", "https://api.github.com/r?token=qsec"],
            timeout=7.0,
        )
        with mock.patch.object(ht.subprocess, "run", side_effect=timeout_exc):
            with self.assertRaises(TimeoutError) as t_ctx:
                ht.curl_read(
                    "https://api.github.com/r?token=qsec",
                    headers={"Authorization": f"Bearer {secret_bearer}"},
                    timeout=5,
                )
        self.assertNotIn(secret_bearer, str(t_ctx.exception))
        self.assertNotIn("qsec", str(t_ctx.exception))
        self.assertIn("token=REDACTED", str(t_ctx.exception))
        self.assertIsNone(t_ctx.exception.__cause__)
        self.assertTrue(t_ctx.exception.__suppress_context__)

        # Reject insecure HTTP or oversized payload
        with self.assertRaises(ValueError):
            ht.curl_read("http://example.org/insecure")
        oversize = subprocess.CompletedProcess([], 0, b"x" * 100, b"")
        with mock.patch.object(ht.subprocess, "run", return_value=oversize):
            with self.assertRaises(ValueError):
                ht.curl_read("https://example.org/big", max_bytes=10)

    def test_fetch_with_receipt_enforces_max_bytes_and_follow_redirects_and_redacts_errors(self) -> None:
        url = "https://alice:pw123@example.org/doc?api_key=secret99"
        redir = "https://other.invalid/target?token=redir_secret"
        limiter = ht.HostRateLimiter(default_interval_s=0.0, host_intervals={})

        # 1. providers_http.fetch_with_receipt -> research_http.read enforces max_bytes & follow_redirects=False
        with mock.patch.object(
            research_http,
            "urlopen",
            return_value=_FakeStreamResp(b"0123456789ABCDEF", url=url),
        ):
            with self.assertRaisesRegex(ValueError, "exceeded 8 byte"):
                providers_http.fetch_with_receipt(
                    url, max_bytes=8, retries=0, rate_limiter=limiter
                )

        with mock.patch.object(
            research_http,
            "urlopen",
            return_value=_FakeStreamResp(b"ok", url=redir),
        ):
            with self.assertRaises(ValueError) as r_ctx:
                providers_http.fetch_with_receipt(
                    url, follow_redirects=False, retries=0, rate_limiter=limiter
                )
        self.assertIn("Refusing redirect", str(r_ctx.exception))
        self.assertNotIn("pw123", str(r_ctx.exception))
        self.assertNotIn("secret99", str(r_ctx.exception))
        self.assertNotIn("redir_secret", str(r_ctx.exception))

        # 2. Custom reader lacking follow_redirects parameter MUST raise TypeError when follow_redirects=False
        def legacy_reader(req, timeout=15):
            return b"0123456789"

        with self.assertRaises(TypeError):
            ht.fetch_with_receipt(
                url,
                follow_redirects=False,
                retries=0,
                rate_limiter=limiter,
                reader=legacy_reader,
            )

        # Custom reader lacking max_bytes still enforces max_bytes bound post-read
        with self.assertRaisesRegex(ValueError, "exceeded 4 byte"):
            ht.fetch_with_receipt(
                url,
                max_bytes=4,
                retries=0,
                rate_limiter=limiter,
                reader=legacy_reader,
            )

        # 3. read_request redacts HTTPError url/msg and fetch_bytes retries curl TimeoutExpired
        http_err = HTTPError(url, 403, f"Denied {url}", None, None)
        with self.assertRaises(HTTPError) as h_ctx:
            ht.fetch_with_receipt(
                url,
                retries=0,
                rate_limiter=limiter,
                opener=mock.Mock(side_effect=http_err),
            )
        self.assertNotIn("pw123", str(h_ctx.exception.url))
        self.assertNotIn("secret99", str(h_ctx.exception.url))
        self.assertNotIn("secret99", str(h_ctx.exception.msg))

        eof_err = URLError(ssl.SSLEOFError(8, "EOF"))
        timeout_exc = subprocess.TimeoutExpired(cmd=["/usr/bin/curl", url], timeout=5.0)
        ok_proc = subprocess.CompletedProcess([], 0, b"recovered-after-curl-timeout", b"")
        with mock.patch.object(ht.subprocess, "run", side_effect=[timeout_exc, ok_proc]) as m_curl, \
                mock.patch.object(ht.time, "sleep"):
            body, _ = ht.fetch_with_receipt(
                url,
                retries=1,
                backoff_base=0.1,
                rate_limiter=limiter,
                opener=mock.Mock(side_effect=[eof_err, eof_err]),
            )
        self.assertEqual(body, b"recovered-after-curl-timeout")
        self.assertEqual(m_curl.call_count, 2)

    def test_fetch_bytes_retries_429_503_and_ssl_eof_with_bounded_backoff_and_jitter(self) -> None:
        url = "https://data.sec.gov/submissions/CIK0001045810.json"
        limiter = ht.HostRateLimiter(default_interval_s=0.0, host_intervals={})

        # 1. 429 -> 503 -> 200 recovers within retries=2 with bounded backoff + jitter
        outcomes = [
            HTTPError(url, 429, "Too Many Requests", None, None),
            HTTPError(url, 503, "Service Unavailable", None, None),
            _FakeStreamResp(b'{"recovered": true}', url=url),
        ]
        delays: list[float] = []
        with mock.patch.object(ht.time, "sleep", side_effect=delays.append), \
                mock.patch.object(ht.random, "uniform", return_value=0.1):
            raw = ht.fetch_bytes(
                url,
                retries=2,
                backoff_base=0.5,
                rate_limiter=limiter,
                opener=mock.Mock(side_effect=outcomes),
            )
        self.assertEqual(raw, b'{"recovered": true}')
        # attempt 0: 0.5*1 + 0.1 = 0.6; attempt 1: 0.5*2 + 0.1 = 1.1
        self.assertEqual([round(d, 2) for d in delays], [0.6, 1.1])

        # 2. Deterministic 404 is NOT retried
        opener_404 = mock.Mock(side_effect=HTTPError(url, 404, "Not Found", None, None))
        with mock.patch.object(ht.time, "sleep") as m_sleep:
            with self.assertRaises(HTTPError):
                ht.fetch_bytes(url, retries=2, backoff_base=0.5, rate_limiter=limiter, opener=opener_404)
        self.assertEqual(opener_404.call_count, 1)
        m_sleep.assert_not_called()

        # 3. SSLEOFError automatically falls back to curl_read
        eof_err = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
        ok_proc = subprocess.CompletedProcess([], 0, b'{"via": "curl"}', b"")
        with mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run:
            got = ht.fetch_bytes(
                url,
                retries=0,
                rate_limiter=limiter,
                opener=mock.Mock(side_effect=eof_err),
            )
        self.assertEqual(got, b'{"via": "curl"}')
        m_run.assert_called_once()

        # 4. Persistent SSLEOFError when curl also fails triggers bounded retry loop
        eof_opener = mock.Mock(side_effect=[eof_err, _FakeStreamResp(b'{"retry_ok": 1}', url=url)])
        fail_proc = subprocess.CompletedProcess([], 35, b"", b"curl: (35) SSL connect error")
        eof_delays: list[float] = []
        with mock.patch.object(ht.subprocess, "run", return_value=fail_proc), \
                mock.patch.object(ht.time, "sleep", side_effect=eof_delays.append), \
                mock.patch.object(ht.random, "uniform", return_value=0.05):
            got2 = ht.fetch_bytes(url, retries=2, backoff_base=0.5, rate_limiter=limiter, opener=eof_opener)
        self.assertEqual(got2, b'{"retry_ok": 1}')
        self.assertEqual([round(d, 2) for d in eof_delays], [0.55])

        # 5. macOS SSLCertVerificationError falls back to curl; Linux does NOT
        cert_err = URLError(ssl.SSLCertVerificationError("certificate verify failed"))
        with mock.patch.object(ht.sys, "platform", "darwin"), \
                mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_mac_run:
            self.assertEqual(
                ht.fetch_bytes(url, retries=0, rate_limiter=limiter, opener=mock.Mock(side_effect=cert_err)),
                b'{"via": "curl"}',
            )
            m_mac_run.assert_called_once()

        with mock.patch.object(ht.sys, "platform", "linux"), \
                mock.patch.object(ht.subprocess, "run") as m_lin_run:
            with self.assertRaises(URLError):
                ht.fetch_bytes(url, retries=0, rate_limiter=limiter, opener=mock.Mock(side_effect=cert_err))
            m_lin_run.assert_not_called()

    def test_fetch_with_receipt_redacts_url_and_hashes_body(self) -> None:
        url = "https://example.org/series?api_key=secret_xyz"
        body = b'{"rate": 4.25}'
        limiter = ht.HostRateLimiter(default_interval_s=0.0, host_intervals={})
        fixed_now = datetime(2026, 12, 6, 16, 0, 0, tzinfo=timezone.utc)
        raw, receipt = ht.fetch_with_receipt(
            url,
            retries=0,
            rate_limiter=limiter,
            opener=mock.Mock(return_value=_FakeStreamResp(body, url=url)),
            now_fn=lambda: fixed_now,
        )
        self.assertEqual(raw, body)
        self.assertEqual(receipt.url, "https://example.org/series?api_key=REDACTED")
        self.assertEqual(receipt.received_at, fixed_now.isoformat())
        self.assertEqual(receipt.source_sha256, sha256(body).hexdigest())
        self.assertEqual(receipt.byte_length, len(body))
        self.assertEqual(receipt.as_dict()["byte_length"], len(body))


class TestAccessionCAS(unittest.TestCase):
    def test_key_normalization_and_path_traversal_rejection(self) -> None:
        self.assertEqual(
            ht.normalize_accession_key("sec:1045810:0001045810-26-000012"),
            "sec:0001045810:0001045810-26-000012",
        )
        self.assertEqual(
            ht.sec_accession_key(320193, "0000320193-26-000106"),
            "sec:0000320193:0000320193-26-000106",
        )
        self.assertEqual(ht.normalize_accession_key("hkex:12345678"), "hkex:12345678")
        self.assertEqual(ht.normalize_accession_key("cninfo:1225684282"), "cninfo:1225684282")
        self.assertEqual(ht.normalize_accession_key("tdnet:140120261203591571"), "tdnet:140120261203591571")

        for bad in (
            "",
            "nocolon",
            "SEC:0001045810:0001045810-26-000012",
            "sec:notacik:0001045810-26-000012",
            "sec:0001045810",
            "hkex:../escape",
            "hkex:a/b",
            "hkex:a\\b",
            "cninfo:.hidden",
            "cninfo:..",
            "cninfo:a..b",
            "cninfo:123.json.gz",
            "sec:١٢٣:0001045810-26-000012",
            "a:b:c:d:e:f:g",
            "../evil:123",
            "hkex:123 ",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ht.normalize_accession_key(bad)

    def test_write_read_determinism_idempotence_and_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            cas1 = ht.AccessionCAS(Path(tmp1) / "cas")
            cas2 = ht.AccessionCAS(Path(tmp2) / "cas")
            key = "sec:1045810:0001045810-26-000012"
            filing = {"form": "10-K", "cik": "0001045810", "eps_diluted": 4.12}
            url = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000012/nvda-10k.htm?api_key=secret123"
            stamp = "2026-12-06T20:15:00+08:00"

            rec1 = cas1.put_json(key, filing, url=url, received_at_cst=stamp, metadata={"ticker": "NVDA"})
            rec2 = cas2.put_json(
                "sec:0001045810:0001045810-26-000012",
                filing,
                url=url,
                received_at_cst=stamp,
                metadata={"ticker": "NVDA"},
            )

            # Stored as deterministic .json.gz with mtime=0 and redacted URL
            self.assertTrue(rec1.path.name.endswith(".json.gz"))
            disk1 = rec1.path.read_bytes()
            disk2 = rec2.path.read_bytes()
            self.assertEqual(disk1, disk2)
            self.assertEqual(disk1[:2], b"\x1f\x8b")
            self.assertEqual(disk1[4:8], b"\x00\x00\x00\x00")  # RFC 1952 MTIME == 0
            self.assertNotIn("secret123", rec1.url)
            self.assertIn("api_key=REDACTED", rec1.url)
            self.assertEqual(rec1.received_at_cst, stamp)
            self.assertEqual(rec1.sha256, sha256(canonical_bytes(filing)).hexdigest())
            self.assertEqual(cas1.get_json("sec:0001045810:0001045810-26-000012"), filing)

            # Re-putting identical payload at a later timestamp is a strict idempotent no-op
            again = cas1.put_json(key, filing, url=url, received_at_cst="2026-12-07T08:00:00+08:00")
            self.assertEqual(again.received_at_cst, stamp)
            self.assertEqual(rec1.path.read_bytes(), disk1)

            # Attempting to overwrite an immutable accession with DIFFERENT content MUST fail
            with self.assertRaisesRegex(ValueError, "Immutable accession"):
                cas1.put_json(key, {**filing, "eps_diluted": 9.99}, url=url)
            self.assertEqual(cas1.get_json(key), filing)

            # Binary bytes payload (e.g., PDF filing) round-trips bit-for-bit
            pdf_bytes = b"%PDF-1.7\n\x00\xff\xfeimmutable-hkex-pdf"
            hk_rec = cas1.put_bytes(
                "hkex:9215001",
                pdf_bytes,
                url="https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1206/doc.pdf",
                received_at_cst=stamp,
            )
            self.assertEqual(hk_rec.raw_bytes, pdf_bytes)
            self.assertEqual(cas1.get_bytes("hkex:9215001"), pdf_bytes)
            self.assertEqual(hk_rec.as_receipt().source_sha256, sha256(pdf_bytes).hexdigest())
            self.assertEqual(cas1.keys(), ["hkex:9215001", "sec:0001045810:0001045810-26-000012"])

    def test_get_or_fetch_fetches_once_and_never_refetches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cas = ht.AccessionCAS(tmp)
            fetcher = mock.Mock(return_value=b'{"announcement":"dividend"}')
            url = "https://static.cninfo.com.cn/finalpage/2026-12-06/1225684282.pdf"

            first = cas.get_or_fetch("cninfo:1225684282", url, as_json=True, fetcher=fetcher)
            second = cas.get_or_fetch("cninfo:1225684282", url, as_json=True, fetcher=fetcher)
            self.assertEqual(fetcher.call_count, 1)
            self.assertEqual(first.sha256, second.sha256)
            self.assertEqual(second.as_json(), {"announcement": "dividend"})

    def test_tamper_detection_catches_payload_metadata_corrupt_gzip_and_key_swap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cas = ht.AccessionCAS(tmp)
            rec_a = cas.put_json(
                "hkex:111",
                {"title": "Announcement A"},
                url="https://www1.hkexnews.hk/a.pdf",
                received_at_cst="2026-12-06T18:00:00+08:00",
            )
            rec_b = cas.put_json(
                "hkex:222",
                {"title": "Announcement B"},
                url="https://www1.hkexnews.hk/b.pdf",
                received_at_cst="2026-12-06T18:05:00+08:00",
            )
            orig_a = rec_a.path.read_bytes()

            # 1. Corrupt gzip stream
            rec_a.path.write_bytes(orig_a[:-4] + b"\xff\xff\xff\xff")
            with self.assertRaisesRegex(ValueError, "Corrupted"):
                cas.verify("hkex:111")

            # 2. Mutate payload inside valid gzip without updating digests
            env = json.loads(gzip.decompress(orig_a).decode("utf-8"))
            tampered_payload = {**env, "payload": {"title": "Tampered"}}
            rec_a.path.write_bytes(compress_json_gz(canonical_bytes(tampered_payload)))
            with self.assertRaisesRegex(ValueError, "tamper"):
                cas.get("hkex:111")

            # 3. Mutate metadata (url) while keeping payload identical
            tampered_meta = {**env, "url": "https://evil.invalid/a.pdf"}
            rec_a.path.write_bytes(compress_json_gz(canonical_bytes(tampered_meta)))
            with self.assertRaisesRegex(ValueError, "tamper"):
                cas.get("hkex:111")

            # 4. Recompute envelope_sha256 but break payload sha256
            bad_sha = {k: v for k, v in env.items() if k != "envelope_sha256"}
            bad_sha["payload"] = {"title": "Forged"}
            bad_sha["envelope_sha256"] = sha256(canonical_bytes(bad_sha)).hexdigest()
            rec_a.path.write_bytes(compress_json_gz(canonical_bytes(bad_sha)))
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                cas.get("hkex:111")

            # 5. Copy valid file for hkex:222 over hkex:111 (key-swap attack)
            rec_a.path.write_bytes(rec_b.path.read_bytes())
            with self.assertRaisesRegex(ValueError, "key mismatch"):
                cas.get("hkex:111")

    def test_cross_instance_os_link_race_enforces_immutability_fsync_and_size_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cas_a = ht.AccessionCAS(tmp)
            cas_b = ht.AccessionCAS(tmp)
            key_conflict = "hkex:race_conflict"
            key_idem = "hkex:race_idem"
            url = "https://www1.hkexnews.hk/race.pdf"
            stamp_a = "2026-12-06T18:00:00+08:00"
            stamp_b = "2026-12-06T19:00:00+08:00"

            # 1. Conflicting cross-instance race: cas_a publishes right before cas_b's os.link
            real_link = os.link
            events: list[str] = []
            real_fsync = os.fsync
            injected = {"conflict": False, "idem": False}

            def spy_fsync(fd):
                events.append("fsync")
                return real_fsync(fd)

            def racing_link(src, dst):
                events.append("link")
                if not injected["conflict"] and str(dst).endswith("race_conflict.json.gz"):
                    injected["conflict"] = True
                    cas_a.put_json(key_conflict, {"v": "winner"}, url=url, received_at_cst=stamp_a)
                elif not injected["idem"] and str(dst).endswith("race_idem.json.gz"):
                    injected["idem"] = True
                    cas_a.put_json(key_idem, {"v": "same"}, url=url, received_at_cst=stamp_a)
                return real_link(src, dst)

            with mock.patch.object(ht.os, "fsync", side_effect=spy_fsync), \
                    mock.patch.object(ht.os, "link", side_effect=racing_link):
                with self.assertRaisesRegex(ValueError, "Immutable accession"):
                    cas_b.put_json(key_conflict, {"v": "loser"}, url=url, received_at_cst=stamp_b)

                # Winner's content is untouched and no temporary files leak
                self.assertEqual(cas_a.get_json(key_conflict), {"v": "winner"})
                self.assertEqual(list(Path(tmp).rglob(".tmp_acc_*")), [])
                # fsync ran before link
                self.assertIn("fsync", events)
                self.assertLess(events.index("fsync"), events.index("link"))

                # 2. Identical cross-instance race returns winner's record & preserves original timestamp
                idem_rec = cas_b.put_json(key_idem, {"v": "same"}, url=url, received_at_cst=stamp_b)
                self.assertEqual(idem_rec.received_at_cst, stamp_a)
                self.assertEqual(list(Path(tmp).rglob(".tmp_acc_*")), [])

            # 3. Decompressed payload size limit catches gzip-bomb / oversized envelopes on read
            tight_cas = ht.AccessionCAS(tmp, max_envelope_bytes=256)
            cas_a.put_json("hkex:big", {"blob": "A" * 1000}, url=url, received_at_cst=stamp_a)
            with self.assertRaisesRegex(ValueError, "decompressed limit"):
                tight_cas.get("hkex:big")


class TestShimsAndWiredCallers(unittest.TestCase):
    def test_shims_export_all_backward_compatible_symbols(self) -> None:
        for sym in ("MAX_RESPONSE_BYTES", "build_ssl_context", "is_ssl_eof_error", "curl_read", "read"):
            self.assertTrue(hasattr(research_http, sym), f"research_http missing {sym}")
        self.assertIs(research_http.build_ssl_context, ht.build_ssl_context)
        self.assertIs(research_http.is_ssl_eof_error, ht.is_ssl_eof_error)

        for sym in (
            "PRICE_BASIS_VALUES",
            "DEFAULT_UA",
            "DEFAULT_SEC_UA",
            "SEC_USER_AGENT",
            "sec_user_agent",
            "is_sec_host",
            "build_headers",
            "build_ssl_context",
            "is_ssl_eof_error",
            "redact_secrets",
            "redact_url_secrets",
            "HostRateLimiter",
            "_LIMITER",
            "FetchReceipt",
            "fetch_bytes",
            "fetch_with_receipt",
            "fetch_json",
            "curl_read",
            "AccessionCAS",
        ):
            self.assertTrue(hasattr(providers_http, sym), f"providers.http missing {sym}")
        self.assertIs(providers_http.FetchReceipt, ht.FetchReceipt)
        self.assertIs(providers_http.HostRateLimiter, ht.HostRateLimiter)
        self.assertIs(providers_http.AccessionCAS, ht.AccessionCAS)

    def test_issuer_news_uses_hardened_ssl_context_and_curl_fallback_on_eof(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        url = issuer_news.SEC + "CIK0001045810.json"
        payload = json.dumps({
            "cik": "0001045810",
            "tickers": ["NVDA"],
            "name": "NVIDIA CORP",
            "filings": {"files": [], "recent": {
                "acceptanceDateTime": [], "accessionNumber": [], "primaryDocument": [], "form": [],
            }},
        }).encode()
        start = datetime.fromisoformat("2026-12-03T08:00:00+08:00")
        end = datetime.fromisoformat("2026-12-03T23:00:00+08:00")

        # 1. Normal path passes hardened SSLContext and SEC email headers
        with mock.patch.object(issuer_news, "urlopen", return_value=_FakeStreamResp(payload, url=url)) as m_open:
            _, receipts, complete, issue = issuer_news.query("us_stock:NVDA@0001045810", start, end, 4)
        self.assertTrue(complete)
        self.assertIsNone(issue)
        self.assertEqual(len(receipts), 1)
        req_sent = m_open.call_args.args[0]
        hdrs = {k.lower(): v for k, v in req_sent.header_items()}
        self.assertIn("@", hdrs["user-agent"])
        self.assertIn("@", hdrs["from"])
        ctx = m_open.call_args.kwargs.get("context")
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.options & flag, flag)

        # 2. SSLEOFError falls back cleanly to non-redirecting curl_read (--dump-header, no --location)
        eof_err = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
        ok_proc = subprocess.CompletedProcess([], 0, payload, b"")
        with mock.patch.object(issuer_news, "urlopen", side_effect=eof_err), \
                mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run:
            _, receipts2, complete2, issue2 = issuer_news.query("us_stock:NVDA@0001045810", start, end, 4)
        self.assertTrue(complete2)
        self.assertIsNone(issue2)
        self.assertEqual(len(receipts2), 1)
        cmd = m_run.call_args.args[0]
        self.assertNotIn("--location", cmd)
        self.assertIn("--max-redirs", cmd)
        self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")
        self.assertIn("--dump-header", cmd)

    def test_equity_annual_evidence_downloader_uses_hardened_ssl_and_curl_fallback(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        url = "https://data.sec.gov/submissions/CIK0001045810.json"
        fast_limiter = ht.HostRateLimiter(default_interval_s=0.0, host_intervals={})
        dl = equity_annual_evidence.Downloader(rate_limiter=fast_limiter)

        # Normal path passes hardened SSLContext + SEC headers
        with mock.patch.object(
            equity_annual_evidence,
            "urlopen",
            return_value=_FakeStreamResp(b'{"cik": 1045810}', url=url),
        ) as m_open:
            self.assertEqual(dl(url), b'{"cik": 1045810}')
        ctx = m_open.call_args.kwargs.get("context")
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.options & flag, flag)
        hdrs = {k.lower(): v for k, v in m_open.call_args.args[0].header_items()}
        self.assertIn("@", hdrs["user-agent"])
        self.assertIn("@", hdrs["from"])

        # SSLEOFError falls back via unified curl_read
        eof_err = URLError(ssl.SSLEOFError(8, "EOF occurred in violation of protocol"))
        ok_proc = subprocess.CompletedProcess([], 0, b'{"via": "curl"}', b"")
        with mock.patch.object(equity_annual_evidence, "urlopen", side_effect=eof_err), \
                mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run:
            self.assertEqual(dl(url), b'{"via": "curl"}')
        m_run.assert_called_once()

    def test_fetch_kline_data_passes_hardened_ssl_context_and_enforces_sec_headers(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        opener = mock.Mock(return_value=_FakeStreamResp(b"DATE,CLOSE\n2026-12-06,20.0\n"))
        client = fetch_kline_data.RateLimitedHttpClient(retries=0, opener=opener)

        # Non-SEC HTTPS host passes hardened SSLContext & preserves Chrome UA
        text = client.request_text("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv")
        self.assertIn("20.0", text)
        ctx = opener.call_args.kwargs.get("context")
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.options & flag, flag)
        hdrs = {k.lower(): v for k, v in opener.call_args.args[0].header_items()}
        self.assertEqual(hdrs["user-agent"], fetch_kline_data.USER_AGENT)

        # SEC host enforces email-bearing User-Agent + From
        sec_opener = mock.Mock(return_value=_FakeStreamResp(b'{"ok":true}'))
        sec_client = fetch_kline_data.RateLimitedHttpClient(retries=0, opener=sec_opener)
        self.assertEqual(sec_client.request_text("https://data.sec.gov/test.json"), '{"ok":true}')
        sec_hdrs = {k.lower(): v for k, v in sec_opener.call_args.args[0].header_items()}
        self.assertIn("@", sec_hdrs["user-agent"])
        self.assertIn("@", sec_hdrs["from"])

        # SSLEOFError falls back to curl_read cleanly
        eof_err = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF"))
        eof_client = fetch_kline_data.RateLimitedHttpClient(retries=0, opener=mock.Mock(side_effect=eof_err))
        ok_proc = subprocess.CompletedProcess([], 0, b"via-curl-kline", b"")
        with mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run:
            self.assertEqual(eof_client.request_text("https://cdn.cboe.com/vix.csv"), "via-curl-kline")
        m_run.assert_called_once()

    def test_deduplicated_callers_use_unified_transport_and_sec_ua(self) -> None:
        # 1. microsoft_ir_receipt uses unified sec_user_agent()
        self.assertEqual(microsoft_ir_receipt.USER_AGENT, ht.sec_user_agent())
        self.assertIn("@", microsoft_ir_receipt.USER_AGENT)

        # 2. realtime_monitor._build_request_headers honors GIR_SEC_USER_AGENT & _urlopen_https supports stubs without context
        with mock.patch.dict(os.environ, {"GIR_SEC_USER_AGENT": "MonitorDesk/2.0 (desk@monitor.example)"}):
            rm_hdrs = realtime_monitor._build_request_headers("https://data.sec.gov./submissions/CIK0001045810.json")
            self.assertEqual(rm_hdrs["User-Agent"], "MonitorDesk/2.0 (desk@monitor.example)")
            self.assertEqual(rm_hdrs["From"], ht.DEFAULT_SEC_FROM)

        def stub_no_context(req, timeout=10):
            return _FakeStreamResp(b"<ok/>", url=req.full_url)

        with mock.patch("urllib.request.urlopen", side_effect=stub_no_context):
            self.assertEqual(realtime_monitor._http_get_bytes("https://example.org/feed.xml", timeout=5), b"<ok/>")

        # 3. news_candidates._search_focus (SZSE_LIST) passes hardened SSLContext via read_request
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        szse_payload = json.dumps({"announceCount": 0, "data": []}).encode()
        with mock.patch.object(
            news_candidates,
            "urlopen",
            return_value=_FakeStreamResp(szse_payload, url=news_candidates.SZSE_LIST),
        ) as m_szse:
            now = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
            _, items, issue, _ = news_candidates._search_focus("szse_fund:159509", None, now, 5)
        self.assertEqual(items, [])
        self.assertIsNone(issue)
        ctx = m_szse.call_args.kwargs.get("context")
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.options & flag, flag)


class TestTrackDTransportHardening(unittest.TestCase):
    def test_host_rate_limiter_parent_suffix_matching_and_shared_bucket(self) -> None:
        limiter = ht.HostRateLimiter(
            default_interval_s=0.05,
            host_intervals={
                "substack.com": 0.40,
                "special.substack.com": 0.15,
            },
        )
        # Exact host takes precedence over parent suffix
        self.assertEqual(limiter.interval_for("https://special.substack.com/feed"), 0.15)
        # Subdomain walks parent domain suffix to match "substack.com"
        self.assertEqual(limiter.interval_for("https://stayathomemacro.substack.com/feed"), 0.40)
        self.assertEqual(limiter.interval_for("https://a.b.substack.com/feed"), 0.40)
        # Unrelated host falls back to default
        self.assertEqual(limiter.interval_for("https://other-substack.com/feed"), 0.05)

        # Two different *.substack.com hosts share the "substack.com" pacing bucket
        sleeps: list[float] = []
        with mock.patch.object(ht.time, "monotonic", return_value=10.0), \
                mock.patch.object(ht.time, "sleep", side_effect=sleeps.append):
            self.assertEqual(limiter.wait("https://kyla.substack.com/feed"), 0.0)
            self.assertAlmostEqual(limiter.wait("https://stayathomemacro.substack.com/feed"), 0.40)
        self.assertEqual([round(s, 2) for s in sleeps], [0.40])

    def test_curl_read_no_redirect_captures_dump_header_and_raises_http_error_with_location(self) -> None:
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                def fake_run(cmd, capture_output=True, timeout=None):
                    self.assertNotIn("--location", cmd)
                    self.assertIn("--max-redirs", cmd)
                    self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")
                    hdr_file = Path(cmd[cmd.index("--dump-header") + 1])
                    # Include proxy CONNECT preamble to ensure final HTTP response block is parsed
                    hdr_file.write_bytes(
                        b"HTTP/1.1 200 Connection established\r\n\r\n"
                        + f"HTTP/2 {code} Redirect\r\nLocation: https://target.example/new\r\nX-Test: 1\r\n\r\n".encode()
                    )
                    return subprocess.CompletedProcess(cmd, 0, b"redirect body", b"")

                with mock.patch.object(ht.subprocess, "run", side_effect=fake_run):
                    with self.assertRaises(HTTPError) as ctx:
                        ht.curl_read("https://source.example/old", follow_redirects=False)
                self.assertEqual(ctx.exception.code, code)
                self.assertEqual(ctx.exception.headers.get("Location"), "https://target.example/new")

    def test_dns_rebinding_protection_and_pinning_https_connection(self) -> None:
        def fake_addrinfo_list(ips: list[str]):
            return [(2, 1, 6, "", (ip, 443)) for ip in ips]

        # Valid public IPv4 & IPv6 pass
        with mock.patch.object(
            ht.socket, "getaddrinfo", return_value=fake_addrinfo_list(["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
        ):
            self.assertEqual(
                ht.resolve_and_validate_public_ips("example.org", 443),
                ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"],
            )

        # Private, loopback, link-local, CGNAT 100.64.0.0/10, multicast, reserved, and mixed records blocked
        for bad_ips in (
            ["127.0.0.1"],
            ["10.0.0.1"],
            ["192.168.1.5"],
            ["169.254.169.254"],
            ["100.64.0.1"],
            ["100.127.255.254"],
            ["224.0.0.1"],
            ["::1"],
            ["fe80::1"],
            ["::ffff:127.0.0.1"],
            ["93.184.216.34", "10.0.0.5"],  # mixed DNS rebinding record!
        ):
            with self.subTest(bad_ips=bad_ips):
                with mock.patch.object(ht.socket, "getaddrinfo", return_value=fake_addrinfo_list(bad_ips)):
                    with self.assertRaisesRegex(ValueError, "non-public IP"):
                        ht.resolve_and_validate_public_ips("rebind.example", 443)

        # PinningHTTPSConnection connects to resolved IP directly and preserves SNI server_hostname
        fake_raw_sock = mock.MagicMock()
        fake_tls_sock = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.wrap_socket.return_value = fake_tls_sock
        conn = ht.PinningHTTPSConnection("public.api.bsky.app", 443, context=fake_ctx)
        with mock.patch.object(ht.socket, "getaddrinfo", return_value=fake_addrinfo_list(["93.184.216.34"])), \
                mock.patch.object(ht.socket, "create_connection", return_value=fake_raw_sock) as m_conn:
            conn.connect()
        m_conn.assert_called_once_with(("93.184.216.34", 443), conn.timeout, conn.source_address)
        fake_ctx.wrap_socket.assert_called_once_with(fake_raw_sock, server_hostname="public.api.bsky.app")
        self.assertIs(conn.sock, fake_tls_sock)

        # PinningHTTPSHandler uses PinningHTTPSConnection
        handler = ht.PinningHTTPSHandler()
        with mock.patch.object(handler, "do_open", return_value="ok") as m_do_open:
            req = ht.Request("https://example.org/data")
            self.assertEqual(handler.https_open(req), "ok")
        self.assertIs(m_do_open.call_args.args[0], ht.PinningHTTPSConnection)

    def test_l4_sunset_endpoint_guard_blocks_fetch_bytes_and_read_request(self) -> None:
        sunset_url = "https://cdn.cboe.com/api/global/us_indices/daily_prices/COR1M_History.csv"
        limiter = ht.HostRateLimiter(default_interval_s=0.0, host_intervals={})
        opener = mock.Mock(return_value=_FakeStreamResp(b"ok", url=sunset_url))

        with self.assertRaisesRegex(ValueError, "L4 sunset"):
            ht.fetch_bytes(sunset_url, retries=2, rate_limiter=limiter, opener=opener)
        with self.assertRaisesRegex(ValueError, "L4 sunset"):
            ht.read_request(ht.Request(sunset_url), opener=opener)
        with self.assertRaisesRegex(ValueError, "L4 sunset"):
            ht.receive_strict(sunset_url, opener=opener)
        opener.assert_not_called()

        # Opt-out works when explicitly requested
        body = ht.fetch_bytes(sunset_url, retries=0, rate_limiter=limiter, opener=opener, allow_sunset=True)
        self.assertEqual(body, b"ok")
        opener.assert_called_once()

    def test_sec_hosts_share_single_default_rate_limit_bucket(self) -> None:
        limiter = ht.HostRateLimiter()
        self.assertEqual(limiter.interval_for("https://data.sec.gov/submissions/CIK0001045810.json"), 0.25)
        self.assertEqual(limiter.interval_for("https://www.sec.gov/files/company_tickers.json"), 0.25)
        self.assertEqual(limiter.interval_for("https://sec.gov/Archives/edgar/data/1/a.htm"), 0.25)
        sleeps: list[float] = []
        with mock.patch.object(ht.time, "monotonic", return_value=200.0), \
                mock.patch.object(ht.time, "sleep", side_effect=sleeps.append):
            self.assertEqual(limiter.wait("https://data.sec.gov/a"), 0.0)
            self.assertAlmostEqual(limiter.wait("https://www.sec.gov/b"), 0.25)
        self.assertEqual([round(s, 2) for s in sleeps], [0.25])

    def test_pinned_read_request_passes_curl_resolve_and_blocks_dns_rebinding_on_fallback(self) -> None:
        url = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
        eof_err = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF"))
        ok_proc = subprocess.CompletedProcess([], 0, b'{"feed":[]}', b"")

        # 1. pin_public_ip=True passes --resolve host:443:pinned_ip and disables redirects on curl fallback
        with mock.patch.object(
            ht.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]
        ), mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run:
            body = ht.read_request(
                ht.Request(url),
                opener=mock.Mock(side_effect=eof_err),
                pin_public_ip=True,
                follow_redirects=True,
            )
        self.assertEqual(body, b'{"feed":[]}')
        cmd = m_run.call_args.args[0]
        self.assertIn("--resolve", cmd)
        self.assertEqual(cmd[cmd.index("--resolve") + 1], "public.api.bsky.app:443:93.184.216.34")
        self.assertNotIn("--location", cmd)
        self.assertIn("--max-redirs", cmd)
        self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")

        # 2. PinningHTTPSHandler-backed opener automatically triggers pinned curl fallback (IPv6 bracketed)
        pinned_director = ht.build_opener(ht.PinningHTTPSHandler())
        with mock.patch.object(ht.PinningHTTPSHandler, "https_open", side_effect=eof_err), \
                mock.patch.object(
                    ht.socket,
                    "getaddrinfo",
                    return_value=[(10, 1, 6, "", ("2606:2800:220:1:248:1893:25c8:1946", 443, 0, 0))],
                ), \
                mock.patch.object(ht.subprocess, "run", return_value=ok_proc) as m_run_v6:
            body_v6 = ht.read_request(ht.Request(url), opener=pinned_director.open)
        self.assertEqual(body_v6, b'{"feed":[]}')
        cmd_v6 = m_run_v6.call_args.args[0]
        self.assertEqual(
            cmd_v6[cmd_v6.index("--resolve") + 1],
            "public.api.bsky.app:443:[2606:2800:220:1:248:1893:25c8:1946]",
        )

        # 3. DNS rebinding to private IP on TLS EOF fallback MUST raise ValueError and never call curl
        with mock.patch.object(
            ht.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]
        ), mock.patch.object(ht.subprocess, "run") as m_run_blocked:
            with self.assertRaisesRegex(ValueError, "non-public IP"):
                ht.read_request(
                    ht.Request(url),
                    opener=mock.Mock(side_effect=eof_err),
                    pin_public_ip=True,
                )
        m_run_blocked.assert_not_called()

        # 4. Direct curl_read rejects non-public resolve_ip
        with self.assertRaisesRegex(ValueError, "non-public resolve_ip"):
            ht.curl_read(url, resolve_ip="10.0.0.1")


if __name__ == "__main__":
    unittest.main()

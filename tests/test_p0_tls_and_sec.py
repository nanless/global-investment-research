"""Regression tests for Phase P0-B: OpenSSL 3.6 EOF hardening, SEC transport & monitor timestamps."""

from __future__ import annotations

from datetime import datetime
import os
import ssl
import subprocess
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.request import Request

from scripts import edition_disclosures, equity_valuation_check, news_candidates, realtime_monitor as rm, research_http
from scripts.providers import http as providers_http, market_daily_evidence as market


def _cst(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=rm.CST)


def _tick(
    symbol: str,
    last: float,
    change_pct: float,
    *,
    prev_close: float | None = None,
    timestamp: str = "",
    source: str = "sina",
) -> rm.QuoteTick:
    if prev_close is None:
        denom = 1.0 + change_pct / 100.0
        prev_close = round(last / denom, 4) if denom else last
    return rm.QuoteTick(
        symbol=symbol,
        name=symbol,
        last=last,
        prev_close=prev_close,
        change_pct=change_pct,
        timestamp=timestamp,
        source=source,
    )


class TestTlsOpenSsl36AndCurlFallback(unittest.TestCase):
    def test_build_ssl_context_enables_ignore_unexpected_eof_and_verification(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        for builder in (
            research_http.build_ssl_context,
            providers_http.build_ssl_context,
            market.build_ssl_context,
            edition_disclosures.build_ssl_context,
            equity_valuation_check.build_ssl_context,
            news_candidates.build_ssl_context,
            rm.build_ssl_context,
        ):
            ctx = builder()
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(ctx.options & flag, flag)

    def test_research_http_passes_hardened_ssl_context_and_falls_back_on_ssl_eof(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        req = Request("https://data.sec.gov/submissions/CIK0001045810.json", headers={"User-Agent": providers_http.DEFAULT_SEC_UA})

        # 1. Normal HTTPS read passes hardened SSLContext
        resp = mock.MagicMock()
        resp.geturl.return_value = req.full_url
        resp.read.return_value = b'{"ok": true}'
        cm = mock.MagicMock()
        cm.__enter__.return_value = resp
        with mock.patch.object(research_http, "urlopen", return_value=cm) as m_open:
            self.assertEqual(research_http.read(req, 5), b'{"ok": true}')
            ctx = m_open.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.options & flag, flag)

        # 2. Curl fallback triggers on direct SSLEOFError, URLError(SSLEOFError), and UNEXPECTED_EOF message
        eof_errors = (
            ssl.SSLEOFError(8, "EOF occurred in violation of protocol (_ssl.c:1016)"),
            URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol")),
            URLError(ssl.SSLError("[SSL: UNEXPECTED_EOF_WHILE_READING] unexpected eof")),
        )
        ok_proc = subprocess.CompletedProcess([], 0, b'{"via": "curl"}', b"")
        for err in eof_errors:
            with self.subTest(err=type(err).__name__):
                with mock.patch.object(research_http, "urlopen", side_effect=err), \
                        mock.patch.object(research_http.subprocess, "run", return_value=ok_proc) as m_run:
                    self.assertEqual(research_http.read(req, 5), b'{"via": "curl"}')
                    cmd = m_run.call_args.args[0]
                    self.assertEqual(cmd[0], "/usr/bin/curl")
                    self.assertIn("--proto", cmd)
                    self.assertIn("--proto-redir", cmd)
                    self.assertNotIn("-k", cmd)
                    self.assertIn(f"User-agent: {providers_http.DEFAULT_SEC_UA}", cmd)

        # 3. SSLEOFError raised mid-stream during response.read() also triggers curl fallback
        resp_mid = mock.MagicMock()
        resp_mid.geturl.return_value = req.full_url
        resp_mid.read.side_effect = ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
        cm_mid = mock.MagicMock()
        cm_mid.__enter__.return_value = resp_mid
        with mock.patch.object(research_http, "urlopen", return_value=cm_mid), \
                mock.patch.object(research_http.subprocess, "run", return_value=ok_proc) as m_run:
            self.assertEqual(research_http.read(req, 5), b'{"via": "curl"}')
            m_run.assert_called_once()

        # 4. Non-EOF connection error does NOT trigger curl fallback
        with mock.patch.object(research_http, "urlopen", side_effect=URLError("connection refused")), \
                mock.patch.object(research_http.subprocess, "run") as m_run:
            with self.assertRaises(URLError):
                research_http.read(req, 5)
            m_run.assert_not_called()

    def test_market_daily_evidence_receive_uses_ssl_context_and_falls_back_on_ssl_eof(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        url = "https://data.sec.gov/submissions/CIK0001045810.json"
        payload = b'{"cik": "0001045810"}'

        # Normal path passes hardened SSLContext
        resp = mock.MagicMock()
        resp.geturl.return_value = url
        resp.status = 200
        resp.headers = {"Content-Length": str(len(payload))}
        resp.read1.side_effect = [payload, b""]
        cm = mock.MagicMock()
        cm.__enter__.return_value = resp
        with mock.patch.object(market, "urlopen", return_value=cm) as m_open:
            raw, receipt = market.receive(url, timeout=10, max_bytes=1024)
            self.assertEqual(raw, payload)
            self.assertEqual(receipt.url, url)
            ctx = m_open.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.options & flag, flag)

        # SSLEOFError falls back to non-redirecting curl (--max-redirs 0)
        eof_err = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
        ok_proc = subprocess.CompletedProcess([], 0, payload, b"")
        with mock.patch.object(market, "urlopen", side_effect=eof_err), \
                mock.patch.object(research_http.subprocess, "run", return_value=ok_proc) as m_run:
            raw, receipt = market.receive(url, timeout=10, max_bytes=1024)
            self.assertEqual(raw, payload)
            self.assertEqual(receipt.byte_length, len(payload))
            cmd = m_run.call_args.args[0]
            self.assertIn("--max-redirs", cmd)
            self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")

    def test_news_candidates_and_realtime_monitor_pass_hardened_ssl_context(self) -> None:
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)

        # news_candidates._public_bytes
        sec_url = news_candidates.PUBLIC_SEARCHES["sec_current_8k"].url
        resp = mock.MagicMock()
        resp.geturl.return_value = sec_url
        resp.headers = {}
        resp.read.return_value = b"<feed/>"
        cm = mock.MagicMock()
        cm.__enter__.return_value = resp
        with mock.patch.object(news_candidates, "urlopen", return_value=cm) as m_open:
            self.assertEqual(news_candidates._public_bytes(sec_url, timeout=5, max_bytes=1024), b"<feed/>")
            ctx = m_open.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.options & flag, flag)

        # news_candidates._public_bytes falls back to research_http.curl_read on SSLEOFError
        eof_err = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
        ok_proc = subprocess.CompletedProcess([], 0, b"<feed-curl/>", b"")
        with mock.patch.object(news_candidates, "urlopen", side_effect=eof_err), \
                mock.patch.object(research_http.subprocess, "run", return_value=ok_proc) as m_nc_run:
            self.assertEqual(news_candidates._public_bytes(sec_url, timeout=5, max_bytes=1024), b"<feed-curl/>")
            cmd = m_nc_run.call_args.args[0]
            self.assertEqual(cmd[0], "/usr/bin/curl")
            self.assertIn("--max-redirs", cmd)
            self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")

        # realtime_monitor._http_get_bytes
        rm_resp = mock.MagicMock()
        rm_resp.read.return_value = b"<rss/>"
        rm_cm = mock.MagicMock()
        rm_cm.__enter__.return_value = rm_resp
        with mock.patch("urllib.request.urlopen", return_value=rm_cm) as m_rm_open:
            self.assertEqual(rm._http_get_bytes("https://www.sec.gov/news/pressreleases.rss", timeout=5), b"<rss/>")
            ctx = m_rm_open.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.options & flag, flag)


class TestSecUserAgentCompliance(unittest.TestCase):
    def test_sec_user_agent_contains_contact_email_across_all_transports(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIR_SEC_USER_AGENT", None)

            # 1. providers/http
            self.assertIn("@", providers_http.DEFAULT_SEC_UA)
            hdrs = providers_http.build_headers("https://data.sec.gov/submissions/CIK0001045810.json")
            self.assertIn("@", hdrs["User-Agent"])
            self.assertIn("@", hdrs.get("From", ""))

            # Even if extra tries to supply a non-email User-Agent for sec.gov, enforce email
            guarded = providers_http.build_headers(
                "https://www.sec.gov/files/company_tickers.json",
                {"User-Agent": "Mozilla/5.0"},
            )
            self.assertIn("@", guarded["User-Agent"])

            # 2. realtime_monitor
            self.assertIn("@", rm.USER_AGENT)
            captured_rm: list[Request] = []

            def fake_rm_open(req, timeout=10, context=None):
                captured_rm.append(req)
                r = mock.MagicMock()
                r.read.return_value = b"<rss/>"
                cm = mock.MagicMock()
                cm.__enter__.return_value = r
                return cm

            with mock.patch("urllib.request.urlopen", side_effect=fake_rm_open):
                rm._http_get_bytes("https://www.sec.gov/news/pressreleases.rss", timeout=5)
            rm_hdrs = {k.lower(): v for k, v in captured_rm[0].header_items()}
            self.assertIn("@", rm_hdrs["user-agent"])
            self.assertIn("@", rm_hdrs.get("from", ""))

            # 3. news_candidates
            captured_nc: list[Request] = []
            sec_url = news_candidates.PUBLIC_SEARCHES["sec_current_8k"].url

            def fake_nc_open(req, timeout=10, context=None):
                captured_nc.append(req)
                r = mock.MagicMock()
                r.geturl.return_value = sec_url
                r.headers = {}
                r.read.return_value = b"<feed/>"
                cm = mock.MagicMock()
                cm.__enter__.return_value = r
                return cm

            with mock.patch.object(news_candidates, "urlopen", side_effect=fake_nc_open):
                news_candidates._public_bytes(sec_url, timeout=5, max_bytes=1024)
            nc_hdrs = {k.lower(): v for k, v in captured_nc[0].header_items()}
            self.assertIn("@", nc_hdrs["user-agent"])
            self.assertIn("@", nc_hdrs.get("from", ""))

            # 4. edition_disclosures -> market_daily_evidence.receive
            self.assertIn("@", edition_disclosures.SEC_USER_AGENT)
            captured_ed: list[Request] = []
            ed_url = "https://data.sec.gov/submissions/CIK0001045810.json"

            def fake_ed_open(req, timeout=10, context=None):
                captured_ed.append(req)
                r = mock.MagicMock()
                r.geturl.return_value = ed_url
                r.status = 200
                r.headers = {"Content-Length": "2"}
                r.read1.side_effect = [b"{}", b""]
                cm = mock.MagicMock()
                cm.__enter__.return_value = r
                return cm

            fleet = edition_disclosures._UsIndexes({"NVDA": 1045810})
            with mock.patch.object(market, "urlopen", side_effect=fake_ed_open):
                self.assertEqual(fleet.sec_document(ed_url), b"{}")
            ed_hdrs = {k.lower(): v for k, v in captured_ed[0].header_items()}
            self.assertIn("@", ed_hdrs["user-agent"])
            self.assertIn("@", ed_hdrs.get("from", ""))

            # 5. equity_valuation_check.download (hardened SSLContext + SEC UA + From + SSLEOFError curl fallback)
            self.assertIn("@", equity_valuation_check.HEADERS["User-Agent"])
            captured_evc: list[tuple[Request, object]] = []
            evc_url = "https://data.sec.gov/api/xbrl/companyconcept/CIK0001045810/us-gaap/EarningsPerShareDiluted.json"

            def fake_evc_open(req, timeout=10, context=None):
                captured_evc.append((req, context))
                r = mock.MagicMock()
                r.read.return_value = b'{"units":{}}'
                cm = mock.MagicMock()
                cm.__enter__.return_value = r
                return cm

            with mock.patch.object(equity_valuation_check, "urlopen", side_effect=fake_evc_open):
                self.assertEqual(equity_valuation_check.download(evc_url), b'{"units":{}}')
            evc_req, evc_ctx = captured_evc[0]
            evc_hdrs = {k.lower(): v for k, v in evc_req.header_items()}
            self.assertIn("@", evc_hdrs["user-agent"])
            self.assertIn("@", evc_hdrs.get("from", ""))
            self.assertIsInstance(evc_ctx, ssl.SSLContext)
            flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
            self.assertEqual(evc_ctx.options & flag, flag)

            evc_eof = URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
            evc_proc = subprocess.CompletedProcess([], 0, b'{"via":"curl"}', b"")
            with mock.patch.object(equity_valuation_check, "urlopen", side_effect=evc_eof), \
                    mock.patch.object(research_http.subprocess, "run", return_value=evc_proc) as m_evc_run:
                self.assertEqual(equity_valuation_check.download(evc_url), b'{"via":"curl"}')
                m_evc_run.assert_called_once()


class TestEditionDisclosuresCircuitBreakerAndRetries(unittest.TestCase):
    def _make_fleet(self) -> edition_disclosures._UsIndexes:
        fleet = edition_disclosures._UsIndexes({
            "NVDA": 1045810, "AAPL": 320193, "MSFT": 789019,
            "AMZN": 1018724, "META": 1326801, "GOOGL": 1652044,
        })
        fleet.sec_backoff_base = 0.0
        return fleet

    def test_retries_429_503_ssl_eof_and_transient_403_without_tripping_breaker(self) -> None:
        url = edition_disclosures.sec.urls(1045810)[0]
        cases = (
            ("429", [HTTPError(url, 429, "Too Many Requests", None, None),
                     HTTPError(url, 429, "Too Many Requests", None, None), b'{"ok":1}']),
            ("503", [HTTPError(url, 503, "Service Unavailable", None, None), b'{"ok":2}']),
            ("ssl_eof", [URLError(ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING")), b'{"ok":3}']),
            ("transient_403", [HTTPError(url, 403, "Forbidden", None, None), b'{"ok":4}']),
        )
        for label, outcomes in cases:
            with self.subTest(case=label):
                fleet = self._make_fleet()
                calls = {"n": 0}

                def fetch(_url, seq=outcomes, counter=calls):
                    idx = counter["n"]
                    counter["n"] += 1
                    item = seq[idx]
                    if isinstance(item, Exception):
                        raise item
                    return item

                fleet.sec_fetch = fetch
                with mock.patch.object(edition_disclosures, "sleep"):
                    got = fleet.sec_document(url)
                self.assertEqual(got, outcomes[-1])
                self.assertEqual(calls["n"], len(outcomes))
                self.assertFalse(fleet.sec_stopped.is_set())

    def test_persistent_429_does_not_kill_subsequent_issuers(self) -> None:
        fleet = self._make_fleet()
        first, second = (edition_disclosures.sec.urls(cik)[0] for cik in (1045810, 320193))
        seen: list[str] = []

        def fetch(url):
            seen.append(url)
            if url == first:
                raise HTTPError(url, 429, "Too Many Requests", None, None)
            return b'{"aapl": true}'

        fleet.sec_fetch = fetch
        with mock.patch.object(edition_disclosures, "sleep"):
            with self.assertRaises(HTTPError):
                fleet.sec_document(first)
            self.assertFalse(fleet.sec_stopped.is_set())
            self.assertEqual(fleet.sec_document(second), b'{"aapl": true}')
        # 1 initial + 2 retries for first, 1 call for second
        self.assertEqual(seen.count(first), 3)
        self.assertEqual(seen.count(second), 1)

    def test_circuit_breaker_trips_only_after_5_consecutive_distinct_cik_403s(self) -> None:
        fleet = self._make_fleet()
        ciks = [1045810, 320193, 789019, 1018724, 1326801, 1652044]
        urls = [edition_disclosures.sec.urls(cik)[0] for cik in ciks]
        calls: list[str] = []

        def always_403(url):
            calls.append(url)
            raise HTTPError(url, 403, "Forbidden", None, None)

        fleet.sec_fetch = always_403
        with mock.patch.object(edition_disclosures, "sleep"):
            # Repeating the SAME CIK multiple times must NOT trip the 5-distinct-CIK breaker
            for _ in range(3):
                with self.assertRaises(HTTPError):
                    fleet.sec_document(urls[0])
                self.assertFalse(fleet.sec_stopped.is_set())

            # Distinct CIKs #2, #3, #4 -> total 4 distinct CIKs, STILL NOT tripped
            for url in urls[1:4]:
                with self.assertRaises(HTTPError):
                    fleet.sec_document(url)
                self.assertFalse(fleet.sec_stopped.is_set())

            # A single success resets the consecutive 403 counter!
            fleet.sec_fetch = lambda _u: b'{"recovered": true}'
            self.assertEqual(fleet.sec_document(urls[4]), b'{"recovered": true}')
            self.assertFalse(fleet.sec_stopped.is_set())

            # Now 5 consecutive distinct-CIK 403s DO trip the circuit breaker on the 5th
            fleet.sec_fetch = always_403
            for idx, url in enumerate(urls[:5], start=1):
                with self.assertRaises(HTTPError):
                    fleet.sec_document(url)
                self.assertEqual(fleet.sec_stopped.is_set(), idx == 5)

            # 6th CIK is immediately short-circuited without hitting sec_fetch
            before_count = len(calls)
            with self.assertRaisesRegex(ValueError, "熔断"):
                fleet.sec_document(urls[5])
            self.assertEqual(len(calls), before_count)


class TestNewsCandidatesErrorTaxonomy(unittest.TestCase):
    def test_error_taxonomy_distinguishes_http_tls_timeout_dns_and_parse(self) -> None:
        matrix = [
            ("HTTPError: HTTP Error 403: Forbidden", "http_403", 403),
            ("HTTPError: HTTP Error 429: Too Many Requests", "http_429", 429),
            ("HTTPError: HTTP Error 404: Not Found", "http_4xx", 404),
            ("HTTPError: HTTP Error 502: Bad Gateway", "http_5xx", 502),
            ("HTTPError: HTTP Error 503: Service Unavailable", "http_5xx", 503),
            ("SSLEOFError: [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol", "tls_eof", None),
            ("URLError: <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol>", "tls_eof", None),
            ("URLError: <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed>", "tls_cert", None),
            ("SSLCertVerificationError: certificate verify failed", "tls_cert", None),
            ("TimeoutError: timed out", "timeout", None),
            ("URLError: <urlopen error timed out>", "timeout", None),
            ("URLError: <urlopen error [Errno 8] nodename nor servname provided, or not known>", "dns_or_connect", None),
            ("ConnectionResetError: [Errno 54] Connection reset by peer", "dns_or_connect", None),
            ("RemoteDisconnected: Remote end closed connection without response", "dns_or_connect", None),
            ("ValueError: 公告索引缺少可辨识的标题、日期或原文路径", "parse_error", None),
            ("JSONDecodeError: Expecting value: line 1 column 1 (char 0)", "parse_error", None),
            ("ParseError: syntax error: line 1, column 0", "parse_error", None),
        ]
        for err_text, expected_kind, expected_status in matrix:
            with self.subTest(err_text=err_text):
                row = news_candidates._source_coverage("sec_current_8k", {"sec_current_8k": err_text}, set())
                self.assertEqual(row["state"], "取数失败")
                self.assertEqual(row["error_kind"], expected_kind)
                self.assertNotEqual(row["error_kind"], "connection")
                if expected_status is not None:
                    self.assertEqual(row["http_status"], expected_status)
                else:
                    self.assertNotIn("http_status", row)

    def test_collect_candidates_reports_granular_error_kinds(self) -> None:
        now = _cst(2026, 12, 6, 10, 0)
        end = _cst(2026, 12, 6, 10, 0, 5)
        cases = (
            (HTTPError("https://www.sec.gov/test", 429, "Too Many Requests", None, None), "http_429", 429),
            (URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred")), "tls_eof", None),
            (URLError(ssl.SSLCertVerificationError("certificate verify failed")), "tls_cert", None),
            (TimeoutError("read timed out"), "timeout", None),
            (URLError("[Errno 8] nodename nor servname provided"), "dns_or_connect", None),
        )
        for exc, expected_kind, expected_status in cases:
            with self.subTest(expected_kind=expected_kind):
                with mock.patch.object(news_candidates, "_public_bytes", side_effect=exc):
                    result = news_candidates.collect_candidates(
                        sources={"sec_current_8k"},
                        clock=iter((now, end)).__next__,
                    )
                src = result["sources"][0]
                self.assertEqual(src["error_kind"], expected_kind)
                if expected_status is not None:
                    self.assertEqual(src["http_status"], expected_status)


class TestRealtimeMonitorDateOnlyTimestamps(unittest.TestCase):
    def setUp(self) -> None:
        self.vols = dict(rm._DEFAULT_SIGMA_15M)

    def test_date_only_official_release_timestamp_is_not_overwritten_with_now_ts(self) -> None:
        afternoon = _cst(2026, 11, 25, 14, 30)
        today_midnight = _cst(2026, 11, 25, 0, 0).timestamp()
        same_day = rm.NewsItem(
            source="pbc_news",
            title="中国人民银行宣布全面降准0.5个百分点",
            body="央行决定下调金融机构存款准备金率0.5个百分点。",
            published_ts=today_midnight,
            url="https://www.pbc.gov.cn/today",
            importance_flag=1,
            is_official=True,
            date_only=True,
        )
        before = _cst(2026, 11, 25, 14, 25)
        tick = _tick("sh000001", 3420.0, 3.60, prev_close=3300.0, timestamp=afternoon.isoformat())
        prior = _tick("sh000001", 3300.0, 0.0, prev_close=3300.0, timestamp=before.isoformat())
        history = {"sh000001": [(prior, before.timestamp())]}

        observed_news_at: list[float] = []
        orig_reaction = rm._reaction_tick

        def spy_reaction(t, hist, news_at, mcal):
            observed_news_at.append(news_at)
            return orig_reaction(t, hist, news_at, mcal)

        with mock.patch.object(rm, "_reaction_tick", side_effect=spy_reaction):
            sigs = rm.classify_and_score([same_day], {"sh000001": tick}, self.vols, now_cst=afternoon, quote_history=history)

        self.assertEqual(len(sigs), 1)
        # Pure date_only clusters skip _reaction_tick completely (no fake midnight or afternoon reaction!)
        self.assertEqual(observed_news_at, [])
        self.assertEqual(sigs[0].max_z, 0.0)
        self.assertTrue(all(snap["z"] is None for snap in sigs[0].anchor_snapshots))

    def test_date_only_skips_midnight_reaction_and_triggers_when_paired_with_exact_wire(self) -> None:
        # Case A: pure date_only official notice even at 00:05 CST MUST skip _reaction_tick (no midnight artifact)
        after_midnight = _cst(2026, 11, 25, 0, 5)
        today_midnight = _cst(2026, 11, 25, 0, 0).timestamp()
        notice = rm.NewsItem(
            source="pbc_news",
            title="中国人民银行宣布全面降准0.5个百分点",
            body="央行决定下调金融机构存款准备金率0.5个百分点。",
            published_ts=today_midnight,
            url="https://www.pbc.gov.cn/today",
            importance_flag=1,
            is_official=True,
            date_only=True,
        )
        fx_before_dt = _cst(2026, 11, 24, 23, 55)
        fx_prior = _tick("fx_susdcnh", 7.25, 0.0, prev_close=7.25, timestamp=fx_before_dt.isoformat())
        fx_after = _tick("fx_susdcnh", 7.18, -0.97, prev_close=7.25, timestamp=after_midnight.isoformat())
        with mock.patch.object(rm, "_reaction_tick", side_effect=AssertionError("must skip _reaction_tick")):
            sigs_a = rm.classify_and_score(
                [notice],
                {"fx_susdcnh": fx_after},
                self.vols,
                now_cst=after_midnight,
                quote_history={"fx_susdcnh": [(fx_prior, fx_before_dt.timestamp())]},
            )
        self.assertEqual(len(sigs_a), 1)
        self.assertEqual(sigs_a[0].max_z, 0.0)
        self.assertTrue(all(snap["z"] is None for snap in sigs_a[0].anchor_snapshots))

        # Case B: Afternoon same-day date_only official notice + timestamped wire clusters & triggers reaction
        afternoon = _cst(2026, 11, 25, 14, 30)
        wire_ts = _cst(2026, 11, 25, 14, 26).timestamp()
        wire = rm.NewsItem(
            source="sina_724",
            title="中国人民银行宣布全面降准0.5个百分点释放流动性",
            body="快讯：央行下调存款准备金率。",
            published_ts=wire_ts,
            url="https://finance.sina.com.cn/7x24/pboc-1",
            importance_flag=1,
            is_official=False,
            date_only=False,
        )
        eq_before_dt = _cst(2026, 11, 25, 14, 20)
        eq_prior = _tick("sh000001", 3300.0, 0.0, prev_close=3300.0, timestamp=eq_before_dt.isoformat())
        eq_after = _tick("sh000001", 3425.0, 3.79, prev_close=3300.0, timestamp=afternoon.isoformat())
        sigs_b = rm.classify_and_score(
            [notice, wire],
            {"sh000001": eq_after},
            self.vols,
            now_cst=afternoon,
            quote_history={"sh000001": [(eq_prior, eq_before_dt.timestamp())]},
        )
        self.assertEqual(len(sigs_b), 1)
        self.assertTrue(sigs_b[0].is_official)
        self.assertEqual(sigs_b[0].k_verify, 1.0)
        self.assertGreater(sigs_b[0].max_z, 2.0)


if __name__ == "__main__":
    unittest.main()

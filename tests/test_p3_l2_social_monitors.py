"""Offline unit tests for P3-D compliant zero-cost L2 social/practitioner & micro-flow monitors."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error
from zoneinfo import ZoneInfo

from scripts import install_sidecars, realtime_monitor as rm
from scripts.gir_core import http_transport
from scripts.providers import l1_official_pack

CST = ZoneInfo("Asia/Shanghai")
REPO_ROOT = Path(__file__).resolve().parent.parent


def _zero_limiter() -> http_transport.HostRateLimiter:
    return http_transport.HostRateLimiter(default_interval_s=0.0, host_intervals={})


def _assert_mandatory_l2_tags(tc: unittest.TestCase, sig: dict) -> None:
    tc.assertEqual(sig["data_tier"], "L2_advisory_non_authoritative")
    tc.assertIs(sig["is_price_authoritative"], False)
    tc.assertIs(sig["gold_mutex_respected"], True)


class TestBlueskyL2Monitor(unittest.TestCase):
    def test_malformed_and_empty_payloads_return_empty_list(self) -> None:
        bad_inputs = [
            None,
            b"",
            "",
            b"{not-valid-json",
            "[]",
            [],
            {},
            {"feed": "not-a-list"},
            {"feed": [None, 42, {}, {"post": {}}, {"post": {"record": {"text": "   "}}}]},
        ]
        for payload in bad_inputs:
            with self.subTest(payload=repr(payload)):
                self.assertEqual(rm.parse_bluesky_author_feed(payload, "macro.bsky.social"), [])

    def test_keyword_matching_word_boundaries_and_url_derivation(self) -> None:
        payload = {
            "feed": [
                {
                    "post": {
                        "uri": "at://did:plc:abc123/app.bsky.feed.post/3kfedcut01",
                        "author": {
                            "did": "did:plc:abc123",
                            "handle": "nicktimiraos.bsky.social",
                            "displayName": "Nick Timiraos",
                        },
                        "record": {
                            "text": "Fed officials debating a 25bps rate cut as 10Y Treasury yields soften.",
                            "createdAt": "2026-12-06T14:30:00.000Z",
                        },
                        "likeCount": 210,
                        "repostCount": 64,
                        "replyCount": 19,
                    }
                },
                {
                    "post": {
                        "uri": "at://did:plc:abc123/app.bsky.feed.post/3ktsmc02",
                        "author": {"handle": "nicktimiraos.bsky.social"},
                        "record": {
                            "text": "TSMC CoWoS packaging and HBM supply remain tight for Nvidia Blackwell.",
                            "createdAt": "2026-12-06T13:00:00.000Z",
                        },
                    }
                },
                {
                    # Must NOT match ASCII word-boundary false positives ("feed" != "fed", "quoted" != "qt")
                    "post": {
                        "uri": "at://did:plc:abc123/app.bsky.feed.post/3knoise03",
                        "author": {"handle": "nicktimiraos.bsky.social"},
                        "record": {
                            "text": "Great coffee this morning; quoted a book while checking my cat's feed bowl.",
                            "createdAt": "2026-12-06T12:00:00.000Z",
                        },
                    }
                },
            ]
        }

        sigs = rm.parse_bluesky_author_feed(payload, "@nicktimiraos.bsky.social")
        self.assertEqual(len(sigs), 2)
        for s in sigs:
            _assert_mandatory_l2_tags(self, s)
            self.assertEqual(s["source"], "bluesky_atproto")
            self.assertEqual(s["handle"], "nicktimiraos.bsky.social")

        self.assertEqual(
            sigs[0]["url"],
            "https://bsky.app/profile/nicktimiraos.bsky.social/post/3kfedcut01",
        )
        self.assertIn("fed", sigs[0]["matched_keywords"])
        self.assertIn("rate cut", sigs[0]["matched_keywords"])
        self.assertEqual(sigs[0]["engagement"]["likes"], 210)
        self.assertIn("tsmc", sigs[1]["matched_keywords"])
        self.assertIn("cowos", sigs[1]["matched_keywords"])
        self.assertIn("hbm", sigs[1]["matched_keywords"])

    def test_fetch_bluesky_routes_via_http_transport_and_validates_handles(self) -> None:
        sample = {
            "feed": [
                {
                    "post": {
                        "uri": "at://did:plc:xyz/app.bsky.feed.post/3kpost99",
                        "author": {"handle": "macro.bsky.social"},
                        "record": {
                            "text": "FOMC minutes flag inflation persistence and higher US10Y term premium.",
                            "createdAt": "2026-12-06T15:00:00Z",
                        },
                    }
                }
            ]
        }
        seen_urls: list[str] = []

        def fake_reader(req, timeout=8, **kwargs) -> bytes:
            seen_urls.append(req.full_url)
            return json.dumps(sample).encode("utf-8")

        sigs, errs = rm.fetch_bluesky_l2_signals(
            ["macro.bsky.social", "bad handle with spaces"],
            limit=10,
            rate_limiter=_zero_limiter(),
            reader=fake_reader,
        )
        self.assertEqual(len(seen_urls), 1)
        self.assertEqual(
            seen_urls[0],
            "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor=macro.bsky.social&limit=10",
        )
        self.assertEqual(len(sigs), 1)
        _assert_mandatory_l2_tags(self, sigs[0])
        self.assertEqual(len(sigs[0]["receipt_sha256"]), 64)
        self.assertIn("bad handle with spaces", errs)


class TestSubstackRssL2Monitor(unittest.TestCase):
    def test_parse_substack_rss_xml_cdata_pubdate_and_zero_paywall_body_scraping(self) -> None:
        xml_bytes = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:dc="http://purl.org/dc/elements/1.1/">
          <channel>
            <title>Macro &amp; Rates Dispatch</title>
            <item>
              <title><![CDATA[Why Fed Rate Cuts & 10Y Treasury Yields Are Diverging]]></title>
              <description><![CDATA[<p>Public teaser on <b>real yields</b> and inflation expectations.</p>]]></description>
              <link>https://macrodispatch.substack.com/p/fed-rate-cuts-yields</link>
              <guid isPermaLink="false">sub-001</guid>
              <dc:creator><![CDATA[Jane Economist]]></dc:creator>
              <pubDate>Sun, 06 Dec 2026 14:15:00 GMT</pubDate>
              <content:encoded><![CDATA[<p>PAYWALLED_SUBSCRIBER_ONLY_SECRET_TEXT</p>]]></content:encoded>
            </item>
            <item>
              <title><![CDATA[My Weekend Sourdough Recipe]]></title>
              <description><![CDATA[Flour, water, and salt tips.]]></description>
              <link>https://macrodispatch.substack.com/p/sourdough</link>
              <pubDate>Sun, 06 Dec 2026 10:00:00 GMT</pubDate>
            </item>
          </channel>
        </rss>"""

        sigs = rm.parse_substack_rss(xml_bytes, "macro_dispatch")
        self.assertEqual(len(sigs), 1)
        sig = sigs[0]
        _assert_mandatory_l2_tags(self, sig)
        self.assertEqual(sig["source"], "substack_rss")
        self.assertEqual(sig["publication"], "macro_dispatch")
        self.assertEqual(sig["title"], "Why Fed Rate Cuts & 10Y Treasury Yields Are Diverging")
        self.assertEqual(sig["url"], "https://macrodispatch.substack.com/p/fed-rate-cuts-yields")
        self.assertEqual(sig["author"], "Jane Economist")
        self.assertIsNotNone(sig["published_ts"])
        self.assertIn("2026-12-06T22:15:00+08:00", sig["published_cst"])
        self.assertIs(sig["body_scraped"], False)
        # Paywalled <content:encoded> body MUST NEVER be scraped or included
        self.assertNotIn("PAYWALLED_SUBSCRIBER_ONLY_SECRET_TEXT", json.dumps(sig, ensure_ascii=False))

    def test_malformed_xml_returns_empty_and_disallowed_urls_blocked(self) -> None:
        self.assertEqual(rm.parse_substack_rss(b"<rss><broken", "broken_pub"), [])
        self.assertEqual(rm.parse_substack_rss(b"", "empty_pub"), [])

        fetched: list[str] = []

        def fake_reader(req, timeout=8, **kwargs) -> bytes:
            fetched.append(req.full_url)
            return b"""<?xml version="1.0"?><rss version="2.0"><channel>
                <item><title>AI Capex &amp; TSMC Foundry Outlook</title>
                <link>https://semianalysis.com/p/ai-capex</link>
                <pubDate>Sun, 06 Dec 2026 12:00:00 GMT</pubDate></item>
            </channel></rss>"""

        sigs, errs = rm.fetch_substack_l2_signals(
            {
                "valid_semi": "https://www.semianalysis.com/feed",
                "reddit_banned": "https://www.reddit.com/r/wallstreetbets/.rss",
                "x_banned": "https://api.x.com/2/tweets/search/recent",
                "http_banned": "http://example.substack.com/feed",
            },
            rate_limiter=_zero_limiter(),
            reader=fake_reader,
        )
        self.assertEqual(fetched, ["https://www.semianalysis.com/feed"])
        self.assertEqual(len(sigs), 1)
        _assert_mandatory_l2_tags(self, sigs[0])
        self.assertIn("reddit_banned", errs)
        self.assertIn("x_banned", errs)
        self.assertIn("http_banned", errs)


class TestPredictionMarketShiftDetector(unittest.TestCase):
    def test_ten_pp_triggers_three_pp_quiet_and_reuses_l1_parser(self) -> None:
        prev_poly = [
            {
                "slug": "fed-cut-dec-2026",
                "question": "Will the Fed cut rates by 25 bps in December 2026?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.52", "0.48"]',
            },
            {
                "slug": "us-cpi-above-3",
                "question": "Will US CPI inflation exceed 3.0%?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.30", "0.70"]',
            },
            {
                "slug": "sports-game-xyz",
                "question": "Will Team Alpha win the championship match?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.40", "0.60"]',
            },
        ]
        curr_poly = [
            {
                "slug": "fed-cut-dec-2026",
                "question": "Will the Fed cut rates by 25 bps in December 2026?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.62", "0.38"]',  # +10.0pp -> MUST TRIGGER
            },
            {
                "slug": "us-cpi-above-3",
                "question": "Will US CPI inflation exceed 3.0%?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.33", "0.67"]',  # +3.0pp -> QUIET
            },
            {
                "slug": "sports-game-xyz",
                "question": "Will Team Alpha win the championship match?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.65", "0.35"]',  # +25pp non-macro -> filtered out
            },
        ]
        prev_kalshi = {
            "markets": [
                {
                    "ticker": "KXFED-26DEC",
                    "title": "FOMC rate cut at December meeting?",
                    "yes_bid_dollars": 0.59,
                    "yes_ask_dollars": 0.61,  # mid = 60.0%
                }
            ]
        }
        curr_kalshi = {
            "markets": [
                {
                    "ticker": "KXFED-26DEC",
                    "title": "FOMC rate cut at December meeting?",
                    "yes_bid_dollars": 0.67,
                    "yes_ask_dollars": 0.69,  # mid = 68.0% (+8.0pp exact threshold!)
                }
            ]
        }

        with mock.patch.object(
            rm,
            "parse_prediction_market_odds",
            wraps=l1_official_pack.parse_prediction_market_odds,
        ) as spy_parser:
            alerts = rm.detect_prediction_market_shifts(
                {"polymarket": curr_poly, "kalshi": curr_kalshi},
                {"polymarket": prev_poly, "kalshi": prev_kalshi},
                shift_threshold_pp=8.0,
            )
            self.assertGreaterEqual(spy_parser.call_count, 2)

        self.assertEqual(len(alerts), 2)
        by_id = {a["market_id"]: a for a in alerts}
        self.assertIn("fed-cut-dec-2026", by_id)
        self.assertIn("KXFED-26DEC", by_id)
        self.assertNotIn("us-cpi-above-3", by_id)
        self.assertNotIn("sports-game-xyz", by_id)

        poly_alert = by_id["fed-cut-dec-2026"]
        self.assertEqual(poly_alert["venue"], "polymarket")
        self.assertAlmostEqual(poly_alert["shift_pp"], 10.0, places=2)
        self.assertEqual(poly_alert["direction"], "up")
        _assert_mandatory_l2_tags(self, poly_alert)

        kalshi_alert = by_id["KXFED-26DEC"]
        self.assertEqual(kalshi_alert["venue"], "kalshi")
        self.assertAlmostEqual(kalshi_alert["shift_pp"], 8.0, places=2)
        _assert_mandatory_l2_tags(self, kalshi_alert)

        # Also works when callers pass pre-parsed parse_prediction_market_odds() outputs directly
        parsed_prev = l1_official_pack.parse_prediction_market_odds(prev_poly, prev_kalshi)
        parsed_curr = l1_official_pack.parse_prediction_market_odds(curr_poly, curr_kalshi)
        alerts_parsed = rm.detect_prediction_market_shifts(parsed_curr, parsed_prev, shift_threshold_pp=8.0)
        self.assertEqual({a["market_id"] for a in alerts_parsed}, {"fed-cut-dec-2026", "KXFED-26DEC"})

        # Quiet when shift is only +3pp
        quiet = rm.detect_prediction_market_shifts(
            [{"slug": "us-cpi-above-3", "question": "Will US CPI exceed 3%?", "outcomes": ["Yes", "No"], "outcomePrices": ["0.33", "0.67"]}],
            [{"slug": "us-cpi-above-3", "question": "Will US CPI exceed 3%?", "outcomes": ["Yes", "No"], "outcomePrices": ["0.30", "0.70"]}],
            shift_threshold_pp=8.0,
        )
        self.assertEqual(quiet, [])


class TestMicroflowAndTffAlerts(unittest.TestCase):
    def test_margin_overheat_southbound_extremes_and_cftc_tff(self) -> None:
        with mock.patch.object(
            rm,
            "classify_margin_turnover_regime",
            wraps=l1_official_pack.classify_margin_turnover_regime,
        ) as spy_margin:
            alerts = rm.evaluate_microflow_and_tff_alerts(
                southbound_hkd_b=18.5,
                margin_buy_pct=11.5,
                cftc_tff_zscore=-2.4,
                cftc_contract="NDX_MINI",
            )
            spy_margin.assert_called_once_with(11.5)

        self.assertEqual(len(alerts), 3)
        by_type = {a["alert_type"]: a for a in alerts}
        self.assertIn("a_share_margin_overheat", by_type)
        self.assertIn("hk_southbound_extreme_inflow", by_type)
        self.assertIn("cftc_tff_extreme_short", by_type)

        margin_alert = by_type["a_share_margin_overheat"]
        self.assertEqual(margin_alert["margin_regime"]["regime"], "overheat")
        self.assertEqual(margin_alert["margin_regime"]["risk_flag"], "crowded_leverage_red_flag")
        self.assertEqual(margin_alert["pit_lag_days"], 1)

        sb_alert = by_type["hk_southbound_extreme_inflow"]
        self.assertIn("18.50B 港元", sb_alert["title"])
        self.assertIn("185.0 亿港元", sb_alert["title"])

        tff_alert = by_type["cftc_tff_extreme_short"]
        self.assertEqual(tff_alert["pit_lag_days"], 3)
        self.assertEqual(tff_alert["contract"], "NDX_MINI")

        for a in alerts:
            _assert_mandatory_l2_tags(self, a)

        # Outflow extreme also triggers
        outflow = rm.evaluate_microflow_and_tff_alerts(southbound_hkd_b=-12.2)
        self.assertEqual(len(outflow), 1)
        self.assertEqual(outflow[0]["alert_type"], "hk_southbound_extreme_outflow")
        _assert_mandatory_l2_tags(self, outflow[0])

        # Calm / normal metrics remain completely quiet
        quiet = rm.evaluate_microflow_and_tff_alerts(
            southbound_hkd_b=4.5,
            margin_buy_pct=9.2,
            cftc_tff_zscore=0.75,
        )
        self.assertEqual(quiet, [])


class TestComplianceGoldMutexAndSqliteIsolation(unittest.TestCase):
    def test_gold_red_light_lock_and_crypto_firewall_enforced_across_all_l2_monitors(self) -> None:
        locked_ssot = {"gold_locked": True, "gold_tier_label": "红灯停（暂不新买 · 新仓 0%）"}

        # 1. Bluesky post with active gold-buy & crypto-buy phrasing
        bsky_payload = {
            "feed": [
                {
                    "post": {
                        "uri": "at://did:plc:gold1/app.bsky.feed.post/3kgold01",
                        "author": {"handle": "macro.bsky.social"},
                        "record": {
                            "text": "Fed rate cut coming! Buy gold ETF GLDM and 抄底黄金 518880, also buy Bitcoin BTC now.",
                            "createdAt": "2026-12-06T16:00:00Z",
                        },
                    }
                }
            ]
        }
        bsky_sigs = rm.parse_bluesky_author_feed(bsky_payload, "macro.bsky.social", ssot=locked_ssot)
        self.assertEqual(len(bsky_sigs), 1)
        _assert_mandatory_l2_tags(self, bsky_sigs[0])
        self.assertTrue(bsky_sigs[0]["gold_locked"])
        self.assertNotIn("Buy gold", bsky_sigs[0]["summary"])
        self.assertNotIn("抄底黄金", bsky_sigs[0]["summary"])
        self.assertNotIn("buy Bitcoin", bsky_sigs[0]["summary"])
        self.assertIn("黄金红灯停锁生效", bsky_sigs[0]["summary"])
        self.assertIn("银发〔2026〕42号", bsky_sigs[0]["summary"])

        # 2. Substack RSS title with active gold-buy phrasing
        sub_xml = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><item>
            <title><![CDATA[Fed Cuts Rates: Buy gold bullion immediately]]></title>
            <description><![CDATA[Immediately add GLDM and 买入黄金 before FOMC.]]></description>
            <link>https://macro.substack.com/p/gold-fed</link>
            <pubDate>Sun, 06 Dec 2026 16:00:00 GMT</pubDate>
        </item></channel></rss>""".encode("utf-8")
        sub_sigs = rm.parse_substack_rss(sub_xml, "macro_pub", ssot=locked_ssot)
        self.assertEqual(len(sub_sigs), 1)
        _assert_mandatory_l2_tags(self, sub_sigs[0])
        self.assertNotIn("Buy gold", sub_sigs[0]["title"])
        self.assertNotIn("买入黄金", sub_sigs[0]["summary"])

        # 3. Prediction market shift with gold-buy wording fails closed even if ssot omitted
        pm_prev = [{"venue": "polymarket", "id": "gold-1", "question": "Should funds buy gold if Fed cuts?", "yes_prob": 0.40}]
        pm_curr = [{"venue": "polymarket", "id": "gold-1", "question": "Should funds buy gold if Fed cuts?", "yes_prob": 0.55}]
        pm_sigs = rm.detect_prediction_market_shifts(pm_curr, pm_prev, shift_threshold_pp=8.0)
        self.assertEqual(len(pm_sigs), 1)
        _assert_mandatory_l2_tags(self, pm_sigs[0])
        self.assertTrue(pm_sigs[0]["gold_locked"])
        self.assertNotIn("buy gold", pm_sigs[0]["title"].lower())

        # 4. CFTC TFF extreme short on GOLD_COMEX never emits gold-buy advice
        tff_sigs = rm.evaluate_microflow_and_tff_alerts(
            cftc_tff_zscore=-2.8,
            cftc_contract="GOLD_COMEX",
            ssot=locked_ssot,
        )
        self.assertEqual(len(tff_sigs), 1)
        _assert_mandatory_l2_tags(self, tff_sigs[0])
        self.assertIsNone(rm._GOLD_ACTIVE_BUY_RE.search(tff_sigs[0]["title"] + " " + tff_sigs[0]["summary"]))

    def test_sqlite_isolation_dry_run_and_cli_include_l2(self) -> None:
        # Reject DB inside repo worktree
        with self.assertRaisesRegex(ValueError, "repository working tree"):
            rm.MonitorStateStore(db_path=REPO_ROOT / "equity" / "state" / "l2_forbidden.sqlite3")

        # Verify CLI parsing for opt-in --include-l2
        args_default = rm.parse_args(["--once", "--dry-run"])
        self.assertFalse(args_default.include_l2)
        args_l2 = rm.parse_args(["--once", "--dry-run", "--include-l2"])
        self.assertTrue(args_l2.include_l2)

        # Verify automation permissions boundary matches PERMISSION_GRANT_COUNT
        perms = json.loads((REPO_ROOT / "automations" / "permissions.json").read_text(encoding="utf-8"))
        self.assertEqual(len(perms), install_sidecars.PERMISSION_GRANT_COUNT)

        now_dt = datetime(2026, 12, 6, 15, 0, tzinfo=CST)
        ssot = {"gold_locked": True, "gold_tier_label": "红灯停（暂不新买 · 新仓 0%）"}

        bsky_json = json.dumps({
            "feed": [
                {
                    "post": {
                        "uri": "at://did:plc:iso/app.bsky.feed.post/3kiso1",
                        "author": {"handle": "macro.bsky.social"},
                        "record": {
                            "text": "Treasury QRA and Fed liquidity balance sheet update.",
                            "createdAt": "2026-12-06T06:30:00Z",
                        },
                    }
                }
            ]
        }).encode("utf-8")
        sub_rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><item>
            <title>FOMC Rate Cut Path &amp; CPI Outlook</title>
            <link>https://macro.substack.com/p/fomc-cpi</link>
            <pubDate>Sun, 06 Dec 2026 06:00:00 GMT</pubDate>
        </item></channel></rss>"""
        poly_poll1 = json.dumps([
            {"slug": "fed-cut-25", "question": "Fed rate cut 25bps?", "outcomes": ["Yes", "No"], "outcomePrices": ["0.50", "0.50"]}
        ]).encode("utf-8")
        poly_poll2 = json.dumps([
            {"slug": "fed-cut-25", "question": "Fed rate cut 25bps?", "outcomes": ["Yes", "No"], "outcomePrices": ["0.62", "0.38"]}
        ]).encode("utf-8")
        kalshi_empty = json.dumps({"markets": []}).encode("utf-8")

        poll_round = {"n": 1}

        def fake_reader(req, timeout=8, **kwargs) -> bytes:
            u = req.full_url
            if "public.api.bsky.app" in u:
                return bsky_json
            if "substack.com" in u:
                return sub_rss
            if "gamma-api.polymarket.com" in u:
                return poly_poll1 if poll_round["n"] == 1 else poly_poll2
            if "kalshi.com" in u:
                return kalshi_empty
            raise AssertionError(f"Unexpected L2 URL: {u}")

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "realtime-monitor.sqlite3"
            store = rm.MonitorStateStore(db_path=db_path)
            try:
                # Dry-run MUST NOT write anything to SQLite
                dry_res = rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    store=store,
                    dry_run=True,
                    now_cst=now_dt,
                    bluesky_handles=["macro.bsky.social"],
                    substack_feeds={"macro": "https://macro.substack.com/feed"},
                    microflow_inputs={"margin_buy_pct": 11.4},
                    rate_limiter=_zero_limiter(),
                    reader=fake_reader,
                )
                self.assertEqual(dry_res["data_tier"], "L2_advisory_non_authoritative")
                self.assertIs(dry_res["is_price_authoritative"], False)
                self.assertIs(dry_res["gold_mutex_respected"], True)
                self.assertEqual(dry_res["signals_count"], 3)  # Bluesky + Substack + margin overheat
                self.assertIsNone(store.get_l2_state("prediction_market_odds"))
                self.assertEqual(len(store.export_recent_l2_signals(now_ts=now_dt.timestamp())), 0)

                # Live poll 1: stores prediction_market_odds baseline & records 3 new L2 signals
                live1 = rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    store=store,
                    dry_run=False,
                    now_cst=now_dt,
                    bluesky_handles=["macro.bsky.social"],
                    substack_feeds={"macro": "https://macro.substack.com/feed"},
                    microflow_inputs={"margin_buy_pct": 11.4},
                    rate_limiter=_zero_limiter(),
                    reader=fake_reader,
                )
                self.assertEqual(live1["new_signals_count"], 3)
                self.assertIsNotNone(store.get_l2_state("prediction_market_odds"))

                # Live poll 2 (+12pp Polymarket jump): dedupes prior 3 signals, emits ONLY the new PM shift!
                poll_round["n"] = 2
                live2 = rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    store=store,
                    dry_run=False,
                    now_cst=now_dt + timedelta(minutes=15),
                    bluesky_handles=["macro.bsky.social"],
                    substack_feeds={"macro": "https://macro.substack.com/feed"},
                    microflow_inputs={"margin_buy_pct": 11.4},
                    rate_limiter=_zero_limiter(),
                    reader=fake_reader,
                )
                self.assertEqual(live2["counts_by_source"]["prediction_market_shift"], 1)
                self.assertEqual(live2["new_signals_count"], 1)
                self.assertEqual(live2["signals"][0]["source"], "prediction_market_shift")
                self.assertAlmostEqual(live2["signals"][0]["shift_pp"], 12.0, places=2)
                _assert_mandatory_l2_tags(self, live2["signals"][0])

                # SQLite audit persisted all 4 unique signals strictly inside db_path
                audited = store.export_recent_l2_signals(now_ts=(now_dt + timedelta(minutes=20)).timestamp())
                self.assertEqual(len(audited), 4)
            finally:
                store.close()

        # Verify CLI --doctor reports l2_advisory_monitors cleanly
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = d / "notify.json"
            cfg.write_text(json.dumps({"outbox_path": str(d / "o.jsonl"), "dedupe_path": str(d / "d.json"), "providers": {}}), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = rm.main(["--doctor", "--notify-config", str(cfg), "--state-db", str(d / "mon.sqlite3")])
            self.assertEqual(rc, 0)
            doc = json.loads(buf.getvalue())
            self.assertEqual(doc["l2_advisory_monitors"]["data_tier"], "L2_advisory_non_authoritative")
            self.assertIs(doc["l2_advisory_monitors"]["is_price_authoritative"], False)
            self.assertIs(doc["l2_advisory_monitors"]["gold_mutex_respected"], True)
            self.assertTrue(doc["l2_advisory_monitors"]["zero_reddit_or_paid_x"])

    def test_run_once_opt_in_include_l2_dry_run_wiring(self) -> None:
        now_dt = datetime(2026, 12, 6, 15, 0, tzinfo=CST)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = d / "notify.json"
            cfg.write_text(json.dumps({"outbox_path": str(d / "o.jsonl"), "dedupe_path": str(d / "d.json"), "providers": {}}), encoding="utf-8")
            store = rm.MonitorStateStore(db_path=d / "mon.sqlite3")
            try:
                with mock.patch.object(rm, "poll_all_feeds", return_value=([], {})), \
                        mock.patch.object(rm, "poll_live_quotes", return_value=({}, {})), \
                        mock.patch.object(rm, "fetch_bluesky_l2_signals", return_value=([], {})) as m_bsky, \
                        mock.patch.object(rm, "fetch_substack_l2_signals", return_value=([], {})) as m_sub, \
                        mock.patch.object(rm, "fetch_prediction_market_l2_odds", return_value=({"total_markets": 0, "polymarket": [], "kalshi": []}, {})) as m_pm:
                    # Default include_l2=False never invokes L2 pollers
                    res_off = rm.run_once(
                        store=store,
                        dry_run=True,
                        notify_config_path=cfg,
                        now_cst=now_dt,
                    )
                    self.assertNotIn("l2_advisory", res_off)
                    m_bsky.assert_not_called()
                    m_sub.assert_not_called()
                    m_pm.assert_not_called()

                    # Opt-in include_l2=True populates l2_advisory with strict compliance tags
                    res_on = rm.run_once(
                        store=store,
                        dry_run=True,
                        notify_config_path=cfg,
                        now_cst=now_dt,
                        include_l2=True,
                        l2_microflow_inputs={"margin_buy_pct": 11.6, "cftc_tff_zscore": 2.3},
                    )
                    self.assertIn("l2_advisory", res_on)
                    l2 = res_on["l2_advisory"]
                    self.assertEqual(l2["data_tier"], "L2_advisory_non_authoritative")
                    self.assertIs(l2["is_price_authoritative"], False)
                    self.assertIs(l2["gold_mutex_respected"], True)
                    self.assertEqual(l2["counts_by_source"]["exchange_microflow_tff"], 2)
                    for sig in l2["signals"]:
                        _assert_mandatory_l2_tags(self, sig)
                    m_bsky.assert_called_once()
                    m_sub.assert_called_once()
                    m_pm.assert_called_once()
            finally:
                store.close()


class TestL2AdversarialSecurityAndReliability(unittest.TestCase):
    def test_validate_l2_public_url_blocks_ssrf_private_ips_ports_and_internal_hosts(self) -> None:
        # Valid public HTTPS URLs (default port or explicit :443) still pass
        self.assertEqual(
            rm._validate_l2_public_url("https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"),
            "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed",
        )
        self.assertEqual(
            rm._validate_l2_public_url("https://www.apricitas.io:443/feed"),
            "https://www.apricitas.io:443/feed",
        )

        blocked_urls = [
            "https://127.0.0.1/feed",
            "https://127.0.0.1:443/feed",
            "https://localhost/feed",
            "https://localhost:8443/feed",
            "https://sub.localhost/feed",
            "https://169.254.169.254/latest/meta-data/",
            "https://10.0.0.1/internal",
            "https://172.16.0.1/internal",
            "https://192.168.1.1/router",
            "https://0.0.0.0/feed",
            "https://224.0.0.1/multicast",
            "https://[::1]/feed",
            "https://[::ffff:127.0.0.1]/feed",
            "https://[::ffff:169.254.169.254]/latest/meta-data/",
            "https://[fc00::1]/feed",
            "https://[fe80::1]/feed",
            "https://foo.local/feed",
            "https://foo.internal/feed",
            "https://router.home.arpa/feed",
            "https://nas.lan/feed",
            "https://redis/feed",
            "https://example.com:8443/feed",
            "https://example.com:6379/feed",
            "https://user:pass@example.com/feed",
            "https://:secret@example.com/feed",
            "https://0177.0.0.1/feed",
            "https://127.1/feed",
            "https://www.reddit.com/r/wallstreetbets/.rss",
            "https://x.com/i/api/2/tweets",
            "http://www.apricitas.io/feed",
        ]
        for bad_url in blocked_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    rm._validate_l2_public_url(bad_url)

    def test_redirect_bypass_blocked_on_json_and_revalidated_on_substack(self) -> None:
        # 1. Bluesky & Prediction Market JSON fetchers refuse 302 redirects (follow_redirects=False)
        seen_follow_flags: list[bool] = []

        def redirect_to_metadata_reader(req, timeout=8, **kwargs) -> bytes:
            seen_follow_flags.append(bool(kwargs.get("follow_redirects", True)))
            raise urllib.error.HTTPError(
                req.full_url,
                302,
                "Found",
                {"Location": "https://169.254.169.254/latest/meta-data/"},
                None,
            )

        bsky_sigs, bsky_errs = rm.fetch_bluesky_l2_signals(
            ["macro.bsky.social"],
            rate_limiter=_zero_limiter(),
            reader=redirect_to_metadata_reader,
        )
        self.assertEqual(bsky_sigs, [])
        self.assertIn("macro.bsky.social", bsky_errs)
        self.assertEqual(seen_follow_flags, [False])

        # Also block opener that silently follows a redirect to a private/banned host
        class _FakeRedirectedResponse:
            def __init__(self, final_url: str, payload: bytes) -> None:
                self._final_url = final_url
                self._payload = payload

            def geturl(self) -> str:
                return self._final_url

            def read(self, n: int = -1) -> bytes:
                return self._payload if n < 0 else self._payload[:n]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def silent_redirect_opener(req, timeout=8, context=None):
            return _FakeRedirectedResponse("https://127.0.0.1/secret", b'{"markets": []}')

        pm_odds, pm_errs = rm.fetch_prediction_market_l2_odds(
            rate_limiter=_zero_limiter(),
            opener=silent_redirect_opener,
        )
        self.assertEqual(pm_odds["total_markets"], 0)
        self.assertIn("polymarket", pm_errs)
        self.assertIn("kalshi", pm_errs)

        # 2. Substack: 302 -> forbidden/private host is BLOCKED before contacting target;
        #    301 -> valid public HTTPS host is followed (up to 3 hops); >3 hops is blocked.
        attempted_urls: list[str] = []
        valid_rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><item>
            <title>Fed Rate Cut &amp; Treasury Yield Update</title>
            <link>https://www.custommacro.io/p/fed-yields</link>
            <pubDate>Sun, 06 Dec 2026 12:00:00 GMT</pubDate>
        </item></channel></rss>"""

        def substack_redirect_reader(req, timeout=8, **kwargs) -> bytes:
            self.assertIs(kwargs.get("follow_redirects"), False)
            u = req.full_url
            attempted_urls.append(u)
            if u == "https://bad-private.substack.com/feed":
                raise urllib.error.HTTPError(
                    u, 302, "Found", {"Location": "https://127.0.0.1/internal"}, None
                )
            if u == "https://bad-reddit.substack.com/feed":
                raise urllib.error.HTTPError(
                    u, 302, "Found", {"Location": "https://www.reddit.com/r/stocks/.rss"}, None
                )
            if u == "https://good-redir.substack.com/feed":
                raise urllib.error.HTTPError(
                    u, 301, "Moved Permanently", {"Location": "https://www.custommacro.io/feed"}, None
                )
            if u == "https://www.custommacro.io/feed":
                return valid_rss
            if u.startswith("https://loop.substack.com/hop"):
                step = int(u.rsplit("hop", 1)[-1])
                raise urllib.error.HTTPError(
                    u, 302, "Found", {"Location": f"/hop{step + 1}"}, None
                )
            raise AssertionError(f"Unexpected redirected fetch attempted: {u}")

        sub_sigs, sub_errs = rm.fetch_substack_l2_signals(
            {
                "priv_redir": "https://bad-private.substack.com/feed",
                "reddit_redir": "https://bad-reddit.substack.com/feed",
                "good_redir": "https://good-redir.substack.com/feed",
                "loop_redir": "https://loop.substack.com/hop0",
            },
            rate_limiter=_zero_limiter(),
            reader=substack_redirect_reader,
        )
        self.assertIn("priv_redir", sub_errs)
        self.assertIn("reddit_redir", sub_errs)
        self.assertIn("loop_redir", sub_errs)
        self.assertNotIn("good_redir", sub_errs)
        self.assertEqual(len(sub_sigs), 1)
        self.assertEqual(sub_sigs[0]["url"], "https://www.custommacro.io/p/fed-yields")
        # Ensure forbidden/private redirect targets were NEVER fetched
        self.assertFalse(any("127.0.0.1" in u or "reddit.com" in u for u in attempted_urls))

    def test_parse_substack_rss_blocks_billion_laughs_caps_title_and_strips_unsafe_links(self) -> None:
        billion_laughs = b"""<?xml version="1.0"?>
        <!DOCTYPE lolz [
          <!ENTITY lol "lol">
          <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
          <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
        ]>
        <rss version="2.0"><channel><item>
          <title>Fed &lol3;</title>
          <link>https://macro.substack.com/p/lol</link>
        </item></channel></rss>"""
        self.assertEqual(rm.parse_substack_rss(billion_laughs, "evil_dtd"), [])

        # UTF-16 BOM DTD payload also rejected safely
        utf16_dtd = (
            '<?xml version="1.0" encoding="UTF-16"?>'
            '<!doctype foo [<!entity x "Fed">]>'
            '<rss version="2.0"><channel><item><title>&x;</title></item></channel></rss>'
        ).encode("utf-16")
        self.assertEqual(rm.parse_substack_rss(utf16_dtd, "evil_utf16"), [])

        # Long title capped to <= 240 chars and javascript:/data:/private/banned links stripped to ""
        long_title = "Fed Rate Cut &amp; Treasury Yields " + ("A" * 400)
        xss_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>{long_title}</title>
            <link>javascript:alert(1)</link>
            <guid>xss-1</guid>
            <pubDate>Sun, 06 Dec 2026 12:00:00 GMT</pubDate>
          </item>
          <item>
            <title>FOMC CPI &amp; Private Link Test</title>
            <link>https://127.0.0.1/admin</link>
            <guid>xss-2</guid>
            <pubDate>Sun, 06 Dec 2026 11:00:00 GMT</pubDate>
          </item>
          <item>
            <title>TSMC AI Capex &amp; Reddit Link Test</title>
            <link>https://www.reddit.com/r/stocks/comments/123</link>
            <guid>xss-3</guid>
            <pubDate>Sun, 06 Dec 2026 10:00:00 GMT</pubDate>
          </item>
        </channel></rss>""".encode("utf-8")
        sigs = rm.parse_substack_rss(xss_rss, "xss_pub")
        self.assertEqual(len(sigs), 3)
        self.assertLessEqual(len(sigs[0]["title"]), 240)
        for s in sigs:
            self.assertEqual(s["url"], "")

        # Atom <link href="javascript:..."> also stripped
        xss_atom = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Fed CPI Atom XSS Test</title>
            <id>atom-1</id>
            <link rel="alternate" href="javascript:alert(document.cookie)"/>
            <updated>2026-12-06T12:00:00Z</updated>
          </entry>
        </feed>"""
        atom_sigs = rm.parse_substack_rss(xss_atom, "atom_xss")
        self.assertEqual(len(atom_sigs), 1)
        self.assertEqual(atom_sigs[0]["url"], "")

    def test_finalize_l2_signal_closes_gold_and_crypto_verb_negation_and_author_gaps(self) -> None:
        gold_phrases = [
            "立即买黄金",
            "逢低买黄金",
            "抄底买黄金",
            "购入黄金",
            "增持黄金",
            "Purchase gold",
            "Long gold",
            "Accumulate gold",
            "Enter gold",
            "Don't miss buying gold",
            "不要错过买黄金",
            "别错过买黄金",
            "不要犹豫买黄金",
        ]
        for phrase in gold_phrases:
            with self.subTest(gold_phrase=phrase):
                sig = rm._finalize_l2_signal({"title": phrase, "summary": phrase}, gold_locked=True)
                self.assertIn("严禁新买黄金", sig["title"])
                self.assertIn("严禁新买黄金", sig["summary"])
                self.assertNotIn(phrase, sig["title"])

        crypto_phrases = [
            "建议买比特币",
            "逢低买比特币",
            "抄底买BTC",
            "购入比特币",
            "增持ETH",
            "Purchase BTC",
            "Long BTC",
            "Accumulate BTC",
            "Enter BTC",
            "Never hesitate to buy BTC!",
            "Don't wait to buy Bitcoin",
            "不要犹豫买比特币",
            "别犹豫买比特币",
            "别错过买比特币",
        ]
        for phrase in crypto_phrases:
            with self.subTest(crypto_phrase=phrase):
                sig = rm._finalize_l2_signal({"title": phrase, "summary": phrase}, gold_locked=True)
                self.assertIn("银发〔2026〕42号", sig["title"])
                self.assertIn("银发〔2026〕42号", sig["summary"])
                self.assertNotIn(phrase, sig["title"])

        # Malicious author_display_name & author fields MUST be sanitized too
        malicious_sig = rm._finalize_l2_signal(
            {
                "title": "Fed policy watch",
                "summary": "Rates update",
                "author_display_name": "Buy BTC & Buy Gold Now",
                "author": "Purchase gold & Long BTC",
            },
            gold_locked=True,
        )
        self.assertNotIn("Buy BTC", malicious_sig["author_display_name"])
        self.assertNotIn("Buy Gold", malicious_sig["author_display_name"])
        self.assertIn("银发〔2026〕42号", malicious_sig["author_display_name"])
        self.assertIn("严禁新买黄金", malicious_sig["author_display_name"])
        self.assertNotIn("Purchase gold", malicious_sig["author"])
        self.assertNotIn("Long BTC", malicious_sig["author"])
        self.assertIn("严禁新买黄金", malicious_sig["author"])
        self.assertIn("银发〔2026〕42号", malicious_sig["author"])

        # Genuine negations remain preserved
        neg_sig = rm._finalize_l2_signal(
            {
                "title": "严禁买入黄金，Do not buy BTC.",
                "summary": "不建议买黄金，Do not buy gold ETF GLD right now.",
            },
            gold_locked=True,
        )
        self.assertEqual(neg_sig["title"], "严禁买入黄金，Do not buy BTC.")
        self.assertEqual(neg_sig["summary"], "不建议买黄金，Do not buy gold ETF GLD right now.")

    def test_prediction_market_partial_outage_preserves_baseline_and_bounds_probs(self) -> None:
        # 1. Out-of-range probabilities (e.g. percentage-scale 65.0 or negative) are rejected cleanly
        bad_curr = [
            {"venue": "polymarket", "id": "corrupt-1", "question": "Will Fed cut rates?", "yes_prob": 65.0},
            {"venue": "polymarket", "id": "corrupt-2", "question": "Will US CPI rise?", "yes_prob": -0.1},
        ]
        good_prev = [
            {"venue": "polymarket", "id": "corrupt-1", "question": "Will Fed cut rates?", "yes_prob": 0.50},
            {"venue": "polymarket", "id": "corrupt-2", "question": "Will US CPI rise?", "yes_prob": 0.40},
        ]
        self.assertEqual(rm.detect_prediction_market_shifts(bad_curr, good_prev, shift_threshold_pp=8.0), [])
        self.assertEqual(rm.detect_prediction_market_shifts(good_prev, bad_curr, shift_threshold_pp=8.0), [])

        # 2. Partial outage: Poll 1 both succeed -> Poll 2 Polymarket fails while Kalshi succeeds ->
        #    SQLite preserves Polymarket baseline -> Poll 3 Polymarket recovers with +14pp jump & triggers!
        now_dt = datetime(2026, 12, 6, 15, 0, tzinfo=CST)
        ssot = {"gold_locked": True, "gold_tier_label": "红灯停（暂不新买 · 新仓 0%）"}
        poly_p1 = json.dumps([
            {"slug": "fed-cut-25", "question": "Fed rate cut 25bps?", "outcomes": ["Yes", "No"], "outcomePrices": ["0.48", "0.52"]}
        ]).encode("utf-8")
        poly_p3 = json.dumps([
            {"slug": "fed-cut-25", "question": "Fed rate cut 25bps?", "outcomes": ["Yes", "No"], "outcomePrices": ["0.62", "0.38"]}
        ]).encode("utf-8")
        kalshi_ok = json.dumps({
            "markets": [
                {"ticker": "KXFED-26DEC", "title": "FOMC rate cut?", "yes_bid_dollars": 0.50, "yes_ask_dollars": 0.52}
            ]
        }).encode("utf-8")
        round_state = {"n": 1}

        def outage_reader(req, timeout=8, **kwargs) -> bytes:
            u = req.full_url
            if "gamma-api.polymarket.com" in u:
                if round_state["n"] == 1:
                    return poly_p1
                if round_state["n"] == 2:
                    raise TimeoutError("polymarket upstream timeout")
                return poly_p3
            if "kalshi.com" in u:
                return kalshi_ok
            raise AssertionError(f"Unexpected URL: {u}")

        with tempfile.TemporaryDirectory() as td:
            store = rm.MonitorStateStore(db_path=Path(td) / "mon.sqlite3")
            try:
                # Poll 1: establish both baselines
                rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    store=store,
                    dry_run=False,
                    now_cst=now_dt,
                    bluesky_handles=[],
                    substack_feeds={},
                    rate_limiter=_zero_limiter(),
                    reader=outage_reader,
                )
                saved1 = store.get_l2_state("prediction_market_odds")
                self.assertEqual(len(saved1["polymarket"]), 1)
                self.assertEqual(len(saved1["kalshi"]), 1)
                self.assertEqual(saved1["total_markets"], 2)

                # Poll 2: Polymarket outage while Kalshi succeeds -> Polymarket baseline preserved!
                round_state["n"] = 2
                res2 = rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    store=store,
                    dry_run=False,
                    now_cst=now_dt + timedelta(minutes=10),
                    bluesky_handles=[],
                    substack_feeds={},
                    rate_limiter=_zero_limiter(),
                    reader=outage_reader,
                )
                self.assertIn("prediction_markets:polymarket", res2["errors"])
                saved2 = store.get_l2_state("prediction_market_odds")
                self.assertEqual(len(saved2["polymarket"]), 1)
                self.assertEqual(saved2["polymarket"][0]["id"], "fed-cut-25")
                self.assertAlmostEqual(saved2["polymarket"][0]["yes_prob"], 0.48, places=4)
                self.assertEqual(len(saved2["kalshi"]), 1)
                self.assertEqual(saved2["total_markets"], 2)

                # Poll 3: Polymarket recovers (+14pp jump vs preserved Poll 1 baseline) -> triggers!
                round_state["n"] = 3
                res3 = rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    store=store,
                    dry_run=False,
                    now_cst=now_dt + timedelta(minutes=20),
                    bluesky_handles=[],
                    substack_feeds={},
                    rate_limiter=_zero_limiter(),
                    reader=outage_reader,
                )
                self.assertEqual(res3["counts_by_source"]["prediction_market_shift"], 1)
                self.assertEqual(res3["signals"][0]["market_id"], "fed-cut-25")
                self.assertAlmostEqual(res3["signals"][0]["shift_pp"], 14.0, places=2)
            finally:
                store.close()

    def test_malformed_microflow_inputs_recorded_in_errors_without_crashing(self) -> None:
        ssot = {"gold_locked": True, "gold_tier_label": "红灯停（暂不新买 · 新仓 0%）"}
        for bad_inputs in (
            {"margin_buy_pct": "not-a-number"},
            {"southbound_hkd_b": float("nan")},
            {"cftc_tff_zscore": "invalid"},
            "not-a-dict",  # type: ignore[arg-type]
        ):
            with self.subTest(microflow_inputs=bad_inputs):
                res = rm.poll_l2_advisory_signals(
                    ssot=ssot,
                    dry_run=True,
                    bluesky_handles=[],
                    substack_feeds={},
                    include_prediction_markets=False,
                    microflow_inputs=bad_inputs,  # type: ignore[arg-type]
                )
                self.assertIn("microflow", res["errors"])
                self.assertEqual(res["counts_by_source"]["exchange_microflow_tff"], 0)
                self.assertEqual(res["data_tier"], "L2_advisory_non_authoritative")

    def test_bluesky_web_url_rejects_handle_traversal_and_unsafe_rkey(self) -> None:
        # Malicious handle traversal never leaks into the generated Bluesky URL
        safe_fallback = rm._bluesky_web_url(
            "at://did:plc:abc123/app.bsky.feed.post/3kpost01",
            "../../evil?x=1#",
        )
        self.assertEqual(safe_fallback, "https://bsky.app/profile/did:plc:abc123/post/3kpost01")
        self.assertNotIn("..", safe_fallback)
        self.assertNotIn("evil", safe_fallback)

        # If both author_handle and URI actor are unsafe, return ""
        self.assertEqual(
            rm._bluesky_web_url(
                "at://../../evil/app.bsky.feed.post/3kpost01",
                "../../evil?x=1#",
            ),
            "",
        )
        # Unsafe rkey (dot traversal or invalid chars) returns ""
        self.assertEqual(
            rm._bluesky_web_url(
                "at://did:plc:abc123/app.bsky.feed.post/..",
                "macro.bsky.social",
            ),
            "",
        )
        self.assertEqual(
            rm._bluesky_web_url(
                "at://did:plc:abc123/app.bsky.feed.post/bad!rkey",
                "macro.bsky.social",
            ),
            "",
        )

        # End-to-end inside parse_bluesky_author_feed: falls back to validated clean_handle
        payload = {
            "feed": [
                {
                    "post": {
                        "uri": "at://did:plc:abc123/app.bsky.feed.post/3kpost02",
                        "author": {
                            "handle": "../../evil?x=1#",
                            "displayName": "Buy BTC & Buy Gold Now",
                        },
                        "record": {
                            "text": "Fed rate cut expectations shift after CPI surprise.",
                            "createdAt": "2026-12-06T16:00:00Z",
                        },
                    }
                }
            ]
        }
        sigs = rm.parse_bluesky_author_feed(payload, "macro.bsky.social")
        self.assertEqual(len(sigs), 1)
        self.assertEqual(sigs[0]["handle"], "macro.bsky.social")
        self.assertEqual(sigs[0]["url"], "https://bsky.app/profile/macro.bsky.social/post/3kpost02")
        self.assertNotIn("evil", sigs[0]["url"])
        self.assertNotIn("Buy BTC", sigs[0]["author_display_name"])
        self.assertNotIn("Buy Gold", sigs[0]["author_display_name"])


class TestL2MicroflowWiring(unittest.TestCase):
    def test_fetch_l2_microflow_inputs_prefers_local_verified_state_with_pit_guard(self) -> None:
        now_dt = datetime(2026, 12, 16, 15, 0, tzinfo=CST)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_dir = root / "equity" / "state"
            state_dir.mkdir(parents=True)
            (state_dir / "market_state.json").write_text(
                json.dumps(
                    {
                        "markets": {
                            "hk_stock": {
                                "southbound_daily_hkd_b": 17.85,
                                "southbound_observation_date": "2026-12-15",
                            },
                            "a_share": {
                                "margin_buy_pct": 11.45,
                                "margin_balance_date": "2026-12-15",
                            },
                            "us_stock": {
                                "cftc_tff_zscore": -2.35,
                                "cftc_contract": "SPX_E_MINI",
                                "cftc_tff_observation_date": "2026-12-12",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            mf = rm.fetch_l2_microflow_inputs(
                root,
                now_cst=now_dt,
                allow_live_fetch=False,
            )
            self.assertAlmostEqual(mf["southbound_hkd_b"], 17.85, places=2)
            self.assertAlmostEqual(mf["margin_buy_pct"], 11.45, places=2)
            self.assertAlmostEqual(mf["cftc_tff_zscore"], -2.35, places=2)
            self.assertEqual(mf["cftc_contract"], "SPX_E_MINI")

            # PIT guard: future observation_date > now_cst.date() MUST NOT leak
            past_dt = datetime(2026, 12, 10, 15, 0, tzinfo=CST)
            mf_past = rm.fetch_l2_microflow_inputs(root, now_cst=past_dt, allow_live_fetch=False)
            self.assertEqual(mf_past, {})

    def test_fetch_l2_microflow_inputs_keyless_fetch_and_fail_soft_empty(self) -> None:
        now_dt = datetime(2026, 12, 16, 18, 30, tzinfo=CST)
        hkex_js = (
            'tabData = [{"id": 1, "market": "SSE Southbound", "date": "2026-12-16",'
            ' "content": [{"style": 1, "table": {"tr": [{"td": [["Total", "30000"]]}, {"td": [["Buy", "24000"]]}, {"td": [["Sell", "6000"]]}]}}]}];'
        ).encode("utf-8")
        # 10 weekly rows (all satisfying T+3 PIT lag <= 2026-12-16) with extreme latest net short
        cftc_rows = []
        base_nets = [10000, 11000, 9500, 10500, 10200, 9800, 10100, 10300, 9900, -45000]
        for idx, net in enumerate(base_nets):
            rep_day = (datetime(2026, 10, 6, tzinfo=CST) + timedelta(days=7 * idx)).strftime("%Y-%m-%d")
            cftc_rows.append(
                {
                    "report_date_as_yyyy_mm_dd": rep_day,
                    "cftc_contract_market_code": "13874A",
                    "lev_money_positions_long": str(max(0, 60000 + net)),
                    "lev_money_positions_short": "60000",
                }
            )
        cftc_payload = json.dumps(cftc_rows).encode("utf-8")

        def fake_reader(req, timeout=15, **kwargs) -> bytes:
            if "hkex.com.hk" in req.full_url:
                return hkex_js
            if "publicreporting.cftc.gov" in req.full_url:
                return cftc_payload
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with tempfile.TemporaryDirectory() as td:
            empty_root = Path(td)
            mf = rm.fetch_l2_microflow_inputs(
                empty_root,
                now_cst=now_dt,
                timeout=10,
                rate_limiter=_zero_limiter(),
                reader=fake_reader,
            )
            self.assertAlmostEqual(mf["southbound_hkd_b"], 18.0, places=2)
            self.assertLess(mf["cftc_tff_zscore"], -2.0)
            self.assertEqual(mf["cftc_contract"], "SPX_E_MINI")
            self.assertNotIn("margin_buy_pct", mf)  # NEVER fabricates unavailable margin_buy_pct

            # Total failure fails soft to {} (NEVER fabricates values)
            def fail_reader(req, timeout=15, **kwargs) -> bytes:
                raise urllib.error.URLError("offline")

            mf_empty = rm.fetch_l2_microflow_inputs(
                empty_root,
                now_cst=now_dt,
                rate_limiter=_zero_limiter(),
                reader=fail_reader,
            )
            self.assertEqual(mf_empty, {})

    def test_run_once_include_l2_auto_wires_fetch_l2_microflow_inputs(self) -> None:
        now_dt = datetime(2026, 12, 16, 15, 0, tzinfo=CST)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = d / "notify.json"
            cfg.write_text(
                json.dumps({"outbox_path": str(d / "o.jsonl"), "dedupe_path": str(d / "d.json"), "providers": {}}),
                encoding="utf-8",
            )
            store = rm.MonitorStateStore(db_path=d / "mon.sqlite3")
            try:
                with mock.patch.object(rm, "poll_all_feeds", return_value=([], {})), \
                        mock.patch.object(rm, "poll_live_quotes", return_value=({}, {})), \
                        mock.patch.object(rm, "fetch_bluesky_l2_signals", return_value=([], {})), \
                        mock.patch.object(rm, "fetch_substack_l2_signals", return_value=([], {})), \
                        mock.patch.object(
                            rm,
                            "fetch_prediction_market_l2_odds",
                            return_value=({"total_markets": 0, "polymarket": [], "kalshi": []}, {}),
                        ), \
                        mock.patch.object(
                            rm,
                            "fetch_l2_microflow_inputs",
                            return_value={"southbound_hkd_b": 19.2, "margin_buy_pct": 11.7},
                        ) as m_mf:
                    res = rm.run_once(
                        store=store,
                        dry_run=True,
                        notify_config_path=cfg,
                        now_cst=now_dt,
                        include_l2=True,
                    )
                m_mf.assert_called_once()
                l2 = res["l2_advisory"]
                self.assertEqual(l2["counts_by_source"]["exchange_microflow_tff"], 2)
                for sig in l2["signals"]:
                    _assert_mandatory_l2_tags(self, sig)
            finally:
                store.close()

    def test_r2_p1_pit_date_fails_closed_and_cftc_tff_friday_1530_et_lag_and_staleness(self) -> None:
        from datetime import date

        # _pit_date_usable() MUST fail closed on None / empty / whitespace
        today = date(2026, 12, 16)
        self.assertFalse(rm._pit_date_usable(None, today))
        self.assertFalse(rm._pit_date_usable("", today))
        self.assertFalse(rm._pit_date_usable("   ", today))
        self.assertTrue(rm._pit_date_usable("2026-12-15", today))

        # Local state missing observation dates MUST NOT leak
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_dir = root / "equity" / "state"
            state_dir.mkdir(parents=True)
            (state_dir / "market_state.json").write_text(
                json.dumps(
                    {
                        "markets": {
                            "hk_stock": {"southbound_daily_hkd_b": 20.0},
                            "a_share": {"margin_buy_pct": 12.0},
                            "us_stock": {"cftc_tff_zscore": -2.5},
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                rm.fetch_l2_microflow_inputs(root, now_cst=datetime(2026, 12, 16, 15, 0, tzinfo=CST), allow_live_fetch=False),
                {},
            )

            # Local cftc_tff_observation_date = Tuesday 2026-12-08 -> released Friday 2026-12-11 15:30 EST = Sat 2026-12-12 04:30 CST
            (state_dir / "market_state.json").write_text(
                json.dumps(
                    {
                        "markets": {
                            "us_stock": {
                                "cftc_tff_zscore": -2.4,
                                "cftc_contract": "SPX_E_MINI",
                                "cftc_tff_observation_date": "2026-12-08",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            # Friday 10:00 CST (18.5h early!) and Saturday 04:29 CST MUST reject
            self.assertEqual(
                rm.fetch_l2_microflow_inputs(root, now_cst=datetime(2026, 12, 11, 10, 0, tzinfo=CST), allow_live_fetch=False),
                {},
            )
            self.assertEqual(
                rm.fetch_l2_microflow_inputs(root, now_cst=datetime(2026, 12, 12, 4, 29, tzinfo=CST), allow_live_fetch=False),
                {},
            )
            # Saturday 04:30 CST (exact Friday 15:30 EST release) MUST accept
            ok_est = rm.fetch_l2_microflow_inputs(root, now_cst=datetime(2026, 12, 12, 4, 30, tzinfo=CST), allow_live_fetch=False)
            self.assertAlmostEqual(ok_est["cftc_tff_zscore"], -2.4, places=2)
            # Stale (>14 days old, 2026-12-23) MUST reject
            self.assertEqual(
                rm.fetch_l2_microflow_inputs(root, now_cst=datetime(2026, 12, 23, 10, 0, tzinfo=CST), allow_live_fetch=False),
                {},
            )

            # Summer EDT DST check: Tuesday 2026-07-07 -> Friday 2026-07-10 15:30 EDT = Saturday 2026-07-11 03:30 CST
            self.assertFalse(rm._cftc_tff_pit_usable("2026-07-07", datetime(2026, 7, 11, 3, 29, tzinfo=CST)))
            self.assertTrue(rm._cftc_tff_pit_usable("2026-07-07", datetime(2026, 7, 11, 3, 30, tzinfo=CST)))

        # Live CFTC TFF fetch enforces Friday 15:30 ET release lag AND max_age_days=14 staleness
        # 9 historical Tuesdays (2026-10-06 .. 2026-12-01) + latest Tuesday 2026-12-08 with extreme outlier
        cftc_rows = []
        base_nets = [10000, 10100, 9900, 10050, 9950, 10020, 9980, 10010, 9990, -80000]
        for idx, net in enumerate(base_nets):
            rep_day = (datetime(2026, 10, 6, tzinfo=CST) + timedelta(days=7 * idx)).strftime("%Y-%m-%d")
            cftc_rows.append(
                {
                    "report_date_as_yyyy_mm_dd": rep_day,
                    "cftc_contract_market_code": "13874A",
                    "lev_money_positions_long": str(max(0, 90000 + net)),
                    "lev_money_positions_short": "90000",
                }
            )
        cftc_bytes = json.dumps(cftc_rows).encode("utf-8")

        def cftc_only_reader(req, timeout=15, **kwargs) -> bytes:
            if "publicreporting.cftc.gov" in req.full_url:
                return cftc_bytes
            raise urllib.error.URLError("skip hkex")

        with tempfile.TemporaryDirectory() as td:
            empty_root = Path(td)
            # Friday 2026-12-11 10:00 CST: 2026-12-08 row MUST be excluded (no early leak of -80000 outlier!)
            mf_early = rm.fetch_l2_microflow_inputs(
                empty_root,
                now_cst=datetime(2026, 12, 11, 10, 0, tzinfo=CST),
                rate_limiter=_zero_limiter(),
                reader=cftc_only_reader,
            )
            self.assertIn("cftc_tff_zscore", mf_early)
            self.assertGreater(mf_early["cftc_tff_zscore"], -1.5)  # computed without unreleased -80000 outlier!

            # Saturday 2026-12-12 04:30 CST: 2026-12-08 row IS now released and produces extreme short z-score
            mf_released = rm.fetch_l2_microflow_inputs(
                empty_root,
                now_cst=datetime(2026, 12, 12, 4, 30, tzinfo=CST),
                rate_limiter=_zero_limiter(),
                reader=cftc_only_reader,
            )
            self.assertLess(mf_released["cftc_tff_zscore"], -2.5)

            # 2026-12-25 10:00 CST (17 days after latest row 2026-12-08 > max_age_days=14): MUST reject stale live data
            mf_stale = rm.fetch_l2_microflow_inputs(
                empty_root,
                now_cst=datetime(2026, 12, 25, 10, 0, tzinfo=CST),
                rate_limiter=_zero_limiter(),
                reader=cftc_only_reader,
            )
            self.assertNotIn("cftc_tff_zscore", mf_stale)


if __name__ == "__main__":
    unittest.main()

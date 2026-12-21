#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive tests for P1-C Structured In-Session Event Claim Verifier & patch_state_dbs integration."""

from __future__ import annotations

from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_fundamentals_ssot, install_sidecars, patch_state_dbs as psd
from scripts.events import verify_event_claims as vec
from scripts.events.verify_event_claims import (
    ALLOWED_DIRECTIONS,
    ALLOWED_MECHANISM_TAGS,
    CasSourceStore,
    is_gold_asset,
    is_trusted_primary_domain,
    normalize_text_for_match,
    verify_event_claims,
)
from scripts.gir_core import cas, gold_authorization, news_materials
from tests.test_patch_state_dbs import _build_clean_fixture


CUTOFF_CST = "2026-12-04T07:55:00+08:00"
FED_URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261203a.htm"
SEC_URL = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000042/nvda-20261203.htm"
PBOC_URL = "https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/20261204001.html"
HKEX_URL = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1203/2026120300999.htm"
REUTERS_URL = "https://www.reuters.com/markets/us/fed-seen-pausing-december-2026-12-03/"

FED_HTML = (
    b"<!DOCTYPE html><html><head><title>Federal Reserve Press Release</title>"
    b"<script>var hiddenSecret = 'DO NOT MATCH SCRIPT TEXT';</script></head>"
    b"<body><main><h1>Federal Reserve issues FOMC statement</h1>"
    b"<p>In support of its goals, the Committee decided to maintain the target range\n"
    b"for the federal funds rate at   4-1/4 to 4-1/2 percent.</p>"
    b"<p>The Committee will continue reducing its holdings of Treasury securities.</p>"
    b"</main></body></html>"
)
FED_SHA = sha256(FED_HTML).hexdigest()

SEC_HTML = (
    b"<html><body><div><h1>Form 8-K Current Report</h1>"
    b"<p>Freeport-McMoRan Inc. reported higher fourth-quarter copper and gold sales volumes "
    b"and raised full-year operating cash flow guidance by 8 percent.</p>"
    b"</div></body></html>"
)
SEC_SHA = sha256(SEC_HTML).hexdigest()

PBOC_HTML = (
    "<html><body><article><h1>中国人民银行公开市场业务交易公告</h1>"
    "<p>为维护银行体系流动性合理充裕，2026年12月4日人民银行以固定利率、数量招标方式开展了1500亿元逆回购操作，中标利率为1.50%。</p>"
    "</article></body></html>"
).encode("utf-8")
PBOC_SHA = sha256(PBOC_HTML).hexdigest()

HKEX_HTML = (
    b"<html><body><p>Zijin Mining Group Company Limited announces completion of gold reserve "
    b"upgrade and raises annual gold production target to 85 tonnes.</p></body></html>"
)
HKEX_SHA = sha256(HKEX_HTML).hexdigest()


def _make_claim(**overrides) -> dict:
    base = {
        "claim_id": "fed-20261204-hold",
        "published_at_cst": "2026-12-04T03:00:00+08:00",
        "source_tier": "L1",
        "source_url": FED_URL,
        "source_accession_sha256": FED_SHA,
        "verbatim_excerpt": "the Committee decided to maintain the target range for the federal funds rate at 4-1/4 to 4-1/2 percent.",
        "summary_zh": "美联储议息会议维持联邦基金利率目标区间在 4.25% 至 4.50% 不变，并继续缩减国债持有规模。",
        "affected_assets": ["us_stock", "rate_US10Y", "idx_SPX"],
        "mechanism_tag": "monetary_policy",
        "direction": "neutral",
        "falsification_rule": "若美联储发布正式更正公告或在下次会议意外调整目标区间则本判断失效。",
    }
    base.update(overrides)
    return base


def _received(raw, url, at=CUTOFF_CST):
    receipt = {"url": url, "received_at": at, "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw)}
    return json.loads(news_materials.encode_material(raw, receipt, media="html")[1])


class EventClaimVerifierTests(unittest.TestCase):
    def test_receipt_is_the_earliest_directional_eligibility(self):
        for acquired, extra, valid in (
            (CUTOFF_CST, {}, True), ("2026-12-03T23:55:00Z", {}, True),
            ("2026-12-04T07:55:01+08:00", {}, False),
            ("2026-12-04T02:59:59+08:00", {}, False),
            (CUTOFF_CST, {"known_at": "2026-12-04T07:55:01+08:00"}, False),
            (CUTOFF_CST, {"verified_at": "2026-12-04T07:55:01+08:00"}, False),
        ):
            with self.subTest(acquired=acquired, extra=extra):
                store = {FED_SHA: _received(FED_HTML, FED_URL, acquired)}
                actual, rejected, _ = verify_event_claims(
                    [_make_claim(direction="bullish", **extra)], source_store=store, cutoff_cst=CUTOFF_CST)
                self.assertEqual(bool(actual), valid)
                self.assertEqual(bool(rejected), not valid)
                if valid:
                    self.assertEqual(actual[0]["known_at"], CUTOFF_CST)
                    self.assertTrue(actual[0]["action_allowed"])
        actual, _, _ = verify_event_claims(
            [_make_claim(direction="bullish")], source_store={FED_SHA: FED_HTML}, cutoff_cst=CUTOFF_CST)
        self.assertFalse(actual[0]["action_allowed"])
        self.assertEqual(actual[0]["direction"], "vol_only")

    def test_cross_language_english_source_with_chinese_summary_passes(self):
        # Crucially, summary_zh is pure Chinese and does NOT appear anywhere in FED_HTML or SEC_HTML.
        fed_claim = _make_claim(
            verbatim_excerpt=(
                "the Committee decided to maintain   the target range\n\t"
                "for the federal funds rate at 4-1/4 to 4-1/2 percent."
            ),
        )
        sec_claim = _make_claim(
            claim_id="sec-20261204-fcx-guidance",
            source_url=SEC_URL,
            source_accession_sha256=SEC_SHA,
            verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
            summary_zh="自由港迈克墨伦上调全年经营现金流指引 8%，铜金销量高于前季预期。",
            affected_assets=["us_stock", "NVDA"],
            mechanism_tag="earnings_guidance",
            direction="bullish",
            falsification_rule="若公司后续提交 8-K/A 修正指引或四季度实际销量低于指引下限则失效。",
        )
        pboc_claim = _make_claim(
            claim_id="pboc-20261204-omo",
            source_url=PBOC_URL,
            source_accession_sha256=PBOC_SHA,
            verbatim_excerpt="开展了1500亿元逆回购操作，中标利率为1.50%。",
            summary_zh="央行当日开展 1500 亿元逆回购投放，操作利率维持 1.50% 平稳。",
            affected_assets=["a_share", "rates_bonds_core", "channel:reverse_repo"],
            mechanism_tag="liquidity_flow",
            direction="neutral",
            falsification_rule="若央行当日盘后更正公告或 DR007 显著偏离政策利率超过 30bp 则失效。",
        )
        store = {
            FED_SHA: _received(FED_HTML, FED_URL),
            SEC_SHA: _received(SEC_HTML, SEC_URL),
            PBOC_SHA: _received(PBOC_HTML, PBOC_URL),
        }
        # Confirm Chinese summary is NOT present inside English bytes
        self.assertNotIn(fed_claim["summary_zh"], FED_HTML.decode("utf-8"))
        self.assertNotIn(sec_claim["summary_zh"], SEC_HTML.decode("utf-8"))

        verified, rejected, summary = verify_event_claims(
            [fed_claim, sec_claim, pboc_claim],
            cutoff_cst=CUTOFF_CST,
            source_store=store,
            gold_new_buy_blocked=True,
        )
        self.assertEqual(rejected, [])
        self.assertEqual(len(verified), 3)
        self.assertEqual(summary["verified_count"], 3)
        self.assertEqual(summary["rejected_count"], 0)
        self.assertEqual(summary["l1_verified_count"], 3)
        self.assertTrue(summary["source_store_provided"])
        for item in verified:
            self.assertTrue(item["source_bytes_verified"])
            self.assertTrue(item["excerpt_verified"])
            self.assertFalse(item["gold_mutex_clamped"])
            self.assertTrue(item["action_allowed"])

    def test_anti_lookahead_rejects_even_one_second_past_cutoff(self):
        exact_ok = _make_claim(
            claim_id="exact-at-cutoff",
            published_at_cst="2026-12-04T07:55:00+08:00",
        )
        one_sec_late = _make_claim(
            claim_id="one-second-late-cst",
            published_at_cst="2026-12-04T07:55:01+08:00",
        )
        one_sec_late_utc = _make_claim(
            claim_id="one-second-late-utc",
            published_at_cst="2026-12-03T23:55:01Z",  # == 2026-12-04T07:55:01+08:00
        )
        naive_ts = _make_claim(
            claim_id="naive-timestamp",
            published_at_cst="2026-12-04T07:00:00",
        )
        verified, rejected, summary = verify_event_claims(
            [exact_ok, one_sec_late, one_sec_late_utc, naive_ts],
            cutoff_cst=CUTOFF_CST,
            source_store={FED_SHA: FED_HTML},
        )
        self.assertEqual([c["claim_id"] for c in verified], ["exact-at-cutoff"])
        rej_map = {r["claim_id"]: r["reasons"] for r in rejected}
        self.assertIn("lookahead_violation", rej_map["one-second-late-cst"])
        self.assertIn("lookahead_violation", rej_map["one-second-late-utc"])
        self.assertIn("invalid_published_at", rej_map["naive-timestamp"])
        self.assertEqual(summary["rejection_reason_counts"]["lookahead_violation"], 2)
        self.assertEqual(len(summary["hard_failures"]), 2)

    def test_sha256_tamper_and_missing_excerpt_rejections(self):
        # 1. Wrong SHA-256 hash in claim
        wrong_sha = _make_claim(
            claim_id="wrong-sha",
            source_accession_sha256="a" * 64,
        )
        # 2. Tampered bytes stored under claimed SHA-256 in source store
        tampered_bytes = FED_HTML + b"<!-- tampered -->"
        tampered_claim = _make_claim(
            claim_id="tampered-bytes",
            source_accession_sha256=FED_SHA,
        )
        # 3. Verbatim excerpt not present in archived primary source
        missing_excerpt = _make_claim(
            claim_id="missing-excerpt",
            verbatim_excerpt="The Committee decided to cut rates by 150 basis points immediately.",
        )
        # 4. Excerpt hidden inside <script> tag must NOT match visible text
        script_excerpt = _make_claim(
            claim_id="script-hidden-excerpt",
            verbatim_excerpt="DO NOT MATCH SCRIPT TEXT",
        )

        # Test against authentic store
        verified, rejected, summary = verify_event_claims(
            [wrong_sha, missing_excerpt, script_excerpt],
            cutoff_cst=CUTOFF_CST,
            source_store={FED_SHA: FED_HTML},
        )
        self.assertEqual(verified, [])
        rej_map = {r["claim_id"]: r["reasons"] for r in rejected}
        self.assertIn("sha256_mismatch", rej_map["wrong-sha"])
        self.assertIn("excerpt_not_found_in_source", rej_map["missing-excerpt"])
        self.assertIn("excerpt_not_found_in_source", rej_map["script-hidden-excerpt"])
        self.assertEqual(summary["rejection_reason_counts"]["sha256_mismatch"], 1)
        self.assertEqual(summary["rejection_reason_counts"]["excerpt_not_found_in_source"], 2)

        # Test tampered bytes mapped to claimed SHA-256
        v2, r2, s2 = verify_event_claims(
            [tampered_claim],
            cutoff_cst=CUTOFF_CST,
            source_store={FED_SHA: tampered_bytes},
        )
        self.assertEqual(v2, [])
        self.assertEqual(r2[0]["reasons"], ["sha256_mismatch"])
        self.assertEqual(len(s2["hard_failures"]), 1)

    def test_cas_source_store_and_news_materials_packet_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Archive SEC_HTML as news_materials packet
            receipt = {
                "url": SEC_URL,
                "received_at": "2026-12-04T06:10:00+08:00",
                "byte_length": len(SEC_HTML),
                "source_sha256": SEC_SHA,
            }
            rel_path, packet_bytes = news_materials.encode_material(SEC_HTML, receipt, media="html")
            pkt_path = root / rel_path
            pkt_path.parent.mkdir(parents=True, exist_ok=True)
            pkt_path.write_bytes(packet_bytes)

            # Archive FED_HTML directly in equity/state/event_sources/<sha>.html
            ev_src_dir = root / "equity" / "state" / "event_sources"
            ev_src_dir.mkdir(parents=True, exist_ok=True)
            fed_file = ev_src_dir / f"{FED_SHA}.html"
            fed_file.write_bytes(FED_HTML)

            store = CasSourceStore(repo_root=root)
            c_fed = _make_claim(claim_id="cas-fed")
            c_sec = _make_claim(
                claim_id="cas-sec-packet",
                source_url=SEC_URL,
                source_accession_sha256=SEC_SHA,
                verbatim_excerpt="reported higher fourth-quarter copper and gold sales volumes",
                summary_zh="公司披露四季度铜金销量环比走高。",
                affected_assets=["us_stock"],
                mechanism_tag="earnings_guidance",
                direction="bullish",
            )
            verified, rejected, _ = verify_event_claims(
                [c_fed, c_sec],
                cutoff_cst=CUTOFF_CST,
                source_store=store,
            )
            self.assertEqual(rejected, [])
            self.assertEqual(len(verified), 2)
            self.assertTrue(all(c["source_bytes_verified"] and c["excerpt_verified"] for c in verified))

            # Tamper with on-disk file in event_sources -> must fail sha256_mismatch!
            fed_file.write_bytes(FED_HTML + b" TAMPERED")
            v_tamper, r_tamper, _ = verify_event_claims(
                [c_fed],
                cutoff_cst=CUTOFF_CST,
                source_store=CasSourceStore(repo_root=root),
            )
            self.assertEqual(v_tamper, [])
            self.assertEqual(r_tamper[0]["reasons"], ["sha256_mismatch"])

    def test_untrusted_domain_rejected_for_l1_and_l2_hint_auto_clamped_to_vol_only(self):
        l1_media = _make_claim(
            claim_id="l1-reuters-rejected",
            source_tier="L1",
            source_url=REUTERS_URL,
        )
        l1_spoof = _make_claim(
            claim_id="l1-spoof-domain",
            source_tier="L1",
            source_url="https://www.federalreserve.gov.evil.com/newsevents/press.htm",
        )
        l2_bullish = _make_claim(
            claim_id="l2-reuters-clamped",
            source_tier="L2_hint",
            source_url=REUTERS_URL,
            source_accession_sha256="",
            verbatim_excerpt="Traders expect the Fed to hold rates steady at the December meeting.",
            summary_zh="外媒报道市场预期美联储 12 月维持利率不变，仅作波动监测线索。",
            direction="bullish",
        )
        l2_bearish = _make_claim(
            claim_id="l2-media-bearish-clamped",
            source_tier="L2_hint",
            source_url="https://www.bloomberg.com/news/articles/2026-12-03/tariff-rumor",
            source_accession_sha256=None,
            verbatim_excerpt="Officials are discussing potential tariff adjustments.",
            summary_zh="媒体传闻关税讨论，降级为仅观察波动，不形成方向信号。",
            direction="bearish",
        )
        verified, rejected, summary = verify_event_claims(
            [l1_media, l1_spoof, l2_bullish, l2_bearish],
            cutoff_cst=CUTOFF_CST,
            source_store={FED_SHA: FED_HTML},
        )
        rej_map = {r["claim_id"]: r["reasons"] for r in rejected}
        self.assertIn("untrusted_domain", rej_map["l1-reuters-rejected"])
        self.assertIn("untrusted_domain", rej_map["l1-spoof-domain"])

        self.assertEqual(len(verified), 2)
        for item in verified:
            self.assertEqual(item["source_tier"], "L2_hint")
            self.assertEqual(item["direction"], "vol_only")
            self.assertTrue(item["direction_clamped"])
        self.assertEqual(summary["l2_hint_verified_count"], 2)
        self.assertEqual(summary["l2_clamped_count"], 2)
        self.assertFalse(is_trusted_primary_domain("https://www.federalreserve.gov.evil.com/a"))
        self.assertTrue(is_trusted_primary_domain(FED_URL))
        self.assertTrue(is_trusted_primary_domain(HKEX_URL))

    def test_gold_tier0_mutex_clamps_bullish_gold_assets_including_601899_fcx_518880(self):
        # Verify canonical gold lock sets are synced with gold_authorization.py
        for code in gold_authorization.GOLD_LOCKED_STOCK_CODES:
            self.assertTrue(is_gold_asset(code), code)
        for dkey in gold_authorization.GOLD_DOSSIER_KEYS:
            self.assertTrue(is_gold_asset(dkey), dkey)
        for asset in ("cmd_XAU", "cmd_GC", "cmd_AU0", "518880", "GLD", "601899", "600547", "02899.HK", "06181.HK", "01929.HK", "NEM", "FCX"):
            self.assertTrue(is_gold_asset(asset), asset)
        self.assertFalse(is_gold_asset("NVDA"))
        self.assertFalse(is_gold_asset("510300"))

        c_601899 = _make_claim(
            claim_id="gold-601899-bull",
            source_url=HKEX_URL,
            source_accession_sha256=HKEX_SHA,
            verbatim_excerpt="raises annual gold production target to 85 tonnes.",
            summary_zh="紫金矿业上调年度产金目标至 85 吨，产量扩张符合预期。",
            affected_assets=["601899", "02899.HK"],
            mechanism_tag="earnings_guidance",
            direction="bullish",
        )
        c_fcx = _make_claim(
            claim_id="gold-fcx-bull",
            source_url=SEC_URL,
            source_accession_sha256=SEC_SHA,
            verbatim_excerpt="reported higher fourth-quarter copper and gold sales volumes",
            summary_zh="自由港迈克墨伦披露铜金销量超预期。",
            affected_assets=["FCX"],
            mechanism_tag="earnings_guidance",
            direction="bullish",
        )
        c_518880 = _make_claim(
            claim_id="gold-518880-bull",
            source_url=FED_URL,
            source_accession_sha256=FED_SHA,
            verbatim_excerpt="the Committee decided to maintain the target range",
            summary_zh="联储按兵不动缓解实际利率上行压力，黄金 ETF 与伦敦金现货短线回稳。",
            affected_assets=["518880", "cmd_XAU", "GLD"],
            mechanism_tag="monetary_policy",
            direction="bullish",
        )
        c_gold_bearish = _make_claim(
            claim_id="gold-601899-bear",
            source_url=FED_URL,
            source_accession_sha256=FED_SHA,
            verbatim_excerpt="continue reducing its holdings of Treasury securities.",
            summary_zh="持续缩表压制贵金属估值，黄金及金矿板块短线承压。",
            affected_assets=["601899", "518880"],
            mechanism_tag="liquidity_flow",
            direction="bearish",
        )
        c_non_gold = _make_claim(
            claim_id="nongold-nvda-bull",
            source_url=SEC_URL,
            source_accession_sha256=SEC_SHA,
            verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
            summary_zh="非黄金科技龙头现金流指引上调。",
            affected_assets=["NVDA"],
            mechanism_tag="earnings_guidance",
            direction="bullish",
        )
        store = {FED_SHA: _received(FED_HTML, FED_URL), SEC_SHA: _received(SEC_HTML, SEC_URL),
                 HKEX_SHA: _received(HKEX_HTML, HKEX_URL)}

        # With gold_new_buy_blocked=True: bullish gold claims MUST be clamped!
        verified, rejected, summary = verify_event_claims(
            [c_601899, c_fcx, c_518880, c_gold_bearish, c_non_gold],
            cutoff_cst=CUTOFF_CST,
            source_store=store,
            gold_new_buy_blocked=True,
        )
        self.assertEqual(rejected, [])
        by_id = {c["claim_id"]: c for c in verified}
        for gid in ("gold-601899-bull", "gold-fcx-bull", "gold-518880-bull"):
            self.assertTrue(by_id[gid]["targets_gold_asset"], gid)
            self.assertTrue(by_id[gid]["gold_mutex_clamped"], gid)
            self.assertFalse(by_id[gid]["action_allowed"], gid)
            self.assertNotIn("Tier 0", by_id[gid].get("gold_mutex_note", ""))
        # Bearish gold claim & non-gold bullish claim are NOT gold-mutex-clamped
        self.assertFalse(by_id["gold-601899-bear"]["gold_mutex_clamped"])
        self.assertTrue(by_id["gold-601899-bear"]["action_allowed"])
        self.assertFalse(by_id["nongold-nvda-bull"]["gold_mutex_clamped"])
        self.assertTrue(by_id["nongold-nvda-bull"]["action_allowed"])
        self.assertEqual(summary["gold_mutex_clamped_count"], 3)

        # With gold_new_buy_blocked=False: bullish gold claims are NOT clamped
        v_open, r_open, s_open = verify_event_claims(
            [c_601899, c_fcx, c_518880],
            cutoff_cst=CUTOFF_CST,
            source_store=store,
            gold_new_buy_blocked=False,
        )
        self.assertEqual(r_open, [])
        self.assertTrue(all(not c["gold_mutex_clamped"] and c["action_allowed"] for c in v_open))
        self.assertEqual(s_open["gold_mutex_clamped_count"], 0)

    def test_schema_enums_falsification_duplicate_and_unknown_asset_rejections(self):
        c_ok = _make_claim(claim_id="dup-id-1")
        c_dup = _make_claim(claim_id="dup-id-1")
        c_bad_mech = _make_claim(claim_id="bad-mech", mechanism_tag="vibes_momentum")
        c_no_fals = _make_claim(claim_id="no-fals", falsification_rule="TBD")
        c_bad_asset = _make_claim(claim_id="bad-asset", affected_assets=["FAKE_TICKER_999999"])
        c_bad_dir = _make_claim(claim_id="bad-dir", direction="strong_buy")

        verified, rejected, summary = verify_event_claims(
            [c_ok, c_dup, c_bad_mech, c_no_fals, c_bad_asset, c_bad_dir],
            cutoff_cst=CUTOFF_CST,
            source_store={FED_SHA: FED_HTML},
        )
        self.assertEqual([c["claim_id"] for c in verified], ["dup-id-1"])
        rej_map = {r["claim_id"]: r["reasons"] for r in rejected}
        self.assertIn("duplicate_claim_id", rej_map["dup-id-1"])
        self.assertIn("invalid_mechanism_tag", rej_map["bad-mech"])
        self.assertIn("missing_falsification_rule", rej_map["no-fals"])
        self.assertIn("unknown_affected_asset", rej_map["bad-asset"])
        self.assertIn("invalid_direction", rej_map["bad-dir"])
        self.assertEqual(summary["rejected_count"], 5)
        self.assertEqual(
            normalize_text_for_match("  Fed\u00a0kept\n\trates\u3000steady  "),
            "Fed kept rates steady",
        )
        self.assertIn("monetary_policy", ALLOWED_MECHANISM_TAGS)
        self.assertEqual(ALLOWED_DIRECTIONS, frozenset({"bullish", "bearish", "vol_only", "neutral"}))

    def test_centralized_gold_lock_constants_shared_from_gold_authorization(self):
        # All canonical gold-lock sets live in gir_core/gold_authorization.py and are shared without duplication.
        for attr in (
            "ASHARE_GOLD_LOCKED_STOCKS",
            "GOLD_LOCKED_STOCK_CODES",
            "GOLD_DOSSIER_KEYS",
            "GOLD_COMMODITY_IDS",
            "GOLD_ETF_CODES",
            "GOLD_EXTRA_STOCK_CODES",
            "GOLD_EXTRA_DOSSIER_KEYS",
        ):
            self.assertTrue(hasattr(gold_authorization, attr), f"Missing {attr} in gold_authorization")
        self.assertIs(vec.GOLD_ETF_CODES, gold_authorization.GOLD_ETF_CODES)
        self.assertIs(vec.GOLD_COMMODITY_IDS, gold_authorization.GOLD_COMMODITY_IDS)
        self.assertIs(vec.GOLD_EXTRA_STOCK_CODES, gold_authorization.GOLD_EXTRA_STOCK_CODES)
        self.assertIs(vec.GOLD_EXTRA_DOSSIER_KEYS, gold_authorization.GOLD_EXTRA_DOSSIER_KEYS)
        self.assertIs(psd.GOLD_ETF_CODES, gold_authorization.GOLD_ETF_CODES)
        self.assertEqual(
            psd.GOLD_DOSSIER_KEYS,
            gold_authorization.GOLD_DOSSIER_KEYS | gold_authorization.GOLD_EXTRA_DOSSIER_KEYS,
        )
        self.assertIs(vec.SHA256_HEX_RE, cas.SHA256_HEX_RE)

    def test_trivial_and_punctuation_excerpts_rejected(self):
        # Even if the exact trivial token literally appears in the archived HTML, it MUST be rejected!
        doc_html = (
            b"<html><body><p>...... --- === !!! Cookie Short text AAAAAAAAAAAAAAAA "
            + "央行逆回购 人民银行开展逆回购操作维护流动性平稳。".encode("utf-8")
            + b" Federal Reserve maintained benchmark interest rates today.</p></body></html>"
        )
        doc_sha = sha256(doc_html).hexdigest()

        bad_excerpts = [
            ("punct-dots", "......"),
            ("punct-symbols", "--- === !!!"),
            ("single-word-cookie", "Cookie"),
            ("two-short-words", "Short text"),
            ("one-long-token", "AAAAAAAAAAAAAAAA"),
            ("short-cjk-5chars", "央行逆回购"),
        ]
        claims = [
            _make_claim(
                claim_id=cid,
                source_accession_sha256=doc_sha,
                verbatim_excerpt=excerpt,
            )
            for cid, excerpt in bad_excerpts
        ]
        # Valid non-CJK (>=16 non-punct chars & >=3 word tokens) and valid CJK (>=8 CJK chars) MUST pass
        claims.append(
            _make_claim(
                claim_id="valid-english-density",
                source_accession_sha256=doc_sha,
                verbatim_excerpt="Federal Reserve maintained benchmark interest rates today.",
            )
        )
        claims.append(
            _make_claim(
                claim_id="valid-cjk-density",
                source_accession_sha256=doc_sha,
                verbatim_excerpt="人民银行开展逆回购操作维护流动性平稳。",
            )
        )
        verified, rejected, summary = verify_event_claims(
            claims,
            cutoff_cst=CUTOFF_CST,
            source_store={doc_sha: doc_html},
        )
        self.assertEqual([c["claim_id"] for c in verified], ["valid-english-density", "valid-cjk-density"])
        rej_map = {r["claim_id"]: r["reasons"] for r in rejected}
        for cid, _ in bad_excerpts:
            self.assertIn("excerpt_not_found_in_source", rej_map[cid], cid)
        self.assertEqual(summary["rejection_reason_counts"]["excerpt_not_found_in_source"], len(bad_excerpts))

    def test_l1_fails_closed_when_source_store_is_none_and_unverified_flag_never_emits_verified(self):
        l1_claim = _make_claim(claim_id="l1-no-store")
        l2_claim = _make_claim(
            claim_id="l2-no-store",
            source_tier="L2_hint",
            source_url=REUTERS_URL,
            source_accession_sha256="",
            verbatim_excerpt="Traders expect the Fed to hold rates steady at the December meeting.",
            direction="bullish",
        )

        # 1. Default source_store=None: L1 MUST fail closed with sha256_mismatch; L2_hint remains vol_only
        v_default, r_default, s_default = verify_event_claims(
            [l1_claim, l2_claim],
            cutoff_cst=CUTOFF_CST,
            source_store=None,
        )
        self.assertEqual([c["claim_id"] for c in v_default], ["l2-no-store"])
        self.assertEqual(v_default[0]["direction"], "vol_only")
        self.assertEqual(len(r_default), 1)
        self.assertEqual(r_default[0]["claim_id"], "l1-no-store")
        self.assertIn("sha256_mismatch", r_default[0]["reasons"])
        self.assertEqual(s_default["l1_verified_count"], 0)
        self.assertEqual(len(s_default["hard_failures"]), 1)

        # 2. Explicit test-only allow_unverified_store=True: NEVER emits verification_status == "verified"!
        v_schema, r_schema, s_schema = verify_event_claims(
            [l1_claim],
            cutoff_cst=CUTOFF_CST,
            source_store=None,
            allow_unverified_store=True,
        )
        self.assertEqual(r_schema, [])
        self.assertEqual(len(v_schema), 1)
        self.assertEqual(v_schema[0]["verification_status"], "schema_only_unverified")
        self.assertNotEqual(v_schema[0]["verification_status"], "verified")
        self.assertFalse(v_schema[0]["source_bytes_verified"])
        self.assertFalse(v_schema[0]["excerpt_verified"])
        self.assertEqual(s_schema["l1_verified_count"], 0)
        self.assertTrue(s_schema["allow_unverified_store"])

        # 3. Even if allow_unverified_store=True, providing an actual store with missing bytes still fails closed!
        v_empty, r_empty, _ = verify_event_claims(
            [l1_claim],
            cutoff_cst=CUTOFF_CST,
            source_store={},
            allow_unverified_store=True,
        )
        self.assertEqual(v_empty, [])
        self.assertEqual(r_empty[0]["reasons"], ["sha256_mismatch"])

    def test_extra_trusted_domains_filtered_after_lstrip_dot(self):
        self.assertFalse(
            is_trusted_primary_domain(
                "https://evil-untrusted-host.com/release/1",
                extra_trusted_domains=["...", ".", "   ", ".."],
            )
        )
        self.assertTrue(
            is_trusted_primary_domain(
                "https://ir.custom-issuer.org/press/2026",
                extra_trusted_domains=["..custom-issuer.org."],
            )
        )

    def test_sharded_cas_json_gz_symlink_fallthrough_and_single_pass_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Sharded .json.gz in equity/state/frozen_research/objects/<sha[:2]>/<sha>.json.gz
            frozen_payload = json.dumps(
                {
                    "agency": "Federal Reserve",
                    "statement": "The Committee decided to maintain the target range for the federal funds rate.",
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            frozen_sha = sha256(frozen_payload).hexdigest()
            frozen_obj_dir = root / "equity/state/frozen_research/objects" / frozen_sha[:2]
            frozen_obj_dir.mkdir(parents=True, exist_ok=True)
            (frozen_obj_dir / f"{frozen_sha}.json.gz").write_bytes(cas.compress_json_gz(frozen_payload))

            # 2. Sharded .txt in frozen_research/objects/<sha[:2]>/<sha>.txt
            txt_bytes = b"Official Bank of Japan statement holding short-term policy interest rate steady at 0.5 percent."
            txt_sha = sha256(txt_bytes).hexdigest()
            txt_dir = root / "equity/state/frozen_research/objects" / txt_sha[:2]
            txt_dir.mkdir(parents=True, exist_ok=True)
            (txt_dir / f"{txt_sha}.txt").write_bytes(txt_bytes)

            # 3. Gzipped news_materials packet (.json.gz) in equity/state/event_materials/
            sec_receipt = {
                "url": SEC_URL,
                "received_at": "2026-12-04T06:10:00+08:00",
                "byte_length": len(SEC_HTML),
                "source_sha256": SEC_SHA,
            }
            rel_pkt_path, pkt_bytes = news_materials.encode_material(SEC_HTML, sec_receipt, media="html")
            pkt_gz_path = root / rel_pkt_path.parent / f"{rel_pkt_path.stem}.json.gz"
            pkt_gz_path.parent.mkdir(parents=True, exist_ok=True)
            pkt_gz_path.write_bytes(cas.compress_json_gz(pkt_bytes))

            # 4. Plant a symlink in higher-priority event_sources/ for frozen_sha & corrupt .json.gz for txt_sha
            #    so _find_on_disk MUST `continue` (not return None) and still resolve from frozen_research/objects!
            ev_src_dir = root / "equity/state/event_sources"
            ev_src_dir.mkdir(parents=True, exist_ok=True)
            outside_file = root / "outside_secret.txt"
            outside_file.write_text("outside", encoding="utf-8")
            (ev_src_dir / f"{frozen_sha}.json").symlink_to(outside_file)
            (ev_src_dir / f"{txt_sha}.json.gz").write_bytes(b"NOT_VALID_GZIP_STREAM")

            store = CasSourceStore(repo_root=root)

            # Single-pass resolve returns 3-tuple (text, err, found) and only reads disk ONCE per claim!
            with patch.object(store, "_find_on_disk", wraps=store._find_on_disk) as spy_find:
                c_frozen = _make_claim(
                    claim_id="sharded-frozen-gz",
                    source_accession_sha256=frozen_sha,
                    verbatim_excerpt="The Committee decided to maintain the target range for the federal funds rate.",
                )
                c_txt = _make_claim(
                    claim_id="sharded-frozen-txt",
                    source_url="https://www.boj.or.jp/en/mopo/mpmdeci/mpr_2026/k261204a.pdf",
                    source_accession_sha256=txt_sha,
                    verbatim_excerpt="holding short-term policy interest rate steady at 0.5 percent.",
                    summary_zh="日本央行维持短期政策利率在 0.5% 不变。",
                    affected_assets=["non_us_global_satellite", "idx_N225"],
                )
                c_pkt_gz = _make_claim(
                    claim_id="material-packet-gz",
                    source_url=SEC_URL,
                    source_accession_sha256=SEC_SHA,
                    verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
                    summary_zh="公司上调全年经营现金流指引 8%。",
                    affected_assets=["us_stock"],
                    mechanism_tag="earnings_guidance",
                    direction="bullish",
                )
                verified, rejected, _ = verify_event_claims(
                    [c_frozen, c_txt, c_pkt_gz],
                    cutoff_cst=CUTOFF_CST,
                    source_store=store,
                )
                self.assertEqual(rejected, [])
                self.assertEqual(len(verified), 3)
                self.assertTrue(all(c["verification_status"] == "verified" for c in verified))
                # Exactly 1 _find_on_disk call per claim (single-pass resolve, no double contains()+resolve()!)
                self.assertEqual(spy_find.call_count, 3)

            # Direct CasSourceStore.resolve() returns 3-tuple (text, err, found)
            txt_out, err_out, found_out = store.resolve(frozen_sha, source_url=FED_URL)
            self.assertIsNone(err_out)
            self.assertTrue(found_out)
            self.assertIn("federal funds rate", txt_out or "")
            missing_txt, missing_err, missing_found = store.resolve("f" * 64)
            self.assertIsNone(missing_txt)
            self.assertEqual(missing_err, "sha256_mismatch")
            self.assertFalse(missing_found)


class PatchStateDbsEventClaimsIntegrationTests(unittest.TestCase):
    def test_apply_without_event_claims_does_not_create_verified_claims_file_and_rejects_raw_fundamentals_mutations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_clean_fixture(root, edition_id="2026-12-04_0730", as_of_date="2026-12-04")
            patch_path = root / "equity/state/_edition_patch.json"
            ma_before = (root / "equity/state/multi_asset_channels.json").read_bytes()

            # 1. Raw dict mutation on stock_fundamentals / etf_fundamentals MUST fail loudly (no silent no-op!)
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-04_0730",
                        "as_of_date": "2026-12-04",
                        "stock_fundamentals": {"updated": []},
                        "etf_fundamentals": {"updated": []},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_bad, err_bad = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_bad), redirect_stderr(err_bad):
                rc_bad = psd.main(["--apply"])
            self.assertEqual(rc_bad, 1)
            self.assertIn("build_fundamentals_ssot.py", err_bad.getvalue())
            self.assertEqual((root / "equity/state/multi_asset_channels.json").read_bytes(), ma_before)
            self.assertFalse((root / "equity/state/stock_fundamentals.json").exists())

            # 2. Conflicting rebuild_fundamentals=True with stock_fundamentals.rebuild=False MUST fail loudly
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-04_0730",
                        "as_of_date": "2026-12-04",
                        "rebuild_fundamentals": True,
                        "stock_fundamentals": {"rebuild": False},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_cf, err_cf = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_cf), redirect_stderr(err_cf):
                rc_cf = psd.main(["--apply"])
            self.assertEqual(rc_cf, 1)
            self.assertIn("conflicts", err_cf.getvalue())

            # 3. Clean apply without event_claims or raw fundamentals succeeds and does NOT create verified_event_claims.json
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-04_0730",
                        "as_of_date": "2026-12-04",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_buf, err_buf = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = psd.main(["--apply"])
            self.assertEqual(rc, 0, err_buf.getvalue())
            self.assertFalse(patch_path.exists())
            self.assertFalse((root / "equity/state/verified_event_claims.json").exists())

            # --inspect event-claims cleanly reports exists=False before any event_claims are supplied
            insp_buf = StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(insp_buf):
                rc_insp = psd.main(["--inspect", "event-claims"])
            self.assertEqual(rc_insp, 0)
            insp = json.loads(insp_buf.getvalue())
            self.assertFalse(insp["exists"])
            self.assertEqual(insp["total_claims"], 0)
            self.assertIn("monetary_policy", insp["patch_schema_hint"]["allowed_mechanism_tags"])

    def test_apply_rebuild_fundamentals_atomically_writes_stock_and_etf_ssot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_clean_fixture(root, edition_id="2026-12-04_0730", as_of_date="2026-12-04")
            # Seed minimal inputs required by build_fundamentals_ssot
            (root / "equity/state/stock_challenger.json").write_text(
                json.dumps({"stocks": []}, ensure_ascii=False),
                encoding="utf-8",
            )
            (root / "equity/state/klines").mkdir(parents=True, exist_ok=True)
            (root / "equity/state/klines/manifest.json").write_text(
                json.dumps({"catalog": []}, ensure_ascii=False),
                encoding="utf-8",
            )
            # Advance gold_snap & market_state to new edition so deep_dossiers/etf_universe advance on apply
            for rel, key, val in (
                ("gold/data_snapshot.json", "edition_id", "2026-12-04_1130"),
                ("equity/state/market_state.json", "edition_id", "2026-12-04_1130"),
            ):
                p = root / rel
                doc = json.loads(p.read_text(encoding="utf-8"))
                doc[key] = val
                if rel.endswith("market_state.json"):
                    doc["as_of_cst"] = "2026-12-04T11:35:00+08:00"
                p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

            patch_path = root / "equity/state/_edition_patch.json"
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-04_1130",
                        "as_of_date": "2026-12-04",
                        "rebuild_fundamentals": True,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_buf, err_buf = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = psd.main(["--apply"])
            self.assertEqual(rc, 0, err_buf.getvalue())
            stock_fund_path = root / "equity/state/stock_fundamentals.json"
            etf_fund_path = root / "equity/state/etf_fundamentals.json"
            self.assertTrue(stock_fund_path.is_file())
            self.assertTrue(etf_fund_path.is_file())
            stock_doc = json.loads(stock_fund_path.read_text(encoding="utf-8"))
            etf_doc = json.loads(etf_fund_path.read_text(encoding="utf-8"))
            # Newly rebuilt SSOT MUST reflect the newly merged edition_id from the SAME transaction!
            self.assertEqual(stock_doc["edition_id"], "2026-12-04_1130")
            self.assertEqual(etf_doc["edition_id"], "2026-12-04_1130")
            self.assertEqual(stock_doc["total_stocks"], 6)
            self.assertEqual(etf_doc["total_etfs"], 141)
            # Byte-for-byte deterministic parity with build_fundamentals_ssot --check!
            build_fundamentals_ssot.write_ssot_outputs(root, check_only=True)

            # Also verify per-key {"rebuild": true} form works cleanly
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-04_1130",
                        "as_of_date": "2026-12-04",
                        "stock_fundamentals": {"rebuild": True},
                        "etf_fundamentals": {"rebuild": True},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_2, err_2 = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_2), redirect_stderr(err_2):
                rc_2 = psd.main(["--apply"])
            self.assertEqual(rc_2, 0, err_2.getvalue())
            build_fundamentals_ssot.write_ssot_outputs(root, check_only=True)

    def test_source_materials_requires_direct_https_url_and_blocks_url_spoofing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_clean_fixture(root, edition_id="2026-12-04_0730", as_of_date="2026-12-04")
            patch_path = root / "equity/state/_edition_patch.json"
            verified_path = root / "equity/state/verified_event_claims.json"

            # 1. Missing 'url' on staged source_materials -> MUST fail loudly!
            missing_url_patch = {
                "edition_id": "2026-12-04_0730",
                "as_of_date": "2026-12-04",
                "event_claims": {
                    "source_materials": [
                        {
                            "body_b64": b64encode(SEC_HTML).decode("ascii"),
                            "source_sha256": SEC_SHA,
                            "media": "html",
                        }
                    ],
                    "claims": [
                        _make_claim(
                            claim_id="unattributed-blob",
                            source_url=SEC_URL,
                            source_accession_sha256=SEC_SHA,
                            verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
                        )
                    ],
                },
            }
            patch_path.write_text(json.dumps(missing_url_patch, ensure_ascii=False), encoding="utf-8")
            out_m, err_m = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_m), redirect_stderr(err_m):
                rc_m = psd.main(["--apply"])
            self.assertEqual(rc_m, 1)
            self.assertIn("requires a valid direct HTTPS 'url'", err_m.getvalue())
            self.assertFalse(verified_path.exists())

            # 2. Attributed url=SEC_URL while claim spoofs source_url=FED_URL -> MUST fail sha256_mismatch!
            spoof_url_patch = {
                "edition_id": "2026-12-04_0730",
                "as_of_date": "2026-12-04",
                "event_claims": {
                    "source_materials": [
                        {
                            "body_b64": b64encode(SEC_HTML).decode("ascii"),
                            "source_sha256": SEC_SHA,
                            "media": "html",
                            "url": SEC_URL,
                        }
                    ],
                    "claims": [
                        _make_claim(
                            claim_id="spoofed-url-claim",
                            source_url=FED_URL,
                            source_accession_sha256=SEC_SHA,
                            verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
                        )
                    ],
                },
            }
            patch_path.write_text(json.dumps(spoof_url_patch, ensure_ascii=False), encoding="utf-8")
            out_s, err_s = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_s), redirect_stderr(err_s):
                rc_s = psd.main(["--apply"])
            self.assertEqual(rc_s, 1)
            self.assertIn("sha256_mismatch", err_s.getvalue())
            self.assertFalse(verified_path.exists())

    def test_duplicate_packet_in_policy_calendar_and_event_claims_deduplicates_without_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            edition_id = "2026-12-04_0730"
            as_of_date = "2026-12-04"
            _build_clean_fixture(root, edition_id=edition_id, as_of_date=as_of_date)

            title = "Freeport-McMoRan Form 8-K Current Report Guidance Update"
            quote = "Freeport-McMoRan Inc. reported higher fourth-quarter copper and gold sales volumes and raised full-year operating cash flow guidance by 8 percent."
            raw_html = f"<main><h1>{title}</h1><p>{quote}</p></main>".encode("utf-8")
            raw_sha = sha256(raw_html).hexdigest()
            received_at = "2026-12-04T06:00:19+08:00"
            published_at = "2026-12-04T06:00:00+08:00"
            verified_at = "2026-12-04T06:00:21+08:00"
            receipt = {
                "url": SEC_URL,
                "received_at": received_at,
                "byte_length": len(raw_html),
                "source_sha256": raw_sha,
            }
            pkt_rel_path, pkt_bytes = news_materials.encode_material(raw_html, receipt, media="html")
            packet_input = {
                "body_b64": b64encode(raw_html).decode("ascii"),
                "receipt": receipt,
                "media": "html",
            }
            event_record = {
                "event_id": "sec-fcx-guidance-dup",
                "revision": 1,
                "headline": title,
                "summary": quote,
                "date_cst": as_of_date,
                "status": "effective",
                "source_kind": "authority",
                "source_url": SEC_URL,
                "published_at": published_at,
                "received_at": received_at,
                "affected_markets": ["us_stock"],
                "effect": {
                    "kind": "shock",
                    "effective_at": published_at,
                    "expires_at": "2026-12-05T06:00:00+08:00",
                },
                "material": {
                    "schema_version": 1,
                    "verified_at": verified_at,
                    "documents": [
                        {
                            "role": "primary",
                            "receipt_sha256": pkt_rel_path.stem,
                            "quote": quote,
                        }
                    ],
                },
            }
            event_record["material"]["binding_sha256"] = news_materials.binding_sha256(
                event_record, event_record["material"]
            )

            cal_path = root / "equity/state/policy_calendar.json"
            cal_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "edition_id": edition_id,
                        "as_of_cst": "2026-12-04T07:55:00+08:00",
                        "horizon_days": 21,
                        "policy_briefs": [
                            {
                                "id": "brief-sec",
                                "date_cst": as_of_date,
                                "region": "US",
                                "category": "macro_data",
                                "impact_tier": "P1",
                                "authority": "美国证监会",
                                "headline": "美股矿业公司披露四季度经营现金流指引上调",
                                "summary": "上市公司通过 8-K 公告上调全年经营现金流指引 8%。",
                                "market_impact": "按公开价格观察",
                                "affected_markets": ["us_stock"],
                                "source_url": SEC_URL,
                            }
                        ],
                        "events": [
                            {
                                "event_id": "future-schedule",
                                "title": "未来公开披露日程",
                                "date_cst": "2026-12-18",
                                "end_date_cst": "2026-12-18",
                                "date_precision": "exact",
                                "time_cst": "19:30",
                                "region": "US",
                                "category": "macro_data",
                                "impact_tier": "P1",
                                "affected_markets": ["us_stock"],
                                "expected_consensus": "等待数据公布",
                                "market_transmission": "先核对应市场变化",
                                "pre_event_stance": "先核公开结果",
                                "watch_triggers": {
                                    "upside_bull": "观察估值变化",
                                    "downside_bear": "观察长端利率",
                                },
                                "monitor_window_min": 60,
                                "source_url": SEC_URL,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # Stage the EXACT SAME packet in BOTH policy_calendar.event_materials AND event_claims.source_materials!
            patch_path = root / "equity/state/_edition_patch.json"
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": edition_id,
                        "as_of_date": as_of_date,
                        "policy_calendar": {
                            "event_materials": [packet_input],
                            "event_records_append": [event_record],
                        },
                        "event_claims": {
                            "source_materials": [packet_input],
                            "claims": [
                                _make_claim(
                                    claim_id="dup-packet-claim-by-raw-sha",
                                    source_url=SEC_URL,
                                    source_accession_sha256=raw_sha,
                                    verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
                                    summary_zh="公司上调全年经营现金流指引 8%。",
                                    affected_assets=["us_stock"],
                                    mechanism_tag="earnings_guidance",
                                    direction="bullish",
                                ),
                                _make_claim(
                                    claim_id="dup-packet-claim-by-packet-sha",
                                    source_url=SEC_URL,
                                    source_accession_sha256=pkt_rel_path.stem,
                                    verbatim_excerpt="reported higher fourth-quarter copper and gold sales volumes",
                                    summary_zh="公司四季度铜金销量环比走高。",
                                    affected_assets=["us_stock"],
                                    mechanism_tag="earnings_guidance",
                                    direction="bullish",
                                ),
                            ],
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_buf, err_buf = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = psd.main(["--apply"])
            self.assertEqual(rc, 0, err_buf.getvalue())
            self.assertEqual((root / pkt_rel_path).read_bytes(), pkt_bytes)
            saved_claims = json.loads((root / "equity/state/verified_event_claims.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_claims["total_claims"], 2)

            # Conflicting bytes for the same staged relative path MUST raise ValueError!
            with self.assertRaisesRegex(ValueError, "Conflicting bytes"):
                psd._dedupe_staged_writes(
                    root,
                    ("policy_calendar.event_materials", {Path("equity/state/event_materials/same.json"): b"aaa"}),
                    ("event_claims.source_materials", {Path("equity/state/event_materials/same.json"): b"bbb"}),
                )

    def test_apply_with_event_claims_persists_verified_claims_clamps_gold_and_l2_and_fails_loudly_on_violations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_clean_fixture(root, edition_id="2026-12-04_0730", as_of_date="2026-12-04")
            # Seed archived FED_HTML on disk in equity/state/event_sources/<sha>.html
            ev_src_dir = root / "equity/state/event_sources"
            ev_src_dir.mkdir(parents=True, exist_ok=True)
            (ev_src_dir / f"{FED_SHA}.html").write_bytes(FED_HTML)

            patch_path = root / "equity/state/_edition_patch.json"
            verified_path = root / "equity/state/verified_event_claims.json"
            ma_before = (root / "equity/state/multi_asset_channels.json").read_bytes()

            # 1. Lookahead violation (+1s past 07:55:00+08:00) -> MUST fail loudly & write ZERO files!
            lookahead_patch = {
                "edition_id": "2026-12-04_0730",
                "as_of_date": "2026-12-04",
                "event_claims": [
                    _make_claim(
                        claim_id="future-fed",
                        published_at_cst="2026-12-04T07:55:01+08:00",
                    )
                ],
            }
            patch_path.write_text(json.dumps(lookahead_patch, ensure_ascii=False), encoding="utf-8")
            out_la, err_la = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_la), redirect_stderr(err_la):
                rc_la = psd.main(["--apply"])
            self.assertEqual(rc_la, 1)
            self.assertIn("lookahead_violation", err_la.getvalue())
            self.assertFalse(verified_path.exists())
            self.assertEqual((root / "equity/state/multi_asset_channels.json").read_bytes(), ma_before)

            # 2. SHA-256 tamper -> MUST fail loudly & write ZERO files!
            tamper_patch = {
                "edition_id": "2026-12-04_0730",
                "as_of_date": "2026-12-04",
                "event_claims": [
                    _make_claim(
                        claim_id="tampered-sha",
                        source_accession_sha256="b" * 64,
                    )
                ],
            }
            patch_path.write_text(json.dumps(tamper_patch, ensure_ascii=False), encoding="utf-8")
            out_tp, err_tp = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_tp), redirect_stderr(err_tp):
                rc_tp = psd.main(["--apply"])
            self.assertEqual(rc_tp, 1)
            self.assertIn("sha256_mismatch", err_tp.getvalue())
            self.assertFalse(verified_path.exists())
            self.assertEqual((root / "equity/state/multi_asset_channels.json").read_bytes(), ma_before)

            # 3. Valid patch combining on-disk CAS (FED_HTML), inline source_materials (SEC_HTML),
            #    L2_hint (auto-clamped to vol_only), and Gold bullish claim on FCX/518880/601899 (clamped by Gold Tier-0!)
            good_patch = {
                "edition_id": "2026-12-04_0730",
                "as_of_date": "2026-12-04",
                "event_claims": {
                    "source_materials": [
                        {
                            "body_b64": b64encode(SEC_HTML).decode("ascii"),
                            "source_sha256": SEC_SHA,
                            "media": "html",
                            "url": SEC_URL,
                        }
                    ],
                    "claims": [
                        _make_claim(claim_id="fed-ok-1"),
                        _make_claim(
                            claim_id="sec-fcx-gold-clamped",
                            source_url=SEC_URL,
                            source_accession_sha256=SEC_SHA,
                            verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
                            summary_zh="自由港迈克墨伦上调全年经营现金流指引 8%，但红灯停期仅作事实记录。",
                            affected_assets=["FCX", "518880", "601899"],
                            mechanism_tag="earnings_guidance",
                            direction="bullish",
                            falsification_rule="若公司后续 8-K 更正指引或实际现金流低于下限则失效。",
                        ),
                        _make_claim(
                            claim_id="l2-reuters-vol-only",
                            source_tier="L2_hint",
                            source_url=REUTERS_URL,
                            source_accession_sha256="",
                            verbatim_excerpt="Market participants expect steady rates.",
                            summary_zh="媒体报道市场预期利率维稳，仅作波动观察。",
                            affected_assets=["us_stock"],
                            mechanism_tag="monetary_policy",
                            direction="bullish",
                            falsification_rule="若官方会议声明释放相反信号则失效。",
                        ),
                    ],
                },
            }
            patch_path.write_text(json.dumps(good_patch, ensure_ascii=False), encoding="utf-8")
            out_ok, err_ok = StringIO(), StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(out_ok), redirect_stderr(err_ok):
                rc_ok = psd.main(["--apply"])
            self.assertEqual(rc_ok, 0, err_ok.getvalue())
            self.assertFalse(patch_path.exists())
            self.assertTrue(verified_path.is_file())
            self.assertTrue((ev_src_dir / f"{SEC_SHA}.json").is_file())

            saved = json.loads(verified_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["edition_id"], "2026-12-04_0730")
            self.assertTrue(saved["gold_new_buy_blocked"])
            self.assertEqual(saved["total_claims"], 3)
            by_id = {c["claim_id"]: c for c in saved["claims"]}
            self.assertTrue(by_id["fed-ok-1"]["source_bytes_verified"])
            self.assertTrue(by_id["fed-ok-1"]["excerpt_verified"])
            self.assertTrue(by_id["sec-fcx-gold-clamped"]["gold_mutex_clamped"])
            self.assertFalse(by_id["sec-fcx-gold-clamped"]["action_allowed"])
            self.assertEqual(by_id["l2-reuters-vol-only"]["direction"], "vol_only")
            self.assertTrue(by_id["l2-reuters-vol-only"]["direction_clamped"])

            # 4. --inspect event-claims reports persisted verified claims cleanly
            insp_buf = StringIO()
            with patch.object(psd, "REPO_ROOT", root), redirect_stdout(insp_buf):
                rc_insp = psd.main(["--inspect", "event-claims"])
            self.assertEqual(rc_insp, 0)
            insp = json.loads(insp_buf.getvalue())
            self.assertTrue(insp["exists"])
            self.assertEqual(insp["edition_id"], "2026-12-04_0730")
            self.assertEqual(insp["total_claims"], 3)
            self.assertEqual(insp["counts_by_tier"], {"L1": 2, "L2_hint": 1})
            self.assertEqual(insp["gold_mutex_clamped_count"], 1)

    def test_permissions_json_strictly_matches_permission_grant_count(self):
        repo = Path(__file__).resolve().parent.parent
        perms = json.loads((repo / "automations" / "permissions.json").read_text(encoding="utf-8"))
        self.assertEqual(len(perms), install_sidecars.PERMISSION_GRANT_COUNT)
        self.assertIn("command(python3 __REPO_ROOT__/scripts/patch_state_dbs.py --apply)", perms)
        self.assertIn("command(python3 __REPO_ROOT__/scripts/patch_state_dbs.py --inspect)", perms)

    def test_new_primary_domains_fetch_event_source_and_auto_bridge(self):
        from datetime import datetime
        from scripts.events import fetch_event_source as fes
        from scripts.gir_core.time_cst import CST

        for domain_url in (
            "https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=12345",
            "https://www.ndrc.gov.cn/xwdt/xwfb/202612/t20261204_12345.html",
            "https://www.miit.gov.cn/xwfb/gxdt/sjdt/art/2026/art_abcdef1234.html",
            "https://www.customs.gov.cn/customs/302249/zfxxgk/2799825/302274/612345/index.html",
            "https://www.asml.com/en/news/press-releases/2026/q4-results",
            "https://investor.asml.com/news-releases/news-release-details/asml-2026",
        ):
            with self.subTest(url=domain_url):
                self.assertTrue(is_trusted_primary_domain(domain_url))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_clean_fixture(root, edition_id="2026-12-04_0730", as_of_date="2026-12-04")
            cal_path = root / "equity" / "state" / "policy_calendar.json"
            cal_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "edition_id": "2026-12-04_0730",
                        "as_of_cst": CUTOFF_CST,
                        "horizon_days": 21,
                        "policy_briefs": [
                            {
                                "id": "fed-hold-brief",
                                "date_cst": "2026-12-04",
                                "region": "US",
                                "category": "central_bank",
                                "impact_tier": "P1",
                                "authority": "美联储",
                                "headline": "美联储维持利率目标区间不变",
                                "summary": "议息会议维持联邦基金利率目标区间不变。",
                                "market_impact": "按公开利率曲线观察长端变化",
                                "affected_markets": ["us_stock"],
                                "source_url": FED_URL,
                            }
                        ],
                        "events": [
                            {
                                "event_id": "future-fomc-schedule",
                                "title": "下次议息会议日程",
                                "date_cst": "2026-12-18",
                                "end_date_cst": "2026-12-18",
                                "date_precision": "exact",
                                "time_cst": "03:00",
                                "region": "US",
                                "category": "central_bank",
                                "impact_tier": "P1",
                                "affected_markets": ["us_stock"],
                                "expected_consensus": "等待官方决议",
                                "market_transmission": "先核长端美债收益率",
                                "pre_event_stance": "先核公开结果",
                                "watch_triggers": {
                                    "upside_bull": "观察长端回落",
                                    "downside_bear": "观察长端上行",
                                },
                                "monitor_window_min": 60,
                                "source_url": FED_URL,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            fixed_now = datetime.fromisoformat("2026-12-04T06:30:00+08:00")
            # stage_only=True does not write to disk
            staged = fes.fetch_event_source(
                FED_URL,
                repo_root=root,
                stage_only=True,
                reader=lambda req, timeout=15, **kw: FED_HTML,
                now_fn=lambda: fixed_now,
            )
            self.assertFalse(staged["written"])
            self.assertFalse((root / staged["rel_path"]).exists())

            # Full fetch writes deterministic .json.gz into equity/state/event_sources/<sha[:2]>/<sha>.json.gz
            fetched = fes.fetch_event_source(
                FED_URL,
                repo_root=root,
                reader=lambda req, timeout=15, **kw: FED_HTML,
                now_fn=lambda: fixed_now,
            )
            self.assertTrue(fetched["written"])
            cas_path = root / fetched["rel_path"]
            self.assertTrue(cas_path.is_file())
            self.assertTrue(cas_path.name.endswith(".json.gz"))
            self.assertEqual(fetched["source_sha256"], FED_SHA)
            self.assertEqual(fetched["scaffold"]["source_accession_sha256"], FED_SHA)
            self.assertIn("Federal Reserve issues FOMC statement", fetched["text_preview"])

            # Reject non-HTTPS and >4MB payloads
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                fes.fetch_event_source("http://www.federalreserve.gov/a.htm", repo_root=root)
            with self.assertRaises(ValueError):
                fes.fetch_event_source(
                    FED_URL,
                    repo_root=root,
                    reader=lambda req, timeout=15, **kw: b"x" * (vec.MAX_SOURCE_BYTES + 1),
                    now_fn=lambda: fixed_now,
                )

            # Verify via CasSourceStore + claim_to_event_record + patch_state_dbs auto-bridge!
            claim = _make_claim(
                claim_id="fed-20261204-bridge",
                exposures=[
                    {
                        "instrument_id": "us-stock:NVDA",
                        "direction": "up",
                        "mechanism": "美联储按兵不动缓解长端估值贴现压力。",
                        "horizon_sessions": 3,
                        "invalidation": "若 10 年美债收益率上破 5.0% 则失效。",
                    }
                ],
                effect={
                    "kind": "macro_surprise",
                    "effective_at": "2026-12-04T03:00:00+08:00",
                    "expires_at": "2026-12-09T03:00:00+08:00",
                },
            )
            store = CasSourceStore(repo_root=root)
            verified, rejected, _ = verify_event_claims([claim], cutoff_cst=CUTOFF_CST, source_store=store)
            self.assertEqual(rejected, [])
            projected = vec.claim_to_event_record(verified[0], cutoff_cst=CUTOFF_CST)
            self.assertIsNotNone(projected)
            self.assertEqual(projected["verification_mode"], "cross_lingual_v2")
            self.assertEqual(projected["material"]["schema_version"], 2)

            patch_path = root / "equity" / "state" / "_edition_patch.json"
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": "2026-12-04_0730",
                        "as_of_date": "2026-12-04",
                        "event_claims": {
                            "claims": [claim],
                            "auto_bridge_event_records": True,
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            summary = psd.apply_equity_patch(root)
            self.assertEqual(summary["event_claims"]["bridged_event_records"], 1)
            updated_cal = json.loads(cal_path.read_text(encoding="utf-8"))
            self.assertEqual(len(updated_cal["event_records"]), 1)
            self.assertEqual(updated_cal["event_records"][0]["event_id"], "fed-20261204-bridge")
            self.assertEqual(updated_cal["event_records"][0]["verification_mode"], "cross_lingual_v2")
            self.assertEqual(updated_cal["event_records"][0]["material"]["schema_version"], 2)
            # event_material_paths resolves to actual existing v2 CAS file on disk
            v2_paths = news_materials.event_material_paths(updated_cal)
            self.assertEqual(len(v2_paths), 1)
            self.assertTrue((root / v2_paths[0]).is_file())

    def test_fetch_event_source_pins_public_ip_and_blocks_redirects(self):
        from datetime import datetime
        from scripts.events import fetch_event_source as fes
        from scripts.gir_core.http_transport import FetchReceipt

        captured_kwargs: dict = {}

        def fake_fetch(url, **kwargs):
            captured_kwargs.update(kwargs)
            return (
                FED_HTML,
                FetchReceipt(
                    url=url,
                    received_at="2026-12-04T06:30:00+08:00",
                    source_sha256=FED_SHA,
                    byte_length=len(FED_HTML),
                ),
            )

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(fes, "fetch_with_receipt", side_effect=fake_fetch):
                fes.fetch_event_source(
                    FED_URL,
                    repo_root=Path(tmp),
                    stage_only=True,
                    now_fn=lambda: datetime.fromisoformat("2026-12-04T06:30:00+08:00"),
                )
        self.assertIs(captured_kwargs.get("pin_public_ip"), True)
        self.assertIs(captured_kwargs.get("follow_redirects"), False)

    def test_bridged_v1_and_v2_event_records_validate_and_resolve_real_files(self):
        from datetime import datetime
        from scripts.events import fetch_event_source as fes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            edition_id = "2026-12-04_0730"
            as_of_date = "2026-12-04"
            _build_clean_fixture(root, edition_id=edition_id, as_of_date=as_of_date)
            cal_path = root / "equity" / "state" / "policy_calendar.json"
            cal_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "edition_id": edition_id,
                        "as_of_cst": CUTOFF_CST,
                        "horizon_days": 21,
                        "policy_briefs": [
                            {
                                "id": "brief-bridge",
                                "date_cst": as_of_date,
                                "region": "US",
                                "category": "central_bank",
                                "impact_tier": "P1",
                                "authority": "美联储",
                                "headline": "美联储公布议息决议与声明",
                                "summary": "议息会议维持联邦基金利率目标区间不变。",
                                "market_impact": "按公开长端收益率曲线观察",
                                "affected_markets": ["us_stock"],
                                "source_url": FED_URL,
                            }
                        ],
                        "events": [
                            {
                                "event_id": "future-schedule",
                                "title": "下次议息会议日程",
                                "date_cst": "2026-12-18",
                                "end_date_cst": "2026-12-18",
                                "date_precision": "exact",
                                "time_cst": "03:00",
                                "region": "US",
                                "category": "central_bank",
                                "impact_tier": "P1",
                                "affected_markets": ["us_stock"],
                                "expected_consensus": "等待官方决议",
                                "market_transmission": "观察长端收益率变化",
                                "pre_event_stance": "先核公开原文",
                                "watch_triggers": {"upside_bull": "观察回落", "downside_bear": "观察上行"},
                                "monitor_window_min": 60,
                                "source_url": FED_URL,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # 1. Seed v2 CAS packet for FED_HTML via fetch_event_source
            fixed_now = datetime.fromisoformat("2026-12-04T06:30:00+08:00")
            fes.fetch_event_source(
                FED_URL,
                repo_root=root,
                reader=lambda req, timeout=15, **kw: FED_HTML,
                now_fn=lambda: fixed_now,
            )

            # 2. Seed v1 packet for SEC_HTML into equity/state/event_materials/<sha>.json
            sec_receipt = {
                "url": SEC_URL,
                "received_at": "2026-12-04T06:10:00+08:00",
                "byte_length": len(SEC_HTML),
                "source_sha256": SEC_SHA,
            }
            v1_rel, v1_bytes = news_materials.encode_material(SEC_HTML, sec_receipt, media="html", schema_version=1)
            (root / v1_rel).parent.mkdir(parents=True, exist_ok=True)
            (root / v1_rel).write_bytes(v1_bytes)

            v2_claim = _make_claim(
                claim_id="bridge-v2-fed",
                exposures=[{
                    "instrument_id": "us-stock:NVDA",
                    "direction": "up",
                    "mechanism": "维持利率不变缓和折现压力。",
                    "horizon_sessions": 3,
                    "invalidation": "若 10 年美债上破 5.0% 则失效。",
                }],
            )
            v1_claim = _make_claim(
                claim_id="bridge-v1-sec",
                source_url=SEC_URL,
                source_accession_sha256=SEC_SHA,
                verbatim_excerpt="raised full-year operating cash flow guidance by 8 percent.",
                summary_zh="公司披露全年经营现金流指引上调 8%，仅作客观事实记录。",
                affected_assets=["us_stock"],
                mechanism_tag="earnings_guidance",
                direction="bullish",
                exposures=[{
                    "instrument_id": "us-stock:AAPL",
                    "direction": "up",
                    "mechanism": "现金流指引上调改善估值支撑。",
                    "horizon_sessions": 3,
                    "invalidation": "若公司随后下修现金流指引则失效。",
                }],
            )

            patch_path = root / "equity" / "state" / "_edition_patch.json"
            patch_path.write_text(
                json.dumps(
                    {
                        "edition_id": edition_id,
                        "as_of_date": as_of_date,
                        "event_claims": {
                            "claims": [v2_claim, v1_claim],
                            "auto_bridge_event_records": True,
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            summary = psd.apply_equity_patch(root)
            self.assertEqual(summary["event_claims"]["bridged_event_records"], 2)

            updated_cal = json.loads(cal_path.read_text(encoding="utf-8"))
            by_eid = {r["event_id"]: r for r in updated_cal["event_records"]}
            self.assertEqual(by_eid["bridge-v2-fed"]["material"]["schema_version"], 2)
            self.assertEqual(by_eid["bridge-v1-sec"]["material"]["schema_version"], 1)

            # Both pass _validate_policy_calendar() AND resolve to actual existing files on disk!
            pc_errs = psd._validate_policy_calendar(
                updated_cal,
                edition_id=edition_id,
                as_of_date=as_of_date,
                gold_tier0_active=True,
                market_as_of_cst=CUTOFF_CST,
                enforce_live_contract=False,
            )
            self.assertEqual(pc_errs, [])

            resolved_paths = news_materials.event_material_paths(updated_cal)
            self.assertEqual(len(resolved_paths), 2)
            for rel_p in resolved_paths:
                self.assertTrue((root / rel_p).is_file(), f"missing materialized path {rel_p}")
            self.assertTrue(any(p.as_posix().startswith("equity/state/event_sources/") for p in resolved_paths))
            self.assertTrue(any(p.as_posix().startswith("equity/state/event_materials/") for p in resolved_paths))

    def test_infer_affected_markets_maps_concrete_asset_codes(self):
        cases = (
            (["600519"], ["a_share"]),
            (["000333", "300750", "688981"], ["a_share"]),
            (["510300", "159915", "000300"], ["a_share"]),
            (["00700.HK", "HSI", "HSTECH"], ["hk_stock"]),
            (["NVDA", "AAPL", "MSFT"], ["us_stock"]),
            (["SPX", "NDX", "idx_SPX"], ["us_stock"]),
            (["XAU", "AU0", "518660", "518850", "GC"], ["gold"]),
            (["600519", "00700.HK", "NVDA", "XAU"], ["a_share", "hk_stock", "us_stock", "gold"]),
        )
        for assets, expected in cases:
            with self.subTest(assets=assets):
                self.assertEqual(vec._infer_affected_markets({"affected_assets": assets}), expected)


if __name__ == "__main__":
    unittest.main()

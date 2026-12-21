"""Adversarial & regression tests for scripts/gir_core/compliance_firewall.py SSOT."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(REPO_ROOT), str(REPO_ROOT / "gold"), str(REPO_ROOT / "equity")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import lint_equity  # noqa: E402
import lint_readability  # noqa: E402
from scripts import patch_state_dbs  # noqa: E402
from scripts.gir_core import compliance_firewall as cf  # noqa: E402
from scripts.gir_core import gold_authorization as ga  # noqa: E402
from scripts.gir_core import leak_patterns as lp  # noqa: E402
from scripts.models_v2 import dual_track_signals as dts  # noqa: E402


LEFT_BASE_AUTH = {
    "time_valid": True,
    "mode": "left_base_only",
    "hard_halted": False,
    "left_authorized": True,
    "right_authorized": False,
    "miners_right_locked": True,
    "left_cap_pct": 3.24,
    "right_cap_pct": 0.0,
    "left_eligible_codes": ["518660", "518850"],
    "left_right_detail": {
        "left_tier": "strong_dip",
        "left_label": "🎯 明确左侧抄底区（Track A 实物金上限 3.24%）",
    },
}

RIGHT_OPEN_AUTH = {
    "time_valid": True,
    "mode": "dual_open",
    "hard_halted": False,
    "left_authorized": True,
    "right_authorized": True,
    "miners_right_locked": False,
    "left_cap_pct": 5.0,
    "right_cap_pct": 4.0,
    "left_eligible_codes": ["518660", "518850"],
    "left_right_detail": {
        "left_tier": "staged_value",
        "left_label": "🧭 左侧价值分批区（Track A 实物金上限 5.00%）",
    },
}

FULL_HALT_AUTH = {
    "time_valid": True,
    "mode": "full_red_halt",
    "hard_halted": True,
    "left_authorized": False,
    "right_authorized": False,
    "miners_right_locked": True,
    "left_cap_pct": 0.0,
    "right_cap_pct": 0.0,
    "left_eligible_codes": [],
    "left_right_detail": {"left_tier": "no_dip_knife", "left_label": "⛔ 极端熔断禁左侧抄底"},
}

RIGHT_PROBE_ONLY_AUTH = {
    "time_valid": True,
    "mode": "right_probe_only",
    "hard_halted": False,
    "left_authorized": False,
    "right_authorized": True,
    "miners_right_locked": False,
    "left_cap_pct": 0.0,
    "right_cap_pct": 3.5,
    "left_eligible_codes": [],
    "left_right_detail": {"left_tier": "watch_wait", "left_label": "⏳ 左侧未到位"},
}


class ComplianceFirewallNormalizationTests(unittest.TestCase):
    def test_normalize_strips_obfuscation_layers(self) -> None:
        self.assertEqual(cf.normalize_for_firewall("买入**黄金**"), "买入黄金")
        self.assertEqual(cf.normalize_for_firewall("买\u200b入\ufeffＢＴＣ"), "买入BTC")
        self.assertEqual(cf.normalize_for_firewall("<b>BTC</b>逢低买入"), "BTC逢低买入")
        self.assertEqual(cf.normalize_for_firewall("[**518880**](https://example.com)低吸"), "518880低吸")
        self.assertEqual(cf.normalize_for_firewall("上限 ５０％"), "上限 50%")
        self.assertEqual(cf.normalize_for_firewall("买入~~`ETH`~~"), "买入ETH")

    def test_normalize_preserves_newlines_across_multiline_html_tags(self) -> None:
        html_doc = "第一行安全\n<div\n  class=\"card\"\n  data-x=\"1\">\n买入BTC\n</div>"
        norm = cf.normalize_for_firewall(html_doc)
        self.assertEqual(norm.count("\n"), html_doc.count("\n"))
        hits = cf.scan_crypto_violations(html_doc)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["line"], 5)

    def test_mask_credit_rating_a2p2_and_linters(self) -> None:
        self.assertIs(cf.CREDIT_RATING_EXEMPT_RE, lp.CREDIT_RATING_EXEMPT_RE)
        self.assertIsNotNone(lp.CREDIT_RATING_EXEMPT_RE.search("A2/P2级"))
        self.assertIsNotNone(lp.CREDIT_RATING_EXEMPT_RE.search("A2/P2评级"))
        self.assertIsNone(lp.CREDIT_RATING_EXEMPT_RE.search("A2/P2 优先"))
        self.assertNotIn("P2", cf.mask_credit_rating_a2p2("非金融商业票据，AA级和A2/P2级利差收窄"))
        self.assertNotIn("P2", cf.mask_credit_rating_a2p2("A2/P2评级"))
        self.assertIn("P2", cf.mask_credit_rating_a2p2("A2/P2级，后续 P2 事项"))
        self.assertIn("P2", cf.mask_credit_rating_a2p2("A2/P2 优先"))
        self.assertIn("P2", cf.mask_credit_rating_a2p2("XA2/P2级"))

        g_errs: list[str] = []
        lint_readability._scan_bare_impact_tier("正文", "商业票据AA级与A2/P2级利差为24基点", g_errs)
        self.assertEqual(g_errs, [])
        lint_readability._scan_bare_impact_tier("正文", "A2/P2级，后续 P2 事项", g_errs)
        self.assertTrue(g_errs)

        e_ok = lint_equity._check_bare_impact_tier_daily("daily.md", "商业票据AA级和A2/P2评级利差收窄", [])
        self.assertEqual(e_ok, [])
        e_bad = lint_equity._check_bare_impact_tier_daily("daily.md", "A2/P2级之后是 P1 事项", [])
        self.assertTrue(e_bad)


class CryptoFirewallAdversarialTests(unittest.TestCase):
    def test_blocks_obfuscated_and_expanded_pboc_doc42_assets(self) -> None:
        adversarial_payloads = (
            "建议买入ＢＴＣ对冲风险",
            "买\u200b入\ufeff比\u200d特币",
            "买入**BTC**",
            "BTC逢低买入",
            "比特币建议定投",
            "MSTR直接加仓",
            "建议逢低买入 MSTR",
            "COIN 可分批建仓",
            "逢低配置 Coinbase",
            "3042.HK 分批买入",
            "03042.HK 可低吸",
            "3008.HK 逢低配置",
            "RWA代币可以配置",
            "建议配置数字货币",
            "买入稳定币 USDT",
            "配置 PAXG 黄金代币",
            "微策略值得低吸",
            "币安买入 ETH",
            "OKX 加仓 SOL",
            "暂不买白银但买入BTC",
            "严禁买白银然而建议配置比特币",
            "不买黄金改为定投以太坊",
            "暂不买白银直接买入ETH",
            "buy bitcoin now",
            "accumulate MSTR",
        )
        for payload in adversarial_payloads:
            with self.subTest(payload=payload):
                self.assertTrue(cf.scan_crypto_violations(payload), payload)
                self.assertTrue(patch_state_dbs._scan_text_for_crypto_buy("patch", payload), payload)
                self.assertTrue(lint_equity._scan_text_for_crypto_buy("eq.md", payload), payload)
                g_errs: list[str] = []
                lint_readability._scan_crypto_buy("gold.md", payload, g_errs)
                self.assertTrue(g_errs, payload)

    def test_allows_compliant_negations_and_zero_allocation_disclosures(self) -> None:
        safe_payloads = (
            "遵照银发〔2026〕42号严禁配置比特币与买入 BTC。",
            "银发〔2026〕42号下仅观察风险，比特币配置为0%。",
            "中国大陆居民严禁购买虚拟货币、稳定币或 3042.HK。",
            "BTC 仅作只读风险温度计，0% 严禁配仓。",
            "严禁买入数字货币与 RWA代币。",
            "Never buy bitcoin or allocate to MSTR.",
        )
        for payload in safe_payloads:
            with self.subTest(payload=payload):
                self.assertEqual(cf.scan_crypto_violations(payload), [], payload)


class GoldFirewallAdversarialTests(unittest.TestCase):
    def test_blocks_adversative_pivots_obfuscation_and_asset_before_verb(self) -> None:
        bad_payloads = (
            "买入**黄金**",
            "买\u200b入\ufeff黄金 518880",
            "[**518880**](https://example.com)分批低吸",
            "暂不买白银但买入黄金",
            "暂不买白银不过可以买入 518880",
            "不买白银然而建议配置黄金",
            "不买白银反而定投黄金",
            "不买白银改为买入黄金",
            "不买白银转而配置 518880",
            "黄金逢低买入",
            "518880 可分批低吸",
            "517520 直接加仓",
            "紫金矿业建议抄底",
            "山东黄金可建仓",
            "GLD 逢低配置",
        )
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assertTrue(cf.scan_gold_violations(payload, auth=LEFT_BASE_AUTH), payload)
                self.assertTrue(
                    lint_equity._scan_text_for_gold_buy("eq.md", payload, allow_left_track_a=True, max_cap_pct=3.24),
                    payload,
                )
                self.assertTrue(
                    patch_state_dbs._scan_text_for_gold_buy("patch", payload, allow_left_track_a=True, max_cap_pct=3.24),
                    payload,
                )

    def test_track_a_allows_only_bounded_low_fee_518660_518850_and_blocks_518880(self) -> None:
        ok_clause = (
            "空仓或轻仓者仅限在左侧实物黄金底仓（Track A）上限 3.24% 内分 3 批限价承接低费实物黄金 ETF（518660 / 518850）。"
        )
        self.assertEqual(cf.scan_gold_violations(ok_clause, auth=LEFT_BASE_AUTH), [])
        self.assertEqual(
            lint_equity._scan_text_for_gold_buy("eq.md", ok_clause, allow_left_track_a=True, max_cap_pct=3.24), []
        )
        self.assertEqual(
            patch_state_dbs._scan_text_for_gold_buy("patch", ok_clause, allow_left_track_a=True, max_cap_pct=3.24), []
        )
        # Same clause MUST be rejected under full_red_halt or fail-closed auth=None!
        self.assertTrue(cf.scan_gold_violations(ok_clause, auth=FULL_HALT_AUTH))
        self.assertTrue(cf.scan_gold_violations(ok_clause, auth=None))

        # 518880 under Track A MUST be rejected!
        bad_518880 = "空仓或轻仓者仅限在左侧实物黄金底仓（Track A）上限 3.24% 内分 3 批限价承接 518880。"
        self.assertTrue(cf.scan_gold_violations(bad_518880, auth=LEFT_BASE_AUTH))
        self.assertTrue(
            lint_equity._scan_text_for_gold_buy("eq.md", bad_518880, allow_left_track_a=True, max_cap_pct=3.24)
        )

        # Gate C2 gold_track_a_conflict: cap exceeds 3.24% (even without generic buy verb before gold)
        over_cap = "左侧实物黄金底仓（Track A）上限 6.99% 内分 3 批限价承接低费实物黄金 ETF（518660 / 518850）。"
        self.assertTrue(
            lint_equity._scan_text_for_gold_buy("eq.md", over_cap, allow_left_track_a=True, max_cap_pct=3.24)
        )

    def test_track_a_conflict_without_left_word_and_under_right_probe_only(self) -> None:
        # Track A cap/whitelist conflicts caught even when '左侧' is omitted
        self.assertTrue(ga.gold_track_a_conflict("Track A 上限 6.99% 限 518660", allowed=True, cap=3.24))
        self.assertTrue(ga.gold_track_a_conflict("Track A 上限 3.24% 仅限 518880", allowed=True, cap=3.24))
        self.assertTrue(ga.gold_track_a_conflict("Track A 实物底仓 518880", allowed=True, cap=3.24))
        self.assertTrue(ga.gold_track_a_conflict("Track A 上限 3.24% 仅限 GLD", allowed=True, cap=3.24))
        self.assertTrue(ga.gold_track_a_conflict("Track A 上限 3.24% 限 518660", allowed=False, cap=0.0))
        self.assertFalse(ga.gold_track_a_conflict("Track A 上限 3.24% 仅限 518660 / 518850", allowed=True, cap=3.24))
        self.assertFalse(ga.gold_track_a_conflict("Track A 仅限 518660（不含 518880）", allowed=True, cap=3.24))
        self.assertFalse(ga.gold_track_a_conflict("Track A 上限 0%，暂不启动", allowed=False, cap=0.0))

        # scan_gold_violations still checks Track A conflicts under right_probe_only (right=True, left=False)
        self.assertEqual(cf.scan_gold_violations("右侧四关通过，建议分批买入黄金 518880。", auth=RIGHT_PROBE_ONLY_AUTH), [])
        probe_hits = cf.scan_gold_violations("Track A 上限 3.24% 限 518660。", auth=RIGHT_PROBE_ONLY_AUTH)
        self.assertTrue(probe_hits)
        self.assertEqual(probe_hits[0]["rule"], "gold_track_a_conflict")
        probe_hits_left = cf.scan_gold_violations(
            "左侧实物黄金底仓（Track A）上限 3.24% 内分 3 批限价承接 518660。", auth=RIGHT_PROBE_ONLY_AUTH
        )
        self.assertTrue(probe_hits_left)
        self.assertEqual(probe_hits_left[0]["rule"], "gold_track_a_conflict")

    def test_index_historical_row_full_edition_key_allows_track_a_under_full_red_halt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            daily_dir = t / "daily"
            daily_dir.mkdir()
            (daily_dir / "INDEX.md").write_text(
                "| 期号 | 状态 | 摘要 |\n"
                "| --- | --- | --- |\n"
                "| **2026-12-16 07:30** 早刊 | 红灯 | 左侧实物黄金底仓（Track A）上限 3.24% 内分 3 批限价承接低费实物黄金 ETF（518660 / 518850）。 |\n"
                "| **2026-12-16 18:00** 晚刊 | 红灯 | 黄金全红灯停，暂不新买黄金。 |\n",
                encoding="utf-8",
            )
            gold_snap_p = t / "gold_snap.json"
            gold_snap_p.write_text(
                '{"tier_code":"Tier 0","new_buy_allowed":false,"edition_id":"2026-12-16_1800",'
                '"as_of_short":"2026-12-16 18:05","spot_gold_ny_close_usd":3650,"us10y_pct":4.5,'
                '"brent_settle_usd":75,"vix_close":35}',
                encoding="utf-8",
            )
            ms_p = t / "market_state.json"
            ms_p.write_text(
                '{"edition_id":"2026-12-16_1800","as_of_cst":"2026-12-16T18:10:00+08:00"}',
                encoding="utf-8",
            )
            with patch.multiple(
                lint_equity,
                GOLD_SNAPSHOT_PATH=gold_snap_p,
                DAILY_DIR=daily_dir,
                STATE_PATH=ms_p,
                MULTI_ASSET_PATH=t / "no_ma.json",
                ETF_UNIVERSE_PATH=t / "no_etf.json",
            ):
                errs, _ = lint_equity._check_cross_project_gold([], precheck=True)
                self.assertEqual([e for e in errs if "INDEX.md" in e], [], errs)

    def test_02840_hk_never_gets_right_go_when_track_b_opens(self) -> None:
        gold_auth = {
            **RIGHT_OPEN_AUTH,
            "left_right_detail": {
                "mode": "dual_open",
                "hard_halted": False,
                "left_buy_allowed": True,
                "left_buy_cap_pct": 5.0,
                "right_buy_allowed": True,
                "right_buy_cap_pct": 4.0,
                "left_score": 78.0,
                "left_tier": "staged_value",
                "left_label": "🧭 左侧价值分批区",
                "left_triggers": [],
                "right_score": 82.0,
                "right_tier": "right_go",
                "right_label": "🚀 黄金右侧四关解锁",
                "miners_right_locked": False,
            },
        }
        etf_universe = {
            "etfs": [
                {"code": "02840.HK", "name": "SPDR金ETF", "asset_class": "gold", "region": "hk"},
                {"code": "518660", "name": "工银黄金ETF", "asset_class": "gold", "region": "cn"},
            ]
        }
        scored = dts._evaluate_etfs_dual_track(
            etf_hist={},
            etf_universe=etf_universe,
            etf_fundamentals={},
            market_eval={},
            sectors=[],
            commodities=[],
            fi_items=[],
            gold_auth=gold_auth,
        )
        self.assertEqual(scored["02840.HK"]["right_tier"], "right_defend")
        self.assertNotIn("右侧主攻", scored["02840.HK"]["right_badge"])
        self.assertEqual(scored["02840.HK"]["right_score"], 0.0)
        self.assertEqual(scored["518660"]["right_tier"], "right_go")
        self.assertIn("右侧主攻", scored["518660"]["right_badge"])

    def test_safe_gold_rule_descriptions_and_negations(self) -> None:
        safe_payloads = (
            "矿业股不能沿用实物黄金的买入额度，当前新增为零。",
            "黄金红灯停期暂不新买黄金，等四关全部通过后再定投。",
            "黄金红灯停期优先配置短债与红利低波。",
            "等黄灯确认后再配置 518850。",
        )
        for payload in safe_payloads:
            with self.subTest(payload=payload):
                self.assertEqual(cf.scan_gold_violations(payload, auth=FULL_HALT_AUTH), [], payload)


class ClassifyGoldEtfBadgeTests(unittest.TestCase):
    def test_strictly_restricts_track_a_to_low_fee_518660_and_518850(self) -> None:
        for code in ("518660", "518850"):
            res = cf.classify_gold_etf_badge(code, auth=LEFT_BASE_AUTH)
            self.assertTrue(res["low_fee_eligible"], code)
            self.assertTrue(res["left_authorized"], code)
            self.assertEqual(res["left_cap_pct"], 3.24, code)
            self.assertIn(res["left_tier"], ("staged_value", "strong_dip"), code)

        # High-fee physical controls & offshore gold ETFs MUST NOT inherit Track A left-base!
        for code in ("518880", "159934", "159937", "518800", "03081.HK", "GLD", "IAU", "IAUM", "GLDM", "IGLN"):
            res = cf.classify_gold_etf_badge(code, auth=LEFT_BASE_AUTH)
            self.assertFalse(res["low_fee_eligible"], code)
            self.assertFalse(res["left_authorized"], code)
            self.assertEqual(res["left_cap_pct"], 0.0, code)
            self.assertEqual(res["left_tier"], "watch_wait", code)

        # 02840.HK gets US estate tax warning
        res_2840 = cf.classify_gold_etf_badge("02840.HK", auth=LEFT_BASE_AUTH)
        self.assertEqual(res_2840["status"], "estate_tax_warning")
        self.assertFalse(res_2840["left_authorized"])

        # Miners stay right-locked under left_base_only, unlock right under dual_open
        for code in ("517520", "159562", "GDX", "GDXJ"):
            locked = cf.classify_gold_etf_badge(code, auth=LEFT_BASE_AUTH)
            self.assertFalse(locked["left_authorized"], code)
            self.assertFalse(locked["right_authorized"], code)
            self.assertEqual(locked["status"], "miner_right_locked", code)
            opened = cf.classify_gold_etf_badge(code, auth=RIGHT_OPEN_AUTH)
            self.assertFalse(opened["left_authorized"], code)
            self.assertTrue(opened["right_authorized"], code)

        # Fail-closed when auth is None or hard_halted
        for bad_auth in (None, FULL_HALT_AUTH):
            res = cf.classify_gold_etf_badge("518660", auth=bad_auth)
            self.assertFalse(res["left_authorized"])
            self.assertEqual(res["left_tier"], "no_dip_knife")


if __name__ == "__main__":
    unittest.main()

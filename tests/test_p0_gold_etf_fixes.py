"""Regression tests for Phase P0-C: Gold Red-Light Mutex, ETF PCF/open_verified, 589800 leak & channel_scorer_v2."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "equity"))

import lint_equity  # noqa: E402
from scripts import (  # noqa: E402
    edition_research,
    fund_execution_status,
    fund_observations,
    lint_site,
    non_equity_funds,
    patch_state_dbs,
    post_edition_evidence,
    screener_facts,
)
from scripts.gir_core import gold_authorization  # noqa: E402
from scripts.models_v2 import (  # noqa: E402
    ashare_valuation,
    channel_scorer_v2,
    commodity_state_engine,
    commodity_valuation,
    fixed_income_valuation,
)
from scripts.non_equity_funds import szse_fund_url  # noqa: E402
from scripts.non_equity_products import FX_URL  # noqa: E402
from scripts.site_builder.ashare_causal_panel import _render_etfs_table, _render_stocks_table  # noqa: E402
from scripts.site_builder.global_all_asset_panel import build_p5_asset_lookup, equity_status  # noqa: E402


def _make_synthetic_kline_root(tmp_dir: str, day: str, codes_by_shard: dict[str, tuple[str, ...]]) -> Path:
    root = Path(tmp_dir)
    kline_dir = root / "equity" / "state" / "klines"
    kline_dir.mkdir(parents=True, exist_ok=True)
    for shard, codes in codes_by_shard.items():
        series = {
            f"etf_{code}": {"bars": [[day, 1.0, 1.02, 0.99, 1.005, 180000]]}
            for code in codes
        }
        (kline_dir / shard).write_text(
            json.dumps({"generated_at_cst": f"{day}T15:30:00+08:00", "series": series}),
            encoding="utf-8",
        )
    return root


def _verified_fund_row(code: str, close: float, day: str, *, channel: str = "境内QDII") -> dict:
    exchange, suffix = ("sz", "SZ") if code.startswith("1") else ("sh", "SS")
    noon = int(datetime.fromisoformat(f"{day}T12:00:00+08:00").timestamp())
    nav_src = (
        {
            "url": szse_fund_url(code, "1785_child"),
            "observation_date": day,
            "received_at": f"{day}T18:00:00+08:00",
            "response_sha256": "c" * 64,
            "nav_identity": {
                "code": code,
                "currency": "CNY",
                "observation_date": day,
                "field": "nav_per_share",
                "value": 1.0,
            },
        }
        if code.startswith("1")
        else {
            "url": f"https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode={code}",
            "observation_date": day,
            "received_at": f"{day}T18:00:00+08:00",
            "response_sha256": "c" * 64,
        }
    )
    return {
        "code": code,
        "day": day,
        "channel": channel,
        "currency": "CNY",
        "close": close,
        "quality": "双渠道收盘相符",
        "tradable": True,
        "quote_received_at": f"{day}T15:15:00+08:00",
        "price_sources": [
            {
                "url": f"https://qt.gtimg.cn/q={exchange}{code}",
                "response_sha256": "a" * 64,
                "received_at": f"{day}T15:10:00+08:00",
            },
            {
                "url": (
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{suffix}"
                    f"?interval=1d&period1={noon - 43200}&period2={noon + 43200}"
                ),
                "response_sha256": "b" * 64,
                "received_at": f"{day}T15:11:00+08:00",
            },
        ],
        "nav": 1.0,
        "last_nav_date": day,
        "nav_sources": [nav_src],
    }


class TestP0GoldEtfAndChannelFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fi = fixed_income_valuation.evaluate_fixed_income_panoramic(REPO_ROOT, include_backtest=False)

    def test_gold_red_light_mutex_prevents_green_rating_in_screener_facts(self) -> None:
        """All 7 gold stocks (06181.HK, 601899, 600547, 02899.HK, 01929.HK, NEM, FCX) must NEVER turn green."""
        day = "2026-12-03"
        # Construct peer groups where the gold stock has the HIGHEST earnings yield (lowest PE = 5x vs peers 15x),
        # which would otherwise turn it green ("g", "估值低于同行").
        test_cases = [
            ("hk-stock", "06181.HK", "HKD", "可选消费", {"is_gold_locked": True}),
            ("a-share", "601899", "CNY", "有色金属", {"gold_locked": True}),
            ("a-share", "600547", "CNY", "有色金属", {}),
            ("hk-stock", "02899.HK", "HKD", "原材料", {}),
            ("hk-stock", "01929.HK", "HKD", "可选消费", {}),
            ("us-stock", "NEM", "USD", "Materials", {}),
            ("us-stock", "FCX", "USD", "Materials", {}),
        ]
        for market, gold_code, ccy, sector, extra_flags in test_cases:
            with self.subTest(market=market, code=gold_code):
                gold_card = {
                    "market": market,
                    "code": gold_code,
                    "sector": sector,
                    "price_num": 100.0,
                    "price_updated_at": day,
                    "color": "b",
                    "dossier": {},
                    **extra_flags,
                }
                peer_cards = [
                    {
                        "market": market,
                        "code": f"PEER{i}",
                        "sector": sector,
                        "price_num": 100.0,
                        "price_updated_at": day,
                        "color": "b",
                        "dossier": {},
                    }
                    for i in range(1, 5)
                ]
                cards = [gold_card, *peer_cards]
                prices = {}
                for idx, c in enumerate(cards):
                    pe = 5.0 if idx == 0 else (15.0 + idx)
                    prices[f'{c["market"]}:{c["code"]}'] = {
                        "goal": day,
                        "current": 100.0,
                        "currency": ccy,
                        "price_status": "双源相符",
                        "fiscal_pe": pe,
                        "pe_status": "已按全年稀释收益复算",
                        "annual_eps": {
                            "source_url": "https://example.org/annual.pdf",
                            "period_end": "2025-12-31",
                        },
                    }
                # When extra_flags already mark locked, default gold_new_buy_blocked=None locks it;
                # otherwise explicit gold_new_buy_blocked=True locks via GOLD_LOCKED_STOCK_CODES.
                block_flag = None if extra_flags else True
                screener_facts.apply(cards, prices, {}, "", gold_new_buy_blocked=block_flag)
                self.assertEqual(gold_card["rating_status"], "lower")
                self.assertEqual(gold_card["color"], "y")
                self.assertNotEqual(gold_card["color"], "g")
                self.assertEqual(gold_card["action_label"], "红灯锁 · 新仓0%")
                self.assertEqual(gold_card["rating_label"], "红灯锁 · 新仓0%")
                self.assertTrue(gold_card["gold_locked"])
                self.assertTrue(gold_card["is_gold_locked"])

                # Explicit Green-Light unlock (gold_new_buy_blocked=False) must cleanly unlock gold stocks!
                screener_facts.apply(cards, prices, {}, "", gold_new_buy_blocked=False)
                self.assertEqual(gold_card["rating_status"], "lower")
                self.assertEqual(gold_card["color"], "g")
                self.assertEqual(gold_card["action_label"], "估值低于同行")
                self.assertEqual(gold_card["rating_label"], "估值低于同行")

    def test_global_all_asset_panel_equity_status_enforces_gold_lock_on_601899(self) -> None:
        """build_p5_asset_lookup must pass gold_locked=is_gl into equity_status() so 601899 renders red-light lock."""
        raw_601899 = {
            "code": "601899",
            "name": "紫金矿业",
            "evidence_assessment": {
                "price_evidence": {"valuation_status": "current", "risk_status": "current"},
                "decision_basis": {"relative_valuation_pct": 12.5, "conclusion": "reviewed_axes"},
            },
        }
        self.assertEqual(equity_status(raw_601899), "多项证据已核")
        self.assertEqual(equity_status(raw_601899, gold_locked=True), "黄金红灯锁·新仓0%")

        lookup = build_p5_asset_lookup({
            "ashare_panoramic": {"a_share_stocks_76": [raw_601899]},
            "global_all_assets": {
                "hk_panoramic": {
                    "stocks": [{
                        "ticker": "06181.HK",
                        "evidence_assessment": raw_601899["evidence_assessment"],
                    }],
                },
                "us_panoramic": {
                    "stocks": [{
                        "ticker": "FCX",
                        "evidence_assessment": raw_601899["evidence_assessment"],
                    }],
                },
                "commodities_panoramic": {
                    "commodity_stocks": [
                        {"market": "a-share", "code": "601899", "gold_locked": True},
                        {"market": "hk-stock", "code": "06181.HK", "gold_locked": True},
                        {"market": "us-stock", "code": "FCX", "gold_locked": True},
                    ],
                },
            },
        })
        for key in ("a-share:601899", "hk-stock:06181.HK", "us-stock:FCX"):
            row = lookup["stocks"][key]
            self.assertTrue(row["gold_locked"], key)
            self.assertEqual(row["status_zh"], "黄金红灯锁·新仓0%", key)

    def test_lint_equity_gold_dossier_keys_includes_all_7_gold_stocks_and_fcx(self) -> None:
        expected = {
            "a-share:600547",
            "a-share:601899",
            "hk-stock:02899.HK",
            "hk-stock:06181.HK",
            "hk-stock:01929.HK",
            "us-stock:NEM",
            "us-stock:FCX",
        }
        self.assertTrue(expected.issubset(lint_equity._GOLD_DOSSIER_KEYS))
        self.assertIsNotNone(lint_equity._GOLD_MINER_TICKERS_RE.search("us-stock:FCX"))

    def test_ashare_causal_panel_zero_589800_loop_variable_leak(self) -> None:
        """All 116 onshore ETF links in _render_etfs_table must point to their own ETF code (0 leaked 589800)."""
        etf_doc = json.loads((REPO_ROOT / "equity/state/etf_universe.json").read_text(encoding="utf-8"))
        onshore = [
            {
                "code": e["code"],
                "name": e["name"],
                "channel": e["channel"],
                "asset_class": e["asset_class"],
                "val_method_zh": "穿透估值",
                "action_status_zh": "中性观察",
                "gold_locked": bool(e.get("gold_locked")),
            }
            for e in etf_doc["etfs"]
            if str(e.get("channel") or "").startswith("境内")
        ]
        # Append 589800 at the tail to reproduce the exact loop-variable leak condition.
        if not onshore or onshore[-1]["code"] != "589800":
            onshore.append({
                "code": "589800",
                "name": "科创200ETF",
                "channel": "境内场内",
                "asset_class": "equity",
                "val_method_zh": "穿透估值",
                "action_status_zh": "中性观察",
                "gold_locked": False,
            })
        self.assertGreaterEqual(len(onshore), 116)
        html_out = _render_etfs_table(onshore, compact=False)
        links = re.findall(r"asset-news\.html\?asset_id=fund%3Aa-share%3A([^#\"]+)#asset-news-index", html_out)
        expected_codes = [e["code"] for e in onshore]
        self.assertEqual(links, expected_codes)
        self.assertEqual(links.count("589800"), expected_codes.count("589800"))

    def test_sse_pcf_all_preserved_and_high_risk_etf_flags_retained(self) -> None:
        """All SSE PCF overrides must be preserved (not dropped on 'unknown'), and 159509/161226/164824 flags kept."""
        equity = json.loads((REPO_ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        etf_doc = json.loads((REPO_ROOT / "equity/state/etf_universe.json").read_text(encoding="utf-8"))
        etf_doc_by_code = {e["code"]: e for e in etf_doc["etfs"]}

        # 1. Deterministic synthetic SSE PCF fixture (all SSE 5xxxxx ETFs) + empty pending-NAV inventory
        #    so assertions never break on future editions with different PCF counts or live 164824 NAVs.
        pinned_day = "2026-12-03"
        pinned_cutoff = "2026-12-03T18:00:00+08:00"
        sse_codes = [e["code"] for e in etf_doc["etfs"] if re.fullmatch(r"5\d{5}", str(e.get("code") or ""))]
        self.assertGreaterEqual(len(sse_codes), 60)
        synthetic_pcf = {
            code: {"status": "documented", "session_date": pinned_day, "creation_allowed": True, "redemption_allowed": True}
            for code in sse_codes
        }

        rows = [dict(r) for r in etf_doc["etfs"]]
        for r in rows:
            if r["code"] == "159509":
                r["risk_flags"] = ["premium_over_33pct"]
        screener_facts.apply_fund_ratings(
            rows,
            {},
            pinned_cutoff,
            gold_locked=True,
            calendar_overrides=equity.get("calendar_overrides"),
            root=None,
            sse_primary_overrides=synthetic_pcf,
        )
        by_code = {r["code"]: r for r in rows}

        documented = [
            code
            for code in synthetic_pcf
            if ((by_code.get(code) or {}).get("fund_assessment") or {})
            .get("execution", {})
            .get("primary", {})
            .get("status")
            == "documented"
        ]
        self.assertEqual(len(documented), len(synthetic_pcf))
        for gcode in ("518880", "517520", "518850", "518660"):
            if gcode in synthetic_pcf:
                self.assertEqual(by_code[gcode]["execution_status"], "gold_locked")
                self.assertEqual(by_code[gcode]["action_role"], "红灯锁 · 新仓0%")

        # Also verify whatever live PCF overrides currently exist are 100% preserved (no hardcoded count shackle).
        live_cutoff, live_inv, live_pcf, _ = post_edition_evidence.active_fund_inputs(REPO_ROOT, equity)
        if live_pcf:
            live_rows = [dict(r) for r in etf_doc["etfs"]]
            screener_facts.apply_fund_ratings(
                live_rows,
                live_inv,
                live_cutoff,
                gold_locked=True,
                calendar_overrides=equity.get("calendar_overrides"),
                root=REPO_ROOT,
                sse_primary_overrides=live_pcf,
            )
            live_by_code = {r["code"]: r for r in live_rows}
            for code in live_pcf:
                if code in live_by_code:
                    self.assertEqual(
                        live_by_code[code]["fund_assessment"]["execution"]["primary"]["status"],
                        "documented",
                        code,
                    )

        # 2. Verify structural_role (pure Chinese) & risk_flags on 159509, 161226, 164824 (pending NAV fixture)
        r_509 = by_code["159509"]
        self.assertEqual(r_509["structural_role"], "高危回避")
        self.assertIn("premium_over_33pct", r_509["risk_flags"])
        self.assertIn("high_premium_warning", r_509["risk_flags"])
        self.assertIn("high_risk_avoid", r_509["risk_flags"])
        self.assertEqual(r_509["premium_status"], "high_risk")
        self.assertIn("高危", r_509["action_role"])

        r_226 = by_code["161226"]
        self.assertEqual(r_226["structural_role"], "高危回避")
        self.assertIn("silver_lof_high_risk", r_226["risk_flags"])
        self.assertIn("high_risk_avoid", r_226["risk_flags"])
        for orig_flag in (etf_doc_by_code["161226"].get("risk_flags") or []):
            self.assertIn(orig_flag, r_226["risk_flags"])
        self.assertEqual(r_226["premium_status"], "high_risk")

        r_824 = by_code["164824"]
        orig_824 = etf_doc_by_code["164824"]
        self.assertEqual(orig_824.get("fund_structure"), "cross_border_lof_fof")
        self.assertNotIn("structural_role", orig_824)
        self.assertEqual(r_824["structural_role"], "高危回避")
        for orig_flag in (orig_824.get("risk_flags") or []):
            self.assertIn(orig_flag, r_824["risk_flags"])
        self.assertIn("lof_delisting_proposal", r_824["risk_flags"])
        self.assertIn("high_risk_avoid", r_824["risk_flags"])
        self.assertEqual(r_824["premium_status"], "high_risk")

        # 3. Zero false-positive flags on 159696 (not an LOF) and XLP (valuation-only avoid, not high premium)
        r_696 = by_code["159696"]
        self.assertNotIn("lof_delisting_proposal", r_696["risk_flags"])
        self.assertIn("high_premium_warning", r_696["risk_flags"])

        r_xlp = by_code["XLP"]
        self.assertEqual(r_xlp["structural_role"], "高危回避")
        self.assertEqual(r_xlp["premium_status"], "watch")
        self.assertNotIn("high_premium", r_xlp["risk_flags"])
        self.assertNotIn("high_premium_warning", r_xlp["risk_flags"])
        self.assertIn("high_risk_avoid", r_xlp["risk_flags"])

        # 4. Zero hardcoded "12-04" in missing-NAV explanations
        for reason in screener_facts._CHANNEL_MISSING_NAV_REASON.values():
            self.assertNotIn("12-04", reason)
        self.assertTrue(screener_facts.HIGH_RISK_FLAGS.issuperset({
            "high_premium", "high_premium_warning", "suspended_subscription",
            "lof_delisting_risk", "lof_delisting_proposal",
            "szse_lof_delisting_proposal_2027", "silver_lof_high_risk", "high_risk_avoid",
        }))

    def test_open_verified_and_three_state_unblocks_qdii_and_commodity_recs(self) -> None:
        """Active kline volume sets open_verified=True; unverified_no_halt_notice badges without deadlocking; halt blocks."""
        pinned_day = "2026-12-03"
        pinned_cutoff = "2026-12-03T21:39:00+08:00"
        morning_cutoff = "2026-12-03T07:30:00+08:00"

        with TemporaryDirectory() as tmp_dir:
            tmp_root = _make_synthetic_kline_root(
                tmp_dir,
                pinned_day,
                {
                    "etfs_crossborder.json": ("513800", "159561"),
                    "etfs_onshore.json": ("159980", "159981"),
                },
            )
            # 1. Deterministic synthetic kline confirms open_verified=True post-15:00 & unverified at 07:30 morning
            sse_post = fund_execution_status.resolve(tmp_root, "513800", pinned_cutoff, venue="sse", session_day=pinned_day)
            self.assertTrue(sse_post[fund_execution_status.SECONDARY]["open_verified"])
            self.assertEqual(sse_post[fund_execution_status.SECONDARY]["secondary_status"], "open_confirmed")
            szse_post = fund_execution_status.resolve(tmp_root, "159980", pinned_cutoff, venue="szse", session_day=pinned_day)
            self.assertTrue(szse_post[fund_execution_status.SECONDARY]["open_verified"])
            self.assertEqual(szse_post[fund_execution_status.SECONDARY]["secondary_status"], "open_confirmed")

            sse_pre = fund_execution_status.resolve(tmp_root, "513800", morning_cutoff, venue="sse", session_day=pinned_day)
            self.assertFalse(sse_pre[fund_execution_status.SECONDARY]["open_verified"])
            self.assertEqual(sse_pre[fund_execution_status.SECONDARY]["secondary_status"], "unverified_no_halt_notice")

            # Also verify screener_facts.apply_fund_ratings resolves SZSE ETFs (159980/159561) via venue="szse"
            szse_cards = [
                {"code": "159980", "channel": "境内场内", "asset_class": "commodity"},
                {"code": "159561", "channel": "境内QDII", "asset_class": "equity"},
            ]
            screener_facts.apply_fund_ratings(szse_cards, {}, pinned_cutoff, gold_locked=False, root=tmp_root)
            for card in szse_cards:
                self.assertEqual(card["execution_status"], "open_confirmed", card["code"])

            # 2. QDII & Commodity recommendations are NON-EMPTY with deterministic synthetic kline confirmation
            market_state = json.loads((REPO_ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
            cutoff_dt = datetime.fromisoformat(market_state["as_of_cst"])
            target_day = non_equity_funds.target("a-share", cutoff_dt, market_state.get("calendar_overrides") or [])
            inv = {}
            for code, px, ch_name in (
                ("513800", 1.005, "境内QDII"),
                ("159561", 1.002, "境内QDII"),
                ("159980", 1.004, "境内场内"),
                ("159981", 1.008, "境内场内"),
            ):
                row = _verified_fund_row(code, px, target_day, channel=ch_name)
                row["quote_received_at"] = f"{target_day}T15:05:00+08:00"
                for src in row["price_sources"]:
                    src["received_at"] = f"{target_day}T15:04:00+08:00"
                row["nav_sources"][0]["received_at"] = f"{target_day}T15:05:00+08:00"
                inv[code] = row

            orig_resolve = fund_execution_status.resolve
            orig_enrich = fund_execution_status.enrich_execution_evidence
            with (
                patch.object(
                    fund_execution_status,
                    "resolve",
                    side_effect=lambda _r, c, _cut, **kw: orig_resolve(
                        tmp_root, c, pinned_cutoff, venue=kw.get("venue", "sse"), session_day=pinned_day
                    ),
                ),
                patch.object(
                    fund_execution_status,
                    "enrich_execution_evidence",
                    side_effect=lambda _r, c, ev, _cut, **kw: orig_enrich(
                        tmp_root, c, ev, pinned_cutoff, session_day=pinned_day
                    ),
                ),
            ):
                ch = channel_scorer_v2.evaluate_all_12_channels(REPO_ROOT, fi_result=self.fi, etf_inventory_override=inv)
            qdii_recs = ch["channels"]["qdii_mrf"]["recommended_products"]
            comm_recs = ch["channels"]["commodity_etfs"]["recommended_products"]
            self.assertEqual(sorted(p["code"] for p in qdii_recs), ["159561", "513800"])
            self.assertTrue(all(p["open_verified"] and p["secondary_status"] == "open_confirmed" for p in qdii_recs))
            self.assertEqual(sorted(p["code"] for p in comm_recs), ["159980", "159981"])
            self.assertTrue(all(p["open_verified"] and p["secondary_status"] == "open_confirmed" for p in comm_recs))

            # 3. unverified_no_halt_notice is NOT blocked and carries an explicit badge; suspended IS blocked
            unverified_state = {
                fund_execution_status.PRIMARY: {"status": "unknown"},
                fund_execution_status.SECONDARY: {
                    "status": "unverified_no_halt_notice",
                    "secondary_status": "unverified_no_halt_notice",
                    "open_verified": False,
                },
            }
            with patch.object(fund_execution_status, "resolve", return_value=unverified_state):
                ch_unv = channel_scorer_v2.evaluate_all_12_channels(
                    REPO_ROOT, fi_result=self.fi, etf_inventory_override={"513800": inv["513800"]}
                )
            rec_513800 = next(p for p in ch_unv["channels"]["qdii_mrf"]["recommended_products"] if p["code"] == "513800")
            self.assertEqual(rec_513800["secondary_status"], "unverified_no_halt_notice")
            self.assertFalse(rec_513800["open_verified"])
            self.assertIn("待核", rec_513800["trading_status_badge"])

            suspended_state = {
                fund_execution_status.PRIMARY: {"status": "unknown"},
                fund_execution_status.SECONDARY: {
                    "status": "suspension_recorded",
                    "secondary_status": "suspended",
                    "open_verified": False,
                },
            }
            with patch.object(fund_execution_status, "resolve", return_value=suspended_state):
                ch_sus = channel_scorer_v2.evaluate_all_12_channels(
                    REPO_ROOT, fi_result=self.fi, etf_inventory_override={"513800": inv["513800"]}
                )
            self.assertEqual(ch_sus["channels"]["qdii_mrf"]["recommended_products"], [])
            blk_513800 = next(p for p in ch_sus["channels"]["qdii_mrf"]["blocked_products"] if p["code"] == "513800")
            self.assertEqual(blk_513800["status"], "suspended")

            # 4. commodity_valuation resolves open_confirmed deterministically, allows unverified (badged), blocks suspended
            priced = inv["159980"]
            orig_enrich = fund_execution_status.enrich_execution_evidence
            with patch.object(commodity_state_engine, "load_commodity_edition_inventory", return_value={"159980": priced}):
                with patch.object(
                    fund_execution_status,
                    "enrich_execution_evidence",
                    side_effect=lambda _r, c, ev, _cut, **kw: orig_enrich(
                        tmp_root, c, ev, pinned_cutoff, session_day=pinned_day
                    ),
                ):
                    res_open = commodity_valuation.evaluate_commodities_panoramic(REPO_ROOT, include_backtest=False)
                f_open = next(r for r in res_open["etfs"] if r["code"] == "159980")
                self.assertTrue(f_open["new_buy_allowed"])
                self.assertEqual(f_open["execution_evidence"]["secondary_trading"]["secondary_status"], "open_confirmed")

                with patch.object(
                    commodity_valuation,
                    "fund_execution_evidence",
                    return_value={
                        "status": "not_observed",
                        "primary_creation_redemption": {"status": "unknown"},
                        "secondary_trading": {
                            "status": "unverified_no_halt_notice",
                            "secondary_status": "unverified_no_halt_notice",
                            "open_verified": False,
                        },
                    },
                ):
                    res_unv = commodity_valuation.evaluate_commodities_panoramic(REPO_ROOT, include_backtest=False)
                    f_unv = next(r for r in res_unv["etfs"] if r["code"] == "159980")
                    self.assertTrue(f_unv["new_buy_allowed"])
                    self.assertIn("未见停牌·成交待核", f_unv["action_status_zh"])

                with patch.object(
                    commodity_valuation,
                    "fund_execution_evidence",
                    return_value={
                        "status": "receipt_present",
                        "primary_creation_redemption": {"status": "unknown"},
                        "secondary_trading": {
                            "status": "suspension_recorded",
                            "secondary_status": "suspended",
                            "open_verified": False,
                        },
                    },
                ):
                    res_sus = commodity_valuation.evaluate_commodities_panoramic(REPO_ROOT, include_backtest=False)
                    f_sus = next(r for r in res_sus["etfs"] if r["code"] == "159980")
                    self.assertFalse(f_sus["new_buy_allowed"])
                    self.assertIn("停牌", f_sus["action_status_zh"])

    def test_channel_scorer_v2_fixes_cip_circularity_2026_fees_and_gc001_distortion(self) -> None:
        """Verify non-circular CIP, 2026 CSRC fee caps, and GC001 closing-crash score guard."""
        # 1. Inject fresh BOC spot FX + direct archive 1Y curves (without bank forward) to prove CIP is NOT circular 0.0bp
        day = self.fi["as_of_date"]
        market_state = json.loads((REPO_ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        cutoff_dt = datetime.fromisoformat(market_state["as_of_cst"])
        fx_obs_iso = (cutoff_dt - timedelta(minutes=10)).isoformat()
        fx_rec_iso = (cutoff_dt - timedelta(minutes=5)).isoformat()
        fi_with_fx = json.loads(json.dumps(self.fi))
        for row in fi_with_fx["layer1_sovereign_curves"]["curve_input_evidence"]["rows"]:
            if row["series"] in ("cn_1Y", "us_1Y"):
                row["basis"] = "archive"
                row["archive_base"]["known_by_cutoff"] = True
                if row["series"] == "cn_1Y":
                    row["archive_base"]["observed_on"] = day
        fi_with_fx["factor_graph"]["macro_snapshot"].update({
            "boc_fx_bid": 7.2000,
            "boc_fx_ask": 7.2300,
            "boc_fx_spread_bp": 41.6,
            "boc_fx_receipt": {
                "observed_at": fx_obs_iso,
                "received_at": fx_rec_iso,
                "source": FX_URL,
                "basis": "bank_remittance_quote_from_original_html",
            },
        })
        ch = channel_scorer_v2.evaluate_all_12_channels(REPO_ROOT, fi_result=fi_with_fx)

        # CIP non-circularity check
        fx_m = ch["channels"]["fx_deposits_wm"]["actuarial_metrics"]
        self.assertIsNotNone(fx_m["pure_cip_forward_1y_fx"])
        self.assertIsNotNone(fx_m["theoretical_cip_hedge_cost_pct"])
        self.assertFalse(fx_m["bank_forward_1y_verified"])
        self.assertEqual(fx_m["cip_basis_assumption"], "theoretical_cip_cost_unverified_bank_forward")
        self.assertEqual(fx_m["cip_institutional_1y"]["status"], "unverified_bank_forward")
        self.assertIsNone(fx_m["cip_institutional_1y"]["net_spread_vs_domestic_bp"])
        self.assertEqual(fx_m["cip_retail_usd"]["status"], "unverified_bank_forward")
        self.assertIsNone(fx_m["cip_retail_usd"]["net_spread_vs_domestic_bp"])

        # 2. 2026 CSRC fee reform caps check
        funds_m = ch["channels"]["funds_wm"]["actuarial_metrics"]
        caps = funds_m["csrc_2026_fee_caps"]
        self.assertEqual(caps["equity"], {"a_front_cap_pct": 0.80, "c_service_cap_pa_pct": 0.40})
        self.assertEqual(caps["mixed"], {"a_front_cap_pct": 0.50, "c_service_cap_pa_pct": 0.40})
        self.assertEqual(caps["bond"], {"a_front_cap_pct": 0.30, "c_service_cap_pa_pct": 0.20})
        self.assertTrue(caps["c_service_waived_after_1y"])
        self.assertEqual(funds_m["ac_breakeven_active_equity_1fold"]["a_front_fee_pct"], 0.08)
        self.assertEqual(funds_m["ac_breakeven_active_equity_1fold"]["c_service_fee_pa_pct"], 0.40)
        self.assertEqual(funds_m["ac_breakeven_mixed_1fold"]["a_front_fee_pct"], 0.05)
        self.assertEqual(funds_m["ac_breakeven_mixed_1fold"]["c_service_fee_pa_pct"], 0.40)
        self.assertEqual(funds_m["ac_breakeven_bond_1fold"]["a_front_fee_pct"], 0.03)
        self.assertEqual(funds_m["ac_breakeven_bond_1fold"]["c_service_fee_pa_pct"], 0.20)
        self.assertTrue(funds_m["ac_breakeven_active_equity_1fold"]["c_fee_capped_after_1y"])

        # C-share cost stops accruing after 365 days & still populates illustrative_lower_fee_class
        ch_2y = channel_scorer_v2.evaluate_all_12_channels(
            REPO_ROOT, fi_result=self.fi, user_profile={"fund_hold_days": 730}
        )
        eq_2y = ch_2y["channels"]["funds_wm"]["actuarial_metrics"]["ac_breakeven_active_equity_1fold"]
        self.assertAlmostEqual(eq_2y["c_cost_at_hold_days_pct"], 0.40, places=4)
        self.assertEqual(eq_2y["illustrative_lower_fee_class"], "A")
        self.assertEqual(eq_2y["fund_type"], "equity")

        # 3. Deterministic synthetic 1.043% GC001 closing-crash fixture (independent of live repo repo print!)
        fi_crash = json.loads(json.dumps(fi_with_fx))
        fi_crash["factor_graph"]["macro_snapshot"]["dr001_pct"] = 1.40
        fi_crash["layer4_cb_reit_repo"]["repo_calendar"]["gc001_minus_dr001_bp"] = -35.7
        fi_crash["layer4_cb_reit_repo"]["repo_calendar"]["as_of"].update({
            "expected_gc001_pct": 1.043,
            "net_annualized_pct": 1.04,
            "modeled_gc001_pct": 1.65,
            "actual_interest_days": 1,
        })
        ch_crash = channel_scorer_v2.evaluate_all_12_channels(REPO_ROOT, fi_result=fi_crash)
        repo_ch = ch_crash["channels"]["reverse_repo"]
        self.assertTrue(repo_ch["actuarial_metrics"]["gc001_closing_crash_distorted"])
        self.assertLess(repo_ch["score"], 56.0)
        self.assertNotEqual(repo_ch["lamp"], "green")
        scored_channels = [
            (cid, c["score"])
            for cid, c in ch_crash["channels"].items()
            if isinstance(c.get("score"), (int, float))
        ]
        top_channel = max(scored_channels, key=lambda x: x[1])[0]
        self.assertNotEqual(top_channel, "reverse_repo")

        # 4. Personal pension 0% & 3% brackets assume y_share_fee_saving_pct=0.0 and cap score <= 45.0
        for bracket in (0, 3):
            with self.subTest(marginal_tax_pct=bracket):
                ch_pen = channel_scorer_v2.evaluate_all_12_channels(
                    REPO_ROOT, fi_result=self.fi, user_profile={"marginal_tax_pct": bracket, "years_to_retire": 20}
                )
                pen = ch_pen["channels"]["tax_advantaged_accounts"]
                self.assertEqual(pen["actuarial_metrics"]["scenario_inputs"]["y_share_fee_saving_pct"], 0.0)
                self.assertFalse(pen["actuarial_metrics"]["eet_result"]["recommended"])
                self.assertLessEqual(pen["actuarial_metrics"]["eet_result"]["terminal_wealth_advantage_pct"], 0.0)
                self.assertLessEqual(pen["score"], 45.0)

    def test_ashare_gold_lock_ssot_patch_state_dbs_and_gate_s6_loophole_closed(self) -> None:
        """601899/600547 carry gold_locked=True in ashare_valuation & ashare_causal_panel; FCX in patch_state_dbs; S6 enforces."""
        # 1. Canonical SSOT exports in gold_authorization & patch_state_dbs
        self.assertEqual(gold_authorization.ASHARE_GOLD_LOCKED_STOCKS, frozenset({"600547", "601899"}))
        self.assertEqual(
            gold_authorization.GOLD_LOCKED_STOCK_CODES,
            frozenset({"600547", "601899", "02899.HK", "06181.HK", "01929.HK", "NEM", "FCX"}),
        )
        self.assertTrue(gold_authorization.GOLD_DOSSIER_KEYS.issubset(patch_state_dbs.GOLD_DOSSIER_KEYS))
        self.assertIn("us-stock:FCX", patch_state_dbs.GOLD_DOSSIER_KEYS)
        self.assertIsNotNone(patch_state_dbs.GOLD_MINER_TICKERS_RE.search("us-stock:FCX"))
        self.assertIn("fund_structure", patch_state_dbs.ETF_OPTIONAL_KEYS)

        # 2. ashare_valuation sets gold_locked=True & new_buy_allowed=False on 601899/600547 with ZERO phantom FV hit
        challenger = {
            "stocks": [
                {"market": "a-share", "key": "a-share:601899", "name": "紫金矿业", "sector": "有色金属",
                 "assessment": {"earnings_yield_pct": 8.0, "valuation_price_day": "2026-12-03", "valuation_price": 20.0}},
                {"market": "a-share", "key": "a-share:600547", "name": "山东黄金", "sector": "有色金属",
                 "assessment": {"earnings_yield_pct": 4.0, "valuation_price_day": "2026-12-03", "valuation_price": 30.0}},
                {"market": "a-share", "key": "a-share:600519", "name": "贵州茅台", "sector": "食品饮料",
                 "assessment": {"earnings_yield_pct": 5.0, "valuation_price_day": "2026-12-03", "valuation_price": 1500.0}},
            ],
        }
        klines = {
            "series": {
                "stk_601899": {"bars": [["2026-12-03", 20, 20, 20, 20, 100]]},
                "stk_600547": {"bars": [["2026-12-03", 30, 30, 30, 30, 100]]},
                "stk_600519": {"bars": [["2026-12-03", 1500, 1500, 1500, 1500, 100]]},
            }
        }
        locked_rows = {
            r["code"]: r
            for r in ashare_valuation._evaluate_76_ashare_stocks({"gold_locked": True}, challenger, {}, klines, {})
        }
        unlocked_rows = {
            r["code"]: r
            for r in ashare_valuation._evaluate_76_ashare_stocks({"gold_locked": False}, challenger, {}, klines, {})
        }
        for gcode in ("601899", "600547"):
            self.assertTrue(locked_rows[gcode]["gold_locked"])
            self.assertFalse(locked_rows[gcode]["new_buy_allowed"])
            self.assertFalse(unlocked_rows[gcode]["gold_locked"])
            self.assertEqual(
                locked_rows[gcode]["adjusted_mispricing_pct"],
                unlocked_rows[gcode]["adjusted_mispricing_pct"],
            )
        self.assertFalse(locked_rows["600519"]["gold_locked"])

        # 3. ashare_causal_panel renders "黄金红灯锁·新仓0%" (chip-danger) for 601899/600547
        panel_html = _render_stocks_table(list(locked_rows.values()), compact=False)
        for gcode in ("601899", "600547"):
            m = re.search(rf'<tr data-causal-row="stock"[^>]*>.*?<span class="code-tag">{gcode}</span>.*?</tr>', panel_html, re.S)
            self.assertIsNotNone(m, gcode)
            self.assertIn("黄金红灯锁·新仓0%", m.group(0))
            self.assertIn("chip-danger", m.group(0))

        # 4. Gate S6 catches: (a) color=='g' EVEN when current_rating=True & is_gold_locked=True,
        #    (b) static row-g/act-g on gold stock, (c) 601899/600547 bypassing lock in equity-accuracy.html
        base_entry = {
            "market": "a-share", "sector": "有色金属", "name": "紫金矿业", "code": "601899",
            "price": "20.00 元", "valuation": "12x", "color": "g", "action_label": "估值低于同行",
            "summary": "测试", "rating_status": "lower", "is_gold_locked": True,
            "benchmark_time": "2026-12-03",
            "dossier": {d: "测试" for d in lint_site.DOSSIER_DIMENSIONS},
        }
        bad_screener_html = (
            '<html><body><table><tbody>'
            '<tr class="row-g" data-market="a-share"><td>A</td>'
            '<td><strong>紫金矿业</strong> <span class="code-tag">601899</span></td>'
            '<td><span class="act-pill act-g">估值低于同行</span></td></tr>'
            '</tbody></table>'
            f'<script id="screener-data" type="application/json">{json.dumps([base_entry], ensure_ascii=False)}</script>'
            '</body></html>'
        )
        sc_doc = lint_site.ParsedHtml(
            rel_path="screener.html",
            abs_path=REPO_ROOT / "_site/screener.html",
            raw_text=bad_screener_html,
            screener_json_raw=json.dumps([base_entry], ensure_ascii=False),
            visible_text="2026-12-03",
        )
        s6_errs: list[str] = []
        lint_site._validate_screener_json(sc_doc, {"a-share": 1, "hk-stock": 0, "us-stock": 0}, s6_errs, gold_new_buy_blocked=True)
        self.assertTrue(any("marked as green base: a-share/601899" in e for e in s6_errs), s6_errs)
        self.assertTrue(any("static green row-g/act-g" in e and "601899" in e for e in s6_errs), s6_errs)

        # equity-accuracy.html check: passing 601899 without gold lock fails S6, locked passes!
        bad_eq_acc = lint_site.ParsedHtml(
            rel_path="equity-accuracy.html",
            abs_path=REPO_ROOT / "_site/equity-accuracy.html",
            raw_text=(
                '<table><tbody><tr data-causal-row="stock">'
                '<td><strong>紫金矿业</strong> <span class="code-tag">601899</span></td>'
                '<td><span class="status-chip chip-warn">经营证据待核</span></td></tr></tbody></table>'
            ),
        )
        s6_acc_errs: list[str] = []
        lint_site.run_gate_s6(
            {"equity-accuracy.html": bad_eq_acc},
            {"tier_code": "Tier 0", "new_buy_allowed": False},
            {"markets": {}},
            s6_acc_errs,
            [],
        )
        self.assertTrue(any("equity-accuracy.html: A-share gold stock 601899 bypassed Gold Tier 0 lock" in e for e in s6_acc_errs), s6_acc_errs)

    def test_channels_view_preserves_verified_same_instant_qdii_backfills(self) -> None:
        """channels_view must preserve verified same-instant IOPV backfills while still masking unverified/cross-day rows."""
        # Original three fields from c9ff177:equity/state/multi_asset_channels.json.
        fixture = REPO_ROOT / "tests/fixtures/qdii-backfills-2026-12-14.json"
        ma = json.loads(fixture.read_text(encoding="utf-8"))
        raw_by_code = {str(r.get("on_exchange_code") or ""): r for r in ma["qdii_channel_comparison"]}
        view = fund_observations.channels_view(ma, [], {}, ma["as_of_date"])
        by_code = {str(r.get("on_exchange_code") or ""): r for r in view["qdii_channel_comparison"]}
        expected_keys = (
            "513500",
            "513650（南方无联接）",
            "513400 / 513850",
            "513520 / 513000 / 513880 / 159866",
            "159561(德) / 513030(德) / 513080(法)",
            "159687",
            "520830 / 159329 / 513730 / 520580",
        )
        self.assertEqual(tuple(raw_by_code), expected_keys)
        for key in expected_keys:
            with self.subTest(row=key):
                raw_pct = raw_by_code[key]["on_exchange_premium_pct"]
                self.assertIsNotNone(raw_pct)
                row = by_code[key]
                # The archived examples are from earlier sessions and have no code-bound receipts.
                self.assertIsNone(row["on_exchange_premium_pct"])
                self.assertFalse(row["paired_iopv_available"])
                self.assertIn("当期同刻折溢价待核", row["on_exchange_premium_note"])

        # Cross-day or hypothetical rows must NOT be preserved
        fake = {
            "qdii_channel_comparison": [
                {
                    "on_exchange_code": "164824",
                    "on_exchange_premium_pct": -2.65,
                    "on_exchange_premium_note": "164824 12/02 15:00 收盘对照 11/30 净值属异日参考 -2.65%",
                },
                {
                    "on_exchange_code": "513100",
                    "on_exchange_premium_pct": 4.25,
                    "on_exchange_premium_note": "假设净值下的情景估算 +4.25%",
                },
            ]
        }
        fake_view = fund_observations.channels_view(fake, [], {}, "2026-12-03")["qdii_channel_comparison"]
        for row in fake_view:
            self.assertIsNone(row["on_exchange_premium_pct"])
            self.assertFalse(row["paired_iopv_available"])
            self.assertIn("当期同刻折溢价待核", row["on_exchange_premium_note"])

    def test_previous_session_quote_expires_across_weekend_and_year_boundary(self):
        code = "513100"
        row = {"on_exchange_code": code, "on_exchange_premium_pct": 2.0,
               "source_urls": ["https://qt.gtimg.cn/q=sh513100"],
               "on_exchange_premium_note": "513100 12/31 15:00 收盘1.020元，同刻参考净值1.000元，折溢价+2.00%。"}
        catalog = {"qdii_channel_comparison": [row]}
        for cutoff, visible in (("2021-12-31T18:00:00+08:00", True),
                                ("2022-01-03T09:55:00+08:00", False)):
            with self.subTest(cutoff=cutoff):
                at = datetime.fromisoformat(cutoff)
                self.assertEqual(edition_research.latest_close("a-share", at, []), "2021-12-31")
                view = fund_observations.channels_view(catalog, [], {}, cutoff[:10], cutoff)
                observed = view["qdii_channel_comparison"][0]
                self.assertEqual(observed["paired_iopv_available"], visible)
                self.assertEqual(observed["on_exchange_premium_pct"], 2.0 if visible else None)
                self.assertEqual("当期同刻折溢价待核" in observed["on_exchange_premium_note"], not visible)

    def test_live_qdii_comparisons_preserve_per_fund_prices_and_times(self) -> None:
        """Check each quoted fund independently, including partial groups and catalogue-only codes."""
        state = REPO_ROOT / "equity/state"
        catalog = json.loads((state / "multi_asset_channels.json").read_text(encoding="utf-8"))
        universe = json.loads((state / "etf_universe.json").read_text(encoding="utf-8"))
        market = json.loads((state / "market_state.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog["edition_id"], market["edition_id"])
        self.assertEqual(universe["edition_id"], market["edition_id"])
        day, cutoff = catalog["as_of_date"], market["as_of_cst"]
        # A morning table records the last completed mainland close. Its
        # paired values must still reconcile but cannot become today's IOPV.
        close_day = edition_research.latest_close(
            "a-share", datetime.fromisoformat(cutoff), market["calendar_overrides"]
        )
        funds = {item["code"]: item for item in universe["etfs"]}
        rows = fund_observations.qdii_comparison_items(catalog)
        view = fund_observations.channels_view(catalog, universe["etfs"], {}, day, cutoff)
        self.assertTrue(rows)
        quote = re.compile(
            r"(?P<code>\d{6})\s+(?P<stamp>\d{2}/\d{2} \d{2}:\d{2})\s+"
            r"收盘\s*(?P<price>[\d.]+)\s*元，同刻参考净值(?:（IOPV）)?\s*(?P<iopv>[\d.]+)\s*元，"
            r"折溢价\s*(?P<pct>[+-]?[\d.]+)%"
        )
        midday_quote = re.compile(
            r"(?P<code>\d{6})\s+(?P<month>\d{1,2})月(?P<day>\d{1,2})日\s*(?P<hhmm>\d{2}:\d{2})\s*午盘"
            r"[^。\n]*?(?:折溢价|溢价|折价)\s*(?P<pct>[+-]?[\d.]+)%"
        )
        holiday_ref_quote = re.compile(
            r"(?P<code>\d{6})\s+(?P<month>\d{1,2})月(?P<day>\d{1,2})日"
            r"[^。\n]*?(?:折溢价|溢价|折价)\s*(?:高达\s*)?(?P<pct>[+-]?[\d.]+)%"
        )
        for raw, rendered in zip(rows, view["qdii_channel_comparison"], strict=True):
            label = raw["on_exchange_code"]
            codes = re.findall(r"(?<!\d)\d{6}(?!\d)", label)
            note = raw["on_exchange_premium_note"]
            with self.subTest(row=label):
                self.assertEqual(rendered["on_exchange_code"], label)
                if len(codes) != 1:
                    self.assertIsNone(raw["on_exchange_premium_pct"])
                    self.assertIsNone(rendered["on_exchange_premium_pct"])
                quoted = {match["code"]: match for match in quote.finditer(note)}
                midday = {match["code"]: match for match in midday_quote.finditer(note)}
                holiday_ref = {match["code"]: match for match in holiday_ref_quote.finditer(note)}
                self.assertEqual(len(quoted), len(re.findall(r"\d{2}/\d{2} \d{2}:\d{2}\s+收盘\s*\d", note)))
                self.assertTrue(quoted.keys() <= set(codes))
                for code in codes:
                    self.assertIn(code, rendered["on_exchange_premium_note"])
                    obs = fund_observations.premium_observation(funds.get(code, {}), day, cutoff)
                    if obs or raw["on_exchange_premium_pct"] is not None:
                        if code not in quoted and close_day != day and code in midday:
                            mm = midday[code]
                            m_stamp = datetime.strptime(
                                f"{day[:4]}/{int(mm['month']):02d}/{int(mm['day']):02d} {mm['hhmm']}+0800",
                                "%Y/%m/%d %H:%M%z",
                            )
                            self.assertEqual(m_stamp.date().isoformat(), day)
                            self.assertLessEqual(m_stamp, datetime.fromisoformat(cutoff))
                            self.assertEqual(Decimal(mm["pct"]), Decimal(str(raw["on_exchange_premium_pct"])))
                            self.assertIsNone(obs, code)
                            self.assertFalse(rendered["paired_iopv_available"])
                            self.assertIsNone(rendered["on_exchange_premium_pct"])
                            self.assertIn(f"{code} 当期同刻折溢价待核", rendered["on_exchange_premium_note"])
                            continue
                        if code not in quoted and close_day != day and code in holiday_ref:
                            hm = holiday_ref[code]
                            h_day = f"{day[:4]}-{int(hm['month']):02d}-{int(hm['day']):02d}"
                            self.assertEqual(h_day, close_day)
                            self.assertEqual(Decimal(hm["pct"]), Decimal(str(raw["on_exchange_premium_pct"])))
                            self.assertIsNone(obs, code)
                            self.assertFalse(rendered["paired_iopv_available"])
                            self.assertIsNone(rendered["on_exchange_premium_pct"])
                            self.assertIn(f"{code} 当期同刻折溢价待核", rendered["on_exchange_premium_note"])
                            continue
                        if code not in quoted and close_day != day and "下单前须以最新交易日" in note:
                            self.assertIsNone(obs, code)
                            self.assertFalse(rendered["paired_iopv_available"])
                            self.assertIsNone(rendered["on_exchange_premium_pct"])
                            self.assertIn(f"{code} 当期同刻折溢价待核", rendered["on_exchange_premium_note"])
                            continue
                        self.assertIn(code, quoted)
                    if code not in quoted:
                        self.assertIn(f"{code} 当期同刻折溢价待核", rendered["on_exchange_premium_note"])
                        continue
                    match = quoted[code]
                    stamp = datetime.strptime(close_day[:4] + "/" + match["stamp"] + "+0800", "%Y/%m/%d %H:%M%z")
                    self.assertEqual(stamp.date().isoformat(), close_day)
                    self.assertEqual(stamp.strftime("%H:%M"), "15:00")
                    self.assertLessEqual(stamp, datetime.fromisoformat(cutoff))
                    price, iopv = Decimal(match["price"]), Decimal(match["iopv"])
                    self.assertGreater(price, 0)
                    self.assertGreater(iopv, 0)
                    pct = round((price / iopv - 1) * 100, 2)
                    self.assertEqual(Decimal(match["pct"]), pct)
                    self.assertIsNotNone(fund_observations._catalogue_comparison(
                        raw, code, close_day, cutoff, None, single=len(codes) == 1
                    ), code)
                    if close_day != day:
                        self.assertIsNone(obs, code)
                        self.assertFalse(rendered["paired_iopv_available"])
                        self.assertIsNone(rendered["on_exchange_premium_pct"])
                        self.assertIn(f"{code} 当期同刻折溢价待核", rendered["on_exchange_premium_note"])
                        self.assertNotIn(match[0], rendered["on_exchange_premium_note"])
                        if code in funds:
                            prior = fund_observations.SYNC.search(funds[code]["premium_note"])
                            self.assertIsNotNone(prior, code)
                            self.assertEqual(prior[1] + " " + prior[2], match["stamp"])
                            self.assertEqual((Decimal(prior[3]), Decimal(prior[4])), (price, iopv))
                        if len(codes) == 1:
                            self.assertEqual(raw["on_exchange_premium_pct"], float(pct))
                        continue
                    if code in funds:
                        self.assertIsNotNone(obs, code)
                        self.assertEqual(datetime.fromisoformat(obs["observed_at"]), stamp)
                        self.assertEqual(datetime.fromisoformat(obs["iopv_at"]), stamp)
                        self.assertEqual(Decimal(str(obs["close"])), price)
                        self.assertEqual(Decimal(str(obs["iopv"])), iopv)
                    if len(codes) == 1:
                        self.assertEqual(raw["on_exchange_premium_pct"], float(pct))
                        self.assertEqual(rendered["on_exchange_premium_pct"], float(pct))
                        self.assertTrue(rendered["paired_iopv_available"])
                        self.assertEqual(rendered["on_exchange_premium_note"], note)


if __name__ == "__main__":
    unittest.main()

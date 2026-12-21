#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for Phase P0-E: HSTECH 30->50 unblock, HK tax/cash-ETF fixes, ETF lookthrough TERs & channel dedup."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import unittest

from scripts import fund_observations, patch_state_dbs as psd
from scripts.gir_core.taxonomy import CHANNEL_ROLE_TIERS, ROLE_TIER_ORDER
from scripts.models_v2 import hk_factor_graph, hk_valuation
from scripts.providers import hk_fundamentals


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestP0HstechAndChannels(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.hk_result = hk_valuation.evaluate_hk_panoramic(REPO_ROOT, include_backtest=False)
        cls.hstech_weights = json.loads(
            (REPO_ROOT / "equity/state/hstech_weights.json").read_text(encoding="utf-8")
        )
        cls.ma_channels = json.loads(
            (REPO_ROOT / "equity/state/multi_asset_channels.json").read_text(encoding="utf-8")
        )
        cls.etf_universe = json.loads(
            (REPO_ROOT / "equity/state/etf_universe.json").read_text(encoding="utf-8")
        )
        cls.deep_dossiers = json.loads(
            (REPO_ROOT / "equity/state/deep_dossiers.json").read_text(encoding="utf-8")
        )
        cls.market_state = json.loads(
            (REPO_ROOT / "equity/state/market_state.json").read_text(encoding="utf-8")
        )
        cls.gold_snapshot = json.loads(
            (REPO_ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8")
        )

    # ------------------------------------------------------------------
    # 1. 2026-12-07 HSTECH 30 -> 50 Rebalance Unblock
    # ------------------------------------------------------------------
    def test_hstech_weights_schema_and_constituent_tracking(self) -> None:
        hw = self.hstech_weights
        self.assertEqual(hw["index_code"], "HSTECH")
        self.assertEqual(hw["effective_date"], "2026-12-07")
        self.assertEqual(hw["single_constituent_cap_pct"], 8.0)
        self.assertEqual(hw["dual_stream_selection"]["market_cap_stream_count"], 40)
        self.assertEqual(hw["dual_stream_selection"]["sales_growth_stream_count"], 10)
        self.assertTrue(hw["source_note"])

        pre = hw["pre_rebalance"]
        post = hw["post_rebalance"]
        self.assertEqual(pre["constituent_count"], 30)
        self.assertEqual(len(pre["constituents"]), 30)
        self.assertEqual(post["constituent_count"], 50)
        self.assertEqual(len(post["constituents"]), 50)
        self.assertEqual(post["new_additions_count"], 20)
        self.assertEqual(len(post["new_additions"]), 20)
        self.assertEqual(post["pending_dossier_enrichment_count"], len(post["pending_dossier_enrichment"]))
        self.assertIn(post["basis"], {"post_rebalance_provisional", "post_rebalance_official"})

        sec_weights = post["sector_weights"]
        self.assertAlmostEqual(sum(sec_weights.values()), 1.0, places=4)
        self.assertIn("工业", sec_weights)
        self.assertGreater(sec_weights["工业"], 0.04)

    def test_hstech_valuation_and_etfs_unblocked_on_2026_12_07(self) -> None:
        sectors_by_name = {row["sector_zh"]: row for row in self.hk_result["sectors"]}
        after_state = {
            "as_of_cst": "2026-12-07T10:00:00+08:00",
            "quant_metrics": self.hk_result["quant_metrics"],
            "gold_locked": self.hk_result["gold_locked"],
        }
        indices_after = {
            row["code"]: row
            for row in hk_valuation._evaluate_5_hk_indices(
                after_state, {}, {}, sectors_by_name, repo_root=REPO_ROOT
            )
        }
        hstech = indices_after["HSTECH"]
        ev = hstech["index_sector_weight_evidence"]
        self.assertIn(ev["basis"], {"post_rebalance_provisional", "post_rebalance_official"})
        self.assertEqual(ev["effective_date"], "2026-12-07")
        self.assertEqual(ev["constituent_count"], 50)
        self.assertIsNotNone(hstech["est_pe"])
        self.assertIsNotNone(hstech["est_pb"])
        self.assertIsNotNone(hstech["base_mispricing_pct"])
        self.assertIsNotNone(hstech["adjusted_mispricing_pct"])
        if ev["basis"] == "post_rebalance_provisional":
            self.assertTrue(ev["provisional"])
            self.assertIn("50股暂行权重", hstech["adjusted_status_zh"])

        etfs_after = {
            row["code"]: row
            for row in hk_valuation._evaluate_35_hk_etfs(
                after_state, indices_after, sectors_by_name, {}
            )
        }
        for code in ("03067", "03033", "513180", "513010", "513260", "513130"):
            with self.subTest(hstech_etf=code):
                row = etfs_after[code]
                self.assertIsNotNone(row["base_mispricing_pct"])
                self.assertIsNotNone(row["adjusted_mispricing_pct"])
                self.assertFalse(row["action_blocked"])
                self.assertTrue(row["new_buy_allowed"])

        # Pre-rebalance date retains published_pre_review_partial basis
        before_state = {"as_of_cst": "2026-12-03T18:00:00+08:00", "quant_metrics": self.hk_result["quant_metrics"]}
        indices_before = {
            row["code"]: row
            for row in hk_valuation._evaluate_5_hk_indices(
                before_state, {}, {}, sectors_by_name, repo_root=REPO_ROOT
            )
        }
        self.assertEqual(
            indices_before["HSTECH"]["index_sector_weight_evidence"]["basis"],
            "published_pre_review_partial",
        )

    # ------------------------------------------------------------------
    # 2. HK Tax, Southbound Eligibility, Cash ETFs, AH Dedup & Sector PE
    # ------------------------------------------------------------------
    def test_hk_tax_domicile_and_southbound_eligibility_fixes(self) -> None:
        stk_map = {row["ticker"]: row for row in self.hk_result["stocks"]}

        # 06160.HK BeiGene: redomiciled to Switzerland AG in 2025, NOT H_20%
        beigene = stk_map["06160.HK"]
        self.assertNotEqual(beigene["tax_domicile"], "H_20%")
        self.assertEqual(beigene["tax_domicile"], "CH_35%")
        self.assertAlmostEqual(beigene["tau_offshore"], 0.65, places=2)
        self.assertTrue(beigene["requires_withholding_check"])

        # 01347.HK Hua Hong Semi: Hong Kong-incorporated, NOT H_20%
        huahong = stk_map["01347.HK"]
        self.assertNotEqual(huahong["tax_domicile"], "H_20%")
        self.assertEqual(huahong["tax_domicile"], "HK_0%")
        self.assertAlmostEqual(huahong["tau_offshore"], 1.00, places=2)

        # 00823.HK Link REIT: NOT Southbound Stock Connect eligible -> w_sb=0.0, tau_sb=None
        link = stk_map["00823.HK"]
        self.assertFalse(link["southbound_eligible"])
        self.assertEqual(link["w_sb"], 0.0)
        self.assertIsNone(link["tau_sb"])
        self.assertIsNone(link["dy_sb_aftertax_pct"])
        self.assertIsNone(link["stock_pe"])
        self.assertEqual(link["valuation_model"], "dpu_vs_hibor_spread")
        self.assertNotIn("HK_SOUTHBOUND_FLOW_TAX_ARB", hk_factor_graph.get_hk_stock_betas("00823.HK", "地产建筑业"))

        # 01378.HK China Hongqiao: 28% red-chip
        hongqiao = stk_map["01378.HK"]
        self.assertEqual(hongqiao["tax_domicile"], "RED_28%")
        self.assertAlmostEqual(hongqiao["tau_sb"], 0.72, places=2)
        self.assertAlmostEqual(hongqiao["tau_offshore"], 0.90, places=2)
        self.assertTrue(hongqiao["requires_withholding_check"])

    def test_hk_cash_mmf_etfs_not_locked_out_by_missing_deviation_pct(self) -> None:
        etf_map = {row["code"]: row for row in self.hk_result["etfs"]}
        for code in ("03053", "03152", "03096"):
            with self.subTest(cash_etf=code):
                row = etf_map[code]
                self.assertEqual(row["asset_class"], "cash_mmf")
                self.assertEqual(row["valuation_basis"], "mmf_carry_and_nav_tracking")
                self.assertIsNotNone(row["carry_yield_pct"])
                self.assertGreater(row["carry_yield_pct"], 0.0)
                self.assertFalse(row["action_blocked"])
                self.assertTrue(row["new_buy_allowed"])
                self.assertIn("现金避风港可用", row["action_status_zh"])

        # Explicitly test synthetic red-light state where deviation_pct is None for all 3 cash ETFs
        red_state = {
            "as_of_cst": "2026-12-07T10:00:00+08:00",
            "quant_metrics": {**self.hk_result["quant_metrics"], "hk_lamp": "red"},
            "gold_locked": True,
            "etf_meta": {c: {"code": c, "deviation_pct": None} for c in ("03053", "03152", "03096")},
        }
        etfs_red = {
            row["code"]: row
            for row in hk_valuation._evaluate_35_hk_etfs(red_state, {}, {}, {})
        }
        for code in ("03053", "03152", "03096"):
            self.assertIsNone(etfs_red[code]["deviation_pct"])
            self.assertFalse(etfs_red[code]["action_blocked"])
            self.assertTrue(etfs_red[code]["new_buy_allowed"])

    def test_ah_parity_no_double_counting_and_liquidity_weighted_sector_pe(self) -> None:
        stk_map = {row["ticker"]: row for row in self.hk_result["stocks"]}
        for tk in ("03750.HK", "02359.HK", "03968.HK", "00883.HK", "00941.HK", "01347.HK"):
            row = stk_map[tk]
            self.assertTrue(row["ah_parity_deduplicated"], tk)
            driver_ids = {d["node_id"] for d in row["top_drivers"]}
            self.assertNotIn("HK_AH_PARITY_MEAN_REVERSION", driver_ids, tk)
        for inv in ("03750.HK", "02359.HK", "03968.HK"):
            self.assertLess(stk_map[inv]["ah_parity_adj_pct"], 0.0)

        # Incomplete entitlement evidence can legitimately leave no eligible
        # PE observations. A fallback must never carry constituent weights.
        for sector in self.hk_result["sectors"]:
            count = sector["valid_pe_count"]
            if count == 0:
                self.assertEqual(sector["sample_guard"], "zero_constituent_benchmark_fallback")
                self.assertEqual(sector["constituent_pe_weights_pct"], {})
            elif count == 1:
                self.assertEqual(sector["sample_guard"], "single_stock_shrunk_to_fair_anchor")
                self.assertEqual(list(sector["constituent_pe_weights_pct"].values()), [100.0])
            elif sector["pe_weighting_method"] == "turnover_20d_liquidity_weighted":
                self.assertIsNone(sector["sample_guard"])
                self.assertEqual(len(sector["constituent_pe_weights_pct"]), count)
                self.assertAlmostEqual(sum(sector["constituent_pe_weights_pct"].values()), 100, delta=0.0051 * count)

        # Test the complete, one-name and no-name branches independently of
        # live evidence. A large first bar outside the 20-day window must drop out.
        names = {
            "00700.HK": ("资讯科技业", 20.0, 100),
            "02382.HK": ("资讯科技业", 10.0, 10),
            "00016.HK": ("地产建筑业", 7.0, 10),
            "00823.HK": ("地产建筑业", None, 99),
        }
        stocks = {tk: {"ticker": tk, "sector_zh": sector, "pe_statutory": pe}
                  for tk, (sector, pe, _) in names.items()}
        series = {f"stk_{tk}": {"bars": [[0, 1, 1, 1, 1, 10**8]] +
                                 [[day, 1, 1, 1, 1, volume] for day in range(1, 21)]}
                  for tk, (_, _, volume) in names.items()}
        sec_map = {row["code"]: row for row in hk_valuation._evaluate_12_hk_sectors(
            {}, {"stocks": stocks}, stocks_hk_klines={"series": series})}
        # Information Technology: Tencent (00700.HK) outweighs Sunny Optical (02382.HK) substantially
        it_sec = sec_map["00011.10"]
        self.assertEqual(it_sec["pe_weighting_method"], "turnover_20d_liquidity_weighted")
        weights = it_sec["constituent_pe_weights_pct"]
        self.assertGreater(weights["00700.HK"], weights["02382.HK"] * 5.0)
        self.assertEqual(weights, {"00700.HK": 90.91, "02382.HK": 9.09})
        self.assertEqual(it_sec["pe"], round(110 / (100 / 20 + 10 / 10), 2))
        self.assertIsNone(it_sec["sample_guard"])

        # Conglomerates (len == 0) and Property (len == 1 PE constituent) small-sample guards
        self.assertEqual(sec_map["00011.11"]["valid_pe_count"], 0)
        self.assertEqual(sec_map["00011.11"]["sample_guard"], "zero_constituent_benchmark_fallback")
        self.assertEqual(sec_map["00011.09"]["valid_pe_count"], 1)
        self.assertEqual(sec_map["00011.09"]["sample_guard"], "single_stock_shrunk_to_fair_anchor")
        fair = sec_map["00011.09"]["fair_pe_anchor"]
        self.assertEqual(sec_map["00011.09"]["pe"], round(1 / (0.5 / 7 + 0.5 / fair), 2))

    # ------------------------------------------------------------------
    # 3. multi_asset_channels.json Dedup, QDII Backfill, Role Layer & Traps
    # ------------------------------------------------------------------
    def test_multi_asset_channels_dedup_role_layer_qdii_backfill_and_warnings(self) -> None:
        channels = self.ma_channels["channels"]
        self.assertEqual(len(channels), 12)

        by_id = {ch["id"]: ch for ch in channels}
        for cid, ch in by_id.items():
            # Legacy category preserved AND role_layer aligned with gir_core.taxonomy
            self.assertTrue(ch.get("category"))
            self.assertTrue(ch.get("category_label"))
            self.assertEqual(ch.get("role_layer"), CHANNEL_ROLE_TIERS[cid])
            self.assertIn(ch["role_layer"], ROLE_TIER_ORDER)

            # Zero duplicate product codes within every channel
            seen_codes: set[str] = set()
            for prod in ch["products"]:
                raw_code = str(prod["code"]).strip()
                tokens = re.findall(r"\b\d{5,6}\b", raw_code) or [raw_code.upper()]
                for tok in tokens:
                    self.assertNotIn(tok, seen_codes, f"Duplicate product code {tok!r} in channel {cid}")
                    seen_codes.add(tok)

        # Verify specific deduplicated channels have single consolidated entries with non-empty metrics
        rr_prods = by_id["reverse_repo"]["products"]
        mmf_rows = [p for p in rr_prods if "511880" in p["code"] or "511990" in p["code"]]
        self.assertEqual(len(mmf_rows), 1)
        self.assertTrue(mmf_rows[0].get("metric"))
        self.assertTrue(mmf_rows[0].get("note"))

        comm_prods = by_id["commodity_etfs"]["products"]
        silver_rows = [p for p in comm_prods if "161226" in p["code"]]
        self.assertEqual(len(silver_rows), 1)
        self.assertTrue(silver_rows[0].get("metric"))

        # Bank retail SGE proxy shutdown (2026-07-24) & 纸黄金 + IRS Section 1446(f) PTP warning
        gold_note = str(self.ma_channels.get("gold_mutex_note") or "")
        self.assertTrue(gold_note.strip())
        # The public view combines the signed daily commentary with standing tax rules.
        view = fund_observations.channels_view(self.ma_channels, self.etf_universe["etfs"], {},
                                               self.ma_channels["as_of_date"])
        commodity = next(ch for ch in view["channels"] if ch["id"] == "commodity_etfs")
        self.assertTrue(set(by_id["commodity_etfs"]["rules_and_redlines"]) <= set(commodity["rules_and_redlines"]))
        self.assertEqual(fund_observations.commodity_channel_disclosures(commodity), commodity)
        comm_rules = "\n".join(commodity["rules_and_redlines"])
        self.assertIn("2026-07-24", gold_note + "\n" + comm_rules)
        self.assertIn("纸黄金", gold_note + "\n" + comm_rules)
        self.assertIn("2026-07-24", comm_rules)
        self.assertIn("纸黄金", comm_rules)
        self.assertIn("1446(f)", comm_rules)
        self.assertIn("10%", comm_rules)
        self.assertIn("PTP", comm_rules)

        # QDII channel comparison schema & notes remain intact without pinning volatile live premium counts
        qcc = self.ma_channels["qdii_channel_comparison"]
        self.assertEqual(len(qcc), 17)
        for row in qcc:
            self.assertTrue(row.get("on_exchange_premium_note"))
            prem = row.get("on_exchange_premium_pct")
            if prem is not None:
                self.assertIsInstance(prem, (int, float))

    # ------------------------------------------------------------------
    # 4. etf_universe.json & patch_state_dbs Schema Validation
    # ------------------------------------------------------------------
    def test_etf_universe_schema_lookthrough_ter_and_invariants(self) -> None:
        for opt_key in ("underlying_fee_pct", "lookthrough_ter_pct", "structural_role", "risk_flags", "nav_tier"):
            self.assertIn(opt_key, psd.ETF_ALLOWED_KEYS)

        gold_locked = (
            str(self.gold_snapshot.get("tier_code", "")).strip() == "Tier 0"
            or self.gold_snapshot.get("new_buy_allowed") is False
        )
        g_auth = psd._gold_dual_track_authorization(
            self.gold_snapshot,
            edition=self.market_state["edition_id"],
            cutoff=self.market_state["as_of_cst"],
            root=REPO_ROOT,
        )
        gold_left_cap = float(g_auth.get("left_cap_pct") or 0.0)
        allow_left_a = bool(
            g_auth.get("mode") == "left_base_only"
            and g_auth.get("left_authorized") is True
            and g_auth.get("hard_halted") is False
            and 0.0 < gold_left_cap <= 7.0 + 1e-6
        )
        errs = psd._validate_merged_equity_dbs(
            self.ma_channels,
            self.etf_universe,
            self.deep_dossiers,
            edition_id=self.market_state["edition_id"],
            gold_tier0_active=gold_locked,
            expected_pool=len(self.deep_dossiers["dossiers"]),
            market_state=self.market_state,
            allow_gold_left_track_a=allow_left_a,
            gold_left_cap_pct=gold_left_cap,
        )
        self.assertEqual(errs, [], f"Forensic DB validation errors: {errs}")

        etfs = self.etf_universe["etfs"]
        by_code = {e["code"]: e for e in etfs}
        self.assertEqual(len(by_code), len(etfs))  # 0 duplicate codes

        for e in etfs:
            self.assertEqual(e["asset_class"] == "gold", e["gold_locked"] is True, e["code"])

        # 161226 upgraded to high_risk
        self.assertEqual(by_code["161226"]["premium_status"], "high_risk")
        self.assertEqual(by_code["161226"]["action_role"], "高危回避")

        # Look-through TERs on cross-listed/feeder/LOF ETFs
        expected_lt = {
            "513130": (1.04, 1.29),
            "164824": (0.55, 1.95),
            "513310": (0.0, 1.03),
            "520830": (1.17, 1.77),
            "520580": (1.18, 1.68),
            "159687": (0.80, 1.05),
            "513800": (0.09, 0.34),
            "159561": (0.0, 0.60),
            "513520": (0.14, 0.39),
        }
        for code, (und, lt) in expected_lt.items():
            with self.subTest(etf_code=code):
                self.assertAlmostEqual(by_code[code]["underlying_fee_pct"], und, places=2)
                self.assertAlmostEqual(by_code[code]["lookthrough_ter_pct"], lt, places=2)

    def test_hk_dividend_tax_ssot_and_convergence_guards(self) -> None:
        # 1. Canonical resolve_hk_dividend_tax across all 4 domiciles & southbound eligibility
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("HK_0%"), (0.80, 1.00, False))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("HK_0%", div_tax_cut=True), (1.00, 1.00, False))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("H_20%"), (0.80, 0.90, False))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("H_20%", div_tax_cut=True), (0.90, 0.90, False))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("RED_28%"), (0.72, 0.90, True))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("RED_28%", div_tax_cut=True), (0.90, 0.90, True))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("CH_35%"), (0.65, 0.65, True))
        self.assertEqual(hk_factor_graph.resolve_hk_dividend_tax("CH_35%", div_tax_cut=True), (0.65, 0.65, True))
        self.assertEqual(
            hk_factor_graph.resolve_hk_dividend_tax("HK_0%", southbound_eligible=False),
            (None, 1.00, False),
        )

        # hk_fundamentals offline records stay 100% in sync with hk_factor_graph SSOT
        hk_fund = hk_fundamentals.load_hk_fundamentals_offline(REPO_ROOT)["stocks"]
        self.assertIsNone(hk_fund["00823.HK"]["tau_sb"])
        self.assertEqual(hk_fund["00823.HK"]["w_sb"], 0.0)
        self.assertIsNone(hk_fund["00823.HK"]["dy_sb_aftertax_pct"])
        self.assertEqual(hk_fund["06160.HK"]["tax_domicile"], "CH_35%")
        self.assertAlmostEqual(hk_fund["06160.HK"]["tau_sb"], 0.65, places=2)
        self.assertAlmostEqual(hk_fund["06160.HK"]["tau_offshore"], 0.65, places=2)
        self.assertTrue(hk_fund["06160.HK"]["requires_withholding_check"])

        # 2. _load_hstech_weights respects isolated repo_root (never silently leaks DEFAULT_REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(hk_valuation._load_hstech_weights(Path(tmp)))
        self.assertIsNotNone(hk_valuation._load_hstech_weights(None))

        # 3. Cash MMFs fail closed when HIBOR / SOFR is missing or 0.0% (no falsy 3.27441 / 3.98 fallback!)
        for qm_case in ({}, {"hibor_1m_pct": 0.0, "sofr_pct": 0.0}):
            with self.subTest(qm_case=qm_case):
                state_fc = {
                    "as_of_cst": "2026-12-07T10:00:00+08:00",
                    "quant_metrics": qm_case,
                    "gold_locked": False,
                }
                etfs_fc = {r["code"]: r for r in hk_valuation._evaluate_35_hk_etfs(state_fc, {}, {}, {})}
                for code in ("03053", "03152", "03096"):
                    row = etfs_fc[code]
                    self.assertTrue(row["action_blocked"], code)
                    self.assertFalse(row["new_buy_allowed"], code)
                    self.assertIn("货币市场净息待核", row["action_status_zh"])
                    if not qm_case:
                        self.assertIsNone(row["carry_yield_pct"])
                    else:
                        self.assertLess(row["carry_yield_pct"], 0.0)

        # 4. Sector PE liquidity weighting imputes missing turnover with sector median (never 1.0 HKD)
        #    and sets used_turnover_weights strictly from included pe_entries!
        def _bars(price: float, vol: float) -> list[list]:
            return [[f"2026-11-{d:02d}", price, price, price, price, vol] for d in range(1, 21)]

        synth_stocks = {
            "00700.HK": {"ticker": "00700.HK", "sector_zh": "资讯科技业", "pe_statutory": 20.0, "pb_est": 4.0, "dy_gross_pct": 1.0},
            "02382.HK": {"ticker": "02382.HK", "sector_zh": "资讯科技业", "pe_statutory": 10.0, "pb_est": 2.0, "dy_gross_pct": 1.0},
            "00992.HK": {"ticker": "00992.HK", "sector_zh": "资讯科技业", "pe_statutory": 15.0, "pb_est": 3.0, "dy_gross_pct": 2.0},
        }
        # 00700 has 4e8 HKD turnover, 02382 has 1e8 HKD turnover, 00992 has missing K-lines -> imputed to median 2.5e8 (NOT 1.0!)
        synth_kl = {
            "series": {
                "stk_00700.HK": {"bars": _bars(400.0, 1_000_000)},
                "stk_02382.HK": {"bars": _bars(50.0, 2_000_000)},
            }
        }
        secs = {
            r["code"]: r
            for r in hk_valuation._evaluate_12_hk_sectors(
                {"quant_metrics": {}},
                {"stocks": synth_stocks, "sectors": {}},
                stocks_hk_klines=synth_kl,
            )
        }
        w_it = secs["00011.10"]["constituent_pe_weights_pct"]
        self.assertEqual(secs["00011.10"]["pe_weighting_method"], "turnover_20d_liquidity_weighted")
        # 00992 weight = 2.5e8 / (4e8 + 1e8 + 2.5e8) = 33.33% (NOT ~0.00% from 1.0 HKD!)
        self.assertAlmostEqual(w_it["00992.HK"], 33.33, places=1)

        # If ONLY an excluded (loss-making/distorted) member has K-lines while PE members have none,
        # used_turnover_weights MUST stay False -> equal_weight_fallback_no_klines!
        synth_stocks_no_pe_kl = {
            "00700.HK": {"ticker": "00700.HK", "sector_zh": "资讯科技业", "pe_statutory": 20.0},
            "02382.HK": {"ticker": "02382.HK", "sector_zh": "资讯科技业", "pe_statutory": 10.0},
            "09999.HK": {"ticker": "09999.HK", "sector_zh": "资讯科技业", "pe_statutory": None},
        }
        synth_kl_excluded_only = {"series": {"stk_09999.HK": {"bars": _bars(100.0, 1_000_000)}}}
        secs_excl = {
            r["code"]: r
            for r in hk_valuation._evaluate_12_hk_sectors(
                {"quant_metrics": {}},
                {"stocks": synth_stocks_no_pe_kl, "sectors": {}},
                stocks_hk_klines=synth_kl_excluded_only,
            )
        }
        self.assertEqual(secs_excl["00011.10"]["pe_weighting_method"], "equal_weight_fallback_no_klines")


if __name__ == "__main__":
    unittest.main()

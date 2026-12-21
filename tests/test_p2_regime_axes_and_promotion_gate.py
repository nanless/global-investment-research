"""Phase P2 Convergence Tests:
  1. 5 Global Orthogonal Regime Axes (`scripts/models_v2/regime_axes.py`) — deduplicated providers,
     strict `allow_disk_reads=False` replay isolation & shared `build_track_governance_block`.
  2. Hardened 6-Gate Promotion Gate (`scripts/models_v2/promotion_gate.py`).
  3. Zero-5d-Fake-Alpha Clamp (A-share/US/HK/Global Satellites), Zero Double-HLN / `erfc`,
     US raw `constituent_median_multiple` vs `shrunk_sector_multiple`, Replay Isolation,
     Zero `IN_DOMESTIC_SIP=0.45` hardcode, FX dedup, and `global_all_assets` Governance Surfacing.
"""

from __future__ import annotations

from datetime import date, timedelta
import inspect
import json
import tempfile
import math
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from scripts import publish_site
from scripts.models_v2 import (
    ashare_valuation,
    commodity_valuation,
    fixed_income_valuation,
    fx_accounting,
    global_all_assets,
    global_satellite_factors as gsf,
    global_satellite_valuation as gsv,
    hk_valuation,
    promotion_evidence as pe,
    promotion_gate as pg,
    regime_axes as ra,
    us_valuation,
)
from scripts.providers import cboe, fred, l1_official_pack

REPO_ROOT = Path(__file__).resolve().parent.parent


def _passing_promotion_candidate() -> dict:
    """Build a genuinely valid multi-year synthetic candidate passing all 6 anti-Goodhart gates.

    Uses `horizon=5`, `n_eval=2520` -> `n_eff=504`, `dsr_n_obs=504 <= n_eff`, explicit
    `pit_timestamp_ok=True`, `skill_positive=True`, and valid `family_p_values` consistent
    with `bh_q >= dm_p * m_family`.
    """
    n_eval = 2520
    h = 5
    n_blocks = n_eval // h  # 504 independent non-overlapping 5d blocks
    loss_bench = [1.00 + 0.05 * math.sin(i * 0.7) for i in range(n_eval)]
    loss_model = [0.72 + 0.04 * math.sin(i * 0.7) for i in range(n_eval)]
    # Uniform non-overlapping PIT values (504 quantiles spread cleanly across (0, 1))
    pit_u: list[float] = []
    for block in range(n_blocks):
        u_val = (block + 0.5) / float(n_blocks)
        pit_u.extend([u_val] * h)
    return {
        # Gate 1: PIT & Canary
        "pit_timestamp_ok": True,
        "pit_violations": 0,
        "pit_timestamps": [("2026-01-01T08:00:00+08:00", "2026-01-01T15:00:00+08:00")],
        "canary_full_series": [0.12, -0.34, 0.56, 0.78, -0.22],
        "canary_truncated_series": [0.12, -0.34, 0.56],
        "maturity_queue_enforced": True,
        "maturity_violations": 0,
        # Gate 2: Effective sample & regimes (N_eff = 504 >= 20)
        "horizon": h,
        "n_eval": n_eval,
        "realized_vol_60d": [11.0, 14.5, 22.8, 16.0],  # 22.8 / 11.0 = 2.07x >= 1.8x
        "max_drawdown_pct": 14.2,
        "rate_shock_bp": 85.0,
        "vol_regimes_covered": 2,
        # Gate 3: Calibration & scoring
        "alpha": 0.20,
        "coverage": 0.805,
        "pit_u_values": pit_u,
        "crps_skill": 0.14,
        # Gate 4: Skill & multiple testing (HH+HLN+t, BH-FDR, DSR with dsr_n_obs <= n_eff)
        "loss_model": loss_model,
        "loss_bench": loss_bench,
        "skill_positive": True,
        "family_p_values": [0.0001, 0.015, 0.040, 0.350, 0.620],
        "family_target_index": 0,
        "m_family": 5,
        "is_economic_signal": True,
        "sharpe_ratio": 2.30,
        "dsr_n_obs": n_blocks,
        "m_trials": 5,
        "return_skewness": 0.0,
        "return_kurtosis": 3.0,
        # Gate 5: Net economic feasibility (1x & 2x slippage)
        "market_type": "a_etf",
        "gross_ann_return_pct": 14.5,
        "ann_vol_pct": 12.0,
        "ann_turnover": 2.0,
        "benchmark_sharpe": 0.60,
        "benchmark_ann_return_pct": 7.2,
        # Gate 6: Perturbation & stress stability
        "perturbation_scores": {"0.8x": 0.85, "1.0x": 1.00, "1.2x": 0.90},
        "stress_mdd_pct": -14.0,
        "benchmark_stress_mdd_pct": -18.5,
    }


class PhaseP2RegimeAxesTests(unittest.TestCase):
    def test_module_lean_loc_and_zero_banned_fake_constants(self) -> None:
        src_path = REPO_ROOT / "scripts/models_v2/regime_axes.py"
        lines = src_path.read_text(encoding="utf-8").splitlines()
        self.assertLess(len(lines), 800, f"regime_axes.py must stay <800 LOC, got {len(lines)}")
        # Empty input must produce ZERO fake numbers (0% coverage, all None!)
        empty = ra.compute_global_regime_axes({})
        self.assertEqual(empty["axis_count"], 5)
        self.assertEqual(empty["data_coverage_pct"], 0.0)
        self.assertEqual(empty["available_indicator_count"], 0)
        self.assertEqual(empty["direction_mode"], "vol_only")
        self.assertFalse(empty["promoted"])
        for aid, ax in empty["axes"].items():
            self.assertIsNone(ax["axis_score"], aid)
            self.assertEqual(ax["data_coverage_pct"], 0.0, aid)
            for ind in ax["indicators"]:
                self.assertFalse(ind["available"], ind["id"])
                self.assertIsNone(ind["value"], ind["id"])
                self.assertIsNone(ind["z_score"], ind["id"])

    def test_canonical_provider_dedup_big12_margin_spdr11_and_fed_net_liq(self) -> None:
        # 1. Unified National Team Big-12 ETFs — exact canonical object from l1_official_pack (zero ticker drift!)
        self.assertIs(ra.NATIONAL_TEAM_BIG12_ETFS, l1_official_pack.NATIONAL_TEAM_BIG12_ETFS)
        self.assertEqual(set(ra.NATIONAL_TEAM_BIG12_ETFS.keys()), set(l1_official_pack.NATIONAL_TEAM_BIG12_ETFS.keys()))
        self.assertEqual(len(ra.NATIONAL_TEAM_BIG12_ETFS), 12)
        src_ra = (REPO_ROOT / "scripts/models_v2/regime_axes.py").read_text(encoding="utf-8")
        self.assertNotIn("563300", src_ra)
        self.assertNotIn("510510", src_ra)

        # 2. SPDR-11 codes & realized correlation strictly delegate to providers.cboe
        self.assertEqual(ra.SPDR_11_CODES, cboe.SPDR_11_SECTORS)
        bars_by_code = {}
        for idx, code in enumerate(cboe.SPDR_11_SECTORS):
            px = 100.0
            rows = []
            for d in range(25):
                day = f"2026-10-{d + 1:02d}"
                px *= math.exp(0.008 * math.sin(d * 0.5) + 0.002 * math.cos((d + idx) * 0.7))
                rows.append([day, px, px, px, px])
            bars_by_code[f"etf_{code}"] = {"bars": rows}
        with patch.object(ra, "compute_spdr11_realized_correlation", wraps=cboe.compute_spdr11_realized_correlation) as spy_corr:
            corr_val = ra.compute_spdr_11_realized_corr(bars_by_code, window=20)
            self.assertEqual(spy_corr.call_count, 1)
            self.assertIsNotNone(corr_val)
            self.assertTrue(-1.0 <= corr_val <= 1.0)

        # 3. Fed Net Liquidity strictly delegates to providers.fred.compute_fed_net_liquidity
        with patch.object(ra, "compute_fed_net_liquidity", wraps=fred.compute_fed_net_liquidity) as spy_fed:
            out = ra.compute_global_regime_axes({
                "fed_total_assets_usd_b": 6700.0,
                "tga_usd_b": 900.0,
                "on_rrp_usd_m": 1000.0,
            })
            self.assertEqual(spy_fed.call_count, 1)
            liq_ind = next(i for i in out["axes"]["global_usd_liquidity"]["indicators"] if i["id"] == "fed_net_liquidity")
            self.assertAlmostEqual(liq_ind["value"], 5799.0, places=3)

        # 4. Margin turnover regime aligned strictly to l1_official_pack (cold <8%, normal 8-10%, hot 10-11%, overheat >11%)
        for pct, exp_reg, sign_check in (
            (7.2, "cold", lambda z: z < 0.0),
            (9.0, "normal", lambda z: z > 0.0),
            (10.5, "hot", lambda z: z > 0.0),
            (12.0, "overheat", lambda z: z < 0.0),
        ):
            r = ra.compute_global_regime_axes({"margin_buy_pct_turnover": pct})
            ind = next(i for i in r["axes"]["china_credit_policy"]["indicators"] if i["id"] == "cn_margin_concave")
            self.assertEqual(ind["margin_regime"], exp_reg, pct)
            self.assertTrue(sign_check(ind["z_score"]), f"pct={pct}, z={ind['z_score']}")

    def test_allow_disk_reads_false_zero_replay_leakage_and_shared_governance_helper(self) -> None:
        # When allow_disk_reads=False on live REPO_ROOT with omitted dicts, ZERO disk files are read!
        isolated = ra.build_regime_axes_from_repo(REPO_ROOT, allow_disk_reads=False)
        self.assertEqual(isolated["available_indicator_count"], 0)
        self.assertEqual(isolated["data_coverage_pct"], 0.0)
        self.assertIsNone(isolated["edition_id"])
        self.assertIsNone(isolated["as_of_cst"])

        # Passing only explicit synthetic market_state + gold_snapshot still reads zero kline shards or inventory!
        partial_iso = ra.build_regime_axes_from_repo(
            REPO_ROOT,
            market_state={"edition_id": "2026-12-03_1800", "as_of_cst": "2026-12-03T18:00:00+08:00"},
            gold_snapshot={"vix_close": 21.0},
            allow_disk_reads=False,
        )
        ax4 = {i["id"]: i for i in partial_iso["axes"]["cross_asset_vol_stress"]["indicators"]}
        self.assertTrue(ax4["vix_term_structure"]["available"])
        self.assertFalse(ax4["spdr_11_realized_corr_20d"]["available"])
        self.assertFalse(ax4["spx_tlt_fire_regime_corr_120d"]["available"])

        # Shared helper build_track_governance_block returns consistent promotion + regime_axes_summary
        gov_unpromoted = ra.build_track_governance_block(
            {"n_obs": 60, "horizon": 20, "cov80_factor_adjusted_pct": 80.0, "crps_skill_vs_price_pct": -1.2},
            isolated,
            market_type="a_etf",
        )
        self.assertFalse(gov_unpromoted["promotion_gate_status"]["promoted"])
        self.assertEqual(gov_unpromoted["regime_axes_summary"]["direction_mode"], "vol_only")
        self.assertEqual(
            gov_unpromoted["regime_axes_summary"]["promotion_tier"],
            gov_unpromoted["promotion_gate_status"]["tier"],
        )

        gov_promoted = ra.build_track_governance_block(_passing_promotion_candidate(), isolated)
        self.assertTrue(gov_promoted["promotion_gate_status"]["promoted"])
        self.assertEqual(gov_promoted["regime_axes_summary"]["direction_mode"], "promoted_directional")
        self.assertEqual(gov_promoted["regime_axes_summary"]["promotion_tier"], "reader_promoted")

    def test_all_5_axes_partial_missing_data_btc_compliance_and_concave_margin(self) -> None:
        partial_inputs = {
            # Axis 1: Fed net liq + BTC only (SOFR/DXY intentionally missing!)
            "fed_total_assets_usd_b": 6700.0,
            "tga_usd_b": 900.0,
            "on_rrp_usd_m": 1000.0,  # => net_liq = 5799.0
            "btc_20d_return_pct": -12.0,
            # Axis 2: Overheated margin + PBOC only (curve/big12/cffex missing!)
            "pboc_omo_net_100m": -1500.0,
            "margin_buy_pct_turnover": 12.0,  # >11.0% overheat -> must be NEGATIVE!
            # Axis 3: DFII10 + TTF only
            "dfii10_pit_pctile": 95.0,
            "ttf_gas_eur": 83.0,
            # Axis 4: VIX + Fire-regime SPX<->TLT + JPY carry unwind
            "vix_close": 28.0,
            "spx_tlt_corr_120d": 0.35,
            "usdjpy_3d_pct": -2.4,
            # Axis 5: Semi pulse + HK Southbound
            "sox_20d_pct": 10.0,
            "twii_20d_pct": 6.0,
            "hk_southbound_daily_hkd_b": 8.5,
        }
        res = ra.compute_global_regime_axes(partial_inputs)
        self.assertEqual(
            set(res["axes"].keys()),
            {
                "global_usd_liquidity",
                "china_credit_policy",
                "inflation_real_rates",
                "cross_asset_vol_stress",
                "global_growth_capex_supply",
            },
        )
        # Missing indicators are excluded and lower coverage cleanly
        self.assertEqual(res["axes"]["global_usd_liquidity"]["data_coverage_pct"], 50.0)
        self.assertEqual(res["axes"]["china_credit_policy"]["data_coverage_pct"], 40.0)
        self.assertLess(res["data_coverage_pct"], 100.0)
        self.assertGreater(res["data_coverage_pct"], 30.0)

        # BTC read-only 0% allocation compliance per 银发〔2026〕42号
        btc_ind = next(i for i in res["axes"]["global_usd_liquidity"]["indicators"] if i["id"] == "btc_liquidity_thermometer")
        self.assertTrue(btc_ind["read_only"])
        self.assertEqual(btc_ind["allocation_pct"], 0.0)
        self.assertIn("银发〔2026〕42号", btc_ind["compliance_notice"])

        # Concave margin check: healthy (8.5%) > 0 while overheated (12.0%) < 0!
        healthy = ra.compute_global_regime_axes({"margin_buy_pct_turnover": 8.5})
        hot_ind = next(i for i in res["axes"]["china_credit_policy"]["indicators"] if i["id"] == "cn_margin_concave")
        ok_ind = next(i for i in healthy["axes"]["china_credit_policy"]["indicators"] if i["id"] == "cn_margin_concave")
        self.assertGreater(ok_ind["z_score"], 0.0)
        self.assertLess(hot_ind["z_score"], 0.0)

        # Default direction_mode = "vol_only"; unlocks ONLY with promoted=True!
        self.assertEqual(res["direction_mode"], "vol_only")
        promo_pass = pg.evaluate_promotion_gate(_passing_promotion_candidate())
        self.assertTrue(promo_pass["promoted"], promo_pass["failed_gates"])
        res_promoted = ra.compute_global_regime_axes(partial_inputs, promotion_result=promo_pass)
        self.assertEqual(res_promoted["direction_mode"], "promoted_directional")
        self.assertTrue(res_promoted["promoted"])

    def test_cutoff_fixing_and_yield_curve_ignore_future_tails(self):
        from datetime import date, timedelta
        start = date(2026, 11, 15)
        bars = [[(start + timedelta(days=i)).isoformat(),100,100,100,100] for i in range(31)]
        doc = {"edition_id":"2026-12-15_1800", "generated_at_cst":"2026-12-15T19:19:47+08:00",
               "series":{"fx_DXY":{"bars":bars}, "fx_USDJPY":{"bars":bars}}}
        rates = {"us2y_pct":4.1,"us2y_observation_date":"2026-12-11",
                 "us10y_pct":4.5,"us10y_observation_date":"2026-12-14"}
        state = {"edition_id":"2026-12-15_1800", "as_of_cst":"2026-12-15T19:10:00+08:00",
                 "rates_bonds_core":{"us_rates":rates}}
        def compute():
            return ra.build_regime_axes_from_repo(REPO_ROOT, market_state=state, gold_snapshot={},
                                                  core_klines=doc, allow_disk_reads=False)
        before = compute()
        bars[-1][4] = 1000
        self.assertEqual(before, compute())
        by_id = {i["id"]:i for axis in before["axes"].values() for i in axis["indicators"]}
        self.assertIsNone(by_id["usdjpy_3d_carry_unwind"]["value"])
        self.assertIsNone(by_id["us_2s10s_slope"]["value"])
        rates["us2y_observation_date"] = "2026-12-14"
        self.assertEqual(compute()["us_2s10s_observation_date"], "2026-12-14")

    def test_repo_live_regime_axes_real_data_coverage(self) -> None:
        live = ra.build_regime_axes_from_repo(REPO_ROOT)
        self.assertEqual(live["axis_count"], 5)
        self.assertEqual(live["direction_mode"], "vol_only")
        self.assertGreater(live["data_coverage_pct"], 70.0)
        # Real 11-SPDR 20d realized correlation & 120d SPX<->TLT Fire-regime correlation computed from shards
        ax4 = {i["id"]: i for i in live["axes"]["cross_asset_vol_stress"]["indicators"]}
        self.assertTrue(ax4["spdr_11_realized_corr_20d"]["available"])
        self.assertTrue(-1.0 <= ax4["spdr_11_realized_corr_20d"]["value"] <= 1.0)
        self.assertTrue(ax4["spx_tlt_fire_regime_corr_120d"]["available"])
        self.assertTrue(-1.0 <= ax4["spx_tlt_fire_regime_corr_120d"]["value"] <= 1.0)


class PhaseP2PromotionGateTests(unittest.TestCase):
    def test_all_6_gates_pass_promotes_to_reader_promoted(self) -> None:
        res = pg.evaluate_promotion_gate(_passing_promotion_candidate())
        self.assertTrue(res["promoted"], res["failed_gates"])
        self.assertEqual(res["tier"], "reader_promoted")
        self.assertEqual(res["direction_mode"], "promoted_directional")
        self.assertEqual(res["failed_gates"], [])
        for gname, gres in res["gates"].items():
            self.assertTrue(gres["passed"], f"{gname} failed: {gres['reasons']}")

    def test_gate1_pit_canary_rejects_lookahead_leak(self) -> None:
        cand = _passing_promotion_candidate()
        cand["canary_truncated_series"] = [0.12, -0.34, 0.561]  # 0.001 leak!
        res = pg.evaluate_promotion_gate(cand)
        self.assertFalse(res["gates"]["G1_pit_canary"]["passed"])
        self.assertFalse(res["promoted"])
        self.assertEqual(res["tier"], "shadow_suppressed")
        self.assertIn("G1_pit_canary", res["failed_gates"])

        # Also fails on t_pub > t_decision timestamp violation
        cand_ts = _passing_promotion_candidate()
        cand_ts["pit_timestamps"] = [("2026-01-02T09:00:00+08:00", "2026-01-01T15:00:00+08:00")]
        self.assertFalse(pg.gate1_pit_canary(cand_ts)["passed"])

        # Also fails if t+h maturity queue is disabled
        cand_mq = _passing_promotion_candidate()
        cand_mq["maturity_queue_enforced"] = False
        self.assertFalse(pg.gate1_pit_canary(cand_mq)["passed"])

    def test_gate1_explicit_failure_is_not_lost_in_short_form(self):
        short = {"n_obs":1000, "pit_timestamp_ok":False, "pit_violations":3,
                 "truncation_canary_max_abs_diff":1.0, "maturity_queue_enforced":False}
        diag = ra.build_track_governance_block(short, allow_disk_reads=False)["promotion_gate_status"]
        first = diag["gates"]["G1_pit_canary"]
        self.assertFalse(first["passed"])
        self.assertEqual(first["pit_violations"], 3)
        self.assertEqual(first["truncation_canary_max_abs_diff"], 1.0)
        self.assertFalse(first["maturity_queue_enforced"])
        for pub in ("2026-01-01T07:50:00+00:00", "2026-01-01T15:50:00+08:00",
                    "2026-01-01T07:00:01+00:00", "2026-01-01", "bad"):
            cand = _passing_promotion_candidate()
            cand["pit_timestamps"] = [[pub, "2026-01-01T15:00:00+08:00"]]
            self.assertFalse(pg.evaluate_promotion_gate(cand)["promoted"], pub)
        cand["pit_timestamps"] = [["2026-01-01T07:00:00Z","2026-01-01T15:00:00+08:00"]]
        self.assertTrue(pg.gate1_pit_canary(cand)["passed"])

    def test_inconsistent_losses_or_unknown_cost_channel_never_promote(self):
        for change in ({"market_type":"hk_southboud"},{"ann_turnover":None},{"benchmark_sharpe":None},
                       {"benchmark_ann_return_pct":None},{"loss_model":[1.0]*60},
                       {"pit_u_values":[.5]*100}):
            self.assertFalse(pg.evaluate_promotion_gate(_passing_promotion_candidate() | change)["promoted"])
        report = _passing_promotion_candidate()
        for key in ("loss_model", "loss_bench"):
            report[key] = report[key][:60]
        self.assertFalse(pg.evaluate_promotion_gate(report)["gates"]["G4_skill_and_multiple_testing"]["passed"])

    def test_six_edition_bound_reports_are_recomputed(self):
        edition = "2026-12-15_1800"
        tracks = {name: pg.evaluate_promotion_gate({"edition_id":edition, "track_id":name})
                  for name in pg.TRACK_IDS}
        self.assertEqual(len(pg.audit_track_reports(tracks, edition)), 6)
        with self.assertRaises(ValueError):
            pg.audit_track_reports(tracks, edition + "_r2")
        with self.assertRaises(ValueError):
            pg.audit_track_reports(dict(list(tracks.items())[:5]), edition)
        tracks["a_share"]["gates"]["G1_pit_canary"]["passed"] = True
        with self.assertRaises(ValueError):
            pg.audit_track_reports(tracks, edition)

    def test_gate2_effective_sample_and_regimes_thresholds(self) -> None:
        # N_eff = floor(40 / 5) = 8 < 12 => hard shadow suppress!
        cand_8 = _passing_promotion_candidate()
        cand_8["n_eval"] = 40
        cand_8["horizon"] = 5
        cand_8["dsr_n_obs"] = 8
        cand_8["loss_model"] = cand_8["loss_model"][:40]
        cand_8["loss_bench"] = cand_8["loss_bench"][:40]
        cand_8["pit_u_values"] = cand_8["pit_u_values"][:40]
        g2_8 = pg.gate2_effective_sample_and_regimes(cand_8)
        self.assertFalse(g2_8["passed"])
        self.assertEqual(g2_8["n_eff"], 8)
        self.assertEqual(g2_8["sample_tier"], "shadow_accumulating")
        full_8 = pg.evaluate_promotion_gate(cand_8)
        self.assertEqual(full_8["tier"], "shadow_suppressed")

        # N_eff = 15 (12..19) => lab_exploratory_only!
        cand_15 = _passing_promotion_candidate()
        cand_15["n_eval"] = 75
        cand_15["horizon"] = 5
        cand_15["dsr_n_obs"] = 15
        cand_15["loss_model"] = cand_15["loss_model"][:75]
        cand_15["loss_bench"] = cand_15["loss_bench"][:75]
        cand_15["pit_u_values"] = cand_15["pit_u_values"][:75]
        g2_15 = pg.gate2_effective_sample_and_regimes(cand_15)
        self.assertFalse(g2_15["passed"])
        self.assertEqual(g2_15["sample_tier"], "lab_exploratory_only")
        full_15 = pg.evaluate_promotion_gate(cand_15)
        self.assertEqual(full_15["tier"], "lab_exploratory")

        # Insufficient volatility regime spread (<1.8x) fails G2 even with N_eff >= 20
        cand_flat = _passing_promotion_candidate()
        cand_flat["realized_vol_60d"] = [14.0, 15.0, 16.5]
        self.assertFalse(pg.gate2_effective_sample_and_regimes(cand_flat)["passed"])

    def test_gate3_calibration_and_scoring_fails_bad_coverage_and_ks(self) -> None:
        cand_cov = _passing_promotion_candidate()
        cand_cov["coverage"] = 0.52  # Severe under-coverage vs 0.80 nominal!
        g3_cov = pg.gate3_calibration_and_scoring(cand_cov)
        self.assertFalse(g3_cov["passed"])

        # Bad PIT KS uniformity (all values clustered at 0.90)
        cand_ks = _passing_promotion_candidate()
        cand_ks["pit_u_values"] = [0.90] * 120
        self.assertFalse(pg.gate3_calibration_and_scoring(cand_ks)["passed"])

        # Negative CRPS & high Murphy reliability (>0.025) fails
        cand_score = _passing_promotion_candidate()
        cand_score["crps_skill"] = -0.05
        cand_score["brier_skill_score"] = 0.02
        cand_score["murphy_reliability"] = 0.045
        self.assertFalse(pg.gate3_calibration_and_scoring(cand_score)["passed"])

    def test_gate4_p_hacked_sharpe_3_2_with_480_trials_fails_dsr(self) -> None:
        # High M_trials=480 p-hacked Sharpe 3.2 on 1-year daily sample MUST FAIL DSR < 0.95!
        dsr_hacked = pg.deflated_sharpe_ratio(3.2, n_obs=252, m_trials=480)
        self.assertLess(dsr_hacked["dsr"], 0.95)
        self.assertFalse(dsr_hacked["passed"])

        cand = _passing_promotion_candidate()
        cand["sharpe_ratio"] = 3.2
        cand["dsr_n_obs"] = 252
        cand["m_trials"] = 480
        g4 = pg.gate4_skill_and_multiple_testing(cand)
        self.assertFalse(g4["passed"])
        self.assertFalse(g4["dsr_detail"]["passed"])

        # BH-FDR failure when p=0.04 across 20 un-rejected hypotheses (q = 0.80 > 0.10)
        cand_fdr = _passing_promotion_candidate()
        cand_fdr["family_p_values"] = [0.04] + [0.60] * 19
        cand_fdr["family_target_index"] = 0
        cand_fdr["m_family"] = 20
        g4_fdr = pg.gate4_skill_and_multiple_testing(cand_fdr)
        self.assertFalse(g4_fdr["passed"])
        self.assertGreater(g4_fdr["bh_q_value"], 0.10)

        # Clark-West nested test with realistic non-degenerate errors
        cw = pg.clark_west_test(
            e_bench=[(0.05 + 0.012 * math.sin(i * 0.6)) * ((-1) ** i) for i in range(80)],
            e_model=[(0.02 + 0.008 * math.cos(i * 0.5)) * ((-1) ** i) for i in range(80)],
            yhat_bench=[0.0] * 80,
            yhat_model=[(0.03 + 0.005 * math.sin(i * 0.4)) * ((-1) ** i) for i in range(80)],
            horizon=5,
        )
        self.assertTrue(cw["model_beats_benchmark"])
        self.assertLess(cw["p_value"], 0.05)

    def test_gate5_net_economic_feasibility_rejects_high_turnover_zero_net(self) -> None:
        # High turnover (30x/yr) on HK Southbound (43bp * 2x = 86bp/turn => 25.8% drag!) wipes out 14% gross!
        cand_hi = _passing_promotion_candidate()
        cand_hi["market_type"] = "hk_southbound"
        cand_hi["gross_ann_return_pct"] = 14.0
        cand_hi["ann_turnover"] = 30.0
        cand_hi["div_yield_ann_pct"] = 4.0
        g5_hi = pg.gate5_net_economic_feasibility(cand_hi)
        self.assertFalse(g5_hi["passed"])
        self.assertLess(g5_hi["net_ann_return_2x_pct"], 0.0)

        # QDII > 0.5% premium drag + US offshore 20% CRS CGT check
        cand_us = _passing_promotion_candidate()
        cand_us["market_type"] = "us_offshore"
        cand_us["gross_ann_return_pct"] = 12.0
        cand_us["ann_turnover"] = 15.0
        cand_us["benchmark_sharpe"] = 0.70
        g5_us = pg.gate5_net_economic_feasibility(cand_us)
        self.assertEqual(g5_us["friction_schedule"]["cgt_rate"], 0.20)
        self.assertEqual(g5_us["friction_schedule"]["div_wht_rate"], 0.10)
        self.assertFalse(g5_us["passed"])

    def test_gate6_perturbation_cliff_fails_while_85pct_retention_passes(self) -> None:
        # -73% cliff collapse (27% retention) FAILS G6!
        cand_cliff = _passing_promotion_candidate()
        cand_cliff["perturbation_scores"] = {"0.8x": 0.27, "1.0x": 1.00, "1.2x": 0.92}
        g6_cliff = pg.gate6_stress_and_perturbation_stability(cand_cliff)
        self.assertFalse(g6_cliff["passed"])
        self.assertAlmostEqual(g6_cliff["worst_case_retention"], 0.27, places=2)

        # 85% retention PASSES G6!
        cand_ok = _passing_promotion_candidate()
        cand_ok["perturbation_scores"] = {"0.8x": 0.85, "1.0x": 1.00, "1.2x": 0.91}
        g6_ok = pg.gate6_stress_and_perturbation_stability(cand_ok)
        self.assertTrue(g6_ok["passed"])
        self.assertAlmostEqual(g6_ok["worst_case_retention"], 0.85, places=2)

        # Sign flip FAILS G6!
        cand_flip = _passing_promotion_candidate()
        cand_flip["perturbation_scores"] = {"0.8x": -0.10, "1.0x": 1.00, "1.2x": 0.90}
        self.assertFalse(pg.gate6_stress_and_perturbation_stability(cand_flip)["passed"])

        # NaN blow-up FAILS G6 and forces shadow_suppressed!
        cand_nan = _passing_promotion_candidate()
        cand_nan["perturbation_scores"] = {"0.8x": float("nan"), "1.0x": 1.00, "1.2x": 0.90}
        full_nan = pg.evaluate_promotion_gate(cand_nan)
        self.assertFalse(full_nan["gates"]["G6_stress_and_perturbation_stability"]["passed"])
        self.assertEqual(full_nan["tier"], "shadow_suppressed")


class PhaseP2EquityValuationFixesTests(unittest.TestCase):
    def test_zero_5d_fake_alpha_clamp_across_all_four_equity_engines(self) -> None:
        dummy_cone = {
            "bars_used": 200,
            "uses_exog_rv": False,
            "cone_return_pct": {"p05": -4.0, "p10": -3.0, "p25": -1.5, "p50": 0.0, "p75": 1.5, "p90": 3.0, "p95": 4.0},
            "cvar_05_pct": -5.2,
            "evaluation": {},
        }
        for mod in (ashare_valuation, us_valuation, hk_valuation, gsv):
            self.assertEqual(mod.LIVE_DRIFT_SHRINK_5D, 0.0, mod.__name__)
            sig = inspect.signature(mod._apply_factor_to_cone)
            c5 = mod._apply_factor_to_cone(dummy_cone, horizon=5, drift_pct=4.5, vol_mult=1.20, tail_skew=-0.10)
            c20 = mod._apply_factor_to_cone(dummy_cone, horizon=20, drift_pct=4.5, vol_mult=1.20, tail_skew=-0.10)
            self.assertEqual(c5["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)
            self.assertEqual(c5["factor_adjusted"]["median_pct"], 0.0, mod.__name__)
            self.assertGreater(c5["factor_adjusted"]["eff_vol_multiplier"], 1.0, mod.__name__)
            if "direction_mode" in sig.parameters:
                self.assertEqual(c20["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)
                self.assertEqual(c20["factor_adjusted"]["direction_mode"], "vol_only", mod.__name__)
                c5_p = mod._apply_factor_to_cone(
                    dummy_cone, horizon=5, drift_pct=4.5, vol_mult=1.20, tail_skew=-0.10,
                    direction_mode="promoted_directional",
                )
                c20_p = mod._apply_factor_to_cone(
                    dummy_cone, horizon=20, drift_pct=4.5, vol_mult=1.20, tail_skew=-0.10,
                    direction_mode="promoted_directional",
                )
                self.assertEqual(c5_p["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)
                self.assertGreater(c20_p["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)
            else:
                self.assertGreater(c20["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)

    def test_hk_5d_zero_drift_direct_scoring_dm_and_governance_attached(self) -> None:
        res = hk_valuation.evaluate_hk_panoramic(REPO_ROOT, include_backtest=True)
        # All 5 HK indices (HSI, HSTECH, HSCEI, HSCI, HSAHP) strictly clamp 5d eff_drift_pct == 0.0!
        seen_codes = set()
        for idx in res["indices"]:
            seen_codes.add(idx["code"])
            self.assertIsNotNone(idx["cone_5d"], idx["code"])
            self.assertEqual(idx["cone_5d"]["factor_adjusted"]["eff_drift_pct"], 0.0, idx["code"])
        self.assertEqual(seen_codes, {"HSI", "HSTECH", "HSCEI", "HSCI", "HSAHP"})

        # Direct scoring.diebold_mariano delegation (HH+HLN+Student-t with df = N_eff - 1, N_eff < 12 suppression)
        for h_key in ("horizon_5d", "horizon_20d"):
            targets = res["backtest"][h_key]["targets"]
            self.assertTrue(targets, h_key)
            for t in targets:
                self.assertEqual(t["dm_method"], "HH+HLN+Student-t", (h_key, t["code"]))
                self.assertEqual(t["dm_df"], max(1, t["n_eff"] - 1), (h_key, t["code"]))
                if t["n_eff"] < 12:
                    self.assertTrue(t["dm_significance_suppressed"])
                    self.assertIsNone(t["dm_t_stat_hln"])
                    self.assertIsNone(t["dm_p_value_hln"])
                else:
                    self.assertFalse(t["dm_significance_suppressed"])
                    self.assertIsNotNone(t["dm_t_stat_hln"])
                    self.assertIsNotNone(t["dm_p_value_hln"])

        self.assertIn("promotion_gate_status", res)
        self.assertIn("regime_axes_summary", res)
        self.assertEqual(res["regime_axes_summary"]["axis_count"], 5)

    def test_zero_double_hln_or_erfc_dm_wrappers_across_all_four_engines(self) -> None:
        # Static regression audit: no engine may re-apply HLN `hln_num` or Gaussian `math.erfc` on top of scoring.diebold_mariano
        for rel in (
            "scripts/models_v2/ashare_valuation.py",
            "scripts/models_v2/hk_valuation.py",
            "scripts/models_v2/us_valuation.py",
            "scripts/models_v2/global_satellite_valuation.py",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("hln_num", src, f"Double-HLN formula leaked in {rel}")
            self.assertNotIn("math.erfc(abs(", src, f"Gaussian erfc DM p-value leaked in {rel}")
            self.assertNotIn("diebold_mariano_hh_hln", src, f"Dead DM fallback leaked in {rel}")
            self.assertNotIn("_student_t_two_sided_pvalue", src, f"Duplicate Student-t leaked in {rel}")

        # Verify us_valuation removed unused US_EQUITY_INDEX_CODES import
        us_src = (REPO_ROOT / "scripts/models_v2/us_valuation.py").read_text(encoding="utf-8")
        self.assertNotIn("US_EQUITY_INDEX_CODES", us_src)

        # Verify global_satellite_valuation delegates directly to scoring.diebold_mariano (exact match!)
        synthetic_bars = []
        px = 100.0
        base_day = date(2025, 1, 2)
        for d in range(180):
            px *= math.exp(0.0004 + 0.012 * math.sin(d * 0.37))
            hi = px * 1.01
            lo = px * 0.99
            synthetic_bars.append([(base_day + timedelta(days=d)).isoformat(), px, hi, lo, px])
        # For h=20 on 180 bars (~100 eval samples -> N_eff = 5 < 12), DM MUST be suppressed!
        cone20 = gsv.walkforward_gjr_har_x_cone(synthetic_bars, horizon=20)
        dm20 = cone20["evaluation"]["diebold_mariano"]
        self.assertTrue(dm20["significance_suppressed"])
        self.assertIsNone(dm20["dm_t_stat_hln"])
        self.assertIsNone(dm20["p_value_hln"])
        self.assertEqual(dm20["df"], max(1, dm20["non_overlapping_eval_blocks"] - 1))

        # For h=5 on 180 bars (~115 eval samples -> N_eff = 23 >= 12), DM MUST match scoring.diebold_mariano!
        cone5 = gsv.walkforward_gjr_har_x_cone(synthetic_bars, horizon=5)
        dm5 = cone5["evaluation"]["diebold_mariano"]
        self.assertFalse(dm5["significance_suppressed"])
        self.assertAlmostEqual(dm5["dm_t_stat_hln"], round(dm5["dm_t_stat"], 3), places=3)
        self.assertAlmostEqual(dm5["p_value_hln"], round(dm5["p_value"], 5), places=5)

    def test_ashare_rel278_synthetic_signs_aligned_dm_suppression_and_replay_isolation(self) -> None:
        # Synthetic fixture verifies multi-cycle structural anchor signs (NO live-state shackle!)
        syn_causal = {
            "sector_metrics": {
                # Structurally cheap staples/appliances despite extreme high short-term 278d percentile
                "食品饮料": {"pe": 16.0, "pb": 3.2, "dp": 3.8, "pe_pctile": 95.0, "pb_pctile": 90.0},
                "家用电器": {"pe": 12.0, "pb": 2.1, "dp": 4.2, "pe_pctile": 92.0, "pb_pctile": 88.0},
                # Structurally expensive tech despite low short-term 278d percentile
                "计算机": {"pe": 75.0, "pb": 4.8, "dp": 0.4, "pe_pctile": 10.0, "pb_pctile": 15.0},
                "电子": {"pe": 55.0, "pb": 4.2, "dp": 0.6, "pe_pctile": 12.0, "pb_pctile": 18.0},
            },
            "sector_direct_shocks": {},
            "node_raw_intensities": {},
            "vol_only_intensities": {},
        }
        syn_ms = {"markets": {"a_share": {"cgb10y_pct": 1.65}}}
        syn_secs = {s["sector_zh"]: s for s in ashare_valuation._evaluate_31_sectors(syn_causal, syn_ms)}
        self.assertGreater(syn_secs["食品饮料"]["base_mispricing_pct"], 0.0)
        self.assertGreater(syn_secs["家用电器"]["base_mispricing_pct"], 0.0)
        self.assertLess(syn_secs["计算机"]["base_mispricing_pct"], -3.0)
        self.assertLess(syn_secs["电子"]["base_mispricing_pct"], -2.0)

        # Live REPO_ROOT checks strictly structural invariants (zero live-state value shackles!)
        res = ashare_valuation.evaluate_ashare_panoramic(REPO_ROOT, include_backtest=True)
        self.assertEqual(len(res["sectors_31"]), 31)
        for idx in res["indices_12"]:
            self.assertEqual(idx["cone_5d"]["factor_adjusted"]["eff_drift_pct"], 0.0, idx["code"])

        # DM suppression strictly aligned with scoring.diebold_mariano (`N_eff < 12`)
        for h_key in ("horizon_5d", "horizon_20d"):
            bt = res["causal_backtest"][h_key]["targets"]
            self.assertTrue(bt, h_key)
            for t in bt:
                self.assertEqual(t["dm_method"], "HH+HLN+Student-t")
                self.assertEqual(t["dm_df"], max(1, t["n_eff"] - 1))
                if t["n_eff"] < 12:
                    self.assertTrue(t["dm_significance_suppressed"])
                    self.assertIsNone(t["dm_t_stat_hln"])
                    self.assertIsNone(t["dm_p_value_hln"])
                else:
                    self.assertFalse(t["dm_significance_suppressed"])
                    self.assertIsNotNone(t["dm_t_stat_hln"])
                    self.assertIsNotNone(t["dm_p_value_hln"])
        self.assertIn("promotion_gate_status", res)
        self.assertIn("regime_axes_summary", res)
        self.assertEqual(res["regime_axes_summary"]["axis_count"], 5)

        # Replay isolation: when as_of_override is passed, allow_disk_reads=False is forwarded to build_regime_axes_from_repo!
        cutoff = "2026-12-03T18:00:00+08:00"
        with patch.object(ra, "build_regime_axes_from_repo", wraps=ra.build_regime_axes_from_repo) as spy_axes:
            ashare_valuation.evaluate_ashare_panoramic(REPO_ROOT, as_of_override=cutoff, include_backtest=False)
            self.assertEqual(spy_axes.call_count, 1)
            self.assertFalse(spy_axes.call_args.kwargs["allow_disk_reads"])

    def test_us_raw_median_preserved_alongside_shrunk_multiple_tax_and_replay_isolation(self) -> None:
        # 1. Synthetic unit fixtures for raw constituent_median_multiple vs shrunk_sector_multiple (NO live shackle!)
        syn_fund = {
            # Single-peer tech stock (reproduces test_reviewed_equity_news_valuation.py:111 exact contract!)
            "AMD": {"name": "AMD", "sector_zh": "信息技术", "preferred_pe": 31.0},
            # 3-stock Staples pool with 45.85x COST outlier (prevents -30.6% bubble artifact while preserving raw median!)
            "COST": {"name": "Costco", "sector_zh": "必需消费", "preferred_pe": 45.85},
            "WMT": {"name": "Walmart", "sector_zh": "必需消费", "preferred_pe": 38.0},
            "PM": {"name": "Philip Morris", "sector_zh": "必需消费", "preferred_pe": 22.0},
        }
        syn_sectors = {s["sector_zh"]: s for s in us_valuation._evaluate_11_gics_sectors({}, syn_fund, {})}
        tech = syn_sectors["信息技术"]
        self.assertEqual(tech["constituent_median_multiple"], 31.0)
        self.assertTrue(tech["small_sample_shrunk"])
        self.assertLess(tech["shrunk_sector_multiple"], 31.0)

        xlp = syn_sectors["必需消费"]
        self.assertTrue(xlp["small_sample_shrunk"])
        self.assertEqual(xlp["constituent_median_multiple"], 38.0)  # Exact observed raw median preserved!
        self.assertLess(xlp["shrunk_sector_multiple"], 30.0)        # EB-shrunk multiple used for valuation!
        self.assertGreater(xlp["base_mispricing_pct"], -20.0)       # Bubble artifact prevented!

        # 2. Live REPO_ROOT structural invariants
        res = us_valuation.evaluate_us_panoramic(REPO_ROOT, include_backtest=False)
        for idx in res["indices"]:
            if idx["cone_5d"]:
                self.assertEqual(idx["cone_5d"]["factor_adjusted"]["eff_drift_pct"], 0.0, idx["code"])

        etf_map = {e["code"]: e for e in res["etfs"]}
        # EQQQ distributing UCITS = 32% effective dividend tax (1 - 0.85 * 0.80)
        self.assertEqual(etf_map["EQQQ"]["distribution_policy"], "distributing")
        self.assertAlmostEqual(etf_map["EQQQ"]["wht_rate_cn_pct"], 32.0, places=2)
        self.assertAlmostEqual(etf_map["CNDX"]["wht_rate_cn_pct"], 15.0, places=2)
        self.assertGreater(etf_map["EQQQ"]["div_wht_drag_pct"], etf_map["CNDX"]["div_wht_drag_pct"])

        # Binary $60,000 USD mortality-cliff flag, ZERO arbitrary 25bp/yr flat penalty!
        for us_code in ("VOO", "SPYM", "QQQM", "VTI"):
            row = etf_map[us_code]
            self.assertTrue(row["us_estate_tax_flag"], us_code)
            self.assertEqual(row["estate_tax_threshold_usd"], 60000, us_code)
            self.assertEqual(row["us_estate_tax_model"], "binary_mortality_cliff", us_code)
            self.assertEqual(row["return_1y_breakdown"]["estate_tax_risk_penalty_pct"], 0.0, us_code)

        for sec in res["sectors"]:
            self.assertIn("constituent_median_multiple", sec)
            self.assertIn("shrunk_sector_multiple", sec)

        # 3. Replay isolation: passing as_of_override disables disk reads & omits live gold_snapshot
        cutoff = res["as_of_cst"]
        with patch.object(ra, "build_regime_axes_from_repo", wraps=ra.build_regime_axes_from_repo) as spy_axes:
            us_valuation.evaluate_us_panoramic(REPO_ROOT, include_backtest=False, as_of_override=cutoff)
            self.assertEqual(spy_axes.call_count, 1)
            self.assertFalse(spy_axes.call_args.kwargs["allow_disk_reads"])
            self.assertEqual(spy_axes.call_args.kwargs["gold_snapshot"], {})

    def test_ttf_evidence_requires_positive_quote_in_the_same_edition_before_cutoff(self) -> None:
        market = {"edition_id": "2026-12-15_1800", "as_of_cst": "2026-12-15T19:10:00+08:00"}
        snapshot = {"edition_id": market["edition_id"], "as_of_short": "2026-12-15 19:05",
                    "ttf_gas_eur": 42.25, "sofr_pct": 4.13}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "gold/data_snapshot.json"
            path.parent.mkdir()
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            macro = gsv._hydrate_gold_macro_fields(root, {}, market)["macro"]
            self.assertEqual(macro["ttf_gas_eur"], snapshot["ttf_gas_eur"])
            self.assertEqual(macro["field_evidence"]["ttf_gas_eur"]["basis"], "same_edition_gold_snapshot")
            for overrides in ({"ttf_gas_eur": None}, {"ttf_gas_eur": 0}, {"ttf_gas_eur": -1},
                              {"edition_id": "2026-12-15_0730"}, {"as_of_short": "2026-12-15 19:11"}):
                with self.subTest(overrides=overrides):
                    path.write_text(json.dumps(snapshot | overrides), encoding="utf-8")
                    macro = gsv._hydrate_gold_macro_fields(root, {}, market).get("macro", {})
                    self.assertNotIn("ttf_gas_eur", macro)
                    self.assertNotIn("ttf_gas_eur", macro.get("field_evidence", {}))

    def test_global_satellites_boj_513520_no_in_sip_hardcode_fx_dedup_ttf_and_governance(self) -> None:
        # 1. JP_BOJ target ticker 513000 -> 513520
        self.assertIn("513520", gsv.JP_BOJ_TARGET_TICKERS)
        self.assertNotIn("513000", gsv.JP_BOJ_TARGET_TICKERS)
        fake_state = {
            "directional_news_candidates": [
                {
                    "node_id": "JP_BOJ_POLICY_JGB_CURVE",
                    "exposures": [{"instrument_id": "fund:a-share:513000", "direction": "down"}],
                }
            ]
        }
        gsv.normalize_jp_boj_target_tickers(fake_state)
        self.assertEqual(
            fake_state["directional_news_candidates"][0]["exposures"][0]["instrument_id"],
            "fund:a-share:513520",
        )

        # 2. Zero banned hardcoded IN_DOMESTIC_SIP_VS_FII_FLOW = 0.45 when unverified!
        factors_src = (REPO_ROOT / "scripts/models_v2/global_satellite_factors.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"IN_DOMESTIC_SIP_VS_FII_FLOW[\s\S]{0,60}0\.45", factors_src))
        cs_live = gsf.build_global_satellite_causal_state(REPO_ROOT)
        self.assertEqual(cs_live["node_raw_intensities"].get("IN_DOMESTIC_SIP_VS_FII_FLOW", 0.0), 0.0)
        # Only activates when verified AMFI/L1 input is explicitly supplied
        verified_fund = {
            "macro": {"in_amfi_sip_verified": True, "in_amfi_sip_vs_fii_z": 0.55},
            "sovereigns": {"in": {}},
            "index_valuations": {},
        }
        cs_ver = gsf.build_global_satellite_causal_state(REPO_ROOT, fundamentals=verified_fund)
        self.assertAlmostEqual(cs_ver["node_raw_intensities"]["IN_DOMESTIC_SIP_VS_FII_FLOW"], 0.55, places=3)

        # 3. KS11 20d crash momentum must NOT contaminate fundamental val_pct!
        raw_in = {"KR_EXPORT_10D_20D_KRW": -1.0, "KR_HBM_DRAM_NAND_CYCLE": -0.54}
        vol_in: dict[str, float] = {}
        clean_raw, clean_vol = gsv.sanitize_ks11_valuation_impulses(raw_in, vol_in, ks11_20d_pct=-18.0)
        self.assertNotIn("KR_EXPORT_10D_20D_KRW", clean_raw)
        self.assertNotIn("KR_HBM_DRAM_NAND_CYCLE", clean_raw)
        self.assertGreater(clean_vol["KR_EXPORT_10D_20D_KRW"], 0.9)
        self.assertGreater(clean_vol["KR_HBM_DRAM_NAND_CYCLE"], 0.5)

        # 4. Verified shipping news activates Regime B (oil_beta = -0.55), NOT hardcoded False!
        cs_ship = {
            "regime_switches": {
                "saudi_oil_regime": {"shipping_news_detected": False, "empirical_5d_corr_520830_brent": 0.25}
            }
        }
        verified_shipping_brief = [
            {
                "status": "confirmed",
                "source_kind": "authority",
                "original_sha256": "b" * 64,
                "headline": "霍尔木兹航运咽喉受阻，运费与保险超过三分之一",
                "summary": "官方航运通报确认海运中断。",
            }
        ]
        resolved_ship = gsv.reconcile_verified_shipping_regime(
            cs_ship, {"macro": {"brent_usd": 82.0, "vix_close": 16.0, "ttf_gas_eur": 32.0}},
            extra_news=verified_shipping_brief,
        )
        self.assertTrue(resolved_ship["shipping_news_detected"])
        self.assertEqual(resolved_ship["oil_beta"], -0.55)

        # 5. Deduplicated multiplicative CNY FX accounting delegates to fx_accounting & keeps Pure-USD Invariance <1e-12!
        self.assertFalse(hasattr(gsv, "_SLEEVE_FX_CONVENTION"))
        lam = 1.10
        r_usdcny = (lam - 1.0) * 100.0
        r_inv = (lam - 1.0) * 100.0
        r_dir = (1.0 / lam - 1.0) * 100.0
        fx_shock = {"JPY": r_inv, "EUR": r_dir, "GBP": r_dir, "KRW": r_inv, "TWD": r_inv, "INR": r_inv}
        with patch.object(fx_accounting, "cross_fx_return_to_cny", wraps=fx_accounting.cross_fx_return_to_cny) as spy_fx:
            for w in ({"JP": 1.0}, {"DE": 1.0}, {"UK": 1.0}, {"JP": 0.4, "DE": 0.3, "KR": 0.3}):
                acct = gsv.compute_multiplicative_cny_fx_return(w, r_usdcny, fx_shock, fund_currency="CNY")
                self.assertAlmostEqual(acct["net_fx_return_pct"], 0.0, places=12, msg=f"Pure-USD shock leaked for {w}")
            self.assertGreaterEqual(spy_fx.call_count, 6)

        # 6. Synthetic TTF crisis threshold check (NO live-state `ttf > 40` shackle!)
        rg_high_ttf = gsv.evaluate_global_satellites_panoramic(
            REPO_ROOT, include_backtest=False, regime_overrides={"ttf_gas_eur": 62.0}
        )
        self.assertEqual(rg_high_ttf["regime_switches"]["eu_ttf_energy_crisis"]["ttf_gas_eur"], 62.0)
        self.assertTrue(rg_high_ttf["regime_switches"]["eu_ttf_energy_crisis"]["triggered"])
        rg_low_ttf = gsv.evaluate_global_satellites_panoramic(
            REPO_ROOT, include_backtest=False, regime_overrides={"ttf_gas_eur": 28.0}
        )
        self.assertEqual(rg_low_ttf["regime_switches"]["eu_ttf_energy_crisis"]["ttf_gas_eur"], 28.0)
        self.assertFalse(rg_low_ttf["regime_switches"]["eu_ttf_energy_crisis"]["triggered"])

        # 7. Live run structural invariants: macro evidence wired, zero 5d drift, governance attached, replay isolated
        rg = gsv.evaluate_global_satellites_panoramic(REPO_ROOT, include_backtest=False)
        # A missing quote must stay missing, never silently turn into a verified fallback.
        snap = json.loads((REPO_ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        live_ttf = rg["regime_switches"]["eu_ttf_energy_crisis"]
        if snap.get("ttf_gas_eur") is None:
            self.assertNotIn("ttf_gas_eur", rg["macro_input_evidence"])
            self.assertIsNone(live_ttf["ttf_gas_eur"])
            self.assertFalse(live_ttf["triggered"])
            self.assertEqual(live_ttf["dax_margin_haircut_pct"], 0.0)
        else:
            self.assertIn("ttf_gas_eur", rg["macro_input_evidence"])
            self.assertEqual(live_ttf["ttf_gas_eur"], snap["ttf_gas_eur"])
        self.assertIn("sofr_pct", rg["macro_input_evidence"])
        self.assertIn("promotion_gate_status", rg)
        self.assertIn("regime_axes_summary", rg)
        self.assertEqual(rg["regime_axes_summary"]["axis_count"], 5)
        for idx in rg["indices"]:
            self.assertEqual(idx["cone_5d"]["factor_adjusted"]["eff_drift_pct"], 0.0, idx["code"])

        with patch.object(ra, "build_regime_axes_from_repo", wraps=ra.build_regime_axes_from_repo) as spy_axes:
            gsv.evaluate_global_satellites_panoramic(REPO_ROOT, include_backtest=False, as_of_override=rg["as_of_cst"])
            self.assertEqual(spy_axes.call_count, 1)
            self.assertFalse(spy_axes.call_args.kwargs["allow_disk_reads"])
            self.assertEqual(spy_axes.call_args.kwargs["gold_snapshot"], {})

    def test_global_all_assets_surfaces_per_track_governance_and_gold_dual_track(self) -> None:
        gaa = global_all_assets.evaluate_global_all_assets(REPO_ROOT, include_backtest=False, parallel=False)
        self.assertEqual(gaa["errors"], {})

        expected_tracks = {"a_share", "us_stock", "hk_stock", "non_us_satellites", "commodities", "fixed_income"}
        self.assertEqual(set(gaa["promotion_gate_status"].keys()), expected_tracks)
        for tid, status in gaa["promotion_gate_status"].items():
            self.assertIn("promoted", status, tid)
            self.assertIn("tier", status, tid)
            self.assertIn("direction_mode", status, tid)
            self.assertIn("gates", status, tid)

        ras = gaa["regime_axes_summary"]
        self.assertEqual(ras["axis_count"], 5)
        self.assertEqual(set(ras["by_track"].keys()), expected_tracks)
        for tid, sub in ras["by_track"].items():
            self.assertEqual(sub["axis_count"], 5, tid)

        # Gold dual-track surfaced cleanly at top level & on commodities scoreboard card
        self.assertIsInstance(gaa["gold_dual_track"], dict)
        self.assertIn("red_light_mutex_active", gaa["gold_dual_track"])
        self.assertEqual(gaa["gold_dual_track"]["red_light_mutex_active"], gaa["global_compliance_audit"]["gold_locked_global"])

        for card in gaa["cross_asset_scoreboard"]:
            self.assertIn("promotion_gate_status", card, card["track_id"])
            self.assertIn("regime_axes_summary", card, card["track_id"])
            if card["track_id"] == "commodities":
                self.assertEqual(card["gold_dual_track"], gaa["gold_dual_track"])


class Wave2TrackCPromotionEvidenceAndVolConeTests(unittest.TestCase):
    def test_orthogonal_vol_cone_promoted_preserves_vol_only_direction_mode_and_unpromoted_tier(self) -> None:
        # Candidate passing G1 + G2 + G3 + G4(DM+BH-FDR) + G6(perturbation retention),
        # but lacking directional G5 economic strategy (no Sharpe/positions/returns).
        # MUST yield vol_cone_promoted=True while STRICTLY keeping promoted=False, direction_mode="vol_only"!
        cand = _passing_promotion_candidate()
        cand["track_id"] = "commodities"
        cand["edition_id"] = "2026-12-21_1800"
        cand["target_id"] = "cmd_XAU"
        cand["model_version"] = "commodities_pit_conformal_v2"
        cand["pit_timestamps"] = [("2026-01-01T08:00:00+08:00", "2026-01-01T15:00:00+08:00")] * cand["n_eval"]
        # Remove directional economic strategy fields (G5 fails, G4c DSR fails)
        cand.pop("gross_ann_return_pct")
        cand.pop("ann_vol_pct")
        cand.pop("ann_turnover")
        cand.pop("sharpe_ratio")
        cand.pop("stress_mdd_pct")
        cand.pop("benchmark_stress_mdd_pct")

        verdict = pg.evaluate_promotion_gate(cand)
        self.assertTrue(verdict["vol_cone_promoted"], verdict["vol_cone_failed_gates"])
        self.assertEqual(verdict["vol_cone_failed_gates"], [])
        self.assertTrue(all(g["passed"] for g in verdict["vol_cone_gates"].values()))
        # CRITICAL RED-TEAM GUARDRAIL: directional fields remain 100% untouched!
        self.assertFalse(verdict["promoted"])
        self.assertEqual(verdict["direction_mode"], "vol_only")
        self.assertIn(verdict["tier"], {"shadow_suppressed", "lab_exploratory"})

        # verified_verdict verifies vol_cone_promoted & rejects tampering
        self.assertTrue(pg.verified_verdict("commodities", verdict, edition="2026-12-21_1800"))
        tampered = {**verdict, "vol_cone_promoted": False}
        self.assertFalse(pg.verified_verdict("commodities", tampered, edition="2026-12-21_1800"))

        # P1-1(a): vol_cone_promoted=True MUST enforce non-empty identity binding AND full len(pit_timestamps) == n_eval!
        for bad_override in (
            {"target_id": ""},
            {"target_id": None},
            {"edition_id": ""},
            {"model_version": "   "},
            {"pit_timestamps": cand["pit_timestamps"][:-1]},
            {"pit_timestamps": [("2026-01-01T08:00:00+08:00", "2026-01-01T15:00:00+08:00")]},
        ):
            bad_cand = {**cand, **bad_override}
            bad_verdict = pg.evaluate_promotion_gate(bad_cand)
            self.assertTrue(bad_verdict["vol_cone_promoted"])
            self.assertFalse(
                pg.verified_verdict("commodities", bad_verdict),
                f"Expected verified_verdict to reject vol_cone_promoted with {bad_override!r}",
            )

        # P1-1(b): out-of-range / NaN / non-numeric family_p_values ALWAYS fails gate4 even when m_family=1!
        for bad_fps in (
            [0.001, 1.5],
            [-0.01, 0.001],
            [0.001, float("nan")],
            [0.001, float("inf")],
            [0.001, "0.02"],
            [],
        ):
            cand_bad_fp = {**_passing_promotion_candidate(), "family_p_values": bad_fps, "m_family": 1}
            g4_bad = pg.gate4_skill_and_multiple_testing(cand_bad_fp)
            self.assertFalse(g4_bad["passed"], f"gate4 must fail closed on family_p_values={bad_fps!r}")
            self.assertEqual(g4_bad["bh_q_value"], 1.0, f"bh_q_value must be 1.0 on {bad_fps!r}")
            v_bad_fp = pg.evaluate_promotion_gate(cand_bad_fp)
            self.assertFalse(v_bad_fp["promoted"], f"promoted must be False on {bad_fps!r}")
            self.assertFalse(v_bad_fp["vol_cone_promoted"], f"vol_cone_promoted must be False on {bad_fps!r}")

        # P1-1(c): publish_site._audit_single_promotion_verdict rejects forged vol_cone_promoted=True
        # and accepts genuine verified vol_cone_promoted=True!
        self.assertIn("vol_cone_promoted", publish_site._PROMOTION_VERDICT_KEYS)
        self.assertIn("vol_cone_gates", publish_site._PROMOTION_VERDICT_KEYS)
        self.assertIn("vol_cone_failed_gates", publish_site._PROMOTION_VERDICT_KEYS)
        # Genuine verified vol_cone_promoted=True passes publish_site audit!
        publish_site._audit_single_promotion_verdict(
            "commodities", verdict, gold_red_light=False, promotion_gate_mod=pg
        )
        # Forged vol_cone_promoted=True without candidate_report fails closed!
        forged_no_ev = {
            "promoted": False,
            "direction_mode": "vol_only",
            "tier": "lab_exploratory",
            "vol_cone_promoted": True,
            "vol_cone_gates": verdict["vol_cone_gates"],
            "vol_cone_failed_gates": [],
        }
        with self.assertRaises(RuntimeError):
            publish_site._audit_single_promotion_verdict(
                "commodities", forged_no_ev, gold_red_light=False, promotion_gate_mod=pg
            )
        # Forged vol_cone_promoted=True with failing candidate_report fails closed!
        forged_fail_ev = {**verdict, "candidate_report": {**cand, "perturbation_scores": {"0.8x": 0.2, "1.0x": 1.0, "1.2x": 0.9}}}
        with self.assertRaises(RuntimeError):
            publish_site._audit_single_promotion_verdict(
                "commodities", forged_fail_ev, gold_red_light=False, promotion_gate_mod=pg
            )
        # Forged vol_cone_promoted=True with truncated pit_timestamps fails closed!
        forged_trunc = pg.evaluate_promotion_gate({**cand, "pit_timestamps": cand["pit_timestamps"][:1]})
        with self.assertRaises(RuntimeError):
            publish_site._audit_single_promotion_verdict(
                "commodities", forged_trunc, gold_red_light=False, promotion_gate_mod=pg
            )

        # Perturbation cliff (<70% retention) blocks vol_cone_promoted
        cand_cliff = {**cand, "perturbation_scores": {"0.8x": 0.45, "1.0x": 1.0, "1.2x": 0.90}}
        v_cliff = pg.evaluate_promotion_gate(cand_cliff)
        self.assertFalse(v_cliff["vol_cone_promoted"])
        self.assertIn("G6_perturbation_retention", v_cliff["vol_cone_failed_gates"])

    def test_promotion_evidence_builder_generates_genuine_g1_g6_and_fails_closed_on_leak(self) -> None:
        n_eval = 200
        h = 5
        n_blocks = n_eval // h  # 40 >= 20
        base_day = date(2025, 1, 2)
        eval_dates = [(base_day + timedelta(days=i)).isoformat() for i in range(n_eval)]
        pit_u: list[float] = []
        for b in range(n_blocks):
            u_val = (b + 0.5) / float(n_blocks)
            pit_u.extend([u_val] * h)
        loss_bench = [1.00 + 0.04 * math.sin(i * 0.5) for i in range(n_eval)]
        loss_model = [0.76 + 0.03 * math.sin(i * 0.5) for i in range(n_eval)]

        ev = pe.build_promotion_candidate_evidence(
            track_id="fixed_income",
            edition_id="2026-12-21_1800",
            target_id="CN10Y",
            model_version="fixed_income_pit_conformal_v2",
            horizon=h,
            eval_dates=eval_dates,
            canary_full_series=[0.11, -0.22, 0.33, 0.44, -0.55],
            canary_truncated_series=[0.11, -0.22, 0.33],
            realized_vol_60d=[8.5, 11.2, 18.4, 12.0],
            max_drawdown_pct=12.5,
            coverage=0.80,
            pit_u_values=pit_u,
            loss_model=loss_model,
            loss_bench=loss_bench,
            family_p_values=[0.001, 0.025, 0.40],
            family_target_index=0,
            perturbation_scores={"0.8x": 0.90, "1.0x": 1.00, "1.2x": 0.88},
            market_type="a_etf",
            is_economic_signal=False,
            bootstrap_n_boot=250,
        )
        self.assertTrue(ev["pit_timestamp_ok"])
        self.assertEqual(ev["truncation_canary_max_abs_diff"], 0.0)
        self.assertEqual(len(ev["pit_timestamps"]), n_eval)
        self.assertIn("stationary_bootstrap_ci", ev)
        self.assertTrue(ev["stationary_bootstrap_ci"]["ci_excludes_zero"])

        verdict = pg.evaluate_promotion_gate(ev)
        self.assertTrue(verdict["vol_cone_promoted"], verdict["vol_cone_failed_gates"])
        self.assertFalse(verdict["promoted"])
        self.assertEqual(verdict["direction_mode"], "vol_only")
        self.assertTrue(pg.verified_verdict("fixed_income", verdict, edition="2026-12-21_1800"))

        # Inject truncation leak -> fails closed on G1 and vol_cone_promoted
        ev_leak = pe.build_promotion_candidate_evidence(
            track_id="fixed_income",
            edition_id="2026-12-21_1800",
            target_id="CN10Y",
            model_version="fixed_income_pit_conformal_v2",
            horizon=h,
            eval_dates=eval_dates,
            canary_full_series=[0.11, -0.22, 0.33, 0.44, -0.55],
            canary_truncated_series=[0.11, -0.22, 0.331],
            realized_vol_60d=[8.5, 18.4],
            max_drawdown_pct=12.5,
            coverage=0.80,
            pit_u_values=pit_u,
            loss_model=loss_model,
            loss_bench=loss_bench,
            m_family=3,
            perturbation_scores={"0.8x": 0.90, "1.0x": 1.00, "1.2x": 0.88},
            compute_bootstrap=False,
        )
        self.assertGreater(ev_leak["truncation_canary_max_abs_diff"], 0.0)
        v_leak = pg.evaluate_promotion_gate(ev_leak)
        self.assertFalse(v_leak["vol_cone_promoted"])
        self.assertIn("G1_pit_canary", v_leak["vol_cone_failed_gates"])

    def test_regime_axes_institutional_signals_and_deduplicated_track_governance(self) -> None:
        # 1. Duplicated _build_regime_axes_no_disk deleted from commodity_valuation & fixed_income_valuation
        self.assertFalse(hasattr(commodity_valuation, "_build_regime_axes_no_disk"))
        self.assertFalse(hasattr(fixed_income_valuation, "_build_regime_axes_no_disk"))

        # 2. Live build_regime_axes_from_repo wires all 5 zero-new-source institutional signals
        live = ra.build_regime_axes_from_repo(REPO_ROOT)
        self.assertEqual(live["direction_mode"], "vol_only")
        self.assertEqual(live["axis_count"], 5)
        inst = live.get("institutional_signals")
        self.assertIsInstance(inst, dict)
        self.assertEqual(
            set(inst.keys()),
            {
                "vol_control_flow",
                "variance_risk_premium",
                "month_end_rebalance_60_40",
                "all_a_broken_net",
                "pboc_counter_cyclical_factor",
            },
        )
        self.assertEqual(inst["vol_control_flow"]["status"], "ok")
        self.assertIn("vrp_vol_pts", inst["variance_risk_premium"])
        self.assertIn("direction", inst["month_end_rebalance_60_40"])
        self.assertEqual(inst["all_a_broken_net"]["status"], "ok")

        # 3. build_track_governance_block binds track_id/edition_id/target_id/model_version pre-evaluation
        gov = ra.build_track_governance_block(
            {"n_obs": 120, "horizon": 20, "coverage_80_pct": 79.0, "crps_skill_vs_rw_pct": 1.2},
            live,
            track_id="commodities",
            edition_id="2026-12-21_1800",
            target_id="cmd_XAU",
            model_version="commodities_pit_conformal_v2",
        )
        verdict = gov["promotion_gate_status"]
        cand = verdict["candidate_report"]
        self.assertEqual(cand["track_id"], "commodities")
        self.assertEqual(cand["edition_id"], "2026-12-21_1800")
        self.assertEqual(cand["target_id"], "cmd_XAU")
        self.assertEqual(cand["model_version"], "commodities_pit_conformal_v2")
        self.assertTrue(pg.verified_verdict("commodities", verdict, edition="2026-12-21_1800"))

    def test_w2_r2_commodity_and_satellite_vol_only_cone_winsorization_dtaci_and_mtd_alignment(self) -> None:
        # P1-3: Commodity & Global Satellite _apply_factor_to_cone default to vol_only across ALL horizons!
        dummy_cone = {
            "bars_used": 200,
            "uses_exog_rv": False,
            "forecast_ann_vol_pct": 18.0,
            "cone_return_pct": {"p05": -4.0, "p10": -3.0, "p25": -1.5, "p50": 0.0, "p75": 1.5, "p90": 3.0, "p95": 4.0},
            "cvar_05_pct": -5.2,
            "evaluation": {},
        }
        for mod in (commodity_valuation, gsv):
            for h in (5, 20, 60):
                c_def = mod._apply_factor_to_cone(dummy_cone, horizon=h, drift_pct=6.0, vol_mult=1.25, tail_skew=-0.10)
                self.assertEqual(c_def["factor_adjusted"]["direction_mode"], "vol_only", (mod.__name__, h))
                self.assertEqual(c_def["factor_adjusted"]["eff_drift_pct"], 0.0, (mod.__name__, h))
                self.assertEqual(c_def["factor_adjusted"]["median_pct"], 0.0, (mod.__name__, h))
            c5_p = mod._apply_factor_to_cone(
                dummy_cone, horizon=5, drift_pct=6.0, vol_mult=1.25, tail_skew=-0.10,
                direction_mode="promoted_directional",
            )
            c20_p = mod._apply_factor_to_cone(
                dummy_cone, horizon=20, drift_pct=6.0, vol_mult=1.25, tail_skew=-0.10,
                direction_mode="promoted_directional",
            )
            self.assertEqual(c5_p["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)
            self.assertGreater(c20_p["factor_adjusted"]["eff_drift_pct"], 0.0, mod.__name__)

        # P2-1: Extreme jump / suspension streak does not overflow math.exp and respects eff_blocks >= 15 DtACI guard
        bars_jump = []
        px = 100.0
        base_day = date(2025, 1, 2)
        for i in range(180):
            if i == 110:
                px *= 50.0  # Extreme 50x shock after low-vol plateau
            else:
                px *= math.exp(0.0005 * math.sin(i * 0.4))
            bars_jump.append([(base_day + timedelta(days=i)).isoformat(), px, px * 1.005, px * 0.995, px])
        c_cmd = commodity_valuation._fast_walkforward_conformal_cone(bars_jump, horizon=20)
        c_sat = gsv.walkforward_gjr_har_x_cone(bars_jump, horizon=20)
        self.assertIsNotNone(c_cmd)
        self.assertIsNotNone(c_sat)
        for cone in (c_cmd, c_sat):
            self.assertTrue(math.isfinite(cone["cvar_05_pct"]))
            for val in cone["cone_return_pct"].values():
                self.assertTrue(math.isfinite(val))

        # P2-2: _extract_track_governance preserves non-empty mismatched track_id/edition_id without re-eval
        # so audit_track_reports fails closed, while still binding genuinely missing metadata.
        mismatch_verdict = pg.evaluate_promotion_gate({
            "track_id": "wrong_track",
            "edition_id": "2026-12-21_1800",
            "target_id": "X",
        })
        fallback_axes = ra.compute_global_regime_axes({})
        with patch.object(pg, "evaluate_promotion_gate", wraps=pg.evaluate_promotion_gate) as spy_eval:
            out_mismatch = global_all_assets._extract_track_governance(
                {"promotion_gate_status": mismatch_verdict, "regime_axes_summary": fallback_axes},
                fallback_axes,
                market_type="a_etf",
                track_id="commodities",
                edition_id="2026-12-21_1800",
            )
            self.assertEqual(spy_eval.call_count, 0)
            self.assertEqual(out_mismatch["promotion_gate_status"]["candidate_report"]["track_id"], "wrong_track")
            self.assertFalse(pg.verified_verdict("commodities", out_mismatch["promotion_gate_status"], edition="2026-12-21_1800"))

        missing_verdict = pg.evaluate_promotion_gate({"code": "cmd_XAU"})
        out_bound = global_all_assets._extract_track_governance(
            {"promotion_gate_status": missing_verdict, "regime_axes_summary": fallback_axes},
            fallback_axes,
            market_type="a_etf",
            track_id="commodities",
            edition_id="2026-12-21_1800",
        )
        self.assertTrue(pg.verified_verdict("commodities", out_bound["promotion_gate_status"], edition="2026-12-21_1800"))

        # P2-4: _build_institutional_signals requires same YYYY-MM for spx_bars and tlt_bars
        spx_dec = [["2026-11-30", 100, 100, 100, 100], ["2026-12-10", 105, 105, 105, 105]]
        tlt_nov = [["2026-10-30", 90, 90, 90, 90], ["2026-11-28", 92, 92, 92, 92]]
        tlt_dec = [["2026-11-30", 92, 92, 92, 92], ["2026-12-10", 90, 90, 90, 90]]
        sig_mismatch = ra._build_institutional_signals(spx_dec, tlt_nov, 18.0, {}, {})
        self.assertEqual(sig_mismatch["month_end_rebalance_60_40"]["status"], "missing")
        sig_aligned = ra._build_institutional_signals(spx_dec, tlt_dec, 18.0, {}, {})
        self.assertNotEqual(sig_aligned["month_end_rebalance_60_40"].get("status"), "missing")
        self.assertIn("direction", sig_aligned["month_end_rebalance_60_40"])

    def test_china_credit_policy_big12_and_cffex_basis_wiring_without_disk_reads(self) -> None:
        # 1. Direct & ashare_capital_flow wiring achieves 100% china_credit_policy coverage with allow_disk_reads=False!
        ms_full = {
            "edition_id": "2026-12-16_1800",
            "as_of_cst": "2026-12-16T18:00:00+08:00",
            "markets": {
                "a_share": {
                    "pboc_total_net_100m": 1200.0,
                    "margin_buy_pct_turnover": 9.1,
                }
            },
            "rates_bonds_core": {
                "cn_rates": {
                    "dr007_pct": 1.55,
                    "policy_rate_overnight_omo_pct": 1.40,
                    "cgb2y_pct": 1.25,
                    "cgb10y_pct": 1.75,
                    "cgb30y_pct": 2.15,
                }
            },
            "ashare_capital_flow": {
                "as_of_cst": "2026-12-16T15:30:00+08:00",
                "national_team_big12_net_flow_100m": 62.5,
                "cffex_futures_basis_ann_pct": -1.8,
            },
        }
        res_full = ra.build_regime_axes_from_repo(REPO_ROOT, market_state=ms_full, gold_snapshot={}, allow_disk_reads=False)
        ax2 = res_full["axes"]["china_credit_policy"]
        self.assertEqual(ax2["data_coverage_pct"], 100.0)
        self.assertEqual(ax2["available_count"], 5)
        inds = {i["id"]: i for i in ax2["indicators"]}
        self.assertAlmostEqual(inds["national_team_big12_flow"]["value"], 62.5, places=2)
        self.assertAlmostEqual(inds["cffex_futures_basis"]["value"], -1.8, places=2)

        # 2. market_observation_tape quotes & computed IF basis + etf_shares_by_code wiring
        tape_doc = {
            "observed_through": "2026-12-16T16:00:00+08:00",
            "markets": {
                "a-share": {
                    "quotes": [
                        {"id": "national_team_big12_net_flow_100m", "value": 48.0, "observed_at": "2026-12-16T15:30:00+08:00"},
                        {"id": "cffex_futures_basis_ann_pct", "value": -2.4, "observed_at": "2026-12-16T15:15:00+08:00"},
                    ]
                }
            },
        }
        ms_min = {
            "edition_id": "2026-12-16_1800",
            "as_of_cst": "2026-12-16T18:00:00+08:00",
            "markets": {"a_share": {}},
        }
        res_tape = ra.build_regime_axes_from_repo(
            REPO_ROOT,
            market_state=ms_min,
            gold_snapshot={},
            market_observation_tape=tape_doc,
            allow_disk_reads=False,
        )
        inds_t = {i["id"]: i for i in res_tape["axes"]["china_credit_policy"]["indicators"]}
        self.assertAlmostEqual(inds_t["national_team_big12_flow"]["value"], 48.0, places=2)
        self.assertAlmostEqual(inds_t["cffex_futures_basis"]["value"], -2.4, places=2)

        # 3. Future-dated ashare_capital_flow is strictly ignored (PIT fail-closed)
        ms_future = {
            **ms_min,
            "ashare_capital_flow": {
                "as_of_cst": "2026-12-17T09:00:00+08:00",
                "national_team_big12_net_flow_100m": 999.0,
                "cffex_futures_basis_ann_pct": 12.0,
            },
        }
        res_future = ra.build_regime_axes_from_repo(REPO_ROOT, market_state=ms_future, gold_snapshot={}, allow_disk_reads=False)
        inds_f = {i["id"]: i for i in res_future["axes"]["china_credit_policy"]["indicators"]}
        self.assertFalse(inds_f["national_team_big12_flow"]["available"])
        self.assertFalse(inds_f["cffex_futures_basis"]["available"])

        # 4. Exact 0.0 values are preserved (never dropped by falsy `or`), post-cutoff futures prices never leak,
        #    and naive ISO datetime with time component fails closed against tz-aware cutoff!
        ms_zero = {
            "edition_id": "2026-12-16_1800",
            "as_of_cst": "2026-12-16T18:00:00+08:00",
            "markets": {
                "a_share": {
                    "cffex_futures_basis_observation_date": "2026-12-16",
                    "cffex_futures_basis_ann_pct": 0.0,
                    "cffex_basis_ann_pct": 9.9,
                    "national_team_big12": {"total_net_flow_cny_100m": 0.0, "net_flow_100m": 88.0},
                }
            },
        }
        res_zero = ra.build_regime_axes_from_repo(REPO_ROOT, market_state=ms_zero, gold_snapshot={}, allow_disk_reads=False)
        inds_z = {i["id"]: i for i in res_zero["axes"]["china_credit_policy"]["indicators"]}
        self.assertTrue(inds_z["cffex_futures_basis"]["available"])
        self.assertEqual(inds_z["cffex_futures_basis"]["value"], 0.0)
        self.assertTrue(inds_z["national_team_big12_flow"]["available"])
        self.assertEqual(inds_z["national_team_big12_flow"]["value"], 0.0)

        ms_post_fut = {
            "edition_id": "2026-12-16_1800",
            "as_of_cst": "2026-12-16T18:00:00+08:00",
            "markets": {
                "a_share": {
                    "cffex_futures_basis_observation_date": "2026-12-17",
                    "if_futures_close": 4100.0,
                    "csi300_spot_close": 4000.0,
                    "cffex_days_to_expiry": 30,
                }
            },
        }
        res_post_fut = ra.build_regime_axes_from_repo(REPO_ROOT, market_state=ms_post_fut, gold_snapshot={}, allow_disk_reads=False)
        inds_pf = {i["id"]: i for i in res_post_fut["axes"]["china_credit_policy"]["indicators"]}
        self.assertFalse(inds_pf["cffex_futures_basis"]["available"])

        # Naive ISO datetime with time component fails closed against tz-aware cutoff
        self.assertFalse(ra._within_cutoff("2026-12-16T15:00:00", "2026-12-16T18:00:00+08:00"))
        self.assertTrue(ra._within_cutoff("2026-12-16T15:00:00+08:00", "2026-12-16T18:00:00+08:00"))
        self.assertTrue(ra._within_cutoff("2026-12-16", "2026-12-16T18:00:00+08:00"))


if __name__ == "__main__":
    unittest.main()

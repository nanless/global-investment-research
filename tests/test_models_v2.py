"""Comprehensive unit & end-to-end tests for Phase P2 Dual-Engine models_v2 & real-time evaluator."""

from __future__ import annotations

import math
import json
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import random
from statistics import NormalDist
from unittest.mock import patch
import unittest

from scripts.site_builder.realtime_eval_panel import render_realtime_eval_panel

from scripts import run_realtime_evaluation
from scripts.models_v2 import (
    ashare_valuation,
    hk_valuation,
    macro_alloc_v2,
    multifactor_ridge,
    non_equity_v2,
    risk_cones,
    scoring,
    short_term_signals,
    us_valuation,
)


class ModelsV2Tests(unittest.TestCase):
    def test_scoring_crps_brier_decomposition_hac_dm_and_pnl(self) -> None:
        # CRPS Gaussian vs tight quantile grid should closely agree
        grid = {q: math.sqrt(2.0) * 0.0 for q in (0.5,)}
        self.assertAlmostEqual(scoring.crps_from_quantiles(1.0, grid), 1.0, places=5)
        self.assertLess(scoring.crps_gaussian(0.0, 0.0, 1.0), scoring.crps_gaussian(3.0, 0.0, 1.0))

        # Stephenson (2008) exact continuous Brier identity: Brier == Reliability - Resolution + Uncertainty + WithinBin
        probs = [0.1, 0.2, 0.8, 0.9, 0.2, 0.7, 0.85, 0.15, 0.6, 0.4]
        outcomes = [0, 0, 1, 1, 0, 1, 1, 0, 1, 0]
        bd = scoring.brier_decomposition(probs, outcomes, n_bins=5)
        self.assertAlmostEqual(
            bd["brier"],
            bd["reliability"] - bd["resolution"] + bd["uncertainty"] + bd["within_bin_term"],
            places=5,
        )
        self.assertGreater(bd["brier_skill_score"], 0.5)

        # Diebold-Mariano clearly detects lower-loss model
        dm = scoring.diebold_mariano([0.10] * 30, [0.25 + (i % 3) * 0.01 for i in range(30)], horizon=5)
        self.assertLess(dm["dm_t_stat"], -5.0)
        self.assertGreater(dm["skill_pct"], 50.0)

        # Net economic P&L deducts turnover costs
        pnl = scoring.net_economic_pnl([1.0, 1.0, 0.0, 1.0], [0.02, -0.01, 0.03, 0.02], cost_bps=20.0)
        self.assertGreater(pnl["cumulative_return_pct"], 0.0)
        self.assertLess(pnl["max_drawdown_pct"], 0.0)

    def test_risk_cones_gjr_har_conformal_on_synthetic_vol_clustering(self) -> None:
        rng = random.Random(42)
        bars = []
        price = 100.0
        vol = 0.01
        for i in range(240):
            # GARCH-like volatility clustering with negative leverage shock
            z = rng.gauss(0.0, 1.0)
            ret = vol * z
            vol = math.sqrt(0.00001 + 0.10 * (ret ** 2) + (0.08 * (ret ** 2) if ret < 0 else 0.0) + 0.82 * (vol ** 2))
            open_p = price * math.exp(0.2 * ret)
            close_p = price * math.exp(ret)
            high_p = max(open_p, close_p) * (1.0 + abs(rng.gauss(0.0, vol * 0.5)))
            low_p = min(open_p, close_p) * max(0.5, 1.0 - abs(rng.gauss(0.0, vol * 0.5)))
            bars.append([f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}", open_p, high_p, low_p, close_p, 1000])
            price = close_p

        cone = risk_cones.walkforward_conformal_risk_cone(bars, horizon=5, min_train=60)
        self.assertGreater(cone["evaluation"]["samples"], 100)
        overlay = risk_cones.walkforward_conformal_risk_cone(bars, horizon=5, implied_vol_ann_pct=45)
        self.assertEqual(overlay["evaluation"], cone["evaluation"])
        self.assertEqual(overlay["live_overlay"]["samples"], 0)
        self.assertEqual(overlay["base_forecast_ann_vol_pct"], cone["forecast_ann_vol_pct"])
        self.assertEqual(overlay["live_overlay"]["base_cone_return_pct"], cone["cone_return_pct"])
        self.assertNotEqual(overlay["forecast_ann_vol_pct"], cone["forecast_ann_vol_pct"])
        q = cone["cone_return_pct"]
        self.assertLess(q["p05"], q["p10"])
        self.assertLess(q["p10"], q["p50"])
        self.assertLess(q["p50"], q["p90"])
        self.assertLess(q["p90"], q["p95"])
        self.assertLessEqual(cone["cvar_05_pct"], q["p05"])
        # Empirical 80% coverage should be well-calibrated (within [65%, 95%])
        self.assertGreaterEqual(cone["evaluation"]["coverage_80_pct"], 65.0)
        self.assertLessEqual(cone["evaluation"]["coverage_80_pct"], 95.0)

        # Change the suffix in the full walk-forward run. Compare the predictions actually
        # scored at every origin available in the prefix run, including overlapping outcomes.
        cut = 160
        mutated = [list(b) for b in bars]
        for bar in mutated[cut:]:
            bar[1:5] = [value * 3 for value in bar[1:5]]

        def scored_quantiles(data):
            calls = []
            def score(y, quantiles):
                calls.append(dict(quantiles))
                return scoring.crps_from_quantiles(y, quantiles)
            with patch.object(risk_cones, "crps_from_quantiles", side_effect=score):
                risk_cones.walkforward_conformal_risk_cone(data, horizon=5)
            return calls

        prefix = scored_quantiles(bars[:cut])
        self.assertGreater(len(prefix), 30)
        self.assertEqual(prefix, scored_quantiles(bars)[:len(prefix)])
        self.assertEqual(prefix, scored_quantiles(mutated)[:len(prefix)])

    def test_risk_cones_require_valid_ohlc_and_do_not_span_a_missing_session(self) -> None:
        first = date(2026, 4, 1)
        sessions = [(first + timedelta(days=i)).isoformat() for i in range(180)]
        bars = [[day, 100, 102, 98, 100 + i % 3] for i, day in enumerate(sessions)]

        baseline = risk_cones.walkforward_conformal_risk_cone(bars, session_days=sessions)
        with_early_gap = risk_cones.walkforward_conformal_risk_cone(
            bars[:35] + bars[36:], session_days=sessions,
        )
        after_gap = risk_cones.walkforward_conformal_risk_cone(bars[36:], session_days=sessions)
        self.assertEqual(with_early_gap["evaluation"], after_gap["evaluation"])
        self.assertLess(with_early_gap["evaluation"]["samples"], baseline["evaluation"]["samples"])
        self.assertEqual(with_early_gap["session_validation"]["first_used_day"], sessions[36])

        with self.assertRaises(risk_cones.InsufficientSessionHistory):
            risk_cones.walkforward_conformal_risk_cone(bars[:-10] + bars[-9:], session_days=sessions)
        with self.assertRaises(risk_cones.InsufficientSessionHistory):
            risk_cones.walkforward_conformal_risk_cone(bars[:-1], session_days=sessions)
        over_many_weeks = [
            [(first + timedelta(days=i * 9)).isoformat(), *bar[1:]] for i, bar in enumerate(bars)
        ]
        with self.assertRaises(risk_cones.InsufficientSessionHistory):
            risk_cones.walkforward_conformal_risk_cone(over_many_weeks)
        for invalid in (0, -1, math.nan, math.inf, True, 103):
            with self.subTest(invalid=invalid):
                changed = [[bar[0], *bar[1:]] for bar in bars]
                changed[120][4] = invalid
                with self.assertRaises(ValueError):
                    risk_cones.walkforward_conformal_risk_cone(changed, session_days=sessions)

    def test_live_risk_calendar_preserves_holidays_and_rejects_a_missing_real_close(self) -> None:
        repo = run_realtime_evaluation.REPO_ROOT
        kwargs = dict(include_ashare_panoramic=False, include_global_all_assets=False, include_backtest=False)
        live = run_realtime_evaluation.run_evaluation(repo, **kwargs)
        self.assertTrue(set(live["risk_status"]["a_share_shcomp"].values()) <= {"ready", "historical_reference"})
        self.assertEqual(live["risk_cones_5d"]["a_share_shcomp"]["session_validation"]["omitted_bars_before_gap"], 0)
        self.assertEqual(run_realtime_evaluation._risk_sessions(
            "a-share", "2026-09-30", "2026-10-08", "2026-10-08T15:00:00+08:00"),
            ["2026-09-30", "2026-10-08"],
        )
        for seconds, expected in (("12:59:59.999999", []), ("13:00:00", ["2026-11-27"])):
            with self.subTest(black_friday=seconds):
                self.assertEqual(run_realtime_evaluation._risk_sessions(
                    "us-stock", "2026-11-26", "2026-11-27", f"2026-11-27T{seconds}-05:00"),
                    expected,
                )
                bars = [["2026-11-26", 95, 95, 95, 95], ["2026-11-27", 100, 101, 99, 100]]
                selected = run_realtime_evaluation._risk_series_at_cutoff(
                    {"series": {"idx_SPX": {"bars": bars}}},
                    {"as_of_cst": f"2026-11-27T{seconds}-05:00"},
                )
                self.assertEqual([bar[0] for bar in selected["idx_SPX"]["bars"]], expected)
        bar = ["2026-12-03", 100, 101, 99, 100]
        core = {"series": {"idx_sh000001": {"bars": [bar]}}}
        closure = {"type": "full_holiday", "markets_affected": ["a_share"], "date_cst": bar[0]}
        state = {"as_of_cst": "2026-12-03T21:39:00+08:00", "calendar_overrides": [closure]}
        self.assertEqual(run_realtime_evaluation._risk_series_at_cutoff(core, state)["idx_sh000001"]["bars"], [])
        select = run_realtime_evaluation.select_known_shard

        def remove_close(*args, **kwargs):
            core, evidence = select(*args, **kwargs)
            core["series"]["idx_sh000001"]["bars"].pop(-8)
            return core, evidence

        with patch.object(run_realtime_evaluation, "select_known_shard", side_effect=remove_close):
            broken = run_realtime_evaluation.run_evaluation(repo, **kwargs)
        for horizon in ("5d", "20d"):
            self.assertEqual(broken["risk_status"]["a_share_shcomp"][horizon], "insufficient_data")
            self.assertEqual(broken["risk_errors"][f"a_share_shcomp/{horizon}"], "insufficient_uninterrupted_sessions")
            self.assertNotIn("a_share_shcomp", broken[f"risk_cones_{horizon}"])
            self.assertEqual(broken[f"risk_cones_{horizon}"]["hk_hsi"], live[f"risk_cones_{horizon}"]["hk_hsi"])

        def older_close(*args, **kwargs):
            core, evidence = select(*args, **kwargs)
            source = core["series"]["idx_sh000001"]
            source["bars"].pop()
            source["latest_date"] = source["bars"][-1][0]
            return core, evidence

        with patch.object(run_realtime_evaluation, "select_known_shard", side_effect=older_close):
            delayed = run_realtime_evaluation.run_evaluation(repo, **kwargs)
        for horizon in ("5d", "20d"):
            point = delayed[f"risk_cones_{horizon}"]["a_share_shcomp"]
            self.assertEqual(delayed["risk_status"]["a_share_shcomp"][horizon], "historical_reference")
            self.assertLess(point["as_of_date"], point["latest_completed_session"])
        self.assertIn('data-risk-state="historical_reference"', render_realtime_eval_panel(delayed))

    def test_market_risk_wrappers_require_contiguous_cash_sessions_for_new_inputs(self) -> None:
        cutoff = "2026-12-04T18:00:00+08:00"
        for market, model in (("a-share", ashare_valuation), ("hk-stock", hk_valuation), ("us-stock", us_valuation)):
            with self.subTest(market=market):
                dates = risk_cones.cash_session_days(market, "2026-04-01", "2026-12-03", cutoff)
                bars = [[day, 100, 102, 98, 100 + i % 3] for i, day in enumerate(dates)]
                broken = bars[:-8] + bars[-7:]
                raw = model._safe_walkforward_cone
                current = risk_cones.cash_risk_calculator(raw, market, cutoff, [], model.MAX_CONE_BARS)
                legacy = risk_cones.cash_risk_calculator(raw, market, None, [], model.MAX_CONE_BARS)
                self.assertIsNotNone(current(bars, horizon=5))
                self.assertIsNone(current(broken, horizon=5))
                self.assertIsNotNone(legacy(broken, horizon=5))

    def test_identical_model_and_gaussian_baseline_have_zero_loss_difference(self):
        for mu, sigma in [(0, 1), (4.1, 0.3), (-1, 0)]:
            q = {p: mu + sigma * NormalDist().inv_cdf(p) for p in risk_cones.QUANTILE_LEVELS}
            for y in (-5, -0.1, 0, 2, 10):
                self.assertEqual(scoring.crps_from_quantiles(y, q), scoring.gaussian_quantile_score(y, mu, sigma))

    def test_fsci_coverage_and_correlation_states(self):
        for corr, label in [(None, "待核"), (-0.1, "负相关"), (0, "相关为零"), (0.2, "弱正相关"), (0.35, "对冲可能减弱")]:
            with self.subTest(corr=corr):
                fsci = macro_alloc_v2.compute_fsci_7factor(eq_bond_corr_20d=corr)
                self.assertIsNone(fsci["fsci_score_0_100"])
                self.assertEqual(fsci["regime"], "insufficient_data")
                self.assertIn(label, render_realtime_eval_panel({"fsci_7factor": fsci}))

    def test_real_estimate_does_not_turn_effr_or_ux2_into_another_observation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "equity/state/klines").mkdir(parents=True)
            (root / "gold").mkdir()
            edition = "2026-12-02_1130"
            (root / "equity/state/market_state.json").write_text(json.dumps({
                "edition_id": edition, "as_of_cst": "2026-12-02T12:05:00+08:00",
            }))
            (root / "equity/state/klines/core.json").write_text('{"series":{}}')
            gold = {
                "edition_id": edition, "as_of_short": "2026-12-02 11:50",
                "sofr_pct": 4.2, "effr_pct": 4.0, "vix_close": 21, "vix_ux2_settle": 25,
            }
            (root / "gold/data_snapshot.json").write_text(json.dumps(gold))
            report = run_realtime_evaluation.run_evaluation(root, include_ashare_panoramic=False, include_global_all_assets=False)
            fsci = report["fsci_7factor"]
            self.assertEqual(fsci["sofr_minus_effr_bp_separate_reference"], 20)
            self.assertIn("funding_sofr_iorb", fsci["missing_components"])
            self.assertIn("vol_term_stress", fsci["missing_components"])
            self.assertIsNone(fsci["fsci_score_0_100"])

    def test_pair_windows_age_independently_and_require_twenty_returns(self):
        def series(days, power):
            return {"bars": [[f"2026-01-{i:02}", 0, 0, 0, 10 + i ** power] for i in range(1, days + 1)]}
        dataset = {"idx_SPX": series(28, 2), "cmd_XAU": series(28, 1), "rate_US10Y": series(26, 3)}
        gold = run_realtime_evaluation._equity_pair_window(dataset, "cmd_XAU")
        self.assertEqual((gold["samples"], gold["end_date"]), (20, "2026-01-28"))
        self.assertEqual(run_realtime_evaluation._equity_pair_window(dataset, "rate_US10Y")["end_date"], "2026-01-26")
        dataset["rate_US10Y"] = series(17, 3)
        self.assertIsNone(run_realtime_evaluation._equity_pair_window(dataset, "rate_US10Y")["correlation"])
        self.assertEqual(run_realtime_evaluation._equity_pair_window(dataset, "cmd_XAU"), gold)

    def test_satellite_inputs_and_retail_quotes_distinguish_scenarios(self):
        from scripts.models_v2.global_satellite_valuation import _compute_bespoke_index_valuation
        from scripts.models_v2.channel_scorer_v2 import _deposit_rate_inputs

        empty = _compute_bespoke_index_valuation("TOPIX", {}, {})
        self.assertEqual(empty["estimate_type"], "scenario")
        self.assertEqual(empty["input_basis"]["buyback_yield_pct"],
                         {"value": None, "kind": "pending", "source": None, "as_of": None})
        self.assertTrue(all(row["kind"] == "assumption" for key, row in empty["input_basis"].items()
                            if key != "buyback_yield_pct"))
        inputs = {"index_valuations": {"TOPIX": {
            "fwd_pe": 18, "field_evidence": {"fwd_pe": {"source": "published_index_data", "as_of": "2024-01-15"}},
        }}}
        updated = _compute_bespoke_index_valuation("TOPIX", {}, inputs)
        self.assertEqual(updated["input_basis"]["fwd_pe"]["kind"], "observation")
        self.assertNotEqual(updated["base_mispricing_pct"], empty["base_mispricing_pct"])
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "equity/state/multi_asset_channels.json"
            path.parent.mkdir(parents=True)
            edition = "2024-01-15_1800"
            self.assertEqual(_deposit_rate_inputs(root, date(2024, 1, 20), edition)["usd_retail_dep_pct"]["kind"], "assumption")
            path.write_text(json.dumps({"edition_id": edition, "as_of_date": "2024-01-15", "channels": [
                {"products": [{"code": "外资法人行", "name": "境内外资法人行1年期美元存款", "metric": "2.1%–3.0%"}]}
            ]}), encoding="utf-8")
            rate = _deposit_rate_inputs(root, date(2024, 1, 15), edition)["usd_retail_dep_pct"]
            self.assertEqual((rate["kind"], rate["as_of"], rate["value"]), ("catalogue_reference", "2024-01-15", 2.1))
            self.assertFalse(rate["executable"])
            for day, matching_edition in ((15, "2024-01-15_0730"), (10, "2024-01-10_1800"), (20, "2024-01-20_1800")):
                rates = _deposit_rate_inputs(root, date(2024, 1, day), matching_edition)
                self.assertEqual(rates["usd_retail_dep_pct"]["kind"], "assumption")

    def test_ashare_panorama_consumes_only_frozen_dependencies_for_past_cutoff(self):
        from scripts import freeze_research_inputs as frozen

        cutoff = "2024-01-15T10:00:00+08:00"
        quote_keys = ("core_klines", "etf_onshore_klines", "etf_crossborder_klines", "stocks_a_klines")
        archive = {
            "captured_at": cutoff,
            "source_sha256": {key: "a" * 64 for key in quote_keys},
            "inputs": {
                "market_state": {"as_of_cst": cutoff},
                **{key: {"read_from": key} for key in ("stock_challenger", "deep_dossiers")},
                **{key: {"generated_at_cst": cutoff, "series": {
                    "stk_600036": {"market": "a-share", "bars": [["2024-01-12", 7, 7, 7, 7]]},
                }} for key in quote_keys},
            },
        }
        frozen_state = {
            "edition_id": "2024-01-15_0730", "as_of_date": "2024-01-15", "as_of_cst": cutoff,
            "gold_locked": True, "active_nodes": [], "global_event_count": 0,
            "disclosure_parsed_count": 0, "quant_metrics": {},
        }
        with TemporaryDirectory() as directory, ExitStack() as context:
            root = Path(directory)
            state = root / "equity/state/market_state.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({"as_of_cst": "2024-01-16T10:00:00+08:00"}))
            lookup = context.enter_context(patch.object(frozen, "replay_inputs", return_value=archive))
            active = context.enter_context(patch.object(ashare_valuation, "build_active_causal_state", return_value=frozen_state))
            for name in ("_evaluate_31_sectors", "_evaluate_12_indices", "_evaluate_116_onshore_etfs"):
                context.enter_context(patch.object(ashare_valuation, name, return_value=[]))
            stocks = context.enter_context(patch.object(ashare_valuation, "_evaluate_76_ashare_stocks", return_value=[]))
            report = ashare_valuation.evaluate_ashare_panoramic(root, as_of_override=cutoff, include_backtest=False)
            self.assertEqual(report["input_sha256"], archive["source_sha256"])
            self.assertIs(active.call_args.kwargs["historical_inputs"], archive)
            self.assertEqual(stocks.call_args.args[1:3], tuple(archive["inputs"][key] for key in (
                "stock_challenger", "deep_dossiers",
            )))
            stock_quotes = stocks.call_args.args[3]
            self.assertEqual(stock_quotes["input_evidence"]["status"], "frozen_input")
            self.assertEqual(stock_quotes["series"]["stk_600036"]["bars"][-1][4], 7)
            archive["inputs"]["deep_dossiers"] = None
            with self.assertRaisesRegex(ValueError, "deep_dossiers"):
                ashare_valuation.evaluate_ashare_panoramic(root, as_of_override=cutoff, include_backtest=False)
            lookup.return_value = None
            with self.assertRaisesRegex(ValueError, "没有完整封存"):
                ashare_valuation.evaluate_ashare_panoramic(root, as_of_override=cutoff, include_backtest=False)

    def test_short_term_signals_pead_flow_and_sync_inav_tar(self) -> None:
        pead = short_term_signals.score_pead_event(
            actual_eps=2.40, expected_eps=2.00, surprise_scale=0.15, reaction_return_pct=4.5, relative_volume=2.5
        )
        self.assertEqual(pead["signal"], "positive_pead_drift")
        self.assertGreater(pead["pead_score"], 2.0)

        crowd = short_term_signals.score_flow_crowding(
            southbound_5d_z=1.8, margin_5d_z=1.2, cot_156w_pctile=94.0, short_interest_z=2.4
        )
        self.assertEqual(crowd["crowding_regime"], "extreme_long_crowding_reversal_risk")
        self.assertTrue(crowd["short_squeeze_watch"])

        # Sync-iNAV TAR detects overpriced reversion vs quota-constrained sticky premium
        etf = [1.00, 1.02, 1.05, 1.04, 1.02, 1.01, 1.03, 1.06, 1.09, 1.12]
        nav = [1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00]
        proxy = [100, 100.5, 101, 101.2, 101.0, 100.8, 101.0, 101.5, 101.8, 102.0]
        tar_free = short_term_signals.sync_inav_tar_signal(etf, nav, proxy, daily_limit_rmb=None)
        self.assertEqual(tar_free["regime"], "overpriced_avoid_or_redeem_arb")
        tar_capped = short_term_signals.sync_inav_tar_signal(etf, nav, proxy, daily_limit_rmb=500.0)
        self.assertEqual(tar_capped["regime"], "quota_constrained_sticky_premium")

    def test_multifactor_ridge_cholesky_and_walkforward(self) -> None:
        # Exact Cholesky check on SPD system
        sol = multifactor_ridge.cholesky_solve([[4.0, 1.0], [1.0, 3.0]], [1.0, 2.0])
        self.assertAlmostEqual(4.0 * sol[0] + sol[1], 1.0, places=9)
        self.assertAlmostEqual(sol[0] + 3.0 * sol[1], 2.0, places=9)

        # Synthetic panel with true positive factor 0 signal
        rng = random.Random(7)
        dates = [f"2026-d{t:03d}" for t in range(90)]
        panels = []
        fwd = []
        for _ in range(90):
            f0 = multifactor_ridge.cross_sectional_zscore([rng.gauss(0, 1) for _ in range(15)])
            f1 = multifactor_ridge.cross_sectional_zscore([rng.gauss(0, 1) for _ in range(15)])
            panels.append([[a, b] for a, b in zip(f0, f1)])
            fwd.append([0.02 * a + rng.gauss(0, 0.015) for a in f0])
        res = multifactor_ridge.walkforward_multifactor_eval(dates, panels, fwd, horizon=5, min_train_periods=30)
        self.assertGreater(res["mean_rank_ic"], 0.4)
        self.assertGreater(res["ic_hac_t_stat"], 3.0)

    def test_non_equity_v2_dns_cip_commodity_ou_and_personal_actuaries(self) -> None:
        dns = non_equity_v2.fit_dns_curve([1.0, 2.0, 5.0, 10.0, 30.0], [1.45, 1.55, 1.80, 2.10, 2.35])
        self.assertLess(dns["rmse_bp"], 5.0)
        self.assertAlmostEqual(non_equity_v2.eval_dns_yield(dns, 10.0), 2.10, delta=0.1)

        bond = non_equity_v2.bond_full_repricing_metrics(coupon_rate_pct=2.5, ytm_pct=2.5, maturity_years=10.0, roll_ytm_1y_pct=2.35)
        self.assertAlmostEqual(bond["dirty_price"], 100.0, places=2)
        self.assertGreater(bond["carry_plus_roll_1y_pct"], 2.5)

        cip = non_equity_v2.cip_hedged_spread(foreign_yield_pct=4.5, domestic_yield_pct=1.8, spot_fx=7.20, forward_1y_fx=7.02)
        self.assertAlmostEqual(cip["fx_hedge_carry_pct"], -2.5, places=2)
        self.assertLess(cip["hedged_foreign_yield_pct"], 2.0)

        comm = non_equity_v2.score_commodity_factors(
            front_price=80.0, deferred_price=77.0, months_apart=6.0,
            price_series=[70.0 + 0.12 * i for i in range(130)],
            inventory_current=410.0, inventory_same_week_5y=[440.0, 450.0, 455.0, 460.0, 445.0],
            cot_net_current=180000, cot_156w_history=[100000 + 1000 * i for i in range(156)],
        )
        self.assertEqual(comm["curve_structure"], "backwardation")
        self.assertLess(comm["seasonal_inventory_z"], -2.0)

        # OU credit spread reversion
        rng = random.Random(11)
        spreads = [100.0]
        for _ in range(120):
            spreads.append(100.0 + 0.90 * (spreads[-1] - 100.0) + rng.gauss(0, 3.0))
        spreads[-1] = 135.0
        ou = non_equity_v2.fit_ou_credit_spread(spreads, horizon_days=20)
        self.assertLess(ou["expected_change_bp"], -15.0)

        # 50-step CB binomial tree + REITs zero-terminal IRR + Pension EET + A/C + Mortgage
        cb = non_equity_v2.cb_binomial_price(stock_price=10.0, conv_price=10.0, years_to_maturity=4.0, coupon_rate_pct=1.0)
        self.assertGreater(cb["fair_price"], cb["bond_floor"])
        reit = non_equity_v2.reit_franchise_irr(market_price=10.0, annual_distribution=1.0, remaining_years=15)
        self.assertAlmostEqual(reit["surface_distribution_yield_pct"], 10.0, places=2)
        self.assertLess(reit["true_zero_terminal_irr_pct"], 6.0)
        self.assertGreater(reit["principal_return_illusion_pct"], 4.0)

        pen_20 = non_equity_v2.pension_eet_benefit(marginal_tax_pct=20.0, years_to_retire=20)
        pen_0 = non_equity_v2.pension_eet_benefit(marginal_tax_pct=0.0, years_to_retire=5, y_share_fee_saving_pct=0.0)
        self.assertTrue(pen_20["recommended"])
        self.assertFalse(pen_0["recommended"])

        ac = non_equity_v2.fund_ac_breakeven_days(a_front_fee_pct=0.15, c_service_fee_pa_pct=0.40)
        self.assertAlmostEqual(ac["breakeven_days"], 136.9, delta=0.5)
        mort = non_equity_v2.mortgage_prepay_hurdle(mortgage_rate_pct=3.20, candidate_after_tax_yield_pct=1.70)
        self.assertTrue(mort["prefer_prepay"])

    def test_macro_fsci_erp_risk_parity_and_ah_parity(self) -> None:
        clk = macro_alloc_v2.macro_clock_4axis(growth_z=-0.8, inflation_z=1.2, liquidity_z=-0.5, policy_z=0.1)
        self.assertEqual(clk["quadrant"], "stagflation_squeeze")

        erp = macro_alloc_v2.compute_real_erp(pe_ttm=22.0, nominal_10y_pct=4.4, breakeven_inflation_pct=2.3, buyback_yield_pct=1.8)
        self.assertGreater(erp["real_erp_pct"], erp["nominal_erp_pct"])
        self.assertEqual(erp["total_return_real_erp_pct"], erp["real_erp_pct"])
        self.assertTrue(erp["buyback_double_count_eliminated"])

        fsci = macro_alloc_v2.compute_fsci_7factor(vix=32.0, vix_to_vix3m=1.08, move=130.0, hy_oas_pct=5.2, sofr_iorb_bp=12.0, usdjpy_3d_pct=-3.4, eq_bond_corr_20d=0.55)
        self.assertEqual(fsci["regime"], "red_crisis_defense")
        self.assertTrue(fsci["bond_hedge_impaired"])

        # Risk parity strictly zeros gold when gold_locked=True
        rng = random.Random(3)
        rets = {
            "a_share": [rng.gauss(0, 0.012) for _ in range(60)],
            "us_stock": [rng.gauss(0, 0.010) for _ in range(60)],
            "bond": [rng.gauss(0, 0.003) for _ in range(60)],
            "gold": [rng.gauss(0, 0.009) for _ in range(60)],
        }
        rp_locked = macro_alloc_v2.risk_parity_allocate(rets, gold_locked=True)
        self.assertEqual(rp_locked["weights"]["gold"], 0.0)
        self.assertAlmostEqual(sum(rp_locked["weights"].values()), 1.0, places=3)
        self.assertGreater(rp_locked["weights"]["bond"], rp_locked["weights"]["a_share"])

        # A/H parity: >1y hold needs >25% premium for H (20% tax) to beat A (0% tax)
        ah_low = macro_alloc_v2.ah_after_tax_parity(a_price_cny=10.0, h_price_hkd=10.0, hkd_cny_fx=0.92, a_div_cny=0.5, h_div_hkd=0.5 / 0.92, hold_bucket=">1y")
        self.assertEqual(ah_low["prefer_leg"], "A")
        self.assertAlmostEqual(ah_low["breakeven_ah_premium_pct"], round((0.5 / (0.5 * 0.8 - 9.2 * 0.00075) - 1) * 100, 2), places=2)

    def test_realtime_evaluation_runs_end_to_end_on_live_repo_klines(self) -> None:
        report = run_realtime_evaluation.run_evaluation()
        self.assertEqual(report["schema_version"], 2)
        self.assertIn("a_share_shcomp", report["risk_cones_5d"])
        self.assertIn("us_sp500", report["risk_cones_5d"])
        self.assertIn("gold_xau", report["risk_cones_5d"])
        self.assertIn("fsci_score_0_100", report["fsci_7factor"])
        # Live repo currently has Gold Tier-0 lock -> risk parity must keep gold weight == 0
        if report["gold_locked"] and report["risk_parity_equity_gold_sleeve"]:
            self.assertEqual(report["risk_parity_equity_gold_sleeve"]["weights"]["gold"], 0.0)

    def test_remediation_regressions_81bar_sector_missing_shrinkage_5d_catalyst_and_iso_z(self) -> None:
        from scripts.gir_core import news_materials
        from scripts.models_v2 import commodity_state_engine, commodity_valuation, fixed_income_factor_graph
        from scripts import publish_site

        # 1. Python 3.9+ ISO-8601 Z suffix parsing in news_materials._instant
        dt_z = news_materials._instant("2026-12-04T09:30:00Z")
        self.assertIsNotNone(dt_z)
        self.assertEqual(dt_z.utcoffset(), timedelta(0))

        # 2. Atomic 0o600 file permissions in publish_site._save_json
        with TemporaryDirectory() as tmp:
            secret_file = Path(tmp) / "edition-push-test.json"
            publish_site._save_json(secret_file, {"ok": True})
            self.assertEqual(secret_file.stat().st_mode & 0o777, 0o600)

        # 3. Missing-all-multiples sectors return None mispricing instead of fake 0.0% dividend spread
        missing_sec = ashare_valuation._evaluate_31_sectors(
            {"node_raw_intensities": {}, "vol_only_intensities": {}, "quant_metrics": {"cn10y_pct": 1.85}},
            {"markets": {"a_share": {}}},
        )
        self.assertEqual(len(missing_sec), 31)
        self.assertTrue(all(row["base_mispricing_pct"] is None for row in missing_sec))
        self.assertTrue(all(row["adjusted_mispricing_pct"] is None for row in missing_sec))
        self.assertTrue(all(row["adjusted_status_zh"] == "估值证据待核" for row in missing_sec))

        # 4. Risk cone evaluation exposes conformal shrinkage diagnostics
        first = date(2026, 3, 1)
        bars = [
            [(first + timedelta(days=i)).isoformat(), 100.0, 102.5, 98.5, 100.0 + (i % 5) * 0.4, 1000]
            for i in range(180)
        ]
        cone = risk_cones.walkforward_conformal_risk_cone(bars, horizon=5, min_train=55)
        for diag_key in ("calib_samples", "effective_blocks", "empirical_weight", "aci_scale"):
            self.assertIn(diag_key, cone["evaluation"])
        self.assertGreaterEqual(cone["evaluation"]["empirical_weight"], 0.0)
        self.assertLessEqual(cone["evaluation"]["empirical_weight"], 1.0)

        # 5. Commodity 159981 slices strictly [-81:] bars when 150 bars exist + NG note clarifies missing EIA storage
        repo = run_realtime_evaluation.REPO_ROOT
        c_state = commodity_state_engine.build_commodity_causal_state(repo)
        ng_nodes = [n for n in c_state["active_nodes"] if n["node_id"] == "NG_STORAGE_WEATHER_HDD"]
        if ng_nodes and "EIA储气待核" in ng_nodes[0]["evidence_zh"]:
            self.assertIn("库存分项待核", ng_nodes[0]["evidence_zh"])
        c_state["_etf_onshore_kl"] = {
            "series": {
                "etf_159981": {
                    "currency": "CNY",
                    "bars": [
                        [(first + timedelta(days=i)).isoformat(), 1.50 + 0.001 * i, 1.55 + 0.001 * i, 1.45 + 0.001 * i, 1.50 + 0.001 * i, 5000]
                        for i in range(150)
                    ],
                }
            }
        }
        gold_l1 = commodity_valuation._evaluate_gold_layer1(c_state)
        _, bm_by_id = commodity_valuation._evaluate_17_benchmarks(c_state, gold_l1)
        etfs_17 = commodity_valuation._evaluate_17_etfs(repo, c_state, bm_by_id)
        e159981 = next(e for e in etfs_17 if e["code"] == "159981")
        self.assertEqual(e159981["extra_metrics"]["window_bars_used"], 81)

        # 6. Fixed-income 5d catalyst volatility excludes >7d distant events
        fi_sig = fixed_income_factor_graph.extract_fixed_income_signals(repo)
        self.assertIn("vol_only_intensities_5d", fi_sig)
        self.assertLessEqual(set(fi_sig["vol_only_intensities_5d"]), set(fi_sig["vol_only_intensities"]))


if __name__ == "__main__":
    unittest.main()

from copy import deepcopy
from datetime import date, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.freeze_research_inputs import MODEL_FILES, MODEL_REQUIRED, _model_input_visible, _model_version, replay_inputs
from scripts.gir_core.events import cutoff_time
from scripts.models_v2 import ashare_valuation, news_liquidity_engine, us_news_liquidity_engine, us_valuation
from scripts.models_v2.ashare_index_rebalance import SOURCE_PATH, read_review, reviewed_rebalance
from scripts.models_v2.equity_financial_evidence import read_releases


ROOT = Path(__file__).resolve().parent.parent


class ReviewedEquityNewsValuationTests(unittest.TestCase):
    def test_us_gdp_and_pce_require_the_authentic_bea_packet_and_each_receipt_time(self):
        cutoff = "2026-12-03T21:39:00+08:00"
        market = {"edition_id": "2026-12-03_1800", "as_of_cst": cutoff}
        stored_bare = {
            "edition_id": market["edition_id"], "as_of_short": "2026-12-03 21:33",
            "us_q3_gdp_2nd_pct": 4.3, "us_core_pce_oct_yoy_pct": 3.3, "us_core_pce_oct_mom_pct": 0.3,
            "us_initial_claims_k": 181, "us_initial_claims_observation_date": "2026-11-28",
            "us_initial_claims_received_at": "2026-12-03T21:30:11.492997+08:00",
            "us_initial_claims_source": "https://www.dol.gov/ui/data.pdf",
        }

        def run(gold, *, legacy=False, evidence=None, end=cutoff):
            shocks, values, _ = us_news_liquidity_engine.extract_us_quant_signals(
                {**market, "as_of_cst": end}, gold, {}, date.fromisoformat(end[:10]),
                legacy_valuation_inputs=legacy, bea_evidence=evidence,
            )
            return {s["node_id"]: s["intensity"] for s in shocks}, values

        current, bare = run(stored_bare)
        self.assertEqual(current["US_MACRO_GROWTH_LABOR"], 0.35)
        self.assertNotIn("US_INFLATION_STICKINESS", current)
        self.assertIsNone(bare["us_q3_gdp_2nd_pct"])
        self.assertIsNone(bare["us_core_pce_oct_yoy_pct"])
        self.assertIsNone(bare["us_core_pce_oct_mom_pct"])
        legacy, _ = run(stored_bare, legacy=True)
        self.assertEqual((legacy["US_MACRO_GROWTH_LABOR"], legacy["US_INFLATION_STICKINESS"]), (0.774, 0.729))

        verified = json.loads((ROOT / us_news_liquidity_engine.BEA_EVIDENCE_PATH).read_bytes())
        gdp, pce = verified["records"]
        equity_cutoff = cutoff_time(verified["captured_at"]).isoformat()
        for row in (gdp, pce):
            when = cutoff_time(row["received_at"])
            earlier = (when - timedelta(microseconds=1)).isoformat()
            self.assertTrue(all(run(stored_bare, evidence=verified, end=earlier)[1][key] is None
                                for key in row["values"]))
            self.assertTrue(all(run(stored_bare, evidence=verified, end=when.isoformat())[1][key] == val
                                for key, val in row["values"].items()))
        self.assertEqual(run(stored_bare, evidence=verified, end=equity_cutoff)[0]["US_INFLATION_STICKINESS"], 0.729)
        for field, new_value in (
            ("values", {"us_q3_gdp_2nd_pct": 44.0}),
            ("observation_date", "2026-06-30"),
            ("source_sha256", "0" * 64),
            ("source_url", gdp["source_url"].replace("second", "advance")),
            ("received_at", "2026-11-25T08:29:59.999999-05:00"),
        ):
            with self.subTest(field=field):
                edited = {**verified, "records": [{**gdp, field: new_value}, pce]}
                self.assertIsNone(run(stored_bare, evidence=edited, end=equity_cutoff)[1]["us_q3_gdp_2nd_pct"])

    def test_ashare_same_day_conflict_and_pending_split_cannot_resume_dossier_valuation(self):
        code, key = "600919", "a-share:600919"
        market_day = "2026-12-03"
        dossier = json.loads((ROOT / "equity/state/deep_dossiers.json").read_bytes())["dossiers"][key]
        klines = {"series": {f"stk_{code}": {"bars": [[market_day, 80, 80, 80, 80]]}}}

        def run(price, annual_status=None, *, legacy=False):
            challenger = {"stocks": [{
                "key": key, "market": "a-share", "sector": "银行",
                "assessment": {"valuation_price_day": market_day, "valuation_price": price,
                               "earnings_yield_pct": 4.0, "annual_eps_status": annual_status},
            }]}
            return ashare_valuation._evaluate_76_ashare_stocks(
                {}, challenger, {"dossiers": {key: dossier}}, klines, {}, legacy_valuation_inputs=legacy,
            )[0]

        self.assertEqual(run(80)["stock_pe"], 25)
        self.assertEqual(run(100, legacy=True)["stock_pe"], 6.7)
        for row, issue in ((run(100), "conflicting_same_day_price"), (run(80, "年度后拆股需调整"), "share_basis_unresolved"),
                           (run(80, "分拆后持续经营收益待核"), "share_basis_unresolved")):
            self.assertEqual(row["valuation_input_issue"], issue)
            self.assertEqual(row["adjusted_status_zh"], "本期估值待核")
            for field in ("stock_pe", "earnings_yield_pct", "base_mispricing_pct", "adjusted_mispricing_pct"):
                self.assertIsNone(row[field])

    def test_micron_dossier_conditions_never_become_observed_cycle_evidence(self):
        for fwd_pe, eps_yoy in ((3.3, 200), (20, -10), (None, None)):
            with self.subTest(fwd_pe=fwd_pe, eps_yoy=eps_yoy):
                bundle = {"MU": {"name": "美光科技", "sector_zh": "信息技术", "fwd_pe_mid": fwd_pe,
                                 "eps_yoy_pct": eps_yoy, "preferred_pe": fwd_pe}}
                actual, = us_valuation._evaluate_80_us_stocks({}, bundle, {}, {})
                self.assertFalse(actual["peak_cycle_guard"])
                self.assertIsNone(actual["adjusted_mispricing_pct"])
                self.assertIsNone(actual["new_buy_allowed"])
                self.assertEqual(actual["cycle_valuation_scenario"]["base_sensitivity_pct"], -7.06)
                self.assertEqual(actual["cycle_valuation_scenario"]["forward_growth_evidence"], "unverified")
                old, = us_valuation._evaluate_80_us_stocks({}, bundle, {}, {}, legacy_valuation_inputs=True)
                self.assertTrue(old["peak_cycle_guard"])
                self.assertEqual(old["base_mispricing_pct"], -7.06)
        peer = {"AMD": {"name": "AMD", "sector_zh": "信息技术", "preferred_pe": 31.0}}
        industry = us_valuation._evaluate_11_gics_sectors({}, {**peer, **bundle}, {})
        sector = next(row for row in industry if row["sector_zh"] == "信息技术")
        self.assertEqual(sector["constituent_median_multiple"], 31.0)

    def test_crm_real_same_period_receipt_changes_valuation_without_creating_a_forecast_signal(self):
        releases = read_releases(ROOT)
        row = next(row for row in releases["releases"]
                   if row["security"] == "us-stock:CRM" and row["period"]["end"] == "2026-10-31")
        source = row["source"]
        received = cutoff_time(source["received_at"])
        previous = received - timedelta(microseconds=1)
        # Keep upstream factors identical so that the two normal-entry runs differ
        # only in whether they may use the actual filing. The live edition moves.
        causal_state = us_valuation.build_us_active_causal_state(ROOT)
        with patch.object(us_valuation, "read_releases", return_value={**releases, "releases": [row]}):
            with patch.object(us_valuation, "build_us_active_causal_state",
                              return_value={**causal_state, "as_of_cst": previous.isoformat()}):
                original = us_valuation.evaluate_us_panoramic(ROOT, include_backtest=False)
            with patch.object(us_valuation, "build_us_active_causal_state",
                              return_value={**causal_state, "as_of_cst": received.isoformat()}):
                visible = us_valuation.evaluate_us_panoramic(ROOT, include_backtest=False)
        a = next(row for row in original["stocks"] if row["code"] == "CRM")
        b = next(row for row in visible["stocks"] if row["code"] == "CRM")
        self.assertNotIn("accounting_valuation", a)
        report = b["accounting_valuation"]
        self.assertEqual(report["observed"]["source"], source)
        self.assertEqual(report["observed"]["revenue_yoy_pct"], 13.36)
        self.assertEqual(report["observed"]["operating_cash_flow_yoy_pct"], -29.45)
        self.assertAlmostEqual(report["observed"]["operating_margin_pct"], 100 * 2657 / 11630, places=4)
        self.assertAlmostEqual(report["observed"]["operating_cash_flow_margin_pct"], 100 * 1634 / 11630, places=4)
        self.assertRegex(report["observed"]["review_sha256"], r"^[a-f0-9]{64}$")
        self.assertGreater(report["estimate"]["fair_ev_to_sales_operating"], report["estimate"]["fair_ev_to_sales_cash_conversion"])
        self.assertNotEqual(a["base_mispricing_pct"], b["base_mispricing_pct"])
        for field in ("drift_5d_pct", "drift_20d_pct", "cone_5d", "cone_20d"):
            self.assertEqual(a.get(field), b.get(field))
        for window in b["evidence_assessment"]["event_windows"].values():
            self.assertIsNone(window["return_effect"])
            self.assertIsNone(window["expectation_surprise"])
        def xlk(model):
            return next(row["adjusted_mispricing_pct"] for row in model["etfs"] if row["code"] == "XLK")
        self.assertEqual(xlk(original), xlk(visible))

        forged = deepcopy(row)
        forged["metrics"]["operating_profit"][0] = 6657
        self.assertIsNone(us_valuation._crm_reported_valuation_inputs(
            {**releases, "releases": [forged]}, received.isoformat(),
        ))

    def test_ftse_review_pins_identity_receipt_and_implementation_boundaries(self):
        report = read_review(ROOT)
        received = cutoff_time(report["captured_at"])
        before = received - timedelta(microseconds=1)
        self.assertEqual(MODEL_FILES["ashare_index_rebalance"], SOURCE_PATH)
        self.assertFalse(_model_input_visible("ashare_index_rebalance", report, before))
        self.assertTrue(_model_input_visible("ashare_index_rebalance", report, received))
        self.assertIsNone(reviewed_rebalance(report, before.isoformat()))
        amended = deepcopy(report)
        amended["verified_a_share_changes"]["300308"] = "addition"
        self.assertIsNone(reviewed_rebalance(amended, received.isoformat()))
        for cutoff, expected in (
            (received.isoformat(), "announced"),
            ("2026-12-18T14:59:59.999999+08:00", "announced"),
            ("2026-12-18T15:00:00+08:00", "implementation_window"),
            ("2026-12-21T09:29:59.999999+08:00", "implementation_window"),
            ("2026-12-21T09:30:00+08:00", "effective_session"),
            ("2026-12-22T09:30:00+08:00", "historical_membership_change"),
        ):
            selected = reviewed_rebalance(report, cutoff)
            self.assertEqual(selected["stage"], expected)
            self.assertIsNone(selected["return_effect"])

    def test_ftse_normal_ashare_entry_maps_seven_listings_without_group_or_fund_repricing(self):
        model = ashare_valuation.evaluate_ashare_panoramic(ROOT, include_backtest=False)
        with patch("scripts.models_v2.news_liquidity_engine.read_review", return_value=None):
            without_receipt = ashare_valuation.evaluate_ashare_panoramic(ROOT, include_backtest=False)
        matched = {
            row["code"]: row["index_rebalance_observations"][0]
            for row in model["a_share_stocks_76"] if "index_rebalance_observations" in row
        }
        self.assertEqual({code: row["change"] for code, row in matched.items()}, {
            "600919": "addition", "002714": "addition", "300760": "addition", "600309": "addition",
            "603986": "deletion", "688008": "deletion", "300274": "deletion",
        })
        self.assertTrue(all(row["benchmark_id"] == "ftse_china_a50" for row in matched.values()))
        self.assertNotIn("300308", matched)
        self.assertNotIn("002475", matched)
        self.assertNotIn("index_rebalance_review", without_receipt)
        self.assertEqual(model["active_factor_radar"], without_receipt["active_factor_radar"])
        for group in ("indices_12", "sectors_31", "onshore_etfs_116"):
            self.assertEqual(model[group], without_receipt[group])
        for node in model["active_factor_radar"]:
            self.assertFalse(any(model["index_rebalance_review"]["source_url"] == source.get("source_url")
                                 for source in node["sources"]))

    def test_ftse_report_is_frozen_for_new_replays_and_never_added_to_old_ones(self):
        report = read_review(ROOT)
        edition, cutoff = "2026-12-03_1800", "2026-12-03T21:39:00+08:00"
        first = cutoff_time(cutoff).astimezone(timezone.utc)
        latest = first + timedelta(seconds=1)
        state = {"edition_id": edition, "as_of_cst": cutoff}
        calendar = {**state, "policy_briefs": [{
            "id": "cn_hk_ftse_china_q4_review_20261203e", "source_url": report["source_url"],
            "headline": "富时中国 A50 季度调样", "date_cst": "2026-12-03", "region": "CN",
            "affected_markets": ["a_share"],
        }]}
        required = {"policy_calendar": calendar, "etf_universe": {**state, "etfs": []}}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for key in MODEL_REQUIRED:
                path = root / MODEL_FILES[key]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(required.get(key, state)), encoding="utf-8")
            for path, content in _model_version(root, first):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            (root / SOURCE_PATH).write_bytes((ROOT / SOURCE_PATH).read_bytes())
            for path, content in _model_version(root, latest):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            (root / SOURCE_PATH).unlink()

            archive_old = replay_inputs(root, first)
            archive_new = replay_inputs(root, latest)
            old = news_liquidity_engine.build_active_causal_state(root, historical_inputs=archive_old)
            new = news_liquidity_engine.build_active_causal_state(root, historical_inputs=archive_new)
            self.assertNotIn("index_rebalance_review", old)
            self.assertIn("CN_INDEX_REBALANCE_SUPPLY", old["vol_only_intensities"])
            self.assertEqual(new["index_rebalance_review"]["source_sha256"], report["source_sha256"])
            self.assertNotIn("CN_INDEX_REBALANCE_SUPPLY", new["vol_only_intensities"])

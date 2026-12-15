from __future__ import annotations

from datetime import datetime, timedelta
import json
import math
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.edition_inventory import DIR, read_packet
from scripts.gir_core.gold_authorization import ENTRY_GATE_IDS, gold_buy_authorized
from scripts.models_v2 import risk_cones
from scripts.models_v2.etf_inventory_helper import (
    load_enriched_etf_inventory,
    validated_premium_observation,
)
from scripts.run_realtime_evaluation import ALLOCATION_SERIES, _cny_allocation_returns, run_evaluation


ROOT = Path(__file__).resolve().parents[1]
EDITION = "2026-12-02_1800"
CUTOFF = "2026-12-02T18:33:00+08:00"


class InvestmentDecisionInputContractTests(unittest.TestCase):
    def test_gold_positive_authorization_is_bounded_by_the_edition(self):
        verified = {
            "edition_id": EDITION,
            "as_of_short": "2026-12-02 18:00",
            "sge_same_ts_premium_rmb": 1, "vix_close": 20, "spread_2y_ff_bp": 15,
            "gold_dual_track": {
                "status": "ok", "effective_vol_ann_pct": 21, "track_a_pct": 5,
                "track_b_pct": 2, "tsmom_clipped": 0.5, "macro_factor": 0.7,
            },
            "new_buy_allowed": True,
            "tier_code": "Tier 1",
            "tier1_passed": 4,
            "tier1_total": 4,
            "tier1_gates": [{"id": key, "passed": True} for key in ENTRY_GATE_IDS],
        }
        self.assertTrue(gold_buy_authorized(verified, edition=EDITION, cutoff=CUTOFF))
        for invalid in (
            {"new_buy_allowed": "true"},
            {"tier_code": "Tier 0"},
            {"tier1_gates": [{"passed": True}] * 3 + [{"passed": False}]},
            {"tier1_gates": [{"id": "vix", "passed": True}] * 4},
            {"edition_id": "2026-12-02_1130"},
            {"as_of_short": "2026-12-02 18:34"},
            {"as_of_cst": "2026-12-02T19:00:00+08:00"},
        ):
            with self.subTest(invalid=invalid):
                self.assertFalse(gold_buy_authorized({**verified, **invalid}, edition=EDITION, cutoff=CUTOFF))
        self.assertFalse(gold_buy_authorized(verified, edition=EDITION, cutoff="2026-12-03T00:01:00+08:00"))
        self.assertTrue(gold_buy_authorized(
            {**verified, "as_of_cst": "2026-12-02T10:00:15+00:00"}, edition=EDITION, cutoff=CUTOFF,
        ))

    def test_missing_gold_authorization_keeps_normal_allocation_locked(self):
        original_read = Path.read_bytes

        def read_without_flags(path):
            data = original_read(path)
            if path != ROOT / "gold/data_snapshot.json":
                return data
            snapshot = json.loads(data)
            snapshot.pop("new_buy_allowed")
            snapshot.pop("tier_code")
            return json.dumps(snapshot).encode()

        with patch.object(Path, "read_bytes", read_without_flags):
            result = run_evaluation(ROOT, include_ashare_panoramic=False, include_global_all_assets=False)
        self.assertTrue(result["gold_locked"])
        self.assertEqual(result["risk_parity_equity_gold_sleeve"]["weights"]["gold"], 0)
        self.assertEqual(result["allocation_input_window"]["currency"], "CNY")
        self.assertIn("core_klines#fx_USDHKD", result["allocation_input_window"]["source_selectors"])

    def test_common_currency_returns_follow_both_fx_legs(self):
        def quotes(first, last):
            return {"bars": [["2026-12-01", None, None, None, first], ["2026-12-02", None, None, None, last]]}
        series = {
            "idx_sh000300": quotes(100, 100), "idx_hkHSI": quotes(100, 100),
            "idx_SPX": quotes(100, 100), "cmd_XAU": quotes(100, 100),
            "fx_USDCNY": quotes(6, 7), "fx_USDHKD": quotes(7.8, 7.9),
        }
        _, returns = _cny_allocation_returns(series)
        self.assertEqual(returns["a_share"], [0.0])
        self.assertAlmostEqual(returns["hk_stock"][0], math.log((7 / 7.9) / (6 / 7.8)))
        self.assertAlmostEqual(returns["us_stock"][0], math.log(7 / 6))
        self.assertAlmostEqual(returns["gold"][0], math.log(7 / 6))
        series.pop("fx_USDHKD")
        self.assertEqual(_cny_allocation_returns(series), ([], {}))

    def test_later_daily_bars_do_not_change_the_normal_portfolio_window(self):
        original_read = Path.read_bytes
        kwargs = {"include_ashare_panoramic": False, "include_global_all_assets": False}
        baseline = run_evaluation(ROOT, **kwargs)

        later_day = (datetime.fromisoformat(baseline["snapshot_cutoff_cst"]).date() + timedelta(days=1)).isoformat()

        def read_with_later_bars(path):
            data = original_read(path)
            if path != ROOT / "equity/state/klines/core.json":
                return data
            core = json.loads(data)
            for key in ALLOCATION_SERIES.values():
                final = core["series"][key]["bars"][-1]
                core["series"][key]["bars"].append([later_day, *final[1:4], final[4] * 5, final[5]])
            return json.dumps(core).encode()

        with patch.object(Path, "read_bytes", read_with_later_bars):
            result = run_evaluation(ROOT, **kwargs)
        self.assertEqual(result["allocation_input_window"], baseline["allocation_input_window"])
        self.assertEqual(result["risk_parity_equity_gold_sleeve"], baseline["risk_parity_equity_gold_sleeve"])

    def test_real_inventory_requires_comparable_received_values(self):
        packet = read_packet(ROOT / DIR / EDITION)
        record = next(row for row in packet["rows"] if row["code"] == "SGOV")
        observed = validated_premium_observation(record, CUTOFF)
        self.assertIsNotNone(observed)
        self.assertEqual(observed["basis"], "same_day_nav")
        calculated = (record["close"] / record["nav"] - 1.0) * 100.0
        self.assertAlmostEqual(observed["premium_pct"], calculated)
        tampered = {**record, "deviation_pct": 30}
        self.assertEqual(validated_premium_observation(tampered, CUTOFF), observed)
        for replacement in (
            {"quote_received_at": "2026-12-02T18:45:00+08:00"},
            {"last_nav_date": "2026-11-30"},
            {"nav_currency": "EUR"},
            {"price_sources": record["price_sources"][:1]},
            {"nav_sources": []},
            {"suspended": True},
            {"trade_status": "halted"},
        ):
            with self.subTest(replacement=replacement):
                self.assertIsNone(validated_premium_observation({**record, **replacement}, CUTOFF))
        qdii = next(row for row in packet["rows"] if row["code"] == "513300")
        self.assertIsNone(validated_premium_observation(qdii, CUTOFF))
        self.assertIsNotNone(validated_premium_observation(record, CUTOFF, require_latest_session=True))
        later = "2026-12-03T18:33:00+08:00"
        self.assertIsNotNone(validated_premium_observation(record, later))
        self.assertIsNone(validated_premium_observation(record, later, require_latest_session=True))

    def test_loader_does_not_read_later_edition(self):
        early = load_enriched_etf_inventory(ROOT, cutoff="2026-12-02T17:54:00+08:00")
        late = load_enriched_etf_inventory(ROOT, cutoff=CUTOFF)
        self.assertTrue(early)
        self.assertNotEqual(early["510300"].get("quote_received_at"), late["510300"].get("quote_received_at"))
        self.assertIsNone(late["513300"]["deviation_pct"])
        self.assertIsNotNone(late["SGOV"]["validated_premium"])

    def test_iopv_claims_without_a_verified_feed_stay_out_of_model_inputs(self):
        packet = read_packet(ROOT / DIR / EDITION)
        row = next(item for item in packet["rows"] if item["code"] == "510300")
        quote = {
            "close": row["close"], "iopv": row["close"],
            "observed_at": "2026-12-02T15:00:00+08:00", "iopv_at": "2026-12-02T15:00:00+08:00",
            "currency": "CNY", "source": "交易所 IOPV",
            "source_kind": "exchange",
            "source_url": "https://query.sse.com.cn/iopv/510300",
            "received_at": "2026-12-02T15:01:00+08:00", "response_sha256": "a" * 64,
        }
        self.assertIsNone(validated_premium_observation({**row, "iopv_observation": quote}, CUTOFF))
        for changes in (
            {"source_url": "https://query.sse.com.cn/iopv/510310"},
            {"source_url": "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-11-24/510300_20261124_2XJH.pdf"},
            {"source_kind": "catalogue_observation"},
            {"iopv_at": "2026-12-02T14:59:00+08:00"},
            {"received_at": "2026-12-02T18:40:00+08:00"},
            {"close": row["close"] + 0.02},
        ):
            with self.subTest(changes=changes):
                malformed = {**row, "iopv_observation": {**quote, **changes}}
                self.assertIsNone(validated_premium_observation(malformed, CUTOFF))

    def test_late_core_revision_and_late_gold_metrics_are_excluded(self):
        kwargs = {"include_ashare_panoramic": False, "include_global_all_assets": False}
        archive = Path("research/snapshots/2026-12-01-midday")
        archived_core = archive / "assets/klines/core.json"
        witness = Path("research/source-archive/2026-12-01_1130/manifest.json")
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for source in (archive / "snapshot.json", archived_core, witness):
                target = root / source
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(ROOT / source, target)

            state = root / "equity/state/market_state.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({"edition_id": EDITION, "as_of_cst": CUTOFF}), encoding="utf-8")
            active = root / "equity/state/klines/core.json"
            active.parent.mkdir()
            core = json.loads((root / archived_core).read_bytes())
            core["generated_at_cst"] = "2026-12-02T18:46:05+08:00"
            active.write_text(json.dumps(core), encoding="utf-8")
            gold_path = root / "gold/data_snapshot.json"
            gold_path.parent.mkdir()
            gold = {"edition_id": EDITION, "as_of_short": "2026-12-02 18:00", "vix_close": 17.25}
            gold_path.write_text(json.dumps(gold), encoding="utf-8")

            baseline = run_evaluation(root, **kwargs)
            self.assertEqual(baseline["risk_series_input"]["status"], "published_archive")
            self.assertEqual(baseline["risk_series_input"]["edition"], "2026-12-01_1130")
            self.assertIsNotNone(baseline["risk_parity_equity_gold_sleeve"])
            self.assertEqual(baseline["stress_factor_inputs"]["vix_stress"]["model_input"], 17.25)

            core["generated_at_cst"] = "2026-12-02T21:01:00+08:00"
            bar, = [row for row in core["series"]["idx_hkHSI"]["bars"] if row[0] == "2026-12-01"]
            bar[4] *= 5
            active.write_text(json.dumps(core), encoding="utf-8")
            gold.update(as_of_short="2026-12-02 19:00", vix_close=55)
            gold_path.write_text(json.dumps(gold), encoding="utf-8")
            result = run_evaluation(root, **kwargs)

        self.assertEqual(result["risk_series_input"], baseline["risk_series_input"])
        self.assertEqual(result["risk_parity_equity_gold_sleeve"], baseline["risk_parity_equity_gold_sleeve"])
        self.assertIsNone(result["stress_gold_snapshot_at"])
        self.assertIsNone(result["stress_factor_inputs"]["vix_stress"]["model_input"])

    def test_a_failed_track_is_reported_without_disclosing_its_exception(self):
        with patch(
            "scripts.models_v2.us_valuation.evaluate_us_panoramic",
            side_effect=ValueError("internal report path"),
        ):
            report = run_evaluation(ROOT, include_ashare_panoramic=False, include_backtest=False)
        self.assertEqual(report["model_status"]["us"], "unavailable")
        self.assertEqual(report["model_status"]["ashare"], "ready")
        self.assertEqual(report["model_status"]["hk"], "ready")
        self.assertEqual(report["global_all_assets"]["errors"]["us"], "ValueError")
        self.assertNotIn("internal report path", json.dumps(report["global_all_assets"]["errors"]))

    def test_a_failed_risk_horizon_keeps_other_results_available(self):
        calculate = risk_cones.walkforward_conformal_risk_cone
        baseline = run_evaluation(ROOT, include_ashare_panoramic=False, include_global_all_assets=False)["risk_status"]
        calls = 0

        def fail_first(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("internal series path")
            return calculate(*args, **kwargs)

        with patch.object(risk_cones, "walkforward_conformal_risk_cone", side_effect=fail_first):
            report = run_evaluation(ROOT, include_ashare_panoramic=False, include_global_all_assets=False)
        self.assertEqual(report["risk_status"]["a_share_shcomp"], {**baseline["a_share_shcomp"], "5d": "unavailable"})
        self.assertEqual(report["risk_status"]["hk_hsi"], baseline["hk_hsi"])
        self.assertEqual(report["risk_errors"], {"a_share_shcomp/5d": "ValueError"})
        self.assertIsNotNone(report["risk_parity_equity_gold_sleeve"])

    def test_a_malformed_risk_series_is_isolated_from_other_markets(self):
        original_read = Path.read_bytes

        def read_with_bad_series(path):
            data = original_read(path)
            if path != ROOT / "equity/state/klines/core.json":
                return data
            core = json.loads(data)
            core["generated_at_cst"] = "2026-12-02T18:30:00+08:00"
            core["series"]["idx_sh000001"] = ["malformed"]
            return json.dumps(core).encode()

        with patch.object(Path, "read_bytes", read_with_bad_series):
            report = run_evaluation(ROOT, include_ashare_panoramic=False, include_global_all_assets=False)
        self.assertEqual(report["risk_status"]["a_share_shcomp"], {"5d": "unavailable", "20d": "unavailable"})
        self.assertTrue(set(report["risk_status"]["hk_hsi"].values()) <= {"ready", "historical_reference"})
        self.assertEqual(report["risk_errors"]["a_share_shcomp/20d"], "invalid_series")


if __name__ == "__main__":
    unittest.main()

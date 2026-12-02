"""Check the normal model path's version and observation evidence against current and frozen bytes."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import freeze_research_inputs as frozen
from scripts import run_realtime_evaluation as runtime
from scripts.models_v2 import method_cards
from scripts.site_builder.realtime_eval_panel import render_realtime_eval_panel


ROOT = Path(__file__).resolve().parents[1]


class RealtimeInputEvidenceTests(unittest.TestCase):
    def test_same_edition_match_requires_bytes_and_receipt_before_cutoff(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            edition = "2026-12-02_1800"
            cutoff = "2026-12-02T18:33:00+08:00"
            stamp = datetime.fromisoformat("2026-12-02T18:31:00+08:00").astimezone(timezone.utc)
            for key in frozen.MODEL_REQUIRED:
                path = root / frozen.MODEL_FILES[key]
                path.parent.mkdir(parents=True, exist_ok=True)
                body = {"edition_id": edition, "as_of_cst": "2026-12-02T18:29:00+08:00"}
                if key == "gold_snapshot":
                    body["vix_close"] = 18.0
                if key == "core_klines":
                    body["series"] = {}
                path.write_text(json.dumps(body), encoding="utf-8")
            for path, content in frozen._model_version(root, stamp):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            market = root / frozen.MODEL_FILES["market_state"]
            # The edited live watermark belongs to the same edition but has different bytes.
            market.write_text(json.dumps({"edition_id": edition, "as_of_cst": cutoff, "correction": True}), encoding="utf-8")
            report = runtime.run_evaluation(root, include_ashare_panoramic=False, include_global_all_assets=False)
            self.assertEqual(report["frozen_input_comparison"]["status"], "version_differs")
            self.assertEqual(report["frozen_input_comparison"]["shared_hash_matches"],
                             {"market_state": False, "gold_snapshot": True, "core_klines": True})
            self.assertEqual(report["stress_factor_inputs"]["vix_stress"]["model_input"], 18.0)
            self.assertIsNone(report["stress_factor_inputs"]["vol_term_stress"]["model_input"])
            self.assertIsNone(report["stress_factor_inputs"]["vix_stress"]["observed_date"])

            matching = {str(frozen.MODEL_FILES[key]): sha256((root / frozen.MODEL_FILES[key]).read_bytes()).hexdigest()
                        for key in ("market_state", "gold_snapshot", "core_klines")}
            matching[str(frozen.MODEL_FILES["market_state"])] = sha256(json.dumps({
                "edition_id": edition, "as_of_cst": "2026-12-02T18:29:00+08:00",
            }).encode()).hexdigest()
            self.assertEqual(runtime._frozen_input_comparison(root, edition, cutoff, matching)["status"],
                             "same_edition_and_bytes")
            self.assertEqual(runtime._frozen_input_comparison(
                root, edition, "2026-12-02T18:30:00+08:00", matching)["status"], "no_version_by_cutoff")

    def test_results_do_not_imply_complete_factor_coverage(self):
        stress = {"observed_components": 3, "total_components": 7, "minimum_components": 4, "fsci_score_0_100": None}
        report = {"fixed_income_panoramic": {"layer1_sovereign_curves": {"nodes": {"US10Y": {}}}},
                  "channel_scores_12": {"channels": {"private_funds_trust": {"eligible": False}}},
                  "us_panoramic": {"stocks": [{"live_sec_filings": []}], "coverage": {"sec_disclosures_parsed": 0}},
                  "hk_panoramic": {"stocks": [{"ah_twin": True}, {"ah_twin": True, "live_disclosures": [{}]}],
                                   "coverage": {"disclosures_docs_parsed": 4}}}
        state = {"cross_market_linkages": {"ah_premium_radar": {"benchmarks": [{}]}}}
        cards = {c["family"]: c for c in method_cards.build_method_cards(
            "2026-12-02_1800", panoramic={}, tracks=report, market_state=state, stress=stress, allocation=None)}
        self.assertEqual(len(cards), 13)
        self.assertTrue(cards["rates"]["result_available"])
        self.assertFalse(cards["cb_reits"]["result_available"])
        self.assertTrue(cards["private"]["result_available"])
        self.assertFalse(cards["retail"]["result_available"])
        self.assertEqual(cards["us_stock"]["factor_coverage"]["observed"], 0)
        self.assertEqual(cards["us_stock"]["factor_coverage"]["denominator"], 1)
        self.assertTrue(cards["us_stock"]["result_available"])
        self.assertEqual(cards["hk_stock"]["factor_coverage"]["observed"], 1)
        self.assertIn("2 家", cards["hk_stock"]["factor_coverage"]["notes"][1])
        self.assertIn("1 对", cards["hk_stock"]["factor_coverage"]["notes"][1])
        self.assertFalse(cards["portfolio"]["result_available"])
        self.assertEqual(cards["portfolio"]["factor_coverage"]["denominator"], 7)
        self.assertIsNone(cards["private"]["factor_coverage"])
        for card in cards.values():
            files = card["method_files_sha256"]
            self.assertIn(f'models_v2/{card["implementation"]}.py', files)
            for name, hexdigest in files.items():
                self.assertEqual(hexdigest, sha256((ROOT / "scripts" / name).read_bytes()).hexdigest())
            expected = "".join(f"{name}\0{files[name]}\n" for name in sorted(files))
            self.assertEqual(card["method_source_sha256"], sha256(expected.encode()).hexdigest())

    def test_live_shared_inputs_and_stress_evidence_render_at_normal_entry(self):
        report = runtime.run_evaluation(ROOT, include_backtest=False)
        for path, expected in report["shared_input_sha256"].items():
            self.assertEqual(sha256((ROOT / path).read_bytes()).hexdigest(), expected)
        stress = report["fsci_7factor"]
        self.assertEqual(
            {name: item["component_score"] for name, item in report["stress_factor_inputs"].items()
             if item["component_score"] is not None},
            stress["components"],
        )
        fx = report["stress_factor_inputs"]["carry_usdjpy_3d"]
        self.assertEqual(fx["reference_start_date"], stress["usdjpy_3d_reference_date"])
        bond = report["stress_factor_inputs"]["stock_bond_corr_breakdown"]
        self.assertEqual(bond["aligned_returns"], report["pair_windows"]["stock_bond"]["samples"])
        html = render_realtime_eval_panel(report)
        self.assertIn("本期模型的共享资料与金融压力输入", html)
        self.assertIn("所列方法及因子源码摘要", html)
        self.assertIn("观察日或窗口", html)
        self.assertIn("此页尚未逐项核查该方法的因子覆盖", html)
        for c in report["method_cards"]:
            self.assertIn(c["method_source_sha256"], html)

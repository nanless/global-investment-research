"""Replay the first real HK full-model capture through both production entry points."""

from datetime import timedelta
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import freeze_research_inputs as freeze, hk_panoramic_replay as hk_replay
from scripts.gir_core.json_io import sha256_json
from scripts.models_v2.hk_state_engine import build_hk_causal_state
from scripts.models_v2.hk_valuation import evaluate_hk_panoramic


class HongKongPanoramicReplayTest(TestCase):
    def setUp(self):
        self.repo = Path(__file__).resolve().parents[1]
        research = self.repo / "research/model-audits"
        self.audit = json.loads((research / "2026-12-03-first-hk-model-replay.json").read_bytes())
        comparison = research / "2026-12-03-hk-disclosure-title-comparison.json"
        self.comparison = json.loads(comparison.read_bytes())
        self.receipt = self.repo / self.audit["manifest"]
        self.stamp = self.audit["actual_capture_at"]

    def test_original_cutoff_rejected_and_receipt_first_enables_both_entry_points(self):
        for cutoff in (self.audit["original_edition_cutoff"],
                       (freeze.instant(self.stamp) - timedelta(microseconds=1)).isoformat()):
            with self.subTest(cutoff=cutoff):
                with self.assertRaisesRegex(ValueError, "没有完整封存"):
                    evaluate_hk_panoramic(self.repo, as_of_override=cutoff, include_backtest=False)
                with self.assertRaisesRegex(ValueError, "没有完整封存"):
                    build_hk_causal_state(self.repo, as_of_override=cutoff)

        with patch("scripts.models_v2.hk_valuation.fetch_hk_live_bundle", side_effect=AssertionError("live fetch")):
            result = evaluate_hk_panoramic(self.repo, as_of_override=self.stamp, include_backtest=False)
            state = build_hk_causal_state(self.repo, as_of_override=self.stamp)
        self.assertEqual(result["replay_evidence"], state["replay_evidence"])
        self.assertEqual(result["replay_evidence"]["edition_cutoff"], self.audit["original_edition_cutoff"])
        self.assertEqual(len(result["replay_evidence"]["source_sha256"]), self.audit["source_file_count"])
        self.assertEqual(self.comparison["before"]["coverage"], self.audit["coverage"])
        self.assertEqual(self.comparison["before"]["panoramic_sha256"], self.audit["output_sha256"])
        self.assertEqual(self.comparison["before"]["state_sha256"], self.audit["state_sha256"])
        self.assertEqual({k: v for k, v in result["coverage"].items() if k != "active_nodes"},
                         {k: v for k, v in self.comparison["after"]["coverage"].items() if k != "active_nodes"})
        self.assertLess(result["coverage"]["active_nodes"], self.comparison["after"]["coverage"]["active_nodes"])
        # The published digests describe the model version used by the original
        # study. Current replay applies the current weights and evidence rules.
        for field in ("panoramic_sha256", "state_sha256"):
            self.assertRegex(self.comparison["after"][field], r"^[0-9a-f]{64}$")
        self.assertEqual(sha256_json(evaluate_hk_panoramic(
            self.repo, as_of_override=self.stamp, include_backtest=False)), sha256_json(result))
        self.assertEqual(sha256_json(build_hk_causal_state(
            self.repo, as_of_override=self.stamp)), sha256_json(state))
        hstech = next(row for row in result["indices"] if row["code"] == "HSTECH")
        self.assertEqual(hstech["index_sector_weight_evidence"]["basis"], "published_pre_review_partial")
        qualified = {code: row for code, row in state["etf_meta"].items() if row["deviation_pct"] is not None}
        self.assertEqual(set(qualified), {"03152"})
        self.assertEqual(qualified["03152"]["deviation_pct"], 0.03)
        self.assertEqual(qualified["03152"]["premium_input_evidence"]["basis"], "same_day_nav")
        self.assertTrue(qualified["03152"]["premium_input_evidence"]["comparison_receipts"])
        self.assertEqual(result["quant_metrics"], state["quant_metrics"])
        self.assertEqual(result["as_of_cst"], freeze.instant(self.stamp).astimezone(freeze.CST).isoformat())

    def test_replay_reads_only_frozen_closure_and_rejects_missing_object(self):
        archived = hk_replay._receipt(self.receipt)
        known_at = (freeze.instant(self.stamp) + timedelta(hours=4)).isoformat()
        expected = evaluate_hk_panoramic(self.repo, as_of_override=self.stamp, include_backtest=False)
        with TemporaryDirectory() as folder:
            root = Path(folder)

            def keep(original):
                path = root / original.relative_to(self.repo)
                path.parent.mkdir(parents=True, exist_ok=True)
                copyfile(original, path)
                return path

            saved_manifest = keep(self.receipt)
            for sha in set(archived["sources"].values()):
                keep(freeze._model_object_path(self.repo, sha))
            live = root / "equity/state/market_state.json"
            live.parent.mkdir(parents=True, exist_ok=True)
            live.write_bytes(b"future live state must not be parsed")
            self.assertEqual(evaluate_hk_panoramic(root, as_of_override=known_at, include_backtest=False), expected)

            removed = next(key for key in archived["sources"] if "/equity_funding_inputs/" in key)
            changed = {**archived, "sources": {key: sha for key, sha in archived["sources"].items() if key != removed}}
            raw = freeze.encoded(changed)
            wrong_manifest = saved_manifest.with_name(hk_replay._name(changed, raw))
            wrong_manifest.write_bytes(raw)
            original_bytes = saved_manifest.read_bytes()
            saved_manifest.unlink()
            try:
                with self.assertRaisesRegex(FileNotFoundError, "引用资料缺失"):
                    evaluate_hk_panoramic(root, as_of_override=known_at, include_backtest=False)
                with self.assertRaisesRegex(FileNotFoundError, "引用资料缺失"):
                    build_hk_causal_state(root, as_of_override=known_at)
            finally:
                wrong_manifest.unlink()
                saved_manifest.write_bytes(original_bytes)

            sha = archived["sources"]["equity/state/market_state.json"]
            freeze._model_object_path(root, sha).unlink()
            with self.assertRaisesRegex(FileNotFoundError, "封存对象缺失"):
                evaluate_hk_panoramic(root, as_of_override=known_at, include_backtest=False)

    def test_historical_entry_refuses_live_inputs_or_manual_scenarios(self):
        for options in ({"include_live_fetch": True}, {"extra_news": []}, {"dividend_tax_cut_override": True}):
            with self.subTest(options=options):
                with self.assertRaisesRegex(ValueError, "仅接受已封存"):
                    evaluate_hk_panoramic(self.repo, as_of_override=self.stamp, **options)
        with self.assertRaisesRegex(ValueError, "仅接受已封存"):
            build_hk_causal_state(self.repo, as_of_override=self.stamp, hk_fundamentals={})

    def test_new_receipt_replays_the_ordinary_edition_cutoff(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "private"
            original = evaluate_hk_panoramic(self.repo, include_backtest=False)
            state = build_hk_causal_state(self.repo)
            path = hk_replay.capture(self.repo, archive_root=root)
            receipt = hk_replay._receipt(path)
            self.assertEqual(receipt["edition_id"], original["edition_id"])
            self.assertEqual(receipt["model_clock"], "edition_cutoff")
            self.assertGreater(freeze.instant(receipt["captured_at"]), freeze.instant(receipt["as_of_cst"]))
            result = evaluate_hk_panoramic(root, as_of_override=receipt["captured_at"], include_backtest=False)
            captured_state = build_hk_causal_state(root, as_of_override=receipt["captured_at"])
            self.assertEqual(result.pop("replay_evidence")["model_cutoff_cst"], original["as_of_cst"])
            captured_state.pop("replay_evidence")
            self.assertEqual(result, original)
            self.assertEqual(captured_state, state)
            for idx in original["indices"]:
                for ck in ("cone_5d", "cone_20d"):
                    if idx.get(ck):
                        self.assertEqual(idx[ck]["factor_adjusted"]["direction_mode"], "vol_only")
                        self.assertEqual(idx[ck]["factor_adjusted"]["eff_drift_pct"], 0.0)
            for row in original["stocks"]:
                self.assertIn("ssot_paradigm", row)
                self.assertIn("ssot_confidence", row)
                self.assertIn("ssot_paradigm_maturity", row)

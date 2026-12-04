"""Verify same-session Hong Kong filings and prices in the normal and frozen models."""

from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import hk_annual_evidence, hk_panoramic_replay, market_observations
from scripts.models_v2.hk_valuation import evaluate_hk_panoramic
from scripts.providers.hk_fundamentals import hk_model_source_packets, load_hk_fundamentals_offline


ROOT = Path(__file__).resolve().parents[1]


def save_packet(parent, payload):
    raw = json.dumps(payload, ensure_ascii=False).encode()
    path = parent / f"{sha256(raw).hexdigest()}.json"
    path.write_bytes(raw)
    return path


class HongKongCurrentFinancialInputsTest(TestCase):
    def test_real_price_and_statement_pairing_and_late_sources_in_normal_replay(self):
        baseline = evaluate_hk_panoramic(ROOT, include_backtest=False)
        market = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        quotes, annual, financial, observations, paths = hk_model_source_packets(ROOT, market)
        inputs = load_hk_fundamentals_offline(ROOT)["stocks"]
        tencent, huahong = inputs["00700.HK"], inputs["01347.HK"]
        self.assertEqual(tencent["valuation_price_day"], quotes["goals"]["hk-stock"])
        self.assertAlmostEqual(tencent["pe_statutory"], tencent["close"] / financial["hk-stock:00700.HK"]["value"], places=2)
        self.assertEqual(tencent["eps_source"], "hk_annual_evidence")
        self.assertGreater(sum(row["pe_statutory"] is not None for row in inputs.values()), 50)
        self.assertIn(annual.get("last_document_review_sha256"), {path.stem for path in paths})
        if annual["goal"] == "2026-12-03":
            self.assertEqual(huahong["close"], 78.15)
            self.assertIsNone(huahong["pe_statutory"])
            self.assertIn("新年度披露", huahong["annual_eps_status"])
            self.assertEqual(observations["edition_id"], "observation-20261203T125924Z")

        cutoff = hk_panoramic_replay.freeze.instant(market["as_of_cst"])
        with TemporaryDirectory(prefix="gir-hk-financial-closure-") as folder:
            first = Path(folder) / "original"
            saved = hk_panoramic_replay.capture(ROOT, archive_root=first)
            capture = json.loads(saved.read_bytes())
            self.assertTrue({path.relative_to(ROOT).as_posix() for path in paths} <= capture["sources"].keys())
            with hk_panoramic_replay.frozen_view(first, capture["captured_at"]) as (view, _):
                annual_dir = view / paths[1].relative_to(ROOT).parent
                annual_rows = [{**row, "reported_number": "20", "quote": "虚构年报价格20 GBP", "unit": "GBP"}
                               if row["key"] == "hk-stock:00700.HK" else row for row in annual["rows"]]
                save_packet(annual_dir, {**annual, "captured_at": (cutoff + timedelta(microseconds=1)).isoformat(),
                                        "rows": annual_rows})
                save_packet(annual_dir, {**annual, "captured_at": cutoff.isoformat(), "rows": annual_rows})
                if annual["goal"] == "2026-12-03":
                    for changed_field in ({"unit": "CNc"}, {"reported_number": "20.486"}):
                        changed_rows = [{**row, **changed_field} if row["key"] == "hk-stock:00700.HK" else row
                                        for row in annual["rows"]]
                        fake = {**annual, "captured_at": cutoff.isoformat(), "rows": changed_rows}
                        file = save_packet(annual_dir, fake)
                        with self.assertRaisesRegex(ValueError, "与人工核稿不一致"):
                            hk_annual_evidence.require_reviewed_extractions(view, fake, file.stem)
                    rows = json.loads(json.dumps(annual["rows"]))
                    disputed = next(row for row in rows if row["key"] == "hk-stock:01347.HK")
                    self.assertTrue(disputed.pop("exclusion"))
                    disputed["action_check"]["last_date"] = annual["goal"]
                    fixture = {**annual, "captured_at": cutoff.isoformat(), "rows": rows}
                    false_current = save_packet(annual_dir, fixture)
                    with self.assertRaisesRegex(ValueError, "更新年度披露"):
                        hk_annual_evidence.require_reviewed_extractions(view, fixture, false_current.stem)
                    disputed.pop("new_filings")
                    false_current = save_packet(annual_dir, fixture)
                    with self.assertRaisesRegex(ValueError, "股本行动凭证"):
                        hk_annual_evidence.require_reviewed_extractions(view, fixture, false_current.stem)

                observations_path = view / market_observations.OBSERVATIONS
                for received in (cutoff + timedelta(microseconds=1), cutoff):
                    changed = json.loads(json.dumps(observations))
                    changed["retrieved_at"] = received.isoformat()
                    changed["markets"]["hk_stock"]["sectors"][0]["series"].append(
                        [(cutoff.date() + timedelta(days=1)).isoformat(), 10**9],
                    )
                    observations_path.write_text(json.dumps(changed), encoding="utf-8")
                    poisoned = evaluate_hk_panoramic(view, include_backtest=False)
                    self.assertEqual(poisoned, baseline)

                newest = Path(folder) / "checked"
                receipt = hk_panoramic_replay.capture(view, archive_root=newest)
                known = json.loads(receipt.read_bytes())["captured_at"]
                result = evaluate_hk_panoramic(newest, include_backtest=False, as_of_override=known)
                evidence = result.pop("replay_evidence")
                self.assertFalse(evidence["legacy_fundamentals"])
                self.assertEqual(result, baseline)

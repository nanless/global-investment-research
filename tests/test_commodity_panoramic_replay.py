from collections import Counter
from datetime import timedelta
import gzip
from hashlib import sha256
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import commodity_panoramic_replay as pit
from scripts import freeze_research_inputs as freeze
from scripts import non_equity_rates as rates
from scripts.panoramic_archive import Closure, read_receipt


class CommodityPanoramicReplayTest(unittest.TestCase):
    def test_fresh_interpreter_has_gold_code_before_audited_evaluation(self):
        # The full suite may already have imported the budget verifier. Exercise
        # both an empty and a populated bytecode cache in independent processes.
        script = """
import sys
from scripts import commodity_panoramic_replay
if 'gold.dual_track_inputs' not in sys.modules:
    raise RuntimeError('gold receipt verifier deferred until model audit')
"""
        with TemporaryDirectory() as cache:
            for run in ("cold", "warm"):
                with self.subTest(cache=run):
                    subprocess.run(
                        [sys.executable, "-X", f"pycache_prefix={cache}", "-c", script],
                        cwd=pit.ROOT, check=True, timeout=45,
                    )

    def test_full_real_model_replays_only_when_its_private_capture_exists(self):
        with TemporaryDirectory() as directory:
            private = Path(directory).resolve() / "private"
            receipt_path = pit.capture(pit.ROOT, private)
            self.assertEqual(private.stat().st_mode & 0o777, 0o700)
            receipt = read_receipt(receipt_path, pit.MARKET)
            captured = freeze.instant(receipt["captured_at"])
            for asof in (receipt["as_of_cst"], (captured - timedelta(microseconds=1)).isoformat()):
                with self.assertRaisesRegex(ValueError, "没有完整封存"):
                    pit.replay(private, asof)
            report = pit.replay(private, captured.isoformat())
            evidence = report.pop("replay_evidence")
            self.assertEqual(report, pit.evaluate_commodities_panoramic(pit.ROOT, include_live_fetch=False))
            self.assertEqual(evidence["model_cutoff_cst"], receipt["as_of_cst"])
            self.assertEqual(evidence["captured_at"], receipt["captured_at"])
            self.assertIn("gold/market_calendar.json", evidence["source_sha256"])
            gold = json.loads((pit.ROOT / "gold/data_snapshot.json").read_bytes())
            refs = gold["gold_dual_track"].get("input_receipts")
            if refs:
                for prefix, digest, extension in (
                    ("gold/evidence", refs["dfii10_sha256"], ".csv"),
                    (pit.COMMODITIES, refs["commodity_sha256"], ".json"),
                ):
                    self.assertEqual(evidence["source_sha256"][f"{prefix}/{digest}{extension}"], digest)
            self.assertEqual(Counter(r["selected_price_input"]["instrument_basis"] for r in report["benchmarks"]),
                             {"continuous_proxy": 11, "vendor_spot": 3, "exchange": 3})
            # PR-3B commodity helpers preserve 100% deterministic replay parity
            from scripts.models_v2 import commodity_valuation
            self.assertEqual(commodity_valuation.NON_INVESTMENT_GOLD_VAT_WEDGE_PP, 7.0)
            for rel, digest in receipt["sources"].items():
                self.assertEqual(sha256((pit.ROOT / rel).read_bytes()).hexdigest(), digest)
            self.assertEqual(pit.capture(pit.ROOT, private), receipt_path)
            outside = private.parent / "external.csv"
            outside.write_text("foreign")
            with patch.object(pit, "evaluate_commodities_panoramic", side_effect=lambda *a, **k: outside.read_text()):
                with self.assertRaisesRegex(ValueError, "访问越界"):
                    pit.replay(private, captured.isoformat())
            (private / pit.VERSIONS).rename(private / pit.LEGACY_VERSIONS)
            with self.assertRaisesRegex(ValueError, pit.LEGACY_MODEL_COMMIT):
                pit.replay(private, captured.isoformat())

    def test_gold_receipts_require_original_bytes_and_edition_clock(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            when = freeze.instant("2026-12-15T22:05:00+08:00")
            raw = b"observation_date,DFII10\n2026-12-11,2.79\n"
            digest = sha256(raw).hexdigest()
            csv_path = root / "gold/evidence" / f"{digest}.csv"
            csv_path.parent.mkdir(parents=True)
            commodity = freeze.encoded({"captured_at": when.isoformat()})
            price_id = sha256(commodity).hexdigest()
            price_path = root / pit.COMMODITIES / f"{price_id}.json"
            price_path.parent.mkdir(parents=True)
            price_path.write_bytes(commodity)
            refs = dict(dfii10_sha256=digest, dfii10_received_at=when.isoformat(), commodity_sha256=price_id)
            sample = {"gold_dual_track": {"input_receipts": refs}}
            def check():
                pit._gold_receipts(Closure(root, when, pit.MARKET), sample, when)
            with self.assertRaises(FileNotFoundError):
                check()
            csv_path.write_bytes(raw + b"changed")
            with self.assertRaisesRegex(ValueError, "原件摘要不匹配"):
                check()
            csv_path.write_bytes(raw)
            check()
            refs["dfii10_received_at"] = (when + timedelta(seconds=1)).isoformat()
            with self.assertRaisesRegex(ValueError, "晚于黄金截点"):
                check()

    def test_rate_fallback_closes_over_exact_compressed_payloads(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / rates.DIR
            (folder / "raw").mkdir(parents=True)
            (folder / "captures").mkdir()
            content = b"Date,10 Yr\n01/02/2025,2.00\n"
            digest = sha256(content).hexdigest()
            body = gzip.compress(content, mtime=2)
            gzip_path = folder / "raw" / (digest + ".gz")
            gzip_path.write_bytes(body)
            manifest = freeze.encoded({"sources": {"tips": {"sha256": digest}, "other": {"issue": "empty"}}})
            ref = sha256(manifest).hexdigest()
            (folder / "captures" / (ref + ".json")).write_bytes(manifest)
            (folder / "latest.json").write_text(json.dumps({"sha256": ref}))
            clock = freeze.instant("2026-12-03T03:25:00+08:00")
            closed = Closure(root, clock, "test")
            pit._rate_archive(closed, folder)
            self.assertEqual(len(closed.files), 3)
            self.assertEqual(closed.files[gzip_path.relative_to(root).as_posix()], body)
            gzip_path.write_bytes(gzip.compress(content.replace(b"2.00", b"3.00"), mtime=2))
            with self.assertRaisesRegex(ValueError, "摘要不匹配"):
                pit._rate_archive(Closure(root, clock, "test"), folder)

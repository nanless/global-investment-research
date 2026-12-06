from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from scripts import freeze_research_inputs as frozen, us_factor_replay as replay


REPOSITORY = Path(__file__).resolve().parents[1]
FROZEN_AT = "2026-12-02T17:38:42.948284Z"


class USFactorReplayTests(unittest.TestCase):
    def test_actual_archive_boundary_and_input_gaps(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original_folder = REPOSITORY / frozen.MODEL_VERSIONS
            manifest = next(original_folder.glob("20261202T173842948284Z-*.json"))
            rels = [manifest]
            for signature in json.loads(manifest.read_bytes())["sources"].values():
                rels.append(frozen._model_object_path(REPOSITORY, signature))
            for source in rels:
                dest = root / source.relative_to(REPOSITORY)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(source.read_bytes())

            before = (datetime.fromisoformat(FROZEN_AT.replace("Z", "+00:00")) - timedelta(microseconds=1)).isoformat()
            with self.assertRaisesRegex(ValueError, "没有封存的美股因子输入"):
                replay.replay(root, before)
            result = replay.replay(root, FROZEN_AT)
            self.assertEqual(result["economic_cutoff"], "2026-12-02T18:33:00+08:00")
            self.assertEqual(len(result["source_sha256"]), 8)
            self.assertEqual(result["disclosure_coverage"]["unavailable_reasons"], {"HTTP Error 403: Forbidden": 80})
            self.assertEqual(result["disclosure_coverage"]["usable_documents"], 0)
            fund_evidence = result["etf_coverage"]
            self.assertEqual((fund_evidence["recorded"], fund_evidence["same_day_nav_records"],
                              fund_evidence["without_compatible_reference"], len(fund_evidence["catalogue_iopv_codes"])),
                             (61, 12, 49, 0))
            self.assertEqual(fund_evidence["other_iopv_codes_requiring_source_check"], [])
            self.assertEqual(len(fund_evidence["legacy_catalogue_iopv_codes"]), 11)
            self.assertIn("159509", fund_evidence["legacy_catalogue_iopv_codes"])
            etfs = result["model_output"]["etf_meta"]
            self.assertTrue(all(row["close"] is not None for row in etfs.values()))
            self.assertIsNone(etfs["159509"]["effective_premium_pct"])
            self.assertTrue(all(row["premium_input_evidence"]["comparison_receipts"]
                                for row in etfs.values() if row["nav_verified"]))
            # Re-evaluate the original inputs under the current same-edition shard rules:
            # the 2026-12-02_1800 core shard (serialized 13m after cutoff) admits only bars
            # completed by 2026-12-02T18:33:00+08:00, unlocking breadth and chip-return signals.
            nodes = {row["node_id"]: row for row in result["model_output"]["active_nodes"]}
            self.assertTrue({"US_BREADTH_CONCENTRATION", "US_AI_CAPEX_COWOS_CYCLE"} <= nodes.keys())
            for node_id in ("US_BREADTH_CONCENTRATION", "US_AI_CAPEX_COWOS_CYCLE", "US_FED_REAL_RATE_PATH"):
                self.assertTrue(any(source["source_type"] == "quant_us_market"
                                    for source in nodes[node_id]["sources"]))
            news = [source for row in nodes.values() for source in row["sources"]
                    if source["source_type"] in {"news_brief", "scheduled_event"}]
            self.assertTrue(news)
            self.assertTrue(all(source["vol_only"] for source in news))
            mutable = root / frozen.MARKET_STATE
            mutable.parent.mkdir(parents=True, exist_ok=True)
            mutable.write_text('{"edition_id":"future","as_of_cst":"2030-01-01T00:00:00Z"}')
            self.assertEqual(replay.replay(root, FROZEN_AT), result)

    def test_replay_cli_refuses_network_access(self):
        probe = """
import socket
import subprocess
import sys
from scripts import us_factor_replay

def attempted_network(*args, **kwargs):
    assert kwargs == {"_legacy_direction_replay": True}
    socket.socket()

us_factor_replay.build_us_active_causal_state = attempted_network
sys.argv = ['us_factor_replay', '--known-at', '2026-12-02T17:38:42.948284Z']
us_factor_replay.main()
"""
        failed = subprocess.run([sys.executable, "-c", probe], cwd=REPOSITORY,
                                capture_output=True, text=True, check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("历史回放进程不允许联网", failed.stderr)

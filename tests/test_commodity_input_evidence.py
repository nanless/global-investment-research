from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.gir_core.cas import write_cas_json
from scripts.models_v2 import commodity_state_engine, commodity_valuation
from scripts.models_v2.non_equity_macro_evidence import treasury_snapshot_observation
from scripts.providers import eia_fallback, eia_weekly_inventory


ROOT = Path(__file__).resolve().parents[1]
REAL = "https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json"
OIL = eia_weekly_inventory.OIL_URL.format(year=2026, day="2026_12_02")
OIL_BYTES = b"""STUB_1,11/27/26,11/20/26,Difference
Commercial (Excluding SPR),422.194,418.906,3.287
SPR,270.458,273.465,-3.007
"""
GAS_BYTES = b"""<strong>Released:</strong>&nbsp;December 3, 2026 at 10:30 a.m.
<p>Working gas in storage was 3,834 Bcf as of Friday, November 27, 2026, according to EIA estimates.
This represents a net decrease of 24 Bcf from the previous week. Stocks were 91 Bcf less than last year
at this time and 96 Bcf above the five-year average of 3,738 Bcf.</p>
"""


class CommodityInputEvidenceTests(unittest.TestCase):
    def test_treasury_anchor_requires_new_york_release_and_edition_receipt(self):
        snapshot = {"dfii10_treasury_date": "2026-12-03", "dfii10_live_pct": 2.95,
                    "dfii10_treasury_source": REAL}
        release = datetime.fromisoformat("2026-12-03T15:30:00-05:00")
        just_before = release - timedelta(microseconds=1)
        self.assertIsNone(treasury_snapshot_observation(snapshot, "dfii10_live_pct", just_before))
        self.assertIsNone(treasury_snapshot_observation(snapshot, "dfii10_live_pct", release))
        overnight = datetime.fromisoformat("2026-12-04T00:00:00-05:00")
        observed = treasury_snapshot_observation(snapshot, "dfii10_live_pct", overnight)
        self.assertEqual((observed["observed_on"], observed["yield_pct"]), ("2026-12-03", 2.95))
        self.assertIsNone(treasury_snapshot_observation(
            snapshot, "dfii10_live_pct", overnight, archive_day="2026-12-04",
        ))
        receipt = release + timedelta(seconds=1)
        snapshot["dfii10_treasury_received_at"] = receipt.isoformat()
        self.assertIsNone(treasury_snapshot_observation(snapshot, "dfii10_live_pct", release))
        self.assertEqual(
            treasury_snapshot_observation(snapshot, "dfii10_live_pct", receipt)["received_at"], receipt.isoformat(),
        )
        snapshot["dfii10_treasury_received_at"] = None
        self.assertIsNone(treasury_snapshot_observation(snapshot, "dfii10_live_pct", receipt))

    def test_weekly_releases_require_actual_receipt_and_verified_source_bytes(self):
        receipt = datetime.fromisoformat("2026-12-04T14:35:00.000001+08:00")
        earlier = (receipt - timedelta(microseconds=1)).isoformat()
        for identifier, url, raw, values, published in (
            ("oil_inventory", OIL, OIL_BYTES, {"commercial": {"level": 422194, "weekly_change": 3287},
                                               "strategic": {"level": 270458, "weekly_change": -3007}},
             "2026-12-02T10:30:00-05:00"),
            ("gas_inventory", eia_weekly_inventory.GAS_URL, GAS_BYTES,
             {"working_gas": {"level": 3834, "weekly_change": -24, "five_year_average_diff": 96}},
             "2026-12-03T10:30:00-05:00"),
        ):
            with self.subTest(identifier=identifier):
                row = eia_weekly_inventory.make_indicator(identifier, identifier, url, raw, receipt.isoformat())
                self.assertIsNone(eia_weekly_inventory.indicator_source(row, cutoff=earlier))
                release = eia_weekly_inventory.indicator_source(row, cutoff=receipt.isoformat())
                self.assertEqual(release["observations"], values)
                self.assertEqual(release["published_at"], published)
                self.assertEqual(release["observation_date"], "2026-11-27")
                self.assertIsNone(eia_weekly_inventory.indicator_source({**row, "source_sha256": "f" * 64}))
                self.assertIsNone(eia_weekly_inventory.indicator_source({**row, "url": "https://example.com/"}))
                before_publication = datetime.fromisoformat(published) - timedelta(microseconds=1)
                self.assertIsNone(eia_weekly_inventory.indicator_source({**row, "received_at": before_publication.isoformat()}))
        zero = GAS_BYTES.replace(b"a net decrease of 24 Bcf", b"no net change")
        parsed_zero = eia_weekly_inventory.release_evidence(
            "gas_inventory", eia_weekly_inventory.GAS_URL, zero, receipt.isoformat(),
        )
        self.assertEqual(parsed_zero["observations"]["working_gas"]["weekly_change"], 0)
        noon = GAS_BYTES.replace(b"10:30 a.m.", b"12:00 p.m.")
        released_noon = eia_weekly_inventory.release_evidence(
            "gas_inventory", eia_weekly_inventory.GAS_URL, noon, receipt.isoformat(),
        )
        self.assertEqual(released_noon["published_at"], "2026-12-03T12:00:00-05:00")

    def test_formal_model_rejects_unreleased_treasury_and_unpaired_cash_futures(self):
        snapshot_path = ROOT / "gold/data_snapshot.json"
        snapshot = json.loads(snapshot_path.read_bytes())
        closure = commodity_state_engine.build_commodity_causal_state(ROOT)
        latest_ny_day = datetime.fromisoformat(
            json.loads((ROOT / "equity/state/market_state.json").read_bytes())["as_of_cst"]
        ).astimezone(commodity_state_engine.NEW_YORK).date()
        snap = {**snapshot, "dfii10_treasury_date": str(latest_ny_day + timedelta(days=1)),
                "dfii10_live_pct": 99, "dfii10_treasury_source": REAL, "sge_same_ts_premium_rmb": 123}
        snap.update(spot_gold_live_usd=1000, spot_gold_live_observed_at="2026-12-03T21:32:00+08:00",
                    spot_gold_live_received_at="2099-12-03T21:33:00+08:00",
                    spot_gold_ny_close_date=str(latest_ny_day + timedelta(days=1)), spot_gold_ny_close_usd=1000,
                    sge_au9999_day_rmb=1000, sge_au9999_day_observed_at="2026-12-03T21:32:00+08:00",
                    sge_au9999_day_received_at="2099-12-03T21:33:00+08:00")
        original_read = Path.read_text

        def read(path, *args, **kwargs):
            if path == snapshot_path:
                return json.dumps(snap)
            return original_read(path, *args, **kwargs)

        with patch.object(Path, "read_text", read):
            rejected = commodity_state_engine.build_commodity_causal_state(ROOT)
            late_prices = commodity_valuation.evaluate_commodities_panoramic(ROOT, include_backtest=False)
        self.assertIsNone(rejected["sge_same_ts_premium_rmb"])
        rate = next(row for row in rejected["active_nodes"] if row["node_id"] == "GOLD_REAL_YIELD_REGIME")
        self.assertNotIn("99.00%", rate["evidence_zh"])
        self.assertEqual(rejected["gold_locked"], closure["gold_locked"])
        layer1 = late_prices["layer1_gold_valuation_and_policy"]
        if "input_receipts" in snapshot.get("gold_dual_track", {}):
            dual = layer1["gold_dual_track"]
            self.assertEqual(dual["status"], "unverified_ny_close")
            self.assertEqual(dual["total_gold_cap_pct"], 0)
            self.assertFalse(dual["tactical_buy_allowed"])
            self.assertTrue(dual["miners_right_locked"])
        self.assertEqual(layer1["valuation_price_input"]["basis"], "selected_spot_daily_history")
        self.assertNotEqual(layer1["valuation_price_input"]["value"], 1000)
        self.assertEqual(layer1["sge_au9999_price_input"]["basis"], "selected_sge_cash_daily_history")
        self.assertNotEqual(layer1["sge_au9999_rmb"], 1000)

        normal = commodity_valuation.evaluate_commodities_panoramic(ROOT, include_backtest=False)
        rows = {row["id"]: row for row in normal["benchmarks"]}
        cn_gold = rows["cmd_Au9999"]
        self.assertEqual(cn_gold["valuation_input_basis"]["currency"], "CNY")
        self.assertEqual(cn_gold["valuation_price"], normal["layer1_gold_valuation_and_policy"]["sge_au9999_rmb"])
        self.assertEqual(rows["cmd_XAG"]["extra_metrics"]["structural_anchor_basis"], "fixed_gold_silver_ratio_scenario")
        for identifier in ("cmd_Au9999", "cmd_GC", "cmd_AU0", "cmd_AuTD", "cmd_SI", "cmd_AG0", "cmd_AgTD"):
            with self.subTest(identifier=identifier):
                row = rows[identifier]
                self.assertIsNone(row["valuation"]["adjusted_mispricing_pct"])
                self.assertIsNotNone(row["cones"]["5d"])

    def test_provider_uses_weekly_release_only_after_its_actual_packet_is_available(self):
        relative = Path("equity/state/non_equity_commodities")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / relative
            shutil.copytree(ROOT / relative, folder)
            pointer = folder / "latest.json"
            previous = json.loads(pointer.read_text())
            package = json.loads((folder / f"{previous['sha256']}.json").read_bytes())
            today = datetime.fromisoformat(previous["captured_at"])
            base_ts = max(today, datetime.fromisoformat("2026-12-04T06:35:00+00:00")) + timedelta(seconds=1)
            baseline = json.loads(json.dumps(package))
            baseline["captured_at"] = base_ts.isoformat()
            baseline["indicators"] = [row for row in baseline["indicators"] if row["id"] not in {"oil_inventory", "gas_inventory"}]
            base_digest, base_filename, base_blob = write_cas_json(folder, baseline, compress=False)
            base_filename.write_bytes(base_blob)

            received = base_ts + timedelta(seconds=1)
            package["captured_at"] = received.isoformat()
            package["indicators"] = [row for row in package["indicators"] if row["id"] not in {"oil_inventory", "gas_inventory"}]
            package["indicators"].extend(eia_weekly_inventory.make_indicator(identifier, identifier, url, raw, received.isoformat())
                                         for identifier, url, raw in (("oil_inventory", OIL, OIL_BYTES),
                                                                      ("gas_inventory", eia_weekly_inventory.GAS_URL, GAS_BYTES)))
            # A weekly source's canonical points cannot be augmented into qualifying seasonal history.
            for indicator in package["indicators"][-2:]:
                observed = datetime.fromisoformat(indicator["points"][0][0])
                indicator["points"] = [[(observed - timedelta(weeks=i)).date().isoformat(), 1000 + i]
                                       for i in range(12, -1, -1)]
            digest, filename, blob = write_cas_json(folder, package, compress=False)
            filename.write_bytes(blob)
            pointer.write_text(json.dumps({"captured_at": received.isoformat(), "sha256": digest}))
            old = eia_fallback.load_commodity_archive(root, cutoff=(received - timedelta(microseconds=1)).isoformat())
            self.assertEqual(old["archive_sha256"], base_digest)
            self.assertEqual(old["weekly_inventory_releases"], {})
            new = eia_fallback.load_commodity_archive(root, cutoff=received.isoformat())
            self.assertEqual(new["archive_sha256"], digest)
            self.assertEqual(set(new["weekly_inventory_releases"]), {"oil_inventory", "gas_inventory"})
            self.assertEqual(new["weekly_inventory_releases"]["gas_inventory"]["observations"]["working_gas"]["level"], 3834)
            self.assertIsNone(new["gas_inventory"])
            self.assertIsNone(new["oil_inventory"])


if __name__ == "__main__":
    unittest.main()

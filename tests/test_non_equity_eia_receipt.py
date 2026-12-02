from datetime import datetime, timedelta
import shutil
import tempfile
from pathlib import Path
import unittest

from scripts import non_equity_commodities as commodities
from scripts import non_equity_page


RECEIPT = "568e1a8ed46173b6b14d7a95cafaaedc54952f178d2b1155b0949f9eb5b2c708"
RELATIVE = Path("settlements/20261202T181551.533039Z") / (RECEIPT + ".json")
SPOT = {"eia_wti": 84.02, "eia_brent": 96.11, "eia_gas": 3.29}


class EiaSettlementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = commodities.ROOT / commodities.STORE
        cls.trials = commodities.trial_ledgers(cls.folder)
        cls.manifest = commodities.archive_file(cls.folder / RELATIVE)
        cls.at = datetime.fromisoformat(cls.manifest["captured_at"])
        cls.before = cls.at - timedelta(microseconds=1)

    def test_only_three_frozen_delayed_publication_outcomes_change(self):
        old = commodities.forward_review(self.folder, self.trials, self.before)
        new = commodities.forward_review(self.folder, self.trials, self.at)
        self.assertEqual(self.at.isoformat(), "2026-12-03T02:15:51.533039+08:00")
        self.assertEqual(new["registered"], old["registered"])
        self.assertEqual(new["scored"], old["scored"])
        self.assertEqual(new["settled"] - old["settled"], 3)
        self.assertEqual(new["pending"] - old["pending"], -3)
        changed = []
        for prior, updated in zip(old["rows"], new["rows"]):
            if prior == updated:
                continue
            key = updated["id"]
            changed.append(key)
            for field in prior.keys() - {"status", "settled", "terminal"}:
                self.assertEqual(updated[field], prior[field])
            self.assertFalse(prior["settled"])
            self.assertTrue(updated["settled"])
            self.assertFalse(updated["score_eligible"])
            self.assertEqual(updated["window"], "delayed_publication")
            self.assertEqual(updated["origin_date"], "2026-11-24")
            self.assertEqual(updated["outcome_on"], "2026-11-25")
            self.assertEqual(updated["outcome_value"], SPOT[key])
            self.assertEqual(updated["actual_up"], key != "eia_gas")
            self.assertEqual(updated["outcome_snapshot_sha256"], RECEIPT)
            self.assertEqual(updated["first_received_at"], self.manifest["sources"][key]["received_at"])
            self.assertEqual(updated["outcome_source"], self.manifest["sources"][key]["url"])
            self.assertEqual(updated["source_publication_date"], "2026-12-02")
        self.assertCountEqual(changed, SPOT.keys())

    def test_reader_shows_source_dates_and_values_in_late_receipt(self):
        early = commodities.load_verified(commodities.ROOT, self.before.isoformat())
        later = commodities.load_verified(commodities.ROOT, self.at.isoformat())
        label = "查看滞后发布的能源现货读数"
        self.assertNotIn(label, non_equity_page.market_commodities(early))
        page = non_equity_page.market_commodities(later)
        self.assertIn(label, page)
        self.assertEqual(page.count("美国能源信息署 2026-12-02 日表"), 3)
        for key, observed in SPOT.items():
            self.assertIn(self.manifest["sources"][key]["url"], page)
            self.assertIn(f"2026-11-25 · {observed} {commodities.DAILY[key][2]}", page)

    def test_week_grid_rejects_wrong_units_and_skipped_observation(self):
        raw = commodities.read_payloads(self.folder, self.manifest)["eia_brent"]
        with self.assertRaisesRegex(ValueError, "品种或现货单位不符"):
            commodities.eia_spot_rows(
                raw.replace(b"Dollars per Barrel", b"Dollars per Gallon", 1),
                "eia_brent", "2026-11-24", "2026-11-25", "2026-12-02",
            )
        with self.assertRaisesRegex(ValueError, "缺原起点或目标日"):
            commodities.eia_spot_rows(
                raw, "eia_brent", "2026-11-24", "2026-11-26", "2026-12-02",
            )
        with self.assertRaisesRegex(ValueError, "星期列顺序不符"):
            commodities.eia_spot_rows(
                raw.replace(b"Tue&nbsp;</th>", b"Wed&nbsp;</th>", 1),
                "eia_brent", "2026-11-24", "2026-11-25", "2026-12-02",
            )

    def test_corrupted_late_commodity_receipt_is_invisible_before_its_time(self):
        expected = commodities.forward_review(self.folder, self.trials, self.before)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "commodities"
            shutil.copytree(self.folder, folder)
            (folder / RELATIVE).write_bytes(b"broken")
            self.assertEqual(
                commodities.forward_review(folder, self.trials, self.before), expected,
            )
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                commodities.forward_review(folder, self.trials, self.at)


if __name__ == "__main__":
    unittest.main()

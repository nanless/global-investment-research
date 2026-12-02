import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import hk_annual_evidence as hk


class HKAnnualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = hk.read_bundle(hk.ROOT)
        cls.fx_date = cls.bundle["fx"]["date"]
        cls.cny_per_hkd = float(cls.bundle["fx"]["cny_per_hkd"])
        cls.cny_per_usd = float(cls.bundle["fx"]["cny_per_usd"])
        cls.rows = hk.load_verified(hk.ROOT, cls.fx_date)

    def test_coverage_and_cents(self):
        universe = json.loads(
            (hk.ROOT / "equity/state/deep_dossiers.json").read_bytes()
        )["dossiers"]
        self.assertEqual(
            {r["key"] for r in self.bundle["rows"]},
            {k for k in universe if k.startswith("hk-stock:")},
        )
        expected_verified = sum(1 for r in self.bundle["rows"] if not r.get("exclusion"))
        self.assertGreaterEqual(len(self.rows), 65)
        self.assertEqual(len(self.rows), expected_verified)
        self.assertEqual(self.rows["hk-stock:00388.HK"]["value"], 14.01)
        self.assertEqual(self.rows["hk-stock:00293.HK"]["value"], 1.618)
        self.assertEqual(self.rows["hk-stock:00522.HK"]["value"], 2.16)
        self.assertIsNone(self.rows["hk-stock:00522.HK"]["fx_date"])

    def test_reported_currency_and_ordinary_share(self):
        jd = self.rows["hk-stock:09618.HK"]
        self.assertEqual(jd["original_value"], 6.45)
        self.assertAlmostEqual(jd["value"], 6.45 / self.cny_per_hkd)
        self.assertEqual(jd["fx_date"], self.fx_date)
        self.assertTrue(jd["source_url"].endswith("#page=22"))
        aia = self.rows["hk-stock:01299.HK"]
        self.assertEqual(
            (aia["original_currency"], aia["original_value"]), ("USD", 0.5901)
        )
        self.assertAlmostEqual(aia["value"], 0.5901 * self.cny_per_usd / self.cny_per_hkd)
        self.assertLess(self.rows["hk-stock:03690.HK"]["value"], 0)
        self.assertEqual(hk.load_verified(hk.ROOT, "2099-01-01"), {})
        self.assertEqual(hk.load_verified(hk.ROOT, "2026-11-27"), {})

    def test_split_after_report_and_wrong_fixing_date(self):
        changed = copy.deepcopy(self.bundle)
        row = next(r for r in changed["rows"] if not r.get("exclusion"))
        row["action_check"]["splits"] = [["2026-07-20", 2, 1]]
        with self.assertRaisesRegex(ValueError, "拆合"):
            hk.materialize(changed)
        fx = dict(self.bundle["fx"], date="2026-11-27")
        with self.assertRaises(ValueError):
            hk.check_fx(fx, self.fx_date)
        with self.assertRaises(ValueError):
            hk.check_fx(dict(self.bundle["fx"], cny_per_hkd="1.16746"), self.fx_date)

    def test_annual_and_special_securities(self):
        self.assertNotIn("hk-stock:06823.HK", self.rows)
        self.assertNotIn("hk-stock:00823.HK", self.rows)
        self.assertEqual(self.rows["hk-stock:00836.HK"]["original_value"], 2.80)
        self.assertIn("#page=262", self.rows["hk-stock:00836.HK"]["support_url"])
        self.assertEqual(self.rows["hk-stock:00016.HK"]["period_end"], "2026-06-30")
        self.assertEqual(self.rows["hk-stock:01929.HK"]["period_end"], "2026-03-31")
        self.assertEqual(self.rows["hk-stock:09988.HK"]["period_end"], "2026-03-31")

    def test_content_address_rejects_changes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / hk.DIRECTORY
            target.mkdir(parents=True)
            (target / "latest.json").write_text(json.dumps({"sha256": "a" * 64}))
            (target / ("a" * 64 + ".json")).write_text("{}")
            with self.assertRaisesRegex(ValueError, "摘要"):
                hk.read_bundle(root)


if __name__ == "__main__":
    unittest.main()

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
        transient_net = sum(
            1
            for r in self.bundle["rows"]
            if any(
                tok in str(r.get("exclusion") or "").lower()
                for tok in ("timed out", "urlopen error", "temporary failure", "connection reset")
            )
        )
        self.assertGreaterEqual(len(self.rows), 60)
        self.assertGreaterEqual(len(self.rows) + transient_net, 65)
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

    def test_extract_hk_financial_metrics_skips_note_column_and_detects_currency_scale_cents(self):
        note_table = (
            "Consolidated Income Statement (Expressed in HK$'000)\n"
            "Revenue                          4      123,456      110,234\n"
            "Profit attributable to owners   12       45,678       40,123\n"
            "Net cash generated from operating activities  28  52,300  48,900\n"
            "Return on equity: 18.4%\n"
            "Dividends per share             15       161.8 HK cents\n"
            "Net asset value per share: HK$ 24.50\n"
        )
        m = hk.extract_hk_financial_metrics(note_table)
        self.assertEqual(m["currency"], "HKD")
        self.assertEqual(m["unit_scale"], 1e3)
        self.assertAlmostEqual(m["revenue"], 123456.0)
        self.assertAlmostEqual(m["net_income"], 45678.0)
        self.assertAlmostEqual(m["ocf"], 52300.0)
        self.assertAlmostEqual(m["roe_pct"], 18.4)
        self.assertAlmostEqual(m["dps"], 161.8)
        self.assertEqual(m["per_share_units"]["dps"], "HKc")
        self.assertAlmostEqual(m["per_share_scales"]["dps"], 0.01)
        self.assertEqual(m["per_share_units"]["bvps"], "HKD")

        rmb_million = (
            "單位：人民幣百萬元\n"
            "營業收入  5  650,200\n"
            "每股股息: 45 人民幣分\n"
        )
        m_rmb = hk.extract_hk_financial_metrics(rmb_million)
        self.assertEqual(m_rmb["currency"], "CNY")
        self.assertEqual(m_rmb["unit_scale"], 1e6)
        self.assertAlmostEqual(m_rmb["revenue"], 650200.0)
        self.assertEqual(m_rmb["per_share_units"]["dps"], "RMB_fen")
        self.assertAlmostEqual(m_rmb["per_share_scales"]["dps"], 0.01)

    def test_require_reviewed_extractions_verifies_financial_metrics_without_breaking_frozen_rows(self):
        # Frozen REVIEWED_DOCUMENTS without financial_metrics stays 100% valid
        digest, bundle = hk.read_bundle_with_digest(hk.ROOT)
        hk.require_reviewed_extractions(hk.ROOT, bundle, digest)

        # Unreviewed financial_metrics injection on a frozen row must fail closed
        injected = copy.deepcopy(bundle)
        first_active = next(r for r in injected["rows"] if not r.get("exclusion"))
        first_active["financial_metrics"] = {"revenue": 999.0}
        with self.assertRaisesRegex(ValueError, "财务指标"):
            hk.require_reviewed_extractions(hk.ROOT, injected, digest)

        # Reviewed row WITH matching financial_metrics passes cleanly, while mutation fails
        with TemporaryDirectory() as tmp:
            from hashlib import sha256
            from unittest.mock import patch

            root = Path(tmp)
            folder = root / hk.DIRECTORY
            folder.mkdir(parents=True)
            reviewed_bundle = copy.deepcopy(bundle)
            active = next(r for r in reviewed_bundle["rows"] if not r.get("exclusion"))
            active["financial_metrics"] = {"revenue": 123456.0, "currency": "HKD", "unit_scale": 1000.0}
            raw_rev = json.dumps(reviewed_bundle, ensure_ascii=False, sort_keys=True).encode("utf-8")
            rev_sha = sha256(raw_rev).hexdigest()
            (folder / f"{rev_sha}.json").write_bytes(raw_rev)
            reviewed_bundle["last_document_review_sha256"] = rev_sha
            with patch.object(hk, "REVIEWED_DOCUMENTS", frozenset({rev_sha})):
                hk.require_reviewed_extractions(root, reviewed_bundle, rev_sha)
                mutated = copy.deepcopy(reviewed_bundle)
                next(r for r in mutated["rows"] if r["key"] == active["key"])["financial_metrics"]["revenue"] = 1.0
                with self.assertRaisesRegex(ValueError, "财务指标"):
                    hk.require_reviewed_extractions(root, mutated, rev_sha)


if __name__ == "__main__":
    unittest.main()

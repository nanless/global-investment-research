from datetime import datetime, timedelta
from decimal import Decimal
import unittest

from scripts import non_equity_rates as rates
from scripts.providers import fed_h15


RECEIPT = "c5ce3517382189f4b6a127872c6f8035b2875a55d29eb8af0460780fd71fceae"
BASE, TARGET = "2026-11-27", "2026-11-30"
YIELD_PCT = {
    "tips_10Y": ("2.79", "2.78"),
    "tips_20Y": ("3.05", "3.03"),
    "tips_30Y": ("3.19", "3.18"),
    "tips_5Y": ("2.58", "2.59"),
    "tips_7Y": ("2.68", "2.68"),
    "us_10Y": ("4.94", "4.93"),
    "us_1Y": ("4.61", "4.64"),
    "us_20Y": ("5.36", "5.35"),
    "us_2Y": ("4.69", "4.74"),
    "us_30Y": ("5.33", "5.31"),
    "us_3M": ("4.35", "4.32"),
    "us_3Y": ("4.72", "4.74"),
    "us_5Y": ("4.74", "4.76"),
    "us_6M": ("4.46", "4.50"),
    "us_7Y": ("4.82", "4.83"),
}


class H15ReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = rates.ROOT / rates.DIR
        cls.manifest = rates.read_manifest(
            directory / "settlements/20261202T175704.267812Z", RECEIPT
        )
        cls.source = cls.manifest["sources"]["h15"]
        cls.raw = rates.read_payloads(directory, cls.manifest)

    def test_scoped_us_outcomes_leave_original_registrations_and_other_outcomes(self):
        clock = datetime.fromisoformat(self.manifest["captured_at"])
        self.assertEqual(clock.isoformat(), "2026-12-03T01:57:04.267812+08:00")
        self.assertEqual(clock.isoformat(), self.source["received_at"])
        before = clock - timedelta(microseconds=1)
        previous = rates.forward_results(rates.ROOT, before)
        current = rates.forward_results(rates.ROOT, clock)
        self.assertEqual(current["registered"], previous["registered"])
        self.assertEqual(current["scored"], previous["scored"])
        self.assertEqual(current["nowcast_scored"] - previous["nowcast_scored"], 15)
        self.assertEqual(current["pending"] - previous["pending"], -15)
        self.assertEqual(
            rates.load_verified(rates.ROOT, clock), rates.load_verified(rates.ROOT, before)
        )

        changed = []
        for old, new in zip(previous["rows"], current["rows"]):
            if new == old:
                continue
            self.assertIsNone(old["settlement"])
            self.assertEqual({**new, "settlement": None}, old)
            scope = self.manifest["settlement_only"]
            self.assertEqual(new["registration_sha256"], scope["registration_sha256"])
            self.assertEqual(new["forecast_window"]["kind"], "nowcast")
            self.assertEqual(new["forecast_window"]["window_start"], "2026-11-29T17:00:00-05:00")
            f, result = new["forecast"], new["settlement"]
            self.assertEqual((f["base_date"], f["target_date"]), (BASE, TARGET))
            self.assertEqual((f["unit"], result["unit"]), ("基点", "基点"))
            base, target = map(Decimal, YIELD_PCT[new["id"]])
            self.assertEqual(Decimal(str(f["base_value"])), base)
            self.assertEqual(Decimal(str(result["observed_value"])), target)
            self.assertEqual(result["status"], "已计分")
            self.assertEqual(result["next_observed_date"], TARGET)
            self.assertEqual(result["settled_at"], clock.isoformat())
            self.assertEqual(result["source_received_at"], self.source["received_at"])
            self.assertEqual(result["source_url"], self.source["url"])
            self.assertEqual(result["evidence_sha256"], RECEIPT)
            actual = (target - base) * 100
            self.assertAlmostEqual(result["actual_change"], float(actual))
            self.assertAlmostEqual(result["baseline_squared_error"], float(actual ** 2))
            self.assertAlmostEqual(
                result["model_squared_error"], float((actual - Decimal(str(f["model_change"]))) ** 2)
            )
            changed.append(new["id"])
        self.assertCountEqual(changed, YIELD_PCT.keys())

    def test_h15_source_identity_units_dates_and_download_check(self):
        published = self.source["release_date"]
        self.assertEqual(published, "2026-12-01")
        published_rows = fed_h15.release_rows(self.raw["h15"], published)
        values = {(key, day): Decimal(value) for key, day, value in published_rows}
        self.assertEqual(set(day for _, day in values), {"2026-11-24", "2026-11-25", BASE, TARGET})
        download = {
            (key, day): Decimal(value)
            for key, day, value in fed_h15.nominal_download_rows(self.raw["fedddp"])
        }
        self.assertEqual(len(download), 22)
        self.assertEqual(set(day for _, day in download), {BASE, TARGET})
        self.assertEqual(download, {key: values[key] for key in download})

        with self.assertRaisesRegex(ValueError, "刊期不符"):
            fed_h15.release_rows(self.raw["h15"], "2026-11-30")
        with self.assertRaisesRegex(ValueError, "单位不符"):
            fed_h15.release_rows(
                self.raw["h15"].replace(b"Yields in percent per annum", b"Basis points"),
                published,
            )
        with self.assertRaisesRegex(ValueError, "缺美国财政部原始口径"):
            fed_h15.release_rows(
                self.raw["h15"].replace(b"Source: U.S. Treasury.", b"Source: Private data."),
                published,
            )
        with self.assertRaisesRegex(ValueError, "CSV 单位或系列身份不符"):
            fed_h15.nominal_download_rows(
                self.raw["fedddp"].replace(b"Percent:_Per_Year", b"Basis_points", 1)
            )
        with self.assertRaisesRegex(ValueError, "交叉核对读数有分歧"):
            rates.read_sources(
                self.manifest,
                {**self.raw, "fedddp": self.raw["fedddp"].replace(b"4.94", b"9.94")},
            )
        # A valid HTML cell alone cannot compensate for a missing comparison value.
        missing_download = self.raw["fedddp"].replace(b",4.93,", b",,", 1)
        with self.assertRaisesRegex(ValueError, "交叉核对缺期限或日期"):
            rates.read_sources(self.manifest, {**self.raw, "fedddp": missing_download})
        missing_release = self.raw["h15"].replace(b"&nbsp;4.93&nbsp;", b"&nbsp;&nbsp;", 1)
        for download in (self.raw["fedddp"], missing_download):
            with self.assertRaisesRegex(ValueError, "原表缺结算所需期限或日期"):
                rates.read_sources(
                    self.manifest, {"h15": missing_release, "fedddp": download}
                )


if __name__ == "__main__":
    unittest.main()

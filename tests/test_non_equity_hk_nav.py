import json
from datetime import date
from html import escape
import unittest

from scripts import non_equity_hk_nav as hk


class HongKongIssuerNavTests(unittest.TestCase):
    def test_bosera_official_row_separate_from_market_and_iopv(self):
        info = {
            "stockCodeHkd": "03152",
            "stockCode": "03152",
            "ccy": "HKD",
            "fundCode": "HKDMMETF",
            "marketInfoList": [
                ["港幣收市價", "30/11/2026", "HKD 1140.2000", 0, 0],
                [
                    "每基金股份資產淨值 – 港幣 (正式)<sup>5</sup>",
                    "30/11/2026",
                    "HKD 1139.4565",
                    0,
                    0,
                ],
            ],
        }

        def f():
            return hk.extract(
                "03152",
                json.dumps({"retCode": "0000", "data": {"fundInfoVO": info}}).encode(),
            )

        self.assertEqual(f()[:2], (date(2026, 11, 30), 1139.4565))
        info["ccy"] = "USD"
        with self.assertRaisesRegex(ValueError, "柜台"):
            f()
        info["ccy"] = "HKD"
        info["marketInfoList"].pop()
        with self.assertRaisesRegex(ValueError, "正式"):
            f()

    def test_spdr_nav_date_separate_from_web_update_date(self):
        a = {
            "isin": {"value": "US78463V1070"},
            "fund-ticker": {"value": "2840"},
            "nav-date": {"value": "27-Nov-2026"},
            "nav": {
                "label": "NAV",
                "value": "HKD $2,606.70",
                "asOfDateSimple": "27 Nov 2026",
                "originalValue": "2606.70248303",
            },
        }

        def f():
            return hk.extract(
                "02840",
                (
                    '<input id="fund-quick-info" value="'
                    + escape(
                        json.dumps({"asOfDateSimple": "30 Nov 2026", "attrs": a}),
                        quote=True,
                    )
                    + '">'
                ).encode(),
            )

        self.assertEqual(f()[:2], (date(2026, 11, 27), 2606.70248303))
        a["nav-date"]["value"] = "30-Nov-2026"
        with self.assertRaisesRegex(ValueError, "日期"):
            f()

    def test_value_gold_intraday_and_units_not_substituted(self):
        raw = b'Value Gold ETF 3081 HK; Estimated NAV at 30-11-2026 16:00 HKD 100. Price summary<span> (as of <span id="closingPriceDate">26-11-2026</span>)</span> Daily closing price Daily closing NAV 2 Assets under management HKD 16.78 HKD 16.7762 HKD 1000000 </table>'
        self.assertEqual(hk.extract("03081", raw)[:2], (date(2026, 11, 26), 16.7762))
        with self.assertRaisesRegex(ValueError, "净值列"):
            hk.extract("03081", raw.replace(b"Daily closing NAV", b"Intra-day NAV"))


if __name__ == "__main__":
    unittest.main()

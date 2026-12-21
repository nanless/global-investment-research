"""Validate issuer column selection and that a historical web receipt never rolls forward."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from scripts import non_equity_us_nav as nav


def workbook(name="VanEck Gold Miners ETF - GDX", nav_header="NAV", asof="11_27_26"):
    values = []
    sheet = ET.Element("worksheet")
    data = ET.SubElement(sheet, "sheetData")
    # The issuer's Thanksgiving line also carries volume and the prior day's close.
    rows = [(name,), ("Date", nav_header, "Change", "% Change", "Last Trade", "Volume"),
            ("11/27/2026", "78.8853", "", "", "79.18", "33,259,662"),
            ("11/26/2026", "73.7027", "", "", "73.89", "45,309,718"),
            ("11/25/2026", "73.7027", "", "", "73.89", "45,039,139")]
    for i, fields in enumerate(rows, 1):
        row = ET.SubElement(data, "row", {"r": str(i)})
        for j, v in enumerate(fields):
            values.append(v)
            cell = ET.SubElement(row, "c", {"r": chr(65 + j) + str(i), "t": "s"})
            ET.SubElement(cell, "v").text = str(len(values) - 1)
    shared = ET.Element("sst")
    for value in values:
        ET.SubElement(ET.SubElement(shared, "si"), "t").text = value
    buf = BytesIO()
    with ZipFile(buf, "w") as b:
        b.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="GDX_asof_' + asof + '"/></sheets></workbook>')
        b.writestr("xl/worksheets/sheet1.xml", ET.tostring(sheet))
        b.writestr("xl/sharedStrings.xml", ET.tostring(shared))
    return buf.getvalue()


class IssuerNavTests(unittest.TestCase):
    def test_gdx_dates_and_trading_price_are_distinct(self):
        data = workbook()
        self.assertEqual(nav.vaneck_rows(data), [["2026-11-27", 78.8853]])
        self.assertEqual(nav.vaneck_rows(data, {"2026-11-25", "2026-11-27"}),
                         [["2026-11-25", 73.7027], ["2026-11-27", 78.8853]])
        self.assertEqual(nav.vaneck_rows(data, {"2026-11-30"}), [])

    def test_reject_other_instrument_columns_or_header_date(self):
        for raw in (workbook(name="Other currency UCITS"), workbook(nav_header="Last Trade"),
                    workbook(asof="11_25_26")):
            with self.subTest(), self.assertRaises(ValueError):
                nav.vaneck_rows(raw)

    def test_usfr_is_a_fixed_observation(self):
        historical = nav.fetch("USFR", {"2026-11-27"})[0]
        self.assertEqual(historical["series"], [["2026-11-27", 50.382]])
        self.assertEqual(historical["issuer_close"], 50.38)
        self.assertEqual(historical["cusip"], "97717Y527")
        self.assertIn("403", historical["method"])
        newer = nav.fetch("USFR", {"2026-11-30"})[0]
        self.assertEqual(newer["series"], [])
        self.assertEqual(newer["received_at"], historical["received_at"])
        with tempfile.TemporaryDirectory() as tmp:
            original = next(nav.MANUAL.glob("USFR-*.json"))
            (Path(tmp) / original.name).write_bytes(original.read_bytes().replace(b'50.382', b'60.382'))
            with self.assertRaisesRegex(ValueError, "摘要"):
                nav.manual_receipts(Path(tmp))

    def test_vaneck_routes_through_http_transport_and_nasdaq_distributor_nav_tagged(self):
        raw_xlsx = workbook()
        with patch.object(nav.http_transport, "fetch_bytes", return_value=raw_xlsx) as m_fb:
            res = nav.fetch("GDX", {"2026-11-27"})
        self.assertEqual(m_fb.call_count, 1)
        self.assertEqual(res[0]["series"], [["2026-11-27", 78.8853]])

        bnd_json = json.dumps(
            {
                "status": {"rCode": 200},
                "data": {
                    "symbol": "BND",
                    "asOf": "As of Dec 04, 2026",
                    "summaryData": {
                        "NetAssetValue": {"label": "Net Asset Value", "value": "$73.12"},
                        "LastSalePrice": {"label": "Last Sale", "value": "$73.15"},
                    },
                },
            }
        ).encode()
        parsed_bnd = nav.fetch_nasdaq_distributor_nav("BND", {"2026-12-04"}, fetcher=lambda _u: bnd_json)
        self.assertEqual(parsed_bnd["data_tier"], "distributor_nav")
        self.assertEqual(parsed_bnd["nav_source_tier"], "distributor_nav")
        self.assertFalse(parsed_bnd["is_issuer_l1"])
        self.assertEqual(parsed_bnd["series"], [["2026-12-04", 73.12]])

        usfr_json = json.dumps(
            {
                "status": {"rCode": 200},
                "data": {
                    "symbol": "USFR",
                    "summaryData": {
                        "NAV": {"label": "NAV", "value": "$50.39", "asOf": "2026-12-04"},
                    },
                },
            }
        ).encode()
        parsed_usfr = nav.fetch_nasdaq_distributor_nav("USFR", fetcher=lambda _u: usfr_json)
        self.assertFalse(parsed_usfr["is_issuer_l1"])
        self.assertEqual(parsed_usfr["data_tier"], "distributor_nav")
        self.assertEqual(parsed_usfr["series"], [["2026-12-04", 50.39]])

        # Never substitute LastSalePrice when NetAssetValue/NAV is absent
        no_nav = json.dumps(
            {
                "status": {"rCode": 200},
                "data": {
                    "symbol": "BND",
                    "asOf": "As of Dec 04, 2026",
                    "summaryData": {"LastSalePrice": {"value": "$73.15"}},
                },
            }
        ).encode()
        with self.assertRaisesRegex(ValueError, "缺少净值"):
            nav.parse_nasdaq_etf_overview_nav(no_nav, "BND")

    def test_nasdaq_distributor_nav_rejects_weekend_and_future_pit_dates(self):
        weekend_payload = json.dumps(
            {
                "status": {"rCode": 200},
                "data": {
                    "symbol": "BND",
                    "asOf": "As of Dec 05, 2026",  # Saturday
                    "summaryData": {"NetAssetValue": {"value": "$73.12"}},
                },
            }
        ).encode()
        with self.assertRaisesRegex(ValueError, "周末"):
            nav.parse_nasdaq_etf_overview_nav(
                weekend_payload,
                "BND",
                received_at="2026-12-07T10:00:00-05:00",
            )

        future_payload = json.dumps(
            {
                "status": {"rCode": 200},
                "data": {
                    "symbol": "BND",
                    "asOf": "2026-12-07",  # Monday, ahead of Friday receipt
                    "summaryData": {"NetAssetValue": {"value": "$73.12"}},
                },
            }
        ).encode()
        with self.assertRaisesRegex(ValueError, "晚于收件当日"):
            nav.parse_nasdaq_etf_overview_nav(
                future_payload,
                "BND",
                received_at="2026-12-04T20:00:00-05:00",
            )


if __name__ == "__main__":
    unittest.main()

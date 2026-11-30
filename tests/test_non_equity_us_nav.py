"""Validate issuer column selection and that a historical web receipt never rolls forward."""
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()

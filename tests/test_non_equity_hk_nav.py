import json
from datetime import date
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import edition_research, non_equity_hk_nav as hk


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

    def test_csop_hkexnews_fallback_and_optional_capture(self):
        search_payload = json.dumps(
            {
                "result": json.dumps(
                    [
                        {
                            "NEWS_ID": "12345678",
                            "DATE_TIME": "04/12/2026 18:15",
                            "STOCK_CODE": "03053",
                            "TITLE": "CSOP Hong Kong Dollar Money Market ETF - Net Asset Value",
                            "FILE_LINK": "/listedco/listconews/sehk/2026/1204/2026120400888.htm",
                        }
                    ]
                )
            }
        ).encode()
        notice_html = (
            "<html><body>CSOP Hong Kong Dollar Money Market ETF (Stock Code: 03053) "
            "As at 04 December 2026, Net Asset Value per Unit: HKD 1,152.3456</body></html>"
        ).encode()

        # Verify direct parser rejects USD-only notice for 03096 (no HKD counter NAV)
        with self.assertRaisesRegex(ValueError, "港元柜台"):
            hk.parse_hkexnews_csop_nav_notice(
                "03096",
                "CSOP US Dollar Money Market ETF Stock Code: 03096 As at 2026-12-04 NAV per Unit: USD 118.45",
            )

        def fake_fetch(url: str) -> bytes:
            if url == hk.URL["03053"]:
                return b"<script>window.location.href='/en/home';</script>"
            if "titleSearchServlet.do" in url:
                return search_payload
            if url.endswith("2026120400888.htm"):
                return notice_html
            raise AssertionError(f"Unexpected URL: {url}")

        res = hk.lookup("03053", fetcher=fake_fetch)
        self.assertEqual(res["series"], [["2026-12-04", 1152.3456]])
        self.assertEqual(res["url"], hk.URL["03053"])
        self.assertEqual(res["fallback_source"], "hkexnews_official_nav_notice")
        self.assertTrue(res["fallback_notice_url"].endswith("2026120400888.htm"))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = edition_research.capture_non_equity_hk_nav(root=root, codes=["03053"], fetcher=fake_fetch)
            self.assertEqual(summary["succeeded"], ["03053"])
            self.assertEqual(summary["failed"], {})
            loaded = hk.stored("03053", root / hk.DIR)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["series"], [["2026-12-04", 1152.3456]])

        # Verify default lookup routes through http_transport.fetch_bytes
        bosera_raw = json.dumps(
            {
                "retCode": "0000",
                "data": {
                    "fundInfoVO": {
                        "stockCodeHkd": "03152",
                        "stockCode": "03152",
                        "ccy": "HKD",
                        "fundCode": "HKDMMETF",
                        "marketInfoList": [
                            ["每基金股份資產淨值 – 港幣 (正式)", "04/12/2026", "HKD 1141.1234", 0, 0]
                        ],
                    }
                },
            }
        ).encode()
        with patch.object(hk.http_transport, "fetch_bytes", return_value=bosera_raw) as m_fb:
            out = hk.lookup("03152")
        self.assertEqual(m_fb.call_count, 1)
        self.assertEqual(out["series"], [["2026-12-04", 1141.1234]])

    def test_hkexnews_search_url_uses_code_and_parses_real_binary_pdf(self):
        import builtins
        import pymupdf

        url_03053 = hk.hkexnews_nav_search_url(
            "03053", from_date=date(2026, 12, 1), to_date=date(2026, 12, 4)
        )
        url_03096 = hk.hkexnews_nav_search_url(
            "03096", from_date=date(2026, 12, 1), to_date=date(2026, 12, 4)
        )
        self.assertNotEqual(url_03053, url_03096)
        self.assertIn("rowRange=500", url_03053)
        self.assertIn("Hong+Kong+Dollar", url_03053)
        self.assertIn("US+Dollar", url_03096)

        # Build a real binary PDF in memory via PyMuPDF (fitz)
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text(
            (72, 72),
            "CSOP Hong Kong Dollar Money Market ETF (Stock Code: 03053)\n"
            "As at 04 December 2026\n"
            "Net Asset Value per Unit: HKD 1,153.7890",
        )
        pdf_bytes = doc.tobytes()
        doc.close()
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        day, val, _ = hk.parse_hkexnews_csop_nav_notice(
            "03053",
            pdf_bytes,
            notice_url="https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1204/2026120400999.pdf",
        )
        self.assertEqual(day, date(2026, 12, 4))
        self.assertAlmostEqual(val, 1153.7890, places=4)

        # Fail closed when fitz/pymupdf is unavailable instead of UTF-8 decoding binary PDF bytes
        real_import = builtins.__import__

        def block_fitz(name, *args, **kwargs):
            if name in ("pymupdf", "fitz"):
                raise ImportError("simulated missing fitz")
            return real_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", side_effect=block_fitz):
            with self.assertRaisesRegex(ValueError, "PyMuPDF|fitz"):
                hk.parse_hkexnews_csop_nav_notice("03053", pdf_bytes)


if __name__ == "__main__":
    unittest.main()

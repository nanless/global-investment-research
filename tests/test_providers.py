"""Offline unit tests for scripts/providers institutional zero-key data adapters."""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import os
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from scripts.gir_core.time_cst import parse_iso_aware
from scripts.providers import cboe, cffex, fiscal_data, fred, http, lbma


class ProviderAdaptersTests(unittest.TestCase):
    def test_http_headers_and_secret_redaction(self) -> None:
        sec_headers = http.build_headers("https://data.sec.gov/api/xbrl/companyfacts/CIK0000034088.json")
        self.assertIn("@", sec_headers["User-Agent"])
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_xyz"}):
            gh_headers = http.build_headers("https://api.github.com/repos/a/b/deployments")
            self.assertEqual(gh_headers["Authorization"], "Bearer ghp_xyz")

        self.assertEqual(
            http.redact_url_secrets("https://api.stlouisfed.org/fred?series_id=DGS10&api_key=mysecret123"),
            "https://api.stlouisfed.org/fred?series_id=DGS10&api_key=REDACTED",
        )
        self.assertEqual(
            http.redact_url_secrets("https://api.eia.gov/v2/seriesid/X?api_key=DEMO_KEY"),
            "https://api.eia.gov/v2/seriesid/X?api_key=DEMO_KEY",
        )

    def test_http_receipt_preserves_exact_arrival_across_same_second_and_dst(self) -> None:
        url = "https://example.org/observations?token=test-secret"
        payload = b'{"value": 7}'
        new_york = ZoneInfo("America/New_York")
        local_cutoffs = (
            datetime(2026, 11, 1, 1, 30, tzinfo=new_york, fold=0),
            datetime(2026, 11, 1, 1, 30, tzinfo=new_york, fold=1),
        )
        self.assertEqual(local_cutoffs[0].isoformat(), "2026-11-01T01:30:00-04:00")
        self.assertEqual(local_cutoffs[1].isoformat(), "2026-11-01T01:30:00-05:00")
        with mock.patch.object(http.research_http, "read", return_value=payload), \
                mock.patch.object(http, "datetime") as receipt_clock:
            for local in local_cutoffs:
                cutoff = parse_iso_aware(local.isoformat())
                for delay in (0, 1, 500_000):
                    with self.subTest(cutoff=local.isoformat(), delay=delay):
                        utc = cutoff.astimezone(http.timezone.utc) + timedelta(microseconds=delay)
                        receipt_clock.now.return_value = utc
                        body, receipt = http.fetch_json(url, retries=1)
                        self.assertEqual(body, {"value": 7})
                        self.assertEqual(receipt.received_at, utc.isoformat())
                        self.assertEqual(receipt.source_sha256, sha256(payload).hexdigest())
                        self.assertEqual(receipt.byte_length, len(payload))
                        self.assertEqual(receipt.url, "https://example.org/observations?token=REDACTED")
                        self.assertEqual(parse_iso_aware(receipt.received_at) <= cutoff, delay == 0)
        receipt_clock.now.assert_called_with(http.timezone.utc)

    def test_fred_csv_parser_and_catalog(self) -> None:
        csv_text = "observation_date,BAMLH0A0HYM2\n2026-11-26,.\n2026-11-27,3.12\n2026-11-30,3.25\n"
        pts = fred.parse_fred_csv(csv_text, "BAMLH0A0HYM2")
        self.assertEqual(pts, [("2026-11-27", 3.12), ("2026-11-30", 3.25)])
        with self.assertRaises(ValueError):
            fred.parse_fred_csv(csv_text, "DGS10")
        self.assertIn("DFII10", fred.CATALOG)
        self.assertIn("BAMLH0A3HYC", fred.CATALOG)

    def test_fiscal_data_tga_and_auctions_parsers(self) -> None:
        tga_payload = {
            "data": [
                {"record_date": "2026-11-27", "account_type": "Treasury General Account (TGA) Opening Balance", "open_today_bal": "790000"},
                {"record_date": "2026-11-27", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "812345"},
                {"record_date": "2026-11-30", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "830000"},
            ]
        }
        tga = fiscal_data.parse_tga_response(tga_payload)
        self.assertEqual(len(tga), 2)
        self.assertEqual(tga[-1]["tga_usd_m"], 830000.0)

        auc_payload = {
            "data": [
                {
                    "issue_date": "2026-11-30",
                    "security_type": "Note",
                    "security_term": "10-Year",
                    "high_yield": "4.285",
                    "bid_to_cover_ratio": "2.48",
                    "total_accepted": "42000000000",
                    "indirect_bidder_accepted": "28560000000",
                    "offering_amt": "42000000000",
                },
                {"issue_date": "2026-11-30", "security_type": "Bill", "security_term": "13-Week"},
            ]
        }
        aucs = fiscal_data.parse_auctions_response(auc_payload)
        self.assertEqual(len(aucs), 1)
        self.assertEqual(aucs[0]["indirect_pct"], 68.0)
        self.assertEqual(aucs[0]["bid_to_cover"], 2.48)

    def test_lbma_json_parser(self) -> None:
        payload = [
            {"d": "2026-11-28", "v": [None, None, None]},
            {"d": "2026-11-27", "v": [4180.5, 3290.1, 3960.2]},
            {"d": "2026-11-30", "v": [4215.0, 3310.0, 3985.0]},
        ]
        self.assertEqual(
            lbma.parse_lbma_json(payload),
            [("2026-11-27", 4180.5), ("2026-11-30", 4215.0)],
        )

    def test_cboe_csv_and_vol_surface_regime(self) -> None:
        vix_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n11/27/2026,24.0,26.0,23.5,25.2\n11/30/2026,25.0,29.0,24.8,28.5\n"
        vix3m_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n11/27/2026,25.0,26.0,24.5,25.8\n11/30/2026,25.5,27.0,25.0,26.5\n"
        vix = cboe.parse_cboe_csv(vix_csv, "VIX")
        vix3m = cboe.parse_cboe_csv(vix3m_csv, "VIX3M")
        regime = cboe.compute_vol_surface_regime({"VIX": vix, "VIX3M": vix3m})
        self.assertEqual(regime["vix"], 28.5)
        self.assertAlmostEqual(regime["vix_to_vix3m"], 28.5 / 26.5, places=3)
        self.assertTrue(regime["backwardation"])
        self.assertEqual(regime["regime"], "acute_backwardation_stress")

    def test_cffex_member_xml_parser(self) -> None:
        xml_payload = """<?xml version="1.0" encoding="UTF-8"?>
        <settlement>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261130</tradingday><datatypeid>1</datatypeid><volume>12000</volume><varvolume>850</varvolume></data>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261130</tradingday><datatypeid>2</datatypeid><volume>15000</volume><varvolume>-200</varvolume></data>
          <data><instrumentid>IF2612</instrumentid><tradingday>20261130</tradingday><datatypeid>0</datatypeid><volume>99999</volume><varvolume>500</varvolume></data>
        </settlement>"""
        parsed = cffex.parse_cffex_member_xml(xml_payload, "IF")
        self.assertEqual(parsed["trade_date"], "2026-11-30")
        self.assertEqual(parsed["top20_net"], -3000)
        self.assertEqual(parsed["top20_net_change"], 1050)
        self.assertAlmostEqual(parsed["net_ratio_pct"], -11.11, places=2)


if __name__ == "__main__":
    unittest.main()

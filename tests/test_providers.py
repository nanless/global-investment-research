"""Offline unit tests for scripts/providers institutional zero-key data adapters."""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from scripts import cn_annual_evidence, equity_annual_evidence, hk_annual_evidence
from scripts.gir_core.time_cst import parse_iso_aware
from scripts.providers import cboe, cffex, fiscal_data, fred, http, lbma, market_daily_evidence, us_fundamentals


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

    def test_us_xbrl_expanded_metrics_gaap_ifrs_adr_reit_and_cas(self) -> None:
        def fy(val: float) -> list[dict]:
            return [{
                "form": "10-K",
                "start": "2025-01-01",
                "end": "2025-12-31",
                "filed": "2026-02-20",
                "accn": "0000320193-26-000010",
                "val": val,
            }]

        def inst(val: float) -> list[dict]:
            return [{"end": "2025-12-31", "filed": "2026-02-20", "accn": "0000320193-26-000010", "val": val}]

        reit_cf = {
            "entityName": "Prologis Example REIT",
            "facts": {
                "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": inst(100_000_000)}}},
                "us-gaap": {
                    "Revenues": {"units": {"USD": fy(10_000_000_000)}},
                    "OperatingIncomeLoss": {"units": {"USD": fy(3_000_000_000)}},
                    "NetIncomeLoss": {"units": {"USD": fy(2_000_000_000)}},
                    "RealEstateDepreciationAndAmortization": {"units": {"USD": fy(1_500_000_000)}},
                    "GainsLossesOnSalesOfInvestmentRealEstate": {"units": {"USD": fy(300_000_000)}},
                    "ImpairmentOfRealEstate": {"units": {"USD": fy(100_000_000)}},
                    "DepreciationDepletionAndAmortization": {"units": {"USD": fy(1_500_000_000)}},
                    "ShareBasedCompensation": {"units": {"USD": fy(150_000_000)}},
                    "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": fy(3_400_000_000)}},
                    "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": fy(600_000_000)}},
                    "CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": fy(3.50)}},
                    "StockholdersEquity": {"units": {"USD": inst(22_000_000_000)}},
                    "PreferredStockValue": {"units": {"USD": inst(2_000_000_000)}},
                    "Goodwill": {"units": {"USD": inst(3_000_000_000)}},
                    "IntangibleAssetsNetExcludingGoodwill": {"units": {"USD": inst(1_000_000_000)}},
                    "LongTermDebt": {"units": {"USD": inst(12_000_000_000)}},
                    "DebtCurrent": {"units": {"USD": inst(1_000_000_000)}},
                    "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": inst(2_000_000_000)}},
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": fy(102_000_000)}},
                    "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": fy(100_000_000)}},
                },
            },
        }
        m = us_fundamentals.extract_xbrl_companyfacts_metrics(reit_cf, close_px=100.0, ticker="PLD")
        self.assertAlmostEqual(m["common_equity"], 20_000_000_000.0)
        self.assertAlmostEqual(m["tangible_book_value"], 16_000_000_000.0)
        self.assertAlmostEqual(m["bvps"], 200.0, places=3)
        self.assertAlmostEqual(m["tbv_per_share"], 160.0, places=3)
        self.assertAlmostEqual(m["p_tbv"], 0.625, places=3)
        self.assertAlmostEqual(m["roe_pct"], 10.0, places=2)
        self.assertAlmostEqual(m["rotce_pct"], 12.5, places=2)
        self.assertAlmostEqual(m["fcf"], 2_800_000_000.0)
        self.assertAlmostEqual(m["sbc_adjusted_fcf"], 2_650_000_000.0)
        self.assertAlmostEqual(m["ebitda"], 4_500_000_000.0)
        # LongTermDebt (12B) already includes DebtCurrent (1B) -> total_debt=12B, net_debt=10B, EV=10B+10B+2B(pref)=22B
        self.assertAlmostEqual(m["total_debt"], 12_000_000_000.0)
        self.assertAlmostEqual(m["enterprise_value"], 22_000_000_000.0)
        self.assertAlmostEqual(m["ev_ebitda"], round(22.0 / 4.5, 2), places=2)
        self.assertAlmostEqual(m["dividend_yield_pct"], 3.5, places=2)
        # NAREIT FFO = 2.0B + 1.5B - 0.3B + 0.1B = 3.3B -> $33/sh -> P/FFO = 100/33 = 3.03
        self.assertAlmostEqual(m["nareit_ffo_proxy"], 3_300_000_000.0)
        self.assertAlmostEqual(m["nareit_ffo_per_share"], 33.0, places=3)
        self.assertAlmostEqual(m["p_ffo"], 3.03, places=2)
        self.assertAlmostEqual(m["weighted_avg_shares_diluted"], 102_000_000.0)

        # IFRS-full FPI with ADR ratio (TSM = 5 ordinary shares per ADR)
        tsm_cf = {
            "entityName": "TSMC",
            "facts": {
                "ifrs-full": {
                    "ProfitLossAttributableToOwnersOfParent": {"units": {"TWD": [{
                        "form": "20-F", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-04-15", "val": 1_200_000_000_000
                    }]}},
                    "EquityAttributableToOwnersOfParent": {"units": {"TWD": [{
                        "end": "2025-12-31", "filed": "2026-04-15", "val": 4_000_000_000_000
                    }]}},
                    "NumberOfSharesIssued": {"units": {"shares": [{
                        "end": "2025-12-31", "filed": "2026-04-15", "val": 25_000_000_000
                    }]}},
                }
            },
        }
        m_tsm = us_fundamentals.extract_xbrl_companyfacts_metrics(tsm_cf, close_px=200.0, ticker="TSM")
        self.assertEqual(m_tsm["adr_ratio"], 5.0)
        self.assertAlmostEqual(m_tsm["adr_equivalent_shares"], 5_000_000_000.0)
        self.assertAlmostEqual(m_tsm["tbv_per_share"], 800.0, places=2)  # 4T TWD / 5B ADRs = 800 TWD/ADR
        self.assertAlmostEqual(m_tsm["roe_pct"], 30.0, places=2)
        self.assertIsNone(m_tsm["p_tbv"])  # Never divide USD close by TWD TBV!

        # AccessionCAS archival & offline cache hit in fetch_sec_companyfacts_live
        with TemporaryDirectory() as tmp:
            cas_dir = Path(tmp) / "accession_cas"
            receipt = http.FetchReceipt(
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
                received_at="2026-12-06T12:00:00+00:00",
                source_sha256="a" * 64,
                byte_length=128,
            )
            with mock.patch.object(us_fundamentals.http, "fetch_json", return_value=(reit_cf, receipt)) as m_live:
                first = us_fundamentals.fetch_sec_companyfacts_live(320193, cas_root=cas_dir, close_px=100.0)
            self.assertFalse(first["cached_from_cas"])
            self.assertEqual(m_live.call_count, 1)
            self.assertEqual(first["accession_key"], "sec:0000320193:cf-0000320193-26-000010")

            # Second call with accession_number must reuse AccessionCAS offline without calling http.fetch_json!
            with mock.patch.object(us_fundamentals.http, "fetch_json", side_effect=AssertionError("network call")):
                second = us_fundamentals.fetch_sec_companyfacts_live(
                    320193,
                    cas_root=cas_dir,
                    accession_number="0000320193-26-000010",
                    close_px=100.0,
                )
            self.assertTrue(second["cached_from_cas"])
            self.assertAlmostEqual(second["nareit_ffo_proxy"], 3_300_000_000.0)
            loaded_payload, loaded_rec = us_fundamentals.load_sec_companyfacts_from_cas(320193, cas_root=cas_dir)
            self.assertEqual(loaded_payload["entityName"], "Prologis Example REIT")
            self.assertEqual(loaded_rec.accession_key, first["accession_key"])

    def test_cn_hk_sec_accession_cas_and_structured_metrics_and_hkex_short_piggyback(self) -> None:
        # 1. CNINFO structured metrics + AccessionCAS
        cn_text = (
            "营业收入(元) 174,144,060,000.00\n"
            "归属于上市公司股东的净利润(元) 86,228,150,000.00\n"
            "经营活动产生的现金流量净额(元) 92,464,000,000.00\n"
            "加权平均净资产收益率(%) 36.12%\n"
            "归属于上市公司股东的每股净资产(元/股) 185.64\n"
            "拟向全体股东每10股派发现金红利276.24元（含税）。\n"
        )
        cn_m = cn_annual_evidence.extract_financial_metrics(cn_text)
        self.assertAlmostEqual(cn_m["revenue"], 174_144_060_000.0)
        self.assertAlmostEqual(cn_m["net_income"], 86_228_150_000.0)
        self.assertAlmostEqual(cn_m["ocf"], 92_464_000_000.0)
        self.assertAlmostEqual(cn_m["roe_pct"], 36.12)
        self.assertAlmostEqual(cn_m["bvps"], 185.64)
        self.assertAlmostEqual(cn_m["dps"], 27.624)

        # 2. HKEX structured metrics (including insurer embedded_value_per_share) + AccessionCAS
        hk_text = (
            "Total revenue: US$ 38,500.5\n"
            "Profit attributable to shareholders: US$ 6,836.0\n"
            "Net cash generated from operating activities: US$ 7,920.0\n"
            "Return on equity: 15.8%\n"
            "Net asset value per share: US$ 4.12\n"
            "Total dividend per share: HK$ 1.75\n"
            "Embedded value per share: US$ 6.84\n"
        )
        hk_m = hk_annual_evidence.extract_hk_financial_metrics(hk_text)
        self.assertAlmostEqual(hk_m["revenue"], 38500.5)
        self.assertAlmostEqual(hk_m["net_income"], 6836.0)
        self.assertAlmostEqual(hk_m["ocf"], 7920.0)
        self.assertAlmostEqual(hk_m["roe_pct"], 15.8)
        self.assertAlmostEqual(hk_m["bvps"], 4.12)
        self.assertAlmostEqual(hk_m["dps"], 1.75)
        self.assertAlmostEqual(hk_m["embedded_value_per_share"], 6.84)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cn_key = cn_annual_evidence.archive_cninfo_pdf_to_cas(
                root, "1220987654", b"%PDF-1.4 cninfo", url="https://static.cninfo.com.cn/finalpage/2026-04-01/1220987654.PDF"
            )
            self.assertEqual(cn_key, "cninfo:1220987654")
            self.assertEqual(cn_annual_evidence.load_cninfo_pdf_from_cas(root, "1220987654"), b"%PDF-1.4 cninfo")

            hk_url = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0320/2026032000123.pdf"
            hk_key = hk_annual_evidence.archive_hkex_pdf_to_cas(root, hk_url, b"%PDF-1.4 hkex", url=hk_url)
            self.assertEqual(hk_key, "hkex:2026032000123")
            self.assertEqual(hk_annual_evidence.load_hkex_pdf_from_cas(root, hk_url), b"%PDF-1.4 hkex")

            sec_sub = json.dumps({"cik": "320193", "filings": {"recent": {"accessionNumber": ["0000320193-26-000010"]}}}).encode()
            sec_key = equity_annual_evidence.archive_sec_payload_to_cas(
                root, 320193, sec_sub, url="https://data.sec.gov/submissions/CIK0000320193.json", kind="submissions"
            )
            self.assertEqual(sec_key, "sec:0000320193:sub-0000320193-26-000010")
            self.assertEqual(
                equity_annual_evidence.load_sec_payload_from_cas(root, 320193, "0000320193-26-000010", kind="submissions"),
                sec_sub,
            )

        # 3. Zero-extra-HTTP-request HKEX #short_selling piggyback in hkex_cash_day()
        raw_hkex = (
            'DAILY QUOTATIONS\nDATE: 03 DEC 2026 (THURSDAY)\n<a name = "quotations">QUOTATIONS</a>\n'
            '    939 CCB  HKD   5.25    5.35    5.42      150,240\n'
            '                  5.38    5.36    5.29      811,000\n'
            '<a name="sales_all">SALES</a>\n'
            '<a name="short_selling">SHORT SELLING</a><pre>\n'
            '    939 CCB                         30,000          162,200\n'
            'TOTAL SHORT SELLING TURNOVER (HKD) :                162,200\n'
            '</pre><a name = "other_info">OTHER</a>\n'
            '1. STOCKS EX-ENTITLEMENT TODAY\nCODE  NAME OF STOCK    EX-ENTITLEMENT ITEM\n-\n'
            '2. INDEX AMENDMENT\n</html>'
        ).encode()
        day = "2026-12-03"
        hkex_url = "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261203e.htm"
        received = "2026-12-04T01:45:42+08:00"
        proof = http.FetchReceipt(hkex_url, received, sha256(raw_hkex).hexdigest(), len(raw_hkex))
        row = market_daily_evidence.hkex_cash_day(raw_hkex, proof, day, ["00939.HK"], cutoff=received)["00939.HK"]
        self.assertIn("short_selling", row)
        self.assertEqual(row["short_selling"]["shares"], 30000)
        self.assertAlmostEqual(row["short_selling"]["turnover"], 162200.0)
        self.assertAlmostEqual(row["short_selling"]["short_turnover_ratio_pct"], 20.0)
        self.assertEqual(row["short_selling"]["extra_http_requests"], 0)

    def test_xbrl_stale_balance_sheet_tags_discarded_and_multiclass_shares_guarded(self) -> None:
        # 1. Retired 2020 auxiliary balance-sheet tags (>400d older than 2025 equity anchor) must be discarded
        stale_cf = {
            "entityName": "Stale Tag Test Corp",
            "facts": {
                "dei": {
                    "EntityCommonStockSharesOutstanding": {
                        "units": {"shares": [{"end": "2020-12-31", "filed": "2021-02-15", "val": 50_000_000}]}
                    }
                },
                "us-gaap": {
                    "StockholdersEquity": {
                        "units": {"USD": [{"end": "2025-12-31", "filed": "2026-02-20", "val": 10_000_000_000}]}
                    },
                    "PreferredStockValue": {
                        "units": {"USD": [{"end": "2020-12-31", "filed": "2021-02-15", "val": 4_000_000_000}]}
                    },
                    "Goodwill": {
                        "units": {"USD": [{"end": "2020-12-31", "filed": "2021-02-15", "val": 3_000_000_000}]}
                    },
                    "LongTermDebtNoncurrent": {
                        "units": {"USD": [{"end": "2020-12-31", "filed": "2021-02-15", "val": 9_000_000_000}]}
                    },
                    "CashAndCashEquivalentsAtCarryingValue": {
                        "units": {"USD": [{"end": "2025-12-31", "filed": "2026-02-20", "val": 2_000_000_000}]}
                    },
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {
                        "units": {"shares": [{
                            "form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 100_000_000
                        }]}
                    },
                },
            },
        }
        m_stale = us_fundamentals.extract_xbrl_companyfacts_metrics(stale_cf, close_px=100.0)
        self.assertIsNone(m_stale["preferred_stock_equity"])
        self.assertIsNone(m_stale["goodwill"])
        self.assertIsNone(m_stale["long_term_debt"])
        self.assertIsNone(m_stale["shares_outstanding"])
        self.assertAlmostEqual(m_stale["common_equity"], 10_000_000_000.0)
        self.assertAlmostEqual(m_stale["tangible_book_value"], 10_000_000_000.0)
        self.assertAlmostEqual(m_stale["adr_equivalent_shares"], 100_000_000.0)
        self.assertAlmostEqual(m_stale["bvps"], 100.0, places=3)

        # 2. Multi-class issuer (e.g. GOOGL): EntityCommonStockSharesOutstanding flattens to Class A only (5.8B),
        #    while WeightedAverageNumberOfDilutedSharesOutstanding has full economic shares (12.4B > 1.05x).
        multiclass_cf = {
            "entityName": "Alphabet Inc.",
            "facts": {
                "dei": {
                    "EntityCommonStockSharesOutstanding": {
                        "units": {"shares": [{"end": "2025-12-31", "filed": "2026-02-10", "val": 5_800_000_000}]}
                    }
                },
                "us-gaap": {
                    "StockholdersEquity": {
                        "units": {"USD": [{"end": "2025-12-31", "filed": "2026-02-10", "val": 310_000_000_000}]}
                    },
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {
                        "units": {"shares": [{
                            "form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-10", "val": 12_400_000_000
                        }]}
                    },
                },
            },
        }
        m_googl = us_fundamentals.extract_xbrl_companyfacts_metrics(multiclass_cf, close_px=200.0, ticker="GOOGL")
        self.assertAlmostEqual(m_googl["adr_equivalent_shares"], 12_400_000_000.0)
        self.assertAlmostEqual(m_googl["bvps"], 25.0, places=3)  # 310B / 12.4B = 25.0 (NOT 310B / 5.8B = 53.45!)
        # Even without ticker hint, >1.05x ratio automatically triggers multi-class guard
        m_anon = us_fundamentals.extract_xbrl_companyfacts_metrics(multiclass_cf, close_px=200.0)
        self.assertAlmostEqual(m_anon["adr_equivalent_shares"], 12_400_000_000.0)

    def test_us_companyfacts_cas_tamper_propagates_loud_value_error(self) -> None:
        cf = {
            "entityName": "Tamper Check Corp",
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [{
                                "form": "10-K",
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "filed": "2026-02-20",
                                "accn": "0000320193-26-000099",
                                "val": 100.0,
                            }]
                        }
                    }
                }
            },
        }
        with TemporaryDirectory() as tmp:
            cas_dir = Path(tmp) / "accession_cas"
            receipt = http.FetchReceipt(
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
                received_at="2026-12-06T12:00:00+00:00",
                source_sha256="b" * 64,
                byte_length=128,
            )
            with mock.patch.object(us_fundamentals.http, "fetch_json", return_value=(cf, receipt)):
                first = us_fundamentals.fetch_sec_companyfacts_live(320193, cas_root=cas_dir)
            cas = us_fundamentals.http_transport.AccessionCAS(cas_dir)
            target = cas.path_for(first["accession_key"])
            # Corrupt the on-disk CAS object; subsequent put_json must NOT swallow tamper ValueError!
            target.write_bytes(b"corrupted-not-gzip-bytes")
            with mock.patch.object(us_fundamentals.http, "fetch_json", return_value=(cf, receipt)):
                with self.assertRaisesRegex(ValueError, "Corrupted AccessionCAS"):
                    us_fundamentals.fetch_sec_companyfacts_live(320193, cas_root=cas_dir)


if __name__ == "__main__":
    unittest.main()

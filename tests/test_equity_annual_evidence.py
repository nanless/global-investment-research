"""Annual filings, classes, time boundaries, and immutable replay of the real US universe."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import equity_annual_evidence as annual


NOVEMBER_SAMPLE = "a46e104dd5f1e1dba9988dfbf6993d61fb59eef3d057b29b4896fe57993fecbc"


def fixture():
    filing = {"form": "10-K", "reportDate": "2025-12-31", "filingDate": "2026-02-10",
              "acceptanceDateTime": "2026-02-10T20:05:00Z", "accessionNumber": "0000000001-26-000002",
              "items": "", "primaryDocument": "test-20251231.htm"}
    fact = {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-10",
            "accn": filing["accessionNumber"], "val": 2, "fp": "FY"}
    return {"key": "us-stock:ABC", "cik_hint": 1,
            "listing": {"symbol": "ABC", "test": "N", "exchange": "Q", "etf": "N", "title": "Example Common Stock"},
            "sec": {"cik": 1, "tickers": ["ABC"], "exchanges": ["Nasdaq"], "filings": [filing],
                    "concept": {"cik": 1, "tag": annual.TAG, "taxonomy": "us-gaap",
                                "unit": "USD/shares", "facts": [fact]}}}


class TestSECAnnualEvidence(unittest.TestCase):
    def test_cannot_use_filing_or_acceptance_day(self):
        row = fixture()
        self.assertIsNone(annual.assess(row, "2026-02-10")[0])
        self.assertEqual(annual.assess(row, "2026-02-11")[0]["value"], 2)
        row["sec"]["filings"][0]["acceptanceDateTime"] = "2026-02-11T21:00:00Z"
        self.assertIsNone(annual.assess(row, "2026-02-11")[0])

    def test_cik_ticker_unit_quarter_comparative_and_zero(self):
        for field in ("cik", "tag", "unit", "taxonomy"):
            row = fixture()
            row["sec"]["concept"][field] = "wrong"
            with self.assertRaises(ValueError):
                annual.assess(row, "2026-02-11")
        row = fixture()
        row["sec"]["tickers"] = ["XYZ"]
        self.assertIsNone(annual.assess(row, "2026-02-11")[0])
        for key, value in (("start", "2025-10-01"), ("end", "2024-12-31"), ("fp", "Q4"),
                           ("filed", "2026-01-01"), ("accn", "0000000002-26-000001")):
            row = fixture()
            row["sec"]["concept"]["facts"][0][key] = value
            self.assertIsNone(annual.assess(row, "2026-02-11")[0])
        row = fixture()
        row["sec"]["concept"]["facts"][0]["val"] = 0
        self.assertEqual(annual.assess(row, "2026-02-11")[0]["value"], 0)

    def test_amendment_nonreliance_and_ambiguous_values(self):
        row = fixture()
        row["sec"]["filings"].append({**row["sec"]["filings"][0], "form": "10-K/A",
                                      "filingDate": "2026-02-12", "accessionNumber": "0000000001-26-000003",
                                      "acceptanceDateTime": "2026-02-12T19:00:00Z"})
        self.assertIsNotNone(annual.assess(row, "2026-02-12")[0])
        self.assertIsNone(annual.assess(row, "2026-02-13")[0])
        row["sec"]["filings"][-1].update(form="8-K", items="4.02")
        self.assertIn("4.02", annual.assess(row, "2026-02-13")[1])
        row = fixture()
        facts = row["sec"]["concept"]["facts"]
        facts.append({**facts[0], "val": 3})
        self.assertIsNone(annual.assess(row, "2026-02-13")[0])

    def test_stale_and_foreign_filers(self):
        row = fixture()
        self.assertIsNone(annual.assess(row, "2027-11-01")[0])
        row["sec"]["filings"][0]["form"] = "20-F"
        self.assertIsNone(annual.assess(row, "2026-02-13")[0])

    def test_class_specific_table_requires_matching_annual_filing(self):
        row = fixture()
        row["listing"]["title"] = "Example Class A Common Stock"
        self.assertIsNone(annual.assess(row, "2026-02-13")[0])
        row["class_fact"] = {"source_url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000002/test-20251231.htm",
                             "accession": "0000000001-26-000002", "period_end": "2025-12-31",
                             "period_start": "2025-01-01", "value": 2.05, "cik": 1, "unit": "USD/shares",
                             "share_class": "Class A", "line_item": "diluted_eps", "locator": "class column",
                             "method": "class_table"}
        self.assertEqual(annual.assess(row, "2026-02-13")[0]["value"], 2.05)
        row["class_fact"]["method"] = "entity_reconciled"
        with self.assertRaises(ValueError):
            annual.assess(row, "2026-02-13")
        row["class_fact"]["accession"] = "0000000001-24-000003"
        self.assertIsNone(annual.assess(row, "2026-02-13")[0])

    def test_receipt_clock_duplicates_and_digest(self):
        row = fixture()
        _, row["status"] = annual.assess(row, "2026-02-13")
        state = {"version": 1, "quote_goal": "2026-02-13", "captured_at": "2026-02-14T10:00:00Z",
                 "rows": [row]}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            checksum = annual.save(root, state)
            self.assertEqual(annual.load_verified(root, "2026-02-13T23:59:00Z"), {})
            self.assertIn(row["key"], annual.load_verified(root, "2026-02-14T10:00:00Z"))
            newer = deepcopy(state)
            newer["captured_at"] = "2026-02-15T10:00:00Z"
            newer["rows"][0]["sec"]["concept"]["facts"][0]["val"] = 3
            checksum = annual.save(root, newer)
            self.assertEqual(annual.load_verified(root)["us-stock:ABC"]["value"], 3)
            self.assertEqual(annual.load_verified(root, "2026-02-14T12:00:00Z")["us-stock:ABC"]["value"], 2)
            (root / annual.DIR / (checksum + ".json")).write_bytes(b"{}")
            with self.assertRaises(ValueError):
                annual.load_verified(root)
        dupes = deepcopy(state)
        dupes["rows"].append(row)
        with self.assertRaises(ValueError):
            annual.verified(dupes)

    def test_filed_split_and_spinoff_outcomes(self):
        from decimal import Decimal
        actions = json.loads((annual.ROOT / annual.DIR / "price_actions.json").read_bytes())
        rows = {r["key"]: r for r in actions}
        bkng = rows["us-stock:BKNG"]
        self.assertEqual((bkng["kind"], bkng["day"]), ("split", "2026-04-06"))
        amount = Decimal(str(bkng["raw_diluted_eps"])) * bkng["denominator"] / bkng["numerator"]
        self.assertEqual(amount, Decimal(str(bkng["adjusted_diluted_eps"])))
        spgi = rows["us-stock:SPGI"]
        self.assertEqual((spgi["kind"], spgi["day"]), ("spinoff", "2026-07-01"))
        self.assertIsNone(spgi["adjusted_diluted_eps"])
        self.assertIsNone(spgi["numerator"])

    def test_actual_amendment_scope_and_later_unreviewed_amendment(self):
        snap = annual.read_pinned(annual.ROOT / annual.DIR, NOVEMBER_SAMPLE)
        rows = {r["key"]: r for r in snap["rows"]}
        for symbol, expected in (("AMD", 2.65), ("TSLA", 1.08)):
            row = rows["us-stock:" + symbol]
            value, _ = annual.assess(row, snap["quote_goal"])
            self.assertEqual(value["value"], expected)
            self.assertNotEqual(value["source_url"], value["amendment_url"])
            self.assertGreater(value["accepted_at"], value["original_accepted_at"])
            if symbol == "AMD":
                self.assertEqual((value["continuing_diluted_eps"], value["discontinued_diluted_eps"]), (2.61, .04))
            changed = deepcopy(row)
            later = dict(next(f for f in changed["sec"]["filings"] if f["form"] == "10-K/A"))
            later.update(accessionNumber="0000000001-26-000200", filingDate="2026-11-26",
                         acceptanceDateTime="2026-11-26T20:00:00Z")
            changed["sec"]["filings"].append(later)
            self.assertIsNone(annual.assess(changed, snap["quote_goal"])[0])

    def test_actual_share_class_reconciliation(self):
        snap = annual.read_pinned(annual.ROOT / annual.DIR, NOVEMBER_SAMPLE)
        checked = annual.verified(snap)
        self.assertEqual(len(snap["rows"]), 80)
        self.assertEqual(checked["us-stock:GOOGL"]["value"], 10.82)
        row = next(r for r in snap["rows"] if r["key"] == "us-stock:GOOGL")
        basis = checked[row["key"]]
        entity = {f["val"] for f in row["sec"]["concept"]["facts"]
                  if f["start"] == basis["period_start"] and f["end"] == basis["period_end"]
                  and f["accn"] == basis["accession"]}
        self.assertEqual(entity, {10.81})
        self.assertEqual(checked["us-stock:V"]["value"], 12.32)
        self.assertEqual(checked["us-stock:CRWV"]["value"], -2.81)
        self.assertNotIn("us-stock:XOM", checked)
        self.assertNotIn("us-stock:TSM", checked)
        self.assertNotIn("us-stock:ANT", checked)

    def test_cas_tamper_raises_loud_and_split_submission_concept_hints(self):
        from unittest.mock import patch

        with TemporaryDirectory() as temp:
            root = Path(temp)
            sub_url, concept_url = annual.urls(320193)
            sub_v1 = json.dumps(
                {"cik": "320193", "name": "Example", "tickers": ["ABC"], "exchanges": ["Nasdaq"],
                 "filings": {"recent": {
                     "accessionNumber": ["0000320193-26-000088"],
                     "filingDate": ["2026-02-10"],
                     "reportDate": ["2025-12-31"],
                     "acceptanceDateTime": ["2026-02-10T20:05:00Z"],
                     "form": ["10-K"],
                     "primaryDocument": ["abc-20251231.htm"],
                     "items": [""],
                     "isXBRL": [1],
                 }}}
            ).encode()
            sub_v2 = sub_v1.replace(b"Example", b"Example Updated")
            concept_raw = json.dumps(
                {"cik": 320193, "tag": annual.TAG, "taxonomy": "us-gaap",
                 "units": {"USD/shares": [{
                     "form": "10-K", "start": "2025-01-01", "end": "2025-12-31",
                     "filed": "2026-02-10", "accn": "0000320193-26-000010", "val": 2.5, "fp": "FY",
                 }]}}
            ).encode()

            # 1. Legitimate immutability overwrite conflict disambiguates cleanly
            k1 = annual.archive_sec_payload_to_cas(root, 320193, sub_v1, url=sub_url, kind="submissions")
            k2 = annual.archive_sec_payload_to_cas(root, 320193, sub_v2, url=sub_url, kind="submissions")
            self.assertNotEqual(k1, k2)
            self.assertEqual(annual.accession_cas(root).get_bytes(k1), sub_v1)
            self.assertEqual(annual.accession_cas(root).get_bytes(k2), sub_v2)

            # 2. Tampered CAS object must raise ValueError loud (NOT swallowed into disambiguated key)
            cas = annual.accession_cas(root)
            cas.path_for(k1).write_bytes(b"tampered-cas-file")
            with self.assertRaisesRegex(ValueError, "Corrupted AccessionCAS"):
                annual.archive_sec_payload_to_cas(root, 320193, sub_v2, url=sub_url, kind="submissions")

            # 3. Dict cas_accessions hints submissions and concept independently
            root2 = Path(temp) / "split_hints"
            annual.archive_sec_payload_to_cas(
                root2, 320193, sub_v1, url=sub_url, kind="submissions", accession_number="0000320193-26-000088"
            )
            annual.archive_sec_payload_to_cas(
                root2, 320193, concept_raw, url=concept_url, kind="concept", accession_number="0000320193-26-000010"
            )
            fetched_urls: list[str] = []

            def fake_fetch(url: str) -> bytes:
                fetched_urls.append(url)
                if url == annual.TICKERS:
                    return json.dumps({"0": {"ticker": "ABC", "cik_str": 320193}}).encode()
                if "nasdaqlisted" in url:
                    return b"Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\nABC|Example Common Stock|Q|N|N|100|N|N\nFile Creation Time: 1204202618:00|||||||\n"
                if "otherlisted" in url:
                    return b"ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\nFile Creation Time: 1204202618:00|||||||\n"
                raise AssertionError(f"Unexpected live SEC fetch despite split CAS hints: {url}")

            with patch.object(annual, "company_view", return_value={"us-stock:ABC": {}}):
                snap = annual.capture(
                    root2,
                    "2026-02-12",
                    fetch=fake_fetch,
                    cas_accessions={
                        320193: {
                            "submissions": "0000320193-26-000088",
                            "concept": "0000320193-26-000010",
                        }
                    },
                )
            self.assertEqual(len(snap["rows"]), 1)
            self.assertFalse(any("data.sec.gov" in u for u in fetched_urls))


if __name__ == "__main__":
    unittest.main()

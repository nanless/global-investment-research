"""Ensure SEC index metadata stays outside directional valuation inputs."""

from collections import Counter
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.models_v2 import us_news_liquidity_engine as engine, us_valuation


ROOT = Path(__file__).resolve().parents[1]
CUTOFF_DATE = date(2026, 12, 2)
MSTR_FORM_URL = (
    "https://www.sec.gov/Archives/edgar/data/"
    "1050446/000119312526480940/mstr-20261130.htm"
)


class UsSecDisclosureMetadataTests(unittest.TestCase):
    def setUp(self):
        self.read_cas_latest = engine._read_cas_latest
        self.archive = self.read_cas_latest(ROOT / "equity/state/edition_disclosures/2026-11-30_1800")
        self.mstr = next(row for row in self.archive["rows"] if row["key"] == "us-stock:MSTR")
        self.msft = {
            "key": "us-stock:MSFT",
            "status": "checked",
            "documents": [{
                "at": "2026-12-02T05:00:00+00:00",
                "title": "Form 8-K/A msft-administrative-change.htm",
                "url": "https://www.sec.gov/Archives/edgar/data/789019/example/msft-administrative-change.htm",
                "summary": "A purported description alongside index metadata",
            }],
        }

    def test_real_mstr_8k_nvo_6k_and_cb_144_stay_pending_from_index_only(self):
        self.assertEqual(self.mstr["documents"][0]["url"], MSTR_FORM_URL)
        pending, noise = engine.audit_us_sec_filing_index(
            {"rows": [*self.archive["rows"], self.msft]}, CUTOFF_DATE
        )
        self.assertEqual(Counter(row["ticker"] for row in noise), {"JPM": 8})
        self.assertEqual(
            {(row["ticker"], row["form"]) for row in pending},
            {("MSTR", "8-K"), ("MSFT", "8-K/A"), ("NVO", "6-K"), ("CB", "144")},
        )
        self.assertEqual(
            next(row["url"] for row in pending if row["ticker"] == "NVO"),
            "https://www.sec.gov/Archives/edgar/data/353278/000117184326007766/f6k_113026.htm",
        )
        for row in pending:
            self.assertEqual(row["reason"], "awaiting_filing_text_review")
            self.assertEqual(set(row), {"ticker", "form", "title", "at", "url", "reason"})

    def hypothetical_recent_index(self, cutoff, rows):
        reported_at = (cutoff - timedelta(minutes=2)).isoformat()
        # Use relative fixture clocks here so the production report date can move.
        return {
            "captured_at": cutoff.isoformat(),
            "rows": [
                {**row, "documents": [{**doc, "at": reported_at} for doc in row["documents"]]}
                for row in rows
            ],
        }

    def test_panoramic_only_changes_audit_when_index_only_evidence_is_added(self):
        market_state = ROOT / "equity/state/market_state.json"
        cutoff = datetime.fromisoformat(json.loads(market_state.read_bytes())["as_of_cst"])
        forms = ("6-K/A", "10-K", "10-Q", "20-F", "40-F", "4", "SC 13D", "OTHER")
        additional = {
            "key": "us-stock:MSFT",
            "documents": [{"title": f"{form} filing.htm"} for form in forms],
        }
        nvo = next(row for row in self.archive["rows"] if row["key"] == "us-stock:NVO")
        cb = next(row for row in self.archive["rows"] if row["key"] == "us-stock:CB")
        supplement = self.hypothetical_recent_index(cutoff, [self.mstr, self.msft, nvo, cb, additional])
        with patch.object(engine, "_read_cas_latest", side_effect=lambda folder: (
            supplement if folder.parent.name == "edition_disclosures" else self.read_cas_latest(folder)
        )):
            changed = us_valuation.evaluate_us_panoramic(ROOT, include_backtest=False)
            supplement["rows"] = []
            result = us_valuation.evaluate_us_panoramic(ROOT, include_backtest=False)
        self.assertEqual(changed["coverage"].pop("sec_disclosures_pending_review"), 4 + len(forms))
        pending = changed["sec_disclosure_audit"].pop("pending_review")
        self.assertEqual({item["ticker"] for item in pending}, {"MSTR", "MSFT", "NVO", "CB"})
        self.assertTrue(set(forms) <= {item["form"] for item in pending})
        self.assertEqual(changed, result)

    def test_editorially_verified_fact_retains_shock_only_after_its_actual_receipt(self):
        state_path = ROOT / "equity/state"
        policy_path = state_path / "policy_calendar.json"
        policy = json.loads(policy_path.read_bytes())
        cutoff = datetime.fromisoformat(json.loads((state_path / "market_state.json").read_bytes())["as_of_cst"])
        record = {
            "event_id": "test-confirmed-index-change",
            "revision": 1,
            "headline": "MSCI 正式公布剔除 Strategy（MSTR）",
            "summary": "正式调整将导致跟踪该指数的基金被动卖出",
            "source_kind": "issuer",
            "source_url": "https://www.msci.com/index-review",
            "status": "confirmed",
            "region": "US",
            "affected_markets": ["us-stock"],
            "published_at": (cutoff - timedelta(minutes=3)).isoformat(),
            "received_at": (cutoff - timedelta(minutes=1)).isoformat(),
            "exposures": [{
                "instrument_id": "us-stock:MSTR",
                "direction": "down",
                "horizon_sessions": 5,
                "mechanism": "跟踪基金按公告调整指数成分",
                "invalidation": "本次调整撤回",
            }],
        }
        policy["event_records"] = [record]
        supplement = self.hypothetical_recent_index(cutoff, [self.mstr])
        read_text = Path.read_text
        with (
            patch.object(Path, "read_text", new=lambda path, *args, **kwargs: (
                json.dumps(policy) if path == policy_path else read_text(path, *args, **kwargs)
            )),
            patch.object(engine, "_read_cas_latest", side_effect=lambda folder: (
                supplement if folder.parent.name == "edition_disclosures" else self.read_cas_latest(folder)
            )),
        ):
            timely = engine.build_us_active_causal_state(ROOT)
            record["received_at"] = (cutoff + timedelta(seconds=1)).isoformat()
            late = engine.build_us_active_causal_state(ROOT)

        def matching(state):
            return [shock for shock in state["stock_direct_shocks"].get("MSTR", ())
                    if shock["source_id"] == record["event_id"]]

        self.assertTrue(any(shock["intensity"] > 0 and shock["vol_only"] and shock["haircut_pct"] == 0
                            for shock in matching(timely)))
        self.assertFalse(matching(late))
        self.assertEqual(timely["disclosure_pending_review"], late["disclosure_pending_review"])

    def test_dilution_424b5_never_noise_and_sec_cas_preserves_disclosure_boundary(self):
        from scripts.providers import us_fundamentals

        atm = us_fundamentals.classify_sec_form("Form 424B5 mstr-atm.htm")
        self.assertEqual(atm["tier"], "tier1_dilution_watch")
        self.assertFalse(atm["is_noise"])
        self.assertTrue(atm["dilution_watch"])
        note = us_fundamentals.classify_sec_form("424B2 jpm-structured-note.htm")
        self.assertEqual(note["tier"], "noise_filtered")
        self.assertTrue(note["is_noise"])

    def test_companyfacts_cas_mixed_timezone_sort_pit_cutoff_and_cst_normalization(self):
        from tempfile import TemporaryDirectory
        from scripts.gir_core import http_transport
        from scripts.providers import http, us_fundamentals

        with TemporaryDirectory() as tmp:
            cas_dir = Path(tmp) / "accession_cas"
            cas = http_transport.AccessionCAS(cas_dir)
            # Record A: 2026-12-06T09:00:00+08:00 == 2026-12-06T01:00:00Z (OLDER instant, lexicographically larger!)
            cas.put_json(
                "sec:0000320193:cf-0000320193-26-000001",
                {"entityName": "Older CST Record", "facts": {}},
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
                received_at_cst="2026-12-06T09:00:00+08:00",
            )
            # Record B: 2026-12-06T05:00:00+00:00 == 2026-12-06T13:00:00+08:00 (4 hours NEWER!)
            cas.put_json(
                "sec:0000320193:cf-0000320193-26-000002",
                {"entityName": "Newer UTC Record", "facts": {}},
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
                received_at_cst="2026-12-06T05:00:00+00:00",
            )

            # Without as_of: must pick Record B (05:00Z > 09:00+08:00)
            payload_latest, rec_latest = us_fundamentals.load_sec_companyfacts_from_cas(320193, cas_root=cas_dir)
            self.assertEqual(payload_latest["entityName"], "Newer UTC Record")
            self.assertEqual(rec_latest.accession_key, "sec:0000320193:cf-0000320193-26-000002")

            # With as_of=2026-12-06T10:00:00+08:00 (= 02:00Z): must exclude Record B and return Record A
            payload_pit, rec_pit = us_fundamentals.load_sec_companyfacts_from_cas(
                320193, cas_root=cas_dir, as_of="2026-12-06T10:00:00+08:00"
            )
            self.assertEqual(payload_pit["entityName"], "Older CST Record")
            self.assertEqual(rec_pit.accession_key, "sec:0000320193:cf-0000320193-26-000001")

            # With as_of before both: must return (None, None)
            payload_none, rec_none = us_fundamentals.load_sec_companyfacts_from_cas(
                320193, cas_root=cas_dir, as_of="2026-12-06T00:30:00+00:00"
            )
            self.assertIsNone(payload_none)
            self.assertIsNone(rec_none)

            # fetch_sec_companyfacts_live normalizes UTC receipt timestamp to CST (+08:00) in CAS
            live_cf = {"entityName": "Normalized CST Corp", "facts": {}}
            utc_receipt = http.FetchReceipt(
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json",
                received_at="2026-12-06T05:00:00+00:00",
                source_sha256="c" * 64,
                byte_length=64,
            )
            with patch.object(us_fundamentals.http, "fetch_json", return_value=(live_cf, utc_receipt)):
                res = us_fundamentals.fetch_sec_companyfacts_live(789019, cas_root=cas_dir)
            stored_rec = cas.require(res["accession_key"])
            self.assertEqual(stored_rec.received_at_cst, "2026-12-06T13:00:00+08:00")

        # load_us_fundamentals_offline() fail-softly checks accession_cas with as_of=known_at
        baseline = us_fundamentals.load_us_fundamentals_offline(ROOT)
        self.assertEqual(baseline["count"], 80)
        self.assertIn("AAPL", baseline["records"])


if __name__ == "__main__":
    unittest.main()

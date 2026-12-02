from datetime import date, datetime, timezone
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

from scripts import edition_data_bundle as bundle, fetch_kline_data as kline, freeze_research_inputs as frozen
from scripts import gc_state_inputs as gc, market_risk_cards, quote_sessions
from scripts.gir_core.cas import write_cas_json
from scripts.gir_core.observations import available_by, prior_session_close
from tests.test_codex_handoff_and_fx_proof import SAMPLE_ECB_XML


class ObservationProvenanceTests(unittest.TestCase):
    def test_trading_day_reference_survives_new_bar_and_detects_holes(self):
        bars = [[day, 1, 1, 1, value, 0] for day, value in [
            ("2026-11-27", 159.55), ("2026-11-30", 159.59), ("2026-12-01", 160.81), ("2026-12-02", 161.33)]]
        for subset in (bars, bars[:-1]):
            self.assertEqual(prior_session_close(subset, "2026-12-02"), ("2026-11-27", 159.55))
        self.assertIsNone(prior_session_close([bars[0], *bars[2:]], "2026-12-02"))
        self.assertIsNone(prior_session_close(bars, "2026-12-05"))
        self.assertFalse(available_by("2026-12-02T15:00:00+08:00", published_at="2026-12-02"))
        self.assertFalse(available_by("2026-12-02T15:00:00+08:00", published_at="2026-12-02T14:00:00+08:00",
                                      received_at="2026-12-02T16:00:00+08:00"))

    def test_ecb_gap_staleness_and_verified_target_holiday(self):
        cutoff = "2026-12-02T13:18:00+08:00"
        with self.assertRaisesRegex(ValueError, "latest expected"):
            bundle.parse_ecb_usdjpy_3d_evidence(SAMPLE_ECB_XML, "2026-12-09T13:18:00+08:00")
        with self.assertRaisesRegex(ValueError, "intervening"):
            bundle.parse_ecb_usdjpy_3d_evidence(SAMPLE_ECB_XML.replace(b'2026-11-30', b'2026-11-25'), cutoff)
        with self.assertRaisesRegex(ValueError, "acquisition"):
            bundle.parse_ecb_usdjpy_3d_evidence(SAMPLE_ECB_XML, cutoff, received_at="2026-10-01T12:00:00Z")
        raw = SAMPLE_ECB_XML
        for a, b in zip(("12-01", "11-30", "11-27", "11-26"), ("04-07", "04-02", "04-01", "03-31")):
            raw = raw.replace(("2026-" + a).encode(), ("2026-" + b).encode())
        stamp = "2026-04-07T17:00:00+02:00"
        result = bundle.parse_ecb_usdjpy_3d_evidence(raw, stamp, received_at=stamp)
        self.assertEqual(result["usdjpy_3d_evidence"]["closed_dates"], ["2026-04-03", "2026-04-06"])
        self.assertIsNotNone(market_risk_cards._fx_three_day_change(result, stamp)[0])
        result["usdjpy_3d_evidence"]["closed_dates"].append("2026-04-01")
        self.assertIsNone(market_risk_cards._fx_three_day_change(result, stamp)[0])

    def test_exchange_sessions_and_special_session(self):
        for day, clock, allowed in [("2026-12-02", "03:00", False), ("2026-12-02", "09:01", True),
                                    ("2026-12-02", "12:00", False), ("2026-12-02", "12:31", True),
                                    ("2026-12-02", "19:30", False), ("2026-11-23", "10:00", False),
                                    ("2026-12-31", "10:00", False), ("2026-12-05", "10:00", False)]:
            row = {"as_of": f"{day} {clock} JST", "quote_status": "盘中", "observation_date": day}
            self.assertEqual(quote_sessions.snapshot_quote_timing(row, "jp-stock", day + "T23:00:00+08:00", [])[2] is None, allowed)
        day_filter = quote_sessions.cash_bar_day_filter()
        self.assertTrue(day_filter("in-stock", "2026-11-08"))
        self.assertFalse(day_filter("uk-stock", "2026-05-25"))
        self.assertFalse(day_filter("fr-stock", "2026-12-25"))

    def test_gc_paths_for_mixed_compression_and_bad_objects(self):
        for parent_gz in (False, True):
            for child_gz in (False, True):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    folder = root / gc.PURE_CAS_DIRS[0]
                    folder.mkdir(parents=True)
                    def put(payload, compressed):
                        sha, path, raw = write_cas_json(folder, payload, compress=compressed)
                        path.write_bytes(raw)
                        return sha, path
                    child, leaf = put({"leaf": True}, child_gz)
                    parent, _ = put({"child": child}, parent_gz)
                    _, orphan = put({"orphan": True}, False)
                    (root / "register.jsonl").write_text(json.dumps({"root": parent}) + "\n")
                    plan = gc.build_gc_plan(root)
                    self.assertEqual([o.path for o in plan.orphans], [orphan.resolve()])
                    self.assertEqual(plan.retention_paths[child][0], "register.jsonl")
                    leaf.write_bytes(b"corrupt")
                    with self.assertRaises((ValueError, gzip.BadGzipFile)):
                        gc.apply_gc_plan(root)
                    self.assertTrue(orphan.exists())

    def test_treasury_fallback_with_transport_and_schema_receipts(self):
        xml = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><content><properties>'
               '<NEW_DATE>2026-12-01T00:00:00</NEW_DATE><BC_10YEAR>4.8</BC_10YEAR>'
               '</properties></content></entry></feed>')
        for response, expected in ((HTTPError("test", 404, "", {}, None), "http_error"),
                                   ("", "empty_response"), ("Date,NewName\n12/01/2026,4.8", "schema_mismatch"),
                                   ("Date,10 Yr\n", "no_observations")):
            with self.subTest(status=expected):
                def fetch(url):
                    if "/pages/xml" in url:
                        return xml
                    if isinstance(response, BaseException):
                        raise response
                    return response
                http = Mock()
                http.request_text.side_effect = fetch
                collector = kline.KlineFetcher(http, Mock(), ref_year=2026)
                spec = next(s for s in kline.build_core_specs() if s.id == "rate_US10Y")
                bars, source, _ = collector.fetch_instrument(spec)
                receipts = collector.treasury_attempts[spec.id]
                self.assertEqual((bars[-1][4], source), (4.8, "us_treasury_xml"))
                self.assertEqual([r["status"] for r in receipts[:2]], [expected, "ok"])
                self.assertEqual(receipts[1]["parsed_rows"], 1)
                self.assertIn("completed_at", receipts[1])

    def test_model_replay_selects_versions_without_using_future_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def capture(hour, edition):
                for name in frozen.MODEL_REQUIRED:
                    path = root / frozen.MODEL_FILES[name]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(frozen.encoded({"edition_id": edition, "as_of_cst": f"2026-12-02T{hour:02d}:00:00Z", "value": hour}))
                now = datetime(2026, 12, 2, hour, 1, tzinfo=timezone.utc)
                for path, content in frozen._model_version(root, now):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
            capture(1, "2026-12-02_0730")
            before = frozen.replay_inputs(root, "2026-12-02T04:00:00Z")
            capture(6, "2026-12-02_1130")
            self.assertEqual(before, frozen.replay_inputs(root, "2026-12-02T04:00:00Z"))
            self.assertIsNone(frozen.replay_inputs(root, "2026-12-02T01:00:00Z"))
            self.assertEqual(frozen.replay_inputs(root, "2026-12-02T07:00:00Z")["inputs"]["market_state"]["value"], 6)
            self.assertFalse(frozen._model_input_visible("core_klines", {"series": {
                "idx_SPX": {"group":"us_index","bars":[["2026-12-20", 1, 1, 1, 1, 0]]}}},
                datetime(2026, 12, 2, 4, tzinfo=timezone.utc)))

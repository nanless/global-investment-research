from datetime import date, datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

from scripts import edition_data_bundle as bundle, fetch_kline_data as kline, freeze_research_inputs as frozen
from scripts import gc_state_inputs as gc, market_accuracy_audit as market_audit, market_risk_cards, quote_sessions
from scripts.gir_core.cas import write_cas_json
from scripts.gir_core.observations import available_by, prior_session_close
from scripts.providers import hk_cash_calendar, us_cash_calendar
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
                self.assertIn("/daily-treasury-rate-archives/par-yield-curve-rates-2026.csv", receipts[0]["url"])
                self.assertEqual([r["status"] for r in receipts[:3]], [expected, expected, "ok"])
                self.assertEqual(receipts[2]["parsed_rows"], 1)
                self.assertIn("completed_at", receipts[2])

    @staticmethod
    def copy_frozen_edition(root, edition):
        repository = Path(__file__).resolve().parents[1]
        relative = frozen.manifest_path(edition)
        raw = (repository / relative).read_bytes()
        manifest = json.loads(raw)
        files = frozen.verify_evidence(
            edition, manifest["as_of_cst"],
            {"path": relative.as_posix(), "sha256": frozen.digest(raw)},
            lambda path: (repository / path).read_bytes(),
        )
        for path in files:
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((repository / path).read_bytes())
        return manifest

    @staticmethod
    def write_edited_archive_fixture(root, manifest, snapshot):
        group = manifest["groups"]["market_observations"]
        raw = frozen.encoded(snapshot)
        group.update(sha256=frozen.digest(raw), economic_cutoff=snapshot["as_of_cst"],
                     captured_at=snapshot["retrieved_at"])
        for payload in (raw, frozen.encoded(manifest)):
            dest = root / frozen.object_path(frozen.digest(payload))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
        (root / frozen.manifest_path(manifest["edition_id"])).write_bytes(frozen.encoded(manifest))

    def test_hong_kong_archive_replay_ignores_future_frozen_and_current_state(self):
        cutoff = datetime.fromisoformat("2026-12-02T14:45:00+08:00")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            midday = self.copy_frozen_edition(root, "2026-12-02_1130")
            with self.assertRaisesRegex(ValueError, "没有已封存"):
                market_audit.replay_frozen_hk(root, datetime.fromisoformat("2026-12-02T14:40:00+08:00"))
            old = market_audit.replay_frozen_hk(root, cutoff)
            self.assertEqual(old["frozen_evidence"]["edition_id"], midday["edition_id"])
            self.assertEqual(old["market_observation_date"], "2026-12-01")
            self.assertEqual(old["benchmark"]["code"], "00011.00")
            self.assertEqual(old["benchmark_sessions_checked"], 406)
            self.assertEqual([r["year"] for r in old["calendar_evidence"]], [2025, 2026])
            self.assertEqual(len(old["rows"]), 78)
            self.assertEqual(len({row["code"] for row in old["rows"]}), 14)
            self.assertEqual(
                {row["target"] for row in old["rows"] if row["group"] == "broad_sector"},
                {"absolute", "excess"},
            )
            self.copy_frozen_edition(root, "2026-12-02_1800")
            # Neither a later sealed edition nor mutable latest state is the older edition's price source.
            (root / frozen.MARKET_STATE).write_text('{"as_of_cst": "2030-01-01T18:00:00+08:00"}')
            (root / market_audit.observations.OBSERVATIONS).write_text('{"future": true}')
            self.assertEqual(old, market_audit.replay_frozen_hk(root, cutoff))
            newest = market_audit.replay_frozen_hk(root, datetime.fromisoformat("2026-12-02T19:10:00+08:00"))
            self.assertEqual(newest["market_observation_date"], "2026-12-02")
            self.assertNotEqual(old["inputs_sha256"], newest["inputs_sha256"])
            # Even with a different version available, selected historical input corruption fails closed.
            selected = root / frozen.object_path(midday["groups"]["market_observations"]["sha256"])
            selected.write_text("{}")
            with self.assertRaisesRegex(ValueError, "摘要不匹配"):
                market_audit.replay_frozen_hk(root, cutoff)
            selected.unlink()
            with self.assertRaises(FileNotFoundError):
                market_audit.replay_frozen_hk(root, cutoff)

    def test_hong_kong_archive_replay_rejects_same_day_bar_before_auction_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            edition = "2026-12-02_1800"
            manifest = self.copy_frozen_edition(root, edition)
            group = manifest["groups"]["market_observations"]
            snapshot = json.loads((root / frozen.object_path(group["sha256"])).read_bytes())
            # An internally consistent forged vintage still cannot make a 16:00 bar the final HK close.
            snapshot["as_of_cst"] = "2026-12-02T16:00:00+08:00"
            snapshot["retrieved_at"] = "2026-12-02T16:04:00+08:00"
            manifest["as_of_cst"] = "2026-12-02T16:05:00+08:00"
            manifest["frozen_at"] = "2026-12-02T16:06:00+08:00"
            for key in set(manifest["groups"]) - {"market_observations"}:
                manifest["groups"][key] = frozen.missing("此夹具只核对市场原件")
            self.write_edited_archive_fixture(root, manifest, snapshot)
            with self.assertRaisesRegex(ValueError, "未到港股终盘或无交易"):
                market_audit.replay_frozen_hk(root, datetime.fromisoformat(manifest["frozen_at"]))

    def test_hong_kong_archive_replay_rejects_code_source_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.copy_frozen_edition(root, "2026-12-02_1130")
            group = manifest["groups"]["market_observations"]
            snapshot = json.loads((root / frozen.object_path(group["sha256"])).read_bytes())
            snapshot["moving_averages"]["hstech_200d"]["source_url"] = snapshot["moving_averages"]["hsi_200d"]["source_url"]
            self.write_edited_archive_fixture(root, manifest, snapshot)
            with self.assertRaisesRegex(ValueError, "02083.00: source requested a different series"):
                market_audit.replay_frozen_hk(root, datetime.fromisoformat(manifest["frozen_at"]))

    def test_hong_kong_cash_calendar_distinguishes_half_day_close_and_public_holidays(self):
        first, last = "2025-12-24", "2025-12-26"
        earlier, _ = hk_cash_calendar.completed_sessions(first, last, "2025-12-24T12:09:59+08:00")
        ready, _ = hk_cash_calendar.completed_sessions(first, last, "2025-12-26T18:00:00+08:00")
        self.assertEqual(earlier, [])
        self.assertEqual(ready, [first])
        holidays, _ = hk_cash_calendar.completed_sessions("2026-04-02", "2026-04-08", "2026-04-08T17:00:00+08:00")
        self.assertEqual(holidays, ["2026-04-02", "2026-04-08"])

    def test_hong_kong_archive_replay_rejects_missing_benchmark_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.copy_frozen_edition(root, "2026-12-02_1130")
            group = manifest["groups"]["market_observations"]
            snapshot = json.loads((root / frozen.object_path(group["sha256"])).read_bytes())
            market = snapshot["markets"]["hk_stock"]
            prices = market["benchmark"]["series"]
            missing = prices[100][0]
            market["benchmark"]["series"] = [row for row in prices if row[0] != missing]
            snapshot["markets"]["hk_stock"] = market_audit.observations.summarize_market(
                "hk_stock", market["benchmark"], market["sectors"], market["expected_date"]
            )
            self.write_edited_archive_fixture(root, manifest, snapshot)
            with self.assertRaisesRegex(ValueError, f"基准缺少日历内收盘 {missing}"):
                market_audit.replay_frozen_hk(root, datetime.fromisoformat(manifest["frozen_at"]))

    def test_us_archive_replay_preserves_separate_fund_and_index_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            morning = self.copy_frozen_edition(root, "2026-12-02_0730")
            noon = self.copy_frozen_edition(root, "2026-12-02_1130")
            cutoff = datetime.fromisoformat(noon["frozen_at"])
            tick = timedelta(microseconds=1)
            older = market_audit.replay_frozen_us(root, cutoff - tick)
            self.assertEqual(older["frozen_evidence"]["edition_id"], morning["edition_id"])
            self.assertEqual(older["index_observation_date"], "2026-11-30")
            result = market_audit.replay_frozen_us(root, cutoff)
            self.assertEqual(result["frozen_evidence"]["edition_id"], noon["edition_id"])
            self.assertEqual((result["nav_observation_date"], result["index_observation_date"]),
                             ("2026-11-30", "2026-12-01"))
            self.assertEqual((result["benchmark_sessions_checked"], result["index_sessions_checked"]), (412, 311))
            self.assertEqual(result["benchmark"]["code"], "SPY")
            index_rows = [row for row in result["rows"] if row["group"] == "market_index"]
            sector_rows = [row for row in result["rows"] if row["group"] == "broad_sector"]
            self.assertEqual((len(index_rows), len(sector_rows)), (3, 66))
            self.assertEqual({(row["code"], row["target"], row["last_price"], row["benchmark_name"])
                              for row in index_rows}, {("SPX", "absolute", "2026-12-01", None)})
            self.assertEqual({row["code"] for row in sector_rows}, set(market_audit.observations.SECTORS["us_stock"]))
            self.assertEqual({row["last_price"] for row in sector_rows}, {"2026-11-30"})
            evening = self.copy_frozen_edition(root, "2026-12-02_1800")
            (root / frozen.MARKET_STATE).write_text('{"as_of_cst": "2030-01-01T18:00:00+08:00"}')
            (root / market_audit.observations.OBSERVATIONS).write_text('{"future": true}')
            self.assertEqual(result, market_audit.replay_frozen_us(root, cutoff))
            boundary = datetime.fromisoformat(evening["frozen_at"])
            self.assertEqual(market_audit.replay_frozen_us(root, boundary - tick)["inputs_sha256"],
                             result["inputs_sha256"])
            newest = market_audit.replay_frozen_us(root, boundary)
            self.assertEqual(newest["frozen_evidence"]["edition_id"], evening["edition_id"])
            self.assertEqual(newest["nav_observation_date"], "2026-12-01")
            picked = root / frozen.object_path(noon["groups"]["market_observations"]["sha256"])
            picked.write_text("{}")
            with self.assertRaisesRegex(ValueError, "摘要不匹配"):
                market_audit.replay_frozen_us(root, cutoff)

    def test_us_cash_calendar_exact_early_close_and_mourning_day(self):
        for day, earlier, exact in (
            ("2026-11-27", "2026-11-28T01:59:59.999999+08:00", "2026-11-28T02:00:00+08:00"),
            ("2026-12-01", "2026-12-02T04:59:59.999999+08:00", "2026-12-02T05:00:00+08:00"),
            ("2025-07-03", "2025-07-03T16:59:59.999999Z", "2025-07-03T17:00:00Z"),
        ):
            with self.subTest(day=day):
                self.assertEqual(us_cash_calendar.completed_sessions(day, day, earlier)[0], [])
                self.assertEqual(us_cash_calendar.completed_sessions(day, day, exact)[0], [day])
        days, notices = us_cash_calendar.completed_sessions("2025-01-08", "2025-01-10", "2025-01-10T22:00:00Z")
        self.assertEqual(days, ["2025-01-08", "2025-01-10"])
        self.assertEqual([notice["published_date"] for notice in notices], ["2024-11-08", "2024-12-30"])

    def test_us_archive_replay_rejects_preclose_spx_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.copy_frozen_edition(root, "2026-12-02_1130")
            group = manifest["groups"]["market_observations"]
            snapshot = json.loads((root / frozen.object_path(group["sha256"])).read_bytes())
            premature = "2026-12-02T04:59:59.999999+08:00"
            snapshot.update(as_of_cst=premature, retrieved_at=premature)
            manifest.update(as_of_cst=premature, frozen_at=premature)
            for key in set(manifest["groups"]) - {"market_observations"}:
                manifest["groups"][key] = frozen.missing("此夹具只核对市场原件")
            self.write_edited_archive_fixture(root, manifest, snapshot)
            with self.assertRaisesRegex(ValueError, "SPX 2026-12-01 未到美股现金收盘"):
                market_audit.replay_frozen_us(root, datetime.fromisoformat(premature))

    def test_us_archive_replay_validates_nav_identity_calendar_and_split(self):
        for variant, message in (
            ("identity", "XLB: unexpected closing source URL"),
            ("missing_day", "XLB 缺少已知交易日 2025-10-01"),
            ("split", "份额拆分口径与发行商公告不符"),
        ):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest = self.copy_frozen_edition(root, "2026-12-02_1130")
                group = manifest["groups"]["market_observations"]
                snapshot = json.loads((root / frozen.object_path(group["sha256"])).read_bytes())
                market = snapshot["markets"]["us_stock"]
                fund = next(row for row in market["sectors"] if row["code"] == "XLB")
                if variant == "identity":
                    fund["source_url"] = market["benchmark"]["source_url"]
                elif variant == "missing_day":
                    fund["series"] = [row for row in fund["series"] if row[0] != "2025-10-01"]
                else:
                    snapshot["split_actions"]["by_symbol"]["SPY"] = {"2025-12-05": 2}
                snapshot["markets"]["us_stock"] = market_audit.observations.summarize_market(
                    "us_stock", market["benchmark"], market["sectors"], market["expected_date"]
                )
                self.write_edited_archive_fixture(root, manifest, snapshot)
                with self.assertRaisesRegex(ValueError, message):
                    market_audit.replay_frozen_us(root, datetime.fromisoformat(manifest["frozen_at"]))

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
            old_sha = before["source_sha256"]["market_state"]
            old_path = frozen._model_object_path(root, old_sha)
            self.assertTrue(old_path.name.endswith(".json.gz"))
            legacy = root / frozen.object_path(old_sha)
            legacy.write_bytes(gzip.decompress(old_path.read_bytes()))
            old_path.unlink()
            capture(6, "2026-12-02_1130")
            self.assertEqual(before, frozen.replay_inputs(root, "2026-12-02T04:00:00Z"))
            self.assertIsNone(frozen.replay_inputs(root, "2026-12-02T01:00:00Z"))
            latest = frozen.replay_inputs(root, "2026-12-02T07:00:00Z")
            self.assertEqual(latest["inputs"]["market_state"]["value"], 6)
            latest_object = frozen._model_object_path(root, latest["source_sha256"]["market_state"])
            latest_object.write_bytes(gzip.compress(b'{"value":7}', mtime=0))
            with self.assertRaisesRegex(ValueError, "CAS SHA-256 mismatch"):
                frozen.replay_inputs(root, "2026-12-02T07:00:00Z")
            self.assertFalse(frozen._model_input_visible("core_klines", {"series": {
                "idx_SPX": {"group":"us_index","bars":[["2026-12-20", 1, 1, 1, 1, 0]]}}},
                datetime(2026, 12, 2, 4, tzinfo=timezone.utc)))

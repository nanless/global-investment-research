from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import freeze_research_inputs as fr, review_evidence


class TestClock(datetime):
    @classmethod
    def now(cls, tz=None):
        fixed = datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)
        return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)


class FrozenInputsTests(unittest.TestCase):
    edition = "2026-12-01_1800"
    cutoff = "2026-12-01T18:00:00+08:00"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write(fr.MARKET_STATE, {"edition_id": self.edition, "as_of_cst": self.cutoff})
        clock = patch.object(fr, "datetime", TestClock)
        clock.start()
        self.addCleanup(clock.stop)

    def write(self, path, obj):
        destination = self.root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(fr.encoded(obj))

    def data(self, group):
        return json.loads((self.root / fr.object_path(group["sha256"])).read_bytes())

    def test_projection_filters_economic_date_late_revisions_and_announced_future_schedules(self):
        before, after = "2026-12-01T14:00:00+08:00", "2026-12-01T18:01:00+08:00"
        self.write(fr.a_share_industries.FILE, {
            "schema_version": 1, "industries": {}, "fields": [], "source_url": "https://example.com",
            "vintages": [{"retrieved_at": before, "days": {"2026-11-30": 1, "2026-12-02": 2},
                          "exchange_sessions": ["2026-11-30", "2026-12-02"]},
                         {"retrieved_at": after, "days": {"2026-11-30": 3}}]})
        self.write(fr.company_event_research.EVENTS, {"records": {
            "schedule": [{"available_at": before, "scheduled_for": "2026-12-20", "reference_date": "2026-12-20"}],
            "unreleased": [{"available_at": before, "reference_date": "2026-12-02"}],
            "late": [{"available_at": after, "reference_date": "2026-11-30"}],
            "revised": [{"available_at": before, "reference_date": "2026-11-28", "detail": "原值"},
                        {"available_at": after, "reference_date": "2026-11-28", "detail": "修订"}]}})
        self.write(fr.company_event_research.COMPANIES, {"records": {
            "known": [{"available_at": before, "exposures": [], "active": True}],
            "future": [{"available_at": before, "exposures": [{"period_end":"2026-12-31"}], "active": True}]}})
        groups = fr.run(self.root, self.edition, "freeze")["groups"]
        self.assertEqual(self.data(groups["a_share_industries"])["vintages"],
                         [{"retrieved_at": before, "days": {"2026-11-30": 1}, "exchange_sessions": ["2026-11-30"]}])
        events = self.data(groups["events"])
        self.assertEqual(set(events), {"schedule", "revised"})
        self.assertEqual(events["revised"]["detail"], "原值")
        self.assertEqual(set(self.data(groups["companies"])), {"known"})
        self.assertTrue(groups["market_observations"]["reason"])

    def test_clock_of_static_inputs_is_its_capture_not_a_filesystem_modification_time(self):
        self.write(fr.STATIC_FILES["sector_drivers"], {"industries": [{"industry": "银行"}]})
        captured = fr.capture(self.root)
        self.assertEqual(captured, fr.capture(self.root))
        groups = fr.run(self.root, self.edition, "preview")["groups"]
        self.assertEqual(groups["sector_drivers"]["status"], "missing")
        state = {"edition_id": self.edition, "as_of_cst": TestClock.now(timezone.utc).isoformat()}
        self.write(fr.MARKET_STATE, state)
        picked = fr.run(self.root, self.edition, "freeze")
        self.assertEqual(self.data(picked["groups"]["sector_drivers"])["industries"][0]["industry"], "银行")

    def test_older_and_later_market_vintages_do_not_override_latest_eligible_snapshot(self):
        # This immutable November archive has valid economic dates and a known retrieval time.
        # Moving a newer live file backwards would let future sector closes enter the fixture.
        archive = fr.ROOT / fr.market_observations.ARCHIVE / "observation-20261130T090000Z-c941fb4fdd78f8dc.json"
        template = json.loads(archive.read_bytes())
        self.write(fr.market_observations.ARCHIVE / "early.json", template)
        self.write(fr.market_observations.ARCHIVE / "after-economic.json",
                   {**template, "as_of_cst": "2026-12-01T18:02:00+08:00"})
        self.write(fr.market_observations.OBSERVATIONS,
                   {**template, "retrieved_at": "2026-12-01T18:05:00+08:00"})
        row = fr.run(self.root, self.edition, "freeze")["groups"]["market_observations"]
        self.assertEqual(self.data(row), template)

    def test_signed_historical_state_and_lookahead_are_rejected_and_never_written(self):
        for edition, cutoff, msg in [
            ("2026-11-29_1800_r3", self.cutoff, "已签"),
            (self.edition, "2026-12-02T18:00:00+08:00", "截点尚未到达"),
        ]:
            self.write(fr.MARKET_STATE, {"edition_id": edition, "as_of_cst": cutoff})
            original = (self.root / fr.MARKET_STATE).read_bytes()
            with self.assertRaisesRegex(ValueError, msg):
                fr.run(self.root, edition, "freeze")
            self.assertEqual((self.root / fr.MARKET_STATE).read_bytes(), original)
            self.assertFalse((self.root / fr.manifest_path(edition)).exists())

    def test_future_edition_already_signed_without_supplement_keeps_its_original_bytes(self):
        self.write(fr.STATE / "rsi_metrics.json", {"runs": [
            {"run_id": self.edition, "review_closure": {"candidate_sha256": "a" * 64}}]})
        original = (self.root / fr.MARKET_STATE).read_bytes()
        with self.assertRaisesRegex(ValueError, "盲审签收"):
            fr.run(self.root, self.edition, "freeze")
        self.assertEqual(original, (self.root / fr.MARKET_STATE).read_bytes())
        self.assertNotIn("frozen_at", fr.run(self.root, self.edition, "preview"))

    def test_new_forecast_capture_uses_the_same_verified_snapshot_after_live_core_rolls(self):
        engine = fr.forecast_research
        saved = json.loads((fr.ROOT / engine.SUMMARY).read_bytes())
        history = engine.study_snapshot_path(saved)
        for rel in [engine.SUMMARY, engine.LEDGER, history, fr.STATIC_FILES["sector_drivers"]]:
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((fr.ROOT / rel).read_bytes())
        for live in (engine.CORE, engine.OBS, engine.cross_market.INPUT):
            self.write(live, {"rolled_after_study": True})
        self.assertEqual(engine.verify_saved_summary(self.root), saved)
        study_now = max(
            TestClock.now(timezone.utc),
            datetime.fromisoformat(saved["as_of"]).astimezone(timezone.utc) + timedelta(minutes=5),
        )
        class StudyClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return study_now.astimezone(tz) if tz else study_now.replace(tzinfo=None)
        with patch.object(fr, "datetime", StudyClock):
            receipt = fr.read_json(fr.capture(self.root))
            group = receipt["groups"]["forecast_study"]
            self.assertEqual(group["status"], "available")
            self.assertEqual(set(group["dependencies"]), {str(history), str(engine.LEDGER)})
            self.assertEqual(group["dependencies"][str(history)], saved["walk_forward_snapshot_sha256"])
            catalog = receipt["groups"]["sector_drivers"]
            self.assertEqual(catalog["factor_families"], len(self.data(catalog)["factor_families"]))
            for rel, value in group["dependencies"].items():
                self.assertEqual((self.root / fr.object_path(value)).read_bytes(), (self.root / rel).read_bytes())
            with (self.root / history).open("ab") as stream:
                stream.write(b" ")
            with self.assertRaisesRegex(ValueError, "保留原始记录"):
                fr.capture(self.root)
            self.assertEqual(len(list((self.root / fr.FOLDER / "captures").glob("*.json"))), 1)
        class LaterClock(StudyClock):
            @classmethod
            def now(cls, tz=None):
                return super().now(tz) + timedelta(seconds=1)

        with patch.object(fr, "datetime", LaterClock):
            damaged = fr.read_json(fr.capture(self.root))
        self.assertEqual(damaged["groups"]["forecast_study"]["status"], "missing")
        self.assertIn("校验和", damaged["groups"]["forecast_study"]["reason"])

    def test_trimmed_snapshot_rejects_us_trade_dates_that_are_still_in_the_future_locally(self):
        report = {"as_of": "2026-12-01T05:00:00+08:00", "walk_forward_cutoff_date": "2026-11-29"}
        bars = [["2026-12-01", 1, 1, 1, 1]]
        inputs = {"cross_market": {"retrieved_at": "2026-11-30T00:00:00+08:00", "end": "2026-11-30",
                                   "series": {}}, "industry": {"markets": {}},
                  "core": {"series": {"idx_SPX": {"bars": bars}}}}
        self.assertFalse(fr.trimmed_study_available(report, inputs, []))
        bars[0][0] = "2026-11-30"
        self.assertTrue(fr.trimmed_study_available(report, inputs, []))

    def test_study_with_raw_inputs_that_arrived_after_its_own_claimed_cutoff_is_rejected(self):
        data = {"generated_at_cst": "2026-12-01T08:00:00+08:00"}
        market = {"as_of_cst": self.cutoff, "retrieved_at": self.cutoff}
        cross = {"retrieved_at": self.cutoff, "end": "2026-12-01"}
        raw = [fr.encoded(data), fr.encoded(market), fr.encoded(cross), b""]
        refs = {str(p): fr.digest(b) for p,b in zip(fr.STUDY_FILES[:-1], raw)}
        obj = {"walk_forward_input_sha256": refs, "ledger_sha256": fr.digest(b""), "as_of": self.cutoff,
               "walk_forward_cutoff_date": "2026-11-30"}
        self.assertTrue(fr.study_available(obj, {fr.digest(b): b for b in raw}))
        obj["as_of"] = "2026-12-01T16:00:00+08:00"
        self.assertFalse(fr.study_available(obj, {fr.digest(b): b for b in raw}))

    def test_immutable_manifest_is_concurrent_idempotent_and_detects_corruption(self):
        self.write(fr.company_event_research.EVENTS,
                   {"records":{"event":[{"available_at": self.cutoff, "detail": "原文"}]}})
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda _: fr.run(self.root, self.edition, "freeze"), range(2)))
        self.assertEqual(receipts[0], receipts[1])
        self.write(fr.company_event_research.EVENTS, {"records": {}})
        self.assertEqual(receipts[0], fr.run(self.root, self.edition, "freeze"))
        self.assertEqual(receipts[0], fr.run(self.root, self.edition, "verify"))
        self.write(fr.object_path(receipts[0]["groups"]["events"]["sha256"]), {"tampered": True})
        with self.assertRaisesRegex(ValueError, "摘要"):
            fr.run(self.root, self.edition, "freeze")

    def test_legacy_review_binds_the_frozen_bytes_only_when_the_author_opts_in(self):
        self.edition = "2026-11-30_1130"
        self.cutoff = "2026-11-30T11:30:00+08:00"
        gold_path = f"gold/daily/{self.edition}_晚报_黄金深度研报.md"
        equity = {key: {"latest_daily": f"daily/{self.edition}_{key}.md"} for key in review_evidence.MARKETS}
        state = {"edition_id": self.edition, "as_of_cst": self.cutoff, "markets": equity}
        self.write(fr.MARKET_STATE, state)
        names = [gold_path, *["equity/" + item["latest_daily"] for item in equity.values()]]
        for path in (*review_evidence.FIXED_PATHS, *names):
            self.write(path, {})
        self.write(review_evidence.POLICY_CALENDAR_PATH, {"policy_briefs": [], "events": []})
        self.write(fr.company_event_research.EVENTS, {"records":{"a":[{"available_at": self.cutoff, "title":"初值"}]}})
        read = lambda rel: (self.root / rel).read_bytes()
        old = review_evidence.snapshot(self.edition, read, names)
        fr.capture(self.root)
        self.assertEqual(old, review_evidence.snapshot(self.edition, read, names))
        obj = fr.run(self.root, self.edition, "freeze")
        candidate = review_evidence.snapshot(self.edition, read, names)
        self.assertNotEqual(candidate["candidate_sha256"], old["candidate_sha256"])
        self.assertIn(fr.manifest_path(self.edition).as_posix(), candidate["files"])
        rel = fr.object_path(obj["groups"]["events"]["sha256"])
        self.assertIn(rel.as_posix(), candidate["files"])
        self.write(fr.company_event_research.EVENTS, {"records": {}})
        self.assertEqual(candidate, review_evidence.snapshot(self.edition, read, names))
        self.write(rel, {})
        with self.assertRaisesRegex(ValueError, "摘要"):
            review_evidence.snapshot(self.edition, read, names)

    def test_sector_drivers_v2_cutover_capture_and_freeze_without_split_brain(self):
        v1_doc = {
            "industries": [{"market": "a-share", "industry": "银行"}],
            "factor_families": [{"name": "估值"}],
        }
        v2_doc = {
            "schema_version": 2,
            "industries": [{"market": "a-share", "industry": "银行"}],
            "csi_industries": [{"industry": "中证金融"}],
            "factor_families": [{"name": "估值"}, {"name": "政策"}],
        }
        self.write(fr.STATIC_FILES["sector_drivers"], v1_doc)
        self.write(fr.SECTOR_DRIVERS_V2, v2_doc)
        # Step 1 collect runs at 2026-12-17T07:30:00+08:00 while market_state.json still holds 2026-12-16_0730.
        self.write(
            fr.MARKET_STATE,
            {"edition_id": "2026-12-16_0730", "as_of_cst": "2026-12-16T07:30:00+08:00"},
        )

        class CutoverMorningClock(datetime):
            @classmethod
            def now(cls, tz=None):
                fixed = datetime(2026, 12, 17, 7, 30, tzinfo=fr.CST).astimezone(timezone.utc)
                return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

        with patch.object(fr, "datetime", CutoverMorningClock):
            # Explicit pre-cutover edition still resolves v1 even after cutover wall-clock.
            self.assertEqual(
                fr._sector_drivers_relative_path(self.root, edition_id="2026-12-16_0730"),
                fr.STATIC_FILES["sector_drivers"],
            )
            self.assertEqual(
                fr._sector_drivers_relative_path(self.root, edition_id="2026-12-17_0730"),
                fr.SECTOR_DRIVERS_V2,
            )
            # Bare capture() without --edition uses now_cst >= 2026-12-17T00:00:00+08:00 and captures v2.
            captured_path = fr.capture(self.root)
            captured_receipt = fr.read_json(captured_path)
            sec_group = captured_receipt["groups"]["sector_drivers"]
            self.assertEqual(sec_group["status"], "available")
            self.assertEqual(sec_group["count"], 2)
            self.assertEqual(sec_group["factor_families"], 2)
            self.assertEqual(self.data(sec_group), v2_doc)

            # Step 4 updates market_state.json to 2026-12-17_0730, then freeze() freezes v2 cleanly.
            self.write(
                fr.MARKET_STATE,
                {"edition_id": "2026-12-17_0730", "as_of_cst": "2026-12-17T07:30:00+08:00"},
            )
            frozen = fr.run(self.root, "2026-12-17_0730", "freeze")
            frozen_sec = frozen["groups"]["sector_drivers"]
            self.assertEqual(frozen_sec["status"], "available")
            self.assertEqual(frozen_sec["sha256"], sec_group["sha256"])
            self.assertEqual(self.data(frozen_sec), v2_doc)

        # Pre-cutover clock + pre-cutover market_state stays strictly on v1.
        pre_now = datetime(2026, 12, 16, 18, 0, tzinfo=fr.CST)
        self.write(
            fr.MARKET_STATE,
            {"edition_id": "2026-12-16_1800", "as_of_cst": "2026-12-16T18:00:00+08:00"},
        )
        self.assertEqual(
            fr._sector_drivers_relative_path(self.root, now_cst=pre_now),
            fr.STATIC_FILES["sector_drivers"],
        )


if __name__ == "__main__":
    unittest.main()

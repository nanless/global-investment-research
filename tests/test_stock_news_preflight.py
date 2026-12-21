from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from shutil import copyfile
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import equity_challenger_trials as trials, stock_news_preflight as preview
from scripts.gir_core import cas


ROOT = Path(__file__).resolve().parents[1]
MODEL = "66f2970071a9b2f2474e467f5addb7626eec4974f052458c4ea568180dd77cf5"


class PreparedNewsTest(unittest.TestCase):
    def setUp(self):
        url = "https://blogs.nvidia.com/blog/example/"
        published = "2026-12-01T18:00:22+00:00"
        received = "2026-12-02T16:09:21.332147+00:00"
        self.raw = f'''<html><head><link rel="canonical" href="{url}">
          <meta property="og:url" content="{url}"><meta property="og:site_name" content="NVIDIA Blog">
          <meta property="article:published_time" content="{published}"><meta property="og:title" content="Issuer announcement">
          </head></html>'''.encode()
        proof = sha256(self.raw).hexdigest()
        self.receipt = {"ticker": "NVDA", "source_url": url, "final_url": url, "status": 200, "source_kind": "issuer",
                        "published_at": published, "received_at": received, "requested_at": "2026-12-02T16:09:16+00:00",
                        "bytes": len(self.raw), "sha256": proof}
        self.event = {"event_id": "issuer-example", "revision": 1, "status": "confirmed", "source_kind": "issuer",
                      "headline": "新产品公开", "summary": "发行人确认上线。", "source_url": url,
                      "published_at": published, "received_at": received, "affected_markets": ["us_stock"],
                      "exposures": [{"instrument_id": "us-stock:NVDA", "direction": "up", "horizon_sessions": 5,
                                     "mechanism": "以实际采用作为假设", "invalidation": "延期时待核"}]}
        self.case = {"status": "materials_only_unregistered", "prepared_at": "2026-12-02T16:10:44+00:00",
                     "original_html_sha256": proof, "event_records": [self.event],
                     "required_close": "2026-12-02T16:00:00-05:00", "latest_issue": "2026-12-03T09:30:00-05:00"}
        self.before_close = datetime.fromisoformat("2026-12-02T20:59:59+00:00")
        self.close = self.before_close + timedelta(seconds=1)

    def archived_repo(self):
        holder = TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        repo = Path(holder.name)

        def install(rel, data):
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        raw = (ROOT / trials.DIRECTORY / "models" / (MODEL + ".json")).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), MODEL)
        model = json.loads(raw)
        stock = preview.stock_model
        inputs = model["inputs_sha256"]
        install(trials.model_path("stock"), raw)
        install(trials.MARKET_STATE, trials.encoded({"edition_id": model["edition_id"], "calendar_overrides": []}))
        install(Path(preview.POLICY), trials.encoded(
            {"edition_id": model["edition_id"], "as_of_cst": "2026-12-02T18:33:00+08:00"}))
        install(stock.old.REPORT, trials.encoded({"inputs_sha256": inputs}))
        for archive, digest in ((stock.ARCHIVE, model["supplement_sha256"]), (stock.old.ARCHIVE, inputs)):
            src = cas.cas_path(ROOT / archive, digest)
            if src is None:
                rel = archive / (digest + ".json")
                src = ROOT / rel
            else:
                rel = archive / src.name
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            copyfile(src, repo / rel)
        return repo

    def test_reject_changed_raw_issuer_timestamps_and_security(self):
        for receipt, raw in (
            (self.receipt, self.raw + b"changed"),
            ({**self.receipt, "source_url": "https://other.example/blog/example/"}, self.raw),
            ({**self.receipt, "published_at": "2026-12-01T17:00:00+00:00"}, self.raw),
            ({**self.receipt, "received_at": "2026-12-04T16:09:21+00:00"}, self.raw),
        ):
            with self.assertRaises(ValueError):
                preview.verify_source(receipt, self.case, raw, self.before_close)
        other = deepcopy(self.case)
        other["event_records"][0]["exposures"][0]["instrument_id"] = "us-stock:MSFT"
        with self.assertRaises(ValueError):
            preview.verify_source(self.receipt, other, self.raw, self.before_close)
        with self.assertRaises(ValueError):
            preview.verify_source(self.receipt, self.case, self.raw, datetime.fromisoformat("2026-12-02T15:59:59+00:00"))
        for field in ("actual", "expectation"):
            numerical = {**self.case, "event_records": [{**self.event, field: {"value": 2}}]}
            with self.assertRaises(ValueError):
                preview.verify_source(self.receipt, numerical, self.raw, self.before_close)
        conflict = {**self.event["exposures"][0], "direction": "down"}
        duplicated = {**self.case, "event_records": [{**self.event, "exposures": [*self.event["exposures"], conflict]}]}
        with self.assertRaises(ValueError):
            preview.verify_source(self.receipt, duplicated, self.raw, self.before_close)
        event, source = preview.verify_source(self.receipt, self.case, self.raw, self.before_close)
        self.assertEqual(event, self.event)
        self.assertEqual(source["raw_sha256"], self.receipt["sha256"])

    def test_actual_model_remains_on_prior_closed_day_and_formal_calendar_excludes_receipt(self):
        repo = self.archived_repo()
        document = preview.inspect(repo, self.receipt, self.case, self.raw, self.before_close)
        self.assertEqual(document["status"], "read_only_unregistered")
        self.assertTrue(document["candidate_visible"])
        self.assertTrue(document["formal_calendar_edition_aligned"])
        self.assertFalse(document["formal_calendar_has_candidate"])
        self.assertIsNone(document["surprise"])
        self.assertEqual(document["reviewed_exposure_horizons"], [5])
        self.assertEqual(document["origin"]["status"], "awaiting_origin_close")
        self.assertEqual(document["origin"]["archived_market_close"], "2026-12-01")
        self.assertEqual(document["origin"]["matched_model_horizons"], [])
        self.assertEqual(document["origin"]["strict_deadline"], "2026-12-02T20:00:00-05:00")
        after = preview.inspect(repo, self.receipt, self.case, self.raw, self.close)
        self.assertEqual(after["origin"]["status"], "awaiting_frozen_model")
        self.assertEqual(after["origin"]["matched_model_horizons"], [])
        close_of_registration = trials.old.stamp(self.case["latest_issue"]).astimezone(timezone.utc)
        expired = preview.inspect(repo, self.receipt, self.case, self.raw, close_of_registration)
        self.assertEqual(expired["origin"]["status"], "registration_window_closed")
        self.assertNotIn("forecast", document)

    def test_existing_session_supplies_matching_frozen_stock_and_benchmark(self):
        repo = self.archived_repo()
        state = json.loads((repo / trials.MARKET_STATE).read_bytes())
        older = {**self.case, "required_close": "2026-12-01T16:00:00-05:00",
                 "latest_issue": "2026-12-02T09:30:00-05:00"}
        at = datetime.fromisoformat("2026-12-02T11:00:00+00:00")
        match = preview._origin_state(repo, older, at, state, "us-stock:NVDA", [5])
        self.assertEqual(match["status"], "matched_frozen_origin")
        self.assertEqual(match["matched_model_horizons"], [5])
        missing = preview._origin_state(repo, older, at, state, "us-stock:NVDA", [])
        self.assertEqual(missing["status"], "no_directional_exposure")

    def test_outside_news_window_does_not_match_and_wrong_edition_cannot_admit(self):
        repo = self.archived_repo()
        at = datetime.fromisoformat("2026-12-02T11:00:00+00:00")
        case = {**self.case, "required_close": "2026-12-01T16:00:00-05:00",
                "latest_issue": "2026-12-02T09:30:00-05:00", "prepared_at": "2026-11-30T19:00:00+00:00"}
        earlier = "2026-11-21T16:00:22+00:00"
        received = "2026-11-30T18:45:00+00:00"
        raw = self.raw.replace(self.receipt["published_at"].encode(), earlier.encode())
        digest = sha256(raw).hexdigest()
        receipt = {**self.receipt, "published_at": earlier, "received_at": received,
                   "requested_at": "2026-11-30T18:44:00+00:00", "sha256": digest, "bytes": len(raw)}
        event = {**self.event, "published_at": earlier, "received_at": received}
        case.update(original_html_sha256=digest, event_records=[event])
        expired = preview.inspect(repo, receipt, case, raw, at)
        self.assertFalse(expired["candidate_visible"])
        self.assertEqual(expired["reviewed_exposure_horizons"], [])
        self.assertEqual(expired["origin"]["status"], "no_directional_exposure")
        self.assertEqual(expired["origin"]["matched_model_horizons"], [])

        receipt_time = trials.old.stamp(self.receipt["received_at"])
        registered = self.before_close
        policy = {"edition_id": "wrong", "as_of_cst": receipt_time.isoformat(), "event_records": [self.event]}
        path = repo / preview.POLICY
        path.write_bytes(trials.encoded(policy))
        wrong = preview.inspect(repo, self.receipt, self.case, self.raw, registered)
        self.assertFalse(wrong["formal_calendar_edition_aligned"])
        self.assertFalse(wrong["formal_calendar_has_candidate"])
        edition = json.loads((repo / trials.MARKET_STATE).read_bytes())["edition_id"]
        path.write_bytes(trials.encoded({**policy, "edition_id": edition}))
        accepted = preview.inspect(repo, self.receipt, self.case, self.raw, registered)
        self.assertTrue(accepted["formal_calendar_edition_aligned"])
        self.assertTrue(accepted["formal_calendar_has_candidate"])

    def test_missing_origin_or_wrong_market_clock_cannot_report_model_readiness(self):
        with TemporaryDirectory() as work:
            repo = Path(work)
            for path, body in (
                (trials.MARKET_STATE, {"calendar_overrides": []}),
                (Path(preview.POLICY), {"as_of_cst": "2026-12-02T18:33:00+08:00"}),
            ):
                p = repo / path
                p.parent.mkdir(exist_ok=True, parents=True)
                p.write_text(json.dumps(body))
            after = preview.inspect(repo, self.receipt, self.case, self.raw, self.close)
            self.assertEqual(after["origin"]["status"], "awaiting_frozen_model")
            wrong = {**self.case, "required_close": "2026-12-02T15:45:00-05:00"}
            with self.assertRaises(ValueError):
                preview.inspect(repo, self.receipt, wrong, self.raw, self.before_close)

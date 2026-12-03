"""An overlay may attach to a previous base batch only during its original pre-open window."""
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import equity_challenger_trials as trials
from scripts import stock_news_supplement as supplement
from scripts.state_transaction import install_locked, state_write_lock


class SupplementChecks(unittest.TestCase):
    def setUp(self):
        self.storage = TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.root = Path(self.storage.name)
        self.now = datetime.fromisoformat("2026-12-02T23:00:00+08:00")
        model = trials.encoded({"edition_id":"2026-12-02_1800"})
        model_id = sha256(model).hexdigest()
        model_path = self.root / trials.DIRECTORY / "models" / (model_id + ".json")
        model_path.parent.mkdir(parents=True)
        model_path.write_bytes(model)
        self.model = (model_id, model, "example-v1")
        key, market, day = "hk-stock:example", "hk-stock", "2026-12-02"
        rows = [{"key":key, "market":market, "name":"测试", "basis":"本地收盘", "price_probability":.52,
                 "probability":.53, "baseline_probability":.5, "legacy_probability":.51,
                 "origin":day, "target":"absolute", "horizon":1}]
        self.source = ({("stock", market, day):rows},
                       {("stock", market, key, "本地收盘"):([day],{day:(100,100)})})
        self.base = trials.make_batch("stock", market, day, rows, self.source[1], self.model,
                                      self.now - timedelta(hours=5), [])
        self.base_id = sha256(trials.encoded(self.base)).hexdigest()
        # The attachment API is only used for a retained pre-versioned registration.
        # Install the checksum of this fixture's one known original, not an open bypass.
        legacy_index = sha256(self.base_id.encode()).hexdigest()
        index_patch = patch.dict(trials.LEGACY_INDEX, {"registrations": ("evidence_version", legacy_index)})
        index_patch.start()
        self.addCleanup(index_patch.stop)
        path = self.root / trials.DIRECTORY / "registrations" / (self.base_id + ".json")
        path.parent.mkdir()
        path.write_bytes(trials.encoded(self.base))
        self.calendar = trials.encoded({"edition_id":"2026-12-02_1800", "as_of_cst":"2026-12-02T18:33:00+08:00"})
        (self.root / supplement.POLICY).write_bytes(self.calendar)

    def test_original_deadline_binds_even_if_current_deadline_moves(self):
        with patch.object(trials, "parse_model", return_value=(self.model[2], *self.source)):
            for stamp in (self.base["latest_issue"], "2026-12-02T15:50:00+08:00"):
                record = supplement.make_record(self.root, self.base_id, self.base, self.calendar,
                                                trials.old.stamp(stamp))
                self.assertIsNone(record)
            earlier = dict(self.base, latest_issue="2026-12-02T22:59:00+08:00")
            self.assertIsNone(supplement.make_record(self.root, self.base_id, earlier, self.calendar, self.now))
            future = trials.encoded({"edition_id":"2026-12-02_1800","as_of_cst":"2026-12-03T08:00:00+08:00"})
            self.assertIsNone(supplement.make_record(self.root, self.base_id, self.base, future, self.now))

    def test_retry_replay_no_double_count_contamination_or_retroactive_events(self):
        with patch.object(trials, "parse_model", return_value=(self.model[2], *self.source)), patch.object(trials, "check"):
            with state_write_lock(self.root):
                writes = {}
                output = supplement.append_open(self.root, {self.base_id:self.base}, self.now, writes)
                self.assertEqual(len(output), 1)
                self.assertEqual(len(writes), 2)
                install_locked(self.root, list(writes.items()))
                retry = {}
                supplement.append_open(self.root, {self.base_id:self.base}, self.now+timedelta(minutes=2), retry)
                self.assertEqual(retry, {})
            self.assertEqual(trials.saved_records(self.root, "registrations"), {self.base_id:self.base})
            saved = supplement.report(self.root)
            self.assertEqual(saved["groups"][0]["issued_rows"], 1)
            self.assertEqual(saved["groups"][0]["pending_rows"], 1)
            self.assertEqual(saved["groups"][0]["event_matched_outcomes"], 0)
            self.assertEqual(saved["groups"][0]["status"], "试验中")
            bad = deepcopy(next(iter(output.values())))
            bad["rows"]["0"]["news_and_surprise"] = .9
            with state_write_lock(self.root):
                writes = {}
                trials.store_object(self.root, "news_registrations", bad, writes)
                install_locked(self.root, list(writes.items()))
            with self.assertRaises(ValueError):
                supplement.report(self.root)

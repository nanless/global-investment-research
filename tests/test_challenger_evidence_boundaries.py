"""Regression checks for first-issue clocks and fixed settlement samples."""

from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import equity_challenger_trials as trial, stock_news_trial as news
from scripts.models_v2.risk_cones import walkforward_conformal_risk_cone


ORIGIN = "2026-11-30"
END = "2026-12-01"
LATER = "2026-12-02"
ISSUED = datetime.fromisoformat("2026-11-30T17:30:00+08:00")
CLOSE = datetime.fromisoformat("2026-12-01T15:30:00+08:00")
KEY = ("market", "a-share", "idx", "本地收盘")
ROW = {"key": "idx", "target": "absolute", "horizon": 1, "basis": "本地收盘",
       "name": "宽基", "probability": .6, "legacy_probability": .5, "baseline_probability": .5}


def batch_for(prices, received=None):
    return trial.make_batch("market", "a-share", ORIGIN, [ROW], prices, ("0"*64, b"{}", "test-mark"),
                            ISSUED, [], receipts=trial.ModelReceipts(received or ISSUED, ISSUED, ISSUED))


class FirstIssueEvidenceTests(TestCase):
    def test_no_model_cutoff_after_actual_receipt(self):
        report = trial.encoded({
            "captured_at": ISSUED.isoformat(),
            "cutoff": (ISSUED + timedelta(microseconds=1)).isoformat(),
        })
        with self.assertRaisesRegex(ValueError, "时点倒序"):
            trial.model_receipts(Path("unused"), "market", ("0"*64, report, "unit"))

    def test_old_registration_and_outcome_collections_cannot_disappear(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            frozen = {"registrations": {"a": {}}, "outcomes": {}}
            with patch.object(trial, "saved_records", side_effect=lambda _, name: frozen[name]):
                with self.assertRaisesRegex(ValueError, "旧版登记及结算必须同时存在"):
                    trial.saved_trial(root)
                frozen["outcomes"]["b"] = {}
                self.assertEqual(trial.saved_trial(root), (frozen["registrations"], frozen["outcomes"]))
            model = root / trial.DIRECTORY / "models" / (trial.LEGACY_MODEL_ANCHOR + ".json")
            model.parent.mkdir(parents=True)
            model.touch()
            with self.assertRaisesRegex(ValueError, "旧版登记及结算必须同时存在"):
                trial.saved_trial(root)

    def test_revised_half_day_alone_cannot_accelerate_settlement(self):
        market = "hk-stock"
        key = ("market", market, ROW["key"], ROW["basis"])
        prices = {key: ([ORIGIN, END], {ORIGIN: (100, None), END: (110, None)})}
        clock = trial.ModelReceipts(ISSUED, ISSUED, ISSUED)
        half = [{"date_cst": END, "markets_affected": ["hk_stock"], "type": "half_day"}]
        args = ("market", market, ORIGIN, [ROW], prices, ("0"*64, b"{}", "test-mark"), ISSUED)
        ordinary = trial.make_batch(*args, [], receipts=clock)
        early = datetime.fromisoformat(END + "T13:30:00+08:00")
        target = ordinary["rows"][0]
        finish = datetime.fromisoformat(target["target_close_at"])
        self.assertIsNone(trial.settle_one(ordinary, target, prices, early, half))
        self.assertIsNone(trial.settle_one(ordinary, target, prices, finish-timedelta(microseconds=1), half))
        self.assertEqual(trial.settle_one(ordinary, target, prices, finish, half)["end"], END)
        old = trial.make_batch(*args, [])
        self.assertIsNone(trial.settle_one(old, old["rows"][0], prices, early, half, stable=True))
        known_half = trial.make_batch(*args, half, receipts=clock)
        self.assertEqual(trial.settle_one(known_half, known_half["rows"][0], prices, early, half)["end"], END)

    def test_versioned_clock_rejects_future_source_and_unknown_legacy_bytes(self):
        prices = {KEY: ([ORIGIN], {ORIGIN: (100, None)})}
        valid = batch_for(prices)
        self.assertEqual(valid["target_sessions"], [END])
        self.assertEqual(valid["rows"][0]["target_date"], END)
        self.assertIsNone(batch_for(prices, ISSUED + timedelta(microseconds=1)))
        stale = datetime.fromisoformat(ORIGIN + "T14:59:59+08:00")
        self.assertIsNone(trial.make_batch(
            "market", "a-share", ORIGIN, [ROW], prices, ("0"*64, b"{}", "test-mark"),
            ISSUED, [], receipts=trial.ModelReceipts(ISSUED, ISSUED, stale)))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = trial.encoded({"captured_at": (ISSUED + timedelta(seconds=1)).isoformat(),
                                    "cutoff": ISSUED.isoformat(), "method_version": "test-mark"})
            model_digest = trial.sha256(report).hexdigest()
            batch = {**valid, "model_sha256": model_digest}
            updates = {}
            trial.store_object(root, "models", None, updates, raw=report)
            digest = trial.store_object(root, "registrations", batch, updates)
            updates[root / trial.DIRECTORY / "summary.json"] = trial.encoded(
                trial.summary({digest: batch}, {}, {}, ISSUED.isoformat()))
            for dest, raw in updates.items():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
            with patch.object(trial, "parse_model", return_value=("test-mark", {}, prices)):
                with self.assertRaisesRegex(ValueError, "模型真实收件"):
                    trial.check(root)
            bare = {k: v for k, v in batch.items() if k != "evidence_version"}
            updates = {}
            trial.store_object(root, "registrations", bare, updates)
            for dest, raw in updates.items():
                dest.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "旧版前瞻记录"):
                trial.saved_records(root, "registrations")

    def test_first_missed_outcome_waits_and_retries_without_switching_dates(self):
        gaps = {KEY: ([ORIGIN, LATER], {ORIGIN: (100, None), LATER: (120, None)})}
        complete = {KEY: ([ORIGIN, END, LATER], {ORIGIN: (100, None), END: (90, None), LATER: (120, None)})}
        batch = batch_for(gaps)
        self.assertIsNone(trial.settle_one(batch, batch["rows"][0], gaps, CLOSE, []))
        result = trial.settle_one(batch, batch["rows"][0], complete, CLOSE, [])
        self.assertEqual((result["end"], result["outcome"]), (END, 0))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {}
            trial.store_object(root, "registrations", batch, files)
            files[root / trial.MARKET_STATE] = b'{"calendar_overrides":[]}'
            for dest, content in files.items():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
            for inputs, scored in ((gaps, 0), (complete, 1)):
                model = ("9"*64, b"{}", "test-mark")
                with patch.object(trial, "load_models", return_value=({"market": model}, {}, inputs)), patch.object(
                    trial, "model_receipts", return_value=trial.ModelReceipts(CLOSE, CLOSE, CLOSE)
                ):
                    result = trial.refresh(root)
                self.assertEqual((result["scored"], result["excluded"]), (scored, 0))
                self.assertEqual(result["groups"][0]["pending"], 1 - scored)
            saved, = trial.saved_records(root, "outcomes").values()
            self.assertEqual(saved["outcomes"][0]["end"], END)


class FixedHoldoutEvidenceTests(TestCase):
    def test_whole_missing_date_never_shifts_holdout_to_later_wins(self):
        batches, packets = {}, {}
        scores = dict(price=.5, price_and_earnings=.5, news=.6, news_and_surprise=.9, shuffled=.55,
                      reversed=.1, duplicated=.9, event_ids=["event"])
        start = date(2025, 11, 3)
        for i in range(42):
            day = start + timedelta(weeks=i)
            target = (day + timedelta(weeks=1)).isoformat()
            identity = str(i)
            row = dict(ROW, horizon=5, target_date=target, news_trial=scores)
            batches[identity] = {"market":"a-share", "method_version":"test", "origin":day.isoformat(),
                                 "evidence_version":2, "experiment":{"protocol":news.FIXED_PROTOCOL}, "rows":[row]}
            packets[identity] = {"batch_sha256":identity, "outcomes": [
                {"row":0, "end":target, "status":"已结算", "outcome":1, "news_trial_execution_return":.08}]}
        complete = news.report(batches, packets)["groups"][0]
        self.assertEqual((complete["status"], complete["planned_holdout_dates"]), ("前瞻已验证", 20))
        skipped_date = date.fromisoformat(batches["20"]["origin"]) + timedelta(days=2)
        skipped_target = (skipped_date + timedelta(weeks=1)).isoformat()
        overlapping = {**batches["20"], "origin": skipped_date.isoformat(),
                       "rows": [{**batches["20"]["rows"][0], "target_date": skipped_target}]}
        batches["overlap"] = overlapping
        unresolved = news.report(batches, packets)["groups"][0]
        self.assertEqual((unresolved["status"], unresolved["holdout_pending_rows"]), ("前瞻已验证", 0))
        packets["overlap"] = {"batch_sha256":"overlap", "outcomes": [
            {"row":0, "end":skipped_target, "status":"持有期缺同口径收盘"}]}
        outside = news.report(batches, packets)["groups"][0]
        self.assertEqual((outside["status"], outside["holdout_excluded_rows"]), ("前瞻已验证", 0))
        self.assertEqual(outside["lower_bounds"], complete["lower_bounds"])
        absent = packets.pop("20")
        for should_count in (0, 1):
            if should_count:
                packets["20"] = {"batch_sha256": "20", "outcomes": [
                    {**absent["outcomes"][0], "status": "持有期缺同口径收盘"}]}
            held = news.report(batches, packets)["groups"][0]
            self.assertEqual(held["holdout_first"], batches["20"]["origin"])
            self.assertEqual(held["holdout_last"], batches["39"]["origin"])
            self.assertEqual(held["holdout_excluded_rows"], should_count)
            self.assertEqual(held["holdout_pending_rows"], 1-should_count)
            self.assertEqual((held["status"], held["lower_bounds"]), ("试验中", {}))

    def test_conflict_abstains_in_both_orders(self):
        row = dict(ROW, horizon=5, price_probability=.55)
        exposure = dict(instrument_id=row["key"], horizon_sessions=5, mechanism="现金流", invalidation="撤回")
        up = dict(exposure, direction="up")
        down = dict(exposure, direction="down")
        event = {"event_id":"issuer"}
        for exposures in ([up, down], [down, up], [up, dict(exposure, direction="uncertain")]):
            forecast = news.forecasts([row], [dict(event, exposures=exposures)])[row["key"], 5]
            self.assertEqual(forecast["event_ids"], [])
            self.assertEqual(forecast["news_and_surprise"], row["probability"])


class RiskSignificanceBoundaries(TestCase):
    def test_duplicate_and_unsorted_trading_dates_cannot_create_sample_size(self):
        base = date(2025, 1, 1)
        for days in ([base] * 200, [base + timedelta(days=i) for i in range(199, -1, -1)]):
            bars = [[d.isoformat(), 100+i, 102+i, 99+i, 101+i] for i, d in enumerate(days)]
            with self.assertRaisesRegex(ValueError, "distinct, increasing"):
                walkforward_conformal_risk_cone(bars)

    def test_overlapping_small_sample_suppresses_significance_not_skill(self):
        day = date(2025, 1, 1)
        levels = [100 + i / 2 + (i % 7) / 3 for i in range(135)]
        bars = [[(day + timedelta(days=i)).isoformat(), x, x+1, x-1, x]
                for i, x in enumerate(levels)]
        evidence = walkforward_conformal_risk_cone(bars, horizon=20)["evaluation"]
        self.assertEqual(evidence["samples"], 13)
        dm = evidence["diebold_mariano"]
        self.assertEqual(dm["non_overlapping_eval_blocks"], 0)
        self.assertIsNone(dm["dm_t_stat"])
        self.assertIsNone(dm["p_value"])
        self.assertIsNotNone(dm["skill_pct"])

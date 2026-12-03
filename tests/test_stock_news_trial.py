import json
import unittest
from datetime import date, timedelta

from scripts import equity_challenger_trials as trials, equity_trial_clock, stock_news_trial as study


def event(**overrides):
    fields = {
        "event_id": "issuer-event", "revision": 1, "status": "confirmed", "source_kind": "issuer",
        "source_url": "https://investor.nvidia.com/news/press-release/example", "published_at": "2026-12-02T10:00:00+08:00",
        "received_at": "2026-12-02T10:01:00+08:00", "headline": "业绩公布", "summary": "发行人公布数据",
        "affected_markets": ["a_share"], "actual": {"value": 12, "unit": "元", "period": "2026Q3"},
        "expectation": {"value": 10, "unit": "元", "period": "2026Q3", "source_url": "https://www.reuters.com/technology/example",
                        "available_at": "2026-12-01T10:00:00+08:00"},
        "exposures": [{"instrument_id": "a-share:X", "direction": "up", "horizon_sessions": 5,
                       "mechanism": "每股盈利提高", "invalidation": "利润经修订", "sensitivity_to_positive_surprise": "up",
                       "sensitivity_source_url": "https://example.org/previous-contract",
                       "sensitivity_as_of": "2026-12-01T10:00:00+08:00"}],
    }
    return {**fields, **overrides}


def inputs(key):
    return {"key": key, "price_probability": .53, "probability": .54, "target": "absolute", "horizon": 5}


class StockNewsStudyTests(unittest.TestCase):
    def test_frozen_availability_and_paired_placebos(self):
        records = [event(), event(event_id="future", received_at="2026-12-03T18:00:00+08:00"),
                   event(event_id="press", source_kind="reporter")]
        cutoff = "2026-12-02T18:00:00+08:00"
        visible = study.eligible_events({"event_records": records}, cutoff)
        self.assertEqual([r["event_id"] for r in visible], ["issuer-event"])
        self.assertEqual(visible[0]["surprise"], 2)
        self.assertEqual(study.eligible_events({"event_records": visible}, cutoff), visible)
        rows = [inputs("a-share:X"), inputs("a-share:Y")]
        actual = study.forecasts(rows, visible)
        predicted = actual[("a-share:X", 5)]
        self.assertEqual(study.forecasts(rows, visible * 2), actual)
        self.assertEqual((predicted["news"], predicted["news_and_surprise"], predicted["reversed"]), (.565, .59, .49))
        self.assertEqual((predicted["shuffled"], actual[("a-share:Y", 5)]["shuffled"]), (.54, .59))
        negative = study.eligible_events({"event_records":[event(actual={"value":8,"unit":"元","period":"2026Q3"})]}, cutoff)
        self.assertEqual(study.forecasts(rows, negative)[("a-share:X", 5)]["news_and_surprise"], .54)
        visible[0]["exposures"][0].pop("sensitivity_as_of")
        self.assertEqual(study.forecasts(rows, visible)[("a-share:X", 5)]["news_and_surprise"], .565)
        empty = study.forecasts(rows, [])[("a-share:X", 5)]
        self.assertTrue(all(empty[k] == .54 for k in ("news", "duplicated", "shuffled", "reversed", "news_and_surprise")))

    def test_independent_dates_negative_performance_and_no_false_promotion(self):
        batches, packets = {}, {}
        for i in range(40):
            day = date(2027, 1, 1) + timedelta(days=i)
            end = day + timedelta(days=5)
            keys = ["a-share:X"] * (10 if i % 2 else 1)
            duplicate = {"price_and_earnings": .5, "price": .5, "news": .6, "news_and_surprise": .6,
                         "shuffled": .6, "reversed": .4, "duplicated": .6, "event_ids": ["evt"]}
            rows = [dict(inputs(k), news_trial=duplicate) for k in keys]
            batches[str(i)] = {"market": "a-share", "method_version": "trial-v1", "origin": str(day),
                               "experiment": {"protocol": study.PROTOCOL}, "rows": rows}
            packets[str(i)] = {"batch_sha256": str(i), "outcomes": [
                {"row": idx, "end": str(end), "status": "已结算", "outcome": 0, "news_trial_execution_return": -.01}
                for idx in range(len(keys))]}
        group = study.report(batches, packets)["groups"][0]
        self.assertEqual((group["independent_dates"], group["issued_dates_scored"]), (8, 40))
        self.assertAlmostEqual(group["mean_brier"]["news"], .36)
        self.assertEqual(group["status"], "试验中")
        self.assertEqual(group["lower_bounds"], {})

    def test_holdout_is_fixed_and_cost_and_controls_gate_promotion(self):
        batches, packets = {}, {}
        prob = dict(price=.5, price_and_earnings=.5, news=.57, news_and_surprise=.6, shuffled=.51,
                    reversed=.4, duplicated=.6, event_ids=["registered-event"])
        for i in range(45):
            day = date(2027,1,1) + timedelta(days=i * 5)
            key = str(i)
            batches[key] = {"market":"a-share", "method_version":"m", "origin":str(day),
                            "experiment":{"protocol":study.PROTOCOL}, "rows":[dict(inputs("a-share:X"), news_trial=prob)]}
            packets[key] = {"batch_sha256":key, "outcomes":[{"row":0, "end":str(day+timedelta(days=5)), "status":"已结算",
                                                             "outcome":1, "news_trial_execution_return":.02}]}
        g = study.report(batches, packets)["groups"][0]
        self.assertEqual((g["status"],g["holdout_event_dates"]), ("前瞻已验证",20))
        packets["43"]["outcomes"][0].update(outcome=0,news_trial_execution_return=-.99)
        self.assertEqual(study.report(batches, packets)["groups"][0]["lower_bounds"],g["lower_bounds"])
        excluded = dict(batches["20"])
        batches["subset"] = excluded
        packets["subset"] = {"batch_sha256":"subset", "outcomes":[{"row":0,"status":"持有期缺同口径收盘"}]}
        self.assertEqual(study.report(batches, packets)["groups"][0]["status"], "试验中")
        del batches["subset"], packets["subset"]
        packets["20"]["outcomes"][0]["news_trial_execution_return"] = -1
        self.assertEqual(study.report(batches, packets)["groups"][0]["status"], "试验中")
        del packets["5"]
        pending = study.report(batches, packets)["groups"][0]
        self.assertEqual((pending["independent_dates"], pending["pending_rows"], pending["status"]), (5,1,"试验中"))

    def test_us_premarket_reporting_cohorts_have_separate_outcome_scores(self):
        def saved(origin, probability, clock):
            row = dict(inputs("us-stock:X"), news_trial={
                **{name: probability for name in study.PROTOCOL["alternatives"]},
                "event_ids": ["issuer-event"],
            })
            return {"market": "us-stock", "method_version": "same-method", "origin": origin,
                    "clock_version": clock, "experiment": {"protocol": study.protocol_for_clock(clock)}, "rows": [row]}

        def packet(key, end):
            return {"batch_sha256": key, "outcomes": [{"row": 0, "end": end, "status": "已结算", "outcome": 1}]}

        regular = saved("2026-12-02", 0.5, 2)
        old = study.report({"a": regular}, {"old": packet("a", "2026-12-09")})
        self.assertNotIn("strict_us_protocol", old)
        self.assertNotIn("us_issue_window", old["groups"][0])
        strict = saved("2026-12-09", 0.9, equity_trial_clock.STRICT_US_CLOCK_VERSION)
        both = study.report({"a": regular, "b": strict}, {"old": packet("a", "2026-12-09"),
                                                       "new": packet("b", "2026-12-16")})
        self.assertEqual(both["protocol"]["family_size"], 6)
        self.assertEqual(both["strict_us_protocol"]["family_size"], 2)
        self.assertNotEqual(both["strict_us_protocol"]["version"], both["protocol"]["version"])
        groups = {g["us_issue_window"]: g for g in both["groups"]}
        self.assertAlmostEqual(groups[equity_trial_clock.US_CLOCK_REGULAR]["mean_brier"]["news"], 0.25)
        self.assertAlmostEqual(groups[equity_trial_clock.US_CLOCK_STRICT]["mean_brier"]["news"], 0.01)
        self.assertEqual(sum(g["issued_rows"] for g in groups.values()), 2)

    def test_registration_and_settlement_lock_scores_to_preopen_evidence(self):
        from datetime import datetime
        at = datetime.fromisoformat("2026-12-02T18:00:00+08:00")
        row = {**inputs("a-share:X"), "basis": "本地收盘", "name": "股票", "baseline_probability": .5,
               "legacy_probability": .54}
        days = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
        series = {( "stock", "a-share", row["key"], row["basis"]): (days, {d:(100+i,100) for i,d in enumerate(days)})}
        exp = {"protocol": study.PROTOCOL, "cutoff": at.isoformat(), "events": study.eligible_events({"event_records":[event()]}, at.isoformat())}
        args = ("stock", "a-share", days[0], [row], series, ("0"*64, b"", "trial"), at, [])
        sealed = trials.make_batch(*args, experiment=exp)
        self.assertEqual(trials.make_batch(*args, experiment=json.loads(json.dumps(exp))), sealed)
        self.assertNotIn("news_trial", trials.make_batch(*args)["rows"][0])
        result = trials.settle_one(sealed, sealed["rows"][0], series, datetime.fromisoformat(days[-1]+"T18:00:00+08:00"), [])
        self.assertAlmostEqual(result["news_trial_execution_return"], 105/101-1)

"""Time, version, coverage and scoring boundaries shared by all challenger layers."""

import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import (
    edition_research,
    equity_accuracy_page,
    equity_challenger_page,
    equity_trial_clock,
)
from scripts import (
    equity_challenger_trials as trials,
)
from scripts import (
    equity_funding_study as funding,
    equity_sector_challenger as sectors,
)

DAY = "2026-11-30"
NEXT = "2026-12-01"
CLOSE = datetime.fromisoformat("2026-12-03T18:00:00+08:00")
ROW = {
    "key": "stock:x",
    "name": "示例",
    "basis": "本币收盘",
    "horizon": 1,
    "target": "excess",
    "probability": 0.6,
    "legacy_probability": 0.51,
    "baseline_probability": 0.5,
}
MODEL = ("a" * 64, b"{}", "v1")


def observations(values, market="a-share", key="stock:x", layer="stock"):
    return {(layer, market, key, ROW["basis"]): (list(values), values)}


def batch(rows=None):
    return {
        "layer": "stock",
        "market": "a-share",
        "origin": DAY,
        "method_version": "v1",
        "rows": rows or [ROW],
    }


class TrialsTests(unittest.TestCase):
    def test_reproducible_archive_cannot_pass_as_current_edition(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "equity/state"
            folder.mkdir(parents=True)
            live = {"edition_id": "new", "as_of_cst": "2026-12-01T08:00:00+08:00"}
            previous = {"edition_id": "old", "as_of_cst": "2026-11-30T22:01:00+08:00"}
            (root / funding.markets.STATE).write_text(json.dumps(live))
            (root / funding.markets.OBSERVATIONS).write_text(json.dumps(previous))
            with self.assertRaisesRegex(ValueError, "本期权益截点不同"):
                funding.current_equity(root)
            sector_save = {"edition_id": previous["edition_id"],
                           "observation_cutoff": previous["as_of_cst"], "input_sha256": "a" * 64}
            (root / sectors.REPORT).write_text(json.dumps(sector_save))
            (root / sectors.audit.REPORT).write_text(json.dumps({"input_sha256": "a" * 64}))
            with self.assertRaisesRegex(ValueError, "已过时"):
                sectors.check(root)

    def test_first_price_discovery_cutoff_and_existing_clock_replay(self):
        prices = observations({DAY: (100, 100)})
        at = datetime.fromisoformat(NEXT + "T09:14:59+08:00")
        args = ("stock", "a-share", DAY, [ROW], prices, MODEL)
        self.assertIsNotNone(trials.make_batch(*args, at, []))
        self.assertIsNone(trials.make_batch(*args, at.replace(minute=15), []))
        self.assertIsNone(
            trials.make_batch(
                *args, datetime.fromisoformat(DAY + "T14:59:59+08:00"), []
            )
        )
        self.assertEqual(
            trials.deadline("jp-stock", DAY, []).isoformat(), NEXT + "T08:00:00+09:00"
        )
        self.assertEqual(trials.deadline("kr-stock", DAY, []).hour, 8)
        self.assertEqual(trials.deadline("jp-stock", DAY, [], 1).hour, 0)

    def test_us_registration_cutoffs_distinguish_regular_open_from_overnight_threshold(self):
        market = "us-stock"
        origin = "2026-12-02"
        close = datetime.fromisoformat("2026-12-02T16:00:00-05:00")
        limit = datetime.fromisoformat("2026-12-02T20:00:00-05:00")
        regular = datetime.fromisoformat("2026-12-03T09:30:00-05:00")
        strict = equity_trial_clock.STRICT_US_CLOCK_VERSION
        self.assertEqual(trials.deadline(market, origin, [], 1), regular)
        self.assertEqual(trials.deadline(market, origin, [], 2), regular)
        self.assertEqual(trials.deadline(market, origin, [], strict), limit)
        self.assertEqual(
            trials.deadline(market, "2026-12-04", [], strict).isoformat(),
            "2026-12-06T20:00:00-05:00",
        )
        self.assertEqual(
            trials.deadline(market, "2026-08-05", [], strict).isoformat(),
            "2026-08-05T20:00:00-04:00",
        )
        self.assertEqual(trials.registration_clock(market, origin, close, []), strict)
        self.assertEqual(trials.registration_clock(market, origin, limit, []), trials.CLOCK_VERSION)
        prices = observations({origin: (100, 100)}, market=market)
        args = ("stock", market, origin, [ROW], prices, MODEL)
        self.assertIsNone(trials.make_batch(*args, close.replace(hour=15, minute=59), [], strict))
        self.assertEqual(trials.make_batch(*args, close, [], strict)["latest_issue"], limit.isoformat())
        self.assertIsNone(trials.make_batch(*args, limit, [], strict))
        self.assertIsNotNone(trials.make_batch(*args, limit, [], trials.CLOCK_VERSION))
        self.assertIsNone(trials.make_batch(*args, regular, [], trials.CLOCK_VERSION))

    def test_us_issuance_cohorts_score_and_render_separately(self):
        a = {**batch([{**ROW, "probability": 0.2}]), "market": "us-stock"}
        b = {**batch([{**ROW, "probability": 0.8}]), "market": "us-stock", "origin": NEXT,
             "clock_version": equity_trial_clock.STRICT_US_CLOCK_VERSION}
        def packet(key):
            return {"batch_sha256": key, "outcomes": [{"row": 0, "status": "已结算", "outcome": 0}]}

        old = trials.summary({"a": a}, {"one": packet("a")}, {}, CLOSE.isoformat())
        self.assertEqual(old["version"], 1)
        self.assertNotIn("us_issue_window", old["groups"][0])
        both = trials.summary({"a": a, "b": b}, {"one": packet("a"), "two": packet("b")}, {}, CLOSE.isoformat())
        self.assertEqual(both["version"], 2)
        self.assertEqual((both["issued"], both["scored"]), (2, 2))
        groups = {g["us_issue_window"]: g for g in both["groups"]}
        self.assertAlmostEqual(groups[equity_trial_clock.US_CLOCK_REGULAR]["brier"][0], 0.04)
        self.assertAlmostEqual(groups[equity_trial_clock.US_CLOCK_STRICT]["brier"][0], 0.64)
        page = equity_challenger_page.trial_panel(both, [], CLOSE.isoformat())
        self.assertIn("美股（常规开盘前）", page)
        self.assertIn("美股（严格截止前）", page)
        self.assertIn("具体证券能否夜盘交易", page)
        self.assertIn(equity_trial_clock.BLUE_OCEAN_HOURS, page)

    def test_segment_gaps_delisting_and_revised_base_do_not_count_as_losses(self):
        prices = observations(
            {DAY: (100, 50), NEXT: (None, 51), "2026-12-02": (110, 55)}
        )
        row = {**ROW, "origin_price": 100, "origin_benchmark": 50, "horizon": 2}
        result = trials.settle_one(batch(), row, prices, CLOSE, [])
        self.assertEqual(result["missing_sessions"], [NEXT])
        removed = {**row, "key": "gone"}
        self.assertEqual(
            len(
                trials.settle_one(batch(), removed, prices, CLOSE, [])[
                    "missing_sessions"
                ]
            ),
            3,
        )
        revision = observations(
            {DAY: (98, 50), NEXT: (100, 50), "2026-12-02": (109, 51)}
        )
        self.assertIn(
            "修订", trials.settle_one(batch(), row, revision, CLOSE, [])["status"]
        )
        early = datetime.fromisoformat("2026-12-02T14:59:59+08:00")
        self.assertIsNone(trials.settle_one(batch(), row, revision, early, []))

    def test_index_range_scores_and_unchanged_excess(self):
        row = {**ROW, "origin_price": 100, "origin_benchmark": 50}
        prices = {DAY: (100, 50), NEXT: (110, 55)}
        result = trials.settle_one(batch(), row, observations(prices), CLOSE, [])
        self.assertEqual(result["outcome"], 0)
        row.update(
            target="interval", candidate_interval=[-1, 3], baseline_interval=[-15, 15]
        )
        result = trials.settle_one(
            {**batch(), "layer": "market"},
            row,
            observations(prices, layer="market"),
            CLOSE,
            [],
        )
        self.assertEqual(result["covered"], [False, True])
        self.assertAlmostEqual(result["scores"][0], 74)
        self.assertAlmostEqual(result["scores"][1], 30)

    def test_versions_and_equal_dates_with_unbalanced_coverage(self):
        a = batch([{**ROW, "probability": 0}] * 3)
        b = {**batch([{**ROW, "probability": 1}]), "origin": NEXT}
        batches = {"a": a, "b": b, "c": {**b, "method_version": "v2"}}
        results = {
            k: {
                "batch_sha256": k,
                "outcomes": [
                    {"row": i, "status": "已结算", "outcome": 0}
                    for i in range(len(v["rows"]))
                ],
            }
            for k, v in batches.items()
        }
        groups = trials.summary(batches, results, {}, "now")["groups"]
        self.assertEqual([g["brier"][0] for g in groups], [0.5, 1.0])
        self.assertEqual([g["distinct_scored_origins"] for g in groups], [2, 1])
        self.assertEqual([g["neutral_brier"] for g in groups], [0.25, 0.25])

    def test_funding_lag_staleness_and_insufficient_history(self):
        dates = [f"2026-11-{n:02}" for n in range(1, 15)]
        series = {day: i for i, day in enumerate(dates)}
        self.assertEqual(
            funding.cash_state("2026-11-13", series, dates), (1, "2026-11-11", 5)
        )
        self.assertIsNone(funding.cash_state(DAY, series, dates))
        panel = {
            "index": "基准",
            "funding": [],
            "prices": [],
            "name": "利差",
            "unit": "基点",
            "context": "",
            "source": "s",
            "price_source": "p",
        }
        scored = funding.score(panel)
        self.assertIsNone(scored["current"])
        self.assertEqual(scored["samples"], 0)
        self.assertTrue(
            funding._replay_matches(
                {"brier": 0.25590661098852696, "samples": 186},
                {"brier": 0.2559066109885270, "samples": 186},
            )
        )
        self.assertFalse(
            funding._replay_matches(
                {"brier": 0.25590661098852696, "samples": 186},
                {"brier": 0.255906612, "samples": 186},
            )
        )

    def test_daily_evidence_requires_the_actual_edition_and_source_cutoff(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {
                "edition_id": "2026-11-30_1800",
                "as_of_cst": "2026-11-30T18:00:00+08:00",
            }
            self.assertEqual(
                equity_accuracy_page.latest_edition_note(root, "a-share", state), ""
            )
            state.update(
                edition_id="2026-12-01_0730", as_of_cst="2026-12-01T07:30:00+08:00"
            )
            folder = root / "equity/state"
            folder.mkdir(parents=True)
            (folder / "market_challenger.json").write_text(
                json.dumps(
                    {
                        "cutoff": state["as_of_cst"],
                        "rows": [
                            {
                                "market": "a-share",
                                "direction": {"n": 100, "evidence": "仅作跟踪"},
                            }
                        ],
                    }
                )
            )
            (folder / "stock_challenger.json").write_text(
                json.dumps(
                    {
                        "edition_id": state["edition_id"],
                        "groups": [{"market": "a-share", "new_brier": 0.26}],
                    }
                )
            )
            self.assertIn(
                "0/1", equity_accuracy_page.latest_edition_note(root, "a-share", state)
            )
            state["as_of_cst"] = "2026-12-01T07:59:00+08:00"
            with self.assertRaisesRegex(ValueError, "截点"):
                equity_accuracy_page.latest_edition_note(root, "a-share", state)

    def test_future_editions_include_all_challengers_in_order(self):
        old = edition_research.steps_for("2026-11-30_1800")
        new = edition_research.steps_for("2026-12-01_0730")
        self.assertEqual(len(new) - len(old), 6)
        self.assertEqual(new[0], "preopen-challengers")
        self.assertLess(new.index("market-study"), new.index("sector-challenger"))
        self.assertLess(new.index("stock-study"), new.index("stock-challenger"))
        self.assertLess(new.index("stock-challenger"), new.index("challenger-trials"))

    def test_shared_trial_clock_extraction_cst_sessions_and_settlement_date(self):
        from scripts.gir_core import trial_clock

        # Challenger trials delegates clock/session/settlement helpers to gir_core.trial_clock
        self.assertIs(trials.planned_sessions, trial_clock.planned_sessions)
        self.assertIs(trials.planned_close, trial_clock.planned_close)
        self.assertIs(trials.deadline, trial_clock.deadline)
        self.assertIs(trials.registration_clock, trial_clock.registration_clock)

        # CST conversion and naive timestamp rejection
        cst_dt = trial_clock.to_cst("2026-12-01T01:30:00Z")
        self.assertEqual(cst_dt.isoformat(), "2026-12-01T09:30:00+08:00")
        with self.assertRaisesRegex(ValueError, "时区"):
            trial_clock.stamp("2026-12-01T09:30:00")

        # Multi-day horizon trading sessions & settlement date honor calendar holidays
        rules = [{"type": "full_holiday", "markets_affected": ["a_share"], "date_cst": "2026-12-02"}]
        sessions = trial_clock.planned_sessions("a-share", "2026-11-30", 3, rules)
        self.assertEqual(sessions, ["2026-11-30", "2026-12-01", "2026-12-03", "2026-12-04"])
        self.assertEqual(trial_clock.settlement_date("a-share", "2026-11-30", 3, rules), "2026-12-04")
        close_dt = trial_clock.planned_close("a-share", "2026-12-04", rules)
        self.assertEqual(close_dt.isoformat(), "2026-12-04T15:00:00+08:00")
        self.assertTrue(trial_clock.settled_at("a-share", "2026-12-04", close_dt, rules))
        self.assertFalse(
            trial_clock.settled_at(
                "a-share", "2026-12-04", trial_clock.stamp("2026-12-04T14:59:59+08:00"), rules
            )
        )

    def test_frozen_bytes_reads_json_and_gzipped_cas_and_rejects_tampering(self):
        from hashlib import sha256
        from scripts.gir_core import cas

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = Path("equity/state/sector_challenger_inputs")
            folder = root / rel
            folder.mkdir(parents=True)

            # 1. Plain uncompressed .json
            raw_json = b'{"captured_at":"2026-12-01T10:00:00+08:00","kind":"plain"}\n'
            sha_json = sha256(raw_json).hexdigest()
            (folder / f"{sha_json}.json").write_bytes(raw_json)
            self.assertEqual(trials._frozen_bytes(root, rel, sha_json), raw_json)

            # 2. Deterministic .json.gz (CAS migration)
            raw_gz = b'{"captured_at":"2026-12-02T10:00:00+08:00","kind":"gzipped"}\n'
            sha_gz, gz_path, gz_disk = cas.write_cas_bytes(folder, raw_gz, compress=True)
            gz_path.write_bytes(gz_disk)
            self.assertEqual(trials._frozen_bytes(root, rel, sha_gz), raw_gz)

            # 3. Tampered .json.gz fails SHA-256 check with expected error
            gz_path.write_bytes(cas.compress_json_gz(b'{"tampered":true}\n'))
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                trials._frozen_bytes(root, rel, sha_gz)

            # 4. Invalid digest format rejected
            with self.assertRaisesRegex(ValueError, "摘要无效"):
                trials._frozen_bytes(root, rel, "not-a-sha")

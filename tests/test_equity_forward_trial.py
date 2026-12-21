"""Pin the issue-time, session clock and settlement rules of the internal forecast trial."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import equity_forward_trial as trial

MARKET = "us-stock"
BASE = "2026-11-27"
TARGET = "2026-11-30"
REGISTERED = "2026-11-30T12:09:00+00:00"
AFTER = "2026-11-30T22:00:00+00:00"
SEEN = trial.stamp(AFTER)


def fixture():
    closes = []
    first = date(2026, 7, 1)
    for offset in range(180):
        day = first + timedelta(days=offset)
        if day.weekday() < 5 and day.isoformat() <= BASE:
            closes.append([day.isoformat(), 99 + ((offset * 13) % 17)])
    root = {
        "code": "SPY",
        "name": "宽基",
        "source_url": "https://example.org/nav",
        "series": closes,
    }
    sec = {**root, "code": "S", "name": "行业"}
    snap = {
        "markets": {
            "us_stock": {"benchmark": root, "sectors": [sec], "observation_date": BASE}
        },
        "moving_averages": {"sp500_200d": deepcopy(root)},
        "retrieved_at": REGISTERED,
        "as_of_cst": REGISTERED,
    }
    key = "us-stock:TEST"
    closing = closes[-1][1]
    row = {
        "key": key,
        "name": "测试证券",
        "market": MARKET,
        "tencent_url": "https://example.org/t",
        "yahoo_url": "https://example.org/y",
        "tencent": {"close": closing, "exchange_time": BASE + "T16:00:00-05:00"},
        "yahoo_closes": {BASE: closing},
        "split_dates": [],
    }
    valuation = {
        "goals": {MARKET: BASE},
        "securities": [row],
        "captured_at": REGISTERED,
    }
    model = {
        "captured_at": REGISTERED,
        "stocks": {key: {"alternate": {"series": [[d, p, p] for d, p in closes]}}},
    }
    calendar = {
        "coverage_start": "2026-07-01",
        "coverage_end": "2026-12-15",
        "rules": [],
    }
    registration = {
        "registered_at": REGISTERED,
        "calendar": calendar,
        **trial.build(MARKET, REGISTERED, model, valuation, snap, calendar),
    }
    return registration, model, valuation, snap, calendar


def new_close(valuation, price):
    close = deepcopy(valuation)
    close["captured_at"] = AFTER
    close["goals"][MARKET] = TARGET
    row = close["securities"][0]
    row["tencent"] = {"close": price, "exchange_time": TARGET + "T16:00:00-05:00"}
    row["yahoo_closes"][TARGET] = price
    return close


class ForwardTrialTests(unittest.TestCase):
    def test_matured_labels_lag_and_missing_sessions(self):
        reg, model, _, snap, _ = fixture()
        stock = next(r for r in reg["entries"] if r["kind"] == "stock")
        series = snap["markets"]["us_stock"]["benchmark"]["series"]
        dates = [d for d, _ in series]
        self.assertEqual(stock["signal_date"], BASE)
        self.assertLess(stock["train_last_outcome"], BASE)
        modified = [*series[:-1], [BASE, 1000000]]
        fit, _ = trial.model(modified, dates, BASE)
        self.assertEqual(
            (stock["n_train"], stock["train_up"]), (fit["n_train"], fit["train_up"])
        )
        delayed, _ = trial.model(series[:-1], dates, BASE)
        self.assertEqual(
            (delayed["signal_lag_sessions"], delayed["signal_date"]), (1, dates[-2])
        )
        self.assertLessEqual(delayed["train_last_outcome"], dates[-2])
        self.assertIsNone(trial.model(series[:-2], dates, BASE)[0])
        self.assertIsNone(trial.model(series[-15:], dates, BASE)[0])
        self.assertIsNone(trial.model(series[:-10] + series[-9:], dates, BASE)[0])

    def test_preopen_future_source_and_local_calendar(self):
        _, model, quotes, snap, cal = fixture()
        for when in ("2026-11-30T09:30:00-05:00", "2026-11-30T11:00:00+00:00"):
            with self.assertRaises(ValueError):
                trial.build(MARKET, when, model, quotes, snap, cal)
        self.assertEqual(trial.next_session(MARKET, BASE, []), TARGET)
        rules = [
            {
                "type": "full_holiday",
                "markets_affected": ["us_stock"],
                "date_cst": TARGET,
            }
        ]
        self.assertEqual(trial.next_session(MARKET, BASE, rules), "2026-12-01")
        cal["coverage_end"] = BASE
        with self.assertRaisesRegex(ValueError, "日历"):
            trial.build(MARKET, REGISTERED, model, quotes, snap, cal)

    def test_strict_daily_raw_direction_and_pair_of_brier_scores(self):
        reg, _, quotes, _, _ = fixture()
        entry = next(r for r in reg["entries"] if r["kind"] == "stock")
        for difference, up in ((1, 1), (0, 0), (-1, 0)):
            close = new_close(quotes, entry["base_close"] + difference)
            result = trial.close_evidence(reg, close, entry, "quotes", SEEN)
            self.assertEqual(result["up"], up)
            self.assertEqual(result["brier"], (entry["p_up"] - up) ** 2)
            self.assertEqual(result["baseline_brier"], (entry["p_baseline"] - up) ** 2)
        close["securities"][0]["split_dates"] = [TARGET]
        self.assertNotIn(
            "brier", trial.close_evidence(reg, close, entry, "quotes", SEEN)
        )

    def test_black_friday_quote_tick_and_auction_start(self):
        _, model, quotes, snap, calendar = fixture()
        calendar["rules"] = [
            {"markets_affected": ["us_stock"], "date_cst": BASE, "type": "half_day"}
        ]
        quote = quotes["securities"][0]["tencent"]
        quote["exchange_time"] = BASE + "T13:00:00-05:00"
        reg = trial.build(MARKET, REGISTERED, model, quotes, snap, calendar)
        self.assertTrue(any(e["kind"] == "stock" for e in reg["entries"]))
        quote["exchange_time"] = BASE + "T12:59:59-05:00"
        self.assertEqual(
            len(
                trial.build(MARKET, REGISTERED, model, quotes, snap, calendar)[
                    "exclusions"
                ]
            ),
            1,
        )
        for market, clock in (
            ("a-share", "09:15:00+08:00"),
            ("hk-stock", "09:00:00+08:00"),
            ("us-stock", "09:30:00-05:00"),
        ):
            self.assertEqual(
                trial.issue_deadline(market, TARGET).isoformat(), TARGET + "T" + clock
            )

    def test_ignores_conflicts_incomplete_clock_and_wrong_session(self):
        reg, _, quotes, _, _ = fixture()
        entry = next(r for r in reg["entries"] if r["kind"] == "stock")
        for case in (
            "conflict",
            "earlier_exchange_tick",
            "wrong_day",
            "unknown_at",
            "missing_yahoo",
        ):
            close = new_close(quotes, 99)
            row = close["securities"][0]
            now = SEEN
            if case == "conflict":
                row["yahoo_closes"][TARGET] = 97
            if case == "earlier_exchange_tick":
                row["tencent"]["exchange_time"] = TARGET + "T15:59:59-05:00"
            if case == "wrong_day":
                close["goals"][MARKET] = BASE
            if case == "unknown_at":
                now = trial.stamp(TARGET + "T13:00:00-05:00")
            if case == "missing_yahoo":
                row["yahoo_closes"].clear()
            with self.subTest(case=case):
                self.assertIsNone(
                    trial.close_evidence(reg, close, entry, "quotes", now)
                )

    def test_share_class_sector_anchor_may_not_be_rewritten(self):
        reg, _, _, snap, _ = fixture()
        entry = next(r for r in reg["entries"] if r["kind"] == "sector")
        s = deepcopy(snap)
        panel = s["markets"]["us_stock"]
        hist = panel["sectors"][0]["series"]
        hist.append([TARGET, 135])
        panel["observation_date"] = TARGET
        s["retrieved_at"] = AFTER
        self.assertIsNone(trial.close_evidence(reg, s, entry, "markets", SEEN))
        s["as_of_cst"] = AFTER
        result = trial.close_evidence(reg, s, entry, "markets", SEEN)
        self.assertEqual(result["up"], 1)
        hist[-2][1] += 0.1
        self.assertNotIn("brier", trial.close_evidence(reg, s, entry, "markets", SEEN))

    def test_sealed_original_and_offline_rescoring(self):
        reg, model, quotes, snap, cal = fixture()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sources = {}
            for kind, value, folder in (
                ("model", model, trial.stocks.ARCHIVE),
                ("quotes", quotes, trial.quotes.DIR),
                ("markets", snap, trial.DIRECTORY / "inputs"),
            ):
                raw = trial.stocks.encode(value)
                sources[kind] = trial.digest(raw)
                path = root / folder / (sources[kind] + ".json")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            reg.update(
                version=1,
                method=trial.METHOD,
                status=trial.DRAFT,
                sources=sources,
                calendar=cal,
            )
            path = (
                root / trial.DIRECTORY / "registrations" / MARKET / (TARGET + ".json")
            )
            path.parent.mkdir(parents=True)
            raw = trial.stocks.encode(reg)
            path.write_bytes(raw)
            receipt = trial.receipt_path(root, MARKET, TARGET)
            receipt.parent.mkdir(parents=True)
            receipt.write_text(trial.digest(raw) + "\n")
            self.assertEqual(trial.verify_saved(root, now=SEEN)["n_registered"], 4)
            entry = next(r for r in reg["entries"] if r["kind"] == "stock")
            after = trial.stocks.encode(new_close(quotes, entry["base_close"] + 1))
            (root / trial.quotes.DIR / (trial.digest(after) + ".json")).write_bytes(
                after
            )
            # Isolate the full external snapshot schema from this minimal test fixture.
            with patch.object(
                trial.quotes, "evaluate", return_value=None
            ), patch.object(trial, "datetime", wraps=trial.datetime) as clock:
                clock.now.return_value = SEEN
                self.assertEqual(trial.resolve_all(root), 1)
                self.assertEqual(trial.resolve_all(root), 0)
            with self.assertRaisesRegex(ValueError, "晚于核验"):
                trial.verify_saved(root, now=trial.stamp(REGISTERED))
            result = trial.verify_saved(root, now=SEEN)
            self.assertEqual((result["n_resolved"], result["n_scored"]), (1, 1))
            receipt.write_text("changed")
            with self.assertRaisesRegex(ValueError, "首发摘要"):
                trial.verify_saved(root, now=SEEN)
            receipt.write_text(trial.digest(raw) + "\n")
            settled = trial.outcomes_path(root, reg)
            score = json.loads(settled.read_bytes())
            # 1-ULP cross-Python/libm rounding in brier score must be tolerated
            score_1ulp = dict(score, brier=score["brier"] + 1e-15)
            settled.write_bytes(trial.stocks.encode(score_1ulp))
            self.assertEqual(trial.verify_saved(root, now=SEEN)["n_scored"], 1)
            # Material tampering (>1e-12) must still be rejected
            score["brier"] += 1e-6
            settled.write_bytes(trial.stocks.encode(score))
            with self.assertRaisesRegex(ValueError, "分数"):
                trial.verify_saved(root, now=SEEN)

    def test_v1_archive_frozen_cli_refuses_new_register_and_shares_trial_clock(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from scripts.gir_core import trial_clock

        # Shared trial clock helpers are directly wired into v1
        self.assertTrue(trial.ARCHIVE_FROZEN_V1)
        self.assertIs(trial.stamp, trial_clock.stamp)
        self.assertIs(trial.next_session, trial_clock.next_session)
        self.assertIs(trial.issue_deadline, trial_clock.issue_deadline)
        self.assertIs(trial.settled_at, trial_clock.settled_at)

        # CLI refuses live register by default and directs callers to equity_challenger_trials.py
        err_buf = io.StringIO()
        with patch.object(trial, "register") as mock_reg, redirect_stderr(err_buf):
            with self.assertRaises(SystemExit) as cm:
                trial.main(["register"])
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(mock_reg.call_count, 0)
        self.assertIn("equity_challenger_trials.py", err_buf.getvalue())

        # Explicit --allow-legacy-v1-write permits legacy maintenance write
        out_buf = io.StringIO()
        stub_report = {"batches": [], "n_registered": 0, "n_resolved": 0, "n_scored": 0}
        with patch.object(trial, "register") as mock_reg, patch.object(
            trial, "verify_saved", return_value=stub_report
        ), redirect_stdout(out_buf):
            trial.main(["register", "--allow-legacy-v1-write"])
        self.assertEqual(mock_reg.call_count, 1)

        # Read-only verify works without any override flag
        verify_buf = io.StringIO()
        with patch.object(trial, "verify_saved", return_value=stub_report) as mock_ver, redirect_stdout(verify_buf):
            trial.main(["verify"])
        self.assertEqual(mock_ver.call_count, 1)
        self.assertIn('"n_registered": 0', verify_buf.getvalue())

        # --allow-legacy-v1-write is rejected on non-register subcommands
        for action in ("settle", "verify"):
            bad_err = io.StringIO()
            with redirect_stderr(bad_err):
                with self.assertRaises(SystemExit) as bad_cm:
                    trial.main([action, "--allow-legacy-v1-write"])
            self.assertEqual(bad_cm.exception.code, 2)
            self.assertIn("--allow-legacy-v1-write", bad_err.getvalue())


if __name__ == "__main__":
    unittest.main()

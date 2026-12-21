"""Negative and positive examples for executable gold budgets and publication evidence."""
from datetime import date, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gold.dual_track_inputs import replay_gold_inputs, verify_gold_budget
from scripts import lint_site, publish_site, run_realtime_evaluation
from scripts.gir_core.gold_authorization import (
    ENTRY_GATE_IDS, GOLD_ACTIVE_TIERS, GOLD_HALT_TIER,
    gold_buy_authorized, gold_dual_track_authorization, gold_snapshot_time,
    gold_left_track_a_clause_allowed,
)
from scripts.gir_core.gold_replay import (
    dual_track_receipt_paths, right_receipt_paths, verified_dual_track_receipts,
)

ROOT = Path(__file__).resolve().parents[1]
KEY = "2026-12-15_1800"
BOUND = dict(edition=KEY, cutoff="2026-12-15T19:10:00+08:00")


def opened():
    return {
        "edition_id": KEY, "as_of_short": "2026-12-15 19:05", "new_buy_allowed": True,
        "tier_code": "Tier 1", "tier1_passed": 4, "tier1_total": 4,
        "tier1_gates": [{"id": key, "passed": True} for key in ENTRY_GATE_IDS],
        "sge_same_ts_premium_rmb": 1.0, "vix_close": 20, "spread_2y_ff_bp": 15,
        "spot_gold_ny_close_usd": 4200, "spot_gold_live_usd": 3900, "spot_gold_2026_peak_usd": 5200,
        "pboc_gold_reserves_nov_2026": {"consecutive_months_added": 18},
        "gold_dual_track": {"status": "ok", "track_a_pct": 5, "track_b_pct": 2,
                            "effective_vol_ann_pct": 21, "tsmom_clipped": 0.5, "macro_factor": 0.7},
    }


class GoldExecutionTests(TestCase):
    def test_four_gates_still_require_momentum_and_no_breaker(self):
        original = opened()
        self.assertTrue(gold_buy_authorized(original, **BOUND))
        authorized = gold_dual_track_authorization(original, **BOUND)
        self.assertEqual(authorized["mode"], "dual_open")
        self.assertEqual(authorized["left_eligible_codes"], ["518660", "518850"])
        self.assertIn("30%+40%+30%", authorized["left_right_detail"]["combined_action"])
        self.assertIn("30%+45%+25%", authorized["left_right_detail"]["combined_action"])
        dt = original["gold_dual_track"]
        for alteration in (
            {"gold_dual_track": None}, {"sge_same_ts_premium_rmb": 25},
            {"vix_close": 35, "spread_2y_ff_bp": -100}, {"vix_close": 35, "spread_2y_ff_bp": 100},
            {"gold_dual_track": dt | {"effective_vol_ann_pct": 55}},
            {"gold_dual_track": dt | {"track_b_pct": 0}},
            {"gold_dual_track": dt | {"hard_halted": True}},
            {"gold_dual_track": dt | {"miners_right_locked": True}},
            {"gold_dual_track": dt | {"macro_factor": 0}},
            {"gold_dual_track": dt | {"tsmom_clipped": 0}},
            {"gold_dual_track": dt | {"tactical_buy_allowed": False}},
        ):
            sample = original | alteration
            with self.subTest(alteration=alteration):
                auth = gold_dual_track_authorization(sample, **BOUND)
                self.assertFalse(gold_buy_authorized(sample, **BOUND))
                self.assertFalse(auth["right_authorized"])
                self.assertTrue(auth["miners_right_locked"])
                self.assertEqual(auth["right_cap_pct"], 0)
                self.assertFalse(auth["left_right_detail"]["deep_pit_ladder"][2]["active"])

    def test_malformed_fields_and_missing_circuit_breaker_evidence(self):
        original = opened()
        samples = [original | {key: None} for key in ("vix_close", "sge_same_ts_premium_rmb", "spread_2y_ff_bp")]
        for key, upper in (("track_a_pct", 7), ("track_b_pct", 8), ("macro_factor", 1),
                           ("tsmom_clipped", 1), ("effective_vol_ann_pct", 55)):
            for value in (None, math.nan, math.inf, -math.inf, True, "0", -1, upper + 1):
                samples.append(original | {"gold_dual_track": original["gold_dual_track"] | {key: value}})
        for snapshot in samples:
            with self.subTest(snapshot=snapshot):
                auth = gold_dual_track_authorization(snapshot, **BOUND)
                self.assertTrue(auth["hard_halted"])
                self.assertEqual((auth["left_cap_pct"], auth["right_cap_pct"]), (0, 0))

    def test_window_boundaries_and_revision(self):
        for time, stop, ok in (("2026-12-15 17:55", "2026-12-15T17:55:00+08:00", True),
                               ("2026-12-15 18:00", "2026-12-16T00:00:00+08:00", True),
                               ("2026-12-15 17:54", "2026-12-15T18:01:00+08:00", False),
                               ("2026-12-15 19:00", "2026-12-16T00:00:01+08:00", False),
                               ("2025-12-15 18:02", "2025-12-15T19:05:00+08:00", False)):
            snap = opened() | {"as_of_short": time, "edition_id": KEY + "_r2"}
            self.assertEqual(gold_snapshot_time(snap, edition=snap["edition_id"], cutoff=stop) is not None, ok)
        self.assertFalse(gold_buy_authorized(snap, **BOUND))

    def test_publish_rejects_missing_receipt_and_budget_mismatch(self):
        snapshot = opened() | {"edition_id": KEY + "_r2"}
        with self.assertRaisesRegex(RuntimeError, "input_receipts"):
            publish_site._check_promotion_gate(
                ROOT, gold_snapshot=snapshot,
                market_state={"edition_id": snapshot["edition_id"], "as_of_cst": BOUND["cutoff"]},
            )
        self.assertIsNone(run_realtime_evaluation._evaluate_gold_dual_track_live({}, snapshot))

    def test_receipt_is_time_and_digest_bound_and_ignores_unfinished_quotes(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            def put(relative, content, suffix):
                digest = sha256(content).hexdigest()
                path = root / relative / (digest + suffix)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                return digest, path
            day = date(2026, 12, 14)
            clock = "2026-12-15T19:00:00+08:00"
            pairs = [[(day - timedelta(days=i)).isoformat(), 4200 - i] for i in range(250, -1, -1)]
            pairs.append(["2026-12-15", 100])
            doc = {"captured_at": clock, "daily": {"cmd_XAU": {"pairs": pairs, "received_at": clock}}}
            commodity, _ = put("equity/state/non_equity_commodities", json.dumps(doc).encode(), ".json")
            csv = "observation_date,DFII10\n" + "".join(
                f"{day - timedelta(days=i)},2.5\n" for i in range(2520, 0, -1)
            ) + f"{day},99.9\n"
            rates, path = put("gold/evidence", csv.encode(), ".csv")
            evidence = {"commodity_sha256": commodity, "dfii10_sha256": rates, "dfii10_received_at": clock}
            sample = opened() | {"edition_id": KEY + "_r2", "gvz_close": 21,
                                 "dfii10_fred_observation_date": day.isoformat(),
                                 "spot_gold_ny_close_date": day.isoformat(),
                                 "gold_dual_track": {"input_receipts": evidence}}
            model, prices, _ = replay_gold_inputs(root, sample)
            self.assertEqual(prices[-1], 4200)
            self.assertEqual(model["dfii10_lag1_pct"], 2.5)
            dt = sample["gold_dual_track"] | model
            for key in ("track_a_pct", "track_b_pct", "total_gold_cap_pct"):
                dt[key] = round(dt[key], 2)
            sample["gold_dual_track"] = dt
            verify_gold_budget(dt, model)
            self.assertEqual(run_realtime_evaluation._evaluate_gold_dual_track_live({}, sample, root=root), model)
            with self.assertRaisesRegex(ValueError, "macro_factor"):
                verify_gold_budget(dt | {"macro_factor": 0.1}, model)
            evidence["dfii10_received_at"] = "2026-12-15T19:05:01+08:00"
            with self.assertRaisesRegex(ValueError, "cutoff"):
                replay_gold_inputs(root, sample)
            evidence["dfii10_received_at"] = clock
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "digest"):
                replay_gold_inputs(root, sample)

    def test_unbounded_auth_fails_closed_unless_diagnostic_explicit(self):
        original = opened()
        self.assertEqual(GOLD_ACTIVE_TIERS, frozenset({"Tier 1", "Tier 2", "Tier 3"}))
        self.assertEqual(GOLD_HALT_TIER, "Tier 0")
        unbounded = gold_dual_track_authorization(original)
        self.assertFalse(unbounded["time_valid"])
        self.assertEqual(unbounded["mode"], "full_red_halt")
        self.assertTrue(unbounded["hard_halted"])
        self.assertFalse(unbounded["left_authorized"])
        self.assertFalse(unbounded["right_authorized"])
        self.assertEqual(unbounded["left_cap_pct"], 0.0)
        self.assertEqual(unbounded["right_cap_pct"], 0.0)

        diag = gold_dual_track_authorization(original, allow_unbounded_diagnostic=True)
        self.assertTrue(diag["time_valid"])
        self.assertEqual(diag["mode"], "dual_open")
        self.assertTrue(diag["left_authorized"])
        self.assertTrue(diag["right_authorized"])

    def test_left_base_only_pins_both_d1_receipts_in_gold_replay(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            def put(relative, content, suffix):
                digest = sha256(content).hexdigest()
                path = root / relative / (digest + suffix)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                return digest, path
            day = date(2026, 12, 14)
            clock = "2026-12-15T19:00:00+08:00"
            pairs = [[(day - timedelta(days=i)).isoformat(), 4200 - i] for i in range(250, -1, -1)]
            doc = {"captured_at": clock, "daily": {"cmd_XAU": {"pairs": pairs, "received_at": clock}}}
            commodity, _ = put("equity/state/non_equity_commodities", json.dumps(doc).encode(), ".json")
            csv = "observation_date,DFII10\n" + "".join(
                f"{day - timedelta(days=i)},2.5\n" for i in range(2520, 0, -1)
            )
            rates, csv_path = put("gold/evidence", csv.encode(), ".csv")
            evidence = {"commodity_sha256": commodity, "dfii10_sha256": rates, "dfii10_received_at": clock}
            market = {"edition_id": KEY + "_r2", "as_of_cst": BOUND["cutoff"]}
            sample = opened() | {
                "edition_id": KEY + "_r2",
                "tier_code": "Tier 0",
                "new_buy_allowed": False,
                "tier1_passed": 1,
                "gvz_close": 21,
                "dfii10_fred_observation_date": day.isoformat(),
                "spot_gold_ny_close_date": day.isoformat(),
                "gold_dual_track": {
                    "mode": "left_base_only",
                    "left_buy_allowed": True,
                    "right_buy_allowed": False,
                    "input_receipts": evidence,
                },
            }
            model, _, _ = replay_gold_inputs(root, sample)
            dt = sample["gold_dual_track"] | model
            for key in ("track_a_pct", "track_b_pct", "total_gold_cap_pct"):
                dt[key] = round(dt[key], 2)
            sample["gold_dual_track"] = dt

            paths = dual_track_receipt_paths(sample, market)
            self.assertEqual(set(paths.keys()), {"gold_d1_commodity", "gold_d1_dfii10"})
            self.assertEqual(right_receipt_paths(sample, market), {})
            self.assertEqual(right_receipt_paths(sample | {"new_buy_allowed": True}, market), paths)
            self.assertEqual(verified_dual_track_receipts(root, sample, market), paths)

            # Tampered DFII10 receipt MUST fail verification even under left_base_only!
            csv_path.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "digest"):
                verified_dual_track_receipts(root, sample, market)


class GoldProseTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", [str(ROOT / "gold")] + sys.path):
            import lint_readability
        cls.lint = lint_readability

    def test_draft_and_visible_risk_statement(self):
        for replacement in ("上限 6.99% 内分 3 批限价承接", "上限 3.27% 内分 3 批限价承接金矿股与",
                            "上限 50％ 内分 3 批限价承接", "上限 3.27% 内分 3 批限价承接金饰与"):
            clause = "空仓或轻仓者仅限在左侧实物黄金底仓（Track A）" + replacement + "低费实物黄金 ETF（518660 / 518850）"
            self.assertFalse(gold_left_track_a_clause_allowed(clause, allow_left_track_a=True, max_cap_pct=3.27))
            errs = []
            self.lint._scan_tier0_prose("risk_line", clause, errs, allow_left_track_a=True, max_cap_pct=3.27)
            self.assertTrue(errs)
            errs = []
            doc = lint_site.parse_html_file("daily/gold-latest.html", ROOT / "reader.html", f"<body><p>{clause}</p></body>")
            lint_site._check_gold_tier0_mutex(doc, errs, allow_gold_left_track_a=True, gold_left_cap_pct=3.27)
            self.assertTrue(errs)
        for other in ("518880", "159934", "GLD", "黄金联接", "一半资金"):
            self.assertFalse(gold_left_track_a_clause_allowed(
                f"左侧实物金ETF上限3.27%分批买入{other}", allow_left_track_a=True, max_cap_pct=3.27))

    def test_gate_numbers_are_verified_even_if_the_flags_are_correct(self):
        import re
        raw = (ROOT / "gold/daily/2026-12-15_1800_晚报_黄金深度研报.md").read_text()
        blocks = {key: [json.loads(value)] for key, value in
                  re.findall(r"<!-- (DAILY_[A-Z_]+) (\{.*?\}) -->", raw, re.S)}
        snap = opened() | {
            "tier_code": "Tier 0", "new_buy_allowed": False, "tier1_passed": 1,
            "daily_alert_level": "L1", "vix_live": 24.02, "dfii10_fred_official_pct": 2.79,
            "spot_gold_ny_close_usd": 3665.67, "tier1_gate4_threshold_usd": 3740.04,
            "spread_2y_ff_bp": 60, "spot_gold_2026_peak_usd": 5595.62,
        }
        snap["tier1_gates"] = [{"id": k, "passed": k == "vix"} for k in ENTRY_GATE_IDS]
        for index, value in ((2, "18:59 报89.02"), (3, "12/14 收8,665.67")):
            checks = blocks["DAILY_CHART_SWITCH"][0]["checks"]
            with patch.dict(checks[index], line1=value):
                errors = []
                self.lint._check_daily_verdict(blocks, snap, errors)
                self.assertTrue(any("图 3 读数冲突" in msg for msg in errors), errors)

    def test_visible_ledger_retains_original_caps_but_not_altered_caps(self):
        original = "左侧实物底仓上限 3.51% 分 3 批限价"
        with TemporaryDirectory() as tmp, patch.object(lint_site, "REPO_ROOT", Path(tmp)):
            source = Path(tmp) / "gold/daily/SCORECARD.md"
            source.parent.mkdir(parents=True)
            source.write_text(original)
            for clause, ok in ((original, True), (original.replace("3.51", "6.99"), False)):
                raw = f'<body><section id="gold-scorecard"><p>{clause}</p></section></body>'
                doc = lint_site.parse_html_file("scorecard.html", Path("scorecard.html"), raw)
                errors = []
                lint_site._check_gold_tier0_mutex(doc, errors, allow_gold_left_track_a=True, gold_left_cap_pct=3.27)
                self.assertEqual(not errors, ok)

    def test_settled_evidence_must_be_known_by_original_deadline(self):
        for stamp, legal in (("2026-12-16T10:00:00+00:00", True), ("2026-12-16T22:00:00+08:00", False),
                             ("2026-12-16T09:00:00", False), ("bad", False)):
            receipt = '<!-- GOLD_SETTLEMENT ' + json.dumps({"known_at": stamp}) + ' -->'
            errors = []
            self.lint._check_settlement_clock(["", "", "2026-12-16 18:00", receipt, "✅ 兑现"], errors)
            self.assertEqual(not errors, legal)

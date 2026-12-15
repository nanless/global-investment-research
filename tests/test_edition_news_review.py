"""Publication-time regressions for the policy calendar, market moves and exact replay."""

from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import edition_news_review as review, edition_research as research
from scripts import freeze_research_inputs as freeze, quote_sessions, review_evidence
from scripts.gir_core import events, news_materials
from scripts.gir_core.treasury_curve import treasury_curve_spreads
from scripts.models_v2.us_news_liquidity_engine import extract_us_quant_signals

EDITION = "2026-12-15_1800"
GOLD = "2026-12-15T19:05:00+08:00"
EQUITY = "2026-12-15T19:10:00+08:00"
SOURCE = "https://www.mfa.gov.cn/fyrbt_673021/202612/t20261215_12080229.shtml"


class NewsCutoffTests(unittest.TestCase):
    def setUp(self):
        self.brief = {"id": "politics", "date_cst": "2026-12-15", "time_cst": "17:45",
                      "source_url": SOURCE, "headline": "发布与知悉是两个不同的时点"}
        self.calendar = {"edition_id": EDITION, "as_of_cst": EQUITY, "policy_briefs": [self.brief]}

    def test_same_slot_late_or_unclocked_brief_never_enters_earlier_track(self):
        for clock in ({}, {"received_at": "2026-12-15T19:05:01+08:00"},
                      {"known_at": "2026-12-15T19:06:47+08:00"},
                      {"received_at": GOLD, "verified_at": EQUITY}):
            self.calendar["policy_briefs"] = [dict(self.brief, **clock)]
            self.assertFalse(events.policy_news(self.calendar, GOLD))
            self.assertEqual(len(events.policy_news(self.calendar, EQUITY)), 1)
            self.assertFalse(events.policy_news(self.calendar, EQUITY, purpose="direction"))
        self.calendar["policy_briefs"] = [dict(self.brief, received_at=GOLD)]
        self.assertEqual(len(events.policy_news(self.calendar, GOLD)), 1)
        self.calendar["policy_briefs"][0].pop("time_cst")
        self.assertEqual(events.policy_news(self.calendar, GOLD)[0]["time_precision"], "day")

    def test_preserve_original_bytes_for_rolling_pages(self):
        original = b"One version of a rolling announcement."
        receipt = dict(url=SOURCE, source_sha256=sha256(original).hexdigest(),
                       byte_length=len(original), received_at=GOLD)
        rel, raw = news_materials.encode_material(original, receipt, media="text")
        self.brief.update({k: v for k, v in receipt.items() if k != "url"}, receipt_sha256=rel.stem)
        self.assertEqual(news_materials.event_material_paths(self.calendar), [rel])
        self.assertEqual(len(events.policy_news(self.calendar, GOLD, material_reader={rel: raw}.__getitem__)), 1)
        self.assertFalse(events.policy_news(self.calendar, EQUITY, material_reader=lambda _: raw + b" "))
        self.brief["received_at"] = EQUITY
        with self.assertRaises(ValueError):
            news_materials.verify_brief_receipt(self.brief, lambda _: raw)

    def test_distinct_effective_rate_and_curve_sessions(self):
        fx = {"us2y_observation_date": "2026-12-11", "us2y_pct": 4.74,
              "effr_observation_date": "2026-12-11", "effr_pct": 4.14,
              "us2y_treasury_date": "2026-12-14", "us2y_treasury_official_pct": 4.72,
              "us10y_treasury_date": "2026-12-14", "us10y_pct": 4.86,
              "us30y_treasury_date": "2026-12-14", "us30y_pct": 5.24}
        state = {"as_of_cst": EQUITY, "cross_market_linkages": {"rates_fx_chain": fx}}
        _, output, _ = extract_us_quant_signals(state, {}, {}, date(2026, 12, 15))
        self.assertEqual([output[k] for k in ("spread_2s10s_bp", "spread_2s30s_bp", "spread_2y_effr_bp")],
                         [14.0, 52.0, 60.0])
        self.assertEqual(output["spread_2s10s_date"], "2026-12-14")
        fx["us2y_treasury_date"] = "2026-12-16"
        fx["effr_observation_date"] = "2026-12-10"
        self.assertTrue(all(value is None for value in treasury_curve_spreads(state, {}).values()))

    def test_distributor_close_never_implies_direct_verification(self):
        row = {"quote_status": "官收", "as_of": "2026-12-15 15:00 官收", "code": "000832"}
        for host, status in (("www.cnfin.com", "收盘参考"), ("stockanalysis.com", "收盘参考"),
                             ("www.csindex.com.cn", "官收")):
            row["source_url"] = f"https://{host}/index/000832"
            self.assertEqual(quote_sessions.snapshot_quote_timing(row, "a-share", EQUITY, []),
                             ("2026-12-15", status, None))
        row["official_pending"] = True
        self.assertEqual(quote_sessions.snapshot_quote_timing(row, "a-share", EQUITY, [])[1], "收盘参考")

    def test_weekend_and_non_us_markets(self):
        def index(code, day):
            return {"code": code, "observation_date": day, "change_pct": -2.5}
        state = {"as_of_cst": "2026-12-13T18:00:00+08:00",
                 "markets": {"us_stock": {"index_matrix": [index("SPX", "2026-12-11")]}},
                 "non_us_global_satellite": {"markets": [{"benchmarks": [
                     index("KS11", "2026-12-11"), index("TWII", "2026-12-11"), index("N225", "2026-12-10")]}]}}
        self.assertEqual({row["id"] for row in review.market_moves(state, {}, {}, {})},
                         {"non_us_global_satellite:TWII", "non_us_global_satellite:KS11", "us_stock:SPX"})

    def test_previous_publication_must_bind_the_original_manuscript(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            earlier = "2026-12-10_0730_r2"
            directory = root / "equity/state/editorial_forecasts" / earlier
            directory.mkdir(parents=True)
            prior = "2026-12-10T09:29:30+08:00"
            sealed = {"edition_id": earlier, "as_of_cst": prior, "sealed_at": "2026-12-10T09:55:00+08:00"}
            raw = freeze.encoded(sealed)
            (directory / "manuscripts.json").write_bytes(raw)
            release = {"edition_id": earlier, "public_at": "2026-12-10T10:05:00+08:00",
                       "proof": "https://api.github.com/repos/example/research/deployments/1/statuses/1",
                       "manuscripts_sha256": sha256(raw).hexdigest()}
            (directory / "deployment.json").write_bytes(freeze.encoded(release))
            self.assertIsNone(research.prior_publication(root, EDITION, datetime.fromisoformat(prior))[0])
            stop, paths = research.prior_publication(root, EDITION, datetime.fromisoformat(EQUITY))
            self.assertEqual(stop.isoformat(), prior)
            receipt = {"edition_id": EDITION, "files": {p.as_posix(): sha256((root / p).read_bytes()).hexdigest()
                                                       for p in paths}}
            seal = research._seal_path(root, EDITION)
            seal.parent.mkdir(parents=True)
            seal.write_bytes(freeze.encoded(receipt))
            with patch.object(review_evidence, "_read_bound_json", return_value={}):
                candidate = review_evidence._news_candidate(
                    EDITION, {"as_of_cst": EQUITY}, lambda p: (root / p).read_bytes(),
                    [seal.relative_to(root).as_posix()], {}, {})
            self.assertEqual(candidate["news_search_floor_cst"], prior)
            (directory / "manuscripts.json").write_bytes(raw + b" ")
            with self.assertRaises(ValueError):
                research.prior_publication(root, EDITION, datetime.fromisoformat(EQUITY))


class ExactReplayTests(unittest.TestCase):
    def test_bind_close_and_replay_exact_version_without_silent_substitution(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in freeze.MODEL_REQUIRED:
                rel = root / freeze.MODEL_FILES[name]
                rel.parent.mkdir(parents=True, exist_ok=True)
                rel.write_bytes(freeze.encoded({"edition_id": EDITION, "as_of_cst": EQUITY}))
            manifest = freeze.manifest_path(EDITION)
            groups = {name: freeze.missing("测试无观测") for name in freeze.GROUPS}
            raw = freeze.encoded({"schema_version": 1, "edition_id": EDITION, "as_of_cst": EQUITY,
                                  "frozen_at": "2026-12-15T19:11:00+08:00", "groups": groups})
            for ref in (manifest, freeze.object_path(freeze.digest(raw))):
                (root / ref).parent.mkdir(parents=True, exist_ok=True)
                (root / ref).write_bytes(raw)
            captured = datetime(2026, 12, 15, 11, 30, tzinfo=timezone.utc)
            with (patch.object(research, "datetime", wraps=datetime) as clock,
                  patch.object(research, "check_attempts"),
                  patch.object(research, "fingerprints", return_value={str(manifest): freeze.digest(raw)})):
                clock.now.return_value = captured
                research.bind(root, EDITION)
            seal = research._seal_path(root, EDITION).read_bytes()
            verified = freeze.replay_inputs(root, captured, edition_id=EDITION)
            self.assertEqual(verified["edition_id"], EDITION)
            self.assertIsNone(freeze.replay_inputs(root, GOLD, edition_id=EDITION))
            self.assertIsNone(freeze.replay_inputs(root, captured, edition_id=EDITION + "_r2"))
            report = freeze.replay_availability(root, EDITION, captured.isoformat())
            self.assertTrue(report["model"]["bound_to_seal"])
            self.assertEqual(report["observations"]["status"], "missing")
            self.assertEqual(research._seal_path(root, EDITION).read_bytes(), seal)
            state = root / freeze.MARKET_STATE
            state.write_bytes(freeze.encoded({**freeze.read_json(state), "changed": True}))
            later = captured.replace(minute=31)
            for path, content in freeze._model_version(root, later):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            selected = freeze.replay_inputs(root, later, edition_id=EDITION)
            self.assertEqual(verified["manifest_sha256"], selected["manifest_sha256"])
            self.assertNotIn("changed", selected["inputs"]["market_state"])
            next((root / freeze.MODEL_VERSIONS).glob("*-" + verified["manifest_sha256"] + ".json")).unlink()
            with self.assertRaisesRegex(ValueError, "当刊模型版本缺失"):
                freeze.replay_availability(root, EDITION, captured.isoformat())

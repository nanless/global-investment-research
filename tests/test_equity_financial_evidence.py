from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import freeze_research_inputs as freeze
from scripts.gir_core import news_materials
from scripts.models_v2 import equity_financial_evidence as evidence, news_liquidity_engine


ROOT = Path(__file__).resolve().parents[1]
LATER = "2026-12-04T00:25:00+08:00"


class EquityFinancialEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.doc = evidence.read_releases(ROOT)

    def test_real_sources_become_available_at_actual_receipt_microsecond(self):
        prior_cutoff = "2026-12-03T21:39:00+08:00"
        self.assertEqual(evidence.select_releases(self.doc, "a-share", prior_cutoff), {})
        self.assertEqual(evidence.select_releases(self.doc, "us-stock", prior_cutoff), {})
        self.assertEqual(list(evidence.select_releases(self.doc, "hk-stock", prior_cutoff)), ["hk-stock:00700.HK"])
        for row in self.doc["releases"]:
            received = datetime.fromisoformat(row["source"]["received_at"])
            before = (received - timedelta(microseconds=1)).isoformat()
            self.assertEqual(evidence.select_releases(self.doc, row["market"], before), {})
            at = evidence.select_releases(self.doc, row["market"], received.isoformat())
            self.assertEqual(list(at), [row["security"]])

    def test_actual_axes_preserve_growth_cash_and_business_specific_denominator(self):
        values = {row["security"]: evidence.fundamental_assessment(row) for row in self.doc["releases"]}
        tencent = values["hk-stock:00700.HK"]
        self.assertEqual((tencent["status"], tencent["revenue_yoy_pct"], tencent["profit_yoy_pct"],
                          tencent["profit_margin_change_pp"], tencent["cash_flow_yoy_pct"]),
                         ("mixed", 7.50, -6.93, -4.42, None))
        crm = values["us-stock:CRM"]
        self.assertEqual((crm["status"], crm["revenue_yoy_pct"], crm["profit_yoy_pct"], crm["cash_flow_yoy_pct"]),
                         ("mixed", 13.36, 21.44, -29.45))
        maotai = values["a-share:600519"]
        self.assertEqual((maotai["status"], maotai["revenue_yoy_pct"], maotai["cash_flow_yoy_pct"]),
                         ("mixed", 1.96, 120.07))
        self.assertIn("集团成员存款", maotai["cash_flow_exception"])

    def test_period_identity_and_competing_reports_fail_closed(self):
        row = self.doc["releases"][2]
        conflicting = {**row, "metrics": {**row["metrics"], "operating_profit": [2000, 1800]}}
        wrong_cik = {**row, "issuer_cik": 1045810}
        wrong_ticker = {**row, "security": "us-stock:NVDA"}
        unsynchronized = {**row, "period": {**row["period"], "prior_end": "2025-12-31"}}
        for rows in ([row, conflicting], [wrong_cik], [wrong_ticker], [unsynchronized]):
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    evidence.select_releases({"schema_version": 1, "releases": rows}, "us-stock", LATER)
        invalid_baseline = {**row, "metrics": {**row["metrics"], "revenue": [11000, 0]}}
        with self.assertRaises(ValueError):
            evidence.fundamental_assessment(invalid_baseline)
        maotai = self.doc["releases"][0]
        switched = {**maotai, "security": "a-share:600036",
                    "source": {**maotai["source"], "url": maotai["source"]["url"] + "?lang=zh"}}
        with self.assertRaisesRegex(ValueError, "证券身份"):
            evidence.select_releases({"schema_version": 1, "releases": [switched]}, "a-share", LATER)

    def test_small_sample_retains_explicit_denominators_without_signing_index(self):
        stocks = [
            {"code": "CRM", "sector_zh": "信息技术", "adjusted_mispricing_pct": 21, "new_buy_allowed": True},
            {"code": "AAPL", "sector_zh": "信息技术", "adjusted_mispricing_pct": 30, "new_buy_allowed": True},
        ]
        sectors = [{"sector_zh": "信息技术"}]
        indices = [{"code": "SPX"}, {"code": "VIX"}]
        coverage = evidence.add_equity_assessments(
            self.doc, "us-stock", LATER, None, {}, stocks, sectors, indices, {"SPX": {"信息技术": 0.3}},
        )
        self.assertEqual((coverage["securities_with_financials"], coverage["tracked_securities"]), (1, 2))
        self.assertEqual(stocks[0]["evidence_assessment"]["decision_basis"]["conclusion"], "conflicting_evidence")
        self.assertEqual(stocks[1]["evidence_assessment"]["decision_basis"]["conclusion"], "fundamentals_unresolved")
        self.assertIsNone(stocks[1]["evidence_assessment"]["fundamentals"].get("revenue_yoy_pct"))
        self.assertEqual(sectors[0]["evidence_assessment"]["fundamentals"]["coverage"], {
            "basis": "tracked_security_counts", "securities_with_financials": 1, "tracked_securities": 2,
            "mapped_securities": ["us-stock:CRM"],
        })
        result = indices[0]["evidence_assessment"]["fundamentals"]["coverage"]
        self.assertEqual(result["mapped_sectors"], ["信息技术"])
        self.assertIsNone(result["verified_constituent_weight_pct"])
        self.assertEqual(indices[1]["evidence_assessment"]["fundamentals"]["status"], "unavailable")

    def test_index_exposure_uses_dated_before_weights_and_expires_at_review(self):
        known = evidence._index_observations(self.doc, "hk-stock", datetime.fromisoformat(LATER))
        self.assertEqual({code: next(iter(rows.values()))["observed_constituent_weight_pct"]
                          for code, rows in known.items()}, {"HSI": 7.35, "HSCEI": 7.30, "HSTECH": 8.13})
        before = datetime.fromisoformat("2026-12-03T21:01:16.732939+08:00")
        self.assertEqual(evidence._index_observations(self.doc, "hk-stock", before), {})
        at = datetime.fromisoformat("2026-12-07T00:00:00+08:00")
        self.assertEqual(evidence._index_observations(self.doc, "hk-stock", at), {})
        wrong_index = {**self.doc["index_exposure_observations"][0], "index": "HSTECH"}
        with self.assertRaisesRegex(ValueError, "权重"):
            evidence._index_observations({"index_exposure_observations": [wrong_index]},
                                         "hk-stock", datetime.fromisoformat(LATER))

    def test_cash_calendar_half_day_and_actual_tencent_windows(self):
        tencent = self.doc["releases"][1]
        visible = "2026-12-03T21:39:00+08:00"
        row, published = evidence.select_releases(self.doc, "hk-stock", visible)[tencent["security"]]
        windows = evidence._new_report_event("hk-stock", row, published, datetime.fromisoformat(visible), None)
        self.assertEqual((windows["5"]["active"], windows["20"]["active"], windows["5"]["elapsed_sessions"]),
                         (False, True, 11))
        self.assertIsNone(windows["20"]["return_effect"])
        start = datetime.fromisoformat("2026-11-26T23:59:59-05:00")
        before = datetime.fromisoformat("2026-11-27T12:59:59.999999-05:00")
        exact = datetime.fromisoformat("2026-11-27T13:00:00-05:00")
        self.assertTrue(evidence._session_window("us-stock", start, before, None, 1)["active"])
        self.assertFalse(evidence._session_window("us-stock", start, exact, None, 1)["active"])

    def test_bound_continuing_policy_keeps_its_scope_after_release_window(self):
        source = "https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/example.html"
        quote = "持续经营许可的应用范围只限本文列出的证据主体。"
        raw = quote.encode()
        at = "2026-10-09T17:01:57+08:00"
        path, packed = news_materials.encode_material(raw, {
            "url": source, "received_at": at, "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
        }, media="text")
        event = {
            "event_id": "illustrative-persistent-policy", "revision": 1, "headline": "持续经营许可",
            "summary": quote, "source_url": source, "published_at": "2026-10-09T17:00:00+08:00",
            "received_at": at, "status": "effective", "source_kind": "authority", "affected_markets": ["hk_stock"],
            "effect": {"kind": "policy", "effective_at": at, "expires_at": None},
            "exposures": [{"instrument_id": "hk-stock:00700.HK", "mechanism": "指定主体",
                           "invalidation": "主管机关撤回许可", "direction": "up", "horizon_sessions": 5}],
        }
        material = {"schema_version": 1, "verified_at": at,
                    "documents": [{"role": "primary", "receipt_sha256": path.stem, "quote": quote}]}
        event["material"] = {**material, "binding_sha256": news_materials.binding_sha256(event, material)}
        policy = {"event_records": [event]}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(evidence._policy_exposures(policy, LATER, "hk-stock", None, evidence_root=root), {})
            (root / path.parent).mkdir(parents=True)
            (root / path).write_bytes(packed)
            result = evidence._policy_exposures(policy, LATER, "hk-stock", None, evidence_root=root)
            self.assertEqual(list(result), ["hk-stock:00700.HK"])
            item, = result["hk-stock:00700.HK"]
            self.assertEqual(item["kind"], "persistent_policy")
            self.assertFalse(item["windows"]["5"]["active"])
            self.assertIsNone(item["return_effect"])

    def test_old_archive_has_no_new_financial_material_from_checkout(self):
        found = freeze.replay_inputs(ROOT, "2026-12-02T17:38:42.948284Z")
        self.assertIsNone(found["inputs"]["equity_financial_releases"])
        missing = freeze.replay_material_reader(ROOT, found)
        with self.assertRaises(FileNotFoundError):
            missing(Path("equity/state/event_materials/example.json"))

    def test_whole_archive_does_not_capture_financials_before_last_input_arrives(self):
        visible = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        self.assertFalse(freeze._model_input_visible("equity_financial_releases", self.doc, visible))
        last = max(datetime.fromisoformat(row["source"]["received_at"]) for row in self.doc["releases"])
        self.assertFalse(freeze._model_input_visible("equity_financial_releases", self.doc,
                                                    last - timedelta(microseconds=1)))
        self.assertTrue(freeze._model_input_visible("equity_financial_releases", self.doc, last))

    def test_replayed_quote_requires_the_same_two_published_witnesses(self):
        cutoff = "2026-12-03T21:39:00+08:00"
        known = "2026-12-01T21:12:36+08:00"
        generated = "2026-12-01T19:32:32+08:00"
        edition = "2026-12-01_1130"
        selected = {"generated_at_cst": generated, "series": {"idx_sh000001": {
            "bars": [["2026-12-01", 3720, 3740, 3710, 3730]],
        }}}
        digest = sha256(freeze.encoded(selected)).hexdigest()
        proof = {"status": "published_archive", "edition": edition, "known_at": known,
                 "generated_at_cst": generated, "sha256": digest, "paths": ["snapshot", "witness", "shard"]}
        relative = "equity/state/klines/core.json"
        inputs = {
            "selected_shard:core_klines": selected,
            "selected_equity_quote_shards": {"as_of_cst": cutoff, "shards": {"core_klines": proof}},
            "quote_proof:snapshot": {"edition": edition, "files": {"assets/klines/core.json": digest}},
            "quote_proof:witness": {"edition": edition, "files": {relative: {"sha256": digest}}, "archived_at_cst": known},
        }
        capture = {"inputs": inputs, "source_sha256": {"selected_shard:core_klines": digest}}
        with TemporaryDirectory() as tmp:
            def load():
                return news_liquidity_engine.load_equity_model_shard(
                    Path(tmp), "core.json", cutoff, frozen_input=capture, frozen_key="core_klines",
                )
            self.assertEqual(load()["series"]["idx_sh000001"]["bars"][0][4], 3730)
            inputs["quote_proof:witness"]["files"][relative]["sha256"] = "a" * 64
            with self.assertRaisesRegex(ValueError, "发布见证"):
                load()

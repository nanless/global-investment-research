"""A-share repurchase notices require a reviewed execution or cancellation."""

from copy import deepcopy
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts.gir_core.events import event_record_error
from scripts.models_v2 import news_liquidity_engine as engine


ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "research/model-audits/2026-12-03-ashare-buyback-title-comparison.json"
NODE = "COMPANY_DIVIDEND_BUYBACK"


class AShareRepurchaseEvidenceTests(TestCase):
    def setUp(self):
        self.audit = json.loads(AUDIT.read_bytes())
        self.examples = self.audit["dated_case_receipts"]
        self.records = [row["event_record"] for row in self.examples]

    def test_three_real_index_entries_are_pending_without_the_original(self):
        pending = []
        docs = [{
            "key": row["event_record"]["share_repurchase"]["instrument_id"],
            "documents": [{
                "title": row["event_record"]["headline"], "at": row["index_at"],
                "url": row["event_record"]["source_url"],
            }],
        } for row in self.examples]
        shocks, log = engine.extract_company_disclosure_shocks(
            {"rows": docs}, date(2026, 12, 2), pending_buybacks=pending
        )
        self.assertEqual(shocks, {})
        self.assertEqual(log, [])
        self.assertEqual([row["code"] for row in pending], ["300240", "300308", "300502"])

    def test_repurchase_titles_cannot_enter_other_stock_nodes(self):
        titles = (
            "拟终止回购股份的提示性公告",
            "关于回购股份供员工持股计划之非交易过户完成",
            "关于回购并注销限制性股票",
            "关于中期分红派息实施的公告",
            "中国人民银行公开市场逆回购操作进展",
        )
        pending = []
        documents = [{"title": title, "at": "2026-12-02T17:00:00+08:00"} for title in titles]
        shocks, log = engine.extract_company_disclosure_shocks(
            {"rows": [{"key": "a-share:300308", "documents": documents}]},
            date(2026, 12, 2), pending_buybacks=pending,
        )
        self.assertEqual([row["title"] for row in pending], list(titles[:3]))
        self.assertEqual(len(shocks["300308"]), 1)
        self.assertEqual(log[0]["label_zh"], titles[3])

    def test_policy_reverse_repo_keeps_its_liquidity_signal(self):
        item = {
            "headline": "中国人民银行公开市场开展7天期逆回购净投放",
            "region": "CN", "date_cst": "2026-12-02", "status": "confirmed",
        }
        global_shocks, stocks, etfs = engine.classify_single_news_item(item, date(2026, 12, 2))
        self.assertIn("CN_INTERBANK_LIQUIDITY", {row["node_id"] for row in global_shocks})
        self.assertEqual((stocks, etfs), ({}, {}))

    def test_facts_first_qualify_on_actual_receipt_and_keep_the_distinct_purposes(self):
        for item in self.records:
            with self.subTest(instrument=item["share_repurchase"]["instrument_id"]):
                self.assertIsNone(event_record_error(item))
                known = datetime.fromisoformat(item["received_at"])
                early = (known - timedelta(microseconds=1)).isoformat()
                self.assertEqual(engine._reviewed_ashare_repurchases([item], early, date(2026, 12, 3)), ({}, []))
                shocks, reviewed = engine._reviewed_ashare_repurchases(
                    [item], known.isoformat(), date(2026, 12, 3)
                )
                self.assertEqual(shocks, {})
                self.assertEqual(len(reviewed), 1)
                self.assertIsNone(reviewed[0]["cancelled_shares"])
                for field in ("repurchased_shares", "purpose", "document_sha256"):
                    self.assertEqual(reviewed[0][field], item["share_repurchase"][field])
        values = [(r["share_repurchase"]["repurchased_shares"], r["share_repurchase"]["purpose"]) for r in self.records]
        self.assertEqual(values, [(0, "employee_plan"), (99162, "mixed"), (4278253, "employee_plan")])

    def test_confirmed_cancellation_requires_signed_exposure_and_deduplicates_original(self):
        hypothesis = deepcopy(self.records[2])
        hypothesis["headline"] = "测试夹具：股份已实际注销"
        hypothesis["share_repurchase"].update(cancelled_shares=25, purpose="capital_reduction")
        exposure = {
            "instrument_id": "a-share:300502", "mechanism": "已核原件证明已注销",
            "direction": "down", "invalidation": "原注销登记撤回", "horizon_sessions": 5,
        }
        hypothesis["exposures"] = [exposure]
        duplicate = {**hypothesis, "event_id": "test-second-reference"}
        cutoff = hypothesis["received_at"]
        shocks, reviewed = engine._reviewed_ashare_repurchases([hypothesis, duplicate], cutoff, date(2026, 12, 3))
        self.assertEqual(len(reviewed), 1)
        self.assertEqual(len(shocks["300502"]), 1)
        self.assertEqual(shocks["300502"][0]["node_id"], NODE)
        self.assertLess(shocks["300502"][0]["intensity"], 0)
        self.assertEqual(engine._reviewed_ashare_repurchases(
            [hypothesis, duplicate], cutoff, date(2026, 12, 3), direction_events={},
        )[0], {})
        exposure["instrument_id"] = "a-share:300308"
        self.assertEqual(engine._reviewed_ashare_repurchases([hypothesis], cutoff, date(2026, 12, 3))[0], {})

    def test_conflicting_duplicate_reviews_hold_the_direction_independent_of_order(self):
        down = deepcopy(self.records[2])
        down["share_repurchase"].update(cancelled_shares=25, purpose="capital_reduction")
        down["exposures"] = [{
            "instrument_id": "a-share:300502", "mechanism": "测试夹具的估值变化",
            "direction": "down", "invalidation": "登记状态改变", "horizon_sessions": 5,
        }]
        up = deepcopy(down)
        up["event_id"] = "test-conflicting-duplicate"
        up["exposures"][0]["direction"] = "up"
        left = engine._reviewed_ashare_repurchases([down, up], down["received_at"], date(2026, 12, 3))
        right = engine._reviewed_ashare_repurchases([up, down], down["received_at"], date(2026, 12, 3))
        self.assertEqual(left, right)
        self.assertEqual(left[0], {})
        self.assertEqual(left[1][0]["status"], "conflicting_reviews")
        self.assertEqual(set(left[1][0]["event_ids"]), {down["event_id"], up["event_id"]})

    def test_invalid_evidence_and_later_withdrawn_revisions_cannot_be_used(self):
        sample = deepcopy(self.records[2])
        for field, invalid in (("document_sha256", "bad"), ("repurchased_shares", True), ("cancelled_shares", 10**9)):
            with self.subTest(field=field):
                broken = {**sample, "share_repurchase": {**sample["share_repurchase"], field: invalid}}
                self.assertIsNotNone(event_record_error(broken))
                self.assertEqual(engine._reviewed_ashare_repurchases(
                    [broken], sample["received_at"], date(2026, 12, 3)
                ), ({}, []))
        withdrawal = {key: value for key, value in sample.items() if key != "share_repurchase"}
        withdrawal.update(status="withdrawn", revision=2)
        self.assertEqual(engine._reviewed_ashare_repurchases(
            [sample, withdrawal], sample["received_at"], date(2026, 12, 3)
        ), ({}, []))

    def test_normal_model_replaces_pending_links_when_reviewed_bodies_arrive(self):
        state = ROOT / "equity/state"
        market_path = state / "market_state.json"
        policy_path = state / "policy_calendar.json"
        market = json.loads(market_path.read_bytes())
        policy = json.loads(policy_path.read_bytes())
        market.update(as_of_cst=self.audit["model_cutoff"], edition_id=self.audit["edition"])
        policy["event_records"] = self.records
        overrides = {market_path: json.dumps(market), policy_path: json.dumps(policy)}
        read_text = Path.read_text
        cutoff = max(row["received_at"] for row in self.records)
        with patch.object(Path, "read_text", new=lambda path, *args, **kwargs: (
            overrides[path] if path in overrides else read_text(path, *args, **kwargs)
        )):
            early = engine.build_active_causal_state(ROOT)
            later = engine.build_active_causal_state(ROOT, as_of_override=cutoff)

        before = early["buyback_disclosure_audit"]
        after = later["buyback_disclosure_audit"]
        self.assertFalse(before["reviewed"])
        actual = {entry["source_url"] for entry in after["reviewed"]}
        self.assertEqual(actual, {entry["source_url"] for entry in self.records})
        reviewed_live = {entry["source_url"] for entry in self.records if "300240" not in entry["event_id"]}
        self.assertTrue(reviewed_live <= {row["url"] for row in before["pending"]})
        self.assertTrue(reviewed_live.isdisjoint(row["url"] for row in after["pending"]))
        for code in ("300240", "300308", "300502"):
            self.assertFalse(any(row["url"] in actual for row in later["stock_direct_shocks"].get(code, ())))

    def test_real_archived_moutai_policy_brief_keeps_its_named_watch(self):
        proof = self.audit["legacy_policy_replay"]
        market_path = ROOT / "equity/state/market_state.json"
        policy_path = ROOT / "equity/state/policy_calendar.json"
        market = json.loads(market_path.read_bytes())
        market.update(as_of_cst=proof["calendar_cutoff"], edition_id=proof["edition"])
        policy = {"as_of_cst": proof["calendar_cutoff"], "policy_briefs": [proof["event_record"]]}
        overrides = {market_path: json.dumps(market), policy_path: json.dumps(policy)}
        read_text = Path.read_text
        with patch.object(Path, "read_text", new=lambda path, *args, **kwargs: (
            overrides[path] if path in overrides else read_text(path, *args, **kwargs)
        )):
            state = engine.build_active_causal_state(ROOT)
        observed = [
            shock for shock in state["stock_direct_shocks"]["600519"]
            if shock["source_id"] == proof["event_record"]["id"]
        ]
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]["node_id"], proof["stock_direct_shocks"][0]["node_id"])
        self.assertGreater(observed[0]["intensity"], 0)
        self.assertTrue(observed[0]["vol_only"])
        self.assertEqual(observed[0]["haircut_pct"], 0.0)

    def test_unstructured_pending_repurchase_cannot_trigger_moutai_dividend(self):
        state = ROOT / "equity/state"
        market_path = state / "market_state.json"
        market = json.loads(market_path.read_bytes())
        market.update(as_of_cst=self.audit["model_cutoff"], edition_id=self.audit["edition"])
        notice = {
            "id": "unverified-moutai-repurchase",
            "headline": "贵州茅台董事会拟审议回购股份",
            "date_cst": "2026-12-02",
            "published_at": "2026-12-02T17:00:00+08:00",
        }
        read_text = Path.read_text
        with patch.object(Path, "read_text", new=lambda path, *args, **kwargs: (
            json.dumps(market) if path == market_path else read_text(path, *args, **kwargs)
        )):
            expected = engine.build_active_causal_state(ROOT)
            for event in (notice, {**notice, "status": "pending"}):
                self.assertEqual(engine.build_active_causal_state(ROOT, extra_news=[event]), expected)

    def test_repurchase_phrases_and_later_clauses_cannot_turn_into_dividend(self):
        events = [
            {"headline": "贵州茅台董事会通过回购方案，本公告不涉及分红"},
            {"headline": "贵州茅台董事会通过回购方案，回购资金不影响既有分红"},
            {"headline": "贵州茅台董事会通过回购方案", "summary": "董事会拟推出现金分红"},
            {"headline": "贵州茅台董事会通过回购方案本公告不涉及现金分红"},
            {"headline": "贵州茅台董事会拟批准派发中期分红"},
        ]
        for event in events:
            with self.subTest(event=event):
                global_shocks, stock_shocks, _ = engine.classify_single_news_item(
                    event, date(2026, 12, 2), from_policy_calendar=True,
                )
                self.assertNotIn("600519", stock_shocks)
                self.assertTrue(all(shock["node_id"] != NODE for shock in global_shocks))

    def test_unstructured_scenario_cannot_supply_an_editorial_dividend(self):
        proof = self.audit["legacy_policy_replay"]
        market_path = ROOT / "equity/state/market_state.json"
        market = json.loads(market_path.read_bytes())
        market.update(as_of_cst=proof["calendar_cutoff"], edition_id=proof["edition"])
        read_text = Path.read_text
        with patch.object(Path, "read_text", new=lambda path, *args, **kwargs: (
            json.dumps(market) if path == market_path else read_text(path, *args, **kwargs)
        )):
            self.assertEqual(
                engine.build_active_causal_state(ROOT, extra_news=[proof["event_record"]]),
                engine.build_active_causal_state(ROOT),
            )

    def test_unverified_scenario_cannot_enter_reviewed_news_path(self):
        sample = deepcopy(self.records[2])
        sample.update(
            headline="贵州茅台回购情景", published_at="2026-12-02T10:00:00+08:00",
            received_at="2026-12-02T10:01:00+08:00"
        )
        sample["share_repurchase"].update(instrument_id="a-share:600519", cancelled_shares=25)
        self.assertEqual(
            engine.build_active_causal_state(ROOT, extra_news=[sample]),
            engine.build_active_causal_state(ROOT),
        )

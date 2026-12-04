from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from scripts import asset_research_brief as brief


class CurrentAssetResearchTests(unittest.TestCase):
    def setUp(self):
        self.registry = {
            "hk-stock:01810.HK": {"id": "hk-stock:01810.HK", "kind": "stock", "venue": "hk-stock"},
            "us-stock:CRM": {"id": "us-stock:CRM", "kind": "stock", "venue": "us-stock"},
        }
        self.exposure = {
            "asset_id": "hk-stock:01810.HK", "valuation": "现金和股数分开", "evaluation": "尚未注销",
            "forecast": "下一次披露", "target": "已发行股数", "horizon": "下一次股本披露",
        }
        self.packet = {
            "research_cutoff": "2026-12-04T14:00:00+08:00",
            "sources": {
                "notice": {"received_at": "2026-12-04T09:00:00+08:00", "url": "https://example.com/filing", "label": "公告", "role": "principal"},
                "quote": {"received_at": "2026-12-04T14:00:00+08:00", "url": "https://example.com/price", "label": "行情", "role": "quote"},
            },
            "events": [{"id": "official-share-decision", "title": "股票交易说明", "markets": ["hk-stock"],
                        "published_at": "2026-12-04T08:00:00+08:00", "summary": "实收后分段",
                        "source_ids": ["notice", "quote"], "exposures": [self.exposure]}],
        }

    def test_quote_does_not_let_late_publication_override_notice_clock(self):
        self.packet["events"][0]["published_at"] = "2026-12-04T09:00:00.000001+08:00"
        with self.assertRaisesRegex(ValueError, "公布时间"):
            brief._current_events([self.packet], self.registry)

    def test_exposure_cannot_override_provenance_or_assign_another_market_direction(self):
        self.exposure["url"] = "https://wrong.example/filing"
        with self.assertRaisesRegex(ValueError, "关系字段"):
            brief._current_events([self.packet], self.registry)
        del self.exposure["url"]
        self.exposure["asset_id"] = "us-stock:CRM"
        with self.assertRaisesRegex(ValueError, "作用市场"):
            brief._current_events([self.packet], self.registry)
        self.exposure["role"] = "comparison"
        _, assets = brief._current_events([self.packet], self.registry)
        self.assertEqual(assets["us-stock:CRM"][0]["status"], "仅作对照 · 不登记方向")

    def test_increment_preserves_prior_events_and_withdrawals_are_explicit(self):
        addition = deepcopy(self.packet)
        addition["events"][0]["id"] = "another-reviewed-event"
        later = {"events": [], "withdrawn_events": ["official-share-decision"]}
        events, _ = brief._current_events([self.packet, addition], self.registry)
        self.assertEqual(len(events), 2)
        active, _ = brief._current_events([self.packet, addition, later], self.registry)
        self.assertEqual([row["id"] for row in active], ["another-reviewed-event"])
        with self.assertRaisesRegex(ValueError, "明确登记修订"):
            brief._current_events([self.packet, self.packet], self.registry)

    def test_late_or_corrupted_receipt_is_not_admitted(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            (directory / "materials").mkdir()
            packet_path = directory / "packet.json"
            raw = b"captured official filing"
            fingerprint = sha256(raw).hexdigest()
            asset = self.packet["sources"]["notice"]
            asset.update(size=len(raw), sha256=fingerprint)
            self.packet["sources"].pop("quote")
            packet_path.write_text(json.dumps(self.packet))
            blob = directory / "materials" / f"{fingerprint}.gz"
            blob.write_bytes(gzip.compress(raw))
            visible = brief._instant(self.packet["research_cutoff"])
            self.assertEqual(brief._read_packet(directory, packet_path, visible), self.packet)
            self.assertIsNone(brief._read_packet(directory, packet_path, brief._instant("2026-12-04T13:59:59+08:00")))
            blob.write_bytes(gzip.compress(b"not the filing"))
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                brief._read_packet(directory, packet_path, visible)

    def test_fund_missing_same_date_never_publishes_proxy_as_quote_gap(self):
        asset = {"kind": "lof", "fund_receipts": {}}
        row = {"status": "native_row_emitted", "valuation_values": {"adjusted_mispricing_pct": 7.73}}
        audit = {"model_rows": [row], "registered_trials": []}
        moment = brief._instant("2026-12-04T14:00:00+08:00")
        self.assertEqual(brief._outputs(asset, audit, [], moment)["valuation"]["value"], None)
        asset["fund_receipts"]["latest_session_comparison"] = {"day": "2026-12-04", "premium_pct": -0.88}
        self.assertEqual(brief._outputs(asset, audit, [], moment)["valuation"]["value"], "-0.88%")

    def test_unavailable_zero_score_and_old_quote_are_not_current_assessments(self):
        moment = brief._instant("2026-12-04T14:00:00+08:00")
        channel = {"kind": "channel"}
        unavailable = {"status": "native_row_emitted", "valuation_values": {"score": 0.0, "score_available": False}}
        result = brief._outputs(channel, {"model_rows": [unavailable]}, [], moment)
        self.assertIsNone(result["valuation"]["value"])
        self.assertIsNone(result["evaluation"]["value"])
        unavailable["valuation_values"]["score_available"] = True
        self.assertEqual(brief._outputs(channel, {"model_rows": [unavailable]}, [], moment)["evaluation"]["value"], "0 分")
        stale = {"status": "native_row_emitted", "valuation_values": {"adjusted_mispricing_pct": -8.28},
                 "evidence_assessment": {"price_evidence": {"valuation_status": "stale"}}}
        self.assertEqual(brief._outputs({"kind": "stock"}, {"model_rows": [stale]}, [], moment)["valuation"]["value"], None)

    def test_pending_forecast_without_native_model_remains_registered(self):
        moment = brief._instant("2026-12-04T14:00:00+08:00")
        audit = {"model_rows": [], "registered_trials": [{"status": "pending"}]}
        self.assertEqual(brief._outputs({"kind": "rate"}, audit, [], moment)["forecast"]["status"], "已登记待结")

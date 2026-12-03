from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import asset_news_matrix as matrix
from scripts.gir_core.news_materials import binding_sha256, encode_material


ROOT = Path(__file__).resolve().parents[1]


class AssetNewsMatrixTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inventory = matrix.build_matrix(ROOT, include_models=False)
        cls.rows = {row["id"]: row for row in cls.inventory["assets"]}

    def test_inventory_preserves_proxy_listing_and_rate_identities(self):
        manifest = matrix.read(ROOT, matrix.STATE / "klines/manifest.json")
        self.assertEqual({row["kline"]["id"] for row in self.rows.values() if "kline" in row},
                         {item["id"] for item in manifest["catalog"]})
        self.assertEqual(self.rows.get("fund:us-stock:IWM", {}).get("proxy_for"), "idx_RUT")
        self.assertIn("idx_RUT", self.rows)
        self.assertIn("rates:us_2Y", self.rows["rate_US2Y"]["aliases"])
        self.assertIn("rates:fx_USDCNY", self.rows["series:rates:fx_USDCNY"]["aliases"])
        self.assertIn("fx_USDCNY", self.rows)
        self.assertIn("series:rates:fix_USDCNY", self.rows)
        self.assertIn("fund:a-share:164824", self.rows)
        self.assertIn("channel:reverse_repo", self.rows)

    def test_cached_evaluation_uses_same_registration_without_running_model(self):
        current = self.inventory
        evaluation = {
            "edition_id": current["edition_id"], "snapshot_cutoff_cst": current["as_of_cst"],
            "ashare_panoramic": {"indices_12": [{
                "code": "000001", "kline_id": "idx_sh000001", "close": 3000,
                "evidence_assessment": {"fundamentals": {"status": "partial_coverage"}},
            }]},
        }
        def unexpected(*args, **kwargs):
            raise AssertionError("unexpected new evaluation")

        with patch.object(matrix.ashare_valuation, "evaluate_ashare_panoramic", new=unexpected):
            cached = matrix.build_matrix(ROOT, realtime_eval=evaluation, include_models=False)
        rows = {row["id"]: row for row in cached["assets"]}
        self.assertEqual(rows.keys(), self.rows.keys())
        self.assertEqual(cached["models"]["ashare"]["status"], "ok")
        self.assertEqual(cached["models"]["hk"]["status"], "unavailable")
        outcome, = rows["idx_sh000001"]["models"]["ashare"]
        self.assertEqual(outcome["evidence_assessment"]["fundamentals"]["status"], "partial_coverage")
        self.assertEqual(current["models"]["hk"]["status"], "not_run")

    def test_cached_evaluation_rejects_other_cutoff(self):
        candidate = {"edition_id": self.inventory["edition_id"], "snapshot_cutoff_cst": "2026-11-01T18:30:00+08:00"}
        with self.assertRaisesRegex(ValueError, "期号或截点不一致"):
            matrix.build_matrix(ROOT, realtime_eval=candidate, include_models=False)

    def test_decorated_editorial_event_retains_its_verified_asset_mapping(self):
        cutoff = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        received = "2026-12-03T21:28:00+08:00"
        published = "2026-12-03T21:27:00+08:00"
        url = "https://www.eia.gov/petroleum/supply/weekly/"
        quote = "测试材料：港口公布油轮航道暂停开放，新装运暂缓。"
        raw = f"油轮航道暂停开放\n港口原始发布\n{quote}".encode()
        path, content = encode_material(raw, {
            "received_at": received, "url": url, "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
        }, media="text")
        event = {
            "event_id": "fixture-horizon", "revision": 1, "headline": "油轮航道暂停开放", "summary": "港口原始发布",
            "source_kind": "authority", "status": "confirmed", "source_url": url,
            "published_at": published, "received_at": received,
            "confirmed_action": {"type": "transport_disruption", "occurred_at": published},
            "effect": {"kind": "policy", "effective_at": published, "expires_at": None},
            "affected_markets": ["commodity_etfs"],
            "exposures": [{"instrument_id": "cmd_OIL", "direction": "up", "horizon_sessions": 7,
                           "mechanism": "交割运输暂缓", "invalidation": "航道恢复"}],
        }
        material = {"schema_version": 1, "verified_at": received,
                    "documents": [{"role": "primary", "receipt_sha256": path.stem, "quote": quote}]}
        material["binding_sha256"] = binding_sha256(event, material)
        event["material"] = material
        with TemporaryDirectory() as folder:
            root = Path(folder)
            destination = root / path
            destination.parent.mkdir(parents=True)
            destination.write_bytes(content)
            rows = {"cmd_OIL": {"aliases": []}}
            _, unmatched = matrix.market_leads(root, rows, "2026-12-03_1800", cutoff, {"event_records": [event]})
            item, = rows["cmd_OIL"]["structured_news_exposures"]
        self.assertEqual(unmatched, [])
        self.assertTrue(item["direction_eligible"])
        self.assertEqual(item["material_receipt_sha256"], path.stem)

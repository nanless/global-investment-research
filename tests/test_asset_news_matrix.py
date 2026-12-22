from datetime import datetime, timedelta
from hashlib import sha256
import json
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

    def test_fund_economic_exposure_does_not_supply_trading_or_sales_status(self):
        india = self.rows["fund:a-share:164824"]
        london = self.rows["fund:uk-stock:IB01"]
        self.assertEqual(india["fund_exposure"]["listing_market"], "a-share")
        self.assertEqual(india["fund_exposure"]["economic_region"], "apac_em")
        self.assertEqual(india["fund_execution"]["exchange"], "szse")
        self.assertFalse(india["fund_execution"]["secondary_trading"]["open_verified"])
        original_catalogue = matrix.read(ROOT, matrix.STATE / "etf_universe.json")["etfs"]
        fund = next(item for item in original_catalogue if item["code"] == "164824")
        first = datetime.fromisoformat("2026-12-04T00:34:02.052708+08:00")
        earlier = matrix.fund_exposure(ROOT, fund, "a-share", first - timedelta(microseconds=1))
        at = matrix.fund_exposure(ROOT, fund, "a-share", first)
        self.assertFalse(earlier["product_events"])
        self.assertEqual(at["product_events"][0]["status"], "expired")
        self.assertEqual(at["disclosed_holdings"]["day"], "2026-09-30")
        self.assertFalse(at["weighted_holdings_verified"])
        self.assertEqual(london["fund_exposure"]["economic_region"], "us")
        self.assertEqual(london["fund_execution"]["exchange"], "lse")
        for code in ("968082", "968021"):
            row = self.rows[f"fund:cn-otc:{code}"]
            self.assertEqual(row["identity_status"], "catalogue_only")
            self.assertEqual(row["fund_execution"]["retail_sales"]["status"], "not_verified")

    def test_rate_provenance_distinguishes_distribution_and_derived_values(self):
        first = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        archive = matrix.non_equity_rates.settlement_observations(ROOT, known_at=first, include_observation_receipts=True)
        archive_before = matrix.non_equity_rates.settlement_observations(ROOT, known_at=first, include_curve_receipts=True)
        self.assertEqual(archive["series"], archive_before["series"])
        rows = {}
        matrix.add_rate_receipts(rows, archive)
        dxy = rows["series:rates:live_dxy"]
        self.assertNotIn("official_rate_series", dxy)
        self.assertEqual(dxy["rate_series_evidence"]["source_class"], "distributor")
        self.assertEqual(dxy["rate_series_evidence"]["observation_receipt"]["url"],
                         "https://hq.sinajs.cn/list=fx_susdcnh,DINIW")
        self.assertIn("latest_row_receipt", rows["series:rates:fx_EURUSD"]["official_rate_series"])
        spread = rows["series:rates:cn_us_10y"]["rate_series_evidence"]["observation_receipt"]
        self.assertEqual(spread["source_class"], "derived")
        self.assertEqual(len(spread["components"]), 2)
        self.assertTrue(all(item["observation_date"] == spread["observation_date"] for item in spread["components"]))

    def test_edition_revision_only_visible_from_its_exact_receipt(self):
        edition = "2026-12-03_1800"
        end = datetime.fromisoformat("2026-12-03T18:30:00+08:00")
        with TemporaryDirectory() as directory:
            folder = Path(directory) / edition
            folder.mkdir()

            def write(pointer, stamp, issue, **extra):
                packet = {"edition": edition, "captured_at": stamp.isoformat(),
                          "window_start": (end - timedelta(days=1)).isoformat(), "window_end": end.isoformat(),
                          "rows": [{"key": "hk-stock:00700.HK", "status": "unavailable", "documents": [], "issue": issue}],
                          **extra}
                raw = json.dumps(packet).encode()
                digest = sha256(raw).hexdigest()
                (folder / f"{digest}.json").write_bytes(raw)
                (folder / pointer).write_text(json.dumps({"sha256": digest}))
                return digest

            original = write("latest.json", end, "source_unavailable")
            received = end + timedelta(hours=1)
            revision = write("revision.json", received, "source_retried", previous_sha256=original)
            self.assertEqual(matrix.edition_disclosures.read_as_of(folder, received - timedelta(microseconds=1))[0], original)
            self.assertEqual(matrix.edition_disclosures.read_as_of(folder, received)[0], revision)
            (folder / f"{revision}.json").write_text("invalid")
            self.assertEqual(matrix.edition_disclosures.read_as_of(folder, received - timedelta(microseconds=1))[0], original)
            write("revision.json", received, "unrelated_packet")
            self.assertEqual(matrix.edition_disclosures.read_as_of(folder, received)[0], original)

    def test_specialized_fund_uses_real_previous_archive_before_latest(self):
        from shutil import copyfile

        before = "001bff57ad2cec4b7ee737056f28d8c3531473c8a09b16da9f75fa105ef9c87f"
        after = "b051a13f94e3eca546049774b1c79457d05748b70f02fe4b226552a745483f31"
        funds = matrix.non_equity_funds
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / funds.DIR
            folder.mkdir(parents=True)
            for digest in (before, after):
                name = f"{digest}.json"
                copyfile(ROOT / funds.DIR / name, folder / name)
            (folder / "latest.json").write_text(json.dumps({"sha256": after}))
            next_capture = datetime.fromisoformat(funds.read_frozen(root, after)["captured_at"])
            orphan = json.dumps({"captured_at": (next_capture - timedelta(seconds=1)).isoformat()}).encode()
            (folder / f"{sha256(orphan).hexdigest()}.json").write_bytes(orphan)
            incomplete = {**funds.read_frozen(root, after), "rows": [],
                          "quote_cutoff": (next_capture - timedelta(seconds=1)).isoformat(),
                          "captured_at": (next_capture - timedelta(microseconds=2)).isoformat()}
            raw = json.dumps(incomplete).encode()
            (folder / f"{sha256(raw).hexdigest()}.json").write_bytes(raw)
            rows = {}
            matrix.add_specialized_fund_coverage(rows, root, next_capture - timedelta(microseconds=1))
            self.assertEqual(len(rows), 47)
            self.assertTrue(all(row["specialized_fund_study"]["packet_sha256"] == before for row in rows.values()))
            self.assertEqual(funds.read_as_of(root, next_capture)[0], after)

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

    def test_sector_drivers_v2_cutover_registers_65_sectors_and_links(self):
        orig_read = matrix.read

        def patched_read(edition_override):
            def _read(root, relative):
                doc = orig_read(root, relative)
                if isinstance(doc, dict) and "edition_id" in doc:
                    doc = dict(doc)
                    doc["edition_id"] = edition_override
                return doc
            return _read

        # Pre-cutover (2026-12-16_0730) keeps frozen sector_drivers.json (54 sectors).
        with patch.object(matrix, "read", side_effect=patched_read("2026-12-16_0730")):
            pre = matrix.build_matrix(ROOT, include_models=False)
        self.assertIn("equity/state/sector_drivers.json", pre["inventory_inputs"])
        self.assertEqual(pre["statistics"]["sector_catalogue"], 54)

        # Post-cutover (>= 2026-12-17_0000) loads unified sector_drivers_v2.json (65 sectors + event_mechanism_links).
        with patch.object(matrix, "read", side_effect=patched_read("2026-12-17_0730")):
            post = matrix.build_matrix(ROOT, include_models=False)
        self.assertIn("equity/state/sector_drivers_v2.json", post["inventory_inputs"])
        self.assertEqual(post["statistics"]["sector_catalogue"], 65)
        post_rows = {row["id"]: row for row in post["assets"]}
        self.assertIn("sector:csi:能源", post_rows)
        self.assertTrue(post_rows["sector:csi:能源"].get("event_mechanism_links"))
        self.assertTrue(post_rows["sector:a-share:801010"].get("event_mechanism_links"))

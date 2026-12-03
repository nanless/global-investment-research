from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import edition_inventory as inventory
from scripts.models_v2 import global_satellite_valuation as model
from scripts.providers import non_us_fundamentals


ROOT = Path(__file__).resolve().parents[1]
EDITION = "2026-12-02_1800"
CUTOFF = "2026-12-02T18:33:00+08:00"
FOLDER = inventory.DIR / EDITION
STATE = Path("equity/state")
PACKET_DIGEST = "2e20b1184c61c23eba4aede0adef325cd1d925ec4650d65672c49a64d6923a2c"
CATALOGUE = ROOT / "tests/fixtures/satellite-catalogue-2026-12-02.json"


class SatelliteFundReceiptsTest(unittest.TestCase):
    def setUp(self):
        self.original = inventory.read_packet(ROOT / FOLDER, digest=PACKET_DIGEST)

    def write_packet(self, root, packet):
        folder = root / FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        raw = inventory.funds.quotes.encoded(packet)
        digest = sha256(raw).hexdigest()
        (folder / (digest + ".json")).write_bytes(raw)
        (folder / "latest.json").write_text(json.dumps({"sha256": digest}))
        inventory.read_packet(folder)

    def build_view(self, root):
        # Use the original catalogue texts and inventory with their original cutoff.
        # Forecast and macro inputs are immaterial to these fund evidence checks.
        files = {
            Path("gold/data_snapshot.json"): {"edition_id": EDITION},
            STATE / "market_state.json": {"edition_id": EDITION, "as_of_cst": CUTOFF},
            STATE / "etf_universe.json": json.loads(CATALOGUE.read_bytes()),
            STATE / "deep_dossiers.json": {"dossiers": {}},
            STATE / "policy_calendar.json": {},
        }
        for name in ("core.json", "etfs_crossborder.json", "etfs_offshore.json"):
            files[STATE / "klines" / name] = {"series": {}}
        for path, doc in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(inventory.funds.quotes.encoded(doc))
        self.write_packet(root, self.original)

    def price_receipt(self, title, url, when):
        return {"name": title, "url": url, "received_at": when,
                "response_sha256": sha256(title.encode()).hexdigest()}

    def comparison_packet(self, code, url, nav_received, packet_received):
        packet = deepcopy(self.original)
        row = next(r for r in packet["rows"] if r["code"] == code)
        packet["captured_at"] = packet_received
        row.update(nav=row["close"] / 1.08, last_nav_date=row["day"],
                   nav_sources=[self.price_receipt("合成净值测试", url, nav_received)])
        if code in inventory.funds.SATELLITE_VANGUARD_NAV:
            row["nav_sources"][0]["nav_identity"] = {
                "code": code, "currency": "USD", "observation_date": row["day"],
                "field": "navPrice", "value": row["nav"],
            }
        row["deviation_pct"] = (row["close"] / row["nav"] - 1) * 100
        return packet, row

    def test_live_model_rejects_late_offshore_and_mainland_nav_and_keeps_prior_packet(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.build_view(root)
            baseline = model.evaluate_global_satellites_panoramic(root, include_backtest=False)
            for code, url in (
                ("VWO", "https://investor.vanguard.com/investment-products/etfs/profile/vwo"),
                ("164824", "https://www.szse.cn/disclosure/fund/164824.html"),
            ):
                with self.subTest(code=code):
                    packet, _ = self.comparison_packet(code, url, "2026-12-02T18:54:00+08:00", "2026-12-02T18:55:00+08:00")
                    self.write_packet(root, packet)
                    self.assertEqual(inventory.read_as_of(root / FOLDER, datetime.fromisoformat(CUTOFF)), self.original)
                    self.assertEqual(model.evaluate_global_satellites_panoramic(root, include_backtest=False), baseline)

    def test_live_model_rejects_london_intraday_price_with_a_same_date_nav(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.build_view(root)
            at = "2026-12-02T18:12:20+08:00"
            url = "https://www.vanguard.co.uk/professional/product/etf/equity/9679/ftse-all-world-ucits-etf-usd-accumulating"
            packet, row = self.comparison_packet("VWRA", url, at, "2026-12-02T18:30:00+08:00")
            row.update(day="2026-12-02", last_nav_date="2026-12-02", quote_received_at=at,
                       price_sources=[self.price_receipt("synthetic-close-1", "https://example.invalid/p1", at),
                                      self.price_receipt("synthetic-close-2", "https://example-two.invalid/p2", at)])
            self.write_packet(root, packet)
            r = non_us_fundamentals.load_non_us_fundamentals_offline(root)["etf_nav_snapshot"]["VWRA"]
            self.assertIsNone(r["close"])
            self.assertIsNone(r["nav_live"])
            result = model.evaluate_global_satellites_panoramic(root, include_backtest=False)
            row = next(r for r in result["etfs"] if r["code"] == "VWRA")
            self.assertIsNone(row["effective_premium_pct"])

    def test_issuer_nav_can_be_seen_after_its_actual_receipt(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.build_view(root)
            url = "https://investor.vanguard.com/investment-products/etfs/profile/vwo"
            for source_url, nav_received, visible in (
                (url, "2026-12-02T18:25:00+08:00", True),
                (url, "2026-12-02T18:32:00+08:00", False),
                (url.removesuffix("vwo") + "vgk", "2026-12-02T18:25:00+08:00", False),
                ("https://investor.vanguard.com/fees/vwo/expenses.pdf", "2026-12-02T18:25:00+08:00", False),
            ):
                with self.subTest(source_url=source_url, nav_received=nav_received):
                    packet, _ = self.comparison_packet("VWO", source_url, nav_received, "2026-12-02T18:31:00+08:00")
                    self.write_packet(root, packet)
                    n = non_us_fundamentals.load_non_us_fundamentals_offline(root)["etf_nav_snapshot"]["VWO"]
                    result = model.evaluate_global_satellites_panoramic(root, include_backtest=False)
                    row = next(r for r in result["etfs"] if r["code"] == "VWO")
                    self.assertEqual(row["effective_premium_pct"], 8.0 if visible else None)
                    self.assertEqual(len(n["nav_receipts"]), int(visible))

    def test_failed_source_and_one_publishers_subdomains_add_no_evidence(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.build_view(root)
            url = "https://investor.vanguard.com/investment-products/etfs/profile/vwo"
            at = "2026-12-02T18:25:00+08:00"
            packet, row = self.comparison_packet("VWO", url, at, "2026-12-02T18:31:00+08:00")
            row["nav_sources"][0]["issue"] = "请求失败"
            self.write_packet(root, packet)
            got = non_us_fundamentals.load_non_us_fundamentals_offline(root)["etf_nav_snapshot"]["VWO"]
            self.assertIsNone(got["nav_live"])
            self.assertEqual(len(got["price_receipts"]), 2)

            row["price_sources"] = [self.price_receipt("同一提供者", f"https://query{ix}.finance.yahoo.com/vwo",
                                                       row["quote_received_at"]) for ix in (1, 2)]
            self.write_packet(root, packet)
            got = non_us_fundamentals.load_non_us_fundamentals_offline(root)["etf_nav_snapshot"]["VWO"]
            self.assertIsNone(got["close"])
            self.assertEqual(got["price_receipts"], [])

    def test_actual_snapshot_keeps_17_closes_and_catalogue_scenarios_separate(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.build_view(root)
            result = model.evaluate_global_satellites_panoramic(root, include_backtest=False)
        rows = result["etfs"]
        self.assertEqual(len(rows), 17)
        partial = {row["code"] for row in rows if len(row["sync_inav"]["close_receipts"]) != 2}
        self.assertEqual(partial, {"VWRA", "SWDA"})
        self.assertTrue(all(not row["sync_inav"]["nav_receipts"] for row in rows))
        self.assertTrue(all(row["effective_premium_pct"] is None for row in rows))
        self.assertEqual(sum(bool(row["sync_inav"]["indicative_iopv"]) for row in rows), 9)
        self.assertEqual(sum(row["sync_inav"]["nav_anchor_source"] == "catalogue_date_only" for row in rows), 10)

    def test_exchange_fund_reference_does_not_supply_a_verified_iopv(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.build_view(root)
            packet = deepcopy(self.original)
            row = next(r for r in packet["rows"] if r["code"] == "513800")
            at = "2026-12-02T15:00:00+08:00"
            row["iopv_observation"] = {
                "close": row["close"], "iopv": row["close"] / 1.08, "observed_at": at, "iopv_at": at,
                "currency": "CNY", "source": "合成费率公告", "source_kind": "exchange",
                **self.price_receipt("合成费率公告", "https://www.sse.com.cn/disclosure/fund/513800/fees.pdf",
                                     "2026-12-02T18:11:00+08:00"),
            }
            self.write_packet(root, packet)
            evidence = non_us_fundamentals.load_non_us_fundamentals_offline(root)["etf_nav_snapshot"]["513800"]
            self.assertEqual(len(evidence["price_receipts"]), 2)
            self.assertIsNone(evidence["iopv_observation"])
            self.assertIsNone(evidence["nav_live"])
            self.assertIsNotNone(evidence["indicative_iopv"])

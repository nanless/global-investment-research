import gzip
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from scripts import market_observation_tape as tape


ROOT = Path(__file__).resolve().parents[1]


class MarketObservationTapeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / tape.FOLDER
        (self.folder / "materials").mkdir(parents=True)
        self.raw = b'{"code":"000001","kline":[[20251203,3660],[20251204,3600]]}'
        self.digest = sha256(self.raw).hexdigest()
        self.file = self.folder / "materials" / f"{self.digest}.gz"
        self.file.write_bytes(gzip.compress(self.raw, mtime=0))
        self.path = self.folder / "2025-12-04-1645.json"
        self.source = {
            "url": "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/000001?select=date,close&begin=-3&end=-1",
            "received_at": "2025-12-04T16:45:00+08:00", "sha256": self.digest,
            "size": len(self.raw), "decoder": "sse",
        }
        self.row = {
            "id": "000001", "asset_id": "idx_sh000001", "label": "上证指数", "digits": 2,
            "unit": "点", "basis": "上交所收盘", "source_ids": ["sse"], "decoder": "sse", "selector": "000001",
        }
        self.packet = {
            "schema_version": 1, "observed_through": "2025-12-04T16:45:00+08:00",
            "sources": {"sse": self.source}, "markets": {"a-share": {"summary": "已核收盘", "quotes": [self.row]}},
        }

    def save(self):
        self.path.write_text(json.dumps(self.packet), encoding="utf-8")

    def test_replays_exact_bytes_and_historical_view_excludes_later_packet(self):
        self.save()
        row = tape.load_latest(self.root)["markets"]["a-share"]["quotes"][0]
        self.assertEqual((row["value"], row["observed_at"], row["asset_id"]),
                         (3600, "2025-12-04", "idx_sh000001"))
        self.assertEqual(tape.load_latest(self.root, now="2025-12-04T16:44:00+08:00"), {})
        with self.assertRaisesRegex(ValueError, "晚于当前"):
            tape.load_latest(self.root, now="9999-12-31T16:44:00+08:00")

    def test_refuses_altered_source_bytes_and_unrelated_source_ids(self):
        self.save()
        self.file.write_bytes(gzip.compress(self.raw.replace(b"3600", b"3900"), mtime=0))
        with self.assertRaisesRegex(ValueError, "摘要"):
            tape.load_latest(self.root)
        self.file.write_bytes(gzip.compress(self.raw, mtime=0))
        self.row["asset_id"] = "idx_sh000300"
        self.save()
        with self.assertRaisesRegex(ValueError, "来源不匹配"):
            tape.load_latest(self.root)
        self.row["asset_id"] = "idx_sh000001"
        self.row["unit"] = "元"
        self.save()
        with self.assertRaisesRegex(ValueError, "来源不匹配"):
            tape.load_latest(self.root)

    def test_refuses_wrong_clock_wrong_code_duplicates_and_insecure_source(self):
        self.source["received_at"] = "2025-12-04T16:46:00+08:00"
        self.save()
        with self.assertRaisesRegex(ValueError, "实收时间"):
            tape.load_latest(self.root)
        self.source["received_at"] = self.packet["observed_through"]
        self.packet["markets"]["a-share"]["quotes"].append(dict(self.row))
        self.save()
        with self.assertRaisesRegex(ValueError, "标识"):
            tape.load_latest(self.root)
        self.packet["markets"]["a-share"]["quotes"].pop()
        self.source["url"] = self.source["url"].replace("https:", "http:")
        self.save()
        with self.assertRaisesRegex(ValueError, "地址"):
            tape.load_latest(self.root)
        self.source["url"] = self.source["url"].replace("http:", "https:")
        future = self.raw.replace(b"20251204", b"20251205")
        new_digest = sha256(future).hexdigest()
        (self.folder / "materials" / f"{new_digest}.gz").write_bytes(gzip.compress(future, mtime=0))
        self.source["sha256"] = new_digest
        self.save()
        with self.assertRaisesRegex(ValueError, "观察晚于原件实收"):
            tape.load_latest(self.root)

    def test_december_fourth_source_roles_and_independent_clocks(self):
        current = tape.load_latest(ROOT, now="2026-12-04T16:50:00+08:00")
        self.assertEqual(set(current["markets"]), tape.MARKETS)
        self.assertEqual(current["observed_through"], "2026-12-04T16:49:58.185788+08:00")
        rows = {row["id"]: row for market in current["markets"].values() for row in market["quotes"]}
        self.assertEqual(len(rows), 69)
        self.assertEqual(rows["000001"]["value"], 3618.689)
        self.assertEqual(rows["HSTECH"]["observed_at"], "2026-12-04T16:08:34+08:00")
        self.assertIn("恒生指数公司", rows["HSTECH"]["basis"])
        self.assertEqual(rows["XAU"]["observed_at"], rows["XAG"]["observed_at"])
        self.assertEqual((rows["XAU"]["value"], rows["XAG"]["value"]), (3647.59, 43.424))
        self.assertEqual((rows["AU2702.close"]["value"], rows["AU2702.settlement"]["value"]), (784.26, 802.34))
        self.assertEqual((rows["Au9999"]["value"], rows["AuTD"]["value"]), (782.49, 781.73))
        self.assertEqual((rows["DR001"]["value"], rows["DR001"]["change_pct"]), (1.2521, None))
        self.assertEqual(rows["US10Y"]["observed_at"], "2026-12-03")
        self.assertEqual(rows["SPX"]["observed_at"], "2026-12-03")
        self.assertTrue(rows["ES2612"]["observed_at"].startswith("2026-12-04T"))
        self.assertNotIn("asset_id", rows["ES2612"])
        self.assertAlmostEqual(rows["NSEI"]["change_pct"], 0.263)
        self.assertEqual(rows["161226"]["asset_id"], "fund:a-share:161226")
        self.assertEqual((rows["161226"]["value"], rows["511360"]["value"]), (1.305, 114.262))
        self.assertIn("份额收盘价", rows["159561"]["basis"])
        self.assertEqual(rows["159561"]["observed_at"], "2026-12-04T15:00:00+08:00")


if __name__ == "__main__":
    unittest.main()

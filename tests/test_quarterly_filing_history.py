from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from scripts import quarterly_filing_history as history


class QuarterlyFilingHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = history.load()["records"]

    def snapshot(self, cutoff, clock):
        return {(r["issuer"],r["period_end"]):r for r in history.replay(self.data, cutoff, clock)}

    def test_exchange_minute_and_tencent_reclassification(self):
        key = ("hk-stock:00700.HK","2023-03-31")
        self.assertNotIn(key,self.snapshot("2023-05-17T16:30:45+08:00","public"))
        original = self.snapshot("2023-05-17T16:31:00+08:00","public")[key]
        later = self.snapshot("2024-05-14T16:31:00+08:00","public")[key]
        self.assertEqual(original["facts"], {"revenue":149986,"operating_profit":40429})
        self.assertEqual(later["facts"], {"revenue":149986,"operating_profit":38042})
        self.assertEqual(later["revises"],original["id"])
        self.assertNotIn(key,self.snapshot("2024-05-14T16:31:00+08:00","received"))

    def test_filing_date_acceptance_and_actual_publication_are_distinct(self):
        key=("us-stock:AAPL","2024-03-30")
        self.assertNotIn(key,self.snapshot("2024-05-02T18:04:24-04:00","filing"))
        filed=self.snapshot("2024-05-02T18:04:25-04:00","filing")[key]
        self.assertEqual(filed["filing_date"],"2024-05-03")
        self.assertEqual(filed["facts"]["revenue"],90753)
        self.assertNotIn(key,self.snapshot("2024-05-02T18:04:25-04:00","public"))
        msft=("us-stock:MSFT","2024-03-31")
        first=self.snapshot("2024-04-25T16:07:00-04:00","filing")[msft]
        recast=self.snapshot("2025-04-30T16:09:00-04:00","filing")[msft]
        self.assertEqual(first["facts"]["intelligent_cloud_revenue"],26708)
        self.assertEqual(recast["facts"]["intelligent_cloud_revenue"],22141)
        self.assertEqual(first["facts"]["revenue"],recast["facts"]["revenue"])

    def test_pingan_public_facts_and_sse_index_have_independent_clocks(self):
        key = ("a-share:601318", "2022-03-31")
        self.assertNotIn(key, self.snapshot("2022-04-29T17:13:59+08:00", "public"))
        original = self.snapshot("2022-04-29T17:14:00+08:00", "public")[key]
        self.assertEqual(original["facts"]["parent_net_profit"], 20658)
        self.assertNotIn(key, self.snapshot("2022-04-29T20:45:17+08:00", "filing"))
        self.assertEqual(self.snapshot("2022-04-29T20:45:18+08:00", "filing")[key], original)
        revised = self.snapshot("2023-04-26T17:43:00+08:00", "public")[key]
        self.assertEqual(revised["facts"]["parent_net_profit"], 25758)
        self.assertEqual(revised["revises"], original["id"])
        self.assertEqual(self.snapshot("2023-04-26T20:00:59+08:00", "filing")[key], original)
        self.assertEqual(self.snapshot("2023-04-26T20:01:00+08:00", "filing")[key], revised)
        self.assertEqual(revised["filing_date"], "2023-04-27")
        self.assertNotIn(key, self.snapshot("2023-04-27T23:59:59+08:00", "received"))
        self.assertEqual(history.coverage(history.ROOT,self.data)["a-share"]["source_documents"],2)

    def test_cross_listing_cannot_establish_public_time_for_other_figures(self):
        changed = deepcopy(self.data)
        changed[-1]["public_evidence"]["facts"]["parent_net_profit"] += 1
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / history.FILE
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"schema": 1, "records": changed}))
            with self.assertRaisesRegex(ValueError, "两地上市"):
                history.load(root)

    def test_revisions_cannot_be_attached_to_another_issuer(self):
        bad=deepcopy(self.data)
        bad[-1]["revises"]=bad[0]["id"]
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            path=root/history.FILE
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"schema":1,"records":bad}))
            with self.assertRaisesRegex(ValueError,"同公司"):
                history.load(root)

    def test_page_exposes_source_clocks_and_live_universe_denominator(self):
        cover=history.coverage(history.ROOT,self.data)
        self.assertEqual(cover["us-stock"]["source_documents"],3)
        self.assertEqual(cover["hk-stock"]["with_document_sha256"],3)
        page=history.render(history.ROOT)
        self.assertIn("2/"+str(cover["us-stock"]["pool"]),page)
        self.assertIn("原文件字节未保存",page)
        self.assertIn("38,042",page)

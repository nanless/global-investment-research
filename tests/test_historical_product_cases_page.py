from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from scripts import non_equity_page as page
from scripts.providers import convertible_call_history


class HistoricalProductCasesPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.state = page.read_reports(cls.root)

    def test_normal_page_keeps_announcements_receipts_and_cash_measures_separate(self):
        html = page.render(self.state)
        self.assertIn('href="#historical-product-cashflow"', html)
        section = html.split('id="historical-product-cashflow"', 1)[1].split("</section>", 1)[0]
        self.assertIn("项目事前检验不计分", section)
        self.assertIn("项目收件（北京时间）", section)
        self.assertIn("2026-12-03 01:", section)

        bond, reit = section.split('id="reit-distributable-example"')
        for item in (
            "最后交易 2025-11-27", "自 2025-11-28 停止交易", "最后转股 2025-12-02", "赎回登记 2025-12-02", "计划付款 2025-12-03",
            "101.1737 元/张", "100.9390 元/张", "4,452,655.91 元", "个人到账和费用待核",
            "1224848403.PDF#page=3",
        ):
            self.assertIn(item, bond)
        self.assertRegex(bond, r'1224810155\.PDF#page=3"[^>]*>个人利息代扣依据</a>')
        self.assertRegex(bond, r'1224810155\.PDF#page=4"[^>]*>公告净额</a>')
        for item in (
            "2025-01-01 至 2025-12-31", "500,000,000 份", "78,381,800.52 元", "80,844,685.49 元",
            "2,462,884.97 元", "103.14%", "56,849,997.39 元", "16,849,997.39 元", "40,844,685.49 元",
            "2024 年的估算设定与实际存续起点不同", "508003_20240920_KZYP.pdf#page=320",
            "508003_20260331_3B0V.pdf#page=10", "508003_20260331_3B0V.pdf#page=28",
        ):
            self.assertIn(item, reit)

    def test_missing_optional_files_do_not_render_a_dead_navigation_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(page.read_product_histories(root), {})
            data = {**self.state, "product_histories": page.read_product_histories(root)}
            html = page.render(data)
            self.assertNotIn('href="#historical-product-cashflow"', html)
            self.assertNotIn('id="historical-product-cashflow"', html)
            path = root / convertible_call_history.MANIFEST
            path.parent.mkdir(parents=True)
            path.write_bytes((self.root / convertible_call_history.MANIFEST).read_bytes())
            histories = page.read_product_histories(root)
            self.assertEqual(set(histories), {"convertible"})
            self.assertNotIn('id="reit-distributable-example"', page.historical_product_cases(histories))

    def test_incomplete_outcome_and_mismatched_reit_period_stay_unscored(self):
        histories = deepcopy(self.state["product_histories"])
        histories["convertible"]["sources"] = [
            row for row in histories["convertible"]["sources"] if row["id"] != "completion"
        ]
        actual = next(row for row in histories["reit"]["records"] if row["id"] == "actual-2025")
        actual["period_start"] = "2025-02-01"
        html = page.historical_product_cases(histories)
        self.assertIn("当前资料尚缺实际兑付结果", html)
        self.assertNotIn("4,452,655.91 元", html)
        self.assertIn("完成度留空", html)
        self.assertNotIn("103.14%", html)


if __name__ == "__main__":
    unittest.main()

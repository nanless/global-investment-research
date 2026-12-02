"""Reader regression pinned to the signed-off comparison, through the normal page entry."""
from pathlib import Path
import unittest

from scripts import non_equity_page as page


class RegisteredComparisonPageTest(unittest.TestCase):
    def test_real_reader_page_keeps_windows_units_sample_sizes_and_receipt(self):
        root = Path(__file__).resolve().parents[1]
        html = page.render(page.read_reports(root))
        self.assertIn('href="#registered-comparison"', html)
        section = html.split('id="registered-comparison"', 1)[1].split('</section>', 1)[0]
        full, partial = section.split("<h3>盘中估计</h3>")
        self.assertIn("247 项，141 项有终值，106 项待结算", full)
        self.assertIn("只有一个目标日", full)
        self.assertIn("境内场内基金", full)
        self.assertIn("0.43074", full)
        self.assertIn("1.32497", full)
        self.assertNotIn("50.63834", full)
        self.assertIn("50.63834", partial)
        self.assertIn("对数变动基点", partial)
        self.assertIn("布里尔分数", partial)
        self.assertIn("2026-11-30", partial)
        self.assertIn("2026-12-02", partial)
        self.assertIn("尚待结算的登记", partial)
        self.assertIn("4aceaacfe06f98be67746c009e20c42a969583c6", partial)

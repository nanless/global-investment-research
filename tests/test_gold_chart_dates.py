"""Regression checks for observation dates and worked examples in the gold master charts."""

import re
import unittest
from unittest.mock import patch

from scripts.build_site import load_renderers
from scripts.svg_geometry import check_svg_text_geometry


class GoldMasterChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = load_renderers().gold_report
        cls.md = cls.report.MD_PATH.read_text(encoding="utf-8")
        cls.snap, _ = cls.report.load_master_snapshot(cls.md)

    def setUp(self):
        self.data = dict(self.snap, as_of_short="2026-12-15 19:05", spot_gold_ny_close_date="2026-12-14")
        self.enterContext(patch.object(self.report, "SNAP", self.data))

    def test_trading_day_is_separate_from_review_and_prediction_dates(self):
        for chart in (self.report.svg_chart_real_vs_nominal, self.report.svg_chart_2026_bear_and_vacuum):
            html = chart()
            self.assertIn("12/14 纽约日收", html)
            self.assertNotIn("12/15", html)
            self.assertNotIn("实时月线", html)
        targets = self.report.svg_chart_institutional_targets()
        self.assertIn("2026 年 11 月 24 日留存", targets)
        self.assertIn("2026 年 12 月 15 日复核", targets)
        self.assertIn("12/14 纽约日收", targets)
        cover = self.report.build_cover_html()
        self.assertIn("12/14 纽约日收", cover)
        self.assertNotIn("婚庆省", cover)

    def test_legacy_dates_do_not_default_to_review_day(self):
        self.data.pop("spot_gold_ny_close_date")
        self.data["rmb_channels"] = dict(self.data["rmb_channels"])
        self.data["rmb_channels"].pop("as_of", None)
        for chart in (self.report.svg_chart_real_vs_nominal, self.report.svg_chart_2026_bear_and_vacuum,
                      self.report.svg_chart_china_tax_channels, self.report.svg_chart_institutional_targets):
            html = chart()
            self.assertNotIn("12/15", html)
            self.assertEqual(check_svg_text_geometry(html), [])

    def test_old_retail_examples_do_not_enter_current_price_comparisons(self):
        self.data["rmb_channels"] = dict(
            self.snap["rmb_channels"], as_of="2026-12-15", etf_base_rmb=798.46,
            bank_accum_rmb=779, shuibei_nonmember_bar_rmb=858, shuibei_taxed_jewelry_rmb=915,
            bank_bar_rmb=807, bank_bar_plus_craft_rmb=822, brand_store_rmb=1107,
        )
        html = self.report.svg_chart_china_tax_channels()
        bars, samples = html.split("早期样例，不能与上图计算当日价差")
        for value in ("779 元", "858 元", "915 元"):
            self.assertNotIn(value, bars)
            self.assertIn(value, samples)
        for text in ("12/15 上金所日收", "798.46 元", "第三方汇编", "14,250 元", "未计损耗"):
            self.assertIn(text, html)
        for text in ("实测", "实省", "APP", "前日基准", "比金店省"):
            self.assertNotIn(text, html)

    def test_right_budget_and_fx_scenarios(self):
        self.assertIn("四关齐过且动量预算大于零，首批才可使用右侧动量预算的 30%",
                      self.report.svg_chart_mechanical_clock_and_switch())
        self.data.update(usd_cny_short=6.70, bank_2027_fx_median=6.44,
                         spot_gold_ny_close_usd=3665.67, bank_2027_yearend_median_usd=5000)
        self.assertIn("5.3–9.2 个百分点", self.report.svg_chart_fx_and_cross_ratios())
        self.data["usd_cny_short"] = 6.20
        self.assertNotIn("个百分点", self.report.svg_chart_fx_and_cross_ratios())

    def test_missing_or_stale_monthly_history_is_not_synthesized(self):
        self.data["spot_gold_ny_close_date"] = "2027-01-05"
        chart = self.report.svg_chart_2026_bear_and_vacuum()
        self.assertIn("月线日期待核", chart)
        self.assertNotIn("1月顶", chart)
        for field, renderer in (
                ("monthly_candles", self.report.svg_chart_2026_bear_and_vacuum),
                ("institutional_targets", self.report.svg_chart_institutional_targets),
                ("mechanical_calendar", self.report.svg_chart_mechanical_clock_and_switch)):
            self.data[field] = []
            self.assertIn("待核", renderer())
            self.assertEqual(check_svg_text_geometry(renderer()), [])

    def test_rebasing_cpi_moves_old_points_together(self):
        before = self.report.svg_chart_real_vs_nominal()
        self.data["cpi_u_index"] *= 1.01
        self.data["cpi_1980_anchor_usd"] *= 1.01
        after = self.report.svg_chart_real_vs_nominal()
        self.assertIn("$2,856", before)
        self.assertIn("$2,885", after)
        self.assertNotIn("$2,856", after)

    def test_all_master_charts_fit_in_markdown_order(self):
        html, _ = self.report.convert_md_to_html_body(self.md)
        self.assertEqual(re.findall(r'<div class="chart-title">图 (\d+)：', html), list("1234567"))
        self.assertEqual(check_svg_text_geometry(html, label="Gold master"), [])


if __name__ == "__main__":
    unittest.main()

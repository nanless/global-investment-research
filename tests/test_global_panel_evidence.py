import re
import unittest

from scripts.site_builder.global_all_asset_panel import (
    _render_rates_pane,
    _render_us_pane,
    build_p5_asset_lookup,
)


class GlobalPanelEvidenceTests(unittest.TestCase):
    def test_stock_identity_is_market_scoped_and_assessments_pass_through(self):
        ashare_assessment = {"fundamentals": {"status": "unavailable"}}
        hk_assessment = {"decision_basis": {"new_buy_allowed": False}}
        fund_assessment = {"nav": {"quote_timed": False}}
        fund_model_evidence = {"event_windows": {"5": []}}
        result = build_p5_asset_lookup({
            "ashare_panoramic": {
                "stocks": [{"code": "AB", "evidence_assessment": ashare_assessment}],
                "etfs": [{"code": "159509", "fund_assessment": fund_assessment,
                          "evidence_assessment": fund_model_evidence}],
            },
            "global_all_assets": {
                "hk_panoramic": {"stocks": [{"ticker": "ab", "evidence_assessment": hk_assessment}]},
                "us_panoramic": {"stocks": [{"ticker": "AB.B", "evidence_assessment": []}]},
                "commodities_panoramic": {"commodity_stocks": [{"market": "hk-stock", "code": "AB", "gold_locked": True}]},
            },
        })

        stocks = result["stocks"]
        self.assertEqual(set(stocks), {"a-share:AB", "hk-stock:AB", "us-stock:AB.B"})
        self.assertFalse(stocks["a-share:AB"]["gold_locked"])
        self.assertTrue(stocks["hk-stock:AB"]["gold_locked"])
        self.assertFalse(stocks["us-stock:AB.B"]["gold_locked"])
        self.assertIs(stocks["a-share:AB"]["evidence_assessment"], ashare_assessment)
        self.assertIs(stocks["hk-stock:AB"]["evidence_assessment"], hk_assessment)
        self.assertNotIn("evidence_assessment", stocks["us-stock:AB.B"])
        self.assertIs(result["etfs"]["159509"]["fund_assessment"], fund_assessment)
        self.assertIs(result["etfs"]["159509"]["evidence_assessment"], fund_model_evidence)

    def test_etf_scenario_remains_distinct_from_predictions(self):
        us = {"etfs": [
            {"code": "GLD", "gold_locked": True, "effective_expected_return_1y_pct": 3.85,
             "return_1y_breakdown": {"underlying_1y_ret_pct": 4.5}},
            {"code": "VOO", "effective_expected_return_1y_pct": None},
        ]}
        html = _render_us_pane(us)
        self.assertIn("1年收益情景", html)
        self.assertIn("实际账户税费以适用规则及到账记录为准", html)
        self.assertIn("+3.85%", html)
        self.assertIn("底层回报假设 +4.50%", html)
        self.assertIn("黄金红灯锁", html)
        self.assertNotIn("税后1年预期", html)
        self.assertNotIn("1年预测", html)
        lookup = build_p5_asset_lookup({"global_all_assets": {"us_panoramic": us}})["etfs"]
        self.assertTrue(lookup["GLD"]["horizon_txt"].startswith("1年情景 "))
        self.assertEqual(lookup["VOO"]["horizon_txt"], "")

    @staticmethod
    def _rendered_row(html, code):
        return re.search(rf"<tr><td><strong>{code}</strong></td>.*?</tr>", html).group()

    def test_rate_clock_requires_the_receipt_of_the_model_value(self):
        def model_row(series, value, basis, proof_value, url, **clocks):
            return {"series": series, "used_yield_pct": value, "basis": basis,
                    "archive_base": {"known_by_cutoff": True, "yield_pct": proof_value,
                                     "url": url, **clocks}}

        china = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more"
        us = "https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json"
        tips = "https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json"
        evidence = {
            "cutoff_cst": "2026-12-03T21:39:00+08:00",
            "rows": [
                model_row("cn_10Y", 1.5578, "archive", 1.5578, china, observed_on="2026-12-03",
                          published_at="2026-12-03T09:30:00Z", received_at="2026-12-03T12:55:00Z"),
                model_row("us_10Y", 5.07, "snapshot_anchor", 4.94, us, observed_on="2026-11-27",
                          received_at="2026-11-28T04:12:00+08:00"),
                model_row("tips_10Y", 2.91, "archive", 2.91, tips, observed_on="2026-12-02",
                          received_at="2026-12-03T13:39:01Z"),
            ],
            "derived": {"basis": "yield_difference", "source_series": ["us_10Y", "tips_10Y"], "used_yield_pct": 2.16},
        }
        curve = {"nodes": {k: {"live_yield_pct": v} for k, v in {
            "CN10Y": 1.5578, "US10Y": 5.07, "DFII10": 2.91, "T10YIE": 2.16,
        }.items()}, "curve_input_evidence": evidence}
        html = _render_rates_pane({"layer1_sovereign_curves": curve})
        china_row = self._rendered_row(html, "CN10Y")
        self.assertIn("1.558%", china_row)
        self.assertIn("观察日 2026-12-03", china_row)
        self.assertIn("公布 2026-12-03 17:30:00", china_row)
        self.assertIn("项目实收 2026-12-03 20:55:00", china_row)
        self.assertIn(china, china_row)
        us_row = self._rendered_row(html, "US10Y")
        self.assertIn("5.070%", us_row)
        self.assertIn("快照参考", us_row)
        self.assertIn("观察日 待核", us_row)
        self.assertNotIn("2026-11-27", us_row)
        self.assertIn("项目实收 待核", self._rendered_row(html, "DFII10"))
        self.assertIn("项目实收 待核", self._rendered_row(html, "T10YIE"))

        evidence["rows"][1] = model_row("us_10Y", 5.07, "archive", 5.07, us, observed_on="2026-12-02",
                                        published_on="2026-12-02", received_at="2026-12-03T13:20:00Z")
        evidence["rows"][2]["archive_base"]["received_at"] = "2026-12-03T13:39:00Z"
        html = _render_rates_pane({"layer1_sovereign_curves": curve})
        self.assertIn("公布 2026-12-02（仅日期）", self._rendered_row(html, "US10Y"))
        spread_row = self._rendered_row(html, "T10YIE")
        self.assertIn("观察日 2026-12-02", spread_row)
        self.assertIn("公布 待核", spread_row)
        self.assertIn("项目实收 2026-12-03 21:39:00", spread_row)
        self.assertIn(us, spread_row)
        self.assertIn(tips, spread_row)

        nominal_proof = evidence["rows"][1]["archive_base"]
        for inconsistent_clock in ({"published_at": "2026-12-06T08:00:00Z"},
                                   {"published_on": "2026-12-04"},
                                   {"published_at": "2026-12-03T13:20:01Z"}):
            with self.subTest(inconsistent_clock=inconsistent_clock):
                evidence["rows"][1]["archive_base"] = {**nominal_proof, **inconsistent_clock}
                html = _render_rates_pane({"layer1_sovereign_curves": curve})
                self.assertIn("项目实收 待核", self._rendered_row(html, "US10Y"))
                self.assertNotIn(us, self._rendered_row(html, "US10Y"))
                self.assertIn("项目实收 待核", self._rendered_row(html, "T10YIE"))
        evidence["rows"][1]["archive_base"] = nominal_proof

        curve["nodes"]["T10YIE"]["live_yield_pct"] = 2.20
        html = _render_rates_pane({"layer1_sovereign_curves": curve})
        self.assertIn("项目实收 待核", self._rendered_row(html, "T10YIE"))

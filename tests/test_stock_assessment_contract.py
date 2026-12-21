"""Cross-layer regressions for stock risk, matching bases and the A/H panel."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import ah_dividends, build_fundamentals_ssot as builder, build_site, equity_valuation_check as quotes
from scripts.gir_core.stock_assessment import guardrail_names
from scripts.models_v2 import dual_track_signals as track
from scripts.site_builder.dual_track_panel import build_compact_stock_dual_track
from scripts.valuation import engine


class StockAssessmentContract(unittest.TestCase):
    def assess(self, record, closes=None):
        key = record["canonical_id"]
        closes = closes or [10 + i / 10 for i in range(260)]
        with tempfile.TemporaryDirectory() as tmp:
            return track._evaluate_stocks_dual_track(
                repo=Path(tmp), cutoff_date="2026-12-15", stock_hist={key: ([], closes, [1] * len(closes))},
                stock_fundamentals={"stocks": [record]}, deep_dossiers={}, global_all_assets={},
                gold_auth={}, us_10y_pct=None, us_tech_new_cap_pct=0,
            )[key]

    def test_both_summary_shapes_block_high_pe_and_union_cash_risk(self):
        flag = "loss_making_or_extreme_multiple_guard"
        for shape in ({"guardrails": {"triggered": [flag]}}, {"active_guardrails": [flag]}):
            row = {"canonical_id": "us-stock:TEST", "pe_ttm": 101,
                   "valuation_summary": {"action_signal": "fair_value_neutral", **shape}}
            signal = self.assess(row)
            self.assertTrue(signal["hard_block"])
            self.assertEqual(signal["right_tier"], "right_defend")
            self.assertEqual(build_site._build_stock_fundamentals_payload(row)["valuation_summary"]["active_guardrails"], [flag])
        both = {"active_guardrails": ["negative_fcf_guard"],
                "guardrails": {"triggered": ["interest_coverage_lt_2x_guard", "negative_fcf_guard"]}}
        self.assertEqual(len(guardrail_names(both)), 2)
        self.assertTrue(self.assess({"canonical_id": "us-stock:TEST", "pe_ttm": 20, "valuation_summary": both})["hard_block"])
        self.assertFalse(self.assess({"canonical_id": "us-stock:TEST", "pe_ttm": 100})["hard_block"])

    def test_no_legacy_trade_plan_or_hidden_short_history(self):
        key = "us-stock:TEST"
        row = self.assess({"canonical_id": key, "pe_ttm": 10}, [100] * 140 + [70] * 10)
        self.assertEqual(row["dd_window_bars"], 150)
        self.assertFalse(row["action_authorized"])
        self.assertFalse(row["left_tranche_plan"])
        self.assertNotIn("52周", str(row["left_triggers"]))
        row.update(left_badge="明确抄底", right_badge="右侧主攻", left_tranche_plan="首笔2.5%", action_authorized=True)
        view = build_compact_stock_dual_track({"stocks": {key: row}})[key]
        self.assertFalse(view["action_authorized"])
        self.assertNotRegex(str(view), "明确抄底|右侧主攻|首笔2.5%")
        self.assertEqual(view["dd_window_bars"], 150)

    def test_pct_text_range_and_undated_dividends_stay_out(self):
        row = {"valuation_anchor": "历史股息率 3.35%", "shareholder_flow": "股息率3.9%–4.5%"}
        for market in ("us-stock", "a-share"):
            self.assertNotIn("dividend_yield_pct", builder._extract_dossier_verified_metrics(market, row, 100))
        row["shareholder_flow"] = "每股年化参考 7.12 美元"
        row["evidence"] = [{"field": "shareholder_flow", "source_url": "https://example.com/d", "as_of": "2026-12-14"}]
        def dy(px, day="2026-12-14", split=False):
            return builder._extract_dossier_verified_metrics("us-stock", row, px, quote_date=day,
                                                              has_post_filing_split=split).get("dividend_yield_pct")
        self.assertEqual(dy(100), 7.12)
        self.assertEqual(dy(200), 3.56)
        self.assertIsNone(dy(100, "2026-12-13"))
        self.assertIsNone(dy(100, split=True))

    def test_missing_rates_and_fx_are_not_observations(self):
        rates = builder._extract_sovereign_10y_refs({"rates_bonds_core": {"cn_rates": {"cgb10y_pct": 0}}})
        self.assertEqual(rates, {"a-share": 0, "hk-stock": None, "us-stock": None})
        rec = {"market": "hk-stock", "code": "00941.HK", "dividend_yield_pct": 6.5, "pe_ttm": 9}
        result = engine.evaluate_stock_valuation(rec, [rec], sovereign_10y_by_market=rates)
        self.assertIsNone(result["valuation_z"])
        self.assertIsNone(result["paradigm_diagnostics"]["sovereign_10y_ref_pct"])
        self.assertIsNone(builder._convert_to_hkd(1, "CNY", hkd_cny_mid=None, usd_hkd=None))
        self.assertAlmostEqual(builder._convert_to_hkd(1, "CNY", hkd_cny_mid=0.8, usd_hkd=None), 1.25)
        self.assertFalse(builder._eligible_annual_period("2025-01-01", "2026-01-02", "2026-12-14"))
        self.assertFalse(builder._eligible_annual_period("2026-01-01", "2026-12-14", "2026-12-14"))

    def test_exact_pe_label_and_uncertainty_in_drawer(self):
        for source, expected in (("px_xbrl", "年报静态"), ("ah_pe", "两地共用"), ("hk_qt", "行情滚动")):
            f = build_site._build_stock_fundamentals_payload({
                "valuation_paradigm": "banks_pb_rotce", "pb": 1, "pe_ttm": 19.04,
                "field_sources": {"pe_ttm": source, "dividend_yield_pct": "dossier"},
                "dividend_yield_pct": 3.35, "valuation_summary": {
                    "action_signal": "valuation_only_cheap_screen",
                    "confidence": "low_single_pillar",
                    "paradigm_maturity": "secondary_proxy",
                    "pillar_count": 1,
                    "peer_shrinkage_weight": 0.4,
                    "sovereign_10y_basis": "hk_lers_proxy",
                    "available_weight": 0.4, "valuation_z": 1.1,
                    "active_guardrails": ["bank_nim_compression_watch", "pseudo_defensive_high_pe_staple_cap"],
                    "composite_z": 1.1, "signal_basis": {"v": "ey_bk", "q": "r40_eff"},
                },
            })
            self.assertIn(expected, f["pe_label"])
            self.assertIsNone(f["dividend_yield_pct"])
            for fk in ("confidence", "paradigm_maturity", "pillar_count", "peer_shrinkage_weight", "sovereign_10y_basis"):
                self.assertIn(fk, f["valuation_summary"])
        if not shutil.which("node"):
            self.skipTest("Node is required for the drawer rendering check")
        js = (Path(__file__).resolve().parents[1] / "scripts/web_assets/app.js").read_text()
        code = js[js.index("    const VALUATION_PARADIGM_META"):js.index("    function parseLooseDateKey")]
        harness = "const isFiniteNum=Number.isFinite,escHtml=String,isStockGoldLocked=()=>false;\n" + code
        harness += "\nconsole.log(renderParadigmDrawerHtml({fundamentals:" + json.dumps(f) + "}, false))"
        harness += "\nconsole.log(VALUATION_SIGNAL_LABELS.valuation_only_cheap_screen + '|' + VALUATION_SIGNAL_LABELS.valuation_only_rich_screen + '|' + VALUATION_SIGNAL_LABELS.valuation_only_neutral)"
        output = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True).stdout
        for expected in (
            "行情滚动市盈率 19.04", "银行净息差承压", "伪防御高估值必选消费上限",
            "扣股权激励40法则", "可用权重 40%", "单项", "标准分", "有形净资产待核",
            "单项估值偏低", "单项估值偏高", "单项估值中性",
        ):
            self.assertIn(expected, output)
        self.assertNotIn("年报PE", output)

    def test_screener_rejects_stale_cards_and_keeps_unverified_yearly_status(self):
        record = {"market": "us-stock", "code": "F", "market_label": "美股", "name": "测试",
                  "sector": "制造", "rating_status": "pending", "color": "b", "price_num": 19.04, "price": "19.04 美元",
                  "price_updated_at": "2026-12-14", "valuation": "年度市盈率 · 未核年报每股收益",
                  "summary": "待核", "report_url": "reports/us-stock.html",
                  "disclosure_status": "pending", "dossier": {"updated_at": "2026-12-15", "catalysts": "正式公告"},
                  "dual_track": {"left_tranche_plan": "以旧建议下单"}}
        row = {"canonical_id": "us-stock:F", "pe_ttm": 19.04, "price": 19.04,
               "as_of_date": "2026-12-14", "valuation_paradigm": "core_consumer_pharma",
               "accession_receipt": {"period_end": "2025-12-31"}, "field_sources": {"pe_ttm": "px_xbrl"}}
        def render():
            return build_site.build_screener_page([record], dict.fromkeys(("a-share", "hk-stock", "us-stock"), "2026-12-15"),
                stock_fundamentals={"stocks":[row]}, site_profile="reader")
        body = render()
        self.assertNotIn("以旧建议下单", body)
        self.assertIn("历史留存年报静态", body)
        self.assertIn("当期公告索引待核", body)
        self.assertIn("未核年报每股收益", body)
        row["as_of_date"] = "2026-12-11"
        self.assertNotIn("历史留存年报静态", render())

    def test_supplement_requires_original_body_time_and_code(self):
        pairs = [{"a": c} for c in ("688347", "003816", "003816", "600030", "BAD")]
        state = {"cross_market_linkages": {"ah_premium_radar": {"benchmarks": pairs}}}
        rows = quotes.supplemental_ah_quotes(state, [{"market": "a-share", "code": "600030"}])
        self.assertEqual([r["code"] for r in rows], ["003816", "688347"])
        fields = [""] * 31
        fields[2], fields[3], fields[30] = "003816", "4.89", "20261215150000"
        line = 'v_sz003816="' + "~".join(fields) + '";'
        digest = sha256(line.encode()).hexdigest()
        rows[0]["close_receipt"] = {"received_at": "2026-12-15T16:30:00+08:00",
            "response_sha256": digest, "line_sha256": digest, "quote_line": line,
            "request_url": "https://qt.gtimg.cn/q=sz003816"}
        snap = {"goals": {"a-share": "2026-12-15"}, "captured_at": "2026-12-15T16:31:00+08:00",
                "securities": [], "ah_a_supplement": rows,
                "tencent_cash_responses_b64": {digest: base64.b64encode(line.encode()).decode()}}
        def visible():
            return ah_dividends.visible_cash_quotes(Path.cwd(), "test", "2026-12-15T18:00:00+08:00",
                                                    [], "a-share", "2026-12-15")
        with patch.object(quotes, "select_snapshot", return_value=(None, snap)):
            self.assertEqual(visible()["003816"]["latest_close"], 4.89)
            rows[0]["close_receipt"]["received_at"] = "2026-12-15T19:30:00+08:00"
            self.assertFalse(visible())
            rows[0]["close_receipt"]["received_at"] = "2026-12-15T16:30:00+08:00"
            snap["tencent_cash_responses_b64"].clear()
            self.assertFalse(visible())

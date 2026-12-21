"""Regression tests for Track C: regime_axes(None), A-share scoreboard preservation,
5 Regime Axes UI, reader Promotion-Gate S6 DOM enforcement, gold Track A allowlist,
same-origin S2/reader rewriting, leak_patterns, and GOLD_DEFER_GUARD_RE hardening.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_site, lint_site
from scripts.gir_core import leak_patterns
from scripts.models_v2 import regime_axes
from scripts.site_builder import (
    ashare_causal_panel,
    global_all_asset_panel,
    realtime_eval_panel,
    regime_axes_panel,
)


def _sample_ashare_panoramic() -> dict:
    return {
        "coverage": {"factor_graph_nodes": 54, "global_events_ingested": 6, "disclosures_parsed": 3},
        "active_factor_radar": [
            {
                "name_zh": "美债实际利率偏高",
                "ring_short_zh": "全球流动性",
                "a_share_impact": "bearish",
                "saturated_intensity": -0.72,
                "vol_only_intensity": 0.65,
                "sources": [{"title_zh": "FRED DFII10"}],
            },
            {
                "name_zh": "国内降准预期",
                "ring_short_zh": "国内信用",
                "a_share_impact": "bullish",
                "saturated_intensity": 0.58,
                "vol_only_intensity": 0.45,
                "sources": [{"title_zh": "PBOC OMO"}],
            },
            {
                "name_zh": "黄金红灯锁",
                "ring_short_zh": "合规约束",
                "a_share_impact": "compliance_lock",
                "saturated_intensity": -1.0,
                "vol_only_intensity": 0.0,
                "sources": [{"title_zh": "黄金快照"}],
            },
        ],
        "indices_12": [
            {
                "code": "000001",
                "name": "上证指数",
                "close": 3380.12,
                "est_pe": 13.8,
                "erp_pct": 5.6,
                "base_mispricing_pct": 4.2,
                "liquidity_val_adj_pct": 0.5,
                "news_spillover_val_adj_pct": -0.4,
                "adjusted_mispricing_pct": 4.3,
                "evidence_assessment": {
                    "price_evidence": {"valuation_status": "current", "risk_status": "current"},
                    "decision_basis": {"relative_valuation_pct": 4.3, "conclusion": "reviewed_axes"},
                    "market_risk": {"5": {"lo80_pct": -2.4, "hi80_pct": 2.9}},
                },
                "top_drivers": [{"name_zh": "国内降准预期", "eff_val_pct": 0.8}],
            }
        ],
        "sectors_31": [
            {
                "code": "801780",
                "sector_zh": "银行",
                "val_method_zh": "市净率锚",
                "pe": 6.1,
                "pb": 0.62,
                "dp_pct": 5.1,
                "vol_share_pct": 4.2,
                "crowded_level": "正常",
                "base_mispricing_pct": 6.5,
                "liquidity_val_adj_pct": 0.2,
                "news_spillover_val_adj_pct": -0.1,
                "evidence_assessment": {
                    "price_evidence": {"valuation_status": "current", "risk_status": "current"},
                    "decision_basis": {"relative_valuation_pct": 6.6, "conclusion": "reviewed_axes"},
                    "market_risk": {"5": {"lo80_pct": -1.8, "hi80_pct": 2.1}},
                },
            }
        ],
        "onshore_etfs_116": [
            {
                "code": "518660", "name": "工银黄金ETF", "channel": "境内黄金ETF",
                "asset_class": "gold", "val_method_zh": "实物金基准", "gold_locked": True,
                "base_mispricing_pct": 1.2, "liquidity_val_adj_pct": 0.0, "news_spillover_val_adj_pct": 0.0,
                "haircut_adj_pct": 0.0, "adjusted_mispricing_pct": 1.2,
                "cone_5d": {"factor_adjusted": {"lo80_pct": -2.5, "hi80_pct": 2.6}},
            },
            {
                "code": "518850", "name": "华夏黄金ETF", "channel": "境内黄金ETF",
                "asset_class": "gold", "val_method_zh": "实物金基准", "gold_locked": True,
                "base_mispricing_pct": 1.1, "liquidity_val_adj_pct": 0.0, "news_spillover_val_adj_pct": 0.0,
                "haircut_adj_pct": 0.0, "adjusted_mispricing_pct": 1.1,
                "cone_5d": {"factor_adjusted": {"lo80_pct": -2.5, "hi80_pct": 2.6}},
            },
            {
                "code": "518880", "name": "华安黄金ETF", "channel": "境内黄金ETF",
                "asset_class": "gold", "val_method_zh": "实物金基准", "gold_locked": True,
                "base_mispricing_pct": 1.0, "liquidity_val_adj_pct": 0.0, "news_spillover_val_adj_pct": 0.0,
                "haircut_adj_pct": 0.0, "adjusted_mispricing_pct": 1.0,
                "cone_5d": {"factor_adjusted": {"lo80_pct": -2.5, "hi80_pct": 2.6}},
            },
            {
                "code": "159934", "name": "易方达黄金ETF", "channel": "境内黄金ETF",
                "asset_class": "gold", "val_method_zh": "实物金基准", "gold_locked": True,
                "base_mispricing_pct": 1.0, "liquidity_val_adj_pct": 0.0, "news_spillover_val_adj_pct": 0.0,
                "haircut_adj_pct": 0.0, "adjusted_mispricing_pct": 1.0,
                "cone_5d": {"factor_adjusted": {"lo80_pct": -2.5, "hi80_pct": 2.6}},
            },
        ],
        "a_share_stocks_76": [
            {
                "code": "600519", "name": "贵州茅台", "sector_zh": "食品饮料", "stock_pe": 20.5,
                "peer_pe_benchmark": 24.0, "base_mispricing_pct": 8.0,
                "liquidity_val_adj_pct": 0.4, "news_spillover_val_adj_pct": -0.2,
                "evidence_assessment": {
                    "price_evidence": {"valuation_status": "current", "risk_status": "current"},
                    "decision_basis": {"relative_valuation_pct": 8.2, "conclusion": "reviewed_axes"},
                    "market_risk": {"5": {"lo80_pct": -3.1, "hi80_pct": 3.4}},
                },
            }
        ],
    }


def _sample_eval_report(*, drop_gaa_ashare: bool = False) -> dict:
    ap = _sample_ashare_panoramic()
    ax = regime_axes.compute_global_regime_axes(None)
    gaa = {
        "edition_id": "2026-12-16_0730",
        "universe_counts": {
            "equity_and_global_indices": 34, "commodity_benchmarks": 18,
            "industry_sectors_total": 54, "unique_etfs_evaluated": 181,
            "core_stocks_total": 231, "personal_channels_12": 12,
            "bespoke_causal_nodes_by_track": {"a_share": 54},
        },
        "global_compliance_audit": {"gold_locked_global": True, "gold_locked_etf_count": 13},
        "promotion_gate_status": {},
        "regime_axes_summary": regime_axes.summarize_regime_axes(ax),
        "cross_asset_scoreboard": [
            {
                "track_id": "a_share", "title_zh": "中国 A 股", "anchor_label_zh": "上证指数 3380.12",
                "scope_zh": "12 指数 · 31 申万行业 · 116 ETF · 76 核心股",
                "adjusted_mispricing_pct": 4.3, "status_zh": "多项证据已核",
                "backtest": {"cov80_5d_pct": 81.2, "cov80_20d_pct": 79.4, "crps_skill_20d_pct": 2.3},
            },
            {
                "track_id": "commodities", "title_zh": "黄金与全球大宗商品", "anchor_label_zh": "伦敦金 3750",
                "scope_zh": "18 大宗基准", "adjusted_mispricing_pct": -3.45, "status_zh": "红灯禁开新仓",
                "backtest": {"cov80_5d_pct": 80.0},
            },
        ],
    }
    if not drop_gaa_ashare:
        gaa["ashare_panoramic"] = ap
    return {
        "edition_id": "2026-12-16_0730",
        "snapshot_cutoff_cst": "2026-12-16T09:55:00+08:00",
        "model_status": {
            "ashare": "ready", "us": "ready", "hk": "ready",
            "global_satellites": "ready", "commodities": "ready",
            "fixed_income": "ready", "channels_12": "ready",
        },
        "gold_locked": True,
        "dual_track_signals": {
            "gold_authorization": {"mode": "left_base_only", "left_authorized": True, "left_cap_pct": 3.27},
        },
        "fsci_7factor": {"fsci_score_0_100": 42.0, "regime": "green_normal_diversification", "observed_components": 7},
        "risk_cones_5d": {},
        "risk_cones_20d": {},
        "risk_status": {},
        "ashare_panoramic": ap,
        "global_all_assets": gaa,
    }


class TestTrackCRegimeAxesAndScoreboardParity(unittest.TestCase):
    def test_compute_global_regime_axes_accepts_none(self) -> None:
        res = regime_axes.compute_global_regime_axes(None)
        self.assertEqual(res["axis_count"], 5)
        self.assertEqual(res["direction_mode"], "vol_only")
        self.assertFalse(res["promoted"])
        self.assertEqual(len(res["axes"]), 5)
        self.assertIn("银发〔2026〕42号", res["btc_compliance_notice"])

    def test_run_realtime_evaluation_preserves_ashare_in_global_all_assets(self) -> None:
        src = (ROOT / "scripts" / "run_realtime_evaluation.py").read_text(encoding="utf-8")
        self.assertNotIn('tracks.pop("ashare_panoramic"', src)
        self.assertIn('aggregated_ashare = tracks.get("ashare_panoramic")', src)

    def test_realtime_panel_defensive_ashare_pass_and_five_regime_axes_ui(self) -> None:
        # Even if global_all_assets omits ashare_panoramic, realtime_eval_panel defensively restores it!
        report = _sample_eval_report(drop_gaa_ashare=True)
        html_reader = realtime_eval_panel.render_realtime_eval_panel(
            report, compact=True, accuracy_href="scorecard.html", site_profile="reader"
        )
        # Never spurious "中国 A 股 · 证据待核"
        self.assertIn("多项证据已核", html_reader)
        self.assertNotIn("中国 A 股</strong><span class=\"status-chip chip-warn\">证据待核", html_reader)

        # 5 Regime Axes section rendered with all 5 axes + PBOC 42 notice
        self.assertIn('id="sec-regime-axes"', html_reader)
        self.assertIn('data-regime-axes="5"', html_reader)
        self.assertIn('data-direction-mode="vol_only"', html_reader)
        for axis_id, name_zh, _ in regime_axes.AXIS_SPECS:
            self.assertIn(f'data-axis-id="{axis_id}"', html_reader)
            self.assertIn(name_zh, html_reader)
        self.assertIn("银发〔2026〕42号", html_reader)

        # Unpromoted reader MUST NOT emit directional badges or signed relative valuation %
        self.assertNotIn("偏空承压", html_reader)
        self.assertNotIn("偏多托底", html_reader)
        self.assertNotIn("本期相对估值 +4.30%", html_reader)
        self.assertNotIn("综合估值偏离 -3.45%", html_reader)
        self.assertIn("事件波动", html_reader)
        self.assertIn("波动观察（未获方向授权）", html_reader)
        # Preserves calibrated 5d 80% risk cone and coverage
        self.assertIn("[-2.4%, +2.9%]", html_reader)
        self.assertIn("5日80%覆盖 81.2%", html_reader)

        # Lab profile preserves full directional readouts
        html_lab = realtime_eval_panel.render_realtime_eval_panel(
            report, compact=True, accuracy_href="equity-accuracy.html#realtime-eval", site_profile="lab"
        )
        self.assertIn("偏空承压", html_lab)
        self.assertIn("偏多托底", html_lab)
        self.assertIn("本期相对估值 +4.30%", html_lab)
        self.assertIn("综合估值偏离 -3.45%", html_lab)

    def test_gold_track_a_strict_allowlist_forbids_518880_and_159934(self) -> None:
        ap = _sample_ashare_panoramic()
        html = ashare_causal_panel.render_ashare_causal_panel(
            ap, compact=False, gold_left_base_only=True, site_profile="lab"
        )
        # Extract each ETF <tr>
        rows = {
            code: row_html
            for row_html in html.split("<tr ")
            for code in ("518660", "518850", "518880", "159934")
            if f">{code}<" in row_html
        }
        self.assertEqual(set(rows), {"518660", "518850", "518880", "159934"})
        self.assertIn("实物金左侧Track A · 右侧锁0%", rows["518660"])
        self.assertIn("实物金左侧Track A · 右侧锁0%", rows["518850"])
        self.assertNotIn("Track A", rows["518880"])
        self.assertIn("黄金右侧锁 · 新仓0%", rows["518880"])
        self.assertNotIn("Track A", rows["159934"])
        self.assertIn("黄金右侧锁 · 新仓0%", rows["159934"])

    def test_same_origin_rewrite_and_gate_s2_s3_s6_enforcement(self) -> None:
        # 1. Same-origin lab href rewriting & market query handling
        sample = (
            '<a href="https://nanless.github.io/global-investment-research/equity-accuracy.html#challengers">a</a>'
            '<a href="https://nanless.github.io/global-investment-research/equity-research.html#sw">b</a>'
            '<a href="https://nanless.github.io/global-investment-research/asset-news.html?market=gold">c</a>'
            '<a href="https://nanless.github.io/global-investment-research/asset-news.html?market=non-equity">d</a>'
            '<a href="https://nanless.github.io/global-investment-research/asset-news.html?market=a-share">e</a>'
            '<a href="https://example.com/equity-accuracy.html">ext</a>'
        )
        rewritten = build_site._strip_lab_links_for_reader(sample, base_prefix="../")
        self.assertIn('href="../scorecard.html"', rewritten)
        self.assertIn('href="../daily/gold-latest.html"', rewritten)
        self.assertIn('href="../channels.html"', rewritten)
        self.assertIn('href="../daily/a-share-latest.html"', rewritten)
        self.assertIn('href="https://example.com/equity-accuracy.html"', rewritten)
        self.assertNotIn("nanless.github.io/global-investment-research/equity-accuracy", rewritten)

        # 2. GOLD_DEFER_GUARD_RE rejects adversative pivots while allowing valid guards
        def _is_guarded(clause: str) -> bool:
            m = lint_site.GOLD_ACTIVE_BUY_RE.search(clause)
            self.assertIsNotNone(m, f"Expected buy match in {clause!r}")
            return lint_site._gold_action_is_guarded(clause, m)

        self.assertTrue(_is_guarded("红灯停暂不买入黄金"))
        self.assertTrue(_is_guarded("待黄灯亮起后再分批买入黄金"))
        self.assertFalse(_is_guarded("暂不追高但立即买入黄金"))
        self.assertFalse(_is_guarded("红灯停暂不买金然而直接加仓黄金ETF"))
        self.assertFalse(_is_guarded("暂不追高改为定投黄金"))
        self.assertFalse(_is_guarded("不追高不过转而买入黄金"))

        # 3. Leak patterns: A2/P2 exempt, V6.0 / 法证 / Subagent / Recursive Self-Improvement / Tier C / *.py / .gz blocked
        self.assertIsNone(lint_site._prose_priority_tag("美联储 A2/P2 级商票利差平稳"))
        self.assertIsNotNone(lint_site._prose_priority_tag("内部 P1 优先级待处理"))
        self.assertEqual(leak_patterns.strip_reader_version_tags("V6.0 升级与 V7.2.1 说明"), "升级与 说明")
        for tok in ("V6.0", "V7.4", "法证", "Subagent", "Recursive Self-Improvement", "Meta-RSI", "Tier C", "build_site.py", "archive.gz"):
            matched = bool(leak_patterns.VERSION_LEAK_RE.search(tok) or leak_patterns.READER_INTERNAL_LEAK_RE.search(tok))
            self.assertTrue(matched, f"Expected leak_patterns to catch {tok!r}")

        # 4. Gate S2 catches same-origin lab link & Gate S6 catches unpromoted directional DOM + 518880 Track A
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            bad_html = (
                '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
                "<title>Test</title></head><body><nav><a href=\"index.html\">首页</a></nav><main>"
                '<h1>测试</h1>'
                '<a href="https://nanless.github.io/global-investment-research/equity-accuracy.html">bad</a>'
                '<section class="rt-eval-section" id="sec-realtime-eval">'
                '<div class="gaa-score-card"><span class="gaa-card-metric val-pos">本期相对估值 +4.30%</span></div>'
                '<div class="causal-panel" id="sec-ashare-causal"><span class="status-chip chip-danger">偏空承压 0.72</span>'
                '<table><tbody><tr><td>华安黄金ETF 518880</td><td>实物金左侧Track A · 右侧锁0%</td></tr></tbody></table></div>'
                "</section>"
                "<p>包含 V6.0 与法证与 Recursive Self-Improvement 泄漏。</p>"
                "</main></body></html>"
            )
            idx_path = site / "index.html"
            idx_path.write_text(bad_html, encoding="utf-8")
            doc = lint_site.parse_html_file("index.html", idx_path, bad_html)
            parsed = {"index.html": doc}

            s2_errs: list[str] = []
            lint_site.run_gate_s2(site, parsed, s2_errs, [], profile="reader")
            self.assertTrue(any("equity-accuracy.html" in e for e in s2_errs), s2_errs)

            s3_errs: list[str] = []
            lint_site.run_gate_s3(site, [idx_path], parsed, s3_errs, [], profile="reader")
            self.assertTrue(any("V6.0" in e for e in s3_errs), s3_errs)
            self.assertTrue(any("法证" in e for e in s3_errs), s3_errs)

            s6_errs: list[str] = []
            lint_site.run_gate_s6(parsed, None, None, s6_errs, [], profile="reader", site_manifest={})
            self.assertTrue(any("sec-regime-axes" in e for e in s6_errs), s6_errs)
            self.assertTrue(any("偏空承压" in e for e in s6_errs), s6_errs)
            self.assertTrue(any("本期相对估值 +4.30%" in e for e in s6_errs), s6_errs)
            self.assertTrue(any("518880" in e and "Track A" in e for e in s6_errs), s6_errs)


if __name__ == "__main__":
    unittest.main()

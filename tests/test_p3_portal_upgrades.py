"""End-to-end tests for Phase P3 portal upgrades, calculators, on-demand kline.js & orphan archive."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from scripts import build_site, lint_site, run_realtime_evaluation
from scripts.site_builder import render_realtime_eval_panel, render_three_route_comparator

REPO_ROOT = Path(__file__).resolve().parent.parent


class PhaseP3PortalUpgradesTests(unittest.TestCase):
    def test_realtime_eval_panel_and_three_route_renderer(self) -> None:
        report = run_realtime_evaluation.run_evaluation(REPO_ROOT)
        panel_compact = render_realtime_eval_panel(report, compact=True)
        self.assertIn("sec-realtime-eval", panel_compact)
        self.assertIn("FSCI", panel_compact)
        self.assertIn("data-rt-horizon=\"5d\"", panel_compact)
        self.assertIn("data-rt-horizon=\"20d\"", panel_compact)
        if report["gold_locked"]:
            gdt = (report.get("dual_track_signals") or {}).get("gold_authorization") or {}
            if gdt.get("mode") == "left_base_only" and gdt.get("left_authorized") and float(gdt.get("left_cap_pct") or 0.0) > 0:
                self.assertIn(f"0.0%（右侧锁·实物左侧≤{float(gdt['left_cap_pct']):.2f}%单轨）", panel_compact)
            else:
                self.assertIn("0.0%（红灯锁）", panel_compact)

        panel_full = render_realtime_eval_panel(report, compact=False)
        self.assertIn("id=\"realtime-eval\"", panel_full)

        r3 = render_three_route_comparator()
        self.assertIn("data-route3-calc=\"1\"", r3)
        self.assertIn("data-r3-amt=\"1\"", r3)
        self.assertIn("爱尔兰 UCITS", r3)

    def test_on_demand_kline_js_and_p3_ui_elements_in_built_site(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "_site"
            build_site.build_site(out)

            # On-demand kline.js: present on chart-bearing pages, omitted on static guide/archive/channels
            self.assertIn("assets/kline.js", (out / "index.html").read_text(encoding="utf-8"))
            self.assertIn("assets/kline.js", (out / "charts.html").read_text(encoding="utf-8"))
            self.assertIn("assets/kline.js", (out / "screener.html").read_text(encoding="utf-8"))
            self.assertNotIn("assets/kline.js", (out / "guide.html").read_text(encoding="utf-8"))
            self.assertNotIn("assets/kline.js", (out / "archive.html").read_text(encoding="utf-8"))
            self.assertNotIn("assets/kline.js", (out / "channels" / "bonds.html").read_text(encoding="utf-8"))

            # Verify Phase P3 widgets embedded cleanly across target pages
            idx_html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("data-view-mode-btn=\"beginner\"", idx_html)
            self.assertIn("sec-realtime-eval", idx_html)
            self.assertIn("data-wcalc-tax=\"1\"", idx_html)
            self.assertIn("data-wcalc-mortgage=\"1\"", idx_html)
            self.assertIn("data-wcalc-offshore=\"1\"", idx_html)

            acc_html = (out / "equity-accuracy.html").read_text(encoding="utf-8")
            self.assertIn("id=\"realtime-eval\"", acc_html)

            scr_html = (out / "screener.html").read_text(encoding="utf-8")
            self.assertIn("data-ah-hold=\">1y\"", scr_html)
            self.assertIn("data-ah-hold=\"1m-1y\"", scr_html)
            self.assertIn("data-ah-hold=\"<=1m\"", scr_html)

            qdii_html = (out / "channels" / "qdii_mrf.html").read_text(encoding="utf-8")
            self.assertIn("sec-three-route-calc", qdii_html)
            etfs_html = (out / "etfs.html").read_text(encoding="utf-8")
            self.assertIn("sec-three-route-calc", etfs_html)

            # Strict S1-S7 lint must pass with 0 errors and 0 warnings
            self.assertEqual(lint_site.main([str(out), "--strict"]), 0)

    def test_app_js_syntax_valid_via_node(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        app_js = REPO_ROOT / "scripts" / "web_assets" / "app.js"
        res = subprocess.run([node, "--check", str(app_js)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

        # Verify #wl= share/import & X-Ray logic exist in app.js
        src = app_js.read_text(encoding="utf-8")
        for token in ("encodeShareHash", "importFromHash", "runXRay", "ahTaxRateForHold", "renderRoute3", "gir_view_mode"):
            self.assertIn(token, src)

        # Verify cleanEtfDisplayText matches Python _clean_etf_display_text across dynamic table, card, and modal
        m = __import__("re").search(r"function cleanEtfDisplayText\(txt\)[\s\S]*?\n  \}", src)
        self.assertIsNotNone(m)
        js_check = (
            m.group(0)
            + "; if (cleanEtfDisplayText('景顺长城纳指科技ETF（高危溢价！）') !== '景顺长城纳指科技ETF') process.exit(1);"
            + "if (cleanEtfDisplayText('黄金ETF（红灯锁）') !== '黄金ETF') process.exit(2);"
        )
        res_clean = subprocess.run([node, "-e", js_check], capture_output=True, text=True)
        self.assertEqual(res_clean.returncode, 0, res_clean.stderr)

    def test_source_archive_offloaded_cleanly_on_main(self) -> None:
        arch_dir = REPO_ROOT / "research" / "source-archive" / "2026-12-01_1130"
        self.assertTrue((arch_dir / "README.md").is_file())
        self.assertTrue((arch_dir / "manifest.json").is_file())
        self.assertFalse((arch_dir / "equity").exists())
        self.assertFalse((arch_dir / "gold").exists())


if __name__ == "__main__":
    unittest.main()

"""Unit tests for M2 portal upgrades: K-line terminal, global multi-index priority,
3-slot (0730/1130/1800) site builder support, Wallet Calculator Gold-lock,
27-pair A/H after-tax matrix, QDII channel comparison, and Gate S7 linter.
"""

from __future__ import annotations

from collections import Counter
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import build_site  # noqa: E402
import lint_site  # noqa: E402
from gir_core.gold_authorization import ENTRY_GATE_IDS  # noqa: E402
from tests._site_fixture import (  # noqa: E402
    get_prebuilt_site_if_available,
    get_shared_readonly_site,
    verify_shared_site_strict_lint,
)


class TestQdiiQueueCalculator(unittest.TestCase):
    def test_discrete_installments_and_fundable_same_day(self):
        if not shutil.which("node"):
            self.skipTest("Node.js is needed for the JavaScript runtime check")
        asset = ROOT / "scripts" / "web_assets" / "app.js"
        source = asset.read_text(encoding="utf-8")
        start = source.index("  function qdiiQueueBreakeven(")
        stop = source.index("  const qdiiCalc =", start)
        harness = source[start:stop] + """
        const trials = [
          [10000, 10000, 5], [10000, 9500, 10], [10000, 5000, 10],
          [23000, 10000, 10], [10000, 100, -2], [5000000000, 1000, 5],
        ];
        console.log(JSON.stringify(trials.map(args => qdiiQueueBreakeven(...args))));
        """
        output = subprocess.run(["node", "-e", harness], check=True, capture_output=True, text=True)
        same_day, large_first, equal, uneven, discount, long_queue = json.loads(output.stdout)
        self.assertIsNone(same_day)
        self.assertIsNone(large_first)
        self.assertAlmostEqual(equal, 100 * (11.0 / 9.0 - 1), places=8)
        nav_growth = 1 + uneven / 100
        self.assertAlmostEqual(10000 + 10000 / nav_growth**0.5 + 3000 / nav_growth, 23000 / 1.1, places=6)
        self.assertEqual(discount, 0)
        self.assertGreater(long_queue, 10)


class TestThreeSlotSiteSupport(unittest.TestCase):
    def test_session_label_and_due_edition_support_midday_1130(self):
        self.assertEqual(build_site.session_label_from_hhmm("0730"), ("morning", "早报 07:30"))
        self.assertEqual(build_site.session_label_from_hhmm("1130"), ("midday", "午报 11:30"))
        self.assertEqual(build_site.session_label_from_hhmm("1800"), ("evening", "晚报 18:00"))
        self.assertEqual(build_site._fmt_due_edition("2026-11-27_0730"), "计划于 11/27 07:30 早报复查")
        self.assertEqual(build_site._fmt_due_edition("2026-11-27_1130"), "计划于 11/27 11:30 午报复查")
        self.assertEqual(build_site._fmt_due_edition("2026-11-30_1800"), "计划于 11/30 18:00 晚报复查")
        self.assertEqual(build_site._fmt_due_edition("2026-11-30"), "计划于 11/30 复查")
        self.assertIn("ed-midday", build_site._edition_pill_html("midday"))
        self.assertIn("午刊", build_site._edition_pill_html("midday"))

    def test_footer_distinguishes_original_edition_slot_from_data_reference(self):
        for kind, timestamp, label in (
            ("daily", "2026-11-29 早报 07:30", "原稿班次"),
            ("tool", "2026-11-29 08:02 北京时间", "资料基准"),
        ):
            with self.subTest(kind=kind):
                page = build_site.render_page_shell(
                    title="测试页面", active_nav="gold", base_prefix="", content_html="",
                    doc_kind=kind, footer_ts=timestamp,
                )
                self.assertIn(f" · {label} {timestamp}</p>", page)
                self.assertNotIn("准时交付", page)

    def test_discover_dailies_accepts_1130_and_excludes_retired_1630(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eq_arch = root / "equity" / "daily" / "archive" / "2026-11"
            eq_arch.mkdir(parents=True)
            (eq_arch / "2026-11-27_0730_a_share.md").write_text("# m", encoding="utf-8")
            (eq_arch / "2026-11-27_1130_a_share.md").write_text("# mid", encoding="utf-8")
            (eq_arch / "2026-11-27_1630_us_stock.md").write_text("# retired", encoding="utf-8")
            (eq_arch / "2026-11-27_1800_a_share.md").write_text("# eve", encoding="utf-8")
            gd_arch = root / "gold" / "daily" / "archive" / "2026-11"
            gd_arch.mkdir(parents=True)
            (gd_arch / "2026-11-27_1130_午报.md").write_text("# gmid", encoding="utf-8")
            with patch.multiple(build_site, GOLD_DIR=root / "gold", EQUITY_DIR=root / "equity"):
                items, _ = build_site.discover_dailies()
            slugs = [it.slug for it in items]
            self.assertIn("a-share-2026-11-27-1130", slugs)
            self.assertIn("gold-2026-11-27-1130", slugs)
            self.assertNotIn("us-stock-2026-11-27-1630", slugs)
            mid_item = next(it for it in items if it.slug == "a-share-2026-11-27-1130")
            self.assertEqual(mid_item.session_key, "midday")
            self.assertEqual(mid_item.session_label, "午报 11:30")

    def test_archive_page_preserves_midday_session_filter(self):
        sample_items = [
            build_site.DailyItem(
                market="a-share",
                date_str="2026-11-27",
                hhmm="0730",
                rev=1,
                session_key="morning",
                session_label="早报 07:30",
                slug="a-share-2026-11-27-0730",
                source_path=Path("a1.md"),
                title="A股早报",
                edition_type="main",
            ),
            build_site.DailyItem(
                market="a-share",
                date_str="2026-11-27",
                hhmm="1130",
                rev=1,
                session_key="midday",
                session_label="午报 11:30",
                slug="a-share-2026-11-27-1130",
                source_path=Path("a2.md"),
                title="A股午报",
                edition_type="midday",
            ),
            build_site.DailyItem(
                market="a-share",
                date_str="2026-11-27",
                hhmm="1800",
                rev=1,
                session_key="evening",
                session_label="晚报 18:00",
                slug="a-share-2026-11-27-1800",
                source_path=Path("a3.md"),
                title="A股晚报",
                edition_type="main",
            ),
        ]
        html = build_site.build_archive_page(sample_items, [], {"a-share": 76}, 231, 28)
        self.assertIn('data-arc-session="midday"', html)
        self.assertIn("午报 (11:30)", html)
        self.assertIn('data-session="midday"', html)
        self.assertIn('data-session="morning"', html)
        self.assertIn('data-session="evening"', html)

        app_js = (ROOT / "scripts" / "web_assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('arcState.session === "all" || s === arcState.session', app_js)
        self.assertNotIn('s === "midday" ? "evening"', app_js)


class TestMultiIndexPriorityAndCharts(unittest.TestCase):
    def _run_kline_js(self, script):
        if not shutil.which("node"):
            self.skipTest("Node.js is needed for the JavaScript runtime check")
        harness = """
const fs = require('node:fs');
const vm = require('node:vm');
const window = {};
const document = {documentElement: {}, readyState: 'loading', addEventListener() {}};
let fetchMock;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), {
  window, document, MutationObserver: class {observe() {}},
  fetch: (...args) => fetchMock(...args)
});
"""
        run = subprocess.run(
            ["node", "-e", harness + script, str(ROOT / "scripts" / "web_assets" / "kline.js")],
            capture_output=True, text=True, check=True,
        )
        return json.loads(run.stdout)

    def test_a_share_priority_leads_with_sse_composite(self):
        fake_manifest = {
            "catalog": [
                {"id": "idx_sh000001", "latest_close": 3890.12, "change_pct": 0.45, "latest_date": "2026-11-26"},
                {"id": "idx_sh000300", "latest_close": 4560.88, "change_pct": -0.18, "latest_date": "2026-11-26"},
                {"id": "idx_sz399001", "latest_close": 12450.00, "change_pct": 0.31, "latest_date": "2026-11-26"},
                {"id": "idx_sh000510", "latest_close": 4910.20, "change_pct": 0.12, "latest_date": "2026-11-26"},
                {"id": "idx_sz399006", "latest_close": 2380.50, "change_pct": 1.05, "latest_date": "2026-11-26"},
                {"id": "idx_sh000688", "latest_close": 1020.40, "change_pct": 0.88, "latest_date": "2026-11-26"},
                {"id": "idx_hkHSI", "latest_close": 25410.00, "change_pct": -0.52, "latest_date": "2026-11-26"},
                {"id": "idx_SPX", "latest_close": 6592.30, "change_pct": 0.64, "latest_date": "2026-11-26"},
                {"id": "cmd_XAU", "latest_close": 4555.00, "change_pct": -0.30, "latest_date": "2026-11-26"},
            ]
        }
        eq_state = {
            "markets": {
                "a_share": {
                    # Structured index_matrix overrides manifest value cleanly
                    "index_matrix": [
                        {"id": "idx_sh000001", "value": 3912.34, "change_pct": 0.77},
                    ],
                    "benchmark_sse": 3800.00,
                    "benchmark_csi300": 4500.00,
                }
            }
        }
        groups = build_site._resolve_multi_index_groups({}, eq_state, fake_manifest)
        a_ids = [r["id"] for r in groups["a_share"]]
        self.assertEqual(a_ids[:7], [
            "idx_sh000001",
            "idx_sh000300",
            "idx_sz399001",
            "idx_sh000510",
            "idx_sh000016",
            "idx_sz399006",
            "idx_sh000688",
        ])
        self.assertEqual(len(a_ids), 12)
        self.assertEqual(groups["a_share"][0]["value_disp"], "3,912.34")
        self.assertEqual(groups["a_share"][1]["value_disp"], "4,560.88")
        self.assertEqual([r["id"] for r in groups["hk_stock"][:3]], ["idx_hkHSI", "idx_hkHSTECH", "idx_hkHSCEI"])
        self.assertEqual(len(groups["us_stock"]), 8)
        self.assertEqual(groups["us_stock"][0]["id"], "idx_SPX")
        self.assertEqual(groups["us_stock"][-1]["id"], "idx_VIX")

    def test_cockpit_and_charts_handle_missing_manifest_gracefully(self):
        gold = {"new_buy_allowed": False, "tier_code": "Tier 0", "as_of_short": "2026-11-27 07:30"}
        eq = {"as_of_cst": "2026-11-27T07:30:00+08:00", "markets": {"a_share": {"benchmark_sse": 3910.0, "benchmark_csi300": 4570.0}}}
        cockpit = build_site.build_cockpit_page(gold, eq, {}, {"a-share": 76}, kline_manifest=None)
        self.assertIn("crisis-ribbon", cockpit)
        self.assertNotIn("vix-spark-svg", cockpit)
        self.assertIn("vix-spark-svg", build_site._render_vix_sparkline_svg({
            "vix_10d_session_closes": [
                {"date": "2026-11-24", "close": 26.36},
                {"date": "2026-11-25", "close": 28.29},
            ],
        }))
        self.assertIn("sec-kline-deck", cockpit)
        self.assertIn("wcalc-card", cockpit)
        # SSE must appear before CSI 300 inside the A-share card matrix
        card = cockpit.split('id="card-a-share"', 1)[1].split("</article>", 1)[0]
        self.assertEqual(re.findall(r'data-kline-jump="([^"]+)"', card)[:4],
                         ["idx_sh000001", "idx_sh000300", "idx_sz399001", "idx_sh000510"])

        multi_idx = build_site._resolve_multi_index_groups(gold, eq, None)
        charts_body = build_site.build_charts_page(gold, eq, multi_idx, [], None, None)
        self.assertIn("kline-terminal-mount", charts_body)
        self.assertIn("kline-meta-bridge", charts_body)
        self.assertIn("红灯观察期", charts_body)
        self.assertGreater(len(charts_body), 3000)

    def test_quotes_keep_price_change_and_attribution_in_one_observation(self):
        equity = {"as_of_cst": "2026-11-28T12:00:00+08:00", "markets": {"a_share": {"index_matrix": [
            {"id": "idx_sh000001", "value": 3901, "as_of": "2026-11-27 官收", "source_label": "上交所"},
            {"id": "idx_sh000300", "value": None, "change_pct": 55, "as_of": "2026-11-27 盘中"},
        ]}}}
        manifest = {"catalog": [
            {"id": "idx_sh000001", "latest_close": 3800, "change_pct": 9, "latest_date": "2026-11-26", "provider": "tencent_newfqkline"},
            {"id": "idx_sh000300", "latest_close": 4200, "change_pct": -1, "latest_date": "2026-11-26", "stale": True, "provider": "tencent_newfqkline"},
        ]}
        groups = build_site._resolve_multi_index_groups({}, equity, manifest)
        sse, csi, *_ = groups["a_share"]
        self.assertEqual((sse["value"], sse["change_pct"]), (3901, None))
        self.assertEqual((csi["value"], csi["change_pct"]), (4200, -1))
        self.assertIn("2026-11-27 · 官收 · 上交所", build_site._render_idx_tile(sse, "a_share"))
        self.assertIn("涨跌待核", build_site._render_idx_tile(sse, "a_share"))
        deck = build_site._render_daily_kline_strip("a-share", groups)
        self.assertIn("2026-11-26 · 沿用报价 · 腾讯行情", deck)
        self.assertNotIn("2026-11-28", deck)

    def test_index_decks_reject_same_day_closes_past_the_edition_cutoff(self):
        edition = "2026-11-30_1130"
        state = {
            "edition_id": edition,
            "as_of_cst": "2026-11-30T11:45:00+08:00",
            "markets": {"a_share": {"index_matrix": [
                {"id": "idx_sh000001", "value": 3901, "as_of": "2026-11-30 11:30 盘中"},
                {"id": "idx_sh000300", "value": 98765.43, "as_of": "2026-11-30 15:00 官收"},
                {"id": "idx_sz399001", "value": 2112, "as_of": "2026-11-30T11:30:00+08:00", "quote_status": "午盘"},
                {"id": "idx_sh000510", "value": 2901, "as_of": "2026-12-01 15:00 官收"},
                {"id": "idx_sh000016", "value": 2113, "as_of": "2026-11-30 官收"},
            ]}, "us_stock": {"index_matrix": [
                {"id": "idx_NDX", "value": 81920, "as_of": "2026-11-30 09:30 EST 盘中"},
            ]}},
        }
        rows = [
            {"id": symbol, "latest_date": "2026-11-30", "latest_close": 55443, "stale": False}
            for symbol in ("idx_sh000300", "idx_hkHSI", "idx_IXIC", "idx_VIX", "etf_513800", "etf_VXUS")
        ]
        manifest = {"edition_id": edition, "catalog": rows}
        by_id = {
            row["id"]: row
            for group in build_site._resolve_multi_index_groups({}, state, manifest).values()
            for row in group
        }
        for row in rows:
            with self.subTest(symbol=row["id"]):
                self.assertIsNone(by_id[row["id"]]["value"])
        self.assertEqual(by_id["idx_sh000001"]["value"], 3901)
        self.assertEqual(by_id["idx_sh000001"]["quote_status"], "盘中")
        self.assertEqual(by_id["idx_sz399001"]["value"], 2112)
        self.assertEqual(by_id["idx_sz399001"]["quote_status"], "午盘")
        self.assertIsNone(by_id["idx_sh000510"]["value"])
        self.assertIsNone(by_id["idx_sh000016"]["value"])
        self.assertIsNone(by_id["idx_NDX"]["value"])
        rows[2]["latest_date"] = "2026-11-27"
        us_rows = build_site._resolve_multi_index_groups({}, state, manifest)["us_stock"]
        self.assertEqual(us_rows[1]["value"], 55443)
        self.assertEqual(us_rows[1]["quote_date"], "2026-11-27")
        wrong_edition = dict(manifest, edition_id="2026-11-27_1800")
        self.assertIsNone(build_site._resolve_multi_index_groups({}, state, wrong_edition)["us_stock"][1]["value"])

    def test_daily_close_uses_declared_calendar_and_us_local_date(self):
        holiday = {"date_cst": "2026-11-26", "type": "partial_holiday", "markets_affected": ["us_stock"]}
        cutoff = "2026-11-28T07:30:00+08:00"
        self.assertFalse(build_site._closing_quote_available("2026-11-26", "us-stock", cutoff, [holiday]))
        self.assertFalse(build_site._closing_quote_available("2026-11-28", "a-share", cutoff))
        self.assertTrue(build_site._closing_quote_available("2026-11-27", "a-share", cutoff, [holiday]))
        half_day = {"date_cst": "2026-11-27", "type": "half_day", "markets_affected": ["us_stock"]}
        self.assertFalse(build_site._closing_quote_available(
            "2026-11-27", "us-stock", "2026-11-28T02:05:00+08:00", [half_day], close_delay_minutes=15,
        ))
        self.assertTrue(build_site._closing_quote_available(
            "2026-11-27", "us-stock", "2026-11-28T02:15:00+08:00", [half_day], close_delay_minutes=15,
        ))

    def test_dated_home_benchmark_reviews_identify_post_publication_data(self):
        state = {
            "edition_id": "2026-11-30_1800", "as_of_cst": "2026-11-30T22:01:00+08:00",
            "markets": {"hk_stock": {"hsahp_index": 136.50, "hsahp_observation_date": "2026-11-30"}},
            "non_us_global_satellite": {"markets": [
                {"id": "jp", "benchmarks": [{"code": "TOPIX", "value": 3815.20, "as_of": "2026-11-27 官收"}]},
                {"id": "eu", "benchmarks": [{"code": "GDAXI", "value": 25455.32, "as_of": "2026-11-30T14:41:48+01:00 盘中"}]},
                {"id": "tw_kr"}, {"id": "in"}]},
        }
        reviews = build_site.report_corrections.read_benchmark_quote_reviews(ROOT, state)
        corrected = dict(state, benchmark_quote_reviews=reviews)
        grouped = build_site._resolve_multi_index_groups({}, corrected)
        rows = {row["id"]: row for group in grouped.values() for row in group}
        self.assertEqual((rows["idx_HSAHP"]["quote_date"], rows["idx_HSAHP"]["value"], rows["idx_HSAHP"]["change_pct"]),
                         ("2026-11-30", 136.5, -1.02))
        self.assertEqual((rows["idx_TOPIX"]["quote_date"], rows["idx_TOPIX"]["value"], rows["idx_TOPIX"]["change_pct"]),
                         ("2026-11-30", 3878.66, 1.66))
        self.assertIn("2026-12-01 00:52", rows["idx_TOPIX"]["quote_detail"])
        self.assertIn("2026-11-27 曾记录 3,815.20", rows["idx_TOPIX"]["quote_detail"])
        self.assertIn("北京时间 2026-11-30 21:41:48", rows["idx_GDAXI"]["quote_detail"])
        self.assertFalse(build_site.report_corrections.read_benchmark_quote_reviews(
            ROOT, dict(state, as_of_cst="2026-11-30T22:01:01+08:00")))
        state["markets"]["hk_stock"]["hsahp_index"] = 123.00
        revised_hk = build_site._resolve_multi_index_groups({}, corrected)["hk_stock"][-1]
        self.assertEqual((revised_hk["value"], revised_hk["change_pct"]), (123.00, None))
        html = build_site.build_cockpit_page({}, corrected, {}, {})
        regional = html.split('id="card-nonus"', 1)[1].split("</article>", 1)[0]
        self.assertEqual(re.findall(r'data-kline-jump="([^"]+)"', regional), [
            "idx_N225", "idx_TOPIX", "idx_GDAXI", "idx_STOXX50E", "idx_FCHI", "idx_FTSE", "idx_TWII", "idx_KS11", "idx_NSEI"])
        hk = html.split('id="card-hk-stock"', 1)[1].split("</article>", 1)[0]
        self.assertIn('data-kline-jump="idx_HSAHP"', hk)
        self.assertIn('href="screener.html#view=ah-matrix"', hk)

    def test_vix_daily_comparison_keeps_the_cboe_reference_day(self):
        vix = {"id": "idx_VIX", "value": 23.81, "change_pct": -11.16, "as_of": "2026-11-27 Cboe历史日线",
               "previous_observation_date": "2026-11-26",
               "source_url": "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"}
        state = {"as_of_cst": "2026-11-30T22:01:00+08:00", "markets": {"us_stock": {"index_matrix": [vix]}}}
        row = build_site._resolve_multi_index_groups({}, state)["us_stock"][-1]
        self.assertEqual((row["quote_status"], row["quote_source"], row["quote_detail"]),
                         ("官收", "Cboe 历史日线", "涨跌较 2026-11-26"))
        vix["source_url"] = "https://example.org/vix"
        self.assertEqual(build_site._resolve_multi_index_groups({}, state)["us_stock"][-1]["quote_status"], "盘口待核")

    def test_non_us_dashboard_and_deck_share_exchange_local_close_cutoff(self):
        edition = "2026-11-30_1800"
        state = {
            "edition_id": edition, "as_of_cst": "2026-11-30T18:00:00+08:00",
            "non_us_global_satellite": {"markets": [
                {"id": "jp", "name": "日本股市", "kline_id": "idx_N225", "benchmarks": [
                    {"code": "N225", "value": 55750, "as_of": "2026-11-30 官收"},
                ]},
                {"id": "eu", "name": "欧洲股市", "kline_id": "idx_GDAXI", "benchmarks": [
                    {"code": "GDAXI", "value": 66750, "as_of": "2026-11-30 官收"},
                ]},
                {"id": "in", "name": "印度股市", "kline_id": "idx_NSEI", "benchmarks": [
                    {"code": "NSEI", "value": 66850, "as_of": "2026-11-30 官收"},
                ]},
            ]},
        }
        manifest = {"edition_id": edition, "catalog": [
            {"id": "idx_GDAXI", "latest_date": "2026-11-30", "latest_close": 66700},
            {"id": "idx_STOXX50E", "latest_date": "2026-11-30", "latest_close": 66910},
            {"id": "etf_IB01", "latest_date": "2026-11-30", "latest_close": 66920},
            {"id": "idx_TWII", "latest_date": "2026-11-27", "latest_close": 55550},
        ]}
        rows = {row["id"]: row for group in build_site._resolve_multi_index_groups({}, state, manifest).values() for row in group}
        for symbol in ("idx_GDAXI", "idx_STOXX50E", "etf_IB01"):
            self.assertIsNone(rows[symbol]["value"], symbol)
        self.assertEqual(rows["idx_N225"]["value"], 55750)
        self.assertEqual(rows["idx_NSEI"]["value"], 66850)
        self.assertEqual(rows["idx_TWII"]["value"], 55550)
        html = build_site.build_cockpit_page({}, state, {}, {}, kline_manifest=manifest)
        card = html.split('id="card-nonus"', 1)[1].split("</article>", 1)[0]
        self.assertIn("55,750.00", card)
        self.assertIn("66,850.00", card)
        self.assertIn("行情待核", card)
        self.assertNotIn("66,750.00", html)
        self.assertNotIn("66,700.00", html)
        self.assertFalse(build_site._closing_quote_available("2026-07-10", "de-stock", "2026-07-10T23:35:00+08:00"))
        self.assertTrue(build_site._closing_quote_available("2026-07-10", "de-stock", "2026-07-11T00:00:00+08:00"))
        self.assertFalse(build_site._closing_quote_available("2026-11-30", "de-stock", "2026-12-01T00:59:00+08:00"))
        self.assertTrue(build_site._closing_quote_available("2026-11-30", "de-stock", "2026-12-01T01:00:00+08:00"))

    def test_dated_cash_quote_cannot_be_reintroduced_through_undated_scalar(self):
        state = {
            "as_of_cst": "2026-11-30T12:00:00+08:00",
            "markets": {"a_share": {"benchmark_sse": 67890, "index_matrix": [
                {"id": "idx_sh000001", "value": 67890, "as_of": "2026-11-30 11:30 官收"},
                {"id": "idx_sh000300", "value": 67893, "as_of": "2026-11-30 11:30 午收"},
                {"id": "idx_sz399001", "value": 67894, "as_of": "2026-11-30 11:99 盘中"},
            ]}, "us_stock": {"index_matrix": [
                {"id": "idx_NDX", "value": 67891, "observation_date": "2026-11-30"},
                {"id": "idx_SPX", "value": 67892, "as_of": "2026-11-28 2:00+08:00 官收"},
            ]}},
            "calendar_overrides": [
                {"date_cst": "2026-11-27", "markets_affected": ["us_stock"], "type": "half_day"},
            ],
        }
        manifest = {"catalog": [
            {"id": "idx_sh000001", "latest_date": "2026-11-27", "latest_close": 67889},
        ]}
        groups = build_site._resolve_multi_index_groups({}, state, manifest)
        self.assertEqual(groups["a_share"][0]["value"], 67889)
        self.assertEqual(groups["a_share"][1]["value"], 67893)
        self.assertIsNone(groups["a_share"][2]["value"])
        self.assertEqual(groups["us_stock"][0]["quote_date"], "2026-11-27")
        self.assertIsNone(groups["us_stock"][2]["value"])
        html = build_site.build_cockpit_page({}, state, {}, {}, kline_manifest=manifest)
        self.assertIn('<div class="m-hero-num">67,889.00</div>', html)
        self.assertNotIn("67,890.00", html)

    def test_rates_quote_moves_use_basis_points_for_signed_yields(self):
        manifest = {"catalog": [
            {"id": "rate_DFII10", "latest_date": "2026-11-27", "latest_close": 0.0, "prev_close": -0.5,
             "change_pct": -100, "unit": "%", "bars_count": 2},
            {"id": "rate_US10Y", "latest_date": "2026-11-27", "latest_close": 4.3, "prev_close": 0.0,
             "change_pct": 0, "unit": "%", "bars_count": 1},
        ]}
        groups = build_site._resolve_multi_index_groups({}, {"as_of_cst": "2026-11-28T18:00:00+08:00"}, manifest)
        rows = {row["id"]: row for row in groups["bonds_reits"]}
        self.assertIsNone(rows["rate_DFII10"]["change_pct"])
        self.assertEqual(rows["rate_DFII10"]["change_bp"], 50)
        self.assertIn("+50.00 bp", build_site._render_idx_tile(rows["rate_DFII10"], "bonds_reits"))
        self.assertIsNone(rows["rate_US10Y"]["change_bp"])

    def test_kline_quote_change_uses_signed_closes_and_discloses_cache(self):
        result = self._run_kline_js("""
const {catalogQuoteChange, catalogQuoteAttribution} = window.GIRKline;
console.log(JSON.stringify([
  catalogQuoteChange({id:'rate_DFII10', prev_close:-0.5, latest_close:0, unit:'%', bars_count:2}).text,
  catalogQuoteChange({id:'rate_DFII10', prev_close:0, latest_close:0.6, unit:'%', bars_count:3}).text,
  catalogQuoteChange({id:'spread_test', prev_close:-20, latest_close:-14, unit:'bp', bars_count:2}).text,
  catalogQuoteChange({id:'rate_DFII10', prev_close:0, latest_close:0.6, unit:'%', bars_count:1}).text,
  catalogQuoteChange({id:'idx_SPX', prev_close:100, latest_close:102, unit:'点'}).text,
  catalogQuoteAttribution({latest_date:'2026-11-27', stale:true, provider:'us_treasury_csv'})
]));
""")
        self.assertEqual(result, [
            "+50.00 bp", "+60.00 bp", "+6.00 bp", "涨跌待核", "+2.00%",
            "行情日 2026-11-27 · 沿用旧缓存 · 原采集时刻未留存 · 美国财政部官曲",
        ])

    def test_kline_readouts_use_frozen_date_venue_and_calendar_and_fall_back_safely(self):
        from scripts import kline_quote_clock
        state_dir = ROOT / "equity/state"
        ids = ["idx_GDAXI", "idx_FCHI", "idx_STOXX50E", "idx_FTSE", "idx_N225", "idx_sh000001",
               "idx_hkHSI", "idx_SPX", "idx_VIX", "etf_513800", "etf_IB01", "fx_USDCNH", "cmd_XAU", "rate_US10Y"]
        calendar = [{"date_cst": "2026-11-27", "markets_affected": ["us_stock"], "type": "half_day"}]
        def version(stamp, day):
            catalog = [{"id": k, "latest_date": day, "latest_close": 123} for k in ids]
            manifest = {"catalog": catalog, "schema_version": "1.0", "edition_id": "test", "generated_at_cst": stamp}
            return [manifest, kline_quote_clock.bundle(manifest, state_dir, calendar, stamp)]

        samples = [
            version("2026-11-30T22:20:19+08:00", "2026-11-30"),
            version("2026-12-01T01:06:00+08:00", "2026-11-30"),
            version("2026-07-01T21:20:00+08:00", "2026-07-01"),
            version("2026-11-30T11:30:00+08:00", "2026-11-30"),
            version("2026-11-28T02:05:00+08:00", "2026-11-27"),
            version("2026-11-30T23:30:00+08:00", "2026-11-30"),
        ]
        samples.append(version("2026-11-30T23:15:00+08:00", "2026-11-30"))
        samples[-1][1]["edition_id"] = "previous"
        result = self._run_kline_js("const fixtures = " + json.dumps(samples) + """
async function run(fixture) {
  const [manifest, clock] = fixture;
  fetchMock = async url => ({ok:true, json:async () => url.includes('kline-quote-clock') ? clock : manifest});
  const api = window.GIRKline;
  const data = await api.loadManifest('/' + manifest.generated_at_cst + '/');
  return Object.fromEntries(data.catalog.map(item => [item.id,
    [api.catalogQuoteAttribution(item), api.barPriceLabel(item, item.latest_date),
     api.barPriceLabel(item, '2025-12-24'), item.latest_close]]));
}
(async () => { const output = [];
  for (const fixture of fixtures) output.push(await run(fixture));
  console.log(JSON.stringify(output));
})();
""")
        during, after, summer, midday, early, us_open, stale_clock = result
        for key in ids[:4]:
            self.assertIn("盘中暂值", during[key][0])
            self.assertIn("北京时间 2026-11-30 22:20", during[key][0])
            self.assertIn("当地 14:20" if key == "idx_FTSE" else "当地 15:20", during[key][0])
            self.assertEqual(during[key][1:], ["盘中最后价", "收", 123])
            self.assertNotIn("暂值", after[key][0])
            self.assertEqual(after[key][1], "收")
            self.assertIn("当地 14:20" if key == "idx_FTSE" else "当地 15:20", summer[key][0])
        self.assertNotIn("暂值", during["idx_N225"][0])
        for key in ["idx_sh000001", "idx_hkHSI", "etf_513800"]:
            self.assertEqual(midday[key][1], "盘中最后价")
        self.assertEqual(us_open["idx_SPX"][1], "盘中最后价")
        self.assertEqual(early["idx_SPX"][1], "收")
        self.assertEqual(early["idx_VIX"][1], "盘中最后价")
        for key in ["fx_USDCNH", "cmd_XAU"]:
            self.assertEqual(midday[key][1:3], ["来源日线末值", "来源日线末值"])
        self.assertEqual(midday["rate_US10Y"][1], "当日观测值")
        self.assertEqual(stale_clock["idx_SPX"][1], "来源日线末值")

    def test_kline_clock_carries_original_day_and_rejects_holidays_and_premarket(self):
        from scripts import kline_quote_clock
        day = "2026-11-30"
        rules = [{"date_cst": day, "markets_affected": ["hk_stock"], "type": "full_holiday"}]
        manifest = {"edition_id": "test", "generated_at_cst": "2026-11-30T08:20:00+08:00", "catalog": [
            {"id": "idx_sh000001", "latest_date": day}, {"id": "idx_hkHSI", "latest_date": day},
            {"id": "idx_SPX", "latest_date": "2026-11-27", "stale": True},
            {"id": "etf_513800", "latest_date": day},
        ]}
        rows = kline_quote_clock.bundle(manifest, ROOT / "equity/state", rules, manifest["generated_at_cst"])["rows"]
        self.assertEqual(rows["idx_sh000001"]["status"], "unconfirmed")
        self.assertEqual(rows["idx_hkHSI"]["status"], "unconfirmed")
        self.assertEqual(rows["idx_SPX"], {"day": "2026-11-27", "status": "cached", "market": "us-stock"})
        self.assertEqual(rows["etf_513800"]["market"], "a-share")
        manifest["generated_at_cst"] = "2026-11-30T15:05:00+08:00"
        spanning = kline_quote_clock.bundle(manifest, ROOT / "equity/state", rules, "2026-11-30T14:55:00+08:00")
        self.assertEqual(spanning["rows"]["idx_sh000001"]["status"], "unconfirmed")

    def test_kline_fetch_revalidates_manifest_and_reloads_a_mismatched_shard(self):
        result = self._run_kline_js("""
const id = 'idx_sh000001';
const current = {edition_id:'2026-11-28_1130', generated_at_cst:'2026-11-28T12:33:25+08:00'};
const old = {...current, generated_at_cst:'2026-11-28T12:31:25+08:00'};
const manifest = {...current, catalog:[{id, shard:'core'}], shards:{core:{file:'core.json'}}};
const shard = (version, price) => ({...version, shard:'core', series:{[id]:{bars:[['2026-11-27',price,price,price,price]]}}});
const calls = [];
const responses = [null, manifest, shard(old, 1), shard(current, 2)];
fetchMock = async (url, {cache}) => {
  const data = responses.shift();
  calls.push([url, cache]);
  return {ok: data != null, json: async () => data};
};
(async () => {
  const first = await window.GIRKline.loadSeries(id, './');
  const second = await window.GIRKline.loadSeries(id, './');
  const third = await window.GIRKline.loadSeries(id, './');
  console.log(JSON.stringify({statuses:[first.status, second.status, third.status], close:second.bars[0].c, calls}));
})();
""")
        self.assertEqual(result["statuses"], ["no_manifest", "ok", "ok"])
        self.assertEqual(result["close"], 2)
        self.assertEqual([call[1] for call in result["calls"]], ["no-cache", "no-cache", "default", "reload"])
        self.assertEqual(result["calls"][2][0], result["calls"][3][0])
        self.assertIn("core.json?v=2026-11-28_1130", result["calls"][2][0])
        self.assertIn("12%3A33%3A25", result["calls"][2][0])

    def test_kline_fetch_discards_wrong_publication_and_retries_transient_failures(self):
        result = self._run_kline_js("""
const id = 'idx_sh000001';
const previous = {edition_id:'2026-11-28_0730', generated_at_cst:'2026-11-28T08:30:00+08:00'};
const newest = {edition_id:'2026-11-28_1130', generated_at_cst:'2026-11-28T12:33:25+08:00'};
const bare = {catalog:[{id, shard:'core'}], shards:{core:'core.json'}};
const legacy = {series:{[id]:{bars:[['2026-11-27',2,2,2,2]]}}};
const newestShard = {...legacy, ...newest, shard:'core'};
const responses = [
  {...bare, ...previous}, newestShard, newestShard,
  {...bare, ...newest}, null, newestShard,
  bare, legacy,
];
const calls = [];
fetchMock = async (url, {cache}) => {
  const data = responses.shift();
  calls.push([url, cache]);
  return {ok: data != null, json: async () => data};
};
(async () => {
  const results = [];
  for (const base of ['./', './', './', '../']) {
    const result = await window.GIRKline.loadSeries(id, base);
    results.push([result.status, result.bars.length]);
  }
  console.log(JSON.stringify({results, calls}));
})();
""")
        self.assertEqual(result["results"], [["missing_series", 0], ["missing_series", 0], ["ok", 1], ["ok", 1]])
        self.assertEqual([call[1] for call in result["calls"]], [
            "no-cache", "default", "reload", "no-cache", "default", "default", "no-cache", "default",
        ])
        self.assertIn("core.json?v=2026-11-28_0730", result["calls"][1][0])
        self.assertIn("core.json?v=2026-11-28_1130", result["calls"][5][0])
        self.assertEqual(result["calls"][-1][0], "../assets/klines/core.json")


class TestWalletCalculatorAhMatrixAndQdii(unittest.TestCase):
    def test_bond_fund_tax_disclosure_links_the_fund_and_regulatory_sources(self):
        channels = json.loads((ROOT / "equity/state/multi_asset_channels.json").read_text(encoding="utf-8"))
        etfs = json.loads((ROOT / "equity/state/etf_universe.json").read_text(encoding="utf-8"))
        bond = next(row for row in channels["channels"] if row["id"] == "bonds")
        fund = next(row for row in etfs["etfs"] if row["code"] == "511360")
        report = next(item["source_url"] for item in fund["evidence"] if item["field"] == "tax_and_rules")
        html = build_site.build_channel_detail_page(bond, channels["channels"], channels, etfs)
        self.assertIn(f'href="{report}"', html)
        self.assertIn("企业债券利息", html)
        self.assertIn("金融同业往来免征增值税", fund["tax_and_rules"])
        self.assertNotIn("银行间免底层税", html)

    def test_wallet_calculator_gold_lock_and_unlock(self):
        locked_html = build_site._render_wallet_calculator(
            {"new_buy_allowed": False, "tier_code": "Tier 0"},
            {"markets": {"a_share": {"equity_cap_pct": 35}}},
        )
        m1 = re.search(r'<script id="wallet-calc-data" type="application/json">(.*?)</script>', locked_html, re.S)
        self.assertIsNotNone(m1)
        cfg1 = json.loads(m1.group(1))
        self.assertFalse(cfg1["gold_new_buy_allowed"])
        self.assertEqual(cfg1["eq_cap_pct"], 35)
        self.assertIn("新仓严格 0 元", locked_html)

        unlocked_html = build_site._render_wallet_calculator(
            {"new_buy_allowed": True, "tier_code": "Tier 1", "edition_id": "2026-11-30_1130",
             "as_of_short": "2026-11-30 11:40", "tier1_passed": 4, "tier1_total": 4,
             "tier1_gates": [{"id": key, "passed": True} for key in ENTRY_GATE_IDS]},
            {"edition_id": "2026-11-30_1130", "as_of_cst": "2026-11-30T11:45:00+08:00",
             "markets": {"a_share": {"equity_cap_pct": 55}}},
        )
        m2 = re.search(r'<script id="wallet-calc-data" type="application/json">(.*?)</script>', unlocked_html, re.S)
        self.assertIsNotNone(m2)
        cfg2 = json.loads(m2.group(1))
        self.assertFalse(cfg2["gold_new_buy_allowed"], "Four gates alone cannot authorize a missing budget.")
        self.assertEqual(cfg2["eq_cap_pct"], 55)
        self.assertIn("新仓严格 0 元", unlocked_html)

    def test_wallet_calculator_keeps_zero_cap_and_uses_price_for_one_lot(self):
        state = {"edition_id": "2026-11-30_1130", "as_of_cst": "2026-11-30T11:45:00+08:00",
                 "markets": {"a_share": {"equity_cap_pct": 0}}}
        manifest = {"edition_id": "2026-11-30_1130", "catalog": [
            {"id": "etf_511360", "code": "511360", "currency": "CNY", "stale": False,
             "latest_close": 122.505, "latest_date": "2026-11-27"},
        ]}
        html = build_site._render_wallet_calculator(
            {"new_buy_allowed": False, "tier_code": "Tier 0"}, state, manifest,
        )
        config = json.loads(re.search(r'id="wallet-calc-data" type="application/json">(.*?)</script>', html)[1])
        self.assertEqual(config["eq_cap_pct"], 0)
        self.assertEqual(config["short_bond_lot_rmb"], 12250.50)
        self.assertEqual(config["short_bond_quote_date"], "2026-11-27")
        row = manifest["catalog"][0]
        for replacement in ({"latest_date": "2026-11-30"}, {"currency": "HKD"}, {"stale": True}, {"code": "511380"}):
            with self.subTest(replacement=replacement):
                rejected = build_site._render_wallet_calculator({}, state, dict(manifest, catalog=[dict(row, **replacement)]))
                config = json.loads(re.search(r'id="wallet-calc-data" type="application/json">(.*?)</script>', rejected)[1])
                self.assertIsNone(config["short_bond_lot_rmb"])
                self.assertIsNone(config["short_bond_quote_date"])

    def test_ah_after_tax_dividend_matrix_does_not_reuse_dossier_estimates(self):
        benchmarks = [
            {"name": "中国海油", "a": "600938", "h": "00883.HK", "ah_premium_pct": 69.2, "preferred_channel": "offshore_hk_check_withholding"},
            {"name": "中国石油", "a": "601857", "h": "00857.HK", "ah_premium_pct": 51.0, "preferred_channel": "offshore_hk"},
            {"name": "宁德时代", "a": "300750", "h": "03750.HK", "ah_premium_pct": -19.7, "preferred_channel": "onshore_a_inverted"},
        ]
        stocks = [
            {"market": "a-share", "code": "600938", "price": "26.00元", "div_pct": 5.0, "color": "g"},
            {"market": "hk-stock", "code": "00883.HK", "price": "17.00港元", "div_pct": 8.0, "color": "g"},
            {"market": "a-share", "code": "601857", "price": "9.00元", "div_pct": 5.0, "color": "g"},
            {"market": "hk-stock", "code": "00857.HK", "price": "6.50港元", "div_pct": 7.5, "color": "g"},
            {"market": "a-share", "code": "300750", "price": "260.00元", "div_pct": 2.0, "color": "b"},
            {"market": "hk-stock", "code": "03750.HK", "price": "350.00港元", "div_pct": 1.6, "color": "b"},
        ]
        rows = build_site._build_ah_matrix_payload(
            benchmarks, stocks,
            kline_manifest={"catalog": [
                {"id": "stk_300750", "code": "300750", "market": "a-share", "currency": "CNY", "stale": False,
                 "latest_date": "2026-11-27", "latest_close": 260},
                {"id": "stk_03750.HK", "code": "03750.HK", "market": "hk-stock", "currency": "HKD", "stale": False,
                 "latest_date": "2026-11-27", "latest_close": 350},
            ]},
            hkd_cny_mid=0.8558, fx_date="2026-11-27",
        )
        by_h = {r["h_code"]: r for r in rows}
        self.assertIsNone(by_h["00883.HK"]["h_tax_rate_pct"])
        self.assertIsNone(by_h["00883.HK"]["h_connect_after_tax_div"])
        self.assertIsNone(by_h["00883.HK"]["net_div_spread"])
        self.assertEqual(by_h["00883.HK"]["dividend_basis"], "股息公告待核")
        self.assertEqual(by_h["00883.HK"]["verdict_label"], "等待同日比价")
        self.assertIsNone(by_h["00857.HK"]["h_tax_rate_pct"])
        self.assertIsNone(by_h["00857.HK"]["h_connect_after_tax_div"])
        # CATL inverted -> A-share cheaper verdict
        self.assertEqual(by_h["03750.HK"]["verdict_label"], "A 股倒挂占优")

    def test_ah_dividend_ranking_requires_same_period_cash_and_source(self):
        prices = {"catalog": [
            {"id": "stk_600030", "code": "600030", "market": "a-share", "stale": False,
             "latest_date": "2026-11-27", "currency": "CNY", "latest_close": 20, "provider": "tencent_newfqkline"},
            {"id": "stk_06030.HK", "code": "06030.HK", "market": "hk-stock", "stale": False,
             "latest_date": "2026-11-27", "currency": "HKD", "latest_close": 22, "provider": "tencent_hkfqkline"},
        ]}
        period = {"period_start": "2025-01-01", "period_end": "2025-12-31", "published_date": "2026-04-01"}
        a = dict(period, currency="CNY", ordinary_cash_per_share=0.4, source_url="https://www.sse.com.cn/a/dividends")
        h = dict(period, currency="HKD", ordinary_cash_per_share=1.1, source_url="https://www.hkexnews.hk/h/dividends")
        stocks = [{"code": "600030", "div_pct": 7}, {"code": "06030.HK", "div_pct": 11}]
        def row_with_h(h_dividend, a_dividend=a, **settings):
            pair = {"name": "中信证券", "a": "600030", "h": "06030.HK", "cash_dividends": {"a": a_dividend, "h": h_dividend}, **settings}
            row, = build_site._build_ah_matrix_payload(
                [pair], stocks, kline_manifest=prices, hkd_cny_mid=0.90, fx_date="2026-11-27",
            )
            return row
        row = row_with_h(h)
        self.assertEqual((row["a_div_pct"], row["h_div_pct"], row["h_connect_after_tax_div"], row["net_div_spread"]),
                         (2, 5, None, None))
        self.assertEqual(row["verdict_label"], "港股通分派待核")
        self.assertIn("香港登记股东口径", row["dividend_basis"])
        self.assertIn("2025-01-01 至 2025-12-31", row["dividend_basis"])
        self.assertEqual(row["dividend_sources"], {"a": [a["source_url"]], "h": [h["source_url"]]})
        source_urls = ["https://www.hkexnews.hk/h/interim", "https://www.hkexnews.hk/h/final"]
        h_cny = dict(period, ordinary_cash_per_share=1.1, currency="CNY", cash_basis="southbound_cny",
                     source_urls=source_urls)
        southbound = row_with_h(h_cny)
        self.assertEqual((southbound["h_connect_after_tax_div"], southbound["net_div_spread"]), (4.44, 2.44))
        self.assertEqual(southbound["dividend_sources"]["h"], source_urls)
        self.assertEqual(southbound["verdict_label"], "港股通税后占优")
        self.assertIn("港股通人民币分派", southbound["dividend_basis"])
        pending_tax = row_with_h(h_cny, requires_withholding_check=True)
        self.assertEqual(pending_tax["h_div_pct"], southbound["h_div_pct"])
        self.assertTrue(pending_tax["h_tax_pending"])
        self.assertIsNone(pending_tax["h_tax_rate_pct"])
        self.assertIsNone(pending_tax["net_div_spread"])
        uppercase = row_with_h(dict(h_cny, source_urls=[url.replace("https:", "HTTPS:") for url in source_urls]))
        self.assertEqual(uppercase["dividend_sources"]["h"], source_urls)
        no_cash = row_with_h(dict(h, ordinary_cash_per_share=0), dict(a, ordinary_cash_per_share=0))
        self.assertEqual((no_cash["a_div_pct"], no_cash["h_div_pct"], no_cash["net_div_spread"]),
                         (0, 0, None))
        self.assertIn("均未派普通现金股息", no_cash["dividend_basis"])
        self.assertFalse(no_cash["h_local_cash"])
        listed_after = dict(
            period, status="listed_after_record_date", listed_date="2026-07-30",
            last_record_date="2026-04-29", published_date="2026-07-30",
            source_url="https://www.hkexnews.hk/h/listing",
        )
        excluded = row_with_h(listed_after)
        self.assertEqual((excluded["a_div_pct"], excluded["h_div_pct"], excluded["net_div_spread"]),
                         (2, None, None))
        self.assertIn("H 股上市晚于", excluded["dividend_basis"])
        self.assertTrue(excluded["h_not_eligible"])
        excluded_from_distribution = row_with_h(dict(
            period, status="excluded_from_distribution", source_url="https://www.hkexnews.hk/h/notice",
        ))
        self.assertIsNone(excluded_from_distribution["net_div_spread"])
        self.assertIn("分派范围不含 H 股", excluded_from_distribution["dividend_basis"])
        overflow = row_with_h(dict(h_cny, ordinary_cash_per_share=1e308))
        self.assertIsNone(overflow["h_connect_after_tax_div"])
        self.assertIsNone(overflow["net_div_spread"])
        self.assertIn("收益率待核", overflow["dividend_basis"])
        for incomplete in (
            dict(h, period_end="2025-09-30"), dict(h, currency="CNY"), dict(h, source_url=""),
            dict(h_cny, source_urls=["https://www.hkexnews.hk/h/final", "http://www.hkexnews.hk/h/interim"]),
            dict(h_cny, source_urls=["https://www.example.org/not-a-filing"]),
            dict(h_cny, source_urls=["https://www.reuters.com/markets/"]),
            dict(h_cny, source_urls=[source_urls[0], source_urls[0].replace("https:", "HTTPS:")]),
            dict(h, source_url="https://www.hkexnews.hk/"),
            dict(h, published_date="2025-12-30"), dict(h, ordinary_cash_per_share=True),
            dict(listed_after, last_record_date="2026-08-01"),
            dict(h, published_date="2026-11-28"), dict(h, ordinary_cash_per_share=None, special_cash_per_share=1.1),
        ):
            with self.subTest(incomplete=incomplete):
                estimated = row_with_h(incomplete)
                self.assertIsNone(estimated["net_div_spread"])
                self.assertEqual(estimated["verdict_label"], "股息口径待核")
                self.assertEqual((estimated["a_div_pct"], estimated["h_connect_after_tax_div"]), (None, None))
                self.assertEqual(estimated["dividend_basis"], "股息公告待核")

        no_prices, = build_site._build_ah_matrix_payload(
            [{"name": "中信证券", "a": "600030", "h": "06030.HK", "cash_dividends": {"a": a, "h": h_cny}}],
            stocks, as_of_date="2026-11-28",
        )
        self.assertEqual(no_prices["dividend_sources"], {"a": [a["source_url"]], "h": source_urls})
        self.assertIsNone(no_prices["a_div_pct"])
        self.assertIsNone(no_prices["net_div_spread"])
        self.assertIn("收益率待核", no_prices["dividend_basis"])

    def test_ah_compare_uses_displayed_same_day_quotes_and_fx(self):
        benchmarks = [{"name": "中信证券", "a": "600030", "h": "06030.HK", "ah_premium_pct": 91.0}]
        stocks = [{"code": "600030", "price": "24.0元"}]
        a_quote = {"id": "stk_600030", "code": "600030", "market": "a-share", "currency": "CNY", "stale": False,
                   "latest_date": "2026-11-27", "latest_close": 26.19}
        h_quote = {"id": "stk_06030.HK", "code": "06030.HK", "market": "hk-stock", "currency": "HKD", "stale": False,
                   "latest_date": "2026-11-27", "latest_close": 20.26}
        manifest = {"catalog": [a_quote, h_quote]}
        row, = build_site._build_ah_matrix_payload(
            benchmarks, stocks, kline_manifest=manifest, hkd_cny_mid=0.8558, fx_date="2026-11-27",
        )
        self.assertEqual((row["a_price"], row["h_price"], row["ah_premium_pct"]), ("26.19 元", "20.26 港元", 51.1))
        self.assertEqual(row["quote_date"], "2026-11-27")

        for invalid_h in (dict(h_quote, latest_date="2026-11-26"), dict(h_quote, stale=True), dict(h_quote, currency="CNY")):
            row, = build_site._build_ah_matrix_payload(
                benchmarks, stocks, kline_manifest={"catalog": [a_quote, invalid_h]},
                hkd_cny_mid=0.8558, fx_date="2026-11-27",
            )
            self.assertIsNone(row["ah_premium_pct"])
            self.assertEqual(row["a_price"], "—")
            self.assertEqual(row["verdict_label"], "等待同日比价")

        source = (
            "https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_CP_GPJCTPZ_GPLB_CJGK_MRGK_C"
            "&SEC_CODE=600030&TX_DATE=20261127"
        )
        benchmarks[0]["exchange_closes"] = {
            "a": {"code": "600030", "date": "2026-11-27", "close": 26.19, "currency": "CNY", "source_url": source},
        }
        row, = build_site._build_ah_matrix_payload(
            benchmarks, stocks, kline_manifest={"catalog": [h_quote]},
            hkd_cny_mid=0.8558, fx_date="2026-11-27",
        )
        self.assertEqual(row["quote_urls"], {"a": source})
        self.assertEqual(row["ah_premium_pct"], 51.1)
        self.assertEqual(row["a_sym_id"], "")
        data = {"catalog": [h_quote]}
        early, = build_site._build_ah_matrix_payload(
            benchmarks, stocks, kline_manifest=data, hkd_cny_mid=0.8558, fx_date="2026-11-27",
            as_of_cst="2026-11-27T11:30:00+08:00",
        )
        self.assertIsNone(early["ah_premium_pct"])
        replay = "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/600030?select=date,close&begin=2499&end=2500"
        benchmarks[0]["exchange_closes"]["a"]["replay_url"] = replay
        linked, = build_site._build_ah_matrix_payload(
            benchmarks, stocks, kline_manifest=data, hkd_cny_mid=0.8558, fx_date="2026-11-27",
        )
        self.assertEqual(linked["quote_urls"], {"a": source})
        self.assertEqual(linked["quote_replay_urls"], {"a": replay})
        benchmarks[0]["exchange_closes"]["a"]["source_url"] = source.replace("20261127", "20261126")
        with self.assertRaisesRegex(ValueError, "交易日不对应"):
            build_site._build_ah_matrix_payload(benchmarks, stocks, kline_manifest=data, fx_date="2026-11-27")

    def test_screener_close_respects_half_day_and_market_timezone(self):
        calendar = [{"type": "half_day", "date_cst": "2026-11-27", "markets_affected": ["us_stock"]}]
        cutoff = "2026-11-28T02:30:00+08:00"
        self.assertTrue(build_site._closing_quote_available("2026-11-27", "us-stock", cutoff, calendar))
        self.assertFalse(build_site._closing_quote_available("2026-11-27", "us-stock", cutoff))
        self.assertFalse(build_site._closing_quote_available("2026-11-27", "us-stock", "2026-11-28T01:59:00+08:00", calendar))

    def test_qdii_comparison_section_supports_default_and_custom_payload(self):
        default_html = build_site._render_qdii_comparison_section(None, compact=False)
        self.assertIn("sec-qdii-compare", default_html)
        self.assertIn("data-qdii-calc", default_html)
        self.assertIn("本期分渠道限额待核", default_html)
        self.assertNotIn("513100", default_html)

        custom = {
            "channels": [
                {
                    "id": "qdii_mrf",
                    "qdii_channel_comparison": [
                        {
                            "track": "测试纳指100",
                            "fund_company": "示例基金",
                            "on_exchange_code": "513100",
                            "on_exchange_fee": "0.60%",
                            "on_exchange_premium_pct": 4.25,
                            "on_exchange_premium_note": "假设净值下的情景估算 +4.25%",
                            "otc_codes": "270042(A)",
                            "direct_app_limit_rmb": 1000,
                            "direct_app_limit": "12/1 起 A 类限 1,000 元/日",
                            "alipay_limit_rmb": 100,
                            "alipay_limit": "该渠道暂停售卖 A 类",
                            "source_url": "https://www.csrc.gov.cn/releases/example-fund",
                            "risk_note": "优先官方直销按净值申购",
                        }
                    ],
                }
            ]
        }
        custom_html = build_site._render_qdii_comparison_section(custom, compact=False)
        self.assertIn("测试纳指100", custom_html)
        self.assertIn("情景估算 +4.25%", custom_html)
        self.assertIn("12/1 起 A 类限 1,000 元/日", custom_html)
        self.assertIn("该渠道暂停售卖 A 类", custom_html)
        self.assertNotIn("¥100/日", custom_html)
        self.assertIn('href="https://www.csrc.gov.cn/releases/example-fund"', custom_html)


class TestGateS7AndBundling(unittest.TestCase):
    def test_risk_contribution_card_exposes_actual_input_window(self):
        from scripts.site_builder import render_realtime_eval_panel

        window = {"currency": "CNY", "start_date": "2026-07-14", "end_date": "2026-11-30", "aligned_returns": 90}
        for compact in (True, False):
            self.assertIn("2026-07-14 至 2026-11-30，90 个配对收益。",
                          render_realtime_eval_panel({"allocation_input_window": window}, compact=compact))
        for invalid in ({"end_date": None}, {"end_date": "2026-06-30"}, {"end_date": "2026-02-30"}, {"aligned_returns": True}):
            with self.subTest(invalid=invalid):
                html = render_realtime_eval_panel({"allocation_input_window": {**window, **invalid}})
                self.assertIn("组合计算窗口与配对收益数待核。", html)

    def test_active_channel_cards_use_current_evidence_instead_of_catalogue_recommendations(self):
        edition = "2026-12-02_1800"
        stale = {"id": "qdii_mrf", "name": "跨境基金", "status_tag": "旧首选", "beginner_one_liner": "旧买点",
                 "today_alert": "旧溢价36.88%", "yield_range": "旧收益率"}
        report = {"edition_id": edition, "global_all_assets": {"channel_scores_12": {"channels": {
            "qdii_mrf": {"lamp": "amber", "score": 18, "summary_zh": "本班 0 只基金通过核对。"},
        }}}}
        channel_scores = build_site._edition_channel_scores(report, {"edition_id": edition})
        for compact in (True, False):
            html = build_site._render_channel_overview_cards([stale], channel_scores=channel_scores, compact=compact)
            self.assertIn("本班 0 只基金通过核对。", html)
            for text in ("旧首选", "旧买点", "36.88%", "旧收益率"):
                self.assertNotIn(text, html)
        self.assertEqual(build_site._edition_channel_scores(report, {"edition_id": "2026-12-02_1130"}), {})

    def test_qdii_table_keeps_limits_but_drops_unverified_current_price_claims(self):
        catalogue = {"qdii_channel_comparison": [{"on_exchange_code": "159513",
                     "verification_note": "收盘参考净值（IOPV）溢价 +13.55%；场外限额覆盖定投。",
                     "risk_note": "+17.66% 溢价；场内外产品分别核对。"}]}
        etfs = [{"code": "159513", "updated_at": "2026-12-02",
                 "premium_note": "12/02 15:00 官收 1.1355 元，对比同刻参考净值（IOPV）1.0000 元"}]
        view = build_site.fund_observations.channels_view(catalogue, etfs, {}, "2026-12-02", "2026-12-02T18:33:00+08:00")
        html = build_site._render_qdii_comparison_section(view)
        self.assertIn("159513 当期同刻折溢价待核", html)
        self.assertIn("场外限额覆盖定投", html)
        self.assertIn("场内外产品分别核对", html)
        self.assertNotIn("13.55%", html)
        self.assertNotIn("17.66%", html)
        nested = {"channels": [{"id": "qdii_mrf", **catalogue}]}
        view = build_site.fund_observations.channels_view(nested, etfs, {}, "2026-12-02", "2026-12-02T18:33:00+08:00")
        self.assertEqual(len(view["qdii_channel_comparison"]), 1)
        self.assertNotIn("13.55%", build_site._render_qdii_comparison_section(view))
        self.assertNotIn("13.55%", build_site._render_qdii_comparison_section(nested))

    def test_site_distinguishes_missing_inputs_from_model_failure(self):
        from scripts.site_builder import render_realtime_eval_panel

        names = ("ashare", "us", "hk", "global_satellites", "commodities", "fixed_income", "channels_12")
        report = {"model_status": dict.fromkeys(names, "ready"), "risk_series_input": {"status": "unavailable"},
                  "fsci_7factor": {"components": {}, "observed_components": 0}}
        ready = render_realtime_eval_panel(report)
        self.assertIn('data-model-build-state="ready"', ready)
        self.assertIn("截点前缺可核日线", ready)
        report["model_status"]["commodities"] = "unavailable"
        partial = render_realtime_eval_panel(report, compact=True)
        self.assertIn('data-model-build-state="partial"', partial)
        self.assertIn("以下结果待复核：黄金与商品估值。", partial)
        self.assertIn('data-model-build-state="unavailable"', render_realtime_eval_panel(None))

    def test_build_refuses_source_trees_before_rendering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repository"
            root.mkdir()
            for name in ("research", "docs", "tests"):
                (root / name).mkdir()
            marker = root / "research" / "original.txt"
            marker.write_text("original", encoding="utf-8")
            (root / "_site").symlink_to(marker.parent, target_is_directory=True)
            with patch.object(build_site, "REPO_ROOT", root), patch.object(build_site, "_render_site") as render:
                for out in (root, root / "docs", root / "tests" / "output", root / "research", root / "_site"):
                    with self.subTest(out=out), self.assertRaisesRegex(ValueError, "repository sources|symbolic link"):
                        build_site.build_site(out)
                render.assert_not_called()
            self.assertEqual(marker.read_text(encoding="utf-8"), "original")

    def test_build_preserves_unrelated_external_outputs_and_rebuilds_known_preview(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from scripts.pages_release import RELEASE_FILES

        def preview(site, *, profile="lab"):
            for name in RELEASE_FILES:
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("<head></head>" if name == "index.html" else "preview")
            (site / "manifest.json").write_text('{"short_name":"全球投研","start_url":"./"}')
            return {}

        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            out = parent / "preview"
            out.mkdir()
            marker = out / "manuscript.txt"
            marker.write_text("keep reader files")
            with patch.object(build_site, "_render_site", side_effect=preview) as render:
                with self.assertRaisesRegex(ValueError, "unrelated output"):
                    build_site.build_site(out)
                self.assertEqual(marker.read_text(), "keep reader files")
                render.assert_not_called()
                marker.unlink()
                build_site.build_site(out)
                build_site.build_site(out)
                marker.write_text("keep even under a known portal")
                with self.assertRaisesRegex(ValueError, "Unexpected file"):
                    build_site.build_site(out)
                self.assertEqual(marker.read_text(), "keep even under a known portal")
                self.assertEqual(render.call_count, 2)
                marker.unlink()
                guide = out / "guide.html"
                guide.write_text("independently authored guide")
                with self.assertRaisesRegex(ValueError, "ownership receipt: guide.html"):
                    build_site.build_site(out)
                self.assertEqual(guide.read_text(), "independently authored guide")
                guide.write_text("preview")
                manifest = out / "manifest.json"
                published = manifest.read_bytes()
                changed = json.loads(published)
                changed["description"] = "independently authored launcher description"
                manifest.write_text(json.dumps(changed, ensure_ascii=False, indent=2))
                with self.assertRaisesRegex(ValueError, "ownership receipt: manifest.json"):
                    build_site.build_site(out)
                self.assertIn("independently authored launcher description", manifest.read_text())
                manifest.write_bytes(published)
                alias = parent / "alias"
                alias.symlink_to(out, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, "symbolic link"):
                    build_site.build_site(alias)

                real_rename = build_site.os.replace

                def fail_install(source, destination):
                    if source.name == "new":
                        raise OSError("interrupted installation")
                    return real_rename(source, destination)

                with patch.object(build_site.os, "replace", side_effect=fail_install):
                    with self.assertRaisesRegex(OSError, "interrupted installation"):
                        build_site.build_site(out)
                self.assertEqual((out / "index.html").read_text(), "<head></head>")

                staged = Barrier(2, timeout=5)

                def parallel_preview(site, *, profile="lab"):
                    summary = preview(site, profile=profile)
                    staged.wait()
                    return summary

                render.side_effect = parallel_preview
                with ThreadPoolExecutor(2) as pool:
                    for result in pool.map(build_site.build_site, (out, out)):
                        self.assertEqual(result["out_dir"], str(out.resolve()))
                self.assertEqual((out / "index.html").read_text(), "<head></head>")
                self.assertFalse(list(parent.glob(".preview-build-*")))

    def test_gate_s7_rejects_ucits_nav_on_the_exchange_ohlc_route(self):
        spec = lint_site.InstrumentSpec("etf_IB01", "IB01", "短期美债", "ucits_etf", "离岸", "USD", "美元", "etfs_offshore", "ucits_ft")
        item = {key: getattr(spec, key) for key in (
            "code", "name", "shard", "group", "market", "currency", "unit", "market_label", "category", "dossier_key",
        )}
        shards = dict.fromkeys(lint_site.ALL_SHARDS_ORDER)
        self.assertIn(spec.shard, shards)
        for provider, should_fail in (("justetf_api", True), (None, True), ("ft_chartapi", False)):
            with self.subTest(provider=provider):
                errors = []
                lint_site.check_s7_roster([spec], {spec.id: dict(item, provider=provider)}, {}, shards, errors)
                self.assertEqual(bool(errors), should_fail, errors)
                if should_fail:
                    self.assertIn("listed FT market-price series", errors[0])

    def _make_minimal_s7_site(self, root: Path, *, dict_shards: bool = True) -> dict[str, lint_site.ParsedHtml]:
        (root / "assets" / "klines").mkdir(parents=True, exist_ok=True)
        index_html = (
            '<html><body><nav><a href="charts.html">K线图表</a></nav>'
            '<h1>驾驶舱</h1><div>上证指数 沪深300 深证成指 创业板指 科创50 恒生指数 标普500</div></body></html>'
        )
        charts_html = (
            '<html><body><nav><a href="charts.html">K线图表</a></nav>'
            '<h1>全市场 K 线终端</h1><div id="kline-terminal-mount"></div>'
            + ("<!-- pad -->" * 300)
            + "</body></html>"
        )
        (root / "index.html").write_text(index_html, encoding="utf-8")
        (root / "charts.html").write_text(charts_html, encoding="utf-8")

        shard_obj = {
            "shard": "core",
            "series": {
                "idx_sh000001": {
                    "id": "idx_sh000001",
                    "bars": [["2026-11-26", 3880.0, 3910.0, 3870.0, 3900.0, 123456.0]],
                },
                "idx_sh000300": {
                    "id": "idx_sh000300",
                    "bars": [["2026-11-26", 4400.0, 4420.0, 4390.0, 4410.0, 123456.0]],
                },
            },
        }
        (root / "assets" / "klines" / "core.json").write_text(json.dumps(shard_obj), encoding="utf-8")
        manifest = {
            "schema_version": "1.0",
            "shards": {"core": {"file": "core.json", "count": 2}} if dict_shards else {"core": "core.json"},
            "catalog": [
                {"id": "idx_sh000001", "code": "000001", "name": "上证指数", "group": "a_index", "shard": "core"},
                {"id": "idx_sh000300", "code": "000300", "name": "沪深300", "group": "a_index", "shard": "core"},
            ],
        }
        (root / "assets" / "klines" / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        return {
            "index.html": lint_site.parse_html_file("index.html", root / "index.html", index_html),
            "charts.html": lint_site.parse_html_file("charts.html", root / "charts.html", charts_html),
        }

    def test_gate_s7_passes_with_both_dict_and_string_shards(self):
        for dict_shards in (True, False):
            with self.subTest(dict_shards=dict_shards), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                docs = self._make_minimal_s7_site(root, dict_shards=dict_shards)
                errors, warnings = [], []
                lint_site.run_gate_s7(root, docs, errors, warnings)
                self.assertEqual(errors, [])
                self.assertEqual(warnings, [])

    def test_gate_s7_catches_bad_priority_missing_shard_bad_ohlc_and_leaks(self):
        # 1. Wrong A-share priority (CSI 300 before SSE)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self._make_minimal_s7_site(root)
            mf_path = root / "assets" / "klines" / "manifest.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8"))
            mf["catalog"].reverse()
            mf_path.write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
            errors, warnings = [], []
            lint_site.run_gate_s7(root, docs, errors, warnings)
            self.assertTrue(any("idx_sh000001" in e for e in errors), errors)

        # 2. Missing shard file
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self._make_minimal_s7_site(root)
            (root / "assets" / "klines" / "core.json").unlink()
            errors, warnings = [], []
            lint_site.run_gate_s7(root, docs, errors, warnings)
            self.assertTrue(any("Missing K-line shard file" in e for e in errors), errors)

        # 3. Corrupted OHLC bar (high < low)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self._make_minimal_s7_site(root)
            bad_shard = {
                "shard": "core",
                "series": {
                    "idx_sh000001": {
                        "id": "idx_sh000001",
                        "bars": [["2026-11-26", 3880.0, 3800.0, 3900.0, 3850.0, 100.0]],
                    }
                },
            }
            (root / "assets" / "klines" / "core.json").write_text(json.dumps(bad_shard), encoding="utf-8")
            errors, warnings = [], []
            lint_site.run_gate_s7(root, docs, errors, warnings)
            self.assertTrue(any("invalid ohlc" in e.lower() for e in errors), errors)

        # 4. Forbidden raw leak (/Users/) inside K-line JSON
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self._make_minimal_s7_site(root)
            mf_path = root / "assets" / "klines" / "manifest.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8"))
            mf["debug_path"] = "/Users/leak/test"
            mf_path.write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
            errors, warnings = [], []
            lint_site.run_gate_s7(root, docs, errors, warnings)
            self.assertTrue(any("forbidden" in e.lower() for e in errors), errors)

    def test_gate_s7_rejects_missing_manifest_unmatched_series_and_old_edition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self._make_minimal_s7_site(root)
            mf_path = root / "assets" / "klines" / "manifest.json"
            mf_path.unlink()
            errors = []
            lint_site.run_gate_s7(root, docs, errors, [])
            self.assertTrue(any("Missing K-line manifest" in e for e in errors), errors)

            self._make_minimal_s7_site(root)
            shard_path = mf_path.with_name("core.json")
            shard = json.loads(shard_path.read_text())
            del shard["series"]["idx_sh000300"]
            shard_path.write_text(json.dumps(shard))
            errors = []
            lint_site.run_gate_s7(root, docs, errors, [], expected_edition="2026-11-28_1130")
            self.assertTrue(any("catalog/series differ" in e and "idx_sh000300" in e for e in errors), errors)
            self.assertTrue(any("manifest edition" in e for e in errors), errors)
            self.assertTrue(any("shard identity, edition" in e for e in errors), errors)

    def test_gate_s3_blocks_fetch_kline_data_py_leak(self):
        self.assertIsNotNone(lint_site.S3_INTERNAL_ENG_LEAK_RE.search("请运行 fetch_kline_data.py 刷新"))
        self.assertIsNotNone(build_site._HARD_INFRA_RE.search("脚本 fetch_kline_data.py"))

    def test_live_build_bundles_klines_and_passes_all_7_strict_gates(self):
        out_dir = get_shared_readonly_site()
        self.assertTrue((out_dir / "charts.html").is_file())
        self.assertTrue((out_dir / "assets" / "kline.js").is_file())
        if (ROOT / "equity" / "state" / "klines" / "manifest.json").is_file():
            self.assertTrue((out_dir / "assets" / "klines" / "manifest.json").is_file())
            self.assertTrue((out_dir / "assets" / "klines" / "core.json").is_file())
        html_files_count = sum(1 for _ in out_dir.rglob("*.html"))
        self.assertGreaterEqual(html_files_count, 10)
        live_policy = json.loads((ROOT / "equity/state/policy_calendar.json").read_text(encoding="utf-8"))
        gold = json.loads((ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        equity = json.loads((ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        cutoffs = {market: build_site._publication_news_cutoff(market, equity, gold)
                   for market in ("gold", "a-share", "hk-stock", "us-stock")}
        updates = build_site.research_archive.latest_market_updates(
            ROOT, {**cutoffs, "non-equity": build_site._publication_news_cutoff("non-equity", equity, gold)},
        )
        for market, cutoff in cutoffs.items():
            daily = (out_dir / "daily" / f"{market}-latest.html").read_text(encoding="utf-8")
            with self.subTest(market=market):
                if market in updates:
                    _, report = build_site.research_archive.render_latest_daily_update(ROOT, updates[market])
                    self.assertTrue(lint_site._matches_visible_section(daily, "latest-market-update", report))
                    historical_fold = '<details class="disclosure-inline" id="previous-market-edition">'
                    self.assertLess(daily.index('id="latest-market-update"'), daily.index(historical_fold))
                    self.assertEqual(len(re.findall(r"<h1\b", daily)), 1)
                self.assertIn(f'data-calendar-edition="{live_policy["edition_id"]}"', daily)
                rendered_ids = set(re.findall(r'data-event-id="([^"]+)"', daily))
                selected = build_site.point_in_time_events.scheduled_events(live_policy, cutoff)
                allowed_ids = {
                    item["event_id"] for item in selected
                    if market.replace("-", "_") in item["affected_markets"]
                }
                if allowed_ids:
                    self.assertTrue(rendered_ids)
                self.assertLessEqual(rendered_ids, allowed_ids)
        if "non-equity" in updates:
            non_equity = (out_dir / "non-equity-research.html").read_text(encoding="utf-8")
            _, report = build_site.research_archive.render_latest_daily_update(
                ROOT, updates["non-equity"], target_directory="",
            )
            self.assertTrue(lint_site._matches_visible_section(non_equity, "latest-market-update", report))
            self.assertLess(non_equity.index('id="previous-market-edition"'), non_equity.index('id="forward"'))
            self.assertEqual(len(re.findall(r"<h1\b", non_equity)), 1)
        rc = verify_shared_site_strict_lint(out_dir)
        self.assertEqual(rc, 0)

        overviews = ["index.html", "channels.html", *(
            f"channels/{cid}.html" for cid in lint_site.REQUIRED_MULTI_ASSET_CHANNELS
        )]
        overview_docs = {name: lint_site.parse_html_file(name, out_dir / name, (out_dir / name).read_text(encoding="utf-8"))
                         for name in overviews}
        source_channels = json.loads((ROOT / "equity/state/multi_asset_channels.json").read_text(encoding="utf-8"))
        stale_pitch = next(row["beginner_one_liner"] for row in source_channels["channels"] if row["id"] == "qdii_mrf")
        source_doc = overview_docs["index.html"]
        source_doc.raw_text = re.sub(
            r'(id="channel-card-summary-qdii_mrf">).*?(</p>)',
            lambda match: match[1] + html.escape(stale_pitch) + match[2], source_doc.raw_text, count=1,
        )
        overview_errors = []
        lint_site._check_channel_overview_summaries(overview_docs, overview_errors)
        self.assertEqual(len(overview_errors), 1)
        self.assertIn("#channel-card-summary-qdii_mrf", overview_errors[0])

        screener = out_dir / "screener.html"
        etfs = out_dir / "etfs.html"
        stock_html = screener.read_text(encoding="utf-8")
        etf_html = etfs.read_text(encoding="utf-8")
        stock = lint_site.parse_html_file("screener.html", screener, stock_html)
        etf = lint_site.parse_html_file("etfs.html", etfs, etf_html)
        stock_inventory = json.loads(stock.screener_json_raw)
        stock_inventory[0].update(price="999,999 元", price_source="交易所已认证")
        stock_inventory[0]["rating_label"] = "改用上一期评级"
        stock.screener_json_raw = json.dumps(stock_inventory)
        inventory = json.loads(etf.etf_json_raw)
        row = next(item for item in inventory if item["evidence"])
        row[row["evidence"][0]["field"]] = "篡改后仍保留同一引文"
        row["rating_status"] = "过期评级"
        etf.etf_json_raw = json.dumps(inventory)
        stock.raw_text = re.sub(
            r'(<script id="ah-matrix-data" type="application/json">).*?(</script>)',
            r"\g<1>[]\2", stock_html, flags=re.S,
        )
        market = json.loads((ROOT / "equity/state/market_state.json").read_text(encoding="utf-8"))
        gold = json.loads((ROOT / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        errors = []
        lint_site._check_published_inventory(out_dir, {"screener.html": stock, "etfs.html": etf}, market, gold, errors)
        self.assertTrue(any("rendered cited field" in error for error in errors), errors)
        self.assertTrue(any("A/H matrix differs" in error for error in errors), errors)
        self.assertTrue(any("current quote or assessment" in error and "price_source" in error and "rating_label" in error
                            for error in errors), errors)
        self.assertTrue(any("current fund assessment rating_status" in error for error in errors), errors)


class TestSixMarketCockpitAndOrthogonalEtfUpgrades(unittest.TestCase):
    def _load_live_ssots(self) -> tuple[dict, dict, dict, dict, dict | None]:
        gold_snap = json.loads((ROOT / "gold" / "data_snapshot.json").read_text(encoding="utf-8"))
        eq_state = json.loads((ROOT / "equity" / "state" / "market_state.json").read_text(encoding="utf-8"))
        ch_data = json.loads((ROOT / "equity" / "state" / "multi_asset_channels.json").read_text(encoding="utf-8"))
        etf_data = json.loads((ROOT / "equity" / "state" / "etf_universe.json").read_text(encoding="utf-8"))
        mf_path = ROOT / "equity" / "state" / "klines" / "manifest.json"
        kline_manifest = json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.is_file() else None
        return gold_snap, eq_state, ch_data, etf_data, kline_manifest

    def test_live_etf_universe_orthogonal_asset_class_and_region_ssot(self):
        etf_data = json.loads((ROOT / "equity" / "state" / "etf_universe.json").read_text(encoding="utf-8"))
        etfs = etf_data.get("etfs")
        self.assertIsInstance(etfs, list)
        self.assertGreaterEqual(len(etfs), 140)
        self.assertEqual(len(etfs), etf_data.get("total_etfs"))

        ac_counter: Counter[str] = Counter()
        rg_counter: Counter[str] = Counter()
        for item in etfs:
            code = item.get("code")
            ac = str(item.get("asset_class", "")).strip()
            rg = str(item.get("region", "")).strip()
            self.assertIn(ac, lint_site.ETF_ALLOWED_ASSET_CLASSES, f"Invalid asset_class on ETF {code}: {ac!r}")
            self.assertIn(rg, lint_site.ETF_ALLOWED_REGIONS, f"Invalid region on ETF {code}: {rg!r}")
            ac_counter[ac] += 1
            rg_counter[rg] += 1
            if etf_data.get("gold_tier0_locked") is True and ac == "gold":
                self.assertTrue(item.get("gold_locked"), f"Gold-class ETF {code} missing gold_locked=True")

        self.assertEqual(etf_data.get("counts_by_asset_class"), dict(ac_counter))
        self.assertEqual(etf_data.get("counts_by_region"), dict(rg_counter))

    def test_six_market_cockpit_hk_role_btc_guard_qdii_ctas_and_six_tab_kline(self):
        prebuilt = get_prebuilt_site_if_available()
        if prebuilt is not None:
            cockpit = (prebuilt / "index.html").read_text(encoding="utf-8")
            doc = lint_site.parse_html_file("index.html", prebuilt / "index.html", cockpit)
        else:
            gold_snap, eq_state, ch_data, etf_data, kline_manifest = self._load_live_ssots()
            stock_counts = {
                "a-share": int(eq_state["markets"]["a_share"]["stock_pool_count"]),
                "hk-stock": int(eq_state["markets"]["hk_stock"]["stock_pool_count"]),
                "us-stock": int(eq_state["markets"]["us_stock"]["stock_pool_count"]),
            }
            cockpit = build_site.build_cockpit_page(
                gold_snap,
                eq_state,
                {},
                stock_counts,
                channels_data=ch_data,
                etf_data=etf_data,
                kline_manifest=kline_manifest,
            )
            doc = lint_site.parse_html_file("index.html", Path("index.html"), f"<!doctype html><html><body>{cockpit}</body></html>")

        # 1. All 6 cockpit cards
        for req_card in ("card-a-share", "card-hk-stock", "card-us-stock", "card-rates", "card-gold", "card-nonus"):
            self.assertIn(req_card, doc.ids, f"Missing 6-market cockpit card #{req_card}")

        # 1b. #card-nonus renders real live benchmark values (zero empty .m-sub-val, zero "境内 — · 离岸 —")
        nonus_elem = lint_site._inspect_element_by_id(cockpit, "card-nonus")
        self.assertIsNotNone(nonus_elem)
        self.assertEqual(
            nonus_elem.empty_m_sub_val_count,
            0,
            "#card-nonus must NOT render any empty <span class=\"m-sub-val\"></span> tile",
        )
        self.assertNotIn("境内 — · 离岸 —", nonus_elem.inner_text)
        self.assertGreaterEqual(len(nonus_elem.m_sub_val_texts), 4)
        self.assertTrue(
            all(bool(v) and any(ch.isdigit() for ch in v) for v in nonus_elem.m_sub_val_texts),
            f"#card-nonus .m-sub-val tiles must render live numeric benchmarks, got {nonus_elem.m_sub_val_texts!r}",
        )

        # 1c. #card-rates Tile #4 jumps to fx_USDCNH (not idx_932047)
        m_rates_art = re.search(
            r'<article\b[^>]*id="card-rates"[^>]*>.*?</article>',
            cockpit,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(m_rates_art)
        rates_tiles = [
            btn_html
            for btn_html in re.findall(r"<button\b[^>]*>.*?</button>", m_rates_art.group(0), flags=re.DOTALL)
            if (m_cls := re.match(r'<button\b[^>]*\bclass="([^"]+)"', btn_html))
            and "m-sub-tile" in m_cls.group(1).split()
        ]
        self.assertGreaterEqual(len(rates_tiles), 4)
        self.assertIn('data-kline-jump="fx_USDCNH"', rates_tiles[3])
        self.assertNotIn('data-kline-jump="idx_932047"', rates_tiles[3])

        # 1d. ETF Showcase Card #5 links to etfs.html#asset_class=fixed_income_plus
        etf_card_tags = [
            tag
            for tag in re.findall(r"<a\b[^>]*>", cockpit)
            if (m_cls := re.search(r'\bclass="([^"]+)"', tag))
            and "home-etf-card" in m_cls.group(1).split()
        ]
        self.assertGreaterEqual(len(etf_card_tags), 5)
        m_card5_href = re.search(r'\bhref="([^"]+)"', etf_card_tags[4])
        self.assertIsNotNone(m_card5_href)
        self.assertEqual(
            html.unescape(m_card5_href.group(1)),
            "etfs.html#asset_class=fixed_income_plus",
        )

        # 2. HK offshore discount-leg role
        self.assertIn("中国离岸折价腿", doc.visible_text)

        # 3. BTC read-only compliance guard
        if "BTC" in doc.visible_text or "比特币" in doc.visible_text:
            self.assertTrue(
                "境内禁交易" in doc.visible_text or "仅作流动风向" in doc.visible_text,
                "BTC/比特币 mentioned on cockpit without required onshore read-only compliance guard",
            )

        # 4. Prominent QDII jump/hero/card CTAs
        a_hrefs = {lk.value for lk in doc.links if lk.tag == "a"}
        self.assertTrue(
            "channels/qdii_mrf.html#sec-qdii-compare" in a_hrefs or "etfs.html#preset=qdii" in a_hrefs,
            f"Missing prominent QDII CTA link in cockpit (found QDII links: {[h for h in a_hrefs if 'qdii' in h]})",
        )
        self.assertIn("channels/qdii_mrf.html", a_hrefs)

        # 5. 6-tab K-line deck
        self.assertIn("日欧台韩印非美", doc.visible_text)
        self.assertIn("中美债市与REITs", doc.visible_text)
        self.assertEqual(len(re.findall(r'data-deck-tab="[^"]+"', cockpit)), 6)

        # 6. Graceful fallback when minimal fixture lacks rates_bonds_core & non_us_global_satellite
        min_gold = {"new_buy_allowed": False, "tier_code": "Tier 0", "as_of_short": "2026-11-27 07:30"}
        min_eq = {
            "as_of_cst": "2026-11-27T07:30:00+08:00",
            "markets": {"a_share": {"benchmark_sse": 3910.0, "benchmark_csi300": 4570.0}},
        }
        min_cockpit = build_site.build_cockpit_page(
            min_gold, min_eq, {}, {"a-share": 76}, kline_manifest=None,
        )
        min_doc = lint_site.parse_html_file(
            "index.html", Path("index.html"), f"<!doctype html><html><body>{min_cockpit}</body></html>"
        )
        for req_card in ("card-a-share", "card-hk-stock", "card-us-stock", "card-rates", "card-gold", "card-nonus"):
            self.assertIn(req_card, min_doc.ids, f"Minimal fallback missing cockpit card #{req_card}")
        self.assertIn("中国离岸折价腿", min_doc.visible_text)
        self.assertIn("日欧台韩印非美", min_doc.visible_text)
        self.assertIn("中美债市与REITs", min_doc.visible_text)
        self.assertEqual(len(re.findall(r'data-deck-tab="[^"]+"', min_cockpit)), 6)
        self.assertNotIn("NaN", min_doc.visible_text)

    def test_layer3_channel_role_groups_preserve_all_12_cards_and_qdii_name(self):
        gold_snap, eq_state, ch_data, etf_data, kline_manifest = self._load_live_ssots()
        ch08 = next((c for c in ch_data["channels"] if c.get("id") == "qdii_mrf"), None)
        self.assertIsNotNone(ch08)
        self.assertTrue(
            str(ch08.get("name", "")).startswith("QDII"),
            f"Channel 08 (qdii_mrf) name must start with 'QDII', got {ch08.get('name')!r}",
        )

        prebuilt = get_prebuilt_site_if_available()
        if prebuilt is not None:
            cockpit = (prebuilt / "index.html").read_text(encoding="utf-8")
            doc = lint_site.parse_html_file("index.html", prebuilt / "index.html", cockpit)
            channels_html = (prebuilt / "channels.html").read_text(encoding="utf-8")
            qdii_detail = (prebuilt / "channels" / "qdii_mrf.html").read_text(encoding="utf-8")
        else:
            cockpit = build_site.build_cockpit_page(
                gold_snap,
                eq_state,
                {},
                {"a-share": 76, "hk-stock": 75, "us-stock": 80},
                channels_data=ch_data,
                etf_data=etf_data,
                kline_manifest=kline_manifest,
            )
            doc = lint_site.parse_html_file("index.html", Path("index.html"), f"<!doctype html><html><body>{cockpit}</body></html>")
            channels_html = build_site.build_channels_page(ch_data, etf_data=etf_data, eq_state=eq_state)
            qdii_detail = build_site.build_channel_detail_page(ch08, ch_data["channels"], ch_data, etf_data=etf_data)
        self.assertIn("ch-role-group", cockpit)
        for cid in lint_site.REQUIRED_MULTI_ASSET_CHANNELS:
            self.assertIn(f"ch-{cid}", doc.ids, f"Missing Layer 3 channel card #ch-{cid} inside .ch-role-group")

        # Channel 08 (qdii_mrf) must NOT be misclassified as HNW 300万 on index.html, channels.html, or channels/qdii_mrf.html
        qdii_home = lint_site._inspect_element_by_id(cockpit, "ch-qdii_mrf")
        self.assertIsNotNone(qdii_home)
        self.assertNotIn("ch-hnw", qdii_home.classes)
        self.assertNotIn("300万门槛", qdii_home.inner_text)

        qdii_ch_page = lint_site._inspect_element_by_id(channels_html, "ch-qdii_mrf")
        self.assertIsNotNone(qdii_ch_page)
        self.assertNotIn("ch-hnw", qdii_ch_page.classes)
        self.assertNotIn("300万门槛", qdii_ch_page.inner_text)

        self.assertNotIn("300万门槛", qdii_detail)
        self.assertNotIn("300万合格投资者专享", qdii_detail)

        # Sanity-check private_funds_trust STILL carries HNW classification
        pft_home = lint_site._inspect_element_by_id(cockpit, "ch-private_funds_trust")
        self.assertIsNotNone(pft_home)
        self.assertIn("ch-hnw", pft_home.classes)
        self.assertIn("合格投资者", pft_home.inner_text)

    def test_etfs_orthogonal_filters_and_charts_expanded_groups(self):
        prebuilt = get_prebuilt_site_if_available()
        if prebuilt is not None:
            etfs_html = (prebuilt / "etfs.html").read_text(encoding="utf-8")
            charts_html = (prebuilt / "charts.html").read_text(encoding="utf-8")
        else:
            gold_snap, eq_state, ch_data, etf_data, kline_manifest = self._load_live_ssots()
            etfs_html = build_site.build_etfs_page(
                etf_data, channel_count=len(ch_data["channels"]), channels_data=ch_data,
            )
            multi_idx = build_site._resolve_multi_index_groups(gold_snap, eq_state, kline_manifest)
            charts_html = build_site.build_charts_page(gold_snap, eq_state, multi_idx, [], etf_data, kline_manifest)
        self.assertIn('data-etf-preset="qdii"', etfs_html)

        # Top .stat-tile cards on etfs.html use orthogonal data-etf-stat-ortho
        stat_tile_tags = [
            tag
            for tag in re.findall(r"<div\b[^>]*>", etfs_html)
            if (m_cls := re.search(r'\bclass="([^"]+)"', tag))
            and "stat-tile" in m_cls.group(1).split()
        ]
        self.assertGreaterEqual(len(stat_tile_tags), 5)
        self.assertTrue(
            all("data-etf-stat-ortho=" in tag for tag in stat_tile_tags),
            f"All top .stat-tile cards on etfs.html must use data-etf-stat-ortho: {stat_tile_tags}",
        )

        # Row 1: Orthogonal asset_class filter pills (all 7 canonical values + fixed_income_plus composite pill)
        ac_vals = set(re.findall(r'data-etf-asset-class="([^"]+)"', etfs_html))
        self.assertTrue(
            lint_site.ETF_ALLOWED_ASSET_CLASSES.issubset(ac_vals),
            f"etfs.html missing asset_class filters: {sorted(lint_site.ETF_ALLOWED_ASSET_CLASSES - ac_vals)}",
        )
        self.assertIn("fixed_income_plus", ac_vals)

        # kline.js enforces crypto read-only onshore compliance guard
        kline_js = (ROOT / "scripts" / "web_assets" / "kline.js").read_text(encoding="utf-8")
        self.assertTrue(
            "CRYPTO_ASSET_RE" in kline_js or "crypto_" in kline_js,
            "kline.js missing CRYPTO_ASSET_RE / crypto_ identifier for read-only crypto guard",
        )
        self.assertIn("境内禁止开展虚拟货币相关业务", kline_js)

        # Row 2: Orthogonal region filter pills (all 7 canonical values)
        rg_vals = set(re.findall(r'data-etf-region="([^"]+)"', etfs_html))
        self.assertTrue(
            lint_site.ETF_ALLOWED_REGIONS.issubset(rg_vals),
            f"etfs.html missing region filters: {sorted(lint_site.ETF_ALLOWED_REGIONS - rg_vals)}",
        )

        # Row 3: Trading channel filter pills (all 6 channels)
        ch_vals = set(re.findall(r'data-etf-channel="([^"]+)"', etfs_html))
        for req_ch in ("境内场内", "境内非QDII港股通", "境内QDII", "离岸港交所", "离岸美股", "爱尔兰UCITS"):
            self.assertIn(req_ch, ch_vals, f"etfs.html missing channel filter {req_ch!r}")

        # charts.html renders non_us_global & bonds_reits group filters
        self.assertIn('data-chart-group="non_us_global"', charts_html)
        self.assertIn('data-chart-group="bonds_reits"', charts_html)

    def test_gate_s6_and_s7_catch_six_market_btc_qdii_ortho_and_benchmark_regressions(self):
        # 1. Gate S6 catches missing 6-market cards, missing HK role, unguarded BTC, missing QDII link & bad ETF orthogonal fields
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_etfs = [
                {
                    "code": f"51{i:04d}",
                    "name": f"测试宽基ETF{i}",
                    "market": "a-share",
                    "channel": "境内场内",
                    "asset_class": "equity" if i > 0 else "crypto_bad",
                    "region": "cn" if i > 1 else "mars_bad",
                    "action_role": "核心观察",
                    "gold_locked": False,
                }
                for i in range(140)
            ]
            # Add an ETF whose asset_class == "gold" without gold_locked=True -> must trigger Tier 0 mutex error
            bad_etfs[2].update(code="599999", name="特殊贵金属载体", asset_class="gold", action_role="逢低配置", gold_locked=False)
            eu_path = root / "etf_universe.json"
            eu_path.write_text(
                json.dumps(
                    {
                        "total_etfs": len(bad_etfs),
                        "counts_by_asset_class": {"equity": 138},
                        "counts_by_region": {"cn": 139},
                        "etfs": bad_etfs,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            ma_path = root / "multi_asset_channels.json"
            ma_path.write_text(
                json.dumps(
                    {
                        "channels": [
                            {
                                "id": cid,
                                "name": "场内外跨境基金" if cid == "qdii_mrf" else f"渠道 {cid}",
                                "products": [{"code": "P01", "name": "示例"}],
                                "rules_and_redlines": ["风控红线"],
                            }
                            for cid in lint_site.REQUIRED_MULTI_ASSET_CHANNELS
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            bad_index = (
                "<!doctype html><html><body><h1>驾驶舱</h1>"
                '<div id="card-a-share">A股</div><div id="card-hk-stock">港股</div>'
                "<p>比特币 BTC 报 $61,428</p>"
                "</body></html>"
            )
            etf_rows = "".join("<tr><td>x</td></tr>" for _ in bad_etfs)
            bad_etfs_html = (
                "<!doctype html><html><body><h1>ETF雷达</h1>"
                f'<table><tbody id="etf-tbody">{etf_rows}</tbody></table>'
                f'<script id="etf-data" type="application/json">{json.dumps(bad_etfs, ensure_ascii=False)}</script>'
                "</body></html>"
            )
            parsed = {
                "index.html": lint_site.parse_html_file("index.html", Path("index.html"), bad_index),
                "etfs.html": lint_site.parse_html_file("etfs.html", Path("etfs.html"), bad_etfs_html),
            }
            errors, warnings = [], []
            with patch.multiple(lint_site, ETF_UNIVERSE_PATH=eu_path, MULTI_ASSET_CHANNELS_PATH=ma_path):
                lint_site.run_gate_s6(
                    parsed,
                    {"tier_code": "Tier 0", "new_buy_allowed": False},
                    {"markets": {"a_share": {}, "hk_stock": {}, "us_stock": {}}},
                    errors,
                    warnings,
                    already_checked_json_gold=True,
                )
            joined = "\n".join(errors)
            self.assertIn("#card-nonus", joined)
            self.assertIn("#card-rates", joined)
            self.assertIn("中国离岸折价腿", joined)
            self.assertIn("境内禁交易", joined)
            self.assertIn("qdii_mrf.html#sec-qdii-compare", joined)
            self.assertIn("must start with 'QDII'", joined)
            self.assertIn("invalid/missing asset_class 'crypto_bad'", joined)
            self.assertIn("invalid/missing region 'mars_bad'", joined)
            self.assertIn("counts_by_asset_class", joined)
            self.assertIn("Gold Tier 0 mutex violation on ETF 599999", joined)

        # 2. Gate S7 full-site check (len(catalog) >= 100) catches missing 6-tab labels, charts groups & new benchmarks
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets" / "klines").mkdir(parents=True)
            idx_html = (
                '<html><body><nav><a href="charts.html">K线</a></nav>'
                "<h1>驾驶舱</h1><div>上证指数 沪深300 创业板指 科创50</div></body></html>"
            )
            ch_html = '<html><body><h1>K线终端</h1><button data-chart-group="a_index">A</button></body></html>'
            (root / "index.html").write_text(idx_html, encoding="utf-8")
            (root / "charts.html").write_text(ch_html, encoding="utf-8")
            shard_obj = {
                "shard": "core",
                "series": {
                    "idx_sh000001": {
                        "id": "idx_sh000001",
                        "bars": [["2026-11-26", 3880.0, 3910.0, 3870.0, 3900.0, 100.0]],
                    }
                },
            }
            (root / "assets" / "klines" / "core.json").write_text(json.dumps(shard_obj), encoding="utf-8")
            catalog = [{"id": "idx_sh000001", "name": "上证指数", "group": "a_index", "shard": "core", "priority": 1}]
            catalog.extend(
                {"id": f"stk_{i:06d}", "name": f"样本{i}", "group": "stocks", "shard": "core"}
                for i in range(105)
            )
            manifest = {"schema_version": "1.0", "shards": {"core": "core.json"}, "catalog": catalog}
            (root / "assets" / "klines" / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            docs = {
                "index.html": lint_site.parse_html_file("index.html", root / "index.html", idx_html),
                "charts.html": lint_site.parse_html_file("charts.html", root / "charts.html", ch_html),
            }
            s7_errs, s7_warns = [], []
            lint_site.run_gate_s7(root, docs, s7_errs, s7_warns)
            s7_joined = "\n".join(s7_errs)
            for expected_tok in (
                "日欧台韩印非美",
                "中美债市与REITs",
                'data-chart-group="non_us_global"',
                'data-chart-group="bonds_reits"',
                *(symbol for symbol in lint_site.REQUIRED_PUBLISHED_SERIES if symbol != "idx_sh000001"),
            ):
                self.assertIn(expected_tok, s7_joined, f"Gate S7 failed to catch missing {expected_tok!r}")

    def test_gate_s6_and_s7_catch_round1_nonus_qdii_hnw_and_kline_crypto_regressions(self):
        # 1. Gate S6 catches #card-nonus empty .m-sub-val & "境内 — · 离岸 —",
        #    plus #ch-qdii_mrf HNW misclassification on index.html, channels.html & channels/qdii_mrf.html
        bad_index = (
            "<!doctype html><html><body><h1>驾驶舱</h1>"
            '<article class="m-card m-nonus" id="card-nonus">'
            '<button class="m-sub-tile"><span class="m-sub-val"></span>'
            '<span class="m-sub-meta">境内 — · 离岸 —</span></button></article>'
            '<article class="ch-overview-card ch-hnw" id="ch-qdii_mrf">'
            '<span class="ch-hnw-badge">300万门槛</span></article>'
            "</body></html>"
        )
        bad_channels = (
            "<!doctype html><html><body><h1>多元渠道</h1>"
            '<article class="ch-overview-card ch-hnw" id="ch-qdii_mrf">'
            '<span class="ch-hnw-badge">300万门槛</span></article>'
            "</body></html>"
        )
        bad_qdii_detail = (
            "<!doctype html><html><body><h1>QDII 跨境基金</h1>"
            '<span class="ch-hnw-badge">300万合格投资者专享</span>'
            "</body></html>"
        )
        parsed = {
            "index.html": lint_site.parse_html_file("index.html", Path("index.html"), bad_index),
            "channels.html": lint_site.parse_html_file("channels.html", Path("channels.html"), bad_channels),
            "channels/qdii_mrf.html": lint_site.parse_html_file(
                "channels/qdii_mrf.html", Path("channels/qdii_mrf.html"), bad_qdii_detail
            ),
        }
        s6_errs, s6_warns = [], []
        lint_site.run_gate_s6(parsed, {}, {}, s6_errs, s6_warns, already_checked_json_gold=True)
        s6_joined = "\n".join(s6_errs)
        self.assertIn("境内 — · 离岸 —", s6_joined)
        self.assertIn('empty <span class="m-sub-val"></span>', s6_joined)
        self.assertTrue(any("index.html" in e and "#ch-qdii_mrf" in e for e in s6_errs), s6_errs)
        self.assertTrue(any("channels.html" in e and "#ch-qdii_mrf" in e for e in s6_errs), s6_errs)
        self.assertTrue(
            any("channels/qdii_mrf.html" in e and "300万合格投资者专享" in e for e in s6_errs),
            s6_errs,
        )

        # 2. Gate S7 catches assets/kline.js missing crypto read-only compliance guard, and passes when present
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets" / "klines").mkdir(parents=True)
            idx_html = (
                '<html><body><nav><a href="charts.html">K线</a></nav>'
                "<h1>驾驶舱</h1><div>上证指数 沪深300 创业板指 科创50 日欧台韩印非美 中美债市与REITs</div></body></html>"
            )
            ch_html = (
                '<html><body><h1>K线终端</h1>'
                '<button data-chart-group="non_us_global">非美</button>'
                '<button data-chart-group="bonds_reits">债</button></body></html>'
            )
            (root / "index.html").write_text(idx_html, encoding="utf-8")
            (root / "charts.html").write_text(ch_html, encoding="utf-8")
            (root / "assets" / "kline.js").write_text("/* missing crypto guard */\n", encoding="utf-8")
            shard_obj = {
                "shard": "core",
                "series": {
                    "idx_sh000001": {
                        "id": "idx_sh000001",
                        "bars": [["2026-11-26", 3880.0, 3910.0, 3870.0, 3900.0, 100.0]],
                    }
                },
            }
            (root / "assets" / "klines" / "core.json").write_text(json.dumps(shard_obj), encoding="utf-8")
            catalog = [{"id": "idx_sh000001", "name": "上证指数", "group": "a_index", "shard": "core", "priority": 1}]
            catalog.extend(
                {"id": sym_id, "name": sym_id, "group": "global_index", "shard": "core"}
                for sym_id in lint_site.REQUIRED_PUBLISHED_SERIES if sym_id != "idx_sh000001"
            )
            catalog.extend(
                {"id": f"stk_{i:06d}", "name": f"样本{i}", "group": "stocks", "shard": "core"}
                for i in range(90)
            )
            for entry in catalog:
                shard_obj["series"].setdefault(entry["id"], {
                    "id": entry["id"],
                    "bars": [["2026-11-26", 10.0, 11.0, 9.0, 10.5, 100.0]],
                })
            (root / "assets" / "klines" / "core.json").write_text(json.dumps(shard_obj), encoding="utf-8")
            manifest = {"schema_version": "1.0", "shards": {"core": "core.json"}, "catalog": catalog}
            (root / "assets" / "klines" / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            docs = {
                "index.html": lint_site.parse_html_file("index.html", root / "index.html", idx_html),
                "charts.html": lint_site.parse_html_file("charts.html", root / "charts.html", ch_html),
            }
            bad_errs, bad_warns = [], []
            lint_site.run_gate_s7(root, docs, bad_errs, bad_warns)
            self.assertTrue(any("assets/kline.js" in e and "境内禁止开展虚拟货币相关业务" in e for e in bad_errs), bad_errs)

            # Adding CRYPTO_ASSET_RE + 境内禁止开展虚拟货币相关业务 clears Gate S7 cleanly
            (root / "assets" / "kline.js").write_text(
                'const CRYPTO_ASSET_RE = /^crypto_/i; const MSG = "境内禁止开展虚拟货币相关业务";\n',
                encoding="utf-8",
            )
            ok_errs, ok_warns = [], []
            lint_site.run_gate_s7(root, docs, ok_errs, ok_warns)
            self.assertEqual(ok_errs, [])
            self.assertEqual(ok_warns, [])


class TestPolicyCalendarSectionAndGates(unittest.TestCase):
    def test_home_and_market_do_not_reintroduce_late_briefs(self):
        state = {"as_of_cst": "2026-12-02T18:33:00+08:00", "edition_id": "2026-12-02_1800"}
        brief = {"id": "late", "headline": "晚到简报", "home_featured": True,
                 "affected_markets": ["a_share"], "date_cst": "2026-12-02",
                 "received_at": "2026-12-02T18:33:01+08:00"}
        policy = {**state, "policy_briefs": [brief], "events": []}
        with patch.object(build_site, "_pcal_fallback_from_radars", side_effect=AssertionError("revived raw brief")):
            home = build_site._render_policy_calendar_section(policy, state, False)
            daily, count = build_site._render_market_news_radar("a-share", policy, state, False)
        self.assertEqual(count, 0)
        self.assertIn("未收录符合时点条件", daily)
        self.assertNotIn("晚到简报", home + daily)
        parsed_page = lint_site.parse_html_file("index.html", ROOT / "index.html", home)
        errors = []
        lint_site._check_published_policy_links({"index.html": parsed_page}, policy, errors, market_state=state)
        self.assertEqual(errors, [])
        injected = home.replace('</section>', '<article data-pcal-brief-id="late"></article></section>', 1)
        contaminated = lint_site.parse_html_file("index.html", ROOT / "index.html", injected)
        lint_site._check_published_policy_links({"index.html": contaminated}, policy, errors, market_state=state)
        self.assertTrue(any("unrelated policy briefs" in error for error in errors))

    def test_policy_source_links_are_bound_to_the_same_brief_and_displayed_on_both_pages(self):
        original = "https://www.federalreserve.gov/releases/h41/20261127/"
        extra = "https://www.newyorkfed.org/markets/desk-operations/repo?date=2026-11-27&view=results"
        case = {"as_of_cst": "2026-11-28T12:00:00+08:00", "policy_briefs": [{
            "id": "fed-funding", "headline": "联储资金水位核验", "home_featured": True, "affected_markets": ["us_stock"],
            "date_cst": "2026-11-27", "time_cst": "18:00",
            "source_url": original, "source_urls": [extra],
        }]}
        snippets = {
            "index.html": build_site._render_policy_calendar_section(case, {}, gold_blocked=False),
            "daily/us-stock-latest.html": build_site._render_market_news_radar("us-stock", case, {}, False)[0],
        }
        docs = {name: lint_site.parse_html_file(name, ROOT / name, raw) for name, raw in snippets.items()}
        issues = []
        lint_site._check_published_policy_links(docs, case, issues)
        self.assertEqual(issues, [])
        name = "daily/us-stock-latest.html"
        wrong = snippets[name].replace('data-pcal-brief-id="fed-funding"', 'data-pcal-brief-id="other-brief"')
        docs[name] = lint_site.parse_html_file(name, ROOT / name, wrong)
        lint_site._check_published_policy_links(docs, case, issues)
        self.assertEqual(len(issues), 2)
        self.assertTrue(any("fed-funding" in issue for issue in issues))
        self.assertTrue(any("other-brief" in issue for issue in issues))

    def test_policy_cards_use_validated_fields_and_lint_visible_source_attribution(self):
        policy = {"as_of_cst": "2026-11-28T12:00:00+08:00", "policy_briefs": [{
            "id": "pbc-notice", "headline": "央行正式公告", "summary": "按原公告核对生效日期",
            "authority": "中国人民银行", "date_cst": "2026-11-27", "time_cst": "18:00",
            "timestamp_cst": "2099-01-01", "plain_takeaway": "过时的早期文案",
            "home_featured": True, "affected_markets": ["a_share"],
            "source_url": "https://www.pbc.gov.cn/tiaofasi/20261127/index.html",
        }]}
        snippets = {
            "index.html": build_site._render_policy_calendar_section(policy, {}, False),
            "daily/a-share-latest.html": build_site._render_market_news_radar("a-share", policy, {}, False)[0],
        }
        for name, raw in snippets.items():
            with self.subTest(name=name):
                self.assertIn("中国人民银行 · 2026-11-27 18:00", raw)
                self.assertIn("按原公告核对生效日期", raw)
                self.assertNotIn("2099-01-01", raw)
                self.assertNotIn("过时的早期文案", raw)
        issues = []
        docs = {name: lint_site.parse_html_file(name, ROOT / name, raw) for name, raw in snippets.items()}
        lint_site._check_published_policy_links(docs, policy, issues)
        self.assertEqual(issues, [])

        raw = snippets["index.html"]
        card = re.search(r'<article [^>]*data-pcal-brief-id="pbc-notice".*?</article>', raw, re.S)[0]
        for wrong, expected in (
            (raw.replace("中国人民银行 · 2026-11-27 18:00", "另一机构 · 2026-11-28 11:30"), "attribution differs"),
            (raw.replace("央行正式公告", "另一场会议"), "headline differs"),
            (raw.replace("按原公告核对生效日期", "错误的公告摘要"), "summary differs"),
            (raw.replace(card, card + card), "repeats policy briefs"),
        ):
            with self.subTest(expected=expected):
                issues = []
                docs["index.html"] = lint_site.parse_html_file("index.html", ROOT / "index.html", wrong)
                lint_site._check_published_policy_links(docs, policy, issues)
                self.assertTrue(any(expected in issue for issue in issues), issues)

    def test_home_calendar_prefers_reviewed_events_and_preserves_direct_sources(self):
        source = "https://www.federalreserve.gov/newsevents/calendar.htm"
        event = {
            "event_id": "calendar-early-point", "title": "已到原定时刻的事件",
            "date_cst": "2026-11-28", "end_date_cst": "2026-11-28",
            "time_cst": "10:00", "date_precision": "exact", "impact_tier": "P1",
            "affected_markets": ["us_stock"], "source_url": source,
        }
        policy = {
            "edition_id": "2026-11-28_1130", "as_of_cst": "2026-11-28T12:00:00+08:00",
            "events": [event, dict(event, event_id="calendar-next", title="未到原定时刻的事件", time_cst="13:00")],
            "upcoming_events": [dict(event, title="未使用的旧日历")],
        }
        home = build_site._render_policy_calendar_section(policy, {}, False)
        self.assertIn("原定时刻已过", home)
        self.assertNotIn("近期已落地", home)
        self.assertNotIn("未使用的旧日历", home)
        self.assertEqual(home.count(f'href="{source}"'), 2)
        market = build_site._render_market_forward_calendar("us-stock", policy, "2026-11-28_1130")
        self.assertNotIn("已到原定时刻的事件", market)
        self.assertIn("未到原定时刻的事件", market)
        self.assertIn(f'href="{source}"', market)

    def test_daily_calendar_filters_markets_dates_and_windows_by_event_id(self):
        ed = "2026-11-28_1130"
        def event(event_id, start, end, time, markets=("gold",), precision="exact"):
            return {
                "event_id": event_id, "date_cst": start, "end_date_cst": end, "time_cst": time,
                "affected_markets": list(markets), "date_precision": precision,
                "title": event_id, "impact_tier": "P0",
                "market_transmission": "传导内容", "pre_event_stance": "纪律内容",
                "source_url": "https://example.org/calendar",
            }
        policy = {"edition_id": ed, "as_of_cst": "2026-11-28T12:00:00+08:00", "events": [
            event("past", "2026-11-28", "2026-11-28", "02:00"),
            event("late", "2026-12-13", "2026-12-13", "09:00"),
            event("equity-only", "2026-12-03", "2026-12-03", "09:00", ("a_share",)),
            event("ongoing", "2026-11-27", "2026-11-29", "时刻待核", precision="window_tbd"),
            event("exact", "2026-11-28", "2026-11-28", "13:00"),
            event("exact", "2026-11-28", "2026-11-28", "13:00"),
            event("horizon-edge", "2026-12-12", "2026-12-12", "09:00"),
        ]}
        calendar = build_site._render_market_forward_calendar("gold", policy, ed)
        self.assertEqual(re.findall(r'data-event-id="([^"]+)"', calendar), ["ongoing", "exact", "horizon-edge"])
        self.assertEqual(calendar.count('<th scope="col">'), 4)
        self.assertIn("时刻待核", calendar)
        self.assertIn("2026-11-27 至 2026-11-29", calendar)
        self.assertIn("2026-11-28 12:00", calendar)
        self.assertIn("2026-12-12", calendar)
        self.assertNotIn(">P0<", calendar)
        self.assertEqual(build_site._render_market_forward_calendar("gold", policy, "2026-11-28_0730"), "")

    def test_daily_calendar_replaces_only_the_matching_current_manuscript_table(self):
        hand_table = (
            '<h3 id="old-calendar">4. 未来 7–14 天全北京时间财经与政策日历</h3>'
            '<div class="mobile-scroll-cue" aria-hidden="true">← 左右滑动查看完整列 →</div>'
            '<div class="table-wrap"><table><thead>'
            '<tr><th>北京时间</th><th>核心事件与级别</th><th>跨资产传导要点</th><th>事前钱包纪律</th></tr>'
            '</thead><tbody><tr><td>原稿日期</td><td>手工复合事件</td><td>往期传导</td><td>往期纪律</td></tr></tbody>'
            '</table></div>'
        )
        unrelated = hand_table.replace("事前钱包纪律", "非日历专项说明")
        current = '<section id="sec-market-calendar"><table><tr data-event-id="structured"><td>当班</td></tr></table></section>'
        revised = build_site._place_daily_calendar(
            "<p>前文</p>" + hand_table + "<p>后文</p>", current,
            reused=False, original_issue="本班", original_url="gold-2026-11-28-1130.html",
        )
        self.assertEqual(revised.count("<table>"), 1)
        self.assertIn('href="gold-2026-11-28-1130.html#old-calendar"', revised)
        self.assertNotIn("手工复合事件", revised)
        self.assertIn("<p>后文</p>", revised)
        unmodified = build_site._place_daily_calendar(
            unrelated, current, reused=False, original_issue="本班", original_url="dated.html",
        )
        self.assertIn(unrelated, unmodified)

    def _sample_policy_cal(self) -> dict:
        return {
            "schema_version": "1.0",
            "edition_id": "2026-11-27_1130",
            "as_of_cst": "2026-11-27T12:28:00+08:00",
            "policy_briefs": [
                {
                    "id": "brief_cn_1",
                    "region": "CN",
                    "impact_tier": "P0",
                    "authority": "中国央行 / 国家统计局",
                    "date_cst": "2026-11-27",
                    "timestamp_cst": "2026-11-27 09:30 CST",
                    "headline": "央行单日净投放 2,225 亿元叠加 10 月工企利润同比高增",
                    "plain_takeaway": "短期资金面偏暖、企业盈利环比改善，但红灯防守纪律未改。",
                    "cross_market_transmission": "利好 A 股科技与红利承接，同时缓解港股中资权重估值压力。",
                    "action_guardrail": "严守 A 股股票上限 40%，不追高情绪脉冲，黄金新仓维持 0%。",
                },
                {
                    "id": "brief_us_1",
                    "region": "US",
                    "impact_tier": "P1",
                    "authority": "美国财政部 / 美联储",
                    "date_cst": "2026-11-27",
                    "timestamp_cst": "2026-11-27 06:00 CST",
                    "headline": "2,180 亿美元国债集中交割临近，10Y 美债重返 4.91%",
                    "plain_takeaway": "发债抽水推升长债收益率，压制高估值科技股。",
                    "cross_market_transmission": "美债利率走高同时施压港股联汇拆息与黄金真实利率。",
                    "action_guardrail": "新钱优先超短美债防弹衣，暂不加仓高估值美股科技。",
                },
                {
                    "id": "brief_gl_1",
                    "region": "GLOBAL",
                    "impact_tier": "P2",
                    "authority": "OPEC+ 秘书处",
                    "date_cst": "2026-11-27",
                    "timestamp_cst": "2026-11-27 10:00 CST",
                    "headline": "第 42 届部长级会议临近，市场观察增产配额表态",
                    "plain_takeaway": "能源供需节奏牵动全球通胀预期。",
                    "cross_market_transmission": "油价若急涨会再度推高美债收益率。",
                    "action_guardrail": "远离高溢价场内商品 LOF，仅做宏观景气观察。",
                },
            ],
            "upcoming_events": [
                {
                    "id": "ev_today",
                    "region": "HK",
                    "impact_tier": "P1",
                    "date_cst": "2026-11-27",
                    "time_cst": "16:00 CST",
                    "date_precision": "exact",
                    "title": "港股 11 月期指结算与美团三季报披露",
                    "expected_consensus": "关注盘后业绩指引与核心本地商业利润率",
                    "cross_market_transmission": "牵动恒生科技权重与南向资金风偏。",
                    "upside_trigger": "业绩超预期且指引积极，带动恒科放量企稳。",
                    "downside_trigger": "竞争加剧压制利润率引发科技权重回踩。",
                    "pre_event_discipline": "盘中不赌财报方向，等正式公告落地再评估。",
                },
                {
                    "id": "ev_tomorrow",
                    "region": "US",
                    "impact_tier": "P0",
                    "date_cst": "2026-11-28",
                    "time_cst": "13:00 CST",
                    "date_precision": "exact",
                    "title": "美联储进入 12 月议息前缄默期",
                    "expected_consensus": "市场押注高利率维持更久，关注最后官员表态",
                    "cross_market_transmission": "影响美债 10Y 与美元指数波动区间。",
                    "upside_trigger": "鸽派信号带动美债收益率回落至 4.70% 下方。",
                    "downside_trigger": "鹰派表态令 10Y 美债逼近 5.0% 警戒区。",
                    "pre_event_discipline": "保持美股防弹衣与超短债组合，严禁杠杆。",
                },
                {
                    "id": "ev_eu_14d",
                    "region": "EU",
                    "impact_tier": "P1",
                    "date_cst": "2026-12-03",
                    "time_cst": "18:00 CST",
                    "date_precision": "exact",
                    "title": "欧元区 11 月调和 CPI 初值公布",
                    "expected_consensus": "核心通胀环比温和回落",
                    "cross_market_transmission": "影响欧央行降息节奏与德股 DAX 估值。",
                    "upside_trigger": "通胀温和回落利好欧股低费直投工具。",
                    "downside_trigger": "服务业通胀黏性超预期推高欧债收益率。",
                    "pre_event_discipline": "境内跨境工具买前必核参考净值溢价。",
                },
                {
                    "id": "ev_tbd_30d",
                    "region": "CN",
                    "impact_tier": "P0",
                    "date_cst": "2026-12-15",
                    "time_cst": "",
                    "date_precision": "window_tbd",
                    "title": "中央经济工作会议定调 2027 年宏观政策",
                    "expected_consensus": "关注赤字率、扩内需与科技自主可控定调",
                    "cross_market_transmission": "直接定调 A 股与港股跨年主线及中债久期。",
                    "upside_trigger": "财政发力与消费托举力度超预期。",
                    "downside_trigger": "总量刺激克制导致高弹性题材获利回吐。",
                    "pre_event_discipline": "会议窗口前严控追高，保留红利与债券压舱石。",
                },
                {
                    "id": "ev_jp_30d",
                    "region": "JP",
                    "impact_tier": "P0",
                    "date_cst": "2026-12-18",
                    "time_cst": "11:00 CST",
                    "date_precision": "exact",
                    "title": "日本央行 12 月议息决议与美股四巫日",
                    "expected_consensus": "市场高度警惕日元 160 关口附近政策加息与汇市干预",
                    "cross_market_transmission": "日元若急升易触发套息平仓波及全球科技股。",
                    "upside_trigger": "节奏渐进透明，汇市平稳过渡。",
                    "downside_trigger": "超预期鹰派引发美元兑日元 3 日急跌触发危机熔断观察。",
                    "pre_event_discipline": "提前核查组合波动承受力，严守现金缓冲。",
                },
            ],
        }

    def test_policy_calendar_renders_live_state_and_fallback_cleanly(self):
        gold_snap = json.loads((ROOT / "gold" / "data_snapshot.json").read_text(encoding="utf-8"))
        eq_state = json.loads((ROOT / "equity" / "state" / "market_state.json").read_text(encoding="utf-8"))
        sample_pcal = self._sample_policy_cal()
        sample_equity = {**eq_state, "as_of_cst": sample_pcal["as_of_cst"]}

        cockpit_live = build_site.build_cockpit_page(
            gold_snap,
            sample_equity,
            {},
            {"a-share": 76, "hk-stock": 75, "us-stock": 80},
            policy_calendar=sample_pcal,
        )
        # Placed right above #sec-risk-radar & jump-bar pill present
        pos_pcal = cockpit_live.find('id="sec-policy-calendar"')
        pos_risk = cockpit_live.find('id="sec-risk-radar"')
        self.assertGreater(pos_pcal, 0)
        self.assertGreater(pos_risk, pos_pcal)
        self.assertIn('<a class="home-jump-pill" href="#sec-policy-calendar">🧭 时政深解与日历</a>', cockpit_live)
        self.assertIn("🧭 核心时政政策深解 · 未来 14–30 天金融时政日历", cockpit_live)
        self.assertIn("上证指数（000001.SH）", cockpit_live)

        # Pure-Chinese badges & zero raw P0/P1/P2 in .pcal-tier-pill
        snap = lint_site._inspect_policy_calendar_section(cockpit_live)
        self.assertIsNotNone(snap)
        self.assertIn("核心时政", snap.inner_text)
        self.assertGreaterEqual(len(snap.tier_pill_texts), 6)
        self.assertTrue(any("🔴 一级关键" in t for t in snap.tier_pill_texts))
        self.assertTrue(any("🟠 二级重点" in t for t in snap.tier_pill_texts))
        self.assertTrue(any("⚪ 三级常规" in t for t in snap.tier_pill_texts))
        for t in snap.tier_pill_texts:
            self.assertIsNone(lint_site.PCAL_RAW_TIER_RE.search(t), f"Raw tier leaked in pill: {t!r}")

        # Countdown labels, window_tbd, filter bar & 15-30d toggle button
        self.assertIn(">今日<", cockpit_live)
        self.assertIn(">明日<", cockpit_live)
        self.assertIn("T+6 天", cockpit_live)
        self.assertIn("窗口待定", cockpit_live)
        self.assertIn('id="pcal-toggle-30d"', cockpit_live)
        self.assertIn('data-pcal-region="GLOBAL_EX"', cockpit_live)
        self.assertIn('data-pcal-tier="P0"', cockpit_live)

        # cmd-nav-data includes policy calendar entry & 48 glossary terms preserved
        cmd_items = build_site._build_cmd_nav_items("", 231)
        self.assertTrue(
            any(
                it.get("title") == "🧭 核心时政深解与未来 30 天金融日历"
                and it.get("href") == "index.html#sec-policy-calendar"
                for it in cmd_items
            )
        )
        self.assertGreaterEqual(len(build_site.GLOSSARY_TERMS), 48)

        # Verify real live equity/state/policy_calendar.json fields (watch_triggers/market_transmission/pre_event_stance) render cleanly
        live_pcal_path = ROOT / "equity" / "state" / "policy_calendar.json"
        if live_pcal_path.is_file():
            live_pcal = json.loads(live_pcal_path.read_text(encoding="utf-8"))
            self.assertTrue(live_pcal.get("as_of_cst"))
            self.assertGreaterEqual(len(live_pcal.get("events") or []), 1)
            live_gold_blocked = lint_site._is_gold_new_buy_blocked(gold_snap, eq_state)
            live_html = build_site._render_policy_calendar_section(
                live_pcal, eq_state, gold_blocked=live_gold_blocked
            )
            live_snap = lint_site._inspect_policy_calendar_section(live_html)
            self.assertIsNotNone(live_snap)
            self.assertIn("核心时政", live_snap.inner_text)
            for t in live_snap.tier_pill_texts:
                self.assertIsNone(lint_site.PCAL_RAW_TIER_RE.search(t), f"Raw tier leaked on live policy_calendar: {t!r}")
            self.assertIsNone(
                lint_site.PCAL_RAW_TIER_RE.search(live_snap.inner_text),
                "Raw P0/P1/P2 leaked inside live #sec-policy-calendar inner_text",
            )
            # 实操边界 never starts with awkward 但/但是/不过
            self.assertNotIn("<strong>实操边界：</strong>但", live_html)
            self.assertNotIn("<strong>实操边界：</strong>不过", live_html)
            first_ev = (live_pcal.get("events") or live_pcal.get("upcoming_events") or [{}])[0]
            if isinstance(first_ev.get("watch_triggers"), dict) and first_ev["watch_triggers"].get("upside_bull"):
                self.assertIn(html.escape(first_ev["watch_triggers"]["upside_bull"][:16], quote=True), live_html)
            if first_ev.get("pre_event_stance"):
                self.assertIn(html.escape(first_ev["pre_event_stance"][:16], quote=True), live_html)

        # HTML-escaped <= / >= operators in pre_event_stance & watch_triggers (P0-4 Monday rollover guard)
        esc_pcal = {
            "as_of_cst": "2026-11-30T07:30:00+08:00",
            "policy_briefs": sample_pcal["policy_briefs"],
            "events": [
                {
                    "event_id": "cn_nov_pmi_html_escape_test",
                    "date_cst": "2026-11-30",
                    "end_date_cst": "2026-11-30",
                    "date_precision": "exact",
                    "time_cst": "09:30",
                    "region": "CN",
                    "category": "macro_data",
                    "impact_tier": "P0",
                    "title": "中国 11 月官方 PMI 发布",
                    "expected_consensus": "预期 50.1",
                    "market_transmission": "景气读数影响顺周期",
                    "watch_triggers": {"upside_bull": "PMI >=50.5 提振内需", "downside_bear": "PMI <49.5 承压"},
                    "pre_event_stance": "A 股严守 <=40% 上限与红利底座。",
                    "affected_markets": ["a_share"],
                    "source_url": "https://www.stats.gov.cn/",
                }
            ],
        }
        esc_html = build_site._render_policy_calendar_section(esc_pcal, eq_state, gold_blocked=True)
        self.assertIn(html.escape("A 股严守 <=40% 上限与红", quote=True), esc_html)
        self.assertIn(html.escape("PMI >=50.5 提振内需", quote=True), esc_html)

        # Exact multi-day span renders end_date_cst cleanly (self-contained fixture immune to calendar rollover)
        span_pcal = {
            "as_of_cst": "2026-11-27T18:00:00+08:00",
            "policy_briefs": sample_pcal["policy_briefs"],
            "events": [
                {
                    "event_id": "span_test_20261130",
                    "date_cst": "2026-11-30",
                    "end_date_cst": "2026-12-01",
                    "date_precision": "exact",
                    "time_cst": "21:30",
                    "region": "US",
                    "category": "liquidity_treasury",
                    "impact_tier": "P1",
                    "title": "跨月美债结算窗口测试",
                    "expected_consensus": "测试预期",
                    "market_transmission": "测试传导",
                    "pre_event_stance": "严守防守仓位。",
                    "affected_markets": ["us_stock"],
                    "source_url": "https://home.treasury.gov/",
                }
            ],
        }
        span_html = build_site._render_policy_calendar_section(span_pcal, eq_state, gold_blocked=True)
        self.assertIn("2026-11-30–12-01 21:30", span_html)

        # Leading 但/但是/不过 is stripped cleanly when market_impact splits into 实操边界
        conj_pcal = {
            "as_of_cst": "2026-11-27T12:28:00+08:00",
            "policy_briefs": [
                {
                    "id": "b_conj",
                    "date_cst": "2026-11-27",
                    "region": "CN",
                    "impact_tier": "P1",
                    "authority": "央行",
                    "headline": "测试转折词剥离",
                    "summary": "摘要。",
                    "affected_markets": ["a_share"],
                    "market_impact": "短线情绪回暖；但是，沪深 300 仍在年线下严守仓位上限。",
                }
            ],
            "events": sample_pcal.get("events") or sample_pcal.get("upcoming_events") or [],
        }
        conj_html = build_site._render_policy_calendar_section(conj_pcal, eq_state, gold_blocked=True)
        self.assertIn("<strong>实操边界：</strong>沪深 300 仍在年线下严守仓位上限。", conj_html)

        # Sticky desktop left column CSS & smart 15-30d toggle hiding in app.js
        app_css = (ROOT / "scripts" / "web_assets" / "app.css").read_text(encoding="utf-8")
        app_js = (ROOT / "scripts" / "web_assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("@media (min-width: 961px)", app_css)
        self.assertIn(".pcal-col:first-child", app_css)
        self.assertIn("const hideToggle = !show30d && hidden30d === 0;", app_js)

        # Graceful fallback when policy_calendar is None (live market_state.policy_radars & minimal fixture)
        cockpit_fb = build_site.build_cockpit_page(
            gold_snap,
            eq_state,
            {},
            {"a-share": 76, "hk-stock": 75, "us-stock": 80},
            policy_calendar=None,
        )
        fb_snap = lint_site._inspect_policy_calendar_section(cockpit_fb)
        self.assertIsNotNone(fb_snap)
        self.assertIn("核心时政", fb_snap.inner_text)
        self.assertNotIn("NaN", fb_snap.inner_text)
        for t in fb_snap.tier_pill_texts:
            self.assertIsNone(lint_site.PCAL_RAW_TIER_RE.search(t))

        min_cockpit = build_site.build_cockpit_page(
            {"new_buy_allowed": False, "tier_code": "Tier 0", "as_of_short": "2026-11-27 07:30"},
            {"as_of_cst": "2026-11-27T07:30:00+08:00", "markets": {"a_share": {"benchmark_sse": 3486.0}}},
            {},
            {"a-share": 76},
            policy_calendar=None,
        )
        min_snap = lint_site._inspect_policy_calendar_section(min_cockpit)
        self.assertIsNotNone(min_snap)
        self.assertIn("核心时政", min_snap.inner_text)
        self.assertNotIn("NaN", min_snap.inner_text)

    def test_gate_s3_and_s6_policy_calendar_guards(self):
        # Gate S3 blocks policy_calendar.json, realtime_monitor.py, wechat_notify.py, sqlite & notify config leaks
        for leak_tok in (
            "policy_calendar.json",
            "realtime_monitor.py",
            "wechat_notify.py",
            "realtime-monitor.sqlite3",
            "notify.example.json",
            "notify.json",
        ):
            self.assertIsNotNone(
                lint_site.S3_INTERNAL_ENG_LEAK_RE.search(f"请检查 {leak_tok} 输出"),
                f"Gate S3 missed leak token: {leak_tok}",
            )
            self.assertIsNotNone(
                build_site._HARD_INFRA_RE.search(f"请检查 {leak_tok} 输出"),
                f"build_site._HARD_INFRA_RE missed leak token: {leak_tok}",
            )

        # Aligned GOLD_ACTIVE_BUY_RE catches 低吸/布局/上车 while preserving negation guards
        for bad_line in ("会前可低吸黄金防通胀", "建议布局黄金ETF 518880", "趁回调上车 518880"):
            m = lint_site.GOLD_ACTIVE_BUY_RE.search(bad_line)
            self.assertIsNotNone(m, f"Missed gold active buy phrase: {bad_line}")
            self.assertFalse(lint_site._gold_action_is_guarded(bad_line, m), bad_line)
        for safe_line in ("红灯停期暂不布局黄金", "严禁低吸黄金ETF 518880", "不要上车 518880"):
            for m in lint_site.GOLD_ACTIVE_BUY_RE.finditer(safe_line):
                self.assertTrue(lint_site._gold_action_is_guarded(safe_line, m), safe_line)

        # Gate S6 enforces #sec-policy-calendar checks when POLICY_CALENDAR_PATH exists
        with tempfile.TemporaryDirectory() as tmp:
            pcal_file = Path(tmp) / "policy_calendar.json"
            pcal_file.write_text(json.dumps(self._sample_policy_cal(), ensure_ascii=False), encoding="utf-8")

            bad_index = (
                "<!doctype html><html><body><h1>驾驶舱</h1>"
                '<section id="sec-policy-calendar">'
                '<h2>普通日程表</h2>'
                '<span class="pcal-tier-pill pcal-tier-p0">P0 关键</span>'
                "<p>政策落地后可立即买入黄金ETF 518880 抢反弹。</p>"
                "</section></body></html>"
            )
            parsed = {
                "index.html": lint_site.parse_html_file("index.html", Path("index.html"), bad_index),
            }
            errs, warns = [], []
            with patch.object(lint_site, "POLICY_CALENDAR_PATH", pcal_file):
                lint_site.run_gate_s6(
                    parsed,
                    {"tier_code": "Tier 0", "new_buy_allowed": False},
                    {"markets": {"a_share": {}, "hk_stock": {}, "us_stock": {}}},
                    errs,
                    warns,
                    already_checked_json_gold=True,
                )
            joined = "\n".join(errs)
            self.assertIn("missing required heading/text '核心时政'", joined)
            self.assertIn("leaked raw tier code", joined)
            self.assertIn("#sec-policy-calendar Gold Tier 0 mutex violation", joined)

            # Gate S6 full inner_text scan catches raw P0/P1/P2 leaked OUTSIDE .pcal-tier-pill!
            prose_tier_leak_index = (
                "<!doctype html><html><body><h1>驾驶舱</h1>"
                '<section id="sec-policy-calendar">'
                "<h2>🧭 核心时政政策深解</h2>"
                '<span class="pcal-tier-pill pcal-tier-p0">🔴 一级关键</span>'
                "<p>本周重点盯紧 P1 级别财政会议与 P0 联储决议。</p>"
                "</section></body></html>"
            )
            errs_prose, warns_prose = [], []
            with patch.object(lint_site, "POLICY_CALENDAR_PATH", pcal_file):
                lint_site.run_gate_s6(
                    {"index.html": lint_site.parse_html_file("index.html", Path("index.html"), prose_tier_leak_index)},
                    {"tier_code": "Tier 0", "new_buy_allowed": False},
                    {"markets": {"a_share": {}, "hk_stock": {}, "us_stock": {}}},
                    errs_prose,
                    warns_prose,
                    already_checked_json_gold=True,
                )
            self.assertTrue(
                any("visible text leaked raw tier code(s)" in e and "P0" in e and "P1" in e for e in errs_prose),
                errs_prose,
            )

            # Missing #sec-policy-calendar completely is also caught
            missing_index = "<!doctype html><html><body><h1>驾驶舱</h1></body></html>"
            errs2, warns2 = [], []
            with patch.object(lint_site, "POLICY_CALENDAR_PATH", pcal_file):
                lint_site.run_gate_s6(
                    {"index.html": lint_site.parse_html_file("index.html", Path("index.html"), missing_index)},
                    {"tier_code": "Tier 0", "new_buy_allowed": False},
                    {"markets": {"a_share": {}, "hk_stock": {}, "us_stock": {}}},
                    errs2,
                    warns2,
                    already_checked_json_gold=True,
                )
            self.assertTrue(any("missing #sec-policy-calendar" in e for e in errs2), errs2)


class TestFullSiteRedesignBugFixesAndIA(unittest.TestCase):
    def test_parse_scorecard_stats_ignores_at_least_partial_percentage(self):
        gold_md = (
            "| 统计口径 | 项数 | 兑现 | 部分兑现 | 证伪 | 未触发 | 完全兑现率 | 至少部分兑现（已评分） |\n"
            "| --- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |\n"
            "| 已到期（投资项） | 14（投资计分 12） | 7 | 5 | 0 | 2 | 58.3% | 100.0% |\n"
            "| 持续追踪 | 4 | — | — | — | — | — | — |\n"
        )
        stats = build_site.parse_scorecard_stats(gold_md, "")
        self.assertEqual(stats["gold"]["hit"], 7)
        self.assertEqual(stats["gold"]["partial"], 5)
        self.assertEqual(stats["gold"]["miss"], 0)
        self.assertAlmostEqual(stats["gold"]["at_least_partial_pct"], 100.0)
        # Also confirm real live SCORECARD.md never confuses 100% rate with partial count
        live_gold = (ROOT / "gold" / "daily" / "SCORECARD.md").read_text(encoding="utf-8")
        live_eq = (ROOT / "equity" / "daily" / "SCORECARD.md").read_text(encoding="utf-8")
        live_stats = build_site.parse_scorecard_stats(live_gold, live_eq)
        self.assertGreaterEqual(live_stats["gold"]["partial"], 0)
        self.assertLessEqual(live_stats["gold"]["partial"], live_stats["gold"]["settled"])

    def test_inject_glossary_tips_skips_badge_and_pill_classes(self):
        html = (
            '<div class="ch-card">'
            '<span class="ch-badge">34只LOF退市线</span>'
            '<p>购买跨境基金时必须避开场内溢价与 LOF 退市陷阱。</p>'
            "</div>"
        )
        out = build_site.inject_glossary_tips(html)
        self.assertIn('<span class="ch-badge">34只LOF退市线</span>', out)
        self.assertIn('data-term="lof_delist"', out)
        self.assertIn('data-term="premium_discount"', out)

    def test_redesign_assets_prevent_provider_leak_and_mobile_overflow(self):
        kline_js = (ROOT / "scripts" / "web_assets" / "kline.js").read_text(encoding="utf-8")
        app_css = (ROOT / "scripts" / "web_assets" / "app.css").read_text(encoding="utf-8")
        app_js = (ROOT / "scripts" / "web_assets" / "app.js").read_text(encoding="utf-8")

        self.assertIn("PROVIDER_LABELS", kline_js)
        self.assertIn("tencent_newfqkline", kline_js)
        self.assertIn("function fmtProviderLabel(", kline_js)

        self.assertIn(".compact-alert-pill", app_css)
        self.assertIn("white-space: normal;", app_css)
        self.assertIn(".mobile-tabbar", app_css)
        self.assertIn(".nav-drop-item", app_css)
        self.assertIn("justify-content: flex-start;", app_css)
        self.assertIn(".watch-drawer", app_css)

        self.assertIn("formatCount: formatCount", app_js)
        self.assertIn("goToIndex: goToIndex", app_js)
        self.assertIn(".lamp-defend", app_css)
        self.assertIn(".ah-mcards", app_css)
        self.assertIn("align-items: stretch;", app_css)
        # Ensure .ah-mcards mobile display:flex appears AFTER base .ah-mcards display:none
        base_ah_pos = app_css.find(".ah-mcards {\n  display: none;")
        mob_ah_pos = app_css.rfind(".ah-mcards {\n    display: flex;")
        self.assertGreater(base_ah_pos, 0)
        self.assertGreater(mob_ah_pos, base_ah_pos)
        # Ensure equity/pdf_common classify_callout treats 极简方案 as calm guard, not danger
        import equity.pdf_common as pdf_common
        cls = pdf_common.classify_callout(
            ["极简“低费 ETF + 门控黄金”默认方案", "下单前务必避坑高溢价场内产品。"]
        )
        self.assertNotIn("callout-danger", cls)


class TestVisualWidgetsAndUncappedMarketNews(unittest.TestCase):
    def test_all_four_visual_widget_types_render_collision_free_svgs(self):
        import visual_widgets
        import svg_geometry

        specs = [
            {
                "type": "waterfall",
                "title": "现金流与利润桥拆解（亿元）",
                "subtitle": "从核心主业到最终净利分项瀑布",
                "unit": "亿",
                "takeaway": "新业务扩张带来阶段性拖累，但主业现金流底盘稳健。",
                "bars": [
                    {"label": "核心主业", "value": 43.9, "kind": "start", "val_label": "+43.9亿"},
                    {"label": "海外投入", "value": -20.9, "kind": "sub", "val_label": "-20.9亿"},
                    {"label": "税费财务", "value": -4.5, "kind": "sub"},
                    {"label": "归母净利", "value": 18.5, "kind": "total", "val_label": "净剩18.5亿"},
                    {"label": "去年同期", "value": 21.0, "kind": "compare", "val_label": "同比21.0亿"},
                ],
                "benchmark": {"value": 22.0, "label": "市场一致预期 22.0 亿"},
            },
            {
                "type": "bar_compare",
                "title": "国内渠道单克价格横向对比（元/克）",
                "subtitle": "越短越省钱",
                "max_val": 1100,
                "unit": "元/克",
                "threshold": {"val": 850, "label": "合理参考线", "color": "#15803d"},
                "items": [
                    {"label": "上金所基准", "value": 784.4, "val_label": "784.4 元/克", "tag": "无溢价", "color": "#15803d", "highlight": True},
                    {"label": "四大行金条", "value": 814.0, "val_label": "814.0 元/克", "tag": "+29.6 元", "color": "#1d4ed8"},
                    {"label": "品牌首饰", "value": 1068.0, "val_label": "1,068 元/克", "tag": "含工费", "color": "#dc2626"},
                ],
            },
            {
                "type": "anchor_range",
                "title": "焦点股现价 vs 安全买点锚对比（元）",
                "subtitle": "实心点为现价，绿色带为安全买点锚",
                "items": [
                    {
                        "name": "招商银行",
                        "code": "600036",
                        "current": 43.5,
                        "anchor_low": 40.5,
                        "anchor_high": 42.0,
                        "unit": "元",
                        "stance": "base",
                        "stance_label": "高息底座",
                        "gap_label": "高出锚顶 +3.6%",
                        "hint": "回踩锚区再分批",
                    },
                    {
                        "name": "中微公司",
                        "code": "688012",
                        "current": 236.0,
                        "anchor_low": 195.0,
                        "anchor_high": 210.0,
                        "unit": "元",
                        "stance": "wait",
                        "stance_label": "静待回踩",
                        "gap_label": "高出锚顶 +12.4%",
                        "hint": "不追高等待回踩",
                    },
                ],
            },
            {
                "type": "flow_chain",
                "title": "政策落地到仓位风控四步传导链",
                "subtitle": "一步看懂因果路径",
                "steps": [
                    {"step": "第 1 环", "title": "国常会定调", "metric": "增量政策落地", "desc": "定向支持内需与设备更新", "tone": "blue"},
                    {"step": "第 2 环", "title": "资金回流", "metric": "成交 >2万亿", "desc": "两市成交放量确认情绪", "tone": "amber"},
                    {"step": "第 3 环", "title": "基差验证", "metric": "IF 升水收敛", "desc": "正套对冲非单边看空", "tone": "teal"},
                    {"step": "第 4 环", "title": "仓位纪律", "metric": "上限 <=40%", "desc": "维持红灯总仓位上限不变", "tone": "red"},
                ],
            },
        ]
        rendered_by_type: dict[str, str] = {}
        for spec in specs:
            self.assertEqual(visual_widgets.validate_visual_spec(spec), [], spec["type"])
            rendered = visual_widgets.render_visual_chart(spec)
            rendered_by_type[spec["type"]] = rendered
            self.assertIn("<svg ", rendered)
            self.assertIn('class="chart-box visual-chart-box"', rendered)
            issues = svg_geometry.check_svg_text_geometry(rendered, label=f"test:{spec['type']}")
            self.assertEqual(issues, [], f"SVG geometry collision on {spec['type']}: {issues}")
        # Verify real renderer fields actually appear in output SVGs
        self.assertIn("+43.9亿", rendered_by_type["waterfall"])
        self.assertIn("净剩18.5亿", rendered_by_type["waterfall"])
        self.assertIn("同比21.0亿", rendered_by_type["waterfall"])
        self.assertIn("高息底座", rendered_by_type["anchor_range"])
        self.assertIn("高出锚顶 +3.6%", rendered_by_type["anchor_range"])
        self.assertIn("回踩锚区再分批", rendered_by_type["anchor_range"])
        self.assertIn("增量政策落地", rendered_by_type["flow_chain"])
        self.assertIn("定向支持内需与设备更新", rendered_by_type["flow_chain"])

    def test_home_caps_featured_briefs_at_9_while_single_market_news_is_uncapped(self):
        eq_state = json.loads((ROOT / "equity" / "state" / "market_state.json").read_text(encoding="utf-8"))
        # Build 14 synthetic briefs all targeting a_share, with 11 marked home_featured=True
        many_briefs = [
            {
                "id": f"b_ashare_{i:02d}",
                "date_cst": "2026-11-27",
                "time_cst": f"{8 + (i % 10):02d}:30",
                "region": "CN",
                "category": "policy_regulation",
                "impact_tier": "P0" if i < 4 else "P1",
                "home_featured": i < 11,
                "authority": "央行与证监会联合公告",
                "headline": f"A股重磅新闻第 {i + 1} 条测试标题",
                "summary": f"第 {i + 1} 条重要新闻详尽摘要内容。",
                "affected_markets": ["a_share", "hk_stock"] if i % 2 == 0 else ["a_share"],
                "market_impact": "影响板块估值节奏；严守红灯仓位上限，暂不新买黄金。",
                "source_url": "https://www.gov.cn/",
            }
            for i in range(14)
        ]
        synth_pcal = {
            "edition_id": "2026-11-27_1800_r2",
            "as_of_cst": "2026-11-27T23:55:00+08:00",
            "horizon_days": 30,
            "policy_briefs": many_briefs,
            "events": [],
        }

        # Home page MUST clamp featured briefs to <= 9 and render quick-jump uncapped count (14)
        home_html = build_site._render_policy_calendar_section(synth_pcal, eq_state, gold_blocked=True)
        self.assertEqual(home_html.count("pcal-brief-card"), 9)
        self.assertIn('id="pcal-brief-filters"', home_html)
        self.assertIn("a-share-latest.html#sec-market-news", home_html)
        self.assertIn("14 条", home_html)

        # Single-market news radar MUST display ALL 14 A-share briefs with ZERO upper cap!
        mnews_html, mnews_cnt = build_site._render_market_news_radar(
            "a-share", synth_pcal, eq_state, gold_blocked=True
        )
        self.assertEqual(mnews_cnt, 14)
        self.assertEqual(mnews_html.count("mnews-card"), 14)
        self.assertIn('id="sec-market-news"', mnews_html)
        self.assertIn("A股重磅新闻第 14 条测试标题", mnews_html)
        # No raw P0/P1/P2 leaked in visible inner text
        m_parser = lint_site._PolicyCalendarSectionParser("sec-market-news")
        m_parser.feed(mnews_html)
        m_parser.close()
        m_snap = m_parser.result()
        self.assertIsNotNone(m_snap)
        self.assertIsNone(lint_site.PCAL_RAW_TIER_RE.search(m_snap.inner_text))

        # Verify both locked & unlocked gold_blocked paths render cleanly on synthetic fixture
        home_unlocked = build_site._render_policy_calendar_section(synth_pcal, eq_state, gold_blocked=False)
        self.assertEqual(home_unlocked.count("pcal-brief-card"), 9)

        # Live repo policy_calendar.json matches live Gold lock & uncapped counts per market without brittle floors
        gold_snap = json.loads((ROOT / "gold" / "data_snapshot.json").read_text(encoding="utf-8"))
        live_gold_blocked = lint_site._is_gold_new_buy_blocked(gold_snap, eq_state)
        live_pcal = json.loads((ROOT / "equity" / "state" / "policy_calendar.json").read_text(encoding="utf-8"))
        live_home = build_site._render_policy_calendar_section(live_pcal, eq_state, gold_blocked=live_gold_blocked)
        home_card_cnt = live_home.count("pcal-brief-card")
        self.assertTrue(1 <= home_card_cnt <= 9, f"Expected 1-9 featured home briefs, got {home_card_cnt}")
        live_briefs = live_pcal.get("policy_briefs") or []
        for mslug, mk_key in (("a-share", "a_share"), ("hk-stock", "hk_stock"), ("us-stock", "us_stock"), ("gold", "gold")):
            expected_cnt = sum(1 for b in live_briefs if mk_key in (b.get("affected_markets") or []))
            mh, mcnt = build_site._render_market_news_radar(mslug, live_pcal, eq_state, gold_blocked=live_gold_blocked)
            self.assertEqual(mcnt, expected_cnt, f"Market {mslug} count diverged from policy_calendar.json")
            self.assertGreaterEqual(mcnt, 1, f"Expected >=1 uncapped brief for {mslug}, got {mcnt}")
            self.assertEqual(mh.count("mnews-card"), mcnt)

    def test_auto_visual_cockpit_stacked_probability_ribbon_and_flow_chain(self):
        gold_snap = json.loads((ROOT / "gold" / "data_snapshot.json").read_text(encoding="utf-8"))
        eq_state = json.loads((ROOT / "equity" / "state" / "market_state.json").read_text(encoding="utf-8"))

        # Top visual cockpit renders cleanly for both equity and gold
        eq_cockpit = build_site._render_daily_visual_cockpit("a-share", eq_state, gold_snap, "")
        self.assertIn("daily-visual-cockpit", eq_cockpit)
        self.assertIn("dvc-alloc-bar", eq_cockpit)
        self.assertIn("dvc-brake-grid", eq_cockpit)
        gold_cockpit = build_site._render_daily_visual_cockpit("gold", eq_state, gold_snap, "")
        self.assertIn("daily-visual-cockpit", gold_cockpit)
        self.assertIn("买金四步红绿灯进度仪", gold_cockpit)

        # Auto-upgrades <ul> 4-scenario probability block AND inline flow chain
        sample_body = (
            "<p><strong>跨资产传导链（一句话）</strong>：「中东油价高位 → 10年期美债逼近 5% → 美元走强 → 股票估值承压」。</p>"
            "<ul>"
            "<li><strong>情景一：震荡修复</strong>：●●●●○○○○○○（40%）—— 核心理由。</li>"
            "<li><strong>情景二：缓步回踩</strong>：●●●○○○○○○○（30%）—— 次要理由。</li>"
            "<li><strong>情景三：政策强刺激</strong>：●●○○○○○○○○（20%）—— 上行催化。</li>"
            "<li><strong>情景四：外部冲击</strong>：●○○○○○○○○○（10%）—— 尾部风控。</li>"
            "</ul>"
        )
        enhanced = build_site._enhance_daily_body_visuals(sample_body)
        self.assertIn("prob-ribbon-card", enhanced)
        self.assertIn("prob-seg", enhanced)
        self.assertIn("pdot-on", enhanced)
        self.assertIn("inline-flow-wrap", enhanced)
        self.assertIn("ifc-node", enhanced)

    def test_scenario_ribbon_preserves_source_probabilities_and_horizon(self):
        def table(data):
            body = "".join(f"<tr><td>{name}</td><td>{weight}</td></tr>" for name, weight in data)
            return '<div class="table-wrap"><table><tr><th>情景</th><th>原刊权重</th></tr>' + body + '</table></div>'

        data = [("上涨", "37.5%"), ("盘整", "62.5%"), ("下跌", "0%")]
        original = table(data)
        enhanced = build_site._enhance_daily_body_visuals(original)
        self.assertIn("width:37.5%", enhanced)
        self.assertIn("下跌 <strong>0%</strong>", enhanced)
        self.assertNotIn("48 小时", enhanced)
        self.assertNotIn("prob-ribbon-card", build_site._enhance_daily_body_visuals(original.replace("情景", "账户资产")))
        # Verify missing/contradictory figures, explicit totals and unequal lengths stay as printed.
        for rows in (
            [("涨", "●●●○○○○○○○"), ("跌", "●●○○○○○○○○")],
            [("涨", "40% ●●●○○○○○○○"), ("跌", "60% ●●●●●●○○○○")],
            data + [("余下", "待发布")], data + [("合计", "90%")],
            [("涨", "30%"), ("跌", "70% ●●●●●●●○○○○")],
            [("涨", "低于 40%"), ("跌", "60%")],
        ):
            with self.subTest(rows=rows):
                markup = table(rows)
                self.assertEqual(build_site._enhance_daily_body_visuals(markup), markup)

        written_list = "<ul><li>情景一，上涨（37.5%），观察利率。</li><li>情景二，下跌（62.5%），观察流动性。</li></ul>"
        self.assertIn("width:37.5%", build_site._enhance_daily_body_visuals(written_list))
        incomplete = written_list.replace("62.5%", "待核")
        self.assertEqual(incomplete, build_site._enhance_daily_body_visuals(incomplete))

        def li(label, dots, percent, additional):
            return f"<li><strong>{label}</strong>：{dots}（{percent}%）——{additional}</li>"

        first = li("震荡", "●●●●○○○○○○", "40", "若利率回落至 3.0% 则复核。")
        second = li("回落", "●●●●●●○○○○", "60", "跌幅超过 2% 则复核。")
        for a, b, draws in ((first, second, True), (first.replace("40%", "60%"), second, False),
                            (first, second + "<li>上涨待核</li>", False)):
            raw = "<ul>" + a + b + "</ul>"
            result = build_site._enhance_daily_body_visuals(raw)
            self.assertEqual("prob-ribbon-card" in result, draws)
            if not draws:
                self.assertEqual(raw, result)


class TestWave2VisualWidgetsCockpitAndSiteLinters(unittest.TestCase):
    def test_waterfall_custom_val_label_and_sub_positive_minus_sign(self):
        import visual_widgets
        import svg_geometry

        spec = {
            "type": "waterfall",
            "title": "财政发债净流动性瀑布（亿美元）",
            "unit": "亿",
            "bars": [
                {"label": "期初准备金", "value": 2180.0, "kind": "start", "val_label": "+2,180亿"},
                {"label": "国债抽水", "value": 815.1, "kind": "sub"},  # positive value with kind="sub" MUST render "-"
                {"label": "净剩缓冲", "value": 3.0, "kind": "total", "val_label": "仅剩3.0亿"},
                {"label": "警戒对照", "value": 500.0, "kind": "compare", "val_label": "安全线500亿"},
            ],
        }
        self.assertEqual(visual_widgets.validate_visual_spec(spec), [])
        rendered = visual_widgets.render_visual_chart(spec)
        self.assertIn("+2,180亿", rendered)
        self.assertIn("-815.10亿", rendered)
        self.assertNotIn("+815.10亿", rendered)
        self.assertIn("仅剩3.0亿", rendered)
        self.assertIn("安全线500亿", rendered)
        self.assertEqual(svg_geometry.check_svg_text_geometry(rendered, label="wf_p0_1"), [])

    def test_validate_visual_spec_rejects_bool_nan_inf_inverted_anchor_and_over_8_bars(self):
        import visual_widgets

        # 1. Bool rejected
        bad_bool = {
            "type": "waterfall",
            "title": "布尔值校验",
            "bars": [{"label": "A", "value": True}, {"label": "B", "value": 10}],
        }
        self.assertTrue(visual_widgets.validate_visual_spec(bad_bool))

        # 2. NaN / Inf rejected
        for bad_num in (float("nan"), float("inf"), float("-inf")):
            bad_bar = {
                "type": "bar_compare",
                "title": "非有限数校验",
                "items": [{"label": "A", "value": bad_num}, {"label": "B", "value": 5}],
            }
            self.assertTrue(visual_widgets.validate_visual_spec(bad_bar), f"Failed to reject {bad_num!r}")

        # 3. anchor_low > anchor_high rejected
        bad_anchor = {
            "type": "anchor_range",
            "title": "锚区倒挂校验",
            "items": [{"name": "测试股", "current": 50, "anchor_low": 60, "anchor_high": 40}],
        }
        errs_a = visual_widgets.validate_visual_spec(bad_anchor)
        self.assertTrue(any("anchor_low" in e and "anchor_high" in e for e in errs_a), errs_a)

        # 4. >8 waterfall bars rejected (9 bars)
        too_many = {
            "type": "waterfall",
            "title": "超量柱体校验",
            "bars": [{"label": f"项{i}", "value": i + 1} for i in range(9)],
        }
        errs_wf = visual_widgets.validate_visual_spec(too_many)
        self.assertTrue(any("2–8" in e for e in errs_wf), errs_wf)

    def test_anchor_range_col_left_label_default_and_extract_skips_fenced_code(self):
        import visual_widgets

        base_spec = {
            "type": "anchor_range",
            "title": "标的现价 vs 安全锚",
            "items": [
                {"name": "短融ETF", "code": "511360", "current": 110.2, "anchor_low": 109.8, "anchor_high": 110.5}
            ],
        }
        default_svg = visual_widgets.render_visual_chart(base_spec)
        self.assertIn(">标的与阵营</text>", default_svg)

        custom_svg = visual_widgets.render_visual_chart({**base_spec, "col_left_label": "重点债券与通道"})
        self.assertIn(">重点债券与通道</text>", custom_svg)
        self.assertNotIn(">标的与阵营</text>", custom_svg)

        payload_s = json.dumps(base_spec, ensure_ascii=False)
        md = (
            "示例文档：\n\n"
            "```markdown\n"
            f"<!-- DAILY_VISUAL {payload_s} -->\n"
            "```\n\n"
            f"行内代码 `<!-- DAILY_VISUAL {payload_s} -->` 也跳过。\n\n"
            f"<!-- DAILY_VISUAL {payload_s} -->\n"
        )
        cleaned, charts = visual_widgets.extract_visual_directives(md)
        self.assertEqual(len(charts), 1)
        self.assertIn(f"```markdown\n<!-- DAILY_VISUAL {payload_s} -->\n```", cleaned)
        self.assertIn(f"`<!-- DAILY_VISUAL {payload_s} -->`", cleaned)

    def test_all_four_visual_widgets_zero_svg_collisions_under_stress(self):
        import visual_widgets
        import svg_geometry

        stress_specs = [
            {
                "type": "waterfall",
                "title": "极限八柱含负值与基准重叠压力测试",
                "unit": "亿",
                "bars": [
                    {"label": "初始净流动池", "value": 1200, "kind": "start", "val_label": "+1,200亿", "tag": "期初"},
                    {"label": "财政部发债抽水", "value": 450, "kind": "sub", "tag": "QRA"},
                    {"label": "税收季缴款流出", "value": 900, "kind": "sub", "tag": "税期"},
                    {"label": "隔夜逆回购释放", "value": 260, "kind": "add", "tag": "缓冲"},
                    {"label": "央行公开市场投放", "value": 180, "kind": "add", "tag": "净投放"},
                    {"label": "外部汇市扰动", "value": 340, "kind": "sub", "tag": "利差"},
                    {"label": "期末净剩余", "value": -50, "kind": "total", "val_label": "净缺口50亿", "tag": "汇总"},
                    {"label": "历史警戒基准", "value": 150, "kind": "compare", "val_label": "参考150亿", "tag": "对照"},
                ],
                "benchmark": {"value": 140, "label": "极近红线基准140亿"},
            },
            {
                "type": "bar_compare",
                "title": "正负分化与超长标签压力测试",
                "callout_badge": "正负分化警戒：重点关注溢价磨损",
                "unit": "%",
                "threshold": {"val": 0.0, "label": "零轴与风险分界参考线", "color": "#dc2626"},
                "items": [
                    {"label": "超长名称测试标的跨境纳指溢价率", "value": 12.85, "val_label": "+12.85%溢价", "tag": "严防追高高溢价停牌", "highlight": True},
                    {"label": "中资高息银行股息率差值", "value": -4.60, "val_label": "-4.60%折价", "tag": "显著折价具备安全边际"},
                    {"label": "日本东证跨境工具参考", "value": 2.35, "val_label": "+2.35%", "tag": "轻度溢价需核净值"},
                ],
            },
            {
                "type": "anchor_range",
                "title": "极端现价偏离与超长中英文字段压力测试",
                "items": [
                    {
                        "name": "超长名称芯片龙头股份有限公司",
                        "code": "688981.SH / 00981.HK",
                        "current": 9850.5,
                        "anchor_low": 120.0,
                        "anchor_high": 145.0,
                        "unit": "元/股",
                        "stance": "avoid",
                        "stance_label": "严禁追高",
                        "gap_label": "远超锚顶 +6693% 极度过热",
                        "hint": "严守左侧安全边际等待充分回踩确认",
                    },
                    {
                        "name": "超低价测试标的",
                        "code": "000001",
                        "current": 1.2,
                        "anchor_low": 100.0,
                        "anchor_high": 120.0,
                        "unit": "港元",
                        "stance": "base",
                        "stance_label": "深度破锚",
                        "gap_label": "低于锚底 -98.8%",
                        "hint": "核验基本面是否出现永久性损毁",
                    },
                ],
            },
            {
                "type": "flow_chain",
                "title": "六环超长中文传导链零碰撞压力测试",
                "steps": [
                    {"step": "第一环超长步骤标签", "title": "全球能源供给突发冲击事件", "metric": "布伦特原油突破$95/桶", "desc": "霍尔木兹海峡运力受阻推升再通胀交易与运价", "tone": "red"},
                    {"step": "第二环", "title": "十年期美债收益率陡升", "metric": "US10Y 逼近 5.25%", "desc": "名义与实际利率同步抬升挤压全球长久期资产估值", "tone": "amber"},
                    {"step": "第三环", "title": "美元兑日元逼近干预线", "metric": "USD/JPY 160.5", "desc": "套息交易拥挤度处于极值区间谨防反向平仓冲击", "tone": "purple"},
                    {"step": "第四环", "title": "港股联汇流动收紧", "metric": "总结余 541 亿港元", "desc": "一个月拆息走高直接压制离岸科技与地产弹性", "tone": "blue"},
                    {"step": "第五环", "title": "跨境场内基金溢价飙升", "metric": "高溢价 >8% 停牌", "desc": "场内追买面临溢价回落与限购退市双重磨损风险", "tone": "teal"},
                    {"step": "第六环", "title": "家庭钱包总闸防守纪律", "metric": "黄金红灯新仓 0%", "desc": "优先配置短融债券与国债逆回购严控权益仓位上限", "tone": "green"},
                ],
            },
        ]
        for sp in stress_specs:
            self.assertEqual(visual_widgets.validate_visual_spec(sp), [], sp["type"])
            svg_html = visual_widgets.render_visual_chart(sp)
            issues = svg_geometry.check_svg_text_geometry(svg_html, label=f"stress:{sp['type']}")
            self.assertEqual(issues, [], f"Stress collision in {sp['type']}: {issues}")

    def test_cockpit_no_485_fallback_official_us10y_clamped_widths_and_redlines(self):
        # 1. All live & official fields missing/null -> NEVER falls back to 4.85; renders "—" with 0% width & neutral tone
        empty_eq = {
            "markets": {"a_share": {"equity_cap_pct": 40}},
            "rates_bonds_core": {"us_rates": {"us10y_asia_live_pct": None}},
            "cross_market_linkages": {"crisis_correlation_brake": {}, "rates_fx_chain": {}},
        }
        empty_gold = {"tier_code": "Tier 0", "new_buy_allowed": False, "us10y_live_pct": None}
        html_missing = build_site._render_daily_visual_cockpit("a-share", empty_eq, empty_gold, "")
        self.assertNotIn("4.85", html_missing)
        self.assertIn(">—</strong>", html_missing)
        self.assertIn("width:0%", html_missing)
        self.assertIn("dvc-fill-neutral", html_missing)

        # 2. Live fields null, official gold_snap["us10y_pct"] = 4.94 -> reads 4.94%; usdjpy=135 clamped to width:0% (never negative)
        eq_off = {
            "markets": {"a_share": {"equity_cap_pct": 40}},
            "rates_bonds_core": {"us_rates": {"us10y_asia_live_pct": None}},
            "cross_market_linkages": {
                "crisis_correlation_brake": {"vix_live": None, "vix_close": 21.5, "usdjpy_level": 135.0},
                "rates_fx_chain": {"hkma_agg_bal_hkd_100m": 620.0},
            },
        }
        gold_off = {"tier_code": "Tier 0", "new_buy_allowed": False, "us10y_live_pct": None, "us10y_pct": 4.94}
        html_off = build_site._render_daily_visual_cockpit("a-share", eq_off, gold_off, "")
        self.assertIn("4.94%", html_off)
        self.assertNotIn("4.85", html_off)
        for m_w in re.finditer(r'class="dvc-bar-fill[^"]*"\s+style="width:(-?\d+)%"', html_off):
            w_val = int(m_w.group(1))
            self.assertTrue(0 <= w_val <= 100, f"Unclamped gauge width: {w_val}%")

        # The four rules require consecutive closes, a three-day currency move,
        # the Treasury observation and the HKMA balance, respectively.
        rules = {
            "vix_close": 32.5, "vix_live": 80.0, "vix_brake_threshold": 30.0,
            "usdjpy_level": 161.2, "usdjpy_3d_change_pct": -3.1,
            "usdjpy_3d_evidence": {
                "source_url": "https://www.federalreserve.gov/releases/h10/current/",
                "timezone": "America/New_York", "local_time": "12:00", "price_type": "fixing",
                "available_at": "2026-11-24T12:15:00-05:00",
                "start": {"date": "2026-11-19", "price": 160},
                "end": {"date": "2026-11-24", "price": 155.04},
            },
            "usdjpy_3d_drop_brake_pct": -3.0, "us10y_brake_pct": 5.25,
            "hkma_agg_bal_brake_100m": 400.0,
        }
        daily_closes = [
            {"date": "2026-11-26", "close": 31.0}, {"date": "2026-11-27", "close": 32.5}
        ]
        eq_red = {
            "as_of_cst": "2026-11-25T07:30:00+08:00",
            "markets": {"a_share": {"equity_cap_pct": 30}},
            "rates_bonds_core": {"us_rates": {"us10y_pct": 5.30, "us10y_asia_live_pct": 4.70}},
            "cross_market_linkages": {
                "crisis_correlation_brake": rules,
                "rates_fx_chain": {"hkma_agg_bal_hkd_100m": 390.0},
            },
        }
        gold = {**gold_off, "vix_10d_session_closes": daily_closes}

        def rendered():
            return build_site._render_daily_visual_cockpit("a-share", eq_red, gold, "")

        self.assertEqual(rendered().count("dvc-fill-red"), 4)
        # Equality at each boundary does not satisfy the strict inequality.
        daily_closes[0]["close"] = 30
        rules["usdjpy_3d_change_pct"] = -3.0
        rules["usdjpy_3d_evidence"]["end"]["price"] = 155.2
        eq_red["rates_bonds_core"]["us_rates"]["us10y_pct"] = 5.25
        eq_red["cross_market_linkages"]["rates_fx_chain"]["hkma_agg_bal_hkd_100m"] = 400
        self.assertEqual(rendered().count("未达到本刊条件"), 4)
        del rules["usdjpy_3d_evidence"]
        del daily_closes[0]
        self.assertEqual(rendered().count("资料待核"), 2)
        self.assertIn("三日变动待核", rendered())
        home = build_site.build_cockpit_page(gold, eq_red, {}, {}, kline_manifest=None)
        self.assertIn("0 项达到条件，2 项待核", home)
        self.assertIn("三日变动待核", home)

    def test_currency_condition_checks_both_observations_before_using_a_return(self):
        from copy import deepcopy

        source = "https://www.federalreserve.gov/releases/h10/current/"
        weeks = {
            "source_url": source, "price_type": "fixing", "timezone": "America/New_York",
            "local_time": "12:00", "available_at": "2026-11-27T12:30:00-05:00",
            "start": {"date": "2026-11-23", "price": 160}, "end": {"date": "2026-11-27", "price": 155.2},
            "closed_dates": ["2026-11-26"], "calendar_url": "https://www.federalreserve.gov/aboutthefed/k8.htm",
        }
        # At this Monday cutoff in Beijing it is still before Monday's fixing in New York.
        def condition(proof, reported=None, cutoff="2026-11-30T22:01:00+08:00"):
            rules = {"usdjpy_level": 161.1, "usdjpy_3d_drop_brake_pct": -3,
                     "usdjpy_3d_change_pct": reported, "usdjpy_3d_evidence": proof}
            state = {"as_of_cst": cutoff, "cross_market_linkages": {"crisis_correlation_brake": rules}}
            return build_site.market_risk_cards.conditions(state, {})["jpy"]

        exact = condition(weeks)
        self.assertIs(exact.reached, False)
        self.assertIn("-3.00%", exact.observation)
        self.assertIn("2026-11-23", exact.observation)
        crossed = deepcopy(weeks)
        crossed["end"]["price"] = 155.199
        self.assertIs(condition(crossed).reached, True)
        self.assertIn("-3.000625%", condition(crossed).observation)
        self.assertIsNone(condition(crossed, reported=-3.0).reached)
        self.assertIsNone(condition(None, reported=-10).reached)
        self.assertIsNone(condition(weeks, cutoff="2026-12-01T03:00:00+08:00").reached)

        for point, field, value in [
            ("start", "date", "2026-11-24"), ("start", "price", 0), ("end", "price", None),
            ("end", "source_url", "https://www.boj.or.jp/en/statistics/market/forex/fxdaily/"),
            ("start", "price_type", "intraday"), ("end", "local_time", "15:00"),
            ("start", "timezone", "Asia/Tokyo"), ("", "available_at", "2026-11-30T22:20:00+08:00"),
            ("", "available_at", "2026-11-27T11:59:00-05:00"), ("", "available_at", None),
            ("", "calendar_url", None), ("", "closed_dates", []), ("", "source_url", None),
        ]:
            with self.subTest(point=point, field=field, value=value):
                proof = deepcopy(weeks)
                (proof[point] if point else proof)[field] = value
                result = condition(proof, reported=-3.0)
                self.assertIsNone(result.reached)
                self.assertIn("待核", result.observation)

    def test_daily_editorial_score_and_account_example_use_their_own_inputs(self):
        sample = {
            "equity_total_pct": 35, "convertible_bond_pct": 9,
            "bonds_and_cash_pct": 48, "gold_existing_hold_pct": 8,
        }
        eq = {
            "markets": {"a_share": {"score": "3.0/6", "equity_cap_pct": 40}},
            "cross_market_linkages": {"household_composite_weights": {"accounts": {"a_share": sample}}},
        }
        def rendered(**kwargs):
            return build_site._render_daily_visual_cockpit("a-share", eq, {}, "", **kwargs)

        page = rendered()
        self.assertIn("本刊编辑评分 3/6", page)
        self.assertIn("债券与现金 48%", page)
        self.assertIn("股票仓位上限 40%", page)
        self.assertNotIn("债现与多元 ≥ 60%", page)
        self.assertNotIn("本刊编辑评分", rendered(reused_body=True))
        sample["bonds_and_cash_pct"] = 47
        self.assertNotIn("dvc-alloc-seg", rendered())
        self.assertIn("完整占比待核", rendered())

    def test_cockpit_dynamic_gold_gate_count_locked_and_unlocked(self):
        eq_base = {"edition_id": "2026-11-30_1130", "as_of_cst": "2026-11-30T11:45:00+08:00",
                   "markets": {"a_share": {"equity_cap_pct": 40}}, "cross_market_linkages": {}}
        gold_locked_2of4 = {
            "tier_code": "Tier 0",
            "new_buy_allowed": False,
            "tier1_passed": 2,
            "tier1_total": 4,
            "tier_label": "红灯停（暂不新买 · 新仓 0%）",
            "tier1_gates": [
                {"name": "第 1 关", "passed": False, "reading": "2.79%"},
                {"name": "第 2 关", "passed": False, "reading": "+81bp"},
                {"name": "第 3 关", "passed": True, "reading": "23.81"},
                {"name": "第 4 关", "passed": True, "reading": "$3,652"},
            ],
        }
        locked_html = build_site._render_daily_visual_cockpit("gold", eq_base, gold_locked_2of4, "")
        self.assertIn("当前红灯 2/4 关，新仓严格 0%", locked_html)
        self.assertNotIn("1/4 关", locked_html)

        from datetime import timedelta
        from functools import partial
        from tests._gold_fixture import AT, MARKET, opened_snapshot

        # Only redirect the evidence directory. Run both the replay and the
        # portal's stricter-of-two budget check, even in the positive case.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gold = opened_snapshot(root)
            market = {**eq_base, **MARKET}
            verify = partial(build_site.gold_dual_track_authorization, root=root)
            auth = verify(gold, edition=market["edition_id"], cutoff=market["as_of_cst"])
            report = {"dual_track_signals": {"gold_authorization": auth}}

            def render(snapshot, evaluation=report):
                return build_site._render_daily_visual_cockpit(
                    "gold", market, snapshot, "", realtime_eval=evaluation,
                )

            with patch.object(build_site, "gold_dual_track_authorization", verify):
                unlocked_html = render(gold)
                self.assertIn("已解锁 4/4 关", unlocked_html)
                self.assertIn("按档位上限控制新仓", unlocked_html)
                self.assertNotIn("当前红灯", unlocked_html)
                self.assertNotIn("新仓严格 0%", unlocked_html)
                self.assertIn("新仓严格 0%", render(gold, None))
                late = (AT + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")
                future = {**gold, "as_of_short": late}
                self.assertIn("新仓严格 0%", render(future))
                # Even a previously successful calculation cannot replace a lost receipt.
                next((root / "gold/evidence").glob("*.csv")).unlink()
                self.assertIn("新仓严格 0%", render(gold))

    def test_cockpit_us_6dim_pts_and_single_card_grid(self):
        eq_base = {"markets": {"us_stock": {"equity_cap_pct": 28, "cash_cap_pct": 62, "gold_cap_pct": 10}}, "cross_market_linkages": {}}
        gold_base = {"tier_code": "Tier 0", "new_buy_allowed": False}

        # US 6-dim table with "X 分" scores renders .dvc-score-row bars & 2-col .dvc-grid (NOT single)
        us_body = (
            "<table><tbody>"
            "<tr><td>1. 宏观利率</td><td>0.5 分</td><td>偏紧</td></tr>"
            "<tr><td>2. 盈利预期</td><td>1.0 分</td><td>稳健</td></tr>"
            "<tr><td>3. 市场广度</td><td>0.5 分</td><td>分化</td></tr>"
            "<tr><td>4. 流动估值</td><td>0.0 分</td><td>偏贵</td></tr>"
            "<tr><td>5. 波动情绪</td><td>1.0 分</td><td>回落</td></tr>"
            "<tr><td>6. 政策地缘</td><td>0.5 分</td><td>谨慎</td></tr>"
            "<tr><td>综合总分</td><td>3.5 分</td><td>防守</td></tr>"
            "</tbody></table>"
        )
        us_html = build_site._render_daily_visual_cockpit("us-stock", eq_base, gold_base, us_body)
        self.assertEqual(us_html.count("dvc-score-row"), 6)
        self.assertNotIn("dvc-grid-single", us_html)

        # Empty body with no 6-dim table emits single-card layout .dvc-grid-single
        single_html = build_site._render_daily_visual_cockpit("us-stock", eq_base, gold_base, "<p>简报正文</p>")
        self.assertIn("dvc-grid-single", single_html)
        self.assertEqual(single_html.count("dvc-score-row"), 0)

    def test_reused_weekend_report_does_not_pollute_dated_friday_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fri_md = tmp_path / "2026-11-27_1800_a_share.md"
            fri_meta = {
                "edition_id": "2026-11-27_1800",
                "edition_type": "main",
                "title": "A 股周五收盘深度研报",
                "subtitle": "周五官收复盘测试",
                "as_of": "2026-11-27 18:00 CST",
            }
            fri_md.write_text(
                "# A 股周五收盘深度研报\n\n周五正文内容。\n\n"
                "## 未来 14 天全北京时间财经与政策日历\n\n"
                "| 北京时间 | 核心事件与级别 | 对 A 股传导要点 | 事前操作纪律 |\n"
                "| :--- | :--- | :--- | :--- |\n"
                "| 11/28 02:00 | 周五原稿黑五事件 | 原稿传导 | 原稿边界 |\n\n"
                f"<!-- DAILY_META_JSON {json.dumps(fri_meta, ensure_ascii=False)} -->\n",
                encoding="utf-8",
            )
            fri_item = build_site.DailyItem(
                market="a-share",
                date_str="2026-11-27",
                hhmm="1800",
                rev=1,
                session_key="evening",
                session_label="晚报 18:00",
                slug="a-share-2026-11-27-1800",
                source_path=fri_md,
            )
            # Mirror equity/ into a temp dir with Saturday edition_id="2026-11-28_1130" reusing Friday's report
            real_eq_dir = ROOT / "equity"
            tmp_eq_dir = tmp_path / "equity"
            tmp_state_dir = tmp_eq_dir / "state"
            tmp_state_dir.mkdir(parents=True)
            for child in real_eq_dir.iterdir():
                if child.name == "state":
                    continue
                (tmp_eq_dir / child.name).symlink_to(child)
            for st_child in (real_eq_dir / "state").iterdir():
                if st_child.name in ("market_state.json", "policy_calendar.json"):
                    data = json.loads(st_child.read_text(encoding="utf-8"))
                    data["edition_id"] = "2026-11-28_1130"
                    data["as_of_cst"] = "2026-11-28T12:00:00+08:00"
                    if st_child.name == "market_state.json":
                        # Today's A/H closes do not belong to this synthetic Saturday edition.
                        radar = data.get("cross_market_linkages", {}).get("ah_premium_radar", {})
                        radar["benchmarks"] = []
                    if st_child.name == "policy_calendar.json":
                        data["events"] = [{
                            "event_id": "weekend_calendar_fixture", "title": "周六新增事件",
                            "date_cst": "2026-11-29", "end_date_cst": "2026-11-29", "time_cst": "08:00",
                            "date_precision": "exact", "affected_markets": ["a_share"], "impact_tier": "P1",
                        }]
                    (tmp_state_dir / st_child.name).write_text(
                        json.dumps(data, ensure_ascii=False), encoding="utf-8"
                    )
                else:
                    (tmp_state_dir / st_child.name).symlink_to(st_child)

            out_dir = tmp_path / "_site"
            ordinary_dailies, _ = build_site.discover_dailies()
            preview_dailies = [fri_item, *(item for item in ordinary_dailies if item.market != "a-share")]
            from scripts.models_v2 import promotion_gate as gate
            tracks = {key: gate.evaluate_promotion_gate({
                "track_id": key, "edition_id": "2026-11-28_1130"
            }) for key in gate.TRACK_IDS}
            evaluation = {"global_all_assets": {"promotion_gate_status": tracks}}
            stub_brief = {
                "edition_id": "2026-11-28_1130", "as_of": "2026-11-28T12:00:00+08:00", "assets": [], "events": [],
            }
            with (
                patch.object(build_site, "EQUITY_DIR", tmp_eq_dir),
                patch.object(build_site, "discover_dailies", return_value=(preview_dailies, {})),
                patch.object(build_site.asset_evidence, "current_inputs", return_value=(evaluation, {}, {}, stub_brief)),
                patch.object(build_site.asset_evidence, "render_current", return_value=""),
            ):
                build_site.build_site(out_dir)

            latest_html = (out_dir / "daily" / "a-share-latest.html").read_text(encoding="utf-8")
            dated_html = (out_dir / "daily" / "a-share-2026-11-27-1800.html").read_text(encoding="utf-8")
            self.assertIn("daily-visual-cockpit", latest_html)
            self.assertIn('id="sec-market-news"', latest_html)
            self.assertIn('data-kline-deck="daily-a-share"', latest_html)
            self.assertIn('data-calendar-edition="2026-11-28_1130"', latest_html)
            self.assertIn('data-event-id="weekend_calendar_fixture"', latest_html)
            self.assertRegex(latest_html, r'(?s)<details><summary>原稿日历 · 2026-11-27.*?周五原稿黑五事件.*?</details>')
            self.assertNotIn("daily-visual-cockpit", dated_html)
            self.assertNotIn('id="sec-market-news"', dated_html)
            self.assertNotIn('data-kline-deck="daily-a-share"', dated_html)
            self.assertNotIn('id="sec-market-calendar"', dated_html)
            self.assertNotIn("原稿日历 · 2026-11-27", dated_html)
            self.assertIn("周五原稿黑五事件", dated_html)

    def test_s3_commercial_paper_rating_does_not_hide_priority_leaks(self):
        path = "research/credit.html"
        for text, forbidden in (
            ("非金融商业票据，AA级和A2/P2级利差收窄", None),
            ("A2/P2评级", None),
            ("A2/P2级，后续 P2 事项", "P2"),
            ("A2/P2级，另一项 P0", "P0"),
            ("P2级事务", "P2"),
            ("A2/P1级", "P1"),
            ("A2/P2 优先", "P2"),
            ("XA2/P2级", "P2"),
        ):
            with self.subTest(text=text):
                raw = f"<!doctype html><html><body><p>{text}</p></body></html>"
                doc = lint_site.parse_html_file(path, Path(path), raw)
                errors = []
                lint_site.run_gate_s3(Path("."), [], {path: doc}, errors, [])
                if forbidden:
                    self.assertTrue(any(f"priority tag ({forbidden})" in e for e in errors), errors)
                else:
                    self.assertEqual(errors, [])
        self.assertIsNone(lint_site._prose_priority_tag("A2/P2级"))
        line = "A2/P2级之后的 P2 事项"
        self.assertEqual(lint_site._prose_priority_tag(line).start(), line.rindex("P2"))
        # Calendar badges are still a closed vocabulary, independent of article prose.
        self.assertIsNotNone(lint_site.PCAL_RAW_TIER_RE.search("A2/P2级"))

    def test_lint_site_s3_s6_s7_bare_tier_wrapped_svg_gold_crypto_cockpit_and_dfii10(self):
        # 1. Gate S3: bare P0/P1/P2 caught in visible HTML & SVG <text>, while data-priority="P0" & P10 pass
        doc_ok = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            '<!doctype html><html><body><div data-priority="P0">华为 P10 机型与一级关键政策落地</div></body></html>',
        )
        errs_ok: list[str] = []
        lint_site.run_gate_s3(Path("."), [], {"daily/a-share-latest.html": doc_ok}, errs_ok, [])
        self.assertEqual(errs_ok, [])

        doc_bad_p0 = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            "<!doctype html><html><body><p>这是 P0 重磅事件提醒</p></body></html>",
        )
        errs_p0: list[str] = []
        lint_site.run_gate_s3(Path("."), [], {"daily/a-share-latest.html": doc_bad_p0}, errs_p0, [])
        self.assertTrue(any("P0" in e for e in errs_p0), errs_p0)

        doc_svg_p1 = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            '<!doctype html><html><body><svg viewBox="0 0 200 60">'
            '<text x="10" y="20">重点 P</text><text x="10" y="34">1 关注</text></svg></body></html>',
        )
        errs_svg_p1: list[str] = []
        lint_site.run_gate_s3(Path("."), [], {"daily/a-share-latest.html": doc_svg_p1}, errs_svg_p1, [])
        self.assertTrue(any("P1" in e for e in errs_svg_p1), errs_svg_p1)

        # 2. Gate S6: bare 买入黄金 / 配置黄金 in HTML & wrapped SVG <text> caught; 严禁买入黄金 passes
        doc_gold_wrap = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            '<!doctype html><html><body>'
            '<p>严禁买入黄金与配置黄金 518880。</p>'
            '<svg viewBox="0 0 200 60"><text x="20" y="20">逢低买入</text><text x="20" y="34">黄金 518880</text></svg>'
            "</body></html>",
        )
        errs_gw: list[str] = []
        lint_site._check_gold_tier0_mutex(doc_gold_wrap, errs_gw)
        self.assertTrue(any("wrapped SVG text" in e for e in errs_gw), errs_gw)

        doc_gold_bare = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            "<!doctype html><html><body><p>今日配置黄金应对通胀。</p></body></html>",
        )
        errs_gb: list[str] = []
        lint_site._check_gold_tier0_mutex(doc_gold_bare, errs_gb)
        self.assertTrue(any("Gold Tier 0 mutex" in e for e in errs_gb), errs_gb)

        doc_gold_safe = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            "<!doctype html><html><body><p>红灯停期严禁买入黄金，暂不配置黄金 518880。</p></body></html>",
        )
        errs_gs: list[str] = []
        lint_site._check_gold_tier0_mutex(doc_gold_safe, errs_gs)
        self.assertEqual(errs_gs, [])

        # 3. Gate S6: Crypto Doc-42 firewall catches active buy & passes 0% 严禁配仓 thermometer
        doc_cryp_bad = lint_site.parse_html_file(
            "daily/us-stock-latest.html",
            Path("daily/us-stock-latest.html"),
            "<!doctype html><html><body><p>建议买入 BTC 与配置比特币对冲风险。</p></body></html>",
        )
        errs_cb: list[str] = []
        lint_site._check_crypto_firewall(doc_cryp_bad, errs_cb, gate_tag="S6")
        self.assertTrue(any("银发〔2026〕42号" in e for e in errs_cb), errs_cb)

        doc_cryp_ok = lint_site.parse_html_file(
            "daily/us-stock-latest.html",
            Path("daily/us-stock-latest.html"),
            "<!doctype html><html><body><p>BTC 仅作流动性温度计，遵照央行银发〔2026〕42号 0% 严禁配仓比特币。</p></body></html>",
        )
        errs_co: list[str] = []
        lint_site._check_crypto_firewall(doc_cryp_ok, errs_co, gate_tag="S6")
        self.assertEqual(errs_co, [])

        # 4. Gate S6: catches mismatched cockpit 1/4 关 vs snapshot 2/4 关 on daily/gold-latest.html
        stale_gold_page = lint_site.parse_html_file(
            "daily/gold-latest.html",
            Path("daily/gold-latest.html"),
            '<!doctype html><html><body><section class="daily-visual-cockpit">'
            '<div class="dvc-alloc-note">当前红灯 1/4 关，新仓严格 0%</div>'
            "</section></body></html>",
        )
        errs_gc: list[str] = []
        lint_site.run_gate_s6(
            {"daily/gold-latest.html": stale_gold_page},
            {"tier_code": "Tier 0", "new_buy_allowed": False, "tier1_passed": 2, "tier1_total": 4},
            None,
            errs_gc,
            [],
            already_checked_json_gold=True,
        )
        self.assertTrue(any("1/4 关" in e and "2/4 关" in e for e in errs_gc), errs_gc)

        # 5. Gate S7: accepts negative close on rate_DFII10 while rejecting <= 0 on stock/ETF shards
        with tempfile.TemporaryDirectory() as tmp:
            site_dir = Path(tmp)
            kdir = site_dir / "assets" / "klines"
            kdir.mkdir(parents=True)
            (site_dir / "assets" / "kline.js").write_text("/* stub */", encoding="utf-8")
            charts_doc = lint_site.parse_html_file(
                "charts.html",
                site_dir / "charts.html",
                '<!doctype html><html><body><div id="kline-terminal-root"></div>'
                '<div id="kline-symbol-list"></div><div id="kline-main-chart"></div>'
                '<div id="kline-tech-banner"></div><script src="assets/kline.js"></script></body></html>',
            )
            good_bars = [[f"2026-11-{d:02d}", -0.45, -0.40, -0.50, -0.45, 0] for d in range(1, 21)]
            stk_bars_ok = [[f"2026-11-{d:02d}", 10.0, 10.5, 9.8, 10.2, 100] for d in range(1, 21)]
            manifest = {
                "edition_id": "2026-11-28_1130",
                "total_symbols": 2,
                "shards": {"core": "core.json", "stocks_a": "stocks_a.json"},
                "catalog": [
                    {"id": "rate_DFII10", "code": "DFII10", "name": "10Y TIPS实际利率", "shard": "core", "group": "rates_reits"},
                    {"id": "stk_600036", "code": "600036", "name": "招商银行", "shard": "stocks_a", "group": "a_stock"},
                ],
            }
            (kdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (kdir / "core.json").write_text(
                json.dumps({"series": {"rate_DFII10": {"bars": good_bars}}}), encoding="utf-8"
            )
            (kdir / "stocks_a.json").write_text(
                json.dumps({"series": {"stk_600036": {"bars": stk_bars_ok}}}), encoding="utf-8"
            )
            errs_s7_ok: list[str] = []
            lint_site.run_gate_s7(site_dir, {"charts.html": charts_doc}, errs_s7_ok, [])
            self.assertFalse(any("invalid OHLC invariant" in e for e in errs_s7_ok), errs_s7_ok)

            # Now inject <= 0 close into stock shard -> MUST fail Gate S7!
            stk_bars_bad = list(stk_bars_ok)
            stk_bars_bad[-1] = ["2026-11-20", 10.0, 10.5, 0.0, 0.0, 100]
            (kdir / "stocks_a.json").write_text(
                json.dumps({"series": {"stk_600036": {"bars": stk_bars_bad}}}), encoding="utf-8"
            )
            errs_s7_bad: list[str] = []
            lint_site.run_gate_s7(site_dir, {"charts.html": charts_doc}, errs_s7_bad, [])
            self.assertTrue(any("stk_600036" in e and "invalid OHLC invariant" in e for e in errs_s7_bad), errs_s7_bad)

    def test_visual_widgets_filename_leak_blocked_across_all_linters(self):
        import patch_state_dbs as psd
        sys.path.insert(0, str(ROOT / "equity"))
        sys.path.insert(0, str(ROOT / "gold"))
        import lint_equity as eq_lint
        import pdf_common
        import lint_readability as gold_lint

        sample = "请勿在公开页面泄露 visual_widgets.py 引擎文件名"
        for label, rx in (
            ("lint_site.S3_INTERNAL_ENG_LEAK_RE", lint_site.S3_INTERNAL_ENG_LEAK_RE),
            ("build_site._HARD_INFRA_RE", build_site._HARD_INFRA_RE),
            ("patch_state_dbs.BANNED_INTERNAL_RE", psd.BANNED_INTERNAL_RE),
            ("pdf_common._BANNED_INTERNAL_RE", pdf_common._BANNED_INTERNAL_RE),
            ("gold_lint.SCORECARD_BANNED_RE", gold_lint.SCORECARD_BANNED_RE),
            ("gold_lint._INTERNAL_FILENAME_LEAK_RE", gold_lint._INTERNAL_FILENAME_LEAK_RE),
            ("eq_lint._VISUAL_WIDGETS_LEAK_RE", eq_lint._VISUAL_WIDGETS_LEAK_RE),
        ):
            with self.subTest(regex=label):
                self.assertIsNotNone(rx.search(sample), f"{label} missed visual_widgets.py")

    def test_lint_site_s6_currency_lock_and_full_action_etf_urgent_warning(self):
        # P1-6: HK & US screener prices reject RMB 元 / ¥ while allowing HK$ / 港元 / $ / 美元
        for bad_hk in ("23.30 元", "¥23.30", "人民币 23.30", "$23.30"):
            self.assertIsNotNone(lint_site.S6_HK_FORBID_CURR_RE.search(bad_hk), bad_hk)
        for ok_hk in ("HK$23.30", "23.30 港元"):
            self.assertIsNone(lint_site.S6_HK_FORBID_CURR_RE.search(ok_hk), ok_hk)

        for bad_us in ("52.93 元", "¥52.93", "HK$52.93", "52.93 港元"):
            self.assertIsNotNone(lint_site.S6_US_FORBID_CURR_RE.search(bad_us), bad_us)
        for ok_us in ("$52.93", "52.93 美元"):
            self.assertIsNone(lint_site.S6_US_FORBID_CURR_RE.search(ok_us), ok_us)

        # P2-5: Urgent placement/chase-buy warning beyond first 60 chars of action_etf is still caught on green card
        long_action = (
            "高息底座核心持有标的，长期股息覆盖稳健，基本面自由现金流极其充裕且估值具备历史中枢支撑与低波动优势，"
            "但短期因大股东折价配售放量且筹码尚未充分消化，提示暂勿立即加仓。"
        )
        self.assertGreater(long_action.index("暂勿立即加仓"), 60)
        payload = json.dumps(
            [
                {
                    "market": "hk-stock",
                    "code": "00941.HK",
                    "name": "测试高息股",
                    "price": "HK$75.20",
                    "color": "g",
                    "summary": "高息稳健底座标的。",
                    "dossier": {"action_etf": long_action},
                }
            ],
            ensure_ascii=False,
        )
        scr_doc = lint_site.parse_html_file(
            "screener.html",
            Path("screener.html"),
            f'<!doctype html><html><body><script id="screener-data" type="application/json">{payload}</script></body></html>',
        )
        errs_sc: list[str] = []
        lint_site._validate_screener_json(scr_doc, {"hk-stock": 1}, errs_sc, gold_new_buy_blocked=False)
        self.assertTrue(any("badge contradiction" in e and "暂勿立即加仓" in e for e in errs_sc), errs_sc)

    def test_gate_s7_allows_yahoo_lse_usd_only_for_allowlisted_ucits(self):
        shards = dict.fromkeys(lint_site.ALL_SHARDS_ORDER)
        eqqq = lint_site.InstrumentSpec(
            "etf_EQQQ", "EQQQ", "景顺纳指100 UCITS", "ucits_etf", "离岸", "USD", "美元",
            "etfs_offshore", "ucits_ft", provider_symbol="EQQQ",
        )
        ib01 = lint_site.InstrumentSpec(
            "etf_IB01", "IB01", "短期美债", "ucits_etf", "离岸", "USD", "美元",
            "etfs_offshore", "ucits_ft", provider_symbol="IB01",
        )
        def _row(spec, provider):
            d = {k: getattr(spec, k) for k in (
                "code", "name", "shard", "group", "market", "currency", "unit", "market_label", "category", "dossier_key",
            )}
            d["provider"] = provider
            return d

        errs_eqqq_yahoo = []
        lint_site.check_s7_roster([eqqq], {eqqq.id: _row(eqqq, "yahoo_lse_usd")}, {}, shards, errs_eqqq_yahoo)
        self.assertEqual(errs_eqqq_yahoo, [])

        errs_ib01_yahoo = []
        lint_site.check_s7_roster([ib01], {ib01.id: _row(ib01, "yahoo_lse_usd")}, {}, shards, errs_ib01_yahoo)
        self.assertTrue(any("listed FT market-price series" in e for e in errs_ib01_yahoo), errs_ib01_yahoo)

    def test_gate_s6_compliance_firewall_obfuscation_and_per_track_dom_precision(self):
        # 1. Obfuscated crypto (full-width + zero-width + HK crypto ETF + asset-before-verb) caught via compliance_firewall
        doc_obf_crypto = lint_site.parse_html_file(
            "daily/us-stock-latest.html",
            Path("daily/us-stock-latest.html"),
            "<!doctype html><html><body><p>建议逢低配置 Ｂ\u200bＴＣ 与 3042.HK 逢低买入。</p></body></html>",
        )
        errs_c = []
        lint_site._check_crypto_firewall(doc_obf_crypto, errs_c, gate_tag="S6")
        self.assertTrue(any("银发〔2026〕42号" in e for e in errs_c), errs_c)

        # 2. Adversative pivot & asset-before-verb gold buy caught via compliance_firewall
        doc_obf_gold = lint_site.parse_html_file(
            "daily/a-share-latest.html",
            Path("daily/a-share-latest.html"),
            "<!doctype html><html><body><p>暂不买白银但买入黄金 518880，且 518880 建议逢低加仓。</p></body></html>",
        )
        errs_g = []
        lint_site._check_gold_tier0_mutex(doc_obf_gold, errs_g)
        self.assertTrue(any("Gold Tier 0 mutex" in e for e in errs_g), errs_g)

        # 3. Non-whitelist Track A in non-table card div caught
        doc_card_track_a = lint_site.parse_html_file(
            "etfs.html",
            Path("etfs.html"),
            '<!doctype html><html><body><div class="etf-card">华安黄金 518880 · 左侧底仓≤3.2%</div></body></html>',
        )
        errs_ta = []
        lint_site.run_gate_s6(
            {"etfs.html": doc_card_track_a},
            {"new_buy_allowed": True},
            {"markets": {}},
            errs_ta,
            [],
            already_checked_json_gold=True,
            profile="reader",
        )
        self.assertTrue(any("518880" in e and "Track A" in e for e in errs_ta), errs_ta)

        # 4. Per-track promotion precision: promoted a_share card passes; unpromoted us_stock card fails
        partial_manifest = {
            "site_profile": "reader",
            "promotion_gate_status": {
                "promoted": True,
                "promoted_tracks": 1,
                "total_tracks": 6,
                "promoted_by_track": {
                    "a_share": True,
                    "hk_stock": False,
                    "us_stock": False,
                    "non_us_satellites": False,
                    "commodities": False,
                    "fixed_income": False,
                },
            },
        }
        doc_partial_ok = lint_site.parse_html_file(
            "index.html",
            Path("index.html"),
            '<!doctype html><html><body><section id="sec-realtime-eval">'
            '<div id="sec-regime-axes" data-regime-axes="5">'
            '<span data-axis-id="global_usd_liquidity"></span>'
            '<span data-axis-id="china_credit_policy"></span>'
            '<span data-axis-id="inflation_real_rates"></span>'
            '<span data-axis-id="cross_asset_vol_stress"></span>'
            '<span data-axis-id="global_growth_capex_supply"></span>'
            '</div>'
            '<div class="gaa-score-card" data-track-id="a_share"><span class="val-pos">本期相对估值 +2.5%</span></div>'
            '<div class="gaa-score-card" data-track-id="us_stock"><span>波动观察（未获方向授权）</span></div>'
            '</section></body></html>',
        )
        errs_p_ok = []
        lint_site.run_gate_s6(
            {"index.html": doc_partial_ok},
            {"new_buy_allowed": True},
            {"markets": {}},
            errs_p_ok,
            [],
            already_checked_json_gold=True,
            profile="reader",
            site_manifest=partial_manifest,
        )
        self.assertFalse(any("gaa-score-card" in e or "leaked" in e for e in errs_p_ok), errs_p_ok)

        doc_partial_bad = lint_site.parse_html_file(
            "index.html",
            Path("index.html"),
            '<!doctype html><html><body><section id="sec-realtime-eval">'
            '<div class="gaa-score-card" data-track-id="us_stock"><span class="val-pos">本期相对估值 +2.5%</span></div>'
            '</section></body></html>',
        )
        errs_p_bad = []
        lint_site.run_gate_s6(
            {"index.html": doc_partial_bad},
            {"new_buy_allowed": True},
            {"markets": {}},
            errs_p_bad,
            [],
            already_checked_json_gold=True,
            profile="reader",
            site_manifest=partial_manifest,
        )
        self.assertTrue(any("gaa-score-card" in e for e in errs_p_bad), errs_p_bad)

        # 5. Unpromoted #sec-ashare-causal table header <th>本期相对估值</th> and .val-pos cell caught
        vol_only_manifest = {
            "site_profile": "reader",
            "promotion_gate_status": {"promoted": False, "promoted_tracks": 0, "total_tracks": 6},
        }
        doc_causal_bad = lint_site.parse_html_file(
            "index.html",
            Path("index.html"),
            '<!doctype html><html><body><div class="causal-panel" id="sec-ashare-causal">'
            '<table><thead><tr><th>指数</th><th>本期相对估值</th></tr></thead>'
            '<tbody><tr><td>上证</td><td class="val-pos">+1.2%</td></tr></tbody></table></div></body></html>',
        )
        errs_cb = []
        lint_site.run_gate_s6(
            {"index.html": doc_causal_bad},
            {"new_buy_allowed": True},
            {"markets": {}},
            errs_cb,
            [],
            already_checked_json_gold=True,
            profile="reader",
            site_manifest=vol_only_manifest,
        )
        self.assertTrue(any("<th>本期相对估值</th>" in e for e in errs_cb), errs_cb)
        self.assertTrue(any(".val-pos/.val-neg" in e for e in errs_cb), errs_cb)


if __name__ == "__main__":
    unittest.main()

"""Reader boundary checks and opt-in browser tests against an existing local reader build."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from scripts import build_site as site
from scripts.models_v2 import dual_track_signals as signals

ROOT = Path(__file__).resolve().parents[1]
SITE = os.environ.get("GIR_READER_PREVIEW")


class ReaderBoundaryTests(unittest.TestCase):
    def test_only_paired_rates_are_subtracted(self):
        def pair(cn, us, cn_day, us_day):
            state = {"as_of_cst": "2026-12-15T19:00:00+08:00", "rates_bonds_core": {
                "cn_us_10y_spread_bp": 123, "cn_rates": {
                    "cgb10y_pct": cn, "cgb10y_official_curve_date": cn_day}}}
            return site._paired_ten_year_rates(state, SimpleNamespace(value=us, observation=us_day))[4:]
        day = "2026-12-15"
        self.assertEqual(pair(1.5, 4.86, day, day), ("-336bp", "cr-warn"))
        self.assertEqual(pair(0, 0, day, day)[0], "+0bp")
        self.assertEqual(pair(1.5, 4.86, day, "2026-12-14")[0], "异日分列")
        for args in [(None, None, day, day), (None, 4.86, day, "2026-12-14"),
                     (1.5, None, day, day), (1.5, 4.86, "", day), (1.5, 4.86, day, "")]:
            self.assertEqual(pair(*args), ("待核", "cr-neutral"))

    def test_macro_ribbon_identity_and_missing_observations(self):
        markup = site._render_crisis_ribbon({}, {}, True)
        self.assertCountEqual(re.findall(r'data-risk-key="(.*?)"', markup),
                              ["vix", "jpy", "us10y", "hkma_bal", "spread", "on_rrp", "btc"])
        self.assertIn("观察日待核", markup)

    def test_benchmarks_are_not_executable(self):
        rows = signals._evaluate_commodities_dual_track(
            comm_archive={}, gold_auth={"left_right_detail": {"left_tier": "strong_dip"}},
            global_all_assets=None)
        benchmarks = {r["id"]: r for r in rows}
        for key in ("cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999"):
            item = benchmarks[key]
            self.assertTrue(item["observation_only"])
            self.assertNotIn(item["left_tier"], {"strong_dip", "staged_value"})
            self.assertNotIn(item["right_tier"], {"right_go", "right_probe"})
        self.assertTrue(benchmarks["cmd_AuTD"]["hard_block"])

    def test_snapshot_and_report_must_both_allow_each_track(self):
        for mode, expected in (("full_red_halt", (0, 0)), ("left_base_only", (3.27, 0)),
                               ("right_probe_only", (0, 2)), ("dual_open", (3.27, 2))):
            snapshot = {"mode": mode, "left_authorized": bool(expected[0]),
                        "right_authorized": bool(expected[1]), "hard_halted": mode == "full_red_halt",
                        "left_cap_pct": expected[0], "right_cap_pct": expected[1]}
            with self.subTest(mode=mode), patch.object(site, "_edition_gold_authorization", return_value=snapshot):
                report = {"dual_track_signals": {"gold_authorization": snapshot}}
                self.assertEqual(site._edition_gold_caps({}, {}, report), expected)
                report["dual_track_signals"]["gold_authorization"] = dict(snapshot, hard_halted=True)
                self.assertEqual(site._edition_gold_caps({}, {}, report), (0, 0))
                report["dual_track_signals"]["gold_authorization"] = dict(snapshot, left_cap_pct=7, right_cap_pct=8)
                self.assertEqual(site._edition_gold_caps({}, {}, report), expected)

    def test_halt_and_product_exclusions_override_favorable_signals(self):
        auth = dict(mode="left_base_only", hard_halted=False, left_authorized=True, left_cap_pct=3.27,
                    left_eligible_codes=["518660", "518850"])
        report = {"dual_track_signals": {"gold_authorization": auth}}
        funds = {"etfs": [{"code": code, "fee_num": 0.2} for code in ["518660", "518850", "518880"]]}
        tracks = {f["code"]: dict(gold_sub_type="physical", left_tier="strong_dip",
                                  hard_block=f["code"] == "518850") for f in funds["etfs"]}
        with patch.object(site, "_edition_gold_authorization", return_value=auth), \
                patch.object(site.dual_track_panel, "build_compact_etf_dual_track", return_value=tracks):
            policy = site._reader_gold_policy(report, funds, {}, {})
            self.assertEqual(policy["left_codes"], ["518660"])
            self.assertEqual(policy["left_cap_pct"], 3.27)
            report["dual_track_signals"]["gold_authorization"] = dict(auth, hard_halted=True)
            policy = site._reader_gold_policy(report, funds, {}, {})
            self.assertEqual(policy["left_codes"], [])
            self.assertEqual(policy["left_cap_pct"], 0)

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_watchlist_roundtrip_and_storage_failure(self):
        src = (ROOT / "scripts/web_assets/app.js").read_text(encoding="utf8")
        store = src[src.index("  const WATCH_STORAGE_KEY"):src.index("  window.GIRWatchlist = ")]
        script = """
const assert = require("node:assert/strict");
let raw = null, writes = 0, alerts = 0, agree = true;
const window = {confirm: () => agree, alert: () => alerts++, dispatchEvent: () => writes++};
const CustomEvent = class {};
const localStorage = {getItem: () => raw, setItem: (k,v) => { raw=v; }};
""" + store + """
for (const n of [0,1,50,51,80,81,480]) {
  const list = Array.from({length:n},(_,i)=>({kind:"stock",id:"stk_"+i,code:String(i)}));
  raw = null;
  assert.equal(mergeWatchItems(list),n);
  const hash = WatchlistStore.encodeShareHash();
  const backup = WatchlistStore.getAll();
  raw = null;
  assert.equal(WatchlistStore.importFromHash(hash),n);
  assert.equal(WatchlistStore.getAll().length,n);
  assert.equal(mergeWatchItems(backup),0);
  assert.equal(WatchlistStore.getAll().length,n);
}
const before = raw;
assert.throws(()=>mergeWatchItems([{kind:"stock",id:"stk_NEW"},null]));
assert.equal(raw,before);
agree = false;
assert.equal(WatchlistStore.importFromHash("#wl=stock:stk_NEW:NEW"),0);
assert.equal(raw,before);
agree = true;
const previous = writes;
localStorage.setItem=()=>{throw new Error("QuotaExceededError");};
assert.equal(mergeWatchItems([{kind:"stock",id:"stk_NEW"}]),0);
assert.equal(raw,before);
assert.equal(writes,previous);
"""
        result = subprocess.run(["node"], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class QuietHandler(SimpleHTTPRequestHandler):
    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError):
            # Navigation can cancel a chart fetch that is still streaming.
            pass

    def log_message(self, *args):
        pass


@unittest.skipUnless(SITE, "Set GIR_READER_PREVIEW to a locally built reader tree to run Playwright")
class ReaderBrowserTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=SITE))
        self.base = f"http://127.0.0.1:{self.server.server_port}/"
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        if self._testMethodName.startswith("test_webkit_"):
            executable = os.environ.get("GIR_WEBKIT_EXECUTABLE")
            if not executable and not Path(pw.webkit.executable_path).is_file():
                self.skipTest("Install Playwright WebKit or set GIR_WEBKIT_EXECUTABLE")
            browser = pw.webkit.launch(executable_path=executable)
        else:
            browser = pw.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                     service_workers="allow" if self._testMethodName.endswith("offline") else "block")
        self.page.set_default_timeout(10000)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_webkit_calculator_choices_fit_mobile_viewport(self):
        # A native WebKit select can widen the document even if its own bounding box fits.
        p = self.page
        for width in (320, 390):
            p.set_viewport_size({"width": width, "height": 860})
            for uri, selectors in (
                ("guide.html", ("[data-fac-type]",)),
                ("etfs.html", ("[data-r3-qdiifee]", "[data-r3-ustax]", "[data-r3-ucits-mode]")),
            ):
                self.assertEqual(p.goto(self.base + uri).status, 200)
                p.evaluate("document.fonts.ready.then(() => true)")
                with self.subTest(width=width, uri=uri, state="initial"):
                    self.assertEqual(p.evaluate("document.documentElement.scrollWidth"), width)
                for selector in selectors:
                    field = p.locator(selector)
                    self.assertTrue(field.is_visible(), selector)
                    for index in range(field.locator("option").count()):
                        with self.subTest(width=width, uri=uri, field=selector, option=index):
                            field.select_option(index=index)
                            self.assertEqual(p.evaluate("document.documentElement.scrollWidth"), width)
                            self.assertLessEqual(field.evaluate("e => e.getBoundingClientRect().right"), width)

    def test_home_and_hidden_targets(self):
        p = self.page
        p.add_init_script("localStorage.setItem('gir_view_mode','beginner')")
        p.set_viewport_size({"width": 320, "height": 844})
        p.goto(self.base + "index.html")
        self.assertTrue(p.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
        self.assertTrue(p.evaluate("document.querySelector('#sec-four-buckets').offsetTop < document.querySelector('#sec-core-markets').offsetTop"))
        self.assertFalse(p.evaluate("performance.getEntriesByType('resource').some(x=>x.name.includes('/core.json'))"))
        p.goto(self.base + "guide.html")
        p.goto(self.base + "index.html#sec-risk-radar")
        p.locator("#sec-risk-radar").wait_for()
        self.assertEqual(p.evaluate("localStorage.gir_view_mode"), "beginner")
        p.locator("[data-view-mode-btn=pro]").first.click()
        p.locator("[data-kline-jump=idx_sh000300]").first.click()
        p.locator("#sec-kline-deck .kl-rd-title").filter(has_text="沪深300").first.wait_for()
        self.assertEqual(p.evaluate("performance.getEntriesByType('resource').filter(x=>x.name.includes('/core.json')).length"), 1)

    def test_watchlist_navigation_and_benchmark(self):
        p = self.page
        p.on("dialog", lambda d: d.accept())
        p.goto(self.base + "index.html")
        p.locator("#watch-drawer-open").click()
        p.locator("[data-watch-import]").wait_for()
        p.keyboard.press("Escape")
        p.goto(self.base + "index.html#wl=etf%3Aetf_518660%3A518660")
        p.wait_for_function("GIRWatchlist.getAll().length === 1 && !location.hash.includes('wl=')")
        policies = []
        for page in ("guide", "channels/commodity_etfs", "etfs", "charts", "daily/gold-latest", "index"):
            p.goto(self.base + page + ".html")
            p.locator("#watch-drawer-open").click()
            p.locator(".watch-drawer-quote").first.wait_for()
            policies.append(p.locator(".watch-xray-list").inner_text())
            p.keyboard.press("Escape")
        self.assertEqual(len(set(policies)), 1)
        p.locator("#watch-drawer-open").click()
        p.locator("[data-watch-clear-all]").click()
        p.reload()
        self.assertEqual(p.evaluate("GIRWatchlist.getAll().length"), 0)
        p.goto(self.base + "charts.html#sym=cmd_GC")
        p.locator("[data-kl=diag]").filter(has_text="仅观察金价").wait_for()
        p.locator("[data-kline-dt-filter=strong_dip]").click()
        self.assertEqual(p.locator('[data-sym-id=cmd_GC],[data-sym-id=cmd_AU0]').count(), 0)

    def test_exact_routes_offline(self):
        p = self.page
        p.goto(self.base + "index.html")
        # Bound the wait even when a broken worker fails installation.
        p.wait_for_function("!!navigator.serviceWorker.controller")
        self.server.shutdown()
        self.server.server_close()
        for uri in ("screener.html", "daily/gold-latest.html"):
            response = p.goto(self.base + uri)
            self.assertEqual(response.status, 503)
            self.assertEqual(p.url, self.base + uri)
            self.assertIn("重新加载", p.locator("body").inner_text())
        self.assertEqual(p.goto(self.base + "guide.html").status, 200)
        self.assertIn("离线缓存", p.locator("body").inner_text()[:100])

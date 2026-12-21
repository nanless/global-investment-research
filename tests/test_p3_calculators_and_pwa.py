"""Phase P3-B tests for Dual-Persona Reader/Lab portal, 7 Household Calculators, Honest ETF NAV Badges & True PWA."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from scripts import build_site, lint_site, pages_release
from scripts.models_v2 import non_equity_v2
from scripts.site_builder import household_calculators
from tests._site_fixture import verify_shared_site_strict_lint

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS_PATH = REPO_ROOT / "scripts" / "web_assets" / "app.js"
LAB_ONLY_PAGES = pages_release.LAB_ONLY_PAGES
LAB_LINK_RE = re.compile(
    r'href=["\'](?!https?://|//)[^"\']*(?:asset-news|equity-accuracy|equity-research|non-equity-research)\.html',
    re.IGNORECASE,
)
EMPTY_TBODY_RE = re.compile(r"<tbody\b[^>]*>\s*</tbody>", re.IGNORECASE)
FORBIDDEN_TIER_JARGON_RE = re.compile(r"\bTier\s*[0-3]\b", re.IGNORECASE)


def _verify_png_bytes(raw: bytes, expected_size: int) -> None:
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("Invalid PNG file signature")
    pos = 8
    chunks: dict[bytes, bytes] = {}
    idat_parts: list[bytes] = []
    while pos < len(raw):
        if pos + 8 > len(raw):
            raise AssertionError("Truncated PNG chunk header")
        length, ctype = struct.unpack("!I4s", raw[pos : pos + 8])
        pos += 8
        data = raw[pos : pos + length]
        pos += length
        crc_actual = struct.unpack("!I", raw[pos : pos + 4])[0]
        pos += 4
        crc_expected = zlib.crc32(ctype + data) & 0xFFFFFFFF
        if crc_actual != crc_expected:
            raise AssertionError(f"PNG CRC mismatch on chunk {ctype!r}: {crc_actual:#x} != {crc_expected:#x}")
        if ctype == b"IDAT":
            idat_parts.append(data)
        else:
            chunks[ctype] = data
        if ctype == b"IEND":
            break
    if b"IHDR" not in chunks or b"IEND" not in chunks or not idat_parts:
        raise AssertionError("Missing mandatory PNG chunks (IHDR/IDAT/IEND)")
    w, h, bit_depth, color_type, comp, filt, interlace = struct.unpack("!IIBBBBB", chunks[b"IHDR"])
    if (w, h) != (expected_size, expected_size):
        raise AssertionError(f"Unexpected PNG dimensions: {(w, h)} != {(expected_size, expected_size)}")
    if (bit_depth, comp, filt, interlace) != (8, 0, 0, 0) or color_type not in (2, 6):
        raise AssertionError(f"Unexpected PNG header parameters: {(bit_depth, color_type, comp, filt, interlace)}")
    channels = 3 if color_type == 2 else 4
    decompressed = zlib.decompress(b"".join(idat_parts))
    expected_bytes = h * (1 + w * channels)
    if len(decompressed) != expected_bytes:
        raise AssertionError(f"Decompressed PNG scanline length {len(decompressed)} != {expected_bytes}")


class DualPersonaCalculatorsAndPwaTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    reader_dir: Path
    lab_dir: Path
    reader_summary: dict
    lab_summary: dict

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        base = Path(cls._tmpdir.name)
        from tests._site_fixture import strict_reader_fixture
        cls.reader_dir, cls.reader_summary, cls.reader_lint = strict_reader_fixture()

        env_dir_raw = os.environ.get("GIR_TEST_SITE_DIR", "").strip()
        reused_lab: Path | None = None
        if env_dir_raw:
            cand = Path(env_dir_raw).expanduser().resolve()
            if (
                cand.is_dir()
                and (cand / "asset-news.html").is_file()
                and (cand / "manifest.json").is_file()
            ):
                try:
                    cand_manifest = json.loads((cand / "manifest.json").read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    cand_manifest = {}
                if cand_manifest.get("site_profile", "lab") == "lab":
                    reused_lab = cand

        if reused_lab is not None:
            cls.lab_dir = reused_lab
            cls.lab_summary = {
                "out_dir": str(reused_lab),
                "site_profile": "lab",
                "html_files": len(list(reused_lab.rglob("*.html"))),
            }
        else:
            cls.lab_dir = base / "lab"
            cls.lab_summary = build_site.build_site(cls.lab_dir, profile="lab")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_reader_profile_omits_lab_pages_has_zero_dangling_links_and_shrinks_artifacts(self) -> None:
        # 1. manifest.json declares site_profile == "reader"
        r_manifest = json.loads((self.reader_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(r_manifest.get("site_profile"), "reader")
        self.assertEqual(self.reader_summary.get("site_profile"), "reader")
        self.assertIn("promotion_gate_status", r_manifest)

        # 2. All 4 lab-only pages and lab shards are omitted
        for page in LAB_ONLY_PAGES:
            self.assertFalse((self.reader_dir / page).exists(), f"Reader profile must omit {page}")
        for shard_dir in ("assets/accuracy", "assets/asset-news", "assets/equity-accuracy"):
            self.assertFalse((self.reader_dir / shard_dir).exists(), f"Reader profile must omit {shard_dir}")

        # 3. Zero dangling links to excluded lab pages & zero empty <tbody></tbody> in reader HTML
        reader_htmls = sorted(self.reader_dir.rglob("*.html"))
        self.assertGreaterEqual(len(reader_htmls), 28)
        for p in reader_htmls:
            txt = p.read_text(encoding="utf-8")
            rel = p.relative_to(self.reader_dir).as_posix()
            self.assertIsNone(LAB_LINK_RE.search(txt), f"Dangling lab-page link found in reader/{rel}")
            self.assertIsNone(EMPTY_TBODY_RE.search(txt), f"Empty <tbody></tbody> found in reader/{rel}")

        # 4. Artifact byte size is substantially smaller than lab build
        reader_bytes = sum(p.stat().st_size for p in self.reader_dir.rglob("*") if p.is_file())
        lab_bytes = sum(p.stat().st_size for p in self.lab_dir.rglob("*") if p.is_file())
        self.assertLess(reader_bytes, lab_bytes * 0.70, f"Reader {reader_bytes:,}B not significantly smaller than Lab {lab_bytes:,}B")
        self.assertGreater(lab_bytes - reader_bytes, 10_000_000)

        # 5. Promotion Gate & Gold Dual-Track governance strip present without unpromoted directional badge or jargon
        idx_html = (self.reader_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="sec-promotion-gold-strip"', idx_html)
        self.assertIn("data-promotion-gate=", idx_html)
        self.assertIn("data-gold-dual-track-mutex=", idx_html)
        self.assertIn("量化实证晋级门禁（防过拟合）", idx_html)
        self.assertNotIn("Anti-Goodhart", idx_html)
        self.assertNotIn('data-unpromoted-directional="1"', idx_html)

        # 5b. Reader screener A/H SSR rows use live data-dossier-key (zero dead data-stock-market/code)
        scr_html = (self.reader_dir / "screener.html").read_text(encoding="utf-8")
        self.assertNotIn("data-stock-market=", scr_html)
        self.assertNotIn("data-stock-code=", scr_html)
        self.assertIn('data-dossier-key="hk-stock:01347.HK"', scr_html)

        # 5c. External URLs matching lab page filenames are preserved untouched by reader link sanitizer
        ext_sample = (
            '<a href="https://example.com/equity-accuracy.html">ext</a>'
            '<a href="//cdn.example.com/asset-news.html?x=1">proto-rel</a>'
            '<a href="../asset-news.html?asset_id=fund:sse:510300">local</a>'
        )
        rewritten = build_site._strip_lab_links_for_reader(ext_sample, base_prefix="")
        self.assertIn('href="https://example.com/equity-accuracy.html"', rewritten)
        self.assertIn('href="//cdn.example.com/asset-news.html?x=1"', rewritten)
        self.assertIn('href="../etfs.html"', rewritten)

        # 6. Full strict S1-S7 lint + pages_release tree validation pass for reader profile
        self.assertEqual(self.reader_lint, 0)
        pages_release.validate_output_tree(self.reader_dir, profile="reader")

    def test_lab_profile_keeps_full_research_pages_and_passes_strict_lint(self) -> None:
        l_manifest = json.loads((self.lab_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(l_manifest.get("site_profile"), "lab")
        self.assertEqual(self.lab_summary.get("site_profile"), "lab")
        lab_html = sorted(self.lab_dir.rglob("*.html"))
        reader_html = sorted(self.reader_dir.rglob("*.html"))
        self.assertGreater(len(lab_html), len(reader_html))
        self.assertGreaterEqual(len(lab_html), 32)
        for page in LAB_ONLY_PAGES:
            self.assertTrue((self.lab_dir / page).is_file(), f"Lab profile must include {page}")
            self.assertFalse((self.reader_dir / page).exists(), f"Reader profile must omit {page}")
        self.assertTrue((self.lab_dir / "assets" / "accuracy").is_dir())
        self.assertEqual(verify_shared_site_strict_lint(self.lab_dir), 0)
        pages_release.validate_output_tree(self.lab_dir, profile="lab")

    def test_cli_help_defaults_profile_to_reader_and_rejects_invalid_profile(self) -> None:
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "build_site.py"), "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("--profile", res.stdout)
        self.assertIn("reader", res.stdout)
        self.assertIn("lab", res.stdout)
        with self.assertRaises(ValueError):
            build_site.build_site(self.reader_dir / "bad", profile="unknown")

    def test_all_seven_household_calculators_mounted_and_match_backend_math(self) -> None:
        # 1. Verify guide.html links ALL 7 calculators (+ bonus FX), mounts #3-#6 + bonus FX, and has monotonic section numbers
        guide_html = (self.reader_dir / "guide.html").read_text(encoding="utf-8")
        self.assertIn('id="sec-guide-calculators"', guide_html)
        self.assertIn("<h2>⑤ 新手最常踩的 9 大真实避坑清单</h2>", guide_html)
        self.assertNotIn("<h2>③ 新手最常踩的 8 大真实避坑清单</h2>", guide_html)
        circled_order = {"①": 1, "②": 2, "③": 3, "④": 4, "⑤": 5, "⑥": 6}
        guide_h2_nums = [
            circled_order[m.group(1)]
            for m in re.finditer(r"<h2>([①②③④⑤⑥])\s", guide_html)
        ]
        self.assertGreaterEqual(len(guide_h2_nums), 4)
        self.assertEqual(guide_h2_nums, sorted(guide_h2_nums))
        self.assertEqual(len(guide_h2_nums), len(set(guide_h2_nums)))
        for href in (
            'href="index.html#sec-four-buckets"',
            'href="channels/qdii_mrf.html#sec-three-route-calc"',
            'href="#calc-pension-eet"',
            'href="#calc-fund-ac"',
            'href="#calc-mortgage-tail"',
            'href="#calc-insurance-irr"',
            'href="screener.html#view=ah-matrix"',
            'href="#calc-fx-deposit"',
        ):
            self.assertIn(href, guide_html, f"Missing calculator hub link {href} on guide.html")

        # 2. Verify exact data-* hooks mounted on dedicated channel pages AND guide.html
        channel_hook_specs = [
            (
                "channels/tax_advantaged_accounts.html",
                'data-calc="pension-eet"',
                ("data-peet-bracket", "data-peet-contrib", "data-peet-years", "data-peet-ret", "data-peet-ysave", "data-peet-out"),
            ),
            (
                "channels/funds_wm.html",
                'data-calc="fund-ac"',
                ("data-fac-type", "data-fac-afront", "data-fac-cserv", "data-fac-days", "data-fac-amount", "data-fac-cap1y", "data-fac-out"),
            ),
            (
                "channels/bonds.html",
                'data-calc="mortgage-tail"',
                ("data-mt-rate", "data-mt-principal", "data-mt-bracket", "data-mt-firsthome", "data-mt-out"),
            ),
            (
                "channels/savings_insurance.html",
                'data-calc="insurance-irr"',
                ("data-ins-annual", "data-ins-payyears", "data-ins-holdyears", "data-ins-surrender", "data-ins-realize", "data-ins-out"),
            ),
            (
                "channels/fx_deposits_wm.html",
                'data-calc="fx-deposit"',
                ("data-fxd-fxrate", "data-fxd-rmbrate", "data-fxd-spread", "data-fxd-years", "data-fxd-out"),
            ),
        ]
        for rel_page, calc_marker, hooks in channel_hook_specs:
            ch_html = (self.reader_dir / rel_page).read_text(encoding="utf-8")
            self.assertIn(calc_marker, ch_html, f"{rel_page} missing {calc_marker}")
            self.assertIn(calc_marker, guide_html, f"guide.html missing {calc_marker}")
            for hook in hooks:
                self.assertIn(hook, ch_html, f"{rel_page} missing {hook}")
                self.assertIn(hook, guide_html, f"guide.html missing {hook}")

        # 3. Verify server-rendered default numbers match non_equity_v2 backend math 100%
        peet_backend = non_equity_v2.pension_eet_benefit(
            marginal_tax_pct=20, years_to_retire=20, gross_return_pct=4.0,
            y_share_fee_saving_pct=0.0, annual_contrib_rmb=12000.0,
        )
        peet_html = household_calculators.render_pension_eet_calculator()
        self.assertIn(f"¥{round(peet_backend['annual_tax_saved_rmb']):,}", peet_html)
        self.assertIn(f"+{peet_backend['pure_tax_arbitrage_advantage_pct']:.2f}%", peet_html)
        self.assertIn(f"{peet_backend['effective_after_tax_cagr_pct']:.2f}%", peet_html)

        fac_backend = non_equity_v2.fund_ac_breakeven_days(
            fund_type="equity", a_front_fee_pct=0.80, c_service_fee_pa_pct=0.40, cap_c_service_at_1yr=True,
        )
        fac_html = household_calculators.render_fund_ac_calculator()
        self.assertTrue(fac_backend["a_never_breaks_even_under_1yr_cap"])
        self.assertIn("永不反超", fac_html)
        self.assertIn("¥800.00", fac_html)
        self.assertIn("¥400.00", fac_html)

        mt_backend = non_equity_v2.mortgage_prepay_hurdle(
            mortgage_rate_pct=3.05, candidate_after_tax_yield_pct=1.70,
            claim_first_mortgage_deduction=True, marginal_tax_pct=20.0, remaining_principal_rmb=800000.0,
        )
        mt_html = household_calculators.render_mortgage_tail_calculator()
        self.assertIn(f"{mt_backend['effective_mortgage_hurdle_pct']:.2f}%", mt_html)
        self.assertIn(f"¥{round(mt_backend['keep_small_tail_zero_cost_principal_rmb']):,}", mt_html)

        ins_cfs = [-50000.0] * 5 + [0.0] * 15 + [360000.0]
        ins_irr_pct = non_equity_v2.solve_irr(ins_cfs) * 100.0
        ins_html = household_calculators.render_insurance_irr_calculator()
        self.assertIn(f"{ins_irr_pct:.2f}%", ins_html)

        fxd_res = household_calculators.compute_fx_deposit()
        fxd_html = household_calculators.render_fx_deposit_calculator()
        self.assertIn(f"{fxd_res['breakeven_cum_depreciation_pct']:.2f}%", fxd_html)
        self.assertIn(f"{fxd_res['flat_fx_net_cagr_pct']:.2f}%", fxd_html)

        # 4. Cross-check Node parity with app.js GIRCalculators
        node = shutil.which("node")
        if node:
            src = APP_JS_PATH.read_text(encoding="utf-8")
            iife = src[src.index("(function (globalScope) {") :]
            js = iife + """
const c = globalThis.GIRCalculators;
console.log(JSON.stringify({
  peet: c.pensionEetBenefit({marginal_tax_pct:20, annual_contrib_rmb:12000, years_to_retire:20, gross_return_pct:4.0, y_share_fee_saving_pct:0.0}),
  fac: c.fundAcBreakeven({fund_type:"equity", a_front_fee_pct:0.80, c_service_fee_pa_pct:0.40, hold_days:365, amount_rmb:100000, cap_c_service_at_1yr:true}),
  mt: c.mortgagePrepayHurdle({mortgage_rate_pct:3.05, remaining_principal_rmb:800000, marginal_tax_pct:20, claim_first_mortgage_deduction:true, candidate_after_tax_yield_pct:1.70}),
  ins: c.insuranceIrr({annual_premium_rmb:50000, pay_years:5, hold_years:20, surrender_value_rmb:360000, realize_pct:100}),
  fxd: c.fxDepositBreakeven({fx_rate_pct:4.20, rmb_rate_pct:1.65, spread_pct:0.40, years:1.0}),
}));
"""
            run = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True)
            js_out = json.loads(run.stdout)
            self.assertAlmostEqual(js_out["peet"]["effective_after_tax_cagr_pct"], peet_backend["effective_after_tax_cagr_pct"], places=2)
            self.assertEqual(js_out["fac"]["a_never_breaks_even_under_1yr_cap"], True)
            self.assertAlmostEqual(js_out["mt"]["keep_small_tail_zero_cost_principal_rmb"], mt_backend["keep_small_tail_zero_cost_principal_rmb"], places=2)
            self.assertAlmostEqual(js_out["ins"]["true_irr_pct"], ins_irr_pct, places=2)
            self.assertAlmostEqual(js_out["fxd"]["breakeven_cum_depreciation_pct"], fxd_res["breakeven_cum_depreciation_pct"], places=2)

    def test_all_etfs_carry_honest_nav_tier_badges_dynamically(self) -> None:
        etf_universe = json.loads((REPO_ROOT / "equity" / "state" / "etf_universe.json").read_text(encoding="utf-8"))
        expected_etf_count = len([row for row in (etf_universe.get("etfs") or []) if isinstance(row, dict)])
        self.assertGreater(expected_etf_count, 0)

        etfs_html = (self.reader_dir / "etfs.html").read_text(encoding="utf-8")
        m_json = re.search(r'<script id="etf-data" type="application/json">(.*?)</script>', etfs_html, re.S)
        self.assertIsNotNone(m_json)
        etfs = json.loads(m_json.group(1).replace("<\\/", "</"))
        self.assertEqual(len(etfs), expected_etf_count)

        tier_counts: dict[str, int] = {}
        same_date_contradiction_re = re.compile(r"官净日\s+(\d{4}-\d{2}-\d{2})\s*/\s*收盘日\s+\1；非同日配对")
        for it in etfs:
            nt = it.get("nav_tier")
            self.assertIn(nt, ("tier_1", "tier_2", "tier_3"), f"ETF {it.get('code')} missing honest nav_tier")
            self.assertIn(
                it.get("nav_tier_source"),
                ("verified_same_day_nav", "official_nav_available", "quote_only_no_nav_receipt"),
            )
            lbl = str(it.get("nav_tier_label") or "")
            title = str(it.get("nav_tier_title") or "")
            self.assertIn(lbl, ("一级 · 同日官净", "二级 · 历史官净", "三级 · 净值待核"))
            self.assertIsNone(FORBIDDEN_TIER_JARGON_RE.search(lbl), f"Forbidden Tier jargon in label: {lbl}")
            self.assertIsNone(FORBIDDEN_TIER_JARGON_RE.search(title), f"Forbidden Tier jargon in title: {title}")
            self.assertIsNone(
                same_date_contradiction_re.search(title),
                f"ETF {it.get('code')} has self-contradictory same-date 非同日配对 tooltip: {title}",
            )
            nc = ((it.get("fund_assessment") or {}).get("nav_comparison") or {})
            if str(nc.get("status") or "").strip().lower() == "pending":
                self.assertNotEqual(nt, "tier_1", f"Pending ETF {it.get('code')} must never be tier_1")
            if isinstance(nc.get("latest_official_reference"), dict) and nc["latest_official_reference"].get("value") is not None:
                self.assertIn(nt, ("tier_1", "tier_2"), f"ETF {it.get('code')} with latest_official_reference must not be tier_3")
            tier_counts[nt] = tier_counts.get(nt, 0) + 1

        self.assertEqual(sum(tier_counts.values()), expected_etf_count)

        badges = re.findall(r'<span class="nav-tier-badge nav-tier-[123]"', etfs_html)
        self.assertEqual(len(badges), expected_etf_count)

        # Verify app.js renderNavTierBadge renders badges for tier_1/tier_2/tier_3
        node = shutil.which("node")
        if node:
            src = APP_JS_PATH.read_text(encoding="utf-8")
            m_esc = re.search(r"function escHtml\(s\)\s*\{[\s\S]*?\n  \}", src)
            m_fn = re.search(r"function renderNavTierBadge\(it\)\s*\{[\s\S]*?\n  \}", src)
            self.assertIsNotNone(m_esc)
            self.assertIsNotNone(m_fn)
            js_chk = (
                m_esc.group(0)
                + "\n"
                + m_fn.group(0)
                + "\nconsole.log(JSON.stringify(["
                + "renderNavTierBadge({nav_tier:'tier_1'}),"
                + "renderNavTierBadge({nav_tier:'tier_2'}),"
                + "renderNavTierBadge({nav_tier:'tier_3'})"
                + "]));"
            )
            run = subprocess.run([node, "-e", js_chk], capture_output=True, text=True, check=True)
            rendered = json.loads(run.stdout)
            self.assertIn("nav-tier-1", rendered[0])
            self.assertIn("nav-tier-2", rendered[1])
            self.assertIn("nav-tier-3", rendered[2])
            for badge_html in rendered:
                self.assertIsNone(FORBIDDEN_TIER_JARGON_RE.search(badge_html))

    def test_resolve_etf_nav_tier_and_badge_synthetic_all_three_tiers(self) -> None:
        # 1. tier_1: active paired same-day nav_comparison
        for active_status in ("discount", "premium", "par", "fair", "normal", "aligned", "paired"):
            item_t1 = {
                "code": "513980",
                "fund_assessment": {
                    "verified_close": {"day": "2026-12-04", "close": 0.452},
                    "nav_comparison": {
                        "status": active_status,
                        "day": "2026-12-04",
                        "premium_pct": -0.5,
                        "latest_official_reference": {"day": "2026-12-04", "value": 0.454},
                    },
                },
            }
            res1 = build_site._resolve_etf_nav_tier(item_t1, {"nav_tier": "quote_only_no_nav_receipt", "official_nav": None})
            self.assertEqual(res1["nav_tier"], "tier_1")
            self.assertEqual(res1["nav_tier_source"], "verified_same_day_nav")
            self.assertEqual(res1["nav_tier_label"], "一级 · 同日官净")
            badge1 = build_site._render_nav_tier_badge(res1)
            self.assertIn('class="nav-tier-badge nav-tier-1"', badge1)
            self.assertIn("一级 · 同日官净", badge1)
            self.assertIsNone(FORBIDDEN_TIER_JARGON_RE.search(badge1))

        # 1b. tier_1 fallback when nav_comparison is absent + matching same-day verified frow
        res1_fb = build_site._resolve_etf_nav_tier(
            {"code": "SYN1"},
            {
                "nav_tier": "verified_same_day_nav",
                "official_nav": 100.0,
                "official_nav_date": "2026-12-04",
                "latest_close_date": "2026-12-04",
                "validated_premium_pct": 0.12,
            },
        )
        self.assertEqual(res1_fb["nav_tier"], "tier_1")
        self.assertEqual(res1_fb["nav_tier_label"], "一级 · 同日官净")

        # 2a. VT-like anti-false-positive: nc_status=="pending" MUST NEVER be promoted to tier_1 even if frow claims verified_same_day_nav
        vt_item = {
            "code": "VT",
            "fund_assessment": {
                "verified_close": {"day": "2026-12-04", "close": 150.86},
                "nav_comparison": {
                    "status": "pending",
                    "day": "",
                    "premium_pct": None,
                    "latest_official_reference": {"day": "2026-12-02", "value": 152.29},
                },
            },
        }
        vt_frow = {
            "nav_tier": "verified_same_day_nav",
            "official_nav": 152.29,
            "official_nav_date": "2026-12-02",
            "latest_close_date": "2026-12-02",
            "validated_premium_pct": 0.1051,
        }
        res_vt = build_site._attach_etf_nav_tier(vt_item, vt_frow)
        self.assertEqual(res_vt["nav_tier"], "tier_2")
        self.assertEqual(res_vt["nav_tier_label"], "二级 · 历史官净")
        self.assertIn("官净日 2026-12-02 / 收盘日 2026-12-04；非同日配对不伪造溢价", res_vt["nav_tier_title"])

        # 2b. 513100/515880-like anti-false-negative: frow.official_nav is None, but latest_official_reference has verified NAV
        qdii_item = {
            "code": "513100",
            "fund_assessment": {
                "verified_close": {"day": "2026-12-04", "close": 1.85},
                "nav_comparison": {
                    "status": "pending",
                    "day": "",
                    "latest_official_reference": {"day": "2026-12-02", "value": 1.8281},
                },
            },
        }
        res_qdii = build_site._attach_etf_nav_tier(
            qdii_item, {"nav_tier": "quote_only_no_nav_receipt", "official_nav": None, "latest_close_date": "2026-12-03"}
        )
        self.assertEqual(res_qdii["nav_tier"], "tier_2")
        self.assertEqual(res_qdii["nav_tier_label"], "二级 · 历史官净")
        self.assertEqual(qdii_item["official_nav"], 1.8281)
        self.assertEqual(qdii_item["official_nav_date"], "2026-12-02")
        self.assertIn("官净日 2026-12-02 / 收盘日 2026-12-04；非同日配对不伪造溢价", res_qdii["nav_tier_title"])
        badge2 = build_site._render_nav_tier_badge(qdii_item)
        self.assertIn('class="nav-tier-badge nav-tier-2"', badge2)
        self.assertIn("二级 · 历史官净", badge2)
        self.assertIsNone(FORBIDDEN_TIER_JARGON_RE.search(badge2))

        # 2c. Identical dates while pending MUST NOT claim 非同日配对
        same_date_pending = {
            "code": "SYN2",
            "fund_assessment": {
                "nav_comparison": {
                    "status": "pending",
                    "day": "",
                    "latest_official_reference": {"day": "2026-12-03", "value": 1.234},
                },
            },
        }
        res_same = build_site._resolve_etf_nav_tier(
            same_date_pending,
            {"nav_tier": "official_nav_available", "official_nav": 1.234, "official_nav_date": "2026-12-03", "latest_close_date": "2026-12-03"},
        )
        self.assertEqual(res_same["nav_tier"], "tier_2")
        self.assertIn("官净日 2026-12-03；待核验同日配对，不伪造溢价", res_same["nav_tier_title"])
        self.assertNotIn("非同日配对", res_same["nav_tier_title"])

        # 3. tier_3: genuinely missing official NAV in both nav_comparison and frow
        item_t3 = {
            "code": "SYN3",
            "fund_assessment": {
                "verified_close": {"day": "2026-12-04", "close": 1.11},
                "nav_comparison": {"status": "pending", "day": "", "latest_official_reference": None},
            },
        }
        res3 = build_site._attach_etf_nav_tier(item_t3, {"nav_tier": "quote_only_no_nav_receipt", "official_nav": None})
        self.assertEqual(res3["nav_tier"], "tier_3")
        self.assertEqual(res3["nav_tier_source"], "quote_only_no_nav_receipt")
        self.assertEqual(res3["nav_tier_label"], "三级 · 净值待核")
        self.assertNotIn("official_nav", item_t3)
        badge3 = build_site._render_nav_tier_badge(item_t3)
        self.assertIn('class="nav-tier-badge nav-tier-3"', badge3)
        self.assertIn("三级 · 净值待核", badge3)
        self.assertIsNone(FORBIDDEN_TIER_JARGON_RE.search(badge3))

    def test_true_pwa_png_icons_manifest_apple_touch_icon_and_sw_js(self) -> None:
        # 1. Pure-stdlib PNG icons: valid PNG signature, CRCs, zlib scanlines & exact IHDR dimensions
        for dim in (192, 512):
            icon_path = self.reader_dir / "assets" / f"icon-{dim}.png"
            self.assertTrue(icon_path.is_file(), f"Missing {icon_path.name}")
            _verify_png_bytes(icon_path.read_bytes(), dim)

        # 2. manifest.json declares 192x192 & 512x512 image/png icons alongside favicon.svg
        manifest = json.loads((self.reader_dir / "manifest.json").read_text(encoding="utf-8"))
        icons_by_src = {ic["src"]: ic for ic in manifest.get("icons") or []}
        self.assertIn("assets/icon-192.png", icons_by_src)
        self.assertEqual(icons_by_src["assets/icon-192.png"]["sizes"], "192x192")
        self.assertEqual(icons_by_src["assets/icon-192.png"]["type"], "image/png")
        self.assertIn("assets/icon-512.png", icons_by_src)
        self.assertEqual(icons_by_src["assets/icon-512.png"]["sizes"], "512x512")
        self.assertEqual(icons_by_src["assets/icon-512.png"]["type"], "image/png")
        self.assertIn("assets/favicon.svg", icons_by_src)

        # 3. apple-touch-icon link in HTML <head> on root & nested pages
        idx_html = (self.reader_dir / "index.html").read_text(encoding="utf-8")
        ch_html = (self.reader_dir / "channels" / "bonds.html").read_text(encoding="utf-8")
        self.assertIn('<link rel="apple-touch-icon" sizes="192x192" href="assets/icon-192.png">', idx_html)
        self.assertIn('<link rel="apple-touch-icon" sizes="192x192" href="../assets/icon-192.png">', ch_html)

        # 4. sw.js exists, versioned by edition_id + 8-hex asset hash, passes node --check, and handles offline subpaths cleanly
        sw_path = self.reader_dir / "sw.js"
        self.assertTrue(sw_path.is_file())
        sw_txt = sw_path.read_text(encoding="utf-8")
        expected_hash = build_site._compute_pwa_asset_hash(self.reader_dir)
        self.assertRegex(expected_hash, r"^[0-9a-f]{8}$")
        self.assertIn(f"{manifest['edition_id']}-reader-{expected_hash}", sw_txt)
        self.assertIn("STATIC_CACHE", sw_txt)
        self.assertIn("PAGE_CACHE", sw_txt)
        self.assertIn("isStaticAssetPath", sw_txt)
        self.assertIn("isHtmlOrJsonRequest", sw_txt)
        self.assertNotIn("return undefined;", sw_txt)

        # Code-only deploy with same edition_id but changed asset hash MUST bump CACHE_VERSION
        sw_a = build_site.build_service_worker_js(edition_id="2026-12-06_0730", site_profile="reader", asset_hash="1111aaaa")
        sw_b = build_site.build_service_worker_js(edition_id="2026-12-06_0730", site_profile="reader", asset_hash="2222bbbb")
        self.assertNotEqual(sw_a, sw_b)
        self.assertIn("gir-pwa-2026-12-06_0730-reader-1111aaaa", sw_a)
        self.assertIn("gir-pwa-2026-12-06_0730-reader-2222bbbb", sw_b)

        node = shutil.which("node")
        if node:
            chk = subprocess.run([node, "--check", str(sw_path)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, chk.stderr)

            # Exercise exact offline matches, explicit misses and non-navigate 503 Response
            sw_sim = r"""
const fs = require("fs");
const vm = require("vm");
const swCode = fs.readFileSync(process.argv[1], "utf8");

async function runScenario(hasCachedIndex) {
  const listeners = {};
  const store = new Map();
  if (hasCachedIndex) {
    store.set("https://example.github.io/gir/index.html", new Response("<html><body>root-home</body></html>", {
      status: 200, headers: {"content-type": "text/html"}
    }));
  }
  store.set("https://example.github.io/gir/assets/app.css", new Response("body{}", { status: 200 }));
  const cacheObj = {
    async match(key) {
      const k = typeof key === "string" ? key : key.url;
      return store.get(k);
    },
    async put(key, resp) {
      const k = typeof key === "string" ? key : key.url;
      store.set(k, resp);
    },
    async add() {},
  };
  const sandbox = {
    URL,
    Response,
    Promise,
    caches: { open: async () => cacheObj, keys: async () => [], delete: async () => true },
    fetch: async () => { throw new Error("offline"); },
    self: {
      location: new URL("https://example.github.io/gir/sw.js"),
      addEventListener(type, fn) { listeners[type] = fn; },
      skipWaiting: async () => {},
      clients: { claim: async () => {} },
    },
  };
  vm.runInNewContext(swCode, sandbox);

  async function dispatch(req) {
    let respPromise = null;
    const waitPromises = [];
    listeners.fetch({
      request: req,
      respondWith(p) { respPromise = p; },
      waitUntil(p) { waitPromises.push(p); },
    });
    const resp = await respPromise;
    await Promise.allSettled(waitPromises);
    return resp;
  }

  const homeNav = await dispatch({ method: "GET", mode: "navigate", url: "https://example.github.io/gir/index.html" });
  const nestedNav = await dispatch({ method: "GET", mode: "navigate", url: "https://example.github.io/gir/channels/bonds.html" });
  const rootNav = await dispatch({ method: "GET", mode: "navigate", url: "https://example.github.io/gir/etfs.html" });
  const klineMiss = await dispatch({ method: "GET", mode: "cors", url: "https://example.github.io/gir/assets/klines/core.json" });
  const staticHit = await dispatch({ method: "GET", mode: "no-cors", url: "https://example.github.io/gir/assets/app.css" });
  return {
    homeBody: await homeNav.text(),
    nestedStatus: nestedNav.status,
    nestedLoc: nestedNav.headers.get("location"),
    nestedBody: await nestedNav.text(),
    rootStatus: rootNav.status,
    rootBody: await rootNav.text(),
    klineStatus: klineMiss.status,
    klineIsResponse: klineMiss instanceof Response,
    staticStatus: staticHit.status,
  };
}

Promise.all([runScenario(true), runScenario(false)]).then((out) => console.log(JSON.stringify(out)));
"""
            sim = subprocess.run([node, "-e", sw_sim, str(sw_path)], capture_output=True, text=True, check=True)
            with_index, without_index = json.loads(sim.stdout)
            self.assertIn("root-home", with_index["homeBody"])
            self.assertIn("离线缓存", with_index["homeBody"])
            for case in (with_index, without_index):
                self.assertEqual(case["nestedStatus"], 503)
                self.assertIsNone(case["nestedLoc"])
                self.assertEqual(case["rootStatus"], 503)
                self.assertIn("重新加载", case["rootBody"])
                self.assertNotIn("root-home", case["rootBody"])
            # Non-navigate JSON miss returns 503 Response (never undefined)
            self.assertTrue(with_index["klineIsResponse"])
            self.assertEqual(with_index["klineStatus"], 503)
            # Static asset SWR serves cached response immediately offline
            self.assertEqual(with_index["staticStatus"], 200)
            # When root index is not cached, returns self-contained inline 503 offline HTML linking to root ./
            self.assertEqual(without_index["nestedStatus"], 503)
            self.assertIn("https://example.github.io/gir/", without_index["nestedBody"])
            self.assertIn("离线", without_index["nestedBody"])

    def test_pwa_resilience_allsettled_precache_update_toast_offline_banner_and_css_layers(self) -> None:
        from scripts.site_builder import config as sb_config, pwa as sb_pwa, shell as sb_shell

        # 1. CSS @layer partials assemble byte-for-byte identically to scripts/web_assets/app.css
        css_dir = REPO_ROOT / "scripts" / "web_assets" / "css"
        self.assertTrue(css_dir.is_dir())
        for layer_name, fname in sb_config.CSS_LAYER_FILES:
            part = css_dir / fname
            self.assertTrue(part.is_file(), f"Missing CSS layer partial {fname}")
            self.assertIn(f"@layer {layer_name}", part.read_text(encoding="utf-8"))
        assembled = sb_shell.assemble_app_css(css_dir)
        synced = (REPO_ROOT / "scripts" / "web_assets" / "app.css").read_text(encoding="utf-8")
        self.assertEqual(assembled, synced, "scripts/web_assets/app.css is out of sync with scripts/web_assets/css/*.css")
        self.assertIn("@layer tokens, base, layout, components, charts, calculators, responsive;", assembled)

        # 2. Shell HTML contains Chinese-only offline banner & SW update toast hooks
        idx_html = (self.reader_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="pwa-offline-banner"', idx_html)
        self.assertIn("当前处于离线模式 · 展示缓存期号", idx_html)
        self.assertIn('id="pwa-update-toast"', idx_html)
        self.assertIn("已加载最新期研报，点击刷新查看", idx_html)

        # 3. sw.js uses Promise.allSettled for precaching and broadcasts GIR_SW_UPDATED on activate
        sw_txt = sb_pwa.render_service_worker_js(edition_id="2026-12-21_1800", site_profile="reader", asset_hash="abcd1234")
        self.assertIn("Promise.allSettled", sw_txt)
        self.assertNotIn("cache.addAll", sw_txt)
        self.assertIn('type: "GIR_SW_UPDATED"', sw_txt)
        self.assertIn("version: CACHE_NAME", sw_txt)

        # 4. app.js listens for GIR_SW_UPDATED and offline banner events
        app_js = APP_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("GIR_SW_UPDATED", app_js)
        self.assertIn("已加载最新期研报，点击刷新查看", app_js)
        self.assertIn("当前处于离线模式 · 展示缓存期号 ", app_js)

        node = shutil.which("node")
        if node:
            chk_app = subprocess.run([node, "--check", str(APP_JS_PATH)], capture_output=True, text=True)
            self.assertEqual(chk_app.returncode, 0, chk_app.stderr)

            # Verify partial precache failure does NOT fail install AND activate broadcasts GIR_SW_UPDATED
            sim_resilience = r"""
const vm = require("vm");
const swCode = process.argv[1];
const listeners = {};
let skipped = false;
let claimed = false;
const posted = [];
const added = [];
const sandbox = {
  URL,
  Response,
  Promise,
  caches: {
    open: async () => ({
      async add(u) {
        if (u.includes("icon-512.png")) throw new Error("transient 502");
        added.push(u);
      },
    }),
    keys: async () => ["gir-pwa-old-reader-00000000-static"],
    delete: async () => true,
  },
  fetch: async () => new Response("ok"),
  self: {
    location: new URL("https://example.github.io/gir/sw.js"),
    addEventListener(type, fn) { listeners[type] = fn; },
    skipWaiting: async () => { skipped = true; },
    clients: {
      claim: async () => { claimed = true; },
      matchAll: async () => [{ postMessage(msg) { posted.push(msg); } }],
    },
  },
};
vm.runInNewContext(swCode, sandbox);
(async () => {
  let installP, activateP;
  listeners.install({ waitUntil(p) { installP = p; } });
  await installP;
  listeners.activate({ waitUntil(p) { activateP = p; } });
  await activateP;
  console.log(JSON.stringify({ skipped, claimed, posted, addedCount: added.length }));
})();
"""
            run = subprocess.run([node, "-e", sim_resilience, sw_txt], capture_output=True, text=True, check=True)
            out = json.loads(run.stdout)
            self.assertTrue(out["skipped"])
            self.assertTrue(out["claimed"])
            self.assertGreaterEqual(out["addedCount"], 8)
            self.assertEqual(len(out["posted"]), 1)
            self.assertEqual(out["posted"][0]["type"], "GIR_SW_UPDATED")
            self.assertEqual(out["posted"][0]["version"], "gir-pwa-2026-12-21_1800-reader-abcd1234")

            # First-visit install (no prior gir-pwa-* caches) must NOT broadcast GIR_SW_UPDATED
            sim_first_visit = sim_resilience.replace(
                'keys: async () => ["gir-pwa-old-reader-00000000-static"]',
                "keys: async () => []",
            )
            run_first = subprocess.run([node, "-e", sim_first_visit, sw_txt], capture_output=True, text=True, check=True)
            out_first = json.loads(run_first.stdout)
            self.assertTrue(out_first["skipped"])
            self.assertTrue(out_first["claimed"])
            self.assertEqual(out_first["posted"], [])

        # 5. CSS @layer cascade fixes: tool-page subnav, dossier 2-col grid, screen-only dark !important, safe-area toast
        tokens_css = (css_dir / "01-tokens.css").read_text(encoding="utf-8")
        layout_css = (css_dir / "03-layout.css").read_text(encoding="utf-8")
        comp_css = (css_dir / "04-components.css").read_text(encoding="utf-8")
        charts_css = (css_dir / "05-charts.css").read_text(encoding="utf-8")

        self.assertNotIn("body.tool-page .subnav-bar", tokens_css)
        self.assertGreater(
            layout_css.index("body.tool-page .subnav-bar { position: static; }"),
            layout_css.index(".subnav-bar {"),
        )
        self.assertNotIn(".dossier-dialog .kline-diag-grid", comp_css)
        self.assertGreater(
            charts_css.index(".dossier-dialog .kline-diag-grid"),
            charts_css.index(".kline-diag-grid {"),
        )
        self.assertIn("bottom: calc(72px + env(safe-area-inset-bottom, 0px));", comp_css)
        self.assertIn("@media screen {\n  [data-theme=\"dark\"] .verdict-card", comp_css)
        self.assertIn("@media screen {\n  #asset-news-index thead th { color: var(--ink) !important; }\n}", charts_css)
        self.assertIn("@media screen {\n  .market-report .data-table thead th", charts_css)

        # 6. app.js first-visit controller guard & offline-banner deduplication
        self.assertIn("const hadController = Boolean(navigator.serviceWorker.controller);", app_js)
        self.assertIn('data.type === "GIR_SW_UPDATED" && hadController', app_js)
        self.assertIn('aside[role="status"]', app_js)

        # 7. Every built page carries data-edition-id on <body> for #pwa-offline-banner
        for rel in ("index.html", "etfs.html", "screener.html", "charts.html", "channels.html", "guide.html", "scorecard.html", "archive.html", "reports/gold.html", "daily/gold-latest.html"):
            page_txt = (self.reader_dir / rel).read_text(encoding="utf-8")
            self.assertRegex(page_txt, r'<body\b[^>]*\bdata-edition-id="[^"]+"', f"Missing data-edition-id on {rel}")


if __name__ == "__main__":
    unittest.main()

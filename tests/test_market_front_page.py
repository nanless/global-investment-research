from datetime import datetime
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from scripts import market_risk_cards
from scripts.site_builder import market_front_page


class MarketFrontPageTests(TestCase):
    def setUp(self):
        self.formal = "2026-12-03T21:39:00+08:00"
        self.received = "2026-12-04T16:49:58+08:00"
        self.reports = {
            "a-share": (datetime.fromisoformat(self.received),
                        "2026-12-04-afternoon-a-share.html", "收盘与次一交易日验证"),
        }
        self.tape = {
            "observed_through": self.received,
            "markets": {"a-share": {"summary": "今日正式收盘", "quotes": [{
                "label": "上证指数", "value": 3618.689, "digits": 2, "unit": "点",
                "basis": "上交所日表", "change_pct": -1.24, "observed_at": "2026-12-04",
                "asset_id": "idx_sh000001", "source_ids": ["sse"],
            }]}},
            "sources": {"sse": {"url": "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/000001?select=date,close&begin=-6"}},
        }

    def test_current_report_and_quote_present_own_dates_and_stable_routes(self):
        page = market_front_page.render({"as_of": self.formal}, self.reports, self.tape)
        self.assertNotIn("2026-12-03", page)
        self.assertEqual(page.count("<h1"), 1)
        for marker in (self.received, 'datetime="2026-12-04"', "上交所日表", "3,618.69", "-1.24%",
                       "daily/a-share-latest.html", "research/2026-12-04-afternoon-a-share.html",
                       "asset_id=idx_sh000001", "close&amp;begin"):
            self.assertIn(marker, page)

    def test_newer_official_edition_supersedes_the_quote_panel(self):
        brief = {"as_of": self.received}
        self.assertEqual(market_front_page.render(brief, {}, self.tape), "")
        formal = market_front_page.render_formal(brief)
        self.assertIn(self.received, formal)
        self.assertIn('href="#sec-latest-dailies"', formal)
        self.assertNotIn('3,618.69', formal)

    def test_older_event_is_not_promoted_to_the_current_news_panel(self):
        evidence = {"as_of": self.formal, "research_cutoff": self.received,
                    "assets": [{"id": "idx_sh000001", "market": "a-share"}]}
        record = {"markets": ["a-share"], "exposures": [{"asset_id": "idx_sh000001"}]}
        evidence["events"] = [{**record, "title": "昨日观点", "available_at": self.formal},
                              {**record, "title": "今日事件", "available_at": self.received}]
        page = market_front_page.render(evidence, self.reports, self.tape)
        self.assertIn("今日事件", page)
        self.assertNotIn("昨日观点", page)

    def test_current_conditions_bind_archived_official_originals_without_mutating_ledgers(self):
        repo_root = Path(__file__).resolve().parents[1]
        live_equity = json.loads((repo_root / "equity/state/market_state.json").read_text(encoding="utf-8"))
        live_gold = json.loads((repo_root / "gold/data_snapshot.json").read_text(encoding="utf-8"))

        # Pin a 2026-12-03_1800 base ledger to test the archived 2026-12-05 official-original overlay independently of newer editions.
        dec3_equity = {
            "edition_id": "2026-12-03_1800",
            "as_of_cst": "2026-12-03T21:39:00+08:00",
            "rates_bonds_core": {"us_rates": {"us10y_pct": 5.07, "us10y_observation_date": "2026-12-02"}},
            "cross_market_linkages": {
                "crisis_correlation_brake": {
                    "vix_close": 18.38,
                    "vix_brake_threshold": 30,
                    "us10y_brake_pct": 5.25,
                    "hkma_agg_bal_brake_100m": 400,
                },
                "rates_fx_chain": {
                    "us10y_pct": 5.07,
                    "hkma_agg_bal_hkd_100m": 541.58,
                    "hkma_agg_bal_observation_date": "2026-12-03",
                },
            },
            "markets": {"us_stock": {}, "hk_stock": {}},
        }
        dec3_gold = {"us10y_pct": 5.07, "vix_close": 18.38}

        frozen = market_risk_cards.conditions(dec3_equity, dec3_gold)
        self.assertEqual(frozen["us10y"].reading, "5.07%")
        self.assertEqual(frozen["vix"].reading, "18.38")
        self.assertIn("2026-12-03", frozen["hkma_bal"].observation)

        live, vix_10d = market_risk_cards.current_conditions(repo_root, dec3_equity, dec3_gold)
        self.assertEqual(live["us10y"].reading, "5.01%")
        self.assertIn("2026-12-04 美国财政部官方日表", live["us10y"].observation)
        self.assertIn("par-yield-curve-rates-2026.csv", live["us10y"].source_url)
        self.assertEqual(live["vix"].reading, "21.67")
        self.assertIn("2026-12-04 Cboe 官方收盘，前一观察日 2026-12-03 收于 18.46", live["vix"].observation)
        self.assertIn("VIX_History.csv", live["vix"].source_url)
        self.assertTrue(vix_10d and vix_10d[-1]["date"] == "2026-12-04" and vix_10d[-1]["close"] == 21.67)
        self.assertEqual(live["hkma_bal"].reading, "540.36 亿港元")
        self.assertIn("2026-12-04 金管局公报收市余额", live["hkma_bal"].observation)
        self.assertIn("ms-20261204", live["hkma_bal"].source_url)

        # A newer formal edition (after 2026-12-05T17:48:00+08:00) must not be overridden by older analysis packets.
        if datetime.fromisoformat(live_equity["as_of_cst"]) > datetime.fromisoformat("2026-12-05T17:48:00+08:00"):
            live_frozen = market_risk_cards.conditions(live_equity, live_gold)
            live_cur, live_vix_10d = market_risk_cards.current_conditions(repo_root, live_equity, live_gold)
            self.assertEqual(live_cur["us10y"].reading, live_frozen["us10y"].reading)
            self.assertEqual(live_cur["vix"].reading, live_frozen["vix"].reading)
            self.assertIsNone(live_vix_10d)

        with tempfile.TemporaryDirectory() as tmp:
            bad_root = Path(tmp)
            mat_dir = bad_root / "research" / "current-analysis" / "materials"
            mat_dir.mkdir(parents=True)
            digest = "a" * 64
            (mat_dir / f"{digest}.gz").write_bytes(b"corrupted")
            (bad_root / "research" / "current-analysis" / "2026-12-05.json").write_text(
                json.dumps({
                    "research_cutoff": "2026-12-05T17:48:00+08:00",
                    "sources": {
                        "vix": {
                            "url": "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
                            "sha256": digest,
                            "received_at": "2026-12-05T17:00:00+08:00",
                        }
                    },
                }),
                encoding="utf-8",
            )
            fallback, fallback_10d = market_risk_cards.current_conditions(bad_root, dec3_equity, dec3_gold)
            self.assertEqual(fallback["vix"].reading, frozen["vix"].reading)
            self.assertIsNone(fallback_10d)
        self.assertEqual(live["us10y"].change_bp, -7.0)

    def test_post_edition_hkex_excerpt_181_funds_and_portal_wiring(self):
        from scripts import post_edition_evidence, screener_facts

        repo_root = Path(__file__).resolve().parents[1]
        equity = json.loads((repo_root / "equity/state/market_state.json").read_text(encoding="utf-8"))
        etf_doc = json.loads((repo_root / "equity/state/etf_universe.json").read_text(encoding="utf-8"))

        if equity.get("edition_id") != "2026-12-03_1800":
            _, _, _, live_bundle = post_edition_evidence.active_fund_inputs(repo_root, equity)
            self.assertIsNone(live_bundle)

        base_equity = {**equity, "edition_id": "2026-12-03_1800", "as_of_cst": "2026-12-03T21:39:00+08:00"}
        cutoff, inv, pcf_overrides, bundle = post_edition_evidence.active_fund_inputs(repo_root, base_equity)
        self.assertIsNotNone(bundle)
        hkex_q = bundle["site_evidence"]["hkex_quotations_20261204"]
        self.assertEqual(hkex_q["sha256"], "dcee59cc44f3e0bbbcd1d070dbf5525c66f1e3d71460928656032e40ef3d2dac")
        self.assertEqual((hkex_q["excerpt_start"], hkex_q["excerpt_end"]), (0, 2_559_999))
        self.assertEqual(len(hkex_q["segment_receipts"]), 14)
        self.assertEqual(hkex_q["matched_hk_stocks"], 75)
        self.assertEqual(hkex_q["matched_hk_etfs"], 16)

        rows = [dict(r) for r in etf_doc["etfs"]]
        screener_facts.apply_fund_ratings(
            rows, inv, cutoff, gold_locked=True,
            calendar_overrides=equity.get("calendar_overrides"), root=repo_root,
            sse_primary_overrides=pcf_overrides,
        )
        rated_codes = sorted(r["code"] for r in rows if r["rating_status"] != "pending")
        self.assertEqual(rated_codes, ["03152", "513970", "513980"])
        by_code = {r["code"]: r for r in rows}
        for v_code in ("VT", "VXUS", "VGK", "VWO"):
            self.assertEqual(by_code[v_code]["rating_status"], "pending")
            self.assertIn("2026-12-02", by_code[v_code]["rating_detail"])
        self.assertEqual(
            sum(1 for r in rows if (r.get("fund_assessment") or {}).get("verified_close")),
            171,
        )
        cov_html = post_edition_evidence.render_fund_coverage_panel(
            bundle, calendar_overrides=equity.get("calendar_overrides"), repo_root=repo_root,
        )
        self.assertIn('id="etf-primary-evidence-summary"', cov_html)
        self.assertIn("0/4 计入 12-04 同日净值覆盖", cov_html)
        self.assertIn("-0.82%", cov_html)
        self.assertIn("-1.42%", cov_html)
        self.assertIn("513980", cov_html)
        self.assertIn("159509", cov_html)
        self.assertNotIn("12-07 盘前", cov_html)
        self.assertNotIn("开盘前披露", cov_html)
        self.assertNotIn("下一交易日盘前", cov_html)
        site_html = post_edition_evidence.render_site_evidence_panel(
            bundle, calendar_overrides=equity.get("calendar_overrides"), repo_root=repo_root,
        )
        self.assertIn('id="post-cutoff-primary-evidence"', site_html)
        self.assertIn("0–2,559,999", site_html)
        for token in ("593", "138", "rfx-sp-quot.json", "VT", "VXUS", "VGK", "VWO", "0/4"):
            self.assertIn(token, cov_html)
            self.assertIn(token, site_html)

    def test_raw_archive_disclosure_preserves_locked_manifest_and_marks_five_gaps(self):
        from scripts import post_edition_evidence

        repo_root = Path(__file__).resolve().parents[1]
        audit = post_edition_evidence.load_raw_archive_audit(repo_root)
        self.assertEqual(
            audit["manifest_sha256"],
            "15bfdc235f0a301fdfb1a37eb57efad2b27c6a06dff5a8f7ca65c48b154b7d94",
        )
        self.assertEqual(audit["backfilled_verified_gz_count"], 138)
        self.assertGreaterEqual(audit["materials_total_gz_count"], 593)
        self.assertEqual(audit["missing_count"], 5)

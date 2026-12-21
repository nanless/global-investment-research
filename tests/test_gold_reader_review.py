import json
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from gold.edition_validation import BEIJING, vix_quote_status
from gold.entry_rules import CURRENT_RULES, LEGACY_RULES
from scripts import build_site, gold_reader_review as review, report_corrections
from scripts.models_v2.commodity_state_engine import verify_gold_four_gates


ROOT = Path(__file__).resolve().parents[1]


class GoldReaderReviewTest(unittest.TestCase):
    def test_gold_rally_overlay_cannot_change_without_new_reader_review(self):
        with patch.object(review, "_RALLY_LEAD", review._RALLY_LEAD.replace("3,663.04", "3,863.04")):
            with self.assertRaisesRegex(ValueError, "正文与独立复核版本不符"):
                review.reviewed_daily_markdown(review.GOLD_RALLY_SLUG, "正文")

    def test_three_disputed_rules_match_the_model_and_reader_surfaces(self):
        gold = json.loads((ROOT / "gold/data_snapshot.json").read_bytes())
        gold.update(edition_id=review.REVIEW_EDITION, dfii10_fred_official_pct=2.85,
                    dfii10_20d_peak_pct=3.10, us2y_pct=4.59, effr_pct=3.89,
                    spread_2y_ff_bp=70, vix_live=None, vix_close=54,
                    vix_10d_session_closes=[{"close": 60}, {"close": 54}])
        model = verify_gold_four_gates(gold, repo_root=ROOT, enforce_freshness=False)
        self.assertEqual([g["passed"] for g in model["gates"][:3]], [False, False, False])
        self.assertEqual(CURRENT_RULES.gate_results(2.85, Decimal("70"), True,
                                                   CURRENT_RULES.vix_passes(54, 60), False),
                         (False, False, False, False))
        self.assertTrue(LEGACY_RULES.vix_passes(54, 60))
        self.assertFalse(CURRENT_RULES.vix_passes(35, 40))
        self.assertTrue(CURRENT_RULES.vix_passes(34.99, 40))
        summary = review.render_gold_rule_summary(review.REVIEW_EDITION)
        for page in (review.render_gold_master_review(gold),
                     build_site._render_wallet_calculator(gold, {}),
                     report_corrections.correct_report_html("gold-2026-12-02-1800", "首发正文")):
            self.assertIn(summary, page)
        self.assertNotIn("低于 35", review.render_gold_rule_summary("2026-11-30_1800"))
        self.assertEqual(review.render_gold_rule_summary("2026-12-02_1800_r0"), "")
        self.assertEqual(review.render_gold_rule_summary("2026-12-02_1800_r1"), "")
        self.assertIn("data-gold-rule-version", review.render_gold_rule_summary("2026-12-02_1800_r2"))

    def test_wallet_follows_the_master_baseline_and_retains_the_original(self):
        snap = {"edition_id": review.REVIEW_EDITION, "sge_au9999_day_rmb": 773.80}
        page = review.render_gold_master_review(snap)
        self.assertIn("5,297–8,140", page)
        self.assertIn("12,145–14,729", page)
        self.assertIn("查看 12 月 2 日首发手册", page)
        later = review.render_gold_master_review(
            {**snap, "sge_au9999_day_rmb": 800, "edition_id": "2026-12-03_0730"},
            "711–733 元/克，660–680 元/克",
        )
        self.assertIn("8,375–11,125", later)
        self.assertIn("15,000–17,500", later)
        # Keep the four original paragraphs from 50b6bb8, independent of later master editions.
        original = (ROOT / "tests/fixtures/gold-master-2026-12-02-excerpts.md").read_text(encoding="utf-8")
        corrected = review.reviewed_master_markdown(original, snap)
        self.assertIn("5,297 到 8,140", corrected)
        self.assertIn("12,145 到 14,729", corrected)
        self.assertNotIn("或已降息 `≥25bp`", corrected)
        self.assertIn("或已降息 `≥25bp`", original)
        self.assertIn("基准 800 元/克", review.reviewed_master_markdown(
            original, {**snap, "sge_au9999_day_rmb": 800},))

    def test_old_master_budgets_are_history_even_when_todays_gate_is_closed(self):
        from scripts import lint_site
        for spacing in ("", " "):
            order = ("空仓或轻仓者仅限在左侧实物黄金底仓上限" + spacing + "3.51%" + spacing
                     + "内分3批限价承接低费实物黄金" + spacing + "ETF")
            raw = json.dumps({"actions": ["10万元家庭资产的底仓上限为3,510元，已持部分先扣除。",
                                           order, "当前过一关 1/4"]}, ensure_ascii=False)
            text = review.historical_master_prose(raw)
            actions = json.loads(text)["actions"]
            self.assertIn("3,510元，仅供复盘", actions[0])
            self.assertIn("3.51%，该额度已到期", actions[1])
            self.assertNotIn("限价承接", text)
            self.assertIn("基准日过一关", text)
            doc = lint_site.parse_html_file("reports/gold.html", Path("gold.html"), "<p>" + actions[1] + "</p>")
            errors = []
            lint_site._check_gold_tier0_mutex(doc, errors)
            self.assertEqual(errors, [])
            self.assertIn(order, raw)
        self.assertIn("../daily/gold-latest.html", review.master_as_of_notice({"as_of_short": "上期"}))

    def test_current_master_wallet_uses_its_own_price_precision(self):
        manuscript = (ROOT / "gold" / review.MASTER_TITLE).read_text(encoding="utf-8")
        snapshot = json.loads((ROOT / "gold/master_snapshot.json").read_bytes())
        visible = review.reviewed_master_markdown(manuscript, snapshot)
        self.assertNotIn("或已降息 `≥25bp`", visible)
        basis = Decimal(str(snapshot["sge_au9999_day_rmb"]))
        # The revised stress example now cites the actual close, including cents.
        self.assertIn(f"{basis:.2f}元/克", visible)
        for lo, hi in ((711, 733), (660, 680)):
            start, end = review.loss_range(Decimal("100000"), basis, lo, hi)
            self.assertIn(f"{lo}–{hi}元/克，账面损失约{start:,}至{end:,}元", visible)

    def test_review_checks_rank_populations_and_same_minute_close(self):
        row = json.loads((ROOT / "gold/reader_reviews" / (review.REVIEW_EDITION + ".json")).read_bytes())
        a, b = row["shfe_rank_totals"]
        self.assertEqual(review.rank_changes(a["au2702"], b["au2702"]), (-5160, -3894))
        self.assertEqual(review.rank_changes(a["ag2702"], b["ag2702"]), (-4787, -2851))
        html = review.render_gold_daily_review("gold-2026-12-02-1800", "首发正文")
        self.assertIn("<td>+3.38</td><td>776.82</td>", html)
        self.assertIn("771.98", html)
        self.assertIn("全日成交量加权", html)
        self.assertIn("平仓时间、成本或盈亏", html)
        self.assertTrue(html.endswith("首发正文"))
        self.assertEqual(review.render_gold_daily_review("gold-2026-12-02-1130", "原稿"), "原稿")

    def test_december_3_rally_opens_the_report_body(self):
        source = ROOT / "gold/daily/2026-12-03_1800_晚报_黄金深度研报.md"
        manuscript = source.read_text(encoding="utf-8")
        updated = review.reviewed_daily_markdown(review.GOLD_RALLY_SLUG, manuscript)
        self.assertEqual(review.reviewed_daily_markdown("gold-2026-12-03-1130", manuscript), manuscript)
        renderer = build_site.load_renderers().gold_daily
        title, meta, raw_html, _ = renderer.md_to_html(
            build_site.normalize_relative_md_links(updated), docx_mode=False,
        )
        html, _, _ = build_site.sanitize_and_extract_toc(
            raw_html, base_prefix="../", slug_map={}, ctx_market="gold",
        )
        self.assertIn("现货金为何半小时涨 1.44%", title)
        self.assertEqual(meta["as_of_short"], "2026-12-03 21:33")
        self.assertIn("国际现货金半小时涨 1.44%", meta["summary"])
        section = html[html.index("第一部分｜现货黄金为什么急涨"):html.index("今晚两条信号与两条噪音")]
        self.assertRegex(section, r"</h2>\s*<p><strong>最符合当时行情的解释是避险需求走强")
        for evidence in ("3,715.90", "4.83%", "22:48", "22:54", "3,775.21", "21:30", "20261749.pdf"):
            self.assertIn(evidence, section)
        self.assertIn('href="../research/2026-12-03-gold-1800-intraday-news.html"', section)
        for evidence in ("3,846.33", "183 美元", "82 美元", "综合估值为中性", "下一交易日的独立行情检验",
                         "12 月 2 日完整收盘", "3,733.27", "105.04", "2.95%", "三未信安风险提示公告"):
            self.assertIn(evidence, section)

    def test_vix_window_and_quote_are_independent(self):
        t = datetime(2026, 12, 2, 18, 0)
        self.assertEqual(vix_quote_status(t, None, None, {}),
                         {"in_session": True, "quote_available": False, "age_minutes": None, "qualified": False})
        self.assertTrue(vix_quote_status(t, datetime(2026, 12, 2, 17, 30), 20, {})["qualified"])
        stale = vix_quote_status(t, datetime(2026, 12, 2, 17, 29), 20, {})
        self.assertEqual((stale["in_session"], stale["quote_available"], stale["age_minutes"], stale["qualified"]),
                         (True, True, 31, False))
        self.assertFalse(vix_quote_status(datetime(2026, 12, 2, 11, 30), None, None, {})["in_session"])

    def test_auction_and_free_publication_across_independent_dst_transitions(self):
        for day, expected, free_by_review in (
            (date(2026, 12, 2), ("21:00", "22:00", "18:30", "23:00", "08:00"), False),
            (date(2026, 6, 2), ("20:00", "21:00", "17:30", "22:00", "07:00"), True),
            (date(2026, 3, 23), ("20:00", "21:00", "18:30", "23:00", "08:00"), False),
        ):
            next_review = datetime(day.year, day.month, day.day + 1, 7, 30, tzinfo=BEIJING)
            times = review.release_schedule(day, next_review)
            self.assertEqual(tuple(times[key].strftime("%H:%M") for key in (
                "sofr_approx", "effr_approx", "lbma_am_auction", "lbma_pm_auction", "lbma_free_from")), expected)
            self.assertEqual(times["free_window_at_review"], free_by_review)

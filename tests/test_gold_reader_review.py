import json
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from gold.edition_validation import BEIJING, vix_quote_status
from gold.entry_rules import CURRENT_RULES, LEGACY_RULES
from scripts import build_site, gold_reader_review as review, report_corrections
from scripts.models_v2.commodity_state_engine import verify_gold_four_gates


ROOT = Path(__file__).resolve().parents[1]


class GoldReaderReviewTest(unittest.TestCase):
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
        original = (ROOT / "gold" / review.MASTER_TITLE).read_text(encoding="utf-8")
        corrected = review.reviewed_master_markdown(original, snap)
        self.assertIn("5,297 到 8,140", corrected)
        self.assertIn("12,145 到 14,729", corrected)
        self.assertNotIn("或已降息 `≥25bp`", corrected)
        self.assertIn("或已降息 `≥25bp`", original)
        self.assertIn("基准 800 元/克", review.reviewed_master_markdown(
            original, {**snap, "sge_au9999_day_rmb": 800},))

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

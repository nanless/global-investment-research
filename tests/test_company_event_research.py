import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import company_event_research as book
from scripts import company_research_sources as sources


class CompanyEventResearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / book.STATE).mkdir(parents=True)
        self.cn = "a-share:601398"
        self.hk = "hk-stock:01398.HK"
        self.outside = "us-stock:ABC"
        self.roster = {
            k: dict(market=k.split(":")[0], code=k.split(":")[1], name=k,
                    moat="业务资料", updated_at="2026-11-27")
            for k in (self.cn, self.hk, self.outside)
        }
        self.write(book.DOSSIERS, {"dossiers": self.roster})
        self.write(book.MARKET, {"cross_market_linkages": {"ah_premium_radar": {
            "benchmarks": [{"a": "601398", "h": "01398.HK"}]}}})
        self.old = {"policy_briefs": [], "events": [{
            "event_id": "pmi", "title": "制造业调查待公布", "expected_consensus": "等待统计局公布",
            "source_url": "https://www.stats.gov.cn/", "category": "macro_data",
            "affected_markets": ["a_share"], "date_cst": "2026-11-30", "time_cst": "09:30",
            "date_precision": "exact"}]}
        self.revised = json.loads(json.dumps(self.old))
        self.revised["events"][0]["title"] = "制造业调查修订排期"
        self.write(book.CALENDAR, self.revised)
        with patch.object(book, "now", return_value="2026-11-30T10:00:00+08:00"):
            book.sync(self.root)

    def write(self, relative, value):
        (self.root / relative).write_text(json.dumps(value))

    def event(self, status, detail, public):
        return dict(event_id="official_pmi", title="制造业调查", detail=detail, status=status,
                    category="宏观", markets=["a-share"], securities=[],
                    source_url="https://www.stats.gov.cn/", public_at=public,
                    published_on=public[:10])

    def test_security_membership_only_after_observation_and_common_issuer(self):
        self.assertEqual(book.company_view(self.root, "2026-11-30T09:59:59+08:00"), {})
        current = book.company_view(self.root, "2026-11-30T02:00:00Z")
        self.assertEqual(current[self.hk]["issuer_id"], current[self.cn]["issuer_id"])
        self.assertIsNone(current[self.outside]["sector"])
        self.assertEqual(current[self.outside]["exposures"], [])
        with self.assertRaises(ValueError):
            book.company_view(self.root, "2026-11-30")
        self.write(book.DOSSIERS, {"dossiers": {k: v for k, v in self.roster.items() if k != self.hk}})
        with patch.object(book, "now", return_value="2026-11-30T11:00:00+08:00"):
            book.sync(self.root)
        self.assertNotIn(self.hk, book.company_view(self.root))
        self.assertIn(self.hk, book.company_view(self.root, "2026-11-30T10:30:00+08:00"))
        book.validate(self.root)

    def test_archive_import_after_current_sync_and_idempotent_replay(self):
        archived = [("2026-11-26T10:00:00+08:00", "git:a", self.old),
                    ("2026-11-27T10:00:00+08:00", "git:b", self.revised)]
        with patch.object(book, "archived_calendars", return_value=archived):
            book.sync(self.root, history=True)
            first = (self.root / book.EVENTS).read_bytes()
            book.sync(self.root, history=True)
            self.assertEqual((self.root / book.EVENTS).read_bytes(), first)
        self.assertFalse(book.event_view(self.root, "2026-11-26T09:59:00+08:00"))
        result = book.event_view(self.root, "2026-11-27T09:59:00+08:00")[0]
        self.assertEqual((result["title"], result["status"]), ("制造业调查待公布", "已排期"))
        self.assertEqual(book.event_view(self.root)[0]["title"], "制造业调查修订排期")

    def test_archived_roster_does_not_backfill_later_company_evidence(self):
        sec = dict(sector="银行", sector_basis="issuer_evidence", sector_observed_on="2026-11-30",
                   sector_source_url="https://www.swsresearch.com/", sector_source="指数成分")
        with patch.object(book, "now", return_value="2026-11-30T12:00:00+08:00"):
            book.apply(self.root, {"companies": {self.cn: sec}})
        old_market = {"cross_market_linkages": {"ah_premium_radar": {"benchmarks": []}}}
        snapshots = [("2026-11-25T18:30:00+08:00", "git-stock:early", self.roster, old_market),
                     ("2026-11-26T18:30:00+08:00", "git-stock:link", self.roster,
                      book.load(self.root, book.MARKET))]
        with patch.object(book, "archived_companies", return_value=snapshots):
            book.sync(self.root, company_history=True)
            before = (self.root / book.COMPANIES).read_bytes()
            book.sync(self.root, company_history=True)
            self.assertEqual(before, (self.root / book.COMPANIES).read_bytes())
        early = book.company_view(self.root, "2026-11-25T18:30:00+08:00")
        later = book.company_view(self.root, "2026-11-28T08:00:00+08:00")
        self.assertEqual(early[self.hk]["issuer_id"], self.hk)
        self.assertEqual(later[self.hk]["issuer_id"], self.cn)
        self.assertIsNone(later[self.cn]["sector"])
        self.assertEqual(book.company_view(self.root)[self.cn]["sector"], "银行")

    def test_project_capture_vs_public_time_no_result_before_announcement(self):
        first = self.event("已排期", "时间已排定", "2025-12-25T09:30:00+08:00")
        last = self.event("已公布", "实际值49.4%", "2026-11-30T09:30:00+08:00")
        with patch.object(book, "now", return_value="2026-11-30T19:00:00+08:00"):
            book.apply(self.root, {"events": [first]})
        with patch.object(book, "now", return_value="2026-11-30T19:01:00+08:00"):
            book.apply(self.root, {"events": [last]})
        def visible(t, clock):
            return {e["event_id"]: e for e in book.event_view(self.root, t, clock=clock)}
        self.assertNotIn("official_pmi", visible("2026-11-30T09:31:00+08:00", "project"))
        self.assertEqual(visible("2026-11-30T09:29:59+08:00", "public")["official_pmi"]["status"], "已排期")
        self.assertEqual(visible("2026-11-30T01:30:00Z", "public")["official_pmi"]["status"], "已公布")
        self.assertEqual(visible("2026-11-30T19:00:30+08:00", "project")["official_pmi"]["status"], "已排期")
        self.assertEqual(visible("2026-11-30T19:01:00+08:00", "project")["official_pmi"]["source_kind"], "研究员核查原件")

        routed = book.record_history(self.root, "official_pmi", kind="event", clock="public",
                                     cutoff="2026-11-30T09:29:59+08:00")
        self.assertEqual([r["status"] for r in routed], ["已排期"])
        self.assertEqual(len(book.record_history(self.root, "official_pmi", kind="event")), 2)
        with self.assertRaisesRegex(ValueError, "留存时间"):
            book.record_history(self.root, self.cn, kind="company", clock="public")

    def test_invalid_event_rolls_back_related_company_and_rejects_forged_time(self):
        previous = [(self.root / p).read_bytes() for p in (book.COMPANIES, book.EVENTS)]
        exposure = dict(label="息差", detail="报告分项", source_url="https://www.icbc.com.cn/",
                        period_end="2026-09-30")
        invalid = self.event("已公布", "未来", "2027-01-01T00:00:00+08:00")
        with patch.object(book, "now", return_value="2026-11-30T12:00:00+08:00"):
            with self.assertRaisesRegex(ValueError, "晚于"):
                book.apply(self.root, {"companies": {self.cn: {"exposures": [exposure]}}, "events": [invalid]})
            invalid["available_at"] = "2026-01-01T00:00:00+08:00"
            with self.assertRaisesRegex(ValueError, "不可覆盖"):
                book.apply(self.root, {"events": [invalid]})
        self.assertEqual([(self.root / p).read_bytes() for p in (book.COMPANIES, book.EVENTS)], previous)
        with self.assertRaisesRegex(ValueError, "来源"):
            book.apply(self.root, {"companies": {self.cn: dict(sector="银行", sector_basis="issuer_evidence",
                                                                sector_source_url="http://example.com")}})

    def test_sector_refresh_survives_one_failed_route_and_blocks_ambiguous_members(self):
        def fixture(market, code, date):
            if market == "a-share" and code == "801780":
                return [("601398", date, "https://www.swsresearch.com/")]
            if code == "XLK":
                raise OSError("upstream unavailable")
            return []
        with patch.object(sources, "members", side_effect=fixture), patch("sys.stderr", new_callable=io.StringIO):
            result = sources.fetch_memberships(set(self.roster), "2026-11-30")
        self.assertEqual(set(result), {self.cn})
        self.assertEqual(result[self.cn]["sector"], "银行")
        with patch.object(sources, "members", return_value=[("601398", "2026-11-30", "https://example.com/")]):
            with self.assertRaisesRegex(ValueError, "多个行业"):
                sources.fetch_memberships(set(self.roster), "2026-11-30")

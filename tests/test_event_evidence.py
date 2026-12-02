from datetime import date, datetime
import json
import unittest
from unittest.mock import patch

from scripts.gir_core.events import cutoff_time, document_visible, policy_news, scheduled_events
from scripts.models_v2.hk_state_engine import _classify_hk_news_and_events
from scripts.models_v2.news_liquidity_engine import classify_single_news_item
from scripts.models_v2.us_news_liquidity_engine import classify_us_news_item
from scripts.patch_state_dbs import _append_event_records
from scripts.review_evidence import _published_policy_brief, _reviewable_policy_briefs
from scripts.news_candidates import collect_candidates
from scripts.realtime_monitor import NewsItem, RESEARCH_FEED_SOURCES, parse_rss_xml, poll_all_feeds


DAY = date(2026, 12, 2)
MORNING = "2026-12-02T11:30:00+08:00"
EVENING = "2026-12-02T18:00:00+08:00"


def event(**overrides):
    return {
        "event_id": "hk-approval",
        "revision": 1,
        "headline": "监管机构批准新一批游戏版号",
        "summary": "监管机构官网发布本期获批名单",
        "date_cst": DAY.isoformat(),
        "source_url": "https://example.com/announcement",
        "source_kind": "authority",
        "status": "confirmed",
        "affected_markets": ["hk_stock"],
        "published_at": "2026-12-02T10:00:00+08:00",
        "received_at": "2026-12-02T10:03:00+08:00",
        **overrides,
    }


class EventEvidenceTest(unittest.TestCase):
    def test_feed_leads_keep_publication_precision_and_coverage(self):
        stamps = iter(datetime.fromisoformat(x) for x in ("2026-12-02T13:00:00+08:00", EVENING))
        lead = NewsItem("fed_press", "议息日程", "", datetime.fromisoformat(MORNING).timestamp(),
                        "https://www.federalreserve.gov/newsevents.htm", date_only=True, is_official=True)
        result = collect_candidates(
            sources={"fed_press", "hkex_rss"}, poll=lambda **kwargs: ([lead, lead], {"hkex_rss": "Unavailable"}),
            since=datetime.fromisoformat("2026-12-02T12:00:00+08:00"),
            clock=lambda: next(stamps),
        )
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["publication_date"], "2026-12-02")
        self.assertNotIn("published_at", result["candidates"][0])
        self.assertEqual(result["sources"][1]["state"], "取数失败")

    def test_research_feeds_do_not_enter_alert_polling(self):
        names = {entry[0] for entry in RESEARCH_FEED_SOURCES}
        with patch("scripts.realtime_monitor._fetch_one_feed",
                   side_effect=lambda spec, *_, **kw: (spec[0], [], None)) as fetch:
            self.assertEqual(poll_all_feeds(sources_filter=names), ([], {}))
            fetch.assert_not_called()
            result = collect_candidates(sources=names)
        self.assertEqual({call.args[0][0] for call in fetch.call_args_list}, names)
        self.assertTrue(all(call.kwargs == {"rss_limit": None} for call in fetch.call_args_list))
        self.assertEqual({row["name"] for row in result["sources"]}, names)

    def test_research_feed_archive_and_midnight_date_precision(self):
        entries = "".join(
            f"<item><title>Release {i}</title><link>https://www.bis.org/{i}</link>"
            "<pubDate>2026-12-02T00:00:00Z</pubDate></item>"
            for i in range(21)
        )
        raw = f"<rss><channel>{entries}</channel></rss>".encode()
        self.assertEqual(len(parse_rss_xml(raw, "bis_press", is_official=True)), 20)
        rows = parse_rss_xml(raw, "bis_press", is_official=True, limit=None)
        self.assertEqual(len(rows), 21)
        self.assertTrue(all(item.date_only for item in rows))

    def test_revisions_are_append_only_and_visible_at_receipt(self):
        calendar = {"as_of_cst": EVENING}
        original = event()
        correction = event(
            revision=2, status="withdrawn",
            published_at="2026-12-02T14:00:00+08:00",
            received_at="2026-12-02T14:10:00+08:00",
        )
        self.assertEqual(_append_event_records(calendar, [original, correction]), 2)
        self.assertEqual(_append_event_records(calendar, [original]), 0)
        self.assertEqual([x["revision"] for x in policy_news(calendar, MORNING)], [1])
        self.assertEqual(policy_news(calendar, EVENING), [])
        self.assertEqual(list(_reviewable_policy_briefs(json.dumps({
            **calendar, "policy_briefs": [],
        }))), ["event:hk-approval:2"])
        with self.assertRaises(ValueError):
            _append_event_records(calendar, [event(summary="覆盖已登记记录")])

    def test_reporter_cannot_retract_an_authority_release(self):
        report = event(
            revision=2, status="denied", source_kind="reporter",
            published_at="2026-12-02T14:00:00+08:00",
            received_at="2026-12-02T14:10:00+08:00",
        )
        for rows in ([event(), report], [report, event()]):
            self.assertEqual(policy_news({"event_records": rows}, EVENING)[0]["revision"], 1)

    def test_embargo_does_not_revive_an_older_revision(self):
        original = event(available_at="2026-12-02T17:00:00+08:00")
        correction = event(
            revision=2, status="withdrawn",
            published_at="2026-12-02T12:00:00+08:00",
            received_at="2026-12-02T12:10:00+08:00",
        )
        calendar = {"as_of_cst": EVENING}
        _append_event_records(calendar, [original, correction])
        self.assertFalse(policy_news(calendar, EVENING))
        self.assertEqual(policy_news(calendar, EVENING, include_inactive=True)[0]["revision"], 2)

    def test_replay_only_reads_advance_schedules_already_known(self):
        announced = {"date_cst": "2026-12-04", "announced_at": "2026-12-02T10:00:00+08:00"}
        tomorrow = {"date_cst": "2026-12-04", "announced_at": "2026-12-02T13:00:00+08:00"}
        unversioned = {"date_cst": "2026-12-05"}
        calendar = {"as_of_cst": EVENING, "events": [announced, tomorrow, unversioned]}
        self.assertEqual(scheduled_events(calendar, MORNING), [announced])
        self.assertEqual(scheduled_events(calendar, EVENING), calendar["events"])
        self.assertEqual(scheduled_events({"events": [unversioned]}, EVENING), [])

    def test_visible_event_requires_same_source_check_as_a_news_brief(self):
        raw = json.dumps({"as_of_cst": EVENING, "policy_briefs": [], "event_records": [event()]})
        records = _reviewable_policy_briefs(raw)
        record = records["event:hk-approval:1"]
        self.assertTrue(_published_policy_brief(record))
        self.assertEqual(record["source_url"], event()["source_url"])

    def test_repeated_headlines_do_not_multiply_legacy_news(self):
        row = {"headline": "油运受阻", "date_cst": DAY.isoformat()}
        calendar = {"as_of_cst": EVENING, "policy_briefs": [row, row]}
        self.assertEqual(len(policy_news(calendar, EVENING)), 1)
        self.assertEqual(policy_news(calendar, MORNING), [])

    def test_retrieval_time_matters_for_same_day_document(self):
        self.assertFalse(document_visible({"at": DAY.isoformat()}, cutoff_time(MORNING)))
        self.assertTrue(document_visible(
            {"published_at": "2026-11-30"}, cutoff_time(EVENING)
        ))
        self.assertFalse(document_visible(
            {"filed": "2026-12-02", "precision": "day"},
            cutoff_time("2026-12-03T00:10:00+08:00"),
        ))
        self.assertFalse(document_visible({
            "at": "2026-11-30", "received_at": "2026-12-04T11:00:00+08:00",
        }, cutoff_time(EVENING)))
        self.assertFalse(document_visible({
            "at": "2026-12-02T11:00:00+08:00",
            "received_at": "2026-12-02T11:31:00+08:00",
        }, cutoff_time(MORNING)))

    def test_hong_kong_actions_distinguish_facts(self):
        cases = [
            ("监管机构批准游戏版号，相关游戏获准上线", "HK_CN_GAMING_LICENSE_ADSPEND", 0.75),
            ("监管机构暂停游戏版号审批，相关游戏暂缓上线", "HK_CN_GAMING_LICENSE_ADSPEND", -0.75),
            ("监管机构决定不予批准本轮游戏版号", "HK_CN_GAMING_LICENSE_ADSPEND", -0.75),
            ("本轮游戏版号尚未获批", "HK_CN_GAMING_LICENSE_ADSPEND", None),
            ("公司确认已执行回购注销", "HK_BUYBACK_CANCELLATION_WAVE", 0.45),
            ("公司否认已执行回购注销", "HK_BUYBACK_CANCELLATION_WAVE", None),
        ]
        for title, node, wanted in cases:
            with self.subTest(title=title):
                item = event(headline=title, summary=title, impact_tier="P1")
                shocks = _classify_hk_news_and_events(
                    {"event_records": [item]}, DAY, cutoff=EVENING,
                )[0]
                self.assertEqual(next((s["intensity"] for s in shocks if s["node_id"] == node), None), wanted)

    def test_only_public_confirmed_release_has_measurable_surprise(self):
        fields = {"unit": "bp", "period": "2026-12"}
        estimate = {**fields, "value": 25, "available_at": "2026-12-02T09:00:00+08:00",
                    "source_url": "https://example.com/expectation"}
        item = event(actual={**fields, "value": 50}, expectation=estimate)
        visible = policy_news({"event_records": [item]}, MORNING)
        self.assertEqual(visible[0]["surprise"], 25)
        revised = {**item, "expectation": {**estimate, "received_at": EVENING}}
        self.assertIsNone(policy_news({"event_records": [revised]}, MORNING)[0]["surprise"])
        late_actual = {**item, "actual": {**item["actual"], "received_at": EVENING}}
        self.assertIsNone(policy_news({"event_records": [late_actual]}, MORNING)[0]["surprise"])
        visible = policy_news({"event_records": [{**item, "source_kind": "reporter"}]}, MORNING)
        self.assertEqual(visible[0]["status"], "rumor")
        self.assertIsNone(visible[0]["surprise"])
        item["headline"] = "霍尔木兹海峡运输受阻"
        result = classify_single_news_item({**item, "status": "rumor"}, DAY)
        self.assertTrue(result[0])
        self.assertTrue(all(shock["vol_only"] for shock in result[0]))

    def test_shipping_warning_interruption_and_recovery(self):
        values = []
        for title in ("霍尔木兹海峡航运警报", "霍尔木兹海峡通航中断", "霍尔木兹海峡恢复通航"):
            row = event(headline=title, summary="", impact_tier="P1")
            shocks = classify_single_news_item(row, DAY)[0]
            shock = next(s for s in shocks if s["node_id"] == "GLOBAL_SHIPPING_CHOKEPOINT")
            values.append((shock["intensity"], shock["vol_only"]))
        self.assertEqual(values, [(0.45, True), (0.85, False), (-0.75, False)])

    def test_us_inflation_factor_uses_the_same_period_pre_release_expectation(self):
        item = event(
            headline="美国 CPI 同比公布", summary="", region="US", indicator="us_cpi",
            impact_tier="P1", actual={"value": 2.8, "period": "2026-11", "unit": "pct"},
        )
        vals = []
        for expected in (2.5, 3.1):
            estimate = {"value": expected, "unit": "pct", "period": "2026-11",
                        "available_at": "2026-12-02T09:00:00+08:00",
                        "source_url": "https://example.com/expectation"}
            shocks = classify_us_news_item({**item, "expectation": estimate}, DAY)[0]
            signal = next(row for row in shocks if row["node_id"] == "US_INFLATION_STICKINESS")
            vals.append(signal["intensity"])
        self.assertEqual(vals, [0.75, -0.75])


if __name__ == "__main__":
    unittest.main()

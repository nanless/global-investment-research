from datetime import date, datetime
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.gir_core.events import (cutoff_time, document_visible, event_record_error, event_source_valid, policy_news,
                                    scheduled_events, source_document_url)
from scripts.models_v2.hk_state_engine import _classify_hk_news_and_events
from scripts.models_v2.news_liquidity_engine import classify_single_news_item
from scripts.models_v2.us_news_liquidity_engine import classify_us_news_item
from scripts.patch_state_dbs import _append_event_records, _validate_policy_calendar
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
        "source_url": "https://www.nppa.gov.cn/bsfw/jggs/yxspjg/202612/content.html",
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

    def test_atom_update_only_is_not_a_publication_and_malformed_feed_is_not_an_empty_window(self):
        versions = (
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>美联储正式公告</title>'
            '<id>urn:fed:versioned</id><link href="https://www.federalreserve.gov/newsevents/notice.htm"/>'
            '<updated>2026-12-02T04:05:00Z</updated><summary>修订后的原文</summary></entry></feed>'
        ).encode()
        responses = {"federalreserve.gov": versions, "www.gov.cn": b'{"message":"overloaded","code":503}',
                     "www.csrc.gov.cn": b'{"data":{"results":[]}}',
                     "api-one-wscn.awtmt.com": b'{"code":503,"data":{"items":[]}}'}
        with patch("scripts.realtime_monitor._http_get_bytes", side_effect=lambda url, **kw:
                   next(raw for host, raw in responses.items() if host in url)):
            result = collect_candidates(
                sources={"fed_press", "gov_yaowen", "csrc_json", "wscn_global"}, since=cutoff_time(MORNING),
                clock=iter((cutoff_time(EVENING), cutoff_time("2026-12-02T18:00:05+08:00"))).__next__,
            )
        self.assertEqual({row["name"]: row["state"] for row in result["sources"]}, {
            "fed_press": "取得线索", "gov_yaowen": "取数失败", "csrc_json": "没有符合时窗的线索", "wscn_global": "取数失败",
        })
        row, = result["candidates"]
        self.assertNotIn("published_at", row)
        self.assertNotIn("publication_date", row)
        self.assertEqual(row["time_precision"], "unknown")
        self.assertEqual(row["source_item_id"], "urn:fed:versioned")
        self.assertEqual(row["updated_at"], "2026-12-02T04:05:00+00:00")
        self.assertNotEqual(row["available_for_review_at"], row["updated_at"])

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

    def test_late_withdrawal_shadows_matching_legacy_news_and_schedule_at_receipt(self):
        legacy = {"id": "hk-approval", "headline": "旧游戏许可标题", "date_cst": DAY.isoformat(),
                  "time_cst": "09:30", "received_at": "2026-12-02T09:20:00+08:00"}
        schedule = {"event_id": legacy["id"], "date_cst": "2026-12-10", "time_cst": "09:00",
                    "announced_at": "2026-12-02T09:30:00+08:00"}
        withdrawal = event(status="withdrawn", published_at="2026-12-02T11:00:00+08:00",
                           received_at="2026-12-02T11:30:00+08:00")
        earlier = "2026-12-02T11:29:59.999999+08:00"
        state = {"as_of_cst": EVENING, "events": [schedule], "policy_briefs": [legacy], "event_records": [withdrawal]}
        self.assertEqual(policy_news(state, earlier)[0]["headline"], legacy["headline"])
        legacy_without_receipt = {key: value for key, value in legacy.items() if key != "received_at"}
        legacy_without_receipt["published_at"] = "2026-12-02T09:30:00+08:00"
        self.assertEqual(policy_news({"as_of_cst": EVENING, "policy_briefs": [legacy_without_receipt]}, earlier), [])
        self.assertEqual(scheduled_events(state, earlier), [schedule])
        self.assertEqual(policy_news(state, MORNING), [])
        self.assertEqual(scheduled_events(state, MORNING), [])
        self.assertEqual(policy_news(state, "2026-12-02T09:25:00+08:00"), [])

    def test_live_patch_rejects_evidence_received_after_edition_cutoff(self):
        path = Path(__file__).resolve().parents[1] / "equity/state/policy_calendar.json"
        state = json.loads(path.read_text())
        cutoff = cutoff_time(state["as_of_cst"])
        after = cutoff.replace(year=cutoff.year + 1).isoformat()
        state["policy_briefs"][0]["received_at"] = after
        state["events"][0]["announced_at"] = after
        errors = _validate_policy_calendar(state, edition_id=state["edition_id"], as_of_date=cutoff.date().isoformat(),
                                           gold_tier0_active=False, market_as_of_cst=state["as_of_cst"],
                                           enforce_live_contract=True)
        self.assertTrue(any("policy_briefs[0]" in error and "evidence is later" in error for error in errors))
        self.assertTrue(any("events[0]" in error and "evidence is later" in error for error in errors))

    def test_visible_event_requires_same_source_check_as_a_news_brief(self):
        raw = json.dumps({"as_of_cst": EVENING, "policy_briefs": [], "event_records": [event()]})
        records = _reviewable_policy_briefs(raw)
        record = records["event:hk-approval:1"]
        self.assertTrue(_published_policy_brief(record))
        self.assertEqual(record["source_url"], event()["source_url"])

    def test_rbi_authority_uses_direct_release_identity_not_the_site_or_list(self):
        source = "https://rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64116"
        alias = "https://www.rbi.org.in/SCRIPTS/FS_PressRelease.aspx?fn=6&prid=64116"
        pdf = "https://rbidocs.rbi.org.in/rdocs/PressRelease/PDFs/PR163843FDA98975D54FE597ED30D1060FD5BF.PDF"
        self.assertEqual(source_document_url(alias), source)
        for url in (source, alias, pdf):
            self.assertIsNone(event_record_error(event(source_url=url)))
        for url in (source.replace("rbi.org.in", "news.rbi.org.in"),
                    source.replace("rbi.org.in", "rbi.org.in.other.net"),
                    source.partition("?")[0], source + "&prid=64114", source + "&next=somewhere",
                    "https://www.rbi.org.in/scripts/FS_PressRelease.aspx?fn=6",
                    "https://rbidocs.rbi.org.in/rdocs/Publications/example.pdf"):
            with self.subTest(url=url):
                self.assertFalse(event_source_valid(url, "authority"))
                self.assertIsNotNone(event_record_error(event(source_url=url)))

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
            ("监管机构批准游戏版号，相关游戏获准上线", "HK_CN_GAMING_LICENSE_ADSPEND", None),
            ("监管机构暂停游戏版号审批，相关游戏暂缓上线", "HK_CN_GAMING_LICENSE_ADSPEND", None),
            ("监管机构决定不予批准本轮游戏版号", "HK_CN_GAMING_LICENSE_ADSPEND", None),
            ("本轮游戏版号尚未获批", "HK_CN_GAMING_LICENSE_ADSPEND", None),
            ("公司确认已执行回购注销", "HK_BUYBACK_CANCELLATION_WAVE", None),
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
                    "source_url": "https://www.reuters.com/markets/expectation-fixture/"}
        item = event(actual={**fields, "value": 50}, expectation=estimate)
        visible = policy_news({"event_records": [item]}, MORNING)
        self.assertEqual(visible[0]["surprise"], 25)
        revised = {**item, "expectation": {**estimate, "received_at": EVENING}}
        self.assertIsNone(policy_news({"event_records": [revised]}, MORNING)[0]["surprise"])
        late_actual = {**item, "actual": {**item["actual"], "received_at": EVENING}}
        self.assertIsNone(policy_news({"event_records": [late_actual]}, MORNING)[0]["surprise"])
        for fields in ({"date_cst": "2026-12-15"}, {"source_url": "http://www.reuters.com/rumor/"},
                       {"source_url": "https://www.reuters.com/rumor/"}):
            altered = {**item, "actual": {**item["actual"], **fields}}
            self.assertIsNone(policy_news({"event_records": [altered]}, MORNING)[0]["surprise"])
            with self.assertRaisesRegex(ValueError, "公布值或预期值"):
                _append_event_records({"as_of_cst": EVENING}, [altered])
        mislabeled = {**item, "source_url": "https://www.reuters.com/markets/expectation-fixture/"}
        self.assertEqual(policy_news({"event_records": [mislabeled]}, MORNING), [])
        issuer_label = {**mislabeled, "source_kind": "issuer"}
        self.assertEqual(policy_news({"event_records": [issuer_label]}, MORNING), [])
        only_release_link = {**item, "expectation": {**estimate, "source_url": item["source_url"] + "?utm_source=feed"}}
        empty_period = {**item, "actual": {**item["actual"], "period": ""},
                        "expectation": {**estimate, "period": ""}}
        for altered in (only_release_link, empty_period):
            self.assertIsNone(policy_news({"event_records": [altered]}, MORNING)[0]["surprise"])
            with self.assertRaisesRegex(ValueError, "公布值或预期值"):
                _append_event_records({"as_of_cst": EVENING}, [altered])

        unbound_buyback = {"instrument_id": "a-share:600519", "purpose": "capital_reduction",
                          "repurchased_shares": 100, "cancelled_shares": 100, "document_sha256": "a" * 64}
        for kind, url in (
            ("issuer", "https://www.bls.gov/news.release/cpi.nr0.htm"),
            ("authority", "https://www.bls.gov/news.release/cpi.nr0.htm"),
            ("exchange", "https://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-12-02/600000_fixture.pdf"),
        ):
            altered = {**item, "source_kind": kind, "source_url": url, "share_repurchase": unbound_buyback}
            self.assertEqual(policy_news({"event_records": [altered]}, MORNING), [])
            with self.assertRaisesRegex(ValueError, "回购事实"):
                _append_event_records({"as_of_cst": EVENING}, [altered])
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
            headline="美国 CPI 同比公布", summary="本期同比消费者价格指数已公布。", region="US", indicator="us_cpi",
            impact_tier="P1", actual={"value": 2.8, "period": "2026-11", "unit": "pct"},
            source_url="https://www.bls.gov/news.release/cpi.fixture.htm",
        )
        vals = []
        for expected in (2.5, 3.1):
            estimate = {"value": expected, "unit": "pct", "period": "2026-11",
                        "available_at": "2026-12-02T09:00:00+08:00",
                        "source_url": "https://www.reuters.com/markets/expectation-fixture/"}
            row = {**item, "expectation": estimate}
            archived = {"edition_id": "2026-12-02_1130", "event_records": [row]}
            [verified] = policy_news(archived, EVENING, purpose="direction", legacy_replay=True)
            self.assertEqual(policy_news(archived, EVENING, purpose="direction"), [])
            shocks = classify_us_news_item(
                row, DAY, from_policy_calendar=True, verified_surprise=verified["surprise"],
            )[0]
            signal = next(row for row in shocks if row["node_id"] == "US_INFLATION_STICKINESS")
            vals.append(signal["intensity"])
        self.assertEqual(vals, [0.75, -0.75])


if __name__ == "__main__":
    unittest.main()

from argparse import ArgumentTypeError
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from scripts import news_candidates as news
from scripts.realtime_monitor import NewsItem


START = datetime.fromisoformat("2026-12-03T21:00:00+08:00")
END = datetime.fromisoformat("2026-12-03T21:00:05+08:00")
SINCE = datetime.fromisoformat("2026-12-02T12:00:00+08:00")


def clock():
    return iter((START, END)).__next__


class NewsCandidateDiscoveryTest(TestCase):
    def test_filing_batch_reports_checked_denominator_and_never_backdates_receipt(self):
        edition = "2026-12-03_1800"
        signature = "04d5db1a89b2e8fd73265c62ee2773530086647353973dfb6b4fd0f94faaca28"
        captured = datetime.fromisoformat("2026-12-03T20:56:32+08:00")
        early = captured - timedelta(microseconds=1)
        root = Path(__file__).resolve().parents[1]

        def collect(known):
            return news.collect_candidates(sources=(), filings_edition=edition, since=SINCE, root=root,
                                           clock=lambda: known)

        before = collect(early)
        self.assertEqual(before["candidates"], [])
        self.assertEqual(before["sources"][0]["state"], "取数失败")
        result = collect(captured)
        source, = result["sources"]
        self.assertEqual(source["batch"]["receipt_sha256"], signature)
        self.assertEqual(source["batch"]["issuer_counts"],
                         {"a-share": {"assigned": 76, "checked": 76, "unavailable": 0},
                          "hk-stock": {"assigned": 75, "checked": 0, "unavailable": 75},
                          "us-stock": {"assigned": 80, "checked": 0, "unavailable": 80}})
        self.assertFalse(source["window_complete"])
        matched, = (row for row in result["candidates"] if "601398_20261204_CAXS.pdf" in row["source_url"])
        self.assertEqual(matched["source_indexed_at"], "2026-12-03T16:41:41+08:00")
        self.assertEqual(matched["document_printed_date"], "2026-12-04")
        self.assertEqual(matched["time_precision"], "unknown")
        self.assertEqual(matched["available_for_review_at"], captured.isoformat())
        self.assertNotIn("published_at", matched)
        self.assertNotIn("publication_date", matched)

    def test_safe_fx_catalogue_carries_date_only_institutional_links(self):
        raw = ('<li><dt><a href="/safe/2026/1127/28178.html">银行结售汇原表</a></dt>'
               '<dd>2026-11-27</dd></li><li><dt>'
               '<a href="https://unknown.invalid/safe/2026/1127/28179.html">混入列表</a></dt>'
               '<dd>2026-11-27</dd></li>').encode()
        with patch.object(news, "_public_bytes", return_value=raw):
            result = news.collect_candidates(sources={"safe_fx_notices"}, clock=clock())
        source, = result["sources"]
        candidate, = result["candidates"]
        self.assertFalse(source["window_complete"])
        self.assertEqual(candidate["publication_date"], "2026-11-27")
        self.assertTrue(candidate["official_feed"])
        self.assertEqual(candidate["source_url"], "https://www.safe.gov.cn/safe/2026/1127/28178.html")

    def test_filing_batch_preserves_both_security_ids_for_a_joint_disclosure(self):
        edition = "2026-12-03_1800"
        url = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1203/2026120302412_c.xlsx"
        document = {"url": url, "title": "联合披露", "at": "2026-12-03T20:30:00+08:00", "precision": "minute"}
        packet = {"captured_at": "2026-12-03T20:31:00+08:00", "window_start": "2026-12-02T20:30:00+08:00",
                  "window_end": "2026-12-03T20:30:00+08:00",
                  "rows": [{"key": f"hk-stock:{code}", "status": "checked", "documents": [document, document]}
                           for code in ("03033", "03153")]}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / news.edition_disclosures.DIR / edition / "latest.json"
            marker.parent.mkdir(parents=True)
            marker.write_text(json.dumps({"sha256": "a" * 64}))
            with patch.object(news.edition_disclosures, "read", return_value=packet):
                result = news.collect_candidates(sources=(), filings_edition=edition, since=SINCE, root=root, clock=clock())
        self.assertEqual({row["source_item_id"] for row in result["candidates"]},
                         {f"hk-stock:03033:{url}", f"hk-stock:03153:{url}"})

    def test_partial_us_filing_index_is_retained_as_a_date_only_candidate(self):
        edition = "2026-12-03_1800"
        url = "https://app.quotemedia.com/data/downloadFiling?ref=320525583&symbol=NVDA&dateFiled=2026-12-02&formType=3"
        lead = {"url": url, "title": "NVIDIA Corporation · 3", "at": "2026-12-02", "precision": "day"}
        packet = {"captured_at": "2026-12-03T20:31:00+08:00", "window_start": "2026-12-02T20:30:00+08:00",
                  "window_end": "2026-12-03T20:30:00+08:00",
                  "rows": [{"key": "us-stock:NVDA", "status": "partial", "documents": [], "index_leads": [lead]}]}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / news.edition_disclosures.DIR / edition / "latest.json"
            marker.parent.mkdir(parents=True)
            marker.write_text(json.dumps({"sha256": "a" * 64}))
            with patch.object(news.edition_disclosures, "read", return_value=packet):
                result = news.collect_candidates(sources=(), filings_edition=edition, since=SINCE, root=root, clock=clock())
        candidate, = result["candidates"]
        self.assertFalse(candidate["official_feed"])
        self.assertEqual(candidate["source_filed_date"], "2026-12-02")
        self.assertEqual(candidate["time_precision"], "unknown")
        self.assertNotIn("publication_date", candidate)
        self.assertEqual(result["sources"][0]["batch"]["issuer_counts"]["us-stock"],
                         {"assigned": 1, "checked": 0, "partial": 1, "unavailable": 0})

    def test_filing_batch_follows_a_later_revision_to_the_capture_preceding_the_cutoff(self):
        edition = "2026-12-03_1800"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / news.edition_disclosures.DIR / edition
            folder.mkdir(parents=True)

            def write(captured, pointer=None, previous=None):
                packet = {"edition": edition, "window_start": "2026-12-02T20:30:00+08:00",
                          "window_end": "2026-12-03T20:30:00+08:00", "captured_at": captured,
                          "rows": [{"key": "a-share:600036", "status": "checked", "index_urls": ["https://www.sse.com.cn/"],
                                    "response_hashes": ["a"*64], "documents": []}]}
                if previous:
                    packet["previous_sha256"] = previous
                data = json.dumps(packet).encode()
                digest = sha256(data).hexdigest()
                (folder / f"{digest}.json").write_bytes(data)
                if pointer:
                    (folder / pointer).write_text(json.dumps({"sha256": digest}))
                return digest

            start = write("2026-12-03T20:35:00+08:00", "latest.json")
            earlier_revision = write("2026-12-03T20:50:00+08:00", previous=start)
            write("2026-12-03T21:30:00+08:00", "revision.json", previous=earlier_revision)
            result = news.collect_candidates(sources=(), filings_edition=edition, since=SINCE, root=root, clock=clock())
        self.assertEqual(result["sources"][0]["batch"]["receipt_sha256"], earlier_revision)

    def test_cli_returns_healthy_leads_without_joining_stalled_source(self):
        script = """
from datetime import datetime, timezone
from threading import Event
from scripts import news_candidates
from scripts import realtime_monitor

def intercept(spec, *args, **kwargs):
    name = spec[0]
    if name == "whitehouse_rss":
        Event().wait(30)
    stamp = datetime.now(timezone.utc).timestamp()
    return name, [realtime_monitor.NewsItem(
        name, "Closing policy announcement", "", stamp,
        "https://www.federalreserve.gov/newsevents/pressreleases/notice.htm",
    )], None

realtime_monitor._fetch_one_feed = intercept
news_candidates.main(["--source", "whitehouse_rss", "--source", "fed_press",
                      "--wall-time", "0.25"])
"""
        child = subprocess.run(
            [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
            check=True, capture_output=True, text=True, timeout=5,
        )
        result = json.loads(child.stdout)
        self.assertEqual([row["feed"] for row in result["candidates"]], ["fed_press"])
        sources = {source["name"]: source for source in result["sources"]}
        self.assertEqual(sources["fed_press"]["state"], "取得线索")
        self.assertEqual(sources["whitehouse_rss"]["state"], "取数失败")
        self.assertEqual(sources["whitehouse_rss"]["error_kind"], "timeout")

    def test_unstarted_sources_stay_in_planned_scope_only(self):
        release = Event()

        def stall(spec, *args, **kwargs):
            release.wait(3)
            return spec[0], [], None

        wanted = set(news.FEEDS)
        try:
            with patch.object(news.realtime_monitor, "_fetch_one_feed", side_effect=stall):
                result = news.collect_candidates(sources=wanted, wall_time=0.15, clock=clock())
        finally:
            release.set()
        attempted = {source["name"] for source in result["sources"]}
        self.assertTrue(attempted)
        self.assertLessEqual(len(attempted), 10)
        self.assertTrue(all(source["error_kind"] == "timeout" for source in result["sources"]))
        self.assertTrue(any("尚未开始" in line for chapter in result["coverage"].values()
                            for line in chapter["unsearched"]))
        self.assertTrue(all(set(chapter["attempted_sources"]) <= attempted
                            for chapter in result["coverage"].values()))

    def test_topic_coverage_records_actual_attempts_without_claiming_full_window(self):
        item = NewsItem("eia_today", "Current energy release", "", START.timestamp(),
                        "https://www.eia.gov/todayinenergy/detail.php?id=1", is_official=True)
        with patch.object(news, "_public_bytes", side_effect=HTTPError(
            news.PUBLIC_SEARCHES["sge_notices"].url, 403, "Forbidden", None, None,
        )) as fetch:
            result = news.collect_candidates(
                sources={"sge_notices", "eia_today", "fed_press"}, topics={"commodities"}, since=SINCE,
                clock=clock(), poll=lambda **kw: ([item], {}),
            )
        fetch.assert_called_once()
        matched = result["coverage"]["commodities"]
        self.assertEqual(matched["successful_sources"], ["eia_today"])
        self.assertEqual(matched["failed_sources"], ["sge_notices"])
        self.assertEqual(matched["candidate_count"], 1)
        self.assertNotIn("fed_press", matched["attempted_sources"])
        self.assertIn("未证实完整覆盖起止时窗", " ".join(matched["unsearched"]))
        error = next(row for row in result["sources"] if row["name"] == "sge_notices")
        self.assertEqual((error["state"], error["http_status"], error["attempt_count"]), ("取数失败", 403, 1))

    def test_notice_retry_tracks_real_fetch_and_keeps_publication_precision(self):
        raw = (
            '<a href="/jjsnotice/10007697">关于2026-12-02之后的会员安排<span class="fr">26-12-03</span></a>'
            '<a href="https://notices.other.org/jjsnotice/10007696">无关站点公告26-12-03</a>'
        ).encode()
        with patch.object(news, "_public_bytes", side_effect=(TimeoutError("first request"), raw)) as fetch:
            result = news.collect_candidates(sources={"sge_notices"}, since=SINCE, clock=clock())
        self.assertEqual(fetch.call_count, 2)
        claim, = result["candidates"]
        source, = result["sources"]
        self.assertEqual(claim["publication_date"], "2026-12-03")
        self.assertEqual(claim["headline"], "关于2026-12-02之后的会员安排")
        self.assertEqual(claim["available_for_review_at"], END.isoformat())
        self.assertNotIn("published_at", claim)
        self.assertTrue(claim["official_feed"])
        self.assertFalse(source["window_complete"])
        self.assertEqual(source["response_sha256"], sha256(raw).hexdigest())
        self.assertEqual(source["attempt_count"], 2)

    def test_official_feed_does_not_confer_authority_on_another_host(self):
        items = [
            NewsItem("fed_press", "Wire copy", "", START.timestamp(),
                     "https://www.ft.com/content/wire-copy", is_official=True),
            NewsItem("fed_press", "Press release", "", START.timestamp(),
                     "https://www.federalreserve.gov/newsevents/pressreleases/notice.htm", is_official=True),
        ]
        result = news.collect_candidates(sources={"fed_press"}, clock=clock(), poll=lambda **kw: (items, {}))
        self.assertEqual({r["headline"]: r["official_feed"] for r in result["candidates"]},
                         {"Wire copy": False, "Press release": True})

    def test_date_query_requires_a_real_matched_first_page_and_preserves_scope(self):
        def fetch(url, **kwargs):
            terms = parse_qs(urlsplit(url).query)
            self.assertEqual(terms["conditions[publication_date][gte]"], ["2026-12-01"])
            self.assertEqual(terms["conditions[publication_date][lte]"], ["2026-12-03"])
            agency, = terms["conditions[agencies][]"]
            row = {"title": "Published agency record", "document_number": "2026-23456",
                   "publication_date": "2026-12-03", "agencies": [{"slug": agency}],
                   "html_url": "https://www.federalregister.gov/documents/2026/12/03/2026-23456/agency-record"}
            return json.dumps({"count": 1, "results": [row]}).encode()

        with patch.object(news, "_public_bytes", side_effect=fetch):
            result = news.collect_candidates(sources={"us_trade_register"}, since=SINCE, clock=clock())
        source, = result["sources"]
        lead, = result["candidates"]
        self.assertTrue(source["window_complete"])
        self.assertEqual(lead["source_item_id"], "2026-23456")
        self.assertFalse(lead["official_feed"])  # This index points to an informational copy.
        with patch.object(news, "_public_bytes", return_value=b'{"count":10,"results":[]}'):
            partial = news.collect_candidates(sources={"us_trade_register"}, since=SINCE, clock=clock())
        self.assertEqual(partial["sources"][0]["state"], "取数失败")

    def test_register_rejects_duplicate_and_wrong_document_urls_or_dates(self):
        row = {"title": "Matching record", "document_number": "2026-23456", "publication_date": "2026-12-03",
               "agencies": [{"slug": "international-trade-administration"}],
               "html_url": "https://www.federalregister.gov/documents/2026/12/03/2026-23456/record"}
        for rows in ([row, row], [dict(row, publication_date="2026-11-30")],
                     [dict(row, html_url=row["html_url"].replace("federalregister.gov", "whitehouse.gov"))],
                     [dict(row, document_number="2026-00000")]):
            with self.subTest(rows=rows), patch.object(news, "_public_bytes", return_value=json.dumps(
                {"count": len(rows), "results": rows},
            ).encode()):
                result = news.collect_candidates(sources={"us_trade_register"}, since=SINCE, clock=clock())
                self.assertEqual(result["sources"][0]["state"], "取数失败")
                self.assertFalse(result["sources"][0]["window_complete"])

    def test_unrelated_redirect_cannot_supply_official_notice_data(self):
        endpoint = MagicMock()
        endpoint.geturl.return_value = "https://www.whitehouse.gov/jjsnotice"
        response = MagicMock()
        response.__enter__.return_value = endpoint
        with patch.object(news, "urlopen", return_value=response):
            result = news.collect_candidates(sources={"sge_notices"}, since=SINCE, clock=clock())
        endpoint.read.assert_not_called()
        self.assertEqual(result["sources"][0]["state"], "取数失败")

    def test_rbi_notice_rows_keep_release_and_forecast_searches_separate(self):
        raw = b'''<table>
        <tr><td class="tableheader" colspan="4"><b>Dec 04, 2026<b></td></tr>
        <tr><td><a class='link2' href=BS_PressReleaseDisplay.aspx?prid=64116>Monetary Policy Statement,
        2026-27 Resolution of the Monetary Policy Committee December 2 to 4, 2026</a></td></tr>
        <tr><td><a href='BS_PressReleaseDisplay.aspx?prid=64117'>Survey of Professional Forecasters</a></td></tr>
        <tr><td><a href='https://rbi.org.in.other.net/scripts/BS_PressReleaseDisplay.aspx?prid=64118'>Lookalike</a></td></tr>
        <tr><td class="tableheader" colspan="4"><b>Dec 03, 2026<b></td></tr>
        <tr><td><a href=BS_PressReleaseDisplay.aspx?prid=64114>RBI to conduct 3-day Variable Rate Repo</a></td></tr>
        </table>'''
        start = datetime.fromisoformat("2026-12-04T14:50:00+08:00")
        since = datetime.fromisoformat("2026-12-04T01:00:00+08:00")  # Still Dec 3 in India.
        with patch.object(news, "_public_bytes", return_value=raw):
            result = news.collect_candidates(sources={"rbi_releases"}, since=since, clock=lambda: start)
        rows = {row["source_item_id"]: row for row in result["candidates"]}
        self.assertEqual(set(rows), {"64114", "64116", "64117"})
        self.assertEqual(rows["64114"]["publication_date"], "2026-12-03")
        self.assertEqual(rows["64116"]["publication_timezone"], "Asia/Kolkata")
        self.assertEqual(rows["64116"]["macro_scope"], {"kind": "actual_release", "indicator": "in_rbi_policy_repo_rate"})
        self.assertEqual(rows["64117"]["macro_scope"], {"kind": "forecast_survey"})
        self.assertEqual(rows["64114"]["macro_scope"], {"kind": "money_market_operation"})
        self.assertTrue(all(row["official_feed"] for row in rows.values()))
        self.assertTrue(all("published_at" not in row and "exposures" not in row and "expectation" not in row
                            for row in rows.values()))
        self.assertEqual(result["coverage"]["funds"]["attempted_sources"], [])
        self.assertFalse(result["sources"][0]["window_complete"])

    def test_rbi_inaccessible_press_index_uses_only_the_narrower_policy_directory(self):
        raw = b'''<table><tr><td class="tableheader"><b>Dec 04, 2026</b></td></tr>
        <tr><td>Resolution of the Monetary Policy Committee (MPC) December 2 to 4, 2026<BR>
        <DIR><li><a href="https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64116">Full Document</a></li></DIR></td></tr>
        <tr><td>Statement on Developmental and Regulatory Policies<BR>
        <DIR><li><a href="https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64118">Full Document</a></li></DIR></td></tr>
        </table>'''
        unavailable = HTTPError(news.RBI_PRESS, 418, "Unavailable", None, None)
        start = datetime.fromisoformat("2026-12-04T15:00:00+08:00")
        with patch.object(news, "_public_bytes", side_effect=[unavailable, raw]) as fetch:
            result = news.collect_candidates(sources={"rbi_releases"}, since=SINCE, clock=lambda: start)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [news.RBI_PRESS, news.RBI_POLICY_INDEX])
        lead, = result["candidates"]
        source, = result["sources"]
        self.assertEqual(lead["source_item_id"], "64116")
        self.assertEqual(lead["publication_date"], "2026-12-04")
        self.assertEqual(source["query_fields"], {"scope": "dated_rbi_mpc_resolutions_only"})
        self.assertEqual(source["query_url"], news.RBI_POLICY_INDEX)
        self.assertEqual(source["partial_http_status"], 418)
        self.assertEqual(source["response_sha256"], sha256(raw).hexdigest())
        self.assertFalse(source["window_complete"])

    def test_eia_current_official_report_clock_and_signed_delivery(self):
        raw = b'''<div class="report_header"><h2>Weekly Natural Gas Storage Report</h2>
        <b>for week ending November 27, 2026</b>&nbsp;|&nbsp;
        <strong>Released:</strong>&nbsp;December 3, 2026 at 10:30 a.m. | <strong>Next Release:</strong>
        December 10, 2026</div><h3>Summary</h3><p>Working gas in storage was 3,834 Bcf as of
        Friday, November 27, 2026, according to EIA estimates.</p>'''
        endpoint = MagicMock()
        endpoint.geturl.return_value = "https://ir.eia.gov/secure/ngs/ngs.html?Policy=abc&Signature=xyz&Key-Pair-Id=foo"
        endpoint.read.return_value = raw
        response = MagicMock()
        response.__enter__.return_value = endpoint
        published = datetime.fromisoformat("2026-12-03T15:30:00+00:00")
        with patch.object(news, "urlopen", return_value=response):
            before = news.collect_candidates(sources={"eia_weekly_gas_storage"},
                                             clock=lambda: published - timedelta(microseconds=1))
            at = news.collect_candidates(sources={"eia_weekly_gas_storage"}, clock=lambda: published)
        self.assertEqual(before["candidates"], [])
        self.assertEqual(before["sources"][0]["state"], "取数失败")
        row, = at["candidates"]
        self.assertEqual(row["source_url"], news.EIA_GAS_STORAGE)
        self.assertEqual(row["published_at"], published.isoformat())
        self.assertEqual(row["available_for_review_at"], published.isoformat())
        self.assertEqual(row["macro_scope"], {"kind": "actual_release", "indicator": "us_ng_weekly_working_gas",
                                              "observation_date": "2026-11-27"})
        self.assertFalse(at["sources"][0]["window_complete"])
        self.assertNotIn("Signature", json.dumps(at))
        with patch.object(news, "_public_bytes", return_value=raw.replace(b"3,834", b"3,833")):
            revised = news.collect_candidates(sources={"eia_weekly_gas_storage"}, clock=lambda: published)
        self.assertEqual(revised["candidates"][0]["source_item_id"], row["source_item_id"])
        self.assertNotEqual(revised["candidates"][0]["candidate_id"], row["candidate_id"])
        for url in ("https://ir.eia.gov/secure/ngs/ngs.html?Policy=abc&Signature=xyz",
                    "https://other.gov/secure/ngs/ngs.html?Policy=abc&Signature=xyz&Key-Pair-Id=foo",
                    "https://ir.eia.gov/secure/ngs/other.html?Policy=abc&Signature=xyz&Key-Pair-Id=foo"):
            endpoint.geturl.return_value = url
            endpoint.read.reset_mock()
            with self.subTest(url=url), patch.object(news, "urlopen", return_value=response):
                invalid = news.collect_candidates(sources={"eia_weekly_gas_storage"}, clock=lambda: published)
                self.assertEqual(invalid["sources"][0]["state"], "取数失败")
                endpoint.read.assert_not_called()

    def test_macro_research_archive_is_only_a_dated_expectation_lead(self):
        raw = b"\n".join([
            b"date,report_type,report_url,report_title,report_description,report_button",
            b"4 December 2026,Markets Overview,/assets/web-resources/research/pdf/MO_261204.pdf,,RBI outlook,View",
            b"3 December 2026,Markets Overview,/assets/web-resources/research/pdf/MO_261201.pdf,,Wrong date,View",
            b"2 December 2026,Markets Overview,https://other.gov/assets/web-resources/research/pdf/MO_261202.pdf,,Foreign,View",
            b"4 December 2026,FX Insights,/assets/web-resources/research/pdf/FXI_261204.pdf,,Wrong document type,View",
        ])
        now = datetime.fromisoformat("2026-12-04T10:00:00+08:00")
        with patch.object(news, "_public_bytes", return_value=raw):
            result = news.collect_candidates(sources={"uob_macro_research"}, since=SINCE, clock=lambda: now)
        selected, = result["candidates"]
        self.assertEqual(selected["publication_date"], "2026-12-04")
        self.assertEqual(selected["publication_timezone"], "Asia/Singapore")
        self.assertEqual(selected["macro_scope"], {"kind": "analyst_research"})
        self.assertFalse(selected["official_feed"])
        self.assertNotIn("expectation", selected)
        self.assertNotIn("published_at", selected)
        self.assertNotIn("exposures", selected)
        self.assertFalse(result["sources"][0]["window_complete"])

    def test_boj_same_site_https_and_explicit_search_time(self):
        source = "http://www.boj.or.jp/en/statistics/boj/fm/juqp/juqp2612.xlsx"
        item = NewsItem("boj_rss", "Official statistics", "", START.timestamp(), source, is_official=True)
        foreign = NewsItem("boj_rss", "Foreign link", "", START.timestamp(), source.replace("boj.or.jp", "elsewhere.jp"),
                           is_official=True)
        result = news.collect_candidates(sources={"boj_rss"}, clock=clock(), poll=lambda **kw: ([item, foreign], {}))
        row, = result["candidates"]
        self.assertEqual(row["source_url"], source.replace("http:", "https:"))
        self.assertEqual(row["original_feed_url"], source)
        self.assertTrue(row["official_feed"])
        self.assertEqual(result["sources"][0]["rejected_items"], 1)
        with self.assertRaises(ArgumentTypeError):
            news._query_since("2026-12-02")
        self.assertEqual(news._query_since(SINCE.isoformat()), SINCE)

    def test_cisa_binds_date_to_article_not_neighbor_and_keeps_source_local_window(self):
        def card(day, slug, heading):
            return (f'<article><time datetime="2026-12-{day}T12:00:00Z">Dec {day}, 2026</time>'
                    f'<h3 class="title"><a href="{slug}"><span>{heading}</span></a></h3></article>')
        raw = (card("02", "/news-events/news/joint-statement-test", "Joint government statement")
               + card("01", "/news-events/news/previous-update", "Older notice")
               + card("02", "https://other.org/news-events/news/lookalike", "Outside domain")).encode()
        # Dec 3 in Beijing is still Dec 2 in New York, so a date-only Dec 2 item remains possible.
        boundary = datetime.fromisoformat("2026-12-03T00:05:00+08:00")
        with patch.object(news, "_public_bytes", return_value=raw):
            data = news.collect_candidates(sources={"cisa_news"}, since=boundary, clock=clock())
        item, = data["candidates"]
        self.assertEqual((item["headline"], item["publication_date"], item["publication_timezone"]),
                         ("Joint government statement", "2026-12-02", "America/New_York"))
        self.assertTrue(item["official_feed"])
        self.assertEqual(item["time_precision"], "day")
        self.assertNotIn("published_at", item)
        source, = data["sources"]
        self.assertFalse(source["window_complete"])
        self.assertEqual((source["outside_window"], source["response_sha256"]), (1,sha256(raw).hexdigest()))
        for topic in ("gold","politics","sectors","a_share","hk_stock","us_stock"):
            self.assertIn("cisa_news", data["coverage"][topic]["successful_sources"])
        with patch.object(news, "_public_bytes", return_value=raw.replace(b"Dec 02,", b"Dec 01,")):
            failed = news.collect_candidates(sources={"cisa_news"}, since=boundary, clock=clock())
        self.assertEqual(failed["sources"][0]["state"], "取数失败")
        self.assertEqual(failed["candidates"], [])

    def test_issuer_security_tag_only_and_midnight_is_not_publication_time(self):
        def entry(slug, hour, tag="Security", host="openai.com"):
            return (f'<item><title>{slug}</title><link>https://{host}/index/{slug}</link>'
                    f'<category>{tag}</category><pubDate>Wed, 02 Dec 2026 {hour}:00 GMT</pubDate></item>')
        raw = ("<rss><channel>" + entry("joint-statement","08:00") + entry("explicit-time","16:05")
               + entry("company-promotion","17:00","Company") + entry("off-domain","08:00",host="other.org")
               + entry("utc-day","00:00")
               + entry("unstated-iso","16:05").replace("Wed, 02 Dec 2026 16:05:00 GMT", "2026-12-02T16:05:00")
               + entry("unstated-rfc","16:05").replace("16:05:00 GMT", "16:05:00")
               + "</channel></rss>").encode()
        with patch.object(news, "_public_bytes", return_value=raw):
            data = news.collect_candidates(sources={"openai_security"},
                since=datetime.fromisoformat("2026-12-03T00:05:00+08:00"), clock=clock())
        items = {r["headline"]:r for r in data["candidates"]}
        self.assertEqual(set(items), {"joint-statement","explicit-time","utc-day","unstated-iso","unstated-rfc"})
        for title in ("joint-statement","utc-day","unstated-iso","unstated-rfc"):
            self.assertEqual((items[title]["time_precision"],items[title]["publication_date"],
                              items[title]["publication_timezone"]), ("day","2026-12-02","America/Los_Angeles"))
            self.assertNotIn("published_at",items[title])
        self.assertEqual(items["explicit-time"]["published_at"], "2026-12-02T16:05:00+00:00")
        self.assertFalse(data["sources"][0]["window_complete"])
        self.assertEqual(data["sources"][0]["query_fields"], {"rss_category":"Security"})

    def test_issuer_gzip_receipt_is_bounded_and_matches_decompressed_original(self):
        import gzip
        response = MagicMock()
        url = news.PUBLIC_SEARCHES["openai_security"].url
        response.geturl.return_value = url
        response.headers = {"Content-Encoding": "gzip"}
        endpoint = MagicMock()
        endpoint.__enter__.return_value = response
        with patch.object(news,"urlopen",return_value=endpoint):
            raw = b"news" * 1200
            response.read.return_value = gzip.compress(raw)
            self.assertEqual(news._public_bytes(url,timeout=1,max_bytes=5000),raw)
            self.assertEqual(len(news._public_bytes(url,timeout=1,max_bytes=100)),100)
            response.read.return_value = response.read.return_value[:-4]
            with self.assertRaisesRegex(ValueError,"不完整"):
                news._public_bytes(url,timeout=1,max_bytes=5000)

    def test_fca_timezone_unspecified_preserves_date_only(self):
        item = (
            '<rss><channel><item><title>FCA notice</title><link>https://www.fca.org.uk/news/notice/1</link>'
            '<pubDate>Thursday, December 3, 2026 - 10:00</pubDate></item></channel></rss>'
        ).encode()
        with patch.object(news, "_public_bytes", return_value=item):
            result = news.collect_candidates(sources={"uk_fca_news"}, since=SINCE, clock=clock())
        lead, = result["candidates"]
        self.assertEqual(lead["time_precision"], "day")
        self.assertEqual(lead["publication_date"], "2026-12-03")
        self.assertNotIn("published_at", lead)

    def test_focus_requires_exact_security_and_does_not_upgrade_midnight_to_publish_time(self):
        endpoint = MagicMock()
        endpoint.geturl.return_value = news.SZSE_LIST
        response = MagicMock()
        response.__enter__.return_value = endpoint
        row = {"secCode": ["159509"], "title": "159509 溢价风险提示及临时停牌公告",
               "publishTime": "2026-12-03 00:00:00",
               "attachPath": "/disc/disk03/finalpage/2026-12-03/aa920622-4dfd-4153-bdc0-3270f16e6e24.PDF"}
        with patch.object(news, "urlopen", return_value=response) as fetch:
            endpoint.read.return_value = json.dumps({"data": [row], "announceCount": 1}).encode()
            result = news.collect_candidates(sources=[], focus=["szse_fund:159509"], since=SINCE, clock=clock())
            query = json.loads(fetch.call_args.args[0].data)
            self.assertEqual(query["channelCode"], ["etfNotice_disc"])
            self.assertEqual(query["stock"], ["159509"])
            lead, = result["candidates"]
            self.assertEqual(lead["publication_date"], "2026-12-03")
            self.assertTrue(lead["official_feed"])
            self.assertNotIn("published_at", lead)
            self.assertTrue(result["sources"][0]["window_complete"])
            endpoint.read.return_value = json.dumps({"data": [dict(row, secCode=["159501"])], "announceCount": 1}).encode()
            wrong = news.collect_candidates(sources=[], focus=["szse_fund:159509"], since=SINCE, clock=clock())
            self.assertEqual(wrong["candidates"], [])
            self.assertEqual(wrong["sources"][0]["state"], "取数失败")
            endpoint.read.return_value = json.dumps({"data": [row, row], "announceCount": 2}).encode()
            repeated = news.collect_candidates(sources=[], focus=["szse_fund:159509"], since=SINCE, clock=clock())
            self.assertEqual(repeated["sources"][0]["state"], "取数失败")

    def test_six_new_official_feeds_parse_cleanly(self):
        for name in (
            "sec_current_6k",
            "nfra_notices",
            "ndrc_releases",
            "miit_notices",
            "customs_stats",
            "hkexnews_headline_feed",
        ):
            self.assertIn(name, news.PUBLIC_SEARCHES)
            self.assertIn(name, news.SOURCE_NAMES)

        # 1. SEC 6-K Atom feed
        sec_atom = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            '<entry><title>6-K - Alibaba Group Holding Ltd</title>'
            '<link href="https://www.sec.gov/Archives/edgar/data/1577552/000110465926000001/index.htm"/>'
            '<updated>2026-12-03T12:00:00Z</updated><id>urn:sec:6k:1</id></entry></feed>'
        ).encode()
        with patch.object(news, "_public_bytes", return_value=sec_atom):
            r_6k = news.collect_candidates(sources={"sec_current_6k"}, since=SINCE, clock=clock())
        self.assertEqual(len(r_6k["candidates"]), 1)
        self.assertTrue(r_6k["candidates"][0]["official_feed"])

        # 2. NFRA, NDRC, MIIT, Customs notice index feeds
        notice_fixtures = (
            (
                "nfra_notices",
                '<li><a href="/cn/view/pages/ItemDetail.html?docId=1188001">金融监管总局发布商业银行资本管理办法实施通知</a><span>2026-12-03</span></li>',
                "https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1188001",
            ),
            (
                "ndrc_releases",
                '<li><a href="/xwdt/xwfb/202612/t20261203_1399001.html">国家发改委关于扩大设备更新支持范围的通知</a><span>2026-12-03</span></li>',
                "https://www.ndrc.gov.cn/xwdt/xwfb/202612/t20261203_1399001.html",
            ),
            (
                "miit_notices",
                '<li><a href="/xwfb/gxdt/sjdt/art/2026/art_abcdef012345.html">工信部发布算力基础设施高质量发展行动计划</a><span>2026-12-03</span></li>',
                "https://www.miit.gov.cn/xwfb/gxdt/sjdt/art/2026/art_abcdef012345.html",
            ),
            (
                "customs_stats",
                '<li><a href="/customs/302249/zfxxgk/2799825/302274/6200101/index.html">海关总署公布2026年11月进出口贸易统计快讯</a><span>2026-12-03</span></li>',
                "https://www.customs.gov.cn/customs/302249/zfxxgk/2799825/302274/6200101/index.html",
            ),
        )
        for source_name, html_row, expected_url in notice_fixtures:
            with self.subTest(source=source_name), patch.object(news, "_public_bytes", return_value=html_row.encode("utf-8")):
                res = news.collect_candidates(sources={source_name}, since=SINCE, clock=clock())
            self.assertEqual(len(res["candidates"]), 1, res)
            self.assertEqual(res["candidates"][0]["source_url"], expected_url)
            self.assertTrue(res["candidates"][0]["official_feed"])

        # 3. HKEXnews all-market headline JSON feed
        hkex_json = json.dumps({
            "newsInfoLst": [
                {
                    "newsId": "11428910",
                    "title": "Next Day Disclosure Return - Share Repurchase",
                    "webPath": "/listedco/listconews/sehk/2026/1203/2026120302412.pdf",
                    "relTime": "03/12/2026 19:30",
                    "stock": [{"sc": "00700", "sn": "TENCENT"}],
                },
                {
                    "newsId": "bad-path",
                    "title": "Unsafe path ignored",
                    "webPath": "https://other.invalid/evil.pdf",
                    "relTime": "03/12/2026 19:30",
                },
            ]
        }).encode("utf-8")
        with patch.object(news, "_public_bytes", return_value=hkex_json):
            r_hk = news.collect_candidates(sources={"hkexnews_headline_feed"}, since=SINCE, clock=clock())
        self.assertEqual(len(r_hk["candidates"]), 1)
        self.assertEqual(
            r_hk["candidates"][0]["source_url"],
            "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1203/2026120302412.pdf",
        )
        self.assertIn("[00700]", r_hk["candidates"][0]["headline"])
        self.assertTrue(r_hk["candidates"][0]["official_feed"])

    def test_wave5_tier2_global_macro_ir_and_domestic_futures_feeds(self):
        macro_feeds = (
            "fed_speeches_rss",
            "nyfed_markets_rss",
            "treasury_auctions_rss",
            "opec_press_rss",
            "eurostat_news_rss",
            "japan_stat_releases",
            "rba_media_rss",
            "bis_speeches_rss",
            "wto_news_rss",
        )
        ir_feeds = (
            "nvda_ir_rss",
            "msft_ir_rss",
            "aapl_newsroom_rss",
            "tsm_ir_rss",
            "lly_ir_rss",
        )
        cn_futures_feeds = (
            "dce_notices",
            "czce_notices",
            "ine_notices",
            "gfex_notices",
        )
        all_new = macro_feeds + ir_feeds + cn_futures_feeds
        self.assertEqual(len(all_new), 18)
        for name in all_new:
            with self.subTest(feed=name):
                self.assertIn(name, news.PUBLIC_SEARCHES)
                self.assertIn(name, news.SOURCE_NAMES)
                self.assertTrue(news.is_news_source_name(name))
                self.assertTrue(news.PUBLIC_SEARCHES[name].url.startswith("https://"))

        # Verify RSS/Atom feeds parse cleanly & enforce strict HTTPS domain allowlists
        rss_fixtures = (
            ("fed_speeches_rss", "https://www.federalreserve.gov/newsevents/speech/powell20261203a.htm", "Chair speech on policy"),
            ("nyfed_markets_rss", "https://www.newyorkfed.org/markets/opolicy/operating_policy_261203", "NY Fed Desk Statement"),
            ("treasury_auctions_rss", "https://www.treasurydirect.gov/instit/annceresult/press/preanre/2026/A_20261203_1.pdf", "10-Year Note Announcement"),
            ("opec_press_rss", "https://www.opec.org/opec_web/en/press_room/7421.htm", "OPEC+ Ministerial Meeting"),
            ("eurostat_news_rss", "https://ec.europa.eu/eurostat/web/products-euro-indicators/w/2-03122026-ap", "Euro area inflation flash"),
            ("japan_stat_releases", "https://www.stat.go.jp/english/data/cpi/1581-z.html", "Japan CPI Release"),
            ("rba_media_rss", "https://www.rba.gov.au/media-releases/2026/mr-26-28.html", "RBA Cash Rate Decision"),
            ("bis_speeches_rss", "https://www.bis.org/review/r261203a.htm", "BIS Central Bank Speech"),
            ("wto_news_rss", "https://www.wto.org/english/news_e/news26_e/goods_03dec26_e.htm", "WTO Goods Trade Barometer"),
            ("nvda_ir_rss", "https://investor.nvidia.com/news/press-release-details/2026/NVIDIA-Q3/default.aspx", "NVIDIA Financial Results"),
            ("msft_ir_rss", "https://news.microsoft.com/2026/12/03/ai-cloud-update/", "Microsoft Cloud AI Update"),
            ("aapl_newsroom_rss", "https://www.apple.com/newsroom/2026/12/apple-services-milestone/", "Apple Newsroom Update"),
            ("tsm_ir_rss", "https://pr.tsmc.com/english/news/3201", "TSMC Monthly Revenue"),
            ("lly_ir_rss", "https://investor.lilly.com/news-releases/news-release-details/lilly-clinical-update", "Eli Lilly Clinical Trial"),
        )
        for src_name, official_url, headline in rss_fixtures:
            rss_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<rss><channel>"
                f"<item><title>{headline}</title><link>{official_url}</link>"
                "<pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate></item>"
                "<item><title>Third-party wire</title><link>https://reuters.com/fake-copy</link>"
                "<pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate></item>"
                "</channel></rss>"
            ).encode("utf-8")
            with self.subTest(rss_source=src_name), patch.object(news, "_public_bytes", return_value=rss_xml):
                res = news.collect_candidates(sources={src_name}, since=SINCE, clock=clock())
            by_title = {row["headline"]: row for row in res["candidates"]}
            self.assertIn(headline, by_title)
            self.assertTrue(by_title[headline]["official_feed"])
            self.assertFalse(by_title["Third-party wire"]["official_feed"])

        # Verify all 4 domestic Chinese futures exchange notice indices + strict host filtering
        futures_fixtures = (
            (
                "dce_notices",
                '<li><a href="/dalianshangpin/ywfw/jystz/ywtz/6450123/index.html">关于调整铁矿石期货交易保证金水平的通知</a><span>2026-12-03</span></li>'
                '<li><a href="https://evil.invalid/dalianshangpin/ywfw/jystz/ywtz/999/index.html">伪造公告</a><span>2026-12-03</span></li>',
                "https://www.dce.com.cn/dalianshangpin/ywfw/jystz/ywtz/6450123/index.html",
            ),
            (
                "czce_notices",
                '<li><a href="/cn/gyjys/jysdt/ggytz/webinfo/2026/12/1733201234.htm">关于调整纯碱期货涨跌停板幅度的公告</a><span>2026-12-03</span></li>',
                "https://www.czce.com.cn/cn/gyjys/jysdt/ggytz/webinfo/2026/12/1733201234.htm",
            ),
            (
                "ine_notices",
                '<li><a href="/news/notice/202612/t20261203_8001234.html">关于原油期货交割仓库扩充库容的公告</a><span>2026-12-03</span></li>',
                "https://www.ine.cn/news/notice/202612/t20261203_8001234.html",
            ),
            (
                "gfex_notices",
                '<li><a href="/gfex/tzgg/202612/1733205678.shtml">关于碳酸锂期货套期保值额度管理的通知</a><span>2026-12-03</span></li>',
                "https://www.gfex.com.cn/gfex/tzgg/202612/1733205678.shtml",
            ),
            (
                "gfex_notices",
                '<li><a href="/gfex/tzgg/202612/T20261203_AB99.SHTML">关于多晶硅期货业务规则的大写路径公告</a><span>2026-12-03</span></li>',
                "https://www.gfex.com.cn/gfex/tzgg/202612/T20261203_AB99.SHTML",
            ),
        )
        for src_name, html_row, expected_url in futures_fixtures:
            with self.subTest(futures_source=src_name), patch.object(news, "_public_bytes", return_value=html_row.encode("utf-8")):
                res = news.collect_candidates(sources={src_name}, since=SINCE, clock=clock())
            self.assertEqual(len(res["candidates"]), 1, res)
            self.assertEqual(res["candidates"][0]["source_url"], expected_url)
            self.assertTrue(res["candidates"][0]["official_feed"])

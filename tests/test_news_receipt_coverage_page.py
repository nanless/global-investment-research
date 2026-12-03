"""Read only sealed editorial receipts through the scorecard's production renderer."""

from hashlib import sha256
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import edition_research as runs, edition_research_page as page, news_candidates
from scripts.realtime_monitor import NewsItem


EDITION = "2026-12-03_0730"
CUTOFF = "2026-12-03T07:30:00+08:00"


class NewsReceiptCoveragePageTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.directory = runs.DIRECTORY / EDITION
        (self.root / self.directory).mkdir(parents=True)
        self.assets = {key: {"rows": [], "examples": []}
                       for key in ("commodities", "rates", "credit", "benchmarks", "funds", "products")}
        self.state = {"edition_id": EDITION, "as_of_cst": CUTOFF}
        self.mixed = [
            {"name": "fed_press", "state": "取得线索"},
            {"name": "boe_stats", "state": "没有符合时窗的线索"},
            {"name": "csrc_json", "state": "取数失败", "error_kind": "http", "http_status": 403},
        ]
        self.leads = [{"headline": "未审样例标题", "feed": "fed_press", "time_precision": "day",
                       "publication_date": "2026-12-02", "available_for_review_at": "2026-12-02T23:31:12+00:00"}]

    def store_collection(self, sources, leads, started, received, **metadata):
        collection = {"sources": sources, "candidates": leads, "started_at": started, "finished_at": received,
                      **metadata}
        digest = runs._news_candidate_digest(collection)
        name = (f"{runs.NEWS_CANDIDATES_FAILED_PREFIX}{digest}.json"
                if runs._all_news_sources_failed(collection) else runs.NEWS_CANDIDATES_FILE)
        record = {"edition_id": EDITION, "collection_sha256": digest, "collection": collection}
        raw = json.dumps(record, ensure_ascii=False).encode()
        attachment = self.directory / name
        (self.root / attachment).write_bytes(raw)
        return attachment.as_posix(), sha256(raw).hexdigest()

    def seal(self, *entries):
        (self.root / self.directory / "evidence.json").write_text(
            json.dumps({"edition_id": EDITION, "files": dict(entries)}), encoding="utf-8",
        )

    def test_scorecard_splits_failed_attempt_and_success_by_receipt_clock(self):
        failed = self.store_collection([{"name": "fed_press", "state": "取数失败", "error_kind": "timeout"}], [],
                                       "2026-12-03T07:26:00+08:00", "2026-12-03T07:26:10+08:00")
        success = self.store_collection(self.mixed, self.leads,
                                        "2026-12-02T23:29:55+00:00", "2026-12-02T23:31:12+00:00")
        self.seal(success, failed)
        rendered = page.render(self.root, self.state, self.assets)
        section = rendered.split('id="news-receipt-coverage"', 1)[1].split("</section>", 1)[0]
        before, after = section.split("正文截点后", 1)
        self.assertIn("截至正文截点 · 2026-12-03 07:26:10 收件 · 0 源返回 · 1 源失败 · 0 条待核线索", before)
        self.assertIn("取数失败（超时）", before)
        self.assertIn("2026-12-03 07:31:12 收件 · 2 源返回 · 1 源失败 · 1 条待核线索", after)
        self.assertIn("采集从北京时间 2026-12-03 07:29:55 开始，本次尝试 3 个来源", after)
        self.assertIn("没有符合时窗的线索", after)
        self.assertIn("取数失败（HTTP 403）", after)
        self.assertNotIn("未审样例标题", section)

    def test_unsealed_and_missing_history_keep_scorecard_available(self):
        self.store_collection(self.mixed, [], CUTOFF, CUTOFF)
        self.assertNotIn("news-receipt-coverage", page.render(self.root, self.state, self.assets))
        self.seal()
        self.assertNotIn("news-receipt-coverage", page.render(self.root, self.state, self.assets))
        old = {"edition_id": "2026-12-02_1800", "as_of_cst": "2026-12-02T18:05:00+08:00"}
        historical = page.render(self.root, old, self.assets)
        self.assertIn("edition-coverage", historical)
        self.assertNotIn("news-receipt-coverage", historical)

    def test_close_hash_controls_visibility_and_exact_cutoff_is_included(self):
        signed = self.store_collection(self.mixed, self.leads, CUTOFF, CUTOFF)
        self.seal(signed)
        rendered = page.render(self.root, self.state, self.assets)
        self.assertIn("截至正文截点 · 2026-12-03 07:30:00 收件", rendered)
        self.store_collection(self.mixed, [], CUTOFF, CUTOFF)
        with self.assertRaisesRegex(ValueError, "封存摘要"):
            page.render(self.root, self.state, self.assets)

    def test_valid_digests_do_not_allow_unverified_source_text_or_duplicates(self):
        examples = (
            [*self.mixed, {"name": "误填自由文案", "state": "取得线索"}],
            [*self.mixed, {"name": "sec_rss", "state": "未经复核的自由文案"}],
            [*self.mixed, self.mixed[0]],
        )
        for sources in examples:
            with self.subTest(sources=sources):
                self.seal(self.store_collection(sources, self.leads, CUTOFF, CUTOFF))
                with self.assertRaisesRegex(ValueError, "来源或取数状态无效"):
                    page.render(self.root, self.state, self.assets)

    def test_valid_digests_do_not_allow_claimed_coverage_with_missing_leads(self):
        self.seal(self.store_collection(self.mixed, [], CUTOFF, CUTOFF))
        with self.assertRaisesRegex(ValueError, "逐源取数状态不符"):
            page.render(self.root, self.state, self.assets)

    def test_focal_search_shows_coverage_scope_without_publishing_unverified_title(self):
        at = datetime.fromisoformat(CUTOFF)
        item = NewsItem("szse_fund:159509", "未核停牌线索", "", at.timestamp(),
                        "https://disc.static.szse.cn/disc/disk03/finalpage/2026-12-03/a.PDF",
                        is_official=True, date_only=True)
        collection = news_candidates.collect_candidates(
            sources=[], focus=["szse_fund:159509"], topics=["funds"],
            clock=iter((at, at + timedelta(seconds=1))).__next__,
            search_focus=lambda name, *args: (name, [item], None, {"method": "ticker_query", "window_complete": False}),
        )
        metadata = {"schema_version": 2, "coverage": collection["coverage"]}
        entry = self.store_collection(collection["sources"], collection["candidates"], CUTOFF,
                                      collection["finished_at"], **metadata)
        self.seal(entry)
        rendered = page.render(self.root, self.state, self.assets)
        section = rendered.split('id="news-receipt-coverage"', 1)[1].split("</section>", 1)[0]
        self.assertIn("深交所基金公告（159509）", section)
        self.assertIn("本轮资料边界", section)
        self.assertIn("未证实完整覆盖起止时窗", section)
        self.assertIn("正文截点后", section)
        self.assertNotIn("未核停牌线索", section)
        metadata["coverage"]["funds"]["candidate_count"] += 1
        self.seal(self.store_collection(collection["sources"], collection["candidates"], CUTOFF,
                                        collection["finished_at"], **metadata))
        with self.assertRaisesRegex(ValueError, "新闻主题结果与逐源回执不符"):
            page.render(self.root, self.state, self.assets)

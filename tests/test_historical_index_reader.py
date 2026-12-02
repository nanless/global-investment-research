import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.equity_research_page import TOPIX_COMPOSITION, historical_index_reviews, topix_composition_summary
from scripts.providers import taiwan50_reviews


class HistoricalIndexReaderTests(unittest.TestCase):
    def test_coverage_and_clocks_from_retained_manifest(self):
        html = historical_index_reviews(Path(__file__).resolve().parents[1])
        self.assertEqual(html.count("<tr>"), 13)
        for term in ("2025-10-31", "2026-10-30", "2026-03-27 收盘实施，2026-03-30 生效</td><td>0</td><td>0",
                     "2026-02-24T00:00:00+05:30", "2024-12-13T20:00:00-05:00", "项目收齐时刻",
                     "完整成份、权重", "JPX 公告", "NSE Indices 公告", "Nasdaq 公告"):
            self.assertIn(term, html)
        self.assertNotIn("AXON", html)
        self.assertNotIn(".cache/", html)

    def test_korea_review_dates_and_source_rights_on_portal(self):
        html = historical_index_reviews(Path(__file__).resolve().parents[1])
        self.assertEqual(html.count("韩国 KOSPI 200 定期调整"), 2)
        self.assertEqual(html.count("KRX 公告（KIF 存档）"), 2)
        for term in (
            "公告计划 2025-06-13 生效</td><td>8</td><td>8</td><td>2026-12-03T00:20:22+08:00",
            "2026-11-19T00:00:00+09:00</td><td>公告计划 2026-12-11 生效</td><td>11</td><td>12",
            "ControlNo=369925&amp;NodeID=402",
        ):
            self.assertIn(term, html)
        for private in ("KMFileDir", "0220W0", "source_sha256"):
            self.assertNotIn(private, html)

    def test_archive_without_receipts_has_no_section(self):
        with TemporaryDirectory() as folder:
            self.assertEqual(historical_index_reviews(Path(folder)), "")

    def test_taiwan_quarterly_reviews_keep_two_clocks_and_licensed_scope(self):
        root = Path(__file__).resolve().parents[1]
        html = historical_index_reviews(root)
        self.assertEqual(html.count("台湾 50 定期审议"), 2)
        self.assertEqual(html.count("TIP 公告（台交所受托机构）"), 2)
        for term in (
            "2026-06-05T17:00:00+08:00</td><td>2026-06-05T17:00:00+08:00",
            "公告列明 2026-06-18 盘后实施，2026-06-22 起生效</td><td>4</td><td>4</td><td>2026-12-03T02:11:07+08:00",
            "2026-09-04T17:00:00+08:00</td><td>2026-09-04T17:00:00+08:00",
            "公告列明 2026-09-18 盘后实施，2026-09-21 起生效</td><td>1</td><td>1</td><td>2026-12-03T02:11:07+08:00",
            "按台北时区", "发行量加权股价指数（TAIEX）", "https://taiwanindex.com.tw/news/424",
            "https://taiwanindex.com.tw/news/450",
        ):
            self.assertIn(term, html)
        for private in ("6446", "3661", "source_sha256", "getnotice/?id=2620903"):
            self.assertNotIn(private, html)

        doc = json.loads((root / taiwan50_reviews.MANIFEST).read_bytes())
        with TemporaryDirectory() as folder:
            target = Path(folder) / taiwan50_reviews.MANIFEST
            target.parent.mkdir(parents=True)
            doc["reviews"][0]["notice"]["received_at"] = "2026-06-05T08:59:59+00:00"
            target.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "Invalid source or project receipt"):
                historical_index_reviews(Path(folder))

    def test_one_day_topix_snapshot_uses_aggregate_evidence_and_distinct_clocks(self):
        html = topix_composition_summary(Path(__file__).resolve().parents[1])
        for term in (
            "2026-10-30 月末权重表实载 1668 个成分", "2026-10-07 的调整公告拟纳入 1669 个",
            "证券 8141", "2026-10-29 退市", "100.0019%", "2026-11-30T16:20:00+09:00",
            "首发时刻未证实", "2026-12-03T01:00:23+08:00", "2026-12-03T01:01:53+08:00",
            "核对范围为所列单日",
        ):
            self.assertIn(term, html)
        for private in ("topixweight_e.csv", "tvdivq00000030ne-att", "16:20:21", "actual_segments"):
            self.assertNotIn(private, html)

    def test_topix_snapshot_absent_or_inconsistent(self):
        doc = json.loads((Path(__file__).resolve().parents[1] / TOPIX_COMPOSITION).read_bytes())
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(topix_composition_summary(root), "")
            path = root / TOPIX_COMPOSITION
            path.parent.mkdir(parents=True)
            doc["constituents"] = ["unpublished-code"]
            path.write_text(json.dumps(doc))
            self.assertNotIn("unpublished-code", topix_composition_summary(root))
            doc["summary"]["actual_member_count"] = 1667
            path.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "TOPIX 单日摘要"):
                topix_composition_summary(root)

    def test_topix_snapshot_rejects_unverified_publication_or_early_receipt(self):
        doc = json.loads((Path(__file__).resolve().parents[1] / TOPIX_COMPOSITION).read_bytes())
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / TOPIX_COMPOSITION
            path.parent.mkdir(parents=True)
            for field, value in (
                ("weight_first_publication_time", "2000-01-01T12:00:00+09:00"),
                ("weight_next_month_update_not_before", "2026-10-30T19:00:00+09:00"),
                ("weight_next_month_update_not_before", "2026-12-04T19:00:00+09:00"),
            ):
                with self.subTest(field=field, value=value):
                    path.write_text(json.dumps({**doc, field: value}))
                    with self.assertRaisesRegex(ValueError, "TOPIX 公布与收件时点"):
                        topix_composition_summary(root)

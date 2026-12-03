"""Read-only NPPA approval extraction and its source receipt gates."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.gir_core.json_io import canonical_bytes, sha256_bytes
from scripts.providers.http import FetchReceipt
from scripts.providers.nppa_game_approvals import extract_candidates, main, read_candidates


URL = "https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/202611/t20261130_1018154.html"
ISBN = "978-7-498-18017-9"
SECOND = "978-7-498-18126-8"
RECEIVED = "2026-12-02T19:55:37.202133+00:00"


def page(*, other_isbn=SECOND, second_row=2) -> bytes:
    html = """<span class="m3pageFun_s1">2026-11-30</span><table class="trStyle tableOrder">
<tr><td>序号</td><td>名称</td><td>申报类别</td><td>出版单位</td><td>运营单位</td><td>批复文号</td><td>出版物号</td><td>批准时间</td></tr>
<tr><td>1</td><td>合合小世界</td><script>var _sblb = '移动';</script><td>示例出版</td><td>示例运营</td>
<td>国新出审〔2026〕2838号</td><td>ISBN FIRST</td><td>2026年11月30日</td></tr>
<tr><td>ORDINAL</td><td>雾海之下</td><td>移动、客户端</td><td>另一出版</td><td>另一运营</td>
<td>国新出审〔2026〕2947号</td><td>ISBN SECOND</td><td>2026年11月29日</td></tr></table>"""
    return html.replace("FIRST", ISBN).replace("SECOND", other_isbn).replace("ORDINAL", str(second_row)).encode()


def receipt(raw, received=RECEIVED, url=URL):
    return FetchReceipt(url, received, sha256_bytes(raw), len(raw))


class NppaGameApprovalCandidatesTests(TestCase):
    def test_the_publication_day_and_each_approval_day_are_separate_from_receipt(self):
        raw = page()
        result = extract_candidates(raw, receipt(raw), [SECOND, ISBN])
        self.assertEqual(result["use"], "weekly_watch_candidate")
        self.assertEqual(result["source"]["received_at"], RECEIVED)
        self.assertEqual(result["publication_date"], "2026-11-30")
        self.assertEqual(result["time_precision"], "day")
        self.assertIsNone(result["published_at"])
        self.assertEqual(result["observed_row_count"], 2)
        self.assertEqual([item["isbn"] for item in result["candidates"]], [SECOND, ISBN])
        direct, literal = result["candidates"]
        self.assertEqual(direct["platform"], "移动、客户端")
        self.assertEqual(direct["approval_date"], "2026-11-29")
        self.assertEqual(literal, {
            "row": 1, "title": "合合小世界", "platform": "移动",
            "publisher": "示例出版", "operator": "示例运营",
            "approval_number": "国新出审〔2026〕2838号", "isbn": ISBN,
            "approval_date": "2026-11-30",
        })

    def test_source_integrity_and_full_coverage_gates(self):
        raw = page()
        with self.assertRaisesRegex(ValueError, "摘要"):
            extract_candidates(raw.replace("示例运营".encode(), "篡改运营".encode()), receipt(raw), [ISBN])
        for altered, problem in (
            (page(other_isbn=ISBN), "重复"),
            (page(second_row=5), "行号"),
            (raw.replace(b"2026-11-30</span>", b"2026-11-29</span>"), "公布日"),
            (raw.replace("2026年11月29日".encode(), "2026年12月1日".encode()), "审批日期"),
        ):
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, problem):
                extract_candidates(altered, receipt(altered), [ISBN])
        with self.assertRaisesRegex(ValueError, "官方原页"):
            extract_candidates(raw, receipt(raw, url=URL.replace("gcwlyxspxx", "yxspcxxx")), [ISBN])
        with self.assertRaisesRegex(ValueError, "全部所选"):
            extract_candidates(raw, receipt(raw), [ISBN, "978-7-498-18018-6"])
        for selection in ([], [ISBN, ISBN]):
            with self.assertRaisesRegex(ValueError, "不重复"):
                extract_candidates(raw, receipt(raw), selection)

    def test_cutoff_uses_first_known_bytes_and_rejects_prepublication_receipts(self):
        raw = page()
        with self.assertRaisesRegex(ValueError, "尚未收到"):
            extract_candidates(raw, receipt(raw), [ISBN], cutoff="2026-12-02T19:55:37.202132Z")
        self.assertEqual(
            extract_candidates(raw, receipt(raw), [ISBN], cutoff=RECEIVED)["source"]["received_at"], RECEIVED
        )
        with self.assertRaisesRegex(ValueError, "早于"):
            extract_candidates(raw, receipt(raw, "2026-11-29T23:59:59+08:00"), [ISBN])
        same_day = "2026-11-30T12:00:00+08:00"
        self.assertEqual(
            extract_candidates(raw, receipt(raw, same_day), [ISBN], cutoff=same_day)["source"]["received_at"],
            same_day,
        )

    def test_command_reads_the_prior_receipt_formats_without_writing(self):
        raw = page()
        stamp = receipt(raw)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / (stamp.source_sha256 + ".raw")
            original.write_bytes(raw)
            records = root / "receipts.json"
            earlier_format = {
                "url": URL, "status": 200, "sha256": stamp.source_sha256,
                "bytes": len(raw), "received_at": RECEIVED,
            }
            records.write_bytes(canonical_bytes([earlier_format]))
            before = {path.name: path.read_bytes() for path in root.iterdir()}
            with redirect_stdout(StringIO()) as output:
                main(["--archive", folder, "--receipts", str(records), "--source-url", URL, "--isbn", SECOND])
            self.assertEqual([row["isbn"] for row in json.loads(output.getvalue())["candidates"]], [SECOND])
            self.assertEqual({path.name: path.read_bytes() for path in root.iterdir()}, before)

            records.write_bytes(canonical_bytes(stamp.as_dict()))
            self.assertEqual(read_candidates(root, records, URL, [ISBN])["source"], stamp.as_dict())

            other = page().replace("另一运营".encode(), "新版运营".encode())
            newer = receipt(other, "2026-12-03T10:02:03+08:00")
            (root / (newer.source_sha256 + ".raw")).write_bytes(other)
            records.write_bytes(canonical_bytes([earlier_format, newer.as_dict()]))
            with self.assertRaisesRegex(ValueError, "唯一成功收件"):
                read_candidates(root, records, URL, [ISBN])
            selected = read_candidates(root, records, URL, [ISBN], digest=stamp.source_sha256)
            self.assertEqual(selected["source"]["received_at"], RECEIVED)

    def test_mixed_receipts_and_legacy_records_without_status_are_rejected(self):
        raw = page()
        stamp = receipt(raw)
        old = {"url": URL, "received_at": RECEIVED, "bytes": len(raw), "sha256": stamp.source_sha256}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / (stamp.source_sha256 + ".raw")).write_bytes(raw)
            records = root / "receipts.json"
            records.write_bytes(canonical_bytes(old))
            with self.assertRaisesRegex(ValueError, "HTTP 200"):
                read_candidates(root, records, URL, [ISBN])
            for changes in ({}, {"sha256": "0" * 64}, {"bytes": 1}):
                with self.subTest(changes=changes):
                    mixed = {**old, **stamp.as_dict(), "status": 200, **changes}
                    records.write_bytes(canonical_bytes(mixed))
                    with self.assertRaisesRegex(ValueError, "不得混用"):
                        read_candidates(root, records, URL, [ISBN], digest=stamp.source_sha256)
            repeated = {**stamp.as_dict(), "received_at": "2026-12-03T12:00:00+08:00"}
            records.write_bytes(canonical_bytes([stamp.as_dict(), repeated]))
            with self.assertRaisesRegex(ValueError, "唯一成功收件"):
                read_candidates(root, records, URL, [ISBN], digest=stamp.source_sha256)

    def test_processing_requires_local_archived_bytes(self):
        raw = page()
        stamp = receipt(raw)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            records = root / "receipts.json"
            records.write_bytes(canonical_bytes(stamp.as_dict()))
            outside = root / "other-source"
            outside.write_bytes(raw)
            (root / (stamp.source_sha256 + ".raw")).symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "普通文件"):
                read_candidates(root, records, URL, [ISBN])

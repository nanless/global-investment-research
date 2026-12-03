"""Read selected game approval rows from a previously received NPPA original."""

from __future__ import annotations

import argparse
from datetime import date, datetime
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re

from ..gir_core.cas import validate_sha256
from ..gir_core.json_io import read_json, sha256_bytes
from ..gir_core.time_cst import CST, parse_iso_aware
from .http import FetchReceipt


_SOURCE = re.compile(
    r"https://www\.nppa\.gov\.cn/bsfw/jggs/yxspjg/gcwlyxspxx/"
    r"(?P<month>20[0-9]{4})/t(?P<day>20[0-9]{6})_[0-9]+\.html"
)
_HEADER = ["序号", "名称", "申报类别", "出版单位", "运营单位", "批复文号", "出版物号", "批准时间"]
_CATEGORY = re.compile(r"""\bvar\s+_sblb\s*=\s*(['"])([^'"\r\n]*)\1\s*;""")
_ISBN = re.compile(r"97[89]-[0-9]+-[0-9]+-[0-9]+-[0-9]")
_APPROVAL_NUMBER = re.compile(r"国新出审(?:〔20[0-9]{2}〕|\[20[0-9]{2}\])[0-9]+号")


class _ApprovalPage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[tuple[list[str], list[str]]]] = []
        self.publication_days: list[str] = []
        self.table: list[tuple[list[str], list[str]]] | None = None
        self.row: tuple[list[str], list[str]] | None = None
        self.cell: list[str] | None = None
        self.publication: list[str] | None = None
        self.in_script = False

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "table" and "tableOrder" in (attrs.get("class") or "").split():
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = ([], [])
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []
        elif tag == "script" and self.row is not None:
            self.in_script = True
        elif tag == "span" and "m3pageFun_s1" in (attrs.get("class") or "").split():
            self.publication = []

    def handle_data(self, data):
        if self.in_script and self.row is not None:
            self.row[1].append(data)
        elif self.cell is not None:
            self.cell.append(data)
        if self.publication is not None:
            self.publication.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None and self.row is not None:
            self.row[0].append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None and self.table is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None
        elif tag == "script":
            self.in_script = False
        elif tag == "span" and self.publication is not None:
            self.publication_days.append("".join(self.publication).strip())
            self.publication = None


def _source_day(url: str) -> date:
    match = _SOURCE.fullmatch(url)
    if not match or match["month"] != match["day"][:6]:
        raise ValueError("需要国家新闻出版署国产网络游戏审批信息的官方原页地址")
    return datetime.strptime(match["day"], "%Y%m%d").date()


def _valid_isbn(isbn: str) -> bool:
    return bool(_ISBN.fullmatch(isbn)) and len(isbn.replace("-", "")) == 13


def extract_candidates(raw: bytes, receipt: FetchReceipt, isbns, *, cutoff: str | None = None) -> dict:
    declared_day = _source_day(receipt.url)
    received = parse_iso_aware(receipt.received_at)
    if received.astimezone(CST).date() < declared_day:
        raise ValueError("收件日早于官源页面公布日")
    if cutoff is not None and received > parse_iso_aware(cutoff):
        raise ValueError("指定截点尚未收到这份官源原件")
    if receipt.byte_length != len(raw) or receipt.source_sha256 != sha256_bytes(raw):
        raise ValueError("原件字节长度或摘要与收件记录不符")
    chosen = list(isbns)
    if not chosen or any(not _valid_isbn(isbn) for isbn in chosen) or len(set(chosen)) != len(chosen):
        raise ValueError("请提供至少一个不重复的带连字符 ISBN")

    page = _ApprovalPage()
    page.feed(raw.decode("utf-8"))
    page.close()
    if page.publication_days != [declared_day.isoformat()]:
        raise ValueError("官源正文公布日缺失或与原页路径不一致")
    tables = [table for table in page.tables if table and table[0][0] == _HEADER]
    if len(tables) != 1 or len(tables[0]) < 2:
        raise ValueError("未找到唯一且非空的国产游戏审批表")

    matches = {}
    seen_numbers, seen_isbns = set(), set()
    rows = tables[0][1:]
    for ordinal, (cells, scripts) in enumerate(rows, 1):
        # Some NPPA originals omit the platform cell from the HTML and fill
        # it from a literal variable in that row's script.
        categories = _CATEGORY.findall("".join(scripts))
        if categories:
            if len(cells) != len(_HEADER) - 1 or len(categories) != 1:
                raise ValueError("同一审批行存在冲突的申报类别")
            cells = [*cells[:2], unescape(categories[0][1]).strip(), *cells[2:]]
        if len(cells) != len(_HEADER) or cells[0] != str(ordinal):
            raise ValueError("审批表的列数或行号不连续")
        _, title, category, publisher, operator, approval_number, isbn_cell, approved = cells
        isbn_parts = isbn_cell.split()
        isbn = isbn_parts[1] if len(isbn_parts) == 2 and isbn_parts[0] == "ISBN" else ""
        if (
            not title or not publisher or not operator or not _APPROVAL_NUMBER.fullmatch(approval_number)
            or not _valid_isbn(isbn) or approval_number in seen_numbers or isbn in seen_isbns
        ):
            raise ValueError("审批行的主体、文号或 ISBN 缺失或重复")
        seen_numbers.add(approval_number)
        seen_isbns.add(isbn)
        approval_day = datetime.strptime(approved, "%Y年%m月%d日").date()
        if approval_day > declared_day:
            raise ValueError("审批日期晚于官源公布日")
        if isbn in chosen:
            matches[isbn] = {
                "row": ordinal,
                "title": title,
                "platform": category or None,
                "publisher": publisher,
                "operator": operator,
                "approval_number": approval_number,
                "isbn": isbn,
                "approval_date": approval_day.isoformat(),
            }
    if set(matches) != set(chosen):
        raise ValueError("原件没有包含全部所选 ISBN")
    return {
        "use": "weekly_watch_candidate",
        "publication_date": declared_day.isoformat(),
        "time_precision": "day",
        "published_at": None,
        "observed_row_count": len(rows),
        "source": receipt.as_dict(),
        "candidates": [matches[isbn] for isbn in chosen],
    }


def _archive_receipt(record: dict) -> FetchReceipt:
    old_keys = {"sha256", "bytes"}
    standard_keys = {"source_sha256", "byte_length"}
    if old_keys & record.keys():
        if standard_keys & record.keys() or not old_keys <= record.keys():
            raise ValueError("旧式与标准收件字段不得混用或缺失")
        if type(record.get("status")) is not int or record["status"] != 200:
            raise ValueError("旧式收件须明确记录 HTTP 200")
        digest, length = record["sha256"], record["bytes"]
    elif standard_keys <= record.keys():
        digest, length = record["source_sha256"], record["byte_length"]
    else:
        raise ValueError("收件需要完整的摘要与字节长度")
    if type(length) is not int or length <= 0 or not isinstance(record.get("received_at"), str):
        raise ValueError("收件记录缺实际时刻或字节长度")
    return FetchReceipt(record["url"], record["received_at"], validate_sha256(digest), length)


def read_candidates(archive: Path, receipts: Path, url: str, isbns, *,
                    digest: str | None = None, cutoff: str | None = None) -> dict:
    _source_day(url)
    if digest is not None:
        validate_sha256(digest)
    entries = read_json(receipts)
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise ValueError("收件清单须为对象或对象数组")
    matching = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("url") != url:
            continue
        if "status" in entry and (type(entry["status"]) is not int or entry["status"] != 200):
            continue
        receipt = _archive_receipt(entry)
        if digest is None or receipt.source_sha256 == digest:
            matching.append(receipt)
    if len(matching) != 1:
        raise ValueError("未找到唯一成功收件，请核对地址、摘要和收件记录")
    receipt = matching[0]
    original = archive / (receipt.source_sha256 + ".raw")
    if original.is_symlink() or not original.is_file():
        raise ValueError("原件须为归档目录下的普通文件")
    return extract_candidates(original.read_bytes(), receipt, isbns, cutoff=cutoff)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--isbn", action="append", required=True)
    parser.add_argument("--source-sha256")
    parser.add_argument("--cutoff", help="可选的带时区查询截点")
    args = parser.parse_args(argv)
    try:
        result = read_candidates(
            args.archive, args.receipts, args.source_url, args.isbn,
            digest=args.source_sha256, cutoff=args.cutoff,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Manually archive a quarterly 10-Q copy published by Microsoft Investor Relations."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
from errno import ELOOP
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import re
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree
from zipfile import ZipFile
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.cas import validate_sha256
    from .gir_core.http_transport import sec_user_agent
    from .gir_core.json_io import canonical_bytes, sha256_bytes
    from .gir_core.time_cst import parse_iso_aware
else:
    from gir_core.cas import validate_sha256
    from gir_core.http_transport import sec_user_agent
    from gir_core.json_io import canonical_bytes, sha256_bytes
    from gir_core.time_cst import parse_iso_aware

CATALOG = "https://www.microsoft.com/en-us/investor/sec-filings"
USER_AGENT = sec_user_agent()
QUARTERS = {
    1: ("First", 9, 30, "September"),
    2: ("Second", 12, 31, "December"),
    3: ("Third", 3, 31, "March"),
}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_BYTES = 12 * 1024 * 1024


class CatalogLinks(HTMLParser):
    def __init__(self, label):
        super().__init__()
        self.label = label
        self.links = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "li" and attrs.get("slot") == "link-list-data" and attrs.get("arialabel") == self.label:
            self.links.append(attrs.get("link"))


def catalog_link(raw, fiscal_year, quarter):
    if fiscal_year not in range(2000, 2100) or quarter not in QUARTERS:
        raise ValueError("请输入四位财年及第 1、2 或 3 季度")
    year = fiscal_year % 100
    parser = CatalogLinks(f"FY{year:02d} {QUARTERS[quarter][0]} quarter Form 10Q")
    parser.feed(raw.decode("utf-8"))
    expected = f"https://aka.ms/MSFT_FY{year:02d}Q{quarter}_10Q"
    if parser.links != [expected]:
        raise ValueError("微软目录缺唯一且匹配的季度链接")
    return expected


def document_url(location, fiscal_year, quarter):
    viewer = urlsplit(location)
    parameters = parse_qs(viewer.query, keep_blank_values=True)
    urls = parameters.get("src", [])
    if (
        (viewer.scheme, viewer.netloc, viewer.path) != ("https", "view.officeapps.live.com", "/op/view.aspx")
        or set(parameters) != {"src"}
        or len(urls) != 1
        or viewer.fragment
    ):
        raise ValueError("无法确认微软目录提供的 Word 查看链接")
    asset = urlsplit(urls[0])
    base = f"/is/content/microsoftcorp/msft_fy{fiscal_year % 100:02d}q{quarter}_10q"
    if (
        asset.scheme != "https"
        or asset.netloc != "cdn-dynmedia-1.microsoft.com"
        or asset.path.lower() not in {base, base + ".docx"}
        or asset.query
        or asset.fragment
    ):
        raise ValueError("Word 查看链接缺匹配的微软原文件地址")
    return urls[0]


def report_period(raw, fiscal_year, quarter):
    _, month, day, month_name = QUARTERS[quarter]
    end = date(fiscal_year - (quarter < 3), month, day)
    with ZipFile(BytesIO(raw)) as document:
        xml = document.getinfo("word/document.xml")
        if xml.file_size > MAX_BYTES:
            raise ValueError("Word 正文超出大小上限")
        root = ElementTree.fromstring(document.read(xml))
    names = set()
    for paragraph in root.iter(WORD_NS + "p"):
        content = "".join(text.text or "" for text in paragraph.iter(WORD_NS + "t"))
        names.add(" ".join(content.upper().split()))
        if len(names) >= 70:
            break
    report_day = f"{month_name} {day}, {end.year}".upper()
    if not {"FORM 10-Q", "MICROSOFT CORPORATION", f"FOR THE QUARTERLY PERIOD ENDED {report_day}"} <= names:
        raise ValueError("Word 表头和预期公司、表单或报告期不符")
    return end.isoformat()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url):
    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        response = build_opener(NoRedirect()).open(request, timeout=15)
    except HTTPError as exc:
        if not 300 <= exc.code < 400:
            exc.close()
            raise
        response = exc
    with response:
        raw = response.read(MAX_BYTES + 1)
        received = datetime.now(timezone.utc).isoformat()
        record = {
            "url": url,
            "http_status": response.code,
            "content_type": response.headers.get_content_type(),
            "location": response.headers.get("Location"),
            "received_at": received,
            "sha256": sha256_bytes(raw),
            "bytes": len(raw),
        }
    if len(raw) > MAX_BYTES:
        raise ValueError("响应超出大小上限")
    return record, raw


def evidence(fiscal_year, quarter, catalog, short_link, document):
    index, index_body = catalog
    short, _ = short_link
    original, original_body = document
    if index["url"] != CATALOG or index["http_status"] != 200 or index["content_type"] != "text/html":
        raise ValueError("微软目录应返回成功的网页响应")
    if short["url"] != catalog_link(index_body, fiscal_year, quarter) or short["http_status"] not in REDIRECT_STATUSES:
        raise ValueError("微软目录短链应返回公布的 Word 查看地址")
    target = document_url(short["location"] or "", fiscal_year, quarter)
    if original["url"] != target or original["http_status"] != 200 or original["content_type"] != DOCX:
        raise ValueError("微软原文件应返回成功的 Word 响应")
    documents = [index, short, original]
    arrivals = [datetime.fromisoformat(row["received_at"]) for row in documents]
    if any(value.utcoffset() is None for value in arrivals) or arrivals != sorted(arrivals):
        raise ValueError("收件时间需有时区且与实际取件顺序一致")
    period_end = report_period(original_body, fiscal_year, quarter)
    after_period = datetime.combine(
        date.fromisoformat(period_end) + timedelta(days=1), time.min, ZoneInfo("America/Los_Angeles")
    )
    if arrivals[-1] < after_period:
        raise ValueError("微软原件收件时间早于报告期结束")
    return {
        "schema_version": 1,
        "source": "microsoft_investor_relations",
        "coverage": "issuer_copy_of_selected_quarterly_report",
        "ticker": "MSFT",
        "form": "10-Q",
        "fiscal_year": fiscal_year,
        "quarter": quarter,
        "period_end": period_end,
        "publication_at": None,
        "known_at": original["received_at"],
        "responses": documents,
    }


def read_regular(path):
    if path.is_symlink():
        raise ValueError(f"归档须为本地常规文件：{path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        if exc.errno == ELOOP:
            raise ValueError(f"归档须为本地常规文件：{path.name}") from exc
        raise
    with os.fdopen(descriptor, "rb") as file:
        if not S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError(f"归档须为本地常规文件：{path.name}")
        raw = file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"归档文件超出大小上限：{path.name}")
    return raw


def store(folder, suffix, raw):
    path = folder / (sha256_bytes(raw) + suffix)
    with NamedTemporaryFile(dir=folder) as staged:
        staged.write(raw)
        staged.flush()
        os.fsync(staged.fileno())
        try:
            # Install complete bytes without replacing a prior receipt or original.
            os.link(staged.name, path)
        except FileExistsError:
            if read_regular(path) != raw:
                raise ValueError(f"已存文件与地址摘要不符：{path.name}")
    return path


def capture(folder, fiscal_year, quarter, *, download=fetch):
    catalog = download(CATALOG)
    index, raw = catalog
    if index["http_status"] != 200 or index["content_type"] != "text/html":
        raise ValueError("微软目录应返回成功的网页响应")
    short = download(catalog_link(raw, fiscal_year, quarter))
    link, _ = short
    if link["http_status"] not in REDIRECT_STATUSES:
        raise ValueError("微软目录短链应返回公布的 Word 查看地址")
    original = download(document_url(link["location"] or "", fiscal_year, quarter))
    bundle = (catalog, short, original)
    receipt = evidence(fiscal_year, quarter, *bundle)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for record, raw in bundle:
        if sha256_bytes(raw) != record["sha256"] or len(raw) != record["bytes"]:
            raise ValueError("收件摘要和原始字节不符")
        store(folder, ".raw", raw)
    return store(folder, ".json", canonical_bytes(receipt))


def verify(receipt_path, *, cutoff=None):
    raw = read_regular(receipt_path)
    if receipt_path.name != sha256_bytes(raw) + ".json":
        raise ValueError("收件清单摘要和文件名不符")
    receipt = json.loads(raw)
    responses = []
    for row in receipt["responses"]:
        digest = validate_sha256(row["sha256"])
        response = read_regular(receipt_path.with_name(digest + ".raw"))
        if sha256_bytes(response) != digest or len(response) != row["bytes"]:
            raise ValueError("收件摘要和原始字节不符")
        responses.append((row, response))
    expected = evidence(receipt["fiscal_year"], receipt["quarter"], *responses)
    if raw != canonical_bytes(expected):
        raise ValueError("收件清单和原始资料不符")
    if cutoff is not None:
        if cutoff.utcoffset() is None:
            raise ValueError("截点需有时区")
        if datetime.fromisoformat(expected["known_at"]) > cutoff:
            raise ValueError("截点时仍未收到微软原件")
    return expected


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("capture")
    collect.add_argument("fiscal_year", type=int)
    collect.add_argument("quarter", choices=tuple(QUARTERS), type=int)
    collect.add_argument("output", type=Path)
    check = sub.add_parser("verify")
    check.add_argument("receipt", type=Path)
    check.add_argument("--cutoff", type=parse_iso_aware)
    args = cli.parse_args()
    if args.command == "capture":
        output = args.output.resolve()
        if any((parent / ".git").exists() for parent in (output, *output.parents)):
            cli.error("请将原件保存到仓库之外的隔离目录")
        print(capture(output, args.fiscal_year, args.quarter))
    else:
        print(json.dumps(verify(args.receipt, cutoff=args.cutoff), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

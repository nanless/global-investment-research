import datetime
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sys
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from scripts import microsoft_ir_receipt as ir
from scripts.gir_core.json_io import canonical_bytes, sha256_bytes


SHORT = "https://aka.ms/MSFT_FY27Q1_10Q"
DOCUMENT = "https://cdn-dynmedia-1.microsoft.com/is/content/microsoftcorp/MSFT_FY27q1_10Q.docx"
LOCATION = "https://view.officeapps.live.com/op/view.aspx?src=" + DOCUMENT


def word(issuer="Microsoft Corporation", date="September 30, 2026"):
    data = BytesIO()
    paragraphs = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in (
        "Form 10-Q", issuer, f"For the Quarterly Period Ended {date}",
    ))
    with ZipFile(data, "w") as archive:
        entry = ZipInfo("word/document.xml", date_time=(2026, 12, 2, 18, 0, 0))
        archive.writestr(
            entry,
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{paragraphs}</w:body></w:document>",
        )
    return data.getvalue()


def fixture(location=LOCATION, document=None, duplicate=False):
    link = f'<li slot="link-list-data" arialabel="FY27 First quarter Form 10Q" link="{SHORT}">'
    rows = [
        (ir.CATALOG, 200, "text/html", None, (link * (2 if duplicate else 1)).encode()),
        (SHORT, 302, "text/html", location, b""),
        (DOCUMENT, 200, ir.DOCX, None, word() if document is None else document),
    ]
    entries = {}
    for seq, (url, status, kind, target, raw) in enumerate(rows):
        entries[url] = ({
            "url": url,
            "http_status": status,
            "content_type": kind,
            "location": target,
            "received_at": f"2026-12-02T18:00:0{seq}+00:00",
            "sha256": sha256_bytes(raw),
            "bytes": len(raw),
        }, raw)
    return entries


class MicrosoftIrReceiptTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)
        self.folder = Path(self.sandbox.name) / "receipts"

    def collect(self, **options):
        entries = fixture(**options)
        return ir.capture(self.folder, 2027, 1, download=entries.__getitem__)

    def test_store_and_verify_selected_word_copy_offline(self):
        receipt = self.collect()
        files = {str(file): file.stat().st_mtime_ns for file in self.folder.iterdir()}
        self.assertEqual(self.collect(), receipt)
        self.assertEqual({str(file): file.stat().st_mtime_ns for file in self.folder.iterdir()}, files)
        with patch.object(ir, "build_opener", side_effect=AssertionError("unexpected network")):
            result = ir.verify(receipt)
        self.assertEqual(result["coverage"], "issuer_copy_of_selected_quarterly_report")
        self.assertIsNone(result["publication_at"])
        self.assertEqual(result["known_at"], "2026-12-02T18:00:02+00:00")
        self.assertEqual(result["period_end"], "2026-09-30")
        self.assertEqual([row["url"] for row in result["responses"]], [ir.CATALOG, SHORT, DOCUMENT])
        self.assertEqual(len(files), 4)

    def test_old_and_naive_cutoffs_rejected_but_exact_receipt_accepted(self):
        receipt = self.collect()
        parse = datetime.datetime.fromisoformat
        with self.assertRaisesRegex(ValueError, "仍未收到"):
            ir.verify(receipt, cutoff=parse("2026-12-03T02:00:01+08:00"))
        with self.assertRaisesRegex(ValueError, "需有时区"):
            ir.verify(receipt, cutoff=parse("2026-12-03T02:00:02"))
        self.assertEqual(ir.verify(receipt, cutoff=parse("2026-12-03T02:00:02+08:00"))["ticker"], "MSFT")

    def test_cli_accepts_utc_z_designator(self):
        receipt = self.collect()
        arguments = ["microsoft_ir_receipt.py", "verify", str(receipt), "--cutoff", "2026-12-02T18:00:02Z"]
        with patch.object(sys, "argv", arguments), redirect_stdout(StringIO()) as output:
            ir.main()
        self.assertEqual(json.loads(output.getvalue())["ticker"], "MSFT")

    def test_unsafe_redirect_is_rejected_without_third_request(self):
        foreign = LOCATION.replace("cdn-dynmedia-1.microsoft.com", "elsewhere.example")
        entries = fixture(location=foreign)
        with patch.object(ir, "fetch", side_effect=AssertionError("unexpected network")):
            examined = []
            def download(url):
                examined.append(url)
                return entries[url]
            with self.assertRaisesRegex(ValueError, "原文件地址"):
                ir.capture(self.folder, 2027, 1, download=download)
        self.assertEqual(examined, [ir.CATALOG, SHORT])
        self.assertFalse(self.folder.exists())

    def test_catalog_duplicates_and_wrong_document_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "唯一"):
            self.collect(duplicate=True)
        for invalid in (word(issuer="Other Corporation"), word(date="September 30, 2025")):
            with self.assertRaisesRegex(ValueError, "报告期不符"):
                self.collect(document=invalid)
        self.assertFalse(self.folder.exists())

    def test_official_extensionless_word_url_and_third_quarter(self):
        original = DOCUMENT.replace("FY27q1", "FY26q3").removesuffix(".docx")
        self.assertEqual(ir.document_url(LOCATION.replace(DOCUMENT, original), 2026, 3), original)
        self.assertEqual(ir.report_period(word(date="March 31, 2026"), 2026, 3), "2026-03-31")

    def test_backdated_quarter_is_rejected_even_with_new_manifest_digest(self):
        receipt = self.collect()
        record = ir.verify(receipt)
        for entry in record["responses"]:
            entry["received_at"] = "2026-09-30T23:59:00-07:00"
        record["known_at"] = record["responses"][-1]["received_at"]
        raw = canonical_bytes(record)
        backdated = self.folder / (sha256_bytes(raw) + ".json")
        backdated.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "早于报告期结束"):
            ir.verify(backdated)

    def test_archive_symlink_rejected_for_manifest_and_original(self):
        receipt = self.collect()
        record = ir.verify(receipt)
        external = self.folder.parent / receipt.name
        receipt.rename(external)
        receipt.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "本地常规文件"):
            ir.verify(receipt)
        receipt.unlink()
        external.rename(receipt)
        document = self.folder / (record["responses"][-1]["sha256"] + ".raw")
        external = self.folder.parent / document.name
        document.rename(external)
        document.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "本地常规文件"):
            ir.verify(receipt)
        with self.assertRaisesRegex(ValueError, "本地常规文件"):
            self.collect()
        self.assertTrue(document.is_symlink())

    def test_changed_raw_or_fabricated_publication_clock_is_rejected(self):
        receipt = self.collect()
        data = ir.verify(receipt)
        data["publication_at"] = "2026-09-30T20:00:00+00:00"
        raw = canonical_bytes(data)
        forged = receipt.with_name(sha256_bytes(raw) + ".json")
        forged.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "原始资料不符"):
            ir.verify(forged)
        receipt.with_name(data["responses"][-1]["sha256"] + ".raw").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "原始字节不符"):
            ir.verify(receipt)


if __name__ == "__main__":
    unittest.main()

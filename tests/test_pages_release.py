from gzip import compress
from http.client import BadStatusLine
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote, unquote, urlsplit
from zlib import error as GzipError

from scripts import lint_site, pages_release


class PagesResourceTests(unittest.TestCase):
    def test_unrecognized_output_is_rejected_before_any_stamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            homepage = b"<head></head>"
            for name in pages_release.RELEASE_FILES:
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(homepage if name == "index.html" else b"fixture")
            marker = site / ".nojekyll"
            marker.touch()
            extra = site / "assets" / "draft.json"
            extra.write_text("{}")
            with self.assertRaisesRegex(ValueError, "assets/draft.json"):
                pages_release.write_release(site, "a" * 40, "2026-12-03_1800")
            self.assertEqual((site / "index.html").read_bytes(), homepage)
            self.assertFalse((site / pages_release.MANIFEST_PATH).exists())
            extra.unlink()
            extra.symlink_to(site / "index.html")
            with self.assertRaisesRegex(ValueError, "assets/draft.json"):
                pages_release.validate_output_tree(site)
            extra.unlink()
            pages_release.validate_output_tree(site)
            pages_release.write_release(site, "a" * 40, "2026-12-03_1800")

    def test_nested_resources_match_transport_limits_and_manifest_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            for name in pages_release.RELEASE_FILES:
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"<head></head>" if name == "index.html" else b"fixture")
            snapshot = site / "research/snapshots/archive"
            snapshot.mkdir(parents=True)
            edition, sha = "2026-12-02_1800", "a" * 40
            for size in (0, pages_release.MAX_RESOURCE_BYTES + 1, 1):
                entries = {"index.html": b"x", "scorecard.html": b"x" * size, ".nojekyll": b""}
                for name, body in entries.items():
                    (snapshot / name).write_bytes(body)
                payload = json.dumps({"files": {k: pages_release.hash_bytes(v) for k, v in entries.items()}}).encode()
                (snapshot / "snapshot.json").write_bytes(payload)
                (site / "archive.html").write_text(
                    f'<a href="research/snapshots/archive/index.html" data-snapshot-sha256="{pages_release.hash_bytes(payload)}">old</a>')
                if size != 1:
                    with self.assertRaisesRegex(ValueError, "scorecard.html"):
                        pages_release.write_release(site, sha, edition)
                    continue
                pages_release.write_release(site, sha, edition)
            path = site / pages_release.MANIFEST_PATH
            expected = pages_release.hash_bytes(path.read_bytes())
            manifest = json.loads(path.read_bytes())
            hashes = {k: manifest["files"][k] for k in pages_release.COPIED_ASSETS}
            with patch.object(pages_release, "_fetch", return_value=path.read_bytes() + b" "):
                with self.assertRaisesRegex(ValueError, "Actions build receipt"):
                    pages_release.verify_release(sha, edition, "org/repo", hashes, timeout=1, manifest_sha256=expected)
            manifest["schema_version"] = 6
            with patch.object(pages_release, "_fetch", return_value=json.dumps(manifest).encode()):
                with self.assertRaisesRegex(ValueError, "schema required"):
                    pages_release.verify_release(sha, edition, "org/repo", hashes, timeout=1, minimum_schema=7)

    def test_all_built_articles_and_quote_clock_are_checked_against_public_bytes(self):
        commit, edition = "a" * 40, "2026-11-30_1800"
        articles = ["daily/gold-2026-11-24-1630.html", "daily/hk-stock-2026-11-29-1800-r3.html",
                    "research/2026-12-01-历史复核.html"]
        clock = "assets/kline-quote-clock.json"
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            for name in (*pages_release.RELEASE_FILES, *articles):
                target = site / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(b"<head></head>" if name == "index.html" else name.encode())
            archive = "".join(f'<a href="{quote(path)}">report</a>' for path in articles)
            (site / "archive.html").write_text(archive)
            pages_release.write_release(site, commit, edition)
            manifest = json.loads((site / pages_release.MANIFEST_PATH).read_bytes())
            self.assertEqual(set(manifest["files"]), {*pages_release.RELEASE_FILES, *articles})
            trusted = {key: manifest["files"][key] for key in pages_release.COPIED_ASSETS}
            requests = []

            def fetch(url, _timeout):
                path = unquote(urlsplit(url).path).removeprefix("/project/") or "index.html"
                requests.append(path)
                return (site / path).read_bytes()

            with patch.object(pages_release, "_fetch", side_effect=fetch):
                def verify():
                    pages_release.verify_release(commit, edition, "example/project", trusted, timeout=15)

                verify()
                self.assertEqual(set(requests), {*manifest["files"], pages_release.MANIFEST_PATH})
                for name in (*articles, clock, "asset-news.html"):
                    with self.subTest(stale=name):
                        original = (site / name).read_bytes()
                        (site / name).write_bytes(b"cached old bytes")
                        with self.assertRaisesRegex(ValueError, "does not match the release hash"):
                            verify()
                        (site / name).write_bytes(original)
                for bad in ("research/../index.html", "research/2026-12-01-%2fetc.html",
                            "research/2026-12-01-test.html?host=x", "//other.invalid/index.html"):
                    with self.subTest(untrusted=bad):
                        tampered = {**manifest, "files": {**manifest["files"], bad: "0" * 64}}
                        (site / pages_release.MANIFEST_PATH).write_text(json.dumps(tampered))
                        requests.clear()
                        with self.assertRaisesRegex(ValueError, "unexpected resource path"):
                            verify()
                        self.assertEqual(requests, [pages_release.MANIFEST_PATH])
                manifest["files"].pop(articles[0])
                (site / pages_release.MANIFEST_PATH).write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, "archive and release article lists differ"):
                    verify()
            (site / "archive.html").write_text(archive.replace(quote(articles[0]), ""))
            with self.assertRaisesRegex(ValueError, "archive and release article lists differ"):
                pages_release.write_release(site, commit, edition)

    def test_first_parent_is_edition_floor_but_same_edition_hotfix_is_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                    cwd=repo, text=True,
                ).strip()

            git("init", "-q")
            site = repo / "untracked-site"
            for name in pages_release.RELEASE_FILES:
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"<html>\n<head>\n</head>\n</html>" if name == "index.html" else name.encode())

            def stamp(edition: str, note: str):
                for name in pages_release.EDITION_PATHS:
                    path = repo / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps({"edition_id": edition, "note": note}), encoding="utf-8")
                git("add", *pages_release.EDITION_PATHS)
                git("commit", "-qm", note)
                head = git("rev-parse", "HEAD")
                with patch.object(pages_release, "ROOT", repo), patch.object(
                    sys, "argv", ["pages_release.py", "--site", str(site), "--commit", head],
                ), patch.dict(os.environ, {"GIR_PAGES_PUSH_BEFORE": ""}):
                    return pages_release.main()

            self.assertEqual(stamp("2026-11-28_1800_r2", "Root edition"), 0)
            self.assertEqual(stamp("2026-11-28_1800_r2", "Same edition hotfix"), 0)
            with patch("sys.stderr"):
                with self.assertRaises(SystemExit) as caught:
                    stamp("2026-11-28_1130", "Same-day edition rollback")
            self.assertEqual(caught.exception.code, 1)
            self.assertEqual(json.loads((site / pages_release.MANIFEST_PATH).read_bytes())["edition_id"], "2026-11-28_1800_r2")

    def test_push_before_detects_rollback_across_a_shallow_multi_commit_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            origin, checkout = base / "origin", base / "checkout"
            origin.mkdir()

            def git(repo, *args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                    cwd=repo, text=True, stderr=subprocess.PIPE,
                ).strip()

            git(origin, "init", "-q")

            def record(edition):
                for relative in pages_release.EDITION_PATHS:
                    path = origin / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps({"edition_id": edition}), encoding="utf-8")
                git(origin, "add", *pages_release.EDITION_PATHS)
                git(origin, "commit", "-qm", edition)
                return git(origin, "rev-parse", "HEAD")

            before = record("2026-11-28_1800")
            record("2026-11-28_0730")
            current = record("2026-11-28_1130")
            git(base, "clone", "-q", "--depth=2", origin.as_uri(), str(checkout))
            with self.assertRaises(subprocess.CalledProcessError):
                git(checkout, "cat-file", "-e", f"{before}^{{commit}}")
            pages_release._check_parent_edition(checkout, current, "2026-11-28_1130")
            with self.assertRaisesRegex(ValueError, "cannot go back.*2026-11-28_1800.*before the push"):
                pages_release._check_push_edition(checkout, before, "2026-11-28_1130")
            git(checkout, "cat-file", "-e", f"{before}^{{commit}}")

    def test_response_header_failure_is_reported_as_transport_error(self):
        opener = Mock()
        opener.open.side_effect = BadStatusLine("bad response header")
        with patch.object(pages_release, "build_opener", return_value=opener):
            with self.assertRaisesRegex(OSError, "invalid or incomplete"):
                pages_release._fetch("https://example.github.io/project/index.html", 8)

    def test_dripping_body_still_respects_the_deadline(self):
        url = "https://example.github.io/project/index.html"
        clock = 0.0

        def next_chunk(_size):
            nonlocal clock
            clock += 0.4
            return b"x"

        response = Mock(status=200, headers={"Content-Encoding": "identity"})
        response.geturl.return_value = url
        response.read1.side_effect = next_chunk
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=response)
        opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.object(pages_release, "build_opener", return_value=opener), patch.object(
            pages_release.time, "monotonic", side_effect=lambda: clock,
        ):
            with self.assertRaisesRegex(TimeoutError, "Timed out reading"):
                pages_release._fetch(url, 1.0)
        self.assertEqual(response.read1.call_count, 3)

    def test_fetch_decodes_gzip_to_the_original_resource_bytes(self):
        url = "https://example.github.io/project/charts.html"
        body = b"<!doctype html>" + bytes(range(256)) * 512
        opener = self._gzip_opener(url, compress(body))
        with patch.object(pages_release, "build_opener", return_value=opener):
            self.assertEqual(pages_release._fetch(url, 8), body)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Accept-encoding"), "gzip")

    def test_fetch_rejects_incomplete_or_invalid_compressed_data(self):
        url = "https://example.github.io/project/charts.html"
        compressed = compress(b"verified content")
        invalid_deflate = compressed[:10] + b"\x07" + compressed[11:]
        for payload, cause in ((compressed[:-5], EOFError), (invalid_deflate, GzipError)):
            with self.subTest(cause=cause), patch.object(
                pages_release, "build_opener", return_value=self._gzip_opener(url, payload),
            ):
                with self.assertRaisesRegex(OSError, "invalid or incomplete") as caught:
                    pages_release._fetch(url, 8)
                self.assertIsInstance(caught.exception.__cause__, cause)

    def test_fetch_limits_decoded_gzip_size(self):
        url = "https://example.github.io/project/charts.html"
        opener = self._gzip_opener(url, compress(b"a" * 8192))
        with patch.object(pages_release, "build_opener", return_value=opener), patch.object(
            pages_release, "MAX_RESOURCE_BYTES", 64,
        ):
            with self.assertRaisesRegex(ValueError, "oversized"):
                pages_release._fetch(url, 8)

    def test_fetch_stops_reading_dripping_gzip_before_decompression_finishes(self):
        url = "https://example.github.io/project/charts.html"
        payload = BytesIO(compress(b"") * 30 + compress(b"late content"))
        opener = self._gzip_opener(url, b"")
        response = opener.open.return_value.__enter__.return_value
        clock = 0.0

        def receive(size):
            nonlocal clock
            clock += 0.2
            return payload.read(min(size, 3))

        response.read1.side_effect = receive
        with patch.object(pages_release, "build_opener", return_value=opener), patch.object(
            pages_release.time, "monotonic", side_effect=lambda: clock,
        ):
            with self.assertRaisesRegex(TimeoutError, "Timed out reading"):
                pages_release._fetch(url, 1.0)
        self.assertLessEqual(response.read1.call_count, 6)

    @staticmethod
    def _gzip_opener(url, payload):
        response = Mock(status=200, headers={"Content-Encoding": "gzip"})
        response.geturl.return_value = url
        response.read1.side_effect = BytesIO(payload).read
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=response)
        opener.open.return_value.__exit__ = Mock(return_value=False)
        return opener

    def test_latest_daily_and_double_reads_detect_a_mixed_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            for name in pages_release.RELEASE_FILES:
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"<html>\n<head>\n</head>\n</html>" if name == "index.html" else name.encode())
            edition, commit = "2026-11-28_1130", "a" * 40
            pages_release.write_release(site, commit, edition)
            expected = {
                name: pages_release.hash_bytes((site / name).read_bytes()) for name in pages_release.COPIED_ASSETS
            }
            stale_article = "daily/hk-stock-latest.html"
            manifest_reads = 0

            def fetch(url, _timeout):
                nonlocal manifest_reads
                name = urlsplit(url).path.removeprefix("/project/") or "index.html"
                if name == pages_release.MANIFEST_PATH:
                    manifest_reads += 1
                if manifest_reads == 1 and name == stale_article:
                    return b"old HTML still served by the CDN"
                return (site / name).read_bytes()

            with patch.object(pages_release, "_fetch", side_effect=fetch):
                with self.assertRaisesRegex(ValueError, stale_article):
                    pages_release.verify_release(commit, edition, "example/project", expected, timeout=15)

            manifest_reads = 0

            def rolled_forward(url, _timeout):
                nonlocal manifest_reads
                name = urlsplit(url).path.removeprefix("/project/") or "index.html"
                body = (site / name).read_bytes()
                if name == pages_release.MANIFEST_PATH:
                    manifest_reads += 1
                    if manifest_reads == 2:
                        later = json.loads(body)
                        later["commit"] = "b" * 40
                        body = json.dumps(later).encode()
                return body

            with patch.object(pages_release, "_fetch", side_effect=rolled_forward):
                with self.assertRaisesRegex(ValueError, "changed while checking"):
                    pages_release.verify_release(commit, edition, "example/project", expected, timeout=15)

    def test_new_release_covers_channel_details_and_can_read_legacy_receipts(self):
        required = {*lint_site.REQUIRED_NONEMPTY_FILES, *pages_release.COPIED_ASSETS}
        required.update(f"channels/{channel}.html" for channel in lint_site.REQUIRED_MULTI_ASSET_CHANNELS)
        self.assertEqual(required, set(pages_release.RELEASE_FILES))
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            for name in pages_release.RELEASE_FILES:
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"<head>\n</head>" if name == "index.html" else name.encode())
            edition, commit = "2026-11-28_1130", "a" * 40
            pages_release.write_release(site, commit, edition)
            manifest_path = site / pages_release.MANIFEST_PATH
            manifest = json.loads(manifest_path.read_bytes())
            self.assertEqual(manifest["schema_version"], 8)
            hashes = {name: manifest["files"][name] for name in pages_release.COPIED_ASSETS}
            channel = "channels/qdii_mrf.html"
            (site / channel).write_bytes(b"stale channel")

            def fetch(url, _timeout):
                path = urlsplit(url).path.removeprefix("/project/") or "index.html"
                return (site / path).read_bytes()

            with patch.object(pages_release, "_fetch", side_effect=fetch):
                with self.assertRaisesRegex(ValueError, channel):
                    pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                (site / channel).write_bytes(channel.encode())
                (site / "equity-research.html").write_bytes(b"stale research")
                with self.assertRaisesRegex(ValueError, "equity-research.html"):
                    pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                (site / "equity-research.html").write_bytes(b"equity-research.html")
                manifest["schema_version"] = 7
                manifest["files"].pop("asset-news.html")
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                manifest["schema_version"] = 5
                manifest["files"].pop("assets/kline-quote-clock.json")
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                manifest["schema_version"] = 4
                manifest["files"].pop("non-equity-research.html")
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                manifest["schema_version"] = 3
                manifest["files"].pop("equity-accuracy.html")
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                manifest["schema_version"] = 2
                manifest["files"].pop("equity-research.html")
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)
                manifest["schema_version"] = 1
                manifest["files"] = {name: manifest["files"][name] for name in pages_release.LEGACY_RELEASE_FILES}
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                pages_release.verify_release(commit, edition, "example/project", hashes, timeout=15)

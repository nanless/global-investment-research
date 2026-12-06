#!/usr/bin/env python3
"""Stamp and verify the revision, articles and resources served by GitHub Pages."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date
from gzip import GzipFile
import hashlib
from html.parser import HTMLParser
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from zlib import error as GzipError

if __package__:
    from .accuracy_table_assets import row_part_paths
    from .fetch_kline_data import ALL_SHARDS_ORDER
else:
    from accuracy_table_assets import row_part_paths
    from fetch_kline_data import ALL_SHARDS_ORDER

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = "assets/release.json"
COPIED_ASSETS = {
    "assets/app.css": "scripts/web_assets/app.css",
    "assets/app.js": "scripts/web_assets/app.js",
    "assets/kline.js": "scripts/web_assets/kline.js",
    "assets/klines/manifest.json": "equity/state/klines/manifest.json",
    **{f"assets/klines/{shard}.json": f"equity/state/klines/{shard}.json" for shard in ALL_SHARDS_ORDER},
}
LEGACY_RELEASE_FILES = (
    "index.html", "charts.html", "screener.html",
    *(f"daily/{market}-latest.html" for market in ("gold", "a-share", "hk-stock", "us-stock")),
    *COPIED_ASSETS,
)
# Preserve the serialized resource contract when the site's lint requirements change.
V2_RELEASE_FILES = (
    *LEGACY_RELEASE_FILES,
    "channels.html", "etfs.html", "guide.html", "scorecard.html", "archive.html",
    "manifest.json", "assets/favicon.svg",
    *(f"reports/{market}.html" for market in ("gold", "a-share", "hk-stock", "us-stock")),
    *(f"channels/{channel}.html" for channel in (
        "reverse_repo", "large_cds", "fx_deposits_wm", "bonds", "funds_wm", "savings_insurance",
        "tax_advantaged_accounts", "qdii_mrf", "convertible_bonds", "c_reits", "commodity_etfs",
        "private_funds_trust",
    )),
)
V3_RELEASE_FILES = (*V2_RELEASE_FILES, "equity-research.html")
V4_RELEASE_FILES = (*V3_RELEASE_FILES, "equity-accuracy.html")
V5_RELEASE_FILES = (*V4_RELEASE_FILES, "non-equity-research.html")
V6_RELEASE_FILES = (*V5_RELEASE_FILES, "assets/kline-quote-clock.json")
RELEASE_FILES = (*V6_RELEASE_FILES, "asset-news.html")
LAB_ONLY_PAGES = (
    "asset-news.html",
    "equity-accuracy.html",
    "equity-research.html",
    "non-equity-research.html",
)
PWA_ASSETS = (
    "sw.js",
    "assets/icon-192.png",
    "assets/icon-512.png",
)
V9_READER_BASE_FILES = tuple(path for path in RELEASE_FILES if path not in LAB_ONLY_PAGES)
V9_READER_RELEASE_FILES = (*V9_READER_BASE_FILES, *PWA_ASSETS)
CURRENT_LAB_SCHEMA_VERSION = 8
CURRENT_READER_SCHEMA_VERSION = 9
FIXED_FILES_BY_VERSION = {
    1: LEGACY_RELEASE_FILES, 2: V2_RELEASE_FILES, 3: V3_RELEASE_FILES,
    4: V4_RELEASE_FILES, 5: V5_RELEASE_FILES, 6: V6_RELEASE_FILES, 7: V6_RELEASE_FILES,
    8: RELEASE_FILES,
    9: V9_READER_BASE_FILES,
}
DATED_DAILY = re.compile(
    r"daily/(?:a-share|hk-stock|us-stock|gold)-(\d{4}-\d\d-\d\d)-"
    r"(?:[01]\d|2[0-3])[0-5]\d(?:-r[1-9]\d*)?\.html", re.ASCII,
)
DATED_RESEARCH = re.compile(r"research/(\d{4}-\d\d-\d\d)-[^/\\?#%\x00-\x1f\x7f]+\.html")
EDITION_PATHS = ("gold/data_snapshot.json", "equity/state/market_state.json")
SHA_RE = re.compile(r"[a-f0-9]{40}")
HASH_RE = re.compile(r"[a-f0-9]{64}")
EDITION_RE = re.compile(r"\d{4}-\d{2}-\d{2}_(?:0730|1130|1800)(?:_r(?:[2-9]|[1-9]\d+))?")
REPOSITORY_RE = re.compile(r"([a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)/([\w.-]+)", re.ASCII)
META_RE = re.compile(rb'  <meta name="gir-release-commit" content="[a-f0-9]{40}">\n')
MAX_RESOURCE_BYTES = 8 * 1024 * 1024
ACTIONS_MANIFEST_RECEIPT = "GIR_PAGES_MANIFEST_SHA256"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _valid_edition(value: object) -> bool:
    if not isinstance(value, str) or not EDITION_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return False
    return True


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field in Pages release data: {key!r}")
        result[key] = value
    return result


def edition_from_snapshots(snapshots: list[bytes]) -> str:
    if len(snapshots) != len(EDITION_PATHS):
        raise ValueError("Both source snapshots are required for a Pages release.")
    editions = []
    for raw in snapshots:
        snapshot = json.loads(raw, object_pairs_hook=_unique_object)
        edition = snapshot.get("edition_id") if isinstance(snapshot, dict) else None
        if not _valid_edition(edition):
            raise ValueError("Pages release requires a valid edition_id in both source snapshots.")
        editions.append(edition)
    if len(set(editions)) != 1:
        raise ValueError("Pages release requires matching source snapshot editions.")
    return editions[0]


def _edition_order(edition: str) -> tuple[date, int, int]:
    parts = edition.split("_")
    return date.fromisoformat(parts[0]), int(parts[1]), int(parts[2][1:]) if len(parts) == 3 else 1


def _check_baseline_edition(root: Path, revision: str, edition: str, label: str) -> None:
    try:
        snapshots = [
            subprocess.check_output(
                ["git", "cat-file", "blob", f"{revision}:{path}"], cwd=root, timeout=10,
            )
            for path in EDITION_PATHS
        ]
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Cannot read both snapshots from {label}.") from exc
    previous_edition = edition_from_snapshots(snapshots)
    if _edition_order(edition) < _edition_order(previous_edition):
        raise ValueError(f"Pages release cannot go back from {previous_edition} to {edition} ({label}).")


def _check_parent_edition(root: Path, commit: str, edition: str) -> None:
    # Inspect the actual commit header. A shallow boundary must never be mistaken for a root commit.
    raw = subprocess.check_output(["git", "cat-file", "commit", commit], cwd=root, timeout=10)
    header = raw.split(b"\n\n", 1)[0].splitlines()
    parent = next((line.decode("ascii").removeprefix("parent ") for line in header if line.startswith(b"parent ")), None)
    if parent is not None:
        _check_baseline_edition(root, parent, edition, "the first parent of the Pages commit")


def _check_push_edition(root: Path, before: str, edition: str) -> None:
    if not before or before == "0" * 40:
        return
    if not SHA_RE.fullmatch(before):
        raise ValueError("Invalid GitHub push.before commit for the Pages edition check.")
    found = subprocess.run(
        ["git", "cat-file", "-e", f"{before}^{{commit}}"], cwd=root, capture_output=True, timeout=10,
    )
    if found.returncode:
        try:
            subprocess.run(
                ["git", "fetch", "--no-tags", "--depth=1", "origin", before], cwd=root, check=True, timeout=30,
            )
        except subprocess.CalledProcessError as exc:
            raise ValueError("Cannot retrieve the original main commit for the Pages push edition check.") from exc
    _check_baseline_edition(root, before, edition, "the main commit before the push")


def hash_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _commit_meta(commit: str) -> bytes:
    return f'  <meta name="gir-release-commit" content="{commit}">'.encode("ascii")


def _is_archived_article(path: str) -> bool:
    match = DATED_DAILY.fullmatch(path) or DATED_RESEARCH.fullmatch(path)
    if match is None:
        return False
    try:
        date.fromisoformat(match[1])
        return len(path.rsplit("/", 1)[1].encode("utf-8")) <= 255
    except (ValueError, UnicodeError):
        return False


class _ArchiveLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.articles: set[str] = set()
        self.snapshots: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href") or ""
        if "data-snapshot-sha256" in dict(attrs):
            digest = dict(attrs)["data-snapshot-sha256"]
            if not re.fullmatch(r"research/snapshots/[a-z0-9-]+/index\.html", href) or not HASH_RE.fullmatch(digest or ""):
                raise ValueError("Invalid nested Pages snapshot reference.")
            manifest = href.removesuffix("index.html") + "snapshot.json"
            if manifest in self.snapshots:
                raise ValueError("Duplicate nested Pages snapshot.")
            self.snapshots[manifest] = digest
        if href.startswith(("daily/", "research/")):
            path = unquote(urlsplit(href).path)
            if _is_archived_article(path):
                self.articles.add(path)


def _check_archive_links(content: bytes, articles: set[str] | None = None) -> dict[str, str]:
    archive = _ArchiveLinks()
    archive.feed(content.decode("utf-8"))
    archive.close()
    if articles is not None and archive.articles != articles:
        difference = sorted(archive.articles ^ articles)
        raise ValueError(f"Pages archive and release article lists differ: {', '.join(difference[:3])}")


    return archive.snapshots


def _snapshot_files(path: str, raw: bytes) -> dict[str, str]:
    manifest = json.loads(raw, object_pairs_hook=_unique_object)
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, dict) or not {"index.html", "scorecard.html"} <= files.keys():
        raise ValueError("Incomplete nested Pages snapshot manifest.")
    result = {}
    for name, digest in files.items():
        valid_name = name == ".nojekyll" or all(
            re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) for part in name.split("/")
        )
        if name == "snapshot.json" or not valid_name or not isinstance(digest, str) or not HASH_RE.fullmatch(digest):
            raise ValueError("Invalid nested Pages snapshot resource.")
        result[path.rsplit("/", 1)[0] + "/" + name] = digest
    return result


class _AccuracyDetails(HTMLParser):
    def __init__(self):
        super().__init__()
        self.resources: set[str] = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        paths = row_part_paths(attributes)
        if "data-detail-src" in attributes:
            paths.append(attributes["data-detail-src"])
        for path in paths:
            if not isinstance(path, str) or not re.fullmatch(r"assets/accuracy/[a-z0-9_-]+-[0-9a-f]{16}\.json", path):
                raise ValueError("Invalid accuracy detail resource.")
            self.resources.add(path)


def _detail_links(page: bytes) -> set[str]:
    parser = _AccuracyDetails()
    parser.feed(page.decode())
    parser.close()
    return parser.resources


def _check_resource_size(path: str, size: int) -> None:
    if size > MAX_RESOURCE_BYTES:
        raise ValueError(f"Pages returned an oversized release resource: {path}")
    if size == 0 and path.rsplit("/", 1)[-1] != ".nojekyll":
        raise ValueError(f"Pages returned an empty release resource: {path}")


def check_nested_snapshots(site: Path, snapshots: dict[str, str] | None = None) -> None:
    """Verify the archive's snapshot receipts without changing the generated site."""
    if snapshots is None:
        snapshots = _check_archive_links((site / "archive.html").read_bytes())
    installed = {p.relative_to(site).as_posix() for p in (site / "research/snapshots").glob("*/snapshot.json")}
    if installed != snapshots.keys():
        raise ValueError("Nested Pages snapshot list differs from the archive.")
    for path, digest in snapshots.items():
        _check_resource_size(path, (site / path).stat().st_size)
        raw = (site / path).read_bytes()
        if hash_bytes(raw) != digest:
            raise ValueError("Nested Pages snapshot manifest changed.")
        children = _snapshot_files(path, raw)
        subtree = {f.relative_to(site).as_posix() for f in (site / path).parent.rglob("*") if f.is_file()}
        if subtree != set(children) | {path}:
            raise ValueError("Nested Pages snapshot resource list differs from its manifest.")
        for child, child_hash in children.items():
            target = site / child
            _check_resource_size(child, target.stat().st_size)
            if target.resolve() != site.resolve() / child or hash_bytes(target.read_bytes()) != child_hash:
                raise ValueError(f"Nested Pages snapshot changed: {child}")


def resolve_site_profile(site: Path, profile: str = "auto") -> str:
    """Resolve portal build profile ('reader' or 'lab') from manifest.json or explicit flag."""
    if profile not in {"auto", "reader", "lab"}:
        raise ValueError(f"Unsupported Pages site profile: {profile!r}")
    manifest_profile: str | None = None
    manifest_path = site / "manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            manifest = json.loads(manifest_path.read_bytes(), object_pairs_hook=_unique_object)
        except (OSError, UnicodeDecodeError, ValueError):
            manifest = None
        if isinstance(manifest, dict) and manifest.get("site_profile") is not None:
            candidate = manifest.get("site_profile")
            if candidate not in {"reader", "lab"}:
                raise ValueError(f"Invalid site_profile in manifest.json: {candidate!r}")
            manifest_profile = candidate
    if profile != "auto":
        if manifest_profile is not None and manifest_profile != profile:
            raise ValueError(
                f"Requested profile {profile!r} disagrees with manifest.json site_profile {manifest_profile!r}."
            )
        return profile
    if manifest_profile is not None:
        return manifest_profile
    return "reader" if not (site / "asset-news.html").exists() else "lab"


def _present_pwa_assets(site: Path) -> tuple[str, ...]:
    return tuple(
        rel for rel in PWA_ASSETS
        if (site / rel).exists() and not (site / rel).is_symlink() and (site / rel).is_file()
    )


def _expected_release_files(site: Path, site_profile: str) -> tuple[str, ...]:
    base = V9_READER_BASE_FILES if site_profile == "reader" else RELEASE_FILES
    return (*base, *_present_pwa_assets(site))


def _site_resources(
    site: Path, *, profile: str = "auto",
) -> tuple[str, tuple[str, ...], set[str], dict[str, str], set[str], bytes]:
    site_profile = resolve_site_profile(site, profile)
    fixed_files = _expected_release_files(site, site_profile)
    fixed_set = set(fixed_files)
    articles: set[str] = set()
    for folder in ("daily", "research"):
        if (site / folder).is_symlink():
            raise ValueError(f"Unexpected symlink in Pages release: {folder}")
        for file in (site / folder).glob("*.html"):
            path = file.relative_to(site).as_posix()
            if file.is_symlink() or (path not in fixed_set and not _is_archived_article(path)):
                raise ValueError(f"Unexpected article path in Pages release: {path}")
            if path not in fixed_set:
                articles.add(path)
    snapshots = _check_archive_links((site / "archive.html").read_bytes(), articles)
    check_nested_snapshots(site, snapshots)
    homepage = (site / "index.html").read_bytes()
    if site_profile == "lab":
        details = _detail_links((site / "equity-accuracy.html").read_bytes())
        if details != {p.relative_to(site).as_posix() for p in (site / "assets/accuracy").glob("*.json")}:
            raise ValueError("Accuracy detail resources disagree with the published page.")
    else:
        details = set()
        accuracy_dir = site / "assets/accuracy"
        if accuracy_dir.exists() or accuracy_dir.is_symlink():
            raise ValueError("Reader Pages release must not include lab accuracy detail resources.")
    watch = "assets/watch-catalog.js"
    references_watch = b'src="assets/watch-catalog.js"' in homepage
    if references_watch != (site / watch).is_file():
        raise ValueError("Watch catalogue and homepage reference differ.")
    if references_watch:
        details.add(watch)
    return site_profile, fixed_files, articles, snapshots, details, homepage


def _check_output_tree(site: Path, files: set[str], snapshots: dict[str, str]) -> set[str]:
    for path in snapshots:
        files.add(path)
        files.update(_snapshot_files(path, (site / path).read_bytes()))
    for marker in (".nojekyll", MANIFEST_PATH):
        if (site / marker).is_file():
            files.add(marker)
    if ".nojekyll" in files and (site / ".nojekyll").stat().st_size != 0:
        raise ValueError("The Pages .nojekyll marker must be empty.")
    directories = {folder.as_posix() for file in files for folder in Path(file).parents}
    missing = set(files)
    for path in site.rglob("*"):
        name = path.relative_to(site).as_posix()
        if path.is_symlink() or not (name in files and path.is_file() or name in directories and path.is_dir()):
            raise ValueError(f"Unexpected file or directory in the Pages output: {name}")
        missing.discard(name)
    if missing:
        raise ValueError(f"Pages output is missing {sorted(missing)[0]}.")
    return files


def validate_output_tree(site: Path, *, profile: str = "auto") -> set[str]:
    """Accept only the complete portal output and its declared assets and snapshots."""
    _site_profile, fixed_files, articles, snapshots, details, _ = _site_resources(site, profile=profile)
    return _check_output_tree(site, set(fixed_files) | articles | details, snapshots)


def _build_file_hashes(site: Path, files: set[str]) -> dict[str, str]:
    result = {}
    for name in sorted(files - {"manifest.json", MANIFEST_PATH}):
        raw = (site / name).read_bytes()
        # Pages adds its commit marker only after the generator has returned.
        result[name] = hash_bytes(META_RE.sub(b"", raw) if name == "index.html" else raw)
    return result


def _portal_metadata_bytes(metadata: dict) -> bytes:
    return json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8")


def record_output_ownership(site: Path) -> None:
    files = validate_output_tree(site)
    path = site / "manifest.json"
    metadata = json.loads(path.read_bytes(), object_pairs_hook=_unique_object)
    metadata["gir_build"] = {"version": 1, "metadata_sha256": hash_bytes(_portal_metadata_bytes(metadata)),
                             "files": _build_file_hashes(site, files)}
    path.write_bytes(_portal_metadata_bytes(metadata))


def verify_output_ownership(site: Path) -> None:
    site_profile = resolve_site_profile(site)
    files = validate_output_tree(site, profile=site_profile)
    manifest_bytes = (site / "manifest.json").read_bytes()
    metadata = json.loads(manifest_bytes, object_pairs_hook=_unique_object)
    if not isinstance(metadata, dict) or metadata.get("short_name") != "全球投研" or metadata.get("start_url") != "./":
        raise ValueError("Missing the portal's build identity.")
    owner = metadata.get("gir_build")
    if not isinstance(owner, dict) or owner.get("version") != 1 or not isinstance(owner.get("files"), dict):
        raise ValueError("Missing the portal's output-ownership receipt.")
    contents = {key: value for key, value in metadata.items() if key != "gir_build"}
    if manifest_bytes != _portal_metadata_bytes(metadata) or owner.get("metadata_sha256") != hash_bytes(
            _portal_metadata_bytes(contents)):
        raise ValueError("File differs from the portal's ownership receipt: manifest.json")
    expected = _build_file_hashes(site, files)
    if owner["files"] != expected:
        difference = sorted(name for name in owner["files"].keys() | expected
                            if owner["files"].get(name) != expected.get(name))
        raise ValueError(f"File differs from the portal's ownership receipt: {difference[0]}")
    if MANIFEST_PATH in files:
        release = json.loads((site / MANIFEST_PATH).read_bytes(), object_pairs_hook=_unique_object)
        signed = release.get("files") if isinstance(release, dict) else None
        expected_schema = (
            CURRENT_READER_SCHEMA_VERSION if site_profile == "reader" else CURRENT_LAB_SCHEMA_VERSION
        )
        resources = {name for name in files
                     if name not in {".nojekyll", MANIFEST_PATH} and not name.startswith("research/snapshots/")}
        if (not isinstance(signed, dict) or release.get("schema_version") != expected_schema
                or signed.keys() != resources
                or any(hash_bytes((site / name).read_bytes()) != sha for name, sha in signed.items())):
            raise ValueError("The existing Pages release receipt is invalid.")


def write_release(site: Path, commit: str, edition: str, *, profile: str = "auto") -> None:
    if not SHA_RE.fullmatch(commit) or not _valid_edition(edition):
        raise ValueError("Invalid commit or edition for the Pages release.")
    site_profile, fixed_files, articles, snapshots, details, homepage = _site_resources(site, profile=profile)
    _check_output_tree(site, set(fixed_files) | articles | details, snapshots)
    homepage = META_RE.sub(b"", homepage)
    if homepage.count(b"</head>") != 1:
        raise ValueError("The Pages homepage must have one closing head tag.")
    homepage = homepage.replace(b"</head>", _commit_meta(commit) + b"\n</head>", 1)
    digests = {}
    for name in (*fixed_files, *sorted(articles), *sorted(details)):
        file = site / name
        size = len(homepage) if name == "index.html" else file.stat().st_size
        _check_resource_size(name, size)
        digests[name] = hash_bytes(homepage if name == "index.html" else file.read_bytes())
    schema_version = (
        CURRENT_READER_SCHEMA_VERSION if site_profile == "reader" else CURRENT_LAB_SCHEMA_VERSION
    )
    manifest = {
        "schema_version": schema_version,
        "site_profile": site_profile,
        "commit": commit,
        "edition_id": edition,
        "files": digests,
    }
    manifest["snapshots"] = snapshots
    manifest["detail_resources"] = sorted(details)
    serialized = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    if len(serialized) > MAX_RESOURCE_BYTES:
        raise ValueError("The Pages release manifest is too large to verify.")
    (site / "index.html").write_bytes(homepage)
    (site / MANIFEST_PATH).write_bytes(serialized)


class _DeadlineReader:
    """Apply the resource deadline to each network chunk requested by gzip."""

    def __init__(self, response, deadline: float):
        self.response = response
        self.deadline = deadline

    def read(self, size: int) -> bytes:
        # gzip expects this call to fill `size` bytes unless the response ends.
        data = bytearray()
        while len(data) < size:
            if time.monotonic() >= self.deadline:
                raise TimeoutError("Timed out reading a public Pages resource.")
            chunk = self.response.read1(size - len(data))
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)


def _fetch(url: str, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    request = Request(url, headers={
        "Cache-Control": "no-cache, no-store",
        "Pragma": "no-cache",
        "Accept-Encoding": "gzip",
    })
    try:
        with build_opener(_NoRedirect()).open(request, timeout=min(timeout, 8.0)) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError("Pages returned an unexpected URL or HTTP status.")
            encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
            if encoding not in {"gzip", "identity"}:
                raise ValueError("Pages returned an unsupported content encoding.")
            # Hash the decoded resource and enforce the size limit even for highly compressed responses.
            content = bytearray()
            if encoding == "gzip":
                body = GzipFile(fileobj=_DeadlineReader(response, deadline), mode="rb")
            else:
                body = nullcontext(response)
            with body as stream:
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out reading a public Pages resource.")
                    chunk = stream.read1(min(64 * 1024, MAX_RESOURCE_BYTES + 1 - len(content)))
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out reading a public Pages resource.")
                    if not chunk:
                        break
                    content.extend(chunk)
                    if len(content) > MAX_RESOURCE_BYTES:
                        _check_resource_size(urlsplit(url).path, len(content))
            _check_resource_size(urlsplit(url).path, len(content))
            return bytes(content)
    except (HTTPException, EOFError, GzipError) as exc:
        raise OSError("The Pages response was invalid or incomplete.") from exc


def verify_release(
    commit: str, edition: str, repository: str, source_hashes: dict[str, str], *, timeout: float,
    minimum_schema: int = 1, manifest_sha256: str | None = None,
) -> None:
    match = REPOSITORY_RE.fullmatch(repository)
    if not match or not SHA_RE.fullmatch(commit) or not _valid_edition(edition):
        raise ValueError("Invalid commit, edition or repository for Pages verification.")
    owner, repo = match.groups()
    if repo in (".", "..") or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Invalid repository path or timeout for Pages verification.")
    if not isinstance(source_hashes, dict) or set(source_hashes) != set(COPIED_ASSETS):
        raise ValueError("Pages verification requires hashes for all committed static assets.")
    # This portal deliberately uses the GitHub-owned Pages origin and its repository path.
    prefix = f"https://{owner.lower()}.github.io/"
    if repo.lower() != f"{owner.lower()}.github.io":
        prefix += f"{repo}/"
    deadline = time.monotonic() + timeout

    def fetch_resource(path: str) -> bytes:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Timed out checking public Pages resources.")
        query = urlencode({"release": commit, "verify": uuid4().hex})
        body = _fetch(f"{prefix}{quote(path)}?{query}", left)
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out checking public Pages resources.")
        return body

    release_bytes = fetch_resource(MANIFEST_PATH)
    if manifest_sha256 is not None and hash_bytes(release_bytes) != manifest_sha256:
        raise ValueError("The public Pages release manifest differs from the Actions build receipt.")
    try:
        manifest = json.loads(release_bytes, object_pairs_hook=_unique_object)
    except RecursionError as exc:
        raise ValueError("The public Pages release manifest is too deeply nested.") from exc
    if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] not in FIXED_FILES_BY_VERSION):
        raise ValueError("The public Pages release manifest has an unsupported schema.")
    version = manifest["schema_version"]
    if version < minimum_schema:
        raise ValueError("The public Pages manifest predates the schema required by the target commit.")
    fixed_files = FIXED_FILES_BY_VERSION[version]
    live_profile = manifest.get("site_profile")
    if version == CURRENT_READER_SCHEMA_VERSION:
        if live_profile != "reader":
            raise ValueError("The public Pages release manifest has an invalid site_profile for schema v9.")
    elif live_profile is not None and live_profile != "lab":
        raise ValueError("The public Pages release manifest has an invalid site_profile.")
    live_commit, live_edition = manifest.get("commit"), manifest.get("edition_id")
    if not isinstance(live_commit, str) or not SHA_RE.fullmatch(live_commit) or not _valid_edition(live_edition):
        raise ValueError("The public Pages release manifest has an invalid commit or edition.")
    if (live_commit, live_edition) != (commit, edition):
        raise ValueError(
            f"The public Pages release is serving {live_commit[:12]} ({live_edition}), "
            f"expected {commit[:12]} ({edition})."
        )
    expected = manifest.get("files")
    if not isinstance(expected, dict) or not set(fixed_files).issubset(expected):
        raise ValueError("The public Pages release manifest does not list every key resource.")
    details = manifest.get("detail_resources", [])
    if (not isinstance(details, list) or any(not isinstance(path, str) or (
        path != "assets/watch-catalog.js" and not re.fullmatch(r"assets/accuracy/[a-z0-9_-]+-[0-9a-f]{16}\.json", path)
    ) for path in details) or len(set(details)) != len(details) or not set(details) <= expected.keys()
            or (version < 7 and details)
            or (version == CURRENT_READER_SCHEMA_VERSION and any(path != "assets/watch-catalog.js" for path in details))):
        raise ValueError("Invalid Pages detail resource inventory.")
    optional_pwa = {path for path in PWA_ASSETS if path in expected} if version >= CURRENT_LAB_SCHEMA_VERSION else set()
    articles = expected.keys() - set(fixed_files) - set(details) - optional_pwa
    if articles and (version < 6 or not all(_is_archived_article(path) for path in articles)):
        raise ValueError("The public Pages release manifest contains an unexpected resource path.")
    if any(not isinstance(digest, str) or not HASH_RE.fullmatch(digest) for digest in expected.values()):
        raise ValueError("The public Pages release manifest has invalid SHA-256 hashes.")
    if any(expected[path] != source_hashes[path] for path in COPIED_ASSETS):
        raise ValueError("The Pages release manifest differs from the committed static assets.")

    snapshots = manifest.get("snapshots", {})
    if version >= 7:
        if (not isinstance(snapshots, dict) or any(
            not re.fullmatch(r"research/snapshots/[a-z0-9-]+/snapshot\.json", path)
            or not isinstance(digest, str) or not HASH_RE.fullmatch(digest)
            for path, digest in snapshots.items()
        )):
            raise ValueError("Invalid nested Pages snapshot inventory.")
    elif snapshots:
        raise ValueError("Unexpected nested Pages snapshot inventory.")

    archive_snapshots = {}

    def verify_file(path: str) -> None:
        body = fetch_resource("" if path == "index.html" else path)
        if hash_bytes(body) != expected[path]:
            raise ValueError(f"Public Pages content does not match the release hash for {path}.")
        if path == "index.html" and _commit_meta(commit) not in body:
            raise ValueError("The public homepage does not identify the expected commit.")
        if path == "index.html" and (b'src="assets/watch-catalog.js"' in body) != ("assets/watch-catalog.js" in details):
            raise ValueError("Watch catalogue and homepage reference differ.")
        if path == "equity-accuracy.html" and version >= 7:
            if _detail_links(body) != set(details) - {"assets/watch-catalog.js"}:
                raise ValueError("Accuracy detail resources disagree with the published page.")
        if path == "archive.html" and version >= 6:
            declared = _check_archive_links(body, articles)
            archive_snapshots.update(declared)
            if version >= 7 and declared != snapshots:
                raise ValueError("Nested Pages snapshot list differs from the archive.")

    release_files = (*fixed_files, *sorted(optional_pwa), *sorted(articles), *details)
    # Consume each body in its worker. Bound the queued requests even for years of archives.
    with ThreadPoolExecutor(max_workers=8) as downloads:
        for start in range(0, len(release_files), 16):
            for _ in downloads.map(verify_file, release_files[start:start + 16]):
                pass
    for path, digest in archive_snapshots.items():
        raw = fetch_resource(path)
        if hash_bytes(raw) != digest:
            raise ValueError(f"Public Pages content does not match the release hash for {path}.")
        children = _snapshot_files(path, raw)
        def verify_child(child: str) -> None:
            if hash_bytes(fetch_resource(child)) != children[child]:
                raise ValueError(f"Public Pages content does not match the release hash for {child}.")
        with ThreadPoolExecutor(max_workers=8) as downloads:
            for _ in downloads.map(verify_child, children):
                pass
    if fetch_resource(MANIFEST_PATH) != release_bytes:
        raise ValueError("The public Pages release changed while checking its resources.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--profile", choices=("auto", "reader", "lab"), default="auto")
    args = parser.parse_args()
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=10).strip()
        if args.commit != head:
            raise ValueError("The Actions commit differs from the checked-out commit.")
        subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], cwd=ROOT, check=True, timeout=10)
        edition = edition_from_snapshots([(ROOT / path).read_bytes() for path in EDITION_PATHS])
        _check_parent_edition(ROOT, head, edition)
        _check_push_edition(ROOT, os.environ.get("GIR_PAGES_PUSH_BEFORE", "").strip(), edition)
        write_release(args.site, head, edition, profile=args.profile)
        digest = hash_bytes((args.site / MANIFEST_PATH).read_bytes())
        print(f"{ACTIONS_MANIFEST_RECEIPT} {head} {digest}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Pages release: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

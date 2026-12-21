"""Phase P3-A tests: Dual-persona portal protocol, pages_release V9, edition_run schema guard,
profile-aware lint_site (S1-S7 + Promotion Gate), verify_card_evidence reader mode, publish_site
profile forwarding, and deploy-pages.yml workflow invariants.
"""

from __future__ import annotations

from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_site, edition_run, lint_site, pages_release, publish_site, verify_card_evidence


def _minimal_html(title: str = "测试页面", body: str = "<h1>测试标题</h1><p>正文内容</p>") -> bytes:
    filler = "<!-- " + ("pad " * 800) + " -->"
    return (
        f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        f'<title>{title}</title></head><body><nav><a href="index.html">首页</a></nav>'
        f'<main>{body}</main>{filler}</body></html>'
    ).encode("utf-8")


def _write_site_tree(
    site: Path,
    files: tuple[str, ...],
    *,
    site_profile: str | None = None,
    extra_manifest: dict | None = None,
    html_overrides: dict[str, bytes] | None = None,
) -> None:
    overrides = html_overrides or {}
    for rel in files:
        target = site / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel in overrides:
            target.write_bytes(overrides[rel])
        elif rel == "manifest.json":
            manifest: dict = {"name": "全球投研", "short_name": "全球投研", "start_url": "./"}
            if site_profile is not None:
                manifest["site_profile"] = site_profile
            if extra_manifest:
                manifest.update(extra_manifest)
            target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        elif rel == "index.html":
            target.write_bytes(_minimal_html("全球投研", "<h1>全球投研</h1><p>首页内容</p>"))
        elif rel == "archive.html":
            target.write_bytes(_minimal_html("历史档案", "<h1>历史档案</h1><p>归档列表</p>"))
        elif rel.endswith(".html"):
            target.write_bytes(_minimal_html(rel, f"<h1>{rel}</h1><p>页面内容</p>"))
        elif rel.endswith(".png"):
            # Minimal valid PNG header signature + payload bytes
            target.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        elif rel == "sw.js":
            target.write_bytes(b"self.addEventListener('install', () => {});\n")
        elif rel.endswith(".json"):
            target.write_text('{"ok": true}\n', encoding="utf-8")
        else:
            target.write_bytes(rel.encode("utf-8"))
    (site / ".nojekyll").touch()


class TestPagesReleaseV9DualPersona(unittest.TestCase):
    def test_historical_versions_preserved_and_v9_constants_exported(self) -> None:
        self.assertEqual(pages_release.CURRENT_LAB_SCHEMA_VERSION, 8)
        self.assertEqual(pages_release.CURRENT_READER_SCHEMA_VERSION, 9)
        self.assertEqual(
            pages_release.LAB_ONLY_PAGES,
            ("asset-news.html", "equity-accuracy.html", "equity-research.html", "non-equity-research.html"),
        )
        # V1..V8 untouched
        self.assertEqual(pages_release.FIXED_FILES_BY_VERSION[8], pages_release.RELEASE_FILES)
        for lab_page in pages_release.LAB_ONLY_PAGES:
            self.assertIn(lab_page, pages_release.FIXED_FILES_BY_VERSION[8])
            self.assertNotIn(lab_page, pages_release.FIXED_FILES_BY_VERSION[9])
            self.assertNotIn(lab_page, pages_release.V9_READER_RELEASE_FILES)
        for pwa in ("sw.js", "assets/icon-192.png", "assets/icon-512.png"):
            self.assertIn(pwa, pages_release.V9_READER_RELEASE_FILES)

    def test_reader_v9_stamp_verify_ownership_and_tamper_checks(self) -> None:
        commit, edition = "a" * 40, "2026-12-06_1800"
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            _write_site_tree(site, pages_release.V9_READER_RELEASE_FILES, site_profile="reader")
            pages_release.record_output_ownership(site)
            pages_release.verify_output_ownership(site)

            pages_release.write_release(site, commit, edition)
            pages_release.verify_output_ownership(site)

            manifest_path = site / pages_release.MANIFEST_PATH
            release = json.loads(manifest_path.read_bytes())
            self.assertEqual(release["schema_version"], 9)
            self.assertEqual(release["site_profile"], "reader")
            for pwa in ("sw.js", "assets/icon-192.png", "assets/icon-512.png"):
                self.assertIn(pwa, release["files"])
            for lab_page in pages_release.LAB_ONLY_PAGES:
                self.assertNotIn(lab_page, release["files"])

            trusted = {k: release["files"][k] for k in pages_release.COPIED_ASSETS}

            def fetch(url: str, _timeout: float) -> bytes:
                path = urlsplit(url).path.removeprefix("/project/") or "index.html"
                return (site / path).read_bytes()

            with patch.object(pages_release, "_fetch", side_effect=fetch):
                pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=9)

                # Tamper with PWA asset sw.js -> caught!
                orig_sw = (site / "sw.js").read_bytes()
                (site / "sw.js").write_bytes(b"tampered sw")
                with self.assertRaisesRegex(ValueError, "does not match the release hash for sw.js"):
                    pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=9)
                (site / "sw.js").write_bytes(orig_sw)

                # Tamper with site_profile on v9 -> caught!
                bad_profile = {**release, "site_profile": "lab"}
                manifest_path.write_text(json.dumps(bad_profile), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "invalid site_profile for schema v9"):
                    pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=9)

                # Inject lab page into v9 manifest -> caught!
                bad_lab = {**release, "files": {**release["files"], "asset-news.html": "0" * 64}}
                manifest_path.write_text(json.dumps(bad_lab), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "unexpected resource path"):
                    pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=9)

                # Inject lab accuracy detail resource into v9 -> caught!
                acc_key = "assets/accuracy/check-0123456789abcdef.json"
                bad_acc = {
                    **release,
                    "files": {**release["files"], acc_key: "0" * 64},
                    "detail_resources": [acc_key],
                }
                manifest_path.write_text(json.dumps(bad_acc), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Invalid Pages detail resource inventory"):
                    pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=9)

                # Restore valid release
                manifest_path.write_text(json.dumps(release), encoding="utf-8")

            # Stray lab page in reader tree fails validation
            (site / "asset-news.html").write_text("stray lab page", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "asset-news.html"):
                pages_release.validate_output_tree(site)
            (site / "asset-news.html").unlink()

            # Stray accuracy directory in reader tree fails validation
            acc_dir = site / "assets/accuracy"
            acc_dir.mkdir(parents=True)
            (acc_dir / "foo-0123456789abcdef.json").write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "lab accuracy detail resources"):
                pages_release.validate_output_tree(site)

    def test_lab_v8_allows_pwa_assets_and_preserves_backward_compat(self) -> None:
        commit, edition = "b" * 40, "2026-12-06_1800"
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            lab_with_pwa = (*pages_release.RELEASE_FILES, *pages_release.PWA_ASSETS)
            _write_site_tree(site, lab_with_pwa, site_profile="lab")
            pages_release.record_output_ownership(site)
            pages_release.verify_output_ownership(site)

            pages_release.write_release(site, commit, edition)
            pages_release.verify_output_ownership(site)

            release = json.loads((site / pages_release.MANIFEST_PATH).read_bytes())
            self.assertEqual(release["schema_version"], 8)
            self.assertEqual(release["site_profile"], "lab")
            for pwa in pages_release.PWA_ASSETS:
                self.assertIn(pwa, release["files"])

            trusted = {k: release["files"][k] for k in pages_release.COPIED_ASSETS}

            def fetch(url: str, _timeout: float) -> bytes:
                path = urlsplit(url).path.removeprefix("/project/") or "index.html"
                return (site / path).read_bytes()

            with patch.object(pages_release, "_fetch", side_effect=fetch):
                pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=8)
                with self.assertRaisesRegex(ValueError, "predates the schema"):
                    pages_release.verify_release(commit, edition, "example/project", trusted, timeout=10, minimum_schema=9)

            # Profile conflict guard
            with self.assertRaisesRegex(ValueError, "disagrees with manifest.json"):
                pages_release.write_release(site, commit, edition, profile="reader")


class TestEditionRunSchemaGuard(unittest.TestCase):
    def test_expected_pages_schema_versions_handles_current_and_legacy_commits(self) -> None:
        live_writer = (ROOT / "scripts/pages_release.py").read_text(encoding="utf-8")
        live_workflow = (ROOT / ".github/workflows/deploy-pages.yml").read_text(encoding="utf-8")

        # Current dual-persona pages_release.py + live reader workflow -> minimum 9, supports (8, 9)
        self.assertEqual(
            edition_run._expected_pages_schema_versions(live_writer, workflow=live_workflow),
            (9, (8, 9)),
        )
        # Explicit lab workflow -> minimum 8, supports (8, 9)
        lab_wf = "run: python3 scripts/pages_release.py --site _site --commit \"$GITHUB_SHA\" --profile lab\n"
        self.assertEqual(
            edition_run._expected_pages_schema_versions(live_writer, workflow=lab_wf),
            (8, (8, 9)),
        )
        # Generic workflow without --profile -> minimum 8, supports (8, 9)
        self.assertEqual(
            edition_run._expected_pages_schema_versions(live_writer, workflow="run: python3 scripts/pages_release.py\n"),
            (8, (8, 9)),
        )

        # Synthetic legacy commits v1, v6/v7 conditional, v8 literal
        self.assertEqual(
            edition_run._expected_pages_schema_versions('manifest = {\n    "schema_version": 1,\n}\n'),
            (1, (1,)),
        )
        v7_writer = 'manifest = {\n    "schema_version": 7 if snapshots or details else 6,\n}\n'
        self.assertEqual(edition_run._expected_pages_schema_versions(v7_writer, has_snapshots=True), (7, (6, 7)))
        self.assertEqual(edition_run._expected_pages_schema_versions(v7_writer, has_snapshots=False), (6, (6, 7)))
        v8_writer = 'manifest = {\n    "schema_version": 8,\n}\n'
        self.assertEqual(edition_run._expected_pages_schema_versions(v8_writer), (8, (8,)))

        with self.assertRaisesRegex(ValueError, "Cannot determine the Pages schema"):
            edition_run._expected_pages_schema_versions("print('no schema here')\n")

    def test_pages_release_proof_end_to_end_on_current_v9_protocol(self) -> None:
        edition = "2026-12-06_1800"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git_base = [
                "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false",
            ]
            subprocess.run([*git_base, "init", "-q", "-b", "main"], cwd=repo, check=True)
            wf = repo / ".github/workflows/deploy-pages.yml"
            wf.parent.mkdir(parents=True)
            wf.write_text((ROOT / ".github/workflows/deploy-pages.yml").read_text(encoding="utf-8"), encoding="utf-8")
            pr = repo / "scripts/pages_release.py"
            pr.parent.mkdir(parents=True)
            pr.write_text((ROOT / "scripts/pages_release.py").read_text(encoding="utf-8"), encoding="utf-8")
            for rel in pages_release.EDITION_PATHS:
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"edition_id": edition}), encoding="utf-8")
            for rel in pages_release.COPIED_ASSETS.values():
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"asset-bytes\n")
            subprocess.run([*git_base, "add", "."], cwd=repo, check=True)
            subprocess.run([*git_base, "commit", "-qm", "v9 dual persona"], cwd=repo, check=True)
            sha = subprocess.check_output([*git_base, "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            with patch.object(edition_run, "ROOT", repo):
                proof = edition_run._pages_release_proof(sha)
            self.assertIsNotNone(proof)
            assert proof is not None
            self.assertEqual(proof.edition, edition)
            self.assertEqual(proof.minimum_schema, 9)
            self.assertTrue(proof.has_actions_receipt)


class TestLintSiteProfileAwareAndPromotionGate(unittest.TestCase):
    def test_profile_auto_detection_and_cli_flags(self) -> None:
        # SSOT constants must come directly from pages_release without drift
        self.assertEqual(lint_site.LAB_ONLY_PAGES, frozenset(pages_release.LAB_ONLY_PAGES))
        self.assertEqual(lint_site.PWA_ASSETS, pages_release.PWA_ASSETS)
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            # Missing manifest.json and no asset-news.html -> delegates to pages_release -> reader
            self.assertEqual(lint_site.resolve_site_profile(site, "auto"), "reader")
            # Legacy lab build with asset-news.html and no site_profile -> lab
            (site / "asset-news.html").write_text("<html></html>", encoding="utf-8")
            (site / "manifest.json").write_text('{"short_name": "全球投研"}', encoding="utf-8")
            self.assertEqual(lint_site.resolve_site_profile(site, "auto"), "lab")
            # manifest.json with reader -> auto detects reader
            (site / "manifest.json").write_text('{"short_name": "全球投研", "site_profile": "reader"}', encoding="utf-8")
            self.assertEqual(lint_site.resolve_site_profile(site, "auto"), "reader")
            # Explicit override returns requested profile so Gate S1 emits structured mismatch error
            self.assertEqual(lint_site.resolve_site_profile(site, "lab"), "lab")
            s1_mismatch: list[str] = []
            lint_site.run_gate_s1(site, s1_mismatch, [], profile="lab")
            self.assertTrue(
                any("disagrees with lint profile='lab'" in e for e in s1_mismatch),
                s1_mismatch,
            )
            # Invalid manifest site_profile falls back to lab in resolve_site_profile so Gate S1 reports it cleanly
            (site / "manifest.json").write_text('{"short_name": "全球投研", "site_profile": "bogus"}', encoding="utf-8")
            self.assertEqual(lint_site.resolve_site_profile(site, "auto"), "lab")
            s1_invalid: list[str] = []
            lint_site.run_gate_s1(site, s1_invalid, [], profile="lab")
            self.assertTrue(
                any("invalid site_profile: 'bogus'" in e for e in s1_invalid),
                s1_invalid,
            )

            with redirect_stderr(StringIO()):
                self.assertEqual(lint_site.main([str(site), "--profile", "invalid"]), 2)
                self.assertEqual(lint_site.main([str(site), "--profile"]), 2)

    def test_gate_s1_reader_requires_pwa_and_forbids_lab_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            _write_site_tree(site, pages_release.V9_READER_RELEASE_FILES, site_profile="reader")
            errors: list[str] = []
            warnings: list[str] = []
            lint_site.run_gate_s1(site, errors, warnings, profile="reader")
            self.assertEqual(errors, [])

            # Missing PWA icon fails S1 in reader mode
            (site / "assets/icon-512.png").unlink()
            errors.clear()
            lint_site.run_gate_s1(site, errors, warnings, profile="reader")
            self.assertTrue(any("assets/icon-512.png" in e for e in errors), errors)
            (site / "assets/icon-512.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

            # Stray lab page fails S1 in reader mode
            (site / "equity-accuracy.html").write_bytes(_minimal_html("lab"))
            errors.clear()
            lint_site.run_gate_s1(site, errors, warnings, profile="reader")
            self.assertTrue(any("must omit lab-only page: equity-accuracy.html" in e for e in errors), errors)

    def test_gate_s2_reader_rejects_dangling_lab_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            bad_index = _minimal_html(
                "全球投研",
                '<h1>全球投研</h1><p><a href="asset-news.html?asset_id=idx_SPX">研究明细</a></p>',
            )
            bad_daily = _minimal_html(
                "A股日报",
                '<h1>A股日报</h1><p><a href="../equity-accuracy.html#challengers">准确度</a></p>',
            )
            _write_site_tree(
                site,
                pages_release.V9_READER_RELEASE_FILES,
                site_profile="reader",
                html_overrides={"index.html": bad_index, "daily/a-share-latest.html": bad_daily},
            )
            s1_errors: list[str] = []
            parsed, _ = lint_site.run_gate_s1(site, s1_errors, [], profile="reader")
            self.assertEqual(s1_errors, [])

            s2_errors: list[str] = []
            lint_site.run_gate_s2(site, parsed, s2_errors, [], profile="reader")
            self.assertTrue(any("asset-news.html" in e and "reader profile forbids" in e for e in s2_errors), s2_errors)
            self.assertTrue(any("equity-accuracy.html" in e and "reader profile forbids" in e for e in s2_errors), s2_errors)

    def test_gate_s5_s6_empty_tbody_and_promotion_gate_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            # 1. Gate S5 catches unmarked empty tbody, comment-only tbody, and false/0 dynamic-tbody bypasses
            for bad_tbody in (
                "<tbody></tbody>",
                "<tbody><!-- comment --></tbody>",
                "<tbody>  <!-- a --> <!-- b --> </tbody>",
                '<tbody data-dynamic-tbody="false"></tbody>',
                '<tbody data-dynamic-tbody="0"></tbody>',
                "<tbody data-dynamic-tbody='false'></tbody>",
                "<tbody data-dynamic-tbody='0'></tbody>",
                "<tbody data-dynamic-tbody=false></tbody>",
                "<tbody data-dynamic-tbody=0></tbody>",
            ):
                with self.subTest(bad_tbody=bad_tbody):
                    bad_html = _minimal_html(
                        "全球投研",
                        f'<h1>全球投研</h1><div class="table-wrap"><table><thead><tr><th>标的</th></tr></thead>{bad_tbody}</table></div>',
                    )
                    doc = lint_site.parse_html_file("index.html", site / "index.html", bad_html.decode("utf-8"))
                    s5_errors: list[str] = []
                    lint_site.run_gate_s5(site, [], {"index.html": doc}, s5_errors, [])
                    self.assertTrue(
                        any("[S5]" in e and "empty <tbody></tbody>" in e for e in s5_errors),
                        f"{bad_tbody} was not rejected by S5: {s5_errors}",
                    )
                    # Deduplication: Gate S6 must NOT emit a duplicate empty <tbody> error
                    s6_dedup_errors: list[str] = []
                    lint_site.run_gate_s6(
                        {"index.html": doc},
                        {"new_buy_allowed": True},
                        {"markets": {}},
                        s6_dedup_errors,
                        [],
                        already_checked_json_gold=True,
                        profile="reader",
                        site_manifest={"site_profile": "reader", "promotion_gate_status": {"promoted": False, "mode": "vol_only"}},
                    )
                    self.assertFalse(
                        any("empty <tbody></tbody>" in e for e in s6_dedup_errors),
                        f"Gate S6 duplicated S5 empty-tbody error: {s6_dedup_errors}",
                    )

            # 2. Gate S5 permits explicit truthy/boolean data-dynamic-tbody markers
            for ok_tbody in (
                '<tbody id="dyn" data-dynamic-tbody="1"></tbody>',
                '<tbody data-dynamic-tbody="true"></tbody>',
                "<tbody data-dynamic-tbody='1'></tbody>",
                "<tbody data-dynamic-tbody='true'></tbody>",
                "<tbody data-dynamic-tbody=1></tbody>",
                "<tbody data-dynamic-tbody=true></tbody>",
                "<tbody data-dynamic-tbody></tbody>",
                '<tbody data-dynamic-tbody class="dyn-body"></tbody>',
            ):
                with self.subTest(ok_tbody=ok_tbody):
                    ok_html = _minimal_html(
                        "全球投研",
                        f'<h1>全球投研</h1><div class="table-wrap"><table><thead><tr><th>标的</th></tr></thead>{ok_tbody}</table></div>',
                    )
                    self.assertFalse(lint_site._has_unexpected_empty_tbody(ok_html.decode("utf-8")))
                    ok_doc = lint_site.parse_html_file("index.html", site / "index.html", ok_html.decode("utf-8"))
                    s5_ok_errors: list[str] = []
                    lint_site.run_gate_s5(site, [], {"index.html": ok_doc}, s5_ok_errors, [])
                    self.assertFalse(any("empty <tbody></tbody>" in e for e in s5_ok_errors), s5_ok_errors)

            # 3. Promotion Gate rejects quoted, unquoted, and bare-boolean unpromoted markers unconditionally,
            #    including when manifest.json reports partial track promotion (1/6 tracks promoted) or full promotion.
            partial_manifest = {
                "site_profile": "reader",
                "promotion_gate_status": {"promoted": True, "promoted_count": 1, "total_tracks": 6},
            }
            full_manifest = {
                "site_profile": "reader",
                "promotion_gate_status": {"promoted": True, "promoted_count": 6, "total_tracks": 6, "mode": "reader_promoted"},
            }
            self.assertTrue(lint_site._is_promotion_gate_unpromoted(partial_manifest))
            self.assertFalse(lint_site._is_promotion_gate_unpromoted(full_manifest))

            for bad_badge in (
                '<span data-unpromoted-directional="1">看多预测</span>',
                "<span data-unpromoted-directional='true'>看多预测</span>",
                "<span data-unpromoted-directional=1>看多预测</span>",
                "<span data-unpromoted-directional=true>看多预测</span>",
                "<span data-unpromoted-directional>看多预测</span>",
                '<span data-unpromoted-directional class="pill">看多预测</span>',
            ):
                badge_html = _minimal_html("全球投研", f"<h1>全球投研</h1>{bad_badge}")
                badge_doc = lint_site.parse_html_file("index.html", site / "index.html", badge_html.decode("utf-8"))
                for label, manifest in (
                    ("vol_only", {"site_profile": "reader", "promotion_gate_status": {"promoted": False, "mode": "vol_only"}}),
                    ("partial_1_of_6", partial_manifest),
                    ("full_promoted", full_manifest),
                ):
                    with self.subTest(bad_badge=bad_badge, manifest=label):
                        s6_errors: list[str] = []
                        lint_site.run_gate_s6(
                            {"index.html": badge_doc},
                            {"new_buy_allowed": True},
                            {"markets": {}},
                            s6_errors,
                            [],
                            already_checked_json_gold=True,
                            profile="reader",
                            site_manifest=manifest,
                        )
                        self.assertTrue(
                            any("data-unpromoted-directional" in e for e in s6_errors),
                            f"{bad_badge} bypassed Promotion Gate under {label}: {s6_errors}",
                        )

            # 4. Explicit falsy data-unpromoted-directional="0"/"false" attributes are ignored
            for falsy_badge in (
                '<span data-unpromoted-directional="0">风控提示</span>',
                '<span data-unpromoted-directional="false">风控提示</span>',
                "<span data-unpromoted-directional='0'>风控提示</span>",
                "<span data-unpromoted-directional='false'>风控提示</span>",
                "<span data-unpromoted-directional=0>风控提示</span>",
                "<span data-unpromoted-directional=false>风控提示</span>",
            ):
                with self.subTest(falsy_badge=falsy_badge):
                    ok_badge_html = _minimal_html("全球投研", f"<h1>全球投研</h1>{falsy_badge}")
                    ok_badge_doc = lint_site.parse_html_file("index.html", site / "index.html", ok_badge_html.decode("utf-8"))
                    s6_ok: list[str] = []
                    lint_site.run_gate_s6(
                        {"index.html": ok_badge_doc},
                        {"new_buy_allowed": True},
                        {"markets": {}},
                        s6_ok,
                        [],
                        already_checked_json_gold=True,
                        profile="reader",
                        site_manifest={"site_profile": "reader", "promotion_gate_status": {"promoted": False, "mode": "vol_only"}},
                    )
                    self.assertFalse(any("data-unpromoted-directional" in e for e in s6_ok), s6_ok)

    def test_gate_s3_flags_runtime_app_js_tier_badge_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            app_js = site / "assets" / "app.js"
            app_js.parent.mkdir(parents=True, exist_ok=True)
            app_js.write_text(
                'function renderNavTierBadge(it) {\n'
                '  if (it.nav_tier === "tier_1") return \'<span class="nav-tier-badge">Tier 1 · 同日官净</span>\';\n'
                '  if (it.nav_tier === "tier_2") return \'<span class="nav-tier-badge">Tier 2 · T-1官净</span>\';\n'
                '  return \'<span class="nav-tier-badge">Tier 3 · 净值待核</span>\';\n'
                '}\n',
                encoding="utf-8",
            )
            errors: list[str] = []
            lint_site.run_gate_s3(site, [app_js], {}, errors, [])
            self.assertTrue(any("assets/app.js" in e and "Tier 1 ·" in e for e in errors), errors)
            self.assertTrue(any("assets/app.js" in e and "Tier 2 ·" in e for e in errors), errors)
            self.assertTrue(any("assets/app.js" in e and "Tier 3 ·" in e for e in errors), errors)

            # Clean Chinese labels pass with zero errors
            app_js.write_text(
                'function renderNavTierBadge(it) {\n'
                '  return \'<span class="nav-tier-badge">一级 · 同日官净</span>\';\n'
                '}\n',
                encoding="utf-8",
            )
            clean_errors: list[str] = []
            lint_site.run_gate_s3(site, [app_js], {}, clean_errors, [])
            self.assertEqual(clean_errors, [])

    def test_gate_s6_reader_research_brief_and_latest_market_update_parity(self) -> None:
        from scripts import market_observation_tape, research_archive
        from scripts.site_builder import asset_brief_view, asset_evidence, market_front_page

        raw_front = (
            '<section class="market-edition" id="research-brief">'
            '<p>首页正式摘要 <a href="asset-news.html?asset_id=fund:518880">黄金基金明细</a></p>'
            '</section>'
        )
        raw_gold_brief = (
            '<section class="research-brief" id="research-brief">'
            '<p>黄金本期判断 <a href="../non-equity-research.html#commodities">大宗核查</a></p>'
            '</section>'
        )
        raw_gold_update = (
            '<article class="doc-body" id="latest-market-update">'
            '<p>审校通过的黄金最新研报 <a href="../asset-news.html?asset_id=a-share:600519">标的明细</a></p>'
            '</article>'
        )

        reader_front = build_site._strip_lab_links_for_reader(raw_front, base_prefix="")
        reader_gold_brief = build_site._strip_lab_links_for_reader(raw_gold_brief, base_prefix="../")
        reader_gold_update = build_site._strip_lab_links_for_reader(raw_gold_update, base_prefix="../")
        prev_disclosure = '<details class="disclosure-inline" id="previous-market-edition"><summary>上一班次</summary></details>'
        dna_card = (
            '<section class="dna-card" id="sec-do-not-act">'
            '<article data-dna-id="gold_dual_track_lock">黄金双轨红灯锁</article>'
            '<article data-dna-id="pboc_doc42_crypto_ban">依据央行等部门《银发〔2026〕42号》 · 配置严格 0%</article>'
            '<article data-dna-id="macro_circuit_breakers">四大宏观熔断</article>'
            '</section>'
        )

        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            index_html = _minimal_html("全球投研", f"<h1>全球投研</h1>{dna_card}{reader_front}").decode("utf-8")
            gold_html = _minimal_html(
                "黄金日报",
                f"<h1>黄金日报</h1>{dna_card}{reader_gold_update}{reader_gold_brief}{prev_disclosure}",
            ).decode("utf-8")

            parsed = {
                "index.html": lint_site.parse_html_file("index.html", site / "index.html", index_html),
                "daily/gold-latest.html": lint_site.parse_html_file(
                    "daily/gold-latest.html", site / "daily/gold-latest.html", gold_html
                ),
            }

            fake_cutoffs = {"gold": "2026-12-03T21:33:00+08:00", "non-equity": "2026-12-03T21:39:00+08:00"}
            fake_updates = {"gold": ("2026-12-04", "2026-12-04-gold.html", "黄金更新")}

            def fake_render_overview(_brief, _updates, *, market, base_prefix="", official_cutoff=None):
                return raw_gold_brief if market == "gold" else '<section id="research-brief"><p>非股票</p></section>'

            with (
                patch.object(asset_evidence, "current_inputs", return_value=(None, {}, {}, {"assets": []})),
                patch.object(asset_brief_view, "MARKETS", tuple(fake_cutoffs)),
                patch.object(asset_brief_view, "publication_cutoff", side_effect=lambda m, _ms, _gs: fake_cutoffs[m]),
                patch.object(asset_brief_view, "render_overview", side_effect=fake_render_overview),
                patch.object(market_front_page, "render", return_value=raw_front),
                patch.object(market_observation_tape, "load_latest", return_value={}),
                patch.object(research_archive, "latest_market_updates", return_value=fake_updates),
                patch.object(research_archive, "render_latest_daily_update", return_value=("黄金最新", raw_gold_update)),
            ):
                # 1. Clean reader build passes with 0 errors (lab links rewritten to reader targets)
                ok_errors: list[str] = []
                lint_site._check_research_brief_and_updates(parsed, {}, {}, ok_errors, profile="reader")
                self.assertEqual(ok_errors, [])

                # 2. Tampered #research-brief on reader index.html fails Gate S6
                tampered_index = index_html.replace("首页正式摘要", "被篡改的首页摘要")
                parsed_bad_index = {
                    **parsed,
                    "index.html": lint_site.parse_html_file("index.html", site / "index.html", tampered_index),
                }
                bad_idx_errors: list[str] = []
                lint_site._check_research_brief_and_updates(parsed_bad_index, {}, {}, bad_idx_errors, profile="reader")
                self.assertTrue(
                    any("index.html: 本期判断与后续核查不一致" in e for e in bad_idx_errors),
                    bad_idx_errors,
                )

                # 3. Tampered #latest-market-update on reader daily/gold-latest.html fails Gate S6
                tampered_gold_upd = gold_html.replace("审校通过的黄金最新研报", "未经审校的篡改研报")
                parsed_bad_upd = {
                    **parsed,
                    "daily/gold-latest.html": lint_site.parse_html_file(
                        "daily/gold-latest.html", site / "daily/gold-latest.html", tampered_gold_upd
                    ),
                }
                bad_upd_errors: list[str] = []
                lint_site._check_research_brief_and_updates(parsed_bad_upd, {}, {}, bad_upd_errors, profile="reader")
                self.assertTrue(
                    any("daily/gold-latest.html: 最新研报正文与审校通过的同市场报告不一致" in e for e in bad_upd_errors),
                    bad_upd_errors,
                )

                # 4. Tampered #research-brief and missing #previous-market-edition on reader daily/gold-latest.html both fail
                tampered_gold_brief = gold_html.replace("黄金本期判断", "篡改黄金判断").replace(prev_disclosure, "")
                parsed_bad_brief = {
                    **parsed,
                    "daily/gold-latest.html": lint_site.parse_html_file(
                        "daily/gold-latest.html", site / "daily/gold-latest.html", tampered_gold_brief
                    ),
                }
                bad_brief_errors: list[str] = []
                lint_site._check_research_brief_and_updates(parsed_bad_brief, {}, {}, bad_brief_errors, profile="reader")
                self.assertTrue(
                    any("daily/gold-latest.html: 本期判断与后续核查不一致" in e for e in bad_brief_errors),
                    bad_brief_errors,
                )
                self.assertTrue(
                    any("daily/gold-latest.html: 上一班次内容须按日期独立折叠" in e for e in bad_brief_errors),
                    bad_brief_errors,
                )


class TestVerifyCardEvidenceAndPublishSiteProfile(unittest.TestCase):
    def test_verify_card_evidence_skips_lab_check_gracefully_for_reader_profile(self) -> None:
        fake_brief = {
            "summary": {"registry_count": 1},
            "assets": [{
                "id": "idx_SPX",
                "kind": "index",
                "dossier_card": {
                    "verified_source_count": 1,
                    "gap_codes": [],
                    "has_explicit_gap": False,
                    "same_day_paired": False,
                    "has_dual_source_close": False,
                    "sections": {
                        "evaluation": "评估完成",
                        "valuation": "估值锚点",
                        "conditional_view": "条件观察",
                        "evidence_and_gaps": "已核直接凭证 1 项",
                    },
                },
            }],
        }
        with tempfile.TemporaryDirectory() as tmp:
            reader_site = Path(tmp) / "reader"
            reader_site.mkdir()
            (reader_site / "manifest.json").write_text('{"site_profile": "reader"}', encoding="utf-8")
            (reader_site / "index.html").write_text("<h1>Reader</h1>", encoding="utf-8")
            with patch.object(verify_card_evidence, "build_research_brief", return_value=fake_brief):
                rep = verify_card_evidence.verify_brief_and_site(ROOT, site_dir=reader_site)
            self.assertTrue(rep["passed"])
            self.assertEqual(rep["profile"], "reader")
            self.assertEqual(rep["lab_card_check"], "skipped_reader_profile")
            self.assertTrue(rep["summary"]["passed"])
            self.assertEqual(rep["summary"]["lab_card_check"], "skipped_reader_profile")

            # Explicit lab profile missing asset-news.html still fails
            lab_site = Path(tmp) / "lab"
            lab_site.mkdir()
            (lab_site / "manifest.json").write_text('{"site_profile": "lab"}', encoding="utf-8")
            with patch.object(verify_card_evidence, "build_research_brief", return_value=fake_brief):
                lab_rep = verify_card_evidence.verify_brief_and_site(ROOT, site_dir=lab_site)
            self.assertFalse(lab_rep["passed"])
            self.assertEqual(lab_rep["profile"], "lab")
            self.assertIn("asset_news", {e["rule"] for e in lab_rep["errors"]})

            # Delegates profile resolution to pages_release SSOT (invalid site_profile -> structured error)
            self.assertIs(verify_card_evidence.resolve_site_profile, pages_release.resolve_site_profile)
            bad_site = Path(tmp) / "bad"
            bad_site.mkdir()
            (bad_site / "manifest.json").write_text('{"site_profile": "invalid"}', encoding="utf-8")
            with patch.object(verify_card_evidence, "build_research_brief", return_value=fake_brief):
                bad_rep = verify_card_evidence.verify_brief_and_site(ROOT, site_dir=bad_site)
            self.assertFalse(bad_rep["passed"])
            self.assertIn("site_profile", {e["rule"] for e in bad_rep["errors"]})

    def test_publish_site_forwards_profile_and_workflow_deploys_reader_with_lab_test_fixture(self) -> None:
        self.assertEqual(publish_site.parse_args([]).profile, "reader")
        self.assertEqual(publish_site.parse_args(["--profile", "lab"]).profile, "lab")
        self.assertEqual(publish_site.parse_args(["--profile", "reader", "--dry-run"]).profile, "reader")

        seen_cmds: list[list[str]] = []

        def fake_run(cmd, env, *, cwd=None, timeout=240):
            seen_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        from scripts.models_v2 import promotion_gate as gate
        edition = json.loads((ROOT / "equity/state/market_state.json").read_bytes())["edition_id"]
        cand = {name: gate.evaluate_promotion_gate({"track_id":name,"edition_id":edition}) for name in gate.TRACK_IDS}
        proofs = gate.audit_track_reports(cand, edition)
        with tempfile.TemporaryDirectory() as temp, patch.object(publish_site, "_run", side_effect=fake_run), redirect_stdout(StringIO()):
            out = Path(temp)
            for profile in ("reader", "lab"):
                manifest = {"site_profile":profile, "edition_id":edition,
                            "promotion_gate_status": {"evidence_sha256":proofs, "tracks_audited":6,
                                                      "total_tracks":6, "tampered_tracks":[]}}
                (out / "manifest.json").write_text(json.dumps(manifest))
                publish_site._build_and_lint(ROOT, out, {}, profile=profile)
            proofs.pop("a_share")
            (out / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(RuntimeError, "incomplete reader evidence"):
                publish_site._build_and_lint(ROOT, out, {}, profile="lab")
        self.assertEqual(seen_cmds[0][-2:], ["--profile", "reader"])
        self.assertEqual(seen_cmds[1][-2:], ["--profile", "reader"])
        self.assertEqual(seen_cmds[2][-2:], ["--profile", "lab"])
        self.assertEqual(seen_cmds[3][-2:], ["--profile", "lab"])

        wf = (ROOT / ".github/workflows/deploy-pages.yml").read_text(encoding="utf-8")
        self.assertIn("python3 scripts/build_site.py --out _site --profile reader", wf)
        self.assertIn('python3 scripts/pages_release.py --site _site --commit "$GITHUB_SHA" --profile reader', wf)
        self.assertIn("python3 scripts/lint_site.py _site --strict --profile reader", wf)
        self.assertIn('--profile lab', wf)

    def test_build_site_defaults_to_reader_reexports_submodules_and_shortcircuits_stale_tape(self) -> None:
        import inspect
        from scripts.site_builder import config as sb_config, link_rewrite as sb_lr, pwa as sb_pwa, shell as sb_shell

        # 1. Python API defaults to profile="reader"
        self.assertEqual(inspect.signature(build_site.build_site).parameters["profile"].default, "reader")
        self.assertEqual(inspect.signature(build_site._render_site).parameters["profile"].default, "reader")
        self.assertEqual(inspect.signature(build_site.render_page_shell).parameters["site_profile"].default, "reader")

        # 2. All moved symbols are cleanly re-exported on scripts.build_site for 100% backwards compatibility
        self.assertIs(build_site.PROFILE_READER, sb_config.PROFILE_READER)
        self.assertIs(build_site.PROFILE_LAB, sb_config.PROFILE_LAB)
        self.assertIs(build_site.LAB_ONLY_HTML_PAGES, sb_config.LAB_ONLY_HTML_PAGES)
        self.assertIs(build_site.READER_ALLOWED_PATHS, sb_config.READER_ALLOWED_PATHS)
        self.assertIs(build_site._LAB_HREF_RE, sb_lr._LAB_HREF_RE)
        self.assertIs(build_site._rewrite_lab_href_for_reader, sb_lr._rewrite_lab_href_for_reader)
        self.assertIs(build_site._strip_lab_links_for_reader, sb_lr._strip_lab_links_for_reader)
        self.assertIs(build_site._scrub_reader_scorecard_md, sb_lr._scrub_reader_scorecard_md)
        self.assertIs(build_site.render_manifest_json, sb_pwa.render_manifest_json)
        self.assertIs(build_site.render_service_worker_js, sb_pwa.render_service_worker_js)
        self.assertIs(build_site.build_service_worker_js, sb_pwa.render_service_worker_js)
        self.assertIs(build_site.assemble_app_css, sb_shell.assemble_app_css)
        self.assertIs(build_site.render_pwa_status_shell, sb_shell.render_pwa_status_shell)

        # 3. _tape_may_exceed_formal short-circuits stale observation packets before gzip decompression
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            obs_dir = repo / "research" / "market-observations"
            obs_dir.mkdir(parents=True)
            (obs_dir / "2026-12-05-1651.json").write_text(
                json.dumps({"schema_version": 1, "observed_through": "2026-12-05T16:51:37+08:00"}),
                encoding="utf-8",
            )
            self.assertFalse(build_site._tape_may_exceed_formal(repo, "2026-12-21T18:00:00+08:00"))
            self.assertTrue(build_site._tape_may_exceed_formal(repo, "2026-12-05T12:00:00+08:00"))
            # Earlier of eq_state["as_of_cst"] and current_brief["as_of"]; missing brief_as_of returns True
            self.assertFalse(
                build_site._tape_may_exceed_formal(repo, "2026-12-21T18:00:00+08:00", "2026-12-21T18:00:00+08:00")
            )
            self.assertTrue(
                build_site._tape_may_exceed_formal(repo, "2026-12-21T18:00:00+08:00", "2026-12-05T12:00:00+08:00")
            )
            self.assertTrue(
                build_site._tape_may_exceed_formal(repo, "2026-12-21T18:00:00+08:00", None)
            )
            self.assertTrue(
                build_site._tape_may_exceed_formal(repo, "2026-12-21T18:00:00+08:00", "")
            )

        # 4. build_site passes MasterReportContext cleanly (no R.gold_report global mutation)
        bs_src = (ROOT / "scripts" / "build_site.py").read_text(encoding="utf-8")
        self.assertIn("R.gold_report.MasterReportContext.from_snapshot(g_snap_master)", bs_src)
        self.assertNotIn("R.gold_report.SNAP =", bs_src)
        self.assertNotIn("R.gold_report.REPORT_TIMESTAMP =", bs_src)
        self.assertNotIn("R.gold_report.REPORT_SHORT_DATE =", bs_src)

        # 5. _fmt_due_edition forbids _r0/_r1 while allowing _r2+
        self.assertIn("计划于 12/21 18:00 晚报复查", build_site._fmt_due_edition("2026-12-21_1800_r2"))
        self.assertNotIn("计划于", build_site._fmt_due_edition("2026-12-21_1800_r0"))
        self.assertNotIn("计划于", build_site._fmt_due_edition("2026-12-21_1800_r1"))


if __name__ == "__main__":
    unittest.main()

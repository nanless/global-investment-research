"""Unit tests for scripts/publish_research_note.py including CAS archival and verification."""

from __future__ import annotations

from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
import copy
from datetime import datetime
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import pages_release, publish_research_note as prn


def _make_source_bytes(tag: str) -> bytes:
    return f"<html><body><h1>Official Notice {tag}</h1><p>Verified facts for {tag}.</p></body></html>".encode("utf-8")


def _build_draft(
    *,
    cutoff: str = "2026-12-16T03:30:00+08:00",
    as_of: str = "2026-12-16T03:20:00+08:00",
    known_at: str = "2026-12-16T03:15:00+08:00",
    source_bytes_map: dict[str, bytes] | None = None,
) -> tuple[dict, dict[str, tuple[str, bytes]]]:
    urls = {
        "domestic": "https://www.pbc.gov.cn/zhengcehuobisi/125207/20261216001/index.html",
        "funds": "https://etf.sse.com.cn/disclosure/ssenotice/c/c_20261216_001.shtml",
        "us": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261216a.htm",
        "gold": "https://www.sge.com.cn/jjsnotice/20261216",
    }
    raw_by_desk: dict[str, tuple[str, bytes]] = {}
    desks = {}
    for desk, url in urls.items():
        raw = (source_bytes_map or {}).get(desk) or _make_source_bytes(desk)
        digest = sha256(raw).hexdigest()
        raw_by_desk[desk] = (url, raw)
        desks[desk] = {
            "as_of": as_of,
            "title": f"{desk} 盘中核对要点",
            "lead": f"核对 [{desk} 官方披露]({url}) 后的结构化结论。",
            "sections": [
                {
                    "title": f"{desk} 细节拆解",
                    "paragraphs": [f"经核验 **{desk}** 来源 [{desk} 原始文件]({url})，所有口径与时点一致。"],
                    "table": {
                        "headers": ["指标", "数值"],
                        "rows": [["核对状态", "已核验"]],
                    },
                }
            ],
            "sources": [
                {
                    "name": f"{desk} 官方原文",
                    "url": url,
                    "known_at": known_at,
                    "sha256": digest,
                }
            ],
        }
    draft = {
        "cutoff": cutoff,
        "title": "盘中跨市核验专题观察",
        "summary": "在既有正式日刊封口后补充核对四轨盘中变化，不改变既有预算或交易授权。",
        "invalidation": "若下一交易日官方收盘数据或公告正文出现修订，则需重评本专题判断。",
        "highlights": [
            {"label": "境内利率", "value": "平稳", "basis": "公开市场操作"},
            {"label": "跨境基金", "value": "复牌核对", "basis": "交易所公告"},
            {"label": "海外与黄金", "value": "观察波动", "basis": "官方声明"},
        ],
        "desks": desks,
    }
    return draft, raw_by_desk


def _make_review(draft: dict, *, reviewed_at: str | None = None) -> dict:
    return {
        "draft_sha256": prn.digest(draft),
        "reviewed_at": reviewed_at or draft["cutoff"],
        "blocking": [],
        "checks": ["已逐项核对四轨原文链接、知悉时点、口径与表格列数。"],
    }


class PublishResearchNoteTests(unittest.TestCase):
    def test_validate_and_review_ok_enforce_all_guards(self):
        now = datetime.fromisoformat("2026-12-17T12:00:00+08:00")
        draft, _ = _build_draft()
        key = prn.validate(draft, now)
        self.assertEqual(key, "2026-12-16-0330-cross-market")

        review = _make_review(draft, reviewed_at="2026-12-16T03:35:00+08:00")
        prn.review_ok(draft, review, now)

        # Future cutoff rejected
        with self.assertRaisesRegex(ValueError, "晚于当前时间"):
            prn.validate(draft, datetime.fromisoformat("2026-12-16T03:29:59+08:00"))

        # Missing desk rejected
        missing_desk = copy.deepcopy(draft)
        del missing_desk["desks"]["gold"]
        with self.assertRaisesRegex(ValueError, "分别核对"):
            prn.validate(missing_desk, now)

        # Highlights count != 3 rejected
        bad_hl = copy.deepcopy(draft)
        bad_hl["highlights"] = bad_hl["highlights"][:2]
        with self.assertRaisesRegex(ValueError, "三项观察"):
            prn.validate(bad_hl, now)

        # Source known_at > desk.as_of rejected
        late_src = copy.deepcopy(draft)
        late_src["desks"]["us"]["sources"][0]["known_at"] = "2026-12-16T03:25:00+08:00"
        with self.assertRaisesRegex(ValueError, "来源晚于分项截点"):
            prn.validate(late_src, now)

        # Unregistered URL in paragraph rejected
        unlisted_url = copy.deepcopy(draft)
        unlisted_url["desks"]["us"]["sections"][0]["paragraphs"].append(
            "未登记链接 [其他来源](https://www.bls.gov/news.release/cpi.nr0.htm)"
        )
        with self.assertRaisesRegex(ValueError, "正文链接须对应"):
            prn.validate(unlisted_url, now)

        # Bad sha256 format rejected
        bad_sha = copy.deepcopy(draft)
        bad_sha["desks"]["gold"]["sources"][0]["sha256"] = "not-a-sha"
        with self.assertRaisesRegex(ValueError, "原件摘要格式无效"):
            prn.validate(bad_sha, now)

        # Table column mismatch rejected
        bad_table = copy.deepcopy(draft)
        bad_table["desks"]["funds"]["sections"][0]["table"]["rows"] = [["单列"]]
        with self.assertRaisesRegex(ValueError, "列数不一致"):
            prn.validate(bad_table, now)

        # review_ok rejections: wrong hash, non-empty blocking, early reviewed_at
        for mutated in (
            {**review, "draft_sha256": "0" * 64},
            {**review, "blocking": ["未结问题"]},
            {**review, "checks": []},
            {**review, "reviewed_at": "2026-12-16T03:29:00+08:00"},
        ):
            with self.subTest(mutated=mutated):
                with self.assertRaisesRegex(ValueError, "复核内容"):
                    prn.review_ok(draft, mutated, now)

    def test_render_legacy_install_check_and_front(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft, _ = _build_draft(
                cutoff="2026-12-16T03:30:00+08:00",
                as_of="2026-12-16T03:20:00+08:00",
                known_at="2026-12-16T03:15:00+08:00",
            )
            review = _make_review(draft, reviewed_at="2026-12-16T03:32:00+08:00")
            html = prn.render(draft)
            self.assertIn("<h1>盘中跨市核验专题观察</h1>", html)
            self.assertIn("<strong>us</strong>", html)
            self.assertIn('<table', html)

            # Pre-NOTE_CAS_REQUIRED_FROM installs & checks cleanly without CAS blobs
            key = prn.install(root, draft, review)
            self.assertEqual(key, "2026-12-16-0330-cross-market")
            checked = prn.check(root)
            self.assertEqual(list(checked), [key])

            # Refuses overwrite at identical timestamp
            with self.assertRaisesRegex(ValueError, "禁止覆盖"):
                prn.install(root, draft, review)

            # front() shows aside only when note cutoff > formal_cutoff
            self.assertEqual(prn.front(root, "2026-12-16T07:30:00+08:00"), "")
            banner = prn.front(root, "2026-12-15T18:00:00+08:00")
            self.assertIn(f'href="research/{key}.html"', banner)
            self.assertIn(draft["title"], banner)

            # Tampering HTML fails check()
            page = root / "research" / f"{key}.html"
            orig = page.read_bytes()
            page.write_bytes(orig + b"<!-- tamper -->")
            with self.assertRaisesRegex(ValueError, "专题与来源记录不一致"):
                prn.check(root)
            page.write_bytes(orig)

            # Orphan HTML page fails check()
            orphan = root / "research" / "2026-12-16-0900-cross-market.html"
            orphan.write_bytes(orig)
            with self.assertRaisesRegex(ValueError, "未一一对应"):
                prn.check(root)

    def test_cas_archival_required_from_cutoff_and_verify_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft, raw_by_desk = _build_draft(
                cutoff="2026-12-17T01:30:00+08:00",
                as_of="2026-12-17T01:20:00+08:00",
                known_at="2026-12-17T01:15:00+08:00",
            )
            review = _make_review(draft, reviewed_at="2026-12-17T01:35:00+08:00")

            # Post-NOTE_CAS_REQUIRED_FROM refuses install when CAS blobs are missing
            with self.assertRaisesRegex(ValueError, "CAS"):
                prn.install(root, draft, review)

            # Stage raw files + manifest.json and archive into shared equity/state/event_sources/<sha[:2]>/<sha>.json.gz
            staging = root / "_staging_sources"
            staging.mkdir()
            manifest_entries = []
            for desk, (url, raw) in raw_by_desk.items():
                fname = f"{desk}.html"
                (staging / fname).write_bytes(raw)
                manifest_entries.append({
                    "url": url,
                    "received_at": "2026-12-17T01:15:00+08:00",
                    "file": fname,
                    "media": "html",
                    "sha256": sha256(raw).hexdigest(),
                })
            manifest_path = staging / "manifest.json"
            manifest_path.write_text(json.dumps({"entries": manifest_entries}), encoding="utf-8")

            archived = prn.archive_sources(root, manifest_path)
            self.assertEqual(len(archived), 4)
            for item in archived:
                cas_file = root / item["rel_path"]
                self.assertTrue(cas_file.is_file())
                self.assertTrue(cas_file.name.endswith(".json.gz"))
                self.assertEqual(cas_file.parent.name, item["packet_sha256"][:2])

            # Directory mode (with manifest.json inside) is idempotent
            archived_again = prn.archive_sources(root, staging)
            self.assertEqual(len(archived_again), 4)

            # Now install(), check(), and verify_sources() all pass
            key = prn.install(root, draft, review)
            self.assertEqual(key, "2026-12-17-0130-cross-market")
            self.assertIn(key, prn.check(root))
            report = prn.verify_sources(root, key)
            self.assertEqual(report["verified_sources"], 4)
            self.assertEqual(report["missing_sources"], [])
            all_report = prn.verify_sources(root)
            self.assertEqual(all_report["cas_objects_indexed"], 4)

            # Tamper with one CAS blob -> verify_sources & check fail closed
            first_blob = root / archived[0]["rel_path"]
            first_blob.write_bytes(b"corrupted-not-gzip")
            with self.assertRaises(Exception):
                prn.verify_sources(root, key)
            with self.assertRaises(Exception):
                prn.check(root)

    def test_verify_live_and_cli_main_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft, raw_by_desk = _build_draft(
                cutoff="2026-12-17T02:00:00+08:00",
                as_of="2026-12-17T01:50:00+08:00",
                known_at="2026-12-17T01:45:00+08:00",
            )
            review = _make_review(draft, reviewed_at="2026-12-17T02:05:00+08:00")
            draft_path = root / "draft.json"
            review_path = root / "review.json"
            draft_path.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
            review_path.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")

            # Directory archival using standalone .json packets (without manifest.json)
            src_dir = root / "raw_packets"
            src_dir.mkdir()
            for desk, (url, raw) in raw_by_desk.items():
                (src_dir / f"{desk}.json").write_text(
                    json.dumps({
                        "url": url,
                        "received_at": "2026-12-17T01:45:00+08:00",
                        "media": "html",
                        "body_b64": b64encode(raw).decode("ascii"),
                    }),
                    encoding="utf-8",
                )

            with patch.object(prn, "ROOT", root):
                out = StringIO()
                with redirect_stdout(out):
                    prn.main(["--archive-sources", str(src_dir)])
                self.assertEqual(json.loads(out.getvalue())["archived_count"], 4)

                out = StringIO()
                with redirect_stdout(out):
                    prn.main(["--draft", str(draft_path)])
                self.assertIn("2026-12-17-0200-cross-market", out.getvalue())

                with redirect_stdout(StringIO()):
                    prn.main(["--draft", str(draft_path), "--review", str(review_path), "--apply"])

                out = StringIO()
                with redirect_stdout(out):
                    prn.main(["--check"])
                self.assertIn("专题核验通过 1", out.getvalue())

                out = StringIO()
                with redirect_stdout(out):
                    prn.main(["--verify-sources", "2026-12-17-0200-cross-market"])
                self.assertEqual(json.loads(out.getvalue())["verified_sources"], 4)

                # Mock verify_live
                key = "2026-12-17-0200-cross-market"
                page_bytes = (root / "research" / f"{key}.html").read_bytes()
                index_bytes = f'<a href="research/{key}.html">entry</a>'.encode("utf-8")
                archive_bytes = f'<a href="research/{key}.html">archive</a>'.encode("utf-8")
                head = "a" * 40
                manifest_bytes = json.dumps({
                    "commit": head,
                    "site_profile": "reader",
                    "files": {
                        f"research/{key}.html": sha256(page_bytes).hexdigest(),
                        "index.html": sha256(index_bytes).hexdigest(),
                        "archive.html": sha256(archive_bytes).hexdigest(),
                    },
                }).encode("utf-8")

                def fake_fetch(url, timeout):
                    path = url.split(prn.BASE, 1)[1].split("?", 1)[0]
                    return {
                        pages_release.MANIFEST_PATH: manifest_bytes,
                        f"research/{key}.html": page_bytes,
                        "index.html": index_bytes,
                        "archive.html": archive_bytes,
                    }[path]

                with patch.object(prn.subprocess, "check_output", return_value=head + "\n"), \
                        patch.object(pages_release, "_fetch", side_effect=fake_fetch):
                    out = StringIO()
                    with redirect_stdout(out):
                        prn.main(["--verify-live", key])
                    self.assertIn(key, out.getvalue())

                    # Wrong profile rejected
                    bad_manifest = json.loads(manifest_bytes)
                    bad_manifest["site_profile"] = "lab"
                    manifest_bytes = json.dumps(bad_manifest).encode("utf-8")
                    with self.assertRaisesRegex(ValueError, "线上版本"):
                        prn.verify_live(root, key)

                # Invalid CLI combination (--apply without --draft)
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ctx:
                    prn.main(["--check", "--apply"])
                self.assertEqual(ctx.exception.code, 2)

    def test_archive_sources_blocks_traversal_symlinks_and_oversize_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside.txt"
            outside.write_bytes(b"secret outside staging dir")
            staging = root / "staging"
            staging.mkdir()

            def write_manifest(file_ref: str) -> Path:
                mpath = staging / "manifest.json"
                mpath.write_text(
                    json.dumps({
                        "entries": [{
                            "url": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261217a.htm",
                            "received_at": "2026-12-17T01:15:00+08:00",
                            "file": file_ref,
                            "media": "text",
                        }]
                    }),
                    encoding="utf-8",
                )
                return mpath

            # 1. Relative traversal ../outside.txt rejected
            with self.assertRaisesRegex(ValueError, "越界"):
                prn._load_archive_entries(write_manifest("../outside.txt"))

            # 2. Absolute path /etc/passwd rejected
            with self.assertRaisesRegex(ValueError, "越界"):
                prn._load_archive_entries(write_manifest("/etc/passwd"))

            # 3. Symlink file inside manifest rejected
            link_file = staging / "link.txt"
            link_file.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "符号链接"):
                prn._load_archive_entries(write_manifest("link.txt"))
            link_file.unlink()

            # 4. Symlinked subdirectory inside manifest rejected
            sub_target = root / "sub_outside"
            sub_target.mkdir()
            (sub_target / "doc.txt").write_bytes(b"inside symlinked dir")
            link_dir = staging / "linked_sub"
            link_dir.symlink_to(sub_target)
            with self.assertRaisesRegex(ValueError, "符号链接"):
                prn._load_archive_entries(write_manifest("linked_sub/doc.txt"))
            link_dir.unlink()

            # 5. Oversize manifest file rejected BEFORE read_bytes()
            oversize = staging / "oversize.bin"
            with open(oversize, "wb") as fh:
                fh.truncate(prn.MAX_SOURCE_BYTES + 1)
            with patch.object(Path, "read_bytes", side_effect=AssertionError("must not read oversize file")):
                with self.assertRaisesRegex(ValueError, "上限"):
                    prn._safe_read_bounded_file(staging, "oversize.bin", max_bytes=prn.MAX_SOURCE_BYTES, label="oversize.bin")
            with self.assertRaisesRegex(ValueError, "上限"):
                prn._load_archive_entries(write_manifest("oversize.bin"))
            oversize.unlink()

            # 6. Directory mode (without manifest): symlink & oversize file rejected
            dir_stage = root / "dir_stage"
            dir_stage.mkdir()
            (dir_stage / "bad_link.html").symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "符号链接"):
                prn._load_archive_entries(dir_stage)
            (dir_stage / "bad_link.html").unlink()

            big_raw = dir_stage / "big.html"
            with open(big_raw, "wb") as fh:
                fh.truncate(prn.MAX_SOURCE_BYTES + 1)
            (dir_stage / "big.html.meta.json").write_text(
                json.dumps({
                    "url": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261217a.htm",
                    "received_at": "2026-12-17T01:15:00+08:00",
                    "media": "html",
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "上限"):
                prn._load_archive_entries(dir_stage)

    def test_cas_gzip_bomb_and_symlink_blocked_without_oom(self):
        from scripts.gir_core import cas

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Compress > 2*MAX_SOURCE_BYTES of zeros into a tiny ~10KB gzip bomb
            bomb_raw = b"\x00" * (2 * prn.MAX_SOURCE_BYTES + 4096)
            bomb_sha = sha256(bomb_raw).hexdigest()
            bomb_gz = cas.compress_json_gz(bomb_raw)
            self.assertLess(len(bomb_gz), 64 * 1024)

            shard_dir = root / prn.EVENT_SOURCES / bomb_sha[:2]
            shard_dir.mkdir(parents=True)
            bomb_path = shard_dir / f"{bomb_sha}.json.gz"
            bomb_path.write_bytes(bomb_gz)

            with self.assertRaisesRegex(ValueError, "exceeds .* byte limit"):
                cas.checked_object_bytes(bomb_path, max_bytes=2 * prn.MAX_SOURCE_BYTES)

            with self.assertRaisesRegex(ValueError, "exceeds .* byte limit"):
                prn._index_cas_sources(root)

            # Symlink CAS object rejected directly by cas.checked_object_bytes
            bomb_path.unlink()
            valid_raw = b'{"ok":true}'
            valid_sha = sha256(valid_raw).hexdigest()
            real_target = root / "real.json"
            real_target.write_bytes(valid_raw)
            link_cas = shard_dir / f"{valid_sha}.json"
            link_cas.symlink_to(real_target)
            with self.assertRaisesRegex(ValueError, "symlink"):
                cas.checked_object_bytes(link_cas)

    def test_url_hardening_receipt_cutoff_and_multi_url_same_digest(self):
        now = datetime.fromisoformat("2026-12-18T12:00:00+08:00")
        for bad_url in (
            "https://localhost/notice.html",
            "https://127.0.0.1/notice.html",
            "https://internal.local/notice.html",
            "https://www.federalreserve.gov/",
            "https://www.federalreserve.gov",
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaisesRegex(ValueError, "HTTPS"):
                    prn._source(bad_url)
                draft, _ = _build_draft(
                    cutoff="2026-12-17T03:30:00+08:00",
                    as_of="2026-12-17T03:20:00+08:00",
                    known_at="2026-12-17T03:15:00+08:00",
                )
                draft["desks"]["us"]["sources"][0]["url"] = bad_url
                draft["desks"]["us"]["lead"] = f"核对 [来源]({bad_url})。"
                draft["desks"]["us"]["sections"][0]["paragraphs"] = [f"参考 [来源]({bad_url})。"]
                with self.assertRaisesRegex(ValueError, "HTTPS"):
                    prn.validate(draft, now)

        # Two different URLs with identical raw bytes both verify against their respective URLs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_bytes = b"<html><body><p>Identical mirrored release bytes.</p></body></html>"
            draft, raw_by_desk = _build_draft(
                cutoff="2026-12-17T03:30:00+08:00",
                as_of="2026-12-17T03:20:00+08:00",
                known_at="2026-12-17T03:15:00+08:00",
                source_bytes_map={"domestic": shared_bytes, "gold": shared_bytes},
            )
            staging = root / "same_bytes_stage"
            staging.mkdir()
            entries = []
            for desk, (url, raw) in raw_by_desk.items():
                entries.append({
                    "url": url,
                    "received_at": "2026-12-17T03:15:00+08:00",
                    "media": "html",
                    "body_b64": b64encode(raw).decode("ascii"),
                })
            mpath = staging / "manifest.json"
            mpath.write_text(json.dumps({"entries": entries}), encoding="utf-8")
            prn.archive_sources(root, mpath)

            cas_index = prn._index_cas_sources(root)
            shared_sha = sha256(shared_bytes).hexdigest()
            self.assertEqual(len(cas_index[shared_sha]), 2)
            report = prn._verify_draft_cas_sources(draft, "2026-12-17-0330-cross-market", cas_index)
            self.assertEqual(report["verified_sources"], 4)
            self.assertEqual(report["missing_sources"], [])

            # Missing entry.url fails closed
            broken_index = copy.deepcopy(cas_index)
            for item in broken_index[shared_sha]:
                item["url"] = ""
            rep_no_url = prn._verify_draft_cas_sources(draft, "2026-12-17-0330-cross-market", broken_index)
            reasons = {m["reason"] for m in rep_no_url["missing_sources"]}
            self.assertIn("missing_receipt_url", reasons)

            # received_at > draft.cutoff fails closed
            late_index = copy.deepcopy(cas_index)
            us_sha = sha256(raw_by_desk["us"][1]).hexdigest()
            for item in late_index[us_sha]:
                item["received_at"] = "2026-12-17T03:30:01+08:00"
            rep_late = prn._verify_draft_cas_sources(draft, "2026-12-17-0330-cross-market", late_index)
            self.assertEqual(len(rep_late["missing_sources"]), 1)
            self.assertEqual(rep_late["missing_sources"][0]["reason"], "received_after_cutoff")

    def test_post_cutover_note_enforces_gold_and_crypto_compliance_firewall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = root / "staging"
            staging.mkdir()
            cutoff = "2026-12-17T03:30:00+08:00"
            raw_bytes = b"Official benchmark report payload."
            urls = {
                "domestic": "https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/dec17.html",
                "funds": "https://www.csrc.gov.cn/csrc/c100028/dec17.shtml",
                "us": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261217a.htm",
                "gold": "https://www.sge.com.cn/sjzx/mrhq/20261217.html",
            }
            entries = [
                {"url": u, "received_at": "2026-12-17T03:10:00+08:00", "body_b64": b64encode(raw_bytes).decode(), "media": "text"}
                for u in urls.values()
            ]
            mpath = staging / "manifest.json"
            mpath.write_text(json.dumps({"entries": entries}), encoding="utf-8")
            prn.archive_sources(root, mpath)
            raw_sha = sha256(raw_bytes).hexdigest()

            def make_draft(gold_para: str, us_para: str) -> dict:
                desks = {}
                for k, u in urls.items():
                    para = gold_para if k == "gold" else (us_para if k == "us" else f"[来源]({u}) 正常核对。")
                    desks[k] = {
                        "title": f"{k} 标题",
                        "as_of": "2026-12-17T03:20:00+08:00",
                        "lead": "本专题不授予任何新增仓位或交易授权。",
                        "sources": [{"name": k, "url": u, "known_at": "2026-12-17T03:15:00+08:00", "sha256": raw_sha}],
                        "sections": [{"title": "证据", "paragraphs": [para]}],
                    }
                return {
                    "title": "合规防火墙检验专题",
                    "summary": "核验黄金与加密红线。",
                    "invalidation": "收盘后重评。",
                    "cutoff": cutoff,
                    "highlights": [{"label": n, "value": "1", "basis": "盘中"} for n in ("甲", "乙", "丙")],
                    "desks": desks,
                }

            # 1. Unauthorized gold Track A cap violates compliance firewall
            bad_gold = make_draft(
                f"[上金所]({urls['gold']}) 左侧实物底仓轨（上限7%）建议买入黄金。",
                f"[美联储]({urls['us']}) 正常观察。",
            )
            bad_gold_review = {"draft_sha256": prn.digest(bad_gold), "reviewed_at": cutoff, "blocking": [], "checks": ["ok"]}
            with self.assertRaisesRegex(ValueError, "合规防火墙"):
                prn.install(root, bad_gold, bad_gold_review)

            # 2. PBOC Doc 42 crypto recommendation violates compliance firewall
            bad_crypto = make_draft(
                f"[上金所]({urls['gold']}) 本专题不授予任何新增仓位或交易授权。",
                f"[美联储]({urls['us']}) 建议配置比特币与加密资产仓位。",
            )
            bad_crypto_review = {"draft_sha256": prn.digest(bad_crypto), "reviewed_at": cutoff, "blocking": [], "checks": ["ok"]}
            with self.assertRaisesRegex(ValueError, "合规防火墙"):
                prn.install(root, bad_crypto, bad_crypto_review)

            # 3. Clean compliant draft passes install & check
            clean = make_draft(
                f"[上金所]({urls['gold']}) 本专题不授予任何新增仓位或交易授权，新增额度按0%计。",
                f"[美联储]({urls['us']}) 正常观察，不涉及加密资产配置。",
            )
            clean_review = {"draft_sha256": prn.digest(clean), "reviewed_at": cutoff, "blocking": [], "checks": ["ok"]}
            key = prn.install(root, clean, clean_review)
            self.assertIn(key, prn.check(root))


if __name__ == "__main__":
    unittest.main()

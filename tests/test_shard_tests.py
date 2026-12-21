"""Unit tests for deterministic LPT test sharding, dual prebuilt site fixtures, and CI parity."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_site, lint_site, shard_tests  # noqa: E402
from tests import _site_fixture  # noqa: E402


class TestShardTestsLPT(unittest.TestCase):
    def test_repo_manifest_partition_completeness_determinism_and_balance(self) -> None:
        files = shard_tests.discover_test_files(ROOT / "tests", ROOT)
        manifest_path = ROOT / "tests" / "test_timings.json"
        self.assertTrue(manifest_path.is_file(), "tests/test_timings.json must exist")
        timings = shard_tests.load_timings_manifest(manifest_path)

        ok, report = shard_tests.verify_partition(
            files,
            4,
            timings,
            repo_root=ROOT,
            max_ratio=1.15,
        )
        self.assertTrue(ok, f"Partition verification failed: {report}")
        self.assertEqual(report["total_files"], len(files))
        self.assertEqual(report["fallback_count"], 0, "All current test modules should be in test_timings.json")
        self.assertLessEqual(report["max_to_mean_ratio"], 1.15)

        # CLI --shard 0..3 union equals exact discovered set with zero overlap
        seen: list[str] = []
        for idx in range(4):
            buf = StringIO()
            with redirect_stdout(buf):
                rc = shard_tests.main(
                    ["--shard", str(idx), "--total", "4", "--manifest", str(manifest_path)]
                )
            self.assertEqual(rc, 0)
            lines = [line.strip() for line in buf.getvalue().splitlines() if line.strip()]
            self.assertEqual(lines, sorted(lines), f"Shard {idx} output must be sorted")
            seen.extend(lines)
        self.assertEqual(len(seen), len(files))
        self.assertEqual(sorted(seen), files)

        # CLI --verify-partition exits 0 and emits valid JSON report
        vbuf = StringIO()
        with redirect_stdout(vbuf):
            vrc = shard_tests.main(
                ["--verify-partition", "--total", "4", "--manifest", str(manifest_path)]
            )
        self.assertEqual(vrc, 0, vbuf.getvalue())
        vreport = json.loads(vbuf.getvalue())
        self.assertTrue(vreport["ok"])
        self.assertLessEqual(vreport["max_to_mean_ratio"], 1.15)

    def test_lpt_determinism_and_imbalance_detection(self) -> None:
        synthetic_files = [f"tests/test_mod_{i:02d}.py" for i in range(12)]
        weights = {f: float(i + 1) for i, f in enumerate(synthetic_files)}
        buckets_a, _ = shard_tests.assign_shards(synthetic_files, 4, weights)
        buckets_b, _ = shard_tests.assign_shards(list(reversed(synthetic_files)), 4, weights)
        self.assertEqual(buckets_a, buckets_b)
        ok, rep = shard_tests.verify_partition(synthetic_files, 4, weights, max_ratio=1.15)
        self.assertTrue(ok, rep)
        self.assertLessEqual(rep["max_to_mean_ratio"], 1.15)

        # Extreme outlier triggers balance failure under strict max_ratio
        skewed = {f: 1.0 for f in synthetic_files}
        skewed[synthetic_files[0]] = 500.0
        ok_skew, rep_skew = shard_tests.verify_partition(synthetic_files, 4, skewed, max_ratio=1.15)
        self.assertFalse(ok_skew)
        self.assertTrue(any("load imbalance" in err for err in rep_skew["errors"]))

    def test_deterministic_fallback_weights_for_unseen_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tdir = root / "tests"
            tdir.mkdir()
            small = tdir / "test_tiny_helper.py"
            small.write_text("\n".join(f"x = {i}" for i in range(20)) + "\n", encoding="utf-8")
            heavy = tdir / "test_custom_panoramic_replay.py"
            heavy.write_text("\n".join(f"y = {i}" for i in range(400)) + "\n", encoding="utf-8")

            w_small_1 = shard_tests.estimate_fallback_weight("tests/test_tiny_helper.py", repo_root=root)
            w_small_2 = shard_tests.estimate_fallback_weight("tests/test_tiny_helper.py", repo_root=root)
            w_heavy = shard_tests.estimate_fallback_weight("tests/test_custom_panoramic_replay.py", repo_root=root)

            self.assertEqual(w_small_1, w_small_2)
            self.assertGreater(w_small_1, 0.0)
            self.assertGreater(w_heavy, w_small_1 * 5.0)

            # Unseen file works cleanly inside assign_shards with empty manifest
            buckets, resolved = shard_tests.assign_shards(
                ["tests/test_tiny_helper.py", "tests/test_custom_panoramic_replay.py"],
                2,
                timings={},
                repo_root=root,
            )
            self.assertEqual(sorted(f for b in buckets for f in b), [
                "tests/test_custom_panoramic_replay.py",
                "tests/test_tiny_helper.py",
            ])
            self.assertEqual(resolved["tests/test_custom_panoramic_replay.py"], w_heavy)


class TestDualPrebuiltSiteFixtureAndCIWorkflow(unittest.TestCase):
    def _make_site(self, target: Path, *, profile: str) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for marker in _site_fixture._REQUIRED_MARKERS:
            if marker == "manifest.json":
                (target / marker).write_text(
                    json.dumps({"site_profile": profile}, ensure_ascii=False),
                    encoding="utf-8",
                )
            else:
                (target / marker).write_text("<html>ok</html>", encoding="utf-8")

    def test_shared_site_pins_lab_profile_and_reader_fixture_reuses_prebuilt_env(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(_site_fixture, "_CACHED_SITE_DIR", None),
            patch.object(_site_fixture, "_OWNED_TEMP_DIR", None),
            patch.object(_site_fixture, "_CACHED_LINT_RC", {}),
            patch.object(_site_fixture, "_READER_FIXTURE", None),
            patch.object(_site_fixture, "_CACHED_READER_LINT_RC", {}),
            patch.object(_site_fixture, "_ATEXIT_REGISTERED", True),
        ):
            for key in (
                _site_fixture.ENV_SITE_DIR,
                _site_fixture.ENV_SITE_LINTED,
                _site_fixture.ENV_READER_SITE_DIR,
                _site_fixture.ENV_READER_SITE_LINTED,
                _site_fixture.ENV_READER_SUMMARY_JSON,
            ):
                os.environ.pop(key, None)

            try:
                # 1. Local fallback of get_shared_readonly_site explicitly passes profile="lab"
                seen_profiles: list[str] = []

                def _fake_build_lab(out_dir: Path, *, profile: str = "reader") -> dict:
                    seen_profiles.append(profile)
                    self._make_site(out_dir, profile=profile)
                    return {"out_dir": str(out_dir), "site_profile": profile, "html_files": 6}

                with patch.object(build_site, "build_site", side_effect=_fake_build_lab) as m_build:
                    got_lab = _site_fixture.get_shared_readonly_site()
                    self.assertTrue(got_lab.is_dir())
                    m_build.assert_called_once()
                    self.assertEqual(seen_profiles, ["lab"])

                # 2. strict_reader_fixture reuses GIR_TEST_READER_SITE_DIR + GIR_TEST_READER_SITE_LINTED=1 at 0.0s
                with tempfile.TemporaryDirectory() as tmp:
                    reader_dir = Path(tmp) / "reader"
                    self._make_site(reader_dir, profile="reader")
                    summary_path = Path(tmp) / "reader-summary.json"
                    summary_path.write_text(
                        json.dumps({"site_profile": "reader", "html_files": 42, "custom_tag": "ci"}),
                        encoding="utf-8",
                    )

                    os.environ[_site_fixture.ENV_READER_SITE_DIR] = str(reader_dir)
                    os.environ[_site_fixture.ENV_READER_SITE_LINTED] = "1"
                    os.environ[_site_fixture.ENV_READER_SUMMARY_JSON] = str(summary_path)

                    with (
                        patch.object(build_site, "build_site") as m_build,
                        patch.object(lint_site, "main") as m_lint,
                    ):
                        site, summary, rc = _site_fixture.strict_reader_fixture()
                        self.assertEqual(site, reader_dir.resolve())
                        self.assertEqual(rc, 0)
                        self.assertEqual(summary["site_profile"], "reader")
                        self.assertEqual(summary["html_files"], 42)
                        self.assertEqual(summary["custom_tag"], "ci")
                        m_build.assert_not_called()
                        m_lint.assert_not_called()

                    # Without GIR_TEST_READER_SITE_LINTED=1, lint runs once and caches
                    os.environ.pop(_site_fixture.ENV_READER_SITE_LINTED, None)
                    with patch.object(lint_site, "main", return_value=0) as m_lint:
                        _, _, rc1 = _site_fixture.strict_reader_fixture()
                        _, _, rc2 = _site_fixture.strict_reader_fixture()
                        self.assertEqual((rc1, rc2), (0, 0))
                        m_lint.assert_called_once()

                    # A lab site placed in GIR_TEST_READER_SITE_DIR is NOT accepted as a reader fixture
                    wrong_profile = Path(tmp) / "lab"
                    self._make_site(wrong_profile, profile="lab")
                    os.environ[_site_fixture.ENV_READER_SITE_DIR] = str(wrong_profile)
                    self.assertIsNone(_site_fixture._env_prebuilt_reader_site())
            finally:
                _site_fixture._cleanup_owned_temp_dir()

    def test_deploy_pages_workflow_parity_dual_sites_cache_lpt_and_seal_replay(self) -> None:
        wf = (ROOT / ".github" / "workflows" / "deploy-pages.yml").read_text(encoding="utf-8")
        for required in (
            "actions/cache@v4",
            "python3 scripts/publish_research_note.py --check",
            "python3 scripts/publish_site.py --check-manuscripts",
            "name: prebuilt-sites",
            "GIR_TEST_SITE_DIR: ${{ runner.temp }}/prebuilt-sites/lab",
            "GIR_TEST_SITE_LINTED: \"1\"",
            "GIR_TEST_READER_SITE_DIR: ${{ runner.temp }}/prebuilt-sites/reader",
            "GIR_TEST_READER_SITE_LINTED: \"1\"",
            "GIR_TEST_READER_SUMMARY_JSON: ${{ runner.temp }}/prebuilt-sites/reader-summary.json",
            "python3 scripts/shard_tests.py --shard",
            "git fetch --no-tags --depth=1 origin a5e8df432b33e6420b53620f89e71558bbbb5ac5",
            "test_actual_prior_edition_replays_against_the_git_commit_without_live_state",
        ):
            self.assertIn(required, wf)
        # publish_site.py --check-manuscripts already runs edition_research & equity_challenger_trials
        self.assertNotIn("edition_research.py --check-current", wf)
        self.assertNotIn("equity_challenger_trials.py check-all", wf)


if __name__ == "__main__":
    unittest.main()

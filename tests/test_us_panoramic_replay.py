from datetime import timedelta
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import equity_annual_evidence as annual, freeze_research_inputs as freeze, us_panoramic_replay as replay
from scripts.models_v2.us_valuation import evaluate_us_panoramic
from scripts.providers.us_fundamentals import load_us_fundamentals_offline


REPOSITORY = Path(__file__).resolve().parents[1]


class USPanoramicReplayTest(TestCase):
    def test_actual_capture_and_full_replay_use_only_private_archive(self):
        with TemporaryDirectory() as folder:
            private = Path(folder) / "private"
            receipt = replay.capture(REPOSITORY, private)
            self.assertEqual(replay.capture(REPOSITORY, private), receipt)
            frozen = json.loads(receipt.read_bytes())
            stamp = frozen["captured_at"]
            self.assertEqual(len(frozen["sources"]), 28)
            self.assertIn("research/snapshots/2026-12-01-midday/snapshot.json", frozen["sources"])
            self.assertIn("research/source-archive/2026-12-01_1130/manifest.json", frozen["sources"])
            self.assertIn("research/snapshots/2026-12-01-midday/assets/klines/stocks_us.json", frozen["sources"])
            self.assertIn(
                "equity/state/market_challenger_versions/20261202T070929000000Z/provenance.json",
                frozen["sources"],
            )
            self.assertFalse((REPOSITORY / replay.VERSIONS).exists())
            for cutoff in (frozen["as_of_cst"], (freeze.instant(stamp) - timedelta(microseconds=1)).isoformat()):
                with self.subTest(cutoff=cutoff), self.assertRaisesRegex(ValueError, "没有完整封存"):
                    replay.replay(private, cutoff)

            with patch("scripts.providers.us_fundamentals.fetch_sec_companyfacts_live", side_effect=AssertionError("live fetch")):
                result = replay.replay(private, stamp)
            subprocess_result = subprocess.run(
                [sys.executable, "scripts/us_panoramic_replay.py", "replay", "--archive", str(private), "--known-at", stamp],
                cwd=REPOSITORY, check=True, capture_output=True,
            )
            self.assertEqual(freeze.encoded(result), subprocess_result.stdout)
            base = evaluate_us_panoramic(REPOSITORY, include_live_fetch=False)
            self.assertEqual({key: result[key] for key in base}, base)
            self.assertEqual(result["replay_evidence"]["model_cutoff_cst"], frozen["as_of_cst"])
            self.assertEqual(result["disclosure_coverage"]["unavailable_reasons"], {"HTTP Error 403: Forbidden": 80})
            etf = result["etf_coverage"]
            self.assertEqual((etf["recorded"], etf["same_day_nav_records"], etf["without_compatible_reference"]),
                             (61, 12, 49))
            self.assertEqual(etf["catalogue_iopv_codes"], [])
            self.assertEqual(len(etf["legacy_catalogue_iopv_codes"]), 11)
            self.assertEqual(etf["other_iopv_codes_requiring_source_check"], [])

            live = private / freeze.MARKET_STATE
            live.write_bytes(b"This stray current state is excluded from the sealed inputs.")
            self.assertEqual(replay.replay(private, stamp), result)
            annual_input = next(path for path in frozen["sources"]
                                if path.startswith("equity/state/annual_valuation_evidence/") and not path.endswith("latest.json"))
            freeze._model_object_path(private, frozen["sources"][annual_input]).unlink()
            with self.assertRaisesRegex(FileNotFoundError, "封存对象缺失"):
                replay.replay(private, stamp)

    def test_annual_fundamentals_reject_late_and_tampered_versions(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / annual.DIR
            shutil.copytree(REPOSITORY / annual.DIR, directory)
            state = root / "equity/state"
            for name in ("stock_challenger.json", "deep_dossiers.json", "market_state.json", "klines/stocks_us.json"):
                target = state / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPOSITORY / "equity/state" / name, target)

            cutoff = json.loads((state / "market_state.json").read_bytes())["as_of_cst"]
            latest, original_digest = annual.snapshot_with_digest(root, cutoff)
            self.assertIsNotNone(latest)
            original = load_us_fundamentals_offline(root, known_at=cutoff)
            official = annual.verified(latest, cutoff)
            self.assertEqual(
                {r["key"]: r["filed_annual_eps"] for r in original["records"].values() if r["filed_annual_eps"] is not None},
                {key: fact["value"] for key, fact in official.items()},
            )
            self.assertTrue(all(r["xbrl_ttm_eps"] is None for r in original["records"].values()))
            late = {**latest, "captured_at": (freeze.instant(cutoff) + timedelta(hours=1)).isoformat()}
            raw = annual.encoded(late)
            digest = annual.digest(raw)
            path = directory / (digest + ".json")
            path.write_bytes(raw)
            (directory / "latest.json").write_bytes(annual.encoded({"sha256": digest}))
            self.assertEqual(annual.snapshot_with_digest(root, cutoff)[1], original_digest)
            self.assertEqual(load_us_fundamentals_offline(root, known_at=cutoff), original)
            one_microsecond = (freeze.instant(late["captured_at"]) - timedelta(microseconds=1)).isoformat()
            self.assertEqual(annual.snapshot_with_digest(root, one_microsecond)[1], original_digest)
            self.assertEqual(annual.snapshot_with_digest(root, late["captured_at"])[1], digest)

            other = next(p for p in directory.glob("*.json")
                         if len(p.stem) == 64 and p.stem not in {original_digest, digest})
            other.write_bytes(other.read_bytes() + b" ")
            malformed = annual.encoded({**late, "captured_at": 42})
            (directory / (annual.digest(malformed) + ".json")).write_bytes(malformed)
            incomplete = annual.encoded({**latest, "captured_at": cutoff, "rows": []})
            (directory / (annual.digest(incomplete) + ".json")).write_bytes(incomplete)
            self.assertEqual(load_us_fundamentals_offline(root, known_at=cutoff), original)
            bad_filing = json.loads(annual.encoded({**latest, "captured_at": cutoff}))
            apple = next(row for row in bad_filing["rows"] if row["key"] == "us-stock:AAPL")
            apple["sec"]["filings"][0]["acceptanceDateTime"] = None
            malformed_filing = annual.encoded(bad_filing)
            malformed_sha = annual.digest(malformed_filing)
            (directory / (malformed_sha + ".json")).write_bytes(malformed_filing)
            self.assertEqual(load_us_fundamentals_offline(root, known_at=cutoff), original)
            (directory / "latest.json").write_bytes(annual.encoded({"sha256": malformed_sha}))
            malformed_active = load_us_fundamentals_offline(root, known_at=cutoff)
            self.assertTrue(all(row["filed_annual_eps"] is None for row in malformed_active["records"].values()))

            (directory / "latest.json").write_bytes(annual.encoded({"sha256": digest}))

            path.write_bytes(raw + b" ")
            missing = load_us_fundamentals_offline(root, known_at=late["captured_at"])
            self.assertEqual(set(missing["records"]), set(original["records"]))
            self.assertTrue(all(row["filed_annual_eps"] is None for row in missing["records"].values()))
            (state / "market_state.json").unlink()
            self.assertEqual(load_us_fundamentals_offline(root), missing)

    def test_cash_early_close_separate_from_vix_and_asian_inputs(self):
        for symbol, market, row_date, bound in (
            ("idx_SPX", "us-stock", "2026-11-27", "2026-11-27T13:00:00-05:00"),
            ("idx_VIX", "us-stock", "2026-11-27", "2026-11-27T13:15:00-05:00"),
            ("idx_VIX", "us-stock", "2026-12-01", "2026-12-01T16:15:00-05:00"),
            ("idx_TWII", "tw-stock", "2026-12-02", "2026-12-02T13:33:00+08:00"),
            ("idx_N225", "jp-stock", "2026-12-02", "2026-12-02T15:30:00+09:00"),
            ("etf_03096", "hk-stock", "2026-12-24", "2026-12-24T12:10:00+08:00"),
            ("etf_CSPX", "uk-stock", "2026-12-24", "2026-12-24T12:49:00+00:00"),
            ("etf_513500", "a-share", "2026-12-02", "2026-12-02T15:00:00+08:00"),
        ):
            with self.subTest(symbol=symbol, date=row_date):
                close = freeze.instant(bound)
                rows = [[row_date, 100]]
                with self.assertRaisesRegex(ValueError, f"当地收盘或遇休市 {symbol}"):
                    replay._check_bar_cutoff(symbol, rows, close - timedelta(microseconds=1), market)
                replay._check_bar_cutoff(symbol, rows, close, market)

    def test_previous_holidays_remain_ineligible(self):
        for symbol, market, holiday in (
            ("idx_SPX", "us-stock", "2026-11-26"),
            ("idx_SPX", "us-stock", "2024-12-25"),
            ("idx_TWII", "tw-stock", "2026-01-01"),
            ("etf_513500", "a-share", "2026-10-05"),
            ("etf_CSPX", "uk-stock", "2026-04-03"),
            ("etf_03096", "hk-stock", "2026-10-19"),
        ):
            with self.subTest(symbol=symbol, holiday=holiday), self.assertRaisesRegex(ValueError, "休市"):
                replay._check_bar_cutoff(symbol, [[holiday, 100]], freeze.instant("2026-12-02T18:00:00Z"), market)

    def test_previous_vix_global_holiday_row_retains_its_own_basis(self):
        rows = [["2026-11-26", 26.80]]
        with self.assertRaisesRegex(ValueError, "休市"):
            replay._check_bar_cutoff("idx_VIX", rows, freeze.instant("2026-11-26T16:15:00-05:00"))
        replay._check_bar_cutoff("idx_VIX", rows, freeze.instant("2026-11-27T00:00:00-05:00"))

    def test_capture_refuses_shared_existing_directory_and_other_git_workspace(self):
        with TemporaryDirectory() as folder:
            other = Path(folder)
            (other / "other-repo").mkdir()
            (other / "other-repo" / ".git").write_text("gitdir: test-worktree")
            with self.assertRaisesRegex(ValueError, "Git 工作区外"):
                replay.capture(REPOSITORY, other / "other-repo" / "private")
            shared = other / "shared"
            shared.mkdir()
            shared.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "只应允许当前用户访问"):
                replay.capture(REPOSITORY, shared)

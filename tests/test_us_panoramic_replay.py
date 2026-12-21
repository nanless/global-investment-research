from collections import Counter
from datetime import timedelta
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import edition_inventory, equity_annual_evidence as annual, equity_market_challenger, fund_observations
from scripts import freeze_research_inputs as freeze, us_panoramic_replay as replay
from scripts.gir_core.market_inputs import select_known_shard
from scripts.models_v2.news_liquidity_engine import visible_etf_premium
from scripts.models_v2.us_news_liquidity_engine import extract_us_etf_inventory_shocks
from scripts.models_v2.us_valuation import evaluate_us_panoramic
from scripts.providers.us_fundamentals import load_us_fundamentals_offline


REPOSITORY = Path(__file__).resolve().parents[1]


class USPanoramicReplayTest(TestCase):
    def test_historical_gldm_official_nav_remains_admissible(self):
        folder = REPOSITORY / edition_inventory.DIR / "2026-12-02_1800"
        packet = edition_inventory.read_packet(
            folder, digest="2e20b1184c61c23eba4aede0adef325cd1d925ec4650d65672c49a64d6923a2c",
        )
        product = {"code": "GLDM", "channel": "离岸美股", "region": "global", "asset_class": "gold"}
        _, funds = extract_us_etf_inventory_shocks(
            packet, [product], {}, {}, True, cutoff="2026-12-02T18:33:00+08:00",
        )
        fund = funds["GLDM"]
        self.assertTrue(fund["nav_verified"])
        self.assertEqual(fund["iopv_source"], "verified_nav")
        self.assertEqual(fund["nav_date"], "2026-12-01")
        self.assertEqual((fund["close"], fund["nav"]), (71.389999, 71.820274))
        self.assertEqual(fund["effective_premium_pct"], -0.60)
        self.assertFalse(fund["new_buy_allowed"])
        proof = fund["premium_input_evidence"]
        self.assertEqual(len(proof["close_receipts"]), 2)
        self.assertEqual(
            [receipt["url"] for receipt in proof["comparison_receipts"]],
            ["https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-gldm.xlsx"],
        )

    def test_actual_capture_and_full_replay_use_only_private_archive(self):
        with TemporaryDirectory() as folder:
            private = Path(folder) / "private"
            receipt = replay.capture(REPOSITORY, private)
            self.assertEqual(replay.capture(REPOSITORY, private), receipt)
            frozen = json.loads(receipt.read_bytes())
            stamp = frozen["captured_at"]
            cutoff = frozen["as_of_cst"]
            sources = frozen["sources"]
            self.assertTrue({path.as_posix() for path in replay.CORE_INPUTS.values()} <= sources.keys())
            for path, digest in sources.items():
                self.assertEqual(sha256((REPOSITORY / path).read_bytes()).hexdigest(), digest, path)
            state = json.loads((REPOSITORY / freeze.MARKET_STATE).read_bytes())
            for path in (replay.CORE_INPUTS["core_klines"], replay.CORE_INPUTS["us_stock_klines"]):
                raw = (REPOSITORY / path).read_bytes()
                _, selected_shard = select_known_shard(
                    REPOSITORY, path.as_posix(), json.loads(raw), sha256(raw).hexdigest(), cutoff,
                )
                self.assertNotEqual(selected_shard["status"], "unavailable", path)
                for dependency in selected_shard.get("paths", []):
                    self.assertIn(dependency, sources)
            history_path, history = equity_market_challenger.select_report(
                REPOSITORY, cutoff, min_year=int(min(replay.STITCHED_HISTORY_YEARS)),
            )
            self.assertIn(history_path.relative_to(REPOSITORY).as_posix(), sources)
            provenance = history_path.parent / "provenance.json"
            if provenance.is_file():
                self.assertIn(provenance.relative_to(REPOSITORY).as_posix(), sources)
            for year in replay.STITCHED_HISTORY_YEARS:
                path = equity_market_challenger.part_path(REPOSITORY, history["input_parts"][year])
                self.assertIn(path.relative_to(REPOSITORY).as_posix(), sources)
            self.assertFalse((REPOSITORY / replay.VERSIONS).exists())
            for unavailable_at in (cutoff, (freeze.instant(stamp) - timedelta(microseconds=1)).isoformat()):
                with self.subTest(cutoff=unavailable_at), self.assertRaisesRegex(ValueError, "没有完整封存"):
                    replay.replay(private, unavailable_at)

            with patch("scripts.providers.us_fundamentals.fetch_sec_companyfacts_live", side_effect=AssertionError("live fetch")):
                result = replay.replay(private, stamp)
            subprocess_result = subprocess.run(
                [sys.executable, "scripts/us_panoramic_replay.py", "replay", "--archive", str(private), "--known-at", stamp],
                cwd=REPOSITORY, check=True, capture_output=True,
            )
            self.assertEqual(freeze.encoded(result), subprocess_result.stdout)
            base = evaluate_us_panoramic(REPOSITORY, include_live_fetch=False)
            self.assertEqual({key: result[key] for key in base}, base)
            us_stk_map = {row["ticker"]: row for row in base["stocks"]}
            for tk in ("TSLA", "RKLB"):
                self.assertNotEqual(us_stk_map[tk]["valuation_regime"], "rule_of_40_saas")
                self.assertEqual(us_stk_map[tk]["ssot_paradigm"], "core_consumer_pharma")
            self.assertTrue(us_stk_map["RKLB"]["hyper_duration_guard"])
            for row in base["indices"]:
                for ck in ("cone_5d", "cone_20d"):
                    if row.get(ck):
                        self.assertEqual(row[ck]["factor_adjusted"]["direction_mode"], "vol_only")
                        self.assertEqual(row[ck]["factor_adjusted"]["eff_drift_pct"], 0.0)
            for row in base["stocks"]:
                self.assertIn("ssot_paradigm", row)
                self.assertIn("ssot_confidence", row)
                self.assertIn("ssot_paradigm_maturity", row)
            self.assertEqual(result["replay_evidence"]["model_cutoff_cst"], cutoff)
            folder = replay.EDITION_DISCLOSURES / frozen["edition_id"]
            disclosure_digest = json.loads((REPOSITORY / folder / "latest.json").read_bytes())["sha256"]
            disclosure_path = folder / (disclosure_digest + ".json")
            self.assertEqual(sources[disclosure_path.as_posix()], disclosure_digest)
            disclosure = json.loads((REPOSITORY / disclosure_path).read_bytes())
            filings = [row for row in disclosure["rows"] if row["key"].startswith("us-stock:")]
            self.assertEqual(len(filings), 80)
            self.assertEqual(result["disclosure_coverage"]["recorded"], 80)
            self.assertEqual(result["disclosure_coverage"]["status_counts"], Counter(row["status"] for row in filings))
            self.assertEqual(result["disclosure_coverage"]["unavailable_reasons"],
                             Counter(row.get("issue") or "未注明" for row in filings if row["status"] == "unavailable"))
            self.assertEqual(result["disclosure_coverage"]["usable_documents"],
                             sum(len(row.get("documents", [])) for row in filings if row["status"] == "checked"))

            resolved_inventory = (
                edition_inventory.resolve_folder_as_of(REPOSITORY, freeze.instant(cutoff), preferred_edition=frozen["edition_id"])
                or (REPOSITORY / edition_inventory.DIR / frozen["edition_id"])
            )
            inventory_folder = resolved_inventory.relative_to(REPOSITORY)
            digest, packet = edition_inventory.select_as_of(resolved_inventory, freeze.instant(cutoff))
            self.assertEqual(sources[(inventory_folder / (digest + ".json")).as_posix()], digest)
            rows = {row["code"]: row for row in packet["rows"]}
            catalogue = {row["code"]: row for row in json.loads(
                (REPOSITORY / replay.CORE_INPUTS["etf_universe"]).read_bytes(),
            )["etfs"]}
            official, legacy = [], []
            horizon = freeze.instant(cutoff)
            rules = state.get("calendar_overrides")
            for fund in result["etfs"]:
                code = fund["code"]
                row = rows.get(code, {})
                product = catalogue.get(code, {})
                day, close = row.get("day"), row.get("close")
                if visible_etf_premium(row, product, cutoff, rules):
                    official.append(code)
                    self.assertTrue(fund_observations.fund_close_receipts(row, horizon, calendar_overrides=rules), code)
                    self.assertTrue(fund_observations.fund_nav_receipts(row, horizon, calendar_overrides=rules), code)
                    self.assertEqual(fund["iopv_source"], "verified_nav", code)
                    self.assertAlmostEqual(fund["effective_premium_pct"], 100 * (close / row["nav"] - 1), places=2)
                else:
                    self.assertEqual(fund["iopv_source"], "nav_unavailable", code)
                    self.assertIsNone(fund["effective_premium_pct"], code)
                observation = fund_observations.premium_observation(row, day, cutoff) or (
                    fund_observations.premium_observation(product, day, cutoff)
                )
                if (observation and observation["source_kind"] == "catalogue_observation"
                        and (close is None or isclose(close, observation["close"], abs_tol=0.0005))):
                    legacy.append(code)
            etf = result["etf_coverage"]
            self.assertEqual((etf["recorded"], etf["same_day_nav_records"], etf["without_compatible_reference"]),
                             (61, len(official), 61 - len(official)))
            self.assertEqual(etf["catalogue_iopv_codes"], [])
            self.assertEqual(etf["legacy_catalogue_iopv_codes"], sorted(legacy))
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
            self.assertTrue(any(row["close"] is not None for row in missing["records"].values()))
            (state / "market_state.json").unlink()
            no_market_state = load_us_fundamentals_offline(root)
            self.assertEqual(set(no_market_state["records"]), set(missing["records"]))
            self.assertTrue(all(row["filed_annual_eps"] is None for row in no_market_state["records"].values()))
            self.assertTrue(all(row["close"] is None and row["chg_1d_pct"] is None
                                for row in no_market_state["records"].values()))
            price_fields = {"close", "chg_1d_pct", "safety_anchor_mispricing_pct"}
            strip_prices = lambda payload: {
                **payload,
                "records": {
                    tk: {k: v for k, v in rec.items() if k not in price_fields}
                    for tk, rec in payload["records"].items()
                },
            }
            self.assertEqual(strip_prices(no_market_state), strip_prices(missing))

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

    def test_shard_bar_cutoff_allows_open_intraday_only_and_rejects_holiday_or_future(self):
        bounded = [["2026-12-04", 59944.73]]
        raw_midday = [*bounded, ["2026-12-07", 59766.93]]
        # Monday 12:20 CST (13:20 JST) is inside Tokyo open session: midday bar allowed when bounded bars are closed.
        replay._check_shard_bar_cutoff("idx_N225", raw_midday, bounded, freeze.instant("2026-12-07T12:20:00+08:00"), "jp-stock")
        # Before Tokyo open (07:30 CST = 08:30 JST), a same-day bar MUST still be rejected.
        with self.assertRaisesRegex(ValueError, "当地收盘或遇休市 idx_N225"):
            replay._check_shard_bar_cutoff("idx_N225", raw_midday, bounded, freeze.instant("2026-12-07T07:30:00+08:00"), "jp-stock")
        # Future-dated bar and holiday bar MUST still be rejected.
        with self.assertRaisesRegex(ValueError, "当地收盘或遇休市 idx_N225"):
            replay._check_shard_bar_cutoff("idx_N225", [*bounded, ["2026-12-08", 60000.0]], bounded, freeze.instant("2026-12-07T12:20:00+08:00"), "jp-stock")
        with self.assertRaisesRegex(ValueError, "休市"):
            replay._check_shard_bar_cutoff("etf_513500", [["2026-10-05", 1.0]], [], freeze.instant("2026-10-05T12:20:00+08:00"), "a-share")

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

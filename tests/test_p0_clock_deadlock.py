"""Dedicated P0 regression tests for K-line clock deadlock resolution & zero-lookahead isolation."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from scripts import fund_execution_status
from scripts.gir_core.market_inputs import select_known_shard
from scripts.gir_core.observations import (
    available_by,
    bound_shard_if_available,
    filter_shard_document_at_cutoff,
    shard_available_for_cutoff,
)
from scripts.models_v2.fixed_income_valuation import _load_kline_shards

REPO_ROOT = Path(__file__).resolve().parents[1]


class P0ClockDeadlockTests(unittest.TestCase):
    def test_live_2026_12_03_1800_selects_current_file_with_zero_intraday_lookahead(self) -> None:
        state = json.loads((REPO_ROOT / "equity/state/market_state.json").read_bytes())
        cutoff = state["as_of_cst"]
        edition = state["edition_id"]

        for name in (
            "core.json",
            "etfs_onshore.json",
            "etfs_offshore.json",
            "etfs_crossborder.json",
            "stocks_a.json",
            "stocks_hk.json",
            "stocks_us.json",
        ):
            relative = f"equity/state/klines/{name}"
            raw = (REPO_ROOT / relative).read_bytes()
            current = json.loads(raw)
            digest = sha256(raw).hexdigest()
            doc, evidence = select_known_shard(REPO_ROOT, relative, current, digest, cutoff)
            with self.subTest(shard=name):
                self.assertEqual(evidence["status"], "current_file")
                self.assertEqual(evidence["edition"], edition)
                self.assertEqual(evidence["sha256"], digest)
                self.assertEqual(evidence["generated_at_cst"], current["generated_at_cst"])
                self.assertEqual(evidence["known_at"], cutoff)
                self.assertTrue(doc.get("series"))

        # Specifically verify bar-level point-in-time filtering on core.json at 2026-12-03T21:39:00+08:00
        core_raw = (REPO_ROOT / "equity/state/klines/core.json").read_bytes()
        core_doc, _ = select_known_shard(
            REPO_ROOT, "equity/state/klines/core.json", json.loads(core_raw), sha256(core_raw).hexdigest(), cutoff,
        )
        if cutoff == "2026-12-03T21:39:00+08:00":
            # A-share (15:00 CST) & HK (16:10 HKT) closed before 21:39 CST -> 2026-12-03 preserved
            self.assertEqual(core_doc["series"]["idx_sh000001"]["bars"][-1][0], "2026-12-03")
            self.assertEqual(core_doc["series"]["idx_hkHSI"]["bars"][-1][0], "2026-12-03")
            # DAX (18:00 CET = next-day 01:00 CST) NOT closed at 21:39 CST -> provisional 2026-12-03 stripped!
            self.assertLessEqual(core_doc["series"]["idx_GDAXI"]["bars"][-1][0], "2026-12-02")
            # US equities (16:00 EST = next-day 05:00 CST) & US Treasury rates NOT closed -> <= 2026-12-02
            self.assertLessEqual(core_doc["series"]["idx_SPX"]["bars"][-1][0], "2026-12-02")
            self.assertLessEqual(core_doc["series"]["rate_US10Y"]["bars"][-1][0], "2026-12-02")
            # Non-cash close-clock enforcement on live core.json:
            # 24h global commodities & FX (NY 17:00) and UTC crypto NOT closed at 21:39 CST -> <= 2026-12-02
            for sym in ("cmd_XAU", "cmd_GC", "cmd_OIL", "fx_USDJPY", "crypto_BTC"):
                with self.subTest(non_cash_stripped=sym):
                    item = core_doc["series"][sym]
                    self.assertLessEqual(item["bars"][-1][0], "2026-12-02")
                    self.assertEqual(item["latest_date"], item["bars"][-1][0])
                    self.assertEqual(item["latest_close"], item["bars"][-1][4])
                    self.assertEqual(item["prev_close"], item["bars"][-2][4])
            # Onshore SHFE (15:00 CST) & SGE (15:30 CST) closed before 21:39 CST -> 2026-12-03 preserved
            for sym in ("cmd_AU0", "cmd_Au9999"):
                with self.subTest(onshore_kept=sym):
                    item = core_doc["series"][sym]
                    self.assertEqual(item["bars"][-1][0], "2026-12-03")
                    self.assertEqual(item["latest_date"], "2026-12-03")

    def test_same_edition_post_cutoff_shard_never_leaks_bar_closed_after_cutoff(self) -> None:
        # Harsh lookahead test: 1130 edition cutoff at 14:55 CST (5m before A-share close),
        # but fetch_kline_data serialized the shard at 15:10 CST (10m after A-share close).
        # The 2026-12-03 A-share close MUST be stripped even though generated_at_cst >= 15:00 CST!
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            shard_path = root / "equity/state/klines/etfs_onshore.json"
            shard_path.parent.mkdir(parents=True)
            payload = {
                "edition_id": "2026-12-03_1130",
                "generated_at_cst": "2026-12-03T15:10:00+08:00",
                "series": {
                    "etf_511090": {
                        "group": "境内场内",
                        "market": "a-share",
                        "bars": [
                            ["2026-12-02", 100.0, 101.0, 99.0, 100.5, 1000],
                            ["2026-12-03", 100.5, 102.0, 100.0, 101.8, 1200],
                        ],
                    }
                },
            }
            raw = json.dumps(payload).encode("utf-8")
            shard_path.write_bytes(raw)

            # Before 15:00 close: 2026-12-03 bar MUST be dropped
            bars, _, evidence = _load_kline_shards(root, "2026-12-03T14:55:00+08:00")
            self.assertEqual(evidence["etfs_onshore.json"]["status"], "current_file")
            self.assertEqual(evidence["etfs_onshore.json"]["known_at"], "2026-12-03T14:55:00+08:00")
            self.assertEqual([b[0] for b in bars["etf_511090"]], ["2026-12-02"])

            # At 15:00 close (same edition): 2026-12-03 bar becomes admissible
            bars_closed, _, _ = _load_kline_shards(root, "2026-12-03T15:00:00+08:00")
            self.assertEqual([b[0] for b in bars_closed["etf_511090"]], ["2026-12-02", "2026-12-03"])

    def test_historical_cutoff_and_next_edition_shard_remain_strictly_isolated(self) -> None:
        evidence_dir = Path("research/snapshots/2026-12-01-midday")
        witness_rel = Path("research/source-archive/2026-12-01_1130/manifest.json")
        archived_core = evidence_dir / "assets/klines/core.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (evidence_dir / "snapshot.json", witness_rel, archived_core):
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO_ROOT / rel, dest)

            # Next-edition shard evaluated against earlier edition cutoff -> rejected, falls back to published_archive
            next_edition_shard = {
                "edition_id": "2026-12-04_0730",
                "generated_at_cst": "2026-12-04T08:00:00+08:00",
                "series": {"idx_sh000001": {"group": "a_index", "bars": [["2026-12-03", 1, 1, 1, 1, 1]]}},
            }
            doc, proof = select_known_shard(
                root,
                "equity/state/klines/core.json",
                next_edition_shard,
                sha256(json.dumps(next_edition_shard).encode()).hexdigest(),
                "2026-12-03T21:39:00+08:00",
            )
            self.assertEqual(proof["status"], "published_archive")
            self.assertEqual(proof["edition"], "2026-12-01_1130")
            self.assertEqual(doc["edition_id"], "2026-12-01_1130")

            # Synthetic shard without edition_id and generated_at > cutoff -> rejected (not current_file)
            no_eid_shard = {
                "generated_at_cst": "2026-12-03T21:50:29+08:00",
                "series": {"idx_sh000001": {"group": "a_index", "bars": [["2026-12-03", 1, 1, 1, 1, 1]]}},
            }
            _, proof_no_eid = select_known_shard(
                root,
                "equity/state/klines/core.json",
                no_eid_shard,
                sha256(json.dumps(no_eid_shard).encode()).hexdigest(),
                "2026-12-03T21:39:00+08:00",
            )
            self.assertEqual(proof_no_eid["status"], "published_archive")

    def test_shard_clock_and_calendar_edge_cases(self) -> None:
        # Strict receipt gate available_by remains exact (<= cutoff) down to 1 microsecond
        self.assertTrue(available_by("2026-12-03T21:39:00+08:00", received_at="2026-12-03T21:39:00+08:00"))
        self.assertFalse(available_by("2026-12-03T21:39:00+08:00", received_at="2026-12-03T21:39:00.000001+08:00"))

        # Same-edition finalization window allows midnight rollover within 30m grace
        self.assertTrue(
            shard_available_for_cutoff(
                "2026-12-03T23:55:00+08:00",
                edition_id="2026-12-03_1800",
                generated_at="2026-12-04T00:15:00+08:00",
            )
        )
        self.assertFalse(
            shard_available_for_cutoff(
                "2026-12-03T23:55:00+08:00",
                edition_id="2026-12-03_1800",
                generated_at="2026-12-04T00:31:00+08:00",
            )
        )
        # Morning cutoff cannot admit midday edition shard
        self.assertFalse(
            shard_available_for_cutoff(
                "2026-12-04T08:30:00+08:00",
                edition_id="2026-12-04_1130",
                generated_at="2026-12-04T12:15:00+08:00",
            )
        )

        # Weekend, holiday, and US Black Friday early close (13:00 ET) filtering
        synthetic = {
            "edition_id": "2026-11-27_1800",
            "generated_at_cst": "2026-11-28T03:00:00+08:00",
            "series": {
                "idx_SPX": {
                    "group": "us_index",
                    "bars": [
                        ["2026-11-26", 1, 1, 1, 1, 1],  # Thanksgiving holiday -> excluded
                        ["2026-11-27", 2, 2, 2, 2, 2],  # Black Friday 13:00 ET early close
                        ["2026-11-28", 3, 3, 3, 3, 3],  # Saturday -> excluded
                    ],
                },
                "idx_sh000001": {
                    "group": "a_index",
                    "bars": [
                        ["2026-10-05", 1, 1, 1, 1, 1],  # Mainland holiday -> excluded
                        ["2026-11-27", 2, 2, 2, 2, 2],
                    ],
                },
            },
        }
        before_early = filter_shard_document_at_cutoff(synthetic, "2026-11-27T12:59:59-05:00")
        self.assertEqual(before_early["series"]["idx_SPX"]["bars"], [])
        at_early = filter_shard_document_at_cutoff(synthetic, "2026-11-27T13:00:00-05:00")
        self.assertEqual([b[0] for b in at_early["series"]["idx_SPX"]["bars"]], ["2026-11-27"])
        self.assertEqual([b[0] for b in at_early["series"]["idx_sh000001"]["bars"]], ["2026-11-27"])

    def test_non_cash_close_clocks_and_recomputed_summary_fields(self) -> None:
        bars_3 = [
            ["2026-12-01", 100.0, 101.0, 99.0, 100.0, 10],
            ["2026-12-02", 100.0, 106.0, 99.5, 105.0, 20],
            ["2026-12-03", 105.0, 125.0, 104.0, 120.0, 30],
        ]

        def make_item(bars=bars_3, **extra):
            return {
                "latest_date": bars[-1][0],
                "bars_count": len(bars),
                "latest_close": bars[-1][4],
                "prev_close": bars[-2][4],
                "change_pct": round((bars[-1][4] - bars[-2][4]) / bars[-2][4] * 100.0, 2),
                "bars": list(bars),
                **extra,
            }

        shard = {
            "edition_id": "2026-12-03_1800",
            "generated_at_cst": "2026-12-03T21:50:29+08:00",
            "series": {
                "cmd_XAU": make_item(),
                "cmd_GC": make_item(),
                "cmd_OIL": make_item(),
                "fx_USDJPY": make_item(),
                "crypto_BTC": make_item(),
                "cmd_AU0": make_item(),
                "cmd_Au9999": make_item(),
                "dce_meal": make_item(),
                "unknown_feed": make_item(),
            },
        }

        # At 21:39 CST (= 08:39 EST = 13:39 UTC):
        # - Global 24h commodities, FX, UTC crypto, and unknown symbols strip 2026-12-03
        # - SHFE/DCE (15:00 CST) and SGE (15:30 CST) keep 2026-12-03
        evening = filter_shard_document_at_cutoff(shard, "2026-12-03T21:39:00+08:00")["series"]
        for sym in ("cmd_XAU", "cmd_GC", "cmd_OIL", "fx_USDJPY", "crypto_BTC", "unknown_feed"):
            with self.subTest(evening_stripped=sym):
                rec = evening[sym]
                self.assertEqual([b[0] for b in rec["bars"]], ["2026-12-01", "2026-12-02"])
                self.assertEqual(rec["latest_date"], "2026-12-02")
                self.assertEqual(rec["bars_count"], 2)
                self.assertEqual(rec["latest_close"], 105.0)
                self.assertEqual(rec["prev_close"], 100.0)
                self.assertEqual(rec["change_pct"], 5.0)
        for sym in ("cmd_AU0", "cmd_Au9999", "dce_meal"):
            with self.subTest(evening_kept=sym):
                rec = evening[sym]
                self.assertEqual([b[0] for b in rec["bars"]], ["2026-12-01", "2026-12-02", "2026-12-03"])
                self.assertEqual(rec["latest_date"], "2026-12-03")
                self.assertEqual(rec["latest_close"], 120.0)
                self.assertEqual(rec["prev_close"], 105.0)
                self.assertEqual(rec["change_pct"], 14.29)

        # At 11:30 CST (midday): both cmd_AU0 (15:00) and cmd_Au9999 (15:30) strip 2026-12-03
        midday = filter_shard_document_at_cutoff(shard, "2026-12-03T11:30:00+08:00")["series"]
        for sym in ("cmd_AU0", "cmd_Au9999", "dce_meal"):
            with self.subTest(midday_stripped=sym):
                self.assertEqual([b[0] for b in midday[sym]["bars"]], ["2026-12-01", "2026-12-02"])
                self.assertEqual(midday[sym]["latest_close"], 105.0)
                self.assertEqual(midday[sym]["prev_close"], 100.0)
                self.assertEqual(midday[sym]["change_pct"], 5.0)

        # At 15:00 CST: SHFE/DCE (15:00) completes while SGE (15:30) is still open
        at_1500 = filter_shard_document_at_cutoff(shard, "2026-12-03T15:00:00+08:00")["series"]
        self.assertEqual(at_1500["cmd_AU0"]["latest_date"], "2026-12-03")
        self.assertEqual(at_1500["cmd_Au9999"]["latest_date"], "2026-12-02")

        # At 15:30 CST: SGE completes
        at_1530 = filter_shard_document_at_cutoff(shard, "2026-12-03T15:30:00+08:00")["series"]
        self.assertEqual(at_1530["cmd_Au9999"]["latest_date"], "2026-12-03")

        # Summary field edge cases: < 2 surviving bars & 0 surviving bars never leave stale values
        short_shard = {
            "edition_id": "2026-12-03_1800",
            "generated_at_cst": "2026-12-03T21:50:29+08:00",
            "series": {
                "cmd_XAU": make_item(bars=bars_3[1:]),  # 2 bars -> 1 survives
                "cmd_OIL": make_item(bars=[bars_3[2], bars_3[2]]),  # all stripped -> 0 survive
            },
        }
        bounded_short = filter_shard_document_at_cutoff(short_shard, "2026-12-03T21:39:00+08:00")["series"]
        self.assertEqual(bounded_short["cmd_XAU"]["bars_count"], 1)
        self.assertEqual(bounded_short["cmd_XAU"]["latest_date"], "2026-12-02")
        self.assertEqual(bounded_short["cmd_XAU"]["latest_close"], 105.0)
        self.assertIsNone(bounded_short["cmd_XAU"]["prev_close"])
        self.assertIsNone(bounded_short["cmd_XAU"]["change_pct"])

        self.assertEqual(bounded_short["cmd_OIL"]["bars_count"], 0)
        self.assertIsNone(bounded_short["cmd_OIL"]["latest_date"])
        self.assertIsNone(bounded_short["cmd_OIL"]["latest_close"])
        self.assertIsNone(bounded_short["cmd_OIL"]["prev_close"])
        self.assertIsNone(bounded_short["cmd_OIL"]["change_pct"])

        # Mainland holiday excluded for SHFE & SGE
        holiday_shard = {
            "edition_id": "2026-10-05_1800",
            "generated_at_cst": "2026-10-05T21:00:00+08:00",
            "series": {
                "cmd_AU0": {"bars": [["2026-10-05", 1, 1, 1, 1, 1]]},
                "cmd_Au9999": {"bars": [["2026-10-05", 1, 1, 1, 1, 1]]},
            },
        }
        holiday_out = filter_shard_document_at_cutoff(holiday_shard, "2026-10-05T20:00:00+08:00")["series"]
        self.assertEqual(holiday_out["cmd_AU0"]["bars"], [])
        self.assertEqual(holiday_out["cmd_Au9999"]["bars"], [])

    def test_expected_edition_id_and_pre_cutoff_select_known_shard_filtering(self) -> None:
        # Morning (07:25–13:30) and midday (11:25–17:30) windows overlap at 12:00 CST.
        # expected_edition_id prevents a post-cutoff midday shard from leaking into a morning evaluation.
        midday_shard = {
            "edition_id": "2026-12-03_1130",
            "generated_at_cst": "2026-12-03T13:00:00+08:00",
            "series": {"cmd_XAU": {"bars": [["2026-12-02", 1, 1, 1, 100.0, 1], ["2026-12-03", 1, 1, 1, 120.0, 1]]}},
        }
        self.assertTrue(
            shard_available_for_cutoff(
                "2026-12-03T12:00:00+08:00",
                edition_id="2026-12-03_1130",
                generated_at="2026-12-03T13:00:00+08:00",
                expected_edition_id="2026-12-03_1130",
            )
        )
        self.assertFalse(
            shard_available_for_cutoff(
                "2026-12-03T12:00:00+08:00",
                edition_id="2026-12-03_1130",
                generated_at="2026-12-03T13:00:00+08:00",
                expected_edition_id="2026-12-03_0730",
            )
        )
        self.assertEqual(
            bound_shard_if_available(midday_shard, "2026-12-03T12:00:00+08:00", expected_edition_id="2026-12-03_0730"),
            {},
        )
        bounded_ok = bound_shard_if_available(
            midday_shard, "2026-12-03T12:00:00+08:00", expected_edition_id="2026-12-03_1130",
        )
        self.assertEqual([b[0] for b in bounded_ok["series"]["cmd_XAU"]["bars"]], ["2026-12-02"])

        # Pre-cutoff shard (gen <= stop) STILL strips unclosed intraday bars via select_known_shard
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pre_cutoff_shard = {
                "edition_id": "2026-12-03_1800",
                "generated_at_cst": "2026-12-03T20:00:00+08:00",
                "series": {
                    "cmd_XAU": {
                        "latest_date": "2026-12-03",
                        "latest_close": 120.0,
                        "prev_close": 105.0,
                        "change_pct": 14.29,
                        "bars_count": 3,
                        "bars": [
                            ["2026-12-01", 100.0, 101.0, 99.0, 100.0, 1],
                            ["2026-12-02", 100.0, 106.0, 99.5, 105.0, 1],
                            ["2026-12-03", 105.0, 125.0, 104.0, 120.0, 1],
                        ],
                    }
                },
            }
            doc, evidence = select_known_shard(
                root,
                "equity/state/klines/core.json",
                pre_cutoff_shard,
                sha256(json.dumps(pre_cutoff_shard).encode()).hexdigest(),
                "2026-12-03T21:39:00+08:00",
            )
            self.assertEqual(evidence["status"], "current_file")
            self.assertEqual([b[0] for b in doc["series"]["cmd_XAU"]["bars"]], ["2026-12-01", "2026-12-02"])
            self.assertEqual(doc["series"]["cmd_XAU"]["latest_close"], 105.0)
            self.assertEqual(doc["series"]["cmd_XAU"]["change_pct"], 5.0)

    def test_fund_execution_kline_volume_respects_pit_cutoff_and_mainland_holidays(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            klines = root / "equity/state/klines"
            klines.mkdir(parents=True)
            (klines / "etfs_crossborder.json").write_text(
                json.dumps({
                    "edition_id": "2026-12-03_1800",
                    "generated_at_cst": "2026-12-03T21:50:29+08:00",
                    "series": {
                        "etf_513800": {
                            "group": "境内QDII",
                            "has_volume": True,
                            "provider": "tencent_newfqkline",
                            "bars": [
                                ["2026-10-05", 1.70, 1.72, 1.69, 1.71, 300000],  # Mainland National Day holiday
                                ["2026-12-01", 1.75, 1.77, 1.74, 1.76, 450000],
                                ["2026-12-03", 1.78, 1.80, 1.78, 1.796, 416690],
                            ],
                        }
                    },
                }),
                encoding="utf-8",
            )
            # Historical replay (2026-12-01) MUST NOT read the future 2026-12-03_1800 live disk shard
            self.assertIsNone(
                fund_execution_status._verified_kline_session_volume(
                    root, "513800", "2026-12-01", datetime.fromisoformat("2026-12-01T20:00:00+08:00"),
                )
            )
            # Mainland holiday (2026-10-05) MUST be rejected even with an eligible shard
            self.assertIsNone(
                fund_execution_status._verified_kline_session_volume(
                    root, "513800", "2026-10-05", datetime.fromisoformat("2026-12-03T21:39:00+08:00"),
                )
            )
            # Same-edition completed session (2026-12-03 at 21:39 CST) confirms positive volume
            hit = fund_execution_status._verified_kline_session_volume(
                root, "513800", "2026-12-03", datetime.fromisoformat("2026-12-03T21:39:00+08:00"),
            )
            self.assertIsNotNone(hit)
            self.assertEqual(hit["volume"], 416690)
            self.assertEqual(hit["shard"], "etfs_crossborder.json")


if __name__ == "__main__":
    unittest.main()

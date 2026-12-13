from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import edition_inventory, freeze_research_inputs as freeze, global_satellite_replay, panoramic_archive
from scripts.models_v2.global_satellite_valuation import evaluate_global_satellites_panoramic
from scripts.providers.non_us_fundamentals import satellite_cash_filter, satellite_cash_shard
from tests.test_cross_market_event_routing import bind, rate_case


ROOT = Path(__file__).resolve().parents[1]


class GlobalSatelliteClockTests(unittest.TestCase):
    def test_provisional_bars_stay_provisional(self):
        previous = ["2026-12-01", 99, 101, 98, 100, 10]
        today = ["2026-12-02", 104, 114, 102, 110, 5]
        shard = {
            "generated_at_cst": "2026-12-02T18:46:05+08:00",
            "series": {
                key: {"bars": [previous, today]}
                for key in ("idx_GDAXI", "idx_FCHI", "idx_STOXX50E", "idx_FTSE", "idx_TOPIX")
            },
        }
        future_cutoff = "2026-12-03T02:00:00+08:00"
        result = satellite_cash_shard(shard, future_cutoff)["series"]
        for key in ("idx_GDAXI", "idx_FCHI", "idx_STOXX50E", "idx_FTSE"):
            self.assertEqual(result[key]["bars"], [previous], key)
            self.assertEqual(shard["series"][key]["bars"], [previous, today], key)
        self.assertEqual(result["idx_TOPIX"]["bars"], [previous, today])

        collected_later = {**shard, "generated_at_cst": future_cutoff}
        for cutoff, expected in (
            ("2026-12-03T00:59:59.999999+08:00", [previous]),
            ("2026-12-03T01:00:00+08:00", [previous, today]),
        ):
            fetched = satellite_cash_shard(collected_later, cutoff)["series"]
            self.assertEqual(fetched["idx_GDAXI"]["bars"], expected)

    def test_missing_shard_clock_checks_past_dates_in_the_market_timezone(self):
        previous = ["2026-12-01", 1, 1, 1, 1, 0]
        active = ["2026-12-02", 2, 2, 2, 2, 0]
        shard = {"series": {"idx_SPX": {"bars": [previous, active, ["2026-xx-02", 3]]}}}
        result = satellite_cash_shard(shard, "2026-12-03T02:00:00+08:00")
        self.assertEqual(result["series"]["idx_SPX"]["bars"], [previous])

    def test_official_market_holidays_and_black_friday_close(self):
        after = satellite_cash_filter("2026-12-02T18:33:00+08:00")
        self.assertFalse(after("a-share", "2026-10-05"))
        self.assertFalse(after("hk-stock", "2026-10-19"))
        self.assertFalse(after("tw-stock", "2026-01-01"))
        previous_only = satellite_cash_filter("2026-12-02")
        self.assertFalse(previous_only("a-share", "2026-10-05"))
        self.assertFalse(previous_only("hk-stock", "2026-10-19"))

        before_ny_close = satellite_cash_filter("2026-11-27T12:59:59.999999-05:00")
        at_ny_close = satellite_cash_filter("2026-11-27T13:00:00-05:00")
        self.assertFalse(before_ny_close("us-stock", "2026-11-27"))
        self.assertTrue(at_ny_close("us-stock", "2026-11-27"))

    def test_true_receipt_drives_replay_not_the_current_snapshot(self):
        with TemporaryDirectory(prefix="gir-satellite-private-") as folder:
            private = Path(folder)
            receipt = global_satellite_replay.capture(ROOT, private)
            doc = json.loads(receipt.read_text())
            known = datetime.fromisoformat(doc["captured_at"])
            with self.assertRaisesRegex(ValueError, "没有完整封存"):
                global_satellite_replay.replay(private, (known - timedelta(microseconds=1)).isoformat())
            calls = []

            def evaluate(view, *, include_backtest, include_live_fetch):
                self.assertNotEqual(view, ROOT)
                self.assertTrue(include_backtest)
                self.assertFalse(include_live_fetch)
                calls.append(view)
                return evaluate_global_satellites_panoramic(
                    view, include_backtest=include_backtest, include_live_fetch=include_live_fetch,
                )

            with patch.object(global_satellite_replay, "evaluate_global_satellites_panoramic", evaluate):
                result = global_satellite_replay.replay(private, known.isoformat())
            evidence = result.pop("replay_evidence")
            self.assertEqual(evidence["source_sha256"], doc["sources"])
            self.assertEqual(evidence["model_cutoff_cst"], doc["as_of_cst"])
            self.assertEqual(len(calls), 1)
            self.assertFalse(calls[0].exists())
            self.assertEqual(result, evaluate_global_satellites_panoramic(ROOT, include_backtest=True))

    def test_real_archive_selection_only_requires_news_packets_visible_at_model_cutoff(self):
        with TemporaryDirectory(prefix="gir-satellite-news-closure-") as folder:
            private = Path(folder) / "before"
            original = json.loads(global_satellite_replay.capture(ROOT, private).read_bytes())
            with panoramic_archive.frozen_view(
                private, original["captured_at"], global_satellite_replay.VERSIONS, "非美卫星",
                global_satellite_replay._objects,
            ) as (view, _):
                path = view / "equity/state/policy_calendar.json"
                calendar = json.loads(path.read_bytes())
                stop = freeze.instant(original["as_of_cst"])
                live, packets = rate_case()
                late, late_packets = bind({**{k: v for k, v in live.items() if k not in {"material", "expectation", "actual"}},
                                           "event_id": "after-cutoff-fixture",
                                           "received_at": (stop + timedelta(microseconds=1)).isoformat()},
                                          "此份原件晚于当班的真实截止时点。")
                path.write_text(json.dumps({**calendar, "event_records": [live, late]}), encoding="utf-8")
                for relative, data in {**packets, **late_packets}.items():
                    target = view / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data if relative in packets else b"truncated JSON")

                final = Path(folder) / "after"
                captured = json.loads(global_satellite_replay.capture(view, final).read_bytes())
                self.assertTrue({p.as_posix() for p in packets} <= captured["sources"].keys())
                self.assertFalse({p.as_posix() for p in late_packets} & captured["sources"].keys())
                result = global_satellite_replay.replay(final, captured["captured_at"])
                result.pop("replay_evidence")
                self.assertEqual(result, evaluate_global_satellites_panoramic(view, include_backtest=True))

    def test_replay_preserves_normal_model_downgrade_for_wrong_or_late_gold_snapshot(self):
        with TemporaryDirectory(prefix="gir-satellite-gold-closure-") as folder:
            first = Path(folder) / "before"
            original = json.loads(global_satellite_replay.capture(ROOT, first).read_bytes())
            with panoramic_archive.frozen_view(
                first, original["captured_at"], global_satellite_replay.VERSIONS, "非美卫星",
                global_satellite_replay._objects,
            ) as (view, _):
                path = view / panoramic_archive.GOLD
                snapshot = json.loads(path.read_bytes())
                after_model = freeze.instant(original["as_of_cst"]) + timedelta(microseconds=1)
                for name, changes in (
                    ("wrong-edition", {"edition_id": "1900-01-01_0730"}),
                    ("after-model", {"as_of_cst": after_model.isoformat(), "as_of_short": after_model.strftime("%Y-%m-%d %H:%M")}),
                ):
                    path.write_text(json.dumps({**snapshot, **changes}), encoding="utf-8")
                    destination = Path(folder) / name
                    captured = json.loads(global_satellite_replay.capture(view, destination).read_bytes())
                    self.assertEqual(captured["sources"][panoramic_archive.GOLD.as_posix()], sha256(path.read_bytes()).hexdigest())
                    result = global_satellite_replay.replay(destination, captured["captured_at"])
                    self.assertEqual(result.pop("replay_evidence")["gold_snapshot_status"], "rejected_at_model_cutoff")
                    self.assertEqual(result, evaluate_global_satellites_panoramic(view, include_backtest=True))

                future = (freeze.instant(original["captured_at"]) + timedelta(days=7)).isoformat()
                path.write_text(json.dumps({**snapshot, "as_of_cst": future}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "黄金输入超出非美卫星模型封存时刻"):
                    global_satellite_replay.capture(view, Path(folder) / "future")


    def test_replay_retains_the_earlier_inventory_behind_a_newer_pointer(self):
        with TemporaryDirectory(prefix="gir-satellite-inventory-") as folder:
            root = Path(folder)
            private = root / "early"
            early = json.loads(global_satellite_replay.capture(ROOT, private).read_bytes())
            with panoramic_archive.frozen_view(
                private, early["captured_at"], global_satellite_replay.VERSIONS, "非美卫星",
                global_satellite_replay._objects,
            ) as (view, _):
                cutoff = datetime.fromisoformat(early["as_of_cst"])
                inventory = (
                    edition_inventory.resolve_folder_as_of(view, cutoff, preferred_edition=early["edition_id"])
                    or (view / "equity/state/edition_inventory" / early["edition_id"])
                )
                pointer = inventory / "latest.json"
                early_digest, _ = edition_inventory.select_as_of(inventory, cutoff)
                (inventory / edition_inventory.AVAILABILITY).unlink(missing_ok=True)
                late = json.loads((inventory / (early_digest + ".json")).read_bytes())
                captured = datetime.fromisoformat(early["captured_at"])
                late_at = min(cutoff + timedelta(minutes=25), cutoff + (captured - cutoff) / 2)
                self.assertLess(cutoff, late_at)
                self.assertLess(late_at, captured)
                late["captured_at"] = late_at.isoformat()
                late["rows"][0]["name"] = "晚到测试版本"
                new_raw = freeze.encoded(late)
                late_digest = sha256(new_raw).hexdigest()
                (inventory / (late_digest + ".json")).write_bytes(new_raw)
                pointer.write_bytes(freeze.encoded({"sha256": late_digest}))
                expected = evaluate_global_satellites_panoramic(view, include_backtest=True)

                saved = json.loads(global_satellite_replay.capture(view, private).read_bytes())
                expected_paths = {str((inventory / (digest + ".json")).relative_to(view))
                                  for digest in (early_digest, late_digest)}
                self.assertTrue(expected_paths.issubset(saved["sources"]))
                observed = global_satellite_replay.replay(private, saved["captured_at"])
                observed.pop("replay_evidence")
                self.assertEqual(observed, expected)
                self.assertEqual(pointer.read_bytes(), freeze.encoded({"sha256": late_digest}))
                at_first_capture = global_satellite_replay.replay(private, early["captured_at"])
                first_evidence = at_first_capture.pop("replay_evidence")
                self.assertEqual(first_evidence["source_sha256"], early["sources"])
                self.assertEqual(at_first_capture, expected)

    def test_indexed_archive_never_reads_a_damaged_later_pointer_or_packet(self):
        with TemporaryDirectory(prefix="gir-satellite-index-") as folder:
            private = Path(folder) / "private"
            early = json.loads(global_satellite_replay.capture(ROOT, private).read_bytes())
            with panoramic_archive.frozen_view(
                private, early["captured_at"], global_satellite_replay.VERSIONS, "非美卫星",
                global_satellite_replay._objects,
            ) as (view, _):
                cutoff = datetime.fromisoformat(early["as_of_cst"])
                inventory = (
                    edition_inventory.resolve_folder_as_of(view, cutoff, preferred_edition=early["edition_id"])
                    or (view / edition_inventory.DIR / early["edition_id"])
                )
                digest, current = edition_inventory.select_as_of(inventory, cutoff)
                future = "a" * 64
                (inventory / "latest.json").write_bytes(b"bad pointer")
                (inventory / (future + ".json")).write_bytes(b"bad later object")
                index = {"version": 1, "receipts": {
                    digest: current["captured_at"], future: (cutoff + timedelta(minutes=25)).isoformat(),
                }}
                (inventory / edition_inventory.AVAILABILITY).write_bytes(freeze.encoded(index))
                second = json.loads(global_satellite_replay.capture(view, private).read_bytes())
                checked = {Path(p).name for p in second["sources"] if "/edition_inventory/" in p}
                self.assertEqual(checked, {edition_inventory.AVAILABILITY, digest + ".json"})
                report = global_satellite_replay.replay(private, second["captured_at"])
                report.pop("replay_evidence")
                self.assertEqual(report, evaluate_global_satellites_panoramic(view, include_live_fetch=False))


if __name__ == "__main__":
    unittest.main()

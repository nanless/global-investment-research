"""Unit tests for Phase P1-3 parallel DAG runner, data bundle, and monitor upgrades."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from scripts import edition_data_bundle, edition_research, realtime_monitor as rm

CST = ZoneInfo("Asia/Shanghai")


class P1PipelineAndMonitorTests(unittest.TestCase):
    def test_edition_research_dag_waves_are_exact_mece_partition(self) -> None:
        for phase, steps in edition_research.PHASES.items():
            waves = edition_research.PHASE_DAG_WAVES[phase]
            flattened = [s for w in waves for s in w]
            self.assertEqual(len(flattened), len(set(flattened)), f"Duplicate step in {phase} waves")
            self.assertEqual(set(flattened), set(steps), f"Wave mismatch for {phase}")

        # Verify concurrent batch mode executes all waves in dependency order
        executed: list[str] = []
        done: set[str] = set()

        def fake_read(_root, _ed, step):
            return {"attempts": [{"status": "ok"}]} if step in done else None

        def fake_exec(_root, _ed, step, retry=False, deadline=None):
            executed.append(step)
            done.add(step)
            return 0

        with mock.patch.object(edition_research, "read_record", side_effect=fake_read), \
             mock.patch.object(edition_research, "execute", side_effect=fake_exec):
            rc = edition_research.run("edition", "2026-12-01_0730", batch=True, max_workers=4)
        self.assertEqual(rc, 0)
        self.assertEqual(set(executed), set(edition_research.steps_for("2026-12-01_0730", "edition")))
        # Verify concurrent batch mode executes all waves in strict producer -> consumer order
        self.assertLess(executed.index("edition-markets"), executed.index("market-study"))
        self.assertLess(executed.index("market-study"), executed.index("sector-challenger"))
        self.assertLess(executed.index("cross-market"), executed.index("forecast-study"))
        self.assertLess(executed.index("sector-challenger"), executed.index("freeze"))
        self.assertIn("market-challenger", edition_research.PHASES["close"])

    def test_edition_data_bundle_offline_ssot_parity(self) -> None:
        bundle = edition_data_bundle.build_bundle(include_live_providers=False)
        self.assertTrue(bundle["parity_checks"]["edition_id_sync"])
        self.assertTrue(bundle["parity_checks"]["gold_lock_sync"])
        self.assertEqual(bundle["inventory_counts"]["channels"], 12)
        self.assertGreaterEqual(bundle["inventory_counts"]["etfs"], 181)
        self.assertEqual(bundle["inventory_counts"]["stocks"], 231)

    def test_monitor_bilingual_clustering_intraday_scale_and_3d_usdjpy_breaker(self) -> None:
        # Bilingual EN/ZH Fed rate-cut headlines cluster together via semantic entity + num tokens
        zh = rm._title_shingles("美联储宣布降息25个基点")
        en = rm._title_shingles("Federal Reserve cuts rates by 25 bps")
        self.assertGreaterEqual(rm._jaccard(zh, en), 0.5)

        # Intraday elapsed-session scaling amplifies early-morning shock z-score vs full-day
        tick = rm.QuoteTick(
            symbol="sh000001", name="上证指数", last=3400.0, prev_close=3350.0,
            change_pct=1.50, change_bp=None, is_yield=False, source="sina", timestamp="2026-12-01 09:50:00",
        )
        vols = {"sh000001": 1.0}
        z_full = rm._compute_anchor_z("sh000001", tick, vols)
        z_early = rm._compute_anchor_z("sh000001", tick, vols, now_cst=datetime(2026, 12, 1, 9, 50, tzinfo=CST))
        self.assertAlmostEqual(z_full, 1.50, places=2)
        self.assertAlmostEqual(z_early, 3.00, places=2)

        # Short-window (5m) shock scaling prevents 4x+ underestimation vs full-day sigma
        shock_5m = rm.QuoteTick(
            symbol="sh000001", name="上证指数", last=3375.0, prev_close=3350.0,
            change_pct=0.75, change_bp=None, is_yield=False, source="sina", timestamp="2026-12-01 11:00:00",
        )
        z_5m_full = rm._compute_anchor_z("sh000001", shock_5m, vols)
        z_5m_scaled = rm._compute_anchor_z(
            "sh000001", shock_5m, vols, now_cst=datetime(2026, 12, 1, 11, 0, tzinfo=CST), window_sec=300.0
        )
        self.assertAlmostEqual(z_5m_full, 0.75, places=2)
        self.assertGreaterEqual(z_5m_scaled / z_5m_full, 4.0)
        self.assertGreaterEqual(z_5m_scaled, 3.0)

        # 3-day cumulative USD/JPY drop <= -3.0% triggers carry-unwind breaker even if 1d drop is only -1.2%
        usdjpy_tick = rm.QuoteTick(
            symbol="fx_susdjpy", name="USD/JPY", last=145.0, prev_close=146.8,
            change_pct=-1.23, change_bp=None, is_yield=False, source="sina", timestamp="2026-12-01 10:30:00",
        )
        now_cst = datetime(2026, 12, 1, 10, 30, tzinfo=CST)
        sigs_no_ref = rm.detect_market_first_anomalies({"fx_susdjpy": usdjpy_tick}, {"fx_susdjpy": 0.7}, now_cst=now_cst)
        self.assertFalse(any("usdjpy_carry_breaker" in s.cluster_key for s in sigs_no_ref))

        sigs_3d = rm.detect_market_first_anomalies(
            {"fx_susdjpy": usdjpy_tick}, {"fx_susdjpy": 0.7}, now_cst=now_cst, usdjpy_3d_ref=150.0
        )
        self.assertTrue(any("usdjpy_carry_breaker" in s.cluster_key for s in sigs_3d))

    def test_r2_csrc_unknown_json_envelope_triggers_feed_health_backoff_without_overflow(self) -> None:
        now_ts = datetime(2026, 12, 1, 10, 0, tzinfo=CST).timestamp()
        with tempfile.TemporaryDirectory() as td:
            store = rm.MonitorStateStore(db_path=Path(td) / "mon.sqlite3")
            try:
                with mock.patch.object(rm, "_http_get_bytes", return_value=b'{"waf": "blocked", "detail": "captcha"}'):
                    items, errors = rm.poll_all_feeds(
                        sources_filter={"csrc_json"},
                        now_ts=now_ts,
                        state_store=store,
                        persist_health=True,
                    )
                self.assertEqual(items, [])
                self.assertIn("csrc_json", errors)
                health = store.get_feed_health("csrc_json")
                self.assertIsNotNone(health)
                self.assertEqual(health["consecutive_failures"], 1)
                self.assertGreater(health["backoff_until"], now_ts)
                self.assertTrue(store.is_feed_in_backoff("csrc_json", now_ts + 10))

                # Extreme consecutive failures (>= 1016) must never raise OverflowError
                with store._conn:
                    store._conn.execute(
                        "UPDATE feed_health SET consecutive_failures = 1500 WHERE source_id = 'csrc_json'"
                    )
                capped = store.record_feed_health("csrc_json", ok=False, now_ts=now_ts + 5000, error="waf")
                self.assertEqual(capped["consecutive_failures"], 1501)
                self.assertAlmostEqual(
                    capped["backoff_until"],
                    now_ts + 5000 + rm._FRAGILE_CMS_BACKOFF_MAX_SEC,
                    places=2,
                )
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

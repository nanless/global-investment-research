import contextlib
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import edition_research as research, install_sidecars as sidecars
from scripts import realtime_monitor as monitor, wechat_notify as notify
from tests.test_realtime_monitor import _signal


class RuntimeHandoffTests(unittest.TestCase):
    def test_all_slots_render_from_shared_workflow(self):
        self.assertEqual(set(sidecars.SLOTS.values()), {"0730", "1800"})
        self.assertIn("daily-global-investment-research-midday", sidecars.RETIRED_IDS)
        for task, slot in sidecars.SLOTS.items():
            _, rendered = sidecars.render_template(sidecars.TEMPLATE_DIR / (task + sidecars.TEMPLATE_SUFFIX),
                                                  sidecars.REPO_ROOT, sys.executable)
            prompt = rendered["args"][5]
            self.assertFalse(any(token in prompt for token in sidecars.PLACEHOLDER_TOKENS))
            self.assertEqual(
                len(rendered["agent_permissions"]["access_grants"]),
                sidecars.PERMISSION_GRANT_COUNT,
            )
            sequence = sidecars.render_runbook(prompt)
            self.assertIn("begin --scheduled " + slot, sequence)
            self.assertLess(sequence.index("--refresh-research close"), sequence.index("review-candidate"))
            self.assertLess(sequence.index("review-candidate"), sequence.index("--append-gold-rsi"))

    def test_running_process_times_out_and_queue_resumes_once(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            ed = "2026-12-02_1800"
            market = root / research.MARKET
            market.parent.mkdir(parents=True)
            market.write_text(json.dumps({"edition_id": ed}))
            scripts = root / "scripts"
            scripts.mkdir()
            (scripts / "ok.py").write_text("")
            (scripts / "slow.py").write_text("import time\ntime.sleep(3)")
            steps = ["companies", "markets", "industries"]
            commands = {key: ["slow.py" if key == "markets" else "ok.py"] for key in steps}
            now = datetime.now(research.CST)
            def save(_, writes):
                for path, data in writes:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            for key, value in {"state_write_lock": lambda *_: contextlib.nullcontext(),
                               "install_locked": save, "window": lambda _: (now - timedelta(days=1), now + timedelta(days=1)),
                               "commands": lambda *a, **k: commands, "steps_for": lambda *a: steps,
                               "waves_for": lambda *a: [[s] for s in steps]}.items():
                stack.enter_context(patch.object(research, key, value))
            start = time.monotonic()
            self.assertEqual(research.run("collect", ed, root, max_workers=1, time_budget_s=0.5), 75)
            self.assertLess(time.monotonic() - start, 2.5)
            self.assertTrue(research.needs_resume(research.read_record(root, ed, "markets")))
            self.assertIsNone(research.read_record(root, ed, "industries"))
            (scripts / "slow.py").write_text("")
            self.assertEqual(research.run("collect", ed, root, max_workers=1), 0)
            self.assertEqual([len(research.read_record(root, ed, s)["attempts"]) for s in steps], [1, 2, 1])

    def test_live_worker_holds_lock_after_controller_termination(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            state = root / research.MARKET
            state.parent.mkdir(parents=True)
            state.write_text("{}")
            (root / "scripts").mkdir()
            (root / "scripts" / "probe.py").write_text(
                "from pathlib import Path\nimport time\nPath('ready').touch()\n"
                "for _ in range(1000):\n if Path('finish').exists(): break\n time.sleep(.01)\n"
                "Path('completed').touch()\n")
            program = """from scripts import edition_research as r
from pathlib import Path
from datetime import datetime,timedelta
import sys
r.commands=lambda *a,**kw:{'markets':['probe.py']}
r.window=lambda _: (datetime.now(r.CST)-timedelta(minutes=1),datetime.now(r.CST)+timedelta(minutes=1))
r.execute(Path(sys.argv[1]),'2026-12-02_1800','markets')"""
            def await_file(path):
                for _ in range(500):
                    if path.exists():
                        return
                    time.sleep(.01)
                self.fail(f"Timed out waiting for {path.name}")
            with subprocess.Popen([sys.executable, "-B", "-c", program, temp], cwd=research.ROOT) as controller:
                try:
                    await_file(root / "ready")
                    controller.kill()
                    controller.wait(timeout=5)
                    with self.assertRaisesRegex(RuntimeError, "已有采集进程"), research.step_lock(root, "markets"):
                        pass
                finally:
                    (root / "finish").touch()
                    await_file(root / "completed")
            for _ in range(500):
                try:
                    with research.step_lock(root, "markets"):
                        return
                except RuntimeError:
                    time.sleep(.01)
            self.fail("Worker exit did not release the step lock")

    def test_deterministic_error_is_not_reported_as_budget_pause(self):
        with patch.object(research, "read_record", return_value=None), \
             patch.object(research, "execute", side_effect=ValueError("outside edition window")), \
             patch.object(research, "waves_for", return_value=[["markets"]]), \
             patch.object(research, "steps_for", return_value=["markets"]):
            self.assertEqual(research.run("collect", "2026-12-02_1800"), 1)

    def test_escalation_version_is_stable_over_retry_and_passes_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = notify.NotifyConfig(dedupe_path=root / "dedupe.json", outbox_path=root / "outbox",
                                      quiet_enabled=False)
            now = datetime(2026, 12, 2, 11, 0, tzinfo=monitor.CST)
            notifier = notify.Notifier(cfg, now_fn=lambda: now)
            store = monitor.MonitorStateStore(root / "state", read_only=True)
            self.addCleanup(store.close)
            base = _signal(is_official=False, severity="P1")
            store.record_signal(base, "dispatched", now)
            notifier._check_and_update_dedupe("wecom_webhook", base.cluster_key, "P1", commit=True)
            def upgrade():
                up = _signal(is_official=True, severity="P0")
                self.assertEqual(store.evaluate_dispatch(up, now + timedelta(minutes=2)), (True, "dispatched"))
                return f"{up.cluster_key}:{up.delivery_version}"
            first = upgrade()
            self.assertEqual(first, upgrade())
            msg = notify.AlertMessage("测试", "测试", severity="P0", dedupe_key=first)
            with patch.object(notifier, "_http_post_json", return_value=(200, {"errcode": 0})) as transmission:
                route = {"key": "fixture"}
                self.assertEqual(notifier._deliver_one("wecom_webhook", route, msg, now).status, "sent")
                self.assertEqual(notifier._deliver_one("wecom_webhook", route, msg, now).status, "suppressed_dedupe")
                self.assertEqual(transmission.call_count, 1)

    def test_fx_baseline_tracks_actual_quote_date_with_or_without_today_bar(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "core.json"
            quote = monitor.QuoteTick(symbol="fx_susdjpy", name="USD/JPY", last=161.0, prev_close=160.8,
                                      change_pct=0.12, timestamp="2026-12-02 14:17:00", source="sina")
            days = ["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"]
            bars = [[d, 1, 1, 1, 150.0 + i] for i, d in enumerate(days)]
            for selected, expected in ((bars, (days[0], 150.0)), (bars[:-1], (days[0], 150.0)),
                                       (bars[1:], None)):
                path.write_text(json.dumps({"series": {"fx_USDJPY": {"bars": selected}}}))
                self.assertEqual(monitor._load_usdjpy_3d_ref(path, quote), expected)
            self.assertIsNone(monitor._load_usdjpy_3d_ref(path, None))

    def test_chunk_ack_survives_two_retries(self):
        with tempfile.TemporaryDirectory() as temp:
            dir_ = Path(temp)
            cfg = notify.NotifyConfig(dedupe_path=dir_ / "dedupe.json", quiet_enabled=False)
            now = datetime(2026, 12, 2, 11, 0, tzinfo=monitor.CST)
            msg = notify.AlertMessage("test", "long test", dedupe_key="stable")
            seen = []
            attempts = iter([True, False, False, True, True])
            def transmit(url, payload):
                seen.append(payload["n"])
                if not next(attempts):
                    raise notify._HttpResult("fixture", retryable=False)
                return 200, {"errcode": 0}
            for i, expected in enumerate(("failed", "failed", "sent")):
                n = notify.Notifier(cfg, now_fn=lambda: now, sleep_fn=lambda _: None)
                with patch.object(n, "_build_chunks_and_payloads", return_value=[("dummy", {"n": k}) for k in (1,2,3)]), \
                     patch.object(n, "_http_post_json", side_effect=transmit):
                    result = n._deliver_one("wecom_webhook", {}, msg, now + timedelta(minutes=i))
                    self.assertEqual(result.status, expected)
            self.assertEqual(seen, [1, 2, 2, 2, 3])

"""Regression checks for scheduled collection, dated claims and immutable public evidence."""

from datetime import datetime, timezone
import json
from pathlib import Path
import ssl
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request

from scripts import edition_public_claims as public, edition_research as runs, install_sidecars, research_http


EDITION = "2026-11-30_1800"


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


class EditionResearchTests(unittest.TestCase):
    def test_scheduled_actions_cover_each_task_and_use_local_market_sessions(self):
        start, end = runs.window(EDITION)
        reg = runs.commands(EDITION, start, {})
        self.assertEqual(set(reg), set(runs.LABELS))
        self.assertEqual(len(set(sum(runs.PHASES.values(), ()))), len(runs.LABELS))
        self.assertEqual((end - start).total_seconds(), 6 * 3600 + 300)
        self.assertEqual(reg["valuations"][2:], ["--a-share", "2026-11-30", "--hk-stock", "2026-11-30",
                                                  "--us-stock", "2026-11-27"])
        self.assertEqual(reg["preopen-register"], ["equity_forward_trial.py", "register", "--eligible-only", "--allow-legacy-v1-write"])
        self.assertEqual(reg["equity-register"], ["equity_forward_trial.py", "register", "--eligible-only", "--allow-legacy-v1-write"])
        self.assertEqual(reg["capture-inputs"], ["freeze_research_inputs.py", "--capture", "--edition", EDITION])
        noon = datetime.fromisoformat("2026-11-30T11:30:00+08:00")
        self.assertEqual(runs.commands(EDITION, noon, {})["industries"][-1], "2026-11-27")
        with self.assertRaises(ValueError):
            runs.window("../2026-11-30_1800")

    def test_review_candidate_refuses_new_editions_before_the_research_freeze(self):
        review = runs.edition_run.review_evidence
        with self.assertRaisesRegex(ValueError, "冻结"):
            review.snapshot(EDITION, lambda _: json.dumps({"edition_id": EDITION}).encode(), [])
        earlier = "2026-11-30_1130"
        with self.assertRaisesRegex(ValueError, "gold|Gold"):
            review.snapshot(earlier, lambda _: json.dumps({"edition_id": earlier}).encode(), [])

    def test_record_rejects_wrong_slot_and_false_success_and_allows_disclosed_network_gap(self):
        def item(step):
            return {"edition_id": EDITION, "step": step, "attempts": [{"status": "ok", "returncode": 0,
                    "started_at": "2026-11-30T18:00:00+08:00", "finished_at": "2026-11-30T18:01:00+08:00",
                    "output_sha256": "a"*64}]}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = item("filings")
            path = runs.receipt_path(root, EDITION, "filings")
            doc["attempts"][0]["started_at"] = "2026-11-30T11:30:00+08:00"
            save(path, doc)
            self.assertEqual(runs.read_record(root, EDITION, "filings")["step"], "filings")
            doc["attempts"][0]["started_at"] = "2026-11-30T18:02:00+08:00"
            save(path, doc)
            with self.assertRaisesRegex(ValueError, "时间"):
                runs.read_record(root, EDITION, "filings")
            state = {"edition_id": EDITION, "data_caveats": []}
            for key in runs.LABELS:
                save(runs.receipt_path(root, EDITION, key), item(key))
            doc = item("filings")
            doc["attempts"][0].update(status="failed", returncode=1)
            save(path, doc)
            with self.assertRaisesRegex(ValueError, "filings"):
                runs.check_attempts(root, EDITION, state=state)
            state["data_caveats"].append({"id": "research-filings", "item": "公司公告索引待补", "next_review": "2026-12-01_0730"})
            self.assertTrue(runs.check_attempts(root, EDITION, state=state))
            local = item("freeze")
            local["attempts"][0].update(status="failed", returncode=0)
            save(runs.receipt_path(root, EDITION, "freeze"), local)
            with self.assertRaisesRegex(ValueError, "状态"):
                runs.read_record(root, EDITION, "freeze")

    def test_macos_only_retries_with_the_verified_system_client_and_original_headers(self):
        err = URLError(ssl.SSLCertVerificationError("certificate chain unavailable"))
        req = Request("https://www.example.org/x", headers={"Referer": "https://www.example.org/"})
        output = subprocess.CompletedProcess([], 0, b"public", b"")
        with patch.object(research_http, "urlopen", side_effect=err), patch.object(research_http.sys, "platform", "darwin"), \
             patch.object(research_http.subprocess, "run", return_value=output) as run:
            self.assertEqual(research_http.read(req, 5), b"public")
            cmd = run.call_args.args[0]
            self.assertIn("Referer: https://www.example.org/", cmd)
            self.assertNotIn("-k", cmd)
            self.assertIn("--proto-redir", cmd)
        with patch.object(research_http, "urlopen", side_effect=err), patch.object(research_http.sys, "platform", "linux"), \
             patch.object(research_http.subprocess, "run") as run:
            with self.assertRaises(URLError):
                research_http.read(req, 5)
            run.assert_not_called()

    def test_seal_binds_exact_draft_and_checks_real_deployment_commit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, "init", "-q")
            git(root, "config", "user.name", "Test")
            git(root, "config", "user.email", "test@example.org")
            gold = root / "gold/daily/2026-11-30_1800_晚报_黄金深度研报.md"
            gold.parent.mkdir(parents=True)
            prose = "## 关键结论与失效条件\n\n" + "\n".join(
                "- **" + label + "**：同一指数收盘高于起点才成立。" for label in public.research_depth.DEPTH_LABELS) + "\n"
            gold.write_text(prose)
            markets = {}
            for market in public.review_evidence.MARKETS:
                rel = Path("daily") / f"{EDITION}_{market}.md"
                path = root / "equity" / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(prose)
                markets[market] = {"latest_daily": rel.as_posix()}
            save(root / runs.MARKET, {"edition_id": EDITION, "as_of_cst": "2026-11-30T18:30:00+08:00", "markets": markets})
            bundle = public.seal(root, EDITION)
            self.assertEqual(set(bundle["tracks"]), {"a_share", "hk_stock", "us_stock", "gold"})
            self.assertEqual(public.seal(root, EDITION), bundle)
            git(root, "add", ".")
            git(root, "commit", "-qm", "draft source")
            head = git(root, "rev-parse", "HEAD")
            evidence = {"commit": head, "public_at": datetime.now(timezone.utc).isoformat(), "proof": "https://example.org/proof"}
            with patch.object(public, "deployments", return_value=[{**evidence, "commit":"a"*40}, evidence]):
                checked = public.reconcile(root, "2026-12-01_0730")
                self.assertEqual(len(checked), 1)
                self.assertEqual(checked[0]["commit"], head)
                self.assertEqual(checked[0]["rules_evidenced_before_window"], 0)
                self.assertEqual(public.reconcile(root, "2026-12-01_0730"), [])

    def test_prompt_sync_rejects_command_not_granted_to_installed_task(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "automations/sidecars/t.template.json"
            template.parent.mkdir(parents=True)
            (template.parent.parent / "unified-edition.prompt.md").write_text("__RUN_SLOT__ `/python /not-approved.py`")
            task = next(iter(install_sidecars.SLOTS))
            dest = root / "local" / task / "sidecar.json"
            save(dest, {"args": ["cron","agentapi","new-conversation","--model=local","--","old"],
                        "agent_permissions":{"access_grants":["command(/python approved.py)"]}})
            before = dest.read_bytes()
            with self.assertRaisesRegex(ValueError, "unlisted"):
                install_sidecars.sync_existing_prompts([(task,template)], root, "/python", root/"local", check=False)
            self.assertEqual(before, dest.read_bytes())

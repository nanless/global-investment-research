"""Prospective judgments must be public, timely and bound to the precise manuscript."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import public_rule_audit as audit


class PublicRuleAuditTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.edition = "2026-12-15_1800"
        self.quote = "次日收盘位于 98 至 102 点。"
        self.declaration = dict(
            id="range.01", version=1, session_date="2026-12-16", target="示例指数",
            label="收盘区间", source_quote=self.quote, scenario_weight=None,
            window_start="2026-12-16T09:30:00+08:00", expires_at="2026-12-16T15:30:00+08:00",
            rule=dict(type="range", series="idx_demo", low=98, high=102, prior_close=99,
                      prior_date="2026-12-15", prior_source_url="https://example.org/prior"),
        )
        self.text = self.quote + "\n<!-- PUBLIC_FORECAST " + json.dumps(self.declaration) + " -->"
        self.track = dict(path="equity/daily/test.md", sha256=sha256(self.text.encode()).hexdigest(),
                          rules=[self.declaration])
        self.raw = audit.claims.encode(dict(edition_id=self.edition, sealed_at="2026-12-15T19:35:00+08:00",
                                            as_of_cst="2026-12-15T19:10:00+08:00", tracks={"a_share": self.track}))
        self.folder = audit.claims.FOLDER / self.edition
        (self.root / self.folder).mkdir(parents=True)
        (self.root / self.folder / "manuscripts.json").write_bytes(self.raw)
        self.receipt = dict(edition_id=self.edition, commit="a" * 40, public_at="2026-12-15T20:00:00+08:00",
                            proof=audit.claims.API + "/deployments/1/statuses/2",
                            checked_at="2026-12-15T20:30:00+08:00", manuscripts_sha256=sha256(self.raw).hexdigest())
        self.save_receipt()
        self.blobs = {
            (self.folder / "manuscripts.json").as_posix(): self.raw,
            self.track["path"]: self.text.encode(),
            "equity/state/market_state.json": audit.claims.encode(
                dict(edition_id=self.edition, as_of_cst="2026-12-15T19:10:00+08:00")),
            audit.ENGINE: b"test engine",
        }
        registered = self.receipt["checked_at"]
        event = audit.claims.event(
            "a_share", self.declaration, self.receipt["public_at"], registered, self.receipt["proof"],
            f"{audit.claims.WEB}/blob/{self.receipt['commit']}/{self.track['path']}#L1",
        )
        self.forecast = dict(event, registered_at=registered)
        self.observation = dict(kind="observation", version=1, id="idx_demo.2026-12-16",
                                series="idx_demo", session_date="2026-12-16", unit="点", value=101,
                                source_url="https://example.org/close", observed_at="2026-12-16T15:00:00+08:00",
                                available_at="2026-12-16T15:05:00+08:00", registered_at="2026-12-16T15:06:00+08:00")

    def save_receipt(self):
        (self.root / self.folder / "deployment.json").write_bytes(audit.claims.encode(self.receipt))

    def run_audit(self, at="2026-12-16T20:00:00+08:00"):
        ledger = (self.root / audit.forecasts.LEDGER)
        ledger.write_bytes(b"".join(audit.forecasts.encoded(r) + b"\n" for r in (self.forecast, self.observation)))
        with patch.object(audit, "_blob", side_effect=lambda root, commit, path: self.blobs[str(path)]):
            return audit.audit(self.root, at, self.edition)

    def test_matured_judgment_uses_production_scoring_without_performance(self):
        result = self.run_audit()
        self.assertEqual(result["prospective_rules"], 1)
        issue = result["editions"][0]
        self.assertEqual(issue["publication"], "verified_commit")
        self.assertEqual(issue["next_regular_open_only"]["a_share"], "2026-12-16T09:30:00+08:00")
        self.assertIsNone(issue["model_archive"])
        self.assertEqual(issue["rules"][0]["status"], "covered")
        self.assertIsNone(result["execution"]["net_performance"])
        self.assertEqual(result["execution"]["eligible_trades"], 0)

    def test_future_receipts_facts_and_late_data_are_not_backfilled(self):
        self.assertEqual(self.run_audit("2026-12-15T20:01:00+08:00")["publication_counts"], {"receipt_unverified":1})
        self.assertEqual(self.run_audit("2026-12-16T14:00:00+08:00")["rule_statuses"], {"pending":1})
        self.observation["registered_at"] = "2026-12-16T15:30:01+08:00"
        self.assertEqual(self.run_audit()["rule_statuses"], {"awaiting_data":1})

    def test_equal_start_and_edited_original_cannot_count(self):
        self.receipt.update(public_at=self.declaration["window_start"], checked_at="2026-12-16T09:40:00+08:00")
        self.save_receipt()
        self.assertEqual(self.run_audit()["rule_statuses"], {"published_after_start":1})
        self.blobs[self.track["path"]] += b"!"
        self.assertEqual(self.run_audit()["publication_counts"], {"evidence_conflict":1})

    def test_changed_registration_and_late_registration(self):
        self.forecast["label"] = "修改后的目标"
        self.assertEqual(self.run_audit()["rule_statuses"], {"registration_conflict":1})
        self.forecast.update(label=self.declaration["label"], registered_at=self.declaration["window_start"],
                             entry_mode="archived")
        self.assertEqual(self.run_audit()["rule_statuses"], {"late_registration":1})

    def test_duplicate_rule_cannot_inflate_the_prospective_sample(self):
        self.text += "\n<!-- PUBLIC_FORECAST " + json.dumps(self.declaration) + " -->"
        self.track["sha256"] = sha256(self.text.encode()).hexdigest()
        self.track["rules"].append(self.declaration)
        self.blobs[self.track["path"]] = self.text.encode()
        seal = json.loads(self.raw)
        seal["tracks"]["a_share"] = self.track
        raw = audit.claims.encode(seal)
        self.blobs[(self.folder / "manuscripts.json").as_posix()] = raw
        (self.root / self.folder / "manuscripts.json").write_bytes(raw)
        self.receipt["manuscripts_sha256"] = sha256(raw).hexdigest()
        self.save_receipt()
        result = self.run_audit()
        self.assertEqual(result["prospective_rules"], 0)
        self.assertEqual(result["publication_counts"], {"evidence_conflict": 1})

    def test_next_regular_open_never_uses_publication_instant_itself(self):
        when = datetime.fromisoformat("2026-12-16T09:30:00+08:00")
        self.assertEqual(audit._next_open("a_share", when, {}), "2026-12-17T09:30:00+08:00")

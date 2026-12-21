"""Tests for scripts/gc_state_inputs.py conservative SHA-256 reachability GC."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from scripts import gc_state_inputs as gc


def _write_json(path: Path, payload: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def _write_cas(folder: Path, payload: object) -> tuple[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    digest = sha256(raw).hexdigest()
    target = folder / f"{digest}.json"
    target.write_bytes(raw)
    return digest, target


class GCStateInputsTests(unittest.TestCase):
    def test_transitive_reachability_and_pure_cas_orphan_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Child CAS file referenced only by parent CAS file (transitive!)
            child_sha, child_path = _write_cas(
                root / "equity/state/stock_challenger_inputs", {"kind": "child"}
            )
            parent_sha, parent_path = _write_cas(
                root / "equity/state/stock_accuracy_inputs",
                {"kind": "parent", "dep": child_sha},
            )
            # Pure unreferenced orphan
            _, orphan_path = _write_cas(
                root / "equity/state/stock_accuracy_inputs", {"kind": "orphan"}
            )
            # Live root referencing only parent_sha
            _write_json(
                root / "equity/state/stock_accuracy.json",
                {"input_sha256": parent_sha},
            )

            plan = gc.build_gc_plan(root)
            self.assertEqual([o.path for o in plan.orphans], [orphan_path.resolve()])
            self.assertTrue(orphan_path.exists())

            applied = gc.apply_gc_plan(root)
            self.assertEqual(len(applied.orphans), 1)
            self.assertFalse(orphan_path.exists())
            self.assertTrue(parent_path.exists())
            self.assertTrue(child_path.exists())

    def test_chronological_store_protects_post_trial_observations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Pre-trial unreferenced snapshot -> safe to prune
            _, old_snap = _write_cas(
                root / "equity/state/non_equity_commodities",
                {"captured_at": "2026-11-30T12:00:00+00:00", "rows": []},
            )
            # Trial-referenced origin snapshot -> protected via root ref
            origin_sha, origin_snap = _write_cas(
                root / "equity/state/non_equity_commodities",
                {"captured_at": "2026-11-30T12:58:00+00:00", "rows": []},
            )
            # Post-trial unreferenced observation -> MUST be protected for settlement
            _, post_snap = _write_cas(
                root / "equity/state/non_equity_commodities",
                {"captured_at": "2026-11-30T13:15:00+00:00", "rows": []},
            )
            _write_json(
                root / "equity/state/non_equity_commodities/trials/t1.json",
                {
                    "issued_at": "2026-11-30T13:00:00+00:00",
                    "source_sha256": origin_sha,
                },
            )

            plan = gc.build_gc_plan(root)
            self.assertEqual([o.path for o in plan.orphans], [old_snap.resolve()])
            self.assertEqual(plan.protected_chronological, 1)

            gc.apply_gc_plan(root)
            self.assertFalse(old_snap.exists())
            self.assertTrue(origin_snap.exists())
            self.assertTrue(post_snap.exists())

    def test_gzipped_stock_accuracy_inputs_reachability_and_orphan_detection(self) -> None:
        from scripts.gir_core import cas

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sai = root / "equity/state/stock_accuracy_inputs"
            sci = root / "equity/state/stock_challenger_inputs"
            sai.mkdir(parents=True)
            sci.mkdir(parents=True)

            child_sha, child_path, child_gz = cas.write_cas_json(sci, {"kind": "child-gz"}, compress=True)
            child_path.write_bytes(child_gz)

            parent_sha, parent_path, parent_gz = cas.write_cas_json(
                sai, {"kind": "parent-gz", "dep": child_sha}, compress=True
            )
            parent_path.write_bytes(parent_gz)

            _, orphan_path, orphan_gz = cas.write_cas_json(sai, {"kind": "orphan-gz"}, compress=True)
            orphan_path.write_bytes(orphan_gz)

            _write_json(root / "equity/state/stock_accuracy.json", {"inputs_sha256": parent_sha})

            plan = gc.build_gc_plan(root)
            self.assertEqual([o.path for o in plan.orphans], [orphan_path.resolve()])

            applied = gc.apply_gc_plan(root)
            self.assertEqual(len(applied.orphans), 1)
            self.assertFalse(orphan_path.exists())
            self.assertTrue(parent_path.exists())
            self.assertTrue(child_path.exists())


if __name__ == "__main__":
    unittest.main()

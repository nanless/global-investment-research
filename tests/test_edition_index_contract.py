import json
import unittest
from copy import deepcopy
from pathlib import Path

from scripts import edition_index_contract as contract


class EditionIndexContractTests(unittest.TestCase):
    def test_current_edition_mutation_and_new_explicit_basis(self):
        root = Path(__file__).resolve().parents[1] / "equity/state"
        state = json.loads((root / "market_state.json").read_bytes())
        core = json.loads((root / "klines/core.json").read_bytes())
        self.assertEqual(contract.comparison_errors(state, core), [])
        row = next(row for row in state["markets"]["a_share"]["index_matrix"] if row["change_pct"])
        row["change_pct"] *= 10
        self.assertTrue(contract.comparison_errors(state, core))

    def test_visible_percentage_matches_the_specific_tile(self):
        from scripts.build_site import _render_idx_tile
        row = {"id":"idx_sh000001", "name":"上证指数", "short":"上证", "code":"000001", "value_disp":"100", "change_pct":.4}
        deck = dict(a_share=[row], hk_stock=[], us_stock=[])
        tile = _render_idx_tile(row, "a_share")
        self.assertEqual(contract.published_move_errors(tile, deck), [])
        self.assertTrue(contract.published_move_errors(tile.replace("+0.40%", "+4.00%"), deck))

    def test_dated_pair_source_separation_and_unknown_move(self):
        edition = "2027-01-04_1130"
        row = {"id": "idx_test", "observation_date": "2027-01-04", "previous_observation_date": "2026-12-31",
               "comparison_basis": "previous_close", "previous_source_url": "https://example.org/prices",
               "previous_value": 100., "value": 110., "change_pct": 10.}
        state = dict(edition_id=edition, markets={"a_share": {"index_matrix":[row]}})
        old = {"edition_id":"2026-12-31_1800", "series":{"idx_test":{"bars":[["2026-12-31",0,0,0,90],["2027-01-04",0,0,0,110]]}}}
        self.assertEqual(contract.comparison_errors(state, old), [])
        current = dict(old, edition_id=edition)
        self.assertTrue(contract.comparison_errors(state, current))
        row.update(comparison_basis="provider_reference", comparison_note="报价方以前收调整价为基准")
        self.assertEqual(contract.comparison_errors(state, current), [])
        row["previous_observation_date"] = row["observation_date"]
        self.assertTrue(contract.comparison_errors(state, current))
        row["change_pct"] = None
        self.assertEqual(contract.comparison_errors(state, current), [])

    def test_headings_and_gold_canonical_order(self):
        state = {"as_of_cst":"2026-12-02T18:33:00+08:00"}
        raw = "## 三市场和黄金（截至2026-12-02 18:05北京时间）\n\n历史记录"
        self.assertIn("18:33", contract.synchronize_heading(raw, state))
        root = Path(__file__).resolve().parents[1]
        state = json.loads((root / "equity/state/market_state.json").read_bytes())
        current = contract.synchronize_heading((root / "equity/daily/INDEX.md").read_text(), state)
        stamp = contract.equity_index_heading(state).split("截至")[1].split("北京时间")[0]
        self.assertIn("| **" + stamp + "**", current)
        rows = [dict(id=key, rank=rank, tier_label=label) for rank,(key,label) in enumerate(contract.GOLD_LABELS.items(),1)]
        self.assertEqual(contract.gold_matrix_errors(rows, require_fields=True), [])
        self.assertTrue(contract.gold_matrix_errors(rows[::-1], require_fields=True))
        bad = deepcopy(rows)
        bad[1]["tier_label"] = "Tier 1"
        self.assertTrue(contract.gold_matrix_errors(bad, require_fields=True))
        for r in rows:
            del r["rank"]
        self.assertEqual(contract.gold_matrix_errors(rows, require_fields=False), [])
        self.assertTrue(contract.gold_matrix_errors(rows, require_fields=True))

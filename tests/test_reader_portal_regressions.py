import json
import re
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest

from scripts import accuracy_table_assets, build_site, pages_release
from scripts.site_builder.cross_border_tools import render_three_route_comparator


class ReaderPortalRegressionTests(unittest.TestCase):
    def test_fx_observation_is_shared_dated_and_at_or_before_cutoff(self):
        rates = {"usd_cny_night": 6.6, "usd_cny_1630": 6.7, "cfets_cny_fixing": 6.8,
                 "cfets_fixing_date": "2026-12-01", "usd_cny_1630_date": "2026-12-03"}
        state = {"as_of_cst": "2026-12-02T18:00:00+08:00", "cross_market_linkages": {"rates_fx_chain": rates}}
        value, observed = build_site._personal_fx_quote(state)
        self.assertEqual((value, observed), (6.8, "2026-12-01 CFETS 中间价"))
        self.assertIn('"usd_cny": 6.8', build_site._render_wallet_calculator({}, state))
        self.assertIn('data-usd-cny="6.8"', render_three_route_comparator(usd_cny=value, fx_observation=observed))
        state["as_of_cst"] = "2026-12-01T09:10:00+08:00"
        self.assertEqual(build_site._personal_fx_quote(state), (None, ""))
        del rates["cfets_fixing_date"]
        self.assertEqual(build_site._personal_fx_quote(state), (None, ""))
        self.assertIn('data-usd-cny=""', render_three_route_comparator())

    def test_noon_observations_keep_exchange_clock(self):
        for market, symbol, time, phase, label in (
            ("a_share", "idx_sh000001", "11:30", "午盘", "11:30 早盘收"),
            ("hk_stock", "idx_hkHSI", "12:00", "午盘", "12:00 早盘收"),
            ("hk_stock", "idx_hkHSI", "11:45", "盘中", "北京时间 2026-12-02 11:45:00"),
        ):
            row = {"id": symbol, "value": 100, "observation_date": "2026-12-02",
                   "as_of": f"2026-12-02 {time} {phase}", "quote_status": phase}
            state = {"as_of_cst": "2026-12-02T12:05:00+08:00", "markets": {market: {"index_matrix": [row]}}}
            rows = build_site._resolve_multi_index_groups({}, state)[market]
            self.assertEqual(next(r["quote_detail"] for r in rows if r["id"] == symbol), label)

    def test_deferred_table_preserves_every_row_and_versions_changed_evidence(self):
        rows = [("us_stock", [f"证券 {i}", "<details><summary>原件</summary>证据</details>"]) for i in range(40)]
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with accuracy_table_assets.publishing_to(directory):
                preview = accuracy_table_assets.render_table("audit", ["证券", "出处"], rows)
                first = next(directory.glob("*.json"))
                records = json.loads(first.read_text())
                self.assertEqual(len(records), len(rows))
                self.assertTrue(all("证据" in r[1] and r[0] == "us-stock" for r in records))
                self.assertIn(first.name, preview)
                self.assertEqual(preview.count('<tr data-market='), 25)
                revised = accuracy_table_assets.render_table("audit", ["证券", "出处"], rows[:-1])
                self.assertNotIn(first.name, revised)
            original = accuracy_table_assets.render_table("audit", ["证券", "出处"], rows)
            self.assertTrue(all(r[2] in original for r in records))


class AccuracyTablePartitionTests(unittest.TestCase):
    def test_search_index_and_row_pages_preserve_legacy_queries_and_original_row_order(self):
        rows = [("us_stock" if i % 2 else "hk_stock", [f"公司 {i}", f"<i>来源 &amp; 校核 {i%4}</i>"]) for i in range(54)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "assets/accuracy"
            with accuracy_table_assets.publishing_to(output):
                legacy = accuracy_table_assets.render_table("check", ["公司", "说明"], rows)
                with patch.object(accuracy_table_assets, "SPLIT_BYTES", 1):
                    partitioned = accuracy_table_assets.render_table("check", ["公司", "说明"], rows)
            get = lambda attr, blob: re.search(fr' {attr}="([^"]+)"', blob)[1]
            original = json.loads((root / get("data-detail-src", legacy)).read_bytes())
            index_path = get("data-detail-src", partitioned)
            index = json.loads((root / index_path).read_bytes())
            part_paths = get("data-row-parts", partitioned).split()
            batches = [json.loads((root / path).read_bytes()) for path in part_paths]
            self.assertEqual([len(batch) for batch in batches], [25,25,4])
            self.assertEqual(index, [row[:2] for row in original])
            self.assertEqual([row for batch in batches for row in batch], [row[2] for row in original])
            self.assertEqual(pages_release._detail_links(partitioned.encode()), {index_path, *part_paths})
            self.assertEqual(partitioned.count('<tr data-market='),25)
            swapped = partitioned.replace(" ".join(part_paths), " ".join([part_paths[1],part_paths[0],part_paths[2]]))
            with self.assertRaisesRegex(ValueError, "partition order"):
                pages_release._detail_links(swapped.encode())
            with self.assertRaisesRegex(ValueError, "partition count"):
                pages_release._detail_links(partitioned.replace('data-total="54"', 'data-total="24"').encode())

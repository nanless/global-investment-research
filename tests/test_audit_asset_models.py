from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts import asset_news_matrix as matrix, audit_asset_models as audit


class AuditAssetModelsTests(TestCase):
    def test_error_is_independently_recomputed_and_zero_is_preserved(self):
        values = audit.comparison(0.25, 0.0, 0, "brier", archived=(0.0625, 0.0))
        self.assertEqual(values, {"baseline_loss": 0.0625, "model_loss": 0.0, "loss_reduction": 0.0625})
        with self.assertRaisesRegex(ValueError, "独立复算"):
            audit.comparison(0.25, 0.0, 0, "brier", archived=(0.0625, 0.01))
        with self.assertRaisesRegex(ValueError, "结算缺少"):
            audit.comparison(0.25, None, 0, "brier")

    def test_paired_forecast_deltas_do_not_impute_missing_arm_fields(self):
        result = audit.cone_differences({"cone_5d": {
            "price_only": {"median_pct": 0.0, "lo80_pct": -1.0},
            "factor_adjusted": {"median_pct": 0.0, "p_up_pct": 60.0},
        }, "cone_20d": {"median_pct": 1.0}})
        self.assertEqual(result["5d"]["delta"], {"median_pct": 0.0})
        self.assertEqual(result["5d"]["basis"], "joint_model_adjustments")
        self.assertEqual(result["20d"]["basis"], "one_arm_reported")

    def test_settlement_summary_separates_full_and_intraday_windows(self):
        core = {"target": "local_price_direction_up", "experiment": "fixture", "loss": "brier", "target_day": "2026-12-01"}
        full = {**core, "window": "full_session", "status": "scored", "loss_reduction": 0.0125}
        late = {**core, "window": "intraday", "status": "observed_outside_full_window", "loss_reduction": 0.75}
        good, timing = audit.summarize_forecasts([full, full, late])
        self.assertEqual(good["scored_target_days"], 1)
        self.assertEqual(good["mean_loss_reduction"], 0.0125)
        self.assertIsNone(timing["mean_loss_reduction"])

    def test_fund_nav_proxy_never_inherits_a_sector_or_futures_row(self):
        rows = {"fund:us-stock:XLF": {"id": "fund:us-stock:XLF"}, "sector:us-stock:金融": {"id": "sector:us-stock:金融"}}
        key = "sector:us-stock:XLF"
        trial = {"target": "fund_nav_direction_up", "experiment": "equity_next_close",
                 "origin_sources": ["https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlf.xlsx"]}
        self.assertEqual(audit.trial_target(key, trial, {}, rows)[0], "fund:us-stock:XLF")
        trial["origin_sources"] = [trial["origin_sources"][0].replace("xlf.xlsx", "xle.xlsx")]
        self.assertEqual(audit.trial_target(key, trial, {}, rows), (None, "unresolved_identifier"))
        self.assertEqual(audit.trial_target("eia_brent", {"experiment": "commodity_next_observation"}, {}, rows),
                         (None, "separate_observation_series_not_in_registry"))

    def test_price_and_nav_check_do_not_promote_a_topic_query(self):
        fund = {"kind": "lof", "venue": "a-share", "news_discovery_routes": ["exchange_titles", "price_press"]}
        values = audit.source_checks(fund, None, {"exchange_titles": [{"state": "取得线索"}]})
        self.assertEqual(values["fund_close"]["status"], "missing_dual_source")
        self.assertEqual(values["fund_nav"]["status"], "missing_same_day_pair")
        self.assertEqual(values["news"]["topic_routes_with_attempts"], ["exchange_titles"])
        self.assertEqual(values["news"]["eligible_direction_events"], [])

    def test_cache_audit_hook_leaves_normal_matrix_outputs_unchanged(self):
        state = matrix.read(Path(matrix.ROOT), matrix.STATE / "market_state.json")
        price_row = {"code": "000001", "kline_id": "idx_sh000001", "close": 3001.0, "base_mispricing_pct": 0.0}
        record = {"edition_id": state["edition_id"], "snapshot_cutoff_cst": state["as_of_cst"],
                  "ashare_panoramic": {"indices_12": [price_row]}}
        hook = {}
        audited = matrix.build_matrix(matrix.ROOT, realtime_eval=record, include_models=False, audit_models=hook)
        plain = matrix.build_matrix(matrix.ROOT, realtime_eval=record, include_models=False)
        self.assertEqual(audited, plain)
        self.assertEqual(hook["rows"]["idx_sh000001"], [("ashare", "indices_12", price_row)])

    def test_supplied_late_price_receipt_has_its_own_cutoff_and_integrity_check(self):
        cutoff = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        later = datetime.fromisoformat("2026-12-04T01:50:00+08:00")
        days = ("2026-12-01", "2026-12-02")
        data = {"status": {"rCode": 200}, "data": {"symbol": "AAPL", "totalRecords": 2,
                "tradesTable": {"headers": {"close": "Close/Last", "volume": "Volume"}, "rows": [
                    {"date": "12/02/2026", "close": "$225.25", "volume": "1,000"},
                    {"date": "12/01/2026", "close": "$223.25", "volume": "2,000"},
                ]}}}
        raw = json.dumps(data).encode()
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "manifest.json"
            raw_path = manifest.with_name("price.raw")
            descriptor = {"kind": "nasdaq_price", "code": "AAPL", "raw": raw_path.name,
                          "receipt": {"url": audit.market_daily_evidence.nasdaq_url("AAPL", "prices", days),
                                      "received_at": later.isoformat(), "source_sha256": sha256(raw).hexdigest(),
                                      "byte_length": len(raw)}}
            manifest.write_text(json.dumps({"schema_version": 1, "observation_days": {"us-stock": days},
                                            "entries": [descriptor]}))
            registry = {"us-stock:AAPL": {"code": "AAPL", "venue": "us-stock", "kind": "stock"}}
            self.assertEqual(audit.supplemental_price_receipts(manifest, registry, cutoff, cutoff), {})
            raw_path.write_bytes(raw)
            item, = audit.supplemental_price_receipts(manifest, registry, cutoff, later)["us-stock:AAPL"]
            self.assertEqual(item["timing"], "after_model_cutoff")
            self.assertEqual(item["data"]["observations"][days[1]]["shares_traded"], 1000)
            self.assertEqual(item["data"]["split_review"], "unavailable")
            raw_path.write_bytes(raw + b"x")
            with self.assertRaisesRegex(ValueError, "字节或摘要"):
                audit.supplemental_price_receipts(manifest, registry, cutoff, later)

    def test_portal_reuses_same_bound_evaluation_and_inventory(self):
        state = matrix.read(matrix.ROOT, matrix.STATE / "market_state.json")
        evaluation = {"edition_id": state["edition_id"], "snapshot_cutoff_cst": state["as_of_cst"],
                      "shared_input_sha256": {}, "ashare_panoramic": {"indices_12": [
                          {"code": "000001", "kline_id": "idx_sh000001", "close": 3001.0},
                      ]}}
        hook = {}
        inventory = matrix.build_matrix(matrix.ROOT, realtime_eval=evaluation, include_models=False, audit_models=hook)
        later = audit.stamp(state["as_of_cst"]) + timedelta(seconds=1)
        template = {"experiment": "fixture", "target": "price_direction", "loss": "brier", "status": "pending"}
        forecasts = [("idx_sh000001", {**template, "registered_at": state["as_of_cst"]}),
                     ("idx_sh000001", {**template, "registered_at": later.isoformat()})]
        with patch.object(audit, "run_evaluation", side_effect=AssertionError("duplicate evaluation")), \
             patch.object(matrix, "build_matrix", side_effect=AssertionError("duplicate inventory read")), \
             patch.object(audit, "forecast_lanes", return_value=forecasts), \
             patch.object(audit, "news_trials", return_value=({}, {"verified_event_rows": 0})):
            result = audit.build_audit(matrix.ROOT, realtime_eval=evaluation, inventory=inventory, audit_models=hook,
                                       settlement_cutoff=later.isoformat())
            self.assertEqual(result["statistics"]["registry_rows"], len(inventory["assets"]))
            self.assertEqual(result["statistics"]["native_model_rows"], 1)
            self.assertEqual(result["statistics"]["matched_registered_trials"], 1)
            self.assertEqual(result["statistics"]["later_trial_registrations_excluded_from_this_edition"], {"fixture": 1})

    def test_event_count_uses_event_ids_instead_of_document_deduplication_keys(self):
        old = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        late = old + timedelta(hours=3)
        target = SimpleNamespace(protocol="validated", method="fixture", basis="price", target="direction_up", horizon_sessions=1)
        first = SimpleNamespace(issued=old, instrument="us-stock:AAPL", target=target, origin_close=old, target_close=late,
                                baseline=0.4, with_news=0.6, events=({"event_id": "one"},),
                                outcome_received=late, outcome=1, excluded=False)
        late_signal = SimpleNamespace(issued=late)
        with patch.object(audit.news_increment_trial, "stock_archive_pairs", return_value=[first, late_signal]), \
             patch.object(audit.news_increment_trial, "_event_evidence", return_value=({"id", "digest", "url+day"}, True)), \
             patch.object(audit.news_increment_trial, "evaluate", return_value={"verified_event_rows": 1}) as evaluate:
            rows, protocol = audit.news_trials(Path("."), old, late, {"us-stock:AAPL": "us-stock:AAPL"})
        row, = rows["us-stock:AAPL"]
        self.assertEqual(row["event_count"], 1)
        self.assertEqual(row["outcome"], 1)
        self.assertEqual(protocol["later_registrations_excluded_from_this_edition"], 1)
        self.assertEqual(evaluate.call_args.args[0], [first])

    def test_public_late_market_copy_matches_original_edition_and_late_source_scope(self):
        root = matrix.ROOT
        receipt = audit.read_public_late_evidence(root, audit.PUBLIC_LATE_EDITION, audit.PUBLIC_LATE_CUTOFF)
        self.assertEqual(len(receipt["assets"]), 155)
        self.assertTrue(all(audit.stamp(r["received_at"]) > audit.stamp(receipt["original_cutoff"])
                            for r in receipt["receipts"].values()))
        self.assertEqual([price["close"] for price in receipt["assets"]["hk-stock:09926.HK"]["prices"]], [80.85, 89.6])
        us, = receipt["assets"]["us-stock:NVDA"]["news_index"]
        self.assertEqual(us["status"], "third_party_filing_date_leads_only")
        self.assertNotIn("publication_date", us)
        self.assertIsNone(audit.read_public_late_evidence(root, audit.PUBLIC_LATE_EDITION, "2026-12-03T21:39:01+08:00"))
        with TemporaryDirectory() as folder:
            isolated = Path(folder)
            path = isolated / audit.PUBLIC_LATE_PATH
            path.parent.mkdir(parents=True)
            path.write_bytes((root / audit.PUBLIC_LATE_PATH).read_bytes().replace(b'80.85', b'80.90', 1))
            with self.assertRaisesRegex(ValueError, "固定摘要"):
                audit.read_public_late_evidence(isolated, audit.PUBLIC_LATE_EDITION, audit.PUBLIC_LATE_CUTOFF)

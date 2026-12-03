"""Cboe source capture and point-in-time volatility factor regression."""

from copy import deepcopy
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from unittest import TestCase
from unittest.mock import patch

from scripts import edition_data_bundle, run_realtime_evaluation
from scripts.models_v2 import us_news_liquidity_engine
from scripts.providers import cboe, http
from scripts.site_builder.realtime_eval_panel import render_realtime_eval_panel


DAY = "2026-12-01"
RECEIVED = "2026-12-02T03:00:00+00:00"


def example_pair():
    points = {"VIX": [(DAY, 24.0)], "VIX3M": [(DAY, 25.0)]}
    receipts = {symbol: http.FetchReceipt(cboe.CBOE_URLS[symbol], RECEIVED, digest * 64, 200)
                for symbol, digest in zip(cboe.VOL_TERM_SYMBOLS, "ab")}
    return points, receipts


def example_gold():
    return {"as_of_short": "2026-12-02 12:00", "vix_close": 24.0, "vix_ux1_settle": 28.0,
            "vix_ux2_settle": 30.0, "vix_10d_window_end": DAY,
            cboe.VIX_TERM_EVIDENCE: cboe.vol_term_evidence(*example_pair())}


class CboeVolTermEvidenceTest(TestCase):
    def test_manual_collection_entry_keeps_each_own_day_source_and_receipt(self):
        points, receipts = example_pair()
        with TemporaryDirectory() as folder:
            out = Path(folder) / "cboe.json"
            with patch.object(cboe, "fetch_cboe_series", side_effect=lambda symbol, **_: (points[symbol], receipts[symbol])):
                self.assertEqual(edition_data_bundle.main(["--cboe-vol-term", "--out", str(out)]), 0)
            result = json.loads(out.read_bytes())[cboe.VIX_TERM_EVIDENCE]
        self.assertEqual(result, cboe.vol_term_evidence(points, receipts))
        self.assertEqual({result[leg]["received_at"] for leg in ("vix", "vix3m")}, {RECEIVED})
        points["VIX3M"] = [("2026-11-30", 25.0)]
        self.assertIsNone(cboe.vol_term_evidence(points, receipts))
        self.assertIsNone(cboe.compute_vol_surface_regime(points)["vix_to_vix3m"])

    def test_regular_live_capture_preserves_cboe_source_receipts(self):
        points, receipts = example_pair()
        with ExitStack() as stack:
            for target, attr, value in (
                (edition_data_bundle, "LIVE_FRED_SERIES", ()),
                (edition_data_bundle, "LIVE_CBOE_SERIES", cboe.VOL_TERM_SYMBOLS),
                (edition_data_bundle.lbma, "fetch_lbma_series", ([], receipts["VIX"])),
                (edition_data_bundle.fiscal_data, "fetch_tga_balance", ([], receipts["VIX"])),
                (edition_data_bundle.fiscal_data, "fetch_treasury_auctions", ([], receipts["VIX"])),
                (edition_data_bundle, "fetch_ecb_usdjpy_3d_evidence", ({}, {})),
                (edition_data_bundle.regional_spillover, "fetch_regional_spillovers_live", {}),
            ):
                if callable(getattr(target, attr)):
                    stack.enter_context(patch.object(target, attr, return_value=value))
                else:
                    stack.enter_context(patch.object(target, attr, value))
            stack.enter_context(patch.object(cboe, "fetch_cboe_series",
                                             side_effect=lambda symbol, **_: (points[symbol], receipts[symbol])))
            bundle = edition_data_bundle._fetch_live_providers()
        self.assertEqual(bundle[cboe.VIX_TERM_EVIDENCE], cboe.vol_term_evidence(points, receipts))
        self.assertFalse(bundle["errors"])

    def test_snapshot_requires_matching_day_origin_vix_and_receipt_before_each_cutoff(self):
        gold = example_gold()
        self.assertEqual(cboe.snapshot_vol_term_evidence(gold), gold[cboe.VIX_TERM_EVIDENCE])
        self.assertIsNone(cboe.snapshot_vol_term_evidence(gold, cutoff_cst="2026-12-02T10:59:59+08:00"))
        self.assertIsNotNone(cboe.snapshot_vol_term_evidence(gold, cutoff_cst="2026-12-02T11:00:00+08:00"))
        for key, value in (
            ("url", cboe.CBOE_URLS["VIX"]), ("source_sha256", "broken"),
            ("received_at", "2026-12-02T12:00:01+08:00"), ("received_at", "2026-11-30T23:00:00+00:00"),
            ("received_at", "2026-12-01T16:14:59-05:00"), ("received_at", "2026-12-01T09:30:00-05:00"),
            ("observation_date", "2026-11-30"), ("close", True), ("close", 0),
        ):
            with self.subTest(key=key, value=value):
                changed = deepcopy(gold)
                changed[cboe.VIX_TERM_EVIDENCE]["vix3m"][key] = value
                self.assertIsNone(cboe.snapshot_vol_term_evidence(changed))
        self.assertIsNone(cboe.snapshot_vol_term_evidence({**gold, "vix_close": 24.01}))

    def test_declared_early_close_uses_cboe_publication_threshold(self):
        gold = example_gold()
        early_day = "2026-11-27"
        gold["vix_10d_window_end"] = gold[cboe.VIX_TERM_EVIDENCE]["observation_date"] = early_day
        rules = [{"date_cst": early_day, "type": "half_day", "markets_affected": ["us_stock"]}]
        for received_at, valid in (("2026-11-27T13:14:59-05:00", False), ("2026-11-27T13:15:00-05:00", True)):
            for leg in ("vix", "vix3m"):
                gold[cboe.VIX_TERM_EVIDENCE][leg].update(observation_date=early_day, received_at=received_at)
            with self.subTest(received_at=received_at):
                self.assertEqual(bool(cboe.snapshot_vol_term_evidence(gold, calendar_overrides=rules)), valid)

    def test_normal_evaluation_and_us_surface_do_not_proxy_ux2_or_backdate_receipts(self):
        gold = {**example_gold(), "edition_id": "2026-12-02_1130"}
        core = {"series": {"idx_VIX3M": {"bars": [[DAY, 0, 0, 0, 27]]}}}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            snapshots = {
                "equity/state/market_state.json": {"edition_id": "2026-12-02_1130", "as_of_cst": "2026-12-02T12:05:00+08:00"},
                "equity/state/klines/core.json": core,
                "gold/data_snapshot.json": gold,
            }
            for filename, value in snapshots.items():
                path = root / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value))

            def evaluate():
                return run_realtime_evaluation.run_evaluation(
                    root, include_ashare_panoramic=False, include_global_all_assets=False,
                )

            report = evaluate()
            self.assertEqual(report["fsci_7factor"]["components"]["vol_term_stress"], round((24 / 25 - 0.88) / 0.22 * 100, 2))
            proof = report["stress_factor_inputs"]["vol_term_stress"]
            self.assertEqual(proof["source_receipts"]["VIX3M"]["received_at"], RECEIVED)
            self.assertIn("北京收件 VIX 2026-12-02 11:00:00、VIX3M 2026-12-02 11:00:00", render_realtime_eval_panel(report))
            late = {**gold, "as_of_short": "2026-12-02 10:00"}
            (root / "gold/data_snapshot.json").write_text(json.dumps(late))
            old_report = evaluate()
            self.assertIn("vol_term_stress", old_report["fsci_7factor"]["missing_components"])
            self.assertNotIn("source_receipts", old_report["stress_factor_inputs"]["vol_term_stress"])

        self.assertAlmostEqual(us_news_liquidity_engine.compute_us_vol_surface_state(gold, core)["vix_to_vix3m"], 24 / 25)
        vol = us_news_liquidity_engine.compute_us_vol_surface_state(late, core)
        self.assertIsNone(vol["vix3m"])
        self.assertIsNone(vol["vix_to_vix3m"])
        self.assertEqual(vol["ux2_settle"], 30.0)
        self.assertEqual(vol["ux1_minus_ux2"], -2.0)

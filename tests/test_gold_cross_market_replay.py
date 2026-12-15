"""Exercise the normally dormant right-side authorization path without changing any live inputs."""
from datetime import timedelta
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gold.dual_track_inputs import replay_gold_inputs
from scripts import build_fundamentals_ssot as fundamentals, patch_state_dbs
from scripts import fixed_income_panoramic_replay as fixed, freeze_research_inputs as freeze
from scripts import panoramic_archive as archive, us_factor_replay
from scripts.gir_core.gold_authorization import ENTRY_GATE_IDS, gold_buy_authorized
from scripts.gir_core.gold_replay import right_receipt_paths
from scripts.models_v2 import hk_state_engine as hk, news_liquidity_engine as mainland
from scripts.models_v2 import us_news_liquidity_engine as us
from scripts.providers.non_us_fundamentals import _satellite_macro_inputs


EDITION = "2026-12-15_1800_r2"
CUTOFF = "2026-12-15T19:10:00+08:00"
MARKET = {"edition_id": EDITION, "as_of_cst": CUTOFF}
AT = freeze.instant(CUTOFF)


def put(root, relative, raw):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def opened_snapshot(root, edition=EDITION, stamp=AT):
    close = stamp.date() - timedelta(days=1)
    received = (stamp - timedelta(minutes=3)).isoformat()
    pairs = [[(close - timedelta(days=i)).isoformat(), 4200 - i] for i in range(250, -1, -1)]
    prices = freeze.encoded({"captured_at": received, "daily": {"cmd_XAU": {"received_at": received, "pairs": pairs}}})
    rates = ("observation_date,DFII10\n" + "".join(
        f"{close - timedelta(days=i)},2.5\n" for i in range(2520, 0, -1)
    )).encode()
    gold = {
        "edition_id": edition, "as_of_short": stamp.strftime("%Y-%m-%d %H:%M"), "new_buy_allowed": True,
        "tier_code": "Tier 1", "tier1_passed": 4, "tier1_total": 4,
        "tier1_gates": [{"id": key, "passed": True} for key in ENTRY_GATE_IDS],
        "sge_same_ts_premium_rmb": 1.0, "vix_close": 20, "spread_2y_ff_bp": 15,
        "spot_gold_ny_close_usd": 4200, "spot_gold_live_usd": 3900, "spot_gold_2026_peak_usd": 5200,
        "spot_gold_ny_close_date": close.isoformat(), "dfii10_fred_observation_date": close.isoformat(),
        "gvz_close": 21, "gold_dual_track": {"input_receipts": {
            "commodity_sha256": freeze.digest(prices), "dfii10_sha256": freeze.digest(rates),
            "dfii10_received_at": received,
        }},
    }
    put(root, f"equity/state/non_equity_commodities/{freeze.digest(prices)}.json", prices)
    put(root, f"gold/evidence/{freeze.digest(rates)}.csv", rates)
    model, _, _ = replay_gold_inputs(root, gold)
    for key in ("track_a_pct", "track_b_pct", "total_gold_cap_pct"):
        model[key] = round(model[key], 2)
    gold["gold_dual_track"].update(model)
    put(root, archive.GOLD, freeze.encoded(gold))
    return gold


class CrossMarketGoldTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.gold = opened_snapshot(self.root)
        put(self.root, freeze.MARKET_STATE, freeze.encoded(MARKET))
        self.paths = right_receipt_paths(self.gold, MARKET)

    def authorized(self, root):
        return gold_buy_authorized(self.gold, root=root, edition=EDITION, cutoff=CUTOFF)

    def test_green_and_missing_originals_lock_consistently_across_markets(self):
        def states(root):
            args = MARKET, self.gold, {}
            return [
                mainland.extract_liquidity_and_spillover_signals(*args, root=root)[1]["gold_locked"],
                hk._extract_hk_quant_signals(*args, {}, {}, 0, root=root)[1]["gold_locked"],
                us.extract_us_quant_signals(*args, AT.date(), root=root)[1]["gold_locked"],
                _satellite_macro_inputs(self.gold, MARKET, {}, root=root)["gold_locked"],
            ]

        self.assertTrue(self.authorized(self.root))
        self.assertEqual(states(self.root), [False] * 4)
        self.assertEqual(states(self.root / "empty"), [True] * 4)
        for market in ("固收与现金", "港股", "美股", "非美卫星"):
            closure = archive.Closure(self.root, AT, market)
            self.assertEqual(closure.capture_right_receipts(self.gold, MARKET), set(self.paths.values()))
            for path in self.paths.values():
                self.assertEqual(archive._model_input_path(path.as_posix(), market), path)
                self.assertEqual(freeze.digest(closure.files[path.as_posix()]), path.stem)
        with self.assertRaises(ValueError):
            archive._model_input_path("gold/evidence/other.csv", "港股")

    def test_stock_etf_and_event_claims_share_the_supplied_root(self):
        put(self.root, freeze.MODEL_FILES["deep_dossiers"], freeze.encoded({"dossiers": {}}))
        put(self.root, freeze.MODEL_FILES["stock_challenger"], freeze.encoded({}))
        put(self.root, freeze.STATE / "klines/manifest.json", freeze.encoded({}))
        put(self.root, freeze.MODEL_FILES["etf_universe"], freeze.encoded({"etfs": []}))
        for locked in (False, True):
            if locked:
                (self.root / self.paths["gold_d1_dfii10"]).unlink()
            errors = []
            doc, _ = patch_state_dbs._process_event_claims_patch(
                self.root, [], edition_id=EDITION, as_of_date=EDITION[:10], gold_snap=self.gold,
                gold_tier0_active=False, market_state=MARKET, merged_pc=None, merged_eu=None,
                merged_dd=None, staged_materials={}, errors=errors,
            )
            self.assertEqual(errors, [])
            self.assertIs(doc["gold_new_buy_blocked"], locked)
            self.assertIs(fundamentals.build_stock_fundamentals(self.root)["gold_red_light_active"], locked)
            self.assertIs(fundamentals.build_etf_fundamentals(self.root)["gold_red_light_active"], locked)

    def test_fixed_income_discovers_exact_csv_and_rejects_unrelated_files(self):
        def model(root, **kwargs):
            return self.authorized(root)
        expected = {p.as_posix() for p in self.paths.values()}
        with patch.object(fixed, "evaluate_fixed_income_panoramic", model):
            for manifest in (None, expected):
                result, reads = fixed._audited_model(self.root, expected=manifest)
                self.assertTrue(result)
                self.assertEqual(reads, set(self.paths.values()))
        other = self.root / "gold/evidence" / ("0" * 64 + ".csv")
        other.write_text("unrelated")
        with patch.object(fixed, "evaluate_fixed_income_panoramic", lambda *a, **k: other.read_bytes()):
            with self.assertRaisesRegex(ValueError, "访问越界"):
                fixed._audited_model(self.root)
        snapshot = self.root / archive.GOLD
        target = snapshot.rename(self.root / "other.json")
        snapshot.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "输入路径无效"):
            fixed._audited_model(self.root)

    def test_missing_tampered_or_late_originals_never_capture(self):
        closure = archive.Closure(self.root, AT, "美股")
        for relative in self.paths.values():
            source = self.root / relative
            raw = source.read_bytes()
            source.unlink()
            with self.assertRaises(FileNotFoundError):
                closure.capture_right_receipts(self.gold, MARKET)
            source.write_bytes(raw + b"changed")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                closure.capture_right_receipts(self.gold, MARKET)
            source.write_bytes(raw)
        self.gold["gold_dual_track"]["input_receipts"]["dfii10_received_at"] = (AT + timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "cutoff"):
            closure.capture_right_receipts(self.gold, MARKET)
        self.assertEqual(right_receipt_paths(self.gold | {"new_buy_allowed": False}, MARKET), {})
        self.assertEqual(right_receipt_paths(self.gold, MARKET | {"edition_id": "2026-12-15_1800"}), {})

    def test_budget_mismatch_and_unbound_paths_rejected(self):
        closure = archive.Closure(self.root, AT, "港股")
        dt = self.gold["gold_dual_track"]
        dt["track_b_pct"] += 1
        with self.assertRaisesRegex(ValueError, "track_b_pct"):
            closure.capture_right_receipts(self.gold, MARKET)
        dt["track_b_pct"] -= 1
        csv = self.root / self.paths["gold_d1_dfii10"]
        other = csv.rename(self.root / "other.csv")
        csv.symlink_to(other)
        with self.assertRaisesRegex(ValueError, "输入路径无效"):
            closure.capture_right_receipts(self.gold, MARKET)
        del dt["input_receipts"]
        with self.assertRaisesRegex(ValueError, "缺少双轨输入凭证"):
            closure.capture_right_receipts(self.gold, MARKET)

    def test_ashare_and_us_factor_replay_use_cas_after_live_inputs_disappear(self):
        root = self.root
        for key in (*freeze.MODEL_REQUIRED, "etf_crossborder_klines"):
            if key not in ("gold_snapshot", "market_state"):
                data = {"etf_universe": {"etfs": []}, "a_share_industries": {"vintages": []}}.get(key, {})
                put(root, freeze.MODEL_FILES[key], freeze.encoded(data))
        for group in us_factor_replay.EDITION_GROUPS:
            folder = freeze.STATE / group / EDITION
            payload = freeze.encoded({"edition": EDITION, "captured_at": CUTOFF, "rows": []})
            put(root, folder / (freeze.digest(payload) + ".json"), payload)
            put(root, folder / "latest.json", freeze.encoded({"sha256": freeze.digest(payload)}))
        for path, raw in freeze._model_version(root, AT):
            put(root, path, raw)
        for relative in self.paths.values():
            (root / relative).unlink()
        capture = freeze.replay_inputs(root, CUTOFF)
        with freeze.replay_gold_root(root, capture) as view:
            self.assertTrue(self.authorized(view))
        self.assertFalse(self.authorized(root))
        self.assertFalse(mainland.build_active_causal_state(root, historical_inputs=capture)["gold_locked"])
        result = us_factor_replay.replay(root, CUTOFF)
        self.assertFalse(result["model_output"]["gold_locked"])
        for key, relative in self.paths.items():
            self.assertEqual(result["source_sha256"][key], relative.stem)
        source = freeze._model_object_path(root, self.paths["gold_d1_dfii10"].stem)
        source.write_bytes(gzip.compress(b"changed", mtime=0))
        with self.assertRaisesRegex(ValueError, "CAS SHA-256 mismatch"):
            freeze.replay_inputs(root, CUTOFF)
        source.unlink()
        with self.assertRaises(FileNotFoundError):
            freeze.replay_inputs(root, CUTOFF)
        # Even a re-hashed manifest cannot redirect the original to another valid CAS object.
        manifest = next((root / freeze.MODEL_VERSIONS).glob("*.json"))
        data = json.loads(manifest.read_bytes())
        data["sources"]["gold_d1_dfii10"] = data["sources"]["market_state"]
        raw = freeze.encoded(data)
        manifest.unlink()
        put(root, freeze.MODEL_VERSIONS / archive.receipt_name(data, raw), raw)
        with self.assertRaisesRegex(ValueError, "清单与黄金双轨凭证不匹配"):
            freeze.replay_inputs(root, CUTOFF)

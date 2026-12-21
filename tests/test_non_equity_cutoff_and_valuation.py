from copy import deepcopy
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import non_equity_credit as credit, non_equity_rates as rates
from scripts.gir_core import news_materials
from scripts.models_v2 import commodity_factor_graph, commodity_valuation, fixed_income_valuation, scoring
from scripts.providers import eia_fallback


ROOT = Path(__file__).resolve().parents[1]
MARKET_STATE = ROOT / "equity/state/market_state.json"
FROZEN_COMMODITY_CUTOFF = "2026-12-02T18:33:00+08:00"


class NonEquityCutoffTests(unittest.TestCase):
    def test_late_active_shard_does_not_override_any_fixed_income_history(self):
        fixed = fixed_income_valuation
        cutoff = datetime.fromisoformat(json.loads(MARKET_STATE.read_text())["as_of_cst"])
        next_day = (cutoff.date() + timedelta(days=1)).isoformat()
        next_edition_id = f"{next_day}_0730"
        received_after_cutoff = f"{next_day}T08:00:00+08:00"
        plain = Path.read_bytes

        def late_shard(path, *, corrupt_prices):
            raw = plain(path)
            if path.parent != ROOT / "equity/state/klines" or path.name not in fixed.KLINE_SHARDS:
                return raw
            body = json.loads(raw)
            body["edition_id"] = next_edition_id
            body["generated_at_cst"] = received_after_cutoff
            if corrupt_prices:
                for item in body["series"].values():
                    if item["bars"]:
                        bar = item["bars"][-1]
                        bar[1:5] = [888] * 4
            return json.dumps(body).encode()

        with patch.object(Path, "read_bytes", lambda path: late_shard(path, corrupt_prices=False)):
            baseline = fixed.evaluate_fixed_income_panoramic(ROOT)
        with patch.object(Path, "read_bytes", lambda path: late_shard(path, corrupt_prices=True)):
            revised = fixed.evaluate_fixed_income_panoramic(ROOT)
        self.assertEqual(revised["kline_input_evidence"], baseline["kline_input_evidence"])
        self.assertEqual(set(revised["kline_input_evidence"]), set(fixed.KLINE_SHARDS))
        self.assertTrue(all(item["status"] == "published_archive"
                            for item in revised["kline_input_evidence"].values()))
        for layer in ("layer3_etf_universe", "layer4_cb_reit_repo", "layer5_pit_backtest"):
            self.assertEqual(revised[layer], baseline[layer])

    def test_fixed_income_history_waits_for_the_local_listing_close(self):
        inputs = {
            "core.json": ("idx_sh000832", "A 股"),
            "etfs_onshore.json": ("etf_511090", "境内场内"),
            "etfs_offshore.json": ("etf_SGOV", "离岸美股"),
            "etfs_crossborder.json": ("etf_IB01", "爱尔兰UCITS"),
        }
        rows = [[d, 10, 10, 10, 10, 0] for d in ("2026-12-01", "2026-12-02")]
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "equity/state/klines"
            folder.mkdir(parents=True)
            for filename, (key, listing) in inputs.items():
                (folder / filename).write_text(json.dumps({"generated_at_cst": "2026-12-02T11:00:00+08:00",
                                                         "series": {key: {"group": listing, "bars": rows}}}))
            result, _, _ = fixed_income_valuation._load_kline_shards(root, "2026-12-02T11:30:00+08:00")
            self.assertEqual({key: bars[-1][0] for key, bars in result.items()},
                             {key: "2026-12-01" for key, _ in inputs.values()})
            result, _, evidence = fixed_income_valuation._load_kline_shards(root, "2026-12-02T10:59:59+08:00")
            self.assertEqual(result, {})
            self.assertTrue(all(doc["status"] == "unavailable" for doc in evidence.values()))

    def test_normal_curve_drops_late_receipts_and_requires_nine_matched_tenors(self):
        fixed = fixed_income_valuation
        actual = fixed.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)["layer1_sovereign_curves"]
        cutoff = actual["curve_input_evidence"]["cutoff_cst"]
        stamp = datetime.fromisoformat(cutoff)
        data = rates.settlement_observations(ROOT, known_at=cutoff, include_curve_receipts=True)
        changed = deepcopy(data)
        new_day = stamp.date().isoformat()
        self.assertNotIn(new_day, data["series"]["us_7Y"])
        changed["series"]["us_7Y"][new_day] = 7.0
        changed["curve_receipts"]["us_7Y"][new_day] = {
            "received_at": (stamp + timedelta(microseconds=1)).isoformat(),
        }
        changed["series"]["cn_2Y"].clear()
        with patch.object(rates, "settlement_observations", return_value=deepcopy(changed)) as reader:
            result = fixed.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        reader.assert_called_once_with(ROOT, known_at=cutoff, include_curve_receipts=True,
                                       include_observation_receipts=True)
        curves = result["layer1_sovereign_curves"]
        self.assertEqual(curves["us_curve"]["live_yields_pct"], actual["us_curve"]["live_yields_pct"])
        self.assertEqual(curves["us_curve"]["nss_rmse_bp"], actual["us_curve"]["nss_rmse_bp"])
        self.assertIsNone(curves["cn_curve"]["as_of"])
        self.assertFalse(curves["cn_curve"]["single_date_matched"])
        changed["curve_receipts"]["us_7Y"][new_day]["received_at"] = cutoff
        with patch.object(rates, "settlement_observations", return_value=changed):
            at_cutoff = fixed.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        self.assertNotEqual(at_cutoff["layer1_sovereign_curves"]["us_curve"]["live_yields_pct"],
                            actual["us_curve"]["live_yields_pct"])

    def test_mainland_credit_slots_open_at_the_official_release(self):
        data = credit.read_packet(ROOT / credit.DIR)
        day = "2026-12-02"
        before = datetime.fromisoformat(day + "T17:29:59.999999+08:00")
        official = datetime.fromisoformat(day + "T17:30:00+08:00")
        source = deepcopy(data["sources"])
        for key in ("cn", "history"):
            source[key]["received_at"] = before.isoformat()
        self.assertNotIn(day, credit.curve_bundle(source, before))
        self.assertEqual(credit.registrations([], credit.curve_bundle(data["sources"]), before), [])
        for key in ("cn", "history"):
            source[key]["received_at"] = official.isoformat()
        self.assertEqual(len(credit.registrations([], credit.curve_bundle(source, official), official)), 15)

    def test_opposed_direction_moves_only_the_named_benchmark(self):
        archive = eia_fallback.load_commodity_archive(ROOT, cutoff=FROZEN_COMMODITY_CUTOFF)
        oil_day, oil_value = archive["daily"]["cmd_OIL"]["pairs"][-1]
        self.assertEqual(oil_day, "2026-12-01")
        active_core = ROOT / "equity/state/klines/core.json"
        read_text = Path.read_text

        def without_active_oil(path, *args, **kwargs):
            text = read_text(path, *args, **kwargs)
            if path != active_core:
                return text
            document = json.loads(text)
            document["series"].pop("cmd_OIL", None)
            return json.dumps(document)

        live_cutoff = datetime.fromisoformat(json.loads(MARKET_STATE.read_text())["as_of_cst"])
        event_at = (live_cutoff - timedelta(hours=2)).isoformat(timespec="seconds")
        received_at = (live_cutoff - timedelta(hours=1)).isoformat(timespec="seconds")

        def result(target, direction, headline, subject, action, action_words, *, horizon_sessions=7):
            quote = f"{event_at}，{subject}{action_words}。"
            brief = {
                "event_id": "confirmed-supply-test", "revision": 1,
                "status": "effective", "source_kind": "authority", "category": "geopolitics_energy",
                "headline": headline, "summary": "供给消息正式公告",
                "published_at": event_at,
                "received_at": received_at,
                "effect": {"kind": "policy", "effective_at": event_at, "expires_at": None},
                "confirmed_action": {"type": action, "subject": subject,
                                     "occurred_at": event_at},
                "source_url": "https://www.eia.gov/petroleum/supply/weekly/",
                "affected_markets": ["gold"],
                "exposures": [{"instrument_id": target, "direction": direction, "horizon_sessions": horizon_sessions,
                               "mechanism": "供给变化影响标的价格", "invalidation": "供给公告撤销"}],
            }
            raw = f"{headline}\n{brief['summary']}\n{quote}".encode()
            original, packet_bytes = news_materials.encode_material(raw, {
                "url": brief["source_url"], "received_at": brief["received_at"],
                "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
            }, media="text")
            material = {"schema_version": 1, "verified_at": brief["received_at"], "documents": [
                {"role": "primary", "receipt_sha256": original.stem, "quote": quote},
            ]}
            material["binding_sha256"] = news_materials.binding_sha256(brief, material)
            brief["material"] = material

            def read_fixture(path, *args, **kwargs):
                if path == ROOT / "equity/state/policy_calendar.json":
                    return json.dumps({"as_of_cst": live_cutoff.isoformat(), "event_records": [brief] if target else []})
                return without_active_oil(path, *args, **kwargs)

            def read_original(root, path):
                if path != original:
                    raise FileNotFoundError(path)
                return packet_bytes

            with (patch.object(news_materials, "read_material", read_original),
                  patch.object(eia_fallback, "load_commodity_archive", return_value=archive),
                  patch.object(Path, "read_text", read_fixture)):
                packet = commodity_valuation.evaluate_commodities_panoramic(ROOT, include_backtest=False)
            return {r["id"]: r for r in packet["benchmarks"]}

        oil = "cmd_OIL"
        quota = "北海原油产量配额"
        up = result(oil, "up", "北海原油产量配额下调", quota, "producer_quota_change", "已下调")
        down = result(oil, "down", "北海原油产量配额上调", quota, "producer_quota_change", "已上调")
        self.assertGreater(up[oil]["valuation"]["adjusted_mispricing_pct"], down[oil]["valuation"]["adjusted_mispricing_pct"])
        self.assertEqual(up[oil]["cones"]["5d"]["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(down[oil]["cones"]["5d"]["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(up[oil]["cones"]["5d"]["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertEqual(down[oil]["cones"]["5d"]["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertEqual(up[oil]["cones"]["20d"], down[oil]["cones"]["20d"])
        self.assertEqual(up[oil]["cones"]["60d"], down[oil]["cones"]["60d"])
        for target in ("cmd_CL", "cmd_HG", "cmd_CU0"):
            with self.subTest(unaffected=target):
                self.assertEqual(up[target], down[target])

        # With horizon_sessions=25 (>= 20), default unpromoted vol_only mode keeps
        # factor_adjusted median_pct / eff_drift_pct locked at 0.0 across 5d/20d/60d while
        # valuation.adjusted_mispricing_pct reflects the verified event direction, and
        # explicit promoted_directional unlocks 20d drift while keeping 5d clamped to 0.0.
        up_20d = result(oil, "up", "北海原油产量配额下调", quota, "producer_quota_change", "已下调", horizon_sessions=25)
        down_20d = result(oil, "down", "北海原油产量配额上调", quota, "producer_quota_change", "已上调", horizon_sessions=25)
        self.assertGreater(up_20d[oil]["valuation"]["adjusted_mispricing_pct"], down_20d[oil]["valuation"]["adjusted_mispricing_pct"])
        self.assertEqual(up_20d[oil]["cones"]["5d"]["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(down_20d[oil]["cones"]["5d"]["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(up_20d[oil]["cones"]["20d"]["factor_adjusted"]["direction_mode"], "vol_only")
        self.assertEqual(up_20d[oil]["cones"]["20d"]["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertEqual(down_20d[oil]["cones"]["20d"]["factor_adjusted"]["eff_drift_pct"], 0.0)
        self.assertEqual(up_20d[oil]["cones"]["20d"]["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(down_20d[oil]["cones"]["20d"]["factor_adjusted"]["median_pct"], 0.0)
        self.assertEqual(up_20d[oil]["cones"]["60d"], down_20d[oil]["cones"]["60d"])
        synthetic_cone = {"cone_return_pct": {"p05": -8.0, "p10": -5.0, "p25": -2.5, "p50": 0.0, "p75": 2.5, "p90": 5.0, "p95": 8.0}}
        promoted_up = commodity_valuation._apply_factor_to_cone(
            synthetic_cone, horizon=20, drift_pct=4.0, vol_mult=1.0, tail_skew=0.0,
            direction_mode="promoted_directional",
        )
        promoted_down = commodity_valuation._apply_factor_to_cone(
            synthetic_cone, horizon=20, drift_pct=-4.0, vol_mult=1.0, tail_skew=0.0,
            direction_mode="promoted_directional",
        )
        self.assertGreater(promoted_up["factor_adjusted"]["median_pct"], promoted_down["factor_adjusted"]["median_pct"])

        published = "针对检验地区的铜出口制裁"
        neutral = result(None, None, "铜出口限制公告", published, "sanction_takes_effect", "已生效")
        for target in (oil, "cmd_HG", "cmd_CU0"):
            for direction in ("up", "down"):
                with self.subTest(target=target, direction=direction):
                    sanction = result(target, direction, "铜出口限制公告", published, "sanction_takes_effect", "已生效")
                    self.assertEqual(sanction[target]["valuation"], neutral[target]["valuation"])
                    self.assertEqual(sanction[target]["cones"], neutral[target]["cones"])
        self.assertIsNone(up[oil]["extra_metrics"]["brent_m1_m2_spread_usd"])
        self.assertEqual(up[oil]["selected_price_input"]["basis"], "archive")
        self.assertEqual(up[oil]["as_of"], oil_day)
        self.assertEqual(up[oil]["last_close"], oil_value)

    def test_factor_increase_keeps_negative_legacy_exposure(self):
        target = "cmd_HG"
        driver = "GEOPOLITICAL_WAR_TAIL"
        weights = commodity_factor_graph.get_target_betas("benchmark", target)
        results = commodity_factor_graph.propagate_commodity_impulses({driver: 0.65}, weights, target_id=target)
        self.assertLess(results["total_val_adj_pct"], 0.0)
        self.assertLess(results["drift_5d_pct"], 0.0)

    def test_repo_observation_is_not_floored_and_missing_stays_missing(self):
        repo = fixed_income_valuation.repo_calendar_expected_rate
        day = date(2026, 12, 3)
        realized = repo(day, gc001_live_pct=1.0)["as_of"]
        self.assertEqual(realized["expected_gc001_pct"], 1.0)
        self.assertEqual(realized["net_rmb_per_100k"], 7.22)
        self.assertEqual(realized["modeled_gc001_pct"], 1.48)
        missing = repo(day)["as_of"]
        self.assertIsNone(missing["net_rmb_per_100k"])
        self.assertIsNone(missing["net_annualized_pct"])

    def test_normal_model_consumes_dated_lianrui_cashflows_and_abstains_on_missing_etf_quotes(self):
        data = fixed_income_valuation.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        sample = data["layer4_cb_reit_repo"]["cb_benchmark"]["live_118064_non_call_sample"]
        terms = sample["terms"]
        self.assertEqual(terms["maturity"], "2032-01-07")
        self.assertEqual(terms["redemption_including_last_coupon"], 110.0)
        self.assertEqual(terms["counting_resumes_on"], "2027-02-25")
        self.assertEqual([r["amount"] for r in terms["coupon_cashflows"]], [0.10, 0.30, 0.60, 1.00, 1.50])
        self.assertTrue(sample["model_v2"]["no_call_pledge_active"])
        unverified_codes = []
        for code in ("511360", "511880", "511990", "USFR"):
            etf = data["layer3_etf_universe"]["etfs"][code]
            if etf.get("nav_verified"):
                self.assertEqual((etf.get("premium_observation") or {}).get("basis"), "same_day_nav")
                self.assertIsNotNone(etf["premium_pct"])
            else:
                unverified_codes.append(code)
                self.assertIsNone(etf["premium_pct"])
                self.assertIsNone(etf["expected_return_20d_pct"])
                self.assertIn("待核折溢价", etf["action_status_zh"])
        self.assertTrue({"511360", "USFR"}.issubset(set(unverified_codes)))

    def test_price_models_never_bridge_a_nonpositive_futures_observation(self):
        breaks = []
        stitch_benchmark_ohlcv = eia_fallback.stitch_benchmark_ohlcv
        bars = stitch_benchmark_ohlcv([("2020-04-17", 18.27), ("2020-04-20", -37.63), ("2020-04-21", 10.01)],
                                     [], nonpositive_breaks=breaks)
        self.assertEqual(breaks, ["2020-04-20"])
        self.assertEqual([r[0] for r in bars], ["2020-04-21"])
        self.assertEqual(len(stitch_benchmark_ohlcv([("2020-04-20", -37.63)], [], allow_nonpositive=True)), 1)

    def test_backtest_charges_exit_cost_and_discloses_instrument_boundary(self):
        charged = scoring.net_economic_pnl([1.0], [0.0], cost_bps=20.0,
                                          mark_to_market_turnover=True, liquidate_at_end=True)
        self.assertEqual(charged["cumulative_return_pct"], -0.4)
        packet = commodity_valuation.evaluate_commodities_panoramic(ROOT)
        assets = {row["id"]: row for row in packet["causal_backtest"]["horizon_5d"]["targets"]}
        self.assertEqual(assets["cmd_OIL"]["economic_basis"], "no_contract_roll_ledger")
        self.assertIsNone(assets["cmd_OIL"]["net_economic_pnl"])
        self.assertEqual(assets["cmd_XAU"]["economic_basis"], "next_observation_close_scenario")
        self.assertNotEqual(packet["backtest_model_basis"], packet["live_interval_model_basis"])

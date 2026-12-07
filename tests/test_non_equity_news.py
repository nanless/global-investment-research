from copy import deepcopy
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from scripts.gir_core import news_materials
from scripts.models_v2.cb_reit_input_evidence import _holder_election_windows, confirmed_convertible_elections, runze_distribution_notice
from scripts.models_v2.channel_scorer_v2 import evaluate_all_12_channels
from scripts.models_v2 import commodity_valuation
from scripts.models_v2.commodity_state_engine import _confirmed_commodity_action, build_commodity_causal_state
from scripts.models_v2.fixed_income_factor_graph import extract_fixed_income_signals
from scripts.models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic
from scripts.models_v2.non_equity_calendar import upcoming_events
from scripts.site_builder.global_all_asset_panel import _render_commodities_pane


ROOT = Path(__file__).resolve().parents[1]
CALENDAR = ROOT / "equity/state/policy_calendar.json"
CLAIMS = "https://www.dol.gov/ui/data.pdf"
TREASURY = "https://www.treasurydirect.gov/auctions/announcements-data-results/"


def event(event_id, scheduled_at, title, region, *, source_url=TREASURY, **extra):
    return {
        "event_id": event_id,
        "date_cst": scheduled_at.date().isoformat(),
        "time_cst": scheduled_at.time().isoformat(),
        "title": title,
        "region": region,
        "category": "macro_data",
        "affected_markets": ["gold", "rates_bonds_core"],
        "source_url": source_url,
        **extra,
    }


class NonEquityNewsTests(unittest.TestCase):
    def test_same_day_end_and_input_receipt_use_distinct_time_boundaries(self):
        after = datetime.fromisoformat("2026-12-03T21:30:00+08:00")
        before = after - timedelta(microseconds=1)
        soon = after + timedelta(minutes=20)
        later = after + timedelta(days=7)
        calendar = {
            "as_of_cst": "2026-12-03T18:00:00+08:00",
            "events": [
                event("claims", after, "美国发布失业救济", "US", source_url=CLAIMS),
                event("window", soon, "同日即将开始的招标", "US", time_cst="21:50–22:00 招标"),
                event("waiting", soon, "时间未定", "US", date_precision="window_tbd"),
                event("late", soon, "晚到", "US", received_at=(soon + timedelta(seconds=1)).isoformat()),
                event("wrong", soon, "缺原件", "US", source_url="https://example.invalid/"),
                event("cancelled", later, "取消", "US", status="cancelled"),
                event("next_week", later, "次周发布", "US", date_precision="window_tbd", time_cst="时间待定"),
            ],
        }
        self.assertEqual([row["event_id"] for row in upcoming_events(calendar, before.isoformat(), horizon_days=10)],
                         ["claims", "window", "next_week"])
        self.assertEqual([row["event_id"] for row in upcoming_events(calendar, after.isoformat(), horizon_days=2)],
                         ["window"])

    def test_a_repeated_schedule_has_one_effect_and_a_known_time_change_replaces_it(self):
        cutoff = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
        first = event("fed", cutoff + timedelta(days=7), "议息会议", "US")
        calendar = {"as_of_cst": cutoff.isoformat(), "events": [first, dict(first)]}
        self.assertEqual(upcoming_events(calendar, cutoff.isoformat(), horizon_days=14), [first])
        revised = event("fed", cutoff - timedelta(minutes=1), "更改议息安排", "US",
                        received_at=(cutoff - timedelta(days=1)).isoformat())
        calendar["events"].append(revised)
        self.assertEqual(upcoming_events(calendar, cutoff.isoformat(), horizon_days=14), [])
        cancelled = {**first, "status": "cancelled", "received_at": cutoff.isoformat()}
        calendar["events"] = [first, cancelled]
        self.assertEqual(upcoming_events(calendar, cutoff.isoformat(), horizon_days=14), [])
        cancelled["received_at"] = (cutoff + timedelta(microseconds=1)).isoformat()
        self.assertEqual(upcoming_events(calendar, cutoff.isoformat(), horizon_days=14), [first])

    def test_normal_models_use_only_forward_schedules_and_map_the_correct_jurisdiction(self):
        cutoff = datetime.fromisoformat(json.loads((ROOT / "equity/state/market_state.json").read_bytes())["as_of_cst"])
        current_day = cutoff.date()
        latest = datetime.combine(current_day, time.max, tzinfo=cutoff.tzinfo).replace(microsecond=0)
        next_day = datetime.combine(current_day + timedelta(days=1), time(15), tzinfo=cutoff.tzinfo)
        seen = datetime.combine(current_day, time.min, tzinfo=cutoff.tzinfo)
        calendar = {
            "as_of_cst": seen.isoformat(),
            "events": [
                event("past", cutoff - timedelta(minutes=5), "美国先前公布失业救济", "US", source_url=CLAIMS),
                event("same_day", latest, "美国今日再次公布失业救济", "US", source_url=CLAIMS),
                event("us", next_day, "美国2年期国债招标", "US"),
                event("cn", next_day, "中国2年期国债招标", "CN", source_url="https://gks.mof.gov.cn/ztztz/guozaiguanli/"),
                event("jp", next_day, "日本30年期国债竞争性招标", "JP",
                      source_url="https://www.mof.go.jp/english/policy/jgbs/auction/"),
                event("hk", next_day, "财政部在香港发行人民币国债", "HK",
                      source_url="https://www.hkma.gov.hk/eng/news-and-media/press-releases/"),
                event("hearing", next_day, "美国参议院就出口管制举行公开听证", "US",
                      source_url="https://www.banking.senate.gov/hearings"),
            ],
            "policy_briefs": [{
                "id": "secondary_text",
                "date_cst": current_day.isoformat(),
                "headline": f"{next_day.date()} 国债将续发",
                "source_url": TREASURY,
            }],
        }
        read_text = Path.read_text

        def override(path, *args, **kwargs):
            return json.dumps(calendar) if path == CALENDAR else read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", override):
            commodities = build_commodity_causal_state(ROOT)
            fixed = extract_fixed_income_signals(ROOT)
        commodity_events = {row["event_id"]: row for row in commodities["upcoming_calendar_events"]}
        fixed_events = {row["event_id"]: row for row in fixed["upcoming_catalysts"]}
        self.assertNotIn("past", commodity_events)
        self.assertNotIn("hearing", commodity_events)
        self.assertNotIn("past", fixed_events)
        self.assertNotIn("jp", fixed_events)
        self.assertNotIn("hk", fixed_events)
        self.assertNotIn("secondary_text", fixed_events)
        if latest > cutoff:
            self.assertIn("GOLD_REAL_YIELD_REGIME", commodity_events["same_day"]["mapped_vol_only_nodes"])
            self.assertEqual(fixed_events["same_day"]["node_id"], "US_FED_SEP_POLICY_PATH")
        self.assertEqual(fixed_events["us"]["node_id"], "US_TREASURY_SUPPLY_AUCTION")
        self.assertEqual(fixed_events["cn"]["node_id"], "CN_GOV_BOND_SUPPLY_CALENDAR")
        self.assertEqual(fixed_events["us"]["source_url"], TREASURY)
        self.assertTrue(all(row["vol_only"] for row in fixed_events.values()))
        self.assertEqual(commodities["news_intensities_by_target"], {})

    def test_directional_news_requires_a_dated_original_and_deduplicates_republished_links(self):
        cutoff = datetime.fromisoformat(json.loads((ROOT / "equity/state/market_state.json").read_bytes())["as_of_cst"])
        url = "https://www.eia.gov/petroleum/supply/weekly/"
        occurred = (cutoff - timedelta(hours=1)).replace(microsecond=0).isoformat()
        subject = "博斯普鲁斯原油运输航道"
        original = {
            "event_id": "supply", "revision": 1, "status": "confirmed",
            "headline": "原油航运受阻", "summary": "发布港口货运数据",
            "source_kind": "authority", "source_url": url,
            "published_at": occurred,
            "received_at": (cutoff - timedelta(minutes=50)).isoformat(),
            "confirmed_action": {"type": "transport_disruption", "subject": subject, "occurred_at": occurred},
            "effect": {"kind": "policy", "effective_at": occurred, "expires_at": None},
            "category": "geopolitics_energy", "affected_markets": ["gold"],
            "exposures": [{
                "instrument_id": "cmd_OIL", "direction": "up", "horizon_sessions": 5,
                "mechanism": "可交付供给缩减", "invalidation": "主要航线恢复",
            }],
        }
        read_text = Path.read_text

        def result(records, *, missing=(), corrupt=(), run_at=cutoff, report=False, primary_quote=None):
            files = {}
            bound = []
            quote = primary_quote or f"{occurred}，{subject}已暂停通航。"
            for record in records:
                record = dict(record)
                raw = f"{record['headline']}\n{record['summary']}\n{quote}".encode()
                path, packet = news_materials.encode_material(raw, {
                    "url": record["source_url"], "received_at": record["received_at"],
                    "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
                }, media="text")
                if record["event_id"] not in missing:
                    files[path] = packet if record["event_id"] not in corrupt else packet + b"broken"
                material = {"schema_version": 1, "verified_at": record["received_at"], "documents": [
                    {"role": "primary", "receipt_sha256": path.stem, "quote": quote},
                ]}
                material["binding_sha256"] = news_materials.binding_sha256(record, material)
                record["material"] = material
                bound.append(record)
            calendar = {"as_of_cst": run_at.isoformat(), "event_records": bound}

            def override(path, *args, **kwargs):
                if path == CALENDAR:
                    return json.dumps(calendar)
                body = read_text(path, *args, **kwargs)
                if path == ROOT / "equity/state/market_state.json":
                    return json.dumps({**json.loads(body), "as_of_cst": run_at.isoformat()})
                return body

            def read_source(root, path):
                if path not in files:
                    raise FileNotFoundError(path)
                return files[path]

            with patch.object(Path, "read_text", override), patch.object(news_materials, "read_material", read_source):
                if report:
                    return commodity_valuation.evaluate_commodities_panoramic(ROOT, include_backtest=False)
                return build_commodity_causal_state(ROOT)

        single = result([original])
        self.assertTrue(all(val > 0 for val in single["news_intensities_by_target"]["cmd_OIL"].values()))
        duplicate = {**original, "event_id": "duplicate", "source_url": f"{url}?utm_source=copy"}
        late = {**original, "event_id": "late", "received_at": (cutoff + timedelta(microseconds=1)).isoformat()}
        no_original = {**original, "event_id": "missing", "source_url": f"{url}?id=missing"}
        merged = result([original, duplicate, late, no_original], missing={"missing"})
        self.assertEqual(merged["news_intensities_by_target"], single["news_intensities_by_target"])
        accepted, = merged["directional_news_evidence"]["accepted_exposures"]
        self.assertEqual(len(accepted["primary_receipt_sha256"]), 64)
        self.assertEqual(accepted["action_quote"], f"{occurred}，{subject}已暂停通航。")
        self.assertEqual(accepted["action_subject"], subject)
        self.assertNotIn(accepted["event_id"], {"late", "missing"})
        self.assertIn("cmd_OIL", merged["news_intensities_by_horizon"][5])
        self.assertEqual(merged["news_intensities_by_horizon"][20], {})
        self.assertEqual(merged["news_intensities_by_horizon"][60], {})
        reported_only = {key: value for key, value in original.items() if key != "confirmed_action"}
        future_effect = {**original, "effect": {**original["effect"], "effective_at": (cutoff + timedelta(microseconds=1)).isoformat()}}
        expired = {**original, "effect": {**original["effect"], "expires_at": cutoff.isoformat()}}
        wrong_target = {**original, "exposures": [{**original["exposures"][0], "instrument_id": "dce_meal"}]}
        wrong_gas = {**original, "exposures": [{**original["exposures"][0], "instrument_id": "cmd_NG"}]}
        basket_etf = {**original, "exposures": [{**original["exposures"][0], "instrument_id": "159981"}]}
        wrong_sign = {**original, "exposures": [{**original["exposures"][0], "direction": "down"}]}
        rebuttal = {**original, "headline": "博斯普鲁斯原油航线公告：航道正常",
                    "summary": "网上传播的引语不实，航道从未暂停。以下是被否认的原传闻："}
        for row in (reported_only, future_effect, expired, wrong_target, wrong_gas, basket_etf, wrong_sign, rebuttal):
            with self.subTest(event=row):
                self.assertEqual(result([row])["news_intensities_by_target"], {})
        for action, physical_subject, wording, target in (
            ("energy_supply_disruption", "WTI-indexed LNG exports", "were halted", "cmd_CL"),
            ("energy_supply_disruption", "Henry Hub-indexed crude oil exports", "were halted", "cmd_NG"),
            ("producer_quota_change", "North Sea crude oil production quotas",
             "were revised. The South African natural gas quotas were cut", "cmd_OIL"),
        ):
            with self.subTest(action=action, subject=physical_subject):
                record = {**original, "confirmed_action": {"type": action, "subject": physical_subject, "occurred_at": occurred},
                          "exposures": [{**original["exposures"][0], "instrument_id": target}]}
                quote = f"At {occurred}, {physical_subject} {wording}."
                self.assertEqual(result([record], primary_quote=quote)["news_intensities_by_target"], {})
        quota = {**original, "confirmed_action": {"type": "producer_quota_change",
                                                   "subject": "North Sea crude oil production quotas", "occurred_at": occurred}}
        quota_result = result([quota], primary_quote=f"At {occurred}, North Sea crude oil production quotas were cut. "
                              "The South African natural gas quotas were raised.")
        self.assertEqual(quota_result["news_intensities_by_target"]["cmd_OIL"], {"OPEC_COMPLIANCE_QUOTA": 0.4})
        restored = {**wrong_sign, "confirmed_action": {**original["confirmed_action"], "type": "transport_restoration"},
                    "headline": "原油航道恢复通航"}
        recovery = result([restored], primary_quote=f"{occurred}，{subject}已恢复通航。")
        self.assertEqual(recovery["news_intensities_by_target"]["cmd_OIL"], {"HORMUZ_REDSEA_SHIPPING": -0.9})
        self.assertEqual(recovery["news_intensities_by_horizon"][5]["cmd_OIL"], {"HORMUZ_REDSEA_SHIPPING": -0.9})
        white_house = {
            **original, "event_id": "encryption-statement",
            "source_url": "https://www.whitehouse.gov/wp-content/uploads/2026/12/Encryption-Statement.pdf",
            "headline": "Joint Statement on Recent Advances in Cryptographic and Cybersecurity Capabilities",
            "summary": "Recent advances do not present an immediate and widespread threat to that cryptography.",
        }
        self.assertEqual(result([white_house], primary_quote=white_house["summary"])["news_intensities_by_target"], {})
        for unproven in (
            f"{occurred}，{subject}拟暂停通航。",
            f"{occurred}，{subject}已恢复通航。",
            f"{occurred[:10]}，{subject}已暂停通航。",
            f"{occurred}，博斯普鲁斯天然气运输航道已暂停通航。",
            f"{occurred}，演练中该{subject}已暂停通航。",
        ):
            with self.subTest(lead=unproven):
                self.assertEqual(result([original], primary_quote=unproven)["news_intensities_by_target"], {})
        self.assertEqual(result([original], corrupt={"supply"})["news_intensities_by_target"], {})
        opposite = {**duplicate, "exposures": [{**original["exposures"][0], "direction": "down"}]}
        self.assertEqual(result([original, opposite])["news_intensities_by_target"], {})

        # A verified but unquantified exposure belongs beside the correct asset's valuation and forecast.
        known_at = max(cutoff + timedelta(hours=1), datetime.fromisoformat("2026-12-04T00:00:00+08:00"))
        watch = {**reported_only, "event_id": "watch", "received_at": known_at.isoformat(),
                 "exposures": [{**original["exposures"][0], "instrument_id": "cmd_XAU", "direction": "uncertain"}]}
        del watch["effect"]
        without = result([], run_at=known_at, report=True)
        before = result([watch], run_at=known_at - timedelta(microseconds=1), report=True)
        after = result([watch], run_at=known_at, report=True)
        gold = lambda report: next(row for row in report["benchmarks"] if row["id"] == "cmd_XAU")
        self.assertEqual(gold(before)["news_assessments"], [])
        assessment, = gold(after)["news_assessments"]
        self.assertEqual(assessment["known_at"], known_at.isoformat())
        self.assertEqual(assessment["direction"], "uncertain")
        self.assertFalse(assessment["valuation_input_used"])
        self.assertEqual(assessment["forecast_horizons_applied"], [])
        for field in ("valuation_price", "fair_value_anchor", "valuation", "cones", "gold_locked"):
            self.assertEqual(gold(after)[field], gold(without)[field])
        self.assertEqual(gold(result([watch], corrupt={"watch"}, run_at=known_at, report=True))["news_assessments"], [])
        self.assertTrue(all(not row["news_assessments"] for row in after["benchmarks"] if row["id"] != "cmd_XAU"))
        pane = _render_commodities_pane({"benchmarks": [gold(after)]})
        self.assertIn("估值采用的现货（美元/盎司）", pane)
        self.assertIn("区间起点", pane)
        self.assertIn("列为条件情景，观察 5 个交易日", pane)
        self.assertIn("失效条件为主要航线恢复", pane)

    def test_primary_quote_identifies_each_commodity_action_and_its_clocks(self):
        cases = (
            ("producer_quota_change", "OPEC+成员原油产量配额", "已下调"),
            ("transport_disruption", "赫尔木兹海峡", "已暂停通航"),
            ("transport_restoration", "the Strait of Hormuz", " has reopened"),
            ("energy_supply_disruption", "里海北部区块原油供应", "已中断"),
            ("energy_supply_restoration", "North Field natural gas shipments", " have resumed"),
            ("sanction_takes_effect", "sanctions on Example Country copper exports", " entered into force"),
        )
        clock, later = "2026-12-04T01:00:00Z", "2026-12-04T01:30:00Z"
        cutoff = datetime.fromisoformat("2026-12-04T11:30:00+08:00")
        for kind, subject, status in cases:
            event = {
                "confirmed_action": {"type": kind, "subject": subject, "occurred_at": clock},
                "effect": {"effective_at": later, "expires_at": None},
                "published_at": "2026-12-04T02:00:00Z",
            }
            indexed = f"{clock}，{subject}{status}。"
            with self.subTest(action=kind):
                proof = {"quote": f"{indexed} 该措施生效时刻：{later}。"}
                occurred, effective, expires = _confirmed_commodity_action(event, proof, cutoff)
                self.assertEqual(occurred, datetime.fromisoformat(clock.replace("Z", "+00:00")))
                self.assertEqual(effective, datetime.fromisoformat(later.replace("Z", "+00:00")))
                self.assertIsNone(expires)
                self.assertIsNone(_confirmed_commodity_action(event, {"quote": indexed}, cutoff))
                early = {**event, "published_at": clock}
                self.assertIsNone(_confirmed_commodity_action(early, proof, cutoff))

        transport = {
            "confirmed_action": {"type": "transport_disruption", "subject": "the Strait of Hormuz", "occurred_at": clock},
            "effect": {"effective_at": clock, "expires_at": None},
            "published_at": "2026-12-04T02:00:00Z",
        }
        self.assertIsNotNone(_confirmed_commodity_action(transport, {
            "quote": "The maritime authority closed the Strait of Hormuz on December 4, 2026 at 01:00 UTC.",
        }, cutoff))
        self.assertIsNotNone(_confirmed_commodity_action(transport, {
            "quote": "The Strait of Hormuz at 4 December 2026 01:00 UTC was closed.",
        }, cutoff))
        for quote in (
            "The authority denied false reports that the Strait of Hormuz was closed on December 4, 2026 at 01:00 UTC.",
            "The Strait of Hormuz was closed on December 4, 2026.",
            "The Strait of Hormuz was closed on December 4, 2026 at 01:00 UTC or December 4, 2026 at 01:30 UTC.",
            f"Published at {clock}, the Strait of Hormuz was closed yesterday.",
            f"As of {clock}, the Strait of Hormuz was closed.",
            f"At {clock}, the Strait of Hormuz was closed. This was a simulation.",
            f"At {clock}, the Strait of Hormuz was closed. This decision expired at {later}.",
        ):
            with self.subTest(quote=quote):
                self.assertIsNone(_confirmed_commodity_action(transport, {"quote": quote}, cutoff))
        expiry = "2026-12-04T04:00:00Z"
        timed = {**transport, "effect": {**transport["effect"], "expires_at": expiry}}
        proof = {"quote": f"At {clock}, the Strait of Hormuz was closed. This decision expires at {expiry}."}
        self.assertIsNone(_confirmed_commodity_action(transport, proof, cutoff))
        self.assertEqual(_confirmed_commodity_action(timed, proof, cutoff)[2], datetime.fromisoformat(expiry.replace("Z", "+00:00")))

    def test_news_eligibility_reports_the_net_input_used_by_the_factor_graph(self):
        node = "HORMUZ_REDSEA_SHIPPING"
        target = "cmd_OIL"
        assessment = {"candidate_nodes": [node], "forecast_horizons_applied": [5]}
        state = {"news_assessments_by_target": {target: [assessment]}}
        betas = commodity_valuation.get_target_betas("benchmark", target)

        def valuation(amount):
            prop = commodity_valuation.propagate_commodity_impulses(
                {}, betas, target_id=target, target_price_impulses={node: amount},
                target_price_impulses_by_horizon={5: {node: amount}},
            )
            news, = commodity_valuation._available_news_assessments(
                state, target, 2.5, {"5d": {"factor_adjusted": {"lo80_pct": -2}}}, prop["news_node_use"],
            )
            return news

        self.assertTrue(valuation(0.5)["valuation_input_used"])
        self.assertEqual(valuation(0.5)["forecast_horizons_applied"], [5])
        self.assertFalse(valuation(0.0)["valuation_input_used"])
        self.assertEqual(valuation(0.0)["forecast_horizons_applied"], [])
        self.assertTrue(valuation(0.0)["net_direction_zero"])

    def test_visible_macro_legs_preserve_independent_inputs_without_padded_credit_quotes(self):
        cutoff = datetime.fromisoformat(json.loads((ROOT / "equity/state/market_state.json").read_bytes())["as_of_cst"])
        snapshot = json.loads((ROOT / "gold/data_snapshot.json").read_bytes())
        day = (cutoff.date() - timedelta(days=1)).isoformat()
        received = (cutoff - timedelta(minutes=1)).isoformat()
        after = (cutoff + timedelta(microseconds=1)).isoformat()
        snapshot.update({
            "hy_oas_bp": 0, "hy_oas_observation_date": day, "hy_oas_received_at": received,
            "hy_oas_source": "https://fred.stlouisfed.org/series/BAMLH0A0HYM2",
            "ccc_oas_bp": 1500, "ccc_oas_observation_date": day, "ccc_oas_received_at": after,
            "ccc_oas_source": "https://fred.stlouisfed.org/series/BAMLH0A3HYC",
            "us_initial_claims_observation_date": day, "us_initial_claims_received_at": received,
            "us_initial_claims_source": CLAIMS, "us_initial_claims_k": 181,
            "coreweave_cds_bp": 9999, "move_index_close": 9999, "us_core_pce_oct_yoy_pct": 9999,
        })
        fixed = extract_fixed_income_signals(ROOT, gold_snapshot_override=snapshot)
        data = fixed["macro_snapshot"]
        self.assertEqual(data["hy_oas_bp"], 0.0)
        self.assertEqual(data["initial_claims_k"], 181)
        for key in ("ccc_oas_bp", "coreweave_cds_bp", "move_index", "core_pce_yoy_pct"):
            self.assertIsNone(data[key])
        self.assertEqual(fixed["raw_intensities"]["US_MOVE_CONVEXITY_STRESS"], 0.0)
        snapshot["ccc_oas_received_at"] = cutoff.isoformat()
        same_cutoff = extract_fixed_income_signals(ROOT, gold_snapshot_override=snapshot)
        self.assertEqual(same_cutoff["macro_snapshot"]["ccc_oas_bp"], 1500)
        self.assertGreater(same_cutoff["raw_intensities"]["US_MOVE_CONVEXITY_STRESS"], 0.0)

    def test_missing_spot_and_fx_leave_independent_commodity_cones_and_costs(self):
        original = build_commodity_causal_state(ROOT)
        missing = deepcopy(original)
        for key in ("spot_gold_live_usd", "spot_gold_ny_close_usd", "sge_au9999_day_rmb", "fair_value_usd"):
            missing["_gold_snap"].pop(key, None)
        prices = missing["_stitched"]["stitched_benchmarks"]
        prices["cmd_XAU"] = []
        prices["cmd_Au9999"] = []
        missing["fx_outlook"]["usd_cny_spot"] = None
        with patch.object(commodity_valuation, "build_commodity_causal_state", return_value=missing):
            result = commodity_valuation.evaluate_commodities_panoramic(ROOT, include_backtest=False)
        gold = result["layer1_gold_valuation_and_policy"]
        self.assertIsNone(gold["spot_usd"])
        self.assertIsNone(gold["sge_au9999_rmb"])
        self.assertIsNone(gold["unbiased_valuation"]["usd_gold_base_mispricing_pct"])
        markets = {row["id"]: row for row in result["benchmarks"]}
        self.assertIsNone(markets["cmd_CU0"]["valuation"]["adjusted_mispricing_pct"])
        self.assertIsNotNone(markets["cmd_CU0"]["cones"]["5d"])
        self.assertIsNotNone(markets["cmd_HG"]["valuation"]["adjusted_mispricing_pct"])
        fund = next(row for row in result["etfs"] if row["code"] == "518880")
        self.assertFalse(fund["new_buy_allowed"])
        self.assertIsNone(fund["valuation"]["adjusted_mispricing_pct"])
        self.assertIsNone(fund["annual_carry_drag"]["net_carry_ann_pct"])
        self.assertLess(fund["annual_carry_drag"]["carry_before_fx_ann_pct"], 0)

    def test_xlre_keeps_equity_price_risk_without_inventing_bond_or_tax_inputs(self):
        result = evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        fund = result["layer3_etf_universe"]["etfs"]["XLRE"]
        self.assertEqual(fund["valuation_method"], "reit_equity_price_risk_reference")
        for key in ("live_ytm_gross_pct", "modified_duration", "dv01_per_10k", "net_carry_roll_1y_pct",
                    "tax_drag_pct", "expected_return_20d_pct", "shock_plus25bp_instant_price_pct"):
            self.assertIsNone(fund[key])
        self.assertEqual(fund["cone_basis"], "historical_price_risk_zero_drift_reference")
        self.assertEqual(fund["empirical_rate_beta_unit"], "percent_price_return_per_basis_point")
        self.assertNotIn("empirical_duration_y", fund["empirical_rate_stats"])
        reit = result["layer4_cb_reit_repo"]["us_reit_xlre"]
        self.assertIsNone(reit["affo_yield_est_pct"])
        self.assertIsNone(reit["after_tax_wht_pct"])

    def test_us_curve_anchor_separates_official_series_date_and_fallback(self):
        cutoff = datetime.fromisoformat(json.loads((ROOT / "equity/state/market_state.json").read_bytes())["as_of_cst"])
        gold = json.loads((ROOT / "gold/data_snapshot.json").read_bytes())
        gold_at = datetime.strptime(gold["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        ny_day = gold_at.astimezone(ZoneInfo("America/New_York")).date()
        past = (ny_day - timedelta(days=1)).isoformat()
        earlier = (ny_day - timedelta(days=2)).isoformat()
        gold.pop("us_nominal_treasury_received_at", None)
        gold.pop("dfii10_treasury_received_at", None)
        treasury = "https://home.treasury.gov/api/rates/"
        nominal = treasury + "daily_treasury_yield_curve/current.json"
        real = treasury + "daily_treasury_real_yield_curve/current.json"
        gold.update(us2y_treasury_official_pct=4.86, us_nominal_treasury_observation_date=past,
                    us_nominal_treasury_source=nominal, dfii10_live_pct=2.91, dfii10_treasury_date=past,
                    dfii10_treasury_source=real)
        archive = {"series": {"us_2Y": {earlier: 4.69}, "tips_10Y": {earlier: 2.79}}}

        def run(snapshot, rates=archive):
            return extract_fixed_income_signals(ROOT, gold_snapshot_override=snapshot, rates_obs=rates)

        valid = run(gold)
        recorded = valid["curve_anchor_sources"]["us_2Y"]["snapshot_observation"]
        self.assertEqual(recorded, {"basis": "edition_snapshot_reference", "observed_on": past,
                                   "url": nominal, "yield_pct": 4.86})
        self.assertEqual(valid["curve_anchor_sources"]["tips_10Y"]["snapshot_observation"]["url"], real)
        for fields in ({"us_nominal_treasury_source": real},
                       {"us_nominal_treasury_observation_date": ny_day.isoformat()},
                       {"us_nominal_treasury_observation_date": cutoff.date().isoformat()},
                       {"us_nominal_treasury_observation_date": None}):
            rejected = run({**gold, **fields})
            self.assertEqual(rejected["macro_snapshot"]["us2y_pct"], 4.69)
            self.assertEqual(rejected["curve_anchor_sources"]["us_2Y"], {"basis": "archive"})
            self.assertEqual(rejected["macro_snapshot"]["dfii10_pct"], 2.91)
        rejected = run({**gold, "us_nominal_treasury_observation_date": earlier},
                       {"series": {"us_2Y": {past: 4.89}}})
        self.assertEqual(rejected["macro_snapshot"]["us2y_pct"], 4.89)
        self.assertEqual(rejected["curve_anchor_sources"]["us_2Y"], {"basis": "archive"})

    def test_holder_election_options_require_the_bonds_original_and_separate_dates(self):
        heading = "镇洋转债承继安排的公告"
        summary = "回购请求权申报期间为2026年12月4日至12月10日(交易日);还本付息申报期间为2026年12月17日至12月23日(交易日)。"
        source_text = (f"证券代码:603213 转债代码:113681 {heading}。{summary} "
                       "回购请求权对应价格为118.36 元/张，本金和利息合计100.79 元/张。")
        options = _holder_election_windows(source_text, "113681", "603213")
        self.assertEqual([item["announced_gross_rmb_per_bond"] for item in options], [118.36, 100.79])
        self.assertEqual(_holder_election_windows(source_text, "113680", "603213"), [])
        self.assertEqual(_holder_election_windows(source_text.replace(heading, "异议股东现金选择权公告"), "113681", "603213"), [])
        record = {"event_id": "bond-holder-113681", "revision": 1, "headline": heading, "summary": summary,
                  "source_kind": "exchange", "source_url": "https://big5.sse.com.cn/site/cht/www.sse.com.cn/"
                  "disclosure/listedinfo/announcement/c/new/2026-11-27/603213_20261127_VPZT.pdf",
                  "published_at": "2026-11-27T23:59:59+08:00", "source_publication_precision": "day",
                  "received_at": "2026-12-04T02:02:47+08:00", "status": "confirmed", "affected_markets": ["rates"],
                  "indicator": "cn_convertible_holder_election", "bond_code": "113681", "issuer_code": "603213"}
        raw = b"%PDF-synthetic-test-asset"
        path, packet = news_materials.encode_material(raw, {"url": record["source_url"], "received_at": record["received_at"],
                                                             "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw)}, media="pdf")
        verified_at = "2026-12-04T02:08:00+08:00"
        material = {"schema_version": 1, "verified_at": verified_at, "documents": [
            {"role": "primary", "receipt_sha256": path.stem, "quote": summary},
        ]}
        material["binding_sha256"] = news_materials.binding_sha256(record, material)
        calendar = {"event_records": [{**record, "material": material}]}
        with patch.object(news_materials, "read_material", return_value=packet), patch.object(news_materials, "_source_text", return_value=source_text):
            self.assertEqual(confirmed_convertible_elections(ROOT, calendar, "2026-12-04T02:07:59.999999+08:00"), [])
            windows = confirmed_convertible_elections(ROOT, calendar, verified_at)
            self.assertEqual([row["status"] for row in windows], ["within_announced_dates", "scheduled"])
            self.assertEqual([row["kind"] for row in confirmed_convertible_elections(ROOT, calendar, "2026-12-11T07:00:00+08:00")],
                             ["principal_interest"])
            self.assertEqual(confirmed_convertible_elections(ROOT, calendar, "2026-12-24T07:00:00+08:00"), [])
        with patch.object(news_materials, "read_material", return_value=packet + b"tampered"):
            self.assertEqual(confirmed_convertible_elections(ROOT, calendar, verified_at), [])

    def test_old_channel_and_market_text_cannot_move_current_non_equity_model(self):
        before = extract_fixed_income_signals(ROOT)
        commodity_before = build_commodity_causal_state(ROOT)
        read_text = Path.read_text

        def stale_values(path, *args, **kwargs):
            text = read_text(path, *args, **kwargs)
            if path == ROOT / "gold/data_snapshot.json":
                snapshot = json.loads(text)
                snapshot.update(srf_usd_b=1000, fed_dec_hike_prob="99%", ecb_dec_hike_prob="99%",
                                boe_dec_hike_prob="99%", boj_dec_hike_prob="99%")
                return json.dumps(snapshot)
            if path == ROOT / "equity/state/multi_asset_channels.json":
                catalogue = json.loads(text)
                for item in catalogue["channels"]:
                    if item["id"] == "c_reits":
                        item["liquidity"] = "日成交仅981亿（换手98%）；住宅95%。"
                    elif item["id"] == "convertible_bonds":
                        item["summary"] = "中位价 200 元。"
                return json.dumps(catalogue)
            return text

        with patch.object(Path, "read_text", stale_values):
            fixed = evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
            commodity = build_commodity_causal_state(ROOT)
        self.assertEqual(fixed["factor_graph"]["node_states"], before["node_states"])
        self.assertEqual(commodity["node_raw_intensities"], commodity_before["node_raw_intensities"])
        self.assertEqual(commodity["gold_policy"], commodity_before["gold_policy"])
        self.assertTrue(all(value is None for value in commodity["g4_hike_probs"].values()))
        snapshot = fixed["factor_graph"]["macro_snapshot"]
        self.assertIsNone(snapshot["srf_usd_b"])
        self.assertIsNone(snapshot["fed_dec_hike_prob_pct"])
        reit = fixed["layer4_cb_reit_repo"]["c_reits"]
        self.assertIsNone(reit["daily_turnover_pct"])
        self.assertIsNone(reit["daily_volume_100m_rmb"])
        self.assertIsNone(reit["route_to_otc_index_funds"])
        retail = evaluate_all_12_channels(ROOT)["channels"]["c_reits"]
        self.assertIsNone(retail["actuarial_metrics"]["route_to_otc_index_funds"])
        self.assertTrue(all(row["score_contribution"] != 0 for row in retail["top_3_causal_drivers"]))
        self.assertNotIn("CN_REIT_FUNDAMENTAL_SUPPLY",
                         {row["node_id"] for row in retail["top_3_causal_drivers"]})

    def test_commodity_policy_omits_a_missing_or_unreconciled_rate_pair(self):
        read_text = Path.read_text
        snapshot_path = ROOT / "gold/data_snapshot.json"
        for spread, other_day in ((None, None), (9999, None), (95, "2999-01-01")):
            def unmatched(path, *args, **kwargs):
                text = read_text(path, *args, **kwargs)
                if path != snapshot_path:
                    return text
                snapshot = json.loads(text)
                snapshot["spread_2y_ff_bp"] = spread
                if other_day:
                    snapshot["us2y_effr_observation_date"] = other_day
                return json.dumps(snapshot)

            with self.subTest(spread=spread, other_day=other_day), patch.object(Path, "read_text", unmatched):
                state = build_commodity_causal_state(ROOT)
                fixed = extract_fixed_income_signals(ROOT, rates_obs={})
            self.assertIsNone(state["same_date_us2y_effr_spread_bp"])
            self.assertIsNone(fixed["macro_snapshot"]["spread_2y_ff_bp"])
            self.assertFalse(state["gold_policy"]["new_buy_allowed"])
            evidence = next((row["evidence_zh"] for row in state["active_nodes"]
                             if row["node_id"] == "G4_CB_RATE_PATH_DXY"), "")
            self.assertNotIn("+81bp", evidence)

    def test_treasury_observations_need_recorded_dates_and_funding_legs_need_the_same_date(self):
        snapshot_path = ROOT / "gold/data_snapshot.json"
        read_text = Path.read_text
        current_day = datetime.fromisoformat(json.loads((ROOT / "equity/state/market_state.json").read_bytes())["as_of_cst"]).date()
        earlier = (current_day - timedelta(days=1)).isoformat()
        much_earlier = (current_day - timedelta(days=2)).isoformat()
        node = "US_TREASURY_SUPPLY_AUCTION"

        def override_for(auction_day, rrp_day):
            def override(path, *args, **kwargs):
                text = read_text(path, *args, **kwargs)
                if path != snapshot_path:
                    return text
                snapshot = json.loads(text)
                snapshot.update({
                    "us_7y_auction_tail_bp": 1.0, "us_7y_auction_btc": 2.43,
                    "us_7y_auction_indirects_pct": 58.2, "us_7y_auction_observation_date": auction_day,
                    "tga_usd_b": 942.107, "tga_observation_date": earlier,
                    "on_rrp_usd_m": 0.0, "on_rrp_observation_date": rrp_day,
                })
                return json.dumps(snapshot)
            return override

        with patch.object(Path, "read_text", override_for(None, None)):
            unverified = extract_fixed_income_signals(ROOT)
            commodity = build_commodity_causal_state(ROOT)
        self.assertIsNone(unverified["macro_snapshot"]["us_7y_btc"])
        self.assertIsNone(unverified["macro_snapshot"]["on_rrp_usd_m"])
        self.assertEqual(unverified["raw_intensities"][node], 0.0)
        reserve = next((row["evidence_zh"] for row in commodity["active_nodes"]
                        if row["node_id"] == "GOLD_CB_STRUCTURAL_BID"), "")
        self.assertNotIn("间接认购 58.2%", reserve)

        with patch.object(Path, "read_text", override_for(earlier, much_earlier)):
            auction = extract_fixed_income_signals(ROOT)
        with patch.object(Path, "read_text", override_for(earlier, earlier)):
            both = extract_fixed_income_signals(ROOT)
        self.assertEqual(both["macro_snapshot"]["on_rrp_usd_m"], 0.0)
        auction_score = 1 / 1.5 + (2.55 - 2.43) * 2 + (65 - 58.2) / 18
        self.assertAlmostEqual(auction["raw_intensities"][node], round(auction_score, 4))
        self.assertAlmostEqual(both["raw_intensities"][node], min(1.6, auction_score + 0.35))

    def test_ecb_reference_fx_spot_is_dated_context_and_does_not_imply_repatriation(self):
        snapshot = json.loads((ROOT / "gold/data_snapshot.json").read_bytes())
        day = (date.fromisoformat(snapshot["as_of_short"][:10]) - timedelta(days=1)).isoformat()
        source = ("https://data-api.ecb.europa.eu/service/data/EXR/D.USD+JPY.EUR.SP00.A"
                  f"?startPeriod={day}&endPeriod={day}&format=csvdata")
        snapshot.update(usd_jpy=161.36, usd_jpy_live=500, usd_jpy_reference_date=day,
                        usd_jpy_reference_source=source)

        valid = extract_fixed_income_signals(ROOT, gold_snapshot_override=snapshot)
        context = valid["macro_snapshot"]
        self.assertEqual(context["usdjpy"], 161.36)
        self.assertEqual(context["usdjpy_reference_date"], day)
        self.assertEqual(context["usdjpy_reference_source"], source)
        node = "GLOBAL_FOREIGN_TIC_BOJ_REPAT"
        self.assertEqual(valid["raw_intensities"][node], 0.0)

        snapshot["usd_jpy_reference_source"] = source.replace("data-api.ecb.europa.eu", "example.com")
        spoofed = extract_fixed_income_signals(ROOT, gold_snapshot_override=snapshot)
        self.assertIsNone(spoofed["macro_snapshot"]["usdjpy"])
        self.assertEqual(spoofed["raw_intensities"][node], 0.0)

    def test_reit_notice_keeps_record_ex_and_payment_dates_separate(self):
        doc = {
            "name": "南方润泽数据中心REIT分红公告",
            "date": "2026-11-26",
            "url": "https://static.cninfo.com.cn/finalpage/2026-11-26/1225687850.PDF",
            "document_sha256": "11f77c7ef75dc6aa5a57f24223a3aab5f58152b199f9fef5e389e147934bec2e",
            "facts": {"per_ten": 0.533, "register": "2026-11-30", "on_ex": "2026-12-01", "on_pay": "2026-12-03"},
        }
        self.assertIsNone(runze_distribution_notice(doc, date(2026, 11, 25)))
        notice = runze_distribution_notice(doc, date(2026, 12, 3))
        self.assertEqual(notice["per_ten_units_rmb"], 0.533)
        self.assertEqual((notice["record_on"], notice["listed_ex_date"], notice["listed_payment_scheduled_on"]),
                         ("2026-11-30", "2026-12-01", "2026-12-03"))
        for corrupted in ({**doc, "document_sha256": "0" * 64}, {**doc, "url": "https://example.invalid/fund.pdf"},
                          {**doc, "facts": {**doc["facts"], "on_pay": "2026-11-29"}}):
            self.assertIsNone(runze_distribution_notice(corrupted, date(2026, 12, 3)))

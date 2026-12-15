import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from scripts.models_v2 import channel_scorer_v2
from scripts.models_v2 import commodity_state_engine, commodity_valuation
from scripts.models_v2.channel_scorer_v2 import evaluate_all_12_channels
from scripts.models_v2.etf_inventory_helper import fund_execution_status
from scripts.models_v2.fixed_income_factor_graph import extract_fixed_income_signals
from scripts.models_v2.fixed_income_factor_graph import load_non_equity_products_at
from scripts.models_v2.fixed_income_valuation import evaluate_fixed_income_panoramic
from scripts import non_equity_funds
from scripts.gir_core.cas import read_cas_json
from scripts.non_equity_funds import szse_fund_url
from scripts.non_equity_products import DIR, FX_URL
from scripts.site_builder.global_all_asset_panel import render_channel_live_score_banner


ROOT = Path(__file__).resolve().parents[1]


def fund_row(code, close, day):
    exchange, suffix = ("sz", "SZ") if code.startswith("1") else ("sh", "SS")
    received = f"{day}T15:15:00+08:00"
    noon = int(datetime.fromisoformat(f"{day}T12:00:00+08:00").timestamp())
    return {
        "code": code, "day": day, "channel": "境内场内", "currency": "CNY",
        "close": close, "quality": "双渠道收盘相符", "tradable": True,
        "quote_received_at": received,
        "price_sources": [
            {"url": f"https://qt.gtimg.cn/q={exchange}{code}", "response_sha256": "a" * 64,
             "received_at": f"{day}T15:10:00+08:00"},
            {"url": (f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{suffix}"
                     f"?interval=1d&period1={noon - 43200}&period2={noon + 43200}"),
             "response_sha256": "b" * 64, "received_at": f"{day}T15:11:00+08:00"},
        ],
        "nav": 1.0, "last_nav_date": day,
        "nav_sources": [{"url": f"https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode={code}",
                         "observation_date": day, "received_at": f"{day}T15:15:00+08:00", "response_sha256": "c" * 64}],
    }


class ChannelEvidenceGatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixed_income = evaluate_fixed_income_panoramic(ROOT, include_backtest=False)

    def score(self, *, profile=None, inventory=None, fixed_income=None):
        return evaluate_all_12_channels(ROOT, fi_result=fixed_income or self.fixed_income,
                                        user_profile=profile, etf_inventory_override=inventory)

    def test_late_product_packet_does_not_overwrite_last_receipt(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / DIR
            folder.mkdir(parents=True)

            def store(stamp, bid, received):
                name = f"observations-20261202T{stamp.replace(':', '')}500000.json"
                ask = round(bid + 0.01, 2)
                original = ("<table><tr><th>货币名称</th><th>现汇买入价</th><th>现汇卖出价</th><th>发布日期</th></tr>"
                            f"<tr><td>美元</td><td>{bid * 100:.2f}</td><td>{ask * 100:.2f}</td>"
                            "<td>2026/12/02 18:20:00</td></tr></table>")
                data = {
                    "schema": 1, "as_of": "2026-12-02", "captured_at": f"2026-12-02T{stamp}+08:00",
                    "feeds": {"fx": {"url": FX_URL, "raw_sha256": hashlib.sha256(original.encode()).hexdigest(),
                                     "received_at": received, "text": original,
                                     "data": {"bid": bid, "ask": ask,
                                              "stamp": "2026-12-02T18:20:00+08:00"}}},
                }
                raw = json.dumps(data).encode()
                (folder / name).write_bytes(raw)
                return {"file": name, "sha256": hashlib.sha256(raw).hexdigest()}

            store("18:25:00", 6.65, "2026-12-02T18:22:00+08:00")
            latest = store("18:33:00", 7.0, "2026-12-02T18:40:00+08:00")
            (folder / "latest.json").write_text(json.dumps(latest))
            prior = load_non_equity_products_at(root, "2026-12-02T18:33:00.499999+08:00")
            self.assertEqual(prior["feeds"]["fx"]["data"]["bid"], 6.65)
            current = load_non_equity_products_at(root, "2026-12-02T18:33:00.500000+08:00")
            self.assertNotIn("fx", current["feeds"])
            (folder / latest["file"]).write_text("{}")
            recovered = load_non_equity_products_at(root, "2026-12-02T18:34:00+08:00")
            self.assertEqual(recovered["feeds"]["fx"]["data"]["bid"], 6.65)

    def _latest_a_share_session(self):
        market_state = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        cutoff_dt = datetime.fromisoformat(market_state["as_of_cst"])
        target_day = non_equity_funds.target("a-share", cutoff_dt, market_state.get("calendar_overrides") or [])
        return cutoff_dt, target_day

    def test_verified_fund_comparison_before_threshold_and_trade_checks(self):
        cutoff_dt, day = self._latest_a_share_session()
        late_received = (cutoff_dt + timedelta(minutes=1)).isoformat()
        open_confirmed = {"status": "open_confirmed", "secondary_status": "open_confirmed", "open_verified": True}
        suspended = {"status": "suspension_recorded", "secondary_status": "suspended", "open_verified": False}
        unverified = {
            "status": "unverified_no_halt_notice",
            "secondary_status": "unverified_no_halt_notice",
            "open_verified": False,
        }
        for channel, code in (("qdii_mrf", "513800"),):
            for close, changes, secondary_state, accepted, blocked, expected_badge in (
                (1.019999, {}, open_confirmed, True, None, False),
                (1.02, {}, open_confirmed, False, "avoid_high_premium", False),
                (1.02004, {}, open_confirmed, False, "avoid_high_premium", False),
                (0.5, {}, open_confirmed, False, "review_trading", False),
                (1.0, {"suspended": True}, open_confirmed, False, "pending_nav", False),
                (1.0, {}, suspended, False, "suspended", False),
                (1.0, {}, unverified, True, None, True),
                (1.0, {"quote_received_at": late_received}, open_confirmed, False, "pending_nav", False),
                (1.0, {"premium_observation": {}, "nav": 1.0, "last_nav_date": "2026-11-20"}, open_confirmed, False, "pending_nav", False),
            ):
                with self.subTest(code=code, close=close, changes=changes, secondary=secondary_state["secondary_status"]):
                    row = {**fund_row(code, close, day), **changes}
                    states = {"secondary_trading": dict(secondary_state),
                              "primary_creation_redemption": {"status": "enabled"}}
                    with patch.object(fund_execution_status, "resolve", return_value=states):
                        result = self.score(inventory={code: row})["channels"][channel]
                    rec = next((p for p in result["recommended_products"] if p["code"] == code), None)
                    self.assertEqual(rec is not None, accepted)
                    if rec is not None:
                        self.assertEqual(rec["secondary_status"], secondary_state["secondary_status"])
                        self.assertEqual("trading_status_badge" in rec, expected_badge)
                    if blocked:
                        product = next(p for p in result["blocked_products"] if p["code"] == code)
                        self.assertEqual(product["status"], blocked)
                    self.assertIsNone(result["sub_tracks"]["otc_direct_and_non_us_low_prem"]["score"])
                    self.assertEqual(result["sub_tracks"]["on_exchange_non_us_qdii"]["score"] is not None, accepted)
        code = "159980"
        result = self.score(inventory={code: fund_row(code, 1.02, day)})["channels"]["commodity_etfs"]
        product = next(p for p in result["blocked_products"] if p["code"] == code)
        self.assertEqual(product["status"], "pending_nav")
        self.assertIsNone(product["premium_pct"])

    def test_blocked_us_fund_does_not_change_score_of_eligible_fund(self):
        _, day = self._latest_a_share_session()
        eligible = fund_row("513300", 1.01, day)
        blocked = fund_row("159509", 1.08, day)
        blocked["nav_sources"][0].update(
            url="https://www.igwfmc.com/main/jjcp/product.html",
            nav_identity={"code": "159509", "currency": "CNY", "observation_date": day,
                          "field": "issuer_unit_nav", "value": 1.0},
        )
        states = {"secondary_trading": {"open_verified": True},
                  "primary_creation_redemption": {"status": "unknown"}}
        with patch.object(fund_execution_status, "resolve", return_value=states):
            before = self.score(inventory={"513300": eligible})["channels"]["qdii_mrf"]
            after = self.score(inventory={"513300": eligible, "159509": blocked})["channels"]["qdii_mrf"]
            unavailable = self.score(inventory={})["channels"]["qdii_mrf"]

        for item in (before, after):
            self.assertEqual((item["score"], item["lamp"]), (55.0, "blue"))
            self.assertEqual(item["sub_tracks"]["on_exchange_us_qdii"]["score"], 55.0)
            self.assertEqual(item["sub_tracks"]["on_exchange_us_qdii"]["lamp"], "blue")
            self.assertEqual([fund["code"] for fund in item["recommended_products"]], ["513300"])
        refused = next(fund for fund in after["blocked_products"] if fund["code"] == "159509")
        self.assertAlmostEqual(refused["premium_pct"], 8.0)
        self.assertEqual((refused["status"], refused["lamp"]), ("avoid_high_premium", "red"))
        self.assertIsNone(unavailable["score"])
        self.assertEqual(unavailable["recommended_products"], [])
        self.assertEqual(unavailable["sub_tracks"]["on_exchange_us_qdii"],
                         {"score": None, "lamp": "red", "nav_unverified": True})

    def test_commodity_fund_requires_independent_secondary_trading_evidence(self):
        market_state = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        cutoff_dt = datetime.fromisoformat(market_state["as_of_cst"])
        target_day = non_equity_funds.target("a-share", cutoff_dt, market_state.get("calendar_overrides") or [])
        code = "159980"
        priced = fund_row(code, 1.01, target_day)
        priced["quote_received_at"] = f"{target_day}T15:05:00+08:00"
        for src in priced["price_sources"]:
            src["received_at"] = f"{target_day}T15:04:00+08:00"
        priced["nav_sources"][0].update(
            url=szse_fund_url(code, "1785_child"),
            received_at=f"{target_day}T15:05:00+08:00",
            nav_identity={"code": code, "currency": "CNY", "observation_date": target_day,
                          "field": "nav_per_share", "value": 1.0},
        )

        def run():
            result = commodity_valuation.evaluate_commodities_panoramic(ROOT, include_backtest=False)
            fund = next(row for row in result["etfs"] if row["code"] == code)
            silver = next(row for row in result["etfs"] if row["code"] == "161226")
            self.assertFalse(silver["new_buy_allowed"])
            if result["gold_locked"]:
                self.assertTrue(all(not row["new_buy_allowed"] for row in result["etfs"] if row["asset_class"] == "gold"))
            self.assertAlmostEqual(fund["premium_pct"], 1.0)
            return fund

        with TemporaryDirectory() as tmp_dir, patch.object(
            commodity_state_engine, "load_commodity_edition_inventory", return_value={code: priced}
        ):
            # Deterministic post-15:00 SZSE kline shard pinned to a known trading session (immune to 07:30 morning clock).
            tmp_root = Path(tmp_dir)
            pinned_day = "2026-12-03"
            pinned_cutoff = "2026-12-03T18:00:00+08:00"
            kline_dir = tmp_root / "equity" / "state" / "klines"
            kline_dir.mkdir(parents=True)
            (kline_dir / "etfs_onshore.json").write_text(json.dumps({
                "generated_at_cst": f"{pinned_day}T15:30:00+08:00",
                "series": {f"etf_{code}": {"bars": [[pinned_day, 1.0, 1.02, 0.99, 1.01, 250000]]}},
            }), encoding="utf-8")
            orig_enrich = fund_execution_status.enrich_execution_evidence
            with patch.object(
                fund_execution_status,
                "enrich_execution_evidence",
                side_effect=lambda _repo, c, ev, _cutoff, **kw: orig_enrich(
                    tmp_root, c, ev, pinned_cutoff, session_day=pinned_day
                ),
            ):
                # Verified SZSE kline volume + 0 halt notices resolves to open_confirmed (no permanent deadlock).
                confirmed = run()
            self.assertTrue(confirmed["new_buy_allowed"])
            self.assertEqual(confirmed["execution_evidence"]["secondary_trading"]["secondary_status"], "open_confirmed")
            self.assertTrue(confirmed["execution_evidence"]["secondary_trading"]["open_verified"])
            self.assertGreater(confirmed["execution_evidence"]["secondary_trading"]["kline_volume"], 0)

            # Recorded suspension strictly blocks trading.
            execution = {"status": "receipt_present", "primary_creation_redemption": {"status": "documented"},
                         "secondary_trading": {"status": "suspension_recorded", "secondary_status": "suspended",
                                               "open_verified": False},
                         "retail_sales": {"status": "not_verified"}}
            with patch.object(commodity_valuation, "fund_execution_evidence", return_value=execution):
                halted = run()
                self.assertFalse(halted["new_buy_allowed"])
                self.assertEqual((halted["target_new_tranche_pct"], halted["risk_parity_max_weight"]), (0.0, 0.0))
                self.assertIn("停牌", halted["action_status_zh"])

                # Unverified secondary trading without a halt notice is badged rather than permanently deadlocked.
                execution["secondary_trading"] = {"status": "unknown", "open_verified": False}
                unverified = run()
                self.assertTrue(unverified["new_buy_allowed"])
                self.assertEqual(
                    unverified["execution_evidence"]["secondary_trading"]["secondary_status"],
                    "unverified_no_halt_notice",
                )
                self.assertIn("未见停牌·成交待核", unverified["action_status_zh"])

                # Explicitly open_confirmed clears the unverified badge.
                execution["primary_creation_redemption"] = {"status": "unknown"}
                execution["secondary_trading"] = {"status": "open", "open_verified": True}
                allowed = run()
                self.assertTrue(allowed["new_buy_allowed"])
                self.assertNotIn("成交待核", allowed["action_status_zh"])
                self.assertIsNone(allowed["target_new_tranche_pct"])
                self.assertEqual(allowed["execution_evidence"]["retail_sales"]["status"], "not_verified")

    def test_tax_savings_cross_a_bracket_and_zero_years_have_no_result(self):
        actual = self.score(profile={"annual_taxable_income_rmb": 150000, "marginal_tax_pct": 20})
        pension = actual["channels"]["tax_advantaged_accounts"]
        eet = pension["actuarial_metrics"]["eet_result"]
        self.assertEqual(eet["annual_tax_saved_rmb"], 1800.0)
        self.assertEqual(eet["tax_basis"], "annual_comprehensive_income")
        self.assertNotIn("annual_taxable_income_rmb", actual["user_profile"])
        self.assertEqual(pension["recommended_products"], [])
        zero = self.score(profile={"years_to_retire": 0})["channels"]["tax_advantaged_accounts"]
        self.assertIsNone(zero["score"])
        self.assertIsNone(zero["actuarial_metrics"]["eet_result"]["annual_tax_saved_rmb"])
        self.assertIsNone(zero["actuarial_metrics"]["eet_result"]["effective_after_tax_cagr_pct"])
        for invalid in ({"marginal_tax_pct": 100}, {"years_to_retire": -1}, {"years_to_retire": 3.5}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.score(profile=invalid)

    def test_missing_data_and_assumptions_are_visible_in_channel_outputs(self):
        result = self.score(profile={"horizon_years": 7.5, "fund_hold_days": 60})
        channels = result["channels"]
        html = render_channel_live_score_banner("reverse_repo", {"global_all_assets": {"channel_scores_12": result}})
        self.assertIn("511360 折溢价待核", html)
        self.assertNotIn("+0.00%", html)
        self.assertTrue(channels["savings_insurance"]["hard_locked"])
        self.assertEqual(channels["savings_insurance"]["recommended_products"], [])
        self.assertIsNone(channels["bonds"]["actuarial_metrics"]["mortgage_prepay_hurdle"])
        funds = channels["funds_wm"]["actuarial_metrics"]
        self.assertIsNone(funds["wmp_break_par_pct"])
        self.assertIsNone(funds["recommended_share_class"])
        self.assertEqual(funds["ac_breakeven_index_bond_1fold"]["illustrative_lower_fee_class"], "A")
        self.assertEqual(funds["ac_breakeven_active_equity_1fold"]["illustrative_lower_fee_class"], "C")

    def test_fund_share_scenarios_are_not_fund_fee_schedules(self):
        for hold_days, bond, equity in ((0, None, None), (30, "C", "C"), (60, "A", "C"), (182, "A", "A"), (366, "A", "A")):
            with self.subTest(hold_days=hold_days):
                channel = self.score(profile={"fund_hold_days": hold_days})["channels"]["funds_wm"]
                metrics = channel["actuarial_metrics"]
                self.assertIsNone(metrics["recommended_share_class"])
                self.assertEqual(channel["recommended_products"], [])
                self.assertEqual(metrics["ac_breakeven_index_bond_1fold"]["illustrative_lower_fee_class"], bond)
                self.assertEqual(metrics["ac_breakeven_active_equity_1fold"]["illustrative_lower_fee_class"], equity)

    def test_fund_inputs_respect_cutoff_and_prose_is_not_verified_wmp(self):
        import scripts.models_v2.etf_inventory_helper as inventory

        real_state = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            market_file = root / "equity/state/market_state.json"
            market_file.parent.mkdir(parents=True)
            real_state["rates_bonds_core"]["wmp_observation"] = {
                "break_par_pct": 99.0, "weekly_outflow_100m": 100000.0,
                "observed_at": "2020-01-01T00:00:00+08:00", "received_at": "2020-01-02T00:00:00+08:00",
                "source": "https://example.com/wmp", "source_sha256": "0" * 64,
            }
            market_file.write_text(json.dumps(real_state))
            with patch.object(inventory, "load_enriched_etf_inventory", return_value={}) as load:
                result = extract_fixed_income_signals(root, rates_obs={}, credit_pkt={})
            args = load.call_args.kwargs
            self.assertEqual(args["cutoff"].isoformat(), real_state["as_of_cst"])
            self.assertIsNone(result["macro_snapshot"]["wmp_break_par_pct"])
            self.assertIsNone(result["macro_snapshot"]["wmp_weekly_outflow_100m"])

    def test_late_gold_cannot_rewrite_fixed_income_curves(self):
        gold = json.loads((ROOT / "gold/data_snapshot.json").read_bytes())
        gold_at = datetime.strptime(gold["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        # Isolate the synthetic baseline from whether the live edition fetched Treasury JSON or CSV.
        gold = {
            **gold,
            "us_nominal_treasury_source": "https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json",
        }
        if (
            gold.get("us_nominal_treasury_observation_date") == gold_at.astimezone(ZoneInfo("America/New_York")).date().isoformat()
            and not gold.get("us_nominal_treasury_received_at")
        ):
            gold = {**gold, "us_nominal_treasury_received_at": gold_at.isoformat()}
        baseline = extract_fixed_income_signals(ROOT, gold_snapshot_override=gold)
        cutoff = datetime.fromisoformat(baseline["input_cutoff_cst"])
        delayed = {**gold, "as_of_short": (cutoff + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M"),
                   "us2y_pct": 9.0, "hy_oas_bp": 999.0}
        result = extract_fixed_income_signals(ROOT, gold_snapshot_override=delayed)
        self.assertEqual(baseline["curve_anchor_sources"]["us_2Y"]["basis"], "snapshot_anchor")
        self.assertNotEqual(result["curve_anchor_sources"]["us_2Y"]["basis"], "snapshot_anchor")
        self.assertNotEqual(result["macro_snapshot"]["us2y_pct"], 9.0)
        self.assertNotEqual(result["macro_snapshot"]["hy_oas_bp"], 999.0)
        self.assertTrue(result["gold_locked"])
        read_text = Path.read_text

        def overridden_snapshot(path, *args, **kwargs):
            return json.dumps(delayed) if path == ROOT / "gold/data_snapshot.json" else read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", overridden_snapshot):
            full = evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
        self.assertEqual(full["factor_graph"]["macro_snapshot"]["us2y_pct"], result["macro_snapshot"]["us2y_pct"])
        self.assertTrue(full["gold_locked"])

    def test_commodity_roll_uses_exchange_open_interest_and_ignores_late_and_corrupt_cas(self):
        cutoff = "2026-12-02T18:33:00+08:00"
        day = datetime.fromisoformat(cutoff).date()
        folder = Path("equity/state/non_equity_commodities")
        # Keep the historical test input available even when the live pointer moves.
        historical_sha = "c4e388c1f874c49951685c04a3d8af8918c69d7a1a8e822495f5da6229b6d39f"
        payload = read_cas_json(ROOT / folder, historical_sha)
        self.assertLessEqual(datetime.fromisoformat(payload["captured_at"]), datetime.fromisoformat(cutoff))
        exchange_day = next(row for row in payload["shfe"] if row["date"] == day.isoformat())
        original = next(row for row in exchange_day["products"]["ag"] if row[0] == "2702")
        self.assertEqual(original[2:], [290812, 1284918])
        evaluate = channel_scorer_v2._evaluate_live_commodities_from_state
        result = evaluate(ROOT, day, cutoff)
        self.assertEqual(result["ag"]["front_open_interest"], 290812)
        self.assertEqual(result["ag"]["front_contract"], "2702")
        self.assertEqual(result["ag"]["momentum_input"]["basis"], "continuous_futures_proxy")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / folder).mkdir(parents=True)

            def seal(packet):
                data = json.dumps(packet, separators=(",", ":"), ensure_ascii=False).encode()
                digest = hashlib.sha256(data).hexdigest()
                (root / folder / f"{digest}.json").write_bytes(data)
                return {"sha256": digest, "captured_at": packet["captured_at"]}

            first = seal(payload)
            active = root / folder / "latest.json"
            active.write_text(json.dumps(first))
            original_scores = evaluate(root, day, cutoff)
            missing_today_curve = seal({**payload, "shfe": [row for row in payload["shfe"] if row["date"] != day.isoformat()]})
            active.write_text(json.dumps(missing_today_curve))
            proxy = evaluate(root, day, cutoff)["ag"]["momentum_input"]
            self.assertEqual(proxy["observed_on"], "2026-12-01")
            late = seal({**payload, "captured_at": "2026-12-03T12:00:00+08:00", "shfe": []})
            active.write_text(json.dumps(late))
            (root / folder / f"{missing_today_curve['sha256']}.json").unlink()
            self.assertEqual(evaluate(root, day, cutoff), original_scores)
            active.write_text(json.dumps(first))
            (root / folder / f"{first['sha256']}.json").write_text(json.dumps({**payload, "shfe": []}))
            self.assertEqual(evaluate(root, day, cutoff), {})

    def test_stale_catalogue_and_shifted_sovereign_rates_stay_scenarios(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "equity/state"
            state.mkdir(parents=True)
            (state / "multi_asset_channels.json").write_text(json.dumps({
                "edition_id": self.fixed_income["edition_id"], "as_of_date": "2018-04-03",
                "channels": [{"products": [{"code": "股份城商大额", "name": "三年3年期", "metric": "99%"}]}],
            }))
            result = evaluate_all_12_channels(root, fi_result=self.fixed_income)["channels"]["large_cds"]
            self.assertIsNone(result["score"])
            self.assertIsNone(result["actuarial_metrics"]["auto_routed_tenor"])
            self.assertEqual(result["actuarial_metrics"]["rate_inputs"]["cd_3y_top_pct"]["kind"], "assumption")
            self.assertNotIn("99.00%", result["summary_zh"])

        valuation = self.fixed_income["layer1_sovereign_curves"]
        changed = {**self.fixed_income, "layer1_sovereign_curves": {**valuation, "curve_input_evidence": {
            **valuation["curve_input_evidence"], "rows": [
                {**row, "basis": "model_shifted"} if row["series"] in ("cn_1Y", "us_1Y") else row
                for row in valuation["curve_input_evidence"]["rows"]
            ],
        }}}
        fx = self.score(fixed_income=changed)["channels"]["fx_deposits_wm"]
        metrics = fx["actuarial_metrics"]
        self.assertIsNone(fx["score"])
        self.assertIsNone(metrics["breakeven_exit_bank_bid_fx_vs_cn1y_sovereign"])
        self.assertIsNone(metrics["pure_cip_forward_1y_fx"])

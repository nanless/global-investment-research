from datetime import date, datetime, timedelta
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import equity_annual_evidence, equity_market_challenger, equity_stock_challenger as stocks
from scripts import global_satellite_replay, hk_panoramic_replay, us_panoramic_replay
from scripts.models_v2 import ashare_valuation, global_satellite_valuation as satellite
from scripts.models_v2 import hk_state_engine, hk_valuation, news_liquidity_engine
from scripts.providers.non_us_fundamentals import load_challenger_history_cache


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = "2026-12-02T18:33:00+08:00"


class EquityModelIntegrityTest(TestCase):
    def test_industry_snapshot_merges_history_and_eligible_daily_patch(self):
        document = json.loads((ROOT / "equity/state/a_share_industries.json").read_bytes())
        last, days = news_liquidity_engine.get_latest_shenwan_vintage(document, CUTOFF)
        self.assertEqual((last, len(days)), ("2026-12-01", 279))
        shocks, metrics = news_liquidity_engine.extract_sector_crowding_shocks(document, CUTOFF)
        self.assertEqual(len(metrics), 31)
        self.assertEqual(sum(map(len, shocks.values())), 3)

    def test_a_stock_quote_uses_known_original_and_keeps_corporate_action_pending(self):
        doc = stocks.reviewed_valuation_assessments(ROOT, datetime.fromisoformat(CUTOFF), market="a-share")
        self.assertEqual(len(doc), 76)
        self.assertEqual(sum(row["earnings_yield_pct"] is not None for row in doc.values()), 73)
        self.assertEqual(doc["a-share:600036"]["valuation_price"], 41.99)
        self.assertAlmostEqual(doc["a-share:600036"]["earnings_yield_pct"], 13.5747)
        self.assertEqual({key for key, row in doc.items() if row["earnings_yield_pct"] is None},
                         {"a-share:605499", "a-share:300502", "a-share:688012"})

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / stocks.valuations.DIR
            folder.mkdir(parents=True)
            earlier = {"captured_at": "2026-12-02T18:12:00+08:00"}
            late = {"captured_at": "2026-12-02T18:33:00.000001+08:00"}
            for packet in (earlier, late):
                raw = stocks.sec.encoded(packet)
                digest = stocks.sec.digest(raw)
                (folder / (digest + ".json")).write_bytes(raw)
            (folder / "latest.json").write_bytes(stocks.sec.encoded({"sha256": digest}))
            with patch.object(stocks.valuations, "reviewed_rows", return_value=[]) as read:
                self.assertEqual(stocks.reviewed_valuation_assessments(root, datetime.fromisoformat(CUTOFF)), {})
                read.assert_called_once_with(root, earlier, as_of=datetime.fromisoformat(CUTOFF))

    def test_mismatched_or_undated_valuation_is_not_coupled_to_last_bar(self):
        for assessment in (
            {"earnings_yield_pct": 10},
            {"earnings_yield_pct": 10, "valuation_price_day": "2026-12-02", "valuation_price": 10},
        ):
            report = {"stocks": [{"key": "a-share:600001", "market": "a-share", "assessment": assessment}]}
            prices = {"series": {"stk_600001": {"bars": [["2026-12-02", 12, 12, 12, 12]]}}}
            row, = ashare_valuation._evaluate_76_ashare_stocks({}, report, {}, prices, {})
            self.assertIsNone(row["stock_pe"])

    def test_old_official_valuation_does_not_attach_to_newer_quote(self):
        key = "a-share:600001"
        assessment = {"earnings_yield_pct": 10, "valuation_price_day": "2026-12-01", "valuation_price": 10}
        report = {"stocks": [{"key": key, "market": "a-share", "assessment": assessment}]}
        prices = {"series": {"stk_600001": {"bars": [["2026-12-02", 20, 20, 20, 20]]}}}
        dossiers = {"dossiers": {key: {"valuation_anchor": "PE-TTM 10倍"}}}
        row, = ashare_valuation._evaluate_76_ashare_stocks({}, report, dossiers, prices, {})
        self.assertEqual((row["close"], row["risk_price_day"]), (20, "2026-12-02"))
        self.assertEqual((row["valuation_price"], row["valuation_price_day"]), (10, "2026-12-01"))
        self.assertIsNone(row["stock_pe"])
        self.assertIsNone(row["earnings_yield_pct"])
        self.assertIn("当前盈利估值待核", row["valuation_caveat_zh"])

    def test_quote_shard_respects_receipt_and_local_close(self):
        expected = news_liquidity_engine.load_equity_model_shard(ROOT, "stocks_a.json", CUTOFF)
        self.assertEqual(expected["input_evidence"]["status"], "published_archive")
        self.assertEqual(expected["series"]["stk_600036"]["bars"][-1][0], "2026-12-01")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "equity/state/klines/stocks_us.json"
            path.parent.mkdir(parents=True)
            bar = ["2026-12-02", 1, 1, 1, 1]
            data = {"generated_at_cst": CUTOFF, "series": {"stk_AAPL": {"market": "us-stock", "bars": [bar]}}}
            path.write_text(json.dumps(data))
            selected = news_liquidity_engine.load_equity_model_shard(root, path.name, CUTOFF)
            self.assertEqual(selected["input_evidence"]["status"], "current_file")
            self.assertEqual(selected["series"]["stk_AAPL"]["bars"], [])
            data["generated_at_cst"] = "2026-12-02T18:46:05+08:00"
            path.write_text(json.dumps(data))
            unavailable = news_liquidity_engine.load_equity_model_shard(root, path.name, CUTOFF)
            self.assertEqual(unavailable["input_evidence"]["status"], "unavailable")
            self.assertEqual(unavailable["series"], {})

    def test_long_history_uses_earlier_captured_report_and_local_sessions(self):
        current = json.loads((ROOT / equity_market_challenger.REPORT).read_bytes())
        self.assertGreater(datetime.fromisoformat(current["captured_at"]), datetime.fromisoformat(CUTOFF))
        path, archived = equity_market_challenger.select_report(ROOT, CUTOFF)
        self.assertEqual(archived["captured_at"], "2026-12-02T07:09:29+00:00")
        self.assertEqual(path.name.split(".")[0], "f8189283075d9928c82510211594e1aa81f6262384b780055578c096f06e732b")
        self.assertIsNone(equity_market_challenger.select_report(ROOT, "2026-12-02T15:09:28.999999+08:00"))
        history = load_challenger_history_cache(ROOT, ("idx_hkHSI", "idx_TOPIX", "idx_NSEI"), known_at=CUTOFF)
        self.assertEqual(history["idx_hkHSI"][-1][0], "2026-12-01")
        self.assertEqual(history["idx_TOPIX"][-1][0], "2026-12-01")
        self.assertEqual(history["idx_NSEI"][-1][0], "2026-12-01")

    def test_damaged_active_history_keeps_the_complete_earlier_report(self):
        selected, archived = equity_market_challenger.select_report(ROOT, CUTOFF)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            paths = [selected, *(equity_market_challenger.part_path(ROOT, signature)
                                 for year, signature in archived["input_parts"].items() if year != "meta")]
            for original in paths:
                target = root / original.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(original, target)
            active = root / equity_market_challenger.REPORT
            active.write_bytes(b'{"captured_at":')
            expected = root / selected.relative_to(ROOT)
            self.assertEqual(equity_market_challenger.select_report(root, CUTOFF), (expected, archived))
            part = equity_market_challenger.part_path(root, archived["input_parts"]["2026"])
            part.write_bytes(b'{"targets":{}}')
            self.assertIsNone(equity_market_challenger.select_report(root, CUTOFF))

    def test_new_replay_closures_skip_the_late_history_parts(self):
        audit = json.loads((ROOT / "research/model-audits/2026-12-03-first-hk-model-replay.json").read_bytes())
        captured = datetime.fromisoformat(audit["actual_capture_at"])
        chosen, archived = equity_market_challenger.select_report(ROOT, CUTOFF)
        with hk_panoramic_replay.frozen_view(ROOT, captured.isoformat()) as (root, _):
            current = json.loads((root / equity_market_challenger.REPORT).read_bytes())
            late_part = equity_market_challenger.part_path(root, current["input_parts"]["2026"])
            early_part = equity_market_challenger.part_path(root, archived["input_parts"]["2026"])
            self.assertNotEqual(late_part, early_part)
            self.assertGreater(datetime.fromisoformat(current["captured_at"]), datetime.fromisoformat(CUTOFF))

            parts = [equity_market_challenger.part_path(ROOT, digest)
                     for year, digest in archived["input_parts"].items() if year != "meta"]
            for source in [chosen, *parts]:
                target = root / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(source, target)

            # The Hong Kong capture has the historical market, gold and shared shards.
            # Supply the two extra U.S. inputs without depending on their active pointers.
            us_stock_klines = root / us_panoramic_replay.CORE_INPUTS["us_stock_klines"]
            us_stock_klines.write_text('{"series": {}}', encoding="utf-8")
            annual_digest = "0ff1d6e9fcb8d68b2e5a79e6c0946c650923640509a67d36858f0d5a504ce40a"
            annual_archive = equity_annual_evidence.DIR / f"{annual_digest}.json"
            annual_target = root / annual_archive
            annual_target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(ROOT / annual_archive, annual_target)
            (annual_target.parent / "latest.json").write_text(json.dumps({"sha256": annual_digest}), encoding="utf-8")

            late_part.write_bytes(b'{"targets":{}}')
            for model in (hk_panoramic_replay, us_panoramic_replay, global_satellite_replay):
                with self.subTest(model=model.__name__):
                    edition, cutoff, files = model._objects(root, captured)
                    self.assertEqual(edition, "2026-12-02_1800")
                    self.assertEqual(cutoff, CUTOFF)
                    self.assertIn(equity_market_challenger.REPORT.as_posix(), files)
                    self.assertIn(chosen.relative_to(ROOT).as_posix(), files)
                    self.assertIn(early_part.relative_to(root).as_posix(), files)
                    self.assertNotIn(late_part.relative_to(root).as_posix(), files)

    def test_hk_pb_uses_book_yield_and_hstech_post_rebalance_and_cash_etf_carry(self):
        with patch.dict(hk_valuation.HK_INDEX_SECTOR_WEIGHTS, {"HSI": {"a": 0.5, "b": 0.5}}):
            sectors = {"a": {"pe": 10, "pb": 0.5}, "b": {"pe": 20, "pb": 5}}
            before = {"as_of_cst": CUTOFF}
            indices = {row["code"]: row for row in hk_valuation._evaluate_5_hk_indices(before, {}, {}, sectors)}
            self.assertEqual(indices["HSI"]["est_pb"], 0.91)
            self.assertEqual(indices["HSTECH"]["index_sector_weight_evidence"]["basis"], "published_pre_review_partial")
            after = {
                "as_of_cst": "2026-12-07T10:00:00+08:00",
                "quant_metrics": {"hibor_1m_pct": 3.27, "sofr_pct": 3.98},
            }
            indices = {row["code"]: row for row in hk_valuation._evaluate_5_hk_indices(after, {}, {}, sectors)}
            hstech = indices["HSTECH"]
            ev = hstech["index_sector_weight_evidence"]
            self.assertIn(ev["basis"], {"post_rebalance_provisional", "post_rebalance_official"})
            self.assertEqual(ev["source_file"], "equity/state/hstech_weights.json")
            self.assertIsNotNone(hstech["base_mispricing_pct"])
            self.assertIsNotNone(hstech["adjusted_mispricing_pct"])
            if ev["basis"] == "post_rebalance_provisional":
                self.assertTrue(ev["provisional"])
                self.assertIn("50股暂行权重", hstech["adjusted_status_zh"])
            etfs = {row["code"]: row for row in hk_valuation._evaluate_35_hk_etfs(after, indices, sectors, {})}
            self.assertIsNotNone(etfs["03033"]["adjusted_mispricing_pct"])
            self.assertTrue(etfs["03033"]["new_buy_allowed"])
            self.assertIsNone(etfs["03053"]["deviation_pct"])
            self.assertEqual(etfs["03053"]["valuation_basis"], "mmf_carry_and_nav_tracking")
            self.assertGreater(etfs["03053"]["carry_yield_pct"], 0.0)
            self.assertTrue(etfs["03053"]["new_buy_allowed"])
            self.assertIn("现金避风港可用", etfs["03053"]["action_status_zh"])
            # Missing HIBOR/SOFR fails closed on cash MMF sleeves instead of inventing hardcoded yields
            no_rate_etfs = {
                row["code"]: row
                for row in hk_valuation._evaluate_35_hk_etfs(
                    {"as_of_cst": "2026-12-07T10:00:00+08:00"}, indices, sectors, {}
                )
            }
            self.assertIsNone(no_rate_etfs["03053"]["carry_yield_pct"])
            self.assertFalse(no_rate_etfs["03053"]["new_buy_allowed"])
            # If hstech_weights.json is unavailable, post-rebalance still degrades fail-closed to pending.
            with patch.object(hk_valuation, "_load_hstech_weights", return_value=None):
                fallback = {row["code"]: row for row in hk_valuation._evaluate_5_hk_indices(after, {}, {}, sectors)}["HSTECH"]
                self.assertEqual(fallback["index_sector_weight_evidence"]["basis"], "post_review_weights_pending")
                self.assertIsNone(fallback["base_mispricing_pct"])
                self.assertIn("权重待核", fallback["adjusted_status_zh"])

    def test_hk_gaming_keyword_alone_does_not_imply_direction(self):
        day = date.fromisoformat(CUTOFF[:10])
        record = {"headline": "监管机构批准游戏版号", "date_cst": day.isoformat(),
                  "affected_markets": ["hk_stock"], "status": "confirmed"}
        output = hk_state_engine._classify_hk_news_and_events(
            {"policy_briefs": [record], "as_of_cst": CUTOFF}, day, cutoff=CUTOFF,
        )
        baseline = hk_state_engine._classify_hk_news_and_events({"as_of_cst": CUTOFF}, day, cutoff=CUTOFF)
        self.assertEqual(output, baseline)

    def test_india_proxy_requires_recent_rupee_conversion_and_retains_numeric_variance(self):
        start = date(2026, 10, 16)
        days = [(start + timedelta(days=i)).isoformat() for i in range(49)]

        def series(values):
            return {"bars": [[day, value, value, value, value] for day, value in zip(days, values)]}

        indexes = [100 + i * 0.2 + i * 13 % 17 for i in range(len(days))]
        indexes[-2] = indexes[-3]
        prices = series([indexes[max(0, i - 1)] / 100 for i in range(len(days))])["bars"]
        spec = next(row for row in satellite.ETF_LOOKTHROUGH_SPECS if row["code"] == "164824")
        core = {"idx_NSEI": series(indexes), "fx_USDCNY": series([7] * len(days))}
        nav = {"close": 1.0, "close_date": days[-1], "nav_fallback": 1.0,
               "nav_date": days[-3], "nav_anchor_source": "official_prior_nav_reference",
               "latest_official_reference": {"day": days[-3], "value": 1.0, "currency": "CNY",
                                             "sources": [{"url": "https://www.icbcubs.com.cn/gyrx-product/app/fund/netValue/getList?fundCode=164824"}]}}
        missing = satellite._compute_sync_inav_and_tar(spec, prices, core, nav)
        self.assertEqual(missing["proxy_coverage"], 0.0)
        self.assertIn("fx_USDINR:fx", missing["proxy_missing_legs"])
        self.assertIsNone(missing["fair_inav"])
        rates = series([100] * len(days))
        core["fx_USDINR"] = {"bars": rates["bars"][:1]}
        self.assertIsNone(satellite._compute_sync_inav_and_tar(spec, prices, core, nav)["fair_inav"])
        core["fx_USDINR"] = rates
        rates["bars"][-2][4] = 110
        result = satellite._compute_sync_inav_and_tar(spec, prices, core, nav)
        self.assertEqual(result["proxy_coverage"], 1.0)
        self.assertAlmostEqual(result["scenario_inav"], 0.9091, places=4)
        self.assertAlmostEqual(result["scenario_premium_pct"], 10.0, places=2)
        self.assertIsNone(result["fair_inav"])
        self.assertIsNone(result["sync_premium_pct"])
        self.assertIsNone(result["tar_signal"])
        self.assertTrue(result["nav_pending"])
        variance, unavailable = satellite._lookthrough_daily_variance(spec, core)
        self.assertGreater(variance, 0)
        self.assertEqual(unavailable, [])
        mixed = {**spec, "country_weights": {"IN": 0.5, "BR_LATAM": 0.5}}
        self.assertEqual(satellite._lookthrough_daily_variance(mixed, core), (None, ["BR_LATAM"]))

    def test_germany_proxy_requires_two_fx_legs_at_one_supported_time(self):
        def bars(values):
            return [[day, value, value, value, value] for day, value in values]

        spec = next(row for row in satellite.ETF_LOOKTHROUGH_SPECS if row["code"] == "159561")
        nav_day, close_day = "2026-11-30", "2026-12-02"
        local = bars([(nav_day, 1.00), (close_day, 1.02)])
        nav = {"close": 1.02, "close_date": close_day, "nav_fallback": 1.00, "nav_date": nav_day,
               "nav_anchor_source": "official_prior_nav_reference", "latest_official_reference": {
                   "day": nav_day, "value": 1.00, "currency": "CNY", "sources": [{"url": "https://www.jsfund.cn/"}],
               }}
        prior = "2026-11-27"
        core = {"idx_GDAXI": {"bars": bars([(nav_day, 100.0), ("2026-12-01", 100.0)])},
                "fx_USDCNY": {"bars": bars([(prior, 7.0), ("2026-12-01", 7.2)])},
                "fx_EURUSD": {"bars": bars([(prior, 1.1), (nav_day, 1.2)])}}
        unmatched = satellite._compute_sync_inav_and_tar(spec, local, core, nav)
        self.assertEqual(unmatched["proxy_coverage"], 0.0)
        self.assertIn("eur_cny:fx", unmatched["proxy_missing_legs"])
        self.assertIsNone(unmatched["scenario_inav"])

        core["fx_USDCNY"]["bars"].insert(1, bars([(nav_day, 7.0)])[0])
        common = satellite._compute_sync_inav_and_tar(spec, local, core, nav)
        self.assertEqual(common["proxy_fx_evidence"]["fund_close"]["eur_cny"]["day"], nav_day)
        self.assertAlmostEqual(common["scenario_inav"], 1.0909, places=4)

        for key, clock, value in (("fx_USDCNY", "14:59", 7.3), ("fx_EURUSD", "14:32", 2.0)):
            stamp = close_day + f"T{clock}:00+08:00"
            core[key]["intraday_observations"] = [{"observed_at": stamp, "received_at": stamp, "value": value}]
        different_times = satellite._compute_sync_inav_and_tar(spec, local, core, nav)
        self.assertEqual(different_times["scenario_inav"], common["scenario_inav"])
        core["fx_EURUSD"]["intraday_observations"][0].update(observed_at=close_day + "T14:58:00+08:00",
                                                            received_at=close_day + "T14:58:02+08:00", value=1.2)
        timely = satellite._compute_sync_inav_and_tar(spec, local, core, nav)
        self.assertEqual(timely["proxy_fx_evidence"]["fund_close"]["eur_cny"]["basis"], "matched_near_close")
        self.assertAlmostEqual(timely["scenario_inav"], 1.1377, places=4)
        self.assertIsNone(timely["sync_premium_pct"])

        for key in ("fx_USDCNY", "fx_EURUSD"):
            core[key] = {"bars": bars([("2026-12-01", 7.2 if key == "fx_USDCNY" else 1.2)])}
        no_anchor = satellite._compute_sync_inav_and_tar(spec, local, core, nav)
        self.assertEqual(no_anchor["proxy_endpoint_coverage"]["fund_close"]["coverage"], 1.0)
        self.assertEqual(no_anchor["proxy_endpoint_coverage"]["nav_anchor"], {"coverage": 0.0, "missing_legs": ["eur_cny:fx"]})
        self.assertEqual(no_anchor["proxy_coverage"], 0.0)
        self.assertEqual(no_anchor["proxy_missing_legs"], ["eur_cny:fx"])
        self.assertIsNone(no_anchor["scenario_inav"])

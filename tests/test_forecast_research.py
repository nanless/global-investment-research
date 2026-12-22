import copy
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import forecast_research as fr
from scripts import forecast_research_asia as asia
from scripts import forecast_research_backtest as backtest
from scripts import forecast_research_cross_market as cross


SOURCE = "https://example.org/report"
T0 = "2026-11-27T08:49:18+08:00"
T1 = "2026-11-27T10:14:06+08:00"
CLOSE = "2026-11-27T16:10:00+08:00"
NOW = fr.timestamp("2026-11-30T17:00:00+08:00")


def forecast():
    return dict(kind="forecast", id="hk.close", version=1, source_url=SOURCE, market="hk_stock",
                label="恒指", target="恒指收盘", session_date="2026-11-27", issued_at=T0, expires_at=CLOSE,
                source_quote="主区间 95 至 105 点", publication_url=SOURCE, entry_mode="archived",
                scenario_weight=.5, rule=dict(type="range", series="idx_hkHSI", low=95, high=105,
                                             prior_close=98, prior_date="2026-11-26", prior_source_url=SOURCE))


def observation(series="idx_hkHSI", value=106, unit="点", available=CLOSE):
    return dict(kind="observation", id=f"{series}.2026-11-27", version=1, series=series,
                session_date="2026-11-27", value=value, observed_at=CLOSE, available_at=available,
                source_url=SOURCE, unit=unit)


class ForecastLedgerTests(unittest.TestCase):
    def test_evidence_revisions_can_arrive_in_the_same_second(self):
        first_at = fr.timestamp(CLOSE) + timedelta(microseconds=120)
        second_at = first_at + timedelta(microseconds=1)
        self.assertEqual(fr.iso(fr.timestamp(CLOSE)), CLOSE)
        f, _ = fr.append_events([], [forecast()], fr.timestamp(T0))
        first = observation(value=106, available=fr.iso(first_at))
        revised = dict(first, version=2, value=104, available_at=fr.iso(second_at))
        rows, _ = fr.append_events(f, [first], first_at)
        rows, _ = fr.append_events(rows,[revised],second_at)
        self.assertEqual(fr.timestamp(rows[-1]["registered_at"]),second_at)
        self.assertEqual(fr.replay(rows, first_at-timedelta(microseconds=1))[0]["status"],"awaiting_data")
        self.assertEqual(fr.replay(rows,first_at)[0]["status"],"outside")
        self.assertEqual(fr.replay(rows,second_at)[0]["status"],"covered")

    def test_first_publication_revisions_and_late_registration(self):
        v1 = forecast()
        v2 = dict(v1, version=2, issued_at=T1, rule={**v1["rule"],"high":107})
        data, _ = fr.append_events([], [v1,v2,observation()], NOW)
        self.assertEqual([f["version"] for f in fr.replay(data,fr.timestamp(T0))],[1])
        self.assertEqual([r["status"] for r in fr.replay(data,fr.timestamp(CLOSE))],["outside","covered"])
        self.assertEqual(fr.replay(data,fr.timestamp(CLOSE),"registered"),[])
        self.assertEqual(fr.replay(data,NOW)[0]["baseline_covered"],False)

    def test_idempotent_exact_replay_and_conflicting_overwrite(self):
        f = forecast()
        rows, added = fr.append_events([], [f,f], NOW)
        self.assertEqual(len(rows),1)
        duplicate, nothing = fr.append_events(rows,[f],NOW + timedelta(seconds=10))
        self.assertEqual(duplicate,rows)
        self.assertEqual(nothing,b"")
        self.assertTrue(added.endswith(b"\n"))
        with self.assertRaises(ValueError):
            fr.append_events(rows,[dict(f,scenario_weight=.6)],NOW)
        with self.assertRaises(ValueError):
            fr.append_events(rows,[dict(f,version=3,issued_at=T1)],NOW)

    def test_future_receipt_and_live_backdating(self):
        with self.assertRaises(ValueError):
            fr.append_events([], [dict(forecast(),issued_at="2026-12-02T10:00:00+08:00")], NOW)
        f = dict(forecast(), entry_mode="prospective")
        with self.assertRaises(ValueError):
            fr.append_events([], [f],NOW)
        rows,_ = fr.append_events([], [f],fr.timestamp(T1))
        self.assertEqual(fr.replay(rows,fr.timestamp(T0)),[])

    def test_due_and_release_times_are_separate(self):
        f = forecast()
        obs = observation(available="2026-11-27T16:30:00+08:00")
        rows,_ = fr.append_events([], [f,obs],NOW)
        self.assertEqual(fr.replay(rows,fr.timestamp(T1))[0]["status"],"pending")
        self.assertEqual(fr.replay(rows,fr.timestamp(CLOSE))[0]["status"],"awaiting_data")
        self.assertEqual(fr.replay(rows,NOW)[0]["status"],"outside")
        obs["observed_at"] = obs["available_at"]
        rows,_=fr.append_events([], [f,obs],NOW)
        self.assertEqual(fr.replay(rows,NOW)[0]["status"],"awaiting_data")

    def test_observation_corrections_are_monotonic_and_replayable(self):
        obs = observation()
        correction = dict(obs, version=2, value=101, available_at="2026-11-28T11:00:00+08:00")
        rows,_ = fr.append_events([], [forecast(),obs,correction],NOW)
        self.assertEqual(fr.replay(rows,fr.timestamp(CLOSE))[0]["status"],"outside")
        self.assertEqual(fr.replay(rows,NOW)[0]["status"],"covered")
        with self.assertRaises(ValueError):
            fr.append_events(rows, [dict(correction,version=3,unit="%")],NOW)

    def test_all_conditions_and_strict_boundaries(self):
        criteria = [{"series":"orders","op":">","threshold":49.4,"unit":"%"},
                    {"series":"idx_hkHSI","op":">=","threshold":106,"unit":"点"}]
        f = dict(forecast(),rule={"type":"all","criteria":criteria},scenario_weight=None)
        rows,_ = fr.append_events([], [f,observation("orders",49.4,"%"),observation()],NOW)
        out = fr.replay(rows,NOW)[0]
        self.assertEqual(out["criteria_met"],[False,True])
        self.assertEqual(out["status"],"not_triggered")
        rows[0]["rule"]["type"] = "any"
        self.assertEqual(fr.replay(rows,NOW)[0]["status"],"triggered")
        rows[-1]["unit"] = "%"
        with self.assertRaises(ValueError):
            fr.replay(rows,NOW)

    def test_binary_probability_has_separate_brier_and_records_prior_baseline(self):
        rule = dict(type="probability",series="idx_hkHSI",op=">",threshold=100,unit="点",
                    probability=.8,baseline_probability=.55,baseline_note="此前上涨频率",baseline_source_url=SOURCE)
        f=dict(forecast(),rule=rule,scenario_weight=None)
        rows,_=fr.append_events([], [f,observation()],NOW)
        record=fr.replay(rows,NOW)[0]
        self.assertEqual(record["status"],"probability_scored")
        self.assertAlmostEqual(record["brier"],.04)
        self.assertAlmostEqual(record["baseline_brier"],.2025)
        with self.assertRaises(ValueError):
            fr.append_events([], [dict(f,scenario_weight=.8)],NOW)
        with self.assertRaises(ValueError):
            fr.append_events([rows[0]], [dict(f,version=2,issued_at=T1,rule={**rule,"threshold":105})],NOW)

    def test_shadow_visibility_frozen_input_and_settlement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/fr.CORE).parent.mkdir(parents=True)
            (root/"gold").mkdir()
            (root/"gold/market_calendar.json").write_text(json.dumps({"coverage":{
                "start_date":"2026-09-01","end_date":"2026-12-31"}}))
            (root/fr.STATE/"market_state.json").write_text(json.dumps({"calendar_overrides":[]}))
            days = [date(2026,11,27)-timedelta(days=i) for i in range(120)]
            days = sorted(d for d in days if d.weekday()<5 and d!=date(2026,11,26))[-62:]
            bars = [[d.isoformat(),100,105,95,100+i%4] for i,d in enumerate(days)]
            (root/fr.CORE).write_text(json.dumps({"generated_at_cst":"2026-11-29T07:30:00+08:00",
                "series":{"idx_SPX":{"provider":"tencent_usfqkline","price_adjustment":"qfq","bars":bars}}}))
            incoming = fr.shadow_us(root,"2026-11-30",NOW,[])
            rows,_ = fr.append_events([],incoming,NOW)
            self.assertEqual(fr.shadow_us(root,"2026-11-30",NOW+timedelta(days=1),rows),[])
            self.assertEqual(fr.append_events(rows,incoming,NOW+timedelta(days=1))[1],b"")
            self.assertEqual(fr.replay(rows,NOW),[])
            self.assertEqual(fr.replay(rows,NOW-timedelta(seconds=1),"combined"),[])
            model = fr.replay(rows,NOW,"registered")[0]
            self.assertEqual(model["status"],"pending")
            self.assertEqual(model["rule"]["probability"],31/47)
            self.assertEqual(model["rule"]["baseline_probability"],46/62)
            self.assertIsNone(model["publication_url"])
            late = fr.timestamp(model["expires_at"])
            actual = dict(kind="observation", id="idx_SPX.2026-11-30",series="idx_SPX",
                          session_date="2026-11-30", value=110,unit="点",observed_at=fr.iso(late),
                          available_at=fr.iso(late),source_url=SOURCE,version=1)
            rows,_ = fr.append_events(rows,[actual],late)
            self.assertAlmostEqual(fr.replay(rows,late,"combined")[0]["brier"], (1-31/47)**2)
            self.assertEqual(fr.replay(rows,late),[])
            with self.assertRaises(ValueError):
                fr.shadow_us(root,"2026-11-30",fr.timestamp("2026-11-30T22:30:00+08:00"),[])
            with self.assertRaises(ValueError):
                fr.append_events([], [dict(incoming[0],publication_url=SOURCE)],NOW)
            raw = (root/fr.CORE).read_text()
            (root/fr.CORE).write_text(raw.replace('"qfq"', '"source_unspecified"'))
            with self.assertRaisesRegex(ValueError, "价格口径"):
                fr.shadow_us(root,"2026-11-30",NOW,[])
            (root/fr.CORE).write_text(raw)
            (root/fr.CORE).write_text((root/fr.CORE).read_text().replace("2026-11-27","2026-11-26"))
            with self.assertRaises(ValueError):
                fr.shadow_us(root,"2026-11-30",NOW,[])

    def test_raw_spx_index_never_pairs_with_an_adjusted_or_unknown_close(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/fr.CORE).parent.mkdir(parents=True)
            (root/"gold").mkdir()
            (root/"gold/market_calendar.json").write_text(json.dumps({"coverage":{
                "start_date":"2026-09-01","end_date":"2026-12-31"}}))
            (root/fr.STATE/"market_state.json").write_text(json.dumps({"calendar_overrides":[]}))
            days = [date(2026,11,27)-timedelta(days=i) for i in range(120)]
            days = sorted(d for d in days if d.weekday()<5 and d!=date(2026,11,26))[-62:]
            tape={"provider":"tencent_usfqkline","price_adjustment":"unadjusted",
                  "bars":[[d.isoformat(),100,105,95,100+i%4] for i,d in enumerate(days)]}
            feed = NOW + timedelta(microseconds=339741)
            issued = NOW + timedelta(microseconds=341883)
            core={"generated_at_cst":feed.isoformat(),"series":{"idx_SPX":tape}}
            (root/fr.CORE).write_text(json.dumps(core))
            incoming, = fr.shadow_us(root,"2026-11-30",issued,[])
            self.assertEqual(incoming["model_inputs"]["method"],fr.SPX_RAW_METHOD)
            self.assertEqual(incoming["rule"]["series"],fr.SPX_RAW_SERIES)
            self.assertTrue(incoming["source_url"].endswith(",90,qfq"))
            self.assertEqual(incoming["model_inputs"]["response_price_field"],"day")
            rows,_ = fr.append_events([], [incoming], issued)
            self.assertEqual(fr.timestamp(rows[0]["model_inputs"]["feed_snapshot_at"]),feed)
            self.assertEqual(fr.timestamp(rows[0]["issued_at"]),issued)
            self.assertEqual(fr.timestamp(rows[0]["registered_at"]),issued)
            self.assertEqual(fr.replay(rows,feed-timedelta(microseconds=1),"combined"),[])
            self.assertEqual(fr.replay(rows,issued-timedelta(microseconds=1),"combined"),[])
            self.assertEqual(len(fr.replay(rows,issued,"combined")),1)
            close = incoming["expires_at"]
            collected = fr.timestamp("2026-12-01T20:00:00.654321+08:00")
            old = dict(observation(series="idx_SPX"), id="idx_SPX.2026-11-30",session_date="2026-11-30",
                       observed_at=close,available_at=close)
            rows,_ = fr.append_events(rows,[old],collected-timedelta(microseconds=1))
            self.assertEqual(fr.replay(rows,collected,"combined")[0]["status"],"awaiting_data")

            tape["bars"].append(["2026-11-30",100,110,98,108])
            core["generated_at_cst"]=collected.isoformat()
            for basis in ("qfq","source_unspecified"):
                tape["price_adjustment"]=basis
                (root/fr.CORE).write_text(json.dumps(core))
                self.assertEqual(fr.local_observations(root,rows,collected),[])
            tape["price_adjustment"]="unadjusted"
            (root/fr.CORE).write_text(json.dumps(core))
            raw, = fr.local_observations(root,rows,collected)
            self.assertEqual(raw["series"],fr.SPX_RAW_SERIES)
            self.assertEqual(raw["response_price_field"],"day")
            self.assertEqual(raw["value"],108)
            self.assertEqual(fr.timestamp(raw["available_at"]),collected)
            self.assertEqual(fr.local_observations(root,rows,collected-timedelta(microseconds=1)),[])
            with self.assertRaisesRegex(ValueError,"原始收盘"):
                fr.append_events(rows,[dict(raw,source_url=SOURCE)],collected)
            with self.assertRaisesRegex(ValueError,"原始收盘"):
                fr.append_events(rows,[dict(raw,response_price_field="qfqday")],collected)
            recorded = collected + timedelta(microseconds=1)
            rows,_ = fr.append_events(rows,[raw],recorded)
            self.assertEqual(fr.replay(rows,collected-timedelta(microseconds=1),"combined")[0]["status"],"awaiting_data")
            self.assertEqual(fr.replay(rows,collected,"registered")[0]["status"],"awaiting_data")
            self.assertEqual(fr.replay(rows,recorded,"registered")[0]["status"],"probability_scored")
            result, = fr.replay(rows,collected,"combined")
            self.assertEqual(result["status"],"probability_scored")
            self.assertEqual(result["observations"][0]["series"],fr.SPX_RAW_SERIES)
            self.assertEqual(fr.local_observations(root,rows,collected),[])

    def test_actual_industry_feed_namespaces_and_unavailable_cutoff(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            base=root/fr.CORE
            base.parent.mkdir(parents=True)
            base.write_text(json.dumps(dict(generated_at_cst="2026-11-29T10:00:00+08:00",series={})))
            rec=dict(code="000993",source_url=SOURCE,series=[["2026-11-27",105]])
            obs=dict(retrieved_at="2026-11-29T10:00:00+08:00",markets={"a_share":{
                "benchmark":dict(rec,code="000985"),"sectors":[rec]}})
            (root/fr.OBS).write_text(json.dumps(obs))
            f=forecast()
            f["rule"]["series"]="a_share.000993"
            found=fr.local_observations(root,[f],NOW)
            self.assertEqual([item["value"] for item in found],[105])
            self.assertEqual(found[0]["source_url"],SOURCE)
            self.assertEqual(fr.local_observations(root,[f],fr.timestamp(CLOSE)),[])

    def test_post_close_independent_snapshot_cannot_be_seen_at_cutoff_before_retrieval(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/fr.CORE
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(generated_at_cst="2026-12-01T08:00:00+08:00",series={})))
            archive=root/fr.STATE/"market_observations_history"
            archive.mkdir()
            rec=dict(code="00001.00",source_url=SOURCE,series=[["2026-11-27",106]])
            snap=dict(as_of_cst=CLOSE,retrieved_at="2026-11-27T17:01:00+08:00",
                      markets={},moving_averages={"hsi_200d":rec})
            (archive/"first.json").write_text(json.dumps(snap))
            (root/fr.OBS).write_text(json.dumps(dict(snap,retrieved_at="2026-11-27T19:00:00+08:00")))
            self.assertEqual(fr.local_observations(root,[forecast()],fr.timestamp(CLOSE)),[])
            first=fr.local_observations(root,[forecast()],NOW)
            self.assertEqual(first[0]["available_at"],snap["retrieved_at"])
            self.assertEqual(first[0]["value"],106)

    def test_invalid_units_nan_and_revised_target(self):
        for inp in [observation(value=float("nan")),dict(forecast(),source_url="file:/x"),
                    dict(forecast(),scenario_weight=1.1),dict(forecast(),issued_at="2026-11-27T08:49")]:
            with self.assertRaises(ValueError):
                fr.append_events([], [inp], NOW)
        with self.assertRaises(ValueError):
            fr.append_events([], [forecast(),dict(forecast(),version=2,target="其他标的",issued_at=T1)], NOW)

    def test_local_completed_bars_never_settle_earlier_intraday_target(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/fr.CORE
            path.parent.mkdir(parents=True)
            core = {"generated_at_cst":"2026-11-28T11:00:00+08:00","series":{
                "idx_hkHSI":{"provider":"tencent_hkfqkline","price_adjustment":"qfq","bars":[["2026-11-27",99,102,98,101]]}}}
            path.write_text(json.dumps(core))
            early = dict(forecast(),expires_at="2026-11-27T12:00:00+08:00")
            self.assertEqual(fr.local_observations(root,[early],NOW),[])
            expected = fr.local_observations(root,[forecast()],NOW)
            self.assertEqual(len(expected),1)
            self.assertEqual(expected[0]["value"],101)
            self.assertEqual(expected[0]["available_at"],"2026-11-28T11:00:00+08:00")
            self.assertEqual(fr.local_observations(root,[forecast(),expected[0]],NOW),[])
            core["series"]["idx_hkHSI"]["price_adjustment"]="unadjusted"
            path.write_text(json.dumps(core))
            self.assertEqual(fr.local_observations(root,[forecast()],NOW),[])
            core["series"]["idx_hkHSI"].update(price_adjustment="qfq", provider="tencent_proxy_newfqkline")
            path.write_text(json.dumps(core))
            proxy, = fr.local_observations(root,[forecast()],NOW)
            self.assertTrue(proxy["source_url"].startswith("https://proxy.finance.qq.com/"))
            core["generated_at_cst"] = "2026-11-27T12:00:00+08:00"
            path.write_text(json.dumps(core))
            self.assertEqual(fr.local_observations(root,[forecast()],NOW),[])


def panel(n=165):
    days = [(date(2024,1,1)+timedelta(i)).isoformat() for i in range(n)]
    broad = [[d,100+i*.02] for i,d in enumerate(days)]
    sector = [[d,100+i*.03+(i%9)*.15] for i,d in enumerate(days)]
    return {"markets":{m:{"benchmark":{"series":broad},"sectors":[{"series":copy.deepcopy(sector)}]}
                       for m in backtest.MARKETS}}


class WalkForwardTests(unittest.TestCase):
    def test_stability_statistics_resample_paired_errors_and_preserve_dates(self):
        losses = [(str(i),str(i+1),2*i,4*i) for i in range(1,35)]
        self.assertEqual(backtest.block_skill_interval(losses),[50.,50.])
        self.assertIsNone(backtest.block_skill_interval(losses[:15]))
        halves = backtest.subperiods(losses[:5])
        self.assertEqual([(r["start"],r["end"],r["n_test"]) for r in halves],[("1","3",2),("3","6",3)])
        self.assertTrue(all(r["skill_pct"] == 50 for r in halves))

    def test_saved_report_verifies_after_independent_market_data_refresh(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/fr.CORE).parent.mkdir(parents=True)
            bars=[["2026-11-25",95,106,94,100],["2026-11-27",100,106,99,105]]
            core=dict(generated_at_cst=CLOSE,series={k:{"bars":bars} for k in
                      ("idx_SOX","idx_SPX","idx_hkHSI","idx_sh000300")})
            sector=dict(code="test",series=[[r[0],r[4]] for r in bars])
            industry=dict(retrieved_at=CLOSE,markets={k:dict(benchmark=sector,sectors=[sector]) for k in fr.MARKETS})
            pairing=dict(series={k:dict(rows=[[r[0],r[1],r[4]] for r in bars]) for k in ("000985","000993")})
            for path,data in ((fr.CORE,core),(fr.OBS,industry),(cross.INPUT,pairing)):
                (root/path).write_text(json.dumps(data))
            self.assertEqual(fr.main(["--root",str(root),"refresh"]),0)
            before=fr.verify_saved_summary(root)
            for path in (fr.CORE,fr.OBS,cross.INPUT):
                (root/path).write_text("{}")
            self.assertEqual(fr.verify_saved_summary(root),before)
            frozen=root/fr.INPUT_HISTORY/f"{before['walk_forward_snapshot_sha256']}.json"
            frozen.write_bytes(frozen.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError,"校验和"):
                fr.verify_saved_summary(root)

    def test_nonoverlapping_test_windows_and_no_training_on_unmatured_horizon(self):
        fixture = panel()
        out = backtest.sector_runs(fixture, "2025-01-01")
        r = out[1]
        self.assertEqual(r["n_test"],3)
        # First origin at index 99: there are 60 completed training labels
        # from origins 20..79 with 20-session outcomes. Test origins 99,119,139.
        self.assertEqual(r["start"],str(date(2024,1,1)+timedelta(99)))
        self.assertEqual(r["end"],str(date(2024,1,1)+timedelta(159)))
        self.assertEqual(r["n_predictions"],r["n_test"])
        truncated=backtest.sector_runs(fixture,r["end"])
        self.assertEqual(r,truncated[1])

    def test_missing_sector_session_is_not_treated_as_a_zero_return(self):
        fixture=panel()
        simple=backtest.sector_runs(fixture,"2025-01-01")[0]
        del fixture["markets"]["a_share"]["sectors"][0]["series"][110]
        result=backtest.sector_runs(fixture,"2025-01-01")[0]
        self.assertLess(result["n_test"],simple["n_test"])

    def test_market_open_and_intraday_exclude_gaps_against_independent_session_series(self):
        obs=panel(n=75)
        data={}
        for m,(_,code) in fr.MARKETS.items():
            series=obs["markets"][m]["benchmark"]["series"]
            data[code]={"bars":[[d,x,x,x,x] for d,x in series]}
        before=backtest.market_runs({"series":data},"2025-01-01",obs)
        del data["idx_SPX"]["bars"][68]
        after=backtest.market_runs({"series":data},"2025-01-01",obs)
        self.assertEqual(after[0],before[0])
        self.assertEqual(after[-1]["n_test"],before[-1]["n_test"]-3)

    def test_duplicate_bars_rejected_and_constant_predictor_uses_baseline(self):
        with self.assertRaises(ValueError):
            backtest.clean_rows([["2026-11-27",1],["2026-11-27",2]],"2026-11-27",2,(1,))
        model=backtest.PriorPairs()
        model.update(2,3)
        model.update(2,4)
        self.assertEqual(model.estimate(9),(3.5,3.5))

    def test_foreign_holiday_and_multisession_closure_excluded(self):
        def us_bars(days):
            return {"bars":[[f"2026-11-{d:02d}",100,100,100,100] for d in days]}
        core={"series":{s:us_bars([19,20,23,24,25,27]) for s in ["idx_SOX","idx_SPX"]}}
        # 20→23: one US close on 20th; 23→26: three; 26→27: none.
        cn=[[f"2026-11-{d:02d}",100,100] for d in (20,23,26,27)]
        data={"series":{k:{"rows":cn} for k in ("000985","000993")}}
        got=cross.run(core,data,"2026-11-27")
        self.assertEqual([r["n_pairs"] for r in got],[1,1])
        self.assertEqual(got[0]["status"],"insufficient")

    def test_asian_close_cutoff_exception_embargo_and_same_day_future_shock(self):
        days=[f"2026-11-{d:02d}" for d in (13,16,17,18,19,20,23,24,25)]
        synthetic={"bars":[[d,100,110,90,100+i] for i,d in enumerate(days)]}
        core={"series":{"idx_TOPIX":copy.deepcopy(synthetic),"idx_KS11":copy.deepcopy(synthetic)}}
        cn={"series":{key:{"rows":[[d,101,102+i] for i,d in enumerate(days[1:])]}
                      for key in ("000985","000993")}}
        with patch.object(asia,"WARMUP",1):
            before=asia.run(core,cn,days[-1],asia.SESSION_RULES)
            core["series"]["idx_TOPIX"]["bars"][5][4] *= 10
            after=asia.run(core,cn,days[-1],asia.SESSION_RULES)
        japan={r["target_date"]:r for r in before[0]["samples"]}
        korea={r["target_date"]:r for r in before[2]["samples"]}
        self.assertIn("2026-11-20",japan)
        self.assertNotIn("2026-11-20",korea)
        self.assertEqual(before[2]["excluded_counts"]["foreign_close_at_or_after_cutoff"],1)
        self.assertEqual(japan["2026-11-20"]["foreign_close_cst"],"2026-11-19T14:30+08:00")
        self.assertEqual(japan["2026-11-23"]["close_to_next_open_minutes"],67*60)
        self.assertEqual([japan[day]["prior_training_pairs"] for day in days[2:5]],[0,0,1])
        altered={r["target_date"]:r for r in after[0]["samples"]}
        self.assertEqual(japan["2026-11-20"],altered["2026-11-20"])
        self.assertNotEqual(japan["2026-11-23"]["feature_pct"],altered["2026-11-23"]["feature_pct"])
        # A missing foreign session excludes both that feature and its successor.
        del core["series"]["idx_TOPIX"]["bars"][3]
        missing=asia.run(core,cn,days[-1],asia.SESSION_RULES)[0]
        self.assertFalse({"2026-11-19","2026-11-20"} & {r["target_date"] for r in missing["samples"]})

    def test_cross_market_get_inputs_snaps_holiday_start_to_prior_cn_trading_day(self):
        # When first US bar - 14 days lands on a Chinese holiday (2026-05-05),
        # CSI index-perf echoes a duplicate 2026-05-06 bar on 2026-05-05; snapping
        # startDate to the prior A-share trading day (2026-04-30) keeps rows exact.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "equity/state/klines").mkdir(parents=True)
            core = {"series": {
                "idx_SPX": {"bars": [["2026-05-19", 100, 101, 99, 100]]},
                "idx_SOX": {"bars": [["2026-05-19", 200, 202, 198, 200]]},
            }}
            (root / "equity/state/klines/core.json").write_text(json.dumps(core))
            obs = {"markets": {"a_share": {"benchmark": {"series": [
                ["2026-04-29", 6328.36], ["2026-04-30", 6342.26], ["2026-05-06", 6465.6],
            ]}}}}
            (root / "equity/state/market_observations.json").write_text(json.dumps(obs))
            seen_urls = []
            class FakeResp:
                def __init__(self, body): self._body = body
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return self._body
            def fake_urlopen(req, timeout=15):
                url = req.full_url
                seen_urls.append(url)
                code = "000985" if "000985" in url else "000993"
                self.assertIn("startDate=20260430", url)
                data = [
                    {"tradeDate": "20260430", "indexCode": code, "open": 6335.2, "high": 6355.88, "low": 6320.11, "close": 6342.26},
                    {"tradeDate": "20260506", "indexCode": code, "open": 6404.75, "high": 6485.9, "low": 6400.53, "close": 6465.6},
                ]
                return FakeResp(json.dumps({"data": data}).encode())
            with patch.object(cross, "urlopen", side_effect=fake_urlopen):
                got = cross.get_inputs(root, NOW)
            self.assertEqual(got["start"], "2026-04-30")
            self.assertEqual([r[0] for r in got["series"]["000985"]["rows"]], ["2026-04-30", "2026-05-06"])
            self.assertEqual(len(seen_urls), 2)


if __name__ == "__main__":
    unittest.main()

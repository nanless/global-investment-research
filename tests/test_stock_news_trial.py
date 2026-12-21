import json
import unittest
from datetime import date, timedelta

from scripts import equity_challenger_trials as trials, equity_trial_clock, stock_news_trial as study


def event(**overrides):
    fields = {
        "event_id": "issuer-event", "revision": 1, "status": "confirmed", "source_kind": "issuer",
        "source_url": "https://investor.nvidia.com/news/press-release/example", "published_at": "2026-12-02T10:00:00+08:00",
        "received_at": "2026-12-02T10:01:00+08:00", "headline": "业绩公布", "summary": "发行人公布数据",
        "affected_markets": ["a_share"], "actual": {"value": 12, "unit": "元", "period": "2026Q3"},
        "expectation": {"value": 10, "unit": "元", "period": "2026Q3", "source_url": "https://www.reuters.com/technology/example",
                        "available_at": "2026-12-01T10:00:00+08:00"},
        "exposures": [{"instrument_id": "a-share:X", "direction": "up", "horizon_sessions": 5,
                       "mechanism": "每股盈利提高", "invalidation": "利润经修订", "sensitivity_to_positive_surprise": "up",
                       "sensitivity_source_url": "https://example.org/previous-contract",
                       "sensitivity_as_of": "2026-12-01T10:00:00+08:00"}],
    }
    return {**fields, **overrides}


def inputs(key):
    return {"key": key, "price_probability": .53, "probability": .54, "target": "absolute", "horizon": 5}


class StockNewsStudyTests(unittest.TestCase):
    def test_frozen_availability_and_paired_placebos(self):
        records = [event(), event(event_id="future", received_at="2026-12-03T18:00:00+08:00"),
                   event(event_id="press", source_kind="reporter")]
        cutoff = "2026-12-02T18:00:00+08:00"
        visible = study.eligible_events({"event_records": records}, cutoff)
        self.assertEqual([r["event_id"] for r in visible], ["issuer-event"])
        self.assertEqual(visible[0]["surprise"], 2)
        self.assertEqual(study.eligible_events({"event_records": visible}, cutoff), visible)
        rows = [inputs("a-share:X"), inputs("a-share:Y")]
        actual = study.forecasts(rows, visible)
        predicted = actual[("a-share:X", 5)]
        self.assertEqual(study.forecasts(rows, visible * 2), actual)
        self.assertEqual((predicted["news"], predicted["news_and_surprise"], predicted["reversed"]), (.565, .59, .49))
        self.assertEqual((predicted["shuffled"], actual[("a-share:Y", 5)]["shuffled"]), (.54, .59))
        negative = study.eligible_events({"event_records":[event(actual={"value":8,"unit":"元","period":"2026Q3"})]}, cutoff)
        self.assertEqual(study.forecasts(rows, negative)[("a-share:X", 5)]["news_and_surprise"], .54)
        visible[0]["exposures"][0].pop("sensitivity_as_of")
        self.assertEqual(study.forecasts(rows, visible)[("a-share:X", 5)]["news_and_surprise"], .565)
        empty = study.forecasts(rows, [])[("a-share:X", 5)]
        self.assertTrue(all(empty[k] == .54 for k in ("news", "duplicated", "shuffled", "reversed", "news_and_surprise")))

    def test_independent_dates_negative_performance_and_no_false_promotion(self):
        batches, packets = {}, {}
        for i in range(40):
            day = date(2027, 1, 1) + timedelta(days=i)
            end = day + timedelta(days=5)
            keys = ["a-share:X"] * (10 if i % 2 else 1)
            duplicate = {"price_and_earnings": .5, "price": .5, "news": .6, "news_and_surprise": .6,
                         "shuffled": .6, "reversed": .4, "duplicated": .6, "event_ids": ["evt"]}
            rows = [dict(inputs(k), news_trial=duplicate) for k in keys]
            batches[str(i)] = {"market": "a-share", "method_version": "trial-v1", "origin": str(day),
                               "experiment": {"protocol": study.PROTOCOL}, "rows": rows}
            packets[str(i)] = {"batch_sha256": str(i), "outcomes": [
                {"row": idx, "end": str(end), "status": "已结算", "outcome": 0, "news_trial_execution_return": -.01}
                for idx in range(len(keys))]}
        group = study.report(batches, packets)["groups"][0]
        self.assertEqual((group["independent_dates"], group["issued_dates_scored"]), (8, 40))
        self.assertAlmostEqual(group["mean_brier"]["news"], .36)
        self.assertEqual(group["status"], "试验中")
        self.assertEqual(group["lower_bounds"], {})

    def test_holdout_is_fixed_and_cost_and_controls_gate_promotion(self):
        batches, packets = {}, {}
        prob = dict(price=.5, price_and_earnings=.5, news=.57, news_and_surprise=.6, shuffled=.51,
                    reversed=.4, duplicated=.6, event_ids=["registered-event"])
        for i in range(45):
            day = date(2027,1,1) + timedelta(days=i * 5)
            key = str(i)
            batches[key] = {"market":"a-share", "method_version":"m", "origin":str(day),
                            "experiment":{"protocol":study.PROTOCOL}, "rows":[dict(inputs("a-share:X"), news_trial=prob)]}
            packets[key] = {"batch_sha256":key, "outcomes":[{"row":0, "end":str(day+timedelta(days=5)), "status":"已结算",
                                                             "outcome":1, "news_trial_execution_return":.02}]}
        g = study.report(batches, packets)["groups"][0]
        self.assertEqual((g["status"],g["holdout_event_dates"]), ("前瞻已验证",20))
        packets["43"]["outcomes"][0].update(outcome=0,news_trial_execution_return=-.99)
        self.assertEqual(study.report(batches, packets)["groups"][0]["lower_bounds"],g["lower_bounds"])
        excluded = dict(batches["20"])
        batches["subset"] = excluded
        packets["subset"] = {"batch_sha256":"subset", "outcomes":[{"row":0,"status":"持有期缺同口径收盘"}]}
        self.assertEqual(study.report(batches, packets)["groups"][0]["status"], "试验中")
        del batches["subset"], packets["subset"]
        packets["20"]["outcomes"][0]["news_trial_execution_return"] = -1
        self.assertEqual(study.report(batches, packets)["groups"][0]["status"], "试验中")
        del packets["5"]
        pending = study.report(batches, packets)["groups"][0]
        self.assertEqual((pending["independent_dates"], pending["pending_rows"], pending["status"]), (5,1,"试验中"))

    def test_us_premarket_reporting_cohorts_have_separate_outcome_scores(self):
        def saved(origin, probability, clock):
            row = dict(inputs("us-stock:X"), news_trial={
                **{name: probability for name in study.PROTOCOL["alternatives"]},
                "event_ids": ["issuer-event"],
            })
            return {"market": "us-stock", "method_version": "same-method", "origin": origin,
                    "clock_version": clock, "experiment": {"protocol": study.protocol_for_clock(clock)}, "rows": [row]}

        def packet(key, end):
            return {"batch_sha256": key, "outcomes": [{"row": 0, "end": end, "status": "已结算", "outcome": 1}]}

        regular = saved("2026-12-02", 0.5, 2)
        old = study.report({"a": regular}, {"old": packet("a", "2026-12-09")})
        self.assertNotIn("strict_us_protocol", old)
        self.assertNotIn("us_issue_window", old["groups"][0])
        strict = saved("2026-12-09", 0.9, equity_trial_clock.STRICT_US_CLOCK_VERSION)
        both = study.report({"a": regular, "b": strict}, {"old": packet("a", "2026-12-09"),
                                                       "new": packet("b", "2026-12-16")})
        self.assertEqual(both["protocol"]["family_size"], 6)
        self.assertEqual(both["strict_us_protocol"]["family_size"], 2)
        self.assertNotEqual(both["strict_us_protocol"]["version"], both["protocol"]["version"])
        groups = {g["us_issue_window"]: g for g in both["groups"]}
        self.assertAlmostEqual(groups[equity_trial_clock.US_CLOCK_REGULAR]["mean_brier"]["news"], 0.25)
        self.assertAlmostEqual(groups[equity_trial_clock.US_CLOCK_STRICT]["mean_brier"]["news"], 0.01)
        self.assertEqual(sum(g["issued_rows"] for g in groups.values()), 2)

    def test_registration_and_settlement_lock_scores_to_preopen_evidence(self):
        from datetime import datetime
        at = datetime.fromisoformat("2026-12-02T18:00:00+08:00")
        row = {**inputs("a-share:X"), "basis": "本地收盘", "name": "股票", "baseline_probability": .5,
               "legacy_probability": .54}
        days = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
        series = {( "stock", "a-share", row["key"], row["basis"]): (days, {d:(100+i,100) for i,d in enumerate(days)})}
        exp = {"protocol": study.PROTOCOL, "cutoff": at.isoformat(), "events": study.eligible_events({"event_records":[event()]}, at.isoformat())}
        args = ("stock", "a-share", days[0], [row], series, ("0"*64, b"", "trial"), at, [])
        sealed = trials.make_batch(*args, experiment=exp)
        self.assertEqual(trials.make_batch(*args, experiment=json.loads(json.dumps(exp))), sealed)
        self.assertNotIn("news_trial", trials.make_batch(*args)["rows"][0])
        result = trials.settle_one(sealed, sealed["rows"][0], series, datetime.fromisoformat(days[-1]+"T18:00:00+08:00"), [])
        self.assertAlmostEqual(result["news_trial_execution_return"], 105/101-1)

    def test_v5_protocol_dynamic_231_issuer_map_bilingual_classifier_and_friction(self):
        from datetime import datetime
        from pathlib import Path
        from scripts.gir_core import news_materials
        from scripts.gir_core.json_io import sha256_bytes

        # 1. Protocol v5 alongside v4 preservation
        self.assertEqual(study.PROTOCOL_V5, "issuer-news-four-arm-v5")
        v4 = study.protocol_for_clock(2, frozen=True, material=True, four_arm=True)
        v5 = study.protocol_for_clock(2, frozen=True, material=True, four_arm=True, v5=True)
        self.assertEqual(v4["version"], "issuer-news-four-arm-v4")
        self.assertEqual(v5["version"], "issuer-news-four-arm-v5")
        self.assertTrue(study.uses_four_arms(v4))
        self.assertTrue(study.uses_four_arms(v5))
        self.assertFalse(study.uses_v5_protocol(v4))
        self.assertTrue(study.uses_v5_protocol(v5))

        # 2. Dynamic 231-stock issuer map from deep_dossiers.json + stock_fundamentals.json
        repo_root = Path(__file__).resolve().parents[1]
        imap = study.build_dynamic_issuer_map(repo_root)
        self.assertEqual(len(imap), 231)
        markets = {v["market"] for v in imap.values()}
        self.assertEqual(markets, {"a-share", "hk-stock", "us-stock"})
        self.assertIn("Salesforce", imap["us-stock:CRM"]["aliases"])
        self.assertIn("NVIDIA", imap["us-stock:NVDA"]["aliases"])
        self.assertIn("工商银行", imap["a-share:601398"]["aliases"])
        hk_tencent = study.resolve_issuer_entry("hk-stock:00700", imap)
        self.assertIsNotNone(hk_tencent)
        self.assertEqual(hk_tencent["canonical_id"], "hk-stock:00700.HK")
        self.assertIn("Tencent", hk_tencent["aliases"])
        self.assertIn("00700", hk_tencent["aliases"])
        self.assertIn("00700.HK", hk_tencent["aliases"])
        self.assertNotIn("700", hk_tencent["aliases"])

        # 3. Bilingual US / HK / CN guidance & earnings event classifier
        cases = (
            ("Form 8-K: NVIDIA raises full-year revenue guidance", "", "up", "guidance_raise", "us-stock"),
            ("Form 6-K: Company lowers fiscal year outlook amid margin pressure", "", "down", "guidance_cut", "us-stock"),
            ("Quarterly results beat consensus EPS estimates", "", "up", "earnings_beat", "us-stock"),
            ("Q3 revenue misses consensus estimates", "", "down", "earnings_miss", "us-stock"),
            ("正面盈利预告：预期溢利大幅增长逾50%（盈喜）", "", "up", "hk_profit_alert_positive", "hk-stock"),
            ("盈利警告（盈警）：预期录得亏损", "", "down", "hk_profit_alert_negative", "hk-stock"),
            ("翌日披露报表 - 股份购回", "", "up", "hk_buyback", "hk-stock"),
            ("宣派特别股息每股2港元", "", "up", "hk_dividend_positive", "hk-stock"),
            ("2026年半年度业绩预增公告", "预计归母净利润同比增长40%", "up", "cn_earnings_preannouncement_positive", "a-share"),
            ("2026年三季度业绩预告：业绩预减", "", "down", "cn_earnings_preannouncement_negative", "a-share"),
            ("关于以集中竞价交易方式回购股份方案的公告", "", "up", "cn_buyback_or_stake_increase", "a-share"),
            ("控股股东拟减持股份计划公告", "", "down", "cn_stake_reduction", "a-share"),
        )
        for title, summary, exp_dir, exp_cat, exp_mkt in cases:
            with self.subTest(title=title):
                res = study.classify_bilingual_issuer_event(title, summary)
                self.assertTrue(res["matched"])
                self.assertFalse(res["conflict"])
                self.assertEqual(res["direction"], exp_dir)
                self.assertEqual(res["category"], exp_cat)
                self.assertEqual(res["market_hint"], exp_mkt)

        # Fail-closed conflict & neutral handling
        conflict = study.classify_bilingual_issuer_event(
            "Company raises revenue guidance but lowers EPS outlook"
        )
        self.assertTrue(conflict["conflict"])
        self.assertEqual(conflict["direction"], "uncertain")
        self.assertEqual(conflict["sign"], 0)
        unclassified = study.classify_bilingual_issuer_event("Annual General Meeting venue notice")
        self.assertFalse(unclassified["matched"])
        self.assertEqual(unclassified["direction"], "neutral")

        # 4. Statutory Venue Friction Schedule
        self.assertEqual(set(study.MARKET_FRICTION_SCHEDULE.keys()), {"a-share", "hk-stock", "us-stock"})
        a_fric = study.market_friction_bps("a-share")
        hk_fric = study.market_friction_bps("hk-stock")
        us_fric = study.market_friction_bps("us-stock")
        self.assertAlmostEqual(a_fric["stamp_duty_sell_bps"], 5.0)
        self.assertAlmostEqual(a_fric["statutory_roundtrip_bps"], 8.0)
        self.assertAlmostEqual(a_fric["entry_cost_bps"] + a_fric["exit_cost_bps"], a_fric["total_roundtrip_bps"])
        self.assertAlmostEqual(hk_fric["stamp_duty_roundtrip_bps"], 20.0)
        self.assertAlmostEqual(hk_fric["statutory_roundtrip_bps"], 25.7)
        self.assertAlmostEqual(hk_fric["entry_cost_bps"] + hk_fric["exit_cost_bps"], hk_fric["total_roundtrip_bps"])
        self.assertAlmostEqual(us_fric["total_roundtrip_bps"], 5.0)
        self.assertAlmostEqual(us_fric["entry_cost_bps"] + us_fric["exit_cost_bps"], us_fric["total_roundtrip_bps"])
        with self.assertRaises(ValueError):
            study.market_friction_bps("crypto")

        # 5. v5 verified_effects with bilingual A-share issuer announcement + dynamic 231-stock map
        pub = datetime.fromisoformat("2026-12-05T18:00:00+08:00")
        rec = pub + timedelta(minutes=1)
        src_url = "https://www.sse.com.cn/disclosure/listedinfo/announcement/2026-12-05/600519_preannounce.html"
        exp_url = "https://www.reuters.com/markets/asia/maotai-consensus"
        quote = "贵州茅台2026FY业绩预增公告：预计归母净利润同比增长 18 %。"
        exp_quote = "市场一致预期贵州茅台2026FY净利润增长 12 %。"
        p_path, p_raw = news_materials.encode_material(
            quote.encode("utf-8"),
            dict(url=src_url, received_at=rec.isoformat(), source_sha256=sha256_bytes(quote.encode("utf-8")), byte_length=len(quote.encode("utf-8"))),
            media="text",
        )
        e_path, e_raw = news_materials.encode_material(
            exp_quote.encode("utf-8"),
            dict(url=exp_url, received_at=(pub - timedelta(hours=2)).isoformat(), source_sha256=sha256_bytes(exp_quote.encode("utf-8")), byte_length=len(exp_quote.encode("utf-8"))),
            media="text",
        )
        cn_evt = dict(
            event_id="cn-maotai-preannounce",
            revision=1,
            status="confirmed",
            source_kind="exchange",
            issuer_id="a-share:600519",
            source_url=src_url,
            published_at=pub.isoformat(),
            received_at=rec.isoformat(),
            headline="贵州茅台2026FY业绩预增公告",
            summary=quote,
            affected_markets=["a_share"],
            effect=dict(kind="shock", effective_at=pub.isoformat(), expires_at=(pub + timedelta(days=5)).isoformat()),
            actual=dict(value=18, unit="%", period="2026FY", issuer_id="a-share:600519", metric_id="net_income_yoy"),
            expectation=dict(value=12, unit="%", period="2026FY", issuer_id="a-share:600519", metric_id="net_income_yoy",
                             source_url=exp_url, available_at=(pub - timedelta(hours=2)).isoformat()),
            exposures=[dict(instrument_id="a-share:600519", direction="up", horizon_sessions=5, mechanism="盈利超预期", invalidation="修正预告")],
        )
        proof = dict(
            schema_version=1,
            verified_at=rec.isoformat(),
            documents=[
                dict(role="primary", receipt_sha256=p_path.stem, quote=quote),
                dict(role="expectation", receipt_sha256=e_path.stem, quote=exp_quote),
            ],
        )
        cn_evt["material"] = {**proof, "binding_sha256": news_materials.binding_sha256(cn_evt, proof)}
        packets = {p_path: p_raw, e_path: e_raw}
        v5_events = study.eligible_events(
            {"event_records": [cn_evt]}, rec.isoformat(), require_material=True,
            material_reader=packets.get, four_arm=True, v5=True, issuer_map=imap,
        )
        self.assertEqual(len(v5_events[0]["trial_effects"]), 1)
        eff = v5_events[0]["trial_effects"][0]
        self.assertEqual((eff["instrument_id"], eff["direction"], eff["surprise"]), ("a-share:600519", 1, 1))
        # Confirm v4 strict issuer-only path still rejects non-CRM/NVDA exchange filing (backwards-compat)
        v4_events = study.eligible_events(
            {"event_records": [cn_evt]}, rec.isoformat(), require_material=True,
            material_reader=packets.get, four_arm=True, v5=False,
        )
        self.assertEqual(v4_events[0]["trial_effects"], [])

    def test_v5_r2_classifier_negation_passive_issuer_binding_and_friction_schedule(self):
        from datetime import datetime
        from pathlib import Path
        from scripts.gir_core import news_materials
        from scripts.gir_core.json_io import sha256_bytes

        # 1. Clause splitting prevents cross-sentence bridging
        bridged = study.classify_bilingual_issuer_event(
            "The company raised $2B in debt financing. Management reaffirmed no change to FY26 guidance."
        )
        self.assertFalse(bridged["matched"])

        # 2. Chinese & English negation guards fail closed
        negated_cases = (
            "本公告非盈喜公告",
            "本次业绩说明不构成正面盈利预告",
            "关于终止回购股份方案的公告",
            "控股股东取消增持计划的公告",
            "本次事项不涉及业绩预告调整",
            "Company does not raise full-year revenue guidance",
            "Management did not raise FY27 outlook",
            "No guidance was raised for the quarter",
            "This announcement is not a profit alert",
        )
        for text in negated_cases:
            with self.subTest(negated=text):
                res = study.classify_bilingual_issuer_event(text)
                self.assertFalse(res["matched"], f"Expected negated text to not match: {text!r} -> {res}")
                self.assertEqual(res["direction"], "neutral")
                self.assertEqual(res["sign"], 0)

        # 3. Passive English patterns
        passive_cases = (
            ("Full-year revenue guidance was lowered by 5%", "down", "guidance_cut"),
            ("FY27 outlook is cut amid tariff headwinds", "down", "guidance_cut"),
            ("Annual guidance reduced to $4.2B", "down", "guidance_cut"),
            ("Full-year EPS guidance was raised to $6.50", "up", "guidance_raise"),
            ("Revenue outlook is increased following strong demand", "up", "guidance_raise"),
            ("FY26 guidance lifted above prior range", "up", "guidance_raise"),
        )
        for text, exp_dir, exp_cat in passive_cases:
            with self.subTest(passive=text):
                res = study.classify_bilingual_issuer_event(text)
                self.assertTrue(res["matched"])
                self.assertFalse(res["conflict"])
                self.assertEqual(res["direction"], exp_dir)
                self.assertEqual(res["category"], exp_cat)

        # 4. "扭亏为盈" with comparative "上年同期亏损" must NOT conflict
        turnaround = study.classify_bilingual_issuer_event(
            "2026年半年度业绩预告：预计实现扭亏为盈，上年同期亏损1.2亿元"
        )
        self.assertTrue(turnaround["matched"])
        self.assertFalse(turnaround["conflict"])
        self.assertEqual(turnaround["direction"], "up")
        self.assertEqual(turnaround["sign"], 1)

        # 5. Dynamic issuer map never emits unpadded <4-digit HK numbers
        repo_root = Path(__file__).resolve().parents[1]
        imap = study.build_dynamic_issuer_map(repo_root)
        for cid, entry in imap.items():
            if entry["market"] == "hk-stock":
                for alias in entry["aliases"]:
                    if alias.isdigit():
                        self.assertGreaterEqual(len(alias), 4, f"Short bare HK numeric alias {alias!r} in {cid}")
        for bad_num in ("16", "27", "300", "700"):
            self.assertFalse(
                any(bad_num in entry["aliases"] for entry in imap.values() if entry["market"] == "hk-stock")
            )

        # 6. Short ASCII US tickers match ONLY case-sensitively with explicit ticker context/delimiters
        self.assertFalse(study._quote_mentions_issuer("The company is now expecting higher margins.", "us-stock:NOW", v5=True, issuer_map=imap))
        self.assertFalse(study._quote_mentions_issuer("Results released at 4:00 pm ET.", "us-stock:PM", v5=True, issuer_map=imap))
        self.assertFalse(study._quote_mentions_issuer("Results released at 4:00 PM ET.", "us-stock:PM", v5=True, issuer_map=imap))
        self.assertFalse(study._quote_mentions_issuer("Lower cost structure drove profits.", "us-stock:COST", v5=True, issuer_map=imap))
        self.assertFalse(study._quote_mentions_issuer("Improved (pm) margin.", "us-stock:PM", v5=True, issuer_map=imap))
        self.assertTrue(study._quote_mentions_issuer("Philip Morris (PM) raised full-year guidance.", "us-stock:PM", v5=True, issuer_map=imap))
        self.assertTrue(study._quote_mentions_issuer("$PM raised full-year guidance.", "us-stock:PM", v5=True, issuer_map=imap))
        self.assertTrue(study._quote_mentions_issuer("NYSE: PM raises full-year EPS guidance.", "us-stock:PM", v5=True, issuer_map=imap))
        self.assertTrue(study._quote_mentions_issuer("NASDAQ: COST beats consensus estimates.", "us-stock:COST", v5=True, issuer_map=imap))
        self.assertTrue(study._quote_mentions_issuer("ServiceNow (NOW) raises revenue guidance.", "us-stock:NOW", v5=True, issuer_map=imap))

        # 7. v5 verified_effects: primary quote ONLY (never unverified headline), issuer bound, market-matched exchange
        pub = datetime.fromisoformat("2026-12-05T18:00:00+08:00")
        rec = pub + timedelta(minutes=1)

        def _make_v5_event(issuer_id: str, url: str, headline: str, quote: str, *, cross_lingual: bool = False):
            raw_bytes = quote.encode("utf-8")
            sv = 2 if cross_lingual else 1
            p_path, p_raw = news_materials.encode_material(
                raw_bytes,
                dict(url=url, received_at=rec.isoformat(), source_sha256=sha256_bytes(raw_bytes), byte_length=len(raw_bytes)),
                media="text",
                schema_version=sv,
            )
            evt = dict(
                event_id="v5-check",
                revision=1,
                status="confirmed",
                source_kind="exchange",
                issuer_id=issuer_id,
                source_url=url,
                published_at=pub.isoformat(),
                received_at=rec.isoformat(),
                headline=headline,
                summary=quote,
                affected_markets=["a_share"],
                effect=dict(kind="shock", effective_at=pub.isoformat(), expires_at=(pub + timedelta(days=5)).isoformat()),
                exposures=[dict(instrument_id=issuer_id, direction="up", horizon_sessions=5, mechanism="业绩", invalidation="修正")],
            )
            if cross_lingual:
                evt["verification_mode"] = "cross_lingual_v2"
            digest_hex = p_path.name.split(".", 1)[0]
            proof = dict(
                schema_version=sv,
                verified_at=rec.isoformat(),
                documents=[dict(role="primary", receipt_sha256=digest_hex, quote=quote)],
            )
            evt["material"] = {**proof, "binding_sha256": news_materials.binding_sha256(evt, proof)}
            return evt, {p_path: p_raw}

        sse_url = "https://www.sse.com.cn/disclosure/listedinfo/announcement/2026-12-05/600519_test.html"
        sec_url = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000001/doc.htm"

        # 7a. Unverified editorial headline has "业绩预增" but verified primary quote is neutral -> REJECTED
        e_head, p_head = _make_v5_event(
            "a-share:600519", sse_url, "贵州茅台业绩预增公告", "贵州茅台召开年度股东大会。", cross_lingual=True,
        )
        ev_head = study.eligible_events({"event_records": [e_head]}, rec.isoformat(), require_material=True,
                                        material_reader=p_head.__getitem__, four_arm=True, v5=True, issuer_map=imap)
        self.assertEqual(len(ev_head), 1)
        self.assertEqual(ev_head[0]["trial_effects"], [])
        # 7b. Primary quote does NOT mention the claimed issuer -> REJECTED
        e_other, p_other = _make_v5_event(
            "a-share:600519", sse_url, "宁德时代2026FY业绩预增公告", "宁德时代2026FY业绩预增公告。",
        )
        ev_other = study.eligible_events({"event_records": [e_other]}, rec.isoformat(), require_material=True,
                                         material_reader=p_other.__getitem__, four_arm=True, v5=True, issuer_map=imap)
        self.assertEqual(len(ev_other), 1)
        self.assertEqual(ev_other[0]["trial_effects"], [])
        # 7c. Cross-market exchange domain mismatch (A-share issuer claiming sec.gov) -> REJECTED
        e_xdom, p_xdom = _make_v5_event(
            "a-share:600519", sec_url, "贵州茅台2026FY业绩预增公告", "贵州茅台2026FY业绩预增公告。",
        )
        ev_xdom = study.eligible_events({"event_records": [e_xdom]}, rec.isoformat(), require_material=True,
                                        material_reader=p_xdom.__getitem__, four_arm=True, v5=True, issuer_map=imap)
        self.assertEqual(len(ev_xdom), 1)
        self.assertEqual(ev_xdom[0]["trial_effects"], [])

        # 8. MARKET_FRICTION_SCHEDULE clarifies intraday_turnaround vs clearing_settlement
        self.assertEqual(study.MARKET_FRICTION_SCHEDULE["a-share"]["intraday_turnaround"], "T+1")
        self.assertEqual(study.MARKET_FRICTION_SCHEDULE["a-share"]["clearing_settlement"], "T+1")
        self.assertEqual(study.MARKET_FRICTION_SCHEDULE["hk-stock"]["intraday_turnaround"], "T+0")
        self.assertEqual(study.MARKET_FRICTION_SCHEDULE["hk-stock"]["clearing_settlement"], "T+2")
        self.assertEqual(study.MARKET_FRICTION_SCHEDULE["us-stock"]["intraday_turnaround"], "T+0")
        self.assertEqual(study.MARKET_FRICTION_SCHEDULE["us-stock"]["clearing_settlement"], "T+1")

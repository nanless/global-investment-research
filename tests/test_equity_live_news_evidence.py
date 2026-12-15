from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.gir_core.events import event_record_error, policy_news, visible_disclosures
from scripts.gir_core import news_materials
from scripts.models_v2 import ashare_valuation, factor_graph, hk_factor_graph, hk_state_engine, hk_valuation
from scripts.models_v2 import news_liquidity_engine as ashare
from scripts.models_v2 import us_news_liquidity_engine as us, us_valuation
from tests.test_cross_market_event_routing import bind


DAY = date(2026, 12, 3)
CUTOFF = "2026-12-03T21:39:00+08:00"


def brief(headline, summary="", **fields):
    return {"date_cst": DAY.isoformat(), "headline": headline, "summary": summary, **fields}


def save_hk_game_material(root, row):
    event, packets = bind({**row, "effect": {"kind": "policy", "effective_at": row["published_at"], "expires_at": None}},
                          "主管部门确认该游戏获准发行，上市发行人证券代码为 00700.HK。")
    for relative, packet in packets.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(packet)
    return event


class EquityLiveNewsEvidenceTests(unittest.TestCase):
    def test_repo_announcement_cannot_reverse_the_measured_liquidity_signal(self):
        row = brief(
            "央行开展 4,510 亿元隔夜逆回购，操作利率维持 1.25%",
            "同期限到期与续作相抵净回笼 2,550 亿元。",
            region="CN",
            source_url="https://www.pbc.gov.cn/zhengcehuobisi/125207/125213/125431/125475/2026120308492568945/index.html",
        )
        global_shocks, _, _ = ashare.classify_single_news_item(row, DAY, from_policy_calendar=True)
        self.assertFalse(any(shock["node_id"] == "CN_INTERBANK_LIQUIDITY" for shock in global_shocks))
        market = {"markets": {"a_share": {"pboc_total_net_100m": -2550, "pboc_op_date": DAY.isoformat()}}}
        shocks, _ = ashare.extract_liquidity_and_spillover_signals(market, {}, {}, {})
        self.assertEqual(next(shock["intensity"] for shock in shocks
                              if shock["source_id"] == "quant:pboc_omo"), -.729)

    def test_legacy_news_is_risk_only_and_a_stress_scenario_is_explicit(self):
        row = brief("交易所将融资买入最低保证金比例从80%上调至100%", region="CN")
        direct, _, _ = ashare.classify_single_news_item(row, DAY)
        official, _, _ = ashare.classify_single_news_item(row, DAY, from_policy_calendar=True)
        node_id = "CN_MARGIN_LEVERAGE_POLICY"
        self.assertLess(next(x["intensity"] for x in direct if x["node_id"] == node_id), 0)
        guarded = next(x for x in official if x["node_id"] == node_id)
        self.assertTrue(guarded["vol_only"])
        self.assertGreater(guarded["intensity"], 0)
        self.assertFalse(ashare.equity_news_in_scope({"affected_markets": ["hk-stock"]}, "a_share"))

    def test_us_inventory_and_one_company_results_do_not_create_unrelated_shocks(self):
        inventory = brief("美国商业原油库存周增 330 万桶", "战略储备下降。",
                          source_url="https://ir.eia.gov/wpsr/overview.pdf", region="US")
        g, s, _ = us.classify_us_news_item(inventory, DAY, from_policy_calendar=True)
        self.assertFalse(any(x["node_id"] == "GLOBAL_ENERGY_OPEC_WTI" for x in g))
        self.assertEqual(s, {})
        growth = brief("英伟达季度利润增长", "公司披露稀释每股收益。", region="US")
        self.assertEqual(us.classify_us_news_item(growth, DAY, from_policy_calendar=True), ([], {}, {}))
        credit = brief("私募信贷风险上升，CoreWeave 债务利差扩大", region="US")
        g, s, _ = us.classify_us_news_item(credit, DAY, from_policy_calendar=True)
        self.assertEqual(s, {})
        self.assertTrue(any(x["node_id"] == "US_HY_CCC_PRIVATE_CREDIT" and x["vol_only"] for x in g))

    def test_unstamped_rate_pricing_is_not_a_directional_market_observation(self):
        odds = {
            "fed_dec_hike_prob": "93.0%–94.1%（Polymarket 94.1% / Kalshi 93%）",
            "ecb_dec_hike_prob": "97%（预测合约参考）",
            "boe_dec_hike_prob": "80%–86%（互换参考）",
            "boj_dec_hike_prob": "96.5%–98.0%（预测合约 / 利率互换）",
            "boj_dec_hike_prob_pct": 97.25,
        }
        market = {"cross_market_linkages": {"rates_fx_chain": {
            "us2y_pct": 4.86, "us10y_pct": 5.07, "effr_pct": 3.89,
            "us2y_observation_date": "2026-11-27", "effr_observation_date": "2026-11-27",
        }}}
        market["as_of_cst"] = "2026-11-27T17:00:00+08:00"
        market["cross_market_linkages"]["crisis_correlation_brake"] = {
            "usdjpy_3d_evidence": {
                "source_url": "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml",
                "timezone": "Europe/Berlin", "local_time": "16:00", "price_type": "reference",
                "available_at": "2026-11-27T09:00:00+08:00",
                "start": {"date": "2026-11-23", "price": 160},
                "end": {"date": "2026-11-26", "price": 156},
            },
        }
        days = [date(2026, 11, day).isoformat() for day in (24, 25, 26, 27)]
        values = (160, 159, 158, 156)
        klines = {"series": {"fx_USDJPY": {"bars": [[day, v, v, v, v] for day, v in zip(days, values)]}}}
        a_shocks, a_metrics = ashare.extract_liquidity_and_spillover_signals(market, odds, klines)
        self.assertEqual((a_shocks, a_metrics), ashare.extract_liquidity_and_spillover_signals(market, {}, klines))
        self.assertTrue(all(a_metrics[name] is None for name in (
            "ecb_hike_prob_pct", "boe_hike_prob_pct", "boj_hike_prob_pct",
        )))
        us_shocks, us_metrics, status = us.extract_us_quant_signals(market, odds, klines, DAY)
        self.assertEqual((us_shocks, us_metrics, status), us.extract_us_quant_signals(market, {}, klines, DAY))
        self.assertTrue(all(us_metrics[f"{bank}_dec_hike_prob_pct"] is None for bank in ("fed", "ecb", "boe", "boj")))
        sources = {shock["source_id"] for shock in us_shocks}
        self.assertIn("quant:us_fed_real_rate", sources)
        self.assertIn("quant:boj_carry", sources)
        self.assertEqual(us_metrics["usd_jpy_3d_pct"], -2.5)
        market["cross_market_linkages"].pop("crisis_correlation_brake")
        self.assertIsNone(us.extract_us_quant_signals(market, odds, klines, DAY)[1]["usd_jpy_3d_pct"])
        self.assertIsNone(ashare.extract_liquidity_and_spillover_signals(market, odds, klines)[1]["usd_jpy_3d_pct"])

    def test_us_initial_claims_require_the_edition_and_their_own_timely_receipt(self):
        edition = "2026-12-03_1800"
        market = {"edition_id": edition, "as_of_cst": CUTOFF}
        gold = {"edition_id": edition, "as_of_short": "2026-12-03 21:33", "us_initial_claims_k": 181,
                "us_initial_claims_observation_date": "2026-11-28", "us_initial_claims_received_at": CUTOFF,
                "us_initial_claims_source": "https://www.dol.gov/ui/data.pdf"}
        shocks, metrics, _ = us.extract_us_quant_signals(market, gold, {}, DAY)
        self.assertEqual(metrics["us_initial_claims_k"], 181)
        self.assertEqual(next(s["intensity"] for s in shocks if s["source_id"] == "quant:us_growth_labor"), 0.35)

        for changes in (
            {"us_initial_claims_received_at": "2026-12-03T21:39:00.000001+08:00"},
            {"us_initial_claims_received_at": None},
            {"us_initial_claims_source": "https://www.dol.gov/newsroom/releases/eta"},
            {"us_initial_claims_observation_date": "2026-11-10"},
            {"as_of_short": "2026-12-03 21:40"},
            {"edition_id": "2026-12-03_1130"},
        ):
            with self.subTest(changes=changes):
                shocks, metrics, _ = us.extract_us_quant_signals(market, {**gold, **changes}, {}, DAY)
                self.assertIsNone(metrics["us_initial_claims_k"])
                self.assertFalse(any(s["source_id"] == "quant:us_growth_labor" for s in shocks))

    def test_japan_finance_ministry_auction_is_not_a_boj_speech(self):
        auction = brief(
            "日本 10 年期国债竞争性中标加权收益率 2.779%",
            "日本财务省公布第 385 期 10 年国债入札结果，票面利率 2.8%，中标额 1.9998 万亿日元。",
            region="JP", source_url="https://www.mof.go.jp/english/policy/jgbs/auction/calendar/eresul/eresul20261203.htm",
        )
        for classify, node in ((ashare.classify_single_news_item, "JP_CARRY_BOJ_SHOCK"),
                               (us.classify_us_news_item, "GLOBAL_BOJ_CARRY_TIC_SELL")):
            self.assertNotIn(node, {shock["node_id"] for shock in classify(auction, DAY, from_policy_calendar=True)[0]})
            event = brief("日本央行发布货币政策讲话", region="JP",
                          source_url="https://www.boj.or.jp/en/about/press/koen_2026/ko261203a.htm")
            shock, = (shock for shock in classify(event, DAY, from_policy_calendar=True)[0] if shock["node_id"] == node)
            self.assertTrue(shock["vol_only"])
            self.assertNotIn("名古屋", shock["detail_zh"])

    def test_salesforce_investor_release_is_bound_to_crm(self):
        row = brief(
            "Salesforce 公布 2027 财年第三季度业绩", "公司发布季度结果。",
            event_id="salesforce-q3-fy27-issuer-test", status="confirmed", revision=1,
            issuer_id="us-stock:CRM", source_kind="issuer", affected_markets=["us_stock"],
            source_url="https://investor.salesforce.com/news/news-details/2026/Salesforce-Delivers-Record-Third-Quarter-Fiscal-2027-Results/default.aspx",
            published_at="2026-12-03T05:30:00+08:00", received_at="2026-12-03T21:00:00+08:00",
        )
        self.assertIsNone(event_record_error(row))
        visible, = policy_news({"event_records": [row]}, CUTOFF)
        self.assertEqual(visible["issuer_id"], "us-stock:CRM")
        self.assertEqual(visible["source_url"], row["source_url"])
        impersonated = {**row, "issuer_id": "us-stock:NVDA"}
        self.assertIsNotNone(event_record_error(impersonated))
        self.assertEqual(policy_news({"event_records": [impersonated]}, CUTOFF), [])

    def test_verified_surprise_requires_forecast_before_release_and_visible_receipt(self):
        row = brief(
            "美国核心 CPI 同比增幅公布", "发布月份与同比口径均已标明。",
            region="US", status="confirmed", indicator="us_core_cpi",
            event_id="us-cpi-test", revision=1, affected_markets=["us_stock"], source_kind="authority",
            source_url="https://www.bls.gov/news.release/archives/cpi_12102026.htm",
            published_at="2026-12-03T21:30:00+08:00", received_at="2026-12-03T21:30:10+08:00",
            actual={"value": 2.9, "unit": "pct", "period": "2026-11", "basis": "yoy"},
            expectation={"value": 3.1, "unit": "pct", "period": "2026-11", "basis": "yoy",
                         "source_url": "https://www.reuters.com/markets/us/test-forecast",
                         "available_at": "2026-12-03T21:25:00+08:00"},
        )
        calendar = {"event_records": [row]}
        self.assertEqual(policy_news(calendar, "2026-12-03T21:30:09.999999+08:00"), [])
        known, = policy_news(calendar, row["received_at"])
        result, _, _ = us.classify_us_news_item(known, DAY, from_policy_calendar=True)
        self.assertTrue(result[0]["vol_only"])
        self.assertEqual(ashare.verified_news_by_revision(calendar, row["received_at"]), {})
        documents, stored = [], {}
        for role, url, at, excerpt in (
            ("primary", row["source_url"], row["received_at"], "Core CPI increased 2.9% year over year in November 2026."),
            ("expectation", row["expectation"]["source_url"], "2026-12-03T21:24:00+08:00",
             "Economists forecast core CPI to rise 3.1% year over year in November 2026."),
        ):
            raw = (f"{row['headline']}\n{row['summary']}\n{excerpt}" if role == "primary" else excerpt).encode()
            path, packed = news_materials.encode_material(raw, {
                "url": url, "received_at": at, "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
            }, media="text")
            documents.append({"role": role, "receipt_sha256": path.stem, "quote": excerpt})
            stored[path] = packed
        row["effect"] = {"kind": "shock", "effective_at": row["published_at"], "expires_at": "2026-12-04T21:30:00+08:00"}
        material = {"schema_version": 1, "verified_at": row["received_at"], "documents": documents}
        row["material"] = {**material, "binding_sha256": news_materials.binding_sha256(row, material)}
        known, = ashare.verified_news_by_revision(calendar, row["received_at"], material_reader=stored.__getitem__).values()
        result, _, _ = us.classify_us_news_item(known, DAY, from_policy_calendar=True, verified_surprise=known["surprise"])
        self.assertEqual([(x["node_id"], x["vol_only"], x["intensity"]) for x in result],
                         [("US_INFLATION_STICKINESS", False, -.36)])
        row["expectation"]["available_at"] = row["published_at"]
        row["material"]["binding_sha256"] = news_materials.binding_sha256(row, material)
        known, = policy_news(calendar, row["received_at"])
        result, _, _ = us.classify_us_news_item(known, DAY, from_policy_calendar=True)
        self.assertTrue(result[0]["vol_only"])
        self.assertGreater(result[0]["intensity"], 0)

    def test_schedule_stops_at_the_exact_time_and_ignores_background_subjects(self):
        event = {"event_id": "live-hearing-sample", "date_cst": DAY.isoformat(), "date_precision": "exact",
                 "time_cst": "23:00", "title": "美国参议院听证英伟达出口管制",
                 "expected_consensus": "也关注中资两融上调和白酒回购", "region": "US",
                 "source_url": "https://www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls",
                 "announced_at": "2026-12-03T19:00:00+08:00"}
        self.assertEqual(ashare.upcoming_equity_events({"events": [event]}, "2026-12-03T22:59:59.999999+08:00"),
                         [event])
        self.assertEqual(ashare.upcoming_equity_events({"events": [event]}, "2026-12-03T23:00:00+08:00"), [])
        self.assertEqual(ashare.upcoming_equity_events({"events": [event]}, "2026-12-03T18:59:59.999999+08:00"), [])
        a, _, _ = ashare.classify_single_news_item(event, DAY, is_scheduled_event=True, from_policy_calendar=True)
        self.assertNotIn("CN_MARGIN_LEVERAGE_POLICY", {x["node_id"] for x in a})
        _, us_stock, _ = us.classify_us_news_item(event, DAY, is_scheduled_event=True, from_policy_calendar=True)
        self.assertTrue(us_stock["NVDA"][0]["vol_only"])
        self.assertEqual(us_stock["NVDA"][0]["haircut_pct"], 0)

    def test_hk_bond_notices_and_calendar_dates_do_not_create_hkd_or_stock_shocks(self):
        calendar = {"as_of_cst": CUTOFF, "policy_briefs": [
            brief("香港两笔人民币机构政府债续发共 20 亿元", "香港金管局公布认购倍数与平均接纳价。",
                  source_url="https://www.hkma.gov.hk/eng/news-and-media/press-releases/2026/12/20261203-5/",
                  affected_markets=["hk_stock", "rates_bonds_core"]),
            brief("香港零售基建债 4286 第四期付息", "香港金管局公布适用年利率。",
                  source_url="https://www.hkma.gov.hk/eng/news-and-media/press-releases/2026/12/20261203-6/",
                  affected_markets=["hk_stock", "rates_bonds_core"]),
        ]}
        self.assertEqual(len(policy_news(calendar, CUTOFF)), 2)
        g, s, e = hk_state_engine._classify_hk_news_and_events(calendar, DAY, cutoff=CUTOFF)
        self.assertEqual((g, s, e), ([], {}, {}))
        calendar["policy_briefs"].append(brief(
            "香港银行体系总结余每日更新", "已见港元日收。",
            source_url="https://www.hkma.gov.hk/eng/data-publications-and-research/data-and-statistics/aggregate-balance/",
        ))
        g, _, _ = hk_state_engine._classify_hk_news_and_events(calendar, DAY, cutoff=CUTOFF)
        self.assertEqual([(r["node_id"], r["vol_only"]) for r in g], [("HK_LERS_AGG_BAL_VALVE", True)])

    def test_hk_same_security_conflict_is_not_resolved_by_record_order(self):
        row = brief(
            "主管部门批准游戏版号", "本条记录包含一个已标识主体。",
            status="effective", event_id="test-game-approval", revision=1,
            source_kind="authority", affected_markets=["hk_stock"],
            source_url="https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/202612/test.html",
            published_at="2026-12-03T10:00:00+08:00", received_at="2026-12-03T10:20:00+08:00",
            exposures=[{"instrument_id": "hk-stock:0700.HK", "direction": "up", "horizon_sessions": 5,
                        "mechanism": "产品获得上市资格", "invalidation": "查到撤销公告"}],
        )
        with TemporaryDirectory() as folder:
            root = Path(folder)
            verified = save_hk_game_material(root, row)
            _, direct, _ = hk_state_engine._classify_hk_news_and_events(
                {"event_records": [verified]}, DAY, cutoff=CUTOFF, evidence_root=root,
            )
            self.assertEqual(set(direct), {"00700.HK"})
            self.assertTrue(direct["00700.HK"][0]["vol_only"])
            conflicts = [row["exposures"][0], {**row["exposures"][0], "instrument_id": "hk-stock:00700.HK", "direction": "down"}]
            for exposures in (conflicts, conflicts[::-1]):
                conflicting = save_hk_game_material(root, {**row, "exposures": exposures})
                _, direct, _ = hk_state_engine._classify_hk_news_and_events(
                    {"event_records": [conflicting]}, DAY, cutoff=CUTOFF, evidence_root=root,
                )
                self.assertEqual(direct, {})

    def test_hk_named_event_expires_at_the_last_relevant_local_close(self):
        row = brief(
            "主管部门批准游戏版号", "本条记录包含一个已标识主体。",
            status="effective", event_id="test-expiry", revision=1, source_kind="authority", affected_markets=["hk_stock"],
            source_url="https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/202612/test.html",
            published_at="2026-12-03T10:00:00+08:00", received_at="2026-12-03T10:20:00+08:00",
            exposures=[{"instrument_id": "hk-stock:00700.HK", "direction": "up", "horizon_sessions": 1,
                        "mechanism": "产品获得上市资格", "invalidation": "查到撤销公告"}],
        )
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cal = {"event_records": [save_hk_game_material(root, row)]}
            before = hk_state_engine._classify_hk_news_and_events(
                cal, DAY, cutoff="2026-12-03T16:09:59.999999+08:00", evidence_root=root,
            )
            at = hk_state_engine._classify_hk_news_and_events(cal, DAY, cutoff="2026-12-03T16:10:00+08:00", evidence_root=root)
            self.assertIn("00700.HK", before[1])
            self.assertEqual(at[1], {})

    def test_hk_named_event_reprints_do_not_amplify_or_restart_the_window(self):
        row = brief(
            "主管部门批准游戏版号", "本条记录包含一个已标识主体。",
            status="confirmed", event_id="original-game-approval",
            revision=1, source_kind="authority", affected_markets=["hk_stock"],
            source_url="https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/202612/test.html",
            published_at="2026-12-03T10:00:00+08:00", received_at="2026-12-03T10:20:00+08:00",
            exposures=[{"instrument_id": "hk-stock:00700.HK", "direction": "up", "horizon_sessions": 1,
                        "mechanism": "产品获得上市资格", "invalidation": "查到撤销公告"}],
        )
        copy = {**row, "event_id": "duplicate-game-approval", "source_url": row["source_url"] + "?utm_source=amplify",
                "received_at": "2026-12-03T10:31:00+08:00"}
        cutoff = "2026-12-03T10:40:00+08:00"
        with TemporaryDirectory() as folder:
            root = Path(folder)
            first = save_hk_game_material(root, row)
            second = save_hk_game_material(root, copy)
            expected = None
            for events in ([first], [first, second], [second, first]):
                _, stocks, _ = hk_state_engine._classify_hk_news_and_events(
                    {"event_records": events}, DAY, cutoff=cutoff, evidence_root=root,
                )
                shocks = stocks["00700.HK"]
                self.assertEqual(len(shocks), 1)
                self.assertEqual(shocks[0]["source_document"], ashare.source_document_url(row["source_url"]))
                result = hk_factor_graph.propagate_hk_impulses({}, {}, direct_shocks=shocks)
                self.assertGreater(result["vol_multiplier"], 1.0)
                if expected is None:
                    expected = result
                self.assertEqual(result, expected)
            later = save_hk_game_material(root, {**copy, "received_at": "2026-12-03T16:30:00+08:00"})
            _, after, _ = hk_state_engine._classify_hk_news_and_events(
                {"event_records": [later, first]}, DAY, cutoff="2026-12-03T16:31:00+08:00", evidence_root=root,
            )
            self.assertFalse(after)

    def test_document_copies_and_conflicting_signed_entries_do_not_sum(self):
        source = "https://www.sse.com.cn/disclosure/announcement/abc.shtml"
        one = brief("交易所融资买入保证金提高", region="CN", id="one", source_url=source)
        two = brief("融资买入保证金上调", region="CN", id="two", source_url=source + "?utm_source=copy")
        ids = []
        for item in (one, two):
            g, _, _ = ashare.classify_single_news_item(item, DAY, from_policy_calendar=True)
            ids.extend(x for x in g if x["node_id"] == "CN_MARGIN_LEVERAGE_POLICY")
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(ashare.one_equity_shock_per_document(ids)), 1)
        signed = [{**row, "vol_only": False, "intensity": value} for row, value in zip(ids, (1.0, -.5))]
        checked, = ashare.one_equity_shock_per_document(signed)
        self.assertTrue(checked["vol_only"])
        self.assertEqual(checked["intensity"], 1.0)

    def test_weekly_releases_at_one_official_url_remain_distinct(self):
        url = "https://www.dol.gov/ui/data.pdf"
        previous = brief("美国初请失业金下降", id="previous-dol-release", region="US", source_url=url,
                         date_cst="2026-11-26", published_at="2026-11-26T21:30:00+08:00")
        current = brief("美国初请失业金增长", id="current-dol-release", region="US", source_url=url,
                        published_at="2026-12-03T21:30:00+08:00")
        duplicate = {**current, "id": "translated-dol-release", "source_url": url + "?utm_source=translation",
                     "date_cst": "2026-12-04"}
        shocks = []
        for item in (previous, current, duplicate):
            outcome, _, _ = us.classify_us_news_item(item, date(2026, 12, 4), from_policy_calendar=True)
            shocks.extend(outcome)
        self.assertEqual(len(shocks), 3)
        kept = ashare.one_equity_shock_per_document(shocks)
        self.assertEqual({row["source_document_day"] for row in kept}, {"2026-11-26", "2026-12-03"})
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(row["vol_only"] for row in kept))

    def test_morning_qdii_halt_stays_out_of_evening_trade_permission_and_price(self):
        halt = brief("华夏纳斯达克 ETF 513300 开市至 10:30 停牌", "一级申赎另按当日清单。",
                     affected_markets=["a_share", "us_stock"],
                     source_url="https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-12-03/513300_20261203_06CK.pdf")
        for classifier in (ashare.classify_single_news_item, us.classify_us_news_item):
            self.assertEqual(classifier(halt, DAY, from_policy_calendar=True)[2], {})
        qdii = {"code": "513300", "name": "华夏纳指ETF", "channel": "境内QDII",
                "asset_class": "equity", "region": "us", "close": 2.645,
                "deviation_pct": None, "premium_input_evidence": None}
        state = {"etf_meta": {"513300": qdii}}
        a_result, = ashare_valuation._evaluate_116_onshore_etfs(state, {}, {}, {}, {})
        u_result, = us_valuation._evaluate_us_etfs(state, {}, {}, {}, {})
        for result in (a_result, u_result):
            self.assertFalse(result["new_buy_allowed"])
            self.assertIn("折溢价待核", result["action_status_zh"])
            self.assertEqual(result["premium_haircut_pct"], 0.0)

    def test_disordered_driver_cannot_affect_historical_proxy_results_or_significance(self):
        days = [date(2026, 1, 1) + timedelta(days=i) for i in range(215)]
        weekdays = [day.isoformat() for day in days if day.weekday() < 5]
        prices = [100 + index / 20 + (index % 5) / 5 for index in range(len(weekdays))]
        target = [[day, value, value + .1, value - .1, value] for day, value in zip(weekdays, prices)]
        driver = [[day, 60, 61, 59, 60] for day in weekdays]
        corrupt = [driver[-1], *driver[:-1]]
        self.assertEqual(ashare.equity_driver_history(corrupt, 4), ([], []))
        cases = (
            (ashare_valuation.run_causal_factor_backtest,
             ({"series": {"index": {"bars": target}}},),
             ({"series": {"index": {"bars": target}, "idx_VIX": {"bars": corrupt}}},)),
            (hk_valuation.run_hk_causal_backtest,
             ({"index": target}, {}, {}),
             ({"index": target}, {"idx_VIX": ([day[0] for day in corrupt], [60] * len(corrupt))}, {})),
            (us_valuation.run_us_causal_factor_backtest,
             ({"index": target}, {}),
             ({"index": target}, {"series": {"idx_VIX": {"bars": corrupt}}})),
        )
        for evaluator, clean, invalid in cases:
            with self.subTest(evaluator=evaluator.__name__):
                results = [evaluator(*args, horizon=20, targets=(("index", "index", "fixture"),))
                           for args in (clean, invalid)]
                self.assertEqual(results[0]["targets"], results[1]["targets"])
                test_result, = results[1]["targets"]
                self.assertLess(test_result["effective_blocks"], 4)
                self.assertIsNone(test_result["dm_p_value_hln"])
                self.assertIsNone(test_result["dm_t_stat_hln"])
                self.assertFalse(results[1]["news_history_used"])

    def test_us_technology_policy_applies_to_both_a_stock_and_its_etf(self):
        state = {"quant_metrics": {"us_tech_new_cap_pct": 0.0},
                 "etf_meta": {"SMH": {"channel": "离岸美股", "asset_class": "equity", "region": "us"}}}
        stock, = us_valuation._evaluate_80_us_stocks(state, {"NVDA": {"name": "英伟达", "sector_zh": "信息技术"}}, {}, {})
        etf, = us_valuation._evaluate_us_etfs(state, {}, {}, {}, {})
        self.assertFalse(stock["new_buy_allowed"])
        self.assertFalse(etf["new_buy_allowed"])
        self.assertIn("科技新仓0%", stock["adjusted_status_zh"])
        self.assertIn("科技新仓0%", etf["action_status_zh"])

    def test_exchange_titles_keep_issuer_risk_without_direction_or_haircut(self):
        known = "2026-12-03T17:00:00+08:00"
        items = (
            (ashare.extract_company_disclosure_shocks, factor_graph.propagate_node_impulses, "a-share:600036",
             ("关于终止重大合同的公告", "关于澄清公司未中标重大合同的公告", "前三季度业绩预增公告的更正及撤回")),
            (hk_state_engine.extract_hk_disclosure_shocks, hk_factor_graph.propagate_hk_impulses, "hk-stock:02318.HK",
             ("澄清公告：並無接獲立案調查通知", "關於撤回盈利預喜的公告", "關於不再進行配售新股的公告")),
        )
        for extract, propagate, key, titles in items:
            with self.subTest(key=key):
                payload = {"captured_at": known, "rows": [{"key": key, "documents": [
                    {"title": title, "at": known} for title in titles
                ]}]}
                earlier = visible_disclosures(payload, "2026-12-03T16:59:59.999999+08:00")
                self.assertFalse(extract(earlier, DAY)[0])
                visible = visible_disclosures(payload, known)
                if key.startswith("hk-stock:"):
                    current, log, _ = extract(visible, DAY)
                    self.assertEqual(current, {})
                    self.assertEqual([row["title"] for row in log], list(titles))
                    self.assertTrue(all(row["evidence_basis"] == "exchange_title_only" and row["intensity"] == 0 for row in log))
                    shocks, = extract(visible, DAY, legacy_title_volatility=True)[0].values()
                else:
                    shocks, = extract(visible, DAY)[0].values()
                self.assertEqual(len(shocks), 3)
                self.assertTrue(all(s["vol_only"] and s["evidence_basis"] == "exchange_title_only"
                                    for s in shocks))
                result = propagate({}, {}, direct_shocks=[{**shock, "haircut_pct": 8.0} for shock in shocks])
                for field in ("total_val_adj_pct", "erp_shift_bp", "drift_5d_pct",
                              "drift_20d_pct", "tail_skew", "haircut_pct"):
                    self.assertEqual(result[field], 0.0)
                self.assertGreater(result["vol_multiplier"], 1.0)

"""Check the normal model path's version and observation evidence against current and frozen bytes."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import freeze_research_inputs as frozen, non_equity_products
from scripts import run_realtime_evaluation as runtime
from scripts.fund_observations import premium_observation, selected_premium_evidence
from scripts.models_v2 import method_cards
from scripts.models_v2.cb_reit_input_evidence import quote_input, verified_product_packet
from scripts.models_v2.fixed_income_valuation import _curve_input_row, evaluate_fixed_income_panoramic
from scripts.providers.eia_fallback import _benchmark_archive_point, _read_cas_payload, stitch_benchmark_ohlcv
from scripts.site_builder.realtime_eval_panel import render_realtime_eval_panel


ROOT = Path(__file__).resolve().parents[1]


class RealtimeInputEvidenceTests(unittest.TestCase):
    def test_same_edition_match_requires_bytes_and_receipt_before_cutoff(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            edition = "2026-12-02_1800"
            cutoff = "2026-12-02T18:33:00+08:00"
            stamp = datetime.fromisoformat("2026-12-02T18:31:00+08:00").astimezone(timezone.utc)
            for key in frozen.MODEL_REQUIRED:
                path = root / frozen.MODEL_FILES[key]
                path.parent.mkdir(parents=True, exist_ok=True)
                body = {"edition_id": edition, "as_of_cst": "2026-12-02T18:29:00+08:00"}
                if key == "gold_snapshot":
                    body["vix_close"] = 18.0
                if key == "core_klines":
                    body["series"] = {}
                path.write_text(json.dumps(body), encoding="utf-8")
            for path, content in frozen._model_version(root, stamp):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            market = root / frozen.MODEL_FILES["market_state"]
            # The edited live watermark belongs to the same edition but has different bytes.
            market.write_text(json.dumps({"edition_id": edition, "as_of_cst": cutoff, "correction": True}), encoding="utf-8")
            report = runtime.run_evaluation(root, include_ashare_panoramic=False, include_global_all_assets=False)
            self.assertEqual(report["frozen_input_comparison"]["status"], "version_differs")
            self.assertEqual(report["frozen_input_comparison"]["shared_hash_matches"],
                             {"market_state": False, "gold_snapshot": True, "core_klines": True})
            self.assertEqual(report["stress_factor_inputs"]["vix_stress"]["model_input"], 18.0)
            self.assertIsNone(report["stress_factor_inputs"]["vol_term_stress"]["model_input"])
            self.assertIsNone(report["stress_factor_inputs"]["vix_stress"]["observed_date"])

            matching = {str(frozen.MODEL_FILES[key]): sha256((root / frozen.MODEL_FILES[key]).read_bytes()).hexdigest()
                        for key in ("market_state", "gold_snapshot", "core_klines")}
            matching[str(frozen.MODEL_FILES["market_state"])] = sha256(json.dumps({
                "edition_id": edition, "as_of_cst": "2026-12-02T18:29:00+08:00",
            }).encode()).hexdigest()
            self.assertEqual(runtime._frozen_input_comparison(root, edition, cutoff, matching)["status"],
                             "same_edition_and_bytes")
            self.assertEqual(runtime._frozen_input_comparison(
                root, edition, "2026-12-02T18:30:00+08:00", matching)["status"], "no_version_by_cutoff")

    def test_results_do_not_imply_complete_factor_coverage(self):
        stress = {"observed_components": 3, "total_components": 7, "minimum_components": 4, "fsci_score_0_100": None}
        report = {"fixed_income_panoramic": {"layer1_sovereign_curves": {"nodes": {"US10Y": {}}}},
                  "channel_scores_12": {"channels": {"private_funds_trust": {"eligible": False}}},
                  "us_panoramic": {"stocks": [{"live_sec_filings": []}], "coverage": {"sec_disclosures_parsed": 0}},
                  "hk_panoramic": {"stocks": [{"ah_twin": True}, {"ah_twin": True, "live_disclosures": [{}]}],
                                   "coverage": {"disclosures_docs_parsed": 4}}}
        state = {"cross_market_linkages": {"ah_premium_radar": {"benchmarks": [{}]}}}
        cards = {c["family"]: c for c in method_cards.build_method_cards(
            "2026-12-02_1800", panoramic={}, tracks=report, market_state=state, stress=stress, allocation=None)}
        self.assertEqual(len(cards), 13)
        self.assertTrue(cards["rates"]["result_available"])
        self.assertFalse(cards["cb_reits"]["result_available"])
        self.assertFalse(cards["private"]["result_available"])
        self.assertFalse(cards["retail"]["result_available"])
        self.assertEqual(cards["us_stock"]["factor_coverage"]["observed"], 0)
        self.assertEqual(cards["us_stock"]["factor_coverage"]["denominator"], 1)
        self.assertTrue(cards["us_stock"]["result_available"])
        self.assertEqual(cards["hk_stock"]["factor_coverage"]["observed"], 1)
        self.assertIn("2 家", cards["hk_stock"]["factor_coverage"]["notes"][1])
        self.assertIn("1 对", cards["hk_stock"]["factor_coverage"]["notes"][1])
        self.assertFalse(cards["portfolio"]["result_available"])
        self.assertEqual(cards["portfolio"]["factor_coverage"]["denominator"], 7)
        self.assertIsNone(cards["private"]["factor_coverage"])
        for card in cards.values():
            files = card["method_files_sha256"]
            self.assertIn(f'models_v2/{card["implementation"]}.py', files)
            for name, hexdigest in files.items():
                self.assertEqual(hexdigest, sha256((ROOT / "scripts" / name).read_bytes()).hexdigest())
            expected = "".join(f"{name}\0{files[name]}\n" for name in sorted(files))
            self.assertEqual(card["method_source_sha256"], sha256(expected.encode()).hexdigest())

    def test_fund_prices_count_only_when_the_selected_pair_is_reproducible(self):
        day = "2026-12-02"
        cutoff = day + "T18:33:00+08:00"
        observed_at = day + "T15:00:00+08:00"
        receipt_at = day + "T18:20:00+08:00"

        yahoo = "https://query1.finance.yahoo.com/v8/finance/chart/513800.SS?interval=1d&period1=1776211200&period2=1796256000"
        tencent = "https://qt.gtimg.cn/q=sh513800"
        exchange = "https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode=513800"

        def receipt(url, when=receipt_at, digest="1"):
            return {"url": url, "received_at": when, "response_sha256": digest * 64}

        record = {"day": day, "last_nav_date": day, "close": 10, "nav": 10, "deviation_pct": 0,
                  "code": "513800", "channel": "境内QDII", "currency": "CNY", "quote_received_at": receipt_at,
                  "quality": "双渠道收盘相符", "price_sources": [receipt(yahoo), receipt(tencent, digest="2")],
                  "nav_sources": [{**receipt(exchange), "observation_date": day}]}
        nav = selected_premium_evidence(record, None, "verified_nav", cutoff)
        self.assertEqual(nav["basis"], "same_day_nav")
        self.assertTrue(nav["comparison_receipts"])
        altered = selected_premium_evidence({**record, "deviation_pct": 1}, None, "verified_nav", cutoff)
        self.assertFalse(altered["comparison_receipts"])
        self.assertFalse(selected_premium_evidence(record, None, "nav_unavailable", cutoff)["comparison_receipts"])
        stale = selected_premium_evidence({**record, "last_nav_date": "2026-11-30"}, None, "verified_nav", cutoff)
        self.assertFalse(stale["comparison_receipts"])
        early = {**record, "nav_sources": [{**receipt(exchange, "2026-12-01T18:20:00+08:00"), "observation_date": day}]}
        self.assertFalse(selected_premium_evidence(early, None, "verified_nav", cutoff)["comparison_receipts"])
        early["price_sources"] = [receipt(yahoo, day + "T14:59:00+08:00"), receipt(tencent, digest="2")]
        self.assertEqual(selected_premium_evidence(early, None, "verified_nav", cutoff)["close_status"], "部分")

        legacy = {"code": "test", "updated_at": day,
                  "premium_note": "12/02 15:00 官收 10 元，对比同刻参考净值（IOPV）10 元"}
        obs = premium_observation(legacy, day, cutoff)
        self.assertEqual(obs["premium_pct"], 0)
        selected = selected_premium_evidence(record, obs, "same_time_observed_iopv", cutoff)
        self.assertEqual(selected["basis"], "catalogue_iopv")
        self.assertEqual(selected["close_status"], "凭证齐")
        self.assertFalse(selected["comparison_receipts"])

        explicit = {"close": 10, "iopv": 10, "observed_at": observed_at, "iopv_at": observed_at,
                    "currency": "CNY", "source": "exchange", "source_kind": "exchange", **receipt(exchange)}
        obs = premium_observation({"iopv_observation": explicit}, day, cutoff)
        self.assertFalse(selected_premium_evidence(record, obs, "same_time_observed_iopv", cutoff)["comparison_receipts"])
        fee_notice = {**obs, "url": "https://query.sse.com.cn/notices/513800/fees.pdf"}
        self.assertFalse(selected_premium_evidence(record, fee_notice, "same_time_observed_iopv", cutoff)["comparison_receipts"])
        wrong_share = {**obs, "url": exchange.replace("513800", "513300")}
        self.assertFalse(selected_premium_evidence(record, wrong_share, "same_time_observed_iopv", cutoff)["comparison_receipts"])
        after_close = {**obs, "observed_at": day + "T18:00:00+08:00", "iopv_at": day + "T18:00:00+08:00"}
        self.assertFalse(selected_premium_evidence(record, after_close, "same_time_observed_iopv", cutoff)["comparison_receipts"])
        future = {**explicit, "received_at": day + "T18:34:00+08:00"}
        self.assertIsNone(premium_observation({"iopv_observation": future}, day, cutoff))

    def test_rate_archive_receipt_and_model_value_are_independent(self):
        cutoff = "2026-12-02T18:33:00+08:00"
        base = {"observed_on": "2026-12-02", "yield_pct": 0, "url": "https://example.com",
                "received_at": "2026-12-02T10:33:00+00:00", "response_sha256": "1" * 64}
        self.assertTrue(_curve_input_row("cn_2Y", 0, "archive", cutoff, base)["archive_base"]["known_by_cutoff"])
        early = {**base, "received_at": "2026-12-02T08:59:59+00:00"}
        self.assertFalse(_curve_input_row("cn_2Y", 0, "archive", cutoff, early)["archive_base"]["known_by_cutoff"])
        pre_publication = {**base, "received_at": "2026-12-02T09:29:59.999999+00:00"}
        self.assertFalse(_curve_input_row("cn_2Y", 0, "archive", cutoff, pre_publication)["archive_base"]["known_by_cutoff"])
        published = {**base, "received_at": "2026-12-02T09:30:00+00:00"}
        self.assertTrue(_curve_input_row("cn_2Y", 0, "archive", cutoff, published)["archive_base"]["known_by_cutoff"])
        late = {**base, "received_at": "2026-12-02T10:33:01+00:00"}
        self.assertFalse(_curve_input_row("cn_2Y", 0, "archive", cutoff, late)["archive_base"]["known_by_cutoff"])
        no_digest = {**base, "response_sha256": "missing"}
        self.assertFalse(_curve_input_row("cn_2Y", 0, "archive", cutoff, no_digest)["archive_base"]["known_by_cutoff"])
        shifted = _curve_input_row("cn_2Y", 1, "model_shifted", cutoff, base)
        self.assertEqual(shifted["used_yield_pct"], 1)
        self.assertEqual(shifted["archive_base"]["yield_pct"], 0)
        self.assertTrue(shifted["archive_base"]["known_by_cutoff"])

        with TemporaryDirectory() as path:
            layer = evaluate_fixed_income_panoramic(Path(path), include_backtest=False)["layer1_sovereign_curves"]
        self.assertEqual(len(layer["curve_input_evidence"]["rows"]), 24)
        self.assertFalse(any(r.get("archive_base") for r in layer["curve_input_evidence"]["rows"]))

    def test_cb_reit_quote_proof_requires_the_chosen_packet_and_actual_receipt(self):
        folder = ROOT / non_equity_products.DIR
        packet = non_equity_products.read_packet(folder)
        good, docs = verified_product_packet(folder, packet)
        self.assertEqual(good, packet)
        self.assertTrue(docs["convert"]["document_sha256"])
        self.assertEqual(verified_product_packet(folder, {**packet, "schema": 0}), ({}, {}))
        symbol = "sh688300"
        feed = packet["feeds"][symbol]
        _, market_price, quote_at = non_equity_products.read_quote(symbol, feed["text"])
        receipt = datetime.fromisoformat(feed["received_at"])
        cut_before_receipt = (receipt - timedelta(seconds=1)).isoformat()
        self.assertEqual(quote_input(packet, symbol, market_price, True, cut_before_receipt)["basis"], "quote_unverified")
        verified = quote_input(packet, symbol, market_price, True, receipt.isoformat())
        self.assertEqual(verified["basis"], "source_quote")
        self.assertEqual(verified["original_sha256"], feed["raw_sha256"])
        self.assertEqual(quote_input(packet, symbol, market_price + 1, True, receipt.isoformat())["basis"], "quote_unverified")
        self.assertEqual(quote_input(packet, symbol, market_price, False, receipt.isoformat())["basis"], "model_constant")
        early = {**feed, "received_at": (quote_at - timedelta(seconds=1)).isoformat()}
        fake = {**packet, "feeds": {**packet["feeds"], symbol: early}}
        self.assertEqual(quote_input(fake, symbol, market_price, True, receipt.isoformat())["basis"], "quote_unverified")
        fake["feeds"][symbol] = {**feed, "raw_sha256": "0" * 64}
        self.assertEqual(quote_input(fake, symbol, market_price, True, receipt.isoformat())["basis"], "quote_unverified")

    def test_commodity_stitch_origin_and_exchange_receipt_are_distinct(self):
        previous, today = "2026-12-01", "2026-12-02"
        older_pairs = [[previous, 301], [today, 300], None]
        core = [[today, 300, 300, 300, 300], [previous, None, 301, 301, 301]]
        origins = {}
        bars = stitch_benchmark_ohlcv(older_pairs, core, selected_origins=origins)
        self.assertEqual([bar[4] for bar in bars], [301, 300])
        self.assertEqual(origins, {previous: "archive", today: "core"})

        cutoff = today + "T18:33:00+08:00"
        archive = {"captured_at": today + "T18:10:30+08:00", "archive_sha256": "1" * 64}
        source = {"pairs": older_pairs, "received_at": today + "T18:10:00+08:00",
                  "source_sha256": "2" * 64, "url": "https://www.sge.com.cn/graph/Dailyhq?instid=Au99.99"}
        point = _benchmark_archive_point(archive, "cmd_Au9999", source, today, cutoff)
        self.assertTrue(point["official_exchange_receipt"])
        wrong_series = _benchmark_archive_point(archive, "cmd_AuTD", source, today, cutoff)
        self.assertTrue(wrong_series["known_by_cutoff"])
        self.assertFalse(wrong_series["official_exchange_receipt"])
        late = _benchmark_archive_point(archive, "cmd_Au9999", source, today, today + "T18:00:00+08:00")
        self.assertFalse(late["known_by_cutoff"])
        premature = _benchmark_archive_point(
            archive, "cmd_Au9999", {**source, "received_at": previous + "T18:10:00+08:00"}, today, cutoff,
        )
        self.assertFalse(premature["known_by_cutoff"])
        self.assertIsNone(_benchmark_archive_point(archive, "cmd_Au9999", source, "2026-12-03", cutoff))

        with TemporaryDirectory() as directory:
            folder = Path(directory)
            digest = "3" * 64
            (folder / (digest + ".json")).write_text("{}")
            with self.assertRaises(ValueError):
                _read_cas_payload(folder, digest)

    def test_live_shared_inputs_and_stress_evidence_render_at_normal_entry(self):
        report = runtime.run_evaluation(ROOT, include_backtest=False)
        for path, expected in report["shared_input_sha256"].items():
            self.assertEqual(sha256((ROOT / path).read_bytes()).hexdigest(), expected)
        stress = report["fsci_7factor"]
        self.assertEqual(
            {name: item["component_score"] for name, item in report["stress_factor_inputs"].items()
             if item["component_score"] is not None},
            stress["components"],
        )
        fx = report["stress_factor_inputs"]["carry_usdjpy_3d"]
        self.assertEqual(fx["reference_start_date"], stress["usdjpy_3d_reference_date"])
        bond = report["stress_factor_inputs"]["stock_bond_corr_breakdown"]
        self.assertEqual(bond["aligned_returns"], report["pair_windows"]["stock_bond"]["samples"])
        cards = {card["family"]: card["factor_coverage"] for card in report["method_cards"]}
        tracks = report["global_all_assets"]
        qdii = [r for r in tracks["us_panoramic"]["etfs"] if r["channel"] == "境内QDII"]
        self.assertEqual(cards["funds"]["denominator"], len(qdii))
        self.assertEqual({r["code"]: r.get("selected_premium_pct") for r in cards["funds"]["rows"]},
                         {r["code"]: r["effective_premium_pct"] for r in qdii})
        for fund in qdii:
            deduction = fund["return_1y_breakdown"]["iopv_excess_drag_pct"]
            self.assertEqual(fund["premium_input_evidence"]["return_1y_deduction_pct"],
                             -deduction if deduction is not None else None)
        rates = tracks["fixed_income_panoramic"]["layer1_sovereign_curves"]
        taken = [round(row["used_yield_pct"], 4) for row in cards["rates"]["rows"]]
        self.assertEqual(taken, rates["cn_curve"]["live_yields_pct"] + rates["us_curve"]["live_yields_pct"]
                         + rates["us_curve"]["tips_live_yields_pct"])
        self.assertEqual(cards["rates"]["denominator"], 24)
        self.assertEqual(cards["rates"]["derived"]["used_yield_pct"], rates["fisher_identity_check"]["live_t10yie_pct"])

        layer4 = tracks["fixed_income_panoramic"]["layer4_cb_reit_repo"]
        rows = layer4["selected_cb_reit_inputs"]
        cb_reits = cards["cb_reits"]
        self.assertEqual(cb_reits["rows"], rows)
        self.assertEqual(cb_reits["denominator"], 7)
        self.assertEqual(sum(r["role"] == "comparison" for r in rows), 3)
        self.assertEqual(cb_reits["observed"], sum(r["role"] == "calculation" and r["basis"] == "source_quote" for r in rows))
        stock = next(r for r in rows if r["code"] == "688300")
        self.assertEqual(stock["value"], layer4["cb_benchmark"]["live_118064_non_call_sample"]["stock_price"])
        reit_cash = next(r for r in rows if r["unit"] == "元/千份")
        self.assertEqual(reit_cash["role"], "comparison")
        notice = layer4["c_reits"]["property_rights_model"]["180901_distribution_announcement"]
        self.assertEqual(reit_cash["basis"], "official_terms" if notice else "missing")
        if notice:
            self.assertEqual(reit_cash["value"], round(notice["per_ten_units_rmb"] * 100, 4))
            self.assertEqual(reit_cash["disclosure_sha256"], notice["disclosure_sha256"])
        self.assertEqual(reit_cash["value"], layer4["c_reits"]["property_rights_model"]["live_180901_declared_dist_per_1000u_rmb"])

        benchmarks = tracks["commodities_panoramic"]["benchmarks"]
        by_id = {row["id"]: row for row in benchmarks}
        for family, count in (("precious", 10), ("commodities", 7)):
            self.assertEqual(cards[family]["denominator"], count)
            for row in cards[family]["rows"]:
                used = by_id[row["benchmark_id"]]
                self.assertEqual(round(row["value"], 4), used["last_close"])
                self.assertEqual(row["observed_on"], used["as_of"])
                if row["basis"] == "core":
                    self.assertFalse(row.get("selected_receipt"))

        html = render_realtime_eval_panel(report)
        self.assertIn("基准末档计算取值中直接采用且有截点前收件的交易所报价", html)
        self.assertIn("美股跨境模型中有截点前成对凭证的境内 QDII 折溢价", html)
        self.assertIn("官表实收到件（北京）", html)
        self.assertIn("可转债与公募 REITs 样本计算字段中有截点前原始行情凭证", html)
        self.assertIn("本期模型的共享资料与金融压力输入", html)
        self.assertIn("所列方法及因子源码摘要", html)
        self.assertIn("观察日或窗口", html)
        self.assertIn("已取得可用产品级资料的渠道类别 0 / 2", html)
        self.assertIn("产品覆盖分母待核", html)
        for c in report["method_cards"]:
            self.assertIn(c["method_source_sha256"], html)

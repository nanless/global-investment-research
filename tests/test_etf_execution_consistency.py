"""Regression contracts for ETF quotes, indicative prices, listing codes and permissions."""
from __future__ import annotations

from unittest import TestCase
from unittest.mock import patch

from scripts import build_site, fund_observations, non_equity_funds, screener_facts
from scripts.gir_core import tax_rules
from scripts.models_v2.dual_track_signals import _compute_price_telemetry
from scripts.site_builder.dual_track_panel import build_compact_etf_dual_track
from scripts.valuation import engine


DAY = "2026-12-15"
CUTOFF = DAY + "T19:10:00+08:00"


class EtfExecutionTests(TestCase):
    def test_london_usd_listing_and_physical_gold_legal_structure(self):
        for code, expected in (("SWDA", "IWDA"), ("EQQQ", "EQQU"), ("CSPX", "CSPX")):
            product = {"code": code, "channel": "爱尔兰UCITS", "asset_class": "equity"}
            meta = non_equity_funds.listing_metadata(product)
            self.assertEqual(meta["listing_code"], expected)
            self.assertEqual(expected + ".L", non_equity_funds.symbol_for(code, "uk-stock"))
            self.assertEqual((meta["listing_venue"], meta["quote_unit"]), ("LSE", "USD"))
            screener_facts.apply_fund_ratings([product], {}, CUTOFF, gold_locked=True)
            html = build_site.build_etfs_page({"etfs": [product]}, site_profile="reader")
            self.assertIn(f'data-watch-id="{code}"', html)
            self.assertIn(f'data-watch-code="{expected}"', html)
            self.assertIn(f'<span class="code-tag">{expected}</span>', html)
        igln = {"code": "IGLN", "channel": "爱尔兰UCITS", "asset_class": "gold"}
        self.assertEqual(tax_rules.resolve_etf_tax_profile(igln)["domicile"], "ireland_etc")
        self.assertNotIn("UCITS", non_equity_funds.listing_metadata(igln)["listing_channel"])

    def test_premium_gate_uses_unrounded_same_day_evidence(self):
        for pct in (1.99, 2.0, 2.01, 2.2307):
            row = {"code": "TEST", "channel": "境内QDII", "asset_class": "equity",
                   "premium_status": "normal", "validated_premium_pct": pct}
            valuation = engine.evaluate_etf_valuation(row)
            self.assertEqual(valuation["action_status"] == "high_risk_avoid_chasing", pct >= 2)
            proof = {"close": 100 + pct, "nav": 100, "currency": "CNY", "day": DAY,
                     "evidence": {"close_receipts": [], "comparison_receipts": []}}
            with patch.object(screener_facts, "validated_premium_observation", return_value=proof):
                screener_facts.apply_fund_ratings([row], {}, CUTOFF, gold_locked=False)
            self.assertEqual(row["premium_status"] == "high_risk", pct >= 2)

    def test_no_premium_label_for_delisting_risk_or_old_nav(self):
        item = {"code": "164824", "premium_status": "high_risk", "channel": "境内QDII",
                "action_role": "高危回避", "name": "印度市场 LOF"}
        screener_facts.apply_fund_ratings([item], {}, CUTOFF, gold_locked=False)
        self.assertIn("lof_delisting_proposal", item["risk_flags"])
        self.assertNotIn("高溢价", build_site._render_etf_role_pill_block(item))
        tier = build_site._resolve_etf_nav_tier({}, {"official_nav": 3, "official_nav_date": "2026-11-26",
                                                     "latest_close_date": DAY})
        self.assertIn("历史官净", tier["nav_tier_label"])
        self.assertIn("2026-11-26", tier["nav_tier_title"])

    def test_catalogue_notes_are_indications_and_preserve_venue(self):
        note = "12/15 15:00 官收 1.200 元，对比同刻参考净值（IOPV）1.000 元。"
        product = {"code": "159509", "updated_at": DAY, "channel": "境内QDII",
                   "premium_note": note + "当日早盘临停后复牌。12月16日开市起停牌，10:30复牌。12月15日暂停申购。"}
        stale = dict(product, updated_at="2026-12-14")
        screener_facts.apply_fund_ratings([product, stale], {}, CUTOFF, gold_locked=False)
        self.assertIn("10:30复牌", product["execution_note"])
        self.assertNotIn("10:30", stale["execution_note"])
        trade = product["fund_assessment"]["execution"]
        self.assertNotIn("creation_allowed", trade["primary"])
        self.assertIn("暂停申购", trade["primary"]["catalogue_reference"]["label"])
        self.assertEqual(trade["secondary"]["status"], "catalogue_notice")

    def test_disputed_fees_cannot_rank_as_certain_costs(self):
        item = {"code": "159687", "fee_num": 0.25, "underlying_fee_pct": 0.80,
                "lookthrough_ter_pct": 1.05, "risk_flags": ["fee_basis_disputed"]}
        self.assertIsNone(engine.evaluate_etf_valuation(item)["effective_ter_pct"])
        self.assertIsNone(build_site._effective_etf_fee(item))
        self.assertIn("总费率待核", build_site._fmt_etf_fee_td(item))
        self.assertIn("综合运作费测算", build_site._fmt_etf_fee_td(
            {"fee_num": .95, "underlying_fee_pct": 0, "lookthrough_ter_pct": 1.03}))

    def test_third_quote_of_four_and_bad_backfills(self):
        note = "513880 12/15 15:00 收盘1.100元，同刻参考净值1.000元，折溢价+10.00%。"
        base = {"on_exchange_code": "513520 / 513000 / 513880 / 159866",
                "on_exchange_premium_note": note, "source_urls": ["https://qt.gtimg.cn/q=sh513880"]}

        def view(row, cutoff=CUTOFF):
            data = {"as_of_date": DAY, "qdii_channel_comparison": [row]}
            return fund_observations.channels_view(data, [], {}, DAY, cutoff)["qdii_channel_comparison"][0]
        result = view(base)
        self.assertIsNone(result["on_exchange_premium_pct"])
        self.assertEqual(result["indicative_codes"], ["513880"])
        self.assertIn(note, result["on_exchange_premium_note"])
        self.assertIn("159866 当期同刻折溢价待核", result["on_exchange_premium_note"])
        for bad in (dict(base, source_urls=[]), dict(base, on_exchange_premium_note=note.replace("10.00", "11.00")),
                    dict(base, on_exchange_premium_note=note.replace("12/15", "12/14")),
                    dict(base, on_exchange_premium_note=note.replace("12/15", "12/16")),
                    dict(base, on_exchange_premium_note=note.replace("513880", "513000"))):
            self.assertFalse(view(bad)["paired_iopv_available"])
        self.assertFalse(view(base, DAY + "T14:30:00+08:00")["paired_iopv_available"])

    def test_actual_drawdown_window_and_observation_only(self):
        for n in (8, 150, 252, 300):
            tel = _compute_price_telemetry([1000] + [100] * (n - 2) + [90])
            self.assertEqual(tel["dd_window_bars"], min(n, 252))
            self.assertEqual(tel["dd_peak_pct"], -10 if n > 252 else -91)
            model = build_compact_etf_dual_track({"etfs": {"TEST": {**tel, "left_tier": "strong_dip"}}})["TEST"]
            self.assertEqual(model["dd_window_bars"], min(n, 252))
            self.assertFalse(model["action_authorized"])
            self.assertNotIn("抄底", model["left_badge"])

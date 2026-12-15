"""Synthetic annual-report fixtures. No data is fetched or persisted."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import build_fundamentals_ssot as builder
from scripts.gir_core import annual_cash_flow as flows
from scripts.gir_core.json_io import sha256_json
from scripts.models_v2.equity_financial_evidence import releases_available

CUT = datetime.fromisoformat("2026-05-08T20:00:00+08:00")
A, US = "a-share:600001", "us-stock:ZTEST"


def evidence(key):
    cn = key == A
    currency = "CNY" if cn else "USD"
    url = ("https://static.cninfo.com.cn/finalpage/2026-04-20/123456.PDF" if cn else
           "https://www.sec.gov/Archives/edgar/data/123456/000012345626000123/example.htm")
    issuer = {"period_start": "2025-01-01", "period_end": "2025-12-31",
              "currency": currency, "filed": "2026-04-20", "source_url": url,
              "accepted_at": "2026-04-20T14:00:00+00:00", "method": "sec_entity_fact"}
    period = {"start": "2025-01-01", "end": "2025-12-31", "currency": currency}
    digest = ("c" if cn else "b") * 64
    row = {
        "security": key, "source": {"url": url, "sha256": digest, "bytes": 1234,
            "published_at": issuer["accepted_at"], "received_at": "2026-04-20T14:13:00Z"},
        "operating_cash_flow": {**period, "scale": "millions", "value": 8, "locator": "cash flows p.85"},
        "cash_capex": {**period, "scale": "thousands", "value": 3000, "locator": "cash PP&E p.85"},
        "shares": {"security": key, "as_of": period["end"], "class": "sole_ordinary",
                   "basis": "outstanding_units", "value": 1_000_000, "locator": "capital p.103"},
    }
    binding = {"url": url, "securities": [key], "annual_fcf_sha256": sha256_json(row),
               "method": "cninfo_annual" if cn else "sec_10k", "reviewed_at": "2026-04-21T12:00:00Z"}
    if cn:
        binding.update(listing_received_at="2026-04-20T14:02:00Z", listing_sha256="a"*64)
    return row, binding, issuer


def quote(key):
    market, code = key.split(":")
    stamp = "2026-05-07T15:05:00+08:00" if key == A else "2026-05-07T16:00:01-04:00"
    return {"market": market, "key": key, "code": code, "currency": "CNY" if key == A else "USD",
            "split_dates": [], "tencent": {"exchange_time": stamp, "close": 100},
            "yahoo_closes": {"2026-05-07": 100}}


SNAP = {"goals": {"a-share": "2026-05-07", "us-stock": "2026-05-07"}, "captured_at": "2026-05-08T03:00:00Z"}


class AnnualCashFlow(unittest.TestCase):
    def test_positive_zero_and_negative_on_both_markets(self):
        for key in (A, US):
            row, binding, issuer = evidence(key)
            for spend, expected in ((3000, 5), (8000, 0), (9000, -1)):
                row["cash_capex"]["value"] = spend
                binding["annual_fcf_sha256"] = sha256_json(row)
                data = flows._verify(row, binding, issuer, CUT)
                self.assertEqual(flows.yield_pct(data, key, 100, "2026-05-07", quote(key), SNAP, CUT), expected)

    def test_refuses_wrong_class_period_scale_or_unreviewed_amount(self):
        mutations = [
            ("cash_capex", "start", "2025-04-01"), ("operating_cash_flow", "end", "2025-09-30"),
            ("cash_capex", "scale", "share"), ("cash_capex", "currency", "EUR"), ("cash_capex", "value", -2), ("cash_capex", "value", False),
            ("shares", "security", "us-stock:OTHER"), ("shares", "class", "ADR"),
            ("shares", "basis", "weighted_average"), ("shares", "value", 0),
            ("shares", "as_of", "2026-01-02"), ("shares", "locator", ""),
            ("source", "received_at", "2026-04-20T13:00:00Z"), ("source", "received_at", "2026-04-21T06:00:00"),
            ("source", "sha256", "no"), ("source", "bytes", 0),
        ]
        for key in (A, US):
            row, binding, issuer = evidence(key)
            for field, subkey, bad in mutations:
                with self.subTest(key=key, field=field, value=bad):
                    doc = deepcopy(row)
                    doc[field][subkey] = bad
                    with self.assertRaises(ValueError):
                        flows._verify(doc, {**binding, "annual_fcf_sha256": sha256_json(doc)}, issuer, CUT)
            row["operating_cash_flow"]["value"] += 1
            with self.assertRaises(ValueError):
                flows._verify(row, binding, issuer, CUT)

    def test_no_missing_split_or_future_quote_fallback(self):
        for key in (A, US):
            data = flows._verify(*evidence(key), CUT)
            q = quote(key)
            for invalid in (
                {"currency": "HKD"}, {"split_dates": ["2026-03-24"]}, {"split_dates": None},
                {"yahoo_issue": "timeout"}, {"yahoo_closes": {"2026-05-07": 90}},
                {"key": "us-stock:OTHER"}, {"tencent": {"exchange_time": "2026-05-07T10:00:00Z", "close": 100}}
                if key == US else {"tencent": {"exchange_time": "2026-05-07T01:00:00Z", "close": 100}},
            ):
                self.assertIsNone(flows.yield_pct(data, key, 100, "2026-05-07", {**q, **invalid}, SNAP, CUT))
            future = {**SNAP, "captured_at": "2026-05-08T12:00:01Z"}
            self.assertIsNone(flows.yield_pct(data, key, 100, "2026-05-07", q, future, CUT))
            self.assertIsNone(flows.yield_pct(data, key, 0, "2026-05-07", q, SNAP, CUT))

    def test_annual_identity_multiclass_and_receipt_cutoff(self):
        from scripts import cn_annual_evidence as cn, equity_annual_evidence as us
        a, ar, ai = evidence(A)
        u, ur, ui = evidence(US)
        doc = {"releases": [], "annual_cash_flows": [a, u],
               "reviewed_documents": {a["source"]["sha256"]: ar, u["source"]["sha256"]: ur}}
        state = {"as_of_cst": CUT.isoformat()}
        company = {"key": US, "sec": {"tickers": ["ZTEST"]}}
        def read():
            with patch.object(cn, "load_verified", return_value={A: ai}), \
                    patch.object(us, "read_snapshot", return_value={"rows": [company]}), \
                    patch.object(us, "verified", return_value={US: ui}):
                return flows.reviewed_flows(Path.cwd(), doc, state)
        self.assertEqual(set(read()), {A, US})
        self.assertTrue(releases_available(doc, CUT))
        company["sec"]["tickers"].append("ZTEST-B")
        self.assertEqual(set(read()), {A})
        state["cross_market_linkages"] = {"ah_premium_radar": {"benchmarks": [{"a": "600001"}]}}
        self.assertFalse(read())
        ur["reviewed_at"] = "2026-05-08T12:00:01Z"
        self.assertFalse(releases_available(doc, CUT))
        company["sec"]["tickers"].pop()
        self.assertFalse(read())

    def test_builder_propagates_verified_metric_and_no_data_remains_missing(self):
        # Real builder, isolated in-memory documents and quote packet. No database writes.
        import cn_annual_evidence as cn
        import equity_annual_evidence as us
        import equity_valuation_check as quotes
        a, ar, ai = evidence(A)
        u, ur, ui = evidence(US)
        u["cash_capex"]["value"] = 9250
        ur["annual_fcf_sha256"] = sha256_json(u)
        cash = {"releases": [], "annual_cash_flows": [a, u],
                "reviewed_documents": {a["source"]["sha256"]: ar, u["source"]["sha256"]: ur}}
        company = {"key": US, "sec": {"tickers": ["ZTEST"]}}
        packet = {**SNAP, "securities": [quote(A), quote(US)]}
        dossier = {"dossiers": {key: {} for key in (A, US, "a-share:600002")}}
        docs = {
            "equity_financial_evidence.json": cash, "market_state.json": {"as_of_cst": CUT.isoformat()},
            "deep_dossiers.json": dossier,
            "stock_challenger.json": {"stocks": [{"key": k, "assessment":
                {"valuation_price": 100, "valuation_price_day": "2026-05-07"}} for k in dossier["dossiers"]]},
        }
        with (patch.object(builder.json_io, "read_json", side_effect=lambda p: docs.get(p.name, {})),
              patch.object(builder, "_read_cas_latest", side_effect=lambda p: packet if p.name == "valuation_checks" else {}),
              patch.object(builder.gold_authorization, "gold_buy_authorized", return_value=False),
              patch.object(cn, "load_verified", return_value={A: ai}),
              patch.object(cn, "share_adjustments", return_value={}),
              patch.object(us, "read_snapshot", return_value={"rows": [company]}),
              patch.object(us, "verified", return_value={US: ui}),
              patch.object(quotes, "read_snapshot", return_value=packet)):
            output = builder.build_stock_fundamentals(builder.REPO_ROOT)
        rows = {row["canonical_id"]: row for row in output["stocks"]}
        self.assertEqual(rows[A]["fcf_yield_pct"], 5.0)
        self.assertEqual(rows[US]["fcf_yield_pct"], -1.25)
        self.assertIn("negative_fcf_guard", rows[US]["valuation_summary"]["active_guardrails"])
        self.assertNotIn("fcf_yield_pct", rows[US]["missing_fields"])
        self.assertIsNone(rows["a-share:600002"]["fcf_yield_pct"])
        self.assertIn("fcf_yield_pct", rows[US]["field_sources"])
        self.assertEqual(rows[US]["extra_verified_metrics"]["fcf_document_sha256"], u["source"]["sha256"])
        self.assertEqual(output["completeness_summary"]["core_field_coverage"]["fcf_yield_pct"]["count"], 2)

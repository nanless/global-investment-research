"""Evidence and local trading horizons through the ordinary Asian/European model entry points."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts.gir_core import events, news_materials
from scripts.models_v2 import global_satellite_valuation, hk_state_engine, hk_valuation


ROOT = Path(__file__).resolve().parents[1]
CALENDAR = ROOT / "equity/state/policy_calendar.json"
GOLD = ROOT / "gold/data_snapshot.json"
BASE_CALENDAR = json.loads(CALENDAR.read_bytes())
CUTOFF = datetime.fromisoformat(BASE_CALENDAR["as_of_cst"])
ECB_URL = "https://www.ecb.europa.eu/press/pr/date/2026/html/rate-fixture.en.html"
FORECAST_URL = "https://www.reuters.com/markets/rate-forecast-fixture/"


def exposure(symbol, direction, horizon):
    return {"instrument_id": symbol, "direction": direction, "horizon_sessions": horizon,
            "mechanism": "核证事件改变此标的对应的短期风险", "invalidation": "正式原件更正"}


def bind(item, primary_quote, *, expectation_quote=None):
    proofs, packets = [], {}
    sources = [("primary", item["source_url"], item["received_at"], primary_quote)]
    if expectation_quote is not None:
        estimate = item["expectation"]
        sources.append(("expectation", estimate["source_url"], estimate["available_at"], expectation_quote))
    for role, url, receipt, quote in sources:
        raw = (f"{item['headline']}\n{item['summary']}\n{quote}" if role == "primary" else quote).encode()
        path, packet = news_materials.encode_material(raw, {
            "url": url, "received_at": receipt, "source_sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
        }, media="text")
        proofs.append({"role": role, "receipt_sha256": path.stem, "quote": quote})
        packets[path] = packet
    material = {"schema_version": 1, "verified_at": item["received_at"], "documents": proofs}
    return {**item, "material": {**material, "binding_sha256": news_materials.binding_sha256(item, material)}}, packets


def common_record(name, url, title):
    released = (CUTOFF - timedelta(minutes=40)).isoformat()
    observed = (CUTOFF - timedelta(minutes=30)).isoformat()
    return {
        "event_id": name, "revision": 1, "source_kind": "authority", "status": "confirmed",
        "source_url": url, "headline": title, "summary": title, "published_at": released, "received_at": observed,
        "effect": {"kind": "policy", "effective_at": released, "expires_at": None},
    }


def rate_case(symbol="idx_FCHI", horizon=6, expires_at=None):
    record = common_record("ecb-decision-fixture", ECB_URL, "欧洲央行决定加息 25 基点")
    record.update(region="EU", affected_markets=["non_us_global_satellite"], exposures=[exposure(symbol, "down", horizon)])
    period = CUTOFF.date().isoformat()[:7]
    record["actual"] = {"value": 25, "unit": "bp", "period": period}
    record["expectation"] = {"value": 0, "unit": "bp", "period": period, "source_url": FORECAST_URL,
                             "available_at": (CUTOFF - timedelta(hours=2)).isoformat()}
    record["effect"]["expires_at"] = expires_at
    return bind(record, f"{period} 存款便利利率提高 25 基点。", expectation_quote=f"{period} 利率变动预期为 0 基点。")


def evaluate_with(records, evaluator, *, packets=None, scenarios=None, gold=None):
    calendar = {**BASE_CALENDAR, "event_records": records}
    files, fallback = packets or {}, news_materials.read_material
    original = Path.read_text

    def read_text(path, *args, **kwargs):
        if path == CALENDAR:
            return json.dumps(calendar)
        if path == GOLD and gold is not None:
            return json.dumps(gold)
        return original(path, *args, **kwargs)

    def read_material(root, relative):
        return files[relative] if relative in files else fallback(root, relative)

    with patch.object(Path, "read_text", read_text), patch.object(news_materials, "read_material", read_material):
        return evaluator(ROOT, include_backtest=False, extra_news=scenarios)


class CrossMarketEventRoutingTest(TestCase):
    def test_verified_ecb_signal_changes_only_covered_target_horizon(self):
        evaluate = global_satellite_valuation.evaluate_global_satellites_panoramic
        baseline = evaluate_with([], evaluate)
        record, packets = rate_case()
        self.assertNotIn("time_precision", record)
        formal, = events.policy_news({"event_records": [record]}, CUTOFF.isoformat(), purpose="direction",
                                     material_reader=packets.__getitem__)
        self.assertEqual(formal["surprise"], 25)
        result = evaluate_with([record], evaluate, packets=packets)
        old, new = ({row["code"]: row for row in result["indices"]} for result in (baseline, result))
        self.assertEqual({k: row for k, row in old.items() if k != "FCHI"},
                         {k: row for k, row in new.items() if k != "FCHI"})
        france = new["FCHI"]
        event, = france["scoped_news"]
        self.assertEqual(event["modelled_horizons"], [5])
        self.assertLess(france["drift_5d_pct"], old["FCHI"]["drift_5d_pct"])
        for field in ("drift_20d_pct", "adjusted_mispricing_pct", "vol_multiplier"):
            self.assertEqual(france[field], old["FCHI"][field])
        self.assertEqual(result["etfs"], baseline["etfs"])

        duplicate, _ = bind({**{key: value for key, value in record.items() if key != "material"},
                             "event_id": "ecb-same-doc"},
                            record["material"]["documents"][0]["quote"],
                            expectation_quote=record["material"]["documents"][1]["quote"])
        scenarios = [{"id": f"observation-{i}", "headline": f"ECB 加息观察 {i}", "region": "EU", "impact_tier": "P0",
                      "status": "proposed", "date_cst": CUTOFF.date().isoformat(), "time_cst": "10:00"} for i in range(3)]
        noisy = evaluate_with([record, duplicate], evaluate, packets=packets, scenarios=scenarios)
        france_noisy = next(row for row in noisy["indices"] if row["code"] == "FCHI")
        self.assertEqual(france_noisy["drift_5d_pct"], france["drift_5d_pct"])
        self.assertEqual(len(france_noisy["scoped_news"]), 1)

    def test_wrong_target_short_horizon_and_effect_expiry_supply_no_direction(self):
        evaluate = global_satellite_valuation.evaluate_global_satellites_panoramic
        for symbol, horizon, expiry in (
            ("idx_FTSE", 5, None),
            ("idx_FCHI", 1, None),
            ("idx_FCHI", 20, (CUTOFF + timedelta(days=1)).isoformat()),
            ("fund:us-stock:159561", 5, None),
        ):
            record, packets = rate_case(symbol, horizon, expiry)
            with self.subTest(symbol=symbol, horizon=horizon, expiry=expiry):
                result = evaluate_with([record], evaluate, packets=packets)
                self.assertFalse(any(event["modelled_horizons"] for row in result["indices"] + result["etfs"]
                                     for event in row["scoped_news"]))

    def test_hk_unverified_lineage_never_changes_market_or_company_risk(self):
        evaluate = hk_valuation.evaluate_hk_panoramic
        item = common_record("game-fixture", "https://www.nppa.gov.cn/bsfw/jggs/yxspjg/fixture.htm", "游戏版号审批确认")
        item.update(affected_markets=["hk_stock"], exposures=[exposure("hk-stock:00700.HK", "up", 2)])
        baseline = evaluate_with([], evaluate)
        candidate, packets = bind(item, "审批记录确认该游戏已获得版号，发行人股份代码 00700.HK。")
        wrong, wrong_packet = bind(item, "审批记录确认该游戏已获得版号，发行人股份代码 01810.HK。")
        for record, files in ((item, {}), (candidate, {}), (wrong, wrong_packet)):
            current = evaluate_with([record], evaluate, packets=files)
            self.assertEqual(current["stocks"], baseline["stocks"])
            self.assertEqual(current["indices"], baseline["indices"])
            self.assertEqual(current["etfs"], baseline["etfs"])
        checked = evaluate_with([candidate], evaluate, packets=packets)
        self.assertEqual(checked["indices"], baseline["indices"])
        self.assertEqual(checked["etfs"], baseline["etfs"])
        self.assertEqual({row["ticker"] for row, old in zip(checked["stocks"], baseline["stocks"]) if row != old}, {"00700.HK"})

    def test_filing_titles_remain_issuer_research_without_market_drift(self):
        evaluate = hk_valuation.evaluate_hk_panoramic
        baseline = evaluate_with([], evaluate)
        load = hk_state_engine.read_cas_latest
        at = (CUTOFF - timedelta(minutes=5)).isoformat()

        def with_title(folder):
            payload = load(folder)
            if folder.parent.name == "edition_disclosures":
                return {**(payload or {}), "captured_at": at, "rows": [*(payload or {}).get("rows", []), {
                    "key": "hk-stock:01810.HK", "documents": [{"title": "翌日披露報表 [股份購回]", "at": at}],
                }]}
            return payload

        with patch.object(hk_state_engine, "read_cas_latest", with_title):
            updated = evaluate_with([], evaluate)
        self.assertEqual(updated["indices"], baseline["indices"])
        self.assertEqual(updated["etfs"], baseline["etfs"])
        model_fields = lambda result: [{key: value for key, value in row.items()
                                         if key not in {"disclosure_count", "live_disclosures"}}
                                        for row in result["stocks"]]
        self.assertEqual(model_fields(updated), model_fields(baseline))
        self.assertGreater(updated["disclosures"]["documents_parsed"], baseline["disclosures"]["documents_parsed"])

    def test_wrong_edition_macro_fields_never_contaminate_other_markets(self):
        evaluate = global_satellite_valuation.evaluate_global_satellites_panoramic
        actual = json.loads(GOLD.read_bytes())
        future = {**actual, "as_of_short": (CUTOFF + timedelta(days=1)).strftime("%Y-%m-%d %H:%M")}
        poisoned = {**future, "ttf_gas_eur": 150.0, "brent_live_usd": 145.0, "brent_settle_usd": 144.0,
                    "vix_close": 55.0, "us10y_pct": 8.0}
        self.assertEqual(evaluate_with([], evaluate, gold=future), evaluate_with([], evaluate, gold=poisoned))

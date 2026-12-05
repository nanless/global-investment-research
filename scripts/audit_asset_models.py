"""Reconcile per-instrument receipts, native model outputs and registered outcomes."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from statistics import fmean
import sys
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import asset_news_matrix as matrix, edition_research, equity_challenger_trials
from scripts import equity_forward_trial, news_increment_trial, non_equity_benchmarks
from scripts import non_equity_commodities, non_equity_forward, non_equity_rates
from scripts.gir_core.market_inputs import select_known_shard
from scripts.providers import market_daily_evidence
from scripts.providers.http import FetchReceipt
from scripts.providers.non_us_fundamentals import satellite_cash_filter
from scripts.quote_sessions import CASH_QUOTE_SESSIONS, INDEX_QUOTE_MARKETS
from scripts.run_realtime_evaluation import run_evaluation
from scripts.state_transaction import state_read_lock


INPUTS = (
    "price_basis", "valuation_price", "valuation_price_day", "risk_price_day", "eps_source",
    "valuation_metric_used", "pe_basis", "history_days", "valuation_input_basis", "valuation_metrics",
    "premium_input_evidence", "premium_observation", "premium_basis", "nav_verified", "nav_source",
    "index_sector_weight_evidence", "country_weights", "country_weights_basis", "primary_index",
    "primary_index_basis", "lookthrough_unavailable_sleeves", "lookthrough_ter_pct", "selected_price_input",
    "input_evidence", "identified_inputs", "anchor_rate", "modified_duration", "spread_duration", "dv01_per_10k",
    "empirical_rate_stats", "empirical_rate_dur_y", "empirical_spread_dur_y", "equilibrium_theta_bp",
    "ar1_phi", "n_obs", "last_date", "estimated_growth_basis", "rate_basis", "actuarial_metrics",
)
VALUATION = (
    "base_mispricing_pct", "total_val_adj_pct", "adjusted_mispricing_pct", "fair_value_anchor",
    "live_yield_pct", "fair_yield_pct", "mispricing_bp", "current_bp", "expected_spread_bp",
    "premium_pct", "effective_premium_pct", "deviation_pct", "close", "last_close", "spdr_close", "nav",
    "score", "score_available", "effective_expected_return_1y_pct", "net_carry_roll_1y_pct",
)
CONDITIONS = (
    "action_status_zh", "adjusted_status_zh", "new_buy_allowed", "action_blocked", "gold_locked",
    "eligible", "hard_locked", "gold_lock_enforced", "direction_forecast_status", "risk_forecast_status",
    "valuation_caveat_zh", "estimate_type", "delisting_proposal", "delisting_scenario_days",
    "saudi_oil_regime", "rate_basis", "summary_zh", "sub_tracks", "red_line_alerts",
)
EXACT_TRIAL_LINKS = {
    "index:a-share:csi300_200w": "idx_sh000300", "index:a-share:sse_200w": "idx_sh000001",
    "index:hk-stock:hsi_200d": "idx_hkHSI", "index:hk-stock:hstech_200d": "idx_hkHSTECH",
    "market:hk-stock:00011.00": "idx_HSCI", "index:us-stock:sp500_200d": "idx_SPX",
    "000832": "idx_sh000832", "932047": "idx_932047", "932006": "idx_932006",
}
PUBLIC_LATE_PATH = Path("research/market-source-audits/2026-12-04-hk-us.json")
PUBLIC_LATE_EDITION = "2026-12-03_1800"
PUBLIC_LATE_CUTOFF = "2026-12-03T21:39:00+08:00"
PUBLIC_LATE_SHA256 = "3bfa3d4605a32187124dd784208927673164ac2fb7f0e76eccb93ddeb90001c9"


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return sha256(raw).hexdigest()


def stamp(value):
    try:
        timestamp = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return timestamp if timestamp.utcoffset() is not None else None


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def fields(row, keys):
    return {key: row[key] for key in keys if key in row}


def comparison(baseline, model, outcome, loss, *, archived=None):
    if loss not in {"brier", "squared_error", "absolute_error"}:
        raise ValueError("未知的试验误差单位")
    if not all(finite(value) for value in (baseline, model, outcome)):
        raise ValueError("结算缺少可复算的同口径数值")
    if loss == "brier" and (outcome not in (0, 1) or any(not 0 <= p <= 1 for p in (baseline, model))):
        raise ValueError("方向结算概率或结果超出合法范围")
    error = abs(outcome - baseline), abs(outcome - model)
    if loss in ("brier", "squared_error"):
        error = tuple(difference ** 2 for difference in error)
    if archived is not None:
        archived_seq = list(archived)
        if len(error) != len(archived_seq):
            raise ValueError("独立复算的成对误差长度与封存账不同")
        if any(abs(expected - found) > 1e-8 for expected, found in zip(error, archived_seq)):
            raise ValueError("独立复算的成对误差与封存账不同")
    return {"baseline_loss": error[0], "model_loss": error[1], "loss_reduction": error[0] - error[1]}


def forecast_lanes(known, root):
    """Keep experiments, instruments, units and intraday vs full windows separate."""
    for row in equity_forward_trial.verify_saved(root)["rows"]:
        if stamp(row["registered_at"]) > known:
            continue
        latest = row["settlement"] or {}
        if latest and stamp(latest["settled_at"]) > known:
            latest = {}
        status = "scored" if latest.get("status") == "已结算" else "excluded" if latest else "pending"
        nav = row["market"] == "us-stock" and urlsplit(row["source_urls"][0]).hostname == "www.ssga.com"
        yield row["key"], {
            "experiment": "equity_next_close", "target": "fund_nav_direction_up" if nav else "local_price_direction_up",
            "loss": "brier", "name": row["name"], "registered_kind": row["kind"],
            "window": "full_session", "origin_day": row["base_date"], "target_day": row["target_date"],
            "registered_at": row["registered_at"], "status": status, "baseline": row["p_baseline"], "model": row["p_up"],
            "origin_sources": row["source_urls"],
            "settlement": fields(latest, ("source_urls", "source_sha256", "settled_at", "observed_close", "up", "status")),
        } | (comparison(row["p_baseline"], row["p_up"], latest["up"], "brier",
                        archived=(latest["baseline_brier"], latest["brier"])) if status == "scored" else {})
    for row in non_equity_forward.load_verified(root)["rows"]:
        if stamp(row["registered_at"]) > known:
            continue
        latest = row["outcome"] if row["recorded_at"] and stamp(row["recorded_at"]) <= known else None
        base, model = row["baseline_premium_pct"], row["model_premium_pct"]
        yield matrix.row_id("fund", row["venue"], row["code"]), {
            "experiment": "fund_premium", "target": "same_observation_day_premium_pct", "loss": "absolute_error", "name": row["name"],
            "window": "registered_target", "origin_day": row["base_day"], "target_day": row["target_day"],
            "registered_at": row["registered_at"], "status": "scored" if latest else "pending",
            "baseline": base, "model": model, "registration_path": row["registration_path"],
            "registration_input_sha256": row["source_sha256"],
            "settlement": {**latest, "recorded_at": row["recorded_at"]} if latest else None,
        } | (comparison(base, model, latest["realized_premium_pct"], "absolute_error",
                        archived=(latest["baseline_error_pp"], latest["absolute_error_pp"])) if latest else {})
    for experiment, load in (("official_rate_fx", non_equity_rates.forward_results),
                             ("official_benchmark", non_equity_benchmarks.forward_results)):
        for row in load(root, known_at=known)["rows"]:
            latest = row["settlement"] or {}
            f = row["forecast"]
            status = "scored" if latest.get("status") == "已计分" else "excluded" if latest else "pending"
            base, model = f["baseline_change"], f["model_change"]
            key = f"rates:{row['id']}" if experiment == "official_rate_fx" else row["id"]
            yield key, {
                "experiment": experiment, "target": f["target"], "unit": f["unit"], "loss": "squared_error", "name": row["name"],
                "window": row["forecast_window"]["kind"], "registered_at": row["registered_at"],
                "origin_day": f["base_date"], "target_day": f["target_date"], "baseline": base, "model": model,
                "status": status, "registration_sha256": row["registration_sha256"],
                "settlement": fields(latest, ("source_url", "source_received_at", "settled_at", "observed_value",
                                              "actual_change", "evidence_sha256", "status")),
            } | (comparison(base, model, latest["actual_change"], "squared_error",
                            archived=(latest["baseline_squared_error"], latest["model_squared_error"])) if status == "scored" else {})
    commodity = non_equity_commodities.load_verified(root, known_at=known.isoformat())
    for row in commodity["forward_trial"]["rows"]:
        base, model = row["p_baseline"], row["p_up"]
        comparable = "actual_up" in row and row.get("model_brier") is not None
        status = ("scored" if row.get("score_eligible") else "observed_outside_full_window" if comparable else
                  "excluded" if row.get("terminal") else "pending")
        yield row["id"], {
            "experiment": "commodity_next_observation", "target": "same_basis_price_direction_up", "loss": "brier", "name": row["name"],
            "window": row["window"], "registered_at": row["issued_at"], "origin_day": row["origin_date"],
            "target_day": row.get("outcome_on"), "basis": row["basis"], "baseline": base, "model": model,
            "status": status, "registration_input_sha256": row["source_sha256"], "origin_sources": [row["source_url"]],
            "settlement": fields(row, ("outcome_source", "first_received_at", "outcome_value", "outcome_snapshot_sha256", "status")),
        } | (comparison(base, model, int(row["actual_up"]), "brier",
                        archived=(row["baseline_brier"], row["model_brier"])) if comparable else {})


def summarize_forecasts(records):
    groups = defaultdict(list)
    for record in records:
        key = tuple(record.get(field) for field in ("experiment", "target", "loss", "unit", "window", "basis"))
        groups[key].append(record)
    result = []
    fields = ("experiment", "target", "loss", "unit", "window", "basis")
    for key, group in groups.items():
        if len(key) != len(fields):
            raise ValueError("试验分组键维度不匹配")
        scores = [row for row in group if row["status"] == "scored"]
        result.append(dict(zip(fields, key)) | {
            "counts": dict(Counter(row["status"] for row in group)),
            "scored_target_days": len({item["target_day"] for item in scores}),
            "mean_loss_reduction": fmean(row["loss_reduction"] for row in scores) if scores else None,
        })
    return result


def trial_target(key, record, lookup, registry):
    """Never attach a proxy's realized result to its underlying investment asset."""
    if key in lookup:
        return lookup[key], "exact_registered_identifier"
    if key in EXACT_TRIAL_LINKS:
        return registry[EXACT_TRIAL_LINKS[key]]["id"], "explicit_source_instrument_crosswalk"
    if key.startswith("sector:hk-stock:"):
        candidate = f"sector:hk-stock:{record['name']}"
        if candidate in registry and urlsplit(record["origin_sources"][0]).hostname == "www.hsi.com.hk":
            return candidate, "official_sector_index_reference"
    if key.startswith(("sector:us-stock:", "market:us-stock:")) and record["target"] == "fund_nav_direction_up":
        code = key.rsplit(":", 1)[1]
        if registry.get(f"fund:us-stock:{code}"):
            path = urlsplit(record["origin_sources"][0]).path
            if path.endswith(f"/navhist-us-en-{code.lower()}.xlsx"):
                return f"fund:us-stock:{code}", "issuer_nav_of_the_fund_used_as_sector_proxy"
        if code == "SPY":
            return None, "separate_fund_nav_proxy_not_in_registry"
    if key.startswith("sector:a-share:"):
        return None, "CSI_sector_index_distinct_from_Shenwan_catalogue"
    if key == "market:a-share:000985":
        return None, "separate_CSI_all_share_benchmark_not_in_registry"
    if record["experiment"] == "commodity_next_observation":
        return None, "separate_observation_series_not_in_registry"
    return None, "unresolved_identifier"


def cone_differences(native):
    cones = {**(native.get("cones") or {})}
    for horizon in (5, 20, 60):
        if native.get(f"cone_{horizon}d"):
            cones[f"{horizon}d"] = native[f"cone_{horizon}d"]
    deltas = {}
    for horizon, cone in cones.items():
        if not isinstance(cone, dict):
            continue
        if isinstance(cone.get("price_only"), dict) and isinstance(cone.get("factor_adjusted"), dict):
            price, adjusted = cone["price_only"], cone["factor_adjusted"]
            common = ("median_pct", "lo80_pct", "hi80_pct", "lo90_pct", "hi90_pct", "cvar_05_pct", "p_up_pct")
            deltas[horizon] = {"price_only": fields(price, common), "with_all_adjustments": fields(adjusted, common),
                               "delta": {key: adjusted[key] - price[key] for key in common
                                         if finite(price.get(key)) and finite(adjusted.get(key))},
                               "basis": "joint_model_adjustments", "bars_used": cone.get("bars_used")}
        else:
            deltas[horizon] = {"basis": "one_arm_reported", "reported": cone}
    return deltas


def valuation_arithmetic(result):
    base, delta, actual = (result.get(k) for k in ("base_mispricing_pct", "total_val_adj_pct", "adjusted_mispricing_pct"))
    if not all(finite(v) for v in (base, delta, actual)):
        return None
    expected = max(-35.0, min(35.0, base + delta))
    # The native model reports rounded component and output fields.
    return {"result_pct": actual, "independent_pct": round(expected, 5), "residual_pp": round(actual - expected, 5),
            "status": "matches_reported_precision" if abs(actual - expected) <= 0.021 else "requires_reconciliation"}


def chart_reader(root, cutoff, rules):
    @cache
    def version(relative):
        raw = (root / relative).read_bytes()
        return select_known_shard(root, relative, json.loads(raw), sha256(raw).hexdigest(), cutoff.isoformat())

    @cache
    def cash_filter(generated):
        return satellite_cash_filter(cutoff.isoformat(), generated, rules, require_shard_clock=True)

    def inspect(asset):
        chart = asset.get("kline")
        if chart is None:
            return None
        selected, evidence = version(chart["file"])
        row = selected.get("series", {}).get(chart["id"])
        listed = cash_filter(evidence.get("generated_at_cst"))
        chart_venue = INDEX_QUOTE_MARKETS.get(chart["id"], asset["venue"])
        # Commodity, FX and sovereign day cutoffs differ from cash equities.
        cash = chart_venue in CASH_QUOTE_SESSIONS and asset["kind"] in {"stock", "index", "lof", "listed_fund"}
        last = next((b for b in reversed(row["bars"]) if listed(chart_venue, b[0])), None) if row and cash else None
        status = ("missing_before_cutoff" if row is None else "archived_series_flagged_stale" if row.get("stale") else
                  "closed_session_witness" if last else "series_saved_requires_own_observation_clock")
        return {"status": status, "active_chart": chart, "selected_snapshot": evidence,
                "active_chart_after_cutoff": bool(stamp(chart["generated_at"]) and stamp(chart["generated_at"]) > cutoff),
                "latest_closed_cash_day": last[0] if last else None, "latest_closed_cash_price": last[4] if last else None,
                "provider": row.get("provider") if row else None, "price_adjustment": row.get("price_adjustment") if row else None,
                "currency": row.get("currency") if row else None}
    return inspect


def model_row(model, table, native, engine, chart):
    if native is None:
        return {"engine": model, "table": table, "status": "mapping_without_native_result"}
    valuation = native.get("valuation") if isinstance(native.get("valuation"), dict) else native
    factors = valuation.get("top_drivers") or native.get("top_3_causal_drivers") or []
    declared = [d for d in factors if isinstance(d, dict)]
    engine_shards = engine.get("quote_shards") or engine.get("kline_input_evidence") or {}
    shard_file = Path(chart["active_chart"]["file"]).name if chart else ""
    recorded = (engine_shards.get(shard_file) or engine_shards.get(Path(shard_file).stem)) if shard_file else None
    witness = chart["selected_snapshot"] if chart else {}
    binding = ("receipt_hash_matches" if recorded and witness.get("sha256") == recorded.get("sha256") and witness.get("sha256")
               else "different_selector_or_version" if recorded else "not_reported_for_this_series")
    actual = native.get("values") or {}
    method = native.get("val_method_zh") or native.get("valuation_model") or native.get("method")
    if table == "layer1_sovereign_curves":
        method = "Live and fair yields, partial mean reversion and horizon-specific rate factor changes"
    elif table == "layer2_credit_spreads":
        method = "Mean-reverting credit spread with horizon-specific factor changes"
    elif table == "layer2_credit_spreads/onshore_credit_etf_ols":
        method = "Two-factor OLS on rates and credit spreads"
    return {
        "engine": model, "table": table, "status": "native_row_emitted", "native_sha256": digest(native),
        "as_reported": fields(native, ("as_of", "as_of_date", "valuation_price_day", "risk_price_day", "close_date", "currency", "unit")),
        "valuation_method": method,
        "model_inputs": fields(native, INPUTS), "valuation_values": fields(valuation, VALUATION) | fields(native, VALUATION),
        "arithmetic": valuation_arithmetic(valuation), "conditions": fields(native, CONDITIONS),
        "contract_calculation": actual if table == "layer4_cb_reit_repo" and actual else None,
        "receipt_binding": binding, "declared_chart_selector": recorded,
        "reported_factor_contributions": declared,
        "reported_nonzero_factor_count": sum(any(finite(item.get(key)) and item[key] != 0 for key in
                                                  ("val_pct", "eff_val_pct", "drift_5d_pct", "drift_20d_pct", "vol_mult_delta")) for item in declared),
        "other_reported_factor_changes": {key: value for key, value in (valuation | native).items()
                                            if key.endswith(("_adj_pct", "_bp", "_forcing_bp")) and finite(value)},
        "forecast_differences": cone_differences(native),
        "aggregate_rate_factor_deltas_bp": native.get("aggregate_factor_deltas_bp"),
        "standalone_forecast_outputs": {key: value for key, value in native.items() if key.startswith(
            ("forecast_", "expected_", "underlying_scenario_")) or key in {"cone_5d_delta_bp", "cone_20d_delta_bp",
                                                                         "cone_5d_pct", "cone_20d_pct"}},
        "evidence_assessment": native.get("evidence_assessment"),
    }


def news_trials(root, cutoff, known, lookup):
    all_pairs = news_increment_trial.stock_archive_pairs(root)
    pairs = [pair for pair in all_pairs if pair.issued <= cutoff]

    def material_bytes(path):
        return equity_challenger_trials._frozen_bytes(root, equity_challenger_trials.DIRECTORY / "news_inputs", path.stem)

    protocol = news_increment_trial.evaluate(pairs, known_at=known, material_reader=material_bytes)
    protocol["later_registrations_excluded_from_this_edition"] = sum(cutoff < pair.issued <= known for pair in all_pairs)
    lanes = defaultdict(list)
    for pair in pairs:
        if pair.instrument not in lookup:
            raise ValueError(f"新闻预测没有唯一标的 {pair.instrument}")
        _, materials_verified = news_increment_trial._event_evidence(pair, material_bytes)
        event_ids = sorted({event["event_id"] for event in pair.events})
        outcome_visible = pair.outcome_received is not None and pair.outcome_received <= known
        arms = getattr(pair, "arms", None)
        legacy_arms = getattr(pair, "legacy_arms", None)
        lanes[lookup[pair.instrument]].append({
            "protocol": pair.target.protocol, "method": pair.target.method, "basis": pair.target.basis,
            "target": pair.target.target, "horizon_sessions": pair.target.horizon_sessions,
            "origin_close": pair.origin_close.isoformat(), "issued_at": pair.issued.isoformat(),
            "target_close": pair.target_close.isoformat(), "price_and_fundamentals": pair.baseline,
            "with_news_and_surprise": pair.with_news, "prediction_difference": pair.with_news - pair.baseline,
            "event_count": len(event_ids), "event_ids": event_ids,
            "verified_event_material": bool(event_ids) and materials_verified,
            "forecasts": vars(arms) if arms is not None else (
                dict(zip(news_increment_trial.stock_news_trial.ARMS, legacy_arms)) if legacy_arms else None),
            "four_arm_status": "registered" if arms is not None else "legacy_reference",
            "execution": news_increment_trial.execution_result(pair, known) if arms is not None else None,
            "outcome": pair.outcome if outcome_visible and not pair.excluded else None,
            "outcome_received": pair.outcome_received.isoformat() if outcome_visible else None,
            "status": "excluded" if outcome_visible and pair.excluded else "observed" if outcome_visible else "pending",
        })
    return lanes, protocol


def collection_receipts(root, edition, cutoff):
    receipts = defaultdict(list)
    for batch in edition_research.read_sealed_news_collections(root, edition):
        if stamp(batch["finished_at"]) > cutoff:
            continue
        for source in batch["sources"]:
            receipts[source["name"]].append(fields(source, ("state", "url", "started_at", "finished_at", "window_complete",
                                                           "publication_precision", "error_kind", "http_status", "index_receipts")) | {
                "batch_received_at": batch["finished_at"], "requested_since": batch.get("since"),
            })
    return dict(receipts)


def source_checks(asset, chart, receipts):
    issuer = asset.get("issuer_index")
    fund = asset.get("fund_receipts") or {}
    rate = asset.get("official_rate_series")
    news = asset.get("structured_news_exposures", [])
    queried = asset.get("targeted_news_lookups", [])
    fund_kind = asset["kind"] in {"listed_fund", "lof", "reit"} and asset["venue"] in CASH_QUOTE_SESSIONS
    otc = asset.get("fund_nav_series")
    close_status = "dual_source_close" if fund.get("close_receipts") else "missing_dual_source" if fund_kind else "not_applicable"
    nav_status = ("same_day_pair" if fund.get("same_day_comparison_ready") else "off_exchange_nav_history" if otc
                  else "missing_same_day_pair" if fund_kind else "not_applicable")
    return {
        "price_history": chart,
        "issuer_index": issuer,
        "fund_close": {"status": close_status,
                       "day": fund.get("target_observation"), "receipts": fund.get("close_receipts", [])},
        "fund_nav": {"status": nav_status,
                     "latest_day": fund.get("latest_nav_observation"), "receipts": fund.get("matching_nav_receipts", []),
                     "historical_study": asset.get("specialized_fund_study"), "otc_series": otc,
                     "latest_completed_close_day": fund.get("latest_completed_close_day"),
                     "latest_session_comparison": fund.get("latest_session_comparison"),
                     "official_reference": fund.get("official_nav_reference")},
        "fund_exposure": asset.get("fund_exposure"), "fund_execution": asset.get("fund_execution"),
        "fund_turnover": fund.get("official_turnover"),
        "rate_observations": asset.get("rate_series_evidence"),
        "official_observations": rate,
        "credit": asset.get("credit_observation"), "contract_document": asset.get("product_document"),
        "as_reported_market_snapshot": asset.get("snapshot_sources") or [],
        "news": {
            "issuer_lookups": queried,
            "topic_routes_with_attempts": [route for route in asset["news_discovery_routes"] if route in receipts],
            "topic_routes_without_receipts": [route for route in asset["news_discovery_routes"] if route not in receipts],
            "matched_event_records": news,
            "eligible_direction_events": [event["event_id"] for event in news if event["direction_eligible"]],
        },
    }


def remaining_checks(asset, sources, models, trials, news_trials):
    gaps = []
    chart = sources["price_history"]
    if chart and chart["active_chart_after_cutoff"]:
        gaps.append("current_chart_file_arrived_after_cutoff")
    if chart and chart["status"] in {"missing_before_cutoff", "archived_series_flagged_stale"}:
        gaps.append(chart["status"])
    if asset["kind"] == "stock" and (sources["issuer_index"] or {}).get("status") != "checked":
        gaps.append("issuer_disclosures_not_fully_checked")
    if sources["fund_close"]["status"] == "missing_dual_source":
        gaps.append("fund_close_delivered_by_fewer_than_two_independent_sources")
    if sources["fund_nav"]["status"] == "missing_same_day_pair":
        gaps.append("fund_price_nav_does_not_have_a_verified_same_day_pair")
    if not models:
        gaps.append("no_native_model_output_for_this_registry_identity")
    if models and all(model.get("receipt_binding") != "receipt_hash_matches" for model in models):
        gaps.append("no_chart_selector_match_reported_for_this_asset_model")
    if asset["kind"] in {"stock", "sector", "index"} and any(
        (model.get("evidence_assessment") or {}).get("fundamentals", {}).get("status") in {"unavailable", "partial_coverage", "mixed"}
        for model in models
    ):
        gaps.append("fundamental_evidence_missing_or_partial")
    if not trials:
        gaps.append("no_same_instrument_forecast_registration")
    elif not any(trial["status"] == "scored" for trial in trials):
        gaps.append("no_scored_outcome_for_registered_forecasts")
    if news_trials and not any(trial["verified_event_material"] for trial in news_trials):
        gaps.append("news_ablation_has_no_verified_event_material")
    return gaps


def supplemental_price_receipts(manifest, registry, cutoff, known):
    """Verify supplied raw market observations for a separately labelled later audit."""
    bundle = json.loads(manifest.read_bytes())
    if bundle["schema_version"] != 1:
        raise ValueError("市场补核清单版本不符")
    days_by_market = {}
    for market, days in bundle["observation_days"].items():
        dates = tuple(date.fromisoformat(day).isoformat() for day in days)
        if (market not in {"hk-stock", "us-stock"} or len(dates) != 2 or dates[0] >= dates[1]
                or not all(market_daily_evidence.closing_quote_available(day, market, cutoff.isoformat()) for day in dates)):
            raise ValueError("市场补核日期必须是原班截点前当地已完成的两个现金会话")
        days_by_market[market] = dates
    h_codes = {row["code"] for row in registry.values() if row["venue"] == "hk-stock" and row["kind"] == "stock"}
    window_start = cutoff - timedelta(hours=24)
    rows = defaultdict(list)
    processed = set()
    for entry in bundle["entries"]:
        tag = entry["kind"]
        receipt = FetchReceipt(**entry["receipt"])
        at = stamp(receipt.received_at)
        selector = (tag, entry.get("code"), entry.get("day"))
        if not at or selector in processed:
            raise ValueError("市场补核收件时间无效或原件范围重复")
        processed.add(selector)
        if at > known:
            continue
        raw_path = (manifest.parent / entry["raw"]).resolve()
        if not raw_path.is_relative_to(manifest.parent.resolve()):
            raise ValueError("市场补核原件路径超出清单目录")
        raw = raw_path.read_bytes()
        if receipt.byte_length != len(raw) or receipt.source_sha256 != sha256(raw).hexdigest():
            raise ValueError("市场补核原件字节或摘要不符")
        dates = days_by_market["hk-stock" if tag.startswith("hkex_") else "us-stock"]
        output = {}
        if tag == "hkex_cash" and entry["day"] in dates:
            output = {f"hk-stock:{code}": values for code, values in market_daily_evidence.hkex_cash_day(
                raw, receipt, entry["day"], h_codes, cutoff=known.isoformat()).items()}
        elif tag == "hkex_titles" and entry["day"] in dates:
            day = entry["day"]
            if (at.astimezone(ZoneInfo("Asia/Hong_Kong")).date().isoformat() <= day
                    or market_daily_evidence.hkex_index_url(day) != receipt.url):
                raise ValueError("港股全日标题目录未完整结束或原始地址不符")
            docs, total = market_daily_evidence.hkex_index_rows(raw, day)
            counter = Counter(code + ".HK" for code, _ in docs)
            in_window = Counter(code + ".HK" for code, doc in docs if window_start < stamp(doc["at"]) <= cutoff)
            output = {f"hk-stock:{code}": {"query_day": day, "issuer_title_count": counter[code], "all_market_count": total,
                                           "issuer_title_count_in_edition_window": in_window[code],
                                           "window_complete": True, "body_verified": False} for code in h_codes}
        elif tag in ("nasdaq_price", "nasdaq_dividends", "nasdaq_titles"):
            code = entry["code"]
            identifier = f"us-stock:{code}"
            if identifier not in registry:
                raise ValueError("Nasdaq 补核标的未登记")
            symbol = market_daily_evidence.NASDAQ_SYMBOLS.get(code, code)
            if tag == "nasdaq_price":
                observations = market_daily_evidence.nasdaq_price_days(raw, receipt, symbol, dates, cutoff=known.isoformat())
                output[identifier] = {"observations": observations, "two_days_available": set(observations) == set(dates),
                                      "provider_price_label": "Close/Last", "split_review": "unavailable"}
            elif tag == "nasdaq_dividends":
                if receipt.url != market_daily_evidence.nasdaq_url(symbol, "dividends"):
                    raise ValueError("Nasdaq 派息原始地址不符")
                try:
                    dividends = market_daily_evidence.nasdaq_cash_dividends(raw, receipt, symbol, dates, cutoff=known.isoformat())
                except (ValueError, KeyError, TypeError) as exc:
                    output[identifier] = {"cash_distributions_on_requested_dates": None, "status": "source_data_unavailable",
                                          "issue": str(exc), "split_review": "unavailable"}
                else:
                    output[identifier] = {"cash_distributions_on_requested_dates": dividends, "status": "cash_dividend_table_read",
                                          "split_review": "unavailable"}
            else:
                titles, counts = market_daily_evidence.nasdaq_filing_index(raw, receipt, symbol, window_start, cutoff)
                output[identifier] = {**counts, "candidate_count": len(titles), "window_complete": False, "body_verified": False}
        else:
            raise ValueError("市场补核原件范围不符")
        for identifier, values in output.items():
            if identifier in registry:
                rows[identifier].append({"kind": tag, "receipt": receipt.as_dict(), "data": values,
                                         "timing": "after_model_cutoff" if at > cutoff else "visible_by_model_cutoff"})
    return rows


def publishable_late_evidence(root, manifest, *, known_at):
    """Export fields independently parsed from the supplied privately retained originals."""
    cutoff, known = stamp(PUBLIC_LATE_CUTOFF), stamp(known_at)
    if not known or not cutoff < known <= datetime.now(timezone.utc):
        raise ValueError("公开补核查证时限无效")
    registry = _late_stock_registry(Path(root))
    manifest = Path(manifest)
    actual = supplemental_price_receipts(manifest, registry, cutoff, known)
    receipts, assets = {}, {}

    def remember(proof):
        key = digest(proof)[:20]
        receipts[key] = proof
        return key

    for identifier, packets in sorted(actual.items()):
        prices, news, actions = [], [], None
        for packet in packets:
            if packet["timing"] != "after_model_cutoff":
                raise ValueError("本补核样本只导出晚于原班次的收件")
            kind, values = packet["kind"], packet["data"]
            receipt = remember(packet["receipt"])
            if kind == "hkex_cash":
                prices.append(fields(values, ("date", "close", "currency", "shares_traded", "turnover", "previous_close_printed",
                                              "line_sha256", "entitlement_status", "entitlement")) | {
                    "price_basis": "HKEX Closing", "receipt": receipt})
            elif kind == "nasdaq_price":
                prices.extend(fields(row, ("date", "close", "currency", "shares_traded")) | {
                    "price_basis": "Nasdaq Close/Last", "receipt": receipt} for row in values["observations"].values())
            elif kind == "hkex_titles":
                news.append({"provider": "HKEX", "query_day": values["query_day"],
                             "candidate_count": values["issuer_title_count_in_edition_window"],
                             "status": "official_title_index_late_receipt", "receipt": receipt})
            elif kind == "nasdaq_titles":
                news.append({"provider": "Nasdaq/QuoteMedia", "candidate_count": values["candidate_count"],
                             "status": "third_party_filing_date_leads_only", "receipt": receipt})
            elif kind == "nasdaq_dividends":
                cash = values["cash_distributions_on_requested_dates"]
                actions = {"status": values["status"], "split_review": "unavailable", "receipt": receipt,
                           "records": [fields(row, ("ex_date", "cash_per_share")) for row in cash] if cash is not None else None}
        assets[identifier] = {"prices": sorted(prices, key=lambda row: row["date"]), "news_index": news, "cash_actions": actions}
    return {
        "schema_version": 1, "edition_id": PUBLIC_LATE_EDITION, "original_cutoff": PUBLIC_LATE_CUTOFF,
        "latest_receipt_at": max((item["received_at"] for item in receipts.values()), key=stamp),
        "query_window_start": (cutoff - timedelta(hours=24)).isoformat(),
        "observation_days": json.loads(manifest.read_bytes())["observation_days"], "receipts": receipts, "assets": assets,
    }


def _late_stock_registry(root, *, require_edition=True):
    doc = matrix.read(root, matrix.STATE / "deep_dossiers.json")
    if doc["edition_id"] != PUBLIC_LATE_EDITION:
        if require_edition:
            raise ValueError("补核样本与原班次股票登记册不符")
        return None
    return {identifier: {"venue": identifier.split(":", 1)[0], "code": identifier.split(":", 1)[1], "kind": "stock"}
            for identifier in doc["dossiers"] if identifier.startswith(("hk-stock:", "us-stock:"))}


def read_public_late_evidence(root, edition, cutoff):
    """Match the checked source audit to the original edition without updating its evidence."""
    cutoff = cutoff if isinstance(cutoff, datetime) else stamp(cutoff)
    if edition != PUBLIC_LATE_EDITION or cutoff != stamp(PUBLIC_LATE_CUTOFF):
        return None
    root = Path(root)
    path = root / PUBLIC_LATE_PATH
    if not path.is_file():
        return None
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != PUBLIC_LATE_SHA256:
        raise ValueError("公开补核样本与固定摘要不符")
    data = json.loads(raw)
    if (set(data) != {"schema_version", "edition_id", "original_cutoff", "latest_receipt_at", "query_window_start",
                      "observation_days", "receipts", "assets"} or data["schema_version"] != 1
            or data["edition_id"] != edition or stamp(data["original_cutoff"]) != cutoff
            or stamp(data["query_window_start"]) != cutoff - timedelta(hours=24)):
        raise ValueError("公开补核证据的期号、时窗或格式不符")
    registry = _late_stock_registry(root, require_edition=False)
    if registry is not None and set(data["assets"]) != registry.keys():
        raise ValueError("公开补核证据与原班次港美股全池标识不符")
    if Counter(identifier.split(":", 1)[0] for identifier in data["assets"]) != {"hk-stock": 75, "us-stock": 80}:
        raise ValueError("公开补核证据的原始港美股分母不符")
    days = data["observation_days"]
    if (set(days) != {"hk-stock", "us-stock"} or any(len(pair) != 2 or pair[0] >= pair[1]
            or not all(market_daily_evidence.closing_quote_available(day, venue, cutoff.isoformat()) for day in pair)
            for venue, pair in days.items())):
        raise ValueError("公开补核日不是原班截点前已完成的本地交易日")
    used = set()
    latest = stamp(data["latest_receipt_at"])
    if not latest or latest > datetime.now(timezone.utc):
        raise ValueError("公开补核实收时间无效")

    def validate_receipt(reference, url):
        receipt = data["receipts"].get(reference) or {}
        received = stamp(receipt.get("received_at"))
        if (set(receipt) != {"url", "received_at", "source_sha256", "byte_length"} or receipt["url"] != url
                or not received or not cutoff < received <= latest or not re.fullmatch(r"[0-9a-f]{64}", receipt["source_sha256"])
                or type(receipt["byte_length"]) is not int or receipt["byte_length"] <= 0 or digest(receipt)[:20] != reference):
            raise ValueError("公开补核收件的证券、来源、时间或摘要不符")
        used.add(reference)
        return received

    for identifier, asset in data["assets"].items():
        venue, code = identifier.split(":", 1)
        hong_kong = venue == "hk-stock"
        symbol = market_daily_evidence.NASDAQ_SYMBOLS.get(code, code)
        if set(asset) != {"prices", "news_index", "cash_actions"} or [q["date"] for q in asset["prices"]] != days[venue]:
            raise ValueError("公开补核记录缺少同挂牌地两日价格")
        expected_currency, price_basis = ("HKD", "HKEX Closing") if hong_kong else ("USD", "Nasdaq Close/Last")
        for price in asset["prices"]:
            day = price["date"]
            allowed = {"date", "currency", "close", "shares_traded", "price_basis", "receipt"}
            if hong_kong:
                allowed |= {"turnover", "line_sha256", "previous_close_printed", "entitlement", "entitlement_status"}
            if (set(price) != allowed or price["currency"] != expected_currency or price["price_basis"] != price_basis
                    or not finite(price["close"]) or price["close"] <= 0
                    or type(price["shares_traded"]) is not int or price["shares_traded"] < 0):
                raise ValueError("公开补核的收盘价、成交量、币种或报价字段不符")
            if hong_kong:
                if (not re.fullmatch(r"[0-9a-f]{64}", price["line_sha256"]) or type(price["turnover"]) is not int
                        or price["turnover"] < 0 or not finite(price["previous_close_printed"])
                        or price["entitlement_status"] not in {"not_listed", "listed", "unavailable"}
                        or (price["entitlement_status"] == "listed") != bool(price["entitlement"])
                        or (price["entitlement"] is not None and (not isinstance(price["entitlement"], str) or len(price["entitlement"]) > 250))):
                    raise ValueError("港股官表价格片段或除权状态不符")
                url = market_daily_evidence.ah_quote_evidence.official_url(day)
            else:
                url = market_daily_evidence.nasdaq_url(symbol, "prices", days[venue])
            received = validate_receipt(price["receipt"], url)
            if not market_daily_evidence.closing_quote_available(day, venue, received.isoformat()):
                raise ValueError("公开补核价格早于该当地交易日关闭")
        wanted = days[venue] if hong_kong else [None]
        if sorted((entry.get("query_day") for entry in asset["news_index"]), key=str) != sorted(wanted, key=str):
            raise ValueError("公开补核公告目录未对应同一原查询窗")
        for entry in asset["news_index"]:
            provider, status = ("HKEX", "official_title_index_late_receipt") if hong_kong else (
                "Nasdaq/QuoteMedia", "third_party_filing_date_leads_only")
            allowed = {"provider", "status", "candidate_count", "receipt"}
            if hong_kong:
                allowed.add("query_day")
            if (set(entry) != allowed or entry["provider"] != provider or entry["status"] != status
                    or type(entry["candidate_count"]) is not int or entry["candidate_count"] < 0):
                raise ValueError("公开补核公告计数或状态不符")
            url = market_daily_evidence.hkex_index_url(entry["query_day"]) if hong_kong else market_daily_evidence.nasdaq_filing_url(symbol)
            received = validate_receipt(entry["receipt"], url)
            if hong_kong and received.astimezone(ZoneInfo("Asia/Hong_Kong")).date().isoformat() <= entry["query_day"]:
                raise ValueError("港股目录实收早于全日查询结束")
        actions = asset["cash_actions"]
        if actions is not None:
            if hong_kong or set(actions) != {"status", "split_review", "receipt", "records"} or actions["split_review"] != "unavailable":
                raise ValueError("公开补核除权证据身份不符")
            records = actions["records"]
            if (actions["status"] == "source_data_unavailable" and records is not None
                    or actions["status"] == "cash_dividend_table_read" and not isinstance(records, list)
                    or actions["status"] not in {"source_data_unavailable", "cash_dividend_table_read"}
                    or any(set(event) != {"ex_date", "cash_per_share"} or event["ex_date"] not in days[venue]
                           or not finite(event["cash_per_share"]) or event["cash_per_share"] < 0 for event in records or ())):
                raise ValueError("公开补核派息口径或观察日无效")
            validate_receipt(actions["receipt"], market_daily_evidence.nasdaq_url(symbol, "dividends"))
    if used != data["receipts"].keys() or max(stamp(data["receipts"][ref]["received_at"]) for ref in used) != latest:
        raise ValueError("公开补核证据清单有多余来源或截止收件不符")
    return data


def build_audit(root, *, realtime_eval=None, inventory=None, audit_models=None,
                settlement_cutoff=None, supplemental_market_manifest=None):
    """Use the published model cutoff and a separately bounded outcome-receipt horizon."""
    root = Path(root).resolve()
    with state_read_lock(root):
        evaluation = realtime_eval if realtime_eval is not None else run_evaluation(root, include_backtest=False)
        raw = audit_models if audit_models is not None else {}
        if inventory is None:
            inventory = matrix.build_matrix(root, realtime_eval=evaluation, include_models=False, audit_models=raw)
        elif (inventory["edition_id"] != evaluation["edition_id"]
              or stamp(inventory["as_of_cst"]) != stamp(evaluation["snapshot_cutoff_cst"])):
            raise ValueError("审计使用的模型和标的目录必须是同班同截点")
        elif audit_models is None:
            registry = {row["id"]: {**row, "models": {}, "aliases": list(row["aliases"])} for row in inventory["assets"]}
            matrix.attach_model_results(root, registry, evaluation, False, raw)
        cutoff = stamp(inventory["as_of_cst"])
        known = cutoff if settlement_cutoff is None else stamp(settlement_cutoff)
        if not known or not cutoff <= known <= datetime.now(timezone.utc):
            raise ValueError("结算核对时钟须带时区，且在原班截点与当前时刻之间")
        by_id = {row["id"]: row for row in inventory["assets"]}
        later_market = (supplemental_price_receipts(Path(supplemental_market_manifest), by_id, cutoff, known)
                        if supplemental_market_manifest else {})
        lookup = {key: next(iter(ids)) for key, ids in matrix.aliases(by_id).items()}
        chart = chart_reader(root, cutoff, matrix.read(root, matrix.STATE / "market_state.json").get("calendar_overrides", []))
        receipts = collection_receipts(root, inventory["edition_id"], cutoff)
        per_asset_trials = defaultdict(list)
        outside = defaultdict(list)
        unresolved = set()
        late_registrations = Counter()
        for key, record in forecast_lanes(known, root):
            if stamp(record["registered_at"]) > cutoff:
                late_registrations[record["experiment"]] += 1
                continue
            identifier, relation = trial_target(key, record, lookup, by_id)
            tagged = {"trial_instrument_id": key, "registry_relation": relation, **record}
            if identifier:
                per_asset_trials[identifier].append(tagged)
            else:
                if relation == "unresolved_identifier":
                    unresolved.add(key)
                outside[key].append(tagged)
        per_asset_news, news_protocol = news_trials(root, cutoff, known, lookup)
        rows = []
        for asset_id, asset in by_id.items():
            chart_proof = chart(asset)
            models = [model_row(name, table, native, raw["engines"][name], chart_proof)
                      for name, table, native in raw["rows"].get(asset_id, ())]
            observed = source_checks(asset, chart_proof, receipts)
            forecasts = per_asset_trials.get(asset_id, [])
            news_registrations = per_asset_news.get(asset_id, [])
            rows.append(fields(asset, ("id", "code", "name", "venue", "kind", "aliases", "portfolio_region",
                                       "asset_class", "access_channel", "related_assets", "quote_proxy", "proxy_for")) | {
                "potential_news_topics": asset["topics"], "source_checks": observed, "model_rows": models,
                "registered_trials": forecasts, "trial_comparisons": summarize_forecasts(forecasts),
                "news_ablation_registrations": news_registrations,
                "supplemental_market_receipts": later_market.get(asset_id, []),
                "remaining_checks": remaining_checks(asset, observed, models, forecasts, news_registrations),
            })
    all_models = [model for row in rows for model in row["model_rows"]]
    counts = {
        "registry_rows": len(rows), "rows_with_native_model": sum(bool(row["model_rows"]) for row in rows),
        "native_model_rows": len(all_models), "model_rows_with_a_receipt_hash_match": sum(
            model.get("receipt_binding") == "receipt_hash_matches" for model in all_models),
        "model_rows_with_reported_nonzero_drivers": sum(model.get("reported_nonzero_factor_count", 0) > 0 for model in all_models),
        "model_rows_with_joint_price_cone_difference": sum(any(cone.get("delta") for cone in model.get("forecast_differences", {}).values())
                                                           for model in all_models),
        "active_charts_after_cutoff": sum((row["source_checks"]["price_history"] or {}).get("active_chart_after_cutoff", False) for row in rows),
        "matched_registered_trials": sum(len(row["registered_trials"]) for row in rows),
        "distinct_trial_targets_outside_registry": len(outside),
        "verified_trials_outside_registry": sum(len(records) for records in outside.values()),
        "later_trial_registrations_excluded_from_this_edition": dict(late_registrations),
        "trial_statuses": dict(Counter(item["status"] for row in rows for item in row["registered_trials"])),
        "scored_trials_by_window": dict(Counter(item["window"] for row in rows for item in row["registered_trials"]
                                                if item["status"] == "scored")),
        "assets_with_scored_trials": sum(any(item["status"] == "scored" for item in row["registered_trials"]) for row in rows),
        "verified_news_ablation_rows": news_protocol["verified_event_rows"],
        "assets_with_supplemental_market_receipts": sum(bool(row["supplemental_market_receipts"]) for row in rows),
        "supplemental_receipts_by_kind": dict(Counter(receipt["kind"] for row in rows for receipt in row["supplemental_market_receipts"])),
    }
    issues = [{"id": row["id"], "engine": model["engine"], "table": model["table"], "arithmetic": model["arithmetic"]}
              for row in rows for model in row["model_rows"]
              if (model.get("arithmetic") or {}).get("status") == "requires_reconciliation"]
    engines = {key: fields(value, ("edition_id", "as_of_cst", "as_of_date", "input_sha256", "data_provenance",
                                    "quote_shards", "kline_input_evidence", "coverage", "active_factor_radar", "factor_graph"))
               for key, value in raw["engines"].items()}
    return {
        "edition_id": inventory["edition_id"], "model_cutoff": cutoff.isoformat(), "settlement_cutoff": known.isoformat(),
        "statistics": counts, "model_entry_points": inventory["models"], "engine_evidence": engines,
        "topic_source_receipts": receipts, "unmatched_trial_identifiers": sorted(unresolved),
        "separate_trial_targets": [{"id": key, "records": records, "comparisons": summarize_forecasts(records)}
                                    for key, records in sorted(outside.items())],
        "unreconciled_model_arithmetic": issues, "shared_input_sha256": evaluation["shared_input_sha256"],
        "news_ablation_protocol": news_protocol, "assets": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=matrix.ROOT)
    parser.add_argument("--asset", action="append", default=[], help="Registered identifier or exact alias")
    parser.add_argument("--settlement-known-at", help="Optional later outcome cutoff. Model inputs stay fixed.")
    parser.add_argument("--supplemental-market-manifest", type=Path, help="Verify supplied raw quote and index receipts separately.")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    result = build_audit(args.root, settlement_cutoff=args.settlement_known_at,
                         supplemental_market_manifest=args.supplemental_market_manifest)
    if args.summary and args.asset:
        parser.error("--summary and --asset are mutually exclusive")
    if args.asset:
        keys = set(args.asset)
        result["assets"] = [row for row in result["assets"] if keys & {row["id"], *row["aliases"]}]
        if keys - {key for row in result["assets"] for key in (row["id"], *row["aliases"])}:
            parser.error("Unknown asset identifier")
    if args.summary:
        result.pop("assets")
        result.pop("engine_evidence")
        result["separate_trial_targets"] = [{"id": row["id"], "reason": row["records"][0]["registry_relation"],
                                             "n": len(row["records"])} for row in result["separate_trial_targets"]]
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    errors = (result["unmatched_trial_identifiers"] or result["unreconciled_model_arithmetic"]
              or any(engine["status"] != "ok" for engine in result["model_entry_points"].values()))
    return int(args.check and bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())

"""Open-World News, Disclosure, Event Calendar & Multi-Market Liquidity Engine.

Converts ALL live structured & unstructured repository streams into auditable, deduplicated,
strictly causal Factor Graph impulses (zero third-party dependencies):
  1. Quantitative liquidity & global cross-market spillovers from `market_state.json`,
     `gold/data_snapshot.json` (incl. HY/CCC OAS, CoreWeave CDS, SRF, TGA, MOVE),
     `equity_funding_study.json` (China 3Y AAA credit spread), `klines/core.json` (KOSPI, TAIEX,
     SOX, NIFTY, USDJPY, Oil, Copper, CN/US 10Y), `a_share_industries.json` (278d Shenwan 31
     crowding), and `edition_inventory` + `etf_universe.json` (181 ETF IOPV premiums & high-risk flags).
  2. Open-world bilingual news & scheduled event mapping (`policy_calendar.json` briefs &
     upcoming 14d events + optional live external news / counterfactual global scenarios).
     Upcoming un-released scheduled events expand uncertainty cones (`vol_only=True`) without
     fabricating directional tilts; elapsed calendar placeholders (`age_days > 0`) are dropped.
  3. Exchange official filings (`edition_disclosures/<edition>/latest.json`) parsed with
     negative-first governance guards and exact `at` timestamps.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, time
from hashlib import sha256
import gzip
import json
import math
from pathlib import Path
import re
from typing import Any

if "." in __package__:
    from ..a_share_industries import materialize as materialize_industries
    from ..market_risk_cards import _fx_three_day_change
    from ..gir_core.gold_authorization import gold_buy_authorized
    from ..gir_core.market_inputs import select_known_shard
    from ..gir_core.news_materials import primary_source_digest, read_material
    from ..non_equity_funds import VENUES
    from ..quote_sessions import CASH_QUOTE_SESSIONS, INDEX_QUOTE_MARKETS, closing_quote_available, valid_iso_date
    from ..providers.non_us_fundamentals import satellite_cash_filter
    from ..gir_core.events import (
        INACTIVE_STATES, NON_DIRECTIONAL_STATES, cutoff_time, news_status,
        policy_news, scheduled_events, source_document_url, visible_disclosures,
    )
else:
    from a_share_industries import materialize as materialize_industries
    from market_risk_cards import _fx_three_day_change
    from gir_core.gold_authorization import gold_buy_authorized
    from gir_core.market_inputs import select_known_shard
    from gir_core.news_materials import primary_source_digest, read_material
    from non_equity_funds import VENUES
    from quote_sessions import CASH_QUOTE_SESSIONS, INDEX_QUOTE_MARKETS, closing_quote_available, valid_iso_date
    from providers.non_us_fundamentals import satellite_cash_filter
    from gir_core.events import (
        INACTIVE_STATES, NON_DIRECTIONAL_STATES, cutoff_time, news_status,
        policy_news, scheduled_events, source_document_url, visible_disclosures,
    )
from .factor_graph import (
    FACTOR_NODES,
    RINGS,
    SHENWAN_L1,
    saturate_intensity,
    time_decay,
)
from .etf_inventory_helper import load_enriched_etf_inventory, validated_premium_observation
from .ashare_index_rebalance import is_ftse_china_review, read_review, reviewed_rebalance


def equity_news_in_scope(item: dict[str, Any], market: str) -> bool:
    """Unscoped material can be monitored, but an explicit scope must be respected."""
    markets = item.get("affected_markets")
    return markets is None or (isinstance(markets, list) and (
        not markets or market in {value.replace("-", "_") for value in markets if isinstance(value, str)}
    ))


def equity_news_document(item: dict[str, Any], fallback_day: date) -> dict[str, str]:
    """Use the original publication day for documents served from a recurring URL."""
    published_at = item.get("published_at")
    try:
        day = cutoff_time(published_at).date() if published_at else fallback_day
    except (TypeError, ValueError):
        day = fallback_day
    return {"source_document": source_document_url(item.get("source_url")),
            "source_document_day": day.isoformat()}


def one_equity_shock_per_document(shocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Repeated coverage of one source does not create independent factor observations."""
    unique = []
    documents: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for shock in shocks:
        source = shock.get("source_document")
        if not source:
            unique.append(shock)
            continue
        kind = shock.get("source_type", "")
        when = (shock.get("date_cst", "") if kind == "scheduled_event"
                else shock.get("source_document_day", shock.get("date_cst", "")))
        key = (source, kind, shock["node_id"], shock.get("dedup_bucket", ""), when)
        documents.setdefault(key, []).append(shock)
    for rows in documents.values():
        signed = [row for row in rows if not row.get("vol_only")]
        strongest = min(signed or rows, key=lambda row: (-abs(row["intensity"]), row["source_id"]))
        if any(row["intensity"] * strongest["intensity"] < 0 for row in signed):
            strongest = {**strongest, "intensity": abs(strongest["intensity"]), "vol_only": True,
                         "detail_zh": "同一原件对该因子的方向证据冲突，仅作波动观察"}
        unique.append(strongest)
    return unique


def equity_driver_history(rows, value_column: int, *, positive_only: bool = False) -> tuple[list[str], list[float]]:
    """Reject a driver with duplicate or reversed dates before any historical binary search."""
    days: list[str] = []
    values: list[float] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= value_column:
            continue
        value = _safe_float(row[value_column])
        if value is None or (positive_only and value <= 0):
            continue
        day = valid_iso_date(str(row[0])[:10])
        if day is None or (days and days[-1] >= day):
            return [], []
        days.append(day)
        values.append(value)
    return days, values


def verified_news_by_revision(calendar, cutoff, **source_checks):
    return {(item["event_id"], item["revision"]): item
            for item in policy_news(calendar, cutoff, purpose="direction", **source_checks)
            if item.get("event_id") and item.get("revision") is not None}


def upcoming_equity_events(calendar: dict[str, Any], cutoff: str, **source_checks) -> list[dict[str, Any]]:
    """Keep known schedules until their occurrence, never treat them as released outcomes."""
    stop = cutoff_time(cutoff)
    upcoming = []
    for event in scheduled_events(calendar, cutoff, **source_checks):
        if not source_document_url(event.get("source_url")):
            continue
        try:
            day = date.fromisoformat(event["date_cst"])
            raw_clock = event.get("time_cst")
            if isinstance(raw_clock, str) and re.fullmatch(r"\d\d:\d\d(?::\d\d)?", raw_clock):
                if datetime.combine(day, time.fromisoformat(raw_clock), tzinfo=stop.tzinfo) <= stop:
                    continue
            elif event.get("date_precision") == "exact" or day < stop.date():
                continue
        except (KeyError, TypeError, ValueError):
            continue
        upcoming.append(event)
    return upcoming


def _sealed_equity_shard(frozen_input, selection, key, relative, cutoff):
    evidence = selection["shards"].get(key, {"status": "unavailable"})
    selection_key = f"selected_shard:{key}"
    docs = frozen_input["inputs"]
    selected = docs.get(selection_key)
    status = evidence["status"]
    if status == "unavailable" and selected is None:
        return {}, evidence
    if (status not in {"current_file", "published_archive"} or not selected or selection["as_of_cst"] != cutoff
            or evidence["sha256"] != frozen_input["source_sha256"].get(selection_key)
            or evidence["generated_at_cst"] != selected["generated_at_cst"]
            or cutoff_time(evidence["known_at"]) > cutoff_time(cutoff)):
        raise ValueError(f"A 股历史行情的封存版本或可得时刻无效 {key}")
    if status == "published_archive":
        snapshot_path, witness_path, _ = evidence["paths"]
        snapshot = docs.get(f"quote_proof:{snapshot_path}") or {}
        witness = docs.get(f"quote_proof:{witness_path}") or {}
        if (not snapshot or not witness or evidence["edition"] != snapshot.get("edition")
                or evidence["edition"] != witness.get("edition")
                or evidence["known_at"] != witness.get("archived_at_cst")
                or snapshot.get("files", {}).get(f"assets/klines/{Path(relative).name}") != evidence["sha256"]
                or (witness.get("files", {}).get(relative) or {}).get("sha256") != evidence["sha256"]):
            raise ValueError(f"A 股历史行情缺少相符的发布见证 {key}")
    return selected, evidence


def load_equity_model_shard(repo, filename, cutoff, calendar_overrides=None, *, frozen_input=None, frozen_key=None):
    """Select a retained quote bundle and admit only completed observations from it."""
    relative = f"equity/state/klines/{filename}"
    current, digest = {}, ""
    if frozen_input is None:
        try:
            raw = (repo / relative).read_bytes()
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                current, digest = parsed, sha256(raw).hexdigest()
        except (OSError, ValueError):
            pass
    sealed_selection = frozen_input["inputs"].get("selected_equity_quote_shards") if frozen_input else None
    if sealed_selection is not None:
        selected, evidence = _sealed_equity_shard(frozen_input, sealed_selection, frozen_key, relative, cutoff)
    else:
        selected, evidence = select_known_shard(
            repo, relative, current, digest, cutoff, frozen_input=frozen_input, frozen_key=frozen_key,
        )
    if not selected:
        return {"series": {}, "input_evidence": evidence}
    end = min(cutoff_time(cutoff), cutoff_time(selected["generated_at_cst"]))
    allowed = satellite_cash_filter(end.isoformat(), calendar_overrides=calendar_overrides, london_delay=14)
    market_labels = {"A股": "a-share", "港股": "hk-stock", "美股": "us-stock", "离岸美股": "us-stock"}
    listings = {channel: item[0] for channel, item in VENUES.items()}
    series = {}
    for symbol, item in (selected.get("series") or {}).items():
        raw_market = item.get("market")
        market = listings.get(item.get("group")) or INDEX_QUOTE_MARKETS.get(symbol) or market_labels.get(raw_market, raw_market)
        if symbol.startswith(("idx_sh", "idx_sz", "idx_bj")):
            market = "a-share"
        elif symbol.startswith("idx_hk"):
            market = "hk-stock"
        if symbol == "idx_VIX":
            market = "us-stock"
        bars = [
            bar for bar in item.get("bars") or []
            if isinstance(bar, list) and len(bar) >= 5 and (day := valid_iso_date(bar[0])) and (
                allowed(market, day) if market in CASH_QUOTE_SESSIONS
                else day <= end.date().isoformat()
            )
        ]
        series[symbol] = {**item, "bars": bars, "latest_date": bars[-1][0] if bars else None}
    return {**selected, "series": series, "input_evidence": evidence}


def capture_equity_shard_dependencies(closure, relative_paths, cutoff):
    """Retain the published shard and its two manifests when the active shard was late."""
    for relative in relative_paths:
        if relative.parent != Path("equity/state/klines"):
            continue
        raw = (closure.root / relative).read_bytes()
        _, evidence = select_known_shard(closure.root, relative.as_posix(), json.loads(raw), sha256(raw).hexdigest(), cutoff)
        for filename in evidence.get("paths", ()):
            closure.bytes(closure.root / filename)


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").replace(",", "")
        if not s:
            return None
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _first_valid(*vals: float | None) -> float | None:
    for v in vals:
        if v is not None:
            return v
    return None


def _parse_iso_date(raw: Any, fallback: date) -> date:
    if not raw:
        return fallback
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return fallback


def _series_return_pct(series: dict[str, Any], kid: str, lookback: int) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    closes = [
        float(b[4])
        for b in bars
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
    ]
    if len(closes) <= lookback:
        return None
    base = closes[-(lookback + 1)]
    last = closes[-1]
    return (last / base - 1.0) * 100.0 if base > 0 else None


def _series_diff(series: dict[str, Any], kid: str, lookback: int) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    closes = [
        float(b[4])
        for b in bars
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float))
    ]
    if len(closes) <= lookback:
        return None
    return closes[-1] - closes[-(lookback + 1)]


def _series_last(series: dict[str, Any], kid: str) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    for b in reversed(bars):
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)):
            return float(b[4])
    return None


def _read_cas_latest(folder: Path) -> dict[str, Any] | None:
    latest = folder / "latest.json"
    if not latest.exists():
        return None
    try:
        ptr = json.loads(latest.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(ptr, dict):
        return None
    sha = ptr.get("sha256")
    if not sha:
        return ptr
    for ext in (".json", ".json.gz"):
        cand = folder / f"{sha}{ext}"
        if cand.exists():
            if ext == ".json.gz":
                return json.loads(gzip.decompress(cand.read_bytes()).decode("utf-8"))
            return json.loads(cand.read_text(encoding="utf-8"))
    return None


def get_latest_shenwan_vintage(
    ind_data: dict[str, Any], cutoff: str | None = None, calendar_overrides=None,
) -> tuple[str | None, dict[str, dict[str, list[float]]]]:
    """Merge eligible history and corrections through the latest completed session."""
    if not ind_data.get("vintages"):
        return None, {}
    known_at = cutoff_time(cutoff) if cutoff else None
    days = materialize_industries(
        ind_data, known_at=known_at, through=known_at.date().isoformat() if known_at else None,
    )
    if known_at:
        days = {day: row for day, row in days.items()
                if closing_quote_available(day, "a-share", known_at.isoformat(), calendar_overrides)}
    return max(days, default=None), days


def extract_sector_crowding_shocks(
    ind_data: dict[str, Any],
    cutoff: str | None = None,
    calendar_overrides=None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Compute 278d Shenwan L1 valuation & absolute+relative crowding across all 31 sectors.

    Fixes R1 Review H7:
      - Absolute structural concentration check (`vol_share >= 20%` -> 高度拥挤, catches Electronics 29.8%).
      - Minimum activity floor (`vol_share >= 4.0% or turnover >= 3.0%`) prevents percentile-only false
        alarms on tiny-share value sectors like Banks (`vol_share=2.36%, turn=2.18%`).
    """
    last_day, days = get_latest_shenwan_vintage(ind_data, cutoff, calendar_overrides)
    if not last_day or not days:
        return {}, {}

    sorted_days = sorted(days.keys())
    hist_pe: dict[str, list[float]] = {}
    hist_pb: dict[str, list[float]] = {}
    hist_dp: dict[str, list[float]] = {}
    hist_vol_share: dict[str, list[float]] = {}
    hist_turn: dict[str, list[float]] = {}

    for d in sorted_days:
        day_map = days.get(d) or {}
        for code, row in day_map.items():
            if not isinstance(row, list) or len(row) < 7:
                continue
            pe, pb, turn, vshare, dp = (
                _safe_float(row[2]),
                _safe_float(row[3]),
                _safe_float(row[4]),
                _safe_float(row[5]),
                _safe_float(row[6]),
            )
            if pe is not None and pe > 0:
                hist_pe.setdefault(code, []).append(pe)
            if pb is not None and pb > 0:
                hist_pb.setdefault(code, []).append(pb)
            if dp is not None and dp >= 0:
                hist_dp.setdefault(code, []).append(dp)
            if vshare is not None and vshare >= 0:
                hist_vol_share.setdefault(code, []).append(vshare)
            if turn is not None and turn >= 0:
                hist_turn.setdefault(code, []).append(turn)

    def _pctile(arr: list[float], cur: float | None) -> float | None:
        if cur is None or not arr:
            return None
        return round(100.0 * sum(1 for x in arr if x <= cur) / len(arr), 1)

    latest_map = days[last_day]
    shocks_by_sec: dict[str, list[dict[str, Any]]] = {}
    metrics: dict[str, dict[str, Any]] = {}

    for code, name_zh in SHENWAN_L1.items():
        row = latest_map.get(code)
        if not isinstance(row, list) or len(row) < 7:
            continue
        close = _safe_float(row[0])
        chg_pct = _safe_float(row[1])
        pe = _safe_float(row[2])
        pb = _safe_float(row[3])
        turn = _safe_float(row[4])
        vshare = _safe_float(row[5])
        dp = _safe_float(row[6])

        pe_arr = hist_pe.get(code, [])
        pb_arr = hist_pb.get(code, [])
        vs_arr = hist_vol_share.get(code, [])
        tr_arr = hist_turn.get(code, [])

        pe_pct = _pctile(pe_arr, pe)
        pb_pct = _pctile(pb_arr, pb)
        vs_pct = _pctile(vs_arr, vshare)
        tr_pct = _pctile(tr_arr, turn)

        pe_med = sorted(pe_arr)[len(pe_arr) // 2] if pe_arr else None
        pb_med = sorted(pb_arr)[len(pb_arr) // 2] if pb_arr else None
        vs_med = sorted(vs_arr)[len(vs_arr) // 2] if vs_arr else None

        crowding_intensity = 0.0
        crowded_level = "正常"
        if vshare is not None and turn is not None and vs_pct is not None and tr_pct is not None:
            # Tier 1: Absolute extreme market-share crowding (e.g. Electronics absorbing 20–30% of A-shares!)
            if vshare >= 20.0 or (vshare >= 15.0 and vs_pct >= 88.0):
                crowding_intensity = min(1.5, 0.70 + max(0.0, (vshare - 18.0) / 18.0))
                crowded_level = "高度拥挤"
            # Tier 2: Elevated share + high relative turnover, subject to absolute activity floor
            elif (
                (vshare >= 12.0 and tr_pct >= 75.0)
                or ((vshare >= 4.0 or turn >= 3.5) and vs_pct >= 92.0 and tr_pct >= 88.0)
            ):
                crowding_intensity = 0.55
                crowded_level = "偏热警戒"
            # Tier 3: Contrarian deeply uncrowded cold-water sector
            elif vs_pct <= 10.0 and tr_pct <= 15.0:
                crowding_intensity = -0.20
                crowded_level = "冷清低位"

        if abs(crowding_intensity) > 1e-6:
            shocks_by_sec.setdefault(name_zh, []).append(
                {
                    "node_id": "SECTOR_TRADING_CROWDING",
                    "intensity": round(crowding_intensity, 3),
                    "label_zh": f"{name_zh}成交拥挤度({crowded_level})",
                    "reason_zh": (
                        f"占全市场成交 {vshare:.2f}%（{len(vs_arr)}日分位 {vs_pct:.0f}%），"
                        f"换手率 {turn:.2f}%（分位 {tr_pct:.0f}%）"
                    ),
                }
            )

        metrics[name_zh] = {
            "code": code,
            "sector_zh": name_zh,
            "as_of": last_day,
            "history_days": len(vs_arr),
            "close": close,
            "chg_pct": chg_pct,
            "pe": pe,
            "pb": pb,
            "dp": dp,
            "turnover_pct": turn,
            "vol_share_pct": vshare,
            "pe_median_hist": round(pe_med, 2) if pe_med is not None else None,
            "pb_median_hist": round(pb_med, 2) if pb_med is not None else None,
            "vol_share_median_hist": round(vs_med, 2) if vs_med is not None else None,
            "pe_pctile": pe_pct,
            "pb_pctile": pb_pct,
            "vol_share_pctile": vs_pct,
            "turnover_pctile": tr_pct,
            "crowded_level": crowded_level,
        }

    return shocks_by_sec, metrics


def extract_liquidity_and_spillover_signals(
    market_state: dict[str, Any],
    gold_snapshot: dict[str, Any],
    core_klines: dict[str, Any],
    funding_study: dict[str, Any] | None = None,
    *, root: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Deterministically extract quantitative liquidity, credit & cross-market spillover shocks."""
    shocks: list[dict[str, Any]] = []
    markets = market_state.get("markets") or {}
    a_sh = markets.get("a_share") or {}
    hk = markets.get("hk_stock") or {}
    linkages = market_state.get("cross_market_linkages") or {}
    rates_fx = linkages.get("rates_fx_chain") or {}
    rates_core = market_state.get("rates_bonds_core") or {}
    cn_rates = rates_core.get("cn_rates") or {}
    series = core_klines.get("series") or {}

    def _emit(
        node_id: str,
        intensity: float,
        source_id: str,
        title_zh: str,
        detail_zh: str,
        dedup_bucket: str,
    ) -> None:
        if abs(intensity) < 0.05:
            return
        shocks.append(
            {
                "node_id": node_id,
                "intensity": round(intensity, 3),
                "source_type": "quant_liquidity_market",
                "source_id": source_id,
                "title_zh": title_zh,
                "detail_zh": detail_zh,
                "dedup_bucket": dedup_bucket,
                "age_days": 0.0,
                "vol_only": False,
            }
        )

    # 1. US Nominal & Real Rates (US10Y / DFII10 / CN-US spread)
    us10y = _first_valid(_safe_float(rates_fx.get("us10y_pct")), _series_last(series, "rate_US10Y"))
    dfii10 = _first_valid(
        _safe_float(rates_fx.get("dfii10_pct")),
        _safe_float(gold_snapshot.get("dfii10_live_pct")),
        _safe_float(gold_snapshot.get("dfii10_fred_official_pct")),
        _series_last(series, "rate_DFII10"),
    )
    cgb10y = _first_valid(
        _safe_float(a_sh.get("cgb10y_pct")),
        _safe_float(cn_rates.get("cgb10y_pct")),
        _series_last(series, "rate_CN10Y"),
    )
    us10y_20d_chg = _series_diff(series, "rate_US10Y", 20)
    dfii10_20d_chg = _series_diff(series, "rate_DFII10", 20)
    spread_bp = (
        (cgb10y - us10y) * 100.0
        if (cgb10y is not None and us10y is not None)
        else _safe_float(rates_fx.get("cn_us_10y_spread_bp"))
    )

    if us10y is not None or dfii10 is not None:
        lvl_press = 0.0
        if us10y is not None:
            lvl_press += max(-0.8, min(1.0, (us10y - 4.10) / 0.90))
        if dfii10 is not None:
            lvl_press += max(-0.6, min(0.9, (dfii10 - 1.90) / 1.00))
        chg_press = 0.0
        if us10y_20d_chg is not None:
            chg_press += max(-0.6, min(0.6, us10y_20d_chg / 0.35))
        if dfii10_20d_chg is not None:
            chg_press += max(-0.5, min(0.5, dfii10_20d_chg / 0.30))
        total_rate = max(-1.5, min(1.6, 0.55 * lvl_press + 0.45 * chg_press))
        title_str = (
            f"美债10Y {us10y:.2f}% / 实际利率 {dfii10:.2f}%"
            if (us10y is not None and dfii10 is not None)
            else "美债利率状态"
        )
        _emit(
            "US_REAL_RATE_SHOCK",
            total_rate,
            "quant:us_rates",
            title_str,
            f"中美10Y利差 {spread_bp or 0.0:.0f}bp，20日美债变化 {us10y_20d_chg or 0.0:+.2f}pct",
            "us_rates",
        )

    # 2. US/HKD Offshore Liquidity Stress (SOFR-EFFR, SRF, TGA, MOVE, HKMA, HIBOR, USDHKD, DXY, VIX)
    sofr = _first_valid(_safe_float(rates_fx.get("sofr_pct")), _safe_float(rates_fx.get("sofr")))
    effr = _first_valid(_safe_float(rates_fx.get("effr_pct")), _safe_float(rates_fx.get("effr")))
    hibor_1m = _first_valid(_safe_float(rates_fx.get("hibor_1m_pct")), _safe_float(rates_fx.get("hibor_1m")))
    hkma_bal = _safe_float(rates_fx.get("hkma_agg_bal_hkd_100m"))
    usdhkd = _first_valid(_safe_float(rates_fx.get("usd_hkd")), _series_last(series, "fx_USDHKD"))
    srf_usd_b = _safe_float(gold_snapshot.get("srf_usd_b"))
    tga_usd_b = _safe_float(gold_snapshot.get("tga_usd_b"))
    move_idx = _safe_float(gold_snapshot.get("move_index_close"))
    dxy = _first_valid(_safe_float(rates_fx.get("dxy")), _series_last(series, "fx_DXY"))
    vix = _first_valid(_safe_float(gold_snapshot.get("vix_close")), _series_last(series, "idx_VIX"))

    liq_stress = 0.0
    stress_notes: list[str] = []
    if sofr is not None and effr is not None:
        sofr_gap_bp = (sofr - effr) * 100.0
        if sofr_gap_bp > 5.0:
            liq_stress += min(0.45, (sofr_gap_bp - 5.0) / 18.0)
        stress_notes.append(f"SOFR-EFFR {sofr_gap_bp:+.0f}bp")
    if srf_usd_b is not None and srf_usd_b >= 10.0:
        liq_stress += min(0.40, srf_usd_b / 60.0)
        stress_notes.append(f"联储SRF ${srf_usd_b:.1f}B")
    if tga_usd_b is not None and tga_usd_b >= 800.0:
        liq_stress += min(0.25, (tga_usd_b - 750.0) / 700.0)
        stress_notes.append(f"TGA ${tga_usd_b:.0f}B")
    if move_idx is not None and move_idx >= 95.0:
        liq_stress += min(0.35, (move_idx - 85.0) / 45.0)
        stress_notes.append(f"MOVE {move_idx:.1f}")
    if hkma_bal is not None:
        if hkma_bal < 600.0:
            liq_stress += min(0.35, (600.0 - hkma_bal) / 300.0)
        stress_notes.append(f"HKMA总结余 {hkma_bal:.1f}亿港元")
    if usdhkd is not None and usdhkd >= 7.825:
        liq_stress += min(0.30, (usdhkd - 7.82) / 0.03 * 0.25)
        stress_notes.append(f"USD/HKD {usdhkd:.4f}(近7.85弱方)")
    if hibor_1m is not None:
        if hibor_1m > 3.5:
            liq_stress += min(0.30, (hibor_1m - 3.5) / 2.0)
        stress_notes.append(f"1M HIBOR {hibor_1m:.2f}%")
    if dxy is not None:
        liq_stress += max(-0.35, min(0.40, (dxy - 102.5) / 5.5))
        stress_notes.append(f"DXY {dxy:.2f}")
    if vix is not None:
        if vix >= 20.0:
            liq_stress += min(0.65, (vix - 18.0) / 14.0)
        elif vix <= 14.0:
            liq_stress -= 0.25
        stress_notes.append(f"VIX {vix:.1f}")
    _emit(
        "US_DOLLAR_LIQUIDITY_STRESS",
        max(-1.0, min(1.5, liq_stress)),
        "quant:offshore_usd_hkd_liq",
        "美元与港元离岸融资压力",
        "，".join(stress_notes),
        "offshore_liq",
    )

    # 3. US Private Credit / HY & AI-Debt Stress (from gold/data_snapshot.json!)
    hy_oas = _safe_float(gold_snapshot.get("hy_oas_bp"))
    ccc_oas = _safe_float(gold_snapshot.get("ccc_oas_bp"))
    cw_cds = _safe_float(gold_snapshot.get("coreweave_cds_bp"))
    pc_stress = 0.0
    pc_notes: list[str] = []
    if hy_oas is not None:
        pc_stress += max(-0.3, min(0.7, (hy_oas - 320.0) / 220.0))
        pc_notes.append(f"美高收益HY OAS {hy_oas:.0f}bp")
    if ccc_oas is not None and ccc_oas >= 900.0:
        pc_stress += min(0.75, (ccc_oas - 850.0) / 750.0)
        pc_notes.append(f"CCC利差 {ccc_oas:.0f}bp")
    if cw_cds is not None and cw_cds >= 500.0:
        pc_stress += min(0.70, (cw_cds - 400.0) / 1100.0)
        pc_notes.append(f"AI算力债CDS {cw_cds:.0f}bp")
    if pc_notes:
        _emit(
            "US_PRIVATE_CREDIT_HY_STRESS",
            max(-0.5, min(1.4, pc_stress)),
            "quant:us_private_credit",
            "美国高收益债与AI算力信用利差",
            "，".join(pc_notes),
            "us_private_credit",
        )

    # 4. EU TTF gas. Legacy central-bank odds lack per-contract observation and receipt times.
    ttf_gas = _safe_float(gold_snapshot.get("ttf_gas_eur"))
    if ttf_gas is not None and ttf_gas >= 45.0:
        _emit(
            "EU_ENERGY_GRID_STIMULUS",
            min(1.10, (ttf_gas - 35.0) / 45.0),
            "quant:eu_ttf_gas",
            f"欧洲TTF天然气冲高至 €{ttf_gas:.1f}/MWh",
            "欧洲能源成本高位抬升电网/储能出海需求，同时挤压欧系制造业利润",
            "eu_ttf_gas",
        )

    # 5. China Interbank Liquidity (PBOC OMO + AAA credit spread) & Long Bond Curve (decoupled!)
    pboc_net = _safe_float(a_sh.get("pboc_total_net_100m"))
    if pboc_net is not None:
        if pboc_net < 0:
            pboc_title = f"央行公开市场净回笼 {abs(pboc_net):.0f} 亿元"
            pboc_detail = (
                f"操作日 {a_sh.get('pboc_op_date') or '最新'}，"
                "公开市场到期回笼边际收敛短端流动性（需区分税期后常规到期与主动收紧）"
            )
        else:
            pboc_title = f"央行公开市场净投放 {pboc_net:+.0f} 亿元"
            pboc_detail = f"操作日 {a_sh.get('pboc_op_date') or '最新'}，反映短端银行间资金呵护力度"
        _emit(
            "CN_INTERBANK_LIQUIDITY",
            max(-0.8, min(0.9, pboc_net / 3500.0)),
            "quant:pboc_omo",
            pboc_title,
            pboc_detail,
            "pboc_omo",
        )

    # Wire real China 3Y AAA credit spread from equity_funding_study.json if available
    cn_aaa_spread_bp = None
    cn_aaa_delta_bp = None
    if isinstance(funding_study, dict):
        rows_a = (funding_study.get("rows") or {}).get("a_share")
        latest_f = rows_a if isinstance(rows_a, dict) else (funding_study.get("latest") or funding_study.get("current") or {})
        if isinstance(latest_f, dict):
            cn_aaa_spread_bp = _safe_float(
                latest_f.get("value")
                if latest_f.get("value") is not None
                else (latest_f.get("spread_bp") or latest_f.get("aaa_3y_spread_bp"))
            )
            cn_aaa_delta_bp = _safe_float(
                latest_f.get("signal_change")
                if latest_f.get("signal_change") is not None
                else (latest_f.get("delta_bp") or latest_f.get("spread_change_bp"))
            )
            if cn_aaa_delta_bp is not None and abs(cn_aaa_delta_bp) >= 5.0:
                # Widening China credit spread -> tighter credit impulse (negative CN_CREDIT_M1_PULSE)
                _emit(
                    "CN_CREDIT_M1_PULSE",
                    max(-0.65, min(0.65, -cn_aaa_delta_bp / 22.0)),
                    "quant:cn_aaa_credit_spread",
                    f"国内3Y AAA信用利差 {cn_aaa_spread_bp or 0.0:.1f}bp（变动 {cn_aaa_delta_bp:+.1f}bp）",
                    "信用利差走阔提示实体/非银信用偏好短期偏紧，收窄则对应信用宽松",
                    "cn_credit_spread",
                )

    # Decouple CGB10Y CHANGE (NIM/duration repricing) from CGB10Y LEVEL (structural IFRS9 dividend bid)!
    cgb10y_20d = _series_diff(series, "rate_CN10Y", 20)
    if cgb10y is not None:
        if cgb10y_20d is not None and abs(cgb10y_20d) >= 0.02:
            # Falling 10Y yield over 20d -> positive intensity on CN_RATE_CUT_NIM_DIVERGENCE
            _emit(
                "CN_RATE_CUT_NIM_DIVERGENCE",
                max(-1.0, min(1.0, -cgb10y_20d / 0.14)),
                "quant:cgb10y_20d_trend",
                f"中国10Y国债20日变动 {cgb10y_20d:+.3f}pct（现报 {cgb10y:.3f}%）",
                "利率下行抬升长债ETF、券商固收与公用事业久期价值，压制寿险利差",
                "cgb_curve_trend",
            )
        if cgb10y <= 1.85:
            _emit(
                "CN_INSURER_IFRS9_DIVIDEND",
                min(1.05, (2.05 - cgb10y) / 0.50),
                "quant:ifrs9_asset_scarcity",
                f"低利率驱动险资IFRS9高股息配置（10Y国债 {cgb10y:.3f}%）",
                "长债收益率处于1.85%以下，险资FVOCI对高股息蓝筹形成刚性资产荒买盘",
                "ifrs9_bid",
            )

    # 6. China Margin Leverage & FX Stability (using REAL CFETS fixing lean + 20d CNH trend!)
    # Concave / overheat-capped mapping: healthy expansion (1.75T-2.00T) is modestly positive,
    # 2.00T-2.15T tapers toward neutral, and >2.15T (e.g., 2.225T near historic leverage peaks)
    # turns cautionary negative instead of linearly bullish.
    margin_100m = _safe_float(a_sh.get("margin_balance_100m"))
    if margin_100m is not None:
        margin_date = a_sh.get("margin_balance_date") or "最新"
        if margin_100m <= 17500.0:
            margin_intensity = max(-0.50, (margin_100m - 17500.0) / 6000.0)
            margin_detail = f"统计日 {margin_date}，反映场内杠杆风险偏好偏谨慎"
        elif margin_100m <= 20000.0:
            margin_intensity = (margin_100m - 17500.0) / 6250.0  # capped at +0.40
            margin_detail = f"统计日 {margin_date}，反映场内杠杆风险偏好温和活跃"
        elif margin_100m <= 21500.0:
            margin_intensity = 0.40 * (21500.0 - margin_100m) / 1500.0
            margin_detail = f"统计日 {margin_date}，两融余额偏高、边际推力收敛，需防范杠杆拥挤"
        else:
            margin_intensity = max(-0.55, -(margin_100m - 21500.0) / 2000.0)
            margin_detail = f"统计日 {margin_date}，两融余额处历史高位过热区间，警惕杠杆拥挤与去杠杆波动"
        _emit(
            "CN_MARGIN_LEVERAGE_POLICY",
            margin_intensity,
            "quant:margin_balance",
            f"两融余额 {margin_100m / 10000.0:.2f} 万亿元",
            margin_detail,
            "margin_bal",
        )

    usdcny = _first_valid(_safe_float(rates_fx.get("usd_cny_1630")), _series_last(series, "fx_USDCNY"))
    cfets_fix = _safe_float(rates_fx.get("cfets_cny_fixing"))
    usdcnh_20d = _series_return_pct(series, "fx_USDCNH", 20)
    cfets_lean_pips = round((usdcny - cfets_fix) * 10000.0, 0) if (usdcny is not None and cfets_fix is not None) else None
    if usdcny is not None:
        # Primary driver: 20d CNH appreciation + CFETS counter-cyclical lean (fixing below spot = defending RMB; fixing above spot = smoothing rapid appreciation)
        fx_i = 0.0
        if usdcnh_20d is not None:
            fx_i += max(-0.8, min(0.8, -usdcnh_20d / 1.8))
        if usdcny < 6.90:
            fx_i += min(0.45, (6.95 - usdcny) / 0.55)
        elif usdcny > 7.20:
            fx_i -= min(0.55, (usdcny - 7.15) / 0.35)
        lean_note = f"，中间价 {cfets_fix:.4f}（即期偏离 {cfets_lean_pips:+.0f}pips）" if cfets_lean_pips is not None else ""
        _emit(
            "CN_FX_STABILITY_CFETS",
            max(-1.0, min(1.0, fx_i)),
            "quant:cny_fx",
            f"在岸人民币 {usdcny:.4f}{lean_note}",
            f"20日离岸人民币变动 {usdcnh_20d or 0.0:+.2f}%（负值代表人民币走强）",
            "cny_fx",
        )

    # 7. Southbound & AH Parity (FIX M1: southbound_daily_hkd_b is in BILLION HKD = 10 * 亿港元!)
    sb_daily_b = _safe_float(hk.get("southbound_daily_hkd_b"))
    hsahp = _first_valid(_safe_float(hk.get("hsahp_index")), _series_last(series, "idx_HSAHP"))
    if sb_daily_b is not None:
        sb_yi = sb_daily_b * 10.0
        _emit(
            "CN_SOUTHBOUND_AH_ARBITRAGE",
            max(-0.7, min(0.9, sb_daily_b / 8.0)),
            "quant:southbound_ah",
            f"港股通南向净流入 {sb_yi:+.1f} 亿港元",
            f"恒生AH溢价 {hsahp:.1f}" if hsahp is not None else "跨境互联互通资金流",
            "southbound",
        )

    # 8. Realized Regional Spillover Signals from Live K-lines
    csi300_20d = _series_return_pct(series, "idx_sh000300", 20) or 0.0

    # 8a. South Korea KOSPI (EM substitution + Asian trade bellwether)
    ks11_5d = _series_return_pct(series, "idx_KS11", 5)
    ks11_20d = _series_return_pct(series, "idx_KS11", 20)
    if ks11_5d is not None and ks11_20d is not None:
        kr_rel_20d = ks11_20d - csi300_20d
        if abs(kr_rel_20d) >= 3.5:
            _emit(
                "KR_STABILIZATION_EM_FLOW",
                max(-0.8, min(0.8, kr_rel_20d / 10.0)),
                "quant:kospi_em_rel",
                f"韩国KOSPI相对沪深300近20日偏离 {kr_rel_20d:+.1f}%",
                f"KOSPI 5日 {ks11_5d:+.1f}% / 20日 {ks11_20d:+.1f}%，映射新兴市场外资轮动",
                "kr_kospi_rel",
            )
        if abs(ks11_20d) >= 3.0:
            _emit(
                "KR_TRADE_BELLWETHER",
                max(-0.7, min(0.7, ks11_20d / 9.0)),
                "quant:kospi_cycle",
                f"韩国KOSPI近20日变动 {ks11_20d:+.1f}%（亚太外贸温度计）",
                f"近5日 {ks11_5d:+.1f}%，同步映射半导体与亚洲出口链景气",
                "kr_trade_kline",
            )

    # 8b. Taiwan TAIEX + US SOX Tech Cycle
    twii_20d = _series_return_pct(series, "idx_TWII", 20)
    sox_20d = _series_return_pct(series, "idx_SOX", 20)
    if twii_20d is not None or sox_20d is not None:
        tech_pulse = 0.0
        parts: list[str] = []
        if twii_20d is not None:
            tech_pulse += 0.5 * max(-1.0, min(1.0, twii_20d / 8.0))
            parts.append(f"台湾加权20日 {twii_20d:+.1f}%")
        if sox_20d is not None:
            tech_pulse += 0.5 * max(-1.0, min(1.0, sox_20d / 10.0))
            parts.append(f"费城半导体20日 {sox_20d:+.1f}%")
        _emit(
            "TW_TECH_SUPPLY_CHAIN",
            tech_pulse,
            "quant:twii_sox_tech",
            "台股加权与费城半导体景气联动",
            "，".join(parts),
            "tw_sox_kline",
        )

    # 8c. Japan USD/JPY 3d carry unwind + Weak JPY tourism/competition (SEPARATE node from export controls!)
    usdjpy_3d, _ = _fx_three_day_change(linkages.get("crisis_correlation_brake") or {}, market_state.get("as_of_cst"))
    usdjpy_last = _safe_float(rates_fx.get("usd_jpy"))
    if usdjpy_last is None:
        usdjpy_last = _series_last(series, "fx_USDJPY")
    if usdjpy_3d is not None and usdjpy_3d <= -1.8:
        _emit(
            "JP_CARRY_BOJ_SHOCK",
            min(1.4, abs(usdjpy_3d) / 2.2),
            "quant:usdjpy_carry_unwind",
            f"美元兑日元3日急跌 {usdjpy_3d:.2f}%（套息平仓警示）",
            "日元升值加快，需核对跨市场杠杆资金的变化",
            "jp_carry_fx",
        )
    if usdjpy_last is not None and usdjpy_last >= 153.0:
        _emit(
            "JPY_WEAKNESS_TOURISM_COMPETITION",
            min(0.85, (usdjpy_last - 150.0) / 11.0),
            "quant:jpy_weak_tourism",
            f"日元维持深度低位（USD/JPY {usdjpy_last:.2f}）",
            "日元弱势分流国内出境免税消费（利空中免/商贸零售）并提升日系工控竞争压力",
            "jpy_tourism",
        )

    # 8d. India NIFTY EM Substitution
    nsei_20d = _series_return_pct(series, "idx_NSEI", 20)
    if nsei_20d is not None:
        in_rel = nsei_20d - csi300_20d
        if abs(in_rel) >= 4.0:
            _emit(
                "EM_INDIA_FLOW_SUBSTITUTION",
                max(-0.7, min(0.7, in_rel / 11.0)),
                "quant:india_em_rel",
                f"印度Nifty50相对沪深300近20日偏离 {in_rel:+.1f}%",
                f"Nifty50 20日 {nsei_20d:+.1f}%，反映新兴市场资金在印中之间轮动",
                "india_rel",
            )

    # 8e. Copper & Brent Oil Resource Cycle (unified bucket = "resource_shock"!)
    oil_20d = _series_return_pct(series, "cmd_OIL", 20)
    cu_20d = _series_return_pct(series, "cmd_HG", 20)
    if oil_20d is not None or cu_20d is not None:
        res_i = 0.0
        rparts: list[str] = []
        if oil_20d is not None:
            res_i += 0.5 * max(-1.0, min(1.0, oil_20d / 12.0))
            rparts.append(f"布伦特原油20日 {oil_20d:+.1f}%")
        if cu_20d is not None:
            res_i += 0.5 * max(-1.0, min(1.0, cu_20d / 9.0))
            rparts.append(f"COMEX铜20日 {cu_20d:+.1f}%")
        _emit(
            "RESOURCE_SUPPLY_SHOCK",
            res_i,
            "quant:oil_copper_cycle",
            "国际原油与铜价上游成本/盈利传导",
            "，".join(rparts),
            "resource_shock",
        )

    # 9. Cross-project Gold Tier-0 Red-Light Compliance Mutex (emitted ONCE, zero FV destruction!)
    gold_locked = not gold_buy_authorized(
        gold_snapshot, root=root, edition=market_state.get("edition_id"), cutoff=market_state.get("as_of_cst"),
    )
    if gold_locked:
        t1_pass = gold_snapshot.get("tier1_passed")
        t1_tot = gold_snapshot.get("tier1_total")
        gate_txt = f"{t1_pass}/{t1_tot}" if (t1_pass is not None and t1_tot is not None) else "未达标"
        _emit(
            "GOLD_RED_LIGHT_LOCK",
            1.0,
            "quant:gold_red_light",
            "黄金红灯合规互斥锁生效（禁止新买黄金类ETF）",
            f"黄金系统档位：{gold_snapshot.get('tier_code') or 'red'}（核心门控 {gate_txt}）",
            "gold_lock",
        )

    snapshot_metrics = {
        "us10y_pct": us10y,
        "dfii10_pct": dfii10,
        "cgb10y_pct": cgb10y,
        "cgb10y_20d_chg_pct": round(cgb10y_20d, 3) if cgb10y_20d is not None else None,
        "cn_us_10y_spread_bp": round(spread_bp, 1) if spread_bp is not None else None,
        "sofr_pct": sofr,
        "effr_pct": effr,
        "srf_usd_b": srf_usd_b,
        "tga_usd_b": tga_usd_b,
        "move_index": move_idx,
        "hy_oas_bp": hy_oas,
        "ccc_oas_bp": ccc_oas,
        "coreweave_cds_bp": cw_cds,
        "hibor_1m_pct": hibor_1m,
        "hkma_agg_bal_hkd_100m": hkma_bal,
        "usd_hkd": usdhkd,
        "dxy": dxy,
        "vix": vix,
        "usd_cny": usdcny,
        "cfets_cny_fixing": cfets_fix,
        "cfets_lean_pips": cfets_lean_pips,
        "usd_jpy": usdjpy_last,
        "usd_jpy_3d_pct": round(usdjpy_3d, 2) if usdjpy_3d is not None else None,
        "pboc_total_net_100m": pboc_net,
        "cn_aaa_spread_bp": cn_aaa_spread_bp,
        "margin_balance_100m": margin_100m,
        "southbound_daily_hkd_yi": round(sb_daily_b * 10.0, 2) if sb_daily_b is not None else None,
        "hsahp_index": hsahp,
        "kospi_5d_pct": round(ks11_5d, 2) if ks11_5d is not None else None,
        "kospi_20d_pct": round(ks11_20d, 2) if ks11_20d is not None else None,
        "twii_20d_pct": round(twii_20d, 2) if twii_20d is not None else None,
        "sox_20d_pct": round(sox_20d, 2) if sox_20d is not None else None,
        "nsei_20d_pct": round(nsei_20d, 2) if nsei_20d is not None else None,
        "oil_20d_pct": round(oil_20d, 2) if oil_20d is not None else None,
        "copper_20d_pct": round(cu_20d, 2) if cu_20d is not None else None,
        "ecb_hike_prob_pct": None,
        "boe_hike_prob_pct": None,
        "boj_hike_prob_pct": None,
        "ttf_gas_eur": round(ttf_gas, 2) if ttf_gas is not None else None,
        "gold_locked": gold_locked,
    }
    return shocks, snapshot_metrics


def _extract_first_num(text: str, pattern: str) -> float | None:
    m = re.search(pattern, text)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _approved_moutai_cash_dividend(headline: str) -> bool:
    if not re.search(r"贵州茅台|600519", headline):
        return False
    for clause in re.split(r"[，,。；;：:]", headline):
        if re.search(r"回购|拟|尚待|尚未|不派|不涉|不影[响響]", clause):
            continue
        if re.search(
            r"(?:董事会|股东(?:大会|会))(?:已)?(?:审议)?(?:通过|批准).{0,28}"
            r"(?:(?:现金|中期|年度|特别)分红|现金股[息利]|派发现金股息)",
            clause,
        ):
            return True
    return False


def classify_single_news_item(
    item: dict[str, Any],
    as_of_date: date,
    *,
    is_scheduled_event: bool = False,
    from_policy_calendar: bool = False,
    verified_surprise: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Open-world bilingual compositional classifier mapping ANY news/event to Factor Graph shocks.

    Upgrades from R1 Red-Team Review:
      - Matches the scheduled subject, independent of narrative context or watch triggers.
      - Drops elapsed calendar placeholders (`is_scheduled_event and age_days > 0`).
      - Emits `vol_only=True` for upcoming scheduled events (`age_days <= 0`) so un-released
        releases widen event risk cones without hallucinating direction.
      - Strict region + foreign-authority guards prevent US Treasury/ECB/BOE/CN CPI cross-contamination.
    """
    title = str(item.get("headline") or item.get("title") or "").strip()
    if is_scheduled_event:
        summary = ""
    else:
        summary = str(item.get("summary") or item.get("notes") or item.get("detail") or "").strip()
    src_url = str(item.get("source_url") or "")
    region = str(item.get("region") or "").upper()
    tier = str(item.get("impact_tier") or "P2").upper()
    src_id = str(item.get("id") or item.get("event_id") or title[:32])
    text = f"{title} {summary}"
    text_l = text.lower()

    ev_date = _parse_iso_date(item.get("date_cst"), as_of_date)
    age_days = float((as_of_date - ev_date).days)

    status = news_status(item)
    uncertainty_only = status in NON_DIRECTIONAL_STATES
    if status in INACTIVE_STATES or (not is_scheduled_event and age_days < 0):
        return [], {}, {}

    # Drop elapsed scheduled calendar placeholders & out-of-window items
    if is_scheduled_event and age_days > 0.0:
        return [], {}, {}
    if age_days > 45.0 or age_days < -14.0:
        return [], {}, {}

    tier_w = 1.15 if tier == "P0" else (1.0 if tier == "P1" else 0.72)

    global_shocks: list[dict[str, Any]] = []
    stock_shocks: dict[str, list[dict[str, Any]]] = {}
    etf_shocks: dict[str, list[dict[str, Any]]] = {}

    def _add_global(
        node_id: str,
        raw_intensity: float,
        reason_zh: str,
        dedup_bucket: str = "",
        *,
        vol_only: bool = False,
        verified_sign: bool = False,
    ) -> None:
        node = FACTOR_NODES.get(node_id)
        if not node or abs(raw_intensity) < 0.05:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        # Upcoming scheduled events default to vol_only=True unless explicitly overridden
        eff_vol_only = bool(vol_only or is_scheduled_event or uncertainty_only
                            or (from_policy_calendar and not verified_sign))
        eff = (abs(raw_intensity) if eff_vol_only else raw_intensity) * tier_w * decay
        global_shocks.append(
            {
                "node_id": node_id,
                "intensity": round(eff, 3),
                "source_type": "scheduled_event" if is_scheduled_event else "news_brief",
                "source_id": src_id,
                "date_cst": ev_date.isoformat(),
                "age_days": age_days,
                "title_zh": title,
                "detail_zh": (
                    "当班新闻仅用于波动观察，方向或强度未经同口径验证"
                    if from_policy_calendar and not verified_sign and not is_scheduled_event and not vol_only
                    else reason_zh
                ),
                "dedup_bucket": dedup_bucket or f"news:{src_id}:{node_id}",
                "vol_only": eff_vol_only,
                **(equity_news_document(item, ev_date) if from_policy_calendar else {}),
            }
        )

    def _add_stock(
        code: str, node_id: str, raw_intensity: float, reason_zh: str, haircut_pct: float = 0.0,
        *, vol_only: bool = False,
    ) -> None:
        if is_scheduled_event or uncertainty_only or (from_policy_calendar and not vol_only):
            return
        node = FACTOR_NODES.get(node_id)
        if not node:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        stock_shocks.setdefault(code, []).append(
            {
                "node_id": node_id,
                "intensity": round((abs(raw_intensity) if vol_only else raw_intensity) * tier_w * decay, 3),
                "label_zh": title[:36],
                "reason_zh": reason_zh,
                "haircut_pct": 0.0 if vol_only else round(haircut_pct * decay, 2),
                "vol_only": vol_only,
                "source_id": src_id,
                **(equity_news_document(item, ev_date) if from_policy_calendar else {}),
            }
        )

    def _add_etf(code: str, node_id: str, raw_intensity: float, reason_zh: str, haircut_pct: float = 0.0) -> None:
        if is_scheduled_event or uncertainty_only or from_policy_calendar:
            return
        node = FACTOR_NODES.get(node_id)
        if not node:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        etf_shocks.setdefault(code, []).append(
            {
                "node_id": node_id,
                "intensity": round(raw_intensity * tier_w * decay, 3),
                "label_zh": title[:36],
                "reason_zh": reason_zh,
                "haircut_pct": round(haircut_pct * decay, 2),
                "source_id": src_id,
            }
        )

    # ==================== RING 1: KOREA / TAIWAN / JAPAN / EU-UK / RESOURCES / SHIPPING / MIDEAST ====================
    is_korea = region == "KR" or bool(
        re.search(r"韩国|韩元|首尔|三星|海力士|乐天化学|韩华|现代重工|国民年金|kospi|\bkorea\b|\bkrw\b|\bnps\b|sk hynix|lg energy", text_l)
    )
    if is_korea:
        if re.search(r"平准基金|稳市|救市|卖空禁令|禁止卖空|国民年金|企业价值提升|stabilization fund|short.?sell|value.?up", text_l):
            _add_global(
                "KR_STABILIZATION_EM_FLOW",
                1.15,
                "韩国稳市/平准工具吸引EM外资与韩资回流首尔，对A股外资权重形成短期跷跷板，同时提振513310中韩半导体底仓",
                "kr_stab_em",
            )
            _add_global(
                "KR_POLICY_CONTAGION",
                0.85,
                "邻国动用平准/禁空工具抬升A股对国内稳市政策加码的预期，利好券商与大盘风险偏好",
                "kr_stab_contagion",
            )
        if re.search(r"造船|船厂|电池|锂电|存储|芯片|hbm|dram|nand|石化|乙烯|化工|面板|三星|海力士|lg|韩华|现代", text_l):
            if re.search(r"减产|停产|重组|出清|亏损|缩减|涨价|失守|罢工|推迟|cut|restructur|halt|hike", text_l):
                _add_global("KR_INDUSTRY_COMPETITION", 0.95, "韩企减产/重组/涨价改善中资同行定价权与市占率", "kr_comp")
            elif re.search(r"补贴|扩产|倾销|抢单|降价|大幅扩张|subsidy|expand|price war", text_l):
                _add_global("KR_INDUSTRY_COMPETITION", -0.85, "韩企补贴扩产或低价抢单加剧对中资电池/造船/芯片/石化竞争", "kr_comp")
        if re.search(r"出口|贸易|贸易数据|export|trade", text_l):
            if is_scheduled_event:
                _add_global("KR_TRADE_BELLWETHER", 0.55, "韩国高频出口观察窗口临近，放大亚太外贸与半导体链波动", "kr_export", vol_only=True)
            elif re.search(r"增长|回升|超预期|大增|扩张|surge|beat|rise", text_l):
                _add_global("KR_TRADE_BELLWETHER", 0.85, "韩国高频出口向好验证亚洲外需与半导体景气", "kr_export")
            elif re.search(r"下降|萎缩|下滑|不及预期|转负|fall|drop|miss", text_l):
                _add_global("KR_TRADE_BELLWETHER", -0.85, "韩国出口走弱预警亚洲外贸与芯片外需降温", "kr_export")

    is_taiwan = region == "TW" or bool(re.search(r"台湾|台积电|鸿海|广达|联发科|cowos|台海|tsmc|\btaiwan\b|foxconn|taiex", text_l))
    if is_taiwan:
        if re.search(r"台海|军演|封锁|冲突|导弹|strait|military|tension", text_l):
            _add_global("TW_STRAIT_GEOPOLITICS", 1.10, "周边地缘紧张升温推升外资风险溢价，反向催化国防军工", "tw_geo")
        elif re.search(r"营收|月报|扩产|资本开支|订单|指引|cowos|revenue|capex|guidance", text_l):
            sign = -0.85 if re.search(r"下滑|低于预期|砍单|推迟|miss|cut", text_l) else 0.95
            _add_global("TW_TECH_SUPPLY_CHAIN", sign, "台股科技月报/产能信号领先锚定A股AI算力、光模块与PCB盈利预期", "tw_tech")

    is_japan = region == "JP" or bool(re.search(r"日本银行|日本央行|植田|日债|日元|东证|\bboj\b|\bjgb\b|usdjpy|nikkei|\bjapan\b", text_l))
    boj_or_carry = re.search(r"日本银行|日本央行|植田和男|\bboj\b|日元.{0,8}套息|套息.{0,8}(?:日元|平仓)", text_l)
    if is_japan:
        if re.search(r"出口管制|光刻胶|材料限制|半导体设备|精密机械|export control", text_l):
            _add_global("JP_EXPORT_CONTROL_SUBSTITUTION", 0.90, "日方材料与设备出口管制强化国内半导体设备与机器人国产替代", "jp_exp_ctrl")
        elif re.search(r"日元贬值|日元走弱|赴日免税|出境消费", text_l):
            _add_global("JPY_WEAKNESS_TOURISM_COMPETITION", 0.75, "日元走弱分流中国高端免税消费并加大日系工控价格竞争", "jpy_tourism")
        elif boj_or_carry and re.search(r"加息|鹰派|飙升|平仓|收紧|hawkish|rate hike|tighten|unwind", text_l):
            _add_global("JP_CARRY_BOJ_SHOCK", 0.90, "日本央行偏鹰/日债异动牵动日元套息去杠杆与亚太成长股估值", "jp_boj")
        elif boj_or_carry and re.search(r"鸽派|维持宽松|暂缓加息|不加息|dovish", text_l):
            _add_global("JP_CARRY_BOJ_SHOCK", -0.60, "日本央行偏鸽表态缓和日元套息平仓担忧", "jp_boj")
        elif boj_or_carry and re.search(r"讲话|演讲|货币政策|利率决议|speech|policy", text_l):
            _add_global("JP_CARRY_BOJ_SHOCK", 0.55, "日本央行政策或日元套息事件的双向波动观察", "jp_boj", vol_only=True)

    # EU / UK Central Banks, Tariffs, CBAM & Energy/Grid (strictly excluding US tariffs & Bureau of Labor!)
    is_eu_uk = region in ("EU", "UK") or bool(
        re.search(r"欧盟|欧元区|欧洲央行|英央行|英国央行|德国|法国|荷兰|cbam|碳边境|\becb\b|\bboe\b|\beu\b|\beurozone\b|europe", text_l)
    )
    if is_eu_uk:
        if re.search(r"欧洲央行|英央行|英国央行|利率决议|hicp|通胀|\becb\b|\bboe\b", text_l):
            if is_scheduled_event:
                _add_global("EU_UK_GLOBAL_CB_RATES", 0.55, "欧/英央行或欧元区通胀重磅窗口，放大全球利率波动", "eu_uk_cb", vol_only=True)
            elif re.search(r"降息|鸽派|回落|dovish|cut", text_l):
                _add_global("EU_UK_GLOBAL_CB_RATES", -0.75, "欧/英央行偏鸽缓和全球利率底压力", "eu_uk_cb")
            elif re.search(r"加息|鹰派|反弹|超预期|hawkish|hike", text_l):
                _add_global("EU_UK_GLOBAL_CB_RATES", 0.85, "欧/英央行偏鹰抬升全球无风险利率底", "eu_uk_cb")
        if re.search(r"反补贴|cbam|碳边境|电动车关税|对华关税", text_l):
            sign = -0.75 if re.search(r"取消|豁免|缓和|和解|暂停|waive|ease", text_l) else 0.90
            _add_global("EU_TARIFF_CBAM", sign, "欧盟反补贴关税或CBAM碳税重定价出海整车、电池与高碳金属", "eu_tariff")
        if re.search(r"电价|天然气|电网|储能|防务|能源危机|化工停产|grid|defense", text_l):
            sign = -0.60 if re.search(r"暴跌|回落|大跌|slump", text_l) else 0.80
            _add_global("EU_ENERGY_GRID_STIMULUS", sign, "欧洲能源电价或电网/防务扩张传导至中国电网设备与化工龙头", "eu_grid")

    # ASML / Dutch lithography routes directly to US_TECH_EXPORT_CONTROLS
    if re.search(r"asml|光刻机", text_l):
        sign = -0.75 if re.search(r"放松|放行|豁免|松动", text_l) else 0.90
        _add_global("US_TECH_EXPORT_CONTROLS", sign, "光刻机出口/维保规则变动直接影响国内半导体设备国产替代预期", "tech_export_ctrl")

    # Resource country supply shocks & OPEC+
    if re.search(r"产油国|opec|欧佩克|铜矿|矿山罢工|钴|锂矿|镍|铝土矿|出口禁令|减产|稀土出口", text_l):
        if is_scheduled_event:
            _add_global("RESOURCE_SUPPLY_SHOCK", 0.65, "产油国/资源供给会议窗口临近，放大能源与有色波动", "resource_shock", vol_only=True)
        elif re.search(r"增产|复产|取消禁令|增供|boost output", text_l):
            _add_global("RESOURCE_SUPPLY_SHOCK", -0.80, "上游资源增产/复产压低原材料价格并改善中下游毛利", "resource_shock")
        elif re.search(r"未列新的产量安排|维持产量|维持不变", text_l):
            _add_global("RESOURCE_SUPPLY_SHOCK", 0.25, "产油国声明维持既有配额框架，上游供应扰动边际温和", "resource_shock")
        else:
            _add_global("RESOURCE_SUPPLY_SHOCK", 0.85, "资源国减产/罢工/出口配额收缩推升上游资源盈利", "resource_shock")

    # Global shipping chokepoints
    if re.search(r"海运|航运|运费|红海|苏伊士|霍尔木兹|巴拿马|集运|油运|shipping|freight|red sea|hormuz", text_l):
        restored = (
            re.search(r"复航|恢复通航|运费回落|保费下降|shipping resumed|route reopened", text_l)
            and not re.search(r"(未|拟|计划|等待|预计|否认).{0,6}(复航|恢复通航)|not resumed|not reopened", text_l)
        )
        disruption_terms = r"停航|运输受阻|航道受阻|封航|通航中断|绕航|航运中断|route closed|shipping disrupted"
        disrupted = (
            re.search(disruption_terms, text_l)
            and not re.search(rf"(未|并无|否认|没有).{{0,6}}(?:{disruption_terms})|not closed|not disrupted", text_l)
        )
        if restored or disrupted:
            direction = -0.75 if restored else 0.85
            _add_global(
                "GLOBAL_SHIPPING_CHOKEPOINT", direction, "航运通行状态改变", "shipping",
                vol_only=bool(restored and disrupted),
            )
        elif re.search(r"警报|风险|传闻|warning|risk", text_l):
            _add_global("GLOBAL_SHIPPING_CHOKEPOINT", 0.45, "通航风险待核", "shipping", vol_only=True)

    # India EM / Vietnam-Mexico Transshipment
    if re.search(r"印度|rbi|nifty", text_l) and re.search(r"利率|外资|分流|股市|货币政策", text_l):
        if is_scheduled_event:
            _add_global("EM_INDIA_FLOW_SUBSTITUTION", 0.40, "印度央行/市场窗口影响亚太新兴市场资金轮动", "india_rel", vol_only=True)
    if re.search(r"越南|墨西哥|转口贸易|原产地核查|洗产地", text_l) and re.search(r"关税|核查|调查|限制|加征|tariff", text_l):
        sign = -0.65 if re.search(r"豁免|取消|缓和", text_l) else 0.85
        _add_global("GLOBAL_TRANSSHIPMENT_TARIFF", sign, "美欧针对墨/越转口原产地核查直接冲击海外建厂出海制造龙头", "transship")

    # Middle East SWF & Orders (strictly requiring SWF / investment / solar / grid / infra context — NEVER OPEC+ oil meetings!)
    if re.search(r"(?:沙特|阿布扎比|卡塔尔|中东).{0,20}(?:主权|基金|投资|入股|定增|大储|光伏|订单|基建|ai)|\b(?:pif|adia|qia)\b", text_l):
        _add_global("MIDEAST_SWF_CAPITAL_ORDERS", 0.85, "中东主权长钱入股或大储/基建订单落地利好中国电力设备与基建龙头", "mideast_swf")

    # ==================== RING 2: US RATES, LIQUIDITY, PRIVATE CREDIT, TECH & REGULATORY ====================
    is_us_or_global = region in ("US", "GLOBAL", "")
    is_foreign_non_us = region in ("CN", "HK", "JP", "EU", "UK", "KR", "TW") or bool(
        re.search(r"中国cpi|中国ppi|国内cpi|欧洲央行|英央行|日本银行|印度央行", text_l)
    )

    if is_us_or_global and not is_foreign_non_us and re.search(r"美债|十年美债|实际利率|tips|fomc|美联储|鲍威尔|非农|美国.*cpi|美国.*pce|ism|jolts|treasury|fed|nonfarm", text_l):
        if is_scheduled_event:
            _add_global("US_REAL_RATE_SHOCK", 0.70, "美国重磅宏观/FOMC日程窗口临近，显著放大全球长久期资产波动", "us_rates", vol_only=True)
        elif re.search(r"降息|鸽派|回落|低于预期|降温|cut|dovish|cool", text_l):
            _add_global("US_REAL_RATE_SHOCK", -0.85, "美债利率回落/联储偏鸽释放全球成长估值分母压力", "us_rates")
        else:
            # Parse actual nominal/real yield dynamically (zero hardcoded 4.9/2.79 literals!)
            nom_y = _extract_first_num(text, r"名义利率\s*(\d+(?:\.\d+)?)%")
            real_y = _extract_first_num(text, r"实际利率\s*(\d+(?:\.\d+)?)%")
            if (nom_y is not None and nom_y >= 4.4) or (real_y is not None and real_y >= 2.1) or re.search(r"鹰派|通胀反弹|超预期|走高|hawkish|hot", text_l):
                _add_global("US_REAL_RATE_SHOCK", 0.80, "高位美债名义/实际利率压制全球长久期成长估值并制约中美利差", "us_rates")

    # Offshore USD/HKD liquidity stress (explicitly excludes China PBOC domestic liquidity!)
    if (
        (region in ("US", "HK", "GLOBAL", "") and not re.search(r"中国人民银行|央行公开市场|逆回购净投放", text_l))
        and re.search(r"sofr|effr|隔夜融资|总结余|hibor|港银|财政部.*结算|美债.*结算|tga|rrp|srf|停摆|拨款|shutdown", text_l)
    ):
        if is_scheduled_event:
            _add_global("US_DOLLAR_LIQUIDITY_STRESS", 0.65, "美债大额结算/拨款停摆等离岸美元流动性窗口临近", "offshore_liq", vol_only=True)
        elif re.search(r"回落|缓解|避免停摆|注入|ease|relief", text_l):
            _add_global("US_DOLLAR_LIQUIDITY_STRESS", -0.55, "离岸美元/港元货币市场压力边际缓解", "offshore_liq")
        else:
            _add_global("US_DOLLAR_LIQUIDITY_STRESS", 0.65, "离岸美元/港元货币市场拆借与结余变化牵动风险预算", "offshore_liq")

    # US Private Credit / HY / BCRED / CoreWeave CDS
    if re.search(r"bcred|私募信贷|赎回门|高收益债|coreweave|ccc.*利差|private credit|redemption gate", text_l):
        if is_scheduled_event:
            _add_global("US_PRIVATE_CREDIT_HY_STRESS", 0.70, "美私募信贷赎回/信用观察窗口临近，警惕AI算力与高贝塔信用传导", "us_private_credit", vol_only=True)
        else:
            _add_global("US_PRIVATE_CREDIT_HY_STRESS", 0.85, "美私募信贷/高收益债信用压力向全球科技与风险资产传导", "us_private_credit")

    # US Tech Capex vs US Tech Export Controls (explicitly separated from Biosecure!)
    if re.search(r"英伟达|黄仁勋|nvidia|微软|meta|谷歌|亚马逊|特斯拉|云厂|ai算力|人形机器人|hyperscaler|optimus", text_l):
        if re.search(r"出口管制|调查|访谈|听证|禁令|审查|probe|hearing|export control|ban|restrict", text_l):
            if is_scheduled_event:
                _add_global("US_TECH_EXPORT_CONTROLS", 0.70, "美方芯片出口管制/听证窗口临近，放大算力与半导体替代板块波动", "tech_export_ctrl", vol_only=True)
            else:
                _add_global("US_TECH_EXPORT_CONTROLS", 0.80, "美方芯片出口审查升温压制海外算力配套并催化国产算力替代", "tech_export_ctrl")
        elif re.search(r"砍单|推迟|下调|cut|delay", text_l):
            _add_global("US_TECH_AI_CAPEX", -0.80, "北美科技资本开支下修压制光模块、PCB与AI硬件盈利预期", "us_tech_capex")
        elif not is_scheduled_event:
            _add_global("US_TECH_AI_CAPEX", 0.90, "北美科技资本开支与AI/机器人进展向上传导至A股算力与机器人链", "us_tech_capex")

    if re.search(r"part\s*85[01]|\bbis\b|芯片出口管制|对华科技投资限制|实体清单", text_l):
        sign = -0.75 if re.search(r"取消|豁免|放松|推迟|waive|ease", text_l) else 0.90
        _add_global("US_TECH_EXPORT_CONTROLS", sign, "美方涉华科技投资/芯片管制规则重定价海外链与国产替代链", "tech_export_ctrl")

    if re.search(r"生物安全|biosecure|药明|cxo.*制裁|fda.*拒绝", text_l):
        sign = -0.85 if re.search(r"剔除|推迟|未通过|豁免|drop|delay", text_l) else 0.95
        _add_global("US_BIOSECURE_PHARMA_SANCTION", sign, "美方生物安全法案/跨境医药审查直接冲击CXO与医药出海估值", "us_biosecure")

    if is_us_or_global and not is_eu_uk and re.search(r"301关税|对华关税|加征关税|美国关税|trade war|tariff", text_l):
        sign = -0.80 if re.search(r"取消|豁免|缓和|推迟|waive|ease|delay", text_l) else 0.90
        _add_global("US_TARIFF_TRADE_BARRIER", sign, "美方对华关税壁垒直接重定价出口制造毛利与大盘风险溢价", "us_tariff")

    # ==================== RING 3: CHINA DOMESTIC MACRO, MONETARY, FISCAL & CREDIT ====================
    is_foreign_authority = bool(
        re.search(r"美国财政部|美国劳工|欧盟统计局|日本财务省|欧洲央行|英国央行|日本央行|美联储|印度央行", text_l)
    )
    is_cn = (region == "CN") or (
        region in ("", "GLOBAL")
        and not is_foreign_authority
        and bool(re.search(r"中国|国内|人民银行|人行|中国财政部|国家统计局|政治局|中央经济工作会议|发改委|证监会|沪深|北交所", text_l))
    )
    if is_cn and not is_foreign_authority:
        if re.search(r"降准|降息|逆回购|mlf|净投放|净回笼|买断式|货币宽松", text_l) and (
            not from_policy_calendar or is_scheduled_event
        ):
            if is_scheduled_event:
                _add_global(
                    "CN_INTERBANK_LIQUIDITY",
                    0.55,
                    "国内货币政策/公开市场操作窗口临近，放大短端流动性与利率预期波动",
                    "pboc_omo",
                    vol_only=True,
                )
            else:
                # Strip negated or cooled-expectation rate/RRR-cut mentions so they NEVER override actual 净回笼!
                cut_check_text = re.sub(
                    r"(?:不急于|未|暂无|打破|推迟|落空|降温|并未|暂缓|暂不|难言|不宜).{0,6}"
                    r"(?:(?:降准|降息|下调.{0,8}利率|货币宽松)[、/与和或]?)+"
                    r"|(?:(?:降准|降息)[、/与和或]?)+(?:预期)?(?:落空|降温|推迟|延后|破灭)",
                    "",
                    text_l,
                )
                has_rate_rrr_cut = bool(re.search(r"降准|降息|下调.{0,8}利率|货币宽松", cut_check_text))
                has_withdrawal = bool(re.search(r"净回笼|回笼资金|缩量续作|收紧流动性", text_l))
                has_injection = bool(re.search(r"净投放|超额续作|加量续作|投放流动性", text_l))
                is_routine_maturity = bool(
                    re.search(r"税期后|跨月后|跨季后|节后|跨节后|自然到期|例行回笼|常规到期|到期自然回笼|到期回笼", text_l)
                )
                if has_withdrawal and has_injection:
                    amt_w = bool(re.search(r"净回笼\s*[\d,]+", text_l))
                    amt_i = bool(re.search(r"净投放\s*[\d,]+", text_l))
                    if amt_w and not amt_i:
                        has_injection = False
                    elif amt_i and not amt_w:
                        has_withdrawal = False
                if has_rate_rrr_cut:
                    _add_global("CN_INTERBANK_LIQUIDITY", 0.90, "国内降准降息或货币宽松直接改善A股贴现率与非银流动性", "pboc_omo")
                elif has_withdrawal and not has_injection:
                    if is_routine_maturity:
                        _add_global(
                            "CN_INTERBANK_LIQUIDITY",
                            -0.25,
                            "税期/跨月后公开市场自然到期净回笼，属常规回摆、短端流动性温和收敛",
                            "pboc_omo",
                        )
                    else:
                        _add_global(
                            "CN_INTERBANK_LIQUIDITY",
                            -0.60,
                            "央行公开市场净回笼/缩量操作边际收紧短端银行间流动性",
                            "pboc_omo",
                        )
                elif has_injection and not has_withdrawal:
                    _add_global("CN_INTERBANK_LIQUIDITY", 0.75, "央行公开市场净投放呵护短端银行间流动性与非银融资环境", "pboc_omo")
                else:
                    _add_global(
                        "CN_INTERBANK_LIQUIDITY",
                        0.35,
                        "央行公开市场常规续作/操作观察，未显式指明净投放或净回笼方向",
                        "pboc_omo",
                        vol_only=True,
                    )
        if re.search(r"\bm1\b|\bm2\b|社融|新增信贷|金融数据", text_l):
            if is_scheduled_event:
                _add_global("CN_CREDIT_M1_PULSE", 0.60, "国内金融社融数据窗口临近，牵动顺周期与金融估值预期", "cn_credit", vol_only=True)
            elif re.search(r"回升|超预期|改善|扩张|高增", text_l):
                _add_global("CN_CREDIT_M1_PULSE", 0.85, "国内社融与M1-M2改善验证信用扩张周期", "cn_credit")
            elif re.search(r"回落|低于预期|走弱|收缩", text_l):
                _add_global("CN_CREDIT_M1_PULSE", -0.80, "国内社融/M1走弱压制顺周期盈利预期", "cn_credit")
        if re.search(r"特别国债|财政赤字|化债|地方专项债|清欠|政治局会议|中央经济工作会议|财政政策|财政刺激|积极财政", text_l):
            if is_scheduled_event:
                _add_global("CN_FISCAL_DEBT_SWAP", 0.75, "国内政治局/中央经济工作会议定调窗口临近，显著放大政策敏感板块波动", "cn_fiscal", vol_only=True)
            else:
                _add_global("CN_FISCAL_DEBT_SWAP", 0.90, "国内财政发力与化债清欠改善基建、环保、G端与城商行资产质量", "cn_fiscal")
        if re.search(r"制造业采购经理|\bpmi\b|新订单|工业企业利润|cpi|ppi|社零", text_l):
            pmi_val = _extract_first_num(text, r"采购经理指数为\s*(\d+(?:\.\d+)?)")
            ord_val = _extract_first_num(text, r"新订单为\s*(\d+(?:\.\d+)?)")
            if is_scheduled_event:
                _add_global("CN_MACRO_PMI_PROFIT", 0.55, "国内重磅宏观通胀/景气数据发布窗口", "cn_pmi", vol_only=True)
            elif (item.get("indicator") == "cn_manufacturing_pmi"
                  and isinstance(item.get("actual"), dict)
                  and item["actual"].get("unit") == "index_points"
                  and verified_surprise is not None):
                _add_global(
                    "CN_MACRO_PMI_PROFIT", max(-1.0, min(1.0, verified_surprise / 1.5)),
                    f"制造业 PMI 较发布前有凭证的预期偏离 {verified_surprise:+.2f} 点", "cn_pmi",
                    verified_sign=True,
                )
            elif pmi_val is not None:
                delta = (pmi_val - 50.0) / 1.5 - (0.15 if (ord_val is not None and ord_val < 50.0) else 0.0)
                _add_global("CN_MACRO_PMI_PROFIT", max(-1.0, min(1.0, delta)), f"官方制造业PMI {pmi_val}%（荣枯线50%），直接验证实体需求强弱", "cn_pmi")
            elif "工业企业利润" in text:
                prof_up = _extract_first_num(text, r"同比增长\s*(\d+(?:\.\d+)?)%")
                prof_dn = _extract_first_num(text, r"同比下降\s*(\d+(?:\.\d+)?)%")
                if prof_up is not None:
                    _add_global("CN_MACRO_PMI_PROFIT", min(1.0, prof_up / 20.0), f"规模以上工业企业利润同比 +{prof_up:.1f}%，支撑盈利分子", "cn_ind_profit")
                elif prof_dn is not None:
                    _add_global("CN_MACRO_PMI_PROFIT", -min(1.0, prof_dn / 20.0), f"规模以上工业企业利润同比 -{prof_dn:.1f}%，压制盈利分子", "cn_ind_profit")
        if re.search(r"房地产|二手房|商品房|收储|白名单|房贷利率", text_l):
            sign = -0.75 if re.search(r"下滑|违约|暴雷|跌幅扩大", text_l) else 0.80
            _add_global("CN_PROPERTY_STABILIZATION", sign, "地产成交与政策托底传导至银行、建材、家电与居民财富效应", "cn_property")

    # ==================== RING 4: CHINA CAPITAL-MARKET MICROSTRUCTURE ====================
    if re.search(r"融资买入|保证金比例|两融", text_l):
        # Check direction VERBS before any numbers (prevents "从80%上调至100%" sign inversion!)
        if re.search(r"上调|提高|收紧|严格限制", text_l):
            _add_global("CN_MARGIN_LEVERAGE_POLICY", -1.15, "两融保证金比例上调收紧场内杠杆风险偏好", "cn_margin_rule")
        elif re.search(r"下调|降低|放宽|松绑", text_l):
            _add_global("CN_MARGIN_LEVERAGE_POLICY", 1.25, "融资买入最低保证金比例下调直接释放杠杆买力，强催化券商与双创中小盘", "cn_margin_rule")

    if is_cn and re.search(r"国务院|国常会|证监会|汇金|平准|资本市场.*改革|中长期资金入市|并购重组", text_l):
        _add_global("CN_NATIONAL_TEAM_PUT", 0.95, "顶层资本市场投融资改革与长钱入市压缩大盘左侧尾险并提振非银金融", "cn_cap_reform")

    if re.search(r"保险资金|险资|ifrs9|fvoci|举牌|高股息配置", text_l):
        _add_global("CN_INSURER_IFRS9_DIVIDEND", 0.90, "险资长期配置规则引导增量长钱流向高股息蓝筹", "ifrs9_bid")

    if re.search(r"公募|业绩比较基准|费率改革|风格漂移", text_l):
        _add_global("CN_PUBLIC_FUND_BENCHMARK", 0.85, "公募考核向宽基基准收敛，推动资金回补低配大盘权重", "pub_fund_bench")

    # Note: CSRC suspended 转融券 (securities relending) effective 2024-07-11;
    # stale `转融通` live crash trigger removed to prevent inactive-rule false stress alerts.
    if re.search(r"雪球|敲入|量化|dma|微盘|期指贴水", text_l) and re.search(r"敲入|踩踏|平仓|深贴水|恐慌|收缩", text_l):
        _add_global("CN_QUANT_SNOWBALL_STRESS", 1.15, "量化降仓或雪球敲入引发中小微盘流动性踩踏与波动飙升", "cn_quant_stress")

    # A-share index rebalance (strictly exclude HK-only Hang Seng rebalance -> routes to Southbound!)
    if re.search(r"换样|调样|成份股|成分股|msci.*调整|ipo|解禁|回购增持再贷款", text_l):
        if region == "HK" or (re.search(r"恒生", text_l) and not re.search(r"上证|中证|科创|沪深|msci", text_l)):
            _add_global("CN_SOUTHBOUND_AH_ARBITRAGE", 0.45, "恒生指数/恒生科技成份股调整引发港股通被动资金换仓", "hk_rebalance", vol_only=True)
        elif re.search(r"回购增持再贷款", text_l):
            _add_global("CN_INDEX_REBALANCE_SUPPLY", 0.80, "央行回购增持再贷款改善筹码供求", "cn_buyback_loan")
        elif re.search(r"大额解禁|ipo加速|巨额再融资", text_l):
            _add_global("CN_INDEX_REBALANCE_SUPPLY", -0.65, "筹码供给放量短期承压资金面", "cn_supply")
        else:
            # Zero-sum index rebalances are volatility-only events, not directional bull tilts!
            _add_global("CN_INDEX_REBALANCE_SUPPLY", 0.55, "A股主要指数定期换样引发被动基金机械换仓与阶段波动", "cn_rebalance", vol_only=True)

    # ==================== RING 5: SECTOR MESO, POLICY & ORTHOGONAL PHYSICAL CYCLES ====================
    if re.search(r"反内卷|限产|自律|错峰|产能出清|遏制低价|价格战缓和", text_l):
        _add_global("CN_ANTI_INVOLUTION", 1.00, "行业反内卷自律限产扭转恶性价格战，推动光伏/电池/化工/钢铁/快递盈利反转", "anti_involution")
    if re.search(r"集采|医保目录|商保|创新药支付|设备更新贴息", text_l):
        sign = -0.85 if re.search(r"大幅降价|超预期降幅|灵魂砍价", text_l) else 0.85
        _add_global("CN_HEALTHCARE_VBP_REFORM", sign, "医药支付与集采政策边际变化重定价创新药与医疗器械板块", "healthcare_vbp")
    if re.search(r"以旧换新|国补|消费补贴|免税政策|促消费", text_l):
        _add_global("CN_CONSUMER_TRADEIN_SUBSIDY", 0.90, "消费品以旧换新国补直接拉动家电、汽车、消费电子与零售景气", "tradein_sub")
    if re.search(r"特高压|国家电网|核电核准|稀土指标|开采总量|国防预算|星网|低轨卫星", text_l):
        _add_global("CN_GRID_NUCLEAR_DEFENSE_CAPEX", 0.95, "电网/核电/稀土/星网等国家战略投资落地提升核心龙头订单能见度", "grid_nuc_def")

    # 3 Completely Orthogonal Physical Nodes (fixes R1 Review C3!)
    if re.search(r"长江.{0,6}来水|三峡入库|丰水|枯水|来水偏[枯丰少多]|水电来水|水电发电", text_l):
        sign = -0.90 if re.search(r"枯水|干旱|来水偏枯|偏少|承压", text_l) else 0.90
        _add_global("CN_HYDRO_WATER_INFLOW", sign, "长江流域来水水文周期直接重估水电盈利并与动力煤形成反向跷跷板", "cn_hydro")
    if re.search(r"极端高温|酷暑|寒潮|极端低温|用电负荷创新高|拉闸限电", text_l):
        _add_global("CN_EXTREME_WEATHER_LOAD", 0.85, "极端气温推高用电负荷，同步拉动电煤日耗与空调家电旺季需求", "cn_weather_load")
    if re.search(r"能繁母猪|生猪出栏|猪价|猪粮比", text_l):
        sign = -0.85 if re.search(r"猪价下跌|猪价走低|母猪增产|产能过剩|跌破", text_l) else 0.85
        _add_global("CN_HOG_BIOLOGICAL_CYCLE", sign, "能繁母猪存栏与猪价周期直接重估生猪养殖盈利", "cn_hog")

    # ==================== RING 6: SPECIFIC COMPANY & ETF NOTICES IN NEWS ====================
    if (
        from_policy_calendar and not is_scheduled_event and status in {"", "confirmed", "effective"}
        and _approved_moutai_cash_dividend(title)
    ):
        _add_stock("600519", "COMPANY_DIVIDEND_BUYBACK", 1.10,
                   "茅台分红方案进入公告观察，个股估值使用正式公司资料", vol_only=True)

    if re.search(r"异常波动|偏离值超过|立案调查|监管函|非标", text_l):
        m_code = re.search(r"\b([0368]\d{5})\b", f"{text} {src_url}")
        if m_code:
            _add_stock(m_code.group(1), "COMPANY_GOVERNANCE_HAIRCUT", 0.90, "交易异常波动/合规警示触发短期估值诚信折价与波动放大", haircut_pct=4.0)

    etf_codes_found = re.findall(r"\b((?:51|56|58|15|16|52|55)\d{4})\b", text)
    if re.search(r"临停|停牌|明显高于参考净值|溢价|限额|限购|退市", text_l):
        for ec in set(etf_codes_found):
            _add_etf(ec, "ETF_QDII_PREMIUM_HALT", 1.15, f"{ec} 发生高溢价临停或限购警示，场内安全边际显著受损", haircut_pct=3.5)
        if re.search(r"纳指|纳斯达克|qdii|联接", text_l) and not etf_codes_found:
            for ec in ("159509", "513100", "513300", "159941", "159632", "159501", "159696"):
                _add_etf(ec, "ETF_QDII_PREMIUM_HALT", 0.45, "纳指QDII场外限购收紧抬升场内高溢价与回归风险", haircut_pct=2.0)

    if re.search(r"转债", text_l) and re.search(r"到期|摘牌|强赎|违约|下修|兑付", text_l):
        _add_global("ETF_CONVERTIBLE_CREDIT_CALL", 0.45, "转债到期摘牌/条款博弈提醒核对强赎与纯债底安全边际", "cb_event")

    return global_shocks, stock_shocks, etf_shocks


def extract_company_disclosure_shocks(
    disclosures_payload: dict[str, Any] | None,
    as_of_date: date,
    *,
    pending_buybacks: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Use exchange index titles as issuer-specific volatility watches pending the original."""
    if not disclosures_payload:
        return {}, []
    rows = disclosures_payload.get("rows") or []
    stock_shocks: dict[str, list[dict[str, Any]]] = {}
    parsed_log: list[dict[str, Any]] = []

    seen_documents = set()
    for row in rows:
        key = str(row.get("key") or "")
        if not key.startswith("a-share:"):
            continue
        code = key.split(":", 1)[1].strip()
        docs = row.get("documents") or []
        if not docs:
            continue

        for doc in docs:
            title = str(doc.get("title") or doc.get("headline") or "").strip()
            if not title:
                continue
            # FIX C6: read actual `at` field first!
            doc_date = _parse_iso_date(
                doc.get("at") or doc.get("published_at") or doc.get("date") or doc.get("printed_date"),
                as_of_date,
            )
            age_days = float((as_of_date - doc_date).days)
            if not 0.0 <= age_days <= 30.0:
                continue
            document = source_document_url(doc.get("url"))
            if document:
                identity = (code, document)
                if identity in seen_documents:
                    continue
                seen_documents.add(identity)

            if re.search(
                r"(?:股份|股票|A股)回购"
                r"|(?<!逆)回购.{0,16}(?:股份|股票|A股|注销|进展|报告书|股权激励|员工持股)"
                r"|(?:集中竞价|拟|待实施|尚未实施|终止|取消).*(?<!逆)回购",
                title,
            ) and not re.search(r"(?:证券|债券|股票)质押式回购", title):
                if pending_buybacks is not None:
                    pending_buybacks.append({
                        "code": code, "title": title, "at": doc.get("at"),
                        "url": doc.get("url") or "", "reason": "awaiting_repurchase_document_review",
                    })
                continue

            node_id = None
            intensity = 0.0
            # Headings identify the topic and the name to monitor, not the
            # outcome, financial magnitude or ongoing execution status.
            if re.search(r"立案调查|行政处罚|非标准审计", title):
                node_id, intensity = "COMPANY_GOVERNANCE_HAIRCUT", 1.40
            elif re.search(r"监管函|问询函|异常波动|质押冻结|(?<!不)减持股份|大股东减持", title):
                node_id, intensity = "COMPANY_GOVERNANCE_HAIRCUT", 0.85
            elif re.search(r"业绩预亏|业绩预减|商誉减值|净利润.*下降", title):
                node_id, intensity = "COMPANY_EARNINGS_PEAD", 1.00
            elif re.search(r"终止.*员工持股", title):
                node_id, intensity = "COMPANY_GOVERNANCE_HAIRCUT", 0.45
            elif re.search(r"独立.*董事.*辞任|独立.*董事.*辞职", title):
                node_id, intensity = "COMPANY_GOVERNANCE_HAIRCUT", 0.10
            elif re.search(r"董事长.*辞职|总经理.*辞职|财务总监.*辞职", title):
                node_id, intensity = "COMPANY_GOVERNANCE_HAIRCUT", 0.50
            elif re.search(r"中期分红|特别分红|派息|员工持股计划.*完成|非交易过户完成|增持计划", title):
                node_id = "COMPANY_DIVIDEND_BUYBACK"
                intensity = 0.80 if "分红" in title else 0.55
            elif re.search(r"具备商运条件|通过168小时试运行|投产|上市许可申请获受理|临床试验批准|新船建造进展|中标|重大合同", title):
                node_id = "COMPANY_CAPACITY_NDA_ORDER"
                intensity = 0.90 if re.search(r"商运|168小时|上市许可|中标|重大合同", title) else 0.65
            elif re.search(r"业绩预增|扭亏为盈|净利润.*增长|利润.*超预期", title):
                node_id = "COMPANY_EARNINGS_PEAD"
                intensity = 0.85

            if node_id and abs(intensity) > 0:
                node = FACTOR_NODES[node_id]
                decay = time_decay(age_days, node.half_life_days)
                entry = {
                    "node_id": node_id,
                    "intensity": round(intensity * decay, 3),
                    "label_zh": title[:38],
                    "reason_zh": f"交易所标题索引，待核公告原文及结果：{title}",
                    "haircut_pct": 0.0,
                    "vol_only": True,
                    "evidence_basis": "exchange_title_only",
                    "source_id": f"disc:{code}:{doc_date.isoformat()}",
                    "url": doc.get("url") or "",
                }
                stock_shocks.setdefault(code, []).append(entry)
                parsed_log.append({"code": code, **entry})

    return stock_shocks, parsed_log


def _reviewed_ashare_repurchases(
    records: list[dict[str, Any]], cutoff: str, as_of_date: date,
    *, direction_events=None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Use the normal editorial event selector and its first-known cutoff."""
    shocks: dict[str, list[dict[str, Any]]] = {}
    reviewed: list[dict[str, Any]] = []
    grouped: dict[tuple[str, str], list[tuple[dict[str, Any], int, frozenset[str]]]] = {}
    for event in policy_news({"event_records": records}, cutoff):
        action = event.get("share_repurchase")
        if action is None or news_status(event) not in {"confirmed", "effective"}:
            continue
        age = (as_of_date - date.fromisoformat(event["date_cst"])).days
        if not 0 <= age <= 30:
            continue
        instrument = action["instrument_id"]
        directions = frozenset(
            row["direction"] for row in event.get("exposures", ())
            if row["instrument_id"] == instrument
        )
        grouped.setdefault((instrument, action["document_sha256"]), []).append((event, age, directions))

    for (instrument, digest), cases in sorted(grouped.items()):
        code = instrument.split(":", 1)[1]
        interpretations = {
            (event["share_repurchase"]["purpose"], event["share_repurchase"]["repurchased_shares"],
             event["share_repurchase"].get("cancelled_shares"), age, directions)
            for event, age, directions in cases
        }
        if len(interpretations) != 1:
            reviewed.append({
                "code": code, "document_sha256": digest, "status": "conflicting_reviews",
                "event_ids": sorted(event["event_id"] for event, _, _ in cases),
            })
            continue
        event, age, directions = min(cases, key=lambda case: (
            cutoff_time(case[0]["received_at"]), case[0]["event_id"],
        ))
        action = event["share_repurchase"]
        reviewed.append({
            "code": code, "event_id": event["event_id"], "revision": event["revision"],
            "title": event["headline"], "source_url": event["source_url"],
            "received_at": event["received_at"], "purpose": action["purpose"],
            "repurchased_shares": action["repurchased_shares"],
            "cancelled_shares": action.get("cancelled_shares"), "document_sha256": digest,
        })
        if not action.get("cancelled_shares") or directions not in ({"up"}, {"down"}):
            continue
        if direction_events is not None and (event["event_id"], event["revision"]) not in direction_events:
            continue
        node_id = "COMPANY_DIVIDEND_BUYBACK"
        decay = time_decay(age, FACTOR_NODES[node_id].half_life_days)
        intensity = 0.80 if directions == {"up"} else -0.80
        shocks.setdefault(code, []).append({
            "node_id": node_id, "intensity": round(intensity * decay, 3),
            "label_zh": event["headline"][:38], "haircut_pct": 0.0,
            "reason_zh": f"已核实注销 {action['cancelled_shares']:,} 股，按原事件传导记录评估",
            "source_id": event["event_id"], "url": event["source_url"],
        })
    return shocks, reviewed


def visible_etf_premium(row, catalogue, cutoff, calendar_overrides=None):
    """Select only a verified comparison for the product's current listing session."""
    channel = catalogue.get("channel") or row.get("channel")
    venue = VENUES.get(channel)
    if not cutoff or not venue or row.get("currency") != venue[1]:
        return None
    row = {**row, "channel": channel}
    observation = catalogue.get("premium_observation") or catalogue.get("iopv_observation")
    if observation and not (row.get("premium_observation") or row.get("iopv_observation")):
        row = {**row, "premium_observation": observation}
    return validated_premium_observation(
        row, cutoff, require_latest_session=True, calendar_overrides=calendar_overrides,
    )


def extract_etf_inventory_shocks(
    inventory_payload: dict[str, Any] | None,
    etf_universe: list[dict[str, Any]],
    gold_locked: bool,
    *,
    cutoff: str | None = None,
    calendar_overrides=None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Extract eligible per-fund premiums and preserve catalogue alerts as metadata."""
    inv_by_code: dict[str, dict[str, Any]] = {}
    for row in (inventory_payload or {}).get("rows") or []:
        c = str(row.get("code") or "").strip()
        if c:
            inv_by_code[c] = row

    etf_shocks: dict[str, list[dict[str, Any]]] = {}
    etf_meta: dict[str, dict[str, Any]] = {}

    for e in etf_universe:
        code = str(e.get("ticker") or e.get("code") or "").strip()
        if not code:
            continue
        inv = inv_by_code.get(code) or {}
        premium = visible_etf_premium(inv, e, cutoff, calendar_overrides)
        dev_pct = premium["premium_pct"] if premium else None
        prem_status = str(e.get("premium_status") or "").lower()
        ac = str(e.get("asset_class") or inv.get("asset_class") or "")
        ch = str(e.get("channel") or e.get("market_channel") or inv.get("channel") or "")
        name = str(e.get("name") or inv.get("name") or code)
        fee_pct = _safe_float(inv.get("fee") or e.get("fee_total_pct") or e.get("fee"))
        is_gold_locked = bool(gold_locked and ac == "gold")

        etf_meta[code] = {
            "code": code,
            "name": name,
            "channel": ch,
            "asset_class": ac,
            "region": str(e.get("region") or ""),
            "close": premium["close"] if premium else _safe_float(inv.get("close")),
            "nav": premium["nav"] if premium else _safe_float(inv.get("nav")),
            "deviation_pct": round(dev_pct, 2) if dev_pct is not None else None,
            "premium_input_evidence": premium["evidence"] if premium else None,
            "premium_status": prem_status or None,
            "fee_pct": fee_pct,
            "quality": inv.get("quality"),
            "gold_locked": is_gold_locked,
        }

        if dev_pct is not None and dev_pct >= 2.0:
            prem_i = min(1.8, (dev_pct - 1.5) / 4.0)
            etf_shocks.setdefault(code, []).append(
                {
                    "node_id": "ETF_QDII_PREMIUM_HALT",
                    "intensity": round(prem_i, 3),
                    "label_zh": f"场内实测溢价 +{dev_pct:.2f}%",
                    "reason_zh": f"二级市场价格较参考净值溢价 +{dev_pct:.2f}%，存在临停与溢价回落磨损",
                    "haircut_pct": round(min(15.0, dev_pct), 2),
                }
            )
    return etf_shocks, etf_meta


def build_active_causal_state(
    root: Path,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    historical_inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the complete, deduplicated, strictly causal Six-Ring shock state."""
    repo = root.resolve()
    state_dir = repo / "equity/state"

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    current_cutoff = market_state.get("as_of_cst")
    if (historical_inputs is None and as_of_override and current_cutoff
            and cutoff_time(as_of_override) < cutoff_time(current_cutoff)):
        if "." in __package__:
            from ..freeze_research_inputs import replay_inputs
        else:
            from freeze_research_inputs import replay_inputs
        historical_inputs = replay_inputs(repo, cutoff_time(as_of_override))
        if historical_inputs is None:
            raise ValueError("指定历史截点没有完整封存的 A 股评估输入")

    if historical_inputs is not None:
        inputs = historical_inputs["inputs"]
        market_state = inputs["market_state"]
        gold_snapshot = inputs["gold_snapshot"]
        policy_cal = inputs["policy_calendar"]
        ind_data = inputs["a_share_industries"]
        etf_raw = inputs["etf_universe"]
        funding_study = inputs.get("funding_study")
    else:
        gold_snapshot = json.loads((repo / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        policy_cal = json.loads((state_dir / "policy_calendar.json").read_text(encoding="utf-8"))
        ind_data = json.loads((state_dir / "a_share_industries.json").read_text(encoding="utf-8"))
        etf_raw = json.loads((state_dir / "etf_universe.json").read_text(encoding="utf-8"))
        try:
            funding_study = json.loads((state_dir / "equity_funding_study.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            funding_study = None
    etf_list = etf_raw.get("etfs", etf_raw) if isinstance(etf_raw, dict) else etf_raw

    edition_id = str(market_state.get("edition_id") or "")
    economic_cutoff = str(market_state.get("as_of_cst") or policy_cal.get("as_of_cst") or "")
    versioned_model = historical_inputs is not None and inputs.get("equity_financial_releases") is not None
    as_of_str = economic_cutoff if versioned_model else as_of_override or economic_cutoff
    as_of_date = _parse_iso_date(as_of_str, date(2026, 11, 30))
    core_klines = load_equity_model_shard(
        repo, "core.json", market_state.get("as_of_cst"), market_state.get("calendar_overrides"),
        frozen_input=historical_inputs, frozen_key="core_klines",
    )

    if historical_inputs is not None:
        disc_payload = inputs.get("edition_disclosures")
        inv_payload = inputs.get("edition_inventory")
    else:
        disc_payload = _read_cas_latest(state_dir / "edition_disclosures" / edition_id)
        inv_payload = {"rows": list(load_enriched_etf_inventory(repo, cutoff=as_of_str).values())}

    # 1. Quantitative liquidity & global K-line spillover signals
    if historical_inputs is not None:
        if "." in __package__:
            from ..freeze_research_inputs import replay_gold_root
        else:
            from freeze_research_inputs import replay_gold_root
        gold_view = replay_gold_root(repo, historical_inputs)
    else:
        gold_view = nullcontext(repo)
    with gold_view as gold_root:
        quant_shocks, quant_metrics = extract_liquidity_and_spillover_signals(
            market_state, gold_snapshot, core_klines, funding_study, root=gold_root,
        )
    quant_buckets = {(s["node_id"], s["dedup_bucket"]) for s in quant_shocks}

    # 2. Policy briefs + Upcoming events + Optional external/stress news
    news_shocks: list[dict[str, Any]] = []
    stock_direct: dict[str, list[dict[str, Any]]] = {}
    etf_direct: dict[str, list[dict[str, Any]]] = {}

    def _merge_direct(dst: dict[str, list[dict[str, Any]]], src: dict[str, list[dict[str, Any]]]) -> None:
        for k, arr in src.items():
            dst.setdefault(k, []).extend(arr)

    cutoff = as_of_str or as_of_date.isoformat()
    ftse_record = inputs.get("ashare_index_rebalance") if historical_inputs is not None else read_review(repo)
    ftse_review = reviewed_rebalance(ftse_record, cutoff, market_state.get("calendar_overrides"))
    use_scoped_rebalance = historical_inputs is None or "ashare_index_rebalance" in historical_inputs["source_sha256"]
    if historical_inputs is not None:
        if "." in __package__:
            from ..freeze_research_inputs import replay_material_reader
        else:
            from freeze_research_inputs import replay_material_reader
        read_receipt = replay_material_reader(repo, historical_inputs)
        source_checks = {"material_reader": read_receipt}
    else:
        def read_receipt(path):
            return read_material(repo, path)

        source_checks = {"evidence_root": repo}
    verified = verified_news_by_revision(
        policy_cal, cutoff, **source_checks, legacy_replay=historical_inputs is not None and not versioned_model,
    )
    briefs = [(item, True) for item in policy_news(policy_cal, cutoff)]
    briefs.extend((item, False) for item in policy_news({}, cutoff, extra_news))
    for brief, from_policy_calendar in briefs:
        if use_scoped_rebalance and is_ftse_china_review(brief):
            continue
        if "share_repurchase" in brief or not equity_news_in_scope(brief, "a_share"):
            # Structured facts are handled below using the editorial records only.
            continue
        if from_policy_calendar and not source_document_url(brief.get("source_url")):
            continue
        confirmed = verified.get((brief.get("event_id"), brief.get("revision")), {}) if from_policy_calendar else {}
        g, st, et = classify_single_news_item(
            brief, as_of_date, from_policy_calendar=from_policy_calendar, verified_surprise=confirmed.get("surprise"),
        )
        news_shocks.extend(g)
        _merge_direct(stock_direct, st)
        _merge_direct(etf_direct, et)

    for ev in upcoming_equity_events(policy_cal, cutoff, **source_checks):
        if use_scoped_rebalance and is_ftse_china_review(ev):
            continue
        if not equity_news_in_scope(ev, "a_share"):
            continue
        g, st, et = classify_single_news_item(ev, as_of_date, is_scheduled_event=True, from_policy_calendar=True)
        news_shocks.extend(g)
        _merge_direct(stock_direct, st)
        _merge_direct(etf_direct, et)

    stock_direct = {code: one_equity_shock_per_document(shocks) for code, shocks in stock_direct.items()}

    # 3. Official exchange company disclosures and reviewed repurchase facts.
    pending_buybacks: list[dict[str, Any]] = []
    disc_stock_shocks, disc_log = extract_company_disclosure_shocks(
        visible_disclosures(disc_payload, cutoff), as_of_date, pending_buybacks=pending_buybacks
    )
    _merge_direct(stock_direct, disc_stock_shocks)
    records = policy_cal.get("event_records") or []
    repurchase_direction = set()
    for event in records:
        if not isinstance(event, dict) or not isinstance(action := event.get("share_repurchase"), dict):
            continue
        key = (event.get("event_id"), event.get("revision"))
        if not isinstance(key[0], str) or type(key[1]) is not int:
            continue
        selected = verified.get(key)
        if selected is None or selected.get("share_repurchase") != action or selected.get("material") != event.get("material"):
            continue
        if "material" not in event or primary_source_digest(event, read_receipt) == action["document_sha256"]:
            repurchase_direction.add(key)
    buyback_shocks, reviewed_buybacks = _reviewed_ashare_repurchases(
        records, cutoff, as_of_date, direction_events=repurchase_direction,
    )
    _merge_direct(stock_direct, buyback_shocks)
    confirmed = {(row["code"], row["source_url"]) for row in reviewed_buybacks if "source_url" in row}
    pending_buybacks = [row for row in pending_buybacks if (row["code"], row["url"]) not in confirmed]

    # 4. Sector trading crowding from 278d official Shenwan L1 history
    sector_direct, sector_metrics = extract_sector_crowding_shocks(
        ind_data, as_of_str, market_state.get("calendar_overrides"),
    )

    # 5. ETF IOPV premium, high-risk status & Gold red-light compliance metadata
    inv_etf_shocks, etf_meta = extract_etf_inventory_shocks(
        inv_payload, etf_list, bool(quant_metrics.get("gold_locked")),
        cutoff=as_of_str, calendar_overrides=market_state.get("calendar_overrides"),
    )
    _merge_direct(etf_direct, inv_etf_shocks)

    # 6. Deterministic sorted geometric deduplication (fixes R1 Review H8 & C4!)
    all_global_events: list[dict[str, Any]] = []
    raw_node_sums: dict[str, float] = {}
    vol_only_sums: dict[str, float] = {}
    node_event_traces: dict[str, list[dict[str, Any]]] = {}

    for s in quant_shocks:
        all_global_events.append(s)
        nid = s["node_id"]
        raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + float(s["intensity"])
        node_event_traces.setdefault(nid, []).append(s)

    grouped_news: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in one_equity_shock_per_document(news_shocks):
        key = (s["node_id"], s["dedup_bucket"])
        grouped_news.setdefault(key, []).append(s)

    for (nid, bucket), items in sorted(grouped_news.items()):
        # Sort deterministically: news_brief before scheduled_event, then highest abs(intensity), then source_id
        items.sort(
            key=lambda x: (0 if x["source_type"] == "news_brief" else 1, -abs(x["intensity"]), x["source_id"])
        )
        in_quant = (nid, bucket) in quant_buckets
        weights = (0.35, 0.15) if in_quant else (1.0, 0.30, 0.12)

        for idx, s in enumerate(items):
            if idx >= len(weights):
                break
            w = weights[idx]
            adj_i = round(float(s["intensity"]) * w, 3)
            if abs(adj_i) < 0.03:
                continue
            s_adj = {**s, "intensity": adj_i, "dedup_weight": w}
            all_global_events.append(s_adj)
            if s_adj.get("vol_only"):
                vol_only_sums[nid] = vol_only_sums.get(nid, 0.0) + abs(adj_i)
            else:
                raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + adj_i
            node_event_traces.setdefault(nid, []).append(s_adj)

    # Build clean active node summary
    active_nodes: list[dict[str, Any]] = []
    all_nids = sorted(set(raw_node_sums.keys()) | set(vol_only_sums.keys()))
    for nid in all_nids:
        node = FACTOR_NODES.get(nid)
        if not node:
            continue
        raw_sum = raw_node_sums.get(nid, 0.0)
        vol_sum = vol_only_sums.get(nid, 0.0)
        sat = saturate_intensity(raw_sum, node.saturation_cap)
        sat_vol = saturate_intensity(vol_sum, node.saturation_cap)
        if abs(sat) < 0.05 and sat_vol < 0.08:
            continue
        # Compute unambiguous A-share directional polarity (fixes R4 Review C1!)
        if nid == "GOLD_RED_LIGHT_LOCK":
            a_share_impact = "compliance_lock"
        elif abs(sat) < 0.05:
            a_share_impact = "vol_only"
        else:
            unit_eff = node.unit_val_pct - (node.unit_erp_bp / 10.0) * 1.1
            if abs(unit_eff) < 1e-6:
                a_share_impact = "bearish" if (node.is_stress_node and sat > 0) else "neutral"
            else:
                a_share_impact = "bullish" if (sat * unit_eff) > 0 else "bearish"
        active_nodes.append(
            {
                "node_id": nid,
                "ring": node.ring,
                "ring_short_zh": RINGS[node.ring]["short_zh"],
                "name_zh": node.name_zh,
                "mechanism_zh": node.mechanism_zh,
                "is_stress_node": bool(node.is_stress_node),
                "a_share_impact": a_share_impact,
                "raw_intensity": round(raw_sum, 3),
                "saturated_intensity": round(sat, 3),
                "vol_only_intensity": round(sat_vol, 3),
                "source_count": len(node_event_traces.get(nid, [])),
                "sources": [
                    {
                        "source_type": ev["source_type"],
                        "title_zh": ev["title_zh"],
                        "detail_zh": ev["detail_zh"],
                        "intensity": ev["intensity"],
                        "vol_only": bool(ev.get("vol_only")),
                        **({"source_url": ev["source_document"]} if ev.get("source_document") else {}),
                    }
                    for ev in sorted(
                        node_event_traces.get(nid, []),
                        key=lambda x: abs(x["intensity"]),
                        reverse=True,
                    )[:4]
                ],
            }
        )
    active_nodes.sort(key=lambda x: max(abs(x["saturated_intensity"]), x["vol_only_intensity"] * 0.6), reverse=True)

    return {
        "edition_id": edition_id,
        "as_of_date": as_of_date.isoformat(),
        "as_of_cst": as_of_str,
        "input_mode": "archived" if historical_inputs is not None else "edition",
        "gold_locked": bool(quant_metrics.get("gold_locked")),
        "quant_metrics": quant_metrics,
        "node_raw_intensities": {k: round(v, 4) for k, v in raw_node_sums.items()},
        "vol_only_intensities": {k: round(v, 4) for k, v in vol_only_sums.items()},
        "active_nodes": active_nodes,
        "global_event_count": len(all_global_events),
        "stock_direct_shocks": stock_direct,
        **({"index_rebalance_review": ftse_review} if ftse_review else {}),
        "disclosure_parsed_count": len(disc_log),
        **({"buyback_disclosure_audit": {"pending": pending_buybacks, "reviewed": reviewed_buybacks}}
           if pending_buybacks or reviewed_buybacks else {}),
        "sector_direct_shocks": sector_direct,
        "sector_metrics": sector_metrics,
        "etf_direct_shocks": etf_direct,
        "etf_meta": etf_meta,
    }

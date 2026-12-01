"""Zero-key Regional & Global Cross-Market Spillover Provider (Korea/Taiwan/Japan/Biotech/Shipping/Credit).

Provides both:
  1. `load_regional_spillovers_offline(root)`: 100% deterministic offline snapshot derived from
     repository K-lines (`equity/state/klines/core.json`) with strict `bool`/`isfinite` guards.
  2. `fetch_regional_spillovers_live(timeout=15)`: Zero-key public Yahoo Finance v8 chart fetcher
     (paced via `http.HostRateLimiter`, using `adjclose` for dividend-clean ETF returns and raw
     `close` for spot last price) capturing high-signal non-US & global spillover proxies:
       - `KRW=X` (USD/KRW — highest-beta Asian trade FX bellwether; `signal_polarity=-1` on trade)
       - `EWY` (iShares MSCI South Korea — live USD EM Korea equity / stabilization-fund proxy)
       - `EWT` (iShares MSCI Taiwan — live USD Taiwan semiconductor supply-chain proxy)
       - `XBI` (SPDR S&P Biotech — global biotech/CXO financing cycle `US_BIOTECH_FINANCING_CYCLE`)
       - `EWW` (iShares MSCI Mexico — US-China tariff transshipment bellwether)
       - `BDRY` (Breakwave Dry Bulk Shipping — global freight rate proxy for COSCO/CMES)
       - `HYG` (iShares High Yield Bond — real-time US credit stress proxy; falling = stress UP)
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import http

LIVE_SPILLOVER_SYMBOLS: tuple[dict[str, Any], ...] = (
    {"id": "fx_USDKRW", "yahoo": "KRW=X", "name_zh": "美元兑韩元(亚太外贸温度计)", "node_id": "KR_TRADE_BELLWETHER", "signal_polarity": -1},
    {"id": "etf_EWY", "yahoo": "EWY", "name_zh": "韩国MSCI ETF(平准与EM权重锚)", "node_id": "KR_STABILIZATION_EM_FLOW", "signal_polarity": 1},
    {"id": "etf_EWT", "yahoo": "EWT", "name_zh": "台湾MSCI ETF(台积电AI算力链)", "node_id": "TW_TECH_SUPPLY_CHAIN", "signal_polarity": 1},
    {"id": "etf_XBI", "yahoo": "XBI", "name_zh": "美国生物科技ETF(创新药与CXO融资周期)", "node_id": "US_BIOTECH_FINANCING_CYCLE", "signal_polarity": 1},
    {"id": "etf_EWW", "yahoo": "EWW", "name_zh": "墨西哥ETF(北美转口贸易温度计)", "node_id": "GLOBAL_TRANSSHIPMENT_TARIFF", "signal_polarity": -1},
    {"id": "etf_BDRY", "yahoo": "BDRY", "name_zh": "干散货运价ETF(全球航运周期)", "node_id": "GLOBAL_SHIPPING_CHOKEPOINT", "signal_polarity": 1},
    {"id": "etf_HYG", "yahoo": "HYG", "name_zh": "美国高收益债ETF(信用利差代理)", "node_id": "US_PRIVATE_CREDIT_HY_STRESS", "signal_polarity": -1},
)


def _valid_pos_float(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if (math.isfinite(f) and f > 0.0) else None


def _ret_pct(closes: list[float], lb: int) -> float | None:
    if len(closes) <= lb or closes[-(lb + 1)] <= 0 or closes[-1] <= 0:
        return None
    return round((closes[-1] / closes[-(lb + 1)] - 1.0) * 100.0, 2)


def _parse_yahoo_chart(payload: dict[str, Any]) -> dict[str, Any]:
    chart_obj = payload.get("chart") or {}
    if chart_obj.get("error"):
        raise ValueError(f"Yahoo chart error: {chart_obj['error']}")
    results = chart_obj.get("result") or []
    if not results or not isinstance(results[0], dict):
        raise ValueError("Empty Yahoo chart payload")
    r0 = results[0]
    ind = r0.get("indicators") or {}
    quote_list = ind.get("quote") or []
    q0 = quote_list[0] if (quote_list and isinstance(quote_list[0], dict)) else {}
    adj_list = ind.get("adjclose") or []
    a0 = adj_list[0] if (adj_list and isinstance(adj_list[0], dict)) else {}

    timestamps = r0.get("timestamp") or []
    raw_closes = q0.get("close") or []
    raw_adj = a0.get("adjclose") or []
    use_adj = len(raw_adj) == len(raw_closes) and len(raw_adj) > 0

    spot_closes: list[float] = []
    ret_series: list[float] = []
    last_ts = None
    n = min(len(timestamps), len(raw_closes))
    for i in range(n):
        c_val = _valid_pos_float(raw_closes[i])
        if c_val is None:
            continue
        adj_val = _valid_pos_float(raw_adj[i]) if use_adj else c_val
        spot_closes.append(c_val)
        ret_series.append(adj_val if adj_val is not None else c_val)
        last_ts = timestamps[i]

    if len(spot_closes) < 2:
        raise ValueError("Insufficient valid closes")
    return {
        "last": round(spot_closes[-1], 4),
        "return_basis": "adjclose" if use_adj else "close",
        "ret_1d_pct": _ret_pct(ret_series, 1),
        "ret_5d_pct": _ret_pct(ret_series, 5),
        "ret_20d_pct": _ret_pct(ret_series, 20),
        "bars": len(spot_closes),
        "last_timestamp": last_ts,
    }


def fetch_regional_spillovers_live(
    symbols: tuple[dict[str, Any], ...] = LIVE_SPILLOVER_SYMBOLS,
    *,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch zero-key live cross-market spillover proxies via paced, verified HTTP transport."""
    rows: dict[str, Any] = {}
    ok_count = 0
    for spec in symbols:
        sym = str(spec["yahoo"])
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}?range=3mo&interval=1d"
        try:
            payload, receipt = http.fetch_json(url, timeout=timeout, retries=2)
            parsed = _parse_yahoo_chart(payload)
            rows[spec["id"]] = {
                "status": "ok",
                "symbol": sym,
                "name_zh": spec["name_zh"],
                "node_id": spec["node_id"],
                "signal_polarity": spec["signal_polarity"],
                **parsed,
                "receipt": receipt.as_dict(),
            }
            ok_count += 1
        except Exception as exc:  # noqa: BLE001
            rows[spec["id"]] = {
                "status": "error",
                "symbol": sym,
                "name_zh": spec["name_zh"],
                "node_id": spec["node_id"],
                "signal_polarity": spec["signal_polarity"],
                "error": str(exc)[:180],
            }
    return {
        "provider": "regional_spillover_live",
        "ok_count": ok_count,
        "total_count": len(symbols),
        "series": rows,
    }


def load_regional_spillovers_offline(root: Path) -> dict[str, Any]:
    """Deterministic zero-network regional spillover snapshot from `equity/state/klines/core.json`."""
    repo = root.resolve()
    core_path = repo / "equity/state/klines/core.json"
    try:
        core = json.loads(core_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "provider": "regional_spillover_offline",
            "status": "error",
            "error": str(exc)[:180],
            "ok_count": 0,
            "total_count": 0,
            "series": {},
        }
    series = core.get("series") or {}

    targets = (
        ("idx_KS11", "韩国KOSPI综合指数", "KR_STABILIZATION_EM_FLOW", 1),
        ("idx_TWII", "台湾加权指数", "TW_TECH_SUPPLY_CHAIN", 1),
        ("idx_N225", "日经225指数", "JP_CARRY_BOJ_SHOCK", -1),
        ("idx_TOPIX", "日本东证指数", "JP_CARRY_BOJ_SHOCK", -1),
        ("fx_USDJPY", "美元兑日元", "JPY_WEAKNESS_TOURISM_COMPETITION", 1),
        ("idx_GDAXI", "德国DAX指数", "EU_UK_GLOBAL_CB_RATES", -1),
        ("idx_NSEI", "印度Nifty50指数", "EM_INDIA_FLOW_SUBSTITUTION", 1),
        ("idx_SOX", "费城半导体指数", "TW_TECH_SUPPLY_CHAIN", 1),
        ("cmd_OIL", "布伦特原油", "RESOURCE_SUPPLY_SHOCK", 1),
        ("cmd_HG", "COMEX铜", "RESOURCE_SUPPLY_SHOCK", 1),
        ("idx_VIX", "CBOE波动率VIX", "US_DOLLAR_LIQUIDITY_STRESS", 1),
    )
    out: dict[str, Any] = {}
    for kid, name_zh, node_id, polarity in targets:
        bars = (series.get(kid) or {}).get("bars") or []
        valid_pairs: list[tuple[str, float]] = []
        for b in bars:
            if isinstance(b, list) and len(b) >= 5:
                c_val = _valid_pos_float(b[4])
                if c_val is not None:
                    valid_pairs.append((str(b[0]), c_val))
        if not valid_pairs:
            continue
        closes = [p[1] for p in valid_pairs]
        out[kid] = {
            "status": "ok",
            "name_zh": name_zh,
            "node_id": node_id,
            "signal_polarity": polarity,
            "as_of": valid_pairs[-1][0],
            "last": round(closes[-1], 4),
            "ret_1d_pct": _ret_pct(closes, 1),
            "ret_3d_pct": _ret_pct(closes, 3),
            "ret_5d_pct": _ret_pct(closes, 5),
            "ret_20d_pct": _ret_pct(closes, 20),
            "bars": len(closes),
        }
    return {
        "provider": "regional_spillover_offline",
        "status": "ok",
        "edition_id": core.get("edition_id"),
        "ok_count": len(out),
        "total_count": len(targets),
        "series": out,
    }

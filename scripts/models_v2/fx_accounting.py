"""Exact multiplicative CNY FX return accounting and empirical CNY optimal hedge guidance (W2-05).

Pure standard-library implementation guaranteeing Pure-USD Shock Invariance:
    For any foreign currency C quoted as USD/C (units of C per 1 USD, e.g. JPY, HKD):
        (1 + r_{C/CNY}) = (1 + r_{USD/CNY}) / (1 + r_{USD/C})
        (1 + r_{CNY})   = (1 + r_{local}) * (1 + r_{C/CNY})

    For any foreign currency C quoted as C/USD (USD per 1 unit of C, e.g. EUR, GBP):
        (1 + r_{C/CNY}) = (1 + r_{USD/CNY}) * (1 + r_{C/USD})
        (1 + r_{CNY})   = (1 + r_{local}) * (1 + r_{C/CNY})

Under a pure USD shock (e.g., USD/CNY -5% AND USD/JPY -5%, equivalently EUR/USD +5.2632%),
every non-USD cross rate against CNY is strictly invariant (0.0000% return), eliminating
JPY double-counting and first-order additive cross-term drift.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence


# Standard market quote conventions relative to USD:
# - "BASE_CNY": domestic currency (no FX conversion)
# - "USD": USD itself (converted directly via USD/CNY)
# - "USD_PER_CCY": quoted as C/USD (USD per 1 unit of C, e.g. EURUSD, GBPUSD, AUDUSD)
# - "CCY_PER_USD": quoted as USD/C (units of C per 1 USD, e.g. USDJPY, USDHKD, USDCHF)
FX_QUOTE_CONVENTION: dict[str, str] = {
    "CNY": "BASE_CNY",
    "CNH": "BASE_CNY",
    "RMB": "BASE_CNY",
    "USD": "USD",
    "HKD": "CCY_PER_USD",
    "JPY": "CCY_PER_USD",
    "CHF": "CCY_PER_USD",
    "CAD": "CCY_PER_USD",
    "SGD": "CCY_PER_USD",
    "TWD": "CCY_PER_USD",
    "KRW": "CCY_PER_USD",
    "INR": "CCY_PER_USD",
    "SAR": "CCY_PER_USD",
    "EUR": "USD_PER_CCY",
    "GBP": "USD_PER_CCY",
    "AUD": "USD_PER_CCY",
    "NZD": "USD_PER_CCY",
}


# Empirical CNY Optimal Hedge Guidance Matrix (W2-05).
# Captures CNY-investor variance decomposition and empirical local-asset vs FX/CNY correlation.
CNY_HEDGE_GUIDANCE_MATRIX: dict[str, dict[str, Any]] = {
    "SGOV": {
        "asset_group": "usd_cash_tbills",
        "currency": "USD",
        "empirical_fx_variance_share_pct": 99.3,
        "local_fx_corr_regime": "near_zero",
        "cny_vol_effect": "fx_dominated",
        "optimal_hedge_stance": "avoid_unhedged_prefer_cny_cash",
        "hedge_recommended": True,
        "guidance_zh": "规避裸汇持有美元短债/现金，优先境内人民币短融或货基（汇率贡献 99.3% 人民币端波动，锁汇后受 CIP 利差吞噬收益）。",
        "rationale": (
            "Short-duration USD T-bills (~0.18% ann local vol) are overwhelmed by USD/CNY "
            "FX volatility (~4%-5% ann), making 99.3% of CNY return variance pure FX noise; "
            "hedging back to CNY eliminates the nominal USD yield pickup via CIP carry."
        ),
        "aliases": ("USD_CASH", "ETFS_SGOV", "ETF_SGOV", "SHV", "USFR", "IB01", "VBIL"),
    },
    "SPX": {
        "asset_group": "us_equity",
        "currency": "USD",
        "empirical_fx_variance_share_pct": 7.5,
        "local_fx_corr_regime": "negative",
        "cny_vol_effect": "vol_reducing",
        "optimal_hedge_stance": "unhedged_preferred",
        "hedge_recommended": False,
        "guidance_zh": "优先不锁汇（美元在风险偏好回落时相对人民币走强，负相关性自然压低人民币计价波动并省去负锁汇利差）。",
        "rationale": (
            "Negative correlation between US equity returns and USD/CNY in risk-off regimes "
            "reduces CNY-denominated portfolio volatility relative to local USD volatility "
            "while avoiding persistent negative CNY-USD forward carry bleed."
        ),
        "aliases": ("US_SPX", "US_STOCK", "NDX", "IXIC", "VOO", "CSPX", "513500", "513100"),
    },
    "TOPIX": {
        "asset_group": "jp_equity",
        "currency": "JPY",
        "empirical_fx_variance_share_pct": 14.0,
        "local_fx_corr_regime": "negative",
        "cny_vol_effect": "vol_reducing",
        "optimal_hedge_stance": "unhedged_preferred",
        "hedge_recommended": False,
        "guidance_zh": "优先不锁汇（日元避险属性与日本出口股盈利呈负相关，精确按 JPY/CNY=(USD/CNY)/(USD/JPY) 核算可降低人民币端波动）。",
        "rationale": (
            "Japanese equities exhibit strong negative correlation with JPY/CNY: yen rallies "
            "during global stress cushion local TOPIX drawdowns in CNY terms, lowering total "
            "CNY volatility without hedging costs."
        ),
        "aliases": ("JP_TPX", "JP_STOCK", "N225", "513800", "513520"),
    },
    "DAX": {
        "asset_group": "eu_equity",
        "currency": "EUR",
        "empirical_fx_variance_share_pct": 19.5,
        "local_fx_corr_regime": "positive",
        "cny_vol_effect": "vol_amplifying",
        "optimal_hedge_stance": "hedge_awareness",
        "hedge_recommended": True,
        "guidance_zh": "警惕汇率放大波动（欧元与欧股同向共振，正相关性会推高人民币计价波动与回撤，需控制卫星仓位或评估锁汇成本）。",
        "rationale": (
            "EUR/CNY is positively correlated with European equity risk appetite, so unhedged "
            "EUR exposure amplifies CNY-denominated volatility and drawdowns; investors should "
            "size conservatively or account for partial FX hedging."
        ),
        "aliases": ("EU_DAX", "EU_STOCK", "GDAXI", "STOXX50E", "VGK", "159561", "513030"),
    },
    "HSI": {
        "asset_group": "hk_equity",
        "currency": "HKD",
        "empirical_fx_variance_share_pct": 4.5,
        "local_fx_corr_regime": "mild_negative",
        "cny_vol_effect": "near_neutral_usd_pegged",
        "optimal_hedge_stance": "unhedged_monitor_usdcny",
        "hedge_recommended": False,
        "guidance_zh": "港元联汇紧盯美元，港股通天然承担 USD/CNY 敞口；人民币端波动主要由港股本身驱动，常规配置无需额外锁汇。",
        "rationale": (
            "HKD is pegged to USD within a tight band (7.75-7.85); cross-rate HKD/CNY tracks "
            "USD/CNY closely via (USD/CNY)/(USD/HKD), contributing a minor share of HSI variance."
        ),
        "aliases": ("HK_HSI", "HK_STOCK", "HSTECH", "HSCEI", "02800", "513130"),
    },
    "GOLD": {
        "asset_group": "gold",
        "currency": "USD",
        "empirical_fx_variance_share_pct": 5.0,
        "local_fx_corr_regime": "mild_negative",
        "cny_vol_effect": "onshore_natural_cny",
        "optimal_hedge_stance": "prefer_onshore_cny_etf",
        "hedge_recommended": False,
        "guidance_zh": "优先境内人民币计价黄金 ETF（518880/518800），天然以人民币结算并免除个人换汇与跨境折溢价摩擦。",
        "rationale": (
            "Onshore SGE-backed gold ETFs directly deliver CNY-denominated gold exposure "
            "(XAU * USD/CNY) with low expense ratios and no retail FX conversion spread."
        ),
        "aliases": ("XAU", "CMD_XAU", "AU9999", "GLD", "518880", "518800"),
    },
}


def get_cny_hedge_guidance(symbol_or_asset: str) -> dict[str, Any] | None:
    """Look up empirical W2-05 CNY optimal hedge guidance for an asset or ticker."""
    key = str(symbol_or_asset or "").strip().upper()
    if not key:
        return None
    if key in CNY_HEDGE_GUIDANCE_MATRIX:
        return dict(CNY_HEDGE_GUIDANCE_MATRIX[key])
    # Strip common kline prefixes like idx_, etf_, cmd_
    stripped = key
    for prefix in ("IDX_", "ETF_", "CMD_", "FX_"):
        if stripped.startswith(prefix):
            stripped = stripped[len(prefix) :]
            break
    if stripped in CNY_HEDGE_GUIDANCE_MATRIX:
        return dict(CNY_HEDGE_GUIDANCE_MATRIX[stripped])
    for canonical, entry in CNY_HEDGE_GUIDANCE_MATRIX.items():
        aliases = {a.upper() for a in entry.get("aliases", ())}
        if key in aliases or stripped in aliases:
            return {"canonical_key": canonical, **entry}
    return None


def _require_finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite numeric value, got bool {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def cross_fx_return_to_cny(
    usd_cny_ret: float,
    usd_ccy_ret: float = 0.0,
    *,
    ccy_usd_ret: float | None = None,
) -> float:
    """Exact multiplicative simple FX return r_{C/CNY} converting 1 unit of currency C to CNY.

    - When `ccy_usd_ret` is None (default, USD/C quote convention such as JPY, HKD, USD where
      usd_ccy_ret=0.0):
          1 + r_{C/CNY} = (1 + r_{USD/CNY}) / (1 + r_{USD/C})
    - When `ccy_usd_ret` is provided (C/USD quote convention such as EURUSD, GBPUSD):
          1 + r_{C/CNY} = (1 + r_{USD/CNY}) * (1 + r_{C/USD})
    """
    r_usdcny = _require_finite_float(usd_cny_ret, "usd_cny_ret")
    gross_usdcny = 1.0 + r_usdcny
    if not math.isfinite(gross_usdcny) or gross_usdcny <= 0.0:
        raise ValueError(f"1 + usd_cny_ret must be finite and positive, got {gross_usdcny}")
    if ccy_usd_ret is not None:
        r_ccyusd = _require_finite_float(ccy_usd_ret, "ccy_usd_ret")
        gross_ccyusd = 1.0 + r_ccyusd
        if not math.isfinite(gross_ccyusd) or gross_ccyusd <= 0.0:
            raise ValueError(f"1 + ccy_usd_ret must be finite and positive, got {gross_ccyusd}")
        res = gross_usdcny * gross_ccyusd - 1.0
        if not math.isfinite(res):
            raise ValueError(f"Non-finite cross FX return computed from {usd_cny_ret!r}, {ccy_usd_ret!r}")
        return res
    r_usdccy = _require_finite_float(usd_ccy_ret, "usd_ccy_ret")
    gross_usdccy = 1.0 + r_usdccy
    if not math.isfinite(gross_usdccy) or gross_usdccy <= 0.0:
        raise ValueError(f"1 + usd_ccy_ret must be finite and positive, got {gross_usdccy}")
    res = (gross_usdcny / gross_usdccy) - 1.0
    if not math.isfinite(res):
        raise ValueError(f"Non-finite cross FX return computed from {usd_cny_ret!r}, {usd_ccy_ret!r}")
    return res


def cross_fx_log_return_to_cny(
    usd_cny_log_ret: float,
    usd_ccy_log_ret: float = 0.0,
    *,
    ccy_usd_log_ret: float | None = None,
) -> float:
    """Exact log-return equivalent of `cross_fx_return_to_cny`.

    ln(1 + r_{C/CNY}) = ln(1 + r_{USD/CNY}) - ln(1 + r_{USD/C})
                      = ln(1 + r_{USD/CNY}) + ln(1 + r_{C/USD})
    """
    u = _require_finite_float(usd_cny_log_ret, "usd_cny_log_ret")
    if ccy_usd_log_ret is not None:
        return u + _require_finite_float(ccy_usd_log_ret, "ccy_usd_log_ret")
    return u - _require_finite_float(usd_ccy_log_ret, "usd_ccy_log_ret")


def asset_return_in_cny(
    local_ret: float,
    *,
    currency: str = "USD",
    usd_cny_ret: float = 0.0,
    usd_ccy_ret: float | None = None,
    ccy_usd_ret: float | None = None,
) -> dict[str, float]:
    """Compute exact multiplicative CNY return for a local-currency asset.

    Identity:
        (1 + r_CNY) = (1 + r_local) * (1 + r_{C/CNY})
        r_CNY       = r_local + r_{C/CNY} + r_local * r_{C/CNY}
    """
    ccy = str(currency or "CNY").strip().upper()
    convention = FX_QUOTE_CONVENTION.get(ccy)
    if convention is None:
        raise ValueError(f"Unsupported currency for CNY FX accounting: {currency!r}")

    r_loc = _require_finite_float(local_ret, "local_ret")
    if not math.isfinite(1.0 + r_loc) or 1.0 + r_loc <= 0.0:
        raise ValueError(f"1 + local_ret must be finite and positive, got {1.0 + r_loc}")

    if convention == "BASE_CNY":
        r_fx = 0.0
    elif convention == "USD":
        r_fx = cross_fx_return_to_cny(usd_cny_ret, 0.0)
    elif convention == "USD_PER_CCY":
        if ccy_usd_ret is not None:
            r_fx = cross_fx_return_to_cny(usd_cny_ret, ccy_usd_ret=ccy_usd_ret)
        elif usd_ccy_ret is not None:
            r_fx = cross_fx_return_to_cny(usd_cny_ret, usd_ccy_ret=usd_ccy_ret)
        else:
            raise ValueError(f"Currency {ccy} requires ccy_usd_ret (e.g. {ccy}USD) or usd_ccy_ret")
    else:  # CCY_PER_USD (e.g. JPY, HKD)
        if usd_ccy_ret is not None:
            r_fx = cross_fx_return_to_cny(usd_cny_ret, usd_ccy_ret=usd_ccy_ret)
        elif ccy_usd_ret is not None:
            r_fx = cross_fx_return_to_cny(usd_cny_ret, ccy_usd_ret=ccy_usd_ret)
        else:
            raise ValueError(f"Currency {ccy} requires usd_ccy_ret (e.g. USD{ccy}) or ccy_usd_ret")

    gross_cny = (1.0 + r_loc) * (1.0 + r_fx)
    if not math.isfinite(gross_cny) or gross_cny <= 0.0:
        raise ValueError(f"Computed gross CNY return must be finite and positive, got {gross_cny}")
    r_cny = gross_cny - 1.0
    return {
        "cny_return": r_cny,
        "local_return": r_loc,
        "fx_return_to_cny": r_fx,
        "cross_term": r_loc * r_fx,
        "cny_log_return": math.log(gross_cny),
    }


def price_series_to_cny_returns(
    local_prices: Sequence[float],
    usd_cny_prices: Sequence[float] | None = None,
    *,
    currency: str = "USD",
    usd_ccy_prices: Sequence[float] | None = None,
    ccy_usd_prices: Sequence[float] | None = None,
    log_returns: bool = False,
) -> list[float]:
    """Convert aligned price series into exact multiplicative (or log) CNY returns."""
    n = len(local_prices)
    if n < 2:
        return []
    ccy = str(currency or "CNY").strip().upper()
    convention = FX_QUOTE_CONVENTION.get(ccy)
    if convention is None:
        raise ValueError(f"Unsupported currency: {currency!r}")

    if convention != "BASE_CNY":
        if usd_cny_prices is None or len(usd_cny_prices) != n:
            raise ValueError("Aligned usd_cny_prices required for non-CNY assets")
    if convention in ("CCY_PER_USD", "USD_PER_CCY"):
        if usd_ccy_prices is None and ccy_usd_prices is None:
            raise ValueError(f"Aligned FX cross series required for currency {ccy}")
        if usd_ccy_prices is not None and len(usd_ccy_prices) != n:
            raise ValueError("usd_ccy_prices length must match local_prices")
        if ccy_usd_prices is not None and len(ccy_usd_prices) != n:
            raise ValueError("ccy_usd_prices length must match local_prices")

    out: list[float] = []
    for i in range(1, n):
        p0 = _require_finite_float(local_prices[i - 1], f"local_prices[{i - 1}]")
        p1 = _require_finite_float(local_prices[i], f"local_prices[{i}]")
        if p0 <= 0.0 or p1 <= 0.0:
            raise ValueError(f"Non-positive local price at index {i}: {p0}, {p1}")
        r_loc = (p1 / p0) - 1.0
        r_usdcny = 0.0
        if convention != "BASE_CNY":
            u0 = _require_finite_float(usd_cny_prices[i - 1], f"usd_cny_prices[{i - 1}]")  # type: ignore[index]
            u1 = _require_finite_float(usd_cny_prices[i], f"usd_cny_prices[{i}]")  # type: ignore[index]
            if u0 <= 0.0 or u1 <= 0.0:
                raise ValueError(f"Non-positive USD/CNY rate at index {i}: {u0}, {u1}")
            r_usdcny = (u1 / u0) - 1.0
        r_usdccy = None
        if usd_ccy_prices is not None:
            c0 = _require_finite_float(usd_ccy_prices[i - 1], f"usd_ccy_prices[{i - 1}]")
            c1 = _require_finite_float(usd_ccy_prices[i], f"usd_ccy_prices[{i}]")
            if c0 <= 0.0 or c1 <= 0.0:
                raise ValueError(f"Non-positive USD/{ccy} rate at index {i}: {c0}, {c1}")
            r_usdccy = (c1 / c0) - 1.0
        r_ccyusd = None
        if ccy_usd_prices is not None:
            c0 = _require_finite_float(ccy_usd_prices[i - 1], f"ccy_usd_prices[{i - 1}]")
            c1 = _require_finite_float(ccy_usd_prices[i], f"ccy_usd_prices[{i}]")
            if c0 <= 0.0 or c1 <= 0.0:
                raise ValueError(f"Non-positive {ccy}/USD rate at index {i}: {c0}, {c1}")
            r_ccyusd = (c1 / c0) - 1.0

        res = asset_return_in_cny(
            r_loc,
            currency=ccy,
            usd_cny_ret=r_usdcny,
            usd_ccy_ret=r_usdccy,
            ccy_usd_ret=r_ccyusd,
        )
        out.append(res["cny_log_return"] if log_returns else res["cny_return"])
    return out


def _bars_close_map(bars: Sequence[Sequence[Any]] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for bar in bars or ():
        if isinstance(bar, (list, tuple)) and len(bar) >= 5:
            close = bar[4]
            if isinstance(close, (int, float)) and not isinstance(close, bool) and math.isfinite(close) and close > 0.0:
                out[str(bar[0])] = float(close)
    return out


def aligned_cny_returns_from_bars(
    asset_specs: Mapping[str, Mapping[str, Any]],
    series_pool: Mapping[str, Mapping[str, Any]],
    *,
    max_days: int = 120,
    log_returns: bool = True,
) -> tuple[list[str], dict[str, list[float]]]:
    """Align multi-currency K-line bar series on common trading dates and compute exact CNY returns.

    Each entry in `asset_specs` maps an output asset label to:
        {
            "series_id": "idx_TOPIX",
            "currency": "JPY",
            "usd_cny_id": "fx_USDCNY",          # optional; defaults to "fx_USDCNY" for non-CNY
            "usd_ccy_id": "fx_USDJPY",          # for CCY_PER_USD currencies (JPY, HKD, ...)
            "ccy_usd_id": "fx_EURUSD",          # for USD_PER_CCY currencies (EUR, GBP, ...)
        }
    Returns `(common_dates, returns_by_asset)`.
    """
    needed_ids: set[str] = set()
    for spec in asset_specs.values():
        needed_ids.add(str(spec["series_id"]))
        ccy = str(spec.get("currency", "CNY")).upper()
        conv = FX_QUOTE_CONVENTION.get(ccy)
        if conv is None:
            raise ValueError(f"Unsupported currency in asset_specs: {ccy!r}")
        if conv != "BASE_CNY":
            needed_ids.add(str(spec.get("usd_cny_id", "fx_USDCNY")))
        if spec.get("usd_ccy_id"):
            needed_ids.add(str(spec["usd_ccy_id"]))
        if spec.get("ccy_usd_id"):
            needed_ids.add(str(spec["ccy_usd_id"]))

    close_maps: dict[str, dict[str, float]] = {}
    for sid in needed_ids:
        entry = series_pool.get(sid) or {}
        cmap = _bars_close_map(entry.get("bars"))
        if not cmap:
            return [], {}
        close_maps[sid] = cmap

    common_dates = sorted(set.intersection(*(set(m) for m in close_maps.values()))) if close_maps else []
    if max_days > 0:
        common_dates = common_dates[-(max_days + 1) :]
    if len(common_dates) < 2:
        return common_dates, {}

    returns_by_asset: dict[str, list[float]] = {}
    for label, spec in asset_specs.items():
        sid = str(spec["series_id"])
        ccy = str(spec.get("currency", "CNY")).upper()
        conv = FX_QUOTE_CONVENTION[ccy]
        local_px = [close_maps[sid][d] for d in common_dates]
        usdcny_px = (
            [close_maps[str(spec.get("usd_cny_id", "fx_USDCNY"))][d] for d in common_dates]
            if conv != "BASE_CNY"
            else None
        )
        usdccy_px = (
            [close_maps[str(spec["usd_ccy_id"])][d] for d in common_dates]
            if spec.get("usd_ccy_id")
            else None
        )
        ccyusd_px = (
            [close_maps[str(spec["ccy_usd_id"])][d] for d in common_dates]
            if spec.get("ccy_usd_id")
            else None
        )
        returns_by_asset[label] = price_series_to_cny_returns(
            local_px,
            usdcny_px,
            currency=ccy,
            usd_ccy_prices=usdccy_px,
            ccy_usd_prices=ccyusd_px,
            log_returns=log_returns,
        )
    return common_dates, returns_by_asset


def decompose_cny_variance(
    local_returns: Sequence[float],
    fx_returns_to_cny: Sequence[float],
    *,
    annualization: float = 252.0,
) -> dict[str, Any]:
    """Decompose CNY-denominated return variance into local, FX, and covariance terms."""
    n = min(len(local_returns), len(fx_returns_to_cny))
    if n < 5:
        raise ValueError("Need at least 5 aligned observations for CNY variance decomposition")
    loc = [_require_finite_float(x, "local_returns") for x in local_returns[-n:]]
    fx = [_require_finite_float(x, "fx_returns_to_cny") for x in fx_returns_to_cny[-n:]]
    cny = [(1.0 + l) * (1.0 + f) - 1.0 for l, f in zip(loc, fx)]

    m_loc = sum(loc) / n
    m_fx = sum(fx) / n
    m_cny = sum(cny) / n
    denom = float(n - 1)
    var_loc = sum((x - m_loc) ** 2 for x in loc) / denom
    var_fx = sum((x - m_fx) ** 2 for x in fx) / denom
    cov_lf = sum((a - m_loc) * (b - m_fx) for a, b in zip(loc, fx)) / denom
    var_cny = sum((x - m_cny) ** 2 for x in cny) / denom

    std_loc = math.sqrt(max(var_loc, 0.0))
    std_fx = math.sqrt(max(var_fx, 0.0))
    std_cny = math.sqrt(max(var_cny, 0.0))
    corr_lf = cov_lf / (std_loc * std_fx) if std_loc > 1e-12 and std_fx > 1e-12 else 0.0
    corr_lf = max(-1.0, min(1.0, corr_lf))

    fx_share_pct = (var_fx / var_cny * 100.0) if var_cny > 1e-16 else 0.0
    vol_ratio = (std_cny / std_loc) if std_loc > 1e-12 else float("inf")

    if fx_share_pct >= 75.0:
        stance = "avoid_unhedged_prefer_cny_cash"
    elif corr_lf < -0.05 and vol_ratio <= 1.05:
        stance = "unhedged_preferred"
    elif corr_lf > 0.05 and vol_ratio > 1.05:
        stance = "hedge_awareness"
    else:
        stance = "neutral_monitor_fx"

    scale = math.sqrt(annualization) * 100.0
    return {
        "samples": n,
        "local_ann_vol_pct": round(std_loc * scale, 3),
        "fx_ann_vol_pct": round(std_fx * scale, 3),
        "cny_ann_vol_pct": round(std_cny * scale, 3),
        "local_fx_corr": round(corr_lf, 4),
        "fx_variance_share_pct": round(fx_share_pct, 2),
        "cov_contribution_pct": round((2.0 * cov_lf / var_cny * 100.0) if var_cny > 1e-16 else 0.0, 2),
        "cny_to_local_vol_ratio": round(vol_ratio, 4) if math.isfinite(vol_ratio) else None,
        "empirical_hedge_stance": stance,
    }


def verify_pure_usd_shock_invariance(
    shock_pct: float = -5.0,
    local_return_pct: float = 0.0,
) -> dict[str, Any]:
    """Verify exact Pure-USD Shock Invariance across JPY, HKD, and EUR cross-rates to CNY.

    Under a uniform USD shock `s = shock_pct / 100`:
        USD/CNY return = s
        USD/JPY return = s
        USD/HKD return = s
        EUR/USD return = 1 / (1 + s) - 1
    Every non-USD cross FX return to CNY MUST equal 0.0000% to floating-point precision,
    and every non-USD asset's CNY return MUST equal its exact local return.
    """
    s = _require_finite_float(shock_pct, "shock_pct") / 100.0
    if 1.0 + s <= 0.0:
        raise ValueError(f"shock_pct must be > -100%, got {shock_pct}")
    r_loc = _require_finite_float(local_return_pct, "local_return_pct") / 100.0
    eur_usd_ret = (1.0 / (1.0 + s)) - 1.0

    jpy_res = asset_return_in_cny(r_loc, currency="JPY", usd_cny_ret=s, usd_ccy_ret=s)
    hkd_res = asset_return_in_cny(r_loc, currency="HKD", usd_cny_ret=s, usd_ccy_ret=s)
    eur_res = asset_return_in_cny(r_loc, currency="EUR", usd_cny_ret=s, ccy_usd_ret=eur_usd_ret)
    usd_res = asset_return_in_cny(r_loc, currency="USD", usd_cny_ret=s)

    max_abs_err = max(
        abs(jpy_res["fx_return_to_cny"]),
        abs(hkd_res["fx_return_to_cny"]),
        abs(eur_res["fx_return_to_cny"]),
        abs(jpy_res["cny_return"] - r_loc),
        abs(hkd_res["cny_return"] - r_loc),
        abs(eur_res["cny_return"] - r_loc),
    )
    return {
        "usd_shock_pct": shock_pct,
        "local_return_pct": local_return_pct,
        "jpy_cny_fx_return_pct": jpy_res["fx_return_to_cny"] * 100.0,
        "hkd_cny_fx_return_pct": hkd_res["fx_return_to_cny"] * 100.0,
        "eur_cny_fx_return_pct": eur_res["fx_return_to_cny"] * 100.0,
        "usd_cny_fx_return_pct": usd_res["fx_return_to_cny"] * 100.0,
        "jpy_asset_cny_return_pct": jpy_res["cny_return"] * 100.0,
        "hkd_asset_cny_return_pct": hkd_res["cny_return"] * 100.0,
        "eur_asset_cny_return_pct": eur_res["cny_return"] * 100.0,
        "usd_asset_cny_return_pct": usd_res["cny_return"] * 100.0,
        "max_abs_invariance_error": max_abs_err,
        "pure_usd_shock_invariant": max_abs_err < 1e-12,
    }


def csv_min_variance_hedge_ratio(
    local_returns: Sequence[float],
    fx_returns: Sequence[float],
    *,
    min_ratio: float = 0.0,
    max_ratio: float = 1.25,
) -> dict[str, Any]:
    """Campbell, Serfaty-de Medeiros & Viceira (CSV 2010) minimum-variance FX hedge ratio.

    For a domestic-currency investor holding a foreign asset with local return `r_local`
    and FX return `r_FX` (domestic currency per 1 unit foreign currency), the hedged return
    is `r_p(h) = r_local + (1 - h) * r_FX`. Minimizing `Var(r_p(h))` yields:

        h*_MV = 1 + beta_{local, FX} = 1 + Cov(r_local, r_FX) / Var(r_FX)

    Clamped to `[min_ratio, max_ratio]` (default `[0.0, 1.25]`):
      - Positively correlated FX/equity (e.g. EUR/CNY & DAX): beta > 0 => h*_MV > 1 (heavy hedge).
      - Negatively correlated FX/equity (e.g. USD/CNY & SPX, JPY/CNY & TOPIX): beta < 0 => h*_MV < 1.
      - Uncorrelated FX/bills (e.g. SGOV): beta ~ 0 => h*_MV ~ 1.0 (full hedge).
    """
    n = min(len(local_returns), len(fx_returns))
    if n < 5:
        raise ValueError("Need at least 5 aligned observations for CSV minimum-variance hedge ratio")
    lo_b = _require_finite_float(min_ratio, "min_ratio")
    hi_b = _require_finite_float(max_ratio, "max_ratio")
    if lo_b > hi_b:
        raise ValueError(f"min_ratio ({lo_b}) must be <= max_ratio ({hi_b})")

    loc = [_require_finite_float(x, "local_returns") for x in local_returns[-n:]]
    fx = [_require_finite_float(x, "fx_returns") for x in fx_returns[-n:]]
    m_loc = sum(loc) / n
    m_fx = sum(fx) / n
    denom = float(n - 1)
    var_loc = sum((x - m_loc) ** 2 for x in loc) / denom
    var_fx = sum((x - m_fx) ** 2 for x in fx) / denom
    cov_lf = sum((a - m_loc) * (b - m_fx) for a, b in zip(loc, fx)) / denom

    if var_fx <= 1e-16:
        beta_lf = 0.0
        corr_lf = 0.0
    else:
        beta_lf = cov_lf / var_fx
        corr_lf = cov_lf / math.sqrt(max(1e-18, var_loc * var_fx)) if var_loc > 1e-16 else 0.0
        corr_lf = max(-1.0, min(1.0, corr_lf))

    h_raw = 1.0 + beta_lf
    h_clamped = max(lo_b, min(hi_b, h_raw))

    unhedged_var = var_loc + var_fx + 2.0 * cov_lf
    hedged_var = var_loc + ((1.0 - h_clamped) ** 2) * var_fx + 2.0 * (1.0 - h_clamped) * cov_lf
    var_red_pct = ((1.0 - hedged_var / unhedged_var) * 100.0) if unhedged_var > 1e-16 else 0.0

    return {
        "samples": n,
        "beta_local_fx": round(beta_lf, 6),
        "corr_local_fx": round(corr_lf, 6),
        "h_star_raw": round(h_raw, 6),
        "h_star_mv": round(h_clamped, 6),
        "clamped": abs(h_clamped - h_raw) > 1e-12,
        "bounds": [lo_b, hi_b],
        "unhedged_var": unhedged_var,
        "hedged_var": hedged_var,
        "variance_reduction_pct": round(var_red_pct, 3),
    }


def cip_hedge_net_utility(
    r_domestic_pct: float,
    r_foreign_pct: float,
    h_star: float,
    *,
    fx_vol_pct: float,
    risk_aversion: float = 3.0,
    local_fx_corr: float = 0.0,
    local_vol_pct: float = 0.0,
) -> dict[str, Any]:
    """Covered Interest Parity (CIP) carry & mean-variance net utility of FX hedging at ratio `h_star`.

    Computes:
      - Exact CIP 1Y forward carry: `c_CIP = ((1 + r_dom) / (1 + r_for) - 1) * 100`
      - Carry return impact at `h_star`: `h_star * c_CIP`
      - Mean-variance risk reduction gain: `0.5 * gamma * (Var(h=0) - Var(h=h_star))`
      - Net utility gain (% pa): `carry_impact_pct + risk_utility_gain_pct`
      - Closed-form CIP-adjusted utility-optimal hedge ratio `h_star_utility_optimal` clamped to `[0.0, 1.25]`.
    """
    r_dom = _require_finite_float(r_domestic_pct, "r_domestic_pct") / 100.0
    r_for = _require_finite_float(r_foreign_pct, "r_foreign_pct") / 100.0
    h = _require_finite_float(h_star, "h_star")
    sig_fx = _require_finite_float(fx_vol_pct, "fx_vol_pct") / 100.0
    gamma = _require_finite_float(risk_aversion, "risk_aversion")
    rho = _require_finite_float(local_fx_corr, "local_fx_corr")
    sig_loc = _require_finite_float(local_vol_pct, "local_vol_pct") / 100.0

    if 1.0 + r_for <= 0.0:
        raise ValueError("1 + r_foreign must be strictly positive")
    if sig_fx < 0.0 or sig_loc < 0.0 or gamma <= 0.0:
        raise ValueError("Volatilities must be non-negative and risk_aversion must be positive")
    if not (-1.0 <= rho <= 1.0):
        raise ValueError("local_fx_corr must be in [-1.0, 1.0]")

    cip_carry_dec = (1.0 + r_dom) / (1.0 + r_for) - 1.0
    cip_carry_pct = cip_carry_dec * 100.0
    carry_impact_pct = h * cip_carry_pct

    # Variance reduction from h=0 to h=h_star:
    # Var(0) - Var(h) = h * (2 - h) * sig_fx^2 + 2 * h * rho * sig_loc * sig_fx
    delta_var = h * (2.0 - h) * (sig_fx * sig_fx) + 2.0 * h * rho * sig_loc * sig_fx
    risk_utility_gain_pct = 0.5 * gamma * delta_var * 100.0
    net_utility_gain_pct = carry_impact_pct + risk_utility_gain_pct

    if sig_fx > 1e-12:
        h_mv_implied = 1.0 + (rho * sig_loc / sig_fx)
        h_util_raw = h_mv_implied + cip_carry_dec / (gamma * sig_fx * sig_fx)
        h_util_opt = max(0.0, min(1.25, h_util_raw))
    else:
        h_util_opt = 0.0

    return {
        "r_domestic_pct": round(r_dom * 100.0, 4),
        "r_foreign_pct": round(r_for * 100.0, 4),
        "h_star_evaluated": round(h, 6),
        "fx_vol_pct": round(sig_fx * 100.0, 4),
        "risk_aversion": round(gamma, 4),
        "cip_carry_pct": round(cip_carry_pct, 4),
        "carry_impact_pct": round(carry_impact_pct, 4),
        "risk_utility_gain_pct": round(risk_utility_gain_pct, 4),
        "net_utility_gain_pct": round(net_utility_gain_pct, 4),
        "hedge_beneficial": net_utility_gain_pct > 0.0,
        "h_star_utility_optimal": round(h_util_opt, 6),
    }

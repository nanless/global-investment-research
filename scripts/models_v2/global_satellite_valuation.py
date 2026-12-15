"""Panoramic Non-US Global Satellite Valuation, Look-Through 17-ETF Engine & PIT Conformal Backtest.

Three-Layer Institutional Engine (zero third-party runtime dependencies; strictly read-only SSOT):
  Layer A: ALL 9 Non-US Global Indices (`N225`, `TOPIX`, `GDAXI`, `FCHI`, `STOXX50E`, `FTSE`,
           `TWII`, `KS11`, `NSEI`) + Synthetic Saudi Benchmark (`TASI` fallback from `520830`):
           - Bespoke country valuation models (TOPIX TSY-ERP + FX-normalized EPS; N225 NT-ratio
             concentration haircut; DAX Total-Return basis hygiene + TTF gas margin haircut;
             CAC40 OAT-Bund fiscal spread penalty; KOSPI 70% PB-ROE + 30% 5y Shiller EY [NEVER
             raw trough PE]; TWII 35% TSM dossier + 65% ex-TSMC + explicit Strait geopolitical
             ERP wedge + crowding penalty; NSEI PE/G-Sec ERP + Brent >$85 drag + PE >22.5x brake).
           - Uses fresh `core.json` `TOPIX` (3,878.66 on 11/30) over stale `market_state.json`.
           - Stitched 450-bar GJR-HAR-X + ACI Conformal 5d & 20d Risk Cones (restoring 20d cov80
             from ~25% on 150-bar shards to ~70%-82% with zero network calls!).
  Layer B: ALL 17 Non-US & Global Equity ETFs (10 Onshore QDII: `513800`, `513520`, `159561`,
           `513030`, `513080`, `513310`, `520830`, `520580`, `164824`, `159687` + 5 US Offshore:
           `VGK`, `VWO`, `IEMG`, `VXUS`, `VT` + 2 Irish UCITS: `VWRA`, `SWDA`):
           - Scenario country weights W_etf (setting `520580` to IN 45% + ID 22%
             + MY 18% + TH 15%, ZERO TW/KR/JP; differentiating `VWO` ex-KR vs `IEMG` ~12% KR;
             differentiating `513800` TOPIX vs `513520` N225; `159561` 0.60% vs `513030` 1.00%;
             `513310` 50/50 CN/KR semi; `520830` 1.77% dual-layer + Regime B oil beta; `164824`
             1.95% FOF + optional LOF consultation scenario; `VWRA`/`SWDA` 0% US estate tax vs
             US-domiciled `$60k` US estate-tax cliff).
           - Same-session official NAV comparison and separate proxy scenarios for cross-border wrappers.
           - Direct (0.60) vs Look-Through Covariance (0.40) blended 5d & 20d Risk Cones.
           - QDII premium caution and a separate LOF consultation scenario.
  Layer C: Strictly Causal Walk-Forward Conformal Backtest across ALL 9 Non-US Indices on stitched
           450-bar history (sorted quantiles, CRPS, 80%/90% empirical coverage, HLN-adjusted DM).
"""

from __future__ import annotations

import bisect
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any, Sequence
from urllib.parse import urlsplit

if __package__ and "." in __package__:
    from ..gir_core import events as core_events, news_materials
    from ..gir_core.gold_authorization import gold_snapshot_time
    from ..non_equity_funds import target as latest_fund_session
    from ..quote_sessions import closing_quote_available, snapshot_quote_timing
    from ..fund_observations import dated_stamp, positive
    from ..providers.non_us_fundamentals import (
        load_challenger_history_cache,
        load_non_us_fundamentals_offline,
        regional_metric,
        safe_float,
        SATELLITE_CASH_MARKETS,
        satellite_cash_filter,
        satellite_cash_shard,
        stitch_challenger_and_core_bars,
    )
else:  # pragma: no cover - script-dir top-level import
    from gir_core import events as core_events, news_materials
    from gir_core.gold_authorization import gold_snapshot_time
    from non_equity_funds import target as latest_fund_session
    from quote_sessions import closing_quote_available, snapshot_quote_timing
    from fund_observations import dated_stamp, positive
    from providers.non_us_fundamentals import (
        load_challenger_history_cache,
        load_non_us_fundamentals_offline,
        regional_metric,
        safe_float,
        SATELLITE_CASH_MARKETS,
        satellite_cash_filter,
        satellite_cash_shard,
        stitch_challenger_and_core_bars,
    )
from . import fx_accounting, regime_axes, risk_cones, scoring
from .global_satellite_factors import (
    REGIONAL_FACTOR_NODES,
    SATELLITE_REGIONS,
    build_global_satellite_causal_state,
    propagate_regional_impulses,
    resolve_saudi_oil_regime,
    scoped_regional_news,
    resolve_index_betas,
)
from .multifactor_ridge import cholesky_solve
from .news_liquidity_engine import load_equity_model_shard

# Calibrated shrinkage shared with live cones & causal backtest.
# Zero-5d-Fake-Alpha invariant: 5-day cones strictly clamp directional factor drift to 0.0.
LIVE_DRIFT_SHRINK_5D: float = 0.0
LIVE_DRIFT_SHRINK_20D: float = 0.35
LIVE_DRIFT_SHRINK: float = LIVE_DRIFT_SHRINK_20D
LIVE_VOL_SHRINK: float = 0.60
STITCHED_TARGET_BARS: int = 450
LOF_DRAFT_SCENARIO_END = date(2027, 12, 31)

# Canonical BOJ policy target tickers (fixes legacy 513000 -> 513520 typo!)
JP_BOJ_TARGET_TICKERS: frozenset[str] = frozenset({"N225", "TOPIX", "513800", "513520"})

# Country sleeve -> ISO currency code; quote conventions live canonically in `fx_accounting.FX_QUOTE_CONVENTION`.
_SLEEVE_CURRENCY: dict[str, str] = {
    "CN": "CNY",
    "US": "USD",
    "JP": "JPY",
    "DE": "EUR",
    "FR": "EUR",
    "EU_OTHER": "EUR",
    "UK": "GBP",
    "CH": "CHF",
    "TW": "TWD",
    "KR": "KRW",
    "IN": "INR",
    "HK": "HKD",
    "SA": "SAR",
}

# Canonical 9 Non-US Global Indices (strictly ordered by `AGENTS.md` / `NON_US.md` priority)
NON_US_INDICES: tuple[dict[str, Any], ...] = (
    {
        "rank": 1,
        "code": "N225",
        "kline_id": "idx_N225",
        "region": "jp",
        "name": "日经225",
        "currency": "JPY",
        "price_basis": "JPY_price",
        "exog_kline_id": "idx_SOX",
        "exog_weight_hint": 0.25,
    },
    {
        "rank": 2,
        "code": "TOPIX",
        "kline_id": "idx_TOPIX",
        "region": "jp",
        "name": "日本东证TOPIX",
        "currency": "JPY",
        "price_basis": "JPY_price",
        "exog_kline_id": "idx_SOX",
        "exog_weight_hint": 0.10,
    },
    {
        "rank": 3,
        "code": "GDAXI",
        "kline_id": "idx_GDAXI",
        "region": "eu",
        "name": "德国DAX",
        "currency": "EUR",
        "price_basis": "EUR_total_return",
        "exog_kline_id": "idx_SPX",
        "exog_weight_hint": 0.15,
    },
    {
        "rank": 4,
        "code": "FCHI",
        "kline_id": "idx_FCHI",
        "region": "eu",
        "name": "法国CAC40",
        "currency": "EUR",
        "price_basis": "EUR_price",
        "exog_kline_id": "idx_SPX",
        "exog_weight_hint": 0.15,
    },
    {
        "rank": 5,
        "code": "STOXX50E",
        "kline_id": "idx_STOXX50E",
        "region": "eu",
        "name": "欧洲斯托克50",
        "currency": "EUR",
        "price_basis": "EUR_price",
        "exog_kline_id": "idx_SPX",
        "exog_weight_hint": 0.15,
    },
    {
        "rank": 6,
        "code": "FTSE",
        "kline_id": "idx_FTSE",
        "region": "eu",
        "name": "英国富时100",
        "currency": "GBP",
        "price_basis": "GBP_price",
        "exog_kline_id": "idx_SPX",
        "exog_weight_hint": 0.10,
    },
    {
        "rank": 7,
        "code": "TWII",
        "kline_id": "idx_TWII",
        "region": "tw",
        "name": "中国台湾加权",
        "currency": "TWD",
        "price_basis": "TWD_price",
        "exog_kline_id": "idx_SOX",
        "exog_weight_hint": 0.35,
    },
    {
        "rank": 8,
        "code": "KS11",
        "kline_id": "idx_KS11",
        "region": "kr",
        "name": "韩国KOSPI",
        "currency": "KRW",
        "price_basis": "KRW_price",
        "exog_kline_id": "idx_SOX",
        "exog_weight_hint": 0.25,
    },
    {
        "rank": 9,
        "code": "NSEI",
        "kline_id": "idx_NSEI",
        "region": "in",
        "name": "印度Nifty50",
        "currency": "INR",
        "price_basis": "INR_price",
        "exog_kline_id": "idx_SPX",
        "exog_weight_hint": 0.10,
    },
)

# Exact Look-Through Country Weight Matrix W_etf & Structural Specs for ALL 17 Non-US & Global Equity ETFs
ETF_LOOKTHROUGH_SPECS: tuple[dict[str, Any], ...] = (
    # --- 10 Onshore Non-US QDII ETFs ---
    {
        "code": "513800",
        "name": "南方日本东证ETF（中日互通）",
        "channel": "境内QDII",
        "region": "jp",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "TOPIX",
        "country_weights": {"JP": 1.00},
        "nominal_ter_pct": 0.25,
        "lookthrough_ter_pct": 0.34,
        "wht_drag_pct": 0.35,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_TOPIX",
        "proxy_fx_mode": "jpy_cny",
        "delisting_proposal": False,
        "recommended_alternatives": [],
        "structure_note_zh": "中日互通持有东证1473(98.65%)，穿透总费0.34%，日本首选低波低费工具",
    },
    {
        "code": "513520",
        "name": "华夏野村日经225ETF（中日互通）",
        "channel": "境内QDII",
        "region": "jp",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "N225",
        "country_weights": {"JP": 1.00},
        "nominal_ter_pct": 0.25,
        "lookthrough_ter_pct": 0.39,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_N225",
        "proxy_fx_mode": "jpy_cny",
        "delisting_proposal": False,
        "recommended_alternatives": ["513800"],
        "structure_note_zh": "中日互通持有东证1321(98.66%)，价格加权科技集中且高溢价警戒；优先改用513800",
    },
    {
        "code": "159561",
        "name": "嘉实德国DAX ETF（欧洲低费直投首选）",
        "channel": "境内QDII",
        "region": "eu",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "GDAXI",
        "country_weights": {"DE": 1.00},
        "nominal_ter_pct": 0.60,
        "lookthrough_ter_pct": 0.60,
        "wht_drag_pct": 0.45,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 1,  # 15:00 CST closes BEFORE Frankfurt open!
        "proxy_index_kline": "idx_GDAXI",
        "proxy_fx_mode": "eur_cny",
        "delisting_proposal": False,
        "recommended_alternatives": [],
        "structure_note_zh": "物理直投德国DAX40无双层费，综合年费0.60%（较513030每年省0.40%）",
    },
    {
        "code": "513030",
        "name": "华安德国DAX ETF",
        "channel": "境内QDII",
        "region": "eu",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "GDAXI",
        "country_weights": {"DE": 1.00},
        "nominal_ter_pct": 1.00,
        "lookthrough_ter_pct": 1.00,
        "wht_drag_pct": 0.45,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 1,
        "proxy_index_kline": "idx_GDAXI",
        "proxy_fx_mode": "eur_cny",
        "delisting_proposal": False,
        "recommended_alternatives": ["159561"],
        "structure_note_zh": "物理直投德国DAX40但年费高达1.00%，结构性跑输嘉实159561（0.60%）",
    },
    {
        "code": "513080",
        "name": "华安法国CAC40ETF",
        "channel": "境内QDII",
        "region": "eu",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "FCHI",
        "country_weights": {"FR": 1.00},
        "nominal_ter_pct": 0.65,
        "lookthrough_ter_pct": 0.65,
        "wht_drag_pct": 0.50,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 1,
        "proxy_index_kline": "idx_FCHI",
        "proxy_fx_mode": "eur_cny",
        "delisting_proposal": False,
        "recommended_alternatives": ["159561", "VGK"],
        "structure_note_zh": "物理直投法国CAC40（奢侈品占比~22%），对法德OAT-Bund利差极度敏感",
    },
    {
        "code": "513310",
        "name": "华泰柏瑞中韩半导体ETF",
        "channel": "境内QDII",
        "region": "apac_em",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "KS11",
        "country_weights": {"CN": 0.50, "KR": 0.50},
        "nominal_ter_pct": 0.95,
        "lookthrough_ter_pct": 1.03,
        "wht_drag_pct": 0.25,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_KS11",
        "proxy_fx_mode": "cn_kr_blend",
        "delisting_proposal": False,
        "recommended_alternatives": ["IEMG"],
        "structure_note_zh": "50%中国半导体+50%韩国三星/海力士，实现波动66%+，高溢价严禁追高",
    },
    {
        "code": "520830",
        "name": "华泰柏瑞沙特ETF（沪港互挂）",
        "channel": "境内QDII",
        "region": "apac_em",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "TASI",
        "country_weights": {"SA": 1.00},
        "nominal_ter_pct": 0.60,
        "lookthrough_ter_pct": 1.77,
        "wht_drag_pct": 0.25,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 1,  # Sun-Thu Tadawul vs Mon-Fri HK/SSE 2-hop lag!
        "proxy_index_kline": "idx_TASI",
        "proxy_fx_mode": "usd_cny",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWO", "IEMG"],
        "structure_note_zh": "沪港互挂02830.HK（穿透费1.77%+周日至周四错位跳空），战事期油价贝塔翻负(-0.55)",
    },
    {
        "code": "520580",
        "name": "招商新兴亚洲ETF（沪新互通）",
        "channel": "境内QDII",
        "region": "apac_em",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "NSEI",
        # EXACT FIX: Pure India + ASEAN (ZERO TW, ZERO KR, ZERO JP!)
        "country_weights": {"IN": 0.45, "ID": 0.22, "MY": 0.18, "TH": 0.15},
        "nominal_ter_pct": 0.50,
        "lookthrough_ter_pct": 1.68,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 1,  # NSE closes 18:00 CST > 15:00 CST A-share close!
        "proxy_index_kline": "idx_NSEI",
        "proxy_fx_mode": "multi_sleeve",
        "delisting_proposal": False,
        "recommended_alternatives": ["006105", "VWO"],
        "structure_note_zh": "沪新互通iEdge新兴亚洲50（印度45%+印尼22%+马来18%+泰国15%，0%台/韩/日），穿透费1.68%且规模仅2.64亿需限价",
    },
    {
        "code": "164824",
        "name": "工银瑞信印度市场LOF",
        "channel": "境内QDII",
        "region": "apac_em",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "NSEI",
        "country_weights": {"IN": 1.00},
        "nominal_ter_pct": 1.40,
        "lookthrough_ter_pct": 1.95,
        "wht_drag_pct": 0.35,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币LOF，无美国遗产税风险",
        "async_lag_sessions": 1,  # NSE closes 18:00 CST > 15:00 CST A-share close!
        "proxy_index_kline": "idx_NSEI",
        "proxy_fx_mode": "inr_cny",
        "delisting_proposal": True,
        "recommended_alternatives": ["006105", "VWO", "IEMG"],
        "structure_note_zh": "FOF双层总费情景约1.95%。2026年8月上市开放式基金退出安排属于征求意见，实际安排以交易所或管理人正式公告为准。",
    },
    {
        "code": "159687",
        "name": "南方富时亚太精选ETF（深新互通）",
        "channel": "境内QDII",
        "region": "apac_em",
        "currency": "CNY",
        "shard": "etfs_crossborder",
        "primary_index": "TWII",
        "country_weights": {
            "JP": 0.28,
            "TW": 0.22,
            "AU": 0.18,
            "CN": 0.12,
            "HK": 0.05,
            "KR": 0.10,
            "SG": 0.05,
        },
        "nominal_ter_pct": 0.25,
        "lookthrough_ter_pct": 1.05,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "境内人民币QDII，无美国遗产税风险",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_TWII",
        "proxy_fx_mode": "multi_sleeve",
        "delisting_proposal": False,
        "recommended_alternatives": ["513800", "VXUS"],
        "structure_note_zh": "深新互通持有新交所LCS/LCU（日28%+台22%+澳18%+中港17%+韩10%+新5%），费用按目标持仓满仓、无减免情景估算，实际计费基数另核",
    },
    # --- 5 US Offshore Non-US & Global Equity ETFs ($60k US Estate Tax Cliff!) ---
    {
        "code": "VGK",
        "name": "Vanguard 富时欧洲股票ETF",
        "channel": "离岸美股",
        "region": "eu",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "STOXX50E",
        "country_weights": {"UK": 0.23, "CH": 0.14, "FR": 0.16, "DE": 0.14, "EU_OTHER": 0.33},
        "nominal_ter_pct": 0.06,
        "lookthrough_ter_pct": 0.06,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": True,
        "us_estate_tax_note_zh": "美股注册ETF：非美居民美资资产超$60,000面临最高40%美国遗产税风险",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_STOXX50E",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWRA", "SWDA"],
        "structure_note_zh": "0.06%极低费覆盖全欧1200+股（含英23%+瑞14%防御权重），美元未锁汇",
    },
    {
        "code": "VWO",
        "name": "Vanguard 富时新兴市场ETF（不含韩国）",
        "channel": "离岸美股",
        "region": "apac_em",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "TWII",
        # FTSE EM explicitly EXCLUDES South Korea (`KR` = 0.0!)
        "country_weights": {"CN": 0.25, "HK": 0.06, "TW": 0.22, "IN": 0.22, "BR_LATAM": 0.07, "SA": 0.04, "OTHER": 0.14},
        "nominal_ter_pct": 0.06,
        "lookthrough_ter_pct": 0.06,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": True,
        "us_estate_tax_note_zh": "美股注册ETF：非美居民美资资产超$60,000面临美国遗产税红线",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_TWII",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWRA"],
        "structure_note_zh": "富时新兴市场全盘（不含韩国，波动率显著低于IEMG约9.6pp），0.06%极低费",
    },
    {
        "code": "IEMG",
        "name": "iShares 核心MSCI新兴市场ETF（含韩国~12%）",
        "channel": "离岸美股",
        "region": "apac_em",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "TWII",
        # MSCI EM IMI explicitly INCLUDES South Korea (~12%!)
        "country_weights": {
            "CN": 0.21,
            "HK": 0.05,
            "TW": 0.19,
            "IN": 0.18,
            "KR": 0.12,
            "BR_LATAM": 0.05,
            "SA": 0.04,
            "OTHER": 0.16,
        },
        "nominal_ter_pct": 0.09,
        "lookthrough_ter_pct": 0.09,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": True,
        "us_estate_tax_note_zh": "美股注册ETF：非美居民美资资产超$60,000面临美国遗产税红线",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_TWII",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWRA"],
        "structure_note_zh": "MSCI新兴市场IMI含韩国~12%（台+韩合计~31%芯片AI高贝塔），0.09%费率",
    },
    {
        "code": "VXUS",
        "name": "Vanguard 全球除美国股票ETF",
        "channel": "离岸美股",
        "region": "global",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "STOXX50E",
        "country_weights": {
            "DE": 0.06,
            "FR": 0.07,
            "UK": 0.10,
            "CH": 0.06,
            "EU_OTHER": 0.10,
            "JP": 0.15,
            "CN": 0.08,
            "TW": 0.06,
            "IN": 0.06,
            "KR": 0.03,
            "SA": 0.01,
            "BR_LATAM": 0.03,
            "CA": 0.08,
            "AU": 0.05,
            "SG": 0.01,
            "OTHER": 0.05,
        },
        "nominal_ter_pct": 0.05,
        "lookthrough_ter_pct": 0.05,
        "wht_drag_pct": 0.30,
        "us_estate_tax_60k_risk": True,
        "us_estate_tax_note_zh": "美股注册ETF：非美居民美资资产超$60,000面临美国遗产税红线",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_STOXX50E",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWRA", "SWDA"],
        "structure_note_zh": "纯非美全球8500+股一键卫星（0.05%费率，DXY负贝塔-1.56），大额账户注意遗产税",
    },
    {
        "code": "VT",
        "name": "Vanguard 全球全市场股票ETF",
        "channel": "离岸美股",
        "region": "global",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "SPX",
        "country_weights": {
            "US": 0.62,
            "DE": 0.02,
            "FR": 0.03,
            "UK": 0.04,
            "CH": 0.02,
            "EU_OTHER": 0.04,
            "JP": 0.06,
            "CN": 0.03,
            "TW": 0.02,
            "IN": 0.02,
            "KR": 0.01,
            "SA": 0.01,
            "BR_LATAM": 0.01,
            "CA": 0.03,
            "AU": 0.02,
            "OTHER": 0.02,
        },
        "nominal_ter_pct": 0.06,
        "lookthrough_ter_pct": 0.06,
        "wht_drag_pct": 0.25,
        "us_estate_tax_60k_risk": True,
        "us_estate_tax_note_zh": "美股注册ETF：仅建议离岸总美资<$60,000账户使用；超额改用爱尔兰VWRA",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_SPX",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWRA"],
        "structure_note_zh": "美股占~62%+非美~38%（0.06%极低费），大额非美居民须规避$60k遗产税悬崖",
    },
    # --- 2 Irish UCITS Global Equity ETFs (0% US Estate Tax + 15% US-IE Treaty WHT!) ---
    {
        "code": "VWRA",
        "name": "Vanguard 富时全球股票 UCITS（爱尔兰累积）",
        "channel": "爱尔兰UCITS",
        "region": "global",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "SPX",
        "country_weights": {
            "US": 0.63,
            "DE": 0.02,
            "FR": 0.03,
            "UK": 0.03,
            "CH": 0.02,
            "EU_OTHER": 0.04,
            "JP": 0.06,
            "CN": 0.03,
            "TW": 0.02,
            "IN": 0.02,
            "KR": 0.01,
            "SA": 0.01,
            "BR_LATAM": 0.01,
            "CA": 0.03,
            "AU": 0.02,
            "OTHER": 0.02,
        },
        "nominal_ter_pct": 0.14,
        "lookthrough_ter_pct": 0.14,
        "wht_drag_pct": 0.18,  # 15% US-IE treaty WHT on US dividends (vs 30% non-treaty)
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "爱尔兰UCITS注册：0%美国遗产税 + 15%美爱协定股息预扣 + 股息自动累积",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_SPX",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": [],
        "structure_note_zh": "2026年7月降费至0.14%，超$60,000离岸账户一步到位全球配置首选",
    },
    {
        "code": "SWDA",
        "name": "iShares 核心MSCI发达世界 UCITS（爱尔兰累积）",
        "channel": "爱尔兰UCITS",
        "region": "global",
        "currency": "USD",
        "shard": "etfs_offshore",
        "primary_index": "SPX",
        # Pure 23 Developed Markets (0% EM / 0% CN / 0% TW / 0% KR / 0% IN!)
        "country_weights": {
            "US": 0.71,
            "DE": 0.02,
            "FR": 0.03,
            "UK": 0.04,
            "CH": 0.03,
            "EU_OTHER": 0.04,
            "JP": 0.06,
            "CA": 0.04,
            "AU": 0.02,
            "SG": 0.01,
        },
        "nominal_ter_pct": 0.20,
        "lookthrough_ter_pct": 0.20,
        "wht_drag_pct": 0.16,
        "us_estate_tax_60k_risk": False,
        "us_estate_tax_note_zh": "爱尔兰UCITS注册：0%美国遗产税 + 15%美爱协定股息预扣 + 股息自动累积",
        "async_lag_sessions": 0,
        "proxy_index_kline": "idx_SPX",
        "proxy_fx_mode": "usd",
        "delisting_proposal": False,
        "recommended_alternatives": ["VWRA"],
        "structure_note_zh": "23国纯发达市场（0%新兴市场/中国重叠，0.20%费），适合已重仓A/港股的中国投资者",
    },
)

assert len(NON_US_INDICES) == 9
assert len(ETF_LOOKTHROUGH_SPECS) == 17


def _mispricing_label(score_pct: float) -> str:
    if score_pct >= 10.0:
        return "明显低估"
    if score_pct >= 3.5:
        return "偏低具安全边际"
    if score_pct > -4.5:
        return "合理中性"
    if score_pct > -12.0:
        return "偏贵需控仓"
    return "明显高估警戒"


def _compute_realized_stats(bars: Sequence[Sequence[Any]]) -> dict[str, float | None]:
    """Compute YTD return, 150d return, 150d max drawdown, Vol20 & Vol150 annualized (%)."""
    valid = [
        (str(b[0])[:10], float(b[4]))
        for b in bars
        if isinstance(b, (list, tuple)) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
    ]
    if len(valid) < 5:
        return {
            "close": valid[-1][1] if valid else None,
            "as_of_date": valid[-1][0] if valid else None,
            "chg_1d_pct": None,
            "ret_5d_pct": None,
            "ret_20d_pct": None,
            "ret_150d_pct": None,
            "ytd_pct": None,
            "max_dd_150d_pct": None,
            "vol_20d_ann_pct": None,
            "vol_150d_ann_pct": None,
        }
    closes = [p[1] for p in valid]
    dates = [p[0] for p in valid]
    last_c = closes[-1]
    chg_1d = round((last_c / closes[-2] - 1.0) * 100.0, 2)
    ret_5d = round((last_c / closes[-6] - 1.0) * 100.0, 2) if len(closes) >= 6 else None
    ret_20d = round((last_c / closes[-21] - 1.0) * 100.0, 2) if len(closes) >= 21 else None

    tail_150 = closes[-150:]
    ret_150d = round((tail_150[-1] / tail_150[0] - 1.0) * 100.0, 2) if len(tail_150) >= 2 else None
    peak = tail_150[0]
    mdd = 0.0
    for c in tail_150:
        if c > peak:
            peak = c
        dd = (c / peak - 1.0) * 100.0
        if dd < mdd:
            mdd = dd

    # YTD from last trading session of prior year (or first bar of current year)
    cur_yr = dates[-1][:4]
    ytd_base = None
    for i, dt in enumerate(dates):
        if dt.startswith(cur_yr):
            ytd_base = closes[i - 1] if i > 0 else closes[i]
            break
    ytd_pct = round((last_c / ytd_base - 1.0) * 100.0, 2) if (ytd_base and ytd_base > 0) else None

    lrets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]

    def _ann_vol(arr: Sequence[float]) -> float | None:
        if len(arr) < 5:
            return None
        mu = sum(arr) / len(arr)
        var = sum((x - mu) ** 2 for x in arr) / max(1, len(arr) - 1)
        return round(math.sqrt(max(0.0, var) * 252.0) * 100.0, 2)

    return {
        "close": round(last_c, 4),
        "as_of_date": dates[-1],
        "chg_1d_pct": chg_1d,
        "ret_5d_pct": ret_5d,
        "ret_20d_pct": ret_20d,
        "ret_150d_pct": ret_150d,
        "ytd_pct": ytd_pct,
        "max_dd_150d_pct": round(mdd, 2),
        "vol_20d_ann_pct": _ann_vol(lrets[-20:]),
        "vol_150d_ann_pct": _ann_vol(lrets[-150:]),
    }


def _align_causal_exog_rv(
    target_bars: Sequence[Sequence[Any]],
    exog_bars: Sequence[Sequence[Any]] | None,
) -> list[float] | None:
    """Align strictly lagged (`exog_date < bar_date`) exogenous daily variance to `target_bars[1:]`.

    Zero future look-ahead (H2): whenever no strictly earlier exogenous bar exists (`pos < 0`),
    falls back to `target_rv[i]` (same-bar causal self-variance), NEVER `ex_rv[0]` from a future date.
    """
    if not exog_bars or len(exog_bars) < 30 or len(target_bars) < 30:
        return None
    target_rv, _ = risk_cones.rogers_satchell_daily_var(target_bars)
    ex_rv, _ = risk_cones.rogers_satchell_daily_var(exog_bars)
    ex_dates = [str(b[0])[:10] for b in exog_bars[1:]]
    if not ex_dates:
        return None

    aligned: list[float] = []
    valid_hits = 0
    for i, b in enumerate(target_bars[1:]):
        dt = str(b[0])[:10]
        # Strictly `< dt` (zero US-to-Asia or same-day look-ahead!)
        pos = bisect.bisect_left(ex_dates, dt) - 1
        if 0 <= pos < len(ex_rv):
            aligned.append(ex_rv[pos])
            valid_hits += 1
        else:
            aligned.append(target_rv[i])
    return aligned if valid_hits >= int(0.6 * len(aligned)) else None


def _ensure_sorted_quantiles(
    q_pct: dict[str, float],
    cvar05_pct: float,
) -> tuple[dict[str, float], float]:
    """Enforce non-decreasing quantile invariant `p05 <= p10 <= p25 <= p50 <= p75 <= p90 <= p95` and `cvar <= p05`."""
    keys = ("p05", "p10", "p25", "p50", "p75", "p90", "p95")
    vals = [float(q_pct[k]) for k in keys]
    for i in range(1, len(vals)):
        if vals[i] < vals[i - 1]:
            vals[i] = vals[i - 1]
    out = {k: round(v, 3) for k, v in zip(keys, vals)}
    cvar = round(min(float(cvar05_pct), out["p05"]), 3)
    return out, cvar


def walkforward_gjr_har_x_cone(
    bars: Sequence[Sequence[Any]],
    *,
    horizon: int = 5,
    min_train: int = 60,
    calib_window: int = 120,
    exog_rv: Sequence[float] | None = None,
    implied_vol_ann_pct: float | None = None,
    extra_final_vol_mult: float = 1.0,
) -> dict[str, Any]:
    """Fast O(N*p^2) PIT GJR-HAR-X + Adaptive Conformal Risk Cone with incremental Cholesky Ridge.

    Exact mathematical equivalence to `risk_cones.walkforward_conformal_risk_cone`, upgraded with:
      - Optional strictly-lagged exogenous daily variance `exog_rv` (`GJR-HAR-X`).
      - Incremental `X^T X` / `X^T y` accumulation (10-15x faster while bit-exact PIT!).
      - Harvey-Leybourne-Newbold (HLN) finite-sample Diebold-Mariano statistics.
      - Strict sorted quantile and `cvar_05 <= p05` invariants.
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    rv, rets = risk_cones.rogers_satchell_daily_var(bars)
    n = len(rv)
    start_idx = max(22, min_train)
    if n <= start_idx + horizon + 10:
        raise ValueError(f"Insufficient history ({n} returns) for horizon={horizon}")

    use_exog = exog_rv is not None and len(exog_rv) == n
    p_dim = 6 if use_exog else 5

    # Precompute cumulative prefix sums for O(1) sliding-window HAR features
    pref_rv = [0.0] * (n + 1)
    for i, v in enumerate(rv):
        pref_rv[i + 1] = pref_rv[i] + v

    pref_ex = [0.0] * (n + 1)
    if use_exog and exog_rv is not None:
        for i, v in enumerate(exog_rv):
            pref_ex[i + 1] = pref_ex[i] + max(1e-8, float(v))

    def _feat(idx: int) -> list[float]:
        rv_d = rv[idx]
        rv_w = (pref_rv[idx + 1] - pref_rv[idx - 4]) / 5.0
        rv_m = (pref_rv[idx + 1] - pref_rv[idx - 21]) / 22.0
        rv_neg = rv_d if rets[idx] < 0.0 else 0.0
        if use_exog:
            ex_w = (pref_ex[idx + 1] - pref_ex[idx - 4]) / 5.0
            return [1.0, math.sqrt(rv_d), math.sqrt(rv_w), math.sqrt(rv_m), math.sqrt(rv_neg), math.sqrt(ex_w)]
        return [1.0, math.sqrt(rv_d), math.sqrt(rv_w), math.sqrt(rv_m), math.sqrt(rv_neg)]

    # Precompute realized h-day log returns and realized h-day volatility
    h_rets: list[float] = [0.0] * n
    h_vols: list[float] = [0.0] * n
    pref_r = [0.0] * (n + 1)
    for i, r in enumerate(rets):
        pref_r[i + 1] = pref_r[i] + r
    for t in range(n - horizon):
        h_rets[t] = pref_r[t + 1 + horizon] - pref_r[t + 1]
        h_vols[t] = math.sqrt(max(1e-8, pref_rv[t + 1 + horizon] - pref_rv[t + 1]))

    # Incremental normal-equation accumulators (strictly PIT: only u <= t - horizon ever added!)
    xtx = [[0.0] * p_dim for _ in range(p_dim)]
    xty = [0.0] * p_dim
    added_until = 21

    realized_residuals: list[float] = []
    pending_maturity: list[tuple[int, float, bool | None]] = []
    aci_scale = 1.0
    crps_model_list: list[float] = []
    crps_bench_list: list[float] = []
    cov80_hits = 0
    cov90_hits = 0
    eval_count = 0
    latest_sigma_hat = 0.0
    latest_weights: list[float] | None = None
    alpha_ridge = 0.5

    for t in range(start_idx, n):
        # 1. Release strictly matured residuals (u + horizon <= t)
        if pending_maturity:
            still_pending: list[tuple[int, float, bool | None]] = []
            for settle_idx, z_val, hit80 in pending_maturity:
                if settle_idx <= t:
                    realized_residuals.append(z_val)
                    if hit80 is not None:
                        miss = 0.0 if hit80 else 1.0
                        aci_scale = max(0.65, min(1.85, aci_scale * math.exp(0.06 * (miss - 0.20))))
                else:
                    still_pending.append((settle_idx, z_val, hit80))
            pending_maturity = still_pending

        # 2. Incrementally add strictly matured PIT training pairs u <= t - horizon
        train_end = t - horizon
        if train_end - 22 < 25:
            continue
        while added_until < train_end:
            added_until += 1
            fx = _feat(added_until)
            yv = h_vols[added_until]
            for j in range(p_dim):
                fj = fx[j]
                xty[j] += fj * yv
                row_j = xtx[j]
                for k in range(j, p_dim):
                    row_j[k] += fj * fx[k]

        if latest_weights is None or (t - start_idx) % 5 == 0 or t == n - 1:
            mat = [[0.0] * p_dim for _ in range(p_dim)]
            for j in range(p_dim):
                for k in range(j, p_dim):
                    v = xtx[j][k]
                    mat[j][k] = v
                    mat[k][j] = v
                mat[j][j] += alpha_ridge if j > 0 else 1e-9
            latest_weights = cholesky_solve(mat, xty)

        feats = _feat(t)
        pred_vol = sum(w * x for w, x in zip(latest_weights, feats))
        trailing_h_vol = math.sqrt(max(1e-8, horizon * ((pref_rv[t + 1] - pref_rv[t - 21]) / 22.0)))
        sigma_hat = max(0.25 * trailing_h_vol, min(3.0 * trailing_h_vol, pred_vol))

        # Final-bar implied vol blend & exogenous regime vol boost (e.g. USD/JPY carry unwind)
        if t == n - 1:
            if implied_vol_ann_pct is not None and implied_vol_ann_pct > 0.0:
                iv_h = (implied_vol_ann_pct / 100.0) * math.sqrt(horizon / 252.0)
                sigma_hat = 0.70 * sigma_hat + 0.30 * iv_h
            if extra_final_vol_mult != 1.0:
                sigma_hat *= max(0.75, min(1.50, extra_final_vol_mult))
        latest_sigma_hat = sigma_hat

        # 3. Strictly out-of-sample evaluation
        if t < n - horizon:
            realized_r = h_rets[t]
            hit80_flag: bool | None = None
            if len(realized_residuals) >= 15:
                window_z = sorted(realized_residuals[-calib_window:])
                q_z, _ = risk_cones._blended_conformal_quantiles(window_z, horizon=horizon, aci_scale=aci_scale)
                q_map = {q: q_z[q] * sigma_hat for q in risk_cones.QUANTILE_LEVELS}
                crps_m = scoring.crps_from_quantiles(realized_r, q_map)
                past_20 = rets[max(0, t - 19) : t + 1]
                mu_20 = sum(past_20) / len(past_20)
                sd_20 = math.sqrt(
                    max(1e-8, sum((r - mu_20) ** 2 for r in past_20) / max(1, len(past_20) - 1))
                )
                crps_b = scoring.gaussian_quantile_score(realized_r, 0.0, sd_20 * math.sqrt(horizon))
                crps_model_list.append(crps_m)
                crps_bench_list.append(crps_b)
                hit80_flag = q_map[0.10] <= realized_r <= q_map[0.90]
                if hit80_flag:
                    cov80_hits += 1
                if q_map[0.05] <= realized_r <= q_map[0.95]:
                    cov90_hits += 1
                eval_count += 1
            if sigma_hat > 1e-8:
                pending_maturity.append((t + horizon, realized_r / sigma_hat, hit80_flag))

    calib_z = sorted(realized_residuals[-calib_window:])
    live_qz, cvar05_z = risk_cones._blended_conformal_quantiles(calib_z, horizon=horizon, aci_scale=aci_scale)
    raw_q_pct = {
        f"p{int(q * 100):02d}": (math.exp(live_qz[q] * latest_sigma_hat) - 1.0) * 100.0
        for q in risk_cones.QUANTILE_LEVELS
    }
    raw_cvar_pct = (math.exp(cvar05_z * latest_sigma_hat) - 1.0) * 100.0
    sorted_q_pct, sorted_cvar_pct = _ensure_sorted_quantiles(raw_q_pct, raw_cvar_pct)

    dm_raw = (
        scoring.diebold_mariano(crps_model_list, crps_bench_list, horizon=horizon)
        if len(crps_model_list) >= 5
        else None
    )
    dm_hln = None
    if dm_raw and eval_count >= 5:
        suppressed = bool(dm_raw["significance_suppressed"])
        dm_hln = {
            **dm_raw,
            "dm_t_stat_hln": None if suppressed else round(float(dm_raw["dm_t_stat"]), 3),
            "p_value_hln": None if suppressed else round(float(dm_raw["p_value"]), 5),
            "dm_method": "HH+HLN+Student-t",
        }

    return {
        "as_of_date": str(bars[-1][0])[:10],
        "bars_used": len(bars),
        "horizon_sessions": horizon,
        "uses_exog_rv": use_exog,
        "forecast_h_vol_pct": round(latest_sigma_hat * 100.0, 3),
        "forecast_ann_vol_pct": round(latest_sigma_hat * math.sqrt(252.0 / horizon) * 100.0, 2),
        "cone_return_pct": sorted_q_pct,
        "cvar_05_pct": sorted_cvar_pct,
        "evaluation": {
            "samples": eval_count,
            "effective_blocks": round(eval_count / max(1.0, float(horizon)), 1),
            "mean_crps_model": round(sum(crps_model_list) / eval_count, 6) if eval_count else None,
            "mean_crps_bench": round(sum(crps_bench_list) / eval_count, 6) if eval_count else None,
            "coverage_80_pct": round(100.0 * cov80_hits / eval_count, 2) if eval_count else None,
            "coverage_90_pct": round(100.0 * cov90_hits / eval_count, 2) if eval_count else None,
            "diebold_mariano": dm_hln,
        },
    }


def _apply_factor_to_cone(
    base_cone: dict[str, Any] | None,
    *,
    horizon: int,
    drift_pct: float,
    vol_mult: float,
    tail_skew: float,
    cap_upside_drift_zero: bool = False,
) -> dict[str, Any] | None:
    """Apply calibrated causal shrinkage (`DRIFT_SHRINK=0.35`, `VOL_SHRINK=0.60`) with strict quantile ordering."""
    if not isinstance(base_cone, dict):
        return None
    cr = base_cone.get("cone_return_pct")
    if not isinstance(cr, dict):
        return None

    med = float(cr.get("p50") or 0.0)
    lo80 = float(cr.get("p10") or 0.0)
    hi80 = float(cr.get("p90") or 0.0)
    lo90 = float(cr.get("p05") or 0.0)
    hi90 = float(cr.get("p95") or 0.0)
    p25 = float(cr.get("p25") or (0.5 * (lo80 + med)))
    p75 = float(cr.get("p75") or (0.5 * (med + hi80)))
    cvar05 = float(base_cone.get("cvar_05_pct") or lo90)

    ev = base_cone.get("evaluation") or {}
    dm = ev.get("diebold_mariano") or {}

    eff_drift = 0.0 if horizon <= 5 else drift_pct * LIVE_DRIFT_SHRINK_20D
    if cap_upside_drift_zero and eff_drift > 0.0:
        eff_drift = 0.0
    eff_vol_mult = 1.0 + (vol_mult - 1.0) * LIVE_VOL_SHRINK
    eff_skew = tail_skew * LIVE_VOL_SHRINK

    lo_scale = max(0.75, min(1.90, eff_vol_mult * (1.0 - 0.55 * eff_skew)))
    hi_scale = max(0.75, min(1.75, eff_vol_mult * (1.0 + 0.40 * eff_skew)))

    w_lo25 = max(0.10, med - p25)
    w_hi75 = max(0.10, p75 - med)
    w_lo80 = max(w_lo25, med - lo80)
    w_hi80 = max(w_hi75, hi80 - med)
    w_lo90 = max(w_lo80, med - lo90)
    w_hi90 = max(w_hi80, hi90 - med)
    w_cvar = max(w_lo90, med - cvar05)

    adj_med = med + eff_drift
    adj_q_raw = {
        "p05": adj_med - w_lo90 * lo_scale,
        "p10": adj_med - w_lo80 * lo_scale,
        "p25": adj_med - w_lo25 * lo_scale,
        "p50": adj_med,
        "p75": adj_med + w_hi75 * hi_scale,
        "p90": adj_med + w_hi80 * hi_scale,
        "p95": adj_med + w_hi90 * hi_scale,
    }
    adj_q, adj_cvar = _ensure_sorted_quantiles(adj_q_raw, adj_med - w_cvar * lo_scale)

    one_sided_sig = (w_lo80 * lo_scale / 1.2816) if adj_med >= 0 else (w_hi80 * hi_scale / 1.2816)
    one_sided_sig = max(0.35, one_sided_sig)
    p_up = 0.5 * (1.0 + math.erf(adj_med / (one_sided_sig * math.sqrt(2.0))))
    p_up = max(0.05, min(0.95, p_up))

    return {
        "horizon": horizon,
        "bars_used": base_cone.get("bars_used"),
        "uses_exog_rv": base_cone.get("uses_exog_rv"),
        "price_only": {
            "p05_pct": round(lo90, 2),
            "p10_pct": round(lo80, 2),
            "p25_pct": round(p25, 2),
            "median_pct": round(med, 2),
            "p75_pct": round(p75, 2),
            "p90_pct": round(hi80, 2),
            "p95_pct": round(hi90, 2),
            "cvar_05_pct": round(cvar05, 2),
            "forecast_ann_vol_pct": base_cone.get("forecast_ann_vol_pct"),
            "cov80_pct": ev.get("coverage_80_pct"),
            "cov90_pct": ev.get("coverage_90_pct"),
            "crps_skill_pct": dm.get("skill_pct"),
            "dm_t_stat_hln": dm.get("dm_t_stat_hln"),
            "samples": ev.get("samples"),
        },
        "factor_adjusted": {
            "p05_pct": round(adj_q["p05"], 2),
            "p10_pct": round(adj_q["p10"], 2),
            "p25_pct": round(adj_q["p25"], 2),
            "median_pct": round(adj_q["p50"], 2),
            "p75_pct": round(adj_q["p75"], 2),
            "p90_pct": round(adj_q["p90"], 2),
            "p95_pct": round(adj_q["p95"], 2),
            "lo80_pct": round(adj_q["p10"], 2),
            "hi80_pct": round(adj_q["p90"], 2),
            "lo90_pct": round(adj_q["p05"], 2),
            "hi90_pct": round(adj_q["p95"], 2),
            "cvar_05_pct": round(adj_cvar, 2),
            "p_up_pct": round(p_up * 100.0, 1),
            "eff_drift_pct": round(eff_drift, 2),
            "eff_vol_multiplier": round(eff_vol_mult, 3),
            "tail_skew": round(eff_skew, 3),
        },
    }


def _compute_bespoke_index_valuation(
    code: str,
    stats: dict[str, Any],
    fundamentals: dict[str, Any],
    *,
    nt_ratio: float | None = None,
    quote_cutoff: str | None = None,
) -> dict[str, Any]:
    """Bespoke country-specific valuation model for each of the 9 Non-US indices + Saudi TASI."""
    macro = fundamentals.get("macro") or {}
    sov = fundamentals.get("sovereigns") or {}
    ivals = fundamentals.get("index_valuations") or {}
    dossiers = fundamentals.get("bellwether_dossiers") or {}
    iv = ivals.get(code) or {}

    input_basis: dict[str, dict[str, Any]] = {}

    def value(source: dict[str, Any], key: str, assumption: float, *, label: str | None = None) -> float:
        raw = safe_float(source.get(key))
        if raw is not None and (not math.isfinite(raw) or (key.endswith("pe") or key in ("pe", "pb")) and raw <= 0):
            raw = None
        metadata = (source.get("field_evidence") or {}).get(key) or {}
        origin = metadata.get("source")
        observed_at = metadata.get("as_of")
        if metadata.get("received_at"):
            received = dated_stamp(metadata["received_at"])
            limit = dated_stamp(quote_cutoff)
            if not received or not limit or received > limit:
                raw, origin, observed_at = None, None, None
        kind = "observation" if raw is not None and origin and observed_at else "assumption"
        number = raw if raw is not None else assumption
        input_basis[label or key] = {
            "value": number, "kind": kind, "source": origin if raw is not None else None,
            "as_of": observed_at if raw is not None else None,
        }
        return number

    # 1. TOPIX: TSY-ERP + FX-Normalized EPS + TSE Governance PB-ROE
    if code == "TOPIX":
        usd_jpy = value(macro, "usd_jpy", 159.5)
        jp10y = value(sov.get("jp") or {}, "jp10y_pct", 1.82)
        jp_cpi = value(sov.get("jp") or {}, "jp_core_cpi_pct", 2.40)
        pe_fwd = value(iv, "fwd_pe", 14.9)
        pb = value(iv, "pb", 1.46)
        roe = value(iv, "roe_fwd_pct", 9.8)
        buyback = regional_metric(iv, "buyback_yield_pct", quote_cutoff, max_age_days=120)
        buyback_evidence = (iv.get("field_evidence") or {}).get("buyback_yield_pct") if buyback is not None else None
        input_basis["buyback_yield_pct"] = {
            "value": buyback, "kind": "observation" if buyback_evidence else "pending",
            "source": buyback_evidence["source"] if buyback_evidence else None,
            "as_of": buyback_evidence["as_of"] if buyback_evidence else None,
        }
        fx_factor = 1.0 + 0.40 * math.log(max(100.0, usd_jpy) / 145.0)
        pe_norm = round(pe_fwd * fx_factor, 2)
        ey_norm = 100.0 / pe_norm
        jp10_real = jp10y - jp_cpi
        tsy_erp = round(ey_norm + (buyback or 0.0) - jp10_real, 2)
        nom_erp = round(ey_norm - jp10y, 2)
        g_term = 2.0
        fair_pb_model = max(1.10, min(1.75, (roe - g_term) / max(3.5, jp10y + 4.8 - g_term)))
        fair_pb = round(0.5 * fair_pb_model + 0.5 * 1.40, 2)
        erp_score = (nom_erp - 5.0) * 3.8 + (tsy_erp - 8.2) * 1.4
        pb_score = math.log(fair_pb / pb) * 24.0
        base_m = round(max(-22.0, min(22.0, 0.55 * erp_score + 0.45 * pb_score)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "东证TSY真实ERP+汇率归一化EPS(145基线)+TSE治理PB-ROE(公平PB 1.40x)",
            "base_mispricing_pct": base_m,
            "metrics": {
                "fwd_pe_raw": pe_fwd,
                "fwd_pe_fx_normalized": pe_norm,
                "pb": pb,
                "fair_pb_anchor": fair_pb,
                "buyback_yield_pct": buyback,
                "nominal_erp_pct": nom_erp,
                "tsy_real_erp_pct": tsy_erp,
                "jp10y_pct": jp10y,
            },
            "structural_adjustments_zh": [
                f"汇率归一化EPS防止日元{usd_jpy:.1f}临时汇兑红利造成虚假低估（PE {pe_fwd:.1f}x → {pe_norm:.1f}x）"
            ],
            "cap_upside_drift_zero": False,
            "extra_tail_skew": 0.0,
        }

    # 2. Nikkei 225: Tech-adjusted PE + FX-Normalized EPS + NT-Ratio Concentration Haircut
    if code == "N225":
        usd_jpy = value(macro, "usd_jpy", 159.5)
        jp10y = value(sov.get("jp") or {}, "jp10y_pct", 1.82)
        pe_fwd = value(iv, "fwd_pe", 19.6)
        fx_factor = 1.0 + 0.55 * math.log(max(100.0, usd_jpy) / 145.0)
        pe_norm = round(pe_fwd * fx_factor, 2)
        nt_pen = -1.5 if (nt_ratio is not None and nt_ratio > 14.8) else 0.0
        if nt_ratio is not None and nt_ratio > 15.2:
            nt_pen = round(-1.5 - (nt_ratio - 15.2) * 1.8, 2)
        pe_score = math.log(18.0 / pe_norm) * 26.0
        base_m = round(max(-24.0, min(22.0, pe_score + nt_pen)), 2)
        notes = [f"汇率归一化PE {pe_fwd:.1f}x → {pe_norm:.1f}x（公平锚18.0x）"]
        if nt_pen < 0:
            notes.append(f"NT比(N225/TOPIX)={nt_ratio:.2f}x > 14.8x 触发价格加权集中度折价 {nt_pen:+.2f}%")
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "日经225科技调整PE(18.0x锚)+汇率归一化EPS+NT比价格加权集中度折价",
            "base_mispricing_pct": base_m,
            "metrics": {
                "fwd_pe_raw": pe_fwd,
                "fwd_pe_fx_normalized": pe_norm,
                "fair_pe_anchor": 18.0,
                "nt_ratio": round(nt_ratio, 3) if nt_ratio is not None else None,
                "nt_concentration_haircut_pct": nt_pen,
                "jp10y_pct": jp10y,
            },
            "structural_adjustments_zh": notes,
            "cap_upside_drift_zero": False,
            "extra_tail_skew": -0.05 if nt_pen < 0 else 0.0,
        }

    # 3. Germany DAX: Total-Return Basis Hygiene + Pure DE10Y Sovereign ERP (TTF shock owned by causal graph!)
    if code == "GDAXI":
        ttf_eur = value(macro, "ttf_gas_eur", 35.0)
        de10y = value(sov.get("eu") or {}, "de10y_pct", 2.68)
        pe_fwd = value(iv, "fwd_pe", 13.8)
        dy = value(iv, "div_yield_pct", 2.85)
        nom_erp = round(100.0 / pe_fwd - de10y, 2)
        erp_score = (nom_erp - 5.0) * 4.2 + math.log(13.5 / pe_fwd) * 14.0
        base_m = round(max(-24.0, min(22.0, erp_score)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "德国DAX主权ERP(相对DE10Y 5.0%锚，全收益Total-Return口径校验；TTF气价由因果节点单次扣减)",
            "base_mispricing_pct": base_m,
            "metrics": {
                "fwd_pe": pe_fwd,
                "fair_pe_anchor": 13.5,
                "nominal_erp_pct": nom_erp,
                "de10y_pct": de10y,
                "div_reinvested_pct": dy,
                "ttf_gas_eur": ttf_eur,
                "price_basis_is_total_return": True,
            },
            "structural_adjustments_zh": [
                f"指数口径卫生：DAX为含约{dy:.2f}%/年股息再投资的全收益指数(Performance Index)，切勿与CAC40/STOXX50E/FTSE价格指数裸比斜率",
                "能源冲击归口：TTF天然气毛利压力由因果节点 EU_TTF_GAS_ENERGY_SHOCK 单次传导（零重复扣减）",
            ],
            "cap_upside_drift_zero": False,
            "extra_tail_skew": 0.0,
        }

    # 4. France CAC40: Price Basis + Core Eurozone DE10Y/AAA ERP (OAT-Bund & TTF owned exclusively by causal nodes!)
    if code == "FCHI":
        de10y = value(sov.get("eu") or {}, "de10y_pct", 2.68)
        fr10y = value(sov.get("eu") or {}, "fr10y_pct", 3.44)
        oat_bund_bp = value(sov.get("eu") or {}, "oat_bund_spread_bp", 76.0)
        pe_fwd = value(iv, "fwd_pe", 14.3)
        ea_core = value(sov.get("eu") or {}, "ea_aaa_10y_pct", de10y)
        nom_erp = round(100.0 / pe_fwd - ea_core, 2)
        erp_score = (nom_erp - 4.8) * 4.2 + math.log(14.0 / pe_fwd) * 14.0
        base_m = round(max(-24.0, min(22.0, erp_score)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "法国CAC40价格口径ERP(锚定欧元区核心无风险收益率，OAT-Bund利差与TTF由因果节点单次扣减)",
            "base_mispricing_pct": base_m,
            "metrics": {
                "fwd_pe": pe_fwd,
                "fair_pe_anchor": 14.0,
                "nominal_erp_pct": nom_erp,
                "ea_core_10y_pct": ea_core,
                "fr10y_pct": fr10y,
                "oat_bund_spread_bp": oat_bund_bp,
                "price_basis_is_total_return": False,
            },
            "structural_adjustments_zh": [
                f"法德OAT-Bund利差({oat_bund_bp:.0f}bp)与TTF气价由因果因子图单次传导，基准估值锚定欧元区核心利率防止重复计价"
            ],
            "cap_upside_drift_zero": False,
            "extra_tail_skew": 0.0,
        }

    # 5. Euro Stoxx 50: Anchored to ASML dossier + Core Eurozone ERP (TTF & OAT-Bund owned by causal nodes!)
    if code == "STOXX50E":
        de10y = value(sov.get("eu") or {}, "de10y_pct", 2.68)
        pe_fwd = value(iv, "fwd_pe", 14.5)
        asml_pe = value(dossiers.get("ASML") or {}, "fwd_pe", 21.55, label="ASML_fwd_pe")
        ea_core = value(sov.get("eu") or {}, "ea_aaa_10y_pct", de10y)
        nom_erp = round(100.0 / pe_fwd - ea_core, 2)
        asml_bonus = round(max(-2.5, min(3.0, math.log(27.0 / asml_pe) * 7.5)), 2)
        erp_score = (nom_erp - 4.7) * 4.0 + math.log(14.2 / pe_fwd) * 14.0
        base_m = round(max(-24.0, min(22.0, erp_score + 0.35 * asml_bonus)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "欧洲斯托克50价格口径ERP+权重锚ASML深研估值（能源与主权利差由因果节点单次扣减）",
            "base_mispricing_pct": base_m,
            "metrics": {
                "fwd_pe": pe_fwd,
                "fair_pe_anchor": 14.2,
                "asml_dossier_fwd_pe": asml_pe,
                "nominal_erp_pct": nom_erp,
                "ea_core_10y_pct": ea_core,
                "price_basis_is_total_return": False,
            },
            "structural_adjustments_zh": [
                f"第一重仓ASML深研前瞻PE {asml_pe:.1f}x（处5年<20%极低分位）提供估值缓冲 {0.35 * asml_bonus:+.2f}%"
            ],
            "cap_upside_drift_zero": False,
            "extra_tail_skew": 0.0,
        }

    # 6. UK FTSE 100: Defensive Cash-Flow Dividend Yield Anchor (3.7% vs UK10Y Gilt; TTF owned by causal node!)
    if code == "FTSE":
        uk10y = value(sov.get("eu") or {}, "uk10y_pct", 4.55)
        pe_fwd = value(iv, "fwd_pe", 12.1)
        dy = value(iv, "div_yield_pct", 3.75)
        nom_erp = round(100.0 / pe_fwd - uk10y, 2)
        dy_spread = round(dy - uk10y, 2)
        pe_score = math.log(11.8 / pe_fwd) * 20.0
        dy_score = (dy - 3.70) * 5.0 + (nom_erp - 3.8) * 3.0
        base_m = round(max(-22.0, min(22.0, 0.50 * pe_score + 0.50 * dy_score)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "英国富时100防御现金流股息率锚(3.7% vs UK10Y)+低波资源油气对冲",
            "base_mispricing_pct": base_m,
            "metrics": {
                "fwd_pe": pe_fwd,
                "fair_pe_anchor": 11.8,
                "div_yield_pct": dy,
                "fair_div_yield_anchor_pct": 3.70,
                "uk10y_gilt_pct": uk10y,
                "div_minus_gilt_pct": dy_spread,
                "price_basis_is_total_return": False,
            },
            "structural_adjustments_zh": [
                "壳牌/BP/矿业权重使富时100对欧洲能源冲击贝塔仅 -0.25（显著低于DAX -1.25）"
            ],
            "cap_upside_drift_zero": False,
            "extra_tail_skew": 0.0,
        }

    # 7. Taiwan TWII: Two-Sleeve 35% TSM Dossier + 65% Ex-TSMC + Explicit Strait Geo ERP Wedge + Crowding Penalty!
    if code == "TWII":
        tw10y = value(sov.get("tw") or {}, "tw10y_pct", 1.62)
        tsm_pe = value(dossiers.get("TSM") or {}, "fwd_pe", 16.55, label="TSM_fwd_pe")
        tsm_ey = round(100.0 / tsm_pe, 2)
        ex_tsm_pe = value(iv, "ex_tsmc_fwd_pe", 21.8)
        ex_tsm_ey = round(100.0 / ex_tsm_pe, 2)
        strait_geo_wedge_pct = 2.00  # Explicit +1.5% to +2.5% structural geopolitical ERP wedge
        fair_tw_ey = tw10y + 4.20 + strait_geo_wedge_pct  # ~7.82% total required earnings yield
        # TSM fair fwd PE after Strait geopolitical discount = ~17.5x (vs ~25x monopoly fair value ex-geo!)
        val_tsm = max(-18.0, min(18.0, math.log(17.5 / tsm_pe) * 26.0))
        val_ex = max(-22.0, min(18.0, (ex_tsm_ey - fair_tw_ey) * 3.8 + math.log(16.5 / ex_tsm_pe) * 14.0))
        sleeve_val = 0.35 * val_tsm + 0.65 * val_ex

        # Crowding / momentum-extension guard when YTD > +35% and Vol20 / Vol150 > 1.5x
        ytd = value(stats, "ytd_pct", 0.0)
        v20 = value(stats, "vol_20d_ann_pct", 25.0)
        v150 = value(stats, "vol_150d_ann_pct", 25.0)
        vol_ratio = v20 / max(1.0, v150)
        crowd_pen = 0.0
        notes = [
            f"两段拆解：35% TSM深研(PE {tsm_pe:.2f}x, 估值 {val_tsm:+.1f}%) + 65% 非台积电ODM(PE {ex_tsm_pe:.1f}x, 估值 {val_ex:+.1f}%)",
            f"显式计入台海结构性地缘ERP楔子 +{strait_geo_wedge_pct:.1f}%（要求总盈利收益率 {fair_tw_ey:.2f}%）",
        ]
        if ytd > 35.0 and vol_ratio > 1.5:
            crowd_pen = round(-min(7.5, 3.0 + (ytd - 35.0) * 0.20 + (vol_ratio - 1.5) * 3.0), 2)
            notes.append(
                f"动量拥挤惩罚：年内飙涨 {ytd:+.1f}% 且 Vol20/Vol150={vol_ratio:.2f}x > 1.5x，扣减 {crowd_pen:+.2f}%"
            )
        base_m = round(max(-26.0, min(22.0, sleeve_val + crowd_pen)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "台湾加权两段模型(35% TSM深研 + 65% 非台积电ODM)+显式台海地缘ERP楔子+动量拥挤惩罚",
            "base_mispricing_pct": base_m,
            "metrics": {
                "tsm_weight": 0.35,
                "ex_tsmc_weight": 0.65,
                "tsm_dossier_fwd_pe": tsm_pe,
                "tsm_ey_pct": tsm_ey,
                "ex_tsmc_fwd_pe": ex_tsm_pe,
                "tw10y_pct": tw10y,
                "strait_geopolitical_erp_wedge_pct": strait_geo_wedge_pct,
                "vol20_to_vol150_ratio": round(vol_ratio, 2),
                "crowding_extension_penalty_pct": crowd_pen,
                "tsm_adr_premium": iv.get("tsm_adr_premium"),
            },
            "structural_adjustments_zh": notes,
            "cap_upside_drift_zero": False,
            "extra_tail_skew": -0.14 if crowd_pen < 0 else -0.08,
        }

    # 8. South Korea KOSPI: 70% PB-ROE ("Korea Discount") + 30% 5y Shiller-Normalized EY (NEVER Raw Trough PE!)
    if code == "KS11":
        kr10y = value(sov.get("kr") or {}, "kr10y_pct", 3.18)
        pb = value(iv, "pb", 1.02)
        shiller_pe = value(iv, "shiller_5y_pe", 11.4)
        payout = value(iv, "valueup_payout_pct", 33.5)
        fair_pb = 1.15 if payout > 35.0 else 1.05
        shiller_ey = round(100.0 / shiller_pe, 2)
        real_erp = round(shiller_ey - kr10y, 2)
        pb_score = math.log(fair_pb / pb) * 28.0
        shiller_score = (real_erp - 5.8) * 3.8
        base_m = round(max(-24.0, min(24.0, 0.70 * pb_score + 0.30 * shiller_score)), 2)
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "韩国KOSPI 70%周期PB-ROE(公平PB 1.05x)+30%五年席勒归一化盈利收益率(禁用静态存储谷底PE)",
            "base_mispricing_pct": base_m,
            "metrics": {
                "pb": pb,
                "fair_pb_anchor": fair_pb,
                "pb_weight": 0.70,
                "shiller_5y_ey_weight": 0.30,
                "shiller_5y_pe": shiller_pe,
                "shiller_5y_ey_pct": shiller_ey,
                "kr10y_ktb_pct": kr10y,
                "shiller_real_erp_pct": real_erp,
                "fair_real_erp_pct": 5.8,
                "uses_raw_trailing_pe": False,
            },
            "structural_adjustments_zh": [
                "防周期陷阱铁律：严禁使用原始静态PE估值存储芯片周期市场；锁定70% PB-ROE + 30% 5年席勒归一化EY"
            ],
            "cap_upside_drift_zero": False,
            "extra_tail_skew": -0.10 if value(stats, "ret_20d_pct", 0.0) < -10.0 else 0.0,
        }

    # 9. India Nifty 50: NSE PE/PB/G-Sec ERP + Nonlinear PE>22x Brake (Brent>$85 owned exclusively by causal node!)
    if code == "NSEI":
        brent_usd = value(macro, "brent_usd", 80.0)
        in10y = value(sov.get("in") or {}, "in10y_gsec_pct", 6.82)
        pe = value(iv, "pe", 22.8)
        pb = value(iv, "pb", 3.52)
        dy = value(iv, "div_yield_pct", 1.24)
        ey = round(100.0 / pe, 2)
        ey_gsec_spread = round(ey - in10y, 2)  # Fair spread = -1.7% (EY 5.1% vs G-Sec 6.8%)
        pe_score = math.log(19.5 / pe) * 26.0
        pb_score = math.log(3.10 / pb) * 18.0
        erp_score = (ey_gsec_spread - (-1.70)) * 3.8
        raw_val = 0.45 * pe_score + 0.30 * pb_score + 0.25 * erp_score
        # Single-location ownership: 1.5x nonlinear valuation brake lives HERE ONLY (`IN_VALUATION_MEAN_REVERSION`
        # has unit_val_pct=0 so it adds drift/vol/skew without double-counting valuation!).
        brake_mult = 1.5 if (pe > 22.0 and raw_val < 0.0) else 1.0
        val_after_brake = raw_val * brake_mult
        cap_zero = pe > 24.0
        extra_skew = -0.15 if pe > 24.0 else 0.0
        base_m = round(max(-26.0, min(22.0, val_after_brake)), 2)
        notes = [f"Nifty PE {pe:.1f}x / PB {pb:.2f}x（公平锚 19.5x / 3.10x，EY-GSec利差 {ey_gsec_spread:+.2f}%）"]
        if brake_mult > 1.0:
            notes.append("PE > 22.0x 触发 1.5倍非线性高估值刹车（单点归口，因果节点仅司漂移与偏度）")
        notes.append("布伦特 > $85 进口油账单拖累由因果节点 IN_BRENT_OIL_IMPORT_BILL 单次扣减")
        return {
            "input_basis": input_basis,
            "estimate_type": "scenario",
            "val_method_zh": "印度Nifty50 NSE官方PE/PB与10Y G-Sec利差+PE>22x非线性刹车（油价账单由因果节点单次扣减）",
            "base_mispricing_pct": base_m,
            "metrics": {
                "pe": pe,
                "fair_pe_anchor": 19.5,
                "pb": pb,
                "fair_pb_anchor": 3.10,
                "div_yield_pct": dy,
                "earnings_yield_pct": ey,
                "in10y_gsec_pct": in10y,
                "ey_minus_gsec_pct": ey_gsec_spread,
                "nonlinear_brake_multiplier": brake_mult,
                "brent_oil_usd": brent_usd,
                "india_vix": iv.get("india_vix"),
            },
            "structural_adjustments_zh": notes,
            "cap_upside_drift_zero": cap_zero,
            "extra_tail_skew": extra_skew,
        }

    # 10. Saudi Arabia TASI (synthetic fallback): Bank-heavy + Aramco Dividend Yield vs US10Y+0.9%
    us10y = value(macro, "us10y_pct", 4.5)
    sa_sov_sp = value(sov.get("sa") or {}, "sa_sov_spread_pct", 0.90)
    pe_fwd = value(iv, "fwd_pe", 15.8)
    dy = value(iv, "div_yield_pct", 3.65)
    sa_req_rate = us10y + sa_sov_sp
    dy_gap = round(dy - 3.80, 2)
    erp_sa = round(100.0 / pe_fwd - sa_req_rate, 2)
    base_m = round(max(-22.0, min(22.0, math.log(15.5 / pe_fwd) * 20.0 + dy_gap * 4.5 + (erp_sa - 1.2) * 2.5)), 2)
    return {
        "input_basis": input_basis,
        "estimate_type": "scenario",
        "val_method_zh": "沙特TASI银行+阿美股息率锚(3.8% vs US10Y+0.9%主权利差)+油价双机制",
        "base_mispricing_pct": base_m,
        "metrics": {
            "fwd_pe": pe_fwd,
            "fair_pe_anchor": 15.5,
            "div_yield_pct": dy,
            "fair_div_yield_anchor_pct": 3.80,
            "sa_implied_sovereign_yield_pct": round(sa_req_rate, 2),
            "erp_vs_usd_peg_pct": erp_sa,
        },
        "structural_adjustments_zh": [
            f"SAR 3.75硬盯住美元导致无风险基准锚定 US10Y+0.9% = {sa_req_rate:.2f}%"
        ],
        "cap_upside_drift_zero": False,
        "extra_tail_skew": 0.0,
    }


def _lookthrough_daily_variance(
    spec: dict[str, Any], core_series: dict[str, Any], *, max_days: int = 120,
) -> tuple[float | None, list[str]]:
    """Estimate fund-currency basket variance over sessions with every sleeve observed."""
    benchmarks = {
        "US": ("idx_SPX", "USD"), "CN": ("idx_sh000300", "CNY"), "HK": ("idx_hkHSI", "HKD"),
        "JP": ("idx_TOPIX", "JPY"), "JP_N225": ("idx_N225", "JPY"),
        "DE": ("idx_GDAXI", "EUR"), "FR": ("idx_FCHI", "EUR"), "UK": ("idx_FTSE", "GBP"),
        "TW": ("idx_TWII", "TWD"), "KR": ("idx_KS11", "KRW"), "IN": ("idx_NSEI", "INR"),
        "SA": ("idx_TASI", "SAR"),
    }
    usd_pairs = {
        "CNY": ("fx_USDCNY", True), "HKD": ("fx_USDHKD", True), "JPY": ("fx_USDJPY", True),
        "EUR": ("fx_EURUSD", False), "GBP": ("fx_GBPUSD", False), "TWD": ("fx_USDTWD", True),
        "KRW": ("fx_USDKRW", True), "INR": ("fx_USDINR", True), "SAR": ("fx_USDSAR", True),
    }
    price_cache: dict[str, dict[str, float]] = {}

    def prices(key: str) -> dict[str, float]:
        if key not in price_cache:
            price_cache[key] = {
                str(bar[0])[:10]: float(bar[4])
                for bar in (core_series.get(key) or {}).get("bars") or []
                if isinstance(bar, (list, tuple)) and len(bar) >= 5
                and positive(bar[4])
            }
        return price_cache[key]

    def usd_value(currency: str, day: str) -> float | None:
        if currency == "USD":
            return 1.0
        pair, inverse = usd_pairs[currency]
        rates = prices(pair)
        fx_days = sorted(rates)
        i = bisect.bisect_left(fx_days, day) - 1
        if i < 0 or (date.fromisoformat(day) - date.fromisoformat(fx_days[i])).days > 4:
            return None
        rate = rates[fx_days[i]]
        return 1.0 / rate if inverse else rate

    fund_currency = spec["currency"]
    sleeves = {}
    missing = []
    for sleeve, weight in spec["country_weights"].items():
        key = "JP_N225" if sleeve == "JP" and spec["primary_index"] == "N225" else sleeve
        if weight <= 0:
            continue
        if key not in benchmarks:
            missing.append(sleeve)
            continue
        benchmark, currency = benchmarks[key]
        converted = {}
        for day, price in sorted(prices(benchmark).items())[-max_days:]:
            if currency == fund_currency:
                converted[day] = price
                continue
            source_fx, target_fx = usd_value(currency, day), usd_value(fund_currency, day)
            if source_fx is not None and target_fx is not None:
                converted[day] = price * source_fx / target_fx
        if len(converted) < 21:
            missing.append(sleeve)
        else:
            sleeves[sleeve] = (weight, converted)
    if missing or not sleeves:
        return None, missing

    days = sorted(set.intersection(*(set(values) for _, values in sleeves.values())))
    if len(days) < 21:
        return None, list(sleeves)
    returns = [
        sum(weight * math.log(values[day] / values[previous]) for weight, values in sleeves.values())
        for previous, day in zip(days, days[1:])
    ]
    mean = sum(returns) / len(returns)
    return sum((value - mean) ** 2 for value in returns) / (len(returns) - 1), []


def _compute_sync_inav_and_tar(
    spec: dict[str, Any],
    etf_bars: Sequence[Sequence[Any]],
    core_series: dict[str, Any],
    nav_meta: dict[str, Any],
    calendar_overrides: list[dict] | None = None,
    *,
    expected_session: str | None = None,
) -> dict[str, Any]:
    """Compare dated official observations and estimate an independent, non-executable proxy scenario."""
    code = spec["code"]
    evidence = {
        "close_receipts": nav_meta.get("price_receipts", []),
        "close_date": nav_meta.get("close_date"),
        "close_received_at": nav_meta.get("close_received_at"),
        "nav_receipts": nav_meta.get("nav_receipts", []),
        "nav_anchor_source": nav_meta.get("nav_anchor_source", "unavailable"),
        "latest_official_reference": nav_meta.get("latest_official_reference"),
        "indicative_iopv": nav_meta.get("indicative_iopv"),
    }
    same_day = bool(nav_meta.get("close_date") and nav_meta["close_date"] == nav_meta.get("nav_date"))
    day_is_current = expected_session is None or nav_meta.get("close_date") == expected_session
    verified_comparison = same_day and day_is_current and evidence["close_receipts"] and evidence["nav_receipts"]
    is_onshore = spec["channel"] == "境内QDII"
    if not is_onshore:
        nav, close = nav_meta.get("nav_live"), nav_meta.get("close")
        available = verified_comparison and positive(nav) and positive(close)
        deviation = round(100 * (close / nav - 1), 4) if available else None
        return {
            **evidence,
            "code": code, "method": "offshore_market_nav_direct" if available else "nav_unavailable",
            "proxy_quality": "high_confidence" if available else "unavailable",
            "nav_pending": not available, "nav_anchor_date": nav_meta.get("nav_date"),
            "live_premium_pct": deviation, "sync_premium_pct": None,
            "same_day_official_nav": nav if available else None, "fair_inav": None, "tar_signal": None,
        }

    close_live = nav_meta.get("close")
    if close_live is None and etf_bars:
        close_live = safe_float(etf_bars[-1][4])
    nav_live = nav_meta.get("nav_live") if verified_comparison else None
    dev_live = (100 * (close_live / nav_live - 1)) if positive(nav_live) and positive(close_live) else None
    nav_anchor = nav_meta.get("nav_fallback")
    nav_date = nav_meta.get("nav_date")

    proxy_kid = str(spec.get("proxy_index_kline") or "")
    fx_mode = str(spec.get("proxy_fx_mode") or "usd_cny")
    lag_k = int(spec.get("async_lag_sessions") or 0)

    def _to_map(bs: Sequence[Sequence[Any]]) -> dict[str, float]:
        return {
            str(b[0])[:10]: float(b[4])
            for b in bs
            if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
        }

    etf_map = _to_map(etf_bars)
    etf_dates = sorted(etf_map.keys())
    last_dt = nav_meta.get("close_date") if close_live == nav_meta.get("close") else etf_dates[-1] if etf_dates else None

    # C3 Guard: Saudi 520830 without live TASI / 02830.HK benchmark -> NEVER fabricate oil Fair-iNAV!
    if code == "520830" and dev_live is None and ("idx_TASI" not in core_series and "etf_02830" not in core_series):
        return {
            **evidence,
            "code": code,
            "method": "static_nav_stale_pending",
            "proxy_quality": "unavailable",
            "nav_pending": True,
            "async_lag_sessions": lag_k,
            "nav_anchor_date": nav_date,
            "nav_anchor": nav_anchor,
            "fair_inav": None,
            "live_premium_pct": None,
            "sync_premium_pct": None,
            "proxy_coverage": 0.0,
            "proxy_missing_legs": ["idx_TASI:benchmark"],
            "proxy_endpoint_coverage": {endpoint: {"coverage": 0.0, "missing_legs": ["idx_TASI:benchmark"]}
                                        for endpoint in ("fund_close", "nav_anchor")},
            "proxy_r2": None,
            "tar_signal": None,
        }

    usdcny_map = _to_map((core_series.get("fx_USDCNY") or {}).get("bars") or [])
    eurusd_map = _to_map((core_series.get("fx_EURUSD") or {}).get("bars") or [])
    usdjpy_map = _to_map((core_series.get("fx_USDJPY") or {}).get("bars") or [])
    usdhkd_map = _to_map((core_series.get("fx_USDHKD") or {}).get("bars") or [])
    local_fx_keys = {
        "krw_cny": "fx_USDKRW", "twd_cny": "fx_USDTWD", "inr_cny": "fx_USDINR",
        "cn_kr_blend": "fx_USDKRW",
    }
    local_fx_maps = {mode: _to_map((core_series.get(key) or {}).get("bars") or [])
                     for mode, key in local_fx_keys.items()}
    local_fx_dates = {mode: sorted(points) for mode, points in local_fx_maps.items()}
    usdhkd_dates = sorted(usdhkd_map)
    star_map = _to_map((core_series.get("idx_sh000688") or {}).get("bars") or [])

    usdcny_dates = sorted(usdcny_map.keys())
    eurusd_dates = sorted(eurusd_map.keys())
    usdjpy_dates = sorted(usdjpy_map.keys())
    cross_fx = {
        "hk_cny": ("fx_USDHKD", usdhkd_map, usdhkd_dates),
        "eur_cny": ("fx_EURUSD", eurusd_map, eurusd_dates),
        "jpy_cny": ("fx_USDJPY", usdjpy_map, usdjpy_dates),
        **{k: (key, local_fx_maps[k], local_fx_dates[k]) for k, key in local_fx_keys.items()},
    }
    dated_fx = {mode: sorted(set(usdcny_dates) & set(days)) for mode, (_, _, days) in cross_fx.items()}
    dated_fx["usd_cny"] = usdcny_dates

    def _intraday_points(key, day, market=None):
        cutoff = dated_stamp(day + "T15:00:00+08:00")
        points = {}
        for item in (core_series.get(key) or {}).get("intraday_observations") or []:
            at, received = dated_stamp(item.get("observed_at")), dated_stamp(item.get("received_at"))
            if not (at and received and at.astimezone(cutoff.tzinfo).date() == cutoff.date()
                    and at <= received <= cutoff and positive(item.get("value"))):
                continue
            if market:
                observed_day, phase, issue = snapshot_quote_timing(
                    {"as_of": at.isoformat(), "quote_date": day, "quote_status": "盘中", "value": item["value"]},
                    market, cutoff.isoformat(), calendar_overrides,
                )
                if issue or observed_day != day or phase != "盘中":
                    continue
            points.setdefault(at, set()).add(item["value"])
        return sorted(((at, next(iter(values))) for at, values in points.items() if len(values) == 1), reverse=True)

    def _cash_index(symbol, values, day, *, nav_anchor=False):
        market = SATELLITE_CASH_MARKETS.get(symbol)
        if not market:
            return None
        declared_day = date.fromisoformat(day)
        clock = day if nav_anchor else day + "T15:00:00+08:00"
        if (market == "hk-stock" and not nav_anchor and not closing_quote_available(day, market, clock, calendar_overrides)
                and (intraday := _intraday_points(symbol, day, market))):
            return intraday[0][1]
        for delta in range(8):
            candidate = (declared_day - timedelta(days=delta)).isoformat()
            if closing_quote_available(candidate, market, clock, calendar_overrides):
                return values.get(candidate)
        return None

    fx_evidence = {}

    def _fx_to_cny(dt: str, *, mode: str | None = None) -> float | None:
        m = mode or fx_mode
        if m == "cny":
            return 1.0
        if m not in dated_fx:
            return None
        second_key, second_map, _ = cross_fx.get(m, (None, {}, []))
        close = dated_stamp(dt + "T15:00:00+08:00")
        oldest = close - timedelta(minutes=30)
        usd = [point for point in _intraday_points("fx_USDCNY", dt) if point[0] >= oldest]
        partner = [point for point in _intraday_points(second_key, dt) if point[0] >= oldest] if second_key else []
        pairs = [(max(a, b), a, b, uc, cross) for a, uc in usd for b, cross in partner if abs(a - b) <= timedelta(minutes=5)]
        if not second_key and usd:
            at, uc = usd[0]
            fx_evidence[dt, m] = {"basis": "matched_near_close", "source_class": "unverified_intraday_scenario",
                                  "observed_at": {"fx_USDCNY": at.isoformat()}}
            return uc
        if pairs:
            _, first_at, second_at, uc, cross = max(pairs)
            fx_evidence[dt, m] = {"basis": "matched_near_close", "source_class": "unverified_intraday_scenario",
                                  "observed_at": {"fx_USDCNY": first_at.isoformat(), second_key: second_at.isoformat()}}
            return uc * cross if m == "eur_cny" else uc / cross

        # If a synchronized pair is unavailable, both legs must share one completed calendar date.
        common = dated_fx[m]
        pos = bisect.bisect_left(common, dt) - 1
        if pos < 0 or (date.fromisoformat(dt) - date.fromisoformat(day := common[pos])).days > 4:
            return None
        fx_evidence[dt, m] = {"basis": "matched_prior_daily", "day": day,
                              "series": ["fx_USDCNY", second_key] if second_key else ["fx_USDCNY"]}
        uc = usdcny_map[day]
        if not second_key:
            return uc
        return uc * second_map[day] if m == "eur_cny" else uc / second_map[day]

    # Build either single-index synchronous proxy OR weighted multi-sleeve composite proxy
    sleeve_maps: list[tuple[str, float, str, dict[str, float], str]] = []
    unmapped = []
    if fx_mode == "multi_sleeve":
        sleeve_defs: dict[str, tuple[str, str]] = {
            "JP": ("idx_TOPIX", "jpy_cny"), "TW": ("idx_TWII", "twd_cny"),
            "CN": ("idx_sh000300", "cny"), "HK": ("idx_hkHSI", "hk_cny"),
            "KR": ("idx_KS11", "krw_cny"), "IN": ("idx_NSEI", "inr_cny"),
            "DE": ("idx_GDAXI", "eur_cny"), "FR": ("idx_FCHI", "eur_cny"),
        }
        for ctry, w in (spec.get("country_weights") or {}).items():
            if w <= 0:
                continue
            if ctry in sleeve_defs:
                skid, sfx = sleeve_defs[ctry]
                smap = _to_map((core_series.get(skid) or {}).get("bars") or [])
                sleeve_maps.append((ctry, float(w), skid, smap, sfx))
            else:
                unmapped.append(f"{ctry}:benchmark")
        idx_map: dict[str, float] = {}
    else:
        idx_map = _to_map((core_series.get(proxy_kid) or {}).get("bars") or [])

    def _sync_proxy_snapshot(dt: str, *, nav_anchor=False):
        if fx_mode == "multi_sleeve":
            # Weighted geometric composite index (strictly scale-invariant across different index levels!)
            log_sum = 0.0
            available = {}
            missing = list(unmapped)
            for sleeve, w, symbol, smap, sfx in sleeve_maps:
                iv = _cash_index(symbol, smap, dt, nav_anchor=nav_anchor)
                if iv is None or iv <= 0:
                    missing.append(f"{sleeve}:benchmark")
                    continue
                fx = _fx_to_cny(dt, mode=sfx)
                if fx is None or fx <= 0:
                    missing.append(f"{sleeve}:fx")
                    continue
                log_sum += w * math.log(iv * fx)
                available[sleeve] = w
            w_tot = sum(available.values())
            return (math.exp(log_sum / w_tot) if w_tot >= 0.70 else None, available, missing)

        iv = _cash_index(proxy_kid, idx_map, dt, nav_anchor=nav_anchor)
        fx = _fx_to_cny(dt)
        missing = []
        if iv is None:
            missing.append(f"{proxy_kid}:benchmark")
        if fx is None:
            missing.append(f"{local_fx_keys.get(fx_mode, fx_mode)}:fx")
        if fx_mode == "cn_kr_blend":
            sv = _cash_index("idx_sh000688", star_map, dt, nav_anchor=nav_anchor)
            if sv is None:
                missing.append("idx_sh000688:benchmark")
            available = {}
            if sv is not None:
                available["CN"] = 0.5
            if iv is not None and fx is not None:
                available["KR"] = 0.5
            if not missing:
                # 50% China semi (CNY) + 50% Korea semi (translated via FX leg!)
                return math.sqrt(sv) * math.sqrt(iv * fx), available, []
            return None, available, missing
        return (None, {}, missing) if missing else (iv * fx, {proxy_kid: 1.0}, [])

    p_now, closing_legs, missing_now = (
        _sync_proxy_snapshot(last_dt) if last_dt else (None, {}, ["fund:close"])
    )
    p_nav, anchor_legs, missing_anchor = (
        _sync_proxy_snapshot(nav_date, nav_anchor=True) if nav_date else (None, {}, ["fund:nav_anchor"])
    )
    proxy_coverage = sum(closing_legs[leg] for leg in closing_legs.keys() & anchor_legs.keys())

    # Empirical 5d return R^2 check across trailing 60 bars (prevents low-confidence proxy TAR/discount!)
    proxy_r2: float | None = None
    tail_dates = etf_dates[-60:] if len(etf_dates) >= 20 else []
    aligned_pairs: list[tuple[float, float]] = []
    for dt in tail_dates:
        pv, _, missing = _sync_proxy_snapshot(dt)
        if pv is not None and pv > 0 and missing == missing_now:
            aligned_pairs.append((etf_map[dt], pv))
    if len(aligned_pairs) >= 15:
        r_e = [math.log(aligned_pairs[i][0] / aligned_pairs[i - 5][0]) for i in range(5, len(aligned_pairs))]
        r_p = [math.log(aligned_pairs[i][1] / aligned_pairs[i - 5][1]) for i in range(5, len(aligned_pairs))]
        me = sum(r_e) / len(r_e)
        mp_v = sum(r_p) / len(r_p)
        num = sum((a - me) * (b - mp_v) for a, b in zip(r_e, r_p))
        de = math.sqrt(sum((a - me) ** 2 for a in r_e))
        dp = math.sqrt(sum((b - mp_v) ** 2 for b in r_p))
        if de > 1e-12 and dp > 1e-12:
            corr = num / (de * dp)
            proxy_r2 = round(max(0.0, corr * corr) if corr > 0 else 0.0, 3)

    reference = evidence["latest_official_reference"] or {}
    has_official_anchor = (evidence["nav_anchor_source"] == "official_prior_nav_reference" and reference.get("sources")
                           and (reference.get("day"), reference.get("value"), reference.get("currency")) == (nav_date, nav_anchor, "CNY"))
    scenario_inav, scenario_pct = None, None
    method = "live_same_day_nav" if dev_live is not None else "nav_unavailable"
    if (dev_live is None and has_official_anchor and not missing_now and not missing_anchor
            and proxy_coverage >= 0.999 and positive(p_nav) and positive(p_now)
            and positive(nav_anchor) and positive(close_live) and nav_date and last_dt
            and (expected_session is None or last_dt == expected_session)
            and 0 < (date.fromisoformat(last_dt) - date.fromisoformat(nav_date)).days <= 7):
        scenario_inav = nav_anchor * (p_now / p_nav)
        scenario_pct = round((close_live / scenario_inav - 1.0) * 100.0, 2)
        method = "official_prior_nav_proxy_scenario"

    return {
        **evidence,
        "code": code,
        "method": method,
        "scenario_premium_pct": scenario_pct,
        "scenario_inav": round(scenario_inav, 4) if scenario_inav is not None else None,
        "proxy_quality": "live_same_day_nav" if dev_live is not None else "scenario" if scenario_inav is not None else "unavailable",
        "nav_pending": dev_live is None,
        "proxy_coverage": round(proxy_coverage, 3),
        "proxy_endpoint_coverage": {
            "fund_close": {"coverage": round(sum(closing_legs.values()), 3), "missing_legs": missing_now},
            "nav_anchor": {"coverage": round(sum(anchor_legs.values()), 3), "missing_legs": missing_anchor},
        },
        "proxy_fx_evidence": {label: {mode: details for (session, mode), details in fx_evidence.items() if session == day}
                              for label, day in (("fund_close", last_dt), ("nav_anchor", nav_date))},
        "proxy_missing_legs": sorted(set(missing_now) | set(missing_anchor)),
        "proxy_r2": proxy_r2,
        "async_lag_sessions": lag_k,
        "nav_anchor_date": nav_date,
        "nav_anchor": nav_anchor,
        "clock_basis": "北京时间15:00与底层当地收盘分开。仅采用该时点前已完成的底层交易日或已收到的港股盘中报价，外汇缺同期报价时回看四天内的前序收盘。",
        "same_day_official_nav": nav_live,
        "fair_inav": None,
        "live_premium_pct": round(dev_live, 2) if dev_live is not None else None,
        "sync_premium_pct": None,
        "tar_signal": None,
    }


def _blend_etf_cone_with_lookthrough(
    direct_cone: dict[str, Any] | None,
    *,
    horizon: int,
    lt_daily_var: float | None,
    iopv_vol_pct: float,
    drift_pct: float,
    vol_mult: float,
    tail_skew: float,
    as_of_date: str,
    cap_upside_drift_zero: bool = False,
) -> dict[str, Any] | None:
    """Blend the direct and look-through cones when the latter has tracked inputs."""
    if lt_daily_var is None:
        direct = _apply_factor_to_cone(
            direct_cone, horizon=horizon, drift_pct=drift_pct, vol_mult=vol_mult,
            tail_skew=tail_skew, cap_upside_drift_zero=cap_upside_drift_zero,
        )
        if direct:
            direct["blend_weights"] = {"direct_etf_cone": 1.0, "lookthrough_cov_cone": 0.0}
        return direct

    lt_h_sigma_pct = math.sqrt(max(1e-8, horizon * lt_daily_var)) * 100.0
    lt_total_sigma_pct = math.sqrt(lt_h_sigma_pct * lt_h_sigma_pct + iopv_vol_pct * iopv_vol_pct)

    # Unit-variance Student-t(df=6) look-through cone
    lt_q_raw = {
        f"p{int(q * 100):02d}": risk_cones._T6_UNIT_QUANTILES[q] * lt_total_sigma_pct
        for q in risk_cones.QUANTILE_LEVELS
    }
    lt_q, lt_cvar = _ensure_sorted_quantiles(lt_q_raw, risk_cones._T6_UNIT_CVAR05 * lt_total_sigma_pct)

    if direct_cone is None or not isinstance(direct_cone.get("cone_return_pct"), dict):
        synth = {
            "as_of_date": as_of_date,
            "bars_used": 0,
            "horizon_sessions": horizon,
            "uses_exog_rv": False,
            "forecast_ann_vol_pct": round(lt_total_sigma_pct * math.sqrt(252.0 / horizon), 2),
            "cone_return_pct": lt_q,
            "cvar_05_pct": lt_cvar,
            "evaluation": {},
        }
        res = _apply_factor_to_cone(
            synth,
            horizon=horizon,
            drift_pct=drift_pct,
            vol_mult=vol_mult,
            tail_skew=tail_skew,
            cap_upside_drift_zero=cap_upside_drift_zero,
        )
        if res:
            res["blend_weights"] = {"direct_etf_cone": 0.0, "lookthrough_cov_cone": 1.0}
        return res

    d_cr = direct_cone["cone_return_pct"]
    d_cvar = float(direct_cone.get("cvar_05_pct") or d_cr["p05"])
    blended_q_raw = {
        k: 0.60 * float(d_cr[k]) + 0.40 * float(lt_q[k])
        for k in ("p05", "p10", "p25", "p50", "p75", "p90", "p95")
    }
    blended_q, blended_cvar = _ensure_sorted_quantiles(
        blended_q_raw, 0.60 * d_cvar + 0.40 * lt_cvar
    )
    blended_ann_vol = round(
        0.60 * float(direct_cone.get("forecast_ann_vol_pct") or 0.0)
        + 0.40 * (lt_total_sigma_pct * math.sqrt(252.0 / horizon)),
        2,
    )
    merged_base = {
        **direct_cone,
        "forecast_ann_vol_pct": blended_ann_vol,
        "cone_return_pct": blended_q,
        "cvar_05_pct": blended_cvar,
    }
    res = _apply_factor_to_cone(
        merged_base,
        horizon=horizon,
        drift_pct=drift_pct,
        vol_mult=vol_mult,
        tail_skew=tail_skew,
        cap_upside_drift_zero=cap_upside_drift_zero,
    )
    if res:
        res["blend_weights"] = {"direct_etf_cone": 0.60, "lookthrough_cov_cone": 0.40}
        res["lookthrough_ann_vol_pct"] = round(lt_total_sigma_pct * math.sqrt(252.0 / horizon), 2)
    return res


def _apply_regime_overrides_to_fundamentals(
    fundamentals: dict[str, Any],
    regime_overrides: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return a clean nested copy of `fundamentals` with `regime_overrides` applied consistently (H3)."""
    if not regime_overrides:
        return fundamentals
    ov = dict(regime_overrides)
    out = dict(fundamentals)
    macro = dict(fundamentals.get("macro") or {})
    sov = {k: dict(v) for k, v in (fundamentals.get("sovereigns") or {}).items()}
    ivals = {k: dict(v) for k, v in (fundamentals.get("index_valuations") or {}).items()}

    for k in ("ttf_gas_eur", "brent_usd", "us10y_pct", "effr_pct", "sofr_pct", "vix_close", "usd_jpy", "eur_usd", "gbp_usd", "usd_cny"):
        if k in ov:
            macro[k] = ov[k]
    if "jp10y_pct" in ov:
        sov.setdefault("jp", {})["jp10y_pct"] = ov["jp10y_pct"]
    if "jp10y_20d_chg_bp" in ov:
        sov.setdefault("jp", {})["jp10y_20d_chg_bp"] = ov["jp10y_20d_chg_bp"]
    if "de10y_pct" in ov:
        sov.setdefault("eu", {})["de10y_pct"] = ov["de10y_pct"]
    if "fr10y_pct" in ov:
        sov.setdefault("eu", {})["fr10y_pct"] = ov["fr10y_pct"]
    if "oat_bund_spread_bp" in ov:
        sov.setdefault("eu", {})["oat_bund_spread_bp"] = ov["oat_bund_spread_bp"]
    elif "de10y_pct" in ov or "fr10y_pct" in ov:
        de_v = safe_float(sov.get("eu", {}).get("de10y_pct"))
        fr_v = safe_float(sov.get("eu", {}).get("fr10y_pct"))
        if de_v is not None and fr_v is not None:
            sov["eu"]["oat_bund_spread_bp"] = round((fr_v - de_v) * 100.0, 1)
    if "nifty_pe" in ov:
        ivals.setdefault("NSEI", {})["pe"] = ov["nifty_pe"]

    out["macro"] = macro
    out["sovereigns"] = sov
    out["index_valuations"] = ivals
    return out


def compute_multiplicative_cny_fx_return(
    country_weights: dict[str, float],
    usd_cny_return_pct: float | None,
    local_fx_vs_usd_returns_pct: dict[str, float | None] | None = None,
    *,
    fund_currency: str = "CNY",
    exclude_sleeves: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Exact multiplicative cross-currency FX translation accounting via `fx_accounting`.

    Delegates quote conventions & cross-rate math directly to
    `fx_accounting.FX_QUOTE_CONVENTION` and `fx_accounting.cross_fx_return_to_cny`,
    guaranteeing exact Pure-USD Shock Invariance (`< 1e-12`).
    """
    fx_map = local_fx_vs_usd_returns_pct or {}
    r_usdcny = (float(usd_cny_return_pct) / 100.0) if (usd_cny_return_pct is not None and math.isfinite(usd_cny_return_pct)) else None
    sleeve_returns: dict[str, float | None] = {}
    missing_legs: list[str] = []
    weighted_gross = 0.0
    active_w = 0.0

    for sleeve, raw_w in country_weights.items():
        w = float(raw_w or 0.0)
        if w <= 0.0 or sleeve in exclude_sleeves:
            continue
        is_usd_proxy = sleeve not in _SLEEVE_CURRENCY
        ccy = _SLEEVE_CURRENCY.get(sleeve, "USD")
        conv = fx_accounting.FX_QUOTE_CONVENTION[ccy]
        m_ret: float | None = None

        if fund_currency == "CNY":
            if conv == "BASE_CNY":
                m_ret = 0.0
            elif r_usdcny is None or (1.0 + r_usdcny) <= 0.0:
                missing_legs.append(f"{sleeve}:USDCNY")
            elif conv == "USD":
                m_ret = fx_accounting.cross_fx_return_to_cny(r_usdcny, 0.0)
                if is_usd_proxy:
                    missing_legs.append(f"{sleeve}:local_fx_proxy_usd")
            elif conv == "USD_PER_CCY":
                r_loc = fx_map.get(ccy)
                if r_loc is not None and math.isfinite(r_loc) and (1.0 + r_loc / 100.0) > 0.0:
                    m_ret = fx_accounting.cross_fx_return_to_cny(r_usdcny, ccy_usd_ret=r_loc / 100.0)
                else:
                    missing_legs.append(f"{sleeve}:{ccy}USD")
            elif conv == "CCY_PER_USD":
                # SAR hard-pegged to USD (3.75) -> default r_USDSAR = 0.0 -> exact USD/CNY return
                r_loc = fx_map.get("SAR", 0.0) if ccy == "SAR" else fx_map.get(ccy)
                if r_loc is not None and math.isfinite(r_loc) and (1.0 + r_loc / 100.0) > 0.0:
                    m_ret = fx_accounting.cross_fx_return_to_cny(r_usdcny, usd_ccy_ret=r_loc / 100.0)
                else:
                    missing_legs.append(f"{sleeve}:USD{ccy}")
        else:
            # USD fund currency (equivalent to cross_fx_return_to_cny with usd_cny_ret=0.0)
            if conv == "USD":
                m_ret = 0.0
            elif conv == "BASE_CNY":
                if r_usdcny is not None and (1.0 + r_usdcny) > 0.0:
                    m_ret = fx_accounting.cross_fx_return_to_cny(0.0, usd_ccy_ret=r_usdcny)
                else:
                    missing_legs.append(f"{sleeve}:USDCNY")
            elif conv == "USD_PER_CCY":
                r_loc = fx_map.get(ccy)
                if r_loc is not None and math.isfinite(r_loc) and (1.0 + r_loc / 100.0) > 0.0:
                    m_ret = fx_accounting.cross_fx_return_to_cny(0.0, ccy_usd_ret=r_loc / 100.0)
                else:
                    missing_legs.append(f"{sleeve}:{ccy}USD")
            elif conv == "CCY_PER_USD":
                r_loc = fx_map.get("SAR", 0.0) if ccy == "SAR" else fx_map.get(ccy)
                if r_loc is not None and math.isfinite(r_loc) and (1.0 + r_loc / 100.0) > 0.0:
                    m_ret = fx_accounting.cross_fx_return_to_cny(0.0, usd_ccy_ret=r_loc / 100.0)
                else:
                    missing_legs.append(f"{sleeve}:USD{ccy}")

        sleeve_returns[sleeve] = round(m_ret * 100.0, 6) if m_ret is not None else None
        if m_ret is not None:
            weighted_gross += w * (1.0 + m_ret)
            active_w += w

    net_fx_ret_pct = ((weighted_gross / active_w) - 1.0) * 100.0 if active_w > 0.0 else 0.0
    if abs(net_fx_ret_pct) < 1e-12:
        net_fx_ret_pct = 0.0
    return {
        "accounting_basis": "multiplicative_cross_rate",
        "fund_currency": fund_currency,
        "pure_usd_shock_invariant": True,
        "covered_weight": round(active_w, 4),
        "net_fx_return_pct": round(net_fx_ret_pct, 4),
        "sleeve_fx_returns_pct": sleeve_returns,
        "missing_legs": sorted(set(missing_legs)),
    }


def sanitize_ks11_valuation_impulses(
    node_raw: dict[str, float],
    vol_only: dict[str, float],
    ks11_20d_pct: float | None,
) -> tuple[dict[str, float], dict[str, float]]:
    """Strip self-referential KS11 20d crash momentum from valuation impulses (`val_pct`).

    Short-term KOSPI price drops belong strictly in volatility expansion (`vol_only`),
    NEVER double-penalizing fundamental PB-ROE / 5y-Shiller valuation (`val_pct`) via
    `KR_EXPORT_10D_20D_KRW` or the KS11 momentum leg of `KR_HBM_DRAM_NAND_CYCLE`.
    """
    clean_raw = dict(node_raw)
    clean_vol = dict(vol_only)
    if ks11_20d_pct is None or not math.isfinite(ks11_20d_pct):
        return clean_raw, clean_vol

    if abs(ks11_20d_pct) >= 4.0 and "KR_EXPORT_10D_20D_KRW" in clean_raw:
        mom_export = max(-1.0, min(1.0, ks11_20d_pct / 15.0))
        rem_export = clean_raw["KR_EXPORT_10D_20D_KRW"] - mom_export
        if abs(rem_export) < 0.02:
            clean_raw.pop("KR_EXPORT_10D_20D_KRW", None)
        else:
            clean_raw["KR_EXPORT_10D_20D_KRW"] = round(rem_export, 4)
        clean_vol["KR_EXPORT_10D_20D_KRW"] = round(
            clean_vol.get("KR_EXPORT_10D_20D_KRW", 0.0) + abs(mom_export), 4
        )

    if "KR_HBM_DRAM_NAND_CYCLE" in clean_raw:
        mom_hbm = 0.45 * max(-1.2, min(1.2, ks11_20d_pct / 14.0))
        rem_hbm = clean_raw["KR_HBM_DRAM_NAND_CYCLE"] - mom_hbm
        if abs(rem_hbm) < 0.02:
            clean_raw.pop("KR_HBM_DRAM_NAND_CYCLE", None)
        else:
            clean_raw["KR_HBM_DRAM_NAND_CYCLE"] = round(rem_hbm, 4)
        clean_vol["KR_HBM_DRAM_NAND_CYCLE"] = round(
            clean_vol.get("KR_HBM_DRAM_NAND_CYCLE", 0.0) + abs(mom_hbm), 4
        )

    return clean_raw, clean_vol


def _hydrate_gold_macro_fields(
    repo: Path,
    raw_fundamentals: dict[str, Any],
    market_state: dict[str, Any],
) -> dict[str, Any]:
    """Wire real `ttf_gas_eur` & `sofr_pct` from `gold/data_snapshot.json` when edition/cutoff verified."""
    gold_path = repo / "gold/data_snapshot.json"
    if not gold_path.is_file():
        return raw_fundamentals
    try:
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return raw_fundamentals
    if not isinstance(gold, dict):
        return raw_fundamentals

    edition = market_state.get("edition_id")
    cutoff = market_state.get("as_of_cst")
    gold_time = gold_snapshot_time(gold, edition=edition, cutoff=cutoff)
    if gold_time is None:
        return raw_fundamentals

    out = dict(raw_fundamentals)
    macro = dict(raw_fundamentals.get("macro") or {})
    ev = dict(macro.get("field_evidence") or {})
    gold_day = str(gold.get("as_of_short") or gold_time.isoformat())[:10]

    if macro.get("ttf_gas_eur") is None:
        ttf_val = safe_float(gold.get("ttf_gas_eur"))
        if ttf_val is not None and ttf_val > 0.0:
            macro["ttf_gas_eur"] = ttf_val
            ev["ttf_gas_eur"] = {
                "source": "gold/data_snapshot.json",
                "as_of": gold_day,
                "verified_at": gold_time.isoformat(),
                "basis": "same_edition_gold_snapshot",
            }

    if macro.get("sofr_pct") is None:
        sofr_val = safe_float(gold.get("sofr_pct"))
        if sofr_val is not None:
            macro["sofr_pct"] = sofr_val
            ev["sofr_pct"] = {
                "source": "gold/data_snapshot.json",
                "as_of": str(gold.get("sofr_observation_date") or gold_day)[:10],
                "verified_at": gold_time.isoformat(),
                "basis": "same_edition_gold_snapshot",
            }

    macro["field_evidence"] = ev
    out["macro"] = macro
    return out


_SHIPPING_TOPIC_RE = re.compile(r"国际海运和能源设施安全|霍尔木兹|红海|航运咽喉|hormuz|shipping chokepoint|war risk insurance", re.I)
_SHIPPING_STRESS_RE = re.compile(r"航运.{0,12}(?:受阻|中断)|封锁.{0,12}(?:航道|航道受阻)|运费与保险.{0,12}(?:超过|高于)三分之一|chokepoint.{0,16}(?:disrupt|block|closed)", re.I)
_SHIPPING_RECOVERY_RE = re.compile(r"恢复(?:正常|通航)|航运.{0,8}恢复|保费.{0,8}回落|解除封锁", re.I)


def inspect_verified_shipping_news(items: Sequence[dict[str, Any]] | None) -> bool:
    """Return True iff at least one verified authority/issuer/exchange item confirms active shipping chokepoint stress."""
    if not items:
        return False
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        source_kind = str(item.get("source_kind") or "").strip().lower()
        has_provenance = bool(item.get("original_sha256") or item.get("material"))
        if status not in {"confirmed", "effective"} or source_kind not in {"authority", "issuer", "exchange"} or not has_provenance:
            continue
        text = " ".join(str(item.get(k) or "") for k in ("headline", "title", "summary", "market_impact"))
        if _SHIPPING_TOPIC_RE.search(text) and _SHIPPING_STRESS_RE.search(text) and not _SHIPPING_RECOVERY_RE.search(text):
            return True
    return False


def reconcile_verified_shipping_regime(
    causal_state: dict[str, Any],
    fundamentals: dict[str, Any],
    *,
    extra_news: Sequence[dict[str, Any]] | None = None,
    regime_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Re-resolve Saudi oil regime passing the REAL verified `shipping_news_detected` (fixes L1304 False hardcode!)."""
    overrides = regime_overrides or {}
    macro = fundamentals.get("macro") or {}
    rsw = causal_state.get("regime_switches") or {}
    cur_sa = rsw.get("saudi_oil_regime") or {}
    shipping_detected = bool(cur_sa.get("shipping_news_detected")) or inspect_verified_shipping_news(extra_news)
    resolved = resolve_saudi_oil_regime(
        brent_usd=overrides.get("brent_usd", macro.get("brent_usd")),
        vix_close=overrides.get("vix_close", macro.get("vix_close")),
        ttf_gas_eur=overrides.get("ttf_gas_eur", macro.get("ttf_gas_eur")),
        shipping_news_detected=shipping_detected,
        empirical_5d_corr=cur_sa.get("empirical_5d_corr_520830_brent"),
        shipping_chokepoint_override=overrides.get("shipping_chokepoint"),
    )
    rsw["saudi_oil_regime"] = resolved
    return resolved


def normalize_jp_boj_target_tickers(
    causal_state: dict[str, Any],
    *,
    repo: Path | None = None,
    as_of_str: str | None = None,
) -> list[dict[str, Any]]:
    """Fix legacy BOJ target ticker `513000 -> 513520` across directional news candidates."""
    candidates = list(causal_state.get("directional_news_candidates") or [])
    for cand in candidates:
        if cand.get("node_id") != "JP_BOJ_POLICY_JGB_CURVE":
            continue
        remapped = []
        for exp in cand.get("exposures") or []:
            iid = str(exp.get("instrument_id") or "")
            if iid == "513000":
                remapped.append({**exp, "instrument_id": "513520"})
            elif iid.endswith(":513000"):
                remapped.append({**exp, "instrument_id": iid[:-6] + "513520"})
            else:
                remapped.append(exp)
        cand["exposures"] = remapped

    # Also recover verified boj.or.jp surprise events targeting 513520 dropped by upstream 513000 typo
    if repo is not None and as_of_str:
        cal_path = repo / "equity/state/policy_calendar.json"
        if cal_path.is_file():
            try:
                cal = json.loads(cal_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cal = {}
            read = lambda rel: news_materials.read_material(repo, rel)
            raw_records: dict[tuple[str, int, str], dict[str, Any]] = {}
            for row in cal.get("event_records") or []:
                if isinstance(row, dict) and isinstance(row.get("material"), dict):
                    d = row["material"].get("binding_sha256")
                    if isinstance(d, str) and isinstance(row.get("event_id"), str) and type(row.get("revision")) is int:
                        raw_records[(row["event_id"], row["revision"], d)] = row
            existing_ids = {(c.get("source_id"), c.get("node_id")) for c in candidates}
            for rec in core_events.policy_news(cal, as_of_str, purpose="direction", material_reader=read):
                host = (urlsplit(rec.get("source_url") or "").hostname or "").removeprefix("www.")
                surprise = rec.get("surprise")
                if host != "boj.or.jp" or not surprise or rec.get("source_kind") != "authority":
                    continue
                implied_dir = "down" if surprise > 0 else "up"
                exps_513520 = [
                    e for e in (rec.get("exposures") or ())
                    if str(e.get("instrument_id") or "").rsplit(":", 1)[-1] == "513520"
                    and e.get("direction") == implied_dir
                ]
                if not exps_513520 or (rec.get("event_id"), "JP_BOJ_POLICY_JGB_CURVE") in existing_ids:
                    continue
                orig = raw_records.get((rec["event_id"], rec["revision"], rec["material"]["binding_sha256"]))
                digest = news_materials.primary_source_digest(orig, read) if orig else None
                if digest is None:
                    continue
                candidates.append(
                    {
                        "node_id": "JP_BOJ_POLICY_JGB_CURVE",
                        "intensity": 0.95 if surprise > 0 else 0.75,
                        "source_type": "news_brief",
                        "source_id": rec["event_id"],
                        "age_days": 0.0,
                        "title_zh": str(rec.get("headline") or "")[:60],
                        "detail_zh": "日本央行利率意外影响已列示的日股标的（513520）。",
                        "dedup_bucket": "jp_boj_policy",
                        "vol_only": False,
                        "exposures": exps_513520,
                        "known_at": core_events.evidence_time(rec).isoformat(),
                        "expires_at": (rec.get("effect") or {}).get("expires_at"),
                        "primary_sha256": digest,
                        "revision": rec["revision"],
                        "source_url": rec["source_url"],
                    }
                )
    causal_state["directional_news_candidates"] = candidates
    return candidates


def evaluate_global_satellites_panoramic(
    repo_root: Path,
    include_backtest: bool = True,
    include_live_fetch: bool = False,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    regime_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the complete 3-layer Non-US Global Satellite Valuation, 17-ETF & PIT Backtest Engine.

    Strictly read-only on `gold/*` and `equity/state/*`; 100% deterministic when
    `include_live_fetch=False`; completes in < 1.5s offline end-to-end.
    """
    repo = Path(repo_root).resolve()
    state_dir = repo / "equity/state"

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    raw_fundamentals = load_non_us_fundamentals_offline(repo, include_live_fetch=include_live_fetch)
    hydrated_fundamentals = _hydrate_gold_macro_fields(repo, raw_fundamentals, market_state)
    fundamentals = _apply_regime_overrides_to_fundamentals(hydrated_fundamentals, regime_overrides)
    causal_state = build_global_satellite_causal_state(
        repo,
        fundamentals=fundamentals,
        extra_news=extra_news,
        as_of_override=as_of_override,
        regime_overrides=regime_overrides,
        include_live_fetch=include_live_fetch,
    )
    reconcile_verified_shipping_regime(
        causal_state, fundamentals, extra_news=extra_news, regime_overrides=regime_overrides,
    )
    as_of = as_of_override or causal_state["as_of_cst"] or causal_state["as_of_date"]
    normalize_jp_boj_target_tickers(causal_state, repo=repo, as_of_str=as_of)

    core_klines, cb_klines, off_klines = (
        load_equity_model_shard(repo, filename, market_state.get("as_of_cst"), market_state.get("calendar_overrides"))
        for filename in ("core.json", "etfs_crossborder.json", "etfs_offshore.json")
    )

    calendar_overrides = market_state.get("calendar_overrides")
    core_klines = satellite_cash_shard(core_klines, as_of, calendar_overrides)
    listing_markets = {"境内QDII": "a-share", "离岸美股": "us-stock", "爱尔兰UCITS": "uk-stock"}
    etf_markets = {"etf_" + spec["code"]: listing_markets[spec["channel"]] for spec in ETF_LOOKTHROUGH_SPECS}
    core_series = core_klines["series"]
    cb_series = satellite_cash_shard(cb_klines, as_of, calendar_overrides, markets=etf_markets)["series"]
    off_series = satellite_cash_shard(off_klines, as_of, calendar_overrides, markets=etf_markets, london_delay=14)["series"]
    as_of_date_str = str(causal_state["as_of_date"])
    as_of_dt = date.fromisoformat(as_of_date_str)

    # Load 2024-2026 archived history ONCE (~20ms) for all 9 non-US indices + exogenous SOX/SPX
    # Stitch exogenous SOX/SPX with +60 extra bars (`510`) so earliest index bars ALWAYS have
    # strictly prior `< bar_date` exogenous observations (H2 zero look-ahead!).
    exog_kids = {"idx_SOX", "idx_SPX"}
    needed_kids = [spec["kline_id"] for spec in NON_US_INDICES] + ["idx_SOX", "idx_SPX"]
    history_allowed = satellite_cash_filter(as_of, calendar_overrides=calendar_overrides)
    challenger_cache = {
        key: [row for row in rows if history_allowed(SATELLITE_CASH_MARKETS[key], row[0])]
        for key, rows in load_challenger_history_cache(
            repo, needed_kids, min_year=2024, known_at=market_state["as_of_cst"], calendar_overrides=calendar_overrides,
        ).items()
    }

    stitched_map: dict[str, list[list[Any]]] = {
        kid: stitch_challenger_and_core_bars(
            repo,
            kid,
            target_bars=(STITCHED_TARGET_BARS + 60) if kid in exog_kids else STITCHED_TARGET_BARS,
            core_klines=core_klines,
            challenger_cache=challenger_cache,
            as_of_date=as_of_date_str,
        )
        for kid in needed_kids
    }

    # Check market_state.json reported benchmark values to flag TOPIX lag (3,815.20 vs 3,878.66!)
    ms_sat_benchmarks: dict[str, dict[str, Any]] = {}
    for m_block in (market_state.get("non_us_global_satellite") or {}).get("markets") or []:
        for bm in m_block.get("benchmarks") or []:
            b_code = str(bm.get("code") or "").strip()
            if b_code:
                ms_sat_benchmarks[b_code] = bm

    # Compute live NT ratio (`N225 / TOPIX`) from fresh `core.json` closes
    n225_last = safe_float(stitched_map["idx_N225"][-1][4]) if stitched_map.get("idx_N225") else None
    topix_last = safe_float(stitched_map["idx_TOPIX"][-1][4]) if stitched_map.get("idx_TOPIX") else None
    nt_ratio = (n225_last / topix_last) if (n225_last and topix_last and topix_last > 0) else None

    # Decontaminate KS11 20d short-term crash momentum from valuation `val_pct` (moves to `vol_only`)!
    ks11_bars_raw = (core_series.get("idx_KS11") or {}).get("bars") or []
    ks11_20d_live = (
        (float(ks11_bars_raw[-1][4]) / float(ks11_bars_raw[-21][4]) - 1.0) * 100.0
        if (len(ks11_bars_raw) >= 21 and positive(ks11_bars_raw[-21][4]) and positive(ks11_bars_raw[-1][4]))
        else None
    )
    node_raw, vol_only = sanitize_ks11_valuation_impulses(
        causal_state["node_raw_intensities"],
        causal_state["vol_only_intensities"],
        ks11_20d_live,
    )
    regime_switches = causal_state["regime_switches"]
    idx_vals_meta = fundamentals.get("index_valuations") or {}

    # ==================== LAYER A: ALL 9 NON-US INDICES + SAUDI BENCHMARK ====================
    indices_eval: list[dict[str, Any]] = []
    indices_by_code: dict[str, dict[str, Any]] = {}
    backtest_rows_5d: list[dict[str, Any]] = []
    backtest_rows_20d: list[dict[str, Any]] = []

    for spec in NON_US_INDICES:
        code = spec["code"]
        kid = spec["kline_id"]
        bars = stitched_map.get(kid) or []
        stats = _compute_realized_stats(bars)

        val_pack = _compute_bespoke_index_valuation(
            code, stats, fundamentals, nt_ratio=nt_ratio if code == "N225" else None, quote_cutoff=as_of,
        )
        betas = resolve_index_betas(code, regime_switches)
        prop = propagate_regional_impulses(
            node_raw,
            betas,
            vol_only_intensities=vol_only,
            target_news=scoped_regional_news(causal_state, {kid, code}, SATELLITE_CASH_MARKETS[kid], as_of, calendar_overrides),
            erp_duration_mult=1.05,
        )

        raw_adj = float(val_pack["base_mispricing_pct"]) + float(prop["total_val_adj_pct"])
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        # Exogenous GJR-HAR-X alignment (strictly lagged `< bar_date`, zero look-ahead)
        # Note (L2): JPY 3d carry-unwind vol expansion is handled ONCE inside `JP_BOJ_POLICY_JGB_CURVE`.
        exog_bars = stitched_map.get(spec["exog_kline_id"])
        exog_rv = _align_causal_exog_rv(bars, exog_bars)
        iv_hint = regional_metric(idx_vals_meta.get("NSEI") or {}, "india_vix", as_of) if code == "NSEI" else None

        cone5_raw, cone20_raw = (
            walkforward_gjr_har_x_cone(bars, horizon=horizon, exog_rv=exog_rv, implied_vol_ann_pct=iv_hint)
            if len(bars) >= 72 + horizon else None
            for horizon in (5, 20)
        )

        verified_nifty_brake = regime_switches["in_pe_overvaluation_brake"]["upside_drift_capped_zero"] if code == "NSEI" else False
        valuation_skew = float(val_pack["extra_tail_skew"]) if code != "NSEI" or verified_nifty_brake else 0.0
        eff_tail_skew = max(-0.48, min(0.35, float(prop["tail_skew"]) + valuation_skew))
        cone5 = _apply_factor_to_cone(
            cone5_raw,
            horizon=5,
            drift_pct=prop["drift_5d_pct"],
            vol_mult=prop["vol_multiplier"],
            tail_skew=eff_tail_skew,
            cap_upside_drift_zero=verified_nifty_brake,
        )
        cone20 = _apply_factor_to_cone(
            cone20_raw,
            horizon=20,
            drift_pct=prop["drift_20d_pct"],
            vol_mult=prop["vol_multiplier"],
            tail_skew=eff_tail_skew,
            cap_upside_drift_zero=verified_nifty_brake,
        )

        # Track market_state.json staleness (specifically catches TOPIX 3,815.20 [11/27] vs core 3,878.66 [11/30]!)
        ms_bm = ms_sat_benchmarks.get(code) or {}
        ms_price = safe_float(ms_bm.get("value"))
        market_day, market_phase, timing_issue = snapshot_quote_timing(
            ms_bm, SATELLITE_CASH_MARKETS[kid], str(as_of), calendar_overrides,
        )
        ms_val = ms_price if market_phase in {"官收", "收盘参考"} and not timing_issue else None
        ms_obs_dt = market_day or None
        fresh_close = stats["close"]
        stale_lag_pct = (
            round((fresh_close / ms_val - 1.0) * 100.0, 2)
            if (fresh_close and ms_val and ms_val > 0 and ms_obs_dt and stats["as_of_date"] and stats["as_of_date"] > ms_obs_dt)
            else 0.0
        )

        row = {
            "rank": spec["rank"],
            "code": code,
            "kline_id": kid,
            "region": spec["region"],
            "region_zh": SATELLITE_REGIONS[spec["region"]]["short_zh"],
            "name": spec["name"],
            "currency": spec["currency"],
            "price_basis": spec["price_basis"],
            "bars_stitched": len(bars),
            "as_of_date": stats["as_of_date"],
            "close": fresh_close,
            "market_state_reported_close": ms_val,
            "market_state_reported_price": ms_price,
            "market_state_quote_phase": market_phase if ms_price is not None and not timing_issue else None,
            "market_state_obs_date": ms_obs_dt,
            "stale_lag_corrected_pct": stale_lag_pct,
            "chg_1d_pct": stats["chg_1d_pct"],
            "ret_5d_pct": stats["ret_5d_pct"],
            "ret_20d_pct": stats["ret_20d_pct"],
            "ytd_pct": stats["ytd_pct"],
            "ret_150d_pct": stats["ret_150d_pct"],
            "max_dd_150d_pct": stats["max_dd_150d_pct"],
            "vol_20d_ann_pct": stats["vol_20d_ann_pct"],
            "vol_150d_ann_pct": stats["vol_150d_ann_pct"],
            "val_method_zh": val_pack["val_method_zh"],
            "valuation_metrics": val_pack["metrics"],
            "valuation_input_basis": val_pack["input_basis"],
            "estimate_type": val_pack["estimate_type"],
            "direction_forecast_status": "pending_out_of_sample_validation",
            "risk_forecast_status": "modelled" if cone5 or cone20 else "pending_history",
            "structural_adjustments_zh": val_pack["structural_adjustments_zh"],
            "base_mispricing_pct": val_pack["base_mispricing_pct"],
            "base_status_zh": _mispricing_label(val_pack["base_mispricing_pct"]),
            "macro_rate_fx_adj_pct": prop["macro_rate_fx_adj_pct"],
            "causal_news_adj_pct": prop["causal_news_adj_pct"],
            "haircut_adj_pct": prop["haircut_adj_pct"],
            "total_val_adj_pct": prop["total_val_adj_pct"],
            "erp_shift_bp": prop["erp_shift_bp"],
            "adjusted_mispricing_pct": adj_mispricing,
            "adjusted_status_zh": "情景估值 · " + _mispricing_label(adj_mispricing),
            "drift_5d_pct": prop["drift_5d_pct"],
            "drift_20d_pct": prop["drift_20d_pct"],
            "scoped_news": prop["scoped_news"],
            "vol_multiplier": prop["vol_multiplier"],
            "tail_skew": round(eff_tail_skew, 3),
            "cone_5d": cone5,
            "cone_20d": cone20,
            "top_drivers": prop["top_drivers"][:5],
        }
        indices_eval.append(row)
        indices_by_code[code] = row

        if include_backtest:
            for h_val, c_raw, target_list in (
                (5, cone5_raw, backtest_rows_5d),
                (20, cone20_raw, backtest_rows_20d),
            ):
                if c_raw is None:
                    continue
                ev = c_raw["evaluation"]
                dm = ev.get("diebold_mariano") or {}
                q_map = c_raw["cone_return_pct"]
                q_vals = [q_map[k] for k in ("p05", "p10", "p25", "p50", "p75", "p90", "p95")]
                is_sorted = all(q_vals[i] <= q_vals[i + 1] for i in range(len(q_vals) - 1)) and (
                    c_raw["cvar_05_pct"] <= q_map["p05"]
                )
                target_list.append(
                    {
                        "code": code,
                        "kline_id": kid,
                        "name": spec["name"],
                        "horizon": h_val,
                        "bars_used": c_raw["bars_used"],
                        "n_obs": ev["samples"],
                        "effective_blocks": ev["effective_blocks"],
                        "n_eff": dm.get("non_overlapping_eval_blocks"),
                        "mean_crps_model": ev["mean_crps_model"],
                        "mean_crps_bench": ev["mean_crps_bench"],
                        "crps_skill_pct": dm.get("skill_pct"),
                        "cov80_pct": ev["coverage_80_pct"],
                        "cov90_pct": ev["coverage_90_pct"],
                        "dm_t_stat_hln": dm.get("dm_t_stat_hln"),
                        "dm_p_value_hln": dm.get("p_value_hln"),
                        "dm_df": dm.get("df"),
                        "dm_method": dm.get("dm_method", "HH+HLN+Student-t"),
                        "dm_variance_estimator": dm.get("variance_method"),
                        "dm_significance_suppressed": dm.get("significance_suppressed"),
                        "dm_suppression_reason": dm.get("suppression_reason"),
                        "quantiles_sorted": is_sorted,
                    }
                )

    tasi_bars = (core_series.get("idx_TASI") or {}).get("bars") or []
    tasi_stats = _compute_realized_stats(tasi_bars)
    tasi_val = _compute_bespoke_index_valuation("TASI", tasi_stats, fundamentals)
    tasi_betas = resolve_index_betas("TASI", regime_switches)
    tasi_prop = propagate_regional_impulses(node_raw, tasi_betas, vol_only_intensities=vol_only, erp_duration_mult=1.0)
    tasi_adj = round(max(-35.0, min(35.0, float(tasi_val["base_mispricing_pct"]) + float(tasi_prop["total_val_adj_pct"]))), 2)
    tasi_cone5_raw = walkforward_gjr_har_x_cone(tasi_bars, horizon=5) if len(tasi_bars) >= 95 else None
    tasi_cone20_raw = walkforward_gjr_har_x_cone(tasi_bars, horizon=20) if len(tasi_bars) >= 115 else None
    saudi_benchmark = {
        "rank": 10,
        "code": "TASI",
        "kline_id": "idx_TASI",
        "region": "sa",
        "region_zh": "沙特",
        "name": "沙特全指TASI",
        "currency": "SAR",
        "price_basis": "SAR_price" if tasi_bars else "unavailable",
        "bars_stitched": len(tasi_bars),
        "is_synthetic_proxy": False,
        "related_exchange_fund": "520830",
        "direction_forecast_status": "pending_out_of_sample_validation",
        "risk_forecast_status": "modelled" if tasi_cone5_raw or tasi_cone20_raw else "pending_history",
        "saudi_oil_regime": regime_switches["saudi_oil_regime"],
        "as_of_date": tasi_stats["as_of_date"],
        "close": tasi_stats["close"],
        "market_state_reported_close": None,
        "market_state_obs_date": None,
        "stale_lag_corrected_pct": 0.0,
        "chg_1d_pct": tasi_stats["chg_1d_pct"],
        "ret_5d_pct": tasi_stats["ret_5d_pct"],
        "ret_20d_pct": tasi_stats["ret_20d_pct"],
        "ytd_pct": tasi_stats["ytd_pct"],
        "ret_150d_pct": tasi_stats["ret_150d_pct"],
        "max_dd_150d_pct": tasi_stats["max_dd_150d_pct"],
        "vol_20d_ann_pct": tasi_stats["vol_20d_ann_pct"],
        "vol_150d_ann_pct": tasi_stats["vol_150d_ann_pct"],
        "val_method_zh": tasi_val["val_method_zh"],
        "valuation_metrics": tasi_val["metrics"],
        "valuation_input_basis": tasi_val["input_basis"],
        "estimate_type": tasi_val["estimate_type"],
        "structural_adjustments_zh": tasi_val["structural_adjustments_zh"],
        "base_mispricing_pct": tasi_val["base_mispricing_pct"],
        "base_status_zh": _mispricing_label(tasi_val["base_mispricing_pct"]),
        "macro_rate_fx_adj_pct": tasi_prop["macro_rate_fx_adj_pct"],
        "causal_news_adj_pct": tasi_prop["causal_news_adj_pct"],
        "haircut_adj_pct": tasi_prop["haircut_adj_pct"],
        "total_val_adj_pct": tasi_prop["total_val_adj_pct"],
        "erp_shift_bp": tasi_prop["erp_shift_bp"],
        "adjusted_mispricing_pct": tasi_adj,
        "adjusted_status_zh": "情景估值 · " + _mispricing_label(tasi_adj),
        "drift_5d_pct": tasi_prop["drift_5d_pct"],
        "drift_20d_pct": tasi_prop["drift_20d_pct"],
        "vol_multiplier": tasi_prop["vol_multiplier"],
        "tail_skew": tasi_prop["tail_skew"],
        "cone_5d": _apply_factor_to_cone(
            tasi_cone5_raw,
            horizon=5,
            drift_pct=tasi_prop["drift_5d_pct"],
            vol_mult=tasi_prop["vol_multiplier"],
            tail_skew=tasi_prop["tail_skew"],
        ),
        "cone_20d": _apply_factor_to_cone(
            tasi_cone20_raw,
            horizon=20,
            drift_pct=tasi_prop["drift_20d_pct"],
            vol_mult=tasi_prop["vol_multiplier"],
            tail_skew=tasi_prop["tail_skew"],
        ),
        "top_drivers": tasi_prop["top_drivers"][:5],
    }
    indices_by_code["TASI"] = saudi_benchmark

    # ==================== LAYER B: ALL 17 NON-US & GLOBAL EQUITY ETFs ====================
    # Reference base mispricings for residual sleeves (US/CN/HK from live market_state.json!)
    markets_ms = market_state.get("markets") or {}
    us_erp_live = safe_float((markets_ms.get("us_stock") or {}).get("erp_ttm_pct"))
    hk_erp_live = safe_float((markets_ms.get("hk_stock") or {}).get("erp_cny_anchor_ttm_pct"))
    cn_erp_live = safe_float((markets_ms.get("a_share") or {}).get("erp_ttm_pct"))

    sleeve_base_mispricing: dict[str, float] = {
        "JP": float(indices_by_code["TOPIX"]["base_mispricing_pct"]),
        "JP_N225": float(indices_by_code["N225"]["base_mispricing_pct"]),
        "DE": float(indices_by_code["GDAXI"]["base_mispricing_pct"]),
        "FR": float(indices_by_code["FCHI"]["base_mispricing_pct"]),
        "UK": float(indices_by_code["FTSE"]["base_mispricing_pct"]),
        "EU_OTHER": float(indices_by_code["STOXX50E"]["base_mispricing_pct"]),
        "CH": round(
            0.5 * float(indices_by_code["STOXX50E"]["base_mispricing_pct"])
            + 0.5 * float(indices_by_code["FTSE"]["base_mispricing_pct"]),
            2,
        ),
        "TW": float(indices_by_code["TWII"]["base_mispricing_pct"]),
        "KR": float(indices_by_code["KS11"]["base_mispricing_pct"]),
        "IN": float(indices_by_code["NSEI"]["base_mispricing_pct"]),
        "SA": float(saudi_benchmark["base_mispricing_pct"]),
        "US": round(max(-14.0, min(12.0, ((us_erp_live if us_erp_live is not None else -0.88) - 1.5) * 2.8)), 2),
        "CN": round(max(-12.0, min(14.0, ((cn_erp_live if cn_erp_live is not None else 5.57) - 4.8) * 3.5)), 2),
        "HK": round(max(-12.0, min(14.0, ((hk_erp_live if hk_erp_live is not None else 7.91) - 6.0) * 3.2)), 2),
        # Pure ASEAN legs for 520580 (rate-sensitive & USD/CNY sensitive value markets; ZERO TW/KR/JP!)
        "ID": -1.2,
        "MY": -0.6,
        "TH": -2.4,
        "AU": 0.4,
        "CA": 0.2,
        "SG": 1.4,
        "BR_LATAM": 1.8,
        "OTHER": -0.5,
    }

    # Map country sleeve -> regional index betas for exact look-through causal propagation
    sleeve_to_beta_index: dict[str, str] = {
        "JP": "TOPIX",
        "JP_N225": "N225",
        "DE": "GDAXI",
        "FR": "FCHI",
        "UK": "FTSE",
        "EU_OTHER": "STOXX50E",
        "CH": "FTSE",
        "TW": "TWII",
        "KR": "KS11",
        "IN": "NSEI",
        "SA": "TASI",
    }

    etf_nav_snapshot = fundamentals.get("etf_nav_snapshot") or {}

    # Multiplicative CNY FX cross-rate accounting (Pure-USD Shock Invariant, zero JPY double-counting!)
    def _fx_ret_20d(kid: str) -> float | None:
        bs = (core_series.get(kid) or {}).get("bars") or []
        if len(bs) >= 21 and positive(bs[-21][4]) and positive(bs[-1][4]):
            return (float(bs[-1][4]) / float(bs[-21][4]) - 1.0) * 100.0
        return None

    usdcny_20d_pct = _fx_ret_20d("fx_USDCNY")
    local_fx_20d_pct: dict[str, float | None] = {
        "JPY": _fx_ret_20d("fx_USDJPY"),
        "EUR": _fx_ret_20d("fx_EURUSD"),
        "GBP": _fx_ret_20d("fx_GBPUSD"),
        "HKD": _fx_ret_20d("fx_USDHKD"),
        "KRW": _fx_ret_20d("fx_USDKRW"),
        "TWD": _fx_ret_20d("fx_USDTWD"),
        "INR": _fx_ret_20d("fx_USDINR"),
        "SAR": 0.0,
    }
    usd_cny_spot = safe_float((fundamentals.get("macro") or {}).get("usd_cny"))
    in_pe_gt_24 = bool((regime_switches.get("in_pe_overvaluation_brake") or {}).get("upside_drift_capped_zero"))

    etfs_eval: list[dict[str, Any]] = []
    for spec in ETF_LOOKTHROUGH_SPECS:
        code = spec["code"]
        weights: dict[str, float] = dict(spec["country_weights"])
        is_onshore = spec["channel"] == "境内QDII"
        is_usd_offshore = spec["channel"] == "离岸美股"

        shard_series = cb_series if spec["shard"] == "etfs_crossborder" else off_series
        etf_bars = (shard_series.get(f"etf_{code}") or {}).get("bars") or []
        etf_stats = _compute_realized_stats(etf_bars)
        nav_meta = etf_nav_snapshot.get(code) or {}

        # 1. Exact Look-Through Base Mispricing
        base_m = 0.0
        for ctry, w in weights.items():
            key = "JP_N225" if (ctry == "JP" and spec["primary_index"] == "N225") else ctry
            base_m += w * float(sleeve_base_mispricing.get(key, 0.0))
        if code == "513310":
            # 50% A-Share Semi (more cyclical/rich than broad CSI300) + 50% KR Semi
            base_m = 0.50 * (-2.5) + 0.50 * sleeve_base_mispricing["KR"]

        # Structural fee + WHT drag over 3.5-year holding horizon (differentiates 159561 0.60% vs 513030 1.00%!)
        nominal = safe_float(nav_meta.get("nominal_ter_pct"))
        ter_pct = safe_float(nav_meta.get("lookthrough_ter_pct"))
        if ter_pct is None:
            ter_pct = nominal if nominal is not None else float(spec["lookthrough_ter_pct"])
        disputed = nav_meta.get("fee_basis_disputed") is True
        wht_pct = float(spec["wht_drag_pct"])
        fee_horizon_drag = round(-(ter_pct - 0.15) * 3.5 - max(0.0, wht_pct - 0.20) * 1.5, 2)
        base_m_net = round(max(-28.0, min(24.0, base_m + fee_horizon_drag)), 2)

        # 2. Exact Look-Through Regional Causal Betas (strictly honoring zero-weight exclusions!)
        etf_betas: dict[str, float] = {}
        for ctry, w in weights.items():
            idx_key = "JP_N225" if (ctry == "JP" and spec["primary_index"] == "N225") else ctry
            ref_idx = sleeve_to_beta_index.get(idx_key)
            if not ref_idx:
                continue
            idx_b = resolve_index_betas(ref_idx, regime_switches)
            for nid, bval in idx_b.items():
                etf_betas[nid] = etf_betas.get(nid, 0.0) + w * bval

        # Exact multiplicative FX accounting:
        # - USD-denominated offshore/UCITS ETFs (`currency == "USD"`) & multi-country basket `159687`
        #   apply `-1.0 * foreign_sleeve_weight` on USD-numeraire FX translation nodes.
        # - Single-region CNY QDII ETFs (`513800`, `513520`, `159561`, `513030`, `513080`) own their
        #   exact multiplicative `CCY/CNY` cross-rate strictly ONCE inside `cny_fx_accounting`,
        #   eliminating JPY double-counting and enforcing Pure-USD Shock Invariance!
        single_region_cny_fx_owned = is_onshore and code in {"513800", "513520", "159561", "513030", "513080"}
        if spec["currency"] == "USD" or (is_onshore and not single_region_cny_fx_owned):
            w_jp = float(weights.get("JP", 0.0))
            if w_jp > 0.0:
                etf_betas["JP_USDJPY_EXPORTER_TRANSLATION"] = (
                    etf_betas.get("JP_USDJPY_EXPORTER_TRANSLATION", 0.0) - 1.0 * w_jp
                )
            w_eu_fx = sum(float(weights.get(k, 0.0)) for k in ("DE", "FR", "UK", "CH", "EU_OTHER"))
            if w_eu_fx > 0.0:
                etf_betas["EU_EUR_GBP_FX_TRANSLATION"] = (
                    etf_betas.get("EU_EUR_GBP_FX_TRANSLATION", 0.0) - 1.0 * w_eu_fx
                )

        # Apply explicit single-ETF regime overrides (never overrides C2 multi-country formula or
        # single-region CNY multiplicative FX accounting, preventing JPY/EUR double-counting!)
        for nid, node in REGIONAL_FACTOR_NODES.items():
            if code in node.etf_betas:
                if single_region_cny_fx_owned and nid in ("JP_USDJPY_EXPORTER_TRANSLATION", "EU_EUR_GBP_FX_TRANSLATION"):
                    continue
                override_b = float(node.etf_betas[code])
                if nid == "JP_BOJ_POLICY_JGB_CURVE" and code == "513800" and (
                    regime_switches["jp_jgb_disorderly"]["triggered"]
                ):
                    override_b = -1.15
                elif nid == "SA_BRENT_FISCAL_BREAKEVEN_REGIME" and code == "520830":
                    override_b = float(regime_switches["saudi_oil_regime"]["oil_beta"])
                etf_betas[nid] = override_b

        # Explicit invariant guard: 520580 NEVER inherits any TW/KR/JP node; VWO NEVER inherits any KR node!
        if code == "520580":
            for nid in list(etf_betas.keys()):
                if REGIONAL_FACTOR_NODES[nid].region in ("tw", "kr", "jp"):
                    del etf_betas[nid]
        elif code == "VWO":
            for nid in list(etf_betas.keys()):
                if REGIONAL_FACTOR_NODES[nid].region == "kr":
                    del etf_betas[nid]

        # Compare the listing's latest session. Proxy scenarios never enter execution fields.
        horizon = dated_stamp(as_of)
        session = latest_fund_session(listing_markets[spec["channel"]], horizon, calendar_overrides or []) if horizon else None
        inav_pack = _compute_sync_inav_and_tar(spec, etf_bars, core_series, nav_meta, calendar_overrides,
                                               expected_session=session or "")
        nav_pending = bool(inav_pack.get("nav_pending"))
        eff_prem = inav_pack.get("live_premium_pct")

        direct_shocks: list[dict[str, Any]] = []
        # Multiplicative CNY FX cross-rate accounting (strictly Pure-USD Shock Invariant, zero JPY double-counting)
        cny_fx_acct = compute_multiplicative_cny_fx_return(
            weights,
            usdcny_20d_pct,
            local_fx_20d_pct,
            fund_currency=spec["currency"],
        )
        cny_fx_drag = 0.0
        if is_onshore:
            # On multi-country `159687`, exclude `JP`/`EU` from incremental FX drag so JPY is NEVER double-counted!
            drag_excl = frozenset({"JP", "DE", "FR", "UK", "CH", "EU_OTHER"}) if not single_region_cny_fx_owned else frozenset()
            drag_acct = (
                cny_fx_acct
                if not drag_excl
                else compute_multiplicative_cny_fx_return(
                    weights, usdcny_20d_pct, local_fx_20d_pct, fund_currency="CNY", exclude_sleeves=drag_excl,
                )
            )
            net_fx_pct = float(drag_acct["net_fx_return_pct"])
            if net_fx_pct < -0.4:
                cny_fx_drag = round(min(2.2, abs(net_fx_pct) * 0.45), 2)
                direct_shocks.append(
                    {
                        "node_id": "DIRECT_FRICTION",
                        "intensity": 0.0,
                        "haircut_pct": cny_fx_drag,
                        "label_zh": f"乘法交叉汇率折算未锁汇QDII折损 -{cny_fx_drag:.2f}%",
                        "reason_zh": (
                            f"按精确乘法交叉汇率（含USD/CNY {usd_cny_spot or 0:.4f}，20日交叉汇兑 {net_fx_pct:+.2f}%），"
                            "满足纯美元冲击不变性且杜绝日元重复计提"
                        ),
                    }
                )

        delisting_haircut = 0.0
        days_to_delisting = None
        proposal_scenario = spec["delisting_proposal"] and (regime_overrides or {}).get("lof_delisting_scenario") is True
        if proposal_scenario:
            days_to_delisting = max(0, (LOF_DRAFT_SCENARIO_END - as_of_dt).days)
            delisting_haircut = 3.5
            # C1: `IN_164824_LOF_DELISTING_PREMIUM` has unit_val_pct=0, erp_bp=0 -> haircut_pct owns exact price penalty ONCE!
            direct_shocks.append(
                {
                    "node_id": "IN_164824_LOF_DELISTING_PREMIUM",
                    "intensity": 1.35,
                    "beta": -1.0,
                    "haircut_pct": delisting_haircut,
                    "label_zh": f"按征求意见稿时间窗模拟的估值折减 -{delisting_haircut:.1f}%",
                    "reason_zh": "按启用的压力情景估算；实施时间、执行范围和涨跌幅取决于后续公告及实际交易。",
                }
            )

        if code == "520830":
            # C1: `SA_SUN_THU_2HOP_CALENDAR_FRICTION` has unit_val_pct=0, erp_bp=0 -> haircut_pct owns exact calendar penalty ONCE!
            direct_shocks.append(
                {
                    "node_id": "SA_SUN_THU_2HOP_CALENDAR_FRICTION",
                    "intensity": 0.90,
                    "beta": -1.0,
                    "haircut_pct": 1.2,
                    "label_zh": "周日-周四错位跳空与沪港两跳摩擦 -1.2%",
                    "reason_zh": "利雅得周日开市/周五休市叠加沪港互挂02830错位风险（1.77%年费已单次计入基准）",
                }
            )

        # An official same-date price gap can flag execution risk without assigning return direction.
        high_risk_blocked = False
        friction_tier = "normal"
        prem_haircut = 0.0
        if is_onshore:
            high_risk_blocked = not nav_pending and eff_prem is not None and eff_prem >= 2.0
            friction_tier = "high_risk" if high_risk_blocked else "watch"
            if eff_prem is not None and eff_prem > 0.5:
                prem_haircut = round(min(15.0, eff_prem), 2)
                direct_shocks.append(
                    {
                        "node_id": "DIRECT_FRICTION",
                        "intensity": 0.0,
                        "haircut_pct": prem_haircut,
                        "label_zh": f"场内收盘较同日单位净值 +{eff_prem:.2f}%",
                        "reason_zh": "情景扣减采用收盘和同日单位净值的可核差额，底层交易和净值计价时刻仍需另核。",
                    }
                )
        elif is_usd_offshore:
            friction_tier = "us_estate_tax_watch_gt_60k"
        else:
            friction_tier = "ucits_tax_optimal"

        prop = propagate_regional_impulses(
            node_raw,
            etf_betas,
            vol_only_intensities=vol_only,
            direct_shocks=direct_shocks,
            target_news=scoped_regional_news(
                causal_state, {f"fund:{listing_markets[spec['channel']]}:{code}"},
                listing_markets[spec["channel"]], as_of, calendar_overrides,
            ),
            erp_duration_mult=1.0,
        )
        raw_adj = base_m_net + float(prop["total_val_adj_pct"])
        adj_mispricing = round(max(-35.0, min(35.0, raw_adj)), 2)

        if high_risk_blocked:
            action_status = "高危警戒（严禁追高/回避，溢价超2%红线）"
        elif spec["delisting_proposal"]:
            action_status = "本期场内交易与退出安排待核，跟踪正式公告。"
        elif nav_pending and not is_onshore:
            action_status = "净值待核，暂不比较场内折溢价"
        elif friction_tier == "watch":
            action_status = "审慎观察（同刻净值待独立核验）" if eff_prem is None else f"审慎观察（先核IOPV · {_mispricing_label(adj_mispricing)}）"
        else:
            action_status = _mispricing_label(adj_mispricing)

        # Broad-market proxies can describe a separate risk scenario. For the live risk cone,
        # use direct fund returns or a complete sleeve matching the actual benchmark.
        sleeve_variance, unavailable_sleeves = _lookthrough_daily_variance(spec, core_series)
        direct_benchmark = code in {"513800", "513520", "159561", "513030", "513080"}
        lt_daily_var = sleeve_variance if direct_benchmark else None
        iopv_vol_pct = 0.90 if high_risk_blocked else (0.45 if is_onshore else 0.12)

        # H3: Enforce India PE > 24.0x zero-upside-drift cap on India-dominant ETFs (`164824`!)
        etf_cap_zero = bool(in_pe_gt_24 and float(weights.get("IN", 0.0)) >= 0.80)

        direct_c5 = walkforward_gjr_har_x_cone(etf_bars, horizon=5) if len(etf_bars) >= 95 else None
        direct_c20 = walkforward_gjr_har_x_cone(etf_bars, horizon=20) if len(etf_bars) >= 115 else None
        etf_cone5 = _blend_etf_cone_with_lookthrough(
            direct_c5,
            horizon=5,
            lt_daily_var=lt_daily_var,
            iopv_vol_pct=iopv_vol_pct,
            drift_pct=prop["drift_5d_pct"],
            vol_mult=prop["vol_multiplier"],
            tail_skew=prop["tail_skew"],
            as_of_date=etf_stats["as_of_date"] or as_of_date_str,
            cap_upside_drift_zero=etf_cap_zero,
        )
        etf_cone20 = _blend_etf_cone_with_lookthrough(
            direct_c20,
            horizon=20,
            lt_daily_var=lt_daily_var,
            iopv_vol_pct=iopv_vol_pct,
            drift_pct=prop["drift_20d_pct"],
            vol_mult=prop["vol_multiplier"],
            tail_skew=prop["tail_skew"],
            as_of_date=etf_stats["as_of_date"] or as_of_date_str,
            cap_upside_drift_zero=etf_cap_zero,
        )

        etf_row = {
            "code": code,
            "listing_code": nav_meta.get("listing_code") or code,
            "name": spec["name"],
            "channel": spec["channel"],
            "region": spec["region"],
            "currency": spec["currency"],
            "primary_index": spec["primary_index"],
            "country_weights": weights,
            "primary_index_basis": "matched_index_reference" if direct_benchmark else "model_proxy",
            "declared_benchmark": nav_meta.get("tracking_index"),
            "country_weights_basis": "scenario_exposure",
            "country_weights_sum": round(sum(weights.values()), 4),
            "lookthrough_unavailable_sleeves": unavailable_sleeves,
            "lookthrough_variance_basis": "benchmark_return_series" if direct_benchmark else "regional_proxy_scenario",
            "lookthrough_scenario_ann_vol_pct": round(math.sqrt(sleeve_variance * 252.0) * 100, 2)
            if sleeve_variance is not None else None,
            "as_of_date": etf_stats["as_of_date"],
            "close": etf_stats["close"],
            "chg_1d_pct": etf_stats["chg_1d_pct"],
            "ret_150d_pct": etf_stats["ret_150d_pct"],
            "max_dd_150d_pct": etf_stats["max_dd_150d_pct"],
            "vol_150d_ann_pct": etf_stats["vol_150d_ann_pct"],
            "nominal_ter_pct": nominal if nominal is not None else spec["nominal_ter_pct"],
            "lookthrough_ter_pct": None if disputed else ter_pct,
            "fee_scenario_pct": ter_pct,
            "fee_basis_disputed": disputed,
            "wht_drag_pct": wht_pct,
            "fee_horizon_drag_pct": fee_horizon_drag,
            "cny_fx_drag_pct": cny_fx_drag,
            "cny_fx_accounting": cny_fx_acct,
            "us_estate_tax_60k_risk": spec["us_estate_tax_60k_risk"],
            "us_estate_tax_note_zh": spec["us_estate_tax_note_zh"],
            "delisting_proposal": spec["delisting_proposal"],
            "days_to_szse_delisting": None,
            "delisting_scenario_days": days_to_delisting,
            "sync_inav": inav_pack,
            "effective_premium_pct": round(eff_prem, 2) if eff_prem is not None else None,
            "friction_tier": friction_tier,
            "high_risk_blocked": high_risk_blocked,
            "premium_haircut_pct": prem_haircut,
            "delisting_haircut_pct": delisting_haircut,
            "discount_cushion_pct": 0.0,
            "recommended_alternatives": list(spec["recommended_alternatives"]),
            "saudi_oil_regime": regime_switches["saudi_oil_regime"] if code == "520830" else None,
            "active_node_betas": {k: round(v, 3) for k, v in sorted(etf_betas.items()) if abs(v) > 1e-4},
            "base_mispricing_pct": base_m_net,
            "macro_rate_fx_adj_pct": prop["macro_rate_fx_adj_pct"],
            "causal_news_adj_pct": prop["causal_news_adj_pct"],
            "haircut_adj_pct": prop["haircut_adj_pct"],
            "total_val_adj_pct": prop["total_val_adj_pct"],
            "adjusted_mispricing_pct": adj_mispricing,
            "action_status_zh": action_status,
            "structure_note_zh": spec["structure_note_zh"],
            "drift_5d_pct": prop["drift_5d_pct"],
            "drift_20d_pct": prop["drift_20d_pct"],
            "vol_multiplier": prop["vol_multiplier"],
            "tail_skew": prop["tail_skew"],
            "cone_5d": etf_cone5,
            "cone_20d": etf_cone20,
            "direction_forecast_status": "pending_out_of_sample_validation",
            "scoped_news": prop["scoped_news"],
            "risk_forecast_status": "modelled" if etf_cone5 or etf_cone20 else "pending_history",
            "top_drivers": prop["top_drivers"][:5],
        }
        etfs_eval.append(etf_row)

    # ==================== LAYER C: STRICTLY CAUSAL 450-BAR BACKTEST SUMMARY ====================
    backtest_summary: dict[str, Any] | None = None
    if include_backtest:
        cov5 = [float(r["cov80_pct"]) for r in backtest_rows_5d if r["cov80_pct"] is not None]
        cov20 = [float(r["cov80_pct"]) for r in backtest_rows_20d if r["cov80_pct"] is not None]
        sk5 = [float(r["crps_skill_pct"]) for r in backtest_rows_5d if r["crps_skill_pct"] is not None]
        sk20 = [float(r["crps_skill_pct"]) for r in backtest_rows_20d if r["crps_skill_pct"] is not None]
        backtest_summary = {
            "target_bars": STITCHED_TARGET_BARS,
            "methodology_zh": (
                "严格因果450日拼接历史收盘与日内高低序列的外生GJR-HAR-X+ACI自适应共形回测，"
                "零前视偏误，按分位CRPS、80%/90%实证覆盖率与HLN小样本校正Diebold-Mariano检验验收"
            ),
            "summary": {
                "indices_tested": len(backtest_rows_5d),
                "min_5d_cov80_pct": round(min(cov5), 2) if cov5 else None,
                "max_5d_cov80_pct": round(max(cov5), 2) if cov5 else None,
                "mean_5d_cov80_pct": round(sum(cov5) / len(cov5), 2) if cov5 else None,
                "min_20d_cov80_pct": round(min(cov20), 2) if cov20 else None,
                "max_20d_cov80_pct": round(max(cov20), 2) if cov20 else None,
                "mean_20d_cov80_pct": round(sum(cov20) / len(cov20), 2) if cov20 else None,
                "all_5d_cov80_in_72_88": bool(cov5 and all(72.0 <= x <= 88.0 for x in cov5)),
                "all_20d_cov80_in_65_86": bool(cov20 and all(65.0 <= x <= 86.0 for x in cov20)),
                "all_quantiles_sorted": all(r["quantiles_sorted"] for r in backtest_rows_5d + backtest_rows_20d),
                "mean_5d_crps_skill_pct": round(sum(sk5) / len(sk5), 2) if sk5 else None,
                "mean_20d_crps_skill_pct": round(sum(sk20) / len(sk20), 2) if sk20 else None,
            },
            "horizon_5d": backtest_rows_5d,
            "horizon_20d": backtest_rows_20d,
        }

    # Pairwise execution routing comparison highlights
    etf_by_code = {e["code"]: e for e in etfs_eval}
    routing_comparisons = {
        "jp_513800_vs_513520": {
            "winner": "513800"
            if etf_by_code["513800"]["adjusted_mispricing_pct"] > etf_by_code["513520"]["adjusted_mispricing_pct"]
            else "513520",
            "513800_adj_pct": etf_by_code["513800"]["adjusted_mispricing_pct"],
            "513520_adj_pct": etf_by_code["513520"]["adjusted_mispricing_pct"],
            "delta_pct": round(
                etf_by_code["513800"]["adjusted_mispricing_pct"]
                - etf_by_code["513520"]["adjusted_mispricing_pct"],
                2,
            ),
        },
        "eu_159561_vs_513030": {
            "winner": "159561"
            if etf_by_code["159561"]["adjusted_mispricing_pct"] > etf_by_code["513030"]["adjusted_mispricing_pct"]
            else "513030",
            "159561_adj_pct": etf_by_code["159561"]["adjusted_mispricing_pct"],
            "513030_adj_pct": etf_by_code["513030"]["adjusted_mispricing_pct"],
            "delta_pct": round(
                etf_by_code["159561"]["adjusted_mispricing_pct"]
                - etf_by_code["513030"]["adjusted_mispricing_pct"],
                2,
            ),
        },
        "em_vwo_vs_iemg": {
            "vwo_kr_weight": etf_by_code["VWO"]["country_weights"].get("KR", 0.0),
            "iemg_kr_weight": etf_by_code["IEMG"]["country_weights"].get("KR", 0.0),
            "vwo_vol150_pct": etf_by_code["VWO"]["vol_150d_ann_pct"],
            "iemg_vol150_pct": etf_by_code["IEMG"]["vol_150d_ann_pct"],
        },
        "global_ucits_vs_us_estate_tax": {
            "zero_estate_tax_ucits": ["VWRA", "SWDA"],
            "us_60k_estate_tax_flagged": ["VT", "VXUS", "VGK", "VWO", "IEMG"],
        },
    }

    # Shared governance block (6-Gate Promotion Gate + 5-Axis Regime Summary) with strict replay isolation
    gold_for_axes: dict[str, Any] = {}
    if as_of_override is None:
        gold_path = repo / "gold/data_snapshot.json"
        if gold_path.is_file():
            try:
                gold_doc = json.loads(gold_path.read_text(encoding="utf-8"))
                if isinstance(gold_doc, dict) and gold_snapshot_time(
                    gold_doc,
                    edition=market_state.get("edition_id"),
                    cutoff=market_state.get("as_of_cst"),
                ) is not None:
                    gold_for_axes = gold_doc
            except (OSError, ValueError):
                gold_for_axes = {}
    bt20_ref = next(
        (t for t in backtest_rows_20d if t.get("code") == "TOPIX"),
        backtest_rows_20d[0] if backtest_rows_20d else None,
    )
    governance = regime_axes.build_track_governance_block(
        bt20_ref,
        market_type="qdii",
        m_family=max(1, len(backtest_rows_20d)),
        repo_root=repo,
        market_state=market_state,
        gold_snapshot=gold_for_axes,
        core_klines=core_klines,
        etfs_offshore_klines=off_klines,
        allow_disk_reads=(as_of_override is None),
    )

    return {
        "schema_version": 2,
        "edition_id": causal_state["edition_id"],
        "as_of_date": as_of_date_str,
        "as_of_cst": causal_state["as_of_cst"],
        "quote_shards": {name: doc["input_evidence"] for name, doc in (
            ("core", core_klines), ("etfs_crossborder", cb_klines), ("etfs_offshore", off_klines),
        )},
        "include_live_fetch": include_live_fetch,
        "uses_offline_baseline_anchor": bool(fundamentals.get("uses_offline_baseline_anchor")),
        "gold_locked": bool((fundamentals.get("macro") or {}).get("gold_locked")),
        **governance,
        "macro_input_evidence": (fundamentals.get("macro") or {}).get("field_evidence", {}),
        "coverage": {
            "non_us_indices": len(indices_eval),
            "saudi_synthetic_tracked": True,
            "non_us_global_etfs": len(etfs_eval),
            "onshore_qdii_etfs": sum(1 for e in etfs_eval if e["channel"] == "境内QDII"),
            "offshore_us_etfs": sum(1 for e in etfs_eval if e["channel"] == "离岸美股"),
            "irish_ucits_etfs": sum(1 for e in etfs_eval if e["channel"] == "爱尔兰UCITS"),
            "regional_causal_nodes_defined": len(REGIONAL_FACTOR_NODES),
            "active_regional_nodes": len(causal_state["active_nodes"]),
        },
        "central_bank_hike_probs": causal_state["central_bank_hike_probs"],
        "central_bank_probability_basis": causal_state["central_bank_probability_basis"],
        "regime_switches": regime_switches,
        "active_factor_radar": causal_state["active_nodes"],
        "indices": indices_eval,
        "saudi_benchmark": saudi_benchmark,
        "etfs": etfs_eval,
        "routing_comparisons": routing_comparisons,
        "causal_backtest": backtest_summary,
    }

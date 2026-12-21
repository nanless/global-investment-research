#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency production daily K-line (OHLCV) fetcher for Global Investment Research.

Fetches historical daily OHLCV bars for ~480+ instruments across:
  - Core macro & index benchmarks (`core.json`): A/HK/US/Global non-US indices,
    gold & precious metals, macro commodities & FX, CN/US sovereign yields,
    CSI REITs indices, and crypto
  - All 181 ETFs across 6 trading channels (`etfs_onshore.json`,
    `etfs_crossborder.json`, `etfs_offshore.json`)
  - All 231 institutional deep-dossier stocks (`stocks_a.json`, `stocks_hk.json`,
    `stocks_us.json`)

Strictly uses Python 3 standard library (`urllib.request`, `concurrent.futures`,
`json`, `csv`, `threading`) with live-verified providers, per-host concurrency
limits, jittered retry backoff, stale-while-error cache preservation, strict
OHLCV sanity filtering, and atomic 0o644 JSON writes.

Usage:
  python3 scripts/fetch_kline_data.py [--scope {all,core,etfs,stocks}]
                                      [--bars 150]
                                      [--edition-id 2026-11-27_0730]
                                      [--out-dir equity/state/klines]
                                      [--workers 12]
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from http.client import IncompleteRead
import io
import json
import math
import os
from pathlib import Path
import random
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.http_transport import (
        build_ssl_context,
        call_opener,
        curl_read,
        enforce_sec_headers,
        is_sec_host,
        should_curl_fallback,
    )
    from .quote_sessions import (
        CASH_QUOTE_SESSIONS,
        CASH_REGULAR_OPENS,
        INDEX_QUOTE_MARKETS, SPECIAL_SESSIONS,
        cash_bar_day_filter,
    )
    from .state_transaction import install_locked, state_write_lock
else:
    from gir_core.http_transport import (
        build_ssl_context,
        call_opener,
        curl_read,
        enforce_sec_headers,
        is_sec_host,
        should_curl_fallback,
    )
    from quote_sessions import (
        CASH_QUOTE_SESSIONS,
        CASH_REGULAR_OPENS,
        INDEX_QUOTE_MARKETS, SPECIAL_SESSIONS,
        cash_bar_day_filter,
    )
    from state_transaction import install_locked, state_write_lock

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = REPO_ROOT / "equity" / "state" / "klines"
MARKET_STATE_PATH = REPO_ROOT / "equity" / "state" / "market_state.json"
ETF_UNIVERSE_PATH = REPO_ROOT / "equity" / "state" / "etf_universe.json"
DEEP_DOSSIERS_PATH = REPO_ROOT / "equity" / "state" / "deep_dossiers.json"
US_SUFFIX_CACHE_PATH = REPO_ROOT / "equity" / "state" / "kline_us_suffix_cache.json"

CST = timezone(timedelta(hours=8))
SCHEMA_VERSION = "1.0"
DEFAULT_BARS = 150
MIN_BARS = 60
MAX_BARS = 240
DEFAULT_WORKERS = 12
HTTP_TIMEOUT_SEC = 12
HTTP_RETRIES = 2
REFRESH_NETWORK_BUDGET_SEC = 220
REFRESH_CLI_TIMEOUT_SEC = 260
MAX_PROVIDER_RESPONSE_BYTES = 8 * 1024 * 1024

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
SINA_REFERER = "https://finance.sina.com.cn/"

SH_INDEX_CODES = frozenset({
    "000001",
    "000300",
    "000510",
    "000016",
    "000688",
    "000680",
    "000905",
    "000852",
    "000922",
    "000832",
})
SZ_INDEX_CODES = frozenset({"399001", "399006"})
US_ALLOWED_SUFFIXES = ("OQ", "N", "AM")
DATE_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

FT_UCITS_XID_MAP: dict[str, str] = {
    "IB01": "518909489",
    "VUAA": "534460756",
    "VWRA": "544896897",
    "CNDX": "26390447",
    "IGLN": "33139564",
    "CSPX": "26390464",
    "SWDA": "21061415",
    "XDEW": "77827242",
    "EQQQ": "86266974",
    "IUIT": "93233034",
}
# Fund-directory keys stay stable. These two charts use the corresponding USD listings in London.
UCITS_LONDON_USD_TICKERS = {"SWDA": "IWDA", "EQQQ": "EQQU"}
# Secondary Yahoo LSE USD counter fallback allowlist when FT ChartAPI fails.
UCITS_YAHOO_FALLBACK_SYMBOLS: dict[str, str] = {"EQQQ": "EQQU.L"}

FT_INDEX_XID_MAP: dict[str, str] = {
    "DAX": "596850",
    "CAC": "585994",
    "SX5E": "567938",
    "FTSE": "572009",
    "NIFTY": "569360",
    "HSCAHPI": "8035571",
}

EASTMONEY_CGB_URL = (
    "https://datacenter-web.eastmoney.com/api/data/v1/get"
    "?reportName=RPTA_WEB_TREASURYYIELD"
    "&columns=SOLAR_DATE,EMM00588704,EMM00166462,EMM00166466,EMM00166469,EMM01276014"
    "&pageNumber=1&pageSize=250&sortColumns=SOLAR_DATE&sortTypes=-1"
)

ETF_SHARD_BY_CHANNEL: dict[str, str] = {
    "境内场内": "etfs_onshore",
    "境内场外": "etfs_onshore",
    "境内QDII": "etfs_crossborder",
    "境内非QDII港股通": "etfs_crossborder",
    "离岸港交所": "etfs_offshore",
    "离岸美股": "etfs_offshore",
    "爱尔兰UCITS": "etfs_offshore",
}

ETF_CURRENCY_UNIT_BY_CHANNEL: dict[str, tuple[str, str]] = {
    "境内场内": ("CNY", "元"),
    "境内场外": ("CNY", "元"),
    "境内QDII": ("CNY", "元"),
    "境内非QDII港股通": ("CNY", "元"),
    "离岸港交所": ("HKD", "港元"),
    "离岸美股": ("USD", "美元"),
    "爱尔兰UCITS": ("USD", "美元"),
}

STOCK_META_BY_MARKET: dict[str, tuple[str, str, str, str]] = {
    # market_slug -> (shard, market_label, currency, unit)
    "a-share": ("stocks_a", "A股", "CNY", "元"),
    "hk-stock": ("stocks_hk", "港股", "HKD", "港元"),
    "us-stock": ("stocks_us", "美股", "USD", "美元"),
}

ALL_SHARDS_ORDER: tuple[str, ...] = (
    "core",
    "etfs_onshore",
    "etfs_crossborder",
    "etfs_offshore",
    "stocks_a",
    "stocks_hk",
    "stocks_us",
)

MIN_PUBLISHED_INSTRUMENTS = 480
REQUIRED_PUBLISHED_SERIES: tuple[str, ...] = (
    "idx_sh000001", "idx_N225", "idx_TOPIX", "idx_GDAXI", "idx_FCHI", "idx_STOXX50E",
    "idx_FTSE", "idx_NSEI", "idx_TWII", "idx_KS11", "idx_HSCI", "idx_HSAHP",
    "rate_CN2Y", "rate_CN10Y", "rate_CN30Y", "idx_932047", "idx_932006",
)

SCOPE_SHARDS: dict[str, tuple[str, ...]] = {
    "all": ALL_SHARDS_ORDER,
    "core": ("core",),
    "etfs": ("etfs_onshore", "etfs_crossborder", "etfs_offshore"),
    "stocks": ("stocks_a", "stocks_hk", "stocks_us"),
}


@dataclass(frozen=True)
class InstrumentSpec:
    id: str
    code: str
    name: str
    group: str
    market: str
    currency: str
    unit: str
    shard: str
    kind: str  # routing kind
    provider_symbol: str = ""
    fallback_symbol: str = ""
    market_label: str = ""
    category: str = ""
    dossier_key: str = ""
    optional_min_bars: int = 0  # if > 0 and fetched bars < this, omit cleanly
    force_no_volume: bool = False
    decimals_override: int | None = None
    price_divisor_if_gt: tuple[float, float] | None = None
    allow_nonpositive: bool = False


def cash_kline_market(spec: InstrumentSpec) -> str | None:
    """Identify the cash listing venue, independent of the asset's economic exposure."""
    if spec.id in INDEX_QUOTE_MARKETS:
        return INDEX_QUOTE_MARKETS[spec.id]
    if spec.kind == "ucits_ft":
        return "uk-stock"
    if spec.kind in {"cn_index", "cn_equity", "bj_sina", "csindex_perf"}:
        return "a-share"
    if spec.kind in {"hk_index", "hk_equity"} or spec.group == "hk_index":
        return "hk-stock"
    if spec.kind in {"us_index", "us_equity", "us_sina_only"}:
        return "us-stock"
    return None


def build_core_specs() -> list[InstrumentSpec]:
    """Exact core benchmark specifications in canonical priority order."""
    specs: list[InstrumentSpec] = [
        # --- A-share Indices (12) ---
        InstrumentSpec("idx_sh000001", "000001", "上证指数", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000001"),
        InstrumentSpec("idx_sh000300", "000300", "沪深300", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000300"),
        InstrumentSpec("idx_sz399001", "399001", "深证成指", "a_index", "A股", "CNY", "点", "core", "cn_index", "sz399001"),
        InstrumentSpec("idx_sh000510", "000510", "中证A500", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000510"),
        InstrumentSpec("idx_sh000016", "000016", "上证50", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000016"),
        InstrumentSpec("idx_sz399006", "399006", "创业板指", "a_index", "A股", "CNY", "点", "core", "cn_index", "sz399006"),
        InstrumentSpec("idx_sh000688", "000688", "科创50", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000688"),
        InstrumentSpec("idx_sh000905", "000905", "中证500", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000905"),
        InstrumentSpec("idx_sh000852", "000852", "中证1000", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000852"),
        InstrumentSpec("idx_sh000922", "000922", "中证红利", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000922"),
        InstrumentSpec("idx_bj899050", "899050", "北证50", "a_index", "A股", "CNY", "点", "core", "bj_sina", "bj899050"),
        InstrumentSpec("idx_sh000832", "000832", "中证转债", "a_index", "A股", "CNY", "点", "core", "cn_index", "sh000832"),
        # --- HK Indices (5) ---
        InstrumentSpec("idx_hkHSI", "HSI", "恒生指数", "hk_index", "港股", "HKD", "点", "core", "hk_index", "hkHSI"),
        InstrumentSpec("idx_hkHSTECH", "HSTECH", "恒生科技", "hk_index", "港股", "HKD", "点", "core", "hk_index", "hkHSTECH"),
        InstrumentSpec("idx_hkHSCEI", "HSCEI", "恒生国企", "hk_index", "港股", "HKD", "点", "core", "hk_index", "hkHSCEI"),
        InstrumentSpec("idx_HSCI", "HSCI", "恒生综合指数", "hk_index", "港股", "HKD", "点", "core", "cnbc_harmony", ".HSCI"),
        InstrumentSpec("idx_HSAHP", "HSAHP", "恒生AH股溢价指数", "hk_index", "港股", "pts", "点", "core", "cnbc_harmony", ".HSCAHPI", "HSCAHPI", force_no_volume=True),
        # --- US Indices (8) ---
        InstrumentSpec("idx_SPX", "SPX", "标普500", "us_index", "美股", "USD", "点", "core", "us_index", "us.INX", ".inx"),
        InstrumentSpec("idx_IXIC", "IXIC", "纳斯达克综合", "us_index", "美股", "USD", "点", "core", "us_index", "us.IXIC", ".ixic"),
        InstrumentSpec("idx_NDX", "NDX", "纳斯达克100", "us_index", "美股", "USD", "点", "core", "us_index", "us.NDX", ".ndx"),
        InstrumentSpec("idx_DJI", "DJI", "道琼斯工业", "us_index", "美股", "USD", "点", "core", "us_index", "us.DJI", ".dji"),
        InstrumentSpec("idx_RUT", "IWM", "罗素2000 ETF（IWM）", "us_index", "美股", "USD", "美元", "core", "us_index", "usIWM.AM", "iwm"),
        InstrumentSpec("idx_SPXEW", "RSP", "标普500等权 ETF（RSP）", "us_index", "美股", "USD", "美元", "core", "us_index", "usRSP.AM", "rsp"),
        InstrumentSpec("idx_SOX", "SOX", "费城半导体", "us_index", "美股", "USD", "点", "core", "us_sina_only", ".sox"),
        InstrumentSpec("idx_VIX", "VIX", "VIX恐慌指数", "us_index", "美股", "USD", "点", "core", "cboe_vix", "VIX", force_no_volume=True),
        # --- Non-US Global Equity Indices (9) ---
        InstrumentSpec("idx_N225", "N225", "日经225", "global_index", "非美全球", "JPY", "点", "core", "cnbc_harmony", ".N225"),
        InstrumentSpec("idx_TOPIX", "TOPIX", "日本东证TOPIX", "global_index", "非美全球", "JPY", "点", "core", "cnbc_harmony", ".TOPX"),
        InstrumentSpec("idx_GDAXI", "GDAXI", "德国DAX", "global_index", "非美全球", "EUR", "点", "core", "cnbc_harmony", ".GDAXI", "DAX"),
        InstrumentSpec("idx_FCHI", "FCHI", "法国CAC40", "global_index", "非美全球", "EUR", "点", "core", "cnbc_harmony", ".FCHI", "CAC"),
        InstrumentSpec("idx_STOXX50E", "STOXX50E", "欧洲斯托克50", "global_index", "非美全球", "EUR", "点", "core", "cnbc_harmony", ".STOXX50E", "SX5E"),
        InstrumentSpec("idx_FTSE", "FTSE", "英国富时100", "global_index", "非美全球", "GBP", "点", "core", "cnbc_harmony", ".FTSE", "FTSE"),
        InstrumentSpec("idx_NSEI", "NSEI", "印度Nifty50", "global_index", "非美全球", "INR", "点", "core", "cnbc_harmony", ".NSEI", "NIFTY"),
        InstrumentSpec("idx_TWII", "TWII", "中国台湾加权", "global_index", "非美全球", "TWD", "点", "core", "cnbc_harmony", ".TWII"),
        InstrumentSpec("idx_KS11", "KS11", "韩国KOSPI", "global_index", "非美全球", "KRW", "点", "core", "cnbc_harmony", ".KS11"),
        # --- Gold & Precious Metals (10 pure precious metals) ---
        InstrumentSpec("cmd_XAU", "XAU", "伦敦现货黄金", "gold_metal", "黄金与贵金属", "USD", "美元/盎司", "core", "sina_global_futures", "XAU"),
        InstrumentSpec("cmd_GC", "GC", "COMEX黄金主力", "gold_metal", "黄金与贵金属", "USD", "美元/盎司", "core", "sina_global_futures", "GC"),
        InstrumentSpec("cmd_AU0", "AU0", "沪金主力连续", "gold_metal", "黄金与贵金属", "CNY", "元/克", "core", "sina_inner_futures", "AU0"),
        InstrumentSpec("cmd_Au9999", "Au99.99", "上金所Au99.99", "gold_metal", "黄金与贵金属", "CNY", "元/克", "core", "sge_daily", "Au99.99", force_no_volume=True),
        InstrumentSpec("cmd_AuTD", "Au(T+D)", "上金所Au(T+D)", "gold_metal", "黄金与贵金属", "CNY", "元/克", "core", "sge_daily", "Au(T+D)", force_no_volume=True),
        InstrumentSpec("cmd_XAG", "XAG", "伦敦现货白银", "gold_metal", "黄金与贵金属", "USD", "美元/盎司", "core", "sina_global_futures", "XAG"),
        InstrumentSpec("cmd_SI", "SI", "COMEX白银", "gold_metal", "黄金与贵金属", "USD", "美元/盎司", "core", "sina_global_futures", "SI"),
        InstrumentSpec("cmd_AG0", "AG0", "沪银主力连续", "gold_metal", "黄金与贵金属", "CNY", "元/千克", "core", "sina_inner_futures", "AG0"),
        InstrumentSpec("cmd_XPT", "XPT", "现货铂金", "gold_metal", "黄金与贵金属", "USD", "美元/盎司", "core", "sina_global_futures", "XPT"),
        InstrumentSpec("cmd_AgTD", "Ag(T+D)", "上金所Ag(T+D)", "gold_metal", "黄金与贵金属", "CNY", "元/千克", "core", "sge_daily", "Ag(T+D)", force_no_volume=True),
        # --- Industrial Metals, Energy, FX & Crypto (15) ---
        InstrumentSpec("cmd_HG", "HG", "COMEX铜", "macro_cmd", "宏观商品与汇率", "USD", "美元/磅", "core", "sina_global_futures", "HG", decimals_override=4, price_divisor_if_gt=(50.0, 100.0)),
        InstrumentSpec("cmd_CU0", "CU0", "沪铜主力连续", "macro_cmd", "宏观商品与汇率", "CNY", "元/吨", "core", "sina_inner_futures", "CU0"),
        InstrumentSpec("cmd_OIL", "OIL", "布伦特原油主力连续", "macro_cmd", "宏观商品与汇率", "USD", "美元/桶", "core", "sina_global_futures", "OIL"),
        InstrumentSpec("cmd_CL", "CL", "WTI原油", "macro_cmd", "宏观商品与汇率", "USD", "美元/桶", "core", "sina_global_futures", "CL"),
        InstrumentSpec("cmd_SC0", "SC0", "上海原油主力", "macro_cmd", "宏观商品与汇率", "CNY", "元/桶", "core", "sina_inner_futures", "SC0"),
        InstrumentSpec("cmd_NG", "NG", "NYMEX天然气", "macro_cmd", "宏观商品与汇率", "USD", "美元/百万英热", "core", "sina_global_futures", "NG"),
        InstrumentSpec("fx_DXY", "DXY", "美元指数", "macro_cmd", "宏观商品与汇率", "USD", "点", "core", "sina_fx", "DINIW", force_no_volume=True, decimals_override=4),
        InstrumentSpec("fx_USDCNH", "USDCNH", "离岸人民币", "macro_cmd", "宏观商品与汇率", "CNH", "汇率", "core", "sina_fx", "fx_susdcnh", force_no_volume=True, decimals_override=4),
        InstrumentSpec("fx_USDCNY", "USDCNY", "在岸人民币", "macro_cmd", "宏观商品与汇率", "CNY", "汇率", "core", "sina_fx", "fx_susdcny", force_no_volume=True, decimals_override=4),
        InstrumentSpec("fx_USDJPY", "USDJPY", "美元兑日元", "macro_cmd", "宏观商品与汇率", "JPY", "汇率", "core", "sina_fx", "fx_susdjpy", force_no_volume=True, decimals_override=4),
        InstrumentSpec("fx_EURUSD", "EURUSD", "欧元/美元", "macro_cmd", "宏观商品与汇率", "USD", "汇率", "core", "sina_fx", "fx_seurusd", force_no_volume=True, decimals_override=4),
        InstrumentSpec("fx_GBPUSD", "GBPUSD", "英镑/美元", "macro_cmd", "宏观商品与汇率", "USD", "汇率", "core", "sina_fx", "fx_sgbpusd", force_no_volume=True, decimals_override=4),
        InstrumentSpec("fx_USDHKD", "USDHKD", "美元/港元", "macro_cmd", "宏观商品与汇率", "HKD", "汇率", "core", "sina_fx", "fx_susdhkd", force_no_volume=True, decimals_override=4),
        InstrumentSpec("crypto_BTC", "BTC-USD", "比特币", "macro_cmd", "宏观商品与汇率", "USD", "美元", "core", "coinbase_crypto", "BTC-USD"),
        InstrumentSpec("crypto_ETH", "ETH-USD", "以太坊", "macro_cmd", "宏观商品与汇率", "USD", "美元", "core", "coinbase_crypto", "ETH-USD"),
        # --- Sovereign Yield Curves & CSI REITs Indices (9) ---
        InstrumentSpec("rate_US10Y", "US10Y", "美债10Y收益率", "rates_reits", "债券与利率", "%", "%", "core", "treasury_nominal", "10 Yr", force_no_volume=True, decimals_override=2),
        InstrumentSpec("rate_US2Y", "US2Y", "美债2Y收益率", "rates_reits", "债券与利率", "%", "%", "core", "treasury_nominal", "2 Yr", force_no_volume=True, decimals_override=2),
        InstrumentSpec("rate_US30Y", "US30Y", "美债30Y收益率", "rates_reits", "债券与利率", "%", "%", "core", "treasury_nominal", "30 Yr", force_no_volume=True, decimals_override=2),
        InstrumentSpec("rate_DFII10", "DFII10", "10Y TIPS实际利率", "rates_reits", "债券与利率", "%", "%", "core", "treasury_real", "10 YR", force_no_volume=True, decimals_override=2, allow_nonpositive=True),
        InstrumentSpec("rate_CN2Y", "CN2Y", "中国2年期国债收益率", "rates_reits", "债券与利率", "%", "%", "core", "eastmoney_cgb", "EMM00588704", force_no_volume=True, decimals_override=4),
        InstrumentSpec("rate_CN10Y", "CN10Y", "中国10年期国债收益率", "rates_reits", "债券与利率", "%", "%", "core", "eastmoney_cgb", "EMM00166466", force_no_volume=True, decimals_override=4),
        InstrumentSpec("rate_CN30Y", "CN30Y", "中国30年期国债收益率", "rates_reits", "债券与利率", "%", "%", "core", "eastmoney_cgb", "EMM00166469", force_no_volume=True, decimals_override=4),
        InstrumentSpec("idx_932047", "932047", "中证REITs全收益", "rates_reits", "债券与利率", "CNY", "点", "core", "csindex_perf", "932047"),
        InstrumentSpec("idx_932006", "932006", "中证REITs收盘", "rates_reits", "债券与利率", "CNY", "点", "core", "csindex_perf", "932006"),
    ]
    return specs


# ---------------------------------------------------------------------------
# Code Routing Helpers
# ---------------------------------------------------------------------------

def route_cn_symbol(code: str, *, is_index: bool = False) -> str:
    """Route a 6-digit China A-share stock, ETF, LOF, or index code to sh/sz/bj prefix."""
    cleaned = code.strip().upper()
    if cleaned.endswith((".SH", ".SS")):
        return f"sh{cleaned[:-3]}"
    if cleaned.endswith(".SZ"):
        return f"sz{cleaned[:-3]}"
    if cleaned.endswith(".BJ"):
        return f"bj{cleaned[:-3]}"
    low = cleaned.lower()
    if low.startswith(("sh", "sz", "bj")):
        return low
    if is_index:
        if cleaned in SH_INDEX_CODES:
            return f"sh{cleaned}"
        if cleaned in SZ_INDEX_CODES or cleaned.startswith("399"):
            return f"sz{cleaned}"
        if cleaned.startswith(("899", "8", "9", "4")):
            return f"bj{cleaned}"
        return f"sh{cleaned}"
    if cleaned.startswith(("5", "6")):
        return f"sh{cleaned}"
    if cleaned.startswith(("0", "1", "3")):
        return f"sz{cleaned}"
    if cleaned.startswith(("8", "9", "4")):
        return f"bj{cleaned}"
    return f"sh{cleaned}"


def route_hk_symbol(code: str, *, is_index: bool = False) -> str:
    """Route an HK ticker or index code to Tencent hk* symbol."""
    cleaned = code.strip()
    if cleaned.lower().startswith("hk"):
        rest = cleaned[2:]
    else:
        rest = cleaned
    if rest.upper().endswith(".HK"):
        rest = rest[:-3]
    if is_index or not rest.isdigit():
        return f"hk{rest.upper()}"
    return f"hk{rest.zfill(5)}"


def strip_lse_suffix(code: str) -> str:
    """Normalize Irish UCITS LSE ticker (e.g. VUAA.L -> VUAA)."""
    cleaned = code.strip().upper()
    if cleaned.endswith(".L"):
        return cleaned[:-2]
    return cleaned


def load_etf_specs(etf_path: Path = ETF_UNIVERSE_PATH) -> list[InstrumentSpec]:
    """Load all ETF instruments from equity/state/etf_universe.json."""
    data = json.loads(etf_path.read_text(encoding="utf-8"))
    specs: list[InstrumentSpec] = []
    for item in data.get("etfs", []):
        code = str(item["code"]).strip()
        name = str(item["name"]).strip()
        channel = str(item["channel"]).strip()
        market = str(item.get("market", "")).strip()
        market_label = str(item.get("market_label", "")).strip()
        category = str(item.get("category", "")).strip()
        shard = ETF_SHARD_BY_CHANNEL.get(channel, "etfs_onshore")
        currency, unit = ETF_CURRENCY_UNIT_BY_CHANNEL.get(channel, ("CNY", "元"))
        inst_id = f"etf_{code}"

        if channel == "境内场外":
            # OTC mutual funds have no exchange OHLCV ticker; skip to avoid colliding with A-share stock codes.
            continue
        if channel in ("境内场内", "境内QDII", "境内非QDII港股通"):
            cn_sym = route_cn_symbol(code, is_index=False)
            kind = "bj_sina" if cn_sym.startswith("bj") else "cn_equity"
            specs.append(
                InstrumentSpec(
                    id=inst_id,
                    code=code,
                    name=name,
                    group=channel,
                    market=market,
                    currency=currency,
                    unit=unit,
                    shard=shard,
                    kind=kind,
                    provider_symbol=cn_sym,
                    market_label=market_label,
                    category=category,
                )
            )
        elif channel == "离岸港交所":
            hk_sym = route_hk_symbol(code, is_index=False)
            specs.append(
                InstrumentSpec(
                    id=inst_id,
                    code=code,
                    name=name,
                    group=channel,
                    market=market,
                    currency=currency,
                    unit=unit,
                    shard=shard,
                    kind="hk_equity",
                    provider_symbol=hk_sym,
                    market_label=market_label,
                    category=category,
                )
            )
        elif channel == "离岸美股":
            specs.append(
                InstrumentSpec(
                    id=inst_id,
                    code=code,
                    name=name,
                    group=channel,
                    market=market,
                    currency=currency,
                    unit=unit,
                    shard=shard,
                    kind="us_equity",
                    provider_symbol=code.upper(),
                    fallback_symbol=code.lower(),
                    market_label=market_label,
                    category=category,
                )
            )
        elif channel == "爱尔兰UCITS":
            base = strip_lse_suffix(code)
            london_ticker = UCITS_LONDON_USD_TICKERS.get(base)
            if london_ticker:
                name = f"{name}（伦交所美元代码 {london_ticker}）"
            specs.append(
                InstrumentSpec(
                    id=inst_id,
                    code=code,
                    name=name,
                    group=channel,
                    market=market,
                    currency=currency,
                    unit=unit,
                    shard=shard,
                    kind="ucits_ft",
                    provider_symbol=base,
                    market_label=market_label,
                    category=category,
                    force_no_volume=True,
                )
            )
        else:
            cn_sym = route_cn_symbol(code, is_index=False)
            specs.append(
                InstrumentSpec(
                    id=inst_id,
                    code=code,
                    name=name,
                    group=channel,
                    market=market,
                    currency=currency,
                    unit=unit,
                    shard=shard,
                    kind="cn_equity",
                    provider_symbol=cn_sym,
                    market_label=market_label,
                    category=category,
                )
            )
    return specs


def load_stock_specs(dossiers_path: Path = DEEP_DOSSIERS_PATH) -> list[InstrumentSpec]:
    """Load all deep-dossier stock instruments from equity/state/deep_dossiers.json."""
    data = json.loads(dossiers_path.read_text(encoding="utf-8"))
    dossiers = data.get("dossiers", {})
    specs: list[InstrumentSpec] = []
    for dossier_key, entry in dossiers.items():
        market_slug = str(entry.get("market", "")).strip()
        code = str(entry.get("code", "")).strip()
        if not code and ":" in dossier_key:
            code = dossier_key.split(":", 1)[1].strip()
        name = str(entry.get("name", code)).strip()
        shard, market_label, currency, unit = STOCK_META_BY_MARKET.get(
            market_slug, ("stocks_a", "A股", "CNY", "元")
        )
        inst_id = f"stk_{code}"

        if market_slug == "a-share":
            cn_sym = route_cn_symbol(code, is_index=False)
            kind = "bj_sina" if cn_sym.startswith("bj") else "cn_equity"
            prov_sym = cn_sym
            fb_sym = cn_sym
        elif market_slug == "hk-stock":
            kind = "hk_equity"
            prov_sym = route_hk_symbol(code, is_index=False)
            fb_sym = prov_sym
        else:
            kind = "us_equity"
            prov_sym = code.upper()
            fb_sym = code.lower()

        specs.append(
            InstrumentSpec(
                id=inst_id,
                code=code,
                name=name,
                group=market_slug,
                market=market_slug,
                currency=currency,
                unit=unit,
                shard=shard,
                kind=kind,
                provider_symbol=prov_sym,
                fallback_symbol=fb_sym,
                market_label=market_label,
                dossier_key=dossier_key,
            )
        )
    return specs


# ---------------------------------------------------------------------------
# OHLCV Sanity Filtering, Normalization & Rounding
# ---------------------------------------------------------------------------

def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        try:
            f = float(val)
        except OverflowError:
            return None
    else:
        s = str(val).strip().replace(",", "")
        if not s or s.upper() in ("N/A", "NA", "NULL", "NONE", "-", "--"):
            return None
        try:
            f = float(s)
        except ValueError:
            return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _round_price(val: float, decimals_override: int | None = None) -> float:
    if decimals_override is not None:
        return round(val, decimals_override)
    abs_v = abs(val)
    if abs_v < 20.0:
        return round(val, 4)
    if abs_v < 1000.0:
        return round(val, 3)
    return round(val, 2)


def _round_volume(val: float) -> int | float:
    if val <= 0:
        return 0
    if val >= 100.0:
        return int(round(val))
    rounded = round(val, 2)
    if rounded == int(rounded):
        return int(rounded)
    return rounded


def normalize_date_mmddyyyy(raw: str) -> str | None:
    """Convert MM/DD/YYYY, YYYY-MM-DD[T| HH:MM:SS], or YYYYMMDD[HHMMSS] to ISO YYYY-MM-DD."""
    s = raw.strip().strip('"').strip("'")
    if not s:
        return None
    if DATE_ISO_RE.fullmatch(s):
        try:
            return date.fromisoformat(s).isoformat()
        except ValueError:
            return None
    if len(s) >= 10 and s[10:11] in ("T", " ") and DATE_ISO_RE.match(s[:10]):
        return normalize_date_mmddyyyy(s[:10])
    if len(s) in (8, 14) and s.isdigit():
        try:
            dt = datetime(int(s[:4]), int(s[4:6]), int(s[6:8]))
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            return None
    parts = s.split("/")
    if len(parts) == 3:
        m, d, y = parts
        if len(y) == 4 and m.isdigit() and d.isdigit():
            try:
                dt = datetime(int(y), int(m), int(d))
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                return None
    return None


def normalize_bar_units(
    raw_bars: list[list[Any]],
    *,
    price_divisor_if_gt: tuple[float, float] | None = None,
) -> list[list[Any]]:
    """Normalize OHLC unit mismatches (e.g. Sina COMEX copper HG cents/lb -> USD/lb).

    When `price_divisor_if_gt=(threshold, divisor)` is set, any bar whose close
    exceeds `threshold` has its OHLC values divided by `divisor`. Idempotent for
    bars already in target units (`close <= threshold`).
    """
    if not price_divisor_if_gt:
        return list(raw_bars)
    threshold, divisor = price_divisor_if_gt
    if divisor <= 0:
        return list(raw_bars)
    out: list[list[Any]] = []
    for row in raw_bars:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            out.append(row)
            continue
        o = _to_float(row[1])
        h = _to_float(row[2])
        l = _to_float(row[3])
        c = _to_float(row[4])
        if o is not None and h is not None and l is not None and c is not None and c > threshold:
            out.append([row[0], o / divisor, h / divisor, l / divisor, c / divisor, *list(row[5:])])
        else:
            out.append(list(row))
    return out


def sanitize_bars(
    raw_bars: list[list[Any]],
    *,
    bars_limit: int = DEFAULT_BARS,
    decimals_override: int | None = None,
    force_no_volume: bool = False,
    price_divisor_if_gt: tuple[float, float] | None = None,
    allow_nonpositive: bool = False,
    through_date: date | None = None,
    session_day: Callable[[str], bool] | None = None,
) -> list[list[Any]]:
    """Validate, deduplicate by ISO date, sort ascending, round, and slice to last N bars.

    Each input bar must already be ordered as [date_iso, open, high, low, close, volume].
    Drops bars where close <= 0, open <= 0, high <= 0, low <= 0 (unless allow_nonpositive=True,
    e.g. for TIPS real yields), raw high < low, invalid date, or NaN/Inf. Clamps slight
    intraday envelope anomalies where open/close lies outside [low, high] while raw high >= low.
    When given a through_date, exclude sessions after the Beijing generation day.
    """
    rows = normalize_bar_units(raw_bars, price_divisor_if_gt=price_divisor_if_gt)
    cutoff = through_date.isoformat() if through_date is not None else None
    by_date: dict[str, list[Any]] = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        date_iso = normalize_date_mmddyyyy(str(row[0]))
        if not date_iso or (cutoff is not None and date_iso > cutoff) or (session_day and not session_day(date_iso)):
            continue
        o = _to_float(row[1])
        h = _to_float(row[2])
        l = _to_float(row[3])
        c = _to_float(row[4])
        v = 0.0 if force_no_volume else (_to_float(row[5]) if len(row) > 5 else 0.0)
        if o is None or h is None or l is None or c is None:
            continue
        if not allow_nonpositive and (o <= 0 or h <= 0 or l <= 0 or c <= 0):
            continue
        if h < l:
            continue
        if v is None or v < 0:
            v = 0.0
        # Ensure strict candlestick envelope: low <= min(open, close) <= max(open, close) <= high
        h = max(h, o, c)
        l = min(l, o, c)
        prices = [_round_price(price, decimals_override) for price in (o, h, l, c)]
        if not allow_nonpositive and min(prices) <= 0:
            continue
        by_date[date_iso] = [date_iso, *prices, 0 if force_no_volume else _round_volume(v)]

    ordered = [by_date[d] for d in sorted(by_date.keys())]
    if bars_limit > 0 and len(ordered) > bars_limit:
        ordered = ordered[-bars_limit:]
    return ordered


# ---------------------------------------------------------------------------
# Provider Response Parsers (Pure functions — 100% offline unit-testable!)
# ---------------------------------------------------------------------------

def _extract_jsonp_payload(text: str) -> str:
    """Strip leading comment/callback wrapper and trailing ');' from JSONP."""
    s = text.strip()
    # Remove leading /* ... */ comments if any
    while s.startswith("/*"):
        end_c = s.find("*/")
        if end_c == -1:
            break
        s = s[end_c + 2 :].strip()
    # Find callback( ... )
    lparen = s.find("(")
    rparen = s.rfind(")")
    if lparen != -1 and rparen > lparen:
        return s[lparen + 1 : rparen].strip()
    return s


def parse_tencent_kline(raw_text: str, symbol_key: str | None = None) -> list[list[Any]]:
    """Parse Tencent newfqkline / hkfqkline / usfqkline JSON response.

    CRITICAL COLUMN ORDER: Tencent raw row is [date, open, close, high, low, volume, ...].
    Reorders to [date, open, high, low, close, volume].
    """
    return _tencent_kline_with_basis(raw_text, symbol_key)[0]


def _tencent_kline_with_basis(raw_text: str, symbol_key: str | None) -> tuple[list[list[Any]], str | None]:
    payload = json.loads(raw_text)
    if not isinstance(payload, dict) or payload.get("code") not in (0, "0", None):
        return [], None
    data = payload.get("data")
    if not isinstance(data, dict) or not data:
        return [], None
    entry = data.get(symbol_key) if symbol_key is not None else next(iter(data.values()))
    if not isinstance(entry, dict):
        return [], None
    adjusted = entry.get("qfqday")
    rows = adjusted or entry.get("day") or []
    if not isinstance(rows, list):
        return [], None
    out: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 5:
            continue
        date_s = str(row[0]).strip()
        o = row[1]
        c = row[2]
        h = row[3]
        l = row[4]
        v = row[5] if len(row) > 5 else 0
        out.append([date_s, o, h, l, c, v])
    return out, ("qfq" if adjusted else "unadjusted") if out else None


def parse_tencent_smartbox_us_suffix(raw_text: str, ticker: str) -> str | None:
    """Parse Tencent smartbox US hint response to extract exact .OQ / .N / .AM suffix."""
    target = ticker.strip().lower()
    if not target:
        return None
    m = re.search(r'v_hint\s*=\s*"([^"]*)"', raw_text)
    content = m.group(1) if m else raw_text
    if not content:
        return None
    candidates: list[str] = []
    for item in content.split("^"):
        parts = item.split("~")
        if len(parts) < 2:
            continue
        mkt = parts[0].strip().lower()
        sym = parts[1].strip().lower()
        if mkt != "us" or "." not in sym:
            continue
        base, suffix = sym.rsplit(".", 1)
        suf_up = suffix.upper()
        if base == target and suf_up in US_ALLOWED_SUFFIXES:
            candidates.append(suf_up)
    if candidates:
        return candidates[0]
    return None


def parse_sina_cn_kline(raw_text: str) -> list[list[Any]]:
    """Parse Sina CN_MarketData.getKLineData JSON array [{day, open, high, low, close, volume}]."""
    text = raw_text.strip()
    if not text or text == "null":
        return []
    rows = json.loads(text)
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append([
            r.get("day", ""),
            r.get("open"),
            r.get("high"),
            r.get("low"),
            r.get("close"),
            r.get("volume", 0),
        ])
    return out


def parse_sina_us_kline(raw_text: str) -> list[list[Any]]:
    """Parse Sina US_MinKService.getDailyK JSON array [{d, o, h, l, c, v}]."""
    text = raw_text.strip()
    if not text or text == "null":
        return []
    rows = json.loads(text)
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append([
            r.get("d", ""),
            r.get("o"),
            r.get("h"),
            r.get("l"),
            r.get("c"),
            r.get("v", 0),
        ])
    return out


def parse_sina_global_futures(raw_text: str) -> list[list[Any]]:
    """Parse Sina GlobalFuturesService JSONP [{date, open, high, low, close, volume}]."""
    inner = _extract_jsonp_payload(raw_text)
    if not inner or inner == "null":
        return []
    rows = json.loads(inner)
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append([
            r.get("date", ""),
            r.get("open"),
            r.get("high"),
            r.get("low"),
            r.get("close"),
            r.get("volume", 0),
        ])
    return out


def parse_sina_inner_futures(raw_text: str) -> list[list[Any]]:
    """Parse Sina InnerFuturesNewService JSONP [{d, o, h, l, c, v}]."""
    inner = _extract_jsonp_payload(raw_text)
    if not inner or inner == "null":
        return []
    rows = json.loads(inner)
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append([
            r.get("d", ""),
            r.get("o"),
            r.get("h"),
            r.get("l"),
            r.get("c"),
            r.get("v", 0),
        ])
    return out


def parse_sge_daily(raw_text: str) -> list[list[Any]]:
    """Parse SGE Dailyhq JSON {"time": [[date, open, close, low, high], ...]}.

    CRITICAL COLUMN ORDER: [date, open, close, low, high] -> [date, open, high, low, close, 0].
    """
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return []
    rows = payload.get("time") or []
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 5:
            continue
        date_s = str(row[0]).strip()
        o = row[1]
        c = row[2]
        l = row[3]
        h = row[4]
        out.append([date_s, o, h, l, c, 0])
    return out


def parse_sina_fx(raw_text: str) -> list[list[Any]]:
    """Parse Sina NewForexService.getDayKLine JSONP.

    CRITICAL COLUMN ORDER: pipe-separated "date,open,low,high,close"
    -> [date, open, high, low, close, 0].
    """
    inner = _extract_jsonp_payload(raw_text)
    if not inner or inner == "null":
        return []
    if inner.startswith('"') and inner.endswith('"'):
        data_str = json.loads(inner)
    else:
        data_str = inner.strip('"').strip("'")
    if not isinstance(data_str, str):
        return []
    out: list[list[Any]] = []
    for chunk in data_str.split("|"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = [p.strip() for p in chunk.split(",")]
        if len(parts) < 5:
            continue
        date_s, o, l, h, c = parts[0], parts[1], parts[2], parts[3], parts[4]
        out.append([date_s, o, h, l, c, 0])
    return out


def parse_sina_fx_quotes(raw_text: str) -> dict[str, list[Any]]:
    """Parse Sina hq.sinajs.cn FX batch quotes into {symbol: [date_iso, o, h, l, c, 0]}.

    Format: var hq_str_<sym>="HH:MM:SS,last,...,open,high,low,close,...,YYYY-MM-DD";
    Rolls late Friday NY prints after Beijing midnight (Sat < 06:30 CST) back to
    Friday's trading date and skips actual weekend bars.
    """
    out: dict[str, list[Any]] = {}
    for match in re.finditer(r'var\s+hq_str_([A-Za-z0-9_]+)\s*=\s*"([^"]*)";?', raw_text):
        sym, body = match.group(1), match.group(2).strip()
        if not body:
            continue
        parts = [p.strip() for p in body.split(",")]
        if len(parts) < 10:
            continue
        date_iso = normalize_date_mmddyyyy(parts[-1])
        if not date_iso:
            continue
        try:
            dt = datetime.strptime(date_iso, "%Y-%m-%d").date()
        except ValueError:
            continue
        time_str = parts[0]
        if dt.weekday() == 5 and re.match(r"^0[0-5]:|^06:[0-2]", time_str):
            dt = dt - timedelta(days=1)
            date_iso = dt.isoformat()
        elif dt.weekday() >= 5:
            continue
        o = _to_float(parts[5])
        h = _to_float(parts[6])
        l = _to_float(parts[7])
        c = _to_float(parts[8])
        if c is None or c <= 0:
            c = _to_float(parts[1])
        if o is None or h is None or l is None or c is None:
            continue
        if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
            continue
        out[sym] = [date_iso, o, h, l, c, 0]
    return out


def parse_cboe_vix_csv(raw_text: str) -> list[list[Any]]:
    """Parse CBOE VIX_History.csv (DATE,OPEN,HIGH,LOW,CLOSE; MM/DD/YYYY)."""
    out: list[list[Any]] = []
    reader = csv.DictReader(io.StringIO(raw_text.lstrip("\ufeff")))
    for row in reader:
        date_s = normalize_date_mmddyyyy(row.get("DATE", ""))
        if not date_s:
            continue
        out.append([
            date_s,
            row.get("OPEN"),
            row.get("HIGH"),
            row.get("LOW"),
            row.get("CLOSE"),
            0,
        ])
    return out


def parse_treasury_csv(
    raw_text: str,
    column_name: str,
    *,
    allow_nonpositive: bool = False,
) -> list[list[Any]]:
    """Parse US Treasury daily rates CSV for a specific tenor column.

    Synthesizes OHLC as [date, val, val, val, val, 0].
    """
    out: list[list[Any]] = []
    reader = csv.DictReader(io.StringIO(raw_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return out
    # Match column case-insensitively with whitespace stripped
    col_match: str | None = None
    target_norm = column_name.strip().lower()
    for fn in reader.fieldnames:
        if fn and fn.strip().strip('"').lower() == target_norm:
            col_match = fn
            break
    if col_match is None:
        return out
    date_col = reader.fieldnames[0]
    for row in reader:
        date_s = normalize_date_mmddyyyy(row.get(date_col, "") or "")
        if not date_s:
            continue
        val = _to_float(row.get(col_match))
        if val is None or (not allow_nonpositive and val <= 0):
            continue
        out.append([date_s, val, val, val, val, 0])
    return out


def treasury_observations(raw: str, tenor: str, fmt: str, *, real: bool):
    """Distinguish a valid empty feed, a new schema, and unusable tenor values."""
    if not raw.strip():
        return [], "empty_response"
    if fmt == "csv":
        header = next(csv.reader(io.StringIO(raw.lstrip("\ufeff"))), [])
        if not header or header[0].strip().lower() != "date" or tenor.lower() not in [h.strip().lower() for h in header]:
            return [], "schema_mismatch"
        rows = parse_treasury_csv(raw, tenor, allow_nonpositive=real)
        return rows, "ok" if rows else "no_observations"
    root = ET.fromstring(raw)
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        return [], "schema_mismatch"
    rows, recognized = [], False
    term = tenor.split()[0]
    field = f"TC_{term}YEAR" if real else f"BC_{term}YEAR"
    entries = root.findall("{*}entry")
    for entry in entries:
        props = entry.find(".//{*}properties")
        if props is None or props.find("{*}" + field) is None:
            continue
        recognized = True
        day = normalize_date_mmddyyyy(props.findtext("{*}NEW_DATE") or "")
        value = _to_float(props.findtext("{*}" + field))
        if day and value is not None and (real or value > 0):
            rows.append([day, value, value, value, value, 0])
    if entries and not recognized:
        return [], "schema_mismatch"
    return rows, "ok" if rows else "no_observations"


def parse_coinbase_candles(raw_text: str) -> list[list[Any]]:
    """Parse Coinbase Exchange daily candles JSON.

    CRITICAL COLUMN ORDER: descending [unix_ts, low, high, open, close, volume]
    -> [date_iso_utc, open, high, low, close, volume].
    """
    rows = json.loads(raw_text)
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            continue
        ts = _to_float(row[0])
        if ts is None or ts <= 0:
            continue
        date_iso = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        l, h, o, c, v = row[1], row[2], row[3], row[4], row[5]
        out.append([date_iso, o, h, l, c, v])
    return out


def parse_ft_batch_series(raw_text: str) -> dict[str, list[list[Any]]]:
    """Parse FT chartapi/series response into {label: [[date, o, h, l, c, 0], ...]}.

    FT may provide element-specific dates when listings have different calendars.
    Reject arrays without a one-to-one date mapping; never shift a price to another day.
    """
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return {}
    dates = payload.get("Dates") or []
    elements = payload.get("Elements") or []
    result: dict[str, list[list[Any]]] = {}
    for el in elements:
        if not isinstance(el, dict):
            continue
        label = str(el.get("Label", "")).strip().upper()
        if not label:
            continue
        comp: dict[str, list[Any]] = {}
        for cs in el.get("ComponentSeries") or []:
            if isinstance(cs, dict) and cs.get("Type"):
                comp[str(cs["Type"])] = cs.get("Values") or []
        closes = comp.get("Close") or []
        element_dates = el.get("Dates", dates)
        if not isinstance(element_dates, list) or not element_dates or len(closes) != len(element_dates):
            continue
        if label in FT_UCITS_XID_MAP:
            expected = {
                "ExchangeId": "LSE", "Currency": "USD",
                "DisplaySymbol": UCITS_LONDON_USD_TICKERS.get(label, label),
                "Symbol": FT_UCITS_XID_MAP[label],
            }
            if any(key in el and str(el[key]) != value for key, value in expected.items()):
                continue
        opens = comp.get("Open") or []
        highs = comp.get("High") or []
        lows = comp.get("Low") or []
        rows: list[list[Any]] = []
        for idx, raw_d in enumerate(element_dates):
            c = _to_float(closes[idx])
            if c is None or c <= 0:
                continue
            date_iso = normalize_date_mmddyyyy(str(raw_d))
            if not date_iso:
                continue
            o = _to_float(opens[idx]) if idx < len(opens) else None
            h = _to_float(highs[idx]) if idx < len(highs) else None
            l = _to_float(lows[idx]) if idx < len(lows) else None
            o = o if (o is not None and o > 0) else c
            h = h if (h is not None and h > 0) else c
            l = l if (l is not None and l > 0) else c
            rows.append([date_iso, o, h, l, c, 0])
        result[label] = rows
    return result


def parse_cnbc_harmony(raw_text: str) -> list[list[Any]]:
    """Parse CNBC harmony 1Y.json response payload['barData']['priceBars'].

    Each bar has tradeTime 'YYYYMMDD000000' and open/high/low/close/volume.
    """
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return []
    bar_data = payload.get("barData")
    if not isinstance(bar_data, dict):
        return []
    price_bars = bar_data.get("priceBars") or []
    if not isinstance(price_bars, list):
        return []
    out: list[list[Any]] = []
    for bar in price_bars:
        if not isinstance(bar, dict):
            continue
        date_iso = normalize_date_mmddyyyy(str(bar.get("tradeTime") or ""))
        if not date_iso:
            continue
        out.append([
            date_iso,
            bar.get("open"),
            bar.get("high"),
            bar.get("low"),
            bar.get("close"),
            bar.get("volume", 0),
        ])
    return out


def parse_cnbc_rest_quote(raw_text: str) -> dict[str, list[Any]]:
    """Parse CNBC batch restQuote JSON into {symbol: [date_iso, o, h, l, c, vol]}.

    Strictly enforces open > 0, high > 0, low > 0, last > 0, and high >= low
    to guard against pre-open / uninitialized OHLC=0 quotes.
    """
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return {}
    fqr = payload.get("FormattedQuoteResult")
    if not isinstance(fqr, dict):
        return {}
    quotes = fqr.get("FormattedQuote")
    if isinstance(quotes, dict):
        quotes = [quotes]
    if not isinstance(quotes, list):
        return {}
    out: dict[str, list[Any]] = {}
    for q in quotes:
        if not isinstance(q, dict):
            continue
        sym = str(q.get("symbol") or "").strip()
        if not sym:
            continue
        date_iso = normalize_date_mmddyyyy(str(q.get("last_time") or ""))
        if not date_iso:
            continue
        try:
            session = date.fromisoformat(date_iso)
            if session.weekday() >= 5 and not (sym in (".NSEI", "NIFTY") and ("in-stock", session) in SPECIAL_SESSIONS):
                continue
        except ValueError:
            continue
        o = _to_float(q.get("open"))
        h = _to_float(q.get("high"))
        l = _to_float(q.get("low"))
        c = _to_float(q.get("last"))
        if o is None or h is None or l is None or c is None:
            continue
        if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
            continue
        v = _to_float(q.get("volume"))
        if v is None or v < 0:
            v = 0.0
        out[sym] = [date_iso, o, h, l, c, v]
    return out


def merge_cnbc_t0_quote(
    hist_bars: list[list[Any]],
    quote_bar: list[Any] | None,
    *,
    allow_same_day: bool = False,
    cash_market: str | None = None,
) -> list[list[Any]]:
    """Splice live T-0 bar when OHLC > 0, high >= low, weekday date, and q_date > last_hist_date
    (or q_date == last_hist_date when allow_same_day=True, refreshing in place and preserving volume).
    Guards against pre-open phantom bars and flat zero-volume clones of prior close."""
    if not hist_bars or not quote_bar or len(quote_bar) < 5:
        return list(hist_bars)
    q_date = normalize_date_mmddyyyy(str(quote_bar[0]))
    if not q_date:
        return list(hist_bars)
    try:
        if date.fromisoformat(q_date).weekday() >= 5 and (cash_market, date.fromisoformat(q_date)) not in SPECIAL_SESSIONS:
            return list(hist_bars)
    except ValueError:
        return list(hist_bars)
    if cash_market and cash_market in CASH_QUOTE_SESSIONS and cash_market in CASH_REGULAR_OPENS:
        local_now = datetime.now(ZoneInfo(CASH_QUOTE_SESSIONS[cash_market][0]))
        local_today = local_now.date().isoformat()
        if q_date > local_today or (q_date == local_today and local_now.time() < CASH_REGULAR_OPENS[cash_market]):
            return list(hist_bars)
    o = _to_float(quote_bar[1])
    h = _to_float(quote_bar[2])
    l = _to_float(quote_bar[3])
    c = _to_float(quote_bar[4])
    if o is None or h is None or l is None or c is None:
        return list(hist_bars)
    if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
        return list(hist_bars)
    hist_dates = [
        d for d in (normalize_date_mmddyyyy(str(b[0])) for b in hist_bars if isinstance(b, (list, tuple)) and b)
        if d
    ]
    if not hist_dates:
        return list(hist_bars)
    last_hist_date = max(hist_dates)
    if q_date < last_hist_date or (q_date == last_hist_date and not allow_same_day):
        return list(hist_bars)
    v = _to_float(quote_bar[5]) if len(quote_bar) > 5 else 0.0
    if v is None or v < 0:
        v = 0.0
    if q_date > last_hist_date and v == 0.0 and o == h == l == c:
        last_close = _to_float(hist_bars[-1][4]) if len(hist_bars[-1]) >= 5 else None
        if last_close is not None and abs(c - last_close) <= 1e-6:
            return list(hist_bars)
    if q_date == last_hist_date:
        replaced = False
        out: list[list[Any]] = []
        for bar in hist_bars:
            b_date = normalize_date_mmddyyyy(str(bar[0])) if isinstance(bar, (list, tuple)) and bar else None
            if b_date == q_date and not replaced:
                old_v = _to_float(bar[5]) if isinstance(bar, (list, tuple)) and len(bar) > 5 else 0.0
                eff_v = old_v if (v == 0.0 and old_v is not None and old_v > 0) else v
                out.append([q_date, o, h, l, c, eff_v])
                replaced = True
            elif b_date == q_date:
                continue
            else:
                out.append(list(bar) if isinstance(bar, (list, tuple)) else bar)
        return out
    return list(hist_bars) + [[q_date, o, h, l, c, v]]


def parse_eastmoney_cgb(raw_text: str, column_name: str) -> list[list[Any]]:
    """Parse Eastmoney RPTA_WEB_TREASURYYIELD JSON for a specific CGB yield column.

    Skips rows where the target column is null/invalid and synthesizes [date, y, y, y, y, 0].
    """
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return []
    result = payload.get("result")
    if not isinstance(result, dict):
        return []
    rows = result.get("data") or []
    if not isinstance(rows, list):
        return []
    out: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        date_iso = normalize_date_mmddyyyy(str(row.get("SOLAR_DATE") or ""))
        if not date_iso:
            continue
        y = _to_float(row.get(column_name))
        if y is None or y <= 0:
            continue
        out.append([date_iso, y, y, y, y, 0])
    return out


def parse_csindex_perf(raw_text: str, index_code: str | None = None) -> list[list[Any]]:
    """Parse CSIndex index-perf JSON response into OHLCV bars.

    Supports both full OHLCV indices (e.g. 932047) and close-only indices (e.g. 932006)
    where open/high/low are null -> synthesized as [date, close, close, close, close, vol].
    """
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data") or []
    if not isinstance(rows, list):
        return []
    if index_code is not None and any(not isinstance(row, dict) or str(row.get("indexCode")) != index_code for row in rows):
        return []
    out: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        date_iso = normalize_date_mmddyyyy(str(row.get("tradeDate") or ""))
        if not date_iso:
            continue
        c = _to_float(row.get("close"))
        if c is None or c <= 0:
            continue
        o = _to_float(row.get("open"))
        h = _to_float(row.get("high"))
        l = _to_float(row.get("low"))
        o = o if (o is not None and o > 0) else c
        h = h if (h is not None and h > 0) else c
        l = l if (l is not None and l > 0) else c
        vol = _to_float(row.get("tradingVol"))
        if vol is None or vol < 0:
            vol = 0.0
        out.append([date_iso, o, h, l, c, vol])
    return out


# ---------------------------------------------------------------------------
# HTTP Client with Per-Host Semaphores & Jittered Retries
# ---------------------------------------------------------------------------

class RateLimitedHttpClient:
    """Thread-safe stdlib HTTP client with per-host concurrency semaphores and retries."""

    def __init__(
        self,
        *,
        timeout: int = HTTP_TIMEOUT_SEC,
        retries: int = HTTP_RETRIES,
        opener: Callable[..., Any] | None = None,
        deadline: float | None = None,
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self.deadline = deadline
        self._opener = opener or urllib.request.urlopen
        self._semaphores: dict[str, threading.Semaphore] = {
            "tencent": threading.Semaphore(8),
            "sina": threading.Semaphore(4),
            "cnbc": threading.Semaphore(4),
            "eastmoney": threading.Semaphore(2),
            "csindex": threading.Semaphore(1),
            "ft": threading.Semaphore(1),
            "treasury": threading.Semaphore(2),
            "sge": threading.Semaphore(2),
            "cboe": threading.Semaphore(2),
            "coinbase": threading.Semaphore(2),
            "default": threading.Semaphore(4),
        }

    def _bucket_for_url(self, url: str) -> str:
        host = urllib.parse.urlsplit(url).netloc.lower()
        if "gtimg.cn" in host or "finance.qq.com" in host:
            return "tencent"
        if "sina.com.cn" in host or "sinajs.cn" in host:
            return "sina"
        if "cnbc.com" in host:
            return "cnbc"
        if "eastmoney.com" in host:
            return "eastmoney"
        if "csindex.com.cn" in host:
            return "csindex"
        if "ft.com" in host:
            return "ft"
        if "treasury.gov" in host:
            return "treasury"
        if "sge.com.cn" in host:
            return "sge"
        if "cboe.com" in host:
            return "cboe"
        if "coinbase.com" in host:
            return "coinbase"
        return "default"

    @staticmethod
    def _time_left(deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("K-line provider request exceeded its time budget")
        return remaining

    def _read_response(self, response, deadline: float) -> bytes:
        declared = response.headers.get("Content-Length")
        expected = int(declared) if declared and re.fullmatch(r"[0-9]{1,10}", declared) else None
        if declared is not None and (expected is None or expected > MAX_PROVIDER_RESPONSE_BYTES):
            raise OSError("K-line provider response has an invalid or oversized Content-Length")
        data = bytearray()
        while True:
            self._time_left(deadline)
            chunk = response.read1(min(64 * 1024, MAX_PROVIDER_RESPONSE_BYTES + 1 - len(data)))
            self._time_left(deadline)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_PROVIDER_RESPONSE_BYTES:
                raise OSError("K-line provider response exceeds the maximum size")
        if expected is not None and len(data) != expected:
            raise IncompleteRead(bytes(data), max(0, expected - len(data)))
        return bytes(data)

    def request_text(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        encoding: str = "utf-8",
    ) -> str:
        req_headers = {"User-Agent": USER_AGENT}
        if headers:
            req_headers.update(headers)
        if is_sec_host(url):
            req_headers = enforce_sec_headers(url, req_headers)
        sem = self._semaphores[self._bucket_for_url(url)]
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                queue_wait = self._time_left(self.deadline) if self.deadline is not None else None
                if not sem.acquire(timeout=queue_wait):
                    raise TimeoutError("K-line refresh exceeded its budget while waiting for a provider")
                try:
                    deadline = time.monotonic() + self.timeout
                    if self.deadline is not None:
                        deadline = min(deadline, self.deadline)
                    req = urllib.request.Request(url, data=data, headers=req_headers)
                    is_https = urllib.parse.urlparse(url).scheme.lower() == "https"
                    ctx = build_ssl_context() if is_https else None
                    try:
                        with call_opener(
                            self._opener,
                            req,
                            timeout=self._time_left(deadline),
                            context=ctx,
                        ) as resp:
                            raw = self._read_response(resp, deadline)
                    except (urllib.error.URLError, ssl.SSLError, OSError) as tls_exc:
                        if not should_curl_fallback(url, req.get_method(), tls_exc):
                            raise
                        try:
                            raw = curl_read(
                                req,
                                timeout=self._time_left(deadline),
                                max_bytes=MAX_PROVIDER_RESPONSE_BYTES,
                                follow_redirects=True,
                                cause=tls_exc,
                            )
                        except FileNotFoundError:
                            raise tls_exc from None
                finally:
                    sem.release()
                try:
                    return raw.decode(encoding)
                except UnicodeDecodeError:
                    return raw.decode("utf-8" if encoding != "utf-8" else "gbk", errors="replace")
            except urllib.error.HTTPError as exc:
                last_err = exc
                # Do not retry deterministic client/not-implemented errors
                if exc.code in (400, 401, 403, 404, 405, 501):
                    raise
            except (urllib.error.URLError, TimeoutError, OSError, IncompleteRead) as exc:
                last_err = exc
            if attempt < self.retries:
                delay = 0.35 * (2**attempt) + random.uniform(0.05, 0.25)
                if self.deadline is not None and self._time_left(self.deadline) <= delay:
                    break
                time.sleep(delay)
        assert last_err is not None
        raise last_err


# ---------------------------------------------------------------------------
# US Ticker Suffix Cache
# ---------------------------------------------------------------------------

class UsSuffixCache:
    """Persistent thread-safe cache mapping US ticker -> Tencent suffix (OQ/N/AM)."""

    def __init__(self, path: Path = US_SUFFIX_CACHE_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._dirty = False
        self._data: dict[str, str] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw_map = loaded.get("suffixes", loaded)
                    if isinstance(raw_map, dict):
                        for k, v in raw_map.items():
                            if isinstance(k, str) and isinstance(v, str) and v.upper() in US_ALLOWED_SUFFIXES:
                                self._data[k.upper()] = v.upper()
            except (OSError, json.JSONDecodeError):
                pass

    def get(self, ticker: str) -> str | None:
        with self._lock:
            return self._data.get(ticker.upper())

    def set(self, ticker: str, suffix: str) -> None:
        suf = suffix.upper()
        if suf not in US_ALLOWED_SUFFIXES:
            return
        key = ticker.upper()
        with self._lock:
            if self._data.get(key) != suf:
                self._data[key] = suf
                self._dirty = True

    def save_if_dirty(self) -> bool:
        with self._lock:
            if not self._dirty:
                return False
            payload = {
                "schema_version": SCHEMA_VERSION,
                "updated_at_cst": datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                "count": len(self._data),
                "suffixes": dict(sorted(self._data.items())),
            }
            atomic_write_json(self.path, payload, compact=False)
            self._dirty = False
            return True


# ---------------------------------------------------------------------------
# Atomic File I/O & Stale-While-Error Cache Merge
# ---------------------------------------------------------------------------

def atomic_write_json(path: Path, payload: Any, *, compact: bool = True) -> int:
    """Atomically write JSON with 0o644 permissions and return byte size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    encoded = text.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return len(encoded)


def _existing_shard_series(content: bytes | None) -> dict[str, dict[str, Any]]:
    """Decode the snapshotted series used for stale-while-error preservation."""
    if content is None:
        return {}
    try:
        data = json.loads(content)
        series = data.get("series") if isinstance(data, dict) else None
        if isinstance(series, dict):
            return series
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    return {}


def bar_close_change(bars: list[list[Any]]) -> tuple[float | None, float | None]:
    """Derive the previous close and the published change from accepted candles."""
    if len(bars) < 2:
        return None, None
    previous_close = bars[-2][4]
    change = round((bars[-1][4] - previous_close) / previous_close * 100.0, 2) if previous_close > 0 else None
    return previous_close, change


def parse_yahoo_chart_bars(
    raw_text: str,
    *,
    expected_symbol: str,
    expected_currency: str,
    expected_timezone: str | None = None,
) -> list[list[Any]]:
    """Parse Yahoo v8/finance/chart JSON into [date_iso, open, high, low, close, volume] rows."""
    payload = json.loads(raw_text)
    results = (payload.get("chart") or {}).get("result") or []
    if not results or not isinstance(results[0], dict):
        return []
    item = results[0]
    meta = item.get("meta") or {}
    if str(meta.get("symbol") or "").upper() != expected_symbol.upper():
        return []
    if str(meta.get("currency") or "").upper() != expected_currency.upper():
        return []
    tz_name = str(meta.get("exchangeTimezoneName") or "")
    if expected_timezone and tz_name != expected_timezone:
        return []
    try:
        tz = ZoneInfo(tz_name) if tz_name else timezone.utc
    except Exception:
        return []
    timestamps = item.get("timestamp") or []
    quotes = (item.get("indicators") or {}).get("quote") or []
    if not quotes or not isinstance(quotes[0], dict):
        return []
    q = quotes[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    vols = q.get("volume") or []
    if not timestamps or len(timestamps) != len(closes):
        return []
    out: list[list[Any]] = []
    for idx, ts in enumerate(timestamps):
        c = closes[idx]
        if c is None:
            continue
        day_iso = datetime.fromtimestamp(ts, tz).date().isoformat()
        o = opens[idx] if idx < len(opens) and opens[idx] is not None else c
        h = highs[idx] if idx < len(highs) and highs[idx] is not None else c
        l = lows[idx] if idx < len(lows) and lows[idx] is not None else c
        v = vols[idx] if idx < len(vols) and vols[idx] is not None else 0
        out.append([day_iso, o, h, l, c, v])
    return out


def build_series_record(
    spec: InstrumentSpec,
    bars: list[list[Any]],
    *,
    provider: str,
    stale: bool = False,
    price_adjustment: str | None = None,
    repaired_gaps: list[str] | None = None,
) -> dict[str, Any]:
    """Assemble standardized series record for shard JSON."""
    has_volume = False if spec.force_no_volume else any((b[5] or 0) > 0 for b in bars)
    latest_date = bars[-1][0] if bars else ""
    latest_close = bars[-1][4] if bars else None
    prev_close, change_pct = bar_close_change(bars)

    rec: dict[str, Any] = {
        "id": spec.id,
        "code": spec.code,
        "name": spec.name,
        "group": spec.group,
        "market": spec.market,
        "currency": spec.currency,
        "unit": spec.unit,
        "provider": provider,
        "has_volume": has_volume,
        "latest_date": latest_date,
        "latest_close": latest_close,
        "prev_close": prev_close,
        "change_pct": change_pct,
        "bars_count": len(bars),
        "stale": stale,
        "bars": bars,
    }
    if spec.market_label:
        rec["market_label"] = spec.market_label
    if spec.category:
        rec["category"] = spec.category
    if spec.dossier_key:
        rec["dossier_key"] = spec.dossier_key
    if price_adjustment is not None:
        rec["price_adjustment"] = price_adjustment
    if repaired_gaps:
        rec["repaired_gaps"] = list(repaired_gaps)
    return rec


def catalog_entry_from_series(rec: dict[str, Any], shard: str) -> dict[str, Any]:
    """Extract lightweight manifest catalog entry (without full bars array)."""
    entry: dict[str, Any] = {
        "id": rec["id"],
        "code": rec["code"],
        "name": rec["name"],
        "group": rec["group"],
        "market": rec["market"],
        "currency": rec["currency"],
        "unit": rec["unit"],
        "shard": shard,
        "provider": rec["provider"],
        "has_volume": rec["has_volume"],
        "latest_date": rec["latest_date"],
        "latest_close": rec["latest_close"],
        "prev_close": rec["prev_close"],
        "change_pct": rec["change_pct"],
        "bars_count": rec["bars_count"],
        "stale": rec.get("stale", False),
    }
    if rec.get("market_label"):
        entry["market_label"] = rec["market_label"]
    if rec.get("category"):
        entry["category"] = rec["category"]
    if rec.get("dossier_key"):
        entry["dossier_key"] = rec["dossier_key"]
    if rec.get("price_adjustment"):
        entry["price_adjustment"] = rec["price_adjustment"]
    if rec.get("repaired_gaps"):
        entry["repaired_gaps"] = list(rec["repaired_gaps"])
    return entry


def _try_splice_isolated_gaps(
    fetched_bars: list[list[Any]],
    cached_bars: list[list[Any]],
    *,
    bars_limit: int,
    max_gap_days: int = 3,
    protected_tail_sessions: int = 10,
    max_jump_ratio: float = 0.15,
) -> tuple[list[list[Any]] | None, list[str]]:
    """Splice verified cached bars for isolated historical gaps strictly older than the last 10 sessions.

    Fail-closed whenever:
      - more than `max_gap_days` cached sessions are missing,
      - any missing session falls within the most recent `protected_tail_sessions` live sessions,
      - any spliced bar shows a >= `max_jump_ratio` (15%) close-to-close discontinuity with neighbors.
    """
    first_live_day = fetched_bars[0][0]
    live_days = {bar[0] for bar in fetched_bars}
    missing_cached = [
        bar for bar in cached_bars if bar[0] >= first_live_day and bar[0] not in live_days
    ]
    if not missing_cached:
        return fetched_bars, []
    if len(missing_cached) > max_gap_days or len(fetched_bars) <= protected_tail_sessions:
        return None, [bar[0] for bar in missing_cached]
    protected_cutoff = fetched_bars[-protected_tail_sessions][0]
    if any(bar[0] >= protected_cutoff for bar in missing_cached):
        return None, [bar[0] for bar in missing_cached]

    missing_day_set = {bar[0] for bar in missing_cached}
    candidate = sorted([*fetched_bars, *missing_cached], key=lambda b: b[0])
    for idx, bar in enumerate(candidate):
        if bar[0] not in missing_day_set:
            continue
        spliced_close = _to_float(bar[4])
        if spliced_close is None or spliced_close <= 0:
            return None, [b[0] for b in missing_cached]
        for nb_idx in (idx - 1, idx + 1):
            if 0 <= nb_idx < len(candidate):
                nb_close = _to_float(candidate[nb_idx][4])
                if nb_close is None or nb_close <= 0:
                    return None, [b[0] for b in missing_cached]
                if abs(spliced_close - nb_close) / nb_close >= max_jump_ratio:
                    return None, [b[0] for b in missing_cached]

    if bars_limit > 0 and len(candidate) > bars_limit:
        candidate = candidate[-bars_limit:]
    kept_days = {bar[0] for bar in candidate}
    repaired = [bar[0] for bar in missing_cached if bar[0] in kept_days]
    return candidate, repaired


def merge_with_stale_cache(
    spec: InstrumentSpec,
    fetched_bars: list[list[Any]] | None,
    provider: str | None,
    error_reason: str | None,
    cached_entry: dict[str, Any] | None,
    *,
    bars_limit: int,
    through_date: date | None = None,
    cash_day_allowed: Callable[[str, str], bool] | None = None,
    price_adjustment: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Preserve prior candles when a live response fails, regresses or loses history."""
    cached_bars = []
    cached_provider = "cached"
    repaired_gaps: list[str] = []
    market = cash_kline_market(spec)
    allowed = cash_day_allowed or cash_bar_day_filter()
    session_day = (lambda day: allowed(market, day)) if market else None
    if session_day is not None and fetched_bars:
        fetched_bars = [bar for bar in fetched_bars if session_day(bar[0])]
        if not fetched_bars:
            error_reason = "live response contains no cash-market trading dates"
    if spec.kind == "ucits_ft":
        allowed_ucits = {"ft_chartapi"}
        if spec.provider_symbol in UCITS_YAHOO_FALLBACK_SYMBOLS:
            allowed_ucits.add("yahoo_lse_usd")
        if fetched_bars and provider not in allowed_ucits:
            error_reason = "UCITS data does not identify the configured exchange listing feed"
            fetched_bars = None
        if cached_entry and cached_entry.get("provider") not in allowed_ucits:
            cached_entry = None
    if cached_entry and isinstance(cached_entry.get("bars"), list) and cached_entry["bars"]:
        cached_bars = sanitize_bars(
            cached_entry["bars"],
            bars_limit=bars_limit,
            decimals_override=spec.decimals_override,
            force_no_volume=spec.force_no_volume,
            price_divisor_if_gt=spec.price_divisor_if_gt,
            allow_nonpositive=spec.allow_nonpositive,
            through_date=through_date,
            session_day=session_day,
        )
        cached_provider = str(cached_entry.get("provider", "cached"))

    if fetched_bars and cached_bars and fetched_bars[-1][0] < cached_bars[-1][0]:
        error_reason = f"live bars through {fetched_bars[-1][0]} predate cached bars through {cached_bars[-1][0]}"
        fetched_bars = None
    if fetched_bars and cached_bars:
        spliced, gap_days = _try_splice_isolated_gaps(
            fetched_bars, cached_bars, bars_limit=bars_limit
        )
        if spliced is None:
            error_reason = f"live response omits cached trading day {gap_days[0]} within the reported history"
            fetched_bars = None
        else:
            fetched_bars = spliced
            repaired_gaps = gap_days
    if fetched_bars and len(fetched_bars) < len(cached_bars):
        error_reason = f"live response has {len(fetched_bars)} bars, fewer than the {len(cached_bars)} valid cached bars"
        fetched_bars = None
    if fetched_bars:
        rec = build_series_record(
            spec,
            fetched_bars,
            provider=provider or "unknown",
            price_adjustment=price_adjustment,
            repaired_gaps=repaired_gaps or None,
        )
        return rec, None

    if cached_bars:
        rec = build_series_record(spec, cached_bars, provider=cached_provider, stale=True,
                                  price_adjustment=cached_entry.get("price_adjustment"))
        failure = {
            "id": spec.id,
            "code": spec.code,
            "shard": spec.shard,
            "reason": error_reason or "empty live response",
            "used_stale_cache": True,
        }
        return rec, failure

    failure = {
        "id": spec.id,
        "code": spec.code,
        "shard": spec.shard,
        "reason": error_reason or "empty live response",
        "used_stale_cache": False,
    }
    return None, failure


# ---------------------------------------------------------------------------
# Provider Fetch Engine
# ---------------------------------------------------------------------------

class KlineFetcher:
    """Orchestrates batch and per-instrument live K-line fetching across providers."""

    def __init__(
        self,
        http: RateLimitedHttpClient,
        us_cache: UsSuffixCache,
        *,
        bars_limit: int = DEFAULT_BARS,
        ref_year: int | None = None,
        cash_day_allowed: Callable[[str, str], bool] | None = None,
    ) -> None:
        self.http = http
        self.us_cache = us_cache
        self.bars_limit = bars_limit
        self.ref_year = ref_year or datetime.now(CST).year
        self.cash_day_allowed = cash_day_allowed or cash_bar_day_filter(london_cutoff=datetime.now(CST).isoformat())
        self._ft_cache: dict[str, list[list[Any]]] | None = None
        self._ft_index_cache: dict[str, list[list[Any]]] | None = None
        self._cnbc_quote_cache: dict[str, list[Any]] = {}
        self._sina_fx_quote_cache: dict[str, list[Any]] = {}
        self._eastmoney_cgb_cache: str | None = None
        self._treasury_responses = {}
        self.treasury_attempts = {}
        self.price_adjustments = {}
        self._batch_lock = threading.Lock()
        self._ft_index_lock = threading.Lock()
        self._cgb_lock = threading.Lock()
        self._treasury_lock = threading.Lock()

    # --- Batch pre-fetchers ---

    def _fetch_ft_elements(
        self,
        base_codes: list[str],
        xid_map: dict[str, str] | None = None,
    ) -> dict[str, list[list[Any]]]:
        mapping = xid_map if xid_map is not None else FT_UCITS_XID_MAP
        elements = []
        for bc in base_codes:
            xid = mapping.get(bc)
            if xid:
                elements.append({"Label": bc, "Type": "price", "Symbol": xid})
        if not elements:
            return {}
        cal_days = max(240, int(self.bars_limit * 1.65) + 30)
        payload = {
            "days": cal_days,
            "dataNormalized": False,
            "dataPeriod": "Day",
            "dataInterval": 1,
            "realtime": False,
            "yFormat": "0.###",
            "timeServiceFormat": "JSON",
            "returnDateType": "ISO8601",
            "elements": elements,
        }
        raw = self.http.request_text(
            "https://markets.ft.com/data/chartapi/series",
            headers={
                "Content-Type": "application/json",
                "Origin": "https://markets.ft.com",
                "Referer": "https://markets.ft.com/",
            },
            data=json.dumps(payload).encode("utf-8"),
        )
        return parse_ft_batch_series(raw)

    def _fetch_yahoo_lse_usd(self, yahoo_symbol: str, currency: str) -> list[list[Any]]:
        """Secondary fallback for allowlisted LSE USD UCITS counters (e.g. EQQU.L for etf_EQQQ)."""
        now_utc = datetime.now(timezone.utc)
        start_utc = now_utc - timedelta(days=max(260, int(self.bars_limit * 1.65) + 30))
        end_utc = now_utc + timedelta(days=2)
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yahoo_symbol)}"
            f"?period1={int(start_utc.timestamp())}&period2={int(end_utc.timestamp())}&interval=1d"
        )
        raw = self.http.request_text(url, headers={"Accept": "application/json"})
        return parse_yahoo_chart_bars(
            raw,
            expected_symbol=yahoo_symbol,
            expected_currency=currency,
            expected_timezone="Europe/London",
        )

    def prefetch_ft_ucits(
        self, base_codes: list[str], prior_days: dict[str, set[str]] | None = None,
    ) -> dict[str, list[list[Any]]]:
        """Retry the exact listing when a batch omits previously observed sessions."""
        try:
            parsed = self._fetch_ft_elements(base_codes, xid_map=FT_UCITS_XID_MAP)
        except Exception:
            return {}
        for bc in base_codes:
            rows = parsed.get(bc, [])
            days = {row[0] for row in rows}
            prior = (prior_days or {}).get(bc, set())
            missing = False
            if days and prior:
                first, last = min(days), max(days)
                missing = any(first <= day <= last and day not in days for day in prior)
            if bc in FT_UCITS_XID_MAP and (not rows or missing):
                try:
                    single = self._fetch_ft_elements([bc], xid_map=FT_UCITS_XID_MAP)
                    if bc in single and single[bc]:
                        parsed[bc] = single[bc]
                except Exception:
                    break
        with self._batch_lock:
            self._ft_cache = parsed
        return parsed

    def _get_ft_index_fallback(self) -> dict[str, list[list[Any]]]:
        """Lazily batch POST FT chartapi/series for CNBC index fallback XIDs."""
        with self._ft_index_lock:
            if self._ft_index_cache is not None:
                return self._ft_index_cache
            keys = list(FT_INDEX_XID_MAP.keys())
            try:
                parsed = self._fetch_ft_elements(keys, xid_map=FT_INDEX_XID_MAP)
            except Exception:
                self._ft_index_cache = {}
                return self._ft_index_cache
            for k in keys:
                if k not in parsed:
                    try:
                        single = self._fetch_ft_elements([k], xid_map=FT_INDEX_XID_MAP)
                        if k in single and single[k]:
                            parsed[k] = single[k]
                    except Exception:
                        break
            self._ft_index_cache = parsed
            return parsed

    def prefetch_cnbc_quotes(self, symbols: list[str]) -> dict[str, list[Any]]:
        """Optional single batch restQuote request for T-0 live CNBC index bar append."""
        uniq = list(dict.fromkeys(s for s in symbols if s))
        if not uniq:
            return {}
        joined = "|".join(uniq)
        url = (
            "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
            f"?symbols={urllib.parse.quote(joined, safe='')}"
            "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json&events=1"
        )
        try:
            raw = self.http.request_text(url, headers={"Accept": "application/json"})
            parsed = parse_cnbc_rest_quote(raw)
        except Exception:
            parsed = {}
        with self._batch_lock:
            self._cnbc_quote_cache = parsed
        return parsed

    def prefetch_sina_fx_quotes(self, symbols: list[str]) -> dict[str, list[Any]]:
        """Optional single batch hq.sinajs.cn request for T-0 live FX bar append."""
        uniq = list(dict.fromkeys(s for s in symbols if s))
        if not uniq:
            return {}
        joined = ",".join(uniq)
        url = f"https://hq.sinajs.cn/list={urllib.parse.quote(joined, safe=',')}"
        try:
            raw = self.http.request_text(url, headers={"Referer": SINA_REFERER}, encoding="gbk")
            parsed = parse_sina_fx_quotes(raw)
        except Exception:
            parsed = {}
        with self._batch_lock:
            self._sina_fx_quote_cache = parsed
        return parsed

    def _get_eastmoney_cgb_raw(self) -> str:
        """Fetch Eastmoney RPTA_WEB_TREASURYYIELD once and cache for all CGB tenors."""
        with self._cgb_lock:
            if self._eastmoney_cgb_cache is not None:
                return self._eastmoney_cgb_cache
            raw = self.http.request_text(
                EASTMONEY_CGB_URL,
                headers={"Referer": "https://data.eastmoney.com/", "Accept": "application/json"},
            )
            self._eastmoney_cgb_cache = raw
            return raw

    def prefetch_eastmoney_cgb(self) -> str:
        """Batch pre-fetch China Government Bond yield curve table in a single request."""
        try:
            return self._get_eastmoney_cgb_raw()
        except Exception:
            return ""

    def _treasury_response(self, url):
        # One request per curve, format, and year shared by all tenors.
        with self._treasury_lock:
            if url not in self._treasury_responses:
                raw = ""
                try:
                    raw = self.http.request_text(url)
                    meta = {"status": "ok", "http_status": 200}
                except urllib.error.HTTPError as exc:
                    meta = {"status": "http_error", "http_status": exc.code}
                except (OSError, TimeoutError, IncompleteRead) as exc:
                    meta = {"status": "transport_error", "error": type(exc).__name__}
                meta.update(url=url, completed_at=datetime.now(CST).isoformat())
                if raw:
                    meta["decoded_text_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                self._treasury_responses[url] = raw, meta
            return self._treasury_responses[url]

    def _treasury_bars(self, spec):
        curve = "daily_treasury_real_yield_curve" if spec.kind == "treasury_real" else "daily_treasury_yield_curve"
        archive = "par-real-yield-curve-rates" if spec.kind == "treasury_real" else "par-yield-curve-rates"
        base = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"
        combined, attempts = [], []
        provider = None
        for year in (self.ref_year, self.ref_year - 1):
            # https://home.treasury.gov/treasury-daily-interest-rate-xml-feed
            endpoints = (
                ("csv", f"{base}/daily-treasury-rate-archives/{archive}-{year}.csv"),
                ("csv", f"{base}/daily-treasury-rates.csv/{year}/all?type={curve}&field_tdr_date_value={year}&page&_format=csv"),
                ("xml", f"{base}/pages/xml?data={curve}&field_tdr_date_value={year}"),
            )
            for fmt, url in endpoints:
                raw, transport = self._treasury_response(url)
                receipt = {**transport, "format": fmt, "year": year, "tenor": spec.provider_symbol, "parsed_rows": 0}
                attempts.append(receipt)
                if transport["status"] != "ok":
                    continue
                try:
                    rows, status = treasury_observations(raw, spec.provider_symbol, fmt, real=spec.kind == "treasury_real")
                except (ValueError, ET.ParseError, csv.Error):
                    rows, status = [], "parse_error"
                rows = [row for row in rows if row[0].startswith(f"{year}-")]
                receipt.update(status=status if not rows else "ok", parsed_rows=len(rows))
                if not rows and status == "ok":
                    receipt["status"] = "no_rows_for_year"
                if rows:
                    provider = provider or f"us_treasury_{fmt}"
                    combined.extend(rows)
                    break
            if len(combined) >= self.bars_limit + 5:
                break
        self.treasury_attempts[spec.id] = attempts
        return combined, provider

    # --- Individual provider callers ---

    def _fetch_tencent_cn(self, sym: str) -> tuple[list[list[Any]], str, str | None]:
        urls = [
            (
                "tencent_newfqkline",
                f"https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={sym},day,,,{self.bars_limit},qfq",
            ),
            (
                "tencent_proxy_newfqkline",
                f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{self.bars_limit},qfq",
            ),
        ]
        last_err: Exception | None = None
        for prov, url in urls:
            try:
                raw = self.http.request_text(url)
                bars, basis = _tencent_kline_with_basis(raw, sym)
                if bars:
                    return bars, prov, basis
            except Exception as exc:
                last_err = exc
        if last_err is not None:
            raise last_err
        return [], "tencent_newfqkline", None

    def _fetch_sina_cn(self, sym: str) -> tuple[list[list[Any]], str]:
        url = (
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen={self.bars_limit}"
        )
        raw = self.http.request_text(url, headers={"Referer": SINA_REFERER}, encoding="gbk")
        return parse_sina_cn_kline(raw), "sina_cn_kline"

    def _fetch_tencent_hk(self, sym: str) -> tuple[list[list[Any]], str, str | None]:
        urls = [
            (
                "tencent_hkfqkline",
                f"https://web.ifzq.gtimg.cn/appstock/app/hkfqkline/get?param={sym},day,,,{self.bars_limit},qfq",
            ),
            (
                "tencent_proxy_newfqkline",
                f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{self.bars_limit},qfq",
            ),
        ]
        last_err: Exception | None = None
        for prov, url in urls:
            try:
                raw = self.http.request_text(url)
                bars, basis = _tencent_kline_with_basis(raw, sym)
                if bars:
                    return bars, prov, basis
            except Exception as exc:
                last_err = exc
        if last_err is not None:
            raise last_err
        return [], "tencent_hkfqkline", None

    def _resolve_us_suffix(self, ticker: str) -> str | None:
        cached = self.us_cache.get(ticker)
        if cached:
            return cached
        q = urllib.parse.quote(ticker.lower())
        url = f"https://smartbox.gtimg.cn/s3/?v=2&q={q}&t=us"
        try:
            raw = self.http.request_text(url)
            suf = parse_tencent_smartbox_us_suffix(raw, ticker)
            if suf:
                self.us_cache.set(ticker, suf)
                return suf
        except Exception:
            pass
        return None

    def _fetch_tencent_us_raw(self, full_sym: str) -> tuple[list[list[Any]], str | None]:
        q_sym = urllib.parse.quote(full_sym, safe=".")
        url = f"https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param={q_sym},day,,,{self.bars_limit},qfq"
        raw = self.http.request_text(url)
        return _tencent_kline_with_basis(raw, full_sym)

    def _fetch_sina_us(self, lower_sym: str) -> tuple[list[list[Any]], str]:
        q_sym = urllib.parse.quote(lower_sym, safe=".")
        url = f"https://stock.finance.sina.com.cn/usstock/api/json_v2.php/US_MinKService.getDailyK?symbol={q_sym}&___qn=3"
        raw = self.http.request_text(url, headers={"Referer": SINA_REFERER})
        return parse_sina_us_kline(raw), "sina_us_kline"

    def fetch_instrument(self, spec: InstrumentSpec) -> tuple[list[list[Any]], str | None, str | None]:
        """Fetch and sanitize daily OHLCV bars for a single instrument with fallback chain.

        Returns (sanitized_bars, provider_name, error_reason).
        """
        errors: list[str] = []
        market_data_date = datetime.now(CST).date()
        market = cash_kline_market(spec)

        def _clean(raw_bars: list[list[Any]]) -> list[list[Any]]:
            return sanitize_bars(
                raw_bars,
                bars_limit=self.bars_limit,
                decimals_override=spec.decimals_override,
                force_no_volume=spec.force_no_volume,
                price_divisor_if_gt=spec.price_divisor_if_gt,
                allow_nonpositive=spec.allow_nonpositive,
                through_date=market_data_date,
                session_day=(lambda day: self.cash_day_allowed(market, day)) if market else None,
            )

        def _cash_price(raw_bars, basis):
            bars = _clean(raw_bars)
            if bars:
                self.price_adjustments[spec.id] = basis
            return bars

        kind = spec.kind

        if kind in ("cn_index", "cn_equity"):
            try:
                raw_bars, prov, basis = self._fetch_tencent_cn(spec.provider_symbol)
                bars = _cash_price(raw_bars, basis)
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"tencent_cn:{type(exc).__name__}")
            try:
                raw_bars, prov = self._fetch_sina_cn(spec.provider_symbol)
                bars = _cash_price(raw_bars, "source_unspecified")
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"sina_cn:{type(exc).__name__}")

        elif kind == "bj_sina":
            try:
                raw_bars, prov = self._fetch_sina_cn(spec.provider_symbol)
                bars = _cash_price(raw_bars, "source_unspecified")
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"sina_bj:{type(exc).__name__}")
            try:
                raw_bars, prov, basis = self._fetch_tencent_cn(spec.provider_symbol)
                bars = _cash_price(raw_bars, basis)
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"tencent_bj:{type(exc).__name__}")

        elif kind in ("hk_index", "hk_equity"):
            try:
                raw_bars, prov, basis = self._fetch_tencent_hk(spec.provider_symbol)
                bars = _cash_price(raw_bars, basis)
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"tencent_hk:{type(exc).__name__}")

        elif kind == "us_index":
            try:
                # US funds standing in for indexes are compared against the
                # published cash close, including on ex-distribution dates.
                proxy = spec.id in {"idx_RUT", "idx_SPXEW"}
                if proxy:
                    symbol = urllib.parse.quote(spec.provider_symbol, safe=".")
                    url = f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={symbol},day,,,{self.bars_limit}"
                    raw_bars, basis = _tencent_kline_with_basis(self.http.request_text(url), spec.provider_symbol)
                    if basis != "unadjusted":
                        raise ValueError("Index proxy requires unadjusted closes")
                else:
                    raw_bars, basis = self._fetch_tencent_us_raw(spec.provider_symbol)
                bars = _cash_price(raw_bars, basis)
                if bars:
                    return bars, "tencent_us_kline" if proxy else "tencent_usfqkline", None
                errors.append("tencent_usfqkline:empty")
            except Exception as exc:
                errors.append(f"tencent_us:{type(exc).__name__}")
            if spec.fallback_symbol:
                try:
                    raw_bars, prov = self._fetch_sina_us(spec.fallback_symbol)
                    bars = _cash_price(raw_bars, "source_unspecified")
                    if bars:
                        return bars, prov, None
                    errors.append(f"{prov}:empty")
                except Exception as exc:
                    errors.append(f"sina_us:{type(exc).__name__}")

        elif kind == "us_sina_only":
            try:
                raw_bars, prov = self._fetch_sina_us(spec.provider_symbol)
                bars = _cash_price(raw_bars, "source_unspecified")
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"sina_us:{type(exc).__name__}")

        elif kind == "us_equity":
            ticker = spec.provider_symbol
            suf = self._resolve_us_suffix(ticker)
            if suf:
                try:
                    raw_bars, basis = self._fetch_tencent_us_raw(f"us{ticker}.{suf}")
                    bars = _cash_price(raw_bars, basis)
                    if bars:
                        return bars, "tencent_usfqkline", None
                    errors.append(f"tencent_us({suf}):empty")
                except Exception as exc:
                    errors.append(f"tencent_us({suf}):{type(exc).__name__}")
            # Fallback to Sina US daily K-line (no suffix required, handles BRK.B / new ETFs)
            try:
                raw_bars, prov = self._fetch_sina_us(spec.fallback_symbol or ticker.lower())
                bars = _cash_price(raw_bars, "source_unspecified")
                if bars:
                    return bars, prov, None
                errors.append(f"{prov}:empty")
            except Exception as exc:
                errors.append(f"sina_us:{type(exc).__name__}")
            # Last resort: probe remaining Tencent suffixes if smartbox missed
            if not suf:
                for cand_suf in US_ALLOWED_SUFFIXES:
                    try:
                        raw_bars, basis = self._fetch_tencent_us_raw(f"us{ticker}.{cand_suf}")
                        bars = _cash_price(raw_bars, basis)
                        if len(bars) >= 2:
                            self.us_cache.set(ticker, cand_suf)
                            return bars, "tencent_usfqkline", None
                    except Exception:
                        pass

        elif kind == "cboe_vix":
            try:
                raw = self.http.request_text(
                    "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
                )
                bars = _clean(parse_cboe_vix_csv(raw))
                if bars:
                    return bars, "cboe_vix_csv", None
                errors.append("cboe_vix:empty")
            except Exception as exc:
                errors.append(f"cboe_vix:{type(exc).__name__}")

        elif kind == "ucits_ft":
            base = spec.provider_symbol
            with self._batch_lock:
                ft_map = self._ft_cache
            if ft_map and base in ft_map:
                bars = _clean(ft_map[base])
                if bars:
                    return bars, "ft_chartapi", None
            errors.append("ft_chartapi:empty")
            yahoo_sym = UCITS_YAHOO_FALLBACK_SYMBOLS.get(base)
            if yahoo_sym:
                try:
                    bars = _clean(self._fetch_yahoo_lse_usd(yahoo_sym, spec.currency))
                    if bars:
                        return bars, "yahoo_lse_usd", None
                    errors.append("yahoo_lse_usd:empty")
                except Exception as exc:
                    errors.append(f"yahoo_lse_usd:{type(exc).__name__}")

        elif kind == "sina_global_futures":
            url = (
                "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/x/"
                f"GlobalFuturesService.getGlobalFuturesDailyKLine?symbol={urllib.parse.quote(spec.provider_symbol)}"
            )
            try:
                raw = self.http.request_text(url, headers={"Referer": SINA_REFERER}, encoding="gbk")
                bars = _clean(parse_sina_global_futures(raw))
                if bars:
                    return bars, "sina_global_futures", None
                errors.append("sina_global_futures:empty")
            except Exception as exc:
                errors.append(f"sina_global_futures:{type(exc).__name__}")

        elif kind == "sina_inner_futures":
            url = (
                "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/x/"
                f"InnerFuturesNewService.getDailyKLine?symbol={urllib.parse.quote(spec.provider_symbol)}"
            )
            try:
                raw = self.http.request_text(url, headers={"Referer": SINA_REFERER}, encoding="gbk")
                bars = _clean(parse_sina_inner_futures(raw))
                if bars:
                    return bars, "sina_inner_futures", None
                errors.append("sina_inner_futures:empty")
            except Exception as exc:
                errors.append(f"sina_inner_futures:{type(exc).__name__}")

        elif kind == "sge_daily":
            url = f"https://www.sge.com.cn/graph/Dailyhq?instid={urllib.parse.quote(spec.provider_symbol)}"
            try:
                raw = self.http.request_text(url)
                bars = _clean(parse_sge_daily(raw))
                if bars:
                    return bars, "sge_dailyhq", None
                errors.append("sge_dailyhq:empty")
            except Exception as exc:
                errors.append(f"sge_dailyhq:{type(exc).__name__}")

        elif kind == "sina_fx":
            url = (
                "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/x/"
                f"NewForexService.getDayKLine?symbol={urllib.parse.quote(spec.provider_symbol)}"
            )
            try:
                raw = self.http.request_text(url, headers={"Referer": SINA_REFERER}, encoding="gbk")
                hist_bars = parse_sina_fx(raw)
                if hist_bars:
                    with self._batch_lock:
                        q_bar = self._sina_fx_quote_cache.get(spec.provider_symbol)
                    bars = _clean(merge_cnbc_t0_quote(hist_bars, q_bar, allow_same_day=True))
                    if bars:
                        return bars, "sina_forex", None
                errors.append("sina_forex:empty")
            except Exception as exc:
                errors.append(f"sina_forex:{type(exc).__name__}")

        elif kind in ("treasury_nominal", "treasury_real"):
            rows, provider = self._treasury_bars(spec)
            bars = _clean(rows)
            if bars:
                return bars, provider, None
            for attempt in self.treasury_attempts[spec.id]:
                detail = attempt.get("http_status") if attempt["status"] == "http_error" else attempt["status"]
                errors.append(f"us_treasury_{attempt['format']}:{attempt['year']}:{detail}")
            # Zero-key FRED CSV fallback when home.treasury.gov CSV endpoint is empty/unavailable
            fred_map = {
                ("treasury_nominal", "2 Yr"): "DGS2",
                ("treasury_nominal", "10 Yr"): "DGS10",
                ("treasury_nominal", "30 Yr"): "DGS30",
                ("treasury_real", "10 YR"): "DFII10",
            }
            fred_sid = fred_map.get((kind, spec.provider_symbol))
            if fred_sid:
                url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={fred_sid}"
                raw, meta = self._treasury_response(url)
                receipt = {**meta, "format": "fred_csv", "series": fred_sid, "tenor": spec.provider_symbol,
                           "parsed_rows": 0}
                self.treasury_attempts[spec.id].append(receipt)
                if meta["status"] == "ok":
                    reader = csv.reader(io.StringIO(raw.lstrip("\ufeff")))
                    header = next(reader, [])
                    if not raw.strip():
                        receipt["status"] = "empty_response"
                    elif len(header) < 2 or header[1].strip() != fred_sid:
                        receipt["status"] = "schema_mismatch"
                    else:
                        values = []
                        for row in reader:
                            if len(row) == 2 and (day := normalize_date_mmddyyyy(row[0])):
                                fv = _to_float(row[1])
                                if fv is not None and (spec.allow_nonpositive or fv > 0):
                                    values.append([day, fv, fv, fv, fv, 0])
                        receipt["parsed_rows"] = len(values)
                        bars = _clean(values)
                        if bars:
                            return bars, "fred_csv", None
                        receipt["status"] = "no_observations"
                errors.append(f"fred_csv:{receipt['status']}")

        elif kind == "coinbase_crypto":
            url = f"https://api.exchange.coinbase.com/products/{urllib.parse.quote(spec.provider_symbol)}/candles?granularity=86400"
            try:
                raw = self.http.request_text(url, headers={"Accept": "application/json"})
                bars = _clean(parse_coinbase_candles(raw))
                if bars:
                    return bars, "coinbase_candles", None
                errors.append("coinbase_candles:empty")
            except Exception as exc:
                errors.append(f"coinbase_candles:{type(exc).__name__}")

        elif kind == "cnbc_harmony":
            url = f"https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol={urllib.parse.quote(spec.provider_symbol)}"
            try:
                raw = self.http.request_text(url, headers={"Accept": "application/json"})
                hist_bars = parse_cnbc_harmony(raw)
                if hist_bars:
                    with self._batch_lock:
                        q_bar = self._cnbc_quote_cache.get(spec.provider_symbol)
                    merged = merge_cnbc_t0_quote(
                        hist_bars, q_bar, allow_same_day=True, cash_market=INDEX_QUOTE_MARKETS.get(spec.id)
                    )
                    bars = _clean(merged)
                    if bars:
                        return bars, "cnbc_harmony", None
                errors.append("cnbc_harmony:empty")
            except Exception as exc:
                errors.append(f"cnbc_harmony:{type(exc).__name__}")
            if spec.fallback_symbol and spec.fallback_symbol in FT_INDEX_XID_MAP:
                ft_map = self._get_ft_index_fallback()
                if spec.fallback_symbol in ft_map:
                    bars = _clean(ft_map[spec.fallback_symbol])
                    if bars:
                        return bars, "ft_chartapi", None
                errors.append("ft_chartapi:empty")

        elif kind == "eastmoney_cgb":
            try:
                raw = self._get_eastmoney_cgb_raw()
                bars = _clean(parse_eastmoney_cgb(raw, spec.provider_symbol))
                if bars:
                    return bars, "eastmoney_cgb", None
                errors.append("eastmoney_cgb:empty")
            except Exception as exc:
                errors.append(f"eastmoney_cgb:{type(exc).__name__}")

        elif kind == "csindex_perf":
            end_dt = datetime.now(CST).date()
            start_dt = end_dt - timedelta(days=max(260, int(self.bars_limit * 1.65)))
            url = (
                "https://www.csindex.com.cn/csindex-home/perf/index-perf"
                f"?indexCode={urllib.parse.quote(spec.provider_symbol)}"
                f"&startDate={start_dt.strftime('%Y%m%d')}"
                f"&endDate={end_dt.strftime('%Y%m%d')}"
            )
            try:
                raw = self.http.request_text(
                    url,
                    headers={"Referer": "https://www.csindex.com.cn/", "Accept": "application/json"},
                )
                bars = _clean(parse_csindex_perf(raw, spec.provider_symbol))
                if bars:
                    return bars, "csindex_perf", None
                errors.append("csindex_perf:empty")
            except Exception as exc:
                errors.append(f"csindex_perf:{type(exc).__name__}")

        else:
            errors.append(f"unknown_kind:{kind}")

        return [], None, "; ".join(errors) if errors else "fetch_failed"


# ---------------------------------------------------------------------------
# Main Orchestration
# ---------------------------------------------------------------------------

def resolve_edition_id(explicit_edition_id: str | None) -> str:
    if explicit_edition_id and explicit_edition_id.strip():
        return explicit_edition_id.strip()
    if MARKET_STATE_PATH.exists():
        try:
            data = json.loads(MARKET_STATE_PATH.read_text(encoding="utf-8"))
            eid = str(data.get("edition_id", "")).strip()
            if eid:
                return eid
        except (OSError, json.JSONDecodeError):
            pass
    return datetime.now(CST).strftime("%Y-%m-%d_%H%M")


def _cash_fetch_context(edition: str) -> tuple[list[dict], str | None]:
    if not MARKET_STATE_PATH.exists():
        return [], None
    state = json.loads(MARKET_STATE_PATH.read_text(encoding="utf-8"))
    overrides = state.get("calendar_overrides", []) if isinstance(state, dict) else None
    if not isinstance(overrides, list):
        raise ValueError("Market state must provide an array of cash-market calendar overrides.")
    cutoff = state.get("as_of_cst") if state.get("edition_id") == edition else None
    return overrides, cutoff


def load_instrument_specs(
    scope: str,
    etf_path: Path = ETF_UNIVERSE_PATH,
    dossiers_path: Path = DEEP_DOSSIERS_PATH,
) -> list[InstrumentSpec]:
    """Load the canonical, ordered universe shared by the fetcher and publication gate."""
    specs: list[InstrumentSpec] = []
    if scope in ("all", "core"):
        specs.extend(build_core_specs())
    if scope in ("all", "etfs"):
        specs.extend(load_etf_specs(etf_path))
    if scope in ("all", "stocks"):
        specs.extend(load_stock_specs(dossiers_path))
    ids: set[str] = set()
    for spec in specs:
        if spec.id in ids:
            raise ValueError(f"Duplicate K-line instrument ID: {spec.id}")
        ids.add(spec.id)
    return specs


def run_fetch(
    *,
    scope: str = "all",
    bars_limit: int = DEFAULT_BARS,
    edition_id: str | None = None,
    out_dir: Path = DEFAULT_OUT_DIR,
    workers: int = DEFAULT_WORKERS,
    etf_path: Path = ETF_UNIVERSE_PATH,
    dossiers_path: Path = DEEP_DOSSIERS_PATH,
    us_suffix_cache_path: Path | None = None,
    http_client: RateLimitedHttpClient | None = None,
) -> dict[str, Any]:
    """Execute K-line fetch for the selected scope and atomically write shard + manifest JSONs."""
    t0 = time.monotonic()
    bars_limit = max(MIN_BARS, min(MAX_BARS, int(bars_limit)))
    workers = max(1, min(32, int(workers)))
    target_shards = SCOPE_SHARDS[scope]
    canonical_path = DEFAULT_OUT_DIR.absolute()
    out_dir = out_dir.resolve()
    lock_root = REPO_ROOT if out_dir.is_relative_to(REPO_ROOT) else out_dir
    manifest_path = out_dir / "manifest.json"
    canonical_output = out_dir == canonical_path.resolve()
    if canonical_output and (
        canonical_path.is_symlink() or (canonical_path.is_relative_to(REPO_ROOT) and out_dir != canonical_path)
    ):
        raise ValueError("The K-line publication directory must not contain a symbolic link.")
    if canonical_output and scope != "all":
        raise ValueError("Partial K-line refreshes require a separate --out-dir; the publication directory needs --scope all.")
    out_dir.mkdir(parents=True, exist_ok=True)
    shard_paths = {shard: out_dir / f"{shard}.json" for shard in target_shards}
    generation_files = (manifest_path, *shard_paths.values())
    with state_write_lock(lock_root):
        eid = resolve_edition_id(edition_id)
        if canonical_output and eid != resolve_edition_id(None):
            raise ValueError("K-line edition must match the current market state for the publication directory.")
        specs = load_instrument_specs(scope, etf_path, dossiers_path)
        calendar_overrides, edition_cutoff = _cash_fetch_context(eid)
        previous_generation = {path: path.read_bytes() if path.exists() else None for path in generation_files}
    previous_manifest = previous_generation[manifest_path]
    existing_by_shard = {
        shard: _existing_shard_series(previous_generation[path]) for shard, path in shard_paths.items()
    }
    ref_year = int(eid[:4]) if len(eid) >= 4 and eid[:4].isdigit() else datetime.now(CST).year

    http = http_client or RateLimitedHttpClient(deadline=t0 + REFRESH_NETWORK_BUDGET_SEC)
    if us_suffix_cache_path is not None:
        resolved_cache_path = us_suffix_cache_path
        persist_suffix_cache = True
    else:
        resolved_cache_path = US_SUFFIX_CACHE_PATH
        try:
            persist_suffix_cache = out_dir.resolve().is_relative_to(REPO_ROOT.resolve())
        except OSError:
            persist_suffix_cache = False
    us_cache = UsSuffixCache(resolved_cache_path)
    cash_day_allowed = cash_bar_day_filter(calendar_overrides, london_cutoff=edition_cutoff or datetime.now(CST).isoformat())
    fetcher = KlineFetcher(
        http, us_cache, bars_limit=bars_limit, ref_year=ref_year, cash_day_allowed=cash_day_allowed,
    )

    # Pre-fetch independent providers in parallel before dispatching individual instruments.
    ucits_bases = [s.provider_symbol for s in specs if s.kind == "ucits_ft"]
    cnbc_syms = [s.provider_symbol for s in specs if s.kind == "cnbc_harmony"]
    sina_fx_syms = [s.provider_symbol for s in specs if s.kind == "sina_fx"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        batches = []
        if ucits_bases:
            prior_days = {
                strip_lse_suffix(prior["code"]): {bar[0] for bar in prior["bars"] if isinstance(bar, list) and bar and isinstance(bar[0], str)}
                for prior in existing_by_shard.get("etfs_offshore", {}).values()
                if prior.get("provider") in ("ft_chartapi", "yahoo_lse_usd") and isinstance(prior.get("bars"), list)
            }
            batches.append(pool.submit(fetcher.prefetch_ft_ucits, ucits_bases, prior_days))
        if cnbc_syms:
            batches.append(pool.submit(fetcher.prefetch_cnbc_quotes, cnbc_syms))
        if sina_fx_syms:
            batches.append(pool.submit(fetcher.prefetch_sina_fx_quotes, sina_fx_syms))
        if any(s.kind == "eastmoney_cgb" for s in specs):
            batches.append(pool.submit(fetcher.prefetch_eastmoney_cgb))
        for batch in batches:
            batch.result()

    # Parallel fetch across all specs in scope
    fetched_results: dict[str, tuple[list[list[Any]], str | None, str | None]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(fetcher.fetch_instrument, sp): sp for sp in specs}
        for fut in as_completed(future_map):
            sp = future_map[fut]
            try:
                fetched_results[sp.id] = fut.result()
            except Exception as exc:
                fetched_results[sp.id] = ([], None, f"unhandled:{type(exc).__name__}")

    # Merge with stale cache in canonical spec order
    shard_series: dict[str, dict[str, dict[str, Any]]] = {sh: {} for sh in target_shards}
    new_catalog_by_shard: dict[str, list[dict[str, Any]]] = {sh: [] for sh in target_shards}
    new_failures_by_shard: dict[str, list[dict[str, Any]]] = {sh: [] for sh in target_shards}
    omitted_optional: list[str] = []
    generated_at = datetime.now(CST)
    market_data_date = generated_at.date()

    for sp in specs:
        bars, prov, err = fetched_results.get(sp.id, ([], None, "missing_result"))
        cached = existing_by_shard.get(sp.shard, {}).get(sp.id)
        if sp.optional_min_bars > 0 and len(bars) < sp.optional_min_bars:
            live_err = err or f"insufficient_bars:{len(bars)}<{sp.optional_min_bars}"
            rec, failure = merge_with_stale_cache(
                sp, [], None, live_err, cached, bars_limit=bars_limit, through_date=market_data_date,
                cash_day_allowed=cash_day_allowed,
            )
            if rec is not None and rec["bars_count"] >= sp.optional_min_bars:
                shard_series[sp.shard][sp.id] = rec
                new_catalog_by_shard[sp.shard].append(catalog_entry_from_series(rec, sp.shard))
                if failure is not None:
                    new_failures_by_shard[sp.shard].append(failure)
            else:
                omitted_optional.append(sp.id)
            continue
        rec, failure = merge_with_stale_cache(
            sp, bars, prov, err, cached, bars_limit=bars_limit, through_date=market_data_date,
            cash_day_allowed=cash_day_allowed, price_adjustment=fetcher.price_adjustments.get(sp.id),
        )
        if attempts := fetcher.treasury_attempts.get(sp.id):
            if rec is not None:
                rec["source_attempts"] = attempts
            if failure is not None:
                failure["source_attempts"] = attempts
        if rec is not None:
            shard_series[sp.shard][sp.id] = rec
            new_catalog_by_shard[sp.shard].append(catalog_entry_from_series(rec, sp.shard))
        if failure is not None:
            new_failures_by_shard[sp.shard].append(failure)

    now_cst = generated_at.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    shard_meta: dict[str, dict[str, Any]] = {}
    writes: list[tuple[Path, bytes | None]] = []
    for sh in target_shards:
        shard_file = shard_paths[sh]
        shard_payload = {
            "schema_version": SCHEMA_VERSION,
            "shard": sh,
            "edition_id": eid,
            "generated_at_cst": now_cst,
            "bars_limit": bars_limit,
            "count": len(shard_series[sh]),
            "series": shard_series[sh],
        }
        encoded = json.dumps(shard_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        writes.append((shard_file, encoded))
        shard_meta[sh] = {
            "file": f"{sh}.json",
            "count": len(shard_series[sh]),
            "bytes": len(encoded),
        }

    # Load previous manifest to preserve untouched shards on partial scopes
    prev_manifest: dict[str, Any] = {}
    if scope != "all" and previous_manifest is not None:
        loaded = json.loads(previous_manifest)
        if not isinstance(loaded, dict):
            raise ValueError("The prior K-line manifest must be an object for a partial refresh.")
        prev_manifest = loaded

    final_shards: dict[str, dict[str, Any]] = {}
    final_catalog: list[dict[str, Any]] = []
    final_failures: list[dict[str, Any]] = []

    prev_catalog_by_shard: dict[str, list[dict[str, Any]]] = {}
    for item in prev_manifest.get("catalog", []):
        if isinstance(item, dict) and item.get("shard"):
            prev_catalog_by_shard.setdefault(str(item["shard"]), []).append(item)

    prev_failures_by_shard: dict[str, list[dict[str, Any]]] = {}
    for item in prev_manifest.get("partial_failures", []):
        if isinstance(item, dict) and item.get("shard"):
            prev_failures_by_shard.setdefault(str(item["shard"]), []).append(item)

    for sh in ALL_SHARDS_ORDER:
        if sh in target_shards:
            final_shards[sh] = shard_meta[sh]
            final_catalog.extend(new_catalog_by_shard[sh])
            final_failures.extend(new_failures_by_shard[sh])
        elif sh in prev_manifest.get("shards", {}):
            final_shards[sh] = prev_manifest["shards"][sh]
            final_catalog.extend(prev_catalog_by_shard.get(sh, []))
            final_failures.extend(prev_failures_by_shard.get(sh, []))

    stale_count = sum(1 for c in final_catalog if c.get("stale"))
    ok_count = len(final_catalog)
    fresh_count = ok_count - stale_count
    failed_count = sum(1 for f in final_failures if not f.get("used_stale_cache"))
    total_instruments = ok_count + failed_count
    coverage_rate = round(ok_count / total_instruments, 4) if total_instruments else 0.0
    freshness_rate = round(fresh_count / total_instruments, 4) if total_instruments else 0.0

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "edition_id": eid,
        "generated_at_cst": now_cst,
        "bars_limit": bars_limit,
        "calendar_version": 2,
        "total_instruments": total_instruments,
        "ok_count": ok_count,
        "fresh_count": fresh_count,
        "stale_count": stale_count,
        "failed_count": failed_count,
        "coverage_rate": coverage_rate,
        "freshness_rate": freshness_rate,
        "shards": final_shards,
        "catalog": final_catalog,
        "partial_failures": final_failures,
    }
    manifest_content = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    writes.append((manifest_path, manifest_content))
    requested_ok = sum(len(series) for series in shard_series.values())
    requested_missing = sum(
        not failure["used_stale_cache"] for failures in new_failures_by_shard.values() for failure in failures
    )
    requested_fresh = sum(not row["stale"] for rows in new_catalog_by_shard.values() for row in rows)
    publication_blockers = []
    if canonical_output:
        missing_required = set(REQUIRED_PUBLISHED_SERIES) - {row["id"] for row in final_catalog}
        empty_shards = [name for name, rows in shard_series.items() if not rows]
        if missing_required:
            publication_blockers.append(f"Missing required K-line series: {', '.join(sorted(missing_required))}")
        if empty_shards:
            publication_blockers.append(f"Empty K-line shards: {', '.join(empty_shards)}")
        if total_instruments < MIN_PUBLISHED_INSTRUMENTS:
            publication_blockers.append(f"K-line universe accounts for fewer than {MIN_PUBLISHED_INSTRUMENTS} instruments")
    promoted = (
        not publication_blockers and requested_fresh > 0
        and requested_ok / (requested_ok + requested_missing) >= 0.90
    )
    cache_warning = None
    if promoted:
        with state_write_lock(lock_root):
            current_generation = {path: path.read_bytes() if path.exists() else None for path in generation_files}
            if current_generation != previous_generation:
                raise RuntimeError("K-line data changed during the fetch. Retry the refresh.")
            if canonical_output and (
                eid != resolve_edition_id(None) or specs != load_instrument_specs(scope, etf_path, dossiers_path)
                or (calendar_overrides, edition_cutoff) != _cash_fetch_context(eid)
            ):
                raise RuntimeError("The publication edition, K-line universe or market calendar changed during the fetch.")
            install_locked(lock_root, writes)
            if persist_suffix_cache:
                try:
                    us_cache.save_if_dirty()
                except OSError as exc:
                    cache_warning = type(exc).__name__
    elapsed = round(time.monotonic() - t0, 2)

    return {
        "edition_id": eid,
        "scope": scope,
        "elapsed_sec": elapsed,
        "total_instruments": total_instruments,
        "ok_count": ok_count,
        "fresh_count": fresh_count,
        "stale_count": stale_count,
        "failed_count": failed_count,
        "coverage_rate": coverage_rate,
        "freshness_rate": freshness_rate,
        "omitted_optional": omitted_optional,
        "manifest_bytes": len(manifest_content) if promoted else 0,
        "promoted": promoted,
        "publication_blockers": publication_blockers,
        "retained_previous": not promoted and previous_manifest is not None,
        "suffix_cache_warning": cache_warning,
        "shards": final_shards,
        "partial_failures": final_failures,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Zero-dependency daily K-line (OHLCV) fetcher for Global Investment Research."
    )
    parser.add_argument(
        "--scope",
        choices=("all", "core", "etfs", "stocks"),
        default="all",
        help="Instrument scope to fetch (default: all). Partial scopes require a separate --out-dir.",
    )
    parser.add_argument(
        "--bars",
        type=int,
        default=DEFAULT_BARS,
        help=f"Maximum daily bars per instrument, clamped to {MIN_BARS}..{MAX_BARS} (default: {DEFAULT_BARS}).",
    )
    parser.add_argument(
        "--edition-id",
        default=None,
        help="Edition ID label (defaults to market_state.json edition_id).",
    )
    parser.add_argument(
        "--out-dir",
        default=str(DEFAULT_OUT_DIR.relative_to(REPO_ROOT)),
        help="Output directory for K-line shard JSONs and manifest.json.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Concurrent worker threads (default: {DEFAULT_WORKERS}).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_path = Path(args.out_dir)
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path
    try:
        summary = run_fetch(
            scope=args.scope,
            bars_limit=args.bars,
            edition_id=args.edition_id,
            out_dir=out_path,
            workers=args.workers,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["promoted"] else 1


def run_cli() -> int:
    """Bound the shell command even if a provider stalls inside the HTTP library."""
    worker_env = "GIR_KLINE_FETCH_WORKER"
    if os.environ.pop(worker_env, None) == "1":
        return main()
    try:
        return subprocess.run(
            [sys.executable, __file__, *sys.argv[1:]],
            env={**os.environ, worker_env: "1"}, timeout=REFRESH_CLI_TIMEOUT_SEC,
        ).returncode
    except subprocess.TimeoutExpired:
        print(f"[FAIL] K-line refresh timed out after {REFRESH_CLI_TIMEOUT_SEC} seconds. Retry to recover any interrupted writes.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run_cli())

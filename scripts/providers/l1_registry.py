"""Machine-readable Top-12 verified zero-cost L1 official provider catalog & L4 sunset registry.

Centralizes two governance registries for Global Investment Research:
  1. `L1_OFFICIAL_SOURCES`: Exact Top-12 verified zero-cost official/primary data sources
     with canonical URLs, latency/lag tags, parser modules, and point-in-time (PIT) release clocks.
  2. `L4_SUNSET_REGISTRY`: Explicit decommissioning of all 10 verified L4 physical, WAF,
     CAPTCHA, paywall, and discontinued endpoints (`status = "out_of_scope_l4_sunset"`),
     paired with their sanctioned L1/compliant replacements so downstream fetchers never
     waste retries on 403/404/paywalled dead ends.

Pure Python stdlib; strictly declarative and offline-safe.
"""

from __future__ import annotations

from typing import Any

L4_SUNSET_STATUS = "out_of_scope_l4_sunset"
L1_OFFICIAL_TIER = "L1_official"
L2_PROBABILITY_TIER = "L2_probability_reference"

# ---------------------------------------------------------------------------
# Top-12 Verified Zero-Cost L1 Official Sources
# ---------------------------------------------------------------------------

L1_OFFICIAL_SOURCES: dict[str, dict[str, Any]] = {
    "hkex_daily_short_selling": {
        "id": "hkex_daily_short_selling",
        "rank": 1,
        "name": "HKEX Daily Quotation Individual Stock Short-Selling Turnover (#short_selling)",
        "region": "HK",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "extra_http_requests": 0,
        "urls": (
            "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{yymmdd}e.htm",
        ),
        "latency_tag": "T+0_post_close",
        "pit_lag_days": 0,
        "pit_release_clock": "17:30 HKT (Asia/Hong_Kong) same trading day",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_hkex_daily_short_selling",
        "notes": "Piggybacks on already-fetched HKEX daily quotation HTML (#short_selling anchor); 0 extra HTTP requests.",
    },
    "hkex_southbound_daily": {
        "id": "hkex_southbound_daily",
        "rank": 2,
        "name": "HKEX Stock Connect Southbound Daily Net Flow & Top-10 Actives",
        "region": "HK",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.hkex.com.hk/eng/csm/DailyStat/data_tab_daily_{YYYYMMDD}e.js",
        ),
        "latency_tag": "T+0_post_close",
        "pit_lag_days": 0,
        "pit_release_clock": "18:00 HKT (Asia/Hong_Kong) same trading day",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_hkex_southbound_daily",
        "notes": "Covers SSE & SZSE Southbound buy/sell/net flow and Top-10 actives; Northbound daily flow abolished 2024-08-19.",
    },
    "sfc_weekly_short_positions": {
        "id": "sfc_weekly_short_positions",
        "rank": 3,
        "name": "Hong Kong SFC Weekly Aggregated Reportable Short Positions CSV",
        "region": "HK",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.sfc.hk/en/Regulatory-functions/Market/Short-position-reporting/Aggregated-reportable-short-positions-of-specified-shares",
        ),
        "latency_tag": "T+7_weekly_lag",
        "pit_lag_days": 7,
        "pit_release_clock": "Friday 18:00 HKT (Asia/Hong_Kong), T+7 calendar days after snapshot Friday",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_sfc_weekly_short_csv",
        "notes": "Mandatory lag_days=7 PIT tag enforced on every parsed record to prevent lookahead bias.",
    },
    "hkma_liquidity_pack": {
        "id": "hkma_liquidity_pack",
        "rank": 4,
        "name": "HKMA Open API Interbank Liquidity, Discount Window & EFBN Monetary Base",
        "region": "HK",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity",
            "https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-monetary-base",
        ),
        "latency_tag": "T+0_daily",
        "pit_lag_days": 0,
        "pit_release_clock": "17:00 HKT (Asia/Hong_Kong) Hong Kong business days",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "fetch_hkma_liquidity_pack",
        "notes": "Tracks Discount Window borrowing stress, Aggregate Balance forecasts, HIBOR fixings, and EFBN interest payments.",
    },
    "cffex_rtj_and_ccpm": {
        "id": "cffex_rtj_and_ccpm",
        "rank": 5,
        "name": "CFFEX Daily Settlement CSV (rtj) & Top-20 Member Positioning XML (ccpm)",
        "region": "CN",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.cffex.com.cn/sj/hqsj/rtj/{YYYYMM}/{DD}/{YYYYMMDD}_1.csv",
            "https://www.cffex.com.cn/sj/ccpm/{YYYYMM}/{DD}/{PRODUCT}_1.xml",
        ),
        "latency_tag": "T+0_post_close",
        "pit_lag_days": 0,
        "pit_release_clock": "16:30 CST (Asia/Shanghai) A-share trading days",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_cffex_rtj_and_ccpm",
        "notes": "Dividend-adjusted IF/IH/IC/IM basis plus member-level <shortname> top-20 net OI delta.",
    },
    "a_share_etf_shares_and_margin": {
        "id": "a_share_etf_shares_and_margin",
        "rank": 6,
        "name": "SSE/SZSE Official Broad-Index ETF Shares (National Team Big-12) & Margin Turnover",
        "region": "CN",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
            "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1945",
            "https://query.sse.com.cn/marketdata/tradedata/queryMargin.do",
        ),
        "latency_tag": "T+1_pre_open",
        "pit_lag_days": 1,
        "pit_release_clock": "08:30 CST (Asia/Shanghai) T+1 pre-open official exchange disclosure",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "compute_national_team_big12_flow",
        "notes": "Tracks Big-12 A-share broad ETFs (510300..159915) share delta & margin buy % regime (<8% cold / 10-11% hot / >11% overheat).",
    },
    "cboe_vol_surface_and_spdr11_corr": {
        "id": "cboe_vol_surface_and_spdr11_corr",
        "rank": 7,
        "name": "Cboe Official Volatility Term Structure CSVs + 11-SPDR 20d Realized Correlation",
        "region": "US",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX1D_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX9D_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX6M_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VXN_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/GVZ_History.csv",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/OVX_History.csv",
        ),
        "latency_tag": "T+0_post_close_15m",
        "pit_lag_days": 0,
        "pit_release_clock": "16:15 ET (America/New_York), 15 min after US cash close",
        "parser_module": "scripts.providers.cboe",
        "parser_fn": "fetch_cboe_series",
        "notes": "Paid/404 COR1M is explicitly sunset (L4) and replaced by zero-cost 11-SPDR 20d realized pairwise correlation.",
    },
    "fred_macro_32_pack": {
        "id": "fred_macro_32_pack",
        "rank": 8,
        "name": "FRED Zero-Key 32-Series Macro, Liquidity, Term Premium & Fiscal Dominance Pack",
        "region": "US_GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "optional_free_env_key",
        "urls": (
            "https://fred.stlouisfed.org/graph/fredgraph.csv?id={SERIES_ID}",
            "https://api.stlouisfed.org/fred/series/observations",
        ),
        "latency_tag": "T+0_to_T+7_by_series",
        "pit_lag_days": 1,
        "pit_release_clock": "16:30 ET (H.4.1 Thu 16:30 ET; H.15 daily ~16:15 ET; BEA quarterly)",
        "parser_module": "scripts.providers.fred",
        "parser_fn": "fetch_macro_pack",
        "notes": "Activates 32 core macro series including Fed Net Liquidity (WALCL/WTREGEN/RRPONTSYD), THREEFYTP10, T5YIFR, MORTGAGE30US, fiscal dominance, Saudi breakeven, and 10Y DFII10 history.",
    },
    "nyfed_and_treasury_qra_pack": {
        "id": "nyfed_and_treasury_qra_pack",
        "rank": 9,
        "name": "NY Fed Markets API (Repo/RRP, SOMA, Primary Dealers FR 2004) & Treasury MSPD QRA",
        "region": "US",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://markets.newyorkfed.org/api/rp/all/all/results/last/10.json",
            "https://markets.newyorkfed.org/api/soma/summary.json",
            "https://markets.newyorkfed.org/api/pd/latest/SBN2024.json",
            "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/debt/mspd/mspd_table_1",
        ),
        "latency_tag": "T+0_daily_and_weekly_fr2004",
        "pit_lag_days": 0,
        "pit_release_clock": "13:30 ET ON RRP / Thu 16:15 ET FR 2004 (8d lag) / Monthly 4th BDay MSPD",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "fetch_nyfed_and_qra_pack",
        "notes": "Monitors money-market plumbing (ON RRP/SRF), SOMA QT runoff, Primary Dealer UST congestion, and QRA T-Bill share %.",
    },
    "cftc_tff_positioning": {
        "id": "cftc_tff_positioning",
        "rank": 10,
        "name": "CFTC Traders in Financial Futures (TFF) Open Data API",
        "region": "US_GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://publicreporting.cftc.gov/resource/gpe5-46if.json",
            "https://publicreporting.cftc.gov/resource/yw9f-hn96.json",
        ),
        "latency_tag": "T+3_weekly_lag",
        "pit_lag_days": 3,
        "pit_release_clock": "Friday 15:30 ET (America/New_York) for Tuesday snapshot (lag_days=3)",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_cftc_tff_json",
        "notes": "Tracks Leveraged Funds vs Asset Manager net positioning across SPX, NDX, UST 10Y, DXY, and JPY futures.",
    },
    "non_us_official_pack": {
        "id": "non_us_official_pack",
        "rank": 11,
        "name": "Non-US Satellite Official Pack (Japan MOF Weekly Flow, ECB SDMX IRS/BLS, TWSE Monthly Revenue)",
        "region": "NON_US",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.mof.go.jp/english/policy/international_policy/reference/itn_transactions_in_securities/week.csv",
            "https://data-api.ecb.europa.eu/service/data/IRS",
            "https://data-api.ecb.europa.eu/service/data/BLS",
            "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
        ),
        "latency_tag": "T+1_to_weekly_monthly",
        "pit_lag_days": 5,
        "pit_release_clock": "Thu 08:50 JST (MOF) / 10:00 CET (ECB) / Monthly 10th 18:00 CST (TWSE)",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_non_us_and_energy_l1",
        "notes": "Direct sovereign/exchange feeds for Japan foreign flows, Eurozone yields & bank credit standards, and Taiwan AI supply-chain revenues.",
    },
    "eia_energy_and_crack_pack": {
        "id": "eia_energy_and_crack_pack",
        "rank": 12,
        "name": "EIA v2 Official Energy JSON/CSV + FRED Energy Fallback & 3-2-1 Crack Spread",
        "region": "US_GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "optional_free_env_key",
        "urls": (
            "https://api.eia.gov/v2/seriesid/{SERIES_ID}",
            "https://www.eia.gov/petroleum/supply/weekly/archive/{YEAR}/{YYYY_MM_DD}/download/table4.csv",
            "https://ir.eia.gov/ngs/ngs.html",
            "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCOILWTICO",
        ),
        "latency_tag": "T+5_weekly_and_daily_spot",
        "pit_lag_days": 5,
        "pit_release_clock": "Wednesday 10:30 ET WPSR / Thursday 10:30 ET Natural Gas Storage",
        "parser_module": "scripts.providers.eia_fallback",
        "parser_fn": "fetch_eia_v2_series",
        "degradation_strategy": (
            "EIA WPSR static download CSVs intermittently return HTTP 403 under CDN WAF; "
            "automatically degrade to EIA v2 JSON (with EIA_API_KEY) -> FRED zero-key CSV "
            "(DCOILWTICO/DCOILBRENTEU/DHHNGSP) -> stale cached receipt."
        ),
        "notes": "Uses EIA_API_KEY env var (strictly redacted) with clean FRED CSV & WPSR table4.csv fallback; OLE2/BIFF8 .xls parser retired.",
    },
}

# ---------------------------------------------------------------------------
# Extended Verified Zero-Cost L1 Official Sources (Wave 2 Additions)
# Kept alongside the canonical Top-12 `L1_OFFICIAL_SOURCES` so strict Top-12
# registry cardinality & rank invariants remain 100% preserved.
# ---------------------------------------------------------------------------

L1_EXTENDED_OFFICIAL_SOURCES: dict[str, dict[str, Any]] = {
    "treasury_dts_tga": {
        "id": "treasury_dts_tga",
        "rank": 13,
        "name": "US Treasury Daily Treasury Statement (DTS) Operating Cash Balance (TGA)",
        "region": "US",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance",
        ),
        "latency_tag": "T+1_daily",
        "pit_lag_days": 1,
        "pit_release_clock": "16:00 ET (America/New_York) next US federal business day",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_treasury_dts_tga_json",
        "notes": "Daily TGA closing balance & 1d/5d/20d liquidity drain/injection (-delta_TGA) supplementing weekly FRED WTREGEN.",
    },
    "cftc_disaggregated_cot": {
        "id": "cftc_disaggregated_cot",
        "rank": 14,
        "name": "CFTC Disaggregated Futures-Only COT Open Data API (Metals/Energy/Ag Managed Money)",
        "region": "US_GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
        ),
        "latency_tag": "T+3_weekly_lag",
        "pit_lag_days": 3,
        "pit_release_clock": "Friday 15:30 ET (America/New_York) for Tuesday snapshot (lag_days=3)",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_cftc_disaggregated_cot_json",
        "notes": "Keyless Socrata API for Gold/Silver/Copper/Crude Managed Money & Producer/Merchant positioning.",
    },
    "bis_sdmx_v2": {
        "id": "bis_sdmx_v2",
        "rank": 15,
        "name": "BIS SDMX v2 Open Data API (Central Bank Policy Rates, EER, Credit-to-GDP Gap)",
        "region": "GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0",
            "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_EER/1.0",
            "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CREDIT_GAP/1.0",
        ),
        "latency_tag": "T+1_to_quarterly",
        "pit_lag_days": 1,
        "pit_release_clock": "Monthly/Daily CET (Europe/Zurich) official BIS statistical publication",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_bis_sdmx_v2_series",
        "degradation_strategy": (
            "BIS SDMX v2 occasionally returns transient HTTP 503 during statistical maintenance; "
            "route live pulls via fetch_bis_sdmx_v2_resilient() with cached_fallback preservation."
        ),
        "notes": "Zero-key SDMX v2 sovereign/central-bank cross-country policy rate, credit-to-GDP gap, and effective exchange rate series.",
    },
    "boj_stat_api": {
        "id": "boj_stat_api",
        "rank": 16,
        "name": "Bank of Japan Time-Series Statistics Open Data (JGB Yields, Monetary Base, Policy Rate)",
        "region": "NON_US",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.stat-search.boj.or.jp/ssi/mtshtml/ir01_m_1_en.html",
            "https://www.boj.or.jp/en/statistics/boj/other/mb/index.htm",
        ),
        "latency_tag": "T+1_daily_and_monthly",
        "pit_lag_days": 1,
        "pit_release_clock": "08:50 JST (Asia/Tokyo) Japan business days",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_boj_stat_series",
        "notes": "Direct BoJ statistical data complementing Japan MOF weekly foreign securities flow for yen carry-trade monitoring.",
    },
    "safe_gold_reserves": {
        "id": "safe_gold_reserves",
        "rank": 17,
        "name": "China SAFE / PBOC Official Reserve Assets (Monthly Gold Reserves in 10k Fine Troy Oz)",
        "region": "CN",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.safe.gov.cn/safe/whcb/index.html",
            "https://www.safe.gov.cn/safe/yhjsh/index.html",
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html",
        ),
        "latency_tag": "T+7_monthly",
        "pit_lag_days": 7,
        "pit_release_clock": "7th of each month 16:00 CST (Asia/Shanghai) official SAFE/PBOC disclosure",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_safe_gold_reserves",
        "notes": (
            "Official sovereign PBOC gold reserve tonnage & MoM tonne delta disclosure supporting gold "
            "institutional track (migrated off legacy 404 2020/1204/17772.html to verified HTTP-200 "
            "safe/whcb/index.html with safe/yhjsh/index.html FX settlement backup)."
        ),
    },
    "imf_datamapper": {
        "id": "imf_datamapper",
        "rank": 18,
        "name": "IMF DataMapper v1 Open API (WEO GDP Growth, Inflation, Fiscal Balance & Debt Ratios)",
        "region": "GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.imf.org/external/datamapper/api/v1/{INDICATOR}/{ISO3}",
        ),
        "latency_tag": "semi_annual_and_revisions",
        "pit_lag_days": 1,
        "pit_release_clock": "Semi-annual WEO/Fiscal Monitor updates (UTC)",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_imf_datamapper_json",
        "notes": "Keyless IMF DataMapper v1 sovereign macro indicator API supporting cross-country growth & fiscal comparisons.",
    },
    "pboc_tsf_m2": {
        "id": "pboc_tsf_m2",
        "rank": 19,
        "name": "PBOC Monthly Financial Statistics (Total Social Financing TSF & M1/M2 YoY Scissor)",
        "region": "CN",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html",
        ),
        "latency_tag": "T+15_monthly",
        "pit_lag_days": 15,
        "pit_release_clock": "Monthly 10th-15th 16:00-17:00 CST (Asia/Shanghai) official PBOC release",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_pboc_tsf_m2",
        "notes": "Official China credit impulse (社融存量同比/新增社融) and monetary activity scissor (M1 - M2).",
    },
    "amfi_india_nav": {
        "id": "amfi_india_nav",
        "rank": 20,
        "name": "AMFI India Official Daily Mutual Fund & Index ETF NAV Feed (NAVAll.txt)",
        "region": "NON_US",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.amfiindia.com/spages/NAVAll.txt",
        ),
        "latency_tag": "T+0_post_close",
        "pit_lag_days": 0,
        "pit_release_clock": "23:00 IST (Asia/Kolkata) India business days",
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_amfi_india_nav_txt",
        "notes": "Official zero-key semicolon-delimited India mutual fund NAV registry supplementing L4-sunset NSE API.",
    },
}

# ---------------------------------------------------------------------------
# L2 Probability Reference Sources (Strictly Non-L1 Advisory Only)
# ---------------------------------------------------------------------------

L2_REFERENCE_SOURCES: dict[str, dict[str, Any]] = {
    "prediction_market_odds": {
        "id": "prediction_market_odds",
        "name": "Polymarket & Kalshi Free No-Key Macro/Fed Odds",
        "tier": L2_PROBABILITY_TIER,
        "is_l1_official": False,
        "urls": (
            "https://gamma-api.polymarket.com/events?active=true&closed=false&tag_slug=economy&order=volume24hr&ascending=false&limit=15",
            "https://gamma-api.polymarket.com/events?active=true&closed=false&tag_slug=geopolitics&order=volume24hr&ascending=false&limit=15",
            "https://data-api.polymarket.com/v2/prices-history?tokenId={TOKEN_ID}",
            "https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker={SERIES_TICKER}&status=open",
        ),
        "kalshi_macro_series_tickers": ("KXFEDDECISION", "KXCPI", "KXGDP", "KXRECSSNBER"),
        "polymarket_liquidity_gate": {
            "min_vol24h_usd": 25_000.0,
            "min_liquidity_usd": 50_000.0,
            "max_spread": 0.04,
            "min_prob": 0.03,
            "max_prob": 0.97,
            "min_hours_to_end": 24.0,
        },
        "parser_module": "scripts.providers.l1_official_pack",
        "parser_fn": "parse_prediction_market_odds",
        "notes": "Strictly L2 crowd probability reference only; applies 4-stage Polymarket liquidity gate and Kalshi v2 *_fp macro series filtering; never overrides L1 official central bank/rate evidence.",
    },
}

# ---------------------------------------------------------------------------
# Wave 3 Verified L1 Expansion Catalog (Supplemental; preserves Top-12 + 8=20
# cardinality invariants on `L1_OFFICIAL_SOURCES` & `L1_EXTENDED_OFFICIAL_SOURCES`)
# ---------------------------------------------------------------------------

L1_WAVE3_EXPANSION_SOURCES: dict[str, dict[str, Any]] = {
    "damodaran_valuation_priors": {
        "id": "damodaran_valuation_priors",
        "name": "NYU Stern Damodaran Country ERP/CRP & 97-Industry Valuation Benchmarks",
        "region": "GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://pages.stern.nyu.edu/~adamodar/pc/datasets/ctrypremJuly26.xlsx",
            "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/wacc.html",
            "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/margin.html",
        ),
        "parser_module": "scripts.providers.damodaran_benchmarks",
        "parser_fn": "fetch_damodaran_priors_live",
        "pit_lag_days": 0,
    },
    "cn_hk_l1_official_suite": {
        "id": "cn_hk_l1_official_suite",
        "name": "CN/HK Verified HTTP-200 Official Pack (ChinaBond 9-Curve, HKEX IV%, CFETS, SHFE/SGE, SSE PCR, HKMA/C&SD)",
        "region": "CN_HK",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://yield.chinabond.com.cn/cbweb-mn/yc/searchYc",
            "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis",
            "https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ZQPZ_YSP_QQ_SJTJ_MRTJ_CX",
            "https://www.censtatd.gov.hk/api/get.php",
        ),
        "parser_module": "scripts.providers.cn_hk_l1_pack",
        "parser_fn": "parse_chinabond_yield_curves",
        "pit_lag_days": 0,
    },
    "global_l1_official_suite": {
        "id": "global_l1_official_suite",
        "name": "Global Verified HTTP-200 Official Pack (OFR FSI/STFM, NYFed SOFR p99-p50, MoF JGB/JPX, TWSE, NSDL, LBMA, TIC, PortWatch, GDELT)",
        "region": "GLOBAL",
        "tier": L1_OFFICIAL_TIER,
        "auth": "none",
        "urls": (
            "https://www.financialresearch.gov/financial-stress-index/data/fsi.csv",
            "https://markets.newyorkfed.org/api/rates/all/latest.json",
            "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv",
            "https://www.lbma.org.uk/downloads/vault-data/lbma-vault-holdings.xlsx",
            "https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/slt_table5.txt",
        ),
        "parser_module": "scripts.providers.global_l1_pack",
        "parser_fn": "parse_ofr_fsi_csv",
        "pit_lag_days": 1,
    },
}

# ---------------------------------------------------------------------------
# Explicit L4 Sunset Registry (All 10 Verified Physical/WAF/Paywall Barriers)
# ---------------------------------------------------------------------------

L4_SUNSET_REGISTRY: dict[str, dict[str, Any]] = {
    "northbound_daily_flow": {
        "id": "northbound_daily_flow",
        "rank": 1,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "regulatory_discontinued",
        "reason": "HKEX/CSRC abolished daily Stock Connect Northbound buy/sell net flow disclosure effective 2024-08-19.",
        "deprecated_patterns": (
            "hkex.com.hk/eng/csm/DailyStat/northbound_net_flow",
            "northbound_daily_net_buy",
        ),
        "replacement": "Quarterly HKEX Northbound shareholding disclosure + Southbound daily flow (`hkex_southbound_daily`) + Big-12 ETF & CFFEX positioning.",
        "replacement_l1_sources": ("hkex_southbound_daily", "a_share_etf_shares_and_margin", "cffex_rtj_and_ccpm"),
    },
    "hkex_ccass_di_bulk": {
        "id": "hkex_ccass_di_bulk",
        "rank": 2,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "waf_captcha",
        "reason": "HKEX CCASS Shareholding Search & DI bulk queries enforce interactive WAF/CAPTCHA challenges.",
        "deprecated_patterns": (
            "hkexnews.hk/sdw/search/searchsdw.aspx",
            "di.hkex.com.hk/di/NSSrchCorp.aspx",
        ),
        "replacement": "Manual spot check on major corporate events + HKEX Southbound daily Top-10 & SFC weekly short positions.",
        "replacement_l1_sources": ("hkex_southbound_daily", "sfc_weekly_short_positions"),
    },
    "comex_vault_direct": {
        "id": "comex_vault_direct",
        "rank": 3,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "akamai_waf_403",
        "reason": "CME Group delivery_reports (.xls) endpoints enforce Akamai Bot Manager HTTP 403 against headless clients.",
        "deprecated_patterns": (
            "cmegroup.com/delivery_reports/Gold_Stocks.xls",
            "cmegroup.com/delivery_reports/Silver_Stocks.xls",
        ),
        "replacement": "CFTC Disaggregated COT + SHFE registered warehouse stocks + SGE daily quotes + LBMA official benchmarks.",
        "replacement_l1_sources": ("cftc_tff_positioning", "eia_energy_and_crack_pack"),
    },
    "krx_data_daily": {
        "id": "krx_data_daily",
        "rank": 4,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "waf_session_wall",
        "reason": "data.krx.co.kr daily foreign/institutional investor trading API blocks automated non-browser sessions with WAF/session cookies.",
        "deprecated_patterns": (
            "data.krx.co.kr/comm/bldAttendant/getJsonData.cmd",
        ),
        "replacement": "Bank of Korea ECOS + Korea Customs 10-day semiconductor export releases + EWY ETF/KRW official FRED FX (`DEXKOUS`).",
        "replacement_l1_sources": ("fred_macro_32_pack", "non_us_official_pack"),
    },
    "nse_india_fii_dii": {
        "id": "nse_india_fii_dii",
        "rank": 5,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "cloudflare_waf_403",
        "reason": "nseindia.com FII/DII JSON endpoints enforce Cloudflare/Akamai HTTP 403 and cookie challenge walls.",
        "deprecated_patterns": (
            "nseindia.com/api/fiidiiTradeReact",
            "nseindia.com/api/equity-stockIndices",
        ),
        "replacement": "niftyindices.com static official index CSVs + AMFI official mutual fund NAV feeds + FRED `DEXINUS`.",
        "replacement_l1_sources": ("fred_macro_32_pack",),
    },
    "szse_etf_pcf_xml": {
        "id": "szse_etf_pcf_xml",
        "rank": 6,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "participant_gateway_only",
        "reason": "SZSE full ETF PCF creation/redemption XML files are distributed strictly via FTS institutional participant gateways, not public HTTP.",
        "deprecated_patterns": (
            "szse.cn/pcf/xml",
            "fts.szse.cn",
        ),
        "replacement": "SSE public PCF disclosures + official issuer daily NAV & exchange ETF share balance (`a_share_etf_shares_and_margin`).",
        "replacement_l1_sources": ("a_share_etf_shares_and_margin",),
    },
    "chinabond_full_credit_curves": {
        "id": "chinabond_full_credit_curves",
        "rank": 7,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "commercial_paywall",
        "reason": "ChinaBond full-rating AA-/A+ credit spread matrices and bond-level valuation sheets require paid commercial licensing.",
        "deprecated_patterns": (
            "chinabond.com.cn/commercial/full_credit_matrix",
            "yield.chinabond.com.cn/cbweb-mn/yc/full_credit_paid",
        ),
        "replacement": "Public ChinaBond CGB / CDB / AAA sovereign & policy-bank curves via `yield.chinabond.com.cn/cbweb-pbc-web`.",
        "replacement_l1_sources": (),
    },
    "dce_direct_and_cboe_cor1m": {
        "id": "dce_direct_and_cboe_cor1m",
        "rank": 8,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "waf_403_and_paid_404",
        "reason": "DCE direct quote scraping hits WAF HTTP 403, and Cboe COR1M_History.csv returns HTTP 404 (moved to paid Cboe DataShop).",
        "deprecated_patterns": (
            "cdn.cboe.com/api/global/us_indices/daily_prices/COR1M_History.csv",
            "COR1M_History.csv",
            "dce.com.cn/publicweb/quotesdata",
        ),
        "replacement": "Zero-cost 11-SPDR 20d realized pairwise correlation (`cboe.compute_spdr11_realized_correlation`) + compliant Sina/archive futures feeds.",
        "replacement_l1_sources": ("cboe_vol_surface_and_spdr11_corr",),
    },
    "paywalled_terminals_and_reddit": {
        "id": "paywalled_terminals_and_reddit",
        "rank": 9,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "paywall_and_api_shutdown",
        "reason": "SMM/Fastmarkets/I/B/E/S/Jisilu VIP require commercial seats, and unauthenticated Reddit .rss/.json endpoints return 403/429.",
        "deprecated_patterns": (
            "reddit.com/r/",
            "jisilu.cn/data/cbnew/cb_list_vip",
            "metal.com/api/vip",
            "fastmarkets.com/api",
        ),
        "replacement": "Top-12 L1 official sovereign/exchange sources + compliant zero-key L2 reference feeds (`L2_REFERENCE_SOURCES`).",
        "replacement_l1_sources": ("fred_macro_32_pack", "cftc_tff_positioning", "eia_energy_and_crack_pack"),
    },
    "full_pool_same_day_offshore_nav": {
        "id": "full_pool_same_day_offshore_nav",
        "rank": 10,
        "status": L4_SUNSET_STATUS,
        "barrier_type": "cross_timezone_physical",
        "reason": "Physical settlement clock gap prevents same-CST-day official T+0 NAV publication for US/EU/UCITS QDII & offshore funds.",
        "deprecated_patterns": (
            "same_day_t0_qdii_official_nav",
            "offshore_ucits_same_cst_nav",
        ),
        "replacement": "Honest Tier 1/2/3 NAV freshness badges + synchronous Fair-iNAV estimator using aligned underlying index & FX moves.",
        "replacement_l1_sources": ("cboe_vol_surface_and_spdr11_corr", "fred_macro_32_pack"),
    },
}


def get_l1_source(source_id: str) -> dict[str, Any]:
    """Return an L1 official source record (Top-12 or extended) by ID or raise KeyError."""
    if source_id in L1_OFFICIAL_SOURCES:
        return dict(L1_OFFICIAL_SOURCES[source_id])
    if source_id in L1_EXTENDED_OFFICIAL_SOURCES:
        return dict(L1_EXTENDED_OFFICIAL_SOURCES[source_id])
    raise KeyError(f"Unknown L1 official source ID: {source_id!r}")


def all_l1_official_sources() -> dict[str, dict[str, Any]]:
    """Return the combined catalog of Top-12 + extended verified zero-cost L1 official sources."""
    return {
        **{k: dict(v) for k, v in L1_OFFICIAL_SOURCES.items()},
        **{k: dict(v) for k, v in L1_EXTENDED_OFFICIAL_SOURCES.items()},
    }


def get_l4_sunset_entry(sunset_id: str) -> dict[str, Any]:
    """Return an L4 sunset registry record by ID or raise KeyError."""
    if sunset_id not in L4_SUNSET_REGISTRY:
        raise KeyError(f"Unknown L4 sunset ID: {sunset_id!r}")
    return dict(L4_SUNSET_REGISTRY[sunset_id])


def is_sunset_endpoint(url_or_key: str) -> dict[str, Any] | None:
    """Return the matching L4 sunset record if `url_or_key` hits a decommissioned L4 barrier."""
    needle = (url_or_key or "").strip().lower()
    if not needle:
        return None
    if needle in L4_SUNSET_REGISTRY:
        return dict(L4_SUNSET_REGISTRY[needle])
    for entry in L4_SUNSET_REGISTRY.values():
        for pattern in entry.get("deprecated_patterns") or ():
            if pattern.lower() in needle:
                return dict(entry)
    return None


def registry_summary() -> dict[str, Any]:
    """Return machine-readable counts and key lists for audit & health checks."""
    return {
        "l1_official_count": len(L1_OFFICIAL_SOURCES),
        "l1_official_ids": list(L1_OFFICIAL_SOURCES.keys()),
        "l1_extended_count": len(L1_EXTENDED_OFFICIAL_SOURCES),
        "l1_extended_ids": list(L1_EXTENDED_OFFICIAL_SOURCES.keys()),
        "l1_total_official_count": len(L1_OFFICIAL_SOURCES) + len(L1_EXTENDED_OFFICIAL_SOURCES),
        "l4_sunset_count": len(L4_SUNSET_REGISTRY),
        "l4_sunset_ids": list(L4_SUNSET_REGISTRY.keys()),
        "l2_reference_count": len(L2_REFERENCE_SOURCES),
        "l2_reference_ids": list(L2_REFERENCE_SOURCES.keys()),
        "all_l4_status_valid": all(
            v.get("status") == L4_SUNSET_STATUS for v in L4_SUNSET_REGISTRY.values()
        ),
    }


__all__ = [
    "L1_EXTENDED_OFFICIAL_SOURCES",
    "L1_OFFICIAL_SOURCES",
    "L1_OFFICIAL_TIER",
    "L1_WAVE3_EXPANSION_SOURCES",
    "L2_PROBABILITY_TIER",
    "L2_REFERENCE_SOURCES",
    "L4_SUNSET_REGISTRY",
    "L4_SUNSET_STATUS",
    "all_l1_official_sources",
    "get_l1_source",
    "get_l4_sunset_entry",
    "is_sunset_endpoint",
    "registry_summary",
]

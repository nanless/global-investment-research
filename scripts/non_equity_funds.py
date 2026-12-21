"""封存非股票标签基金的收盘、净值和报价来源，复算溢价及下一交易日试验。"""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from html import unescape
from http.client import HTTPException
import io
import json
from math import isfinite
from pathlib import Path
import re
from statistics import mean, median
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

if __package__:
    from . import equity_valuation_check as quotes, market_observations, quote_sessions
    from . import non_equity_commodities as commodities
    from . import non_equity_us_nav, non_equity_hk_nav
    from .non_equity_products import gain_interval
    from .fetch_kline_data import FT_UCITS_XID_MAP, UCITS_LONDON_USD_TICKERS, parse_ft_batch_series
    from .gir_core.http_transport import HostRateLimiter, fetch_bytes as transport_fetch_bytes
    from .gir_core.time_cst import parse_edition_id
    from .providers import http as issuer_http
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import equity_valuation_check as quotes, market_observations, quote_sessions
    import non_equity_commodities as commodities
    import non_equity_us_nav, non_equity_hk_nav
    from non_equity_products import gain_interval
    from fetch_kline_data import FT_UCITS_XID_MAP, UCITS_LONDON_USD_TICKERS, parse_ft_batch_series
    from gir_core.http_transport import HostRateLimiter, fetch_bytes as transport_fetch_bytes
    from gir_core.time_cst import parse_edition_id
    from providers import http as issuer_http
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_funds")
CST = ZoneInfo("Asia/Shanghai")
VENUES = {
    "境内场内": ("a-share", "CNY", "Asia/Shanghai"),
    "境内QDII": ("a-share", "CNY", "Asia/Shanghai"),
    "境内非QDII港股通": ("a-share", "CNY", "Asia/Shanghai"),
    "离岸港交所": ("hk-stock", "HKD", "Asia/Hong_Kong"),
    "离岸美股": ("us-stock", "USD", "America/New_York"),
    "爱尔兰UCITS": ("uk-stock", "USD", "Europe/London"),
}
ISHARES = {
    "SGOV": "us/products/314116/ishares-0-3-month-treasury-bond-etf",
    "TLT": "us/products/239454/ishares-20-year-treasury-bond-etf",
    "SHY": "us/products/239452/ishares-13-year-treasury-bond-etf",
    "USHY": "us/products/291299/ishares-broad-usd-high-yield-corporate-bond-etf",
    "IAUM": "us/products/306979/ishares-gold-trust-micro-iaum",
    "IB01": "uk/individual/en/products/307243/ishares-treasury-bond-0-1yr-ucits-etf-ib01",
    "IGLN": "uk/individual/en/products/258441/ishares-physical-gold-etc-fund",
    "IEMG": "us/products/244050/ishares-core-msci-emerging-markets-etf-iemg-us-class",
    "SOXX": "us/products/239705/ishares-semiconductor-etf-soxx",
    "CNDX": "uk/individual/en/products/253741/ishares-nasdaq-100-ucits-etf",
    "CSPX": "uk/individual/en/products/253743/ishares-core-s-p-500-ucits-etf-cspx",
    "SWDA": "uk/individual/en/products/251882/ishares-core-msci-world-ucits-etf-swda",
    "IUIT": "uk/individual/en/products/280510/ishares-s-p-500-information-technology-sector-ucits-etf",
}
ISHARES_EQUITY_NAV_CODES = frozenset({"IEMG", "SOXX", "CNDX", "CSPX", "SWDA", "IUIT"})
VANGUARD_PROFILE = "https://investor.vanguard.com/investment-products/etfs/profile/"
SATELLITE_VANGUARD_NAV = frozenset({"VWO", "VGK", "VXUS", "VT"})
VANGUARD_NAV_CODES = SATELLITE_VANGUARD_NAV | {"VBIL", "BND", "VTIP", "VOO", "VTI", "VUG", "VTV", "VIG"}
SSGA_NAV_CODES = frozenset({
    "SPYM", "XLK", "XLF", "XLE", "XLV", "XLP", "XLI", "XLC",
    "XLU", "XLY", "XLB", "XLRE", "GLDM", "GLD",
})
CLASS_NAMES = {
    "cash_mmf": "现金类",
    "fixed_income": "债券",
    "commodity": "商品期货",
    "gold": "黄金相关",
    "convertible_bond": "可转债",
    "reits": "房地产证券",
}
CLOCK = {
    "a-share": time(9, 15),
    "hk-stock": time(9),
    "us-stock": time(9, 30),
    "uk-stock": time(8),
}
WINDOW = 20
SZSE_REPORT = "https://www.szse.cn/api/report/ShowReport/data"
SSE_FUND_DAYK = "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/"
SSE_FUND_DAYK_QUERY = "select=date,open,high,low,close,volume,amount&begin=-10&end=-1"
ICBC_INDIA_NAV = "https://www.icbcubs.com.cn/gyrx-product/app/fund/netValue/getList?fundCode=164824"
CMF_ASIA_NAV = "https://static.cmfchina.com/web/fundDetail/520580/index.html"
INVESCO_CHINA_NAV = "https://www.igwfmc.com/main/jjcp/product.html"
INVESCO_NAV_CODES = frozenset({"159509", "513970", "513980"})


def szse_fund_url(code, table):
    return SZSE_REPORT + "?" + urlencode({"SHOWTYPE": "JSON", "CATALOGID": table, "TABKEY": "tab1", "txtDm": code})


def exchange_fund_price_url(code):
    if re.fullmatch(r"5\d{5}", code):
        return SSE_FUND_DAYK + code + "?" + SSE_FUND_DAYK_QUERY
    if re.fullmatch(r"1[56]\d{4}", code):
        return szse_fund_url(code, "1815_fund_child")
    return None


def domestic_nav_fields(code):
    fields = {}
    if re.fullmatch(r"5\d{5}", code):
        fields[f"https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode={code}"] = "NAV"
    elif re.fullmatch(r"1[56]\d{4}", code):
        fields[szse_fund_url(code, "1785_child")] = "nav_per_share"
    if code == "164824":
        fields[ICBC_INDIA_NAV] = "unitNetValue"
    if code == "520580":
        fields[CMF_ASIA_NAV] = "issuer_unit_nav"
    if code in INVESCO_NAV_CODES:
        fields[INVESCO_CHINA_NAV] = "issuer_unit_nav"
    return fields


def official_nav_fields(code, venue):
    if venue == "a-share":
        return domestic_nav_fields(code)
    if venue in {"us-stock", "uk-stock"} and code in ISHARES:
        return {"https://www.ishares.com/" + ISHARES[code]: "issuer_unit_nav"}
    if venue == "us-stock" and code in VANGUARD_NAV_CODES:
        return {VANGUARD_PROFILE + code.lower(): "navPrice"}
    if venue == "us-stock" and code in SSGA_NAV_CODES:
        return {market_observations.SSGA + code.lower() + ".xlsx": "ssga_unit_nav"}
    if venue == "us-stock" and code in non_equity_us_nav.VANECK_FUNDS:
        return {non_equity_us_nav.VANECK_FUNDS[code][0]: "vaneck_unit_nav"}
    if venue == "hk-stock" and code in non_equity_hk_nav.URL:
        return {non_equity_hk_nav.URL[code]: "hk_issuer_unit_nav"}
    return {}


def sse_fund_price(raw, code, start, goal):
    payload = json.loads(raw)
    if payload["code"] != code or not re.fullmatch(r"5\d{5}", code):
        raise ValueError("上交所日线的上市基金代码不符")
    series, liquidity, identity = [], None, None
    previous_day = ""
    for row in payload["kline"]:
        stamp, opening, high, low, close, volume, turnover = row
        day = datetime.strptime(str(stamp), "%Y%m%d").date().isoformat()
        prices = (opening, high, low, close)
        if (day <= previous_day or any(type(value) not in (int, float) or not isfinite(value) or value <= 0 for value in prices)
                or low > min(opening, close) or high < max(opening, close)):
            raise ValueError("上交所日线的日期顺序或OHLC不符")
        if type(volume) is not int or volume < 0 or type(turnover) not in (int, float) or not isfinite(turnover) or turnover < 0:
            raise ValueError("上交所成交数据无效")
        previous_day = day
        if not start <= day <= goal:
            continue
        if volume > 0:
            series.append([day, close])
        if day == goal:
            basis = {"code": code, "currency": "CNY", "observation_date": day}
            identity = {**basis, "field": "close", "value": close} if volume > 0 else None
            liquidity = {**basis, "field": "turnover", "value": turnover}
    return {"series": series, "price_identity": identity, "liquidity_identity": liquidity}


def szse_fund_rows(raw, code, table, required_columns, code_field):
    report, = json.loads(raw)
    meta = report["metadata"]
    if (meta["catalogid"] != table or meta["tabkey"] != "tab1"
            or any(meta["cols"].get(field) != label for field, label in required_columns.items())
            or not any(row["name"] == "txtDm" and row["defaultValue"] == code for row in meta["conditions"])):
        raise ValueError("深交所报告列、币种或产品不符")
    rows = report["data"]
    if not isinstance(rows, list) or any(row[code_field] != code for row in rows):
        raise ValueError("深交所回执基金代码不符")
    return rows


def _fund_rows(rows, code, day_key, value_key, start, goal):
    series = {}
    for row in rows:
        day = row[day_key]
        if date.fromisoformat(day).isoformat() != day or day in series:
            raise ValueError("报告日期无效或重复")
        series[day] = positive(row[value_key])
    visible = [[day, value] for day, value in sorted(series.items()) if start <= day <= goal]
    identities = [{"code": code, "currency": "CNY", "observation_date": day,
                   "field": value_key, "value": value} for day, value in visible]
    return {"series": visible, "nav_identities": identities}


def icbc_india_nav(raw, start, goal):
    payload = json.loads(raw)
    rows = payload["data"]["content"]
    if payload["code"] != "0000" or not isinstance(rows, list) or any(row["fundCode"] != "164824" for row in rows):
        raise ValueError("工银瑞信印度基金人民币份额不符")
    return _fund_rows(rows, "164824", "navDate", "unitNetValue", start, goal)


def cmf_asia_nav(raw, start, goal):
    page = raw.decode("utf-8")
    codes = re.findall(r'<span class="fund_code">\s*(\d{6})\s*</span>', page)
    if codes != ["520580"]:
        raise ValueError("招商利安新兴亚洲基金身份不符")
    headline = re.findall(r'<strong>\s*([\d.]+)\s*</strong>\s*</div>\s*<p>\s*单位净值\(([\d-]+)\)\s*</p>', page)
    if len(headline) != 1:
        raise ValueError("招商利安缺少带日期的唯一单位净值")
    price, day = headline[0]
    return _fund_rows([{"day": day, "issuer_unit_nav": price}], "520580", "day", "issuer_unit_nav", start, goal)


def invesco_listed_nav(raw, code, start, goal):
    if code not in INVESCO_NAV_CODES:
        raise ValueError("景顺长城基金不在已核人民币柜台范围")
    page = raw.decode("utf-8")
    cards = [card for card in re.split(r"<h1\b[^>]*>", page)[1:]
             if f'/main/jjcp/product/{code}/detail.html' in card.partition("</h1>")[0]
             and ("基金代码：" + code) in card.partition("</h1>")[0]]
    if len(cards) != 1:
        raise ValueError("景顺长城目录未能唯一标识基金")
    card = cards[0]
    values = re.findall(r'<div class="l2">\s*<span[^>]*>\s*([\d.]+)\s*</span>', card)
    days = re.findall(r'净值日期：</span>\s*(\d{4}-\d{2}-\d{2})\s*</p>', card)
    if len(values) != 1 or len(days) != 1:
        raise ValueError("景顺长城目录未提供唯一估值日单位净值")
    return _fund_rows([{"day": days[0], "issuer_unit_nav": values[0]}], code, "day", "issuer_unit_nav", start, goal)


def szse_fund_nav(raw, code, start, goal):
    rows = szse_fund_rows(raw, code, "1785_child", {"nav_date": "净值日期", "nav_per_share": "单位基金净值<br>(元)"}, "fund_code")
    return _fund_rows(rows, code, "nav_date", "nav_per_share", start, goal)


def szse_fund_price(raw, code, start, goal):
    rows = szse_fund_rows(raw, code, "1815_fund_child", {"ss": "今收", "cjje": "成交金额<br>(万元)"}, "zqdm")
    parsed = _fund_rows(rows, code, "jyrq", "ss", start, goal)
    liquidity = None
    for row in rows:
        if row["jyrq"] == goal:
            amount = float(row["cjje"].replace(",", "")) * 10_000
            if not isfinite(amount) or amount < 0:
                raise ValueError("深交所基金成交金额无效")
            liquidity = {"code": code, "currency": "CNY", "observation_date": goal,
                         "field": "turnover", "value": round(amount, 2)}
    return {"series": parsed["series"], "liquidity_identity": liquidity,
            "price_identity": next((r for r in parsed["nav_identities"] if r["observation_date"] == goal), None)}


_NO_RATE_LIMIT = HostRateLimiter(default_interval_s=0.0, host_intervals={})


def yahoo_url(symbol, goal, start):
    lo = int(
        datetime.combine(
            date.fromisoformat(start) - timedelta(days=1), time(), timezone.utc
        ).timestamp()
    )
    hi = int(
        datetime.combine(
            date.fromisoformat(goal) + timedelta(days=2), time(), timezone.utc
        ).timestamp()
    )
    return (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + symbol
        + "?"
        + urlencode(
            {"period1": lo, "period2": hi, "interval": "1d", "events": "div,splits"}
        )
    )


def get(url, data=None, referer=None):
    if url.startswith("https://www.ishares.com/") and data is None:
        return issuer_http.fetch_bytes(url, timeout=9, retries=2)[0]
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    if data is not None:
        headers["Content-Type"] = "application/json"
    return transport_fetch_bytes(
        url,
        headers=headers,
        data=data,
        timeout=9,
        retries=1,
        backoff_base=0.25,
        rate_limiter=_NO_RATE_LIMIT,
        opener=urlopen,
    )


def exposure(row):
    c = row["code"]
    if c in {"GDX", "517520", "159562"}:
        return "金矿公司股票", "矿价、产量、成本、当地汇率与股票估值共同作用"
    if c == "XLRE":
        return (
            "上市房地产股票",
            "房地产公司与上市信托的股价及分派，受融资成本、出租率和租金影响",
        )
    if c == "IGLN":
        return (
            "实物黄金担保证券",
            "金属权益、托管费及交易币种；法律结构为有抵押债务证券",
        )
    if row["asset_class"] == "gold":
        return "实物黄金敞口", "当地金价、黄金持有量、交易溢价、费用与定盘时点"
    if c == "511360":
        return "短期信用债", "信用利差、短端资金利率、组合久期及申赎流动性"
    if c == "USFR":
        return "美国浮息国债", "重定价日、短券参考利率、利差与分配"
    if c in {"VBIL", "SGOV", "IB01"}:
        return "超短国债", "票据折价、剩余期限、现金分配或份额累积、币种"
    if c == "VTIP":
        return "短期通胀保值国债", "实际收益率、通胀指数滞后和实际久期"
    if row["asset_class"] == "cash_mmf":
        return "货币市场基金", "计息或收益结转方式、短端利率、交易价与赎回条件"
    if c in {"511090", "511130", "511260", "TLT", "SHY"}:
        return (
            "固定利率国债",
            "剩余年限、票息、名义利率曲线、拍卖供给与久期。长债对同幅利率变化更敏感",
        )
    if c in {"551500", "551520", "159600"}:
        return "高评级科创债", "发行人偿债能力、行业集中度、信用利差、流动性与剩余期限"
    if c in {"511110", "511030", "511070", "USHY"}:
        return (
            "高收益公司债" if c == "USHY" else "公司信用债"
        ), "国债基准曲线、信用利差、违约或降级、回收率、行业及赎回条款"
    if c in {"511520", "511580"}:
        return (
            "政策金融债或国债组合",
            "政策行债与国债曲线、资产配比、利差、剩余期限、场内成交与申赎",
        )
    if c == "511220":
        return "城投债", "区域财政、偿债现金流、再融资与到期分布、信用利差、组合久期"
    if c == "BND":
        return (
            "美国综合投资级债",
            "国债、公司债及按揭支持证券权重，信用利差、提前还款、久期与曲线",
        )
    if row["asset_class"] == "fixed_income":
        return "债券组合", "期限结构、利率久期、信用利差、分配及持仓范围"
    if row["asset_class"] == "convertible_bond":
        return "可转换债券组合", "转股价值、信用底价、强赎条款、股性及持仓权重"
    if row["asset_class"] == "commodity":
        return "商品期货组合", "标的合约、展期方向、保证金现金收益与场内折溢价"
    return (
        CLASS_NAMES.get(row["asset_class"], row["asset_class"]),
        "按基金合同核实资产与分派",
    )


def series_date(value):
    for pattern in ("%b %d, %Y", "%d/%b/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    raise ValueError("净值日期格式未识别")


def ishares_nav(raw, code):
    html = raw.decode()
    docs = re.findall(
        r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S
    )
    data = next(json.loads(d)["@graph"] for d in docs if '"@graph"' in d)
    tickers = {
        v.get("value")
        for r in data
        for v in r.get("identifier", [])
        if isinstance(v, dict) and v.get("propertyID") == "ticker"
    }
    if code not in tickers and not (
        code == "IGLN" and "SGLN" in tickers and '"IGLN LN"' in unescape(html)
    ):
        raise ValueError("发行人份额或交易柜台不一致")
    props = [p for r in data for p in r.get("additionalProperty", [])]
    nav_candidates = props
    if code in ISHARES_EQUITY_NAV_CODES:
        members = [row for row in data if any(v.get("propertyID") == "ticker" and v.get("value") == code
                                             for v in row.get("identifier", ()) if isinstance(v, dict))]
        if len(members) != 1:
            raise ValueError("发行人页面含重复的基金身份")
        fund_id = members[0]["@id"]
        provider_path = ISHARES[code].split("/products/")[1].split("/", 1)[0]
        if not re.fullmatch(r"https?://www\.ishares\.com/.+/products/" + provider_path + r"/[^#]+#fund", fund_id):
            raise ValueError("基金份额标识未与发行人产品编号匹配")
        if code in {"CNDX", "CSPX", "SWDA", "IUIT"}:
            counter = UCITS_LONDON_USD_TICKERS.get(code, code)
            if f'"{counter} LN"' not in unescape(html):
                raise ValueError("发行人页面缺少伦敦美元柜台")
        nav_candidates = [prop for row in data if row.get("@id") == fund_id.removesuffix("#fund") + "#key-datapoints"
                          for prop in row.get("additionalProperty", ())]
    nav, = [p for p in nav_candidates if p.get("name") == "NAV as of" and p.get("unitText") == "USD"]
    value = str(nav["value"])
    if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value):
        raise ValueError("iShares的美元单位净值格式有误")
    points = [[series_date(nav["valueReference"]["value"]), positive(value.replace(",", ""))]]
    fields = []
    labels = {
        "30 Day SEC Yield as of": "30天标准化收益率",
        "12m Trailing Yield as of": "过去12个月分配收益率",
        "Average Yield to Maturity": "平均到期收益率",
    }
    for p in props:
        if (
            p.get("name") in labels
            and p.get("valueReference")
            and re.fullmatch(r"-?[\d.]+%?", str(p.get("value")))
        ):
            fields.append(
                {
                    "label": labels[p["name"]],
                    "value": float(str(p["value"]).rstrip("%")),
                    "unit": "%",
                    "day": series_date(p["valueReference"]["value"]),
                }
            )
    # The issuer reports portfolio statistics on a different date from its SEC yield.
    metrics = {
        "modelOad": ("有效久期", "年"),
        "weightedAvgLife": ("加权平均到期时间", "年"),
        "optionAdjustedSpread": ("期权调整利差", "基点"),
    }
    hydrated = unescape(html)
    for key, (label, unit) in metrics.items():
        for match in re.finditer(r'"' + key + r'"\s*:\s*', hydrated):
            try:
                record = json.JSONDecoder().raw_decode(hydrated[match.end() :])[0]
                if (
                    not isinstance(record, dict)
                    or record.get("fullName") != "fundamentalsAndRisk." + key
                ):
                    continue
                value = float(record["value"])
                as_of = (
                    datetime.strptime(str(record["asOfDate"]), "%Y%m%d")
                    .date()
                    .isoformat()
                )
                if isfinite(value):
                    fields.append(
                        {"label": label, "value": value, "unit": unit, "day": as_of}
                    )
                    break
            except (ValueError, KeyError, TypeError):
                continue
    return points, fields


def positive(value):
    n = float(value)
    if not isfinite(n) or n <= 0:
        raise ValueError("数值不是有限正数")
    return n


def listing_metadata(product):
    """Keep permanent catalogue IDs separate from the actual London quote counter."""
    if product.get("channel") != "爱尔兰UCITS":
        return {}
    code = product["code"]
    ticker = UCITS_LONDON_USD_TICKERS.get(code, code)
    isin = re.search(r"\bIE[A-Z0-9]{10}\b", str(product.get("yield_or_pe", "")))
    return {
        "listing_code": ticker, "listing_venue": "LSE", "quote_currency": "USD", "quote_unit": "USD",
        "listing_channel": "爱尔兰实物金 ETC" if code == "IGLN" else "爱尔兰 UCITS",
        **({"isin": isin.group(0)} if isin else {}),
    }


def symbol_for(code, venue):
    if venue == "a-share":
        return code + (".SZ" if code.startswith("1") else ".SS")
    if venue == "hk-stock":
        return str(int(code)).zfill(4) + ".HK"
    if venue == "uk-stock":
        return UCITS_LONDON_USD_TICKERS.get(code, code) + ".L"
    return code


def parse_chart(data, symbol, currency, zone, start, goal):
    chart = json.loads(data)["chart"]["result"][0]
    m = chart["meta"]
    if (
        m["symbol"] != symbol
        or m["currency"] != currency
        or m["exchangeTimezoneName"] != zone
    ):
        raise ValueError("标识、币种或交易所时区不符")
    clock = ZoneInfo(zone)

    def day(t):
        return datetime.fromtimestamp(t, clock).date().isoformat()

    ohlc = chart["indicators"]["quote"][0]
    timestamps = chart["timestamp"]
    if not len(timestamps) == len(ohlc["close"]) == len(ohlc["volume"]):
        raise ValueError("日线字段长度不符")
    rows = []
    for t, close, vol in zip(timestamps, ohlc["close"], ohlc["volume"]):
        d = day(t)
        if start <= d <= goal and close and vol and vol > 0:
            rows.append([d, round(positive(close), 6)])
    if len(dict(rows)) != len(rows):
        raise ValueError("交易日重复")
    splits = sorted(
        day(v["date"])
        for v in chart.get("events", {}).get("splits", {}).values()
        if day(v["date"]) <= goal
    )
    intraday = None
    t = m.get("regularMarketTime")
    if t and m.get("regularMarketPrice"):
        intraday = {
            "at": datetime.fromtimestamp(t, clock).isoformat(),
            "value": positive(m["regularMarketPrice"]),
            "delay_minutes": m.get("exchangeDataDelayedBy"),
        }
    return rows, splits, intraday


def source(label, url, rows, **extra):
    return {"name": label, "url": url, "series": rows, **extra}


def huabao_income(raw, goal):
    html = raw.decode()
    if not re.search(r'id="product_code"[^>]*>\s*511990\s*<', html) or not re.search(
        r'id="f_nav_511990"[^>]*>.*?百份收益.*?</tr>', html, re.S
    ):
        raise ValueError("货币基金身份或百份收益口径不符")
    body = re.search(r'<tbody id="navList"[^>]*>(.*?)</tbody>', html, re.S)
    if body is None:
        raise ValueError("货币基金历史收益表缺失")
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S):
        fields = [
            unescape(re.sub(r"<[^>]+>", "", v)).strip()
            for v in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        ]
        if (
            len(fields) == 3
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", fields[0])
            and fields[0] <= goal
        ):
            day, annual, income = fields
            if not annual.endswith("%"):
                raise ValueError("七日年化缺少百分比单位")
            annual, income = float(annual[:-1]), float(income)
            if not all(isfinite(v) for v in (annual, income)):
                raise ValueError("货币基金收益格式无效")
            return {
                "series": [],
                "metrics": [
                    {
                        "label": "每百份已实现收益",
                        "value": income,
                        "unit": "元/百份",
                        "day": day,
                    },
                    {"label": "过去七日年化", "value": annual, "unit": "%", "day": day},
                ],
            }
    return {"series": []}


def gld_reference(raw, goal):
    records = commodities.workbook_rows(raw, "US GLD Historical Archive")
    head = {v: k for k, v in records[0].items()}
    labels = (
        (
            "Indicative Price per Share at 4:15pm NYT",
            "发行人纽约16:15指示性份额价值",
            "美元",
        ),
        (
            "Mid point of bid/ask spread at 4:15pm NYT",
            "发行人纽约16:15买卖中间价",
            "美元",
        ),
        (
            "Premium/Discount of GLD Mid Point vs Indicative Value of GLD at 4:15pm NYT",
            "发行人同一时刻中间价相对指示值偏离",
            "%",
        ),
    )
    for row in reversed(records[1:]):
        try:
            day = datetime.strptime(row[head["Date"]], "%d-%b-%Y").date().isoformat()
            if day > goal or float(row[head["Daily Share Volume"]]) <= 0:
                continue
        except (ValueError, KeyError):
            continue
        metrics = [
            {
                "label": label,
                "value": float(row[head[raw_label]]),
                "unit": unit,
                "day": day,
            }
            for raw_label, label, unit in labels
        ]
        implied = 100 * (metrics[1]["value"] / metrics[0]["value"] - 1)
        if abs(implied - metrics[2]["value"]) > 0.002:
            raise ValueError("GLD发行人同刻偏离无法复算")
        return {
            "series": [[day, positive(row[head["NAV/Share at 10:30am NYT"]])]],
            "metrics": metrics,
        }
    return {"series": []}


def fund_nav(code, venue, goal, start, receipts):
    if venue == "a-share":
        if re.fullmatch(r"1[56]\d{4}", code):
            receipts.append(attempt("深交所基金净值", szse_fund_url(code, "1785_child"),
                                    lambda raw: szse_fund_nav(raw, code, start, goal), "https://www.szse.cn/"))
        if code == "164824":
            receipts.append(attempt("工银瑞信印度基金人民币单位净值", ICBC_INDIA_NAV,
                                    lambda raw: icbc_india_nav(raw, start, goal), "https://www.icbcubs.com.cn/"))
        if code == "520580":
            receipts.append(attempt("招商基金人民币单位净值", CMF_ASIA_NAV,
                                    lambda raw: cmf_asia_nav(raw, start, goal), "https://static.cmfchina.com/"))
        if code in INVESCO_NAV_CODES:
            receipts.append(attempt("景顺长城基金人民币单位净值", INVESCO_CHINA_NAV,
                                    lambda raw: invesco_listed_nav(raw, code, start, goal), "https://www.igwfmc.com/"))
        if code == "511990":
            receipts.append(
                attempt(
                    "华宝基金已实现收益",
                    "https://www.fsfund.com/fund/511990/fundDetail.shtml",
                    lambda raw: huabao_income(raw, goal),
                )
            )
        else:
            base = "https://api.fund.eastmoney.com/f10/lsjz?"
            params = {
                "fundCode": code,
                "pageSize": 20,
                "startDate": start,
                "endDate": goal,
            }

            def domestic(raw):
                data = json.loads(raw)
                rows = data["Data"]["LSJZList"]
                if data.get("ErrCode", 0) != 0:
                    raise ValueError("净值分发接口未返回正常状态")
                return {
                    "series": sorted(
                        [r["FSRQ"], positive(r["DWJZ"])]
                        for r in rows
                        if start <= r["FSRQ"] <= goal
                        and r.get("DWJZ") not in ("", "--", None)
                    ),
                    "count": int(data["TotalCount"]),
                }

            first = attempt(
                "基金净值分发（天天基金）",
                base + urlencode({**params, "pageIndex": 1}),
                domestic,
                "https://fundf10.eastmoney.com/",
            )
            receipts.append(first)
            for page in range(2, min(20, (first.get("count", 0) + 19) // 20) + 1):
                receipts.append(
                    attempt(
                        "基金历史净值分发",
                        base + urlencode({**params, "pageIndex": page}),
                        domestic,
                        "https://fundf10.eastmoney.com/",
                    )
                )
        if code.startswith("5"):
            url = (
                "https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode="
                + code
            )

            def pcf(raw):
                doc = ET.fromstring(raw)
                if doc.findtext("FundInstrumentID") != code:
                    raise ValueError("申赎清单份额不符")
                previous = (
                    datetime.strptime(doc.findtext("PreTradingDay"), "%Y%m%d")
                    .date()
                    .isoformat()
                )
                issue = (
                    datetime.strptime(doc.findtext("TradingDay"), "%Y%m%d")
                    .date()
                    .isoformat()
                )
                if previous >= issue or previous > goal:
                    raise ValueError("清单的适用日或前交易日超出观察范围")
                return _fund_rows([{"day": previous, "NAV": doc.findtext("NAV")}], code, "day", "NAV", start, goal)

            receipts.append(
                attempt("上交所申赎清单前日净值", url, pcf, "https://www.sse.com.cn/")
            )
    elif venue == "hk-stock":
        url = "https://www.etnet.com.hk/www/eng/etf/etf_detail.php?etfcode=" + code

        def hk_distributed(raw):
            text = " ".join(
                unescape(re.sub(r"<[^>]*>", " ", raw.decode("utf-8"))).split()
            )
            if not re.search(r"(?<![0-9])" + code + r"(?![0-9])", text):
                raise ValueError("香港交易柜台未核实")
            m = re.search(r"Net Asset Value ([0-9,.]+) HKD \(As at ([0-9/]+)\)", text)
            if not m:
                raise ValueError("未见港元柜台的注明日期净值")
            return [
                [
                    datetime.strptime(m[2], "%d/%m/%Y").date().isoformat(),
                    positive(m[1].replace(",", "")),
                ]
            ]

        receipts.append(attempt("经济通转发的港元柜台净值", url, hk_distributed))
    elif code in ISHARES:
        url = "https://www.ishares.com/" + ISHARES[code]

        def issuer(raw):
            nav, fields = ishares_nav(raw, code)
            identities = [{"code": code, "currency": "USD", "observation_date": dated, "field": "issuer_unit_nav", "value": value}
                          for dated, value in nav]
            return {"series": nav, "metrics": fields, "nav_identities": identities}

        receipts.append(attempt("贝莱德份额资料", url, issuer))
    elif code in VANGUARD_NAV_CODES:
        receipts.append(attempt("先锋基金官方净值", VANGUARD_PROFILE + code.lower(),
                                lambda raw: vanguard_nav(raw, code)))
    elif code in SSGA_NAV_CODES:
        url = market_observations.SSGA + code.lower() + ".xlsx"

        def ssga_issuer(raw):
            series = market_observations.nav_history(raw, code, start, goal)
            identities = [{"code": code, "currency": "USD", "observation_date": dated,
                           "field": "ssga_unit_nav", "value": value} for dated, value in series]
            return {"series": series, "nav_identities": identities}

        receipts.append(attempt("道富历史单位净值", url, ssga_issuer))

    if code == "GLD":
        receipts.append(
            attempt(
                "SPDR历史报价与同刻指示价值",
                commodities.GLD_ARCHIVE,
                lambda raw: gld_reference(raw, goal),
                commodities.GLD_HOME,
            )
        )


def vanguard_nav(raw, code):
    """Read the issuer's dated unit NAV alongside its US ticker from the same data object."""
    content = unescape(raw.decode())
    tag = re.search(r"data-vgn-funds-profile='(.*?)'", content, re.S)
    if tag is None:
        raise ValueError("发行人页面缺少基金净值数据")
    record = json.JSONDecoder().raw_decode(content[tag.start(1):])[0]
    overview = record["overview"]
    amount = overview["navPrice"]
    if record["dashboard"]["ticker"] != code or not isinstance(amount, str) or not amount.startswith("$"):
        raise ValueError("发行人证券简称或美元净值口径不符")
    observed = series_date(overview["navPriceAsOfDate"])
    value = positive(amount[1:].replace(",", ""))
    return {"series": [[observed, value]],
            "nav_identity": {"code": code, "currency": "USD", "observation_date": observed,
                             "field": "navPrice", "value": value}}


def attempt(label, url, parse, referer=None, body=None):
    try:
        raw = get(url, data=body, referer=referer)
        received = datetime.now(CST).isoformat(timespec="seconds")
        result = parse(raw)
        extras = result if isinstance(result, dict) else {"series": result}
        return {
            "name": label,
            "url": url,
            "response_sha256": sha256(raw).hexdigest(),
            "received_at": received,
            **extras,
        }
    except (
        OSError,
        HTTPException,
        ValueError,
        KeyError,
        IndexError,
        StopIteration,
        TypeError,
        AttributeError,
        ET.ParseError,
        BadZipFile,
        OverflowError,
    ) as exc:
        return source(label, url, [], issue=type(exc).__name__)


def target(venue, cutoff, rules):
    zone = next(z for v, c, z in VENUES.values() if v == venue)
    day = cutoff.astimezone(ZoneInfo(zone)).date()
    for _ in range(28):
        if quote_sessions.closing_quote_available(
            day.isoformat(), venue, cutoff.isoformat(), rules
        ):
            return day.isoformat()
        day -= timedelta(days=1)
    raise ValueError("近期没有可用的收盘日期")


def following(venue, day, rules):
    cursor = date.fromisoformat(day)
    for _ in range(28):
        cursor += timedelta(days=1)
        if quote_sessions.closing_quote_available(
            cursor.isoformat(), venue, cursor.isoformat(), rules
        ):
            return cursor.isoformat()
    raise ValueError("找不到后续交易日")


def nasdaq_days(raw, code):
    out = json.loads(raw)["data"]
    if out["symbol"] != code:
        raise ValueError("交易代码不符")
    days = []
    for row in out["tradesTable"]["rows"]:
        volume = str(row.get("volume", "")).replace(",", "")
        close = str(row.get("close", "")).replace("$", "").replace(",", "")
        if (
            not re.fullmatch(r"\d+(?:\.\d+)?", volume)
            or float(volume) <= 0
            or close in {"N/A", "--", "", "None"}
        ):
            continue
        days.append([series_date(row["date"]), positive(close)])
    return sorted(days)


def sina_days(raw, start, goal):
    found = re.search(r"var\s+_kline\s*=\s*\((\[.*?\])\)\s*;?\s*$", raw.decode(), re.S)
    if not found:
        raise ValueError("新浪历史报价回执格式无效")
    return [
        [row["day"], positive(row["close"])]
        for row in json.loads(found[1])
        if start <= row["day"] <= goal and float(row["volume"]) > 0
    ]


def ft_fund_price_request(code):
    """Construct the exact product-specific FT history POST body used for the receipt."""
    return json.dumps({
        "days": 28,
        "dataNormalized": False,
        "dataPeriod": "Day",
        "dataInterval": 1,
        "realtime": False,
        "yFormat": "0.###",
        "timeServiceFormat": "JSON",
        "returnDateType": "ISO8601",
        "elements": [{"Label": code, "Type": "price", "Symbol": FT_UCITS_XID_MAP[code]}],
    }).encode()


def collect(item, cutoff, rules):
    code = item["code"]
    venue, ccy, zone = VENUES[item["channel"]]
    goal = target(venue, cutoff, rules)
    start = (date.fromisoformat(goal) - timedelta(days=230)).isoformat()
    symbol = symbol_for(code, venue)
    url = yahoo_url(symbol, goal, start)

    def primary(raw):
        series, actions, intraday = parse_chart(raw, symbol, ccy, zone, start, goal)
        return {"series": series, "split_dates": actions, "spot": intraday}

    price = attempt("雅虎财经当地有成交日线", url, primary)
    if venue == "uk-stock":
        url = "https://markets.ft.com/data/chartapi/series"
        body = ft_fund_price_request(code)

        def ft_prices(raw):
            text = raw.decode()
            entries = json.loads(text)["Elements"]
            xid = FT_UCITS_XID_MAP[code]
            if len(entries) != 1 or not isinstance(entries[0], dict):
                raise ValueError("金融时报响应未唯一识别请求的伦敦柜台")
            element = entries[0]
            if (element.get("Label"), element.get("Symbol"), element.get("ExchangeId"), element.get("Currency")) != (code, xid, "LSE", ccy):
                raise ValueError("金融时报响应的柜台标识、交易所或币种不符")
            by_label = parse_ft_batch_series(text)
            if set(by_label) != {code}:
                raise ValueError("金融时报响应未唯一识别请求的伦敦柜台")
            return {"series": [[r[0], r[4]] for r in by_label[code] if r[0] <= goal],
                    "ft_request": {"fund_code": code, "xid": xid, "body_sha256": sha256(body).hexdigest(),
                                   "response_label": element["Label"], "response_xid": element["Symbol"],
                                   "response_exchange": element["ExchangeId"], "response_currency": element["Currency"]}}

        alt = attempt("金融时报伦敦日线", url, ft_prices, "https://markets.ft.com/", body)
    else:
        ticker = (
            ("sz" if code.startswith("1") else "sh") + code
            if venue == "a-share"
            else ("hk" + code if venue == "hk-stock" else "us" + code)
        )
        url = "https://qt.gtimg.cn/q=" + ticker

        def tick(raw):
            q = quotes.parse_tencent(
                raw.decode("gb18030", "replace"), ticker, venue, goal, rules
            )
            return [[goal, q["close"]]] if q else []

        alt = attempt("腾讯收盘报价", url, tick)
    historical_alternate = None
    if venue == "us-stock":
        nurl = (
            "https://api.nasdaq.com/api/quote/"
            + code
            + "/historical?"
            + urlencode(
                {"assetclass": "etf", "fromdate": start, "todate": goal, "limit": 500}
            )
        )

        exchange = attempt(
            "纳斯达克基金日线",
            nurl,
            lambda raw: nasdaq_days(raw, code),
            "https://www.nasdaq.com/",
        )
        historical_alternate = exchange
        if exchange["series"] and not alt["series"]:
            alt = exchange
    history = None
    # Some Yahoo mainland feeds contain only the newest bar. Obtain an unadjusted parallel history.
    if venue in {"a-share", "hk-stock"}:
        ticker = (
            "hk" if venue == "hk-stock" else ("sz" if code.startswith("1") else "sh")
        ) + code
        url = "https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param=" + ",".join(
            (ticker, "day", start, goal, "240", "")
        )

        def raw_days(body):
            rows = json.loads(body)["data"][ticker]["day"]
            return [
                [r[0], positive(r[2])]
                for r in rows
                if start <= r[0] <= goal and float(r[5]) > 0
            ]

        history = attempt("腾讯未复权历史日线", url, raw_days)
        historical_alternate = history.copy()
        if len(history["series"]) > len(price["series"]):
            history["cross_history"] = price
    else:
        history = None
    # Mainland feeds with no Yahoo history need two independent dated closes on missed days.
    if venue == "a-share" and len(price["series"]) < 40:
        ticker = ("sz" if code.startswith("1") else "sh") + code
        url = (
            "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_kline=/CN_MarketDataService.getKLineData?"
            + urlencode({"symbol": ticker, "scale": 240, "ma": "no", "datalen": 240})
        )
        historical_alternate = [
            historical_alternate,
            attempt(
                "新浪境内证券历史日线",
                url,
                lambda raw: sina_days(raw, start, goal),
                "https://finance.sina.com.cn/",
            ),
        ]
    distributed_price = price
    exchange_price = None
    if venue == "a-share" and (display := exchange_fund_price_url(code)):
        shanghai = code.startswith("5")
        exchange = "上交所" if shanghai else "深交所"
        parser = sse_fund_price if shanghai else szse_fund_price
        referer = "https://www.sse.com.cn/" if shanghai else "https://www.szse.cn/"
        exchange_price = attempt(exchange + "基金未复权收盘和成交金额", display,
                                 lambda raw: parser(raw, code, start, goal), referer)
        has_exchange_close = goal in verified_series(exchange_price, goal)
        if has_exchange_close:
            if goal not in verified_series(alt, goal):
                alt = price
            price = exchange_price
    nav = []
    if code in {"GDX", "SMH", "USFR"}:
        dated_closes = {d for d, price_value in price["series"] if price_value > 0}
        nav.extend(non_equity_us_nav.fetch(code, trading_days=dated_closes))
    else:
        fund_nav(code, venue, goal, start, nav)
        if venue == "hk-stock" and code in non_equity_hk_nav.URL:
            for hk_rec in non_equity_hk_nav.fetch(
                code, trading_days={d for d, value in price["series"] if value > 0}
            ):
                if hk_rec.get("series") and not hk_rec.get("nav_identities"):
                    hk_rec = {
                        **hk_rec,
                        "nav_identities": [
                            {"code": code, "currency": "HKD", "observation_date": d,
                             "field": "hk_issuer_unit_nav", "value": v}
                            for d, v in hk_rec["series"]
                        ],
                    }
                nav.append(hk_rec)
    return {
        "code": code,
        "name": item["name"],
        "asset_class": item["asset_class"],
        "channel": item["channel"],
        "tracking_index": item["tracking_index"],
        "fee": item["fee_total_pct"],
        "fee_sources": [
            e for e in item.get("evidence", []) if e.get("field") == "fee_total_pct"
        ],
        "gold_locked": item["gold_locked"],
        "venue": venue,
        "currency": ccy,
        "goal": goal,
        "price": price,
        "alternate": alt,
        "exchange_price": exchange_price,
        "distributed_price": distributed_price,
        "long_price": history,
        "historical_alternate": historical_alternate,
        "nav": nav,
    }


def store(root, data):
    content = quotes.encoded(data)
    digest = sha256(content).hexdigest()
    folder = root / DIR
    if not any(r["close"] is not None for r in evaluate(data)["rows"]):
        raise ValueError("全部目标日收盘缺失，沿用上次快照")
    with state_write_lock(root):
        pointer = folder / "latest.json"
        if pointer.exists():
            prior = read_frozen(root, json.loads(pointer.read_bytes())["sha256"])
            if (
                prior["captured_at"] > data["captured_at"]
                or prior["quote_cutoff"] > data["quote_cutoff"]
            ):
                raise ValueError("较新的采集已经保存")
        install_locked(
            root,
            [
                (folder / (digest + ".json"), content),
                (pointer, quotes.encoded({"sha256": digest})),
            ],
        )
    return digest


def retain_failed_nav(root, rows):
    failed = {
        (r["code"], r["currency"], source["url"]): r
        for r in rows
        for source in r["nav"]
        if not source["series"] and (source.get("error") or source.get("issue"))
    }
    if not failed:
        return
    with state_read_lock(root):
        archives = [
            (path.stem, read_frozen(root, path.stem))
            for path in (root / DIR).glob("*.json")
            if path.name != "latest.json"
        ]
    for digest, prior in sorted(
        archives, key=lambda entry: entry[1]["captured_at"], reverse=True
    ):
        for row in prior["rows"]:
            for source in row["nav"]:
                key = (row["code"], row["currency"], source["url"])
                if key not in failed or not source["series"]:
                    continue
                current = failed.pop(key)
                current["nav"].append(
                    {
                        **source,
                        "received_at": source.get("received_at", prior["captured_at"]),
                        "retained_from": source.get("retained_from", digest),
                    }
                )
        if not failed:
            break


def capture(root):
    cutoff = datetime.now(CST)
    with state_read_lock(root):
        data = json.loads((root / "equity/state/etf_universe.json").read_bytes())
        rules = json.loads((root / "equity/state/market_state.json").read_bytes()).get(
            "calendar_overrides", []
        )
    funds = [r for r in data["etfs"] if r["asset_class"] != "equity"]
    with ThreadPoolExecutor(6) as pool:
        rows = list(pool.map(lambda item: collect(item, cutoff, rules), funds))
    retain_failed_nav(root, rows)
    return store(
        root,
        {
            "version": 1,
            "quote_cutoff": cutoff.isoformat(timespec="seconds"),
            "captured_at": datetime.now(CST).isoformat(timespec="seconds"),
            "catalog_edition": data["edition_id"],
            "rules": rules,
            "rows": rows,
        },
    )


def read_frozen(root, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("无效的基金观察摘要")
    raw = (root / DIR / (digest + ".json")).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("基金观察与冻结摘要不符")
    return json.loads(raw)


def read_as_of(root, cutoff):
    """Prefer the verified current packet, otherwise recover the last eligible immutable packet."""
    if cutoff.utcoffset() is None:
        raise ValueError("基金观察截点缺时区")
    folder = root / DIR
    if not folder.is_dir():
        return None
    invalid = (OSError, KeyError, TypeError, ValueError, IndexError, AttributeError, StopIteration, OverflowError)

    def validated(digest, packet):
        parse_edition_id(packet["catalog_edition"])
        rows, rules = packet["rows"], packet["rules"]
        if type(packet.get("version")) is not int or not isinstance(rows, list) or not isinstance(rules, list):
            raise ValueError("基金观察结构无效")
        result = evaluate(packet)
        if not any(row["close"] is not None for row in result["rows"]):
            raise ValueError("基金观察不含可重算收盘")
        return digest, packet, result

    with state_read_lock(root):
        current = None
        try:
            current = json.loads((folder / "latest.json").read_bytes())["sha256"]
            packet = read_frozen(root, current)
            if datetime.fromisoformat(packet["captured_at"]) <= cutoff:
                return validated(current, packet)
        except invalid:
            pass
        candidates = []
        for path in folder.glob("*.json"):
            digest = path.stem
            if digest == current or not re.fullmatch("[a-f0-9]{64}", digest):
                continue
            try:
                packet = read_frozen(root, digest)
                captured = datetime.fromisoformat(packet["captured_at"])
                if captured.utcoffset() is not None and captured <= cutoff:
                    candidates.append((captured, digest, packet))
            except invalid:
                continue
        for _, digest, packet in sorted(candidates, key=lambda selected: selected[:2], reverse=True):
            try:
                return validated(digest, packet)
            except invalid:
                continue
        return None


def window_test(dates, premia, rules, venue):
    tests = []
    history = []
    for i, day in enumerate(dates):
        p = premia.get(day)
        if p is None or (i and following(venue, dates[i - 1], rules) != day):
            history = []
        if p is None:
            continue
        if len(history) >= WINDOW:
            last = history[-1]
            estimate = median(history[-WINDOW:])
            tests.append(
                {
                    "date": day,
                    "error": abs(estimate - p),
                    "baseline_error": abs(last - p),
                }
            )
        history.append(p)
    averages = lambda trial, field: mean(r[field] for r in trial) if trial else None
    return {
        "n": len(tests),
        "mae": averages(tests, "error"),
        "base_mae": averages(tests, "baseline_error"),
        "first": tests[0]["date"] if tests else None,
        "last": tests[-1]["date"] if tests else None,
        "gain_interval": (
            gain_interval([t["baseline_error"] - t["error"] for t in tests])
            if len(tests) >= 20
            else None
        ),
        "half_improvements": [
            averages(w, "baseline_error") - averages(w, "error")
            for w in (tests[: len(tests) // 2], tests[len(tests) // 2 :])
            if w
        ],
        "candidate": median(history[-WINDOW:]) if len(history) >= WINDOW else None,
    }


def verified_series(receipt, goal):
    rows = receipt["series"]
    ds = [r[0] for r in rows]
    if ds != sorted(set(ds)) or any(date.fromisoformat(d).isoformat() != d for d in ds):
        raise ValueError("日期重复或乱序")
    return {d: positive(v) for d, v in rows if d <= goal}


def close_match(a, b, ccy):
    # Some funds quote to 0.001 or 0.0001; allow only source floating-point rounding.
    return abs(a - b) <= max(
        0.00006, 0.000002 * max(a, b), 0.00501 if ccy == "USD" else 0.00051
    )


def evaluate(data):
    capture = datetime.fromisoformat(data["captured_at"])
    cutoff = datetime.fromisoformat(data["quote_cutoff"])
    if (
        data["version"] != 1
        or cutoff.tzinfo is None
        or capture.tzinfo is None
        or capture < cutoff
    ):
        raise ValueError("基金采集时点无效")
    rows = []
    seen = set()
    for r in data["rows"]:
        code = r["code"]
        goal = r["goal"]
        venue, ccy, zone = VENUES[r["channel"]]
        if (
            code in seen
            or venue != r["venue"]
            or ccy != r["currency"]
            or goal != target(venue, cutoff, data["rules"])
        ):
            raise ValueError("基金标识、币种或目标日有误")
        seen.add(code)
        prices = verified_series(r["price"], goal)
        other = verified_series(r["alternate"], goal)
        now = prices.get(goal)
        secondary = other.get(goal)
        quality = (
            "双渠道收盘相符"
            if now and secondary and close_match(now, secondary, ccy)
            else (
                "双渠道有分歧"
                if now and secondary
                else "单渠道收盘" if now or secondary else "目标日收盘待核"
            )
        )
        navs = {}
        conflicts = set()
        metrics = []
        for receipt in r["nav"]:
            for d, p in verified_series(receipt, goal).items():
                if d in navs and abs(p - navs[d]) > max(0.000051, p * 0.000001):
                    conflicts.add(d)
                navs[d] = p
            metrics.extend(v for v in receipt.get("metrics", []) if v["day"] <= goal)
        if venue == "a-share" and r.get("exchange_price") is not None:
            official_nav = {}
            for receipt in r["nav"]:
                if receipt["url"] not in domestic_nav_fields(code):
                    continue
                for observed, value in verified_series(receipt, goal).items():
                    official_nav.setdefault(observed, set()).add(value)
            # An independently distributed same-day value remains a clue until its official counterpart exists.
            goal_values = official_nav.get(goal, set())
            if len(goal_values) == 1 and goal not in conflicts:
                navs[goal] = next(iter(goal_values))
            else:
                navs.pop(goal, None)
        history = (
            verified_series(r["long_price"], goal)
            if r.get("long_price") and r["long_price"].get("cross_history")
            else {}
        )
        distribution = r.get("distributed_price") or r["price"]
        historical_prices = {**history, **verified_series(distribution, goal), **prices}
        last_split = max(distribution.get("split_dates", []), default="")
        series = {
            d: 100 * (p / navs[d] - 1)
            for d, p in sorted(historical_prices.items())
            if d in navs and d not in conflicts and d >= last_split and code != "511990"
        }
        test = window_test(sorted(historical_prices), series, data["rules"], venue)
        value = series.get(goal) if quality == "双渠道收盘相符" else None
        latest_nav = max((d for d in navs if d not in conflicts), default=None)
        latest_price = max(prices, default=None)
        spot = distribution.get("spot")
        observed = datetime.fromisoformat(spot["at"]) if spot else None
        # A supplementary intraday indication has its own venue clock and never serves as a close.
        intraday = (
            spot
            if spot
            and observed <= capture
            and observed.date() == capture.astimezone(ZoneInfo(zone)).date()
            and observed.date().isoformat() > goal
            else None
        )
        rows.append(
            {
                **r,
                "intraday": intraday,
                "exposure": exposure(r)[0],
                "drivers": exposure(r)[1],
                "quality": quality,
                "close": now or secondary,
                "reported_nav": navs.get(goal) if goal not in conflicts else None,
                "nav_day": latest_nav,
                "last_nav": navs.get(latest_nav),
                "last_price_day": latest_price,
                "premium_pct": value,
                "conflicts": sorted(conflicts),
                "test": test,
                "metrics": metrics,
                "cash_basis_note": (
                    "百元交易面值。管理人另行公布每百份已实现收益与七日年化，均不能作为单位净值或未来收益"
                    if code == "511990"
                    else ""
                ),
            }
        )
    return {
        "captured_at": data["captured_at"],
        "quote_cutoff": data["quote_cutoff"],
        "rules": data["rules"],
        "rows": rows,
    }


def load_verified(root):
    with state_read_lock(root):
        digest = json.loads((root / DIR / "latest.json").read_bytes())["sha256"]
        return {**evaluate(read_frozen(root, digest)), "sha256": digest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify"))
    args = parser.parse_args()
    if args.action == "capture":
        capture(ROOT)
    result = load_verified(ROOT)
    print(
        json.dumps(
            {
                "captured_at": result["captured_at"],
                "funds": len(result["rows"]),
                "quotes": dict(Counter(r["quality"] for r in result["rows"])),
                "aligned_premiums": sum(
                    r["premium_pct"] is not None for r in result["rows"]
                ),
                "tested_funds": sum(r["test"]["n"] > 0 for r in result["rows"]),
            },
            ensure_ascii=False,
        )
    )

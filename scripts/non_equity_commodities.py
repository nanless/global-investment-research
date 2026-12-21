"""带来源、观察日期和收件时刻的商品观察，以及同口径的逐期预测检验。"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import contextlib
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import io
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import ssl
import time as _time
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from zoneinfo import ZoneInfo

if __package__:
    from . import fetch_kline_data as kl
    from .gir_core.http_transport import (
        HostRateLimiter,
        MAX_RESPONSE_BYTES,
        RETRYABLE_HTTP_CODES,
        build_ssl_context,
        call_opener,
        fetch_with_receipt,
    )
    from .non_equity_rates import read_payloads, settlement_receipts
    from .providers import eia_weekly_inventory
    from .providers.eia_fallback import is_gold_only_receipt
    from .state_transaction import state_read_lock, state_write_lock, install_locked
else:
    import fetch_kline_data as kl
    from gir_core.http_transport import (
        HostRateLimiter,
        MAX_RESPONSE_BYTES,
        RETRYABLE_HTTP_CODES,
        build_ssl_context,
        call_opener,
        fetch_with_receipt,
    )
    from non_equity_rates import read_payloads, settlement_receipts
    from providers import eia_weekly_inventory
    from providers.eia_fallback import is_gold_only_receipt
    from state_transaction import state_read_lock, state_write_lock, install_locked

ROOT = Path(__file__).resolve().parents[1]
STORE = Path("equity/state/non_equity_commodities")
CST = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")
WEB = {
    "shfe": "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/",
    "sge": "https://www.sge.com.cn/sjzx/mrhq",
    "gold": "https://www.gold.org/goldhub/research/gold-demand-trends",
    "london": "https://www.lbma.org.uk/prices-and-data/lbma-precious-metal-prices",
    "cftc": "https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm",
    "eia": "https://www.eia.gov/petroleum/supply/weekly/",
    "gas": "https://ir.eia.gov/ngs/ngs.html",
    "usda": "https://www.usda.gov/oce/commodity/wasde",
    "copper": "https://www.lme.com/en/Market-data/Reports-and-data/Warehouse-and-stocks-reports",
    "platinum": "https://platinuminvestment.com/supply-and-demand/platinum-quarterly",
    "silver": "https://silverinstitute.org/silver-supply-demand/",
    "bank": "https://www.icbc.com.cn/",
    "tax": "https://szs.mof.gov.cn/zhengcefabu/",
    "worldbank": "https://www.worldbank.org/en/research/commodity-markets",
}
FACTORS = {
    "黄金": (
        [
            "美元与实际利率影响持有成本",
            "央行购金、黄金基金吨位与期货资金持仓",
            "交割库存、期限利差、人民币汇率及境内现货升贴水",
        ],
        ["gold", "london", "sge", "cftc"],
    ),
    "白银": (
        [
            "光伏电子用银、替代与再生供给",
            "金银比与实际利率",
            "期货资金持仓、仓单、跨期及递延交收费用",
        ],
        ["silver", "london", "shfe", "cftc"],
    ),
    "铂钯": (
        [
            "汽车催化剂装载量、铂钯替代及排放标准",
            "南非与俄罗斯矿供、废催化剂回收",
            "地上库存、基金持仓、实际可交割等级与期限",
        ],
        ["platinum", "london", "cftc"],
    ),
    "原油": (
        [
            "产油国实际供应、制裁和运输中断",
            "商业库存、炼厂开工、净进口与裂解价差",
            "交割地与品质、近远月曲线、换月和汇率",
        ],
        ["eia", "shfe", "cftc"],
    ),
    "天然气": (
        [
            "气温与发电需求、供暖度日",
            "储气库存相对季节均值、产量与管道流量",
            "液化天然气装船、运力与交割地区",
        ],
        ["gas", "worldbank", "cftc"],
    ),
    "工业金属": (
        [
            "矿端产量、冶炼厂加工费与产能利用",
            "电网、建筑、制造订单与再生金属替代",
            "可交割库存及仓单、现货升贴水、内外盘税汇换算",
        ],
        ["copper", "shfe", "worldbank"],
    ),
    "豆粕": (
        [
            "美洲大豆种植天气、压榨量与出口",
            "养殖存栏、饲料配方和豆油联产品价值",
            "进口成本、国内库存、基差及期货指数展期",
        ],
        ["usda", "worldbank", "cftc"],
    ),
    "能源化工": (
        [
            "原料成本、装置开工率与检修",
            "产品库存、下游加工利润、季节与运输",
            "国内交割标准、近远月差及展期成本",
        ],
        ["shfe", "eia", "worldbank"],
    ),
}
# The catalog retains exchange symbols and currency/unit. Exchange-made and
# vendor-made price series are separate, even when their latest prices coincide.
DAILY = {
    "cmd_XAU": ("伦敦现货黄金行情", "黄金", "美元/金衡盎司", "global", "XAU"),
    "cmd_XAG": ("伦敦现货白银行情", "白银", "美元/金衡盎司", "global", "XAG"),
    "cmd_XPT": ("铂金供应商行情（XPT）", "铂钯", "美元/金衡盎司", "global", "XPT"),
    "cmd_XPD": ("钯金供应商行情（XPD）", "铂钯", "美元/金衡盎司", "global", "XPD"),
    "cmd_GC": ("COMEX 黄金连续行情", "黄金", "美元/金衡盎司", "global", "GC"),
    "cmd_SI": ("COMEX 白银连续行情", "白银", "美元/金衡盎司", "global", "SI"),
    "cmd_HG": ("COMEX 铜连续行情", "工业金属", "美元/磅", "global", "HG"),
    "cmd_OIL": ("布伦特原油连续行情", "原油", "美元/桶", "global", "OIL"),
    "cmd_CL": ("WTI 原油连续行情", "原油", "美元/桶", "global", "CL"),
    "cmd_NG": ("美国天然气连续行情", "天然气", "美元/百万英热单位", "global", "NG"),
    "cmd_AU0": ("沪金主力连续", "黄金", "元/克", "inner", "AU0"),
    "cmd_AG0": ("沪银主力连续", "白银", "元/千克", "inner", "AG0"),
    "cmd_CU0": ("沪铜主力连续", "工业金属", "元/吨", "inner", "CU0"),
    "cmd_SC0": ("上海原油主力连续", "原油", "元/桶", "inner", "SC0"),
    "dce_meal": ("大商所豆粕主力连续", "豆粕", "元/吨", "inner", "M0"),
    "cmd_Au9999": ("上金所 Au99.99 现货", "黄金", "元/克", "sge", "Au99.99"),
    "cmd_AuTD": ("上金所 Au(T+D) 递延", "黄金", "元/克", "sge", "Au(T+D)"),
    "cmd_AgTD": ("上金所 Ag(T+D) 递延", "白银", "元/千克", "sge", "Ag(T+D)"),
    "sge_pt": ("上金所 Pt99.95 现货", "铂钯", "元/克", "sge", "Pt99.95"),
    "sge_au100": ("上金所 Au100g 现货", "黄金", "元/克", "sge", "Au100g"),
    "eia_wti": ("美国库欣 WTI 现货（FOB）", "原油", "美元/桶", "eia", "PET.RWTC.D"),
    "eia_brent": ("欧洲布伦特离岸现货", "原油", "美元/桶", "eia", "PET.RBRTE.D"),
    "eia_gas": (
        "亨利枢纽天然气现货",
        "天然气",
        "美元/百万英热单位",
        "eia",
        "NG.RNGWHHD.D",
    ),
}
FUTURES = {
    "au": ("沪金", "黄金", "元/克"),
    "ag": ("沪银", "白银", "元/千克"),
    "cu": ("沪铜", "工业金属", "元/吨"),
    "sc": ("上海原油", "原油", "元/桶"),
    "al": ("沪铝", "工业金属", "元/吨"),
    "zn": ("沪锌", "工业金属", "元/吨"),
    "pb": ("沪铅", "工业金属", "元/吨"),
    "ni": ("沪镍", "工业金属", "元/吨"),
    "sn": ("沪锡", "工业金属", "元/吨"),
    "fu": ("燃料油", "能源化工", "元/吨"),
    "bu": ("石油沥青", "能源化工", "元/吨"),
    "ru": ("天然橡胶", "能源化工", "元/吨"),
}
MONTHLY = {
    "Gold": ("黄金", "黄金", "美元/金衡盎司"),
    "Silver": ("白银", "白银", "美元/金衡盎司"),
    "Platinum": ("铂金", "铂钯", "美元/金衡盎司"),
    "Copper": ("铜", "工业金属", "美元/吨"),
    "Aluminum": ("铝", "工业金属", "美元/吨"),
    "Zinc": ("锌", "工业金属", "美元/吨"),
    "Nickel": ("镍", "工业金属", "美元/吨"),
    "Lead": ("铅", "工业金属", "美元/吨"),
    "Tin": ("锡", "工业金属", "美元/吨"),
    "Soybean meal": ("豆粕", "豆粕", "美元/吨"),
    "Natural gas, Europe": ("欧洲天然气", "天然气", "美元/百万英热单位"),
}
COT = {
    "088691": "黄金",
    "084691": "白银",
    "085692": "铜",
    "076651": "铂金",
    "075651": "钯金",
    "067651": "WTI 原油",
    "023651": "天然气",
    "026603": "豆粕",
}
WB = "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx"
SERIES_URL = "https://api.eia.gov/v2/seriesid/{}?api_key=DEMO_KEY"
SHFE_URL = "https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{}.dat"
STOCK_URL = (
    "https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{}/ZH/all.html"
)
WAREHOUSES = {
    "黄金": ("au", "千克"),
    "白银": ("ag", "千克"),
    "铜": ("cu", "吨"),
    "铝": ("al", "吨"),
    "锌": ("zn", "吨"),
    "铅": ("pb", "吨"),
    "镍": ("ni", "吨"),
    "锡": ("sn", "吨"),
    "中质含硫原油": ("sc", "桶"),
    "天然橡胶": ("ru", "吨"),
    "石油沥青(仓库)": ("bu_warehouse", "吨"),
    "石油沥青(厂库)": ("bu_factory", "吨"),
}
QUOTE_URL = "https://hq.sinajs.cn/list=" + ",".join(
    "hf_" + v[4] for v in DAILY.values() if v[3] == "global"
)


def encoded(value):
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _eia_series_url(symbol):
    key = os.getenv("EIA_API_KEY", "").strip() or "DEMO_KEY"
    return f"https://api.eia.gov/v2/seriesid/{symbol}?api_key={quote(key, safe='')}"


def _redact_api_key(url):
    return re.sub(r"([?&]api_key=)(?!DEMO_KEY(?:&|$))[^&]+", r"\1REDACTED", url)


def _parse_warehouse_int(raw):
    text = str(raw).strip().replace(",", "")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"仓单数值无效: {raw!r}") from exc
    if not dec.is_finite() or dec != dec.to_integral_value():
        raise ValueError(f"仓单数值非整数: {raw!r}")
    return int(dec)


_NO_RATE_LIMIT = HostRateLimiter(default_interval_s=0.0, host_intervals={})
_CCB_LEGACY_TLS_HOSTS = frozenset({"www.ccb.com"})


def download(url, referer=None):
    body, receipt = fetch_with_receipt(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": referer or url},
        timeout=15,
        retries=2,
        backoff_base=0.5,
        rate_limiter=_NO_RATE_LIMIT,
        opener=urlopen,
        now_fn=lambda: datetime.now(timezone.utc),
    )
    return body, {
        "url": _redact_api_key(receipt.url),
        "received_at": receipt.received_at,
        "source_sha256": receipt.source_sha256,
    }


_DEFAULT_DOWNLOAD = download


def _fetch_worldbank_bytes(url, referer=None):
    """Fetch World Bank CMO resources through unified http_transport (OpenSSL 3.x + macOS curl fallback)."""
    body, receipt = fetch_with_receipt(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": referer or url},
        timeout=20,
        retries=2,
        backoff_base=0.5,
        rate_limiter=_NO_RATE_LIMIT,
        opener=urlopen,
        now_fn=lambda: datetime.now(timezone.utc),
    )
    return body, {
        "url": _redact_api_key(receipt.url),
        "received_at": receipt.received_at,
        "source_sha256": receipt.source_sha256,
    }


def _ccb_legacy_ssl_context(url: str) -> ssl.SSLContext:
    """Narrow host-allowlisted legacy TLS context for www.ccb.com ONLY (strict cert + hostname checks)."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in _CCB_LEGACY_TLS_HOSTS:
        raise ValueError(
            f"OP_LEGACY_SERVER_CONNECT is restricted strictly to www.ccb.com, got {url!r}"
        )
    ctx = build_ssl_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0)
    return ctx


def _download_ccb(url: str, referer: str | None = None, *, retries: int = 2, backoff_base: float = 0.5):
    ctx = _ccb_legacy_ssl_context(url)
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer or url})
    total_attempts = 1 + max(0, int(retries))
    last_exc: Exception | None = None
    for attempt in range(total_attempts):
        try:
            with call_opener(urlopen, req, timeout=15, context=ctx) as res:
                body = res.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError(f"HTTP response exceeded {MAX_RESPONSE_BYTES} byte limit")
            return body, {
                "url": _redact_api_key(url),
                "received_at": now(),
                "source_sha256": sha256(body).hexdigest(),
            }
        except HTTPError as exc:
            last_exc = exc
            if attempt + 1 >= total_attempts or exc.code not in RETRYABLE_HTTP_CODES:
                raise
        except (URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt + 1 >= total_attempts:
                raise
        if backoff_base > 0:
            _time.sleep(min(4.0, backoff_base * (2 ** attempt)))
    assert last_exc is not None
    raise last_exc


def price_number(v, allow_signed=False):
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and (allow_signed or n > 0) else None


def positive(v):
    return price_number(v)


def iso(v):
    return date.fromisoformat(v).isoformat()


def daily_source(item):
    _, _, _, provider, symbol = item
    if provider == "eia":
        return _eia_series_url(symbol)
    if provider == "sge":
        return "https://www.sge.com.cn/graph/Dailyhq?instid=" + quote(symbol, safe="")
    route = (
        "GlobalFuturesService.getGlobalFuturesDailyKLine"
        if provider == "global"
        else "InnerFuturesNewService.getDailyKLine"
    )
    return (
        "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/x/"
        + route
        + "?symbol="
        + quote(symbol)
    )


def daily_prices(item):
    url = daily_source(item)
    raw, rec = download(
        url, "https://finance.sina.com.cn/" if item[3] in ("inner", "global") else url
    )
    provider, symbol = item[3:]
    if provider == "eia":
        records = json.loads(raw)["response"]["data"]
        if any(
            r["series"] != symbol.split(".")[1]
            or r["units"] != ("$/MMBTU" if symbol.startswith("NG.") else "$/BBL")
            for r in records
        ):
            raise ValueError("EIA 序列或单位不符")
        rows = [(r["period"], r["value"]) for r in records]
    elif provider == "sge":
        rows = [(r[0], r[4]) for r in kl.parse_sge_daily(raw.decode())]
    else:
        parse = (
            kl.parse_sina_global_futures
            if provider == "global"
            else kl.parse_sina_inner_futures
        )
        parsed = parse(raw.decode("gb18030"))
        if symbol == "HG":
            parsed = kl.normalize_bar_units(parsed, price_divisor_if_gt=(50, 100))
        rows = [(r[0], r[4]) for r in parsed]
    received = datetime.fromisoformat(rec["received_at"])
    # Never treat an unfinished overseas session as its official final close.
    cn = received.astimezone(CST)
    day = received.astimezone(NY).date() if provider == "global" else cn.date()
    include_today = provider == "eia" or (
        provider in ("sge", "inner") and cn.time() >= time(16)
    )
    signed = item[1] in ("天然气", "原油", "能源化工")
    clean = sorted(
        (iso(d), price_number(p, signed))
        for d, p in rows
        if price_number(p, signed) is not None
        and (iso(d) < day.isoformat() or include_today and iso(d) == day.isoformat())
    )
    if not clean or len(set(d for d, _ in clean)) != len(clean):
        raise ValueError("行情为空或日期重复")
    return {**rec, "pairs": clean[-520:]}


def valid_intraday_tick_time(
    stamp: datetime, received: datetime, *, max_age_hours: float = 18.0
) -> bool:
    """Accept active cross-midnight global quotes while rejecting future skew or stale holiday freezes."""
    if stamp.tzinfo is None or received.tzinfo is None:
        return False
    age_seconds = (received - stamp).total_seconds()
    return 0.0 <= age_seconds <= max_age_hours * 3600.0


def intraday():
    b, rec = download(QUOTE_URL, "https://finance.sina.com.cn/")
    received = datetime.fromisoformat(rec["received_at"])
    ticks = {}
    for sym, raw in re.findall(r'var hq_str_hf_(\w+)="([^"]*)";', b.decode("gb18030")):
        f = raw.split(",")
        if len(f) < 14 or not positive(f[0]):
            continue
        stamp = datetime.fromisoformat(f[12] + "T" + f[6]).replace(tzinfo=CST)
        if not valid_intraday_tick_time(stamp, received):
            continue
        p = float(f[0])
        if sym == "HG" and p > 50:
            p /= 100
        ticks[sym] = {"at": stamp.isoformat(), "value": p, "feed_name": f[13]}
    return {**rec, "ticks": ticks}


def workbook_rows(raw, sheet_name):
    with ZipFile(BytesIO(raw)) as z:
        strings = (
            [
                "".join(x.itertext())
                for x in ET.fromstring(z.read("xl/sharedStrings.xml"))
            ]
            if "xl/sharedStrings.xml" in z.namelist()
            else []
        )
        book = ET.fromstring(z.read("xl/workbook.xml"))
        sheet = next(
            s for s in book.findall(".//{*}sheet") if s.get("name") == sheet_name
        )
        rel = next(v for k, v in sheet.attrib.items() if k.endswith("}id"))
        target = next(
            v.get("Target")
            for v in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            if v.get("Id") == rel
        )
        target = target.lstrip("/") if target.startswith("/") else "xl/" + target
        rows = ET.fromstring(z.read(target)).findall(".//{*}row")
    result = []
    for row in rows:
        items = {}
        for c in row:
            v = c.findtext("{*}v")
            if c.get("t") == "inlineStr":
                v = "".join(c.find("{*}is").itertext())
            if v is not None:
                items[re.sub(r"\d", "", c.get("r"))] = (
                    strings[int(v)] if c.get("t") == "s" else v
                )
        result.append(items)
    return result


def worldbank(raw):
    rows = workbook_rows(raw, "Monthly Prices")
    names = rows[4]
    units = rows[5]
    cols = {col: n.strip() for col, n in names.items() if n.strip() in MONTHLY}
    if set(cols.values()) != set(MONTHLY):
        raise ValueError("世界银行月报品种变更")
    pairs = {k: [] for k in MONTHLY}
    for vs in rows[6:]:
        text = vs.get("A", "")
        if not re.fullmatch(r"\d{4}M\d{2}", text):
            continue
        first = date(int(text[:4]), int(text[-2:]), 1)
        day = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(
            days=1
        )
        for col, k in cols.items():
            expect = {
                "美元/吨": "($/mt)",
                "美元/金衡盎司": "($/troy oz)",
                "美元/百万英热单位": "($/mmbtu)",
            }[MONTHLY[k][2]]
            if units[col].lower().replace(" ", "") != expect.replace(" ", ""):
                raise ValueError("世界银行单位有变 " + k + ": " + units[col])
            if positive(vs.get(col)):
                pairs[k].append([day.isoformat(), float(vs[col])])
    return {k: v[-180:] for k, v in pairs.items()}


def worldbank_source():
    url = WB
    fetcher = _fetch_worldbank_bytes if download is _DEFAULT_DOWNLOAD else download
    try:
        page, _ = fetcher(WEB["worldbank"])
        published = re.search(
            r'https://thedocs\.worldbank\.org/[^"\s<>]+/CMO-Historical-Data-Monthly\.xlsx',
            page.decode(),
        )
        if published:
            url = published.group()
    except (UnicodeError, OSError):
        pass
    raw, rec = fetcher(url, WEB["worldbank"])
    return {**rec, "series": worldbank(raw)}


def shfe_source(d, cache=None):
    url = SHFE_URL.format(d.replace("-", ""))
    if cache and (cache / (d + ".json")).is_file():
        doc = json.loads((cache / (d + ".json")).read_bytes())
        if doc["url"] != url:
            raise ValueError("复用凭证来源错误")
        rawrows = doc["contracts"]
        meta = {k: doc[k] for k in ("url", "source_sha256", "received_at")}
        reported = doc["report_date"]
    else:
        b, meta = download(url, WEB["shfe"])
        doc = json.loads(b)
        rawrows = doc["o_curinstrument"]
        reported = doc["report_date"]
    if reported != d.replace("-", ""):
        raise ValueError("交易所日期错位")
    by = defaultdict(list)
    for r in rawrows:
        name = r["PRODUCTID"].strip().removesuffix("_f")
        month = str(r["DELIVERYMONTH"]).strip()
        if name not in FUTURES or not re.fullmatch(r"\d{4}", month):
            continue
        settle = positive(r["SETTLEMENTPRICE"])
        vol = positive(r["VOLUME"])
        oi = positive(r["OPENINTEREST"])
        if settle is None or vol is None or oi is None:
            continue
        by[name].append([month, settle, int(oi), int(vol)])
    if not by:
        raise ValueError("结算数据为空")
    return {**meta, "date": d, "products": dict(by)}


class WarehouseRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def warehouse_source(d, cache=None):
    url = STOCK_URL.format(d.replace("-", ""))
    old = (
        "https://www.shfe.com.cn/data/tradedata/future/dailydata/"
        + d.replace("-", "")
        + "dailystock.dat"
    )
    if cache and (cache / (d + ".json")).is_file():
        rec = json.loads((cache / (d + ".json")).read_bytes())
        if rec["url"] not in (url, old) or rec["date"] != d:
            raise ValueError("仓单来源日期不符")
        return rec
    try:
        raw, rec = download(url, WEB["shfe"])
    except HTTPError as err:
        if err.code != 404:
            raise
        raw, rec = download(old, WEB["shfe"])
        doc = json.loads(raw)
        if doc["report_date"] != d.replace("-", ""):
            raise ValueError("旧仓单日期错误")
        values = {}
        for row in doc["o_cursor"]:
            name = row["VARNAME"].split("$$")[0]
            if name in ("石油沥青仓库", "石油沥青厂库"):
                name = "石油沥青(" + name[-2:] + ")"
            if name not in WAREHOUSES:
                continue
            product, unit = WAREHOUSES[name]
            title = row["WHABBRNAME"].split("$$")[0]
            if title != "总计" and not (
                product == "au" and title in ("上期所交割库", "上期所指定交割金库")
            ):
                continue
            if (
                row["WGHTUNIT"] != {"吨": "2", "千克": "1", "桶": "3"}[unit]
                or product in values
            ):
                raise ValueError("旧仓单单位或汇总异常")
            values[product] = [
                _parse_warehouse_int(row["WRTWGHTS"]),
                _parse_warehouse_int(row["WRTCHANGE"]),
            ]
        if not values:
            raise ValueError("旧仓单缺合计")
        result = {**rec, "date": d, "stocks": values}
        if cache:
            (cache / (d + ".json")).write_bytes(encoded(result))
        return result
    html = raw.decode()
    if d not in html:
        raise ValueError("仓单文件日期不符")
    parser = WarehouseRows()
    parser.feed(html)
    product = None
    values = {}
    for fields in parser.rows:
        if len(fields) == 2 and fields[1].startswith("单位："):
            p = WAREHOUSES.get(fields[0])
            if p is not None and fields[1] != "单位：" + p[1]:
                raise ValueError("仓单单位变化")
            product = p[0] if p else None
        if (
            product
            and len(fields) == 3
            and (
                fields[0] == "总计"
                or product == "au"
                and fields[0] == "上期所指定交割金库"
            )
        ):
            if product in values:
                raise ValueError("仓单汇总重复")
            quantity = _parse_warehouse_int(fields[1])
            change = _parse_warehouse_int(fields[2])
            if quantity < 0:
                raise ValueError("仓单存量为负")
            values[product] = [quantity, change]
    if not values:
        raise ValueError("缺仓单报告")
    result = {**rec, "date": d, "stocks": values}
    if cache:
        (cache / (d + ".json")).write_bytes(encoded(result))
    return result


def weekly_inventory_fallback(identifier, name):
    provider = eia_weekly_inventory
    if identifier == "gas_inventory":
        urls = [provider.GAS_URL]
    else:
        today = datetime.now(NY).date()
        wednesday = today - timedelta(days=(today.weekday() - 2) % 7)
        urls = [provider.OIL_URL.format(year=day.year, day=day.strftime("%Y_%m_%d"))
                for day in (wednesday, wednesday - timedelta(days=7))]
    for url in urls:
        def _checked_opener(req, *, timeout=10, context=None, _url=url):
            resp = call_opener(urlopen, req, timeout=timeout, context=context)
            final_url = resp.geturl() if hasattr(resp, "geturl") else _url
            if (not provider.source_matches(identifier, final_url)
                    or (identifier == "oil_inventory" and final_url != _url)):
                with contextlib.suppress(Exception):
                    resp.close()
                raise ValueError("EIA weekly report redirected outside the expected source")
            return resp

        try:
            raw, receipt = fetch_with_receipt(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=10,
                max_bytes=180_000,
                retries=1,
                backoff_base=0.5,
                follow_redirects=(identifier != "oil_inventory"),
                rate_limiter=_NO_RATE_LIMIT,
                opener=_checked_opener,
                now_fn=lambda: datetime.now(timezone.utc),
            )
            return provider.make_indicator(identifier, name, url, raw, receipt.received_at)
        except (OSError, ValueError):
            continue
    return None


def indicators():
    indicators = []
    url = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json?" + urlencode(
        {
            "$select": "cftc_contract_market_code,market_and_exchange_names,report_date_as_yyyy_mm_dd,m_money_positions_long_all,m_money_positions_short_all,open_interest_all",
            "$where": "cftc_contract_market_code in("
            + ",".join(repr(x) for x in COT)
            + ")",
            "$order": "report_date_as_yyyy_mm_dd DESC",
            "$limit": 1100,
        }
    )
    try:
        b, rec = download(url)
        rows = json.loads(b)
        for code, name in COT.items():
            points = sorted(
                (
                    iso(r["report_date_as_yyyy_mm_dd"][:10]),
                    int(r["m_money_positions_long_all"]),
                    int(r["m_money_positions_short_all"]),
                    int(r["open_interest_all"]),
                )
                for r in rows
                if r["cftc_contract_market_code"] == code
            )
            if points:
                indicators.append(
                    {
                        **rec,
                        "id": "cot_" + code,
                        "name": name + "期货管理基金净多头",
                        "unit": "手",
                        "kind": "cot",
                        "points": points,
                    }
                )
    except (OSError, ValueError, KeyError) as e:
        indicators.append(
            {"id": "cot", "name": "CFTC 期货持仓", "url": url, "issue": str(e)[:140]}
        )
    for identifier, name, symbol in [
        ("oil_inventory", "美国商业原油库存（不含战略储备）", "PET.WCESTUS1.W"),
        ("gas_inventory", "美国本土 48 州工作天然气库存", "NG.NW2_EPG0_SWO_R48_BCF.W"),
    ]:
        url = _eia_series_url(symbol)
        try:
            b, rec = download(url)
            rows = json.loads(b)["response"]["data"]
            if any(r["series"] != symbol.split(".")[1] for r in rows):
                raise ValueError("库存序列不符")
            points = sorted(
                (iso(r["period"]), float(r["value"]))
                for r in rows
                if positive(r["value"])
            )[-130:]
            unit = "千桶" if identifier == "oil_inventory" else "十亿立方英尺"
            if not points or any(
                r["units"] != ("MBBL" if identifier == "oil_inventory" else "BCF")
                for r in rows
            ):
                raise ValueError("库存单位或数值无效")
            indicators.append(
                {
                    **rec,
                    "id": identifier,
                    "name": name,
                    "kind": "inventory",
                    "unit": unit,
                    "points": points,
                }
            )
        except (OSError, TypeError, ValueError, KeyError) as e:
            fallback = weekly_inventory_fallback(identifier, name)
            indicators.append(fallback or {
                "id": identifier, "name": name, "url": _redact_api_key(url), "issue": str(e)[:140],
            })
    tr_csv_base = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"
    try:
        year = datetime.now(CST).year
        parts = []
        receipts = []
        for y in (year - 2, year - 1, year):
            y_url = f"{tr_csv_base}/{y}/all?type=daily_treasury_real_yield_curve&field_tdr_date_value={y}&page&_format=csv"
            b, rec = download(y_url)
            receipts.append(rec)
            for row in csv.DictReader(io.StringIO(b.decode("utf-8-sig", errors="replace"))):
                d_raw = (row.get("Date") or "").strip()
                v_raw = (row.get("10 YR") or "").strip()
                if not d_raw or not v_raw:
                    continue
                try:
                    if "/" in d_raw:
                        mm, dd, yyyy = d_raw.split("/")
                        d_iso = f"{int(yyyy):04d}-{int(mm):02d}-{int(dd):02d}"
                    else:
                        d_iso = iso(d_raw)
                    parts.append((d_iso, float(v_raw)))
                except (ValueError, TypeError):
                    continue
        indicators.append(
            {
                **receipts[-1],
                "parts": receipts,
                "id": "real_yield",
                "name": "美国财政部十年期实际收益率",
                "unit": "%",
                "kind": "yield",
                "points": sorted(dict(parts).items())[-580:],
            }
        )
    except (OSError, ValueError, KeyError) as e:
        indicators.append(
            {
                "id": "real_yield",
                "name": "十年期实际收益率",
                "url": f"{tr_csv_base}/{year}/all?type=daily_treasury_real_yield_curve&field_tdr_date_value={year}&page&_format=csv",
                "issue": str(e)[:140],
            }
        )
    return indicators


def signed_gold(root):
    snap = json.loads((root / "gold/data_snapshot.json").read_bytes())
    score = (root / "gold/daily/SCORECARD.md").read_bytes()
    text = score.decode().splitlines()
    settled = []
    tracking = []
    section = None
    for line in text:
        if line.startswith("## "):
            section = (
                "settled"
                if "表一" in line and "到期" in line
                else "tracking" if "表二" in line and "追踪" in line else None
            )
        if section and line.startswith("| **"):
            cells = [
                s.replace("**", "").replace("`", "").replace("<br>", " ").strip()
                for s in line.strip("|").split("|")
            ]
            if len(cells) < 5:
                continue
            if section == "settled":
                settled.append(
                    {
                        "edition": cells[0],
                        "claim": cells[1],
                        "deadline": cells[2],
                        "result": cells[3],
                        "label": cells[4],
                    }
                )
            else:
                tracking.append(
                    {"edition": cells[0], "claim": cells[1], "deadline": cells[2]}
                )
    return {
        "edition": snap["edition_id"],
        "as_of": snap["as_of_short"],
        "new_buy_allowed": snap["new_buy_allowed"],
        "gates": snap["tier1_gates"],
        "channel_note": snap["rmb_channels"]["note"],
        "scorecard_sha256": sha256(score).hexdigest(),
        "scored_rows": settled,
        "tracking": tracking,
    }


def capture(root, cache=None, warehouse_cache=None):
    start = now()

    def fetch(item):
        key, spec = item
        try:
            return key, daily_prices(spec)
        except (ValueError, OSError, KeyError, TypeError) as e:
            return key, {
                "url": daily_source(spec),
                "issue": str(e)[:180],
                "received_at": now(),
            }

    with ThreadPoolExecutor(5) as pool:
        daily = dict(pool.map(fetch, DAILY.items()))
    if not daily["cmd_Au9999"].get("pairs"):
        raise ValueError("本次未取得上金所交易日序列，无法对齐国内期货")
    try:
        ticks = intraday()
    except (OSError, ValueError, IndexError) as e:
        ticks = {
            "url": QUOTE_URL,
            "issue": str(e)[:160],
            "ticks": {},
            "received_at": now(),
        }
    try:
        wb = worldbank_source()
    except (OSError, KeyError, ValueError) as e:
        wb = {"url": WB, "issue": str(e)[:160], "series": {}}
    dates = [d for d, _ in daily["cmd_Au9999"]["pairs"]][-260:]

    def fetch_exchange(d):
        try:
            return shfe_source(d, cache)
        except (ValueError, OSError, KeyError) as e:
            return {
                "date": d,
                "url": SHFE_URL.format(d.replace("-", "")),
                "issue": str(e)[:180],
            }

    with ThreadPoolExecutor(4) as pool:
        shfe = list(pool.map(fetch_exchange, dates))
    if not any(r.get("products") for r in shfe):
        raise ValueError("本轮未取得任何交易所结算表")

    def fetch_warehouse(d):
        try:
            return warehouse_source(d, warehouse_cache)
        except (ValueError, OSError, KeyError) as e:
            return {
                "date": d,
                "url": STOCK_URL.format(d.replace("-", "")),
                "issue": str(e)[:140],
            }

    with ThreadPoolExecutor(4) as pool:
        stocks = list(pool.map(fetch_warehouse, dates))
    extra = indicators()
    with state_read_lock(root):
        gold = signed_gold(root)
    state = {
        "version": 1,
        "started_at": start,
        "captured_at": now(),
        "daily": daily,
        "intraday": ticks,
        "shfe": shfe,
        "worldbank": wb,
        "indicators": extra,
        "signed_gold": gold,
        "stocks": stocks,
    }
    calculate(state)
    raw = encoded(state)
    key = sha256(raw).hexdigest()
    with state_write_lock(root):
        pointer = root / STORE / "latest.json"
        if (
            pointer.exists()
            and json.loads(pointer.read_bytes())["captured_at"] >= state["captured_at"]
        ):
            raise ValueError("不能覆盖更新的接收记录")
        install_locked(
            root,
            [
                (root / STORE / (key + ".json"), raw),
                (
                    pointer,
                    encoded({"sha256": key, "captured_at": state["captured_at"]}),
                ),
            ],
        )
    register_trial(root)
    return key


def checked_pairs(pairs, asof, allow_signed=False):
    days = []
    values = []
    for d, v in pairs:
        d = iso(d)
        if (
            (days and d <= days[-1])
            or d > asof
            or price_number(v, allow_signed) is None
        ):
            raise ValueError("价格或观察日期不符合时序")
        days.append(d)
        values.append(float(v))
    return days, values


def test_sequence(days, signals, outcomes, h, monthly=False):
    """Expand the training set only when a label would already have matured."""
    groups = [[0, 0], [0, 0]]
    total = up = 0
    scores = []
    latest = None
    for i, signal in enumerate(signals):
        j = i - h - 1
        if j >= 0 and signals[j] is not None and outcomes[j] is not None:
            hit = int(outcomes[j])
            total += 1
            up += hit
            tally = groups[int(signals[j])]
            tally[0] += 1
            tally[1] += hit
        if signal is None or total < (36 if monthly else 60):
            continue
        base = (up + 1) / (total + 2)
        n, k = groups[int(signal)]
        p = (k + 20 * base) / (n + 20)
        if i == len(days) - 1:
            latest = {
                "origin_date": days[i],
                "horizon": h,
                "p_up": p,
                "p_baseline": base,
                "n_train": total,
                "n_matching": n,
            }
        if outcomes[i] is not None and i % h == 0:
            z = int(outcomes[i])
            scores.append(
                (
                    (p - z) ** 2,
                    (base - z) ** 2,
                    int((p > 0.5) == z),
                    int((base > 0.5) == z),
                    days[i],
                )
            )
    n = len(scores)

    def avg(f):
        return sum(s[f] for s in scores) / n if n else None

    # Positive differences mean the candidate produced smaller probability errors.
    delta = [s[1] - s[0] for s in scores]
    mean = sum(delta) / n if n else None
    interval = None
    if n >= 40:
        lag = int(n**0.25)
        centered = [x - mean for x in delta]
        long_run = sum(x * x for x in centered) / n
        for k in range(1, lag + 1):
            cov = sum(centered[i] * centered[i - k] for i in range(k, n)) / n
            long_run += 2 * (1 - k / (lag + 1)) * cov
        margin = 1.96 * math.sqrt(max(0, long_run) / n)
        interval = [mean - margin, mean + margin]
    periods = []
    if n >= 24:
        for section in range(4):
            lo, hi = section * n // 4, (section + 1) * n // 4
            periods.append(
                {
                    "start": scores[lo][4],
                    "end": scores[hi - 1][4],
                    "n": hi - lo,
                    "delta": sum(delta[lo:hi]) / (hi - lo),
                }
            )
    return {
        "horizon": h,
        "n": n,
        "model_brier": avg(0),
        "baseline_brier": avg(1),
        "brier_improvement": mean,
        "paired_interval_95": interval,
        "chronological_quarters": periods,
        "hit_pct": 100 * avg(2) if n else None,
        "baseline_hit_pct": 100 * avg(3) if n else None,
        "start": scores[0][4] if n else None,
        "end": scores[-1][4] if n else None,
    }, latest


def analyze(days, values, signals=None, forward=None, monthly=False):
    if not days:
        return [], None
    dates = list(map(date.fromisoformat, days))
    # Missing exchange reports have explicit null levels. For distributed data,
    # very long gaps invalidate a window; labels refer to published observations.
    bad = [0]
    for i, d in enumerate(dates):
        bad.append(
            bad[-1] + int(i > 0 and (d - dates[i - 1]).days > (45 if monthly else 12))
        )
    lookback = 3 if monthly else 20
    if signals is None:
        signals = [
            (
                None
                if i < lookback or bad[i + 1] != bad[i - lookback + 1]
                else values[i] > values[i - lookback]
            )
            for i in range(len(days))
        ]
    tests = []
    candidate = None
    for h in ((1, 3, 6) if monthly else (1, 5, 20)):
        outcomes = []
        for i in range(len(days)):
            target = i + h
            result = None
            if target < len(days) and bad[target + 1] == bad[i + 1]:
                if forward is None:
                    result = values[target] > values[i]
                else:
                    result = forward(i, target)
            outcomes.append(result)
        t, c = test_sequence(days, signals, outcomes, h, monthly)
        tests.append(t)
        if h == 1:
            candidate = c
    return tests, candidate


def row_base(key, name, family, unit, basis, url, source_label):
    drivers, links = FACTORS[family]
    return {
        "id": key,
        "name": name,
        "family": family,
        "unit": unit,
        "basis": basis,
        "drivers": drivers,
        "sources": [{"label": source_label, "url": url}]
        + [
            {
                "label": {
                    "cftc": "持仓统计口径",
                    "shfe": "上期所日周统计",
                    "sge": "上金所日行情",
                    "gold": "黄金需求",
                    "london": "伦敦基准定价",
                    "eia": "石油库存周报",
                    "gas": "天然气储量",
                    "copper": "金属仓储数据",
                    "worldbank": "世界银行商品价格",
                    "platinum": "铂金供需季报",
                    "silver": "白银供需",
                    "usda": "农产品供需报告",
                }[k],
                "url": WEB[k],
            }
            for k in links
            if WEB[k] != url
        ],
        "observed_on": None,
        "value": None,
        "received_at": None,
        "quality": "来源待核",
        "assessment": "本次缺可比观察",
        "limitations": "",
        "tests": [],
        "candidate": None,
        "intraday": None,
    }


def price_summary(r, days, values, captured, basis_notes):
    r["limitations"] = basis_notes
    if not days:
        return
    r.update(observed_on=days[-1], value=values[-1])
    age = (
        datetime.fromisoformat(captured).astimezone(CST).date()
        - date.fromisoformat(days[-1])
    ).days
    r["age_days"] = age
    r["assessment"] = "已观察 " + str(len(days)) + " 期"
    if len(days) > 1 and values[-2] > 0:
        change = 100 * (values[-1] / values[-2] - 1)
        r["change_pct"] = change
        r["assessment"] += f"，本期较前一期 {change:+.2f}%"
    elif len(days) > 1:
        r["assessment"] += f'，本期绝对变动 {values[-1]-values[-2]:+g} {r["unit"]}'
    if r["candidate"]:
        r["candidate"].update(
            captured_at=captured,
            status="采集时生成的研究估计；未证明目标期开始前已登记",
            condition="目标为下一条同口径有效观察值严格高于起点。",
        )


def select_contracts(rows):
    contracts = {m: (p, oi, v) for m, p, oi, v in rows}
    if len(contracts) != len(rows):
        raise ValueError("相同交割月重复")
    if any(
        not re.fullmatch(r"\d{4}", m)
        or not all(positive(x) for x in fields)
        or not 1 <= int(m[2:]) <= 12
        for m, fields in contracts.items()
    ):
        raise ValueError("合约或结算字段无效")
    if not contracts:
        return contracts, None, None
    lead = max(contracts, key=lambda m: (contracts[m][1], contracts[m][2], -int(m)))
    far = max(
        (m for m in contracts if m > lead),
        key=lambda m: (contracts[m][1], contracts[m][2], -int(m)),
        default=None,
    )
    return contracts, lead, far


def curve_row(product, name, family, unit, shfe, captured, warehouse=None):
    dates = [r["date"] for r in shfe]
    data = [select_contracts(r.get("products", {}).get(product, [])) for r in shfe]
    valid = [i for i, item in enumerate(data) if item[1]]
    url = shfe[valid[-1]]["url"] if valid else WEB["shfe"]
    r = row_base(
        "shfe_" + product,
        name + "分月期货",
        family,
        unit,
        "按每日本品种持仓量选观察合约，交易所日终结算",
        url,
        "交易所结算原表",
    )
    r["limitations"] = (
        "以成交且有持仓的合约组成曲线。检验固定起点交割月的结算变化；缺任一中间观察时该窗口留空。结算价与交易成本会影响可实现回报。"
    )
    if not valid:
        return r
    i = valid[-1]
    book, lead, far = data[i]
    r["observed_on"] = dates[i]
    r["value"] = book[lead][0]
    r["received_at"] = shfe[i]["received_at"]
    r["quality"] = "交易所具名合约结算"
    r["age_days"] = (
        datetime.fromisoformat(captured).astimezone(CST).date()
        - date.fromisoformat(dates[i])
    ).days
    r["contract"] = product.upper() + lead
    r["assessment"] = (
        f'{r["contract"]} 成交 {book[lead][2]:,} 手，持仓 {book[lead][1]:,} 手'
    )
    if far:
        gap = book[lead][0] - book[far][0]
        r["far_contract"] = product.upper() + far
        r["far_settle"] = book[far][0]
        r["spread"] = gap
        r[
            "assessment"
        ] += (
            f'；较随后有成交且持仓最大的 {r["far_contract"]} 结算价差 {gap:+.3f} {unit}'
        )
    sig = [
        None if a is None or b is None else book[a][0] > book[b][0]
        for book, a, b in data
    ]

    def same_contract(left, right):
        book, origin, _ = data[left]
        if origin is None or any(
            origin not in item[0] for item in data[left + 1 : right + 1]
        ):
            return None
        return data[right][0][origin][0] > book[origin][0]

    r["tests"], r["candidate"] = analyze(dates, [], signals=sig, forward=same_contract)
    if warehouse:
        r["driver_tests"] = [driver_test(warehouse, dates, [], forward=same_contract)]
    if r["candidate"]:
        r["candidate"].update(
            contract=r["contract"],
            captured_at=captured,
            status="收件时冻结的研究估计，夜盘及开盘先后另核",
            condition="下一次同一具名合约的交易所结算价严格高于本次结算价。",
        )
    return r


DAILY_INDICATORS = {
    "cmd_XAU": ("real_yield", "cot_088691"),
    "cmd_XAG": ("real_yield", "cot_084691"),
    "cmd_HG": ("cot_085692",),
    "cmd_XPT": ("cot_076651",),
    "cmd_XPD": ("cot_075651",),
    "eia_wti": ("oil_inventory", "cot_067651"),
    "eia_brent": ("oil_inventory",),
    "eia_gas": ("gas_inventory", "cot_023651"),
    "dce_meal": ("cot_026603",),
}


def driver_test(indicator, days, values, forward=None):
    kind = indicator["kind"]
    points = indicator["points"]
    lag, steps, max_age = {
        "cot": (14, 1, 24),
        "inventory": (14, 1, 24),
        "yield": (4, 5, 12),
        "warehouse": (1, 1, 12),
    }[kind]
    source_dates = [date.fromisoformat(p[0]) for p in points]
    vals = [(p[1] - p[2]) / p[3] if kind == "cot" else p[1] for p in points]
    signals = []
    for d in map(date.fromisoformat, days):
        j = bisect_right(source_dates, d - timedelta(days=lag)) - 1
        valid = (
            j >= steps
            and (d - source_dates[j]).days <= max_age
            and (source_dates[j] - source_dates[j - steps]).days
            <= (12 if kind != "yield" else 16)
        )
        signals.append(
            (vals[j] > vals[j - steps] if kind == "cot" else vals[j] < vals[j - steps])
            if valid
            else None
        )
    tests, candidate = analyze(days, values, signals=signals, forward=forward)
    rule = {
        "cot": "基金净多头占总持仓较上周上升",
        "inventory": "库存较上周下降",
        "yield": "实际利率较此前五次发布下降",
        "warehouse": "交易所公布的交割仓单较上一观察下降",
    }[kind]
    if candidate:
        candidate["status"] = "按历史观察日加保守滞后建立的研究估计；没有首发版本登记。"
    return {
        "factor_id": indicator["id"],
        "name": indicator["name"],
        "factor": indicator["name"],
        "source": indicator["url"],
        "lag_days": lag,
        "condition": rule,
        "tests": tests,
        "candidate": candidate,
    }


def gold_case_checks(sg, shfe, domestic):
    cases = []
    byday = {p["date"]: p for p in shfe}
    silver = next(
        (
            x
            for x in sg["tracking"]
            if x["edition"].startswith("2026-11-27") and "沪银主力" in x["claim"]
        ),
        None,
    )
    on, after = "2026-11-27", "2026-11-30"
    if silver and on in byday and after in byday:
        book, contract, _ = select_contracts(
            byday[on].get("products", {}).get("ag", [])
        )
        final = select_contracts(byday[after].get("products", {}).get("ag", []))[0]
        if contract and contract in final:
            start = book[contract][0]
            end = final[contract][0]
            change = 100 * (end / start - 1)
            cases.append(
                {
                    "name": "沪银回吐风险",
                    "claim": silver["claim"],
                    "origin": on,
                    "outcome_on": after,
                    "contract": "AG" + contract,
                    "start": start,
                    "end": end,
                    "change_pct": change,
                    "result": f"同一交割月 AG{contract} 从 {start:g} 到 {end:g} 元/千克，日结算变化 {change:+.2f}%。",
                    "limitation": "这只检验首个后续交易日的结算方向。盘中是否曾回吐、基金溢价及油价判断各待独立数据。",
                    "source_url": byday[after]["url"],
                    "origin_source": byday[on]["url"],
                }
            )
    monday = next(
        (
            x
            for x in sg["tracking"]
            if x["edition"].startswith("2026-11-28") and "周一国内开盘" in x["claim"]
        ),
        None,
    )
    series = dict(domestic.get("pairs", []))
    if monday and on in series and after in series:
        a, b = series[on], series[after]
        cases.append(
            {
                "name": "周一国内金价开盘缺口",
                "claim": monday["claim"],
                "origin": on,
                "outcome_on": after,
                "start": a,
                "end": b,
                "change_pct": 100 * (b / a - 1),
                "result": f"Au99.99 两个交易日的收盘为 {a:g} 与 {b:g} 元/克。",
                "limitation": "交易日含前一晚夜盘。要判定周一日盘开盘缺口，需要周一开盘时刻的境内成交及前一可比收盘。",
                "source_url": domestic["url"],
            }
        )
    return cases


def calculate(state):
    captured = state["captured_at"]
    stamp = datetime.fromisoformat(captured)
    if (
        state["version"] != 1
        or stamp.tzinfo is None
        or datetime.fromisoformat(state["started_at"]) > stamp
    ):
        raise ValueError("资料时点无效")
    asof = stamp.astimezone(CST).date().isoformat()
    rows = []

    def receipt(record):
        if record.get("issue"):
            return
        at = datetime.fromisoformat(record["received_at"])
        if (
            at.tzinfo is None
            or at > stamp
            or not re.fullmatch(r"[0-9a-f]{64}", record["source_sha256"])
        ):
            raise ValueError("来源收件时刻或摘要无效")

    tick = state["intraday"]
    receipt(tick)
    models = {e["id"]: e for e in state["indicators"] if "points" in e}
    if any(
        e["kind"] == "cot" and any(len(v) != 4 or v[3] <= 0 for v in e["points"])
        for e in models.values()
    ):
        raise ValueError("持仓分母无效")
    stocks = state.get("stocks", [])
    for rec in stocks:
        receipt(rec)
    if stocks and [s["date"] for s in stocks] != [s["date"] for s in state["shfe"]]:
        raise ValueError("仓单日历错位")
    for name, (ident, unit) in WAREHOUSES.items():
        sources = [s for s in stocks if ident in s.get("stocks", {})]
        if sources:
            last = sources[-1]
            identifier = "warehouse_" + ident
            models[identifier] = {
                "id": identifier,
                "kind": "warehouse",
                "name": name + "注册仓单",
                "unit": unit,
                "url": last["url"],
                "received_at": last["received_at"],
                "source_sha256": last["source_sha256"],
                "points": [[s["date"], s["stocks"][ident][0]] for s in sources],
            }
    if set(state["daily"]) != set(DAILY):
        raise ValueError("商品清单缺项")
    for key, (name, family, unit, provider, symbol) in DAILY.items():
        rec = state["daily"][key]
        receipt(rec)
        typ = {
            "sge": "上金所日收盘",
            "inner": "供应商主力连续日线",
            "global": "供应商日线",
            "eia": "EIA 已发布现货日观察",
        }[provider]
        r = row_base(key, name, family, unit, typ, rec["url"], typ)
        days, values = checked_pairs(
            rec.get("pairs", []),
            asof,
            allow_signed=family in ("天然气", "原油", "能源化工"),
        )
        notes = {
            "eia": "报价反映具体地区和质量。EIA发布有时滞，当日盘中期货另列。",
            "sge": "单位及合约按上金所。交易日可能始于前一晚。T+D 的递延费、Au99.99 的提货条件及零售加工费分别处理。",
            "inner": "主力选择与换月按供应商口径。换月价差可能改变趋势。具名交易所结算另列。",
            "global": "发布商的日线截点及连续合约换月会造成价差；伦敦定盘、纽约日收和期货结算各有口径。",
        }[provider]
        if key in ("cmd_XPT", "cmd_XPD"):
            notes += (
                " 分发商盘口名为纽约铂金或纽约钯金，交割月份及与伦敦现货的等价性未核。"
            )
        r["quality"] = typ if days else "价格待核"
        r["received_at"] = rec.get("received_at")
        r["tests"], r["candidate"] = analyze(days, values)
        r["driver_tests"] = [
            driver_test(models[f], days, values)
            for f in DAILY_INDICATORS.get(key, ())
            if f in models
        ]
        price_summary(r, days, values, captured, notes)
        if symbol in tick["ticks"] and provider == "global":
            intr = tick["ticks"][symbol]
            if datetime.fromisoformat(intr["at"]) > datetime.fromisoformat(
                tick["received_at"]
            ) or not positive(intr["value"]):
                raise ValueError("盘口时钟或值不符")
            lag = (
                datetime.fromisoformat(tick["received_at"])
                - datetime.fromisoformat(intr["at"])
            ).total_seconds()
            r["intraday"] = {
                **intr,
                "received_at": tick["received_at"],
                "url": tick["url"],
                "quote_age_seconds_at_receipt": round(lag, 2),
                "delay_note": "公开分发盘口；该时差按源时钟与接收时刻计算，交易所至发布商的固有延迟未披露。",
            }
        rows.append(r)
    shfe = state["shfe"]
    for rec in shfe:
        receipt(rec)
    if [r["date"] for r in shfe] != [
        d for d, _ in state["daily"]["cmd_Au9999"]["pairs"]
    ][-260:]:
        raise ValueError("上期所日历与参考市场不符")
    for key, (name, family, unit) in FUTURES.items():
        rows.append(
            curve_row(
                key, name, family, unit, shfe, captured, models.get("warehouse_" + key)
            )
        )
    wb = state["worldbank"]
    receipt(wb)
    for k, (name, family, unit) in MONTHLY.items():
        r = row_base(
            "wb_" + k.lower().replace(",", "").replace(" ", "_"),
            "世界银行" + name + "月均",
            family,
            unit,
            "自然月美元均价",
            wb["url"],
            "月度商品原表",
        )
        d, p = checked_pairs(wb["series"].get(k, []), asof)
        r["tests"], r["candidate"] = analyze(d, p, monthly=True)
        r["quality"] = "已发布月均" if d else "月表待核"
        r["received_at"] = wb.get("received_at")
        price_summary(
            r,
            d,
            p,
            captured,
            "目标为后续月均变化，月内不能按整月平均价格成交。历史为本轮取得版本，无法追溯每次修订的首发版本。",
        )
        rows.append(r)
    inds = []
    for e in state["indicators"] + [
        v for v in models.values() if v["kind"] == "warehouse"
    ]:
        receipt(e)
        for prior in e.get("parts", []):
            receipt(prior)
        if e.get("issue"):
            inds.append({**e, "observed_on": None, "value": None})
            continue
        vals = e["points"]
        if not vals or any(
            iso(v[0]) > asof
            or (i and v[0] <= vals[i - 1][0])
            or not all(math.isfinite(n) for n in v[1:])
            for i, v in enumerate(vals)
        ):
            raise ValueError("基本面观察缺数或时间错误")
        latest = vals[-1]
        val = latest[1] - latest[2] if e["kind"] == "cot" else latest[1]
        row = {k: v for k, v in e.items() if k not in ("points", "parts", "release_source_bytes_b64")}
        row.update(observed_on=latest[0], value=val)
        if e["kind"] == "cot":
            row.update(
                long=latest[1],
                short=latest[2],
                open_interest=latest[3],
                net_oi_pct=100 * val / latest[3],
            )
        if len(vals) > 1:
            prev = vals[-2]
            row["previous_on"] = prev[0]
            row["change"] = val - (prev[1] - prev[2] if e["kind"] == "cot" else prev[1])
        inds.append(row)
    sg = state["signed_gold"]
    settled = sg["scored_rows"]
    gold = {
        **sg,
        "outcomes": dict(Counter(r["label"] for r in settled)),
        "case_checks": gold_case_checks(sg, shfe, state["daily"]["cmd_Au9999"]),
        "domestic_premium": {
            "value": None,
            "unit": "元/克",
            "formula": "同刻 Au99.99 元/克 − XAU 美元/金衡盎司 × 在岸美元兑人民币 ÷ 31.1034768",
            "evidence": "本次未获得同分钟三方盘口。日收盘、国际盘中、外汇中间价各自保留原时刻。",
        },
        "explanation": "原刊标签包含部分兑现、条件触发及数据维护，不能当作独立金价方向命中率。国内实物应对齐规格、净重、税费、工费、卖出及回购时刻。四大行实物条、品牌工费和回购双边价缺同刻报价，原刊渠道参考价保留观察日期。",
    }
    return {
        "captured_at": captured,
        "rows": rows,
        "indicators": inds,
        "gold_review": gold,
        "sources": WEB,
        "method": "每个日线或月均序列按此前20次或3次价格强弱分组，过去结果向该序列历史上涨频率收缩。分月期货以近远月结算相对位置分组，用同一具名合约的未来结算作标签。1、5、20个观察或1、3、6个月的测试按期限间隔取样，训练结果必须已在起点前结束。概率误差为布里尔分数，越小越好。驱动单项检验让 CFTC 持仓及 EIA 库存滞后14个自然日，实际利率滞后4日，上海仓单滞后1日；以同一批有值日期的历史上涨频率作对照。历史版本在本轮采集，过去发布时间和修订记录仍有缺口。资产及期限之间存在重叠，不能将比较次数当作独立试验。",
        "shfe_requested": len(shfe),
        "shfe_verified": sum("products" in r for r in shfe),
        "warehouse_requested": len(stocks),
        "warehouse_verified": sum("stocks" in r for r in stocks),
        "uncertainty_method": "每笔用同一观察的基准布里尔误差减去模型误差，正值表示模型更好。有40笔以上时用 Newey–West 方差、滞后阶数取样本量的四次方根向下取整，给连续误差相关下的近似95%区间。另给四个相邻时段的差值。区间未经跨品种多重比较调整。",
    }


def archive_file(path):
    if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
        raise ValueError("存档名称错误")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != path.stem:
        raise ValueError("存档内容与摘要不符")
    return json.loads(raw)


def trial_ledgers(folder):
    return [archive_file(p) for p in sorted((folder / "trials").glob("*.json"))]


WINDOW_NAMES = {
    "full_period": "整段前瞻",
    "intraday": "交易时段已开始的估计",
    "partial_month": "目标月份已开始的月均估计",
    "delayed_publication": "滞后发布核对",
    "unverified": "交易窗口待核",
}


def issue_window(entry, issued):
    key = entry["id"]
    origin = date.fromisoformat(entry["origin_date"])
    if key.startswith("wb_"):
        first = (origin.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        # Require being before the month starts in the earliest civil time zone.
        if issued.astimezone(timezone(timedelta(hours=14))).date() < first:
            return "full_period"
        return (
            "delayed_publication"
            if issued.astimezone(timezone(timedelta(hours=-12))).date() >= end
            else "partial_month"
        )
    provider = "shfe" if key.startswith("shfe_") else DAILY[key][3]
    if provider == "eia":
        return "delayed_publication"
    if provider == "global":
        ny = issued.astimezone(NY)
        ny_day = ny.date()
        ny_t = ny.time()
        wd = ny.weekday()
        # CME/COMEX Globex closes daily 17:00-18:00 NY and Fri 17:00 -> Sun 18:00 NY.
        if (
            (wd < 5 and time(17) <= ny_t < time(18) and origin == ny_day)
            or (wd == 4 and ny_t >= time(17) and origin == ny_day)
            or (wd == 5 and origin == ny_day - timedelta(days=1))
            or (wd == 6 and ny_t < time(18) and origin == ny_day - timedelta(days=2))
        ):
            return "full_period"
        return "intraday" if origin < ny_day else "unverified"
    local = issued.astimezone(CST)
    earliest = time(19, 50) if provider == "sge" else time(20, 55)
    if origin == local.date() and time(16) <= local.time() < earliest:
        return "full_period"
    if origin < local.date() or origin == local.date() and local.time() >= earliest:
        return "intraday"
    return "unverified"


def register_trial(root):
    root = Path(root)
    folder = root / STORE
    with state_write_lock(root):
        pointer = json.loads((folder / "latest.json").read_bytes())
        k = pointer["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", k):
            raise ValueError("行情摘要错误")
        state = archive_file(folder / (k + ".json"))
        rows = calculate(state)["rows"]
        prior = {
            (r["id"], r["origin_date"])
            for l in trial_ledgers(folder)
            for r in l["predictions"]
        }
        entries = []
        for r in rows:
            c = r["candidate"]
            if not c or (r["id"], c["origin_date"]) in prior:
                continue
            entries.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "basis": r["basis"],
                    "origin_date": c["origin_date"],
                    "origin_value": r["value"],
                    "contract": r.get("contract"),
                    "p_up": c["p_up"],
                    "p_baseline": c["p_baseline"],
                    "source_url": r["sources"][0]["url"],
                }
            )
        if not entries:
            return 0
        issued = now()
        if datetime.fromisoformat(issued) < datetime.fromisoformat(
            state["captured_at"]
        ):
            raise ValueError("登记不能早于行情接收")
        for entry in entries:
            entry["window"] = issue_window(entry, datetime.fromisoformat(issued))
        packet = {
            "version": 1,
            "issued_at": issued,
            "source_sha256": k,
            "source_captured_at": state["captured_at"],
            "predictions": entries,
        }
        raw = encoded(packet)
        install_locked(
            root, [(folder / "trials" / (sha256(raw).hexdigest() + ".json"), raw)]
        )
        return len(entries)


def settle_one(entry, state, issued_at):
    key = entry["id"]
    origin = entry["origin_date"]
    if key.startswith("shfe_"):
        product = key[len("shfe_") :]
        contract = entry["contract"][len(product) :]
        sessions = state["shfe"]
        if not any(x["date"] == origin for x in sessions):
            return None
        record = next((r for r in sessions if r["date"] > origin), None)
        if not record or "products" not in record:
            return None
        if datetime.fromisoformat(record["received_at"]) <= issued_at:
            return None
        matched = next(
            (r for r in record["products"].get(product, []) if r[0] == contract), None
        )
        if not matched:
            return {
                "status": "缺同月合约，停止计分",
                "outcome_on": record["date"],
                "settled": False,
                "terminal": True,
            }
        series = [(record["date"], matched[1])]
    else:
        if key in DAILY:
            record = state["daily"][key]
            pairs = record.get("pairs", [])
        elif key.startswith("wb_"):
            name = next(
                n
                for n in MONTHLY
                if "wb_" + n.lower().replace(",", "").replace(" ", "_") == key
            )
            record = state["worldbank"]
            pairs = record["series"].get(name, [])
        else:
            raise ValueError("未知预测标的")
        if not any(d == origin for d, v in pairs):
            return None
        series = [(d, v) for d, v in pairs if d > origin][:1]
    if not series or datetime.fromisoformat(record["received_at"]) <= issued_at:
        return None
    d, p = series[0]
    base = entry["origin_value"]
    stale = (date.fromisoformat(d) - date.fromisoformat(origin)).days > (
        45 if key.startswith("wb_") else 12
    )
    timezone = NY if key in DAILY and DAILY[key][3] in ("global", "eia") else CST
    later = date.fromisoformat(d) > issued_at.astimezone(timezone).date()
    eligible = later and not stale and issue_window(entry, issued_at) == "full_period"
    y = int(p > base)
    status = (
        "已核首个后续观察"
        if eligible
        else ("观察间隔过长" if stale else "盘中、月内或滞后披露的原估计核对")
    )
    return {
        "status": status,
        "outcome_on": d,
        "outcome_value": p,
        "actual_up": bool(y),
        "settled": True,
        "terminal": True,
        "score_eligible": eligible,
        "first_received_at": record["received_at"],
        "outcome_source": record["url"],
        "model_brier": (entry["p_up"] - y) ** 2,
        "baseline_brier": (entry["p_baseline"] - y) ** 2,
    }


EIA_SPOT_HISTORY = {
    "eia_wti": (
        "pet/hist/RWTCD.htm", "Cushing, OK WTI Spot Price FOB (Dollars per Barrel)"
    ),
    "eia_brent": (
        "pet/hist/RBRTED.htm", "Europe Brent Spot Price FOB (Dollars per Barrel)"
    ),
    "eia_gas": (
        "ng/hist/rngwhhdd.htm", "Henry Hub Natural Gas Spot Price (Dollars per Million Btu)"
    ),
}


def eia_spot_rows(raw, key, origin, target, publication):
    page = raw.decode("utf-8-sig")
    title = re.search(r"<title>(.*?)</title>", page)
    released = re.search(r">Release Date: ([\d/]+)</td>", page)
    if not title or " ".join(title[1].split()) != EIA_SPOT_HISTORY[key][1]:
        raise ValueError("EIA 历史表品种或现货单位不符")
    if not released or (
        datetime.strptime(released[1], "%m/%d/%Y").date().isoformat() != publication
    ):
        raise ValueError("EIA 历史表发布日不符")
    headings = re.findall(r"<th[^>]*\bclass='G'[^>]*>([^<]*)</th>", page)
    if [unescape(day).strip() for day in headings] != ["Mon", "Tue", "Wed", "Thu", "Fri"]:
        raise ValueError("EIA 历史表星期列顺序不符")
    rows = []
    for week, cells in re.findall(
        r"<td class='B6'>([^<]+)\s+to\s+[^<]+</td>(.*?)</tr>", page, re.S
    ):
        monday = datetime.strptime(" ".join(unescape(week).split()), "%Y %b-%d").date()
        if monday.isoformat() > target or (monday + timedelta(days=4)).isoformat() < origin:
            continue
        values = re.findall(r"<td class='B3'>([^<]*)</td>", cells)
        if monday.weekday() != 0 or len(values) != 5:
            raise ValueError("EIA 历史表观察日与星期列不符")
        for index, value in enumerate(values):
            day = (monday + timedelta(days=index)).isoformat()
            if origin <= day <= target and value.strip():
                rows.append((day, price_number(value.strip())))
    if [day for day, _ in rows] != [origin, target]:
        raise ValueError("EIA 历史表缺原起点或目标日并列记录")
    return rows


def eia_settlement_state(folder, manifest, captured):
    if manifest.get("version") != 1:
        raise ValueError("EIA 结算回执版本不符")
    scope = manifest["registration"]
    earliest, target = scope["origin_date"], scope["target_date"]
    daily = {}
    payloads = read_payloads(folder, manifest)
    for key, source in manifest["sources"].items():
        canonical = "https://www.eia.gov/dnav/" + EIA_SPOT_HISTORY[key][0]
        received = datetime.fromisoformat(source["received_at"])
        released = source["publication_date"]
        if (
            source["url"] != canonical
            or received.tzinfo is None
            or received > captured
            or not (
                earliest < target <= released <= received.astimezone(NY).date().isoformat()
            )
        ):
            raise ValueError("EIA 结算回执来源或时序不符")
        pairs = eia_spot_rows(payloads[key], key, earliest, target, released)
        daily[key] = {
            "url": canonical, "received_at": source["received_at"], "pairs": pairs,
            "publication_date": released,
        }
    return {"daily": daily}


def forward_review(folder, ledgers, cutoff):
    packets = [l for l in ledgers if datetime.fromisoformat(l["issued_at"]) <= cutoff]
    origins = {}
    rows = []
    keys = set()
    for pack in sorted(packets, key=lambda p: p["issued_at"]):
        issued = datetime.fromisoformat(pack["issued_at"])
        if issued.tzinfo is None or not re.fullmatch(
            "[0-9a-f]{64}", pack["source_sha256"]
        ):
            raise ValueError("预测来源或时点无效")
        origins.setdefault(pack["source_sha256"], pack["source_captured_at"])
        for entry in pack["predictions"]:
            key = (entry["id"], entry["origin_date"])
            if key in keys or not all(
                0 <= entry[p] <= 1 for p in ("p_up", "p_baseline")
            ):
                raise ValueError("预测重复或概率异常")
            keys.add(key)
            window = issue_window(entry, issued)
            if entry.get("window", window) != window:
                raise ValueError("登记时段分类不符")
            rows.append(
                {
                    **entry,
                    "window": window,
                    "window_label": WINDOW_NAMES[window],
                    "issued_at": pack["issued_at"],
                    "source_sha256": pack["source_sha256"],
                    "status": "等候下一次同口径观察",
                    "settled": False,
                    "terminal": False,
                }
            )
    if packets:
        archives = []
        for f in folder.glob("*.json"):
            if not re.fullmatch("[0-9a-f]{64}", f.stem):
                continue
            state = archive_file(f)
            if is_gold_only_receipt(state):
                continue
            if f.stem in origins:
                if state["captured_at"] != origins.pop(f.stem):
                    raise ValueError("登记与行情接收时间不符")
            t = datetime.fromisoformat(state["captured_at"])
            if (
                datetime.fromisoformat(min(p["issued_at"] for p in packets))
                < t
                <= cutoff
            ):
                archives.append((t, f.stem, state, None))
        if origins:
            raise ValueError("登记引用的行情缺失")
        for captured, _, digest, manifest in settlement_receipts(folder, cutoff):
            state = eia_settlement_state(folder, manifest, captured)
            archives.append((captured, digest, state, manifest["registration"]))
        for captured, digest, state, scope in sorted(archives):
            for r in rows:
                issued = datetime.fromisoformat(r["issued_at"])
                if r["terminal"] or captured <= issued:
                    continue
                if scope is not None:
                    receipt = state["daily"].get(r["id"])
                    if (
                        receipt is None
                        or r["source_sha256"] != scope["source_sha256"]
                        or r["issued_at"] != scope["issued_at"]
                        or r["origin_date"] != scope["origin_date"]
                    ):
                        continue
                    if receipt["pairs"][0][1] != r["origin_value"]:
                        raise ValueError("EIA 同源结算起点与冻结登记不符")
                result = settle_one(r, state, issued)
                if result:
                    if scope is not None:
                        result["source_publication_date"] = receipt["publication_date"]
                    r.update(**result, outcome_snapshot_sha256=digest)
    scored = [r for r in rows if r.get("score_eligible")]

    def avg(k):
        return sum(r[k] for r in scored) / len(scored) if scored else None

    by_window = {}
    for key, label in WINDOW_NAMES.items():
        group = [r for r in rows if r["window"] == key]
        by_window[key] = {
            "label": label,
            "registered": len(group),
            "settled": sum(r["settled"] for r in group),
            "pending": sum(not r["terminal"] for r in group),
        }
    return {
        "registered": len(rows),
        "settled": sum(r["settled"] for r in rows),
        "pending": sum(not r["terminal"] for r in rows),
        "scored": len(scored),
        "model_brier": avg("model_brier"),
        "baseline_brier": avg("baseline_brier"),
        "rows": rows,
        "by_window": by_window,
        "note": "以真实登记时刻区分整段、盘中、月内及滞后披露。国际行情以最近完整日为起点；境内上金所夜市20时起，上期所集合竞价20时55分起。只将有整段前瞻且目标观察日晚于登记日的试验纳入整体概率误差。实际发布较迟的观察另核。",
    }


GLD_ARCHIVE = "https://api.spdrgoldshares.com/api/v1/historical-archive?product=gld&exchange=NYSE&lang=en"
GLD_HOME = "https://www.spdrgoldshares.com/usa/gld/"
SAFE_HOME = "https://www.safe.gov.cn/safe/whcb/index.html"


def gld_holdings(raw, rec, first_price_date):
    table = workbook_rows(raw, "US GLD Historical Archive")
    cols = {v: k for k, v in table[0].items()}
    day, tonnes, ounces = [
        cols[k] for k in ("Date", "Tonnes of Gold", "Total Ounces of Gold in the Trust")
    ]
    points = []
    for row in table[1:]:
        value = positive(row.get(tonnes))
        if value is None:
            continue
        observation = datetime.strptime(row[day], "%d-%b-%Y").date()
        oz = positive(row.get(ounces))
        if oz is None or abs(oz * 31.1034768 / 1_000_000 - value) > 0.025:
            raise ValueError("GLD 吨数和金衡盎司换算不符")
        if points and observation <= points[-1][0]:
            raise ValueError("GLD 日期不连续排序")
        points.append((observation, value))
    if len(points) < 260:
        raise ValueError("GLD 年度历史不足")
    latest, value = points[-1]
    cutoff = latest.replace(
        year=latest.year - 1,
        day=min(latest.day, 28) if latest.month == 2 else latest.day,
    )
    year = next((p for p in reversed(points) if p[0] <= cutoff), None)
    if year is None or (cutoff - year[0]).days > 7:
        raise ValueError("缺上年可比观察")
    desc = {
        **rec,
        "id": "gld_tonnes",
        "name": "SPDR Gold Shares（GLD）信托实物黄金",
        "frequency": "纽约交易日",
        "observed_on": latest.isoformat(),
        "value": value,
        "unit": "公吨",
        "previous_on": points[-2][0].isoformat(),
        "previous": points[-2][1],
        "change": round(value - points[-2][1], 4),
        "year_ago_on": year[0].isoformat(),
        "year_ago": year[1],
        "yoy_change": round(value - year[1], 4),
        "yoy_pct": 100 * (value / year[1] - 1),
        "release_date": None,
        "history_n": len(points),
        "public_page": GLD_HOME,
        "limitations": "吨数变动包含申赎及费用等，可与黄金价格互相影响。GLD 只代表一只基金。官方归档有观察日期，历史逐笔首发时刻未给出。",
    }
    # Preserve derived five-session signals for an independently reproducible score.
    # The publisher's complete historical workbook remains at its own download URL.
    signals = [
        [d.isoformat(), v > points[i - 5][1]]
        for i, (d, v) in enumerate(points)
        if i >= 5
        and (d - points[i - 5][0]).days <= 14
        and d >= date.fromisoformat(first_price_date) - timedelta(days=25)
    ]
    return desc, signals


def safe_reserve_points(raw, year):
    rows = workbook_rows(raw, "Sheet1")
    head = next(
        r
        for r in rows
        if "项目" in r.get("A", "") and any(str(year) + "." in v for v in r.values())
    )
    units = next(r for r in rows if r.get("B", "").strip() == "亿美元")
    amount = next(
        r for r in rows if re.fullmatch(r"4\s*\.?\s*黄金", r.get("A", "").strip())
    )
    qty = next(r for r in rows if any("万盎司" in v for v in r.values()))
    out = []
    for month in range(1, 13):
        # Each month spans TWO columns, denominated in USD and SDR respectively.
        left = chr(ord("B") + 2 * (month - 1))
        right = chr(ord(left) + 1)
        if (
            units.get(left, "").strip() != "亿美元"
            or units.get(right, "").strip() != "亿SDR"
        ):
            raise ValueError("官方储备的美元与 SDR 列无法对齐")
        if abs(float(head[left]) - float(f"{year}.{month:02d}")) > 1e-6:
            raise ValueError("官方储备月份列错位")
        cell = qty.get(left, "").strip()
        if not cell:
            continue
        match = re.fullmatch(r"([\d,.]+)\s*万盎司", cell)
        if not match or qty.get(right, "").strip() not in ("", cell):
            raise ValueError("黄金储备实物单位或同月两栏有冲突")
        number = positive(match.group(1).replace(",", ""))
        dollar = positive(amount.get(left, "").strip().replace(",", ""))
        if not number or not dollar:
            raise ValueError("官方储备数量或价值无效")
        day = (date(year, month, 28) + timedelta(days=4)).replace(day=1) - timedelta(
            days=1
        )
        out.append([day.isoformat(), number, dollar])
    return out


def safe_gold():
    raw, _ = download(SAFE_HOME)
    content = raw.decode()
    matches = re.findall(
        r'<a\s+href="([^"]+)"\s+title="官方储备资产（(\d{4})年）"', content
    )
    listings = {int(year): urljoin(SAFE_HOME, link) for link, year in matches}
    if len(listings) < 2:
        raise ValueError("外管局未检索到两个可比年度")
    years = sorted(listings)[-2:]
    data = []
    sources = []
    for year in years:
        url = listings[year]
        page, pr = download(url)
        html = page.decode()
        date_match = re.search(
            r"发布日期[：:]\s*</dt>\s*<dd[^>]*>\s*(\d{4}-\d{2}-\d{2})", html
        )
        links = re.findall(
            r'<a[^>]+href="([^"]+\.xlsx)"[^>]*>\s*xlsx\s*</a>', html, re.I
        )
        if not date_match or not links:
            raise ValueError("外管局发布日或年度表缺失")
        book, rec = download(urljoin(url, links[-1]), url)
        points = safe_reserve_points(book, year)
        if not points or points[-1][0] > date_match[1]:
            raise ValueError("外管局观察晚于发布")
        sources.append(
            {
                **rec,
                "release_date": date_match[1],
                "public_page": url,
                "page_source_sha256": pr["source_sha256"],
            }
        )
        data.extend(points)
    latest, prev = data[-1], data[-2]
    yyyy, mm, _ = latest[0].split("-")
    year = next((r for r in data if r[0].startswith(f"{int(yyyy)-1}-{mm}-")), None)
    if year is None:
        raise ValueError("官方储备同比月份缺失")
    value = latest[1]
    s = sources[-1]
    return {
        **s,
        "id": "china_official_reserves",
        "name": "中国官方黄金储备数量",
        "frequency": "月末存量",
        "observed_on": latest[0],
        "value": value,
        "unit": "万金衡盎司",
        "previous_on": prev[0],
        "previous": prev[1],
        "change": value - prev[1],
        "year_ago_on": year[0],
        "year_ago": year[1],
        "yoy_change": value - year[1],
        "yoy_pct": 100 * (value / year[1] - 1),
        "usd_100m": latest[2],
        "usd_unit": "亿美元",
        "history_n": len(data),
        "release_precision": "北京时间日期，未证实具体时分",
        "limitations": "黄金美元估值同时受单价、数量影响。公布的储备是月末存量，未披露每笔购金的成交日及价格。年度表记录最新修订，历月首发版本未逐笔核到，未重建日频交易信号。",
        "parts": sources,
        "points": data,
    }


def institutional_report(packet, state):
    if not packet:
        return {"captured_at": None, "rows": [], "tests": []}
    packets = {r["id"]: r for r in packet["rows"]}
    signal = packet["gld_signals"]
    tests = []
    if signal:
        dates, values = checked_pairs(
            state["daily"]["cmd_XAU"]["pairs"], packet["captured_at"][:10]
        )
        observed = [date.fromisoformat(d) for d, v in signal]
        flags = []
        for day in map(date.fromisoformat, dates):
            i = bisect_right(observed, day - timedelta(days=3)) - 1
            flags.append(
                signal[i][1] if i >= 0 and (day - observed[i]).days <= 9 else None
            )
        tests, _ = analyze(dates, values, signals=flags)
    return {
        "captured_at": packet["captured_at"],
        "price_snapshot_sha256": packet["price_snapshot_sha256"],
        "rows": [
            {k: v for k, v in p.items() if k not in ("points", "parts")}
            for p in packets.values()
        ],
        "tests": tests,
        "rule": "GLD 的实物吨数与此前五次有效观察比较。价格起点只能使用至少三天前的持仓，超过九个自然日则留空。以同样本历史上涨频率为基准；历史为本次取得的版本。月度官方储备只作基本面观察。",
    }


def capture_institutional(root):
    root = Path(root)
    folder = root / STORE
    with state_read_lock(root):
        k = json.loads((folder / "latest.json").read_bytes())["sha256"]
        state = archive_file(folder / (k + ".json"))
    rows = []
    signals = []
    try:
        raw, rec = download(GLD_ARCHIVE, GLD_HOME)
        gld, signals = gld_holdings(raw, rec, state["daily"]["cmd_XAU"]["pairs"][0][0])
        rows.append(gld)
    except (KeyError, StopIteration, ValueError, OSError, ET.ParseError) as e:
        rows.append(
            {
                "id": "gld_tonnes",
                "name": "GLD 信托实物黄金",
                "value": None,
                "url": GLD_ARCHIVE,
                "received_at": now(),
                "issue": str(e)[:160],
            }
        )
    try:
        rows.append(safe_gold())
    except (KeyError, StopIteration, ValueError, OSError, ET.ParseError) as e:
        rows.append(
            {
                "id": "china_official_reserves",
                "name": "中国官方黄金储备数量",
                "value": None,
                "url": SAFE_HOME,
                "received_at": now(),
                "issue": str(e)[:160],
            }
        )
    packet = {
        "captured_at": now(),
        "rows": rows,
        "gld_signals": signals,
        "price_snapshot_sha256": k,
    }
    result = institutional_report(packet, state)
    raw = encoded(packet)
    with state_write_lock(root):
        install_locked(
            root, [(folder / "institutions" / (sha256(raw).hexdigest() + ".json"), raw)]
        )
    return result


def capture_retail(root):
    """Preserve what the bank actually serves, including undated reference quotes."""
    root = Path(root)
    portal = "https://www.ccb.com/chn/home/gjs_sp/scxq/jxgjsxq/index.shtml"
    checks = []
    for product, filename in [
        ("标准建行金", "gjsycj01.xml"),
        ("建行黄金积存", "gjshjjc01.xml"),
    ]:
        url = "https://www.ccb.com/cn/home/news/" + filename
        try:
            fetcher = _download_ccb if download is _DEFAULT_DOWNLOAD else download
            data, rec = fetcher(url, portal)
            items = ET.fromstring(data).findall(".//ReferencePriceSettlement")
            if product == "标准建行金":
                row = next(
                    r
                    for r in items
                    if r.findtext("PM_PD_ID") == "291000001"
                    and r.findtext("Inst_Apl_Scop_ID") == "110000000"
                )
                offer = positive(row.findtext("Br_Sell_Prc"))
                bid = positive(row.findtext("Br_Bybk_Prc"))
                scope = "官网产品291000001，分行机构范围110000000，单位元/克；实际提取的规格、手续费及网点回收条件仍须核对。"
            else:
                row = next(
                    r
                    for r in items
                    if r.findtext("PM_Txn_Vrty_Cd") == "23"
                    and r.findtext("CcyCd") == "156"
                )
                offer = positive(row.findtext("Cst_Buy_Prc"))
                bid = positive(row.findtext("Cst_Sell_Prc"))
                scope = "个人黄金积存，人民币元/克，客户视角的购入和赎回参考价。"
            if not bid or not offer or bid > offer:
                raise ValueError("缺可比双边价")
            observed = row.findtext("Tms")
            observed = (
                datetime.fromisoformat(observed).replace(tzinfo=CST).isoformat()
                if observed
                else None
            )
            age = (
                None
                if not observed
                else (
                    datetime.fromisoformat(rec["received_at"])
                    - datetime.fromisoformat(observed)
                ).total_seconds()
                / 86400
            )
            if age is not None and age < 0:
                raise ValueError("源时钟异常")
            status = (
                "源未提供报价时刻"
                if age is None
                else "历史参考" if age > 1 else "有源时刻的银行参考报价"
            )
            checks.append(
                {
                    **rec,
                    "name": product,
                    "observed_at": observed,
                    "ask": offer,
                    "bid": bid,
                    "unit": "元/克",
                    "status": status,
                    "source_age_days": age,
                    "scope": scope,
                    "portal": portal,
                }
            )
        except (OSError, ET.ParseError, StopIteration, ValueError) as exc:
            checks.append(
                {
                    "name": product,
                    "url": url,
                    "received_at": now(),
                    "observed_at": None,
                    "ask": None,
                    "bid": None,
                    "status": "资料待核",
                    "issue": str(exc)[:140],
                }
            )
    packet = {"captured_at": now(), "rows": checks}
    raw = encoded(packet)
    with state_write_lock(root):
        install_locked(
            root, [(root / STORE / "retail" / (sha256(raw).hexdigest() + ".json"), raw)]
        )
    return packet


def load_verified(root=ROOT, known_at=None):
    root = Path(root)
    with state_read_lock(root):
        pointer = json.loads((root / STORE / "latest.json").read_bytes())
        k = pointer["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", k):
            raise ValueError("商品资料摘要无效")
        file = root / STORE / (k + ".json")
        if known_at is not None:
            cutoff = datetime.fromisoformat(known_at)
            if cutoff.tzinfo is None:
                raise ValueError("回放时间须带时区")
            candidates = []
            for f in (root / STORE).glob("*.json"):
                if re.fullmatch("[0-9a-f]{64}", f.stem):
                    b = f.read_bytes()
                    if sha256(b).hexdigest() != f.stem:
                        raise ValueError("历史商品资料已改变")
                    payload = json.loads(b)
                    if is_gold_only_receipt(payload):
                        continue
                    t = datetime.fromisoformat(payload["captured_at"])
                    if t <= cutoff:
                        candidates.append((t, f))
            if not candidates:
                raise ValueError("该时刻尚无已收到的商品资料")
            file = max(candidates)[1]
        raw = file.read_bytes()
        limit = (
            datetime.fromisoformat(known_at) if known_at else datetime.now(timezone.utc)
        )

        def supplemental(name):
            documents = (archive_file(f) for f in (root / STORE / name).glob("*.json"))
            return max(
                (
                    r
                    for r in documents
                    if datetime.fromisoformat(r["captured_at"]) <= limit
                ),
                key=lambda r: r["captured_at"],
                default=None,
            )

        latest_retail = supplemental("retail") or {"captured_at": None, "rows": []}
        institutions = supplemental("institutions")
        institution_state = (
            archive_file(
                root / STORE / (institutions["price_snapshot_sha256"] + ".json")
            )
            if institutions
            else None
        )
        trials = forward_review(
            root / STORE,
            trial_ledgers(root / STORE),
            (
                datetime.fromisoformat(known_at)
                if known_at
                else datetime.now(timezone.utc)
            ),
        )
    if sha256(raw).hexdigest() != file.stem:
        raise ValueError("商品资料与冻结摘要不符")
    doc = json.loads(raw)
    if is_gold_only_receipt(doc):
        raise ValueError("商品资料指针不能指向黄金单项凭证")
    if file.stem == k and doc["captured_at"] != pointer["captured_at"]:
        raise ValueError("最新商品资料时刻不符")
    result = calculate(doc)
    result["gold_review"]["retail_evidence"] = latest_retail
    result["gold_review"]["institutional"] = institutional_report(
        institutions, institution_state
    )
    return {**result, "forward_trial": trials}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=("capture", "check", "register", "settle", "retail", "institutions"),
    )
    p.add_argument("--root", type=Path, default=ROOT)
    args = p.parse_args()
    if args.action == "capture":
        print(capture(args.root))
        capture_retail(args.root)
        capture_institutional(args.root)
    if args.action == "institutions":
        print(json.dumps(capture_institutional(args.root), ensure_ascii=False))
    if args.action == "retail":
        print(json.dumps(capture_retail(args.root), ensure_ascii=False))
    if args.action == "register":
        print("本次新增登记", register_trial(args.root))
    rep = load_verified(args.root)
    print(
        json.dumps(
            {
                "captured_at": rep["captured_at"],
                "rows": len(rep["rows"]),
                "current": sum(r["value"] is not None for r in rep["rows"]),
                "ticks": sum(bool(r["intraday"]) for r in rep["rows"]),
                "indicators": len(rep["indicators"]),
                "exchange_sessions": rep["shfe_verified"],
                "forward_trial": {
                    k: v
                    for k, v in rep["forward_trial"].items()
                    if k not in ("rows", "note")
                },
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

"""官方曲线、资金价格和外汇读数；保存原始回包，按当时已收到的版本离线复算。"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import re
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.http_transport import HostRateLimiter, fetch_bytes as transport_fetch_bytes
    from .providers import fed_h15
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from gir_core.http_transport import HostRateLimiter, fetch_bytes as transport_fetch_bytes
    from providers import fed_h15
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_rates")
SETTLEMENT_TIME_FORMAT = "%Y%m%dT%H%M%S.%fZ"
BJ, NY, EU = (
    ZoneInfo(s) for s in ("Asia/Shanghai", "America/New_York", "Europe/Berlin")
)
CN_API = "https://yield.chinabond.com.cn/cbweb-mn/pgxh/historyQuery"
CN_CURVE_RELEASE = time(17, 30)
TR_API = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"
NY_API = "https://markets.newyorkfed.org/api/rates"
CF_API = "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/"
ECB_API = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+GBP+JPY+HKD+CNY+KRW+CHF+CAD+AUD+INR.EUR.SP00.A"
HK_API = "https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity"
HK_GOVBOND_API = "https://api.hkma.gov.hk/public/market-data-and-statistics/monthly-statistical-bulletin/gov-bond/instit-bond-price-yield-daily"
HK_EFBN_API = "https://api.hkma.gov.hk/public/market-data-and-statistics/monthly-statistical-bulletin/efbn/efbn-yield-daily"
SSE_API = "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/204001?select=date,open,high,low,close,volume&begin=-500&end=-1"
FDR_API = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis"
METHODS = {
    "cgb": "https://yield.chinabond.com.cn/cbweb-czb-web/czb/bzcxsmDown?locale=cn_ZH",
    "treasury": "https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics",
    "funding": "https://www.newyorkfed.org/markets/reference-rates/additional-information-about-reference-rates",
    "hkma": "https://apidocs.hkma.gov.hk/documentation/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity/",
    "hk_govbond": "https://apidocs.hkma.gov.hk/documentation/market-data-and-statistics/monthly-statistical-bulletin/gov-bond/instit-bond-price-yield-daily/",
    "ecb": "https://data.ecb.europa.eu/methodology/exchange-rates",
    "dr": "https://www.chinamoney.com.cn/chinese/index.html",
    "fdr": "https://www.chinamoney.org.cn/chinese/bkfrr/",
    "gc": "https://www.sse.com.cn/lawandrules/sselawsrules2025/bond/trading/currency/c/c_20250606_10781048.shtml",
    "cfets": "https://www.safe.gov.cn/safe/2022/1230/22197.html",
    "cnh": "https://www.hkex.com.hk/Global/Exchange/FAQ/Products/Derivatives/Foreign-Exchange?sc_lang=en",
    "eurocurve": "https://data.ecb.europa.eu/data/datasets/YC/YC.B.U2.EUR.4F.G_N_A.SV_C_YM.PY_2Y",
    "hkab": "https://www.hkab.org.hk/en/rates/hibor",
    "dxy": "https://www.ice.com/products/194/US-Dollar-Index-Futures",
}
TENORS = {
    "threeMonth": "3M",
    "sixMonth": "6M",
    "oneYear": "1Y",
    "twoYear": "2Y",
    "threeYear": "3Y",
    "fiveYear": "5Y",
    "sevenYear": "7Y",
    "tenYear": "10Y",
    "thirtyYear": "30Y",
}
TREASURY_TERMS = {
    "3 mo": "3M",
    "6 mo": "6M",
    "1 yr": "1Y",
    "2 yr": "2Y",
    "3 yr": "3Y",
    "5 yr": "5Y",
    "7 yr": "7Y",
    "10 yr": "10Y",
    "20 yr": "20Y",
    "30 yr": "30Y",
}
CN_DRIVER = [
    "央行公开市场利率、净投放和跨月资金需求",
    "财政净发行、银行保险配置和回购抵押融资",
    "通胀、增长数据与久期供需",
]
US_DRIVER = [
    "联储政策路径及隔夜资金成本",
    "通胀和就业数据相对市场预期的变化",
    "国债净发行、拍卖和期限溢价",
]
FX_DRIVER = [
    "两币种实际与名义利差、货币政策预期",
    "国际收支、贸易和资本流动",
    "套保成本、风险偏好与报价时段",
]
FX_SPECIFIC = {
    "JPY": "日本央行政策与套息融资回补",
    "KRW": "半导体出口、外资流量",
    "AUD": "中国原料需求和澳洲利率",
    "CAD": "油价和加美利差",
    "HKD": "联系汇率、银行体系总结余与港美息差",
    "CNY": "在岸中间价、银行结售汇与跨境收支",
    "GBP": "英国通胀和英美政策差",
    "CHF": "瑞士央行政策和避险需求",
    "INR": "进口原油成本和国际收支",
    "EUR": "欧央行与联储政策路径",
    "USD": "联储政策及美元资金需求",
}
FUND_DRIVER = [
    "货币政策利率、准备金与抵押品可用性",
    "跨月及税期资金需求、到期规模",
    "市场参与机构、担保安排与成交量",
]
CF_NAMES = {
    "美元": "USD",
    "欧元": "EUR",
    "日元": "JPY",
    "港元": "HKD",
    "英镑": "GBP",
    "澳大利亚元": "AUD",
    "新西兰元": "NZD",
    "新加坡元": "SGD",
    "瑞士法郎": "CHF",
    "加拿大元": "CAD",
    "澳门元": "MOP",
    "林吉特": "MYR",
    "俄罗斯卢布": "RUB",
    "南非兰特": "ZAR",
    "韩元": "KRW",
    "阿联酋迪拉姆": "AED",
    "沙特里亚尔": "SAR",
    "匈牙利福林": "HUF",
    "波兰兹罗提": "PLN",
    "丹麦克朗": "DKK",
    "瑞典克朗": "SEK",
    "挪威克朗": "NOK",
    "土耳其里拉": "TRY",
    "墨西哥比索": "MXN",
    "泰铢": "THB",
}


def encoded(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def official_requests(day):
    start = date(day.year - 1, 1, 1)
    year = day.year
    result = {}
    # The CCDC form disallows spans of 365 or more days.
    for y in (year - 1, year):
        for half, (month, last, lastday) in enumerate(((1, 6, 30), (7, 12, 31))):
            left, right = date(y, month, 1), min(day, date(y, last, lastday))
            if left > right:
                continue
            result[f"cn_{y}_{half}"] = (
                CN_API
                + "?"
                + urlencode(
                    dict(
                        startDate=left,
                        endDate=right,
                        gjqx="0.25,0.5,1,2,3,5,7,10,30",
                        locale="cn_ZH",
                    )
                ),
                "POST",
            )
            result[f"fdr_{y}_{half}"] = (
                FDR_API
                + "?"
                + urlencode(dict(lang="CN", startDate=left, endDate=right)),
                "GET",
            )
        for prefix, typ in (
            ("us", "daily_treasury_yield_curve"),
            ("tips", "daily_treasury_real_yield_curve"),
        ):
            result[f"{prefix}_{y}"] = (
                f"{TR_API}/{y}/all?type={typ}&field_tdr_date_value={y}&page&_format=csv",
                "GET",
            )
    for code, sec in [("sofr", "secured"), ("effr", "unsecured")]:
        result[code] = (
            f"{NY_API}/{sec}/{code}/search.json?startDate={start}&endDate={day}&type=rate",
            "GET",
        )
    result.update(
        {
            "eurocurve": (
                f"https://data-api.ecb.europa.eu/service/data/YC/B.U2.EUR.4F.G_N_A.SV_C_YM.PY_2Y+PY_10Y?startPeriod={start}&endPeriod={day}&format=csvdata",
                "GET",
            ),
            "sina": ("https://hq.sinajs.cn/list=fx_susdcnh,DINIW", "GET"),
            "ecb": (
                ECB_API + f"?startPeriod={start}&endPeriod={day}&format=csvdata",
                "GET",
            ),
            "hk": (HK_API + "?pagesize=600&sortby=end_of_date&sortorder=desc", "GET"),
            "hk_govbond": (
                HK_GOVBOND_API
                + "?segment=Benchmark&pagesize=600&sortby=end_of_date&sortorder=desc",
                "GET",
            ),
            "hk_efbn": (
                HK_EFBN_API + "?pagesize=600&sortby=end_of_date&sortorder=desc",
                "GET",
            ),
            "gc": (SSE_API, "GET"),
            "dr": (CF_API + "currency/prr-md.json", "GET"),
            "fx_book": (CF_API + "fx/rfx-sp-quot.json", "GET"),
            "cny_close": (CF_API + "fx/rfx-Dollar-close-rate.json", "GET"),
            "fix": (CF_API + f"fx/ccpr-notice{day}.json", "GET"),
        }
    )
    return result


_NO_RATE_LIMIT = HostRateLimiter(default_interval_s=0.0, host_intervals={})


def _parse_cfets_dt(value: str) -> datetime:
    """Parse CFETS showDateCN strings, normalizing unpadded morning hours like '2026-12-16 9:30'."""
    normalized = re.sub(r"([\sT])(\d):", r"\g<1>0\2:", str(value).strip())
    stamp = datetime.fromisoformat(normalized)
    if stamp.tzinfo is not None:
        raise ValueError("中国货币网当地时间不应含额外时区")
    return stamp.replace(tzinfo=BJ)


def download(entry):
    key, (url, method) = entry
    ref = {
        "cn": "https://yield.chinabond.com.cn/cbweb-mn/pgxh/showHistory",
        "gc": "https://www.sse.com.cn/",
        "sina": "https://finance.sina.com.cn/",
        "fdr": "https://www.chinamoney.com.cn/chinese/bkfrr/",
    }.get(key.split("_")[0], url)
    headers = {
        "User-Agent": "Mozilla/5.0 (Investment Research)",
        "Referer": ref,
        "Accept": (
            "application/vnd.sdmx.data+csv;version=1.0.0"
            if key in ("ecb", "eurocurve")
            else "*/*"
        ),
    }
    try:
        raw = transport_fetch_bytes(
            url,
            headers=headers,
            data=b"" if method == "POST" else None,
            timeout=18,
            retries=1,
            backoff_base=0.3,
            rate_limiter=_NO_RATE_LIMIT,
            opener=urlopen,
        )
        return (
            key,
            {
                "url": url,
                "method": method,
                "received_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
                "sha256": sha(raw),
            },
            raw,
        )
    except OSError as exc:
        return (
            key,
            {
                "url": url,
                "method": method,
                "received_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
                "issue": type(exc).__name__,
            },
            None,
        )


def num(value):
    if value in (None, "", "---", "--", "N/A"):
        return None
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("非有限数据")
    return n


def hist_add(book, key, day, value):
    day = date.fromisoformat(day).isoformat()
    val = num(value)
    if val is None:
        return
    target = book.setdefault(key, {})
    if day in target and target[day] != val:
        raise ValueError(f"{key} 同日历史记录有分歧")
    target[day] = val


def is_available(day, received, zone, cutoff):
    return datetime.combine(date.fromisoformat(day), cutoff, zone) <= received


def is_chinabond_history_url(url):
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return not parts.fragment and parts._replace(query="", fragment="").geturl() == CN_API


def read_sources(manifest, payloads, *, include_dates=False, curve_receipts=None, observation_receipts=None):
    book, details, links = {}, {}, {}
    hk_efbn_fallback = []
    for source, ref in manifest["sources"].items():
        if "issue" in ref:
            continue
        raw = payloads[source]
        received = datetime.fromisoformat(ref["received_at"])
        kind = source.split("_")[0]

        def add(key, day, value, zone=BJ, cutoff=time.min, *, derived_from=()):
            if num(value) is not None and is_available(day, received, zone, cutoff):
                hist_add(book, key, day, value)
                links.setdefault(key, {})[day] = (ref["url"], ref["received_at"])
                if curve_receipts is not None and kind in ("cn", "us", "tips"):
                    curve_receipts.setdefault(key, {})[day] = {
                        "url": ref["url"], "received_at": ref["received_at"], "response_sha256": ref["sha256"],
                    }
                if observation_receipts is not None:
                    status = "distributor" if kind == "sina" else "derived" if derived_from else "official_source"
                    observation_receipts.setdefault(key, {})[day] = {
                        "source_class": status, "url": ref["url"], "received_at": ref["received_at"],
                        "response_sha256": ref["sha256"], "observation_date": day,
                        "input_series": list(derived_from),
                    }

        obj = (
            None
            if kind in ("us", "tips", "ecb", "sina", "eurocurve", "fedddp", "h15")
            else json.loads(raw)
        )
        if kind == "eurocurve":
            for rec in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
                if (
                    rec["INSTRUMENT_FM"] != "G_N_A"
                    or rec["PROVIDER_FM_ID"] != "SV_C_YM"
                    or rec["DATA_TYPE_FM"] not in ("PY_2Y", "PY_10Y")
                ):
                    raise ValueError("欧元区评级、估算方法或曲线口径错误")
                if rec["OBS_STATUS"] == "A":
                    add(
                        "eu_" + rec["DATA_TYPE_FM"][3:],
                        rec["TIME_PERIOD"],
                        rec["OBS_VALUE"],
                        EU,
                        time(12),
                    )
        elif kind == "hkab":
            d = datetime.fromisoformat(obj["observed_at"])
            if (
                obj["unit"] != "%"
                or obj["source_url"] != METHODS["hkab"]
                or d > received
            ):
                raise ValueError("银行公会定盘日期或单位错误")
            for k in ("overnight", "one_month"):
                add("hkab_" + k, d.date().isoformat(), obj["observations"][k])
                details["hkab_" + k] = {
                    "source_timestamp": obj["observed_at"],
                    "quote_time": obj["observed_at"],
                }
        elif kind == "sina":
            for symbol, fields in re.findall(
                r'var hq_str_([\w]+)="([^"]+)";', raw.decode("gb18030")
            ):
                parts = fields.split(",")
                if symbol not in ("fx_susdcnh", "DINIW") or not parts[-1]:
                    continue
                when = datetime.fromisoformat(parts[-1] + "T" + parts[0]).replace(
                    tzinfo=BJ
                )
                if when > received + timedelta(seconds=5):
                    raise ValueError("分发商盘中时刻超前")
                name = "live_cnh" if symbol == "fx_susdcnh" else "live_dxy"
                add(name, parts[-1], parts[8])
                details[name] = {
                    "source_timestamp": when.isoformat(),
                    "quote_time": when.isoformat(),
                }
        elif kind == "cn":
            if not is_chinabond_history_url(ref["url"]):
                raise ValueError("中债日终国债曲线的查值地址不符")
            for row in obj:
                if row["qxmc"] != "中债国债收益率曲线":
                    raise ValueError("中债曲线身份错误")
                for column, term in TENORS.items():
                    add("cn_" + term, row["workTime"], row[column], BJ, CN_CURVE_RELEASE)
        elif kind in ("us", "tips"):
            fields = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
            for row in fields:
                day = datetime.strptime(row["Date"], "%m/%d/%Y").date().isoformat()
                for col, val in row.items():
                    term = TREASURY_TERMS.get(col.lower())
                    if term:
                        add(kind + "_" + term, day, val, NY, time(15, 30))
        elif kind == "fedddp":
            # This dated download corroborates the H.15 table below.
            continue
        elif kind == "h15":
            release_date = ref["release_date"]
            if not is_available(release_date, received, NY, time(16, 15)):
                raise ValueError("美联储 H.15 刊期晚于收件")
            primary = fed_h15.release_rows(raw, release_date)
            check = manifest["sources"]["fedddp"]
            days = check["comparison_dates"]
            scope = manifest["settlement_only"]
            if days != [scope["base_date"], scope["target_date"]]:
                raise ValueError("美联储 H.15 交叉核对日期与结算范围不符")
            requested = {(key, day) for key in scope["instruments"] for day in days}
            if not requested <= {(key, day) for key, day, _ in primary}:
                raise ValueError("美联储 H.15 原表缺结算所需期限或日期")
            if not is_available(
                days[-1], datetime.fromisoformat(check["received_at"]), NY, time(15, 30)
            ):
                raise ValueError("美联储 H.15 名义收益率交叉核对早于目标观察")
            fed_h15.verify_nominal_download(primary, payloads["fedddp"], days)
            for key, day, value in primary:
                add(key, day, value, NY, time(15, 30))
        elif kind == "fdr":
            if obj["head"]["rep_code"] != "200":
                raise ValueError("回购定盘接口异常")
            for row in obj["records"]:
                day = row["lfiProducDate"]
                if row["frValueMap"]["date"] != day:
                    raise ValueError("定盘记录日期不符")
                for k in ("FR001", "FR007", "FR014", "FDR001", "FDR007", "FDR014"):
                    add(k, day, row["frValueMap"].get(k), BJ, time(11, 30))
        elif kind in ("effr", "sofr"):
            for row in obj["refRates"]:
                if row["type"].lower() != kind:
                    raise ValueError("纽约联储资金指标不符")
                day = row["effectiveDate"]
                # Publication takes place on a subsequent NY business day, at 8 or 9 a.m.
                next_weekday = date.fromisoformat(day) + timedelta(days=1)
                while next_weekday.weekday() >= 5:
                    next_weekday += timedelta(days=1)
                if (
                    datetime.combine(next_weekday, time(8 if kind == "sofr" else 9), NY)
                    > received
                ):
                    continue
                add(kind, day, row["percentRate"])
        elif source == "hk_govbond":
            if not obj["header"]["success"]:
                raise ValueError("金管局政府债券接口异常")
            for row in obj["result"]["records"]:
                day = row["end_of_date"]
                val = row.get("closing_ref_rate_10y")
                if num(val) is None:
                    val = row.get("ind_pricing_10y")
                add("hk_10Y", day, val, BJ, time(18))
        elif source == "hk_efbn":
            if not obj["header"]["success"]:
                raise ValueError("金管局外汇基金债券接口异常")
            for row in obj["result"]["records"]:
                day = row["end_of_date"]
                val = row.get("efn_10y")
                if num(val) is not None and is_available(day, received, BJ, time(18)):
                    hk_efbn_fallback.append((day, val, ref))
        elif kind == "hk":
            if not obj["header"]["success"]:
                raise ValueError("金管局接口异常")
            for row in obj["result"]["records"]:
                day = row["end_of_date"]
                for field in (
                    "hibor_overnight",
                    "hibor_fixing_1m",
                    "closing_balance",
                    "disc_win_base_rate",
                ):
                    add(field, day, row.get(field), BJ, time(18))
        elif kind == "gc":
            if obj["code"] != "204001":
                raise ValueError("回购证券代码错误")
            for stamp, _, _, _, close, vol in obj["kline"]:
                day = datetime.strptime(str(stamp), "%Y%m%d").date().isoformat()
                if vol > 0:
                    add("gc", day, close, BJ, time(15, 30))
        elif kind == "ecb":
            eur = {}
            for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
                if (
                    row["FREQ"],
                    row["CURRENCY_DENOM"],
                    row["EXR_TYPE"],
                    row["EXR_SUFFIX"],
                ) != ("D", "EUR", "SP00", "A"):
                    raise ValueError("欧央行汇率报价口径错误")
                if row.get("UNIT") != row["CURRENCY"] or row.get("UNIT_MULT") != "0":
                    raise ValueError("欧央行汇率单位或倍率错误")
                if row["OBS_STATUS"] != "A":
                    continue
                day = row["TIME_PERIOD"]
                ccy = row["CURRENCY"]
                val = num(row["OBS_VALUE"])
                if val is None or val <= 0:
                    continue
                hist_add(eur, ccy, day, val)
            for d, usd in eur.get("USD", {}).items():
                add("fx_EURUSD", d, usd, EU, time(16))
                for ccy, values in eur.items():
                    if ccy == "USD" or d not in values:
                        continue
                    invert = ccy == "GBP" or ccy == "AUD"
                    symbol = ccy + "USD" if invert else "USD" + ccy
                    val = usd / values[d] if invert else values[d] / usd
                    add("fx_" + symbol, d, val, EU, time(16), derived_from=("ECB:EURUSD", "ECB:EUR" + ccy))
        elif kind in ("dr", "fix", "fx", "cny"):
            if obj["head"]["rep_code"] != "200":
                raise ValueError("中国货币网回包状态异常")
            stamped = datetime.fromtimestamp(obj["head"]["ts"] / 1000, BJ)
            if stamped > received + timedelta(seconds=5):
                raise ValueError("源端时刻在接收之后")

            def dated(key, day, value, cutoff=time.min, **extra):
                if num(value) is not None and is_available(day, received, BJ, cutoff):
                    legs = ("bid", "ask") if "bid" in extra and "ask" in extra else ()
                    add(key, day, value, BJ, cutoff, derived_from=legs)
                    details[key] = {"source_timestamp": stamped.isoformat(), **extra}

            if kind == "dr":
                when = _parse_cfets_dt(obj["data"]["showDateCN"])
                if when > received:
                    raise ValueError("资金行情在接收后")
                for row in obj["records"]:
                    day = when.date().isoformat()
                    if row["date"] != when.strftime("%y-%m-%d"):
                        raise ValueError("回购当日日期不符")
                    dated(
                        row["productCode"],
                        day,
                        row["weightedRate"],
                        quote_time=when.isoformat(),
                        last_trade=num(row["latestRate"]),
                    )
            elif kind == "fix":
                notice = obj["data"]["vo"]
                day = (
                    datetime.strptime(notice["showDateForCn"], "%Y年%m月%d日")
                    .date()
                    .isoformat()
                )
                for phrase in re.split(r"[，。]", notice["price"]):
                    if not phrase.strip():
                        continue
                    first = re.fullmatch(r"(100|1)(.+)对人民币([\d.]+)元", phrase)
                    other = re.fullmatch(r"人民币1元对([\d.]+)(.+)", phrase)
                    if first:
                        lot, label, rate = first.groups()
                        pair = CF_NAMES[label] + "CNY"
                        dated(
                            "fix_" + pair,
                            day,
                            float(rate) / int(lot),
                            cutoff=time(9, 15),
                            lot=int(lot),
                            raw_rate=float(rate),
                        )
                    elif other:
                        rate, label = other.groups()
                        dated(
                            "fix_CNY" + CF_NAMES[label],
                            day,
                            rate,
                            cutoff=time(9, 15),
                            lot=1,
                            raw_rate=float(rate),
                        )
                    else:
                        raise ValueError("无法识别中间价报价方向")
            elif kind == "cny":
                dated(
                    "onshore_close",
                    obj["data"]["lastDate"],
                    obj["data"]["closeSpotPrice"],
                    cutoff=time(16, 30),
                )
            else:
                when = _parse_cfets_dt(obj["data"]["showDateCN"])
                if when > received + timedelta(seconds=5):
                    raise ValueError("外汇行情时刻超前")
                for row in obj["records"]:
                    pair = row["ccyPair"]
                    bid = num(row["bidPrc"])
                    ask = num(row["askPrc"])
                    if ask is None or bid is None:
                        continue
                    if bid <= 0 or ask < bid:
                        raise ValueError("买卖报价异常")
                    lot = 100 if pair.startswith("100") else 1
                    pair = pair.removeprefix("100").replace("/", "")
                    dated(
                        "spot_" + pair,
                        when.date().isoformat(),
                        (bid + ask) / (2 * lot),
                        quote_time=when.isoformat(),
                        bid=bid / lot,
                        ask=ask / lot,
                        lot=lot,
                    )
    for day, val, efbn_ref in hk_efbn_fallback:
        day_iso = date.fromisoformat(day).isoformat()
        if day_iso in book.get("hk_10Y", {}):
            continue
        hist_add(book, "hk_10Y", day_iso, val)
        links.setdefault("hk_10Y", {})[day_iso] = (efbn_ref["url"], efbn_ref["received_at"])
        if observation_receipts is not None:
            observation_receipts.setdefault("hk_10Y", {})[day_iso] = {
                "source_class": "official_source",
                "url": efbn_ref["url"],
                "received_at": efbn_ref["received_at"],
                "response_sha256": efbn_ref["sha256"],
                "observation_date": day_iso,
                "input_series": [],
            }
    return (
        book,
        details,
        (links if include_dates else {k: v[max(v)][0] for k, v in links.items() if v}),
    )


def delta(a, b, mode):
    if mode == "fx":
        return 1e4 * math.log(b / a)
    if mode == "yield":
        return (b - a) * 100
    return b - a


def backtest(points, mode):
    """Compare an untuned 5-observation drift to unchanged level on identical origins."""
    values = [v for _, v in points]
    results = []
    for horizon in (1, 5):
        errors = []
        for i in range(5, len(values) - horizon, horizon):
            # This target is the h-th next available observation of this exact series.
            # Long gaps in either the feature window or test label are excluded.
            stamps = [date.fromisoformat(d) for d, _ in points[i - 5 : i + horizon + 1]]
            if max((b - a).days for a, b in zip(stamps, stamps[1:])) > 10:
                continue
            prediction = delta(values[i - 5], values[i], mode) * horizon / 5
            outcome = delta(values[i], values[i + horizon], mode)
            errors.append((prediction - outcome, -outcome))
        if len(errors) < 30:
            continue

        def mse(side, rows):
            return sum(r[side] ** 2 for r in rows) / len(rows)

        def skill(rows):
            baseline = mse(1, rows)
            return (
                round((1 - mse(0, rows) / baseline) * 100, 3) if baseline > 0 else None
            )

        midpoint = len(errors) // 2
        results.append(
            {
                "horizon": horizon,
                "n": len(errors),
                "model_mae": round(sum(abs(x) for x, _ in errors) / len(errors), 5),
                "baseline_mae": round(sum(abs(y) for _, y in errors) / len(errors), 5),
                "model_rmse": round(math.sqrt(mse(0, errors)), 5),
                "baseline_rmse": round(math.sqrt(mse(1, errors)), 5),
                "skill_pct": skill(errors),
                "halves_skill_pct": [
                    skill(errors[:midpoint]),
                    skill(errors[midpoint:]),
                ],
                "unit": "对数变动基点" if mode == "fx" else "基点",
                "method": "过去五次同口径观察的平均变化外推",
                "baseline": "水平不变",
            }
        )
    return results


def term_name(term):
    return term[:-1] + ("个月" if term.endswith("M") else "年")


def fx_unit(pair):
    return pair[3:] + "/" + pair[:3]


def definitions():
    data = {}

    def row(key, name, group, unit, source, formula, clock, factors, mode=None):
        data[key] = dict(
            id=key,
            name=name,
            group=group,
            unit=unit,
            method_url=METHODS[source],
            drivers=factors,
            method=formula,
            availability=clock,
            mode=mode,
        )

    for field, term in [("overnight", "隔夜"), ("one_month", "一个月")]:
        row(
            "hkab_" + field,
            "香港银行公会" + term + "港元定盘",
            "港元流动性",
            "%",
            "hkab",
            "逐项核对公会11:15港元利息结算基准。收市统计和银行柜台存款报价另有口径。",
            "按香港时间记录公会当日11:15参考值。",
            FUND_DRIVER + ["联系汇率制度和港元总结余"],
        )
    for term in ("2Y", "10Y"):
        row(
            "eu_" + term,
            "欧元区AAA级政府债" + term_name(term) + "面值收益率",
            "欧元区利率",
            "%",
            "eurocurve",
            "欧央行按欧元区最高评级政府债样本拟合的面值收益率曲线。",
            "按欧洲工作日和当地中午更新批次记录。",
            [
                "欧央行政策路径、通胀和政府债发行",
                "欧元区核心国债供需、流动性和评级结构",
            ],
            "yield",
        )
    for term in TENORS.values():
        row(
            "cn_" + term,
            "中国" + term_name(term) + "国债到期收益率",
            "中国国债",
            "%",
            "cgb",
            "财政部－中国国债收益率曲线按标准期限插值；本接口精度为0.01个百分点。",
            "中国本地工作日估值，由源端取得。采集使用17:00后同日曲线。",
            CN_DRIVER,
            "yield",
        )
    for term in TREASURY_TERMS.values():
        row(
            "us_" + term,
            "美国" + term_name(term) + "名义国债收益率",
            "美国国债",
            "%",
            "treasury",
            "美国财政部标准期限国债面值收益率，取二级市场指示性买盘拟合。",
            "纽约交易日约15:30取样，官网刊出后实取。",
            US_DRIVER,
            "yield",
        )
    for term in ("5Y", "7Y", "10Y", "20Y", "30Y"):
        row(
            "tips_" + term,
            "美国" + term_name(term) + "通胀保值国债实际收益率",
            "美国实际利率",
            "%",
            "treasury",
            "美国财政部实际面值收益率曲线。同期限名义与实际收益率之差还包含流动性和通胀风险溢价。",
            "纽约交易日约15:30取样，官网刊出后实取。",
            US_DRIVER,
            "yield",
        )
    for key, base, name in [
        ("us_slope", "treasury", "美国10年减2年利差"),
        ("cn_slope", "cgb", "中国10年减2年利差"),
        ("breakeven", "treasury", "美国10年名义减实际利差"),
        ("cn_us_10y", "cgb", "中美10年国债利差（中减美）"),
    ]:
        row(
            key,
            name,
            "利差",
            "基点",
            base,
            (
                "在两条曲线都有数据的同一个观察日做差，百分数差值乘100；名义减实际是近似盈亏平衡通胀指标。"
                if key == "breakeven"
                else "按同一观察日匹配两条曲线后取差，百分数差值乘100。"
            ),
            "各市场收盘时刻分别保留；跨时区曲线隔数小时。",
            (
                CN_DRIVER + US_DRIVER
                if key == "cn_us_10y"
                else US_DRIVER if base == "treasury" else CN_DRIVER
            ),
        )
    for k, name, rule in [
        ("sofr", "纽约联储担保隔夜融资利率", "以美国国债作抵押的隔夜回购市场"),
        ("effr", "纽约联储有效联邦基金利率", "银行间无担保隔夜美元资金"),
    ]:
        row(
            k,
            name,
            "美元资金",
            "%",
            "funding",
            rule + "的成交量加权中位数。",
            "列示生效日，SOFR约在下一营业日08:00、EFFR约09:00纽约时间公布，可能在当日修订。",
            FUND_DRIVER,
            "yield",
        )
    for field, name, unit in [
        ("hibor_overnight", "港元隔夜同业拆息", "%"),
        ("hibor_fixing_1m", "香港银行公会一个月拆息", "%"),
        ("closing_balance", "香港银行体系收市总结余", "百万港元"),
        ("disc_win_base_rate", "香港贴现窗基本利率", "%"),
    ]:
        row(
            field,
            name,
            "港元流动性",
            unit,
            "hkma",
            "金管局每日银行同业流动性统计。收市总结余与未来工作日的预测余额分别报告。",
            "使用金管局接口已经返回的最近观察日。一个月定盘与收市总结余的实际发布时间不同。",
            [
                "联系汇率兑换保证、金管局操作",
                "银行体系总结余及政府票据发行",
                "港美利差、融资需求及月末季节性",
            ],
            "yield" if field.startswith("hibor") else None,
        )
    row(
        "hk_10Y",
        "香港10年期政府债券基准收益率",
        "港元利率",
        "%",
        "hk_govbond",
        "香港金管局机构债券发行计划每日10年期基准收市参考收益率，缺数时回退至外汇基金债券10年期收益率。",
        "香港交易日收市后由金管局统计月报公开接口公布。",
        [
            "联系汇率制度下美债长端收益率传导",
            "香港银行体系总结余与港元流动性",
            "香港特区政府债券发行与久期供需",
        ],
        "yield",
    )
    row(
        "gc",
        "上交所隔夜国债逆回购收盘利率 GC001",
        "人民币资金",
        "%",
        "gc",
        "按204001官方日线收盘年利率。个人现金毛收益＝成交本金×成交年利率÷100×实际占款日数÷365，净收益另减佣金。",
        "上交所交易日15:30回购交易结束后核日线。",
        FUND_DRIVER,
        "yield",
    )
    for term in ("001", "007", "014", "021", "1M", "2M", "3M", "6M"):
        row(
            "DR" + term,
            "银行间 DR" + term + " 成交加权利率",
            "人民币资金",
            "%",
            "dr",
            "存款类机构、利率债担保的银行间回购实际成交加权率，另存最后一笔成交。",
            "中国货币网按页面更新时间与报价原日记录。",
            FUND_DRIVER,
        )
    for p, label in [("FR", "全市场"), ("FDR", "存款类机构")]:
        for term in ("001", "007", "014"):
            row(
                p + term,
                label + "上午回购定盘 " + p + term,
                "人民币资金",
                "%",
                "fdr",
                "对上午窗口样本按基准方法计算定盘，和全天成交量加权率分别核对。",
                "中国工作日09:00–11:30取样，11:30起公布。",
                FUND_DRIVER,
                "yield",
            )
    for pair in (
        "EURUSD",
        "GBPUSD",
        "USDJPY",
        "USDCNY",
        "USDHKD",
        "USDKRW",
        "USDCHF",
        "USDCAD",
        "AUDUSD",
        "USDINR",
    ):
        specific = (
            "USD"
            if pair == "USDCNY"
            else (pair[3:] if pair.startswith("USD") else pair[:3])
        )
        if pair == "USDCNY":
            specific = "CNY"
        row(
            "fx_" + pair,
            pair + " 欧央行参考交叉汇率",
            "外汇参考",
            fx_unit(pair),
            "ecb",
            "每单位前项货币的后项货币金额。使用欧央行同日欧元基准报价相除；EURUSD直接取数。",
            "欧洲工作日通常约14:10–14:15确定，约16:00中欧当地时间发布。",
            FX_DRIVER + [FX_SPECIFIC[specific]],
            "fx",
        )
    for i, ccy in enumerate(CF_NAMES.values()):
        pair = ccy + "CNY" if i < 10 else "CNY" + ccy
        drivers = FX_DRIVER + [FX_SPECIFIC.get(ccy, "本地利率、货物贸易和外汇干预")]
        row(
            "fix_" + pair,
            pair + " 人民币中间价",
            "人民币中间价",
            fx_unit(pair),
            "cfets",
            "以每单位前项币种换算后项，100日元原报价按100除。中间价用于定价参考。",
            "中国交易日09:15公布，另记中间价公告的源端更新时间。",
            drivers,
        )
        row(
            "spot_" + pair,
            pair + " 银行间双边报价中点",
            "银行间即期",
            fx_unit(pair),
            "cfets",
            "外汇交易中心展示的买价和卖价取平均。原买卖两侧均须存在，再统一到一单位前项币种。",
            "保留外汇交易中心页面行情时间，之后市场仍会变动。",
            drivers,
        )
    row(
        "onshore_close",
        "美元兑在岸人民币16:30收盘",
        "在岸外汇",
        "CNY/USD",
        "cfets",
        "采用外汇交易中心公布的16:30即期收盘；延长交易至次日03:00的夜盘另行区分。",
        "中国外汇交易中心北京时间16:30交易日收盘，另记源端更新时间。",
        FX_DRIVER + ["货币中间价引导和结售汇需求"],
    )
    row(
        "live_cnh",
        "美元兑离岸人民币盘中报价",
        "离岸外汇",
        "CNH/USD",
        "cnh",
        "新浪行情终端的离岸市场报价。境内中间价、香港TMA定盘、客户结售汇各有自己的口径。",
        "取分发商报价的北京时间，未取得独立同刻盘口。",
        FX_DRIVER + ["离岸人民币资金池和在岸离岸价差"],
    )
    row(
        "live_dxy",
        "美元指数盘中报价",
        "美元指数",
        "点",
        "dxy",
        "新浪行情终端汇集的美元指数报价，独立于美联储宽贸易权重美元指数。",
        "取分发商报价的北京时间，交易所结算需另核。",
        ["欧元等篮子货币的汇率和美外利差", "美元融资压力及避险需求"],
    )
    return data


def add_spreads(series):
    refs = {
        "cn_slope": ("cn_10Y", "cn_2Y"),
        "us_slope": ("us_10Y", "us_2Y"),
        "breakeven": ("us_10Y", "tips_10Y"),
        "cn_us_10y": ("cn_10Y", "us_10Y"),
    }
    for key, (left, right) in refs.items():
        a, b = series.get(left, {}), series.get(right, {})
        series[key] = {d: round((a[d] - b[d]) * 100, 7) for d in a.keys() & b.keys()}
    return refs


def prospective(base, stamp, key):
    """A candidate is eligible only before the observation event on a possible next weekday.
    Settlement must later show that this exact date really was the next published observation.
    """
    day = date.fromisoformat(base) + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    if key.startswith("cn_") or key == "gc" or key.startswith(("FDR", "FR")):
        # Be registered before the morning trading session begins.
        zone, event = BJ, time(9)
    elif key.startswith(("us_", "tips_")):
        zone, event = NY, time(8)
    elif key.startswith("eu_"):
        zone, event = EU, time(9)
    elif key.startswith("fx_"):
        zone, event = EU, time(14)
    else:
        return None
    return day.isoformat() if stamp < datetime.combine(day, event, zone) else None


def registration_window(key, forecast):
    """Classify the whole target trading session independently of the later calculation of the fixing."""
    day = date.fromisoformat(forecast["target_date"])
    at = datetime.fromisoformat(forecast["registered_at"])
    if key.startswith(("cn_", "FR", "FDR")) or key == "gc":
        start = datetime.combine(day, time(9), BJ)
        method = "以北京目标交易日09:00作为境内现券和资金市场的保守起点。"
    elif key.startswith(("us_", "tips_")):
        # Classify conservatively before evening cash trading, also during New York DST.
        start = datetime.combine(day - timedelta(days=1), time(17), NY)
        method = (
            "美国现券有隔夜交易，以纽约前一日17:00作为保守界线，覆盖亚洲至纽约交易。"
        )
    elif key.startswith("fx_"):
        if day.weekday() == 0:
            start = datetime.combine(day, time(5), ZoneInfo("Australia/Sydney"))
            method = "周一按悉尼05:00全球周初开市界线，同日稍后的ECB定盘独立记录。"
        else:
            # Weekday OTC trading is continuous between two ECB fixings.
            start = datetime.combine(
                date.fromisoformat(forecast["base_date"]), time(14), EU
            )
            method = (
                "工作日外汇连续交易，保守地从上一次欧洲定盘前14:00起计算完整变动窗口。"
            )
    elif key.startswith("eu_"):
        start = datetime.combine(day, time.min, ZoneInfo("Australia/Sydney"))
        method = "欧元现券跨时区交易，保守以目标日悉尼零点划分，欧洲中午才公布曲线。"
    else:
        raise ValueError("该序列缺少可核目标交易窗")
    whole = at < start
    return {
        "kind": "full_session" if whole else "nowcast",
        "label": "完整交易日前瞻" if whole else "当日临近读数",
        "window_start": start.isoformat(),
        "method": method,
    }


def bond_shock(yield_pct, years):
    # Hypothetical par bond paying annual coupons at the initial yield.
    y = yield_pct / 100

    def reprice(shift):
        return (
            sum(100 * y / ((1 + y + shift) ** k) for k in range(1, years + 1))
            + 100 / (1 + y + shift) ** years
        )

    return {
        "coupon_assumption_pct": yield_pct,
        "years": years,
        "price_if_up_25bp": round(reprice(0.0025), 4),
        "price_if_down_25bp": round(reprice(-0.0025), 4),
        "par": 100,
    }


CURVE_TESTS = {
    "cn_2Y": ("cn_10Y", "cn_2Y", False),
    "cn_10Y": ("cn_10Y", "cn_2Y", False),
    "cn_30Y": ("cn_10Y", "cn_2Y", False),
    "us_2Y": ("us_10Y", "us_2Y", False),
    "us_10Y": ("us_10Y", "us_2Y", False),
    "us_30Y": ("us_10Y", "us_2Y", False),
    "eu_2Y": ("eu_10Y", "eu_2Y", False),
    "eu_10Y": ("eu_10Y", "eu_2Y", False),
    "FDR007": ("FDR007", "FDR001", False),
    "fx_EURUSD": ("us_2Y", "eu_2Y", True),
    "fx_USDCNY": ("us_2Y", "cn_2Y", True),
}


def factor_trial(points, mode, a, b, lagged):
    """Expanding linear forecast with only past, matured next-observation changes."""
    common = sorted(a.keys() & b.keys())
    n = sx = sy = sxx = sxy = 0
    pending = None
    errors = []
    for i, (origin, now) in enumerate(points[:-1]):
        next_day, next_value = points[i + 1]
        if pending:
            x, y = pending
            n += 1
            sx += x
            sy += y
            sxx += x * x
            sxy += x * y
            pending = None
        idx = bisect_left(common, origin)
        if lagged:
            idx -= 1
        if idx < 0 or idx >= len(common) or (not lagged and common[idx] != origin):
            continue
        observed = common[idx]
        if (date.fromisoformat(origin) - date.fromisoformat(observed)).days > 6 or (
            date.fromisoformat(next_day) - date.fromisoformat(origin)
        ).days > 10:
            continue
        x = a[observed] - b[observed]
        y = delta(now, next_value, mode)
        variance = sxx - sx * sx / n if n else 0
        if n >= 60 and variance > 1e-10:
            beta = (sxy - sx * sy / n) / variance
            estimate = sy / n + beta * (x - sx / n)
            errors.append((estimate - y, -y))
        pending = (x, y)
    if len(errors) < 30:
        return None

    def metrics(samples):
        ma = sum(a * a for a, b in samples) / len(samples)
        mb = sum(b * b for a, b in samples) / len(samples)
        return (
            round((1 - ma / mb) * 100, 3) if mb > 0 else None,
            round(math.sqrt(ma), 5),
            round(math.sqrt(mb), 5),
        )

    skill, model, baseline = metrics(errors)
    return {
        "horizon": 1,
        "n": len(errors),
        "model_rmse": model,
        "baseline_rmse": baseline,
        "skill_pct": skill,
        "model_mae": round(sum(abs(a) for a, _ in errors) / len(errors), 5),
        "baseline_mae": round(sum(abs(b) for _, b in errors) / len(errors), 5),
        "halves_skill_pct": [
            metrics(g)[0]
            for g in (errors[: len(errors) // 2], errors[len(errors) // 2 :])
        ],
        "unit": "对数变动基点" if mode == "fx" else "基点",
        "method": "只用已到期观察拟合利差与下一次变化的一元回归",
        "baseline": "水平不变",
    }


def assemble(manifest, payloads):
    book, extra, links = read_sources(manifest, payloads)
    spreads = add_spreads(book)
    if manifest.get("version") != 1:
        raise ValueError("利率汇率快照版本不符")
    captured = datetime.fromisoformat(manifest["captured_at"])
    refs = {ref["url"]: ref for ref in manifest["sources"].values()}
    if captured.tzinfo is None or any(
        datetime.fromisoformat(ref["received_at"]) > captured for ref in refs.values()
    ):
        raise ValueError("来源回包时钟超出本次快照")
    universe = definitions()
    rows = []
    for key, definition in universe.items():
        data = sorted(book.get(key, {}).items())
        mode = definition["mode"]
        row = {
            **definition,
            "source_url": links.get(key, definition["method_url"]),
            "n_observations": len(data),
            "forecast": None,
            "tests": [],
            "value": None,
            "observed_on": None,
            "captured_at": manifest["captured_at"],
            "quality": "待核",
            "assessment": "该口径本次未返回有效观测，留待复查。",
        }
        if not data:
            rows.append(row)
            continue
        day, value = data[-1]
        row.update(observed_on=day, value=round(value, 8), **extra.get(key, {}))
        row["quality"] = (
            "分发商盘中"
            if key.startswith("live_")
            else (
                "官方盘中买卖盘"
                if key.startswith("spot_")
                else (
                    "官源同日复算"
                    if key in spreads or key.startswith("fx_") and key != "fx_EURUSD"
                    else "官源公布值"
                )
            )
        )
        row["assessment"] = f"{day} 最近观测 {value:.6g} {row['unit']}。"
        if key in spreads:
            a, b = spreads[key]
            row["source_urls"] = [links[a], links[b]]
            row["source_url"] = links[a]
            row[
                "assessment"
            ] += f"同日两边分别为 {book[a][day]:.4g}% 和 {book[b][day]:.4g}%。"
        if len(data) > 1:
            previous, old = data[-2]
            row["previous_on"] = previous
            row["previous_value"] = round(old, 8)
            if mode:
                change = delta(old, value, mode)
                row[
                    "assessment"
                ] += f"相对上次观察{'上升' if change>0 else '下降' if change<0 else '持平'}" + (
                    f"{abs(change):.2f}"
                    + ("个基点。" if mode == "yield" else "个对数基点。")
                    if change
                    else "。"
                )
        if key == "gc":
            row[
                "assessment"
            ] += f"按10万元实际占款1天、未扣佣金示例，毛利息约 {100000*value/100/365:.2f}元。"
        if "last_trade" in row and row["last_trade"] is not None:
            row[
                "assessment"
            ] += f"最后成交 {row['last_trade']:.4f}%，表中采用成交加权率。"
        if "bid" in row:
            row["assessment"] += f"买入／卖出报 {row['bid']:.6g}／{row['ask']:.6g}。"
        if key in ("cn_2Y", "cn_10Y", "cn_30Y", "us_2Y", "us_10Y", "us_30Y"):
            years = int(key.split("_")[1][:-1])
            scenario = bond_shock(value, years)
            row["scenario"] = scenario
            row[
                "assessment"
            ] += f"假设面值100、按当前收益率每年付息一次，其收益率上行25个基点后的理论价格约{scenario['price_if_up_25bp']:.2f}。实际债券另需票息、期限、应计利息及流动性。"
        if mode:
            row["tests"] = backtest(data, mode)
            if key in CURVE_TESTS:
                left, right, prev = CURVE_TESTS[key]
                trial = factor_trial(
                    data, mode, book.get(left, {}), book.get(right, {}), prev
                )
                if trial:
                    defs = universe
                    trial[
                        "method"
                    ] += f"（{defs[left]['name']} 减 {defs[right]['name']}，{'严格使用前一共同观察日' if prev else '同一地区收盘数据'}）"
                    row["tests"].append(trial)
            target = prospective(day, captured, key)
            if (
                target
                and row["tests"]
                and (date.fromisoformat(day) - date.fromisoformat(data[-6][0])).days
                < 16
            ):
                unit = "基点" if mode == "yield" else "对数变动基点"
                row["forecast"] = {
                    "target": "下一次同口径观察的变化",
                    "target_date": target,
                    "target_rule": "仅当指定日期是下一次实际公布的观察日才可结算；若为节假日或缺观察单列。",
                    "base_date": day,
                    "base_value": value,
                    "registered_at": manifest["captured_at"],
                    "model_change": round(delta(data[-6][1], value, mode) / 5, 7),
                    "baseline_change": 0.0,
                    "unit": unit,
                    "method": "过去五次观察的平均变化",
                    "baseline": "水平不变",
                }
        rows.append(row)
    lookup = {row["id"]: row for row in rows}
    for row in rows:
        key = row["id"]
        sources = [
            refs[u] for u in row.get("source_urls", [row["source_url"]]) if u in refs
        ]
        row["received_at"] = max((s["received_at"] for s in sources), default=None)
        if row["value"] is not None:
            row["age_calendar_days"] = (
                captured.astimezone(BJ).date() - date.fromisoformat(row["observed_on"])
            ).days
            if any(s.get("refresh_issue") for s in sources):
                row["quality"] += "（本次刷新未取到，沿用已封存观察）"
        if (
            key in ("hibor_fixing_1m", "closing_balance")
            and lookup["hkab_one_month"]["observed_on"]
            and row["observed_on"]
            and row["observed_on"] < lookup["hkab_one_month"]["observed_on"]
        ):
            row[
                "assessment"
            ] += " 金管局本表尚无较新日期，银行公会已发布的拆息另表列出。"

        if key.startswith(("cn_", "DR", "FDR", "FR")) or key == "gc":
            relevant = ["DR001", "gc", "cn_slope", "cn_us_10y"]
        elif key.startswith(("us_", "tips_", "eu_")) or key in (
            "sofr",
            "effr",
            "breakeven",
        ):
            relevant = ["us_slope", "eu_2Y", "breakeven", "effr", "sofr"]
        elif key.startswith(("hk", "hibor")) or key in (
            "disc_win_base_rate",
            "closing_balance",
        ):
            relevant = [
                "closing_balance",
                "hkab_one_month",
                "disc_win_base_rate",
                "effr",
            ]
        else:
            relevant = [
                "cn_us_10y",
                "eu_2Y",
                "us_2Y",
                "closing_balance",
                "onshore_close",
            ]
        row["driver_observations"] = [
            {
                k: lookup[id_][k]
                for k in ("id", "name", "value", "unit", "observed_on", "source_url")
            }
            for id_ in relevant
            if id_ != key and lookup[id_]["value"] is not None
        ]
    return {
        "captured_at": manifest["captured_at"],
        "rows": rows,
        "method": "历史试算依次以当时之前五次同口径变化的平均值预测下1或5次发布，和原水平不变比较。误差改进＝1－模型均方误差／基准均方误差。5期样本不重叠。历史下载可能含修订，属于事后重建。实时盘中报价单独标源端时刻。",
        "diagnostics": [
            {"source": k, **r}
            for k, r in manifest["sources"].items()
            if "issue" in r or "refresh_issue" in r
        ],
        "sources": manifest["sources"],
    }


def read_manifest(folder, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("历史凭证摘要无效")
    raw = (folder / (digest + ".json")).read_bytes()
    if sha(raw) != digest:
        raise ValueError("利率汇率快照摘要不符")
    return json.loads(raw)


def read_payloads(directory, manifest):
    blobs = {}
    for k, source in manifest["sources"].items():
        if "issue" in source:
            continue
        h = source["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", h):
            raise ValueError("原始数据摘要无效")
        data = gzip.decompress((directory / "raw" / (h + ".gz")).read_bytes())
        if sha(data) != h:
            raise ValueError("原始数据内容与摘要不符")
        blobs[k] = data
    return blobs


def read_archive(directory, digest):
    manifest = read_manifest(directory / "captures", digest)
    return manifest, read_payloads(directory, manifest)


def _bundle(root, known_at=None):
    root = Path(root)
    directory = root / DIR
    with state_read_lock(root):
        pointer = json.loads((directory / "latest.json").read_bytes())
        if known_at:
            stamp = (
                datetime.fromisoformat(known_at)
                if isinstance(known_at, str)
                else known_at
            )
            if stamp.tzinfo is None:
                raise ValueError("回放截点缺时区")
            options = [
                (datetime.fromisoformat(x["captured_at"]), x["sha256"])
                for x in pointer["captures"]
                if datetime.fromisoformat(x["captured_at"]) <= stamp
            ]
            if not options:
                raise ValueError("该时点尚未取得利率汇率凭证")
            digest = max(options)[1]
        else:
            digest = pointer["sha256"]
        manifest, blobs = read_archive(directory, digest)
    return manifest, blobs


def load_verified(root, known_at=None):
    manifest, blobs = _bundle(root, known_at)
    result = assemble(manifest, blobs)
    if "frozen_forecasts" in manifest:
        recomputed = {
            r["id"]: r["forecast"] for r in result["rows"] if r["forecast"] is not None
        }
        if manifest["frozen_forecasts"] != recomputed:
            raise ValueError("首发预测与输入复算不符")
    else:
        # Earlier source-only receipts have no immutable prediction document.
        for row in result["rows"]:
            row["forecast"] = None
    for row in result["rows"]:
        row["forecast_window"] = (
            registration_window(row["id"], row["forecast"]) if row["forecast"] else None
        )
    return result


def settlement_observations(root, known_at=None, *, include_curve_receipts=False, include_observation_receipts=False):
    """One snapshot of source publications, normalized to the exact units of registered bases."""
    manifest, blobs = _bundle(root, known_at)
    receipts = {} if include_curve_receipts else None
    observations = {} if include_observation_receipts else None
    book, details, _ = read_sources(manifest, blobs, curve_receipts=receipts, observation_receipts=observations)
    spreads = add_spreads(book)
    result = {"captured_at": manifest["captured_at"], "series": book}
    if receipts is not None:
        result["curve_receipts"] = receipts
    if observations is not None:
        latest = {key: observation for key, dates in observations.items() if dates
                  for observation in (dates[max(dates)],)}
        for key, observation in latest.items():
            clock = details.get(key, {})
            observation.update({field: clock[field] for field in ("source_timestamp", "quote_time") if field in clock})
        for key, legs in spreads.items():
            if day := max(book.get(key, {}), default=None):
                inputs = [observations.get(leg, {}).get(day, {}) for leg in legs]
                if all(inputs):
                    latest[key] = {"source_class": "derived", "observation_date": day, "input_series": list(legs),
                                   "components": inputs, "received_at": max((item["received_at"] for item in inputs),
                                                                            key=datetime.fromisoformat)}
        result["latest_observation_receipts"] = latest
    return result


def settle_observation(
    forecast,
    observations,
    mode,
    snapshot_time,
    observation_received_at,
    source_url,
    receipt,
):
    """Use the first later snapshot with both the original base and a subsequent source observation."""
    if datetime.fromisoformat(snapshot_time) <= datetime.fromisoformat(
        forecast["registered_at"]
    ):
        return None
    if observation_received_at is None or datetime.fromisoformat(
        observation_received_at
    ) <= datetime.fromisoformat(forecast["registered_at"]):
        return None
    if datetime.fromisoformat(observation_received_at) > datetime.fromisoformat(
        snapshot_time
    ):
        raise ValueError("到期观察的收件时间晚于结算快照")
    if not math.isfinite(forecast["model_change"]) or not math.isfinite(
        forecast["baseline_change"]
    ):
        raise ValueError("登记预测的数值无效")
    expected_unit = {"yield": "基点", "fx": "对数变动基点"}[mode]
    if forecast["unit"] != expected_unit:
        raise ValueError("预测与结算单位不同")
    base, target = forecast["base_date"], forecast["target_date"]
    if target <= base:
        raise ValueError("预测目标日先于或等于起算日")
    if base not in observations:
        return None
    following = min((d for d in observations if d > base), default=None)
    if following is None:
        return None
    result = {
        "settled_at": snapshot_time,
        "evidence_sha256": receipt,
        "source_url": source_url,
        "source_received_at": observation_received_at,
        "next_observed_date": following,
        "unit": expected_unit,
        "actual_change": None,
        "model_squared_error": None,
        "baseline_squared_error": None,
    }
    if following != target:
        return {
            **result,
            "status": "不计分",
            "reason": "指定日期并非材料中的下一观察日，可能休市或缺报。",
        }
    if not math.isclose(
        observations[base], forecast["base_value"], rel_tol=1e-12, abs_tol=1e-10
    ):
        return {**result, "status": "不计分", "reason": "同源复查时起点观察值已修订。"}
    if mode == "fx" and min(observations[base], observations[target]) <= 0:
        raise ValueError("汇率结算值不为正")
    actual = delta(observations[base], observations[target], mode)
    return {
        **result,
        "status": "已计分",
        "observed_value": observations[target],
        "actual_change": actual,
        "model_squared_error": (forecast["model_change"] - actual) ** 2,
        "baseline_squared_error": (forecast["baseline_change"] - actual) ** 2,
    }


def settlement_scope(manifest, captured):
    scope = manifest["settlement_only"]
    base = scope.get("base_date")
    target = scope["target_date"]
    registration = scope["registration_sha256"]
    instruments = scope["instruments"]
    received = [
        datetime.fromisoformat(ref["received_at"])
        for ref in manifest["sources"].values()
    ]
    if (
        manifest.get("version") != 1
        or "frozen_forecasts" in manifest
        or date.fromisoformat(target).isoformat() != target
        or (
            base is not None and (date.fromisoformat(base).isoformat() != base or base >= target)
        )
        or not re.fullmatch(r"[0-9a-f]{64}", registration)
        or not isinstance(instruments, list)
        or not instruments
        or any(not isinstance(key, str) for key in instruments)
        or len(set(instruments)) != len(instruments)
        or not received
        or any(t.tzinfo is None or t > captured for t in received)
    ):
        raise ValueError("独立到期凭证的范围或时间无效")
    return base, target, registration, set(instruments)


def settlement_receipts(directory, cutoff):
    """Use the path's UTC boundary before opening a later receipt or its source bytes."""
    receipts = []
    for path in sorted((directory / "settlements").glob("*/*.json")):
        timestamp = path.parent.name
        at = datetime.strptime(timestamp, SETTLEMENT_TIME_FORMAT).replace(
            tzinfo=timezone.utc
        )
        if at.strftime(SETTLEMENT_TIME_FORMAT) != timestamp:
            raise ValueError("独立到期凭证路径时间无效")
        if cutoff and at > cutoff:
            continue
        manifest = read_manifest(path.parent, path.stem)
        stamp = manifest["captured_at"]
        if datetime.fromisoformat(stamp) != at:
            raise ValueError("独立到期凭证路径与收件时间不同")
        receipts.append((at, stamp, path.stem, manifest))
    return receipts


def _forward_target_days(rows, regimes):
    """Compare filed forecasts within a market, window, date and measurement unit."""
    groups = {}
    for row in rows:
        f = row["forecast"]
        key = (row["forecast_window"]["kind"], f["target_date"], regimes[row["id"]]["group"], f["unit"])
        groups.setdefault(key, []).append(row["settlement"])
    scores = []
    for (kind, day, market, unit), outcomes in sorted(groups.items()):
        scored = [o for o in outcomes if o and o["status"] == "已计分"]
        n = len(scored)
        pending = sum(o is None for o in outcomes)
        scores.append({
            "window": kind, "target_date": day, "market": market, "unit": unit,
            "registered": len(outcomes), "scored": n, "pending": pending, "excluded": len(outcomes) - n - pending,
            "model_rmse": math.sqrt(sum(o["model_squared_error"] for o in scored) / n) if n else None,
            "baseline_rmse": math.sqrt(sum(o["baseline_squared_error"] for o in scored) / n) if n else None,
        })
    return scores


def forward_results(root, known_at=None):
    """Replay immutable issues in receipt order. Later revisions cannot replace a first outcome."""
    directory = Path(root) / DIR
    cutoff = datetime.fromisoformat(known_at) if isinstance(known_at, str) else known_at
    if cutoff is not None and cutoff.tzinfo is None:
        raise ValueError("回放截点缺时区")
    with state_read_lock(Path(root)):
        pointer = json.loads((directory / "latest.json").read_bytes())
        docs = list(pointer["captures"])
        settlements = settlement_receipts(directory, cutoff)
    if not docs or docs[-1]["sha256"] != pointer["sha256"]:
        raise ValueError("利率回执清单与末期不符")
    # Standalone target receipts can settle forecasts without replacing the edition's sealed inputs.
    by_time = []
    for doc in docs:
        at = datetime.fromisoformat(doc["captured_at"])
        if at.tzinfo is None or (by_time and at <= by_time[-1][0]):
            raise ValueError("利率回执清单时间无效或重复")
        by_time.append((at, doc["captured_at"], doc["sha256"], None))
    by_time.extend(settlements)
    by_time.sort(key=lambda entry: entry[0])
    rows = {}
    outstanding = {}
    last = None
    regimes = definitions()
    for at, stamp, digest, settlement in by_time:
        if at == last:
            raise ValueError("利率回执清单时间无效或重复")
        last = at
        if cutoff and at > cutoff:
            continue
        if settlement is None:
            manifest, blobs = read_archive(directory, digest)
        else:
            scope_base, target, registration, instruments = settlement_scope(settlement, at)
            manifest, blobs = settlement, read_payloads(directory, settlement)
        if manifest["captured_at"] != stamp:
            raise ValueError("回执清单与原始登记时钟不同")
        series, _, links = read_sources(manifest, blobs, include_dates=True)
        for unique, row in list(outstanding.items()):
            key = row["id"]
            base = row["forecast"]["base_date"]
            if settlement is not None and (
                key not in instruments
                or (scope_base is not None and base != scope_base)
                or row["forecast"]["target_date"] != target
                or row["registration_sha256"] != registration
            ):
                continue
            following = min((d for d in series.get(key, {}) if d > base), default=None)
            if settlement is not None and following != target:
                continue
            source_url, received_at = links.get(key, {}).get(following, (None, None))
            close = settle_observation(
                row["forecast"],
                series.get(key, {}),
                regimes[key]["mode"],
                manifest["captured_at"],
                received_at,
                source_url,
                digest,
            )
            if close:
                row["settlement"] = close
                del outstanding[unique]
        # The first retained snapshot contains sources only; later receipts explicitly seal their predictions.
        for key, f in manifest.get("frozen_forecasts", {}).items():
            if f["registered_at"] != stamp or f[
                "target_date"
            ] != prospective(f["base_date"], at, key):
                raise ValueError("登记时钟或目标与当时允许的窗口不符")
            points = sorted(series[key].items())
            if (
                len(points) < 6
                or points[-1] != (f["base_date"], f["base_value"])
                or f["baseline_change"] != 0
                or round(
                    delta(points[-6][1], points[-1][1], regimes[key]["mode"]) / 5, 7
                )
                != f["model_change"]
                or f["unit"]
                != ("对数变动基点" if regimes[key]["mode"] == "fx" else "基点")
            ):
                raise ValueError("登记内容与同刻冻结记录不符")
            unique = (key, f["target_date"])
            if unique in rows:
                rows[unique]["later_registration_receipts"].append(digest)
                continue
            row = {
                "id": key,
                "name": regimes[key]["name"],
                "forecast": f,
                "registered_at": stamp,
                "registration_sha256": digest,
                "forecast_window": registration_window(key, f),
                "later_registration_receipts": [],
                "settlement": None,
            }
            rows[unique] = row
            outstanding[unique] = row
    results = list(rows.values())
    windows = {}
    scores = {}
    for kind in ("full_session", "nowcast"):
        group = [r for r in results if r["forecast_window"]["kind"] == kind]
        decided = [r for r in group if r["settlement"]]
        scored = [r for r in decided if r["settlement"]["status"] == "已计分"]
        windows[kind] = {
            "registered": len(group),
            "settled": len(decided),
            "scored": len(scored),
            "excluded": len(decided) - len(scored),
            "pending": len(group) - len(decided),
            "scored_target_days": len({r["forecast"]["target_date"] for r in scored}),
        }
        grouped = {}
        for r in scored:
            grouped.setdefault(r["id"], []).append(r["settlement"])
        scores[kind] = {}
        for key, trials in grouped.items():
            n = len(trials)
            candidate = sum(x["model_squared_error"] for x in trials) / n
            baseline = sum(x["baseline_squared_error"] for x in trials) / n
            scores[kind][key] = {
                "n": n,
                "unit": trials[0]["unit"],
                "model_rmse": math.sqrt(candidate),
                "baseline_rmse": math.sqrt(baseline),
                "skill_pct": 100 * (1 - candidate / baseline) if baseline else None,
            }
    return {
        "registered": len(results),
        "settled": len(results) - len(outstanding),
        "scored": windows["full_session"]["scored"],
        "nowcast_scored": windows["nowcast"]["scored"],
        "excluded": sum(w["excluded"] for w in windows.values()),
        "pending": len(outstanding),
        "by_window": windows,
        "scores_by_instrument": scores,
        "score_by_target_day": _forward_target_days(results, regimes),
        "rows": results,
    }


def compare_edition(root, known_at=None):
    """Compare only identical observation dates with the local edition's own precision."""
    pack = settlement_observations(root, known_at)
    with state_read_lock(Path(root)):
        raw = (Path(root) / "equity/state/klines/core.json").read_bytes()
    core = json.loads(raw)
    standard = {
        "rate_US2Y": "us_2Y",
        "rate_US10Y": "us_10Y",
        "rate_US30Y": "us_30Y",
        "rate_DFII10": "tips_10Y",
        "rate_CN2Y": "cn_2Y",
        "rate_CN10Y": "cn_10Y",
        "rate_CN30Y": "cn_30Y",
    }
    rows = []
    for key, official in standard.items():
        shard = core["series"].get(key, {})
        data = pack["series"].get(official, {})
        matched = [
            (day, abs(close - data[day]) * 100)
            for day, _, _, _, close, *rest in shard.get("bars", [])
            if day in data
        ]
        tolerance = 0.5 if official.startswith("cn_") else 1e-8
        rows.append(
            {
                "id": official,
                "edition_provider": shard.get("provider"),
                "n": len(matched),
                "match": sum(error <= tolerance + 1e-8 for _, error in matched),
                "max_gap_bp": (
                    round(max((error for _, error in matched), default=0), 4)
                    if matched
                    else None
                ),
                "tolerance_bp": tolerance,
                "start": min((d for d, _ in matched), default=None),
                "end": max((d for d, _ in matched), default=None),
            }
        )
    return {
        "edition": core["edition_id"],
        "edition_sha256": sha(raw),
        "research_captured_at": pack["captured_at"],
        "rows": rows,
    }


def capture(root):
    root = Path(root)
    started = datetime.now(BJ)
    directory = root / DIR
    with ThreadPoolExecutor(max_workers=6) as executor:
        receipts = list(
            executor.map(download, official_requests(started.date()).items())
        )
    hk_review = directory / "hkab_review.json"
    if hk_review.is_file():
        raw = hk_review.read_bytes()
        entry = json.loads(raw)
        receipts.append(
            (
                "hkab",
                {
                    "method": "网页逐项核对",
                    "url": entry["source_url"],
                    "received_at": entry["received_at"],
                    "sha256": sha(raw),
                },
                raw,
            )
        )
    # Preserve the last verifiable source on a transport failure, with its original timestamp.
    if (directory / "latest.json").exists():
        previous, old_blobs = _bundle(root)
        for i, (k, src, blob) in enumerate(receipts):
            if not src.get("issue"):
                try:
                    _, _, links = read_sources({"sources": {k: src}}, {k: blob})
                    if not links:
                        raise ValueError("空数据")
                except (ValueError, IndexError, TypeError, KeyError) as exc:
                    src = {**src, "issue": str(exc)[:120]}
                    src.pop("sha256", None)
                    receipts[i] = (k, src, None)
            if src.get("issue") and k in old_blobs:
                receipts[i] = (
                    k,
                    {**previous["sources"][k], "refresh_issue": src["issue"]},
                    old_blobs[k],
                )
    manifest = {
        "version": 1,
        "started_at": started.isoformat(timespec="seconds"),
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": {k: r for k, r, _ in receipts},
    }
    blobs = {k: raw for k, _, raw in receipts if raw is not None}
    report = assemble(manifest, blobs)
    if not any(row["value"] is not None for row in report["rows"]):
        raise ValueError("所有观察均缺数，未安装")
    manifest["frozen_forecasts"] = {
        r["id"]: r["forecast"] for r in report["rows"] if r["forecast"] is not None
    }
    raw = encoded(manifest)
    h = sha(raw)
    stamp = manifest["captured_at"]
    with state_write_lock(root):
        latest = directory / "latest.json"
        pointer = (
            json.loads(latest.read_bytes()) if latest.exists() else {"captures": []}
        )
        if pointer["captures"] and datetime.fromisoformat(
            pointer["captures"][-1]["captured_at"]
        ) >= datetime.fromisoformat(stamp):
            raise ValueError("更新期间已有较新材料")
        writes = [
            (directory / "raw" / (sha(b) + ".gz"), gzip.compress(b, mtime=0))
            for b in blobs.values()
            if not (directory / "raw" / (sha(b) + ".gz")).exists()
        ]
        pointer["sha256"] = h
        pointer["captures"].append({"sha256": h, "captured_at": stamp})
        writes.extend(
            [(directory / "captures" / (h + ".json"), raw), (latest, encoded(pointer))]
        )
        install_locked(root, writes)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "action", choices=["capture", "check", "compare-edition", "forward"]
    )
    ap.add_argument("--known-at")
    a = ap.parse_args()
    if a.action == "forward":
        report = forward_results(ROOT, a.known_at)
        print(
            json.dumps(
                {k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False
            )
        )
        raise SystemExit(0)
    if a.action == "compare-edition":
        print(
            json.dumps(compare_edition(ROOT, a.known_at), ensure_ascii=False, indent=2)
        )
        raise SystemExit(0)
    r = capture(ROOT) if a.action == "capture" else load_verified(ROOT, a.known_at)
    print(
        r["captured_at"],
        "可用行情",
        sum(row["value"] is not None for row in r["rows"]),
        "共",
        len(r["rows"]),
        "滚动检验",
        sum(len(row["tests"]) for row in r["rows"]),
        "可登记",
        sum(row["forecast"] is not None for row in r["rows"]),
        "异常",
        r["diagnostics"],
    )

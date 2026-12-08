"""核对港元柜台正式每日单位净值，并把估值日和数据接收时刻分开。"""

from __future__ import annotations

import argparse
from datetime import datetime, time
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
import json
from math import isfinite
from pathlib import Path
import re
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_hk_nav")
HK = ZoneInfo("Asia/Hong_Kong")
CSOP = "https://www.csopasset.com/en/products/"
URL = {
    "03053": CSOP + "money-market-etf",
    "03096": CSOP + "usd-money-market-etf",
    "03152": "https://www.bosera.com.hk/api/fundinfo/funddetail.json?fundCode=HKDMMETF",
    "02840": "https://www.ssga.com/hk/en/institutional/etfs/spdr-gold-shares-2840",
    "03081": "https://www.valueetf.com.hk/eng/value-gold-etf-%283081-hk/-83081-hk/-9081-hk%29.html",
}
LABEL = {
    "03053": "南方东英港元货币市场ETF",
    "03096": "南方东英美元货币市场ETF港元柜台",
    "03152": "博时港元货币市场ETF",
    "02840": "SPDR金ETF港元柜台",
    "03081": "价值黄金ETF港元柜台",
}
KEY_FACTS = {
    "03053": "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0602/2026060202039.pdf",
    "03096": "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0429/2026042903253.pdf",
}


class QuickInfo(HTMLParser):
    def __init__(self):
        super().__init__()
        self.info = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("id") == "fund-quick-info":
            self.info = json.loads(a["value"])["attrs"]


def plain(raw):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def nav_value(s):
    value = float(s.replace(",", "")) if isinstance(s, str) else float(s)
    if not isfinite(value) or value <= 0:
        raise ValueError("港元单位净值应为有限正数")
    return value


def extract(code, raw):
    if code == "03152":
        doc = json.loads(raw)
        v = doc["data"]["fundInfoVO"] if doc.get("retCode") == "0000" else {}
        if (
            v.get("stockCodeHkd"),
            v.get("stockCode"),
            v.get("ccy"),
            v.get("fundCode"),
        ) != ("03152", "03152", "HKD", "HKDMMETF"):
            raise ValueError("博时基金、币种或柜台不符")
        for label, day, value, *_ in v["marketInfoList"]:
            if (
                "每基金股份資產淨值" in plain(label)
                and "港幣" in plain(label)
                and "正式" in plain(label)
                and re.fullmatch(r"HKD [\d,.]+", value)
            ):
                return (
                    datetime.strptime(day, "%d/%m/%Y").date(),
                    nav_value(value[4:]),
                    "表中港元正式每基金股份资产净值，与收市价分列。",
                )
        raise ValueError("博时没有标明正式港元净值与估值日")
    text = raw.decode("utf-8")
    if code == "02840":
        page = QuickInfo()
        page.feed(text)
        a = page.info or {}
        if (
            a.get("fund-ticker", {}).get("value") != "2840"
            or a.get("isin", {}).get("value") != "US78463V1070"
        ):
            raise ValueError("SPDR份额或港元柜台不符")
        nav = a["nav"]
        if (
            not re.fullmatch(r"HKD \$[\d,.]+", nav["value"])
            or nav.get("label") != "NAV"
        ):
            raise ValueError("SPDR港元正式净值字段缺失")
        d = datetime.strptime(nav["asOfDateSimple"], "%d %b %Y").date()
        if datetime.strptime(a["nav-date"]["value"], "%d-%b-%Y").date() != d:
            raise ValueError("SPDR两处净值日期不符")
        exact = nav_value(nav["originalValue"])
        if abs(nav_value(nav["value"][5:]) - exact) > 0.00501:
            raise ValueError("SPDR港元显示与原始净值不符")
        return (
            d,
            exact,
            "香港发行商公布的港元折算每股净值；基金以美元计值，采用净值字段自己的估值日。",
        )
    if code == "03081":
        if "Value Gold ETF" not in text or "3081 HK" not in text:
            raise ValueError("价值黄金份额身份不符")
        m = re.search(
            r'Price summary\s*<span>\s*\(as of\s*<span id="closingPriceDate">([\d-]+)</span>(.*?)</table>',
            text,
            re.S,
        )
        if not m:
            raise ValueError("价值黄金每日收盘净值表缺失")
        body = plain(m[2])
        nav = re.search(
            r"Daily closing price Daily closing NAV(?: 2)? Assets under management HKD [\d,.]+ HKD ([\d,.]+) HKD",
            body,
        )
        if not nav:
            raise ValueError("价值黄金港元收盘净值列缺失")
        return (
            datetime.strptime(m[1], "%d-%m-%Y").date(),
            nav_value(nav[1]),
            "管理人港元每日收盘净值表；当日盘中Solactive参考值与实物黄金清单另有时间。",
        )
    if code in KEY_FACTS:
        if "window.location.href" in text:
            raise ValueError("管理人产品链接返回跳转首页，未披露带日期的港元净值")
        raise ValueError("管理人返回页尚未核得既标明估值日又标明港元上市柜台的正式净值")
    raise ValueError("无此香港净值标的")


def lookup(code):
    source = {
        "code": code,
        "url": URL[code],
        "name": LABEL[code] + "管理人港元净值",
        "currency": "HKD",
        "series": [],
    }
    if code in KEY_FACTS:
        source["identity_url"] = KEY_FACTS[code]
    try:
        with urlopen(
            Request(URL[code], headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"}),
            timeout=12,
        ) as response:
            raw = response.read()
        stamp = datetime.now(HK)
        source.update(
            received_at=stamp.isoformat(), response_sha256=sha256(raw).hexdigest()
        )
        day, value, method = extract(code, raw)
        if day.weekday() >= 5 or stamp < datetime.combine(day, time(16), HK):
            raise ValueError("发行商净值日期未完成或落在周末")
        source.update(
            series=[[day.isoformat(), value]],
            observation_date=day.isoformat(),
            method=method,
        )
    except (ValueError, OSError, HTTPException, KeyError, TypeError, IndexError) as exc:
        source.setdefault("received_at", datetime.now(HK).isoformat())
        source["error"] = type(exc).__name__ + ": " + str(exc)
    return source


def stored(code, folder):
    rows = []
    for f in sorted(folder.glob(code + "-*.json")):
        raw = f.read_bytes()
        if sha256(raw).hexdigest() != f.stem.split("-")[-1]:
            raise ValueError("香港净值收据摘要不符")
        row = json.loads(raw)
        if row["code"] != code or row["url"] != URL[code] or row["currency"] != "HKD":
            raise ValueError("香港净值收据身份不符")
        rows.append(row)
    return rows


def fetch(code, trading_days=None):
    """Return cash-currency NAV observations in the product pipeline's receipt format."""
    if code not in URL:
        raise ValueError("未知香港净值标的")
    live = lookup(code)
    receipts = stored(code, ROOT / DIR)
    if live["series"] and any(r.get("series") == live["series"] for r in receipts):
        # Retain the earliest receipt of the same verified number.
        pass
    else:
        receipts.append(live)
    days = None if trading_days is None else set(trading_days)
    return [
        {**r, "series": [p for p in r["series"] if days is None or p[0] in days]}
        for r in receipts
    ]


def capture(code):
    from concurrent.futures import ThreadPoolExecutor

    folder = ROOT / DIR
    folder.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        rows = list(pool.map(lookup, code))
    for r in rows:
        raw = (
            json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode()
        digest = sha256(raw).hexdigest()
        p = folder / (r["code"] + "-" + digest + ".json")
        if not p.exists():
            with p.open("xb") as stream:
                stream.write(raw)
    return rows


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["capture", "check"])
    a = cli.parse_args()
    if a.action == "capture":
        rows = capture(URL)
    else:
        rows = [r for c in URL for r in stored(c, ROOT / DIR)]
    for r in rows:
        print(r["code"], r["received_at"], r["series"] or r.get("error"))

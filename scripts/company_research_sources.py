"""Read published industry membership for securities in the research universe."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from io import BytesIO
import json
import re
import sys
from time import sleep
from urllib.parse import urlencode
from urllib.request import Request
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

if __package__:
    from . import research_http
else:
    import research_http

SW = {
    "801010": "农林牧渔", "801030": "基础化工", "801040": "钢铁", "801050": "有色金属",
    "801080": "电子", "801110": "家用电器", "801120": "食品饮料", "801130": "纺织服饰",
    "801140": "轻工制造", "801150": "医药生物", "801160": "公用事业", "801170": "交通运输",
    "801180": "房地产", "801200": "商贸零售", "801210": "社会服务", "801230": "综合",
    "801710": "建筑材料", "801720": "建筑装饰", "801730": "电力设备", "801740": "国防军工",
    "801750": "计算机", "801760": "传媒", "801770": "通信", "801780": "银行",
    "801790": "非银金融", "801880": "汽车", "801890": "机械设备", "801950": "煤炭",
    "801960": "石油石化", "801970": "环保", "801980": "美容护理",
}
HS = {
    "00011.01": "能源业", "00011.02": "原材料业", "00011.03": "工业",
    "00011.06": "电讯业", "00011.07": "公用事业", "00011.08": "金融业",
    "00011.09": "地产建筑业", "00011.10": "资讯科技业", "00011.11": "综合企业",
    "00011.12": "非必需性消费", "00011.13": "必需性消费", "00011.14": "医疗保健业",
}
US = {
    "XLK": "信息技术", "XLC": "通信服务", "XLY": "非必需消费", "XLP": "必需消费",
    "XLE": "能源", "XLF": "金融", "XLV": "医疗保健", "XLI": "工业", "XLB": "原材料",
    "XLRE": "房地产", "XLU": "公用事业",
}
SECTORS = {"a-share": SW, "hk-stock": HS, "us-stock": US}
SCOPE = {"a-share": "申万一级行业指数成分", "hk-stock": "恒综行业指数前十成分",
         "us-stock": "道富行业 ETF 实际持股"}
SSGA = "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-"
HSI = ("https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy/v1/"
       "product-data/pub/constituent/metadata/v2?")
SWS = "https://www.swsresearch.com/institute-sw/api/index_publish/details/component_stocks/?"


def download(url: str) -> bytes:
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    for attempt in range(3):
        try:
            return research_http.read(req, timeout=16)
        except OSError:
            if attempt == 2:
                raise
            sleep(0.5 * (attempt + 1))


def holdings(raw: bytes) -> tuple[str, list[str]]:
    with ZipFile(BytesIO(raw)) as book:
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        shared = ["".join(si.itertext()) for si in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        root = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
        symbols, observed = [], None
        started = False
        for row in root.iter(ns + "row"):
            cells = {}
            for cell in row.findall(ns + "c"):
                col = re.match(r"[A-Z]+", cell.attrib["r"]).group()
                val = cell.findtext(ns + "v")
                cells[col] = shared[int(val)] if val is not None and cell.get("t") == "s" else val
            if cells.get("A") == "Holdings:":
                observed = datetime.strptime(cells["B"], "As of %d-%b-%Y").date().isoformat()
            if started and cells.get("B") and cells.get("C") and cells.get("E"):
                symbols.append(cells["B"].replace("/", ".").replace("-", "."))
            if cells.get("A") == "Name" and cells.get("B") == "Ticker":
                started = True
    if not observed or not symbols:
        raise ValueError("无法识别道富持仓日期或证券行")
    return observed, symbols


def members(market: str, index: str, day: str) -> list[tuple[str, str, str]]:
    if market == "us-stock":
        url = SSGA + index.lower() + ".xlsx"
        observed, rows = holdings(download(url))
        return [(sym, observed, url) for sym in rows]
    if market == "hk-stock":
        url = HSI + urlencode({"data": "top10", "indexCode": index, "language": "en-hk"})
        payload = json.loads(download(url))
        if payload["code"] != "0" or not payload["data"]:
            raise ValueError(f"恒生行业指数缺少成分：{index}")
        return [(r["stockCode"].zfill(5) + ".HK", r["tradeDate"], url)
                for r in payload["data"] if r.get("exchangeListed") == "Hong Kong Stock Exchange"]
    result = []
    page = 1
    while True:
        url = SWS + urlencode({"swindexcode": index, "begin": day, "end": day,
                               "page_size": 600, "page": page})
        data = json.loads(download(url))["data"]
        if not data["results"]:
            raise ValueError(f"申万行业指数成分为空：{index}, {page}")
        result.extend((r["stockcode"], day, url) for r in data["results"])
        if not data["next"]:
            if len({r[0] for r in result}) != data["count"]:
                raise ValueError(f"申万成分分页未完整返回：{index}")
            return result
        page += 1


def fetch_memberships(universe: set[str], day: str) -> dict:
    """These are observations retrieved now; a historical request is not a membership archive."""
    date.fromisoformat(day)
    jobs = [(market, code) for market, sectors in SECTORS.items() for code in sectors]
    result = {}

    def fetch(job):
        market, code = job
        try:
            return market, code, members(market, code, day), None
        except (OSError, ValueError, KeyError, BadZipFile) as exc:
            return market, code, [], str(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for market, code, observations, error in pool.map(fetch, jobs):
            if error:
                print(f"行业成分待补 {market} {code}：{error}", file=sys.stderr)
                continue
            for symbol, observation_day, url in observations:
                key = market + ":" + symbol
                if key not in universe:
                    continue
                if key in result:
                    raise ValueError(f"同一证券进入多个行业：{key}")
                if date.fromisoformat(observation_day) > date.fromisoformat(day):
                    raise ValueError(f"行业记录晚于截点：{key} {observation_day}")
                result[key] = {"sector": SECTORS[market][code], "sector_basis": "issuer_evidence",
                               "sector_source": SCOPE[market], "sector_source_url": url,
                               "sector_observed_on": observation_day, "sector_source_code": code}
    if universe and not result:
        raise ValueError("所有行业来源均未返回可用记录")
    return result

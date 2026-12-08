"""US ETF issuer NAVs with explicit share identity and dated observation receipts."""
from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
from http.client import HTTPException
from http.cookiejar import CookieJar
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re
from urllib.request import HTTPCookieProcessor, Request, build_opener
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "equity/state/non_equity_us_nav"
VANECK_BASE = "https://www.vaneck.com/us/en/investments/"
VANECK_SUFFIX = "/downloads/fundhistoprices/?vecs=true"
VANECK = VANECK_BASE + "gold-miners-etf-gdx" + VANECK_SUFFIX
VANECK_SMH = VANECK_BASE + "semiconductor-etf-smh" + VANECK_SUFFIX
VANECK_FUNDS = {
    "GDX": (VANECK, "VanEck Gold Miners ETF - GDX", "VanEck美国版GDX官方美元净值工作簿"),
    "SMH": (VANECK_SMH, "VanEck Semiconductor ETF - SMH", "VanEck美国版SMH官方美元净值工作簿"),
}
WISDOMTREE = "https://www.wisdomtree.com/us/products/fixed-income/usfr"
CST = ZoneInfo("Asia/Shanghai")


def vaneck_rows(raw, trading_days=None, *, code="GDX", expected_title="VanEck Gold Miners ETF - GDX"):
    """The workbook repeats prior NAV on market holidays, even with nonzero volume."""
    with ZipFile(BytesIO(raw)) as book:
        strings = ["".join(e.itertext()) for e in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        sheet = ET.fromstring(book.read("xl/workbook.xml")).find(".//{*}sheet")
        name = sheet.get("name", "") if sheet is not None else ""
        if not re.fullmatch(re.escape(code) + r"_asof_\d{2}_\d{2}_\d{2}", name):
            raise ValueError("VanEck 工作表基金或估值日不符")
        asof = datetime.strptime(name, f"{code}_asof_%m_%d_%y").date()
        rows = ET.fromstring(book.read("xl/worksheets/sheet1.xml")).findall(".//{*}row")
    def columns(row):
        fields = {}
        for c in row.findall("{*}c"):
            ref = re.fullmatch(r"([A-Z]+)\d+", c.get("r", ""))
            if not ref:
                raise ValueError("原厂工作表列名异常")
            value = c.findtext("{*}v", "")
            fields[ref[1]] = strings[int(value)] if c.get("t") == "s" else value
        return fields
    if len(rows) < 3 or columns(rows[0]).get("A") != expected_title:
        raise ValueError("VanEck 基金身份不符")
    header = columns(rows[1])
    if header.get("A") != "Date" or header.get("B") != "NAV" or header.get("E") != "Last Trade":
        raise ValueError("VanEck 单位净值与成交字段不符")
    dates = {asof.isoformat()} if trading_days is None else set(trading_days)
    selected = {}
    for i, row in enumerate(rows[2:]):
        c = columns(row)
        d = datetime.strptime(c["A"], "%m/%d/%Y").date()
        if d > asof or (i == 0 and d != asof):
            raise ValueError("VanEck 数据首行与工作表估值日不符")
        if d.weekday() < 5 and d.isoformat() in dates:
            value = float(c["B"])
            if not isfinite(value) or value <= 0 or d.isoformat() in selected:
                raise ValueError("VanEck 单位净值无效或重复")
            selected[d.isoformat()] = value
        if trading_days is None:
            break
    return [[d, selected[d]] for d in sorted(selected)]


def manual_receipts(folder, trading_days=None):
    result = []
    seen = set()
    for path in sorted(folder.glob("USFR-*.json")):
        body = path.read_bytes()
        digest = sha256(body).hexdigest()
        r = json.loads(body)
        d = date.fromisoformat(r["observation_date"])
        captured = datetime.fromisoformat(r["received_at"])
        if (path.name != f"USFR-{d.isoformat()}-{digest}.json" or r["schema"] != 1 or
                r["cusip"] != "97717Y527" or r["code"] != "USFR" or r["currency"] != "USD" or
                r["url"] != WISDOMTREE or d in seen or captured.tzinfo is None or d > captured.date()):
            raise ValueError("USFR 来源收据身份、日期或摘要不符")
        seen.add(d)
        if not isfinite(r["nav"]) or r["nav"] <= 0 or not re.fullmatch("[a-f0-9]{64}", r["page_text_sha256"]):
            raise ValueError("USFR 单位净值或页面内容摘要无效")
        series = [[d.isoformat(), r["nav"]]] if trading_days is None or d.isoformat() in trading_days else []
        result.append({"name": "WisdomTree发行人网页已核日期收据", "url": r["url"], "series": series,
                       "currency": r["currency"], "cusip": r["cusip"], "received_at": r["received_at"],
                       "response_sha256": r["page_text_sha256"], "response_hash_scope": r["hash_scope"],
                       "receipt_sha256": digest, "method": r["method"], "observation_date": d.isoformat(),
                       "issuer_close": r["closing_market_price"]})
    return result


def fetch(code, trading_days=None):
    """Return dated evidence. Supply observed exchange sessions to request GDX/SMH history."""
    if code == "USFR":
        return manual_receipts(MANUAL, None if trading_days is None else set(trading_days))
    if code not in VANECK_FUNDS:
        raise ValueError("未知的美国基金净值标识")
    url, expected_title, label = VANECK_FUNDS[code]
    try:
        opener = build_opener(HTTPCookieProcessor(CookieJar()))
        req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"})
        with opener.open(req, timeout=15) as response:
            raw = response.read()
        received = datetime.now(CST).isoformat(timespec="seconds")
        series = vaneck_rows(raw, trading_days, code=code, expected_title=expected_title)
        identities = [{"code": code, "currency": "USD", "observation_date": d,
                       "field": "vaneck_unit_nav", "value": v} for d, v in series]
        extra = {"isin": "US92189F1066"} if code == "GDX" else {}
        return [{"name": label, "url": url, "currency": "USD", **extra,
                 "received_at": received, "response_sha256": sha256(raw).hexdigest(),
                 "series": series, "nav_identities": identities}]
    except (OSError, HTTPException, ValueError, KeyError, IndexError, BadZipFile, ET.ParseError) as exc:
        return [{"name": label, "url": url, "series": [], "error": type(exc).__name__ + ": " + str(exc)}]

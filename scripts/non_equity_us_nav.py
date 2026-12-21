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
from urllib.request import HTTPCookieProcessor, build_opener
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core import http_transport
else:
    from gir_core import http_transport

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
NASDAQ_SUMMARY_URL = "https://api.nasdaq.com/api/quote/{symbol}/summary?assetclass=etf"
DISTRIBUTOR_NAV_TIER = "distributor_nav"
DISTRIBUTOR_NAV_FUNDS = {
    "BND": {
        "name": "Vanguard Total Bond Market ETF",
        "cusip": "921937835",
        "isin": "US9219378356",
    },
    "USFR": {
        "name": "WisdomTree Floating Rate Treasury Fund",
        "cusip": "97717Y527",
        "isin": "US97717Y5271",
    },
}
CST = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")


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


def _parse_usd_nav_field(raw_val) -> float:
    text = str(raw_val or "").strip()
    m = re.fullmatch(r"\$?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?", text)
    if not m:
        raise ValueError(f"Nasdaq 概览净值格式无效: {text!r}")
    val = float(text.lstrip("$").replace(",", ""))
    if not isfinite(val) or val <= 0:
        raise ValueError("Nasdaq 概览净值必须为有限正数")
    return val


def _parse_nasdaq_date(raw_date: str | None) -> str | None:
    text = str(raw_date or "").strip()
    if not text:
        return None
    for pat, fmt in (
        (r"(\d{4}-\d{2}-\d{2})", "%Y-%m-%d"),
        (r"([A-Za-z]{3}\s+\d{1,2},\s+\d{4})", "%b %d, %Y"),
        (r"(\d{2}/\d{2}/\d{4})", "%m/%d/%Y"),
    ):
        m = re.search(pat, text)
        if m:
            try:
                return datetime.strptime(m.group(1), fmt).date().isoformat()
            except ValueError:
                continue
    return None


def parse_nasdaq_etf_overview_nav(
    raw: bytes | str,
    code: str,
    *,
    trading_days=None,
    received_at: str | None = None,
    source_url: str | None = None,
) -> dict:
    """Parse keyless Nasdaq ETF overview/summary JSON as explicitly tagged `distributor_nav`.

    NEVER pretends to be issuer L1 official NAV (`is_issuer_l1 = False`, `data_tier = "distributor_nav"`).
    """
    sym = str(code or "").strip().upper()
    if sym not in DISTRIBUTOR_NAV_FUNDS:
        raise ValueError(f"Nasdaq 分销概览净值仅支持 {sorted(DISTRIBUTOR_NAV_FUNDS)}，收到 {code!r}")
    raw_bytes = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
    payload = json.loads(raw_bytes.decode("utf-8"))
    status = payload.get("status") or {}
    data = payload.get("data")
    if status.get("rCode") != 200 or status.get("bCodeMessage") or not isinstance(data, dict):
        raise ValueError("Nasdaq ETF 概览未返回可核数据")
    resp_sym = str(data.get("symbol") or "").strip().upper()
    if resp_sym and resp_sym != sym:
        raise ValueError(f"Nasdaq ETF 概览代码不符: 期望 {sym}，实得 {resp_sym}")

    summary_data = data.get("summaryData") if isinstance(data.get("summaryData"), dict) else {}
    nav_entry = None
    for key in ("NetAssetValue", "NAV", "Nav", "NetAssetsValue"):
        cand = summary_data.get(key)
        if isinstance(cand, dict) and cand.get("value") not in (None, "", "N/A"):
            nav_entry = cand
            break
    if nav_entry is None:
        raise ValueError("Nasdaq ETF 概览缺少净值字段（绝不用市价替代净值）")

    nav_val = _parse_usd_nav_field(nav_entry.get("value"))
    obs_date = (
        _parse_nasdaq_date(nav_entry.get("asOf"))
        or _parse_nasdaq_date(nav_entry.get("date"))
        or _parse_nasdaq_date(data.get("asOf"))
        or _parse_nasdaq_date((data.get("additionalData") or {}).get("asOf"))
    )
    if not obs_date:
        raise ValueError("Nasdaq ETF 概览缺少净值估值日期")
    obs_day = date.fromisoformat(obs_date)
    if obs_day.weekday() >= 5:
        raise ValueError(f"Nasdaq ETF 概览净值日期落在周末: {obs_date}")

    meta = DISTRIBUTOR_NAV_FUNDS[sym]
    allowed_days = None if trading_days is None else set(trading_days)
    series = [[obs_date, nav_val]] if (allowed_days is None or obs_date in allowed_days) else []
    stamp = received_at or datetime.now(CST).isoformat(timespec="seconds")
    received_dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if received_dt.tzinfo is None:
        raise ValueError("Nasdaq ETF 概览收件时刻缺少时区")
    received_ny_date = received_dt.astimezone(NY).date()
    if obs_day > received_ny_date:
        raise ValueError(
            f"Nasdaq ETF 概览净值日期晚于收件当日: {obs_date} > {received_ny_date.isoformat()}"
        )
    url = source_url or NASDAQ_SUMMARY_URL.format(symbol=sym)
    return {
        "code": sym,
        "name": f"Nasdaq概览分销净值参考（非发行人L1）- {meta['name']}",
        "url": url,
        "currency": "USD",
        "cusip": meta["cusip"],
        "isin": meta["isin"],
        "data_tier": DISTRIBUTOR_NAV_TIER,
        "nav_source_tier": DISTRIBUTOR_NAV_TIER,
        "is_issuer_l1": False,
        "distributor": "nasdaq_overview_api",
        "observation_date": obs_date,
        "nav": nav_val,
        "received_at": stamp,
        "response_sha256": sha256(raw_bytes).hexdigest(),
        "series": series,
        "method": "Nasdaq公开ETF概览API分销净值参考（distributor_nav，严禁冒充发行人L1官方净值）。",
    }


def fetch_nasdaq_distributor_nav(
    code: str,
    trading_days=None,
    *,
    timeout: int = 15,
    fetcher=None,
) -> dict:
    """Fetch keyless Nasdaq ETF Overview API NAV for `BND`/`USFR` tagged `distributor_nav`."""
    sym = str(code or "").strip().upper()
    if sym not in DISTRIBUTOR_NAV_FUNDS:
        raise ValueError(f"Nasdaq 分销概览净值仅支持 {sorted(DISTRIBUTOR_NAV_FUNDS)}，收到 {code!r}")
    url = NASDAQ_SUMMARY_URL.format(symbol=sym)
    meta = DISTRIBUTOR_NAV_FUNDS[sym]
    try:
        if fetcher is not None:
            raw = fetcher(url)
            received = datetime.now(CST).isoformat(timespec="seconds")
        else:
            raw, receipt = http_transport.fetch_with_receipt(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "application/json,text/plain,*/*",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=timeout,
                retries=1,
            )
            received = receipt.received_at
        return parse_nasdaq_etf_overview_nav(
            raw,
            sym,
            trading_days=trading_days,
            received_at=received,
            source_url=url,
        )
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
        return {
            "code": sym,
            "name": f"Nasdaq概览分销净值参考（非发行人L1）- {meta['name']}",
            "url": url,
            "currency": "USD",
            "cusip": meta["cusip"],
            "isin": meta["isin"],
            "data_tier": DISTRIBUTOR_NAV_TIER,
            "nav_source_tier": DISTRIBUTOR_NAV_TIER,
            "is_issuer_l1": False,
            "distributor": "nasdaq_overview_api",
            "series": [],
            "error": type(exc).__name__ + ": " + str(exc),
        }


def fetch(code, trading_days=None, *, include_distributor_fallback: bool = False):
    """Return dated evidence. Supply observed exchange sessions to request GDX/SMH history."""
    if code == "USFR":
        receipts = manual_receipts(MANUAL, None if trading_days is None else set(trading_days))
        if include_distributor_fallback:
            receipts.append(fetch_nasdaq_distributor_nav("USFR", trading_days=trading_days))
        return receipts
    if code == "BND":
        return [fetch_nasdaq_distributor_nav("BND", trading_days=trading_days)]
    if code not in VANECK_FUNDS:
        raise ValueError("未知的美国基金净值标识")
    url, expected_title, label = VANECK_FUNDS[code]
    try:
        opener = build_opener(HTTPCookieProcessor(CookieJar()))
        raw = http_transport.fetch_bytes(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"},
            timeout=15,
            retries=1,
            opener=opener.open,
        )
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

"""Verify daily cash prices, share volume and separate corporate action evidence."""

from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
from html import unescape
import json
from math import isfinite
import re
import ssl
from time import monotonic
from urllib.error import URLError
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .http import FetchReceipt, build_headers, build_ssl_context, is_ssl_eof_error

try:
    from .. import ah_quote_evidence, research_http
    from ..quote_sessions import closing_quote_available
except ImportError:  # Support the repository's direct script entry points.
    import ah_quote_evidence, research_http
    from quote_sessions import closing_quote_available

HKEXNEWS = "https://www1.hkexnews.hk"
NASDAQ = "https://api.nasdaq.com"
HKEX_ISSUES = re.compile(r"1\. STOCKS EX-ENTITLEMENT TODAY.*?\n\s*2\. INDEX AMENDMENT", re.S)
HKEX_STOCK_CODE = re.compile(r"\s*([0-9]{1,5})\s+(\S.*?)\s*$")
SAFE_SYMBOL = re.compile(r"[A-Z][A-Z0-9-]{0,11}(?:\.[A-Z])?")
NASDAQ_SYMBOLS = {"BRK-B": "BRK.B"}
NASDAQ_RESPONSE_SYMBOLS = {"BRK.B": "BRK/B"}


def receive(url, *, timeout, max_bytes):
    """Read a specific HTTPS response with a byte and elapsed-time limit."""
    deadline = monotonic() + timeout
    request = Request(url, headers=build_headers(url, {"Accept": "application/json,text/html,*/*"}))
    is_https = url.startswith("https://")
    open_kwargs = {"context": build_ssl_context()} if is_https else {}
    data = bytearray()
    try:
        with urlopen(request, timeout=min(timeout, 10), **open_kwargs) as response:
            if response.geturl() != url or getattr(response, "status", 200) != 200:
                raise ValueError("数据取件落在未核证的地址")
            content_length = response.headers.get("Content-Length")
            if content_length is not None and int(content_length) > max_bytes:
                raise ValueError("数据响应超出字节限制")
            while chunk := response.read1(65_536):
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("数据响应超出字节限制")
                if monotonic() > deadline:
                    raise TimeoutError("数据响应超出总收件时限")
        if not data or (content_length is not None and int(content_length) != len(data)):
            raise ValueError("数据响应为空或未接收完整")
        if monotonic() > deadline:
            raise TimeoutError("数据响应超出总收件时限")
        raw = bytes(data)
    except (URLError, ssl.SSLError, OSError) as exc:
        if not (is_https and is_ssl_eof_error(exc)):
            raise
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("数据响应超出总收件时限") from exc
        try:
            raw = research_http.curl_read(
                request, remaining, max_bytes=max_bytes, follow_redirects=False, cause=exc,
            )
        except FileNotFoundError:
            raise exc from None
        if not raw:
            raise ValueError("数据响应为空或未接收完整")
        if len(raw) > max_bytes:
            raise ValueError("数据响应超出字节限制")
        if monotonic() > deadline:
            raise TimeoutError("数据响应超出总收件时限")
    receipt = FetchReceipt(url, datetime.now(timezone.utc).isoformat(), sha256(raw).hexdigest(), len(raw))
    return raw, receipt


def _receipt(raw, receipt, expected_url):
    if (receipt.url != expected_url or receipt.byte_length != len(raw)
            or receipt.source_sha256 != sha256(raw).hexdigest()
            or datetime.fromisoformat(receipt.received_at).utcoffset() is None):
        raise ValueError("原始证券数据的地址、字节或实际收件时间不符")


def hkex_index_url(day):
    local = date.fromisoformat(day).strftime("%Y%m%d")
    search = urlencode(dict(sortDir=0, sortByOptions="DateTime", category=0, market="SEHK", stockId="",
                            documentType=-1, fromDate=local, toDate=local, title="", searchType=1,
                            tierID=0, lang="ZH", rowRange=10000))
    return f"{HKEXNEWS}/search/titleSearchServlet.do?{search}"


def hkex_index_rows(raw, day):
    """Return a complete quoted-day market index, keyed to each disclosed security."""
    data = json.loads(raw)
    rows = json.loads(data["result"])
    count = int(data["recordCnt"])
    if (data["hasNextRow"] is not False or not 0 <= count <= 10000 or len(rows) != count
            or ("loadedRecord" in data and int(data["loadedRecord"]) != count)):
        raise ValueError("港交所当日索引截断")
    seen, docs = set(), []
    for row in rows:
        identity = row["NEWS_ID"]
        moment = datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M").replace(tzinfo=ZoneInfo("Asia/Hong_Kong"))
        link = urlsplit(urljoin(HKEXNEWS, row["FILE_LINK"]))
        title = unescape(row["TITLE"]).strip()
        if (not isinstance(identity, str) or not identity.isdigit() or identity in seen
                or moment.date().isoformat() != day or not title or link.scheme != "https"
                or link.netloc != urlsplit(HKEXNEWS).netloc
                or not link.path.startswith(("/listedco/listconews/sehk/", "/listedco/listconews/gem/"))):
            raise ValueError("港交所索引日期、原件路径或记录身份无效")
        seen.add(identity)
        codes = set(re.findall(r"(?<!\d)\d{5}(?!\d)", row["STOCK_CODE"]))
        doc = {"at": moment.isoformat(), "precision": "minute", "title": title, "url": link.geturl()}
        docs.extend((symbol, doc) for symbol in sorted(codes))
    return docs, count


def _hkex_actions(raw):
    text = raw.decode("latin1")
    marker, _, information = text.rpartition('<a name = "other_info">')
    section = HKEX_ISSUES.search(information)
    if not marker or not section or not text.rstrip().lower().endswith("</html>"):
        raise ValueError("港交所收盘原件缺少完整除权资料区")
    body = section[0].partition("EX-ENTITLEMENT ITEM")[2].rpartition("2. INDEX AMENDMENT")[0]
    if not body.strip():
        raise ValueError("港交所除权表缺少列名或无记录标示")
    rows: dict[str, list[str]] = {}
    code = None
    for line in body.splitlines():
        if not line.strip() or line.strip() == "-":
            continue
        if match := HKEX_STOCK_CODE.fullmatch(line):
            code = match[1].zfill(5) + ".HK"
            if code in rows:
                raise ValueError("港交所除权原件同码重复")
            rows[code] = [match[2].strip()]
        elif code and line.startswith(" "):
            rows[code].append(line.strip())
        else:
            raise ValueError("港交所除权原件有未识别的行")
    return {code: unescape(" ".join(lines)) for code, lines in rows.items()}


def hkex_cash_day(raw, receipt, day, codes, *, cutoff, calendar=None):
    """Read the board's explicit closing price, share count and ex-entitlement list."""
    _receipt(raw, receipt, ah_quote_evidence.official_url(day))
    if (datetime.fromisoformat(receipt.received_at) > datetime.fromisoformat(cutoff)
            or not closing_quote_available(day, "hk-stock", receipt.received_at, calendar)):
        raise ValueError("港交所日表在该截点尚不可用")
    candidates = ah_quote_evidence.quotation_rows(raw, day, codes)
    try:
        actions = _hkex_actions(raw)
    except ValueError:
        actions = None
    results = {}
    for code, row in candidates.items():
        first, second = [line.split() for line in row["raw_quote"]["raw_lines"]]
        results[code] = {"close": row["close"], "currency": "HKD", "date": day, "security_code": code,
                         "previous_close_printed": float(first[-4]),
                         "shares_traded": int(first[-1].replace(",", "")),
                         "turnover": int(second[-1].replace(",", "")),
                         "entitlement": actions.get(code) if actions is not None else None,
                         "entitlement_status": ("listed" if code in actions else "not_listed") if actions is not None else "unavailable",
                         "source_url": receipt.url,
                         "received_at": receipt.received_at, "source_sha256": receipt.source_sha256,
                         "line_sha256": row["raw_quote"]["sha256"]}
    return results


def nasdaq_url(symbol, kind, days=()):
    if not SAFE_SYMBOL.fullmatch(symbol):
        raise ValueError("美国报价证券标识无效")
    base = f"{NASDAQ}/api/quote/{quote(symbol)}"
    if kind == "prices":
        start, end = (date.fromisoformat(day) for day in days)
        if not start < end or (end - start).days > 10:
            raise ValueError("日线比较窗口无效")
        query = urlencode({"assetclass": "stocks", "fromdate": start, "todate": end, "limit": 10})
        return f"{base}/historical?{query}"
    if kind == "dividends":
        return f"{base}/dividends?assetclass=stocks"
    raise ValueError("未知美股资料种类")


def _nasdaq_data(raw):
    reply = json.loads(raw)
    if reply["status"]["rCode"] != 200 or reply["status"].get("bCodeMessage") or not isinstance(reply["data"], dict):
        raise ValueError("Nasdaq 查询未返回可核数据")
    return reply["data"]


def _dollars(value, *, allow_zero=False):
    if not isinstance(value, str) or not re.fullmatch(r"\$(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", value):
        raise ValueError("Nasdaq 美元数值不完整")
    amount = float(value[1:].replace(",", ""))
    if not isfinite(amount) or amount < 0 or (not allow_zero and amount == 0):
        raise ValueError("Nasdaq 美元数值无效")
    return amount


def nasdaq_price_days(raw, receipt, symbol, days, *, cutoff, calendar=None):
    """Read the website's Close/Last and Volume fields without claiming auction prices."""
    _receipt(raw, receipt, nasdaq_url(symbol, "prices", days))
    if (datetime.fromisoformat(receipt.received_at) > datetime.fromisoformat(cutoff)
            or not all(closing_quote_available(day, "us-stock", receipt.received_at, calendar) for day in days)):
        raise ValueError("Nasdaq 日线在该截点尚不可用")
    data = _nasdaq_data(raw)
    table = data["tradesTable"]
    headers = table["headers"]
    rows = table["rows"]
    if (data["symbol"] != NASDAQ_RESPONSE_SYMBOLS.get(symbol, symbol)
            or headers["close"] != "Close/Last" or headers["volume"] != "Volume"
            or not isinstance(rows, list) or len(rows) != data["totalRecords"]):
        raise ValueError("Nasdaq 历史报价的证券、计数或价格口径不符")
    points = {}
    for row in rows:
        day = datetime.strptime(row["date"], "%m/%d/%Y").date().isoformat()
        if day in points or not days[0] <= day <= days[-1]:
            raise ValueError("Nasdaq 日线日期重复或超出请求")
        shares = row["volume"]
        if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)", shares):
            raise ValueError("Nasdaq 成交股数无效")
        points[day] = {"date": day, "close": _dollars(row["close"]), "currency": "USD",
                       "shares_traded": int(shares.replace(",", "")),
                       "security_code": symbol,
                       "source_url": receipt.url, "received_at": receipt.received_at,
                       "source_sha256": receipt.source_sha256, "price_label": "Close/Last"}
    return {day: points[day] for day in days if day in points}


def nasdaq_cash_dividends(raw, receipt, symbol, days, *, cutoff):
    """Read visible cash dividends. General corporate actions need separate evidence."""
    _receipt(raw, receipt, nasdaq_url(symbol, "dividends"))
    if datetime.fromisoformat(receipt.received_at) > datetime.fromisoformat(cutoff):
        raise ValueError("Nasdaq 分红资料在该截点尚不可用")
    dividend_table = _nasdaq_data(raw)["dividends"]
    headers = dividend_table.get("headers")
    if not isinstance(headers, dict) or headers.get("exOrEffDate") != "Ex/EFF Date" or not isinstance(rows := dividend_table["rows"], list):
        raise ValueError("Nasdaq 分红目录缺少可核原列")
    result = []
    for row in rows:
        day = datetime.strptime(row["exOrEffDate"], "%m/%d/%Y").date().isoformat()
        if day in days and row["type"].casefold() == "cash":
            result.append({"ex_date": day, "cash_per_share": _dollars(row["amount"], allow_zero=True),
                           "source_url": receipt.url, "received_at": receipt.received_at})
    return result


def nasdaq_filing_url(symbol):
    if not SAFE_SYMBOL.fullmatch(symbol):
        raise ValueError("美国公告证券标识无效")
    return f"{NASDAQ}/api/company/{quote(symbol)}/sec-filings"


def nasdaq_filing_index(raw, receipt, symbol, start, end):
    """Read Nasdaq's QuoteMedia filing directory as date-only discovery."""
    _receipt(raw, receipt, nasdaq_filing_url(symbol))
    data = _nasdaq_data(raw)
    rows = data["rows"]
    total = data["totalRecords"]
    if (data["symbol"] != NASDAQ_RESPONSE_SYMBOLS.get(symbol, symbol)
            or not isinstance(rows, list) or type(total) is not int or len(rows) > total):
        raise ValueError("Nasdaq 披露目录证券、记录数或结构无效")
    first, last = (stamp.astimezone(ZoneInfo("America/New_York")).date().isoformat() for stamp in (start, end))
    reference_ids, dates, leads = set(), [], []
    for row in rows:
        day = datetime.strptime(row["filed"], "%m/%d/%Y").date().isoformat()
        dates.append(day)
        link = urlsplit(row["view"]["htmlLink"])
        parts = parse_qs(link.query)
        if (link.scheme, link.netloc, link.path) != ("https", "app.quotemedia.com", "/data/downloadFiling"):
            raise ValueError("Nasdaq 披露目录原件地址未识别")
        form = row["formType"]
        ref = parts.get("ref", [""])[0]
        if (not re.fullmatch(r"\d+", ref) or ref in reference_ids or parts.get("symbol") != [symbol]
                or parts.get("dateFiled") != [day] or parts.get("formType") != [form] or not form):
            raise ValueError("Nasdaq 披露记录与该证券、文件种类或日期不符")
        reference_ids.add(ref)
        if first <= day <= last:
            leads.append({"at": day, "precision": "day", "title": f"{row['companyName']} · {form}",
                          "url": link.geturl(), "source_item_id": ref})
    return leads, {"rows_returned": len(rows), "rows_reported": total,
                   "earliest_filing_date": min(dates) if dates else None}

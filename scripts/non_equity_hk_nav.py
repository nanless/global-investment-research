"""核对港元柜台正式每日单位净值，并把估值日和数据接收时刻分开。"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core import http_transport
else:
    from gir_core import http_transport

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_hk_nav")
HK = ZoneInfo("Asia/Hong_Kong")
HKEXNEWS_BASE = "https://www1.hkexnews.hk"
HKEXNEWS_SEARCH_URL = HKEXNEWS_BASE + "/search/titleSearchServlet.do"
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


HKEXNEWS_CODE_TITLE_HINTS: dict[str, dict[str, str]] = {
    "03053": {
        "EN": "CSOP Hong Kong Dollar Money Market",
        "ZH": "南方東英港元貨幣市場",
    },
    "03096": {
        "EN": "CSOP US Dollar Money Market",
        "ZH": "南方東英美元貨幣市場",
    },
}


def hkexnews_nav_search_url(
    code: str,
    *,
    from_date: date,
    to_date: date,
    lang: str = "EN",
    row_range: int = 500,
) -> str:
    """Build official HKEXnews `titleSearchServlet.do` query URL filtered for `code`."""
    digits = re.sub(r"\D", "", str(code or ""))
    if not digits:
        raise ValueError(f"HKEXnews 检索代码无效: {code!r}")
    padded = digits.zfill(5)
    lang_key = "ZH" if str(lang or "EN").strip().upper().startswith("ZH") else "EN"
    title_hint = HKEXNEWS_CODE_TITLE_HINTS.get(padded, {}).get(lang_key)
    if not title_hint:
        title_hint = f"{padded} 資產淨值" if lang_key == "ZH" else f"{padded} Net Asset Value"
    params = urlencode(
        {
            "sortDir": 0,
            "sortByOptions": "DateTime",
            "category": 0,
            "market": "SEHK",
            "stockId": "",
            "documentType": -1,
            "fromDate": from_date.strftime("%Y%m%d"),
            "toDate": to_date.strftime("%Y%m%d"),
            "title": title_hint,
            "searchType": 1,
            "t1code": -2,
            "tierID": 0,
            "lang": lang,
            "rowRange": max(100, int(row_range)),
        }
    )
    return f"{HKEXNEWS_SEARCH_URL}?{params}"


def parse_hkexnews_nav_search_results(raw: bytes | str, code: str) -> list[dict[str, str]]:
    """Parse HKEXnews `titleSearchServlet.do` JSON rows matching `code` and NAV notice titles."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    data = json.loads(text)
    raw_rows = data.get("result")
    rows = json.loads(raw_rows) if isinstance(raw_rows, str) else (raw_rows or [])
    if not isinstance(rows, list):
        raise ValueError("HKEXnews 检索回包格式无效")
    padded = str(code).strip().zfill(5)
    matches: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        codes = set(re.findall(r"(?<!\d)\d{5}(?!\d)", str(row.get("STOCK_CODE") or "")))
        if padded not in codes:
            continue
        title = unescape(str(row.get("TITLE") or "")).strip()
        low = title.lower()
        if not any(kw in low or kw in title for kw in ("net asset value", "nav", "資產淨值", "资产净值")):
            continue
        file_link = str(row.get("FILE_LINK") or "").strip()
        full = urljoin(HKEXNEWS_BASE, file_link)
        parts = urlsplit(full)
        if parts.scheme != "https" or parts.netloc != urlsplit(HKEXNEWS_BASE).netloc:
            continue
        if not parts.path.startswith(("/listedco/listconews/sehk/", "/listedco/listconews/gem/")):
            continue
        matches.append(
            {
                "news_id": str(row.get("NEWS_ID") or "").strip(),
                "date_time": str(row.get("DATE_TIME") or "").strip(),
                "title": title,
                "url": full,
            }
        )
    return matches


def _parse_notice_date(text: str) -> date | None:
    patterns = (
        (r"\b(\d{4}-\d{2}-\d{2})\b", "%Y-%m-%d"),
        (r"\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})\b", "%d %B %Y"),
        (r"\b(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})\b", "%d %b %Y"),
        (r"\b(\d{2}/\d{2}/\d{4})\b", "%d/%m/%Y"),
        (r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", "zh"),
    )
    for pat, fmt in patterns:
        m = re.search(pat, text)
        if not m:
            continue
        if fmt == "zh":
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                continue
        try:
            return datetime.strptime(m.group(1), fmt).date()
        except ValueError:
            continue
    return None


def _extract_pdf_notice_text(raw_pdf: bytes) -> str:
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError as exc:
            raise ValueError(
                "解析 HKEXnews PDF 净值公告需要 PyMuPDF (fitz)，拒绝将二进制 PDF 按 UTF-8 解码"
            ) from exc
    try:
        with fitz.open(stream=raw_pdf, filetype="pdf") as doc:
            return "\n".join(page.get_text("text") for page in doc)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"HKEXnews PDF 净值公告解析失败: {exc}") from exc


def parse_hkexnews_csop_nav_notice(
    code: str,
    notice_text: str | bytes,
    *,
    notice_url: str | None = None,
) -> tuple[date, float, str]:
    """Parse dated HKD-counter official NAV from a CSOP HKEXnews daily NAV notice (`03053`/`03096`)."""
    if code not in KEY_FACTS:
        raise ValueError("HKEXnews 兜底仅适用于受 WAF 拦截的南方东英货币ETF")
    url_is_pdf = bool(
        notice_url and urlsplit(str(notice_url)).path.lower().endswith(".pdf")
    )
    if isinstance(notice_text, (bytes, bytearray)):
        raw_bytes = bytes(notice_text)
        if raw_bytes.lstrip().startswith(b"%PDF-") or url_is_pdf:
            raw_text = _extract_pdf_notice_text(raw_bytes)
        else:
            raw_text = raw_bytes.decode("utf-8", errors="replace")
    else:
        raw_text = str(notice_text)
        if raw_text.lstrip().startswith("%PDF-"):
            raise ValueError("拒绝按文本解析原始 PDF 字节流，请传入二进制 PDF bytes")
    cleaned = plain(raw_text)
    short_code = str(int(code))
    if code not in cleaned and short_code not in cleaned:
        raise ValueError("HKEXnews 公告未标明目标港币柜台代码")
    if not any(tok in cleaned for tok in ("CSOP", "南方東英", "南方东英")):
        raise ValueError("HKEXnews 公告发行人身份与南方东英不符")
    obs_date = _parse_notice_date(cleaned)
    if obs_date is None:
        raise ValueError("HKEXnews 公告缺少明确估值日")

    # Require explicit HKD counter NAV (never substitute USD counter NAV for 03096!)
    nav_patterns = (
        rf"(?:Stock\s*Code\s*[:：]?\s*0?{short_code}[^.\n]{{0,120}}?)(?:HKD|HK\$)\s*([\d,]+(?:\.\d+)?)",
        r"(?:Net\s+Asset\s+Value\s+per\s+Unit|NAV\s+per\s+(?:Unit|Share)|每基金單位資產淨值|每单位资产净值)[^.\n]{0,80}?(?:HKD|HK\$)\s*([\d,]+(?:\.\d+)?)",
        r"(?:HKD\s+Counter|港幣櫃台|港元柜台)[^.\n]{0,80}?(?:HKD|HK\$)\s*([\d,]+(?:\.\d+)?)",
    )
    nav_val: float | None = None
    for pat in nav_patterns:
        m = re.search(pat, cleaned, re.IGNORECASE)
        if m:
            nav_val = nav_value(m.group(1))
            break
    if nav_val is None:
        raise ValueError("HKEXnews 公告未核得明确港元柜台单位净值")
    return (
        obs_date,
        nav_val,
        "港交所披露易(HKEXnews)官方每日单位净值公告港元柜台口径（WAF兜底）。",
    )


def lookup_csop_hkexnews_fallback(
    code: str,
    *,
    as_of: date | None = None,
    fetcher=None,
) -> dict | None:
    """Fallback to official HKEXnews daily NAV notices when CSOP website blocks automated access."""
    if code not in KEY_FACTS:
        return None
    today = as_of or datetime.now(HK).date()
    search_url = hkexnews_nav_search_url(
        code,
        from_date=today - timedelta(days=7),
        to_date=today,
    )
    fetch_fn = fetcher or (
        lambda u: http_transport.fetch_bytes(
            u,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/html,*/*"},
            timeout=15,
            retries=1,
        )
    )
    search_raw = fetch_fn(search_url)
    notices = parse_hkexnews_nav_search_results(search_raw, code)
    if not notices:
        return None
    latest = notices[0]
    notice_raw = fetch_fn(latest["url"])
    stamp = datetime.now(HK)
    day, value, method = parse_hkexnews_csop_nav_notice(
        code, notice_raw, notice_url=latest["url"]
    )
    if day.weekday() >= 5 or stamp < datetime.combine(day, time(16), HK):
        raise ValueError("HKEXnews 净值公告日期未完成或落在周末")
    return {
        "code": code,
        "url": URL[code],
        "identity_url": KEY_FACTS[code],
        "name": LABEL[code] + "管理人港元净值",
        "currency": "HKD",
        "received_at": stamp.isoformat(),
        "response_sha256": sha256(notice_raw).hexdigest(),
        "series": [[day.isoformat(), value]],
        "observation_date": day.isoformat(),
        "method": method,
        "fallback_source": "hkexnews_official_nav_notice",
        "fallback_notice_url": latest["url"],
        "fallback_news_id": latest["news_id"],
    }


def lookup(code, *, fetcher=None, enable_hkexnews_fallback: bool = True):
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
        if fetcher is not None:
            raw = fetcher(URL[code])
        else:
            raw = http_transport.fetch_bytes(
                URL[code],
                headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"},
                timeout=15,
                retries=1,
            )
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
        if enable_hkexnews_fallback and code in KEY_FACTS:
            try:
                fb = lookup_csop_hkexnews_fallback(code, fetcher=fetcher)
                if fb is not None:
                    return fb
            except (ValueError, OSError, HTTPException, KeyError, TypeError, IndexError):
                pass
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


def capture(code, *, root: Path | None = None, fetcher=None):
    from concurrent.futures import ThreadPoolExecutor

    folder = (Path(root) if root is not None else ROOT) / DIR
    folder.mkdir(parents=True, exist_ok=True)
    codes = list(code)
    with ThreadPoolExecutor(max_workers=min(5, max(1, len(codes)))) as pool:
        rows = list(pool.map(lambda c: lookup(c, fetcher=fetcher), codes))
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


def capture_optional(codes=None, *, root: Path | None = None, fetcher=None) -> dict:
    """Optional non-blocking capture helper for HK ETF official NAVs + CSOP HKEXnews fallback."""
    target_codes = list(codes) if codes is not None else list(URL.keys())
    rows = capture(target_codes, root=root, fetcher=fetcher)
    succeeded = [r["code"] for r in rows if r.get("series")]
    failed = {r["code"]: r.get("error", "unavailable") for r in rows if not r.get("series")}
    return {
        "captured_at": datetime.now(HK).isoformat(),
        "codes": target_codes,
        "succeeded": succeeded,
        "failed": failed,
        "rows": rows,
    }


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

"""逐班核对研究池公司的公告索引，保留查询范围、原件地址和未查成的原因。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import random
import re
from threading import Event, Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from . import cn_annual_evidence as cn, equity_annual_evidence as sec
    from .edition_inventory import edition_name, funds, check_capture_window
    from .gir_core.http_transport import (
        DEFAULT_SEC_UA as SEC_USER_AGENT,
        build_ssl_context,
        is_ssl_eof_error,
    )
    from .providers import market_daily_evidence
    from .state_transaction import state_read_lock, state_write_lock, install_locked
else:
    import cn_annual_evidence as cn, equity_annual_evidence as sec
    from edition_inventory import edition_name, funds, check_capture_window
    from gir_core.http_transport import (
        DEFAULT_SEC_UA as SEC_USER_AGENT,
        build_ssl_context,
        is_ssl_eof_error,
    )
    from providers import market_daily_evidence
    from state_transaction import state_read_lock, state_write_lock, install_locked

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/edition_disclosures")
ISSUES = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError)
CST = cn.CST
HKT = ZoneInfo("Asia/Hong_Kong")


def hk_disclosure_scope(start, end):
    """Keep each official day and its own receipt even if the other day fails."""
    first, last = start.astimezone(HKT).date(), end.astimezone(HKT).date()
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]

    def get_day(day):
        url = market_daily_evidence.hkex_index_url(day)
        try:
            raw, receipt = market_daily_evidence.receive(url, timeout=22, max_bytes=3_000_000)
            docs, total = market_daily_evidence.hkex_index_rows(raw, day)
            return {**receipt.as_dict(), "date": day, "row_count": total}, docs, None
        except ISSUES as exc:
            return None, [], f"{day} {type(exc).__name__}: {exc}"[:160]

    rows, receipts, errors = [], [], []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for receipt, documents, issue in pool.map(get_day, days):
            if issue:
                errors.append(issue)
                continue
            receipts.append(receipt)
            rows.extend((code, doc) for code, doc in documents if start < datetime.fromisoformat(doc["at"]) <= end)
    return receipts, rows, errors


def hk_documents(start, end):
    receipts, rows, errors = hk_disclosure_scope(start, end)
    if errors:
        raise ValueError("；".join(errors))
    return [item["url"] for item in receipts], [item["source_sha256"] for item in receipts], rows


def shanghai(code, start, end):
    urls, hashes, entries = [], [], []
    params = dict(
        productId=code,
        beginDate=start.date().isoformat(),
        endDate=(end.date() + timedelta(days=1)).isoformat(),
        isPagination="true",
        reportType="ALL",
        securityType="0101,120100,020100,020200,120200",
    )
    for page in range(1, 101):
        url = (
            "https://query.sse.com.cn/security/stock/queryCompanyBulletin.do?"
            + urlencode({**params, "pageHelp.pageSize": 50, "pageHelp.pageNo": page})
        )
        raw = funds.get(url, referer="https://www.sse.com.cn/")
        data = json.loads(raw)
        if data["productId"] != code:
            raise ValueError("上交所查询代码不符")
        urls.append(url)
        hashes.append(sha256(raw).hexdigest())
        rows = data["result"]
        for row in rows:
            if row["SECURITY_CODE"] != code:
                raise ValueError("上交所返回其他发行人")
            stamp = datetime.fromisoformat(row["ADDDATE"]).replace(tzinfo=CST)
            if start < stamp <= end:
                entries.append(
                    {
                        "at": stamp.isoformat(),
                        "precision": "exchange_index_time",
                        "title": row["TITLE"],
                        "printed_date": row["SSEDATE"],
                        "url": urljoin("https://www.sse.com.cn", row["URL"]),
                    }
                )
        if len(urls) * int(data["pageHelp"]["pageSize"]) >= int(
            data["pageHelp"]["total"]
        ):
            return urls, hashes, entries
    raise ValueError("上交所索引超过分页范围")


def shenzhen(code, start, end):
    url = "https://www.szse.cn/api/disc/announcement/annList"
    params = dict(
        seDate=[start.date().isoformat(), end.date().isoformat()],
        stock=[code],
        pageSize=30,
        pageNum=1,
        channelCode=["listedNotice_disc"],
    )
    hashes, entries = [], []
    for page in range(1, 101):
        params["pageNum"] = page
        raw = funds.get(
            url,
            data=json.dumps(params).encode(),
            referer="https://www.szse.cn/disclosure/listed/notice/index.html",
        )
        hashes.append(sha256(raw).hexdigest())
        data = json.loads(raw)
        for row in data["data"]:
            if code not in row["secCode"]:
                raise ValueError("深交所返回其他发行人")
            stamp = datetime.fromisoformat(row["publishTime"]).replace(tzinfo=CST)
            if start < stamp <= end:
                entries.append(
                    {
                        "at": stamp.isoformat(),
                        "precision": "second",
                        "title": row["title"],
                        "url": urljoin(
                            "https://disc.static.szse.cn", row["attachPath"]
                        ),
                    }
                )
        if page * params["pageSize"] >= int(data["announceCount"]):
            return [url], hashes, entries
    raise ValueError("深交所索引超过分页范围")


def mainland(code, org, start, end):
    params = dict(
        pageNum=1,
        pageSize=30,
        column="szse",
        tabName="fulltext",
        plate="",
        stock=code + "," + org,
        searchkey="",
        category="",
        seDate=start.date().isoformat() + "~" + end.date().isoformat(),
        isHLtitle="false",
        sortName="time",
        sortType="desc",
    )
    entries, hashes, index_urls = [], [], []
    while True:
        raw = cn.request(cn.SEARCH, params)
        data = json.loads(raw)
        if "totalAnnouncement" not in data or "hasMore" not in data:
            raise ValueError("巨潮索引结构变化")
        hashes.append(sha256(raw).hexdigest())
        index_urls.append(cn.SEARCH + "?" + urlencode(params))
        for row in data["announcements"] or []:
            if row["secCode"] != code:
                continue
            day = datetime.fromtimestamp(row["announcementTime"] / 1000, CST).date()
            if start.date() <= day <= end.date():
                entries.append(
                    {
                        "at": day.isoformat(),
                        "precision": "day",
                        "title": unescape(
                            re.sub("<[^>]*>", "", row["announcementTitle"])
                        ),
                        "url": urljoin(
                            "https://static.cninfo.com.cn/", row["adjunctUrl"]
                        ),
                    }
                )
        if not data["hasMore"]:
            return index_urls, hashes, entries
        if params["pageNum"] >= 100:
            raise ValueError("巨潮当日索引截断")
        params["pageNum"] += 1


def usa(code, cik, start, end, fetch):
    url = sec.urls(cik)[0]
    raw = fetch(url)
    doc = json.loads(raw)
    ticker = code.replace(".", "-")
    if int(doc["cik"]) != int(cik) or ticker not in {value.replace(".", "-") for value in doc["tickers"]}:
        raise ValueError("美国证交会发行人编号或证券代码不符")
    recent = doc["filings"]["recent"]
    entries = []
    stamps = [
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        for v in recent["acceptanceDateTime"]
    ]
    if not stamps or min(stamps) > start:
        raise ValueError("SEC索引未覆盖观察窗口起点")
    for i, stamp in enumerate(stamps):
        if start < stamp <= end:
            entries.append(
                {
                    "at": stamp.astimezone(timezone.utc).isoformat(),
                    "precision": "second",
                    "title": recent["form"][i] + " " + recent["primaryDocument"][i],
                    "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                    + recent["accessionNumber"][i].replace("-", "")
                    + "/"
                    + recent["primaryDocument"][i],
                }
            )
    return [url], [sha256(raw).hexdigest()], entries


def _stored_ciks(root, cutoff):
    try:
        snapshot = sec.read_snapshot(root, known_at=cutoff.isoformat()) or {}
    except ISSUES:
        return {}
    results = {}
    for row in snapshot.get("rows", []):
        key = row.get("key") if isinstance(row, dict) else None
        source = row.get("sec") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.startswith("us-stock:") or not isinstance(source, dict):
            continue
        ticker = key.split(":", 1)[1].replace(".", "-")
        cik = source.get("cik")
        symbols, digest = source.get("tickers"), source.get("submissions_sha256")
        if (type(cik) is int and isinstance(symbols, list)
                and ticker in {s.replace(".", "-") for s in symbols if isinstance(s, str)}
                and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)):
            results[ticker] = cik
    return results


_SEC_CIK_RE = re.compile(r"CIK(\d{1,10})\.json", re.IGNORECASE)


def _sec_cik_key(url: str) -> str:
    match = _SEC_CIK_RE.search(url)
    return match.group(1).zfill(10) if match else url


class _UsIndexes:
    """Keep SEC access stops separate from Nasdaq's independently published directory."""

    SEC_MAX_RETRIES = 2
    SEC_403_BREAKER_THRESHOLD = 5
    SEC_BACKOFF_BASE = 0.5

    def __init__(self, identities):
        self.identities = identities
        self.sec_fetch = lambda url: market_daily_evidence.receive(url, timeout=9, max_bytes=2_500_000)[0]
        self.sec_stopped = Event()
        self.sec_lock = Lock()
        self.sec_next = 0.0
        self._sec_consecutive_403_ciks: set[str] = set()
        self.sec_max_retries = self.SEC_MAX_RETRIES
        self.sec_403_breaker_threshold = self.SEC_403_BREAKER_THRESHOLD
        self.sec_backoff_base = self.SEC_BACKOFF_BASE
        self.vendor_stopped = Event()
        self.vendor_lock = Lock()
        self.vendor_next = 0.0
        self.vendor_deadline = None

    def _sec_wait_slot(self):
        with self.sec_lock:
            if self.sec_stopped.is_set():
                raise ValueError(
                    f"已因 SEC 连续 {self.sec_403_breaker_threshold} 个发行人 HTTP 403 熔断停止同源请求"
                )
            now = monotonic()
            scheduled = max(now, self.sec_next)
            wait = scheduled - now
            self.sec_next = scheduled + 0.25
        if wait > 0:
            sleep(wait)
        if self.sec_stopped.is_set():
            raise ValueError(
                f"已因 SEC 连续 {self.sec_403_breaker_threshold} 个发行人 HTTP 403 熔断停止同源请求"
            )

    def _sec_backoff(self, attempt: int, retry_after: str | None = None) -> None:
        base = self.sec_backoff_base
        if base <= 0:
            return
        delay = base * (2 ** attempt) + random.uniform(0.0, base * 0.5)
        if retry_after:
            try:
                ra_val = float(retry_after)
                if 0 < ra_val <= 5.0:
                    delay = max(delay, ra_val)
            except ValueError:
                pass
        sleep(delay)

    def sec_document(self, url):
        cik_key = _sec_cik_key(url)
        max_attempts = 1 + max(0, int(self.sec_max_retries))
        for attempt in range(max_attempts):
            self._sec_wait_slot()
            try:
                body = self.sec_fetch(url)
            except HTTPError as exc:
                if exc.code in (429, 503):
                    if attempt + 1 < max_attempts:
                        retry_after = exc.headers.get("Retry-After") if exc.headers else None
                        self._sec_backoff(attempt, retry_after=retry_after)
                        continue
                    raise
                if exc.code == 403:
                    if attempt + 1 < max_attempts:
                        self._sec_backoff(attempt)
                        continue
                    with self.sec_lock:
                        self._sec_consecutive_403_ciks.add(cik_key)
                        if len(self._sec_consecutive_403_ciks) >= self.sec_403_breaker_threshold:
                            self.sec_stopped.set()
                    raise
                raise
            except Exception as exc:
                if is_ssl_eof_error(exc) and attempt + 1 < max_attempts:
                    self._sec_backoff(attempt)
                    continue
                raise
            with self.sec_lock:
                self._sec_consecutive_403_ciks.clear()
            return body

    def _vendor(self, code, start, end):
        with self.vendor_lock:
            if self.vendor_stopped.is_set():
                raise ValueError("已因 Nasdaq HTTP 403/429 停止同源请求")
            now = monotonic()
            if self.vendor_deadline is None:
                self.vendor_deadline = now + 60
            scheduled = max(now, self.vendor_next)
            if scheduled >= self.vendor_deadline:
                raise TimeoutError("Nasdaq 同批公告目录已达时限")
            if scheduled > now:
                sleep(scheduled - now)
            if self.vendor_stopped.is_set():
                raise ValueError("已因 Nasdaq HTTP 403/429 停止同源请求")
            self.vendor_next = scheduled + 0.55
        try:
            url = market_daily_evidence.nasdaq_filing_url(code)
            remaining = self.vendor_deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Nasdaq 同批公告目录已达时限")
            raw, receipt = market_daily_evidence.receive(url, timeout=min(remaining, 7), max_bytes=500_000)
        except HTTPError as exc:
            if exc.code in (403, 429):
                self.vendor_stopped.set()
            raise
        index_leads, coverage = market_daily_evidence.nasdaq_filing_index(raw, receipt, code, start, end)
        return receipt, index_leads, coverage

    def check(self, code, start, end):
        cik = self.identities.get(code.replace(".", "-"))
        if cik:
            try:
                urls, hashes, docs = usa(code, cik, start, end, self.sec_document)
                return {"status": "checked", "index_urls": urls, "response_hashes": hashes, "documents": docs}
            except ISSUES as exc:
                reason = f"{type(exc).__name__}: {exc}"[:120]
        else:
            reason = "缺少与公开档案相符的SEC证券与发行人编号"
        try:
            symbol = market_daily_evidence.NASDAQ_SYMBOLS.get(code, code)
            receipt, leads, coverage = self._vendor(symbol, start, end)
        except ISSUES as exc:
            raise ValueError(f"{reason}；Nasdaq公网页目录 {type(exc).__name__}: {exc}") from exc
        return {
            "status": "partial", "index_urls": [receipt.url], "response_hashes": [receipt.source_sha256],
            "index_receipts": [receipt.as_dict()], "documents": [],
            "index_leads": [{**lead, "first_seen_at": receipt.received_at} for lead in leads],
            "index_coverage": coverage, "issue": f"{reason}；Nasdaq通过QuoteMedia转载的日期级首屏仅用于发现。",
        }


def _retain_partial_index(previous, new, start, end):
    if not previous or new["status"] == "checked":
        return new
    if new["status"] == "unavailable":
        return {**previous, "retry_issue": new["issue"]}
    if new["key"].startswith("hk-stock:"):
        days = {}
        for row in (previous, new):
            for receipt in row["index_receipts"]:
                day = receipt["date"]
                documents = [doc for doc in row["documents"]
                             if datetime.fromisoformat(doc["at"]).astimezone(HKT).date().isoformat() == day]
                days[day] = receipt, documents
        receipts = [days[day][0] for day in sorted(days)]
        docs = [doc for day in sorted(days) for doc in days[day][1]]
        boundaries = {stamp.astimezone(HKT).date().isoformat() for stamp in (start, end)}
        result = {**new, "index_receipts": receipts, "documents": docs}
        if set(days) == boundaries:
            result["status"] = "checked"
            result.pop("issue", None)
    else:
        receipts = list({(receipt["url"], receipt["source_sha256"]): receipt
                         for row in (new, previous) for receipt in row["index_receipts"]}.values())
        leads = {row["source_item_id"]: row for row in previous["index_leads"]}
        for lead in new["index_leads"]:
            prior = leads.get(lead["source_item_id"])
            if prior and all(prior.get(field) == lead[field] for field in ("url", "at", "title")):
                continue
            leads[lead["source_item_id"]] = lead
        result = {**new, "index_receipts": receipts, "index_leads": list(leads.values())}
    return {**result, "index_urls": [receipt["url"] for receipt in receipts],
            "response_hashes": [receipt["source_sha256"] for receipt in receipts]}


def capture(root, edition, *, retry_missing=False):
    now = datetime.now(CST)
    check_capture_window(edition, now)
    folder = root / DIR / edition
    with state_read_lock(root):
        previous = read(folder) if retry_missing and (folder / "latest.json").is_file() else None
        parent = sha256(sec.encoded(previous)).hexdigest() if previous else None
        if previous and (folder / "revision.json").is_file():
            revision = read(folder, "revision.json")
            if revision.get("window_end") == previous["window_end"]:
                previous = revision
                parent = sha256(sec.encoded(previous)).hexdigest()
    end = datetime.fromisoformat(previous["window_end"]) if previous else now
    start = end - timedelta(hours=24)
    with state_read_lock(root):
        roster = list(
            json.loads((root / "equity/state/deep_dossiers.json").read_bytes())[
                "dossiers"
            ]
        )
    retained = {r["key"]: r for r in previous["rows"] if r["status"] == "checked"} if previous else {}
    prior_partial = {r["key"]: r for r in previous["rows"] if r["status"] == "partial"} if previous else {}
    if previous:
        roster = [r["key"] for r in previous["rows"]]
        if len(retained) == len(roster):
            return previous
    missing = [key for key in roster if key not in retained]

    def attempt(fn):
        try:
            return fn(), None
        except ISSUES as exc:
            return None, f"{type(exc).__name__}: {exc}"[:180]

    china, china_error = (None, None)
    if any(k.startswith("a-share:") and not k.split(":")[1].startswith(("0", "3", "6")) for k in missing):
        china, china_error = attempt(lambda: {
            r["code"]: r["orgId"] for r in json.loads(cn.request(cn.LIST))["stockList"]
        })
    hk, hk_error = attempt(lambda: hk_disclosure_scope(start, end)) if any(k.startswith("hk-stock:") for k in missing) else (None, None)
    us_keys = [key.split(":", 1)[1] for key in missing if key.startswith("us-stock:")]
    us = _UsIndexes(_stored_ciks(root, end) if us_keys else {})
    unmapped = {code.replace(".", "-") for code in us_keys} - us.identities.keys()
    if unmapped:
        def current_ciks():
            raw = us.sec_document(sec.TICKERS)
            return {row["ticker"].replace(".", "-"): row["cik_str"] for row in json.loads(raw).values()
                    if row["ticker"].replace(".", "-") in unmapped and type(row["cik_str"]) is int}

        discovered, _ = attempt(current_ciks)
        us.identities.update(discovered or {})
    if first_cik := next((us.identities[code.replace(".", "-")] for code in us_keys
                          if code.replace(".", "-") in us.identities), None):
        first_url = sec.urls(first_cik)[0]
        first_body, _ = attempt(lambda: us.sec_document(first_url))
        if first_body:
            fetch = us.sec_fetch
            us.sec_fetch = lambda url: first_body if url == first_url else fetch(url)

    def one(key):
        market, code = key.split(":")
        try:
            if market == "a-share" and code.startswith("6"):
                urls, hashes, entries = shanghai(code, start, end)
            elif market == "a-share" and code.startswith(("0", "3")):
                urls, hashes, entries = shenzhen(code, start, end)
            elif market == "a-share":
                if china_error:
                    raise ValueError(china_error)
                urls, hashes, entries = mainland(code, china[code], start, end)
            elif market == "hk-stock":
                if hk_error:
                    raise ValueError(hk_error)
                receipts, all_entries, issues = hk
                if not receipts:
                    raise ValueError("；".join(issues))
                entries = [
                    d for symbol, d in all_entries if symbol == code.split(".")[0]
                ]
                return {
                    "key": key, "status": "partial" if issues else "checked",
                    "index_urls": [source["url"] for source in receipts],
                    "response_hashes": [source["source_sha256"] for source in receipts],
                    "index_receipts": receipts, "documents": entries,
                    **({"issue": "；".join(issues)} if issues else {}),
                }
            else:
                return {"key": key, **us.check(code, start, end)}
            return {
                "key": key,
                "status": "checked",
                "index_urls": urls,
                "response_hashes": hashes,
                "documents": entries,
            }
        except ISSUES as exc:
            return {
                "key": key,
                "status": "unavailable",
                "issue": str(exc)[:180],
                "documents": [],
            }

    with ThreadPoolExecutor(max_workers=8) as workers:
        for result in workers.map(one, missing):
            result["received_at"] = datetime.now(CST).isoformat()
            result = _retain_partial_index(prior_partial.get(result["key"]), result, start, end)
            retained[result["key"]] = result
    rows = [retained[key] for key in roster]
    if not rows:
        raise ValueError("公告核查清单为空")
    packet = {
        "version": 1,
        "edition": edition,
        "window_start": start.isoformat(timespec="seconds"),
        "window_end": end.isoformat(timespec="seconds"),
        "captured_at": datetime.now(CST).isoformat(),
        "time_note": "巨潮按披露日期给候选。Nasdaq转载的日期级首屏作为线索单列。披露时窗缺一段时保留实际收到的段。",
        "rows": rows,
    }
    if parent:
        if datetime.fromisoformat(packet["captured_at"]) <= datetime.fromisoformat(previous["captured_at"]):
            raise ValueError("公告修订收件必须晚于原留存")
        packet["previous_sha256"] = parent
    data = sec.encoded(packet)
    digest = sha256(data).hexdigest()
    folder = root / DIR / edition
    with state_write_lock(root):
        sealed = (root / "equity/state/editorial_forecasts" / edition / "manuscripts.json").is_file()
        pointer = "revision.json" if sealed and previous else "latest.json"
        base = pointer if (folder / pointer).is_file() else "latest.json"
        if previous and json.loads((folder / base).read_bytes())["sha256"] != parent:
            raise ValueError("公告回执已由另一进程更新，请按新回执续查")
        if not previous and (folder / "latest.json").exists() and (sealed or read(folder)["window_end"] >= packet["window_end"]):
            raise ValueError("已有同期或更晚的公告核查")
        install_locked(
            root,
            [
                (folder / (digest + ".json"), data),
                (folder / pointer, sec.encoded({"sha256": digest})),
            ],
        )
    return packet


def read(folder, pointer="latest.json"):
    hash_value = json.loads((folder / pointer).read_bytes())["sha256"]
    return read_digest(folder, hash_value)


def read_as_of(folder, cutoff):
    """Select an intact receipt from the edition's declared lineage at the given instant."""
    if cutoff.utcoffset() is None:
        raise ValueError("公告索引截点缺时区")
    try:
        anchor = json.loads((folder / "latest.json").read_bytes())["sha256"]
    except ISSUES:
        return None
    candidates = []
    for pointer in ("latest.json", "revision.json"):
        try:
            digest = anchor if pointer == "latest.json" else json.loads((folder / pointer).read_bytes())["sha256"]
            packet = read_digest(folder, digest)
            visited = {digest}
            captured = datetime.fromisoformat(packet["captured_at"])
            selected = (captured, digest, packet) if captured <= cutoff else None
            while (selected is None or (pointer == "revision.json" and digest != anchor)) and (parent := packet.get("previous_sha256")):
                if parent in visited:
                    raise ValueError("公告索引的父版本重复")
                visited.add(parent)
                older = read_digest(folder, parent)
                instant = datetime.fromisoformat(older["captured_at"])
                if instant >= captured or any(older[key] != packet[key] for key in ("window_start", "window_end")):
                    raise ValueError("公告索引父版本的时点或查找范围不符")
                digest, packet, captured = parent, older, instant
                if selected is None and captured <= cutoff:
                    selected = (captured, digest, packet)
            if selected is not None and (pointer == "latest.json" or anchor in visited):
                candidates.append(selected)
        except ISSUES:
            continue
    if candidates:
        _, digest, packet = max(candidates, key=lambda selected: selected[:2])
        return digest, packet
    return None


def read_digest(folder, hash_value):
    if not re.fullmatch("[0-9a-f]{64}", hash_value):
        raise ValueError("公告索引摘要无效")
    raw = (folder / (hash_value + ".json")).read_bytes()
    if sha256(raw).hexdigest() != hash_value:
        raise ValueError("公告索引文件已改变")
    data = json.loads(raw)
    if data["edition"] != folder.name or len({r["key"] for r in data["rows"]}) != len(
        data["rows"]
    ):
        raise ValueError("公告核查期号或证券代码不符")
    start = datetime.fromisoformat(data["window_start"])
    end = datetime.fromisoformat(data["window_end"])
    captured = datetime.fromisoformat(data["captured_at"])
    check_capture_window(folder.name, end)
    if (
        captured.tzinfo is None
        or end > captured
        or end - start != timedelta(hours=24)
        or not data["rows"]
    ):
        raise ValueError("公告核查时间范围无效")
    for row in data["rows"]:
        if row["status"] == "unavailable":
            if row["documents"] or not row.get("issue"):
                raise ValueError("未取得索引时必须保留原因")
            continue
        if (
            row["status"] not in {"checked", "partial"}
            or not row["index_urls"]
            or not row["response_hashes"]
        ):
            raise ValueError("公告缺少官方索引凭证")
        if row["status"] == "partial" and (not row.get("issue") or not row.get("index_receipts")):
            raise ValueError("部分公告索引缺少实际收件或待核原因")
        receipts = row.get("index_receipts")
        if receipts:
            matched = [(receipt["url"], receipt["source_sha256"]) for receipt in receipts]
            if (len(row["index_urls"]) != len(row["response_hashes"])
                    or matched != list(zip(row["index_urls"], row["response_hashes"]))
                    or len(set(matched)) != len(receipts)):
                raise ValueError("每件公告索引须对应其自身地址和原件摘要")
            for receipt in receipts:
                stamp = datetime.fromisoformat(receipt["received_at"])
                if (stamp.tzinfo is None or not end <= stamp <= captured
                        or not re.fullmatch(r"[a-f0-9]{64}", receipt["source_sha256"])
                        or type(receipt["byte_length"]) is not int or receipt["byte_length"] <= 0):
                    raise ValueError("公告来源收件不在本次确切范围")
            if row["key"].startswith("hk-stock:"):
                covered = {receipt["date"] for receipt in receipts}
                first, last = (value.astimezone(HKT).date().isoformat() for value in (start, end))
                if (not covered.issubset({first, last}) or (covered == {first, last}) != (row["status"] == "checked")
                        or len(covered) != len(receipts)
                        or any(market_daily_evidence.hkex_index_url(receipt["date"]) != receipt["url"]
                               or type(receipt["row_count"]) is not int or receipt["row_count"] < 0 for receipt in receipts)):
                    raise ValueError("港交所逐日索引收件与覆盖声明不符")
        for record in row["documents"]:
            if record["precision"] == "day":
                valid = (
                    start.date().isoformat() <= record["at"] <= end.date().isoformat()
                )
            else:
                moment = datetime.fromisoformat(record["at"])
                valid = moment.tzinfo is not None and start < moment <= end
            if not valid or not record["url"].startswith("https://"):
                raise ValueError("公告超出声明的查询范围，或缺少原件")
        if "index_leads" in row:
            if row["status"] != "partial" or not row["key"].startswith("us-stock:") or row["documents"]:
                raise ValueError("第三方公告索引线索不得混作已核SEC原件")
            ticker = row["key"].split(":", 1)[1]
            symbol = market_daily_evidence.NASDAQ_SYMBOLS.get(ticker, ticker)
            if set(row["index_urls"]) != {market_daily_evidence.nasdaq_filing_url(symbol)}:
                raise ValueError("第三方公告索引与登记证券不符")
            zone = ZoneInfo("America/New_York")
            first, last = (time.astimezone(zone).date().isoformat() for time in (start, end))
            for lead in row["index_leads"]:
                if (lead["precision"] != "day" or not first <= lead["at"] <= last
                        or urlsplit(lead["url"]).netloc != "app.quotemedia.com"
                        or urlsplit(lead["url"]).scheme != "https"
                        or ("first_seen_at" in lead and lead["first_seen_at"] not in {
                            receipt["received_at"] for receipt in receipts
                        })):
                    raise ValueError("第三方公告线索日期或来源有误")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["capture", "check"])
    parser.add_argument("--edition", required=True)
    parser.add_argument("--retry-missing", action="store_true")
    args = parser.parse_args()
    edition = edition_name(args.edition)
    if args.action == "capture":
        data = capture(ROOT, edition, retry_missing=args.retry_missing)
    else:
        with state_read_lock(ROOT):
            data = read(ROOT / DIR / edition)
    print(
        edition,
        data["window_end"],
        "已核发行人",
        sum(r["status"] == "checked" for r in data["rows"]),
        "部分索引",
        sum(r["status"] == "partial" for r in data["rows"]),
        "研究池",
        len(data["rows"]),
        "公告索引记录数",
        sum(len(r["documents"]) for r in data["rows"]),
    )
    if not any(r["status"] == "checked" for r in data["rows"]):
        raise SystemExit("所有发行人索引暂不可得，已留存失败回执，可按原窗口续查。")


if __name__ == "__main__":
    main()

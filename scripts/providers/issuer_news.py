"""Read public, identity-scoped exchange and regulator disclosure indexes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from html import unescape
import json
import re
from time import monotonic
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

try:
    from ..gir_core.http_transport import (
        build_headers,
        read_request,
    )
except ImportError:  # pragma: no cover
    from pathlib import Path
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gir_core.http_transport import (
        build_headers,
        read_request,
    )

CN = ZoneInfo("Asia/Shanghai")
HK = ZoneInfo("Asia/Hong_Kong")
JP = ZoneInfo("Asia/Tokyo")
TW = ZoneInfo("Asia/Taipei")
SSE = "https://query.sse.com.cn/"
HKEX = "https://www1.hkexnews.hk/"
HKEX_IDENTITIES = HKEX + "search/prefix.do"
TDNET = "https://www.release.tdnet.info/inbs/"
TWSE = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
CHINAAMC = "https://www.chinaamc.com/product/publishGgList.do"
SEC = "https://data.sec.gov/submissions/"
CNINFO_ROSTER = "https://www.cninfo.com.cn/new/data/szse_stock.json"
CNINFO_QUERY = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
CNS = "https://static.cninfo.com.cn/"
ISSUES = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError)
TARGETS = {
    "sse_stock": (r"6[0-9]{5}", "a_share", "companies"),
    "sse_fund": (r"5[0-9]{5}", "a_share", "funds"),
    "bse_stock": (r"[489][0-9]{5}", "a_share", "companies"),
    "hkex_stock": (r"[0-9]{5}", "hk_stock", "companies"),
    "hkex_fund": (r"[0-9]{5}", "hk_stock", "funds"),
    "us_stock": (r"[A-Z][A-Z0-9.-]{0,11}@[0-9]{10}", "us_stock", "companies"),
    "us_fund": (r"[A-Z][A-Z0-9.-]{0,11}@[0-9]{10}", "us_stock", "funds"),
    "jp_stock": (r"[0-9A-Z]{5}", "global_satellite", "companies"),
    "jp_fund": (r"[0-9A-Z]{5}", "global_satellite", "funds"),
    "twse_stock": (r"[0-9]{4}", "global_satellite", "companies"),
    "chinaamc_fund": (r"513300", "a_share", "funds"),
}
SOURCES = {
    "sse_stock": (SSE + "security/stock/queryCompanyBulletin.do", "www.sse.com.cn"),
    "sse_fund": (SSE + "commonQuery.do", "www.sse.com.cn"),
    "bse_stock": (CNINFO_QUERY, "static.cninfo.com.cn"),
    "hkex_stock": (HKEX + "search/titleSearchServlet.do", "www1.hkexnews.hk"),
    "hkex_fund": (HKEX + "search/titleSearchServlet.do", "www1.hkexnews.hk"),
    "us_stock": (SEC, "www.sec.gov"), "us_fund": (SEC, "www.sec.gov"),
    "jp_stock": (TDNET, "www.release.tdnet.info"), "jp_fund": (TDNET, "www.release.tdnet.info"),
    "twse_stock": (TWSE, "openapi.twse.com.tw"),
    "chinaamc_fund": (CHINAAMC, "www.chinaamc.com"),
}


def target(name):
    family, _, code = name.partition(":")
    spec = TARGETS.get(family)
    return (family, code) if spec and re.fullmatch(spec[0], code) else None


def source_topics(name):
    return TARGETS[target(name)[0]][1:]


def header_url(name):
    return SOURCES[target(name)[0]][0]


def source_host(name):
    return SOURCES[target(name)[0]][1]


def window_precision(name):
    return "day" if target(name)[0] in ("sse_stock", "sse_fund", "bse_stock", "chinaamc_fund") else "timestamp"


@dataclass(frozen=True)
class Lead:
    title: str
    url: str
    listed_at: datetime
    identity: str
    date_only: bool = False


@dataclass
class Search:
    family: str
    code: str
    start: datetime
    end: datetime
    remaining_until: float
    documents: list[Lead] = field(default_factory=list)
    receipts: list[dict] = field(default_factory=list)
    complete: bool = True
    issue: str | None = None

    def failed(self, error):
        if self.issue is None:
            self.issue = f"{type(error).__name__}: {error}"
        self.complete = False

    def put(self, title, url, when, identity, date_only=False):
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.hostname != SOURCES[self.family][1]
                or parts.username is not None or parts.port not in (None, 443)
                or not parts.path.strip("/") or not isinstance(title, str) or not title.strip()):
            raise ValueError("公告原件路径、发布方或题名无效")
        if date_only:
            eligible = self.start.astimezone(when.tzinfo).date() <= when.date() <= self.end.astimezone(when.tzinfo).date()
        else:
            eligible = self.start < when <= self.end
        if eligible:
            self.documents.append(Lead(unescape(title.strip()), url, when, str(identity), date_only))

    def load(self, url, *, data=None, referer=None, request_cap=4):
        remaining = self.remaining_until - monotonic()
        if remaining <= 0:
            raise TimeoutError("证券公告源已达请求期限")
        extra = {"Accept": "*/*"}
        if data is not None:
            extra["Content-Type"] = "application/x-www-form-urlencoded"
        if referer is not None:
            extra["Referer"] = referer
        headers = build_headers(url, extra)
        req = Request(url, data=data, headers=headers)
        raw = read_request(
            req,
            timeout=min(request_cap, remaining),
            max_bytes=2_500_000,
            follow_redirects=False,
            require_exact_url=True,
            exact_url_error="公告索引重定向到未核实地址",
            empty_error="公告索引响应为空或超出范围",
            oversize_error="公告索引响应为空或超出范围",
            opener=urlopen,
        )
        receipt = {"url": url, "sha256": sha256(raw).hexdigest()}
        if data is not None:
            receipt["request_sha256"] = sha256(data).hexdigest()
        self.receipts.append(receipt)
        return raw

    def dates(self, zone, max_days=3):
        low, high = self.start.astimezone(zone).date(), self.end.astimezone(zone).date()
        earliest = high - timedelta(days=max_days - 1)
        if low < earliest:
            self.complete = False
        days = [high - timedelta(days=i) for i in range((high - max(low, earliest)).days + 1)]
        # Just after midnight, try the last populated day before the new day.
        if len(days) > 1 and self.end.astimezone(zone).hour < 6:
            days[0], days[1] = days[1], days[0]
        return days


def _page_rows(rows, total, limit):
    if type(total) is not int and not (isinstance(total, str) and re.fullmatch(r"[0-9]+", total)):
        raise ValueError("公告页计数未给出整数")
    total = int(total)
    if not isinstance(rows, list) or total < 0 or len(rows) != min(total, limit):
        raise ValueError("公告页行数或计数不符")
    return rows, len(rows) == total


def _require_unique(rows, key):
    keys = [row[key] for row in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("公告索引出现重复原件")


def _day(value, zone):
    return datetime.combine(date.fromisoformat(value), time.min, zone)


def _shanghai(search):
    fund = search.family == "sse_fund"
    low, high = search.start.astimezone(CN).date(), search.end.astimezone(CN).date()
    params = {"isPagination": "true", "pageHelp.pageSize": 25, "pageHelp.pageNo": 1,
              "pageHelp.beginPage": 1, "pageHelp.endPage": 1, "pageHelp.cacheSize": 1}
    if fund:
        params.update(sqlId="COMMON_PL_JJXX_JJGG_NEW_L", type="inParams", SECURITY_CODE=search.code,
                      START_DATE=low.isoformat(), END_DATE=high.isoformat(), DATE_DESC=1, TITLE="",
                      BULLETIN_TYPE="reits01,fund01,reits02,fund02,reits03,fund03,reits04,fund04,reits05,fund05,reits06,fund06")
    else:
        params.update(productId=search.code, beginDate=low.isoformat(),
                      endDate=(high + timedelta(days=1)).isoformat(), reportType="ALL",
                      securityType="0101,120100,020100,020200,120200")
    latest_index_day = high if fund else high + timedelta(days=1)
    url = SOURCES[search.family][0] + "?" + urlencode(params)
    raw = json.loads(search.load(url, referer="https://www.sse.com.cn/"))
    if not fund and raw.get("productId") != search.code:
        raise ValueError("上交所返回的证券与请求不符")
    if fund and raw.get("sqlId") != params["sqlId"]:
        raise ValueError("上交所返回其他查询目录")
    rows, search.complete = _page_rows(raw["result"], raw["pageHelp"]["total"], 25)
    _require_unique(rows, "URL")
    for row in rows:
        if row["SECURITY_CODE"] != search.code:
            raise ValueError("上交所公告属于其他证券")
        title, path = row["TITLE"], row["URL"]
        # SSEDATE is the printed/listed day, not a minute-level publication clock.
        day = _day(row["SSEDATE"], CN)
        if not low <= day.date() <= latest_index_day:
            raise ValueError("上交所公告日期超出索引范围")
        area = "fund/announcement" if fund else "listedinfo/announcement"
        expected = rf"/disclosure/{area}/c/new/{day:%Y-%m-%d}/{search.code}_{day:%Y%m%d}_[A-Z0-9]+\.pdf"
        if not re.fullmatch(expected, path, flags=re.I):
            raise ValueError("上交所公告原件路径未绑定证券及所列日期")
        search.put(title, urljoin("https://www.sse.com.cn", path), day, path, True)


def _beijing(search):
    registry = json.loads(search.load(CNINFO_ROSTER))["stockList"]
    matches = {row["orgId"] for row in registry if row["code"] == search.code}
    if len(matches) != 1:
        raise ValueError("巨潮登记未能唯一确认北交所证券")
    org, = matches
    low, high = search.start.astimezone(CN).date(), search.end.astimezone(CN).date()
    params = {"pageNum": 1, "pageSize": 30, "column": "szse", "tabName": "fulltext", "stock": f"{search.code},{org}",
              "searchkey": "", "category": "", "seDate": f"{low}~{high}", "isHLtitle": "false",
              "sortName": "time", "sortType": "desc"}
    doc = json.loads(search.load(CNINFO_QUERY, data=urlencode(params).encode(), referer="https://www.cninfo.com.cn/"))
    rows, search.complete = _page_rows(doc["announcements"] or [], doc["totalAnnouncement"], 30)
    search.complete = search.complete and doc["hasMore"] is False
    _require_unique(rows, "announcementId")
    for row in rows:
        if row["secCode"] != search.code or row["orgId"] != org or row["pageColumn"] != "BJS":
            raise ValueError("北交所公告身份不符")
        day = datetime.fromtimestamp(row["announcementTime"] / 1000, CN).date()
        if not low <= day <= high:
            raise ValueError("北交所公告日期超出索引范围")
        title = re.sub(r"<[^>]*>", "", row["announcementTitle"])
        identity, path = row["announcementId"], row["adjunctUrl"]
        if not re.fullmatch(r"\d+", identity) or not re.fullmatch(rf"finalpage/{day}/{identity}\.pdf", path, re.I):
            raise ValueError("北交所原件路径与登记行不符")
        search.put(title, urljoin(CNS, path), datetime.combine(day, time.min, CN), identity, True)


def _hong_kong(search):
    identity_query = urlencode({"lang": "ZH", "type": "A", "name": search.code, "market": "SEHK",
                                "callback": "callback"})
    payload = search.load(f"{HKEX_IDENTITIES}?{identity_query}", request_cap=5).decode("utf-8-sig").strip()
    wrapper = re.fullmatch(r"callback\((.*)\);", payload, re.S)
    if not wrapper:
        raise ValueError("港交所证券编号索引格式不符")
    selected = [row["stockId"] for row in json.loads(wrapper[1])["stockInfo"] if row["code"] == search.code]
    if len(selected) != 1 or type(selected[0]) is not int or selected[0] <= 0:
        raise ValueError("港交所未能唯一确认该活跃证券")
    days = search.dates(HK)
    from_day, to_day = min(days), max(days)
    query = dict(sortDir=0, sortByOptions="DateTime", category=0, market="SEHK", stockId=selected[0],
                 documentType=-1, fromDate=from_day.strftime("%Y%m%d"), toDate=to_day.strftime("%Y%m%d"), title="",
                 searchType=1, tierID=0, lang="ZH", rowRange=10000)
    url = SOURCES[search.family][0] + "?" + urlencode(query)
    doc = json.loads(search.load(url, request_cap=5))
    rows, full = _page_rows(json.loads(doc["result"]), doc["recordCnt"], 10000)
    _require_unique(rows, "NEWS_ID")
    search.complete = search.complete and full and doc["hasNextRow"] is False
    for row in rows:
        if search.code not in re.findall(r"(?<!\d)\d{5}(?!\d)", row["STOCK_CODE"]):
            raise ValueError("港交所返回其他证券")
        moment = datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M").replace(tzinfo=HK)
        if not from_day <= moment.date() <= to_day:
            raise ValueError("港交所公告返回其他日期")
        path = row["FILE_LINK"]
        if not re.fullmatch(r"/listedco/listconews/sehk/\d{4}/\d{4}/[A-Za-z0-9_.-]+\.(?:pdf|xlsx?|docx?|html?)", path, re.I):
            raise ValueError("港交所条目缺少已知类型的公告原件路径")
        search.put(row["TITLE"], urljoin(HKEX, path), moment, row["NEWS_ID"])


def _american(search):
    ticker, cik = search.code.split("@")
    doc = json.loads(search.load(f"{SEC}CIK{cik}.json"))
    tickers = set(doc["tickers"])
    if int(doc["cik"]) != int(cik) or ticker not in tickers:
        raise ValueError("美国证交会发行人编号或证券代码不符")
    if search.family == "us_fund" and tickers != {ticker}:
        raise ValueError("基金申报人为多份额实体，需要单独的份额级证据")
    latest = doc["filings"]["recent"]
    fields = ("acceptanceDateTime", "accessionNumber", "primaryDocument", "form")
    columns = [list(latest[key]) for key in fields]
    if len({len(col) for col in columns}) != 1:
        raise ValueError("美国证交会披露索引列长度不一致")
    earliest = None
    seen = set()
    for stamp, accession, document, form in zip(*columns):
        iso_stamp = stamp[:-1] + "+00:00" if isinstance(stamp, str) and stamp.endswith("Z") else stamp
        moment = datetime.fromisoformat(iso_stamp)
        if moment.utcoffset() is None or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or accession in seen:
            raise ValueError("美国证交会披露时间或申报编号异常")
        seen.add(accession)
        earliest = moment if earliest is None else min(earliest, moment)
        if not search.start < moment <= search.end:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", document) or document.startswith("/") or ".." in document.split("/"):
            raise ValueError("美国证交会披露原件路径异常")
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"
        search.put(f'{doc["name"]} · {form} · {document}', url, moment, accession)
    search.complete = not doc["filings"]["files"] or (earliest is not None and earliest <= search.start)


def _japan(search):
    for day in search.dates(JP):
        try:
            _japan_day(search, day)
        except ISSUES as error:
            search.failed(error)


def _japan_day(search, day):
    seen = set()
    total = None
    for page in range(1, 4):
        url = f"{TDNET}I_list_{page:03d}_{day:%Y%m%d}.html"
        text = search.load(url, request_cap=2).decode("utf-8")
        header = re.search(r"(\d+)～(\d+)件\s*(?:&nbsp;|\xa0)*\s*/\s*(?:&nbsp;|\xa0)*\s*全(\d+)件", text)
        if not header or f"{day:%Y年%m月%d日}" not in text:
            raise ValueError("东京交易所无可核的该日披露目录分页")
        first, last, count = map(int, header.groups())
        cells = re.findall(r'<td[^>]*class="[^"]*\bkjTime"[^>]*>(.*?)</td>\s*'
                           r'<td[^>]*class="[^"]*\bkjCode"[^>]*>(.*?)</td>\s*'
                           r'<td[^>]*class="[^"]*\bkjName"[^>]*>(.*?)</td>\s*'
                           r'<td[^>]*class="[^"]*\bkjTitle"[^>]*>(.*?)</td>', text, re.S)
        if first != len(seen) + 1 or len(cells) != last - first + 1 or (total is not None and total != count):
            raise ValueError("东京交易所公告分页计数不符")
        total = count
        matches = []
        for clock, code, issuer, body in cells:
            match = re.search(r'<a\s+href="(\d{18}\.pdf)"[^>]*>(.*?)</a>', body, re.S)
            if not match or match[1] in seen:
                raise ValueError("东京交易所公告原件缺少唯一编号")
            seen.add(match[1])
            if code.strip() == search.code:
                moment = datetime.combine(day, time.fromisoformat(clock.strip()), JP)
                plain = " ".join(unescape(re.sub(r"<[^>]*>", "", match[2])).split())
                matches.append((f"{issuer.strip()} · {plain}", TDNET + match[1], moment, match[1]))
        for match in matches:
            search.put(*match)
        if last == count:
            break
    else:
        search.complete = False


def _taiwan(search):
    rows = json.loads(search.load(TWSE))
    if not isinstance(rows, list) or not rows:
        raise ValueError("台证所当期重大讯息快照缺少有效清单")
    search.complete = False  # The open-data endpoint is a rolling snapshot, not a dated query.
    for row in rows:
        if row["公司代號"] != search.code:
            continue
        local_date = row["發言日期"]
        clock = str(row["發言時間"]).zfill(6)
        if not re.fullmatch(r"\d{7}", local_date) or not re.fullmatch(r"\d{6}", clock):
            raise ValueError("台证所重大讯息日期或时刻无效")
        d = date(int(local_date[:3]) + 1911, int(local_date[3:5]), int(local_date[5:]))
        moment = datetime.combine(d, time(int(clock[:2]), int(clock[2:4]), int(clock[4:])), TW)
        title = row["主旨 "]
        identity = sha256(f"{search.code}:{moment.isoformat()}:{title}".encode()).hexdigest()
        search.put(f'{row["公司名稱"]} · {title}', TWSE, moment, identity)


def _chinaamc(search):
    url = CHINAAMC + "?" + urlencode({"fundcode": search.code})
    page = search.load(url).decode("utf-8")
    if not re.search(r'\bname="fundcode"\s+value="' + search.code + '"', page):
        raise ValueError("华夏基金管理人目录回显的基金份额不符")
    rows = re.findall(r'<div class="item"><a\b[^>]*\bhref="(\.\./c/(\d{4}-\d\d-\d\d)/\d+\.shtml)"[^>]*>'
                      r'(.*?)</a></div>\s*<div class="item">(\d{4}-\d\d-\d\d)</div>', page, re.S)
    if not rows or len(rows) != page.count('class="li middle-box"') or len({row[0] for row in rows}) != len(rows):
        raise ValueError("华夏基金目录行数或原件编号不符")
    for link, path_day, title, displayed_day in rows:
        if path_day != displayed_day:
            raise ValueError("华夏基金公告路径与展示日期不一致")
        search.put(title, urljoin(url, link), _day(displayed_day, CN), link, True)
    search.complete = False  # The first page is a recent listing, not a bounded date query.


ROUTES = {"sse_stock": _shanghai, "sse_fund": _shanghai, "bse_stock": _beijing, "hkex_stock": _hong_kong,
          "hkex_fund": _hong_kong, "us_stock": _american, "us_fund": _american, "jp_stock": _japan,
          "jp_fund": _japan, "twse_stock": _taiwan, "chinaamc_fund": _chinaamc}


def query(name, since, started, timeout):
    family, code = target(name)
    search = Search(family, code, since or started - timedelta(days=1), started, monotonic() + timeout)
    try:
        ROUTES[family](search)
    except ISSUES as error:
        search.documents.clear()
        search.failed(error)
    return search.documents, search.receipts, search.complete and since is not None, search.issue

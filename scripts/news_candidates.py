"""Discover dated editorial leads and record the limits of each source search."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial
import gzip
from io import BytesIO
from hashlib import sha256
from html import unescape
from http.client import HTTPException
import json
from pathlib import Path
from queue import Empty, Queue
import re
import ssl
from threading import Lock, Thread
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

if __package__:
    from . import edition_disclosures, realtime_monitor
    from .gir_core.events import cutoff_time, rbi_release_id, source_document_url
    from .gir_core.http_transport import (
        build_headers,
        build_ssl_context,
        call_opener,
        curl_read,
        is_sec_host,
        read_request,
        should_curl_fallback,
    )
    from .providers import issuer_news
    from .realtime_monitor import FEED_SOURCES, RESEARCH_FEED_SOURCES, USER_AGENT, NewsItem, news_item_digest, parse_rss_xml, poll_all_feeds
    from .source_links import is_https_source
else:
    import edition_disclosures
    import realtime_monitor
    from gir_core.events import cutoff_time, rbi_release_id, source_document_url
    from gir_core.http_transport import (
        build_headers,
        build_ssl_context,
        call_opener,
        curl_read,
        is_sec_host,
        read_request,
        should_curl_fallback,
    )
    from providers import issuer_news
    from realtime_monitor import FEED_SOURCES, RESEARCH_FEED_SOURCES, USER_AGENT, NewsItem, news_item_digest, parse_rss_xml, poll_all_feeds
    from source_links import is_https_source

TOPIC_LIMITS = {
    "a_share": "沪深北各上市证券完整公告及停复牌仍需逐只核对",
    "hk_stock": "披露易全部公司和港股基金文件仍需逐只核对",
    "us_stock": "逐股上市公司和发行人披露需要核对对应证券及原文",
    "global_satellite": "各地区央行、统计机构、交易所及地方语言来源尚需逐市核对",
    "sectors": "行业和产业链事件需按具体行业及影响品种查证",
    "companies": "公司集合未遍历，公告附件和商业合同需单独核对",
    "funds": "逐基金净值、申赎、代销限额及盘中交易状态需回管理人",
    "rates": "逐市场官曲、债券事件与发行结果需核对应期限和发布时点",
    "fx": "汇率交易、外汇管理和资金流需核币种及其原始出处",
    "gold": "定盘、库存、供需和持仓须另查对应数据发布",
    "commodities": "逐品种供需、交割及交易所公告需按具体合约补查",
    "macro": "官方统计发布时间、观测期和修订需核对原表",
    "politics": "制裁、外交及突发事件的事实与生效时间须查原件",
    "channels": "银行、保险、信托等渠道的客户适当性和合同需单独核对",
}
FEED_TOPICS = {
    "wscn_ashare": ("a_share", "sectors"), "wscn_hk": ("hk_stock", "sectors"), "wscn_us": ("us_stock", "sectors"),
    "em_top": ("a_share", "macro"), "em_724": ("a_share", "sectors"), "ths_724": ("a_share", "sectors"),
    "gov_yaowen": ("politics", "macro"), "gov_zhengce": ("politics", "macro", "channels"),
    "csrc_json": ("a_share", "funds", "channels"), "pbc_omo": ("rates", "macro"),
    "pbc_news": ("macro", "rates", "fx"), "mof_news": ("macro", "rates"),
    "hkma_rss": ("hk_stock", "rates", "fx", "channels"), "hkex_rss": ("hk_stock", "funds"),
    "sfc_rss": ("hk_stock", "funds", "channels"), "fed_press": ("us_stock", "rates", "macro"),
    "fed_monetary": ("rates", "macro"), "bea_releases": ("us_stock", "macro", "sectors"),
    "eia_today": ("commodities", "sectors"), "sec_rss": ("us_stock", "funds", "channels"),
    "whitehouse_rss": ("politics", "macro"), "ecb_rss": ("global_satellite", "macro", "rates", "fx"),
    "boj_rss": ("global_satellite", "macro", "rates", "fx"), "boe_rss": ("global_satellite", "macro", "rates", "fx"),
    "cnbc_econ": ("us_stock", "macro"), "cnbc_pol": ("politics", "us_stock"),
    "bis_press": ("macro", "rates", "fx"), "boe_stats": ("global_satellite", "macro", "rates"),
}


@dataclass(frozen=True)
class SearchSource:
    method: str
    url: str
    topics: tuple[str, ...]
    document_path: str = ""
    official: bool = True


REGISTER = "https://www.federalregister.gov/api/v1/documents.json"
RBI_PRESS = "https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx"
RBI_POLICY_INDEX = "https://rbi.org.in/SCRIPTS/Annualpolicy.aspx"
EIA_GAS_STORAGE = "https://ir.eia.gov/ngs/ngs.html"
UOB_DAILY_DIGEST = "https://www.uobgroup.com/assets/web-resources/research/csv/archive/todays-focus/csv/daily-digest.csv"
SZSE_LIST = "https://www.szse.cn/api/disc/announcement/annList"
SZSE_ATTACH = "https://disc.static.szse.cn"
FOCUS_TYPES = {"szse_stock": ("listedNotice_disc", "companies"), "szse_fund": ("etfNotice_disc", "funds")}
_FOCUS = re.compile(r"(szse_stock|szse_fund):([0-9]{6})")
CYBER_REVIEW_TOPICS = ("politics", "sectors", "companies", "a_share", "hk_stock", "us_stock", "gold")
PUBLIC_SEARCHES = {
    "cisa_news": SearchSource("notice_index", "https://www.cisa.gov/news-events/news", CYBER_REVIEW_TOPICS,
                              r"/news-events/news/[a-z0-9-]+/?"),
    "openai_security": SearchSource("feed", "https://openai.com/news/rss.xml", CYBER_REVIEW_TOPICS),
    "nbs_releases": SearchSource("notice_index", "https://www.stats.gov.cn/sj/zxfb/", ("a_share", "macro", "sectors"), r"/sj/zxfb/\d{6}/t\d+_\d+\.html"),
    "sge_notices": SearchSource("notice_index", "https://www.sge.com.cn/jjsnotice", ("gold", "commodities"), r"/jjsnotice/\d{8}"),
    "shfe_notices": SearchSource("notice_index", "https://www.shfe.com.cn/publicnotice/notice/", ("gold", "commodities", "sectors"), r"/publicnotice/notice/\d{6}/t\d+_\d+\.html"),
    "sse_fund_notices": SearchSource("notice_index", "https://etf.sse.com.cn/disclosure/", ("a_share", "funds", "channels"), r"/disclosure/ssenotice/c/c_\d{8}_\d+\.shtml"),
    "ofac_actions": SearchSource("notice_index", "https://ofac.treasury.gov/recent-actions", ("politics", "fx", "rates", "commodities"), r"/recent-actions/\d{8}"),
    "safe_fx_notices": SearchSource("notice_index", "https://www.safe.gov.cn/safe/whxw/index.html", ("a_share", "fx", "macro", "channels"), r"/safe/\d{4}/\d{4}/\d+\.html"),
    "rbi_releases": SearchSource("notice_index", RBI_PRESS, ("global_satellite", "macro", "rates", "fx")),
    "eia_weekly_gas_storage": SearchSource("release_document", EIA_GAS_STORAGE, ("commodities", "sectors", "macro")),
    "uob_macro_research": SearchSource("research_index", UOB_DAILY_DIGEST, ("global_satellite", "macro", "rates", "fx"),
                                       official=False),
    "uk_fca_news": SearchSource("feed", "https://www.fca.org.uk/news/rss.xml", ("global_satellite", "funds", "channels")),
    "uk_treasury_news": SearchSource("feed", "https://www.gov.uk/government/organisations/hm-treasury.atom", ("global_satellite", "macro", "rates", "politics")),
    "bls_latest": SearchSource("feed", "https://www.bls.gov/feed/bls_latest.rss", ("us_stock", "macro")),
    "sec_current_8k": SearchSource("feed", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&owner=exclude&count=40&output=atom", ("us_stock", "companies")),
    "sec_current_6k": SearchSource("feed", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=6-K&owner=exclude&count=40&output=atom", ("us_stock", "hk_stock", "companies")),
    "nfra_notices": SearchSource("notice_index", "https://www.nfra.gov.cn/cn/view/pages/ItemList.html?itemPId=923&itemId=925", ("a_share", "channels", "politics", "rates"), r"/cn/view/pages/(?:ItemDetail|governmentDetail)\.html|/cn/static/pages/\d{4}/\d+/\d+\.html"),
    "ndrc_releases": SearchSource("notice_index", "https://www.ndrc.gov.cn/xwdt/xwfb/", ("a_share", "macro", "politics", "sectors"), r"/xwdt/xwfb/\d{6}/t\d+_\d+\.html"),
    "miit_notices": SearchSource("notice_index", "https://www.miit.gov.cn/xwfb/gxdt/sjdt/index.html", ("a_share", "sectors", "politics"), r"/(?:xwfb|jgsj)/[a-z0-9_/]+/art/\d{4}/art_[a-f0-9]+\.html"),
    "customs_stats": SearchSource("notice_index", "https://www.customs.gov.cn/customs/302249/zfxxgk/2799825/302274/index.html", ("a_share", "macro", "commodities", "fx"), r"/customs/302249/[a-z0-9_/]+/\d+/index\.html"),
    "hkexnews_headline_feed": SearchSource("notice_index", "https://www1.hkexnews.hk/ncms/json/eds/lcisehk1relsde_1.json", ("hk_stock", "companies", "funds")),
    # Tier-2 Global Central Banks & Macro Keyless Official Feeds
    "fed_speeches_rss": SearchSource("feed", "https://www.federalreserve.gov/feeds/speeches.xml", ("us_stock", "rates", "macro")),
    "nyfed_markets_rss": SearchSource("feed", "https://www.newyorkfed.org/rss/feeds/markets", ("us_stock", "rates", "macro", "fx")),
    "treasury_auctions_rss": SearchSource("feed", "https://www.treasurydirect.gov/TA_WS/securities/announced/rss", ("us_stock", "rates", "macro")),
    "opec_press_rss": SearchSource("feed", "https://www.opec.org/opec_web/en/rss/press_releases.xml", ("commodities", "macro", "sectors")),
    "eurostat_news_rss": SearchSource("feed", "https://ec.europa.eu/eurostat/web/main/news/euro-indicators/rss", ("global_satellite", "macro", "rates", "fx")),
    "japan_stat_releases": SearchSource("feed", "https://www.stat.go.jp/english/whatsnew/rss.xml", ("global_satellite", "macro", "fx")),
    "rba_media_rss": SearchSource("feed", "https://www.rba.gov.au/rss/rss-cb-media-releases.xml", ("global_satellite", "macro", "rates", "fx")),
    "bis_speeches_rss": SearchSource("feed", "https://www.bis.org/doclist/cbspeeches.rss", ("macro", "rates", "fx", "global_satellite")),
    "wto_news_rss": SearchSource("feed", "https://www.wto.org/library/rss/latest_news_e.xml", ("politics", "macro", "commodities", "global_satellite")),
    # Mega-Cap AI / Tech / Pharma Official IR Feeds
    "nvda_ir_rss": SearchSource("feed", "https://nvidianews.nvidia.com/releases.xml", ("us_stock", "companies", "sectors")),
    "msft_ir_rss": SearchSource("feed", "https://news.microsoft.com/source/feed/", ("us_stock", "companies", "sectors")),
    "aapl_newsroom_rss": SearchSource("feed", "https://www.apple.com/newsroom/rss-feed.rss", ("us_stock", "companies", "sectors")),
    "tsm_ir_rss": SearchSource("feed", "https://pr.tsmc.com/english/rss", ("us_stock", "global_satellite", "companies", "sectors")),
    "lly_ir_rss": SearchSource("feed", "https://investor.lilly.com/rss/news-releases.xml", ("us_stock", "companies", "sectors")),
    # Domestic Chinese Futures Exchanges Official Notice Indices
    "dce_notices": SearchSource("notice_index", "https://www.dce.com.cn/dalianshangpin/ywfw/jystz/ywtz/index.html", ("commodities", "sectors"), r"/dalianshangpin/ywfw/jystz/[a-z0-9_/]+/\d+/index\.html"),
    "czce_notices": SearchSource("notice_index", "https://www.czce.com.cn/cn/gyjys/jysdt/ggytz/webinfo/index.htm", ("commodities", "sectors"), r"/cn/gyjys/jysdt/ggytz/webinfo/\d{4}/\d{2}/\d+\.htm"),
    "ine_notices": SearchSource("notice_index", "https://www.ine.cn/news/notice/", ("commodities", "gold", "sectors"), r"/news/notice/\d{6}/t\d+_\d+\.html"),
    "gfex_notices": SearchSource("notice_index", "https://www.gfex.com.cn/gfex/tzgg/yw_list.shtml", ("commodities", "sectors"), r"(?i)/gfex/tzgg/\d{6}/[a-z0-9_]+\.shtml"),
    # China MOFCOM & State Taxation Administration direct notice indices
    "mofcom_notices": SearchSource("notice_index", "https://www.mofcom.gov.cn/zwgk/zcfb/index.html", ("a_share", "politics", "macro", "sectors", "commodities"), r"/(?:zwgk|article)/[a-z0-9_/]+/\d{6}/[a-z0-9_]+\.html"),
    "chinatax_notices": SearchSource("notice_index", "https://www.chinatax.gov.cn/chinatax/n810341/n810755/index.html", ("a_share", "macro", "channels", "politics"), r"/chinatax/n\d+/n\d+/c\d+/content\.html"),
    # EU PressCorner JSON API & US Congress Presented-to-President RSS
    "eu_presscorner": SearchSource("eu_presscorner", "https://ec.europa.eu/commission/presscorner/api/documents?language=en&pagesize=20&pagenumber=1", ("global_satellite", "macro", "politics", "rates", "fx")),
    "us_congress_presented_rss": SearchSource("feed", "https://www.congress.gov/rss/presented-to-president.xml", ("politics", "us_stock", "macro", "rates")),
    # Federal Register targeted queries: legacy ITA/SEC + 4 core policy queries (PRESDOCU / BIS / OFAC / USTR)
    "us_trade_register": SearchSource("date_query", REGISTER, ("politics", "macro", "sectors", "commodities"), "international-trade-administration", False),
    "us_financial_register": SearchSource("date_query", REGISTER, ("us_stock", "rates", "funds", "channels"), "securities-and-exchange-commission", False),
    "us_presdocu_register": SearchSource("date_query", REGISTER, ("politics", "macro", "sectors", "commodities"), "type:PRESDOCU", True),
    "us_bis_register": SearchSource("date_query", REGISTER, ("politics", "us_stock", "a_share", "sectors"), "industry-and-security-bureau", True),
    "us_ofac_register": SearchSource("date_query", REGISTER, ("politics", "fx", "rates", "commodities"), "foreign-assets-control-office", True),
    "us_ustr_register": SearchSource("date_query", REGISTER, ("politics", "macro", "sectors", "a_share"), "trade-representative-office-of-united-states", True),
}
FEEDS = {item[0]: item for item in FEED_SOURCES + RESEARCH_FEED_SOURCES}
_OFFICIAL_SOURCE_HOST_ALLOWLIST = {
    "hkex_rss": ("hkex.com.hk", "hkexnews.hk"),
    "nyfed_markets_rss": ("newyorkfed.org",),
    "treasury_auctions_rss": ("treasurydirect.gov", "home.treasury.gov"),
    "nvda_ir_rss": ("nvidianews.nvidia.com", "investor.nvidia.com", "nvidia.com"),
    "msft_ir_rss": ("news.microsoft.com", "microsoft.com"),
    "aapl_newsroom_rss": ("apple.com",),
    "tsm_ir_rss": ("pr.tsmc.com", "investor.tsmc.com", "tsmc.com"),
    "lly_ir_rss": ("investor.lilly.com", "lilly.com"),
}
SOURCE_NAMES = tuple(dict.fromkeys((*FEEDS, *PUBLIC_SEARCHES)))
BATCH_SOURCE = "edition_filings_batch"
REPO_ROOT = Path(__file__).resolve().parents[1]
_ANCHOR = re.compile(r'<a\b[^>]*\shref=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_DATE = re.compile(r"(?<!\d)(?:20)?\d{2}-\d{2}-\d{2}(?!\d)|\b[A-Z][a-z]+ \d{2}, 20\d{2}\b")
_CST = ZoneInfo("Asia/Shanghai")
_NEW_YORK = ZoneInfo("America/New_York")
_LONDON = ZoneInfo("Europe/London")
_KOLKATA = ZoneInfo("Asia/Kolkata")
_PUBLIC_DATE_ZONES = {"cisa_news": _NEW_YORK, "openai_security": ZoneInfo("America/Los_Angeles"),
                      "rbi_releases": _KOLKATA, "uob_macro_research": ZoneInfo("Asia/Singapore")}
DEFAULT_WALL_TIME = 25.0


def _plain(text):
    return " ".join(re.sub(r"[\ue000-\uf8ff]", "", unescape(re.sub(r"<[^>]+>", " ", text))).split())


def _index_date(text):
    match = _DATE.search(text)
    if not match:
        return None
    value = match[0]
    if ", " in value:
        return datetime.strptime(value, "%B %d, %Y").date()
    return datetime.fromisoformat(("20" if len(value) == 8 else "") + value).date()


def _read_notices(raw, name, spec):
    page = raw.decode("utf-8")
    anchors = list(_ANCHOR.finditer(page))
    items = {}
    local = _NEW_YORK if name == "ofac_actions" else _CST
    for i, anchor in enumerate(anchors):
        url = urljoin(spec.url, unescape(anchor[1]))
        parts = urlsplit(url)
        if parts.hostname != urlsplit(spec.url).hostname or not re.fullmatch(spec.document_path, parts.path):
            continue
        label = _plain(anchor[2])
        tail_end = min(anchor.end() + 320, anchors[i + 1].start() if i + 1 < len(anchors) else len(page))
        tail = re.split(r"<(?:li|tr)\b", page[anchor.end():tail_end], maxsplit=1, flags=re.I)[0]
        # The SGE lists its date inside the anchor; other lists put it in the adjacent row element.
        if name == "sge_notices":
            date_match = re.search(r"\b\d{2}-\d{2}-\d{2}$", label)
            day = _index_date(date_match[0]) if date_match else None
            title = label[:date_match.start()].strip() if date_match else label
        else:
            day = _index_date(_plain(tail))
            title = label
        if name == "nbs_releases":
            full = re.search(r'\btitle=["\']([^"\']+)["\']', anchor[0].partition(">")[0], flags=re.I)
            if full:
                title = _plain(full[1])
        if not day or not title:
            continue
        entry_id = f"{parts.path}?{parts.query}" if parts.query else parts.path
        item = NewsItem(name, title, "", datetime.combine(day, time.min, local).timestamp(),
                        url, is_official=True, date_only=True, entry_id=entry_id)
        if url not in items or len(title) > len(items[url].title):
            items[url] = item
    if not items:
        raise ValueError("公告索引缺少可辨识的标题、日期或原文路径")
    return list(items.values())


def _hkexnews_headline_feed(raw):
    payload = json.loads(raw.decode("utf-8-sig"))
    rows = payload.get("newsInfoLst") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("披露易全市场公告列表缺少有效条目")
    hkt = ZoneInfo("Asia/Hong_Kong")
    items = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = _plain(str(row.get("title") or ""))
        web_path = str(row.get("webPath") or "").strip()
        rel_time = str(row.get("relTime") or "").strip()
        news_id = str(row.get("newsId") or "").strip()
        if not (title and web_path and rel_time):
            continue
        if not web_path.startswith("/listedco/listconews/sehk/") or ".." in web_path:
            continue
        url = urljoin("https://www1.hkexnews.hk", web_path)
        parts = urlsplit(url)
        if parts.hostname != "www1.hkexnews.hk" or not is_https_source(url, published_source=True, direct=True):
            continue
        stamp = None
        for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
            try:
                stamp = datetime.strptime(rel_time, fmt).replace(tzinfo=hkt)
                break
            except ValueError:
                continue
        if stamp is None:
            try:
                parsed = datetime.fromisoformat(rel_time.replace("Z", "+00:00"))
                stamp = parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=hkt)
            except ValueError:
                continue
        stocks = row.get("stock")
        codes = [
            str(s.get("sc")).strip()
            for s in stocks
            if isinstance(s, dict) and str(s.get("sc") or "").strip()
        ] if isinstance(stocks, list) else []
        headline = f"[{'/'.join(codes[:3])}] {title}" if codes else title
        identity = news_id or parts.path
        items[identity] = NewsItem(
            "hkexnews_headline_feed",
            headline,
            "",
            stamp.timestamp(),
            url,
            is_official=True,
            date_only=False,
            entry_id=identity,
        )
    if not items:
        raise ValueError("披露易全市场公告列表缺少有效条目")
    return list(items.values())


def _cisa_notices(raw, spec):
    months = ("January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November", "December")
    items = {}
    for card in re.findall(r"<article\b[^>]*>(.*?)</article\s*>", raw.decode("utf-8"), re.I | re.S):
        heading = re.search(r"<h3\b[^>]*>(.*?)</h3\s*>", card, re.I | re.S)
        when = re.search(r"""<time\b[^>]*\sdatetime=["']([^"']+)["'][^>]*>(.*?)</time\s*>""", card, re.I | re.S)
        link = _ANCHOR.search(heading[1]) if heading else None
        if not link or not when:
            continue
        url = urljoin(spec.url, unescape(link[1]))
        parts = urlsplit(url)
        if (not is_https_source(url, published_source=True, direct=True)
                or parts.netloc != urlsplit(spec.url).netloc or not re.fullmatch(spec.document_path, parts.path)):
            continue
        day = date.fromisoformat(when[1][:10])
        label = _plain(when[2])
        month = months[day.month - 1]
        if not any(label == f"{name} {number}, {day.year}"
                   for name in (month[:3], month) for number in (str(day.day), f"{day.day:02}")):
            raise ValueError("CISA 卡片展示日期与机器日期不符")
        title = _plain(link[2])
        if title:
            items[url] = NewsItem("cisa_news", title, "", datetime.combine(day, time.min, _NEW_YORK).timestamp(),
                                  url, is_official=True, date_only=True, entry_id=parts.path)
    if not items:
        raise ValueError("CISA 新闻首屏缺少带日期的原始新闻标题")
    return list(items.values())


def _rbi_notices(raw):
    items = {}
    scopes = {}
    day = None
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr\s*>", raw.decode("utf-8"), re.I | re.S):
        dated = re.search(r'''<td\b[^>]*\bclass=["']tableheader["'][^>]*>(.*?)</td\s*>''', row, re.I | re.S)
        if dated:
            label = _plain(dated[1])
            day = (datetime.strptime(label, "%b %d, %Y").date()
                   if re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}, \d{4}", label) else None)
            continue
        link = re.search(r'''<a\b[^>]*\bhref\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))[^>]*>(.*?)</a\s*>''',
                         row, re.I | re.S)
        if not (day and link):
            continue
        url = urljoin(RBI_PRESS, unescape(next(value for value in link.groups()[:3] if value is not None)))
        release_id = rbi_release_id(url)
        title = _plain(link[4])
        if not (release_id and title):
            continue
        match = re.search(r"\bMonetary Policy Statement\b.*\bResolution of the Monetary Policy Committee\b", title, re.I)
        if match:
            scope = {"kind": "actual_release", "indicator": "in_rbi_policy_repo_rate"}
        elif re.search(r"\bSurvey of Professional Forecasters\b", title, re.I):
            scope = {"kind": "forecast_survey"}
        elif re.search(r"\b(?:Variable Rate (?:Reverse )?Repo|Money Market Operations)\b", title, re.I):
            scope = {"kind": "money_market_operation"}
        else:
            scope = {"kind": "official_notice"}
        item = NewsItem("rbi_releases", title, "", datetime.combine(day, time.min, _KOLKATA).timestamp(),
                        source_document_url(url), is_official=True, date_only=True, entry_id=release_id)
        if release_id in items and item != items[release_id]:
            raise ValueError("印度央行索引同一文件编号的公告日期或标题冲突")
        items[release_id] = item
        scopes[release_id] = {"macro_scope": scope}
    if not items:
        raise ValueError("印度央行索引缺少带日期的正式公告链接")
    return list(items.values()), scopes


def _rbi_policy_directory(raw):
    rows = re.split(r'<td\b[^>]*\bclass="tableheader"[^>]*>\s*<b>\s*([A-Z][a-z]{2} \d{1,2}, \d{4})'
                    r'\s*</b>\s*</td>', raw.decode("utf-8"), flags=re.I)
    items = {}
    for label, group in zip(rows[1::2], rows[2::2]):
        day = datetime.strptime(label, "%b %d, %Y").date()
        resolution = re.search(r"(Resolution of the Monetary Policy Committee[^<]+)<br\s*/?>\s*<dir>(.*?)</dir>",
                               group, re.I | re.S)
        if not resolution:
            continue
        link = _ANCHOR.search(resolution[2])
        if not link:
            continue
        url = urljoin(RBI_POLICY_INDEX, unescape(link[1]))
        release = rbi_release_id(url)
        if not release:
            continue
        item = NewsItem("rbi_releases", _plain(resolution[1]), "",
                        datetime.combine(day, time.min, _KOLKATA).timestamp(), source_document_url(url),
                        is_official=True, date_only=True, entry_id=release)
        if release in items and item != items[release]:
            raise ValueError("印度央行目录同一决议存在冲突的日期")
        items[release] = item
    if not items:
        raise ValueError("印度央行货币政策目录缺少带发布日期的决议原文")
    scope = {"macro_scope": {"kind": "actual_release", "indicator": "in_rbi_policy_repo_rate"}}
    return list(items.values()), dict.fromkeys(items, scope)


def _eia_gas_release(raw):
    page = raw.decode("utf-8-sig")
    header = re.search(r'<div\s+class="report_header"[^>]*>(.*?)</div>', page, re.I | re.S)
    if not header:
        raise ValueError("EIA 天然气周报缺少报告头")
    text = _plain(header[1])
    day = r"([A-Z][a-z]+ \d{1,2}, \d{4})"
    fields = re.search(rf"Weekly Natural Gas Storage Report\s+for week ending {day}\s*\|\s*"
                       rf"Released:\s*{day} at (\d{{1,2}}:\d{{2}} [ap]\.m\.)\s*\|\s*Next Release:", text)
    summary = re.search(r"<h3\b[^>]*>\s*Summary\s*</h3>\s*<p\b[^>]*>(.*?)</p>", page, re.I | re.S)
    body = _plain(summary[1]) if summary else ""
    if not fields or not re.match(r"Working gas in storage was \d[\d,]* Bcf as of\b", body) or fields[1] not in body:
        raise ValueError("EIA 天然气周报缺少对应观察周、公布时间或正文")
    observation = datetime.strptime(fields[1], "%B %d, %Y").date()
    published = datetime.strptime(f"{fields[2]} {fields[3].replace('.', '').upper()}",
                                  "%B %d, %Y %I:%M %p").replace(tzinfo=_NEW_YORK)
    if not 0 < (published.date() - observation).days <= 14:
        raise ValueError("EIA 天然气周报观察周与发布日不符")
    identity = "weekly-gas-storage:" + observation.isoformat()
    item = NewsItem("eia_weekly_gas_storage", f"Weekly Natural Gas Storage Report: {fields[1]}", body,
                    published.timestamp(), EIA_GAS_STORAGE, is_official=True, entry_id=identity)
    return [item], {identity: {"macro_scope": {"kind": "actual_release", "indicator": "us_ng_weekly_working_gas",
                                               "observation_date": observation.isoformat()}}}


def _uob_research_notices(raw):
    reader = csv.DictReader(raw.decode("utf-8-sig").splitlines())
    if not {"date", "report_type", "report_url", "report_description"}.issubset(reader.fieldnames or ()):
        raise ValueError("UOB 研究清单字段不明")
    items = {}
    zone = _PUBLIC_DATE_ZONES["uob_macro_research"]
    for row in reader:
        if row["report_type"] != "Markets Overview":
            continue
        day = datetime.strptime(row["date"], "%d %B %Y").date()
        path = f"/assets/web-resources/research/pdf/MO_{day:%y%m%d}.pdf"
        url = urlsplit(urljoin(UOB_DAILY_DIGEST, row["report_url"]))
        if url.scheme != "https" or url.netloc != "www.uobgroup.com" or url.path != path:
            continue  # Older reports use other naming schemes. Scope stays partial.
        identity = day.isoformat()
        item = NewsItem("uob_macro_research", f"UOB Markets Overview: {identity}", row["report_description"] or "",
                        datetime.combine(day, time.min, zone).timestamp(), url._replace(query="", fragment="").geturl(),
                        date_only=True, entry_id=identity)
        if identity in items and item != items[identity]:
            raise ValueError("UOB 同日研究题名或文本不一致")
        items[identity] = item
    if not items:
        raise ValueError("UOB 研究清单缺少日期与文档匹配的直接原件")
    return list(items.values()), {key: {"macro_scope": {"kind": "analyst_research"}} for key in items}


def _issuer_pubdate(raw, zone):
    """Normalize a labeled RSS date. Unzoned clocks and midnight placeholders keep the written day."""
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        stamp = parsedate_to_datetime(raw)
    if stamp.utcoffset() is None or stamp.time() == time.min:
        return stamp.date().isoformat()
    local = stamp.astimezone(zone)
    if local.time() == time.min:
        return local.date().isoformat()
    return stamp.isoformat()


def _openai_security_news(raw):
    feed = ElementTree.fromstring(raw)
    channel = feed.find("channel")
    if feed.tag != "rss" or channel is None or not channel.findall("item/category"):
        raise ValueError("OpenAI 来源缺少可识别的 RSS 新闻栏目")
    zone = _PUBLIC_DATE_ZONES["openai_security"]
    for entry in channel.findall("item"):
        if not any((tag.text or "").strip().casefold() == "security" for tag in entry.findall("category")):
            channel.remove(entry)
            continue
        stamp = entry.find("pubDate")
        if stamp is None or not stamp.text:
            raise ValueError("OpenAI 安全栏目条目缺少披露日期")
        stamp.text = _issuer_pubdate(stamp.text.strip(), zone)
    rows = parse_rss_xml(ElementTree.tostring(feed), "openai_security", is_official=True, limit=None)
    result = []
    for item in rows:
        if urlsplit(item.url).netloc != "openai.com" or not source_document_url(item.url):
            continue
        if item.date_only:
            # The common RSS parser represents date-only XML text at Beijing midnight.
            day = datetime.fromtimestamp(item.published_ts, _CST).date()
            item = replace(item, published_ts=datetime.combine(day, time.min, zone).timestamp())
        result.append(item)
    if rows and not result:
        raise ValueError("OpenAI 安全栏目没有可核的发行方原文链接")
    return result


def _register_query(spec, start, end):
    params = {
        "per_page": 50,
        "order": "newest",
        "conditions[publication_date][gte]": start.isoformat(),
        "conditions[publication_date][lte]": end.isoformat(),
        "fields[]": ("title", "document_number", "publication_date", "html_url", "agencies", "type"),
    }
    if spec.document_path.startswith("type:"):
        params["conditions[type][]"] = spec.document_path.split(":", 1)[1]
    else:
        params["conditions[agencies][]"] = spec.document_path
    return spec.url + "?" + urlencode(params, doseq=True)


def _read_register(raw, name, spec, start, end):
    result = json.loads(raw)
    rows = result.get("results")
    count = result.get("count")
    if type(count) is not int or count < 0 or not isinstance(rows, list) or len(rows) != min(50, count):
        raise ValueError("登记册返回未识别的首屏/计数")
    items = []
    seen = set()
    is_type_query = spec.document_path.startswith("type:")
    expected_type = spec.document_path.split(":", 1)[1] if is_type_query else None
    for row in rows:
        if is_type_query:
            row_type = str(row.get("type") or "").strip().upper()
            if row_type and row_type != expected_type and row_type != "PRESIDENTIAL DOCUMENT":
                raise ValueError("登记册返回其他类型的文件")
        elif not any(agency.get("slug") == spec.document_path for agency in row.get("agencies") or ()):
            raise ValueError("登记册返回其他机构的文件")
        day = date.fromisoformat(row["publication_date"])
        number = row["document_number"]
        parts = urlsplit(row["html_url"])
        if (not start <= day <= end or number in seen or not re.fullmatch(r"\d{4}-[\w-]+", number)
                or parts.hostname != "www.federalregister.gov"
                or not is_https_source(row["html_url"], published_source=True, direct=True)
                or not parts.path.startswith(f"/documents/{day:%Y/%m/%d}/{number}/")):
            raise ValueError("登记册原文、文号或日期与请求不符")
        seen.add(number)
        items.append(NewsItem(name, row["title"], "", datetime.combine(day, time.min, _NEW_YORK).timestamp(),
                              row["html_url"], is_official=spec.official, date_only=True, entry_id=number))
    return items, count > len(rows)


def _public_bytes(url, *, timeout, max_bytes):
    requested = urlsplit(url)
    extra = {"Accept": "*/*"}
    if not is_sec_host(url):
        extra["User-Agent"] = USER_AGENT
    issuer_feed = url == PUBLIC_SEARCHES["openai_security"].url
    if issuer_feed:
        extra["Accept-Encoding"] = "gzip"
    req = Request(url, headers=build_headers(url, extra))
    is_https = requested.scheme.lower() == "https"
    ctx = build_ssl_context() if is_https else None
    try:
        with call_opener(urlopen, req, timeout=timeout, context=ctx) as response:
            resolved = response.geturl()
            final = urlsplit(resolved)
            query = parse_qsl(final.query, keep_blank_values=True)
            eia_delivery = (url == EIA_GAS_STORAGE and final.hostname == requested.hostname
                            and final.path == "/secure/ngs/ngs.html"
                            and len(query) == 3 and {key for key, value in query if value} == {"Policy", "Signature", "Key-Pair-Id"})
            if (not is_https_source(resolved, published_source=True, direct=True)
                    or final.hostname.removeprefix("www.") != requested.hostname.removeprefix("www.")
                    or not (eia_delivery or (final.path.rstrip("/") == requested.path.rstrip("/")
                             and sorted(query) == sorted(parse_qsl(requested.query, keep_blank_values=True))))):
                raise ValueError("公开来源重定向到未核实的检索路径")
            raw = response.read(max_bytes)
            is_gzip = issuer_feed and response.headers.get("Content-Encoding", "").lower() == "gzip"
    except (URLError, ssl.SSLError, OSError) as exc:
        if not should_curl_fallback(url, "GET", exc):
            raise
        try:
            raw = curl_read(
                req, timeout=timeout, max_bytes=max_bytes, follow_redirects=False, cause=exc,
            )
        except FileNotFoundError:
            raise exc from None
        is_gzip = issuer_feed and raw[:2] == b"\x1f\x8b"
    if is_gzip:
        if len(raw) == max_bytes:
            raise ValueError("压缩来源响应超过限制")
        try:
            with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
                return stream.read(max_bytes)
        except (EOFError, OSError) as error:
            raise ValueError("压缩来源响应不完整") from error
    return raw


_DEFAULT_PUBLIC_BYTES = _public_bytes


def _search_public(name, since, started, timeout):
    spec = PUBLIC_SEARCHES[name]
    start = (since or started - timedelta(days=2)).astimezone(_NEW_YORK).date()
    end = started.astimezone(_NEW_YORK).date()
    url = _register_query(spec, start, end) if spec.method == "date_query" else spec.url
    details = {"query_url": url, "method": spec.method, "window_complete": False, "attempt_count": 1}
    if name == "rbi_releases":
        return _search_rbi_public(timeout, details)
    try:
        try:
            raw = _public_bytes(url, timeout=timeout, max_bytes=2_000_001)
        except (TimeoutError, URLError, ssl.SSLError, HTTPException) as error:
            if isinstance(error, HTTPError):
                raise
            details["attempt_count"] = 2
            raw = _public_bytes(url, timeout=timeout, max_bytes=2_000_001)
        if not raw or len(raw) > 2_000_000:
            raise ValueError("来源响应为空或超出允许解析范围")
        details["response_sha256"] = sha256(raw).hexdigest()
        if spec.method == "date_query":
            items, limited = _read_register(raw, name, spec, start, end)
            details["window_complete"] = since is not None and not limited
        elif name == "cisa_news":
            items = _cisa_notices(raw, spec)
            details["query_fields"] = {"scope": "dated_news_cards_on_first_page"}
        elif name == "eia_weekly_gas_storage":
            items, details["index_clocks"] = _eia_gas_release(raw)
            details["query_fields"] = {"scope": "current_weekly_gas_storage_report"}
        elif name == "uob_macro_research":
            items, details["index_clocks"] = _uob_research_notices(raw)
            details["query_fields"] = {"scope": "dated_markets_overview_research_archive"}
        elif name == "openai_security":
            items = _openai_security_news(raw)
            details["query_fields"] = {"rss_category": "Security"}
        elif name == "hkexnews_headline_feed":
            items = _hkexnews_headline_feed(raw)
            details["query_fields"] = {"scope": "hkexnews_all_sehk_headlines_page_1"}
        elif spec.method == "eu_presscorner":
            items = realtime_monitor.parse_eu_presscorner_json(raw, name, started.timestamp())
            details["query_fields"] = {"scope": "eu_presscorner_en_latest_20"}
        elif spec.method == "notice_index":
            items = _read_notices(raw, name, spec)
        else:
            original = _fca_date_only_feed(raw) if name == "uk_fca_news" else raw
            items = parse_rss_xml(original, name, is_official=spec.official, limit=None)
            if name == "uk_fca_news":
                items = [
                    replace(item, published_ts=datetime.combine(
                        datetime.fromtimestamp(item.published_ts, _CST).date(), time.min, _LONDON,
                    ).timestamp()) if item.date_only else item
                    for item in items
                ]
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError) as error:
        return name, [], f"{type(error).__name__}: {error}", details
    return name, items, None, details


def _search_rbi_public(timeout, details):
    deadline = monotonic() + timeout
    attempts = ((RBI_PRESS, _rbi_notices, "dated_rbi_releases_on_first_page"),
                (RBI_POLICY_INDEX, _rbi_policy_directory, "dated_rbi_mpc_resolutions_only"))
    error = "TimeoutError"
    for number, (url, parser, scope) in enumerate(attempts, 1):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        details.update(query_url=url, query_fields={"scope": scope}, attempt_count=number)
        try:
            raw = _public_bytes(url, timeout=remaining, max_bytes=2_000_001)
            if not 0 < len(raw) <= 2_000_000:
                raise ValueError("印度央行响应为空或超出解析范围")
            items, details["index_clocks"] = parser(raw)
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as failure:
            error = f"{type(failure).__name__}: {failure}"
            if number == 1:
                primary = _source_coverage("rbi_releases", {"rbi_releases": error}, {})
                details["partial_error_kind"] = primary["error_kind"]
                if "http_status" in primary:
                    details["partial_http_status"] = primary["http_status"]
        else:
            details["response_sha256"] = sha256(raw).hexdigest()
            return "rbi_releases", items, None, details
    return "rbi_releases", [], error, details


def _fca_date_only_feed(raw):
    # FCA's timestamp lacks an offset. Preserve the day without claiming a minute.
    root = ElementTree.fromstring(raw)
    for stamp in root.findall("channel/item/pubDate"):
        value = stamp.text or ""
        try:
            day = datetime.strptime(value, "%A, %B %d, %Y - %H:%M").date()
        except ValueError:
            continue  # The standard RSS reader will handle any properly zoned replacement.
        stamp.text = day.isoformat()
    return ElementTree.tostring(root)


def _source_topics(name):
    if name == BATCH_SOURCE:
        return "a_share", "hk_stock", "us_stock", "companies"
    if focus := _FOCUS.fullmatch(name):
        return "a_share", FOCUS_TYPES[focus[1]][1]
    if issuer_news.target(name):
        return issuer_news.source_topics(name)
    if name in PUBLIC_SEARCHES:
        return PUBLIC_SEARCHES[name].topics
    return FEED_TOPICS.get(name, ("macro", "politics", "sectors"))


def is_news_source_name(name):
    return isinstance(name, str) and (name in SOURCE_NAMES or name == BATCH_SOURCE
                                      or bool(_FOCUS.fullmatch(name)) or issuer_news.target(name) is not None)


def _public_link(item):
    # BOJ's feed still emits HTTP even for same-path notices served on its HTTPS origin.
    parts = urlsplit(item.url)
    if (item.source == "boj_rss" and parts.scheme == "http" and parts.netloc == "www.boj.or.jp"
            and parts.path.startswith("/en/")):
        return replace(item, url=parts._replace(scheme="https").geturl()), item.url
    return item, None


def _is_linked_to_source(item):
    if not item.is_official or not source_document_url(item.url):
        return False
    if item.source == "rbi_releases":
        return bool(rbi_release_id(item.url))
    if item.source == "eia_weekly_gas_storage":
        return item.url == EIA_GAS_STORAGE
    if _FOCUS.fullmatch(item.source):
        return urlsplit(item.url).hostname == urlsplit(SZSE_ATTACH).hostname
    if issuer_news.target(item.source):
        return urlsplit(item.url).hostname == issuer_news.source_host(item.source)
    if item.source == BATCH_SOURCE:
        return urlsplit(item.url).hostname in {
            "www.sse.com.cn", "static.cninfo.com.cn", "disc.static.szse.cn", "www1.hkexnews.hk", "www.sec.gov",
        }
    spec = PUBLIC_SEARCHES.get(item.source)
    host = urlsplit(spec.url if spec else FEEDS[item.source][2]).hostname.removeprefix("www.")
    hosts = _OFFICIAL_SOURCE_HOST_ALLOWLIST.get(item.source, (host,))
    target = urlsplit(item.url).hostname
    return any(target == allowed or target.endswith("." + allowed) for allowed in hosts)


def _search_focus(name, since, started, timeout):
    focus = _FOCUS.fullmatch(name)
    if not focus:
        documents, receipts, complete, issue = issuer_news.query(name, since, started, timeout)
        precision = issuer_news.window_precision(name)
        details = {"query_url": receipts[-1]["url"] if receipts else issuer_news.header_url(name),
                   "method": "ticker_query", "window_complete": complete and precision == "timestamp",
                   "indexed_window_complete": complete, "window_clock_precision": precision,
                   "index_receipts": receipts}
        if issue and documents:
            details["partial_error_kind"] = issue.partition(":")[0]
        items = [NewsItem(name, row.title, "", row.listed_at.timestamp(), row.url,
                          is_official=True, date_only=row.date_only, entry_id=row.identity) for row in documents]
        return name, items, issue if not items else None, details
    channel, _ = FOCUS_TYPES[focus[1]]
    code = focus[2]
    begin = (since or started - timedelta(days=1)).astimezone(_CST).date()
    end = started.astimezone(_CST).date()
    request = {"seDate": [begin.isoformat(), end.isoformat()], "stock": [code],
               "pageSize": 30, "pageNum": 1, "channelCode": [channel]}
    details = {"query_url": SZSE_LIST, "method": "ticker_query", "window_complete": False, "attempt_count": 1,
               "query_fields": request}
    items = []
    try:
        payload = json.dumps(request).encode()
        req = Request(
            SZSE_LIST,
            data=payload,
            headers=build_headers(
                SZSE_LIST,
                {
                    "User-Agent": USER_AGENT,
                    "Content-Type": "application/json",
                    "Referer": "https://www.szse.cn/disclosure/listed/notice/index.html",
                },
            ),
        )
        raw = read_request(
            req,
            timeout=timeout,
            max_bytes=2_000_000,
            require_exact_url=True,
            exact_url_error="深交所查询重定向到未核实地址",
            oversize_error="深交所返回未知的公告页或计数",
            opener=urlopen,
        )
        details["response_sha256"] = sha256(raw).hexdigest()
        data = json.loads(raw) if len(raw) <= 2_000_000 else {}
        count, rows = data.get("announceCount"), data.get("data")
        if type(count) is not int or count < 0 or not isinstance(rows, list) or len(rows) != min(30, count):
            raise ValueError("深交所返回未知的公告页或计数")
        identities = set()
        paths = set()
        for row in rows:
            if not isinstance(row["secCode"], list) or code not in row["secCode"]:
                raise ValueError("深交所返回其它证券")
            stamp = datetime.fromisoformat(row["publishTime"])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=_CST)
            if not begin <= stamp.astimezone(_CST).date() <= end:
                raise ValueError("深交所返回窗口外公告")
            if not re.fullmatch(r"/disc/disk\d+/finalpage/\d{4}-\d{2}-\d{2}/[a-z0-9-]+\.pdf",
                                row["attachPath"], flags=re.I):
                raise ValueError("深交所公告原件地址异常")
            identity = str(row.get("annId") or row["attachPath"])
            if identity in identities or row["attachPath"] in paths:
                raise ValueError("深交所公告重复，无法核对该页计数")
            identities.add(identity)
            paths.add(row["attachPath"])
            items.append(NewsItem(
                name, row["title"], "", stamp.timestamp(), SZSE_ATTACH + row["attachPath"],
                is_official=True, date_only=stamp.time() == time.min,
                entry_id=identity,
            ))
        details["window_complete"] = since is not None and len(items) == count
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as error:
        return name, [], f"{type(error).__name__}: {error}", details
    return name, items, None, details


def _search_filing_batch(root, edition, since, started, timeout):
    folder = root / edition_disclosures.DIR / edition
    deadline = monotonic() + timeout
    visible = []
    for pointer in ("latest.json", "revision.json"):
        marker = folder / pointer
        if not marker.is_file():
            continue
        try:
            initial = marker.read_bytes()
            packet = edition_disclosures.read(folder, pointer)
            if marker.read_bytes() != initial:
                continue
            signature = json.loads(initial)["sha256"]
            captured = datetime.fromisoformat(packet["captured_at"])
            visited = {signature}
            while captured > started and monotonic() < deadline and (previous := packet.get("previous_sha256")):
                if previous in visited:
                    raise ValueError("公告修订引用重复")
                visited.add(previous)
                older = edition_disclosures.read_digest(folder, previous)
                earlier = datetime.fromisoformat(older["captured_at"])
                if earlier >= captured or any(older[key] != packet[key] for key in ("window_start", "window_end")):
                    raise ValueError("公告修订链范围或收件顺序不符")
                signature, captured, packet = previous, earlier, older
            if captured <= started:
                visible.append((captured, signature, packet))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    details = {"method": "filing_batch", "window_complete": False}
    if not visible:
        return BATCH_SOURCE, [], "ValueError: 尚无当前时点可用的全池公告回执", details
    captured, signature, packet = max(visible, key=lambda item: item[:2])
    lower = datetime.fromisoformat(packet["window_start"])
    upper = datetime.fromisoformat(packet["window_end"])
    counts = {}
    items = []
    signatures = set()
    index_clocks = {}
    for row in packet["rows"]:
        market, _, _ = row["key"].partition(":")
        total = counts.setdefault(market, {"assigned": 0, "checked": 0, "unavailable": 0})
        total["assigned"] += 1
        if row["status"] == "partial":
            total["partial"] = total.get("partial", 0) + 1
        elif row["status"] == "checked":
            total["checked"] += 1
        else:
            total["unavailable"] += 1
            continue
        sources = [(doc, True) for doc in row["documents"]]
        sources.extend((doc, False) for doc in row.get("index_leads", ()))
        for document, first_party in sources:
            when = datetime.fromisoformat(document["at"])
            precision = document["precision"]
            date_only = precision == "day"
            if date_only:
                when = when.replace(tzinfo=_CST)
            key = (row["key"], document["url"], document["at"])
            if key in signatures:
                continue
            signatures.add(key)
            identity = f'{row["key"]}:{document["url"]}'
            if precision == "exchange_index_time":
                index_clocks[identity] = {
                    "source_indexed_at": when.isoformat(),
                    "document_printed_date": date.fromisoformat(document["printed_date"]).isoformat(),
                }
            if not first_party:
                index_clocks[identity] = {"source_filed_date": date.fromisoformat(document["at"]).isoformat()}
                if first_seen := document.get("first_seen_at"):
                    index_clocks[identity]["source_receipt_at"] = datetime.fromisoformat(first_seen).isoformat()
            items.append(NewsItem(BATCH_SOURCE, document["title"], "", when.timestamp(),
                                  document["url"], is_official=first_party, date_only=date_only,
                                  entry_id=identity, publication_known=first_party and precision != "exchange_index_time"))
    checked = sum(r["checked"] + r.get("partial", 0) for r in counts.values())
    details["batch"] = {"edition_id": edition, "receipt_sha256": signature,
                        "window_start": lower.isoformat(), "window_end": upper.isoformat(),
                        "captured_at": captured.isoformat(), "issuer_counts": counts}
    details["index_clocks"] = index_clocks
    return BATCH_SOURCE, items, None if checked else "ValueError: 全池公告索引均未核到", details


def _classify_error(error: str) -> tuple[str, int | None]:
    text = str(error or "")
    http_status = re.search(r"(?:HTTPError:\s*HTTP Error|returned error:)\s*([45]\d\d)(?:\D|$)", text)
    if http_status:
        status = int(http_status[1])
        if status == 403:
            return "http_403", status
        if status == 429:
            return "http_429", status
        if 400 <= status <= 499:
            return "http_4xx", status
        return "http_5xx", status
    exception = text.partition(":")[0].strip()
    lower = text.lower()
    if (exception == "SSLEOFError"
            or "unexpected_eof_while_reading" in lower
            or "eof occurred in violation of protocol" in lower):
        return "tls_eof", None
    if (exception == "SSLCertVerificationError"
            or "certificate_verify_failed" in lower
            or "certificate verify failed" in lower
            or (exception == "SSLError" and "timed out" not in lower)):
        return "tls_cert", None
    if (exception in {"TimeoutError", "timeout"}
            or (exception in {"URLError", "OSError", "SSLError", "TimeoutExpired"}
                and ("timed out" in lower or "timeout" in lower))):
        return "timeout", None
    if exception in {
        "ValueError", "JSONDecodeError", "ParseError",
        "UnicodeDecodeError", "KeyError", "TypeError", "AttributeError",
    }:
        return "parse_error", None
    if exception in {
        "URLError", "OSError", "ConnectionError", "ConnectionRefusedError",
        "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError",
        "gaierror", "RemoteDisconnected", "IncompleteRead", "HTTPException",
    }:
        return "dns_or_connect", None
    return "other", None


def _source_coverage(name, errors, feeds_with_candidates):
    if name not in errors:
        return {"name": name, "state": "取得线索" if name in feeds_with_candidates else "没有符合时窗的线索"}
    error_kind, http_status = _classify_error(errors[name])
    row = {"name": name, "state": "取数失败", "error_kind": error_kind}
    if http_status is not None:
        row["http_status"] = http_status
    return row


def _bounded_jobs(jobs, wall_time):
    """Return finished results without joining a stalled DNS or HTTP worker."""
    if not jobs:
        return {}, set()
    deadline = monotonic() + wall_time
    pending, completed = Queue(), Queue()
    started = set()
    lock = Lock()
    for key, job in jobs.items():
        pending.put((key, job))

    def run():
        while True:
            with lock:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return
                try:
                    key, job = pending.get_nowait()
                except Empty:
                    return
                started.add(key)
            try:
                result = job(remaining)
            except Exception as error:
                result = error
            completed.put((key, monotonic(), result))

    # These workers only read remote material. They must not keep the collection
    # process alive after its deadline like ThreadPoolExecutor's exit join does.
    for _ in range(min(10, len(jobs))):
        Thread(target=run, daemon=True).start()
    returned = {}
    while len(returned) < len(jobs):
        try:
            key, stamp, result = completed.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            break
        if stamp <= deadline:
            returned[key] = result
    with lock:
        return returned, set(started)


def _feed_result(name, started, timeout):
    actual, items, error = realtime_monitor._fetch_one_feed(
        FEEDS[name], started.timestamp(), timeout, rss_limit=None,
    )
    return actual, items, error, {}


def _run_searches(selected, focus, since, started, timeout, wall_time, poll, search_public, search_focus, batch_job):
    public_selected = (
        selected.intersection(PUBLIC_SEARCHES)
        if (search_public is not _search_public or _public_bytes is not _DEFAULT_PUBLIC_BYTES)
        else selected.intersection(PUBLIC_SEARCHES).difference(FEEDS)
    )
    feeds = selected.intersection(FEEDS).difference(public_selected)
    tasks = {
        name: partial(search_focus, name, since, started) for name in sorted(selected.intersection(focus))
    }
    if batch_job is not None and BATCH_SOURCE in selected:
        tasks[BATCH_SOURCE] = batch_job
    tasks.update({name: partial(search_public, name, since, started) for name in sorted(public_selected)})
    if poll is poll_all_feeds:
        for name in (key for key in FEEDS if key in feeds):
            tasks[name] = partial(_feed_result, name, started)
    elif feeds:
        # Preserve the injected aggregate poll contract for offline callers.
        tasks[None] = lambda per_source: poll(sources_filter=feeds, timeout=per_source,
                                              now_ts=started.timestamp(), include_research=True)
    jobs = {
        name: partial(_budgeted_job, job, timeout * (2 if name in focus and issuer_news.target(name) else 1))
        for name, job in tasks.items()
    }
    returned, attempted = _bounded_jobs(jobs, wall_time)
    if None in attempted:
        attempted.remove(None)
        attempted.update(feeds)
    items, errors, details = [], {}, {}
    if None in returned:
        feed_result = returned.pop(None)
        if isinstance(feed_result, Exception):
            errors.update({name: f"{type(feed_result).__name__}: {feed_result}" for name in feeds})
        else:
            found, failures = feed_result
            items.extend(found)
            errors.update(failures)
    elif poll is not poll_all_feeds:
        errors.update({name: "TimeoutError" for name in attempted.intersection(feeds)})
    for name in attempted.difference(feeds if poll is not poll_all_feeds else ()):
        result = returned.get(name)
        if result is None:
            errors[name] = "TimeoutError"
        elif isinstance(result, Exception):
            errors[name] = f"{type(result).__name__}: {result}"
        else:
            actual, found, error, detail = result
            if actual != name:
                errors[name] = "ValueError"
                continue
            items.extend(found)
            details[name] = detail
            if error:
                errors[name] = error
    return items, errors, details, attempted


def _budgeted_job(job, timeout, remaining):
    return job(min(timeout, remaining))


def collect_candidates(*, sources=None, topics=None, focus=(), timeout=4, since=None, poll=poll_all_feeds,
                       search_public=_search_public, search_focus=_search_focus, filings_edition=None,
                       root=REPO_ROOT,
                       wall_time=DEFAULT_WALL_TIME,
                       clock=lambda: datetime.now(timezone.utc)):
    selected = set(SOURCE_NAMES if sources is None else sources)
    wanted_topics = set(TOPIC_LIMITS if topics is None else topics)
    if selected - set(SOURCE_NAMES) or not wanted_topics or wanted_topics - TOPIC_LIMITS.keys():
        raise ValueError("未知新闻来源或主题")
    focus_names = set(focus)
    if len(focus_names) > 8 or any(not (_FOCUS.fullmatch(name) or issuer_news.target(name)) for name in focus_names):
        raise ValueError("定向复搜最多八只，须填写受支持的市场和证券编号")
    selected.update(focus_names)
    batch_job = None
    if filings_edition:
        edition_disclosures.edition_name(filings_edition)
        selected.add(BATCH_SOURCE)
    selected = {name for name in selected if wanted_topics.intersection(_source_topics(name))}
    started_at = clock()
    if started_at.utcoffset() is None or (since and since.utcoffset() is None):
        raise ValueError("新闻搜集时刻须含时区")
    if since and since > started_at:
        raise ValueError("检索起点晚于本次收集时刻")
    if not 0 < wall_time <= DEFAULT_WALL_TIME or not timeout > 0:
        raise ValueError("新闻取件期限须为正且不超过本地批次上限")
    if filings_edition:
        batch_job = partial(_search_filing_batch, Path(root), filings_edition, since, started_at)
    items, errors, details, attempted = _run_searches(
        selected, focus_names, since, started_at, timeout, wall_time, poll, search_public, search_focus, batch_job,
    )
    received = clock()
    if received.utcoffset() is None or received < started_at:
        raise ValueError("新闻收件早于本次收集起点或缺少时区")
    rows = {}
    invalid = Counter()
    usable = Counter()
    outside = Counter()
    for item in items:
        if item.source not in attempted:
            continue
        if item.source in errors:
            invalid[item.source] += 1
            continue
        try:
            item, original_url = _public_link(item)
            published = datetime.fromtimestamp(item.published_ts, timezone.utc) if item.publication_known else None
            updated = datetime.fromtimestamp(item.updated_ts, timezone.utc) if item.updated_ts is not None else None
            observed = updated or published
            index_clock = details.get(item.source, {}).get("index_clocks", {}).get(item.entry_id, {})
            if "source_indexed_at" in index_clock:
                observed = datetime.fromisoformat(index_clock["source_indexed_at"])
            filed_day = index_clock.get("source_filed_date")
            if filed_day:
                observed = datetime.combine(date.fromisoformat(filed_day), time.min, _CST)
        except (OSError, ValueError, TypeError, OverflowError):
            invalid[item.source] += 1
            continue
        if (not is_https_source(item.url, published_source=True, direct=True)
                or not isinstance(item.title, str) or not item.title.strip() or observed is None or observed > received
                or published is not None and published > observed):
            invalid[item.source] += 1
            continue
        usable[item.source] += 1
        clock_fields = {}
        date_zone = _PUBLIC_DATE_ZONES.get(item.source, _CST)
        if published and item.date_only:
            clock_fields["publication_date"] = published.astimezone(date_zone).date().isoformat()
            if item.source in _PUBLIC_DATE_ZONES:
                clock_fields["publication_timezone"] = date_zone.key
        elif published:
            clock_fields["published_at"] = published.isoformat()
        if since:
            if item.date_only and updated is None:
                day = filed_day or clock_fields.get("publication_date")
                if day and day < since.astimezone(date_zone).date().isoformat():
                    outside[item.source] += 1
                    continue
            elif observed < since:
                outside[item.source] += 1
                continue
        if updated:
            clock_fields["updated_at"] = updated.isoformat()
        if item.entry_id:
            clock_fields["source_item_id"] = item.entry_id
        if original_url:
            clock_fields["original_feed_url"] = original_url
        identity = news_item_digest(item)
        rows[identity] = {
            "candidate_id": identity,
            "feed": item.source,
            "source_url": item.url,
            "headline": item.title,
            "time_precision": "unknown" if published is None else "day" if item.date_only else "timestamp",
            "available_for_review_at": received.isoformat(),
            "official_feed": _is_linked_to_source(item),
            "topics": list(_source_topics(item.source)),
            "discovery_method": details.get(item.source, {}).get("method", "feed"),
            **clock_fields,
            **index_clock,
        }
    counts = Counter(row["feed"] for row in rows.values())
    errors = {**{name: "ValueError: no usable source items" for name in invalid if not usable[name]}, **errors}
    sources_found = []
    for name in sorted(attempted):
        source_row = _source_coverage(name, errors, counts)
        detail = details.get(name, {})
        spec = PUBLIC_SEARCHES.get(name)
        if spec:
            fallback_url, fallback_method = spec.url, spec.method
        elif name in FEEDS:
            fallback_url, fallback_method = FEEDS[name][2], "feed"
        elif name == BATCH_SOURCE:
            fallback_url, fallback_method = "", "filing_batch"
        elif issuer_news.target(name):
            fallback_url, fallback_method = issuer_news.header_url(name), "ticker_query"
        else:
            fallback_url, fallback_method = SZSE_LIST, "ticker_query"
        sources_found.append({
            **source_row, "topics": list(_source_topics(name)),
            "method": detail.get("method", fallback_method),
            "query_url": detail.get("query_url", fallback_url),
            "window_complete": bool(detail.get("window_complete") and name not in errors and not invalid[name]),
            "candidate_count": counts[name], "usable_items": usable[name],
            "outside_window": outside[name], "rejected_items": invalid[name],
            **{key: detail[key] for key in ("response_sha256", "query_fields", "attempt_count", "index_receipts",
                                           "indexed_window_complete", "window_clock_precision",
                                           "partial_error_kind", "partial_http_status", "batch") if key in detail},
        })
    coverage = {}
    for topic, limit in TOPIC_LIMITS.items():
        candidates = set(SOURCE_NAMES) | focus_names | ({BATCH_SOURCE} if filings_edition else set())
        planned = sorted(name for name in candidates if topic in _source_topics(name))
        searched = [row for row in sources_found if topic in row["topics"]]
        successful = [row for row in searched if row["state"] != "取数失败"]
        limits = [limit]
        if len(searched) < len(planned):
            pending = selected - attempted
            if any(topic in _source_topics(name) for name in pending):
                limits.append("取件时间达到批次上限，部分已选来源尚未开始")
            if any(name not in selected for name in planned):
                limits.append("本轮未请求该主题的全部已配置来源")
        if any(not row["window_complete"] for row in successful):
            limits.append("部分来源仅返回近期列表或首屏，未证实完整覆盖起止时窗")
        if any(row["rejected_items"] for row in searched):
            limits.append("部分原始条目无法核实链接或发布时间")
        coverage[topic] = {
            "planned_sources": planned,
            "attempted_sources": [row["name"] for row in searched],
            "successful_sources": [row["name"] for row in successful],
            "failed_sources": [row["name"] for row in searched if row["state"] == "取数失败"],
            "candidate_count": sum(row["candidate_count"] for row in searched),
            "unsearched": limits,
        }
    return {
        "schema_version": 2,
        "started_at": started_at.isoformat(),
        "finished_at": received.isoformat(),
        "since": since.isoformat() if since else None,
        "sources": sources_found,
        "candidates": sorted(rows.values(), key=lambda row: (
            row.get("updated_at") or row.get("published_at") or row.get("source_indexed_at")
            or row.get("publication_date") or row.get("source_filed_date") or "",
            row["candidate_id"],
        ), reverse=True),
        "coverage": coverage,
    }


def _query_since(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("请填写带显式时区的日期和时间")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", choices=SOURCE_NAMES)
    parser.add_argument("--topic", action="append", choices=tuple(TOPIC_LIMITS))
    parser.add_argument("--focus", action="append", default=[], help="补查上市公告，例如 szse_stock:000333、sse_fund:513300 或 us_stock:NVDA@0001045810")
    parser.add_argument("--filings-edition", help="补用本地已实收的当班逐股公告核查回执")
    parser.add_argument("--since", type=_query_since, help="Start time with an explicit timezone")
    parser.add_argument("--wall-time", type=float, default=DEFAULT_WALL_TIME, help="Maximum collection time in seconds (up to 25)")
    args = parser.parse_args(argv)
    print(json.dumps(collect_candidates(
        sources=args.source, topics=args.topic, focus=args.focus, since=args.since, wall_time=args.wall_time,
        filings_edition=args.filings_edition,
    ), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

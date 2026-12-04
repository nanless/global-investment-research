"""Recheck HKEX annual disclosures, share changes and the fixing on a new HK quote date."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request
from zoneinfo import ZoneInfo

if __package__:
    from . import hk_annual_evidence as hk, equity_valuation_check as quotes, research_http
    from .state_transaction import state_write_lock, install_locked
else:
    import hk_annual_evidence as hk, equity_valuation_check as quotes, research_http
    from state_transaction import state_write_lock, install_locked

HKT = ZoneInfo("Asia/Hong_Kong")


def fetch(url):
    return research_http.read(Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept":"application/json"}), 15)


def fixing(goal, download):
    url = f"https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr-notice{goal}.json"
    raw = download(url)
    doc = json.loads(raw)
    row = doc["data"]["vo"]
    day = date.fromisoformat(goal)
    if row["showDateForCn"] != f"{day.year}年{day.month}月{day.day}日":
        raise ValueError("官方汇率发布日与香港交易日不同")
    retrieved_at = datetime.fromtimestamp(int(doc["head"]["ts"]) / 1000, HKT).isoformat(timespec="seconds")
    # Anchor observed_at to CFETS's official 09:15 HKT fixing release for `goal` (verified via showDateForCn)
    observed_at = f"{goal}T09:15:00+08:00"
    usd = re.search(r"1美元对人民币([\d.]+)元", row["price"])
    hkd = re.search(r"1港元对人民币([\d.]+)元", row["price"])
    if not usd or not hkd:
        raise ValueError("人民币中间价缺港币或美元")
    fx = {"source_url": url, "page_url": "https://www.chinamoney.com.cn/chinese/ccprnoticecontent/index.html?searchDate="+goal,
          "source_sha256": sha256(raw).hexdigest(), "date": goal, "observed_at": observed_at,
          "retrieved_at": retrieved_at,
          "source_excerpt": f"1美元对人民币{usd[1]}元，1港元对人民币{hkd[1]}元",
          "cny_per_usd": usd[1], "cny_per_hkd": hkd[1]}
    hk.check_fx(fx, goal)
    return fx


def annual_notice_urls(row, base_day, goal):
    parsed = urlsplit(row["source_query"])
    if parsed.hostname != hk.HKEX or parsed.scheme != "https" or parsed.path != "/search/titleSearchServlet.do":
        raise ValueError("缺港交所发行人原始查询")
    params = dict(parse_qsl(parsed.query))
    if not re.fullmatch(r"\d+", params["stockId"]):
        raise ValueError("港交所发行人标识无效")
    until = date.fromisoformat(goal) - timedelta(days=1)
    since = date.fromisoformat(base_day)
    urls = []
    for level1, level2 in (("10000", "13300"), ("40000", "40100")):
        params.update(fromDate=since.strftime("%Y%m%d"), toDate=until.strftime("%Y%m%d"), rowRange="100",
                      t1code=level1, t2code=level2)
        urls.append(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(params), "")))
    return urls, since, until


def annual_notices(row, base_day, goal, download):
    urls, since, until = annual_notice_urls(row, base_day, goal)
    proofs, notices = [], []
    for url in urls:
        raw = download(url)
        doc = json.loads(raw)
        hits = json.loads(doc["result"])
        if doc["hasNextRow"] or len(hits) != int(doc["recordCnt"]):
            raise ValueError("港交所年度披露索引须继续分页核实")
        proofs.append({"url": url, "sha256": sha256(raw).hexdigest()})
        for hit in hits:
            meeting_day = datetime.strptime(hit["DATE_TIME"], "%d/%m/%Y %H:%M").date()
            if not since <= meeting_day <= until:
                raise ValueError("港交所披露时间超出查询范围")
            code = row["key"].split(":")[1].split(".")[0]
            if code not in re.findall(r"(?<!\d)\d{5}(?!\d)", hit["STOCK_CODE"]):
                raise ValueError("港交所披露对应其他发行人")
            notices.append({"file": hit["FILE_LINK"], "title": hit["TITLE"], "at": hit["DATE_TIME"]})
    return proofs, notices


def refresh_row(original, base_day, goal, download):
    row = original.copy()
    if row.get("exclusion"):
        return row
    try:
        period_end = date.fromisoformat(row["period_end"])
        end = date.fromisoformat(goal)
        if (end - period_end).days > 465:
            raise ValueError("已核年报超过有效回看期，待核更新年报")
        proofs, notices = annual_notices(row, base_day, goal, download)
        row["filing_rechecks"] = proofs
        if notices:
            row["new_filings"] = notices
            raise ValueError("已查到新年度披露，须重核原文盈利和股份类别")
        symbol = f"{int(row['key'].split(':')[1].split('.')[0]):04d}.HK"
        start = period_end - timedelta(days=14)
        url = quotes.yahoo_url(symbol, goal, start)
        raw = download(url)
        # Positive price observations bind the dates of the share-action window to this listing.
        days = {(start + timedelta(days=n)).isoformat() for n in range((end - start).days + 1)}
        by_date, splits = quotes.parse_yahoo(raw, symbol, "HKD", days)
        if not by_date or min(by_date) > row["period_end"] or max(by_date) != goal:
            raise ValueError("股份调整来源未覆盖财年末至本交易日")
        row["action_check"] = {"source_url": url, "source_sha256": sha256(raw).hexdigest(),
                               "first_date": min(by_date), "last_date": max(by_date), "splits": [[d] for d in splits]}
        if any(row["period_end"] < day <= goal for day in splits):
            raise ValueError("财年后有拆合股，须重核每股盈利")
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        row["exclusion"] = str(exc)
    return row


def refresh(root, goal, download=fetch):
    goal_day = date.fromisoformat(goal)
    if goal_day > datetime.now(HKT).date():
        raise ValueError("香港报价日尚未到来")
    folder = root / hk.DIRECTORY
    original_hash, previous = hk.read_bundle_with_digest(root)
    reviewed = hk.require_reviewed_extractions(root, previous, original_hash)
    if previous["goal"] == goal:
        hk.materialize(previous)
        return previous
    if previous["goal"] > goal:
        raise ValueError("不能以较早报价日替换香港年报核查")
    curated = reviewed.stem
    raw = reviewed.read_bytes()
    if sha256(raw).hexdigest() != curated:
        raise ValueError("香港年报人工核稿原件已改变")
    base = json.loads(raw)
    fx = fixing(goal, download)
    with ThreadPoolExecutor(6) as workers:
        rows = list(workers.map(lambda r: refresh_row(r, base["goal"], goal, download), base["rows"]))
    eligible = [r for r in rows if not r.get("exclusion")]
    if not eligible:
        raise ValueError("本交易日没有可核实的香港年报估值，保留上一期证据")
    doc = {"schema": 1, "goal": goal, "captured_at": datetime.now(HKT).isoformat(),
           "last_document_review_sha256": curated, "fx": fx, "rows": rows}
    hk.require_reviewed_extractions(root, doc, curated)
    hk.materialize(doc)
    data = (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    sha = sha256(data).hexdigest()
    with state_write_lock(root):
        latest = json.loads((folder / "latest.json").read_bytes())["sha256"]
        if latest != original_hash:
            raise ValueError("香港年报资料在复核期间发生变化，请重试")
        install_locked(root, [(folder / (sha + ".json"), data),
                              (folder / "latest.json", (json.dumps({"sha256": sha}) + "\n").encode())])
    return doc

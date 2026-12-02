"""逐班核对研究池公司的公告索引，保留查询范围、原件地址和未查成的原因。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from urllib.parse import urlencode, urljoin

if __package__:
    from . import cn_annual_evidence as cn, equity_annual_evidence as sec
    from .edition_inventory import edition_name, funds, check_capture_window
    from .state_transaction import state_read_lock, state_write_lock, install_locked
else:
    import cn_annual_evidence as cn, equity_annual_evidence as sec
    from edition_inventory import edition_name, funds, check_capture_window
    from state_transaction import state_read_lock, state_write_lock, install_locked

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/edition_disclosures")
HK = "https://www1.hkexnews.hk"
HK_SEARCH = HK + "/search/titleSearchServlet.do"
ISSUES = (OSError, ValueError, TypeError, KeyError, IndexError)
CST = cn.CST


def hk_documents(start, end):
    rows, links, hashes = [], [], []
    for day in sorted({start.date(), end.date()}):
        local_day = day.strftime("%Y%m%d")
        url = (
            HK_SEARCH
            + "?"
            + urlencode(
                dict(
                    sortDir=0,
                    sortByOptions="DateTime",
                    category=0,
                    market="SEHK",
                    stockId="",
                    documentType=-1,
                    fromDate=local_day,
                    toDate=local_day,
                    title="",
                    searchType=1,
                    tierID=0,
                    lang="ZH",
                    rowRange=10000,
                )
            )
        )
        raw = cn.request(url)
        data = json.loads(raw)
        lines = json.loads(data["result"])
        if data["hasNextRow"] or len(lines) != int(data["recordCnt"]):
            raise ValueError("港交所当日索引截断")
        links.append(url)
        hashes.append(sha256(raw).hexdigest())
        for row in lines:
            moment = datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M").replace(
                tzinfo=CST
            )
            if start < moment <= end:
                doc = {
                    "at": moment.isoformat(),
                    "precision": "minute",
                    "title": unescape(row["TITLE"]),
                    "url": urljoin(HK, row["FILE_LINK"]),
                }
                for code in set(re.findall(r"(?<!\d)\d{5}(?!\d)", row["STOCK_CODE"])):
                    rows.append((code, doc))
    return links, hashes, rows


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
    if int(doc["cik"]) != int(cik):
        raise ValueError("美国证交会发行人编号不符")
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
    if previous:
        roster = [r["key"] for r in previous["rows"]]
        if len(retained) == len(roster):
            return previous
    missing = [key for key in roster if key not in retained]
    fetch = sec.Downloader()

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
    hk, hk_error = attempt(lambda: hk_documents(start, end)) if any(k.startswith("hk-stock:") for k in missing) else (None, None)
    tickers, sec_error = attempt(lambda: sec.ticker_hints(fetch)) if any(k.startswith("us-stock:") for k in missing) else (None, None)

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
                urls, hashes, all_entries = hk
                entries = [
                    d for symbol, d in all_entries if symbol == code.split(".")[0]
                ]
            else:
                if sec_error:
                    raise ValueError(sec_error)
                ticker_map = tickers[0]
                cik = ticker_map.get(code, ticker_map.get(code.replace(".", "-")))
                if not cik and code in sec.CIK_HINTS:
                    cik = sec.CIK_HINTS[code][0]
                if not cik:
                    raise KeyError("发行人编号待核")
                urls, hashes, entries = usa(code, cik, start, end, fetch)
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
            result["received_at"] = datetime.now(CST).isoformat(timespec="seconds")
            retained[result["key"]] = result
    rows = [retained[key] for key in roster]
    if not rows:
        raise ValueError("公告核查清单为空")
    packet = {
        "version": 1,
        "edition": edition,
        "window_start": start.isoformat(timespec="seconds"),
        "window_end": end.isoformat(timespec="seconds"),
        "captured_at": datetime.now(CST).isoformat(timespec="seconds"),
        "time_note": "巨潮按披露日期给出两日候选。起点日资料保留复核，不能一概计为过去24小时新公告。",
        "rows": rows,
    }
    if parent:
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
            row["status"] != "checked"
            or not row["index_urls"]
            or not row["response_hashes"]
        ):
            raise ValueError("公告缺少官方索引凭证")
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
        "研究池",
        len(data["rows"]),
        "公告索引记录数",
        sum(len(r["documents"]) for r in data["rows"]),
    )
    if not any(r["status"] == "checked" for r in data["rows"]):
        raise SystemExit("所有发行人索引暂不可得，已留存失败回执，可按原窗口续查。")


if __name__ == "__main__":
    main()

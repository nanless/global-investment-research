"""Replay selected official financial statement columns without rewriting earlier versions."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from hashlib import sha256
from html import escape
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit

if __package__:
    from .gir_core.pdf_text import open_pdf_bytes
    from . import cn_annual_evidence, edition_disclosures, non_equity_funds
else:
    from gir_core.pdf_text import open_pdf_bytes
    import cn_annual_evidence, edition_disclosures, non_equity_funds

ROOT = Path(__file__).resolve().parents[1]
FILE = Path("research/quarterly-filings/sample.json")
METRICS = {"revenue": "营业收入", "operating_profit": "经营盈利", "intelligent_cloud_revenue": "智能云分部收入",
           "parent_net_profit": "归属于母公司股东的净利润"}
CLOCKS = ("filing", "public", "received")
EXCHANGES = {
    "hkex_release": ("www1.hkexnews.hk", "www1.hkexnews.hk", "港交所发布"),
    "edgar_acceptance": ("www.sec.gov", "www.sec.gov", "SEC 接收"),
    "sse_index": ("query.sse.com.cn", "www.pingan.com", "上交所索引入库"),
}


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("披露时刻需要明确时区")
    return dt


def load(root=ROOT):
    doc = json.loads((root / FILE).read_bytes())
    if doc.get("schema") != 1 or not isinstance(doc.get("records"), list) or not doc["records"]:
        raise ValueError("季度披露文件无效")
    seen = {}
    periods = set()
    for r in doc["records"]:
        at, reviewed = timestamp(r["recorded_at"]), timestamp(r["verified_at"])
        scope = (r["issuer"], r["period_end"])
        if r["id"] in seen or not date.fromisoformat(r["period_start"]) < date.fromisoformat(r["period_end"]) <= at.date() or at > reviewed:
            raise ValueError("重复记录或财报时钟无效")
        parent = seen.get(r.get("revises"))
        if r.get("revises"):
            if not parent or parent[0] != scope or parent[1] >= at:
                raise ValueError("重列须指向较早的同公司同期间记录")
        elif scope in periods:
            raise ValueError("同一已登记经营期间须标明与旧版本的关系")
        periods.add(scope)
        if r["precision"] not in {"minute","second"} or r["time_basis"] not in EXCHANGES:
            raise ValueError("未识别的官方时钟")
        index_host, doc_host, _ = EXCHANGES[r["time_basis"]]
        for field, host in (("index_url",index_host), ("document_url",doc_host)):
            parsed = urlsplit(r[field])
            if parsed.scheme != "https" or parsed.hostname != host:
                raise ValueError("缺少交易所或监管原文")
        if r.get("document_sha256") and not re.fullmatch("[0-9a-f]{64}",r["document_sha256"]):
            raise ValueError("原件摘要无效")
        if r["currency"] not in {"USD","CNY"} or r["unit"] != "million" or not r["facts"] or any(
                k not in METRICS or type(v) not in (int,float) or not isfinite(v) for k,v in r["facts"].items()):
            raise ValueError("财报字段或计量单位无效")
        if r["time_basis"] == "sse_index":
            proof = r["public_evidence"]
            if (proof["clock"] != "hkex_release" or proof["precision"] != "minute"
                    or timestamp(proof["recorded_at"]) > reviewed or timestamp(r["document_received_at"]) > reviewed
                    or r["facts"] != proof["facts"] or r["issuer"] != "a-share:601318"
                    or proof["issuer"] != "hk-stock:02318.HK"
                    or any(proof[k] != r[k] for k in ("currency","unit","period_end"))
                    or timestamp(proof["recorded_at"]).date() < date.fromisoformat(r["period_end"])):
                raise ValueError("两地上市公司公开业绩金额、身份或时钟不符")
            for field in ("document_url", "index_url"):
                address = urlsplit(proof[field])
                if address.scheme != "https" or address.hostname != "www1.hkexnews.hk":
                    raise ValueError("交叉公告须来自港交所")
            for obj in (r,proof):
                for key in ("index_sha256","document_sha256"):
                    if not re.fullmatch("[a-f0-9]{64}",obj[key]):
                        raise ValueError("A股或交叉公告缺少收件摘要")
                if any(timestamp(obj[k]) < timestamp(obj["recorded_at"]) or timestamp(obj[k]) > reviewed
                       for k in ("index_received_at","document_received_at")):
                    raise ValueError("原件收件时钟晚于核查完成")
        seen[r["id"]] = (scope, at)
    return doc


def replay(rows, cutoff, clock="filing"):
    limit = timestamp(cutoff)
    if clock not in CLOCKS:
        raise ValueError("无效的历史时钟")
    latest = {}
    for r in sorted(rows,key=lambda row:timestamp(row["recorded_at"])):
        when = timestamp(r["recorded_at"])
        if r["precision"] == "minute":
            when += timedelta(minutes=1)
        # SEC acceptance is not an observation of the moment of public dissemination.
        if clock == "received" or clock == "public" and r["time_basis"] == "edgar_acceptance":
            when = max(when, timestamp(r["verified_at"]))
        if clock == "public" and r["time_basis"] == "sse_index":
            # These are the specific financial amounts confirmed in the separately published HK announcement.
            when = timestamp(r["public_evidence"]["recorded_at"]) + timedelta(minutes=1)
        if when <= limit:
            latest[r["issuer"],r["period_end"]] = r
    return list(latest.values())


def tencent_quarter(pdf, column):
    if column not in (0,1):
        raise ValueError("仅核对本季和上年同季")
    with open_pdf_bytes(pdf) as document:
        page = document[0].get_text()
    if not all(s in page for s in ("人民幣百萬元", "截至下列日期止三個月", "未經審核")):
        raise ValueError("腾讯季度报表身份、期间或金额单位变化")
    result = {}
    for key,label in (("revenue","收入"), ("operating_profit","經營盈利")):
        match = re.search(r"^"+label+r"\s*\n([\d,]+)\*?\s*\n([\d,]+)\*?$",page,re.M)
        if not match:
            raise ValueError(f"腾讯财报缺少 {label} 的季度列")
        result[key] = int(match[column+1].replace(",",""))
    return result


def verify_hk(rows):
    docs = {}
    for r in rows:
        if r["time_basis"] != "hkex_release":
            continue
        source = r["document_url"]
        if source not in docs:
            day = timestamp(r["recorded_at"]).replace(hour=0,minute=0,second=0)
            _, _, index = edition_disclosures.hk_documents(day,day.replace(hour=23,minute=59))
            if not any(k == "00700" and item["url"] == source and timestamp(item["at"]) == timestamp(r["recorded_at"]) for k,item in index):
                raise ValueError("港交所索引未找到原公告或公布时刻变化")
            pdf = cn_annual_evidence.request(source)
            if sha256(pdf).hexdigest() != r["document_sha256"]:
                raise ValueError("原公告版本已变化，请单列新版本")
            docs[source] = pdf
        if tencent_quarter(docs[source],r["column"]) != r["facts"]:
            raise ValueError("季度报表的期间列或数字不符")


def pingan_quarter(pdf, period_end, column, *, hong_kong):
    if column not in (0, 1):
        raise ValueError("季度列须为本期或上年同季")
    year = date.fromisoformat(period_end).year + column
    marker = "归属于母公司股东的净利润" if not hong_kong else "歸屬於母公司股東的淨利潤"
    currency = "人民币百万元" if not hong_kong else "人民幣百萬元"
    headings = f"{year}年1-3月{year - 1}年1-3月" if not hong_kong else f"截至3月31日止三個月期間{year}年{year - 1}年"
    with open_pdf_bytes(pdf) as document:
        for number, page in enumerate(document, 1):
            text = page.get_text()
            if headings not in re.sub(r"\s+", "",text):
                continue
            pattern = re.escape(marker) + r"\s*（" + currency + r"）\s*\n\s*([0-9,]+)\s*\n\s*([0-9,]+)"
            cell = re.search(pattern, text)
            if cell:
                return {"parent_net_profit": int(cell[column+1].replace(",",""))}, number
    raise ValueError("未找到对应季度、单位和归母净利润行")


def verify_a_share(rows):
    copies = {}
    for row in rows:
        if row["time_basis"] != "sse_index":
            continue
        proof = row["public_evidence"]
        if row["document_url"] not in copies:
            raw = non_equity_funds.get(row["index_url"], referer="https://www.sse.com.cn/")
            index = json.loads(raw)["result"]
            if not any(item["SECURITY_CODE"] == "601318"
                       and urljoin("https://www.sse.com.cn",item["URL"]) == row["exchange_document_url"]
                       and item["SSEDATE"] == row["filing_date"]
                       and item["ADDDATE"] == timestamp(row["recorded_at"]).strftime("%Y-%m-%d %H:%M:%S") for item in index):
                raise ValueError("上交所索引身份、文件或日期变化")
            clock = timestamp(proof["recorded_at"])
            day = clock.replace(hour=0,minute=0,second=0)
            _, _, index = edition_disclosures.hk_documents(day,day.replace(hour=23,minute=59))
            if not any(code == "02318" and entry["url"] == proof["document_url"]
                       and timestamp(entry["at"]) == clock for code,entry in index):
                raise ValueError("港交所中国平安公告或时钟变化")
            for data in (row, proof):
                content = cn_annual_evidence.request(data["document_url"])
                if sha256(content).hexdigest() != data["document_sha256"]:
                    raise ValueError("中国平安原件字节版本变化，请另存新版本")
                copies[data["document_url"]] = content
        for is_hk,data in ((False,row),(True,proof)):
            facts, page = pingan_quarter(copies[data["document_url"]],row["period_end"],row["column"],hong_kong=is_hk)
            if facts != row["facts"] or page != data["page"]:
                raise ValueError("原件页码或季度列发生变化")


def coverage(root, records):
    roster = json.loads((root / "equity/state/deep_dossiers.json").read_bytes())["dossiers"]
    result = {}
    for market in ("a-share", "us-stock", "hk-stock"):
        pool = {key for key in roster if key.startswith(market + ":")}
        sample = [r for r in records if r["issuer"] in pool]
        issuers = {r["issuer"] for r in sample}
        result[market] = {
            "pool": len(pool), "sampled": len(issuers), "outside_sample": len(pool - issuers),
            "source_documents": len({r["document_url"] for r in sample}),
            "covered_periods": len({(r["issuer"],r["period_end"]) for r in sample}),
            "fields_by_issuer": {field: len({r["issuer"] for r in sample if field in r["facts"]})
                                 for field in METRICS},
            "with_document_sha256": len({r["document_url"] for r in sample if r["document_sha256"]}),
            "with_exchange_public_time": len({r["document_url"] for r in sample if r["time_basis"] == "hkex_release" or r.get("public_evidence")}),
        }
    return result


def render(root):
    if not (root / FILE).is_file():
        return ""
    data = load(root)
    cover = coverage(root, data["records"])
    counts = "；".join(f"{label} {cover[market]['sampled']}/{cover[market]['pool']} 家，"
                       f"{cover[market]['source_documents']} 份原始披露"
                       for market,label in (("a-share","A 股"),("us-stock","美股"),("hk-stock","港股")))
    rows = []
    for r in data["records"]:
        kind = EXCHANGES[r["time_basis"]][2]
        clocks = escape(kind + " " + r["recorded_at"].replace("T"," "))
        extra = ""
        if proof := r.get("public_evidence"):
            clocks += "<br>" + escape("上交所公告日 " + r["filing_date"]) + "<br>" + escape("同数值港交所公告 " + proof["recorded_at"].replace("T"," "))
            extra = (f' <a href="{escape(proof["index_url"],quote=True)}">港交所公布时间</a>'
                     f' <a href="{escape(proof["document_url"],quote=True)}">同步业绩数字</a>')
        facts = "，".join(f"{METRICS[k]} {v:,}" for k,v in r["facts"].items())
        rows.append(
            "<tr><td>"+escape(r["issuer_name"])+"<br>"+escape(r["period_start"]+" 至 "+r["period_end"])+"</td>"
            "<td>"+clocks+"</td>"
            "<td>"+escape(facts+"（百万"+("美元" if r["currency"] == "USD" else "元人民币")+"）")+"</td>"
            "<td>"+escape(r["basis_zh"])+f' <a href="{escape(r["index_url"],quote=True)}">披露时刻</a> '
            f'<a href="{escape(r["document_url"],quote=True)}">财报原文</a>{extra}</td></tr>')
    return ('<section class="factor-section" id="quarterly-disclosures"><h2>公司季度财报的原报数与重列数</h2>'
            f'<p>样本覆盖{counts}。金额为单季。表内保留交易所或监管机构的当地时刻与时区。'
            '表中微软采用美国证券交易委员会（SEC）接收时刻，公开传播秒数待核。腾讯采用港交所公布分钟。'
            '中国平安以公司原件核对上交所索引。另以港交所的独立业绩公告核实同一归母净利润最迟何时已公开。'
            '港股三份原公告均按文件摘要复核；美股原文和接收时间通过监管网站逐项复核，原文件字节未保存。'
            '历史文件于 2026 年 12 月复查。表中只比较已收录文件的列值。微软 2024 年 8 月另有'
            '<a href="https://www.sec.gov/Archives/edgar/data/789019/000119312524204403/d846847d8k.htm">分部调整公告</a>，'
            '后续季报的比较列只能证实该版本的数值，不能确定新口径最早可知时间。</p>'
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>公司与经营期间</th><th>披露记录</th><th>所选项目</th><th>报表口径与来源</th>'
            '</tr></thead><tbody>'+''.join(rows)+'</tbody></table></div></section>')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--as-of")
    parser.add_argument("--clock", choices=CLOCKS, default="filing")
    parser.add_argument("--verify-hk", action="store_true", help="在线复核港交所公告及 PDF 季度列")
    parser.add_argument("--verify-a-share", action="store_true", help="重抓上交所索引、中港两份原文及港交所发布时钟")
    args = parser.parse_args()
    data = load()
    if args.verify_a_share:
        verify_a_share(data["records"])
    if args.verify_hk:
        verify_hk(data["records"])
    rows = replay(data["records"],args.as_of,args.clock) if args.as_of else data["records"]
    print(json.dumps(coverage(ROOT,rows) if args.coverage else rows,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()

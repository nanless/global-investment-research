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
from urllib.parse import urlsplit

if __package__:
    from .gir_core.pdf_text import open_pdf_bytes
    from . import cn_annual_evidence, edition_disclosures
else:
    from gir_core.pdf_text import open_pdf_bytes
    import cn_annual_evidence, edition_disclosures

ROOT = Path(__file__).resolve().parents[1]
FILE = Path("research/quarterly-filings/sample.json")
METRICS = {"revenue": "营业收入", "operating_profit": "经营盈利", "intelligent_cloud_revenue": "智能云分部收入"}
CLOCKS = ("filing", "public", "received")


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
        if r["precision"] not in {"minute","second"} or r["time_basis"] not in {"hkex_release","edgar_acceptance"}:
            raise ValueError("未识别的官方时钟")
        host = "www.sec.gov" if r["time_basis"] == "edgar_acceptance" else "www1.hkexnews.hk"
        for field in ("index_url", "document_url"):
            parsed = urlsplit(r[field])
            if parsed.scheme != "https" or parsed.hostname != host:
                raise ValueError("缺少交易所或监管原文")
        if r.get("document_sha256") and not re.fullmatch("[0-9a-f]{64}",r["document_sha256"]):
            raise ValueError("原件摘要无效")
        if r["currency"] not in {"USD","CNY"} or r["unit"] != "million" or not r["facts"] or any(
                k not in METRICS or type(v) not in (int,float) or not isfinite(v) for k,v in r["facts"].items()):
            raise ValueError("财报字段或计量单位无效")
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


def coverage(root, records):
    roster = json.loads((root / "equity/state/deep_dossiers.json").read_bytes())["dossiers"]
    result = {}
    for market in ("us-stock", "hk-stock"):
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
            "with_exchange_public_time": len({r["document_url"] for r in sample if r["time_basis"] == "hkex_release"}),
        }
    return result


def render(root):
    if not (root / FILE).is_file():
        return ""
    data = load(root)
    cover = coverage(root, data["records"])
    counts = "；".join(f"{label} {cover[market]['sampled']}/{cover[market]['pool']} 家，"
                       f"{cover[market]['source_documents']} 份原始披露"
                       for market,label in (("us-stock","美股"),("hk-stock","港股")))
    rows = []
    for r in data["records"]:
        kind = "港交所发布" if r["time_basis"] == "hkex_release" else "SEC 接收"
        facts = "，".join(f"{METRICS[k]} {v:,}" for k,v in r["facts"].items())
        rows.append(
            "<tr><td>"+escape(r["issuer_name"])+"<br>"+escape(r["period_start"]+" 至 "+r["period_end"])+"</td>"
            "<td>"+escape(kind+" "+r["recorded_at"].replace("T"," "))+"</td>"
            "<td>"+escape(facts+"（百万"+("美元" if r["currency"] == "USD" else "元人民币")+"）")+"</td>"
            "<td>"+escape(r["basis_zh"])+f' <a href="{escape(r["index_url"],quote=True)}">披露时刻</a> '
            f'<a href="{escape(r["document_url"],quote=True)}">财报原文</a></td></tr>')
    return ('<section class="factor-section" id="quarterly-disclosures"><h2>公司季度财报的原报数与重列数</h2>'
            f'<p>样本覆盖{counts}。金额为单季。表内保留交易所或监管机构的当地时刻与时区。'
            '表中微软采用美国证券交易委员会（SEC）接收时刻，公开传播秒数待核。腾讯采用港交所公布分钟。'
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
    args = parser.parse_args()
    data = load()
    if args.verify_hk:
        verify_hk(data["records"])
    rows = replay(data["records"],args.as_of,args.clock) if args.as_of else data["records"]
    print(json.dumps(coverage(ROOT,rows) if args.coverage else rows,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()

"""Reparse the three initial earnings examples from their privately retained original bytes."""

import argparse
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.gir_core.pdf_text import open_pdf_bytes
from scripts.models_v2.equity_financial_evidence import (
    REVIEWED_INDEX_PAGES, fundamental_assessment, read_releases,
)


def decimal(text):
    value = text.strip().replace(",", "")
    return float(f"-{value[1:-1]}" if value.startswith("(") else value)


def pdf_rows(raw, identity, lines):
    result = {}
    with open_pdf_bytes(raw) as doc:
        if identity not in doc[0].get_text():
            raise ValueError("PDF 原件首页证券身份不匹配")
        for metric, (page, label) in lines.items():
            text = doc[page - 1].get_text()
            match = re.search(label + r"\s*\n([(),\d.\-]+)\s*\n([(),\d.\-]+)\s*\n", text)
            if not match:
                raise ValueError(f"原件第 {page} 页缺少可比财务行 {metric}")
            result[metric] = [decimal(cell) for cell in match.groups()]
    return result


def crm_rows(raw):
    source = raw.decode()
    if not re.search(r"\bSalesforce,? Inc\.", source, re.I) or "October 31, 2026" not in source:
        raise ValueError("SEC 财务附件发行人或期间不匹配")
    labels = {"Total revenues": "revenue", "Income from operations": "operating_profit",
              "Net cash provided by operating activities": "operating_cash_flow"}
    result = {}
    for html_row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", source, re.I | re.S):
        cells = [unescape(re.sub(r"<[^>]+>", "", value)).strip()
                 for value in re.findall(r"<td\b[^>]*>(.*?)</td>", html_row, re.I | re.S)]
        metric = labels.get(cells[0]) if cells else None
        amounts = [decimal(cell) for cell in cells[1:] if re.fullmatch(r"[(),\-\d.]+", cell)]
        if metric and metric not in result and len(amounts) == 4:
            result[metric] = amounts[:2]
    return result


PARSERS = {
    "a-share:600519": ("600519.pdf", lambda raw: pdf_rows(raw, "证券代码：600519", {
        "revenue": (8, "其中：营业收入"),
        "operating_profit": (9, r"三、营业利润[^\n]*\n列）"),
        "operating_cash_flow": (11, "经营活动产生的现金流量净额"),
    })),
    "hk-stock:00700.HK": ("00700.HK.pdf", lambda raw: pdf_rows(raw, "股份代號：700", {
        "revenue": (1, r"(?m)^收入"),
        "operating_profit": (1, r"(?m)^經營盈利"),
    })),
    "us-stock:CRM": ("CRM.htm", crm_rows),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("originals", type=Path, help="Directory containing the three financial releases and HSI-review.pdf.")
    args = parser.parse_args()
    doc = read_releases(ROOT)
    result = {}
    for row in doc["releases"]:
        if row["source"].get("method"):
            continue
        filename, parse = PARSERS[row["security"]]
        raw = (args.originals / filename).read_bytes()
        source = row["source"]
        if len(raw) != source["bytes"] or sha256(raw).hexdigest() != source["sha256"]:
            raise ValueError(f"{filename} 字节数或 SHA-256 与回执不符")
        if parse(raw) != row["metrics"]:
            raise ValueError(f"{filename} 重算财务口径与留档不符")
        result[row["security"]] = fundamental_assessment(row)
    index_raw = (args.originals / "HSI-review.pdf").read_bytes()
    observations = {}
    with open_pdf_bytes(index_raw) as review:
        for row in doc["index_exposure_observations"]:
            source = row["source"]
            if len(index_raw) != source["bytes"] or sha256(index_raw).hexdigest() != source["sha256"]:
                raise ValueError("恒生指数公司资产权重原件与回执不符")
            page, title = REVIEWED_INDEX_PAGES[row["index"]]
            text = review[source["page"] - 1].get_text()
            if source["page"] != page or text.strip().splitlines()[0] != title:
                raise ValueError("恒生指数附件页码与指数名称不符")
            match = re.search(r"\n700\n腾讯控股\n70\n(\d+\.\d+)\n(\d+\.\d+)\n", text)
            if not match or float(match[1]) != row["observed_constituent_weight_pct"]:
                raise ValueError("恒生指数公司调样前腾讯权重与原件不符")
            observations[row["index"]] = float(match[1])
    result["index_pre_review_weight_observations"] = observations
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

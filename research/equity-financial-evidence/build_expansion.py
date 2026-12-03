"""Recheck locally retained official releases and build the v2 equity financial input."""

import argparse
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from parse_exchange import business_series, documented_business_events, hk_results, mainland_ytd, us_results
from scripts.company_event_research import company_view
from scripts.models_v2.equity_financial_evidence import read_releases


HK = {
    "01810.HK": ("2026-11-24", "quarter", "CNY", "IFRS"),
    "09988.HK": ("2026-11-19", "quarter", "CNY", "US_GAAP"),
    "01347.HK": ("2026-11-05", "nine_months", "CNY", "PRC_GAAP"),
    "00388.HK": ("2026-11-06", "nine_months", "HKD", "IFRS"),
}
US = {
    "NVDA": ("2026-11-17", "2026-07-27", "2026-10-25", "2025-07-28", "2025-10-26"),
    "AMD": ("2026-11-03", "2026-06-28", "2026-09-26", "2025-06-29", "2025-09-27"),
    "MSFT": ("2026-10-28", "2026-07-01", "2026-09-30", "2025-07-01", "2025-09-30"),
    "AMZN": ("2026-10-29", "2026-07-01", "2026-09-30", "2025-07-01", "2025-09-30"),
}


def read_receipt(folder, code, extension):
    receipt = json.loads((folder / f"{code}.json").read_bytes())
    raw = (folder / f"{code}.{extension}").read_bytes()
    if len(raw) != receipt["byte_length"] or sha256(raw).hexdigest() != receipt["source_sha256"]:
        raise ValueError(f"{code} 原件字节与收件摘要不符")
    return receipt, raw


def source_record(receipt, method, published_on, locator):
    original = datetime.fromisoformat(receipt["received_at"])
    coarse = "." not in receipt["received_at"]
    # A recorded whole second does not identify when within that second the response ended.
    verified_by = original + timedelta(seconds=1) if coarse else original
    return {
        "url": receipt["url"], "sha256": receipt["source_sha256"], "bytes": receipt["byte_length"],
        "received_at": verified_by.isoformat(), "original_recorded_at": original.isoformat(),
        "receipt_precision": "second_upper_bound" if coarse else "timestamp",
        "published_on": published_on, "method": method, "locator": locator,
    }


def quarter_period(kind, currency, scale, accounting, dates=None):
    start, end, prior_start, prior_end = dates or (
        ("2026-01-01", "2026-09-30", "2025-01-01", "2025-09-30") if kind == "nine_months"
        else ("2026-07-01", "2026-09-30", "2025-07-01", "2025-09-30")
    )
    return {"kind": kind, "start": start, "end": end, "prior_start": prior_start,
            "prior_end": prior_end, "currency": currency, "scale": scale, "accounting": accounting}


def cninfo_identity(folder, code, receipt):
    raw = (folder / f"{code}.index").read_bytes()
    if sha256(raw).hexdigest() != receipt["index_sha256"]:
        raise ValueError(f"{code} 公告索引摘要不符")
    filename = receipt["url"].removeprefix("https://static.cninfo.com.cn/")
    doc = json.loads(raw)
    if doc.get("hasMore") or not any(
        row["secCode"] == code and row["adjunctUrl"] == filename
        and re.search(r"2026年第三季度报告(?:[（(]修订[）)])?$", re.sub(r"<[^>]*>|\s+", "", row["announcementTitle"]))
        for row in doc.get("announcements") or []
    ):
        raise ValueError(f"{code} 巨潮正式索引缺少相同代码和季报原件")
    return {"listing_sha256": receipt["index_sha256"], "listing_received_at": receipt["indexed_at"]}


def build(folder):
    previous = read_releases(ROOT)
    selected = [row for row in previous["releases"] if not row["source"].get("method")]
    companies = company_view(ROOT)
    registry, issues = {}, {}

    def append(security, source, period, metrics, raw, identity=None, special=None):
        market, code = security.split(":", 1)
        company = companies.get(security)
        if company is None:
            raise ValueError(f"{security} 不是既有已登记标的")
        sectors = None
        if company["sector_basis"] == "issuer_evidence":
            sectors = {
                "name": company["sector"], "url": company["sector_source_url"],
                "observed_on": company["sector_observed_on"], "available_at": company["available_at"],
                "classification": company["sector_source"],
            }
        registry[source["sha256"]] = {"url": source["url"], "securities": [security],
                                      "method": source["method"], **(identity or {})}
        row = {"market": market, "security": security, "source": source, "period": period,
               "metrics": metrics, "sector": sectors}
        if company.get("sector") in {"银行", "非银金融"}:
            row["cash_flow_exception"] = "金融机构经营现金流含资金业务变化，单列观察，不能单独判定经营质量。"
        if series := business_series(raw, security):
            row["business_series"] = series
        if events := documented_business_events(raw, security):
            row["business_events"] = events
        selected.append({**row, **(special or {})})

    for path in sorted(folder.glob("[0-9][0-9][0-9][0-9][0-9][0-9].pdf")):
        code = path.stem
        try:
            receipt, raw = read_receipt(folder, code, "pdf")
            identity = cninfo_identity(folder, code, receipt)
            metrics, scale, loc = mainland_ytd(raw, code)
            source = source_record(receipt, "cninfo_quarterly", receipt["published_on"],
                                   f"第 {loc[0]}、{loc[1]} 页，合并损益与现金流年前三季对照")
            append(f"a-share:{code}", source, quarter_period("nine_months", "CNY", scale, "PRC_GAAP"),
                   metrics, raw, identity)
        except ValueError as exc:
            issues[f"a-share:{code}"] = str(exc)
    for code, (published, kind, currency, accounting) in HK.items():
        receipt, raw = read_receipt(folder, code, "raw")
        metrics, scale, locator = hk_results(raw, code)
        source = source_record(receipt, "hkex_pdf", published, locator)
        special = {"revenue_measure": "收入及其他收益"} if code == "00388.HK" else {}
        append(f"hk-stock:{code}", source, quarter_period(kind, currency, scale, accounting), metrics, raw, special=special)
    for code, (published, *dates) in US.items():
        receipt, raw = read_receipt(folder, code, "html")
        metrics = us_results(raw, code)
        basis = "持续经营现金流" if code == "AMD" else "经营现金流量"
        source = source_record(receipt, "issuer_ir", published, f"收入口径与营业利润均取 GAAP 同季列，{basis}按同期表")
        append(f"us-stock:{code}", source, quarter_period("quarter", "USD", "millions", "US_GAAP", dates), metrics, raw)
    return {"schema_version": 2, "releases": selected, "reviewed_documents": registry,
            "index_exposure_observations": previous["index_exposure_observations"], "rejected_documents": issues}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("originals", type=Path)
    args = ap.parse_args()
    print(json.dumps(build(args.originals), ensure_ascii=False, indent=2))

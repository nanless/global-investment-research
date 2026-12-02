"""Validate full-year HK-listed ordinary-share earnings and quote-day currency translation.

The default check uses Python's standard library and the archived evidence.
check-documents optionally checks the PDF bytes and quoted lines using PyMuPDF.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .state_transaction import state_read_lock
else:
    from state_transaction import state_read_lock

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = Path("equity/state/hk_annual_evidence")
UNITS = {
    "HKD": ("HKD", 1),
    "HKc": ("HKD", 100),
    "USD": ("USD", 1),
    "USc": ("USD", 100),
    "CNY": ("CNY", 1),
    "CNc": ("CNY", 100),
}
HEX = re.compile(r"[0-9a-f]{64}")
HKEX = "www1.hkexnews.hk"


def read_bundle(root):
    root = Path(root)
    with state_read_lock(root):
        folder = root / DIRECTORY
        digest = json.loads((folder / "latest.json").read_bytes())["sha256"]
        if not HEX.fullmatch(digest):
            raise ValueError("年报凭证索引失效")
        raw = (folder / (digest + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("年报凭证摘要不符")
        return json.loads(raw)


def reported_eps(number, unit):
    if (
        not re.fullmatch(r"(?:\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\))", number)
        or unit not in UNITS
    ):
        raise ValueError("每股盈利符号或计量单位不符")
    currency, denom = UNITS[unit]
    amount = Decimal(number.strip("()")) / denom
    return currency, (-amount if number.startswith("(") else amount)


def check_fx(fx, goal):
    observation = datetime.fromisoformat(fx["observed_at"])
    if observation.tzinfo is None:
        raise ValueError("汇率时点缺少时区")
    observation = observation.astimezone(ZoneInfo("Asia/Hong_Kong"))
    if fx.get("retrieved_at"):
        retrieved = datetime.fromisoformat(fx["retrieved_at"])
        if retrieved.tzinfo is None or retrieved < observation:
            raise ValueError("人民币中间价收件时刻早于官方公布时刻")
    if (
        fx["date"] != goal
        or observation.date().isoformat() != goal
        or observation.hour >= 16
        or fx["source_url"]
        != f"https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr-notice{goal}.json"
        or not HEX.fullmatch(fx["source_sha256"])
    ):
        raise ValueError("人民币中间价的日期、出处或观察时刻不符")
    usd = Decimal(fx["cny_per_usd"])
    hkd = Decimal(fx["cny_per_hkd"])
    if (
        min(usd, hkd) <= 0
        or f"1美元对人民币{usd}元，1港元对人民币{hkd}元" != fx["source_excerpt"]
    ):
        raise ValueError("人民币中间价的方向或原文不符")
    return {"HKD": Decimal(1), "CNY": Decimal(1) / hkd, "USD": usd / hkd}


def materialize(bundle):
    if bundle["schema"] != 1:
        raise ValueError("年报凭证版本异常")
    goal = bundle["goal"]
    quote_day = date.fromisoformat(goal)
    rates = check_fx(bundle["fx"], goal)
    rows = {}
    seen = set()
    for r in bundle["rows"]:
        key = r["key"]
        if key in seen or not re.fullmatch(r"hk-stock:\d{5}\.HK", key):
            raise ValueError("港股代码重复或格式异常")
        seen.add(key)
        if r.get("exclusion"):
            continue
        period_end = date.fromisoformat(r["period_end"])
        filed = date.fromisoformat(r["filed"])
        source = urlsplit(r["source_url"])
        filing_time = datetime.fromisoformat(r["filing_time"])
        if (
            filing_time.tzinfo is None
            or filing_time.astimezone(ZoneInfo("Asia/Hong_Kong")).date() != filed
        ):
            raise ValueError("披露时刻与交易所日期不符")
        if (
            source.scheme != "https"
            or source.hostname != HKEX
            or not re.fullmatch(
                r"/listedco/listconews/sehk/\d{4}/\d{4}/\d{13}\.pdf", source.path
            )
            or not HEX.fullmatch(r["source_pdf_sha256"])
            or r["page"] < 1
            or not (period_end < filed < quote_day)
            or (quote_day - period_end).days > 465
        ):
            raise ValueError("全年披露的出处、日期或页码异常")
        if (
            r["share_basis"]
            not in (
                "普通股每股法定摊薄盈利",
                "发行人明确无潜在普通股，基本EPS等于摊薄等值",
            )
            or r["reported_number"] not in r["quote"]
        ):
            raise ValueError("普通股EPS原数或口径缺失")
        if "等值" in r["share_basis"] and (
            r.get("support_page", 0) < 1
            or r.get("support_quote")
            != "there were no potential ordinary shares in issue"
        ):
            raise ValueError("摊薄等值缺发行人直接说明")
        action = r["action_check"]
        if (
            action["first_date"] > r["period_end"]
            or action["last_date"] != goal
            or any(r["period_end"] < item[0] <= goal for item in action["splits"])
        ):
            raise ValueError("报告期后股本拆合记录需要复核")
        currency, value = reported_eps(r["reported_number"], r["unit"])
        fx = bundle["fx"]
        use_fx = currency != "HKD"
        rows[key] = {
            "value": float(round(value * rates[currency], 8)),
            "currency": "HKD",
            "original_value": float(value),
            "original_currency": currency,
            "fx_rate": float(rates[currency]),
            "fx_date": fx["date"] if use_fx else None,
            "fx_url": fx["source_url"] if use_fx else None,
            "fx_observed_at": fx["observed_at"] if use_fx else None,
            "period_end": r["period_end"],
            "filed": r["filed"],
            "filed_at": r["filing_time"],
            "source_url": f"{r['source_url']}#page={r['page']}",
            "source_pdf_sha256": r["source_pdf_sha256"],
            "quote": r["quote"],
            "reported_unit": r["unit"],
            "share_basis": r["share_basis"],
            "action_checked_through": goal,
            "action_source": action["source_url"],
            "review_note": r["review_note"],
            "support_url": f"{r['source_url']}#page={r['support_page']}"
            if r.get("support_page")
            else None,
        }
    return rows


def load_verified(root=ROOT, as_of=None):
    """Return direct keyed EPS dictionaries; date changes require fresh FX and action checks."""
    bundle = read_bundle(root)
    records = materialize(bundle)
    if as_of is not None and str(as_of) != bundle["goal"]:
        return {}
    return records


def check_documents(bundle, cache_dir=None):
    """Compare the saved whole-document digest, and the selected line on its original PDF page."""
    import pymupdf

    def check(row):
        if "source_pdf_sha256" not in row:
            return 0
        code = row["key"].split(":")[1].split(".")[0]
        if cache_dir:
            data = (Path(cache_dir) / (code + ".pdf")).read_bytes()
        else:
            req = Request(row["source_url"], headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=40) as response:
                data = response.read()
        if hashlib.sha256(data).hexdigest() != row["source_pdf_sha256"]:
            raise ValueError(f"{code} 发行人PDF有修订，需另行复查")
        if "page" in row:
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                page = doc[row["page"] - 1].get_text("text", sort=True)
                if row.get("support_page"):
                    note = doc[row["support_page"] - 1].get_text("text", sort=True)
                    if row["support_quote"] not in " ".join(note.split()):
                        raise ValueError(f"{code} 无潜在普通股说明与原页不符")
            if row["quote"] not in [
                " ".join(line.split()) for line in page.splitlines()
            ]:
                raise ValueError(f"{code} 原页未找到封存的EPS行")
        return 1

    # PyMuPDF is not thread safe. Open and check one PDF at a time.
    return sum(check(row) for row in bundle["rows"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", nargs="?", default="check", choices=["check", "check-documents", "refresh"]
    )
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--quote-date", type=date.fromisoformat, help="香港已收盘的交易日")
    args = parser.parse_args()
    if (args.command == "refresh") != bool(args.quote_date):
        parser.error("refresh 需要 --quote-date，其他模式读取已存资料")
    if args.command == "refresh":
        if __package__:
            from . import hk_annual_refresh
        else:
            import hk_annual_refresh
        bundle = hk_annual_refresh.refresh(args.root, args.quote_date.isoformat())
    else:
        bundle = read_bundle(args.root)
    rows = materialize(bundle)
    result = {
        "quote_date": bundle["goal"],
        "total": len(bundle["rows"]),
        "covered": len(rows),
        "positive": sum(r["value"] > 0 for r in rows.values()),
        "currency": dict(Counter(r["original_currency"] for r in rows.values())),
        "gaps": {
            r["key"]: r["exclusion"] for r in bundle["rows"] if r.get("exclusion")
        },
    }
    if args.command == "check-documents":
        result["originals_checked"] = check_documents(bundle, args.cache_dir)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()

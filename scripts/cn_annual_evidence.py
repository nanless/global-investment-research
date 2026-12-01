"""核对巨潮披露的 A 股年度报告摘要及其稀释每股收益。门户离线复算仅用标准库。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock
import re
import time
import unicodedata
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .state_transaction import install_locked, state_read_lock, state_write_lock
    from .equity_valuation_check import encoded, read_snapshot
else:
    from state_transaction import install_locked, state_read_lock, state_write_lock
    from equity_valuation_check import encoded, read_snapshot

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/cn_annual_evidence")
CST = ZoneInfo("Asia/Shanghai")
SEARCH = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
LIST = "https://www.cninfo.com.cn/new/data/szse_stock.json"
NUM = r"[-−－]?\s*\d+(?:\.\d+)?"
HEADER = re.compile(r"2025\s*年(?:度|末)?[\s本报告期]*2024\s*年")
DATE_2025 = "2025-12-31"


def request(url, data=None):
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://www.cninfo.com.cn/",
        "X-Requested-With": "XMLHttpRequest",
    }
    for attempt in range(3):
        try:
            with urlopen(
                Request(
                    url, None if data is None else urlencode(data).encode(), headers
                ),
                timeout=12,
            ) as res:
                return res.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def read_values(row):
    # Keep the original newline so a missing current-period cell cannot shift a prior year left.
    text = unicodedata.normalize("NFKC", row)
    tag = re.search(
        r"稀释\s*每\s*股\s*收\s*益\s*\(\s*(?:人民币)?元\s*/\s*股\s*\)", text
    )
    if not tag:
        return None
    after = text[tag.end() :]
    item = re.match(r"\s*(" + NUM + r")(?=\s|$)", after)
    if item is None:
        return None
    return float(compact(item[1]).replace("−", "-"))


def extract(raw, code):
    # Only the optional network refresh needs a PDF text extractor.
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    pdf = fitz.open(stream=raw, filetype="pdf")
    pages = [p.get_text() for p in pdf]
    front = compact("".join(pages[:4]))
    if code not in front or "2025年年度报告摘要" not in front:
        raise ValueError("原件证券代码或年度摘要标题待核")
    for i, page in enumerate(pages):
        lines = page.splitlines()
        for j in range(len(lines)):
            if "稀释" not in lines[j]:
                continue
            row = "\n".join(lines[j : j + 7])
            value = read_values(row)
            if value is None:
                continue
            preceding = (pages[i - 1] if i else "") + "\n" + "\n".join(lines[:j])
            heads = list(HEADER.finditer(preceding))
            if not heads:
                continue
            header = preceding[heads[-1].start() : heads[-1].end()]
            if "基本每股收益" not in compact(preceding)[-350:]:
                continue
            # Keep a second independent reading of the column positions on the page.
            words = pdf[i].get_text("words")
            amounts = [
                w
                for w in words
                if re.fullmatch(NUM, str(w[4]))
                and float(compact(w[4]).replace("−", "-")) == value
            ]
            if not amounts:
                continue
            matches = [
                b
                for b in pdf[i].get_text("blocks")
                if "稀释" in b[4] and "每股" in compact(b[4])
            ]
            if not matches:
                continue
            left = matches[-1]
            cells = sorted(
                [
                    w
                    for w in words
                    if w[0] >= left[0] + 20
                    and left[1] - 2 <= (w[1] + w[3]) / 2 <= left[3] + 2
                    and re.fullmatch(NUM, str(w[4]))
                ],
                key=lambda w: w[0],
            )
            if not cells or float(compact(cells[0][4]).replace("−", "-")) != value:
                continue
            return {
                "page": i + 1,
                "header": header,
                "row": row,
                "first_numeric_cell": cells[0][4],
                "value": value,
            }
    raise ValueError("原件未找到顺序与版面相符的2025年稀释每股收益行")


def capture(root):
    with state_read_lock(root):
        snap = read_snapshot(root)
    goal = snap["goals"]["a-share"]
    if not DATE_2025 < goal:
        raise ValueError("该批仅适用于2025年年报公布后")
    issuers = {r["code"]: r for r in json.loads(request(LIST))["stockList"]}

    pdf_lock = Lock()

    def one(r):
        code = r["code"]
        out = {"code": code, "name": r["name"]}
        try:
            issuer = issuers[code]
            params = {
                "pageNum": 1,
                "pageSize": 30,
                "column": "szse",
                "tabName": "fulltext",
                "plate": "",
                "stock": code + "," + issuer["orgId"],
                "searchkey": "2025年年度报告摘要",
                "category": "",
                "seDate": "2026-01-01~" + goal,
                "isHLtitle": "false",
                "sortName": "time",
                "sortType": "desc",
            }
            reply = json.loads(request(SEARCH, params))
            choices = []
            for a in reply.get("announcements") or []:
                title = compact(re.sub("<[^>]*>", "", a["announcementTitle"]))
                if (
                    a["secCode"] == code
                    and "2025年年度报告摘要" in title
                    and "英文" not in title
                    and "公告" not in title
                    and not any(x in title for x in ("半年", "季度", "取消", "撤回"))
                ):
                    choices.append(a)
            if not choices or reply.get("hasMore"):
                raise ValueError("未定位完整的年度摘要清单")
            a = max(choices, key=lambda r: r["announcementTime"])
            filed = (
                datetime.fromtimestamp(a["announcementTime"] / 1000, CST)
                .date()
                .isoformat()
            )
            if filed >= goal:
                raise ValueError("同日或较后公开")
            path = a["adjunctUrl"]
            if not re.fullmatch(r"finalpage/[\d-]+/\d+\.[pP][dD][fF]", path):
                raise ValueError("原件路径无效")
            url = "https://static.cninfo.com.cn/" + path
            out.update(source_url=url, filed=filed, title=a["announcementTitle"])
            raw = request(url)
            with pdf_lock:
                table_row = extract(raw, code)
            out.update(table_row, document_sha256=sha256(raw).hexdigest())
        except (OSError, ValueError, KeyError, RuntimeError, IndexError) as exc:
            out["issue"] = str(exc)[:180]
        return out

    universe = [r for r in snap["securities"] if r["market"] == "a-share"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(one, universe))
    data = {
        "goal": goal,
        "retrieved_at": datetime.now(CST).isoformat(timespec="seconds"),
        "rows": rows,
    }
    raw = encoded(data)
    key = sha256(raw).hexdigest()
    evaluate(data)
    with state_write_lock(root):
        install_locked(
            root,
            [
                (root / DIR / (key + ".json"), raw),
                (root / DIR / "latest.json", encoded({"sha256": key})),
            ],
        )
    return data


def evaluate(data):
    seen = set()
    result = {}
    for r in data["rows"]:
        code = r["code"]
        if not re.fullmatch(r"\d{6}", code) or code in seen:
            raise ValueError("公司代码重复或无效")
        seen.add(code)
        if "issue" in r:
            continue
        if not (
            HEADER.search(r["header"])
            and read_values(r["row"])
            == r["value"]
            == float(compact(r["first_numeric_cell"]).replace("−", "-"))
            and DATE_2025 <= r["filed"] < data["goal"]
            and r["page"] > 0
            and re.fullmatch(r"[0-9a-f]{64}", r["document_sha256"])
            and re.fullmatch(
                r"https://static\.cninfo\.com\.cn/finalpage/[\d-]+/\d+\.[pP][dD][fF]",
                r["source_url"],
            )
        ):
            raise ValueError("年度稀释每股收益凭证无效")
        result["a-share:" + code] = {
            "value": r["value"],
            "currency": "CNY",
            "period_end": DATE_2025,
            "filed": r["filed"],
            "source_url": r["source_url"] + "#page=" + str(r["page"]),
        }
    return result


def load_verified(root, *, as_of=None):
    key = json.loads((root / DIR / "latest.json").read_bytes())["sha256"]
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("摘要无效")
    raw = (root / DIR / (key + ".json")).read_bytes()
    if sha256(raw).hexdigest() != key:
        raise ValueError("来源记录摘要不符")
    data = json.loads(raw)
    if as_of is not None and datetime.fromisoformat(data["retrieved_at"]) > as_of:
        return {}
    result = evaluate(data)
    manual_path = root / DIR / "manual_2025.json"
    manual_raw = manual_path.read_bytes()
    if (
        sha256(manual_raw).hexdigest()
        != manual_path.with_suffix(".sha256").read_text().strip()
    ):
        raise ValueError("逐页复核原文摘要不符")
    manual = json.loads(manual_raw)
    if as_of is not None and datetime.fromisoformat(manual["reviewed_at"]) > as_of:
        return result
    scope = {r["code"] for r in data["rows"]}
    manual_seen = set()
    for r in manual["rows"]:
        code = r["code"]
        clean = unicodedata.normalize("NFKC", r["excerpt"])
        # A superscript or parenthesized footnote may precede the 2025 column.
        first = re.search(r"(?<![.(\d])([-−]?\d+\.\d+)(?![\d])", clean)
        if (
            code in manual_seen
            or "稀释" not in clean
            or not first
            or float(first[1].replace("−", "-")) != r["value"]
            or r["period_end"] != DATE_2025
            or r["currency"] != "CNY"
            or not DATE_2025 <= r["filed"] < data["goal"]
            or r["page"] < 1
            or not re.fullmatch(r"[a-f0-9]{64}", r["document_sha256"])
            or not re.fullmatch(
                r"https://static\.cninfo\.com\.cn/finalpage/[\d-]+/\d+\.[pP][dD][fF]",
                r["source_url"],
            )
        ):
            raise ValueError("逐页复核的公司、财年、单位或数值有误")
        manual_seen.add(code)
        if code not in scope:
            continue
        key = "a-share:" + code
        if key in result and result[key]["value"] != r["value"]:
            raise ValueError("同年度自动提取与人工原件不符")
        result[key] = {k: r[k] for k in ("value", "filed", "period_end", "currency")}
        result[key]["source_url"] = r["source_url"] + "#page=" + str(r["page"])
    return result


def share_adjustments(root, *, as_of=None):
    path = root / DIR / "share_adjustments_2026.json"
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != path.with_suffix(".sha256").read_text().strip():
        raise ValueError("股本调整材料摘要不符")
    data = json.loads(raw)
    if as_of is not None and datetime.fromisoformat(data["checked_at"]) > as_of:
        return {}
    result = {}
    for row in data["rows"]:
        key = "a-share:" + row["code"]
        ratio = row["numerator"] / row["denominator"]
        if (
            key in result
            or ratio <= 0
            or abs(ratio - row["secondary_numerator"] / row["secondary_denominator"])
            > 1e-8
        ):
            raise ValueError("股本调整两源口径有误")
        if row["can_adjust"]:
            if (
                row["already_in_original_annual_eps"] is not False
                or len(row["cross_checks"]) < 2
                or not all(c["within_published_rounding"] for c in row["cross_checks"])
                or abs(row["raw_diluted_eps"] / ratio - row["adjusted_diluted_eps"])
                > 1e-8
            ):
                raise ValueError("股本调整与披露盈利口径冲突")
        result[key] = row
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("capture", "check"))
    if p.parse_args().action == "capture":
        capture(ROOT)
    print("可复算年报稀释每股收益", len(load_verified(ROOT)))

"""Replay the documented conversion and call terms of an archived SSE convertible bond."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path("research/convertible-call-history/113047.json")
EXCHANGE = ZoneInfo("Asia/Shanghai")
CLOCKS = ("public", "index", "received")
CONVERSION = ("annual-adjustment", "conversion-revision")


def instant(text):
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise ValueError("timestamp needs an explicit offset")
    return value


def disclosed_by(row):
    """A dated notice is conservatively usable after the end of its exchange day."""
    return datetime.combine(date.fromisoformat(row["disclosed_date"]) + timedelta(days=1), time(), EXCHANGE)


def available_at(row, clock):
    if clock == "public":
        return disclosed_by(row)
    if clock == "index":
        return instant(row["exchange_index"]["index_added_at"])
    if clock == "received":
        return instant(row["received_at"])
    raise ValueError(f"unknown clock: {clock}")


def _official_url(link, host):
    target = urlsplit(link)
    return target.scheme == "https" and target.netloc == host and not target.fragment


def _digest(value):
    return re.fullmatch(r"[0-9a-f]{64}", value) is not None


def load(root=ROOT):
    data = json.loads((root / MANIFEST).read_bytes())
    if data["schema"] != 1 or data["instrument"]["bond_code"] != "113047":
        raise ValueError("unsupported disclosure archive")
    ids = set()
    for row in data["sources"]:
        public_date = date.fromisoformat(row["disclosed_date"])
        added = available_at(row, "index")
        received = available_at(row, "received")
        sse = row["exchange_index"]
        if (
            row["id"] in ids
            or not _official_url(row["url"], "static.cninfo.com.cn")
            or not re.fullmatch(r"/finalpage/" + public_date.isoformat() + r"/[0-9]+\.PDF", urlsplit(row["url"]).path)
            or not _official_url(sse["url"], "query.sse.com.cn")
            or not _official_url(sse["index_document_url"], "www.sse.com.cn")
            or not _digest(row["sha256"])
            or not _digest(sse["sha256"])
            or added.astimezone(EXCHANGE).date() > public_date
            or received < disclosed_by(row)
            or instant(sse["received_at"]) < disclosed_by(row)
        ):
            raise ValueError(f"invalid disclosure receipt: {row['id']}")
        ids.add(row["id"])
    return data


def announced_cash(terms):
    face = Decimal(terms["face_cny_per_bond"])
    coupon = Decimal(terms["coupon_pct"]) / 100
    start = date.fromisoformat(terms["interest_base_date"])
    end = date.fromisoformat(terms["scheduled_payment_date"])
    days = (end - start).days
    if days != terms["accrual_days"]:
        raise ValueError("date interval and stated accrued days differ")
    precision = Decimal("0.0001")
    interest = (face * coupon * days / 365).quantize(precision, rounding=ROUND_HALF_UP)
    withheld = Decimal(terms["individual_interest_tax_pct_in_notice"]) / 100
    gross = face + interest
    net = (face + interest * (1 - withheld)).quantize(precision, rounding=ROUND_HALF_UP)
    return gross, net


def replay(data, cutoff, clock="public"):
    when = instant(cutoff)
    if clock not in CLOCKS:
        raise ValueError(f"unknown clock: {clock}")
    local_day = when.astimezone(EXCHANGE).date().isoformat()
    rows = {row["id"]: row["facts"] for row in data["sources"] if available_at(row, clock) <= when}
    price = None
    scheduled_revision = None
    converting_suspended = None
    for key in CONVERSION:
        entry = rows.get(key)
        if not entry:
            continue
        price = entry["old_price_cny"] if local_day < entry["effective_date"] else entry["new_price_cny"]
        scheduled_revision = entry if local_day < entry["effective_date"] else None
        converting_suspended = entry["conversion_suspend_from"] <= local_day < entry["conversion_resume"]

    decision = rows.get("call-decision")
    terms = rows.get("call-terms")
    settled = rows.get("completion")
    disclosed_phases = (
        ("completion", "outcome_reported"),
        ("call-terms", "terms_disclosed"),
        ("call-decision", "call_elected"),
    )
    phase = next((label for key, label in disclosed_phases if key in rows), "not_in_sample")
    conflict = None
    if settled:
        corroboration = rows.get("trading-confirmation") or rows.get("annual-confirmation") or terms
        conflict = {
            "result_notice_trade_suspend_date": settled["conflicting_trade_suspend_date"],
            "corroborated_trade_suspend_date": corroboration["trade_suspend_date"] if corroboration else None,
        }
    return {
        "cutoff": cutoff,
        "clock": clock,
        "visible_sources": list(rows),
        "conversion_price_cny_per_share": price,
        "separate_downward_proposal_pending": "revision-proposal" in rows and "conversion-revision" not in rows,
        "scheduled_conversion_price_revision": scheduled_revision,
        "conversion_suspended_by_price_adjustment": converting_suspended,
        "call_phase": phase,
        "call_decision": decision,
        "scheduled_call_terms": terms,
        "outcome_as_reported": settled,
        "disclosed_date_conflict": conflict,
    }


def _chinese_day(iso):
    day = date.fromisoformat(iso)
    return f"{day.year}年{day.month}月{day.day}日"


def _source_checks(key, facts):
    def day(name):
        return _chinese_day(facts[name])

    if key == "annual-adjustment":
        return [
            "调整前转股价格：" + facts["old_price_cny"],
            "调整后转股价格：" + facts["new_price_cny"],
            day("effective_date"),
            day("conversion_suspend_from"),
        ]
    if key == "revision-proposal":
        return ["董事会提议向下修正", "股东会审议", day("board_date")]
    if key == "conversion-revision":
        return [
            "修正前转股价格：" + facts["old_price_cny"],
            "修正后转股价格：" + facts["new_price_cny"],
            day("effective_date"),
            "于" + day("conversion_suspend_from") + "停止转股",
        ]
    if key == "call-decision":
        if (facts["rolling_window_days"], facts["required_days"]) != (30, 15):
            raise ValueError("call decision window differs from the archived notice")
        return [
            day("board_date"),
            "连续三十个交易日中至少有十五个交易日",
            str(facts["close_threshold_ratio_pct"]) + "%",
            facts["threshold_cny_per_share"] + "元/股",
            "决定行使",
        ]
    if key == "call-terms":
        return [
            "最后交易日：" + day("last_trade_date"),
            "最后转股日：" + day("last_conversion_date"),
            "赎回登记日：" + day("record_date"),
            "赎回款发放日：" + day("scheduled_payment_date"),
            day("trade_suspend_date"),
            day("scheduled_delist_date"),
            "赎回价格：" + facts["gross_cny_per_bond"],
            "赎回价格=可转债面值+当期应计利息=" + facts["face_cny_per_bond"] + "+",
            "实际派发赎回金额为人民币" + facts["individual_net_cny_per_bond_in_notice"],
            day("interest_base_date"),
            str(facts["accrual_days"]) + "天",
            facts["coupon_pct"].rstrip("0") + "%",
            "征税税率为利息额的" + str(facts["individual_interest_tax_pct_in_notice"]) + "%",
        ]
    if key == "trading-confirmation":
        return [
            "自" + day("trade_suspend_date") + "起",
            "最后转股日：" + day("last_conversion_date"),
        ]
    if key == "completion":
        return [
            f"{facts['redeemed_bonds']:,}张",
            f"{Decimal(facts['redeemed_face_total_cny']):,}元",
            f"{Decimal(facts['reported_gross_cash_total_cny']):,}元",
            "赎回款发放日：" + day("payment_date"),
            "摘牌日：" + day("delist_date"),
            "自" + day("conflicting_trade_suspend_date") + "起",
        ]
    if key == "annual-confirmation":
        return [
            "于" + day("trade_suspend_date") + "停止交易",
            day("delist_date") + "赎回款发放并完成摘牌",
        ]
    raise ValueError(f"unknown disclosure source: {key}")


def verify_cache(data, directory):
    from scripts.gir_core.pdf_text import open_pdf_bytes

    for row in data["sources"]:
        sse = row["exchange_index"]
        raw = (directory / (row["sha256"] + ".pdf")).read_bytes()
        raw_index = (directory / (sse["sha256"] + ".json")).read_bytes()
        if len(raw) != row["bytes"] or sha256(raw).hexdigest() != row["sha256"] or sha256(raw_index).hexdigest() != sse["sha256"]:
            raise ValueError(f"archive bytes changed: {row['id']}")
        index = json.loads(raw_index)
        if not any(
            hit["SECURITY_CODE"] == data["instrument"]["issuer_code"]
            and hit["ADDDATE"].replace(" ", "T") + "+08:00" == sse["index_added_at"]
            and hit["SSEDATE"] == row["disclosed_date"]
            and "https://www.sse.com.cn" + hit["URL"] == sse["index_document_url"]
            for hit in index["result"]
        ):
            raise ValueError(f"exchange index row changed: {row['id']}")
        with open_pdf_bytes(raw) as pdf:
            if len(pdf) != row["pages"]:
                raise ValueError(f"page count changed: {row['id']}")
            extracted = re.sub(r"\s+", "", "".join(page.get_text(sort=True) for page in pdf))
        anchors = ["113047"] + _source_checks(row["id"], row["facts"])
        if row.get("announcement"):
            anchors.append("公告编号：" + row["announcement"])
        if missing := [anchor for anchor in anchors if anchor not in extracted]:
            raise ValueError(f"disclosure fields changed: {row['id']} {missing}")
    return len(data["sources"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--at", help="ISO timestamp with offset")
    parser.add_argument("--clock", choices=CLOCKS, default="public")
    parser.add_argument("--verify-cache", type=Path, help="verify original private PDFs and SSE index responses")
    args = parser.parse_args()
    data = load()
    if args.verify_cache:
        verify_cache(data, args.verify_cache)
    print(json.dumps(replay(data, args.at, args.clock) if args.at else data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

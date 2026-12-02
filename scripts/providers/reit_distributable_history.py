"""Compare a dated C-REIT manager estimate with the same audited fund measure."""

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
MANIFEST = Path("research/reit-distributable-cashflow/508003.json")
LOCAL = ZoneInfo("Asia/Shanghai")
CLOCKS = ("public", "received")
DISTRIBUTABLE_BASIS = "consolidated_fund_distributable_amount"
MATCH_FIELDS = ("period_start", "period_end", "basis", "currency", "fund_units")


def instant(value):
    when = datetime.fromisoformat(value)
    if when.utcoffset() is None:
        raise ValueError("cutoff must have an explicit timezone")
    return when


def public_bound(source):
    day = date.fromisoformat(source["disclosed_date"])
    return datetime.combine(day + timedelta(days=1), time.min, LOCAL)


def _amount(row):
    return Decimal(row["amount_cny"])


def load(root=ROOT):
    case = json.loads((root / MANIFEST).read_bytes())
    if case["schema"] != 1 or case["fund"]["symbol"] != "508003":
        raise ValueError("unsupported REIT disclosure archive")
    sources = {source["id"]: source for source in case["sources"]}
    if len(sources) != len(case["sources"]):
        raise ValueError("duplicate source ID")
    for source in sources.values():
        url = urlsplit(source["url"])
        path_prefix = "/disclosure/fund/announcement/c/new/" + source["disclosed_date"] + "/508003_"
        if (
            url.scheme != "https"
            or url.netloc != "www.sse.com.cn"
            or not url.path.startswith(path_prefix)
            or not url.path.endswith(".pdf")
            or url.fragment
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
            or instant(source["received_at"]) < public_bound(source)
        ):
            raise ValueError("invalid original SSE disclosure receipt")
    rows = {row["id"]: row for row in case["records"]}
    if len(rows) != len(case["records"]):
        raise ValueError("duplicate observation ID")
    for row in rows.values():
        if (
            row["source_id"] not in sources
            or date.fromisoformat(row["period_start"]) > date.fromisoformat(row["period_end"])
            or row["currency"] != case["fund"]["currency"]
            or type(row["fund_units"]) is not int
            or row["fund_units"] != case["fund"]["fund_units"]
            or not _amount(row).is_finite()
            or _amount(row) < 0
        ):
            raise ValueError("invalid fund cashflow observation")
        if row["role"] == "reprint_of_initial_estimate":
            first = rows[row["reprints_id"]]
            if first["role"] != "initial_estimate" or any(
                row[key] != first[key] for key in (*MATCH_FIELDS, "amount_cny")
            ):
                raise ValueError("reprint differs from the initial estimate")
    return case


def compare(first, actual):
    if (
        first["role"] != "initial_estimate"
        or actual["role"] != "audited_actual"
        or first["basis"] != DISTRIBUTABLE_BASIS
        or first["currency"] != "CNY"
        or any(first[f] != actual[f] for f in MATCH_FIELDS)
    ):
        return None
    forecast_cny, actual_cny = _amount(first), _amount(actual)
    shares = first["fund_units"]
    if forecast_cny <= 0 or shares <= 0:
        raise ValueError("completion and per-unit cashflow need nonzero denominators")
    completion = (actual_cny * 100 / forecast_cny).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "basis": DISTRIBUTABLE_BASIS,
        "currency": "CNY",
        "fund_units": shares,
        "amount_gap_cny": str(actual_cny - forecast_cny),
        "estimate_cny_per_unit": str(forecast_cny / shares),
        "actual_cny_per_unit": str(actual_cny / shares),
        "completion_pct": str(completion),
    }


def audited_2025_check(case, visible):
    if "actual-2025" not in visible:
        return None
    period_available = _amount(visible["actual-2025"])
    period_paid = _amount(visible["paid-from-2025"])
    prior_period_paid = _amount(visible["paid-from-2024"])
    return {
        "distributable_bridge_total_cny": str(sum(
            Decimal(amount) for amount in case["actual_2025_distributable_bridge_cny"].values()
        )),
        "calendar_paid_bridge_total_cny": str(prior_period_paid + period_paid),
        "target_period_remaining_at_report_end_cny": str(period_available - period_paid),
    }


def replay(case, cutoff, clock="public"):
    if clock not in CLOCKS:
        raise ValueError("unsupported disclosure clock")
    when = instant(cutoff)
    sources = {source["id"]: source for source in case["sources"]}
    known = (
        {key for key, source in sources.items() if instant(source["received_at"]) <= when}
        if clock == "received"
        else {key for key, source in sources.items() if public_bound(source) <= when}
    )
    visible = {row["id"]: row for row in case["records"] if row["source_id"] in known}
    comparisons = {}
    for year in ("2024", "2025"):
        first = visible.get(f"initial-{year}")
        actual = visible.get(f"actual-{year}")
        if not first or not actual:
            continue
        metrics = compare(first, actual)
        project_received = instant(sources[first["source_id"]]["received_at"])
        period_start = datetime.combine(date.fromisoformat(first["period_start"]), time.min, LOCAL)
        comparisons[year] = {
            "status": "comparable_fund_amount" if metrics else "incompatible_period_or_basis",
            "metrics": metrics,
            "project_received_estimate_before_period": project_received < period_start,
        }
    return {
        "cutoff": cutoff,
        "clock": clock,
        "visible_source_ids": sorted(known),
        "visible_records": list(visible.values()),
        "comparison_by_period": comparisons,
        "audited_2025_reconciliation": audited_2025_check(case, visible),
    }


def verify_cache(case, directory):
    from ..gir_core.pdf_text import open_pdf_bytes

    rows = {row["id"]: row for row in case["records"]}

    def formatted(key):
        return f"{_amount(rows[key]):,}"

    bridge = case["actual_2025_distributable_bridge_cny"]
    issuance_pair = formatted("initial-2024") + formatted("initial-2025")
    expectations = {
        "issuance-prospectus": [
            "基金份额总额为5亿份", "2024年4-12月、2025年度", "五、可供分配金额" + issuance_pair,
            "取得项目公司控股权的日期为2024年4月1日",
        ],
        "fund-contract": ["508003", "基金合同生效日2024年10月17日", "基金份额总额5亿份"],
        "prospectus-update": [
            "2024年4-12月、2025年度",
            "五、可供分配金额" + formatted("initial-2024") + formatted("reprint-2025"),
        ],
        "audited-annual": [
            "500,000,000.00份", formatted("actual-2025"), formatted("actual-2024"), "2024年10月17日",
            "7,838.18", "103.14", formatted("paid-calendar-2025"), formatted("paid-from-2024"),
            formatted("paid-from-2025"), formatted("remaining-2025"),
            *(f"{Decimal(value):,}" for value in bridge.values()),
        ],
    }
    for source in case["sources"]:
        payload = (directory / (source["sha256"] + ".pdf")).read_bytes()
        if len(payload) != source["bytes"] or sha256(payload).hexdigest() != source["sha256"]:
            raise ValueError(f"source bytes differ: {source['id']}")
        with open_pdf_bytes(payload) as document:
            if len(document) != source["pages"]:
                raise ValueError(f"source pages differ: {source['id']}")
            text = "".join(document[index - 1].get_text(sort=True) for index in source["source_pages"])
        compact = re.sub(r"\s+", "", text)
        if missing := [marker for marker in expectations[source["id"]] if marker not in compact]:
            raise ValueError(f"original PDF fields changed: {source['id']} {missing}")
    return len(case["sources"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--at", required=True, help="ISO timestamp with offset")
    parser.add_argument("--clock", choices=CLOCKS, default="public")
    parser.add_argument("--verify-cache", type=Path, help="verify the original PDFs with a private source cache")
    args = parser.parse_args()
    case = load()
    if args.verify_cache:
        verify_cache(case, args.verify_cache)
    print(json.dumps(replay(case, args.at, args.clock), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

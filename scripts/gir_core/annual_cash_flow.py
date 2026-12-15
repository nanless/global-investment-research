"""Annual cash-flow yields from reviewed filings, without annualizing interim flows.

Optional equity_financial_evidence.json member annual_cash_flows is a list.
Each entry has security, source (url, sha256, bytes, published_at, received_at),
operating_cash_flow and cash_capex (start, end, currency, scale, value, locator),
and shares (security, as_of, class, basis, value, locator). Cash capex is a
positive cash outlay for property, plant and equipment. Shares are actual
outstanding shares at fiscal year end, never float or diluted EPS weights.

In reviewed_documents[document SHA-256] retain url, securities, method,
reviewed_at and annual_fcf_sha256 (json_io.sha256_json of the complete entry).
A full CNINFO annual filing must additionally carry the issuer listing receipt
listing_sha256 and listing_received_at. The signed-off abstraction is matched
against the independently reviewed annual issuer, period, and share identity.
See tests/test_annual_cash_flow.py for examples of both accepted contracts.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from pathlib import Path
import re

from .json_io import sha256_json
from .time_cst import CST, NY, parse_iso_aware

SCALES = {"units": 1, "thousands": 1_000, "millions": 1_000_000}


def _digest(raw):
    return isinstance(raw, str) and re.fullmatch("[0-9a-f]{64}", raw) is not None


def _amount(fact, start, end, currency):
    value = fact["value"]
    if (fact["start"] != start or fact["end"] != end or fact["currency"] != currency or fact["scale"] not in SCALES
            or not isinstance(fact["locator"], str) or not fact["locator"].strip()
            or type(value) not in (int, float) or not isfinite(value)):
        raise ValueError("现金流的会计期间、单位、金额或原文定位无效")
    return Decimal(str(value)) * SCALES[fact["scale"]]


def _verify(row, binding, issuer, cutoff):
    key = row["security"]
    market, code = key.split(":", 1)
    source = row["source"]
    url = source["url"]
    published = parse_iso_aware(source["published_at"])
    received = parse_iso_aware(source["received_at"])
    reviewed = parse_iso_aware(binding["reviewed_at"])
    if (not _digest(source["sha256"]) or type(source["bytes"]) is not int or source["bytes"] <= 0
            or binding["url"] != url or binding["securities"] != [key]
            or binding["annual_fcf_sha256"] != sha256_json(row)
            or not published <= received <= reviewed <= cutoff):
        raise ValueError("年度现金流原件、复核摘要或时钟不匹配")

    end = issuer["period_end"]
    if market == "us-stock":
        if (issuer.get("method") != "sec_entity_fact" or issuer.get("successor_cik")
                or issuer.get("amendment_accession") or issuer.get("share_class")
                or binding["method"] != "sec_10k" or url != issuer["source_url"]
                or not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.html?", url)
                or published != parse_iso_aware(issuer["accepted_at"])):
            raise ValueError("美股年报原件、挂牌类别或受理时刻不匹配")
        currency, start, zone = "USD", issuer["period_start"], NY
    elif market == "a-share":
        # Annual EPS can be verified from a summary. A separate, full annual
        # report must have its own reviewed CNINFO listing and original receipt.
        if (binding["method"] != "cninfo_annual" or not _digest(binding["listing_sha256"])
                or not published <= parse_iso_aware(binding["listing_received_at"]) <= reviewed
                or not re.fullmatch(r"https://static\.cninfo\.com\.cn/finalpage/\d{4}-\d{2}-\d{2}/\d+\.[pP][dD][fF]", url)
                or not re.fullmatch(r"\d{6}", code) or not end.endswith("-12-31")
                or url.split("/")[-2] != issuer["filed"]):
            raise ValueError("A 股完整年报与证券索引不匹配")
        currency, start, zone = "CNY", end[:4] + "-01-01", CST
    else:
        raise ValueError("未核验的上市市场")
    if (issuer["currency"] != currency or published.astimezone(zone).date().isoformat() != issuer["filed"]
            or end >= issuer["filed"] or not 350 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 378):
        raise ValueError("年报日期或报告币种不匹配")
    operating = _amount(row["operating_cash_flow"], start, end, currency)
    capex = _amount(row["cash_capex"], start, end, currency)
    shares = row["shares"]
    if (capex < 0 or shares["security"] != key or shares["as_of"] != end
            or shares["class"] != "sole_ordinary" or shares["basis"] != "outstanding_units"
            or type(shares["value"]) is not int or shares["value"] <= 0
            or not isinstance(shares["locator"], str) or not shares["locator"].strip()):
        raise ValueError("现金支出符号或普通股期末股本口径不符")
    return {"security": key, "period_end": end, "currency": currency, "per_share": (operating - capex) / shares["value"],
            "source_sha256": source["sha256"], "filed": issuer["filed"]}


def reviewed_flows(root: Path, doc: dict, state: dict) -> dict:
    """Read only existing evidence. Missing supplements leave legacy snapshots unchanged."""
    rows = doc.get("annual_cash_flows", [])
    if not isinstance(rows, list):
        raise ValueError("年度现金流补充记录应为列表")
    if not rows:
        return {}
    if "." in __package__:
        from .. import cn_annual_evidence, equity_annual_evidence
    else:
        import cn_annual_evidence, equity_annual_evidence

    cutoff = parse_iso_aware(state["as_of_cst"])
    radar = (state.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}
    dual = {"a-share:" + pair["a"] for pair in radar.get("benchmarks", [])}
    verified = cn_annual_evidence.load_verified(root, as_of=cutoff)
    us = equity_annual_evidence.read_snapshot(root, state["as_of_cst"])
    if us:
        annual = equity_annual_evidence.verified(us, state["as_of_cst"])
        for sec in us["rows"]:
            key = sec["key"]
            if (key in annual and (sec.get("sec") or {}).get("tickers") == [key.split(":")[1].replace(".", "-")]
                    and not sec.get("class_fact")):
                verified[key] = annual[key]
    flows = {}
    for row in rows:
        try:
            key = row["security"]
            if key in dual or key not in verified:
                continue
            if row["operating_cash_flow"]["end"] < verified[key]["period_end"]:
                # Do not carry an older reviewed extraction into a newer filing.
                continue
            if key in flows:
                raise ValueError("同一证券存在多份年度现金流补充记录")
            binding = doc["reviewed_documents"][row["source"]["sha256"]]
            if parse_iso_aware(binding["reviewed_at"]) > cutoff:
                continue
            flows[key] = _verify(row, binding, verified[key], cutoff)
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError("年度现金流补充证据格式无效") from exc
    return flows


def yield_pct(flow, key, price, quote_day, quote, snapshot, cutoff: datetime):
    """Scale a reviewed FY amount per FY-end share by the same listing's raw close."""
    if not flow or cutoff is None or cutoff.utcoffset() is None:
        return None
    try:
        market, code = key.split(":", 1)
        captured = parse_iso_aware(snapshot["captured_at"])
        splits = quote["split_dates"]
        if (flow["security"] != key or captured > cutoff or snapshot["goals"][market] != quote_day
                or quote["key"] != key or quote["code"] != code or quote["market"] != market
                or quote["currency"] != flow["currency"] or quote.get("yahoo_issue")
                or not isinstance(splits, list) or any(date.fromisoformat(day) > date.fromisoformat(flow["period_end"])
                                                      for day in splits)
                or flow["filed"] >= quote_day
                or not 1 <= (date.fromisoformat(quote_day) - date.fromisoformat(flow["period_end"])).days <= 465
                or type(price) not in (int, float) or not isfinite(price) or price <= 0):
            return None
        clock = parse_iso_aware(quote["tencent"]["exchange_time"])
        local = clock.astimezone(NY if market == "us-stock" else CST)
        if (clock > captured or local.date().isoformat() != quote_day
                or local.hour < (16 if market == "us-stock" else 15)
                or not all(type(px) in (int, float) and isfinite(px) and px > 0
                           and abs(px - price) <= 0.00501 + price * 1e-6
                           for px in (quote["tencent"]["close"], quote["yahoo_closes"][quote_day]))):
            return None
        value = float(flow["per_share"] * 100 / Decimal(str(price)))
        return round(value, 4) if isfinite(value) else None
    except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
        return None

"""Comparable issuer financial releases and their distinct market observation windows."""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from math import isfinite
from pathlib import Path
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if "." in __package__:
    from ..gir_core.calendars import MAINLAND_CLOSURES_2026
    from ..providers import hk_cash_calendar, us_cash_calendar
    from ..gir_core.events import cutoff_time, evidence_time, policy_news, source_document_url
    from ..quote_sessions import CASH_QUOTE_SESSIONS, closing_quote_available
else:
    from gir_core.calendars import MAINLAND_CLOSURES_2026
    from providers import hk_cash_calendar, us_cash_calendar
    from gir_core.events import cutoff_time, evidence_time, policy_news, source_document_url
    from quote_sessions import CASH_QUOTE_SESSIONS, closing_quote_available

FINANCIAL_RELEASES = Path("equity/state/equity_financial_evidence.json")
MARKET_SOURCES = {
    "a-share": ({"sse.com.cn", "static.sse.com.cn", "www.sse.com.cn", "static.cninfo.com.cn",
                 "www.szse.cn", "disc.static.szse.cn"}, {"www.swsresearch.com"}),
    "hk-stock": ({"www.tencent.com", "www.hkex.com.hk", "www.hkexnews.hk", "www1.hkexnews.hk"}, {"www.hsi.com.hk"}),
    "us-stock": ({"www.sec.gov", "investor.salesforce.com", "nvidianews.nvidia.com", "www.microsoft.com",
                  "ir.amd.com", "ir.aboutamazon.com"}, {"www.ssga.com"}),
}
REVIEWED_DOCUMENT_SECURITIES = {
    ("static.cninfo.com.cn", "/finalpage/2026-10-31/1225649896.pdf"): "a-share:600519",
}
REVIEWED_SEC_IDENTITIES = {"us-stock:CRM": 1108524}
REVIEWED_INDEX_DOCUMENT = "/content/dam/wpb/hsil/zh_cn/press_releases/content/20261120T174500.pdf"
REVIEWED_INDEX_PAGES = {"HSI": (6, "恒生指数"), "HSCEI": (7, "恒生中国企业指数"), "HSTECH": (9, "恒生科技指数")}


def read_releases(root):
    path = root / FINANCIAL_RELEASES
    return json.loads(path.read_bytes()) if path.is_file() else None


def releases_available(doc, at):
    """An archive must have received every record whose exact bytes it saves."""
    releases = doc["releases"]
    weights = doc.get("index_exposure_observations", [])
    bindings = doc.get("reviewed_documents", {})
    cash_flows = doc.get("annual_cash_flows", [])
    return (all(_source_ready_at(row["source"]) <= at for row in (*releases, *weights, *cash_flows))
            and all(_format_time(bindings[row["source"]["sha256"]]["reviewed_at"]) <= at for row in cash_flows)
            and all(_format_time(row["sector"]["available_at"]) <= at for row in releases if row.get("sector"))
            and all(_format_time(row["listing_received_at"]) <= at for row in bindings.values()
                    if row.get("listing_received_at")))


def _format_time(raw):
    if not isinstance(raw, str) or len(raw) <= 10:
        raise ValueError("财务原件须有明确的带时区收件时刻")
    return cutoff_time(raw)


def _source_ready_at(source):
    received = _format_time(source["received_at"])
    precision = source.get("receipt_precision")
    if precision is not None:
        original = _format_time(source["original_recorded_at"])
        expected = original + timedelta(seconds=1) if precision == "second_upper_bound" else original
        if precision not in {"second_upper_bound", "timestamp"} or received != expected:
            raise ValueError("财务原件的收件精度与最早可用时间不一致")
    return received


def _document_identity(row, market, reviewed_documents):
    source = row["source"]
    url = source["url"]
    parsed = urlsplit(url)
    host = parsed.hostname
    if not source_document_url(url) or host not in MARKET_SOURCES[market][0]:
        raise ValueError("财务报告没有可核对的交易所或发行人原始链接")
    if (not re.fullmatch(r"[0-9a-f]{64}", source["sha256"]) or
            type(source["bytes"]) is not int or source["bytes"] <= 0):
        raise ValueError("财务原件缺少内容摘要或字节数")
    if source.get("method"):
        if source["method"] != {"a-share": "cninfo_quarterly", "hk-stock": "hkex_pdf",
                                "us-stock": "issuer_ir"}[market]:
            raise ValueError("财务报告的来源方法与市场不匹配")
        binding = reviewed_documents.get(source["sha256"], {})
        if (source_document_url(binding.get("url")) != source_document_url(url)
                or row["security"] not in binding.get("securities", [])
                or source["method"] != binding.get("method")):
            raise ValueError("原文件身份或证券代码与已核登记不符")
        if source["method"] == "cninfo_quarterly":
            if host != "static.cninfo.com.cn" or not re.fullmatch(r"[0-9a-f]{64}", binding.get("listing_sha256", "")):
                raise ValueError("巨潮原始索引与证券对应关系缺失")
        return source
    if host == "static.cninfo.com.cn" and row["security"] != REVIEWED_DOCUMENT_SECURITIES.get(
        (host, parsed.path.casefold()),
    ):
        raise ValueError("财务报告原件与证券身份不匹配")
    if host == "www.tencent.com" and row["security"] != "hk-stock:00700.HK":
        raise ValueError("腾讯官网资料的证券身份不匹配")
    if host == "investor.salesforce.com" and row["security"] != "us-stock:CRM":
        raise ValueError("Salesforce 投资者网站资料的证券身份不匹配")
    if host == "www.sec.gov":
        cik = row["issuer_cik"]
        if (type(cik) is not int or cik != REVIEWED_SEC_IDENTITIES.get(row["security"])
                or not parsed.path.startswith(f"/Archives/edgar/data/{cik}/")):
            raise ValueError("SEC 财务原件与发行人 CIK 不匹配")
    return source


def select_releases(doc, market, cutoff):
    """Choose last comparable reporting period, then the last visible version of that period."""
    if doc.get("schema_version") not in {1, 2} or not isinstance(doc.get("releases"), list):
        raise ValueError("季度财务研究资料格式无效")
    zone = ZoneInfo(CASH_QUOTE_SESSIONS[market][0])
    end = _format_time(cutoff)
    seen = {}
    for row in doc["releases"]:
        if row.get("market") != market:
            continue
        receipt = _source_ready_at(row["source"])
        binding = doc.get("reviewed_documents", {}).get(row["source"]["sha256"], {})
        if binding.get("listing_received_at"):
            receipt = max(receipt, _format_time(binding["listing_received_at"]))
        if receipt > end:
            continue
        source = _document_identity(row, market, doc.get("reviewed_documents", {}))
        observed = date.fromisoformat(source["published_on"])
        published = (datetime.combine(observed, time.max, tzinfo=zone) if not source.get("published_at")
                     else _format_time(source["published_at"]))
        period = row["period"]
        start, finish, prior_start, prior_finish = (
            date.fromisoformat(period[key]) for key in ("start", "end", "prior_start", "prior_end")
        )
        duration = range(80, 102) if period["kind"] == "quarter" else range(260, 291)
        if (
            published > receipt or published.astimezone(zone).date() != observed
            or not (prior_start < prior_finish < start < finish < observed)
            or period["kind"] not in {"quarter", "nine_months"}
            or (finish - start).days not in duration or (prior_finish - prior_start).days not in duration
            or not 350 <= (finish - prior_finish).days <= 378
            or not row["security"].startswith(f"{market}:")
            or period["currency"] not in {"CNY", "HKD", "USD"}
            or period["scale"] not in {"units", "thousands", "millions"}
            or period["accounting"] not in {"PRC_GAAP", "IFRS", "US_GAAP"}
        ):
            raise ValueError("财务报告的期间、口径、证券或收件时刻不匹配")
        key = row["security"]
        priority = (finish, receipt)
        previous = seen.get(key)
        if previous is not None and priority == previous[0] and row != previous[1]:
            raise ValueError("同一证券、同一财务期间和收件时刻出现不同报表")
        if previous is None or priority > previous[0]:
            seen[key] = (priority, row, published)
    return {key: (row, published) for key, (_, row, published) in seen.items()}


def _pair(row, name):
    pair = row["metrics"].get(name)
    if pair is None:
        return None, None
    current, previous = pair
    if any(type(v) not in (int, float) or not isfinite(v) for v in (current, previous)):
        raise ValueError(f"财务报告字段 {name} 数值无效")
    return current, previous


def _yoy(current, previous):
    return round((current / previous - 1) * 100, 2) if current is not None and previous is not None and previous > 0 else None


def _margin(current, previous, revenue, prior_revenue):
    if current is None or previous is None or not revenue or not prior_revenue:
        return None
    return round(100 * (current / revenue - previous / prior_revenue), 2)


def fundamental_assessment(row):
    revenue, prior_revenue = _pair(row, "revenue")
    if revenue is None or min(revenue, prior_revenue) <= 0:
        raise ValueError("评估经营趋势须有两期同口径且正的收入分母")
    profit, prior_profit = _pair(row, "operating_profit")
    cash, prior_cash = _pair(row, "operating_cash_flow")
    sales_growth = _yoy(revenue, prior_revenue)
    profit_growth = _yoy(profit, prior_profit)
    cash_growth = _yoy(cash, prior_cash)
    profit_margin = _margin(profit, prior_profit, revenue, prior_revenue)
    cash_margin = _margin(cash, prior_cash, revenue, prior_revenue)
    cash_exception = row.get("cash_flow_exception")
    checks = [sales_growth, profit_margin]
    if not cash_exception:
        checks.append(cash_margin)
    known = [value for value in checks if value is not None]
    if any(value < 0 for value in known) and any(value > 0 for value in known):
        status = "mixed"
    elif len(known) < len(checks) or cash_exception:
        status = "partial"
    elif all(value > 0 for value in known):
        status = "improving"
    elif all(value < 0 for value in known):
        status = "weakening"
    else:
        status = "stable_or_mixed"
    result = {
        "status": status, "period": row["period"], "source": row["source"],
        "revenue_yoy_pct": sales_growth, "profit_yoy_pct": profit_growth, "cash_flow_yoy_pct": cash_growth,
        "profit_margin_change_pp": profit_margin, "cash_flow_margin_change_pp": cash_margin,
        "cash_flow_exception": cash_exception,
    }
    if row.get("revenue_measure"):
        result["revenue_measure"] = row["revenue_measure"]
    if row.get("business_series"):
        signals = []
        for item in row["business_series"]:
            current, prior = _pair({"metrics": {"pair": item["values"]}}, "pair")
            if item["measure"] not in {"production_volume", "reported_segment_revenue"}:
                raise ValueError("经营资料未识别的指标口径")
            signals.append({
                "label": item["label"], "measure": item["measure"], "unit": item["unit"], "value": current,
                "prior_value": prior, "yoy_pct": _yoy(current, prior), "locator": item["locator"], "return_effect": None,
            })
        result["business_observations"] = signals
    if row.get("business_events"):
        source = row["source"]
        events = []
        announced = date.fromisoformat(source["published_on"])
        for event in row["business_events"]:
            day = date.fromisoformat(event["event_day"]) if event["event_day"] else None
            if (event["kind"] not in {"acquisition_completed", "reported_product_shipment"}
                    or (event["kind"] == "acquisition_completed" and day is None)
                    or (day is not None and day > announced)):
                raise ValueError("经营事项的已发生状态或日期与原始披露不符")
            events.append({**event, "source_url": source["url"], "published_on": source["published_on"],
                           "project_received_at": source["received_at"], "return_effect": None})
        result["business_events"] = events
    return result


def _session_window(market, published, cutoff, calendar, horizon):
    zone = ZoneInfo(CASH_QUOTE_SESSIONS[market][0])
    start = published.astimezone(zone).date()
    finish = cutoff.astimezone(zone).date()
    if (finish - start).days > 60:
        return {"active": False, "elapsed_sessions": None, "horizon_sessions": horizon}
    supported = {"hk-stock": hk_cash_calendar.CIRCULARS, "us-stock": us_cash_calendar.CLOSED_DATES,
                 "a-share": {2026}}
    if any(year not in supported[market] for year in range(start.year, finish.year + 1)):
        return {"active": None, "elapsed_sessions": None, "horizon_sessions": horizon}
    completed = {"hk-stock": hk_cash_calendar.completed_sessions, "us-stock": us_cash_calendar.completed_sessions}

    def closed(day, at):
        day = day.isoformat()
        if market in completed:
            return bool(completed[market](day, day, at.isoformat())[0])
        return closing_quote_available(day, market, at.isoformat(), calendar)

    elapsed = sum(
        closed(day, cutoff) and not closed(day, published)
        for day in (start + timedelta(days=delta) for delta in range((finish - start).days + 1))
    )
    return {"active": elapsed < horizon, "elapsed_sessions": elapsed, "horizon_sessions": horizon}


def _new_report_event(market, row, published, cutoff, calendar):
    event = {"kind": "reported_results", "source_url": row["source"]["url"],
             "published_on": row["source"]["published_on"], "published_at": row["source"].get("published_at"),
             "project_received_at": row["source"]["received_at"],
             "expectation_surprise": None, "return_effect": None}
    return {str(horizon): {**event, **_session_window(market, published, cutoff, calendar, horizon)}
            for horizon in (5, 20)}


def _policy_exposures(policy, cutoff, market, calendar, **source_checks):
    exposures = defaultdict(list)
    end = _format_time(cutoff)
    records = {"event_records": policy.get("event_records", [])}
    verified = {item["event_id"]: item for item in policy_news(records, cutoff, purpose="direction", **source_checks)}
    for item in policy_news(records, cutoff):
        if item["source_kind"] not in {"authority", "exchange"}:
            continue
        if item.get("status") not in {"confirmed", "effective"}:
            continue
        if market.replace("-", "_") not in {entry.replace("-", "_") for entry in item["affected_markets"]}:
            continue
        outcome = verified.get(item["event_id"]) or {}
        effect = outcome.get("effect") or {}
        persistent = effect.get("kind") == "policy"
        for exposure in item.get("exposures", []):
            security = exposure["instrument_id"]
            if not security.startswith(f"{market}:"):
                continue
            windows = {str(h): _session_window(market, _format_time(item["published_at"]), end, calendar,
                                                min(h, exposure["horizon_sessions"])) for h in (5, 20)}
            if not persistent and not any(window["active"] for window in windows.values()):
                continue
            exposures[security].append({
                "kind": "persistent_policy" if persistent else "expressly_mapped_policy",
                "status": item["status"], "source_url": item["source_url"],
                "event_id": item["event_id"], "mechanism": exposure["mechanism"],
                "invalidation": exposure["invalidation"], "horizon_sessions": exposure["horizon_sessions"],
                "windows": windows, "project_received_at": item["received_at"],
                "available_at": evidence_time(item).isoformat(),
                "verified_effect": effect or None, "expectation_surprise": outcome.get("surprise"),
                "return_effect": None,
            })
    return exposures


def _index_observations(doc, market, cutoff):
    results = defaultdict(dict)
    for obs in doc.get("index_exposure_observations", []):
        if obs.get("market") != market:
            continue
        source = obs["source"]
        url = urlsplit(source["url"])
        seen = _format_time(source["received_at"])
        date_seen = date.fromisoformat(obs["weight_observed_on"])
        last = date.fromisoformat(obs["effective_until"])
        if not (date_seen <= seen.date() < last and seen <= cutoff and cutoff.date() < last):
            continue
        if (obs.get("basis") != "observed_before_review" or url.hostname != "www.hsi.com.hk"
                or url.path != REVIEWED_INDEX_DOCUMENT or source.get("page") != REVIEWED_INDEX_PAGES.get(obs["index"], (None,))[0]
                or not source_document_url(source["url"]) or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
                or obs["security"] != "hk-stock:00700.HK"
                or type(obs["observed_constituent_weight_pct"]) not in (int, float)
                or not 0 < obs["observed_constituent_weight_pct"] <= 100):
            raise ValueError("指数原成分权重的口径或凭证无效")
        key = (obs["security"], obs["weight_observed_on"])
        existing = results[obs["index"]].get(key)
        if existing is not None and existing != obs:
            raise ValueError("指数同日同标的权重凭证冲突")
        results[obs["index"]][key] = obs
    return results


def _market_risk(row):
    risk = {}
    for horizon in (5, 20):
        cone = row.get(f"cone_{horizon}d")
        outcome = cone.get("factor_adjusted") if cone else None
        risk[str(horizon)] = ({k: outcome.get(k) for k in ("lo80_pct", "median_pct", "hi80_pct", "cvar_05_pct")}
                             if outcome else None)
    return risk


def _decision_basis(row, fundamentals, risk):
    status = fundamentals.get("status")
    price_view = row.get("adjusted_mispricing_pct")
    if status in {None, "unavailable", "partial", "partial_coverage"}:
        conclusion = "fundamentals_unresolved"
    elif status in {"mixed", "stable_or_mixed"} or (
        price_view is not None and (status == "improving" and price_view < 0 or status == "weakening" and price_view > 0)
    ):
        conclusion = "conflicting_evidence"
    elif risk["5"] is None or risk["20"] is None:
        conclusion = "risk_window_incomplete"
    else:
        conclusion = "reviewed_axes"
    return {"conclusion": conclusion, "relative_valuation_pct": price_view,
            "new_buy_allowed": row.get("new_buy_allowed")}


def _fill(row, fundamentals, windows=None, policies=None):
    risk = _market_risk(row)
    fields = ("revenue_yoy_pct", "profit_yoy_pct", "cash_flow_yoy_pct", "profit_margin_change_pp",
              "cash_flow_margin_change_pp", "cash_flow_exception", "source", "period")
    row["evidence_assessment"] = {
        "fundamentals": dict.fromkeys(fields) | fundamentals, "market_risk": risk,
        "event_windows": windows or {"5": None, "20": None}, "policy_observations": policies or [],
        "decision_basis": _decision_basis(row, fundamentals, risk),
    }


def add_price_windows(rows, history, cone, apply, horizons=(5, 20)):
    for row in rows:
        for horizon in horizons:
            name = f"cone_{horizon}d"
            if name not in row:
                row[name] = apply(cone(history(row), horizon=horizon), horizon=horizon,
                                  drift_pct=row.get(f"drift_{horizon}d_pct", 0.0),
                                  vol_mult=row.get("vol_multiplier", 1.0), tail_skew=row.get("tail_skew", 0.0))


def last_series_day(bars):
    if not bars:
        return None
    try:
        return date.fromisoformat(bars[-1][0][:10]).isoformat()
    except (IndexError, TypeError, ValueError):
        return None


def latest_completed_equity_session(market, cutoff, calendar, *, delay=0):
    end = _format_time(cutoff)
    local_day = end.astimezone(ZoneInfo(CASH_QUOTE_SESSIONS[market][0])).date()
    begin = local_day - timedelta(days=20)
    complete = {"hk-stock": hk_cash_calendar.completed_sessions, "us-stock": us_cash_calendar.completed_sessions}
    if market in complete:
        try:
            clock = {"close_delay_minutes": delay} if market == "us-stock" else {}
            days, _ = complete[market](begin.isoformat(), local_day.isoformat(), end.isoformat(), **clock)
            return next((day for day in reversed(days)
                         if closing_quote_available(day, market, day, calendar, published_calendars=False)), None)
        except ValueError:
            return None
    for offset in range(21):
        day = local_day - timedelta(days=offset)
        if day.year != 2026:
            return None
        if day.isoformat() not in MAINLAND_CLOSURES_2026 and closing_quote_available(
            day.isoformat(), market, end.isoformat(), calendar,
        ):
            return day.isoformat()
    return None


def _price_date_status(observed, expected):
    if observed is None:
        return "unavailable"
    if expected is None:
        return "calendar_unverified"
    if observed == expected:
        return "current"
    return "stale" if observed < expected else "session_unverified"


def add_equity_price_freshness(doc, market, cutoff, calendar, groups):
    """Keep risk and valuation measured at earlier closes available only as dated references."""
    if doc is None or doc.get("schema_version") != 2:
        return None
    expected = latest_completed_equity_session(market, cutoff, calendar)
    vix_expected = latest_completed_equity_session(market, cutoff, calendar, delay=15) if market == "us-stock" else None
    coverage = {"market": market, "latest_completed_session": expected, "groups": {}}
    for name, rows, series in groups:
        statuses = Counter()
        for row in rows:
            evidence = row["evidence_assessment"]
            risk_day = last_series_day(series(row))
            reviewed = row.get("valuation_price") is not None and row.get("valuation_price_day")
            valuation_day = reviewed or risk_day
            is_vix = market == "us-stock" and row.get("code") == "VIX"
            target = vix_expected if is_vix else expected
            risk_status = _price_date_status(risk_day, target)
            valuation_status = _price_date_status(valuation_day, target)
            statuses[risk_status] += 1
            evidence["price_evidence"] = {
                "latest_completed_session": target, "risk_history_through": risk_day,
                "valuation_price_day": valuation_day, "risk_status": risk_status,
                "valuation_status": valuation_status,
                "valuation_basis": "reviewed_price_observation" if reviewed else "model_price_reference",
                "comparison_basis": "cboe_cash_comparison" if is_vix else "listing_cash_session",
            }
            decision = evidence["decision_basis"]
            if risk_status != "current":
                evidence["historical_risk"] = evidence["market_risk"] if risk_status == "stale" else {"5": None, "20": None}
                evidence["market_risk"] = {"5": None, "20": None}
            if valuation_status != "current":
                decision["reference_valuation_pct"] = decision["relative_valuation_pct"] if valuation_status == "stale" else None
                decision["relative_valuation_pct"] = None
            if risk_status != "current" or valuation_status != "current":
                decision["conclusion"] = "price_session_unresolved"
        coverage["groups"][name] = {"tracked": len(rows), **dict(statuses)}
    return coverage


def add_equity_assessments(doc, market, cutoff, calendar, policy, stocks, sectors, indices, weights, **source_checks):
    """Use filings at issuer level, and preserve the covered versus total cohort at each broader layer."""
    if doc is None:
        return None
    known = select_releases(doc, market, cutoff)
    end = _format_time(cutoff)
    policy_exposures = _policy_exposures(policy, cutoff, market, calendar, **source_checks)
    index_observations = _index_observations(doc, market, end)
    counts = Counter(stock.get("sector_zh") for stock in stocks)
    by_sector = defaultdict(list)
    by_horizon = {h: defaultdict(list) for h in ("5", "20")}
    stocks_covered = 0
    for stock in stocks:
        code = stock.get("ticker") or stock["code"]
        security = f"{market}:{code}"
        release = known.get(security)
        if not release or not 0 <= (end.date() - date.fromisoformat(release[0]["period"]["end"])).days <= 180:
            _fill(stock, {"status": "unavailable"}, policies=policy_exposures.get(security))
            continue
        row, published = release
        result = fundamental_assessment(row)
        sector = row.get("sector")
        mapped = (sector and sector["name"] == stock.get("sector_zh") and
                _format_time(sector["available_at"]) <= end and
                date.fromisoformat(sector["observed_on"]) <= end.date() and
                urlsplit(sector["url"]).hostname in MARKET_SOURCES[market][1])
        windows = _new_report_event(market, row, published, end, calendar)
        if mapped:
            by_sector[sector["name"]].append(security)
            for horizon, window in windows.items():
                if window["active"]:
                    by_horizon[horizon][sector["name"]].append(security)
        _fill(stock, result, windows, policy_exposures.get(security))
        stocks_covered += 1

    for sector in sectors:
        name = sector["sector_zh"]
        mapped = by_sector[name]
        windows = {h: {"kind": "mapped_constituent_observations",
                       "mapped_securities": active[name], "tracked_securities": counts[name],
                       "active": bool(active[name]), "return_effect": None} if mapped else None
                   for h, active in by_horizon.items()}
        _fill(sector, {"status": "partial_coverage" if mapped else "unavailable",
                       "coverage": {"securities_with_financials": len(mapped), "tracked_securities": counts[name],
                                    "mapped_securities": mapped, "basis": "tracked_security_counts"}}, windows)
    for index in indices:
        code = index["code"]
        matched = sorted(name for name, weight in weights.get(code, {}).items() if weight > 0 and by_sector[name])
        covered = {security for name in matched for security in by_sector[name]}
        observations = [obs for (security, _), obs in sorted(index_observations[code].items()) if security in covered]
        windows = {h: {"kind": "structural_sector_event_map", "active": any(active[name] for name in matched),
                       "mapped_sectors": [name for name in matched if active[name]], "return_effect": None}
                   if matched else None for h, active in by_horizon.items()}
        _fill(index, {"status": "partial_coverage" if matched else "unavailable",
                      "coverage": {"mapped_sectors": matched, "verified_constituent_weight_pct": None,
                                   "constituent_weight_observations": observations,
                                   "basis": "structural_sector_map_only" if matched else "no_verified_exposure"}}, windows)
    return {"securities_with_financials": stocks_covered, "tracked_securities": len(stocks),
            "sector_counts_basis": "tracked_security_counts", "index_weighted_signal": None}
